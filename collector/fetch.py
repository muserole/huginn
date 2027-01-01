"""Public interface for one-page and sequential multi-page retrieval."""
import asyncio
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cssselect import SelectorError
from lxml.cssselect import CSSSelector

from . import json_listings
from .access import Access, MAX_HTML, USER_AGENT, decode_body, origin
from .browser import render
from .common import Failure, check_response, check_url
from .page import needs_browser, parse_page


def validate(source, local):
    check_url(source['url'], local)
    if json_listings.provider(source['url']) and (
            source.get('kind', 'web') != 'web' or source.get('track', 'links') != 'links'
            or source.get('mode') == 'browser' or any(source.get(k) for k in
                ('selector', 'item_selector', 'summary_selector', 'detail_selector', 'wait_for', 'wait_seconds',
                 'more', 'scrolls', 'session', 'fulltext'))):
        raise Failure('layout', 'JSON 接口请选择网页链接监测及自动或静态模式，关闭浏览器交互、选择器和详情跟进。')
    if source.get('item_selector') or source.get('summary_selector'):
        if (source.get('track', 'links') != 'links' or not source.get('item_selector')
                or not source.get('summary_selector')):
            raise Failure('layout', '请在栏目链接模式中同时填写每条容器和条目内摘要的位置。')
    for key in ('selector', 'detail_selector', 'item_selector', 'summary_selector'):
        selector = source.get(key)
        if selector is None:
            continue
        try:
            CSSSelector(selector, translator='html')
        except (SelectorError, ValueError, TypeError):
            raise Failure('layout', f'{key} 的 CSS 选择器无效。') from None
    if source.get('mode', 'auto') not in ('auto', 'static', 'browser'):
        raise Failure('layout', '抓取模式无效。')
    if not 3 <= source.get('timeout', 25) <= 60:
        raise Failure('layout', '超时时间应在 3 至 60 秒之间。')
    delay = source.get('wait_seconds', 0)
    if type(delay) is not int or not 0 <= delay <= 30 or delay >= source.get('timeout', 25):
        raise Failure('layout', '等待秒数应为 0 至 30 的整数，且小于页面超时时间。')
    for address in source.get('resource_origins', []):
        check_url(address, local)
        if urlsplit(address).path not in ('', '/') or '?' in address or '#' in address:
            raise Failure('blocked', '资源来源仅填写 HTTPS 域名，不含路径和参数。')


def from_file(path):
    try:
        with Path(path).open('rb') as f:
            data = f.read(MAX_HTML + 1)
    except OSError:
        raise Failure('file', '无法读取本地 HTML 文件。') from None
    if len(data) > MAX_HTML:
        raise Failure('file', 'HTML 文件超过 4 MiB。')
    html = decode_body(data, '')
    check_response(200, {}, html)
    return html


def check_content(page):
    if not page['text'] and not page['links'] and not page['tables']:
        raise Failure('layout', '没有提取到内容，请核对目标区域或页面加载条件。')


async def _get_page(src, access, result):
    url, selector = src['url'], src.get('selector')
    mode = src.get('mode', 'auto')
    if src.get('html'):
        result['method'] = 'offline'
        html = from_file(src['html'])
        page = parse_page(html, url, selector, source=src)
        if needs_browser(html, page):
            raise Failure('layout', '保存的文件仍是加载占位页，需保存加载完成后的 HTML。')
        return page

    interact = any(src.get(k) for k in ('wait_for', 'wait_seconds', 'max_clicks', 'scrolls'))
    if mode == 'static' and interact:
        raise Failure('layout', '静态模式不能配置浏览器交互。')
    result['method'] = 'static'
    site = json_listings.provider(url)
    if site:
        final, data = await access.html(url, accept_json=True)
        if json_listings.provider(final) != site:
            raise Failure('layout', 'JSON 接口跳转到了其他栏目，请核对接口入口。')
        result['url'] = final
        return json_listings.parse(data, site)
    url, html = await access.html(url)
    src['url'] = result['url'] = url
    if mode != 'browser' and not interact:
        try:
            page = parse_page(html, url, selector, source=src)
        except Failure as exc:
            if mode == 'static' or not selector or exc.kind != 'layout':
                raise
            src['wait_for'] = selector
            result['reason'] = 'selector_missing'
        else:
            empty_target = selector and not (page['text'] or page['links'] or page['tables'])
            if not needs_browser(html, page) and not empty_target:
                return page
            if mode == 'static':
                raise Failure('layout', '页面仍有动态加载占位内容，建议使用浏览器模式。')
            result['reason'] = 'dynamic'
    else:
        result['reason'] = 'requested'

    result['method'] = 'browser'
    src['_access'] = access
    # Send the already-checked main response to the renderer without another GET.
    src['_document'] = access.document
    html = await render(src, USER_AGENT, local=access.local)
    check_response(200, {}, html)
    page = parse_page(html, url, selector, source=src)
    if needs_browser(html, page) and not page['links']:
        raise Failure('layout', '渲染后仍有加载占位内容，请用 --wait-for 指定目标条目。')
    return page


async def fetch_page(source, access):
    src = dict(source)
    result = {'status': 'error', 'method': 'validation', 'url': ''}
    start, count = time.monotonic(), access.retries
    try:
        validate(src, access.local)
        result['url'] = src['url']
        if not src.get('html') and origin(src['url']) in access.paused:
            raise access.paused[origin(src['url'])]
        async with asyncio.timeout(src.get('timeout', 25)):
            page = await _get_page(src, access, result)
        check_content(page)
        result.update(page, status='ok')
    except Failure as exc:
        result.update(status=exc.kind, message=exc.detail)
        if result['method'] in ('static', 'browser') and exc.pause:
            access.paused[exc.origin or origin(src['url'])] = exc
        if exc.retry_after is not None:
            result['retry_after_seconds'] = exc.retry_after
    except (TimeoutError, httpx.TimeoutException):
        result.update(status='timeout', message='本次等待超时。可核对资源来源，或调大 --timeout。')
    except (httpx.RequestError, httpx.InvalidURL, OSError, ValueError):
        result.update(status='network', message='请求失败，请核对地址、网络、证书和访问权限。')
    if src.get('max_clicks'):
        result['clicks'] = src.get('_clicks', 0)
    if src.get('_warning'):
        result['warning'] = src['_warning']
    if src.get('_skipped_origins'):
        result['skipped_origins'] = sorted(src['_skipped_origins'])
    result.update(finished_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                  seconds=round(time.monotonic() - start, 3), retries=access.retries - count)
    return result


async def collect(sources, *, local=False):
    """Iterate structured results. local=True is reserved for trusted test fixtures."""
    async with httpx.AsyncClient(headers={'User-Agent': USER_AGENT, 'Accept-Encoding': 'gzip, identity'},
                                 timeout=15, trust_env=not local) as client:
        access = Access(client, local)
        for i, source in enumerate(sources):
            if i and not source.get('html'):
                await asyncio.sleep(1)
            yield await fetch_page(source, access)
