"""Interactive local dashboard checks. No external resources or user profiles."""
import os
import shutil
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from collector.dashboard import render_dashboard
from collector.sample import showcase


class FilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.environ.get('CHROMIUM_PATH')
        if not exe and not Path(pw.chromium.executable_path).is_file():
            exe = shutil.which('chromium') or shutil.which('chromium-browser')
        cls.browser = pw.chromium.launch(executable_path=exe)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page(offline=True)
        self.addCleanup(self.p.close)
        self.p.set_default_timeout(3500)
        self.failed = []
        self.p.on('pageerror', lambda error: self.failed.append(str(error)))
        self.p.on('request', lambda req: self.failed.append(req.url))
        self.data = showcase()

    def tearDown(self):
        self.assertEqual(self.failed, [])

    def visible(self):
        return self.p.locator('section:visible li.row:visible')

    def test_combined_filters(self):
        p = self.p
        p.set_content(render_dashboard(self.data))
        self.assertEqual(p.inner_text('#pages'), '1 / 5')
        p.click('#next')
        self.assertEqual(p.inner_text('#pages'), '2 / 5')
        p.select_option('#size', '20')
        self.assertEqual(self.visible().count(), 20)
        p.select_option('#period', '1')
        self.assertEqual(self.visible().count(), 15)
        p.click('[data-category="人工智能"]')
        p.select_option('#org', label='禾序智能院')
        p.click('#updates [data-filter="added"]')
        p.fill('#query', '大模型 货币政策')
        self.assertEqual(self.visible().count(), 1)
        self.assertIn('新增条目', self.visible().inner_text())
        p.fill('#query', '找不到这个条目')
        self.assertTrue(p.is_visible('#empty'))
        p.click('#clear')
        self.assertEqual(self.visible().count(), 20)
        p.click('#updates [data-filter="changed"]')
        self.visible().first.locator('summary').click()
        self.assertIn('变更前', self.visible().first.inner_text())

    def test_verification_sources_history_and_mobile(self):
        p = self.p
        p.set_content(render_dashboard(self.data))
        for width in (390, 820, 1340):
            p.set_viewport_size(dict(width=width, height=880))
            for view, kind, count in [('verification', '', 4), ('verification', 'verification', 1),
                                      ('verification', 'blocked', 2), ('verification', 'ok', 1),
                                      ('sources', 'verification', 1), ('sources', 'blocked', 2),
                                      ('sources', 'other', 1), ('history', 'verification', 1),
                                      ('history', 'recovered', 4)]:
                p.click(f'nav [data-view="{view}"]')
                p.click(f'#{view} [data-filter="{kind}"]')
                self.assertEqual(self.visible().count(), count)
                self.assertLessEqual(p.evaluate('document.documentElement.scrollWidth'), width)

    def test_verification_facet_and_no_links(self):
        self.data['sources'][0].update(status='pending', session=True)
        p = self.p
        p.set_content(render_dashboard(self.data))
        p.click('nav [data-view="verification"]')
        self.assertFalse(p.is_visible('#period'))
        self.assertEqual(self.visible().count(), 5)
        self.assertIn('待验证', self.visible().first.inner_text())
        self.assertFalse(p.locator('#verification a').count())
        p.click('#verification [data-filter="other"]')
        self.assertIn('未监测', self.visible().inner_text())
        p.click('#clear')
        p.click('[data-category="人工智能"]')
        self.assertEqual(self.visible().count(), 1)
        self.assertIn('专用浏览器', self.visible().inner_text())
        p.click('#verification [data-filter="blocked"]')
        self.assertTrue(p.is_visible('#empty'))

    def test_large_ledger_and_hostile_text(self):
        event = next(e for e in self.data['events'] if e['kind'] == 'added')
        self.data['events'] = [dict(event, id=i, title=f'标题 {i}') for i in range(1100)]
        self.data['total_events'] = 1100
        self.data['events'][999].update(category='分类" <iframe>', title='</script><img src=x>安全测试')
        p = self.p
        p.set_content(render_dashboard(self.data))
        self.assertEqual(p.inner_text('#pages'), '1 / 100')
        self.assertIn('1,000', p.inner_text('footer'))
        p.select_option('#size', '50')
        self.assertEqual(p.inner_text('#pages'), '1 / 20')
        p.fill('#query', '安全测试')
        self.assertEqual(self.visible().count(), 1)
        self.assertEqual(p.locator('iframe,img').count(), 0)
        self.assertIn('<img src=x>', self.visible().inner_text())
        self.assertTrue(p.is_disabled('#next'))
