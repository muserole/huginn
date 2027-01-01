"""End-to-end browser controls, served only over loopback with local data."""
import asyncio
import json
import os
import shutil
import tempfile
import unittest
from contextlib import closing, suppress
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from collector.localweb import serve
from collector.manager import Manager, initialize_demo
from collector.operations import Operations
from collector.sessions import Sessions
from collector.watch import History


class ConsoleTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, demo):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'sources.json'
        store = self.enterContext(closing(History(path.with_name('state.sqlite3'))))
        store.sessions = await self.enterAsyncContext(Sessions())
        if demo:
            initialize_demo(path, store)
        else:
            path.write_text('[]')
        self.manager = Manager(path, store, demo=demo)
        server = self.enterContext(serve(0, asyncio.get_running_loop(), self.manager.dispatch))
        ops = self.enterContext(Operations(path.parent, demo))
        self.task = asyncio.create_task(ops.supervise(self.manager))
        self.addAsyncCleanup(self.stop)
        pw = await self.enterAsyncContext(async_playwright())
        exe = os.environ.get('CHROMIUM_PATH')
        if not exe and not Path(pw.chromium.executable_path).is_file():
            exe = shutil.which('chromium') or shutil.which('chromium-browser')
        browser = await pw.chromium.launch(executable_path=exe)
        self.addAsyncCleanup(browser.close)
        p = await browser.new_page()
        p.set_default_timeout(5000)
        self.errors = []
        base = f'http://127.0.0.1:{server.server_port}/'
        p.on('pageerror', lambda error: self.errors.append(str(error)))
        p.on('request', lambda req: None if req.url.startswith(base) else self.errors.append(req.url))
        await p.goto(base)
        await p.wait_for_selector('#stats button')
        self.config = path
        return p

    async def stop(self):
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task

    async def test_ai_access_config_and_public_download(self):
        p = await self.start(True)
        await p.click('[data-view=library]')
        await p.select_option('#channel', 'mail')
        await expect(p.locator('.docopen')).to_have_count(1)
        await expect(p.locator('#exchange')).to_have_text('AI 接入')
        await p.click('#exchange')
        await expect(p.locator('#aiCopy')).to_be_enabled()
        config = json.loads(await p.input_value('#aiConfig'))['mcpServers']['huginn']
        self.assertEqual(config['args'][1:], ['serve', '--database',
                         str(self.config.with_name('state.sqlite3').resolve()), '--channels', 'web,rss'])
        await expect(p.locator('#aiDemo')).to_be_visible()
        for width in (390, 768, 1440):
            await p.set_viewport_size({'width': width, 'height': 900})
            self.assertLessEqual(await p.evaluate('document.body.scrollWidth'), width)
        async with p.expect_download() as trigger:
            await p.click('#aiExport')
        download = await trigger.value
        self.assertEqual(download.suggested_filename, 'huginn-24h.json')
        data = json.loads((await download.path()).read_bytes())
        self.assertTrue(data['demo'])
        self.assertEqual({item['channel'] for item in data['items']}, {'web', 'rss'})
        self.assertTrue(all(len(item['text']) <= 2000 for item in data['items']))
        self.assertNotIn('示例回信', str(data))
        self.assertEqual(self.errors, [])

    @unittest.skipUnless(os.name == 'posix', '需要 POSIX 服务器生成 SSH 授权前缀')
    async def test_remote_access_generator_only(self):
        p = await self.start(True)
        await p.click('[data-view=library]')
        await p.click('#exchange')
        await p.click('[data-transport=ssh]')
        await expect(p.locator('#aiRestrictionCopy')).to_be_enabled()
        self.assertIn('restrict,command=', await p.input_value('#aiRestriction'))
        self.assertIn('--channels web,rss', await p.input_value('#aiRestriction'))
        await p.fill('#aiAlias', 'research-reader')
        await expect(p.locator('#aiCopy')).to_be_disabled()
        self.assertEqual(await p.input_value('#aiConfig'), '')
        await p.press('#aiAlias', 'Enter')
        await expect(p.locator('#aiCopy')).to_be_enabled()
        config = json.loads(await p.input_value('#aiConfig'))['mcpServers']['huginn']
        self.assertEqual(config['command'], 'ssh')
        self.assertIn('research-reader', config['args'])
        await p.click('[data-transport=http]')
        await expect(p.locator('#aiCreateCopy')).to_be_enabled()
        await p.fill('#aiUrl', 'http://research.example.org/mcp')
        await p.click('#aiGenerate')
        await expect(p.locator('#aiStatus')).to_contain_text('HTTPS')
        await expect(p.locator('#aiCopy')).to_be_disabled()
        self.assertEqual(await p.input_value('#aiStart'), '')
        await p.fill('#aiUrl', 'https://research.example.org/mcp')
        await p.click('#aiGenerate')
        await expect(p.locator('#aiStartCopy')).to_be_enabled()
        self.assertIn('key create desktop', await p.input_value('#aiCreate'))
        self.assertIn('--public-url https://research.example.org/mcp', await p.input_value('#aiStart'))
        config = json.loads(await p.input_value('#aiConfig'))['mcpServers']['huginn']
        self.assertEqual(config['httpUrl'], 'https://research.example.org/mcp')
        self.assertEqual(config['headers']['Authorization'], 'Bearer ${HUGINN_MCP_TOKEN}')
        for width in (390, 768, 1440):
            await p.set_viewport_size({'width': width, 'height': 900})
            self.assertLessEqual(await p.evaluate('document.body.scrollWidth'), width)
            self.assertTrue(await p.locator('#inside').evaluate('el => el.scrollWidth <= el.clientWidth'))
        await p.click('[data-transport=local]')
        await expect(p.locator('#aiCopy')).to_be_enabled()
        self.assertIn('--database', await p.input_value('#aiConfig'))
        self.assertFalse(list(self.config.parent.glob('*.mcp-keys.sqlite3')))
        self.assertEqual(self.errors, [])

    async def test_manage_and_trial_via_real_http(self):
        fixture = dict(status='ok', method='static',
                       links=[dict(title='利率研究', url='https://bank.example.org/papers/1')])
        preview = self.enterContext(patch('collector.trial.fetch_page', return_value=fixture))
        scheduled = self.enterContext(patch('collector.watch.fetch_page', return_value=fixture))
        p = await self.start(False)
        await p.click('#add')
        name = '观察 <img src=x onerror=alert(1)>'
        await p.fill('input[name=name]', name)
        await p.fill('input[name=url]', 'https://bank.example.org/research')
        await p.fill('input[name=category]', '金融')
        await p.click('[data-act=drafttest]')
        await expect(p.locator('#trial')).to_contain_text('利率研究')
        self.assertEqual(json.loads(self.config.read_text()), [])
        preview.assert_awaited_once()
        await p.click('button[type=submit]')
        await expect(p.locator('.identity b')).to_have_text(name)
        self.assertEqual(await p.locator('img').count(), 0)
        scheduled.assert_not_awaited()
        await p.click('[data-act=freq]')
        await p.fill('#minutes', '7')
        await p.click('button[type=submit]')
        await expect(p.locator('.timebtn')).to_have_text('7 分钟')
        await p.reload()
        await expect(p.locator('.timebtn')).to_have_text('7 分钟')
        await p.click('#schedule')
        await p.click('button[type=submit]')
        await expect(p.locator('#schedule')).to_have_text('暂停监测')
        async with asyncio.timeout(5):
            while self.manager.state()['sources'][0]['status'] != 'ok':
                await asyncio.sleep(.05)
        await p.click('#refresh')
        await expect(p.locator('.entry .status')).to_have_text('正常')
        scheduled.assert_awaited_once()
        await p.click('[data-act=edit]')
        await p.fill('input[name=institution]', '研究所')
        await p.click('button[type=submit]')
        await expect(p.locator('#dialog')).to_be_hidden()
        self.assertEqual(json.loads(self.config.read_text(encoding='utf-8'))[0]['institution'], '研究所')
        await p.click('[data-act=menu]')
        await p.click('[data-act=remove]')
        self.assertEqual(len(self.manager.sources), 1)
        await p.click('button[type=submit]')
        await expect(p.locator('#list .empty')).to_be_visible()
        self.assertEqual(self.manager.sources, [])
        self.assertEqual(self.errors, [])

    async def test_hour_editor_rezone_apply_save_and_clear(self):
        from datetime import datetime, timedelta, timezone

        p = await self.start(False)
        await p.click('#add')
        await p.click('[data-act=type][data-idx=rss]')
        await p.fill('[name=name]', '订阅测试')
        await p.fill('[name=url]', 'https://example.org/feed.xml')
        await p.click('button[type=submit]')
        await expect(p.locator('.identity b')).to_have_text('订阅测试')
        source, = self.manager.sources
        now = datetime.now(timezone.utc)
        with self.manager.history.db:
            for i in range(1, 7):
                day = (now-timedelta(days=i)).date().isoformat()
                self.manager.history.library.put(source, dict(title='Sample', channel='rss',
                    url=f'https://example.org/{i}', published=day+'T15:15:00Z'), now.timestamp())
        await p.click('[data-act=freq]')
        await expect(p.locator('#activity')).to_contain_text('22:00-01:00')
        await expect(p.locator('.hourChart rect')).to_have_count(24)
        await p.fill('#zone', 'UTC')
        await p.press('#zone', 'Tab')
        await expect(p.locator('#activity')).to_contain_text('14:00-17:00')
        await p.click('#useHours')
        self.assertNotIn('monitor_windows', self.manager.sources[0])
        await p.click('#addWindow')
        await p.locator('.windowRow').last.locator('input').first.fill('20:00')
        await p.locator('.windowRow').last.locator('input').last.fill('24:00')
        for width in (360, 768, 1440):
            await p.set_viewport_size({'width':width, 'height':840})
            self.assertTrue(await p.locator('#inside').evaluate('el => el.scrollWidth <= el.clientWidth'))
        await p.click('button[type=submit]')
        await expect(p.locator('.windowTag')).to_have_text('2 个时段')
        current = self.manager.sources[0]
        self.assertEqual(current['monitor_windows'], ['14:00-17:00', '20:00-24:00'])
        self.assertEqual(current['monitor_timezone'], 'UTC')
        await p.reload()
        await p.click('[data-act=edit]')
        await expect(p.locator('#windows .windowRow')).to_have_count(2)
        await p.locator('.windowRow button').first.click()
        await p.locator('.windowRow button').first.click()
        await p.click('button[type=submit]')
        await expect(p.locator('#dialog')).to_be_hidden()
        self.assertFalse(self.manager.sources[0].get('monitor_windows'))
        self.assertEqual(self.errors, [])

    async def test_web_extraction_and_wait_fields(self):
        p = await self.start(True)
        await p.click('#add')
        await p.fill('[name=name]', '网页样本')
        await p.fill('[name=url]', 'https://example.org/research')
        await p.fill('[name=selector]', 'article a')
        await p.fill('[name=item_selector]', 'article')
        await p.fill('[name=summary_selector]', '.summary')
        await p.fill('[name=detail_selector]', 'main .article')
        await expect(p.locator('[name=detail_limit]')).to_be_hidden()
        await p.fill('[name=wait_for]', '#papers a')
        await p.fill('[name=wait_seconds]', '2')
        await p.select_option('[name=mode]', 'static')
        await expect(p.locator('[name=wait_seconds]')).to_be_disabled()
        await p.select_option('[name=mode]', 'auto')
        await p.select_option('[name=track]', 'text')
        await expect(p.locator('[name=item_selector]')).to_be_hidden()
        await p.select_option('[name=track]', 'links')
        await p.click('#addWindow')
        await p.locator('.windowRow input').first.fill('23:00')
        await p.locator('.windowRow input').last.fill('01:30')
        await p.click('[data-act=drafttest]')
        await expect(p.locator('#trial')).to_contain_text('示例摘要')
        await p.click('button[type=submit]')
        await expect(p.locator('#dialog')).to_be_hidden()
        saved = self.manager.find('网页样本')
        self.assertEqual(saved['monitor_windows'], ['23:00-01:30'])
        self.assertEqual(saved['summary_selector'], '.summary')
        self.assertEqual(saved['detail_selector'], 'main .article')
        self.assertFalse(saved.get('fulltext'))
        self.assertEqual(saved['wait_seconds'], 2)
        self.assertEqual(saved['wait_for'], '#papers a')
        self.assertEqual(self.errors, [])

    async def test_demo_filters_batch_and_widths(self):
        p = await self.start(True)
        for width in [390, 768, 920, 1024, 1440]:
            await p.set_viewport_size({'width': width, 'height': 860})
            self.assertLessEqual(await p.evaluate('document.body.scrollWidth'), width)
        await p.click('[data-topic="金融"]')
        await expect(p.locator('.identity')).to_have_count(6)
        await p.check('#all')
        await p.click('[data-act=bulkfreq]')
        await p.click('[data-act=preset][data-idx="5"]')
        await p.click('button[type=submit]')
        await expect(p.locator('.timebtn')).to_have_text(['5 分钟'] * 6)
        await p.check('#all')
        await p.click('[data-act=disable]')
        await expect(p.locator('.entry .status')).to_have_text(['已停用'] * 6)
        await p.click('[data-view=verify]')
        await expect(p.locator('.entry .status').first).to_have_text('待验证')
        await p.click('[data-view=feed]')
        await p.select_option('#period', '1')
        self.assertGreater(await p.locator('.event').count(), 0)
        await p.click('[data-view=logs]')
        await expect(p.locator('.event')).to_have_count(10)
        await expect(p.locator('#banner')).to_contain_text('部分读取')
        await expect(p.locator('#banner')).to_contain_text('同站等待')
        await p.set_viewport_size({'width': 390, 'height': 860})
        self.assertLessEqual(await p.evaluate('document.body.scrollWidth'), 390)
        self.assertEqual(self.errors, [])

    async def test_scheduler_filters_and_recent_checks(self):
        p = await self.start(True)
        state = self.manager.state()
        phases = ['site_wait', 'scheduled', 'running', 'queued', 'backoff']
        rows = [s for s in state['sources'] if s['kind'] == 'web'][:len(phases)]
        for row, phase in zip(rows, phases):
            row.update(phase=phase, enabled=True, status='pending', active=False, queued=False,
                       next_check=None, message='', partial=False, sample=[])
        rows[0].update(status='ok', site_wait='blocked', message='旧结果')
        rows[1].update(status='ok', partial=True)
        rows[4].update(status='timeout')
        state.update(sources=rows, scheduler=dict(workers=3, active=1, phases=dict.fromkeys(phases, 1)))
        self.enterContext(patch.object(self.manager, 'state', return_value=state))
        await p.click('#refresh')
        await expect(p.locator('#workload b')).to_have_text(['1 / 3', '1', '1', '1'])
        await expect(p.locator('[data-group=ok] strong')).to_have_text('0')
        await expect(p.locator('[data-group=attention] strong')).to_have_text('2')
        for phase in ('running', 'queued', 'backoff', 'site_wait'):
            await p.click(f'[data-phase={phase}]')
            await expect(p.locator('.identity b')).to_have_text(rows[phases.index(phase)]['name'])
            await expect(p.locator('#phase')).to_have_value(phase)
        await expect(p.locator('.entry .status')).to_have_text('同站等待')
        await p.click('[data-act=menu]')
        await expect(p.locator('[data-act=resume]')).to_be_visible()
        await p.click('.dlgh [data-act=close]')

        old, release = asyncio.Event(), asyncio.Event()
        run = dict(at='2026-01-01T16:01:00Z', method='json', status='ok', duration_ms=0,
                   count=0, changes=0, partial=True)

        async def reply(route):
            request = route.request.post_data_json
            if request['action'] != 'runs':
                return await route.continue_()
            if request['name'] == rows[0]['name']:
                old.set()
                await release.wait()
                return await route.fulfill(json=dict(items=[]))
            previous = dict(run, at='2026-01-01T15:01:00Z', status='timeout',
                            method='browser', duration_ms=None, count=None, partial=False)
            await route.fulfill(json=dict(items=[run, previous]))

        await p.route('**/api', reply)
        await p.click('.identity')
        await asyncio.wait_for(old.wait(), 3)
        await expect(p.locator('#inside')).to_contain_text('未向该信源发起请求')
        await expect(p.locator('#inside')).not_to_contain_text('旧结果')
        await p.click('.dlgh [data-act=close]')
        await p.click('#reset')
        await p.select_option('#status', 'partial')
        await expect(p.locator('.entry .status')).to_have_text('部分读取')
        await p.click('.identity')
        await expect(p.locator('#runs li')).to_have_count(2)
        async with p.expect_request_finished(lambda req: req.post_data_json.get('name') == rows[0]['name']):
            release.set()
        await p.evaluate('() => new Promise(requestAnimationFrame)')
        await expect(p.locator('#runs .status')).to_have_text(['部分读取', '超时'])
        await expect(p.locator('#runs li').first).to_contain_text('01-02 00:01')
        await expect(p.locator('#runs li').first).to_contain_text('JSON 接口 · 0 毫秒')
        await expect(p.locator('#runs li').first).to_contain_text('提取 0')
        await expect(p.locator('#runs li').last).to_contain_text('提取 —')
        for width in (360, 768, 1440):
            await p.set_viewport_size({'width': width, 'height': 860})
            self.assertLessEqual(await p.evaluate('document.body.scrollWidth'), width)
            self.assertTrue(await p.locator('#inside').evaluate('el => el.scrollWidth <= el.clientWidth'))
        await p.click('.dlgh [data-act=close]')
        await p.click('[data-view=logs]')
        await expect(p.locator('#scheduler')).to_be_hidden()
        self.assertEqual(self.errors, [])

    async def test_source_dates_and_library_sorting(self):
        p = await self.start(True)
        row = self.manager.state()['sources'][0]
        await expect(p.locator('.fresh').first).to_contain_text(row['latest_published'])
        await p.locator('.identity').first.click()
        await expect(p.locator('#inside')).to_contain_text('库内更新')
        await p.click('.dlgh [data-act=close]')
        await p.click('[data-view=library]')
        await expect(p.locator('#sort')).to_have_value('published')
        await expect(p.locator('.librarytime').first).to_contain_text('发布')
        for key, label in [('collected', '收录'), ('updated', '更新'), ('published', '发布')]:
            await p.select_option('#sort', key)
            await expect(p.locator('.librarytime').first).to_contain_text(label)
            first = self.manager.history.library.search({'sort': key})['items'][0]
            await expect(p.locator('.docopen').first).to_have_attribute('data-idx', str(first['id']))
        await p.select_option('#channel', 'mail')
        await expect(p.locator('.librarytime')).to_have_count(1)
        await expect(p.locator('.librarytime')).to_contain_text('未提供')
        for width in (360, 768, 1440):
            await p.set_viewport_size({'width': width, 'height': 900})
            self.assertLessEqual(await p.evaluate('document.body.scrollWidth'), width)
        await p.click('[data-view=sources]')
        await expect(p.locator('#sort')).to_be_hidden()
        self.assertEqual(self.errors, [])

    async def test_source_id_search_and_same_url_document_times(self):
        p = await self.start(True)
        state = self.manager.state()
        row = state['sources'][0]
        source_id = row['config']['source_id']
        self.assertRegex(source_id, r'^src_[0-9a-f]{24}$')
        await p.fill('#search', source_id.upper())
        await expect(p.locator('.identity b')).to_have_text(row['name'])
        await p.click('.identity')
        await expect(p.locator('.sourceid code')).to_have_text(source_id)
        await p.click('.dlgh [data-act=close]')
        await p.click('[data-view=library]')
        await p.fill('#search', source_id)
        await expect(p.locator('.docopen')).to_have_count(2)
        first = p.locator('.docopen').first
        doc_id = int(await first.get_attribute('data-idx'))
        other = dict(id=doc_id + 1, source='示例 <b>订阅</b>', channel='rss', content_kind='summary')
        doc = dict(id=doc_id, source=row['name'], source_id=source_id, channel='web',
                   content_kind='full', title='示例原文', text='正文', url='https://example.org/post',
                   published='2026-04-01', collected_at='2026-04-01T22:15:00Z',
                   updated_at='2026-04-02T09:30:00+02:00', same_url=[other])
        linked = dict(doc, **other, title='另一来源', text='摘要', published='2026-04-01T11:05:00',
                      source_id=None, same_url=[])
        self.enterContext(patch.object(self.manager.history.library, 'document',
                                       side_effect={doc_id: doc, other['id']: linked}.__getitem__))
        await first.click()
        await expect(p.locator('.sourceid code')).to_have_text(source_id)
        await expect(p.locator('.doctimes dd')).to_have_text([
            '2026-04-01', '2026-04-02 06:15:00 北京时间', '2026-04-02 15:30:00 北京时间'])
        await expect(p.locator('.sameurl button')).to_contain_text(other['source'])
        await expect(p.locator('.sameurl small')).to_have_text('RSS · 摘要')
        await p.set_viewport_size({'width': 360, 'height': 760})
        self.assertTrue(await p.locator('#inside').evaluate('el => el.scrollWidth <= el.clientWidth'))
        await p.click('.sameurl button')
        await expect(p.locator('.doctitle')).to_have_text('另一来源')
        await expect(p.locator('.doctimes dd').first).to_have_text('2026-04-01 11:05:00（时区未注明）')
        await expect(p.locator('.sameurl, .sourceid')).to_have_count(0)
        self.assertEqual(self.errors, [])

    async def test_demo_followup_document_and_failure_download(self):
        p = await self.start(True)
        await p.click('[data-view=library]')
        await p.select_option('#channel', 'followup')
        await expect(p.locator('.docopen')).to_have_count(1)
        await p.click('.docopen')
        await expect(p.locator('.articletext')).to_contain_text('示例回信')
        title = await p.inner_text('.doctitle')
        reference = await p.inner_text('#dialog .testresult')
        self.assertIn('原网页尚无恢复记录', reference)
        await p.click('.dlgh [data-act=close]')

        await p.click('[data-view=failures]')
        await p.select_option('#channel', 'received')
        await expect(p.locator('.incident')).to_have_count(1)
        ticket = await p.get_attribute('[data-act=replies]', 'data-idx')
        self.assertIn(ticket, title)
        async with p.expect_download() as pending:
            await p.click('#exchange')
        file = await pending.value
        self.assertEqual(file.suggested_filename, 'failed_pages.json')
        raw = (await file.path()).read_text(encoding='utf-8')
        self.assertNotIn('示例回信', raw)
        export = json.loads(raw)
        self.assertTrue(export['demo'])
        self.assertEqual(export['schema'], 'huginn.failures.v1')
        # The progress filter narrows the screen, not the complete handoff file.
        self.assertEqual(export['failures'], self.manager.state()['failures'])
        linked, = [row for row in export['failures'] if row['failure_id'] == ticket]
        self.assertEqual(linked['supplement_count'], 1)
        self.assertIn(linked['url'], reference)
        self.assertIn(linked['source'], reference)
        await p.click('[data-act=replies]')
        await expect(p.locator('#channel')).to_have_value('followup')
        await expect(p.locator('#search')).to_have_value(ticket)
        await expect(p.locator('.docopen')).to_have_text(title)
        self.assertEqual(self.errors, [])

    async def test_source_config_import_export_filter_and_confirm(self):
        p = await self.start(False)
        records = [dict(name=f'S{i:02d} M{i:02d} · 新增 <b>条目</b>', url=f'https://example.org/{i}',
                        selector='main article', interval_minutes=15, enabled=i % 2 == 0)
                   for i in range(1, 101)]
        upload = dict(name='sources.json', mimeType='application/json',
                      buffer=json.dumps(records, ensure_ascii=False).encode())
        await p.click('#importConfig')
        await p.set_input_files('#configFile', upload)
        await expect(p.locator('#configPreview')).to_contain_text('导入 100 条 · 跳过 0 条')
        self.assertEqual(self.config.read_text(), '[]')
        self.assertEqual(await p.locator('.transferrow b b').count(), 0)
        for width in (390, 768, 1024, 1440):
            await p.set_viewport_size({'width': width, 'height': 900})
            self.assertLessEqual(await p.evaluate('document.body.scrollWidth'), width)
            self.assertTrue(await p.locator('#inside').evaluate('el => el.scrollWidth <= el.clientWidth'))
        await p.click('#configApply')
        await expect(p.locator('#dialog')).to_be_hidden()
        await p.select_option('#size', '100')
        await expect(p.locator('.identity')).to_have_count(100)
        await p.fill('#search', 'm14')
        await expect(p.locator('.identity b')).to_have_text(records[13]['name'])
        async with p.expect_download() as trigger:
            await p.click('#exportConfig')
        file = await trigger.value
        self.assertEqual(file.suggested_filename, 'huginn-sources.json')
        payload = json.loads((await file.path()).read_bytes())
        self.assertEqual(payload, self.manager.catalog.rows)
        self.assertEqual(len(payload), 100)
        await p.click('#importConfig')
        await p.set_input_files('#configFile', await file.path())
        await expect(p.locator('#configPreview')).to_contain_text('导入 0 条 · 跳过 100 条')
        await expect(p.locator('#configApply')).to_be_disabled()
        await p.select_option('#configMode', 'replace')
        await expect(p.locator('#confirmReplace')).to_be_visible()
        await expect(p.locator('#configApply')).to_be_disabled()
        await p.check('#confirmReplace')
        await p.click('#configApply')
        await expect(p.locator('#dialog')).to_be_hidden()
        self.assertEqual(self.manager.catalog.rows, payload)
        self.assertEqual(self.errors, [])

    async def test_demo_opml_selection_and_mail_form(self):
        p = await self.start(True)
        before = self.config.read_bytes()
        opml = b"""<opml version="2.0"><body><outline text="Research">
          <outline text="Papers" xmlUrl="https://papers.example/feed.xml"/>
          <outline text="Skipped" xmlUrl="https://skipped.example/feed.xml"/>
          <outline text="Duplicate" xmlUrl="https://papers.example/feed.xml"/>
          <outline text="Insecure" xmlUrl="http://papers.example/unsafe"/>
          <outline text="Private" xmlUrl="https://papers.example/private?token=fixture"/>
        </outline></body></opml>"""
        await p.click('#exchange')
        await p.set_input_files('#opmlFile', dict(name='fixture.opml', mimeType='text/xml', buffer=opml))
        await expect(p.locator('#candidates .detailcopy')).to_have_text('可导入 2 条，跳过 3 条。')
        await expect(p.locator('.candidate b')).to_have_text(['Papers', 'Skipped'])
        self.assertEqual(self.config.read_bytes(), before)
        await p.uncheck('[data-feed="1"]')
        await p.click('#importNow')
        await expect(p.locator('#dialog')).to_be_hidden()
        imported = self.config.read_bytes()
        feed, = json.loads(imported)[len(json.loads(before)):]
        self.assertEqual((feed['kind'], feed['name'], feed['category']), ('rss', 'Papers', 'Research'))
        self.assertEqual(feed['url'], 'https://papers.example/feed.xml')
        self.assertFalse(feed['enabled'])

        await p.click('#add')
        await p.click('[data-idx="mail"][data-act=type]')
        await p.fill('input[name=name]', '测试通讯收件箱')
        await p.select_option('#preset', 'outlook.office365.com')
        await expect(p.locator('[name=auth]')).to_have_value('oauth2')
        await p.fill('input[name=username]', 'research@example.org')
        await p.fill('input[name=secret_env]', 'HUGINN_MAIL_FIXTURE')
        await p.locator('#rules .from').first.fill('reports@example.org')
        await p.click('[data-act=drafttest]')
        await expect(p.locator('#trial h3')).to_contain_text('封匹配邮件')
        await expect(p.locator('#trial')).to_contain_text('离线样本')
        self.assertEqual(self.config.read_bytes(), imported)
        await p.click('button[type=submit]')
        await expect(p.locator('#dialog')).to_be_hidden()
        mail, = json.loads(self.config.read_bytes())[len(json.loads(imported)):]
        self.assertEqual((mail['kind'], mail['host'], mail['auth']), ('mail', 'outlook.office365.com', 'oauth2'))
        self.assertEqual(mail['secret_env'], 'HUGINN_MAIL_FIXTURE')
        self.assertEqual(mail['rules'][0], dict(keyword='[补查]', channel='followup', sender='reports@example.org'))
        self.assertEqual(self.errors, [])
