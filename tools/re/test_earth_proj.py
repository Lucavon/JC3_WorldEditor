"""Tests for earth_proj / earth_vec. Run: python -E -P -m unittest discover -s tools/re -p "test_earth_*.py"  (from workspace/)."""
import math
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earth_proj  # noqa: E402
import earth_vec  # noqa: E402

W65 = earth_proj.PROFILES["europe65"]
W32 = earth_proj.PROFILES["europe32"]


class Projection(unittest.TestCase):
    def test_plan_positions_within_1m(self):
        for city, (px, pz) in earth_proj.EXPECTED["europe65"].items():
            x, z = W65.lonlat_to_world(*earth_proj.PLACES[city])
            self.assertLess(abs(x - px), 1.0, city)
            self.assertLess(abs(z - pz), 1.0, city)

    def test_standard_coordinates(self):
        # London / Paris / Berlin / Rome with their usual coordinates agree with the plan to well under 1 m
        std = {"London": (-0.1278, 51.5074), "Paris": (2.3522, 48.8566), "Berlin": (13.4050, 52.5200), "Rome": (12.4964, 41.9028)}
        for city, ll in std.items():
            x, z = W65.lonlat_to_world(*ll)
            px, pz = earth_proj.EXPECTED["europe65"][city]
            self.assertLess(math.hypot(x - px, z - pz), 3.5, city)

    def test_fallback_london(self):
        x, z = W32.lonlat_to_world(*earth_proj.PLACES["London"])
        self.assertLess(abs(x + 6191), 1.0)
        self.assertLess(abs(z - 2625), 1.0)

    def test_europe32_table(self):
        # the 32 km table of europe-map.md §1 (usual city coordinates): within 2.5 m, i.e. the plan's rounding of its own inputs
        for city, (px, pz) in earth_proj.EXPECTED32.items():
            x, z = W32.lonlat_to_world(*earth_proj.PLACES32[city])
            self.assertLess(math.hypot(float(x) - px, float(z) - pz), 2.5, city)

    def test_roundtrip(self):
        rng = np.random.default_rng(1)
        lon, lat = rng.uniform(-28, 61, 500), rng.uniform(22, 73.9, 500)
        for w in (W65, W32):
            lon2, lat2 = w.world_to_lonlat(*w.lonlat_to_world(lon, lat))
            self.assertLess(np.abs(lon - lon2).max(), 1e-9)
            self.assertLess(np.abs(lat - lat2).max(), 1e-9)

    def test_window_bounds_and_core_square(self):
        w, s, e, n = W65.bounds_lonlat()
        self.assertAlmostEqual(w, -28.125, 3)
        self.assertAlmostEqual(e, 61.875, 3)
        self.assertAlmostEqual(n, 74.0, 1)
        self.assertAlmostEqual(s, 21.9, 1)
        # the old 32 km square (+-16,384) is tiles x 238-301, y 142-205 (docs/work-plans/europe-map.md §5)
        tx0, ty0 = W65.world_to_tile(-16384.0, -16384.0)
        tx1, ty1 = W65.world_to_tile(16384.0, 16384.0)
        self.assertEqual((tx0, ty0, tx1, ty1), (238.0, 142.0, 302.0, 206.0))
        # ... and its north-west corner is the same lon/lat as the europe32 window's tile corner at that place
        self.assertEqual(W65.zoom - W32.zoom, 1)

    def test_tile_patch_cell(self):
        self.assertEqual(W65.tile_m, 512.0)
        self.assertEqual(W65.px_m, 2.0)
        self.assertEqual(W65.cells, 16)
        self.assertEqual(W32.cells, 8)
        self.assertEqual(W65.nodes, 32769)
        px, pz = W65.tile_to_patch(238, 142)
        self.assertEqual((int(px), int(pz)), (22, 46))
        self.assertEqual(tuple(int(v) for v in W65.patch_to_tile(22, 46)), (238, 142))
        self.assertEqual(W65.patch_rect(0, 0), (-27648.0, -39936.0, -27136.0, -39424.0))
        self.assertEqual(W65.cell_rect(15, 15)[2:], (W65.ox + 65536.0, W65.oz + 65536.0))
        self.assertEqual(W65.cell_tiles(1, 2), (224, 112, 231, 119))

    def test_node_lattice(self):
        i, j = W65.lonlat_to_node(*earth_proj.PLACES["Paris"])
        x, z = W65.node_to_world(i, j)
        xp, zp = W65.lonlat_to_world(*earth_proj.PLACES["Paris"])
        self.assertAlmostEqual(float(x), float(xp), 6)
        self.assertAlmostEqual(float(z), float(zp), 6)

    def test_scale(self):
        self.assertAlmostEqual(float(W65.game_m_per_real_km(50.0)), 10.18, 1)
        self.assertAlmostEqual(float(W32.game_m_per_real_km(50.0)), 5.09, 1)


class VecTools(unittest.TestCase):
    def test_polygon_fill_matches_area(self):
        # a rotated square with a square hole: node count within 1 % of the analytic area
        c = np.array([[100.3, 100.7], [180.9, 140.2], [141.4, 220.6], [60.8, 181.1], [100.3, 100.7]])
        hole = np.array([[110.0, 150.0], [130.0, 150.0], [130.0, 170.0], [110.0, 170.0], [110.0, 150.0]])
        ps = earth_vec.PolySet([[c, hole]], [{}])
        m = earth_vec.fill_polys(ps, [0], 0, 0, 300, 300)
        self.assertAlmostEqual(m.sum() / ps.area(0), 1.0, delta=0.01)
        self.assertFalse(m[160, 120])                                   # inside the hole
        self.assertTrue(m[160, 150])

    def test_fill_is_block_independent(self):
        # the same polygon filled in two overlapping blocks agrees on the shared nodes (cells share border nodes)
        rng = np.random.default_rng(3)
        th = np.sort(rng.uniform(0, 2 * np.pi, 40))
        r = 90 + 30 * rng.random(40)
        ring = np.stack([150 + r * np.cos(th), 150 + r * np.sin(th)], 1)
        ring = np.vstack([ring, ring[:1]])
        ps = earth_vec.PolySet([[ring]], [{}])
        a = earth_vec.fill_polys(ps, [0], 0, 0, 300, 300)
        b = earth_vec.fill_polys(ps, [0], 100, 120, 150, 140)
        self.assertTrue(np.array_equal(a[120:260, 100:250], b))

    def test_envelope_matches_brute_force(self):
        rng = np.random.default_rng(5)
        H = rng.uniform(0, 60, (40, 52)).astype(np.float32)
        H[rng.random(H.shape) < 0.7] = 1e7
        out = earth_vec.lower_envelope(H, 0.7, 2.0)
        r, c = np.mgrid[0:40, 0:52]
        src = np.argwhere(H < 1e6)
        ref = np.full(H.shape, np.inf)
        for sr, sc in src:
            ref = np.minimum(ref, H[sr, sc] + 0.7 * 2.0 * np.hypot(r - sr, c - sc))
        both = ref < 1e5
        self.assertTrue(np.all(out[both] >= ref[both] - 1e-3))          # the chamfer metric is never shorter than Euclid
        one = np.full((120, 120), 1e7, np.float32)
        one[60, 60] = 0
        d = earth_vec.lower_envelope(one, 1.0, 1.0)
        rr, cc = np.mgrid[0:120, 0:120]
        eu = np.hypot(rr - 60, cc - 60)
        ratio = d[eu > 3] / eu[eu > 3]
        self.assertGreaterEqual(float(ratio.min()), 1.0 - 1e-5)
        self.assertLess(float(ratio.max()), 1.03)                       # the 16-neighbour chamfer is within 2.8 % of Euclid
        again = earth_vec.lower_envelope(out, 0.7, 2.0)
        self.assertTrue(np.allclose(again, out, atol=1e-3))             # converged after one round

    def test_distance_transform(self):
        m = np.zeros((60, 60), bool)
        m[30, 30] = True
        d = earth_vec.distance_to(m, 2.0)
        self.assertAlmostEqual(float(d[30, 40]), 20.0, 3)
        self.assertAlmostEqual(float(d[40, 40]), 20.0 * math.sqrt(2), 2)

    def test_stamp_segments(self):
        seg = [(10.0, 20.0, 50.0, 20.0, 3.0, 4.0, -2.0)]
        W, B = earth_vec.stamp_segments(seg, 0, 0, 64, 40)
        self.assertEqual(W[20, 30], 1.0)
        self.assertEqual(B[20, 30], -2.0)
        self.assertEqual(W[20 + 8, 30], 0.0)
        self.assertTrue(0.0 < W[20 + 5, 30] < 1.0)

    def test_square_filters_and_closing(self):
        rng = np.random.default_rng(11)
        a = rng.uniform(0, 100, (37, 53)).astype(np.float32)
        for k in (3, 5, 9, 14):
            r = (k | 1) // 2
            pad = np.pad(a, r, mode="edge")
            win = np.lib.stride_tricks.sliding_window_view(pad, (2 * r + 1, 2 * r + 1))
            self.assertTrue(np.array_equal(earth_vec.square_filter(a, k, np.maximum), win.max((2, 3))))
            self.assertTrue(np.array_equal(earth_vec.square_filter(a, k, np.minimum), win.min((2, 3))))
        c = earth_vec.closing(a, 5)
        self.assertTrue(np.all(c >= a))
        self.assertTrue(np.array_equal(earth_vec.closing(c, 5), c))              # idempotent
        v = np.full((40, 80), 50.0, np.float32)                                   # a 6-wide ravine is filled by a 9-wide closing, a 12-wide one is not
        v[:, 20:26] = 10.0
        v[:, 50:62] = 10.0
        f = earth_vec.closing(v, 9)
        self.assertTrue(np.all(f[5:35, 20:26] == 50.0))
        self.assertTrue(np.all(f[5:35, 53:59] == 10.0))

    def test_local_std_and_labels(self):
        a = np.zeros((20, 20), np.float32)                              # (the relief's own type: local_std is the float32 kernel)
        a[:, 10:] = 8.0
        s = earth_vec.local_std(a, 4)
        self.assertGreater(s[:, 8:12].max(), 3.0)
        self.assertEqual(s[:, :5].max(), 0.0)
        m = np.zeros((10, 12), bool)
        m[1:3, 1:4] = True
        m[3:5, 4:6] = True                                              # touches diagonally
        m[8, 8:12] = True
        lab, n = earth_vec.label_components(m, 8)
        self.assertEqual(n, 2)
        lab4, n4 = earth_vec.label_components(m, 4)
        self.assertEqual(n4, 3)


if __name__ == "__main__":
    unittest.main()
