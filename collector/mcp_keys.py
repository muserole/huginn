"""High-entropy client keys for the HTTP transport, separate from collected data."""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .reader import PUBLIC, Reader


def _stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds')


def _name(name):
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', name):
        raise ValueError('凭证名应由 1 至 64 个英文字母、数字、下划线、点或短横线组成，以字母或数字开头。')
    return name


def _digest(token):
    return hashlib.sha256(token.encode('ascii')).digest()


class KeyStore:
    """A sibling file per database. Only local CLI operations can modify it."""
    def __init__(self, database):
        self.database = Path(database).resolve()
        self.path = self.database.with_name(self.database.name + '.mcp-keys.sqlite3')

    @contextmanager
    def _open(self, *, write=False, create=False):
        if create:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError('找不到有效的凭证库，请先使用 ai.py key create 创建专用凭证。')
        if os.name == 'posix' and self.path.stat().st_mode & 0o077:
            raise ValueError('凭证库权限过宽，请将 .mcp-keys.sqlite3 文件权限设置为 600。')
        uri = self.path.as_uri() + ('?mode=rw' if write else '?mode=ro')
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db, db:
            db.execute('PRAGMA trusted_schema=OFF')
            if create:
                db.execute('''CREATE TABLE IF NOT EXISTS credentials (
                    name TEXT PRIMARY KEY, digest BLOB UNIQUE NOT NULL,
                    channels TEXT NOT NULL, sources TEXT NOT NULL,
                    created INTEGER NOT NULL, expires INTEGER NOT NULL, revoked INTEGER)''')
            yield db

    def create(self, name, channels=PUBLIC, sources=(), days=90):
        _name(name)
        if type(days) is not int or not 1 <= days <= 365:
            raise ValueError('有效天数应为 1 至 365。')
        reader = Reader(self.database, channels, sources)
        reader.list_updates(limit=1)  # Don't silently pair a new key with a missing or old database.
        token = 'hgn_' + secrets.token_urlsafe(32)
        now = int(time.time())
        with self._open(write=True, create=True) as db:
            cur = db.execute('''INSERT INTO credentials VALUES (?,?,?,?,?,?,NULL)
                ON CONFLICT(name) DO UPDATE SET digest=excluded.digest,channels=excluded.channels,
                    sources=excluded.sources,created=excluded.created,expires=excluded.expires,revoked=NULL
                WHERE credentials.revoked IS NOT NULL OR credentials.expires<=excluded.created''',
                (name, _digest(token), json.dumps(reader.channels), json.dumps(reader.sources),
                 now, now + days * 86400))
            if cur.rowcount != 1:
                raise ValueError('该名称已有有效凭证，请使用新名称或先撤销旧凭证。')
        return token

    def revoke(self, name):
        with self._open(write=True) as db:
            cur = db.execute('UPDATE credentials SET revoked=? WHERE name=? AND revoked IS NULL',
                             (int(time.time()), _name(name)))
            if not cur.rowcount:
                raise ValueError('凭证不存在或已经撤销。')

    def listing(self):
        with self._open() as db:
            rows = db.execute('SELECT name,channels,sources,created,expires,revoked FROM credentials ORDER BY name')
            return [dict(name=name, channels=json.loads(channels), sources=json.loads(sources),
                         created_at=_stamp(created), expires_at=_stamp(expires),
                         status='revoked' if revoked is not None else 'expired' if expires <= time.time() else 'active')
                    for name, channels, sources, created, expires, revoked in rows]

    def authorize(self, token):
        """No cache. A revocation or expiry takes effect at the next HTTP request."""
        if not re.fullmatch(r'hgn_[A-Za-z0-9_-]{43}', token):
            return None
        with self._open() as db:
            row = db.execute('''SELECT name,channels,sources FROM credentials
                WHERE digest=? AND revoked IS NULL AND expires>?''',
                (_digest(token), int(time.time()))).fetchone()
        if not row:
            return None
        channels, sources = (json.loads(value) for value in row[1:])
        if not isinstance(channels, list) or not isinstance(sources, list):
            raise ValueError('凭证记录无效。')
        return _name(row[0]), Reader(self.database, channels, sources)
