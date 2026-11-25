"""LT-4 tests: the resident worker's `serve` protocol additions (python -m unittest tools.editor.test_lt4; LT_live_terrain.md §7 LT-4).

Runs `lt_live.py serve` as a subprocess (the way the editor's LiveTerrainWorker does) on the frozen island build
(build/verify_lt0/out stands in for ..\dropzone, which these tests never touch): delta with base_b64 (the editor sends the sculpt now and
the sculpt at install; the worker subtracts), resend after `ack false`, reset with tiles, a delta without an out folder, a bad tile.
Skipped without the island build / vanilla archives."""
import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import lt_live  # noqa: E402

ISLAND = os.path.join(WS, "build", "verify_lt0", "out")
HAVE = os.path.exists(os.path.join(WS, "build", "assets.db")) and os.path.isdir(os.path.join(ISLAND, "terrain", "jc3", "patches"))
PX, PZ = 8, 40


def b64(a):
    return base64.b64encode(np.ascontiguousarray(a, "<f4").tobytes()).decode()


class Serve:
    def __init__(self, out):
        self.out = out
        self.p = subprocess.Popen([sys.executable, os.path.join(WS, "tools", "re", "lt_live.py"), "serve", "--root", ISLAND],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, cwd=WS)

    def ask(self, **req):
        self.p.stdin.write(json.dumps(req) + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def close(self):
        try:
            self.ask(op="quit")
        finally:
            self.p.wait(timeout=10)
            self.p.stdin.close()
            self.p.stdout.close()


def payload(path):
    with open(path, "rb") as fh:
        return lt_live.read_payload(fh.read())


def hill(height=6.0):
    """A bump in the middle of tile (PX, PZ): float32 (256, 256)."""
    t = lt_live.dab_tiles(-16384 + PX * 512 + 256.0, -16384 + PZ * 512 + 256.0, 20.0, height)
    return t[(PX, PZ)]


@unittest.skipUnless(HAVE, "needs build/assets.db and build/verify_lt0/out")
class ServeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = Serve(self.tmp.name)

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def test_base_b64_subtracts(self):
        """cur - base is the total delta: the payload equals the one made from the plain delta."""
        cur, base = hill(6.0), hill(2.0)
        r1 = self.s.ask(op="delta", stroke=1, out=self.tmp.name, tiles=[{"x": PX, "z": PZ, "b64": b64(cur), "base_b64": b64(base)}])
        self.assertTrue(r1["ok"], r1)
        self.assertTrue(any(p["x"] == PX and p["z"] == PZ for p in r1["patches"]), r1)
        meta, arrs = payload([p for p in r1["patches"] if p["x"] == PX and p["z"] == PZ][0]["path"])
        s2 = Serve(self.tmp.name)
        try:
            r2 = s2.ask(op="delta", stroke=1, out=self.tmp.name + "_b", tiles=[{"x": PX, "z": PZ, "b64": b64(cur - base)}])
        finally:
            s2.close()
        meta2, arrs2 = payload([p for p in r2["patches"] if p["x"] == PX and p["z"] == PZ][0]["path"])
        self.assertEqual(arrs["positions"], arrs2["positions"])
        self.assertEqual(arrs["displacement"], arrs2["displacement"])
        self.assertEqual(meta["base"], meta2["base"])

    def test_resend_after_ack_false(self):
        """`ack false` puts the file's arrays back as the installed state; `resend` then makes the payload again without tiles."""
        r1 = self.s.ask(op="delta", stroke=1, out=self.tmp.name, tiles=[{"x": PX, "z": PZ, "b64": b64(hill())}])
        first = [p for p in r1["patches"] if p["x"] == PX and p["z"] == PZ][0]
        m1, _ = payload(first["path"])
        again = self.s.ask(op="resend", stroke=2, out=self.tmp.name, patches=[{"x": PX, "z": PZ}])
        self.assertEqual(again["patches"], [], "an applied payload is not made twice")
        self.assertTrue(self.s.ask(op="ack", x=PX, z=PZ, ok=False)["ok"])
        r2 = self.s.ask(op="resend", stroke=2, out=self.tmp.name, patches=[{"x": PX, "z": PZ}])
        self.assertEqual(len(r2["patches"]), 1, r2)
        m2, _ = payload(r2["patches"][0]["path"])
        self.assertEqual({k: m2["base"][k] for k in m2["file_crc"]}, m2["file_crc"], "the resent payload is vs the file")
        self.assertEqual(m1["base"], m2["base"])
        self.assertEqual(m1["new"], m2["new"])

    def test_reset_tiles(self):
        """reset with tiles forgets the stored deltas and the installed state: the same tile again gives a payload vs the file."""
        self.s.ask(op="delta", stroke=1, out=self.tmp.name, tiles=[{"x": PX, "z": PZ, "b64": b64(hill())}])
        self.assertEqual(self.s.ask(op="info")["tiles"], 1)
        self.assertTrue(self.s.ask(op="reset", tiles=True)["ok"])
        self.assertEqual(self.s.ask(op="info")["tiles"], 0)
        r = self.s.ask(op="resend", stroke=3, out=self.tmp.name, patches=[{"x": PX, "z": PZ}])
        self.assertEqual(r["patches"], [], "no delta, nothing to send")

    def test_errors_keep_the_worker_alive(self):
        r = self.s.ask(op="delta", stroke=1, tiles=[{"x": PX, "z": PZ, "b64": b64(hill())}])
        self.assertFalse(r["ok"])
        self.assertIn("out", r["error"])
        r = self.s.ask(op="delta", stroke=1, out=self.tmp.name, tiles=[{"x": PX, "z": PZ, "b64": base64.b64encode(b"abcd").decode()}])
        self.assertFalse(r["ok"])
        self.assertTrue(self.s.ask(op="info")["ok"])
        self.assertFalse(self.s.ask(op="nope")["ok"])


if __name__ == "__main__":
    unittest.main()
