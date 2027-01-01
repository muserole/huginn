"""An in-memory IMAP transcript exercises imaplib itself without network or accounts."""
import base64
import io
import json
import os
import re
import socket
import ssl
import unittest
from email import policy
from email.message import EmailMessage
from unittest.mock import patch

from collector.mailbox import _SecureIMAP, bind_mail_environment, fetch_mail, prompt_mail, validate_mail
from collector.watch import settings


ENV = 'HUGINN_MAIL_FIXTURE'
SECRET = 'only-a-test-value'
SOURCE = dict(name='研究快报', kind='mail', host='imap.example.org',
              username='reader@example.org', secret_env=ENV,
              rules=[dict(keyword='补查', channel='followup', sender='staff@example.org'),
                     dict(keyword='PATROL', channel='patrol'),
                     dict(keyword='研究', channel='mail')])


def mail(title='研究报告', text='国内生产总值', *, subtype='plain', sender='staff@example.org',
         charset='utf-8', message_id=None):
    header = EmailMessage(policy=policy.SMTP)
    header['Subject'] = title
    header['From'] = f'研究团队 <{sender}>'
    header['Date'] = 'Wed, 10 Dec 2025 16:00:00 +0800'
    if message_id:
        header['Message-ID'] = message_id
    body = base64.b64encode(text.encode(charset))
    structure = (f'("TEXT" "{subtype}" ("CHARSET" "{charset}") NIL NIL "BASE64" {len(body)} 1 '
                 'NIL NIL NIL NIL)')
    return header.as_bytes(), structure, {'TEXT': body}


class Server(io.BytesIO):
    """Reply only to read-only commands. No socket is created."""
    def __init__(self, data, validity=17):
        super().__init__(b'* OK ready\r\n')
        self.data, self.validity = data, validity
        self.commands = []
        self.auth = None
        self.invalid = False

    def makefile(self, mode):
        return self

    def shutdown(self, how):
        pass

    def settimeout(self, seconds):
        self.timeout = seconds

    def append(self, data):
        pos = self.tell()
        self.seek(0, 2)
        self.write(data)
        self.seek(pos)

    def sendall(self, raw):
        if self.auth:
            if raw == b'\r\n':
                self.append(self.auth + b' OK authenticated\r\n')
                self.auth = None
            else:
                self.oauth = base64.b64decode(raw).startswith(b'user=reader@example.org\x01auth=Bearer ')
            return
        tag, command = raw.strip().split(b' ', 1)
        command = command.decode()
        ids = sorted(self.data)
        self.commands.append('LOGIN' if command.startswith('LOGIN ') else command)
        if command == 'CAPABILITY':
            self.append(b'* CAPABILITY IMAP4rev1 AUTH=XOAUTH2\r\n')
        elif command.startswith('LOGIN '):
            if self.invalid:
                self.append(tag + b' NO ' + SECRET.encode() + b'\r\n')
                return
        elif command == 'AUTHENTICATE XOAUTH2':
            self.auth = tag
            self.append(b'+ \r\n')
            return
        elif command.startswith('EXAMINE '):
            self.append(f'* {len(ids)} EXISTS\r\n* OK [UIDVALIDITY {self.validity}] folder\r\n'.encode())
        elif command.startswith('UID SEARCH '):
            if ' UID ' in command:
                start = int(command.split()[-1].split(':')[0])
                ids = [x for x in ids if x >= min(start, ids[-1])]
            else:
                start, stop = map(int, command.split()[-1].split(':'))
                ids = ids[start - 1:stop]
            self.append(('* SEARCH ' + ' '.join(map(str, ids)) + '\r\n').encode())
        elif command.startswith('UID FETCH '):
            for uid in map(int, command.split()[2].split(',')):
                header, structure, sections = self.data[uid]
                start = f'* {ids.index(uid) + 1} FETCH (UID {uid} '
                if 'BODYSTRUCTURE' in command:
                    self.append((start + 'BODYSTRUCTURE ' + structure + ')\r\n').encode())
                else:
                    section = re.search(r'BODY\.PEEK\[(.*?)\]', command)[1]
                    value = header if section.startswith('HEADER.FIELDS') else sections[section]
                    self.append((start + f'BODY[{section}]<0> ' + '{%d}\r\n' % len(value)).encode())
                    self.append(value + b')\r\n')
        elif command == 'LOGOUT':
            self.append(b'* BYE closing\r\n')
        else:
            raise AssertionError('Unexpected IMAP command')
        self.append(tag + b' OK complete\r\n')


class MailTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {ENV: SECRET}))
        self.dns = self.enterContext(patch('socket.getaddrinfo', side_effect=AssertionError('No DNS')))

    async def read(self, mailbox, cursor=None, **overrides):
        def connect(client, timeout):
            self.assertEqual(client.host, SOURCE['host'])
            self.assertEqual(client.port, 993)
            self.assertTrue(client.ssl_context.check_hostname)
            self.assertEqual(client.ssl_context.verify_mode, ssl.CERT_REQUIRED)
            return mailbox

        with patch.object(_SecureIMAP, '_create_socket', connect):
            result = await fetch_mail(dict(SOURCE, **overrides), cursor)
        self.assertNotIn(SECRET, json.dumps(result))
        self.dns.assert_not_called()
        return result

    def test_validation_and_defaults(self):
        cfg = validate_mail(dict(SOURCE, host=' IMAP.EXAMPLE.ORG '))
        self.assertEqual(cfg['host'], SOURCE['host'])
        self.assertEqual((cfg['folder'], cfg['interval_minutes'], cfg['auth']), ('INBOX', 30, 'password'))
        self.assertNotIn(SECRET, str(cfg))
        for bad in [dict(kind='web'), dict(host='::1'), dict(host='127.0.0.1'), dict(host='mail.local'),
                    dict(host='imap.example.org:143'), dict(host='https://example.org'), dict(username='a\r\nb'),
                    dict(password=SECRET), dict(secret_env='SECRET'), dict(secret_env='HUGINN_MAIL_'),
                    dict(auth='plain'), dict(timeout=True), dict(enabled='true'), dict(interval_minutes=0),
                    dict(rules=[]), dict(rules=[{}]), dict(rules=[dict(channel='mail', keyword='')]),
                    dict(rules=[dict(channel='mail', keyword='文', sender='Someone <user@example.org>')]),
                    dict(rules=[dict(channel='other', keyword='x')])]:
            with self.subTest(bad=bad), self.assertRaises(ValueError) as error:
                validate_mail(dict(SOURCE, **bad))
            self.assertNotIn(SECRET, str(error.exception))

    async def test_prompt_bound_to_one_account_without_writing_environment(self):
        cfg = validate_mail(SOURCE)
        with patch.dict(os.environ, {}, clear=True), patch('collector.mailbox._CREDENTIALS', {}), \
                patch('sys.stdin.isatty', return_value=True), patch('getpass.getpass', return_value=SECRET) as ask:
            prompt_mail([dict(kind='web'), cfg, cfg])
            ask.assert_called_once()
            self.assertNotIn(ENV, os.environ)
            self.assertNotIn(SECRET, str(cfg))
            self.assertEqual((await self.read(Server({})))['status'], 'ok')
            for changed in (dict(host='other.example.org'), dict(username='other@example.org'), dict(auth='oauth2')):
                other = dict(cfg, name='新邮箱', **changed)
                self.assertEqual((await fetch_mail(other))['status'], 'auth')
                with self.assertRaises(ValueError):
                    settings([cfg, other])
            settings([cfg, dict(cfg, name='其他文件夹', folder='Reports')])

    async def test_startup_credential_cannot_be_reused_for_another_host(self):
        with patch('collector.mailbox._CREDENTIALS', {}), patch('getpass.getpass') as ask:
            cfg = validate_mail(SOURCE)
            bind_mail_environment([cfg])
            prompt_mail([cfg])
            ask.assert_not_called()
            self.assertNotIn(ENV, os.environ)
            self.assertEqual((await self.read(Server({})))['status'], 'ok')
            result = await fetch_mail(dict(cfg, host='other.example.org'))
            self.assertEqual(result['status'], 'auth')
            self.dns.assert_not_called()

    async def test_ordered_rules_chinese_mime_and_oauth(self):
        messages = {
            1: mail('补查 PATROL [hug-0123456789abcdef]', '原文：https://reports.example.org/n?utm_source=test'),
            2: mail('pAtRoL 研究', '来源：https://reports.example.org/p?token=private'),
            3: mail('研究快讯', '普通正文 https://unrelated.example.org/link', charset='gbk'),
            4: mail('补查', sender='other@example.org'),
            5: mail('周报'),
        }
        server = Server(messages)
        result = await self.read(server, folder='资料 & 信件', auth='oauth2')
        self.assertEqual(result['status'], 'ok', result)
        self.assertTrue(server.oauth)
        self.assertTrue(any(c.startswith('EXAMINE "&') and '&-' in c for c in server.commands))
        self.assertFalse(any(c.startswith(('SELECT', 'STORE', 'CLOSE', 'EXPUNGE')) for c in server.commands))
        self.assertFalse(any('BODY[' in c for c in server.commands))
        self.assertFalse(any(c.startswith('UID FETCH 4 ') or c.startswith('UID FETCH 5 ') for c in server.commands))
        self.assertEqual(result['cursor'], {'uidvalidity': 17, 'uid': 5})
        self.assertEqual([item['channel'] for item in result['items']], ['followup', 'patrol', 'mail'])
        a, b, c = result['items']
        self.assertEqual(a['failure_id'], 'HUG-0123456789ABCDEF')
        self.assertEqual(a['url'], 'https://reports.example.org/n')
        self.assertEqual(a['sender'], 'staff@example.org')
        self.assertEqual(a['published'], '2025-12-10T16:00:00+08:00')
        self.assertEqual(b['url'], '')
        self.assertEqual(c['title'], '研究快讯')
        self.assertIn('普通正文', c['text'])
        self.assertEqual(c['url'], '')

    async def test_html_followup_and_attachments(self):
        header, html, body = mail('补查', '<main>标题<script>secret()</script><p>[HUG-1234567890AbCdEf]</p>'
                                  '<a href="https://news.example.org/1">阅读原文</a>'
                                  '<img src="https://tracker.example.org/a"></main>', subtype='html')
        attachment = '("TEXT" "PLAIN" NIL NIL NIL "7BIT" 5 1 NIL ("ATTACHMENT" ("FILENAME" "file.txt")))'
        structure = f'({attachment}({html} "ALTERNATIVE") "MIXED" ("BOUNDARY" "test"))'
        server = Server({3: (header, structure, {'2.1': body['TEXT']})})
        result = await self.read(server)
        self.assertEqual(result['status'], 'ok', result)
        item, = result['items']
        self.assertEqual(item['url'], 'https://news.example.org/1')
        self.assertEqual(item['failure_id'], 'HUG-1234567890ABCDEF')
        self.assertIn('标题', item['text'])
        self.assertNotIn('secret', item['text'])
        self.assertTrue(any('BODY.PEEK[2.1]' in c for c in server.commands))
        self.assertFalse(any('BODY.PEEK[1]' in c for c in server.commands))

    async def test_prefer_plain_text_never_read_named_or_embedded_mail(self):
        header, html, _ = mail('研究', '<p>网页</p>', subtype='html')
        _, plain, parts = mail('研究', '纯文本优先')
        inline = '("TEXT" "PLAIN" NIL NIL NIL "7BIT" 5 1 NIL ("INLINE" ("FILENAME*" "file.txt")))'
        envelope = '("MESSAGE" "RFC822" NIL NIL NIL "7BIT" 999 NIL ' + plain + ' 1)'
        structure = f'({inline}{envelope}({html}{plain} "ALTERNATIVE") "MIXED")'
        server = Server({1: (header, structure, {'3.2': parts['TEXT']})})
        result = await self.read(server)
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['items'][0]['text'], '纯文本优先')
        self.assertTrue(any('BODY.PEEK[3.2]' in c for c in server.commands))

    async def test_multiple_from_addresses_do_not_match_exact_sender(self):
        header, structure, sections = mail('补查')
        extra = b'From: other@example.org\r\n' + header
        result = await self.read(Server({1: (extra, structure, sections)}))
        self.assertEqual(result['items'], [])
        self.assertEqual(result['cursor']['uid'], 1)

    async def test_incremental_initial_recent_and_uidvalidity_reset(self):
        messages = {i: mail('其他') for i in range(1, 152)}
        messages[102] = mail(message_id='<newsletter@example.org>')
        first = await self.read(Server(messages))
        self.assertEqual(first['status'], 'ok', first)
        self.assertEqual(first['cursor']['uid'], 151)
        self.assertEqual(len(first['items']), 1)
        second = await self.read(Server(messages), first['cursor'])
        self.assertEqual(second['items'], [])
        self.assertEqual(second['cursor'], first['cursor'])
        reset = await self.read(Server({1: messages[102]}, validity=18), second['cursor'])
        self.assertEqual(reset['cursor'], {'uidvalidity': 18, 'uid': 1})
        self.assertEqual(reset['items'][0]['external_id'], first['items'][0]['external_id'])
        empty = await self.read(Server({}))
        self.assertEqual(empty['cursor']['uid'], 0)
        for last in [50, 100, 150, 151]:
            empty = await self.read(Server(messages), empty['cursor'])
            self.assertEqual(empty['cursor']['uid'], last)

    async def test_large_part_is_metadata_only_but_incomplete_transfer_preserves_cursor(self):
        header, _, _ = mail()
        large = (header, '("TEXT" "PLAIN" NIL NIL NIL "7BIT" 999999 1)', {})
        server = Server({1: large, 2: mail()})
        result = await self.read(server)
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['cursor']['uid'], 2)
        self.assertIn('仅保留标题', result['message'])
        self.assertEqual([i['content_kind'] for i in result['items']], ['title', 'full'])
        self.assertFalse(any('UID FETCH 1 (BODY.PEEK[TEXT]' in line for line in server.commands))
        incomplete = (header, '("TEXT" "PLAIN" NIL NIL NIL "7BIT" 50 1)', {'TEXT': b'partial'})
        result = await self.read(Server({1: mail(), 2: incomplete}))
        self.assertNotEqual(result['status'], 'ok')
        self.assertNotIn('cursor', result)
        self.assertNotIn('items', result)

    async def test_no_credentials_or_server_error_in_result(self):
        server = Server({})
        server.invalid = True
        failed = await self.read(server)
        self.assertEqual(failed['status'], 'auth')
        self.assertNotIn('cursor', failed)
        with patch.dict(os.environ, {}, clear=True):
            missing = await fetch_mail(SOURCE)
        self.assertEqual(missing['status'], 'auth')
        self.dns.assert_not_called()
        invalid = await fetch_mail(SOURCE, {'uidvalidity': 100, 'uid': -1})
        self.assertEqual(invalid['status'], 'layout')
        self.dns.assert_not_called()

    async def test_non_public_dns_rejected_before_connecting(self):
        self.dns.side_effect = None
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 993))
                                 for ip in ('8.8.8.8', '10.0.0.1')]
        with patch('collector.mailbox.socket.socket', side_effect=AssertionError('No network')) as conn:
            result = await fetch_mail(SOURCE)
        self.assertIn('公网', result['message'])
        self.assertNotIn('cursor', result)
        conn.assert_not_called()
