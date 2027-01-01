"""Publication dates keep the precision and timezone supplied by the source."""
from contextlib import closing
import sqlite3
import unittest

from collector.documents import normalize, published_time
from collector.library import Library


class PublicationTimeTests(unittest.TestCase):
    def test_explicit_offsets_use_utc_seconds(self):
        expected = '2026-12-31T17:15:30+00:00'
        for value in ('2027-01-01T01:15:30.987+08:00', '2026-12-31 12:15:30-0500',
                      '2026-12-31T17:15:30Z', '2026-12-31 17:15:30 GMT',
                      'Fri, 01 Jan 2027 01:15:30 +0800', '31 Dec 2026 17:15:30 UTC',
                      expected):
            with self.subTest(value=value):
                self.assertEqual(published_time(value), expected)

    def test_date_and_local_clock_never_acquire_a_timezone(self):
        for value, expected in [(' 2024-02-29 ', '2024-02-29'), ('20240229', '2024-02-29'),
                                ('2026-11-01 01:30', '2026-11-01T01:30:00'),
                                ('2026-11-01T01:30:00', '2026-11-01T01:30:00'),
                                ('Sun, 01 Nov 2026 01:30:00 -0000', '2026-11-01T01:30:00')]:
            with self.subTest(value=value):
                self.assertEqual(published_time(value), expected)

    def test_unrecognized_and_ambiguous_dates_remain_readable(self):
        for value in ('2026年12月', '04/05/2026', 'December 2026', '2026-02-30T09:00Z',
                      '01 Jan 2026 09:00 CST', '0001-01-01T00:00:00+08:00', '2026-01-01+08:00'):
            with self.subTest(value=value):
                self.assertEqual(published_time(value), value)
        for empty in (None, 0, ' \x00 '):
            self.assertEqual(published_time(empty), '')

    def test_all_channels_and_equivalent_instant_replays(self):
        with closing(sqlite3.connect(':memory:')) as db, db:
            lib = Library(db)
            for channel in ('web', 'rss', 'mail', 'patrol', 'followup'):
                src = dict(name='机构', kind=channel if channel in ('web', 'rss') else 'mail')
                item = dict(channel=channel, title='报告', url='https://example.org/report',
                            published='2026-12-03T12:00:00-05:00')
                utc = '2026-12-03T17:00:00+00:00'
                with self.subTest(channel=channel):
                    self.assertEqual(normalize(src, item)['published'], utc)
                    doc_id, _ = lib.put(src, item, 1)
                    self.assertEqual(lib.document(doc_id)['published'], utc)
                    writes = db.total_changes
                    lib.put(src, dict(item, published='2026-12-03T17:00:00Z'), 2)
                    self.assertEqual(db.total_changes, writes)
