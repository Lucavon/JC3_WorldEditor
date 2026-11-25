"""Offline tests for T7a (terrain occluders: terrain.occludersc). From workspace/:  python -m unittest tools.editor.test_t7

Needs build/assets.db (the live vanilla list). The island checks use build/t7a (default off, must equal build/verify_gb4) and
build/t7a_auto (terrain.occluders: auto + one hand box) when they exist; the WP report lists the build commands. No game, no dropzone.
"""
import json
import os
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
sys.path.insert(0, os.path.join(HERE, ".."))
import sync_plan  # noqa: E402
import terrain_occluders as to  # noqa: E402

ISLAND_OFF = os.path.join(WS, "build", "t7a")
ISLAND_AUTO = os.path.join(WS, "build", "t7a_auto")
REF = os.path.join(WS, "build", "verify_gb4")
FILE = "terrain/jc3/terrain.occludersc"
DB = os.path.join(WS, "build", "assets.db")


class Hill:
    """Stand-in for terrain_gen.HeightmapIsland: a cone over one 4096 m cell (x0, z0, w, d, callable on broadcast arrays)."""

    def __init__(self, x0=-12288.0, z0=4096.0, peak=500.0, radius=1500.0, cells=1):
        self.x0, self.z0, self.w, self.d = x0, z0, 4096.0 * cells, 4096.0 * cells
        self.peak, self.radius = peak, radius

    def __call__(self, x, z):
        r = np.hypot(x - (self.x0 + self.w / 2), z - (self.z0 + self.d / 2))
        return to.SEA + np.maximum(-50.0, self.peak * (1 - r / self.radius))


def need_db(f):
    return unittest.skipUnless(os.path.exists(DB), "build/assets.db missing")(f)


class Kind(unittest.TestCase):
    def test_schema(self):
        k = json.load(open(os.path.join(HERE, "schema", "kinds", "terrain_occluder.json"), encoding="utf-8"))
        by = {p["name"]: p for p in k["props"]}
        self.assertEqual(sorted(by), ["half_extents", "yaw"])
        self.assertEqual([o["value"] for o in by["yaw"]["options"]], [0, 90, 180, 270])
        self.assertEqual(by["half_extents"]["type"], "vec3")
        self.assertIn("restart", k["tooltip"].lower())

    def test_loads_with_the_schema_folder(self):
        import jc3proj
        self.assertIn("terrain_occluder", jc3proj.load_schema()["kinds"])

    def test_island_layer_key_documented(self):
        s = json.load(open(os.path.join(HERE, "schema", "layers", "island.json"), encoding="utf-8"))
        names = {p["name"] for p in s["props"]}
        self.assertIn("terrain.occluders", names)
        self.assertIn("terrain.occluders_margin", names)


class Greedy(unittest.TestCase):
    def test_selftest(self):
        to.selftest()

    def test_empty_and_small(self):
        self.assertEqual(to.greedy(np.zeros((8, 8), np.int32)), [])
        T = np.zeros((8, 8), np.int32)
        T[3, 3] = 30                                    # one cell: below the 2 x 2 minimum
        self.assertEqual(to.greedy(T), [])

    def test_boxes_stay_under_their_tops(self):
        rng = np.random.default_rng(3)
        T = (rng.integers(0, 4, (40, 40)) * 0 + 18 + (np.add.outer(np.arange(40), np.arange(40)) % 7)).astype(np.int32)
        T[:6] = 0
        cover = np.zeros_like(T)
        for i0, j0, i1, j1, h in to.greedy(T):
            self.assertTrue((T[j0:j1, i0:i1] >= h).all())
            cover[j0:j1, i0:i1] = np.maximum(cover[j0:j1, i0:i1], h)
        self.assertTrue((cover <= T).all())
        self.assertGreater(cover.sum(), 0.6 * T.sum())


class Hills(unittest.TestCase):
    def test_tops_are_below_the_ground_by_the_margin(self):
        H = Hill()
        T, x0, z0 = to.cell_tops(H, 16.0)
        self.assertEqual(T.shape, (64, 64))
        self.assertGreater((T > 0).sum(), 100)
        self.assertEqual(T[0, 0], 0)                                    # the cone's foot is at sea level: no box
        self.assertTrue((T[T > 0] * 64 >= to.SEA + to.MIN_TOP).all())

    def test_every_auto_box_has_the_margin_everywhere(self):
        H = Hill()
        for margin in (10.0, 16.0, 40.0):
            boxes = to.auto_boxes(H, margin)
            self.assertGreater(len(boxes), 1)
            for b in boxes:
                cl = to.clearance(H, b)
                self.assertGreaterEqual(cl, margin - 1e-6, (margin, b))
                self.assertEqual(b["centre"][1], b["half"][1])           # bottom at y = 0
                self.assertTrue(all(abs(v / 64 - round(v / 64)) < 1e-9 for v in b["centre"][0:1] + b["centre"][2:] + b["half"][0:1] + b["half"][2:]))

    def test_multi_cell_extent(self):
        H = Hill(cells=2, radius=3000.0)
        T, _, _ = to.cell_tops(H)
        self.assertEqual(T.shape, (128, 128))
        self.assertTrue(all(to.clearance(H, b) >= to.MARGIN - 1e-6 for b in to.auto_boxes(H)))

    def test_low_island_gets_no_boxes(self):
        self.assertEqual(to.auto_boxes(Hill(peak=40.0)), [])

    def test_margin_guard(self):
        for bad in (5, 9.9, 300, "16", True):
            with self.assertRaises(to.OccluderError):
                to.check_margin(bad)
        self.assertEqual(to.check_margin(10), 10.0)

    def test_hand_box_problems(self):
        H = Hill()
        ok = {"name": "ok", "centre": [-10240, 100, 6144], "half": [64, 100, 64]}
        poke = {"name": "poke", "centre": [-10240, 1500, 6144], "half": [64, 200, 64]}
        far = {"name": "far", "centre": [16000, 100, 16000], "half": [500, 100, 500]}
        flat = {"name": "flat", "centre": [0, 1, 0], "half": [0, 1, 1]}
        p = to.hand_problems(H, [ok, poke])
        self.assertEqual([(x["name"], x["severity"]) for x in p], [("poke", "warning")])
        self.assertIn("culls", p[0]["msg"])
        self.assertEqual([x["severity"] for x in to.hand_problems(H, [far])], ["error"])
        self.assertEqual([x["severity"] for x in to.hand_problems(H, [flat])], ["error"])


class TheFile(unittest.TestCase):
    @classmethod
    @need_db
    def setUpClass(cls):
        cls.van = to.vanilla_bytes()
        cls.tmp = tempfile.mkdtemp(prefix="t7_")

    def test_vanilla_reencodes_byte_identical(self):
        import avadf
        a = avadf.load(self.van)
        lib = a.type_library()
        v = avadf.decode_instance(a, a.instances[0], lib)
        avadf.encode_instances(a, [v], lib)
        self.assertEqual(a.to_bytes(), self.van)

    def test_vanilla_list_shape(self):
        v = to.read(self.van)
        self.assertEqual(len(v), 2944)
        self.assertFalse(any(b["rotated"] for b in v))

    def test_write_appends_after_vanilla(self):
        out = os.path.join(self.tmp, "a", "o.occludersc")
        mine = [{"centre": [-12000.0, 300.0, 5000.0], "half": [128.0, 300.0, 192.0]},
                {"centre": [-11000.5, 100.0, 5500.0], "half": [64.0, 100.0, 64.0]}]
        n = to.write(out, mine, self.van)
        self.assertEqual(n, 2944)
        got = to.read(open(out, "rb").read())
        self.assertEqual(len(got), 2946)
        self.assertEqual(got[:2944], to.read(self.van))
        self.assertEqual(got[2944]["centre"], [-12000.0, 300.0, 5000.0])
        self.assertEqual(got[2945]["half"], [64.0, 100.0, 64.0])
        self.assertFalse(any(b["rotated"] for b in got))

    def test_off_and_no_hand_boxes_writes_no_file(self):
        out = os.path.join(self.tmp, "b", "o.occludersc")
        rep = to.build(out, Hill(), "off", 16.0, [], self.van)
        self.assertFalse(os.path.exists(out))
        self.assertEqual((rep["auto"], rep["hand"]), (0, 0))

    def test_off_keeps_hand_boxes_and_auto_adds_more(self):
        hand = [{"name": "h", "centre": [-10240.0, 100.0, 6144.0], "half": [64.0, 100.0, 64.0]}]
        o1, o2 = (os.path.join(self.tmp, n, "o.occludersc") for n in ("c", "d"))
        r1 = to.build(o1, Hill(), "off", 16.0, hand, self.van)
        r2 = to.build(o2, Hill(), "auto", 16.0, hand, self.van)
        self.assertEqual((r1["auto"], r1["hand"]), (0, 1))
        self.assertGreater(r2["auto"], 1)
        self.assertEqual(len(to.read(open(o2, "rb").read())), 2944 + r2["auto"] + 1)
        self.assertEqual(to.check(o2, Hill()), [])

    def test_check_finds_a_poking_box(self):
        out = os.path.join(self.tmp, "e", "o.occludersc")
        to.write(out, [{"centre": [-10240.0, 1500.0, 6144.0], "half": [64.0, 200.0, 64.0]}], self.van)
        bad = to.check(out, Hill())
        self.assertEqual([i for i, _ in bad], [2944])
        self.assertLess(bad[0][1], 0)

    def test_report_written(self):
        out, rep = (os.path.join(self.tmp, "f", n) for n in ("o.occludersc", "r.json"))
        os.makedirs(os.path.dirname(rep))
        to.build(out, Hill(), "auto", 16.0, [], self.van, rep)
        r = json.load(open(rep))
        self.assertEqual((r["mode"], r["vanilla"], r["hand"]), ("auto", 2944, 0))


class Merger(unittest.TestCase):
    """terrain.occludersc is claimed by the ADF adapter: boxes are positional with append detection."""

    @classmethod
    @need_db
    def setUpClass(cls):
        cls.van = to.vanilla_bytes()
        cls.tmp = tempfile.mkdtemp(prefix="t7m_")

    def mod(self, name, boxes):
        out = os.path.join(self.tmp, name + ".occludersc")
        to.write(out, boxes, self.van)
        return open(out, "rb").read()

    def merged(self, mods):
        from modmerge import adapters
        from modmerge.test_m2 import merge, out_bytes
        self.assertEqual(adapters.find(FILE).name, "adf")
        r = merge(FILE, self.van, mods)
        return r, to.read(out_bytes(r, mods))

    def box(self, x):
        return {"centre": [x, 200.0, 5000.0], "half": [64.0, 200.0, 64.0]}

    def test_two_projects_append_both(self):
        a, b = self.mod("a", [self.box(-12000.0), self.box(-11800.0)]), self.mod("b", [self.box(-9000.0)])
        r, got = self.merged([("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        self.assertEqual([x["centre"][0] for x in got[2944:]], [-12000.0, -11800.0, -9000.0])
        self.assertEqual(got[:2944], to.read(self.van))

    def test_same_box_from_two_mods_is_one_box(self):
        a, b = self.mod("a", [self.box(-12000.0)]), self.mod("b", [self.box(-12000.0)])
        r, got = self.merged([("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        self.assertEqual(len(got), 2945)

    def test_one_mod_alone_is_taken_whole(self):
        a = self.mod("a", [self.box(-12000.0)])
        r, got = self.merged([("a", a)])
        self.assertEqual((r.conflicts, len(got)), ([], 2945))


class SyncPlan(unittest.TestCase):
    def test_restart_rule(self):
        kind, why, _ = sync_plan.classify(FILE)
        self.assertEqual(kind, "restart")
        self.assertIn("once", why)

    def test_other_terrain_files_unchanged(self):
        self.assertEqual(sync_plan.classify("terrain/jc3/patches/patch_09_08_40.streampatch")[0], "cmd")


class Step(unittest.TestCase):
    """steps/maps.py occluders(): the layer key and the terrain_occluder entities, guarded."""

    class W:
        def __init__(self, pos, yaw=0, tilted=False):
            self.pos, self.yaw, self.tilted = pos, yaw, tilted

    class B:
        def __init__(self, t, ents):
            self.t, self.ents = t, ents

        def of(self, *kinds):
            return [e for e in self.ents if e["kind"] in kinds]

    def ent(self, name="e", pos=(0, 100, 0), yaw=0, half=(100, 50, 20), tilted=False):
        return {"kind": "terrain_occluder", "name": name, "id": "ent_" + name, "world": self.W(list(pos), yaw, tilted),
                "props": {"half_extents": list(half)}}

    def occ(self, t, *ents):
        from steps import maps
        return maps.occluders(self.B(t, list(ents)))

    def test_default_is_off_and_empty(self):
        self.assertEqual(self.occ({}), ("off", 16.0, []))

    def test_hand_box_yaw_swaps_the_sides(self):
        _, _, h = self.occ({}, self.ent(yaw=90), self.ent("f", yaw=180))
        self.assertEqual(h[0]["half"], [20.0, 50.0, 100.0])
        self.assertEqual(h[1]["half"], [100.0, 50.0, 20.0])
        self.assertEqual(h[0]["centre"], [0, 100, 0])

    def test_guards(self):
        from steps.context import StepError
        for t, e in (({"occluders": "on"}, []), ({"occluders_margin": 3}, []), ({"occluders": "auto", "base": "vanilla"}, []),
                     ({}, [self.ent(yaw=45)]), ({}, [self.ent(tilted=True)])):
            with self.assertRaises(StepError, msg=(t, e)):
                self.occ(t, *e)


class IslandBuilds(unittest.TestCase):
    """The frozen island with the default (off) is unchanged; with auto it gains exactly the occluder file."""

    def manifest(self, d):
        return json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))["files"]

    @unittest.skipUnless(os.path.exists(os.path.join(ISLAND_OFF, "manifest.json")) and
                         os.path.exists(os.path.join(REF, "manifest.json")), "island builds missing")
    def test_default_off_equals_the_installed_island(self):
        a, b = self.manifest(REF), self.manifest(ISLAND_OFF)
        self.assertEqual(sorted(a), sorted(b))
        self.assertEqual([p for p in a if a[p]["sha1"] != b[p]["sha1"]], [])
        self.assertNotIn(FILE, b)

    @unittest.skipUnless(os.path.exists(os.path.join(ISLAND_AUTO, "manifest.json")) and
                         os.path.exists(os.path.join(REF, "manifest.json")), "build/t7a_auto missing")
    def test_auto_adds_exactly_the_file_and_it_is_inside_the_ground(self):
        f, a = self.manifest(ISLAND_AUTO), self.manifest(REF)
        self.assertEqual(f[FILE]["step"], "maps")
        self.assertEqual(sorted(p for p in f if p not in a or a[p]["sha1"] != f[p]["sha1"]), [FILE])
        import terrain_gen
        H = terrain_gen.heightfield(1, 5, 1, 0.0, os.path.join(ISLAND_AUTO, "work", "heightmap", "heightmap.npy"), "-200,800")
        boxes = to.read(open(os.path.join(ISLAND_AUTO, "out", *FILE.split("/")), "rb").read())
        self.assertGreater(len(boxes), 2944)
        mine = boxes[2944:]
        self.assertGreaterEqual(len(mine), 10)
        self.assertEqual(to.check(os.path.join(ISLAND_AUTO, "out", *FILE.split("/")), H), [])
        for b in mine:
            self.assertFalse(b["rotated"])
            self.assertIsNotNone(to.clearance(H, b))                      # all inside the island's extent
            self.assertGreaterEqual(to.clearance(H, b), to.MARGIN_MIN)
            self.assertGreaterEqual(b["centre"][1] - b["half"][1], -1e-6)   # nothing below y = 0


if __name__ == "__main__":
    unittest.main()
