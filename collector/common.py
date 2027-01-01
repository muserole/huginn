"""Shared response and destination policy. Only trusted operators supply source URLs."""
import asyncio
import ipaddress
import math
import re
import socket
import time
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlsplit, unquote
from urllib.request import getproxies, proxy_bypass


SECRET_KEYS = {'token', 'key', 'sig', 'secret', 'code', 'session', 'sessionid', 'auth',
               'access_token', 'auth_token', 'oauth_token', 'refresh_token', 'password', 'apikey',
               'api_key', 'signature', 'x-amz-signature'}


class Failure(Exception):
    def __init__(self, kind, detail, retry_after=None, *, pause=False):
        self.pause = pause or kind == "limited" or retry_after is not None
        self.origin = None
        self.kind = kind
        self.detail = detail
        self.retry_after = retry_after
        super().__init__(detail)


def check_url(url, local=False):
    try:
        u = urlsplit(url)
        if any(k.lower() in SECRET_KEYS for part in (u.query, u.fragment)
               for k, _ in parse_qsl(part, keep_blank_values=True)):
            raise ValueError
        host = (u.hostname or '').rstrip('.').lower()
        port = u.port
        ip = None
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            pass
        bad_host = (not host or '.' not in host or ip is not None or
                    host.endswith(('.local', '.internal', '.localhost', '.lan', '.home', '.arpa')) or
                    not re.fullmatch(r'[a-z0-9.-]+\.[a-z][a-z0-9-]*', host))
        dev = local and u.hostname == '127.0.0.1' and u.scheme == 'http'
        if (not dev and (local or u.scheme != 'https' or bad_host or port not in (None, 443))
                or u.username is not None or '\\' in url or re.search(r'[\x00-\x20]', url)
                or re.search(r'\.pdf(?:$|[/?#])', unquote(url), re.I)):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise Failure('blocked', '目标须为许可的公开 HTTPS 入口，不含登录信息和附件。') from None
    return url


async def check_destination(url, local=False):
    """Defense in depth for a trusted desktop CLI, not a network sandbox."""
    check_url(url, local)
    if local:
        return
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            urlsplit(url).hostname, 443, type=socket.SOCK_STREAM)
    except OSError:
        # Some managed HTTPS gateways perform DNS remotely. HTTPX still uses
        # the configured gateway, which must enforce the outbound policy.
        if getproxies().get('https') and not proxy_bypass(urlsplit(url).hostname):
            return
        raise Failure('network', '无法解析域名，请检查地址与网络。') from None
    for info in addresses:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            raise Failure('blocked', '仅访问公网地址。')
    if not addresses:
        raise Failure('network', '域名未返回可用地址。')


def retry_seconds(value):
    if not value:
        return None
    try:
        raw = str(value).strip()
        if raw.isdecimal():
            return min(315360000, int(raw))
        return max(0, math.ceil(parsedate_to_datetime(raw).timestamp() - time.time()))
    except (ValueError, OverflowError, TypeError, OSError):
        return None


CHALLENGE = re.compile(
    r'(?:just a moment|access denied|forbidden|attention required|captcha|security (?:check|verification)|'
    r'(?:robot|bot) (?:check|verification)|checking your browser(?: before accessing)?|'
    r"(?:please )?verify (?:that )?you(?: are|['’]re) (?:a )?human|are you a robot\??|"
    r'(?:please )?(?:log ?in|sign in)(?: to continue)?|(?:请完成)?(?:安全|人机)验证|请先登录)'
    r'(?:[.!…。：！:]+)?(?:\s*[|–—-].*)?$', re.I)


def _gate(text):
    # A script, footer widget or discussion of CAPTCHA is not itself a gate.
    from lxml import etree, html

    fragment = text[:240000]
    if not fragment.strip():
        return False
    try:
        parser = html.HTMLParser(no_network=True, encoding='utf-8')
        doc = html.document_fromstring(fragment.encode('utf-8', 'replace'), parser=parser)
    except (ValueError, etree.ParserError):
        return False
    interstitial = bool(doc.xpath('//script[starts-with(@src, "/_Incapsula_Resource?")]'))
    for frame in doc.xpath('//iframe[starts-with(@src, "/_Incapsula_Resource?")]'):
        # Incident IDs in fallback text aren't article content.
        frame.drop_tree()
        interstitial = True
    for node in doc.xpath('//script|//style|//template|//footer|//aside|//nav|//*[@hidden]'):
        if node.getparent() is not None:
            node.drop_tree()
    for node in doc.xpath('//title|//h1')[:5]:
        if CHALLENGE.fullmatch(' '.join(node.text_content().split())):
            return True
    body = doc.find('body')
    visible = ' '.join(' '.join(body.itertext()).split()) if body is not None else ''
    # With omitted <body> libxml may put visible content after a script in <head>.
    if interstitial and not visible:
        for node in doc.xpath('//head/title'):
            node.drop_tree()
        if not doc.text_content().strip():
            return True
    if not visible and '/cdn-cgi/challenge-platform/' in fragment:
        return True
    if len(visible) > 500:
        return False
    if CHALLENGE.fullmatch(visible) or re.search(
            r'\b(?:verify (?:that )?you are human|confirm you are not a robot|'
            r'please complete the captcha|checking your browser)\b|请完成(?:安全|人机)验证', visible, re.I):
        return True
    for node in doc.xpath('//input|//iframe|//form|//div'):
        if node.tag == 'input' and node.get('type', '').lower() == 'password':
            return True
        attrs = ' '.join(node.get(k, '') for k in ('id', 'name', 'class', 'src'))
        if re.search(r'cf-chl-|challenge-(?:platform|form)|(?:^|[.\s/-])(?:(?:h|re)?captcha|cf-turnstile)\b',
                     attrs, re.I):
            return True
    return False


def check_response(status, headers, text):
    h = {k.lower(): v for k, v in headers.items()}
    after = retry_seconds(h.get('retry-after'))
    if status == 429:
        raise Failure('limited', '站点限流，请按站点要求稍后再试。', after)
    if h.get('cf-mitigated', '').strip().lower() == 'challenge':
        raise Failure('blocked', '收到 Cloudflare 验证页，当前无法自动读取。', pause=True)
    if status in (401, 403, 407, 451):
        raise Failure('blocked', '站点拒绝访问或要求验证，请人工核对授权。', pause=True)
    if status in (404, 410):
        raise Failure('missing', '未找到页面，请核对网址。')
    if status == 304:
        return
    if ('application/pdf' in h.get('content-type', '').lower()
            or 'attachment' in h.get('content-disposition', '').lower()
            or text.lstrip('\ufeff \t\r\n').startswith('%PDF')):
        raise Failure('blocked', '已跳过附件，请提供网页地址。')
    if text and _gate(text):
        raise Failure('blocked', '疑似验证页或登录页，请人工确认访问权限。', pause=True)
    if status >= 500:
        raise Failure('network', '服务端暂时不可用，请稍后再试。', after)
    if status != 200:
        raise Failure('layout', '响应不完整，请核对跳转和目标网址。')
