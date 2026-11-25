"""The environment of a build's tools (steps/context.py Build.run): one BLAS thread per process. numpy's OpenBLAS commits 32 MB per CPU thread in every process at
import, so a pool of one worker per CPU thread ran a PC with many threads out of commit (build/reports/friend-oom.md).
From workspace/:  python -m unittest tools.editor.test_build_env -v
"""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from steps.context import Build  # noqa: E402

COMMIT = """
import ctypes, ctypes.wintypes as wt, json, os
class PMC(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("faults", wt.DWORD), ("sizes", ctypes.c_size_t * 8), ("private", ctypes.c_size_t)]
k = ctypes.WinDLL("kernel32")
k.GetCurrentProcess.restype = wt.HANDLE
k.K32GetProcessMemoryInfo.argtypes = (wt.HANDLE, ctypes.c_void_p, wt.DWORD)
import numpy
p = PMC(); p.cb = ctypes.sizeof(p)
k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(p), p.cb)
print(json.dumps({"blas": os.environ.get("OPENBLAS_NUM_THREADS"), "commit_mb": p.private / 2**20}))
"""


class ToolEnvironment(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jc3_build_env_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.script = os.path.join(self.tmp, "tool.py")
        with open(self.script, "w", encoding="utf-8") as f:
            f.write(COMMIT)
        self.b = types.SimpleNamespace(d=lambda step, name: os.path.join(self.tmp, name))

    def tool(self):
        return json.loads(Build.run(self.b, "test", [self.script]).strip().splitlines()[-1])

    def test_one_thread_and_a_small_commit(self):
        env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
        with mock.patch.dict(os.environ, env, clear=True):
            r = self.tool()
        self.assertEqual(r["blas"], "1")
        self.assertLess(r["commit_mb"], 100)        # 17 MB measured; without the limit 32 MB per CPU thread on top (499 MB at 16 threads)

    def test_a_setting_of_the_users_stays(self):
        with mock.patch.dict(os.environ, {"OPENBLAS_NUM_THREADS": "2"}):
            self.assertEqual(self.tool()["blas"], "2")


if __name__ == "__main__":
    unittest.main()
