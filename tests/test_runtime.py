"""Only synthetic observations. Operator state never includes raw emails or responses."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from collector.access import origin
from collector.common import Failure
from collector.manager import Manager
from collector.sessions import Sessions
from collector.watch import History, cycle, identity, settings, stamp


SITE, MAIL = settings([
    dict(name='研究', url='https://reports.example.org/', interval_minutes=1),
    dict(name='邮箱', kind='mail', host='mail.example.org', username='user@example.org',
         secret_env='HUGINN_MAIL_EXAMPLE', rules=[dict(keyword='巡查', channel='patrol')])
])


def page(n):
    return dict(method='static', status='ok', links=[dict(url=SITE['url'] + str(n), title=f'报告 {n}')])


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.root / 'sources.json'
        self.config.write_text(json.dumps([SITE, MAIL]))
        self.db = self.root / 'state.sqlite3'
        self.h = self.enterContext(closing(History(self.db)))
        self.h.sessions = Sessions()

    async def test_recent_runs_capped_atomic_and_separate_from_events(self):
        for i in range(25):
            self.h.record(SITE, dict(page(1), duration_ms=i), i)
        self.assertEqual(self.h.report([SITE], 25)['total_events'], 0)
        self.h.db.execute("""CREATE TEMP TRIGGER stop_event BEFORE INSERT ON events
              BEGIN SELECT RAISE(ABORT, 'injected error'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.h.record(SITE, page(2), 30)
        with closing(History(self.db)) as reopened:
            reopened.sessions = Sessions()
            manager = Manager(self.config, reopened)
            runs = await manager.dispatch(dict(action='runs', name=SITE['name']))
            self.assertEqual(len(runs['items']), 20)
            self.assertEqual(runs['items'][-1]['at'], stamp(5))
            self.assertEqual(runs['items'][0], dict(at=stamp(24), method='static', status='ok',
                             duration_ms=24, count=1, changes=0, partial=False))
            self.assertEqual(reopened.library.search({})['total'], 1)
            with self.assertRaises(ValueError):
                await manager.dispatch(dict(action='runs', name='不存在'))

    def test_phase_separate_from_last_success_even_with_bad_details(self):
        h = self.h
        h.record(SITE, dict(page(1), details=[dict(status='timeout', url=SITE['url']+'1')]), 10)
        result = h.report([SITE], 30)
        self.assertEqual(result['scheduler']['phases'], {'scheduled': 1})
        self.assertTrue(result['sources'][0]['partial'])
        self.assertTrue(h.recent_runs(SITE)[0]['partial'])
        self.assertEqual(h.report([SITE], 71)['sources'][0]['phase'], 'queued')
        h.record(SITE, dict(status='network', method='browser'), 72)
        result = h.report([SITE], 73)
        self.assertEqual(result['sources'][0]['phase'], 'backoff')
        self.assertIsNone(h.recent_runs(SITE)[0]['count'])
        self.assertEqual(result['sources'][0]['count'], 1)
        self.assertFalse(result['sources'][0]['partial'])
        self.assertEqual(h.report([SITE], 73, running=False)['sources'][0]['phase'], 'paused')
        self.assertEqual(h.report([SITE], 73, checking=['研究'])['sources'][0]['phase'], 'running')
        self.assertEqual(h.report([dict(SITE, enabled=False)], 73)['sources'][0]['phase'], 'disabled')

    async def test_failed_mail_normalization_rolls_back_without_leaking_or_blocking_web(self):
        item = dict(channel='patrol', title='PRIVATE 机密邮件', text='PRIVATE 正文', external_id='original')
        batch = dict(status='ok', items=[item, dict(item, channel='web')], cursor={'uid': 1})
        with patch('collector.watch.fetch_mail', return_value=batch), patch('collector.watch.fetch_page', return_value=page(1)):
            self.assertEqual(await cycle(self.h, [MAIL, SITE]), (2, 1))
        self.assertIsNone(self.h.library.cursor(identity(MAIL)))
        self.assertEqual(self.h.library.search({})['total'], 1)
        self.assertEqual(self.h.status(MAIL)['status'], 'error')
        self.h.record(MAIL, dict(status='ok', items=[item], cursor={'uid': 1}), 2000)
        self.assertNotIn('PRIVATE', str(self.h.recent_runs(MAIL)))
        self.assertNotIn('PRIVATE', str(self.h.report([MAIL], 2010)))
        self.assertEqual([r['status'] for r in self.h.recent_runs(MAIL)], ['ok', 'error'])

    async def test_invalid_external_id_is_isolated_before_sqlite_binding(self):
        item = dict(channel='patrol', title='研究', external_id='valid')
        for n, invalid in enumerate((['unexpected'], {}, '  ', 'a\x00b'), 1):
            with self.subTest(invalid=invalid):
                batch = dict(status='ok', items=[item, dict(item, external_id=invalid)], cursor={'uid': n})
                with patch('collector.watch.fetch_mail', return_value=batch):
                    result = await cycle(self.h, [MAIL], clock=lambda: 100000 * n)
                self.assertEqual(result, (1, 1))
                self.assertEqual(self.h.library.search({})['total'], 0)
                self.assertIsNone(self.h.library.cursor(identity(MAIL)))

    async def test_manual_release_for_block_from_preview_without_a_phantom_failure(self):
        self.h.remember_holds(SITE, {origin(SITE['url']): Failure('blocked', '验证', pause=True)}, 12)
        with patch('collector.watch.fetch_page', return_value=page(1)) as fetch:
            await cycle(self.h, [SITE], clock=lambda: 20)
            data = self.h.report([SITE], 21)
            self.assertEqual(data['sources'][0]['phase'], 'site_wait')
            self.assertFalse(data['failures'])
            self.assertFalse(self.h.recent_runs(SITE))
            fetch.assert_not_called()
            self.h.resume(SITE)
            self.assertEqual(await cycle(self.h, [SITE], clock=lambda: 23), (1, 0))
            self.assertEqual(self.h.report([SITE], 24)['sources'][0]['phase'], 'scheduled')
