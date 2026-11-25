"""G3 tests: own ambient traffic rules (tools/re/traffic_rule.py, region_place.py traffic_rules, the regions step's rule specs).

python -m unittest tools.editor.test_g3    (from workspace/; the built-output test needs build/g3/out from
`python build/g3/make_project.py && python tools/editor/build.py build build/g3/g3.jc3proj --out build/g3/out`)
"""
import copy
import json
import os
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, HERE)
import region_place as rp  # noqa: E402
import rtpc  # noqa: E402
import traffic_rule as tr  # noqa: E402

LIMO = "v0302_car_kensington_modernlimo_civilian_01"
_cache = {}


def data():
    """(store, templates, vehicle definitions), read once."""
    if not _cache:
        st = rp.store()
        _cache["v"] = (st, tr.templates(st), tr.vehicle_defs(st))
    return _cache["v"]


def spec(**kw):
    sp = {"name": "R", "id_tag": "t/r", "pos": [1, 2, 3], "tags": LIMO}
    sp.update(kw)
    return sp


def val(node, field):
    h, kind = tr.FIELDS[field]
    return struct.unpack("<f" if kind == "f" else "<i", node.get(h))[0]


class Tags(unittest.TestCase):
    def test_every_base_rule_selects_something(self):
        _, tpls, defs = data()
        self.assertEqual(len(tpls), 34)
        for name, n in tpls.items():
            m, _ = tr.select(defs, n.get(tr.TAGS).decode())
            self.assertTrue(m, (name, n.get(tr.TAGS)))

    def test_unique_name_selects_exactly_one(self):
        _, _, defs = data()
        m, unknown = tr.select(defs, LIMO)
        self.assertEqual([d[1] for d in m], [LIMO])
        self.assertEqual(unknown, [])
        self.assertEqual(tr.pools_of(m), ["ground"])

    def test_negation_and_unknown_tags(self):
        _, _, defs = data()
        cars, _ = tr.select(defs, "ambient,ground,car,liberated")
        no_high, _ = tr.select(defs, "ambient,ground,car,liberated,-highend")
        self.assertTrue(no_high and len(no_high) < len(cars))
        self.assertFalse({d[1] for d in no_high} & {d[1] for d in tr.select(defs, "highend")[0]})
        m, unknown = tr.select(defs, "car, no_such_tag")
        self.assertTrue(m)
        self.assertEqual(unknown, ["no_such_tag"])
        self.assertEqual(tr.select(defs, "no_such_tag")[0], [])

    def test_boats_and_planes_are_other_pools(self):
        _, _, defs = data()
        self.assertEqual(tr.pools_of(tr.select(defs, "civilian, boat, large,ambient")[0]), ["boat"])
        self.assertEqual(tr.pools_of(tr.select(defs, "civilian, plane, air, vehicle")[0]), ["aircraft"])

    def test_template_pools(self):
        _, tpls, defs = data()
        pools = [tr.pool_of_template(n, defs) for n in tpls.values()]
        self.assertEqual((pools.count("ground"), pools.count("boat"), pools.count("aircraft")), (25, 6, 3))
        for pool, name in tr.POOL_TEMPLATE.items():
            self.assertEqual(tr.pool_of_template(tpls[name], defs), pool)


class Checks(unittest.TestCase):
    def errs(self, **kw):
        _, tpls, defs = data()
        return tr.check_rule(spec(**kw), defs, tpls)

    def test_good_rule(self):
        self.assertEqual(self.errs(fields={"spawn_weight": 2000, "max_num_vehicles": 8}), ([], []))

    def test_refusals(self):
        for fields, what in (({"nope": 1}, "unknown field"), ({"max_num_vehicles": 0}, "never spawns"),
                             ({"spawn_inner_range": 500, "spawn_outer_range": 400}, "inner"),
                             ({"time_start": 1870}, "HHMM"), ({"time_start": 2400}, "outside"),
                             ({"province_location": 4}, "DLC gates"), ({"spawn_weight": 0}, "spawn_weight"),
                             ({"heat_level": -1}, "heat_level"), ({"region_status": 6}, "own_provinces_only")):
            err, _ = self.errs(fields=fields)
            self.assertTrue(any(what in e for e in err), (fields, err))

    def test_tags(self):
        err, _ = self.errs(tags="no_such_tag")
        self.assertTrue(any("select no vehicle" in e for e in err), err)
        err, _ = self.errs(tags="  ")
        self.assertTrue(any("needs vehicle tags" in e for e in err), err)
        err, _ = self.errs(tags="no_such_tag", allow_unknown_tags=True)
        self.assertEqual(err, [])
        err, warn = self.errs(tags="ambient,ground,car,global_neutral,no_such_tag")
        self.assertEqual(err, [])
        self.assertTrue(any("skipped" in w for w in warn), warn)

    def test_template_and_pool_mismatch(self):
        err, _ = self.errs(template="no_such_rule")
        self.assertTrue(any("not a vanilla rule" in e for e in err), err)
        _, warn = self.errs(template="AmbientWaterTrafficRuleSea")
        self.assertTrue(any("template" in w for w in warn), warn)

    def test_own_provinces_off_allows_status_and_range(self):
        err, _ = self.errs(own_provinces_only=False, fields={"region_status": 6, "province_status": 4, "complete_percent_min": 10,
                                                             "complete_percent_max": 90})
        self.assertEqual(err, [])
        err, _ = self.errs(own_provinces_only=False, fields={"complete_percent_min": 90, "complete_percent_max": 10})
        self.assertTrue(any("above" in e for e in err), err)


class Nodes(unittest.TestCase):
    def node(self, **kw):
        _, tpls, _ = data()
        sp = spec(**kw)
        return tr.rule_node(tpls[tr.POOL_TEMPLATE["ground"]], sp), tpls[tr.POOL_TEMPLATE["ground"]]

    def test_identity_and_fields(self):
        n, t = self.node(fields={"spawn_weight": 2000, "max_num_vehicles": 8, "spawn_outer_range": 900.5, "is_large_vehicle": True,
                                 "province_location": 2})
        self.assertEqual(n.get(tr.CLASS), b"CAmbientTrafficRule")
        self.assertEqual(n.get(tr.NAME), b"R")
        self.assertEqual(n.get(tr.TAGS), LIMO.encode())
        self.assertEqual(struct.unpack("<16f", n.get(tr.WORLD))[12:15], (1.0, 2.0, 3.0))
        self.assertNotEqual(n.get(tr.OID), t.get(tr.OID))
        self.assertEqual((val(n, "spawn_weight"), val(n, "max_num_vehicles"), val(n, "spawn_outer_range"), val(n, "is_large_vehicle"),
                          val(n, "province_location")), (2000, 8, 900.5, 1, 2))
        self.assertEqual(val(n, "distance_limit"), tr.DEFAULT_DISTANCE_LIMIT)
        # untouched fields keep the template's value
        for k in ("spawn_inner_range", "province_status", "incl_outside_settlement", "heat_equal"):
            self.assertEqual(val(n, k), val(t, k), k)

    def test_own_provinces_only(self):
        n, _ = self.node()
        self.assertEqual(val(n, "region_status"), 2)
        n, t = self.node(own_provinces_only=False)
        self.assertEqual(val(n, "region_status"), val(t, "region_status"))

    def test_hooks_cleared_and_seats_renewed(self):
        n, t = self.node()
        self.assertTrue(any(ty == 14 for _, ty, _ in t.props))
        for h, ty, v in n.props:
            if ty == 14:
                self.assertEqual(v, struct.pack("<I", 0), hex(h))
        self.assertEqual(len(n.children), len(t.children))
        ids = {c.get(tr.OID) for c in n.children}
        self.assertEqual(len(ids), len(n.children))
        self.assertFalse(ids & {c.get(tr.OID) for c in t.children})
        for c, tc in zip(n.children, t.children):
            self.assertEqual(c.get(tr.NAME), tc.get(tr.NAME))
            for h, ty, v in c.props:
                if ty == 14:
                    self.assertEqual(v, struct.pack("<I", 0))

    def test_template_untouched_and_deterministic(self):
        _, tpls, _ = data()
        t = tpls[tr.POOL_TEMPLATE["ground"]]
        before = copy.deepcopy(t.props)
        a, _ = self.node()
        b, _ = self.node()
        self.assertEqual(t.props, before)
        self.assertEqual(rtpc.build(rtpc.Node(0, [], [a])), rtpc.build(rtpc.Node(0, [], [b])))
        self.assertEqual(rtpc.parse(rtpc.build(rtpc.Node(0, [], [a]))).children[0].get(tr.NAME), b"R")

    def test_unnamed_hashes_cover_every_template_property(self):
        """Every property of a template rule is either a FIELDS entry or one of the fixed identity / hook / constant ones."""
        _, tpls, _ = data()
        known = {h for h, _ in tr.FIELDS.values()} | {tr.CLASS, tr.NAME, tr.OID, tr.WORLD, tr.NAME_HASH, tr.TAGS, tr.TAGS_LIST,
                                                       0xD04059E6, 0x054E98B7, 0x086D6068, 0x87E59F91}
        for name, n in tpls.items():
            extra = [hex(h) for h, ty, _ in n.props if h not in known and ty != 14]
            self.assertEqual(extra, [], name)


class Spec(unittest.TestCase):
    def test_schema_matches_fields(self):
        import jc3proj
        props = {p["name"] for p in jc3proj.load_schema()["kinds"]["traffic_rule"]["props"]}
        self.assertEqual(props - set(tr.FIELDS), {"vehicle_tags", "template", "own_provinces_only"})
        self.assertEqual(set(tr.FIELDS) - props, set())

    def test_schema_vanilla_ranges(self):
        import jc3proj
        defs = {p["name"]: p for p in jc3proj.load_schema()["kinds"]["traffic_rule"]["props"]}
        self.assertEqual(defs["province_location"]["default"], 1)
        self.assertEqual({o["value"] for o in defs["province_location"]["options"]}, set(tr.PL_OK))
        self.assertTrue(all(p.get("tooltip") for p in defs.values()))
        self.assertEqual(defs["spawn_weight"]["min"], 1)

    def test_step_spec_and_warnings(self):
        from steps import regions
        import jc3proj

        class W:
            pos = (10.0, 20.0, 30.0)

        class N:
            def qualify(self, n):
                return "ns_" + n

            def tag(self, e, role="", legacy=None):
                return "ns/%s/%s" % (e["id"], role)
        f = {"id": "ent_x", "name": "Rule_X", "world": W, "props": {"vehicle_tags": LIMO, "spawn_weight": 5, "template": "auto",
                                                                      "heat_less_than": False}}
        sp = regions.rule_spec(f, N())
        self.assertEqual((sp["name"], sp["id_tag"], sp["pos"], sp["tags"]), ("ns_Rule_X", "ns/ent_x/rule", [10.0, 20.0, 30.0], LIMO))
        self.assertEqual(sp["fields"], {"spawn_weight": 5, "heat_less_than": False, "province_location": 1})
        self.assertNotIn("template", sp)
        self.assertTrue(sp["own_provinces_only"])
        f["props"]["template"] = "02_CivilianBikeGlobalNeutral"
        self.assertEqual(regions.rule_spec(f, N())["template"], "02_CivilianBikeGlobalNeutral")
        mk = lambda pl, own=True: {"name": "r", "fields": {"province_location": pl}, "own_provinces_only": own}
        reg = [{"province": {"name": "P"}}]
        self.assertEqual(regions.rule_scope_warnings([mk(1)], reg), [])
        self.assertTrue(any("no region" in w for w in regions.rule_scope_warnings([mk(1)], [])))
        self.assertTrue(any("never holds" in w for w in regions.rule_scope_warnings([mk(2)], reg)))
        self.assertTrue(any("vanilla provinces" in w for w in regions.rule_scope_warnings([mk(1, False)], reg)))


class DefaultBorder(unittest.TestCase):
    """The region's default border (no points) is the outline of every LOD 12 cell of the layer (T2 terrain.cells), inset."""

    def border(self, cells, **props):
        from steps import regions

        class B:
            origin = (-12288, 4096)
            shared = {"extent": {"cells": cells} if cells != [1, 1] else {}}
        return regions.border(B, {"kind": "region", "props": props})

    def test_one_cell_as_always(self):
        loop = self.border([1, 1])
        self.assertEqual(loop[0], [-12224, 4160])
        self.assertEqual(len(loop), 64)                                    # 4 sides of 3968 m in 16 steps of 248 m
        self.assertEqual((min(p[0] for p in loop), max(p[0] for p in loop)), (-12224, -8256))

    def test_multi_cell(self):
        loop = self.border([2, 3], inset=100)
        self.assertEqual((min(p[0] for p in loop), max(p[0] for p in loop)), (-12188, -12288 + 2 * 4096 - 100))
        self.assertEqual((min(p[1] for p in loop), max(p[1] for p in loop)), (4196, 4096 + 3 * 4096 - 100))
        for a, b in zip(loop, loop[1:] + loop[:1]):
            self.assertLessEqual(max(abs(a[0] - b[0]), abs(a[1] - b[1])), 256.0)


class Written(unittest.TestCase):
    def test_rules_only_location(self):
        """A project with rules and no region writes the location + index row and no revolution records."""
        with tempfile.TemporaryDirectory() as d:
            sp = os.path.join(d, "r.json")
            json.dump({"regions": [], "location": "global/jc3mod_g3test", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                       "traffic_rules": [spec(fields={"spawn_weight": 7}, own_provinces_only=False)]}, open(sp, "w"))
            out = os.path.join(d, "out")
            rp.build(sp, out)
            self.assertFalse(os.path.exists(os.path.join(out, "global", "revolution.revolutionc")))
            bl = open(os.path.join(out, "global", "jc3mod_g3test.bl"), "rb").read()
            from asset_test import sarc_entries
            blo = next(bl[o:o + s] for n, o, s in sarc_entries(bl) if n.endswith(".blo"))
            (rule,) = rtpc.parse(blo).children
            self.assertEqual(rule.get(tr.NAME), b"R")
            self.assertEqual(val(rule, "spawn_weight"), 7)
            self.assertTrue(os.path.exists(os.path.join(out, "dlc", "w901_scorpiongun", "w901_scorpiongun_world.bin")))

    def test_bad_rule_stops_the_build(self):
        with tempfile.TemporaryDirectory() as d:
            sp = os.path.join(d, "r.json")
            json.dump({"regions": [], "location": "global/jc3mod_g3test", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                       "traffic_rules": [spec(tags="no_such_tag")]}, open(sp, "w"))
            with self.assertRaises(AssertionError):
                rp.build(sp, os.path.join(d, "out"))

    def test_duplicate_and_vanilla_names(self):
        st, tpls, _ = data()
        with self.assertRaises(AssertionError):
            rp.rule_nodes(st, [spec(), spec()])
        with self.assertRaises(AssertionError):
            rp.rule_nodes(st, [spec(name="01_CivilianCarGlobalNeutral")])
        self.assertEqual(rp.rule_nodes(st, []), [])

    def test_template_default_by_pool(self):
        st, tpls, _ = data()
        (boat,) = rp.rule_nodes(st, [spec(tags="civilian, boat, large,ambient")])
        self.assertEqual(val(boat, "incl_sea_points"), val(tpls["AmbientWaterTrafficRuleSea"], "incl_sea_points"))
        self.assertEqual(val(boat, "incl_sea_points"), 1)
        (car,) = rp.rule_nodes(st, [spec()])
        self.assertEqual(val(car, "incl_sea_points"), 0)

    def test_built_project(self):
        p = os.path.join(WS, "build", "g3", "out", "out", "global", "g3_jc3mod_regions.bl")
        if not os.path.exists(p):
            self.skipTest("build/g3/out not built")
        from asset_test import sarc_entries
        bl = open(p, "rb").read()
        blo = next(bl[o:o + s] for n, o, s in sarc_entries(bl) if n.endswith(".blo"))
        root = rtpc.parse(blo)
        classes = sorted(c.get(tr.CLASS).decode() for c in root.children)
        self.assertEqual(classes, ["CAmbientTrafficRule", "CProvince", "CRegion", "CRestartPoint"])
        rule = next(c for c in root.children if c.get(tr.CLASS) == b"CAmbientTrafficRule")
        prov = next(c for c in root.children if c.get(tr.CLASS) == b"CProvince")
        self.assertEqual(rule.get(tr.TAGS), LIMO.encode())
        self.assertEqual((val(rule, "spawn_weight"), val(rule, "province_location"), val(rule, "region_status")), (2000, 1, 2))
        self.assertEqual(prov.get(rp.NORTH), struct.pack("<i", 0))


if __name__ == "__main__":
    unittest.main()
