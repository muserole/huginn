"""Read matching IMAP messages over verified TLS without modifying the mailbox."""
import asyncio
import base64
import hashlib
import getpass
import sys
import imaplib
import ipaddress
import os
import re
import socket
import ssl
import time
from contextlib import suppress
from email import policy
from email.message import Message
from email.parser import BytesHeaderParser
from email.utils import parsedate_to_datetime

from .access import decode_body
from .common import Failure, check_url
from .documents import clean, content
from .page import _link, parse_page
from .windows import WINDOW_FIELDS, validate_windows


MAIL_KEYS = {'host', 'username', 'folder', 'secret_env', 'auth', 'rules'}
_SHARED = {'source_id', 'name', 'kind', 'category', 'institution', 'enabled', 'interval_minutes', 'timeout'}
_PAGE = 50
_HEADER = 64 * 1024
_BODY = 512 * 1024
_MAX_UID = 2**32 - 1
_CONTROL = re.compile(r'[\x00-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]')
_DOMAIN = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]')
_TICKET = re.compile(r'\[(HUG-[0-9A-F]{16})\]', re.I | re.ASCII)
_LABEL = r'(?:原文(?:链接|地址|网址)?|阅读原文|查看原文|来源(?:链接|网址)?|source(?: url)?|original(?: article| url| link)?)'
_URL = re.compile(r'(?:^|\s)' + _LABEL + r'\s*[:：]\s*<?(https://[^\s<>"，。；]+)', re.I)


def _field(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or _CONTROL.search(value):
        raise ValueError(f'邮箱配置要求非空文本，不能含控制字符或超过 {limit} 字符。')
    return value.strip()


def validate_mail(src):
    """Normalize user-supplied fields without reading credentials or doing DNS."""
    if not isinstance(src, dict) or src.keys() - MAIL_KEYS - _SHARED - WINDOW_FIELDS or src.get('kind') != 'mail':
        raise ValueError('邮箱信源须指定 kind 为 mail，且不能有其他类型的配置项。')
    validate_windows(src)
    data = {'interval_minutes': 30, 'auth': 'password', 'folder': 'INBOX', **src}
    for key, limit in [('name', 160), ('username', 254), ('host', 253), ('secret_env', 128), ('folder', 255)]:
        data[key] = _field(data.get(key), limit)
    for key in ('institution', 'category'):
        if key in data:
            data[key] = _field(data[key], 160)
    data['host'] = host = data['host'].lower()
    try:
        check_url('https://' + host)
    except Failure:
        raise ValueError('请填写公开的 IMAP 服务器域名，使用 TLS 端口 993。') from None
    if not _DOMAIN.fullmatch(host):
        raise ValueError('邮箱服务器须为公开域名，不含协议、端口及路径。')
    if not re.fullmatch(r'HUGINN_MAIL_[A-Za-z0-9_]+', data['secret_env']):
        raise ValueError('请填写以 HUGINN_MAIL_ 开头的环境变量名，不要填写凭证。')
    if data['auth'] not in ('password', 'oauth2'):
        raise ValueError('邮箱认证方式应为 password 或 oauth2。')
    if type(data.get('enabled', True)) is not bool:
        raise ValueError('enabled 应为布尔值。')
    for key, low, high in [('interval_minutes', 1, 43200), ('timeout', 3, 60)]:
        if key in data and (type(data[key]) is not int or not low <= data[key] <= high):
            raise ValueError(f'{key} 应为 {low} 至 {high} 的整数。')
    rules = data.get('rules')
    if not isinstance(rules, list) or not 1 <= len(rules) <= 50:
        raise ValueError('请配置 1 至 50 条邮件标题匹配规则。')
    data['rules'] = []
    for rule in rules:
        if (not isinstance(rule, dict) or rule.keys() - {'keyword', 'channel', 'sender'}
                or rule.get('channel') not in ('mail', 'followup', 'patrol')):
            raise ValueError('请检查邮件规则，channel 应为 mail、followup 或 patrol。')
        item = dict(keyword=_field(rule.get('keyword'), 128), channel=rule['channel'])
        if 'sender' in rule:
            address = _field(rule['sender'], 254).casefold()
            if (not re.fullmatch(r'[^@<>,;\s]+@[^@<>,;\s]+', address)
                    or not _DOMAIN.fullmatch(address.partition('@')[2])):
                raise ValueError('发件人应为一个完整邮箱地址。')
            item['sender'] = address
        data['rules'].append(item)
    return data


class _SecureIMAP(imaplib.IMAP4_SSL):
    """Connect to a checked address while verifying the original TLS hostname."""

    def __init__(self, host, port, *, ssl_context, timeout):
        self.deadline = time.monotonic() + timeout
        super().__init__(host, port, ssl_context=ssl_context, timeout=timeout)

    def _remaining(self):
        seconds = self.deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    def _create_socket(self, timeout):
        self.debug = 0
        addresses = socket.getaddrinfo(self.host, 993, type=socket.SOCK_STREAM)
        for _, _, _, _, address in addresses:
            ip = ipaddress.ip_address(address[0])
            if not ip.is_global or ip.is_multicast:
                raise Failure('network', '邮箱服务器须解析为公网地址。')
        for family, kind, proto, _, address in addresses:
            with socket.socket(family, kind, proto) as conn:
                conn.settimeout(self._remaining())
                try:
                    conn.connect(address)
                except OSError:
                    continue
                return self.ssl_context.wrap_socket(conn, server_hostname=self.host)
        raise Failure('network', '无法连接邮箱服务器。')

    def _log(self, *args):
        # imaplib normally retains recent commands, including LOGIN.
        pass

    def read(self, size):
        if size > _BODY:
            raise Failure('layout', '邮件服务器返回的单项内容超过限制。')
        self.sock.settimeout(self._remaining())
        return super().read(size)

    def readline(self):
        self.sock.settimeout(self._remaining())
        return super().readline()

    def send(self, data):
        self.sock.settimeout(self._remaining())
        super().send(data)


def _quoted(value):
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _folder(name):
    # IMAP4rev1 uses modified UTF-7 for non-ASCII mailbox names.
    def encode(match):
        value = base64.b64encode(match[0].encode('utf-16be')).decode().rstrip('=').replace('/', ',')
        return '&' + value + '-'
    return _quoted(re.sub(r'[^\x20-\x7e]+', encode, name.replace('&', '&-')))


def _authenticate(client, src, secret):
    user = src['username']
    try:
        if src['auth'] == 'oauth2':
            reply = iter([f'user={user}\x01auth=Bearer {secret}\x01\x01'.encode()])
            status, _ = client.authenticate('XOAUTH2', lambda _: next(reply, b''))
        elif 'AUTH=PLAIN' in client.capabilities:
            reply = iter([f'\x00{user}\x00{secret}'.encode()])
            status, _ = client.authenticate('PLAIN', lambda _: next(reply, b''))
        else:
            status, _ = client.login(_quoted(user), secret)
        if status != 'OK':
            raise imaplib.IMAP4.error()
    except (imaplib.IMAP4.error, UnicodeError):
        raise Failure('auth', '邮箱认证失败，请核对账号、认证方式及环境变量中的有效凭证。') from None


def _ok(response):
    status, data = response
    if status != 'OK' or not data or data[0] is None:
        raise Failure('network', '未能完整读取邮箱响应，已保留原进度。')
    return data


def _uids(client, count, previous):
    if not count or previous == _MAX_UID:
        return []
    # Sequence ranges locate the latest messages even when UIDs contain gaps.
    # A trailing * can include the last old UID. Always filter it explicitly.
    query = (('UID', f'{previous + 1}:*') if previous is not None
             else (f'{max(1, count - _PAGE + 1)}:{count}',))
    raw = _ok(client.uid('SEARCH', None, *query))[0]
    result = sorted({int(uid) for uid in raw.split()})
    if any(not 1 <= uid <= _MAX_UID for uid in result):
        raise Failure('layout', '邮件编号无效。')
    return [uid for uid in result if uid > (previous or 0)][:_PAGE]


def _headers(client, uids):
    query = f'(UID BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE MESSAGE-ID)]<0.{_HEADER}>)'
    records = _ok(client.uid('FETCH', ','.join(map(str, uids)), query))
    headers = {}
    for i, record in enumerate(records):
        if not isinstance(record, tuple):
            continue
        prefix, raw = record
        tail = records[i + 1] if i + 1 < len(records) and isinstance(records[i + 1], bytes) else b''
        match = re.search(rb'\bUID\s+(\d+)\b', prefix + tail, re.I)
        if not match or len(raw) >= _HEADER:
            raise Failure('layout', '邮件头过长或缺少编号。')
        headers[int(match[1])] = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    if set(headers) != set(uids):
        raise Failure('network', '邮件列表在读取时发生变化，请稍后重试。')
    return headers


def _structure(records):
    """Read only BODYSTRUCTURE metadata, including IMAP quoted strings and literals."""
    raw = b''.join((r[0].rsplit(b'{', 1)[0] + b'"?"') if isinstance(r, tuple) else r for r in records)
    start = re.search(rb'\bBODYSTRUCTURE\s+\(', raw, re.I)
    if not start or len(raw) > _HEADER:
        raise Failure('layout', '邮件结构过大或无法识别。')
    stack = [[]]
    for match in re.finditer(rb'\(|\)|"(?:\\.|[^"\\])*"|[^\s()"]+', raw[start.end():]):
        token = match[0]
        if token == b'(':
            if len(stack) >= 20:
                raise Failure('layout', '邮件嵌套层次超过限制。')
            stack.append([])
        elif token == b')':
            if len(stack) == 1:
                return stack[0]
            nested = stack.pop()
            stack[-1].append(nested)
        else:
            stack[-1].append(token.strip(b'"').decode('ascii', 'replace').lower())
    raise Failure('layout', '邮件正文结构不完整。')


def _parts(node, path=''):
    """Yield just eligible text sections. Never fetch attached files or forwarded messages."""
    n = 0
    while n < len(node) and isinstance(node[n], list):
        n += 1
    if not n and node[:2] not in (['text', 'plain'], ['text', 'html']):
        return
    # RFC 3501 defines different extension offsets for multipart and text.
    p, d = (n + 1, n + 2) if n else (2, 9)
    params = node[p] if p < len(node) else None
    disposition = node[d] if d < len(node) else None
    if isinstance(disposition, list):
        if not disposition or disposition[0] != 'inline':
            return
        if len(disposition) > 1 and isinstance(disposition[1], list):
            if any(key.partition('*')[0] == 'filename' for key in disposition[1][::2]):
                return
    fields = dict(zip(params[::2], params[1::2])) if isinstance(params, list) else {}
    if any(key.partition('*')[0] == 'name' for key in fields):
        return
    if n:
        for index, child in enumerate(node[:n], 1):
            yield from _parts(child, f'{path}.{index}' if path else str(index))
    else:
        yield node[1], path or 'TEXT', fields.get('charset', ''), node[5], int(node[6])


def _public(url):
    try:
        return check_url(_link('', url)) if len(url) <= 4096 else ''
    except Failure:
        return ''


def _body(client, uid):
    structure = _structure(_ok(client.uid('FETCH', str(uid), '(BODYSTRUCTURE)')))
    for kind, section, charset, encoding, size in sorted(_parts(structure), key=lambda p: p[0] != 'plain'):
        if not size or size > _BODY:
            continue
        records = _ok(client.uid('FETCH', str(uid), f'(BODY.PEEK[{section}]<0.{_BODY}>)'))
        literals = [record[1] for record in records if isinstance(record, tuple)]
        if len(literals) != 1 or len(literals[0]) != size:
            raise Failure('network', '邮件正文不完整，已保留原进度。')
        part = Message()
        part['Content-Transfer-Encoding'] = encoding
        part.set_payload(literals[0])
        text = decode_body(part.get_payload(decode=True), 'charset=' + charset)
        links = []
        if kind == 'html':
            page = parse_page(text, '')
            text, links = page['text'], page['links']
        text = '\n'.join(' '.join(line.split()) for line in clean(text).splitlines() if line.strip())
        if text:
            source = _URL.search(text)
            url = _public(source[1].rstrip('.;,。；)）')) if source else ''
            if not url:
                url = next((_public(link['url']) for link in links
                            if re.fullmatch(_LABEL, link['title'], re.I)), '')
            return text, url
    return '', ''


def _item(client, src, uid, validity, header):
    title = ' '.join(clean(str(header.get('Subject', ''))).split())
    sender = ''
    with suppress(IndexError, ValueError, AttributeError):
        origins = header.get_all('From', [])
        if len(origins) == 1 and len(origins[0].addresses) == 1 and not origins[0].defects:
            sender = origins[0].addresses[0].addr_spec.casefold()
    rule = next((r for r in src['rules'] if r['keyword'].casefold() in title.casefold()
                 and ('sender' not in r or sender == r['sender'])), None)
    if rule is None:
        return None
    published = ''
    with suppress(ValueError, TypeError, OverflowError):
        published = parsedate_to_datetime(str(header.get('Date', ''))).isoformat()
    text, url = _body(client, uid)
    text, kind = content(text, 'full')
    identifier = str(header.get('Message-ID', '')).strip() or f'{validity}:{uid}'
    identity = '\x00'.join([src['host'], src['username'], src['folder'], identifier])
    item = dict(external_id=hashlib.sha256(identity.encode()).hexdigest(), title=title[:1024],
                channel=rule['channel'], text=text, url=url, sender=sender, published=published,
                content_kind=kind)
    if rule['channel'] == 'followup':
        ticket = _TICKET.search(title) or _TICKET.search(text)
        if ticket:
            item['failure_id'] = ticket[1].upper()
    return item


_CREDENTIALS = {}


def _binding(src):
    return (src['secret_env'], src['host'], src['username'], src['auth'])


def bind_mail_environment(sources):
    """Keep configured credentials out of child processes and unrelated draft tests."""
    for src in sources:
        if src.get('kind') == 'mail':
            value = os.environ.pop(src['secret_env'], None)
            if value:
                _CREDENTIALS[_binding(src)] = value


def prompt_mail(sources):
    """Only explicitly requested secrets, bound to the displayed account and host."""
    for src in sources:
        if src.get('kind') != 'mail' or os.environ.get(src['secret_env']):
            continue
        binding = _binding(src)
        if binding in _CREDENTIALS:
            continue
        if not sys.stdin.isatty():
            raise ValueError('--ask-mail 需要交互式终端。请使用环境变量进行无人值守启动。')
        try:
            secret = getpass.getpass(f"{src['username']} @ {src['host']}  授权码或访问令牌（回车跳过） ")
        except (EOFError, OSError):
            raise ValueError('终端无法安全读取凭证。') from None
        if secret:
            _CREDENTIALS[binding] = secret


def _read_mail(src, cursor):
    secret = _CREDENTIALS.get(_binding(src)) or os.environ.get(src['secret_env'])
    if not secret or _CONTROL.search(secret):
        raise Failure('auth', '缺少邮箱环境变量或凭证格式无效。')
    timeout = src.get('timeout', 25)
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    client = _SecureIMAP(src['host'], 993, ssl_context=context, timeout=timeout)
    try:
        _authenticate(client, src, secret)
        count = int(_ok(client.select(_folder(src['folder']), readonly=True))[0])
        validity = int(client.response('UIDVALIDITY')[1][0])
        if not 1 <= validity <= _MAX_UID or count < 0:
            raise Failure('layout', '邮件文件夹标识无效。')
        previous = cursor['uid'] if cursor and cursor['uidvalidity'] == validity else None
        uids = _uids(client, count, previous)
        headers = _headers(client, uids) if uids else {}
        items = []
        for uid in uids:
            entry = _item(client, src, uid, validity, headers[uid])
            if entry:
                items.append(entry)
        result = dict(status='ok', method='imap', items=items,
                      cursor=dict(uidvalidity=validity, uid=uids[-1] if uids else previous or 0))
        short = sum(item['content_kind'] == 'title' for item in items)
        if short:
            result['message'] = f'本轮匹配 {len(items)} 封，其中 {short} 封无可读正文或超过大小限制，仅保留标题等信息。'
        return result
    finally:
        try:
            client.logout()
        except Exception:
            with suppress(Exception):
                client.shutdown()


async def fetch_mail(src, cursor=None):
    """Advance a cursor only on complete success. The caller owns persistence."""
    try:
        source = validate_mail(src)
        if cursor is not None and (not isinstance(cursor, dict) or
                any(type(cursor.get(k)) is not int or not low <= cursor[k] <= _MAX_UID
                    for k, low in [('uid', 0), ('uidvalidity', 1)])):
            raise ValueError('邮箱进度无效。')
    except ValueError as exc:
        return dict(status='layout', method='imap', message=str(exc))
    try:
        async with asyncio.timeout(source.get('timeout', 25)):
            return await asyncio.to_thread(_read_mail, source, cursor)
    except Failure as exc:
        return dict(status=exc.kind, method='imap', message=exc.detail)
    except TimeoutError:
        return dict(status='timeout', method='imap', message='邮箱读取超时，已保留原进度。')
    except ssl.SSLError:
        return dict(status='network', method='imap', message='邮箱 TLS 连接失败，请核对服务器及证书。')
    except Exception:
        # IMAP exceptions can include raw server responses and credentials.
        return dict(status='network', method='imap', message='邮箱读取失败，请检查网络、文件夹及 IMAP 服务。')
