"""Loopback-only management HTTP server. Application state lives on the caller's loop."""
import asyncio
import json
import secrets
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .catalog import MAX_BYTES

_STATIC = Path(__file__).parent
_ASSETS = {
    '/': ('console.html', 'text/html'),
    '/console.css': ('console.css', 'text/css'),
    '/console.js': ('console.js', 'text/javascript'),
}
_CSP = ("default-src 'none'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; "
        "form-action 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'")
_MAX_BODY = 1024 * 1024
# A UTF-8 source file travels as one JSON string, with quotes and newlines escaped.
_MAX_UPLOAD = 2 * MAX_BYTES + 4096
_TIMEOUT = 10


def _invalid_number(value):
    raise ValueError


class _Handler(BaseHTTPRequestHandler):
    timeout = 5
    server_version = 'WebGrab'
    sys_version = ''

    def log_message(self, *args):
        # Never print request lines, credentials or browser URLs.
        pass

    def _send(self, status, mime, data):
        self.close_connection = True
        try:
            self.send_response(status)
            self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Connection', 'close')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Security-Policy', _CSP)
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'same-origin')
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
            self.send_header('Cross-Origin-Opener-Policy', 'same-origin')
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)
        except OSError:
            pass  # The tab closed before the response arrived.

    def _error(self, status, message):
        self._send(status, 'application/json', json.dumps({'error': message}).encode('ascii'))

    def send_error(self, code, message=None, explain=None):
        # BaseHTTPRequestHandler may otherwise echo malformed request data as HTML.
        self._error(405 if code == 501 else code, '无效的请求或请求方式。')

    def _header(self, key):
        values = self.headers.get_all(key, [])
        return values[0] if len(values) == 1 else ''

    def _allowed(self):
        if self._header('Host') != self.server.authority:
            return False
        if self.command == 'POST' or 'Origin' in self.headers:
            if self._header('Origin') != 'http://' + self.server.authority:
                return False
        # BaseHTTPRequestHandler normalizes leading double slashes.
        return self.requestline.split()[1] == self.path

    def do_GET(self):
        if not self._allowed():
            return self._error(403, '仅允许从本机管理页面访问。')
        if self.path == '/favicon.ico':
            return self._send(204, 'image/x-icon', b'')
        if self.path not in _ASSETS:
            return self._error(404, '页面不存在。')
        filename, mime = _ASSETS[self.path]
        try:
            data = (_STATIC / filename).read_bytes()
        except OSError:
            return self._error(500, '管理页面文件不可用。')
        if self.path == '/':
            data = data.replace(b'__WEBGRAB_TOKEN__', self.server.token)
        self._send(200, mime, data)

    def do_POST(self):
        if not self._allowed() or not secrets.compare_digest(
                self._header('X-WebGrab').encode(), self.server.token):
            return self._error(403, '请求来源或凭据无效，请重新打开本机管理页面。')
        upload = self.path == '/api/config'
        if self.path != '/api' and not upload:
            return self._error(404, '接口不存在。')
        if self._header('Content-Type').partition(';')[0].strip().lower() != 'application/json':
            return self._error(415, '仅接受 JSON 请求。')
        length = self._header('Content-Length')
        if ('Transfer-Encoding' in self.headers or 'Content-Encoding' in self.headers
                or not length.isascii() or not length.isdecimal()):
            return self._error(400, '请求格式无效。')
        if len(length) > 10 or int(length) > (_MAX_UPLOAD if upload else _MAX_BODY):
            return self._error(413, '配置文件过大。' if upload else '请求内容超过 1 MiB。')
        try:
            data = self.rfile.read(int(length))
            if len(data) != int(length):
                raise ValueError
            payload = json.loads(data.decode('utf-8'), parse_constant=_invalid_number)
            if (not isinstance(payload, dict) or not isinstance(payload.get('action'), str)
                    or not payload['action'].strip()):
                raise ValueError
            if upload and payload['action'] not in ('preview_config', 'import_config'):
                raise ValueError
        except (OSError, ValueError, RecursionError):
            return self._error(400, '请提供包含 action 的有效 JSON 对象。')
        try:
            coro = self.server.dispatch(payload)
            try:
                future = asyncio.run_coroutine_threadsafe(coro, self.server.loop)
            except RuntimeError:
                coro.close()
                raise
            try:
                result = future.result(timeout=_TIMEOUT)
            except ValueError as exc:
                return self._error(400, str(exc))
            except TimeoutError:
                future.cancel()
                return self._error(504, '操作超时，请刷新查看状态。')
            response = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        except Exception:
            return self._error(500, '操作失败，请检查本机管理程序。')
        self._send(200, 'application/json', response)


@contextmanager
def serve(port, loop, dispatch):
    """Run the HTTP listener in a thread. The caller keeps loop running for dispatch."""
    with ThreadingHTTPServer(('127.0.0.1', port), _Handler) as server:
        server.authority = '127.0.0.1' + (f':{server.server_port}' if server.server_port != 80 else '')
        server.token = secrets.token_urlsafe(32).encode('ascii')
        server.loop, server.dispatch = loop, dispatch
        worker = threading.Thread(target=server.serve_forever, args=(0.05,),
                                  daemon=True, name='WebGrabHTTP')
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()
