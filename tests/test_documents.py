"""Offline ingestion and authorization regressions, including existing databases."""
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock

from collector.changes import compare
from collector.feeds import _items
from collector.library import Library, iso, stream
from collector.mailbox import _item
from collector.reader import Reader


ARTICLE = 'https://example.org/study'
WEB = dict(name='研究', url='https://example.org/', track='links')
FEED = dict(name='研究', kind='rss', url='https://example.org/rss')
MAIL = dict(name='研究', kind='mail', host='imap.example.org', username='reader', folder='INBOX',
            rules=[dict(keyword='研究', channel='patrol')])
ITEM = dict(external_id='42', title='报告', url=ARTICLE, text='正文', published='2026-07-01')


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'test.sqlite'
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))
        self.lib = Library(self.db)

    def test_refresh_upgrades_and_noop_replays_across_channels(self):
        for src, channel in [(WEB, 'web'), (FEED, 'rss'), (MAIL, 'mail'),
                             (MAIL, 'patrol'), (MAIL, 'followup')]:
            with self.subTest(channel=channel), self.db:
                item = dict(ITEM, channel=channel)
                stub = dict(item, text=' \x00 ', content_kind='full', url='', published='')
                doc_id, added = self.lib.put(src, stub, 1)
                self.assertTrue(added)
                self.assertEqual(self.lib.document(doc_id)['content_kind'], 'title')
                summary = dict(item, text='摘要', content_kind='summary')
                self.lib.put(src, summary, 2)
                self.lib.put(src, dict(item, url='', published=None), 3)
                doc = self.lib.document(doc_id)
                self.assertEqual((doc['url'], doc['published'], doc['text'], doc['content_kind']),
                                 (ARTICLE, ITEM['published'], '正文', 'full'))
                self.assertEqual((doc['collected_at'], doc['updated_at']), (iso(1), iso(3)))
                writes = self.db.total_changes
                for sparse in (stub, dict(summary, title='目录', published='2026-01-01')):
                    self.assertEqual(self.lib.put(src, sparse, 4), (doc_id, False))
                self.assertEqual(self.db.total_changes, writes)
                self.lib.put(src, dict(item, text='修订'), 5)
                self.assertEqual(self.lib.document(doc_id)['text'], '修订')
        self.assertEqual(self.lib.search({})['total'], 5)

    def test_mail_reclassification_never_reuses_private_body_or_ticket(self):
        orig = dict(ITEM, channel='followup', sender='one@example.org', failure_id='HUG-' + 'A'*16)
        with self.db:
            first, _ = self.lib.put(MAIL, orig, 1)
            # Reproduce the mailbox-wide stream key used by earlier releases.
            self.db.execute('UPDATE documents SET stream=? WHERE id=?', (stream(MAIL), first))
            self.assertEqual(self.lib.put(MAIL, orig, 2), (first, False))
            other = dict(orig, channel='patrol', text='', published='', url='')
            second, added = self.lib.put(MAIL, other, 3)
            self.assertTrue(added)
            third, added = self.lib.put(MAIL, dict(other, sender='two@example.org', text='另一封'), 4)
            self.assertTrue(added)
            self.assertEqual(self.lib.put(MAIL, other, 5), (second, False))
        patrol = Reader(self.path, ('patrol',))
        with self.assertRaises(ValueError):
            patrol.get_document(first)
        doc = patrol.get_document(second)
        self.assertEqual((doc['text'], doc['url'], doc['published']), ('', '', ''))
        self.assertEqual(self.lib.document(second)['failure_id'], '')
        self.assertEqual(patrol.get_document(third)['text'], '另一封')
        self.assertEqual(self.lib.document(first)['failure_id'], orig['failure_id'])
        self.assertFalse(Reader(self.path).list_updates()['items'])
        with self.assertRaises(ValueError):
            self.lib.put(MAIL, dict(orig, channel='rss'), 6)

    def test_rss_duplicate_guid_retains_richest_entry_and_missing_metadata(self):
        a = '<item><guid>x</guid><title>题录</title><link>/study</link><date>2026-07-01</date></item>'
        b = '<item><guid>x</guid><title>报告</title><content>正文</content></item>'
        for entries in (a+b, b+a):
            row, = _items('<rss><channel>' + entries + '</channel></rss>', FEED['url'])
            self.assertEqual((row['title'], row['url'], row['text'], row['published']),
                             ('报告', ARTICLE, '正文', '2026-07-01'))

    def test_sparse_metadata_and_legacy_nullable_fields(self):
        with self.db:
            doc_id, _ = self.lib.put(FEED, dict(ITEM, channel='rss', published='', url=''), 1)
            self.lib.put(FEED, dict(ITEM, channel='rss', title='目录', text=''), 2)
            self.db.execute('UPDATE documents SET sender=NULL,failure_id=NULL,institution=NULL')
        doc = self.lib.document(doc_id)
        self.assertEqual((doc['published'], doc['url'], doc['title'], doc['text']),
                         ('2026-07-01', ARTICLE, '报告', '正文'))
        self.assertEqual(self.lib.search({'q': '正文'})['total'], 1)

    def test_web_date_independent_of_summary_and_detail(self):
        for i in range(2):
            link = dict(title='报告', url=ARTICLE + str(i), published='2026-07-01')
            result = dict(status='ok', links=[link])
            if i:
                result['links'].append(dict(title='重复', url=link['url'], summary='摘要'))
            snapshot, _ = compare(WEB, None, result)
            self.lib.record_web(WEB, 'site', result, snapshot, 1)
            doc = self.lib.document(i + 1)
            self.assertEqual(doc['published'], link['published'])
            self.assertEqual(doc['text'], '摘要' if i else '')
            result['details'] = [dict(status='ok', url=link['url'], text='前\x00后',
                                      published='2026-07-17' if i else '')]
            self.lib.record_web(WEB, 'site', result, snapshot, 2)
            self.db.commit()
            doc = Reader(self.path).get_document(i + 1)
            self.assertEqual((doc['text'], doc['text_length'], doc['published']),
                             ('前 后', 3, link['published']))

    def test_capped_mail_and_feed_do_not_claim_full_text(self):
        header = EmailMessage()
        header['Subject'] = '研究'
        for size, kind in [(100_000, 'full'), (100_001, 'summary')]:
            text = 'A' * size
            client = Mock()
            structure = f'("TEXT" "PLAIN" NIL NIL NIL "7BIT" {size} 1)'
            client.uid.side_effect = [('OK', [b'BODYSTRUCTURE ' + structure.encode()]),
                                      ('OK', [(b'', text.encode())])]
            mail = _item(client, MAIL, 1, 1, header)
            feed, = _items(f'<feed><entry><content>{text}</content></entry></feed>', FEED['url'])
            for item in (mail, feed):
                self.assertEqual((len(item['text']), item['content_kind']), (100_000, kind))
