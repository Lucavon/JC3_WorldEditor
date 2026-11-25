"""Offline tests for O4 (streaming control: per-entity location / grid buckets, near / far distances, statics near / far
bundle, persistent locations, building distances). From workspace/:  python -m unittest tools.editor.test_o4

Units need nothing; the writer runs read vanilla data through build/assets.db (no game, no dropzone).
"""
import json
import os
import shutil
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
import propfile  # noqa: E402
import statics_place as sp  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402
from steps import props as props_step  # noqa: E402
from steps.context import StepError  # noqa: E402

HX = op.HX
NEAR, FAR = HX("near_load_distance"), HX("far_load_distance")
FOLDER = "locations/world_locations/o4_test/"
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"
BENCH = "models/jc_environments/structures/rural/elements/parkprops/rural_parkprops_bench_01.lod"
CRATE = "models/jc_environments/props/military/ammo_caches/ammo_caches_cache_02_crate.lod"


def row(near=600.0, far=1100.0):
    return {"values": {NEAR: (2, near), FAR: (2, far), "ABFB1DC7": (5, [0.0, 0.0, 0.0]), "B37D021F": (5, [10.0, 10.0, 10.0]),
                       HX("file"): (3, FOLDER + "x")}, "children": {}}


class Schema(unittest.TestCase):
    def setUp(self):
        self.k = jc3proj.load_schema()["kinds"]

    def by(self, kind):
        return {p["name"]: p for p in self.k[kind]["props"]}

    def test_streaming_props(self):
        for kind, names in (("prop", ("location", "location_grid", "near_distance", "persistent")),
                            ("light", ("location", "location_grid", "near_distance", "persistent")),
                            ("static", ("location", "location_grid", "near_distance", "far_distance", "bundle")),
                            ("building", ("distances", "near_distance", "far_distance"))):
            by = self.by(kind)
            for n in names:
                self.assertIn(n, by, (kind, n))
                self.assertEqual(by[n].get("group"), "Streaming", (kind, n))
                self.assertTrue(by[n].get("optional"), (kind, n))
                self.assertGreater(len(by[n]["tooltip"]), 40, (kind, n))

    def test_bundle_options_are_the_writer_sides(self):
        by = self.by("static")
        self.assertEqual({o["value"] for o in by["bundle"]["options"]}, set(sp.SIDES))
        self.assertEqual(by["bundle"]["default"], "far")

    def test_distances_options(self):
        by = self.by("building")
        self.assertEqual({o["value"] for o in by["distances"]["options"]}, {"source", "rule"})
        self.assertEqual(by["distances"]["default"], "source")


class Distances(unittest.TestCase):
    def test_absent_leaves_the_row_alone(self):
        e = row()
        before = json.dumps(e, sort_keys=True)
        op.set_distances(e)
        self.assertEqual(json.dumps(e, sort_keys=True), before)

    def test_near_only_far_follows_the_vanilla_rule(self):
        e = op.set_distances(row(), near=300)
        self.assertEqual(e["values"][NEAR], (2, 300.0))
        self.assertEqual(e["values"][FAR], (2, 800.0))

    def test_far_only_keeps_near(self):
        e = op.set_distances(row(), far=3000)
        self.assertEqual(e["values"][NEAR], (2, 600.0))
        self.assertEqual(e["values"][FAR], (2, 3000.0))

    def test_far_below_near_refused(self):
        with self.assertRaises(SystemExit):
            op.set_distances(row(), far=500)
        with self.assertRaises(SystemExit):
            op.set_distances(row(), near=900, far=800)

    def test_default_rule_is_bitwise_the_old_formula(self):
        # byte identity of default builds: near = r + 500, far = r + 1000 evaluated exactly as before O4
        lo, hi = np.array([-11000.3, 1.7, 5000.1]), np.array([-10421.9, 88.2, 5733.4])
        e = op.world_entry("locations/world_locations/world_roads/region_02_roads", FOLDER + "x", lo, hi, 3)
        r = float(np.linalg.norm(hi - lo)) / 2
        self.assertEqual(e["values"][NEAR][1], r + 500)
        self.assertEqual(e["values"][FAR][1], r + 1000)

    def test_building_rule_and_source(self):
        lo, hi = np.array([0.0, 0.0, 0.0]), np.array([30.0, 10.0, 40.0])
        e = row(1089.0, 1589.0)
        lc.stream_distances(e, {"name": "b"}, lo, hi)
        self.assertEqual(e["values"][NEAR][1], 1089.0)
        lc.stream_distances(e, {"name": "b", "distances": "rule"}, lo, hi)
        r = float(np.linalg.norm(hi - lo)) / 2
        self.assertAlmostEqual(e["values"][NEAR][1], r + 500)
        self.assertAlmostEqual(e["values"][FAR][1], r + 1000)
        e = row(1089.0, 1589.0)
        lc.stream_distances(e, {"name": "b", "far_distance": 3000}, lo, hi)
        self.assertEqual((e["values"][NEAR][1], e["values"][FAR][1]), (1089.0, 3000.0))
        with self.assertRaises(SystemExit):
            lc.stream_distances(row(), {"name": "b", "distances": "far"}, lo, hi)

    def test_warnings(self):
        e = row(5.0, 600.0)
        w = op.stream_warnings(FOLDER + "my_roads", e)
        self.assertTrue(any("half diagonal" in x for x in w))
        self.assertTrue(any("_roads" in x for x in w))
        self.assertEqual(op.stream_warnings(FOLDER + "quiet", row()), [])


class Buckets(unittest.TestCase):
    def test_default_and_named(self):
        objs = [{"a": 1}, {"a": 2, "location": "x"}, {"a": 3}]
        b = op.buckets(objs, "island_props")
        self.assertEqual(list(b), ["island_props", "x"])
        self.assertEqual([o["a"] for o in b["island_props"]], [1, 3])

    def test_bad_name(self):
        with self.assertRaises(SystemExit):
            op.buckets([{"location": "Bad Name"}], "d")

    def test_settings(self):
        s = op.stream_settings([{"near_distance": 300}, {"near_distance": 700}, {}], "x")
        self.assertEqual((s["near"], s["far"], s["persistent"]), (700.0, None, False))
        self.assertTrue(op.stream_settings([{}, {"persistent": True}], "x")["persistent"])
        with self.assertRaises(SystemExit):
            op.stream_settings([{"persistent": True, "near_distance": 100}], "x")
        with self.assertRaises(SystemExit):
            op.stream_settings([{"near_distance": 0}], "x")


class Frame:
    def __init__(self, x, z):
        self.pos = (x, 0.0, z)


class FakeBuild:
    def __init__(self, ents, loc=None):
        self.ents, self.loc = ents, loc or {}

    def of(self, *kinds):
        return [e for e in self.ents if e["kind"] in kinds]


def ent(kind, name, x=0.0, z=0.0, **props):
    return {"kind": kind, "name": name, "props": props, "world": Frame(x, z)}


class StepBuckets(unittest.TestCase):
    def test_grid_suffix(self):
        # world corner -16384: x -12288 + 100 -> cell 8 of 512 m; z 4096 + 700 -> cell 41
        f = ent("prop", "p", -12188.0, 4796.0, location="cells", location_grid=512)
        self.assertEqual(props_step.bucket(f, "island_props"), "cells_8x41")
        self.assertEqual(props_step.bucket(ent("prop", "q", 0, 0), "island_props"), "island_props")
        self.assertEqual(props_step.bucket(ent("prop", "q", -12188.0, 4796.0, location_grid=1024), "island_props"),
                         "island_props_4x20")

    def test_grid_too_small(self):
        with self.assertRaises(StepError):
            props_step.bucket(ent("prop", "p", 0, 0, location_grid=-5), "d")

    def test_clash_refused(self):
        b = FakeBuild([ent("prop", "p", location="shared"), ent("static", "s", location="shared")])
        with self.assertRaises(StepError):
            props_step.check_locations(b)
        b = FakeBuild([ent("building", "island_church"), ent("prop", "p", location="island_church")])
        with self.assertRaises(StepError):
            props_step.check_locations(b)
        props_step.check_locations(FakeBuild([ent("prop", "p", location="a"), ent("static", "s", location="b")]))

    def test_objects_spec_unchanged_without_streaming(self):
        # the props step adds "location" only when it differs from the layer default (default projects keep their bytes)
        class W:
            pos, yaw, tilted = (1.0, 0.0, 2.0), 0.0, False

            def spec(self, num):
                return {"yaw": 0}
        b = FakeBuild([{"kind": "prop", "name": "p", "props": {"asset": CRATE}, "world": W()}])
        self.assertNotIn("location", props_step.objects(b)[0])
        b = FakeBuild([{"kind": "prop", "name": "p", "props": {"asset": CRATE, "location": "x", "location_grid": None},
                        "world": W()}])
        o = props_step.objects(b)[0]
        self.assertEqual(o["location"], "x")
        self.assertNotIn("location_grid", o)


def read_index(out):
    return propfile.Reader(open(os.path.join(out, INDEX), "rb").read()).node()["children"]


@unittest.skipUnless(os.path.exists(op.DB), "needs build/assets.db")
class Writers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="o4_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def spec(self, name, objs):
        p = os.path.join(self.tmp, name + ".json")
        json.dump({"name": name, "folder": FOLDER, "index": INDEX, "objects": objs}, open(p, "w"))
        out = os.path.join(self.tmp, name, "stage")
        os.makedirs(out, exist_ok=True)
        return p, out

    def test_props_buckets_and_persistent(self):
        objs = [{"asset": CRATE, "pos": [-12000.0, 100.0, 5000.0]},
                {"asset": CRATE, "pos": [-11000.0, 100.0, 5000.0], "location": "far_crate", "near_distance": 1500},
                {"asset": CRATE, "pos": [-11500.0, 100.0, 5000.0], "location": "always", "persistent": True},
                {"kind": "light", "pos": [-11001.0, 102.0, 5000.0], "location": "far_crate"}]
        p, out = self.spec("t_props", objs)
        op.build(p, out)
        rows = {v["values"][HX("file")][1].rsplit("/", 1)[1]: v["values"] for v in read_index(out).values()}
        self.assertEqual(set(rows), {"t_props", "far_crate", "always"})
        self.assertEqual(rows["far_crate"][NEAR][1], 1500.0)
        self.assertEqual(rows["far_crate"][FAR][1], 2000.0)
        self.assertEqual(rows["always"][HX("location_type")][1], 2)
        self.assertEqual(rows["always"][HX("extensions")][1], ".bl")
        self.assertEqual(rows["t_props"][HX("location_type")][1], 0)
        bl = os.path.join(out, FOLDER + "always.bl")
        self.assertTrue(os.path.exists(bl) and os.path.exists(bl + ".toc"))
        ents = sarc_entries(open(bl, "rb").read())
        self.assertEqual(ents[-1][0], FOLDER + "always.blo")
        self.assertEqual(op.toc_bytes(ents), open(bl + ".toc", "rb").read())
        # each location's AABB is its own content's
        lo = rows["far_crate"]["ABFB1DC7"][1]
        self.assertGreater(lo[0], -11010)

    def test_statics_near_bundle(self):
        objs = [{"asset": BENCH, "pos": [-12000.0, 100.0, 5000.0], "collision": "none"},
                {"asset": BENCH, "pos": [-11990.0, 100.0, 5000.0], "collision": "none", "bundle": "near",
                 "location": "t_detail", "near_distance": 250}]
        p, out = self.spec("t_statics", objs)
        sp.build(p, out)
        for name, side in (("t_statics", ".fl"), ("t_detail", ".nl")):
            nl = {n: o for n, o, _ in sarc_entries(open(os.path.join(out, FOLDER + name + ".nl"), "rb").read())}
            fl = {n: o for n, o, _ in sarc_entries(open(os.path.join(out, FOLDER + name + ".fl"), "rb").read())}
            mine, other = (fl, nl) if side == ".fl" else (nl, fl)
            self.assertIn(BENCH, mine, name)
            self.assertNotIn(BENCH, other, name)
            data = open(os.path.join(out, FOLDER + name + ".nl"), "rb").read()
            o = sarc_entries(data)
            m = {n: (off, s) for n, off, s in o}[FOLDER + name + ".nl.mdic"]
            mdic = lc.mdic_parse(data[m[0]:m[0] + m[1]])
            self.assertEqual(len(mdic["idx"]), 1 if side == ".nl" else 0, name)
        rows = {v["values"][HX("file")][1].rsplit("/", 1)[1]: v["values"] for v in read_index(out).values()}
        self.assertEqual(rows["t_detail"][NEAR][1], 250.0)
        self.assertEqual(rows["t_detail"][FAR][1], 750.0)
        self.assertEqual(rows["t_statics"][NEAR][1], rows["t_statics"][NEAR][1])
        self.assertEqual(rows["t_detail"][HX("extensions")][1], ".nl .fl")

    def test_statics_persistent_refused(self):
        p, out = self.spec("t_sp", [{"asset": BENCH, "pos": [0.0, 0.0, 0.0], "collision": "none", "persistent": True}])
        with self.assertRaises(SystemExit):
            sp.build(p, out)

    def test_statics_bad_bundle(self):
        p, out = self.spec("t_sb", [{"asset": BENCH, "pos": [0.0, 0.0, 0.0], "collision": "none", "bundle": "both"}])
        with self.assertRaises(SystemExit):
            sp.build(p, out)


if __name__ == "__main__":
    unittest.main()
