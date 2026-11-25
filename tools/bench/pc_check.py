"""What this PC can give a build, and what a build asks of it (build/reports/friend-oom.md). Reads only, changes nothing. Paste what it prints back.
Run it from the workspace folder:  python tools\\bench\\pc_check.py     (or anywhere: it then only misses the workspace lines)
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import subprocess
import sys
import winreg

GB = float(1 << 30)
CHILD = r"""
import ctypes, ctypes.wintypes as wt, json
class PMC(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("f", wt.DWORD), ("s", ctypes.c_size_t * 8), ("private", ctypes.c_size_t)]
k = ctypes.WinDLL("kernel32"); k.GetCurrentProcess.restype = wt.HANDLE; k.K32GetProcessMemoryInfo.argtypes = (wt.HANDLE, ctypes.c_void_p, wt.DWORD)
def commit():
    p = PMC(); p.cb = ctypes.sizeof(p); k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(p), p.cb); return p.private / 2**20
a = commit()
import numpy as np
b = commit()
blas = np.show_config(mode="dicts")["Build Dependencies"]["blas"]
print(json.dumps({"numpy": np.__version__, "blas": blas.get("name"), "blas_version": blas.get("version"), "commit_mb": round(b - a)}))
"""


class MEM(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("load", wt.DWORD), ("total_phys", ctypes.c_uint64), ("avail_phys", ctypes.c_uint64), ("commit_limit", ctypes.c_uint64),
                ("commit_avail", ctypes.c_uint64), ("total_virtual", ctypes.c_uint64), ("avail_virtual", ctypes.c_uint64), ("ext", ctypes.c_uint64)]


class LIMIT(ctypes.Structure):
    _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("flags", wt.DWORD), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wt.DWORD), ("f", ctypes.c_size_t), ("g", wt.DWORD),
                ("h", wt.DWORD), ("io", ctypes.c_uint64 * 6), ("process_limit", ctypes.c_size_t), ("job_limit", ctypes.c_size_t), ("i", ctypes.c_size_t), ("j", ctypes.c_size_t)]


def job_limit():
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = wt.HANDLE
    k.IsProcessInJob.argtypes = (wt.HANDLE, wt.HANDLE, ctypes.POINTER(wt.BOOL))
    k.QueryInformationJobObject.argtypes = (wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p)
    inside = wt.BOOL()
    k.IsProcessInJob(k.GetCurrentProcess(), None, ctypes.byref(inside))
    if not inside.value:
        return "none"
    x = LIMIT()
    if not k.QueryInformationJobObject(None, 9, ctypes.byref(x), ctypes.sizeof(x), None):
        return "in a job, its limits cannot be read"
    return "in a job, flags 0x%x, per-job limit %.1f GB, per-process limit %.1f GB" % (x.flags, x.job_limit / GB, x.process_limit / GB)


def page_files():
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management") as key:
        val = winreg.QueryValueEx(key, "PagingFiles")[0]
    rows = [r for r in (val if isinstance(val, list) else [val]) if r.strip()]
    if not rows:
        return "NONE (turned off)", []
    if any(r.startswith("?:") for r in rows):
        return "managed by Windows on all drives", []
    return "; ".join(rows) + "  (path, min MB, max MB; 0 0 = managed by Windows)", [r[:2] for r in rows]


def powershell(cmd):
    r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, errors="replace")
    return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]


def top_commit():
    return ", ".join(s + " GB" for s in powershell("Get-Process | Sort-Object PagedMemorySize64 -Descending | Select-Object -First 6 | ForEach-Object { '{0} {1:N1}' -f $_.ProcessName, ($_.PagedMemorySize64 / 1GB) }")) or "?"


def pythons():
    """Other Python processes: a build that ran out of memory can leave some behind, and each keeps its commit."""
    rows = powershell("$p = Get-Process python* -ErrorAction SilentlyContinue | Where-Object { $_.Id -ne %d }; '{0} processes, {1:N1} GB' -f @($p).Count, (($p | Measure-Object PagedMemorySize64 -Sum).Sum / 1GB)" % os.getpid())
    return rows[0] if rows else "?"


def main():
    m = MEM()
    m.dwLength = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    n = os.cpu_count() or 1
    print("threads          %d" % n)
    print("RAM              %.1f GB" % (m.total_phys / GB))
    print("commit limit     %.1f GB (RAM + the page file as it is now: %.1f GB)" % (m.commit_limit / GB, (m.commit_limit - m.total_phys) / GB))
    print("commit in use    %.1f GB, free %.1f GB" % ((m.commit_limit - m.commit_avail) / GB, m.commit_avail / GB))
    setting, drives = page_files()
    print("page file        %s" % setting)
    for d in sorted(set(drives) | {os.environ.get("SystemDrive", "C:")}):
        try:
            print("free disk        %s %.0f GB of %.0f GB" % (d, shutil.disk_usage(d + "\\").free / GB, shutil.disk_usage(d + "\\").total / GB))
        except OSError:
            pass
    print("top commit       %s" % top_commit())
    print("other pythons    %s" % pythons())
    print("job limit        %s" % job_limit())
    print("thread settings  %s" % ({k: os.environ[k] for k in ("OPENBLAS_NUM_THREADS", "GOTO_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS") if k in os.environ} or "none"))
    print("python           %s (%d-bit) %s" % (sys.version.split()[0], ctypes.sizeof(ctypes.c_void_p) * 8, sys.executable))
    r = subprocess.run([sys.executable, "-c", CHILD], capture_output=True, text=True, errors="replace")
    if r.returncode or not r.stdout.strip():
        print("numpy            import failed: %s" % r.stderr.strip()[-200:])
        return
    d = json.loads(r.stdout.strip().splitlines()[-1])
    print("numpy            %s, %s %s" % (d["numpy"], d["blas"], d["blas_version"]))
    procs = 3 * n + 5       # measured: a new island's first build, terrain, navmesh and maps each with one worker per thread, in its first seconds
    print("demand           one tool's numpy commits %d MB at import; a new island's build starts about %d tools at once: about %.0f GB without its BLAS limit (limit here %.0f GB)"
          % (d["commit_mb"], procs, (procs * d["commit_mb"] + 4600) / 1024.0, m.commit_limit / GB))
    ws = next((p for p in (os.getcwd(), os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))) if os.path.exists(os.path.join(p, "tools", "re", "terrain_gen.py"))), None)
    if ws is None:
        print("workspace        not found: run this from the workspace folder")
        return
    with open(os.path.join(ws, "tools", "re", "terrain_gen.py"), encoding="utf-8", errors="replace") as f:
        print("workspace        %s, terrain_gen.py has %d lines" % (ws, sum(1 for _ in f)))
    print("kernel DLL       %s" % ("yes" if os.path.exists(os.path.join(ws, "build", "native", "current.json")) else "NO: nothing can be built without it (python tools/native/build.py, or build/native from another PC)"))


if __name__ == "__main__":
    main()
