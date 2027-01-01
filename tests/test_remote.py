"""Local credential lifecycle, generated configurations and HTTPS proxy boundary."""
import json
import os
import shlex
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx

from collector.library import Library
from collector.mcp_http import HTTPGuard
from collector.mcp_keys import KeyStore
from collector.mcp_remote import endpoint, http_config, remote_settings
from tests.test_ai_mcp import HAS_MCP


class AccessFixture:
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = root / '分析 存档.sqlite3'
        with closing(sqlite3.connect(self.db)) as db, db:
            lib = Library(db)
            for source in ('机构 A', '机构 B'):
                for channel in ('web', 'rss', 'mail'):
                    lib.put(dict(name=source, kind=channel), dict(channel=channel, title=source,
                            url='https://example.org/study', text='报告正文'), 100)
        self.keys = KeyStore(self.db)


class Credentials(AccessFixture, unittest.TestCase):
    def test_metadata_scope_and_revocation(self):
        before = self.db.read_bytes()
        token = self.keys.create('desk', ('rss',), ['机构 A'])
        self.assertNotIn(token.encode(), self.keys.path.read_bytes())
        self.assertNotIn(token, json.dumps(self.keys.listing()))
        if os.name == 'posix':
            self.assertEqual(self.keys.path.stat().st_mode & 0o777, 0o600)
        name, reader = self.keys.authorize(token)
        self.assertEqual(name, 'desk')
        row, = reader.list_updates()['items']
        self.assertEqual((row['channel'], row['source']), ('rss', '机构 A'))
        with self.assertRaises(ValueError):
            self.keys.create('desk', ('mail',))
        self.keys.revoke('desk')
        self.assertEqual(self.keys.listing()[0]['status'], 'revoked')
        self.assertIsNone(self.keys.authorize(token))
        new = self.keys.create('desk')
        self.assertIsNone(self.keys.authorize(token))
        self.assertEqual(self.keys.authorize(new)[1].channels, ('web', 'rss'))
        self.assertEqual(self.db.read_bytes(), before)

    def test_expiry_and_rotation(self):
        with patch('collector.mcp_keys.time.time', return_value=1000):
            first = self.keys.create('limited', days=1)
            self.assertIsNotNone(self.keys.authorize(first))
        with patch('collector.mcp_keys.time.time', return_value=1000 + 86400):
            self.assertIsNone(self.keys.authorize(first))
            self.assertEqual(self.keys.listing()[0]['status'], 'expired')
            second = self.keys.create('limited')
            self.assertTrue(first != second)
            self.assertIsNotNone(self.keys.authorize(second))

    def test_invalid_scope_or_name_creates_nothing(self):
        for name in ('key/../../', 'space here', 'x\ny', ''):
            with self.assertRaises(ValueError):
                self.keys.create(name)
        for kwargs in [dict(days=0), dict(days=366), dict(channels=[]),
                       dict(channels=['read-all']), dict(sources=['  '])]:
            with self.assertRaises(ValueError):
                self.keys.create('test', **kwargs)
        self.assertFalse(self.keys.path.exists())
        with self.assertRaises(ValueError):
            KeyStore(self.db.with_name('unknown')).create('test')

    def test_windows_https_commands_are_powershell_literals(self):
        db = self.db.with_name("O'Brien 研究 $a.sqlite3")
        with patch('collector.mcp_remote.sys.platform', 'win32'), patch(
                'collector.mcp_remote.sys.executable', r'C:\Program Files\Python\python.exe'):
            info = remote_settings(db, dict(transport='http', url='https://research.example.org/mcp'))
        for cmd in (info['create'], info['start']):
            self.assertTrue(cmd.startswith(r"& 'C:\Program Files\Python\python.exe' "))
            self.assertIn("O''Brien 研究 $a.sqlite3'", cmd)
        self.assertIn("'--channels' 'web,rss'", info['create'])

    @patch('collector.mcp_remote.sys.platform', 'linux')
    def test_public_endpoint_and_commands(self):
        for bad in ('https://agent.invalid', 'http://agent.invalid/mcp',
                    'https://a:b@agent.invalid/mcp', 'https://agent.invalid/mcp?token=oops',
                    'https://agent.invalid/mcp#bad', 'https://agent.invalid:65536/mcp',
                    'https://agent.invalid/mcp/other', 'https://a..invalid/mcp', 'https://[::2/mcp',
                    'https://agent.invalid/mcp\n', 'https://agent.invalid:0/mcp', None):
            with self.assertRaises(ValueError):
                endpoint(bad)
        url = 'https://research.example.org:8443/mcp'
        self.assertEqual(endpoint('https://AGENT.EXAMPLE.ORG:443/mcp'), 'https://agent.example.org/mcp')
        self.assertEqual(endpoint('https://[::1]/mcp'), 'https://[::1]/mcp')
        args = remote_settings(self.db, dict(transport='http', url=url, channels=['mail'], database='elsewhere'))
        self.assertEqual(args['config'], http_config(url))
        self.assertEqual(args['config']['mcpServers']['huginn']['headers']['Authorization'],
                         'Bearer ${HUGINN_MCP_TOKEN}')
        self.assertEqual(shlex.split(args['start'])[2:], ['http', '--database', str(self.db.resolve()),
                                                         '--public-url', url])
        self.assertEqual(shlex.split(args['create'])[2:], ['key', 'create', 'desktop',
                                       '--database', str(self.db.resolve()), '--channels', 'web,rss'])
        self.assertFalse(self.keys.path.exists())


@unittest.skipUnless(HAS_MCP, '需要 MCP 的 Starlette 依赖')
class ProxyTests(AccessFixture, unittest.IsolatedAsyncioTestCase):
    async def test_forwarding_headers_and_credentials(self):
        from starlette.responses import Response

        async def backend(scope, receive, send):
            self.assertEqual(scope['state']['mcp_client'], 'desktop')
            self.assertNotIn(b'authorization', dict(scope['headers']))
            self.assertNotIn(b'cookie', dict(scope['headers']))
            await Response(status_code=204)(scope, receive, send)

        url = 'https://mcp.example.org'
        guard = HTTPGuard(backend, self.keys, url, True)
        auth = 'Bearer ' + self.keys.create('desktop')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=guard), base_url=url) as c:
            headers = {'Authorization': auth, 'Origin': url, 'X-Forwarded-Proto': 'https', 'Cookie': 'private=1'}
            result = await c.post('/mcp', headers=headers)
            self.assertEqual(result.status_code, 204)
            self.assertIn('no-store', result.headers['cache-control'])
            self.assertEqual((await c.get('/mcp', headers=headers)).status_code, 405)
            self.assertEqual((await c.post('/mcp?x=1', headers=headers)).status_code, 400)
            self.assertEqual((await c.post('/api', headers=headers)).status_code, 404)
            for key, bad, status in [('Origin', 'null', 403), ('Host', 'localhost', 421),
                                     ('X-Forwarded-Proto', 'http', 403), ('Authorization', 'Basic xxx', 401)]:
                self.assertEqual((await c.post('/mcp', headers={**headers, key: bad})).status_code, status)
                pairs = list(headers.items()) + [(key, headers.get(key, url))]
                self.assertNotIn((await c.post('/mcp', headers=pairs)).status_code, (200, 204))
            self.keys.path.rename(self.keys.path.with_suffix('.disabled'))
            self.assertEqual((await c.post('/mcp', headers=headers)).status_code, 503)
