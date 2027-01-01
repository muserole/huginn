"""Migration tests with independent copies of the old settings."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from collector.catalog import Catalog
from upgrade_sources import CONFIG, main, upgrade


class SourceUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'custom.json'
        self.backup = self.path.with_name('custom.json.bak')
        defaults = {r['name'].split()[0]: r for r in Catalog(CONFIG).rows}
        self.updated = [defaults[key] for key in ('S07', 'S28', 'S52', 'S93')]
        self.old = [
            dict(defaults['S07'], selector='article a[href*="/research/"]:not([href*="/team/"]), '
                                           'article a[href*="/news/"]'),
            dict(defaults['S28'], selector='a[href*="/en/news/"]:not([href$="/news/"]), '
                                           'a[href*="/en/20"], article h2 a[href]'),
            dict(defaults['S52'], url=defaults['S52']['url'].replace('/v3/', '/v2/')),
        ]
        self.old[0].pop('wait_for')
        self.old[1].pop('detail_selector')

    def write(self, rows):
        self.path.write_text(json.dumps(rows), encoding='utf-8')
        return self.path.read_bytes()

    def test_preview_apply_and_repeat_using_only_the_installed_file(self):
        initial = self.write(self.old)
        args = ['--config', str(self.path), '--add-imf']
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(args), 0)
            self.assertIn('S07、S28、S52、S93', output.getvalue())
            self.assertEqual(initial, self.path.read_bytes())
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
            self.assertEqual(main([*args, '--apply']), 0)
        saved = Catalog(self.path)
        self.assertEqual(saved.rows, self.updated)
        self.assertEqual(self.backup.read_bytes(), initial)
        self.assertEqual(upgrade(saved, add_imf=True, apply=True), [])
        self.assertEqual(Catalog(self.path).version, saved.version)
        self.assertEqual(self.backup.read_bytes(), initial)

    def test_preserve_preferences_and_do_not_add_imf_by_default(self):
        options = dict(name='个人命名', enabled=False, interval_minutes=47, timeout=49)
        self.old[0].update(options)
        self.updated[0].update(options)
        self.write(self.old)
        self.assertEqual(upgrade(Catalog(self.path), apply=True), ['S07', 'S28', 'S52'])
        self.assertEqual(Catalog(self.path).rows, self.updated[:3])

    def test_skip_changed_id_url_selector_and_duplicate_destinations(self):
        first, second, third = self.old
        text_source = dict(second, track='text')
        del text_source['min_links']
        for source in (dict(first, source_id='src_' + '0' * 24),
                       dict(first, selector='article a'), dict(first, link_contains='/news/'),
                       dict(second, url='https://example.org/'), text_source,
                       dict(third, url=third['url'].replace('rows=15', 'rows=5'))):
            self.write([source])
            self.assertEqual(upgrade(Catalog(self.path), apply=True), [])
        duplicate = dict(self.updated[2], source_id='src_' + '1' * 24, name='自定义世行')
        imf = dict(self.updated[3], source_id='src_' + '2' * 24, name='自定义 IMF')
        self.write([third, duplicate, imf])
        self.assertEqual(upgrade(Catalog(self.path), add_imf=True, apply=True), [])
        self.assertFalse(self.backup.exists())

    def test_external_change_aborts_atomic_save(self):
        self.write(self.old)
        catalog = Catalog(self.path)
        external = self.write(self.old[:1])
        with self.assertRaises(ValueError):
            upgrade(catalog, apply=True)
        self.assertEqual(self.path.read_bytes(), external)
        self.assertFalse(self.backup.exists())

    def test_summary_upgrade_only_changes_original_rules(self):
        rows = [row for row in Catalog(CONFIG).rows if row.get('summary_selector')]
        old = [{k: v for k, v in row.items() if k not in ('item_selector', 'summary_selector')}
               for row in rows]
        self.write(old)
        self.assertEqual(upgrade(Catalog(self.path), apply=True),
                         ['S08', 'S09', 'S15', 'S17', 'S18', 'S19', 'S29', 'S32', 'S33', 'S55', 'S84'])
        self.assertEqual(Catalog(self.path).rows, rows)
        self.assertEqual(upgrade(Catalog(self.path), apply=True), [])
        self.write([dict(rows[0], summary_selector='.custom'), dict(old[1], selector='a.custom')])
        self.assertEqual(upgrade(Catalog(self.path), apply=True), [])

    def test_wait_and_article_prefills_respect_user_choices(self):
        sources = {r['name'].split()[0]: r for r in Catalog(CONFIG).rows}
        body = [r for r in sources.values() if r.get('detail_selector')]
        self.assertEqual([s['name'][:3] for s in body], ['S02', 'S18', 'S19', 'S28', 'S31', 'S48', 'S87'])
        before = [{k: v for k, v in r.items() if k != 'detail_selector'} for r in body]
        old = {k: v for k, v in sources['S07'].items() if k != 'wait_for'}
        fatf = dict(sources['S84'], selector='main a[href*="/publications/"][href*=".html"], '
                                           'a[href*="/publications/"][href*="virtual"]')
        self.write([old, fatf, *before])
        self.assertEqual(set(upgrade(Catalog(self.path), apply=True)),
                         {'S07', 'S84', *(r['name'][:3] for r in body)})
        self.assertEqual(Catalog(self.path).rows, [sources['S07'], sources['S84'], *body])
        self.assertEqual(upgrade(Catalog(self.path), apply=True), [])
        for fields in (dict(wait_seconds=5), dict(wait_for='.first'), dict(mode='static')):
            initial = self.write([dict(old, **fields), dict(fatf, summary_selector='.custom'),
                                  dict(before[0], fulltext=True), dict(before[1], detail_selector='.mine')])
            self.assertEqual(upgrade(Catalog(self.path), apply=True), [])
            self.assertEqual(self.path.read_bytes(), initial)
