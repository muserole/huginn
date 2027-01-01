"""Offline checks for the Linux collector and its independent backup timer."""
from configparser import ConfigParser
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest


DEPLOY = Path(__file__).resolve().parents[1] / 'deploy'
UNITS = ('huginn.service', 'huginn-backup.service', 'huginn-backup.timer')
PYTHON = '/opt/huginn/.venv/bin/python'
DATA = '/var/lib/huginn'
BACKUP = '/var/backups/huginn'


def unit(name):
    config = ConfigParser(interpolation=None)
    config.read(DEPLOY / name, encoding='utf-8')
    return config


class DeployTests(unittest.TestCase):
    def test_shared_input_and_separate_write_access(self):
        inputs = ['--config', DATA + '/sources.json', '--out', DATA + '/out']
        for name, writable, command in (
            ('huginn.service', DATA, ['/opt/huginn/manage.py', '--service', *inputs]),
            ('huginn-backup.service', BACKUP, ['/opt/huginn/backup.py', 'create', *inputs,
                                                '--dest', BACKUP, '--keep', '14']),
        ):
            with self.subTest(name=name):
                service = unit(name)['Service']
                self.assertEqual(shlex.split(service['ExecStart']), [PYTHON, *command])
                self.assertEqual(service['WorkingDirectory'], '/opt/huginn')
                self.assertEqual(service['User'], 'huginn')
                self.assertEqual(service['Group'], 'huginn')
                self.assertEqual(service['UMask'], '0077')
                self.assertEqual(service['LimitCORE'], '0')
                self.assertEqual(service['ProtectSystem'], 'strict')
                self.assertEqual(service['ReadWritePaths'], writable)
                self.assertIn('HOME=' + DATA, shlex.split(service['Environment']))
        self.assertNotIn('EnvironmentFile', unit('huginn-backup.service')['Service'])

    def test_restart_limits_shutdown_and_daily_catchup(self):
        manager = unit('huginn.service')
        self.assertEqual(manager['Unit']['StartLimitIntervalSec'], '300s')
        self.assertEqual(manager['Unit']['StartLimitBurst'], '5')
        service = manager['Service']
        self.assertIn('PLAYWRIGHT_BROWSERS_PATH=' + DATA + '/.cache/ms-playwright',
                      shlex.split(service['Environment']))
        self.assertEqual(service['Type'], 'notify')
        self.assertEqual(service['WatchdogSec'], '120s')
        self.assertEqual(service['Restart'], 'on-failure')
        self.assertEqual(service['RestartSec'], '15s')
        self.assertEqual(service['KillSignal'], 'SIGTERM')
        self.assertEqual(service['KillMode'], 'mixed')
        timer = unit('huginn-backup.timer')['Timer']
        self.assertEqual(timer['Unit'], 'huginn-backup.service')
        self.assertEqual(timer['OnCalendar'], '*-*-* 02:30:00')
        self.assertTrue(timer.getboolean('Persistent'))

    @unittest.skipUnless(shutil.which('systemd-analyze'), '需要本机 systemd-analyze')
    def test_systemd_syntax_without_installation(self):
        # A temporary user runtime also works in containers with a read-only /run.
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for name in UNITS:
                target = Path(tmp) / name
                target.write_text((DEPLOY / name).read_text(encoding='utf-8').replace(PYTHON, '/bin/true'),
                                  encoding='utf-8')
                files.append(target)
            subprocess.run(['systemd-analyze', '--user', '--man=no', 'verify', *files],
                           env=dict(os.environ, XDG_RUNTIME_DIR=tmp), check=True, timeout=15)

    @unittest.skipUnless(os.name == 'posix', '需要 POSIX shell')
    def test_installer_refuses_existing_data_before_account_creation(self):
        installer = DEPLOY / 'install-files.sh'
        subprocess.run(['sh', '-n', installer], check=True)
        # Exercise only the preflight. No account, installation or service commands.
        preflight, _ = installer.read_text(encoding='utf-8').split('\nuseradd ', 1)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'deploy').mkdir()
            path = Path(tmp) / 'existing'
            path.mkdir()
            config = path / 'sources.json'
            config.write_text('preserve', encoding='utf-8')
            code = preflight.replace('/opt/huginn', './unused').replace(DATA, './existing')
            test = subprocess.run(['sh', '-c', code, './deploy/install-files.sh'], cwd=tmp,
                                  capture_output=True)
            self.assertEqual(test.returncode, 1)
            self.assertIn(b'existing', test.stderr)
            self.assertEqual(config.read_text(encoding='utf-8'), 'preserve')
