"""S3D-F: user prefabs (tools/editor/prefab.py). From workspace/:  python -E -P -m unittest tools.editor.test_pf -v

Offline: no game data. A synthetic project in a temp folder; covers the file (save / validate), placing, derived ids, the builder-side
materialise through jc3proj.Project + flatten, versions / updates / diff, overrides, nesting + cycle, Edit prefab (capture), sharing
(install / export / import), and the rules."""
import contextlib
import copy
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jc3proj as jp  # noqa: E402
import prefab as pf  # noqa: E402

LAYER = "lyr_test00000001"
LAMP = "models/jc_environments/structures/infrastructure/streetlight/streetlight_rural_a.lod"
SIGN = "models/jc_environments/props/sign_a.lod"


def ent(eid, kind, name, parent=LAYER, pos=(0, 0, 0), yaw=0, **props):
    e = {"id": eid, "kind": kind, "name": name, "parent": parent, "pos": list(pos)}
    if yaw:
        e["yaw"] = yaw
    e["props"] = props
    return e


def house_set():
    """A house (building), a group with a lamp and a sign, all in the layer."""
    return [ent("ent_house", "building", "my_house", pos=(100, 0, 200), source="locations/x/y", contents="full"),
            ent("ent_grp", "group", "yard", pos=(110, 0, 205), yaw=90),
            ent("ent_lamp", "prop", "lamp", parent="ent_grp", pos=(2, 0, 0), asset=LAMP, **{"with": "prefab"}),
            ent("ent_sign", "prop", "sign", parent="ent_grp", pos=(0, 0, 3), yaw=20, asset=SIGN)]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pf_test_")
        self.proj = os.path.join(self.tmp, "t.jc3proj")
        os.makedirs(os.path.join(self.proj, "layers", "main"))
        with open(os.path.join(self.proj, "project.json"), "w") as f:
            json.dump({"format": "jc3proj", "schema": 1, "name": "t", "layers": ["main"], "build": {}}, f)
        with open(os.path.join(self.proj, "layers", "main", "layer.json"), "w") as f:
            json.dump({"id": LAYER, "kind": "island", "name": "main", "origin": [0, 0], "enabled": True}, f)
        self.lib = os.path.join(self.tmp, "lib")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def save_house(self, ents=None):
        ents = ents or house_set()
        r = pf.save_selection({LAYER: ents}, ["ent_house", "ent_grp"], "Rural house", self.lib)
        return r, pf.read_prefab(r["path"])

    def write_layer(self, ents):
        with open(os.path.join(self.proj, "layers", "main", "entities.json"), "w") as f:
            json.dump({"entities": ents}, f)

    def place(self, r, n=3):
        out = []
        for i in range(n):
            res = pf.place(self.proj, r["path"], "ent_inst%d" % i, "house_%d" % i, [1000 + 50 * i, 0, 500], 90 * i, LAYER)
            out += [res["instance"]] + res["children"]
        return out


class TestFile(Base):
    def test_save_makes_a_valid_relative_file(self):
        r, f = self.save_house()
        self.assertEqual(pf.validate_prefab(f), [])
        self.assertEqual(f["id"], "rural_house")
        self.assertEqual(f["version"], 1)
        by = {e["local"]: e for e in f["entities"]}
        self.assertEqual(set(by), {"my_house", "yard", "lamp", "sign"})
        self.assertEqual(by["lamp"]["parent"], "yard")
        self.assertEqual(r["origin"], [105.0, 202.5])            # centre of the two roots
        self.assertEqual(by["my_house"]["pos"], [-5, 0, -2.5])
        self.assertEqual(by["yard"]["pos"], [5, 0, 2.5])
        self.assertEqual(by["yard"]["yaw"], 90)
        self.assertEqual(f["requires"]["models"], sorted([LAMP, SIGN]))
        self.assertGreater(f["size_m"][0], 2)

    def test_refuses_curves(self):
        ents = house_set() + [ent("ent_road", "road", "r1", points=[[0, 0, 0], [10, 0, 0]])]
        with self.assertRaises(pf.PrefabError) as c:
            pf.save_selection({LAYER: ents}, ["ent_road"], "x", self.lib)
        self.assertIn("road", str(c.exception))

    def test_unique_id_when_the_file_exists(self):
        a, _ = self.save_house()
        b, _ = self.save_house()
        self.assertEqual((a["id"], b["id"]), ("rural_house", "rural_house_2"))

    def test_validate_catches_loops_unknown_parents_and_bad_kinds(self):
        bad = {"format": 1, "id": "x", "uid": "u", "version": 1, "entities": [
            {"local": "a", "kind": "prop", "parent": "b", "props": {}}, {"local": "b", "kind": "prop", "parent": "a", "props": {}},
            {"local": "c", "kind": "road", "props": {}}, {"local": "d", "kind": "prop", "parent": "zz", "props": {}}]}
        e = pf.validate_prefab(bad)
        self.assertTrue(any("loops" in x for x in e))
        self.assertTrue(any("cannot be part" in x for x in e))
        self.assertTrue(any("zz" in x for x in e))


class TestLayoutAndSamples(Base):
    def test_layout_is_written_and_follows_the_edit(self):
        r, f = self.save_house()
        kinds = [p[0] for p in f["layout"]]
        self.assertEqual(sorted(kinds), ["building", "group", "prop", "prop"])
        lamp = next(p for p in f["layout"] if p[0] == "prop" and abs(p[1] - 5.0) < 0.2)        # yard (5, 2.5) turned 90: +X is -Z, lamp (2, 0)
        self.assertAlmostEqual(lamp[2], 2.5 - 2.0, 1)
        ents = self.place(r, 1)
        out = pf.capture_instance({LAYER: ents}, "ent_inst0", pf.project_lookup(self.proj), os.path.join(self.proj, "prefabs"))
        self.assertEqual(len(pf.read_prefab(out["path"])["layout"]), 4)

    def test_built_in_prefabs_are_valid(self):
        d = os.path.join(HERE, "..", "..", "godot", "editor", "prefabs")
        files = [f for f in os.listdir(d) if f.endswith(pf.EXT)]
        self.assertGreaterEqual(len(files), 2)
        uids = set()
        for f in files:
            p = pf.read_prefab(os.path.join(d, f))
            self.assertEqual(f[:-len(pf.EXT)], p["id"])
            self.assertNotIn(p["uid"], uids)
            uids.add(p["uid"])


class TestInstances(Base):
    def test_ids_are_derived_and_stable(self):
        r, f = self.save_house()
        a = pf.place(self.proj, r["path"], "ent_inst0", "h", [0, 0, 0], 0, LAYER)
        b = pf.place(self.proj, r["path"], "ent_inst0", "h", [5, 0, 5], 45, LAYER)
        self.assertEqual([c["id"] for c in a["children"]], [c["id"] for c in b["children"]])
        self.assertEqual(len({c["id"] for c in a["children"]}), 4)
        self.assertEqual(pf.derive_id("ent_inst0", "lamp"), next(c["id"] for c in a["children"] if c["prefab_local"] == "lamp"))
        c = pf.place(self.proj, r["path"], "ent_inst1", "h2", [0, 0, 0], 0, LAYER)
        self.assertFalse({k["id"] for k in c["children"]} & {k["id"] for k in a["children"]})

    def test_children_hang_below_the_instance_and_building_names_are_unique(self):
        r, _ = self.save_house()
        ents = self.place(r, 3)
        names = [e["name"] for e in ents if e["kind"] == "building"]
        self.assertEqual(len(set(names)), 3)
        self.assertTrue(all(n.startswith("house_") for n in names))
        kids = {e["id"]: e for e in ents if e.get("prefab_local")}
        self.assertEqual(len(kids), 12)
        self.assertTrue(any(e["parent"] == "ent_inst0" for e in kids.values()))

    def test_world_positions_follow_the_instance(self):
        r, _ = self.save_house()
        ents = self.place(r, 1)
        ents[0]["pos"] = [1000, 0, 500]
        ents[0]["yaw"] = 90
        self.write_layer(ents)
        proj = jp.Project(self.proj)
        by = {f["name"]: f for f in jp.flatten(proj)}
        x, z = jp.rot(90.0, -5.0, -2.5)
        house = by["house_0__my_house"]["world"]
        self.assertAlmostEqual(house.pos[0], 1000 + x, 3)
        self.assertAlmostEqual(house.pos[2], 500 + z, 3)
        self.assertAlmostEqual(by["lamp"]["world"].yaw, 90 + 90, 3)    # instance 90 + group 90

    def test_project_load_repairs_a_stale_project(self):
        r, _ = self.save_house()
        ents = self.place(r, 2)
        self.write_layer([e for e in ents if e.get("prefab_local") != "sign"])    # a hand-edited project lost the signs
        proj = jp.Project(self.proj)
        self.assertEqual(sum(1 for e in proj.layers[0]["_entities"] if e.get("prefab_local") == "sign"), 2)

    def test_user_added_child_stays(self):
        r, _ = self.save_house()
        ents = self.place(r, 1)
        ents.append(ent("ent_mine", "prop", "mine", parent="ent_inst0", pos=(1, 0, 1), asset=SIGN))
        out, rep, iss = pf.sync_entities(ents, pf.project_lookup(self.proj))
        self.assertIn("ent_mine", [e["id"] for e in out])
        self.assertEqual(iss, [])
        r0 = rep["ent_inst0"]
        self.assertEqual(r0["added"] + r0["removed"] + r0["changed"], [])

    def test_a_pasted_copy_keeps_its_part_ids(self):
        r, _ = self.save_house()
        ents = self.place(r, 1)
        ren = {e["id"]: "pasted_" + e["id"] for e in ents}       # the clipboard gave every entity a new id
        pasted = []
        for e in ents:
            n = copy.deepcopy(e)
            n["id"] = ren[e["id"]]
            n["parent"] = ren.get(e["parent"], e["parent"])
            n["name"] = e["name"] + "_2"
            pasted.append(n)
        out, rep, iss = pf.sync_entities(pasted, pf.project_lookup(self.proj), want_base=True)
        self.assertEqual(iss, [])
        self.assertEqual({e["id"] for e in out}, {e["id"] for e in pasted})          # no part was replaced by a derived id
        self.assertEqual(rep["pasted_ent_inst0"]["removed"], [])
        self.assertEqual(sorted(rep["pasted_ent_inst0"]["base"]), sorted(e["id"] for e in pasted if e.get("prefab_local")))

    def test_unpack_lists_the_marked_children(self):
        r, _ = self.save_house()
        ents = self.place(r, 1)
        p = os.path.join(self.tmp, "e.json")
        with open(p, "w") as f:
            json.dump({LAYER: ents}, f)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            pf.main(["unpack", "--entities", p, "--instance", "ent_inst0", "--json"])
        self.assertEqual(len(json.loads(buf.getvalue())["strip"]), 4)


class TestVersions(Base):
    def test_a_new_version_reaches_every_copy(self):
        r, f = self.save_house()
        ents = self.place(r, 3)
        old = copy.deepcopy(f)
        f["version"] = 2
        f["entities"].append({"local": "dish", "parent": "my_house", "kind": "prop", "name": "dish", "pos": [1, 3, 0],
                              "props": {"asset": "models/x/dish.lod"}})
        f["entities"] = [e for e in f["entities"] if e["local"] != "sign"]
        pf.write_prefab(pf.project_file(self.proj, f["id"]), f)
        out, rep, iss = pf.sync_entities(ents, pf.project_lookup(self.proj))
        self.assertEqual(iss, [])
        self.assertEqual(sorted(rep), ["ent_inst0", "ent_inst1", "ent_inst2"])
        for r_ in rep.values():
            self.assertEqual(len(r_["added"]), 1)
            self.assertEqual(len(r_["removed"]), 1)
            self.assertEqual(r_["version"], 2)
        by = {e["id"]: e for e in out}
        self.assertEqual(by["ent_inst1"]["props"]["version"], 2)
        self.assertEqual(sum(1 for e in out if e.get("prefab_local") == "dish"), 3)
        self.assertEqual(sum(1 for e in out if e.get("prefab_local") == "sign"), 0)
        self.assertEqual(pf.diff(old, f), {"added": ["dish"], "removed": ["sign"], "changed": []})

    def test_changed_value_is_reported(self):
        r, f = self.save_house()
        ents = self.place(r, 1)
        for e in f["entities"]:
            if e["local"] == "lamp":
                e["pos"] = [4, 0, 0]
        f["version"] = 2
        pf.write_prefab(pf.project_file(self.proj, f["id"]), f)
        out, rep, _ = pf.sync_entities(ents, pf.project_lookup(self.proj))
        self.assertEqual([c["prefab_local"] for c in rep["ent_inst0"]["changed"]], ["lamp"])
        self.assertEqual(next(e for e in out if e.get("prefab_local") == "lamp")["pos"], [4, 0, 0])

    def test_missing_file_keeps_the_children_and_reports(self):
        r, _ = self.save_house()
        ents = self.place(r, 1)
        os.remove(pf.project_file(self.proj, "rural_house"))
        out, rep, iss = pf.sync_entities(ents, pf.project_lookup(self.proj))
        self.assertEqual(len(out), len(ents))
        self.assertEqual([i["rule"] for i in iss], ["prefab.missing"])


class TestOverrides(Base):
    def test_override_survives_an_update(self):
        r, f = self.save_house()
        ents = self.place(r, 2)
        ents[0]["props"]["overrides"] = {"lamp": {"pos": [9, 0, 0], "asset": "models/other.lod"}, "sign": {"removed": True}}
        f["version"] = 2
        for e in f["entities"]:
            if e["local"] == "lamp":
                e["pos"] = [4, 0, 0]
        pf.write_prefab(pf.project_file(self.proj, f["id"]), f)
        out, rep, _ = pf.sync_entities(ents, pf.project_lookup(self.proj))
        lamps = [e for e in out if e.get("prefab_local") == "lamp"]
        self.assertEqual(sorted(l["pos"][0] for l in lamps), [4, 9])
        mine = next(l for l in lamps if l["id"] == pf.derive_id("ent_inst0", "lamp"))
        self.assertEqual(mine["props"]["asset"], "models/other.lod")
        self.assertEqual(sum(1 for e in out if e.get("prefab_local") == "sign"), 1)   # the other copy keeps its sign

    def test_unset_and_base(self):
        r, _ = self.save_house()
        ents = self.place(r, 1)
        ents[0]["props"]["overrides"] = {"lamp": {"with": pf.UNSET}}
        out, rep, _ = pf.sync_entities(ents, pf.project_lookup(self.proj), want_base=True)
        lamp = next(e for e in out if e.get("prefab_local") == "lamp")
        self.assertNotIn("with", lamp["props"])
        self.assertEqual(rep["ent_inst0"]["base"][lamp["id"]]["with"], "prefab")     # the base never includes overrides

    def test_override_lost_is_warned(self):
        r, _ = self.save_house()
        ents = self.place(r, 1)
        ents[0]["props"]["overrides"] = {"gone": {"pos": [1, 1, 1]}}
        self.write_layer(ents)
        self.assertIn("prefab.override_lost", [i["rule"] for i in pf.check_project(self.proj)])


class TestNesting(Base):
    def _estate(self):
        r, f = self.save_house()
        estate = {"format": 1, "id": "estate", "uid": pf.new_uid(), "name": "Estate", "category": "x", "version": 1, "entities": [
            {"local": "gate", "kind": "prop", "name": "gate", "pos": [0, 0, -20], "props": {"asset": "models/gate.lod"}},
            {"local": "inner", "kind": "prefab", "name": "inner", "pos": [10, 0, 0], "yaw": 180, "props": {"prefab": "rural_house"}}]}
        pf.write_prefab(pf.project_file(self.proj, "estate"), estate)
        pf.install(self.proj, r["path"])
        return r

    def test_nested_expansion_and_unique_names(self):
        self._estate()
        inst = {"id": "ent_e0", "kind": "prefab", "name": "estate_0", "parent": LAYER, "pos": [0, 0, 0], "props": {"prefab": "estate"}}
        kids, iss = pf.expand(inst, pf.project_lookup(self.proj))
        self.assertEqual(iss, [])
        self.assertEqual([k["prefab_local"] for k in kids], ["gate", "inner", "inner/my_house", "inner/yard", "inner/lamp", "inner/sign"])
        b = next(k for k in kids if k["kind"] == "building")
        self.assertEqual(b["name"], "estate_0__inner_my_house")
        self.assertEqual(next(k for k in kids if k["prefab_local"] == "inner/lamp")["parent"], pf.derive_id("ent_e0", "inner/yard"))
        inst["props"]["overrides"] = {"inner/lamp": {"removed": True}}      # an override of a nested part is keyed by its full path
        kids, _ = pf.expand(inst, pf.project_lookup(self.proj))
        self.assertNotIn("inner/lamp", [k["prefab_local"] for k in kids])

    def test_cycle_is_an_error(self):
        a = {"format": 1, "id": "a", "uid": "1", "version": 1, "entities": [{"local": "x", "kind": "prefab", "props": {"prefab": "b"}}]}
        b = {"format": 1, "id": "b", "uid": "2", "version": 1, "entities": [{"local": "y", "kind": "prefab", "props": {"prefab": "a"}}]}
        pf.write_prefab(pf.project_file(self.proj, "a"), a)
        pf.write_prefab(pf.project_file(self.proj, "b"), b)
        inst = {"id": "ent_c", "kind": "prefab", "name": "c", "parent": LAYER, "pos": [0, 0, 0], "props": {"prefab": "a"}}
        _, iss = pf.expand(inst, pf.project_lookup(self.proj))
        self.assertIn("prefab.cycle", [i["rule"] for i in iss])

    def test_selecting_an_instance_nests_it(self):
        r, _ = self.save_house()
        ents = self.place(r, 1) + [ent("ent_gate", "prop", "gate", pos=(0, 0, 0), asset="models/gate.lod")]
        res = pf.save_selection({LAYER: ents}, ["ent_inst0", "ent_gate"], "Estate", self.lib)
        f = pf.read_prefab(res["path"])
        self.assertEqual(sorted(e["local"] for e in f["entities"]), ["gate", "house_0"])
        inner = next(e for e in f["entities"] if e["kind"] == "prefab")
        self.assertEqual(inner["props"]["prefab"], "rural_house")

    def test_a_part_of_an_instance_cannot_be_saved(self):
        r, _ = self.save_house()
        ents = self.place(r, 1)
        with self.assertRaises(pf.PrefabError):
            pf.save_selection({LAYER: ents}, [pf.derive_id("ent_inst0", "lamp")], "x", self.lib)


class TestEditPrefab(Base):
    def test_capture_makes_the_next_version(self):
        r, f = self.save_house()
        ents = self.place(r, 3)
        yard0 = pf.derive_id("ent_inst0", "yard")
        for e in ents:                                                  # edit session of copy 0: move the lamp, delete the sign, add a bench
            if e["id"] == pf.derive_id("ent_inst0", "lamp"):
                e["pos"] = [6, 0, 0]
        ents = [e for e in ents if e["id"] != pf.derive_id("ent_inst0", "sign")]
        ents.append(ent("ent_bench", "prop", "bench", parent="ent_inst0", pos=(0, 0, 8), asset="models/bench.lod"))
        res = pf.capture_instance({LAYER: ents}, "ent_inst0", pf.project_lookup(self.proj), os.path.join(self.proj, "prefabs"))
        self.assertEqual(res["version"], 2)
        self.assertEqual(res["diff"], {"added": ["bench"], "removed": ["sign"], "changed": ["lamp"]})
        self.assertIsNotNone(yard0)
        out, rep, _ = pf.sync_entities(ents, pf.project_lookup(self.proj), only={"ent_inst1", "ent_inst2"})   # the other copies follow
        for iid in ("ent_inst1", "ent_inst2"):
            self.assertEqual([c["prefab_local"] for c in rep[iid]["added"]], ["bench"])
            self.assertEqual(rep[iid]["removed"], [pf.derive_id(iid, "sign")])
            self.assertEqual([c["prefab_local"] for c in rep[iid]["changed"]], ["lamp"])


class TestSharing(Base):
    def test_install_policies(self):
        r, f = self.save_house()
        self.assertEqual(pf.install(self.proj, r["path"])["action"], "copied")
        self.assertEqual(pf.install(self.proj, r["path"])["action"], "same")
        p2 = os.path.join(self.tmp, "v2" + pf.EXT)
        pf.write_prefab(p2, dict(f, version=2))
        self.assertEqual(pf.install(self.proj, p2)["action"], "replaced")
        self.assertEqual(pf.install(self.proj, r["path"])["action"], "kept_newer")
        p3 = os.path.join(self.tmp, "other" + pf.EXT)
        pf.write_prefab(p3, dict(f, uid="deadbeef0001"))                # someone else's "rural_house"
        res = pf.install(self.proj, p3)
        self.assertEqual((res["action"], res["id"]), ("renamed", "rural_house_2"))

    def test_export_import_round_trip_to_another_project(self):
        r, f = self.save_house()
        z = os.path.join(self.tmp, "share.zip")
        other_pf = pf.read_prefab(r["path"])
        self.assertEqual(pf.export_files([r["path"]], z)["count"], 1)
        other = os.path.join(self.tmp, "other.jc3proj")
        res = pf.import_files(z, os.path.join(other, "prefabs"))
        self.assertEqual([x["action"] for x in res], ["copied"])
        self.assertEqual([x["action"] for x in pf.import_files(z, os.path.join(other, "prefabs"))], ["same"])
        got = pf.read_prefab(pf.project_file(other, "rural_house"))
        self.assertEqual(got["uid"], f["uid"])
        kids, iss = pf.expand({"id": "ent_x", "kind": "prefab", "name": "x", "parent": LAYER, "pos": [0, 0, 0],
                               "props": {"prefab": "rural_house"}}, pf.project_lookup(other))
        self.assertEqual((iss, len(kids)), ([], 4))

    def test_single_export_is_one_json_and_bad_files_are_refused(self):
        r, _ = self.save_house()
        one = os.path.join(self.tmp, "one" + pf.EXT)
        pf.export_files([r["path"]], one)
        with open(one) as fh:
            self.assertEqual(json.load(fh)["id"], "rural_house")
        junk = os.path.join(self.tmp, "junk" + pf.EXT)
        with open(junk, "w") as f:
            f.write('{"format": 2}')
        self.assertFalse(pf.import_files(junk, os.path.join(self.tmp, "lib2"))[0]["ok"])

    def test_import_into_a_plain_library_folder(self):
        r, _ = self.save_house()
        res = pf.import_files(r["path"], os.path.join(self.tmp, "mylib"))
        self.assertEqual(res[0]["action"], "copied")
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "mylib", "rural_house" + pf.EXT)))


class TestShareLibrary(Base):
    """Shareable libraries (2026-11-16): the models and textures a prefab uses travel with it in a pack."""

    def make_assets(self, proj=None, tag="a"):
        """A project model rock_a (model.json + mesh.glb), a stored mesh + a texture in the layer folder; returns the entities."""
        proj = proj or self.proj
        md = os.path.join(proj, "models", "rock_a")
        os.makedirs(md, exist_ok=True)
        with open(os.path.join(md, "model.json"), "w") as f:
            json.dump({"name": "rock_a", "mesh": "mesh.glb", "settings": {}, "lod": "models/jc3mod/imp/rock_a_00000000.lod"}, f)
        with open(os.path.join(md, "mesh.glb"), "wb") as f:
            f.write(b"glTF" + tag.encode() * 50)
        ld = os.path.join(proj, "layers", "main", "meshes")
        os.makedirs(ld, exist_ok=True)
        with open(os.path.join(ld, "wall.npz"), "wb") as f:
            f.write(b"npz" + tag.encode() * 20)
        with open(os.path.join(ld, "wall_dif.dds"), "wb") as f:
            f.write(b"DDS " + tag.encode() * 30)
        return [ent("ent_rock", "prop", "rock", pos=(10, 0, 10), asset="project:rock_a"),
                ent("ent_wall", "static", "wall", pos=(14, 0, 10), mesh="meshes/wall.npz",
                    mesh_opts={"materials": [{"dds": {"dif": "meshes/wall_dif.dds"}}]}),
                ent("ent_lamp", "prop", "lamp", pos=(12, 0, 14), asset=LAMP)]

    def save_pack_source(self, ents=None):
        ents = ents or self.make_assets()
        r = pf.save_selection({LAYER: ents}, ["ent_rock", "ent_wall", "ent_lamp"], "Quarry", self.lib, proj_path=self.proj)
        return r, pf.read_prefab(r["path"])

    def test_save_bundles_the_models_and_files_and_writes_tokens(self):
        r, f = self.save_pack_source()
        self.assertEqual(r["warnings"], [])
        ad = pf.assets_dir(self.lib, "quarry")
        self.assertTrue(os.path.isfile(os.path.join(ad, "models", "rock_a", "mesh.glb")))
        self.assertTrue(os.path.isfile(os.path.join(ad, "files", "wall.npz")))
        self.assertTrue(os.path.isfile(os.path.join(ad, "files", "wall_dif.dds")))
        by = {e["local"]: e["props"] for e in f["entities"]}
        self.assertEqual(by["rock"]["asset"], "project:@this/rock_a")
        self.assertEqual(by["wall"]["mesh"], "@this/files/wall.npz")
        self.assertEqual(by["wall"]["mesh_opts"]["materials"][0]["dds"]["dif"], "@this/files/wall_dif.dds")
        self.assertEqual(f["requires"]["project_models"], ["rock_a"])
        self.assertEqual(f["requires"]["files"], ["files/wall.npz", "files/wall_dif.dds"])
        self.assertEqual(f["requires"]["models"], [LAMP])                 # the game's own models stay listed apart

    def test_a_missing_file_is_a_warning_not_a_broken_prefab(self):
        ents = self.make_assets()
        os.remove(os.path.join(self.proj, "layers", "main", "meshes", "wall.npz"))
        r, f = self.save_pack_source(ents)
        self.assertTrue(any("wall.npz" in w for w in r["warnings"]) or r["warnings"], r["warnings"])

    def test_pack_round_trip_places_in_another_project_with_working_paths(self):
        r, f = self.save_pack_source()
        packfile = os.path.join(self.tmp, "quarry" + pf.PACK_EXT)
        res = pf.export_files([r["path"]], packfile, {"name": "Quarry set", "version": 3, "author": "A. Modder"})
        self.assertEqual((res["count"], res["pack"]["version"], res["pack"]["id"]), (1, 3, "quarry_set"))
        import zipfile
        with zipfile.ZipFile(packfile) as z:
            man = json.loads(z.read("pack.json"))
            self.assertEqual(sorted(man["files"]), sorted(n for n in z.namelist() if n != "pack.json"))
            self.assertIn("prefabs/quarry.assets/models/rock_a/mesh.glb", man["files"])
        info = pf.pack_info(packfile)
        self.assertEqual((info["pack"]["name"], info["pack"]["version"], info["prefabs"][0]["files"]), ("Quarry set", 3, 4))
        other = os.path.join(self.tmp, "other.jc3proj")
        imp = pf.import_pack(packfile, os.path.join(self.tmp, "mylib"))
        self.assertEqual([x["action"] for x in imp["results"]], ["copied"])
        self.assertEqual((imp["pack"]["action"], imp["pack"]["version"]), ("new", 3))
        res2 = pf.place(other, os.path.join(self.tmp, "mylib", "quarry" + pf.EXT), "ent_q1", "quarry_1", [0, 0, 0], 0, LAYER)
        by = {k["prefab_local"]: k["props"] for k in res2["children"]}
        self.assertEqual(by["rock"]["asset"], "project:@quarry/rock_a")
        self.assertEqual(by["wall"]["mesh"], "../../prefabs/quarry.assets/files/wall.npz")
        layer_dir = os.path.join(other, "layers", "main")                  # what the builder does with it (steps/statics.py mesh_file)
        self.assertTrue(os.path.isfile(os.path.normpath(os.path.join(layer_dir, by["wall"]["mesh"]))))
        self.assertTrue(os.path.isfile(os.path.normpath(os.path.join(layer_dir, by["wall"]["mesh_opts"]["materials"][0]["dds"]["dif"]))))
        try:
            import import_mesh as im
        except ImportError:
            return                                                         # no numpy: the model lookup is covered by the path test below
        self.assertTrue(os.path.isfile(os.path.join(im.model_dir(other, "@quarry/rock_a"), "model.json")))
        self.assertEqual(im.model_path("@quarry/rock_a", b"x", {}), im.model_path("rock_a", b"x", {}))

    def test_pack_version_rules(self):
        r, f = self.save_pack_source()
        p1 = os.path.join(self.tmp, "q1" + pf.PACK_EXT)
        pf.export_files([r["path"]], p1, {"name": "Quarry set", "version": 1})
        lib = os.path.join(self.tmp, "mylib")
        self.assertEqual(pf.import_pack(p1, lib)["pack"]["action"], "new")
        self.assertEqual(pf.import_pack(p1, lib)["pack"]["action"], "same")
        # the author edits the prefab (a new mesh, version 2) and ships pack version 2
        ents = self.make_assets(tag="b")
        for e in pf.read_prefab(r["path"])["entities"]:
            pass
        r2 = pf.save_selection({LAYER: ents}, ["ent_rock", "ent_wall", "ent_lamp"], "Quarry", os.path.join(self.tmp, "src2"), proj_path=self.proj)
        newer = dict(pf.read_prefab(r2["path"]), uid=f["uid"], version=2)
        pf.write_prefab(r2["path"], newer)
        p2 = os.path.join(self.tmp, "q2" + pf.PACK_EXT)
        pf.export_files([r2["path"]], p2, {"name": "Quarry set", "version": 2})
        res = pf.import_pack(p2, lib)
        self.assertEqual((res["pack"]["action"], res["pack"]["from_version"]), ("updated", 1))
        self.assertEqual((res["results"][0]["action"], res["results"][0]["from_version"]), ("replaced", 1))
        with open(os.path.join(pf.assets_dir(lib, "quarry"), "models", "rock_a", "mesh.glb"), "rb") as fh:
            self.assertTrue(fh.read().startswith(b"glTFb"))                 # the new files came with the new version
        old = pf.import_pack(p1, lib)                                       # an old pack never takes a newer prefab back
        self.assertEqual((old["pack"]["action"], old["results"][0]["action"]), ("older", "kept_newer"))
        with open(os.path.join(pf.assets_dir(lib, "quarry"), "models", "rock_a", "mesh.glb"), "rb") as fh:
            self.assertTrue(fh.read().startswith(b"glTFb"))
        self.assertEqual(pf._read_packs(lib)["quarry_set"]["version"], 2)

    def test_two_authors_with_the_same_id_keep_their_own_files(self):
        r, f = self.save_pack_source()
        lib = os.path.join(self.tmp, "mylib")
        pf.import_files(r["path"], lib)
        other = os.path.join(self.tmp, "src_other")
        r2 = pf.save_selection({LAYER: self.make_assets(tag="z")}, ["ent_rock", "ent_wall", "ent_lamp"], "Quarry", other, proj_path=self.proj)
        res = pf.import_files(r2["path"], lib)
        self.assertEqual((res[0]["action"], res[0]["id"]), ("renamed", "quarry_2"))
        with open(os.path.join(pf.assets_dir(lib, "quarry_2"), "files", "wall.npz"), "rb") as fh:
            self.assertTrue(fh.read().startswith(b"npzz"))
        with open(os.path.join(pf.assets_dir(lib, "quarry"), "files", "wall.npz"), "rb") as fh:
            self.assertTrue(fh.read().startswith(b"npza"))

    def test_a_single_prefab_with_files_cannot_hide_them_in_a_plain_json(self):
        r, _ = self.save_pack_source()
        res = pf.export_files([r["path"]], os.path.join(self.tmp, "one" + pf.EXT))
        self.assertTrue(res["path"].endswith(pf.PACK_EXT) and os.path.exists(res["path"]))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "one" + pf.EXT)))

    def test_damaged_and_hostile_packs_are_refused(self):
        import zipfile
        r, _ = self.save_pack_source()
        good = os.path.join(self.tmp, "g" + pf.PACK_EXT)
        pf.export_files([r["path"]], good, {"name": "G"})
        lib = os.path.join(self.tmp, "mylib")

        def rebuild(dst, change):
            with zipfile.ZipFile(good) as zin, zipfile.ZipFile(dst, "w") as zout:
                for n in zin.namelist():
                    data = change(n, zin.read(n))
                    if data is not None:
                        zout.writestr(n, data)
        bad = os.path.join(self.tmp, "b1" + pf.PACK_EXT)
        rebuild(bad, lambda n, d: d + b"x" if n.endswith("mesh.glb") else d)           # a file changed after the checksums were made
        with self.assertRaises(pf.PrefabError) as cm:
            pf.import_pack(bad, lib)
        self.assertIn("checksum", str(cm.exception))
        bad2 = os.path.join(self.tmp, "b2" + pf.PACK_EXT)
        rebuild(bad2, lambda n, d: None if n.endswith("wall.npz") else d)             # a file lost on the way
        with self.assertRaises(pf.PrefabError) as cm:
            pf.import_pack(bad2, lib)
        self.assertIn("missing", str(cm.exception))

        def escape(n, d):
            if n == "pack.json":
                m = json.loads(d)
                m["files"]["prefabs/../../evil.txt"] = "0" * 40
                return json.dumps(m).encode()
            return d
        bad3 = os.path.join(self.tmp, "b3" + pf.PACK_EXT)
        rebuild(bad3, escape)
        with self.assertRaises(pf.PrefabError):
            pf.import_pack(bad3, lib)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.txt")))
        self.assertFalse(os.path.exists(os.path.join(lib, "quarry" + pf.EXT)))         # nothing was half-installed
        notzip = os.path.join(self.tmp, "n" + pf.PACK_EXT)
        with open(notzip, "wb") as fh:
            fh.write(b"not a zip")
        with self.assertRaises(pf.PrefabError):
            pf.import_pack(notzip, lib)
        newer = os.path.join(self.tmp, "fmt" + pf.PACK_EXT)
        rebuild(newer, lambda n, d: json.dumps(dict(json.loads(d), format=9)).encode() if n == "pack.json" else d)
        with self.assertRaises(pf.PrefabError) as cm:
            pf.import_pack(newer, lib)
        self.assertIn("update the editor", str(cm.exception))

    def test_an_old_plain_zip_still_imports(self):
        import zipfile
        r, _ = self.save_house()
        z = os.path.join(self.tmp, "old.zip")
        with zipfile.ZipFile(z, "w") as zz:
            zz.write(r["path"], "rural_house" + pf.EXT)
        res = pf.import_pack(z, os.path.join(self.tmp, "mylib"))
        self.assertEqual(([x["action"] for x in res["results"]], res["pack"]), (["copied"], None))

    def test_edit_prefab_keeps_the_files_and_takes_new_ones(self):
        r, f = self.save_pack_source()
        pf.install(self.proj, r["path"])
        res = pf.place(self.proj, r["path"], "ent_q", "quarry_1", [0, 0, 0], 0, LAYER)
        kids = res["children"]
        # while editing, the user places a second project model (a new model folder in the project) into the copy
        md = os.path.join(self.proj, "models", "rock_b")
        os.makedirs(md)
        with open(os.path.join(md, "model.json"), "w") as fh:
            json.dump({"name": "rock_b", "mesh": "mesh.glb", "settings": {}}, fh)
        with open(os.path.join(md, "mesh.glb"), "wb") as fh:
            fh.write(b"glTF-b")
        kids.append(ent("ent_new", "prop", "rock_b", parent="ent_q", pos=(1, 0, 1), asset="project:rock_b"))
        out = pf.capture_instance({LAYER: [res["instance"]] + kids}, "ent_q", pf.project_lookup(self.proj), os.path.join(self.proj, "prefabs"), self.proj)
        self.assertEqual((out["version"], out["warnings"]), (2, []))
        v2 = pf.read_prefab(pf.project_file(self.proj, "quarry"))
        by = {e["local"]: e["props"] for e in v2["entities"]}
        self.assertEqual(by["rock"]["asset"], "project:@this/rock_a")                 # the tokens, not the copy's paths
        self.assertEqual(by["wall"]["mesh"], "@this/files/wall.npz")
        self.assertEqual(by["rock_b"]["asset"], "project:@this/rock_b")
        self.assertEqual(v2["requires"]["project_models"], ["rock_a", "rock_b"])
        self.assertTrue(os.path.isfile(os.path.join(pf.assets_dir(os.path.join(self.proj, "prefabs"), "quarry"), "models", "rock_b", "mesh.glb")))

    def test_a_real_imported_model_resolves_from_the_prefab_copy(self):
        """The builder's lookup (import_mesh.resolve) finds a Blender-imported model that travelled in a prefab, with the same built path."""
        try:
            import import_mesh as im
            import s3dx_testdata as td
        except ImportError:
            self.skipTest("numpy / the test data are not available")
        glb = os.path.join(self.tmp, "rock.glb")
        td.write_gltf(glb)
        rec = im.apply(self.proj, "rock_a", glb)
        ents = [ent("ent_rock", "prop", "rock", pos=(10, 0, 10), asset="project:rock_a")]
        r = pf.save_selection({LAYER: ents}, ["ent_rock"], "Rock set", self.lib, proj_path=self.proj)
        other = os.path.join(self.tmp, "other.jc3proj")
        placed = pf.place(other, r["path"], "ent_x", "rock_set_1", [0, 0, 0], 0, LAYER)
        asset = placed["children"][0]["props"]["asset"]
        self.assertEqual(asset, "project:@rock_set/rock_a")
        lod, entry, rec2 = im.resolve(other, asset)
        self.assertEqual(lod, rec["lod"])                                   # same bytes + settings: the same model path as in the source project
        self.assertTrue(os.path.isfile(entry["mesh"]))
        self.assertEqual(lod, im.resolve(self.proj, "project:rock_a")[0])

    def test_removing_a_prefab_removes_its_files(self):
        r, _ = self.save_pack_source()
        self.assertTrue(os.path.isdir(pf.assets_dir(self.lib, "quarry")))
        pf.remove_prefab(r["path"])
        self.assertFalse(os.path.exists(r["path"]) or os.path.isdir(pf.assets_dir(self.lib, "quarry")))

    def test_a_project_with_such_a_prefab_loads_and_the_builder_sees_the_files(self):
        r, _ = self.save_pack_source()
        res = pf.place(self.proj, r["path"], "ent_q", "quarry_1", [0, 0, 0], 0, LAYER)
        self.write_layer([res["instance"]] + res["children"])
        proj = jp.Project(self.proj)
        self.assertEqual(proj.prefab_issues, [])
        wall = [e for e in proj.layers[0]["_entities"] if e.get("prefab_local") == "wall"][0]
        self.assertTrue(os.path.isfile(os.path.normpath(os.path.join(proj.layers[0]["_dir"], wall["props"]["mesh"]))))


class TestPlaceMany(Base):
    def test_many_copies_in_one_call_match_single_places(self):
        r, _ = self.save_house()
        items = [{"id": "ent_m%d" % i, "name": "house_%d" % i, "pos": [100 + 20 * i, 0, 50], "yaw": 30 * i, "parent": LAYER} for i in range(5)]
        many = pf.place_many(self.proj, r["path"], items)
        self.assertEqual((many["ok"], len(many["results"]), many["install"]["action"]), (True, 5, "copied"))
        for i, res in enumerate(many["results"]):
            one = pf.place(self.proj, r["path"], "ent_m%d" % i, "house_%d" % i, [100 + 20 * i, 0, 50], 30 * i, LAYER)
            self.assertEqual(res["instance"], one["instance"])
            self.assertEqual(res["children"], one["children"])
        ids = {c["id"] for res in many["results"] for c in res["children"]}
        self.assertEqual(len(ids), 5 * 4)                                 # every copy has its own derived part ids

    def test_cli_place_many(self):
        r, _ = self.save_house()
        f = os.path.join(self.tmp, "items.json")
        with open(f, "w") as fh:
            json.dump([{"id": "ent_c0", "name": "h0", "pos": [1, 0, 2], "yaw": 10, "parent": LAYER}], fh)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = pf.main(["place-many", "--project", self.proj, "--prefab", r["path"], "--items", f, "--json"])
        out = json.loads(buf.getvalue())
        self.assertEqual((code, out["ok"], len(out["results"])), (0, True, 1))


class TestRules(Base):
    def test_stale_and_missing(self):
        r, _ = self.save_house()
        ents = self.place(r, 1)
        iss = pf.check_entities({LAYER: [e for e in ents if e.get("prefab_local") != "lamp"]}, pf.project_lookup(self.proj))
        self.assertIn("prefab.stale", [i["rule"] for i in iss])
        os.remove(pf.project_file(self.proj, "rural_house"))
        self.assertIn("prefab.missing", [i["rule"] for i in pf.check_entities({LAYER: ents}, pf.project_lookup(self.proj))])

    def test_project_loads_and_validates_with_instances(self):
        r, _ = self.save_house()
        self.write_layer(self.place(r, 3))
        proj = jp.Project(self.proj)
        self.assertEqual(proj.prefab_issues, [])
        self.assertEqual(len(proj.layers[0]["_entities"]), 15)
        self.assertEqual([e for e in jp.validate(proj) if "(prefab)" in e or "unknown kind" in e or "parent" in e or "duplicate" in e or "used twice" in e], [])


if __name__ == "__main__":
    unittest.main()
