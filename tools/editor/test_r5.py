"""Offline tests of R5a junction objects (tools/re/junction_place.py, r6_build.build_roads; docs/research/R5_junctions.md §3,
docs/roads.md "Junction objects"). Needs build/assets.db. From workspace/:  python -m unittest tools.editor.test_r5 -v

Covers: the 20 baked vanilla junctions rebuilt from the roads that end at them (bones, fade parameters, frame) within what
vanilla's own bake allows; our T / X builds (bones exactly on our road curves, fades at 24 m, bundle order, node contents);
the auto / none / named model choice and every refusal (gravel, short arm, sharp bend, wrong arm count, a vanilla road joined);
the tracks step's `@issue` lines from network.json.
"""
import io
import json
import os
import struct
import sys
import unittest
from contextlib import redirect_stdout

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import junction_place as jp  # noqa: E402
import rtpc  # noqa: E402
import test_r2 as r2  # noqa: E402
from objects_place import sarc_entries  # noqa: E402

DB = os.path.join(WS, "build", "assets.db")


def line(x0, z0, x1, z1, n, y=1030.0):
    return r2.line(x0, z0, x1, z1, n, y)


def nodes(out, tag):
    """(junction nodes, road nodes by name, bundle entry names) of a test build."""
    p = os.path.join(out, "locations", "world_locations", "r2test", tag + "_roads.nl")
    d = open(p, "rb").read()
    ents = sarc_entries(d)
    blo = next(e for e in ents if e[0].endswith(".blo"))
    root = rtpc.parse(d[blo[1]:blo[1] + blo[2]])
    js = [c for c in root.children if c.get(jp.CLASS) == b"CJunctionObject"]
    roads = {c.get(jp.NAME).decode(): c for c in root.children if c.get(jp.CLASS) == b"CRoadObject"}
    return js, roads, [e[0] for e in ents]


def build(tag, roads):
    """test_r2.build, also passing each road's `preset`."""
    cfgs_extra = {r["name"]: r["preset"] for r in roads if r.get("preset")}
    orig = r2.r6_build.build_roads

    def build_roads(cfgs, loc, out):
        for c in cfgs:
            if c.get("entity") in cfgs_extra:
                c["preset"] = cfgs_extra[c["entity"]]
        return orig(cfgs, loc, out)
    r2.r6_build.build_roads = build_roads
    try:
        return r2.build(tag, roads)
    finally:
        r2.r6_build.build_roads = orig


def f32(v):
    return struct.unpack("<f", v)[0]


def palette(n):
    raw = n.get(jp.SKINNING)
    k = struct.unpack_from("<I", raw)[0]
    return np.frombuffer(raw, "<f4", k, 4).astype(float).reshape(-1, 3, 4)


@unittest.skipUnless(os.path.exists(DB), "needs build/assets.db")
class Vanilla(unittest.TestCase):
    """The rule against vanilla. Vanilla's bones are not a function of the shipped roads: per arm they sit on today's curve
    (0.7 cm median) but 5-15 cm along it from the 4k m point, with per-arm biases, and 20 of 63 arms' bones have drifted off
    the road (roads edited after Avalanche's bake). So vanilla is matched statistically; the exact rule is tested on our own
    builds (Builds)."""

    @classmethod
    def setUpClass(cls):
        from asset_closure import Store
        with redirect_stdout(io.StringIO()):
            cls.res = jp.vanilla(Store(DB))

    def test_twenty_baked_one_identity(self):
        self.assertEqual((len(self.res), sum(j["baked"] for j in self.res)), (21, 20))
        self.assertEqual(sum(len(j["arms"]) for j in self.res if j["baked"]), 63)

    def test_bones(self):
        pe = np.array([e for j in self.res if j["baked"] for a in j["arms"] for e in a["pos_err"]])
        re_ = np.array([e for j in self.res if j["baked"] for a in j["arms"] for e in a["rot_err"]])
        clean = np.array([e for j in self.res if j["baked"] for a in j["arms"] if max(a["off_curve"]) < 0.03 for e in a["pos_err"]])
        print("\n  vanilla bones: position median %.3f p90 %.3f m (arms still on their road: median %.3f p90 %.3f, n %d); "
              "rotation median %.2f p90 %.2f deg" % (np.median(pe), np.percentile(pe, 90), np.median(clean),
                                                     np.percentile(clean, 90), len(clean) // 6, np.median(re_), np.percentile(re_, 90)))
        self.assertEqual(len(pe), 378)
        self.assertLess(np.median(pe), 0.08)
        self.assertLess(np.percentile(pe, 90), 0.25)
        self.assertLess(np.median(clean), 0.06)
        self.assertLess(np.median(re_), 0.5)
        self.assertLess(np.percentile(re_, 90), 3.0)

    def test_fades_at_24_m(self):
        fe = np.array([a["fade_err_m"] for j in self.res if j["baked"] for a in j["arms"] if a["fade_err_m"] is not None])
        ours = [(a["fade"], a["fade_ours"]) for j in self.res if j["baked"] for a in j["arms"] if a["fade_err_m"] is not None]
        print("\n  vanilla fades: %d trimmed ends, curve point at the fade parameter |d - 24 m| median %.3f p90 %.3f m" % (
            len(fe), np.median(fe), np.percentile(fe, 90)))
        self.assertEqual(len(fe), 63)
        self.assertLess(np.median(fe), 0.15)
        self.assertLess(np.percentile(fe, 90), 0.5)
        # ours: the same parameter where the curve is exactly 24 m away (the difference is vanilla's scatter above)
        dt = np.array([abs(a - b) for a, b in ours])
        self.assertLess(np.median(dt), 0.01)

    def test_frame(self):
        yaws = []
        for j in self.res:
            if j.get("frame_yaw_diff") is None:
                continue
            y = j["frame_yaw_diff"]
            if jp.MODELS[j["model"]][0] == 4:          # X: four-fold, an arm turned by 90 deg is the same model
                y = min(abs(y - 90 * k) for k in range(5))
            yaws.append(y)
        print("\n  frame: our yaw vs vanilla's median %.1f max %.1f deg (%d junctions)" % (np.median(yaws), max(yaws), len(yaws)))
        self.assertLess(np.median(yaws), 4.0)
        self.assertLess(max(yaws), 8.0)


@unittest.skipUnless(os.path.exists(DB), "needs build/assets.db")
class Builds(unittest.TestCase):
    """Our builds: a T and an X between two-lane asphalt roads, and the cases that get no model."""

    def t_build(self, tag, side_preset=None, model=None, side_len=150.0, bend=None, y_side=1030.0):
        main = line(-9900, 5000, -9700, 5000, 9)                       # 25 m apart, point 4 = (-9800, 5000)
        if bend is None:
            side = line(-9800, 5000 + side_len, -9800, 5000, 7, y_side)
        else:                                                          # leaves the junction at `bend` deg off the side axis
            a = np.radians(bend)
            side = [[-9800 + np.sin(a) * d, y_side, 5000 + np.cos(a) * d] for d in np.linspace(side_len, 0, 7)]
        j = {"at": "end", "to": {"road": "main", "point": 4}}
        if model:
            j["model"] = model
        side_road = {"name": "side", "points": side, "closed": False, "junctions": [j]}
        if side_preset:
            side_road["preset"] = side_preset
        roads = [{"name": "main", "points": main, "closed": False}, side_road]
        with redirect_stdout(io.StringIO()):
            out, rep, log, ok = build(tag, roads)
        self.assertTrue(ok, log[-1500:])
        return out, rep

    def test_t_junction(self):
        out, rep = self.t_build("r5t")
        js, roads, ents = nodes(out, "r5t")
        self.assertEqual(len(js), 1)
        n = js[0]
        self.assertEqual(n.get(jp.MODEL), (jp.DIR + "junction_t_12_12_001.model_xml").encode())
        self.assertEqual(n.get(jp.SKELETON), (jp.DIR + "junction_t_12m_12m_001.skeleton").encode())
        for h in (jp.PHYSICS_FILE, jp.PHYSICS_INDEX) + jp.ROAD_LINKS:
            self.assertIsNone(n.get(h))
        W = np.frombuffer(n.get(jp.WORLD), "<f4").reshape(4, 4).astype(float)
        np.testing.assert_allclose(W[3, :3], [-9800, 1030, 5000], atol=1e-3)
        np.testing.assert_allclose(W[:3, :3] @ W[:3, :3].T, np.eye(3), atol=1e-5)
        self.assertAlmostEqual(W[1, 1], 1.0, places=5)
        pal = palette(n)
        self.assertEqual(pal.shape, (19, 3, 4))
        np.testing.assert_allclose(pal[0], np.eye(3, 4), atol=1e-6)
        # the side road joins on +X of the frame (Right chain), main road along Z
        np.testing.assert_allclose(np.abs(W[2, [0, 2]]), [1, 0], atol=1e-4)
        # bundle: skeleton, textures, mesh, .lod, then the .blo (vanilla order)
        ext = [e.rsplit(".", 1)[1] for e in ents]
        self.assertEqual(ext[0], "bsk")
        self.assertEqual(ext[-3:], ["rbm", "lod", "blo"])
        self.assertTrue(all(x == "ddsc" for x in ext[1:-3]))
        self.assertEqual(rep["junction_objects"][0]["model"], "junction_t_12_12_001")

    def test_bones_lie_on_our_curves(self):
        """The exact rule on our own build: bone k at |bind_k| (4k m) from the origin on the road's curve, along its tangent."""
        from asset_closure import Store
        out, _ = self.t_build("r5b", bend=8.0)
        js, roads, _ = nodes(out, "r5b")
        n = js[0]
        W = np.frombuffer(n.get(jp.WORLD), "<f4").reshape(4, 4).astype(float)
        W3, o = W[:3, :3], W[3, :3]
        pal = palette(n)
        ch, _ = jp.chains(Store(DB), "junction_t_12_12_001")
        curves = []
        for rn in roads.values():
            sp = np.frombuffer(rn.get(0x4070CCC1), "<f4", -1, 4).reshape(-1, 4)[:, :3].astype(float)
            Q = sp + np.frombuffer(rn.get(jp.WORLD), "<f4").reshape(4, 4)[3, :3]
            curves.append(jp.cr_dense(Q, 0.005)[0])
        C = np.vstack(curves)
        worst_p = worst_r = worst_a = 0.0
        for idx, d0, bind in ch:
            for b, v in zip(idx, bind):
                p = (pal[b][:, :3] @ v + pal[b][:, 3]) @ W3 + o            # posed bone, world
                worst_r = max(worst_r, abs(np.linalg.norm(p - o) - np.linalg.norm(v)))
                i = int(np.argmin(np.linalg.norm(C - p, axis=1)))
                worst_p = max(worst_p, float(np.linalg.norm(C[i] - p)))
                tan = C[min(i + 1, len(C) - 1)] - C[max(i - 1, 0)]
                ax = (pal[b][:, :3] @ d0) @ W3
                worst_a = max(worst_a, float(np.degrees(np.arccos(min(1.0, abs(ax @ tan) / np.linalg.norm(tan))))))
        print("\n  our bones: off our curve max %.4f m, radius error max %.4f m, axis vs tangent max %.3f deg" % (
            worst_p, worst_r, worst_a))
        self.assertLess(worst_p, 0.01)
        self.assertLess(worst_r, 0.01)
        self.assertLess(worst_a, 0.5)
        # fades: each road object at the junction fades out where its curve is 24 m from the origin
        cut = 0
        for name, rn in roads.items():
            sp = np.frombuffer(rn.get(0x4070CCC1), "<f4", -1, 4).reshape(-1, 4)[:, :3].astype(float)
            Q = sp + np.frombuffer(rn.get(jp.WORLD), "<f4").reshape(4, 4)[3, :3]
            Cd, par = jp.cr_dense(Q, 0.005)
            for h, end in ((jp.FADE_MIN, 0), (jp.FADE_MAX, 1)):
                t = f32(rn.get(h))
                if t in (0.0, 1.0):
                    continue
                cut += 1
                p = np.array([np.interp(t, par, Cd[:, k]) for k in range(3)])
                self.assertAlmostEqual(float(np.linalg.norm(p - o)), jp.CUT, delta=0.02, msg=name)
        self.assertEqual(cut, 3)

    def test_x_junction(self):
        main = line(-9900, 5000, -9700, 5000, 9)
        cross = line(-9800, 5100, -9800, 4900, 9)                     # point 4 = the crossing
        roads = [{"name": "main", "points": main, "closed": False},
                 {"name": "cross", "points": cross, "closed": False,
                  "junctions": [{"at": 4, "to": {"road": "main", "point": 4}}]}]
        with redirect_stdout(io.StringIO()):
            out, rep, log, ok = build("r5x", roads)
        self.assertTrue(ok, log[-1500:])
        js, roads_, _ = nodes(out, "r5x")
        self.assertEqual([n.get(jp.MODEL) for n in js], [(jp.DIR + "junction_x_12_12_sharp_001.model_xml").encode()])
        self.assertEqual(palette(js[0]).shape, (25, 3, 4))
        fades = sum(f32(rn.get(h)) not in (0.0, 1.0) for rn in roads_.values() for h in (jp.FADE_MIN, jp.FADE_MAX))
        self.assertEqual(fades, 4)

    def test_named_and_none(self):
        out, rep = self.t_build("r5s", model="junction_t_12_12_sharp_001")
        js, _, ents = nodes(out, "r5s")
        self.assertEqual(js[0].get(jp.SKELETON), (jp.DIR + "junction_t_12_12_sharp_001.skeleton").encode())
        self.assertIn(jp.DIR + "junction_t_12_12_sharp_001.bsk", ents)
        out, rep = self.t_build("r5n", model="none")
        js, roads, ents = nodes(out, "r5n")
        self.assertEqual(js, [])
        self.assertEqual(len(ents), 1)                                 # the .blo alone, as before R5a
        self.assertTrue(all(f32(rn.get(h)) in (0.0, 1.0) for rn in roads.values() for h in (jp.FADE_MIN, jp.FADE_MAX)))

    def test_no_model_cases(self):
        # gravel side road (auto): a plain graph node, no message
        out, rep = self.t_build("r5g", side_preset="GRAVEL Track Small")
        self.assertEqual(nodes(out, "r5g")[0], [])
        self.assertIsNone(rep["junction_objects"][0]["issue"])
        # side road 20 m long: shorter than the model's arms
        out, rep = self.t_build("r5short", side_len=20.0)
        self.assertEqual(nodes(out, "r5short")[0], [])
        sev, msg = rep["junction_objects"][0]["issue"]
        self.assertEqual(sev, "warning")
        self.assertIn("within 24 m", msg)
        # side road leaving at 60 deg off the model's arm
        out, rep = self.t_build("r5bend", bend=60.0)
        self.assertEqual(nodes(out, "r5bend")[0], [])
        self.assertIn("largest bend", rep["junction_objects"][0]["issue"][1])
        # an X model asked for at a T
        out, rep = self.t_build("r5arms", model="junction_x_12_12_sharp_001")
        self.assertEqual(nodes(out, "r5arms")[0], [])
        self.assertIn("has 4 arms", rep["junction_objects"][0]["issue"][1])

    def test_vanilla_join_stays_a_node(self):
        main = line(-9900, 5000, -9700, 5000, 9)
        x, z = -4513.8, -404.7                                         # r2.DEAD_END's start node
        stub = line(x - 120, z, x, z, 6)
        roads = [{"name": "stub", "points": stub, "closed": False, "junctions": [
            {"at": "end", "to": {"vanilla": r2.DEAD_END, "end": "start"}}]}, {"name": "main", "points": main, "closed": False}]
        with redirect_stdout(io.StringIO()):
            out, rep, log, ok = build("r5v", roads)
        self.assertTrue(ok, log[-1500:])
        self.assertEqual(nodes(out, "r5v")[0], [])

    def test_deterministic(self):
        p = os.path.join("locations", "world_locations", "r2test", "r5d_roads.nl")
        a, _ = self.t_build("r5d")
        first = open(os.path.join(a, p), "rb").read()
        b, _ = self.t_build("r5d")
        self.assertEqual(first, open(os.path.join(b, p), "rb").read())


class Schema(unittest.TestCase):
    def test_road_schema_names_model(self):
        s = json.load(open(os.path.join(HERE, "schema", "kinds", "road.json"), encoding="utf-8"))
        j = next(p for p in s["props"] if p["name"] == "junctions")
        for m in ["auto", "none"] + sorted(jp.MODELS):
            self.assertIn(m, j["tooltip"])

    def test_step_issues(self):
        from steps import tracks
        rep = {"junction_objects": [{"pos": [1.0, 2.0, 3.0], "roads": ["a", "b"], "issue": ["warning", "junction at x: y"]},
                                    {"pos": [0, 0, 0], "roads": ["a"], "issue": None}]}
        buf = io.StringIO()
        with redirect_stdout(buf):
            n = tracks.junction_issues(rep)
        self.assertEqual(n, 1)
        line_ = next(x for x in buf.getvalue().splitlines() if x.startswith("@issue "))
        d = json.loads(line_[7:])
        self.assertEqual((d["severity"], d["step"], d["entity"], d["pos"]), ("warning", "tracks", "a", [1.0, 3.0]))


if __name__ == "__main__":
    unittest.main()
