"""Render approved JavaScript listings using a fresh, restricted Chromium context."""
import asyncio
import os
import shutil
from contextlib import suppress
from urllib.parse import urlsplit

import httpx

from .access import HTML_TYPES, MAX_HTML, decode_body, origin as get_origin, read_body
from .common import Failure, check_destination, check_response, check_url

MAX_TOTAL = 16 * 1024 * 1024
KINDS = {'document', 'stylesheet', 'script', 'xhr', 'fetch'}


def _origin(url, local):
    check_url(url, local)
    return get_origin(url)


async def _close_socket(ws):
    await ws.close()


class _PageFetch:
    """Browser networking is offline. Only checked, bounded GETs are fulfilled."""

    def __init__(self, source, client, local):
        self.client, self.local = client, local
        self.origin = _origin(source['url'], local)
        self.allowed = {self.origin}
        self.rejected = source.setdefault('_skipped_origins', set())
        self.access = source.get('_access')
        self.document = source.get('_document')
        for address in source.get('resource_origins', []):
            origin = _origin(address, local)
            if urlsplit(address).path not in ('', '/') or '?' in address or '#' in address:
                raise Failure('blocked', '资源白名单只接受来源，不含路径和参数。')
            self.allowed.add(origin)
        self.problem = None
        self.size = self.count = self.active = 0
        self.loaded = False
        self.slots = asyncio.Semaphore(4)
        self.loading = set()
        self.stopping = False

    async def stop(self, context):
        # Playwright dispatches each route in its own task. Cancelling the
        # navigation alone leaves those tasks using the shared HTTP client.
        self.stopping = True
        for task in self.loading:
            task.cancel()
        await context.unroute_all(behavior='wait')

    def verify(self):
        if self.problem:
            raise self.problem

    def accepts(self, req):
        if self.stopping or self.problem or req.method != 'GET' or req.resource_type not in KINDS:
            return False
        try:
            origin = _origin(req.url, self.local)
        except Failure:
            return False
        if origin not in self.allowed:
            if len(self.rejected) < 4:
                self.rejected.add(f'{origin[0]}://{origin[1]}' + (f':{origin[2]}' if self.local else ''))
            return False
        if req.resource_type == 'document':
            if self.loaded or origin != self.origin:
                return False
            self.loaded = True
        return True

    async def handle(self, route):
        req = route.request
        if self.accepts(req):
            self.count += 1
            self.active += 1
            task = asyncio.current_task()
            self.loading.add(task)
            try:
                if self.count > 60:
                    raise Failure('layout', '浏览器请求数量超限。')
                async with self.slots:
                    self.verify()
                    headers, body = await self.fetch(req.url, req.resource_type)
                    self.verify()
                    stripped = {k: v for k, v in headers.items() if k not in {
                        'set-cookie', 'set-cookie2', 'content-length', 'content-encoding',
                        'transfer-encoding', 'connection', 'alt-svc', 'refresh', 'link',
                    }}
                    # Once a route is being resolved, let Playwright finish it.
                    self.loading.discard(task)
                    await route.fulfill(status=200, headers=stripped, body=body)
                    return
            except asyncio.CancelledError:
                if not self.stopping:
                    raise
            except Failure as exc:
                # verify() can propagate another in-flight request's failure.
                exc.origin = exc.origin or get_origin(req.url)
                if exc.pause and self.access is not None and hasattr(self.access, 'paused'):
                    self.access.paused[exc.origin] = exc
                if not self.problem or (exc.pause and not self.problem.pause):
                    self.problem = exc
            except httpx.TimeoutException:
                self.problem = self.problem or Failure('timeout', '页面资源加载超时。')
            except Exception:
                self.problem = self.problem or Failure('network', '页面资源加载失败。')
            finally:
                self.loading.discard(task)
                self.active -= 1
        with suppress(Exception):  # The page may already be closed.
            await route.abort()

    async def fetch(self, url, kind):
        if kind == 'document' and self.document is not None:
            headers, data = self.document
            self.document = None
            self.size += len(data)
            return headers, data
        if self.access is not None:
            await self.access.before(url)
        else:
            await check_destination(url, self.local)
        self.verify()
        request = self.client.build_request('GET', url)
        request.headers.pop('cookie', None)
        response = await self.client.send(request, stream=True, follow_redirects=False)
        try:
            status, headers = response.status_code, response.headers
            # Missing CSS is optional, but neither challenges nor attachments
            # may be discarded as harmless stylesheets.
            missing_css = kind == 'stylesheet' and status in (404, 410)
            ctype = headers.get('content-type', '').lower()
            budget = min(MAX_HTML, MAX_TOTAL - self.size)
            if status == 503 and 'html' in ctype:
                check_response(200, headers, '')
                body = await read_body(response, budget)
                check_response(status, headers, decode_body(body, ctype))
            check_response(200 if missing_css else status, headers, '')
            if status != 200 and not missing_css:
                raise Failure('layout', '页面资源没有返回完整内容。')
            if kind == 'document' and ctype.split(';')[0].strip() not in HTML_TYPES:
                raise Failure('layout', '浏览器入口必须是 HTML 页面。')
            body = await read_body(response, budget)
            self.size += len(body)
            if self.size > MAX_TOTAL:
                raise Failure('layout', '页面资源体积超限。')
            # A fetch endpoint can return a verification page with its usual
            # JSON content type. Inspect markup before exposing it to scripts.
            if (kind == 'document' or 'html' in ctype or ctype.startswith('text/plain')
                    or body.removeprefix(b'\xef\xbb\xbf').lstrip().startswith(b'<')):
                check_response(200, headers, decode_body(body, ctype))
            if missing_css:
                return {'content-type': 'text/css'}, b''
            return headers, body
        finally:
            await response.aclose()


async def _checked_html(page):
    html = await page.content()
    if len(html) > MAX_HTML:
        raise Failure('layout', '渲染结果体积超限。')
    check_response(200, {}, html)
    return html


async def _wait(page, fetcher, selector, timeout, initial=False, previous=None, wait_seconds=0):
    """Wait for an explicit target or a quiet, non-empty DOM. Inspect gates while waiting."""
    # Responsive listings often have a hidden mobile copy before the desktop list.
    locator = page.locator('css=' + selector).filter(visible=True).first if selector else None
    start = quiet = asyncio.get_running_loop().time()
    ready_since = None if selector else start
    last = None
    while True:
        fetcher.verify()
        await _checked_html(page)
        text = (await page.locator('body').inner_text(timeout=1000)).strip()
        ready = await locator.is_visible() if locator else (
            bool(text) and text.strip('.… ').lower() not in ('loading', '加载中', '正在加载'))
        fetcher.verify()
        now = asyncio.get_running_loop().time()
        if selector:
            if not ready:
                ready_since = None
            elif ready_since is None:
                ready_since = now
        state = (text, fetcher.count)
        if state != last or fetcher.active:
            quiet = now
        last = state
        minimum = 1.4 if initial and not selector else 0.55
        if previous is not None and text == previous:
            minimum = min(2.5, timeout * 0.8)
        if ready and now - ready_since >= wait_seconds and now - start >= minimum and now - quiet >= 0.45:
            html = await _checked_html(page)
            fetcher.verify()
            if not fetcher.active and fetcher.count == state[1]:
                return html
        if now - start >= timeout:
            detail = '目标区域未出现或持续变化，请核对选择器和资源来源。'
            if fetcher.rejected:
                detail += ' 未加载的域名：' + '、'.join(sorted(fetcher.rejected))
            raise Failure('layout', detail)
        await asyncio.sleep(0.15)


async def _run(source, user_agent, local):
    try:
        from playwright.async_api import async_playwright, Error, TimeoutError as PlaywrightTimeout
    except ImportError:
        raise Failure('browser', '需要安装 Playwright 和 Chromium。') from None

    timeout = source.get('timeout', 25)
    selector = source.get('wait_for')
    executable = os.getenv('CHROMIUM_PATH')
    async with httpx.AsyncClient(headers={'User-Agent': user_agent, 'Accept-Encoding': 'gzip, identity'},
                                 timeout=min(12, timeout), trust_env=not local) as client:
        fetcher = _PageFetch(source, client, local)
        try:
            async with async_playwright() as pw:
                if not executable and not os.path.isfile(pw.chromium.executable_path):
                    executable = shutil.which('chromium') or shutil.which('chromium-browser')
                browser = await pw.chromium.launch(executable_path=executable,
                                                   chromium_sandbox=not local, headless=True)
                context = None
                try:
                    context = await browser.new_context(
                        offline=True, service_workers='block', accept_downloads=False, user_agent=user_agent)
                    await context.route('**/*', fetcher.handle)
                    await context.route_web_socket('**/*', _close_socket)
                    page = await context.new_page()
                    page.set_default_timeout(timeout * 1000)
                    await page.goto(source['url'], wait_until='domcontentloaded')
                    delay = source.get('wait_seconds', 0)
                    html = await _wait(page, fetcher, selector, timeout if delay or selector else timeout * 0.65,
                                       initial=True, wait_seconds=delay)
                    body = page.locator('body')
                    for _ in range(source.get('scrolls', 0)):
                        previous = (await body.inner_text()).strip()
                        await page.keyboard.press('End')
                        html = await _wait(page, fetcher, selector, timeout * 0.4, previous=previous)
                    for i in range(source.get('max_clicks', 0)):
                        button = page.locator('css=' + source['more']).first
                        if not await button.is_visible() or not await button.is_enabled():
                            if i == 0:
                                source['_warning'] = '未找到可用的加载按钮，已保留当前内容。'
                            break
                        previous = (await body.inner_text()).strip()
                        await button.click(timeout=min(3000, timeout * 1000))
                        source['_clicks'] = i + 1
                        html = await _wait(page, fetcher, selector, timeout * 0.4, previous=previous)
                        if (await body.inner_text()).strip() == previous:
                            source['_warning'] = '点击后没有检测到文字变化，已停止点击。'
                            break
                    fetcher.verify()
                    if fetcher.active:
                        html = await _wait(page, fetcher, selector, timeout * 0.4)
                    return html
                finally:
                    try:
                        if context is not None:
                            await fetcher.stop(context)
                    finally:
                        await browser.close()
        except PlaywrightTimeout:
            fetcher.verify()
            raise Failure('timeout', '页面导航或交互超时。') from None
        except Error:
            fetcher.verify()
            raise Failure('browser', '浏览器执行失败。核查 Chromium 安装、沙盒权限和 CSS 选择器。') from None


async def render(source: dict, user_agent: str, local: bool = False) -> str:
    """No session reuse. The local flag is strictly for trusted, loopback-only tests."""
    timeout = source.get('timeout', 25)
    if not isinstance(timeout, (int, float)) or not 3 <= timeout <= 60:
        raise Failure('layout', '浏览器加载时限为 3 至 60 秒。')
    if any(type(source.get(k, 0)) is not int or not 0 <= source.get(k, 0) <= 3
           for k in ('scrolls', 'max_clicks')):
        raise Failure('layout', '滚动和翻页次数均限 0 至 3 次。')
    if source.get('max_clicks') and not source.get('more'):
        raise Failure('layout', '请提供加载更多按钮选择器。')
    try:
        return await asyncio.wait_for(_run(source, user_agent, local), timeout)
    except asyncio.TimeoutError:
        raise Failure('timeout', '达到页面总加载时限。') from None
