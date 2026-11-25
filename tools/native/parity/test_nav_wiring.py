"""The navmesh wiring (tools/re/native_nav.py, navmesh_gen.build): who builds the step, and what a failure looks like.

    python -E -P tools/native/parity/test_nav_wiring.py

Cases on the island's cell (the frozen inputs of build/opt/oracle/nav-hm_island: 64 tiles of which 38 have terrain; the recorded tiles are the seam cases
build/opt/oracle/seams/nav/hm_island_*.seam, the files of the reference build): the kernel builds the step and the tiles are the recorded ones; merged footprint outlines and cliff
folds are the kernel's too; a panic and a tile the kernel refuses fail the step with the kernel's text. Needs the frozen inputs and the recorded cases; without them it says so and passes."""
import glob
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
sys.dont_write_bytecode = True
IN = os.path.join(WS, "build", "opt", "oracle", "nav-hm_island", "in")
SEAMS = os.path.join(WS, "build", "opt", "oracle", "seams", "nav")
GEN = os.path.join(WS, "tools", "re", "navmesh_gen.py")
ARGS = ["build", None, "1", "5", "--heightmap", os.path.join(IN, "heightmap.npy"), "--sites", os.path.join(IN, "sites.json"), "--cutouts", os.path.join(IN, "cutouts.json"), "--jobs", "2"]

# runs navmesh_gen as __main__ after changing native_nav (the statement in %s)
PATCHED = """
import runpy, sys
sys.path.insert(0, %r)
import native_nav
%s
sys.argv = [%r] + %r
runpy.run_path(%r, run_name="__main__")
"""
REFUSING = """
_checked = native_nav.Session._checked
native_nav.Session._checked = lambda self, tiles, st: _checked(self, tiles, [2 if i % 3 == 0 else s for i, s in enumerate(st)])
"""


def read_case(path):
    """(meta, {name: array}) of a recorded case: magic, the entry count, then per entry its name and its bytes (an .npy image per array; `__meta__` is JSON)."""
    with open(path, "rb") as f:
        b = f.read()
    assert b[:8] == b"JC3SEAM1", path
    at, meta, arrays = 12, {}, {}
    for _ in range(struct.unpack_from("<I", b, 8)[0]):
        n = struct.unpack_from("<I", b, at)[0]
        name = b[at + 4:at + 4 + n].decode()
        size = struct.unpack_from("<Q", b, at + 4 + n)[0]
        body = b[at + 12 + n:at + 12 + n + size]
        at += 12 + n + size
        if name == "__meta__":
            meta = json.loads(body)
        else:
            arrays[name] = np.load(io.BytesIO(body), allow_pickle=False)
    return meta, arrays


def run(out, patch="", fault=None):
    args = list(ARGS)
    args[1] = out
    env = dict(os.environ)
    for k in ("PYTHONPATH", "JC3_NATIVE_FAULT", "JC3_NATIVE_ANNOUNCED"):
        env.pop(k, None)
    if fault:
        env["JC3_NATIVE_FAULT"] = fault
    cmd = [sys.executable, "-E", "-P", "-c", PATCHED % (os.path.dirname(GEN), patch, GEN, args, GEN)] if patch else [sys.executable, "-E", "-P", GEN] + args
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=WS)
    return r.returncode, r.stdout + r.stderr


def tile_lines(text):
    return [ln for ln in text.splitlines() if re.match(r"\d+_\d+: ", ln)]


def files(out):
    d = os.path.join(out, "ai", "tiles")
    got = {}
    for n in sorted(os.listdir(d)):
        with open(os.path.join(d, n), "rb") as f:
            got[n] = f.read()
    return got


class NavWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases = glob.glob(os.path.join(SEAMS, "hm_island_*.seam"))
        if not os.path.exists(os.path.join(IN, "cutouts.json")) or not cases:
            raise unittest.SkipTest("no frozen inputs or recorded tiles (build/opt/oracle: the corpus of the PC the kernels were made on)")
        cls.ref = {}
        for p in cases:
            m, a = read_case(p)
            if "tile" in a:
                cls.ref[f"{m['x']}_{m['z']}.navmeshc"] = a["tile"].tobytes()
        cls.tmp = tempfile.mkdtemp(prefix="nav_wiring_")
        cls.lines = None

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def built(self, name, patch=""):
        out = os.path.join(self.tmp, name)
        code, text = run(out, patch)
        self.assertEqual(code, 0, text[-800:])
        got = files(out)
        self.assertEqual(sorted(got), sorted(self.ref), name)
        self.assertEqual([n for n in got if got[n] != self.ref[n]], [], f"{name}: tiles differ from the recorded ones")
        lines = tile_lines(text)
        if NavWiring.lines is None:
            NavWiring.lines = lines
        self.assertEqual(lines, NavWiring.lines, f"{name}: log lines")
        return text

    def test_1_the_kernel_builds_the_step(self):
        self.assertIn("navmesh: Rust kernel", self.built("kernel"))

    def test_2b_the_kernel_takes_merged_outlines_and_folds(self):
        cliff = os.path.join(os.path.dirname(IN), "..", "zoo-cliff", "in", "cliffs.json")
        cut = os.path.join(self.tmp, "merged.json")
        with open(os.path.join(IN, "cutouts.json"), encoding="utf-8") as f:
            cuts = json.load(f)["cutouts"]
        x, z = cuts[0]["x"] + 30.0, cuts[0]["z"] + 30.0
        with open(cut, "w", encoding="utf-8") as f:
            json.dump({"cutouts": cuts + [{"x": x + 2.5 * k, "z": z, "yaw": 0.0, "length": 2.0, "width": 2.0} for k in range(4)]}, f)
        args = list(ARGS)
        args[1] = os.path.join(self.tmp, "merged")
        args[args.index("--cutouts") + 1] = cut
        args += ["--cliffs", cliff]
        r = subprocess.run([sys.executable, "-E", "-P", GEN] + args, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=WS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("navmesh: Rust kernel", r.stdout)
        self.assertNotIn("built by Python", r.stdout)
        self.assertIn("merged outlines", r.stdout)

    def test_3_a_panic_fails_the_step(self):
        code, text = run(os.path.join(self.tmp, "panic"), fault="panic")
        self.assertNotEqual(code, 0)
        self.assertIn("injected panic", text)

    def test_4_a_tile_the_kernel_refuses_fails_the_step(self):
        code, text = run(os.path.join(self.tmp, "refused"), REFUSING)
        self.assertNotEqual(code, 0)
        self.assertRegex(text, r"navmesh: \d+ of \d+ tiles cannot be built")


if __name__ == "__main__":
    unittest.main(verbosity=2)
