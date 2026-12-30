"""HL-3 / HL-4 tests: the house library (tools/re/house_lib.py), LibStore, index selection in location_clone, the `unit` building path
of the buildings step and the build frame in objects.json. The library parts run when build/house_lib exists
(python tools/re/house_lib.py export), else they are skipped.

python -m unittest tools.editor.test_hl
"""
import contextlib
import io
import json
import math
import os
import sys
import tempfile
import types
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "editor"))

import location_clone as lc  # noqa: E402
import objects_map  # noqa: E402
from asset_test import sarc_write  # noqa: E402
from steps import buildings, landmarks  # noqa: E402
from steps.context import StepError  # noqa: E402

LIB = buildings.HOUSE_LIB


class TestLibStore(unittest.TestCase):
    def test_reads_loose_then_embedded_then_base(self):
        class Base:
            top = {}

            def read(self, path):
                return "base", {}, b"base:" + path.encode()
        with tempfile.TemporaryDirectory() as d:
            loc = "locations/world_locations/jc3mod_lib/u1"
            os.makedirs(os.path.join(d, os.path.dirname(loc)))
            open(os.path.join(d, loc + ".nl"), "wb").write(sarc_write([(loc + ".blo", b"BLO!", None), ("models/x.lod", None, 7)]))
            open(os.path.join(d, "loose.bin"), "wb").write(b"LOOSE")
            st = lc.LibStore(Base(), d)
            self.assertEqual(st.read("loose.bin")[2], b"LOOSE")
            self.assertEqual(st.read(loc + ".blo")[2], b"BLO!")              # inside the unit's .nl
            self.assertEqual(st.read("models/x.lod")[2], b"base:models/x.lod")  # a reference entry: the game's file
            self.assertEqual(st.top, {})                                     # everything else is the base store's

    def test_store_for(self):
        self.assertIsInstance(lc.store_for({"library": LIB}), lc.LibStore)
        self.assertNotIsInstance(lc.store_for({}), lc.LibStore)


class TestBuildingXf(unittest.TestCase):
    def test_editor_convention(self):
        xf = objects_map.building_xf(-35.0, [-9561.0, 1310.85, 5877.0])
        a = math.radians(-35.0)
        self.assertAlmostEqual(xf[0], math.cos(a), 5)
        self.assertAlmostEqual(xf[2], -math.sin(a), 5)   # Transforms.rot3: row 0 = (cos, 0, -sin)
        self.assertAlmostEqual(xf[8], math.sin(a), 5)
        self.assertEqual(xf[12:16], [-9561.0, 1310.85, 5877.0, 1.0])


@unittest.skipUnless(os.path.isfile(os.path.join(LIB, "index.json")), "no house library (python tools/re/house_lib.py export)")
class TestLibrary(unittest.TestCase):
    def setUp(self):
        self.units = json.load(open(os.path.join(LIB, "index.json")))["units"]

    def test_units_pair_and_have_statics(self):
        st = lc.LibStore(lc.Store(lc.DB), LIB)
        for u in self.units[:4]:
            mn, mf, pc, pfs = lc.Location(st, u["location"]).statics()
            lc.check_pairing(pc, pfs, enabled=False)
            self.assertGreater(len(mf["idx"]), 0, u["id"])
            self.assertGreater(sum(1 for i in range(pfs.n) if pfs.flags(i) & lc.IS_ENABLED), 0, u["id"])
            # the unit sits at its origin: the ground point (0, 0, 0) is inside the footprint, the shells round y 0
            x0, z0, x1, z1 = u["footprint"]
            self.assertTrue(x0 < 0 < x1 and z0 < 0 < z1, (u["id"], u["footprint"]))
            self.assertLess(abs(float(mf["mats"][:, 3, 1].mean())), 5.0, u["id"])

    def test_unit_source(self):
        u = self.units[0]
        src, path = buildings.unit_source(u["id"])
        self.assertEqual(src["source"], u["location"])
        self.assertTrue(src["unit"] and src["match"] == "" and src["ground_y"] == 0.0)
        self.assertTrue(os.path.isfile(path))
        unit = json.load(open(path))
        self.assertEqual(src["row_source"], unit["source"])   # the index row template is the vanilla source's


@unittest.skipUnless(os.path.isfile(os.path.join(LIB, "index.json")), "no house library (python tools/re/house_lib.py export)")
class TestLiveHouse(unittest.TestCase):
    def test_add_and_remove(self):
        import live_house
        import propfile
        uid = json.load(open(os.path.join(LIB, "index.json")))["units"][0]["id"]
        with tempfile.TemporaryDirectory() as dz:
            r = live_house.add(uid, "lh_test_001", [-9600.0, 1310.0, 5850.0], 30.0, dz, LIB)
            self.assertTrue(r["ok"] and r["location"] == live_house.FOLDER + "lh_test_001")
            for p in r["files"] + [r["locadd"]]:
                self.assertTrue(os.path.isfile(p), p)
            row = propfile.Reader(open(r["locadd"], "rb").read()).node()
            self.assertEqual(list(row["children"]), [lc.H(r["location"])])
            (lo, hi) = r["aabb"]
            self.assertTrue(lo[0] < -9600 < hi[0] and lo[2] < 5850 < hi[2], r["aabb"])   # placed round the pose
            self.assertEqual(len(live_house.remove("lh_test_001", dz)["removed"]), 3)


@unittest.skipUnless(os.path.isfile(os.path.join(LIB, "index.json")), "no house library (python tools/re/house_lib.py export)")
class TestFarStandIns(unittest.TestCase):
    """A building without a landmark gets a far stand-in by itself; copies of one house share its model."""
    FOLDER = "locations/world_locations/jc3mod_hltest/"
    UNIT = "rural_rural_building_c_01_edcfb6"
    POSES = {"a": ([-5600.0, 1100.0, 11200.0], 0.0), "b": ([-5500.0, 1130.0, 11300.0], 71.0)}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        src = buildings.unit_source(self.UNIT)[0]
        self.items = [dict({k: src[k] for k in ("source", "boxes", "match", "unit", "row_source")}, name=n, pivot=[0.0, 0.0, 0.0], yaw=yaw,
                           target=at) for n, (at, yaw) in self.POSES.items()]
        self.flat = [{"id": "ent_" + n, "name": n, "kind": "building", "props": {"unit": self.UNIT}} for n in self.POSES]
        self.spec = os.path.join(self.dir.name, "buildings", "buildings.json")
        os.makedirs(os.path.dirname(self.spec))
        with open(self.spec, "w") as f:
            json.dump({"folder": self.FOLDER, "index": "dlc/x/x_world.bin", "items": self.items, "library": LIB}, f)
        self.b = types.SimpleNamespace(
            of=lambda *k: [f for f in self.flat if f["kind"] in k], d=lambda *p: os.path.join(self.dir.name, *p), folder=self.FOLDER,
            names=types.SimpleNamespace(legacy=False, landmark_name=lambda n: "hltest_%s_landmark" % n))

    def test_which_buildings_get_one(self):
        self.assertEqual([e["name"] for e in landmarks.houses(self.b, set())], ["hltest_a_landmark", "hltest_b_landmark"])
        self.assertEqual([e["name"] for e in landmarks.houses(self.b, {"ent_a"})], ["hltest_b_landmark"])   # has a landmark entity
        self.flat[1]["props"]["stand_in"] = False
        self.assertEqual(landmarks.houses(self.b, {"ent_a"}), [])
        self.flat[1]["props"]["stand_in"] = True
        self.b.names.legacy = True
        self.assertEqual(landmarks.houses(self.b, set()), [])

    def test_copies_share_a_model_and_stand_where_the_house_stands(self):
        import landmark
        import rtpc
        stage, out, cache, sp = (os.path.join(self.dir.name, n) for n in ("stage", "out", "cache", "spec.json"))
        with contextlib.redirect_stdout(io.StringIO()):
            lc.build(self.spec, stage)

        def stand_ins():
            with open(sp, "w") as f:
                json.dump({"tag": "hltest", "mode": "toc", "add": landmarks.houses(self.b, set())}, f)
            with contextlib.redirect_stdout(io.StringIO()) as said:
                landmark.build(sp, out, root=stage, jobs=1, cache_dir=cache)
            with open(os.path.join(out, "global", "landmarks_gen.blo"), "rb") as f:
                infos = [landmark.lm_info(n) for n in rtpc.parse(f.read()).children]
            return {i["name"]: i for i in infos if i["name"].startswith("hltest_")}, said.getvalue()
        got, _ = stand_ins()
        a, b = got["hltest_a_landmark"], got["hltest_b_landmark"]
        self.assertEqual(a["filename"], b["filename"])
        Ma, Mb = (lc.placement(i["pivot"], i["target"], i["yaw"])[0] for i in self.items)
        self.assertLess(np.abs(b["world"] - a["world"].astype(np.float64) @ np.linalg.inv(Ma) @ Mb).max(), 1e-2)
        st = landmark.DzStore(lc.store_for({}), root=stage)
        for i in (a, b):                                                  # the model's box lies in the box of the house's own pieces
            with open(os.path.join(out, landmark.stem_of(i["filename"]) + "_lod1.rbm"), "rb") as f:
                P = landmark.mesh(landmark.parse_model(f.read()))[0] @ i["world"][:3, :3] + i["world"][3, :3]
            near, far = lc.Location(st, i["location"]).statics()[:2]
            box = np.vstack([m["box"] for m in (near, far) if len(m["idx"])])
            self.assertTrue((P.min(0) > box[:, :3].min(0) - 2).all() and (P.max(0) < box[:, 3:].max(0) + 2).all(), i["name"])
        # moved: the model is not made again, the stand-in follows
        self.items[0]["target"] = [-5590.0, 1105.0, 11200.0]
        with open(self.spec, "w") as f:
            json.dump({"items": self.items, "library": LIB}, f)
        moved, said = stand_ins()
        self.assertIn("cached", said)
        self.assertLess(np.abs(moved["hltest_a_landmark"]["world"][3, :3] - a["world"][3, :3] - [10.0, 5.0, 0.0]).max(), 1e-2)


class TestUnitMissing(unittest.TestCase):
    def test_unknown_unit(self):
        with self.assertRaises(StepError):
            buildings.unit_source("no_such_unit_000000")


if __name__ == "__main__":
    unittest.main()
