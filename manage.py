"""Huginn local management server with its own scheduler and browser session pool."""
import argparse
import asyncio
import json
import signal
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from collector.localweb import serve
from collector.mailbox import bind_mail_environment, prompt_mail
from collector.manager import Manager, initialize_demo
from collector.operations import Operations, health_check
from collector.sessions import Sessions
from collector.scheduler import DEFAULT_WORKERS, MAX_WORKERS
from collector.watch import History
from monitor import exclusive, notify, publish


def output_folder(args):
    return args.out / ('console-demo' if args.demo else 'monitor')


async def main(args):
    folder = output_folder(args)
    config = folder / 'sources.json' if args.demo else args.config
    service = getattr(args, 'service', False)
    with (exclusive(folder), Operations(folder, args.demo, service) as operations,
          closing(History(folder / 'state.sqlite3', workers=getattr(args, 'workers', DEFAULT_WORKERS))) as history):
        if args.demo:
            initialize_demo(config, history)
        async with Sessions(unattended=service) as sessions:
            history.sessions = sessions
            manager = Manager(config, history, demo=args.demo, notify=None if service else notify,
                              publish=lambda report: publish(folder, report))
            if not args.demo:
                bind_mail_environment(manager.sources)
                if getattr(args, 'ask_mail', False):
                    prompt_mail(manager.sources)
            loop = asyncio.get_running_loop()
            with serve(args.port, loop, manager.dispatch) as server:
                if not service:
                    print(f'Huginn 监测管理平台  http://127.0.0.1:{server.server_port}/', file=sys.stderr, flush=True)
                    if args.demo:
                        print('离线演示。所有试抓均使用本机样本。', file=sys.stderr)
                    elif not manager.running:
                        print('定时监测已暂停。核对信源后，在管理页面点击“开始监测”。', file=sys.stderr)
                handle_term = service and sys.platform != 'win32'
                if handle_term:
                    loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
                try:
                    await operations.supervise(manager)
                finally:
                    if handle_term:
                        loop.remove_signal_handler(signal.SIGTERM)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='启动 Huginn 网页、RSS 和邮件管理平台及定时调度器')
    parser.add_argument('--workers', type=int, choices=range(1, MAX_WORKERS + 1), default=DEFAULT_WORKERS,
                        help='同时检查的信源上限，默认 3，同站依次检查')
    parser.add_argument('--config', type=Path, default=Path('sources.json'), help='正式信源文件')
    parser.add_argument('--out', type=Path, default=Path('out'), help='监测结果目录')
    parser.add_argument('--demo', action='store_true', help='用单独的演示数据测试管理功能，不联网')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--service', action='store_true', help='无人值守运行，仅输出脱敏运行事件')
    mode.add_argument('--health', action='store_true', help='只读检查本地管理进程心跳与采集覆盖，输出 JSON')
    mode.add_argument('--ask-mail', action='store_true', help='在终端为尚未设置环境变量的邮箱输入本次凭证')
    parser.add_argument('--port', type=int, default=8765, help='本机 HTTP 端口，默认 8765')
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error('端口号无效。')
    if args.health:
        code, result = health_check(output_folder(args), args.demo)
        print(json.dumps(result))
        sys.exit(code)
    try:
        asyncio.run(main(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except Exception as exc:
        if args.service:
            sys.exit(f'Huginn service failed ({type(exc).__name__})')
        if isinstance(exc, (ValueError, OSError, sqlite3.Error)):
            sys.exit(f'无法启动管理平台。{exc}')
        raise
