"""OP-5: process pools that fail instead of hanging, and a memory guard that counts commit (docs/sync-speed.md "Memory and pools").

**Fail, not hang.** multiprocessing.Pool waits forever when a worker dies (a hard crash, or Windows refusing it memory), and starts a new worker
without end when its initializer raises. Both happened: navmesh_gen and landmark.py under a commit limit (build/reports/friend-oom.md), and
terrain_gen_check without JC3_WORLD (opt-RS-11.md §4). Pool here is a drop-in for the tools' `with get_context("spawn").Pool(n, init, args) as p:`
blocks: the same map / imap / imap_unordered, on concurrent.futures, whose pool breaks in both cases. The error says how much memory was free.

**Commit, not only RAM.** Windows refuses an allocation when commit (RAM + page file) runs out, however much RAM is free. memory() reads both.
jobs() lets a pool start no more workers than what is free of the smaller holds, at `worker_gb` each (the peaks the bench measured, `--jobs 0`
only; an explicit --jobs N is kept). Tools of one build that start at the same time each see all of it; the governor is what keeps them apart: it
waits before each new piece of work while less than JC3_MIN_FREE_GB (default 1) of either is free, and stops the tool with a clear error when
it stays that low for a minute. Nothing here changes what a tool writes."""
import concurrent.futures
import multiprocessing
import os
import time

GB = float(1 << 30)
MAX_WORKERS = 61                # Windows: concurrent.futures takes at most 61 worker processes
PATIENCE_S = 60                 # the governor waits this long for memory to come back before it stops the tool


def memory():
    """{"ram_free", "ram_total", "commit_free", "commit_limit"} in bytes (GlobalMemoryStatusEx: the page-file fields are commit), or None."""
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32), ("ullTotalPhys", ctypes.c_uint64),
                        ("ullAvailPhys", ctypes.c_uint64), ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                        ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64), ("ullAvailExtendedVirtual", ctypes.c_uint64)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return None
        return {"ram_free": m.ullAvailPhys, "ram_total": m.ullTotalPhys, "commit_free": m.ullAvailPageFile, "commit_limit": m.ullTotalPageFile}
    except (AttributeError, OSError, ImportError):
        return None


def describe(m=None):
    m = m or memory()
    if not m:
        return "free memory unknown"
    return "%.1f GB of commit free of %.1f, %.1f GB of RAM free of %.1f" % (m["commit_free"] / GB, m["commit_limit"] / GB, m["ram_free"] / GB,
                                                                         m["ram_total"] / GB)


def min_free_gb():
    try:
        return float(os.environ.get("JC3_MIN_FREE_GB", "1"))
    except ValueError:
        return 1.0


def jobs(requested, worker_gb, what="pool", n_items=None):
    """Workers for a pool: `requested` (0 or None = every core), at most n_items, and with --jobs 0 no more than the free commit and RAM hold at
    worker_gb each, JC3_MIN_FREE_GB left over. Says so when memory limited it."""
    explicit = bool(requested)
    n = int(requested) if explicit else (os.cpu_count() or 1)
    if n_items is not None:
        n = min(n, max(1, int(n_items)))
    m = memory()
    if explicit or m is None or n <= 1:
        return max(1, n)
    room = min(m["commit_free"], m["ram_free"]) / GB - min_free_gb()
    fit = max(1, int(room / max(worker_gb, 0.01)))
    if fit < n:
        print("%s: %d workers, not %d: %s, %.2f GB a worker" % (what, fit, n, describe(m), worker_gb), flush=True)
        return fit
    return n


class Governor:
    """wait(): before a new piece of work, while less than `min_gb` of commit or RAM is free, wait for it to come back (other tools finish);
    a MemoryError when it does not within PATIENCE_S. min_gb 0 = off."""

    def __init__(self, what, min_gb=None):
        self.what, self.min_gb = what, min_free_gb() if min_gb is None else float(min_gb)
        self.next = 0.0

    def low(self):
        m = memory()
        return m if m and min(m["commit_free"], m["ram_free"]) / GB < self.min_gb else None

    def wait(self):
        if self.min_gb <= 0 or time.time() < self.next:
            return
        m = self.low()
        if m is None:
            self.next = time.time() + 0.5            # GlobalMemoryStatusEx is cheap, but not for every patch of 21,760
            return
        print("%s: waiting for memory (%s, < %g GB)" % (self.what, describe(m), self.min_gb), flush=True)
        t0 = time.time()
        while m is not None:
            if time.time() - t0 > PATIENCE_S:
                raise MemoryError("%s: stopped: %s for %d s (< JC3_MIN_FREE_GB %g); close other programs or give Windows a bigger page file"
                                  % (self.what, describe(m), PATIENCE_S, self.min_gb))
            time.sleep(1.0)
            m = self.low()


class PoolBroken(RuntimeError):
    pass


def _chunk(fn, items):
    return [fn(x) for x in items]


class Pool:
    """with Pool(n, initializer, initargs, what=...) as p: p.map(fn, items) / p.imap(fn, items, chunksize) / p.imap_unordered(...), as
    multiprocessing.Pool's on spawned workers, with at most 2 x n chunks in flight. A worker that dies or cannot start raises PoolBroken."""

    def __init__(self, processes, initializer=None, initargs=(), what="pool", min_free_gb=None):
        self.n = max(1, min(int(processes or 1), MAX_WORKERS))
        self.what = what
        self.gov = Governor(what, min_free_gb)
        self.ex = concurrent.futures.ProcessPoolExecutor(self.n, mp_context=multiprocessing.get_context("spawn"), initializer=initializer,
                                                         initargs=initargs)

    def __enter__(self):
        return self

    def __exit__(self, et, ev, tb):
        self.ex.shutdown(wait=et is None, cancel_futures=et is not None)
        return False

    def _result(self, f):
        try:
            return f.result()
        except concurrent.futures.process.BrokenProcessPool as e:
            raise PoolBroken("%s: a worker process died or could not start (%s; its log lines above say more); the run stops instead of "
                             "waiting for it" % (self.what, describe())) from e

    def _submit(self, fn, chunk):
        self.gov.wait()
        try:
            return self.ex.submit(_chunk, fn, chunk)
        except concurrent.futures.process.BrokenProcessPool as e:
            raise PoolBroken("%s: a worker process died or could not start (%s); the run stops" % (self.what, describe())) from e

    @staticmethod
    def _chunks(items, size):
        it, size = iter(items), max(1, int(size))
        while True:
            c = []
            for x in it:
                c.append(x)
                if len(c) == size:
                    break
            if not c:
                return
            yield c

    def imap(self, fn, items, chunksize=1):
        """Results in item order."""
        window, chunks = [], self._chunks(items, chunksize)
        for c in chunks:
            window.append(self._submit(fn, c))
            if len(window) >= 2 * self.n:
                yield from self._result(window.pop(0))
        for f in window:
            yield from self._result(f)

    def imap_unordered(self, fn, items, chunksize=1):
        """Results as they finish."""
        live, chunks = set(), self._chunks(items, chunksize)
        for c in chunks:
            live.add(self._submit(fn, c))
            if len(live) >= 2 * self.n:
                done, live = concurrent.futures.wait(live, return_when=concurrent.futures.FIRST_COMPLETED)
                for f in done:
                    yield from self._result(f)
        while live:
            done, live = concurrent.futures.wait(live, return_when=concurrent.futures.FIRST_COMPLETED)
            for f in done:
                yield from self._result(f)

    def map(self, fn, items, chunksize=None):
        """A list in item order; chunksize None = multiprocessing.Pool's default (len / (4 x workers), rounded up)."""
        items = list(items)
        if chunksize is None:
            chunksize, extra = divmod(len(items), self.n * 4)
            chunksize += bool(extra)
        return list(self.imap(fn, items, chunksize))
