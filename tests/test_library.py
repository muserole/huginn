"""Exercise the SQLite ledger, document library and exports with synthetic records only."""
import json
import sqlite3
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

from collector import mailbox
from collector.watch import History, identity, settings, stamp
from monitor import publish


ARTICLE = 'https://papers.example/research/42'
LINK = dict(url=ARTICLE, title='新一期报告')
LIST = dict(status='ok', links=[LINK])
BODY = '第一段\n' + '金融稳定与信贷政策。' * 100 + '\n最后一段'
DATE = '2026-12-03T12:00:00-05:00'
SENDER = 'research@vendor.example'


def detail(status='ok', **extra):
    return dict(LIST, details=[dict(LINK, status=status, text=BODY if status == 'ok' else '',
                                    published=DATE if status == 'ok' else '', **extra)])


def mail_item(identifier, channel='mail', ticket=None):
    return dict(channel=channel, external_id=identifier, failure_id=ticket,
                title='私有邮件标题 ' + identifier, text='私有邮件正文 ' + identifier,
                url='https://mail.example/reference', sender=SENDER, published=DATE)


def mail_batch(uid, *items):
    return dict(status='ok', method='imap', items=list(items), cursor=dict(uidvalidity=123, uid=uid))


def feed_item(identifier, **changes):
    return dict(dict(channel='rss', external_id=identifier, title='订阅标题 ' + identifier,
                     text='订阅摘要', content_kind='summary', url=ARTICLE, published=DATE), **changes)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = History(self.folder / 'state.sqlite3')
        self.addCleanup(lambda: self.store.close())
        self.sources = settings([
            dict(name='研究所 · 目录', url='https://papers.example/research', fulltext=True,
                 category='金融', interval_minutes=1),
            dict(name='研究所 · 公告', url='https://papers.example/notice', track='text'),
            dict(name='订阅栏目', kind='rss', url='https://feed.example/rss'),
            dict(name='收件箱', kind='mail', host='imap.example', username='mail-user@example.org',
                 secret_env='HUGINN_MAIL_TEST', rules=[
                     dict(keyword='[补查]', channel='followup', sender=SENDER),
                     dict(keyword='专报', channel='mail'), dict(keyword='巡查', channel='patrol')])
        ])
        self.web, self.text, self.rss, self.mail = self.sources

    def restart(self):
        self.store.close()
        self.store = History(self.folder / 'state.sqlite3')

    def failures(self, sources=None):
        return self.store.report(self.sources if sources is None else sources, 5000)['failures']

    def test_full_web_text_and_article_upgrade_without_downgrade(self):
        lib = self.store.library
        self.store.record(self.text, dict(status='ok', title='公告', text=BODY, published=DATE), 10)
        self.store.record(self.web, LIST, 11)
        notice, = lib.search(dict(q='最后一段'))['items']
        self.assertEqual(lib.document(notice['id'])['text'], BODY)
        self.assertEqual(notice['size'], len(BODY))
        self.assertLess(len(notice['excerpt']), len(BODY))
        link, = lib.search(dict(category='金融'))['items']
        self.assertEqual(link['content_kind'], 'title')
        self.assertTrue(lib.wanted(self.web, identity(self.web), 12)(ARTICLE))
        self.assertEqual(self.store.record(self.web, detail(), 12), [])
        self.assertFalse(lib.wanted(self.web, identity(self.web), 13)(ARTICLE))
        self.store.record(dict(self.web, fulltext=False), LIST, 14)
        doc = lib.document(link['id'])
        self.assertEqual((doc['content_kind'], doc['text'], doc['published']), ('full', BODY, '2026-12-03T17:00:00+00:00'))
        self.assertEqual((doc['collected_at'], doc['updated_at']), (stamp(11), stamp(12)))
        self.assertEqual(lib.search(dict(channel='web'))['total'], 2)

    def test_article_headline_survives_generic_listing_with_new_category(self):
        page = detail()
        page['details'][0]['title'] = '金融稳定的国际比较'
        self.store.record(self.web, page, 10)
        generic = dict(LIST, links=[dict(LINK, title='Read more')])
        self.store.record(dict(self.web, category='国际经济', institution='研究院'), generic, 11)
        doc, = self.store.library.search(dict(category='国际经济', q='国际比较'))['items']
        self.assertEqual(doc['institution'], '研究院')
        self.assertEqual(doc['size'], len(BODY))

    def test_article_retry_scope_and_independent_page_failure(self):
        self.store.record(self.web, detail('limited', retry_after_seconds=2000), 20)
        article, = self.failures()
        self.assertEqual((article['part'], article['url']), ('article', ARTICLE))
        self.assertEqual(self.store.status(self.web)['status'], 'ok')
        self.assertEqual(self.failures([dict(self.web, fulltext=False)]), [])
        self.assertFalse(self.store.library.wanted(self.web, identity(self.web), 2019)(ARTICLE))
        self.assertTrue(self.store.library.wanted(self.web, identity(self.web), 2020)(ARTICLE))
        self.store.record(self.web, dict(status='timeout'), 25)
        self.assertCountEqual([f['part'] for f in self.failures()], ['page', 'article'])
        self.store.record(self.web, LIST, 30)
        self.assertEqual(self.failures(), [article])
        self.store.record(self.web, detail('robots'), 2020)
        again, = self.failures()
        self.assertEqual(again['failure_id'], article['failure_id'])
        self.assertEqual(again['attempts'], 2)
        self.assertFalse(self.store.library.wanted(self.web, identity(self.web), 2020 + 86399)(ARTICLE))
        self.store.record(self.web, detail(), 2020 + 86400)
        self.assertEqual(self.failures(), [])
        self.assertEqual(self.store.library.search(dict(q='最后一段'))['total'], 1)

    def test_rss_imap_and_web_share_library_without_identity_collisions(self):
        self.store.record(self.web, detail(), 1)
        first = feed_item('same-id')
        self.assertEqual(self.store.record(self.rss, dict(status='ok', items=[first]), 2), [])
        refreshed = feed_item('same-id', text='更新后的订阅内容', content_kind='full')
        second = feed_item('another')
        change, = self.store.record(self.rss, dict(status='ok', items=[refreshed, second]), 3)
        self.assertEqual((change['kind'], change['channel'], change['title']), ('added', 'rss', second['title']))
        self.assertEqual(self.store.library.search(dict(channel='rss', q='更新后'))['total'], 1)
        received = mail_batch(8, mail_item('same-id'), mail_item('b', 'patrol'))
        events = self.store.record(self.mail, received, 4)
        self.assertEqual([e['channel'] for e in events], ['mail', 'patrol'])
        self.assertEqual(self.store.record(self.mail, received, 5), [])
        self.restart()
        lib = self.store.library
        self.assertEqual(lib.search({})['total'], 5)
        self.assertEqual(lib.search(dict(channel='mail', q=SENDER))['total'], 1)
        self.assertEqual(lib.document(events[1]['document_id'])['text'], '私有邮件正文 b')
        self.assertEqual(lib.cursor(identity(self.mail)), received['cursor'])
        self.assertEqual(self.store.record(self.mail, mail_batch(10), 6), [])
        self.assertEqual(lib.cursor(identity(self.mail))['uid'], 10)

    def test_followups_duplicate_unknown_late_and_new_incident(self):
        self.store.record(self.web, dict(status='network'), 10)
        first, = self.failures()
        ticket = first['failure_id']
        self.assertRegex(ticket, r'^HUG-[A-F0-9]{16}$')
        self.assertEqual(first['email_subject'], f'[补查] [{ticket}]')
        self.restart()
        self.store.record(self.web, dict(status='blocked'), 20)
        second, = self.failures()
        self.assertEqual(second['failure_id'], ticket)
        self.assertEqual((second['attempts'], second['first_failed_at'], second['last_failed_at']),
                         (2, stamp(10), stamp(20)))
        self.assertEqual(self.failures([dict(self.web, enabled=False)]), [])
        self.assertEqual(self.failures([]), [])

        # The exported subject must round-trip through the IMAP rule and ticket parser.
        header = EmailMessage()
        header['From'] = SENDER
        header['Subject'] = first['email_subject'] + ' 研究结论'
        header['Message-ID'] = '<report-1@vendor.example>'
        with patch.object(mailbox, '_body', return_value=('补查全文', ARTICLE)):
            item = mailbox._item(None, self.mail, 1, 123, header)
        self.assertEqual(item['failure_id'], ticket)
        event, = self.store.record(self.mail, mail_batch(1, item), 21)
        self.assertEqual(self.store.record(self.mail, mail_batch(2, item), 22), [])
        doc = self.store.library.document(event['document_id'])
        self.assertEqual(doc['text'], '补查全文')
        self.assertEqual(doc['failure']['url'], self.web['url'])
        self.assertIsNone(doc['failure']['recovered_at'])
        self.assertEqual(self.failures()[0]['supplement_count'], 1)
        self.assertEqual(self.store.status(self.web)['status'], 'blocked')

        other = ticket[:-1] + ('1' if ticket[-1] == '0' else '0')
        unknown = mail_item('new', 'followup', other)
        regular = mail_item('regular', 'mail', ticket)
        a, b = self.store.record(self.mail, mail_batch(4, unknown, regular), 24)
        for e in (a, b):
            self.assertIsNone(self.store.library.document(e['document_id'])['failure'])
        self.assertEqual(self.failures()[0]['supplement_count'], 1)
        self.store.record(self.web, LIST, 30)
        self.assertEqual(self.failures(), [])
        self.store.record(self.web, dict(status='network'), 40)
        self.restart()
        late = mail_item('late', 'followup', ticket)
        event, = self.store.record(self.mail, mail_batch(5, late), 50)
        self.assertEqual(self.store.library.document(event['document_id'])['failure']['recovered_at'], stamp(30))
        current, = self.failures()
        self.assertNotEqual(current['failure_id'], ticket)
        self.assertEqual((current['attempts'], current['supplement_count']), (1, 0))

    def test_event_write_failure_rolls_back_documents_and_cursor(self):
        self.store.record(self.mail, mail_batch(7, mail_item('first')), 10)
        before = self.store.report(self.sources, 10)
        self.store.db.execute("""CREATE TEMP TRIGGER stop_event BEFORE INSERT ON events
            BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        batch = mail_batch(8, mail_item('second'))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.record(self.mail, batch, 20)
        self.restart()
        self.assertEqual(self.store.report(self.sources, 10), before)
        self.assertEqual(self.store.library.cursor(identity(self.mail))['uid'], 7)
        self.assertEqual(self.store.library.search(dict(q='second'))['total'], 0)
        self.assertEqual(len(self.store.record(self.mail, batch, 30)), 1)
        self.assertEqual(self.store.library.cursor(identity(self.mail))['uid'], 8)

    def test_failure_export_contains_only_active_public_web_incidents(self):
        self.store.record(self.web, detail('missing'), 10)
        self.store.record(self.text, dict(status='timeout', message='页面内部错误详情'), 11)
        self.store.record(self.mail, mail_batch(4, mail_item('example')), 12)
        self.store.record(self.rss, dict(status='ok', items=[feed_item('headline')]), 13)
        self.store.record(self.mail, dict(status='auth', message='邮件访问失败'), 14)
        self.store.record(self.rss, dict(status='network', message='订阅访问失败'), 15)
        report = self.store.report(self.sources, 20)
        publish(self.folder, report)
        path = self.folder / 'failed_pages.json'
        raw = path.read_text(encoding='utf-8')
        exported = json.loads(raw)
        self.assertEqual(exported['schema'], 'huginn.failures.v1')
        self.assertEqual(exported['failures'], report['failures'])
        self.assertCountEqual([row['url'] for row in exported['failures']], [ARTICLE, self.text['url']])
        for marker in ('订阅栏目', '订阅摘要', '订阅标题', '收件箱', '访问失败', '内部错误详情', 'feed.example'):
            self.assertNotIn(marker, raw)
        for file in ('failed_pages.json', 'report.json', 'monitor.html'):
            data = (self.folder / file).read_text(encoding='utf-8')
            for private in ('私有邮件标题', '私有邮件正文', SENDER, self.mail['username'],
                            self.mail['secret_env'], 'mail.example/reference'):
                self.assertNotIn(private, data)
        self.store.record(self.web, detail(), 30)
        self.store.record(self.text, dict(status='ok', text=BODY), 31)
        publish(self.folder, self.store.report(self.sources, 32))
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['failures'], [])
