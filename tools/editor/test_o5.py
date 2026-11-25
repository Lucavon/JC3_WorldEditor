"""Offline tests for O5 (occluder boxes .obc and placed plants for new locations). From workspace/:
python -m unittest tools.editor.test_o5

Units need nothing; the writer runs read vanilla data through build/assets.db (no game, no dropzone).
"""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import jc3proj  # noqa: E402
import location_clone as lc  # noqa: E402
import objects_place as op  # noqa: E402
import statics_place as sp  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402
from steps import statics as statics_step  # noqa: E402

FOLDER = "locations/world_locations/o5_test/"
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"
BENCH = "models/jc_environments/structures/rural/elements/parkprops/rural_parkprops_bench_01.lod"


def parse_obc(d):
    v, n = struct.unpack_from("<II", d)
    assert v == 1 and len(d) == 8 + 76 * n
    a = np.frombuffer(d, "<f4", n * 19, 8).reshape(n, 19)
    return a[:, :3], a[:, 3:].reshape(n, 4, 4)


class Schema(unittest.TestCase):
    def setUp(self):
        self.k = jc3proj.load_schema()["kinds"]

    def test_kinds(self):
        self.assertIn("occluder", self.k)
        self.assertIn("plant", self.k)
        by = {p["name"]: p for p in self.k["occluder"]["props"]}
        self.assertEqual(by["half_extents"]["type"], "vec3")
        self.assertLessEqual(by["half_extents"]["max"], sp.OCC_MAX_HALF)
        by = {p["name"]: p for p in self.k["plant"]["props"]}
        self.assertEqual(by["bundle"]["default"], statics_step.PLANT_BUNDLE)
        self.assertEqual(by["collision"]["default"], statics_step.PLANT_COLLISION)
        self.assertGreater(len(by["species"]["options"]), 10)
        self.assertEqual(by["species"]["default"], statics_step.PLANT_SPECIES)
        for o in by["species"]["options"]:
            self.assertTrue(o["value"].startswith("models/") and o["value"].endswith(".lod"), o)


class Obc(unittest.TestCase):
    def test_layout_and_box(self):
        ob = {"kind": "occluder", "half_extents": [1, 2, 3], "yaw": 90}
        M = op.ob_matrix([10.0, 20.0, 30.0], ob).astype(np.float64)
        d, lo, hi = sp.obc_bytes([(ob, [10, 20, 30], M)])
        he, mats = parse_obc(d)
        self.assertEqual(he.tolist(), [[1, 2, 3]])
        self.assertEqual(mats[0][3, :3].tolist(), [10, 20, 30])
        # yaw 90 swaps the X and Z extents of the AABB
        np.testing.assert_allclose(hi - lo, [6, 4, 2], atol=1e-4)
        # same layout location_clone.obc_select reads (the vanilla .obc reader of our tools)
        r = lc.obc_select(d, [[0, 0, 100, 100]], np.eye(4))
        self.assertEqual(r[1], 1)

    def test_bad_extents(self):
        for he in ([0, 1, 1], [1, 1], [1, 1, 5000]):
            ob = {"kind": "occluder", "half_extents": he}
            with self.assertRaises(SystemExit):
                sp.obc_bytes([(ob, [0, 0, 0], np.eye(4))])


class W:
    pos, yaw, tilted = (1.0, 0.0, 2.0), 0.0, False

    def spec(self, num):
        return {"yaw": 0}


class FakeBuild:
    def __init__(self, ents):
        self.ents = ents
        self.loc = {}

    def of(self, *kinds):
        return [e for e in self.ents if e["kind"] in kinds]


class Plants(unittest.TestCase):
    def test_plant_default_species(self):
        b = FakeBuild([{"kind": "plant", "name": "p", "props": {}, "world": W()}])
        self.assertEqual(statics_step.objects(b)[0]["asset"], statics_step.PLANT_SPECIES)

    def test_plant_defaults(self):
        b = FakeBuild([{"kind": "plant", "name": "p", "props": {"species": BENCH}, "world": W()},
                       {"kind": "plant", "name": "q", "props": {"species": BENCH, "asset": "models/x.lod", "bundle": "far",
                                                                 "collision": "hull", "ground": False}, "world": W()},
                       {"kind": "occluder", "name": "o", "props": {"half_extents": [1, 1, 1]}, "world": W()}])
        a, c, o = statics_step.objects(b)
        self.assertEqual((a["asset"], a["bundle"], a["collision"], a["y"]), (BENCH, "near", "none", "ground"))
        self.assertNotIn("species", a)
        self.assertEqual((c["asset"], c["bundle"], c["collision"]), ("models/x.lod", "far", "hull"))
        self.assertNotIn("y", c)
        self.assertEqual((o["kind"], o["half_extents"]), ("occluder", [1, 1, 1]))


@unittest.skipUnless(os.path.exists(op.DB), "needs build/assets.db")
class Writer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="o5_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_spec(self, name, objs):
        p = os.path.join(self.tmp, name + ".json")
        json.dump({"name": name, "folder": FOLDER, "index": INDEX, "objects": objs}, open(p, "w"))
        out = os.path.join(self.tmp, name, "stage")
        os.makedirs(out, exist_ok=True)
        sp.build(p, out)
        return out

    def entries(self, out, loc, ext):
        d = open(os.path.join(out, FOLDER + loc + ext), "rb").read()
        return d, sarc_entries(d)

    def test_occluder_with_statics(self):
        out = self.run_spec("t_occ", [{"asset": BENCH, "pos": [0.0, 100.0, 0.0], "collision": "hull"},
                                      {"kind": "occluder", "pos": [0.0, 101.0, 0.0], "half_extents": [0.5, 0.3, 0.2]}])
        d, ents = self.entries(out, "t_occ", ".nl")
        names = [n for n, _, _ in ents]
        self.assertEqual(names[-3:], [FOLDER + "t_occ.pfic", FOLDER + "t_occ.obc", FOLDER + "t_occ.blo"])
        off, size = next((o, s) for n, o, s in ents if n.endswith(".obc"))
        he, mats = parse_obc(d[off:off + size])
        np.testing.assert_allclose(he, [[0.5, 0.3, 0.2]], atol=1e-6)
        np.testing.assert_allclose(mats[0][3, :3], [0, 101, 0], atol=1e-4)

    def test_occluder_only_location(self):
        out = self.run_spec("t_occ2", [{"kind": "occluder", "pos": [5.0, 50.0, 5.0], "half_extents": [10, 10, 10],
                                        "location": "walls"}])
        _, ents = self.entries(out, "walls", ".nl")
        self.assertEqual([n.rsplit("/", 1)[1] for n, _, _ in ents], ["walls.nl.mdic", "walls.obc", "walls.blo"])
        _, ents = self.entries(out, "walls", ".fl")
        self.assertEqual([n.rsplit("/", 1)[1] for n, _, _ in ents], ["walls.fl.mdic"])


if __name__ == "__main__":
    unittest.main()
