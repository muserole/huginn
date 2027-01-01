"""Single-run HTTP transport and robots.txt policy for HTML and browser resources."""
import asyncio
import codecs
import math
import re
import time
import zlib
from collections import defaultdict
from urllib.parse import urljoin, urlsplit

import httpx
from protego import Protego

from .common import Failure, check_destination, check_response, check_url

BOT = 'ResearchPageBot'
USER_AGENT = BOT + '/1.0'
MAX_HTML = 4 * 1024 * 1024
HTML_TYPES = {'text/html', 'application/xhtml+xml'}
FEED_TYPES = {'application/rss+xml', 'application/atom+xml', 'application/rdf+xml',
              'application/xml', 'text/xml', 'text/plain'}
_REDIRECTS = {301, 302, 303, 307, 308}


async def read_body(response, limit):
    """Bound both the wire representation and decoded data, including gzip."""
    encoding = response.headers.get('content-encoding', 'identity').lower().strip()
    if encoding not in ('identity', 'gzip'):
        raise Failure('layout', '不支持该响应压缩格式。')
    length = response.headers.get('content-length', '')
    if limit <= 0 or (length.isdecimal() and (len(length) > 12 or int(length) > limit)):
        raise Failure('layout', '响应体积超限。')
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == 'gzip' else None
    data = bytearray()
    wire = 0
    try:
        async for part in response.aiter_raw(chunk_size=32768):
            wire += len(part)
            data.extend(decoder.decompress(part, limit + 1 - len(data)) if decoder else part)
            if wire > limit or len(data) > limit:
                raise Failure('layout', '响应体积超限。')
            if len(data) <= 32768 and data.lstrip().startswith(b'%PDF'):
                raise Failure('blocked', '已跳过 PDF 附件。')
        if decoder and (not decoder.eof or decoder.unused_data):
            raise zlib.error()
    except zlib.error:
        raise Failure('network', '压缩数据不完整或格式异常。') from None
    return bytes(data)


def decode_body(data, content_type):
    """Use BOM, HTTP/HTML charset and then UTF-8. Keep Chinese legacy pages readable."""
    if data.startswith((codecs.BOM_UTF16_BE, codecs.BOM_UTF16_LE)):
        return data.decode('utf-16', 'replace')
    if data.startswith(codecs.BOM_UTF8):
        return data.decode('utf-8-sig', 'replace')
    hint = content_type + ' ' + data[:4096].decode('ascii', 'ignore')
    match = re.search(r"""charset\s*=\s*['"]?([\w.-]+)""", hint, re.I)
    charset = match[1].lower() if match else 'utf-8'
    if charset in ('gb2312', 'gbk', 'x-gbk'):
        charset = 'gb18030'
    try:
        return data.decode(charset, 'replace')
    except (LookupError, ValueError, UnicodeError):
        return data.decode('utf-8', 'replace')


def origin(url):
    u = urlsplit(url)
    return u.scheme, u.hostname, u.port or (443 if u.scheme == 'https' else 80)


class Access:
    """One cache and one start-time limiter per origin for the current run."""

    def __init__(self, client, local=False):
        self.client, self.local = client, local
        self.locks = defaultdict(asyncio.Lock)
        self.rules = {}
        self.next_request = {}
        self.paused = {}
        self.retries = 0
        self.document = None

    async def before(self, url):
        await check_destination(url, self.local)
        key = origin(url)
        async with self.locks[key]:
            if key in self.paused:
                raise self.paused[key]
            if key not in self.rules:
                try:
                    _, text = await self._download(urljoin(url, '/robots.txt'), robots=True)
                except Failure as exc:
                    self.paused[key] = exc
                    raise
                rules = Protego.parse(text)
                delay = rules.crawl_delay(BOT) or 0
                rate = rules.request_rate(BOT)
                if rate and rate.requests:
                    delay = max(delay, rate.seconds / rate.requests)
                self.rules[key] = rules, delay
                self.next_request[key] = time.monotonic() + delay
            rules, delay = self.rules[key]
            if not rules.can_fetch(str(httpx.URL(url)), BOT):
                raise Failure('robots', '该路径受 robots.txt 限制，未请求该资源。')
            remaining = self.next_request[key] - time.monotonic()
            if remaining > 10:
                raise Failure('limited', '站点指定的访问间隔较长，本次停止。', math.ceil(remaining))
            if remaining > 0:
                await asyncio.sleep(remaining)
            self.next_request[key] = time.monotonic() + delay

    async def _download(self, url, robots=False, *, feed=False, accept_json=False):
        for _ in range(4):
            if robots:
                await check_destination(url, self.local)
            else:
                await self.before(url)
            request = self.client.build_request('GET', url)
            request.headers.pop('cookie', None)
            response = await self.client.send(request, stream=True, follow_redirects=False)
            try:
                status, headers = response.status_code, response.headers
                if status in _REDIRECTS and headers.get('location'):
                    try:
                        target = check_url(urljoin(url, headers['location']), self.local)
                    except ValueError:
                        raise Failure('layout', '跳转地址无效。') from None
                    if origin(target) != origin(url):
                        raise Failure('blocked', '跳转到其他站点，请核实后直接填写最终公开网址。')
                    url = target
                    continue
                if robots and status in (404, 410):
                    return url, ''
                mime = headers.get('content-type', '').lower().partition(';')[0].strip()
                if status == 503 and mime in HTML_TYPES:
                    check_response(200, headers, '')
                    data = await read_body(response, MAX_HTML)
                    check_response(status, headers, decode_body(data, headers['content-type']))
                check_response(status, headers, '')
                if status != 200:
                    raise Failure('layout', '未返回完整页面。')
                if feed and mime and mime not in FEED_TYPES | HTML_TYPES:
                    raise Failure('layout', '入口未返回 RSS 或 Atom 数据。')
                json_body = accept_json and mime in ('application/json', 'text/json', 'text/plain')
                if not robots and not feed and not json_body and mime and mime not in HTML_TYPES:
                    raise Failure('layout', '入口不是 HTML 网页，已跳过。')
                data = await read_body(response, 512 * 1024 if robots else MAX_HTML)
                text = decode_body(data, headers.get('content-type', ''))
                if not feed or mime in HTML_TYPES or re.match(r'\s*<(?:!doctype html|html)\b', text, re.I):
                    check_response(status, headers, text)
                if robots and (mime in HTML_TYPES or re.search(r'<(?:!doctype|html|body)\b', text, re.I)):
                    raise Failure('robots', 'robots.txt 返回网页，无法可靠判断访问规则。')
                if not robots:
                    self.document = (dict(headers), data)
                return url, text
            finally:
                await response.aclose()
        raise Failure('layout', '同站跳转次数过多，请直接填写最终网址。')

    async def html(self, url, *, feed=False, accept_json=False):
        """Retry a top-level GET once, only when a short delay is explicitly given."""
        self.document = None
        try:
            return await self._download(url, feed=feed, accept_json=accept_json)
        except Failure as exc:
            if ((getattr(self, 'stop_on_limit', False) and exc.kind == 'limited')
                    or origin(url) in self.paused or exc.kind not in ('limited', 'network')
                    or exc.retry_after is None or not 0 <= exc.retry_after <= 8):
                raise
            # Keep the deadline even when this task hits its overall timeout.
            key = origin(url)
            deadline = time.monotonic() + max(1, exc.retry_after)
            self.next_request[key] = max(self.next_request.get(key, 0), deadline)
            await asyncio.sleep(max(1, exc.retry_after))
            self.retries += 1
        return await self._download(url, feed=feed, accept_json=accept_json)
