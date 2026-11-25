"""Tests for earth_data / earth_relief on a synthetic two-cell world (no downloaded data needed, ~15 s).
Run: python -E -P -m unittest discover -s tools/re -p "test_earth_*.py"  (from workspace/)."""
import math
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earth_data  # noqa: E402
import earth_proj  # noqa: E402
import earth_relief as er  # noqa: E402
import earth_vec as ev  # noqa: E402
import terrain_coast  # noqa: E402

W32 = earth_proj.PROFILES["europe32"]
W65 = earth_proj.PROFILES["europe65"]


def encode_terrarium(h):
    v = np.asarray(h, np.float64) + 32768.0
    r = np.floor(v / 256.0)
    g = np.floor(v) % 256
    b = np.floor((v - np.floor(v)) * 256.0)
    return np.stack([r, g, b], -1).astype(np.uint8)


class Rules(unittest.TestCase):
    def test_curve_matches_plan_table(self):
        p = er.default_params(W32)
        for h, g in ((100, 4), (500, 31), (1000, 75), (2000, 178), (3000, 295)):
            self.assertLess(abs(float(er.curve(h, p)) - g), 1.5, h)
        self.assertAlmostEqual(float(er.curve(5642.0, p)), 650.0, 3)
        p65 = er.default_params(W65)
        self.assertAlmostEqual(float(er.curve(5642.0, p65)), 1300.0, 3)
        self.assertEqual(float(er.curve(-20.0, p)), 0.0)
        self.assertGreaterEqual(p65["apron"] * 2.0, 1300 / math.tan(math.radians(35)))     # apron covers top / tan(cap)

    def test_default_smooth_widths_are_real_km(self):
        # user decision 2026-10-30: W 10 km, k 0.4, walls 40 deg; the width follows the real-world scale so the 32 km fallback fills the same valleys
        p65, p32 = er.default_params(W65), er.default_params(W32)
        self.assertEqual((p65["smooth"]["W_km"], p65["smooth"]["k"], p65["smooth"]["wall_deg"]), (10.0, 0.4, 40.0))
        self.assertEqual(p65["smooth"], p32["smooth"])
        self.assertAlmostEqual(10.0 * float(W65.game_m_per_real_km(50.0)), 101.8, 0)
        self.assertAlmostEqual(10.0 * float(W32.game_m_per_real_km(50.0)), 50.9, 0)
        self.assertEqual(er.params_digest(p65) == er.params_digest(dict(p65, smooth=None)), False)

    def test_shelf(self):
        p = er.default_params(W65)
        for real, game in ((0, 0), (-200, -20), (-3000, -400), (-6000, -750), (-11000, -1100), (-20000, -1100)):
            self.assertAlmostEqual(float(er.shelf(real, p)), game, 3)
        self.assertAlmostEqual(float(er.shelf(-100, p)), -10.0, 3)

    def test_shore_is_terrain_sites_shore(self):
        try:
            import terrain_sites
        except Exception as e:                                       # noqa: BLE001
            self.skipTest("terrain_sites not importable: %s" % e)
        h = np.linspace(-12, 12, 481).astype(np.float32)
        self.assertTrue(np.allclose(er.shore(h, 1.0, 0.35, 0.15), terrain_sites.shore(h, 1.0, 0.35, 0.15), atol=1e-6))
        # continuity through 0: land at 0 m starts above 0.5 m (the "no dry land below +0.5 m" rule)
        self.assertGreater(float(er.shore(np.float32(0.0), 1.0, 0.35, 0.15)), 0.5)

    def test_cap_limits_slope_and_never_raises(self):
        n = 400
        H = np.zeros((n, n), np.float32)
        H[200, 200] = 900.0                                         # a needle
        H[100:140, 250:260] = 300.0
        cap = math.tan(math.radians(35))
        out = ev.lower_envelope(H, cap, 2.0, inplace=False)
        self.assertTrue(np.all(out <= H + 1e-4))
        gy, gx = np.gradient(out.astype(np.float64), 2.0)
        self.assertLess(float(np.hypot(gx, gy).max()), cap * 1.03)
        self.assertAlmostEqual(float(out[200, 210]), 0.0, 3)         # 20 m from a 900 m needle there is nothing left of it but sea level

    def test_detail_is_a_function_of_world_position(self):
        p = er.default_params(W65)
        x = np.linspace(-9000, -8000, 700)
        z = np.linspace(2000, 2600, 500)
        X, Z = np.meshgrid(x, z)
        rough = np.full(X.shape, 0.7, np.float32)                               # (float32, as the relief's roughness is)
        a = er.detail(X, Z, rough, p)
        b = er.detail(X[100:300, 200:500], Z[100:300, 200:500], rough[100:300, 200:500], p)
        self.assertTrue(np.array_equal(a[100:300, 200:500], b))
        rng = np.random.default_rng(4)                                          # the mean over the whole map is ~0 (zero-mean noise terms)
        xs, zs = rng.uniform(-27000, 37000, 300000), rng.uniform(-39000, 26000, 300000)
        far = er.detail(xs, zs, np.full(xs.shape, 0.7, np.float32), p)
        self.assertLess(abs(float(far.mean())), 0.02)
        self.assertLess(float(np.abs(far).max()), 1.2)


class Tiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.win = earth_proj.Window(2, 0, 0, 2, 1024.0, 0.0, 0.0, "t")        # 2 x 2 tiles of 512 m
        d = os.path.join(self.tmp, "terrarium_z2")
        os.makedirs(d)
        yy, xx = np.mgrid[0:256, 0:256]
        for ty in range(2):
            for tx in range(2):
                if (tx, ty) == (1, 1):
                    continue                                                 # one tile missing
                h = (tx * 256 + xx) * 2.0 + (ty * 256 + yy) * 0.5 - 100.0       # a plane in window pixels
                Image.fromarray(encode_terrarium(h)).save(os.path.join(d, "2_%d_%d.png" % (tx, ty)))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_decode_and_nodes(self):
        t = earth_data.TerrariumTiles(self.win, self.tmp)
        px = t.pixels(0, 0, 4, 3)
        self.assertAlmostEqual(float(px[0, 0]), -100.0, 2)
        self.assertAlmostEqual(float(px[2, 3]), 3 * 2.0 + 2 * 0.5 - 100.0, 2)
        nd = t.nodes(10, 10, 5, 5)                                           # node = mean of the 4 pixels around it: the plane at (i - 0.5, j - 0.5)
        self.assertAlmostEqual(float(nd[0, 0]), (9.5) * 2.0 + 9.5 * 0.5 - 100.0, 2)
        self.assertAlmostEqual(float(nd[2, 3]), (12.5) * 2.0 + 11.5 * 0.5 - 100.0, 2)
        edge = t.nodes(-3, 0, 4, 2)                                           # outside the window: the edge pixel repeats
        self.assertAlmostEqual(float(edge[0, 0]), float(edge[0, 1]), 3)
        with self.assertRaises(earth_data.MissingTiles):
            t.nodes(300, 300, 10, 10)
        self.assertTrue(np.isnan(t.nodes(300, 300, 10, 10, fill=np.nan)).all())
        s = t.sample([20.5], [30.5])                                         # exactly on a pixel centre (node 20.5 -> pixel 20)
        self.assertAlmostEqual(float(s[0]), 20 * 2.0 + 30 * 0.5 - 100.0, 2)
        self.assertEqual(t.count_present(), 3)

    def test_derived_tiles_average_the_children(self):
        d = os.path.join(self.tmp, "terrarium_z3")
        os.makedirs(d)
        rng = np.random.default_rng(8)
        kids = {}
        for dy in (0, 1):
            for dx in (0, 1):
                kids[(dx, dy)] = np.round(rng.uniform(-50, 900, (256, 256)) * 4) / 4
                Image.fromarray(encode_terrarium(kids[(dx, dy)])).save(os.path.join(d, "3_%d_%d.png" % (2 * 1 + dx, 2 * 0 + dy)))
        win = earth_proj.Window(2, 0, 0, 2, 1024.0, 0.0, 0.0, "t")
        shutil.rmtree(os.path.join(self.tmp, "terrarium_z2"))
        t = earth_data.TerrariumTiles(win, self.tmp)
        self.assertIsNotNone(t.derive_dir)
        a = t.read(1, 0)
        big = np.block([[kids[(0, 0)], kids[(1, 0)]], [kids[(0, 1)], kids[(1, 1)]]])
        ref = 0.25 * (big[0::2, 0::2] + big[0::2, 1::2] + big[1::2, 0::2] + big[1::2, 1::2])
        self.assertLess(float(np.abs(a - ref).max()), 0.01)
        self.assertTrue(t.have(1, 0))
        self.assertFalse(t.have(0, 0))

    def test_terrarium_encoding(self):
        a = encode_terrarium(np.array([[0.0, -1.0, 8848.0, -11000.0]]))
        self.assertEqual(tuple(a[0, 0]), (128, 0, 0))
        dec = a[..., 0].astype(np.float32) * 256 + a[..., 1] + a[..., 2] / 256.0 - 32768
        self.assertTrue(np.allclose(dec, [[0, -1, 8848, -11000]], atol=0.01))


class SyntheticWorld(unittest.TestCase):
    """Two LOD 12 cells (8192 m): a cone island across the seam, a below-sea-level polder, a river on a plain, a tiny island, a lake."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.win = W = earth_proj.Window(4, 0, 0, 16, 8192.0, 0.0, 0.0, "synthetic")
        d = os.path.join(cls.tmp, "terrarium_z4")
        os.makedirs(d)
        yy, xx = np.mgrid[0:256, 0:256]
        for ty in range(16):
            for tx in range(16):
                X, Y = tx * 256 + xx, ty * 256 + yy                               # window pixel = node coordinate
                inland = (X > 600) & (X < 3300) & (Y > 600) & (Y < 3300)
                r = np.hypot(X - 2048, Y - 2048)
                h = np.where(inland, 6.0 + 2600.0 * np.clip(1 - r / 600.0, 0, None), -300.0)
                h = np.where((X > 2700) & (X < 3000) & (Y > 1700) & (Y < 1950), -3.0, h)       # polder inside the land polygon
                h = np.where((X > 3600) & (X < 4200) & (Y > 1500) & (Y < 2000), 0.0, h)        # sea tile without bathymetry (exactly 0 m)
                Image.fromarray(encode_terrarium(h)).save(os.path.join(d, "4_%d_%d.png" % (tx, ty)))
        p = er.default_params(W)
        p.update({"detail_flat": 0.0, "detail_rough": 0.0, "smooth": None})     # exact plain-cap test; detail and the smoothed ground have their own tests
        p.update({"shore_adaptive": None, "shore_limit": None, "shelf_north": None})   # the water-colour options (below) have their own tests
        cls.p = p
        plan = er.Plan(W, p)
        ring = np.array([[600.0, 600.0], [3300.0, 600.0], [3300.0, 3300.0], [600.0, 3300.0], [600.0, 600.0]])
        plan.land = ev.PolySet([[ring]], [{}])
        lake = np.array([[1000.0, 1400.0], [1100.0, 1400.0], [1100.0, 1500.0], [1000.0, 1500.0], [1000.0, 1400.0]])
        plan.lakes = ev.PolySet([[lake]], [{"kind": 1}])
        plan.lake_kind = np.array([1], np.uint8)
        plan.lake_level = np.array([0.0], np.float32)
        plan.blobs = np.array([[4000.0, 1000.0, p["island_radius_m"] / 2.0]])
        plan.segs = np.array([[700.0, 1000.0, 900.0, 1000.0, 3.0, 4.0, -2.0]])
        cls.plan = plan
        cls.out = os.path.join(cls.tmp, "out")
        tiles = earth_data.TerrariumTiles(W, cls.tmp)
        cls.sides = [er.build_cell(W, plan, tiles, cx, 0, cls.out, force=True) for cx in (0, 1)]
        cls.a = np.load(os.path.join(cls.out, "cells", "0_0.npy"))
        cls.b = np.load(os.path.join(cls.out, "cells", "1_0.npy"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_shape_and_seam(self):
        self.assertEqual(self.a.shape, (2049, 2049))
        self.assertEqual(self.a.dtype, np.float32)
        self.assertTrue(np.isfinite(self.a).all() and np.isfinite(self.b).all())
        self.assertTrue(np.array_equal(self.a[:, -1], self.b[:, 0]))             # the shared border column is bit-identical

    def test_sea_and_land(self):
        W = self.win
        sea_col = self.a[1500:1700, 100]                                         # node column 100: outside the land polygon
        self.assertTrue((sea_col < 0).all())
        self.assertLess(float(self.a[:, 0].max()), 0.0)
        self.assertGreater(float(self.a[2048, 2040]), 20.0)                        # the cone's foot is high ground
        self.assertGreater(float(self.a[1024, 1024]), 0.5)                         # plain: dry
        full = np.concatenate([self.a[:, :-1], self.b], 1)                         # nodes 0..4096 of rows 0..2048
        inland = full[1600:2040, 700:3200]                                        # rows below the river and the lake, above the polder
        self.assertGreater(float(inland.min()), 0.5)                              # no dry land below +0.5 m

    def test_no_bathymetry_sea_is_not_lifted_to_land(self):
        full = np.concatenate([self.a[:, :-1], self.b], 1)
        hole = full[1550:1950, 3650:4090]
        self.assertLess(float(hole.max()), -0.1)                                    # wet everywhere: a flat 0 m source would become +0.55 m after the shore step
        self.assertLess(float(np.median(hole)), -1.0)                               # and deep in the interior
        self.assertGreater(float(hole.min()), -250.0)

    def test_slope_cap(self):
        full = np.concatenate([self.a[:, :-1], self.b], 1).astype(np.float64)
        gy, gx = np.gradient(full, 2.0)
        slope = np.hypot(gx, gy)
        high = full > 12.0                                                         # above the shore taper
        self.assertGreater(full.max(), 50.0)
        self.assertLess(float(slope[high].max()), math.tan(math.radians(35)) * 1.045)

    def test_dry_clamp_polder(self):
        full = np.concatenate([self.a[:, :-1], self.b], 1)
        polder = full[1720:1930, 2720:2980]                                        # land 3 m below sea level in the DEM
        self.assertGreater(float(polder.min()), 0.5)                              # clamped to +0.6 m (+ the shore step), not flooded
        self.assertLess(float(polder.max()), 3.0)
        z = np.load(os.path.join(self.out, "cells", "1_0.coarse.npz"))
        self.assertGreater(int(z["dep_n"].sum()), 200 * 100)                      # and counted for the `depression` mark
        self.assertLess(float(z["dep_min"].min()), -2.0)

    def test_river_island_lake(self):
        full = np.concatenate([self.a[:, :-1], self.b], 1)
        self.assertLess(float(full[1000, 800]), 0.0)                                # the channel centre is below sea level
        self.assertGreater(float(full[1000 - 12, 800]), 0.5)                         # the bank beside it is dry
        self.assertGreater(float(full[1000, 4000]), 0.5)                            # the tiny island's blob is land
        self.assertLess(float(full[1450, 1050]), -0.3)                              # the basin lake is a hollow
        self.assertGreater(float(full[1450, 1000 - 12]), 0.5)

    def test_stitch_makes_the_seam_exact(self):
        f0 = os.path.join(self.out, "cells", "0_0.npy")
        a = np.load(f0, mmap_mode="r+")
        a[100:200, -1] += 0.001                                                  # spoil 100 nodes of the shared column
        a.flush()
        del a
        changed = er.stitch(self.out, self.win)
        self.assertGreaterEqual(changed, 100)
        self.assertTrue(np.array_equal(np.load(f0)[:, -1], np.load(os.path.join(self.out, "cells", "1_0.npy"))[:, 0]))
        self.assertEqual(er.stitch(self.out, self.win), 0)                       # idempotent

    def test_sidecars(self):
        for s in self.sides:
            self.assertEqual(s["stats"]["dry_below_0.5"], 0)
            self.assertTrue(s["shore_applied"])
            self.assertIn("total", s["timings"])
        self.assertGreater(self.sides[0]["stats"]["channel_px"], 100)


def build_cone_world(tmp, smooth):
    """Two cells (8,192 m): a 2,600 m cone across the seam with a narrow ravine on its flank, sea round it. Detail off: exact comparisons."""
    W = earth_proj.Window(4, 0, 0, 16, 8192.0, 0.0, 0.0, "cone")
    d = os.path.join(tmp, "terrarium_z4")
    os.makedirs(d, exist_ok=True)
    yy, xx = np.mgrid[0:256, 0:256]
    for ty in range(16):
        for tx in range(16):
            X, Y = tx * 256 + xx, ty * 256 + yy
            inland = (X > 600) & (X < 3300) & (Y > 600) & (Y < 3300)
            r = np.hypot(X - 2048, Y - 2048)
            h = np.where(inland, 6.0 + 2600.0 * np.clip(1 - r / 600.0, 0, None), -300.0)
            h = np.where(inland & (np.abs(Y - 1800) < 6) & (r < 560), h - 500.0, h)       # a ravine 12 px wide (24 m game) on the north flank
            Image.fromarray(encode_terrarium(h)).save(os.path.join(d, "4_%d_%d.png" % (tx, ty)))
    p = er.default_params(W)
    p.update({"detail_flat": 0.0, "detail_rough": 0.0, "shore_adaptive": None, "shore_limit": None, "shelf_north": None})
    p["smooth"] = smooth                                                      # None = the plain cap (the default is the smoothed ground)
    plan = er.Plan(W, p)
    ring = np.array([[600.0, 600.0], [3300.0, 600.0], [3300.0, 3300.0], [600.0, 3300.0], [600.0, 600.0]])
    plan.land = ev.PolySet([[ring]], [{}])
    plan.lakes = ev.PolySet([], [])
    plan.lakes.attr = []
    out = os.path.join(tmp, "out_smooth" if smooth else "out_plain")
    tiles = earth_data.TerrariumTiles(W, tmp)
    for cx in (0, 1):
        er.build_cell(W, plan, tiles, cx, 0, out, force=True)
    return np.concatenate([np.load(os.path.join(out, "cells", "0_0.npy"))[:, :-1], np.load(os.path.join(out, "cells", "1_0.npy"))], 1)


class CoastWithoutBathymetry(unittest.TestCase):
    """Sea that the source holds at exactly 0 m (no bathymetry) used to stay at 0 m for the 30-48 m band between the coast dip and the fill: the shore step
    lifted it to dry land (+0.55 m) with a moat (-1.0 m) between it and the coast. `sea_fill_ramp` deepens it smoothly from the coast."""

    def profile(self, ramp):
        p = er.default_params(W65)
        p["depthfix"] = None
        p["sea_fill_ramp"] = ramp
        n = 140
        hr = np.zeros((20, n), np.float32)                      # real heights: land (+30 m) on the left 40 nodes, then sea at exactly 0 m
        hr[:, :40] = 30.0
        sea = np.zeros(hr.shape, bool)
        sea[:, 40:] = True
        S = er.sea_floor(hr, sea, p, W65, 0)
        row = np.where(sea[10], S[10], 0.0)[40:]
        return row, er.shore(row.copy(), *p["shore"])

    def test_the_old_fill_leaves_a_dry_plateau_beside_the_coast(self):
        row, sh = self.profile(False)
        self.assertGreater(int((sh > 0.3).sum()), 5)                     # a strip of sea nodes that the shore step lifts to land

    def test_the_ramp_keeps_every_sea_node_wet_and_deepens_seaward(self):
        row, sh = self.profile(True)
        self.assertTrue((sh < -0.5).all())                               # no dry strip, no node near the waterline
        self.assertTrue((np.diff(sh[3:]) <= 1e-4).all())                 # from 3 nodes out the shore-stepped floor only deepens seaward (no moat, no plateau)
        old, _ = self.profile(False)
        self.assertTrue(np.array_equal(row[40:], old[40:]))               # beyond the old fill start (48 m = 24 nodes) nothing changes... from node 25 on
        self.assertLess(float(row[10]), float(old[10]))                   # and it is deeper than the old 0 m band


class WaterColourOptions(unittest.TestCase):
    """earth-layer-fixes (water colour, beach terraces): shore_adaptive + waterline_limit at the shore step, deeper sea-level rivers, a deeper northern shelf."""

    def test_defaults(self):
        p = er.default_params(W65)
        self.assertEqual(p["shore_adaptive"], [0.12, 0.45])
        self.assertEqual(p["shore_limit"], 1.3)
        self.assertEqual(p["shore_limit_sweeps"], 40)
        self.assertLess(p["shore_limit_sweeps"], p["block_margin"])                       # the limit's dependency radius stays inside the cell margin: cells agree
        self.assertEqual(p["river_depth"], [0.2, 3.5, 6.0])
        self.assertEqual(p["river_ramp"], [10.0, 20.0])
        self.assertEqual(p["shelf_north"]["lat0"], 43.0)

    def test_the_northern_shelf_is_deeper_only_in_the_north(self):
        p = er.default_params(W65)
        p["depthfix"] = None
        hr = np.full((20, 60), -10.0, np.float32)                       # 10 m real of water everywhere, a coast far away on the west side
        sea = np.ones(hr.shape, bool)
        sea[:, :2] = False
        j40 = int(W65.lonlat_to_node(10.0, 40.0)[1])
        j60 = int(W65.lonlat_to_node(10.0, 60.0)[1])
        j47 = int(W65.lonlat_to_node(10.0, 47.0)[1])
        flat = dict(p, shelf_north=None)
        S_flat = er.sea_floor(hr, sea, flat, W65, 0, None, j60)
        S40 = er.sea_floor(hr, sea, p, W65, 0, None, j40)
        S47 = er.sea_floor(hr, sea, p, W65, 0, None, j47)
        S60 = er.sea_floor(hr, sea, p, W65, 0, None, j60)
        self.assertTrue(np.array_equal(S40[sea], er.sea_floor(hr, sea, flat, W65, 0, None, j40)[sea]))          # 43 N and south: unchanged (Mediterranean)
        mid = (slice(5, 15), slice(30, 40))
        ratio60 = float(S60[mid].mean() / S_flat[mid].mean())
        ratio47 = float(S47[mid].mean() / S_flat[mid].mean())
        self.assertGreater(ratio60, 1.8)                                 # about 2.2 x at the near-zero end of the shelf, a bit less at 10 m real
        self.assertLess(ratio60, 2.3)
        self.assertGreater(ratio47, 1.15)
        self.assertLess(ratio47, ratio60)
        deep = np.full((20, 60), -3000.0, np.float32)
        d60 = er.sea_floor(deep, sea, p, W65, 0, None, j60)
        d_flat = er.sea_floor(deep, sea, flat, W65, 0, None, j60)
        self.assertEqual(float(np.abs(d60[sea] - d_flat[sea]).max()), 0.0)            # the open ocean is not touched at all (the extra fades out by 14 m game depth)
        # monotone: a deeper source is never shallower
        hr2 = np.tile(np.linspace(-1.0, -400.0, 60, dtype=np.float32), (20, 1))
        S = er.sea_floor(hr2, sea, p, W65, 0, None, j60)
        self.assertTrue((np.diff(S[10, 4:]) <= 1e-4).all())
        hr3 = np.tile(np.linspace(-1.0, -150.0, 60, dtype=np.float32), (20, 1))          # 1 .. 150 m real: through the whole fade
        S3 = er.sea_floor(hr3, sea, p, W65, 0, None, j60)
        self.assertTrue((np.diff(S3[10, 4:]) <= 1e-4).all())

    def test_shore_fix_shrinks_the_waterline_step_on_a_steep_coast(self):
        p = er.default_params(W65)
        k = np.arange(-60, 60, dtype=np.float32)
        steep = np.tile(np.where(k > 0, k * 1.2, k * 0.35), (12, 1)).astype(np.float32)        # land 1.2 m per node, sea 0.35 m per node
        gentle = np.tile((k * 0.05).astype(np.float32), (12, 1))
        for a, same in ((gentle, True), (steep, False)):
            plain = er.shore(a.copy(), *p["shore"])
            ad = terrain_coast.shore_adaptive(a, *p["shore"], px_m=2.0, g0=0.12, g1=0.45)
            self.assertEqual(bool(np.allclose(plain, ad, atol=1e-5)), same)
        plain = er.shore(steep.copy(), *p["shore"])
        fixed = terrain_coast.waterline_limit(terrain_coast.shore_adaptive(steep, *p["shore"], px_m=2.0, g0=0.12, g1=0.45), 1.3, 4.0, p["shore_limit_sweeps"])
        self.assertLess(float(np.abs(np.diff(fixed[6])).max()), float(np.abs(np.diff(plain[6])).max()))
        self.assertLess(float(np.abs(np.diff(fixed[6][50:70])).max()), 1.35)          # the step between neighbours at the waterline

    def test_rivers_are_deeper_with_a_gentler_bank(self):
        import types
        p = er.default_params(W65)
        feat = {"properties": {"scalerank": 4, "name": "Test"}, "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 0]]}}
        k, lo, hi = p["river_depth"]
        w4 = float(p["river_width"]["4"])
        self.assertEqual(float(np.clip(k * w4, lo, hi)), 4.4)               # rank 4: 22 m wide: 4.4 m
        rl, rh = p["river_ramp"]
        self.assertAlmostEqual(float(np.clip(2.5 * (4.4 + 3.0), rl, rh)), 18.5)
        self.assertEqual(float(np.clip(k * float(p["river_width"]["12"]), lo, hi)), 3.5)       # the narrowest rivers: 3.5 m


class SmoothedGround(unittest.TestCase):
    """The smoothed-ground variant (params `smooth`) against the plain cap on the same synthetic world."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.cur = build_cone_world(cls.tmp, None)
        cls.smo = build_cone_world(cls.tmp, {"W_m": 100.0, "k": 0.5, "wall_deg": 50.0, "blur": 0.5})

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_sea_and_coast_unchanged_and_never_lower(self):
        self.assertTrue(np.array_equal(self.cur < 0, self.smo < 0))                # the water is exactly where it was
        self.assertGreaterEqual(float((self.smo - self.cur).min()), -1e-4)           # never lower than the plain cap
        sea = self.cur < 0
        self.assertTrue(np.array_equal(self.cur[sea], self.smo[sea]))              # sea floor untouched
        self.assertGreater(float(self.smo[self.smo > 0].min()), 0.5)                # still no dry land below +0.5 m

    def test_ridges_get_higher_and_the_ravine_survives(self):
        self.assertGreater(float((self.smo - self.cur).max()), 5.0)                  # the flank beside the ravine stands higher (the plain cap pulls it down to the floor)
        col = self.smo[:, 2048].astype(np.float64)                                 # across the ravine at the cone's axis (row 1800)
        self.assertLess(col[1800], col[[1792, 1808]].min() - 3.0)                  # the ravine (12 nodes wide, narrower than the 50-node fill) is still a valley

    def test_slopes_stay_within_cap_plus_wall(self):
        g = np.gradient(self.smo.astype(np.float64), 2.0)
        slope = np.hypot(g[0], g[1])
        high = self.smo > 12.0
        self.assertLess(float(slope[high].max()), math.tan(math.radians(35)) + math.tan(math.radians(50)) + 0.1)


if __name__ == "__main__":
    unittest.main()
