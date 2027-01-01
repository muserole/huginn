"""Catalog edits exercise local temporary files only."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from collector.catalog import Catalog, MAX_BYTES, MAX_SOURCES


FIRST = dict(name='公开研究 · 新闻', url='https://example.org/index',
             selector='main article', resource_origins=['https://cdn.example.org'],
             wait_for='article', track='links', min_links=3, link_contains='/papers/',
             session=True, category='宏观经济', institution='研究所')
OTHER = dict(name='最新政策', url='https://example.org/policy', track='text')


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'sources.json'
        self.backup = self.path.with_name('sources.json.bak')
        self.path.write_text(json.dumps([FIRST, OTHER], ensure_ascii=False), encoding='utf-8-sig')
        self.cat = Catalog(self.path)

    def unchanged(self, action):
        before = self.path.read_bytes(), self.cat.rows, self.cat.version
        with self.assertRaises(ValueError):
            action()
        self.assertEqual(before, (self.path.read_bytes(), self.cat.rows, self.cat.version))

    def test_add_edit_delete_and_backup(self):
        previous = self.path.read_bytes()
        added = dict(name='  公开研究  ', url='https://example.org/news', more='#more')
        self.cat.save(added, None, self.cat.version)
        self.assertEqual(previous, self.backup.read_bytes())
        self.assertEqual(len(self.cat.rows), 3)
        created = self.cat.get('公开研究')
        self.assertRegex(created.pop('source_id'), r'^src_[0-9a-f]{24}$')
        self.assertEqual(created, dict(added, name='公开研究', track='links',
                                                   interval_minutes=30, max_clicks=1))
        self.assertTrue(self.cat.get('公开研究').get('enabled', True))
        previous = self.path.read_bytes()
        edited = dict(self.cat.get(FIRST['name']), name='新名称', enabled=False)
        self.cat.save(edited, FIRST['name'], self.cat.version)
        self.assertEqual(self.cat.rows[0], edited)
        self.assertEqual(self.backup.read_bytes(), previous)
        self.assertEqual(Catalog(self.path).version, self.cat.version)
        self.assertEqual(Catalog(self.path).rows, self.cat.rows)
        self.cat.remove('新名称', self.cat.version)
        with self.assertRaises(ValueError):
            self.cat.get('新名称')
        self.cat.remove(OTHER['name'], self.cat.version)
        self.cat.remove('公开研究', self.cat.version)
        empty = Catalog(self.path)
        self.assertEqual(empty.rows, [])
        self.assertEqual(len(list(self.path.parent.glob('*.bak'))), 1)
        self.assertEqual(len(json.loads(self.backup.read_bytes())), 1)
        empty.save(OTHER, None, empty.version)
        self.assertEqual(empty.rows[0]['name'], OTHER['name'])

    def test_objects_cannot_mutate_saved_snapshot(self):
        self.cat.rows[0]['resource_origins'].clear()
        self.cat.get(FIRST['name'])['resource_origins'].clear()
        added = dict(FIRST, name='独立对象', resource_origins=['https://cdn.example.org'])
        self.cat.save(added, None, self.cat.version)
        added['resource_origins'].clear()
        self.assertEqual(self.cat.rows, Catalog(self.path).rows)
        self.assertEqual(self.cat.rows[0]['resource_origins'], FIRST['resource_origins'])

    def test_bad_edits_never_commit(self):
        version = self.cat.version
        for invalid in [None, FIRST, dict(FIRST, name=' ' + FIRST['name']), dict(name='', url=FIRST['url']),
                        dict(OTHER, url='http://example.org'), dict(OTHER, url='https://localhost/'),
                        dict(OTHER, url='https://127.0.0.1/'), dict(OTHER, url='https://example.org/?token=test'),
                        dict(OTHER, url='https://user:pass@example.org/'), dict(OTHER, name='x' * 161),
                        dict(OTHER, name='a\nb'), dict(OTHER, url=FIRST['url'] + 'a' * 4096),
                        dict(OTHER, selector='['), dict(OTHER, selector='a' * 1025),
                        dict(OTHER, resource_origins=['https://example.org/path']),
                        dict(OTHER, resource_origins=['https://cdn.example.org'] * 33),
                        dict(OTHER, enabled=1), dict(OTHER, _access=1), dict(OTHER, interval_minutes=0)]:
            target = None if invalid is FIRST else OTHER['name']
            with self.subTest(invalid=invalid):
                self.unchanged(lambda: self.cat.save(invalid, target, version))
        self.unchanged(lambda: self.cat.save(OTHER, '不存在', version))
        self.unchanged(lambda: self.cat.remove('不存在', version))
        self.unchanged(lambda: self.cat.save(OTHER, FIRST['name'], version))
        self.assertFalse(self.backup.exists())

    def test_batch_is_all_or_nothing(self):
        names = [FIRST['name'], OTHER['name']]
        version = self.cat.version
        for choices, updates in [
            ([], {'enabled': False}), ('串', {'enabled': True}), (names * 2, {'enabled': True}),
            (names + ['不存在'], {'enabled': False}), (names, {}), (names, dict(enabled=True, session=True)),
            (names, {'interval_minutes': True}), (names, {'enabled': 'false'}),
            (names, dict(interval_minutes=43201, enabled=False)),
        ]:
            with self.subTest(names=choices, changes=updates):
                self.unchanged(lambda: self.cat.batch(choices, updates, version))
        initial = self.cat.rows
        self.cat.batch(names, dict(interval_minutes=15, enabled=False), version)
        self.assertEqual(self.cat.rows, [dict(row, enabled=False, interval_minutes=15) for row in initial])
        self.cat.batch(names[:1], dict(enabled=True), self.cat.version)
        self.assertEqual([r['enabled'] for r in Catalog(self.path).rows], [True, False])

    def test_stale_requests_and_external_edits(self):
        version = self.cat.version
        other = Catalog(self.path)
        self.cat.remove(OTHER['name'], version)
        self.unchanged(lambda: self.cat.remove(FIRST['name'], version))
        self.unchanged(lambda: other.batch([FIRST['name']], {'enabled': False}, version))
        external = self.path.read_bytes() + b' '
        self.path.write_bytes(external)
        self.unchanged(lambda: self.cat.save(OTHER, None, self.cat.version))
        self.assertEqual(self.path.read_bytes(), external)

    def test_two_editors_one_winner(self):
        version = self.cat.version
        barrier = Barrier(2)

        def save(name):
            editor = Catalog(self.path)
            barrier.wait(timeout=5)
            try:
                editor.save(dict(OTHER, name=name), None, version)
            except ValueError:
                return None
            return name

        with ThreadPoolExecutor(max_workers=2) as pool:
            saved = [name for name in pool.map(save, ['编辑甲', '编辑乙']) if name]
        self.assertEqual(len(saved), 1)
        self.assertEqual([row['name'] for row in Catalog(self.path).rows], [FIRST['name'], OTHER['name'], *saved])
        self.assertEqual(json.loads(self.backup.read_bytes()), [FIRST, OTHER])

    def test_external_edit_during_staging(self):
        external = b'[]\n'
        replace = os.replace

        def edit(temp, target):
            replace(temp, target)
            if target == self.backup:
                self.path.write_bytes(external)

        with patch('collector.catalog.os.replace', side_effect=edit), self.assertRaises(ValueError):
            self.cat.remove(FIRST['name'], self.cat.version)
        self.assertEqual(self.path.read_bytes(), external)
        self.assertEqual(len(self.cat.rows), 2)
        self.assertFalse(list(self.path.parent.glob('.sources-*')))

    def test_io_failure_preserves_original(self):
        for operation in ('os.fsync', 'os.replace'):
            with self.subTest(operation=operation), patch('collector.catalog.' + operation, side_effect=OSError):
                self.unchanged(lambda: self.cat.remove(OTHER['name'], self.cat.version))
            self.assertFalse(list(self.path.parent.glob('.sources-*')))

    def test_malformed_or_excessive_file(self):
        many = [dict(OTHER, name=str(i)) for i in range(MAX_SOURCES + 1)]
        for invalid in (b'{}', b'', b'\xff', b'[{"name":"x","name":"y","url":"https://example.org"}]',
                        b' ' * (MAX_BYTES + 1), json.dumps(many).encode()):
            self.path.write_bytes(invalid)
            with self.assertRaises(ValueError):
                Catalog(self.path)
        with self.assertRaises(ValueError):
            Catalog(self.path.parent / 'missing.json')

    @unittest.skipIf(os.name == 'nt', 'Windows symlinks may require extra privileges')
    def test_symlink_paths_rejected(self):
        alias = self.path.with_name('alias.json')
        alias.symlink_to(self.path)
        with self.assertRaises(ValueError):
            Catalog(alias)
        self.backup.symlink_to(self.path)
        self.unchanged(lambda: self.cat.remove(OTHER['name'], self.cat.version))
