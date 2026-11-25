"""tools/editor/priority.py (R2a §8): lowering only, and the class reaches the tools a lowered build starts.

    python -E tools/editor/test_priority.py
Each check runs in a fresh child Python (this process keeps its own class).
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROBE = ("import ctypes, subprocess, sys; sys.path.insert(0, %r); import priority; k = ctypes.windll.kernel32; "
         "k.GetCurrentProcess.restype = ctypes.c_void_p; k.GetPriorityClass.argtypes = [ctypes.c_void_p]; "
         "cls = lambda: k.GetPriorityClass(k.GetCurrentProcess()); %s") % (HERE, "%s")
failed = 0


def check(ok, what):
    global failed
    print(("pass  " if ok else "FAIL  ") + what)
    failed += 0 if ok else 1


def run(body):
    return subprocess.run([sys.executable, "-E", "-c", PROBE % body], capture_output=True, text=True).stdout.split()


def main():
    if os.name != "nt":
        print("skipped: Windows only")
        return 0
    check(run("priority.lower('normal'); print(cls())") == [str(0x20)], "normal changes nothing (NORMAL_PRIORITY_CLASS 0x20)")
    check(run("priority.lower('below'); print(cls())") == [str(priority_below())], "below lowers to BELOW_NORMAL (0x4000)")
    check(run("priority.lower('idle'); priority.lower('below'); print(cls())") == [str(0x40)], "never raises: idle stays idle after below")
    child = "priority.lower('below'); print(subprocess.run([sys.executable, '-E', '-c', %r], capture_output=True, text=True).stdout.strip())" % (
        "import ctypes; k = ctypes.windll.kernel32; k.GetCurrentProcess.restype = ctypes.c_void_p; "
        "k.GetPriorityClass.argtypes = [ctypes.c_void_p]; print(k.GetPriorityClass(k.GetCurrentProcess()))")
    check(run(child) == [str(0x4000)], "a process a lowered tool starts inherits BELOW_NORMAL (the build's step tools)")
    sys.path.insert(0, HERE)
    import priority
    check(priority.CHOICES == ("normal", "below", "idle"), "the choices build.py and new_earth.py accept")
    print("%s (%d failed)" % ("all passed" if not failed else "FAILED", failed))
    return 1 if failed else 0


def priority_below():
    return 0x4000


if __name__ == "__main__":
    sys.exit(main())
