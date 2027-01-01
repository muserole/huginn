"""Daily monitoring windows in an explicit source time zone, independent of the server."""
import re
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_TIMEZONE = 'Asia/Shanghai'
WINDOW_FIELDS = {'monitor_windows', 'monitor_timezone'}
_CLOCK = r'(?:[01][0-9]|2[0-3]):[0-5][0-9]'
_RANGE = re.compile(fr'({_CLOCK})-({_CLOCK}|24:00)')
_DAY = 24 * 60


def monitor_zone(src):
    name = src.get('monitor_timezone', DEFAULT_TIMEZONE)
    if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_+./-]{1,128}', name):
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    raise ValueError('监测时区无效，请填写 Asia/Shanghai 等 IANA 时区名。')


def validate_windows(src):
    if 'monitor_timezone' in src or src.get('monitor_windows'):
        monitor_zone(src)
    values = src.get('monitor_windows', [])
    if not isinstance(values, list) or len(values) > 24:
        raise ValueError('监测时段应为数组，每天最多 24 段。')
    for item in values:
        match = _RANGE.fullmatch(item) if isinstance(item, str) else None
        if not match or match[1] == match[2]:
            raise ValueError('监测时段请填写 08:00-10:00 等格式，起止不能相同，24:00 只能用作终点。')


def _minute(value):
    return int(value[:2]) * 60 + int(value[3:])


@lru_cache(maxsize=1024)
def _local_day(windows):
    # The union of half-open intervals, one flag per wall-clock minute.
    flags = bytearray(_DAY)
    for item in windows:
        start, end = map(_minute, item.split('-'))
        if end < start:
            end += _DAY
        for m in range(start, end):
            flags[m % _DAY] = 1
    if not any(flags):
        raise ValueError('监测时段至少需要一分钟。')
    return bytes(flags)


@lru_cache(maxsize=4096)
def _utc_day(day, zone, local):
    """Map real UTC minutes to wall-clock minutes, including DST gaps and repeated hours."""
    first = datetime.fromtimestamp(day, zone)
    if first.utcoffset() == datetime.fromtimestamp(day + 86399, zone).utcoffset():
        shift = first.hour * 60 + first.minute
        return local[shift:] + local[:shift]
    times = (datetime.fromtimestamp(t, zone) for t in range(day, day + 86400, 60))
    return bytes(local[t.hour * 60 + t.minute] for t in times)


def in_window(src, now):
    return next_window(src, now) == now


def next_window(src, due, *, now=None):
    """Advance a deadline to an open window. Never catch up a closed window on restart."""
    if due is None or not src.get('monitor_windows'):
        return due
    local = _local_day(tuple(src['monitor_windows']))
    if 0 not in local:
        return due
    zone = monitor_zone(src)
    when = due if now is None else max(now, due)
    day = int(when // 86400) * 86400
    minute = int((when - day) // 60)
    flags = _utc_day(day, zone, local)
    if flags[minute]:
        if due == when:
            return due
        # Preserve queue order and count overdue time only since the current opening.
        previous = _utc_day(day - 86400, zone, local)
        start = (previous + flags).rfind(0, 0, _DAY + minute) + 1 - _DAY
        return max(due, day + start * 60)
    while True:
        start = flags.find(1, minute)
        if start >= 0:
            return day + start * 60
        day += 86400
        flags = _utc_day(day, zone, local)
        minute = 0
