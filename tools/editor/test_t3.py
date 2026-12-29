"""T3 tests: water boxes (lakes, rivers) and wave areas (python -m unittest tools.editor.test_t3).

The writer test reads vanilla global/lakes.blo through build/assets.db (skipped without it)."""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_gen_water as W  # noqa: E402
import terrain_gen_maps as M  # noqa: E402

HAVE_VANILLA = os.path.exists(os.path.join(WS, "build", "assets.db"))


def engine_box(m):
    """CWaterBox::SetTransform's reading of a world matrix: AABB = t +- 0.5 |row k|, surface = its top."""
    half = [0.5 * float(np.linalg.norm(m[4 * k:4 * k + 3])) for k in range(3)]
    t = m[12:15]
    return [t[k] - half[k] for k in range(3)], [t[k] + half[k] for k in range(3)], t[1] + half[1]


class BoxTests(unittest.TestCase):
    def test_matrix_reads_back(self):
        m = W.box_matrix(100.0, 1100.0, 200.0, 120.0, 80.0, 20.0)
        lo, hi, surf = engine_box(m)
        self.assertAlmostEqual(surf, 1100.0)
        self.assertEqual((lo[0], hi[0], lo[2], hi[2]), (40.0, 160.0, 160.0, 240.0))
        self.assertAlmostEqual(lo[1], 1080.0)

    def test_guards(self):
        ok = {"name": "a", "id_tag": "t/a", "center": [0, 1100, 0], "size": [50, 50], "depth": 10}
        W.all_boxes({"boxes": [ok]})
        for bad in ({"size": [0.5, 50]}, {"depth": 0.1}, {"center": [16380, 1100, 0]}, {"center": [0, -200, 0]}):
            with self.assertRaises(W.WaterError, msg=bad):
                W.all_boxes({"boxes": [dict(ok, **bad)]})
        with self.assertRaises(W.WaterError):
            W.all_boxes({"boxes": [ok, dict(ok, id_tag="t/b")]})                       # duplicate name
        many = [dict(ok, name="b%d" % i, id_tag="t/%d" % i) for i in range(W.MAX_BOXES + 1)]
        with self.assertRaises(W.WaterError):
            W.all_boxes({"boxes": many})

    def test_river_steps(self):
        banks = {}
        r = {"name": "r", "id_tag": "t/r", "points": [[0, 1110, 0], [100, 1100, 0]], "width": 10, "depth": 5}
        bx = W.river_boxes(r, banks)
        self.assertEqual(len(bx), 5)                                   # pieces <= 2 x width
        surf = [b[3] for b in bx]
        self.assertEqual(surf, sorted(surf, reverse=True))             # steps go down, upstream first
        self.assertAlmostEqual(surf[0], 1108.0)                        # the lower end of the first piece
        self.assertEqual([(b[5], b[6]) for b in bx], [(20.0, 10.0)] * 5)   # along X: tight, no padding along the flow
        self.assertTrue(all(abs(abs(z) - 5) < 1e-9 for _, z in banks["r_000"]))
        diag = W.river_boxes({"name": "d", "id_tag": "t/d", "points": [[0, 1100, 0], [30, 1100, 30]], "width": 10, "depth": 5})
        self.assertTrue(all(b[5] > 10 and b[6] > 10 for b in diag))  # a diagonal piece's box covers its rectangle

    @unittest.skipUnless(HAVE_VANILLA, "needs build/assets.db (vanilla global/lakes.blo)")
    def test_write(self):
        import rtpc
        d = tempfile.mkdtemp(prefix="t3_")
        try:
            spec = {"location": "global/t3test_water", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                    "boxes": [{"name": "pond", "id_tag": "t3/pond", "center": [100, 1100, 200], "size": [120, 80], "depth": 20}]}
            W.write(spec, d)
            bl = open(os.path.join(d, "global", "t3test_water.bl"), "rb").read()
            self.assertTrue(os.path.exists(os.path.join(d, "global", "t3test_water.bl.toc")))
            blo = bl[bl.index(b"RTPC"):]
            root = rtpc.parse(blo)
            self.assertEqual(len(root.children), 1)
            n = root.children[0]
            self.assertEqual(n.get(W.CLASS), b"CWaterBox")
            self.assertEqual(n.get(W.NAME), b"pond")
            self.assertEqual(struct.unpack("<I", n.get(W.NAME_HASH))[0], W.H(b"pond"))
            self.assertAlmostEqual(engine_box(struct.unpack("<16f", n.get(W.WORLD)))[2], 1100.0, 3)
            import propfile
            idx = propfile.Reader(open(os.path.join(d, spec["index"]), "rb").read()).node()
            self.assertEqual(list(idx["children"]), ["%08X" % W.H(b"global/t3test_water")])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class AreaTests(unittest.TestCase):
    def test_weights(self):
        poly = [[200 + 300 * np.cos(a), 400 + 300 * np.sin(a)] for a in np.linspace(0, 2 * np.pi, 64, endpoint=False)]
        (wt, wv, sw), = M.area_weights([{"name": "c", "poly": poly, "waves": 0.1, "blend": 64}], 1024, 1024)
        px = lambda x, z: (int((z + 16384) // 32), int((x + 16384) // 32))      # noqa: E731
        self.assertEqual(wt[px(200, 400)], 1.0)
        self.assertEqual(wt[px(200, 900)], 0.0)
        self.assertTrue(0 < wt[px(200 + 280, 400)] < 1)                       # inside the 64 m blend
        self.assertEqual((wv, sw), (0.1, None))

    def test_areas_that_reach_nothing_change_nothing(self):
        d = tempfile.mkdtemp(prefix="t3m_")
        try:
            hm = os.path.join(d, "h.npy")
            n = 129
            yy, xx = np.mgrid[0:n, 0:n]
            np.save(hm, (60 - 0.02 * ((xx - 64) ** 2 + (yy - 64) ** 2)).astype(np.float32))
            isl = M.IslandGrid(1, 5, 1, 0.0, hm)
            M.bake_water(isl, os.path.join(d, "a"))
            M.bake_water(isl, os.path.join(d, "b"), [{"name": "far", "poly": [[40000, 40000], [41000, 40000], [41000, 41000]], "waves": 0.1}])   # (off the map)
            for f in ("textures/water/water_mod.ddsc", "terrain/water_nvwaveworks_mod.rawc", "terrain/water_gerstner_mod.rawc",
                      "terrain/nv_water_cull_mask.rawc"):
                self.assertEqual(open(os.path.join(d, "a", f), "rb").read(), open(os.path.join(d, "b", f), "rb").read(), f)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class StepTests(unittest.TestCase):
    def test_a_steep_shore_has_a_coasts_water(self):
        """A narrow bar in 50 m of water (user report 2026-12-28: high sea waves round sandbars): near it R and G are a shore's, 500 m away the depth's."""
        table = M.depth_table(M.bc1_decode(open(M.WATER_TEX_BASE, "rb").read()))
        deep = [float(np.interp(50, table[0], t)) for t in table[1:]]
        look = np.zeros((40, 40, 3), np.float32)
        look[..., 0], look[..., 1] = deep
        land = np.zeros((40, 40), bool)
        land[20, 5:30] = True
        hit = M.shelter(look, land, 32.0, table)
        shore = [float(np.interp(14, table[0], t)) for t in table[1:]]         # (vanilla 64 m from a shore: 14 m of water)
        self.assertLess(look[22, 15, 0], 0.7 * deep[0])
        self.assertAlmostEqual(float(look[22, 15, 0]), shore[0], delta=1.0)
        self.assertLessEqual(float(look[22, 15, 1]), max(shore[1], 0.0) + 1.0)
        self.assertTrue(hit[21, 15] and not hit[0, 0])
        self.assertEqual([float(look[0, 0, 0]), float(look[0, 0, 1])], [np.float32(v) for v in deep])
        flat = look[..., :].copy()                                             # water that is calm already (a flat shore) stays as it is
        flat[..., 0], flat[..., 1] = float(np.interp(1, table[0], table[1])), 0.0
        want = flat.copy()
        M.shelter(flat, land, 32.0, table)
        self.assertTrue((flat <= want + 1e-3).all() and np.abs(flat - want).max() < 6)

    def flat(self, kind, props, yaw=0.0):
        import jc3proj as jp
        return {"kind": kind, "name": "w", "props": props, "world": jp.Frame((100.0, 1100.0, 200.0), yaw), "entity": {"id": "ent_x"}}

    def build(self, flats):
        class N:
            def qualify(self, n):
                return "p_" + n

            def tag(self, e, role=""):
                return "p/%s/%s" % (e["id"], role)

            def global_location(self, base):
                return base.replace("jc3mod_", "p_")

        class B:
            names, index = N(), "dlc/x.bin"

            def of(self, *k):
                return [f for f in flats if f["kind"] in k]
        return B()

    def test_box_yaw(self):
        from steps import maps
        b = self.build([self.flat("water_box", {"size": [100, 40], "depth": 10}, yaw=90)])
        w = maps.water(b)
        self.assertEqual(w["boxes"][0]["size"], [40.0, 100.0])                 # 90 deg swaps the sides
        self.assertEqual(w["location"], "global/p_water")
        with self.assertRaises(Exception):
            maps.water(self.build([self.flat("water_box", {"size": [100, 40]}, yaw=30)]))
        self.assertIsNone(maps.water(self.build([])))

    def test_area_guards(self):
        from steps import maps
        ok = self.flat("water_area", {"shape": "circle", "radius": 200, "waves": 0.2})
        self.assertEqual(len(maps.areas(self.build([ok]))[0]["poly"]), 64)
        for bad in ({"shape": "circle", "radius": 200}, {"shape": "circle", "radius": 200, "waves": 1.5},
                    {"shape": "circle", "radius": 0, "waves": 0.2}):
            with self.assertRaises(Exception, msg=bad):
                maps.areas(self.build([self.flat("water_area", bad)]))


if __name__ == "__main__":
    unittest.main()
