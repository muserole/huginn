"""Opt-in, visible browser sessions for sites permitting automated monitoring.

Chromium alone owns the profile. The monitor never imports or exports session
data. While a verification screen is present it only observes the open page.
"""
import asyncio
import os
import re
import shutil
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error, TimeoutError as BrowserTimeout, async_playwright

from .access import HTML_TYPES, MAX_HTML, origin
from .common import Failure, check_destination, check_response, check_url
from .page import needs_browser, parse_page
from .profiles import profile_path


_WAIT = '请在监测电脑上打开的专用浏览器内亲自完成验证。程序将等候原栏目出现。'
_CLOSED = '验证窗口已关闭，自动检查已暂停。'
_GATE = re.compile(r'just a moment|checking your browser|verify (?:that )?you|robot check|captcha|'
                   r'human verification|security (?:verification|check)|人机验证|安全验证|cf-turnstile|cf-chl-', re.I)
_LOGIN = re.compile(r'<(?:title|h1)[^>]*>\s*(?:access denied|forbidden|log ?in|sign in|请先登录|拒绝访问)\b', re.I)


def _target(url):
    parts = urlsplit(url)
    return origin(url), parts.path or '/', parts.query, parts.fragment


def _requested(page, src):
    return _target(page.url) == _target(src['url'])


class Visit:
    """One allowlisted page in a browser-owned context, no interaction scripts."""

    def __init__(self, page, src, local):
        self.page, self.src, self.local = page, src, local
        self.allowed = {origin(src['url'])}
        if not local:
            # Permit the site's official human-facing verification widget.
            self.allowed.add(origin('https://challenges.cloudflare.com'))
        self.allowed.update(origin(item) for item in src.get('resource_origins', []))
        self.expires = None
        self.status, self.headers = None, {}
        self.denied = None
        self.skipped = False

    async def guard(self, route):
        # Browser networking and site forms stay native, including human input.
        # Never read form bodies, response cookies, or verification fields.
        req = route.request
        try:
            u = urlsplit(req.url)
            if u.username is not None or origin(req.url) not in self.allowed:
                self.skipped = True
                return await route.abort()
            if req.is_navigation_request() and req.frame == self.page.main_frame:
                if origin(req.url) != origin(self.src['url']):
                    return await route.abort()
            if u.path.lower().endswith('.pdf'):
                return await route.abort()
            await check_destination(f'{u.scheme}://{u.netloc}/', self.local)
            await route.continue_()
        except (Failure, Error, ValueError):
            with suppress(Error):
                await route.abort()

    def response(self, response):
        try:
            req = response.request
            if req.resource_type == 'document' and req.frame == self.page.main_frame:
                self.denied = None
                self.status = response.status
                self.headers = {k: response.headers.get(k, '') for k in (
                    'cf-mitigated', 'content-type', 'content-disposition', 'retry-after')}
            elif req.resource_type in ('fetch', 'xhr') and req.frame == self.page.main_frame:
                # A rendered menu is not evidence that the reports API succeeded.
                headers = {k: response.headers.get(k, '') for k in ('cf-mitigated', 'retry-after')}
                if (response.status in (401, 403, 407, 429, 451) or response.status >= 500
                        or headers['cf-mitigated'].lower() == 'challenge'):
                    if self.denied is None or response.status == 429:
                        self.denied = response.status, headers
        except Error:
            pass

    async def observe(self):
        """None signals pending verification. No reloads or automatic clicks."""
        if self.page.is_closed():
            raise Failure('blocked', _CLOSED)
        last = None
        stable_since = time.monotonic()
        ready_since = None if self.src.get('wait_for') else stable_since
        while True:
            if self.expires is not None and time.monotonic() >= self.expires:
                raise Failure('blocked', '等待人工验证超时，已暂停该信源。')
            if self.denied is not None:
                check_response(*self.denied, '')
            status, headers = self.status, self.headers
            if status is None:
                raise Failure('network', '未收到页面响应。')
            if status == 429 or status in (401, 407, 451, 404, 410):
                check_response(status, headers, '')
            if status in (200, 403, 503) and headers.get('content-type', '').partition(';')[0].strip().lower() not in HTML_TYPES:
                check_response(status, headers, '')
                raise Failure('layout', '会话模式只监测公开 HTML 页面。')
            if origin(self.page.url) != origin(self.src['url']):
                raise Failure('blocked', '页面离开原站点，已停止本次读取。')
            try:
                markup = await self.page.content()
                password = await self.page.locator('input[type=password]:visible').count()
            except Error:
                if self.page.is_closed():
                    raise Failure('blocked', _CLOSED) from None
                await asyncio.sleep(.2)
                continue
            if len(markup) > MAX_HTML:
                raise Failure('layout', '页面内容过大。')
            if (status, headers) != (self.status, self.headers):
                continue
            if password or _LOGIN.search(markup[:240000]):
                raise Failure('blocked', '出现登录或拒绝访问页面。请勿在监测窗口输入账号或密码。')
            try:
                check_response(status, headers, markup)
            except Failure as exc:
                if (exc.kind == 'blocked' and exc.pause and status in (200, 403, 503)
                        and (headers.get('cf-mitigated', '').lower() == 'challenge'
                             or _GATE.search(markup[:240000]))):
                    if self.expires is None:
                        self.expires = time.monotonic() + 600
                        await self.page.bring_to_front()
                    return None
                raise
            if not _requested(self.page, self.src):
                raise Failure('blocked', '验证后地址与配置不符，请核对最终公开栏目地址。')
            if status != 200:
                raise Failure('layout', '页面未返回完整内容。')
            selector = self.src.get('selector')
            wait = self.src.get('wait_for') or selector
            if wait and not await self.page.locator('css=' + wait).filter(visible=True).first.is_visible():
                if self.src.get('wait_for'):
                    ready_since = None
                await asyncio.sleep(.25)
                continue
            if ready_since is None:
                ready_since = time.monotonic()
            try:
                content = parse_page(markup, self.src['url'], selector, source=self.src)
            except Failure:
                await asyncio.sleep(.25)
                continue
            data = content['links'] if self.src['track'] == 'links' else content['text']
            if not data or needs_browser(markup, content):
                await asyncio.sleep(.25)
                continue
            now = time.monotonic()
            if last != data:
                stable_since, last = now, data
            elif (now - ready_since >= self.src.get('wait_seconds', 0)
                  and now - stable_since >= (0.7 if wait else 1.5) and _requested(self.page, self.src)):
                if self.status != 200 or self.denied is not None:
                    continue
                return dict(content, url=self.src['url'], status='ok', method='session',
                            skipped_origins=self.skipped)
            await asyncio.sleep(.25)


class Sessions:
    """Reuse one isolated, browser-managed profile per approved origin."""

    def __init__(self, *, test_root=None, unattended=False):
        self.unattended = unattended
        # Test-only roots accept loopback fixtures exclusively.
        self.test_root = test_root
        self.local = test_root is not None
        self.pw = None
        self.contexts = {}
        self.pending = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        for ctx in list(self.contexts.values()):
            with suppress(Error):
                await ctx.close()
        if self.pw:
            await self.pw.stop()
        self.contexts.clear()
        self.pending.clear()

    async def _context(self, url):
        key = origin(url)
        if key in self.contexts:
            return self.contexts[key]
        directory = profile_path(url, root=self.test_root)
        if not self.pw:
            self.pw = await async_playwright().start()
        executable = os.getenv('CHROMIUM_PATH')
        if not executable and not Path(self.pw.chromium.executable_path).is_file():
            executable = shutil.which('chromium') or shutil.which('chromium-browser')
        ctx = await self.pw.chromium.launch_persistent_context(
            str(directory), executable_path=executable, headless=self.local or self.unattended,
            channel='chromium' if self.unattended and not executable else None,
            chromium_sandbox=not self.local, accept_downloads=False, service_workers='block',
            # Leave the OS's credential-store protections enabled.
            ignore_default_args=['--password-store=basic', '--use-mock-keychain'],
        )
        self.contexts[key] = ctx
        ctx.on('close', lambda: self.contexts.pop(key, None))
        # An idle tab keeps browser-session cookies alive between scheduled visits.
        idle = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await idle.goto('about:blank')
        await idle.set_content('''<!doctype html><html lang="zh"><title>网页监测 · 专用窗口</title>
            <style>body{font:17px/1.7 system-ui;margin:12vh auto;max-width:530px;padding:25px;color:#173550}
            h1{font-size:24px}b{color:#067568}</style><h1>网页监测 · 专用窗口</h1>
            <p>监测程序会在另一个标签页打开目标栏目。若网站要求验证，请在那个标签页亲自完成。</p>
            <p><b>可以最小化本窗口。</b>请不要在此处登录个人账号。关闭窗口可能结束临时会话。</p></html>''')
        return ctx

    def busy(self, src):
        if src.get('kind') == 'mail':
            return False
        return any(origin(job.src['url']) == origin(src['url']) and name != src['name']
                   for name, job in self.pending.items())

    async def _start(self, src, access):
        url = src['url']
        check_url(url, self.local)
        for address in src.get('resource_origins', []):
            check_url(address, self.local)
        await access.before(url)
        ctx = await self._context(url)
        page = await ctx.new_page()
        job = Visit(page, src, self.local)
        self.pending[src['name']] = job
        page.on('response', job.response)
        page.on('popup', lambda popup: asyncio.create_task(popup.close()))
        await page.route('**/*', job.guard)
        try:
            await page.goto(url, wait_until='domcontentloaded', timeout=src.get('timeout', 25) * 1000)
        except Error:
            # Chromium can fail navigation for an empty HTTP error response.
            # Respect the original status and Retry-After in that case.
            if job.status and job.status >= 400:
                check_response(job.status, job.headers, '')
            raise
        return job

    async def fetch(self, src, access):
        name = src['name']
        job = self.pending.get(name)
        keep = False
        try:
            async with asyncio.timeout(src.get('timeout', 25)):
                if not job:
                    job = await self._start(src, access)
                result = await job.observe()
                if result is None:
                    if self.unattended:
                        return dict(status='blocked', message='需要人工验证。请停止后台任务，改用同一账户在桌面前台验证。')
                    keep = True
                    return dict(status='verification', message=_WAIT)
                return result
        except Failure as exc:
            if exc.pause:
                access.paused[exc.origin or origin(src['url'])] = exc
            result = dict(status=exc.kind, message=exc.detail)
            if exc.retry_after is not None:
                result['retry_after_seconds'] = exc.retry_after
            return result
        except (TimeoutError, BrowserTimeout):
            if job and job.expires is not None:
                return dict(status='blocked', message='验证后未识别出稳定的目标区域，请核对选择器。')
            return dict(status='timeout', message='专用浏览器未能按时读取栏目，请核对选择器和资源来源。')
        except (Error, OSError):
            if job and job.expires is not None:
                return dict(status='blocked', message=_CLOSED)
            return dict(status='browser', message='请检查图形桌面、Chromium 沙盒、配置目录占用及页面访问权限。')
        finally:
            if not keep:
                finished = self.pending.pop(name, None)
                if finished and not finished.page.is_closed():
                    with suppress(Error):
                        await finished.page.close()
