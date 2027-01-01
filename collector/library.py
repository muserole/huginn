"""Shared document store and web failure ledger. The owner supplies transactions."""
import hashlib
import json
import secrets
from datetime import datetime, timezone

from . import sync
from .common import Failure, check_url
from .documents import MAIL_CHANNELS, clean, normalize, publication_key, published_time, richer, search_keys
from .feeds import _public_link, _sensitive
from .source_ids import source_id, stream_key as stream


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds')


def key(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def row_dict(cursor):
    fields = [c[0] for c in cursor.description]
    return [dict(zip(fields, row)) for row in cursor]


_REVISION_UPDATE = """
CREATE TRIGGER IF NOT EXISTS documents_revision_update AFTER UPDATE ON documents
WHEN (OLD.id,OLD.external_id,OLD.channel,OLD.source,OLD.category,OLD.institution,
      OLD.title,OLD.url,OLD.text,OLD.content_kind,OLD.published,OLD.collected_at,
      OLD.updated_at,OLD.sender,OLD.failure_id)
 IS NOT
     (NEW.id,NEW.external_id,NEW.channel,NEW.source,NEW.category,NEW.institution,
      NEW.title,NEW.url,NEW.text,NEW.content_kind,NEW.published,NEW.collected_at,
      NEW.updated_at,NEW.sender,NEW.failure_id)
BEGIN
  DELETE FROM document_revisions WHERE document_id=OLD.id;
  INSERT INTO document_revisions(document_id) VALUES (NEW.id);
END;
"""


class Library:
    def __init__(self, db):
        self.db = db
        db.create_function("publication_key", 1, publication_key, deterministic=True)
        self._overview_revision = None
        db.executescript("""
        CREATE TABLE IF NOT EXISTS documents (
          id INTEGER PRIMARY KEY, stream TEXT NOT NULL, external_id TEXT NOT NULL, source_id TEXT,
          channel TEXT NOT NULL, source TEXT NOT NULL, category TEXT, institution TEXT,
          title TEXT NOT NULL, url TEXT NOT NULL, text TEXT NOT NULL, content_kind TEXT NOT NULL,
          published TEXT, collected_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          sender TEXT, failure_id TEXT, UNIQUE(stream, external_id));
        CREATE INDEX IF NOT EXISTS documents_order ON documents(updated_at DESC,id DESC);
        CREATE INDEX IF NOT EXISTS documents_ticket ON documents(failure_id);
        CREATE INDEX IF NOT EXISTS documents_url ON documents(url);
        CREATE TABLE IF NOT EXISTS mail_cursors (scope TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS web_failures (
          failure_id TEXT PRIMARY KEY, scope TEXT NOT NULL, source TEXT NOT NULL, part TEXT NOT NULL,
          url TEXT NOT NULL, status TEXT NOT NULL, first_failed_at TEXT NOT NULL,
          last_failed_at TEXT NOT NULL, attempts INTEGER NOT NULL, retry_at REAL, recovered_at TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS pending_failure ON web_failures(scope,part,url)
          WHERE recovered_at IS NULL;
        """)

        def needs_id():
            return not any(row[1] == 'source_id' for row in db.execute('PRAGMA table_info(documents)'))

        if needs_id():
            with db:
                db.execute('BEGIN IMMEDIATE')
                if needs_id():
                    db.execute('ALTER TABLE documents ADD COLUMN source_id TEXT')
                    # Internal stream migrations must not publish thousands of false updates.
                    db.execute('DROP TRIGGER IF EXISTS documents_revision_update')
                    db.execute(_REVISION_UPDATE)
        db.execute('CREATE INDEX IF NOT EXISTS documents_source_id ON documents(source_id)')

        # An established library needs no table scan or migration write lock.
        if not db.execute("""SELECT 1 FROM sqlite_master
                             WHERE type='table' AND name='document_revisions'""").fetchone():
            self._install_revisions()
        with db:
            sync.initialize(db)

    def _install_revisions(self):
        # Publish the table, backfill and triggers atomically. Two processes can
        # pass the initial check, so skip rows already indexed by the first one.
        with self.db:
            self.db.executescript(f"""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS document_revisions (
              revision INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL UNIQUE);
            INSERT INTO document_revisions(document_id)
              SELECT id FROM documents AS d WHERE NOT EXISTS
                (SELECT 1 FROM document_revisions WHERE document_id=d.id)
              ORDER BY updated_at, id;

            CREATE TRIGGER IF NOT EXISTS documents_revision_insert AFTER INSERT ON documents
            BEGIN
              INSERT INTO document_revisions(document_id) VALUES (NEW.id);
            END;
            {_REVISION_UPDATE}
            CREATE TRIGGER IF NOT EXISTS documents_revision_delete AFTER DELETE ON documents
            BEGIN
              DELETE FROM document_revisions WHERE document_id=OLD.id;
            END;
            COMMIT;
            """)

    def migrate_source(self, src):
        """Map only provable legacy identities. Leave any orphaned documents intact."""
        old, new, ref = stream(src, legacy=True), stream(src), source_id(src)

        def migrate(prior, current):
            self.db.execute('UPDATE documents SET stream=?,source_id=? WHERE stream=? AND source_id IS NULL',
                            (current, ref, prior))

        migrate(old, new)
        if src.get('kind') == 'mail':
            pairs = self.db.execute("""SELECT DISTINCT channel,coalesce(sender,'') FROM documents
               WHERE source_id IS NULL AND source=? AND channel IN ('mail','patrol','followup')""",
                                    (src['name'],)).fetchall()
            for channel, sender in pairs:
                migrate(key(json.dumps([old, channel, sender])), key(json.dumps([new, channel, sender])))

    def cursor(self, identity):
        row = self.db.execute('SELECT data FROM mail_cursors WHERE scope=?', (key(identity),)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, src, item, now):
        """Refresh one source record without replacing richer content with a stub."""
        item = normalize(src, item)
        st, channel = stream(src), item['channel']
        ext, sender = item['external_id'], item['sender']
        if channel in MAIL_CHANNELS:
            # Existing databases used one stream per mailbox. Reuse those IDs only
            # within the original channel and sender, even after a rule change.
            legacy = self.db.execute('''SELECT 1 FROM documents WHERE stream=? AND external_id=?
                AND channel=? AND coalesce(sender,'')=?''', (st, ext, channel, sender)).fetchone()
            if not legacy:
                st = key(json.dumps([st, channel, sender]))
        rows = row_dict(self.db.execute('''SELECT id,source,institution,content_kind,title,url,published,failure_id
            FROM documents WHERE stream=? AND external_id=?''', (st, ext)))
        old = rows[0] if rows else {}
        category = src.get('category') or '未分类'
        institution = src.get('institution') or src['name'].partition('·')[0].strip()
        # The name on a document records its provenance and protects name-based grants.
        if old and old['source'] != src['name'] and not src.get('institution'):
            institution = old['institution']
        kind = item['content_kind']
        weaker = bool(old) and richer(old['content_kind'], kind)
        primary, fallback = (old, item) if weaker else (item, old)
        url = primary['url'] or fallback.get('url') or ''
        published = primary['published'] or fallback.get('published') or ''
        if old and published_time(old['published']) == published:
            # An equivalent UTC spelling alone is not a revision of a legacy article.
            published = old['published']
        ref = (primary['failure_id'] or fallback.get('failure_id') or '') if channel == 'followup' else ''
        if weaker:
            # Avoid loading every stored body when polling a title-only listing.
            fields = (category, institution, url, published, ref)
            self.db.execute('''UPDATE documents SET category=?,institution=?,url=?,published=?,
                failure_id=?,updated_at=? WHERE id=? AND
                (category,institution,url,published,failure_id) IS NOT (?,?,?,?,?)''',
                (*fields, iso(now), old['id'], *fields))
            return old['id'], False
        title = item['title'] or old.get('title') or src['name']
        values = (st, ext, channel, src['name'], source_id(src), category, institution,
                  title, url, item['text'], kind, published, iso(now), iso(now), sender, ref)
        self.db.execute('''INSERT INTO documents
           (stream,external_id,channel,source,source_id,category,institution,title,url,text,content_kind,
            published,collected_at,updated_at,sender,failure_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(stream,external_id) DO UPDATE SET
              title=excluded.title, url=excluded.url, text=excluded.text, content_kind=excluded.content_kind,
              published=excluded.published, channel=excluded.channel, sender=excluded.sender,
              failure_id=excluded.failure_id, updated_at=excluded.updated_at,
              category=excluded.category, institution=excluded.institution
           WHERE (title,url,text,content_kind,published,channel,sender,failure_id,category,institution) IS NOT
             (excluded.title,excluded.url,excluded.text,excluded.content_kind,excluded.published,
              excluded.channel,excluded.sender,excluded.failure_id,excluded.category,excluded.institution)''', values)
        return (old['id'], False) if old else (self.db.execute('SELECT last_insert_rowid()').fetchone()[0], True)

    def ingest(self, src, identity, result, now, initial):
        changes = []
        mail = src['kind'] == 'mail'
        for item in result['items']:
            doc_id, added = self.put(src, item, now)
            if added and (mail or not initial):
                # Keep private subjects and message bodies out of log files and offline reports.
                title = {'mail':'收到匹配邮件', 'followup':'收到补查邮件',
                         'patrol':'收到 AI 巡查邮件'}.get(item['channel']) or clean(item.get('title'))[:240]
                changes.append(dict(kind='added', title=title, url='' if mail else item.get('url', ''),
                                    document_id=doc_id, channel=item['channel']))
        if mail and result.get('cursor') is not None:
            self.db.execute('INSERT OR REPLACE INTO mail_cursors VALUES (?,?)',
                            (key(identity), json.dumps(result['cursor'])))
        return changes

    def record_web(self, src, identity, result, snapshot, now):
        self.incident(src, identity, 'page', src['url'], result, now)
        if not snapshot:
            return
        if src['track'] == 'text':
            self.put(src, dict(channel='web', url=src['url'], text=result['text'],
                               title=result.get('title'), published=result.get('published')), now)
            return
        metadata = {}
        for link in result.get('links') or []:
            if not isinstance(link, dict) or not isinstance(link.get('url'), str):
                continue
            for field in ('summary', 'published'):
                value = clean(link.get(field))
                if value:
                    metadata.setdefault(link['url'].strip(), {}).setdefault(field, value)
        details = {d['url']: d for d in result.get('details', [])}
        for url, title in snapshot['history'][-snapshot['count']:]:
            info = metadata.get(url, {})
            item = dict(channel='web', url=url, title=title, text=info.get('summary'),
                        published=info.get('published'), content_kind='summary')
            if url in details:
                detail = details[url]
                self.incident(src, identity, 'article', url, detail, now)
                if detail['status'] == 'ok' and clean(detail.get('text')):
                    item.update(title=clean(detail.get('title')) or title, text=detail['text'], content_kind='full',
                                published=item['published'] or clean(detail.get('published')))
            self.put(src, item, now)

    def incident(self, src, identity, part, url, result, now):
        scope, status = key(identity), result['status']
        if status == 'ok':
            self.db.execute('''UPDATE web_failures SET recovered_at=? WHERE
                scope=? AND part=? AND url=? AND recovered_at IS NULL''', (iso(now), scope, part, url))
            return
        retry = now + max(900, result.get('retry_after_seconds') or 0, src['interval_minutes'] * 60)
        if status == 'robots':
            retry = max(retry, now + 86400)
        self.db.execute('''INSERT INTO web_failures
            (failure_id,scope,source,part,url,status,first_failed_at,last_failed_at,attempts,retry_at)
            VALUES (?,?,?,?,?,?,?,?,1,?)
            ON CONFLICT(scope,part,url) WHERE recovered_at IS NULL DO UPDATE SET
              status=excluded.status, last_failed_at=excluded.last_failed_at, attempts=attempts+1,
              retry_at=excluded.retry_at''',
            ('HUG-' + secrets.token_hex(8).upper(), scope, src['name'], part, url,
             status, iso(now), iso(now), retry))

    def wanted(self, src, identity, now):
        """Only fetch detail pages without a complete body and outside cooldown."""
        st = stream(src)
        scope = key(identity)

        def needs(url):
            if self.db.execute("""SELECT 1 FROM documents WHERE stream=? AND external_id=?
                    AND content_kind='full'""", (st, url)).fetchone():
                return False
            return not self.db.execute("""SELECT 1 FROM web_failures WHERE scope=? AND part='article'
                AND url=? AND recovered_at IS NULL AND retry_at>?""", (scope, url, now)).fetchone()
        return needs

    def outstanding(self, active):
        rows = row_dict(self.db.execute('''SELECT failure_id,scope,source,part,url,status,first_failed_at,
              last_failed_at,attempts,
              (SELECT COUNT(*) FROM documents d WHERE d.failure_id=f.failure_id
               AND d.channel='followup') AS supplement_count
              FROM web_failures f WHERE recovered_at IS NULL ORDER BY first_failed_at,failure_id'''))
        result = []
        for row in rows:
            src = active.get(row.pop('scope'))
            if not src or (row['part'] == 'article' and not src.get('fulltext')):
                continue
            if _sensitive(row['url']):
                continue
            try:
                check_url(row['url'])
            except Failure:
                continue
            row['source'] = src['name']
            row['email_subject'] = '[补查] [' + row['failure_id'] + ']'
            result.append(row)
        return result

    def overview(self):
        """Statistics for the console. Repeated status polls reuse the last result."""
        revision = self.db.execute('SELECT max(revision) FROM document_revisions').fetchone()[0] or 0
        if revision != self._overview_revision:
            counts, latest = {}, {}
            for category, ref, n, published, updated in self.db.execute("""
                    SELECT category,source_id,count(*),max(publication_key(published)),max(updated_at)
                    FROM documents GROUP BY category,source_id"""):
                counts[category] = counts.get(category, 0) + n
                old_pub, old_update = latest.get(ref, ('', ''))
                latest[ref] = max(old_pub, published), max(old_update, updated)
            self._overview = counts, latest
            self._overview_revision = revision
        return self._overview

    def search(self, request):
        sort = request.get('sort', 'published')
        keys = search_keys(sort)
        join = ' JOIN document_revisions r ON r.document_id=d.id' if sort == 'updated' else ''
        ordering = ', '.join(key + ' DESC' for key in keys)
        channel = request.get('channel', '')
        q = request.get('q', '')
        page = request.get('page', 1)
        category = request.get('category', '')
        if (channel not in ('', 'web', 'rss', 'mail', 'patrol', 'followup')
                or not isinstance(q, str) or len(q) > 256 or not isinstance(category, str)
                or type(page) is not int or not 1 <= page <= 10000000):
            raise ValueError('资料库筛选条件无效。')
        clauses, args = [], []
        for field, value in [('channel', channel), ('category', category)]:
            if value:
                clauses.append(field + '=?')
                args.append(value)
        if q.strip():
            clauses.append("""instr(lower(title||' '||text||' '||source||' '||coalesce(source_id,'')||' '||url||' '||
                              coalesce(failure_id,'')||' '||coalesce(institution,'')||' '||
                              coalesce(sender,'')),lower(?))>0""")
            args.append(q.strip())
        where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        total = self.db.execute('SELECT COUNT(*) FROM documents' + where, args).fetchone()[0]
        docs = row_dict(self.db.execute('''SELECT id,source,source_id,channel,category,institution,title,url,
              substr(text,1,150) AS excerpt, length(text) AS size,content_kind,published,updated_at,
              collected_at,failure_id FROM documents d''' + join + where +
              f' ORDER BY {ordering} LIMIT 20 OFFSET ?', args + [(page - 1) * 20]))
        for doc in docs:
            doc['published'] = published_time(doc['published'])
        return dict(items=docs, total=total, page=page)

    def document(self, doc_id):
        if type(doc_id) is not int or not 0 < doc_id < 2**63:
            raise ValueError('资料编号无效。')
        docs = row_dict(self.db.execute('''SELECT id,source,source_id,channel,category,institution,title,url,text,
                  content_kind,published,collected_at,updated_at,sender,failure_id FROM documents
                  WHERE id=?''', (doc_id,)))
        if not docs:
            raise ValueError('资料不存在。')
        doc = docs[0]
        doc['published'] = published_time(doc['published'])
        doc['same_url'] = []
        if _public_link('', doc['url']):
            doc['same_url'] = row_dict(self.db.execute("""SELECT id,source,source_id,channel,content_kind
                FROM documents WHERE url=? AND id<>?
                ORDER BY (channel <> ?) DESC,updated_at DESC,id DESC LIMIT 10""",
                (doc['url'], doc_id, doc['channel'])))
        ref = row_dict(self.db.execute('SELECT source,url,recovered_at FROM web_failures WHERE failure_id=?',
                                       (doc['failure_id'],)))
        return dict(doc, failure=ref[0] if ref else None)
