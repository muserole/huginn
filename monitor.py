"""按时监测网页，支持人工验证。python monitor.py --help"""
import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

from collector.catalog import Catalog
from collector.dashboard import render_dashboard
from collector.mailbox import bind_mail_environment
from collector.sample import showcase
from collector.sessions import Sessions
from collector.scheduler import DEFAULT_WORKERS, MAX_WORKERS, planned_at
from collector.watch import History, cycle


def arguments(argv=None):
    p = argparse.ArgumentParser(description='按时监测公开网页、RSS 和 IMAP 邮箱，支持网页人工验证。')
    modes = p.add_mutually_exclusive_group()
    modes.add_argument('--demo', action='store_true', help='离线演示监测与筛选，不连接任何网站')
    modes.add_argument('--once', action='store_true', help='只检查监测时段内已到期的信源，若需人工验证会等待')
    modes.add_argument('--check', action='store_true', help='仅核对配置文件，不发起请求')
    p.add_argument('--workers', type=int, choices=range(1, MAX_WORKERS + 1), default=DEFAULT_WORKERS,
                   help='同时检查的信源上限，默认 3，同站依次检查')
    p.add_argument('--config', type=Path, default=Path('sources.json'), help='信源配置，默认 sources.json')
    p.add_argument('--out', type=Path, default=Path('out'), help='输出根目录，默认 out')
    actions = p.add_mutually_exclusive_group()
    actions.add_argument('--resume', metavar='NAME', help='确认已获访问许可后恢复指定的暂停信源')
    actions.add_argument('--verify', metavar='NAME', help='为指定的获准站点启用专用浏览器并开始检查')
    args = p.parse_args(argv)
    if (args.resume or args.verify) and (args.demo or args.check):
        p.error('不能在离线演示或配置检查时启动信源')
    return args


def publish(folder, report):
    folder.mkdir(parents=True, exist_ok=True)
    failures = dict(schema='huginn.failures.v1', generated_at=report['generated_at'],
                    demo=report.get('demo', False), failures=report.get('failures', []))
    for name, data in [('failed_pages.json', json.dumps(failures, ensure_ascii=False, indent=2)),
                       ('report.json', json.dumps(report, ensure_ascii=False, indent=2)),
                       ('monitor.html', render_dashboard(report))]:
        temp = folder / (name + '.tmp')
        temp.write_text(data, encoding='utf-8')
        temp.replace(folder / name)


@contextmanager
def exclusive(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / 'runner.lock', timeout=0)) as lock:
        try:
            lock.execute('BEGIN EXCLUSIVE')
        except sqlite3.OperationalError:
            raise ValueError('输出目录已被占用，请先停止旧监测进程。') from None
        yield


def notify(event):
    escape = getattr(sys.stdout, 'encoding', None) != 'utf-8'
    try:
        print(json.dumps(event, ensure_ascii=escape), flush=True)
    except BrokenPipeError:
        # A disconnected consumer must not stop collection or fail the final flush.
        if sys.stdout is sys.__stdout__:
            with open(os.devnull, 'wb') as sink:
                os.dup2(sink.fileno(), sys.stdout.fileno())


async def run(args, folder, store, sources):
    def emit(event):
        notify(event)
        if event['kind'] == 'verification':
            # Show the prompt before continuing a potentially long queue.
            publish(folder, store.report(sources, time.time()))

    remaining = sources
    while True:
        checked, failed = await cycle(store, remaining, on_event=emit)
        now = time.time()
        if checked or not store.sessions.pending:
            report = store.report(sources, now)
            publish(folder, report)
        if checked:
            print(f'本轮处理 {checked} 个，读取成功 {checked - failed} 个，未完成 {failed} 个（含同站等待）。', file=sys.stderr)
        if store.sessions.pending:
            if args.once:
                remaining = [s for s in sources if s['name'] in store.sessions.pending
                             or (store.sessions.busy(s) and (planned_at(s, store.status(s), now=now) or 0) <= now)]
            await asyncio.sleep(2)
        elif args.once:
            return int(any(s['status'] not in ('ok', 'disabled') or s['phase'] == 'site_wait'
                           for s in report['sources']
                           if not (s['status'] == 'pending' and s['phase'] == 'scheduled')))
        else:
            due = [planned_at(s, store.status(s), now=now) for s in sources]
            delay = min((t - now for t in due if t is not None), default=300)
            await asyncio.sleep(max(1, min(300, delay)))


async def main(args):
    if args.demo:
        folder = args.out / 'demo'
        publish(folder, showcase())
        print(f'已生成虚构演示  {folder / "monitor.html"}', file=sys.stderr)
        return 0
    sources = Catalog(args.config).rows
    if args.check:
        print(f'配置有效，共 {len(sources)} 个信源。尚未联网核验。', file=sys.stderr)
        return 0
    if any(not s.get('enabled', True) and s['name'] in (args.resume, args.verify) for s in sources):
        raise ValueError('请先在管理平台启用该信源。')
    folder = args.out / 'monitor'
    with exclusive(folder), closing(History(folder / 'state.sqlite3', workers=getattr(args, 'workers', DEFAULT_WORKERS))) as store:
        store.configure_sessions(sources, args.verify)
        if args.resume:
            target = next((s for s in sources if s['name'] == args.resume), None)
            if target is None:
                raise ValueError('未找到要恢复的信源名称。')
            store.resume(target)
        print(f'共 {len(sources)} 个信源  {folder / "monitor.html"}', file=sys.stderr)
        bind_mail_environment(sources)
        async with Sessions() as sessions:
            store.sessions = sessions
            try:
                return await run(args, folder, store, sources)
            finally:
                if sessions.pending:
                    for src in sources:
                        if src['name'] in sessions.pending:
                            store.record(src, dict(status='blocked', message='验证未完成，专用窗口已停止。'), time.time())
                    publish(folder, store.report(sources, time.time()))


if __name__ == '__main__':
    try:
        raise SystemExit(asyncio.run(main(arguments())))
    except (ValueError, OSError, sqlite3.Error) as exc:
        sys.exit(f'无法运行监测。{exc}')
    except KeyboardInterrupt:
        sys.exit(130)
