"""Offline monitor with hash-pinned local filtering. All captured page text is untrusted."""
from base64 import b64encode
from collections import Counter
from hashlib import sha256
from pathlib import Path
from datetime import datetime, timedelta, timezone
from html import escape
import re
from urllib.parse import urlsplit

from .common import Failure, check_url

_BEIJING = timezone(timedelta(hours=8))
_CONTENT = {
    'added': ('green', '新增条目'),
    'retitled': ('blue', '标题更新'),
    'changed': ('violet', '正文变更'),
}
_EVENTS = {
    **_CONTENT, 'unavailable': ('amber', '异常'), 'recovered': ('green', '恢复'),
    'verification': ('blue', '待验证'),
}
_STATES = {
    'disabled': '已停用', 'pending': '未监测', 'ok': '正常', 'limited': '限流', 'blocked': '已暂停',
    'verification': '待验证', 'site_wait': '同站等待', 'partial': '部分读取',
    'robots': '站点限制', 'layout': '页面异常', 'network': '网络异常',
    'timeout': '超时', 'missing': '页面失效', 'browser': '浏览器异常',
}
# Remove controls which could hide part of a link or reverse the reading order.
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]')


def _text(value):
    return escape(_CONTROL.sub('', str(value or '')))


def _time(value, full=False):
    if not value:
        return '—'
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            return '—'
        local = stamp.astimezone(_BEIJING)
    except (TypeError, ValueError, OverflowError):
        return '—'
    label = local.strftime('%Y 年 %m 月 %d 日  %H:%M:%S' if full else '%Y-%m-%d %H:%M:%S')
    compact = local.strftime('%m-%d %H:%M')
    return (f'<time datetime="{local.isoformat(timespec="seconds")}" title="{label} 北京时间" '
            f'data-short="{compact}">{label}</time>')


def _link(label, url, demo):
    text = _text(label)
    if demo or not isinstance(url, str) or _CONTROL.search(url):
        return text
    try:
        check_url(url)
    except Failure:
        return text
    host = _text(urlsplit(url).hostname)
    return (f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer nofollow" '
            f'title="打开 {host}">{text}<span class="external" aria-hidden="true">↗</span></a>')


def _attributes(item, kind):
    return (f'data-kind="{_text(kind)}" data-topic="{_text(item.get("category") or "未分类")}" '
            f'data-org="{_text(item.get("institution") or "未分类")}"')


def _event(item, demo):
    kind = item['kind']
    tone, label = _EVENTS[kind]
    # A pending verification must happen in the monitor's dedicated browser.
    title = _link(item['title'], item.get('url'), demo or kind == 'verification')
    before, after = item.get('before'), item.get('after')
    comparison = ''
    if before or after:
        parts = ''.join(f'<div><b>{name}</b><p>{_text(value)}</p></div>'
                        for name, value in (('变更前', before), ('变更后', after)) if value)
        comparison = f'<details><summary>查看变更</summary>{parts}</details>'
    topic = _text(item.get('category') or '未分类')
    return f'''<li class="event row" {_attributes(item, kind)}>
        <span class="tag {tone}">{label}</span>
        <h3>{title}</h3><div class="origin">{_text(item['source'])}</div>
        {_time(item['at'])}
        <div class="byline"><span class="topic">{topic}</span>{comparison}</div>
    </li>'''


def _status(item):
    status = item['status']
    if status == 'ok' and item.get('session'):
        return 'green', '读取正常'
    tone = {'ok': 'green', 'pending': 'gray', 'verification': 'blue'}.get(status, 'amber')
    return tone, _STATES.get(status, '异常')


def _source(item, demo):
    status = item['status']
    tone, label = _status(item)
    name = _link(item['name'], item.get('url'), demo or status in ('verification', 'blocked'))
    track = item['track'] == 'links'
    unit = '条' if item.get('kind') in ('rss', 'mail') else '条链接' if track else '字'
    count = f'{item["count"]:,} {unit}' if item.get('last_success') else '—'
    message = _text(item.get('message'))
    if status == 'ok':
        message = message.removeprefix('已建立初始记录。')
    warning = tone == 'amber' or (status == 'ok' and re.search(r'未加载|请核对|警告|不完整', message))
    note = f'<p class="reason">{message}</p>' if message and warning else ''
    if status == 'verification':
        note = '<p class="prompt">请在监测程序打开的专用浏览器中完成验证。</p>'
        next_check = '等待验证'
    elif status == 'blocked':
        next_check = '已暂停'
    else:
        next_check = _time(item['next_check']) if item.get('next_check') else '未安排'
    sample = ''.join('<p>' + _link(row['title'], row['url'], demo) + '</p>'
                     for row in item.get('sample', []))
    if sample:
        sample = f'<aside><b>最近收录的{"链接（最多 5 条）" if track else "正文摘录"}</b>{sample}</aside>'
    failures = item.get('failures', 0)
    failed = f' · 连续失败 {failures:,} 次' if failures else ''
    mode = {'rss': 'RSS 订阅', 'mail': '邮件收取'}.get(item.get('kind'), '链接监测' if track else '正文监测')
    return f'''<li class="source row" {_attributes(item, status)}>
      <span class="tag {tone}">{label}</span><h3>{name}</h3>
      <span class="topic">{_text(item.get('category') or '未分类')}</span>
      <span class="previous">{_time(item.get('last_success'))}</span>
      <span class="next">{next_check}</span>
      <div class="extra">{note}<details><summary>{mode} · {count}</summary>
        <div>上次检查 {_time(item.get("last_checked"))}{failed}</div>{sample}
      </details></div>
    </li>'''


def _verification(item):
    # Do not construct commands or links from source names, messages or page URLs.
    status = item['status']
    tone, label = _status(item)
    message = _text(item.get('message'))
    if status == 'verification':
        message = '请切换到监测电脑上的专用浏览器窗口，按网站提示点击验证。'
    elif status == 'ok':
        message = ''
    note = f'<p>{message}</p>' if message else ''
    return f'''<li class="verification row" {_attributes(item, status)}>
      <span class="tag {tone}">{label}</span><h3>{_text(item["name"])}</h3>
      <span class="topic">{_text(item.get('category') or '未分类')}</span>
      <span class="previous">{_time(item.get('last_success'))}</span>
      {note}
    </li>'''


def _icon(name):
    paths = {
        'updates': 'M4 4h16v16H4z M8 9h8M8 13h8M8 17h4',
        'sources': 'M4 5h16v5H4z M4 14h16v5H4z M7.5 7.5h.5 M7.5 16.5h.5',
        'verification': 'M12 3 4 6v6c0 4 3.5 7 8 9 4.5-2 8-5 8-9V6z M8.5 12l2.5 2.5 5-5',
        'history': 'M3 4v6h6 M4 9a9 9 0 1 1 1 9 M12 7v5l3 2',
        'search': 'M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 0 1 13 0 M15 15l6 6',
        'reset': 'M3 4v6h6 M4 9a9 9 0 1 1 1 9',
        'reload': 'M20 4v6h-6 M4 20v-6h6 M19 9a8 8 0 0 0-14-2 M5 15a8 8 0 0 0 14 2',
        'next': 'M9 6l6 6-6 6', 'prev': 'M15 6l-6 6 6 6',
    }
    return (f'<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" '
            f'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="{paths[name]}"/></svg>')


def _pills(items, options):
    known = {code for code, _ in options}
    groups = Counter(kind if kind in known else 'other' for kind in items)
    groups[''] = len(items)
    return '<div class="pills interactive">' + ''.join(
        f'<button data-filter="{code}" aria-pressed="{"false" if code else "true"}">{label}'
        f'<strong>{groups[code]}</strong></button>' for code, label in options) + '</div>'


def _columns(labels):
    return '<div class="cols">' + ''.join(f'<span>{s}</span>' for s in labels) + '</div>'


def render_dashboard(report: dict) -> str:
    """Render a file that works offline. User-controlled text never enters the script."""
    demo = report.get('demo', False)
    badge = '<span class="demo">演示 · 数据虚构</span>' if demo else ''
    sources = []
    for src in report['sources']:
        if src.get('phase') == 'site_wait':
            src = dict(src, status='site_wait')
        elif src.get('partial') and src['status'] == 'ok':
            src = dict(src, status='partial')
        sources.append(src)
    events = sorted(report['events'][:1000], key=lambda e: e['at'], reverse=True)
    updates = [e for e in events if e['kind'] in _CONTENT]
    incidents = [e for e in events if e['kind'] in ('unavailable', 'verification', 'recovered')]
    priority = {'verification': 0, 'blocked': 1, 'pending': 3, 'ok': 4}
    ordered = sorted(sources, key=lambda s: priority.get(s['status'], 2))
    sessions = [s for s in ordered if s.get('kind', 'web') == 'web'
                and (s.get('session') or s['status'] in ('verification', 'blocked'))]
    counts = Counter(s['status'] for s in sources)
    all_items = [*sources, *events]
    categories = sorted({item.get('category') or '未分类' for item in all_items})
    order = ['宏观经济', '金融', '可持续金融', '人工智能']
    categories.sort(key=lambda k: order.index(k) if k in order else len(order))
    orgs = sorted({item.get('institution') or '未分类' for item in all_items})
    org_options = ''.join(f'<option>{_text(org)}</option>' for org in orgs)
    topics = ''.join(
        f'<button data-category="{_text(cat)}" aria-pressed="false"><i class="dot c{i % 6}"></i>'
        f'<span>{_text(cat)}</span><small></small></button>' for i, cat in enumerate(categories))
    nav = ''.join(f'<a href="#{key}" data-view="{key}">{_icon(key)}<span>{label}</span>'
                  f'<small>{len(rows)}</small></a>' for key, label, rows in (
                      ('updates', '内容动态', updates), ('sources', '监测信源', sources),
                      ('history', '运行记录', incidents), ('verification', '人工验证', sessions)))
    good = counts['ok']
    size = len(sources)
    activity = ''.join(_event(e, demo) for e in updates)
    history = ''.join(_event(e, demo) for e in incidents)
    rows = ''.join(_source(s, demo) for s in ordered)
    checks = ''.join(_verification(s) for s in sessions)
    types = [('', '全部'), ('added', '新增条目'), ('retitled', '标题更新'), ('changed', '正文变更')]
    status_options = [('', '全部'), ('verification', '待验证'), ('blocked', '已暂停'),
                      ('ok', '正常'), ('other', '其他异常'), ('pending', '未监测')]
    for status in ('site_wait', 'partial'):
        if counts[status]:
            status_options.append((status, _STATES[status]))
    if counts['disabled']:
        status_options.append(('disabled', '已停用'))
    session_options = [('', '全部'), ('verification', '待验证'), ('blocked', '已暂停'),
                       ('ok', '读取正常'), ('other', '其他状态')]
    event_header = _columns(('类型', '标题与领域', '机构与栏目', '发现时间'))
    recent = report.get('total_events', len(events))
    cap = f' · 共 {recent:,} 条记录，本页载入最近 1,000 条' if recent > len(events) else ''
    script = Path(__file__).with_name('dashboard.js').read_text(encoding='utf-8')
    style = Path(__file__).with_name('dashboard.css').read_text(encoding='utf-8')
    digest = b64encode(sha256(script.encode()).digest()).decode('ascii')
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'">
<meta http-equiv="x-dns-prefetch-control" content="off"><meta name="referrer" content="no-referrer">
<title>网页监测{" · 虚构演示" if demo else ""}</title>
<style>{style}</style>
<noscript><style>.interactive{{display:none!important}} section h2{{display:block}} section{{margin-bottom:24px}}</style></noscript>
</head>
<body>
<div class="shell">
 <div class="rail">
   <div class="brand">
     <svg viewBox="0 0 38 38" fill="none" stroke="currentColor" stroke-linecap="round" aria-hidden="true">
       <circle cx="19" cy="19" r="16" opacity=".45"/><circle cx="19" cy="19" r="10" opacity=".8"/>
       <path d="M19 19L32 6" stroke-width="2.5"/><circle cx="19" cy="19" r="3" fill="currentColor"/>
       <circle cx="10.6" cy="13.6" r="2.4" fill="currentColor"/><circle cx="25.5" cy="28" r="1.6" fill="currentColor"/>
     </svg> 网页监测
   </div>
   <nav aria-label="工作区">{nav}</nav>
   <div class="topics interactive"><h2>研究领域</h2>
     <button data-category="" aria-pressed="true"><i class="dot all"></i><span>全部领域</span><small></small></button>
     {topics}
   </div>
   <div class="health"><div>自动读取正常 <b>{good} / {size}</b></div>
     <progress max="{size or 1}" value="{good}"></progress>
     <p>待验证 {counts['verification']} · 已暂停 {counts['blocked']}</p>
   </div>
 </div>
 <main>
   <header>
     <div class="heading"><h1>内容动态</h1>{badge}</div>
     <div class="clock">快照 · 北京时间 {_time(report.get('generated_at'), True)}
      <button class="interactive" id="refresh" aria-label="重新读取本地快照" title="重新读取本地快照">{_icon('reload')}</button></div>
   </header>
   <div class="tools interactive">
     <label class="search">{_icon('search')}<input id="query" aria-label="关键词" type="search" placeholder="搜索标题、机构或变更内容" autocomplete="off"></label>
     <select id="org" aria-label="机构"><option value="">全部机构</option>{org_options}</select>
     <select id="period" aria-label="时间范围"><option value="">全部时间</option><option value="1">近 24 小时</option><option value="7">近 7 天</option><option value="30">近 30 天</option></select>
     <button id="clear">{_icon('reset')}重置</button>
   </div>
   <div class="sheet">
   <section id="updates" data-blank="暂无新增或变更记录">
    <h2>内容动态</h2>
    {_pills([e['kind'] for e in updates], types)}
    {event_header}
    <ol>{activity or '<li class="blank">暂无新增或变更记录</li>'}</ol>
   </section>
   <section id="sources" data-blank="尚未配置监测信源">
    <h2>监测信源</h2>
    {_pills([s['status'] for s in sources], status_options)}
    {_columns(('状态','信源与栏目','领域','上次自动成功','下次检查'))}
    <ul>{rows or '<li class="blank">尚未配置监测信源</li>'}</ul>
   </section>
   <section id="history" data-blank="暂无验证、异常或恢复记录">
    <h2>运行记录</h2>
    {_pills([e['kind'] for e in incidents], [('', '全部'), ('verification','待验证'), ('unavailable','异常'), ('recovered','恢复')])}
    {_columns(('状态','记录与领域','机构与栏目','记录时间'))}
    <ol>{history or '<li class="blank">暂无验证、异常或恢复记录</li>'}</ol>
   </section>
   <section id="verification" data-blank="暂无需要验证或已启用专用浏览器的信源">
    <h2>人工验证</h2>
    {_pills([s['status'] for s in sessions], session_options)}
    <details class="guide" open><summary>在监测程序打开的专用浏览器中验证</summary>
      <p>请在监测电脑上按网站提示手动点击验证，不要在其他浏览器中验证。程序识别到指定的公开区域后会自动继续读取。关闭窗口或验证超时（10 分钟）会暂停该信源。</p>
      <p>专用浏览器在本机保留会话。程序不会自动点击验证，也不会复制 Cookie。</p>
      <p>需要启动验证时，先停止旧进程，再运行 <code>python monitor.py --verify "信源名称"</code>。程序会记住选择。也可预先配置 <code>"session": true</code>。建议用 <code>selector</code> 指定公开区域。</p>
      {"<p>演示数据均为虚构，不会打开浏览器窗口。</p>" if demo else ""}
    </details>
    {_columns(('状态', '信源与栏目', '领域', '上次自动成功'))}
    <ul>{checks or '<li class="blank">暂无需要验证或已启用专用浏览器的信源</li>'}</ul>
   </section>
   <div class="blank" id="empty" hidden>没有匹配结果，请调整筛选条件。</div>
   <div class="pager interactive">
     <div><span id="summary" role="status" aria-live="polite"></span>
     <select aria-label="每页条数" id="size"><option value="10">10 条 / 页</option><option value="20">20 条 / 页</option><option value="50">50 条 / 页</option></select></div>
     <div><button id="prev" aria-label="上一页">{_icon('prev')}</button><span id="pages"></span><button id="next" aria-label="下一页">{_icon('next')}</button></div>
   </div>
   </div>
   <footer>本地快照 · 时间范围按快照时间计算{cap}</footer>
 </main>
</div>
<script>{script}</script>
</body></html>'''
