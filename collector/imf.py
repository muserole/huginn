"""Adapt the public HTML summaries served by IMF, without fetching other pages."""
import re
from collections import defaultdict
from urllib.parse import urlsplit

from lxml import html as dom

from .documents import publication_key


_REPORT = r'https://www\.imf\.org/en/publications/(?:weo|gfsr|fm)/issues/[\w./-]+'
_TRACKED = re.compile(rf'({_REPORT})(?:\?cid=[\w-]+)?', re.I)
_SPLIT = re.compile(rf'\]\(({_REPORT})(?:\?cid=[\w-]+)?\)$', re.I)


def prepare(doc, url):
    """Repair a split Markdown reference only on the official flagship listing."""
    parts = urlsplit(url)
    if parts.hostname != 'www.imf.org':
        return {}
    path = parts.path.lower().rstrip('/')
    if path == '/en/topics/artificial-intelligence':
        return _topic_dates(doc)
    if path == '/en/home':
        for li in doc.xpath('//article/ul/li[not(*) and starts-with(normalize-space(.),"[")]'):
            paragraph = li.getparent().getnext()
            if paragraph is None or paragraph.tag != 'p' or len(paragraph):
                continue
            match = _SPLIT.search((paragraph.text or '').strip())
            if match:
                anchor = dom.Element('a', href=match[1])
                anchor.text, li.text = li.text.strip()[1:], None
                li.append(anchor)
        # The same report can recur with a campaign parameter and a shorter label.
        for anchor in doc.xpath('//a[@href]'):
            match = _TRACKED.fullmatch(anchor.get('href'))
            if match:
                anchor.set('href', match[1])
    return {}


def _topic_dates(doc):
    # A separate list carries visible dates. Join only unambiguous exact
    # titles of publications/blogs, never dates of speeches, panels or events.
    dates, links = defaultdict(set), defaultdict(list)
    for li in doc.xpath('//article/ul/li[not(*)]'):
        title, sep, value = (li.text or '').rpartition(' — ')
        if sep and (day := publication_key(value)):
            dates[' '.join(title.split())].add(day)
    for anchor in doc.xpath('//article/ul/li/a[@href]'):
        if re.match(r'https://www\.imf\.org/en/(?:blogs/articles|publications)/', anchor.get('href'), re.I):
            links[' '.join(anchor.text_content().split())].append(anchor)
    return {links[title][0]: next(iter(dates[title])) for title in links.keys() & dates.keys()
            if title and len(links[title]) == len(dates[title]) == 1}
