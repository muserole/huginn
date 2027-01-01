"""MCP over OpenSSH stdio. Only the server operator selects the read scope."""
import os
from pathlib import Path
import re
import shlex
import sys
import unicodedata

from .reader import PUBLIC, Reader


def ssh_config(alias):
    """Use a dedicated Host alias in the client's trusted OpenSSH configuration."""
    if not isinstance(alias, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', alias):
        raise ValueError('请使用 1 至 64 位的 SSH 别名，以英文字母开头，仅含字母、数字、下划线和短横线。')
    options = [
        'BatchMode=yes', 'PreferredAuthentications=publickey', 'IdentitiesOnly=yes',
        'StrictHostKeyChecking=yes', 'UpdateHostKeys=no', 'ClearAllForwardings=yes',
        'ForwardAgent=no', 'ForwardX11=no', 'Tunnel=no', 'PermitLocalCommand=no',
        'ControlMaster=no', 'ControlPath=none',
    ]
    # Explicit command avoids opening an interactive shell if a key was misconfigured.
    args = ['-T', *[arg for option in options for arg in ('-o', option)], alias, 'huginn-mcp']
    return {'mcpServers': {'huginn': {'command': 'ssh', 'args': args}}}


def _check_text(value):
    if not isinstance(value, str) or any(unicodedata.category(c) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp')
                                        for c in value):
        raise ValueError('路径和授权范围必须是单行文本，不能含控制字符。')


def ssh_restriction(database, channels=PUBLIC, sources=()):
    """Generate authorized_keys options on the POSIX host which runs ai.py."""
    if os.name != 'posix':
        raise ValueError('请在实际运行资料库的 POSIX 服务器上生成 SSH 强制命令。')
    if isinstance(channels, (str, bytes)) or isinstance(sources, (str, bytes)):
        raise ValueError('请分别用列表指定允许的渠道与信源。')
    channels, sources = tuple(channels), tuple(sources)
    for field in (os.fspath(database), sys.executable, *channels, *sources):
        _check_text(field)
    reader = Reader(database, channels, sources)
    program = Path(__file__).resolve().parents[1] / 'ai.py'
    argv = [sys.executable, str(program), 'serve', '--database', str(reader.database),
            '--channels', ','.join(reader.channels)]
    # Bind option values even for names starting with a dash. SSH_ORIGINAL_COMMAND
    # is never evaluated. shlex quotes for the shell, then escape " for sshd.
    argv.extend('--source=' + source for source in reader.sources)
    command = shlex.join(argv)
    _check_text(command)
    return 'restrict,command="' + command.replace('"', r'\"') + '"'
