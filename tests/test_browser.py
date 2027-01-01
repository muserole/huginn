"""Local-only browser integration tests. No external sites or user credentials."""
import asyncio
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import httpx

from collector.access import origin
from collector.browser import _PageFetch, _wait, render
from collector.common import Failure

PAGES = {
    '/responsive': """<a hidden href="/mobile">移动端</a><main>Loading</main><script>
        setTimeout(() => document.querySelector('main').innerHTML =
            '<a href="/desktop">公开条目</a>', 250)
    </script>""",
    '/delayed': '''<main>加载中…</main><script>
        setTimeout(async () => {
          const data = await (await fetch('/data')).json()
          document.querySelector('main').innerHTML = '<article>'+data.title+'</article>'
        }, 750)
    </script>''',
    '/data': '{"title":"经济展望"}',
    '/list': '''<script src="http://127.0.0.1:18011/script.js"></script><main><article>First</article></main>
        <button onclick="more()">More</button>
        <script>
          let count = 0;
          async function more() {
            const response = await fetch('/more' + (++count));
            document.querySelector('main').insertAdjacentHTML('beforeend', await response.text())
          }
        </script>''',
    '/more1': '<article>Second</article>',
    '/more2': '<article>Third</article>',
    '/gate': '<title>Just a moment...</title><main>Wait for verification</main>',
    '/busy': '<h1>Verify you are human</h1>',
    '/challenge': '''<main>Results</main><script>
        setTimeout(() => document.title = 'Verify you are human', 100)
    </script>''',
    '/limited': '<main>Results</main><script>fetch("/api")</script>',
    '/restricted': '''<link rel="stylesheet" href="/missing.css">
        <main>Results</main><script>
          fetch('/secret', {method:'POST'}).catch(() => {})
          fetch('/file.PDF?download=1').catch(() => {})
          fetch('/redirect').catch(() => {})
          fetch('/allowed', {headers:{Authorization: 'test'}})
          new WebSocket('ws://' + location.host + '/socket')
        </script>''',
    '/allowed': '<p>Okay</p>',
}


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append((self.path, self.headers))
        if self.path == '/api':
            self.send_response(429)
            self.send_header('Retry-After', '91')
        elif self.path == '/busy':
            self.send_response(503)
        elif self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', '/rejected')
        else:
            self.send_response(200 if self.path in PAGES else 404)
        ctype = 'application/json' if self.path == '/data' else 'text/html'
        self.send_header('Content-Type', ctype + '; charset=utf-8')
        self.send_header('Set-Cookie', 'session=example')
        self.end_headers()
        self.wfile.write(PAGES.get(self.path, '').encode())

    do_POST = do_GET

    def log_message(self, *args):
        pass


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
        cls.base = 'http://127.0.0.1:%d' % cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.server.requests = []

    async def fetch(self, path, **kwargs):
        return await render({'url': self.base + path, **kwargs}, 'TestMonitor/1.0', local=True)

    async def test_wait_skips_hidden_first_copy(self):
        html = await self.fetch('/responsive', wait_for='a[href]', timeout=5)
        self.assertIn('公开条目', html)

    async def test_delayed_data_with_no_selector(self):
        html = await self.fetch('/delayed')
        self.assertIn('<article>经济展望</article>', html)
        self.assertEqual(['/delayed', '/data'], [p for p, _ in self.server.requests])

    async def test_limited_load_more_and_policy_calls(self):
        seen = []

        class Policy:
            async def before(self, url):
                seen.append(urlsplit(url).path)

        skipped = set()
        html = await self.fetch('/list', wait_for='article', more='button', max_clicks=2,
                                _access=Policy(), _skipped_origins=skipped)
        self.assertEqual({'http://127.0.0.1:18011'}, skipped)
        self.assertIn('<article>Third</article>', html)
        self.assertEqual(['/list', '/more1', '/more2'], seen)

    async def test_verification_at_entry_and_after_js(self):
        for path in ('/gate', '/challenge', '/busy'):
            with self.subTest(path=path), self.assertRaises(Failure) as exc:
                await self.fetch(path, wait_for='article')
            self.assertEqual(exc.exception.kind, 'blocked')

    async def test_rate_limit_on_subrequest(self):
        with self.assertRaises(Failure) as exc:
            await self.fetch('/limited', wait_for='main')
        self.assertEqual(exc.exception.kind, 'limited')
        self.assertEqual(exc.exception.retry_after, 91)

    async def test_blocked_methods_and_no_redirects(self):
        with self.assertRaises(Failure) as exc:
            await self.fetch('/restricted', wait_for='main')
        self.assertEqual(exc.exception.kind, 'layout')
        paths = [p for p, _ in self.server.requests]
        self.assertIn('/redirect', paths)
        self.assertFalse(set(paths) - {'/restricted', '/missing.css', '/redirect', '/allowed'})
        for _, headers in self.server.requests:
            self.assertNotIn('Cookie', headers)
            self.assertNotIn('Authorization', headers)

    async def test_config_limits(self):
        for kwargs in ({'scrolls': 4}, {'max_clicks': 2}, {'timeout': 80}):
            with self.assertRaises(Failure):
                await self.fetch('/list', **kwargs)
        with self.assertRaises(Failure):
            await render({'url': self.base}, 'TestMonitor/1.0')
        self.assertEqual(self.server.requests, [])


class BrowserCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_outer_timeout_drains_blocked_routes_before_returning(self):
        # Serve the page in memory and stop at the policy check, before HTTP.
        started, stuck = asyncio.Event(), asyncio.Event()
        tasks = []

        async def before(url):
            tasks.append(asyncio.current_task())
            if len(tasks) == 4:
                started.set()
            await stuck.wait()

        page = b'<main>Ready</main><script>for(let i=0;i<6;i++)fetch("/slow/"+i)</script>'
        source = dict(url='http://127.0.0.1:18010/', wait_for='main',
                      _document=({'content-type': 'text/html'}, page),
                      _access=SimpleNamespace(before=before))
        task = asyncio.create_task(render(source, 'TestMonitor/1.0', local=True))
        try:
            await asyncio.wait_for(started.wait(), 5)
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(task, 0.05)
            self.assertTrue(all(t.done() for t in tasks))
            self.assertEqual(len(tasks), 4)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_parallel_failure_pauses_only_the_rejecting_origin(self):
        site, cdn = 'https://bank.example.org/', 'https://cdn.example.org/'
        access = SimpleNamespace(paused={})
        fetcher = _PageFetch(dict(url=site, resource_origins=[cdn], _access=access), None, False)
        started, ready = asyncio.Event(), asyncio.Event()

        async def fetch(url, kind):
            if url == cdn:
                raise Failure('blocked', '验证页', pause=True)
            started.set()
            await ready.wait()
            return {}, b'data'

        def route(url):
            request = SimpleNamespace(method='GET', resource_type='fetch', url=url)
            return SimpleNamespace(request=request, abort=AsyncMock(), fulfill=AsyncMock())

        fetcher.fetch = fetch
        good, denied = route(site), route(cdn)
        pending = asyncio.create_task(fetcher.handle(good))
        await started.wait()
        await fetcher.handle(denied)
        ready.set()
        await pending
        good.fulfill.assert_not_awaited()
        self.assertEqual(set(access.paused), {origin(cdn)})
        self.assertEqual(fetcher.problem.origin, origin(cdn))

    async def test_subresource_verification_cannot_be_ignored(self):
        url = 'https://bank.example.org/'
        gate = b'<title>Verify you are human</title>'
        for kind, status, headers, body in (
            ('fetch', 200, {'Content-Type': 'application/json'}, gate),
            ('xhr', 200, {'Content-Type': 'text/plain'}, b'Access denied'),
            ('stylesheet', 404, {'cf-mitigated': 'challenge'}, b''),
            ('stylesheet', 410, {'Content-Type': 'text/html'}, gate),
        ):
            def reply(request):
                return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))

            with self.subTest(kind=kind, status=status):
                async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
                    fetcher = _PageFetch(dict(url=url, _access=SimpleNamespace(before=AsyncMock())),
                                         client, False)
                    with self.assertRaises(Failure) as exc:
                        await fetcher.fetch(url, kind)
                self.assertEqual(exc.exception.kind, 'blocked')
                self.assertTrue(exc.exception.pause)

    async def test_resource_started_during_visibility_check_prevents_early_success(self):
        fetcher = _PageFetch(dict(url='https://bank.example.org/'), None, False)
        page = AsyncMock()
        locator = AsyncMock()
        page.locator = lambda selector: locator
        locator.filter = lambda **kwargs: SimpleNamespace(first=locator)
        locator.inner_text.return_value = 'Ready'
        page.content.side_effect = ['<main>Ready</main>'] * 2 + ['<title>Access denied</title>']

        async def visible():
            if page.content.await_count == 2:
                fetcher.active = 1
            return True

        locator.is_visible.side_effect = visible
        with patch('collector.browser.asyncio', spec=asyncio) as clock:
            clock.get_running_loop.return_value.time.side_effect = [0, 0, 0.7, 1.4]
            with self.assertRaises(Failure) as exc:
                await _wait(page, fetcher, 'main', 3)
        self.assertEqual(exc.exception.kind, 'blocked')
