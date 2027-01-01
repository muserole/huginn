"""在部署环境批量试读公开入口，不连接邮箱、专用浏览器或监测数据库。"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import re
import sys
import time

import httpx

from collector.access import Access, USER_AGENT, origin
from collector.catalog import Catalog
from collector.changes import NAV, compare, latest_publication
from collector.common import Failure
from collector.feeds import _public_link, _sensitive, fetch_feed
from collector.fetch import fetch_page
from collector.json_listings import provider


LABEL = {
    'ok': '读到样本', 'review': '待核对', 'navigation': '疑似导航', 'empty': '未读到条目',
    'dynamic': '动态加载待核', 'layout': '范围或格式不符', 'browser': '浏览器异常',
    'robots': '访问规则限制', 'proxy': '代理连接失败', 'blocked': '访问受限',
    'limited': '限流', 'missing': '页面不存在', 'timeout': '超时', 'network': '网络异常',
    'error': '检查异常', 'held': '同站暂停', 'skipped': '未检查',
}
METHOD = {'rss': '订阅', 'browser': '动态网页', 'static': '静态网页', 'json': 'JSON 接口', 'none': '—'}
STAGE = {'not_requested': '未请求', 'robots': '访问规则 robots.txt', 'target': '目标入口', 'browser': '浏览器执行'}
CODES = re.compile(r'(?<![a-z0-9])[sm][0-9]{2,4}(?![a-z0-9])', re.I)


def select(rows, only, include_disabled):
    selected = [s for s in rows if include_disabled or s.get('enabled', True)]
    if only is not None:
        requested = {code.strip().upper() for code in only.replace('，', ',').split(',')}
        if not all(CODES.fullmatch(code) for code in requested):
            raise ValueError('请用逗号分隔编号，例如 S03,M14。')
        ids = [set(CODES.findall(s['name'].upper())) for s in selected]
        missing = requested.difference(*ids)
        if missing:
            raise ValueError('未找到以下编号或信源已停用，含停用项请添加 --all。' + '、'.join(sorted(missing)))
        selected = [s for s, codes in zip(selected, ids) if codes & requested]
    if not selected:
        raise ValueError('没有符合条件的信源。')
    return selected


class CheckClient(httpx.AsyncClient):
    async def send(self, request, **kwargs):
        # The shared fetchers collapse HTTPX transport errors into "network".
        self.http_status = None
        try:
            response = await super().send(request, **kwargs)
            self.http_status = response.status_code
            if response.status_code != 407:
                return response
            await response.aclose()
        except httpx.ProxyError:
            pass
        raise Failure('proxy', '代理未建立连接，请核对出口授权。未确认源站是否可用。', pause=True)


class CheckAccess(Access):
    async def before(self, url):
        # Track the policy check itself, including cached rules and redirects.
        # Browser subresources must not overwrite the top-level HTTP result.
        if self.document is not None:
            return await super().before(url)
        self.stage = 'robots'
        self.client.http_status = None
        await super().before(url)
        self.stage = 'target'
        self.client.http_status = None


def clean(text):
    return '' if _sensitive(text) else ' '.join(text.split())[:180]


def assess(src, page, row):
    status = page['status']
    if status != 'ok':
        message = clean(page.get('message', '')) or '请在管理平台试抓并核对配置。'
        if status == 'layout':
            if '加载占位' in message or '动态加载' in message or page.get('method') == 'browser':
                status = 'dynamic'
            elif '未找到有效订阅条目' in message or '没有提取到内容' in message or '未返回带公开原链' in message:
                status = 'empty'
        return status, message

    if src.get('kind') == 'rss':
        entries = [(i['url'], i['title']) for i in page['items']]
        latest = latest_publication(page)
    else:
        try:
            snapshot, _ = compare(src, None, page)
        except Failure as exc:
            return ('empty' if '没有' in exc.detail else exc.kind), exc.detail
        latest = latest_publication(page, snapshot)
        if snapshot['track'] == 'text':
            row['characters'] = snapshot['count']
            entries = [(page.get('url') or src['url'], page.get('title', ''))]
            if NAV.fullmatch(snapshot['text']):
                return 'navigation', '仅提取到导航或占位文字，请核对正文区域。'
        else:
            entries = snapshot['history']
    if latest:
        row['latest_date'] = latest[:10]
    row['count'] = len(entries)
    nav = 0
    for url, title in entries:
        link, label = _public_link('', url), clean(title)
        if not link or not label:
            continue
        row['usable'] += 1
        nav += int(bool(NAV.fullmatch(label)))
        if len(row['sample']) < 3:
            row['sample'].append(dict(title=label, url=link))
    if not entries:
        return 'empty', '未得到有效条目。'
    if not row['usable']:
        return 'review', '未找到同时有可展示标题与公开链接的样本。'
    if nav * 2 >= row['usable']:
        return 'navigation', '至少一半可展示标题疑似菜单或分页，请核对提取范围。'
    if row['usable'] < src.get('min_links', 1):
        return 'review', '可展示条目低于配置下限。'
    if page.get('warning'):
        return 'review', '部分加载操作未完成，建议在管理平台试抓。'
    if page.get('skipped_origins'):
        return 'review', '部分跨站资源未加载，请与官网最新条目核对。'
    return 'ok', '请对照官网核实是否为目标内容及最新一期。'


async def check(rows):
    results = []
    last = None
    async with CheckClient(headers={'User-Agent': USER_AGENT, 'Accept-Encoding': 'gzip, identity'},
                           timeout=15) as client:
        access = CheckAccess(client)
        access.stop_on_limit = True
        for i, src in enumerate(rows, 1):
            row = dict(name='', url='', enabled=src.get('enabled', True),
                       stage='not_requested', method='none', count=0, usable=0, sample=[])
            results.append(row)
            if src.get('kind') == 'mail' or src.get('session'):
                row.update(name='邮箱' if src.get('kind') == 'mail' else '专用浏览器',
                           status='skipped', message='仅在本机管理平台单独测试。')
            elif not _public_link('', src['url']):
                row.update(name=clean(src['name']) or '未显示名称', status='skipped',
                           message='未确认是公开入口，请核对网址是否含有凭证。')
            else:
                row.update(name=clean(src['name']) or '未显示名称', url=_public_link('', src['url']))
                hold = access.paused.get(origin(src['url']))
                if hold:
                    row.update(status='held', cause=hold.kind, message='未请求，沿用同站限制。' + LABEL.get(hold.kind, '待核对'))
                else:
                    if last is not None:
                        await asyncio.sleep(max(0, last + 1 - time.monotonic()))
                    start = time.monotonic()
                    row['attempted_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
                    access.stage = 'not_requested'
                    client.http_status = None
                    try:
                        fetch = fetch_feed if src.get('kind') == 'rss' else fetch_page
                        page = await fetch(src, access)
                        row['method'] = 'json' if provider(src['url']) else page.get('method', 'none')
                        row['status'], row['message'] = assess(src, page, row)
                    except Exception:
                        # Never expose raw exception strings that could contain request headers.
                        row.update(status='error', message='无法完成本次检查，请单独测试此配置。')
                    if row['method'] == 'browser':
                        row['stage'] = 'browser'
                    else:
                        row['stage'] = access.stage
                        if client.http_status is not None:
                            row['http_status'] = client.http_status
                        if client.http_status == 403 and 'Cloudflare' not in row['message']:
                            row['message'] = '收到访问拒绝响应，无法仅凭状态码确认由网站还是中间服务返回。'
                    last = time.monotonic()
                    row['seconds'] = round(last - start, 3)
            print(f"[{i}/{len(rows)}] {row['name']}  {LABEL[row['status']]} · {STAGE[row['stage']]}", file=sys.stderr)
    return dict(schema='huginn.source-check.v1', generated_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                counts=dict(Counter(r['status'] for r in results)),
                stage_counts=dict(Counter(r['stage'] for r in results)), sources=results)


def render(data):
    def link(title, url):
        if not url:
            return escape(title)
        return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{escape(title)}</a>'

    body = []
    groups = [('待处理', []), ('需核对', []), ('读到样本', []), ('未检查', [])]
    for row in data['sources']:
        status = row['status']
        group = {'ok': 2, 'review': 1, 'navigation': 1, 'skipped': 3, 'held': 3}.get(status, 0)
        count = f"{row['usable']} / {row['count']}"
        if 'characters' in row:
            count += f" · {row['characters']} 字"
        if 'latest_date' in row:
            count += '<small>最新条目日期 ' + escape(row['latest_date']) + '</small>'
        source = link(row['name'], row['url']) + (' · 已停用' if not row['enabled'] else '')
        sample = '<br>'.join(link(s['title'], s['url']) for s in row['sample']) or '—'
        method = escape(METHOD.get(row['method'], row['method']))
        stage = STAGE.get(row.get('stage'), '')
        if 'http_status' in row:
            stage += ' · HTTP ' + escape(str(row['http_status']))
        groups[group][1].append(
            f'<tr><td>{source}<small>{method}</small></td>'
            f'<td><b>{LABEL[status]}</b><small>{stage}</small><small>{escape(row["message"])}</small></td>'
            f'<td>{count}</td><td>{sample}</td></tr>')
    menu = []
    for index, (name, entries) in enumerate(groups):
        if entries:
            menu.append(f'<a href="#group{index}">{name} {len(entries)}</a>')
            body.append(f'<h2 id="group{index}">{name} · {len(entries)}</h2><div><table><thead><tr><th>信源与方式</th>'
                        '<th>结果与建议</th><th>可展示 / 提取</th><th>样本原链 · 最多三条</th></tr></thead>'
                        '<tbody>' + ''.join(entries) + '</tbody></table></div>')
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>Huginn · 信源试读</title><style>
body{{max-width:1240px;margin:32px auto;padding:0 4%;font:15px/1.55 system-ui;color:#19364b;background:#f5f8fb}}
h1{{font-size:26px}} h2{{font-size:18px;margin:28px 0 10px}}
div{{overflow:auto}} table{{border-collapse:collapse;width:100%;min-width:750px;background:white}}
th,td{{text-align:left;padding:12px;vertical-align:top;border-bottom:1px solid #dae3eb;overflow-wrap:anywhere}}
th{{background:#19364b;color:white}}td:nth-child(-n+2){{width:25%}}td:nth-child(3){{width:15%}}
small{{display:block;color:#52697a;font-size:13px;margin-top:4px}}a{{color:#00675f;text-underline-offset:3px}}
</style><h1>Huginn · 信源试读</h1>
<p>共 {len(data['sources'])} 个配置 · {escape(data['generated_at'])}</p>
<nav>{'　'.join(menu)}</nav>
<p>单次检查仅验证入口和样本。请对照官网核对内容和时效。正文模式按一个页面计数，另列字数。未读取邮箱、专用会话和下级文章。</p>
{''.join(body)}</html>"""


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, default=Path('sources.json'), help='信源配置文件')
    p.add_argument('--out', type=Path, default=Path('out/check'), help='报告目录，默认 out/check')
    p.add_argument('--all', action='store_true', help='包含已停用的公开入口')
    p.add_argument('--only', help='按名称中的编号筛选，例如 S03,M14')
    args = p.parse_args(argv)
    try:
        rows = select(Catalog(args.config).rows, args.only, args.all)
        args.out.mkdir(parents=True, exist_ok=True)
        targets = [args.out / 'check.json', args.out / 'check.html']
        if any(path.is_symlink() or (path.exists() and path.samefile(args.config)) for path in targets):
            raise ValueError('请另外指定报告目录，避免覆盖信源配置或链接文件。')
        result = asyncio.run(check(rows))
        targets[0].write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        targets[1].write_text(render(result), encoding='utf-8')
        print(f'已生成 {targets[1]} 和 {targets[0]}。', file=sys.stderr)
        return int(set(result['counts']) != {'ok'})
    except (ValueError, OSError) as exc:
        p.error(str(exc))


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        sys.exit(130)
