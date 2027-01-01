"""网页抓取器。使用 python grab.py --help 查看参数。"""
import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from collector.demo import demo
from collector.fetch import collect


def arguments(argv=None):
    p = argparse.ArgumentParser(description='抓取许可访问的公开网页，输出 UTF-8 文本和 JSON。')
    entry = p.add_mutually_exclusive_group(required=True)
    entry.add_argument('url', nargs='?', help='公开 HTTPS 网页地址')
    entry.add_argument('--urls', type=Path, metavar='FILE', help='批量读取 UTF-8 文件，一行一个网址')
    entry.add_argument('--demo', action='store_true', help='用内置虚构页面演示动态加载及点击')
    p.add_argument('--html', type=Path, metavar='FILE', help='离线解析已保存的 HTML，网址仅用于还原链接')
    p.add_argument('--mode', choices=['auto', 'static', 'browser'], default='auto', help='默认自动判断')
    p.add_argument('--selector', metavar='CSS', help='仅提取指定区域')
    p.add_argument('--item-selector', metavar='CSS', help='列表每条的容器，与 --summary-selector 一起使用')
    p.add_argument('--summary-selector', metavar='CSS', help='单个容器内的摘要位置')
    p.add_argument('--wait-for', metavar='CSS', help='等到目标元素可见')
    p.add_argument('--wait-seconds', type=int, default=0, help='页面就绪或指定元素可见后至少等待的秒数')
    p.add_argument('--scrolls', type=int, default=0, choices=range(4), help='滚到底部的次数')
    p.add_argument('--more', metavar='CSS', help='“加载更多”按钮，仅用于展开公开列表')
    p.add_argument('--clicks', type=int, choices=range(1, 4), help='最多点击次数，默认一次')
    p.add_argument('--allow-origin', metavar='ORIGIN', action='append', default=[],
                   help='浏览器另需加载的可信 HTTPS 来源，可重复指定')
    p.add_argument('--timeout', metavar='SEC', type=int, default=25, help='单页总时限，3 至 60 秒')
    p.add_argument('--out', metavar='DIR', type=Path, default=Path('out'), help='结果目录，默认 out')
    args = p.parse_args(argv)
    browser = args.wait_for or args.wait_seconds or args.more or args.clicks or args.scrolls or args.allow_origin
    if not 3 <= args.timeout <= 60:
        p.error('--timeout 取值应为 3 至 60')
    if not 0 <= args.wait_seconds <= 30 or args.wait_seconds >= args.timeout:
        p.error('--wait-seconds 取值应为 0 至 30，且小于 --timeout')
    if bool(args.item_selector) != bool(args.summary_selector):
        p.error('--item-selector 和 --summary-selector 需一起使用')
    if args.clicks and not args.more:
        p.error('--clicks 需与 --more 一起使用')
    if args.mode == 'static' and browser:
        p.error('静态模式不支持浏览器参数')
    if args.html and (not args.url or browser or args.mode == 'browser'):
        p.error('离线模式需要原网址，不能使用浏览器或批量参数')
    if args.demo and (browser or args.selector or args.item_selector or args.mode != 'auto'):
        p.error('演示使用内置页面参数')
    return args


def readable(result):
    lines = [result['title'] or '（页面未提供标题）', result['url']]
    if result['published']:
        lines.append('页面日期  ' + result['published'])
    if result['description']:
        lines.extend(['', result['description']])
    lines.extend(['', result['text']])
    if result['links']:
        lines.extend(['', '页面链接'])
        for i, link in enumerate(result['links'], 1):
            lines.extend([f"{i}. {link['title']}", '   ' + link['url']])
            if link.get('summary'):
                lines.append('   ' + link['summary'])
    if result.get('warning'):
        lines.extend(['', result['warning']])
    if result.get('skipped_origins'):
        lines.extend(['', '部分外部资源未加载，结果可能不完整。请核对 JSON 中的 skipped_origins。'])
    return '\n'.join(lines).strip() + '\n'


async def save(sources, out, local=False):
    run = out / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    run.mkdir(parents=True, exist_ok=False)
    failed = 0
    index = 0
    async for result in collect(sources, local=local):
        index += 1
        stem = run / f'{index:03d}'
        if local:
            result['demo'] = True
        stem.with_suffix('.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n',
                                             encoding='utf-8')
        if result['status'] == 'ok':
            stem.with_suffix('.txt').write_text(readable(result), encoding='utf-8')
            print(f"[{index}] 成功  {result['method']}  {len(result['text'])} 字符  "
                  f"{len(result['links'])} 条链接  {stem}.txt")
        else:
            failed += 1
            print(f"[{index}] {result['status']}  {result['message']}  {stem}.json", file=sys.stderr)
            if 'retry_after_seconds' in result:
                print(f"    建议至少等待 {result['retry_after_seconds']} 秒", file=sys.stderr)
        if result.get('warning'):
            print('    ' + result['warning'], file=sys.stderr)
        if result.get('skipped_origins'):
            print('    部分外部资源未加载，请核对 skipped_origins。', file=sys.stderr)
    return int(bool(failed))


async def main(args):
    if args.demo:
        with demo() as src:
            src['timeout'] = args.timeout
            return await save([src], args.out, local=True)
    if args.urls:
        lines = args.urls.read_text(encoding='utf-8-sig').splitlines()
        urls = list(dict.fromkeys(s.strip() for s in lines if s.strip() and not s.lstrip().startswith('#')))
        if not urls:
            raise ValueError('网址清单为空。')
    else:
        urls = [args.url]
    sources = [dict(url=url, mode=args.mode, selector=args.selector, html=args.html,
                    item_selector=args.item_selector, summary_selector=args.summary_selector,
                    wait_for=args.wait_for, wait_seconds=args.wait_seconds, scrolls=args.scrolls, more=args.more,
                    max_clicks=(args.clicks or 1) if args.more else 0,
                    resource_origins=args.allow_origin, timeout=args.timeout) for url in urls]
    return await save(sources, args.out)


if __name__ == '__main__':
    try:
        raise SystemExit(asyncio.run(main(arguments())))
    except (OSError, ValueError, UnicodeError):
        sys.exit('请检查网址清单是否非空、采用 UTF-8 编码，以及输出目录能否写入。')
    except KeyboardInterrupt:
        sys.exit(130)
