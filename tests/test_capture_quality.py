"""An empty dynamic shell must not become the next baseline."""
from contextlib import closing
import unittest
from unittest.mock import patch

from collector.trial import trial
from collector.watch import History, cycle, settings


def listing(*titles):
    return dict(status='ok', links=[dict(url='https://news.example.org/' + str(n), title=t)
                                    for n, t in enumerate(titles)])


class CaptureQuality(unittest.IsolatedAsyncioTestCase):
    async def test_only_menus_are_rejected_before_details_preview_and_collection(self):
        h = self.enterContext(closing(History(':memory:')))
        src, = settings([dict(name='报告', url='https://news.example.org', fulltext=True)])
        h.record(src, listing('研究甲', '研究乙'), 1)
        menu = listing('Home', 'About Us', 'Next')
        with (patch('collector.trial.fetch_page', return_value=menu),
              patch('collector.watch.fetch_page', return_value=menu),
              patch('collector.trial.enrich') as preview, patch('collector.watch.enrich') as enrich):
            self.assertEqual((await trial(src, h))['status'], 'layout')
            self.assertEqual(await cycle(h, [src], clock=lambda: 2000), (1, 1))
            preview.assert_not_awaited()
            enrich.assert_not_awaited()
        self.assertEqual(h.status(src)['last_success'], 1)
        self.assertEqual(h.library.search({})['total'], 2)
        recovered = h.record(src, listing('研究甲', '研究乙', '研究丙'), 3000)
        self.assertEqual([e['kind'] for e in recovered], ['recovered', 'added'])

    def test_placeholder_text_preserves_body_and_numeric_titles_are_allowed(self):
        h = self.enterContext(closing(History(':memory:')))
        src, = settings([dict(name='报告', url='https://news.example.org', track='text')])
        h.record(src, dict(status='ok', text='2026 年度报告'), 1)
        for t in ('Loading…', '正在加载 ...'):
            h.record(src, dict(status='ok', text=t), 2)
            self.assertEqual(h.status(src)['status'], 'layout')
        self.assertEqual(h.library.search({'q': '年度报告'})['total'], 1)
        links = dict(src, track='links')
        h.record(links, listing('101', '102'), 3)
        self.assertEqual(h.status(links)['status'], 'ok')
