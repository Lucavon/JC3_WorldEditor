"""WB / WVEG builder tests: water clears the vegetation under it (tools/re/terrain_waters.py, the hooks in terrain_gen.memberships /
forest_cover / _instances / _plants / patch_key, steps/terrain.py waters_spec; docs/brush-design.md §3b.1) and the water_box schema's
yaw enum. From workspace/:  python -m unittest tools.editor.test_wb -v

Covers: the mask (inside the rectangle and below the surface only, soft over the last 0.5 m); a lake's bed becomes "sea" class, its
canopy, baked trees and small plants are gone while the dry ground in the same rectangle keeps them; a tile no box reaches is
identical to a build without water (trees, plants, cover; cache digest empty); the step turns water_box / river entities into
boxes (yaw 90 swaps the sides) and passes nothing without water. Writes only build/wb_test/.
"""
import json
import os
import shutil
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_gen as tg  # noqa: E402
import terrain_waters as tw  # noqa: E402

TMP = os.path.join(WS, "build", "wb_test")
X0, Z0 = -12288.0, 4096.0


class SlopeH:
    """Ground rising along x: 100 m above sea at x = X0 + 1000, +0.1 m per m (so a lake covers the low part of a box)."""
    seed = 1

    def __call__(self, x, z):
        x = np.asarray(x, float)
        return np.broadcast_to(tg.SEA + 100.0 + 0.1 * (x - (X0 + 1000)), np.broadcast(x, np.asarray(z, float)).shape).copy()


def slope(waters=None):
    H = SlopeH()
    if waters is not None:
        H.waters = tw.Waters(waters)
    return H


# a 200 x 200 m box over x 900..1100 (ground 90..110 m) with its surface at 100 m: the west half is lake, the east half dry
LAKE = [[X0 + 900, Z0 + 900, X0 + 1100, Z0 + 1100, tg.SEA + 100.0]]


class MaskTests(unittest.TestCase):
    def test_mask(self):
        W = tw.Waters(LAKE)
        x = np.array([X0 + 950, X0 + 1050, X0 + 800, X0 + 997.5])
        z = np.full(4, Z0 + 1000)
        m = W.mask(x, z, SlopeH()(x, z))
        self.assertEqual(float(m[0]), 1.0, "5 m under the surface: water")
        self.assertEqual(float(m[1]), 0.0, "above the surface: dry")
        self.assertEqual(float(m[2]), 0.0, "outside the rectangle: dry even below the level")
        self.assertAlmostEqual(float(m[3]), 0.5, 5, msg="the last 0.5 m: soft shore")
        self.assertNotEqual(W.digest((X0 + 1000, Z0 + 1000, X0 + 1010, Z0 + 1010)), "")
        self.assertEqual(W.digest((X0, Z0, X0 + 500, Z0 + 500)), "", "a patch no box reaches: same cache key as without water")


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tg.apply_style({})

    def test_bed_is_sea(self):
        x, z = np.meshgrid(X0 + 900 + np.arange(50) * 4.0, Z0 + 1000 + np.arange(5) * 4.0)
        h = SlopeH()(x, z) - tg.SEA
        ny = np.ones(x.shape)
        cover = np.full(x.shape, 1.0)
        plain = tg.memberships(h, ny, cover, x, z, 1, None)
        wet = tg.memberships(h, ny, cover, x, z, 1, None, tw.Waters(LAKE))
        sea = tg.CLASSES.index("sea")
        under = (h < 99.5)
        self.assertTrue((wet[under, sea] > 0.99).all(), "the lake bed is sea class (nothing grows)")
        np.testing.assert_array_equal(wet[h > 100.0], plain[h > 100.0], "the dry half is unchanged")

    def test_vegetation_cleared(self):
        ox, oz = X0 + 512, Z0 + 512                        # the LOD 9 tile holding the box (local 512..1024 + the next one)
        for size in (512, 1024):
            plain, _ = tg._instances(slope(), ox, oz, size, 1, False)
            wet, _ = tg._instances(slope(LAKE), ox, oz, size, 1, False)
            inlake = lambda p: X0 + 900 <= p[0] <= X0 + 1100 and Z0 + 900 <= p[2] <= Z0 + 1100 and p[1] + 0.2 < tg.SEA + 99.99
            self.assertGreater(sum(map(inlake, plain)), 10, "the rule grows trees there")
            self.assertEqual([p for p in wet if inlake(p)], [], "no baked trees in the lake")
            dry = lambda p: not (X0 + 900 <= p[0] <= X0 + 1100 and Z0 + 900 <= p[2] <= Z0 + 1100)
            # outside the box: as many trees or more (the 2,000-per-tile cap draws its subset again with the lake's freed room)
            self.assertGreaterEqual(len([p for p in wet if dry(p)]), len([p for p in plain if dry(p)]))
        self.assertEqual(tg._instances(slope(LAKE), X0, Z0, 512, 1, False), tg._instances(slope(), X0, Z0, 512, 1, False),
                         "a tile the lake does not reach: the same trees")
        x, z = np.meshgrid(X0 + 905 + np.arange(20) * 4.0, Z0 + 905 + np.arange(20) * 4.0)
        self.assertEqual(float(tg.forest_cover(slope(LAKE), x, z, 1).max()), 0.0, "no canopy over the lake")
        far = slope(LAKE)
        xo, zo = np.meshgrid(X0 + np.arange(30) * 8.0, Z0 + np.arange(30) * 8.0)
        np.testing.assert_array_equal(tg.forest_cover(far, xo, zo, 1), tg.forest_cover(slope(), xo, zo, 1))

    def test_plants_cleared(self):
        old = tg.SMALL_PLANTS
        try:
            tg.SMALL_PLANTS = 1.0
            ox, oz = X0 + 896, Z0 + 896
            wet = [p for ch in (6, 9) for p in tg._plants(slope(LAKE), ox, oz, 128, 1, ch)]
            self.assertEqual([p for p in wet if p[0] >= X0 + 900 and p[2] >= Z0 + 900 and p[1] < tg.SEA + 99.99], [])
            self.assertGreater(len([p for p in wet if p[1] > tg.SEA + 100.5]), 0, "plants on the dry side")
            self.assertEqual(tg._plants(slope(LAKE), X0, Z0, 128, 1, 6), tg._plants(slope(), X0, Z0, 128, 1, 6))
        finally:
            tg.SMALL_PLANTS = old


class StepTests(unittest.TestCase):
    def test_waters_spec(self):
        import types
        from steps import terrain

        def b_of(ents):
            return types.SimpleNamespace(of=lambda *k: [e for e in ents if e["kind"] in k],
                                         names=types.SimpleNamespace(qualify=lambda n: n, tag=lambda e, t: "%s_%s" % (t, e["id"]),
                                                                     global_location=lambda p: p), index=0)
        self.assertIsNone(terrain.waters_spec(b_of([])))

        class W:
            tilted = False

            def __init__(self, pos, yaw):
                self.pos, self.yaw = pos, yaw
        box = {"kind": "water_box", "name": "lake", "id": "e1", "entity": {"id": "e1"}, "props": {"size": [200, 60], "depth": 10},
               "world": W([X0 + 1000, tg.SEA + 100, Z0 + 1000], 90.0)}
        s = terrain.waters_spec(b_of([box]))
        self.assertEqual(len(s), 1)
        x0, z0, x1, z1, y = s[0]
        self.assertEqual((x1 - x0, z1 - z0, y), (60.0, 200.0, tg.SEA + 100), "yaw 90 swaps the sides")
        box["world"] = W([X0 + 1000, tg.SEA + 100, Z0 + 1000], 25.0)
        self.assertIsNone(terrain.waters_spec(b_of([box])), "a refused box: the maps step reports it")

    def test_joined_boxes_are_one_lake(self):
        """Two boxes that touch at one level: the rim they share is no open end (terrain_gen_water.goes_on); at two levels, or apart, it is."""
        import types
        from unittest import mock
        import terrain_gen_water as gw

        class Trough:                                            # a 400 x 100 m bath, its walls 10 m above the water
            x0, z0, w, d = -1000.0, -1000.0, 2000.0, 2000.0

            def __call__(self, x, z):
                x, z = np.broadcast_arrays(np.asarray(x, float), np.asarray(z, float))
                return np.where((np.abs(x) < 200) & (np.abs(z) < 50), 1100.0, 1130.0)

        def warn(x, y):
            a, b = ("a", "a", -105.0, 1120.0, 0.0, 210.0, 120.0, 30.0), ("b", "b", x, y, 0.0, 210.0, 120.0, 30.0)
            stub = types.ModuleType("terrain_gen")
            stub.heightfield = lambda cx, cz, heightmap=None: Trough()
            with mock.patch.dict(sys.modules, terrain_gen=stub):
                return gw.ground_warnings([a, b], "x.npy", (0, 0))
        self.assertEqual(warn(105.0, 1120.0), [])
        self.assertEqual(len(warn(105.0, 1119.0)), 2)
        self.assertEqual(len(warn(108.0, 1120.0)), 2)

    def test_schema_yaw(self):
        k = json.load(open(os.path.join(HERE, "schema", "kinds", "water_box.json"), encoding="utf-8"))
        yaw = next(p for p in k["props"] if p["name"] == "yaw")
        self.assertEqual((yaw["type"], [o["value"] for o in yaw["options"]]), ("enum", [0, 90, 180, 270]))


if __name__ == "__main__":
    unittest.main()
