"""Trial reads use only loopback fixtures, or a mocked parser failure."""
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from collector.access import origin
from collector.sessions import Sessions
from collector.trial import trial
from collector.watch import History


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.paths.append(self.path)
        status, mime = 200, 'text/html'
        if self.path == '/robots.txt':
            mime, body = 'text/plain', 'User-agent: *\nDisallow: /private'
        elif self.path == '/limited':
            status, body = 429, 'sensitive-response'
        elif self.path == '/gate':
            status, body = 403, '<title>Security verification</title><h1>Verify you are human</h1>'
        elif self.path == '/dynamic':
            body = """<main>Loading...</main><script>
                setTimeout(() => document.querySelector('main').innerHTML =
                '<a href="/study">动态内容</a>', 100)
            </script>"""
        elif self.path == '/article':
            body = '<main>' + '公告' * 200 + '末尾不应出现</main>'
        elif self.path == '/mixed':
            body = """<main><article><a href="/report/old">精选</a></article>
                <span hidden class="ready">隐藏标记</span></main><script>
                setTimeout(() => document.querySelector('main').insertAdjacentHTML('beforeend',
                    '<span class="ready">可见标记</span>'), 600)
                setTimeout(() => document.querySelector('main').insertAdjacentHTML('beforeend',
                    '<article><a href="/report/new">最新</a><p>近期观察</p></article>'), 1400)
                </script>"""
        elif self.path == '/summaries':
            body = ('<article><a href="/report/old">观察</a><p>摘要：' + '甲' * 400 + '</p></article>'
                    '<article><a href="/report/new">展望</a></article>'
                    '<article><a href="/other">其他</a><p>其他栏目</p></article>')
        else:
            body = ('<main><a href="/info">简介</a><a href="/report/x?token=secret">私密</a>'
                    + ''.join(f'<a href="/report/{i}">研究 {i}</a>' for i in range(7)) + '</main>')
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Set-Cookie', 'test_marker=private-value; HttpOnly')
        if status == 429:
            self.send_header('Retry-After', '6400')
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


class TrialTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'
        cls.worker = threading.Thread(target=cls.server.serve_forever, args=(0.05,), daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join()

    def setUp(self):
        self.server.paths = []
        self.src = dict(name='栏目', url=self.base + '/list', interval_minutes=1,
                        track='links', selector='main', link_contains='/report/')
        self.history = History(':memory:')
        self.addCleanup(self.history.close)

    def ledger(self):
        return [self.history.db.execute('SELECT * FROM ' + table).fetchall()
                for table in ('pages', 'events', 'visible_sessions')]

    async def preview(self, path='/list', **changes):
        src = dict(self.src, url=self.base + path, **changes)
        result = await trial(src, self.history, local=True)
        self.assertEqual(set(result), {'status', 'message', 'count', 'sample', 'method', 'duration_ms'})
        self.assertIsInstance(result['duration_ms'], int)
        self.assertGreaterEqual(result['duration_ms'], 0)
        self.assertNotIn('private-value', json.dumps(result))
        return result

    async def test_filtered_preview_does_not_touch_baseline(self):
        self.history.record(self.src, dict(status='ok', links=[
            dict(title='旧研究', url=self.base + '/report/old')]), time.time())
        before = self.ledger()
        result = await self.preview()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['method'], 'static')
        self.assertEqual(result['count'], 7)
        self.assertEqual(result['sample'], [
            dict(title=f'研究 {i}', url=self.base + f'/report/{i}') for i in range(5)])
        self.assertEqual((await self.preview(min_links=8))['status'], 'layout')
        self.assertEqual((await self.preview(link_contains='/absent/'))['status'], 'layout')
        self.assertEqual(self.ledger(), before)

    async def test_dynamic_and_text_preview(self):
        self.src.pop('link_contains')
        result = await self.preview('/dynamic', wait_for='main a')
        self.assertEqual((result['status'], result['method']), ('ok', 'browser'))
        self.assertEqual(result['sample'][0]['title'], '动态内容')
        result = await self.preview('/article', track='text')
        self.assertGreater(result['count'], 400)
        self.assertEqual(result['sample'][0]['title'], '公告' * 90)
        self.assertNotIn('末尾不应出现', str(result))
        self.assertEqual(self.ledger(), [[], [], []])

    async def test_mixed_listing_waits_for_visible_target_and_configured_delay(self):
        options = dict(selector='article a', item_selector='article', summary_selector='p')
        fixed = await self.preview('/mixed', **options, wait_seconds=2)
        self.assertEqual((fixed['method'], fixed['count']), ('browser', 2), fixed)
        self.assertEqual(fixed['sample'][1]['summary'], '近期观察')
        with tempfile.TemporaryDirectory() as root:
            async with Sessions(test_root=Path(root)) as sessions:
                self.history.sessions = sessions
                for session in (False, True):
                    result = await self.preview('/mixed', **options, session=session,
                                                wait_for='.ready', wait_seconds=1)
                    self.assertEqual(result['method'], 'session' if session else 'browser')
                    self.assertEqual(result['sample'], fixed['sample'], result)
        self.assertEqual(self.server.paths.count('/mixed'), 3)
        self.assertEqual(self.ledger(), [[], [], []])

    async def test_summary_preview_is_filtered_bounded_and_does_not_open_articles(self):
        options = dict(selector='article a', item_selector='article', summary_selector='p')
        result = await self.preview('/summaries', **options)
        self.assertEqual(result['count'], 2)
        self.assertIn('1 条含列表摘要', result['message'])
        self.assertEqual(result['sample'][0]['summary'], '甲' * 350)
        self.assertNotIn('summary', result['sample'][1])
        self.assertNotIn('其他栏目', str(result))
        self.assertEqual(self.server.paths, ['/robots.txt', '/summaries'])
        options['summary_selector'] = '.nonexistent'
        missing = await self.preview('/summaries', **options)
        self.assertIn('未匹配到摘要', missing['message'])
        self.assertEqual((missing['status'], missing['count']), ('ok', 2))
        self.assertEqual(self.ledger(), [[], [], []])

    async def test_robots_and_shared_rate_limit(self):
        self.assertEqual((await self.preview('/private'))['status'], 'robots')
        self.assertEqual(self.server.paths, ['/robots.txt'])
        result = await self.preview('/limited')
        self.assertEqual(result['status'], 'limited')
        self.assertNotIn('sensitive-response', str(result))
        held = self.history.hold(origin(self.base), time.time())
        self.assertGreaterEqual(held.retry_after, 6398)
        before = self.history.db.execute('SELECT * FROM holds').fetchall()
        self.assertEqual((await self.preview())['status'], 'limited')
        self.assertNotIn('/list', self.server.paths)
        self.assertEqual(self.history.db.execute('SELECT * FROM holds').fetchall(), before)
        self.assertEqual(self.ledger(), [[], [], []])

    async def test_blocked_hold_and_scheduled_backoff(self):
        self.history.record(self.src, dict(status='limited', retry_after_seconds=9999), time.time())
        before = self.ledger()
        self.assertEqual((await self.preview())['status'], 'limited')
        self.assertFalse(self.server.paths)
        self.assertEqual((await self.preview('/gate'))['status'], 'blocked')
        self.assertEqual((await self.preview('/article'))['status'], 'blocked')
        self.assertNotIn('/article', self.server.paths)
        self.assertEqual(self.ledger(), before)

    async def test_session_reused_but_trial_verification_tab_closed(self):
        with tempfile.TemporaryDirectory() as root:
            async with Sessions(test_root=Path(root)) as sessions:
                self.history.sessions = sessions
                result = await self.preview(session=True)
                self.assertEqual((result['status'], result['method']), ('ok', 'session'))
                self.assertEqual(result['count'], 7)
                context = sessions.contexts[origin(self.base)]
                idle = context.pages[0]
                result = await self.preview('/gate', session=True)
                self.assertEqual(result['status'], 'verification')
                self.assertIn('保存信源', result['message'])
                self.assertFalse(result['sample'])
                self.assertEqual(sessions.pending, {})
                self.assertEqual(context.pages, [idle])
                self.assertEqual(self.ledger(), [[], [], []])

    async def test_existing_pending_page_untouched(self):
        with tempfile.TemporaryDirectory() as root:
            async with Sessions(test_root=Path(root)) as sessions:
                self.history.sessions = sessions
                job = type('Pending', (), {'src': self.src})()
                sessions.pending[self.src['name']] = job
                for change in (dict(name='其他'), dict(session=True), dict(name='其他', session=True)):
                    result = await self.preview('/gate', **change)
                    self.assertEqual(result['status'], 'busy')
                    self.assertIs(sessions.pending[self.src['name']], job)
                self.assertEqual(self.server.paths, [])

    async def test_unexpected_error_not_exposed(self):
        with patch('collector.trial.fetch_page', side_effect=RuntimeError('secret detail')):
            result = await self.preview()
        self.assertEqual(result['status'], 'error')
        self.assertNotIn('secret', str(result))
        self.assertEqual(self.ledger(), [[], [], []])
