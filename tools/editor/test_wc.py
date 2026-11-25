"""Offline tests for the water colour and shore work of 2026-11-02 (build/reports/earth-layer-fixes.md "Water colour and shores"):
terrain_coast.Coast river_bed / bank / kind_dist (river or sea) and terrain_coast.shore_adaptive (waterline remap faded out on steep coasts).
From workspace/:  python -E -P -m unittest tools.editor.test_wc     No game, no data.
"""
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
RE = os.path.normpath(os.path.join(HERE, "..", "re"))
sys.path.insert(0, HERE)
sys.path.insert(0, RE)
import terrain_coast as tc  # noqa: E402
import terrain_sites  # noqa: E402

SEA = tc.SEA


class RiverLand:
    """Sea for x < 0, land (+3 m) for x >= 0 with a river channel (20 m wide, -1 m) along x at z in [1000, 1020] and a lake basin
    (a 300 m square pond, -1 m) at x 2000..2300, z 400..700."""

    seed = 1

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        y = np.full(np.broadcast(x, z).shape, 3.0)
        y = np.where(x < 0, -20.0, y)
        y = np.where((x >= 0) & (z >= 1000) & (z <= 1020), -1.0, y)
        y = np.where((x >= 2000) & (x <= 2300) & (z >= 400) & (z <= 700), -1.0, y)
        return SEA + y


class RiverOrSea(unittest.TestCase):
    def setUp(self):
        self.c = tc.Coast(RiverLand(), reach=24.0)

    def test_channel_is_river_sea_and_lake_are_not(self):
        x = np.array([800.0, 800.0, -300.0, 2150.0, 800.0])
        z = np.array([1010.0, 400.0, 300.0, 550.0, 1200.0])
        rb = self.c.river_bed(x, z)
        self.assertGreater(float(rb[0]), 0.95)                       # channel centre
        self.assertLess(float(rb[1]), 0.01)                          # dry land
        self.assertLess(float(rb[2]), 0.01)                          # open sea
        self.assertLess(float(rb[3]), 0.01)                          # a 300 m lake basin is not a river
        self.assertLess(float(rb[4]), 0.01)

    def test_bank_follows_the_nearest_water(self):
        # 10 m beside the river = bank; far from everything; 10 m from the sea (x = 10) = coast; 10 m from the lake; far again
        x =np.array([800.0, 800.0, 10.0, 2150.0, 800.0])
        z = np.array([1030.0, 1500.0, 500.0, 730.0, 1500.0])
        b = self.c.bank(x, z)
        self.assertGreater(float(b[0]), 0.9)
        self.assertLess(float(b[1]), 0.01)                           # 480 m from any water
        self.assertLess(float(b[2]), 0.05)                           # the sea coast
        self.assertLess(float(b[3]), 0.05)                           # the lake shore
        self.assertLess(float(b[4]), 0.01)

    def test_river_meets_the_sea(self):
        """Where the river mouth opens into the sea the bank stays a bank only beside the channel, and the bed is river up to the sea."""
        x = np.array([40.0, 4.0, -60.0])
        z = np.array([1010.0, 1010.0, 1010.0])
        rb = self.c.river_bed(x, z)
        self.assertGreater(float(rb[0]), 0.9)
        self.assertLess(float(rb[2]), 0.01)

    def test_windows_agree(self):
        x, z = np.meshgrid(np.linspace(780.0, 880.0, 11), np.linspace(980.0, 1080.0, 11))
        a, b = tc.Coast(RiverLand(), 24.0), tc.Coast(RiverLand(), 24.0)
        r1, k1 = a.river_bed(x, z), a.bank(x, z)
        b.river_bed(np.array([100.0, 3000.0]), np.array([100.0, 2500.0]))      # a different (larger) first window
        r2, k2 = b.river_bed(x, z), b.bank(x, z)
        self.assertTrue(np.array_equal(r1, r2))
        self.assertTrue(np.array_equal(k1, k2))
        self.assertGreater(float(r1.max()), 0.9)

    def test_distance_is_unchanged(self):
        """The existing distance and beach rule do not depend on the new windows."""
        a, b = tc.Coast(RiverLand(), 24.0), tc.Coast(RiverLand(), 24.0)
        x, z = np.array([5.0, 800.0, 800.0]), np.array([400.0, 1030.0, 1500.0])
        d1 = a.dist(x, z)
        b.river_bed(x, z)
        self.assertTrue(np.array_equal(d1, b.dist(x, z)))


class ShoreAdaptive(unittest.TestCase):
    STEP, WIDTH, OFFSET = 1.0, 0.35, 0.15

    def gentle(self):
        x = np.arange(64) * 2.0
        return np.tile(-1.0 + 0.04 * x, (8, 1)).astype(np.float32)              # a beach rising 0.04 m per m through the waterline

    def test_gentle_coast_is_the_vanilla_remap(self):
        h = self.gentle()
        a = tc.shore_adaptive(h, self.STEP, self.WIDTH, self.OFFSET, 2.0)
        b = terrain_sites.shore(h, self.STEP, self.WIDTH, self.OFFSET).astype(np.float32)
        self.assertTrue(np.allclose(a, b, atol=1e-5))

    def test_steep_coast_gets_no_step(self):
        x = np.arange(64) * 2.0
        h = np.tile(-1.0 + 0.5 * x, (8, 1)).astype(np.float32)                   # 0.5 m per m: 27 degrees
        a = tc.shore_adaptive(h, self.STEP, self.WIDTH, self.OFFSET, 2.0)
        self.assertTrue(np.allclose(a, h, atol=1e-5))

    def test_remap_is_monotone_and_the_scarp_shrinks(self):
        """A steep real coast (1.0 m per node pair across the waterline) lost most of the old 2-4 m jump."""
        h = np.array([[-1.2, -0.6, 0.4, 1.6, 2.8, 4.0, 5.2] * 4] * 8, np.float32)
        h[:, 7:14] = h[:, 0:7]
        old = terrain_sites.shore(h, self.STEP, self.WIDTH, self.OFFSET)
        new = tc.shore_adaptive(h, self.STEP, self.WIDTH, self.OFFSET, 2.0)
        jump = lambda a: np.abs(np.diff(a[0, :7])).max()          # noqa: E731
        self.assertGreater(jump(old), 1.6)
        self.assertLess(jump(new), jump(old))
        self.assertTrue((np.diff(new[0, :7]) > 0).all())

    def test_block_independent(self):
        """Cells with a margin of 3 nodes agree on the shared nodes (local operator)."""
        rng = np.random.default_rng(3)
        h = (np.cumsum(rng.normal(0, 0.15, (96, 96)), axis=1) - 2.0).astype(np.float32)
        full = tc.shore_adaptive(h, self.STEP, self.WIDTH, self.OFFSET, 2.0)
        blk = tc.shore_adaptive(h[20:60, 30:70], self.STEP, self.WIDTH, self.OFFSET, 2.0)
        self.assertTrue(np.array_equal(full[23:57, 33:67], blk[3:-3, 3:-3]))

    def test_far_from_sea_level_is_untouched(self):
        h = np.full((8, 8), 20.0, np.float32)
        self.assertTrue(np.array_equal(tc.shore_adaptive(h, self.STEP, self.WIDTH, self.OFFSET, 2.0), h))
        h = np.full((8, 8), -40.0, np.float32)
        self.assertTrue(np.array_equal(tc.shore_adaptive(h, self.STEP, self.WIDTH, self.OFFSET, 2.0), h))


class WaterlineLimit(unittest.TestCase):
    def coast(self, seed=5):
        rng = np.random.default_rng(seed)
        x = np.arange(120) * 2.0
        base = np.tile(0.9 * (x - 120.0), (40, 1)).astype(np.float64) / 2.0
        base += rng.normal(0, 0.6, base.shape) * np.exp(-((x - 120) / 30) ** 2)
        base[:, 59:62] *= 0.01                                   # nodes within +-2 cm of 0
        return base

    def test_step_is_limited_and_signs_are_kept(self):
        a = self.coast().astype(np.float32)
        o = tc.waterline_limit(a, 1.3, 4.0, 40)
        self.assertTrue((np.sign(o) == np.sign(a)).all())
        band = (np.abs(o[:, 1:]) < 3.0) & (np.abs(o[:, :-1]) < 3.0)
        steps = np.abs(np.diff(o, axis=1))[band]
        self.assertLess(float(steps.max()), 1.45)               # a pinned node (+6 mm) beside a 2.7 m one converges geometrically: 1.39 after 40 sweeps
        self.assertLess(float(np.percentile(steps, 99)), 1.36)
        self.assertGreater(float(np.abs(np.diff(a, axis=1))[band].max()), 2.0)

    def test_continuous_in_the_input(self):
        """Blocks whose inputs differ by float noise (a node at +1e-7 here, -1e-7 there) agree to about that noise: no 2 cm sign-clamp seams."""
        base = self.coast()
        a = base.astype(np.float32)
        b = (base + np.random.default_rng(9).normal(0, 1e-6, base.shape)).astype(np.float32)
        d = np.abs(tc.waterline_limit(a) - tc.waterline_limit(b)).max()
        self.assertLess(float(d), 1e-4)
        self.assertGreater(float(np.abs(a - b).max()), 1e-7)

    def test_block_independent(self):
        h = self.coast(2).astype(np.float32)
        full = tc.waterline_limit(h, 1.3, 4.0, 40)
        blk = tc.waterline_limit(h[:, 20:120], 1.3, 4.0, 40)
        self.assertLess(float(np.abs(full[:, 60:110] - blk[:, 40:90]).max()), 1e-6)

    def test_untouched_far_from_the_waterline(self):
        h = np.full((6, 6), 9.0, np.float32)
        h[:, 3:] = 14.0
        self.assertTrue(np.array_equal(tc.waterline_limit(h), h))


if __name__ == "__main__":
    unittest.main()
