"""Public JSON listing adapters exercised entirely with synthetic data."""
import json
import unittest
from contextlib import closing
from unittest.mock import patch

import httpx

from collector.fetch import fetch_page
from collector.trial import trial
from collector.watch import History, WatchAccess, settings

WDS = ('https://search.worldbank.org/api/v3/wds?format=json&rows=15'
       '&docty=Policy%20Research%20Working%20Paper&srt=docdt&order=desc')
NBER = ('https://www.nber.org/api/v1/working_page_listing/contentType/working_paper/_/_/search'
        '?page=1&perPage=20&sortBy=public_date')
ARTICLE = 'https://documents.worldbank.org/curated/en/101/Study'


class ListingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.history = self.enterContext(closing(History(':memory:')))
        self.enterContext(patch('collector.access.check_destination'))
        self.enterContext(patch('collector.fetch.render', side_effect=AssertionError))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.MockTransport(self.handle), trust_env=False))
        self.access = WatchAccess(self.client, self.history)
        self.source, = settings([dict(name='S52', mode='static', url=WDS)])
        self.paths = []
        self.robots = 'User-agent: *\nDisallow: /private'
        self.status, self.headers = 200, {'Content-Type': 'application/json; charset=UTF-8'}
        self.body = json.dumps({'documents': {
            'D1': {'display_title': '模拟研究', 'url': ARTICLE, 'docdt': '2026-10-12T00:00:00Z',
                   'abstracts': {'cdata': '机构摘要'}, 'pdfurl': ARTICLE + '/private-marker.pdf'},
            'D2': {'docna': '另一篇', 'url': 'http://documents.worldbank.org/curated/en/102',
                   'docdt': 'unknown'},
            'D3': {'title': '重复', 'url': ARTICLE},
            'facets': {'title': '忽略', 'url': ARTICLE + '/index'}
        }})

    def handle(self, request):
        self.paths.append(str(request.url))
        if request.url.path == '/robots.txt':
            return httpx.Response(200, headers={'Content-Type': 'text/plain'},
                                  stream=httpx.ByteStream(self.robots.encode()))
        return httpx.Response(self.status, headers=self.headers, stream=httpx.ByteStream(self.body.encode()))

    async def test_trial_and_library_never_claim_abstract_as_full(self):
        with patch('collector.trial.httpx.AsyncClient', return_value=httpx.AsyncClient(
                transport=httpx.MockTransport(self.handle), trust_env=False)):
            preview = await trial(self.source, self.history)
        self.assertEqual((preview['status'], preview['method'], preview['count']), ('ok', 'static', 2))
        self.assertEqual(preview['latest_published'], '2026-10-12')
        self.assertEqual(preview['sample'][0], dict(title='模拟研究', url=ARTICLE))
        self.assertNotIn('机构摘要', str(preview))
        self.assertEqual(self.history.library.search({})['total'], 0)
        page = await fetch_page(self.source, self.access)
        self.assertEqual(page['status'], 'ok', page)
        self.assertEqual(self.paths, ['https://search.worldbank.org/robots.txt', WDS] * 2)
        self.assertNotIn('private-marker', str(page))
        self.history.record(self.source, page, 1)
        lib = self.history.library
        a, = lib.search({'q': '机构摘要'})['items']
        self.assertEqual((a['url'], a['content_kind'], a['published']), (ARTICLE, 'summary', '2026-10-12'))
        b, = lib.search({'q': '另一篇'})['items']
        self.assertEqual((b['content_kind'], b['published']), ('title', ''))
        self.assertTrue(b['url'].startswith('https:'))
        lib.put(self.source, dict(channel='web', title='完整正文', text='完整内容', url=ARTICLE), 2)
        self.history.record(self.source, page, 3)
        self.assertEqual(lib.document(a['id'])['text'], '完整内容')

    async def test_existing_wds_v2_urls_stay_usable(self):
        old_url = WDS.replace('/v3/', '/v2/')
        page = await fetch_page(dict(self.source, url=old_url), self.access)
        self.assertEqual(self.paths[-1], old_url)
        self.assertEqual(page['links'][0]['url'], ARTICLE)

    async def test_nber_relative_links_and_paper_numbers(self):
        self.body = json.dumps({'results': [
            dict(title='标题', url='/papers/w123', public_date='2026-07-01', abstract='摘要'),
            dict(title='第二篇', paper='w456'),
            dict(title='重复', url='https://www.nber.org/papers/w123'),
            dict(title='无效', paper='private-marker'),
            dict(title='无效', url='https://other.example.org/papers/w42'),
            dict(title='无效', url='//www.nber.org/system/files/private-marker.pdf'),
        ]})
        page = await fetch_page(dict(self.source, url=NBER), self.access)
        self.assertEqual(page['status'], 'ok')
        first, second = page['links']
        self.assertEqual(first, dict(title='标题', url='https://www.nber.org/papers/w123',
                                     published='2026-07-01', summary='摘要'))
        self.assertEqual(second['url'], 'https://www.nber.org/papers/w456')
        self.assertNotIn('private-marker', str(page))

    async def test_only_named_endpoints_accept_json(self):
        for url in (WDS.replace('.org', '.org.example.org'), WDS + '&format=json',
                    WDS.replace('/wds', '/wdss'), WDS.replace('json', 'html'),
                    WDS.replace('/v3/', '/v4/'),
                    NBER.replace('/search', '/elsewhere')):
            result = await fetch_page(dict(self.source, url=url), self.access)
            self.assertEqual(result['status'], 'layout', url)
        for options in (dict(selector='main'), dict(fulltext=True), dict(track='text'),
                        dict(mode='browser'), dict(kind='rss')):
            with self.assertRaisesRegex(ValueError, 'JSON'):
                settings([dict(name='API', url=WDS, **options)])

    async def test_invalid_listings_and_untrusted_links(self):
        for body in ('{}', '[]', 'null', '{"documents": []}', '{"documents": {"facets": {}}}',
                     'not JSON', json.dumps({'documents': {
                        str(i): dict(title='无效', url=url) for i, url in enumerate((
                            None, ARTICLE + '.pdf', ARTICLE + '?token=private-marker',
                            ARTICLE + '/pdf/example', 'https://127.0.0.1/admin',
                            'https://other.example.org/record', 'javascript:void(0)'))}}),
                     json.dumps({'documents': {str(i): {'url': ARTICLE, 'title': str(i)} for i in range(501)}})):
            self.body = body
            result = await fetch_page(self.source, self.access)
            self.assertEqual(result['status'], 'layout', result)
            self.assertNotIn('private-marker', str(result))
            self.assertNotIn('links', result)

    async def test_robots_and_challenge_are_still_respected(self):
        self.robots = 'User-agent: *\nDisallow: /api'
        self.assertEqual((await fetch_page(self.source, self.access))['status'], 'robots')
        self.assertEqual(self.paths, ['https://search.worldbank.org/robots.txt'])
        self.robots = 'User-agent: *\nDisallow: /private'
        self.headers = {'Content-Type': 'text/html'}
        self.body = '<title>Just a moment...</title>'
        self.assertEqual((await fetch_page(dict(self.source, url=NBER), self.access))['status'], 'blocked')
