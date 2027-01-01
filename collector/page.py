"""从静态 HTML 或浏览器渲染后的 HTML 提取可读文本。不会访问链接。"""
import re
from urllib.parse import unquote_plus, urljoin, urlsplit

from cssselect import SelectorError
from lxml import etree, html as dom

from . import imf
from .common import Failure, SECRET_KEYS
from .list_dates import link_published, page_time

_BLOCKS = set("address article blockquote br caption dd div dl dt figcaption figure "
              "h1 h2 h3 h4 h5 h6 header hr li main ol p pre section table tr ul".split())
_INVISIBLE = set("script style noscript template iframe svg canvas object".split())
_HIDDEN = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)
_TRACKING = {"gclid", "fbclid", "msclkid", "mc_cid", "mc_eid", "dclid"}


def _clean(text):
    return " ".join(text.split())


def _label(node):
    chunks = []
    _write(node, chunks)
    return _clean("".join(chunks))


def _link(base, href):
    raw = href.strip()
    if not raw or raw.startswith("#") or re.search(r"[\x00-\x20\\\x7f]", raw):
        return ""
    try:
        parts = urlsplit(urljoin(base, raw))
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.port == 0):
            return ""
    except ValueError:
        return ""
    # The Eurostat public catalogue uses a publication code, never a login token.
    # This display-only exception does not grant the downloader access to query credentials.
    if (parts.scheme == 'https' and parts.netloc == 'ec.europa.eu'
            and parts.path == '/eurostat/product' and not parts.fragment
            and re.fullmatch(r'code=[0-9]{1,2}-[0-9]{8}-[ab]p', parts.query)):
        return parts.geturl()
    query = []
    for pair in parts.query.split("&"):
        key = unquote_plus(pair.partition("=")[0]).lower()
        if key in SECRET_KEYS:
            return ""
        if key and not key.startswith("utm_") and key not in _TRACKING:
            query.append(pair)
    return parts._replace(query="&".join(query), fragment="").geturl()


def _roots(doc, selector):
    if selector is None:
        nodes = doc.xpath('//main | //*[@role="main"]') or doc.xpath("//body")
    else:
        try:
            nodes = doc.cssselect(selector)
        except (SelectorError, etree.XPathError, ValueError, TypeError) as exc:
            raise Failure("layout", "CSS 选择器无效。") from exc
        if not nodes:
            raise Failure("layout", "未找到 CSS 选择器指定的可见区域。")
    # CSS 分组可能同时选中一个容器和它的子元素。
    selected = set(nodes)
    return [n for n in nodes if selected.isdisjoint(n.iterancestors())]


def _write(node, chunks):
    """保留段落边界及内联元素前后的原始顺序。"""
    if node.tag in _BLOCKS:
        chunks.append("\n")
    if node.text:
        chunks.append(node.text if node.tag == "pre" else re.sub(r"\s+", " ", node.text))
    for child in node:
        _write(child, chunks)
        if child.tail:
            chunks.append(re.sub(r"\s+", " ", child.tail))
    if node.tag in ("th", "td"):
        chunks.append(" ")
    if node.tag in _BLOCKS:
        chunks.append("\n")


_NOTICE = re.compile(
    r'(?:.{0,120}table of contents with links to the full text in PDF format|'
    r'preface\s*\([\d.]+\s*KB pdf file\)|(?:publication(?: title)?|title)\s*:.*|'
    r'(?:download|view|read)(?: (?:the|full|report|pdf|article|more|text))*|'
    r'下载(?:报告|附件|全文|PDF)?|阅读全文|查看详情)[.。]?', re.I)


def _add_summaries(doc, source, anchors, links, base):
    """Attach only unambiguous text within the same card as a selected link."""
    try:
        cards = set(doc.cssselect(source['item_selector']))

        def owner(node):
            if node in cards:
                return node
            return next((n for n in node.iterancestors() if n in cards), None)

        destinations = {}
        for node, url in anchors:
            card = owner(node)
            if card is not None and source.get('link_contains', '') in url:
                destinations.setdefault(card, set()).add(url)
        # An issue index can feature a separate lead with links to several
        # sections of the same report. Never infer the current issue by position.
        if not destinations:
            for card in cards:
                urls = {_link(base, a.get('href')) for a in card.iter('a') if a.get('href')}
                if (len(urls) == 1 and urls <= links.keys()
                        and source.get('link_contains', '') in next(iter(urls))):
                    destinations[card] = urls
        summaries = {}
        for card, urls in destinations.items():
            if len(urls) != 1:
                continue
            url, = urls
            # A selector can address a sibling or a nested card. Never copy its text.
            nodes = [n for n in card.cssselect(source['summary_selector'])
                     if owner(n) is card and cards.isdisjoint(n.iterdescendants())]
            selected = set(nodes)
            text = ' '.join(_label(n) for n in nodes if selected.isdisjoint(n.iterancestors())).strip()
            text = re.sub(r'^(?:summary|abstract|摘要)\s*[:：]\s*', '', text, flags=re.I)
            if text and text != links[url]['title'] and not _NOTICE.fullmatch(text):
                summaries.setdefault(url, set()).add(text)
        for url, values in summaries.items():
            if len(values) == 1:
                links[url]['summary'] = values.pop()
    except (SelectorError, etree.XPathError, ValueError, TypeError) as exc:
        raise Failure('layout', '列表容器或摘要的 CSS 选择器无效。') from exc


def parse_page(html: str, url: str, selector: str | None = None, *, source=None) -> dict:
    """提取指定区域，默认选择 main 或 body。链接仅作为引用返回。"""
    parser = dom.HTMLParser(encoding="utf-8", no_network=True, remove_comments=True)
    try:
        doc = dom.document_fromstring((html.strip() or "<body></body>").encode(), parser=parser)
    except (etree.LxmlError, ValueError) as exc:
        raise Failure("layout", "网页结构无法解析。") from exc

    meta = {}
    for node in doc.xpath("//meta[@content]"):
        name = node.get("property") or node.get("name") or node.get("itemprop", "")
        meta.setdefault(name.lower(), _clean(node.get("content")))
    title = _clean(doc.findtext("head/title", "")) or meta.get("og:title", "")
    published = next((meta[k] for k in ("article:published_time", "datepublished",
                      "citation_publication_date", "dc.date.issued", "pubdate") if meta.get(k)), "")
    base = url
    for href in doc.xpath("//head/base/@href")[:1]:
        candidate = _link(url, href)
        if candidate and urlsplit(candidate)[:2] == urlsplit(url)[:2]:
            base = candidate

    for node in list(doc.iterdescendants()):
        if (node.tag in _INVISIBLE or "hidden" in node.attrib or node.get("aria-hidden") == "true"
                or _HIDDEN.search(node.get("style", ""))
                or (selector is None and (node.tag in ("nav", "footer", "aside")
                                         or node.get("role") == "navigation"))):
            node.drop_tree()
    # libxml can place HTML5 tags such as <main> inside an implicit head in
    # fragments like <meta charset=...><main>...</main>. Preserve that content.
    for head in doc.xpath("//head"):
        if doc.find('body') is None:
            body = dom.Element('body')
            doc.append(body)
            for child in list(head):
                if child.tag not in ('meta', 'title', 'link', 'base'):
                    body.append(child)
        head.drop_tree()

    reference_dates = imf.prepare(doc, url)
    roots = _roots(doc, selector)
    # Card links can be empty overlays pointing at a visible sibling heading.
    labels = {n.get('id'): n for n in doc.iter() if n.get('id')}
    label_cache = {}

    def link_label(node):
        headings = list(node.iterdescendants('h2', 'h3', 'h4', 'h5', 'h6'))
        if not headings:
            # Report cards often include a date or an action next to the heading.
            headings = [n for n in node.iterdescendants('span', 'p', 'div')
                        if any(c in ('top_news_title', 'title') or c.endswith('__title')
                               for c in n.get('class', '').split())]
        if len(headings) == 1:
            title = _label(headings[0])
            if title:
                return title
        title = _label(node) or node.get('aria-label')
        if not title:
            refs = node.get('aria-labelledby', '').split()[:8]
            for k in refs:
                if k in labels and k not in label_cache:
                    label_cache[k] = _label(labels[k])[:500]
            title = ' '.join(label_cache[k] for k in refs if k in label_cache)
        return title or node.get('title') or node.xpath('string(.//img/@alt)')

    chunks, links, tables, dates = [], {}, [], []
    anchors = [] if source and source.get('summary_selector') else None
    conflicting = set()
    for root in roots:
        _write(root, chunks)
        chunks.append("\n")
        for node in root.iter("h1", "a", "table", "time"):
            if node.tag == "h1" and not title:
                title = _label(node)
            elif (node.tag == "time" and node.get("datetime")
                  and "datemodified" not in node.get("itemprop", "").lower()):
                dates.append(node)
            elif node.tag == "a":
                # An explicitly selected card can contain separate author links.
                if root.tag == "a" and node is not root:
                    continue
                link = _link(base, node.get("href", ""))
                label = link_label(node)
                if link and _clean(label):
                    entry = links.setdefault(link, {"title": _clean(label), "url": link})
                    if anchors is not None:
                        anchors.append((node, link))
                    stamp = link_published(node) or reference_dates.get(node)
                    if stamp and link not in conflicting:
                        if entry.setdefault("published", stamp) != stamp:
                            del entry["published"]
                            conflicting.add(link)
            elif node.tag == "table":
                rows = [[_label(cell) for cell in tr.xpath("./th|./td")]
                        for tr in node.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr")]
                if rows:
                    tables.append(rows)
    if anchors:
        _add_summaries(doc, source, anchors, links, base)
    return {
        "title": title,
        "text": "\n".join(filter(None, map(_clean, "".join(chunks).splitlines()))),
        "links": list(links.values()),
        "published": published or (page_time(dates[0]) if len(dates) == 1 else ""),
        "description": meta.get("description") or meta.get("og:description", ""),
        "tables": tables,
    }


def needs_browser(html: str, page: dict) -> bool:
    """仅在发现动态页面迹象时建议渲染，不以正文长度作判断。"""
    text = page["text"]
    if not re.search(r"<script\b", html, re.I):
        return False
    if not text and not page["links"]:
        return True
    if re.search(r"""<[\w-]+\s+[^<>]*\b(?:aria-busy=['"]true['"]|"""
                 r"""(?:id|class)=['"](?:app|root|__next|__nuxt)['"][^<>]*>\s*</)""", html, re.I):
        return True
    return bool(re.search(
        r"(?:^|\n)[ ]*(?:loading(?:[ ]+(?:data|results|content|more|articles|reports?|news))?|"
        r"正在加载(?:中)?|加载中|(?:please |you (?:need|have) to )?enable javascript\b[^\n]*)"
        r"[ .…！!。]*(?:$|\n)", text, re.I))
