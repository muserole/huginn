"""Revision cursors for upgraded and newly created SQLite libraries."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest

from collector.library import Library


SOURCE = dict(name='研究所', url='https://papers.example/index', category='研究')
ITEM = dict(channel='web', title='第一篇', url='https://papers.example/1')


def revisions(db):
    return db.execute('SELECT revision, document_id FROM document_revisions ORDER BY revision').fetchall()


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'state.sqlite3'
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))

    def legacy_rows(self):
        self.db.executescript("""
            CREATE TABLE documents (
              id INTEGER PRIMARY KEY, stream TEXT NOT NULL, external_id TEXT NOT NULL,
              channel TEXT NOT NULL, source TEXT NOT NULL, category TEXT, institution TEXT,
              title TEXT NOT NULL, url TEXT NOT NULL, text TEXT NOT NULL, content_kind TEXT NOT NULL,
              published TEXT, collected_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              sender TEXT, failure_id TEXT, UNIQUE(stream, external_id));
            INSERT INTO documents (id,stream,external_id,channel,source,title,url,text,content_kind,
                                   collected_at,updated_at)
            VALUES (17,'s','a','rss','x','A','','','title','2026-03-01','2026-03-02'),
                   (14,'s','b','rss','x','B','','','title','2026-03-01','2026-03-01'),
                   (4,'s','c','rss','x','C','','','title','2026-03-01','2026-03-02');
        """)

    def test_one_time_backfill_and_restart(self):
        self.legacy_rows()
        Library(self.db)
        self.assertEqual(revisions(self.db), [(1, 14), (2, 4), (3, 17)])
        with self.db:
            self.db.execute("UPDATE documents SET title='变更' WHERE id=14")
        self.assertEqual(revisions(self.db), [(2, 4), (3, 17), (4, 14)])
        with closing(sqlite3.connect(self.path)) as other:
            library = Library(other)
            self.assertEqual(other.total_changes, 0)
            self.assertEqual(revisions(other), revisions(self.db))
            with other:
                doc_id, added = library.put(SOURCE, ITEM, 1)
            self.assertTrue(added)
            self.assertEqual(doc_id, 18)
            self.assertEqual(revisions(self.db)[-1], (5, doc_id))

    def test_simultaneous_upgrade_from_multiple_connections(self):
        self.legacy_rows()
        start = Barrier(4, timeout=10)

        def open_library(_):
            with closing(sqlite3.connect(self.path)) as db:
                start.wait()
                Library(db)
                return revisions(db)

        expected = [(1, 14), (2, 4), (3, 17)]
        with ThreadPoolExecutor(max_workers=4) as workers:
            self.assertEqual(list(workers.map(open_library, range(4))), [expected] * 4)
        with self.db:
            self.db.execute("UPDATE documents SET category='新分类' WHERE id=4")
        self.assertEqual(revisions(self.db), [(1, 14), (3, 17), (4, 4)])

    def test_same_second_updates_do_not_hide_changes_or_replace_document_ids(self):
        lib = Library(self.db)
        another = dict(ITEM, url='https://papers.example/2', title='第二篇')
        with self.db:
            first, added = lib.put(SOURCE, ITEM, 100)
            self.assertTrue(added)
            self.assertEqual(lib.put(SOURCE, dict(ITEM, title='修订'), 100), (first, False))
            second, added = lib.put(SOURCE, another, 100)
            self.assertTrue(added)
            self.assertEqual((first, second), (1, 2))
            self.assertEqual(lib.document(second)['title'], '第二篇')
            self.assertEqual(revisions(self.db), [(2, first), (3, second)])
            lib.put(SOURCE, dict(ITEM, title='再修订'), 100)
        self.assertEqual(revisions(self.db), [(3, second), (4, first)])
        with self.db:
            lib.put(SOURCE, dict(ITEM, title='再修订'), 200)
            self.db.execute('UPDATE documents SET title=title')
        self.assertEqual(revisions(self.db), [(3, second), (4, first)])

    def test_upgrade_to_full_text_and_metadata_only_update(self):
        lib = Library(self.db)
        with self.db:
            doc_id, _ = lib.put(SOURCE, ITEM, 1)
            lib.put(SOURCE, dict(ITEM, title='详情标题', text='正文'), 1)
            self.assertEqual(revisions(self.db), [(2, doc_id)])
            lib.put(SOURCE, ITEM, 2)
            self.assertEqual(revisions(self.db), [(2, doc_id)])
            lib.put(dict(SOURCE, category='金融'), ITEM, 2)
        self.assertEqual(revisions(self.db), [(3, doc_id)])
        doc = lib.document(doc_id)
        self.assertEqual((doc['title'], doc['text'], doc['category']), ('详情标题', '正文', '金融'))

    def test_rollback_and_deletion_preserve_committed_high_water_mark(self):
        lib = Library(self.db)
        with self.db:
            doc_id, _ = lib.put(SOURCE, ITEM, 1)
        with self.assertRaises(RuntimeError), self.db:
            lib.put(SOURCE, dict(ITEM, text='不应提交'), 2)
            lib.put(SOURCE, dict(ITEM, url='https://papers.example/2'), 2)
            self.assertEqual(revisions(self.db), [(2, doc_id), (3, 2)])
            raise RuntimeError('abort')
        self.assertEqual(revisions(self.db), [(1, doc_id)])
        self.assertEqual(lib.document(doc_id)['text'], '')
        self.assertEqual(lib.search({})['total'], 1)
        with self.db:
            self.db.execute('DELETE FROM documents')
        self.assertEqual(revisions(self.db), [])
        with closing(sqlite3.connect(self.path)) as other:
            with other:
                new_id, _ = Library(other).put(SOURCE, ITEM, 3)
            self.assertEqual(revisions(other), [(2, new_id)])
