"""Deterministic schedules, including restarts and DST, without waiting for wall time."""
import json
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from collector.catalog import Catalog
from collector.manager import Manager
from collector.operations import coverage
from collector.scheduler import planned_at
from collector.sessions import Sessions
from collector.trial import trial
from collector.watch import History, cycle, identity, settings, stamp
from collector.windows import next_window
from monitor import arguments, main


def at(hm, date='2026-01-01'):
    return datetime.fromisoformat(f'{date}T{hm}').replace(tzinfo=timezone.utc).timestamp()


WEB = dict(name='研究', url='https://news.example.org/a', interval_minutes=15)
RSS = dict(kind='rss', name='订阅', url='https://papers.example.org/feed.xml')
MAIL = dict(kind='mail', name='邮件', host='imap.example.org', username='me',
            secret_env='HUGINN_MAIL_TEST', rules=[dict(keyword='日报', channel='mail')])
SLOTS = dict(monitor_windows=['08:00-10:00', '18:30-19:00'], monitor_timezone='UTC')
PAGE = dict(status='ok', links=[dict(title='示例', url='https://news.example.org/1')])


class WindowTests(unittest.TestCase):
    def test_all_channels_round_trip_without_changing_tracking_scope(self):
        sources = settings([dict(src, **SLOTS) for src in (WEB, RSS, MAIL)])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sources.json'
            path.write_text('[]')
            cat = Catalog(path)
            cat.import_config(json.dumps(sources), 'append', cat.version, apply=True)
            restored = Catalog(path).export_config()
            for row, original in zip(restored, settings([WEB, RSS, MAIL]), strict=True):
                self.assertEqual(identity(row), identity(original))
                self.assertEqual({k: row[k] for k in SLOTS}, SLOTS)

    def test_invalid_settings_do_not_turn_into_unlimited_checks(self):
        bad = ('08:00-09:00', None, [8], ['9:00-12:00'], ['22:00-22:00'], ['24:00-01:00'],
               ['08:00-24:01'], ['06:00-07:60'], ['08:00-09:00'] * 25)
        for source in (WEB, RSS, MAIL):
            for value in bad:
                with self.subTest(source=source['name'], value=value), self.assertRaises(ValueError):
                    settings([dict(source, monitor_windows=value)])
            for zone in ('../etc/passwd', 'Not/A_Zone', '', 8, []):
                with self.subTest(zone=zone), self.assertRaises(ValueError):
                    settings([dict(source, monitor_timezone=zone)])

    def test_boundaries_overlap_and_overnight_in_default_timezone(self):
        src = dict(monitor_windows=['22:00-02:00', '01:00-03:00', '12:00-14:00'])
        self.assertEqual(next_window(src, at('13:59:59')), at('14:00'))
        self.assertEqual(next_window(src, at('14:00')), at('14:00'))
        self.assertEqual(next_window(src, at('18:59:59') + .5), at('18:59:59') + .5)
        self.assertEqual(next_window(src, at('19:00')), at('04:00') + 86400)
        self.assertEqual(next_window(src, 0, now=at('18:00')), at('14:00'))
        for values in ([], ['00:00-24:00'], ['20:00-03:00', '03:00-20:00']):
            self.assertEqual(next_window(dict(monitor_windows=values), 100, now=200), 100)

    def test_dst_skips_nonexistent_minutes_and_keeps_repeated_minutes(self):
        src = dict(monitor_timezone='America/New_York', monitor_windows=['02:15-03:15'])
        start = at('06:59', '2026-03-08')
        self.assertEqual(next_window(src, start), start + 60)  # 01:59 to 03:00 local.
        src['monitor_windows'] = ['02:15-02:30']
        self.assertEqual(next_window(src, start), at('06:15', '2026-03-09'))
        src['monitor_windows'] = ['01:15-01:45']
        self.assertEqual(next_window(src, at('05:50', '2026-11-01')), at('06:15', '2026-11-01'))

    def test_holds_pauses_and_explicit_verification(self):
        src = dict(WEB, session=True, **SLOTS)
        meta = dict(status='ok', next_check=at('12:00'), site_wait='limited')
        self.assertEqual(planned_at(src, meta, now=at('09:00')), at('18:30'))
        self.assertIsNone(planned_at(src, dict(meta, next_check=None), now=at('09:00')))
        orphan = dict(status='verification', next_check=None)
        self.assertEqual(planned_at(src, orphan, now=at('10:00')), at('18:30'))
        self.assertEqual(planned_at(src, orphan, now=at('10:00'), poll=True), -1)
        self.assertEqual(planned_at(src, orphan, src['name'], now=at('10:00')), -1)
        self.assertIsNone(planned_at(dict(src, enabled=False), orphan, src['name'], now=at('10:00')))


class DispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'sources.json'
        self.src, = settings([dict(WEB, **SLOTS)])
        self.path.write_text(json.dumps([self.src]))
        self.h = self.enterContext(closing(History(self.root / 'state', workers=1)))
        self.h.sessions = Sessions()
        self.fetch = self.enterContext(patch('collector.watch.fetch_page', return_value=PAGE))
        self.now = at('12:00')
        self.enterContext(patch('time.time', side_effect=lambda: self.now))

    async def test_manager_edit_replans_and_preserves_history_and_backoff(self):
        self.h.record(self.src, PAGE, at('09:52'))
        m = Manager(self.path, self.h)
        m.running = True
        self.assertEqual(m.plan(), ([], 60))
        self.assertEqual(coverage(m, self.now, at('07:30'))['overdue'], 0)
        state = m.state()['sources'][0]
        self.assertEqual((state['phase'], state['next_check']), ('scheduled', stamp(at('18:30'))))
        self.now = at('18:29:52')
        self.assertEqual(m.plan(), ([], 8))
        self.now = at('18:30')
        self.assertEqual(coverage(m, self.now, at('07:30'))['overdue'], 0)
        self.assertTrue(await m.step())
        self.assertFalse(await m.step())
        self.fetch.assert_awaited_once()
        self.now = at('18:31')
        self.h.record(self.src, dict(status='limited', retry_after_seconds=2400), self.now)
        self.assertEqual(m.state()['sources'][0]['next_check'], stamp(at('08:00') + 86400))
        changed = dict(self.src, monitor_windows=['18:00-20:00'])
        state = await m.dispatch(dict(action='save', version=m.catalog.version,
                                      source=changed, original=self.src['name']))
        self.assertEqual(state['sources'][0]['next_check'], stamp(at('19:11')))
        self.assertEqual(state['sources'][0]['last_success'], stamp(at('18:30')))
        self.assertFalse(await m.step())

    async def test_delayed_job_rechecks_window_after_another_worker_finishes(self):
        self.now = at('09:59:59')
        other = dict(name='后续', url='https://more.example.org/', interval_minutes=10, **SLOTS)

        async def slow(src, _access):
            self.now = at('10:00')
            return PAGE

        self.fetch.side_effect = slow
        self.assertEqual(await cycle(self.h, [self.src, other]), (1, 0))
        self.assertIsNone(self.h.status(other)['last_checked'])
        self.assertEqual(await cycle(self.h, [self.src, other]), (0, 0))
        self.fetch.assert_awaited_once()

    async def test_open_tab_can_finish_without_starting_new_detail_requests(self):
        src = dict(self.src, session=True, fulltext=True)
        self.h.record(src, dict(status='verification', message='等待'), at('09:58'))
        with patch.object(self.h.sessions, 'fetch', return_value=PAGE) as observe, patch('collector.watch.enrich') as detail:
            self.assertEqual(await cycle(self.h, [src]), (0, 0))
            self.h.sessions.pending[src['name']] = SimpleNamespace(src=src)
            self.assertEqual(await cycle(self.h, [src]), (1, 0))
            observe.assert_awaited_once()
            detail.assert_not_awaited()

    async def test_manual_preview_can_include_details_even_outside_auto_window(self):
        src = dict(self.src, fulltext=True)
        with (patch('collector.trial.fetch_page', return_value=dict(PAGE)),
              patch('collector.details._GAP', 0),
              patch('collector.details.fetch_page', return_value=dict(status='ok', text='试读正文')) as article):
            result = await trial(src, self.h)
        article.assert_awaited_once()
        self.assertEqual(result['detail'], '试读正文')
        self.assertIsNone(self.h.status(src)['last_checked'])

    async def test_detail_batch_stops_if_window_closes_during_site_gap(self):
        self.now = at('09:59:59')
        src = dict(self.src, fulltext=True)

        async def gap(_):
            self.now = at('10:00')

        with (patch('collector.details.asyncio.sleep', new=gap),
              patch('collector.details.fetch_page') as article):
            self.assertEqual(await cycle(self.h, [src]), (1, 0))
        self.fetch.assert_awaited_once()
        article.assert_not_awaited()

    async def test_persistent_cli_sleeps_until_opening(self):
        self.now = at('18:29:35')
        args = arguments(['--config', str(self.path), '--out', str(self.root)])
        with patch('monitor.asyncio.sleep', side_effect=InterruptedError) as wait, self.assertRaises(InterruptedError):
            await main(args)
        wait.assert_awaited_once_with(25)
        self.fetch.assert_not_awaited()

    async def test_once_skips_all_channels_without_error_or_fake_runs(self):
        self.path.write_text(json.dumps([dict(s, **SLOTS) for s in (WEB, RSS, MAIL)]))
        args = arguments(['--config', str(self.path), '--out', str(self.root), '--once'])
        with patch('collector.watch.fetch_mail') as mail, patch('collector.watch.fetch_feed') as feed:
            self.assertEqual(await main(args), 0)
            for method in (self.fetch, mail, feed):
                method.assert_not_awaited()
        report = json.loads((self.root / 'monitor' / 'report.json').read_text(encoding='utf-8'))
        for result in report['sources']:
            self.assertEqual(result['phase'], 'scheduled')
            self.assertIsNone(result['last_checked'])
            self.assertEqual(result['next_check'], stamp(at('18:30')))
