"""Offline shape checks, not evidence of live website coverage."""
from html import escape
import json
from pathlib import Path
import re
import unittest
from urllib.parse import urljoin, urlsplit

from collector.catalog import Catalog
from collector.changes import compare
from collector.feeds import _items
from collector.json_listings import parse, provider
from collector.page import parse_page


# Synthetic path variants for testing the portable CSS recipes.
PATHS = {
    "S01": "/goutongjiaoliu/113456/113469/5170021/index.html",
    "S02": "./202601/t20260116_1960000.html",
    "S07": "/research/economic-index",
    "S08": "/en/Publications/WEO/Issues/2026/04/01/sample",
    "S09": "/en/Publications/GFSR/Issues/2026/04/01/sample",
    "S10": "/publications/qr-202603",
    "S15": "/eurostat/product?code=2-12012026-ap",
    "S17": "/economic-forecast-and-surveys/economic-forecasts/spring-2026-economic-forecast_en",
    "S18": "/press/projections/html/ecb.projections202603_ecbstaff~abc.en.html",
    "S19": "/press/financial-stability-publications/fsr/html/ecb.fsr202605~abc.en.html",
    "S24": "/eng/singl/newsDataEng/view.do?nttId=10005&menuNo=400423",
    "S25": "/eng/singl/newsDataEng/view.do?nttId=10005&menuNo=400423",
    "S28": "/en/news/sample/",
    "S29": "/data-insights/example",
    "S31": "/en/sample-news/",
    "S32": "/en/news/policy-update",
    "S33": "/en/wonk/new-article",
    "S35": "/reports/energy-and-ai",
    "S36": "/en/Publications/WP/Issues/2025/01/01/example",
    "S38": "/view/journals/001/2026/001/article-A001-en.xml",
    "S39": "/en/Publications/FM/Issues/2026/04/01/sample",
    "S40": "/publications/202612-implementation-reports",
    "S47": "/publications/dp10000",
    "S48": "/voxeu/columns/example",
    "S51": "/publication/example",
    "S55": "/publications/asian-development-outlook-april-2026",
    "S56": "/en/publications/2025/sample.html",
    "S57": "/en/publications/20250001",
    "S58": "/en/publications-and-statistics/publications/scenarios",
    "S59": "/publication/example/",
    "S60": "/publication/recommendations/",
    "S61": "/resources/report/sample",
    "S62": "/publications/research-example/",
    "S63": "/data-insights/publications/report/",
    "S64": "/policy/brief/123.article",
    "S65": "/news-and-events/updates/issb/2026/issb-update-january-2026/",
    "S67": "/reports/sample/",
    "S68": "/publications/sample/",
    "S69": "/publications/brief/",
    "S71": "/publications/2026/brief",
    "S73": "/2026/01/briefing",
    "S75": "/doi/full/10.1080/123456.2026.123456",
    "S76": "/reports/new-outlook",
    "S77": "/publications/sample/",
    "S78": "/publication/sample/",
    "S79": "/publications/policy-briefs/2026/sample",
    "S80": "/publications/global-risks-report-2026/",
    "S81": "/focused-on/economics/sample/",
    "S82": "/eng/news-and-media/press-releases/2026/01/20260101-1/",
    "S83": "/en/News-and-announcements/News/doc?refNo=26PR1",
    "S84": "/en/publications/Fatfrecommendations/example.html",
    "S86": "https://one.oecd.org/document/example",
    "S87": "/article/10086",
    "S93": "/en/publications/gfsr/issues/2026/10/13/sample",
    "M04": "/en/Publications/FM/Issues/2026/04/01/sample",
    "M05": "/publications/paper-179-example",
    "M06": "/publications/working-paper-1407-example",
    "M09": "/press/research-publications/resbull/html/ecb.rb260401~abc.en.html",
    "M10": "/pub/pdf/scpwps/ecb.wp3123~abc.en.pdf",
    "M13": "/econres/notes/feds-notes/example-20260401.htm",
    "M15": "/2026/01/new-report/",
    "M16": "/2026/01/new-report/",
    "M17": "/en/publications/sample_01abcd-en.html",
    "M21": "/english/news_e/news26_e/publ_10feb26_e.htm",
    "M24": "https://documents.worldbank.org/en/publication/documents-reports/documentdetail/123",
    "M51": "/papers/w32000",
    "M61": "/speeches/20261231-example",
    "M62": "/publ/work1234.htm",
    "M63": "/econres/ifdp/sample.htm",
    "M64": "/newsevents/speech/speaker20260101a.htm"
}


# Minimal layouts, including common false positives from the surrounding page.
CALENDAR = ('<div id="calendar"><table class="table-hover release-list">'
            '<tr><td>{entry}</td></tr></table></div>')
LAYOUTS = {
    'S02': '<div class="list-content">{entry}</div><a href="/wzgl/t20230217_1912858.html">联系我们</a>',
    'S07': '<article><h3>{entry}</h3></article>',
    'S84': '<div class="cmp-teaser__content"><h3 class="cmp-teaser__title">{entry}</h3></div>',
    'S11': CALENDAR, 'S12': CALENDAR, 'S22': CALENDAR, 'S23': CALENDAR,
    'S15': '<div class="result-head">{entry}</div>',
    'S18': '<div class="carousel">{entry}</div>',
    'S19': '<div class="carousel">{entry}</div>',
    'S31': '<h3 class="content-title">{entry}</h3>',
    'S32': '<div class="ecl-content-block">{entry}</div>',
    'S34': '<div class="HeroicCallout_content"><a href="/ai-index/2026-report">{entry}</a></div>',
    'S40': '<div class="card-wrapper">{entry}</div>',
    'S46': '<div class="cmp-two-column-container">{entry}</div>',
    'S48': '<a class="c-card__image-wrapper" href="/voxeu/columns/example">图片署名</a>{entry}',
    'S50': '<div id="outputYearpublications"><a href="/publications/">{entry}</a></div>',
    'S53': '<div class="par parsys">{entry}</div>',
    'S54': ('<div class="research-publications-cards"><div>'
            '<div>导航</div><div></div><div>{entry}</div></div></div>'),
    'S55': '<a href="/publications/subscribe">订阅</a><h4>{entry}</h4>',
    'S57': '<h3>{entry}</h3>',
    'S60': '<h3 class="entry-title">{entry}</h3>',
    'S63': '<div class="card">{entry}</div>',
    'S69': '<h5>{entry}</h5>',
    'S70': '<p>{entry}</p>',
    'S71': '<h4>{entry}</h4>',
    'S72': '<a href="/wp-content/uploads/media/doc/example.pdf">{entry}</a>',
    'S74': '<h2 class="full-width-split-banner-component__heading">{entry}</h2>',
    'S83': '<a href="/en/News-and-announcements/News/">全部新闻</a>{entry}',
    'M14': '<div class="fomc-meeting">{entry}</div>',
    'M15': '<div class="post-title"><h3>{entry}</h3></div>',
    'M16': '<div class="post-title"><h3>{entry}</h3></div>',
    'M17': ('<a href="/en/publications/featured_01abcd-en.html">推荐</a>'
            '<div id="oecd-faceted-search-results">{entry}</div>'),
    'M24': '<h3 class="lp__card_title">{entry}</h3>',
    'M63': ('<div class="feds-note"><h5><a href="/econres/ifdp/2026.htm">年份</a></h5>'
            '<div><h5>{entry}</h5></div></div>'),
    'M64': '<a href="/newsevents/speech/archive.htm">讲话归档</a>{entry}',
    'M65': '<dl><dt>{entry}</dt></dl>',
}


class Presets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = Catalog(Path(__file__).resolve().parents[1] / 'sources.json').export_config()

    def test_inventory_and_duplicate_endpoints(self):
        self.assertEqual(len(self.rows), 121)
        self.assertEqual(len({r['url'] for r in self.rows}), len(self.rows))
        self.assertEqual(len({urlsplit(r['url']).hostname for r in self.rows}), 70)
        self.assertEqual([r['name'].split()[0] for r in self.rows[:93]],
                         [f'S{i:02}' for i in range(1, 94)])
        self.assertFalse(any(r['enabled'] for r in self.rows[93:]))
        self.assertEqual(sum(r['enabled'] for r in self.rows), 68)
        self.assertEqual(set(re.findall(r'M[0-9]{2}', ' '.join(r['name'] for r in self.rows))),
                         {f'M{i:02}' for i in range(1, 66)})
        self.assertFalse(any(r.get('session') or r.get('fulltext') for r in self.rows))

    def test_world_bank_working_papers_use_wds_v3(self):
        row = next(r for r in self.rows if r['name'].startswith('S52 '))
        self.assertEqual(row['url'], 'https://search.worldbank.org/api/v3/wds?format=json&rows=15'
                         '&docty=Policy%20Research%20Working%20Paper&srt=docdt&order=desc')

    def test_article_routes_and_navigation(self):
        examples = {
            'S07': ('<a href="/institute/">导航</a>'
                    '<article><a href="/research/team/economics">团队</a>'
                    '<a href="/institute/econ-scenarios">情景</a></article>'
                    '<article><a href="/news/data">数据</a></article>',
                    ['情景', '数据']),
            'S28': ('<a href="/en/topics/">导航</a>'
                    '<article class="top_news_item"><a href="/en/topics/meeting/">会议</a></article>'
                    '<article class="top_news_item"><a href="/en/topics/20261201/">'
                    '<time datetime="2026-12-01">2026.12.01</time>'
                    '<span class="top_news_title">论文</span></a></article>'
                    '<article class="top_news_item"><a href="/en/sympo2026/">研讨会</a></article>'
                    '<article class="top_news_item"><a href="/en/topics/meeting/">会议</a></article>',
                    ['会议', '论文', '研讨会']),
        }
        for key, (markup, expected) in examples.items():
            with self.subTest(key=key):
                row = next(r for r in self.rows if r['name'].startswith(key + ' '))
                page = parse_page(markup, row['url'], row['selector'])
                self.assertEqual([item['title'] for item in page['links']], expected)

    def test_imf_homepage_retains_issue_links_without_campaign_duplicates(self):
        row = self.rows[92]
        home = row['url']
        markup = """<article><ul>
            <li><a href="https://www.imf.org/en/publications/weo/issues/2026/10/13/a?cid=ref">Outlook</a></li>
            <li>[Stability Report</li></ul>
            <p>Summary](https://www.imf.org/en/publications/gfsr/issues/2026/b?cid=home)</p>
            <ul><li>[Fiscal Monitor</li></ul>
            <p>Summary](https://www.imf.org/en/publications/fm/issues/2026/c)</p>
            <ul><li><a href="https://www.imf.org/en/publications/gfsr/issues/2026/b">Other</a></li>
            <li>[Untrusted</li></ul><p>Summary](https://other.org/en/publications/fm/issues/d)</p>
            </article>"""
        items = parse_page(markup, home, row['selector'])['links']
        self.assertEqual([i['title'] for i in items], ['Outlook', 'Stability Report', 'Fiscal Monitor'])
        self.assertFalse(any('cid=' in i['url'] or i.get('published') for i in items))
        other = parse_page(markup, 'https://other.org/en/home', row['selector'])['links']
        self.assertEqual([i['title'] for i in other], ['Outlook', 'Other'])

    def test_imf_curated_topic_matches_only_unique_dated_publication_titles(self):
        row = self.rows[35]
        html = """<article><ul>
          <li>A — March 20, 2026</li><li>B — March 1, 2026</li><li>B — June 1, 2026</li>
          <li>Panel — June 3, 2026</li>
          <li><a href="https://www.imf.org/en/blogs/articles/2023/04/30/x">A</a></li>
          <li><a href="https://www.imf.org/en/publications/wp/issues/b">B</a></li>
          <li><a href="https://www.imf.org/en/news/articles/panel">Panel</a></li>
          </ul></article>"""
        links = parse_page(html, row['url'], row['selector'])['links']
        self.assertEqual([i.get('published') for i in links], ['2026-03-20', None, None])

    def test_synthetic_entry_per_route(self):
        for src in self.rows:
            name, url = src['name'], src['url']
            with self.subTest(name=name):
                if src.get('kind') == 'rss':
                    item, = _items('<rss><channel><item><title>条目</title><link>/new</link>'
                                   '</item></channel></rss>', url)
                    self.assertEqual(item['url'], urljoin(url, '/new'))
                    continue
                site = provider(url)
                if site:
                    link = ('https://documents.worldbank.org/curated/en/42' if site == 'WDS'
                            else 'https://www.nber.org/papers/w42')
                    row = {'title': '条目', 'url': link}
                    data = {'documents': {'D42': row}} if site == 'WDS' else {'results': [row]}
                    page = parse(json.dumps(data), site)
                else:
                    key = name.split()[0]
                    entry = '发布日程'
                    if src['track'] == 'links':
                        path = PATHS[key]
                        link = urljoin(url, path)
                        attr = ' class="m-card"' if key == 'S35' else ''
                        entry = f'<a{attr} href="{escape(path)}">条目</a>'
                    layout = LAYOUTS.get(key, '<article><h2>{entry}</h2></article>')
                    markup = ('<nav><a href="/about">导航</a></nav>'
                              f'<main>{layout.format(entry=entry)}</main>')
                    if src.get('wait_for'):
                        parse_page(markup, url, src['wait_for'])
                    page = parse_page(markup, url, src['selector'])
                snapshot, _ = compare(src, None, page)
                if src['track'] == 'links':
                    self.assertEqual(snapshot['history'], [[link, '条目']])
                else:
                    self.assertIn('发布', snapshot['text'])
                    self.assertNotIn('导航', snapshot['text'])
