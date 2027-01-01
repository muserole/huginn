"""Loopback only. The browser stores a harmless persistent site preference."""
import asyncio
import json
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from collector.sessions import Sessions
from collector.watch import History, cycle, identity, settings


class DemoSite(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.paths.append(self.path)
        headers = {}
        status = 200
        mime = 'text/html'
        if self.path == '/robots.txt':
            mime = 'text/plain'
            content = 'User-agent: *\nDisallow: /private'
        elif self.path == '/limited':
            status, content = 429, ''
            headers['Retry-After'] = '7100'
        elif self.path == '/deny':
            status, content = 403, '<h1>Access Denied</h1>'
        elif self.path == '/login':
            content = '<input type=password>'
        elif self.path == '/shell':
            content = '<main><a href="/help">Help</a></main><script>fetch("/deny")</script>'
        elif self.path == '/delayed':
            content = '''<main><p>Loading...</p><a href="/help">Help</a></main>
                         <template><input type=password></template>
                         <script>setTimeout(() => document.querySelector('main').innerHTML =
                         '<a href="/study">New research</a>', 1400)</script>'''
        elif self.path == '/other':
            content = '<main><a href="/other-paper">Other site</a></main>'
        elif self.path == '/list':
            has_pref = 'demo_preference=agreed' in self.headers.get('Cookie', '')
            self.server.received.append(has_pref)
            if self.server.confirmed:
                self.server.confirmed = False
                headers['Set-Cookie'] = 'demo_preference=agreed; Path=/; Max-Age=600; HttpOnly; SameSite=Lax'
            elif not has_pref or self.server.reset:
                status = 403
                content = '<title>Security verification</title><h1>Verify you are human</h1><a href="/help">Help</a>'
            if status == 200:
                content = '<main><a href="/a">One</a>'
                if self.server.second:
                    content += '<a href="/b">Two</a>'
                content += '</main>'
        else:
            status, content = 404, ''
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=UTF-8')
        self.send_header('Cache-Control', 'no-store')
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(content.encode())

    def log_message(self, *args):
        pass


class SessionsTest(unittest.IsolatedAsyncioTestCase):
    def site(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), DemoSite)
        server.paths, server.received = [], []
        server.confirmed = server.second = server.reset = False
        t = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        self.server = self.site()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.src = dict(name='公开目录', url=self.base + '/list', track='links',
                        session=True, interval_minutes=1, selector='main')
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.store = History(self.root / 'test.db')
        self.addCleanup(self.store.close)
        self.events = []

    async def run_at(self, t, *sources):
        return await cycle(self.store, sources or [self.src], local=True, clock=lambda:t,
                           on_event=self.events.append)

    async def test_background_session_reuses_approved_profile_and_stops_at_new_challenge(self):
        self.server.confirmed = True
        async with Sessions(test_root=self.root) as pool:
            self.store.sessions = pool
            await self.run_at(100)
            self.assertEqual(self.store.status(self.src)['status'], 'ok')
        async with Sessions(test_root=self.root, unattended=True) as pool:
            self.store.sessions = pool
            await self.run_at(170)
            self.assertEqual(self.server.received, [False, True])
            self.server.reset = True
            await self.run_at(240)
            meta = self.store.status(self.src)
            self.assertEqual(meta['status'], 'blocked')
            self.assertIsNone(meta['next_check'])
            self.assertIn('人工验证', meta['message'])
            self.assertFalse(pool.pending)
            self.assertEqual(self.server.received, [False, True, True])

    async def test_real_chromium_then_restart_and_expiration(self):
        async with Sessions(test_root=self.root) as pool:
            self.store.sessions = pool
            await self.run_at(100)
            first = self.store.status(self.src)
            self.assertEqual(first['status'], 'verification', first)
            self.assertIsNone(first['last_success'])
            self.assertEqual(first['failures'], 0)
            self.assertEqual([r['kind'] for r in self.events], ['verification'])
            other = self.site()
            other_src = dict(self.src, name='其他站点', session=False,
                             url=f'http://127.0.0.1:{other.server_port}/other')
            await self.run_at(110, self.src, other_src)
            self.assertEqual(self.store.status(other_src)['status'], 'ok')
            self.assertEqual(self.server.received, [False])
            page = pool.pending[self.src['name']].page
            # The test server emulates a user who finished the site's normal flow.
            # Neither the monitor nor the test looks up or injects browser cookies.
            self.server.confirmed = True
            await page.reload(wait_until='domcontentloaded')
            await self.run_at(120)
            first = self.store.status(self.src)
            self.assertEqual(first['status'], 'ok', first)
            self.assertEqual(first['count'], 1)
            self.assertEqual(pool.pending, {})
            self.assertEqual([r['kind'] for r in self.events], ['verification', 'recovered'])
            await self.run_at(181)
            self.assertEqual(self.server.received, [False, False, True])

        async with Sessions(test_root=self.root) as pool:
            self.store.sessions = pool
            self.server.second = True
            await self.run_at(250)
            self.assertEqual(self.server.received, [False, False, True, True])
            self.assertEqual(self.events[-1]['kind'], 'added')
            self.assertEqual(self.events[-1]['title'], 'Two')
            self.server.reset = True
            await self.run_at(320)
            self.assertEqual(self.store.status(self.src)['status'], 'verification')
            await pool.pending[self.src['name']].page.close()
            await self.run_at(321)
            data = self.store.status(self.src)
            self.assertEqual(data['last_success'], 250)
            self.assertEqual(data['count'], 2)
            self.assertEqual(data['status'], 'blocked')
            self.assertIsNone(data['next_check'])
            self.assertNotIn('demo_preference', str(list(self.store.db.iterdump())))
            self.assertNotIn('Help', json.dumps(self.events))

    async def test_dynamic_list_and_denied_api(self):
        async with Sessions(test_root=self.root) as pool:
            self.store.sessions = pool
            src = dict(self.src, url=self.base + '/delayed')
            await self.run_at(100, src)
            self.assertEqual(self.store.status(src)['sample'][0]['title'], 'New research')
            src = dict(self.src, url=self.base + '/shell')
            await self.run_at(200, src)
            self.assertEqual(self.store.status(src)['status'], 'blocked')
            self.assertIsNone(self.store.status(src)['last_success'])

    async def test_production_launch_is_visible_and_sandboxed(self):
        ctx = MagicMock()
        ctx.pages = [AsyncMock()]
        ctx.close = AsyncMock()
        pw = MagicMock()
        pw.stop = AsyncMock()
        launch = pw.chromium.launch_persistent_context = AsyncMock(return_value=ctx)
        with patch('collector.sessions.profile_path', return_value=self.root):
            async with Sessions() as pool:
                pool.pw = pw
                await pool._context('https://research.example.org/reports')
                await pool._context('https://research.example.org/news')
                launch.assert_awaited_once()
                self.assertTrue(launch.call_args.kwargs['chromium_sandbox'])
                self.assertFalse(launch.call_args.kwargs['headless'])
                self.assertFalse(launch.call_args.kwargs['accept_downloads'])

    async def test_timeout_without_polling_site(self):
        async with Sessions(test_root=self.root) as pool:
            self.store.sessions = pool
            await self.run_at(100)
            pool.pending[self.src['name']].expires = time.monotonic() - 1
            await self.run_at(120)
            self.assertEqual(self.store.status(self.src)['status'], 'blocked')
            self.assertEqual(self.server.received, [False])
            self.assertFalse(pool.pending)

    async def test_robots_denial_and_limits(self):
        async with Sessions(test_root=self.root) as pool:
            self.store.sessions = pool
            for i, (path, expected) in enumerate([('/private','robots'), ('/login','blocked'),
                                                  ('/deny','blocked'), ('/limited','limited')]):
                src = dict(self.src, name=path, url=self.base + path)
                await self.run_at(1 + i, src)
                self.assertEqual(self.store.status(src)['status'], expected, path)
                self.assertFalse(pool.pending)
                if path == '/deny':
                    self.store.resume(src)
            self.assertNotIn('/private', self.server.paths)
            self.assertEqual(self.store.status(src)['next_check'], 7104)

    def test_opt_in_survives_restart_and_respects_scheduler(self):
        raw = dict(name='Test', url='https://news.example.org/research')
        old, = settings([raw])
        src, = settings([dict(raw, session=True)])
        self.assertEqual(identity(old), identity(src))
        self.store.record(old, dict(status='blocked'), 10)
        self.store.configure_sessions([old], 'Test')
        self.assertTrue(old['session'])
        with closing(History(self.root / 'test.db')) as db:
            plain, = settings([raw])
            db.configure_sessions([plain])
            self.assertTrue(plain['session'])
            db.record(plain, dict(status='limited', retry_after_seconds=5000), time.time())
            with self.assertRaises(ValueError):
                db.configure_sessions([plain], 'Test')
            db.configure_sessions([dict(plain, session=False)])
            disabled, = settings([raw])
            db.configure_sessions([disabled])
            self.assertFalse(disabled.get('session'))

    def test_session_config_bounds(self):
        raw = dict(name='Test', url='https://news.example.org/research', session=True)
        for override in [dict(session=1), dict(session='true'), dict(more='button'),
                         dict(mode='static'), dict(scrolls=1), dict(user_data_dir='/tmp')]:
            with self.assertRaises(ValueError):
                settings([dict(raw, **override)])
