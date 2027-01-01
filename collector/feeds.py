"""Bounded RSS/Atom and OPML ingestion. Feed items and OPML URLs are never followed."""
import asyncio
import hashlib
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urlsplit

import httpx
from lxml import etree, html

from .access import MAX_HTML, origin
from .common import Failure, check_url
from .documents import content, richer
from .page import _link


_MAX_SOURCES = 1000
_MAX_ITEMS = 500
_UNSAFE = re.compile(
    r'(?:^|[/?#&;\s:=])(?:auth(?:orization)?|(?:api|access|o?auth|refresh|private|client)?[-_]?'
    r'(?:token|key|secret)|sig(?:nature)?|pass(?:word|wd)?|session(?:id)?|cookie|jwt|ticket|'
    r'x-(?:amz|goog)-[a-z-]+)\s*[:=/]|[\w.+-]{1,64}@[\w.-]{1,253}\.[a-z]+|[a-z0-9_+]{32,}', re.I)
_CONTROLS = re.compile(r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]')
_RDF_ABOUT = '{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about'


def _xml(data, base=None):
    if not isinstance(data, (str, bytes)) or len(data) > MAX_HTML:
        raise ValueError
    encoding = None
    if isinstance(data, str):
        data, encoding = data.encode(), 'utf-8'
    if len(data) > MAX_HTML or re.search(br'<!\s*(?:DOCTYPE|ENTITY)\b', data.replace(b'\x00', b''), re.I):
        raise ValueError
    parser = etree.XMLParser(encoding=encoding, resolve_entities=False, no_network=True,
                             load_dtd=False, huge_tree=False, remove_comments=True, remove_pis=True)
    root = etree.fromstring(data, parser, base_url=base)
    if root.getroottree().docinfo.doctype or sum(1 for _ in root.iter()) > 50000:
        raise ValueError
    return root


# Official WDS landing pages use a UUID-like public document identifier.
# Match the entire canonical path. Never exempt parameters, fragments or other hosts.
_WDS_ITEM = re.compile(r'https?://documents[.]worldbank[.]org/curated/en/[0-9]{18}/IDU[0-9a-f]{37}')

# ECB uses /key/ for speeches and long descriptive filenames for reports.
# Only recognize dated, public publication paths, without queries or fragments.
_ECB_ITEM = re.compile(
    r'https://www[.]ecb[.]europa[.]eu/{1,2}(?:'
    r'press/key/date/[0-9]{4}/html/ecb[.]sp[0-9]{6}(?:_[0-9]+)?~[0-9a-f]{10}|'
    r'press/projections/html/ecb[.]projections[0-9]{6}_(?:ecb|eurosystem)staff~[0-9a-f]{10}|'
    r'press/pubbydate/[0-9]{4}/html/ecb[.]macroprudentialps_(?:backgroundnote|keyprinciples)[0-9]{6}|'
    r'pub/pdf/other/ecb[.]eurosystem_positionpaper_on_reforms[0-9]{6})[.]en[.](?:html|pdf)')


def _sensitive(value):
    # Reject names and URLs exposing credentials, including percent-encoded keys.
    if len(value) > 4096:
        return True
    if _WDS_ITEM.fullmatch(value) or _ECB_ITEM.fullmatch(value):
        return False
    decoded = unquote(unquote(value))
    return bool(_UNSAFE.search(decoded) or _CONTROLS.search(decoded))


def _public_link(base, value):
    value = (value or '').strip()
    if not value or _sensitive(value):
        return ''
    url = _link(base, value)
    try:
        parsed = urlsplit(url)
        # Only display links. No article or PDF is requested by this module.
        if parsed.port not in (None, 80, 443) or _sensitive(url):
            return ''
        check_url(f'https://{parsed.hostname}/')
    except (ValueError, Failure):
        return ''
    return url


def _date(node, fields=('published', 'pubDate', 'issued', 'date')):
    for field in fields:
        raw = node.findtext('{*}' + field, '').strip()
        if not raw or len(raw) > 100:
            continue
        try:
            try:
                dt = datetime.fromisoformat(raw)
                if len(raw) == 10:
                    return dt.date().isoformat()
            except ValueError:
                dt = parsedate_to_datetime(raw)
            if dt.tzinfo:
                dt = dt.astimezone(timezone.utc)
            return dt.isoformat(timespec='seconds')
        except (ValueError, TypeError, OverflowError):
            continue
    return ''


def _chunks(node):
    # Handles both Atom XHTML children and HTML fragments parsed from CDATA.
    if node.text:
        yield node.text
    for child in node:
        tag = child.tag.rpartition('}')[2].rsplit(':', 1)[-1].lower()
        block = tag in ('p', 'div', 'br', 'li', 'tr', 'blockquote', 'h1', 'h2', 'h3', 'section')
        if block:
            yield '\n'
        if tag not in ('script', 'style', 'noscript', 'template', 'iframe', 'svg', 'object'):
            yield from _chunks(child)
        if block:
            yield '\n'
        if child.tail:
            yield child.tail


def _plain(node):
    if node is None:
        return ''
    raw = node.text or ''
    if not len(node) and re.search(r'<[!/a-zA-Z][^<>]{0,2000}>|&(?:#?\w+);', raw):
        parser = html.HTMLParser(no_network=True, remove_comments=True, remove_pis=True)
        node = html.fragment_fromstring(raw, create_parent='div', parser=parser)
    lines = ''.join(_chunks(node)).splitlines()
    return '\n'.join(filter(None, (' '.join(_CONTROLS.sub(' ', line).split()) for line in lines)))


def _entry(node, base):
    guid = (node.findtext('{*}guid') or node.findtext('{*}id') or node.get(_RDF_ABOUT, '')).strip()
    url = ''
    for link in node.findall('{*}link'):
        if link.get('rel', 'alternate') != 'alternate':
            continue
        url = _public_link(link.base or base, link.get('href') or link.text)
        if url:
            break
    if not url and (node.get(_RDF_ABOUT) or
                    (guid.startswith(('https://', 'http://')) and
                     node.find('{*}guid') is not None and
                     node.find('{*}guid').get('isPermaLink', 'true').lower() != 'false')):
        url = _public_link(node.base or base, guid)
    heading = ' '.join(_plain(node.find('{*}title')).split())
    text, kind = '', 'title'
    for field in ('encoded', 'content', 'summary', 'description'):
        section = node.find('{*}' + field)
        if section is None or section.get('src'):
            continue
        if field == 'content' and section.get('type', 'text') not in (
                'text', 'html', 'xhtml', 'text/plain', 'text/html', 'application/xhtml+xml'):
            continue
        candidate = _plain(section)
        # Some feeds repeat the headline in description. Keep trying other
        # fields and compare only with an explicit, untruncated headline.
        if not candidate or (field in ('summary', 'description') and ' '.join(candidate.split()) == heading):
            continue
        # A syndicated excerpt can occupy a content:encoded element. Preserve
        # its wording but do not advertise a visibly cut-off teaser as full.
        full = field in ('encoded', 'content') and not candidate.endswith(('…\nSource', '...\nSource'))
        text, kind = content(candidate, 'full' if full else 'summary')
        break
    title = heading[:500] or text.partition('\n')[0][:120]
    if not title:
        return None
    published = _date(node)
    # Never retain raw GUIDs. Some providers include private URLs or email addresses in them.
    # Preserve the legacy key for the rare item without a link or ID. A feed's
    # modification time still isn't a publication date.
    identity = guid or url or (title + '\n' + _date(
        node, ('published', 'pubDate', 'date', 'updated', 'issued', 'modified')))
    return dict(title=title, url=url, text=text, published=published,
                external_id=hashlib.sha256(identity.encode()).hexdigest(),
                channel='rss', content_kind=kind)


def _items(data, base):
    try:
        root = _xml(data, base)
    except etree.XMLSyntaxError:
        # Some ECB descriptions contain a literal R&D outside CDATA. Repair
        # only this known token on those feeds, then run the same strict parser.
        if base not in ('https://www.ecb.europa.eu/rss/wppub.html',
                        'https://www.ecb.europa.eu/rss/pub.html'):
            raise
        raw = data.encode('utf-8') if isinstance(data, str) else data
        if b'<![CDATA[' in raw or b'R&D' not in raw:
            raise
        root = _xml(re.sub(br'\bR&D\b(?!;)', b'R&amp;D', raw), base)
    path = {'rss': '{*}channel/{*}item', 'feed': '{*}entry', 'RDF': '{*}item'}.get(
        etree.QName(root).localname)
    if not path:
        raise ValueError
    rows = {}
    for i, node in enumerate(root.iterfind(path), 1):
        if i > _MAX_ITEMS:
            raise Failure('layout', '订阅单次返回条目超过 500 条，请缩小订阅范围。')
        item = _entry(node, base)
        if not item:
            continue
        previous = rows.get(item['external_id'])
        if previous:
            # Duplicate GUIDs can split a single entry's body and metadata.
            # Preserve feed order and prefer the first entry on a quality tie.
            if not richer(item['content_kind'], previous['content_kind']):
                item, previous = previous, item
            for field in ('url', 'published'):
                item[field] = item[field] or previous[field]
        rows[item['external_id']] = item
    if not rows:
        raise Failure('layout', '未找到有效订阅条目，请核对地址和订阅格式。')
    return list(rows.values())


async def fetch_feed(src, access):
    """Use the scheduler's HTTP client, origin cooldowns, redirect and robots policy."""
    result = dict(method='rss')
    try:
        url = check_url(src['url'], access.local)
        if origin(url) in access.paused:
            raise access.paused[origin(url)]
        async with asyncio.timeout(src.get('timeout', 25)):
            final, text = await access.html(url, feed=True)
            # Original bytes preserve the XML declaration's character encoding.
            data = access.document[1] if getattr(access, 'document', None) else text
            try:
                items = _items(data, final)
            except (etree.Error, ValueError, RecursionError, LookupError):
                raise Failure('layout', '订阅 XML 无效、超出限制或包含不支持的声明。') from None
        result.update(status='ok', items=items)
    except Failure as exc:
        result.update(status=exc.kind, message=exc.detail)
        if exc.pause:
            access.paused[exc.origin or origin(src['url'])] = exc
        if exc.retry_after is not None:
            result['retry_after_seconds'] = exc.retry_after
    except (TimeoutError, httpx.TimeoutException):
        result.update(status='timeout', message='读取订阅超时，请稍后再试。')
    except (httpx.RequestError, httpx.InvalidURL, OSError, ValueError):
        result.update(status='network', message='订阅请求失败，请核对地址和网络。')
    except Exception:
        result.update(status='error', message='订阅处理异常，请核对格式。')
    return result


def _label(node):
    if node is None:
        return ''
    return ' '.join((node.get('title') or node.get('text') or '').split())


def opml_sources(text: str) -> dict:
    """Preview disabled candidates only. Never resolve, download or log OPML input."""
    try:
        root = _xml(text)
        body = root.find('{*}body')
        if etree.QName(root).localname != 'opml' or body is None:
            raise ValueError
    except (etree.Error, ValueError, RecursionError, LookupError):
        raise ValueError('OPML 格式无效、超出限制或包含不支持的声明。') from None

    sources, seen, names, skipped = [], set(), set(), 0
    for node in body.iter('{*}outline'):
        url = next((v.strip() for k, v in node.attrib.items() if k.lower() == 'xmlurl'), '')
        if not url and node.find('{*}outline') is not None:
            continue  # Folder, not a subscription.
        try:
            if len(sources) >= _MAX_SOURCES or _sensitive(url):
                raise ValueError
            parsed = urlsplit(check_url(url))
            if len(parsed.hostname) > 253 or any(
                not label or len(label) > 63 or label.startswith('-') or label.endswith('-')
                for label in parsed.hostname.removesuffix('.').split('.')
            ):
                raise ValueError
            name = _label(node) or parsed.hostname
            category = _label(node.getparent()) or '未分类'
            if _sensitive(name) or _sensitive(category):
                raise ValueError
            key = (parsed.hostname.rstrip('.'), parsed.path or '/', parsed.query)
            if key in seen:
                raise ValueError
        except (Failure, ValueError):
            skipped += 1
            continue
        name = name[:160]
        candidate, number = name, 1
        while candidate in names:
            number += 1
            candidate = f'{name[:150]}（{number}）'
        names.add(candidate)
        seen.add(key)
        sources.append(dict(name=candidate, url=url, kind='rss', category=category[:160],
                            enabled=False, interval_minutes=60))
    return dict(sources=sources, skipped=skipped)
