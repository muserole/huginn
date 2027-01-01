import unittest

from collector.common import Failure
from collector.page import needs_browser, parse_page


URL = "https://bank.example.org/news/2026/"


class PageTests(unittest.TestCase):
    def test_related_event_date_does_not_date_the_whole_page(self):
        markup = """<main><article>年度研讨会<section>
          <mnt-card class="mnt-content-card">
            <mnt-link href="/2026/">会议</mnt-link>
            <div class="date"><time datetime="August 27, 2026">8月27日</time></div>
          </mnt-card></section></article></main>"""
        page = parse_page(markup, URL, 'main article')
        self.assertEqual(page['published'], '')
        self.assertIn('8月27日', page['text'])
        meta = '<meta name="datePublished" content="2026-07-11">'
        self.assertEqual(parse_page(meta + markup, URL, 'main article')['published'], '2026-07-11')

    def test_main_content_and_meta(self):
        result = parse_page("""
          <head><meta charset="iso-8859-1"><title>研究动态 &amp; 数据</title>
            <meta name="description" content="央行    公开简报">
            <meta property="article:published_time" content="2026-06-03T08:20:09Z">
          </head><body>
          <header>跳过</header>
          <main><article>
            <h1>新闻</h1><p>国内<strong>生产</strong>总值增长
              3%。<br>发布会</p>
            <time datetime="2026-06-05">6 月 5 日</time>
            <ul><li>A <em>policy</em> brief</li><li>观点二</li></ul>
            <table><thead><tr><th>类别</th><th>数值</th></tr></thead>
              <tbody><tr><td>CPI</td><td>2%</td></tr></tbody></table>
            <p>结论。</p></article>
          </main><footer>跳过</footer>
          </body>""", URL)
        self.assertEqual(result["title"], "研究动态 & 数据")
        self.assertEqual(result["text"], "新闻\n国内生产总值增长 3%。\n发布会\n6 月 5 日\n"
                         "A policy brief\n观点二\n类别 数值\nCPI 2%\n结论。")
        self.assertEqual(result["tables"], [[["类别", "数值"], ["CPI", "2%"]]])
        self.assertEqual(result["published"], "2026-06-03T08:20:09Z")
        self.assertEqual(result["description"], "央行 公开简报")

    def test_only_visible_content(self):
        result = parse_page("""
          <nav>Skip</nav><h1>报告</h1><style>p{}</style>
          <div style="color: blue; Display: none !important">Ignore</div>
          <p>新<script>alert(42)</script>消<!--hidden-->息</p><template>Wait</template>
          <div aria-hidden="true"><a href="/bad">Ignore</a></div>
          <div hidden>secret</div><time datetime="2026-01-02">今天</time>""", URL)
        self.assertEqual(result["text"], "报告\n新消息\n今天")
        self.assertEqual(result["title"], "报告")
        self.assertEqual(result["links"], [])
        self.assertEqual(result["published"], "2026-01-02")

    def test_preserve_line_breaks_and_avoid_guessing_index_date(self):
        result = parse_page("""
          <a href="rates">Policy<br>rates</a>
          <pre>2025 3%
2026 4%</pre><time datetime="2025">2025</time> <time datetime="2026">2026</time>
          """, URL)
        self.assertEqual(result["links"][0]["title"], "Policy rates")
        self.assertIn("2025 3%\n2026 4%", result["text"])
        self.assertEqual(result["published"], "")

    def test_css_multiple_matches_nested_without_duplicates(self):
        raw = """<p>Other</p><div id="list">
                 <article><a href="a">First</a></article>
                 <article><a href="b">Second</a></article></div><p>Offtopic</p>"""
        result = parse_page(raw, URL, "#list article, #list a")
        self.assertEqual(result["text"], "First\nSecond")
        self.assertEqual(len(result["links"]), 2)
        self.assertEqual(parse_page(raw, URL, "a[href=b]")["links"],
                         [{"title": "Second", "url": URL + "b"}])

    def test_missing_hidden_or_invalid_css(self):
        for selector in ["", "article[", "::before", "#missing", "p"]:
            with self.subTest(selector=selector), self.assertRaises(Failure) as problem:
                parse_page("<p hidden>invisible</p>", URL, selector)
            self.assertEqual(problem.exception.kind, "layout")

    def test_links_are_references_only(self):
        result = parse_page("""
          <base href="/docs/">
          <a href="release?id=4&amp;UTM_SOURCE=x&amp;kind=Q%2B1#summary">标题</a>
          <a href="/docs/release?id=4&amp;kind=Q%2B1&amp;fbclid=4">第二次</a>
          <a href="../report.pdf"><img alt="报告"></a>
          <a href="//other.example.org/abc" aria-label="外部"></a>
          <a href="#local">fragment</a><a href="/download?%74oken=secret">private</a>
          <a href="https://user:secret@bank.example.org/">login</a>
          <a href="javascript:alert(1)">JS</a><a href="data:,test">Data</a>
          <a href="https://[invalid">malformed</a><a href="file:///tmp">Local</a>
          """, URL)
        self.assertEqual(result["links"], [
            {"title": "标题", "url": "https://bank.example.org/docs/release?id=4&kind=Q%2B1"},
            {"title": "报告", "url": "https://bank.example.org/report.pdf"},
            {"title": "外部", "url": "https://other.example.org/abc"},
        ])
        other = parse_page('<base href="https://other.example.org/"><a href="x">X</a>', URL)
        self.assertEqual(other["links"][0]["url"], URL + "x")

    def test_browser_hints(self):
        script = '<script src="bundle.js"></script>'
        for tag in ["<div id='root'></div>", "<h1>News</h1><div id='app'></div>",
                    "<main>Loading results...</main>", "<div>正在加载…</div>",
                    "<main>Please enable JavaScript.</main>"]:
            with self.subTest(tag=tag):
                self.assertTrue(needs_browser(tag + script, parse_page(tag + script, URL)))
        for raw in ["", "<main>Done</main>" + script,
                    "<article>Loading the economy with debt</article>" + script,
                    "<p>No results</p>", "<article>消息</article>" + script]:
            with self.subTest(raw=raw):
                self.assertFalse(needs_browser(raw, parse_page(raw, URL)))
