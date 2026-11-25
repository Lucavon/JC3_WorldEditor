"""RD-11 road tunnels (docs/roads.md §6g): where a graded road runs deep under its ground, `r6_track.py bores` keeps the ground and writes a
3D-sculpt tunnel stroke; the bake, the corridor sites and the road rules leave the bore alone, the sculpt kernel carves it.
From workspace/:  python -m unittest tools.editor.test_tunnels -v
"""
import json
import math
import os
import shutil
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import r6_track as T  # noqa: E402
import road_rules  # noqa: E402

TMP = os.path.join(WS, "build", "rd11", "test")
CELL = (1, 5)
X0, Z0 = -16384.0 + CELL[0] * 4096.0, -16384.0 + CELL[1] * 4096.0
OPTS = {"--cell": "%d,%d" % CELL}
ROAD_Y = 20.0            # m over the sea: the road's level through the hill


def ground(x, z):
    """Flat land 10 m over the sea with a ridge 110 m high across x = 2048 (running along z), 160 m wide at half height."""
    return 10.0 + 110.0 * np.exp(-(((x - X0) - 2048.0) / 180.0) ** 2) + 0.0 * z


def make_map(path, n=2049):
    xs = X0 + np.arange(n) * (4096.0 / (n - 1))
    zs = Z0 + 4096.0 - np.arange(n) * (4096.0 / (n - 1))
    np.save(path, np.broadcast_to(ground(xs[None, :], zs[:, None]), (n, n)).astype(np.float32))


def road(name, x0, x1, z, **kw):
    """A straight graded road along x at ROAD_Y (a point every 60 m)."""
    xs = np.arange(x0, x1 + 1e-6, 60.0)
    cv = {"kind": "road", "name": name, "segments": 2, "shoulder": 8.0, "closed": False, "preset": "Asphalt 2 Lanes",
          "points": [[X0 + float(u), T.SEA + ROAD_Y, Z0 + z] for u in xs]}
    cv.update(kw)
    return cv


def write_curves(d, cvs):
    os.makedirs(d, exist_ok=True)
    out = []
    for cv in cvs:
        p = os.path.join(d, cv["name"] + ".curve.json")
        json.dump(cv, open(p, "w"))
        out.append(p)
    return out


class Tunnels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)
        os.makedirs(TMP)
        cls.pads = os.path.join(TMP, "pads.npy")
        make_map(cls.pads)
        cls.hm = T.HM(cls.pads, (X0, Z0))

    def bores(self, cvs, tag):
        paths = write_curves(os.path.join(TMP, tag), cvs)
        out = os.path.join(TMP, tag, "tunnels.jsonl")
        T.cmd_bores(self.pads, paths, dict(OPTS, **{"--strokes": out}))
        return [json.load(open(p)) for p in paths], [json.loads(l) for l in open(out) if l.strip()]

    def test_ridge_is_bored(self):
        cvs, strokes = self.bores([road("through", 1000, 3100, 2000)], "one")
        self.assertEqual(len(strokes), 1)
        bo = cvs[0]["bores"][0]
        L = np.asarray(bo["line"])
        # the bore runs where 16.7 m of crown + rock fit over the floor (ground - 20 >= 16.7 + 0.05: |x - 2048| < 225 m)
        need = (1 + T.TUNNEL_FLOOR) * bo["r"] + T.TUNNEL_ROCK + 0.05 + ROAD_Y - 10.0
        half = 180.0 * math.sqrt(math.log(110.0 / need))
        self.assertAlmostEqual(L[0, 0] - X0, 2048.0 - half, delta=4.0)
        self.assertAlmostEqual(L[-1, 0] - X0, 2048.0 + half, delta=4.0)
        s = strokes[0]
        self.assertEqual((s["tool"], s["shape"], s["param"], s["vs"]), ("tunnel", "capsule", T.TUNNEL_FLOOR, T.TUNNEL_VOXEL))
        D = np.asarray(s["dabs"])
        self.assertLess(D[0, 0], L[0, 0] - 6.0)                    # the round ends lie in the open cut
        self.assertTrue(np.allclose(D[:, 1], T.SEA + ROAD_Y - 0.05 + T.TUNNEL_FLOOR * s["r"], atol=1e-3))

    def test_mask_is_the_same_for_any_sampling(self):
        cvs, _ = self.bores([road("through", 1000, 3100, 2000)], "mask")
        cv = cvs[0]
        nets, _ = T.resolve([cv])
        for step in (0.5, 1.0, 3.0):
            D = T.curve_dense(cv, step, nets[0])
            m = T.in_bore(cv, D)
            x = D[m, 0] - X0
            L = np.asarray(cv["bores"][0]["line"])[:, 0] - X0
            self.assertGreater(m.sum(), 0)
            self.assertTrue((x > L[0] - 1e-6).all() and (x < L[-1] + 1e-6).all())
            self.assertLess(L[0] - (D[~m, 0] - X0)[(D[~m, 0] - X0) < 2048].max(), step + 1e-6)
        # a sample beside the road (another road 30 m away) is not in it
        self.assertFalse(T.in_bore(cv, np.array([[X0 + 2048.0, 0.0, Z0 + 2030.0]])).any())

    def test_bake_keeps_the_ridge_and_cuts_the_approach(self):
        cvs, _ = self.bores([road("through", 1000, 3100, 2000)], "bake")
        paths = write_curves(os.path.join(TMP, "bake2"), cvs)
        out = os.path.join(TMP, "baked.npy")
        T.cmd_bake(self.pads, out, paths, OPTS)
        hb = T.HM(out, (X0, Z0))
        top = float(hb(X0 + 2048.0, Z0 + 2000.0))
        self.assertAlmostEqual(top, T.SEA + 120.0, delta=0.5)                # the ridge over the bore: untouched
        L = np.asarray(cvs[0]["bores"][0]["line"])
        x_cut = L[0, 0] - 3.0                                                 # in the approach cut, 3 m before the portal
        self.assertAlmostEqual(float(hb(x_cut, Z0 + 2000.0)), T.SEA + ROAD_Y - 0.05, delta=0.1)

    def test_rules_skip_the_bore(self):
        cvs, _ = self.bores([road("through", 1000, 3100, 2000)], "rules")
        paths = write_curves(os.path.join(TMP, "rules2"), cvs)
        h = os.path.join(TMP, "rules_baked.npy")
        T.cmd_bake(self.pads, h, paths, OPTS)
        cvs2, nets, _ = T.resolve_files(paths)
        D = road_rules.dense(cvs2[0], nets[0], 1.0)
        keep = ~T.in_bore(cvs2[0], D)
        e, _w = road_rules.check_terrain(T.HM(h, (X0, Z0)), cvs2[0], D, "through", keep)
        self.assertEqual(e, [])
        e, _w = road_rules.check_terrain(T.HM(h, (X0, Z0)), cvs2[0], D, "through", np.ones(len(D), bool))
        self.assertTrue(e)                                                    # without the skip the ridge over the bore fails FLAT

    def test_corridor_stops_at_the_portals(self):
        cvs, _ = self.bores([road("through", 1000, 3100, 2000)], "sites")
        nets, _ = T.resolve(cvs)
        cors = T.curve_corridors(cvs, nets, ["through"], {}, log=False)
        self.assertEqual(sorted(cors), ["through", "through#1"])
        L = np.asarray(cvs[0]["bores"][0]["line"])
        pad = T.TUNNEL_PORTAL_PAD                                  # the corridor runs a little way in: the asphalt under the mesh stays whole at the portal
        x0 = np.asarray(cors["through"]["points"])[:, 0]
        x1 = np.asarray(cors["through#1"]["points"])[:, 0]
        self.assertAlmostEqual(x0.max(), L[0, 0] + pad, delta=3.5)
        self.assertAlmostEqual(x1.min(), L[-1, 0] - pad, delta=3.5)

    def test_what_is_never_bored(self):
        shallow = road("shallow", 1000, 3100, 2000)
        for p in shallow["points"]:
            p[1] = T.SEA + 100.0                                             # 20 m under the ridge's top: a cut, not worth a bore
        cvs, strokes = self.bores([road("off", 1000, 3100, 1200, tunnels="off"), road("follow", 1000, 3100, 2800, terrain="follow"),
                                   road("short", 1990, 2110, 3400), shallow], "never")
        self.assertEqual(strokes, [])
        self.assertTrue(all("bores" not in cv for cv in cvs))

    def test_junction_and_ends_stay_open(self):
        a = road("main", 1000, 3100, 2000)
        b = road("spur", 2048, 2048, 2000)
        b["points"] = [[X0 + 2048.0, T.SEA + ROAD_Y, Z0 + 2000.0 + 60.0 * i] for i in range(0, 8)]
        b["junctions"] = [{"at": "start", "to": {"road": "main", "point": 18}}]
        a["points"][18] = [X0 + 2048.0, T.SEA + ROAD_Y, Z0 + 2000.0]
        cvs, strokes = self.bores([a, b], "junction")
        for bo in cvs[0].get("bores") or []:
            L = np.asarray(bo["line"])
            d = np.hypot(L[:, 0] - (X0 + 2048.0), L[:, 2] - (Z0 + 2000.0))
            self.assertGreater(d.min(), T.TUNNEL_TRIM - 4.5)
        self.assertEqual(len(cvs[0].get("bores") or []), 2)              # the junction splits the bore in two (it lies in the open)

    def test_kernel_carves_the_floor_at_road_grade(self):
        import native_sculpt3d as ns
        cvs, strokes = self.bores([road("through", 1000, 3100, 2000)], "kernel")
        r = strokes[0]["r"]
        with ns.Volume(T.TUNNEL_VOXEL) as v:
            v.ground_callback(lambda xz: ground(xz[:, 0], xz[:, 1]) + T.SEA, key=7)
            v.apply(json.dumps(strokes[0]))
            x, z = X0 + 2048.0, Z0 + 2000.0
            floor = T.SEA + ROAD_Y - 0.05
            f = lambda p: v.field(p)[0]
            self.assertLess(f((x, floor - 0.6, z)), 0.0)                     # rock under the floor
            self.assertGreater(f((x, floor + 0.6, z)), 0.0)                  # air over it
            half = T.curve_half_width(cvs[0])
            for side in (-1, 1):                                             # the floor is flat across the strip
                self.assertLess(f((x, floor - 0.6, z + side * (half + 0.5))), 0.0)
                self.assertGreater(f((x, floor + 0.6, z + side * (half + 0.5))), 0.0)
            crown = floor + (1 + T.TUNNEL_FLOOR) * r
            self.assertGreater(f((x, crown - 0.8, z)), 0.0)
            self.assertLess(f((x, crown + 0.8, z)), 0.0)
            self.assertLess(f((x, T.SEA + 119.0, z)), 0.0)                   # the ridge over it is whole


if __name__ == "__main__":
    unittest.main()
