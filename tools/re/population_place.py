"""X1: population objects from the project: parked vehicles, people spots (guards / civilians), guard groups, cover points, POIs
(docs/research/X1_population.md §3, docs/population.md).

Every object is a deep copy of a vanilla node (so nothing is left to a guess), with fresh ids (objects_place.relink) and its script
events emptied:
  parked_vehicle   CPlacementRule        Guardia Alpha `military_car`: vehicle tags (checked like G3's, traffic_rule.select), chance,
                                         time window, settlement status; ground_snap 1; no spawn point
  parking_lot      CPlacementRule / slot  rows of parked_vehicle rules with the vanilla lot spacing (lot_slots), vehicle presets incl. the
                                         vanilla civilian oppressed / liberated pair per slot (status follow), each slot on its own ground
  people_spot     CContextActionRule +  stand: the vanilla action (+ its rule) of the activity (pacing, sentry, fishing, ...), the rule's
                   CContextAction        7BD1D1BB points at the action; patrol: the rule of a patrol action (+ its external patrol tree) whose
                   (+ patrol path)       ai_path is OUR CAIPathObject (copy of the path in this file); use: only the action (no rule), wandering
                                         civilians pick it up; group: CCombatantRule + SSpawnPoints (+ the area-of-operations object)
  cover_point      CCoverPoint            single point, a line (wall / sandbags, both sides) or a ring (building footprint); spacing 1.5 m,
                                         1.16 m from the face, facing it, window +-60 (vanilla medians, X1_population.md §1.3)
  poi              CPOI                   Guardia Alpha `poi_main` without an attach object

spec.json (written by the population step):
  {"name": "island_population", "folder": "locations/world_locations/<ns>/", "index": "dlc/.../..._world.bin", "heightmap": "<hm.npy>",
   "cell": [cx, cz], "objects": [{"kind", "name", "tag", "pos": [x, y, z], "y": "ground" (optional), "yaw", "location" (optional), ...}]}
Per kind, see PARKED / PEOPLE / COVER / POI_KEYS. Writes <folder><location>.nl per location and the index rows (--index-from = the
rows to keep, like objects_place).
"""
import copy
import json
import math
import os
import struct
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "adf"))
import rtpc  # noqa: E402
import propfile  # noqa: E402
import r6_build as rb  # noqa: E402
import ai_objects as ao  # noqa: E402
import traffic_rule  # noqa: E402
from r6_build import H, HX, NAME, NAME_HASH, WORLD, i32, oid_bytes, insert_sorted  # noqa: E402

CLASS, NODE_ID = 0x1473B179, 0xCFFF8405
ROOT_NAME = ao.ROOT_NAME
LEAD = "jc3mod node "

ALPHA = "locations/region_01/military/outposts/alpha/outpost_guardia_alpha"
FV_OPP = "locations/region_02/fishing_villages/fishing_village_01/fishing_village_01_ai_oppressed"
FV_AI = "locations/region_02/fishing_villages/fishing_village_01/fishing_village_01_ai"
CHECKPOINT = "locations/region_01/military/checkpoints/province_a_roadway_1x2_lanes_tunnel_01"
HARBOR = "locations/region_01/military/harbor_01/harbor_01_main_combat"
TOWN01_LIB = "locations/region_02/civilian/town_01/town_01_ai_liberated"
TOWN02_LIB = "locations/region_02/civilian/town_02/town_02_ai_liberated"
TOWN02_OPP = "locations/region_02/civilian/town_02/town_02_ai_oppressed"
TOWN05_LIB = "locations/region_02/civilian/town_05/town_05_ai_liberated"
FV04_LIB = "locations/region_02/fishing_villages/fishing_village_04/fishing_village_04_ai_liberated"
CAPITAL_AI = "locations/region_03/capital_city/capital_city_ai"
FV_LIB = "locations/region_02/fishing_villages/fishing_village_01/fishing_village_01_ai_liberated"
FV02_LIB = "locations/region_02/fishing_villages/fishing_village_02/fishing_village_02_ai_liberated"

# property hashes (names verified against schema/vanilla/<Class>.json or the survey dumps)
P = {k: H(k) for k in (
    "spawn_tags", "chance", "time_start", "time_end", "settlement_status", "region_status", "distance_limit", "ground_snap",
    "orientation", "character_tags", "weapon_tags", "spawn_count", "start_active", "min_angle", "max_angle", "peek_left",
    "peek_right", "peek_up", "standing", "min_dist_from_target", "label_key", "show_on_map", "show_gps", "is_minor",
    "attach_object", "type", "ai_path", "Civilian", "staged_only", "max_occupants", "StopAtPoints")}
TARGET_ACTION, BT, EXT_BT, AOO_REF = 0x7BD1D1BB, 0xF03642AD, 0x0897EE0B, 0x7BB5FA9B

TIME = {"any": (0, 0), "day": (900, 2100), "night": (2100, 900)}
STATUS = {"any": 0, "oppressed": 1, "liberated": 2}      # CSpawnRule::settlement_status (X1_population.md 1.1; 1 = not liberated)

# people: activity -> (vanilla file, action node name, roles that may use it); the rule of the action is the one pointing at it
ACTIVITIES = {
    "pace": (ALPHA, "context_action_mil_pacingonspot", ("soldier", "rebel")),
    "sentry": (ALPHA, "context_action_rebel_sentry_guard", ("soldier", "rebel")),
    "sit": (ALPHA, "staged_sitonchair2", ("soldier", "rebel")),
    "lean": (FV_OPP, "context_action_mil_lean_on_wall", ("soldier", "rebel")),
    "fish": (FV_OPP, "context_action_civ_stand_and_fish", ("civilian",)),
    "sweep": (FV_OPP, "context_action_civ_sweep_floor", ("civilian",)),
    "graffiti": (FV_OPP, "context_action_civ_cleangrafitti", ("civilian",)),
    "debris": (FV_OPP, "context_action_civ_gothroughdebris", ("civilian",)),
    "bus_stop": (FV_OPP, "context_action_civ_wait_at_busstop", ("civilian",)),
    # "grief" (context_action_civ_sit_on_stairs_grief) dropped 2026-10-25: two people (SCAChild), like "discuss", which crashed the game
    # SP (2026-10-25): more vanilla activities whose action stands alone (no prop needed) and has a rule (sp_census.py; build/sp/act_templates.py)
    "binoculars": (CHECKPOINT, "context_action_mil_stand_binoculars", ("soldier", "rebel")),
    "clipboard": (HARBOR, "context_action_mil_stand_clippboard", ("soldier", "rebel")),
    "pickaxe": (TOWN02_LIB, "context_action_worker_pickaxe", ("civilian",)),
    "grapes": (TOWN05_LIB, "context_action_civ_pickgrape_standing", ("civilian",)),
    "grapes_kneel": (TOWN02_OPP, "context_action_civ_pickgrape_kneeling", ("civilian",)),
    "band": (TOWN02_LIB, "context_action_listentoband_01", ("civilian",)),
    "watch": (TOWN02_LIB, "context_action_civ_stand_watch", ("civilian",)),
    "photo": (FV04_LIB, "contextaction_civ_tourist_take_photo", ("civilian",)),
    "selfie": (TOWN01_LIB, "contextaction_civ_tourist_selfie", ("civilian",)),
    "railing": (CAPITAL_AI, "context_action_civ_lean_on_railing", ("civilian",)),
    "beg": (FV_OPP, "contextaction_civ_vagrant_sit_beg", ("civilian",)),
}
USE = {"bench": (FV_AI, "systemic_sitonbench_oppressed"), "wall": (FV_AI, "systemic_lean_on_wall")}   # non-staged: no rule needed
PATROL_RULE = (ALPHA, "patrol_context_action")             # the rule targeting this patrol action gives the external patrol tree
ROLES = {"soldier": ("grunt", "grunt", "ai/bts/enemies/gen_soldier/gen_soldier.bts", 1),
         "rebel": ("rebel", "grunt", "ai/bts/enemies/gen_soldier/gen_soldier.bts", 2),
         "civilian": (None, None, "ai/bts/civilian/civilian_std.bts", 1)}      # tags, weapon tags, behaviour tree, default status
GROUP_TEMPLATE = (ALPHA, "CCombatantRule")
COVER_TEMPLATE = (ALPHA, "CCoverPoint", "coverpoint_peek_right_1")
POI_TEMPLATE = (ALPHA, "CPOI", "poi_main")
PLACEMENT_TEMPLATE = (ALPHA, "CPlacementRule", "military_car")

COVER_OFFSET, COVER_SPACING, COVER_MAX = 1.16, 1.5, 600
GROUND_Y = "ground"

_files = {}


def load(path):
    if path not in _files:
        _files[path] = rtpc.parse(rb.vanilla(path + ".blo"))
    return _files[path]


def find(path, cls, name=None):
    for n in ao.walk(load(path)):
        if n.get(CLASS) == cls.encode() and (name is None or n.get(NAME) == name.encode()):
            return n
    raise SystemExit("template %s %s not found in %s" % (cls, name, path))


def target_rule(path, action_name):
    """(CContextActionRule, CContextAction) of the vanilla file whose rule points at the action called `action_name`."""
    root = load(path)
    byid = {n.get(NODE_ID): n for n in ao.walk(root) if n.get(NODE_ID)}
    for n in ao.walk(root):
        if n.get(CLASS) == b"CContextActionRule":
            t = byid.get(n.get(TARGET_ACTION))
            if t is not None and t.get(NAME) == action_name.encode():
                return n, t
    raise SystemExit("no rule targets %s in %s" % (action_name, path))


def external_tree(path, rule):
    """The CExternalBehaviorTree a rule names (property 0897EE0B) in its file, or None."""
    ref = rule.get(EXT_BT)
    if not ref or ref == bytes(8):
        return None
    for n in ao.walk(load(path)):
        if n.get(NODE_ID) == ref:
            return n
    return None


# ---------------------------------------------------------------- node helpers
def clone(n):
    return copy.deepcopy(n)


def matrix(pos, yaw=0.0):
    """Row-vector world matrix: yaw about +Y, +90 turns +X to -Z (objects_place.yaw_matrix)."""
    a = math.radians(yaw)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, -s, 0], [0, 1, 0, 0], [s, 0, c, 0], [pos[0], pos[1], pos[2], 1]], np.float32).tobytes()


def clear_events(n):
    for m, _ in rtpc.walk(n):
        for i, (h, t, v) in enumerate(m.props):
            if t == 14:
                m.props[i] = (h, t, struct.pack("<I", 0))


def put(n, key, value, soft=False):
    """Set a property by name (P) or hash, keeping its type: int -> i32, float -> f32, str -> bytes. soft: skip a property the
    class does not have (CCombatantRule has no behaviour tree / chance)."""
    h = P[key] if isinstance(key, str) else key
    t = next((tt for k, tt, _ in n.props if k == h), None)
    if t is None and soft:
        return
    if t is None:
        raise SystemExit("%s has no property %s" % ((n.get(CLASS) or b"?").decode(), key if isinstance(key, str) else "%08X" % key))
    if t == 1:
        n.set(h, struct.pack("<i", int(value)))
    elif t == 2:
        n.set(h, struct.pack("<f", float(value)))
    elif t == 3:
        n.set(h, str(value).encode())
    else:
        raise SystemExit("put: property %s has type %d" % (key, t))


def finish(top, name, tag, pos, yaw=0.0, extra=()):
    """Name + position of a copied top-level node; events emptied; ids renewed for it and everything below / alongside (`extra`)."""
    top.set(NAME, name.encode())
    top.set(NAME_HASH, i32(struct.unpack("<i", struct.pack("<I", H(name)))[0]))
    top.set(WORLD, matrix(pos, yaw))
    for n in (top,) + tuple(extra):
        clear_events(n)
    from objects_place import relink
    warns = [w for w in relink([top] + list(extra), tag) if ".7BD1D1BB " not in w and ".0897EE0B " not in w]
    top.name = H(LEAD + tag)
    for k, n in enumerate(extra):
        n.name = H(LEAD + tag + " x%d" % k)
    return warns


def time_window(o, n):
    ts, te = TIME[o.get("time", "any")]
    put(n, "time_start", ts)
    put(n, "time_end", te)


def check_choice(what, v, options):
    if v not in options:
        raise SystemExit("%s: %r is not one of %s" % (what, v, ", ".join(map(str, options))))


# ---------------------------------------------------------------- parked vehicle (X1b)
_defs = {}


def vehicle_defs():
    if "d" not in _defs:
        _defs["d"] = traffic_rule.vehicle_defs(rb.store())
    return _defs["d"]


def check_tags(name, tags):
    """The vehicle definitions a tag expression selects (like G3's rules); refuses an expression that selects none."""
    m, unknown = traffic_rule.select(vehicle_defs(), tags)
    if not m:
        raise SystemExit("parked_vehicle %s: the tags %r select no vehicle definition (unknown: %s): the rule would never spawn. "
                         "Tags of the vanilla rules: `python tools/re/traffic_rule.py templates`" % (name, tags, ", ".join(unknown) or "none"))
    return m


def parked_node(o):
    tags = str(o.get("tags") or "civilian car, ambient").strip()
    check_tags(o["name"], tags)
    chance = float(o.get("chance", 0.3))
    if not 0 < chance <= 1:
        raise SystemExit("parked_vehicle %s: chance %g not in (0, 1]" % (o["name"], chance))
    check_choice("parked_vehicle %s time" % o["name"], o.get("time", "any"), TIME)
    check_choice("parked_vehicle %s status" % o["name"], o.get("status", "any"), STATUS)
    n = clone(find(*PLACEMENT_TEMPLATE))
    put(n, "spawn_tags", tags)
    put(n, "chance", chance)
    time_window(o, n)
    put(n, "settlement_status", STATUS[o.get("status", "any")])
    put(n, "region_status", 0)
    put(n, "distance_limit", float(o.get("distance_limit", 1200)))
    put(n, "ground_snap", 1)
    put(n, "orientation", 0)
    return [(n, finish(n, o["name"], o["tag"], o["pos"], o.get("yaw", 0.0)))]


# ---------------------------------------------------------------- parking lot (SP, 2026-10-25)
# Vanilla town lots (sp_census.py lots, docs/research/SP_spawns.md §3): one CPlacementRule per slot per settlement state, slots
# 3.75-3.9 m apart side by side (355 of 490 lots of 3+ slots are perpendicular rows, 38 parallel, 24 angled), cars in a row facing
# one way or flipped 180 at random, chance 0.3, day (900-2100) or any time, tags 'civilian car, ambient oppressed' at settlement
# status 1 + 'civilian car, ambient' at status 2 on the SAME slot (the pair switches the cars when the town is liberated).
LOT_LAYOUT = {   # layout -> (default spacing along the row m, default distance between the two rows' centres m, car yaw offset deg)
    "perpendicular": (3.8, 5.6, 0.0),
    "angled": (4.4, 6.0, 45.0),
    "parallel": (6.5, 2.6, 90.0),
}
LOT_VEHICLES = {  # preset -> (oppressed / any tags, liberated tags of the vanilla pair or None)
    "civilian": ("civilian car, ambient oppressed", "civilian car, ambient"),
    "military": ("military,vehicle,ground,car,unarmored", None),
    "rebel": ("rebel,vehicle,ground,car,unarmored", None),
    "trucks": ("truck commercial old", None),
    "military_trucks": ("military,truck,unarmored", None),
}
LOT_MAX = 48     # slots per lot (the largest vanilla cluster: 48 rules)
MIXED_FLIP = (1, 2, 4)   # facing mixed: slot i of row r turns 180 when (3 i + r) % 7 is one of these (an irregular, fixed 3-in-7 pattern)
LOT_ROWS = (1, 2)


def lot_slots(o):
    """[(x, z, yaw)] world slot transforms of a parking lot: `slots` per row, `rows` 1 or 2 (back to back: the second row faces the
    other way), `layout`, `spacing`, `row_gap`, `facing` same / mixed (a fixed irregular 3 in 7 of the cars turned 180, as vanilla rows).
    The lot's frame: rows run along its local X, cars face its local +Z (row 2: -Z); entity yaw turns the whole lot like any entity
    (Transforms.rot / matrix: local (x, z) -> (x c + z s, -x s + z c)). Mirrored in godot/editor/core/parking.gd."""
    layout = o.get("layout", "perpendicular")
    check_choice("parking_lot %s layout" % o["name"], layout, LOT_LAYOUT)
    spacing0, gap0, yoff = LOT_LAYOUT[layout]
    n, rows = int(o.get("slots", 6)), int(o.get("rows", 1))
    check_choice("parking_lot %s rows" % o["name"], rows, LOT_ROWS)
    if not 1 <= n * rows <= LOT_MAX:
        raise SystemExit("parking_lot %s: %d slots x %d rows = %d, allowed 1..%d" % (o["name"], n, rows, n * rows, LOT_MAX))
    spacing = float(o.get("spacing") or spacing0)
    gap = float(o.get("row_gap") or gap0)
    facing = o.get("facing", "same")
    check_choice("parking_lot %s facing" % o["name"], facing, ("same", "mixed"))
    yaw0 = float(o.get("yaw", 0.0))
    a = math.radians(yaw0)
    c, s = math.cos(a), math.sin(a)
    out = []
    for r in range(rows):
        lz = 0.0 if rows == 1 else (gap / 2 if r == 0 else -gap / 2)
        for i in range(n):
            lx = (i - (n - 1) / 2.0) * spacing
            yaw = yaw0 + (yoff if r == 0 else 180.0 - yoff)
            if facing == "mixed" and (3 * i + r) % 7 in MIXED_FLIP:
                yaw += 180.0
            out.append((o["pos"][0] + lx * c + lz * s, o["pos"][2] - lx * s + lz * c, (yaw + 180.0) % 360.0 - 180.0))
    return out


def lot_nodes(o, ground):
    """A parking lot = one parked_vehicle rule per slot (two per slot for the vanilla civilian pair at status 'follow')."""
    name = o["name"]
    preset = o.get("vehicles", "civilian")
    check_choice("parking_lot %s vehicles" % name, preset, tuple(LOT_VEHICLES) + ("custom",))
    status = o.get("status", "any")
    check_choice("parking_lot %s status" % name, status, tuple(STATUS) + ("follow",))
    if preset == "custom":
        if not str(o.get("tags") or "").strip():
            raise SystemExit("parking_lot %s: vehicles custom needs tags" % name)
        opp, lib = str(o["tags"]).strip(), None
    else:
        opp, lib = LOT_VEHICLES[preset]
        if o.get("tags"):
            opp, lib = str(o["tags"]).strip(), None
    if status == "follow" and lib is None:
        raise SystemExit("parking_lot %s: status follow (the vanilla oppressed / liberated pair) needs vehicles civilian" % name)
    # one tag set per state: follow = the vanilla pair; else one rule (liberated -> the preset's liberated cars when it has them)
    if status == "follow":
        states = [("oppressed", opp, "_o"), ("liberated", lib, "_l")]
    elif status == "liberated" and lib:
        states = [("liberated", lib, "")]
    elif status == "any" and lib:
        states = [("any", lib, "")]
    else:
        states = [(status, opp, "")]
    out = []
    for k, (x, z, yaw) in enumerate(lot_slots(o)):
        y = ground(x, z) + float(o["pos"][1]) if o.get("y") == GROUND_Y else float(o["pos"][1])
        for st, tags, suf in states:
            so = {k2: o[k2] for k2 in ("chance", "time", "distance_limit") if k2 in o}
            so.update(name="%s_s%02d%s" % (name, k + 1, suf), tag="%s s%d%s" % (o["tag"], k + 1, suf), tags=tags, status=st,
                      pos=(x, y, z), yaw=yaw)
            so.setdefault("chance", 0.3)
            out += parked_node(so)
    return out


# ---------------------------------------------------------------- people (X1c)
def set_rule(rule, o, role):
    tags, wtags, bt, default_status = ROLES[role]
    if o.get("tags") or tags:
        put(rule, "character_tags", o.get("tags") or tags)
    if wtags:
        put(rule, "weapon_tags", wtags)
    put(rule, BT, bt, soft=True)
    check_choice("people_spot %s status" % o["name"], o.get("status", "default"), ("default",) + tuple(STATUS))
    put(rule, "settlement_status", default_status if o.get("status", "default") == "default" else STATUS[o["status"]])
    put(rule, "region_status", 0)
    put(rule, "distance_limit", float(o.get("distance_limit", 1200)))
    check_choice("people_spot %s time" % o["name"], o.get("time", "any"), TIME)
    time_window(o, rule)
    put(rule, "chance", float(o.get("chance", 1.0)), soft=True)


def spot_nodes(o, path_pts=None):
    """[(top node, warnings)] of a people spot: stand / patrol / use / group."""
    beh, role = o.get("behaviour", "stand"), o.get("role", "soldier")
    check_choice("people_spot %s behaviour" % o["name"], beh, ("stand", "patrol", "use", "group"))
    check_choice("people_spot %s role" % o["name"], role, ROLES)
    pos, yaw, name, tag = o["pos"], o.get("yaw", 0.0), o["name"], o["tag"]
    if beh == "use":
        key = o.get("activity", "bench")
        check_choice("people_spot %s activity" % name, key, USE)
        f, an = USE[key]
        act = clone(find(f, "CContextAction", an))
        return [(act, finish(act, name + "_action", tag, pos, yaw))]
    if beh == "group":
        return group_nodes(o)
    if beh == "patrol":
        if not path_pts or len(path_pts) < 2:
            raise SystemExit("people_spot %s: behaviour patrol needs a patrol_path (props.path = the entity name; 2+ points)" % name)
        pf, pan = PATROL_RULE
        pat = find(pf, "CContextActionPatrol", pan)
        byid = {n.get(NODE_ID): n for n in ao.walk(load(pf)) if n.get(NODE_ID)}
        rule = next(n for n in ao.walk(load(pf)) if n.get(CLASS) == b"CContextActionRule" and n.get(TARGET_ACTION) == pat.get(NODE_ID))
        ext = external_tree(pf, rule)
        rule = clone(rule)
        ppath, pact, P_ = ao.patrol_nodes({"name": name + "_path", "tag": tag + " path", "points": path_pts,
                                           "width": o.get("width", 1.0), "max_occupants": o.get("max_occupants", 1),
                                           "civilian": role == "civilian", "stop_at_points": o.get("stop_at_points", False)})
        set_rule(rule, o, role)
        extra = [clone(ext)] if ext is not None else []
        w = finish(rule, name, tag, pos, yaw, extra)
        rule.set(TARGET_ACTION, pact.get(rb.OID))
        if ext is not None:
            rule.set(EXT_BT, extra[0].get(NODE_ID))
        del byid
        return [(rule, w), (ppath, []), (pact, [])] + [(e, []) for e in extra]
    key = o.get("activity", "pace" if role != "civilian" else "fish")
    check_choice("people_spot %s activity" % name, key, ACTIVITIES)
    f, an, roles = ACTIVITIES[key]
    if role not in roles:
        raise SystemExit("people_spot %s: activity %s is for %s, not %s" % (name, key, "/".join(roles), role))
    rule0, act = target_rule(f, an)
    e = external_tree(f, rule0)                          # SP: a top-level external tree the rule names comes along (as patrols)
    ext = clone(e) if e is not None and not any(c is e for c in rule0.children) else None
    rule, act = clone(rule0), clone(act)
    set_rule(rule, o, role)
    w = finish(rule, name, tag, pos, yaw, [act] + ([ext] if ext is not None else []))
    act.set(WORLD, matrix(pos, yaw))
    act.set(NAME, (name + "_action").encode())
    rule.set(TARGET_ACTION, act.get(NODE_ID))
    if ext is not None:
        ext.set(WORLD, matrix(pos, yaw)) if ext.get(WORLD) is not None else None
        rule.set(EXT_BT, ext.get(NODE_ID))
        return [(rule, w), (act, []), (ext, [])]
    return [(rule, w), (act, [])]


def group_nodes(o):
    """Guard group: a CCombatantRule with spawn points on a ring round the spot (spawn_count 1-4)."""
    name, tag, pos = o["name"], o["tag"], o["pos"]
    count = int(o.get("count", 3))
    if not 1 <= count <= 4:
        raise SystemExit("people_spot %s: count %d not in 1..4 (vanilla spawn_count)" % (name, count))
    f, cls = GROUP_TEMPLATE
    t = find(f, cls)
    rule = clone(t)
    sp0 = clone(next(c for c in t.children if c.get(CLASS) == b"SSpawnPoint"))
    aoo_id = t.children[0].get(AOO_REF)
    aoo = clone(next(n for n in ao.walk(load(f)) if n.get(NODE_ID) == aoo_id))
    rule.children = []
    r, m = float(o.get("radius", 3.0)), count + 2
    for k in range(m):
        c = clone(sp0)
        a = 2 * math.pi * k / m
        c.set(WORLD, matrix((r * math.sin(a), 0.0, r * math.cos(a)), 0.0))
        c.set(NAME, ("%s_sp%d" % (name, k)).encode())
        rule.children.append(c)
    set_rule(rule, dict(o, role="soldier"), o.get("role", "soldier"))
    put(rule, "spawn_count", count)
    put(rule, "start_active", 1)
    w = finish(rule, name, tag, pos, o.get("yaw", 0.0), [aoo])
    aoo.set(WORLD, matrix(pos, o.get("yaw", 0.0)))
    for c in rule.children:
        c.set(AOO_REF, aoo.get(NODE_ID))
    return [(rule, w), (aoo, [])]


# ---------------------------------------------------------------- cover points (X1d)
def cover_window(kind, standing):
    """(min_angle, max_angle, peek_left, peek_right, peek_up, standing) of a cover point (vanilla windows, X1_population.md 1.3):
    straight runs +-60 peeking up; corners asymmetric (-30..60 peek left / -60..30 peek right; standing: -70..30 / -30..70)."""
    if kind == "straight":
        return -60, 60, 0, 0, 1, 0
    left = kind == "corner_left"
    if standing:
        return (-70, 30, 1, 0, 0, 1) if left else (-30, 70, 0, 1, 0, 1)
    return (-30, 60, 1, 0, 0, 0) if left else (-60, 30, 0, 1, 0, 0)


def facing_yaw(out):
    """Matrix yaw (deg) of a cover point whose forward points opposite to `out` (the outward direction from the obstacle): the
    vanilla rule 'yaw - direction of the offset = 180'."""
    return math.degrees(math.atan2(-out[0], -out[1]))


def cover_points(o):
    """[(x, z, yaw, kind)] for a cover entity: shape point / line / ring in world coordinates (o["points"] are world x,z)."""
    shape = o.get("shape", "point")
    check_choice("cover_point %s shape" % o["name"], shape, ("point", "line", "ring"))
    off, step = float(o.get("offset", COVER_OFFSET)), float(o.get("spacing", COVER_SPACING))
    if not (0.3 <= off <= 4 and 0.6 <= step <= 6):
        raise SystemExit("cover_point %s: offset %g (0.3..4 m) / spacing %g (0.6..6 m)" % (o["name"], off, step))
    if shape == "point":
        return [(o["pos"][0], o["pos"][2], float(o.get("yaw", 0.0)), "straight")]
    pts = [np.asarray([p[0], p[-1]], float) for p in o.get("points", [])]
    if len(pts) < (3 if shape == "ring" else 2):
        raise SystemExit("cover_point %s: shape %s needs %d+ points" % (o["name"], shape, 3 if shape == "ring" else 2))
    res = []
    if shape == "ring":
        area = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))
        ccw = area > 0
        edges = [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
        sides = [1.0 if not ccw else -1.0]
    else:
        edges = list(zip(pts[:-1], pts[1:]))
        sides = {"both": (1.0, -1.0), "left": (1.0,), "right": (-1.0,)}[o.get("sides", "both")]
    def normal(a, b, s):
        d = (b - a) / max(np.linalg.norm(b - a), 1e-9)
        return s * np.array([-d[1], d[0]])               # (x,z) rotated: s=+1 -> left of the walking direction in (x,z) plane
    for i, (a, b) in enumerate(edges):
        L = float(np.linalg.norm(b - a))
        if L < 0.5:
            continue
        n = max(1, int(L // step))
        for s in sides:
            nv = normal(a, b, s)
            for k in range(n):
                p = a + (b - a) * ((k + 0.5) / n) + nv * off
                res.append((float(p[0]), float(p[1]), facing_yaw(nv), "straight"))
    # corners: one left / right pair at every convex corner of a ring, or at the two ends of a line side
    corner = []
    if shape == "ring":
        for i in range(len(pts)):
            pa, pc, pb = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            n1, n2 = normal(pa, pc, sides[0]), normal(pc, pb, sides[0])
            bis = n1 + n2
            if np.linalg.norm(bis) < 0.4:
                continue                                # nearly straight / concave
            corner.append((pc, bis / np.linalg.norm(bis)))
    else:
        for a, b, out in ((pts[0], pts[1], -1), (pts[-1], pts[-2], 1)):
            d = (b - a) / max(np.linalg.norm(b - a), 1e-9)
            corner.append((a, -d))
    for pc, out in corner:
        t = np.array([-out[1], out[0]])
        for kind, sg in (("corner_left", 1), ("corner_right", -1)):
            p = pc + out * off + t * sg * 0.75
            res.append((float(p[0]), float(p[1]), facing_yaw(out), kind))
    if len(res) > COVER_MAX:
        raise SystemExit("cover_point %s: %d points (max %d): shorten the line / use a larger spacing" % (o["name"], len(res), COVER_MAX))
    return res


def cover_nodes(o, ground):
    standing = bool(o.get("standing", False))
    min_dist = int(o.get("min_dist", 2))
    out = []
    for k, (x, z, yaw, kind) in enumerate(cover_points(o)):
        n = clone(find(*COVER_TEMPLATE))
        mn, mx, pl, pr, pu, st = cover_window(kind, standing)
        put(n, "min_angle", mn)
        put(n, "max_angle", mx)
        put(n, "peek_left", pl)
        put(n, "peek_right", pr)
        put(n, "peek_up", pu)
        put(n, "standing", st)
        put(n, "min_dist_from_target", min_dist)
        y = ground(x, z) if o.get("y") == GROUND_Y else o["pos"][1]
        out.append((n, finish(n, "%s_%d" % (o["name"], k), "%s %d" % (o["tag"], k), (x, y, z), yaw)))
    return out


# ---------------------------------------------------------------- poi
def poi_node(o):
    n = clone(find(*POI_TEMPLATE))
    n.set(P["attach_object"], bytes(8))
    if o.get("label"):
        put(n, "label_key", o["label"])
    put(n, "show_on_map", 1 if o.get("show_on_map", True) else 0)
    put(n, "show_gps", 1 if o.get("show_gps", False) else 0)
    put(n, "is_minor", 1 if o.get("minor", True) else 0)
    return [(n, finish(n, o["name"], o["tag"], o["pos"], o.get("yaw", 0.0)))]


# ---------------------------------------------------------------- seat props: who sits there (SP, 2026-10-25)
# 15 vanilla seat models carry their own CContextAction as a child of the CRigidObject (park benches, cafe chairs, beach chairs and
# towels, the rural cafe chair, the wooden desk, ammo crates; sp_census.py seats), and a CContextActionRule in the same file points
# at it (7BD1D1BB) on most instances: that rule is a person sitting there. A "with": "prefab" copy takes the rule along when the
# chosen template file has one (prefab_nodes links it by that id): the isla_nicla cafe chairs (template 55x41_ai_liberated) bring a
# rebel grunt at settlement status 2, which passes outside any settlement. `npc` decides instead of the template.
NPC = ("auto", "none", "civilian", "soldier", "rebel")
# seat action -> {role: the character tags vanilla uses for it}: roles seen on >= 10 vanilla rules of that action (SP census 2026-10-25)
SEAT_ROLES = {   # action -> {role: (vanilla character tags, a vanilla file whose rule seats exactly that on that action: the template)}
    "staged_sitonchair": {"civilian": ("civilian oppressed", "locations/region_01/military/checkpoints/province_a_roadway_straight_02"),
                          "soldier": ("grunt", "locations/region_01/military/checkpoints/province_c_sentry_04"),
                          "rebel": ("rebel", "locations/region_02/military/transmitter_02/transmitter_02_combat")},
    "staged_sitonchair2": {"rebel": ("rebel", CHECKPOINT)},
    "staged_sitonchair_cleangun": {"rebel": ("rebel", FV_LIB)},
    "staged_sit_and_talk": {"civilian": ("civilian", "locations/region_02/civilian/town_01/town_01_ai")},   # two people: own rule only
    "staged_sleep_on_bench": {"civilian": ("vagrant", "locations/region_02/civilian/town_01/town_01_ai")},
    "staged_lieonbeachchair": {"civilian": ("civilian beach", "locations/region_03/capital_city/capital_city_downtown_01")},
    "staged_contextaction_civ_beach_sitontowel": {"civilian": ("beach", FV02_LIB)},
    "staged_civ_beach_lieontowel": {"civilian": ("civilian beach", FV02_LIB)},
    "context_action_military_hunchoverdesk": {
        "soldier": ("grunt", "locations/region_01/military/cima_gallo/centcom/cima_gallo_centcom_main_combat"),
        "rebel": ("rebel", "locations/region_01/military/harbor_02/harbor_02_b_chaos")},
    "staged_rebel_sitonbox": {"rebel": ("rebel", "locations/region_02/civilian/town_05/town_05_ai_liberated")},
    "context_action_reb_sitandplaycards_child": {"rebel": ("rebel", FV_LIB)},
}


def seat_template(path, action_name, tags):
    """The CContextActionRule of a vanilla file that points at an action called `action_name` with exactly these character tags."""
    root = load(path)
    byid = {n.get(NODE_ID): n for n in ao.walk(root) if n.get(NODE_ID)}
    for n in ao.walk(root):
        if n.get(CLASS) == b"CContextActionRule" and (n.get(P["character_tags"]) or b"").split(b"\0")[0].decode().strip() == tags:
            t = byid.get(n.get(TARGET_ACTION))
            if t is not None and t.get(NAME) == action_name.encode():
                return n
    raise SystemExit("no %r rule on %s in %s" % (tags, action_name, path))


def seat_npc(parts, ob):
    """`npc` of a placed prop (objects_place, before relink): parts = [(node, lod, world matrix)], parts[0] the prop itself.
    auto: as the vanilla template (nothing changed); none: every CContextActionRule of the copy is dropped (the seat's action stays:
    systemic ones such as the park bench's are used by passing civilians); civilian / soldier / rebel: the copy's rules are replaced
    by one rule per staged action of the prop where vanilla seats that role (SEAT_ROLES): the copy's own rule when it already seats
    that role, else a clone of a vanilla rule seating exactly that role on that action; only the conditions change (npc_status, default
    by role, npc_time, npc_chance) and npc_tags if given. Returns warnings."""
    npc = ob.get("npc", "auto")
    check_choice("prop %s npc" % ob.get("asset", "?"), npc, NPC)
    if npc == "auto":
        return []
    name = ob.get("name") or ob.get("asset", "prop").rsplit("/", 1)[-1][:-4]
    old = {}
    for pn, _, _ in parts:
        if pn.get(CLASS) == b"CContextActionRule":
            old.setdefault(pn.get(TARGET_ACTION), pn)
    parts[:] = [p for p in parts if p[0].get(CLASS) != b"CContextActionRule"]
    if npc == "none":
        return []
    acts = [m for m, _ in rtpc.walk(parts[0][0]) if m.get(CLASS) == b"CContextAction"]
    staged = [a for a in acts if struct.unpack("<i", a.get(P["staged_only"]) or b"\0\0\0\0")[0] == 1]
    if not acts:
        return ["npc %s: the model has no seat action (CContextAction), nobody can sit there: use a seat model "
                "(benches, cafe chairs, beach chairs ...)" % npc]
    # a two-person interaction (staged_sit_and_talk: two CInteraction users) needs its vanilla rule, which carries the second
    # person (SCAChild); our one-person template there crashed the game in CInteractionComponentSetInitialTransform::Execute (SP g1)
    users = lambda a: sum(1 for m, _ in rtpc.walk(a) if m.get(CLASS) == b"CInteraction")
    multi = [a for a in staged if users(a) > 1 and old.get(a.get(NODE_ID)) is None]
    staged = [a for a in staged if not any(a is m for m in multi)]
    warns = ["npc %s: %s skipped (a two-person action without its vanilla rule)" % (npc, (a.get(NAME) or b"?").decode()) for a in multi]
    # the action's animation states exist only in the kinds of character vanilla puts there: a civilian on the cafe chair's rebel sit,
    # a grunt on it or a civilian on the bench's vagrant sleep crashed the game (GetMainAnimation null in
    # CInteractionComponentSetInitialTransform::Execute, SP g1 rounds 1-3). SEAT_ROLES = the roles (and their vanilla tags) seen on
    # >= 10 vanilla rules of each seat action (sp_census.py seats + build/sp/act_roles); anything else is skipped.
    wrong = [a for a in staged if npc not in SEAT_ROLES.get((a.get(NAME) or b"").decode(), {})]
    staged = [a for a in staged if not any(a is m for m in wrong)]
    warns += ["npc %s: %s skipped (vanilla puts only %s there)" % (npc, (a.get(NAME) or b"?").decode(),
              " / ".join(sorted(SEAT_ROLES.get((a.get(NAME) or b"").decode(), {}))) or "no rule-placed person") for a in wrong]
    if not staged:
        return warns + ["npc %s: no seat action on this model fits a %s, nobody placed" % (npc, npc)]
    M = parts[0][2]
    for k, a in enumerate(staged):
        aname = (a.get(NAME) or b"").decode()
        tags, tfile = SEAT_ROLES[aname][npc]
        base = old.get(a.get(NODE_ID))
        ext = None
        if base is not None and (base.get(P["character_tags"]) or b"").split(b"\0")[0].decode().strip() == tags:
            rule = clone(base)                    # the copy's own vanilla rule already seats this role: keep it whole
        else:
            # a vanilla rule seating exactly this role on this action (its tags, behaviour tree, external tree, flags): cloning the
            # rebel-sit rule for a vagrant on a bench crashed the game in behaviour-tree code (0x14062f948, SP-2)
            t = seat_template(tfile, aname, tags)
            rule = clone(t)
            clear_events(rule)
            e = external_tree(tfile, t)
            ext = clone(e) if e is not None and not any(c is e for c in t.children) else None
        if ob.get("npc_tags"):
            put(rule, "character_tags", ob["npc_tags"])
        st = ob.get("npc_status", "default")
        check_choice("prop npc_status", st, ("default",) + tuple(STATUS))
        put(rule, "settlement_status", ROLES[npc][3] if st == "default" else STATUS[st])
        put(rule, "region_status", 0)
        check_choice("prop npc_time", ob.get("npc_time", "any"), TIME)
        time_window({"time": ob.get("npc_time", "any")}, rule)
        put(rule, "chance", float(ob.get("npc_chance", 1.0)), soft=True)
        rule.set(TARGET_ACTION, a.get(NODE_ID))
        rule.set(NAME, ("%s_npc%d" % (name, k)).encode())
        if ext is not None:
            rule.set(EXT_BT, ext.get(NODE_ID))
            parts.append((ext, None, M))
        parts.append((rule, None, M))
    return warns


# ---------------------------------------------------------------- with: population (X1a)
# top-level nodes of a vanilla prefab / building source that are population: spawn rules, the actions they point at, cover, cutters
POP_CLASSES = (b"CPlacementRule", b"CVehicleRule", b"CCharacterRule", b"CCombatantRule", b"CContextActionRule", b"CContextAction",
               b"CContextActionPatrol", b"CAIPathObject", b"CCoverPoint", b"CDynamicNavMeshCutter", b"CWeaponPlacementRule")
# nodes a population node refers to by object id that come along even when they stand outside the window (a patrol path's
# points, the external behaviour tree of a rule, the area a group operates in, the action of a rule)
LINK_CLASSES = (b"CContextAction", b"CContextActionPatrol", b"CAIPathObject", b"CExternalBehaviorTree", b"CAreaOfOperationsObject")
DROPPED = (b"CSettlement", b"CChaosReward", b"CRevolutionChecker", b"CHeatArea")      # G4 / X1e decide those, never copied blindly


def population_nodes(root, W, inside):
    """"with": "population": [(node, rel)] (rel = world @ inv(W), as objects_place.group_nodes) of the population nodes among the
    top-level children of the vanilla .blo `root` whose position passes inside(x, z), plus - repeated until nothing joins - the
    nodes of LINK_CLASSES they refer to by object id. Pass them to objects_place.relink together with the prefab so that the links
    (rule -> action -> path, group -> area) stay inside the copy; references to anything else are zeroed there, and a rule whose
    action is not in the set is dropped here (it would spawn people that do nothing)."""
    wm = lambda n: np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
    inv = np.linalg.inv(W)
    top = [n for n in root.children if n.get(WORLD) is not None and n.get(CLASS) not in DROPPED]
    byid = {n.get(NODE_ID): n for n in top if n.get(NODE_ID)}
    chosen = [n for n in top if n.get(CLASS) in POP_CLASSES and inside(wm(n)[3, 0], wm(n)[3, 2])]
    seen = {id(n) for n in chosen}
    grew = True
    while grew:
        grew = False
        for n in list(chosen):
            for m, _ in rtpc.walk(n):
                for h, t, v in m.props:
                    tgt = byid.get(v) if t == 13 and h != NODE_ID and v != bytes(8) else None
                    if tgt is not None and tgt.get(CLASS) in LINK_CLASSES and id(tgt) not in seen:
                        seen.add(id(tgt))
                        chosen.append(tgt)
                        grew = True
    out = []
    for n in chosen:
        if n.get(CLASS) == b"CContextActionRule" and not any(isinstance(byid.get(v), rtpc.Node) and id(byid[v]) in seen
                                                              for h, t, v in n.props if h == TARGET_ACTION):
            continue
        out.append(n)
    order = {id(n): i for i, n in enumerate(root.children)}
    out.sort(key=lambda n: order[id(n)])                    # vanilla order
    return [(n, wm(n) @ inv) for n in out]


# ---------------------------------------------------------------- build
def build_nodes(spec, ground):
    """[(location, node, warnings, (x, y, z))] of every spec object (path points of patrols in world coordinates)."""
    default = spec["name"]
    out = []
    names = [o["name"] for o in spec["objects"]]
    if len(set(names)) != len(names):
        raise SystemExit("two population objects share a name %s" % sorted({n for n in names if names.count(n) > 1}))
    for o in spec["objects"]:
        o = dict(o)
        pos = list(o["pos"])
        k = o["kind"]
        if k == "parking_lot":                       # each slot finds its own ground (lot_nodes); the index box covers every slot
            nodes = lot_nodes(o, ground)
            loc = o.get("location") or default
            for n, w in nodes:
                out.append((loc, n, w, tuple(np.frombuffer(n.get(WORLD), "<f4")[12:15].tolist())))
            continue
        if o.get("y") == GROUND_Y:
            pos[1] = ground(pos[0], pos[2]) + pos[1]
        o["pos"] = pos
        if k == "parked_vehicle":
            nodes = parked_node(o)
        elif k == "people_spot":
            nodes = spot_nodes(o, o.get("path_points"))
        elif k == "cover_point":
            nodes = cover_nodes(o, ground)
        elif k == "poi":
            nodes = poi_node(o)
        else:
            raise SystemExit("unknown population kind %r" % k)
        loc = o.get("location") or default
        for n, w in nodes:
            out.append((loc, n, w, pos))
    return out


def build(spec_path, out, index_from=None):
    spec = json.load(open(spec_path))
    cache = []

    def ground(x, z):
        if not cache:
            import terrain_gen
            cx, cz = spec["cell"]
            cache.append(terrain_gen.HeightmapIsland(spec["heightmap"], cx, cz) if spec.get("heightmap") else terrain_gen.Island(cx, cz))
        return float(cache[0](x, z))
    placed = build_nodes(spec, ground)
    idx_path = os.path.join(out, spec["index"])
    if index_from:
        index = propfile.Reader(open(os.path.join(index_from, spec["index"]), "rb").read()).node()
    else:
        index = {"values": {}, "children": {}}
    from asset_test import sarc_write
    from objects_place import world_entry
    by = {}
    for loc, n, w, pos in placed:
        by.setdefault(loc, []).append((n, w, pos))
    total = 0
    for loc, items in by.items():
        path = spec["folder"] + loc
        root = rtpc.Node(ROOT_NAME, [], [])
        insert_sorted(root, [n for n, _, _ in items])
        os.makedirs(os.path.dirname(os.path.join(out, path)), exist_ok=True)
        open(os.path.join(out, path + ".nl"), "wb").write(sarc_write([(path + ".blo", rtpc.build(root), None)]))
        pts = np.array([p for _, _, p in items], float)
        for _, w, _ in items:
            for m in w:
                print("WARNING:", loc, m)
        pad = 40.0
        lo, hi = pts.min(0) - [pad, 20, pad], pts.max(0) + [pad, 40, pad]
        index["children"][HX(path)] = world_entry(rb.ROAD_TEMPLATE_LOC, path, lo, hi, 0)
        total += len(items)
        print("%s.nl: %d population nodes" % (path, len(items)))
    os.makedirs(os.path.dirname(idx_path), exist_ok=True)
    open(idx_path, "wb").write(propfile.write_node(index))
    print("population: %d nodes in %d locations; index %d locations" % (total, len(by), len(index["children"])))
    return total


def main(argv):
    if len(argv) >= 3 and argv[0] == "build":
        build(argv[1], argv[2], argv[argv.index("--index-from") + 1] if "--index-from" in argv else None)
    elif argv and argv[0] == "tags" and len(argv) > 1:
        m = check_tags("tags", argv[1])
        print("%d definitions: %s" % (len(m), ", ".join(sorted(d[1] for d in m)[:20])))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
