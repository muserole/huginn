"""Manager and storage integration. Every network boundary is mocked."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from collector.manager import Manager
from collector.sessions import Sessions
from collector.watch import History, cycle, identity


WEB = dict(name='研究所', url='https://research.example.org/papers', interval_minutes=1)
RSS = dict(kind='rss', name='研究通讯', url='https://news.example.org/feed',
           category='宏观经济', interval_minutes=1)
MAIL = dict(kind='mail', name='订阅邮箱', interval_minutes=1, host='imap.example.org',
            username='demo@example.org', secret_env='HUGINN_MAIL_TEST',
            rules=[dict(channel='followup', keyword='补查'), dict(channel='mail', keyword='经济')])
FIRST = dict(title='利率研究', url=WEB['url'] + '/first')
SECOND = dict(title='国际贸易研究', url=WEB['url'] + '/second')


def rss(*ids):
    return dict(status='ok', method='rss', items=[
        dict(channel='rss', external_id=str(i), title=f'研究第{i}期', text=f'摘要{i}',
             content_kind='summary', url=f'https://news.example.org/{i}') for i in ids])


def mail(uid, ticket=None):
    item = dict(channel='followup' if ticket else 'mail', external_id=f'46:{uid}',
                title=f'经济通讯私有标题{uid}', text='私有邮件正文', content_kind='full')
    if ticket:
        item['failure_id'] = ticket
    return dict(status='ok', method='imap', items=[item], cursor=dict(uidvalidity=46, uid=uid))


class Channels(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.root / 'sources.json'
        self.database = self.root / 'state.sqlite3'
        self.notices = []
        self.clock = self.enterContext(patch('collector.manager.time'))
        self.clock.time.return_value = 10000

        async def clocked(history, sources, on_event=None):
            return await cycle(history, sources, clock=self.clock.time, on_event=on_event)

        self.enterContext(patch('collector.manager.cycle', clocked))
        # No socket or TLS setup is needed when all collectors are mocked.
        self.enterContext(patch('httpx.AsyncClient'))
        for module in ('watch', 'trial'):
            for name in ('fetch_feed', 'fetch_mail', 'fetch_page', 'enrich'):
                mock = self.enterContext(patch(f'collector.{module}.{name}'))
                setattr(self, module + '_' + name, mock)

    def open_manager(self, *rows):
        if hasattr(self, 'history'):
            self.history.close()
        if rows:
            self.config.write_text(json.dumps(rows), encoding='utf-8')
        self.history = self.enterContext(closing(History(self.database)))
        self.history.sessions = Sessions()
        self.manager = Manager(self.config, self.history, notify=self.notices.append)

    async def call(self, action, **fields):
        return await self.manager.dispatch(dict(action=action, version=self.manager.catalog.version, **fields))

    async def preview(self, src):
        key = (await self.call('test', source=src))['job']
        self.assertTrue(await self.manager.step())
        return (await self.call('result', job=key))['result']

    async def test_opml_preview_and_disabled_import(self):
        self.open_manager(dict(WEB, enabled=False),
                          dict(RSS, enabled=False, url='https://NEWS.example.org:443/feed'))
        xml = '''<opml><body><outline text="金融">
          <outline title="研究通讯" xmlUrl="https://news.example.org/feed"/>
          <outline title="别名" xmlUrl="https://NEWS.example.org:443/feed"/>
          <outline title="研究所" xmlUrl="https://finance.example.org/feed"/>
          <outline title="副本" xmlUrl="https://finance.example.org/feed"/>
          <outline title="研究所" xmlUrl="https://finance.example.org/second"/>
          <outline title="无效" xmlUrl="https://finance.example.org/private?token=hidden"/>
        </outline></body></opml>'''
        original = self.config.read_bytes()
        result = await self.call('opml', text=xml)
        self.assertEqual(result['skipped'], 4)
        self.assertEqual(self.config.read_bytes(), original)
        first, second = result['sources']
        self.assertEqual(len({WEB['name'], first['name'], second['name']}), 3)
        self.assertEqual(first['category'], '金融')
        self.assertNotIn('hidden', str(result))
        state = await self.call('import_feeds', sources=[dict(first, enabled=True), second])
        self.assertEqual(len(state['sources']), 4)
        self.assertTrue(all(not s['enabled'] for s in state['sources']))
        with self.assertRaises(ValueError):
            await self.call('import_feeds', sources=[first])
        alias = dict(first, name='其他名称', url='https://FINANCE.example.org:443/feed')
        with self.assertRaises(ValueError):
            await self.call('import_feeds', sources=[alias])
        self.open_manager()
        self.assertEqual((await self.call('opml', text=xml))['sources'], [])
        await self.call('schedule', running=True)
        self.assertFalse(await self.manager.step())
        self.watch_fetch_feed.assert_not_awaited()

    async def test_previews_leave_live_documents_cursor_and_events_untouched(self):
        self.open_manager(RSS, MAIL)
        self.trial_fetch_feed.return_value = rss(1, 2)
        self.trial_fetch_mail.return_value = mail(5)
        for src, method, count in [(RSS, 'rss', 2), (MAIL, 'imap', 1)]:
            result = await self.preview(src)
            self.assertEqual((result['status'], result['method'], result['count']), ('ok', method, count))
            self.assertNotIn('私有邮件正文', str(result))
            with self.assertRaises(ValueError):
                await self.call('verify', name=src['name'])
        self.assertIsNone(self.history.library.cursor(identity(self.manager.find(MAIL['name']))))
        self.assertEqual((await self.call('library'))['total'], 0)
        state = await self.call('state')
        self.assertTrue(all(s['status'] == 'pending' for s in state['sources']))
        self.assertEqual(state['total_events'], 0)
        self.watch_fetch_feed.assert_not_awaited()
        self.watch_fetch_mail.assert_not_awaited()

    async def test_rss_baseline_update_and_single_new_notification(self):
        self.open_manager(RSS)
        updated = rss(1, 2)
        updated['items'][0]['text'] = '修订摘要'
        self.watch_fetch_feed.side_effect = [rss(1), updated, updated]
        await self.call('schedule', running=True)
        await self.manager.step()
        self.assertEqual((await self.call('library', channel='rss'))['total'], 1)
        self.assertFalse(self.notices)
        for _ in range(2):
            self.clock.time.return_value += 61
            await self.manager.step()
        self.assertEqual((await self.call('library', channel='rss', category='宏观经济'))['total'], 2)
        self.assertEqual((await self.call('library', q='修订摘要'))['total'], 1)
        self.assertEqual([(e['channel'], e['title']) for e in self.notices], [('rss', '研究第2期')])
        doc = await self.call('document', id=self.notices[0]['document_id'])
        self.assertEqual((doc['content_kind'], doc['text']), ('summary', '摘要2'))

    async def test_first_success_after_outage_is_still_an_rss_baseline(self):
        self.open_manager(RSS)
        self.watch_fetch_feed.side_effect = [dict(status='network', message='断网'), rss(1, 2)]
        await self.call('schedule', running=True)
        await self.manager.step()
        self.clock.time.return_value += 360
        await self.manager.step()
        self.assertEqual((await self.call('library'))['total'], 2)
        self.assertEqual([e['kind'] for e in self.notices], ['unavailable', 'recovered'])

    async def test_mail_cursor_survives_failure_preview_and_restart(self):
        self.open_manager(MAIL)
        self.watch_fetch_mail.side_effect = [mail(41), dict(status='network', message='暂时不可用'), mail(42)]
        await self.call('schedule', running=True)
        await self.manager.step()
        self.assertIsNone(self.watch_fetch_mail.await_args.args[1])
        self.trial_fetch_mail.return_value = mail(99)
        await self.preview(MAIL)
        self.clock.time.return_value += 61
        await self.manager.step()
        self.open_manager()
        self.clock.time.return_value += 360
        await self.manager.step()
        for call in self.watch_fetch_mail.await_args_list[1:]:
            self.assertEqual(call.args[1], dict(uidvalidity=46, uid=41))
        self.assertEqual(self.watch_fetch_mail.await_count, 3)
        self.assertEqual(self.history.library.cursor(identity(self.manager.sources[0])), dict(uidvalidity=46, uid=42))
        self.assertEqual((await self.call('library', channel='mail'))['total'], 2)
        state = await self.call('state')
        self.assertNotIn('私有', str(state))
        self.assertNotIn('私有', str(self.notices))
        archived = await self.call('document', id=self.notices[-1]['document_id'])
        self.assertEqual(archived['text'], '私有邮件正文')

    async def test_text_page_stores_the_document_without_enrichment(self):
        self.open_manager(dict(WEB, track='text'))
        self.watch_fetch_page.return_value = dict(status='ok', title='货币政策声明', text='声明全文',
                                                published='2026-01-02', url=WEB['url'])
        await self.call('schedule', running=True)
        await self.manager.step()
        self.watch_enrich.assert_not_awaited()
        doc, = (await self.call('library', channel='web'))['items']
        self.assertEqual((doc['content_kind'], doc['published']), ('full', '2026-01-02'))
        self.assertEqual((await self.call('document', id=doc['id']))['text'], '声明全文')

    def seed_legacy(self):
        # Shape and identity from the web-only release, before the documents table existed.
        src = dict(name=WEB['name'], track='links', url=WEB['url'])
        meta = dict(src, status='ok', last_checked=1000, last_success=1000, next_check=1060,
                    failures=0, message='', sample=[FIRST], count=1)
        snapshot = dict(track='links', count=1, history=[[FIRST['url'], FIRST['title']]])
        event = dict(kind='added', title='旧版事件', source=WEB['name'], url=FIRST['url'],
                     at='1970-01-01T00:16:40+00:00')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('CREATE TABLE pages (id TEXT PRIMARY KEY, meta TEXT, snapshot TEXT)')
            db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY, data TEXT)')
            db.execute('INSERT INTO pages VALUES (?,?,?)', (json.dumps(src, ensure_ascii=False, sort_keys=True),
                                                           json.dumps(meta), json.dumps(snapshot)))
            db.execute('INSERT INTO events(data) VALUES (?)', (json.dumps(event),))

    async def test_old_links_enriched_and_failure_connected_to_followup(self):
        self.seed_legacy()
        source = dict(WEB, fulltext=True, detail_limit=2)
        self.open_manager(source)
        listing = dict(status='ok', links=[FIRST, SECOND])
        full = dict(FIRST, status='ok', text='第一篇全文')
        self.trial_fetch_page.return_value = dict(listing)
        self.trial_enrich.return_value = [full]
        self.assertEqual((await self.preview(source))['detail'], '第一篇全文')
        self.assertEqual(self.trial_enrich.await_args.args[0]['detail_limit'], 1)
        self.assertEqual((await self.call('library'))['total'], 0)
        self.watch_fetch_page.side_effect = lambda *_: dict(listing)
        attempted = []

        async def details(src, page, access, wanted):
            attempted.append([link['url'] for link in page['links'] if wanted(link['url'])])
            if len(attempted) == 1:
                return [full, dict(SECOND, status='timeout')]
            return [dict(SECOND, status='ok', text='第二篇全文')] if attempted[-1] else []

        self.watch_enrich.side_effect = details
        await self.call('schedule', running=True)
        await self.manager.step()
        state = await self.call('state')
        self.assertEqual([e['title'] for e in state['events']], [SECOND['title'], '旧版事件'])
        ticket, = state['failures']
        self.assertEqual((ticket['part'], ticket['url']), ('article', SECOND['url']))
        self.assertEqual((await self.call('library', channel='web'))['total'], 2)
        await self.call('save', source=MAIL)
        self.watch_fetch_mail.return_value = mail(71, ticket['failure_id'])
        await self.manager.step()
        self.assertEqual((await self.call('state'))['failures'][0]['supplement_count'], 1)
        note, = (await self.call('library', channel='followup'))['items']
        self.assertEqual((await self.call('document', id=note['id']))['failure']['url'], SECOND['url'])
        await self.call('batch', names=[MAIL['name']], changes=dict(enabled=False))
        self.clock.time.return_value += 61
        await self.manager.step()  # No repeat of the full article or the cooling-down item.
        self.clock.time.return_value += 901
        await self.manager.step()
        self.assertEqual(attempted, [[FIRST['url'], SECOND['url']], [], [SECOND['url']]])
        self.assertFalse((await self.call('state'))['failures'])
        self.assertIsNotNone((await self.call('document', id=note['id']))['failure']['recovered_at'])
        self.assertCountEqual([d['excerpt'] for d in (await self.call('library', channel='web'))['items']],
                              ['第一篇全文', '第二篇全文'])
