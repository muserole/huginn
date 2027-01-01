"""Normalize the fields shared by the source adapters and SQLite library."""
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
import re


MAIL_CHANNELS = ('mail', 'patrol', 'followup')
_QUALITY = {'title': 0, 'summary': 1, 'full': 2}
_ITEM_LIMIT = 100_000


def clean(value):
    # SQLite length() and substr() stop at the first NUL in a TEXT value.
    return value.replace('\x00', ' ').strip() if isinstance(value, str) else ''


def published_time(value):
    """Convert explicit instants to UTC. Never infer a time or a local offset."""
    raw = clean(value)
    if not raw or len(raw) > 128:
        return raw
    try:
        if re.fullmatch(r'\d{8}', raw):
            return date.fromisoformat(raw).isoformat()
        # Require a clock: fromisoformat alone treats a bare date as midnight.
        if re.fullmatch(r'(?:\d{4}-\d{2}-\d{2}|\d{8})[T ]\d{2}(?::?\d{2}){0,2}(?:[.,]\d+)?'
                        r'(?:\s*(?:Z|UTC|GMT|[+-]\d{2}(?::?[0-5]\d)?))?', raw, re.I):
            dt = datetime.fromisoformat(re.sub(r'(?:UTC|GMT|Z)$', '+00:00', raw, flags=re.I))
        elif re.fullmatch(r'(?:[a-z]{3},?\s+)?\d{1,2}\s+[a-z]{3}\s+\d{4}\s+\d{1,2}:\d{2}'
                          r'(?::\d{2})?(?:\s+(?:UTC?|GMT|[+-]\d{2}[0-5]\d))?', raw, re.I):
            # An ambiguous abbreviation such as CST can refer to different zones.
            dt = parsedate_to_datetime(raw)
        else:
            return raw
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return dt.isoformat(timespec='seconds')
    except (ValueError, TypeError, OverflowError):
        return raw


_MONTHS = {alias: number for number, month in enumerate(
    'january february march april may june july august september october november december'.split(), 1)
    for alias in (month, month[:3])}
_MONTHS['sept'] = 9


def publication_key(text):
    """Accept complete, unambiguous calendar dates. Never infer a zone or clock."""
    if not isinstance(text, str) or len(text) > 128:
        return ''
    return _date_key(text)


@lru_cache(maxsize=4096)
def _date_key(text):
    if not text:
        return ''
    text = ' '.join(text.split())
    text = re.sub(r'^(\d{4})年(\d{1,2})月(\d{1,2})日', r'\1-\2-\3', text)
    try:
        match = re.fullmatch(r'(\d{4})([-./])(\d{1,2})\2(\d{1,2})([Tt ].+)?', text)
        if match:
            day = date(int(match[1]), int(match[3]), int(match[4]))
            if not match[5]:
                return day.isoformat()
            text = day.isoformat() + match[5].upper()
        stamp = published_time(text)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\+00:00)?)?', stamp):
            datetime.fromisoformat(stamp)
            return stamp
        text = text.lower()
        match = re.fullmatch(r'(\d{1,2}) ([a-z]+)\.? (\d{4})', text)
        if match:
            return date(int(match[3]), _MONTHS[match[2]], int(match[1])).isoformat()
        match = re.fullmatch(r'([a-z]+)\.? (\d{1,2}),? (\d{4})', text)
        if match:
            return date(int(match[3]), _MONTHS[match[1]], int(match[2])).isoformat()
    except (KeyError, ValueError, OverflowError):
        pass
    return ''


def search_keys(sort):
    # Descending tuple for both interfaces. Within one poll the lowest id
    # is the first new item on the page, not the last.
    if sort == 'published':
        return ('publication_key(d.published)', 'd.collected_at', '-d.id')
    if sort == 'collected':
        return ('d.collected_at', '-d.id')
    if sort == 'updated':
        return ('r.revision',)
    raise ValueError('排序方式应为 published、collected 或 updated。')


def content(text, kind, *, bounded=True):
    """Return the stored text and its actual completeness, including size limits."""
    body = clean(text)
    if not body:
        return '', 'title'
    if bounded and len(body) > _ITEM_LIMIT:
        return body[:_ITEM_LIMIT], 'summary'
    return body, 'full' if kind in (None, 'full') else 'summary'


def richer(left, right):
    return _QUALITY.get(left, -1) > _QUALITY.get(right, -1)


def normalize(src, item):
    """Apply the configured source's channel boundary before looking up old fields."""
    channel = item['channel']
    source = src.get('kind', 'web')
    allowed = MAIL_CHANNELS if source == 'mail' else (source,)
    if channel not in allowed or channel not in ('web', 'rss', *MAIL_CHANNELS):
        raise ValueError('资料渠道与信源类型不匹配。')
    body, kind = content(item.get('text'), item.get('content_kind'), bounded=channel != 'web')
    url = item.get('url') or ''
    if not isinstance(url, str) or '\x00' in url:
        url = ''
    external_id = item.get('external_id')
    if external_id is None or external_id == '':
        external_id = url.strip()
    if not isinstance(external_id, str) or not external_id.strip() or '\x00' in external_id:
        raise ValueError('资料缺少有效标识或原文网址。')
    return dict(channel=channel, external_id=external_id, url=url.strip(),
                title=clean(item.get('title'))[:2000], text=body, content_kind=kind,
                published=published_time(item.get('published')),
                sender=clean(item.get('sender')) if channel in MAIL_CHANNELS else '',
                failure_id=clean(item.get('failure_id')) if channel == 'followup' else '')
