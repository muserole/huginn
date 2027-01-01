"""Exercise the real stdio MCP transport with two disposable SQLite files."""
import importlib.util
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path


HAS_MCP = importlib.util.find_spec('mcp') is not None
if HAS_MCP:
    from jsonschema import Draft202012Validator
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from collector.reader import Reader


SCRIPT = Path(__file__).resolve().parents[1] / 'ai.py'
BODY = '中文正文与分段读取。' * 650 + '最后一段。'
PRIVATE = 'hidden-mail-fixture'
OTHER = 'different-database-fixture'
TOOLS = {
    'get_status': {'sync_id'},
    'search_documents': {'query', 'category', 'institution', 'source', 'source_id', 'channel',
                         'since', 'until', 'limit', 'before_revision', 'sort', 'sync_id'},
    'get_document': {'document_id', 'offset', 'max_chars', 'revision', 'sync_id'},
    'list_updates': {'after_revision', 'through_revision', 'limit', 'sync_id'},
}


def fixture(path, other=False):
    # Use the on-disk interface without requiring the collector's web dependencies.
    rows = [
        (11, 3, 'web', '利率模型', OTHER if other else BODY),
        (12, 4, 'mail', PRIVATE, PRIVATE),
        (13, 5, 'rss', '宏观调查', '本期摘要'),
        (14, 6, 'followup', PRIVATE, PRIVATE),
        (15, 7, 'patrol', PRIVATE, PRIVATE),
    ]
    timestamp = '2025-03-14T06:00:00+00:00'
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE documents (
                id INTEGER PRIMARY KEY, stream TEXT, external_id TEXT, channel TEXT,
                source TEXT, category TEXT, institution TEXT, title TEXT, url TEXT,
                text TEXT, content_kind TEXT, published TEXT, collected_at TEXT,
                updated_at TEXT, sender TEXT, failure_id TEXT);
            CREATE TABLE document_revisions (
                revision INTEGER PRIMARY KEY, document_id INTEGER UNIQUE);
        """)
        for doc_id, revision, channel, title, text in rows:
            public = channel in ('web', 'rss')
            # Private messages can refer to the same page as a public source.
            url = f'https://research.example.org/{doc_id if public else 11}'
            db.execute('INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
                doc_id, channel, str(doc_id), channel, '研究专栏', '宏观经济', '样本研究所',
                title, url,
                text, 'summary' if channel == 'rss' else 'full', timestamp,
                timestamp, timestamp, '' if public else PRIVATE, ''))
            db.execute('INSERT INTO document_revisions VALUES (?,?)', (revision, doc_id))


@unittest.skipUnless(HAS_MCP, '需要可选的 Python MCP 客户端')
class SchemaTests(unittest.TestCase):
    def test_cli_contract_covers_all_pages_and_rejects_unexpected_fields(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / 'schema.json'
        subprocess.run([sys.executable, '-B', str(SCRIPT), 'schema', '--output', str(path)],
                       cwd=root, check=True)
        schema = json.loads(path.read_bytes())
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        self.assertEqual(list(root.iterdir()), [path])
        database = root / 'sample.sqlite3'
        fixture(database)
        reader = Reader(database)
        window = reader.recent(window_end='2025-03-14T06:00:00Z', text_chars=2)
        self.assertTrue(window['items'][0]['truncated'])
        for result in (window, reader.search_documents(), reader.get_document(11),
                       reader.list_updates(), reader.list_updates(text_chars=0),
                       reader.list_updates(after_revision=5)):
            validator.validate(result)
        window['generated_at'] = window.pop('window_end')  # Older v1 files used this as the cutoff.
        for item in window['items']:
            self.assertEqual(item.pop('source_id'), '')
        validator.validate(window)
        window['items'][0]['source_id'] = 'src_' + 'd' * 24
        validator.validate(window)
        window['items'][0]['source_id'] = 'invalid'
        self.assertFalse(validator.is_valid(window))
        window['items'][0].pop('source_id')
        window['items'][0]['sender'] = PRIVATE
        self.assertFalse(validator.is_valid(window))


@unittest.skipUnless(HAS_MCP, '需要可选的 Python MCP 客户端')
class MCPIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_all_readers_open_sqlite_outside_the_event_loop(self):
        from ai import mcp_app

        threads = []

        class ObservedReader(Reader):
            def _snapshot(self):
                threads.append(threading.get_ident())
                return super()._snapshot()

        database = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'sample.sqlite3'
        fixture(database)
        app = mcp_app(ObservedReader(database))
        for name, params in [('get_status', {}), ('search_documents', {}), ('list_updates', {}),
                             ('get_document', {'document_id': 11})]:
            with self.subTest(tool=name):
                threads.clear()
                await app.call_tool(name, params)
                self.assertTrue(threads)
                self.assertNotIn(threading.get_ident(), threads)

    async def request(self, name, **args):
        result = await self.session.call_tool(name, args)
        # Check both human-readable MCP content and structuredContent.
        wire = result.model_dump_json()
        self.assertNotIn(PRIVATE, wire)
        self.assertNotIn(OTHER, wire)
        return result

    async def read(self, name, **args):
        result = await self.request(name, **args)
        self.assertFalse(result.isError, result.content)
        self.assertIsInstance(result.structuredContent, dict)
        self.assertEqual(json.loads(result.content[0].text), result.structuredContent)
        return result.structuredContent

    async def check_reads(self):
        tools = (await self.session.list_tools()).tools
        self.assertEqual({tool.name for tool in tools}, set(TOOLS))
        for tool in tools:
            self.assertEqual(set(tool.inputSchema['properties']), TOOLS[tool.name])
            self.assertEqual((tool.outputSchema or {}).get('type'), 'object')
            self.assertEqual(tool.outputSchema['properties']['schema']['const'],
                             'huginn.status.v1' if tool.name == 'get_status' else 'huginn.documents.v1')
            self.assertFalse(tool.outputSchema['additionalProperties'])
            required = {'get_status': 'coverage', 'get_document': 'text'}.get(tool.name, 'items')
            self.assertIn(required, tool.outputSchema['required'])
            self.assertIsNotNone(tool.annotations)
            self.assertIs(tool.annotations.readOnlyHint, True)
            self.assertIs(tool.annotations.destructiveHint, False)
            self.assertIs(tool.annotations.idempotentHint, True)
            self.assertIs(tool.annotations.openWorldHint, False)
        status = await self.read('get_status')
        self.assertEqual((status['state'], status['sync_id'], status['coverage']), ('unknown', None, None))
        self.assertTrue((await self.request('list_updates', sync_id='stale')).isError)
        matches = await self.read('search_documents', query='利率', channel='web',
                                  source='研究专栏', institution='样本研究所', category='宏观经济')
        match, = matches['items']
        self.assertEqual((match['id'], match['revision']), (11, 3))
        # This v1 fixture predates source_id. Never fall back to an unfiltered query.
        self.assertEqual(match['source_id'], '')
        scoped = await self.read('search_documents', source_id='src_' + 'a' * 24)
        self.assertEqual(scoped['items'], [])
        bad = await self.request('search_documents', source_id='src_partial')
        self.assertTrue(bad.isError)
        first = await self.read('get_document', document_id=11, revision=3)
        self.assertEqual(first['id'], 11)
        self.assertEqual(first['source_id'], '')
        self.assertEqual(first['same_url'], [])
        self.assertEqual(first['next_offset'], len(first['text']))
        self.assertTrue(0 < len(first['text']) <= 6000)
        last = await self.read('get_document', document_id=11, revision=3, offset=first['next_offset'])
        self.assertEqual(first['text'] + last['text'], BODY)
        self.assertIsNone(last['next_offset'])
        stale = await self.request('get_document', document_id=11, revision=2, offset=first['next_offset'])
        self.assertTrue(stale.isError)

        recent = await self.read('search_documents', limit=1)
        older = await self.read('search_documents', before_revision=recent['next_before_revision'])
        self.assertEqual([d['id'] for d in recent['items'] + older['items']], [11, 13])
        for sort, ids in [('updated', [13, 11]), ('collected', [11, 13])]:
            page = await self.read('search_documents', sort=sort)
            self.assertEqual([d['id'] for d in page['items']], ids)
        updates = await self.read('list_updates', after_revision=0, through_revision=5, limit=1)
        rest = await self.read('list_updates', after_revision=updates['next_after_revision'],
                               through_revision=5)
        self.assertEqual([(d['id'], d['revision']) for d in updates['items'] + rest['items']],
                         [(11, 3), (13, 5)])

    async def check_boundaries(self, other):
        for name in ('search_documents', 'list_updates'):
            visible = await self.read(name)
            self.assertEqual({i['id'] for i in visible['items']}, {11, 13})
        for doc_id in (12, 14, 15):
            result = await self.request('get_document', document_id=doc_id)
            self.assertNotIn('text', result.structuredContent or {})
        filtered = await self.request('search_documents', channel='mail')
        self.assertFalse((filtered.structuredContent or {}).get('items'))
        # SDK versions may reject or ignore extra fields. Neither may widen access.
        direct = await self.request('get_document', document_id=12, channels=['mail'], include_mail=True)
        self.assertNotIn('text', direct.structuredContent or {})
        switched = await self.request('get_document', document_id=11, database=str(other))
        if 'text' in (switched.structuredContent or {}):
            self.assertEqual(switched.structuredContent['text'], BODY[:6000])
        self.assertEqual((await self.read('get_document', document_id=13))['text'], '本期摘要')

    async def test_validation_errors_do_not_echo_a_malformed_row(self):
        from ai import mcp_app
        from mcp.server.fastmcp.exceptions import ToolError

        database = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'sample.sqlite3'
        fixture(database)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('UPDATE documents SET content_kind=?,text=? WHERE id=11', (PRIVATE, PRIVATE))
        app = mcp_app(Reader(database))
        with self.assertRaises(ToolError) as error:
            await app.call_tool('get_document', {'document_id': 11})
        self.assertNotIn(PRIVATE, str(error.exception))

    async def test_real_stdio_read_only(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryFile('w+b') as stderr:
            base = Path(directory).resolve()
            database, other = base / '离线 样本.sqlite3', base / 'other.sqlite3'
            fixture(database)
            fixture(other, other=True)
            original = database.read_bytes()
            params = StdioServerParameters(command=sys.executable, cwd=base, env={'PYTHONUTF8': '1'},
                                           args=['-B', str(SCRIPT), 'serve', '--database', str(database)])
            # The official stdio transport logs an error for every non-JSON-RPC line on stdout.
            with self.assertNoLogs('mcp.client.stdio', level='ERROR'):
                async with stdio_client(params, errlog=stderr) as (reader, writer):
                    async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=15)) as session:
                        self.session = session
                        await session.initialize()
                        await self.check_reads()
                        await self.check_boundaries(other)
            self.assertEqual(database.read_bytes(), original)
