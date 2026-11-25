"""Offline tests of the SP spawn work (2026-10-25): parking lots (population_place.lot_slots / lot_nodes, kind parking_lot) and the
seat NPC control of props (population_place.seat_npc, objects_place `npc`). From workspace/:
  python -m unittest tools.editor.test_sp -v

Covers: slot layout (count, vanilla spacing, row direction turned by the entity yaw like Transforms.rot, back-to-back rows facing
away from each other, angled / parallel yaw offsets, mixed facing is deterministic), every slot is the parked_vehicle rule (template
fields + ours), the vanilla civilian pair at status follow (two rules per slot, statuses 1 / 2, oppressed / liberated tags), refusals,
each slot on its own ground, the step mapping, the schema, the shared Godot fixture of slot positions.
"""
import json
import math
import os
import struct
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, HERE)
import population_place as pp  # noqa: E402
import rtpc  # noqa: E402

FIXTURE = os.path.join(WS, "godot", "editor", "tests", "fixtures", "sp_lot_slots.json")


def lot(name="lot", pos=(1000.0, 5.0, 2000.0), **kw):
    return dict(kind="parking_lot", name=name, tag="sptest " + name, pos=list(pos), **kw)


def nodes_of(objs, ground=lambda x, z: 0.0):
    return [(n, w, p) for _, n, w, p in pp.build_nodes({"name": "island_population", "objects": objs}, ground)]


def f32(n, key):
    v = n.get(pp.P[key])
    return struct.unpack("<f", v)[0]


def i32(n, key):
    return struct.unpack("<i", n.get(pp.P[key]))[0]


def s(n, key):
    return n.get(pp.P[key]).split(b"\0")[0].decode()


class Slots(unittest.TestCase):
    def test_count_and_spacing(self):
        sl = pp.lot_slots(lot(slots=5))
        self.assertEqual(len(sl), 5)
        d = [math.dist(sl[i][:2], sl[i + 1][:2]) for i in range(4)]
        for v in d:
            self.assertAlmostEqual(v, 3.8, places=4)
        # centred on the entity
        self.assertAlmostEqual(sum(x for x, _, _ in sl) / 5, 1000.0, places=4)
        self.assertAlmostEqual(sum(z for _, z, _ in sl) / 5, 2000.0, places=4)

    def test_row_turns_with_yaw_like_transforms_rot(self):
        # yaw 90: local +X -> world -Z (matrix / Transforms.rot), so the row runs along world Z, cars face local +Z -> world +X
        sl = pp.lot_slots(lot(slots=2, yaw=90.0))
        (x0, z0, y0), (x1, z1, y1) = sl
        self.assertAlmostEqual(x0, x1, places=4)
        self.assertAlmostEqual(z0 - z1, 3.8, places=4)
        self.assertAlmostEqual(y0, 90.0, places=4)

    def test_two_rows_back_to_back(self):
        sl = pp.lot_slots(lot(slots=3, rows=2))
        self.assertEqual(len(sl), 6)
        front, back = sl[:3], sl[3:]
        self.assertTrue(all(abs(z - 2002.8) < 1e-4 for _, z, _ in front))
        self.assertTrue(all(abs(z - 1997.2) < 1e-4 for _, z, _ in back))
        self.assertTrue(all(abs(y) < 1e-4 for _, _, y in front))
        self.assertTrue(all(abs(abs(y) - 180.0) < 1e-4 for _, _, y in back))

    def test_layouts(self):
        a = pp.lot_slots(lot(slots=2, layout="angled"))
        self.assertAlmostEqual(math.dist(a[0][:2], a[1][:2]), 4.4, places=4)
        self.assertAlmostEqual(a[0][2], 45.0, places=4)
        p = pp.lot_slots(lot(slots=2, layout="parallel", spacing=7.0))
        self.assertAlmostEqual(math.dist(p[0][:2], p[1][:2]), 7.0, places=4)
        self.assertAlmostEqual(p[0][2], 90.0, places=4)

    def test_mixed_is_deterministic_and_mixed(self):
        a = pp.lot_slots(lot(slots=12, facing="mixed"))
        self.assertEqual(a, pp.lot_slots(lot(slots=12, facing="mixed")))
        flipped = sum(1 for _, _, y in a if abs(abs(y) - 180.0) < 1e-4)
        self.assertTrue(0 < flipped < 12, flipped)

    def test_refusals(self):
        for kw in ({"slots": 25, "rows": 2}, {"rows": 3}, {"layout": "diagonal"}, {"facing": "up"}):
            with self.assertRaises(SystemExit, msg=kw):
                pp.lot_slots(lot(**kw))
        with self.assertRaises(SystemExit):
            nodes_of([lot(vehicles="custom")])
        with self.assertRaises(SystemExit):
            nodes_of([lot(vehicles="military", status="follow")])
        with self.assertRaises(SystemExit):
            nodes_of([lot(vehicles="custom", tags="no_such_tag_at_all")])


class Rules(unittest.TestCase):
    def test_one_parked_rule_per_slot(self):
        got = nodes_of([lot(slots=4, time="day", chance=0.5)])
        self.assertEqual(len(got), 4)
        tpl = pp.find(*pp.PLACEMENT_TEMPLATE)
        for n, w, p in got:
            self.assertEqual(n.get(pp.CLASS), b"CPlacementRule")
            self.assertEqual(s(n, "spawn_tags"), "civilian car, ambient")
            self.assertAlmostEqual(f32(n, "chance"), 0.5, places=5)
            self.assertEqual((i32(n, "time_start"), i32(n, "time_end")), (900, 2100))
            self.assertEqual(i32(n, "settlement_status"), 0)
            self.assertEqual(i32(n, "ground_snap"), 1)
            self.assertEqual(sorted(h for h, _, _ in n.props), sorted(h for h, _, _ in tpl.props))   # template's fields, no more
        names = [n.get(pp.NAME).decode() for n, _, _ in got]
        self.assertEqual(names, ["lot_s01", "lot_s02", "lot_s03", "lot_s04"])
        self.assertEqual(len({n.get(pp.NODE_ID) for n, _, _ in got}), 4)

    def test_vanilla_pair_at_follow(self):
        got = nodes_of([lot(slots=3, status="follow")])
        self.assertEqual(len(got), 6)
        pairs = {}
        for n, _, p in got:
            pairs.setdefault(tuple(round(v, 3) for v in p), []).append((i32(n, "settlement_status"), s(n, "spawn_tags")))
        self.assertEqual(len(pairs), 3)
        for v in pairs.values():
            self.assertEqual(sorted(v), [(1, "civilian car, ambient oppressed"), (2, "civilian car, ambient")])

    def test_presets_and_status(self):
        n = nodes_of([lot(slots=1, vehicles="military")])[0][0]
        self.assertEqual(s(n, "spawn_tags"), "military,vehicle,ground,car,unarmored")
        n = nodes_of([lot(slots=1, status="oppressed")])[0][0]
        self.assertEqual((s(n, "spawn_tags"), i32(n, "settlement_status")), ("civilian car, ambient oppressed", 1))
        n = nodes_of([lot(slots=1, vehicles="custom", tags="civilian car ambient")])[0][0]
        self.assertEqual(s(n, "spawn_tags"), "civilian car ambient")
        self.assertAlmostEqual(f32(n, "chance"), 0.3, places=5)

    def test_each_slot_on_its_own_ground(self):
        got = nodes_of([lot(slots=3, pos=(1000.0, 0.5, 2000.0), y="ground")], ground=lambda x, z: 1030.0 + (x - 1000.0))
        for n, _, p in got:
            m = np.frombuffer(n.get(pp.WORLD), "<f4").reshape(4, 4)
            self.assertAlmostEqual(float(m[3, 1]), 1030.5 + (float(m[3, 0]) - 1000.0), places=3)
            self.assertAlmostEqual(p[1], float(m[3, 1]), places=3)

    def test_matrix_faces_slot_yaw(self):
        n = nodes_of([lot(slots=1, yaw=30.0)])[0][0]
        m = np.frombuffer(n.get(pp.WORLD), "<f4").reshape(4, 4)
        self.assertAlmostEqual(math.degrees(math.atan2(m[2, 0], m[2, 2])), 30.0, places=3)   # forward row (x, z)


class Step(unittest.TestCase):
    def test_kind_in_step_and_schema(self):
        from steps import population
        self.assertIn("parking_lot", population.KINDS)
        sch = json.load(open(os.path.join(WS, "tools", "editor", "schema", "kinds", "parking_lot.json")))
        props = {p["name"]: p for p in sch["props"]}
        self.assertEqual({o["value"] for o in props["layout"]["options"]}, set(pp.LOT_LAYOUT))
        self.assertEqual({o["value"] for o in props["vehicles"]["options"]}, set(pp.LOT_VEHICLES) | {"custom"})
        self.assertEqual({o["value"] for o in props["status"]["options"]}, set(pp.STATUS) | {"follow"})
        self.assertEqual({o["value"] for o in props["rows"]["options"]}, set(pp.LOT_ROWS))
        self.assertLessEqual(props["slots"]["max"] * 2, pp.LOT_MAX)


CHAIR_A = "models/jc_environments/structures/modern/cafe_furniture_c/cafe_furniture_c_chair_a.lod"
BENCH = "models/jc_environments/structures/rural/elements/parkprops/rural_parkprops_bench_01.lod"
CONTAINER = "models/jc_environments/structures/industrial/cargo_container_a/cargo_container_a_full_white.lod"
_tpl = {}


def prefab_parts(lod):
    """parts as objects_place builds them for "with": "prefab" (the prop + its prefab group), before relink."""
    import objects_place as op
    if "st" not in _tpl:
        _tpl["st"] = op.Store(op.DB)
    if lod not in _tpl:
        _tpl[lod] = op.best_template(_tpl["st"], lod, "prefab")
    _, _, tpl = _tpl[lod]
    M = np.eye(4, dtype=np.float32)
    return [(op.copy_node(tpl), lod, M)] + [(op.copy_node(g), None, (rel @ M).astype(np.float32)) for g, rel in op.prefab_nodes(tpl)]


def rules(parts):
    return [p[0] for p in parts if p[0].get(pp.CLASS) == b"CContextActionRule"]


def actions(node):
    return [m for m, _ in rtpc.walk(node) if m.get(pp.CLASS) == b"CContextAction"]


class Seats(unittest.TestCase):
    """The isla_nicla chair: cafe_furniture_c_chair_a's prefab copy brings a rebel rule (template 55x41_ai_liberated); npc decides."""

    def test_auto_keeps_the_template_rule(self):
        parts = prefab_parts(CHAIR_A)
        before = len(rules(parts))
        self.assertGreaterEqual(before, 1, "the chair's template carries its sitting rule (the NPC the user saw)")
        self.assertEqual(pp.seat_npc(parts, {"asset": CHAIR_A}), [])
        self.assertEqual(len(rules(parts)), before)
        own = {a.get(pp.NODE_ID) for a in actions(parts[0][0])}
        self.assertTrue(any(r.get(pp.TARGET_ACTION) in own for r in rules(parts)), "a rule targets the chair's own action")

    def test_none_drops_rules_keeps_action(self):
        parts = prefab_parts(CHAIR_A)
        pp.seat_npc(parts, {"asset": CHAIR_A, "npc": "none"})
        self.assertEqual(rules(parts), [])
        self.assertTrue(actions(parts[0][0]), "the seat action stays on the chair")

    def test_civilian_on_a_bench(self):
        parts = prefab_parts(BENCH)
        w = pp.seat_npc(parts, {"asset": BENCH, "npc": "civilian", "npc_time": "day", "npc_chance": 0.5})
        rs = rules(parts)
        self.assertGreaterEqual(len(rs), 1)
        own = {a.get(pp.NODE_ID) for a in actions(parts[0][0])}
        for r in rs:
            self.assertIn(r.get(pp.TARGET_ACTION), own)
            self.assertEqual(s(r, "character_tags"), "vagrant")     # the bench sleep is a vagrant's in vanilla (SEAT_ROLES)
            self.assertEqual(r.get(pp.BT).split(b"\0")[0], b"ai/bts/civilian/civilian_std.bts")
            self.assertEqual((i32(r, "time_start"), i32(r, "time_end")), (900, 2100))
            self.assertAlmostEqual(f32(r, "chance"), 0.5, places=5)
            self.assertEqual(i32(r, "settlement_status"), 1)
            tgt = next(a for a in actions(parts[0][0]) if a.get(pp.NODE_ID) == r.get(pp.TARGET_ACTION))
            self.assertEqual(sum(1 for m, _ in rtpc.walk(tgt) if m.get(pp.CLASS) == b"CInteraction"), 1, "one-person action only")
        self.assertTrue(any("two-person" in x for x in w), "the bench's sit-and-talk (two people) is skipped")

    def test_role_must_fit_the_animation(self):
        # a civilian on the soldier chair / a soldier on the civilian bench crashed the game (SP g1): refused, nobody placed
        parts = prefab_parts(CHAIR_A)
        w = pp.seat_npc(parts, {"asset": CHAIR_A, "npc": "civilian"})
        self.assertEqual(rules(parts), [])
        self.assertTrue(any("skipped" in x for x in w) and any("nobody placed" in x for x in w))
        parts = prefab_parts(BENCH)
        pp.seat_npc(parts, {"asset": BENCH, "npc": "soldier"})
        self.assertEqual(rules(parts), [])

    def test_rebel_on_the_chair_not_a_grunt(self):
        parts = prefab_parts(CHAIR_A)
        pp.seat_npc(parts, {"asset": CHAIR_A, "npc": "rebel", "npc_status": "any"})
        rs = rules(parts)
        self.assertGreaterEqual(len(rs), 1)
        for r in rs:
            self.assertEqual(s(r, "character_tags"), "rebel")
            self.assertEqual(i32(r, "settlement_status"), 0)
        parts = prefab_parts(CHAIR_A)                  # staged_sitonchair2 is a rebel animation: a grunt there crashed the game
        w = pp.seat_npc(parts, {"asset": CHAIR_A, "npc": "soldier"})
        self.assertEqual(rules(parts), [])
        self.assertTrue(any("vanilla puts only rebel there" in x for x in w), w)

    def test_seat_roles_cover_the_catalogue(self):
        seats = json.load(open(os.path.join(WS, "build", "sp", "seats.json"))) if os.path.exists(os.path.join(WS, "build", "sp", "seats.json")) else []
        for e in seats:
            if e["with_rule"] >= 10:
                for act, n in e["actions"]:
                    if act.startswith("staged") and n >= 10:
                        self.assertIn(act, pp.SEAT_ROLES, e["model"])

    def test_links_survive_relink(self):
        import objects_place as op
        parts = prefab_parts(BENCH)
        pp.seat_npc(parts, {"asset": BENCH, "npc": "civilian"})
        op.relink([p[0] for p in parts], "sptest bench", keep=op.GLOBAL_IDS, share_entities=True, entity_node=True)
        ids = {m.get(pp.NODE_ID) for p in parts for m, _ in rtpc.walk(p[0])}
        for r in rules(parts):
            self.assertIn(r.get(pp.TARGET_ACTION), ids, "the rule still points at the bench's action after relink")
            ext = r.get(pp.EXT_BT)
            self.assertTrue(ext in (None, bytes(8)) or ext in ids)

    def test_no_seat_action(self):
        parts = prefab_parts(CONTAINER)
        w = pp.seat_npc(parts, {"asset": CONTAINER, "npc": "civilian"})
        self.assertEqual(rules(parts), [])
        self.assertTrue(w and "no seat action" in w[0])

    def test_bad_value(self):
        with self.assertRaises(SystemExit):
            pp.seat_npc(prefab_parts(CHAIR_A), {"asset": CHAIR_A, "npc": "dog"})


class Sp2Crashes(unittest.TestCase):
    """SP-2 in-game crashes (2026-10-25): a vagrant on a bench given the rebel-sit rule's external tree (0x14062f948) and the
    two-person `discuss` activity (0x140a46645; `grief` has the same second person and is dropped too)."""

    def test_bench_civilian_is_a_vanilla_civilian_rule(self):
        parts = prefab_parts(BENCH)
        pp.seat_npc(parts, {"asset": BENCH, "npc": "civilian"})
        rs = rules(parts)
        self.assertTrue(rs)
        for r in rs:
            self.assertEqual(s(r, "character_tags"), "vagrant")
            tpl = pp.seat_template(pp.SEAT_ROLES["staged_sleep_on_bench"]["civilian"][1], "staged_sleep_on_bench", "vagrant")
            self.assertEqual([c.get(pp.CLASS) for c in r.children], [c.get(pp.CLASS) for c in tpl.children],
                             "the vanilla vagrant rule's own children (its tree), not the rebel sit's")
            self.assertIn(r.get(pp.EXT_BT), (None, bytes(8)))
            self.assertEqual(r.get(pp.BT).split(bytes(1))[0], b"ai/bts/civilian/civilian_std.bts")
        self.assertFalse(any(p[0].get(pp.CLASS) == b"CExternalBehaviorTree" for p in parts))

    def test_every_activity_is_one_person(self):
        for key, (f, an, roles) in pp.ACTIVITIES.items():
            _, act = pp.target_rule(f, an)
            users = sum(1 for m, _ in rtpc.walk(act) if m.get(pp.CLASS) == b"CInteraction")
            self.assertEqual(users, 1, key)


class Sync(unittest.TestCase):
    def test_population_reloads_live(self):
        """SP g1 (in-game): a reloaded population location re-arms its rules, so the plan reloads it instead of a restart."""
        import sync_plan
        for rel in ("locations/world_locations/jc3mod_x/island_population.nl", "locations/world_locations/jc3mod_x/island_population_3x5.nl"):
            kind = sync_plan.classify(rel)[0]
            self.assertEqual(kind, "location", rel)


class Fixture(unittest.TestCase):
    """godot/editor/core/parking.gd draws the slots on the map: the same positions for these cases (run_sp_tests.gd reads it)."""
    CASES = [dict(slots=4), dict(slots=3, rows=2, yaw=30.0), dict(slots=2, layout="angled", yaw=-120.0),
             dict(slots=3, layout="parallel", rows=2, spacing=7.0, row_gap=3.0), dict(slots=6, facing="mixed", yaw=10.0)]

    def test_write_fixture(self):
        out = []
        for k, c in enumerate(self.CASES):
            o = lot(name="fx%d" % k, pos=(100.0, 0.0, 200.0), **c)
            out.append({"name": o["name"], "props": c, "slots": [[round(x, 4), round(z, 4), round(y, 4)] for x, z, y in pp.lot_slots(o)]})
        os.makedirs(os.path.dirname(FIXTURE), exist_ok=True)
        json.dump(out, open(FIXTURE, "w"), indent=1)
        self.assertTrue(os.path.exists(FIXTURE))


if __name__ == "__main__":
    unittest.main()
