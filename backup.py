"""Local, versioned, online SQLite backups. Restore only trusted snapshots."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import sys
import tempfile
import time

from collector import sync
from collector.catalog import Catalog


FORMAT = 'huginn.backup.v1'
PREFIX = 'huginn-%Y%m%dT%H%M%S%fZ-'
CONFIG, DATABASE, MANIFEST = 'sources.json', 'state.sqlite3', 'manifest.json'
FILES = {CONFIG, DATABASE, MANIFEST}
SNAPSHOT = re.compile(r'huginn-[0-9]{8}T[0-9]{12}Z-[a-f0-9]{8}')


class BackupError(Exception):
    """Operator-safe messages only."""


def _linked(path):
    # On Windows, a directory junction can point outside the retention root
    # without being reported by is_symlink(). Support Python 3.11 as well.
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _regular(path):
    return not _linked(path) and path.is_file()


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _readonly(path, *, snapshot=False):
    # immutable is safe only for completed, standalone snapshots, never a live WAL.
    uri = path.resolve().as_uri() + ('?mode=ro&immutable=1' if snapshot else '?mode=ro')
    db = sqlite3.connect(uri, uri=True, timeout=5)
    db.execute('PRAGMA trusted_schema=OFF')
    return db


def _check_db(path):
    with closing(_readonly(path, snapshot=True)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'pages', 'events', 'documents', 'document_revisions', 'mail_cursors',
                'web_failures', 'source_runs'} <= tables or 'credentials' in tables:
            raise BackupError('资料库版本或类型不匹配。请先用对应版本的采集端检查。')
        triggers = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        if not {'documents_revision_insert', 'documents_revision_update', 'documents_revision_delete'} <= triggers:
            raise BackupError('数据库缺少资料修订触发器。')
        if db.execute('PRAGMA integrity_check').fetchone() != ('ok',):
            raise BackupError('数据库完整性检查失败。')
        if db.execute('''SELECT 1 FROM documents d LEFT JOIN document_revisions r
                         ON r.document_id=d.id WHERE r.revision IS NULL LIMIT 1''').fetchone():
            raise BackupError('存在缺少修订号的资料。')
        return 'manager' in tables


def _snapshot(source, target):
    deadline = time.monotonic() + 600

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise BackupError('数据库持续繁忙或复制超时，请在低负载时段重试。')

    # SQLite supplies a consistent image even during concurrent collection.
    with closing(_readonly(source)) as live, closing(sqlite3.connect(target)) as copy:
        live.backup(copy, pages=256, progress=progress)
        copy.execute('PRAGMA journal_mode=DELETE')


def _sync(path):
    directory = path.is_dir()
    if directory and os.name != 'posix':
        return
    # Windows _commit needs a writable handle. Directory fsync is POSIX only.
    fd = os.open(path, os.O_RDONLY if directory else os.O_RDWR | getattr(os, 'O_BINARY', 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _staged(dest):
    """Publish the complete directory in a single rename on the same filesystem."""
    if os.path.lexists(dest) or _linked(dest.parent):
        raise BackupError('目标已存在或父目录为链接，请在本地目录中指定尚未创建的新目录。')
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.huginn-', dir=dest.parent) as staging:
        root = Path(staging)
        yield root
        for base, _, names in os.walk(root, topdown=False):
            for name in names:
                path = Path(base) / name
                if os.name == 'posix':
                    path.chmod(0o600)
                _sync(path)
            _sync(Path(base))
        if os.path.lexists(dest):
            raise BackupError('目标已存在，操作已停止。')
        root.rename(dest)
        _sync(dest.parent)


def _manifest(folder):
    if (_linked(folder) or not folder.is_dir() or {p.name for p in folder.iterdir()} != FILES
            or not all(_regular(folder / name) for name in FILES)):
        raise BackupError('快照目录需完整且仅包含程序生成的三个普通文件。')
    path = folder / MANIFEST
    if path.stat().st_size > 4096:
        raise BackupError('快照清单异常。')
    try:
        info = json.loads(path.read_bytes())
        created = datetime.fromisoformat(info['created_at'])
        if (info['schema'] != FORMAT or not SNAPSHOT.fullmatch(info['id'])
                or created.tzinfo != timezone.utc or not info['id'].startswith(created.strftime(PREFIX))
                or set(info['sha256']) != {CONFIG, DATABASE}):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        raise BackupError('快照版本不受支持或清单格式错误。') from None
    return info


def _validate(info, config, database):
    if info['sha256'] != {CONFIG: _digest(config), DATABASE: _digest(database)}:
        raise BackupError('配置或数据库校验值不符。请选取其他快照。')
    Catalog(config).export_config()
    return _check_db(database)


def verify(folder):
    _validate(_manifest(folder), folder / CONFIG, folder / DATABASE)


def _prune(dest, newest, keep):
    # Never remove arbitrary contents, symlinks, renamed snapshots or partial copies.
    left = keep - 1
    for folder in sorted(dest.iterdir(), reverse=True):
        if folder.name >= newest.name or not SNAPSHOT.fullmatch(folder.name):
            continue
        try:
            if (_manifest(folder)['id'] != folder.name or
                    any((folder / f).stat().st_mtime_ns > (folder / MANIFEST).stat().st_mtime_ns
                        for f in (CONFIG, DATABASE))):
                continue
            if left:
                left -= 1
                continue
            verify(folder)
        except (BackupError, ValueError, sqlite3.Error):
            continue
        for name in FILES:
            (folder / name).unlink()
        folder.rmdir()


def create(config, out, dest, keep=14):
    if type(keep) is not int or keep < 1:
        raise BackupError('至少保留一份备份。')
    source = out / 'monitor' / DATABASE
    if not _regular(source) or any(_linked(p) for p in (config, source.parent, out, dest)):
        raise BackupError('请核对正式资料库和备份路径，避免符号链接或目录联接。')
    catalog = Catalog(config)
    catalog.export_config()  # Reject unsafe URLs and unexpected credential fields.
    now = datetime.now(timezone.utc)
    name = now.strftime(PREFIX) + secrets.token_hex(4)
    folder = dest / name
    with _staged(folder) as stage:
        shutil.copyfile(config, stage / CONFIG)
        _snapshot(source, stage / DATABASE)
        if catalog.version != Catalog(config).version:
            raise BackupError('备份期间信源配置已变更，请重试。')
        info = dict(schema=FORMAT, id=name, created_at=now.isoformat(),
                    sha256={f: _digest(stage / f) for f in (CONFIG, DATABASE)})
        (stage / MANIFEST).write_text(json.dumps(info, indent=2) + '\n', encoding='utf-8')
        verify(stage)
    _prune(dest, folder, keep)
    return folder


def restore(folder, dest):
    info = _manifest(folder)
    if folder.resolve() in dest.resolve().parents:
        raise BackupError('请将数据恢复到快照目录之外。')
    with _staged(dest) as stage:
        config = stage / CONFIG
        database = stage / 'out' / 'monitor' / DATABASE
        database.parent.mkdir(parents=True, mode=0o700)
        shutil.copyfile(folder / CONFIG, config)
        shutil.copyfile(folder / DATABASE, database)
        # Validate what will actually be restored, including any mid-copy change.
        has_manager = _validate(info, config, database)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('PRAGMA trusted_schema=OFF')
            sync.initialize(db, restore=True)
            if has_manager:
                db.execute('UPDATE manager SET running=0 WHERE id=1')
                if db.execute('SELECT running FROM manager WHERE id=1').fetchone() != (0,):
                    raise BackupError('无法安全暂停恢复后的管理平台。')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Huginn 资料库与信源配置备份')
    commands = parser.add_subparsers(dest='action', required=True)
    make = commands.add_parser('create', help='在线备份正式资料库和配置')
    make.add_argument('--config', type=Path, default=Path(CONFIG))
    make.add_argument('--out', type=Path, default=Path('out'))
    make.add_argument('--dest', type=Path, default=Path('backups'))
    make.add_argument('--keep', type=int, default=14, help='保留最近几份，默认 14')
    commands.add_parser('verify', help='校验快照').add_argument('snapshot', type=Path)
    recover = commands.add_parser('restore', help='恢复到新目录，管理调度保持暂停')
    recover.add_argument('snapshot', type=Path)
    recover.add_argument('--dest', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == 'create':
            print(create(args.config, args.out, args.dest, args.keep))
        elif args.action == 'verify':
            verify(args.snapshot)
            print('快照校验通过。')
        else:
            restore(args.snapshot, args.dest)
            print('已恢复到新目录，定时检查已暂停，sync_id 已更新。请用 get_status 获取新标识。切换到恢复库前，请重置相关 AI 客户端的增量游标，'
                  '清理旧缓存并从修订号 0 重建索引。即使旧游标小于当前最大修订号，也可能漏读。')
        return 0
    except BackupError as exc:
        reason = str(exc)
    except sqlite3.Error:
        reason = '数据库读取或写入失败，请检查完整性和占用情况。'
    except OSError:
        reason = '文件操作失败，请检查路径、权限和剩余空间。'
    except (TypeError, ValueError, RecursionError):
        reason = '请检查信源配置和快照格式。'
    print(f'备份工具执行失败。{reason}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    # A scheduled task can redirect output using a legacy Windows code page.
    if os.name == 'nt':
        for stream in (sys.stdout, sys.stderr):
            if stream and not stream.isatty():
                stream.reconfigure(encoding='utf-8')
    sys.exit(main())
