"""Single event-loop owner of the scheduler, browser pool and management API."""
import asyncio
import secrets
import time
from html import escape

from .access import origin
from .activity import activity
from .catalog import Catalog, feed_address, normalize
from .changes import checked_snapshot
from .scheduler import Dispatcher, planned_at
from .common import Failure
from .json_listings import provider
from .page import parse_page
from .feeds import opml_sources
from .reader import Reader, client_config
from .mcp_remote import remote_settings
from .sample import showcase
from .trial import trial
from .watch import check_session, cycle, encode, sample


def initialize_demo(path, history):
    """Seed only the sandbox database. All subsequent reads in this mode stay offline."""
    if path.exists():
        return
    if history.db.execute('SELECT 1 FROM pages UNION ALL SELECT 1 FROM events LIMIT 1').fetchone():
        raise ValueError('演示信源文件缺失，原演示记录已保留。请使用新的 --out 目录。')
    report = showcase()
    configs = []
    # Interleave the four research areas on the first page of examples.
    samples = report['sources']
    published = time.strftime('%Y-%m-%d', time.gmtime(time.time() - 86400))
    for i, row in enumerate(row for pos in range(6) for row in samples[pos::6]):
        src = {k: row[k] for k in ('name', 'url', 'track', 'category', 'institution', 'session')}
        src['interval_minutes'] = (15, 30, 60, 30, 60, 120)[i % 6]
        src['enabled'] = i not in (5, 23)
        configs.append(src)
        now = time.time() - (2 + i * 7 % (src['interval_minutes'] - 2)) * 60
        page = dict(status='ok', method='demo', links=row['sample'], text=row['sample'][0]['title'])
        if i == 0:
            src['fulltext'] = True
            page['details'] = [dict(link, status='ok', text=body, published=published) for link, body in zip(row['sample'], (
                '研究按家庭负债和收入分组，比较降息后各组的消费变化。\n\n服务价格调整缓慢时，家庭实际购买力的改善可能滞后于名义利率下降。该结果仍需结合就业预期和债务重定价时间核对。\n\n本篇为虚构的网页全文示例。',
                '研究分别观察能源、商品和服务价格，讨论能源成本变化在各行业的传导时滞。\n\n本篇为虚构的网页全文示例。'))]
        history.record(src, page, now)
        if row['status'] != 'ok':
            history.record(src, dict(status=row['status'], method='demo', message=row['message']), time.time() - 60)
    with history.db:
        history.db.execute('DELETE FROM events')
        for event in reversed(report['events']):
            event.pop('id')
            history.db.execute('INSERT INTO events(data) VALUES (?)', (encode(event),))
    ticket = history.report(configs, time.time())['failures'][0]['failure_id']
    extra = [
        dict(kind='rss', name='经济研究通讯 · 最新发布', category='跨领域', interval_minutes=60,
             url='https://news.example.org/feed.xml'),
        dict(kind='mail', name='研究简报收件箱', category='跨领域', interval_minutes=15,
             host='imap.example.org', username='demo@example.org', secret_env='HUGINN_MAIL_RESEARCH',
             rules=[dict(keyword='[补查]', channel='followup'), dict(keyword='[AI巡查]', channel='patrol'),
                    dict(keyword='研究通讯', channel='mail')])]
    for cfg in normalize(extra):
        result = demo_channel(cfg, ticket)
        if cfg['kind'] == 'rss':
            # One shared article lets an offline demo show exact-link navigation.
            result['items'].append(dict(samples[0]['sample'][0], channel='rss', published=published,
                text='本期通讯介绍了不同家庭在降息后的消费变化。', content_kind='summary'))
        history.record(cfg, result, time.time() - 60)
        configs.append(cfg)
    path.write_text(encode(normalize(configs)), encoding='utf-8')


def demo_channel(src, ticket=''):
    if src['kind'] == 'rss':
        items = [dict(external_id='demo-feed', channel='rss', content_kind='summary',
                      title='服务业通胀与家庭支出预期', url='https://news.example.org/item',
                      text='本期研究比较了不同收入组的支出预期，并讨论调查样本变动的影响。')]
    else:
        items = [
            dict(external_id='demo-mail', channel='mail', title='研究通讯 · 国际资本流动',
                 text='本周专题讨论跨境证券投资的期限结构及汇率敞口。'),
            dict(external_id='demo-ai', channel='patrol', title='[AI巡查] 全球人工智能政策动向',
                 text='示例巡查结果。建议核对公开咨询文件的适用范围、征求意见日期和原文。')]
        if ticket:
            items.append(dict(external_id='demo-check', channel='followup', failure_id=ticket,
                              title=f'[补查] [{ticket}] 栏目更新情况',
                              text='示例回信。已通过公开发布目录核对，原网页仍等待恢复。'))
    return dict(status='ok', method='demo', items=items, message='虚构的离线样本，未连接网络。')


def demo_page(src, history):
    """Exercise the real parser and link filters against local illustrative HTML."""
    rows = history.status(src).get('sample') or [
        dict(title='示例 · 全球经济与金融形势展望', url=src['url'].rstrip('/') + '/papers/1'),
        dict(title='示例 · 金融市场季度观察', url=src['url'].rstrip('/') + '/papers/2')]
    items = ''.join('<article><a href="' + escape(item['url']) + '">' + escape(item['title']) +
                    '</a><p class="summary">示例摘要 · ' + escape(item['title']) + '</p></article>' for item in rows)
    html = '<main><section id="papers">' + items + '</section></main>'
    try:
        page = parse_page(html, src['url'], src.get('selector'), source=src)
        check, _ = checked_snapshot(src, None, page)
        return dict(page, status='ok', count=check['count'], sample=sample(src, check, page),
                    method='demo', message='仅解析内置示例页面，未访问目标网站。')
    except Failure as exc:
        return dict(status=exc.kind, method='demo', count=0, sample=[], message=exc.detail)


class Manager:
    def __init__(self, config, history, *, demo=False, publish=None, notify=None):
        self.history, self.demo = history, demo
        self.publish, self.notify = publish, notify
        self.catalog = Catalog(config)
        self.sources = self.catalog.rows
        history.configure_sessions(self.sources)
        with history.db:
            history.db.execute('CREATE TABLE IF NOT EXISTS manager (id INTEGER PRIMARY KEY, running INTEGER)')
            history.db.execute('INSERT OR IGNORE INTO manager VALUES (1, ?)', (int(demo),))
        self.running = bool(history.db.execute('SELECT running FROM manager WHERE id=1').fetchone()[0])
        self.active = self.requested = self.testing = None
        self.results = {}
        self.wake = asyncio.Event()
        self.polled = {}
        self.queue = Dispatcher(history.workers)
        self.issue = ''
        self.operations = self._pending_snapshot = None

    def checking(self):
        names = [name for name, (action, _) in self.queue.active.items() if action != 'test']
        if self.active:
            names.append(self.active)
        return names

    def report(self, checking=()):
        return self.history.report(self.sources, time.time(), self.demo, running=self.running,
                                   checking=checking, requested=self.requested)

    def state(self):
        checking = self.checking()
        report = self.report(checking)
        counts, latest = self.history.library.overview()
        for source, row in zip(self.sources, report['sources']):
            row['latest_published'], row['library_updated'] = latest.get(row['source_id'], ('', ''))
            api = provider(source['url']) if row['kind'] == 'web' else None
            if api:
                row['json_provider'] = api
            row.update(config=source, enabled=source.get('enabled', True),
                       active=source['name'] in checking, queued=self.requested == source['name'])
        ops = self.operations
        return dict(report, library_counts=counts, version=self.catalog.version, running=self.running,
                    unattended=bool(ops and ops.service), health=ops.summary if ops else None,
                    issue=self.issue or (ops.issue if ops else ''),
                    checking=checking[0] if checking else None, checking_all=checking, testing=self.testing is not None)

    def snapshot(self, finished=None):
        if self._pending_snapshot:
            self._pending_snapshot.cancel()
            self._pending_snapshot = None
        if self.publish:
            failed = bool(self.issue)
            try:
                self.publish(self.report([name for name in self.checking() if name != finished]))
                self.issue = ''
            except OSError:
                self.issue = '离线报告写入失败，请检查磁盘与目录权限。'
            if self.operations and bool(self.issue) != failed:
                self.operations.event('report_write_failed' if self.issue else 'report_recovered')
        if self.operations:
            self.operations.pulse(self)

    def find(self, name):
        for src in self.sources:
            if src['name'] == name:
                return src
        raise ValueError('信源不存在，请刷新列表。')

    def available(self, name):
        if name is None:
            return
        if not isinstance(name, str):
            raise ValueError('需要信源名称。')
        if (name in (self.active, self.requested) or name in self.queue.active
                or name in self.history.sessions.pending):
            raise ValueError('该信源正在抓取或等待人工验证。请完成或关闭验证页后重试。')

    def enqueue_test(self, data):
        if self.testing:
            raise ValueError('上一次试抓尚未结束，请稍候。')
        src, = normalize([data])
        current = next((s for s in self.sources if s['name'] == src['name']), None)
        if current:
            src['source_id'] = current['source_id']
        if src['name'] in self.history.sessions.pending or self.history.sessions.busy(src):
            raise ValueError('该站点正等待人工验证，请先处理专用窗口。')
        key = secrets.token_hex(12)
        self.testing = key, src
        self.wake.set()
        return dict(job=key)

    async def dispatch(self, request):
        action = request.get('action')
        if action == 'state':
            return self.state()
        if action == 'activity':
            src = self.find(request.get('name'))
            return activity(self.history.db, src, time.time(), request.get('timezone'))
        if action == 'runs':
            return dict(items=self.history.recent_runs(self.find(request.get('name'))))
        if action == 'library':
            return self.history.library.search(request)
        if action == 'document':
            return self.history.library.document(request.get('id'))
        if action in ('ai_info', 'ai_export', 'ai_remote'):
            # The UI never takes a database path or widens access to email channels.
            path = self.history.db.execute('PRAGMA database_list').fetchone()[2]
            if not path:
                raise ValueError('AI 接入需要使用本机文件资料库。')
            if action == 'ai_info':
                return dict(config=client_config(path), demo=self.demo)
            if action == 'ai_remote':
                return dict(remote_settings(path, request), demo=self.demo)
            result = await asyncio.to_thread(Reader(path).recent)
            return dict(result, demo=self.demo or result['demo'])
        if action == 'opml':
            parsed = opml_sources(request.get('text'))
            urls = {feed_address(s['url']) for s in self.sources if s.get('kind') == 'rss'}
            names = {s['name'] for s in self.sources}
            candidates = []
            for source in parsed['sources']:
                if feed_address(source['url']) in urls:
                    parsed['skipped'] += 1
                    continue
                base = source['name']
                suffix = 1
                while source['name'] in names:
                    suffix += 1
                    source['name'] = f'{base[:150]}（{suffix}）'
                names.add(source['name'])
                candidates.append(source)
            return dict(sources=candidates, skipped=parsed['skipped'])
        if action == 'test':
            return self.enqueue_test(request.get('source'))
        if action == 'result':
            key = request.get('job')
            if isinstance(key, str) and key in self.results:
                return dict(done=True, result=self.results[key])
            if self.testing and key == self.testing[0]:
                return dict(done=False)
            raise ValueError('本次测试记录已过期，请重新测试。')

        version = request.get('version')
        name = request.get('name')
        if version != self.catalog.version:
            raise ValueError('配置已更新，请刷新后再操作。')
        if action == 'export_config':
            return self.catalog.export_config()
        if action == 'preview_config':
            return self.catalog.import_config(request.get('text'), request.get('mode'), version)
        if action == 'schedule':
            enabled = request.get('running')
            if type(enabled) is not bool:
                raise ValueError('请选择开始或暂停。')
            with self.history.db:
                self.history.db.execute('UPDATE manager SET running=? WHERE id=1', (int(enabled),))
            self.running = enabled
            self.snapshot()
        elif action == 'resume':
            src = self.find(name)
            self.available(name)
            if not src.get('enabled', True):
                raise ValueError('请先启用该信源。')
            self.history.resume(src)
            self.snapshot()
        elif action == 'verify':
            src = self.find(name)
            if self.operations and self.operations.service:
                raise ValueError('后台服务不能打开交互窗口。请停止后台任务，在同一账户的桌面前台运行管理平台进行验证。')
            if self.demo:
                raise ValueError('演示环境不启动浏览器。请使用正式管理服务进行人工验证。')
            if not src.get('enabled', True):
                raise ValueError('请先启用该信源。')
            self.available(name)
            check_session(src)
            if self.requested or self.history.sessions.busy(src):
                raise ValueError('已有验证任务，请稍候。')
            meta = self.history.status(src)
            hold = self.history.hold(origin(src['url']), time.time())
            if ((hold and hold.kind != 'blocked') or
                    (meta['status'] not in ('ok', 'pending', 'verification', 'blocked') and
                     (meta['next_check'] or 0) > time.time())):
                raise ValueError('信源仍在等待下次允许的检查时间。')
            if self.catalog.get(name).get('session') is not True:
                self.catalog.save(dict(src, session=True), name, version)
                self.sources = self.catalog.rows
                src = self.find(name)
            self.history.configure_sessions(self.sources, name)
            self.requested = name
        elif action in ('save', 'remove', 'batch', 'import_feeds', 'import_config'):
            if action == 'import_config':
                if request.get('running') is not self.running:
                    raise ValueError('监测状态已改变，请刷新后重新预览。')
                if request.get('mode') == 'replace' and (
                        self.active or self.queue.active or self.requested or self.testing or self.history.sessions.pending):
                    raise ValueError('请等待抓取、试抓或人工验证结束后再替换。')
                self.catalog.import_config(request.get('text'), request.get('mode'), version,
                                           apply=True, confirm_replace=request.get('confirm_replace'))
            elif action == 'import_feeds':
                self.catalog.add_feeds(request.get('sources'), version)
            elif action == 'save':
                original = request.get('original')
                self.available(original)
                data = request.get('source')
                if not isinstance(data, dict):
                    raise ValueError('请填写信源资料。')
                # A full form has an explicit session flag. Normalize before
                # checking names so whitespace cannot detach an active visit.
                data, = normalize([data])
                self.available(data['name'])
                if data.get('kind', 'web') == 'web' and 'session' not in data:
                    match = next((s for s in self.sources if (s['name'], s.get('url')) ==
                                  (data['name'], data['url'])), {})
                    data['session'] = match.get('session', False)
                self.catalog.save(data, original, version)
            elif action == 'remove':
                self.available(name)
                self.catalog.remove(name, version)
            else:
                names = request.get('names')
                if not isinstance(names, list):
                    raise ValueError('请勾选信源。')
                for item in names:
                    self.available(item)
                self.catalog.batch(names, request.get('changes'), version)
            self.sources = self.catalog.rows
            # A pending manual check should not be lost when another source changes.
            self.history.configure_sessions(self.sources)
            self.history.force = self.requested
            self.snapshot()
        else:
            raise ValueError('不支持的操作。')
        self.wake.set()
        return self.state()

    async def run_test(self):
        key, src = self.testing
        try:
            if self.demo and src.get('kind') in ('rss', 'mail'):
                page = demo_channel(src)
                result = dict(status='ok', method='demo', message=page['message'], duration_ms=0,
                              count=len(page['items']), sample=page['items'])
            elif self.demo:
                then = time.monotonic()
                page = demo_page(src, self.history)
                result = {k: page[k] for k in ('status', 'method', 'message', 'count', 'sample')}
                result['duration_ms'] = round((time.monotonic() - then) * 1000)
            else:
                result = await trial(src, self.history)
            self.results[key] = result
        except Exception:
            self.results[key] = dict(status='error', message='试抓失败，请检查配置、网络及浏览器。')
        finally:
            if len(self.results) > 24:
                del self.results[next(iter(self.results))]
            self.testing = None

    def plan(self):
        """Tests and manual confirmations take priority, then oldest due time."""
        now, mono = time.time(), time.monotonic()
        ready, wait = [], 60
        if self.testing:
            ready.append((-3, ('test', self.testing[1])))
        for src in self.sources:
            name = src['name']
            if (not src.get('enabled', True) or name in self.queue.active
                    or self.history.sessions.busy(src)):
                continue
            if name == self.requested:
                ready.append((-2, ('verify', src)))
                continue
            poll = name in self.history.sessions.pending
            if not self.running and not poll:
                continue
            meta = self.history.status(src)
            if meta['status'] == 'verification' and self.demo:
                continue
            due = planned_at(src, meta, now=now, poll=poll)
            if due is None:
                continue
            if poll:
                remaining = self.polled.get(name, 0) - mono
            else:
                remaining = due - now
            if remaining <= 0:
                ready.append((due, ('poll' if poll else 'check', src)))
            else:
                wait = min(wait, remaining)
        ready.sort(key=lambda entry: entry[0])
        return [job for _, job in ready], wait

    async def execute(self, job):
        action, src = job
        if action == 'test':
            await self.run_test()
            return
        name = src['name']
        if action == 'verify':
            self.requested = None
        elif not self.running and action != 'poll':
            return
        if self.demo:
            page = demo_channel(src) if src.get('kind') in ('rss', 'mail') else demo_page(src, self.history)
            self.history.record(src, page, time.time())
            checked = True
        else:
            checked, _ = await cycle(self.history, [src], on_event=self.notify)
        if name in self.history.sessions.pending:
            self.polled[name] = time.monotonic() + 2
        else:
            self.polled.pop(name, None)
        if checked:
            if self.operations:
                meta = self.history.status(src)
                self.operations.checked(src, meta)
                # SQLite is already committed. Coalesce only the large offline files.
                if action == 'check' and meta['status'] not in ('verification', 'blocked'):
                    if self._pending_snapshot is None:
                        self._pending_snapshot = asyncio.get_running_loop().call_later(5, self.snapshot)
                    return
            self.snapshot(finished=name)

    async def step(self):
        """Run just one available job when driven by a caller instead of run()."""
        jobs, _ = self.plan()
        if not jobs:
            return False
        job = jobs[0]
        self.active = job[1]['name']
        try:
            await self.execute(job)
        finally:
            self.active = None
        return True

    async def run(self):
        self.snapshot()
        try:
            await self.queue.run(self.plan, self.execute, wake=self.wake)
        finally:
            for job in self.history.sessions.pending.values():
                self.history.record(job.src, dict(status='blocked', message='专用窗口已停止，请重新启动验证。'), time.time())
            self.snapshot()
