"""One event loop, bounded simultaneous sites, no parallel writers or durable job queue."""
import asyncio
import time

from .access import origin
from .windows import next_window


DEFAULT_WORKERS = 3
MAX_WORKERS = 6


def sites(src):
    """A browser may load explicitly allowed resource origins. Reserve those as well."""
    if src.get('kind') == 'mail':
        return {('imap', src['host'].lower(), 993)}
    keys = {origin(src['url']), *(origin(url) for url in src.get('resource_origins', []))}
    if src.get('session'):
        # Sessions owns a single Playwright runtime with persistent contexts.
        keys.add(('session',))
    return keys


def planned_at(src, meta, force=None, *, now=None, poll=False):
    if not src.get('enabled', True):
        return None
    now = time.time() if now is None else now
    due = meta['next_check']
    held = meta.get('site_wait') and (due is None or due > now)
    if src.get('session') and not held:
        if src['name'] == force or poll:
            return -1  # An explicit visit or observation of an already-open tab.
        if meta['status'] == 'verification':
            due = 0  # After restart, opening a new tab must respect the window.
    return next_window(src, due, now=now)


class Dispatcher:
    """Read the live plan after every completion or edit. Never pre-enqueue the whole catalogue."""

    def __init__(self, workers=DEFAULT_WORKERS, *, gap=1):
        if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
            raise ValueError(f'并发数应为 1 至 {MAX_WORKERS} 的整数。')
        self.workers = workers
        self.gap = gap
        self.active = {}
        self.until = {}

    async def run(self, plan, execute, *, wake=None):
        # A finite cycle stops when no more jobs are eligible. The manager waits
        # for the earliest deadline or a new command, even when currently paused.
        persistent = wake is not None
        wake = wake or asyncio.Event()
        loop = asyncio.get_running_loop()
        tasks = {}

        async def visit(job, keys):
            try:
                await execute(job)
            finally:
                # Peers can publish their snapshots before the dispatcher wakes.
                self.active.pop(job[1]['name'], None)
                if job[0] != 'poll':
                    for key in keys:
                        self.until[key] = loop.time() + self.gap
                wake.set()

        try:
            while True:
                wake.clear()
                for name, task in list(tasks.items()):
                    if task.done():
                        tasks.pop(name).result()
                wait = None
                if len(tasks) < self.workers:
                    candidates, wait = plan()
                    busy = set().union(*(sites(src) for _, src in self.active.values()))
                    now = loop.time()
                    self.until = {k: v for k, v in self.until.items() if v > now}
                    for job in candidates:
                        action, src = job
                        name = src['name']
                        keys = sites(src)
                        if name in tasks or busy.intersection(keys):
                            continue
                        deadline = max((self.until.get(key, 0) for key in keys), default=0)
                        if action != 'poll' and deadline > now:
                            delay = deadline - now
                            wait = delay if wait is None else min(wait, delay)
                            continue
                        self.active[name] = job
                        busy.update(keys)
                        tasks[name] = asyncio.create_task(visit(job, keys))
                        if len(tasks) == self.workers:
                            wait = None
                            break
                if not tasks and wait is None and not persistent:
                    return
                try:
                    if wait is None:
                        await wake.wait()
                    else:
                        await asyncio.wait_for(wake.wait(), max(0.01, wait))
                except TimeoutError:
                    pass
        finally:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            self.active.clear()
