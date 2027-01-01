"""Verify boundaries shared by the CLI exporter, UI download and MCP tools."""
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from collector.library import Library, iso
from collector.reader import Reader, client_config


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / '测试 ? #.sqlite3'
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))
        self.lib = Library(self.db)
        self.r = Reader(self.path)
        self.now = int(time.time()) - 10

    def put(self, num, text='', channel='web', source='研究所', source_id=None, **fields):
        src = dict(name=source, kind=channel, category='金融', institution='样例')
        if source_id is not None:
            src['source_id'] = source_id
        item = dict(channel=channel, external_id=str(num), text=text, title='论文 ' + str(num),
                    url=f'https://example.org/{num}', sender='private@example.org', **fields)
        with self.db:
            return self.lib.put(src, item, self.now)[0]

    def test_publication_collection_and_revision_orders_survive_pagination(self):
        ids = [self.put(i, published=day) for i, day in enumerate((
            '2026-12-31T05:00+08:00', 'December 31, 2026', '2026-12-31', '2026-02-30', ''))]
        self.now += 1
        ids.append(self.put(5, published='2026-09-01'))
        self.now += 1
        self.put(0, text='修订', published='2026-12-30T21:00Z')
        for sort, order in [('published', [1, 2, 0, 5, 3, 4]), ('collected', [5, 0, 1, 2, 3, 4]),
                            ('updated', [0, 5, 4, 3, 2, 1])]:
            options = {} if sort == 'published' else {'sort': sort}
            expected = [ids[i] for i in order]
            ui = self.lib.search(options)
            self.assertEqual([d['id'] for d in ui['items']], expected)
            items, cursor = [], None
            for _ in range(len(ids)):
                batch = self.r.search_documents(limit=1, before_revision=cursor, **options)
                items.extend(d['id'] for d in batch['items'])
                cursor = batch['next_before_revision']
            self.assertIsNone(cursor)
            self.assertEqual(items, expected)
        # Date sorting changes neither the update window nor incremental order.
        self.assertEqual([d['id'] for d in self.r.search_documents(since=iso(self.now))['items']], ids[:1])
        self.assertEqual([d['id'] for d in self.r.list_updates()['items']], ids[1:] + ids[:1])
        for sort in ('other', [], None):
            with self.assertRaises(ValueError):
                self.r.search_documents(sort=sort)
            with self.assertRaises(ValueError):
                self.lib.search(dict(sort=sort))

    def test_stale_or_out_of_scope_search_cursor_never_exposes_position(self):
        self.put(1, source='甲', published='2026-02-01')
        self.put(2, source='甲', published='2026-01-31')
        cursor = self.r.search_documents(limit=1)['next_before_revision']
        for opts in (dict(source='乙'), dict(query='不存在'), dict(channel='rss')):
            with self.assertRaisesRegex(ValueError, '分页位置已失效'):
                self.r.search_documents(before_revision=cursor, **opts)
        with self.assertRaisesRegex(ValueError, '分页位置已失效'):
            Reader(self.path, sources=['乙']).search_documents(before_revision=cursor)
        self.put(1, source='甲', text='修订')
        with self.assertRaisesRegex(ValueError, '分页位置已失效'):
            self.r.search_documents(before_revision=cursor)
        self.assertFalse(self.r.search_documents(sort='updated', before_revision=cursor)['items'])

    def test_readonly_missing_file_legacy_db_and_query_validation(self):
        missing = self.root / 'missing.sqlite'
        with self.assertRaises(ValueError):
            Reader(missing).recent()
        self.assertFalse(missing.exists())
        missing.touch()
        with self.assertRaisesRegex(ValueError, '升级'):
            Reader(missing).search_documents()
        self.assertEqual(missing.stat().st_size, 0)
        with self.r._snapshot() as db, self.assertRaises(sqlite3.OperationalError):
            db.execute('DELETE FROM documents')
        for options in [dict(query='x'*300), dict(limit=31), dict(since='yesterday'),
                        dict(since='2026-10-11'), dict(before_revision=-1), dict(limit=True),
                        dict(source_id=None), dict(source_id='src_' + 'A' * 24), dict(source_id='src_123')]:
            with self.assertRaises(ValueError):
                self.r.search_documents(**options)
        for channels in [(), ('unknown',)]:
            with self.assertRaises(ValueError):
                Reader(self.path, channels)

    def test_scope_applies_to_search_reads_updates_and_related_rows(self):
        web = self.put(1, '中文正文')
        public = self.put(1, '同网址', 'rss', '通讯')
        self.put(1, '同名但不同渠道', 'mail')
        patrol = self.put(1, '巡查结果', 'patrol', '专用邮箱')
        self.put(1, '其他巡查', 'patrol', '个人邮箱')
        self.assertEqual([x['id'] for x in self.r.get_document(web)['same_url']], [public])
        self.assertEqual(self.r.search_documents(channel='patrol')['items'], [])
        self.assertEqual(self.r.search_documents(query="' OR 1=1 --")['items'], [])
        private = Reader(self.path, ('patrol',), ('专用邮箱',))
        for batch in [private.search_documents(), private.list_updates(), private.recent()]:
            self.assertEqual([d['id'] for d in batch['items']], [patrol])
            self.assertNotIn('private@example.org', str(batch))
        self.assertEqual(private.get_document(patrol)['same_url'], [])
        self.assertEqual(Reader(self.path, sources=('研究所',)).get_document(web)['same_url'], [])
        with self.assertRaises(ValueError):
            self.r.get_document(patrol)
        with self.assertRaises(ValueError):
            private.get_document(web)
        self.assertEqual(private.search_documents(source='个人邮箱')['items'], [])

    def test_source_id_only_narrows_authorized_rows_and_related_channels_come_first(self):
        web_id, rss_id, mail_id = ['src_' + ch * 24 for ch in 'abc']
        web = self.put(1, source_id=web_id)
        rss = self.put(1, channel='rss', source='通讯', source_id=rss_id)
        self.put(1, channel='mail', source_id=mail_id)
        self.put(2, channel='rss', source='通讯', source_id=rss_id)
        self.put(3, source='新名称', source_id=web_id)
        for i in range(10):
            self.put(1, source=f'同渠道 {i}')
        doc = self.r.get_document(web)
        self.assertEqual(doc['source_id'], web_id)
        self.assertEqual(len(doc['same_url']), 10)
        self.assertEqual([d['id'] for d in doc['same_url'] if d['channel'] != 'web'], [rss])
        self.assertEqual(doc['same_url'][0]['source_id'], rss_id)
        self.assertEqual(self.r.search_documents(source_id=mail_id)['items'], [])
        self.assertEqual(self.r.search_documents(source_id=rss_id, source='研究所')['items'], [])
        limited = Reader(self.path, sources=('研究所',))
        self.assertEqual(limited.search_documents(source_id=rss_id)['items'], [])
        self.assertFalse(limited.get_document(web)['same_url'])
        for page in (limited.search_documents(source_id=web_id), limited.list_updates(), limited.recent()):
            self.assertEqual([row['source_id'] for row in page['items']], [web_id])
        with self.db:
            self.db.execute("UPDATE documents SET url='https://example.org/?token=private'")
            self.db.execute('UPDATE documents SET source_id=NULL WHERE id=?', (web,))
        self.assertFalse(self.r.get_document(web)['same_url'])
        self.assertEqual(self.r.get_document(web)['source_id'], '')
        self.assertEqual(limited.search_documents(source_id=web_id)['items'], [])

    def test_legacy_publication_time_is_read_only_and_independent_of_update_time(self):
        doc_id = self.put(1)
        old = '2025-11-21T00:30:00+08:00'
        with self.db:
            self.db.execute('UPDATE documents SET published=? WHERE id=?', (old, doc_id))
        result = self.r.search_documents(since=iso(self.now), until=iso(self.now + 1))
        for row in (self.r.get_document(doc_id), result['items'][0], self.r.list_updates()['items'][0],
                    self.r.recent()['items'][0]):
            self.assertEqual(row['published'], '2025-11-20T16:30:00+00:00')
            self.assertEqual(row['updated_at'], iso(self.now))
        self.assertEqual(self.db.execute('SELECT published FROM documents').fetchone()[0], old)

    def test_revision_window_with_changes_between_pages(self):
        self.assertFalse(self.r.list_updates()['items'])
        a, b, c = [self.put(n) for n in range(1, 4)]
        first = self.r.list_updates(limit=1)
        self.assertEqual(first['items'][0]['id'], a)
        self.assertTrue(first['has_more'])
        self.put(1, '补全')
        self.put(2, '同秒更新')
        d = self.put(4)
        rest = self.r.list_updates(first['next_after_revision'], first['through_revision'])
        self.assertEqual([v['id'] for v in rest['items']], [c])
        self.assertFalse(rest['has_more'])
        new = self.r.list_updates(rest['next_after_revision'])
        self.assertEqual([v['id'] for v in new['items']], [a, b, d])
        self.assertEqual(self.r.list_updates(new['next_after_revision'])['items'], [])
        self.assertEqual(new['items'][0]['content_kind'], 'full')
        with self.assertRaises(ValueError):
            self.r.list_updates(0, 100000)

    def test_time_filters_versions_and_safe_link(self):
        doc_id = self.put(1, '中文🌍数据', published='1999-12-31')
        doc = self.r.get_document(doc_id, max_chars=3)
        self.assertEqual((doc['text'], doc['next_offset']), ('中文🌍', 3))
        self.assertEqual(self.r.search_documents(since=iso(self.now), until=iso(self.now+1),
                                                  query='数据')['items'][0]['id'], doc_id)
        self.assertEqual(self.r.search_documents(until=iso(self.now))['items'], [])
        self.put(1, '修正后的中文')
        for options in [dict(offset=3, revision=doc['revision']), dict(offset=3), dict(max_chars=12001)]:
            with self.assertRaises(ValueError):
                self.r.get_document(doc_id, **options)
        with self.db:
            self.db.execute("UPDATE documents SET url='https://example.org/?token=redact' WHERE id=?", (doc_id,))
        self.assertEqual(self.r.get_document(doc_id)['url'], '')
        self.assertNotIn('redact', str(self.r.recent()))

    def test_fractional_utc_bounds_keep_their_position_relative_to_whole_seconds(self):
        self.now = 1704067200
        zero = self.put(1)
        self.now += 1
        one = self.put(2)
        midpoint = '2024-01-01T08:00:00.5+08:00'
        for options, expected in (
            (dict(since=midpoint), [one]),
            (dict(until=midpoint), [zero]),
            (dict(since='2024-01-01T00:00:00.000Z', until=midpoint), [zero]),
            (dict(since=midpoint, until='2024-01-01T00:00:00.500001Z'), []),
        ):
            result = self.r.search_documents(**options)
            self.assertEqual([d['id'] for d in result['items']], expected)
        with self.assertRaisesRegex(ValueError, '微秒'):
            self.r.search_documents(since='2024-01-01T00:00:00.0000001Z')
        page = self.r.recent(hours=1, window_end='2024-01-01T09:00:00.5+08:00')
        self.assertEqual(page['window_end'], '2024-01-01T01:00:00.500000+00:00')
        self.assertEqual([d['id'] for d in page['items']], [one])

    def test_client_config_binds_source_names_starting_with_a_dash(self):
        keep = self.put(1, source='-macro')
        self.put(2, source='other')
        client = client_config(self.path, sources=['-macro'])['mcpServers']['huginn']
        # Exercise the shared CLI argument parser without requiring the MCP SDK.
        args = client['args']
        self.assertEqual(args[1], 'serve')
        page = json.loads(subprocess.check_output([client['command'], args[0], 'export', *args[2:]]))
        self.assertEqual(page['sources'], ['-macro'])
        self.assertEqual([d['id'] for d in page['items']], [keep])

    def test_fixed_time_window_closed_bounds_and_cursor(self):
        self.now = 1704067200  # 2024-01-01T00:00:00Z
        start = self.put(1)
        changed = self.put(2)
        self.now += 3600
        last = self.put(3)
        self.put(4, '私密', 'mail')
        self.now += 1
        self.put(5)
        first = self.r.recent(hours=1, limit=1, window_end='2024-01-01T09:00:00+08:00')
        self.assertEqual(first['window_end'], iso(self.now - 1))
        self.assertEqual(first['since'], iso(self.now - 3601))
        self.assertEqual([d['id'] for d in first['items']], [last])
        self.assertTrue(first['has_more'])
        self.now -= 1
        self.assertEqual(self.put(2, '修订内容'), changed)
        self.put(6)
        rest = self.r.recent(hours=1, window_end=first['window_end'],
                             before_revision=first['next_before_revision'])
        self.assertEqual([d['id'] for d in rest['items']], [start])
        self.assertFalse(rest['has_more'])
        self.assertIsNone(rest['next_before_revision'])
        for options in (dict(before_revision=3), dict(window_end=iso(self.now), before_revision=0),
                        dict(window_end='2024-01-01'), dict(window_end='0001-01-01T00:00:00Z')):
            with self.assertRaises(ValueError):
                self.r.recent(**options)

    def test_recent_export_limits_and_cli(self):
        self.now -= 2 * 86400
        self.put(1)
        self.now += 2 * 86400
        self.put(2, '甲乙丙丁')
        self.put(3, '甲乙丙丁')
        self.put(4, '私密', 'mail')
        result = self.r.recent(limit=1, text_chars=3)
        self.assertTrue(result['has_more'])
        self.assertTrue(result['items'][0]['truncated'])
        self.assertEqual(result['items'][0]['text'], '甲乙丙')
        self.assertEqual(len(self.r.recent()['items']), 2)
        cfg = client_config(self.path)['mcpServers']['huginn']
        target = self.root / 'data.json'
        cmd = [cfg['command'], cfg['args'][0], 'export', '--database', str(self.path)]
        subprocess.run(cmd + ['--output', str(target)], check=True, cwd=self.root)
        self.assertEqual(json.loads(target.read_bytes())['items'], self.r.recent()['items'])
        cursor = ['--window-end', result['window_end'], '--before-revision', str(result['next_before_revision'])]
        page = json.loads(subprocess.check_output(cmd + cursor))
        self.assertEqual(page['items'], self.r.recent()['items'][1:])
        self.assertEqual(page['window_end'], result['window_end'])
        self.assertNotEqual(subprocess.run(cmd + cursor + ['--after-revision', '0'],
                                           capture_output=True).returncode, 0)
        data = json.loads(subprocess.check_output(cmd + ['--after-revision', '0', '--text-chars', '0']))
        self.assertEqual(len(data['items']), 3)
        self.assertNotIn('私密', str(data))
        self.assertEqual(data['items'][1]['text'], '')
        for blocked in [self.path, self.root / 'sources.json']:
            self.assertNotEqual(subprocess.run(cmd + ['--output', str(blocked)], capture_output=True).returncode, 0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM documents').fetchone()[0], 4)
