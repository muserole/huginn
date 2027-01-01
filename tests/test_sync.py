"""Offline recovery, scoped heartbeat and reference checks, no monitored sites."""
import json
from contextlib import closing
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import backup
from collector.manager import Manager
from collector.operations import Operations, health_check, stamp
from collector.reader import Reader
from collector.sessions import Sessions
from collector.watch import History


PUBLIC = dict(name='公开测试', url='https://example.org/news', interval_minutes=10)
RESTRICTED = dict(name='私有栏目', url='https://other.example.org/updates')
MAIL = dict(kind='mail', name='内部巡查', host='mail.example.org', username='user@example.org',
            secret_env='HUGINN_MAIL_TEST', rules=[dict(keyword='巡查', channel='patrol'),
                                                 dict(keyword='补查', channel='followup')])
SCRIPT = Path(__file__).resolve().parents[1] / 'ai.py'


def page(letter):
    return dict(status='ok', links=[dict(title=letter, url='https://example.org/' + letter)])


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.root / 'sources.json'
        self.config.write_text(json.dumps([PUBLIC, RESTRICTED, MAIL]), encoding='utf-8')
        self.folder = self.root / 'out' / 'monitor'
        self.folder.mkdir(parents=True)
        self.path = self.folder / 'state.sqlite3'
        self.h = self.enterContext(closing(History(self.path)))
        self.h.sessions = Sessions()
        self.manager = Manager(self.config, self.h)
        self.web, self.other, self.mail = self.manager.sources
        self.reader = Reader(self.path)

    def test_scoped_counts_no_names_no_hidden_failures_or_timestamps(self):
        now = time.time()
        self.h.record(self.web, page('first'), now - 80)
        self.h.record(self.other, dict(status='verification', message='sensitive'), now - 65)
        self.h.record(self.mail, dict(status='network', message='sensitive'), now)
        self.manager.sources.append(dict(self.other, enabled=False))
        with Operations(self.folder, False) as ops:
            ops.pulse(self.manager)
            self.assertEqual(self.reader.get_status()['state'], 'paused')
            self.manager.running = True
            ops.pulse(self.manager)
            self.assertEqual(health_check(self.folder, False)[1]['enabled'], 3)
            result = self.reader.get_status()
            self.assertEqual(result['state'], 'degraded')
            self.assertEqual(result['coverage']['verification'], 1)
            self.assertEqual(result['coverage']['last_check'], stamp(now - 65))
            self.assertEqual(result['coverage']['enabled'], 2)
            restricted = Reader(self.path, sources=[self.web['name']]).get_status()
            self.assertEqual(restricted['state'], 'ok')
            self.assertEqual(restricted['coverage']['last_check'], stamp(now - 80))
            self.assertEqual(restricted['coverage']['failed'], 0)
            self.assertEqual(restricted['coverage']['verification'], 0)
            missing = Reader(self.path, sources=[self.web['name'], 'prior name']).get_status()
            self.assertEqual(missing['state'], 'degraded')
            self.assertEqual(missing['coverage']['unmatched'], 1)
            self.assertEqual(Reader(self.path, ('mail',)).get_status()['state'], 'idle')
            mail = Reader(self.path, ('followup', 'patrol')).get_status()
            self.assertEqual(mail['coverage']['enabled'], 1)
            self.assertEqual(mail['coverage']['failed'], 1)
            for content in [result, restricted, mail, (self.folder / 'health.json').read_text()]:
                for hidden in ['sensitive', 'example.org', 'HUGINN_MAIL_TEST', *[s['name'] for s in self.manager.sources]]:
                    self.assertNotIn(hidden, str(content))
        stopped = self.reader.get_status()
        self.assertEqual((stopped['state'], stopped['coverage']), ('stopped', None))

    def test_missing_stale_malformed_or_other_heartbeat_is_never_ok(self):
        token = self.reader.get_status()['sync_id']
        self.assertEqual(self.reader.get_status()['state'], 'unknown')
        self.manager.running = True
        self.h.record(self.web, page('first'), time.time())
        self.manager.sources = [self.web]
        with Operations(self.folder, False) as ops:
            ops.pulse(self.manager)
            status = self.reader.get_status(sync_id=token)
            self.assertEqual(status['state'], 'ok')
            path = self.folder / 'health.json'
            data = json.loads(path.read_bytes())
            for edits, expected in [(dict(history='wrong'), 'unknown'), (dict(rows=[]), 'unknown'),
                                    (dict(rows=[[]]), 'unknown'),
                                    (dict(generated_at=stamp(time.time() - 200)), 'stale')]:
                path.write_text(json.dumps(dict(data, **edits)))
                result = self.reader.get_status()
                self.assertEqual((result['state'], result['coverage']), (expected, None))
                self.assertEqual(result['sync_id'], token)
                self.assertTrue(self.reader.list_updates(sync_id=token)['items'])

    def test_demo_heartbeat_is_scoped_and_never_confirms_production_health(self):
        folder = self.root / 'console-demo'
        folder.mkdir()
        path = folder / 'state.sqlite3'
        with closing(History(path)) as history, Operations(folder, True) as ops:
            history.sessions = Sessions()
            manager = Manager(self.config, history, demo=True)
            ops.pulse(manager)
            status = Reader(path).get_status()
            self.assertTrue(status['demo'])
            self.assertEqual(status['state'], 'pending')
            self.assertEqual(health_check(folder, True)[0], 2)
            self.assertEqual(health_check(folder, False)[0], 2)

    def test_scheduled_rest_is_visible_and_not_late(self):
        now = 1704067200  # 00:00 UTC
        self.manager.running = True
        self.manager.sources = [dict(self.web, monitor_windows=['10:00-12:00'], monitor_timezone='UTC')]
        self.h.record(self.web, page('first'), now - 3600)
        with patch('collector.operations.time.time', return_value=now), Operations(self.folder, False) as ops:
            ops.pulse(self.manager)
            result = self.reader.get_status()
            self.assertEqual(result['state'], 'ok')
            self.assertEqual(result['coverage']['outside_window'], 1)
            self.assertEqual(result['coverage']['overdue'], 0)

    def test_library_grant_and_cli_use_the_same_token(self):
        self.h.record(self.web, page('first'), 1)
        sync = self.reader.get_status()['sync_id']
        self.assertEqual(len(sync), 32)
        with closing(History(self.path)):
            self.assertEqual(Reader(self.path, ('rss', 'web')).get_status()['sync_id'], sync)
        reader = Reader(self.path, sources=[self.web['name']])
        for lookup in (reader.get_status, reader.search_documents, reader.list_updates, reader.recent):
            with self.assertRaisesRegex(ValueError, 'sync_id'):
                lookup(sync_id=sync)
        args = [sys.executable, str(SCRIPT)]
        path = ['--database', str(self.path)]
        status = json.loads(subprocess.check_output([*args, 'status', *path]))
        self.assertEqual(status['sync_id'], sync)
        cmd = [*args, 'export', *path, '--after-revision', '0', '--sync-id']
        self.assertEqual(json.loads(subprocess.check_output(cmd + [sync]))['items'][0]['title'], 'first')
        self.assertNotEqual(subprocess.run(cmd + ['stale'], capture_output=True).returncode, 0)

    def test_restore_reuses_revision_but_rejects_old_cursors_and_references(self):
        self.h.record(self.web, page('first'), 1)
        snapshot = backup.create(self.config, self.root / 'out', self.root / 'snapshots')
        self.h.record(self.web, page('second'), 2)
        old_token = self.reader.get_status()['sync_id']
        second = self.reader.list_updates()['items'][1]
        dest = self.root / 'restored'
        backup.restore(snapshot, dest)
        path = dest / 'out' / 'monitor' / 'state.sqlite3'
        with closing(History(path)) as h:
            h.record(self.web, page('third'), 3)
        active = Reader(path)
        new_token = active.get_status()['sync_id']
        self.assertNotEqual(new_token, old_token)
        for sync in (None, old_token):
            with self.assertRaisesRegex(ValueError, 'sync_id'):
                active.list_updates(after_revision=second['revision'], sync_id=sync)
            with self.assertRaisesRegex(ValueError, 'sync_id'):
                active.list_updates(through_revision=second['revision'], sync_id=sync)
            with self.assertRaisesRegex(ValueError, 'sync_id'):
                active.get_document(second['id'], revision=second['revision'], sync_id=sync)
            with self.assertRaisesRegex(ValueError, 'sync_id'):
                active.search_documents(before_revision=second['revision'], sync_id=sync)
        with self.assertRaisesRegex(ValueError, 'sync_id'):
            active.list_updates(sync_id=old_token)
        first = active.list_updates(sync_id=new_token, limit=1)
        rest = active.list_updates(first['next_after_revision'], first['through_revision'], sync_id=new_token)
        third, = rest['items']
        self.assertEqual(third['reference'], second['reference'])
        self.assertEqual(active.get_document(third['id'], revision=third['revision'], sync_id=new_token)['title'],
                         'third')
        backup.verify(snapshot)

    def test_legacy_backup_is_also_protected_immediately_after_restore(self):
        with self.h.db:
            self.h.db.execute('DROP TABLE library_history')
        self.assertIsNone(self.reader.get_status()['sync_id'])
        snapshot = backup.create(self.config, self.root / 'out', self.root / 'snapshots')
        dest = self.root / 'recovered'
        backup.restore(snapshot, dest)
        path = dest / 'out' / 'monitor' / 'state.sqlite3'
        self.assertTrue(Reader(path).get_status()['sync_id'])
        with self.assertRaisesRegex(ValueError, 'sync_id'):
            Reader(path).list_updates(1)
