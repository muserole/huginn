"""Huginn's read-only stdio / Streamable HTTP MCP services and JSON exporter."""
import argparse
import asyncio
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
from typing import Literal

from collector.reader import NOTICE, PUBLIC, Reader, client_config


def contracts():
    try:
        from collector import document_schema
    except ImportError:
        raise ValueError('请先在此 Python 环境安装 python -m pip install -r requirements-mcp.txt') from None
    return document_schema


def mcp_app(reader=None, **settings):
    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ToolAnnotations
    except ImportError:
        raise ValueError('请先在此 Python 环境安装 python -m pip install -r requirements-mcp.txt') from None

    schema = contracts()
    app = FastMCP('Huginn', log_level='WARNING', **settings,
                  instructions='先用 get_status 核对采集状态和 sync_id，再带同一标识读取资料。'
                               '标识改变时作废旧分页、进度及引用，从 0 重新同步。'
                               '仅按授权范围解释结果。引用时附原始网址和 reference，'
                               '区分原始发布时间与系统收录时间。demo 为真时只可作演示。' + NOTICE)
    hints = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    def current(tool):
        if reader is not None:
            return reader
        # Stateless HTTP calls always use the scope selected for this request.
        state = app.get_context().request_context.request.state
        print(json.dumps(dict(at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                              client=state.mcp_client, tool=tool)), file=sys.stderr, flush=True)
        return state.mcp_reader

    @app.tool(annotations=hints)
    async def get_status(sync_id: str | None = None) -> schema.Status:
        """检查授权范围内启用信源的最近采集情况和同步标识。可传入原 sync_id 检查是否已失效。
        observed_at 为心跳时间。coverage 为空表示无法核实覆盖。state 为 ok 也不证明网站没有发布。
        保存 sync_id 并传给所有资料工具。标识为空的旧库需先升级采集端才能校验进度。"""
        scoped = current('get_status')
        value = await asyncio.to_thread(scoped.get_status, sync_id)
        return schema.Status.model_validate(value)

    @app.tool(annotations=hints)
    async def search_documents(query: str = '', category: str = '', institution: str = '', source: str = '',
                               channel: str = '', since: str = '', until: str = '', limit: int = 10,
                               before_revision: int | None = None, source_id: str = '',
                               sort: Literal['published', 'collected', 'updated'] = 'published',
                               sync_id: str | None = None) -> schema.SearchPage:
        """按关键词检索标题、机构、信源和正文，返回元数据和短摘录。研究领域、机构、信源及渠道精确匹配。
        source_id 可填已知的完整信源编号，与信源名称 source 和授权范围取交集。
        since 含起点，until 不含终点，按资料库更新时间筛选，使用带时区的 ISO 8601 时间。
        sort 默认 published 按发布日期倒序，日期未知的排在后面。collected 按首次收录倒序，updated 按修订号倒序。
        每页 1 至 30 条。保留 sync_id、排序与筛选条件，将 next_before_revision 传给 before_revision 继续翻页。"""
        # Resolve the grant on this request, then open the SQLite snapshot in a worker.
        scoped = current('search_documents')
        value = await asyncio.to_thread(scoped.search_documents, query, category, institution, source,
                                        channel, since, until, limit, before_revision, source_id=source_id, sort=sort,
                                        sync_id=sync_id)
        return schema.SearchPage.model_validate(value)

    @app.tool(annotations=hints)
    async def get_document(document_id: int, offset: int = 0, max_chars: int = 6000,
                           revision: int | None = None, sync_id: str | None = None) -> schema.DocumentChunk:
        """读取指定资料和同网址的其他获准来源。传入检索时的 sync_id、结果的 id 和 revision。
        offset 是从 0 起的字符位置，每段 1 至 12000 字。续读时带原 revision 和 next_offset，
        直到 next_offset 为空。content_kind 为 title 或 summary 时不可当作全文。"""
        scoped = current('get_document')
        value = await asyncio.to_thread(scoped.get_document, document_id, offset, max_chars, revision,
                                        sync_id=sync_id)
        return schema.DocumentChunk.model_validate(value)

    @app.tool(annotations=hints)
    async def list_updates(after_revision: int = 0, through_revision: int | None = None,
                           limit: int = 20, sync_id: str | None = None) -> schema.UpdatePage:
        """按修订号升序取新增及修改的资料，每篇保留最新状态。每页 1 至 50 条。
        传入上次保存的 sync_id 和进度，首次从 0 开始。翻页固定第一批的 through_revision，
        用 next_after_revision 传入 after_revision。处理完毕后由调用方保存进度，下一轮省略上界。"""
        scoped = current('list_updates')
        value = await asyncio.to_thread(scoped.list_updates, after_revision, through_revision, limit,
                                        sync_id=sync_id)
        return schema.UpdatePage.model_validate(value)

    return app


def emit(payload, target=None):
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    if target is None:
        sys.stdout.buffer.write(raw)
        return
    if target.suffix.lower() != '.json' or target.name.lower() in {
            'sources.json', 'report.json', 'failed_pages.json'} or target.is_symlink():
        raise ValueError('请指定单独的 .json 输出文件，勿覆盖监测数据或配置。')
    temp = tempfile.NamedTemporaryFile(dir=target.parent, prefix='.huginn-', delete=False)
    try:
        with temp:
            temp.write(raw)
        os.replace(temp.name, target)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def database_option(cmd):
    cmd.add_argument('--database', type=Path, default=Path('out/monitor/state.sqlite3'),
                     help='本机数据库文件，演示用 out/console-demo/state.sqlite3')


def scope_options(cmd):
    cmd.add_argument('--channels', default=','.join(PUBLIC),
                     help='逗号分隔的授权渠道，默认 web,rss，邮件可选 patrol,followup,mail')
    cmd.add_argument('--source', action='append', default=[], help='限制到完整信源名，可多次指定')


def main():
    parser = argparse.ArgumentParser(description='Huginn · 只读 AI 接入。')
    commands = parser.add_subparsers(dest='action', required=True)
    schema = commands.add_parser('schema', help='导出 MCP 和 JSON 资料的 JSON Schema，无需打开资料库')
    schema.add_argument('--output', type=Path, help='原子替换指定 JSON 文件，省略时输出到终端')
    http = commands.add_parser('http', help='在回环地址启动带凭证的 Streamable HTTP MCP 服务')
    database_option(http)
    http.add_argument('--port', type=int, default=8766)
    http.add_argument('--public-url', help='反向代理公布的完整 HTTPS 地址，路径为 /mcp')
    key = commands.add_parser('key', help='管理远程 HTTP 客户端凭证')
    keys = key.add_subparsers(dest='operation', required=True)
    for name in ('create', 'revoke', 'list'):
        cmd = keys.add_parser(name)
        database_option(cmd)
        if name != 'list':
            cmd.add_argument('name', help='独立客户端凭证名称，例如 desktop')
        if name == 'create':
            scope_options(cmd)
            cmd.add_argument('--days', type=int, default=90, help='有效天数 1 至 365，默认 90 天')
    for name, label in [('serve', '由本地或 SSH 客户端启动 stdio 服务'), ('config', '生成客户端或 SSH 授权配置'),
                        ('status', '检查授权范围内的采集状态和同步标识'),
                        ('export', '导出资料 JSON，默认最近 24 小时')]:
        cmd = commands.add_parser(name, help=label)
        database_option(cmd)
        scope_options(cmd)
        if name == 'config':
            remote = cmd.add_mutually_exclusive_group()
            remote.add_argument('--ssh', metavar='ALIAS', help='使用已配置的 SSH 别名')
            remote.add_argument('--ssh-restriction', action='store_true', help='生成服务器专用公钥限制前缀')
            remote.add_argument('--http-url', help='生成 HTTPS 客户端配置，不包含真实凭证')
        if name in ('status', 'export'):
            cmd.add_argument('--sync-id', help='用 status 返回的 sync_id 检查资料库及授权范围')
        if name == 'export':
            modes = cmd.add_mutually_exclusive_group()
            modes.add_argument('--hours', type=int, help='最近几小时，默认 24')
            modes.add_argument('--after-revision', type=int, help='改为增量导出，首次填 0')
            cmd.add_argument('--through-revision', type=int, help='增量续页时指定首批的上界')
            cmd.add_argument('--window-end', help='时间窗口的结束时间，带时区，续页沿用首页的 window_end')
            cmd.add_argument('--before-revision', type=int, help='时间窗口续页，填上页的 next_before_revision')
            cmd.add_argument('--limit', type=int, default=200, help='单次上限 1 至 500 条')
            cmd.add_argument('--text-chars', type=int, default=2000, help='每篇文字上限，0 至 12000 字')
            cmd.add_argument('--output', type=Path, help='原子替换指定 JSON 文件，省略时输出到终端')
    args = parser.parse_args()
    if args.action == 'schema':
        return emit(contracts().document_schema(), args.output)
    if args.action == 'http':
        from collector.mcp_http import run_http
        return run_http(args.database, args.port, args.public_url, mcp_app)
    if args.action == 'key':
        from collector.mcp_keys import KeyStore
        store = KeyStore(args.database)
        if args.operation == 'create':
            token = store.create(args.name, [s.strip() for s in args.channels.split(',')], args.source, args.days)
            print('凭证只显示一次。请保存在客户端密钥管理器中，勿粘贴到聊天。', file=sys.stderr)
            print(token)
        elif args.operation == 'revoke':
            store.revoke(args.name)
            print('已撤销该凭证。', file=sys.stderr)
        else:
            emit(store.listing())
        return
    reader = Reader(args.database, [s.strip() for s in args.channels.split(',')], args.source)
    if args.action == 'config':
        if args.ssh is not None or args.http_url is not None:
            if reader.channels != PUBLIC or reader.sources:
                parser.error('请在服务器的公钥限制或 HTTP 凭证中指定读取范围。')
            if args.ssh is not None:
                from collector.mcp_ssh import ssh_config
                return emit(ssh_config(args.ssh))
            from collector.mcp_remote import http_config
            return emit(http_config(args.http_url))
        if args.ssh_restriction:
            from collector.mcp_ssh import ssh_restriction
            print(ssh_restriction(reader.database, reader.channels, reader.sources))
            return
        emit(client_config(reader.database, reader.channels, reader.sources))
    elif args.action == 'status':
        emit(reader.get_status(args.sync_id))
    elif args.action == 'serve':
        mcp_app(reader).run(transport='stdio')
    else:
        if args.after_revision is not None:
            if args.window_end is not None or args.before_revision is not None:
                parser.error('--window-end 和 --before-revision 仅用于时间窗口导出。')
            result = reader.list_updates(args.after_revision, args.through_revision, args.limit,
                                         text_chars=args.text_chars, sync_id=args.sync_id)
        elif args.through_revision is not None:
            parser.error('--through-revision 需要同时指定 --after-revision。')
        else:
            result = reader.recent(24 if args.hours is None else args.hours, args.limit, args.text_chars,
                                   window_end=args.window_end, before_revision=args.before_revision,
                                   sync_id=args.sync_id)
        if args.output and args.output.resolve() == reader.database:
            parser.error('不能覆盖资料库。')
        emit(result, args.output)
        if result['has_more']:
            print('仍有资料未导出，请根据返回的进度继续读取。', file=sys.stderr)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(f'AI 接入失败。{exc}')
    except sqlite3.Error:
        sys.exit('无法访问凭证库，请检查路径、权限及占用情况。')
    except KeyboardInterrupt:
        pass
