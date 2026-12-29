"""s3d-live-terrain: live height edits on patches the game's 3D sculpt shows (python -m unittest tools.editor.test_s3d_live_terrain).

The worker (tools/re/lt_live.py) writes the kernel's base ground + the TOTAL tiles as a ground region for `s3d ground_region` and makes no
array payload for a patch the sculpt holds (docs/sculpt3d.md "Live terrain on sculpted patches"). Unit part: a synthetic base ground (no
build needed). Serve part: the `s3d_ground` op and the `s3d_regions` reply key on the frozen island build (skipped without it)."""
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import lt_live  # noqa: E402
import terrain_gen_vanilla as tgv  # noqa: E402

TILE, STEP = lt_live.TILE, lt_live.STEP
ISLAND = os.path.join(WS, "build", "verify_lt0", "out")
HAVE = os.path.exists(os.path.join(WS, "build", "assets.db")) and os.path.isdir(os.path.join(ISLAND, "terrain", "jc3", "patches"))
PX, PZ = 8, 40


def base_ground(d, px0, pz0, n_patches, north_up=False):
    """A 2 m base ground over n x n patches from patch (px0, pz0) (+ the far edge), h = x / 100 + z / 1000, written like terrain_sculpt3d.ground()."""
    ox, oz, _ = tgv.patch_box(9, px0, pz0)
    n = n_patches * TILE + 1
    xs, zs = ox + STEP * np.arange(n), oz + STEP * np.arange(n)
    h = (xs[None, :] / 100.0 + zs[:, None] / 1000.0).astype("<f4")
    path = os.path.join(d, "ground.raw")
    (h[::-1] if north_up else h).tofile(path)
    return {"path": path, "cols": n, "rows": n, "x0": float(ox), "z0": float(oz), "step": STEP, "north_up": 1 if north_up else 0}, h


class RegionTest(unittest.TestCase):
    def test_region_is_base_plus_total_tiles(self):
        with tempfile.TemporaryDirectory() as d:
            for north_up in (False, True):
                g, h = base_ground(d, PX - 1, PZ - 1, 3, north_up)
                w = lt_live.Worker(roots=[d])
                self.assertEqual(w.set_s3d(g)["ground"], True)
                t = np.zeros((TILE, TILE), np.float32)
                t[100:120, 30:50] = 3.5                          # rows = z, columns = x
                w.tiles[(PX, PZ)] = t
                r = w.s3d_region([(PX, PZ)], 7, d)
                self.assertEqual((r["cols"], r["rows"], r["step"]), (TILE, TILE, STEP))
                ox, oz, _ = tgv.patch_box(9, PX, PZ)
                self.assertEqual((r["x0"], r["z0"]), (ox, oz))
                a = np.fromfile(r["path"], "<f4").reshape(r["rows"], r["cols"])
                np.testing.assert_array_equal(a, (h[TILE:2 * TILE, TILE:2 * TILE].astype(np.float64) + t).astype("<f4"))
                self.assertTrue(r["key"].isdigit() and int(r["key"]) > 0)

    def test_region_spans_the_candidates_and_clips_to_the_ground(self):
        with tempfile.TemporaryDirectory() as d:
            g, h = base_ground(d, PX, PZ, 2)                   # patches PX..PX+1, PZ..PZ+1 only
            w = lt_live.Worker(roots=[d])
            w.set_s3d(g)
            w.tiles[(PX + 1, PZ)] = np.full((TILE, TILE), 1.0, np.float32)
            cand = [(PX + dx, PZ + dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1)]   # a 3 x 3 block, one row / column outside the ground
            r = w.s3d_region(cand, 1, d)
            ox, oz, _ = tgv.patch_box(9, PX, PZ)
            self.assertEqual((r["x0"], r["z0"], r["cols"], r["rows"]), (ox, oz, 2 * TILE, 2 * TILE))
            a = np.fromfile(r["path"], "<f4").reshape(r["rows"], r["cols"])
            self.assertEqual(float(a[5, TILE + 5]), float(np.float32(h[5, TILE + 5] + 1.0)))   # (PX + 1, PZ): + 1 m
            self.assertEqual(float(a[5, 5]), float(h[5, 5]))                                   # (PX, PZ): the base
            self.assertIsNone(w.s3d_region([(PX + 5, PZ + 5)], 2, d))                         # wholly outside
            w.set_s3d(None)
            self.assertIsNone(w.s3d_region([(PX, PZ)], 3, d))                                  # no base ground: no region

    def test_a_new_ground_gets_the_stored_tiles_and_far_tiles_do_not_widen_it(self):
        with tempfile.TemporaryDirectory() as d:
            g, h = base_ground(d, PX, PZ, 1)
            w = lt_live.Worker(roots=[d])
            w.tiles[(PX, PZ)] = np.full((TILE, TILE), 0.5, np.float32)
            w.tiles[(PX + 60, PZ - 30)] = np.full((TILE, TILE), 9.0, np.float32)    # far outside the ground (65 km world: another cell)
            rep = w.set_s3d(g, out=d, stroke=5)
            self.assertEqual(len(rep["s3d_regions"]), 1)
            r = rep["s3d_regions"][0]
            self.assertEqual((r["cols"], r["rows"]), (TILE, TILE))                  # the patch's nodes, nothing of the far tile
            a = np.fromfile(r["path"], "<f4").reshape(r["rows"], r["cols"])
            self.assertEqual(float(a[3, 3]), float(np.float32(h[3, 3] + 0.5)))
            self.assertEqual(w.set_s3d(g)["s3d_regions"], [])                       # (no out folder: no region)

    def test_a_held_patch_gets_no_array_payload(self):
        w = lt_live.Worker(roots=[tempfile.gettempdir()])
        w.tiles[(PX, PZ)] = np.full((TILE, TILE), 2.0, np.float32)
        w.set_s3d(None, held=[[PX, PZ]])
        data, info = w.edit(PX, PZ, 1)
        self.assertIsNone(data)
        self.assertIn("held by the 3D sculpt", info["skipped"])
        # nor a road's or the paint's ground material: the game would not take it, and making it keeps the worker from the next drag's preview for seconds
        x, z = -16384 + PX * 512 + 100.0, -16384 + PZ * 512 + 100.0
        for kind in ("roads", "paint"):
            files, skipped = w.material([(x, z, x + 20.0, z + 20.0)], [], 1, None, kind)
            self.assertEqual((files, [(s["x"], s["z"]) for s in skipped]), ([], [(PX, PZ)]))
            self.assertIn("the finished patch brings its material", skipped[0]["skipped"])
        w.set_s3d(None, held=[])
        self.assertEqual(w.s3d_held, set())
        self.assertFalse(w.sculpted(PX, PZ))
        # the finished patch is in (nothing is held any more): its mesh is still not the build's
        w.roads = types.SimpleNamespace(s3d_boxes=[[x, z, x + 20.0, z + 20.0]])
        self.assertTrue(w.sculpted(PX, PZ))
        self.assertFalse(w.sculpted(PX + 2, PZ))


@unittest.skipUnless(HAVE, "needs build/verify_lt0/out and build/assets.db")
class ServeTest(unittest.TestCase):
    def test_delta_reply_carries_the_region_and_skips_held(self):
        with tempfile.TemporaryDirectory() as d:
            g, _ = base_ground(d, PX - 1, PZ - 1, 3)
            p = subprocess.Popen([sys.executable, os.path.join(WS, "tools", "re", "lt_live.py"), "serve", "--root", ISLAND],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, cwd=WS)

            def ask(**req):
                p.stdin.write(json.dumps(req) + "\n")
                p.stdin.flush()
                return json.loads(p.stdout.readline())
            try:
                self.assertTrue(ask(op="s3d_ground", ground=g, held=[[PX, PZ]])["ok"])
                t = lt_live.dab_tiles(-16384 + PX * 512 + 256.0, -16384 + PZ * 512 + 256.0, 20.0, 4.0)[(PX, PZ)]
                import base64
                rep = ask(op="delta", stroke=3, out=d, tiles=[{"x": PX, "z": PZ, "b64": base64.b64encode(t.astype("<f4").tobytes()).decode()}])
                self.assertTrue(rep["ok"], rep)
                self.assertNotIn((PX, PZ), {(q["x"], q["z"]) for q in rep["patches"]})
                self.assertTrue(any("held" in str(s.get("skipped", "")) for s in rep["skipped"]), rep["skipped"])
                self.assertEqual(len(rep["s3d_regions"]), 1)
                r = rep["s3d_regions"][0]
                self.assertEqual((r["cols"], r["rows"]), (3 * TILE, 3 * TILE))
                ask(op="s3d_ground", ground=None)
                rep = ask(op="resend", stroke=4, out=d, patches=[{"x": PX, "z": PZ}])
                self.assertEqual(rep["s3d_regions"], [])
            finally:
                ask(op="quit")
                p.wait(timeout=20)
                p.stdin.close()
                p.stdout.close()


if __name__ == "__main__":
    unittest.main()
