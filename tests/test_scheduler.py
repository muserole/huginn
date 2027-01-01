"""Short controlled runs, no external requests or daemon left running."""
import asyncio
from contextlib import closing, suppress
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collector.access import origin
from collector.common import Failure
from collector.manager import Manager
from collector.scheduler import Dispatcher, sites
from collector.sessions import Sessions
from collector.watch import History, cycle, settings


def source(name, host):
    return settings([dict(name=name, url=f'https://{host}.example.org/{name}', interval_minutes=1)])[0]


def success(src):
    return dict(status='ok', method='static', links=[dict(url=src['url'] + '/1', title='报告')])


A, B, C, D = (source(k, k) for k in 'abcd')
OTHER = source('sibling', 'a')


class ScheduleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.history = self.enterContext(closing(History(self.folder / 'state', workers=2)))
        self.history.sessions = Sessions()
        self.fetch = self.enterContext(patch('collector.watch.fetch_page'))

    def test_worker_limits_and_origin_conflicts(self):
        for invalid in (0, -1, 7, 1.5, True):
            with self.assertRaises(ValueError):
                Dispatcher(invalid)
        self.assertTrue(sites(dict(A, resource_origins=['https://b.example.org'])) & sites(B))
        self.assertTrue(sites(dict(kind='mail', host='mx.example.org')) &
                        sites(dict(kind='mail', host='MX.example.org')))
        self.assertTrue(sites(dict(A, session=True)) & sites(dict(B, session=True)))

    async def test_simultaneous_completions_clear_published_activity(self):
        path = self.folder / 'sources.json'
        path.write_text(json.dumps([A, B]), encoding='utf-8')
        reports = []
        finished = asyncio.Event()

        def publish(report):
            reports.append(report)
            if len(reports) == 3:  # Initial snapshot and two completions in one loop turn.
                finished.set()

        manager = Manager(path, self.history, demo=True, publish=publish)
        task = asyncio.create_task(manager.run())
        try:
            await asyncio.wait_for(finished.wait(), 2)
            self.assertEqual([r['scheduler']['active'] for r in reports], [0, 1, 0])
            self.assertEqual(manager.state()['scheduler']['active'], 0)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def test_slow_site_never_blocks_other_sites_or_leaks_its_document(self):
        slow, third, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        running, calls = set(), []
        accesses = []

        async def visit(src, access):
            calls.append(src['name'])
            running.add(src['name'])
            accesses.append(access)
            access.document = src['url']
            if src == A:
                slow.set()
                await release.wait()
            if src == C:
                third.set()
            running.remove(src['name'])
            return success(src)

        self.fetch.side_effect = visit
        task = asyncio.create_task(cycle(self.history, [A, OTHER, B, C]))
        try:
            await asyncio.wait_for(third.wait(), 2)
            self.assertTrue(slow.is_set())
            self.assertEqual(running, {'a'})
            self.assertEqual(calls, ['a', 'b', 'c'])
        finally:
            release.set()
            result = await asyncio.wait_for(task, 3)
        self.assertEqual(result, (4, 0))
        self.assertEqual(calls[-1], 'sibling')
        self.assertEqual([a.document for a in accesses], [s['url'] for s in [A, B, C, OTHER]])
        self.assertEqual(len({id(a.paused) for a in accesses}), 4)
        self.assertIs(accesses[0].rules, accesses[-1].rules)

    async def test_one_worker_respects_oldest_due_time_after_restart(self):
        path = self.folder / 'serial'
        with closing(History(path, workers=1)) as original:
            original.record(A, success(A), 45)
            original.record(B, success(B), 10)
            original.record(C, success(C), 25)
        calls = []

        async def visit(src, access):
            calls.append(('start', src['name']))
            await asyncio.sleep(0)
            calls.append(('finish', src['name']))
            return success(src)

        self.fetch.side_effect = visit
        with closing(History(path, workers=1)) as reopened:
            self.assertEqual(await cycle(reopened, [A, B, C], clock=lambda: 120), (3, 0))
            self.assertEqual(calls, [(event, name) for name in 'bca' for event in ('start', 'finish')])
            self.assertEqual(await cycle(reopened, [A, B, C], clock=lambda: 121), (0, 0))

    async def test_site_wait_does_not_increment_attempts_or_create_an_incident(self):
        self.history.record(OTHER, success(OTHER), 5)
        self.history.remember_holds(A, {origin(A['url']): Failure('limited', '限流', 900)}, 100)
        await cycle(self.history, [OTHER], clock=lambda: 110)
        meta = self.history.status(OTHER)
        self.assertEqual((meta['last_checked'], meta['failures'], meta['next_check']), (5, 0, 1000))
        self.assertEqual(meta['site_wait'], 'limited')
        self.assertEqual(self.history.report([OTHER], 110)['failures'], [])
        self.assertEqual(await cycle(self.history, [OTHER], clock=lambda: 900), (0, 0))
        self.fetch.assert_not_awaited()
        self.fetch.return_value = success(OTHER)
        self.assertEqual(await cycle(self.history, [OTHER], clock=lambda: 1001), (1, 0))
        self.assertNotIn('site_wait', self.history.status(OTHER))

    async def test_live_edits_while_busy_pause_pending_jobs_and_cancel_cleanly(self):
        path = self.folder / 'sources.json'
        path.write_text(json.dumps([A, OTHER, B, C, D]))
        m = Manager(path, self.history)
        started = asyncio.Event()
        done = asyncio.Event()
        release = asyncio.Event()
        running = set()

        async def call(action, **options):
            return await m.dispatch(dict(action=action, version=m.catalog.version, **options))

        async def visit(src, access):
            running.add(src['name'])
            if len(running) == 2:
                started.set()
            try:
                await release.wait()
                return success(src)
            finally:
                running.remove(src['name'])
                if not running:
                    done.set()

        self.fetch.side_effect = visit
        task = asyncio.create_task(m.run())
        try:
            await call('schedule', running=True)
            await asyncio.wait_for(started.wait(), 2)
            state = m.state()
            self.assertEqual(set(state['checking_all']), {'a', 'b'})
            self.assertEqual([r['active'] for r in state['sources']], [True, False, True, False, False])
            for name in ('a', 'b'):
                with self.assertRaises(ValueError):
                    await call('remove', name=name)
            await call('batch', names=['c'], changes={'enabled': False})
            await call('schedule', running=False)
            release.set()
            await asyncio.wait_for(done.wait(), 2)
            await asyncio.sleep(0.05)
            self.assertEqual(self.fetch.await_count, 2)
            self.assertEqual(m.state()['checking_all'], [])
            started.clear()
            release.clear()
            await call('schedule', running=True)
            await asyncio.wait_for(started.wait(), 3)
            self.assertEqual(running, {'sibling', 'd'})
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self.assertFalse(running)
        self.assertFalse(m.queue.active)
        self.assertIsNone(self.history.status(OTHER)['last_checked'])

    async def test_bad_rules_do_not_cause_request_storm_or_block_unrelated_site(self):
        import httpx
        from unittest.mock import AsyncMock
        calls = []

        async def send(client, request, **options):
            calls.append(str(request.url))
            if request.url.host == 'a.example.org':
                mime, raw = 'text/html', b'<html>unavailable</html>'
            elif request.url.path == '/robots.txt':
                mime, raw = 'text/plain', b'User-agent: *\nDisallow: /b'
            else:
                mime, raw = 'text/html', b'<main><a href="/new">Report</a></main>'
            return httpx.Response(200, headers={'Content-Type': mime}, stream=httpx.ByteStream(raw))

        from collector.fetch import fetch_page
        self.fetch.side_effect = fetch_page
        with (patch('collector.access.check_destination', new=AsyncMock()),
              patch.object(httpx.AsyncClient, 'send', send)):
            for src in (A, OTHER, B, source('other', 'b')):
                await cycle(self.history, [src], clock=lambda: 100)
        self.assertEqual(calls, ['https://a.example.org/robots.txt', 'https://b.example.org/robots.txt',
                                 'https://b.example.org/robots.txt', 'https://b.example.org/other'])
        self.assertEqual(self.history.status(OTHER)['site_wait'], 'robots')
        self.assertFalse(self.history.recent_runs(OTHER))
        self.assertEqual(self.history.status(B)['status'], 'robots')
        self.assertEqual(self.history.status(source('other', 'b'))['status'], 'ok')
