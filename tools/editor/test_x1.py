"""Offline tests of X1 population (tools/re/population_place.py + steps/population.py + the schema kinds). From workspace/:
  python -m unittest tools.editor.test_x1 -v

Covers: vehicle tags resolve like G3's; every rule is its vanilla template with only our fields changed (and its events emptied);
the links of a people spot (rule -> action, rule -> patrol action -> our path, external tree, group spawn points -> area object)
all point at objects of the same file; the cover generator (spacing 1.5 m, 1.16 m off the face, yaw facing the face, corner pairs);
the written .nl + index rows; the step's entity -> spec mapping; the schema entries; the editor's cover count table.
"""
import json
import math
import os
import shutil
import struct
import sys
import types
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, HERE)
import population_place as pp  # noqa: E402
import propfile  # noqa: E402
import r6_build as rb  # noqa: E402
import rtpc  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402

TMP = os.path.join(WS, "build", "x1", "tmp")
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"
FIXTURE = os.path.join(WS, "godot", "editor", "tests", "fixtures", "x1_cover_counts.json")
CLS, NODE, OID = rb.CLASS, rb.OID, rb.OID


def ob(kind, name, pos=(1000.0, 1030.0, 2000.0), **kw):
    return dict(kind=kind, name=name, tag="x1test " + name, pos=list(pos), **kw)


def nodes_of(objs, **spec_kw):
    """[(node, warnings)] of a spec with `objs` (no heightmap: positions are absolute)."""
    return [(n, w) for _, n, w, _ in pp.build_nodes(dict({"name": "island_population", "objects": objs}, **spec_kw), lambda x, z: 0.0)]


def pr(n, name):
    return n.get(pp.P[name])


def fmt(n, name):
    for k, t, v in n.props:
        if k == pp.P[name]:
            return rtpc.fmt(t, v)


def ids_of(nodes):
    out = set()
    for top in nodes:
        for m, _ in rtpc.walk(top):
            if m.get(NODE):
                out.add(m.get(NODE))
    return out


def refs_resolve(nodes):
    """Every non-zero object reference (type 13, not the node's own / entity id) of the set points at a node of the set."""
    ids = ids_of(nodes)
    bad = []
    for top in nodes:
        for m, _ in rtpc.walk(top):
            for h, t, v in m.props:
                if t == 13 and h not in (NODE, pp.rb.OID, 0xCDC1FDD6) and v != bytes(8) and v not in ids:
                    bad.append((m.get(CLS), "%08X" % h))
    return bad


class Tags(unittest.TestCase):
    def test_default_tags_resolve_like_g3(self):
        for t in ("civilian car, ambient", "military,vehicle,ground,car,unarmored", "rebel,vehicle,ground,car,unarmored"):
            self.assertGreater(len(pp.check_tags("t", t)), 0, t)

    def test_unknown_tags_refused(self):
        with self.assertRaises(SystemExit) as cm:
            pp.check_tags("t", "nosuchtag, alsonot")
        self.assertIn("select no vehicle definition", str(cm.exception))


class Parked(unittest.TestCase):
    def test_fields_are_template_plus_entity_values(self):
        tpl = pp.find(*pp.PLACEMENT_TEMPLATE)
        [(n, _)] = nodes_of([ob("parked_vehicle", "c", yaw=30, tags="civilian car, ambient", chance=0.6, time="night", status="oppressed",
                                distance_limit=900)])
        self.assertEqual(n.get(CLS), b"CPlacementRule")
        ours = {pp.P[k] for k in ("spawn_tags", "chance", "time_start", "time_end", "settlement_status", "region_status", "distance_limit",
                                  "ground_snap", "orientation")}
        same = {pp.NODE_ID, rb.WORLD, rb.NAME, rb.NAME_HASH, 0xCDC1FDD6}
        for (h, t, v), (h2, t2, v2) in zip(tpl.props, n.props):
            self.assertEqual((h, t), (h2, t2))
            if h not in ours and h not in same and t != 14:
                self.assertEqual(v, v2, "%08X" % h)
        self.assertEqual(fmt(n, "spawn_tags"), "'civilian car, ambient'")
        self.assertAlmostEqual(struct.unpack("<f", pr(n, "chance"))[0], 0.6, places=5)
        self.assertEqual((struct.unpack("<i", pr(n, "time_start"))[0], struct.unpack("<i", pr(n, "time_end"))[0]), (2100, 900))
        self.assertEqual(struct.unpack("<i", pr(n, "settlement_status"))[0], 1)
        self.assertEqual(struct.unpack("<i", pr(n, "ground_snap"))[0], 1)
        self.assertEqual(struct.unpack("<f", pr(n, "distance_limit"))[0], 900.0)
        for h, t, v in n.props:
            if t == 14:
                self.assertEqual(v, struct.pack("<I", 0), "events emptied")
        m = np.frombuffer(n.get(rb.WORLD), "<f4").reshape(4, 4)
        self.assertEqual(m[3, :3].tolist(), [1000.0, 1030.0, 2000.0])
        self.assertAlmostEqual(float(math.degrees(math.atan2(m[2, 0], m[2, 2]))), 30.0, places=3)
        self.assertNotEqual(n.get(NODE), tpl.get(NODE))

    def test_refusals(self):
        for kw in ({"chance": 0}, {"chance": 1.5}, {"time": "dusk"}, {"status": "dead"}, {"tags": "nosuchtag"}):
            with self.assertRaises(SystemExit, msg=str(kw)):
                nodes_of([ob("parked_vehicle", "c", **kw)])

    def test_ids_depend_on_the_tag_only(self):
        a = nodes_of([ob("parked_vehicle", "c")])[0][0].get(NODE)
        b = nodes_of([ob("parked_vehicle", "c", pos=(5, 5, 5))])[0][0].get(NODE)
        c = nodes_of([ob("parked_vehicle", "d")])[0][0].get(NODE)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class People(unittest.TestCase):
    def test_stand_links_rule_to_its_action(self):
        got = nodes_of([ob("people_spot", "g", role="soldier", behaviour="stand", activity="sentry")])
        rule, act = got[0][0], got[1][0]
        self.assertEqual((rule.get(CLS), act.get(CLS)), (b"CContextActionRule", b"CContextAction"))
        self.assertEqual(rule.get(pp.TARGET_ACTION), act.get(NODE))
        self.assertEqual(act.get(rb.NAME), b"g_action")
        self.assertEqual(len(act.children), 1, "the interaction context child comes along")
        self.assertEqual(fmt(rule, "character_tags"), "'grunt'")
        self.assertEqual(rtpc.fmt(3, rule.get(pp.BT)), "'ai/bts/enemies/gen_soldier/gen_soldier.bts'")
        self.assertEqual(struct.unpack("<i", pr(rule, "settlement_status"))[0], 1)
        self.assertEqual(struct.unpack("<i", pr(rule, "region_status"))[0], 0)
        self.assertEqual(refs_resolve([g[0] for g in got]), [])
        self.assertEqual(np.frombuffer(act.get(rb.WORLD), "<f4").reshape(4, 4)[3, :3].tolist(), [1000.0, 1030.0, 2000.0])

    def test_roles(self):
        reb = nodes_of([ob("people_spot", "r", role="rebel", activity="pace")])[0][0]
        self.assertEqual(fmt(reb, "character_tags"), "'rebel'")
        self.assertEqual(struct.unpack("<i", pr(reb, "settlement_status"))[0], 2)
        civ = nodes_of([ob("people_spot", "c", role="civilian", activity="fish", time="day")])[0][0]
        self.assertEqual(rtpc.fmt(3, civ.get(pp.BT)), "'ai/bts/civilian/civilian_std.bts'")
        self.assertEqual((struct.unpack("<i", pr(civ, "time_start"))[0], struct.unpack("<i", pr(civ, "time_end"))[0]), (900, 2100))
        self.assertNotIn("grunt", fmt(civ, "character_tags"))

    def test_patrol_walks_our_path(self):
        pts = [[1000.0, 1030.0, 2000.0], [1020.0, 1030.0, 2000.0], [1020.0, 1030.0, 2020.0]]
        got = nodes_of([ob("people_spot", "p", behaviour="patrol", role="soldier", path_points=pts)])
        by = {n.get(CLS): n for n, _ in got}
        rule, act, path = by[b"CContextActionRule"], by[b"CContextActionPatrol"], by[b"CAIPathObject"]
        self.assertEqual(rule.get(pp.TARGET_ACTION), act.get(OID))
        self.assertEqual(act.get(rb.AI_PATH if hasattr(rb, "AI_PATH") else pp.ao.AI_PATH), path.get(OID))
        ext = by.get(b"CExternalBehaviorTree")
        self.assertIsNotNone(ext, "the external patrol tree of the vanilla rule comes along")
        self.assertEqual(rule.get(pp.EXT_BT), ext.get(NODE))
        loc = np.frombuffer(path.get(pp.ao.PATH_POINTS)[4:], "<f4").reshape(-1, 4)
        origin = np.frombuffer(path.get(rb.WORLD), "<f4").reshape(4, 4)[3, :3]
        self.assertEqual(np.round(loc[:, :3] + origin).tolist(), pts)
        self.assertEqual(refs_resolve([n for n, _ in got]), [])

    def test_patrol_without_path_refused(self):
        with self.assertRaises(SystemExit):
            nodes_of([ob("people_spot", "p", behaviour="patrol")])

    def test_group(self):
        got = nodes_of([ob("people_spot", "grp", behaviour="group", count=3, radius=4.0)])
        rule = got[0][0]
        aoo = next(n for n, _ in got if n.get(CLS) == b"CAreaOfOperationsObject")
        sps = [c for c in rule.children if c.get(CLS) == b"SSpawnPoint"]
        self.assertEqual(rule.get(CLS), b"CCombatantRule")
        self.assertEqual(len(sps), 5)
        self.assertEqual(struct.unpack("<i", pr(rule, "spawn_count"))[0], 3)
        self.assertEqual(struct.unpack("<i", pr(rule, "start_active"))[0], 1)
        for c in sps:
            self.assertEqual(c.get(pp.AOO_REF), aoo.get(NODE))
            p = np.frombuffer(c.get(rb.WORLD), "<f4").reshape(4, 4)[3, :3]
            self.assertAlmostEqual(float(np.hypot(p[0], p[2])), 4.0, places=3)
        ids = [c.get(NODE) for c in sps] + [rule.get(NODE)]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual(refs_resolve([n for n, _ in got]), [])

    def test_refusals(self):
        for kw in ({"role": "civilian", "activity": "pace"}, {"role": "soldier", "activity": "fish"}, {"behaviour": "dance"},
                   {"role": "alien"}, {"behaviour": "group", "count": 5}, {"status": "dead"}, {"time": "dusk"}, {"activity": "nope"}):
            with self.assertRaises(SystemExit, msg=str(kw)):
                nodes_of([ob("people_spot", "x", **kw)])

    def test_use_is_the_action_alone(self):
        got = nodes_of([ob("people_spot", "u", behaviour="use", activity="wall")])
        self.assertEqual([n.get(CLS) for n, _ in got], [b"CContextAction"])


class Cover(unittest.TestCase):
    def line(self, **kw):
        return dict(ob("cover_point", "w", shape="line", points=[[100.0, 0, 100.0], [112.0, 0, 100.0]]), **kw)

    def test_line_spacing_offset_and_facing(self):
        pts = pp.cover_points(self.line())
        straight = [p for p in pts if p[3] == "straight"]
        self.assertEqual(len(straight), 16, "12 m = 8 points per side, both sides")
        for side in (1.0, -1.0):
            ss = sorted([p for p in straight if (p[1] - 100.0) * side > 0], key=lambda p: p[0])
            self.assertEqual(len(ss), 8)
            xs = [p[0] for p in ss]
            self.assertTrue(all(abs((b - a) - 1.5) < 1e-6 for a, b in zip(xs, xs[1:])), "spacing 1.5 m")
            self.assertTrue(all(abs(abs(p[1] - 100.0) - pp.COVER_OFFSET) < 1e-6 for p in ss), "1.16 m off the face")
        for x, z, yaw, kind in straight:
            fwd = np.array([math.sin(math.radians(yaw)), math.cos(math.radians(yaw))])
            to_face = np.array([0.0, 100.0 - z])
            self.assertGreater(float(fwd @ to_face / np.linalg.norm(to_face)), 0.999, "yaw faces the wall")

    def test_corner_pairs_and_windows(self):
        pts = pp.cover_points(self.line())
        self.assertEqual([p[3] for p in pts].count("corner_left"), 2)
        self.assertEqual([p[3] for p in pts].count("corner_right"), 2)
        self.assertEqual(pp.cover_window("straight", False), (-60, 60, 0, 0, 1, 0))
        self.assertEqual(pp.cover_window("corner_left", False), (-30, 60, 1, 0, 0, 0))
        self.assertEqual(pp.cover_window("corner_right", False), (-60, 30, 0, 1, 0, 0))
        self.assertEqual(pp.cover_window("corner_left", True), (-70, 30, 1, 0, 0, 1))
        self.assertEqual(pp.cover_window("corner_right", True), (-30, 70, 0, 1, 0, 1))

    def test_ring_is_outside_whatever_the_winding(self):
        sq = [[200.0, 0, 200.0], [210.0, 0, 200.0], [210.0, 0, 206.0], [200.0, 0, 206.0]]
        for pts in (sq, sq[::-1]):
            res = pp.cover_points(dict(ob("cover_point", "r", shape="ring", points=pts)))
            straight = [p for p in res if p[3] == "straight"]
            self.assertEqual(len(straight), 6 + 6 + 4 + 4)
            for x, z, yaw, kind in straight:
                inside = 200 < x < 210 and 200 < z < 206
                self.assertFalse(inside)
                d = min(abs(x - 200), abs(x - 210)) if 200 <= z <= 206 else min(abs(z - 200), abs(z - 206))
                self.assertLess(abs(d - pp.COVER_OFFSET), 1e-6 if (200 <= x <= 210 or 200 <= z <= 206) else 2.0)
            self.assertEqual([p[3] for p in res].count("corner_left"), 4)

    def test_nodes_use_the_template_and_ground(self):
        got = nodes_of([dict(self.line(), y="ground")])
        self.assertEqual(len(got), len(pp.cover_points(self.line())))
        n = got[0][0]
        self.assertEqual(n.get(CLS), b"CCoverPoint")
        self.assertEqual(struct.unpack("<f", pr(n, "min_dist_from_target"))[0], 2.0)
        names = [m.get(rb.NAME) for m, _ in got]
        self.assertEqual(len(set(names)), len(names))
        ids = [m.get(NODE) for m, _ in got]
        self.assertEqual(len(set(ids)), len(ids))
        for m, _ in got:
            self.assertTrue(all(v == struct.pack("<I", 0) for k, t, v in m.props if t == 14), "events emptied")

    def test_limits(self):
        with self.assertRaises(SystemExit):
            pp.cover_points(dict(ob("cover_point", "w", shape="line", points=[[0, 0, 0], [2000, 0, 0]])))        # > 600 points
        with self.assertRaises(SystemExit):
            pp.cover_points(dict(ob("cover_point", "w", shape="line", points=[[0, 0, 0]])))
        with self.assertRaises(SystemExit):
            pp.cover_points(dict(ob("cover_point", "w", shape="ring", points=[[0, 0, 0], [1, 0, 0]])))
        with self.assertRaises(SystemExit):
            pp.cover_points(dict(ob("cover_point", "w", shape="blob")))

    def test_editor_count_table(self):
        """tests/fixtures/x1_cover_counts.json = this builder's counts for the editor's own port (population_section.gd)."""
        cases = []
        for shape, pts, extra in (
                ("point", [], {}),
                ("line", [[0, 0, 0], [12, 0, 0]], {}),
                ("line", [[0, 0, 0], [12, 0, 0], [12, 0, 9]], {"sides": "left"}),
                ("line", [[0, 0, 0], [3.3, 0, 0], [3.3, 0, 7.7]], {"sides": "right", "spacing": 1.0}),
                ("ring", [[0, 0, 0], [10, 0, 0], [10, 0, 6], [0, 0, 6]], {}),
                ("ring", [[0, 0, 0], [0, 0, 6], [10, 0, 6], [10, 0, 0]], {"spacing": 2.0}),
                ("ring", [[0, 0, 0], [10, 0, 0], [10, 0, 10], [5, 0, 5], [0, 0, 10]], {}),    # concave notch
                ("line", [[0, 0, 0], [0.3, 0, 0], [8, 0, 0]], {})):
            props = dict(extra, shape=shape, points=pts)
            cases.append({"props": props, "count": len(pp.cover_points(dict(ob("cover_point", "t"), **props)))})
        os.makedirs(os.path.dirname(FIXTURE), exist_ok=True)
        text = json.dumps(cases, indent=1) + "\n"
        if not os.path.exists(FIXTURE) or open(FIXTURE, encoding="utf-8").read() != text:
            open(FIXTURE, "w", encoding="utf-8", newline="\n").write(text)
        self.assertEqual(cases[0]["count"], 1)
        self.assertEqual(cases[1]["count"], 16 + 4)


class Poi(unittest.TestCase):
    def test_poi_has_no_attach_object(self):
        [(n, _)] = nodes_of([ob("poi", "p", label="poi_test", show_gps=True)])
        self.assertEqual(n.get(CLS), b"CPOI")
        self.assertEqual(n.get(pp.P["attach_object"]), bytes(8))
        self.assertEqual(fmt(n, "label_key"), "'poi_test'")
        self.assertEqual(struct.unpack("<i", pr(n, "show_gps"))[0], 1)


class Written(unittest.TestCase):
    def test_nl_and_index(self):
        out = os.path.join(TMP, "w")
        shutil.rmtree(out, ignore_errors=True)
        base = os.path.join(TMP, "w_index")
        os.makedirs(os.path.join(base, os.path.dirname(INDEX)), exist_ok=True)
        with open(os.path.join(base, INDEX), "wb") as f:
            f.write(propfile.write_node({"values": {}, "children": {}}))
        spec = {"name": "island_population", "folder": "locations/world_locations/x1t/", "index": INDEX,
                "objects": [ob("parked_vehicle", "a"), ob("people_spot", "g", activity="pace"),
                            ob("poi", "far", pos=(1500.0, 1030.0, 2000.0), location="other_pop")]}
        sp = os.path.join(TMP, "w.json")
        json.dump(spec, open(sp, "w"))
        pp.build(sp, out, base)
        for loc, count in (("island_population", 3), ("other_pop", 1)):
            d = open(os.path.join(out, "locations/world_locations/x1t/%s.nl" % loc), "rb").read()
            blo = next((d[o:o + s] for n, o, s in sarc_entries(d) if n.endswith(".blo")))
            self.assertEqual(len(rtpc.parse(blo).children), count, loc)
        index = propfile.Reader(open(os.path.join(out, INDEX), "rb").read()).node()
        self.assertEqual(len(index["children"]), 2)
        for loc in ("island_population", "other_pop"):
            row = index["children"][rb.HX("locations/world_locations/x1t/" + loc)]["values"]
            self.assertEqual(row[rb.HX("file")][1], "locations/world_locations/x1t/" + loc)
            self.assertEqual(row[rb.HX("extensions")][1], ".nl")

    def test_same_input_same_bytes(self):
        a, b = [os.path.join(TMP, "det%d" % i) for i in (0, 1)]
        spec = {"name": "p", "folder": "locations/world_locations/x1t/", "index": INDEX,
                "objects": [ob("parked_vehicle", "a"), ob("people_spot", "g", behaviour="group")]}
        sp = os.path.join(TMP, "det.json")
        json.dump(spec, open(sp, "w"))
        for o in (a, b):
            shutil.rmtree(o, ignore_errors=True)
            pp.build(sp, o)
        f = "locations/world_locations/x1t/p.nl"
        self.assertEqual(open(os.path.join(a, f), "rb").read(), open(os.path.join(b, f), "rb").read())

    def test_duplicate_names_refused(self):
        with self.assertRaises(SystemExit):
            nodes_of([ob("parked_vehicle", "a"), ob("poi", "a")])


class StepSpec(unittest.TestCase):
    """steps/population.objects: entities -> the writer's spec."""

    class W:
        tilted = False

        def __init__(self, pos, yaw=0.0):
            self.pos, self.yaw = pos, yaw

        def point(self, q):
            return [self.pos[0] + q[0], self.pos[1] + q[1], self.pos[2] + q[2]]

    def b(self, flat, loc=None):
        names = types.SimpleNamespace(qualify=lambda n: "ns_" + n, tag=lambda f, role="", legacy=None: "%s/%s" % (f["id"], role))
        return types.SimpleNamespace(of=lambda *k: [f for f in flat if f["kind"] in k], names=names, folder="locations/x/", loc=loc or {},
                                     index="idx.bin", index_base=None)

    def ent(self, kind, name, props, pos=(10, 0, 30), yaw=0.0):
        return {"kind": kind, "name": name, "props": props, "world": self.W(pos, yaw), "id": "ent_" + name}

    def test_mapping(self):
        from steps import population
        flat = [self.ent("parked_vehicle", "c", {"chance": 0.5}, yaw=45.0),
                self.ent("patrol_path", "route", {"points": [[0, 5, 0], [10, 5, 0]]}, pos=(100, 0, 100)),
                self.ent("people_spot", "g", {"behaviour": "patrol", "path": "route", "role": "soldier", "ground": False}),
                self.ent("cover_point", "w", {"shape": "line", "points": [[0, 0, 0], [5, 0, 0]], "location": "pop2"}),
                self.ent("poi", "p", {})]
        objs = population.objects(self.b(flat))
        self.assertEqual([o["kind"] for o in objs], ["parked_vehicle", "people_spot", "cover_point", "poi"])
        self.assertEqual((objs[0]["name"], objs[0]["pos"], objs[0]["yaw"], objs[0]["y"], objs[0]["chance"]), ("ns_c", [10, 0, 30], 45.0, "ground", 0.5))
        self.assertNotIn("y", objs[1])
        self.assertEqual(objs[1]["path_points"], [[100, 5, 100], [110, 5, 100]])
        self.assertNotIn("path", objs[1])
        self.assertEqual(objs[2]["points"], [[10, 0, 30], [15, 0, 30]])
        self.assertEqual(objs[2]["location"], "pop2")
        self.assertNotIn("location", objs[0])
        self.assertTrue(all(o["tag"].startswith("ent_") for o in objs))
        self.assertEqual(population.objects(self.b([])), [])

    def test_patrol_needs_its_path(self):
        from steps import population
        from steps.context import StepError
        with self.assertRaises(StepError):
            population.objects(self.b([self.ent("people_spot", "g", {"behaviour": "patrol", "path": "nope"})]))

    def test_location_clash_refused(self):
        from steps import population
        from steps.context import StepError
        flat = [self.ent("poi", "p", {"location": "island_props"})]
        with self.assertRaises(StepError):
            population.check_locations(self.b(flat))
        population.check_locations(self.b(flat, {"props": "other"}))


class WithPopulation(unittest.TestCase):
    """X1a: the population set of a vanilla source file (objects_place `with: population`)."""

    def relinked(self, path, inside):
        import copy
        from objects_place import relink
        root = pp.load(path)
        got = pp.population_nodes(root, np.eye(4), inside)
        nodes = [copy.deepcopy(n) for n, _ in got]
        warns = relink(nodes, "x1 with")
        return root, got, nodes, warns

    def test_village_set_relinks_whole(self):
        root, got, nodes, warns = self.relinked(pp.FV_OPP, lambda x, z: True)
        classes = [n.get(CLS) for n, _ in got]
        self.assertGreater(classes.count(b"CContextActionRule"), 20)
        self.assertGreater(classes.count(b"CCharacterRule"), 10)
        self.assertEqual(classes.count(b"CContextActionPatrol"), classes.count(b"CAIPathObject") if classes.count(b"CAIPathObject") else classes.count(b"CContextActionPatrol"))
        self.assertEqual(refs_resolve(nodes), [], "every link of the copied set points inside the set")
        # rule -> action links survived with fresh ids
        by = {n.get(NODE): n for n in nodes}
        rules = [n for n in nodes if n.get(CLS) == b"CContextActionRule"]
        self.assertTrue(all(by[r.get(pp.TARGET_ACTION)].get(CLS) in (b"CContextAction", b"CContextActionPatrol") for r in rules))
        old = {n.get(NODE) for n, _ in got}
        self.assertFalse(old & set(by), "all ids are new")
        self.assertFalse([w for w in warns if "outside the prefab" in w and "7BD1D1BB" in w])

    def test_window_takes_only_what_stands_in_it_plus_its_links(self):
        root = pp.load(pp.ALPHA)
        every = pp.population_nodes(root, np.eye(4), lambda x, z: True)
        c = next(n for n in root.children if n.get(CLS) == b"CContextActionRule")
        cx, _, cz = np.frombuffer(c.get(rb.WORLD), "<f4").reshape(4, 4)[3, :3]
        near = pp.population_nodes(root, np.eye(4), lambda x, z: math.hypot(x - cx, z - cz) <= 15)
        self.assertLess(len(near), len(every))
        self.assertIn(c, [n for n, _ in near])
        self.assertTrue(all(n.get(CLS) in pp.POP_CLASSES + pp.LINK_CLASSES for n, _ in every))
        ids = {n.get(NODE) for n, _ in near}
        for n, _ in near:
            if n.get(CLS) == b"CContextActionRule":
                self.assertIn(n.get(pp.TARGET_ACTION), ids, "the action of a taken rule comes along")

    def test_settlement_objects_are_never_taken(self):
        root = pp.load(pp.ALPHA)
        got = {n.get(CLS) for n, _ in pp.population_nodes(root, np.eye(4), lambda x, z: True)}
        self.assertFalse(got & set(pp.DROPPED))

    def test_rel_places_nodes_relative_to_the_template(self):
        root = pp.load(pp.ALPHA)
        W = np.eye(4)
        W[3, :3] = [100.0, 5.0, -50.0]
        for n, rel in pp.population_nodes(root, W, lambda x, z: True)[:20]:
            world = np.frombuffer(n.get(rb.WORLD), "<f4").reshape(4, 4).astype(np.float64)
            self.assertTrue(np.allclose(rel @ W, world, atol=1e-3))


class ObjectsPlaceHunk(unittest.TestCase):
    def test_with_population_adds_nodes_and_prefab_stays(self):
        import objects_place as op
        sb = "models/jc_environments/structures/military/sandbags/sandbags_sandbag01.lod"
        counts = {}
        for w in ("prefab", "population"):
            out = os.path.join(TMP, "wp_" + w)
            shutil.rmtree(out, ignore_errors=True)
            sp = os.path.join(TMP, "wp_%s.json" % w)
            with open(sp, "w") as f:
                json.dump({"name": "wp", "folder": "locations/world_locations/x1wp/", "index": INDEX,
                           "objects": [{"asset": sb, "pos": [0, 1030, 0], "with": w}]}, f)
            op.build(sp, out)
            d = open(os.path.join(out, "locations/world_locations/x1wp/wp.nl"), "rb").read()
            blo = next(d[o:o + z] for n, o, z in sarc_entries(d) if n.endswith(".blo"))
            counts[w] = len(rtpc.parse(blo).children)
        self.assertGreater(counts["population"], counts["prefab"])


class Schema(unittest.TestCase):
    def test_kinds_and_writer_tables(self):
        import jc3proj
        kinds = jc3proj.load_schema()["kinds"]
        for kind in ("parked_vehicle", "people_spot", "cover_point", "poi"):
            k = kinds[kind]
            self.assertTrue(k["tooltip"] and k["label"])
            self.assertIn(kind, jc3proj.ENTITY_KINDS)
            for p in k["props"]:
                self.assertTrue(p.get("tooltip"), "%s.%s" % (kind, p["name"]))
                if p["type"] == "enum":
                    self.assertTrue(p["options"])
        by = {p["name"]: p for p in kinds["people_spot"]["props"]}
        vals = lambda kind, n: {o["value"] for o in {p["name"]: p for p in kinds[kind]["props"]}[n]["options"]}
        self.assertEqual(vals("people_spot", "role"), set(pp.ROLES))
        self.assertEqual(vals("people_spot", "activity"), set(pp.ACTIVITIES) | set(pp.USE))
        self.assertEqual(vals("people_spot", "behaviour"), {"stand", "patrol", "group", "use"})
        self.assertEqual(vals("parked_vehicle", "time"), set(pp.TIME))
        self.assertEqual(vals("parked_vehicle", "status"), set(pp.STATUS))
        self.assertEqual(vals("people_spot", "status"), set(pp.STATUS))
        self.assertEqual(vals("cover_point", "shape"), {"point", "line", "ring"})
        self.assertEqual(by["path"]["ref_kind"], "patrol_path")
        self.assertEqual(by["count"]["max"], 4)

    def test_every_activity_has_its_vanilla_rule(self):
        for key, (f, an, roles) in pp.ACTIVITIES.items():
            rule, act = pp.target_rule(f, an)
            self.assertEqual(rule.get(pp.TARGET_ACTION), act.get(NODE), key)
        for key, (f, an) in pp.USE.items():
            self.assertEqual(pp.find(f, "CContextAction", an).get(rb.NAME), an.encode())

    def test_activity_roles_match_the_editor_lists(self):
        src = open(os.path.join(WS, "godot", "editor", "ui", "inspector", "sections", "population_section.gd"), encoding="utf-8").read()
        for name, want in (("ARMED", [k for k, v in pp.ACTIVITIES.items() if "soldier" in v[2]]),
                           ("CIVIL", [k for k, v in pp.ACTIVITIES.items() if "civilian" in v[2]]), ("USE", list(pp.USE))):
            line = next(l for l in src.splitlines() if l.startswith("const %s :=" % name))
            self.assertEqual(sorted(json.loads(line.split(":=")[1])), sorted(want), name)


if __name__ == "__main__":
    unittest.main()
