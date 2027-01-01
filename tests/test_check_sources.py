"""Offline checks for the deployment probe. No external requests or stored sessions."""
import asyncio
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import check_sources as cli

URL = 'https://papers.example'


def source(name, path='/', **kw):
    return dict(name=name, url=URL + path, **kw)


class SourceChecks(unittest.TestCase):
    def setUp(self):
        self.log = self.enterContext(redirect_stderr(StringIO()))
        self.enterContext(patch('collector.access.check_destination', new=AsyncMock()))
        self.enterContext(patch('check_sources.asyncio.sleep', new=AsyncMock()))
        self.requests = []

        async def serve(client, req, **kwargs):
            self.requests.append(str(req.url))
            path = req.url.path
            status, mime = 200, 'text/html'
            if req.url.host == 'proxy.example':
                raise httpx.ProxyError('403 private-details')
            if req.url.host == 'policy.example' and path == '/robots.txt':
                status, data = 403, 'private-details'
            elif path == '/robots.txt':
                data, mime = 'User-agent: *\nDisallow: /private', 'text/plain'
            elif path == '/proxy':
                raise httpx.ProxyError('403 private-details')
            elif path == '/proxy-auth':
                status, data = 407, 'private-details'
            elif path == '/denied':
                status, data = 403, 'secret'
            elif path == '/slow':
                status, data = 429, 'secret'
            elif path == '/rss':
                mime = 'application/rss+xml'
                data = ('<rss><channel><item><title>New paper</title><link>https://papers.example/new</link>'
                        '<description>secret summary</description><pubDate>2026-05-03</pubDate></item></channel></rss>')
            elif path == '/calendar':
                data = '<title>日历</title><main>某国 1 月份发布日程</main>'
            elif path == '/dynamic':
                data = '<main>Loading...</main><script>dynamic</script>'
            elif path == '/nav':
                data = '<main><a href="/">Home</a><a href="/about">About Us</a></main>'
            elif path == '/empty':
                data = '<main></main>'
            elif path == '/api/v2/wds':
                mime = 'application/json'
                data = json.dumps(dict(documents={'1': dict(url='https://documents.worldbank.org/en/42',
                                                             docdt='2025-01-02', display_title='Public article')}))
            else:
                data = ('<main><article><a href="/report/1">报告 &lt;script&gt;</a><time>5 June 2026</time></article>'
                        '<a href="/report/2?token=secret">凭证</a><a href="/about">简介</a>'
                        '<a href="/report/4">secret@example.org</a></main>')
            return httpx.Response(status, stream=httpx.ByteStream(data.encode()),
                                  headers={'content-type': mime + ';charset=utf-8', 'X-Trace': 'private-header'})

        self.enterContext(patch.object(httpx.AsyncClient, 'send', serve))

    def test_select(self):
        rows = [source('S05 · M05/M06 · 甲'), source('M05 · S05 · 乙', enabled=False), source('S050 · 丙')]
        self.assertEqual(cli.select(rows, 'm06， S05', False), rows[:1])
        self.assertEqual(cli.select(rows, 'M05', True), rows[:2])
        self.assertEqual(cli.select(rows, None, True), rows)
        for invalid in ('s', 'S05,', 'S05,M09'):
            with self.assertRaises(ValueError):
                cli.select(rows, invalid, True)

    def test_real_fetchers_and_sanitized_files(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = folder / 'sources.json'
        config.write_text(json.dumps([
            source('S01 · 标题', '/listing', link_contains='/report/', fulltext=True),
            source('S02 · 正文', '/calendar', track='text'), source('S03', '/rss', kind='rss'),
            source('S04', '/nav', enabled=False),
            dict(name='S52', url='https://search.worldbank.org/api/v2/wds?format=json'),
        ]), encoding='utf-8')
        content = config.read_bytes()
        out = folder / 'result'
        self.assertEqual(cli.main(['--config', str(config), '--out', str(out)]), 0)
        self.assertEqual(config.read_bytes(), content)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ['check.html', 'check.json'])
        raw = (out / 'check.json').read_text(encoding='utf-8')
        html = (out / 'check.html').read_text(encoding='utf-8')
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('secret', raw + html + self.log.getvalue())
        self.assertNotIn('某国', raw + html)
        self.assertNotIn(URL + '/report/1', self.requests)
        self.assertEqual(self.requests.count(URL + '/robots.txt'), 1)
        data = json.loads(raw)
        self.assertEqual(data['counts'], {'ok': 4})
        links, text, feed, api = data['sources']
        self.assertEqual(links['sample'], [dict(title='报告 <script>', url=URL + '/report/1')])
        self.assertEqual(text['characters'], len('某国 1 月份发布日程'))
        self.assertEqual(feed['sample'], [dict(title='New paper', url=URL + '/new')])
        self.assertEqual(api['method'], 'json')
        self.assertEqual(links['latest_date'], '2026-06-05')
        self.assertEqual(feed['latest_date'], '2026-05-03')
        self.assertEqual(api['latest_date'], '2025-01-02')
        self.assertNotIn('latest_date', text)
        self.assertIn('最新条目日期 2025-01-02', html)
        self.assertEqual(cli.main(['--config', str(config), '--out', str(out), '--all', '--only', 'S04']), 1)
        self.assertEqual(json.loads((out / 'check.json').read_text())['counts'], {'navigation': 1})

    def test_no_private_channels_and_no_credentials_in_reports(self):
        rows = [dict(name='private mail', kind='mail', username='secret@domain.org', secret_env='SECRET'),
                source('private session', session=True), source('secret@example.org', '/?auth_token=secret')]
        result = asyncio.run(cli.check(rows))
        self.assertEqual(result['counts'], {'skipped': 3})
        self.assertEqual(self.requests, [])
        self.assertNotRegex(json.dumps(result) + cli.render(result) + self.log.getvalue(), 'private|secret|SECRET')

    def test_denials_proxy_and_robots_remain_distinct(self):
        result = asyncio.run(cli.check([
            source('A', '/private'), source('B', '/denied'), source('C'),
            dict(name='D', url='https://proxy.example/feed', kind='rss'),
            dict(name='E', url='https://proxy.example/news'),
        ]))
        self.assertEqual([r['status'] for r in result['sources']], ['robots', 'blocked', 'held', 'proxy', 'held'])
        self.assertEqual(result['sources'][-1]['cause'], 'proxy')
        self.assertEqual(result['stage_counts'], {'robots': 2, 'target': 1, 'not_requested': 2})
        self.assertEqual(result['sources'][3]['stage'], 'robots')
        self.assertNotIn('http_status', result['sources'][3])
        self.assertIn('未检查 · 2', cli.render(result))
        self.assertNotIn('private-details', str(result))
        self.assertEqual(self.requests, [URL + '/robots.txt', URL + '/denied', 'https://proxy.example/robots.txt'])

    def test_stage_and_http_code_are_scoped_to_each_target(self):
        result = asyncio.run(cli.check([
            dict(name='规则受限', url='https://policy.example/feed', kind='rss'),
            source('成功'), source('缓存限制', '/private'), source('代理', '/proxy'),
            source('同站'), dict(name='代理认证', url='https://another.example/proxy-auth'),
            dict(name='目标受限', url='https://denied.example/denied'),
        ]))
        self.assertEqual([(r['status'], r['stage'], r.get('http_status')) for r in result['sources']], [
            ('blocked', 'robots', 403), ('ok', 'target', 200), ('robots', 'robots', None),
            ('proxy', 'target', None), ('held', 'not_requested', None), ('proxy', 'target', 407),
            ('blocked', 'target', 403)])
        self.assertNotIn('https://policy.example/feed', self.requests)
        self.assertIn('访问规则 robots.txt · HTTP 403', cli.render(result))
        self.assertIn('目标入口 · HTTP 403', cli.render(result))
        self.assertNotIn('private-', json.dumps(result) + cli.render(result) + self.log.getvalue())

    def test_browser_failure_does_not_report_preliminary_http_200(self):
        with patch('collector.fetch.render', side_effect=cli.Failure('browser', '浏览器异常')):
            row, = asyncio.run(cli.check([source('动态', '/dynamic')]))['sources']
        self.assertEqual((row['stage'], row['status']), ('browser', 'browser'))
        self.assertNotIn('http_status', row)

    def test_conditions_and_limits(self):
        with patch('collector.fetch.render', return_value='<main><a href="/new">动态条目</a></main>'):
            result = asyncio.run(cli.check([
                source('空白', '/empty'), source('过滤', link_contains='/unmatched/'), source('导航', '/nav'),
                source('占位', '/dynamic', mode='static'), source('动态', '/dynamic'),
                source('下限', min_links=9), source('限流', '/slow'), source('未再发起'),
            ]))
        self.assertEqual([r['status'] for r in result['sources']],
                         ['empty', 'empty', 'navigation', 'dynamic', 'ok', 'review', 'limited', 'held'])
        self.assertEqual(result['sources'][4]['method'], 'browser')
        self.assertEqual(self.requests[-1], URL + '/slow')

    def test_reject_output_collision(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / 'check.json'
        before = json.dumps([source('S01')])
        path.write_text(before)
        with self.assertRaises(SystemExit):
            cli.main(['--config', str(path), '--out', str(folder)])
        self.assertEqual(path.read_text(), before)
        self.assertEqual(self.requests, [])
