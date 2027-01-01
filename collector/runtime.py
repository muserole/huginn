"""Bounded operational history. Never store raw responses, mail or credentials here."""
import json
from collections import Counter

from .json_listings import provider


KEEP_RUNS = 20


def phase(meta, now, *, running, active, requested):
    """Dispatch state is independent from the last observation's status."""
    if meta['status'] == 'disabled':
        return 'disabled'
    if meta['name'] in active:
        return 'running'
    if meta['name'] == requested:
        return 'queued'
    if meta.get('site_wait') and (meta['next_check'] is None or meta['next_check'] > now):
        return 'site_wait'
    if meta['status'] == 'verification':
        return 'verification'
    if meta['status'] == 'blocked' and meta['next_check'] is None:
        return 'blocked'
    if not running:
        return 'paused'
    if meta['next_check'] is not None and meta['next_check'] <= now:
        return 'queued'
    if meta['status'] not in ('pending', 'ok'):
        return 'backoff'
    return 'scheduled'


def summary(rows, workers, running):
    counts = Counter(row['phase'] for row in rows)
    return dict(workers=workers, running=running, active=counts['running'], phases=dict(counts))


def observation(src, result, meta, changes, at):
    method = result.get('method')
    if method != 'demo':
        if src.get('kind') == 'mail':
            method = 'imap'
        elif src.get('kind') == 'rss':
            method = 'rss'
        elif src.get('session'):
            method = 'session'
        elif provider(src['url']):
            method = 'json'
        elif method not in ('static', 'browser'):
            method = 'unknown'
    return dict(at=at, status=meta['status'], method=method, duration_ms=result.get('duration_ms'),
                count=meta['count'] if meta['status'] == 'ok' else None, partial=meta['partial'],
                changes=sum(c['kind'] in ('added', 'changed', 'retitled') for c in changes))


class RunLog:
    def __init__(self, db):
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS source_runs (
               id INTEGER PRIMARY KEY, scope TEXT NOT NULL, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS recent_runs ON source_runs(scope, id DESC);
        """)

    def append(self, scope, item):
        # Part of the same transaction as documents, events, inbox cursor and baseline.
        self.db.execute('INSERT INTO source_runs(scope,data) VALUES (?,?)',
                        (scope, json.dumps(item, ensure_ascii=False)))
        self.db.execute('''DELETE FROM source_runs WHERE scope=? AND id <= (
            SELECT id FROM source_runs WHERE scope=? ORDER BY id DESC LIMIT 1 OFFSET ?)''',
                        (scope, scope, KEEP_RUNS))

    def recent(self, scope):
        return [json.loads(raw) for raw, in self.db.execute(
            'SELECT data FROM source_runs WHERE scope=? ORDER BY id DESC LIMIT ?', (scope, KEEP_RUNS))]
