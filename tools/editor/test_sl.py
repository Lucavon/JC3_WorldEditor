"""SL tests: settlement / border changes of a Sync as live `settle` lines (tools/editor/settle_sync.py, sync_plan's "revolution" /
"regions_bl" / "settle_later" kinds) and objects.json's revolution records (objects_map.revolution_entities).

Uses the G4 outpost test build (build/g4/out) and the same project with its settlement moved 20 m east (build/sl/g4_b, made by
`python tools/editor/build.py build build/sl/g4_proj --out build/sl/g4_b`, see docs/research/SL_settlements_live.md §6); the cases
that need other changes edit a decoded copy of the records. Skipped when those builds are missing.

  python -m unittest tools.editor.test_sl
"""
import copy
import os
import shutil
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
for p in (HERE, os.path.join(WS, "tools", "re"), os.path.join(WS, "tools", "adf")):
    if p not in sys.path:
        sys.path.insert(0, p)

import numpy as np  # noqa: E402
import settle_sync as ss  # noqa: E402
import sync_plan  # noqa: E402

A_DIR = os.path.join(WS, "build", "g4", "out")
B_DIR = os.path.join(WS, "build", "sl", "g4_b")
REV = "global/revolution.revolutionc"
BL = "global/g4_jc3mod_regions.bl"
NAME = "g4_Outpost_Test"


def read(d, rel):
    p = os.path.join(d, "out", *rel.split("/"))
    if not os.path.isfile(p):
        return None
    with open(p, "rb") as f:
        return f.read()


def mutate(data, fn):
    """revolution bytes -> fn(decoded rev) -> bytes."""
    import avadf
    from avadf import decode_instance, encode_instances
    adf = avadf.load(data)
    lib = adf.type_library()
    rev = decode_instance(adf, adf.instances[0], lib)
    fn(rev)
    encode_instances(adf, [rev], lib)
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, "r.revolutionc")
        adf.save(p)
        return open(p, "rb").read()


def own(rev):
    return next(s for s in rev["Settlements"] if str(s["Name"]) == NAME)


@unittest.skipUnless(read(A_DIR, REV) and read(B_DIR, REV), "needs build/g4/out and build/sl/g4_b")
class Diff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a, cls.b = read(A_DIR, REV), read(B_DIR, REV)

    def test_moved_border_is_one_put(self):
        d = ss.diff(self.a, self.b)
        self.assertEqual(d["restart"], [])
        self.assertEqual(len(d["lines"]), 1)
        w = d["lines"][0].split(" ")
        self.assertEqual(w[:3], ["settle", "put", "s:" + NAME])
        r = ss.records(self.b)["Settlements"]
        rec = next(x for x in r.values() if x["Name"] == NAME)
        self.assertEqual(int(w[3], 16), int(rec["ID"]))
        self.assertEqual([int(w[4]), int(w[5]), int(w[6]), int(w[7])], [rec["LocalizedName"], 13, 0, rec["Clockwise"]])
        floats = [float(v) for v in w[12:]]
        self.assertEqual(len(floats), len(rec["Border"]))
        for x, y in zip(floats, rec["Border"]):
            self.assertAlmostEqual(x, y, places=2)
        self.assertAlmostEqual(float(w[8]), rec["Center"][0], places=2)

    def test_same_file_nothing(self):
        self.assertEqual(ss.diff(self.b, self.b), {"lines": [], "restart": [], "later": [], "notes": []})

    def test_added_and_removed_settlement(self):
        def add(rev):
            s = copy.deepcopy(own(rev))
            from avadf.values import Str
            s.update(ID=int(s["ID"]) ^ 0x10000, Name=Str("g4 New Place"))
            rev["Settlements"].append(s)
        b2 = mutate(self.b, add)
        d = ss.diff(self.b, b2)
        self.assertEqual(d["restart"], [])
        self.assertTrue(d["lines"][0].startswith("settle put s:g4%20New%20Place "), d["lines"])
        self.assertTrue(any("CSettlement object" in x for x in d["later"]))
        d = ss.diff(b2, self.b)
        self.assertEqual(d["lines"], ["settle drop s:g4%20New%20Place"])
        self.assertEqual(d["restart"], [])

    def test_rename_and_region_restart(self):
        from avadf.values import Str
        d = ss.diff(self.b, mutate(self.b, lambda rev: own(rev).update(Name=Str("g4_Renamed"))))
        self.assertTrue(any("Name changed" in r for r in d["restart"]), d)

        def add_region(rev):
            r = copy.deepcopy(rev["Regions"][-1])
            r.update(ID=int(r["ID"]) ^ 0x10000, Name=Str("g4_Region_Two"))
            rev["Regions"].append(r)
        d = ss.diff(self.b, mutate(self.b, add_region))
        self.assertTrue(any("region g4_Region_Two added" in r for r in d["restart"]), d)

    def test_type_is_live_other_province_is_not(self):
        d = ss.diff(self.b, mutate(self.b, lambda rev: own(rev).update(Type=14)))
        self.assertEqual(d["restart"], [])
        self.assertEqual(d["lines"][0].split(" ")[5], "14")

        def far(rev):                       # the settlement's centre into a vanilla province: Province_A's centre
            s, p = own(rev), next(p for p in rev["Provinces"] if str(p["Name"]) == "Province_A")
            dx, dz = p["Center"][0] - s["Center"][0], p["Center"][2] - s["Center"][2]
            b = list(s["Border"])
            for i in range(0, len(b), 4):
                b[i] += dx
                b[i + 2] += dz
            from avadf.values import Array
            s.update(Border=Array(s["Border"].type, b), Center=[p["Center"][0], s["Center"][1], p["Center"][2]])
        d = ss.diff(self.b, mutate(self.b, far))
        self.assertTrue(any("moved from province" in r and "Province_A" in r for r in d["restart"]), d)

    def test_chaos(self):
        def move(rev):
            c = rev["Chaos"][-1]
            c.update(Position=[c["Position"][0] + 5.0, c["Position"][1], c["Position"][2]])
        b2 = mutate(self.b, move)
        d = ss.diff(self.b, b2)
        self.assertEqual(d["restart"], [])
        self.assertEqual(len(d["lines"]), 1)
        self.assertTrue(d["lines"][0].startswith("settle chaos "))
        d = ss.diff(self.b, mutate(self.b, lambda rev: rev["Chaos"][-1].update(Type=int(rev["Chaos"][-1]["Type"]) ^ 1)))
        self.assertTrue(any("Type changed" in r for r in d["restart"]), d)
        d = ss.diff(self.b, mutate(self.b, lambda rev: rev["Chaos"].pop()))
        self.assertTrue(any("removed" in r for r in d["restart"]), d)

    def test_no_old_file(self):
        self.assertTrue(ss.diff(None, self.b)["restart"])


@unittest.skipUnless(read(A_DIR, BL) and read(B_DIR, BL), "needs build/g4/out and build/sl/g4_b")
class RegionsLocation(unittest.TestCase):
    def test_moved_settlement_is_covered(self):
        d = ss.regions_bl(read(A_DIR, BL), read(B_DIR, BL))
        self.assertTrue(d["covered"], d)
        self.assertEqual(d["restart"], [])

    def test_restart_point_change_is_not(self):
        import rtpc
        from asset_bundles import sarc_entries
        from asset_test import sarc_write
        data = read(B_DIR, BL)
        ents = []
        for name, o, n in sarc_entries(data):
            root = rtpc.parse(data[o:o + n])
            for c in root.children:
                if c.get(ss.CLASS) == b"CRestartPoint":
                    k, t, v = c.props[-1]
                    c.props[-1] = (k, t, bytes(v[:-1]) + bytes([v[-1] ^ 1]) if isinstance(v, (bytes, bytearray)) and v else v)
                    if c.props[-1][2] == v:
                        c.props.append((0x12345678, 1, b"\x01\x00\x00\x00"))
                    break
            blob = rtpc.build(root)
            ents.append((name, blob, len(blob)))
        d = ss.regions_bl(data, sarc_write(ents))
        self.assertFalse(d["covered"])
        self.assertTrue(any("CRestartPoint" in r for r in d["restart"]), d)


@unittest.skipUnless(read(A_DIR, REV) and read(B_DIR, REV), "needs build/g4/out and build/sl/g4_b")
class Plan(unittest.TestCase):
    def tearDown(self):
        ss.PROBE = None

    def plan(self, live):
        ss.PROBE = lambda: live
        out = tempfile.mkdtemp()
        try:
            return sync_plan.plan(A_DIR, B_DIR, out_dir=out)
        finally:
            shutil.rmtree(out, ignore_errors=True)

    def test_live(self):
        doc = self.plan(True)
        self.assertTrue(doc["live"], doc["restart"])
        cmds = [c["cmd"] for c in doc["commands"]]
        self.assertTrue(cmds and cmds[0].startswith("settle put s:" + NAME), cmds)
        acts = {c["path"]: c["action"] for c in doc["changed"]}
        self.assertEqual(acts[REV], "settle")
        self.assertEqual(acts[BL], "settle")

    def test_off(self):
        doc = self.plan(False)
        self.assertFalse(doc["live"])
        self.assertEqual(sorted(r["path"] for r in doc["restart"]), sorted([REV, BL]))
        self.assertTrue(all("no live path" in r["reason"] for r in doc["restart"]))

    def test_later_kinds(self):
        self.assertEqual(sync_plan.classify("global/revolution.stringlookup")[0], "settle_later")
        self.assertEqual(sync_plan.classify("profile/task.onlinec")[0], "settle_later")
        self.assertEqual(sync_plan.classify("global/hm_island_regions.bl.toc")[0], "regions_bl")


@unittest.skipUnless(read(A_DIR, REV), "needs build/g4/out (vanilla records)")
class VanillaEdits(unittest.TestCase):
    """region_place with settlement_edits only (no region of ours): the vanilla record edited / removed, no location, no index row."""

    def run_build(self, edits):
        import region_place
        import settlement_place as sp
        import json
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        spec = {"regions": [], "location": "global/sl_test_regions", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                "settlement_edits": edits}
        sp_path = os.path.join(out, "spec.json")
        json.dump(spec, open(sp_path, "w"))
        region_place.build(sp_path, os.path.join(out, "stage"))
        self.assertFalse(os.path.exists(os.path.join(out, "stage", "global", "sl_test_regions.bl")))
        self.assertTrue(os.path.exists(os.path.join(out, "stage", *spec["index"].split("/"))))
        return ss.records(open(os.path.join(out, "stage", "global", "revolution.revolutionc"), "rb").read())

    def vanilla(self, name):
        return next(s for s in ss.records(read(A_DIR, REV))["Settlements"].values() if s["Name"] == name)

    def test_border_and_type(self):
        import settlement_place as sp
        v = self.vanilla("Guardia Alpha")
        loop = [[x + 30.0, z] for x, z in sp.loop_of(v["Border"])]
        recs = self.run_build([{"vanilla": "Guardia Alpha", "border": loop, "type": 14}])
        s = next(x for x in recs["Settlements"].values() if x["Name"] == "Guardia Alpha")
        self.assertEqual(s["ID"], v["ID"])
        self.assertEqual(s["Type"], 14)
        import region_place
        self.assertAlmostEqual(s["Center"][0], region_place.border_fields([tuple(q) for q in loop])[2][0], delta=0.01)
        self.assertAlmostEqual(s["Center"][0], v["Center"][0] + 30.0, delta=5.0)          # the vanilla centre is the exporter's, close
        self.assertEqual(len(s["Border"]), (len(loop) + 3) * 4)

    def test_remove(self):
        recs = self.run_build([{"vanilla": "Guardia Alpha", "remove": True}])
        self.assertFalse(any(x["Name"] == "Guardia Alpha" for x in recs["Settlements"].values()))

    def test_unknown_name(self):
        with self.assertRaises(AssertionError):
            self.run_build([{"vanilla": "No Such Place", "type": 1}])

    def test_step_collects_vanilla_edits(self):
        from steps import regions as step

        class W:
            tilted = False

            def point(self, q):
                return [q[0] + 100.0, 0.0, q[2] + 200.0]

        class B:
            def of(self, kind):
                return [{"id": "e1", "kind": "settlement", "name": "v_Guardia_Alpha", "world": W(),
                         "props": {"vanilla": "Guardia Alpha", "points": [[0, 0, 0], [10, 0, 0], [10, 0, 10], [0, 0, 10]], "type": 14}},
                        {"id": "e2", "kind": "settlement", "name": "v_X", "world": W(), "props": {"vanilla": "X", "remove": True}}]                     if kind == "settlement" else []
        e = step.vanilla_settlement_edits(B())
        self.assertEqual(e[0], {"vanilla": "Guardia Alpha", "entity": "v_Guardia_Alpha", "border": [[100.0, 200.0], [110.0, 200.0],
                                [110.0, 210.0], [100.0, 210.0]], "type": 14})
        self.assertEqual(e[1], {"vanilla": "X", "entity": "v_X", "remove": True})


LOC = "locations/world_locations/51x49/51x49_house"


@unittest.skipUnless(os.path.exists(os.path.join(WS, "build", "assets.db")), "needs build/assets.db (vanilla archives index)")
class LocationMove(unittest.TestCase):
    """SL-B3: tools/re/location_move.py moves a whole vanilla location in place."""

    @classmethod
    def setUpClass(cls):
        import location_clone as lc
        import location_move as lm
        cls.lc, cls.lm = lc, lm
        cls.st = lc.Store(lc.DB)
        cls.src = lc.Location(cls.st, LOC)
        cls.pivot = lm.pivot_of(cls.src)
        cls.res, cls.rep = lm.move(cls.st, LOC, [30.0, 0.0, -10.0], 15.0, cls.pivot)

    def test_same_entries(self):
        for ext in (".nl", ".fl"):
            self.assertEqual([e[0] for e in self.res[ext]], [e[0] for e in self.src.b[ext]])
        self.assertEqual(self.rep["mdicnl"] + self.rep["mdicfl"], 227)
        self.assertGreater(self.rep["blo_objects"], 500)

    def moved(self, p):
        M, _ = self.lc.placement(self.pivot, [self.pivot[0] + 30, self.pivot[1], self.pivot[2] - 10], 15.0)
        return (np.array([*p[:3], 1.0]) @ M)[:3]

    def test_statics_collision_objects_follow(self):
        import rtpc
        from asset_bundles import sarc_entries
        from asset_test import sarc_write
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        files = self.lm.write(self.res, LOC, out)
        self.assertEqual(len(files), 4)
        data = open(os.path.join(out, *(LOC + ".nl").split("/")), "rb").read()
        toc = open(os.path.join(out, *(LOC + ".nl.toc").split("/")), "rb").read()
        self.assertTrue(toc.startswith(struct.pack("<I", len(sarc_entries(data)[0][0]))))

        class St:                                   # the written files first, the archives for the rest
            def __init__(s, base):
                s.base = base

            def read(s, path):
                p = os.path.join(out, *path.split("/"))
                if os.path.exists(p):
                    return ("out", None, open(p, "rb").read())
                return s.base.read(path)
        moved = self.lc.Location(St(self.st), LOC)
        mn0, mf0, pc0, _ = self.src.statics()
        mn1, mf1, pc1, pfs1 = moved.statics()
        for a, b in ((mn0, mn1), (mf0, mf1)):
            for i in (0, len(a["idx"]) - 1):
                np.testing.assert_allclose(b["mats"][i][3][:3], self.moved(a["mats"][i][3]), atol=0.01)
        np.testing.assert_allclose(pc1["origin"][3][:3], self.moved(pc0["origin"][3]), atol=0.01)
        self.lc.check_pairing(pc1, pfs1, enabled=False)
        name = LOC.rsplit("/", 1)[-1] + ".blo"
        b0, b1 = rtpc.parse(self.src.get(".nl", name)), rtpc.parse(moved.get(".nl", name))
        w = [(c0, c1) for c0, c1 in zip(b0.children, b1.children) if c0.get(0x6CA6D4B9)]
        self.assertGreater(len(w), 100)
        for c0, c1 in w[:20]:
            p0 = np.frombuffer(c0.get(0x6CA6D4B9), "<f4").reshape(4, 4)[3]
            p1 = np.frombuffer(c1.get(0x6CA6D4B9), "<f4").reshape(4, 4)[3]
            np.testing.assert_allclose(p1[:3], self.moved(p0), atol=0.01)
            self.assertEqual(c0.get(0xCFFF8405), c1.get(0xCFFF8405))
        self.assertTrue(sarc_write)

    def test_far_warns(self):
        _, rep = self.lm.move(self.st, LOC, [400.0, 0.0, 0.0], 0.0, self.pivot)
        self.assertTrue(rep["warnings"] and "index row" in rep["warnings"][0])

    def test_step_routes_location_edits(self):
        from steps import base_edits as step
        self.assertTrue(step.is_location_target(LOC))
        self.assertFalse(step.is_location_target(LOC + ":ec42983c279a"))
        f = {"id": "e1", "name": "edit_loc", "props": {"target": LOC, "op": "move", "offset": [1, 2, 3], "turn": 10,
                                                      "expect_position": [9900, 1100, 9100]}}
        self.assertEqual(step.location_move(f), {"location": LOC, "offset": [1.0, 2.0, 3.0], "yaw": 10.0,
                                                 "pivot": [9900.0, 1100.0, 9100.0], "note": "edit_loc (e1)"})
        with self.assertRaises(Exception):
            step.location_move({"id": "e2", "name": "x", "props": {"target": LOC, "op": "delete"}})


class Records(unittest.TestCase):
    def test_revolution_entities(self):
        import objects_map
        import naming

        class B:
            def __init__(self, d):
                self.dir = d
                self.names = type("N", (), {"qualify": staticmethod(lambda n: "g4_" + n)})()
                self.ents = [
                    {"id": "r1", "kind": "region", "name": "Region_Isle", "parent": "L", "props": {"province": "Province_Isle"}},
                    {"id": "r2", "kind": "region", "name": "Region_Two", "parent": "L", "props": {}},
                    {"id": "p2", "kind": "province", "name": "Prov_B", "parent": "r2", "props": {}},
                    {"id": "s1", "kind": "settlement", "name": "Outpost_Test", "parent": "r1", "props": {}}]

            def of(self, kind):
                return [e for e in self.ents if e["kind"] == kind]

            def d(self, step, *p):
                return os.path.join(self.dir, step, *p)
        with tempfile.TemporaryDirectory() as t:
            b = B(t)
            out = {}
            objects_map.revolution_entities(b, out, {})
            self.assertEqual(out, {}, "no regions step output: nothing")
            os.makedirs(os.path.join(t, "regions"))
            open(os.path.join(t, "regions", "stamp.json"), "w").write("{}")
            objects_map.revolution_entities(b, out, {})
        self.assertEqual(out["r1"]["records"], [["r", "g4_Region_Isle"], ["p", "g4_Province_Isle"]])
        self.assertEqual(out["r2"]["records"], [["r", "g4_Region_Two"]])
        self.assertEqual(out["p2"]["records"], [["p", "g4_Prov_B"]])
        self.assertEqual(out["s1"]["records"], [["s", "g4_Outpost_Test"]])
        self.assertTrue(naming)


if __name__ == "__main__":
    unittest.main()
