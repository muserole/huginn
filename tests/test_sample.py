"""Checks for offline sample reports and production configuration labels."""
import json
import unittest
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from collector.sample import showcase
from collector.watch import settings


CATEGORIES = {'宏观经济', '金融', '可持续金融', '人工智能'}


class SampleTests(unittest.TestCase):
    def test_configuration(self):
        path = Path(__file__).resolve().parents[1] / 'sources.json'
        sources = settings(json.loads(path.read_text(encoding='utf-8')))
        self.assertEqual({s['category'] for s in sources}, CATEGORIES)
        self.assertTrue(all(s['institution'] for s in sources))

    def test_showcase_dimensions_and_dates(self):
        report = showcase()
        sources = {s['name']: s for s in report['sources']}
        self.assertTrue(report['demo'])
        self.assertEqual(len(sources), len(report['sources']))
        self.assertEqual(len(sources), 24)
        self.assertEqual(len({s['institution'] for s in sources.values()}), 12)
        self.assertEqual(Counter(s['category'] for s in sources.values()),
                         {category: 6 for category in CATEGORIES})
        events = report['events']
        self.assertEqual(report['total_events'], len(events))
        self.assertEqual([e['id'] for e in events], list(range(len(events), 0, -1)))
        dates = [datetime.fromisoformat(e['at']) for e in events]
        now = datetime.fromisoformat(report['generated_at'])
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertLessEqual(dates[0], now)
        self.assertTrue(timedelta(days=8) <= now - dates[-1] <= timedelta(days=12))
        content = [e for e in events if e['kind'] in ('added', 'changed', 'retitled')]
        self.assertEqual(len(content), 44)
        self.assertEqual(len(events) - len(content), 12)
        self.assertEqual(Counter(e['kind'] for e in events),
                         dict(added=36, changed=4, retitled=4, unavailable=7, verification=1, recovered=4))
        self.assertEqual(len(content), len({e['title'] for e in content}))
        self.assertEqual(sum(now - datetime.fromisoformat(e['at']) < timedelta(days=1)
                             for e in content), 15)
        for event in events:
            source = sources[event['source']]
            for field in ('category', 'institution'):
                self.assertEqual(event[field], source[field])
            self.assertTrue(urlsplit(event['url']).hostname.endswith('.example.org'))
            if event['kind'] in ('changed', 'retitled'):
                self.assertNotEqual(event['before'], event['after'])
        for entry in content:
            self.assertLessEqual(entry['at'], sources[entry['source']]['last_success'])

    def test_browser_sessions_wait_pause_and_resume(self):
        report = showcase()
        sources = report['sources']
        self.assertEqual(Counter(s['status'] for s in sources),
                         dict(ok=20, verification=1, blocked=2, limited=1))
        self.assertTrue(all(type(s['session']) is bool for s in sources))
        sessions = [s for s in sources if s['session']]
        self.assertCountEqual([s['status'] for s in sessions], ['verification', 'blocked', 'ok'])
        for source in sources:
            self.assertNotIn('manual_at', source)
            if source['status'] in ('verification', 'blocked'):
                self.assertIsNone(source['next_check'])
                self.assertLess(source['last_success'], source['last_checked'])
            else:
                self.assertGreater(source['next_check'], report['generated_at'])
        self.assertFalse(any('manual' in event for event in report['events']))
        waiting, = (s for s in sessions if s['status'] == 'verification')
        event, = (e for e in report['events'] if e['kind'] == 'verification')
        self.assertEqual((event['source'], event['at']), (waiting['name'], waiting['last_checked']))
        restored, = (s for s in sessions if s['status'] == 'ok')
        history = [e for e in report['events'] if e['source'] == restored['name']
                   and e['kind'] in ('unavailable', 'recovered')]
        self.assertEqual([e['kind'] for e in history], ['recovered', 'unavailable'])
        self.assertLessEqual(history[0]['at'], restored['last_success'])
