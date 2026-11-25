"""Own ambient traffic rules (`CAmbientTrafficRule`): which vehicles spawn where (docs/regions-traffic.md §2, G3).

Used by region_place.py (a rule is one more object of the regions' global location) and the editor's `traffic_rule` kind.
Usage (from workspace/):
  python tools/re/traffic_rule.py templates            vanilla rules (name, pool, tags) usable as `template`
  python tools/re/traffic_rule.py tags "<tag list>"    the vehicle definitions a tag list selects (as the engine does)

A rule spec (all keys but "name" and "tags" optional; an absent field keeps the template rule's value):
  {"name": "Rule_Limo", "id_tag": "...", "pos": [x, y, z], "template": vanilla rule name (default by pool),
   "tags": "v0302_car_kensington_modernlimo_civilian_01",
   "fields": {property name: value}   # the FIELDS below; bools as true/false, enums as their numbers
   "own_provinces_only": true}        # region_status 2 (region completed): only regions of ours (see below)
How the game uses a rule (traced 2026-10-21; retail offsets, PDB -8 after 0x190):
  * Rules are not attached to regions or provinces. Every `CAmbientTrafficRule` object that is loaded checks its conditions
    in UpdatePostSim 0x140dec890 against the *player's* current region / last province / settlement records: vtable slot 0x180
    (0x140d4e980, the DLC gate, then) the generic check 0x140efe660: distance_limit, heat, time of day, mission, weather,
    chaos, settlement / province / region status, province_location.
  * province_location: with a province record, 0 any, 2 north (CProvince north_of_the_wall = 1 and the record not completed),
    1 / 3 south (everything not north); 4 / 5 are the DLC rules (need the current region Region_5 / Region_6: never ours). With no
    province record (open sea, gaps) the province conditions are skipped and only PL 2 fails, so a south rule also runs
    outside every province.
  * MEASURED in the running game (build/g3/peek.py, 2026-10-21): a province or region of ours is COMPLETED at runtime
    (record status 2): with no counted settlement the revolution manager completes it at once. So north_of_the_wall has no
    effect (a completed north province counts as south), our province runs the "liberated" vanilla pool (03 / 04 / 07 ...)
    plus the status-0 south rules, and region_status 2 ("region completed") holds in our regions only: a vanilla region
    is completed at the very end of the game. `own_provinces_only` uses that: region_status 2 + province_location south.
    (Region record: status 2, mean completion of its provinces = 100 %.)
  * How many vehicles a rule keeps: max(1, active_land_cap * spawn_weight / total_weight_of_registered_rules) (at most
    max_num_vehicles when >= 0). Every passing rule always keeps at least one: vanilla rules that also pass stay (docs §2).
  * The vehicle comes from the tag expression: tags split on ' ,|', a leading '-' / '!' negates, unknown tags are skipped,
    the engine appends ',vehicle'; a vehicle definition has its tags plus its unique name (desc). The pool (ground / boat /
    aircraft) is the one of the definitions that match.
"""
import copy
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from asset_catalog import hashlittle as H  # noqa: E402
import rtpc  # noqa: E402

CLASS, NAME, OID, WORLD, NAME_HASH = 0x1473B179, 0xD31AB684, 0xCFFF8405, 0x6CA6D4B9, 0x7D3A868C
TAGS, TAGS_LIST = 0x4D445EC2, 0x54697E8F
RULE_CLASS = b"CAmbientTrafficRule"

# property name -> (hash, type): i = int, b = bool (int 0/1), f = float; the rule's own tags (54697E8F) stay the template's
FIELDS = {
    "start_active": (0xA41F0130, "b"), "spawn_weight": (0x274547AC, "i"), "max_num_vehicles": (0xBFC109D3, "i"),
    "spawn_timer": (0xFCA4B1F5, "f"), "spawn_inner_range": (0x57A7C15C, "f"), "spawn_outer_range": (0x9A18E78C, "f"),
    "spawn_height_limit": (0xCD67599A, "f"), "recycle_chance": (0x72D9E50E, "f"),
    "min_road_width": (0x4009E1C0, "f"), "max_road_width": (0x16475209, "f"),
    "is_authority": (0xD604ED4C, "b"), "is_large_vehicle": (0xEEAA6EB8, "b"), "allow_rebel_swap": (0x9E694D7C, "b"),
    "use_impostors": (0x38B54C95, "b"), "has_dirt_road_vehicles": (0x39D4B130, "b"),
    "incl_authority": (0x1922E06A, "b"), "spawn_authority_only": (0x2F0EDCF1, "b"),
    "incl_inside_civilian_settlement": (0xE0A8E858, "b"), "incl_inside_authority_settlement": (0x3B6A027D, "b"),
    "incl_outside_settlement": (0x188F77F2, "b"), "incl_sea_points": (0x32F0858F, "b"), "incl_lake_points": (0x50B72C70, "b"),
    "incl_low_altitude": (0x88534572, "b"), "incl_high_altitude": (0xEC2C6112, "b"),
    # CSpawnRule conditions
    "province_location": (0xC4ACE318, "i"), "province_status": (0x683A83CB, "i"), "region_status": (0x2E1AA87C, "i"),
    "settlement_status": (0x74AC0777, "i"), "complete_percent_min": (0x3966A848, "i"), "complete_percent_max": (0x718FB06F, "i"),
    "use_closest_settlement": (0xDB058387, "i"), "heat_level": (0x6670FEE9, "i"), "heat_less_than": (0xB56B363A, "b"),
    "heat_equal": (0x42B06EDF, "b"), "heat_greater_than": (0x239A9E59, "b"), "time_start": (0x5867C44B, "i"),
    "time_end": (0x8670365F, "i"), "weather": (0x3875C938, "i"), "distance_limit": (0x086D6068, "f"),
    "during_cinematic": (0x6EAFB1F6, "b"), "during_challenge": (0x627D8B93, "b"), "before_mission": (0x1ABE57CE, "b"),
    "during_mission": (0x1C23F954, "b"), "after_mission": (0xC322F7B5, "b"),
}
# the rest of the template that is a script hook (cleared: the target objects are vanilla mission / world-at-war ones)
EVENT_TYPE = 14
POOL_TEMPLATE = {"ground": "01_CivilianCarGlobalNeutral", "boat": "AmbientWaterTrafficRuleSea",
                 "aircraft": "CivilianAmbientLowAltitudeAirTrafficRule"}
POOL_FILES = {"ground": ("spawn_vehicle_defs", "spawn_vehicle_proto_defs", "spawn_vehicle_premium_defs"),
              "boat": ("spawn_boat_defs", "spawn_boat_proto_defs", "spawn_boat_premium_defs"),
              "aircraft": ("spawn_aircraft_defs", "spawn_aircraft_proto_defs", "spawn_aircraft_premium_defs")}
# CSpawnRule distance_limit: the generic check 0x140efe660 fails a rule while its own position is farther than this from the
# player (FUN_140df38b0: distance to the segment spawn centre - view position). All 46 vanilla traffic rules have 1200 at
# positions far from where they spawn traffic and still run everywhere, so something else must move them (not traced); ours
# default to "never limits" so that an island rule does not depend on it.
DEFAULT_DISTANCE_LIMIT = 100000.0
PL_OK = (0, 1, 2, 3)            # 4 / 5 are the DLC gates (current region must be Region_5 / Region_6)
PROVINCE_LOCATION = {0: "any", 1: "south", 2: "north", 3: "sky fortress"}


def i32(v):
    return struct.pack("<i", int(v))


def f32(v):
    return struct.pack("<f", float(v))


def object_id(tag):
    return H(tag.encode()), H((tag + "#b").encode()) & 0xFFFF


# ---------------------------------------------------------------- vanilla data
def walk(n):
    yield n
    for c in n.children:
        yield from walk(c)


def templates(st):
    """{name: rule node} of the 34 CAmbientTrafficRules of global/global.blo (the DLC ones sit in the DLC heat files)."""
    _, _, data = st.read("global/global.blo")
    root = rtpc.parse(data)
    return {n.get(NAME).decode(): n for n in walk(root) if n.get(CLASS) == RULE_CLASS}


def _tag_set(s):
    return {t.strip() for t in s.replace("|", ",").split(",") if t.strip()}


def vehicle_defs(st):
    """[(pool, desc, tag set)] of every vehicle / boat / aircraft definition (settings/spawn_*_defs.bin and the proto / premium
    files): a definition's tags are its `tags` list plus its unique `desc` name."""
    out = []
    for pool, files in POOL_FILES.items():
        for f in files:
            try:
                _, _, data = st.read("settings/%s.bin" % f)
            except Exception:
                continue
            if not data:
                continue
            for n in walk(rtpc.parse(data)):
                desc = n.get(0xF71C2A21)
                tags = n.get(TAGS_LIST)
                if desc is not None and tags is not None and n.get(0x399ED0ED) is not None:
                    d = desc.decode()
                    out.append((pool, d, _tag_set(tags.decode()) | {d}))
    return out


def select(defs, expr):
    """The definitions a rule's tag expression selects, as the engine resolves it (FUN_140e5d600 / FUN_140e78470): tokens
    split on ' ,|', a leading '-' / '!' negates, tokens no definition carries are skipped, the positives are ANDed, the
    negatives removed; ',vehicle' is appended by CAmbientTrafficRule::SetProperties. Returns (matches, unknown tokens)."""
    known = set().union(*(t for _, _, t in defs)) if defs else set()
    pos, neg, unknown = [], [], []
    explicit = False
    for i, tok in enumerate((expr + ",vehicle").replace("|", " ").replace(",", " ").split()):
        bad = tok.startswith(("-", "!"))
        name = tok[1:] if bad else tok
        if not name:
            continue
        if name not in known:
            unknown.append(name)
            continue
        (neg if bad else pos).append(name)
        explicit = explicit or (not bad and i < len(expr.replace("|", " ").replace(",", " ").split()))
    if not pos or not explicit:             # only the appended 'vehicle' left: the engine would take ANY vehicle; refuse
        return [], unknown
    return [d for d in defs if all(p in d[2] for p in pos) and not any(q in d[2] for q in neg)], unknown


def pools_of(matches):
    return sorted({m[0] for m in matches})


# ---------------------------------------------------------------- checks
def check_rule(sp, defs, tpls):
    """(errors, warnings) of one rule spec (the structural checks the editor refuses to build without)."""
    err, warn = [], []
    nm = sp.get("name", "?")
    f = sp.get("fields", {})
    for k in f:
        if k not in FIELDS:
            err.append("rule %s: unknown field %r (one of %s)" % (nm, k, ", ".join(sorted(FIELDS))))
    tags = sp.get("tags", "")
    if not str(tags).strip():
        err.append("rule %s: needs vehicle tags" % nm)
    elif defs:
        m, unknown = select(defs, tags)
        if not m and not sp.get("allow_unknown_tags"):
            err.append("rule %s: the tags %r select no vehicle definition (unknown: %s; the engine would skip them silently "
                       "and the rule would never spawn). Tag lists of the vanilla rules: `python tools/re/traffic_rule.py "
                       "templates`" % (nm, tags, ", ".join(unknown) or "none; the tags have no common definition"))
        elif m:
            pl = pools_of(m)
            tpl = sp.get("template") or POOL_TEMPLATE[pl[0]]
            if len(pl) > 1:
                warn.append("rule %s: the tags select definitions of several pools (%s)" % (nm, ", ".join(pl)))
            elif tpl in tpls and pool_of_template(tpls[tpl], defs) != pl[0]:
                warn.append("rule %s: the tags select %s vehicles but the template %s is a %s rule (placement flags, seats)"
                            % (nm, pl[0], tpl, pool_of_template(tpls[tpl], defs)))
            if unknown and set(unknown) != {"vehicle"}:
                warn.append("rule %s: tags %s are carried by no definition and are skipped" % (nm, ", ".join(unknown)))
    tpl = sp.get("template")
    if tpl and tpls and tpl not in tpls:
        err.append("rule %s: template %r is not a vanilla rule of global.blo" % (nm, tpl))

    def num(k, lo=None, hi=None, kind=float):
        if k not in f:
            return None
        v = f[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            err.append("rule %s: %s must be a number" % (nm, k))
            return None
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            err.append("rule %s: %s = %s outside %s..%s" % (nm, k, v, lo, hi))
        return v
    num("spawn_weight", 1)
    mx = num("max_num_vehicles", -1)
    if mx == 0:
        err.append("rule %s: max_num_vehicles 0 never spawns (-1 = no cap)" % nm)
    a, b = num("spawn_inner_range", 0), num("spawn_outer_range", 0)
    if a is not None and b is not None and a >= b:
        err.append("rule %s: spawn_inner_range %s must be below spawn_outer_range %s" % (nm, a, b))
    num("spawn_timer", 0)
    num("recycle_chance", 0)
    num("distance_limit", 0)
    num("heat_level", 0)
    for k in ("time_start", "time_end"):
        v = num(k, 0, 2359)
        if v is not None and (int(v) % 100 > 59 or v != int(v)):
            err.append("rule %s: %s = %s is not a time HHMM (e.g. 1830)" % (nm, k, v))
    pl = f.get("province_location")
    if pl is not None and pl not in PL_OK:
        err.append("rule %s: province_location %r must be one of %s (4 / 5 are the DLC gates: they need the current region to be "
                   "Region_5 / Region_6)" % (nm, pl, PL_OK))
    lo, hi = num("complete_percent_min", 0), num("complete_percent_max", 0)
    if lo is not None and hi is not None and lo > hi:
        err.append("rule %s: complete_percent_min %s above complete_percent_max %s" % (nm, lo, hi))
    for k, ok in (("province_status", range(0, 5)), ("settlement_status", range(0, 3)), ("region_status", range(0, 7)),
                  ("weather", range(0, 3)), ("use_closest_settlement", range(0, 4))):
        if k in f and f[k] not in ok:
            err.append("rule %s: %s = %r outside %d..%d" % (nm, k, f[k], ok[0], ok[-1]))
    if sp.get("own_provinces_only", True) and f.get("region_status", 2) != 2:
        err.append("rule %s: own_provinces_only uses region_status 2 (the region is completed): leave region_status alone or "
                   "turn own_provinces_only off" % nm)
    return err, warn


def pool_of_template(node, defs):
    """ground / boat / aircraft: the pool of the definitions the vanilla rule's own tags select (the engine's IsAirPool /
    IsSeaPool ask the rule's factory); ground when nothing matches (DLC tags)."""
    m, _ = select(defs, node.get(TAGS).decode())
    return pools_of(m)[0] if m else "ground"


# ---------------------------------------------------------------- objects
def rule_node(tpl, sp, ids=None):
    """CAmbientTrafficRule node from the template rule: fresh identity, the spec's fields, script hooks cleared, seats copied
    with fresh ids. sp: see the module doc; sp["id_tag"] / ["pos"] required."""
    n = copy.deepcopy(tpl)
    name = sp["name"]
    a, b = object_id(sp["id_tag"])
    n.name = H(("jc3mod node " + name).encode())
    n.set(NAME, name.encode())
    n.set(NAME_HASH, i32(H(name.encode())))
    n.set(OID, struct.pack("<II", a, b))
    x, y, z = (float(v) for v in sp["pos"])
    n.set(WORLD, struct.pack("<16f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1))
    n.set(TAGS, str(sp["tags"]).strip().encode())
    f = dict(sp.get("fields", {}))
    f.setdefault("distance_limit", DEFAULT_DISTANCE_LIMIT)
    if sp.get("own_provinces_only", True):
        f["region_status"] = 2
    for k, v in f.items():
        h, kind = FIELDS[k]
        n.set(h, f32(v) if kind == "f" else i32(int(bool(v)) if kind == "b" else int(v)))
    clear_events(n)
    for i, c in enumerate(n.children):
        t = "%s/seat%d" % (sp["id_tag"], i)
        c.name = H(("jc3mod node " + t).encode())
        if c.get(OID) is not None:
            c.set(OID, struct.pack("<II", *object_id(t)))
        clear_events(c)
    return n


def clear_events(n):
    for i, (h, t, v) in enumerate(n.props):
        if t == EVENT_TYPE:
            n.props[i] = (h, t, struct.pack("<I", 0))


def main(argv):
    sys.path.insert(0, os.path.join(HERE, "..", "editor"))
    from region_place import store
    st = store()
    if argv[:1] == ["templates"]:
        defs = vehicle_defs(st)
        for name, n in sorted(templates(st).items()):
            f = {k: struct.unpack("<f" if kind == "f" else "<i", n.get(h))[0] for k, (h, kind) in FIELDS.items()}
            print("%-52s %-8s PL %d RS %d w %-3d max %-2d  %s" % (name, pool_of_template(n, defs), f["province_location"],
                  f["region_status"], f["spawn_weight"], f["max_num_vehicles"], n.get(TAGS).decode()))
    elif argv[:1] == ["tags"] and len(argv) == 2:
        m, unknown = select(vehicle_defs(st), argv[1])
        print("%d definitions (pools %s); unknown tags: %s" % (len(m), ", ".join(pools_of(m)) or "-", ", ".join(unknown) or "-"))
        for pool, desc, _ in m:
            print("  %-8s %s" % (pool, desc))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
