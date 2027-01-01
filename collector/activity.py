"""On-demand source-hour histograms. No background collection or model training."""
import json
from datetime import datetime, timedelta, timezone

from .documents import publication_key
from .source_ids import source_id, stream_key
from .windows import monitor_zone


LOOKBACK = 90
MIN_DAYS = 5


def _windows(counts, days):
    """Offer buffered windows only if a few repeat hours cover most observations."""
    if days < MIN_DAYS:
        return []
    cutoff = max(3, max(counts) / 2)
    peaks = [h for h, count in enumerate(counts) if count >= cutoff]
    if not peaks or len(peaks) > 4 or sum(counts[h] for h in peaks) * 2 < sum(counts):
        return []
    active = {(h + shift) % 24 for h in peaks for shift in (-1, 0, 1)}
    starts = [h for h in sorted(active) if (h - 1) % 24 not in active]
    result = []
    for start in starts:
        end = start + 1
        while end % 24 in active:
            end += 1
        result.append(f'{start:02}:00-{end % 24 or 24:02}:00')
    return result


def _instant(value):
    # Date-only and zone-less publication labels do not encode an instant.
    stamp = publication_key(value)
    if stamp.endswith('+00:00'):
        return datetime.fromisoformat(stamp)
    return None


def activity(db, src, now, zone=None):
    """Group by local date and hour so one large release cannot dominate the chart."""
    tz = monitor_zone(src if zone is None else {'monitor_timezone': zone})
    end = datetime.fromtimestamp(now, timezone.utc)
    start = end - timedelta(days=LOOKBACK)
    published, observed = set(), set()
    fixed = src.get('track') == 'text'
    mail = src.get('kind') == 'mail'
    midnight = False

    def add(bucket, when):
        if when and start <= when <= end:
            local = when.astimezone(tz)
            bucket.add((local.date(), local.hour))

    if fixed or mail:
        # Fixed pages overwrite a single document. Use the bounded event tail,
        # which also lets us count matching mail arrivals without reading bodies.
        ref = source_id(src)
        for raw, in db.execute('SELECT data FROM events ORDER BY id DESC LIMIT 5000'):
            if ref not in raw:
                continue
            item = json.loads(raw)
            if item.get('source_id') != ref:
                continue
            if (fixed and item.get('kind') == 'changed' and item.get('url') == src['url']
                    or mail and item.get('kind') == 'added'):
                add(observed, _instant(item.get('at')))
    else:
        key = stream_key(src)
        # Skip initial discovery of the archive, but keep its dated publications.
        first, = db.execute('SELECT min(collected_at) FROM documents WHERE stream=?', (key,)).fetchone()
        for pub, seen in db.execute('''SELECT published,collected_at FROM documents WHERE stream=?
                                       ORDER BY id DESC LIMIT 3000''', (key,)):
            instant = _instant(pub)
            if instant and start <= instant <= end:
                # Several RSS providers encode calendar dates as 00:00:00 UTC.
                if not (instant.hour or instant.minute or instant.second):
                    midnight = True
                else:
                    add(published, instant)
            if seen != first:
                add(observed, _instant(seen))

    def days(rows):
        return len({d for d, _ in rows})

    # Never mix publishing and polling clocks, even for sparse sources.
    use_pub = days(published) >= MIN_DAYS or (bool(published) and days(observed) < MIN_DAYS)
    rows = published if use_pub else observed
    counts = [0] * 24
    for _, hour in rows:
        counts[hour] += 1
    n = days(rows)
    return dict(basis='published' if use_pub else 'observed', timezone=tz.key, days=n,
                hours=counts, windows=_windows(counts, n), midnight=midnight,
                lookback=LOOKBACK, min_days=MIN_DAYS)
