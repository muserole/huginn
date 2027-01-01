"""One level of public HTML articles from an already checked listing."""
import asyncio
import re
import time
from urllib.parse import unquote, urlsplit

from .access import origin
from .common import Failure, check_url
from .fetch import fetch_page
from .windows import in_window


# Skip recognizable attachments before contacting the site. The ordinary
# transport still rejects attachment headers, non-HTML responses and PDF data.
_FILE = re.compile(
    r'(?:\.|[?&](?:format|type|filetype|ext)=)'
    r'(?:pdf|epub|doc[mx]?|ppt[mx]?|xls[bmx]?|rtf|od[pts]|csv|tsv|txt|xml|rss|json|'
    r'zip|rar|7z|tar|tgz|gz|bz2|exe|dmg|png|jpe?g|gif|webp|svg|mp[34]|mov|avi|wav)'
    r'(?=$|[/;?&#])|/(?:downloads?|attachments?)(?=$|[/;?])|[?&]download(?:=|&|$)', re.I)
_PRIVATE = re.compile(r'/(?:login|logout|sign-in|sign-out|account|admin|auth|captcha)(?:/|$)', re.I)
_GAP = 1


def _articles(src, result, local):
    site = origin(src['url'])
    contains = src.get('link_contains') or ''
    seen = set()
    for url in (src['url'], result.get('url')):
        if url:
            parts = urlsplit(url)
            seen.add((parts.path or '/', parts.query))
    for link in result.get('links') or []:
        if not isinstance(link, dict):
            continue
        url = link.get('url')
        if not isinstance(url, str) or not url or contains not in url:
            continue
        try:
            check_url(url, local)
        except Failure:
            continue
        parts = urlsplit(url)
        key = (parts.path or '/', parts.query)
        if key in seen or origin(url) != site:
            continue
        if _FILE.search(unquote(url)) or _PRIVATE.search(unquote(parts.path)):
            continue
        seen.add(key)
        yield url, link.get('title') or ''


async def _article(url, title, options, access):
    # Do not carry listing clicks, waits, session profiles or raw responses over.
    row = dict(url=url, title=title, text='', published='', message='')
    try:
        page = await fetch_page(dict(options, url=url), access)
    except Exception:
        return dict(row, status='error', message='详情页读取异常，请稍后核对。')
    if page['status'] != 'ok':
        row.update(status=page['status'], message=page.get('message') or '无法读取详情页。')
        if page.get('retry_after_seconds') is not None:
            row['retry_after_seconds'] = page['retry_after_seconds']
        return row
    if not (page.get('text') or '').strip():
        return dict(row, status='layout', message='未提取到正文，请核对详情页选择器。')
    return dict(row, status='ok', title=page.get('title') or title, text=page['text'],
                published=page.get('published') or '')


async def enrich(src, result, access, wanted):
    """Read a bounded batch in listing order, preserving original URLs as record keys."""
    limit = min(10, src.get('detail_limit', 3))
    site = origin(src['url'])
    if result.get('status', 'ok') != 'ok' or result.get('warning') or limit < 1 or site in access.paused:
        return []
    options = {key: src[key] for key in ('timeout', 'mode', 'resource_origins') if key in src}
    if src.get('detail_selector'):
        options['selector'] = src['detail_selector']
        if src.get('mode') == 'browser':
            options['wait_for'] = src['detail_selector']
    rows = []
    clock = getattr(access, 'clock', time.time)
    previous = getattr(access, 'stop_on_limit', False)
    access.stop_on_limit = True
    try:
        for url, title in _articles(src, result, access.local):
            if not wanted(url):
                continue
            # Leave a gap even after the listing. Access.before applies longer
            # site-specific delays and checks robots.txt on each target path.
            await asyncio.sleep(_GAP)
            if site in access.paused or not in_window(src, clock()):
                break
            row = await _article(url, title, options, access)
            rows.append(row)
            if (len(rows) == limit or site in access.paused or 'retry_after_seconds' in row
                    or row['status'] in ('limited', 'blocked', 'verification', 'robots')):
                break
    finally:
        access.stop_on_limit = previous
    return rows
