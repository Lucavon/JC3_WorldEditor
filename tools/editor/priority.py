"""Process priority of an editor tool (Windows): lowers the current process to `below` or `idle`, never raises it (a job started from an
idle-priority editor stays idle). The processes the tool starts afterwards inherit the class (CreateProcess: a BELOW_NORMAL or IDLE parent
passes its class on), so a whole step tree follows.

Used by new_earth.py (`--priority`, default below) and build.py (`build --priority`; the editor's auto-settle passes `below`:
build/reports/rl-r2a-dll.md §8, a settle build at normal priority held all 16 logical CPUs and stretched the running game's frames to
100-414 ms; at below normal the game keeps its frames and the build takes what is left, as fast).
"""
import os

IDLE, BELOW = 0x40, 0x4000  # Windows priority classes
CHOICES = ("normal", "below", "idle")


def lower(name):
    """Lowers the process priority to `name` (idle | below); never raises it. `normal` (or any other platform) changes nothing."""
    if name in ("idle", "below") and os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.GetPriorityClass.argtypes = [ctypes.c_void_p]
        k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        me = k.GetCurrentProcess()
        rank = {IDLE: 0, BELOW: 1}
        want = IDLE if name == "idle" else BELOW
        if rank.get(k.GetPriorityClass(me), 2) > rank[want]:
            k.SetPriorityClass(me, want)
