"""Directory policy tests use only temporary folders and synthetic origins."""
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collector.common import Failure
from collector.profiles import profile_path


PAGE = 'https://bank.example.org/publications'


class ProfileTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.home = Path(area.name).resolve()
        self.root = self.home / 'private-fixture'

    def rejected(self, url=PAGE, **options):
        with self.assertRaises(Failure) as error:
            profile_path(url, **options)
        self.assertEqual(error.exception.kind, 'browser')
        self.assertNotIn(self.home.name, str(error.exception))
        self.assertNotIn(url, str(error.exception))

    def test_platform_defaults_under_temporary_home(self):
        local = self.home / 'AppData' / 'Local'
        platforms = [('linux', self.home / '.local' / 'share'),
                     ('darwin', self.home / 'Library' / 'Application Support'),
                     ('win32', local)]
        for platform, base in platforms:
            with (self.subTest(platform=platform), patch('sys.platform', platform),
                  patch.object(Path, 'home', return_value=self.home),
                  patch.dict(os.environ, {'LOCALAPPDATA': str(local)})):
                folder = profile_path(PAGE)
                self.assertEqual(folder.parent, base / 'WebGrab' / 'profiles')
                self.assertTrue(folder.is_dir())
                self.assertFalse(list(folder.iterdir()))
        with patch('sys.platform', 'win32'), patch.dict(os.environ, {'LOCALAPPDATA': ''}):
            self.rejected()

    def test_origin_isolation_and_reuse(self):
        path = profile_path(PAGE, root=self.root)
        self.assertEqual(path.parent, self.root / 'WebGrab' / 'profiles')
        self.assertNotIn('bank', path.name)
        marker = path / 'fixture'
        marker.write_text('intact')
        same = profile_path('https://BANK.example.org:443/other?lang=en#section', root=self.root)
        self.assertEqual(same, path)
        self.assertEqual(marker.read_text(), 'intact')
        sibling = profile_path('https://other.example.org/', root=self.root)
        loop1 = profile_path('http://127.0.0.1:8010/page', root=self.root)
        loop2 = profile_path('http://127.0.0.1:8011/page', root=self.root)
        self.assertEqual(len({path, sibling, loop1, loop2}), 4)

    def test_invalid_origin_or_root(self):
        for url in ('http://bank.example.org', 'http://localhost:8000',
                    'https://alice@bank.example.org', 'file:///home/fake',
                    'https://bank.example.org/?token=hidden', 'http://127.0.0.1:0'):
            self.rejected(url, root=self.root)
        with patch('collector.profiles._data_home', return_value=self.home):
            self.rejected('http://127.0.0.1:4321')
        self.rejected(root=Path('relative'))
        self.rejected(root=self.root / '..' / 'other')
        self.assertFalse(self.root.exists())

    def test_file_instead_of_directory(self):
        self.root.write_text('untouched')
        self.rejected(root=self.root)
        self.assertEqual(self.root.read_text(), 'untouched')

    @unittest.skipIf(os.name == 'nt', 'symlink creation requires Windows privileges')
    def test_symlink_ancestor_and_leaf_are_not_followed(self):
        other = self.home / 'outside'
        other.mkdir(mode=0o700)
        self.root.symlink_to(other, target_is_directory=True)
        self.rejected(root=self.root / 'nested')
        self.root.unlink()
        path = profile_path(PAGE, root=self.root)
        path.rmdir()
        path.symlink_to(other, target_is_directory=True)
        self.rejected(root=self.root)
        self.assertFalse(list(other.iterdir()))

    @unittest.skipIf(os.name == 'nt', 'POSIX directories use ownership and mode')
    def test_permissions_are_private_and_never_repaired_in_place(self):
        path = profile_path(PAGE, root=self.root)
        for part in (self.root, path.parent.parent, path.parent, path):
            with self.subTest(directory=part):
                self.assertEqual(stat.S_IMODE(part.stat().st_mode), 0o700)
                part.chmod(0o755)
                self.rejected(root=self.root)
                self.assertEqual(stat.S_IMODE(part.stat().st_mode), 0o755)
                part.chmod(0o700)
        with patch('os.geteuid', return_value=os.geteuid() + 1):
            self.rejected(root=self.root)
