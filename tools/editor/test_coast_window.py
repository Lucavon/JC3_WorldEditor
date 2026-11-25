"""The coast window rule (optimization-plan OP-2a, tools/re/terrain_coast.py): python -E -P tools/editor/test_coast_window.py

A Coast answer may not depend on the queries before it. So in any order of queries, with or without begin_patch, `dist` and `_kinds` must give exactly (bit for bit) the answers of a
fresh window per query. A synthetic world with a sea, a river channel, a lake and a water box checks the rule and the window counts.
"""
import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import earth_vec  # noqa: E402
import terrain_coast as tc  # noqa: E402

SEA = tc.SEA
EUROPE = os.path.join(WS, "build", "europe65_final", "work")
# The patches where the old cache was measurably wrong (LOD 10 and 12), a LOD 9 coast patch and a far patch on the world's axes, where a window's i0 and x differ in sign.
EUROPE_CASES = [("10", "35_25"), ("12", "04_07"), ("10", "27_39")]


class Boxes:
    """A water box: mask() 1 inside [x0, x1] x [z0, z1], as terrain_waters.Waters.mask."""

    def __init__(self, x0, z0, x1, z1):
        self.b = (x0, z0, x1, z1)

    def mask(self, x, z, y):
        b = self.b
        return ((x >= b[0]) & (x <= b[2]) & (z >= b[1]) & (z <= b[3])).astype(np.float32)


class World:
    """Ground in world metres: sea west of x = sea_x, a 24 m wide river along z = 40 sin(x / 90) + 300, a round lake at (900, -700), land 12 m above sea elsewhere."""

    def __init__(self, waters=None, sea_x=-600.0):
        if waters is not None:
            self.waters = waters
        self.sea_x, self.calls = sea_x, 0

    def __call__(self, x, z):
        self.calls += 1
        x, z = np.asarray(x, np.float64), np.asarray(z, np.float64)
        h = np.full(np.broadcast(x, z).shape, 12.0)
        h = np.where(x < self.sea_x, -10.0, h)
        h = np.where(np.abs(z - (40.0 * np.sin(x / 90.0) + 300.0)) < 12.0, -3.0, h)
        h = np.where((x - 900.0) ** 2 + (z + 700.0) ** 2 < 180.0 ** 2, -6.0, h)
        return SEA + h


def queries(rng, box, n, outliers=0.0):
    """n small rectangles of sample points inside box, off-lattice, many of them hugging its edges; with `outliers`, reaching that far outside."""
    x0, z0, x1, z1 = box
    q = []
    for _ in range(n):
        w, d = rng.uniform(1.0, 40.0), rng.uniform(1.0, 40.0)
        ax = rng.choice((x0, x1 - w, rng.uniform(x0, x1 - w)))
        az = rng.choice((z0, z1 - d, rng.uniform(z0, z1 - d)))
        if outliers and rng.random() < 0.2:
            ax, az = ax + rng.uniform(-outliers, outliers), az + rng.uniform(-outliers, outliers)
        X, Z = np.meshgrid(np.linspace(ax, ax + w, 9), np.linspace(az, az + d, 7))
        q.append((X + 0.137, Z + 0.291))
    return q


def fresh(H, reach=24.0, level=tc.LEVEL):
    return tc.Coast(H, reach, level)


def answer(c, q):
    return c.dist(*q), np.stack(c._kinds(*q))


class Counted:
    """distance_to calls while the context runs."""

    def __enter__(self):
        self.n, self._d = 0, earth_vec.distance_to

        def d(*a, **k):
            self.n += 1
            return self._d(*a, **k)
        earth_vec.distance_to = d
        return self

    def __exit__(self, *e):
        earth_vec.distance_to = self._d
        return False


class TestRule(unittest.TestCase):
    def check_orders(self, H, box, seed, level=tc.LEVEL, outliers=0.0, n=30):
        rng = random.Random(seed)
        qs = queries(rng, box, n, outliers)
        refs = [answer(fresh(H, level=level), q) for q in qs]
        for shuffle in range(3):
            order = list(range(len(qs)))
            rng.shuffle(order)
            for patch in (True, False):
                c = fresh(H, level=level)
                if patch:
                    c.begin_patch(*box)
                for i in order:
                    d, k = answer(c, qs[i])
                    np.testing.assert_array_equal(d, refs[i][0])
                    np.testing.assert_array_equal(k, refs[i][1])

    def test_any_order_equals_a_fresh_window(self):
        H = World(Boxes(100.0, 620.0, 260.0, 760.0))
        for box in ((-832.0, 200.0, 208.0, 712.0), (700.0, -900.0, 1212.0, -388.0), (-8.0, 400.0, 520.0, 928.0)):
            self.check_orders(H, box, 1)
            self.check_orders(H, box, 2, level=-1e9)       # H.coast_boxes: the water boxes only

    def test_on_the_axes(self):
        """A window whose i0 and x differ in sign (patches round x = 0 or z = 0): the bilinear fraction must not depend on the window."""
        H = World()
        self.check_orders(H, (-264.0, -264.0, 264.0, 264.0), 3)
        self.check_orders(H, (-40.0, 200.0, 40.0, 400.0), 4)

    def test_outliers(self):
        """Queries reaching beyond the patch box get the same answers, and in any order."""
        self.check_orders(World(), (-520.0, 40.0, 8.0, 568.0), 5, outliers=70.0)

    def test_a_query_near_a_window_edge_sees_the_water_beyond_it(self):
        """The old cache's bug: the first query builds a window whose west edge is 2 m from the second query, and the sea lies just beyond that edge."""
        H = World(sea_x=-540.0)
        q = (np.array([[-510.0]]), np.array([[1400.5]]))                # 30 m from the sea, 2 m inside the first window
        c = fresh(H)
        c.dist(np.array([[-300.0]]), np.array([[1400.5]]))
        self.assertEqual(c._wins[0][0][0], -512.0)
        got = float(c.dist(*q)[0, 0])
        self.assertEqual(got, 32.0)                                      # the nearest water node is 34 m away, less half a node; the old answer: 70 (the cap less half a node)
        self.assertEqual(got, float(fresh(H).dist(*q)[0, 0]))
        c = fresh(H)
        c._kinds(np.array([[-200.0]]), np.array([[1400.5]]))
        self.assertEqual(c._kwins[0][0][0], -512.0)
        got = np.stack(c._kinds(*q))
        self.assertEqual(float(got[2, 0, 0]), 34.0)
        np.testing.assert_array_equal(got, np.stack(fresh(H)._kinds(*q)))


class TestWindows(unittest.TestCase):
    def test_one_window_per_patch(self):
        H = World(Boxes(100.0, 620.0, 260.0, 760.0))
        box = (-832.0, 200.0, 208.0, 712.0)
        c = fresh(H)
        c.begin_patch(*box)
        qs = queries(random.Random(7), box, 200)
        with Counted() as n:
            for q in qs:
                c.dist(*q)
                c._kinds(*q)
        self.assertEqual(n.n, 1 + 3)                                  # dist: 1; the kind window: land, river, other
        self.assertIsNotNone(c._win)
        self.assertEqual(c._wins, [])
        self.assertEqual(c._kwins, [])

    def test_a_patch_that_never_asks_pays_nothing(self):
        H = World()
        c = fresh(H)
        c.begin_patch(0.0, 0.0, 512.0, 512.0)
        self.assertEqual(H.calls, 0)
        self.assertIsNone(c._win)

    def test_an_outlier_does_not_push_the_patch_window_out(self):
        H = World()
        box = (-520.0, 40.0, 8.0, 568.0)
        c = fresh(H)
        c.begin_patch(*box)
        inside = (np.array([[-100.0]]), np.array([[100.0]]))
        c.dist(*inside)
        win = c._win
        for k in range(1, 6):
            q = (np.array([[-520.0 - 700.0 * k]]), np.array([[100.0]]))
            c.dist(*q)
            c._kinds(*q)
        self.assertIs(c._win, win)
        self.assertEqual(len(c._wins), 2)
        self.assertEqual(len(c._kwins), 2)
        with Counted() as n:
            c.dist(*inside)
        self.assertEqual(n.n, 0)

    def test_begin_patch_drops_the_old_windows(self):
        H = World()
        c = fresh(H)
        c.begin_patch(0.0, 0.0, 512.0, 512.0)
        c.dist(np.array([[10.0]]), np.array([[10.0]]))
        c.begin_patch(512.0, 0.0, 1024.0, 512.0)
        self.assertIsNone(c._win)

    def test_climate_scope_starts_the_patch_without_a_climate(self):
        import terrain_gen as tg

        class Plain:
            pass
        H = Plain()
        H.coast, H.coast_boxes = fresh(World()), fresh(World(), level=-1e9)
        ox, oz = tg.worldlayout.patch_origin(10, 44, 512)
        with tg.climate_scope(H, 9, 10, 44):
            for c in (H.coast, H.coast_boxes):
                self.assertEqual(c._patch, (ox - 8.0, oz - 8.0, ox + 520.0, oz + 520.0))


if __name__ == "__main__":
    unittest.main(verbosity=1)
