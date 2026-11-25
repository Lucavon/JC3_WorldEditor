"""HL-3 / HL-4 tests: the house library (tools/re/house_lib.py), LibStore, index selection in location_clone, the `unit` building path
of the buildings step and the build frame in objects.json. The library parts run when build/house_lib exists
(python tools/re/house_lib.py export), else they are skipped.

python -m unittest tools.editor.test_hl
"""
import json
import math
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "editor"))

import location_clone as lc  # noqa: E402
import objects_map  # noqa: E402
from asset_test import sarc_write  # noqa: E402
from steps import buildings  # noqa: E402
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


class TestUnitMissing(unittest.TestCase):
    def test_unknown_unit(self):
        with self.assertRaises(StepError):
            buildings.unit_source("no_such_unit_000000")


if __name__ == "__main__":
    unittest.main()
