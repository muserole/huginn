"""Publication hours and first sightings are different evidence for scheduling."""
import unittest
from contextlib import closing
from datetime import datetime, timezone

from collector.activity import activity
from collector.watch import History, settings


NOW = datetime(2026, 12, 31, 20, tzinfo=timezone.utc).timestamp()


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.history = self.enterContext(closing(History(':memory:')))
        self.db = self.history.db
        self.src, = settings([dict(name='经济研究', url='https://bank.example.org/research')])

    def add(self, num, date, seen=NOW, **kw):
        item = dict(url=f'https://bank.example.org/{num}', title='文章', channel='web', published=date)
        with self.db:
            self.history.library.put(dict(self.src, **kw), item, seen)

    def test_zone_aware_publication_days_batch_and_midnight(self):
        for day in range(1, 9):
            for i in range(4):
                self.add(f'{day}-{i}', f'2026-12-{day:02}T15:1{i}:00Z')
            self.add(day, f'2026-12-{day:02}T23:10:00+08:00')
            self.add('morning'+str(day), f'2026-12-{day:02}T01:20:00Z')
        self.add('plain', '2026-12-09')
        self.add('ambiguous', '2026-12-09T09:00')
        self.add('placeholder', '2026-12-09T00:00:00Z')
        self.add('old', '2025-12-09T09:00:00Z')
        self.add('future', '2027-12-09T09:00:00Z')
        self.add('other', '2026-12-09T01:20:00Z', url='https://other.example.org/')
        result = activity(self.db, dict(self.src, name='已改名'), NOW)
        self.assertEqual(result['basis'], 'published')
        self.assertEqual(result['days'], 8)
        self.assertTrue(result['midnight'])
        self.assertEqual(sum(result['hours']), 16)
        self.assertEqual(result['windows'], ['08:00-11:00', '22:00-01:00'])
        self.assertEqual(activity(self.db, self.src, NOW, 'UTC')['windows'], ['00:00-03:00', '14:00-17:00'])
        with self.assertRaises(ValueError):
            activity(self.db, self.src, NOW, 'not/a/zone')

    def test_skip_archive_ignore_edits_and_distinguish_sightings(self):
        for i in range(12):
            self.add(i, '', NOW - 10 * 86400)
        self.assertEqual(activity(self.db, self.src, NOW)['days'], 0)
        for i in range(6):
            self.add(i+20, '2026-12-12', NOW - i * 86400)
        self.add(2, '2026-12-15T04:00:00+00:00', NOW - 3600)
        a = activity(self.db, self.src, NOW)
        self.assertEqual((a['basis'], a['days'], a['hours'][4]), ('observed', 6, 6))
        self.assertEqual(sum(a['hours']), 6)

    def test_sparse_or_flat_activity_does_not_narrow_schedule(self):
        for i in range(1, 5):
            self.add(i, f'2026-12-{i:02}T06:00:00Z')
        self.assertFalse(activity(self.db, self.src, NOW)['windows'])
        for h in range(1, 14):
            for i in range(1, 6):
                self.add(f'{h}/{i}', f'2026-12-{i:02}T{h:02}:10:00Z')
        self.assertFalse(activity(self.db, self.src, NOW)['windows'])

    def test_fixed_page_changes_and_mail_arrivals(self):
        fixed = dict(self.src, track='text')
        mail, = settings([dict(kind='mail', host='imap.example.org', username='test@example.org',
            secret_env='HUGINN_MAIL_TEST', name='任务', rules=[dict(keyword='通知', channel='mail')])])
        for i in range(6):
            at = NOW - (6-i)*86400
            self.history.record(fixed, dict(status='ok', text=f'发展趋势 {i}'), at)
            self.history.record(mail, dict(status='ok', items=[
                dict(title='通知', external_id=str(i), text='sample', channel='mail')]), at-3600)
        self.assertEqual(activity(self.db, fixed, NOW)['hours'][4], 5)
        self.assertEqual(activity(self.db, mail, NOW)['hours'][3], 6)
