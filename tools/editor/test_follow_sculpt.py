"""A terrain-following road through the layer's own 3D sculpt (tools/re/sculpt3d_surface.py): a road dragged into a sculpted tunnel follows the bore
floor, live and in the build, and the bake keeps the hill over it (the stretch under rock is the curve's `caves`, left alone like an RD-11 bore).
From workspace/:  python -E -m unittest tools.editor.test_follow_sculpt -v
"""
import copy
import json
import os
import shutil
import sys
import types
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import r6_track as T  # noqa: E402
import sculpt3d_surface as S  # noqa: E402
import test_tunnels as TT  # noqa: E402  (the ridge: flat land 10 m over the sea, a 110 m ridge across x = 2048)

TMP = os.path.join(WS, "build", "rd11", "test_follow_sculpt")
X0, Z0 = TT.X0, TT.Z0
FLOOR_Y = 20.0           # m over the sea: the tunnel's road level (the stroke's floor = FLOOR_Y - bed)


def tunnel_log(z=2000.0, x0=1700.0, x1=2400.0):
    """A hand-made tunnel along x through the ridge at z (one `tunnel` stroke, the kernel's op-log record, as the in-game tool writes them; made by
    r6_track.bore_stroke so the floor is known): its text."""
    cv = TT.road("bore", 1000, 3100, z)
    D = T.curve_dense(cv, 1.0, T.resolve([cv])[0][0])
    k0 = int(np.argmin(np.abs(D[:, 0] - (X0 + x0))))
    k1 = int(np.argmin(np.abs(D[:, 0] - (X0 + x1))))
    rec = T.bore_stroke(T.bore_of(cv, D, k0, k1), D, k0, k1, cv)
    rec.pop("road")                                     # (the layer's own stroke, not a road's)
    return json.dumps(rec, separators=(",", ":")) + "\n"


def track(name, pts, **kw):
    cv = {"kind": "road", "name": name, "segments": 2, "shoulder": 4.0, "closed": False, "preset": "GRAVEL Track Medium", "terrain": "follow",
          "points": [[X0 + x, T.SEA + 10.0, Z0 + z] for x, z in pts]}
    cv.update(kw)
    return cv


class FollowSculpt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)
        os.makedirs(TMP)
        cls.pads = os.path.join(TMP, "pads.npy")
        TT.make_map(cls.pads)
        cls.hm = T.HM(cls.pads, (X0, Z0))
        cls.text = tunnel_log()
        cls.log = os.path.join(TMP, "strokes.jsonl")
        with open(cls.log, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(cls.text)
        cls.surf = S.Surfaces(cls.hm, cls.text)

    @classmethod
    def tearDownClass(cls):
        cls.surf.close()

    def follow(self, cv, sculpt):
        c = copy.deepcopy(cv)
        T.follow_curves(self.hm, [c], sculpt=sculpt)
        return c

    def heights(self, cv):
        P = np.asarray(cv["points"])
        return P[:, 0] - X0, P[:, 1] - T.SEA

    def test_road_into_the_tunnel_follows_the_bore_floor(self):
        road = track("in", [(1500, 2000), (2048, 2000), (2600, 2000)])
        x, y = self.heights(self.follow(road, self.surf))
        inside = (x > 1830) & (x < 2270)
        self.assertTrue(inside.sum() > 30)
        self.assertLess(np.abs(y[inside] - FLOOR_Y).max(), 0.7, "on the bore floor all through the hill")
        ground = self.hm(x[inside] + X0, np.full(inside.sum(), Z0 + 2000.0)) - T.SEA
        self.assertTrue((ground - y[inside] > 10.0).all(), "under the hill, not over it")
        _, y0 = self.heights(self.follow(road, None))
        self.assertGreater(y0.max(), 100.0, "without the sculpt the road climbs the ridge (the bug)")

    def test_tunnel_stretch_is_a_cave(self):
        c = self.follow(track("in", [(1500, 2000), (2048, 2000), (2600, 2000)]), self.surf)
        self.assertEqual(len(c.get("caves", [])), 1)
        L = np.asarray(c["caves"][0]["line"])
        # rock over the road where the ridge's ground passes the bore's crown (floor 19.5 + 1.4 r = 30.2 m: further out the stroke opened the hill
        # into a cut): |x - 2048| = 180 * sqrt(ln(110 / 20.2)) = 234 m
        self.assertAlmostEqual(L[0, 0] - X0, 2048 - 234, delta=8.0)
        self.assertAlmostEqual(L[-1, 0] - X0, 2048 + 234, delta=8.0)
        D = T.curve_dense(c, 1.0, T.resolve([c])[0][0])
        m = T.off_ground(c, D)
        self.assertTrue(m[np.abs(D[:, 0] - (X0 + 2048)) < 200].all())
        self.assertFalse(m[np.abs(D[:, 0] - (X0 + 2048)) > 320].any())

    def test_bake_keeps_the_hill_over_the_tunnel(self):
        c = self.follow(track("in", [(1500, 2000), (2048, 2000), (2600, 2000)]), self.surf)
        d = os.path.join(TMP, "bake")
        paths = TT.write_curves(d, [c])
        out = os.path.join(d, "heightmap.npy")
        T.cmd_bake(self.pads, out, paths, dict(TT.OPTS))
        h = T.HM(out, (X0, Z0))
        top = float(h(X0 + 2048, Z0 + 2000) - T.SEA)
        self.assertGreater(top, 115.0, "the ridge over the bore stays (no trench down to the road)")
        self.assertAlmostEqual(float(h(X0 + 1600, Z0 + 2000) - T.SEA), float(self.hm(X0 + 1600, Z0 + 2000) - T.SEA), delta=0.3)

    def test_road_where_rock_was_removed_does_not_float(self):
        """The other direction (isla_nicla 2026-12-07, "floating road"): where the stroke dug the hill away (its open cut before the portal: one floor,
        metres under the old ground) the road goes down onto the dug ground instead of keeping the old surface's height."""
        x_end = 2048 - 245                                             # just outside the roof (the crown passes the ground at 234 m)
        sx = np.array([X0 + x_end]); sz = np.array([Z0 + 2000.0])
        fl = self.surf.floors(sx[0], sz[0])
        old = float(self.hm(sx[0], sz[0]) - T.SEA)
        self.assertEqual(len(fl), 1)
        self.assertGreater(old - (fl[0] - T.SEA), 6.0, "the stroke removed metres of rock here")
        road = track("cut", [(1500, 2000), (1650, 2000), (x_end, 2000)])
        c = self.follow(road, self.surf)
        x, y = self.heights(c)
        self.assertLess(abs(y[-1] - (fl[0] - T.SEA)), 0.7, "the road's end lies on the dug ground")
        self.assertNotIn("caves", c)
        _, y0 = self.heights(self.follow(road, None))
        self.assertGreater(y0[-1] - y[-1], 5.0, "without the sculpt it kept the old ground's height (floating over the cut)")

    def test_road_over_the_tunnel_stays_on_top(self):
        road = track("over", [(2048, 1700), (2048, 2000), (2048, 2300)])
        a, b = self.follow(road, self.surf), self.follow(road, None)
        self.assertNotIn("caves", a)
        self.assertLess(np.abs(np.asarray(a["points"])[:, 1] - np.asarray(b["points"])[:, 1]).max(), 0.6)

    def test_road_away_from_the_sculpt_is_unchanged(self):
        road = track("away", [(600, 600), (900, 700), (1200, 600)])
        self.assertEqual(json.dumps(self.follow(road, self.surf)), json.dumps(self.follow(road, None)))
        self.assertIsNone(S.follow_key(road["points"], self.text))
        self.assertEqual(S.follow_key(track("in", [(1500, 2000), (2600, 2000)])["points"], self.text), S.digest(self.text))

    def test_command_line_follows_the_log(self):
        road = track("in", [(1500, 2000), (2048, 2000), (2600, 2000)])
        paths = TT.write_curves(os.path.join(TMP, "cli"), [road])
        T.main(["follow", self.pads, paths[0], "--cell", TT.OPTS["--cell"], "--sculpt3d", self.log])
        self.assertEqual(json.load(open(paths[0]))["points"], self.follow(road, self.surf)["points"])

    def test_live_worker_uses_the_editors_log(self):
        """lt_live.LiveRoads.surfaces: the log file the editor sends (its strokes now) drives the follow and the road's `sculpt3d` key; none = no sculpt."""
        import lt_live
        ns = types.SimpleNamespace(_surf=None, _s3d_text=None, ground_v=1, _ground=self.hm, ground=lambda: self.hm)
        cvs = [track("in", [(1500, 2000), (2048, 2000), (2600, 2000)]), track("away", [(600, 600), (1200, 600)])]
        sf = lt_live.LiveRoads.surfaces(ns, self.log, None, cvs)
        self.assertIsNotNone(sf)
        self.assertEqual(cvs[0].get("sculpt3d"), S.digest(self.text))
        self.assertNotIn("sculpt3d", cvs[1])
        self.assertIs(lt_live.LiveRoads.surfaces(ns, self.log, None, cvs), sf, "kept while the log and the ground are the same")
        T.follow_curves(self.hm, cvs, sculpt=sf)
        self.assertIn("caves", cvs[0])
        empty = os.path.join(TMP, "empty.jsonl")
        open(empty, "w").close()
        self.assertIsNone(lt_live.LiveRoads.surfaces(ns, empty, None, cvs))
        self.assertNotIn("sculpt3d", cvs[0])
        sf.close()


if __name__ == "__main__":
    unittest.main()
