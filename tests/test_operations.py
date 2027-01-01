"""Service checks with temporary state, private loopback and no live sites."""
import asyncio
from contextlib import closing, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from collector.manager import Manager
from collector.operations import Operations, coverage, health_check
from collector.sessions import Sessions
from collector.watch import History


APP = Path(__file__).resolve().parents[1]
SOURCE = dict(name='sensitive name', track='links', url='https://sample.example.org/private', interval_minutes=15)
PAGE = dict(status='ok', method='static', links=[dict(title='private title', url='https://sample.example.org/t')])
SECRET = 'private-message@example.org'


class Folder:
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.root / 'sources.json'
        self.folder = self.root / 'out' / 'monitor'
        self.folder.mkdir(parents=True)
        self.database = self.folder / 'state.sqlite3'
        self.config.write_text(json.dumps([SOURCE]), encoding='utf-8')
        self.log = self.folder / 'operations.jsonl'

    def events(self):
        return [json.loads(s)['event'] for s in self.log.read_text(encoding='utf-8').splitlines()]


class HealthTests(Folder, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.history = self.enterContext(closing(History(self.database)))
        self.history.sessions = Sessions()
        self.manager = Manager(self.config, self.history)
        self.ops = self.enterContext(Operations(self.folder, False))
        self.manager.operations = self.ops

    def test_coverage_uses_only_enabled_sources_and_distinguishes_partial_results(self):
        m = self.manager
        items = [dict(SOURCE, name='source'+str(i), url=SOURCE['url']+str(i)) for i in range(6)]
        items[-1]['enabled'] = False
        m.sources = items
        now = time.time()
        self.history.record(items[0], PAGE, now - 1250)
        self.history.record(items[1], dict(PAGE, skipped_origins=True), now)
        self.history.record(items[2], dict(status='blocked', message=SECRET), now)
        self.history.record(items[3], PAGE, now)
        self.assertEqual(coverage(m, now, now)['state'], 'paused')
        m.running = True
        original = self.history.status

        def waiting(src):
            meta = original(src)
            if src is items[3]:
                meta.update(site_wait='limited', next_check=now + 300)
            return meta

        with patch.object(self.history, 'status', waiting):
            data = coverage(m, now, now - 500)
        self.assertEqual(data['state'], 'degraded')
        self.assertEqual(data['enabled'], 5)
        self.assertEqual([data[k] for k in ('ok','failed','partial','waiting','pending','overdue')], [1,1,1,1,1,2])
        self.assertNotIn(SECRET, str(data))

    def test_health_is_read_only_and_rejects_old_future_demo_and_invalid_files(self):
        self.assertEqual(health_check(self.folder, False)[0], 2)
        self.manager.running = True
        self.manager.snapshot()
        code, data = health_check(self.folder, False)
        self.assertEqual((code, data['state']), (1, 'pending'))
        now = time.time()
        self.history.record(self.manager.sources[0], PAGE, now)
        self.manager.snapshot()
        self.assertEqual(health_check(self.folder, False)[0], 0)
        self.assertEqual(health_check(self.folder, True)[0], 2)
        # A restart must not mark old successful checks as fresh.
        self.assertEqual(coverage(self.manager, now+1250, now+1250)['state'], 'degraded')
        for offset in (-20, 121):
            code, data = health_check(self.folder, False, now=now+offset)
            self.assertEqual((code, data['state']), (2, 'stale'))
        for value in (b'not json', b'{}', json.dumps(dict(self.ops.summary, failed=1)).encode(),
                      json.dumps(dict(self.ops.summary, demo=True)).encode()):
            path = self.folder / 'health.json'
            path.write_bytes(value)
            self.assertEqual(health_check(self.folder, False)[0], 2)
            self.assertEqual(path.read_bytes(), value)

    def test_redaction_rotation_and_log_failure(self):
        src = self.manager.sources[0]
        self.history.record(src, dict(status='blocked', message=SECRET), time.time())
        self.ops.log.maxBytes = 320
        for _ in range(15):
            self.ops.checked(src, self.history.status(src))
        files = list(self.folder.glob('operations.jsonl*'))
        self.assertEqual(len(files), 4)
        for f in files:
            text = f.read_text()
            self.assertIn(src['source_id'], text)
            for value in (SECRET, src['name'], src['url'], 'private'):
                self.assertNotIn(value, text)
            if os.name == 'posix':
                self.assertEqual(f.stat().st_mode & 0o077, 0)
        with redirect_stderr(StringIO()), patch.object(self.ops.log, 'doRollover', side_effect=OSError(SECRET)):
            self.ops.log.maxBytes = 1
            self.manager.snapshot()
        self.assertIn('日志写入失败', self.manager.state()['issue'])
        self.manager.snapshot()
        self.assertFalse(self.manager.state()['issue'])

    async def test_report_and_health_write_error_recovers_without_new_content(self):
        m = self.manager
        calls = []
        def flaky(report):
            calls.append(report)
            if len(calls) == 1:
                raise OSError(SECRET)
        m.publish = flaky
        with patch('collector.operations.INTERVAL', .01):
            task = asyncio.create_task(self.ops.supervise(m))
            try:
                async with asyncio.timeout(3):
                    while len(calls) < 2:
                        await asyncio.sleep(.01)
                self.assertFalse(m.issue)
                self.assertEqual(len(calls), 2)
                self.assertIn('report_write_failed', self.events())
                self.assertIn('report_recovered', self.events())
                self.assertNotIn(SECRET, self.log.read_text())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        with patch.object(self.ops, '_write', side_effect=OSError(SECRET)):
            m.snapshot()
            self.assertIn('状态文件写入失败', m.state()['issue'])
        m.snapshot()
        self.assertFalse(m.state()['issue'])

    async def test_burst_batches_offline_files_without_delaying_database_or_log(self):
        m = self.manager
        m.demo = m.running = True
        snapshots = []
        m.publish = snapshots.append
        m.sources = [dict(src, name=str(i), url=src['url']+str(i)) for src in m.sources for i in range(3)]
        await asyncio.gather(*(m.execute(('check', src)) for src in m.sources))
        self.assertTrue(all(self.history.status(src)['status'] == 'ok' for src in m.sources))
        self.assertEqual(self.events(), ['check']*3)
        self.assertEqual(snapshots, [])
        pending = m._pending_snapshot
        m.snapshot()
        self.assertTrue(pending.cancelled())
        self.assertEqual(len(snapshots), 1)

    async def test_watchdog_exits_only_for_event_loop_failure(self):
        m = self.manager
        with (patch.dict(os.environ, NOTIFY_SOCKET=''), redirect_stderr(StringIO()),
              patch('collector.operations.INTERVAL', .01), patch('collector.operations.STALE', .5),
              Operations(self.folder, False, service=True) as ops,
              patch('collector.operations.os._exit') as terminate):
            task = asyncio.create_task(ops.supervise(m))
            try:
                await asyncio.sleep(.08)
                self.assertTrue(ops.guard.is_alive())
                self.assertFalse(terminate.called)
                with self.assertRaisesRegex(ValueError, '后台服务'):
                    await m.dispatch(dict(action='verify', version=m.catalog.version, name=m.sources[0]['name']))
                ops.beat.wait = lambda _: False
                ops.beat.set()
                await asyncio.to_thread(ops.guard.join, 1)
                terminate.assert_called_once_with(70)
                self.assertIn('watchdog_timeout', self.events())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


class ServiceTests(Folder, unittest.TestCase):
    def command(self, *options):
        return [sys.executable, str(APP / 'manage.py'), '--out', str(self.root / 'out'), *options]

    def test_startup_failure_excludes_config_and_logs_a_nonzero_result(self):
        self.config.write_text(json.dumps([dict(SOURCE, url=SECRET)]))
        proc = subprocess.run(self.command('--service','--config',str(self.config),'--port','0'),
                              capture_output=True, timeout=10)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn(SECRET.encode(), proc.stderr + proc.stdout + self.log.read_bytes())
        self.assertIn('failed', self.events())
        code, data = health_check(self.folder, False)
        self.assertEqual((code, data['state']), (2, 'failed'))

    @unittest.skipUnless(sys.platform.startswith('linux'), 'systemd 通知需要 Linux')
    def test_service_notify_hard_kill_restart_and_graceful_shutdown(self):
        self.config.write_text(json.dumps([dict(SOURCE, enabled=False)]))
        addr = str(self.root / 'notify')
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
            notify.bind(addr)
            notify.settimeout(10)

            def start():
                p = subprocess.Popen(self.command('--service','--port','0','--config',str(self.config)),
                                     env=dict(os.environ, NOTIFY_SOCKET=addr),
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.addCleanup(self.finish, p)
                self.assertIn(b'READY=1\nWATCHDOG=1', notify.recv(100))
                return p

            p = start()
            result = subprocess.run(self.command('--health'), capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)['state'], 'paused')
            with closing(History(self.database)) as store:
                store.record(SOURCE, PAGE, time.time())
                with store.db:
                    store.db.execute('UPDATE manager SET running=1')
            p.kill()
            p.communicate(timeout=10)
            restarted = start()
            self.assertEqual(health_check(self.folder, False)[1]['state'], 'idle')
            restarted.terminate()
            out, err = restarted.communicate(timeout=10)
            self.assertEqual(restarted.returncode, 0, err)
            self.assertNotIn(b'private', out + err)
            self.assertEqual(self.events().count('started'), 2)
            self.assertEqual(health_check(self.folder, False)[1]['state'], 'stopped')
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(db.execute('SELECT count(*) FROM documents').fetchone(), (1,))

    @staticmethod
    def finish(p):
        if p.poll() is None:
            p.kill()
            p.communicate(timeout=10)
