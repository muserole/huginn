"""Persistent, single-writer monitoring of public web pages."""
import asyncio
import json
import math
import sqlite3
import time
from datetime import datetime, timezone

import httpx

from .access import USER_AGENT, Access, origin
from .changes import checked_snapshot
from .source_ids import assign_ids, source_id
from .common import Failure
from .fetch import fetch_page, validate
from .library import Library, key as scope_key
from .details import enrich
from .feeds import fetch_feed
from .mailbox import fetch_mail, validate_mail
from .scheduler import DEFAULT_WORKERS, Dispatcher, planned_at
from .runtime import RunLog, observation, phase, summary
from .windows import WINDOW_FIELDS, in_window, validate_windows


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec='seconds') if seconds is not None else None


def settings(rows):
    """Explicit option list keeps the offline/testing paths out of production."""
    if not isinstance(rows, list) or not rows:
        raise ValueError('需要至少一个信源。')
    strings = {'name', 'url', 'selector', 'wait_for', 'more', 'mode', 'track', 'link_contains',
               'category', 'institution', 'detail_selector', 'item_selector', 'summary_selector'}
    bounds = {'interval_minutes': (1, 43200), 'timeout': (3, 60), 'scrolls': (0, 3),
              'max_clicks': (1, 3), 'min_links': (1, 5000), 'detail_limit': (1, 10), 'wait_seconds': (0, 30)}
    names, sources, mail_accounts = set(), [], {}
    for i, raw in enumerate(rows, 1):
        prefix = f'信源 {i} '
        if not isinstance(raw, dict) or raw.get('kind', 'web') not in ('web', 'mail', 'rss'):
            raise ValueError(prefix + '信源类型无效。')
        if raw.get('kind') == 'mail':
            source = validate_mail(raw)
            account = (source['host'], source['username'], source['auth'])
            if mail_accounts.setdefault(source['secret_env'], account) != account:
                raise ValueError(prefix + '不同邮箱账号或服务器请使用不同的凭证环境变量名。')
            if source['name'] in names:
                raise ValueError(prefix + '名称重复。')
            names.add(source['name'])
            sources.append(source)
            continue
        try:
            validate_windows(raw)
        except ValueError as exc:
            raise ValueError(prefix + str(exc)) from None
        if raw.get('kind') == 'rss':
            allowed = {'source_id', 'kind', 'url', 'name', 'interval_minutes', 'category', 'institution', 'enabled', 'timeout'}
            if raw.keys() - allowed - WINDOW_FIELDS:
                raise ValueError(prefix + 'RSS 配置不能包含网页选项。')
        if raw.keys() - strings - bounds.keys() - WINDOW_FIELDS - {
                'kind', 'fulltext', 'resource_origins', 'session', 'enabled', 'source_id'}:
            raise ValueError(prefix + '含有未知配置项。')
        source = {'interval_minutes': 30, 'track': 'links', **raw}
        for field in strings & source.keys():
            if not isinstance(source[field], str) or not source[field].strip():
                raise ValueError(prefix + field + ' 要填写非空字符串。')
            source[field] = source[field].strip()
        if not source.get('name') or not source.get('url') or source['name'] in names:
            raise ValueError(prefix + '需要唯一的 name 和公开 url。')
        names.add(source['name'])
        for field, (lo, hi) in bounds.items():
            if field in source and (type(source[field]) is not int or not lo <= source[field] <= hi):
                raise ValueError(prefix + f'{field} 应为 {lo} 至 {hi} 的整数。')
        if source.get('kind') == 'rss':
            source.pop('track')
            try:
                validate(source, False)
            except Failure as exc:
                raise ValueError(prefix + exc.detail) from None
            if type(source.get('enabled', True)) is not bool:
                raise ValueError(prefix + 'enabled 只能填写 true 或 false。')
            sources.append(source)
            continue
        source.pop('kind', None)  # Preserve identities from before multi-channel support.
        if type(source.get('fulltext', False)) is not bool:
            raise ValueError(prefix + 'fulltext 只能填写 true 或 false。')
        if 'detail_limit' in source and not source.get('fulltext'):
            raise ValueError(prefix + '请先启用详情页全文。')
        if (source.get('fulltext') or source.get('detail_selector')) and source['track'] != 'links':
            raise ValueError(prefix + '正文模式已保存全文，无需抓取下一级页面。')
        if source['track'] not in ('links', 'text'):
            raise ValueError(prefix + 'track 应为 links 或 text。')
        if source['track'] == 'text' and ('min_links' in source or 'link_contains' in source):
            raise ValueError(prefix + '正文模式不支持链接筛选。')
        if 'max_clicks' in source and 'more' not in source:
            raise ValueError(prefix + '未指定加载按钮 more。')
        if 'more' in source:
            source.setdefault('max_clicks', 1)
        if source.get('mode') == 'static' and any(source.get(k) for k in ('wait_for', 'wait_seconds', 'scrolls', 'more')):
            raise ValueError(prefix + '静态模式不支持浏览器交互。')
        if type(source.get('enabled', True)) is not bool:
            raise ValueError(prefix + 'enabled 只能填写 true 或 false。')
        if type(source.get('session', False)) is not bool:
            raise ValueError(prefix + 'session 只能填写 true 或 false。')
        if source.get('session'):
            check_session(source)
        extra = source.get('resource_origins', [])
        if not isinstance(extra, list) or not all(isinstance(item, str) for item in extra):
            raise ValueError(prefix + 'resource_origins 应为来源数组。')
        try:
            validate(source, False)
        except Failure as exc:
            raise ValueError(prefix + exc.detail) from None
        sources.append(source)
    return assign_ids(sources)


def check_session(src):
    if src.get('kind', 'web') != 'web':
        raise ValueError('只有网页信源支持人工验证。')
    if src.get('more') or src.get('scrolls') or src.get('mode') == 'static':
        raise ValueError('专用浏览器只观察公开栏目，不自动点击或滚动。请移除 more、scrolls 和静态模式。')


def identity(source):
    # Display labels and timing do not invalidate an existing baseline.
    ignored = {'interval_minutes', 'timeout', 'min_links', 'category', 'institution', 'session', 'enabled',
               'fulltext', 'detail_limit', 'detail_selector', 'auth', 'secret_env',
               'item_selector', 'summary_selector', 'wait_seconds'} | WINDOW_FIELDS
    fields = {k: v for k, v in source.items() if k not in ignored and k != 'name'}
    fields['source_id'] = source_id(source)
    return encode(fields)


def labels(source):
    return dict(category=source.get('category', '未分类'),
                institution=source.get('institution') or source['name'].partition('·')[0].strip())


def summary_count(snapshot, page):
    urls = {url for url, _ in snapshot['history'][-snapshot['count']:]}
    return len({link['url'] for link in page['links']
                if isinstance(link, dict) and link.get('url') in urls and link.get('summary')})


def sample(src, snapshot, page=None):
    if src['track'] == 'links':
        current = snapshot['history'][-snapshot['count']:]
        rows = [{'title': title[:180], 'url': url} for url, title in current[:5]]
        if page and src.get('summary_selector'):
            summaries = {i.get('url'): i['summary'] for i in page.get('links', [])
                         if isinstance(i, dict) and i.get('summary')}
            for row in rows:
                if row['url'] in summaries:
                    row['summary'] = summaries[row['url']][:350]
        return rows
    return [{'title': snapshot['text'][:180], 'url': src['url']}]


def delay(source, failures, result):
    seconds = source['interval_minutes'] * 60
    status = result['status']
    if status == 'ok':
        return seconds
    if status in ('blocked', 'verification'):
        return None
    minimum = {'robots': 86400, 'limited': 900, 'missing': 21600}.get(status, 300)
    wait = min(86400, max(seconds, minimum) * 2 ** min(failures - 1, 8))
    return max(seconds, wait, result.get('retry_after_seconds', 0))


class History:
    def __init__(self, path, *, workers=DEFAULT_WORKERS):
        self.workers = workers
        self.sessions = None
        self.db = sqlite3.connect(path)
        self.library = Library(self.db)
        self.run_log = RunLog(self.db)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS pages (id TEXT PRIMARY KEY, meta TEXT, snapshot TEXT);
            CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, data TEXT);
            CREATE TABLE IF NOT EXISTS visible_sessions (source TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS holds (host TEXT PRIMARY KEY, until REAL, kind TEXT, detail TEXT);
        """)

        self._migrate_sources()

    def _migrate_sources(self):
        """Atomically move old name-based baselines and their dependent keys."""
        old = self.db.execute("""SELECT id FROM pages WHERE id NOT LIKE '%"source_id":%'""").fetchall()
        if not old:
            return
        with self.db:
            for raw, in old:
                src = json.loads(raw)
                if 'source_id' in src or 'name' not in src:
                    continue
                current = identity(src)
                self.library.migrate_source(src)
                self.db.execute('UPDATE pages SET id=? WHERE id=?', (current, raw))
                for table in ('mail_cursors', 'source_runs', 'web_failures'):
                    self.db.execute(f'UPDATE {table} SET scope=? WHERE scope=?',
                                    (scope_key(current), scope_key(raw)))
                if src.get('url'):
                    self.db.execute('UPDATE OR IGNORE visible_sessions SET source=? WHERE source=?',
                                    (encode([source_id(src), src['url']]), encode([src['name'], src['url']])))

    def close(self):
        self.db.close()

    def recent_runs(self, src):
        return self.run_log.recent(scope_key(identity(src)))

    def status(self, src):
        row = self.db.execute('SELECT meta FROM pages WHERE id=?', (identity(src),)).fetchone()
        if row:
            data = json.loads(row[0])
            data['name'] = src['name']
            data.pop('manual_at', None)
            if data.get('site_wait'):
                row = self.db.execute('SELECT until FROM holds WHERE host=?',
                                      (encode(origin(src['url'])),)).fetchone()
                if row:
                    data['next_check'] = row[0]
                    return data
                data.pop('site_wait')
                data['next_check'] = 0
            if data['status'] == 'ok':
                data['next_check'] = data['last_checked'] + src['interval_minutes'] * 60
            return data
        return dict(name=src['name'], url=src.get('url', ''), track=src.get('track', 'links'), status='pending',
                    last_checked=None, last_success=None, next_check=0,
                    message='', failures=0, count=0)

    def hold(self, key, now):
        row = self.db.execute('SELECT until,kind,detail FROM holds WHERE host=?', (encode(key),)).fetchone()
        if row and (row[0] is None or row[0] > now):
            seconds = None if row[0] is None else math.ceil(row[0] - now)
            exc = Failure(row[1], row[2], seconds, pause=True)
            exc.origin = key
            # Do not extend a cooldown just because another page shares this host.
            exc.held = True
            return exc

    def defer(self, src, held):
        # A sibling's refusal is not a request, an outage or a failed collection.
        meta = self.status(src)
        meta['site_wait'] = held.kind
        with self.db:
            self.db.execute("""INSERT INTO pages(id,meta) VALUES (?,?)
                            ON CONFLICT(id) DO UPDATE SET meta=excluded.meta""",
                            (identity(src), encode(meta)))

    def resume(self, src):
        meta = self.status(src)
        if meta['status'] != 'blocked' and meta.get('site_wait') != 'blocked':
            raise ValueError('该信源没有因访问限制而暂停。限流等待时间不能提前结束。')
        if src.get('kind') == 'mail':
            raise ValueError('邮件信源请先核对邮箱设置。')
        host = meta.get('blocked_origin') or origin(src['url'])
        meta.pop('site_wait', None)
        meta.update(next_check=0, message='已安排重新检查。')
        with self.db:
            self.db.execute("DELETE FROM holds WHERE host=? AND kind='blocked'", (encode(host),))
            self.db.execute('UPDATE pages SET meta=? WHERE id=?', (encode(meta), identity(src)))

    def configure_sessions(self, sources, verify=None):
        """Remember opt-in by name and URL only. All website state stays in Chromium."""
        if verify is not None and verify not in {s['name'] for s in sources}:
            raise ValueError('未找到需要启动验证的信源名称。')
        for src in sources:
            if src.get('kind', 'web') != 'web':
                if src['name'] == verify:
                    raise ValueError('只有网页信源支持人工验证。')
                continue
            key = encode([source_id(src), src['url']])
            explicit = src['name'] == verify
            if explicit:
                check_session(src)
                meta = self.status(src)
                if meta['status'] == 'blocked':
                    self.resume(src)
                elif meta['status'] not in ('ok', 'pending', 'verification'):
                    if (meta['next_check'] or 0) > time.time():
                        raise ValueError('信源仍在等待下一次允许的检查时间，不能提前启动验证。')
                with self.db:
                    # A preview may have observed a verification screen before the
                    # first scheduled check. Only an explicit human-confirmed
                    # request can clear a blocked hold. Preserve every timed hold.
                    self.db.execute("DELETE FROM holds WHERE host=? AND kind='blocked' AND until IS NULL",
                                    (encode(origin(src['url'])),))
                    self.db.execute('INSERT OR IGNORE INTO visible_sessions VALUES (?)', (key,))
                src['session'] = True
            elif src.get('session') is False:
                with self.db:
                    self.db.execute('DELETE FROM visible_sessions WHERE source=?', (key,))
            elif self.db.execute('SELECT 1 FROM visible_sessions WHERE source=?', (key,)).fetchone():
                check_session(src)
                src['session'] = True
            if self.status(src)['status'] == 'verification' and not src.get('session'):
                self.record(src, dict(status='blocked', message='专用窗口已停止。'), time.time())
        self.force = verify
        # Pick up unresolved pages left by an older version before the first new visit.
        with self.db:
            for src in sources:
                if src.get('kind', 'web') != 'web' or not src.get('enabled', True):
                    continue
                meta = self.status(src)
                if meta['status'] in ('ok', 'pending') or not meta.get('last_checked'):
                    continue
                scope = identity(src)
                if not self.db.execute("SELECT 1 FROM web_failures WHERE scope=? AND part='page' "
                                       "AND recovered_at IS NULL", (scope_key(scope),)).fetchone():
                    self.library.incident(src, scope, 'page', src['url'], meta, meta['last_checked'])

    def remember_holds(self, src, pauses, now):
        with self.db:
            self._write_holds(src, pauses, now, 1)

    def _write_holds(self, src, pauses, now, failures):
        for host, exc in (pauses or {}).items():
            if not exc.pause:
                continue
            if getattr(exc, 'held', False):
                continue
            ttl = delay(src, max(1, failures), dict(
                status=exc.kind, retry_after_seconds=exc.retry_after or 0))
            self.db.execute('INSERT OR REPLACE INTO holds VALUES (?,?,?,?)',
                            (encode(host), None if ttl is None else now + ttl, exc.kind, exc.detail))

    def _compare(self, src, result):
        row = self.db.execute('SELECT snapshot FROM pages WHERE id=?', (identity(src),)).fetchone()
        previous = json.loads(row[0]) if row and row[0] else None
        snapshot, changes = checked_snapshot(src, previous, result)
        return previous, snapshot, changes

    def _events(self, src, changes, now):
        events = []
        for change in changes:
            event = dict(at=stamp(now), source=src['name'], source_id=source_id(src), **labels(src), **change)
            cursor = self.db.execute('INSERT INTO events(data) VALUES (?)', (encode(event),))
            events.append(dict(id=cursor.lastrowid, **event))
        return events

    def record(self, src, result, now, pauses=None):
        original = result
        key, meta = identity(src), self.status(src)
        meta.pop('site_wait', None)
        old_status = meta['status']
        initial = meta['last_success'] is None
        changes, snapshot = [], None
        web = src.get('kind', 'web') == 'web'
        if web and result['status'] == 'ok':
            try:
                previous, snapshot, changes = self._compare(src, result)
            except Failure as exc:
                result = dict(status=exc.kind, message=exc.detail)

        current = result['status']
        address = src.get('url', '')
        meta.update(last_checked=now, status=current)
        meta['partial'] = current == 'ok' and bool(
            result.get('skipped_origins') or any(d['status'] != 'ok' for d in result.get('details', [])))
        if current == 'verification':
            meta['message'] = result['message']
            if old_status != current:
                changes.append(dict(kind='verification', title=meta['message'], url=address))
        elif current == 'ok':
            if web:
                meta.update(count=snapshot['count'], message='已建立初始记录。' if previous is None else '')
                meta['sample'] = sample(src, snapshot)
                if src.get('summary_selector') and not summary_count(snapshot, result):
                    meta['message'] += '未匹配到列表摘要，已保留标题和链接。'
                    meta['partial'] = True
                if result.get('details'):
                    failures = sum(d['status'] != 'ok' for d in result['details'])
                    meta['message'] += f"本轮读取 {len(result['details']) - failures} 篇全文，{failures} 篇失败。"
            else:
                items = result['items']
                meta['sample'] = [] if src['kind'] == 'mail' else [
                    {'title': i['title'][:180], 'url': i.get('url', '')} for i in items[:5]]
                meta.update(count=len(items), message=result.get('message') or f'本轮读取 {len(items)} 条。')
            meta.update(last_success=now, failures=0)
            if result.get('skipped_origins'):
                meta['message'] += '部分外部资源未加载，请核对范围。'
            if old_status not in ('pending', 'ok'):
                changes.insert(0, dict(kind='recovered', title='已恢复读取', url=address))
            meta.pop('blocked_origin', None)
        else:
            meta['failures'] += 1
            meta['message'] = result.get('message', '当前无法读取，已保留上次记录。')
            if current != old_status:
                changes.append(dict(kind='unavailable', title=meta['message'], url=address))
        seconds = delay(src, meta['failures'], result)
        meta['next_check'] = None if seconds is None else now + seconds
        with self.db:
            if web:
                self.library.record_web(src, key, result, snapshot if current == 'ok' else None, now)
            elif current == 'ok':
                changes.extend(self.library.ingest(src, key, result, now, initial))
            for host, exc in (pauses or {}).items():
                if exc.pause and exc.kind == 'blocked' and current == 'blocked':
                    meta['blocked_origin'] = host
            self._write_holds(src, pauses, now, meta['failures'])
            self.db.execute('''INSERT INTO pages VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET
                                meta=excluded.meta, snapshot=COALESCE(excluded.snapshot,pages.snapshot)''',
                            (key, encode(meta), encode(snapshot) if snapshot is not None else None))
            self.run_log.append(scope_key(key), observation(src, original, meta, changes, stamp(now)))
            return self._events(src, changes, now)

    def report(self, sources, now, demo=False, *, running=True, checking=(), requested=None):
        rows, by_name, by_id, active = [], {}, {}, {}
        for src in sources:
            meta = self.status(src)
            if src.get('kind', 'web') == 'web' and src.get('enabled', True):
                active[scope_key(identity(src))] = src
            by_name[src['name']] = labels(src)
            by_id[source_id(src)] = by_name[src['name']]
            meta.update(by_name[src['name']], source_id=source_id(src),
                        kind=src.get('kind', 'web'), session=src.get('session', False))
            meta.pop('blocked_origin', None)
            if not src.get('enabled', True):
                meta.update(status='disabled', next_check=None, message='已手动停用，保留上次记录。')
            elif meta['next_check'] is not None:
                if meta.get('site_wait') and meta['next_check'] <= now:
                    meta.pop('site_wait')
                meta['next_check'] = planned_at(src, meta, now=now)
            meta.setdefault('partial', False)
            meta['phase'] = phase(meta, now, running=running, active=checking, requested=requested)
            if meta['phase'] == 'site_wait':
                meta['message'] = '同站访问受限，本栏目暂未请求。保留上次检查结果。'
            for field in ('last_checked', 'last_success'):
                meta[field] = stamp(meta[field])
            meta['next_check'] = stamp(meta['next_check'] or None) if running else None
            rows.append(meta)
        total = self.db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        events = []
        for i, raw in self.db.execute('SELECT id,data FROM events ORDER BY id DESC LIMIT 1000'):
            event = dict(id=i, **json.loads(raw))
            name = event['source']
            current = by_id.get(event['source_id']) if 'source_id' in event else by_name.get(name)
            event.update(current or labels(dict(event, name=name)))
            events.append(event)
        return dict(generated_at=stamp(now), demo=demo, sources=rows, events=events, total_events=total,
                    scheduler=summary(rows, self.workers, running),
                    failures=self.library.outstanding(active))


class WatchAccess(Access):
    """Apply persisted origin restrictions to the document and dynamic requests."""
    def __init__(self, client, history, local=False, clock=time.time):
        super().__init__(client, local)
        self.history, self.clock = history, clock

    async def before(self, url):
        held = self.history.hold(origin(url), self.clock())
        if held:
            raise held
        try:
            await super().before(url)
        except Failure as exc:
            # Failure to read the site's rules applies to all its paths.
            # A disallowed individual path, in contrast, must not pause its siblings.
            if self.paused.get(origin(url)) is exc:
                exc.pause = True
            raise


async def cycle(history, sources, *, local=False, clock=None, on_event=None):
    """One check per due source, ordered by oldest due time. No catch-up bursts."""
    clock = clock or time.time
    outcomes = {}
    sessions = history.sessions
    due = {}
    now = clock()
    for src in sources:
        poll = sessions and src['name'] in sessions.pending
        when = planned_at(src, history.status(src), getattr(history, 'force', None), now=now, poll=poll)
        if when is not None and when <= now:
            due[src['name']] = (when, src)
    if not due:
        return 0, 0
    async with httpx.AsyncClient(headers={'User-Agent': USER_AGENT, 'Accept-Encoding': 'gzip, identity'},
                                 timeout=15, trust_env=not local) as client:
        policy = Access(client, local)
        polling = {}
        batch = set(due)

        async def check_one(job):
            action, src = job
            due.pop(src['name'], None)
            poll = action == 'poll'
            now = clock()
            if src['name'] == getattr(history, 'force', None):
                history.force = None
            elif not poll and not in_window(src, now):
                return  # The window closed while waiting for a worker or another site visit.
            if not poll and src.get('kind') != 'mail':
                held = history.hold(origin(src['url']), clock())
                if held:
                    history.defer(src, held)
                    outcomes[src['name']] = 'held'
                    return
            # Never share response bodies, pauses or retry counters between jobs.
            access = WatchAccess(client, history, local, clock)
            access.rules, access.locks = policy.rules, policy.locks
            access.next_request = policy.next_request
            started = time.monotonic()
            try:
                if src.get('kind') == 'mail':
                    result = await fetch_mail(src, history.library.cursor(identity(src)))
                elif src.get('kind') == 'rss':
                    result = await fetch_feed(src, access)
                elif src.get('session'):
                    if sessions is None:
                        raise RuntimeError('专用浏览器未初始化。')
                    result = await sessions.fetch(src, access)
                    if result['status'] == 'verification':
                        polling[src['name']] = time.monotonic() + 2
                    if poll and result['status'] == 'verification':
                        return
                else:
                    result = await fetch_page(src, access)
                if src.get('fulltext') and result['status'] == 'ok' and in_window(src, clock()):
                    try:
                        history._compare(src, result)  # Only follow validated listings.
                    except Failure:
                        pass
                    else:
                        result['details'] = await enrich(src, result, access,
                            history.library.wanted(src, identity(src), clock()))
            except Exception as exc:
                # A parser error on one site must not take down the rest.
                result = dict(status='error', message=f'本页处理异常（{type(exc).__name__}），稍后重试。')
            result = dict(result, duration_ms=round((time.monotonic() - started) * 1000))
            try:
                events = history.record(src, result, clock(), access.paused)
            except (TypeError, ValueError, KeyError):
                # Invalid adapter data rolls back the entire source, including mail position.
                # Database and filesystem failures must still propagate to the operator.
                error = dict(status='error', duration_ms=result['duration_ms'],
                             message='采集结果格式异常，已保留上次记录和收取进度。')
                events = history.record(src, error, clock(), access.paused)
            outcomes[src['name']] = history.status(src)['status']
            if on_event:
                for event in events:
                    on_event(event)

        def plan():
            jobs = []
            wait = None
            # Do not leave an open verification unobserved during a large sweep.
            # The outer runner takes over when the other checks have finished.
            if sessions and sessions.pending and (
                    any(not sessions.busy(src) for _, src in due.values())
                    or any(action != 'poll' for action, _ in queue.active.values())):
                for name, job in sessions.pending.items():
                    if name in batch and name not in due and name not in queue.active:
                        delay = polling.get(name, 0) - time.monotonic()
                        if delay <= 0:
                            jobs.append(('poll', job.src))
                        else:
                            wait = delay if wait is None else min(wait, delay)
            for _, src in sorted(due.values(), key=lambda pair: pair[0]):
                if sessions and sessions.busy(src):
                    continue
                poll = sessions and src['name'] in sessions.pending
                jobs.append(('poll' if poll else 'check', src))
            return jobs, wait

        queue = Dispatcher(history.workers)
        if len(due) == 1:
            jobs, _ = plan()
            if jobs:
                await check_one(jobs[0])
        else:
            await queue.run(plan, check_one)
    return len(outcomes), sum(status != 'ok' for status in outcomes.values())
