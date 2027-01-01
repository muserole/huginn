"""One preview of a configured page. The scheduler and trials share one writer."""
import time
from contextlib import suppress

import httpx
from playwright.async_api import Error as BrowserError

from .access import USER_AGENT, origin
from .changes import checked_snapshot, latest_publication
from .common import Failure
from .fetch import fetch_page
from .watch import WatchAccess, sample, summary_count
from .feeds import fetch_feed
from .mailbox import fetch_mail
from .details import enrich


def _check_available(src, history):
    sessions = history.sessions
    if sessions and (src['name'] in sessions.pending or sessions.busy(src)):
        raise Failure('busy', '该信源或同站栏目正在等待验证，请先在监测窗口完成验证。')
    now = time.time()
    hold = history.hold(origin(src['url']), now)
    if hold:
        raise hold
    state = history.status(src)
    if state['status'] in ('limited', 'robots', 'network', 'timeout', 'missing'):
        if (state['next_check'] or 0) > now:
            raise Failure(state['status'], '此信源尚在等待下次允许的检查时间，请稍后再试。')
    if state['status'] == 'blocked' and state['next_check'] is None:
        raise Failure('blocked', '自动访问已暂停，请先在正式监测中核对权限和验证状态。')


async def _fetch(src, history, local):
    if src.get('kind') == 'mail':
        return await fetch_mail(src)
    _check_available(src, history)
    async with httpx.AsyncClient(headers={'User-Agent': USER_AGENT, 'Accept-Encoding': 'gzip, identity'},
                                 timeout=15, trust_env=not local) as client:
        access = WatchAccess(client, history, local)
        try:
            if src.get('kind') == 'rss':
                return await fetch_feed(src, access)
            if not src.get('session'):
                page = await fetch_page(src, access)
                return await _preview_detail(src, page, access)
            sessions = history.sessions
            if sessions is None:
                raise Failure('browser', '专用浏览器未启动，请检查监测程序。')
            try:
                page = await sessions.fetch(src, access)
                return await _preview_detail(src, page, access)
            finally:
                # Only verification leaves an open tab. This name had no prior job.
                job = sessions.pending.pop(src['name'], None)
                if job is not None:
                    with suppress(BrowserError):
                        await job.page.close()
        finally:
            if access.paused:
                history.remember_holds(src, access.paused, time.time())


async def _preview_detail(src, page, access):
    if src.get('fulltext') and page['status'] == 'ok':
        checked_snapshot(src, None, page)
        page['preview'] = await enrich(dict(src, detail_limit=1, monitor_windows=[]), page, access, lambda url: True)
    return page


async def trial(src, history, *, local=False):
    """Return only a bounded preview. Never compare against or update the live baseline."""
    started = time.monotonic()
    method = 'session' if src.get('session') else 'browser' if src.get('mode') == 'browser' else 'static'
    result = dict(status='error', message='试抓失败，请核对网址和抓取设置。',
                  count=0, sample=[], method=method)
    try:
        page = await _fetch(src, history, local)
        if src.get('kind') in ('rss', 'mail'):
            items = page.get('items', [])
            result.update(method=page['method'], status=page['status'], count=len(items),
                          message=page.get('message') or '试读完成，不保存内容或推进正式收取进度。',
                          sample=[dict(title=i['title'][:180], url=i.get('url', '')) for i in items[:5]])
            if src['kind'] == 'rss' and page['status'] == 'ok':
                if latest := latest_publication(page):
                    result['latest_published'] = latest
            result['duration_ms'] = round((time.monotonic() - started) * 1000)
            return result
        if not src.get('session') and page.get('method') in ('static', 'browser'):
            result['method'] = page['method']
        if page['status'] == 'verification':
            raise Failure('verification', '该站需要人工验证，试抓标签页已关闭。请保存信源后在正式监测中点击“人工验证”。')
        if page['status'] != 'ok':
            raise Failure(page['status'], page.get('message') or result['message'])
        snapshot, _ = checked_snapshot(src, None, page)
        message = '试抓成功，部分外部资源未加载，请核对范围。' if page.get('skipped_origins') else '试抓成功，请核对预览内容。'
        if src.get('summary_selector'):
            found = summary_count(snapshot, page)
            message += f'其中 {found} 条含列表摘要。' if found else '未匹配到摘要，请核对容器和摘要位置。'
        result.update(status='ok', message=message, count=snapshot['count'], sample=sample(src, snapshot, page))
        if latest := latest_publication(page, snapshot):
            result['latest_published'] = latest
        if src.get('fulltext'):
            detail = next(iter(page.get('preview', [])), None)
            if detail and detail['status'] == 'ok':
                result['detail'] = detail['text'][:350]
                result['message'] += '已试读一篇详情。'
            else:
                result['message'] += detail['message'] if detail else '没有符合条件的同源公开详情页。'
    except Failure as exc:
        result.update(status=exc.kind, message=exc.detail)
    except Exception:
        # Browser and client exception strings can contain private URLs or headers.
        pass
    result['duration_ms'] = round((time.monotonic() - started) * 1000)
    return result
