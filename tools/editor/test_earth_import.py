"""Tests of tools/editor/earth_import.py (the Earth entities into a project's island layer) and of the two validator / schema changes that came with it.

    python -E -P tools/editor/test_earth_import.py          (from workspace/; -m unittest fails under -P)

Synthetic sources first (no build data needed), then the real Europe sources when build/earth/europe65 exists.
"""
import copy
import json
import math
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import earth_import as ei  # noqa: E402
import jc3proj as jp  # noqa: E402

WORLD = {"size": 65536, "origin": [-27648, -39936]}
ORIGIN = WORLD["origin"]
LID = "lyr_00000000a001"
NAMES = {"en": "Land", "fr": "Pays", "de": "Land", "it": "Paese", "es": "Pais", "ru": "Strana", "pl": "Kraj", "ja": "kuni", "pt": "Pais", "es-419": "Pais", "ar": "balad"}


def square(x, z, r):
    pts = []
    n = 8
    for i in range(n):                                            # an octagon-ish loop, 8 points, closed implicitly
        pts.append([x + (r if i in (0, 1, 7) else -r if i in (3, 4, 5) else 0), 0.0, z + (r if i in (1, 2, 3) else -r if i in (5, 6, 7) else 0)])
    return pts


def region_source(shift=0.0):
    """regions.json shaped like earth_provinces' output: one region, two provinces, restart point in the first."""
    rid, p1, p2, rp = "ent_0000000000a1", "ent_0000000000a2", "ent_0000000000a3", "ent_0000000000a4"
    pts = square(-5000 + shift, -3000, 4000)
    return {"format": "jc3proj-entities", "schema": 1, "gen": "earth", "profile": "t", "window": dict(WORLD, name="t"), "frame": "world", "layer_parent": "$layer",
            "entities": [
                {"id": rid, "kind": "region", "name": "Region_T", "parent": "$layer", "pos": [0, 0, 0], "yaw": 0, "gen": "earth",
                 "props": {"label": "T", "names": NAMES, "points": pts, "center": [-5000.0, -3000.0], "gen_key": "t"}},
                {"id": p1, "kind": "province", "name": "Province_AAA", "parent": rid, "pos": [0, 0, 0], "yaw": 0, "gen": "earth",
                 "props": {"label": "Aaa", "names": NAMES, "points": square(-6000 + shift, -3000, 1000), "center": [-6000.0, -3000.0], "iso": "AAA"}},
                {"id": p2, "kind": "province", "name": "Province_BBB", "parent": rid, "pos": [0, 0, 0], "yaw": 0, "gen": "earth",
                 "props": {"label": "Bbb", "names": NAMES, "points": square(-3500 + shift, -3000, 1000), "center": [-3500.0, -3000.0], "iso": "BBB"}},
                {"id": rp, "kind": "restart_point", "name": "rp_aaa", "parent": p1, "pos": [-6100.0, 1031.3, -3050.0], "yaw": -90.0, "gen": "earth",
                 "props": {"ground": False, "ground_m": 7.0}}]}


def capitals_source():
    """capitals.json shaped like earth_capitals' output: two cities, each a group with a settlement, a building, a chaos prop and a restart point."""
    ents = []
    for key, iso, x, z in (("alpha", "AAA", -6000.0, -3000.0), ("beta", "BBB", -3500.0, -3000.0)):
        g = "ent_%012x" % (hash_id(key) & 0xFFFFFFFFFFFF)
        ents += [
            {"id": g, "kind": "group", "name": key, "parent": "$layer", "pos": [x, 0, z], "yaw": 0, "props": {}},
            {"id": g[:-1] + "1", "kind": "settlement", "name": "City_" + key, "parent": g, "pos": [0, 0, 0], "yaw": 0,
             "props": {"label": key, "names": NAMES, "type": 2, "counted": True, "points": square(0, 0, 400), "province": iso}},
            {"id": g[:-1] + "2", "kind": "building", "name": key + "_b01", "parent": g, "pos": [30, 0, 20], "yaw": 10, "props": {"unit": "rural_x", "margin": 1.5}},
            {"id": g[:-1] + "3", "kind": "prop", "name": key + "_chaos_1", "parent": g, "pos": [-40, 0, 60], "yaw": 0,
             "props": {"asset": "models/x.lod", "ground": True, "chaos": {"type": "SPEAKER", "required": True}}},
            {"id": g[:-1] + "4", "kind": "restart_point", "name": "rp_" + key, "parent": g, "pos": [10, 0.3, 90], "yaw": 5, "props": {"ground": True, "type": 6}}]
    return {"format": "jc3proj-entities", "schema": 1, "authored": True, "profile": "t", "window": dict(WORLD, name="t"), "frame": "world", "layer_parent": "$layer",
            "entities": ents}


def hash_id(s):
    h = 1469598103934665603
    for c in s.encode():
        h = ((h ^ c) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def write_json(path, obj):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False)


def make_project(root, entities=None, world=WORLD, origin=ORIGIN):
    """A one-layer project like europe65's: the layer is the 16 x 16 cells from `origin`; heightmap is a stub (nothing here reads it)."""
    pdir = os.path.join(root, "t.jc3proj")
    ldir = os.path.join(pdir, "layers", "earth")
    os.makedirs(ldir)
    meta = {"format": "jc3proj", "schema": 1, "name": "t", "layers": ["earth"], "build": {"out": "build/t", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"}}
    if world:
        meta["world"] = world
    write_json(os.path.join(pdir, "project.json"), meta)
    write_json(os.path.join(ldir, "layer.json"), {"id": LID, "kind": "island", "name": "T", "origin": origin, "enabled": True, "entities": "entities.json",
                                                 "terrain": {"heightmap": "heightmap.npy", "cells": [16, 16]}})
    with open(os.path.join(ldir, "heightmap.npy"), "wb") as fh:
        fh.write(b"stub")
    placeholder = [
        {"id": "ent_3a0ff699171c", "kind": "region", "name": "region_europelook", "parent": LID, "pos": [0, 0, 0], "yaw": 0,
         "props": {"label": "Europe look (placeholder)", "province": "Province_EuropeLook", "province_label": "Europe look province", "points": square(20000, 30000, 100)}},
        {"id": "ent_e5445c5fb501", "kind": "restart_point", "name": "europe_look_london", "parent": "ent_3a0ff699171c", "pos": [20386.0, 0.3, 38364.0], "yaw": 180,
         "props": {"ground": True}},
        {"id": "ent_000000000b01", "kind": "water_box", "name": "lake_1", "parent": LID, "pos": [100, 1030, 100], "yaw": 0, "props": {"size": [50, 50], "depth": 5}}]
    write_json(os.path.join(ldir, "entities.json"), {"entities": placeholder if entities is None else entities})
    return pdir


def entities_of(pdir):
    with open(os.path.join(pdir, "layers", "earth", "entities.json"), encoding="utf-8") as fh:
        return json.load(fh)["entities"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="earth_import_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.reg = os.path.join(self.tmp, "regions.json")
        self.cap = os.path.join(self.tmp, "capitals.json")
        write_json(self.reg, region_source())
        write_json(self.cap, capitals_source())
        self.pdir = make_project(self.tmp)

    def run_import(self, **kw):
        kw.setdefault("regions", self.reg)
        kw.setdefault("capitals", self.cap)
        return ei.import_earth(self.pdir, **kw)


class Convert(Base):
    def test_regions_into_the_layer_frame(self):
        src = region_source()
        before = copy.deepcopy(src)
        out = ei.convert_regions(src, LID, ORIGIN)
        self.assertEqual(src, before, "the source is not modified")
        by = {e["name"]: e for e in out}
        reg = by["Region_T"]
        self.assertEqual(reg["parent"], LID)
        self.assertEqual(reg["pos"], [0, 0, 0])
        self.assertEqual(reg["gen"], "earth")
        self.assertEqual(reg["props"]["center"], [-5000 + 27648, -3000 + 39936])
        self.assertEqual(reg["props"]["points"][0], [-1000 + 27648, 0.0, -3000 + 39936])      # world (-1000, -3000) minus the origin
        self.assertEqual(by["Province_AAA"]["parent"], reg["id"])
        self.assertEqual(by["Province_AAA"]["props"]["center"], [-6000 + 27648, -3000 + 39936])
        rp = by["rp_aaa"]
        self.assertEqual(rp["pos"], [-6100 + 27648, 1031.3, -3050 + 39936], "x / z move, the absolute y stays")
        self.assertEqual(rp["props"]["ground"], False)
        self.assertEqual(by["Province_AAA"]["props"]["names"], NAMES)

    def test_capitals_only_the_group_moves(self):
        ents, isos = ei.convert_capitals(capitals_source(), LID, ORIGIN, ["beta"])
        self.assertEqual([e["name"] for e in ents], ["beta", "City_beta", "beta_b01", "beta_chaos_1", "rp_beta"])
        g = ents[0]
        self.assertEqual((g["parent"], g["pos"]), (LID, [-3500 + 27648, 0, -3000 + 39936]))
        self.assertTrue(all(e["gen"] == "earth_capitals" for e in ents))
        kids = {e["name"]: e for e in ents[1:]}
        self.assertEqual(kids["beta_b01"]["pos"], [30, 0, 20])
        self.assertEqual(kids["City_beta"]["props"]["points"][0], square(0, 0, 400)[0])
        self.assertNotIn("province", kids["City_beta"]["props"], "the iso is for the check, not for the project")
        self.assertEqual(list(isos.values()), ["BBB"])

    def test_cities_selection(self):
        doc = capitals_source()
        self.assertEqual(ei.select_cities(doc, None), ["alpha", "beta"])
        self.assertEqual(ei.select_cities(doc, "none"), [])
        self.assertEqual(ei.convert_capitals(doc, LID, ORIGIN, "none")[0], [])
        with self.assertRaises(ei.EarthImportError):
            ei.select_cities(doc, ["alpha", "gamma"])


class Import(Base):
    def test_first_import(self):
        s = self.run_import()
        self.assertEqual(s["errors"], [])
        self.assertEqual(s["warnings"], [])
        self.assertEqual(s["kinds"]["region"], {"added": 1, "changed": 0, "unchanged": 0, "removed": 0})
        self.assertEqual(s["kinds"]["province"]["added"], 2)
        self.assertEqual(s["kinds"]["restart_point"]["added"], 3)             # 1 province + 2 cities
        self.assertEqual(s["kinds"]["settlement"]["added"], 2)
        self.assertEqual(s["total"]["added"], 4 + 10)
        self.assertEqual(s["placeholders_removed"], ["region_europelook", "europe_look_london"])
        self.assertEqual(s["hand_made_kept"], 1)
        names = [e["name"] for e in entities_of(self.pdir)]
        self.assertNotIn("region_europelook", names)
        self.assertIn("lake_1", names, "hand-made entities stay")
        self.assertEqual(jp.validate(jp.Project(self.pdir)), [])
        self.assertTrue(os.path.exists(os.path.join(self.pdir, "layers", "earth", "entities.json.before_import")))

    def test_second_import_changes_nothing(self):
        self.run_import()
        f = os.path.join(self.pdir, "layers", "earth", "entities.json")
        with open(f, "rb") as fh:
            first = fh.read()
        os.utime(f, (1, 1))
        s = self.run_import()
        self.assertFalse(s["changed_anything"])
        self.assertIsNone(s["written"])
        self.assertEqual(s["total"], {"added": 0, "changed": 0, "unchanged": 14, "removed": 0})
        with open(f, "rb") as fh:
            self.assertEqual(fh.read(), first)
        self.assertEqual(os.stat(f).st_mtime, 1, "not even touched")

    def test_dry_run_writes_nothing(self):
        f = os.path.join(self.pdir, "layers", "earth", "entities.json")
        with open(f, "rb") as fh:
            before = fh.read()
        s = self.run_import(dry_run=True)
        self.assertTrue(s["changed_anything"])
        self.assertIsNone(s["written"])
        with open(f, "rb") as fh:
            self.assertEqual(fh.read(), before)

    def test_reimport_updates_only_tagged_entities(self):
        self.run_import()
        ents = entities_of(self.pdir)
        for e in ents:                                                   # the user's edits: a hand-made prop under the region, a moved water box
            if e["name"] == "lake_1":
                e["pos"] = [5, 1030, 5]
        ents.append({"id": "ent_000000000c01", "kind": "prop", "name": "my_rock", "parent": LID, "pos": [10, 0, 10], "yaw": 0, "props": {"asset": "models/rock.lod"}})
        write_json(os.path.join(self.pdir, "layers", "earth", "entities.json"), {"entities": ents})
        write_json(self.reg, region_source(shift=8.0))                   # the generator moved every border by 8 m
        s = self.run_import()
        self.assertEqual(s["kinds"]["region"]["changed"], 1)
        self.assertEqual(s["kinds"]["province"]["changed"], 2)
        self.assertEqual(s["kinds"]["restart_point"]["unchanged"], 3)
        self.assertEqual(s["total"]["added"] + s["total"]["removed"], 0)
        after = {e["name"]: e for e in entities_of(self.pdir)}
        self.assertEqual(after["my_rock"]["pos"], [10, 0, 10])
        self.assertEqual(after["lake_1"]["pos"], [5, 1030, 5])
        self.assertEqual(after["Region_T"]["props"]["center"], [-5000 + 27648, -3000 + 39936])
        self.assertEqual(after["Region_T"]["props"]["points"][0][0], -1000 + 8 + 27648)

    def test_city_left_out_is_pruned_and_kept_without_prune(self):
        self.run_import()
        s = self.run_import(cities=["alpha"], dry_run=True)
        self.assertEqual(s["kinds"]["group"]["removed"], 1)
        self.assertEqual(s["total"]["removed"], 5)
        s = self.run_import(cities=["alpha"], prune=False, dry_run=True)
        self.assertEqual(s["total"]["removed"], 0)
        s = self.run_import(cities=["alpha"])
        names = {e["name"] for e in entities_of(self.pdir)}
        self.assertNotIn("beta", names)
        self.assertNotIn("rp_beta", names)
        self.assertIn("alpha", names)
        self.assertIn("Region_T", names, "the regions are tagged 'earth' and in the source: untouched")

    def test_no_capitals_leaves_the_cities_alone(self):
        self.run_import()
        s = self.run_import(capitals=None, regions=self.reg)
        self.assertEqual(s["tags"], ["earth"])
        self.assertEqual(s["total"]["removed"], 0)
        self.assertIn("alpha", {e["name"] for e in entities_of(self.pdir)})

    def test_hand_owned_entity_is_left_as_it_is(self):
        self.run_import()
        ents = entities_of(self.pdir)
        for e in ents:
            if e["name"] == "alpha_b01":
                e["pos"] = [99, 0, 99]
                del e["gen"]                                             # the user took the tag off to keep their move
        write_json(os.path.join(self.pdir, "layers", "earth", "entities.json"), {"entities": ents})
        write_json(self.cap, dict(capitals_source(), entities=[dict(e, pos=[31, 0, 21]) if e["name"] == "alpha_b01" else e for e in capitals_source()["entities"]]))
        s = self.run_import()
        self.assertEqual(len(s["hand_owned"]), 1)
        self.assertEqual({e["name"]: e for e in entities_of(self.pdir)}["alpha_b01"]["pos"], [99, 0, 99])

    def test_hand_made_child_of_a_removed_entity_refuses(self):
        self.run_import()
        ents = entities_of(self.pdir)
        beta = next(e for e in ents if e["name"] == "beta")
        ents.append({"id": "ent_000000000c02", "kind": "prop", "name": "my_bench", "parent": beta["id"], "pos": [1, 0, 1], "yaw": 0, "props": {"asset": "models/b.lod"}})
        write_json(os.path.join(self.pdir, "layers", "earth", "entities.json"), {"entities": ents})
        f = os.path.join(self.pdir, "layers", "earth", "entities.json")
        with open(f, "rb") as fh:
            before = fh.read()
        s = self.run_import(cities=["alpha"])
        self.assertTrue(s["errors"])
        self.assertIsNone(s["written"])
        with open(f, "rb") as fh:
            self.assertEqual(fh.read(), before)

    def test_placeholders_stay_when_asked(self):
        s = self.run_import(replace_placeholders=False)
        self.assertEqual(s["placeholders_removed"], [])
        self.assertIn("region_europelook", [e["name"] for e in entities_of(self.pdir)])

    def test_name_clash_with_a_hand_made_region_refuses(self):
        ents = entities_of(self.pdir)
        ents.append({"id": "ent_000000000c03", "kind": "region", "name": "Region_T", "parent": LID, "pos": [0, 0, 0], "yaw": 0,
                     "props": {"label": "mine", "province": "P", "province_label": "P"}})
        write_json(os.path.join(self.pdir, "layers", "earth", "entities.json"), {"entities": ents})
        s = self.run_import(dry_run=True)
        self.assertTrue(any("Region_T" in e for e in s["errors"]), s["errors"])

    def test_entities_out_and_in(self):
        out = os.path.join(self.tmp, "copy.json")
        s = self.run_import(entities_out=out)
        self.assertEqual(s["written"], out)
        with open(out, encoding="utf-8") as fh:
            self.assertEqual(len(json.load(fh)["entities"]), 1 + 14)
        self.assertEqual(len(entities_of(self.pdir)), 3, "the project's own file is not touched")
        s = ei.import_earth(self.pdir, regions=self.reg, capitals=self.cap, entities_in=out, dry_run=True)
        self.assertFalse(s["changed_anything"])


class World(Base):
    def test_window_of_another_world_refuses(self):
        write_json(self.reg, dict(region_source(), window={"origin": [-16384, -16384], "size": 32768}))
        with self.assertRaises(ei.EarthImportError):
            ei.plan_import(self.pdir, regions=self.reg)

    def test_source_origin_for_a_window_layer(self):
        shutil.rmtree(self.pdir)
        self.pdir = make_project(self.tmp, entities=[], world=None, origin=[-16384, -8192])
        s = ei.import_earth(self.pdir, capitals=self.cap, cities=["alpha"], source_origin=[-8000, -5000])
        self.assertEqual(s["errors"], [])
        g = next(e for e in entities_of(self.pdir) if e["name"] == "alpha")
        self.assertEqual(g["pos"], [2000, 0, 2000])
        self.assertEqual(s["layer_origin"], [-16384, -8192])
        self.assertEqual(s["origin"], [-8000, -5000])

    def test_points_outside_the_layer_warn(self):
        shutil.rmtree(self.pdir)
        self.pdir = make_project(self.tmp, entities=[], origin=[-27648 + 32768, -39936 + 32768])        # the layer starts 8 cells in: the regions lie west / north of it
        s = ei.import_earth(self.pdir, regions=self.reg, dry_run=True)
        self.assertTrue(any("outside" in w for w in s["warnings"]), s["warnings"])

    def test_unknown_layer_and_nothing_to_import(self):
        with self.assertRaises(ei.EarthImportError):
            ei.plan_import(self.pdir, regions=self.reg, layer="nope")
        with self.assertRaises(ei.EarthImportError):
            ei.plan_import(self.pdir)


class Validator(unittest.TestCase):
    """A region with province children needs no province / province_label of its own (schema region.json: ignored then); without children it still does."""

    def project(self, with_children):
        tmp = tempfile.mkdtemp(prefix="earth_import_v_")
        self.addCleanup(shutil.rmtree, tmp, True)
        ents = [{"id": "ent_000000000d01", "kind": "region", "name": "Region_V", "parent": LID, "pos": [0, 0, 0], "yaw": 0, "props": {"label": "V"}}]
        if with_children:
            ents.append({"id": "ent_000000000d02", "kind": "province", "name": "Province_V", "parent": "ent_000000000d01", "pos": [0, 0, 0], "yaw": 0,
                         "props": {"label": "V", "points": square(100, 100, 50)}})
        return jp.Project(make_project(tmp, ents))

    def test_region_with_provinces(self):
        self.assertEqual(jp.validate(self.project(True)), [])

    def test_region_without_provinces_still_needs_its_own(self):
        err = jp.validate(self.project(False))
        self.assertEqual(sorted(e.split(": ")[-1] for e in err), ["props.province missing", "props.province_label missing"])


class Schema(unittest.TestCase):
    def test_names_and_center_are_declared(self):
        kinds = jp.load_schema()["kinds"]
        for kind, want in (("region", ("names", "center")), ("province", ("names", "center")), ("settlement", ("names",))):
            have = {p["name"]: p for p in kinds[kind]["props"]}
            for w in want:
                self.assertIn(w, have, "%s.%s" % (kind, w))
                self.assertTrue(have[w].get("optional"), "%s.%s optional" % (kind, w))
            self.assertEqual(have["names"]["type"], "dict")
        self.assertEqual({p["name"]: p for p in kinds["region"]["props"]}["center"]["type"], "vec2")


def roads_source(shift=0.0):
    """roads.json shaped like earth_roads' output: two roads that join (world frame, y = world road height), tagged earth_roads."""
    return {"format": "jc3proj-entities", "schema": 1, "gen": "earth_roads", "profile": "t", "window": dict(WORLD, name="t"), "frame": "world", "layer_parent": "$layer",
            "entities": [
                {"id": "ent_0000000000c1", "kind": "road", "name": "eu_0000", "parent": "$layer", "pos": [0, 0, 0], "yaw": 0, "gen": "earth_roads", "source": "A1",
                 "props": {"points": [[-6000.0 + shift, 1030.0, -3000.0], [-5500.0, 1031.5, -3000.0], [-5000.0, 1033.0, -3000.0]], "segments": 2, "closed": False,
                           "preset": "Asphalt 2 Lanes", "shoulder": 8.0}},
                {"id": "ent_0000000000c2", "kind": "road", "name": "eu_0001", "parent": "$layer", "pos": [0, 0, 0], "yaw": 0, "gen": "earth_roads", "source": "A2",
                 "props": {"points": [[-5000.0, 1033.0, -3000.0], [-4500.0, 1032.0, -2600.0], [-4000.0, 1031.0, -2200.0]], "segments": 2, "closed": False,
                           "preset": "Asphalt 2 Lanes", "shoulder": 8.0}}]}


class Roads(Base):
    """RD-7: roads in the importer: converted to the layer's frame, re-imported by the earth_roads tag, a hand-drawn road never touched."""

    def setUp(self):
        super().setUp()
        self.rds = os.path.join(self.tmp, "roads.json")
        write_json(self.rds, roads_source())

    def plan(self, **kw):
        kw.setdefault("roads", self.rds)
        kw.setdefault("regions", None)
        kw.setdefault("capitals", None)
        return ei.import_earth(self.pdir, **kw)

    def test_convert(self):
        out = ei.convert_roads(roads_source(), LID, (ORIGIN[0], ORIGIN[1]))
        self.assertEqual([e["parent"] for e in out], [LID, LID])
        self.assertEqual(out[0]["props"]["points"][0], [-6000 - ORIGIN[0], 1030.0, -3000 - ORIGIN[1]])        # x / z in the layer frame, y stays
        self.assertEqual(out[0]["gen"], "earth_roads")
        self.assertEqual(roads_source()["entities"][0]["props"]["points"][0], [-6000.0, 1030.0, -3000.0])    # the source is not modified

    def test_import_and_reimport(self):
        s = self.plan()
        self.assertEqual(s["errors"], [])
        self.assertEqual(s["kinds"]["road"]["added"], 2)
        self.assertEqual(s["sources"], {"roads": self.rds})
        ents = entities_of(self.pdir)
        self.assertEqual([e["name"] for e in ents if e["kind"] == "road"], ["eu_0000", "eu_0001"])
        self.assertEqual(sum(1 for e in ents if e["kind"] == "water_box"), 1)                                 # hand-made kept
        self.assertFalse(self.plan()["changed_anything"])                                                    # idempotent
        write_json(self.rds, roads_source(shift=50.0))                                                       # the network changed
        s = self.plan()
        self.assertEqual((s["kinds"]["road"]["changed"], s["kinds"]["road"]["unchanged"]), (1, 1))

    def test_hand_drawn_road_is_never_touched(self):
        self.plan()
        ents = entities_of(self.pdir)
        mine = {"id": "ent_00000000d001", "kind": "road", "name": "my_road", "parent": LID, "pos": [0, 0, 0], "yaw": 0,
                "props": {"points": [[100.0, 1030.0, 100.0], [900.0, 1030.0, 100.0]], "segments": 1, "closed": False, "preset": "Asphalt 2 Lanes", "shoulder": 8.0}}
        write_json(os.path.join(self.pdir, "layers", "earth", "entities.json"), {"entities": ents + [mine]})
        doc = roads_source()
        doc["entities"] = doc["entities"][:1]                                                                # the second road is gone from the network
        write_json(self.rds, doc)
        s = self.plan()
        self.assertEqual((s["kinds"]["road"]["removed"], s["kinds"]["road"]["unchanged"]), (1, 1))
        names = [e["name"] for e in entities_of(self.pdir) if e["kind"] == "road"]
        self.assertEqual(sorted(names), ["eu_0000", "my_road"])
        s = self.plan(prune=False, dry_run=True)
        self.assertEqual(s["kinds"]["road"].get("removed", 0), 0)

    def test_points_outside_the_layer_warn(self):
        pdir = make_project(os.path.join(self.tmp, "small"), origin=[-27648 + 4096 * 15, -39936 + 4096 * 15])     # a project whose layer is the last cell
        s = ei.import_earth(pdir, dry_run=True, roads=self.rds, regions=None, capitals=None)
        self.assertEqual(s["errors"], [])
        self.assertTrue(any("outside" in w for w in s["warnings"]))

    def test_sources_list_the_roads(self):
        root = os.path.join(self.tmp, "earth")
        d = os.path.join(root, "t")
        os.makedirs(d)
        shutil.copy(self.rds, os.path.join(d, "roads.json"))
        row = ei.sources_for_world(WORLD, root)[0]
        self.assertEqual((row["roads"]["roads"], row["regions"], row["capitals"]), (2, None, None))
        self.assertGreater(row["roads"]["km"], 1.5)

    def test_cli_no_roads(self):
        import subprocess
        out = os.path.join(self.tmp, "plan.json")
        r = subprocess.run([sys.executable, "-E", "-P", os.path.join(HERE, "earth_import.py"), self.pdir, "--regions", self.reg, "--no-capitals", "--roads", self.rds, "--no-roads",
                            "--dry-run", "--plan-out", out, "--json"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out, encoding="utf-8") as fh:
            plan = json.load(fh)
        self.assertEqual(sum(1 for e in plan["entities"] if e["kind"] == "road"), 0)


class RestartFollow(Base):
    """2026-11-03 (rd-pilot finding 2): a road's bank buries a restart point with a fixed height. While the layer has a road, the restart points the importer
    owns follow the ground (`ground` on, y 0.3), whichever of the regions and the roads this run brings; the user's own points are never touched, only said."""

    def setUp(self):
        super().setUp()
        self.rds = os.path.join(self.tmp, "roads.json")
        write_json(self.rds, roads_source())

    def go(self, regions=True, roads=True, capitals=False, **kw):
        return ei.import_earth(self.pdir, regions=self.reg if regions else None, capitals=self.cap if capitals else None, roads=self.rds if roads else None, **kw)

    def rp(self, name="rp_aaa"):
        return next(e for e in entities_of(self.pdir) if e["name"] == name)

    def test_no_road_no_change_to_the_points(self):
        s = self.go(roads=False)
        p = self.rp()
        self.assertEqual((p["props"]["ground"], p["pos"][1]), (False, 1031.3))
        self.assertEqual(s["restart_follow"], {"points": 0, "switched": 0})

    def test_regions_and_roads_in_one_run(self):
        s = self.go(capitals=True)
        self.assertEqual(s["errors"], [])
        p = self.rp()
        self.assertEqual((p["props"]["ground"], p["pos"]), (True, [-6100 + 27648, 0.3, -3050 + 39936]))
        self.assertEqual(p["props"]["ground_m"], 7.0, "the generator's own props stay")
        self.assertEqual(s["restart_follow"], {"points": 1, "switched": 1})
        cap = self.rp("rp_alpha")
        self.assertEqual((cap["gen"], cap["props"]["ground"], cap["pos"][1]), ("earth_capitals", True, 0.3), "a capital's point followed the ground already")
        again = self.go(capitals=True)
        self.assertFalse(again["changed_anything"], "idempotent")
        self.assertEqual(again["restart_follow"], {"points": 1, "switched": 0})

    def test_roads_after_regions_switch_the_points_already_there(self):
        self.go(roads=False)
        self.assertFalse(self.rp()["props"]["ground"])
        s = self.go(regions=False)                                  # only the roads this time
        self.assertEqual(s["kinds"]["road"]["added"], 2)
        self.assertEqual(s["kinds"]["restart_point"]["changed"], 1)
        self.assertTrue(s["changed_anything"])
        p = self.rp()
        self.assertEqual((p["props"]["ground"], p["pos"][1]), (True, 0.3))
        self.assertEqual(s["restart_follow"], {"points": 1, "switched": 1})
        self.assertFalse(self.go(regions=False)["changed_anything"])
        self.assertFalse(self.go()["changed_anything"], "the regions again, with the roads in the layer: the same")

    def test_regions_after_roads(self):
        self.go(regions=False)
        s = self.go(roads=False)                                     # the roads are in the layer, this run only brings the regions
        self.assertEqual(s["kinds"]["restart_point"]["added"], 1)
        p = self.rp()
        self.assertEqual((p["props"]["ground"], p["pos"][1]), (True, 0.3))

    def test_roads_gone_the_points_are_fixed_again(self):
        self.go()
        ents = [e for e in entities_of(self.pdir) if e["kind"] != "road"]
        write_json(os.path.join(self.pdir, "layers", "earth", "entities.json"), {"entities": ents})
        s = self.go(roads=False)
        self.assertEqual(s["kinds"]["restart_point"]["changed"], 1)
        p = self.rp()
        self.assertEqual((p["props"]["ground"], p["pos"][1]), (False, 1031.3))

    def test_the_users_point_is_never_touched_only_said(self):
        self.go(roads=False)
        prov = next(e for e in entities_of(self.pdir) if e["name"] == "Province_AAA")
        mine = {"id": "ent_00000000e001", "kind": "restart_point", "name": "mine_near", "parent": prov["id"], "pos": [21648 + 200, 1031.0, 36936], "yaw": 0,
                "props": {"ground": False}}
        far = dict(mine, id="ent_00000000e002", name="mine_far", pos=[21648 + 3000, 1031.0, 36936])
        ontop = dict(mine, id="ent_00000000e003", name="mine_ground", pos=[21648 + 100, 0.3, 36936], props={"ground": True})
        write_json(os.path.join(self.pdir, "layers", "earth", "entities.json"), {"entities": entities_of(self.pdir) + [mine, far, ontop]})
        s = self.go(regions=False)
        w = [x for x in s["warnings"] if "keep a fixed height" in x]
        self.assertEqual(len(w), 1, s["warnings"])
        self.assertIn("mine_near", w[0])
        self.assertNotIn("mine_far", w[0])
        self.assertNotIn("mine_ground", w[0])
        self.assertEqual(self.rp("mine_near")["props"]["ground"], False)
        self.assertEqual(self.rp("mine_near")["pos"], mine["pos"])
        self.assertEqual(s["errors"], [])
        self.assertEqual([x for x in self.go(regions=False)["warnings"] if "keep a fixed height" in x], [], "said once, with the run that brought the roads")

    def test_nearest_road_follows_parents_and_yaw(self):
        g = {"id": "ent_00000000f001", "kind": "group", "name": "g", "parent": LID, "pos": [1000, 0, 1000], "yaw": 90, "props": {}}
        road = {"id": "ent_00000000f002", "kind": "road", "name": "r", "parent": g["id"], "pos": [0, 0, 0], "yaw": 0, "props": {"points": [[0, 5, 0], [100, 5, 0]]}}
        pt = {"id": "ent_00000000f003", "kind": "restart_point", "name": "p", "parent": LID, "pos": [1000, 0, 950], "yaw": 0, "props": {}}
        d = ei.nearest_road_m([g, road, pt], LID, [pt["id"]])
        # yaw 90 turns local +X to -Z: the road runs from (1000, 1000) to (1000, 900); the point (1000, 950) is on it
        self.assertAlmostEqual(d[pt["id"]], 0.0, places=6)
        pt2 = dict(pt, id="ent_00000000f004", pos=[1030, 0, 1100])
        self.assertAlmostEqual(ei.nearest_road_m([g, road, pt2], LID, [pt2["id"]])[pt2["id"]], math.hypot(30, 100), places=6)
        self.assertEqual(ei.nearest_road_m([pt], LID, [pt["id"]])[pt["id"]], math.inf)


class DialogSupport(Base):
    """What the Earth dialog (godot/editor/ui/earth_import_dialog.gd) asks of the importer: which sources fit a world, the plan as a file for the
    editor to apply in memory, the place index."""

    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, "earth")
        d = os.path.join(self.root, "t")
        os.makedirs(d)
        shutil.copy(self.reg, os.path.join(d, "regions.json"))
        shutil.copy(self.cap, os.path.join(d, "capitals.json"))
        other = os.path.join(self.root, "other")
        os.makedirs(other)
        doc = region_source()
        doc["window"] = {"size": 32768.0, "origin": [-16384.0, -16384.0]}
        write_json(os.path.join(other, "regions.json"), doc)
        write_json(os.path.join(other, "capitals.json"), {"format": "nope"})

    def test_sources_for_a_world(self):
        got = ei.sources_for_world(WORLD, self.root)
        self.assertEqual([g["profile"] for g in got], ["t"])
        g = got[0]
        self.assertEqual((g["regions"]["regions"], g["regions"]["provinces"], g["regions"]["restart_points"]), (1, 2, 1))
        self.assertEqual([c["key"] for c in g["capitals"]["cities"]], ["alpha", "beta"])
        c = g["capitals"]["cities"][0]
        self.assertEqual((c["name"], c["iso"], c["buildings"], c["chaos"], c["x"], c["z"]), ("alpha", "AAA", 1, 1, -6000.0, -3000.0))
        self.assertEqual([g["profile"] for g in ei.sources_for_world({"size": 32768, "origin": [-16384, -16384]}, self.root)], ["other"])
        self.assertEqual(ei.sources_for_world({"size": 16384, "origin": [0, 0]}, self.root), [])
        self.assertEqual(ei.sources_for_world(WORLD, os.path.join(self.tmp, "no_such_folder")), [])

    def test_place_index(self):
        pl = ei.places_from(region_source(), capitals_source())
        by = {p["name"]: p for p in pl}
        self.assertEqual([p["kind"] for p in pl], ["region", "province", "province", "city", "city"])
        self.assertEqual((by["Aaa"]["x"], by["Aaa"]["z"], by["Aaa"]["iso"], by["Aaa"]["parent"]), (-6000.0, -3000.0, "AAA", "T"))
        self.assertEqual((by["alpha"]["kind"], by["alpha"]["x"], by["alpha"]["iso"]), ("city", -6000.0, "AAA"))
        self.assertEqual(by["T"]["names"]["fr"], "Pays")
        self.assertEqual(by["Aaa"]["bbox"], [-7000.0, -4000.0, -5000.0, -2000.0])        # the outline of the border points (world x / z)
        self.assertEqual(by["alpha"]["bbox"], [-6600.0, -3600.0, -5400.0, -2400.0])      # a city: 600 m around its site
        self.assertEqual(ei.places_from(), [])

    def test_write_places(self):
        path = ei.write_places("t", self.root)
        self.assertTrue(path.endswith(os.path.join("t", "places.json")))
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual((doc["format"], doc["version"], doc["profile"], len(doc["places"])), ("earth-places", ei.PLACES_VERSION, "t", 5))
        self.assertEqual(sorted(doc["stamps"]), ["capitals", "regions"])
        self.assertEqual(doc["window"]["size"], 65536)
        self.assertIsNone(ei.write_places("nothing_here", self.root))
        # the index file is not mistaken for a source
        self.assertEqual([g["profile"] for g in ei.sources_for_world(WORLD, self.root)], ["t"])

    def run_cli(self, *args):
        import subprocess
        r = subprocess.run([sys.executable, "-E", "-P", os.path.join(HERE, "earth_import.py")] + list(args), capture_output=True, text=True, encoding="utf-8")
        return r.returncode, r.stdout, r.stderr

    def test_cli_plan_out_from_unsaved_entities(self):
        """The editor's way: its in-memory layer as --entities-in, the whole new list back as --plan-out; nothing is written to the project."""
        with open(os.path.join(self.pdir, "layers", "earth", "entities.json"), "rb") as fh:
            before = fh.read()
        mem = os.path.join(self.tmp, "mem.json")
        write_json(mem, {"entities": entities_of(self.pdir) + [{"id": "ent_00000000hand", "kind": "water_box", "name": "mine", "parent": LID, "pos": [5, 1030, 5],
                                                              "yaw": 0, "props": {"size": [10, 10], "depth": 3}}]})
        out = os.path.join(self.tmp, "plan.json")
        code, so, se = self.run_cli(self.pdir, "--regions", self.reg, "--capitals", self.cap, "--cities", "alpha", "--dry-run", "--entities-in", mem, "--plan-out", out, "--json")
        self.assertEqual(code, 0, se)
        plan = json.load(open(out, encoding="utf-8"))
        s = plan["summary"]
        self.assertEqual(json.loads(so)["total"], s["total"])
        self.assertTrue(s["changed_anything"] and not s["errors"] and s["written"] is None)
        ids = [e["id"] for e in plan["entities"]]
        self.assertIn("ent_00000000hand", ids)                     # hand-made, kept
        self.assertEqual(sum(1 for e in plan["entities"] if e.get("gen") == "earth_capitals"), 5)   # one city: group, settlement, building, prop, restart point
        with open(os.path.join(self.pdir, "layers", "earth", "entities.json"), "rb") as fh:
            self.assertEqual(fh.read(), before)
        # applying the plan in memory and planning again from it: nothing left to do (what the dialog shows after Import)
        write_json(mem, {"entities": plan["entities"]})
        code, so, se = self.run_cli(self.pdir, "--regions", self.reg, "--capitals", self.cap, "--cities", "alpha", "--dry-run", "--entities-in", mem, "--json")
        self.assertEqual(code, 0, se)
        self.assertFalse(json.loads(so)["changed_anything"])

    def test_cli_info_and_places(self):
        code, so, se = self.run_cli(self.pdir, "--info")
        self.assertEqual(code, 0, se)
        info = json.loads(so)
        self.assertEqual(info["world"]["size"], 65536)
        self.assertIsInstance(info["sources"], list)
        code, so, se = self.run_cli("--places", "--profile", "no_such_profile_xyz")
        self.assertNotEqual(code, 0)
        self.assertIn("no regions.json", se)


@unittest.skipUnless(os.path.exists(os.path.join(WS, "build", "earth", "europe65", "regions.json")) and
                     os.path.exists(os.path.join(WS, "build", "earth", "europe65", "capitals.json")), "no build/earth/europe65")
class RealSources(unittest.TestCase):
    """The real Europe sources into a stub project of Europe's shape: every entity lands inside the 16 x 16 cells, the project validates, a re-import is empty."""

    def test_everything(self):
        tmp = tempfile.mkdtemp(prefix="earth_import_r_")
        self.addCleanup(shutil.rmtree, tmp, True)
        pdir = make_project(tmp)
        s = ei.import_earth(pdir, regions="default", capitals="default")
        self.assertEqual(s["errors"], [])
        self.assertEqual(s["warnings"], [])
        k = {n: c["added"] for n, c in s["kinds"].items()}
        self.assertEqual((k["region"], k["province"], k["group"], k["settlement"]), (5, 57, 4, 4))
        self.assertEqual(k["restart_point"], 55 + 4)
        self.assertEqual(s["placeholders_removed"], list(ei.PLACEHOLDERS))
        again = ei.import_earth(pdir, regions="default", capitals="default")
        self.assertFalse(again["changed_anything"])
        ents = entities_of(pdir)
        self.assertEqual(sum(1 for e in ents if e["kind"] == "water_box"), 1)
        reg = [e for e in ents if e["kind"] == "region"]
        xs = [p[0] for e in reg for p in e["props"]["points"]]
        zs = [p[2] for e in reg for p in e["props"]["points"]]
        self.assertTrue(0 <= min(xs) and max(xs) <= 65536 and 0 <= min(zs) and max(zs) <= 65536)
        self.assertEqual(len({e["id"] for e in ents}), len(ents))


REAL_ROADS = next((p for p in (os.path.join(WS, "build", "earth", "europe65", "roads.json"), os.path.join(WS, "build", "overnight", "rd-net", "tierM", "roads.json")) if os.path.exists(p)), None)


@unittest.skipUnless(REAL_ROADS, "no roads.json (RD-6)")
class RealRoads(unittest.TestCase):
    """The real tier M network (RD-6) into a Europe-shaped stub project: every road lands inside the 16 x 16 cells, the project validates, a re-import is empty."""

    def test_the_network(self):
        tmp = tempfile.mkdtemp(prefix="earth_import_rr_")
        self.addCleanup(shutil.rmtree, tmp, True)
        pdir = make_project(tmp)
        s = ei.import_earth(pdir, roads=REAL_ROADS, regions=None, capitals=None)
        self.assertEqual(s["errors"], [])
        self.assertEqual(s["warnings"], [])
        with open(REAL_ROADS, encoding="utf-8") as fh:
            n = sum(1 for e in json.load(fh)["entities"] if e["kind"] == "road")
        self.assertEqual(s["kinds"]["road"]["added"], n)
        self.assertGreater(n, 100)
        self.assertFalse(ei.import_earth(pdir, roads=REAL_ROADS, regions=None, capitals=None)["changed_anything"])
        ents = entities_of(pdir)
        self.assertEqual(len({e["name"] for e in ents if e["kind"] == "road"}), n)
        xs = [p[0] for e in ents if e["kind"] == "road" for p in e["props"]["points"]]
        self.assertTrue(0 <= min(xs) and max(xs) <= 65536)


@unittest.skipUnless(REAL_ROADS, "no roads.json (RD-6)")
class RealRestartFollow(unittest.TestCase):
    """rd-pilot finding 2 on the real data: the real regions (55 restart points) and the real tier M network in a Europe-shaped stub, in every order."""

    def project(self):
        tmp = tempfile.mkdtemp(prefix="earth_import_rf_")
        self.addCleanup(shutil.rmtree, tmp, True)
        return make_project(tmp)

    def earth_points(self, pdir):
        return [e for e in entities_of(pdir) if e["kind"] == "restart_point" and e.get("gen") == "earth"]

    def test_both_in_one_run_and_every_order(self):
        for order in ("together", "regions_first", "roads_first"):
            pdir = self.project()
            if order == "together":
                s = ei.import_earth(pdir, regions="default", capitals="default", roads=REAL_ROADS)
            elif order == "regions_first":
                s0 = ei.import_earth(pdir, regions="default", capitals="default", roads=None)
                self.assertEqual(s0["restart_follow"]["points"], 0)
                self.assertTrue(all(not e["props"]["ground"] for e in self.earth_points(pdir)), "installed state: fixed heights")
                s = ei.import_earth(pdir, regions=None, capitals=None, roads=REAL_ROADS)
                self.assertEqual(s["kinds"]["restart_point"]["changed"], 55, "the roads switch the points already in the layer")
            else:
                ei.import_earth(pdir, regions=None, capitals=None, roads=REAL_ROADS)
                s = ei.import_earth(pdir, regions="default", capitals="default", roads=None)
            self.assertEqual(s["errors"], [], order)
            pts = self.earth_points(pdir)
            self.assertEqual(len(pts), 55, order)
            self.assertTrue(all(e["props"]["ground"] is True and e["pos"][1] == 0.3 for e in pts), order)
            self.assertEqual(s["restart_follow"]["points"], 55, order)
            self.assertEqual([w for w in s["warnings"] if "fixed height" in w], [], order)
            for e in pts:                                                 # x / z in the layer, inside it
                self.assertTrue(0 < e["pos"][0] < 65536 and 0 < e["pos"][2] < 65536, e["name"])
            self.assertFalse(ei.import_earth(pdir, regions="default", capitals="default", roads=REAL_ROADS)["changed_anything"], order + ": a re-import changes nothing")
            caps = [e for e in entities_of(pdir) if e["kind"] == "restart_point" and e.get("gen") == "earth_capitals"]
            self.assertEqual(len(caps), 4, order)

    def test_the_pilots_three_points_are_near_the_network(self):
        """Switzerland (87 m deeper), Italy (26 m) and Luxembourg (34 m, no error at all) of rp_baked_check.py lie 65 / 169 / 11 m from a tier M road centre line."""
        pdir = self.project()
        ei.import_earth(pdir, regions="default", capitals=None, roads=REAL_ROADS)
        ents = entities_of(pdir)
        ids = {e["name"]: e["id"] for e in ents if e["name"] in ("rp_lux", "rp_che", "rp_ita")}
        d = ei.nearest_road_m(ents, next(e for e in ents if e["kind"] == "region")["parent"], list(ids.values()))
        by = {n: d[i] for n, i in ids.items()}
        self.assertLess(by["rp_lux"], 30)
        self.assertLess(by["rp_che"], 100)
        self.assertLess(by["rp_ita"], 250)


def make_fixture(out):
    """For godot/editor/tests/run_ei_tests.gd: OUT/t.jc3proj (Europe's world, the placeholder region and a hand-made lake) and OUT/earth/t/{regions,capitals}.json
    (the synthetic sources). The suite points JC3_EARTH_ROOT at OUT/earth."""
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(os.path.join(out, "earth", "t"))
    write_json(os.path.join(out, "earth", "t", "regions.json"), region_source())
    write_json(os.path.join(out, "earth", "t", "capitals.json"), capitals_source())
    write_json(os.path.join(out, "earth", "t", "roads.json"), roads_source())
    print(make_project(out))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fixture":
        make_fixture(sys.argv[2])
    else:
        unittest.main()
