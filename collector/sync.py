"""One history per library. Progress belongs to a history AND a read grant."""
import hashlib
import json
import secrets


def history(db):
    # A v1 database can still be queried before the collector upgrades it.
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='library_history'").fetchone():
        return None, False
    row = db.execute('SELECT generation, restored FROM library_history WHERE id=1').fetchone()
    if not row or not isinstance(row[0], str) or len(row[0]) != 32 or row[1] not in (0, 1):
        raise ValueError('资料库同步标识缺失，请检查数据库。')
    return row[0], bool(row[1])


def initialize(db, *, restore=False):
    if not restore and history(db)[0]:
        return
    # The writer commits this together with the pause on restore. Concurrent
    # initial opens may race, but only an explicit restore replaces a generation.
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    db.execute('''CREATE TABLE IF NOT EXISTS library_history (
        id INTEGER PRIMARY KEY CHECK(id=1), generation TEXT NOT NULL, restored INTEGER NOT NULL)''')
    if restore:
        db.execute('DELETE FROM library_history')
    db.execute('INSERT OR IGNORE INTO library_history VALUES (1,?,?)', (secrets.token_hex(16), int(restore)))


def check_sync(db, channels, sources, expected, *, resume=False):
    generation, restored = history(db)
    sync_id = None
    if generation:
        identity = json.dumps([generation, sorted(channels), sorted(sources)])
        sync_id = hashlib.sha256(identity.encode()).hexdigest()[:32]
    if (expected is not None and expected != sync_id) or (restored and resume and expected is None):
        raise ValueError('资料库或授权已变更，或恢复后缺少 sync_id。请用 get_status 核对，'
                         '丢弃旧进度和引用，从修订号 0 重新同步，后续传入同一 sync_id。')
    return sync_id, generation
