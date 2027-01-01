"""Exercise the loopback listener against a fake console and coroutine."""
import asyncio
import json
import re
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from collector import localweb


class LocalWebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(localweb, '_STATIC', folder))
        (folder / 'console.html').write_bytes(b'<meta name="webgrab-token" content="__WEBGRAB_TOKEN__">')
        (folder / 'console.js').write_bytes(b'console.log("sample")')
        (folder / 'console.css').write_bytes(b'body{}')
        self.loop = asyncio.get_running_loop()
        self.calls = []
        self.cancelled = asyncio.Event()
        self.server = self.enterContext(localweb.serve(0, self.loop, self.dispatch))
        self.port = self.server.server_port
        self.address = f'127.0.0.1:{self.port}'
        status, _, body = await self.request('/')
        self.assertEqual(status, 200)
        self.token = re.search(rb'content="([A-Za-z0-9_-]{32,})"', body)[1].decode()

    async def dispatch(self, payload):
        self.assertIs(asyncio.get_running_loop(), self.loop)
        self.calls.append(payload)
        if payload['action'] == 'invalid':
            raise ValueError('需要名称')
        if payload['action'] == 'broken':
            raise RuntimeError('private-marker')
        if payload['action'] == 'slow':
            try:
                await asyncio.sleep(60)
            finally:
                self.cancelled.set()
        return {'data': payload, 'count': 1}

    def exchange(self, path, method, body, headers):
        conn = HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            conn.putrequest(method, path, skip_host=True)
            for key, value in headers:
                conn.putheader(key, value)
            conn.endheaders(body)
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    async def request(self, path='/api', body=None, extra=(), **updates):
        headers = {'Host': self.address}
        if body is not None:
            headers.update({'Origin': 'http://' + self.address, 'X-WebGrab': self.token,
                            'Content-Type': 'application/json; charset=utf-8',
                            'Content-Length': str(len(body))})
        headers.update(updates)
        fields = [(k, v) for k, v in headers.items() if v is not None] + list(extra)
        method = 'GET' if body is None else 'POST'
        return await asyncio.to_thread(self.exchange, path, method, body, fields)

    async def test_assets_scope_and_headers(self):
        self.assertEqual(self.server.server_address, ('127.0.0.1', self.port))
        for path, mime in [('/', 'text/html'), ('/console.js', 'text/javascript'),
                           ('/console.css', 'text/css')]:
            status, headers, body = await self.request(path)
            self.assertEqual(status, 200)
            self.assertEqual(headers.get_content_type(), mime)
            self.assertNotIn(b'__WEBGRAB_TOKEN__', body)
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
            self.assertNotIn('Access-Control-Allow-Origin', headers)
            for directive in ("default-src 'none'", "connect-src 'self'", "frame-ancestors 'none'"):
                self.assertIn(directive, headers['Content-Security-Policy'])
        for path in ('/api', '/console.html', '/console.js?path=anything', '/../sources.json'):
            self.assertEqual((await self.request(path))[0], 404)
        self.assertEqual((await self.request('/', Host='attacker.invalid'))[0], 403)
        self.assertEqual((await self.request('/', Origin='null'))[0], 403)

    async def test_success_and_errors(self):
        for action, expected in [('运行', 200), ('invalid', 400), ('broken', 500)]:
            payload = {'action': action, 'n': 7}
            status, _, data = await self.request(body=json.dumps(payload).encode())
            self.assertEqual(status, expected)
            self.assertNotIn(b'private-marker', data)
            if expected == 200:
                self.assertEqual(json.loads(data), {'data': payload, 'count': 1})
            elif expected == 400:
                self.assertEqual(json.loads(data), {'error': '需要名称'})
            else:
                self.assertIn('error', json.loads(data))
        self.assertEqual(len(self.calls), 3)

    async def test_rejects_forged_headers(self):
        for field, value in [('Host', 'other.invalid'), ('Host', None), ('Origin', 'null'),
                             ('Origin', None), ('Origin', 'http://127.0.0.1:1'),
                             ('X-WebGrab', None), ('X-WebGrab', 'wrong')]:
            result = await self.request(body=b'{"action":"run"}', **{field: value})
            self.assertEqual(result[0], 403)
        for field in ('X-WebGrab', 'Host', 'Origin'):
            result = await self.request(body=b'{"action":"run"}', extra=[(field, 'other')])
            self.assertEqual(result[0], 403)
        self.assertFalse(self.calls)

    async def test_rejects_invalid_or_oversized_input(self):
        for body in (b'[]', b'{}', b'{', b'{"action":" "}', b'{"action":1}',
                     b'{"action":"run","n":NaN}', b'\xff'):
            self.assertEqual((await self.request(body=body))[0], 400)
        for headers, code in [({'Content-Type': 'text/plain'}, 415),
                              ({'Content-Length': '1048577'}, 413),
                              ({'Transfer-Encoding': 'chunked'}, 400),
                              ({'Content-Length': None}, 400)]:
            result = await self.request(body=b'', **headers)
            self.assertEqual(result[0], code)
        self.assertFalse(self.calls)

    async def test_timeout_cancels_pending_call(self):
        with patch.object(localweb, '_TIMEOUT', 0.1):
            status, _, body = await self.request(body=b'{"action":"slow"}')
        self.assertEqual(status, 504)
        self.assertIn('error', json.loads(body))
        await asyncio.wait_for(self.cancelled.wait(), 1)

    async def test_large_payload_limit_only_for_config_import(self):
        body = json.dumps(dict(action='preview_config', text=' ' * 1048576)).encode()
        self.assertEqual((await self.request(body=b'', **{'Content-Length': str(len(body))}))[0], 413)
        self.assertEqual((await self.request('/api/config', body=body))[0], 200)
        self.assertEqual((await self.request('/api/config', body=b'{"action":"schedule"}'))[0], 400)
        self.assertEqual((await self.request('/api/config', body=b'{}', Origin='null'))[0], 403)
