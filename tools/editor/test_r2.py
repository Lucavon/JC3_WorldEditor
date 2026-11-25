"""Offline tests of R2 road networks (r6_track.resolve, r6_build.build_roads / graph_network / check_network) on the real
vanilla road graph (build/assets.db). From workspace/:  python -m unittest tools.editor.test_r2 -v

Covers: open roads and T-junctions inside one build, joining a vanilla road end (shared vanilla node, its component's
region), bridging two vanilla components (one region), joining another project's road by its build output and merging the
two with the mod merger's road-graph adapter (node fused by position), and the refusals / check errors.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, os.path.join(WS, "tools"))
import propfile  # noqa: E402
import r6_build  # noqa: E402
import r6_track  # noqa: E402

TMP = os.path.join(WS, "build", "r2", "tmp")
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"
ROAD = r6_build.ROAD_GRAPH
DEAD_END = "57D27048BA9B0000"      # vanilla edge 2176: start node (-4513.8, 1026.7, -404.7) is a dead end (degree 1)


def quiet(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = fn(*a, **k)
    return r, buf.getvalue()


def line(x0, z0, x1, z1, n=6, y=1030.0):
    return [[x0 + (x1 - x0) * t, y, z0 + (z1 - z0) * t] for t in np.linspace(0, 1, n)]


def build(tag, roads):
    """build_roads + check over road dicts {name, points, closed, junctions, segments, ...}. Returns (out, report, log)."""
    out = os.path.join(TMP, tag)
    shutil.rmtree(out, ignore_errors=True)
    base = os.path.join(TMP, tag + "_index")
    os.makedirs(os.path.join(base, os.path.dirname(INDEX)), exist_ok=True)
    with open(os.path.join(base, INDEX), "wb") as f:
        f.write(propfile.write_node({"values": {}, "children": {}}))
    cfgs = []
    for r in roads:
        cv = {"kind": "road", "name": r["name"], "points": r["points"], "segments": r.get("segments", 2), "half_width": 6.0,
              "shoulder": 8.0}
        cp = os.path.join(TMP, "%s_%s.curve.json" % (tag, r["name"]))
        json.dump(cv, open(cp, "w"))
        cfg = {"curve": cp, "name": "r2t_" + tag + "_" + r["name"], "entity": r["name"], "direction": r.get("direction", "both")}
        cfg.update({k: r[k] for k in ("closed", "junctions") if k in r})
        cfgs.append(cfg)
    loc = {"location": "locations/world_locations/r2test/%s_roads" % tag, "index": INDEX, "index_from": base}
    report, log = quiet(r6_build.build_roads, cfgs, loc, out)
    ok, log2 = quiet(r6_build.check, out, report)
    return out, report, log + log2, ok


def graph(out):
    return r6_build.decode_graph(open(os.path.join(out, ROAD), "rb").read())


def vgraph():
    return r6_build.decode_graph(r6_build.vanilla(ROAD))


class Resolve(unittest.TestCase):
    def test_loop_without_junctions_is_the_old_split(self):
        pts = np.column_stack([np.cos(np.linspace(0, 6, 32)) * 300, np.full(32, 1030.0), np.sin(np.linspace(0, 6, 32)) * 300])
        cv = {"kind": "road", "points": pts.tolist(), "segments": 4}
        nets, _ = r6_track.resolve([cv])
        got = r6_track.net_segments(cv, nets[0])
        old = r6_build.segments(cv)
        self.assertEqual(len(got), len(old))
        for (sp, idx, _, _), o, oi in zip(got, old, r6_build.segment_indices(cv)):
            self.assertTrue(np.array_equal(sp, o))
            self.assertEqual(idx, oi)

    def test_t_snaps_and_splits(self):
        loop = {"kind": "road", "name": "loop", "segments": 2,
                "points": [[0, 1030, 0], [100, 1030, 0], [100, 1030, 100], [0, 1030, 100]]}
        spur = {"kind": "road", "name": "spur", "segments": 1, "closed": False,
                "points": [[102, 1031, 3], [200, 1030, -50], [300, 1030, -60]],
                "junctions": [{"at": "start", "to": {"road": "loop", "point": 1}}]}
        nets, classes = r6_track.resolve([loop, spur])
        self.assertEqual(nets[0]["cuts"], [0, 1, 2])                 # point 1 added to the loop's cuts
        self.assertEqual(nets[1]["points"][0].tolist(), [100, 1030, 0])
        self.assertEqual(nets[0]["keys"][1], nets[1]["keys"][0])
        self.assertEqual(classes[nets[0]["keys"][1]]["ends"], 3)
        h0 = nets[1]["handles"][0]                                    # T branch: straight extension of its own line
        self.assertTrue(np.allclose(h0, 2 * nets[1]["points"][0] - nets[1]["points"][1]))

    def test_end_to_end_handles_are_c1(self):
        a = {"kind": "road", "name": "a", "segments": 1, "closed": False, "points": line(0, 0, 100, 0, 3)}
        b = {"kind": "road", "name": "b", "segments": 1, "closed": False, "points": line(100, 0, 100, 100, 3),
             "junctions": [{"at": "start", "to": {"road": "a", "point": "end"}}]}
        nets, _ = r6_track.resolve([a, b])
        self.assertTrue(np.allclose(nets[0]["handles"][1], nets[1]["points"][1]))
        self.assertTrue(np.allclose(nets[1]["handles"][0], nets[0]["points"][-2]))

    def test_refusals(self):
        far = {"kind": "road", "name": "f", "segments": 1, "closed": False, "points": line(0, 0, 100, 0, 3),
               "junctions": [{"at": "end", "to": {"road": "g", "point": "start"}}]}
        g = {"kind": "road", "name": "g", "segments": 1, "closed": False, "points": line(150, 0, 200, 0, 3)}
        with self.assertRaises(SystemExit):
            quiet(r6_track.resolve, [far, g])                         # 50 m apart
        with self.assertRaises(SystemExit):
            quiet(r6_track.resolve, [{"kind": "rail", "name": "r", "segments": 1, "closed": False,
                                      "points": line(0, 0, 100, 0, 3)}])
        with self.assertRaises(SystemExit):
            quiet(r6_track.resolve, [{"kind": "road", "name": "c", "segments": 2, "points": line(0, 0, 100, 50, 4),
                                      "junctions": [{"at": "start", "to": {"road": "x"}}]}])     # loop has no start
        with self.assertRaises(SystemExit):
            quiet(r6_track.resolve, [{"kind": "road", "name": "v", "segments": 1, "closed": False,
                                      "points": line(0, 0, 100, 0, 3),
                                      "junctions": [{"at": "start", "to": {"vanilla": DEAD_END, "end": "middle"}}]}])


class Networks(unittest.TestCase):
    def test_t_and_dead_ends_in_one_build(self):
        loop = {"name": "loop", "segments": 2, "points": [[-14000, 1030, 14000], [-13800, 1030, 14000],
                                                         [-13800, 1030, 14200], [-14000, 1030, 14200]]}
        link = {"name": "link", "segments": 2, "closed": False, "points": line(-13800, 14000, -13500, 13900, 5),
                "junctions": [{"at": "start", "to": {"road": "loop", "point": 1}}]}
        spur = {"name": "spur", "segments": 1, "closed": False, "points": line(-13650, 13950, -13600, 13800, 4),
                "junctions": [{"at": "start", "to": {"road": "link", "point": 2}}]}
        out, rep, log, ok = build("net", [loop, link, spur])
        self.assertTrue(ok, log)
        g, ex = graph(out)
        v, _ = vgraph()
        nv = len(v["Edges"])
        E = g["Edges"]
        deg = {}
        for e in range(nv, len(E)):
            for k in ("NodeA", "NodeB"):
                deg[E[e][k]] = g["Nodes"][E[e][k]]["EdgesCount"]
        self.assertEqual(len(E) - nv, 3 + 2 + 1)                      # loop split at the T: 3 pieces
        self.assertEqual(sorted(deg.values()), [1, 1, 2, 2, 3, 3])
        self.assertEqual(len(set(list(g["EdgeRegions"])[nv:])), 1)
        self.assertEqual(len(rep["junctions"]), 2)

    def test_join_vanilla_dead_end(self):
        label, edges, pos, degs, regions = r6_track.graph_nodes("vanilla")
        na, nb, sp, e = edges[int(DEAD_END, 16)]
        p = np.asarray(pos[na])
        d = (p - sp[2]) / np.linalg.norm(p - sp[2])                   # continue the vanilla road past its dead end
        pts = [(p + d * t).tolist() for t in (0, 60, 120, 180)]
        r = {"name": "ext", "segments": 2, "closed": False, "points": pts,
             "junctions": [{"at": "start", "to": {"vanilla": DEAD_END, "end": "start"}}]}
        out, rep, log, ok = build("van", [r])
        self.assertTrue(ok, log)
        g, ex = graph(out)
        v, vex = vgraph()
        nv = len(v["Edges"])
        self.assertEqual(len(g["Nodes"]), len(v["Nodes"]) + 2)        # the vanilla node is shared, 2 new nodes
        self.assertEqual(g["Nodes"][na]["EdgesCount"], 2)
        self.assertIn(nv, list(g["NodeEdges"])[g["Nodes"][na]["EdgesOffset"]:][:2])
        self.assertEqual(set(list(g["EdgeRegions"])[nv:]), {regions[e]})
        self.assertEqual(list(g["EdgeRegions"])[:nv], list(v["EdgeRegions"]))
        sp0 = np.asarray(list(ex["RoadInfos"][nv]["SplinePoints"]), float).reshape(-1, 4)
        self.assertTrue(np.allclose(sp0[0, :3], sp[2]))               # handle = the vanilla road's next point (C1)
        self.assertIn("1 existing nodes joined", log)

    def test_bridge_two_vanilla_components(self):
        label, edges, pos, degs, regions = r6_track.graph_nodes("vanilla")
        ends = [(oid, na, e) for oid, (na, nb, sp, e) in edges.items() if degs[na] == 1]
        a = next(x for x in ends if x[0] == int(DEAD_END, 16))
        pa = np.asarray(pos[a[1]])
        b = min((x for x in ends if regions[x[2]] != regions[a[2]]),
                key=lambda x: np.linalg.norm(np.asarray(pos[x[1]]) - pa))
        pb = np.asarray(pos[b[1]])
        n = 8
        pts = [(pa + (pb - pa) * t).tolist() for t in np.linspace(0, 1, n)]
        r = {"name": "bridge", "segments": 3, "closed": False, "points": pts,
             "junctions": [{"at": "start", "to": {"vanilla": "%016X" % a[0], "end": "start"}},
                           {"at": "end", "to": {"vanilla": "%016X" % b[0], "end": "start"}}]}
        out, rep, log, ok = build("bridge", [r])
        self.assertTrue(ok, log)                                      # check: one region per component
        g, _ = graph(out)
        ER = list(g["EdgeRegions"])
        lo = min(regions[a[2]], regions[b[2]])
        self.assertEqual(ER[a[2]], lo)
        self.assertEqual(ER[b[2]], lo)
        self.assertIn("relabelled", log)

    def test_join_other_project_and_merge(self):
        from modmerge.test_m2 import van, merge
        from modmerge import ad_graph
        a = {"name": "a", "segments": 2, "closed": False, "points": line(-15000, 15000, -14700, 15000, 5)}
        out_a, rep_a, log, ok = build("proj_a", [a])
        self.assertTrue(ok, log)
        ida = rep_a["roads"][0]["edges"][-1]
        rel = os.path.relpath(out_a, WS)
        b = {"name": "b", "segments": 2, "closed": False, "points": line(-14700, 15000, -14500, 15200, 5),
             "junctions": [{"at": "start", "to": {"mod": rel, "object": "%016X" % ida, "end": "end"}}]}
        r6_track._graphs.pop(rel, None)
        out_b, rep_b, log, ok = build("proj_b", [b])
        self.assertTrue(ok, log)
        da, db = (open(os.path.join(o, ROAD), "rb").read() for o in (out_a, out_b))
        res = merge(ROAD, van(ROAD), [("a", da), ("b", db)])
        self.assertEqual(res.conflicts, [])
        G = ad_graph.Graph(r6_build.load_adf(res.data)[2])
        v, _ = vgraph()
        nv, nn = len(v["Edges"]), len(v["Nodes"])
        self.assertEqual(len(G.E), nv + 4)
        self.assertEqual(len(G.N), nn + 5)                            # 3 + 3 nodes, the shared end fused into one
        self.assertEqual(sorted(n["EdgesCount"] for n in G.N[nn:]), [1, 1, 2, 2, 2])
        self.assertEqual(len(set(G.ER[nv:])), 1)
        g, ex = r6_build.decode_graph(res.data)
        ok, log = quiet(r6_build.check_network, ROAD, g, ex)
        self.assertTrue(ok, log)

    def test_one_way_sink_is_an_error(self):
        a = {"name": "a", "segments": 1, "closed": False, "points": line(-15000, 14000, -14800, 14000, 3),
             "direction": "forward"}
        b = {"name": "b", "segments": 1, "closed": False, "points": line(-14600, 14000, -14800, 14000, 3),
             "direction": "forward", "junctions": [{"at": "end", "to": {"road": "a", "point": "end"}}]}
        out, rep, log, ok = build("sink", [a, b])
        self.assertFalse(ok)
        self.assertIn("traffic gets stuck", log)


if __name__ == "__main__":
    unittest.main()
