"""Tests for earth_depthfix (sea-floor repair) on synthetic seas. Run: python -E -P -m unittest discover -s tools/re -p "test_earth_depthfix.py"."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earth_depthfix as df  # noqa: E402
import earth_proj  # noqa: E402
import earth_relief as er  # noqa: E402
import earth_vec as ev  # noqa: E402

P = er.default_params(earth_proj.PROFILES["europe65"])


def pixel_sea(h, w, seed=3):
    """A smooth, float-valued deep sea (a bowl with noise) of h x w pixels, heights in metres."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w]
    base = -300.0 - 400.0 * np.exp(-(((x - w / 2) / (w / 3)) ** 2 + ((y - h / 2) / (h / 3)) ** 2))
    noise = ev.box_mean(rng.normal(0, 6.0, (h, w)), 9)
    return (base + noise).astype(np.float32)


def nodes_of(px):
    """Node data (2 x 2 pixel means) as the pipeline reads it."""
    return (0.25 * (px[:-1, :-1] + px[:-1, 1:] + px[1:, :-1] + px[1:, 1:])).astype(np.float32)


class Detection(unittest.TestCase):
    def test_flat_integer_only_flags_whole_metres(self):
        a = pixel_sea(80, 80)
        a[10:40, 10:40] = -50.0                       # a fill value
        a[50:75, 50:75] = -50.5                       # flat but not a whole number: a measurement
        f = df.flat_integer(a)
        self.assertTrue(f[15:35, 15:35].all())
        self.assertFalse(f[55:70, 55:70].any())
        self.assertFalse(f[0:8, :].any())

    def test_plateau_needs_density_and_size(self):
        a = pixel_sea(200, 200)
        a[20:120, 20:120] = 0.0
        a[150:154, 150:154] = -10.0                   # a 4 x 4 patch is not a plateau
        sea = np.ones(a.shape, bool)
        pl = df.plateau_mask(a, sea, df.params(None))
        self.assertTrue(pl[30:110, 30:110].all())
        self.assertFalse(pl[150:154, 150:154].any())
        self.assertFalse(pl[170:, 170:].any())

    def test_step_lines_find_straight_pixel_steps_not_slopes(self):
        px = pixel_sea(400, 400)
        px[:, 200:] -= 60.0                           # a straight step along column 200 over all 400 rows
        px[100:130, 340:380] += 80.0                   # a short step (a 30 x 40 patch) elsewhere: not a lattice line
        n = nodes_of(px)
        st = df.step_lines(n, np.ones(n.shape, bool), df.params(None))
        cols = np.flatnonzero(st.sum(0) > 300)
        self.assertEqual(list(cols), [199])                     # the step between pixels 199 and 200 sits on node 199
        self.assertFalse(st[100:130, 340:380].any())
        ramp = np.tile(np.linspace(0, -2000.0, 400, dtype=np.float32), (400, 1))      # a 5 m per pixel continental slope
        self.assertFalse(df.step_lines(nodes_of(ramp), np.ones((399, 399), bool), df.params(None)).any())


class Fill(unittest.TestCase):
    def test_pull_push_keeps_data_and_fills_between(self):
        v = np.zeros((200, 200), np.float32)
        w = np.zeros((200, 200), np.float32)
        v[:, :40], w[:, :40] = -100.0, 1.0
        v[:, 160:], w[:, 160:] = -500.0, 1.0
        F = df.pull_push(v, w, 6)
        self.assertTrue(np.array_equal(F[:, :40], v[:, :40]))
        self.assertTrue(np.array_equal(F[:, 160:], v[:, 160:]))
        mid = F[100, 40:160]
        self.assertTrue((mid <= -99.9).all() and (mid >= -500.1).all())
        self.assertTrue((np.diff(mid) <= 1e-3).all())                 # monotone from -100 to -500
        self.assertLess(float(np.abs(np.diff(mid)).max()), 12.0)      # smooth, no step

    def test_fallback_only_where_there_is_no_data(self):
        v, w = np.full((64, 64), -7.0, np.float32), np.zeros((64, 64), np.float32)
        self.assertTrue(np.allclose(df.pull_push(v, w, 4, np.full((64, 64), -33.0)), -33.0))
        w[:] = 1.0
        self.assertTrue(np.allclose(df.pull_push(v, w, 4, np.full((64, 64), -33.0)), -7.0))


class Repair(unittest.TestCase):
    def setUp(self):
        h, w = 700, 900
        px = pixel_sea(h + 1, w + 1)
        px[:, 450:] = 0.0                              # a no-data tile (exact zero) right of column 450: a 300+ m cliff against the measured left
        self.hr = nodes_of(px)
        self.land = np.zeros(self.hr.shape, bool)
        self.land[:12, :] = True                       # a coast along the top
        self.sea = ~self.land
        self.dl = ev.distance_to(self.land, 2.0, limit=156.0)

    def test_repair_is_sea_only_rim_safe_and_smooth(self):
        hs, info = df.fix(self.hr, self.sea, self.dl, P)
        before = np.minimum(self.hr, 0.0)
        self.assertGreater(info["plateau"], 100000)
        self.assertTrue(np.array_equal(hs[self.land], before[self.land]))                   # land untouched
        rim = self.sea & (self.dl <= 48.0)
        self.assertTrue(np.array_equal(hs[rim], before[rim]))                                # the shallows keep their values
        self.assertLess(float(hs.max()), 1e-6)                                               # never above sea level
        row = hs[300, 400:520]
        self.assertLess(float(np.abs(np.diff(row)).max()), 8.0)                              # the 300 m cliff at column 450 is gone
        self.assertLess(float(df.step_lines(hs, self.sea, df.params(None)).sum()), 10)               # no straight step of 3 m or more is left (the 2 m rim floor is by design)

    def test_gentle_terraces_are_left_alone(self):
        # a gentle slope quantised to whole 10 m with edges at 35 degrees (the Pechora / Dutch shelves): flat integer plateaus, no straight
        # step line, no cliff: real data at a coarse resolution, so nothing is repaired even though the plateaus are flagged as such
        yy, xx = np.mgrid[0:601, 0:601]
        slope = -60.0 - 0.12 * (xx * np.cos(np.radians(35)) + yy * np.sin(np.radians(35)))
        hr = nodes_of((np.round(slope / 10.0) * 10.0).astype(np.float32))
        sea = np.ones(hr.shape, bool)
        dl = np.full(hr.shape, 156.0, np.float32)
        self.assertGreater(int(df.plateau_mask(hr, sea, df.params(None)).sum()), 50000)
        hs, info = df.fix(hr, sea, dl, P)
        self.assertEqual(info["unreliable"], 0)
        self.assertTrue(np.array_equal(hs, np.minimum(hr, 0.0)))

    def test_no_defect_no_change_and_idempotent(self):
        clean = nodes_of(pixel_sea(401, 401))
        sea = np.ones(clean.shape, bool)
        dl = np.full(clean.shape, 156.0, np.float32)
        hs, info = df.fix(clean, sea, dl, P)
        self.assertEqual(info["unreliable"], 0)
        self.assertTrue(np.array_equal(hs, np.minimum(clean, 0.0)))
        once, _ = df.fix(self.hr, self.sea, self.dl, P)
        twice, info2 = df.fix(once, self.sea, self.dl, P)
        self.assertLess(info2["unreliable"], 20000)                                          # what is left is the protected rim and kept terraces

    def test_repair_stays_within_seed_reach(self):
        # the 300 m cliff at column 450 seeds the repair; a plateau node farther than seed_reach_px from every seed is not touched, so a cell never
        # depends on a step line beyond its apron (a neighbouring cell that cannot see that line would otherwise disagree)
        hs, _ = df.fix(self.hr, self.sea, self.dl, P, {"seed_reach_px": 100})
        before = np.minimum(self.hr, 0.0)
        far = (slice(100, 690), slice(600, 899))                                    # more than 100 nodes right of the cliff
        near = (slice(100, 690), slice(455, 520))
        self.assertTrue(np.array_equal(hs[far], before[far]))
        self.assertGreater(float(np.abs(hs[near] - before[near]).max()), 50.0)

    def test_reach_follows_the_apron(self):
        q = df.params(None)
        self.assertEqual(df.reach(937, q), (8, 400))                                # europe65
        lv, d = df.reach(473, q)                                                    # europe32
        self.assertLessEqual(2 ** (lv + 1) + d + 24, 473)
        lv, d = df.reach(124, q)                                                    # a tiny test world: still consistent
        self.assertLessEqual(2 ** (lv + 1) + d + 24, 124)

    def test_surface_plateau_is_only_deepened(self):
        hs, _ = df.fix(self.hr, self.sea, self.dl, P)
        zero = (self.hr == 0.0) & self.sea & (self.dl > 48.0)
        self.assertTrue((hs[zero] <= 1e-6).all())                                            # the fill never rises above the water surface

    def test_same_values_whatever_the_block_origin(self):
        # two blocks 64 nodes apart (a multiple of the 32-node coarsest cell at levels 5) agree on their common core: cells share nothing else
        q = {"levels": 5}
        a, b = self.hr[:, :800], self.hr[:, 64:864]
        sa, sb = self.sea[:, :800], self.sea[:, 64:864]
        da, db = self.dl[:, :800], self.dl[:, 64:864]
        ha, _ = df.fix(a, sa, da, P, q)
        hb, _ = df.fix(b, sb, db, P, q)
        core = (slice(0, 700), slice(250, 560))
        self.assertTrue(np.array_equal(ha[core[0], 250 + 0:560], hb[core[0], 250 - 64:560 - 64]))


class InSeaFloor(unittest.TestCase):
    def test_sea_floor_uses_the_repair_only_when_asked(self):
        win = earth_proj.PROFILES["europe65"]
        h, w = 500, 600
        px = pixel_sea(h + 1, w + 1)
        px[:, 300:] = 0.0
        hr = nodes_of(px)
        sea = np.ones(hr.shape, bool)
        sea[:10] = False
        old = er.sea_floor(hr, sea, dict(P, depthfix=None), win, 0)
        info = {}
        new = er.sea_floor(hr, sea, dict(P, depthfix=df.params(None)), win, 0, info)
        self.assertGreater(info["plateau"], 10000)
        self.assertTrue(np.array_equal(old[~sea], new[~sea]))                                # land stays BIG
        self.assertGreater(float(np.abs(np.diff(old[250, 280:330])).max()), float(np.abs(np.diff(new[250, 280:330])).max()))   # the step is smoother
        self.assertLess(float(new[sea].max()), 1.0)


if __name__ == "__main__":
    unittest.main()
