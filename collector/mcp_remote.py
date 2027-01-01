"""Generate remote client settings without connecting to the selected host."""
import ipaddress
import re
import shlex
import sys
from pathlib import Path
from urllib.parse import urlsplit


def endpoint(value):
    """Only one origin and the literal /mcp resource are forwarded by the proxy."""
    error = '请填写完整 HTTPS 地址，例如 https://research.example.org/mcp，不能含账号、查询参数或片段。'
    if not isinstance(value, str) or len(value) > 320 or not re.fullmatch(
            r'https://(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?/mcp', value):
        raise ValueError(error)
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
        if port == 0 or not host or len(host) > 253:
            raise ValueError
        if ':' in host:
            ipaddress.IPv6Address(host)
            host = '[' + host + ']'
        elif any(not re.fullmatch('[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part)
                 for part in host.split('.')):
            raise ValueError
    except ValueError:
        raise ValueError(error) from None
    authority = host if port in (443, None) else f'{host}:{port}'
    return f'https://{authority}/mcp'


def http_config(url):
    return {'mcpServers': {'huginn': {'httpUrl': endpoint(url),
            'headers': {'Authorization': 'Bearer ${HUGINN_MCP_TOKEN}'}}}}


def _command(argv):
    if sys.platform != 'win32':
        return shlex.join(argv)
    # The operator copies this into PowerShell. Quote paths, including Program Files.
    if any(re.search(r'[\r\n\x00\u2018-\u201b]', arg) for arg in argv):
        raise ValueError('请使用不含换行符或弯引号的路径。')
    return "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in argv)


def remote_settings(database, request):
    if request.get('transport') == 'ssh':
        from .mcp_ssh import ssh_config, ssh_restriction
        return dict(config=ssh_config(request.get('alias')), restriction=ssh_restriction(database))
    if request.get('transport') != 'http':
        raise ValueError('请选择 SSH 或远程 HTTPS。')
    url = endpoint(request.get('url'))
    program = Path(__file__).resolve().parent.parent / 'ai.py'
    base = [sys.executable, str(program)]
    db = ['--database', str(Path(database).resolve())]
    return dict(config=http_config(url),
                create=_command(base + ['key', 'create', 'desktop'] + db + ['--channels', 'web,rss']),
                start=_command(base + ['http'] + db + ['--public-url', url]))
