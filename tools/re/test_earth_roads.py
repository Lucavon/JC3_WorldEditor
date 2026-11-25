"""Tests for earth_roads (RD-6) on small synthetic GeoJSON fixtures: no downloaded data. The last class runs the whole pipeline on a one-cell map with the real corridor bake and the real
road_rules, about a minute.
Run: python -E -P -m unittest discover -s tools/re -p "test_earth_roads.py"  (from workspace/)."""
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earth_data as ed  # noqa: E402
import earth_roads as er  # noqa: E402
from earth_proj import Window  # noqa: E402
import r6_track as T  # noqa: E402

WIN = Window(9, 256, 170, 8, 4096.0, -16384.0, -16384.0, "fixture")     # one cell at the vanilla layout's corner
X0, Z0 = WIN.ox, WIN.oz


class FlatHM:
    """A flat 20 m world; `bump` (x, z, height, radius) adds cones."""

    def __init__(self, bumps=()):
        self.bumps = bumps

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        h = np.full(x.shape, 20.0)
        for bx, bz, bh, br in self.bumps:
            h = h + bh * np.clip(1.0 - np.hypot(x - bx, z - bz) / br, 0.0, 1.0)
        return h + T.SEA


def feature(pts, name="r", typ="Major Highway", cont="Europe", **props):
    """A GeoJSON feature through window-relative metres."""
    xz = np.asarray(pts, float)
    lon, lat = WIN.world_to_lonlat(X0 + xz[:, 0], Z0 + xz[:, 1])
    return {"type": "Feature", "properties": dict(props, name=name, type=typ, continent=cont),
            "geometry": {"type": "LineString", "coordinates": [[float(a), float(b)] for a, b in zip(lon, lat)]}}


def lines_of(feats):
    return [dict(ln, fixed=False, city=None, shoulder=None) for ln in er.feature_lines(feats, WIN)]


def rel(xz):
    return np.asarray(xz) - (X0, Z0)


class Geometry(unittest.TestCase):
    def test_projection_round_trip(self):
        ln = er.feature_lines([feature([[100, 200], [300, 400]])], WIN)[0]
        np.testing.assert_allclose(rel(ln["xz"]), [[100, 200], [300, 400]], atol=1e-5)

    def test_simplify_keeps_ends_and_corners(self):
        xz = np.array([[0, 0], [100, 2], [200, 0], [200, 200]], float)
        out = er.simplify(xz, 15.0)
        np.testing.assert_array_equal(out, [[0, 0], [200, 0], [200, 200]])

    def test_filter(self):
        feats = [feature([[0, 0], [1, 1]], typ="Major Highway"), feature([[0, 0], [1, 1]], typ="Secondary Highway"), feature([[0, 0], [1, 1]], typ="Ferry Route"),
                 feature([[0, 0], [1, 1]], cont="Asia")]
        ls = er.feature_lines(feats, WIN)
        self.assertEqual([er.keep_type(n, "M", ("Europe",)) for n in ls], [True, False, False, False])
        self.assertEqual([er.keep_type(n, "XL", ("Europe",)) for n in ls], [True, True, False, False])

    def test_clip_splits_a_line_that_leaves(self):
        ln = {"xz": np.array([[X0 + 100, Z0 + 100], [X0 - 500, Z0 + 100], [X0 + 100, Z0 + 300]], float), "over": False}
        out = er.clip_lines([ln], WIN, 64.0)
        self.assertEqual(len(out), 2)
        for o in out:
            self.assertGreaterEqual(o["xz"][:, 0].min(), X0 + 64.0 - 1e-6)

    def test_shared_ends_merge_but_not_at_a_fork(self):
        a = feature([[0, 0], [500, 0]], "a")
        b = feature([[500, 0], [1000, 40]], "b")
        out = er.merge_shared_ends(er.feature_lines([a, b], WIN), 1.0)
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(er.length(out[0]["xz"]), 500 + math.hypot(500, 40), 3)
        c = feature([[500, 0], [500, 500]], "c")
        out = er.merge_shared_ends(er.feature_lines([a, b, c], WIN), 1.0)
        self.assertEqual(len(out), 3)        # three ends at one point: a junction, no merge

    def test_conflate_duplicates(self):
        a = feature([[0, 0], [1000, 0]], "a")
        rev = feature([[1000, 0], [0, 0]], "rev")
        par = feature([[100, 10], [900, 12]], "parallel")
        out, gone = er.conflate(er.feature_lines([a, rev, par], WIN), 20.0, 60.0)
        self.assertEqual(len(out), 1)
        self.assertGreater(gone, 1500.0)

    def test_conflate_keeps_the_part_that_leaves(self):
        a = feature([[0, 0], [1000, 0]], "a")
        b = feature([[200, 5], [600, 5], [600, 500]], "b")
        out, _ = er.conflate(er.feature_lines([a, b], WIN), 20.0, 60.0)
        self.assertEqual(len(out), 2)
        part = next(o for o in out if o["name"] == "b")
        self.assertLess(rel(part["xz"])[:, 1].min(), 25.0)
        self.assertAlmostEqual(rel(part["xz"])[-1, 1], 500.0, 3)


class Shapefile(unittest.TestCase):
    def test_reads_polylines_and_their_records(self):
        tmp = tempfile.mkdtemp(prefix="earth_roads_shp_")
        try:
            base = os.path.join(tmp, "r")
            parts = [np.array([[1.0, 2.0], [3.0, 4.0]]), np.array([[5.0, 6.0], [7.0, 8.0], [9.0, 10.0]])]
            body = struct.pack("<i4d2i", 3, 1, 2, 9, 10, 2, 5) + struct.pack("<2i", 0, 2) + np.vstack(parts).tobytes()
            rec = struct.pack(">2i", 1, len(body) // 2) + body
            with open(base + ".shp", "wb") as fh:
                fh.write(struct.pack(">7i", 9994, 0, 0, 0, 0, 0, (100 + len(rec)) // 2) + struct.pack("<2i8d", 1000, 3, *([0.0] * 8)) + rec)
            fields = struct.pack("<11scI2B14x", b"type", b"C", 0, 16, 0) + struct.pack("<11scI2B14x", b"length_km", b"N", 0, 8, 2)
            head = 32 + len(fields) + 1
            with open(base + ".dbf", "wb") as fh:
                fh.write(struct.pack("<4BIHH20x", 3, 26, 1, 1, 1, head, 1 + 16 + 8) + fields + b"\r" + b" " + b"Major Highway".ljust(16) + b"12.50".rjust(8))
            f = er.load_features(base + ".shp")
            self.assertEqual(len(f), 1)
            self.assertEqual(f[0]["properties"], {"type": "Major Highway", "length_km": 12.5})
            ls = ed.lines_of(f[0])
            self.assertEqual(len(ls), 2)
            np.testing.assert_array_equal(ls[1], parts[1])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Planar(unittest.TestCase):
    cfg = er.Cfg()

    def assertPlanar(self, net):
        self.assertEqual(er.real_crossings(net), [])

    def test_crossing_is_a_junction(self):
        net = er.planarise(lines_of([feature([[0, 500], [1000, 500]], "a"), feature([[500, 0], [500, 1000]], "b")]), self.cfg)
        self.assertEqual(len(net.edges), 4)
        self.assertEqual(sorted(len(v) for v in net.inc().values()), [1, 1, 1, 1, 4])
        self.assertPlanar(net)

    def test_pass_over_stays_without_a_junction(self):
        net = er.planarise(lines_of([feature([[0, 500], [1000, 500]], "a"), feature([[500, 0], [500, 1000]], "b", pass_over=True)]), self.cfg)
        self.assertEqual(len(net.edges), 2)
        self.assertEqual(len(net.pass_overs), 1)
        np.testing.assert_allclose(rel(net.pass_overs[0]["at"]), [500, 500], atol=0.5)
        self.assertPlanar(net)

    def test_dangling_end_joins(self):
        net = er.planarise(lines_of([feature([[0, 500], [1000, 500]], "a"), feature([[500, 0], [500, 470]], "b")]), self.cfg)      # stops 30 m short
        self.assertEqual(len(net.edges), 3)
        self.assertEqual(sorted(len(v) for v in net.inc().values()), [1, 1, 1, 3])

    def test_far_end_stays_a_dead_end(self):
        net = er.planarise(lines_of([feature([[0, 500], [1000, 500]], "a"), feature([[500, 0], [500, 300]], "b")]), self.cfg)      # 200 m short
        self.assertEqual(len(net.edges), 2)

    def test_overshoot_is_pruned(self):
        net = er.planarise(lines_of([feature([[0, 500], [1000, 500]], "a"), feature([[500, 0], [500, 560]], "b")]), self.cfg)      # 60 m past
        self.assertEqual(len(net.edges), 4)
        er.prune_stubs(net, self.cfg.stub_m)
        self.assertEqual(len(net.edges), 3)

    def test_near_crossings_merge(self):
        # two roads that cross a third 10 m apart: one junction, R5a's 24 m rule
        net = er.planarise(lines_of([feature([[0, 500], [1000, 500]], "a"), feature([[495, 0], [495, 1000]], "b"), feature([[505, 0], [505, 1000]], "c", )]), er.Cfg(dup_m=2.0))
        self.assertEqual(sum(1 for v in net.inc().values() if len(v) > 2), 1)
        self.assertPlanar(net)

    def test_loop_has_no_edge_to_itself(self):
        loop = feature([[0, 0], [500, 0], [500, 500], [0, 500], [0, 0]], "loop")
        net = er.planarise(lines_of([loop]), self.cfg)
        self.assertTrue(all(e["a"] != e["b"] for e in net.edges.values()))
        self.assertGreaterEqual(len(net.edges), 2)

    def test_random_lines_end_planar(self):
        rng = np.random.default_rng(5)
        for _ in range(4):
            feats = []
            for i in range(40):
                p = rng.uniform(0, 4000, (2, 2))
                n = rng.integers(2, 6)
                t = np.linspace(0, 1, n)[:, None]
                xz = p[0] * (1 - t) + p[1] * t + rng.normal(0, 40, (n, 2))
                feats.append(feature(xz, "r%d" % i))
            net = er.planarise(lines_of(feats), self.cfg)
            self.assertPlanar(net)
            nodes = np.array([net.nodes[n] for n in net.inc()])
            d = np.hypot(*(nodes[:, None] - nodes[None]).transpose(2, 0, 1))
            np.fill_diagonal(d, 1e9)
            self.assertGreater(d.min(), self.cfg.merge_m - 1e-6)      # every junction keeps the distance a model needs

    def test_near_collinear_segments_sharing_an_end_do_not_cross(self):
        # Natural Earth, A6 at Lyon: t and w of two nearly parallel segments are noise, and gave a crossing 10 m from the node they share
        a = np.array([[-11451.9, 7936.8], [-11557.2, 7798.9]])
        b = np.array([a[1], a[1] + (a[1] - a[0]) * 1.5 + 1e-7])
        c = np.array([a[1], a[0] + (a[1] - a[0]) * 0.01 + 1e-7])
        self.assertTrue(all(math.hypot(p[0] - a[1, 0], p[1] - a[1, 1]) < 1e-3 for *_, p in er.crossings([a, b])))
        self.assertEqual(len(er.crossings([a, c])), 0)

    def test_small_pieces_go_with_a_mark_unless_a_capital_is_on_them(self):
        net = er.planarise(lines_of([feature([[100, 500], [3900, 500]], "big"), feature([[100, 2000], [900, 2000]], "tiny"), feature([[100, 3000], [900, 3000]], "tiny city")]), self.cfg)
        marks = []
        city = min(net.inc(), key=lambda n: math.hypot(net.nodes[n][0] - X0 - 100.0, net.nodes[n][1] - Z0 - 3000.0))
        self.assertEqual(er.drop_fragments(net, {"c": city}, er.Cfg(min_net_km=3.0), marks), 1)
        self.assertEqual({e["name"] for e in net.edges.values()}, {"big", "tiny city"})
        self.assertEqual((marks[0]["kind"], marks[0]["rule"], marks[0]["road"]), ("road_dropped", "fragment", "tiny"))

    def test_dissolve_keeps_loops_apart(self):
        net = er.planarise(lines_of([feature([[0, 0], [500, 0]], "a"), feature([[500, 0], [1000, 0]], "b")]), self.cfg)
        er.dissolve_degree2(net)
        self.assertEqual(len(net.edges), 1)
        self.assertEqual(er.length(next(iter(net.edges.values()))["xz"]), 1000.0)


class Capitals(unittest.TestCase):
    cfg = er.Cfg(ring_extra_m=40.0)
    cap = {"key": "c", "name": "C", "site": [X0 + 2000.0, Z0 + 2000.0], "radius": 200.0, "far": False, "footprints": []}

    def prep(self, feats, cap=None, hm=None):
        return er.prepare(feats, WIN, "all", self.cfg, hm or FlatHM(), er.Water(), [cap or self.cap], ("Europe",))

    def test_end_inside_goes_to_the_ring_and_spur_reaches_the_centre(self):
        net, centres, marks, counts = self.prep([feature([[0, 2000], [2000, 2000]], "west")])
        cx, cz = self.cap["site"]
        n = centres["c"]
        self.assertLess(math.hypot(net.nodes[n][0] - cx, net.nodes[n][1] - cz), 1.0)
        self.assertEqual(er.real_crossings(net), [])
        comp = er.components(net)
        west = min(net.inc(), key=lambda q: net.nodes[q][0])
        self.assertEqual(comp[west], comp[n])       # road end, ring and centre are one component
        for e in net.edges.values():                # nothing of the road inside the ring but the spur
            if e.get("city") is None:
                self.assertGreater(np.hypot(e["xz"][:, 0] - cx, e["xz"][:, 1] - cz).min(), 240.0 - self.cfg.merge_m)

    def test_a_road_that_also_ends_on_the_centre_leaves_the_spur_whole(self):
        # Natural Earth at Paris: a road ends on the centre and another beside the spur, so spur and road share both nodes of a piece; the duplicate to drop is the road
        cx, cz = rel(self.cap["site"])
        net, centres, marks, counts = self.prep([feature([[0, cz], [cx, cz]], "to the centre"), feature([[cx, cz], [cx + 40, cz + 30], [cx + 300, cz + 900]], "south"), feature([[cx - 60, 0], [cx - 60, cz]], "north")])
        n = centres["c"]
        self.assertLess(math.hypot(net.nodes[n][0] - self.cap["site"][0], net.nodes[n][1] - self.cap["site"][1]), 1.0)
        self.assertEqual(len(set(er.components(net).values())), 1)

    def test_through_road_is_cut_at_the_ring(self):
        net, centres, marks, counts = self.prep([feature([[0, 2000], [4000, 2000]], "through")])
        self.assertGreater(counts["km_inside_rings"], 0.3)
        self.assertEqual(sum(1 for e in net.edges.values() if not e.get("city")), 2)

    def test_end_short_of_the_ring_snaps(self):
        net, centres, marks, counts = self.prep([feature([[0, 2000], [1600, 2000]], "short")])      # 160 m short of the ring
        self.assertEqual([m["kind"] for m in marks], ["capital_end_snapped"])
        self.assertEqual(len(er.components(net).keys() - set()), len(net.inc()))
        comp = er.components(net)
        self.assertEqual(len(set(comp.values())), 1)

    def test_spur_keeps_off_buildings(self):
        cx, cz = self.cap["site"]
        fp = [(cx + 80.0 * math.cos(a), cz + 80.0 * math.sin(a), 10.0) for a in np.linspace(0, 2 * math.pi, 9)[:-1]]
        cap = dict(self.cap, footprints=fp)
        net, centres, marks, counts = self.prep([feature([[0, 2000], [2000, 2000]], "west")], cap)
        spur = next(e for e in net.edges.values() if e.get("shoulder") == self.cfg.spur_shoulder)
        P = er.resample(spur["xz"], 4.0)
        for fx, fz, fr in fp:
            self.assertGreater(np.hypot(P[:, 0] - fx, P[:, 1] - fz).min(), fr + self.cfg.mesh_clear_m - 0.5)      # the finished line: the mesh and its strip off the footprint

    def test_a_landmark_on_the_centre_moves_the_spur_end_not_away(self):
        cx, cz = self.cap["site"]
        cap = dict(self.cap, rects=[(cx + 2.0, cz, 10.0, 10.0, 30.0)], discs=[])          # stands on the centre, as Paris's church nearly does
        net, centres, marks, counts = self.prep([feature([[0, 2000], [2000, 2000]], "west")], cap)
        self.assertNotIn("capital_no_spur", [m["kind"] for m in marks])
        n = centres["c"]
        d = math.hypot(net.nodes[n][0] - cx, net.nodes[n][1] - cz)
        self.assertLess(d, self.cfg.centre_m + 1.0)
        self.assertEqual(len(net.inc()[n]), 1)                                            # the spur's dead end, not a ring node
        spur = next(e for e in net.edges.values() if e.get("shoulder") == self.cfg.spur_shoulder)
        P = er.resample(spur["xz"], 2.0)
        self.assertGreaterEqual(er.footprint_gap(cap, P[:, 0], P[:, 1]).min(), self.cfg.mesh_clear_m)

    def test_closed_wall_means_no_spur_and_a_mark(self):
        cx, cz = self.cap["site"]
        fp = [(cx + 80.0 * math.cos(a), cz + 80.0 * math.sin(a), 30.0) for a in np.linspace(0, 2 * math.pi, 25)[:-1]]
        net, centres, marks, counts = self.prep([feature([[0, 2000], [2000, 2000]], "west")], dict(self.cap, footprints=fp))
        self.assertIn("capital_no_spur", [m["kind"] for m in marks])
        self.assertIn("c", centres)                 # the ring stands for the city

    def test_ring_stops_at_wide_water_and_fills_narrow_water(self):
        cx, cz = self.cap["site"]
        sea = er.Water(boxes=[[cx + 100.0, cz - 1000.0, cx + 1000.0, cz + 1000.0, T.SEA + 25.0]])      # the east of the ring lies in the sea
        net, centres, marks, counts = er.prepare([feature([[0, 2000], [2000, 2000]], "west")], WIN, "all", self.cfg, FlatHM(), sea, [self.cap], ("Europe",))
        for e in net.edges.values():
            self.assertFalse(er.water_runs(e["xz"], FlatHM(), sea) and e.get("shoulder") == self.cfg.shoulder and er.water_runs(e["xz"], FlatHM(), sea)[0]["width_m"] > self.cfg.ring_gap_m)
        self.assertEqual(len(set(er.components(net).values())), 1)
        river = er.Water(boxes=[[cx + 50.0, cz + 150.0, cx + 400.0, cz + 170.0, T.SEA + 25.0]])     # a 20 m river across it
        net2, _, _, _ = er.prepare([feature([[0, 2000], [2000, 2000]], "west")], WIN, "all", self.cfg, FlatHM(), river, [self.cap], ("Europe",))
        self.assertTrue(any(er.water_runs(e["xz"], FlatHM(), river) for e in net2.edges.values()))

    def test_pilot_keeps_the_shortest_way(self):
        a = dict(self.cap, key="a", name="A", site=[X0 + 400.0, Z0 + 2000.0])
        b = dict(self.cap, key="b", name="B", site=[X0 + 3600.0, Z0 + 2000.0])
        feats = [feature([[400, 2000], [3600, 2000]], "direct"), feature([[400, 2000], [2000, 200], [3600, 2000]], "round")]
        net, centres, marks, counts = er.prepare(feats, WIN, "S", er.Cfg(ring_extra_m=40.0), FlatHM(), er.Water(), [a, b], ("Europe",))
        kept = [e for e in net.edges.values() if not e.get("city")]
        self.assertEqual(len(kept), 1)                # the two features share both ends, so `round` must go by its length, not its name
        self.assertLess(np.abs(rel(kept[0]["xz"])[:, 1] - 2000.0).max(), 1.0)


class Router(unittest.TestCase):
    cfg = er.Cfg()

    def test_goes_round_a_hill_inside_the_band(self):
        hm = FlatHM([(X0 + 2000, Z0 + 2000, 300.0, 300.0)])
        net = er.planarise(lines_of([feature([[800, 2000], [3200, 2000]], "a")]), self.cfg)
        er.route_network(net, hm, er.Water(), self.cfg)
        xz = next(iter(net.edges.values()))["xz"]
        self.assertLess(float((hm(xz[:, 0], xz[:, 1]) - T.SEA).max()), 60.0)
        d = er.dist_points_line(xz, np.array([[X0 + 800, Z0 + 2000], [X0 + 3200, Z0 + 2000]]))
        self.assertLessEqual(d.max(), self.cfg.band_m + 1.0)
        np.testing.assert_allclose(rel(xz[0]), [800, 2000], atol=1e-6)

    def test_routed_lines_stay_planar(self):
        rng = np.random.default_rng(3)
        bumps = [(X0 + rng.uniform(0, 4000), Z0 + rng.uniform(0, 4000), rng.uniform(50, 400), rng.uniform(100, 400)) for _ in range(30)]
        feats = [feature([[200, 1000], [3800, 1100]], "a"), feature([[200, 2000], [3800, 1900]], "b"), feature([[1000, 200], [1100, 3800]], "c"), feature([[3000, 200], [2900, 3800]], "d")]
        net = er.planarise(lines_of(feats), self.cfg)
        er.dissolve_degree2(net)
        er.route_network(net, FlatHM(bumps), er.Water(), self.cfg)
        self.assertEqual(er.real_crossings(net), [])

    def test_water_costs(self):
        water = er.Water(boxes=[[X0 + 1500, Z0 + 1500, X0 + 2500, Z0 + 2500, T.SEA + 25.0]])
        net = er.planarise(lines_of([feature([[800, 2000], [3200, 2000]], "a")]), self.cfg)
        hm = FlatHM()
        er.route_network(net, hm, water, er.Cfg(water_k=3.0))
        xz = next(iter(net.edges.values()))["xz"]
        # the lake lies across the whole band: it is crossed, and the crossing is listed
        self.assertTrue(er.water_runs(xz, hm, water))

    def test_wide_water_is_dropped_with_a_mark(self):
        water = er.Water(boxes=[[X0 + 1000, Z0, X0 + 3000, Z0 + 4096, T.SEA + 25.0]])
        net = er.planarise(lines_of([feature([[800, 2000], [3200, 2000]], "a")]), self.cfg)
        marks = []
        gone = er.drop_wide_water(net, FlatHM(), water, {}, [], self.cfg, marks)
        self.assertEqual(gone, 1)
        self.assertEqual(marks[0]["kind"], "road_dropped")
        self.assertEqual(marks[0]["rule"], "D4")


class Heights(unittest.TestCase):
    cfg = er.Cfg()

    def solved(self, feats, hm, water=None):
        net = er.planarise(lines_of(feats), self.cfg)
        er.solve_heights(net, hm, water or er.Water(), self.cfg)
        return net

    def test_grade_limit_holds_across_the_network(self):
        hm = FlatHM([(X0 + 1000, Z0 + 2000, 400.0, 200.0)])
        net = self.solved([feature([[0 + 100, 2000], [3000, 2000]], "a"), feature([[1000, 100], [1000, 3900]], "b")], hm)
        for e in net.edges.values():
            g = np.abs(np.diff(e["y"])) / np.hypot(*np.diff(e["cp"], axis=0).T)
            self.assertLessEqual(g.max(), self.cfg.grade + 1e-9)

    def test_a_junction_has_one_height(self):
        hm = FlatHM([(X0 + 1200, Z0 + 2000, 100.0, 400.0)])
        net = self.solved([feature([[100, 2000], [3000, 2000]], "a"), feature([[1000, 100], [1000, 3900]], "b")], hm)
        at = {}
        for e in net.edges.values():
            at.setdefault(e["a"], []).append(float(e["y"][0]))
            at.setdefault(e["b"], []).append(float(e["y"][-1]))
        for v in at.values():
            self.assertEqual(max(v), min(v))

    def test_earthwork_stays_near_the_hill(self):
        # a 100 m cone: half-way ramps would reach 100 / 2 / (0.5 x grade) m; tightened ones half that
        hm = FlatHM([(X0 + 2000, Z0 + 2000, 100.0, 60.0)])
        net = self.solved([feature([[100, 2000], [3900, 2000]], "a")], hm)
        e = next(iter(net.edges.values()))
        off = np.abs(e["y"] - hm(e["cp"][:, 0], e["cp"][:, 1]))
        far = np.hypot(e["cp"][:, 0] - (X0 + 2000), e["cp"][:, 1] - (Z0 + 2000)) > 60.0 + 100.0 / 2.0 / (self.cfg.grade * self.cfg.grade_margin) + 2.0 * self.cfg.point_m
        self.assertTrue(far.any())
        self.assertLess(off[far].max(), 1e-3)

    def test_fill_cap_takes_the_rest_as_cut(self):
        # RD-11: a 150 m deep, 300 m wide pit: halfway between the envelopes the road would stand ~70 m over its bottom; with the cap no point
        # stands more than tunnel_fill_m over its ground (the rest is cut, bored by the build), without it the old fill comes back
        hm = FlatHM([(X0 + 2000, Z0 + 2000, 200.0, 4000.0), (X0 + 2000, Z0 + 2000, -150.0, 300.0)])     # (a pit in a plateau: its bottom stays over the sea)
        for cap in (0.0, 40.0):
            cfg = er.Cfg(tunnel_fill_m=cap)
            net = er.planarise(lines_of([feature([[100, 2000], [3900, 2000]], "a")]), cfg)
            er.solve_heights(net, hm, er.Water(), cfg)
            e = next(iter(net.edges.values()))
            fill = float((e["y"] - hm(e["cp"][:, 0], e["cp"][:, 1])).max())
            g = np.abs(np.diff(e["y"])) / np.hypot(*np.diff(e["cp"], axis=0).T)
            self.assertLessEqual(g.max(), cfg.grade + 1e-9)
            if cap:
                self.assertLessEqual(fill, cap + 2.0)                     # (the cap is the 8 m samples' ground; a cone's tip lies between them)
                self.assertFalse(e["lake_held"])                     # the cap holds no edge for drop_lake_cuts
            else:
                self.assertGreater(fill, 45.0)

    def test_flat_ground_stays_put(self):
        net = self.solved([feature([[100, 2000], [3000, 2000]], "a")], FlatHM())
        for e in net.edges.values():
            np.testing.assert_allclose(e["y"], T.SEA + 20.0, atol=1e-9)

    def test_over_water_stays_above_it_within_the_grade(self):
        water = er.Water(boxes=[[X0 + 1500, Z0 + 1500, X0 + 1700, Z0 + 2500, T.SEA + 50.0]])
        net = self.solved([feature([[100, 2000], [3000, 2000]], "a")], FlatHM(), water)
        e = next(iter(net.edges.values()))
        over = (e["cp"][:, 0] > X0 + 1500) & (e["cp"][:, 0] < X0 + 1700)
        self.assertTrue((e["y"][over] >= T.SEA + 50.0 + self.cfg.floor_m - 1e-6).all())
        g = np.abs(np.diff(e["y"])) / np.hypot(*np.diff(e["cp"], axis=0).T)
        self.assertLessEqual(g.max(), self.cfg.grade + 1e-9)

    def lake_case(self, banks, hill=100.0):
        """A road over a cone hill, a lake 50 m beside its line (its surface under the road's ground: the bank would spill into it)."""
        cfg = er.Cfg(lake_banks=banks)
        hm = FlatHM([(X0 + 2000, Z0 + 2000, hill, 150.0)])
        water = er.Water(boxes=[[X0 + 1500, Z0 + 2050, X0 + 2500, Z0 + 2400, T.SEA + 15.0]])
        net = er.planarise(lines_of([feature([[100, 2000], [3900, 2000]], "a")]), cfg)
        er.solve_heights(net, hm, water, cfg)
        e = next(iter(net.edges.values()))
        d = er.resample(e["cp"], 8.0)
        y = np.interp(er.arclen(d), er.arclen(e["cp"]), e["y"])
        fill = y - hm(d[:, 0], d[:, 1])
        dist = np.maximum(Z0 + 2050 - d[:, 1], 0.0) + np.where((d[:, 0] < X0 + 1500) | (d[:, 0] > X0 + 2500), np.inf, 0.0)
        reach = cfg.mesh_clear_m + np.maximum(cfg.shoulder, T.CORRIDOR_BANK * np.maximum(fill, 0.0))
        return net, e, fill, reach, dist

    def test_a_bank_stays_out_of_a_lake(self):
        _, e, fill, reach, dist = self.lake_case(False)
        self.assertTrue((reach > dist + 1.0).any(), "without the rule the hill's ramps bank into the lake")
        _, e, fill, reach, dist = self.lake_case(True)
        self.assertLessEqual(float((reach - dist)[fill > 0.5].max(initial=-1.0)), 1.0)
        self.assertTrue(e["lake_held"])
        g = np.abs(np.diff(e["y"])) / np.hypot(*np.diff(e["cp"], axis=0).T)
        self.assertLessEqual(g.max(), self.cfg.grade + 1e-9)

    def test_a_lake_far_away_changes_nothing(self):
        hm = FlatHM([(X0 + 2000, Z0 + 2000, 100.0, 150.0)])
        far = er.Water(boxes=[[X0 + 1500, Z0 + 3600, X0 + 2500, Z0 + 3900, T.SEA + 15.0]])
        a = self.solved([feature([[100, 2000], [3900, 2000]], "a")], hm, far)
        b = self.solved([feature([[100, 2000], [3900, 2000]], "a")], hm)
        np.testing.assert_array_equal(next(iter(a.edges.values()))["y"], next(iter(b.edges.values()))["y"])

    def test_a_road_that_would_cut_too_deep_beside_a_lake_goes(self):
        cfg = er.Cfg(lake_cut_max_m=60.0)
        hm = FlatHM([(X0 + 2000, Z0 + 2000, 300.0, 400.0)])
        water = er.Water(boxes=[[X0 + 1500, Z0 + 2050, X0 + 2500, Z0 + 2400, T.SEA + 15.0]])
        net = er.planarise(lines_of([feature([[100, 2000], [3900, 2000]], "a")]), cfg)
        marks = []
        self.assertEqual(er.drop_lake_cuts(net, hm, water, {}, [], cfg, marks), 1)
        self.assertEqual(len(net.edges), 0)
        self.assertEqual([(m["kind"], m["rule"]) for m in marks if m["kind"] == "road_dropped"], [("road_dropped", "LAKE")])


class Repair(unittest.TestCase):
    cfg = er.Cfg()

    def test_ladder_is_level_then_source_then_grade_then_drop(self):
        hm = FlatHM([(X0 + 2000, Z0 + 2000, 300.0, 300.0)])
        net = er.planarise(lines_of([feature([[800, 2000], [3200, 2000]], "a"), feature([[800, 500], [3200, 500]], "b"), feature([[800, 2000], [800, 500]], "c"), feature([[3200, 2000], [3200, 500]], "d")]), self.cfg)
        er.route_network(net, hm, er.Water(), self.cfg)
        k = next(q for q, e in net.edges.items() if e["name"] == "a" or "a" in e["name"].split(" / "))
        state = {"level": {}, "plateau": {}, "kept": set()}
        marks = []
        for _ in range(8):
            if k not in net.edges:
                break
            xz = net.edges[k]["xz"]             # the rules report the failure on the line as it stands
            at = at_mid = xz[len(xz) // 2]
            spans = [{"road": "x", "rule": "FLAT", "runs": [[[float(at_mid[0]), float(at[1])]]]}]
            if not er.repair_step(net, spans, state, {}, [], self.cfg, marks):
                break
        self.assertEqual(state["level"].get(k), 1)
        self.assertNotIn(k, net.edges)
        self.assertEqual({m["kind"] for m in marks}, {"road_moved", "road_dropped"})      # every move is marked
        self.assertEqual(next(m for m in marks if m["kind"] == "road_dropped")["rule"], "FLAT")

    def test_the_failed_road_is_the_one_repaired(self):
        # two roads 30 m apart: the failure is nearer the other one, the rules name this one
        net = er.planarise(lines_of([feature([[100, 2000], [3900, 2000]], "failed"), feature([[100, 2030], [3900, 2030]], "neighbour")]), er.Cfg(dangle_m=1.0, merge_m=5.0))
        ids = {e["name"]: k for k, e in net.edges.items()}
        net.road_edges = {"r": {ids["failed"]}}
        k = er.edge_near(net, X0 + 2000.0, Z0 + 2025.0, among=net.road_edges["r"])
        self.assertEqual(net.edges[k]["name"], "failed")
        self.assertEqual(net.edges[er.edge_near(net, X0 + 2000.0, Z0 + 2025.0)]["name"], "neighbour")

    def test_stubs_are_marked_when_asked(self):
        net = er.planarise(lines_of([feature([[0, 500], [1000, 500]], "a"), feature([[500, 0], [500, 560]], "b")]), self.cfg)
        marks = []
        self.assertEqual(er.prune_stubs(net, self.cfg.stub_m, marks), 1)
        self.assertEqual((marks[0]["kind"], marks[0]["road"], marks[0]["length_m"]), ("road_stub_removed", "b", 60))

    def test_a_crossing_of_splines_moves_the_road_not_the_ring(self):
        net = er.planarise(lines_of([feature([[100, 2000], [1990, 2000]], "road")]) + [{"xz": np.array([[X0 + 2000.0, Z0 + 1000.0], [X0 + 2000.0, Z0 + 3000.0]]), "name": "ring", "fixed": True, "city": "c", "shoulder": 8.0, "over": False}], er.Cfg(dangle_m=1.0))
        spans = [{"road": "x", "rule": "CROSS", "runs": [[[X0 + 1995.0, Z0 + 2000.0]]]}]
        state = {"level": {}, "plateau": {}, "kept": set()}
        marks = []
        for _ in range(4):
            if any(e["name"] == "road" for e in net.edges.values()):
                er.repair_step(net, spans, state, {}, [], self.cfg, marks)
        self.assertEqual(marks[0]["road"], "road")
        self.assertEqual({e["name"] for e in net.edges.values()}, {"ring"})

    def test_a_spur_that_keeps_failing_goes_and_the_ring_stands_for_the_city(self):
        ring = {"xz": np.array([[X0 + 2000.0, Z0 + 1000.0], [X0 + 2000.0, Z0 + 3000.0]]), "name": "ring", "fixed": True, "city": "c", "shoulder": self.cfg.shoulder, "over": False}
        spur = {"xz": np.array([[X0 + 1000.0, Z0 + 2000.0], [X0 + 2000.0, Z0 + 2000.0]]), "name": "spur", "fixed": True, "city": "c", "shoulder": self.cfg.spur_shoulder, "over": False}
        net = er.planarise([ring, spur], self.cfg)
        k = next(q for q, e in net.edges.items() if e["name"] == "spur")
        end = net.edges[k]["a"]
        centres = {"c": end}
        spans = [{"road": "x", "rule": "FLAT", "runs": [[[X0 + 1500.0, Z0 + 2000.0]]]}]
        marks, state = [], {"level": {}, "plateau": {}, "kept": set()}
        for _ in range(4):
            if k in net.edges:
                er.repair_step(net, spans, state, centres, [dict(key="c", far=False)], self.cfg, marks)
        self.assertNotIn(k, net.edges)
        self.assertEqual(marks[-1]["kind"], "capital_no_spur")
        self.assertIn(centres["c"], net.inc())

    def test_an_edge_that_holds_capitals_together_stays_listed(self):
        net = er.planarise(lines_of([feature([[800, 2000], [3200, 2000]], "a")]), self.cfg)
        k = next(iter(net.edges))
        e = net.edges[k]
        caps = [dict(key="p", far=False), dict(key="q", far=False)]
        centres = {"p": e["a"], "q": e["b"]}
        spans = [{"road": "x", "rule": "FLAT", "runs": [[[float(e["xz"][0, 0]) + 1000.0, float(e["xz"][0, 1])]]]}]
        state = {"level": {}, "plateau": {}, "kept": set()}
        marks = []
        for _ in range(8):
            er.repair_step(net, spans, state, centres, caps, self.cfg, marks)
        self.assertIn(k, net.edges)
        self.assertIn(k, state["kept"])
        self.assertEqual([m for m in marks if m["kind"] == "road_dropped"], [])


class Roads(unittest.TestCase):
    cfg = er.Cfg()

    def roads(self, feats):
        net = er.planarise(lines_of(feats), self.cfg)
        er.solve_heights(net, FlatHM(), er.Water(), self.cfg)
        return net, er.check_network(net, self.cfg)

    def test_through_road_is_one_road_with_inner_junctions(self):
        net, (roads, at_node, regions, nets, classes, edges) = self.roads([feature([[100, 2000], [3900, 2000]], "a"), feature([[2000, 100], [2000, 2000]], "branch")])
        self.assertEqual(len(roads), 2)
        through = max(roads, key=lambda r: len(r["points"]))
        branch = min(roads, key=lambda r: len(r["points"]))
        self.assertEqual(branch["junctions"][0]["at"] if "junctions" in branch else None, "end") if "junctions" in branch else self.assertIsInstance(through["junctions"][0]["at"], int)
        self.assertEqual(len(set(regions.values())), 1)
        self.assertEqual(sorted(cl["ends"] for cl in classes.values() if cl["ends"] > 2), [3])

    def test_x_is_two_through_roads(self):
        net, (roads, at_node, regions, nets, classes, edges) = self.roads([feature([[100, 2000], [3900, 2000]], "a"), feature([[2000, 100], [2000, 3900]], "b")])
        self.assertEqual(len(roads), 2)
        self.assertEqual(sorted(cl["ends"] for cl in classes.values() if cl["ends"] > 2), [4])
        self.assertEqual(er.crossings_without_junction(roads, nets, classes), [])

    def test_counts_a_crossing_without_a_junction(self):
        a = {"kind": "road", "name": "a", "source": "a", "points": [[0, 1024, 500], [500, 1024, 500], [1000, 1024, 500]], "segments": 1, "closed": False, "shoulder": 8.0}
        b = {"kind": "road", "name": "b", "source": "b", "points": [[500, 1024, 0], [500, 1024, 400], [500, 1024, 1000]], "segments": 1, "closed": False, "shoulder": 8.0}
        nets, classes = T.resolve([a, b])
        self.assertEqual(len(er.crossings_without_junction([a, b], nets, classes)), 1)
        self.assertEqual(er.crossings_without_junction([a, b], nets, classes, [{"at": [500.0, 500.0], "roads": ["a", "b"]}]), [])
        self.assertEqual(len(er.crossings_without_junction([a, b], nets, classes, [{"at": [500.0, 500.0], "roads": ["c", "d"]}])), 1)      # another pair's pass-over excuses nothing

    def test_pieces_stay_under_800(self):
        net, (roads, at_node, regions, nets, classes, edges) = self.roads([feature([[100, 2000], [3900, 2000]], "a")])
        self.assertLess(max(er.piece_lengths(roads, nets)), 800.0)

    def test_two_networks_two_regions(self):
        net, (roads, at_node, regions, nets, classes, edges) = self.roads([feature([[100, 1000], [3900, 1000]], "a"), feature([[100, 3000], [3900, 3000]], "b")])
        self.assertEqual(len(set(regions.values())), 2)

    def test_strokes_never_visit_a_node_twice(self):
        square = feature([[500, 500], [1500, 500], [1500, 1500], [500, 1500], [500, 500]], "square")
        net, (roads, at_node, regions, nets, classes, edges) = self.roads([square, feature([[100, 500], [500, 500]], "in")])
        self.assertEqual(er.crossings_without_junction(roads, nets, classes), [])
        for r in roads:
            P = np.array(r["points"])
            self.assertGreater(np.hypot(*(P[0] - P[-1])[[0, 2]]), 1.0)


class Window_(unittest.TestCase):
    def test_sub_window_keeps_the_projection(self):
        win = er.PROFILES["europe65"]
        w = er.sub_window(win, 3, 8, 4, 4)
        self.assertEqual((w.ox, w.oz, w.size, w.tile_m), (-15360.0, -7168.0, 16384.0, 512.0))
        np.testing.assert_allclose(w.lonlat_to_world(2.35, 48.85), win.lonlat_to_world(2.35, 48.85), atol=1e-6)


class Invented(unittest.TestCase):
    def test_schema_and_the_things_a_file_has(self):
        win = er.PROFILES["europe65"]
        caps = [{"key": k, "name": n, "site": list(s), "radius": 400.0, "footprints": [], "far": k == "london"} for k, n, s in
                (("london", "London", (-7272, -1928)), ("paris", "Paris", (-5472, 1128)), ("berlin", "Berlin", (2584, -3096)), ("rome", "Rome", (1944, 8344)))]
        d = er.invent(caps, win)
        ls = er.feature_lines(d["features"], win)
        self.assertGreater(len(ls), len(er.LINKS))        # split features and the duplicate
        self.assertTrue(all(er.keep_type(n, "M", ("Europe",)) for n in ls))
        self.assertEqual(json.loads(json.dumps(d))["type"], "FeatureCollection")


def fixture_map(path):
    """A 2049 x 2049 map, row 0 = Z max, as the builder writes it: rolling land, a steep hill, a river across, a lake box."""
    n = 2049
    px = 2.0
    c, r = np.meshgrid(np.arange(n) * px, np.arange(n) * px)
    x, z = c, 4096.0 - r                # window-relative
    h = 30.0 + 12.0 * np.sin(x / 310.0) * np.cos(z / 270.0) + 200.0 * np.clip(1.0 - np.hypot(x - 3100.0, z - 900.0) / 420.0, 0.0, 1.0)
    river = np.abs(z - (1500.0 + 80.0 * np.sin(x / 400.0))) < 22.0
    h = np.where(river, -4.0, h)
    np.save(path, h.astype(np.float32))


class WholePipeline(unittest.TestCase):
    """Bake and rules are the real ones. The fixture has crossings, a pass-over, a duplicate, a dangling end, a split feature, a capital and a road cut by a ring."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="earth_roads_")
        cls.hm = os.path.join(cls.tmp, "heightmap.npy")
        fixture_map(cls.hm)
        fp = [(X0 + 1000.0 + 40.0 * math.cos(a), Z0 + 3000.0 + 40.0 * math.sin(a), 6.0) for a in (0.3, 1.5, 2.8, 4.2)]
        cls.caps = [{"key": "a", "name": "Aville", "site": [X0 + 1000.0, Z0 + 3000.0], "radius": 100.0, "footprints": fp, "far": False},
                    {"key": "b", "name": "Bburg", "site": [X0 + 3300.0, Z0 + 3000.0], "radius": 100.0, "footprints": [], "far": False}]
        feats = [
            feature([[200, 2000], [1500, 2100], [3800, 2000]], "east-west"),        # crosses the two below
            feature([[1000, 3000], [1050, 2100], [1000, 600]], "north-south a"),    # from the capital over the river
            feature([[3300, 3000], [3250, 2300]], "b south"),                       # split: shares an end with the next
            feature([[3250, 2300], [3200, 2030]], "b south"),                       # dangling: stops 30 m short of east-west
            feature([[3800, 2000], [1500, 2100], [200, 2000]], "copy"),             # the first again, reversed
            feature([[2200, 3700], [2300, 3400], [2200, 300]], "north-south b"),    # crosses east-west and the river
            feature([[300, 3600], [3800, 3700]], "over", pass_over=True),           # meant to pass over north-south b
        ]
        cls.out = os.path.join(cls.tmp, "out")
        cls.s = er.build(feats, WIN, "fixture", "all", cls.hm, er.Water(), cls.caps, cls.out, cfg=er.Cfg(ring_extra_m=40.0), log=lambda m: None)
        with open(os.path.join(cls.out, "roads.json"), encoding="utf-8") as fh:
            cls.roads = json.load(fh)
        with open(os.path.join(cls.out, "road_marks.json"), encoding="utf-8") as fh:
            cls.marks = json.load(fh)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_no_crossing_without_a_junction(self):
        self.assertEqual(self.s["crossings_without_junction"], [])

    def test_rules_pass_or_are_listed(self):
        self.assertEqual(self.s["rule_errors"], [])

    def test_capitals_are_one_region(self):
        self.assertTrue(self.s["continental_one_region"], self.s["reach"])
        self.assertEqual(self.s["reach"]["a"], self.s["reach"]["b"])

    def test_output_format(self):
        d = self.roads
        self.assertEqual((d["format"], d["gen"], d["frame"]), ("jc3proj-entities", "earth_roads", "world"))
        names = [e["name"] for e in d["entities"]]
        self.assertEqual(len(names), len(set(names)))
        for e in d["entities"]:
            self.assertEqual((e["kind"], e["gen"], e["parent"]), ("road", "earth_roads", "$layer"))
            self.assertIn("shoulder", e["props"])
            self.assertFalse(e["props"]["closed"])
        # the file resolves as written
        cvs = [dict(e["props"], kind="road", name=e["name"]) for e in d["entities"]]
        T.resolve(cvs)

    def test_marks(self):
        kinds = self.marks["kinds"]
        self.assertGreaterEqual(kinds.get("road_water_fill", 0), 1)        # the river
        self.assertEqual(kinds.get("road_pass_over"), 1)
        fills = [m for m in self.marks["marks"] if m["kind"] == "road_water_fill"]
        self.assertTrue(all(m["width_m"] < 200.0 for m in fills))

    def test_grade_and_pieces(self):
        # solved under grade x 0.9 at the control points (10.8 % at D5's 12 %); the spline's samples a little over (was 0.095 at 8 %)
        self.assertLessEqual(self.s["worst"]["grade"], er.Cfg().grade * 1.19)
        self.assertLess(self.s["counts"]["piece_max_m"], 800.0)

    def test_preview_exists(self):
        from PIL import Image
        with Image.open(os.path.join(self.out, "preview.png")) as im:
            self.assertGreater(im.size[0], 500)


if __name__ == "__main__":
    unittest.main()
