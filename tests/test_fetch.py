"""End-to-end checks using loopback only. No outside hosts are contacted."""
import gzip
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from collector.access import MAX_HTML
from collector.demo import LIST, ITEMS
from collector.fetch import collect
from grab import arguments, main


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path
        self.server.hits.append(path)
        self.server.cookies.append(self.headers.get('Cookie'))
        status, mime, headers = 200, 'text/html; charset=UTF-8', {}
        body = '<main>经济研究<a href="note.pdf">报告原文</a></main>'
        if path == '/robots.txt':
            body, mime = self.server.robots, 'text/plain'
            if body is None:
                body, status = '', 404
        elif path == '/jump':
            status, headers['Location'] = 301, '/home'
        elif path == '/jump-denied':
            status, headers['Location'] = 302, '/private'
        elif path == '/jump-host':
            status, headers['Location'] = 302, 'http://127.0.0.1:1/'
        elif path == '/jump-token':
            status, headers['Location'] = 302, '/auth?access_token=private-marker'
        elif path == '/bad':
            status = 403
        elif path == '/backend':
            status, body = 503, '<title>Verify you are human</title>'
            headers['Retry-After'] = '1'
        elif path == '/gate':
            body = '<title>Just a moment...</title><div id="root"></div><script>0</script>'
        elif path == '/later':
            status, headers['Retry-After'] = 429, '90'
        elif path == '/short' and self.server.hits.count('/short') == 1:
            status, headers['Retry-After'] = 429, '1'
        elif path == '/cn':
            mime = 'text/html'
            body = gzip.compress(('<meta charset=gb2312>' + body).encode('gbk'))
            headers['Content-Encoding'] = 'gzip'
        elif path == '/large':
            body = gzip.compress(b'X' * (MAX_HTML + 1))
            headers['Content-Encoding'] = 'gzip'
        elif path == '/report':
            mime, body = 'application/pdf', b'%PDF-1.7'
        elif path == '/js':
            body = LIST
        elif path == '/list':
            body, mime = ITEMS, 'application/json'
        elif path == '/scroll':
            body = """<main style="min-height:2400px">第一行</main><script>
                window.addEventListener('scroll', () => {
                  document.querySelector('main').innerHTML = '滚动后内容';
                }, {once:true});
                </script>"""
        elif path == '/empty':
            body = '<body></body>'
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Set-Cookie', 'session=ignored')
        for name, header in headers.items():
            self.send_header(name, header)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else body.encode())

    def log_message(self, *args):
        pass


class FetchTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = ThreadingHTTPServer(('127.0.0.1', 0), Site)
        cls.base = 'http://127.0.0.1:%d' % cls.site.server_port
        cls.worker = threading.Thread(target=cls.site.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.site.shutdown()
        cls.site.server_close()
        cls.worker.join()

    def setUp(self):
        self.site.hits, self.site.cookies = [], []
        self.site.robots = 'User-agent: *\nDisallow: /private'

    async def one(self, path, **kwargs):
        results = [item async for item in collect([dict(url=self.base + path, **kwargs)], local=True)]
        return results[0]

    async def test_static_redirect_cookie_pdf(self):
        row = await self.one('/jump')
        self.assertEqual(row['method'], 'static')
        self.assertEqual(row['text'], '经济研究报告原文')
        self.assertEqual(row['links'][0]['url'], self.base + '/note.pdf')
        self.assertEqual(row['url'], self.base + '/home')
        self.assertEqual(self.site.hits, ['/robots.txt', '/jump', '/home'])
        self.assertFalse(any(self.site.cookies))

    async def test_attachment_does_not_pause_the_site(self):
        sources = [dict(url=self.base + path) for path in ('/report', '/home')]
        rows = [row async for row in collect(sources, local=True)]
        self.assertEqual([r['status'] for r in rows], ['blocked', 'ok'])
        self.assertEqual(self.site.hits, ['/robots.txt', '/report', '/home'])

    async def test_limited_batch_pauses_origin(self):
        sources = [dict(url=self.base + path) for path in ('/later', '/home')]
        rows = [row async for row in collect(sources, local=True)]
        self.assertEqual([r['status'] for r in rows], ['limited', 'limited'])
        self.assertEqual(rows[0]['retry_after_seconds'], 90)
        self.assertEqual(self.site.hits, ['/robots.txt', '/later'])

    async def test_one_short_retry(self):
        row = await self.one('/short')
        self.assertEqual((row['status'], row['retries']), ('ok', 1))
        self.assertEqual(self.site.hits, ['/robots.txt', '/short', '/short'])

    async def test_robots_check_every_target(self):
        self.assertEqual((await self.one('/private'))['status'], 'robots')
        self.assertEqual((await self.one('/jump-denied'))['status'], 'robots')
        self.assertNotIn('/private', self.site.hits)
        self.site.robots = 'User-agent: ResearchPageBot\nCrawl-delay: 60'
        self.assertEqual((await self.one('/deny-slow'))['status'], 'limited')
        self.assertNotIn('/deny-slow', self.site.hits)

    async def test_no_browser_for_error_or_challenge(self):
        with patch('collector.fetch.render', side_effect=AssertionError):
            for path in ('/gate', '/bad', '/backend', '/report', '/jump-host', '/jump-token'):
                with self.subTest(path=path):
                    row = await self.one(path, mode='browser')
                    self.assertEqual(row['status'], 'blocked')
                    self.assertNotIn('text', row)
                    self.assertNotIn('private-marker', str(row))
                    self.assertEqual(row['retries'], 0)
            for path in ('/empty', '/large', '/js'):
                self.assertEqual((await self.one(path, mode='static'))['status'], 'layout')

    async def test_dynamic_reuses_initial_document(self):
        row = await self.one('/js')
        self.assertEqual(row['status'], 'ok', row)
        self.assertEqual(row['reason'], 'dynamic')
        self.assertEqual(row['links'][0]['title'], '货币政策与家庭消费')
        self.assertEqual(self.site.hits, ['/robots.txt', '/js', '/list'])
        self.assertFalse(any(self.site.cookies))

    async def test_robots_on_dynamic_data(self):
        self.site.robots = 'User-agent: *\nDisallow: /list'
        row = await self.one('/js', selector='article')
        self.assertEqual(row['status'], 'robots', row)
        self.assertNotIn('/list', self.site.hits)

    async def test_scroll(self):
        row = await self.one('/scroll', scrolls=1)
        self.assertEqual(row.get('text'), '滚动后内容', row)

    async def test_legacy_charset(self):
        self.site.robots = None
        row = await self.one('/cn')
        self.assertIn('经济研究', row['text'])

    async def test_bad_url_or_invalid_selector_before_get(self):
        for path in ('/report.PDF', '/x?token=private-marker'):
            row = await self.one(path)
            self.assertEqual(row['status'], 'blocked')
            self.assertNotIn('private-marker', str(row))
        self.assertEqual((await self.one('/home', selector='['))['status'], 'layout')
        self.assertEqual(self.site.hits, [])

    async def test_cli_offline_output(self):
        with tempfile.TemporaryDirectory() as root, patch('httpx.AsyncClient.send', side_effect=AssertionError):
            path = Path(root) / 'saved.html'
            args = arguments(['https://news.example.org/', '--html', str(path), '--out', root])
            path.write_text('<main>本地内容</main><script>fetch("/test")</script>', encoding='utf-8')
            self.assertEqual(await main(args), 0)
            self.assertIn('本地内容', next(Path(root).glob('*/*.txt')).read_text(encoding='utf-8'))
            path.write_text('<title>Access Denied</title>', encoding='utf-8')
            self.assertEqual(await main(args), 1)
            self.assertEqual(len(list(Path(root).glob('*/*.txt'))), 1)
            self.assertEqual(sorted(json.loads(f.read_text('utf-8'))['status']
                                    for f in Path(root).glob('*/*.json')), ['blocked', 'ok'])
