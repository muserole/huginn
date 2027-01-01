"""Offline extraction of list summaries with no network requests or PDF downloads."""
from contextlib import closing
import unittest

from collector.catalog import Catalog, normalize
from collector.page import parse_page
from collector.watch import History, identity
from upgrade_sources import CONFIG


BASE = dict(name='公开报告', url='https://example.org/', selector='h2 a')
OPTIONS = dict(item_selector='article', summary_selector='.intro')


def page(markup, **changes):
    src = {**BASE, **OPTIONS, **changes}
    return dict(parse_page(markup, src['url'], src['selector'], source=src), status='ok')


class Summaries(unittest.TestCase):
    def test_card_boundaries_include_only_selected_urls(self):
        html = """
          <article><h2><a href="/first">研究甲</a></h2><a href="/author">作者</a>
            <p class="intro">摘要：<b>第一段</b></p><p class="intro" hidden>不显示</p>
            <p class="intro">第二段</p></article>
          <article><h2><a href="/missing">研究乙</a></h2>
            <article><h2><a href="/third">研究丙</a></h2><p class="intro">丙摘要</p></article>
          </article>
          <article><h2><a href="/fourth">研究丁</a><a href="/fifth">研究戊</a></h2>
            <p class="intro">归属不明</p></article>
          <article><h2><a href="/sixth">研究己</a></h2><p class="intro">重复一</p></article>
          <article><h2><a href="/sixth">研究己</a></h2><p class="intro">重复二</p></article>
        """
        links = page(html)['links']
        self.assertEqual([i.get('summary') for i in links],
                         ['第一段 第二段', None, '丙摘要', None, None, None])
        self.assertFalse(any(i.get('summary') for i in
                             page(html, summary_selector=':scope + article .intro')['links']))

    def test_imf_summary_requires_label_and_skips_attachment_notices(self):
        for row in Catalog(CONFIG).rows:
            if row['name'].split()[0] not in ('S08', 'S09'):
                continue
            html = '<article><ul>' + ''.join(
                f'<li><a href="{row["url"]}/issues/{i}">报告 {i}</a>'
                f'<ul><li>Published: July 8, 2026</li><li>{text}</li></ul></li>'
                for i, text in enumerate(['Summary: Economic outlook.', 'Author: someone',
                                          'Summary: Preface (90KB pdf file)',
                                          'Summary: Table of Contents with links to the full text in PDF format'])
            ) + '</ul></article>'
            links = page(html, **row)['links']
            self.assertEqual([i.get('summary') for i in links], ['Economic outlook.', None, None, None])
            self.assertTrue(all(i.get('published') == '2026-07-08' for i in links))

    def test_existing_title_enriched_once_without_reset_or_downgrade(self):
        db = self.enterContext(closing(History(':memory:')))
        original, = normalize([BASE])
        src, = normalize([dict(BASE, **OPTIONS, wait_seconds=2)])
        self.assertEqual(identity(original), identity(src))
        card = '<article><h2><a href="/1">报告</a></h2><p class="intro">简介</p></article>'
        before, after = page(card, summary_selector='.missing'), page(card)
        db.record(original, before, 1)
        self.assertEqual(db.record(src, after, 2), [])
        db.record(src, after, 3)
        db.record(src, before, 4)
        self.assertTrue(db.status(src)['partial'])
        self.assertEqual(db.db.execute('SELECT revision,content_kind,text FROM document_revisions '
                                       'JOIN documents ON document_id=id').fetchall(), [(2, 'summary', '简介')])
        db.record(src, dict(after, details=[dict(url=BASE['url'] + '1', status='ok', text='原文')]), 5)
        db.record(src, after, 6)
        self.assertEqual(db.db.execute('SELECT content_kind,text FROM documents').fetchall(), [('full', '原文')])
        self.assertFalse(db.status(src)['partial'])

    def test_invalid_pairs_and_wait_seconds_are_rejected_before_fetch(self):
        for fields in (dict(summary_selector='p'), dict(item_selector='li'),
                       dict(OPTIONS, item_selector='['), dict(OPTIONS, summary_selector='['),
                       dict(OPTIONS, track='text'), dict(wait_seconds=True), dict(wait_seconds=31, timeout=60),
                       dict(wait_seconds=25), dict(wait_seconds=-1), dict(wait_seconds=1, mode='static'),
                       dict(kind='rss', wait_seconds=1)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                normalize([dict(BASE, **fields)])
        normalize([dict(BASE, wait_seconds=30, timeout=60, session=True, **OPTIONS)])

    def test_separate_issue_summary_follows_only_a_unique_selected_url(self):
        src = next(s for s in Catalog(CONFIG).rows if s['name'].startswith('S18 '))
        issue = '/projections/html/ecb.current'
        markup = f"""
          <main><div class="carousel">
            <a href="/projections/html/ecb.old"><span class="title">旧版</span>2025</a>
            <a href="{issue}">2026<p class="title">本期</p>Read more</a>
          </div>
          <div class="teasers"><div class="lower"><div class="container">
            <div class="box"><div class="content-box"><p>展望</p><a href="{issue}#part1">章节一</a></div></div>
            <div class="box"><div class="content-box"><p>风险</p><a href="{issue}#part2">章节二</a></div></div>
            <div class="box"><div class="content-box"><p>下期预告</p></div></div>
          </div></div></div></main>"""
        links = page(markup, **src)['links']
        self.assertEqual([(r['title'], r.get('summary')) for r in links], [('旧版', None), ('本期', '展望 风险')])
        for fragment in (markup.replace(issue + '#part2', '/elsewhere'), markup.replace(issue + '#', '/other#')):
            self.assertTrue(all('summary' not in r for r in page(fragment, **src)['links']))

    def test_fatf_includes_case_variants_but_not_navigation(self):
        src = next(s for s in Catalog(CONFIG).rows if s['name'].startswith('S84 '))
        markup = '<nav><a href="/publications/virtual-nav.html">目录</a></nav>' + ''.join(
            f'<div class="cmp-teaser__content"><h3 class="cmp-teaser__title">'
            f'<a href="/publications/{name}.html">{name}</a></h3>'
            f'<p class="cmp-teaser__description">摘要 {name}</p></div>'
            for name in ('virtual-assets', 'Virtualassets', 'Defi'))
        links = page(markup, **src)['links']
        self.assertEqual([r['title'] for r in links], ['virtual-assets', 'Virtualassets', 'Defi'])
        self.assertTrue(all(r['summary'] == '摘要 ' + r['title'] for r in links))

    def test_epoch_card_and_unique_label(self):
        src = next(s for s in Catalog(CONFIG).rows if s['name'].startswith('S29 '))
        markup = """<div class="card">
            <a href="/data-insights/first">置顶<div class="topic__title">研究</div>查看更多</a>
            <div class="card-content"><div class="label-base"><p>内容提要</p></div></div>
            </div><a href="/data-insights/second"><span class="title">甲</span>与<span class="title">乙</span></a>"""
        a, b = page(markup, **src)['links']
        self.assertEqual((a['title'], a['summary']), ('研究', '内容提要'))
        self.assertEqual(b['title'], '甲与乙')
        self.assertNotIn('summary', b)

    def test_save_body_selector_without_following_articles(self):
        original, = normalize([BASE])
        src, = normalize([dict(original, detail_selector='main .body')])
        self.assertFalse(src.get('fulltext'))
        self.assertEqual(identity(original), identity(src))
        for fields in (dict(track='text'), dict(kind='rss'), dict(detail_limit=1),
                       dict(detail_selector='['), dict(url=next(
                           s['url'] for s in Catalog(CONFIG).rows if s['name'].startswith('S52 ')))):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                normalize([{**BASE, 'detail_selector': 'main', **fields}])
