"""Small offline checks for ID continuity and exact-link association."""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from collector.catalog import Catalog
from collector.feeds import _items
from collector.library import key
from collector.manager import Manager
from collector.page import parse_page
from collector.reader import Reader
from collector.sessions import Sessions
from collector.source_ids import stream_key
from collector.watch import History, encode, identity, settings

WEB = dict(name='研究所 · 论文', url='https://example.org/index')
RSS = dict(kind='rss', name='论文订阅', url='https://example.org/feed')
MAIL = dict(kind='mail', name='专用邮箱', host='mail.example.org', username='user@example.org',
            secret_env='HUGINN_MAIL_TEST', rules=[dict(keyword='巡查', channel='patrol')])
URL = 'https://example.org/article'
PAGES = [
    dict(status='ok', links=[dict(url=URL, title='论文')]),
    dict(status='ok', items=[dict(channel='rss', external_id='id1', title='论文', url=URL)]),
    dict(status='ok', items=[dict(channel='patrol', external_id='id1', title='巡查',
         sender='sender@example.org', url=URL)], cursor=dict(uidvalidity=1, uid=8))
]


class SourceIDTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'sources.json'
        self.path.write_text(json.dumps([WEB, RSS, MAIL]))
        self.db = self.root / 'state.sqlite3'

    def test_legacy_config_round_trip_duplicates_and_recreated_name(self):
        original = self.path.read_bytes()
        cat = Catalog(self.path)
        rows = cat.export_config()
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(rows, Catalog(self.path).export_config())
        self.assertEqual(len({s['source_id'] for s in rows}), 3)
        for invalid in ('', None, '123', rows[0]['source_id']):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                settings([rows[0], dict(RSS, source_id=invalid)])
        copied = dict(rows[0], name='重复编号', url='https://example.org/other')
        plan = cat.import_config(json.dumps([copied]), 'append', cat.version, apply=True)
        self.assertEqual(plan['skipped'], 1)
        self.assertEqual(self.path.read_bytes(), original)
        cat.import_config(json.dumps(rows[::-1]), 'replace', cat.version, apply=True, confirm_replace=True)
        self.assertEqual([s['source_id'] for s in Catalog(self.path).rows],
                         [s['source_id'] for s in rows[::-1]])
        cat.remove(WEB['name'], cat.version)
        cat.save(WEB, None, cat.version)
        self.assertNotEqual(cat.get(WEB['name'])['source_id'], rows[0]['source_id'])

    async def test_rename_and_restart_retain_checks_mail_position_and_revisions(self):
        with closing(History(self.db)) as h:
            h.sessions = Sessions()
            m = Manager(self.path, h)
            ids = [s['source_id'] for s in m.sources]
            for src, result in zip(m.sources, PAGES):
                h.record(src, result, 100)
            h.record(m.sources[0], dict(status='network'), 110)
            ticket = m.state()['failures'][0]['failure_id']
            for i, cfg in enumerate((WEB, RSS, MAIL)):
                await m.dispatch(dict(action='save', version=m.catalog.version, original=cfg['name'],
                                      source=dict(cfg, name=f'新名称{i}')))
            self.assertEqual([s['source_id'] for s in m.sources], ids)
            self.assertEqual(m.state()['failures'][0]['failure_id'], ticket)
            self.assertEqual(m.state()['failures'][0]['source'], '新名称0')
        with closing(History(self.db)) as h:
            h.sessions = Sessions()
            m = Manager(self.path, h)
            self.assertEqual([s['source_id'] for s in m.sources], ids)
            self.assertEqual(h.library.cursor(identity(m.sources[2])), PAGES[2]['cursor'])
            for src, result in zip(m.sources, PAGES):
                self.assertEqual(h.status(src)['name'], src['name'])
                self.assertEqual(h.status(src)['last_success'], 100)
                self.assertTrue(h.recent_runs(src))
                changes = h.record(src, result, 200)
                self.assertTrue(all(e['kind'] == 'recovered' for e in changes))
            self.assertFalse(m.state()['failures'])
            self.assertEqual(h.library.search({})['total'], 3)
            self.assertEqual(h.library.search(dict(q=ids[0]))['total'], 1)
            self.assertEqual(h.db.execute('SELECT max(revision) FROM document_revisions').fetchone()[0], 3)
            web = m.sources[0]
            events = h.record(web, dict(status='ok', links=[dict(title='另一篇', url=URL+'-2')]), 300)
            self.assertEqual(events[0]['source_id'], ids[0])
            self.assertEqual(Reader(self.db).search_documents(source_id=ids[0])['items'][1]['updated_at'],
                             '1970-01-01T00:01:40+00:00')
            self.assertIsNone(h.status(dict(web, selector='article'))['last_success'])
            self.assertIsNone(h.library.cursor(identity(dict(m.sources[2], username='other@example.org'))))

    def test_old_snapshots_move_all_scopes_once(self):
        rows = settings([WEB, RSS, MAIL])
        with closing(History(self.db)) as h, h.db:
            for s, result in zip(rows, PAGES):
                h.record(s, result, 100)
            h.record(rows[0], dict(status='network'), 110)
            # Reconstruct old name keys, including the per-sender mail stream.
            for s in rows:
                legacy = json.loads(identity(s))
                legacy.pop('source_id')
                legacy['name'] = s['name']
                raw = encode(legacy)
                h.db.execute('UPDATE pages SET id=? WHERE id=?', (raw, identity(s)))
                for table in ('mail_cursors', 'source_runs', 'web_failures'):
                    h.db.execute(f'UPDATE {table} SET scope=? WHERE scope=?', (key(raw), key(identity(s))))
                old_stream = stream_key(s, legacy=True)
                if s.get('kind') == 'mail':
                    old_stream = key(json.dumps([old_stream, 'patrol', 'sender@example.org']))
                h.db.execute('UPDATE documents SET stream=?,source_id=NULL WHERE source=?', (old_stream, s['name']))
            h.db.execute('INSERT INTO visible_sessions VALUES (?)', (encode([WEB['name'], WEB['url']]),))
        for _ in range(2):
            with closing(History(self.db)) as h:
                h.configure_sessions(rows)
                self.assertTrue(rows[0]['session'])
                self.assertEqual(h.library.cursor(identity(rows[2])), PAGES[2]['cursor'])
                self.assertEqual(len(h.report(rows, 200)['failures']), 1)
                self.assertEqual([len(h.recent_runs(s)) for s in rows], [2, 1, 1])
                for i, src in enumerate(rows, 1):
                    self.assertEqual(h.library.document(i)['source_id'], src['source_id'])
                self.assertEqual(h.db.execute('SELECT max(revision) FROM document_revisions').fetchone()[0], 3)

    def test_only_exact_public_links_associate_and_mcp_is_scoped(self):
        with closing(History(self.db)) as h:
            for s, result in zip(settings([WEB, RSS, MAIL]), PAGES):
                h.record(s, result, 100)
            with h.db:
                for i, url in enumerate((URL + '?pdf=1', '', '', URL + '?token=private', URL + '?token=private')):
                    h.library.put(RSS, dict(channel='rss', external_id=str(i), url=url, title='论文'), 101)
            self.assertEqual({s['id'] for s in h.library.document(1)['same_url']}, {2, 3})
            self.assertEqual([s['id'] for s in Reader(self.db).get_document(1)['same_url']], [2])
            for doc_id in range(4, 9):
                self.assertFalse(h.library.document(doc_id)['same_url'])
                self.assertFalse(Reader(self.db).get_document(doc_id)['same_url'])

    def test_update_time_is_not_a_publication_date(self):
        entry, = _items('<feed><entry><title>论文</title><updated>2026-04-01</updated></entry></feed>', URL)
        self.assertEqual(entry['published'], '')
        page = parse_page('<main><time itemprop="dateModified" datetime="2026-04-01">昨日更新</time></main>', URL)
        self.assertEqual(page['published'], '')
