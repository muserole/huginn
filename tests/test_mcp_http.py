"""Real MCP clients, a temporary library and an isolated HTTP subprocess on loopback."""
import asyncio
import os
import socket
import sqlite3
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, closing
from datetime import timedelta
from pathlib import Path

from tests.test_ai_mcp import HAS_MCP, PRIVATE, SCRIPT, TOOLS, fixture

if HAS_MCP:
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client


ADDRESS = '127.0.0.1'
ACCEPT = 'application/json, text/event-stream'
PROBE = {'jsonrpc': '2.0', 'id': 301, 'method': 'initialize',
         'params': {'protocolVersion': '2025-06-18', 'capabilities': {},
                    'clientInfo': {'name': 'test', 'version': '1'}}}


@unittest.skipUnless(HAS_MCP, '需要可选的 Python MCP 客户端')
class MCPHTTP(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.database = self.root / '研究 样本.sqlite3'
        fixture(self.database)
        from collector.sync import initialize
        with closing(sqlite3.connect(self.database)) as db, db:
            initialize(db)
        self.logs = self.enterContext(tempfile.TemporaryFile('w+b'))
        self.tokens = []
        self.env = dict(os.environ, PYTHONUTF8='1', HOME=str(self.root),
                        LOCALAPPDATA=str(self.root), XDG_DATA_HOME=str(self.root))

    async def process(self, *args, stdout):
        return await asyncio.create_subprocess_exec(
            sys.executable, '-B', str(SCRIPT), *args, '--database', str(self.database),
            cwd=self.root, env=self.env, stdin=asyncio.subprocess.DEVNULL, stdout=stdout, stderr=self.logs)

    async def key(self, action, name, *args):
        proc = await self.process('key', action, name, *args, stdout=asyncio.subprocess.PIPE)
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), 15)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        self.assertEqual(proc.returncode, 0, 'Key command failed')
        if action != 'create':
            self.assert_clean(stdout)
            return
        # Raw tokens must never appear in assertion diagnostics, even on failure.
        token = stdout.rstrip(b'\r\n')
        self.assertTrue(bool(token) and len(stdout.splitlines()) == 1 and
                        all(32 < b < 127 for b in token), 'Expected one unadorned token')
        self.tokens.append(token)
        return token.decode('ascii')

    def assert_clean(self, data):
        self.assertFalse(any(t in data for t in self.tokens), 'Token appeared outside key creation')

    @asynccontextmanager
    async def serve(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((ADDRESS, 0))
            port = sock.getsockname()[1]
        self.url = f'http://{ADDRESS}:{port}/mcp'
        proc = await self.process('http', '--port', str(port), stdout=self.logs)
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
                async with asyncio.timeout(15):
                    while proc.returncode is None:
                        try:
                            response = await client.post(self.url, headers={'Accept': ACCEPT}, json=PROBE)
                        except httpx.ConnectError:
                            await asyncio.sleep(0.05)
                            continue
                        self.assertEqual(response.status_code, 401)
                        break
                    else:
                        self.fail('HTTP MCP service exited before readiness')
            yield
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
            self.logs.seek(0)
            self.assert_clean(self.logs.read())

    @asynccontextmanager
    async def connect(self, token):
        headers = {'Authorization': 'Bearer ' + token}
        async with httpx.AsyncClient(headers=headers, trust_env=False, timeout=8) as client:
            async with streamable_http_client(self.url, http_client=client, terminate_on_close=False) as streams:
                reader, writer, get_id = streams
                async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=10)) as session:
                    result = await session.initialize()
                    tools = (await session.list_tools()).tools
                    self.assertEqual({t.name for t in tools}, set(TOOLS))
                    self.assertTrue(all(t.annotations and t.annotations.readOnlyHint for t in tools))
                    request_headers = {'Accept': ACCEPT, 'MCP-Protocol-Version': result.protocolVersion}
                    if get_id():
                        request_headers['Mcp-Session-Id'] = get_id()
                    yield session, client, request_headers

    async def check_guards(self, token):
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            for extra, expected in [
                ({'Authorization': 'Bearer invalid-test-key'}, (401,)),
                ({'Origin': 'https://elsewhere.example.org'}, (400, 403, 421)),
                ({'Host': 'elsewhere.example.org'}, (400, 403, 421)),
            ]:
                headers = {'Accept': ACCEPT, 'Authorization': 'Bearer ' + token, **extra}
                response = await client.post(self.url, headers=headers, json=PROBE)
                self.assert_clean(response.content)
                self.assertIn(response.status_code, expected)

    async def read(self, session, name, **args):
        result = await session.call_tool(name, args)
        self.assert_clean(result.model_dump_json().encode())
        self.assertFalse(result.isError)
        self.assertTrue(isinstance(result.structuredContent, dict))
        return result.structuredContent

    async def test_channel_isolation_and_live_revocation(self):
        desk = await self.key('create', 'desk')
        mailbox = await self.key('create', 'mailbox', '--channels', 'mail', '--days', '90')
        self.assertTrue(desk != mailbox)
        async with self.serve():
            await self.check_guards(desk)
            async with self.connect(desk) as desk_ctx, self.connect(mailbox) as mail_ctx:
                public, connection, headers = desk_ctx
                private = mail_ctx[0]
                shared_sync, private_sync = [(await self.read(s, 'get_status'))['sync_id'] for s in (public, private)]
                self.assertTrue(shared_sync and private_sync)
                self.assertNotEqual(shared_sync, private_sync)
                await self.read(public, 'list_updates', sync_id=shared_sync)
                for name in ('get_status', 'list_updates'):
                    denied = await private.call_tool(name, {'sync_id': shared_sync})
                    self.assertTrue(denied.isError)
                for name in ('search_documents', 'list_updates'):
                    shared, restricted = await asyncio.gather(self.read(public, name), self.read(private, name))
                    self.assertEqual({d['id'] for d in shared['items']}, {11, 13})
                    self.assertEqual([d['id'] for d in restricted['items']], [12])
                page = await self.read(public, 'get_document', document_id=11, max_chars=4)
                self.assertEqual(page['text'], '中文正文')
                self.assertFalse(page['same_url'])
                for session, doc_id in ((public, 12), (private, 11)):
                    denied = await session.call_tool('get_document', {'document_id': doc_id})
                    self.assertTrue(denied.isError)
                    self.assertFalse(PRIVATE in denied.model_dump_json())

                # Reuse the existing connection (including a session ID if issued).
                await self.key('revoke', 'desk')
                request = {'jsonrpc': '2.0', 'id': 302, 'method': 'tools/call',
                           'params': {'name': 'get_document', 'arguments': {'document_id': 11}}}
                denied = await connection.post(self.url, headers=headers, json=request)
                self.assert_clean(denied.content)
                self.assertEqual(denied.status_code, 401)
                message = await self.read(private, 'get_document', document_id=12)
                self.assertEqual(message['text'], PRIVATE)
