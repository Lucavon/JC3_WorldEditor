"""R4: AI world objects from the project: traffic zones, road obstacles, patrol paths, air-traffic splines (R9_roads C8, C9, B7, E1).

Every object is a copy of a vanilla node of its class (so nothing is left to a guess; the template-leak lint compares them):
  CAITrafficZone       33x44_monastery_01        zone_type 0 land / 1 air / 2 water (STrafficZone::ETrafficZoneType), a cylinder
                                                 of zone_radius x zone_height m at the object; no_traffic / no_spawn / traffic_scalar
  CAIRoadObstacle      mm170_csa                 obstacle_type 10 avoid / 11 stop / 12 turn around / 13 slow down / 14 broken bridge
                                                 (SRoadOccupant::EOccupantType), obstacle_faction 0 all / 1 civilian / 2 authority /
                                                 3 resistance, obstacle_radius: cars of the faction drive round it / stop / turn
  CAIPathObject +      harbor_02_c_rebels        patrol path (local points [x, y, z, 0.5] round the object) + the CContextActionPatrol
  CContextActionPatrol                           whose ai_path names it: the interaction a staged NPC walks it with
  CAIAirTrafficSpline  global/airplane_paths     spline of [x, y, z, 0.5] control points (world height: vanilla low 1,250-1,900,
                                                 high 2,200-3,000), altitude_type 0 low / 1 high, authority_only

spec.json keys (all optional lists; written by the tracks step, see build_ai):
  "zones": [{"name", "tag", "pos": [x, y, z], "radius", "height", "type", "no_traffic", "no_spawn", "traffic_scalar", "enabled_from_start"}]
  "obstacles": [{"name", "tag", "pos", "radius", "type", "faction", "enabled_from_start"}]
  "patrols": [{"name", "tag", "points": [[x, y, z], ...], "width", "max_occupants", "civilian", "stop_at_points"}]
  "air": [{"name", "tag", "points": [[x, y, z], ...], "altitude_type", "authority_only"}]
  "ai_location": {"location", "index", "index_from"}      streamed .nl with zones, obstacles and patrols (AABB from them)
  "air_location": {"location", "index", "index_from"}     global .bl (+ .toc) with the air splines, like region_place's
The scripts' index: index_from, unless the build's output already holds one (the road step wrote its row first).
"""
import copy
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
from r6_build import H, HX, WS, NAME, NAME_HASH, OID, WORLD, SPLINE, i32, f32list, oid_bytes, insert_sorted  # noqa: E402

CLASS = 0x1473B179
ROOT_NAME = 2860339754           # root node of every vanilla location .blo (no properties)
TAGS = 0x54697E8F
# property hashes (verified against schema/vanilla/<Class>.json)
ZONE_RADIUS, ZONE_HEIGHT, ZONE_TYPE = 0xC20F9866, 0x07879DC7, 0x27D5581F
NO_TRAFFIC, NO_SPAWN, TRAFFIC_SCALAR, ENABLED = 0x442E7325, 0xC4280BBF, 0xFF792499, 0x6A0D2CA3
ENABLE_ON, DISABLE_ON = 0x1523C5BF, 0xAF2C988F
OBST_RADIUS, OBST_TYPE, OBST_FACTION = 0x7C2653B5, 0xFFA9DF47, 0xF0DAEF36
PATH_WIDTH, PATH_POINTS = 0x11B73CC0, 0xCADC03A7
AI_PATH, MAX_OCCUPANTS, STOP_AT_POINTS, CIVILIAN = 0x276D1E35, 0xC9E871D2, 0x3576FC33, 0x06983997
ALTITUDE, AUTHORITY_ONLY, BACKWARDS = 0x12D49C39, 0x953FC088, 0xFC81A0DA
ENABLE_EVENT, DISABLE_EVENT = 0x43D36548, 0x83DEBF1B

ZONE_TYPES = {"land": 0, "air": 1, "water": 2}
OBSTACLE_TYPES = {"avoid": 10, "stop": 11, "turn_around": 12, "slow_down": 13, "broken_bridge": 14}
FACTIONS = {"all": 0, "civilian": 1, "authority": 2, "resistance": 3}
ALTITUDES = {"low": 0, "high": 1}

TEMPLATES = {          # key: (vanilla location file without extension, class, node name or None = the first)
    "zone": ("locations/world_locations/33x44/33x44_monastery_01", "CAITrafficZone", None),
    "obstacle": ("locations/region_01/missions/mm170/mm170_csa", "CAIRoadObstacle", "AIRoadObstacle"),
    "path": ("locations/region_01/military/harbor_02/harbor_02_c_rebels", "CAIPathObject", None),
    "patrol": ("locations/region_01/military/harbor_02/harbor_02_c_rebels", "CContextActionPatrol", None),
    "air": ("global/airplane_paths", "CAIAirTrafficSpline", None),
}
_cache = {}


def walk(n):
    yield n
    for c in n.children:
        yield from walk(c)


def template(key):
    """The vanilla template node of `key` (TEMPLATES)."""
    if key not in _cache:
        path, cls, name = TEMPLATES[key]
        root = rtpc.parse(rb.vanilla(path + ".blo"))
        _cache[key] = next(n for n in walk(root) if n.get(CLASS) == cls.encode() and (name is None or n.get(NAME) == name.encode()))
    return _cache[key]


def matrix_at(pos):
    M = np.eye(4, dtype=np.float32)
    M[3, :3] = [float(v) for v in pos]
    return M.tobytes()


def base_node(key, name, tag, pos):
    """Copy of the template with the name, object id, world position and (empty) event lists of ours."""
    n = copy.deepcopy(template(key))
    n.set(NAME, name.encode())
    n.set(NAME_HASH, i32(struct.unpack("<i", struct.pack("<I", H(name)))[0]))
    n.set(OID, oid_bytes(tag))
    n.set(WORLD, matrix_at(pos))
    for h in (ENABLE_ON, DISABLE_ON):
        try:
            n.set(h, struct.pack("<I", 0))
        except KeyError:
            pass
    n.name = H("jc3mod node " + tag)
    return n


def flag(v):
    return i32(1 if v else 0)


def zone_node(z):
    ty = ZONE_TYPES.get(z.get("type", "land"))
    if ty is None:
        raise SystemExit("traffic zone %s: type %r is not one of %s" % (z["name"], z.get("type"), sorted(ZONE_TYPES)))
    r, h = float(z.get("radius", 30.0)), float(z.get("height", 25.0))
    if r <= 0 or h <= 0:
        raise SystemExit("traffic zone %s: radius and height must be > 0" % z["name"])
    n = base_node("zone", z["name"], z["tag"], z["pos"])
    n.set(ZONE_TYPE, i32(ty))
    n.set(ZONE_RADIUS, struct.pack("<f", r))
    n.set(ZONE_HEIGHT, struct.pack("<f", h))
    n.set(NO_TRAFFIC, flag(z.get("no_traffic", True)))
    n.set(NO_SPAWN, flag(z.get("no_spawn", True)))
    n.set(TRAFFIC_SCALAR, struct.pack("<f", float(z.get("traffic_scalar", 1.0))))
    n.set(ENABLED, flag(z.get("enabled_from_start", True)))
    return n, float(r)


def obstacle_node(o):
    ty = OBSTACLE_TYPES.get(o.get("type", "avoid"))
    fa = FACTIONS.get(o.get("faction", "all"))
    if ty is None or fa is None:
        raise SystemExit("road obstacle %s: type %r / faction %r not in %s / %s" % (
            o["name"], o.get("type"), o.get("faction"), sorted(OBSTACLE_TYPES), sorted(FACTIONS)))
    r = float(o.get("radius", 3.0))
    if r <= 0:
        raise SystemExit("road obstacle %s: radius must be > 0" % o["name"])
    n = base_node("obstacle", o["name"], o["tag"], o["pos"])
    n.set(OBST_RADIUS, struct.pack("<f", r))
    n.set(OBST_TYPE, i32(ty))
    n.set(OBST_FACTION, i32(fa))
    n.set(ENABLED, flag(o.get("enabled_from_start", True)))
    return n, r


def patrol_nodes(p):
    """(path node, action node, local points) of one patrol path: points are world positions; the object sits at their
    rounded mean, the CAIPathObject holds [x, y, z, 0.5] per point relative to it."""
    P = np.asarray(p["points"], float)
    if len(P) < 2:
        raise SystemExit("patrol path %s: needs at least 2 points" % p["name"])
    origin = np.round(P.mean(0))
    path = base_node("path", p["name"], p["tag"] + " path", origin)
    pts = np.column_stack([P - origin, np.full(len(P), 0.5)]).astype(np.float32)
    path.set(PATH_POINTS, f32list(pts.ravel().tolist()))
    path.set(PATH_WIDTH, struct.pack("<f", float(p.get("width", 1.0))))
    act = base_node("patrol", p["name"] + "_action", p["tag"] + " action", origin)
    act.set(AI_PATH, path.get(OID))
    mo = int(p.get("max_occupants", 1))
    if not 1 <= mo <= 3:
        raise SystemExit("patrol path %s: max_occupants %d not in 1..3 (vanilla)" % (p["name"], mo))
    act.set(MAX_OCCUPANTS, i32(mo))
    act.set(CIVILIAN, flag(p.get("civilian", False)))
    act.set(STOP_AT_POINTS, flag(p.get("stop_at_points", False)))
    return path, act, P


def air_node(a):
    P = np.asarray(a["points"], float)
    if len(P) < 4:
        raise SystemExit("air spline %s: needs at least 4 control points (vanilla 10-12)" % a["name"])
    alt = ALTITUDES.get(a.get("altitude_type", "low"))
    if alt is None:
        raise SystemExit("air spline %s: altitude_type %r is not low / high" % (a["name"], a.get("altitude_type")))
    origin = np.round(P.mean(0))
    n = base_node("air", a["name"], a["tag"], origin)
    pts = np.column_stack([P - origin, np.full(len(P), 0.5)]).astype(np.float32)
    n.set(SPLINE, f32list(pts.ravel().tolist()))
    n.set(ALTITUDE, i32(alt))
    n.set(AUTHORITY_ONLY, flag(a.get("authority_only", False)))
    n.set(BACKWARDS, flag(False))
    return n, P


def index_for(loc_cfg, out):
    idx_path = os.path.join(out, loc_cfg["index"])
    src = idx_path if os.path.exists(idx_path) else os.path.join(WS, loc_cfg["index_from"], loc_cfg["index"])
    return idx_path, propfile.Reader(open(src, "rb").read()).node()


def streamed(nodes, extents, loc_cfg, out):
    """One .nl (SARC with the .blo) + index row (AABB round the objects and their radii)."""
    from asset_test import sarc_write
    from objects_place import world_entry
    root = rtpc.Node(ROOT_NAME, [], [])
    insert_sorted(root, nodes)
    blo = rtpc.build(root)
    loc = loc_cfg["location"]
    os.makedirs(os.path.dirname(os.path.join(out, loc)), exist_ok=True)
    open(os.path.join(out, loc + ".nl"), "wb").write(sarc_write([(loc + ".blo", blo, None)]))
    lo = np.min([np.asarray(p, float) - r for p, r in extents], axis=0) - 10
    hi = np.max([np.asarray(p, float) + r for p, r in extents], axis=0) + 10
    idx_path, index = index_for(loc_cfg, out)
    index["children"][HX(loc)] = world_entry(rb.ROAD_TEMPLATE_LOC, loc, lo, hi, 0)
    os.makedirs(os.path.dirname(idx_path), exist_ok=True)
    open(idx_path, "wb").write(propfile.write_node(index))
    print(f"{loc}.nl: {len(nodes)} AI objects; index {len(index['children'])} locations, AABB "
          f"{np.round(lo).tolist()}..{np.round(hi).tolist()}")


def global_location(nodes, loc_cfg, out):
    """One global .bl (+ .toc) and its index row (the vanilla global/region_1_global row, as region_place)."""
    from asset_test import sarc_write
    from landmark import toc_write
    from objects_place import global_entry
    root = rtpc.Node(ROOT_NAME, [], [])
    insert_sorted(root, nodes)
    blo = rtpc.build(root)
    loc = loc_cfg["location"]
    bl = sarc_write([(loc + ".blo", blo, None)])
    off = bl.index(blo)
    dst = os.path.join(out, loc + ".bl")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "wb").write(bl)
    open(dst + ".toc", "wb").write(toc_write([(loc + ".blo", off, len(blo))]))
    idx_path, index = index_for(loc_cfg, out)
    index["children"][HX(loc)] = global_entry(loc, 0)
    os.makedirs(os.path.dirname(idx_path), exist_ok=True)
    open(idx_path, "wb").write(propfile.write_node(index))
    print(f"{dst}: {len(nodes)} CAIAirTrafficSpline + .toc; index {len(index['children'])} locations")


def build_ai(spec, out):
    """Write the objects of spec (module docstring); returns a report {"zones": n, ...}."""
    names = [x["name"] for k in ("zones", "obstacles", "patrols", "air") for x in spec.get(k, [])]
    if len(set(names)) != len(names):
        raise SystemExit("two AI objects share a name %s: names make the object ids" % sorted({n for n in names if names.count(n) > 1}))
    nodes, ext = [], []
    for z in spec.get("zones", []):
        n, r = zone_node(z)
        nodes.append(n)
        ext.append((z["pos"], r))
    for o in spec.get("obstacles", []):
        n, r = obstacle_node(o)
        nodes.append(n)
        ext.append((o["pos"], r))
    for p in spec.get("patrols", []):
        path, act, P = patrol_nodes(p)
        nodes += [path, act]
        ext.append((P.min(0), 0.0))
        ext.append((P.max(0), 0.0))
    if nodes:
        streamed(nodes, ext, spec["ai_location"], out)
    air = [air_node(a)[0] for a in spec.get("air", [])]
    if air:
        global_location(air, spec["air_location"], out)
    return {"zones": len(spec.get("zones", [])), "obstacles": len(spec.get("obstacles", [])),
            "patrols": len(spec.get("patrols", [])), "air": len(air)}
