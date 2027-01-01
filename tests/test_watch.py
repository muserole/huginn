"""All tests use synthetic inputs or a loopback-only test server."""
import json
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from collector.access import origin
from collector.sample import simulate
from collector.watch import History, cycle, settings
from monitor import arguments, exclusive, main

A = dict(name='公开研究', url='https://papers.example.org/index', track='links', interval_minutes=1)


def papers(*items):
    return dict(status='ok', links=[dict(title=t, url='https://papers.example.org/' + t)
                                    for t in items])


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.h = History(':memory:')
        self.addCleanup(self.h.close)

    def test_saved_baseline_and_event_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'events.sqlite3'
            with closing(History(path)) as store:
                self.assertEqual(store.record(A, papers('A', 'B'), 1), [])
                self.assertEqual(store.record(A, papers('B', 'A'), 2), [])
                store.record(A, dict(status='network', message='离线'), 3)
                self.assertEqual(store.record(A, dict(status='network'), 4), [])
            with closing(History(path)) as store:
                self.assertEqual(store.status(A)['last_success'], 2)
                changes = store.record(A, papers('A', 'C'), 10000)
                self.assertEqual([e['kind'] for e in changes], ['recovered', 'added'])
                self.assertEqual(changes[-1]['title'], 'C')
                self.assertEqual([e['id'] for e in store.report([A], 10000)['events']], [3, 2, 1])
                self.assertEqual(store.status(A)['failures'], 0)

    def test_no_corruption_on_partial_capture_or_change_of_settings(self):
        self.h.record(A, papers('A', 'B'), 100)
        self.h.record(dict(A, min_links=2), papers('C'), 200)
        self.assertEqual(self.h.status(A)['status'], 'layout')
        self.assertEqual(self.h.status(A)['count'], 2)
        self.assertEqual([t['title'] for t in self.h.status(A)['sample']], ['A', 'B'])
        self.h.record(A, dict(papers('E'), warning='按钮无响应'), 300)
        changes = self.h.record(dict(A, interval_minutes=15), papers('B', 'C', 'E'), 400)
        self.assertEqual([e['title'] for e in changes[1:]], ['C', 'E'])
        self.assertEqual(self.h.status(dict(A, interval_minutes=10))['next_check'], 1000)
        self.assertEqual(self.h.record(dict(A, selector='article'), papers('D'), 600), [])

    def test_config_is_checked_before_requests(self):
        entry, = settings([A])
        self.assertRegex(entry.pop('source_id'), r'^src_[0-9a-f]{24}$')
        self.assertEqual(entry, A)
        for bad in ([A, A], [], [dict(A, _access=1)], [dict(A, html='data.html')],
                    [dict(A, interval_minutes=False)], [dict(A, selector='[')],
                    [dict(A, url='http://127.0.0.1')], [dict(A, url='https://example.org/?token=secret')],
                    [dict(A, resource_origins='ftp://example.org')], [dict(A, track='text', min_links=3)],
                    [dict(A, mode='static', more='button')]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                settings(bad)

    def test_do_not_overlap(self):
        with tempfile.TemporaryDirectory() as path:
            with exclusive(Path(path)), self.assertRaises(ValueError):
                with exclusive(Path(path)):
                    self.fail('duplicate runner')
            with exclusive(Path(path)):
                pass

    def test_demo_contains_content_and_health(self):
        report = simulate()
        self.assertTrue(report['demo'])
        self.assertCountEqual([e['kind'] for e in report['events']],
                              ['added', 'changed', 'retitled', 'unavailable', 'recovered', 'unavailable'])
        self.assertIsNone(report['sources'][-1]['next_check'])
        self.assertIsNotNone(report['sources'][-1]['last_success'])


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(self.path)
        status, headers = 200, {}
        kind = 'text/html'
        body = '<main><a href="/old">Old</a></main>'
        if self.path == '/robots.txt':
            kind, body = 'text/plain', 'User-agent: *\nAllow: /'
        elif self.path == '/list' and self.server.step == 2:
            body = '<title>Just a moment...</title>'
            headers['cf-mitigated'] = 'challenge'
        elif self.path == '/list' and self.server.step == 3:
            body = '<main><a href="/old">Old</a><a href="/new">New</a></main>'
        elif self.path == '/limited':
            status, headers = 429, {'Retry-After': '5000'}
        elif self.path == '/dynamic':
            body = """<main>Loading...</main><script>
            setTimeout(()=>{document.querySelector('main').innerHTML =
               '<a href="/z">Dynamic</a>'}, 200)</script>"""
        self.send_response(status)
        self.send_header('Content-Type', kind + '; charset=UTF-8')
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


class Cycles(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Site)
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'
        cls.thread = threading.Thread(target=cls.server.serve_forever, args=(0.1,), daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.server.requests, self.server.step = [], 1
        self.h = History(':memory:')
        self.addCleanup(self.h.close)
        self.src = dict(A, url=self.base + '/list')
        self.alerts = []

    async def run_at(self, moment, *items):
        return await cycle(self.h, list(items) or [self.src], clock=lambda: moment, local=True,
                           on_event=self.alerts.append)

    async def test_captcha_pauses_but_baseline_survives(self):
        self.assertEqual(await self.run_at(100), (1, 0))
        self.assertEqual(await self.run_at(159), (0, 0))
        self.server.step = 2
        self.assertEqual(await self.run_at(160), (1, 1))
        self.assertIn('Cloudflare', self.alerts[0]['title'])
        self.assertEqual(self.h.status(self.src)['last_success'], 100)
        self.assertEqual(await self.run_at(100000), (0, 0))
        self.assertEqual(self.server.requests.count('/list'), 2)
        self.server.step = 3
        self.h.resume(self.src)
        self.assertEqual(await self.run_at(100060), (1, 0))
        self.assertEqual([e['kind'] for e in self.alerts], ['unavailable', 'recovered', 'added'])
        self.assertEqual(self.alerts[-1]['title'], 'New')

    async def test_rate_limit_survives_restart_and_applies_to_sibling(self):
        limited = dict(self.src, url=self.base + '/limited')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state'
            with closing(History(path)) as first:
                await cycle(first, [limited], clock=lambda: 100, local=True)
            with closing(History(path)) as second:
                self.assertEqual(second.status(limited)['next_check'], 5100)
                self.assertEqual(await cycle(second, [self.src], clock=lambda: 200, local=True), (1, 1))
                self.assertNotIn('/list', self.server.requests)
                self.assertEqual(second.status(self.src)['next_check'], 5100)
                with self.assertRaises(ValueError):
                    second.resume(limited)
                self.assertEqual(await cycle(second, [self.src], clock=lambda: 5101, local=True), (1, 0))
                self.assertEqual(self.server.requests.count('/list'), 1)
                self.assertIsNone(second.hold(origin(self.base), 5101))

    async def test_dynamic_first_success(self):
        source = dict(self.src, url=self.base + '/dynamic', selector='main a')
        self.assertEqual(await self.run_at(500, source), (1, 0))
        self.assertEqual(self.h.status(source)['count'], 1)
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.server.requests, ['/robots.txt', '/dynamic'])

    async def test_unexpected_parser_error_isolated(self):
        b = dict(A, name='B', url='https://b.example.org/list')
        with patch('collector.watch.fetch_page', side_effect=[RuntimeError('private-marker'), papers('title')]):
            self.assertEqual(await self.run_at(200, A, b), (2, 1))
        self.assertNotIn('private-marker', str(self.alerts))
        self.assertEqual(self.h.status(b)['status'], 'ok')

    async def test_daemon_waits_and_emits_only_one_change(self):
        # Use the real loop, database and report writer, advancing only its clock.
        now = [1_800_000_000.0]
        async def run_due(history, sources, on_event):
            return await cycle(history, sources, clock=lambda: now[0], on_event=on_event)

        async def advance(seconds):
            self.assertEqual(seconds, 60)
            now[0] += seconds
            if now[0] >= 1_800_000_180:
                raise StopAsyncIteration

        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'sources.json'
            config.write_text(json.dumps([A]), encoding='utf-8')
            args = arguments(['--config', str(config), '--out', tmp])
            result = [papers('one'), papers('one', 'two'), papers('two', 'one')]
            with (patch('collector.watch.fetch_page', side_effect=result) as fetch,
                  patch('monitor.notify') as emit, patch('monitor.cycle', run_due),
                  patch('monitor.time') as clock, patch('monitor.asyncio.sleep', advance)):
                clock.time.side_effect = lambda: now[0]
                with self.assertRaises(StopAsyncIteration):
                    await main(args)
                self.assertEqual(fetch.await_count, 3)
                emit.assert_called_once()
                self.assertEqual(emit.call_args.args[0]['title'], 'two')
            data = json.loads((Path(tmp) / 'monitor' / 'report.json').read_text(encoding='utf-8'))
            self.assertEqual([e['kind'] for e in data['events']], ['added'])
            self.assertEqual(data['sources'][0]['count'], 2)

    async def test_once_cli_emits_only_fresh_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'sources.json'
            config.write_text(json.dumps([A]), encoding='utf-8')
            args = arguments(['--once', '--config', str(config), '--out', tmp])
            with patch('collector.watch.fetch_page', return_value=papers('paper')) as fetch, \
                 patch('monitor.notify') as emit:
                self.assertEqual(await main(args), 0)
                self.assertEqual(await main(args), 0)
                self.assertEqual(fetch.await_count, 1)
                emit.assert_not_called()
            root = Path(tmp) / 'monitor'
            self.assertTrue((root / 'monitor.html').is_file())
            self.assertEqual(json.loads((root / 'report.json').read_text(encoding='utf-8'))['events'], [])
