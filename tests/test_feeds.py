"""Synthetic RSS and OPML documents only. Transport and DNS are both mocked."""
import json
import unittest
from contextlib import closing
from unittest.mock import patch

import httpx

from collector.access import MAX_HTML, origin
from collector.feeds import fetch_feed, opml_sources
from collector.watch import History, WatchAccess


URL = 'https://feeds.example.org/archive/feed.xml'
RSS = '''<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel>
 <item><title>季度报告</title><guid isPermaLink="false">abc123</guid>
   <link>../research/1?utm_source=rss&amp;lang=zh</link>
   <pubDate>Fri, 21 Nov 2025 16:45:30 +0800</pubDate>
   <description>短摘要</description>
   <content:encoded><![CDATA[<p>利率 &amp; 产出</p><p>观察<b>一</b><script>alert(1)</script></p>]]></content:encoded>
 </item>
 <item><title>重复条目</title><guid>abc123</guid></item>
 <item><title>调查结果</title><description>&lt;p&gt;问卷摘要&lt;/p&gt;</description><link>index.html</link></item>
 <item><title>仅标题</title><pubDate>invalid</pubDate><link>javascript:alert(1)</link></item>
</channel></rss>'''
ATOM = '''<feed xmlns="http://www.w3.org/2005/Atom" xml:base="https://articles.example.org/list/">
<entry><title>央行观察</title><id>urn:paper:2025-03</id>
<link rel="self" href="/metadata/3"/><link rel="alternate" href="paper-3"/>
<published>2025-03-07T02:05:00Z</published><updated>2025-03-12T07:00:00Z</updated>
<content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">
<p>第一段</p><p>第二段</p><script>bad()</script></div></content></entry>
<entry><title>行业调查</title><summary type="html">&lt;p&gt;摘要&lt;/p&gt;</summary>
<content src="https://other.example.org/full"/></entry></feed>'''
RDF = '''<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
 xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
 <item rdf:about="https://papers.example.org/one"><title>市场观察</title>
 <dc:date>2025-01-15</dc:date><description>要点</description></item>
</rdf:RDF>'''
DTD = '<!DOCTYPE opml [<!ENTITY bad SYSTEM "file:///nonexistent/private-marker">]>'


class FeedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.history = self.enterContext(closing(History(':memory:')))
        self.destination = self.enterContext(patch('collector.access.check_destination'))
        client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.MockTransport(self.handle), trust_env=False))
        self.access = WatchAccess(client, self.history)
        self.source = dict(name='演示', url=URL, kind='rss', interval_minutes=60)
        self.robots = 'User-agent: *\nDisallow: /private'

    def handle(self, request):
        self.requests.append(str(request.url))
        if request.url.path == '/robots.txt':
            return httpx.Response(200, headers={'Content-Type': 'text/plain'},
                                  stream=httpx.ByteStream(self.robots.encode()))
        if request.url.path == '/moved':
            return httpx.Response(302, headers={'Location': '/archive/feed.xml'})
        return self.response

    async def fetch(self, body=RSS, mime='application/rss+xml', code=200, **headers):
        self.response = httpx.Response(code, headers={'Content-Type': mime, **headers},
                                       stream=httpx.ByteStream(body.encode() if isinstance(body, str) else body))
        return await fetch_feed(self.source, self.access)

    async def test_rss_full_summary_title_and_stable_id(self):
        result = await self.fetch()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['method'], 'rss')
        first, second, third = result['items']
        self.assertEqual([i['content_kind'] for i in result['items']], ['full', 'summary', 'title'])
        self.assertTrue(all(i['channel'] == 'rss' for i in result['items']))
        self.assertEqual(first['text'], '利率 & 产出\n观察一')
        self.assertEqual(first['published'], '2025-11-21T08:45:30+00:00')
        self.assertEqual(first['url'], 'https://feeds.example.org/research/1?lang=zh')
        self.assertEqual(second['url'], 'https://feeds.example.org/archive/index.html')
        self.assertEqual(second['text'], '问卷摘要')
        self.assertEqual((third['url'], third['text'], third['published']), ('', '', ''))
        self.assertEqual(self.requests, ['https://feeds.example.org/robots.txt', URL])
        self.destination.assert_any_await(URL, False)
        changed = await self.fetch(RSS.replace('季度报告', '修订报告'))
        self.assertEqual(first['external_id'], changed['items'][0]['external_id'])

    async def test_duplicate_headline_is_not_an_abstract(self):
        result = await self.fetch('''<rss><channel>
          <item><title>Policy announcement</title><link>/1</link>
            <description><![CDATA[<p> Policy <b>announcement</b> </p>]]></description></item>
          <item><title>动态</title><summary>动态</summary><description>动态获新数据支持</description></item>
          <item><description>只有简介</description></item>
          <item><title>动态</title><link>/4</link><description>动态。</description></item>
        </channel></rss>''')
        first, second, third, fourth = result['items']
        self.assertEqual((first['content_kind'], first['text']), ('title', ''))
        self.assertEqual(first['url'], 'https://feeds.example.org/1')
        self.assertEqual((second['content_kind'], second['text']), ('summary', '动态获新数据支持'))
        self.assertEqual((third['title'], third['text']), ('只有简介', '只有简介'))
        self.assertEqual(fourth['text'], '动态。')

    async def test_duplicate_summary_preserves_item_key_and_richer_history(self):
        raw = '<feed><entry><id>1</id><title>报告</title><summary>摘要内容</summary></entry></feed>'
        old = await self.fetch(raw)
        current = await self.fetch(raw.replace('摘要内容', '报告'))
        self.assertEqual(current['items'][0]['content_kind'], 'title')
        self.assertEqual(current['items'][0]['external_id'], old['items'][0]['external_id'])
        self.history.record(self.source, old, 100)
        self.history.record(self.source, current, 200)
        self.assertEqual(self.history.db.execute('SELECT text FROM documents').fetchall(), [('摘要内容',)])

    async def test_explicitly_cut_off_content_is_kept_as_a_summary(self):
        feed = '''<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
          <item><title>季报</title><link>/1</link><description>说明</description>
            <content:encoded><![CDATA[<p>增长预计将…</p><p><a href="/1">Source</a></p>]]></content:encoded>
          </item>
        </channel></rss>'''
        for mark in ('…', '...'):
            row, = (await self.fetch(feed.replace('…', mark)))['items']
            self.assertEqual(row['content_kind'], 'summary')
            self.assertEqual(row['text'], f'增长预计将{mark}\nSource')
        complete = await self.fetch(feed.replace('将…', '延续。'))
        self.assertEqual(complete['items'][0]['content_kind'], 'full')
        self.history.record(self.source, complete, 100)
        self.history.record(self.source, await self.fetch(feed), 200)
        self.assertEqual(self.history.db.execute('SELECT content_kind,text FROM documents').fetchall(),
                         [('full', '增长预计延续。\nSource')])

    async def test_atom_xhtml_and_rdf(self):
        result = await self.fetch(ATOM, 'application/atom+xml')
        first, second = result['items']
        self.assertEqual(first['url'], 'https://articles.example.org/list/paper-3')
        self.assertEqual(first['text'], '第一段\n第二段')
        self.assertEqual(first['published'], '2025-03-07T02:05:00+00:00')
        self.assertEqual(second['content_kind'], 'summary')
        self.assertEqual(second['text'], '摘要')
        self.assertEqual(len(self.requests), 2)
        rdf = await self.fetch(RDF, 'application/rdf+xml')
        self.assertEqual(rdf['items'][0]['published'], '2025-01-15')
        self.assertEqual(rdf['items'][0]['url'], 'https://papers.example.org/one')

    async def test_redirect_and_xml_encoding(self):
        self.source['url'] = 'https://feeds.example.org/moved'
        body = RSS.replace('utf-8', 'gb18030').encode('gb18030')
        result = await self.fetch(body, 'application/xml')
        self.assertEqual(result['items'][0]['title'], '季度报告')
        self.assertEqual(self.requests[-1], URL)
        self.assertEqual(result['items'][1]['url'], 'https://feeds.example.org/archive/index.html')

    async def test_reject_dtd_bad_xml_oversize_empty_and_html(self):
        for body in (DTD + '<opml><body>&bad;</body></opml>', '<feed><entry>',
                     '<rss><channel/></rss>', b'x' * (MAX_HTML + 1),
                     '<feed>' + '<entry><title>T</title></entry>' * 501 + '</feed>'):
            result = await self.fetch(body)
            self.assertEqual(result['status'], 'layout')
            self.assertNotIn('items', result)
            self.assertNotIn('private-marker', str(result))
        gate = await self.fetch('<title>Just a moment...</title>', 'text/html')
        self.assertEqual(gate['status'], 'blocked')
        self.assertIn(origin(URL), self.access.paused)

    async def test_robots_limit_and_held_origin(self):
        self.source['url'] = 'https://feeds.example.org/private'
        self.assertEqual((await self.fetch())['status'], 'robots')
        self.assertEqual(len(self.requests), 1)
        self.source['url'] = URL
        result = await self.fetch('', code=429, **{'Retry-After': '80'})
        self.assertEqual(result['status'], 'limited')
        self.assertEqual(result['retry_after_seconds'], 80)
        self.assertIn(origin(URL), self.access.paused)
        self.assertEqual((await self.fetch())['status'], 'limited')
        self.assertEqual(len(self.requests), 2)

    async def test_no_unsafe_urls_in_results(self):
        content = '''<rss><channel>
        <item><title>一</title><guid>https://host.example.org/?token=private-marker</guid></item>
        <item><title>二</title><link>http://127.0.0.1/admin</link></item>
        <item><title>三</title><link>https://user:private-marker@host.example.org/</link></item>
        </channel></rss>'''
        result = await self.fetch(content)
        self.assertEqual([item['url'] for item in result['items']], ['', '', ''])
        self.assertNotIn('private-marker', str(result))


class OPMLTests(unittest.TestCase):
    def test_folders_and_candidate_safety(self):
        opml = '''<opml version="2.0"><body>
          <outline text="宏观经济">
            <outline title="研究" xmlUrl="https://one.example.org/feed"/>
            <outline title="副本" xmlUrl="https://ONE.example.org:443/feed"/>
            <outline text="研究" xmlUrl="https://two.example.org/feed"/>
            <outline text="机密" xmlUrl="https://three.example.org/x?access_token=private-marker"/>
            <outline text="机密" xmlUrl="https://three.example.org/x?%61uth=private-marker"/>
            <outline text="机密" xmlUrl="https://three.example.org/token/private-marker"/>
            <outline text="机密" xmlUrl="https://user:private-marker@three.example.org"/>
            <outline text="本机" xmlUrl="https://127.0.0.1/feed"/>
            <outline text="内网" xmlUrl="https://site.local/feed"/>
            <outline text="明文" xmlUrl="http://four.example.org/feed"/>
            <outline text="缺少地址" type="rss"/>
          </outline>
          <outline xmlUrl="https://five.example.org/feed"/>
        </body></opml>'''
        result = opml_sources(opml)
        self.assertEqual(result['skipped'], 9)
        first, second, third = result['sources']
        self.assertEqual(first['category'], '宏观经济')
        self.assertNotEqual(first['name'], second['name'])
        self.assertEqual(third['category'], '未分类')
        self.assertTrue(all(not s['enabled'] and s['interval_minutes'] == 60 and s['kind'] == 'rss'
                            for s in result['sources']))
        self.assertNotIn('private-marker', json.dumps(result))

    def test_malformed_unsafe_and_limits(self):
        for text in ('<rss/>', '<opml>', DTD + '<opml><body>&bad;</body></opml>', 'x' * (MAX_HTML + 1)):
            with self.assertRaises(ValueError) as exc:
                opml_sources(text)
            self.assertNotIn('private-marker', str(exc.exception))
        outlines = ''.join(f'<outline text="n{i}" xmlUrl="https://feeds.example.org/{i}"/>'
                           for i in range(1002))
        result = opml_sources(f'<opml><body>{outlines}</body></opml>')
        self.assertEqual((len(result['sources']), result['skipped']), (1000, 2))
