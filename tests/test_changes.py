import json
import unittest
from copy import deepcopy

from collector.changes import compare
from collector.common import Failure


def page(*items):
    return {"status": "ok", "links": [
        {"url": "https://example.org/" + path, "title": title} for path, title in items
    ]}


class ChangeTests(unittest.TestCase):
    def test_baseline_first_title_and_filter(self):
        data = page(("papers/1", "报告  一"), ("papers/1", "查看"), ("news/1", "消息"))
        data["links"].extend([{}, {"url": "/papers/2", "title": "\n"}, None])
        source = {"link_contains": "/papers/"}
        baseline, changes = compare(source, None, data)
        self.assertEqual(baseline["count"], 1)
        self.assertEqual(changes, [])
        self.assertEqual(compare(source, baseline, page(("papers/1", "报告 一")))[1], [])

    def test_removal_reorder_return_and_rename(self):
        one, two = ("a", "甲"), ("b", "乙")
        baseline, _ = compare({}, None, page(one, two))
        for items in [(two, one), (two,), (one, two)]:
            baseline, changes = compare({}, json.loads(json.dumps(baseline)), page(*items))
            self.assertEqual(changes, [])
            self.assertEqual(baseline["count"], len(items))
        saved = deepcopy(baseline)
        updated, changes = compare({}, baseline, page(("a", "修订"), ("c", "丙"), two))
        self.assertEqual(saved, baseline)
        self.assertEqual(changes, [
            {"kind": "retitled", "title": "修订", "url": "https://example.org/a",
             "before": "甲", "after": "修订"},
            {"kind": "added", "title": "丙", "url": "https://example.org/c"},
        ])
        self.assertEqual(compare({}, updated, page(("a", "修订")))[1], [])

    def test_recent_history_survives_json_roundtrip(self):
        initial = page(*[(str(i), "报告") for i in range(5000)])
        baseline, _ = compare({}, None, initial)
        recent, _ = compare({}, baseline, page(("0", "报告"), ("5000", "新报告")))
        self.assertEqual(len(recent["history"]), 5000)
        saved = json.loads(json.dumps(recent, sort_keys=True))
        _, changes = compare({}, saved, page(("0", "报告"), ("1", "报告"), ("5000", "新报告")))
        self.assertEqual([entry["url"] for entry in changes], ["https://example.org/1"])

    def test_too_many_links_after_filtering_and_deduplication(self):
        source = {"link_contains": "/papers/"}
        current = page(*[("papers/" + str(i), "报告") for i in range(5000)],
                       ("papers/1", "重复"), ("news", "无关"))
        baseline, _ = compare(source, None, current)
        self.assertEqual(baseline["count"], 5000)
        saved = deepcopy(baseline)
        current["links"].append({"url": "https://example.org/papers/5000", "title": "超限"})
        for previous in (None, baseline):
            with self.assertRaises(Failure) as raised:
                compare(source, previous, current)
            self.assertEqual(raised.exception.kind, "layout")
            self.assertIn("5000", raised.exception.detail)
        self.assertEqual(baseline, saved)

    def test_whitespace_and_text_excerpt(self):
        source = {"track": "text", "url": "https://example.org"}
        data = {"text": "\t经济\n  展望  ", "title": "研究"}
        baseline, changes = compare(source, None, data)
        self.assertEqual(changes, [])
        self.assertEqual(baseline["count"], len("经济 展望"))
        self.assertEqual(compare(source, baseline, {"text": "经济 展望"})[1], [])
        a = "开头" * 300 + "利率 1%" + "结尾" * 200
        b = a.replace("1%", "2%")
        old, _ = compare(source, None, {"text": a})
        new, changes = compare(source, old, {"text": b, "title": "研究"})
        self.assertEqual(old["text"], a)
        self.assertEqual(new["text"], b)
        change, = changes
        self.assertEqual(change["kind"], "changed")
        self.assertEqual((change["title"], change["url"]), ("研究", source["url"]))
        for field, value in [("before", "利率 1%"), ("after", "利率 2%")]:
            self.assertIn(value, change[field])
            self.assertLess(len(change[field]), 150)

    def test_text_append_and_truncation(self):
        source = {"track": "text"}
        for start, end in [("经济", "经济增长"), ("经济增长", "经济")]:
            previous, _ = compare(source, None, {"text": start})
            _, changes = compare(source, previous, {"text": end})
            self.assertEqual((changes[0]["before"], changes[0]["after"]), (start, end))

    def test_bad_capture_never_replaces_baseline(self):
        for source, valid, invalid in [
            ({}, page(("a", "甲")), page()),
            ({"link_contains": "papers"}, page(("papers/a", "甲")), page(("other", "乙"))),
            ({"track": "text"}, {"text": "正文"}, {"text": " \t  \n"}),
        ]:
            baseline, _ = compare(source, None, valid)
            saved = deepcopy(baseline)
            for bad in [invalid, {**valid, "status": "blocked"}, {}]:
                with self.subTest(bad=bad), self.assertRaises(Failure) as raised:
                    compare(source, baseline, bad)
                self.assertEqual(raised.exception.kind, "layout")
                self.assertEqual(baseline, saved)
