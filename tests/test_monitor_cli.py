"""Exercise session opt-in, recovery, and restart through the real CLI."""
import json
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from collector.watch import History, settings
from monitor import arguments, main, notify


class EventOutputTests(unittest.TestCase):
    def test_json_lines_round_trip_on_narrow_stdout(self):
        event = dict(title='货币政策 🌐', message='一行\n二行')
        with TextIOWrapper(BytesIO(), encoding='cp1252') as stream, redirect_stdout(stream):
            notify(event)
            self.assertEqual([json.loads(line) for line in stream.buffer.getvalue().splitlines()], [event])

    def test_closed_consumer_does_not_stop_monitoring(self):
        for method in ('write', 'flush'):
            stream = Mock()
            getattr(stream, method).side_effect = BrokenPipeError
            with self.subTest(method=method), redirect_stdout(stream):
                notify(dict(title='报告'))


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / 'monitor'
        self.folder.mkdir()
        self.src, = settings([dict(url='https://research.example.net/list', name='报告')])
        self.config = self.root / 'sources.json'
        self.config.write_text(json.dumps([self.src]), encoding='utf-8')
        self.links = [dict(title='Paper', url=self.src['url'] + '/1'),
                      dict(title='New article', url=self.src['url'] + '/2')]
        with closing(History(self.folder / 'state.sqlite3')) as h:
            h.record(self.src, dict(status='ok', links=self.links[:1]), 100)
            h.record(self.src, dict(status='blocked', message='验证'), 200)
        self.enterContext(patch('httpx.AsyncClient.send', side_effect=AssertionError('network')))
        self.enterContext(patch('monitor.notify'))
        self.enterContext(redirect_stderr(StringIO()))

    async def invoke(self, *flags):
        status = await main(arguments(['--config', str(self.config), '--out', str(self.root), '--once', *flags]))
        report = json.loads((self.folder / 'report.json').read_text(encoding='utf-8'))
        return status, report

    async def test_checks_and_runs_use_manager_config_validation(self):
        self.enterContext(patch('monitor.cycle', side_effect=AssertionError('invalid config must not run')))
        flags = ['--config', str(self.config), '--out', str(self.root)]
        self.assertEqual(await main(arguments([*flags, '--check'])), 0)
        for raw, reason in [
            ('[{"name":"a","name":"b","url":"https://example.org/"}]', '重复字段'),
            (json.dumps([dict(self.src, name='x' * 161)]), '160'),
        ]:
            self.config.write_text(raw, encoding='utf-8')
            for mode in ('--check', '--once'):
                with self.subTest(mode=mode, reason=reason), self.assertRaisesRegex(ValueError, reason):
                    await main(arguments([*flags, mode]))

    async def test_cli_switch_and_persistence(self):
        with patch('monitor.Sessions.fetch', return_value=dict(status='ok', links=self.links)) as fetch:
            status, report = await self.invoke('--verify', '报告')
            self.assertEqual(status, 0)
            self.assertTrue(fetch.await_args.args[0]['session'])
            self.assertEqual([e['kind'] for e in report['events']], ['added', 'recovered', 'unavailable'])
            self.assertEqual(report['events'][0]['title'], 'New article')
            status, report = await self.invoke()
            self.assertTrue(report['sources'][0]['session'])
            self.assertEqual(status, 0)
            fetch.assert_awaited_once()

    async def test_prompt_is_published_before_unrelated_page_finishes(self):
        other = dict(name='其他机构', url='https://other.example.org/news')
        sibling = dict(name='同源栏目', url='https://research.example.net/papers')
        self.config.write_text(json.dumps([other, sibling, self.src]), encoding='utf-8')
        calls = []
        seen = []

        async def visit(pool, src, access):
            if src['name'] not in pool.pending:
                pool.pending[src['name']] = SimpleNamespace(src=src)
                return dict(status='verification', message='需要验证')
            pool.pending.pop(src['name'])
            return dict(status='ok', links=self.links)

        async def ordinary(src, access):
            calls.append(src['name'])
            report = json.loads((self.folder / 'report.json').read_text(encoding='utf-8'))
            seen.append(report['sources'][-1]['status'])
            return dict(status='ok', links=self.links)

        with patch('monitor.Sessions.fetch', visit), patch('collector.watch.fetch_page', ordinary):
            status, report = await self.invoke('--verify', '报告')
        self.assertEqual(seen[0], 'verification')
        self.assertEqual(calls, ['其他机构', '同源栏目'])
        self.assertEqual(status, 0)
        self.assertEqual([r['status'] for r in report['sources']], ['ok'] * 3)
        self.assertEqual(sum(e['kind'] == 'verification' for e in report['events']), 1)

    async def test_legacy_inbox_is_ignored(self):
        inbox = self.folder / 'inbox'
        inbox.mkdir()
        path = inbox / 'webgrab-12345.json'
        path.write_text('{}')
        status, report = await self.invoke()
        self.assertEqual(status, 1)
        self.assertEqual(report['sources'][0]['status'], 'blocked')
        self.assertEqual(report['sources'][0]['count'], 1)
        self.assertTrue(path.is_file())
        self.assertNotIn('补录', (self.folder / 'monitor.html').read_text(encoding='utf-8'))
        for flag in ['--manual', '--import-json']:
            with self.assertRaises(SystemExit):
                arguments([flag, 'x'])

    async def test_unknown_name(self):
        with self.assertRaisesRegex(ValueError, '未找到'):
            await self.invoke('--verify', '未知信源')
