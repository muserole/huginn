"""Offline excerpts of recurring HTML listing structures."""
from contextlib import closing
import unittest

from collector.page import parse_page
from collector.watch import History, settings


BASE = 'https://news.example.org/'


def links(markup, selector='a'):
    return parse_page(markup, BASE, selector)['links']


class ListingDates(unittest.TestCase):
    def test_repeated_layout_links_share_the_date_of_their_row_only(self):
        markup = """
            <meta property="article:published_time" content="2026-12-30">
            <ul><li><a href="a">2025年统计</a><a href="a">手机端</a>
                    <span>2026-12-31</span></li>
                <li><a href="b">下期</a><span hidden>2026-12-01</span></li>
                <li><a href="c">上期</a><span>2026年12月9日</span></li></ul>"""
        expected = [
            dict(title='2025年统计', url=BASE + 'a', published='2026-12-31'),
            dict(title='下期', url=BASE + 'b'),
            dict(title='上期', url=BASE + 'c', published='2026-12-09'),
        ]
        for selector in ('li a', 'ul', None):
            self.assertEqual(links(markup, selector), expected)

    def test_explicit_labels_in_nested_list_and_card(self):
        markup = """
            <li><a href="2016/12/30/x">Outlook</a>
                <ul><li>Published: July 8, 2008</li><li>Summary: 3 June 2010</li></ul></li>
            <article><h3><a href="b">政策</a></h3><div>发布时间：2026-12-30 19:25:35</div></article>
            <article><span><strong>PUBLISHED:</strong> 2 December 2026</span>
                <h3><a href="c">Release</a></h3></article>"""
        self.assertEqual([item['published'] for item in links(markup)],
                         ['2008-07-08', '2026-12-30T19:25:35', '2026-12-02'])

    def test_link_inside_or_around_a_report_card(self):
        markup = """
            <a href="a"><h2>Energy 2027</h2>
                <p class="m-card__type">Country report — 22 December 2026</p></a>
            <article><a href="b" aria-labelledby="title"></a>
                <a href="b">Topic</a><p id="title">Growth</p>
                <span class="card__meta-item">2 Dec 2026 • 345 pages</span></article>
            <a href="c"><article><h3>Research</h3><p class="bottom-text">
                <span>12 Jan 2026</span><span>•</span><span>55 pages</span></p></article></a>"""
        self.assertEqual(links(markup), [
            dict(title='Energy 2027', url=BASE + 'a', published='2026-12-22'),
            dict(title='Growth', url=BASE + 'b', published='2026-12-02'),
            dict(title='Research', url=BASE + 'c', published='2026-01-12'),
        ])

    def test_time_keeps_source_precision_and_prefers_datetime(self):
        markup = """
            <article><header><time>Dec 15, 2026</time></header><h3><a href="a">A</a></h3></article>
            <article><a href="b"><time datetime="2026-12-15T00:20:30+08:00">Today</time>B</a>
                <time itemprop="dateModified" datetime="2026-12-18"></time></article>
            <article><a href="c">C</a><time datetime="2026-12-12">2026.12.12</time></article>"""
        self.assertEqual([item['published'] for item in links(markup)],
                         ['2026-12-15', '2026-12-14T16:20:30+00:00', '2026-12-12'])

    def test_never_infer_from_title_path_page_or_another_card(self):
        markup = """
            <main><time datetime="2026-12-30"></time>
            <article><a href="2026/01/02">2026-01-03</a></article>
            <article><a href="b"><h3>December 7, 2026</h3></a>
                <span class="card__title">2026-12-07</span></article>
            <article><a href="c">C</a><a href="d">D</a><time>Dec 15, 2026</time></article>
            <article><a href="e">E</a><time>Dec 1, 2026</time><time>Dec 2, 2026</time></article>
            </main>"""
        self.assertEqual(len(links(markup)), 5)
        self.assertFalse(any('published' in item for item in links(markup)))

    def test_featured_report_stays_first_on_page_but_newer_release_sorts_first_in_library(self):
        markup = """
            <article><a href="featured">Featured report</a><time>2 Dec 2026</time></article>
            <article><a href="recent">Later report</a>
                <meta itemprop="datePublished" content="2026-12-16"></article>
            <section class="events"><ul><li><a href="talk">Talk</a>
                <time>2027-01-01</time></li></ul></section>"""
        source, = settings([dict(name='Reports', url=BASE)])
        page = parse_page(markup, BASE, 'a')
        self.assertEqual(page['links'][0]['title'], 'Featured report')
        with closing(History(':memory:')) as history:
            history.record(source, dict(page, status='ok'), 1)
            rows = history.library.search(dict(sort='published'))['items']
            self.assertEqual([r['published'] for r in rows], ['2026-12-16', '2026-12-02', ''])

    def test_two_cards_disagree_about_one_url(self):
        item, = links('<article><a href="a">A</a><time>1 Jan 2026</time></article>'
                      '<article><a href="a">A</a><time>3 Jan 2026</time></article>'
                      '<article><a href="a">A</a><time>1 Jan 2026</time></article>')
        self.assertNotIn('published', item)

    def test_skip_updates_events_partial_and_invalid_dates(self):
        for fragment in (
            '<time itemprop="dateModified" datetime="2026-01-01"></time>',
            '<div class="updated"><time>2026-01-01</time></div>',
            '<span>Updated:</span> <time datetime="2026-01-01"></time>',
            '<div>更新时间：2026-12-31 19:00:00</div>',
            '<time itemprop="startDate">2026-12-31</time>',
            '<span>LLM Meeting</span><time>2026-01-01</time>',
            '<p>Published: December 2026</p>', '<span>04/05/2026</span>',
            '<time>Feb 29, 2026</time>', '<time>2026-02-30</time>',
            '<time>2026-05/07</time>', '<time datetime="2026-12-31T25:00"></time>',
        ):
            with self.subTest(fragment=fragment):
                item, = links(f'<article><a href="a">A</a>{fragment}</article>')
                self.assertNotIn('published', item)

    def test_metadata_links_neither_receive_nor_supply_an_article_date(self):
        markup = """
          <article><h3><a href="paper">Paper</a></h3>
            <a href="paper">Image</a><a class="card__meta-text--link" href="/about/people/editor">Editor</a>
            <ul class="author-list"><li><a href="author">Author</a></li></ul>
            <a class="card__taxonomy-list-link" href="topic">Topic</a>
            <footer><time datetime="31 Dec 2026">/ 31 Dec 2026</time></footer></article>
          <article><a href="brief">Brief</a><span class="author-list__author">
            <p><a href="bio">Writer</a></p></span>
            <time datetime="2026-12-07T12:00:00Z">December 2026</time></article>
          <article><a class="item-link" href="post"><div class="title">Post</div>
            <div class="date">Dec 27, 2026</div></a>
            <div class="category"><a href="press">Press</a></div>
            <ul class="tags"><li><a href="tag">Market</a></li></ul></article>
          <article><a href="undated">Report</a>
            <a rel="author" href="writer" itemprop="datePublished" content="2026-01-13">Writer <time>2026-01-13</time></a></article>"""
        dated = {row['url']: row['published'] for row in links(markup) if 'published' in row}
        self.assertEqual(dated, {BASE + 'paper': '2026-12-31', BASE + 'brief': '2026-12-07T12:00:00+00:00',
                                 BASE + 'post': '2026-12-27'})

    def test_unmarked_second_link_and_date_conflicts_still_fail_closed(self):
        for extra in ('<a href="other">Other paper</a>', '<time>2026-12-01</time>',
                      '<a class="card__meta-text--link" href="other">Other paper</a>'):
            markup = f'''<article><h3><a href="a">Report</a></h3><a rel="author" href="b">Author</a>
                         <time>Dec 22, 2026</time>{extra}</article>'''
            self.assertNotIn('published', links(markup, 'h3 a')[0])

    def test_date_badges_above_titles_exclude_updates_and_events(self):
        for label, expected in [('Data insight', '2026-12-22'), ('Updated', None), ('Event', None)]:
            markup = f'''<div class="card"><div class="eyebrow">
               <div class="badge"><span class="badge-text">{label}</span></div>
               <div class="badge"><span class="badge-text">Dec. 22, 2026</span></div></div>
               <a href="post">Insight</a></div>'''
            self.assertEqual(links(markup)[0].get('published'), expected)

    def test_ordinal_days_only_in_standalone_card_footer(self):
        for text, day in [('9th of November 2026', '2026-11-09'), ('21st of July 2026', '2026-07-21'),
                          ('2nd of July 2026', '2026-07-02'), ('3rd of July 2026', '2026-07-03'),
                          ('13th of June 2026', '2026-06-13'), ('11st of June 2026', None),
                          ('31st of June 2026', None), ('Updated 9th of November 2026', None)]:
            card = f'''<a href="report"><div class="card-body"><h3>Report</h3>
                       <p><small>{text}</small></p></div></a>'''
            self.assertEqual(links(card)[0].get('published'), day)
            self.assertNotIn('published', links(card.replace('card-body', 'description'))[0])
            self.assertNotIn('published', links(card.replace('<small>', '<small itemprop="dateModified">'))[0])
