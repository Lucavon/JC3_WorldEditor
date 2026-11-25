"""B1d (wave 3): terrain.base "world" (a diff on the installed world without this project) and mod.json world bases.
Synthetic stand-in roots (temp folders, `vanilla_db` none where the merge allows it), plus the acceptance kit's results
(build/b1/accept_c.py -> build/b1/acc/accept.json; skipped when it has not run).   python -m unittest tools.editor.test_b1d"""
import hashlib
import json
import os
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mergeinstall  # noqa: E402
import sync_plan  # noqa: E402
from steps import heightmap  # noqa: E402
from steps.context import StepError, WS  # noqa: E402
from test_m4 import make_build, tree  # noqa: E402

sys.path.insert(0, os.path.join(WS, "tools"))
from modmerge import bases, core  # noqa: E402

P9 = "terrain/jc3/patches/patch_09_01_33.streampatch"       # cell (0, 4): LOD 9 patch x 1, z 33
P12 = "terrain/jc3/patches/patch_12_00_04.streampatch"      # the cell's LOD 12 patch
T = "ai/tiles/3_35.navmeshc"
OUT9 = "terrain/jc3/patches/patch_09_20_33.streampatch"     # cell (2, 4): outside a [2, 1] extent from cell (0, 4)
ACCEPT = os.path.join(WS, "build", "b1", "acc", "accept.json")
sha = lambda b: hashlib.sha1(b).hexdigest()


def world_build(root, project, files, world):
    """A build whose out/ holds world_base.json (as the heightmap step writes it)."""
    files = dict(files)
    files["world_base.json"] = json.dumps({"format": "jc3-world-base", "version": 1, "profile": "p", "files": world}).encode()
    return make_build(root, project, files)


class Bases(unittest.TestCase):
    """mod.json `base`: based on the current copy = no conflict; changed since = stale; earlier in the profile = lost."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.dz = os.path.join(t, "stand", "dropzone")
        os.makedirs(self.dz)
        self.mods = os.path.join(t, "stand", "special-mods")
        self.kw = dict(dz=self.dz, vanilla_db="none", log=lambda s: None, profile="acc")
        self.a = make_build(os.path.join(t, "a"), "isle_a", {P9: b"A9", P12: b"A12", "locations/a/x.bin": b"AX"})
        self.c = world_build(os.path.join(t, "c"), "isle_c", {P9: b"A9+bank", "locations/c/y.bin": b"CY"},
                             {P9: "isle_a@" + sha(b"A9"), P12: "isle_a@" + sha(b"A12")})

    def tearDown(self):
        self.tmp.cleanup()

    def report(self):
        return json.load(open(os.path.join(self.mods, "_state", "reports", "acc.json"), encoding="utf-8"))

    def test_publish_folds_world_base_into_mod_json(self):
        mergeinstall.install(self.a, **self.kw)
        mergeinstall.install(self.c, **self.kw)
        mj = json.load(open(os.path.join(self.mods, "isle_c", "mod.json"), encoding="utf-8"))
        self.assertEqual(mj["base"], {P9: "isle_a@" + sha(b"A9")})           # only what C ships (not P12)
        self.assertNotIn("world_base.json", tree(os.path.join(self.mods, "isle_c")))
        self.assertNotIn("world_base.json", tree(self.dz))
        lines = []
        mergeinstall.install(self.c, dz=self.dz, vanilla_db="none", log=lines.append, profile="acc")
        self.assertTrue(any("already holds this build" in s for s in lines), lines)    # _same_files ignores world_base.json

    def test_based_copy_is_not_a_conflict(self):
        mergeinstall.install(self.a, **self.kw)
        mergeinstall.install(self.c, **self.kw)
        r = self.report()
        self.assertEqual(r["stats"]["conflicts"], 0)
        self.assertEqual((r["bases"]["current"], r["bases"]["conflicts_dropped"]), (1, 1))
        e = next(e for e in r["paths"] if e["path"] == P9)
        self.assertEqual((e["winner"], e.get("based_on")), ("isle_c", "isle_a"))
        self.assertFalse(any("'base' is ignored" in w for w in r["warnings"]), r["warnings"])
        self.assertEqual(tree(self.dz)[P9], b"A9+bank")
        self.assertIn("built on isle_a", open(os.path.join(self.mods, "_state", "reports", "acc.txt"), encoding="utf-8").read())

    def test_stale_after_the_base_changes(self):
        mergeinstall.install(self.a, **self.kw)
        mergeinstall.install(self.c, **self.kw)
        a2 = make_build(os.path.join(self.tmp.name, "a2"), "isle_a", {P9: b"A9 moved hill", P12: b"A12", "locations/a/x.bin": b"AX"})
        mergeinstall.install(a2, **self.kw)
        r = self.report()
        self.assertEqual(bases.stale_mods(r), ["isle_c"])
        self.assertEqual([x["path"] for x in r["bases"]["stale"]], [P9])
        self.assertTrue(any("isle_c is STALE" in w and "rebuild isle_c" in w for w in r["warnings"]), r["warnings"])
        self.assertEqual(r["stats"]["conflicts"], 1)                          # a real conflict again: C still wins by order
        self.assertEqual(tree(self.dz)[P9], b"A9+bank")

    def test_lost_when_the_base_mod_comes_later(self):
        mergeinstall.install(self.c, **self.kw)
        mergeinstall.install(self.a, **self.kw)                               # profile [isle_c, isle_a]: A wins P9
        r = self.report()
        self.assertEqual([x["path"] for x in r["bases"]["lost"]], [P9])
        self.assertTrue(any("isle_c loses 1 file(s)" in w for w in r["warnings"]), r["warnings"])

    def test_gone_and_bad_entries(self):
        c = world_build(os.path.join(self.tmp.name, "c2"), "isle_c", {P9: b"x"}, {P9: "isle_q@" + sha(b"q")})
        mergeinstall.install(c, **self.kw)
        r = self.report()
        self.assertEqual([x["mod"] for x in r["bases"]["gone"]], ["isle_c"])
        mj = os.path.join(self.mods, "isle_c", "mod.json")
        d = json.load(open(mj, encoding="utf-8"))
        d["base"] = {P9: "not a base", "": "x@" + "0" * 40, T: 5}
        json.dump(d, open(mj, "w", encoding="utf-8"))
        rep = core.merge(mergeinstall.layout(dz=self.dz), "acc", core.NoVanilla(), log=lambda s: None)
        b = bases.annotate(rep, core.scan(mergeinstall.layout(dz=self.dz))[0])
        self.assertEqual(len(b["problems"]), 3)
        self.assertEqual(b["current"] + len(b["stale"]) + len(b["gone"]), 0)


class Stub:
    def __init__(self, t, name, cell):
        self.t, self.cell, self.shared = t, cell, {}
        self.proj = type("P", (), {"name": name})()


class WorldBase(unittest.TestCase):
    """steps/heightmap.world_base / extent: the merge view of terrain.world_profile, its patch / tile files in the extent."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.tmp.name
        cls.root = os.path.join(t, "stand")
        os.makedirs(os.path.join(cls.root, "dropzone"))
        cls.files = {P9: b"A9", T: b"AT", OUT9: b"far"}
        a = make_build(os.path.join(t, "a"), "isle_a", dict(cls.files))
        me = make_build(os.path.join(t, "me"), "bridge_c", {"locations/c/y.bin": b"C"})
        kw = dict(dz=os.path.join(cls.root, "dropzone"), vanilla_db="none", log=lambda s: None, profile="acc")
        mergeinstall.install(a, **kw)
        mergeinstall.install(me, **kw)                       # this project is in the profile too: the view leaves it out
        cls.rel = cls.root                                   # absolute (WS-relative in projects; os.path.join keeps an absolute one)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def b(self, **t):
        return Stub(dict({"base": "world", "world_profile": "acc", "world_root": self.rel, "cells": [2, 1]}, **t), "bridge_c", (0, 4))

    def test_view_files_in_the_extent(self):
        w = heightmap.world_base(self.b(), [2, 1])
        self.assertEqual(w["files"], {P9: "isle_a@" + sha(b"A9"), T: "isle_a@" + sha(b"AT")})      # OUT9 lies in cell (2, 4)
        self.assertEqual(w["profile"], "acc")
        self.assertEqual(open(os.path.join(w["view"], *P9.split("/")), "rb").read(), b"A9")
        self.assertFalse(os.path.exists(os.path.join(w["view"], "locations", "c", "y.bin")))         # not this project's own

    def test_extent_maps_world_to_the_vanilla_edit(self):
        ex = heightmap.extent(self.b())
        self.assertEqual((ex["base"], ex["cells"]), ("vanilla", [2, 1]))
        self.assertIn(P9, ex["world"]["files"])
        with self.assertRaises(StepError):
            heightmap.extent(self.b(lower=True))
        with self.assertRaises(StepError):
            heightmap.world_base(self.b(world_profile="no_such_profile"), [1, 1])
        with self.assertRaises(StepError):
            heightmap.world_base(self.b(world_root="build/no/such/root"), [1, 1])
        with self.assertRaises(StepError):
            heightmap.world_base(self.b(world_profile="../x"), [1, 1])

    def test_patch_reads_go_through_the_view(self):
        sys.path.insert(0, os.path.join(WS, "tools", "re"))
        import terrain_gen_vanilla as tgv
        w = heightmap.world_base(self.b(), [2, 1])
        old = os.environ.get(tgv.VIEW_ENV)
        os.environ[tgv.VIEW_ENV] = w["view"]
        try:
            self.assertEqual(tgv.vanilla_read(P9), b"A9")
            self.assertIsNone(tgv.view_file("terrain/jc3/patches/patch_09_00_33.streampatch"))     # no mod ships it: vanilla's
        finally:
            if old is None:
                os.environ.pop(tgv.VIEW_ENV, None)
            else:
                os.environ[tgv.VIEW_ENV] = old

    def test_sync_plan_ignores_the_record(self):
        self.assertEqual(sync_plan.classify("world_base.json")[0], "none")


@unittest.skipUnless(os.path.exists(ACCEPT), "acceptance kit not run (python build/b1/accept_c.py)")
class Acceptance(unittest.TestCase):
    """build/b1/accept_c.py: A + B + C merged in profile b1acc; C's patches differ from A's only round the abutment; A rebuilt
    with a moved hill makes C stale (only where A changed C's copies); A restored = current again."""

    @classmethod
    def setUpClass(cls):
        cls.r = json.load(open(ACCEPT, encoding="utf-8"))

    def test_merge_has_no_conflicts_and_records_bases(self):
        m = self.r["merge"]
        self.assertEqual((m["stale"], m["lost"]), (0, 0))
        self.assertEqual(m["conflict_paths"], m["reported"])                 # every patch / tile clash is based (no conflict)
        self.assertTrue(all(p.startswith(("terrain/water_", "textures/water/")) for p in m["reported"]), m["reported"])
        self.assertGreater(m["bases_current"], 0)
        self.assertGreater(len(self.r["c"]["mod_base"]), 0)
        self.assertTrue(all(v.split("@")[0] in ("b1acc_a", "b1acc_b") for v in self.r["c"]["mod_base"].values()))

    def test_merged_road_graph_crosses_the_deck(self):
        """G2 traffic fix: A's road start reaches B's road end through the merged graph, one region, the deck (end A .. end B) inside
        ONE edge, and no edge's spline overshoots (length ~ its polyline, monotone along every segment)."""
        gr = self.r["graph"]
        self.assertTrue(gr["connected"])
        self.assertEqual(len(gr["regions"]), 1)
        self.assertEqual(gr["deck_edges"], 1)
        for e in gr["edges"]:
            self.assertTrue(e["monotone"], e)
            self.assertLessEqual(e["length"], 1.05 * e["polyline"] + 0.5, e)

    def test_c_ground_under_its_roads(self):
        """Round 4 (user items 1, 2): on A's and B's land C's road beds and pads lie on C's baked heightmap (every triangle's
        texels within 15 cm: the old surface + diff left 0.4-0.6 m wedges at the caps), the road strip is painted asphalt (276)
        and the trees of A's / B's ground in the clear radius are gone."""
        import glob
        import zlib
        sys.path.insert(0, os.path.join(WS, "tools", "re"))
        import terrain_gen
        import terrain_gen_vanilla as tgv
        import terrain_sites
        from avadf import AdfFile, decode_instance
        c = os.path.join(WS, "build", "b1", "acc", "build", "C")
        H = terrain_gen.heightfield(0, 4, heightmap=os.path.join(c, "work", "heightmap", "heightmap.npy"))
        S = terrain_sites.Sites(os.path.join(c, "work", "heightmap", "sites.json"))
        worst, asphalt, n = 0.0, 0, 0
        for f in sorted(glob.glob(os.path.join(c, "out", "terrain", "jc3", "patches", "patch_09_*.streampatch"))):
            lod, px, pz = (int(v) for v in os.path.basename(f)[:-len(".streampatch")].split("_")[1:])
            adf = AdfFile.from_bytes(open(f, "rb").read())
            lib = adf.type_library()
            tp = tgv._tp(adf, lib, [decode_instance(adf, i, lib) for i in adf.instances])
            m = tgv.Mesh(tp, 9)
            e = m.texels()
            s = m.surface(e)
            ox, oz, _ = tgv.patch_box(9, px, pz)
            X, Z = s[:, 0] + ox, s[:, 2] + oz
            on = (S.floor(X, Z) >= 0.99) & (np.abs(H(X, Z) - H.seabed(X, Z)) > 0.01)
            if on.any():
                worst = max(worst, float(np.abs(s[on, 1] - H(X[on], Z[on])).max()))
            dt = tp["TerrainMaterialDuplexTexture"]
            mat = np.frombuffer(zlib.decompress(dt["Data"].data), "<u4").reshape(dt["Height"], dt["Width"])
            road = (S.road(X, Z) >= 0.99) & (e["i"] % 2 == 0) & (e["j"] % 2 == 0)
            ids = (mat[e["j"][road] // 2, e["i"][road] // 2] >> 4) & 1023
            asphalt += int((ids == 276).sum())
            n += int(road.sum())
        self.assertLessEqual(worst, 0.15, "ground off C's road bed / pad by %.2f m" % worst)
        self.assertGreater(n, 0)
        self.assertGreater(asphalt / n, 0.95)

    def test_c_joints_meet_the_caps(self):
        """Round 6: at both ends of the A+B+C bridge the road and the ground (+ bed) meet the cap's outer-edge top from its model
        within 5 cm (build/b1/joint_check.py, recorded by the kit), and the road profile past the caps is smooth."""
        for p in self.r["profile"]:
            self.assertLessEqual(p["dip"], 0.05, p)
            self.assertLessEqual(p["kink"], 0.06, p)
        self.assertEqual(len(self.r["joints"]), 2)
        for j in self.r["joints"]:
            self.assertTrue(j["ok"], j)

    def test_c_only_moves_ground_round_the_banks(self):
        cmp_ = {k: v for k, v in self.r["compare"].items() if v.get("moved")}
        self.assertTrue(cmp_)
        for rel, v in cmp_.items():
            self.assertNotIn("error", v, rel)
            self.assertGreaterEqual(v["moved_x"][0], -700.0, rel)      # bridge-local: the west bank and C's road (to x -496)
            self.assertLessEqual(v["moved_x"][1], -80.0, rel)           # abutment pad face (-115) - 30 m blend: never B's side
            self.assertLessEqual(max(abs(v["moved_z"][0]), abs(v["moved_z"][1])), 120.0, rel)

    def test_stale_after_a_changes_then_current_again(self):
        a2 = self.r["a2"]
        self.assertEqual(a2["stale_mods"], ["b1acc_c"])
        self.assertTrue(a2["stale"])
        self.assertTrue(a2["warnings"])
        self.assertEqual((self.r["restored"]["stale"], self.r["restored"]["conflicts"]), (0, self.r["merge"]["conflicts"]))


if __name__ == "__main__":
    unittest.main()
