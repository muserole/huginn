"""Exercise the real manager, catalog and scheduler with no external traffic."""
import asyncio
import json
import tempfile
import time
import unittest
from contextlib import closing, contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

import manage
from collector.manager import Manager
from collector.sessions import Sessions
from collector.watch import History
from monitor import exclusive

A = dict(name='经济展望', url='https://macro.example.org/research', interval_minutes=60)
B = dict(name='工作论文', url='https://finance.example.org/papers', interval_minutes=15)


def page(*titles):
    return dict(status='ok', method='static',
                links=[dict(title=t, url='https://macro.example.org/' + t) for t in titles])


class ManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.root / 'sources.json'
        self.config.write_text(json.dumps([A]), encoding='utf-8')
        self.monitor = self.root / 'monitor'
        self.monitor.mkdir()
        self.fetch = self.enterContext(patch('collector.watch.fetch_page', return_value=page('A', 'B')))
        self.preview = self.enterContext(patch('collector.trial.fetch_page', return_value=page('trial')))
        self.browser = self.enterContext(patch.object(Sessions, 'fetch', return_value=page('session')))
        self.notifications = []
        self.open_manager()

    def open_manager(self):
        if hasattr(self, 'history'):
            self.history.close()
        self.history = self.enterContext(closing(History(self.monitor / 'state.sqlite3')))
        self.history.sessions = Sessions()
        self.manager = Manager(self.config, self.history, notify=self.notifications.append)

    async def call(self, action, **data):
        data.setdefault('version', self.manager.catalog.version)
        return await self.manager.dispatch(dict(data, action=action))

    async def test_publication_and_library_times_do_not_advance_on_checks(self):
        src, = self.manager.sources
        result = page('featured', 'newer', 'undated')
        result['links'][0]['published'] = '2026-01-10'
        result['links'][1]['published'] = '2026-06-27'
        self.history.record(src, result, 100)
        first, = self.manager.state()['sources']
        self.assertEqual(first['latest_published'], '2026-06-27')
        self.assertTrue(first['library_updated'])
        self.history.record(src, result, 200)
        self.history.record(src, dict(status='timeout'), 300)
        later, = self.manager.state()['sources']
        self.assertNotEqual(first['last_checked'], later['last_checked'])
        for key in ('latest_published', 'library_updated'):
            self.assertEqual(first[key], later[key])
        self.open_manager()
        result['links'][2]['published'] = '2026-07-03'
        self.history.record(src, result, 400)
        current, = self.manager.state()['sources']
        self.assertEqual(current['latest_published'], '2026-07-03')
        self.assertNotEqual(first['library_updated'], current['library_updated'])

    async def test_add_edit_batch_and_remove_with_stale_view(self):
        initial = await self.call('state')
        self.assertFalse(initial['running'])
        added = await self.call('save', source=B)
        self.assertEqual([s['name'] for s in added['sources']], [A['name'], B['name']])
        self.assertNotEqual(initial['version'], added['version'])
        with self.assertRaises(ValueError):
            await self.call('remove', name=A['name'], version=initial['version'])
        renamed = dict(B, name='专题论文', category='金融')
        edited = await self.call('save', original=B['name'], source=renamed)
        self.assertEqual(edited['sources'][1]['category'], '金融')
        names = [A['name'], renamed['name']]
        disabled = await self.call('batch', names=names, changes={'enabled': False})
        self.assertTrue(all(s['status'] == 'disabled' for s in disabled['sources']))
        await self.call('schedule', running=True)
        self.assertFalse(await self.manager.step())
        self.fetch.assert_not_awaited()
        removed = await self.call('remove', name=renamed['name'])
        self.assertEqual(len(removed['sources']), 1)
        self.open_manager()
        self.assertEqual((await self.call('state'))['sources'], removed['sources'])

    async def test_frequency_change_and_schedule_survive_restart_with_baseline(self):
        # The old snapshot is due at one minute but not at one hour.
        self.history.record(self.manager.sources[0], page('A'), time.time() - 120)
        self.assertFalse(await self.manager.step())
        await self.call('schedule', running=True)
        self.assertFalse(await self.manager.step())
        await self.call('batch', names=[A['name']], changes={'interval_minutes': 1})
        paused = await self.call('schedule', running=False)
        self.assertIsNone(paused['sources'][0]['next_check'])
        self.open_manager()
        self.assertFalse(self.manager.running)
        self.assertFalse(await self.manager.step())
        self.fetch.assert_not_awaited()
        await self.call('schedule', running=True)
        self.open_manager()
        self.assertTrue(self.manager.running)
        self.assertEqual(self.manager.sources[0]['interval_minutes'], 1)
        self.assertTrue(await self.manager.step())
        self.assertFalse(await self.manager.step())
        self.fetch.assert_awaited_once()
        self.assertEqual([(e['kind'], e['title']) for e in self.notifications], [('added', 'B')])
        meta = self.history.status(self.manager.sources[0])
        self.assertEqual(meta['next_check'], meta['last_checked'] + 60)
        self.open_manager()
        self.assertEqual((await self.call('state'))['total_events'], 1)

    async def test_edit_lock_only_for_active_source(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def waiting(src, access):
            entered.set()
            await release.wait()
            return page('A')

        self.fetch.side_effect = waiting
        await self.call('schedule', running=True)
        task = asyncio.create_task(self.manager.step())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertEqual((await self.call('state'))['checking'], A['name'])
            with self.assertRaises(ValueError):
                await self.call('remove', name=A['name'])
            with self.assertRaises(ValueError):
                await self.call('batch', names=[A['name']], changes={'enabled': False})
            await self.call('save', source=B)
            await self.call('schedule', running=False)
        finally:
            release.set()
            await task
        self.assertIsNone(self.manager.active)
        self.assertEqual((await self.call('state'))['sources'][0]['status'], 'ok')
        self.assertFalse(await self.manager.step())
        self.fetch.assert_awaited_once()

    async def test_trial_has_no_effect_on_configuration_history_or_next_check(self):
        src = self.manager.sources[0]
        self.history.record(src, page('A'), 100)
        self.history.record(src, page('A', 'B'), 200)
        before = await self.call('state')
        meta = self.history.status(src)
        job = (await self.call('test', source=A))['job']
        self.assertEqual(await self.call('result', job=job), {'done': False})
        with self.assertRaises(ValueError):
            await self.call('test', source=B)
        with self.assertRaises(ValueError):
            await self.call('result', job='missing')
        self.assertTrue(await self.manager.step())
        result = await self.call('result', job=job)
        self.assertTrue(result['done'])
        self.assertEqual(result['result']['sample'][0]['title'], 'trial')
        self.preview.assert_awaited_once()
        self.fetch.assert_not_awaited()
        self.assertEqual(self.history.status(src), meta)
        after = await self.call('state')
        for field in ('version', 'events', 'total_events', 'sources', 'running'):
            self.assertEqual(after[field], before[field])
        self.assertFalse(self.notifications)
        changes = self.history.record(src, page('A', 'B', 'trial'), 300)
        self.assertEqual([e['title'] for e in changes], ['trial'])

    async def test_verification_owns_source_and_sibling_origin(self):
        pending = self.history.sessions.pending
        pending[A['name']] = SimpleNamespace(src=A)
        for source in (A, dict(A, name='其他栏目', url=A['url'] + '/other')):
            with self.assertRaises(ValueError):
                await self.call('test', source=source)
        with self.assertRaises(ValueError):
            await self.call('remove', name=A['name'])
        await self.call('test', source=B)
        self.assertTrue(await self.manager.step())
        self.preview.assert_awaited_once()
        self.browser.assert_not_awaited()

    async def test_service_lock_and_separate_offline_demo(self):
        args = SimpleNamespace(out=self.root, config=self.config, port=0, demo=False)
        original = self.config.read_bytes()
        demo = self.root / 'console-demo'
        self.history.record(self.manager.sources[0], page('live'), 100)
        # Capture the real ephemeral loopback listener without opening a browser.
        ports = []
        serve = manage.serve

        @contextmanager
        def start(port, loop, dispatch):
            with serve(port, loop, dispatch) as server:
                ports.append(server.server_port)
                yield server

        async def exercise(manager):
            self.assertTrue(manager.demo)
            base = f'http://127.0.0.1:{ports[0]}'
            async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=3) as client:
                token = (await client.get('/')).text
                headers = {'Origin': base, 'X-WebGrab': token}
                response = await client.post('/api', json={'action': 'state'}, headers=headers)
                self.assertEqual(response.status_code, 200)
                state = response.json()
                self.assertTrue(state['demo'])
                self.assertGreater(len(state['sources']), 10)
                response = await client.post('/api', headers=headers,
                                             json=dict(action='save', source=B, version=state['version']))
                self.assertEqual(response.status_code, 200)
            job = (await manager.dispatch(dict(action='test', source=B)))['job']
            await manager.step()
            result = await manager.dispatch(dict(action='result', job=job))
            self.assertEqual(result['result']['method'], 'demo')
            self.assertEqual(result['result']['status'], 'ok')
            self.assertTrue(await manager.step())
            manager.snapshot()

        (self.root / 'console.html').write_text('__WEBGRAB_TOKEN__', encoding='utf-8')
        with (exclusive(self.monitor), patch('collector.localweb._STATIC', self.root),
              patch.object(Manager, 'run', exercise), patch.object(manage, 'serve', start),
              redirect_stderr(StringIO())):
            with self.assertRaises(ValueError):
                await manage.main(args)
            self.assertFalse(ports)
            args.demo = True
            await manage.main(args)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertFalse((self.monitor / 'report.json').exists())
        self.assertTrue((demo / 'state.sqlite3').exists())
        self.assertTrue(json.loads((demo / 'report.json').read_text(encoding='utf-8'))['demo'])
        self.assertEqual(json.loads((demo / 'sources.json').read_text(encoding='utf-8'))[-1]['name'], B['name'])
        self.assertEqual(self.history.status(self.manager.sources[0])['sample'][0]['title'], 'live')
        self.fetch.assert_not_awaited()
        self.preview.assert_not_awaited()
        self.browser.assert_not_awaited()

    async def test_verify_after_trial_hold_and_restart(self):
        from collector.access import origin
        from collector.common import Failure
        await self.call('save', source=dict(A, session=False), original=A['name'])
        key = origin(A['url'])
        self.history.remember_holds(A, {key: Failure('limited', '限流', 900)}, time.time())
        with self.assertRaises(ValueError):
            await self.call('verify', name=A['name'])
        self.assertFalse(self.manager.sources[0]['session'])
        self.history.remember_holds(A, {key: Failure('blocked', '人工验证', pause=True)}, time.time())
        await self.call('verify', name=A['name'])
        self.assertIsNone(self.history.hold(key, time.time()))
        self.assertTrue(await self.manager.step())
        self.browser.assert_awaited_once()
        self.assertFalse(self.manager.running)
        self.open_manager()
        self.assertTrue(self.manager.sources[0]['session'])
        self.assertEqual(self.history.status(self.manager.sources[0])['status'], 'ok')

    async def test_recovery_uses_original_mode_and_when_enabled(self):
        self.history.record(self.manager.sources[0], dict(status='blocked'), 200)
        await self.call('resume', name=A['name'])
        self.assertFalse(await self.manager.step())
        await self.call('schedule', running=True)
        self.assertTrue(await self.manager.step())
        self.fetch.assert_awaited_once()
        self.browser.assert_not_awaited()
