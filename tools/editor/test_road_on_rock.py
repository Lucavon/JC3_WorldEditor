"""A road ON the layer's 3D sculpt (sculpt3d_surface.Surfaces.beds, r6_track.bed_strokes, docs/roads.md 6h): a rock arm out of a hill, high over flat land.
The road stays on the arm, the land under it keeps its height, the road's strip is planed flat into the rock, and a rock too narrow for the road is said.
From workspace/:  python -E -m unittest tools.editor.test_road_on_rock -v
"""
import contextlib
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
import road_rules  # noqa: E402
import sculpt3d_surface as S  # noqa: E402
import sculpt_log  # noqa: E402
import test_tunnels as TT  # noqa: E402  (the ridge: flat land 10 m over the sea, a 110 m ridge across x = 2048)

TMP = os.path.join(WS, "build", "rd11", "test_road_on_rock")
X0, Z0 = TT.X0, TT.Z0
LAND, TOP = 10.0, 72.0     # m over the sea: the flat land, the arm's top


def stroke(tool, r, pts, **kw):
    """One op-log record: a capsule stroke through pts (x, y over the sea, z; layer metres)."""
    return dict({"v": 1, "vs": 0.5, "tool": tool, "shape": "capsule", "falloff": "smooth", "r": r, "s": 1.0, "hard": 0.8,
                 "dabs": [[X0 + x, T.SEA + y, Z0 + z, 0.0, 1.0, 0.0] for x, y, z in pts]}, **kw)


def arm(r=14.0, bumps=True):
    """A rock arm along z = 2000 from the ridge's flank (x = 1930) out to x = 1600, its top at TOP; bumps: two mounds and a groove across the top."""
    out = [stroke("fill", r, [(x, TOP - r, 2000) for x in range(1930, 1599, -10)])]
    if bumps:
        out += [stroke("fill", 5.0, [(1700, TOP - 3.0, 1985), (1700, TOP - 3.0, 2015)]), stroke("carve", 4.0, [(1760, TOP + 2.0, 1985), (1760, TOP + 2.0, 2015)])]
    return "".join(json.dumps(r_) + "\n" for r_ in out)


def road(name, pts, **kw):
    cv = {"kind": "road", "name": name, "segments": 2, "shoulder": 4.0, "closed": False, "preset": "GRAVEL Track Medium", "terrain": "follow",
          "points": [[X0 + x, T.SEA + LAND, Z0 + z] for x, z in pts]}
    cv.update(kw)
    return cv


# along the flank at the arm's height, then out onto it
ON_ARM = [(1910, 1700), (1910, 1940), (1880, 2000), (1750, 2000), (1625, 2000)]


class RoadOnRock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)
        os.makedirs(TMP)
        cls.pads = os.path.join(TMP, "pads.npy")
        TT.make_map(cls.pads)
        cls.hm = T.HM(cls.pads, (X0, Z0))
        cls.text = arm()
        cls.surf = S.Surfaces(cls.hm, cls.text)

    @classmethod
    def tearDownClass(cls):
        cls.surf.close()

    def follow(self, cv, surf=None):
        c = copy.deepcopy(cv)
        T.follow_curves(self.hm, [c], sculpt=surf or self.surf)
        return c

    def y_at(self, cv, x):
        P = np.asarray(cv["points"])
        k = np.argmin(np.abs(P[:, 0] - X0 - x) + 1000.0 * (np.abs(P[:, 2] - Z0 - 2000.0) > 1.0))
        return float(P[k, 1] - T.SEA)

    def final(self, text, cvs, ground):
        """The volume the build bakes: the layer's strokes, then the beds, over a ground."""
        beds = T.stroke_lines(T.bed_strokes(cvs, T.resolve(cvs)[0])).encode()
        return S.Surfaces(ground, sculpt_log.joined([text.encode(), beds]).decode())

    def test_the_road_runs_out_onto_the_arm(self):
        c = self.follow(road("out", ON_ARM))
        self.assertAlmostEqual(self.y_at(c, 1650), TOP, delta=0.7)
        self.assertEqual(len(c["beds"]), 1)
        L = np.asarray(c["beds"][0]["line"])
        self.assertAlmostEqual(L[:, 0].min() - X0, 1625, delta=2.0)
        self.assertGreater(L[:, 0].max() - X0, 1870)
        self.assertNotIn("caves", c)
        self.assertEqual(c["beds"][0]["narrow"], [])

    def test_points_put_on_the_arm_stay_there(self):
        """A road only on the arm: the land under it is as level as its top, so the points say which one is meant."""
        pts = [(1850, 2000), (1750, 2000), (1650, 2000)]
        pins = lambda y: [[X0 + x, T.SEA + y, Z0 + z] for x, z in pts]          # noqa: E731
        top, land = self.follow(road("top", pts, pins=pins(TOP))), self.follow(road("land", pts, pins=pins(LAND)))
        self.assertAlmostEqual(self.y_at(top, 1700), TOP, delta=2.5)
        self.assertAlmostEqual(self.y_at(land, 1700), float(self.hm(X0 + 1700, Z0 + 2000) - T.SEA), delta=0.5)
        self.assertEqual((len(top["beds"]), "caves" in top), (1, False))
        self.assertEqual(("beds" in land, "caves" in land, len(land["arches"])), (False, False, 1))
        self.assertAlmostEqual(self.y_at(self.follow(road("stale", pts, pins=[[X0 + 1000, 0, Z0 + 1000]])), 1700),
                               self.y_at(self.follow(road("none", pts)), 1700), delta=1e-6, msg="a pin no point lies at says nothing")

    def test_the_live_worker_says_where_the_points_lie(self):
        """lt_live.LiveRoads.heights: the document keeps the points at the height they were drawn at (the land), the game's handles stand on the road."""
        import lt_live
        cv, laid = road("out", ON_ARM), self.follow(road("out", ON_ARM))
        ents = [{"id": "e1", "kind": "road", "props": {"points": [[x, LAND, z] for x, z in ON_ARM]}}, {"id": "e2", "kind": "road", "props": {"points": [[0, 0, 0], [9, 0, 0]]}}]
        graded = road("graded", [(100, 100), (200, 100)], terrain="graded")
        used = []

        def ns(cvs, spec=cv):
            return types.SimpleNamespace(_laid=None, cvs=cvs, specs=lambda _e: (None, [({"id": "e1"}, spec, None), ({"id": "e2"}, graded, None)], []),
                                         ground=lambda: used.append(1) or self.hm, surfaces=lambda *_a: self.surf)
        req = {"heights": ["e1", "e2", "gone"], "entities": ents}
        out = lt_live.LiveRoads.heights(ns([]), req)
        self.assertEqual(list(out), ["e1"], "only roads that follow the ground")
        h = out["e1"]
        self.assertEqual(h["at"], [[x, z] for x, z in ON_ARM], "named by the points as the request has them")
        line = [q for i in range(len(ON_ARM)) for q in [[X0 + ON_ARM[i][0], h["y"][i], Z0 + ON_ARM[i][1]]] + (h["via"][i] if i < len(h["via"]) else [])]
        np.testing.assert_allclose(line, laid["points"], atol=1e-6, err_msg="the points and what is between them are the road's own line")
        self.assertAlmostEqual(h["y"][3] - T.SEA, TOP, delta=3.0)
        self.assertEqual(len(used), 1)
        self.assertEqual(lt_live.LiveRoads.heights(ns([laid]), req), out, "the binding's line, when its points are the same")
        n = ns([])
        n._laid = (req, None, [({"id": "e1"}, cv, None)], [laid])
        self.assertEqual(lt_live.LiveRoads.heights(n, req), out, "the line this very request laid")
        self.assertEqual(len(used), 1, "both without following the road again")
        moved = copy.deepcopy(laid)
        moved["points"][0][0] += 5.0
        self.assertEqual(lt_live.LiveRoads.heights(ns([moved]), req), out, "the binding's road ran elsewhere: followed now")
        self.assertEqual(len(used), 2)

    def bake(self, cvs, tag):
        d = os.path.join(TMP, tag)
        out = os.path.join(d, "heightmap.npy")
        T.cmd_bake(self.pads, out, TT.write_curves(d, cvs), dict(TT.OPTS))
        return T.HM(out, (X0, Z0))

    def test_the_land_under_the_arm_is_not_touched(self):
        h = self.bake([self.follow(road("out", ON_ARM))], "land")
        x, z = np.meshgrid(X0 + np.arange(1600, 1851, 5.0), Z0 + np.arange(1960, 2041, 5.0))
        self.assertLess(np.abs(h(x, z) - self.hm(x, z)).max(), 0.01, "no embankment under the rock")

    def off_bed(self, text, c, tag, near=None):
        """(lowest, highest) of the finished ground against the road's bed over the strip, on its beds or where near(D) says. The volume's own surface:
        Surfaces.nearest gives the 2D ground for any floor within TOP_SNAP of it."""
        sf = self.final(text, [c], self.bake([c], tag))
        sf.volume()
        D = T.curve_dense(c, 1.0)
        n, half, bed = T._frame(D)[1], T.curve_half_width(c), T.curve_bed(c)
        off = []
        for j in np.flatnonzero(near(D) if near else T.on_sculpt(c, D))[::3]:
            for o in np.linspace(-half, half, 5):
                y = D[j, 1] - bed
                off.append(min((f - y for f in sf._crossings(D[j, 0] + o * n[j, 0], D[j, 2] + o * n[j, 1], y + 4.0, y - 4.0)[0]), key=abs))
        sf.close()
        return min(off), max(off)

    def test_no_rock_through_the_road_on_low_mounds(self):
        """Mounds and hollows of 0.1 to 0.6 m over the flat land, across the road and only under its edge: none shows through it."""
        y = float(self.hm(X0 + 900, Z0 + 700)) - T.SEA
        for z in (700, 716):
            for tool, up in (("fill", -0.45), ("fill", -0.3), ("fill", -0.1), ("carve", 0.45), ("carve", 0.3), ("carve", 0.1)):
                r = 12.0 if tool == "fill" else -12.0
                text = json.dumps(stroke(tool, 12.0, [(x, y + up - r, z) for x in range(880, 921, 4)])) + "\n"
                sf = S.Surfaces(self.hm, text)
                c = self.follow(road("low", [(700, 700), (900, 700), (1100, 700)]), sf)
                sf.close()
                lo, hi = self.off_bed(text, c, "low", lambda D: np.abs(D[:, 0] - X0 - 900) < 36)
                with self.subTest(tool=tool, up=up, z=z):
                    self.assertLess(hi, 0.08)
                    self.assertGreater(lo, -0.08)

    def test_the_strip_is_flat(self):
        """Over the finished ground (bake, strokes, beds) the whole strip lies at the road's bed: over the mounds, the groove, and in the climbing bend where
        the flank meets the arm."""
        c = self.follow(road("out", ON_ARM))
        lo, hi = self.off_bed(self.text, c, "strip")
        self.assertGreater(lo, -0.25)
        self.assertLess(hi, 0.15)
        raw = [self.surf.nearest(X0 + x, Z0 + 2000.0, T.SEA + TOP) - T.SEA for x in (1700, 1760)]
        self.assertGreater(raw[0] - raw[1], 3.0, "the rock itself is bumpy there")

    def test_the_bed_goes_on_past_the_roads_end(self):
        """A road that ends inside a mound (the mound at x = 1700 goes on 5 m behind its end): BED_PAST m behind the asphalt are planed too, else the rock
        begins at its last centimetre and the terrain mesh cuts into it. Where another road goes on from the end, its own bed is the ground there."""
        c = self.follow(road("stub", [(1910, 1940), (1880, 2000), (1800, 2000), (1702, 2000)]))
        g = self.follow(road("on", [(1702, 2000), (1660, 2000), (1625, 2000)], junctions=[{"at": "start", "to": {"road": "stub", "point": "end"}}]))
        sf = self.final(self.text, [c], self.bake([c], "past"))
        D, half = T.curve_dense(c, 1.0), T.curve_half_width(c)
        y, slope = D[-1, 1] - T.curve_bed(c), D[-1, 1] - D[-2, 1]
        for past in np.arange(0.0, T.BED_PAST + 0.1, 1.0):
            for o in (-half, 0.0, half):
                f = sf.nearest(D[-1, 0] - past, D[-1, 2] + o, y)
                self.assertAlmostEqual(f - y - past * slope, 0.0, delta=0.15, msg="%g m behind the end, %g m beside its middle" % (past, o))
        sf.close()
        reach = lambda cvs, k: min(d[0] for i, st in T.bed_strokes(cvs, T.resolve(cvs)[0]) for d in st["dabs"] if i == k) - X0      # noqa: E731
        self.assertAlmostEqual(reach([c], 0), 1702 - T.BED_PAST, delta=0.1)
        self.assertGreaterEqual(reach([c, g], 0), 1702 - 0.1, "the road goes on: nothing behind this end")

    def test_a_graded_road_gets_its_bed_too(self):
        cv = road("graded", [(1850, 2000), (1750, 2000), (1650, 2000)], terrain="graded")
        for p in cv["points"]:
            p[1] = T.SEA + TOP - 1.0
        c = self.follow(cv)
        self.assertEqual(c["points"], cv["points"], "its own heights stay")
        self.assertEqual(len(c["beds"]), 1)
        cv["points"] = [[p[0], T.SEA + LAND + 25.0, p[2]] for p in cv["points"]]
        self.assertNotIn("beds", self.follow(cv), "25 m over the land, far under the arm: not on the rock")

    def test_a_narrow_arm_is_said(self):
        with_width = {}
        for r in (4.0, 14.0):
            sf = S.Surfaces(self.hm, arm(r, bumps=False))
            c = self.follow(road("arm", ON_ARM, pins=[[X0 + x, T.SEA + TOP, Z0 + 2000.0] for x in (1880, 1750, 1625)]), sf)
            sf.close()
            with_width[r] = road_rules.check_beds(c, "arm")
        self.assertEqual(with_width[14.0], [])
        self.assertTrue(with_width[4.0])
        self.assertRegex(with_width[4.0][0], r"^road arm at \(-?\d+, -?\d+\): the sculpted rock is \d+ m wide, the road needs \d+ m: .*rule GROUND$")

    def test_thin_rock_is_found(self):
        """A thin arm high over the land: the scan down the column must not step through it (open air there knows only the land's distance)."""
        sf = S.Surfaces(self.hm, arm(3.0, bumps=False))
        for x in (1880, 1850, 1700, 1610):
            self.assertAlmostEqual(sf.floors(X0 + x, Z0 + 2000.0)[0] - T.SEA, TOP, delta=0.3)
        sf.close()

    def test_no_sculpt_no_beds(self):
        c = self.follow(road("away", [(600, 600), (900, 700), (1200, 600)]))
        self.assertNotIn("beds", c)
        c["beds"] = [{"line": [[0, 0, 0], [1, 0, 0]], "vs": 0.5, "need": 1, "narrow": []}]
        T.follow_curves(self.hm, [c])
        self.assertNotIn("beds", c, "old beds go with the sculpt")

    def test_command_line(self):
        cv = road("out", ON_ARM)
        d = os.path.join(TMP, "cli")
        paths = TT.write_curves(d, [cv])
        log, beds = os.path.join(d, "strokes.jsonl"), os.path.join(d, "beds.jsonl")
        with open(log, "w", encoding="utf-8", newline="\n") as f:
            f.write(self.text)
        T.main(["follow", self.pads, paths[0], "--cell", TT.OPTS["--cell"], "--sculpt3d", log])
        T.main(["bores", self.pads, paths[0], "--cell", TT.OPTS["--cell"], "--strokes", os.path.join(d, "tunnels.jsonl"), "--beds", beds])
        c = self.follow(cv)
        self.assertEqual(json.load(open(paths[0]))["beds"], c["beds"])
        rows = [json.loads(t) for t in open(beds)]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["tool"], rows[0]["flags"], rows[0]["road"]), ("tunnel", T.BED_FLAG, "out"))

    def test_the_live_worker_hands_over_the_roads_strokes(self):
        """lt_live.LiveRoads.road_strokes: what a build puts before and behind the layer's own strokes for the roads as they are live, for the game's own sculpt."""
        import lt_live
        d = os.path.join(TMP, "live")
        os.makedirs(os.path.join(d, "heightmap"), exist_ok=True)
        cvs = [self.follow(road("out", ON_ARM))]
        r = lt_live.LiveRoads.__new__(lt_live.LiveRoads)
        r.work, r.cvs, r.nets, r._beds = d, cvs, T.resolve(cvs)[0], None
        beds = T.stroke_lines(T.bed_strokes(cvs, r.nets))
        with contextlib.suppress(FileNotFoundError):
            os.remove(r.tunnels())
        read = lambda: open(r.road_strokes(d), encoding="utf-8").read()
        self.assertEqual((read(), beds.count("\n")), (beds, 1), "no road of the build has a tunnel")
        bore = json.dumps({"tool": "tunnel", "road": "other", "dabs": []}) + "\n"
        with open(r.tunnels(), "w", encoding="utf-8", newline="\n") as f:
            f.write(bore)
        self.assertEqual(read(), bore + beds)
        self.assertEqual(r.road_strokes(d), r.road_strokes(d), "one file per content")
        r.cvs = [self.follow(road("out", [(x, z + 0.5) for x, z in ON_ARM]))]
        r.nets = T.resolve(r.cvs)[0]
        moved = read()
        self.assertTrue(moved.startswith(bore) and moved != bore + beds, "the road moved: another bed")
        os.remove(r.tunnels())
        r.cvs, r.nets = [], []
        self.assertEqual(read(), "", "no road: an empty file, the game has none either")

    def test_the_live_worker_says_when_a_floor_moved(self):
        """lt_live.LiveRoads.beds_moved: a road inside a tunnel that moves changes no height of the island, only its floor (seen in the game, 2026-12-30)."""
        import lt_live
        d = os.path.join(TMP, "floors")
        os.makedirs(os.path.join(d, "heightmap"), exist_ok=True)
        r = lt_live.LiveRoads.__new__(lt_live.LiveRoads)
        r.work, r._beds, r.beds_out = d, None, None

        def lay(dz):
            r.cvs = [self.follow(road("out", [(x, z + dz) for x, z in ON_ARM]))]
            r.nets = T.resolve(r.cvs)[0]
        lay(0.0)
        with open(os.path.join(d, "heightmap", "beds.jsonl"), "wb") as f:
            f.write(r.beds())
        self.assertFalse(r.beds_moved(), "as the build has them")
        lay(0.5)
        self.assertTrue(r.beds_moved(), "the road moved")
        r.beds_out = r.beds()                                 # (bake_inputs: the finished patches get them)
        self.assertFalse(r.beds_moved(), "they have them now")
        lay(0.0)
        self.assertTrue(r.beds_moved(), "and back")
        os.remove(os.path.join(d, "heightmap", "beds.jsonl"))
        r.beds_out = None
        self.assertTrue(r.beds_moved(), "a build without beds")
        r.cvs, r.nets = [], []
        self.assertFalse(r.beds_moved())


if __name__ == "__main__":
    unittest.main()
