"""Stateless, authenticated MCP over loopback HTTP, optionally behind an HTTPS proxy."""
import asyncio
import sqlite3
import sys
from urllib.parse import urlsplit

from .mcp_keys import KeyStore
from .mcp_remote import endpoint
from .reader import Reader


class HTTPGuard:
    """Authenticate before the SDK sees any MCP requests, including initialization."""
    def __init__(self, app, keys, origin, proxy):
        self.app, self.keys = app, keys
        self.origin, self.proxy = origin, proxy
        self.host = urlsplit(origin).netloc

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)

        from starlette.datastructures import Headers
        from starlette.responses import Response

        async def reject(status, **extra):
            await Response(status_code=status, headers={'Cache-Control': 'no-store', **extra})(scope, receive, send)

        headers = Headers(scope=scope)
        if scope['path'] != '/mcp':
            return await reject(404)
        if scope.get('query_string'):
            return await reject(400)
        if headers.getlist('host') != [self.host]:
            return await reject(421)
        if self.proxy and headers.getlist('x-forwarded-proto') != ['https']:
            return await reject(403)
        if headers.getlist('origin') not in ([], [self.origin]):
            return await reject(403)
        auth = headers.getlist('authorization')
        grant = None
        if len(auth) == 1 and auth[0][:7].lower() == 'bearer ':
            try:
                grant = await asyncio.to_thread(self.keys.authorize, auth[0][7:])
            except (OSError, ValueError, sqlite3.Error, TypeError, AttributeError):
                return await reject(503)
        if not grant:
            return await reject(401, **{'WWW-Authenticate': 'Bearer realm="Huginn"'})
        # This stateless server has no unsolicited event stream or session to delete.
        if scope['method'] != 'POST':
            return await reject(405, Allow='POST')

        async def no_store(message):
            if message['type'] == 'http.response.start':
                message['headers'].append((b'cache-control', b'no-store'))
            await send(message)

        name, reader = grant
        # No mutable reader shared between clients, no credential passed to tools.
        scope = dict(scope, state=dict(scope.get('state', {}), mcp_reader=reader, mcp_client=name),
                     headers=[(k, v) for k, v in scope['headers'] if k not in (b'authorization', b'cookie')])
        await self.app(scope, receive, no_store)


def run_http(database, port, public_url, build):
    try:
        import uvicorn
        from mcp.server.transport_security import TransportSecuritySettings
    except ImportError:
        raise ValueError('请先安装 python -m pip install -r requirements-mcp.txt') from None
    if not 1 <= port <= 65535:
        raise ValueError('端口应在 1 至 65535 之间。')
    proxy = public_url is not None
    origin = endpoint(public_url)[:-4] if proxy else f'http://127.0.0.1:{port}'
    keys = KeyStore(database)
    keys.listing()  # Fail closed on a missing or unreadable key database.
    Reader(database).list_updates(limit=1)
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True,
        allowed_hosts=[urlsplit(origin).netloc], allowed_origins=[origin])
    app = build(stateless_http=True, json_response=True, transport_security=security,
                max_request_body_size=65536, streamable_http_path='/mcp', port=port)
    server = HTTPGuard(app.streamable_http_app(), keys, origin, proxy)
    print(f'Huginn MCP 将监听 127.0.0.1:{port}，入口 {origin}/mcp', file=sys.stderr, flush=True)
    uvicorn.run(server, host='127.0.0.1', port=port, proxy_headers=False, access_log=False,
                server_header=False, ws='none', log_level='warning', limit_concurrency=32,
                timeout_keep_alive=5, timeout_graceful_shutdown=5)
