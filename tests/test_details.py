"""Public article follow-up tests using loopback fixtures or a mocked fetcher."""
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import httpx

from collector.access import Access, origin
from collector.common import Failure
from collector.details import enrich


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.calls.append((self.path, self.headers.get('Cookie'), time.monotonic()))
        headers = {}
        status, mime = 200, 'text/html'
        if self.path == '/robots.txt':
            mime, body = 'text/plain', 'User-agent: *\nDisallow: /p/private'
        elif self.path == '/p/go':
            status, body = 302, ''
            headers['Location'] = '/p/story'
        elif self.path == '/p/story':
            body = ('<html><head><title>文章标题</title>'
                    '<meta property="article:published_time" content="2026-08-01T08:30:00-04:00"></head>'
                    '<body><main>无关说明<article><p>第一段</p><p>' + '正文' * 500 +
                    '</p><p>最后一段</p></article></main></body></html>')
            headers['Set-Cookie'] = 'fixture=value; Path=/'
        elif self.path == '/p/limited':
            status, body = 429, 'do not export'
            headers['Retry-After'] = '1'
        elif self.path == '/p/denied':
            status, body = 403, 'do not export'
        elif self.path == '/p/gate':
            body = '<title>Just a moment...</title>'
        elif self.path == '/p/dynamic':
            body = '''<main>Loading...</main><script>
              setTimeout(() => document.querySelector('main').innerHTML =
                '<article>动态正文</article>', 100)
            </script>'''
        elif self.path == '/p/late':
            body = '''<main>旧推荐</main><script>
              setTimeout(() => document.querySelector('main').innerHTML =
                '<article>动态正文</article>', 1900)
            </script>'''
        elif self.path == '/p/file':
            mime, body = 'application/pdf', '%PDF-1.7'
        elif self.path == '/p/missing':
            status, body = 404, 'do not export'
        else:
            body = '<main><article>普通文章</article></main>'
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


class DetailsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = ThreadingHTTPServer(('127.0.0.1', 0), Site)
        cls.base = f'http://127.0.0.1:{cls.site.server_port}'
        cls.worker = threading.Thread(target=cls.site.serve_forever, args=(0.05,), daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.site.shutdown()
        cls.site.server_close()
        cls.worker.join()

    async def asyncSetUp(self):
        self.site.calls = []
        client = httpx.AsyncClient(trust_env=False)
        self.addAsyncCleanup(client.aclose)
        self.access = Access(client, local=True)
        self.src = dict(url=self.base + '/list', track='links', selector='#papers',
                        link_contains='/p/', detail_selector='article', mode='static')
        self.enterContext(patch('collector.details._GAP', 0))

    def listing(self, *slugs):
        return dict(status='ok', links=[dict(title='列表标题', url=self.base + '/p/' + slug)
                                        for slug in slugs])

    def paths(self):
        return [path for path, _, _ in self.site.calls]

    async def test_full_article_redirect_metadata_and_limits(self):
        self.access.client.cookies.set('marker', 'must-not-leave')
        data = self.listing('old', 'go', 'go#top', 'a', 'b', 'c')
        wanted = Mock(side_effect=lambda url: not url.endswith('/old'))
        rows = await enrich(self.src, data, self.access, wanted)
        self.assertEqual([item['url'] for item in rows], [self.base + '/p/' + s for s in ('go', 'a', 'b')])
        self.assertEqual(rows[0], dict(url=self.base + '/p/go', title='文章标题', status='ok',
                                       text='第一段\n' + '正文' * 500 + '\n最后一段',
                                       published='2026-08-01T08:30:00-04:00', message=''))
        self.assertEqual(rows[1]['title'], '列表标题')
        self.assertEqual(rows[1]['text'], '普通文章')
        self.assertEqual(self.paths(), ['/robots.txt', '/p/go', '/p/story', '/p/a', '/p/b'])
        self.assertTrue(all(cookie is None for _, cookie, _ in self.site.calls))
        self.assertEqual(wanted.call_count, 4)

    async def test_no_session_or_listing_actions_and_no_external_urls(self):
        base = 'https://research.example'
        self.access.local = False
        src = dict(self.src, url=base + '/p/list', session=True, selector='#index', wait_for='a',
                   detail_limit=100, more='button', max_clicks=2, scrolls=2, mode='auto')
        skip = ['/p/list#top', '/unrelated', '/p/doc.PDF?lang=en', '/p/doc%2EXLSX',
                '/p/table.csv', '/p/data.zip#anchor', '/p/file?format=pdf', '/p/file?token=private',
                '/p/login', '/p/attachments/1', '/p/test.docx', '/p/download?id=1']
        urls = [base + path for path in skip] + [
            'https://research.example.other/p/item', 'http://research.example/p/article',
            'https://name:secret@research.example/p/unsafe', 'https://research.example:8080/p/nonstandard',
            '/p/relative', 'javascript:bad()', 'https://[malformed/p/entry']
        chosen = [base + f'/p/article/{n}' for n in range(11)]
        listing = dict(status='ok', links=[dict(url=url, title='标题') for url in urls + chosen])
        wanted = Mock(return_value=True)
        with patch('collector.details.fetch_page', return_value=dict(status='ok', text='正文')) as fetch:
            rows = await enrich(src, listing, self.access, wanted)
        self.assertEqual([r['url'] for r in rows], chosen[:10])
        self.assertEqual(wanted.call_count, 10)
        self.assertEqual(fetch.await_count, 10)
        for call in fetch.await_args_list:
            opts, access = call.args
            self.assertIs(access, self.access)
            self.assertEqual(set(opts), {'mode', 'url', 'selector'})
            self.assertEqual(opts['selector'], 'article')

    async def test_render_dynamic_content_and_default_scope(self):
        src = dict(self.src, mode='auto', session=True, wait_for='#listing a')
        rows = await enrich(src, self.listing('dynamic'), self.access, lambda _: True)
        self.assertEqual(rows[0]['text'], '动态正文', rows)
        del src['detail_selector']
        rows = await enrich(src, self.listing('a'), self.access, lambda _: True)
        self.assertEqual(rows[0]['text'], '普通文章')
        self.assertEqual(self.paths(), ['/robots.txt', '/p/dynamic', '/p/a'])

    async def test_rate_limit_stops_immediately_even_for_short_wait(self):
        rows = await enrich(self.src, self.listing('limited', 'next'), self.access, lambda _: True)
        self.assertEqual(self.paths(), ['/robots.txt', '/p/limited'])
        self.assertEqual(rows[0]['status'], 'limited')
        self.assertEqual(rows[0]['retry_after_seconds'], 1)
        self.assertIn(origin(self.base), self.access.paused)
        self.assertFalse(self.access.stop_on_limit)
        self.assertEqual(await enrich(self.src, self.listing('next'), self.access, lambda _: True), [])

    async def test_browser_waits_for_detail_selector_not_listing_title(self):
        src = dict(self.src, mode='browser', wait_for='#listing a', wait_seconds=20)
        row, = await enrich(src, self.listing('late'), self.access, lambda _: True)
        self.assertEqual((row['status'], row['text']), ('ok', '动态正文'), row)
        self.assertEqual(self.paths(), ['/robots.txt', '/p/late'])

    async def test_denials_and_robots_stop_followup(self):
        for slug, status in [('denied', 'blocked'), ('gate', 'blocked'), ('private', 'robots'),
                             ('file', 'blocked')]:
            with self.subTest(slug=slug):
                access = Access(self.access.client, local=True)
                rows = await enrich(self.src, self.listing(slug, 'next'), access, lambda _: True)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['status'], status)
                self.assertEqual(rows[0]['text'], '')
                self.assertTrue(rows[0]['message'])
        self.assertNotIn('/p/private', self.paths())
        self.assertNotIn('/p/next', self.paths())

    async def test_missing_page_and_site_delay(self):
        await self.access.before(self.src['url'])
        deadline = time.monotonic() + 0.05
        self.access.next_request[origin(self.base)] = deadline
        rows = await enrich(self.src, self.listing('missing', 'next'), self.access, lambda _: True)
        self.assertEqual([item['status'] for item in rows], ['missing', 'ok'])
        self.assertEqual(rows[0]['text'], '')
        self.assertGreaterEqual(self.site.calls[1][2], deadline)

    async def test_no_reads_on_failed_listing_or_pause(self):
        data = self.listing('next')
        wanted = Mock(return_value=True)
        self.assertEqual(await enrich(self.src, dict(data, status='layout'), self.access, wanted), [])
        self.access.paused[origin(self.base)] = Failure('blocked', '暂停')
        self.assertEqual(await enrich(self.src, data, self.access, wanted), [])
        self.assertEqual(self.paths(), [])
        wanted.assert_not_called()

    async def test_partial_error_never_returns_empty_success_or_internals(self):
        with patch('collector.details.fetch_page', side_effect=[
                dict(status='ok', text='   '), RuntimeError('private exception')]):
            rows = await enrich(self.src, self.listing('a', 'b'), self.access, lambda _: True)
        self.assertEqual([row['status'] for row in rows], ['layout', 'error'])
        self.assertNotIn('private exception', str(rows))
