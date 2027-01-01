"""Attach a date to its own HTML listing entry, never to the whole list."""
from itertools import islice
import re

from .documents import publication_key


_ROWS = ('article', 'li', 'tr')
_MAX_CARD_NODES = 120
_CARD = re.compile(r'(?:^|[\s_-])(?:card|item|teaser|result|entry|post|article)(?:\s|$)', re.I)
_TITLE = re.compile(r'title|headline|heading', re.I)
_AUX = re.compile(r'(?:^|[\s_-])(?:authors?|byline|tags?|category|categories|taxonomy)(?:[\s_-]|$)', re.I)
_ORDINAL = re.compile(r'(\d{1,2})(st|nd|rd|th) of ([a-z]+ \d{4})', re.I)
_META = re.compile(r'date|publish|meta|footer|bottom-text|__type', re.I)
_OTHER = re.compile(r'updat|modif|revis|event|calendar|meeting|webinar|deadline|start[-_]?date|end[-_]?date|'
                    r'更新|修改|活动|会议|截止', re.I)
_PUBLISHED = re.compile(r'^(?:published(?: on)?|publication date|发布日期|发布时间|发布于)\s*[:：]?\s*', re.I)


def _card(anchor):
    # CSS selectors often match only the heading link, excluding its date sibling.
    for node in islice(anchor.iterancestors(), 6):
        if node.tag in _ROWS or _CARD.search(node.get('class', '')):
            return node
        if node.tag in ('body', 'main', 'section', 'ul', 'ol', 'table', 'a'):
            break
    return anchor


def page_time(node):
    """A lone date on a linked card belongs to that item, not its parent page."""
    card = _card(node)
    if (card is not node and 'card' in card.get('class', '').lower()
            and any(n.get('href') for n in card.iter())):
        return ''
    return node.get('datetime')


def _auxiliary(link, card):
    # A linked author or category is not a second article. Unmarked links still count.
    if ('meta-text' in link.get('class', '') and
            re.search(r'/(?:authors?|people|contributors?)/', link.get('href', ''), re.I)):
        return True
    while link is not card:
        if _AUX.search(link.get('class', '')) or link.get('rel', '') in ('author', 'tag'):
            return True
        link = link.getparent()
    return False


def _candidate(node):
    if node.tag == 'time':
        return node.get('datetime') or node.text or ''
    if node.get('itemprop', '').lower() == 'datepublished':
        return node.get('content') or node.text or ''
    if node.tag not in ('li', 'div', 'span', 'p', 'td') or _TITLE.search(node.get('class', '')):
        return ''
    # A standalone footnote on a publication card, e.g. <p><small>9th of November 2026</small></p>.
    if (node.tag == 'p' and len(node) == 1 and node[0].tag == 'small'
            and 'card-body' in node.getparent().classes and not len(node[0])
            and not _OTHER.search(node[0].get('class', '') + ' ' + node[0].get('itemprop', ''))):
        match = _ORDINAL.fullmatch(' '.join(node.itertext()).strip())
        if match:
            day = int(match[1])
            suffix = 'th' if 11 <= day <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(day % 10, 'th')
            if match[2].lower() == suffix:
                return f'{day} {match[3]}'
        return ''
    if len(node) == 1 and node[0].tag in ('b', 'strong'):
        text = ' '.join(node.itertext()).strip()
    elif len(node) == 0:
        text = (node.text or '').strip()
    else:
        return ''
    if len(text) > 128:
        return ''
    # A badge above a card title may be preceded by a separate badge such as “Updated”.
    if ('badge-text' in node.classes and 'badge' in node.getparent().classes
            and 'eyebrow' in node.getparent().getparent().classes):
        previous = node.getparent().getprevious()
        if previous is None or not _OTHER.search(' '.join(previous.itertext())):
            return text
        return ''
    if _PUBLISHED.match(text):
        return _PUBLISHED.sub('', text)
    # Report cards can put a type or a page count alongside the date.
    if _META.search(node.get('class', '') + ' ' + node.getparent().get('class', '')):
        return re.sub(r'\s*•\s*\d+ pages?$', '', text.rsplit(' — ', 1)[-1], flags=re.I)
    if node.getparent().tag in _ROWS:
        return text
    return ''


def link_published(anchor):
    """Only one destination and one unambiguous date within a bounded card."""
    card = _card(anchor)
    if any(_OTHER.search(n.get('class', '')) for n in islice(card.iterancestors(), 2)):
        return ''
    nodes = list(islice(card.iter(), _MAX_CARD_NODES + 1))
    if len(nodes) > _MAX_CARD_NODES:
        return ''
    dates, excluded = set(), set()
    for node in nodes:
        if node.tag == 'a' and node.get('href'):
            if _auxiliary(node, card):
                if node is anchor:
                    return ''
                excluded.add(node)
            elif node.get('href') != anchor.get('href'):
                return ''
    for node in nodes:
        parent = node.getparent()
        markers = ' '.join(node.get(k, '') for k in ('class', 'itemprop', 'itemtype'))
        if (node in excluded or parent in excluded or _OTHER.search(markers)
                or node.tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6')):
            excluded.add(node)
            continue
        value = _candidate(node)
        if not value:
            continue
        previous = node.getprevious()
        prefix = parent.text if previous is None else (previous.tail or '').strip() or previous.text
        if (_OTHER.search((prefix or '')[-40:]) or _OTHER.search((node.text or '')[:40])
                or previous is not None and _OTHER.search(previous.get('class', ''))):
            continue
        day = publication_key(value)
        if day:
            dates.add(day)
    return dates.pop() if len(dates) == 1 else ''
