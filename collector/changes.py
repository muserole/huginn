"""比较两个成功抓取的页面。只有调用方可以保存新快照。"""
import re

from .common import Failure
from .documents import publication_key


HISTORY_LIMIT = 5000
NAV = re.compile(
    r'home|about( us)?|contact( us)?|search|menu|login|sign in|subscribe|news|publications|'
    r'privacy( policy)?|terms( of use)?|back to top|next|prev(ious)?|read more|learn more|'
    r'view all|more|loading[. …]*|首页|关于我们|联系我们|搜索|导航|登录|更多|下一页|上一页|[0-9]{1,3}', re.I)


def _clean(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def _links(source, previous, page):
    contains = source.get("link_contains") or ""
    current = {}
    for link in page.get("links") or []:
        if not isinstance(link, dict):
            continue
        url = link.get("url")
        title = _clean(link.get("title"))
        if isinstance(url, str) and url.strip() and title and contains in url:
            current.setdefault(url.strip(), title)
            if len(current) > HISTORY_LIMIT:
                raise Failure("layout", f"单页有效链接超过 {HISTORY_LIMIT} 条，请缩小页面区域或增加链接过滤条件。")
    if not current:
        raise Failure("layout", "没有匹配到有效链接，请核对页面区域和链接过滤条件。")

    history = dict(previous["history"]) if previous is not None else {}
    changes = []
    for url, title in current.items():
        # 再次看见时移到末尾，暂时消失的链接继续保留。
        old = history.pop(url, None)
        history[url] = title
        if previous is None or title == old:
            continue
        if old is None:
            changes.append({"kind": "added", "title": title, "url": url})
        else:
            changes.append({"kind": "retitled", "title": title, "url": url,
                            "before": old, "after": title})
    # JSON 对象可能按键排序，使用数组保留最近出现的顺序。
    recent = [[url, history[url]] for url in list(history)[-HISTORY_LIMIT:]]
    return {"track": "links", "count": len(current), "history": recent}, changes


def _excerpt(text, index):
    start, end = max(0, index - 40), index + 100
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def _text(source, previous, page):
    text = _clean(page.get("text"))
    if not text:
        raise Failure("layout", "没有提取到正文，请核对页面区域和加载条件。")
    snapshot = {"track": "text", "count": len(text), "text": text}
    if previous is None or previous["text"] == text:
        return snapshot, []
    old = previous["text"]
    # 长文只展示第一处不同及其上下文，追加或截短时定位到较短正文的末尾。
    index = next((i for i, (a, b) in enumerate(zip(old, text)) if a != b), min(len(old), len(text)))
    return snapshot, [{"kind": "changed", "title": page.get("title") or source.get("name") or "网页正文",
                       "url": page.get("url") or source.get("url", ""),
                       "before": _excerpt(old, index), "after": _excerpt(text, index)}]


def compare(source: dict, previous: dict | None, page: dict) -> tuple[dict, list[dict]]:
    """首次抓取仅建立基线。失败时不改变旧快照。"""
    if not isinstance(page, dict) or page.get("status", "ok") != "ok":
        raise Failure("layout", "页面抓取失败，无法比较内容。")
    track = source.get("track", "links")
    if previous is not None and previous.get("track") != track:
        raise Failure("layout", "监测模式已改变，请重新建立基线。")
    if track == "links":
        return _links(source, previous, page)
    if track == "text":
        return _text(source, previous, page)
    raise Failure("layout", "监测模式应为 links 或 text。")


def checked_snapshot(source, previous, page):
    """Reject incomplete lists before following links or committing a new baseline."""
    if page.get('warning'):
        raise Failure('layout', page['warning'])
    snapshot, changes = compare(source, previous, page)
    count = snapshot['count']
    if count < source.get('min_links', 1):
        raise Failure('layout', f'仅找到 {count} 条链接，低于设定下限，已保留上次记录。')
    if snapshot['track'] == 'links':
        current = snapshot['history'][-count:]
        # A single short headline or a list of numeric identifiers can be valid.
        navigation = (count >= 2 and all(NAV.fullmatch(title) for _, title in current)
                      and any(not title.isdecimal() for _, title in current))
    else:
        navigation = bool(re.fullmatch(
            r'loading[. …]*|please wait[. …]*|加载中[. …]*|正在加载[. …]*|请稍候[. …]*',
            snapshot['text'], re.I))
    if navigation:
        raise Failure('layout', '仅提取到导航或加载提示，已保留上次记录。请核对栏目范围。')
    return snapshot, changes


def latest_publication(page, snapshot=None):
    """Use only items actually selected for a preview, including those past the first five."""
    if snapshot is None:
        items = page.get('items') or []
    elif snapshot['track'] == 'text':
        items = [page]
    else:
        included = {u for u, _ in snapshot['history'][-snapshot['count']:]}
        items = (i for i in page.get('links') or [] if isinstance(i, dict) and i.get('url') in included)
    return max((publication_key(i.get('published')) for i in items), default='')
