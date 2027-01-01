"""Versioned edits to the monitor's local sources.json file."""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit
from threading import RLock

from .feeds import _sensitive
from .source_ids import new_id
from .watch import identity, settings


MAX_SOURCES = 1000
MAX_BYTES = 4 * 1024 * 1024
_LIMITS = {'name': 160, 'category': 160, 'institution': 160, 'url': 4096}
_CONTROL = re.compile(r'[\x00-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]')
_EXTERNAL = '配置文件已被其他程序修改。请重启管理服务，读取最新配置后再试。'


def feed_address(url):
    if not isinstance(url, str):
        raise ValueError('订阅地址无效。')
    parsed = urlsplit(url)
    return (parsed.hostname or '').rstrip('.'), parsed.path or '/', parsed.query


def normalize(rows):
    if not isinstance(rows, list):
        raise ValueError('信源配置应为 JSON 数组。')
    if len(rows) > MAX_SOURCES:
        raise ValueError(f'最多可配置 {MAX_SOURCES} 个信源。')
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f'信源 {number} 应为配置对象。')
        for key, value in row.items():
            if isinstance(value, str):
                limit = _LIMITS.get(key, 1024)
                if len(value) > limit or _CONTROL.search(value):
                    raise ValueError(f'信源 {number} 的文本包含控制字符或超过 {limit} 字符。')
        origins = row.get('resource_origins', [])
        if (not isinstance(origins, list) or len(origins) > 32 or
                any(not isinstance(s, str) or len(s) > 4096 or _CONTROL.search(s) for s in origins)):
            raise ValueError(f'信源 {number} 的资源来源应为最多 32 个公开网址，每个不超过 4096 字符。')
    try:
        return settings(rows) if rows else []
    except RecursionError:
        raise ValueError('信源配置嵌套过深，请简化选择器。') from None


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _decode(raw):
    try:
        return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError('无法解析信源配置，请检查 UTF-8 JSON 格式和重复字段。') from None


def _serialize(rows):
    data = (json.dumps(rows, ensure_ascii=False, indent=2) + '\n').encode()
    if len(data) > MAX_BYTES:
        raise ValueError('保存后的信源配置超过 4 MiB。')
    return data


def _portable(rows):
    # URLs that should never go into a shared handoff file. The normal schema
    # already rejects arbitrary fields such as cookies, passwords and headers.
    for index, row in enumerate(rows, 1):
        if 'url' in row and _sensitive(row['url']):
            raise ValueError(f'信源 {index} 的网址疑似含凭证，无法导入或导出。请使用公开网址。')


def _target(row):
    kind = row.get('kind', 'web')
    if kind == 'mail':
        rules = tuple((rule['keyword'], rule['channel'], rule.get('sender', ''))
                      for rule in row['rules'])
        return kind, row['host'], row['username'], row['folder'], row['auth'], rules
    # Two sections on the same page can have different extraction rules.
    return (kind, _address(row), row.get('track'), row.get('selector'),
            row.get('link_contains'))


def _address(row):
    url = row['url']
    return (*feed_address(url), urlsplit(url).fragment if row.get('kind', 'web') == 'web' else '')


def _localize(row, current):
    """An imported file cannot grant itself access to browser or IMAP secrets."""
    if row.get('kind') == 'mail':
        if current and _target(current) == _target(row):
            row['secret_env'] = current['secret_env']
        else:
            row['secret_env'] = 'HUGINN_MAIL_IMPORT_' + secrets.token_hex(12).upper()
            row['enabled'] = False
            return '新邮箱将停用，请重新配置本机凭证'
    elif row.get('kind', 'web') == 'web':
        # Explicit False also prevents reattaching an older, removed profile.
        if not (current and identity(row) == identity(current) and
                all(row.get(k) == current.get(k) for k in ('item_selector', 'summary_selector')) and
                (not row.get('session') or current.get('session'))):
            requested = row.get('session', False)
            row['session'] = False
            if requested:
                row['enabled'] = False
                return '专用浏览器需本机授权，已停用'
    return ''


def _read(path):
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError('信源配置必须是现有的普通文件，不能为符号链接。')
        with path.open('rb') as stream:
            raw = stream.read(MAX_BYTES + 1)
            info = os.fstat(stream.fileno())
    except OSError:
        raise ValueError('无法读取信源配置，请检查文件和访问权限。') from None
    if len(raw) > MAX_BYTES:
        raise ValueError('信源配置文件不能超过 4 MiB。')
    return raw, _version(raw, info)


def _version(raw, info):
    # Detect a restored older configuration even if its bytes are identical.
    digest = hashlib.sha256(raw)
    digest.update(f':{info.st_ino}:{info.st_mtime_ns}'.encode())
    return digest.hexdigest()


@contextmanager
def _staged(path, data):
    """Leave neither a partial destination nor temporary files on errors."""
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix='.sources-', delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        yield temp
    finally:
        temp.unlink(missing_ok=True)


def _index(rows, name):
    for index, row in enumerate(rows):
        if row['name'] == name:
            return index
    raise ValueError('未找到指定的信源，请刷新页面。')


class Catalog:
    """Each mutation validates a complete replacement before publishing it."""

    def __init__(self, path: Path):
        try:
            self.path = Path(path).absolute()
        except (OSError, TypeError, ValueError):
            raise ValueError('信源配置路径无效。') from None
        self._lock = RLock()
        raw, self._version = _read(self.path)
        self._rows = normalize(_decode(raw))

    @property
    def rows(self):
        with self._lock:
            return deepcopy(self._rows)

    @property
    def version(self):
        with self._lock:
            return self._version

    def get(self, name: str):
        with self._lock:
            return deepcopy(self._rows[_index(self._rows, name)])

    def export_config(self):
        rows = self.rows
        _portable(rows)
        _serialize(rows)
        return rows

    def import_config(self, text, mode, version, *, apply=False, confirm_replace=False):
        if version != self.version:
            raise ValueError('配置已更新，请刷新后再操作。')
        if mode not in ('append', 'replace'):
            raise ValueError('请选择追加或替换。')
        if apply and mode == 'replace' and confirm_replace is not True:
            raise ValueError('请先确认替换全部信源。')
        if not isinstance(text, str) or len(text) > MAX_BYTES:
            raise ValueError('请选择 4 MiB 以内的 JSON 配置文件。')
        try:
            raw = text.encode()
        except UnicodeEncodeError:
            raise ValueError('配置文件含非法字符，请使用 UTF-8 编码。') from None
        if len(raw) > MAX_BYTES:
            raise ValueError('信源配置文件不能超过 4 MiB。')
        decoded = _decode(raw)
        incoming = normalize(decoded)
        if not incoming:
            raise ValueError('文件没有信源，未修改现有配置。')
        _portable(incoming)
        existing = {s['name']: s for s in self.rows}
        ids = {row['source_id'] for row in existing.values()}
        combined = list(existing.values()) if mode == 'append' else []
        targets = {_target(s) for s in combined}
        existing_pages = {_address(s) for s in combined if s.get('kind', 'web') == 'web'}
        preview, skipped, overlaps = [], 0, 0
        for raw_row, row in zip(decoded, incoming):
            name, target = row['name'], _target(row)
            current = existing.get(name)
            if 'source_id' not in raw_row and current and target == _target(current):
                row['source_id'] = current['source_id']
            skip = ''
            if mode == 'append':
                if name in existing:
                    skip = '同名'
                elif row['source_id'] in ids:
                    skip = '信源编号重复'
                elif target in targets:
                    skip = '入口与提取范围重复'
            if skip:
                skipped += 1
                note = '跳过 · ' + skip
            else:
                note = _localize(row, existing.get(name))
                if row.get('kind', 'web') == 'web' and _address(row) in existing_pages:
                    overlaps += 1
                    row['enabled'] = False
                    note = '同址不同规则，保留原设置，新项停用' + ('。' + note if note else '')
                combined.append(row)
                targets.add(target)
            preview.append(dict(name=name, kind=row.get('kind', 'web'), address=row.get('url') or row.get('host'),
                                enabled=row.get('enabled', True), skipped=bool(skip), note=note))
        _serialize(normalize(combined))
        count = len(incoming) - skipped
        if apply and count:
            self._commit(combined, version)
        return dict(rows=preview, imported=count, skipped=skipped, overlaps=overlaps, total=len(combined),
                    enabled=sum(r['enabled'] and not r['skipped'] for r in preview))

    def save(self, source: dict, original: str | None, version: str):
        if not isinstance(source, dict):
            raise ValueError('请填写完整的信源资料。')
        rows = self.rows
        if original is None:
            rows.append(dict(source, source_id=new_id()))
        else:
            index = _index(rows, original)
            rows[index] = dict(source, source_id=rows[index]['source_id'])
        self._commit(rows, version)

    def add_feeds(self, feeds, version):
        if not isinstance(feeds, list) or not feeds or any(
                not isinstance(f, dict) or f.get('kind') != 'rss' for f in feeds):
            raise ValueError('请选择有效的 RSS 订阅。')
        rows = self.rows
        urls = {feed_address(s['url']) for s in rows if s.get('kind') == 'rss'}
        for feed in feeds:
            if feed_address(feed.get('url')) in urls:
                raise ValueError('重复的 RSS 网址，请重新选择。')
            urls.add(feed_address(feed['url']))
            rows.append(dict(feed, enabled=False, source_id=new_id()))
        self._commit(rows, version)

    def remove(self, name: str, version: str):
        rows = self.rows
        rows.pop(_index(rows, name))
        self._commit(rows, version)

    def batch(self, names: list[str], changes: dict, version: str):
        if (not isinstance(names, list) or not names or len(names) > MAX_SOURCES
                or not all(isinstance(n, str) and n.strip() for n in names)
                or len(names) != len(set(names))):
            raise ValueError('请至少选择一个信源，且不能重复选择。')
        if (not isinstance(changes, dict) or not changes
                or changes.keys() - {'enabled', 'interval_minutes'}):
            raise ValueError('批量操作仅支持调整启用状态和检查间隔。')
        rows = self.rows
        selected = set(names)
        for row in rows:
            if row['name'] in selected:
                row.update(changes)
                selected.remove(row['name'])
        if selected:
            raise ValueError('部分信源已不存在，请刷新页面。')
        self._commit(rows, version)

    def _commit(self, rows, version):
        with self._lock:
            if version != self._version:
                raise ValueError('信源配置已经变更，请刷新页面后再试。')
            rows = deepcopy(normalize(rows))
            data = _serialize(rows)
            backup = self.path.with_name(self.path.name + '.bak')
            lock = self.path.with_name(self.path.name + '.lock')
            try:
                for sibling in (backup, lock):
                    if sibling.is_symlink() or sibling.exists() and not sibling.is_file():
                        raise ValueError('配置备份或锁文件路径异常，请检查后重试。')
                # Serialize all cooperating editors, even across processes. A
                # separate lock survives replacement of the configuration inode.
                with closing(sqlite3.connect(lock, timeout=3)) as db:
                    db.execute('BEGIN EXCLUSIVE')
                    old, current = _read(self.path)
                    if current != version:
                        raise ValueError(_EXTERNAL)
                    with _staged(self.path, data) as temp, _staged(backup, old) as copy:
                        next_version = _version(data, temp.stat())
                        os.replace(copy, backup)
                        # Also catch external edits made while staging the two files.
                        if _read(self.path)[1] != version:
                            raise ValueError(_EXTERNAL)
                        os.replace(temp, self.path)
            except (OSError, sqlite3.Error):
                raise ValueError('无法保存信源配置，请检查目录权限、磁盘空间或其他编辑进程。') from None
            self._rows, self._version = rows, next_version
