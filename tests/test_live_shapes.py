"""Offline regressions for observed response formats, using synthetic content."""
from html import escape
import json
import unittest

from lxml import etree

from collector.common import Failure, check_response, check_url
from collector.feeds import _items, _public_link
from collector.json_listings import parse
from collector.page import parse_page


BASE = 'https://news.example.org/'
ECB = 'https://www.ecb.europa.eu/rss/'
WDS = 'https://documents.worldbank.org/curated/en/' + '1' * 18 + '/IDU' + 'a' * 37


class LiveShapes(unittest.TestCase):
    def test_empty_interstitial_pauses_but_an_article_with_the_script_is_readable(self):
        script = '<script src="/_Incapsula_Resource?test"></script>'
        frame = '<iframe src="/_Incapsula_Resource?test">Request unsuccessful. Incident ID 123</iframe>'
        for markup in (script, script + '<body>' + frame + '</body>'):
            with self.subTest(markup=markup), self.assertRaises(Failure) as exc:
                check_response(200, {}, markup)
            self.assertEqual(exc.exception.kind, 'blocked')
            self.assertTrue(exc.exception.pause)
        check_response(200, {}, '<body><article>示例正文</article>' + frame + '</body>')
        check_response(200, {}, script + '<body><article>示例正文</article></body>')
        check_response(200, {}, script + '<article>示例正文</article>')

    def test_empty_card_uses_only_visible_label_references_in_order(self):
        markup = """
            <h3 id="headline">数据更新</h3><span id="series">月报</span>
            <span id="hidden" hidden>未发布</span>
            <a href="/a" aria-labelledby="series missing hidden headline"></a>
            <a href="/b" aria-labelledby="hidden"></a>
            <a href="/c" aria-labelledby="series">正文链接</a>"""
        self.assertEqual(parse_page(markup, BASE, 'a')['links'], [
            dict(url=BASE + 'a', title='月报 数据更新'),
            dict(url=BASE + 'c', title='正文链接'),
        ])

    def test_selected_card_uses_its_heading_and_excludes_nested_author_link(self):
        markup = """<main><a class="card" href="/study"><div>
            <time>一月</time><h3>示例<em>研究</em></h3>
            <a href="/author">作者</a><p>摘要</p>
            </div></a></main>"""
        paper = dict(url=BASE + 'study', title='示例研究')
        self.assertEqual(parse_page(markup, BASE, 'a.card')['links'], [paper])
        self.assertEqual(parse_page(markup, BASE, 'main')['links'],
                         [paper, dict(url=BASE + 'author', title='作者')])

    def test_eurostat_code_is_a_display_only_exception(self):
        url = 'https://ec.europa.eu/eurostat/product?code=1-01012026-ap'
        other = url.replace('1-01012026-ap', '12-02012026-bp')
        rejected = (url.replace('https:', 'http:'), url.replace('.eu/', '.eu.example.org/'),
                    url.replace('product', 'login'), url.replace('code=', '%63ode='),
                    url.replace('-ap', '-other'), url + '&lang=en', url + '#ref',
                    url + '&token=test', url + '&code=test')
        for link in (url, other, *rejected):
            with self.subTest(link=link):
                markup = f'<a href="{escape(link)}">示例</a>'
                expected = [] if link in rejected else [dict(url=link, title='示例')]
                self.assertEqual(parse_page(markup, BASE)['links'], expected)
        with self.assertRaises(Failure):
            check_url(url)

    def test_wds_document_id_and_cdata_with_exclamation_mark(self):
        row = dict(url=WDS.replace('https:', 'http:'), display_title={'cdata!': '示例'},
                   abstracts={'cdata!': '模拟  摘要'})
        page = parse(json.dumps({'documents': {'D1': row}}), 'WDS')
        self.assertEqual(page['links'], [dict(url=WDS, title='示例', summary='模拟 摘要', published='')])

    def test_long_identifier_exception_requires_exact_wds_link(self):
        for url in (WDS.replace('.org/', '.org.example.org/'), WDS.replace('/en/', '/other/'),
                    WDS[:-1], WDS + 'a', WDS + '?lang=en', WDS + '#ref', WDS + '?%74oken=test'):
            with self.subTest(url=url):
                self.assertEqual(_public_link(BASE, url), '')

    def test_public_ecb_speech_links_and_report_names(self):
        root = 'https://www.ecb.europa.eu//'
        speech = root + 'press/key/date/2026/html/ecb.sp260101_1~0123456789.en.html'
        report = root + 'press/projections/html/ecb.projections202606_eurosystemstaff~0123456789.en.pdf'
        for url in (speech, report):
            self.assertEqual(_public_link(BASE, url), url)
            for bad in (url + '?token=test', url + '#anchor', url.replace('.eu/', '.eu.example.com/')):
                self.assertFalse(_public_link(BASE, bad))
        self.assertFalse(_public_link(BASE, root + 'press/key/private'))
        with self.assertRaises(Failure):
            check_url(report)

    def test_ecb_xml_repair_is_limited_to_known_feeds_and_literal_token(self):
        rss = ('<rss><channel><item><title>示例</title><description>R&D</description>'
               '</item></channel></rss>')
        for base, data in ((ECB + 'wppub.html', rss.encode()), (ECB + 'pub.html', rss)):
            item, = _items(data, base)
            self.assertEqual(item['text'], 'R&D')
        for base in (BASE + 'rss/pub.html', ECB + 'other.html', ECB + 'pub.html?x=1'):
            with self.subTest(base=base), self.assertRaises(etree.XMLSyntaxError):
                _items(rss, base)
        for invalid in ('R&D;', 'R&D and A&B', '<![CDATA[example]]> R&D'):
            with self.subTest(invalid=invalid), self.assertRaises(etree.XMLSyntaxError):
                _items(rss.replace('R&D', invalid), ECB + 'pub.html')
        with self.assertRaises(ValueError):
            _items('<!DOCTYPE rss>' + rss, ECB + 'pub.html')
