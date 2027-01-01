"""Private per-origin Chromium directories. Chromium alone owns their contents."""
import hashlib
import os
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .common import Failure, check_url


def _data_home() -> Path:
    # Local application data only. Never fall back to the current directory.
    if sys.platform == 'win32':
        value = os.environ.get('LOCALAPPDATA')
        if not value:
            raise ValueError
        return Path(value)
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support'
    return Path.home() / '.local' / 'share'


def _directory(path: Path, *, private: bool) -> None:
    # Do not use resolve() or mkdir(parents=True), which follow existing links.
    try:
        info = path.lstat()
    except FileNotFoundError:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:  # Another worker created it. Check it as usual.
            pass
        info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError  # Includes symlinks and Windows junctions.
    if os.name != 'nt':
        mode = stat.S_IMODE(info.st_mode)
        if private:
            if info.st_uid != os.geteuid() or mode != 0o700:
                raise ValueError
        elif mode & 0o022 and not mode & stat.S_ISVTX:
            # Reject writable ancestors, except protected temporary roots like /tmp.
            raise ValueError


def profile_path(url: str, *, root: Path | None = None) -> Path:
    """Return only a WebGrab-owned user data directory. root is a test fixture."""
    try:
        if not isinstance(url, str):
            raise ValueError
        parsed = urlsplit(url)
        local = root is not None and parsed.scheme == 'http'
        check_url(url, local=local)
        if local and not parsed.port:
            raise ValueError
        port = parsed.port or 443
        origin = f'{parsed.scheme}://{parsed.hostname}:{port}'
        key = hashlib.sha256(origin.encode('ascii')).hexdigest()
        base = _data_home() if root is None else Path(root)
        if not base.is_absolute() or '..' in base.parts or base.drive.startswith('\\\\'):
            raise ValueError
        app = base / 'WebGrab'
        target = app / 'profiles' / key
        if root is None and target.is_relative_to(Path(__file__).absolute().parent.parent):
            raise ValueError
        private_root = app if root is None else base
        for part in reversed(target.parents):
            _directory(part, private=part.is_relative_to(private_root))
        _directory(target, private=True)
        return target
    except (Failure, OSError, RuntimeError, TypeError, ValueError):
        raise Failure('browser', '无法创建安全的独立浏览器目录，请检查网址、目录权限和符号链接。') from None
