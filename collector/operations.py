"""Local operator signals. No raw events, source names, URLs, mail or secrets."""
import asyncio
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone

from .scheduler import planned_at
from .source_ids import source_id
from .sync import history
from .windows import in_window


INTERVAL = 30
STALE = 120
SCHEMA = 'huginn.health.v1'


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds') if t is not None else None


def _label(name):
    # Match exact-name grants without putting source names in the operator file.
    return hashlib.sha256(name.encode()).hexdigest()


def _summary(rows, running, issue=False):
    counts = dict(enabled=0, ok=0, failed=0, partial=0, waiting=0, pending=0, overdue=0)
    checked, success = [], []
    for _, _, kind, last_checked, last_success, late, *_ in rows:
        counts['enabled'] += 1
        counts[kind] += 1
        counts['overdue'] += int(late)
        if last_checked is not None:
            checked.append(last_checked)
        if last_success is not None:
            success.append(last_success)
    if not running:
        state = 'paused'
    elif not counts['enabled']:
        state = 'idle'
    elif issue or any(counts[k] for k in ('failed', 'partial', 'waiting', 'overdue')):
        state = 'degraded'
    elif counts['pending']:
        state = 'pending'
    else:
        state = 'ok'
    return dict(state=state, last_check=stamp(max(checked, default=None)),
                last_success=stamp(max(success, default=None)), **counts)


def coverage(manager, now, started, *, rows=None):
    rows = [] if rows is None else rows
    for src in manager.sources:
        if not src.get('enabled', True):
            continue
        meta = manager.history.status(src)
        if meta.get('site_wait') and (meta['next_check'] is None or meta['next_check'] > now):
            kind = 'waiting'
        elif meta['status'] == 'ok':
            kind = 'partial' if meta.get('partial') else 'ok'
        else:
            kind = 'pending' if meta['status'] == 'pending' else 'failed'
        due = planned_at(src, meta, now=now)
        if due is not None and not meta['next_check']:
            due = max(started, due)
        late = manager.running and due is not None and now - due >= 300
        channels = ([src.get('kind', 'web')] if src.get('kind') != 'mail' else
                    sorted({rule['channel'] for rule in src['rules']}))
        rows.append((_label(src['name']), channels, kind, meta['last_checked'], meta['last_success'],
                     late, meta['status'] == 'verification', not in_window(src, now)))
    return dict(schema=SCHEMA, demo=manager.demo, generated_at=stamp(now), report_error=bool(manager.issue),
                **_summary(rows, manager.running, manager.issue))


def _scoped(data, channels, sources):
    # A multi-rule mailbox counts once if any of its current channels is granted.
    allowed = {_label(source) for source in sources}
    if not isinstance(data['rows'], list) or len(data['rows']) != data['enabled']:
        raise ValueError
    subset, seen = [], set()
    verification = outside_window = 0
    granted = set(channels)
    for row in data['rows']:
        label, kinds, result, checked, success, late, verify, outside = row
        if (not isinstance(label, str) or len(label) != 64 or label in seen
                or not isinstance(kinds, list) or not kinds
                or result not in ('ok', 'partial', 'pending', 'failed', 'waiting')
                or any(type(flag) is not bool for flag in (late, verify, outside))
                or any(t is not None and type(t) not in (int, float) for t in (checked, success))
                or (result == 'ok' and success is None)):
            raise ValueError
        seen.add(label)
        if (not allowed or label in allowed) and granted.intersection(kinds):
            subset.append(row)
            verification += verify
            outside_window += outside
    totals = _summary(data['rows'], data['state'] != 'paused')
    if any(data[key] != value for key, value in totals.items() if key != 'state'):
        raise ValueError
    # If some named grants have no active match, do not report complete coverage.
    unmatched = len(allowed) - len(subset) if allowed else 0
    return dict(_summary(subset, data['state'] != 'paused', unmatched),
                verification=verification, outside_window=outside_window, unmatched=unmatched)


def health_check(folder, demo, *, now=None, scope=None):
    """Return nonzero on incomplete coverage, including a planned pause."""
    try:
        path = folder / 'health.json'
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 4*1024*1024:
            raise ValueError
        with path.open('rb') as f:
            data = json.loads(f.read(4*1024*1024))
        if data['schema'] != SCHEMA or data['demo'] is not demo or (demo and not scope):
            raise ValueError
        if scope and (not scope[0] or data['history'] != scope[0]):
            raise ValueError
        state = data['state']
        if state not in ('stopped', 'failed'):
            counts = ('ok', 'partial', 'pending', 'failed', 'waiting')
            if (state not in ('ok', 'paused', 'idle', 'pending', 'degraded')
                    or any(type(data[k]) is not int or data[k] < 0 for k in (*counts, 'enabled', 'overdue'))
                    or sum(data[k] for k in counts) != data['enabled']
                    or type(data['report_error']) is not bool
                    or (state == 'ok' and (not data['enabled'] or data['ok'] != data['enabled']
                                          or data['overdue'] or data['report_error'] or not data['last_success']))):
                raise ValueError
            for key in ('last_check', 'last_success'):
                if data[key] is not None and datetime.fromisoformat(data[key]).tzinfo is None:
                    raise ValueError
            if scope:
                data = dict(schema=SCHEMA, demo=demo, generated_at=data['generated_at'],
                            **_scoped(data, *scope[1:]))
            else:
                data = {k: data[k] for k in (*counts, 'enabled', 'overdue', 'report_error', 'last_check',
                                             'last_success', 'schema', 'demo', 'state', 'generated_at')}
        else:
            data = {k: data[k] for k in ('schema', 'demo', 'state', 'generated_at')}
        observed = datetime.fromisoformat(data['generated_at'])
        if observed.tzinfo is None:
            raise ValueError
        data['generated_at'] = stamp(observed.timestamp())
        age = (time.time() if now is None else now) - observed.timestamp()
        if not -5 <= age < STALE:
            data['state'] = 'stale'
        state = data['state']
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        return 2, dict(schema=SCHEMA, demo=demo, state='unknown')
    if state in ('paused', 'idle', 'pending', 'degraded'):
        return 1, data
    return (0 if state == 'ok' else 2), data


def diagnostic(line):
    try:
        if sys.stderr:
            print(line, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass  # Closed task output must not stop the collector.


def systemd(message):
    """Use the service manager's local notification socket only in --service mode."""
    addr = os.environ.get('NOTIFY_SOCKET', '')
    if not addr:
        return
    if addr.startswith('@'):
        addr = '\0' + addr[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1)
        sock.sendto(message.encode('ascii'), addr)


class _Log(RotatingFileHandler):
    failed = False

    def _open(self):
        def private(path, flags):
            return os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        return open(self.baseFilename, 'a', encoding='utf-8', opener=private)

    def handleError(self, record):
        self.failed = True
        diagnostic('Huginn: operations.jsonl unavailable')


class Operations:
    def __init__(self, folder, demo, service=False):
        self.folder, self.demo, self.service = folder, demo, service
        self.started = time.time()
        self.log = _Log(folder / 'operations.jsonl', maxBytes=1024*1024, backupCount=3,
                        encoding='utf-8', delay=True)
        self.summary = {}
        self.issue = ''
        self.beat = threading.Event()
        self.guard = None
        self.closing = False
        self.generation = None

    def event(self, event, **fields):
        line = json.dumps(dict(at=stamp(time.time()), event=event, **fields), ensure_ascii=True)
        self.log.failed = False
        self.log.handle(logging.LogRecord('huginn', logging.INFO, '', 0, line, (), None))
        if self.service and (event != 'check' or fields.get('status') != 'ok' or fields.get('partial')):
            diagnostic(line)

    def checked(self, src, meta):
        self.event('check', source_id=source_id(src), status='site_wait' if meta.get('site_wait') else meta['status'],
                   partial=bool(meta.get('partial')), failures=meta['failures'])

    def _write(self, data):
        target = self.folder / 'health.json'
        temp = tempfile.NamedTemporaryFile(dir=self.folder, prefix='.health-', delete=False)
        try:
            with temp:
                temp.write(json.dumps(data).encode('ascii'))
            os.replace(temp.name, target)
        finally:
            Path(temp.name).unlink(missing_ok=True)

    def _watchdog(self):
        # Windows Task Scheduler restarts a failed process, but cannot detect
        # a stalled event loop. With systemd the external watchdog owns this.
        while self.beat.wait(STALE):
            if self.closing:
                return
            self.beat.clear()
        if not self.closing:
            try:
                self.event('watchdog_timeout')
            finally:
                os._exit(70)

    def pulse(self, manager):
        rows = []
        current = coverage(manager, time.time(), self.started, rows=rows)
        self.generation = history(manager.history.db)[0]
        if current['state'] != self.summary.get('state') or self.log.failed:
            self.event('coverage', state=current['state'], failed=current['failed'],
                       partial=current['partial'], overdue=current['overdue'])
        self.summary = current
        self.issue = '运行日志写入失败，请检查目录权限和磁盘。' if self.log.failed else ''
        if self.log.failed:
            current['state'] = 'degraded'
        try:
            self._write(dict(current, history=self.generation, rows=rows))
        except OSError:
            current['state'] = 'degraded'
            self.issue = '运行状态文件写入失败，请检查目录权限和磁盘。'
            self.event('health_write_failed')

    async def supervise(self, manager):
        self.event('started', demo=self.demo, workers=manager.history.workers)
        manager.operations = self
        task = asyncio.create_task(manager.run())
        try:
            await asyncio.sleep(0)
            if task.done():
                return task.result()
            if not self.summary:
                self.pulse(manager)
            if self.service:
                if not os.environ.get('NOTIFY_SOCKET'):
                    self.guard = threading.Thread(target=self._watchdog, name='HuginnWatchdog', daemon=True)
                    self.guard.start()
                systemd('READY=1\nWATCHDOG=1')
            while True:
                done, _ = await asyncio.wait([task], timeout=INTERVAL)
                if done:
                    return task.result()
                if manager.issue:
                    manager.snapshot()
                else:
                    self.pulse(manager)
                if self.service:
                    self.beat.set()
                    systemd('WATCHDOG=1')
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.guard:
            self.closing = True
            self.beat.set()
            self.guard.join()
        clean = exc_type in (None, KeyboardInterrupt, asyncio.CancelledError)
        status = 'stopped' if clean else 'failed'
        self.event(status, error=None if clean else exc_type.__name__)
        try:
            self._write(dict(schema=SCHEMA, demo=self.demo, generated_at=stamp(time.time()),
                             history=self.generation, state=status))
        except OSError:
            self.event('health_write_failed')
        finally:
            self.log.close()
