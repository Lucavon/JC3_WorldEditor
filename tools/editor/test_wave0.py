"""Offline tests for the wave 0 modules: detail resolver (F7), naming (F9), per-project install records (F9), leak lint
helpers (F3). From workspace/:  python -m unittest tools.editor.test_wave0   (or python tools/editor/test_wave0.py)

No game, no real dropzone: installs go to a temp folder.
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import detail  # noqa: E402
import dropzone  # noqa: E402
import jc3proj  # noqa: E402
import naming  # noqa: E402
from steps.context import sha1  # noqa: E402


class FakeFrame:
    def __init__(self, x, z, yaw=0.0):
        self.pos = (x, 0.0, z)
        self.yaw = yaw

    def point(self, p):
        import math
        a = math.radians(self.yaw)
        c, s = math.cos(a), math.sin(a)
        return [self.pos[0] + p[0] * c + p[2] * s, p[1], self.pos[2] - p[0] * s + p[2] * c]


LAYER = {"id": "lyr_1", "kind": "island", "terrain": {"passes": [{"lods": [9], "grid": 24}, {"lods": [10, 11, 12], "grid": 16}]}}


def zone(layer, name, x, z, **props):
    return {"layer": layer, "id": "ent_" + name, "kind": "detail_zone", "name": name, "world": FakeFrame(x, z), "props": props}


class DetailTests(unittest.TestCase):
    def test_standard_is_todays_island(self):
        d = detail.Detail({}, LAYER, [])
        self.assertEqual(d.base["terrain.grid_lod9"], 24)
        self.assertEqual(d.base["terrain.grid_lod12"], 16)
        self.assertEqual(d.base["terrain.fine"], "off")
        self.assertEqual((d.base["navmesh.step"], d.base["navmesh.max_slope"]), (8, 45.0))
        self.assertEqual(d.patch("terrain.grid_lod9", 0, 0, 512), 24)

    def test_order_project_layer_zone(self):
        layer = dict(LAYER, terrain={}, detail="high")
        d = detail.Detail({"detail": "draft"}, layer, [])
        self.assertEqual(d.base["terrain.fine"], "roads")                  # layer beats project
        d = detail.Detail({"detail": {"preset": "draft", "dials": {"navmesh.step": 8}}}, dict(LAYER, terrain={}), [])
        self.assertEqual((d.base["terrain.grid_lod9"], d.base["navmesh.step"]), (16, 8))   # single dial beats the preset
        d = detail.Detail({"detail": "draft"}, LAYER, [])                  # explicit terrain.passes beat the project preset
        self.assertEqual(d.base["terrain.grid_lod9"], 24)
        self.assertEqual(d.base["navmesh.step"], 16)

    def test_zone_priority_and_size(self):
        big = zone(LAYER, "big", 0, 0, shape="circle", radius=2000, preset="draft")
        small = zone(LAYER, "small", 0, 0, shape="circle", radius=500, dials={"terrain.grid_lod9": 20})
        d = detail.Detail({}, LAYER, [big, small])
        self.assertEqual(d.at("terrain.grid_lod9", 0, 0), 20)              # smaller zone wins at equal priority
        self.assertEqual(d.at("terrain.grid_lod9", 1500, 0), 16)
        self.assertEqual(d.at("terrain.grid_lod9", 3000, 0), 24)
        big["props"]["priority"] = 5
        d = detail.Detail({}, LAYER, [big, small])
        self.assertEqual(d.at("terrain.grid_lod9", 0, 0), 16)              # higher priority wins

    def test_patch_takes_the_finest_value(self):
        z = zone(LAYER, "z", 256, 256, shape="box", size=[512, 512], preset="draft")
        d = detail.Detail({}, LAYER, [z])
        self.assertEqual(d.patch("terrain.grid_lod9", 0, 0, 512), 16)      # fully inside the zone
        self.assertEqual(d.patch("terrain.grid_lod9", 512, 0, 512), 24)    # the zone only touches the border: base is finer
        self.assertEqual(d.patch("navmesh.step", 0, 0, 512), 16)
        z2 = zone(LAYER, "z2", 300, 300, shape="circle", radius=20, dials={"terrain.grid_lod9": 12})
        d = detail.Detail({}, LAYER, [z2])
        self.assertEqual(d.patch("terrain.grid_lod9", 0, 0, 512), 24)      # a tiny zone in a big patch never coarsens it

    def test_guards(self):
        with self.assertRaises(detail.DetailError):
            detail.guard("terrain.grid_lod9", 48)                          # texel spacing floor
        with self.assertRaises(detail.DetailError):
            detail.guard("navmesh.step", 4)                                # 25k faces
        with self.assertRaises(detail.DetailError):
            detail.guard("nope", 1)
        with self.assertRaises(detail.DetailError):
            detail.expand("ludicrous")
        with self.assertRaises(detail.DetailError):
            detail.Detail({}, LAYER, [zone(LAYER, "bad", 0, 0, shape="circle", radius=10, dials={"terrain.grid_lod9": 99})])

    def test_polygon_and_blend(self):
        z = zone(LAYER, "p", 0, 0, shape="polygon", points=[[0, 0, 0], [1000, 0, 0], [1000, 0, 1000], [0, 0, 1000]],
                 dials={"terrain.grid_lod9": 16}, blend=100)
        d = detail.Detail({}, LAYER, [z])
        self.assertEqual(d.at("terrain.grid_lod9", 500, 500), 16)
        self.assertEqual(d.at("terrain.grid_lod9", 1500, 500), 24)
        self.assertAlmostEqual(d.blended("terrain.grid_lod9", 50, 500), 20.0)   # halfway through the 100 m blend
        self.assertEqual(d.blended("terrain.grid_lod9", 500, 500), 16)

    def test_entity_override(self):
        d = detail.Detail({}, LAYER, [zone(LAYER, "z", 0, 0, shape="circle", radius=100, preset="draft")])
        f = {"kind": "light", "name": "l", "world": FakeFrame(0, 0), "props": {"detail": {"navmesh.step": 8}}}
        self.assertEqual(d.entity_value("navmesh.step", f), 8)
        f["props"] = {}
        self.assertEqual(d.entity_value("navmesh.step", f), 16)

    def test_schema_has_the_kind(self):
        self.assertIn("detail_zone", jc3proj.load_schema()["kinds"])


class TerrainLimitsTests(unittest.TestCase):
    """schema/vanilla_src/terrain.json is a hand-kept copy of generator constants: it must not drift from them."""
    def test_limits_match_terrain_gen(self):
        sys.path.insert(0, os.path.join(HERE, "..", "re"))
        import terrain_gen
        L = detail.LIMITS
        self.assertEqual(L["lod9_atlas_rows_max"], terrain_gen.LIMIT_ATLAS_H)
        self.assertEqual(L["lod9_atlas_texels_max"], terrain_gen.LIMIT_TEXELS)
        self.assertEqual(L["lod9_cull_buckets_max"], terrain_gen.LIMIT_BUCKETS)
        self.assertEqual(L["lod9_texel_spacing_min_m"], terrain_gen.MIN_TEXEL_SPACING)
        self.assertEqual(L["lod9_uniform_tile_texels"], terrain_gen.TILE)
        self.assertEqual(L["lod9_atlas_width"], terrain_gen.ATLAS_W)

    def test_derived_ranges(self):
        r = detail.derive(detail.load_limits())
        self.assertEqual(r["lod9_grid_max"], 24)                  # 512 / (16 * 1.33) = 24.06; atlas allows 27
        self.assertEqual(r["navmesh_steps"], [8, 16])             # step 4: 32,768 faces > 25,000
        looser = dict(detail.LIMITS, navmesh_faces_per_tile_max=40000, lod9_texel_spacing_min_m=1.0)
        r2 = detail.derive(looser)
        self.assertEqual(r2["navmesh_steps"], [4, 8, 16])
        self.assertEqual(r2["lod9_grid_max"], 27)                 # now the atlas (756 quads) is the tighter bound


class NamingTests(unittest.TestCase):
    def proj(self, name, layers=1, **meta):
        class P:
            pass
        p = P()
        p.meta = dict({"name": name}, **meta)
        p.layers = [{"id": "lyr_%d" % i, "kind": "island", "name": "layer %d" % i} for i in range(layers)]
        return p

    def test_legacy_unchanged(self):
        p = self.proj("hm_island")
        n = naming.Names(p, p.layers[0])
        self.assertTrue(n.legacy)
        self.assertEqual(n.folder, "locations/world_locations/jc3mod_island/")
        self.assertEqual((n.landmark_tag(), n.qualify("jc3mod_rail"), n.global_location("global/jc3mod_regions")),
                         ("v1", "jc3mod_rail", "global/jc3mod_regions"))
        self.assertEqual(n.tag({"id": "ent_1"}, "road 0", legacy="old tag"), "old tag")

    def test_namespaced(self):
        p = self.proj("Isle B")
        n = naming.Names(p, p.layers[0])
        self.assertEqual(n.folder, "locations/world_locations/jc3mod_isle_b/")
        self.assertEqual((n.landmark_tag(), n.qualify("church_landmark")), ("isle_b", "isle_b_church_landmark"))
        self.assertEqual(n.tag({"id": "ent_9"}, "road 0"), "isle_b/ent_9/road 0")
        p.layers[0]["locations"] = {"folder": "locations/world_locations/mine/"}
        self.assertEqual(naming.Names(p, p.layers[0]).folder, "locations/world_locations/mine/")

    def test_two_layers_get_their_own_namespace(self):
        p = self.proj("big", layers=2)
        a, b = (naming.Names(p, l) for l in p.layers)
        self.assertNotEqual(a.folder, b.folder)
        self.assertEqual(a.folder, "locations/world_locations/jc3mod_big/")


def fake_build(root, project, files):
    """A finished build dir: manifest.json + out/<files>."""
    os.makedirs(os.path.join(root, "out"), exist_ok=True)
    man = {"schema": 1, "project": project, "origin": [0, 0], "checks": "passed", "files": {}}
    for rel, content in files.items():
        p = os.path.join(root, "out", rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(content)
        man["files"][rel] = {"sha1": sha1(p), "size": len(content), "step": "x"}
    json.dump(man, open(os.path.join(root, "manifest.json"), "w"))
    return root


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dz = os.path.join(self.tmp.name, "dropzone")
        os.makedirs(self.dz)

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, name, project, files):
        return fake_build(os.path.join(self.tmp.name, name), project, files)

    def test_two_projects_side_by_side_and_conflict(self):
        a = self.build("a", "island_a", {"locations/a/x.nl": b"A1", "global/shared.bin": b"S"})
        b = self.build("b", "island_b", {"locations/b/y.nl": b"B1"})
        c = self.build("c", "island_c", {"locations/c/z.nl": b"C1", "global/shared.bin": b"S2"})
        dropzone.install(a, self.dz)
        dropzone.install(b, self.dz)
        self.assertEqual(sorted(dropzone.Target(self.dz).load()), ["island_a", "island_b"])
        before = {r: sha1(os.path.join(self.dz, r)) for r in ("locations/a/x.nl", "global/shared.bin", "locations/b/y.nl")}
        with self.assertRaises(SystemExit) as cm:                           # c wants a file a owns
            dropzone.install(c, self.dz)
        self.assertIn("island_a owns 1", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.dz, "locations/c/z.nl")))     # nothing of c was copied
        self.assertEqual(before, {r: sha1(os.path.join(self.dz, r)) for r in before})   # a and b untouched
        self.assertNotIn("island_c", dropzone.Target(self.dz).load())

    def test_reinstall_deletes_own_files_only(self):
        a1 = self.build("a1", "island_a", {"l/a/1.nl": b"1", "l/a/2.nl": b"2"})
        b = self.build("b", "island_b", {"l/b/1.nl": b"b"})
        a2 = self.build("a2", "island_a", {"l/a/1.nl": b"1x"})
        dropzone.install(a1, self.dz)
        dropzone.install(b, self.dz)
        dropzone.install(a2, self.dz)
        self.assertFalse(os.path.exists(os.path.join(self.dz, "l/a/2.nl")))
        self.assertTrue(os.path.exists(os.path.join(self.dz, "l/b/1.nl")))
        self.assertEqual(open(os.path.join(self.dz, "l/a/1.nl"), "rb").read(), b"1x")

    def test_uninstall(self):
        a = self.build("a", "island_a", {"l/a/1.nl": b"1"})
        b = self.build("b", "island_b", {"l/b/1.nl": b"b"})
        dropzone.install(a, self.dz)
        dropzone.install(b, self.dz)
        dropzone.uninstall("island_a", self.dz)
        self.assertFalse(os.path.exists(os.path.join(self.dz, "l/a/1.nl")))
        self.assertTrue(os.path.exists(os.path.join(self.dz, "l/b/1.nl")))
        self.assertEqual(sorted(dropzone.Target(self.dz).load()), ["island_b"])

    def test_hand_changes_need_force(self):
        a1 = self.build("a1", "island_a", {"l/a/1.nl": b"1"})
        a2 = self.build("a2", "island_a", {"l/a/1.nl": b"2"})
        dropzone.install(a1, self.dz)
        open(os.path.join(self.dz, "l/a/1.nl"), "wb").write(b"edited")
        with self.assertRaises(SystemExit):
            dropzone.install(a2, self.dz)
        dropzone.install(a2, self.dz, force=True)
        self.assertEqual(open(os.path.join(self.dz, "l/a/1.nl"), "rb").read(), b"2")

    def test_adopt_refuses_foreign_files(self):
        a = self.build("a", "island_a", {"g/s.bin": b"1"})
        dropzone.install(a, self.dz)
        b = self.build("b", "island_b", {"g/s.bin": b"1"})
        with self.assertRaises(SystemExit):
            dropzone.adopt(b, self.dz)


class LegacyRecordTests(unittest.TestCase):
    """build/dropzone_manifest.json (the single record before F9) is the record of the project it names."""
    def test_legacy_record_is_read_and_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            dz, rec, legacy, bak = (os.path.join(tmp, n) for n in ("dropzone", "records", "dropzone_manifest.json", "backups"))
            os.makedirs(dz)
            old = fake_build(os.path.join(tmp, "b1"), "hm_island", {"l/1.nl": b"1", "l/2.nl": b"2"})
            new = fake_build(os.path.join(tmp, "b2"), "hm_island", {"l/1.nl": b"1x"})
            # BACKUPS too: dz counts as the real dropzone here, so its backups would land in build/dropzone_backup_install
            saved = (dropzone.DROPZONE, dropzone.RECORDS, dropzone.LEGACY_RECORD, dropzone.BACKUPS, dropzone.game_running)
            dropzone.DROPZONE, dropzone.RECORDS, dropzone.LEGACY_RECORD, dropzone.BACKUPS, dropzone.game_running = \
                dz, rec, legacy, bak, lambda: False
            try:
                dropzone.install(old, dz)
                os.replace(os.path.join(rec, "hm_island.json"), legacy)           # the pre-F9 layout: one record file
                self.assertEqual(list(dropzone.Target().load()), ["hm_island"])
                dropzone.install(new, dz)                                        # deletes l/2.nl through the legacy record
                self.assertFalse(os.path.exists(os.path.join(dz, "l/2.nl")))
                self.assertFalse(os.path.exists(legacy))
                self.assertTrue(os.path.exists(legacy + ".migrated"))
                self.assertTrue(os.path.exists(os.path.join(rec, "hm_island.json")))
            finally:
                dropzone.DROPZONE, dropzone.RECORDS, dropzone.LEGACY_RECORD, dropzone.BACKUPS, dropzone.game_running = saved


class LeakCheckTests(unittest.TestCase):
    def test_compare_reports_only_equal_properties(self):
        import leak_check
        sys.path.insert(0, os.path.join(HERE, "..", "re"))
        import rtpc
        t = rtpc.Node(1, [(10, 1, b"\x01\0\0\0"), (11, 2, b"\0\0\x80\x3f"), (12, 14, b"\0\0\0\0")])
        w = rtpc.Node(2, [(10, 1, b"\x01\0\0\0"), (11, 2, b"\0\0\0\x40"), (12, 14, b"\0\0\0\0")])
        self.assertEqual([h for h, _, _ in leak_check.compare(w, t)], [10])      # 11 differs, empty events never count

    def test_constants_files_are_valid(self):
        for f in os.listdir(leak_check_dir()):
            if f.endswith(".json"):
                d = json.load(open(os.path.join(leak_check_dir(), f), encoding="utf-8"))
                for t in ("exposed", "derived", "constants", "hardcoded"):
                    self.assertIsInstance(d.get(t, {}), dict, f)
                    for k, v in d.get(t, {}).items():
                        self.assertTrue(v, "%s %s %s: a reason is required" % (f, t, k))


def leak_check_dir():
    return os.path.join(HERE, "schema", "constants")


if __name__ == "__main__":
    unittest.main()
