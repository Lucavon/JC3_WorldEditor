"""Offline tests for the Earth layer fixes (2026-10-30, build/reports/earth-layer-fixes.md): the heightmap flip and the window-edge apron
(tools/re/earth_layer.py), the coast beach rule (tools/re/terrain_coast.py, terrain_gen.memberships/classify, steps/terrain.beach).
From workspace/:  python -E -P -m unittest tools.editor.test_ef     No game, no downloaded data (synthetic cells).
"""
import json
import math
import os
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
RE = os.path.normpath(os.path.join(HERE, "..", "re"))
sys.path.insert(0, HERE)
sys.path.insert(0, RE)
import detail  # noqa: E402
import earth_layer as el  # noqa: E402
import terrain_coast as tc  # noqa: E402
import terrain_gen as tg  # noqa: E402
from steps import terrain as terrain_step  # noqa: E402
from steps.context import StepError  # noqa: E402

SEA = tg.SEA


def ramp_cell(seed=0):
    """A cell in the Earth frame whose height encodes the node: h = 0.01 * row + 0.0001 * col (row 0 = north = Z min)."""
    r, c = np.mgrid[0:el.N, 0:el.N]
    return (0.01 * r + 0.0001 * c).astype(np.float32)


class Flip(unittest.TestCase):
    def test_builder_reads_the_flipped_cell_in_the_earth_frame(self):
        """The whole point: a node of the Earth cell at (row r, col c) lies at world (x0 + 2c, z0 + 2r) in the builder."""
        a = ramp_cell()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "heightmap.npy")
            np.save(p, el.to_builder(a))
            H = tg.HeightmapIsland(p, 1, 4, fade=0.0, lower=True)           # cell (1, 4): x0 = -12288, z0 = 0
            x0, z0 = H.x0, H.z0
            for r, c in ((0, 0), (0, 2048), (2048, 0), (2048, 2048), (100, 900), (1700, 333), (1024, 1024)):
                got = float(H(np.array([x0 + 2.0 * c]), np.array([z0 + 2.0 * r]))[0]) - SEA
                self.assertAlmostEqual(got, float(a[r, c]), places=3, msg="node (%d, %d)" % (r, c))

    def test_unflipped_cell_is_mirrored(self):
        """What europe-look found: without the flip north and south swap."""
        a = ramp_cell()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "heightmap.npy")
            np.save(p, a)
            H = tg.HeightmapIsland(p, 1, 4, fade=0.0, lower=True)
            got = float(H(np.array([H.x0 + 200.0]), np.array([H.z0 + 100.0]))[0]) - SEA          # node (50, 100)
            self.assertAlmostEqual(got, float(a[2048 - 50, 100]), places=3)
            self.assertGreater(abs(got - float(a[50, 100])), 10.0)

    def test_probe_matches_the_builder(self):
        a = ramp_cell()
        b = el.to_builder(a)
        origin = (-12288.0, 0.0)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "heightmap.npy")
            np.save(p, b)
            H = tg.HeightmapIsland(p, 1, 4, fade=0.0, lower=True)
            for x, z in ((-12000.0, 300.0), (-9000.5, 3100.25), (-12288.0, 0.0), (-8192.0, 4096.0)):
                self.assertAlmostEqual(el.probe(b, origin, x, z), float(H(np.array([x]), np.array([z]))[0]) - SEA, places=3)

    def test_flip_is_an_involution(self):
        a = ramp_cell()
        self.assertTrue(np.array_equal(el.from_builder(el.to_builder(a)), a))
        self.assertTrue(el.to_builder(a).flags["C_CONTIGUOUS"])


class Blocks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.eu = self.tmp.name
        os.makedirs(os.path.join(self.eu, "cells"))
        with open(os.path.join(self.eu, "water.json"), "w") as f:
            json.dump({"window": {"name": "t", "size": 4 * el.CELL_M, "origin": [-8192.0, -8192.0]}}, f)
        rng = np.random.default_rng(3)
        self.cells = {}
        for cx in range(4):
            for cz in range(4):
                self.cells[cx, cz] = rng.random((el.N, el.N), dtype=np.float32) * 10
        # neighbours share their border nodes (earth_relief.finish stitches them bit-identical)
        for cx in range(4):
            for cz in range(4):
                if cx < 3:
                    self.cells[cx + 1, cz][:, 0] = self.cells[cx, cz][:, -1]
                if cz < 3:
                    self.cells[cx, cz + 1][0, :] = self.cells[cx, cz][-1, :]
        for (cx, cz), a in self.cells.items():
            np.save(el.cell_path(self.eu, cx, cz), a)

    def tearDown(self):
        self.tmp.cleanup()

    def test_stitch_keeps_every_node(self):
        blk = el.load_block([(1, 1), (2, 1), (1, 2), (2, 2)], self.eu)
        self.assertEqual(blk.shape, (2 * el.SEG + 1, 2 * el.SEG + 1))
        self.assertTrue(np.array_equal(blk[:el.N, :el.N], self.cells[1, 1]))
        self.assertTrue(np.array_equal(blk[:el.N, el.SEG:], self.cells[2, 1]))
        self.assertTrue(np.array_equal(blk[el.SEG:, el.SEG:], self.cells[2, 2]))

    def test_block_must_be_a_rectangle(self):
        with self.assertRaises(ValueError):
            el.load_block([(0, 0), (1, 1)], self.eu)

    def test_edge_sides_and_origin(self):
        self.assertEqual(el.edge_sides([(0, 0)], self.eu), "nw")
        self.assertEqual(el.edge_sides([(3, 3)], self.eu), "es")
        self.assertEqual(el.edge_sides([(1, 1), (2, 2), (1, 2), (2, 1)], self.eu), "")
        self.assertEqual(el.edge_sides([(0, 1), (0, 2)], self.eu), "w")
        self.assertEqual(el.block_origin([(2, 1), (3, 1)], self.eu), (-8192.0 + 2 * el.CELL_M, -8192.0 + el.CELL_M))

    def test_layer_heightmap_is_north_first_flipped(self):
        h = el.layer_heightmap([(1, 1), (2, 1)], "", eu=self.eu)
        self.assertEqual(h.shape, (el.N, 2 * el.SEG + 1))
        self.assertTrue(np.array_equal(h[::-1][:, :el.N], self.cells[1, 1]))


class Apron(unittest.TestCase):
    def flat(self, v=300.0, n=401):
        return np.full((n, n), v, np.float32)

    def test_only_lowers_and_reaches_minus_depth_at_the_border(self):
        a = self.flat()
        b = el.apron(a, "nesw", depth=30.0, slope_deg=30.0, round_m=0)
        self.assertTrue((b <= a + 1e-4).all())
        for edge in (b[0], b[-1], b[:, 0], b[:, -1]):
            self.assertTrue(np.allclose(edge, -30.0, atol=1e-3))
        c = el.apron(self.flat(100.0), "nesw", depth=30.0, slope_deg=30.0, round_m=24.0)
        self.assertEqual(float(c[200, 200]), 100.0)                        # far from every edge (the envelope is 200 m there): untouched

    def test_slope_is_limited(self):
        a = self.flat(500.0, 801)
        for deg in (20.0, 30.0, 45.0):
            b = el.apron(a, "nesw", depth=30.0, slope_deg=deg, round_m=24.0)
            gy, gx = np.gradient(b.astype(np.float64), 2.0)
            self.assertLessEqual(float(np.hypot(gx, gy).max()), math.tan(math.radians(deg)) * 1.06, msg="%s degrees" % deg)

    def test_one_side_leaves_the_others(self):
        a = self.flat()
        b = el.apron(a, "s", depth=30.0, slope_deg=30.0, round_m=0)
        self.assertTrue(np.allclose(b[-1], -30.0, atol=1e-3))
        self.assertTrue(np.array_equal(b[0], a[0]) and np.array_equal(b[:, 0][:100], a[:, 0][:100]))

    def test_deep_sea_is_not_raised(self):
        a = self.flat(-500.0)
        self.assertTrue(np.array_equal(el.apron(a, "nesw", depth=30.0, slope_deg=30.0, round_m=24.0), a))

    def test_no_sides_is_a_copy(self):
        a = self.flat()
        b = el.apron(a, "")
        self.assertTrue(np.array_equal(a, b) and b is not a)

    def test_guards(self):
        with self.assertRaises(ValueError):
            el.apron(self.flat(), "x")
        with self.assertRaises(ValueError):
            el.apron(self.flat(), "n", slope_deg=0)


class Island:
    """A heightfield stub: sea for x < 0 (ground -50 m), a beach plain +1 m rising slowly inland (0.002 m per m); H(x, z) in world Y."""

    seed = 1

    def __call__(self, x, z):
        x = np.asarray(x, float)
        return SEA + np.where(x < 0, -50.0, 1.0 + 0.002 * x)


class CoastDistance(unittest.TestCase):
    def test_distance_is_euclid_and_capped(self):
        c = tc.Coast(Island(), reach=24.0)
        x = np.array([2.0, 10.0, 30.0, 60.0, 500.0])
        d = c.dist(x, np.zeros(5))
        self.assertTrue(np.allclose(d[:4], x[:4] + 2.0, atol=3.0), d)      # the waterline is between the nodes at -4 and 0: 2 m left of 0 +- a node
        self.assertAlmostEqual(float(d[4]), c.cap - 0.5 * tc.STEP, places=3)

    def test_two_windows_agree(self):
        c1, c2 = tc.Coast(Island(), reach=24.0), tc.Coast(Island(), reach=24.0)
        x, z = np.meshgrid(np.linspace(1000.0, 1100.0, 9), np.linspace(1000.0, 1100.0, 9))
        # a second field with a pond so the distance varies in both axes
        class Pond(Island):
            def __call__(self, x, z):
                y = Island.__call__(self, x, z)
                return np.where(np.hypot(x - 1050, z - 1040) < 15, SEA - 5.0, y)
        a = tc.Coast(Pond(), 24.0)
        b = tc.Coast(Pond(), 24.0)
        d1 = a.dist(x, z)
        b.dist(np.array([100.0, 3000.0]), np.array([100.0, 3000.0]))        # a different (larger) first window
        d2 = b.dist(x, z)
        self.assertTrue(np.array_equal(d1, d2))
        self.assertGreater(float(d1.max()), 20.0)                           # the pond makes the distance vary in both axes


class BeachRule(unittest.TestCase):
    def setUp(self):
        self.H = Island()
        self.coast = tc.Coast(self.H, reach=24.0)

    def mem(self, x, ny=1.0, coast=True):
        x = np.asarray(x, float)
        z = np.full(x.shape, 500.0)
        h = self.H(x, z) - SEA
        return tg.memberships(h, np.full(x.shape, ny), None, x, z, 1, None, None, self.coast if coast else None)

    def cls(self, name):
        return tg.CLASSES.index(name)

    def test_default_rule_paints_all_low_land_as_beach(self):
        m = self.mem([40.0, 300.0], coast=False)                            # 1.1 m, 1.6 m high, far from the water
        self.assertTrue((m[:, self.cls("beach")] > 0.9).all())

    def test_coast_rule_beach_only_near_the_water(self):
        m = self.mem([4.0, 10.0, 80.0, 300.0, 1500.0])
        beach, flat = m[:, self.cls("beach")], m[:, self.cls("flat")]
        self.assertGreater(beach[0], 0.9)
        self.assertGreater(beach[1], 0.9)
        self.assertLess(beach[2], 0.05)
        self.assertLess(beach[3], 1e-6)
        self.assertGreater(flat[3], 0.9)                                    # inland lowland: grass, not sand
        self.assertGreater(flat[4], 0.9)
        self.assertTrue(np.allclose(m.sum(-1), 1.0))

    def test_steep_bank_near_the_water_is_not_sand(self):
        x = np.array([6.0, 6.0])
        z = np.full(2, 500.0)
        h = self.H(x, z) - SEA
        m = tg.memberships(h, np.array([1.0, 0.6]), None, x, z, 1, None, None, self.coast)
        self.assertGreater(m[0, self.cls("beach")], 0.9)
        self.assertLess(m[1, self.cls("beach")], 0.1)
        self.assertGreater(m[1, self.cls("rock")] + m[1, self.cls("mid")], 0.9)

    def test_coast_none_is_byte_identical(self):
        x = np.linspace(-20.0, 2000.0, 300)
        z = np.full(300, 200.0)
        h = self.H(x, z) - SEA
        ny = np.linspace(0.5, 1.0, 300)
        a = tg.memberships(h, ny, None, x, z, 1, None, None)
        b = tg.memberships(h, ny, None, x, z, 1, None, None, None)
        self.assertTrue(np.array_equal(a, b))

    def test_classify(self):
        h = np.array([1.0, 1.0, 1.0, 10.0])
        ny = np.array([1.0, 1.0, 1.0, 1.0])
        self.assertEqual(list(tg.classify(h, ny)), ["beach", "beach", "beach", "flat"])
        self.assertEqual(list(tg.classify(h, ny, np.array([1.0, 0.2, 0.9, 1.0]))), ["beach", "flat", "beach", "flat"])


class Fake:
    def __init__(self, terrain):
        self.layer = {"terrain": terrain}
        self.t = terrain
        self.detail = detail.Detail({}, self.layer, [])


class StyleDial(unittest.TestCase):
    def test_default_is_no_style_entry(self):
        self.assertEqual(terrain_step.style(Fake({})), {})
        self.assertEqual(terrain_step.style(Fake({"beach": "height", "beach_reach": 40})), {})

    def test_coast(self):
        st = terrain_step.style(Fake({"beach": "coast"}))
        self.assertEqual(st, {"beach": {"mode": "coast", "reach": 24.0}})
        self.assertEqual(terrain_step.style(Fake({"beach": "coast", "beach_reach": 12}))["beach"]["reach"], 12.0)

    def test_guards(self):
        for t, text in (({"beach": "sand"}, "terrain.beach"), ({"beach": "coast", "beach_reach": 0}, "beach_reach"),
                        ({"beach": "coast", "beach_reach": True}, "beach_reach"), ({"beach": "coast", "base": "vanilla"}, "seabed-base")):
            with self.assertRaises(StepError) as c:
                terrain_step.style(Fake(t))
            self.assertIn(text, str(c.exception))

    def test_schema_has_the_settings(self):
        with open(os.path.join(HERE, "schema", "layers", "island.json"), encoding="utf-8") as f:
            sch = json.load(f)
        names = {p["name"]: p for p in sch["props"]}
        for k in ("terrain.beach", "terrain.beach_reach"):
            self.assertIn(k, names)
            self.assertTrue(names[k].get("tooltip"))


class Wiring(unittest.TestCase):
    def tearDown(self):
        tg.apply_style(None)

    def test_make_heightfield_attaches_the_coast_only_with_the_style(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "h.npy")
            np.save(p, np.zeros((33, 33), np.float32))
            base = {"cx": 1, "cz": 4, "seed": 1, "spike": 0.0, "heightmap": p, "hm_range": "-200,800", "sites": "", "extent": {}}
            self.assertIsNone(getattr(tg.make_heightfield(dict(base, style={})), "coast", None))
            H = tg.make_heightfield(dict(base, style={"beach": {"mode": "coast", "reach": 30.0}}))
            self.assertEqual(H.coast.reach, 30.0)
            k0 = tg.patch_key(tg.make_heightfield(dict(base, style={})), "x", 9, 8, 8, ())
            k1 = tg.patch_key(H, "x", 9, 8, 8, ())
            self.assertNotEqual(k0, k1)


if __name__ == "__main__":
    unittest.main()
