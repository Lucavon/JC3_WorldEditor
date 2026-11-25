"""Offline tests for VX (vanilla object index: tools/editor/vanilla_index.py). From workspace/:
python -m unittest tools.editor.test_vx

Builds the index from the R5 census into build/vx_test/index (never the editor's cache) and checks it against the census and
against the vanilla files as the mod merger reads them (`modmerge.py object --json`).
"""
import json
import os
import pickle
import shutil
import subprocess
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vanilla_index as vx  # noqa: E402

WS = vx.WS
OUT = os.path.join(WS, "build", "vx_test", "index")
LAMP = "locations/world_locations/51x49/51x49_house:22c44c0a93ed"  # the farm street lamp `mesh_full` (M5 in-game test)
WALL = "locations/world_locations/51x49/51x49_house:mdicfl:0"      # rural_wall_c_8m, a far-shell static
CENSUS_OK = os.path.exists(os.path.join(vx.CENSUS, "objects.npz")) and os.path.exists(os.path.join(vx.CENSUS, "content.pkl"))


def merger_world(target):
    """Row 3 of the vanilla `world` matrix of a target, read by the mod merger."""
    r = subprocess.run([sys.executable, os.path.join(WS, "tools", "modmerge.py"), "object", target, "--json"],
                       capture_output=True, text=True, cwd=WS, timeout=120)
    d = json.loads(r.stdout)
    w = next(p for p in d["props"] if p["prop"] == "world")["vanilla"]
    return [w[12], w[13], w[14]]


class TestUnits(unittest.TestCase):
    def test_targets(self):
        self.assertEqual(vx.target_of("a/b", vx.SRC_BLO, 0x22C44C0A93ED), "a/b:22c44c0a93ed")
        self.assertEqual(vx.target_of("a/b", vx.SRC_MDICFL, 7), "a/b:mdicfl:7")
        self.assertEqual(vx.parse_target("a/b:22c44c0a93ed"), ("a/b", vx.SRC_BLO, 0x22C44C0A93ED))
        self.assertEqual(vx.parse_target("a/b:mdicnl:12"), ("a/b", vx.SRC_MDICNL, 12))
        self.assertIsNone(vx.parse_target("nohex:zz"))
        self.assertEqual(vx.oid48(0x22C44C0A, 0x1234_93ED), 0x22C44C0A93ED)

    def test_tiles(self):
        self.assertEqual(vx.tile_of(-16384, -16384), (0, 0))
        self.assertEqual(vx.tile_of(-16384.01, 0), (-1, 32))
        self.assertEqual(vx.tile_of(16383.9, 16383.9), (63, 63))


@unittest.skipUnless(CENSUS_OK, "R5 census not present (tools/re/r5_census.py all)")
class TestIndex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(OUT, ignore_errors=True)
        cls.man = vx.build(OUT, force=True)

    def test_counts_match_filtered_census(self):
        z = np.load(os.path.join(vx.CENSUS, "objects.npz"))
        names = [str(c) for c in z["class_names"]]
        wanted = {c for _, _, _, cl in vx.CATEGORIES for c in cl}
        keep = np.isin(np.array(names), list(wanted))[z["cls"]] & ~np.isnan(z["pos"][:, 0])
        with open(os.path.join(vx.CENSUS, "content.pkl"), "rb") as f:
            content = pickle.load(f)
        statics = sum((r.get(k) or {}).get("n", 0) for r in content.values() for k in ("mdic_nl", "mdic_fl"))
        self.assertEqual(self.man["total"], int(keep.sum()) + statics)
        self.assertEqual(sum(self.man["tiles"].values()), self.man["total"])
        self.assertEqual(sum(self.man["by_category"].values()), self.man["total"])
        self.assertEqual(self.man["by_category"]["static"], statics)
        files = [n for n in os.listdir(OUT) if n.endswith(".bin")]
        self.assertEqual(len(files), len(self.man["tiles"]))
        rec_bytes = sum(np.dtype(dt).itemsize for _, dt in vx.COLUMNS)
        n_read = 0
        for n in files:
            t = vx.read_tile(os.path.join(OUT, n))
            self.assertEqual(os.path.getsize(os.path.join(OUT, n)), vx.HEADER + rec_bytes * t["n"])
            self.assertEqual(vx.tile_name(t["tx"], t["tz"]) + ".bin", n)
            x0 = vx.WORLD_MIN + t["tx"] * vx.TILE_M
            z0 = vx.WORLD_MIN + t["tz"] * vx.TILE_M
            self.assertTrue(np.all((t["x"] >= x0) & (t["x"] < x0 + vx.TILE_M)), n)
            self.assertTrue(np.all((t["z"] >= z0) & (t["z"] < z0 + vx.TILE_M)), n)
            n_read += t["n"]
        self.assertEqual(n_read, self.man["total"])

    def test_known_objects_at_their_position(self):
        for target, cls, model in ((LAMP, "CRigidObject", "streetlight_rural_a.lod"), (WALL, "static", "rural_wall_c_8m.lod")):
            rec = vx.find(target, OUT)
            self.assertIsNotNone(rec, target)
            self.assertEqual(rec["target"], target)
            self.assertEqual(rec["class"], cls)
            self.assertTrue(rec["model"].endswith(model), rec["model"])
            want = merger_world(target)
            self.assertLess(max(abs(a - b) for a, b in zip(rec["pos"], want)), 0.01, (target, rec["pos"], want))
            near = vx.query(rec["pos"][0], rec["pos"][2], 0.5, OUT)
            self.assertIn(target, [e["target"] for e in near])

    def test_dlc_locations_indexed(self):
        dlc = {i for i, l in enumerate(self.man["locations"]) if l["source"] != "base"}
        hits = 0
        for n in self.man["tiles"]:
            t = vx.read_tile(os.path.join(OUT, n + ".bin"))
            hits += int(np.isin(t["loc"], list(dlc)).sum())
        self.assertGreater(hits, 100000)

    def test_twins_flagged(self):
        t = vx.read_tile(os.path.join(OUT, vx.tile_name(*vx.tile_of(9900, 9150)) + ".bin"))
        src = t["bits"] & 0xFF
        twin = (t["bits"] >> 8) & vx.FLAG_TWIN
        self.assertTrue(np.all(twin[src != vx.SRC_MDICNL] == 0))
        self.assertGreater(int(twin.sum()), 0)

    def test_rerun_is_noop(self):
        man = vx.build(OUT)
        self.assertFalse(man["built"])
        self.assertEqual(man["key"], self.man["key"])

    def test_cli_json(self):
        r = subprocess.run([sys.executable, os.path.join(HERE, "vanilla_index.py"), "tiles", "--out", OUT, "--json"],
                           capture_output=True, text=True, cwd=WS, timeout=120)
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"])
        self.assertFalse(d["built"])
        self.assertEqual(d["total"], self.man["total"])


if __name__ == "__main__":
    unittest.main()
