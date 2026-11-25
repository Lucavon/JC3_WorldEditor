"""LT-5 tests (python -m unittest tools.editor.test_lt5; LT_live_terrain.md §7 LT-5): live ground paint and the settle.

- cache keys: a paint / sculpt stroke changes only the keys of the patches whose sample window it reaches (terrain_paint.Paint.digest,
  terrain_sculpt.Deltas.digest), not every patch on its 512 m tile; unpainted samples count as no paint (reach);
- sync plan: changed terrain patches become `lt restream LOD X Z ...` lines when the running DLL has it (probe stubbed), else `reload terrain`;
- payload: a material-only LTP1 (no bbox) round-trips through read_payload;
- live ground (needs a build of the LT-5 fixture, build/lt5/b, made by build/lt5/paint1.py + build.py; skipped otherwise): the full
  recompute equals the built file byte for byte, and the box-limited recompute merged into the raw map equals the full one.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import zlib

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_gen as tg  # noqa: E402
sys.modules.setdefault("terrain_gen", tg)
import terrain_paint  # noqa: E402
import terrain_sculpt  # noqa: E402
import lt_live  # noqa: E402
import sync_plan  # noqa: E402

FIX = os.path.join(WS, "build", "lt5", "b")
HAVE_BUILD = os.path.isfile(os.path.join(FIX, "work", "terrain", "gen_0.args.json")) and os.path.isfile(
    os.path.join(FIX, "out", "terrain", "jc3", "patches", "patch_09_11_44.streampatch"))
X0, Z0 = -12288.0, 4096.0


def disc(cx, cz, r, i, j):
    c = np.arange(256) * 2.0
    X, Z = np.meshgrid(i * 512 + c, j * 512 + c)
    return (255 * (np.hypot(X - cx, Z - cz) < r)).astype(np.uint8)


def patch_box(i, j, m=32.0):
    return (X0 + i * 512 - m, Z0 + j * 512 - m, X0 + i * 512 + 512 + m, Z0 + j * 512 + 512 + m)


class Keys(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def paint(self, a):
        os.makedirs(os.path.join(self.d, "paint", "p1"), exist_ok=True)
        Image.fromarray(a, "L").save(os.path.join(self.d, "paint", "p1", "1_1.png"))
        spec = terrain_paint.spec_for(self.d, (X0, Z0), (1, 1), [("p1", {"look": "sand"})])
        f = os.path.join(self.d, "spec.json")
        json.dump(spec, open(f, "w"))
        return terrain_paint.Paint(f)

    def test_paint_window(self):
        p0 = self.paint(disc(768, 768, 30, 1, 1))                  # a disc in the middle of tile (1, 1)
        p1 = self.paint(disc(800, 760, 30, 1, 1) | disc(768, 768, 30, 1, 1))
        self.assertNotEqual(p0.digest(patch_box(1, 1)), p1.digest(patch_box(1, 1)), "the painted patch's key changes")
        for i, j in ((0, 1), (2, 1), (1, 0), (1, 2), (0, 0)):
            self.assertEqual(p0.digest(patch_box(i, j)), p1.digest(patch_box(i, j)), "neighbour %d,%d keeps its key" % (i, j))
            self.assertEqual(p1.reach(patch_box(i, j, 0)), [], "the disc does not reach %d,%d" % (i, j))
        self.assertEqual(p1.reach(patch_box(1, 1, 0)), [0])
        edge = self.paint(disc(512 + 1, 768, 20, 1, 1))              # on the tile's west edge: reaches patch (0, 1) through the margin
        self.assertTrue(edge.digest(patch_box(0, 1)))
        empty = self.paint(np.zeros((256, 256), np.uint8))
        self.assertEqual(empty.reach(patch_box(1, 1, 0)), [], "an all-zero tile is no paint")

    def test_sculpt_window(self):
        d = os.path.join(self.d, "sculpt")
        os.makedirs(d)
        a = np.zeros((256, 256), np.float32)
        a[120:136, 120:136] = 5.0
        np.save(os.path.join(d, "1_1.npy"), a)
        k0 = {ij: terrain_sculpt.Deltas(d, X0, Z0).digest(*patch_box(*ij)) for ij in ((1, 1), (0, 1), (2, 2))}
        a[124:130, 124:130] = 7.0
        np.save(os.path.join(d, "1_1.npy"), a)
        k1 = {ij: terrain_sculpt.Deltas(d, X0, Z0).digest(*patch_box(*ij)) for ij in ((1, 1), (0, 1), (2, 2))}
        self.assertNotEqual(k0[(1, 1)], k1[(1, 1)])
        self.assertEqual(k0[(0, 1)], k1[(0, 1)])
        self.assertEqual(k0[(2, 2)], "")


class Plan(unittest.TestCase):
    def tearDown(self):
        sync_plan.RESTREAM_PROBE = None
        sync_plan.NAVRELOAD_PROBE = None

    def test_navreload_lines(self):
        rels = ["ai/tiles/11_44.navmeshc", "ai/tiles/12_44.navmeshc"]
        sync_plan.NAVRELOAD_PROBE = lambda: True
        self.assertEqual(sync_plan.navreload_lines(rels, {}), [("navreload 11 44 12 44", sorted(rels))])
        sync_plan.NAVRELOAD_PROBE = lambda: False
        self.assertEqual(sync_plan.navreload_lines(rels, {}), [], "an old DLL: the tiles stay manual")

    def test_restream_lines(self):
        rels = ["terrain/jc3/patches/patch_09_11_44.streampatch", "terrain/jc3/patches/patch_10_05_22.streampatch"]
        sync_plan.RESTREAM_PROBE = lambda: True
        lines = sync_plan.restream_lines(rels, {})
        self.assertEqual(lines, [("lt restream 9 11 44 10 5 22", sorted(rels))])
        many = ["terrain/jc3/patches/patch_09_%02d_%02d.streampatch" % (x, z) for x in range(8) for z in range(5)]
        self.assertEqual(len(sync_plan.restream_lines(many, {})), 2, "32 patches per line")
        sync_plan.RESTREAM_PROBE = lambda: False
        self.assertEqual(sync_plan.restream_lines(rels, {}), [], "an old DLL: reload terrain stays")
        sync_plan.RESTREAM_PROBE = lambda: True
        self.assertEqual(sync_plan.restream_lines(rels + ["terrain/jc3/other.bin"], {}), [])


class Payload(unittest.TestCase):
    def test_material_only(self):
        b = np.arange(64, dtype="<u4").tobytes()
        data = lt_live.pack_payload(9, 11, 44, 3, {lt_live.MATERIAL: "deadbeef"}, {lt_live.MATERIAL: b}, {})
        meta, arrs = lt_live.read_payload(data)
        self.assertNotIn("bbox", meta)
        self.assertEqual(arrs[lt_live.MATERIAL], b)
        self.assertEqual(meta["base"], {lt_live.MATERIAL: "deadbeef"})


@unittest.skipUnless(HAVE_BUILD, "needs the LT-5 fixture build build/lt5/b")
class Ground(unittest.TestCase):
    def test_full_and_partial(self):
        import lt_ground
        import terrain_gen_vanilla as tgv
        argv = lt_ground.pass_argv(FIX)
        spec = argv[argv.index("--paint") + 1] if "--paint" in argv else None
        f = os.path.join(FIX, "out", "terrain", "jc3", "patches", "patch_09_11_44.streampatch")
        dec = tgv.Decoded.from_bytes(9, 11, 44, open(f, "rb").read())
        t = dec.tp["TerrainMaterialDuplexTexture"]
        filemat = np.frombuffer(zlib.decompress(t["Data"].data), "<u4").reshape(t["Height"], t["Width"])
        raw0, fin0, _a, _ms = lt_ground.LiveGround(FIX).ready(spec).material(11, 44)
        self.assertTrue(np.array_equal(fin0, filemat), "the live math makes the built file's map")
        # one more disc (sand) in a live spec: box-limited == full
        d = tempfile.mkdtemp()
        try:
            sp = json.load(open(spec)) if spec else {"origin": [X0, Z0], "cells": [1, 1], "layers": [], "seed": 1}
            tp = os.path.join(d, "s.png")
            Image.fromarray(disc(1800, 2250, 30, 3, 4), "L").save(tp)
            sp["layers"].append({"id": "s", "look": "sand", "class": None, "ground": [[211, 1.0]], "slope": [0, 90], "height": [-50, 3200],
                                 "tiles": {"3_4": tp}, "sha": {"3_4": "x"}})
            f2 = os.path.join(d, "spec.json")
            json.dump(sp, open(f2, "w"))
            g = lt_ground.LiveGround(FIX).ready(f2)
            _r, full, _a, _ms = g.material(11, 44)
            wx, wz = X0 + 1800, Z0 + 2250
            _r, part, _a, _ms = g.material(11, 44, (wx - 40, wz - 40, wx + 40, wz + 40), raw0)
            self.assertTrue(np.array_equal(full, part), "box-limited recompute == full recompute")
            self.assertGreater(int((full != filemat).sum()), 50, "the disc changed the map")
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
