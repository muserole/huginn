"""Exercise the exported HTML as a document, without loading a browser."""
from base64 import b64encode
from hashlib import sha256
from pathlib import Path
import unittest

from lxml import html

from collector.dashboard import render_dashboard


NOW = '2026-12-31T16:05:00+00:00'


def source(**items):
    return dict({
        'name': '研究院', 'url': 'https://reports.example/index', 'track': 'links', 'status': 'ok',
        'last_checked': NOW, 'last_success': NOW, 'next_check': '2027-01-01T00:15:00+08:00',
        'message': '', 'count': 12, 'failures': 0,
    }, **items)


def event(kind, **items):
    return dict({
        'kind': kind, 'at': NOW, 'source': '研究院', 'title': kind,
        'url': 'https://reports.example/item?a=1&b=2',
    }, **items)


def page(sources=(), events=(), demo=False):
    return html.fromstring(render_dashboard(dict(generated_at=NOW, demo=demo,
                                                sources=sources, events=events)))


class DashboardTest(unittest.TestCase):
    def test_activity_history_and_beijing_time(self):
        events = [event('added'), event('unavailable'), event('recovered'),
                  event('changed', before='去年的结论', after='今年的结论'), event('retitled')]
        doc = page([source()], events)
        updates = doc.get_element_by_id('updates')
        self.assertEqual(updates.xpath('ol/li/h3/a/text()'), ['added', 'changed', 'retitled'])
        self.assertEqual(updates.xpath('ol/li//details/div/p/text()'), ['去年的结论', '今年的结论'])
        self.assertEqual(updates.xpath('div/button/strong/text()'), ['3', '1', '1', '1'])
        history = doc.get_element_by_id('history')
        self.assertEqual(history.xpath('ol/li/h3/a/text()'), ['unavailable', 'recovered'])
        self.assertIn('恢复', history.text_content())
        self.assertIn('2027-01-01 00:05:00', updates.text_content())
        self.assertEqual(doc.xpath('//header//time/@datetime'), ['2027-01-01T00:05:00+08:00'])
        self.assertIn('2027-01-01 00:15:00', doc.get_element_by_id('sources').text_content())

    def test_problem_prioritized_and_previous_success_kept(self):
        sources = [source(), source(name='新站', status='pending', last_success=None),
                   source(name='公告', status='blocked', track='text', count=2019,
                          last_success='2026-09-03T02:00:00Z', next_check=None,
                          failures=3, message='需人工核对')]
        rows = page(sources).get_element_by_id('sources').xpath('ul/li')
        self.assertEqual([r.xpath('string(.//h3)').strip('↗') for r in rows], ['公告', '新站', '研究院'])
        for value in ('2026-09-03 10:00:00', '已暂停', '3 次', '2,019 字', '需人工核对'):
            self.assertIn(value, rows[0].text_content())
        self.assertIn('未监测', rows[1].text_content())
        self.assertNotIn('12 条链接', rows[1].text_content())
        self.assertIn('12 条链接', rows[2].text_content())

    def test_verification_guides_users_to_dedicated_window(self):
        hostile = '机构"; <script>x</script>'
        report = dict(generated_at=NOW, demo=False, sources=[
            source(name='普通页面'),
            source(name='保持会话', session=True, message='历史提示'),
            source(name='暂时限流', session=True, status='limited'),
            source(name='等待首次检查', session=True, status='pending'),
            source(name=hostile, status='blocked', next_check=None, manual_at=NOW),
            source(name='研究室', status='verification', next_check=None),
        ], events=[event('verification'), event('added', manual=True)],
           imports=[dict(at=NOW, file='sample.json', message='导入回执')])
        result = render_dashboard(report)
        doc = html.fromstring(result)
        panel = doc.get_element_by_id('verification')
        self.assertEqual(doc.xpath('//nav/a[last()]/span/text()'), ['人工验证'])
        self.assertEqual(panel.xpath('ul/li/h3/text()'),
                         ['研究室', hostile, '暂时限流', '等待首次检查', '保持会话'])
        self.assertEqual(panel.xpath('ul/li/span[1]/text()'),
                         ['待验证', '已暂停', '限流', '未监测', '读取正常'])
        self.assertEqual(panel.xpath('div/button/strong/text()'), ['5', '1', '1', '1', '2'])
        self.assertEqual(panel.xpath('.//code/text()'), [
            'python monitor.py --verify "信源名称"', '"session": true', 'selector'])
        self.assertFalse(panel.xpath('.//a|.//script'))
        self.assertFalse(doc.xpath('//li[@data-kind="verification"]//a'))
        self.assertNotIn('已暂停', doc.xpath(
            '//section[@id="sources"]/ul/li[@data-kind="verification"]')[0].text_content())
        self.assertNotIn('历史提示', panel.text_content())
        for label in ('监测程序打开的专用浏览器', '不要在其他浏览器', '不会复制 Cookie',
                      '验证超时', '停止旧进程', '自动继续读取'):
            self.assertIn(label, panel.text_content())
        for old in ('导入', '补录', '已通过', 'data-manual', 'sample.json', 'inbox/'):
            self.assertNotIn(old, result)
        self.assertEqual(doc.get_element_by_id('history').xpath('ol/li/@data-kind'), ['verification'])
        self.assertEqual(doc.get_element_by_id('updates').xpath('ol/li/@data-kind'), ['added'])

    def test_initialization_hidden_but_resource_warning_visible(self):
        init = '已建立初始记录。'
        warning = '部分外部资源未加载，请核对范围。'
        doc = page([source(message=init), source(message='读取成功'), source(message=init + warning)])
        self.assertNotIn(init, doc.text_content())
        self.assertEqual(doc.xpath('//p[@class="reason"]/text()'), [warning])

    def test_no_active_content_or_unsafe_urls(self):
        inject = '"><img src=x onerror=alert(1)><script>bad()</script>'
        unsafe = ('javascript:alert(1)', 'file:///tmp/test', 'data:text/html,foo', '//bad.example',
                  'https://user:pass@reports.example/', 'http://127.0.0.1/private',
                  'https://reports.example/?token=secret', 'https://reports.example/\u202eevil')
        doc = page([source(name=inject, status='network', message=inject, url='javascript:bad()')],
                   [event('changed', title=inject, before=inject, after=inject, source=inject,
                          url=url) for url in unsafe] + [event('added')])
        self.assertIn(inject, doc.text_content())
        self.assertFalse(doc.xpath('//img|//iframe|//link|//*[@src or @onclick or @onerror]'))
        script, = doc.xpath('//script/text()')
        self.assertEqual(script, (Path(__file__).parents[1] / 'collector/dashboard.js').read_text('utf-8'))
        pin = b64encode(sha256(script.encode()).digest()).decode('ascii')
        self.assertIn("script-src 'sha256-" + pin + "'", doc.xpath(
            '//meta[@http-equiv="Content-Security-Policy"]/@content')[0])
        self.assertEqual(doc.xpath('//a[not(starts-with(@href,"#"))]/@href'),
                         ['https://reports.example/item?a=1&b=2'])
        self.assertIn('noreferrer', doc.xpath('//a[@target]/@rel')[0])
        self.assertIn("default-src 'none'", doc.xpath(
            '//meta[@http-equiv="Content-Security-Policy"]/@content')[0])

    def test_previous_sample(self):
        doc = page([source(sample=[dict(title='<b>报告</b>', url='javascript:bad()')])])
        self.assertEqual(doc.xpath('//aside/p/text()'), ['<b>报告</b>'])
        self.assertFalse(doc.xpath('//aside/a|//aside/p/*'))

    def test_demo_and_no_data(self):
        doc = page([source()], [event('added')], demo=True)
        self.assertIn('虚构', doc.xpath('//header')[0].text_content())
        self.assertFalse(doc.xpath('//a[not(starts-with(@href,"#"))]'))
        empty = page().xpath('//main')[0].text_content()
        for label in ('尚未配置监测信源', '暂无新增或变更记录', '暂无验证、异常或恢复记录'):
            self.assertIn(label, empty)

    def test_recent_records_only(self):
        doc = page(events=[event('added', title=str(i)) for i in range(1002)])
        self.assertEqual(doc.xpath('//ol/li/h3/a/text()'), list(map(str, range(1000))))
