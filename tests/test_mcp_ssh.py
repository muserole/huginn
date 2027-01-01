"""Offline checks for host aliases and server-side forced-command quoting."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from collector.mcp_ssh import ssh_config, ssh_restriction


class SSHConfigTests(unittest.TestCase):
    def test_client_cannot_select_database_or_scope(self):
        config = ssh_config('huginn-reader')['mcpServers']['huginn']
        self.assertEqual(config['command'], 'ssh')
        args = config['args']
        self.assertEqual(args[-2:], ['huginn-reader', 'huginn-mcp'])
        self.assertIn('-T', args)
        self.assertNotIn('-n', args)  # MCP requires stdin.
        for value in ('BatchMode=yes', 'StrictHostKeyChecking=yes', 'ClearAllForwardings=yes',
                      'ForwardAgent=no', 'ForwardX11=no', 'ControlPath=none', 'IdentitiesOnly=yes'):
            self.assertIn(value, args)
        self.assertFalse({'--database', '--source', '--channels'} & set(args))

    def test_unsafe_ssh_destination_rejected(self):
        for alias in ('', None, '-F', '-oProxyCommand=cmd', 'user@host', 'host:22', 'bad alias',
                      'ok\n', 'bad\x00value', 'a;b', 'a/$HOME', 'x' * 65):
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                ssh_config(alias)

    @unittest.skipUnless(os.name == 'posix' and shutil.which('ssh'), '需要本地 OpenSSH 客户端')
    def test_openssh_parses_options_without_connecting(self):
        # -G prints effective configuration only. -F isolates it from the user's files.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fixture.conf'
            path.write_text('Host reader\n  HostName 127.0.0.1\n  ForwardAgent yes\n'
                            '  ForwardX11 yes\n  StrictHostKeyChecking no\n  RequestTTY force\n')
            cfg = ssh_config('reader')['mcpServers']['huginn']
            process = subprocess.run([cfg['command'], '-G', '-F', str(path), *cfg['args']],
                                     check=True, capture_output=True, text=True, timeout=5)
        settings = dict(line.split(' ', 1) for line in process.stdout.splitlines() if ' ' in line)
        for key in ('batchmode', 'stricthostkeychecking', 'clearallforwardings'):
            self.assertIn(settings[key], ('true', 'yes'))
        for key in ('requesttty', 'forwardagent', 'forwardx11', 'tunnel', 'controlmaster'):
            self.assertIn(settings[key], ('false', 'no'))


@unittest.skipUnless(os.name == 'posix', 'SSH 强制命令仅用于 POSIX 服务器')
class SSHRestrictionTests(unittest.TestCase):
    def decode(self, *args, **kwargs):
        prefix = ssh_restriction(*args, **kwargs)
        self.assertTrue(prefix.startswith('restrict,command="'))
        self.assertTrue(prefix.endswith('"'))
        command = prefix[len('restrict,command="'):-1]
        self.assertNotIn('"', command.replace(r'\"', ''))
        return shlex.split(command.replace(r'\"', '"'))

    def test_default_public_scope_and_absolute_paths(self):
        args = self.decode('temporary-db.sqlite3')
        script = Path(__file__).resolve().parents[1] / 'ai.py'
        self.assertEqual(args, [sys.executable, str(script), 'serve', '--database',
                                str(Path('temporary-db.sqlite3').resolve()), '--channels', 'web,rss'])

    def test_special_characters_remain_data_after_both_parsers(self):
        database = Path("""测试 O'Brien "A" \\ $DB;file.sqlite3""")
        names = [r"""机构 "A", O'Brien \"$HOME; $(echo ok)""", '--channels=mail', 'a\\']
        args = self.decode(database, ('rss',), names)
        self.assertEqual(args[4], str(database.resolve()))
        self.assertEqual(args[5:7], ['--channels', 'rss'])
        self.assertEqual(args[7:], ['--source=' + name for name in names])

    def test_non_posix_and_invalid_scope_refused(self):
        with patch('collector.mcp_ssh.os.name', 'nt'), self.assertRaises(ValueError):
            ssh_restriction('data.db')
        for opts in (dict(channels=[]), dict(channels=['all']), dict(channels=['web,mail']),
                     dict(sources=['']), dict(sources='name'), dict(sources=['x' * 161])):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                ssh_restriction('data.db', **opts)
        for control in ('\x00', '\t', '\n', '\r', '\x1b', '\x7f', '\x85', '\u2028', '\u202e'):
            with self.subTest(control=control):
                with self.assertRaises(ValueError):
                    ssh_restriction('data.db', sources=['source' + control + 'name'])
                with self.assertRaises(ValueError):
                    ssh_restriction('forbidden' + control + '/../../db')
