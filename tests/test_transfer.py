"""Configuration transfer uses JSON data only. No sites or mailbox servers are contacted."""
import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from collector.catalog import Catalog, MAX_BYTES
from collector.manager import Manager
from collector.sessions import Sessions
from collector.watch import History


SITE = dict(name='S03 M14 · 公告', url='https://example.org/papers', interval_minutes=10)
FEED = dict(name='S88 M61 · 讲话', kind='rss', url='https://example.org/rss', enabled=False)
MAIL = dict(name='邮件', kind='mail', host='imap.example.org', username='reader@example.org',
            secret_env='HUGINN_MAIL_RESEARCH', rules=[dict(keyword='巡查', channel='patrol')])


class TransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = directory / 'sources.json'
        self.path.write_text(json.dumps([SITE]), encoding='utf-8')
        self.backup = directory / 'sources.json.bak'
        history = self.enterContext(closing(History(directory / 'state.sqlite3')))
        history.sessions = Sessions()
        self.manager = Manager(self.path, history)
        self.catalog = self.manager.catalog

    async def call(self, action, **params):
        params.setdefault('version', self.catalog.version)
        params.setdefault('running', self.manager.running)
        return await self.manager.dispatch(dict(params, action=action))

    async def test_export_preview_append_and_backup(self):
        before, version = self.path.read_bytes(), self.catalog.version
        params = dict(mode='append', text=json.dumps([
            dict(SITE, interval_minutes=30), dict(SITE, name='同址'),
            dict(SITE, name='独立区域', selector='main a', fulltext=True), FEED]))
        plan = await self.call('preview_config', **params)
        self.assertEqual([plan[k] for k in ('total', 'imported', 'enabled', 'skipped', 'overlaps')],
                         [3, 2, 0, 2, 1])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.backup.exists())
        state = await self.call('import_config', **params)
        self.assertEqual(len(state['sources']), 3)
        self.assertEqual(self.backup.read_bytes(), before)
        self.assertEqual(self.catalog.rows[0]['interval_minutes'], 10)
        self.assertTrue(self.catalog.rows[1]['fulltext'])
        self.assertFalse(self.catalog.rows[1]['enabled'])
        self.assertFalse(self.catalog.rows[2]['enabled'])
        self.assertEqual(Catalog(self.path).rows, await self.call('export_config'))
        with self.assertRaises(ValueError):
            await self.call('import_config', version=version, **params)
        current = self.catalog.version
        await self.call('import_config', **params)
        self.assertEqual(current, self.catalog.version)
        self.assertEqual(self.backup.read_bytes(), before)

    async def test_import_rejects_partial_unsafe_and_ambiguous_updates(self):
        bad = ['[]', '{}', '[{"name":"a","name":"b","url":"https://example.org"}]',
               ' ' * (MAX_BYTES + 1), '\ud800', 'not JSON', json.dumps([FEED, FEED])]
        for item in [dict(FEED, url='https://example.org?token=key'), dict(FEED, password='no'),
                     dict(FEED, url='https://example.org?auth_token=private'),
                     dict(FEED, url='https://example.org?oauth-token=private'),
                     dict(FEED, url='https://example.org?oauth_token=private'),
                     dict(FEED, url='https://example.org/refresh_token/private'),
                     dict(SITE, url='https://127.0.0.1/'), dict(SITE, cookie='no'),
                     dict(MAIL, secret_env='PATH'), dict(MAIL, host='not.public.invalid:8888')]:
            bad.append(json.dumps([dict(SITE, name='待收录', selector='main'), item]))
        before = self.path.read_bytes()
        for text in bad:
            with self.assertRaises(ValueError):
                await self.call('import_config', text=text, mode='replace', confirm_replace=True)
            self.assertFalse(self.backup.exists())
            self.assertEqual(self.path.read_bytes(), before)

    async def test_replacement_guards_and_history(self):
        params = dict(mode='replace', text=json.dumps([FEED]))
        with self.assertRaises(ValueError):
            await self.call('import_config', **params)
        await self.call('preview_config', **params)
        params['confirm_replace'] = True
        self.manager.active = SITE['name']
        with self.assertRaises(ValueError):
            await self.call('import_config', **params)
        self.manager.active = None
        with self.assertRaises(ValueError):
            await self.call('import_config', running=True, **params)
        self.manager.history.sessions.pending['test'] = object()
        with self.assertRaises(ValueError):
            await self.call('import_config', **params)
        self.manager.history.sessions.pending.clear()
        self.assertFalse(self.backup.exists())
        self.manager.history.record(self.manager.sources[0],
                                    dict(status='ok', links=[dict(url=SITE['url'] + '/test', title='原文')]), 10)
        state = await self.call('import_config', **params)
        self.assertEqual([r['name'] for r in state['sources']], [FEED['name']])
        self.assertEqual(self.manager.history.library.search({})['total'], 1)

    async def test_mail_credentials_and_session_not_inherited_or_exposed(self):
        with patch.dict(os.environ, {MAIL['secret_env']: 'never-export-me'}):
            await self.call('save', source=MAIL)
            await self.call('save', source=dict(SITE, session=True), original=SITE['name'])
            local = await self.call('export_config')
            self.assertNotIn('never-export-me', str(local))
            await self.call('import_config', text=json.dumps(local), mode='replace', confirm_replace=True)
            self.assertEqual(await self.call('export_config'), local)
            rows = [dict(SITE, session=True, url=SITE['url'] + '/other'),
                    dict(MAIL, host='new.example.org', enabled=True)]
            state = await self.call('import_config', text=json.dumps(rows),
                                    mode='replace', confirm_replace=True)
            self.assertTrue(all(not r['enabled'] for r in state['sources']))
            site, mail = self.catalog.rows
            self.assertFalse(site['session'])
            self.assertNotEqual(mail['secret_env'], MAIL['secret_env'])
            self.assertNotIn('never-export-me', self.path.read_text(encoding='utf-8'))

    async def test_export_blocks_private_paths(self):
        await self.call('save', source=dict(SITE, url='https://example.org/refresh_token/private'),
                        original=SITE['name'])
        with self.assertRaisesRegex(ValueError, '凭证'):
            await self.call('export_config')

    async def test_summary_config_roundtrip_and_session_scope(self):
        source = dict(SITE, selector='h2 a', item_selector='article', summary_selector='.summary',
                      session=True, wait_for='article h2 a', wait_seconds=2)
        await self.call('save', source=source, original=SITE['name'])
        local = await self.call('export_config')
        await self.call('import_config', text=json.dumps(local), mode='replace', confirm_replace=True)
        self.assertEqual(await self.call('export_config'), local)
        local[0]['summary_selector'] = '.different'
        await self.call('import_config', text=json.dumps(local), mode='replace', confirm_replace=True)
        imported, = self.catalog.rows
        self.assertEqual(imported['summary_selector'], '.different')
        self.assertFalse(imported['session'])
        self.assertFalse(imported['enabled'])
