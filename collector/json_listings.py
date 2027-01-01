"""Small, allowlisted public JSON listings. Never request URLs from the response."""
import json
import re
from datetime import date, datetime
from urllib.parse import parse_qs, unquote, urlsplit

from .common import Failure, check_url
from .feeds import _public_link


_NBER_PATH = '/api/v1/working_page_listing/contentType/working_paper/_/_/search'


def provider(url):
    parts = urlsplit(url)
    if parts.scheme != 'https':
        return None
    if (parts.netloc.lower() == 'search.worldbank.org'
            and parts.path in ('/api/v2/wds', '/api/v3/wds')
            and parse_qs(parts.query, keep_blank_values=True).get('format') == ['json']):
        return 'WDS'
    if parts.netloc.lower() == 'www.nber.org' and parts.path == _NBER_PATH:
        return 'NBER'
    return None


def _text(value):
    if isinstance(value, dict):
        value = value.get('cdata') or value.get('cdata!')
    if not isinstance(value, str) or re.search(r'[\ud800-\udfff]', value):
        return ''
    return ' '.join(value.replace('\x00', '').split())


def _published(value, site):
    raw = _text(value)
    try:
        if len(raw) == 10:
            return date.fromisoformat(raw).isoformat()
        stamp = datetime.fromisoformat(raw)
        # WDS docdt is a document date, not an exact release time.
        if site == 'WDS':
            return stamp.date().isoformat()
        return stamp.isoformat(timespec='seconds')
    except ValueError:
        return ''


def _landing_page(row, site):
    raw = row.get('url')
    if site == 'NBER' and not raw:
        paper = _text(row.get('paper'))
        if re.fullmatch('w[0-9]{1,10}', paper):
            raw = '/papers/' + paper
    if not isinstance(raw, str) or re.search(r'[\ud800-\udfff]', raw):
        return ''
    # WDS sometimes supplies HTTP links. Only retain the public documents page.
    # Never consume pdfurl or txturl, even if the entry has no other link.
    base = 'https://www.nber.org/' if site == 'NBER' else ''
    parts = urlsplit(_public_link(base, raw))
    if site == 'NBER':
        if parts.hostname != 'www.nber.org' or not re.fullmatch('/papers/w[0-9]{1,10}/?', parts.path):
            return ''
    elif (parts.hostname != 'documents.worldbank.org' or not parts.path.strip('/')
            or '/pdf/' in unquote(parts.path).lower()):
        return ''
    try:
        return check_url(parts._replace(scheme='https').geturl())
    except Failure:
        return ''


def parse(data, site):
    try:
        body = json.loads(data)
        if site == 'WDS':
            documents = body['documents']
            if not isinstance(documents, dict):
                raise ValueError
            documents.pop('facets', None)
            rows = documents.values()
        else:
            rows = body['results']
            if not isinstance(rows, list):
                raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise Failure('layout', f'未读到 {site} 文献列表，请核对 JSON 接口格式。') from None
    if len(rows) > 500:
        raise Failure('layout', f'{site} 单页超过 500 篇，请缩小范围。')
    links = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = _landing_page(row, site)
        title = _text(row.get('display_title')) or _text(row.get('docna')) or _text(row.get('title'))
        if not url or not title or url in links:
            continue
        published = _published(row.get('docdt' if site == 'WDS' else 'public_date'), site)
        abstract = _text(row.get('abstracts')) or _text(row.get('abstract'))
        links[url] = dict(url=url, title=title[:2000], summary=abstract[:100000], published=published)
    if not links:
        raise Failure('layout', f'{site} 未返回带公开原链和标题的文献。')
    return dict(title=site, text='\n'.join(i['title'] for i in links.values()),
                links=list(links.values()), published='', description='', tables=[])
