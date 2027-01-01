"""Only disposable local files. Never connect to a monitored site."""
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import backup
from collector.manager import Manager
from collector.reader import Reader
from collector.sessions import Sessions
from collector.watch import History, identity


WEB = dict(name='公告', url='https://example.org/notices')
MAIL = dict(kind='mail', name='巡查邮箱', host='mail.example.org', username='user@example.org',
            secret_env='HUGINN_MAIL_TEST', rules=[dict(keyword='巡查', channel='patrol')])
PAGE = dict(status='ok', links=[dict(title='公开公告', url='https://example.org/1')])
INBOX = dict(status='ok', items=[dict(channel='patrol', external_id='a', title='巡查', text='邮件内容')],
             cursor={'uidvalidity': 1, 'uid': 7})


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dest = self.root / '备份 空格#'
        self.out = self.root / 'out'
        self.config = self.root / 'my-sources.json'
        self.config.write_text(json.dumps([WEB, MAIL]), encoding='utf-8')
        self.db = self.out / 'monitor' / 'state.sqlite3'
        self.db.parent.mkdir(parents=True)
        self.h = self.enterContext(closing(History(self.db)))
        self.h.sessions = Sessions()
        self.manager = Manager(self.config, self.h)
        self.web, self.mail = self.manager.sources
        self.h.db.execute('PRAGMA journal_mode=WAL')
        with self.h.db:
            self.h.db.execute('UPDATE manager SET running=1')
        self.h.record(self.web, PAGE, 100)
        self.h.record(self.mail, INBOX, 101)
        self.recovered = self.root / 'restored'

    def create(self, keep=14):
        return backup.create(self.config, self.out, self.dest, keep)

    def cli(self, *args):
        log, display = StringIO(), StringIO()
        with redirect_stderr(log), redirect_stdout(display):
            status = backup.main(list(map(str, args)))
        return status, display.getvalue().strip(), log.getvalue()

    def test_online_wal_snapshot_and_paused_restore(self):
        self.assertTrue(self.db.with_name(self.db.name + '-wal').is_file())
        self.db.with_name('state.sqlite3.mcp-keys.sqlite3').write_bytes(b'secret')
        (self.out / 'profiles').mkdir()
        (self.out / 'profiles' / 'Cookies').write_bytes(b'secret')
        self.h.db.execute("UPDATE documents SET title='未提交' WHERE channel='web'")
        with patch.dict(os.environ, HUGINN_MAIL_TEST='never-copy-this'):
            status, output, errors = self.cli('create', '--config', self.config, '--out', self.out,
                                              '--dest', self.dest)
        self.h.db.rollback()
        self.assertEqual((status, errors), (0, ''))
        folder = Path(output)
        self.assertEqual({p.name for p in folder.iterdir()}, backup.FILES)
        self.assertEqual((folder / backup.CONFIG).read_bytes(), self.config.read_bytes())
        for file in folder.iterdir():
            self.assertNotIn(b'never-copy-this', file.read_bytes())
            if os.name == 'posix':
                self.assertEqual(file.stat().st_mode & 0o077, 0)
        if os.name == 'posix':
            self.assertEqual(folder.stat().st_mode & 0o077, 0)
        self.h.record(self.web, dict(status='network'), 102)
        self.assertEqual(self.cli('verify', folder)[0], 0)
        restored_status, notice, _ = self.cli('restore', folder, '--dest', self.recovered)
        self.assertEqual(restored_status, 0)
        for warning in ('重置', '游标', '缓存', '修订号 0', '重建索引', '小于'):
            self.assertIn(warning, notice)
        self.assertEqual(self.cli('verify', folder)[0], 0)
        self.assertEqual(self.h.db.execute('SELECT running FROM manager').fetchone(), (1,))
        restored = self.recovered / 'out' / 'monitor' / 'state.sqlite3'
        with closing(History(restored)) as h:
            h.sessions = Sessions()
            m = Manager(self.recovered / 'sources.json', h)
            self.assertFalse(m.running)
            self.assertEqual(h.status(self.web)['status'], 'ok')
            self.assertEqual(h.recent_runs(self.web)[0]['status'], 'ok')
            self.assertEqual(h.library.cursor(identity(self.mail)), INBOX['cursor'])
            self.assertEqual(h.library.search({'q': '邮件内容'})['total'], 1)
            doc, = Reader(restored).list_updates()['items']
            self.assertEqual((doc['revision'], doc['title'], doc['source_id']),
                             (1, '公开公告', self.web['source_id']))

    def test_cli_database_without_manager_starts_paused(self):
        with self.h.db:
            self.h.db.execute('DROP TABLE manager')
        backup.restore(self.create(), self.recovered)
        with closing(History(self.recovered / 'out' / 'monitor' / backup.DATABASE)) as h:
            h.sessions = Sessions()
            self.assertFalse(Manager(self.recovered / backup.CONFIG, h).running)

    def test_missing_damaged_wrong_or_partial_backup_is_not_published(self):
        missing = self.root / 'missing'
        with self.assertRaises(backup.BackupError):
            backup.create(self.config, missing, self.dest)
        self.assertFalse(missing.exists())
        for exception in (sqlite3.OperationalError('PRIVATE'), OSError('PRIVATE')):
            with patch.object(backup, '_snapshot', side_effect=exception):
                status, out, errors = self.cli('create', '--config', self.config, '--out', self.out,
                                                '--dest', self.dest)
                self.assertEqual((status, out), (1, ''))
                self.assertNotIn('PRIVATE', errors)
                self.assertFalse(list(self.dest.iterdir()))
        missing_db = missing / 'monitor' / backup.DATABASE
        missing_db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(missing_db)) as db:
            db.execute('CREATE TABLE unrelated (id INTEGER PRIMARY KEY)')
        with self.assertRaises(backup.BackupError):
            backup.create(self.config, missing, self.dest)
        self.assertFalse(list(self.dest.iterdir()))

    def test_config_replaced_mid_backup_aborts_before_rotation(self):
        older = self.create()
        original = backup._snapshot

        def replace(source, target):
            original(source, target)
            other = self.root / 'other.json'
            other.write_bytes(self.config.read_bytes())
            other.replace(self.config)

        with patch.object(backup, '_snapshot', replace), self.assertRaises(backup.BackupError):
            self.create(1)
        self.assertEqual(list(self.dest.iterdir()), [older])
        backup.verify(older)

    def test_invalid_snapshots_are_rejected_without_touching_existing_data(self):
        folder = self.create()
        self.recovered.mkdir()
        with self.assertRaises(backup.BackupError):
            backup.restore(folder, self.recovered)
        with self.assertRaises(backup.BackupError):
            backup.restore(folder, folder / 'inside')
        for entry in (backup.CONFIG, backup.DATABASE, backup.MANIFEST):
            path = folder / entry
            raw = path.read_bytes()
            path.write_bytes(raw + b'PRIVATE')
            status, _, errors = self.cli('verify', folder)
            self.assertNotIn('PRIVATE', errors)
            self.assertEqual(status, 1)
            dest = self.root / 'new'
            self.assertEqual(self.cli('restore', folder, '--dest', dest)[0], 1)
            self.assertFalse(dest.exists())
            path.write_bytes(raw)
        manifest = folder / backup.MANIFEST
        info = json.loads(manifest.read_bytes())
        info['sha256']['../escape'] = 'a'
        manifest.write_text(json.dumps(info))
        self.assertEqual(self.cli('verify', folder)[0], 1)
        self.assertFalse((folder.parent / 'escape').exists())

    def test_bad_revision_index_fails_even_with_matching_digests(self):
        folder = self.create()
        path = folder / backup.DATABASE
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('DELETE FROM document_revisions')
        manifest = folder / backup.MANIFEST
        info = json.loads(manifest.read_bytes())
        info['sha256'][backup.DATABASE] = backup._digest(path)
        manifest.write_text(json.dumps(info))
        with self.assertRaisesRegex(backup.BackupError, '修订号'):
            backup.verify(folder)
        with self.assertRaisesRegex(backup.BackupError, '修订号'):
            backup.restore(folder, self.recovered)
        self.assertFalse(self.recovered.exists())

    def test_windows_junction_is_never_followed_by_restore_or_rotation(self):
        folder = self.create()
        normal_stat = Path.lstat

        def lstat(path):
            if path == folder:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return normal_stat(path)

        with patch.object(Path, 'lstat', lstat):
            with self.assertRaises(backup.BackupError):
                backup.restore(folder, self.recovered)
            self.create(1)
            self.assertFalse(self.recovered.exists())
        backup.verify(folder)

    def test_rotation_preserves_unrelated_files_and_extra_members(self):
        original = self.create()
        (original / 'notes').write_bytes(b'keep me')
        unrelated = self.dest / 'other-folder'
        unrelated.mkdir()
        first, second, third = (self.create(2) for _ in range(3))
        self.assertEqual(set(self.dest.iterdir()), {original, unrelated, second, third})
        self.assertFalse(first.exists())
        self.assertEqual((original / 'notes').read_bytes(), b'keep me')
        with self.assertRaises(backup.BackupError):
            self.create(0)
        backup.verify(third)

    @unittest.skipIf(os.name == 'nt', 'Symlink creation privileges vary on Windows.')
    def test_links_and_unsafe_config_are_rejected(self):
        folder = self.create()
        file = folder / backup.CONFIG
        file.unlink()
        file.symlink_to(self.config)
        with self.assertRaises(backup.BackupError):
            backup.restore(folder, self.recovered)
        self.assertFalse(self.recovered.exists())
        self.config.write_text(json.dumps([dict(WEB, url='https://example.org/?token=PRIVATE')]))
        status, _, errors = self.cli('create', '--config', self.config, '--out', self.out,
                                     '--dest', self.dest)
        self.assertEqual(status, 1)
        self.assertNotIn('PRIVATE', errors)
        self.assertEqual(list(self.dest.iterdir()), [folder])
