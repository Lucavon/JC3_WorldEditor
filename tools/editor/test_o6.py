"""Offline tests for O6a-c (distant lights, clip, LOD factor).
From workspace/:  python -m unittest tools.editor.test_o6

Needs build/assets.db and build/o6/raw/global/all_lightobjects.light_infoc (o6_extract.py); no game, no dropzone. The island
checks use build/w3-lights (default `off`, must equal build/verify_gb4) and build/o6/island_auto (lights.distant: auto) when
they exist; build them first (the WP report lists the commands).
"""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import detail  # noqa: E402
import jc3proj  # noqa: E402
import distant_lights as dl  # noqa: E402
import location_clone as lc  # noqa: E402
import objects_place as op  # noqa: E402
import o6_lightinfo as li  # noqa: E402
import rtpc  # noqa: E402
import statics_place as sp  # noqa: E402

RAW = os.path.join(WS, "build", "o6", "raw", "global", "all_lightobjects.light_infoc")
ISLAND_OFF = os.path.join(WS, "build", "w3-lights")
ISLAND_AUTO = os.path.join(WS, "build", "o6", "island_auto")
LIST = "global/all_lightobjects.light_infoc"
ARCH = "models/jc_environments/structures/classical/ancient_ruins/ancient_ruins_buildings/ancient_ruins_buildings_archway_01.lod"


def light(name, pos, oid, lod=1, spot=0, diffuse=(1.0, 0.57, 0.15), mult=0.8, radius=10.0):
    return {"name": name, "src": "t.nl:t.blo", "pos": pos, "oid": oid, "lod": lod, "spot": spot, "diffuse": diffuse,
            "mult": mult, "radius": radius}


class Entries(unittest.TestCase):
    """Entry rules and the writer's guards (pure, no files)."""

    def test_entry_rules(self):
        e = dl.entry(light("a", (-10139.0, 1766.46, 5970.44), (123456789, 4242)), li.object_key(123456789, 4242))
        self.assertEqual(e["Diffuse"], bytes([min(255, int(c * 0.8 * 255 / 8)) for c in (1.0, 0.57, 0.15)]))
        self.assertEqual((e["Radius"], e["HasDistantLod"], e["Ordinal"]), (10, 1, 0))
        self.assertEqual(e["CellIndex"], int((5970.44 + 16384) // 4096) * 8 + int((-10139.0 + 16384) // 4096))
        id0, id1 = 0xABCD1234, 0x1F2E
        self.assertEqual(li.object_key(id0, id1), (0x1234 << 48) | (0xABCD << 32) | (0x1F2E << 16))

    def test_out_of_range_is_skipped_with_a_problem(self):
        adds, pr = dl.plan(set(), [light("far", (16500.0, 10.0, 0.0), (1, 1)), light("near", (0.0, 10.0, 0.0), (2, 2)),
                                   light("deep", (0.0, -17000.0, 0.0), (3, 3))])
        self.assertEqual([L["name"] for L, _ in adds], ["near"])
        self.assertEqual(len(pr), 2)
        self.assertTrue(all(p["severity"] == "warning" and "16,383" in p["msg"] for p in pr))
        self.assertEqual(pr[0]["pos"], [16500.0, 0.0])

    def test_key_collision_is_rerolled(self):
        k = li.object_key(77, 88)
        adds, pr = dl.plan({k}, [light("clone", (0.0, 1.0, 0.0), (77, 88)), light("same", (5.0, 1.0, 0.0), (77, 88))])
        keys = [e["ObjectID"] for _, e in adds]
        self.assertEqual(len(set(keys)), 2)
        self.assertNotIn(k, keys)
        self.assertEqual(keys[0], k + (1 << 16))
        self.assertEqual(keys[1], k + (2 << 16))
        self.assertEqual(len(pr), 2)
        self.assertTrue(all(0 <= x < 1 << 64 and x & 0xFFFF == 0 for x in keys))

    def test_same_light_twice_is_one_entry(self):
        a = light("a", (1.0, 2.0, 3.0), (5, 6))
        adds, pr = dl.plan(set(), [a, dict(a, src="u.blo")])
        self.assertEqual((len(adds), pr), (1, []))

    def test_missing_data_is_a_problem(self):
        adds, pr = dl.plan(set(), [light("x", None, (1, 2))])
        self.assertEqual((adds, len(pr)), ([], 1))

    def test_modes(self):
        with self.assertRaises(ValueError):
            dl.collect([], "everything")


@unittest.skipUnless(os.path.exists(RAW), "needs build/o6/raw (o6_extract.py)")
class Writer(unittest.TestCase):
    """build() on blos written by objects_place: a point light, a spot light, a light outside the grid."""

    @classmethod
    def setUpClass(cls):
        from asset_closure import Store
        cls.st = Store(op.DB)
        cls.tmp = tempfile.mkdtemp(prefix="o6_")
        root = rtpc.Node(op.H("t"))
        for i, ob in enumerate(({"distant": True}, {"distant": True, "spot": True}, {}, {"distant": "on"}, {"distant": "off"})):
            n, _ = op.make_light(cls.st, dict(ob))
            n.set(op.WORLD, op.light_world([100.0 * i, 50.0, 200.0], dict(op.LIGHT_DEFAULTS, **ob)).astype("<f4").tobytes())
            op.relink([n], "t %d light" % i)
            n.name = op.H("t obj %d" % i)
            root.children.append(n)
        cls.blo = os.path.join(cls.tmp, "t.blo")
        open(cls.blo, "wb").write(rtpc.build(root))
        cls.out = os.path.join(cls.tmp, "o.light_infoc")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_make_light_flag(self):
        flag = lambda ob: struct.unpack("<i", op.make_light(self.st, ob)[0].get(op.H("has_distant_lod")))[0]    # noqa: E731
        self.assertEqual([flag({}), flag({"distant": True}), flag({"distant": "on"}), flag({"distant": False}),
                          flag({"distant": "off"}), flag({"distant": "auto"})], [0, 1, 1, 0, 0, 0])

    def test_auto_takes_the_marked_lights_all_takes_every_light(self):
        a = dl.collect([self.blo], "auto")
        self.assertEqual(len(a), 3)                        # distant true, true (spot), "on"
        self.assertEqual(len(dl.collect([self.blo], "all")), 5)

    def test_written_list_is_vanilla_plus_entries_and_reencodes_identically(self):
        rep = dl.build(self.out, [self.blo], "auto", vanilla=RAW, report=os.path.join(self.tmp, "r.json"))
        self.assertEqual((rep["vanilla"], len(rep["entries"]), rep["total"]), (58619, 3, 58622))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "r.json")))
        v = li.load(RAW)
        w = li.load(self.out)
        self.assertEqual(len(w["id"]), 58622)
        for k in ("pos", "rgb", "radius", "lod", "id", "ord", "cell"):                # vanilla part untouched, in place
            self.assertTrue((w[k][:58619] == v[k]).all(), k)
        self.assertEqual(sorted(int(x) for x in w["id"][58619:]), sorted(int(e["id"], 16) for e in rep["entries"]))
        self.assertEqual(len(set(int(x) for x in w["id"])), 58622)                    # keys unique
        # decode -> encode of our file is byte-identical
        import avadf
        adf = avadf.load(self.out)
        lib = adf.type_library()
        val = avadf.decode_instance(adf, adf.instances[0], lib)
        avadf.encode_instances(adf, [val], lib)
        tmp2 = os.path.join(self.tmp, "again.light_infoc")
        adf.save(tmp2)
        self.assertEqual(open(tmp2, "rb").read(), open(self.out, "rb").read())

    def test_no_selection_writes_nothing(self):
        out = os.path.join(self.tmp, "none.light_infoc")
        rep = dl.build(out, [self.blo], "auto", vanilla=RAW, selected=[])
        self.assertFalse(os.path.exists(out))
        self.assertEqual(rep["entries"], [])

    def test_selftest_rules_on_vanilla(self):
        if not os.path.isdir(os.path.join(WS, "build", "lights")):
            self.skipTest("build/lights missing")
        self.assertTrue(li.selftest(RAW))


class StepResolvers(unittest.TestCase):
    """steps/distant_lights.py: light_flag, apply_object_dials, mode."""

    @classmethod
    def setUpClass(cls):
        from steps import distant_lights as step
        cls.step = step

    def b(self, mode="off", zones=(), project=None):
        layer = {"id": "l", "terrain": {}}
        if mode:
            layer["lights"] = {"distant": mode}
        for z in zones:
            z["layer"] = layer
        d = detail.Detail(project or {}, layer, list(zones))
        return type("B", (), {"layer": layer, "detail": d})()

    def ent(self, kind="light", x=0.0, z=0.0, **props):
        frame = type("F", (), {"pos": (x, 0.0, z)})()
        return {"id": "e1", "name": "n", "kind": kind, "props": props, "world": frame, "layer": None}

    def test_layer_off_leaves_default_lights_alone(self):
        self.assertIsNone(self.step.light_flag(self.b("off"), self.ent()))
        self.assertIsNone(self.step.light_flag(self.b(None), self.ent()))

    def test_auto_point_yes_spot_no(self):
        for m in ("auto", "all"):
            self.assertTrue(self.step.light_flag(self.b(m), self.ent()))
            self.assertIsNone(self.step.light_flag(self.b(m), self.ent(spot=True)))

    def test_own_setting_wins(self):
        self.assertTrue(self.step.light_flag(self.b("off"), self.ent(distant="on")))
        self.assertTrue(self.step.light_flag(self.b("auto"), self.ent(distant="on", spot=True)))
        self.assertIsNone(self.step.light_flag(self.b("auto"), self.ent(distant="off")))

    def test_zone_dial(self):
        z = {"layer": None, "id": "z", "kind": "detail_zone", "name": "z", "world": type("F", (), {"pos": (0, 0, 0)})(),
             "props": {"shape": "circle", "radius": 100, "dials": {"light.distant": "off", "object.clip": "off",
                                                                    "object.lod_factor": 2.0}}}
        zone = type("W", (), {})()
        zone.pos = (0.0, 0.0, 0.0)
        zone.point = lambda q: q
        z["world"] = zone
        b = self.b("auto", [z])
        self.assertIsNone(self.step.light_flag(b, self.ent(x=10)))                  # in the zone: off
        self.assertTrue(self.step.light_flag(b, self.ent(x=1000)))                  # outside: auto
        self.assertTrue(self.step.light_flag(b, self.ent(x=10, distant="on")))      # own setting beats the zone
        o = {}
        self.step.apply_object_dials(b, self.ent("prop", x=10), o)
        self.assertEqual(o, {"clip": False, "lod_factor": 2.0})
        o = {}
        self.step.apply_object_dials(b, self.ent("prop", x=1000), o)
        self.assertEqual(o, {})                                                      # default dials add nothing
        o = {"clip": True, "lod_factor": 3.0}
        self.step.apply_object_dials(b, self.ent("prop", x=10), o)
        self.assertEqual(o, {"clip": True, "lod_factor": 3.0})                       # an entity's own values stay

    def test_entity_detail_override(self):
        b = self.b("auto")
        e = self.ent("static", detail={"object.clip": "off"})
        o = {}
        self.step.apply_object_dials(b, e, o)
        self.assertEqual(o, {"clip": False})
        with self.assertRaises(detail.DetailError):
            self.step.apply_object_dials(b, self.ent("static", detail={"object.clip": "maybe"}), {})

    def test_bad_mode(self):
        from steps.context import StepError
        with self.assertRaises(StepError):
            self.step.mode(self.b("sometimes"))

    def test_object_dial_defaults_are_neutral_in_every_preset(self):
        for name, p in detail.PRESETS.items():
            self.assertEqual((p["light.distant"], p["object.clip"], p["object.lod_factor"]), ("auto", "default", 0.0), name)


class Schema(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = jc3proj.load_schema()

    def prop(self, kind, name):
        return next(p for p in self.s["kinds"][kind]["props"] if p["name"] == name)

    def test_kind_props(self):
        d = self.prop("light", "distant")
        self.assertEqual((d["type"], d["default"], [o["value"] for o in d["options"]]), ("enum", "auto", ["auto", "on", "off"]))
        self.assertEqual(self.prop("prop", "lod_factor")["type"], "float")
        self.assertEqual(self.prop("static", "lod_factor")["min"], op.LOD_FACTOR_RANGE[0])
        c = self.prop("static", "clip")
        self.assertEqual((c["type"], c["default"]), ("bool", True))

    def test_layer_key(self):
        p = next(p for p in self.s["layer_kinds"]["island"]["props"] if p["name"] == "lights.distant")
        self.assertEqual((p["default"], [o["value"] for o in p["options"]]), ("off", ["off", "auto", "all"]))

    def test_new_projects_get_auto(self):
        src = open(os.path.join(HERE, "new_project.py"), encoding="utf-8").read()
        self.assertIn('"lights": {"distant": "auto"}', src)

    def test_sync_rule_is_world_lights_when_the_dll_answers(self):
        # O6d: `world lights` when the running DLL answers `world lights status`, else restart; a removed list reloads after
        # finish-live (vanilla's copy back first)
        import hashlib
        import shutil
        import sync_plan

        def build(d, files):
            shutil.rmtree(d, ignore_errors=True)
            man = {"schema": 1, "project": "t", "checks": "passed", "files": {}}
            for rel, data in files.items():
                p = os.path.join(d, "out", *rel.split("/"))
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "wb").write(data)
                man["files"][rel] = {"sha1": hashlib.sha1(data).hexdigest(), "size": len(data), "step": "distant_lights"}
            json.dump(man, open(os.path.join(d, "manifest.json"), "w"))
            return d

        base = tempfile.mkdtemp(prefix="o6d_")
        a = build(os.path.join(base, "a"), {"objects.json": b"{}"})
        b = build(os.path.join(base, "b"), {"objects.json": b"{}", LIST: b"one"})
        c = build(os.path.join(base, "c"), {"objects.json": b"{}", LIST: b"two"})
        asked = []
        old = sync_plan.DLL_PROBE
        try:
            sync_plan.DLL_PROBE = lambda cmd: asked.append(cmd) or False
            doc = sync_plan.plan(a, b)
            self.assertEqual([r["path"] for r in doc["restart"]], [LIST])
            self.assertIn("world lights", doc["restart"][0]["reason"])
            self.assertEqual((doc["commands"], asked), ([], ["lights"]))
            sync_plan.DLL_PROBE = lambda cmd: True
            for new in (b, c):
                doc = sync_plan.plan(a if new is b else b, new)
                self.assertEqual(([(x["cmd"], x["phase"]) for x in doc["commands"]], doc["restart"]),
                                 ([("world lights", "reload")], []))
            doc = sync_plan.plan(c, a)
            self.assertEqual(([(x["cmd"], x["phase"]) for x in doc["commands"]], doc["deferred"]),
                             ([("world lights", "after_finish")], [LIST]))
        finally:
            sync_plan.DLL_PROBE = old
            shutil.rmtree(base, ignore_errors=True)

    def test_frozen_island_has_no_lights_key(self):
        p = os.path.join(WS, "projects", "hm_island.jc3proj", "layers", "island", "layer.json")
        self.assertNotIn("lights", json.load(open(p, encoding="utf-8")))


class LodFactor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from asset_closure import Store
        cls.st = Store(op.DB)

    def test_variant_is_the_source_but_the_last_line(self):
        gen, box = {}, {}
        src = ARCH
        orig = self.st.read(src)[2].decode("latin-1").splitlines()
        self.assertEqual(float(orig[-1]), 1.0 if orig[-1] == "1.0" else float(orig[-1]))
        f = 2.5 if float(orig[-1]) != 2.5 else 3.5
        path = op.lod_variant(self.st, src, f, gen, box)
        self.assertTrue(path.endswith("_lf%s.lod" % ("%g" % f).replace(".", "p")))
        new = gen[path].decode("latin-1").splitlines()
        self.assertEqual(new[:-1], orig[:-1])
        self.assertEqual(float(new[-1]), f)
        self.assertTrue(gen[path].endswith(b"\r\n"))
        lo, hi = box[path]
        mlo, mhi = op.model_box(self.st, src)
        self.assertTrue((lo == mlo).all() and (hi == mhi).all())

    def test_same_factor_is_no_copy(self):
        gen = {}
        cur = float(self.st.read(ARCH)[2].decode("latin-1").splitlines()[-1])
        self.assertEqual(op.lod_variant(self.st, ARCH, cur, gen), ARCH)
        self.assertEqual(gen, {})

    def test_range_guard(self):
        for bad in (0, -1):     # UF-1: 0.01 and 100 pass with the editor's warning
            with self.assertRaises(SystemExit):
                op.lod_factor_text(["x.rbm", "-", "2.0"], bad)

    def test_new_model_takes_the_factor(self):
        gen, box = {}, {}
        path = op.new_model(self.st, ARCH, "models/jc3mod/t/arch", 1.0, gen, box, 4.0)
        self.assertEqual(float(gen[path].decode("latin-1").splitlines()[-1]), 4.0)
        gen2 = {}
        p2 = op.new_model(self.st, ARCH, "models/jc3mod/t/arch", 1.0, gen2, {})
        self.assertEqual(gen2[p2].decode("latin-1").splitlines()[:-1], gen[path].decode("latin-1").splitlines()[:-1])


class StaticsClip(unittest.TestCase):
    """statics_place: MDIC flags bit 1 per `clip`, and the lod_factor copy in the bundle after its meshes."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="o6s_")
        objs = [{"asset": ARCH, "pos": [0.0, 100.0, 0.0], "collision": "none"},
                {"asset": ARCH, "pos": [30.0, 100.0, 0.0], "collision": "none", "clip": False},
                {"asset": ARCH, "pos": [60.0, 100.0, 0.0], "collision": "none", "clip": True, "lod_factor": 3.5}]
        spec = {"name": "t_statics", "folder": "locations/world_locations/jc3mod_t/", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                "objects": objs}
        cls.spec = os.path.join(cls.tmp, "s.json")
        json.dump(spec, open(cls.spec, "w"))
        cls.out = os.path.join(cls.tmp, "out")
        sp.build(cls.spec, cls.out)
        cls.loc = os.path.join(cls.out, "locations", "world_locations", "jc3mod_t", "t_statics")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def mdic(self):
        from asset_bundles import sarc_entries
        d = open(self.loc + ".fl", "rb").read()
        ents = sarc_entries(d)
        names = [n for n, _, _ in ents]
        m = next((o, s) for n, o, s in ents if n.endswith(".fl.mdic"))
        return lc.mdic_parse(d[m[0]:m[0] + m[1]]), names

    def test_flags(self):
        m, _ = self.mdic()
        self.assertEqual([int(x) for x in m["flags"]], [3, 1, 3])

    def test_lod_copy_is_listed_after_its_meshes_and_used_by_the_instance(self):
        m, names = self.mdic()
        v = [n for n in names if n.endswith("_lf3p5.lod")]
        self.assertEqual(len(v), 1)
        i = names.index(v[0])
        self.assertTrue(all(names.index(n) < i for n in names if n.endswith(".rbm")))
        self.assertEqual(names.count(ARCH), 1)                 # the original model stays for the other two instances
        self.assertEqual(len(m["names"]), 2)
        self.assertEqual(m["names"][int(m["idx"][2])], v[0])
        self.assertEqual(m["names"][int(m["idx"][0])], ARCH)


class PropBuild(unittest.TestCase):
    """objects_place.build: a prop with lod_factor + clip off, and a light with distant on, in one location."""

    BENCH = "models/jc_environments/structures/rural/elements/parkprops/rural_parkprops_bench_01.lod"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="o6p_")
        spec = {"name": "t_props", "folder": "locations/world_locations/jc3mod_t/", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                "objects": [{"asset": cls.BENCH, "pos": [0.0, 50.0, 0.0], "lod_factor": 5.0, "clip": False},
                            {"asset": cls.BENCH, "pos": [5.0, 50.0, 0.0]},
                            {"kind": "light", "pos": [0.0, 52.0, 0.0], "distant": True},
                            {"kind": "light", "pos": [3.0, 52.0, 0.0]}]}
        cls.spec = os.path.join(cls.tmp, "o.json")
        json.dump(spec, open(cls.spec, "w"))
        cls.out = os.path.join(cls.tmp, "out")
        op.build(cls.spec, cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_bundle_and_blo(self):
        from asset_bundles import sarc_entries
        d = open(os.path.join(self.out, "locations", "world_locations", "jc3mod_t", "t_props.nl"), "rb").read()
        ents = sarc_entries(d)
        names = [n for n, _, _ in ents]
        lf = [n for n in names if n.endswith("_lf5.lod")]
        self.assertEqual(len(lf), 1)
        self.assertTrue(all(names.index(n) < names.index(lf[0]) for n in names if n.endswith(".rbm")))
        self.assertIn(self.BENCH, names)                                        # the plain bench keeps the original model
        o, sz = next((o, s) for n, o, s in ents if n.endswith(".blo"))
        root = rtpc.parse(d[o:o + sz])
        rigid = [c for c in root.children if c.get(op.CLASS) == b"CRigidObject"]
        self.assertEqual(len(rigid), 2)
        clip = lambda n: struct.unpack("<i", n.get(0x00544939))[0]            # noqa: E731
        self.assertEqual(sorted(clip(n) for n in rigid), [0, 1])               # clip off on one, the template's 1 on the other
        lights = [c for c in root.children if c.get(op.CLASS) == b"CDynamicLightObject"]
        flags = sorted(struct.unpack("<i", n.get(op.H("has_distant_lod")))[0] for n in lights)
        self.assertEqual(flags, [0, 1])


class IslandBuilds(unittest.TestCase):
    """The frozen island with the default (off) is unchanged; with auto it gains exactly its marked lights."""

    def manifest(self, d):
        return json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))["files"]

    @unittest.skipUnless(os.path.exists(os.path.join(ISLAND_OFF, "manifest.json")) and
                         os.path.exists(os.path.join(WS, "build", "verify_gb4", "manifest.json")), "island builds missing")
    def test_default_off_equals_the_installed_island(self):
        a, b = self.manifest(os.path.join(WS, "build", "verify_gb4")), self.manifest(ISLAND_OFF)
        self.assertEqual(sorted(a), sorted(b))
        self.assertEqual([p for p in a if a[p]["sha1"] != b[p]["sha1"]], [])
        self.assertNotIn(LIST, b)

    @unittest.skipUnless(os.path.exists(os.path.join(ISLAND_AUTO, "manifest.json")) and
                         os.path.exists(os.path.join(ISLAND_OFF, "manifest.json")), "build/o6/island_auto or build/w3-lights missing")
    def test_auto_adds_exactly_the_marked_lights(self):
        f = self.manifest(ISLAND_AUTO)
        self.assertEqual(f[LIST]["step"], "distant_lights")
        # the lights the island's own bundles mark (independent of the step): every has_distant_lod = 1 light
        srcs = []
        for dp, _, fs in os.walk(os.path.join(ISLAND_AUTO, "out", "locations")):
            srcs += [os.path.join(dp, x) for x in fs if x.endswith((".nl", ".fl", ".bl", ".blo"))]
        marked = dl.collect(sorted(srcs), "auto")
        self.assertGreaterEqual(len(marked), 26)           # 24 cloned-building lights + the 2 point lights of the island
        got = li.load(os.path.join(ISLAND_AUTO, "out", *LIST.split("/")))
        van = li.load(RAW)
        self.assertEqual(len(got["id"]), len(van["id"]) + len(marked))
        mine = {int(x) for x in got["id"][len(van["id"]):]}
        self.assertEqual(mine, {li.object_key(*L["oid"]) for L in marked})
        self.assertTrue((got["pos"][:len(van["id"])] == van["pos"]).all())
        # nothing but the light list and the props bundle (the two point lights' flag) differ from the default build
        a = self.manifest(ISLAND_OFF)
        self.assertEqual(sorted(p for p in f if p not in a or a[p]["sha1"] != f[p]["sha1"]),
                         sorted([LIST, "locations/world_locations/jc3mod_island/island_props.nl"]))


if __name__ == "__main__":
    unittest.main()
