"""Heavy-job lease (OP-5): one heavy job at a time on this machine (docs/sync-speed.md "Heavy-job lease").

A full-world build and a bench run each use every core and much of the memory. Two at once make both slow and can run Windows out of commit
(optimization-plan.md §1.7: RAM pressure cost 12x). This is one lease on build/heavy_slot.json, on the pattern of `tools/game.py slot`, but
held by a *process*: it lapses by itself when that process ends or crashes. `build.py build` takes it for a layer of HEAVY_CELLS cells or
more, `tools/bench/bench.py` for a run. A process the holder starts (bench running a build) shares the holder's lease (JC3_HEAVY_HELD).

  python tools/heavy.py status
  python tools/heavy.py run WHAT -- command ...    hold the lease while the command runs (a hand-run job; waits for the lease first)
  python tools/heavy.py release --force            clear the lease (status says when its holder is gone; it lapses by itself too)

JC3_HEAVY=off: no lease (waits for nothing, takes nothing). JC3_HEAVY_FILE: another lease file (tests). The lease file lives in the workspace,
not in AppData: the desktop app redirects AppData writes of the processes it starts, so the editor and a session would see different files."""
import contextlib
import json
import os
import subprocess
import sys
import time
import uuid

WS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
HEAVY_CELLS = 16                # build.py: a layer of this many LOD 12 cells (16 km x 16 km) or more is a heavy build
POLL_S = 5.0


def lease_file():
    return os.environ.get("JC3_HEAVY_FILE") or os.path.join(WS, "build", "heavy_slot.json")


def enabled():
    return os.environ.get("JC3_HEAVY", "").strip().lower() not in ("off", "0", "no", "false")


# ---------------------------------------------------------------- processes (as tools/game.py's)
def _open(pid):
    import ctypes
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    return k, k.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION


def pid_alive(pid):
    if not pid:
        return False
    if os.name != "nt":
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False
    import ctypes
    k, h = _open(pid)
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k.CloseHandle(ctypes.c_void_p(h))
    return bool(ok) and code.value == 259                     # STILL_ACTIVE


def proc_started(pid):
    """The creation time of a process (FILETIME as int), 0 when unknown: tells a reused pid from the holder."""
    if os.name != "nt" or not pid:
        return 0
    import ctypes
    k, h = _open(pid)
    if not h:
        return 0
    c, e, kt, ut = (ctypes.c_ulonglong() for _ in range(4))
    ok = k.GetProcessTimes(ctypes.c_void_p(h), ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut))
    k.CloseHandle(ctypes.c_void_p(h))
    return int(c.value) if ok else 0


def alive(holder):
    return bool(holder) and pid_alive(holder["pid"]) and proc_started(holder["pid"]) == holder.get("started", 0)


# ---------------------------------------------------------------- the lease file
@contextlib.contextmanager
def _mutex():
    d = lease_file() + ".lock"
    os.makedirs(os.path.dirname(d), exist_ok=True)
    t0 = time.time()
    while True:
        try:
            os.mkdir(d)
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(d) > 10:    # a holder died inside the critical section
                    os.rmdir(d)
            except OSError:
                pass
            if time.time() - t0 > 20:
                raise TimeoutError("heavy-job lease mutex busy (" + d + ")")
            time.sleep(0.02)
    try:
        yield
    finally:
        try:
            os.rmdir(d)
        except OSError:
            pass


def load():
    try:
        with open(lease_file(), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    st.setdefault("holder", None)
    st.setdefault("last", None)
    return st


def save(st):
    p = lease_file()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, p)


def _since(h):
    return time.strftime("%H:%M", time.localtime(h["t"]))


def acquire(what, wait_s=None, log=print):
    """Take the lease for this process; waits while another live process holds it (wait_s None = as long as it takes). Returns a token for
    release(), "shared" inside the holder's own child processes, None when the lease is off. TimeoutError when wait_s ran out."""
    if not enabled():
        return None
    mine = os.environ.get("JC3_HEAVY_HELD")
    t0, said = time.time(), False
    while True:
        with _mutex():
            st = load()
            h = st["holder"]
            if h and mine and h.get("token") == mine and alive(h):
                return "shared"
            if not (h and alive(h)):
                if h:
                    st["last"] = dict(h, ended="lapsed: its process is gone", t_end=round(time.time(), 1))
                tok = uuid.uuid4().hex
                st["holder"] = {"what": what, "pid": os.getpid(), "started": proc_started(os.getpid()), "t": round(time.time(), 1), "token": tok}
                save(st)
                os.environ["JC3_HEAVY_HELD"] = tok
                if said:
                    log("heavy-job lease: taken after %.0f s" % (time.time() - t0))
                return tok
        if not said:
            log("heavy-job lease: held by %s (pid %d, since %s); waiting (python tools/heavy.py status)" % (h["what"], h["pid"], _since(h)))
            said = True
        if wait_s is not None and time.time() - t0 > wait_s:
            raise TimeoutError("heavy-job lease: still held by %s (pid %d) after %.0f s" % (h["what"], h["pid"], wait_s))
        time.sleep(POLL_S)


def release(token):
    if token in (None, "shared"):
        return
    with _mutex():
        st = load()
        h = st["holder"]
        if h and h.get("token") == token:
            st["last"] = dict(h, ended="released", t_end=round(time.time(), 1))
            st["holder"] = None
            save(st)
    if os.environ.get("JC3_HEAVY_HELD") == token:
        del os.environ["JC3_HEAVY_HELD"]


@contextlib.contextmanager
def lease(what, wait_s=None, log=print, when=True):
    """with heavy.lease("build europe65"): ...  (when=False: no lease, for callers that decide per run)."""
    tok = acquire(what, wait_s, log) if when else None
    try:
        yield tok
    finally:
        release(tok)


def status():
    with _mutex():
        st = load()
    h = st["holder"]
    out = {"file": lease_file(), "enabled": enabled(), "holder": h, "holder_alive": alive(h) if h else None, "last": st["last"]}
    if h:
        out["holder"] = {k: v for k, v in h.items() if k != "token"}
    return out


def main(argv):
    if not argv or argv[0] not in ("status", "run", "release"):
        sys.exit(__doc__)
    if argv[0] == "status":
        print(json.dumps(status(), indent=1))
        return 0
    if argv[0] == "release":
        if "--force" not in argv:
            sys.exit("release --force: clears the lease whoever holds it (it lapses by itself when its process ends)")
        with _mutex():
            st = load()
            if st["holder"]:
                st["last"] = dict(st["holder"], ended="released by hand", t_end=round(time.time(), 1))
            st["holder"] = None
            save(st)
        print("heavy-job lease cleared")
        return 0
    if "--" not in argv or argv.index("--") < 2:
        sys.exit("usage: python tools/heavy.py run WHAT -- command ...")
    what, cmd = " ".join(argv[1:argv.index("--")]), argv[argv.index("--") + 1:]
    with lease(what):
        return subprocess.call(cmd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
