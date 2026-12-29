"""The far forest (LOD 12 canopy, one height every 32 m) at a 3D sculpt: a bare tower does not pull the canopy at its foot up, a forest on the tower lies on it.
    python -m unittest tools.editor.test_far_forest"""
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "tools", "re"))

import terrain_gen as tg  # noqa: E402
import terrain_gen_check as tc  # noqa: E402

LAND, TOP, PIT = 1060.0, 1360.0, 1040.0


class Paint:
    """The canopy: everywhere on the land but on the tower, or on its top too."""

    def __init__(self, top):
        self.top = top

    def cover(self, c, x, z, h, slope, seed):
        on = np.hypot(x, z) < 40
        return np.where(on, 1.0 if self.top else 0.0, 1.0)


class Tower:
    """Flat land with a sculpted tower (radius 40 m) at 0, 0 and a pit at 200, 0."""
    seed = 1
    solid = property(lambda self: self)

    def __init__(self, top=False):
        self.paint = Paint(top)

    def covers(self, x, z):
        return (np.hypot(np.ravel(x), np.ravel(z)) < 40) | (np.hypot(np.ravel(x) - 200, np.ravel(z)) < 20)

    def base(self, x, z):
        return np.full(np.shape(x), LAND)

    def __call__(self, x, z):
        return np.where(np.hypot(x, z) < 40, TOP, np.where(np.hypot(np.asarray(x) - 200, z) < 20, PIT, LAND))


class FarForest(unittest.TestCase):
    def ground(self, H):
        c = np.arange(-256, 257, 8.0)
        x, z = np.meshgrid(c, c)
        return x, z, tg.forest_ground(H, x, z, 1)

    def test_a_bare_tower_leaves_the_canopy_on_the_land(self):
        x, z, g = self.ground(Tower())
        self.assertEqual(g.max(), LAND)

    def test_a_forest_on_the_tower_lies_on_it(self):
        x, z, g = self.ground(Tower(top=True))
        self.assertTrue((g[np.hypot(x, z) < 40] == TOP).all())
        self.assertTrue((g[np.hypot(x, z) >= 40] <= LAND).all())

    def test_a_pit_stays_a_pit(self):
        x, z, g = self.ground(Tower())
        self.assertTrue((g[np.hypot(x - 200, z) < 20] == PIT).all())

    def test_without_a_sculpt_it_is_the_ground(self):
        H = lambda x, z: np.asarray(x) * 0.1 + 1050
        x, z, g = self.ground(H)
        self.assertTrue((g == H(x, z)).all())

    def test_the_checker_sees_a_spike(self):
        y = np.full((129, 129), LAND)
        trees, ground = np.ones((512, 512), bool), np.full((512, 512), LAND)
        self.assertEqual(tc.canopy_over_ground(y, trees, ground), 0)
        y[64, 64] = TOP
        self.assertGreater(tc.canopy_over_ground(y, trees, ground), 200)
        trees[240:272, 240:272] = False
        self.assertEqual(tc.canopy_over_ground(y, trees, ground), 0)


if __name__ == "__main__":
    unittest.main()
