"""One portable reference per configured source. No credentials or URLs in the ID."""
import hashlib
import json
import re
import secrets

ID_PATTERN = r'^src_[0-9a-f]{24}$'


def new_id():
    return 'src_' + secrets.token_hex(12)


def _key(src, ref):
    parts = [src.get('kind', 'web'), ref, src.get('url'), src.get('host'),
             src.get('username'), src.get('folder')]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def source_id(src):
    # Old configs and old SQLite snapshots must agree before the first file save.
    return src.get('source_id') or 'src_' + _key(src, src['name'])[:24]


def stream_key(src, *, legacy=False):
    # Keep different endpoints and mailboxes isolated even if a config is edited.
    return _key(src, src['name'] if legacy else source_id(src))


def assign_ids(rows):
    seen = set()
    for i, src in enumerate(rows, 1):
        ref = src.setdefault('source_id', source_id(src))
        if not isinstance(ref, str) or not re.fullmatch(ID_PATTERN, ref):
            raise ValueError(f'信源 {i} 的 source_id 格式无效。')
        if ref in seen:
            raise ValueError(f'信源 {i} 的 source_id 重复。')
        seen.add(ref)
    return rows
