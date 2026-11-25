"""Offline tests for B-4: baked trees keep a margin from clearings (docs/terrain.md "Tree collision comes from the baked tree list").
From workspace/:  python -m unittest tools.editor.test_b4     No game; the procedural island stands in for a heightmap.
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
import terrain_gen as tg  # noqa: E402
import terrain_gen_check as chk  # noqa: E402
import terrain_sites  # noqa: E402
import terrain_waters  # noqa: E402

TILE = (-11264, 5120, 512)          # a forested 512 m tile of the procedural island (cell 1,5): ~1,000 baked trees


def sites_file(d, sites=(), corridors=()):
    p = os.path.join(d, "sites.json")
    with open(p, "w") as f:
        json.dump({"cell": [1, 5], "sites": list(sites), "corridors": list(corridors)}, f)
    return p


def road(z, clear=9.0, x0=-11264, x1=-10752):
    return {"points": [[x0 + i * 4.0, z] for i in range(int((x1 - x0) / 4) + 1)], "half": 8, "clear": clear}


class SitesMargin(unittest.TestCase):
    def test_margin_widens_the_corridor_and_site_clearing(self):
        with tempfile.TemporaryDirectory() as d:
            s = terrain_sites.Sites(sites_file(d, [{"x": 0, "z": 100, "length": 10, "width": 10, "clear": 20, "blend": 5}],
                                               [road(0.0)]))
            x, z = np.array([-11200.0] * 3), np.array([9.36, 14.0, 20.0])        # 9.36 m from the road's centre line, clear 9
            self.assertEqual(float(s.clear(x[:1], z[:1], "corridors")[0]), 0.0)
            self.assertGreater(float(s.clear(x[:1], z[:1], "corridors", margin=6.0)[0]), 0.9)
            self.assertLess(float(s.clear(x[2:], z[2:], "corridors", margin=6.0)[0]), 0.01)
            # site: rectangle edge at z 105, clear 20 -> 125 m; the margin pulls the 126 m probe into the fade
            q = np.array([0.0]), np.array([100 + 5 + 21.0])
            self.assertEqual(float(s.clear(*q, "sites")[0]), 0.0)
            self.assertGreater(float(s.clear(*q, "sites", margin=6.0)[0]), 0.9)

    def test_margin_zero_is_unchanged_and_binned_agrees(self):
        with tempfile.TemporaryDirectory() as d:
            s = terrain_sites.Sites(sites_file(d, [], [road(0.0, x1=-9000)]))
            rng = np.random.default_rng(3)
            x, z = rng.uniform(-11264, -10800, 6000), rng.uniform(-30, 30, 6000)    # > 4096 points: the binned path
            for m in (0.0, 6.0):
                big = s.clear(x, z, "corridors", margin=m)
                small = np.concatenate([s.clear(x[i:i + 1000], z[i:i + 1000], "corridors", margin=m) for i in range(0, 6000, 1000)])
                np.testing.assert_array_equal(big, small)


class BakedTrees(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.H = tg.heightfield(1, 5)

    def tearDown(self):
        tg.TREE_CLEAR_MARGIN = 6.0
        for a in ("sites", "waters"):
            if hasattr(self.H, a):
                delattr(self.H, a)

    def trees(self):
        pts, _ = tg._instances(self.H, *TILE[:2], TILE[2], 1, False)
        return np.array([(p[0], p[2]) for p in pts])

    def test_no_tree_within_the_margin_of_a_road_and_the_rest_unchanged(self):
        ox, oz, sz = TILE
        with tempfile.TemporaryDirectory() as d:
            self.H.sites = terrain_sites.Sites(sites_file(d, [], [road(oz + 256.0, x0=ox - 50, x1=ox + sz + 50)]))
            tg.TREE_CLEAR_MARGIN = 0.0
            old = self.trees()
            tg.TREE_CLEAR_MARGIN = 6.0
            new = self.trees()
        dz = np.abs(new[:, 1] - (oz + 256.0))
        self.assertGreater(len(new), 100)
        self.assertGreaterEqual(dz.min(), 9.0 + 6.0 - 0.4)         # smoothstep(clear - 4, clear): the 0.01 contour is at ~clear - 0.3
        self.assertLess(len(new), len(old))                        # the 9..15 m bands lost trees
        dropped = {tuple(p) for p in old} - {tuple(p) for p in new}
        self.assertTrue(dropped and all(abs(p[1] - (oz + 256.0)) < 15.0 for p in dropped))
        self.assertTrue({tuple(p) for p in new} <= {tuple(p) for p in old})     # same rng stream: survivors are untouched

    def test_water_edge_and_check_rule(self):
        ox, oz, sz = TILE
        base = self.trees()
        g = float(self.H(ox + 256, oz + 256))
        # a water box 20 m wide through the tile whose surface is above the ground: trees inside it are already gone,
        # those within 6 m of its edge go now
        self.H.waters = terrain_waters.Waters([[ox, oz + 240, ox + sz, oz + 260, g + 50]])
        new = self.trees()
        self.assertTrue(((new[:, 1] < oz + 240 - 5.9) | (new[:, 1] > oz + 260 + 5.9)).all())
        self.assertLess(len(new), len(base))
        # the check rule: tree_room is False for the baked list of the unfiltered generator
        tg.TREE_CLEAR_MARGIN = 0.0
        loose = self.trees()
        tg.TREE_CLEAR_MARGIN = 6.0
        self.assertFalse(tg.tree_room(self.H, loose[:, 0], loose[:, 1], (ox, oz, ox + sz, oz + sz)).all())
        self.assertTrue(tg.tree_room(self.H, new[:, 0], new[:, 1], (ox, oz, ox + sz, oz + sz)).all())

    def test_checker_takes_sites_and_waters(self):
        H = tg.heightfield(1, 5)
        with tempfile.TemporaryDirectory() as d:
            s = sites_file(d, [], [road(0.0)])
            chk._paint(H, "", s, "")
            self.assertIsInstance(H.sites, terrain_sites.Sites)


if __name__ == "__main__":
    unittest.main()
