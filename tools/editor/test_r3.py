"""Offline tests of R3 sea lanes (r6_track.resolve(kind="sea_lane"), r6_build.build_sea_lanes / graph_network on the water graph /
check_water, the tracks step's depth check, the schema entry) on the real vanilla water graph. From workspace/:
  python -m unittest tools.editor.test_r3 -v

Covers: a closed ring (own component, new region id, vanilla edges / nodes untouched, CRoadObjects with road_type 1 and the
lane flags), an open lane joined to a vanilla lane's node (shared node, the vanilla component's region) and to a lane of the
build, the refusals (size, height off sea level, unknown lane / vanilla id), the water-depth check of the tracks step.
"""
import contextlib
import io
import json
import os
import shutil
import struct
import sys
import types
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, os.path.join(WS, "tools"))
sys.path.insert(0, HERE)
import propfile  # noqa: E402
import r6_build  # noqa: E402
import r6_track  # noqa: E402
import rtpc  # noqa: E402

TMP = os.path.join(WS, "build", "r3", "tmp")
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"
WATER = r6_build.WATER_GRAPH
VANILLA_LANE = "321054A595860000"          # vanilla edge 127: start node (-3407.0, 1024.0, 5621.2), degree 3, region 1
VANILLA_NODE = (-3407.0, 1024.0, 5621.2)


def quiet(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = fn(*a, **k)
    return r, buf.getvalue()


def ring(cx=-10000.0, cz=6000.0, r=400.0, n=12, y=1024.0):
    return [[cx + r * np.cos(2 * np.pi * i / n), y, cz + r * np.sin(2 * np.pi * i / n)] for i in range(n)]


def line(x0, z0, x1, z1, n=5, y=1024.0):
    return [[x0 + (x1 - x0) * t, y, z0 + (z1 - z0) * t] for t in np.linspace(0, 1, n)]


def build(tag, lanes):
    """build_sea_lanes + check over lane dicts {name, points, closed, junctions, segments, size, ...}: (out, report, log, ok)."""
    out = os.path.join(TMP, tag)
    shutil.rmtree(out, ignore_errors=True)
    base = os.path.join(TMP, tag + "_index")
    os.makedirs(os.path.join(base, os.path.dirname(INDEX)), exist_ok=True)
    with open(os.path.join(base, INDEX), "wb") as f:
        f.write(propfile.write_node({"values": {}, "children": {}}))
    cfgs = []
    for r in lanes:
        cv = {"kind": "sea_lane", "name": r["name"], "points": [list(map(float, p)) for p in r["points"]],
              "segments": r.get("segments", 2)}
        cp = os.path.join(TMP, "%s_%s.sea.json" % (tag, r["name"]))
        json.dump(cv, open(cp, "w"))
        cfg = {"curve": cp, "name": "r3t_" + tag + "_" + r["name"], "entity": r["name"]}
        cfg.update({k: r[k] for k in r if k not in ("name", "points", "segments")})
        cfgs.append(cfg)
    loc = {"location": "locations/world_locations/r3test/%s_sea" % tag, "index": INDEX, "index_from": base}
    report, log = quiet(r6_build.build_sea_lanes, cfgs, loc, out)
    ok, log2 = quiet(r6_build.check, out, None, report)
    return out, report, log + log2, ok


def graph(out):
    return r6_build.load_adf(open(os.path.join(out, WATER), "rb").read())[2][0]


def vgraph():
    return r6_build.load_adf(r6_build.vanilla(WATER))[2][0]


class Vanilla(unittest.TestCase):
    def test_every_vanilla_lane_object_has_a_spline_and_graph_id(self):
        sp = r6_build.water_splines()
        self.assertEqual(len(sp), 601)
        self.assertEqual(len(set(sp) & set(vgraph()["EdgeMap"])), 601)

    def test_object_id_round_trip(self):
        oid = struct.pack("<II", 0x12345678, 0xABCD)
        self.assertEqual(r6_build.object_id_of(r6_build.graph_id(oid)), oid)

    def test_graph_nodes_water(self):
        label, edges, pos, deg, regions = r6_track.graph_nodes("vanilla", "sea")
        self.assertEqual(len(edges), 615)
        self.assertIn(int(VANILLA_LANE, 16), edges)
        na, nb, sp, e = edges[int(VANILLA_LANE, 16)]
        self.assertTrue(np.allclose(pos[na], VANILLA_NODE, atol=0.1))
        self.assertEqual(deg[na], 3)
        self.assertIsNotNone(sp)                         # a lane with an object in water_roads.blo has its spline


class Ring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out, cls.report, cls.log, cls.ok = build("ring", [{"name": "ring", "points": ring(), "segments": 4, "size": 3,
                                                               "authority_only": True}])

    def test_check_passes(self):
        self.assertTrue(self.ok, self.log)

    def test_graph_appended_and_vanilla_untouched(self):
        g, v = graph(self.out), vgraph()
        self.assertEqual(len(g["Edges"]), len(v["Edges"]) + 4)
        self.assertEqual(len(g["Nodes"]), len(v["Nodes"]) + 4)
        self.assertEqual(list(g["EdgeMap"])[:615], list(v["EdgeMap"]))
        self.assertEqual(list(g["EdgeRegions"])[:615], list(v["EdgeRegions"]))
        self.assertEqual(set(list(g["EdgeRegions"])[615:]), {max(v["EdgeRegions"]) + 1})         # one new component
        for i in range(len(v["Nodes"])):
            self.assertEqual(tuple(g["Nodes"][i]["Position"]), tuple(v["Nodes"][i]["Position"]))
        # a ring: every new node has two edges, the lengths add up to the circumference
        self.assertEqual({g["Nodes"][i]["EdgesCount"] for i in range(len(v["Nodes"]), len(g["Nodes"]))}, {2})
        L = sum(g["Edges"][e]["Length"] for e in range(615, 619)) / 10.0
        self.assertAlmostEqual(L, 2 * np.pi * 400.0, delta=40.0)

    def test_samples_at_sea_level(self):
        g = graph(self.out)
        ys = [s["Y"] for s in g["EdgeSamples"]["Samples"] if s["EdgeId"] >= 615]
        self.assertTrue(ys)
        self.assertTrue(all(abs(y - 10240) <= 30 for y in ys))                                 # within 3 m of sea level



    def test_objects(self):
        root = blo_of(os.path.join(self.out, "locations/world_locations/r3test/ring_sea.nl"))
        self.assertEqual(len(root.children), 4)
        for n in root.children:
            self.assertEqual(n.get(r6_build.ROAD_TYPE), struct.pack("<i", 1))              # WATER
            self.assertEqual(n.get(r6_build.SIZE), struct.pack("<i", 3))
            self.assertEqual(n.get(r6_build.AUTHORITY_ONLY), struct.pack("<i", 1))
            self.assertEqual(n.get(r6_build.NO_SPAWN), struct.pack("<i", 0))
            self.assertEqual(n.get(r6_build.TRAVERSE_TYPE), struct.pack("<i", 0))
            self.assertEqual(n.get(r6_build.VISUAL), struct.pack("<i", r6_build.SEA_VISUAL))
            self.assertEqual(n.get(r6_build.BANKING), struct.pack("<I", 0))                 # empty per-point arrays
            self.assertEqual(n.get(r6_build.LAYER2), struct.pack("<I", 0))
            self.assertTrue(n.get(r6_build.NAME).startswith(b"r3t_ring_ring.lane"))
        ids = {r6_build.graph_id(n.get(r6_build.OID)) for n in root.children}
        self.assertEqual(ids, set(self.report["lanes"][0]["edges"]))
        self.assertTrue(ids <= set(graph(self.out)["EdgeMap"]))

    def test_index_gets_the_location(self):
        idx = propfile.Reader(open(os.path.join(self.out, INDEX), "rb").read()).node()
        self.assertIn(r6_build.HX("locations/world_locations/r3test/ring_sea"), idx["children"])


class Open(unittest.TestCase):
    def test_open_lane_joins_a_vanilla_node_and_a_ring(self):
        ring_pts = ring()
        out_lane = line(ring_pts[0][0], ring_pts[0][2], VANILLA_NODE[0] + 3.0, VANILLA_NODE[2] - 2.0, n=7)     # ends 3.6 m off
        out, report, log, ok = build("open", [
            {"name": "ring", "points": ring_pts, "segments": 3},
            {"name": "out", "points": out_lane, "segments": 1, "closed": False, "size": 4,
             "junctions": [{"at": "start", "to": {"lane": "ring", "point": 0}},
                           {"at": "end", "to": {"vanilla": VANILLA_LANE, "end": "start"}}]}])
        self.assertTrue(ok, log)
        g, v = graph(out), vgraph()
        self.assertEqual(len(g["Edges"]), 615 + 3 + 1)
        self.assertEqual(len(g["Nodes"]), len(v["Nodes"]) + 3)                     # ring nodes only: the vanilla node is reused
        node = next(i for i, n in enumerate(v["Nodes"]) if np.allclose(list(n["Position"]), VANILLA_NODE, atol=0.1))
        self.assertEqual(g["Nodes"][node]["EdgesCount"], v["Nodes"][node]["EdgesCount"] + 1)
        self.assertEqual(g["Edges"][618]["NodeB"], node)
        # the whole network is the vanilla component's region: the ring and the lane carry its id
        reg = list(v["EdgeRegions"])[next(e for e, m in enumerate(v["EdgeMap"]) if m == int(VANILLA_LANE, 16))]
        self.assertEqual(set(list(g["EdgeRegions"])[615:]), {reg})
        self.assertEqual(len(report["junctions"]), 2)

    def test_dead_end_lane(self):
        out, _, log, ok = build("dead", [{"name": "d", "points": line(-10000, 6000, -9000, 6000), "segments": 1, "closed": False}])
        self.assertTrue(ok, log)
        g = graph(out)
        self.assertEqual([g["Nodes"][i]["EdgesCount"] for i in (len(g["Nodes"]) - 2, len(g["Nodes"]) - 1)], [1, 1])


class Refusals(unittest.TestCase):
    def test_size(self):
        with self.assertRaises(SystemExit):
            build("badsize", [{"name": "s", "points": ring(), "size": 5}])

    def test_height_off_sea_level(self):
        with self.assertRaises(SystemExit):
            build("high", [{"name": "h", "points": ring(y=1030.0)}])

    def test_unknown_lane_and_vanilla_id(self):
        with self.assertRaises(SystemExit):
            r6_track.resolve([{"kind": "sea_lane", "name": "a", "segments": 1, "closed": False, "points": line(0, 0, 100, 0),
                               "junctions": [{"at": "start", "to": {"lane": "nope", "point": 0}}]}], "sea_lane")
        with self.assertRaises(SystemExit):
            r6_track.resolve([{"kind": "sea_lane", "name": "a", "segments": 1, "closed": False, "points": line(0, 0, 100, 0),
                               "junctions": [{"at": "start", "to": {"vanilla": "0123456789ABCDEF", "end": "start"}}]}], "sea_lane")

    def test_a_road_id_is_not_a_water_id(self):
        # 57D27048BA9B0000 is a dead end of the ROAD graph, not in the water graph
        with self.assertRaises(SystemExit):
            r6_track.resolve([{"kind": "sea_lane", "name": "a", "segments": 1, "closed": False, "points": line(0, 0, 100, 0),
                               "junctions": [{"at": "start", "to": {"vanilla": "57D27048BA9B0000", "end": "start"}}]}], "sea_lane")


class DepthCheck(unittest.TestCase):
    """The tracks step refuses a lane that crosses land or shallows of the island's own heightmap."""

    def run_check(self, floor_m, props=None, pts=None):
        from steps import heightmap, tracks
        os.makedirs(TMP, exist_ok=True)
        tmp = os.path.join(TMP, "hm_depth.npy")
        np.save(tmp, np.full((65, 65), floor_m, np.float32))
        b = types.SimpleNamespace(cell=(1, 5))
        orig = heightmap.H
        heightmap.H = lambda _b: tmp
        try:
            f = {"name": "l", "props": props or {}}
            cv = {"kind": "sea_lane", "name": "l", "segments": 1, "closed": False,
                  "points": pts or line(-11000, 6000, -10000, 6000)}
            tracks.sea_depth_check(b, f, cv)
        finally:
            heightmap.H = orig

    def test_deep_water_passes(self):
        self.run_check(-30.0)

    def test_shallows_fail(self):
        from steps.context import StepError
        with self.assertRaises(StepError):
            self.run_check(-1.0)

    def test_min_depth_is_a_property(self):
        self.run_check(-5.0, {"min_depth": 4.0})
        from steps.context import StepError
        with self.assertRaises(StepError):
            self.run_check(-5.0, {"min_depth": 8.0})

    def test_outside_the_cell_is_not_checked(self):
        self.run_check(+50.0, pts=line(-6000, 6000, -5000, 6000))


class Merger(unittest.TestCase):
    def test_two_projects_water_graphs_merge(self):
        """The mod merger's road-graph adapter (M3) takes the single-instance water graph: both projects' lanes survive."""
        from modmerge.test_m2 import van, merge, out_bytes
        out1, _, log, ok1 = build("m_a", [{"name": "a", "points": ring(-10000, 6000, 300, 8), "segments": 2}])
        out2, _, log, ok2 = build("m_b", [{"name": "b", "points": line(-9000, 6500, -8000, 6500), "segments": 1, "closed": False}])
        self.assertTrue(ok1 and ok2)
        mods = [("a", open(os.path.join(out1, WATER), "rb").read()), ("b", open(os.path.join(out2, WATER), "rb").read())]
        data = out_bytes(merge(WATER, van(WATER), mods), mods)
        g = r6_build.load_adf(data)[2][0]
        self.assertEqual(len(g["Edges"]), 615 + 2 + 1)
        self.assertEqual(len(g["Nodes"]), len(vgraph()["Nodes"]) + 2 + 2)
        os.makedirs(os.path.join(TMP, "merged", "global"), exist_ok=True)
        p = os.path.join(TMP, "merged", WATER)
        with open(p, "wb") as f:
            f.write(data)
        ok, log = quiet(r6_build.check_water, p)
        self.assertTrue(ok, log)


class Schema(unittest.TestCase):
    def test_kind_and_tooltips(self):
        import jc3proj
        k = jc3proj.load_schema()["kinds"]["sea_lane"]
        names = [p["name"] for p in k["props"]]
        for want in ("points", "segments", "closed", "junctions", "size", "traffic", "authority_only", "no_traffic", "no_spawn",
                     "no_large_vehicles", "traffic_scalar", "min_depth"):
            self.assertIn(want, names)
        self.assertTrue(k["tooltip"])
        for p in k["props"]:
            self.assertTrue(p.get("tooltip"), p["name"])
        self.assertIn("sea_lane", jc3proj.ENTITY_KINDS)


def blo_of(path):
    from asset_bundles import sarc_entries
    d = open(path, "rb").read()
    for n, o, s in sarc_entries(d):
        if n.endswith(".blo"):
            return rtpc.parse(d[o:o + s])
    raise ValueError("no .blo in " + path)


if __name__ == "__main__":
    unittest.main()
