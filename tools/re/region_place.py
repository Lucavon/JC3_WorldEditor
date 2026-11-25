"""Our own regions + provinces (+ restart points) round project areas (docs/revolution.md §6, regions-traffic.md §2).

Usage (from workspace/):
  python tools/re/region_place.py build <region.json> <out_dir> [--index-from DIR]
  python tools/re/region_place.py music          # names of the CMusicTrack options (schema kinds/region.json lists the same)

region.json: {"regions": [{"region": {"name": "Region_Isle", "label": "Isla Mod", "id_tag": "...",
                                       "music_track" | "combat_music_track" | "heat_music_track": CMusicTrack name,
                                       "events": {"on_enter_event": ["7A85C2B5:61908", ...], ...}},
                           "province": {"name": "Province_Isle", "label": "Isla Mod Province", "id_tag": "...",
                                        "combat_music_track" | "heat_music_track": name, "north_of_the_wall": 0|1,
                                        "fow_warning_text": stringlookup key, "events": {"on_enter_event" | "on_exit_event": [...]},
                                        "names": {lang: text} or 11 texts in file order (optional, per language; "label" is the one text otherwise)},
                           "border": [[x, z], ...] (world, closed loop without the repeat, >= 4 points, <= 256 m apart),
                           "center": [x, z] (optional: the region's label point, used as the record's Center and for RadiusSq instead of the
                                      mean of the border points; it must lie inside the border; each "provinces" entry may carry its own),
                           "provinces": [{"name", "label", "id_tag", "border": [[x, z], ...], ...the "province" fields...}, ...]
                                        (optional, G2: several provinces in the region; then "province" is ignored and each
                                        province has its own border; without it: one province with the region's border),
                           "restart_points": [{"name": ..., "pos": [x, y, z], "yaw": deg (compass: 0 north, 90 east),
                                               "type": CRestartPoint type (6 = save point), "time_of_day": hours,
                                               "game_completed": 0|1, "start": "stand" | "vanilla", "id_tag": "..."}]},
                          ...] (any number; borders must not overlap),
              "traffic_rules": [{"name", "tags", "pos", "template", "fields", "own_provinces_only", "id_tag"}, ...] (optional,
                                G3: own CAmbientTrafficRule objects in the same location; see traffic_rule.py),
              "settlements": [...], "chaos": [...] (optional, G4: settlement_place.py; restart points may carry "settlement": name),
              (id_tag: object ids / the string key hash derive from it; default "jc3mod_<name lower-case>", see naming.py)
              "location": "global/jc3mod_regions", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"}
  (schema-1 form: "region", "province", "border", "restart_points" at the top level = a one-item "regions" list)
Writes into <out> (dropzone-shaped):
  global/revolution.revolutionc     live vanilla records + per region one RegionInfo + its ProvinceInfos (without "provinces":
                                    one with the region's border: the player is in the province as soon as they are in the
                                    region, so the DLC Black Hand gates see a province)
  global/revolution.stringlookup    live vanilla + the display names of every region and province in all 11 languages
  <location>.bl + .bl.toc           bare SARC with <location>.blo: per traffic rule one CAmbientTrafficRule (G3, traffic_rule.py); per region one CRegion + its CProvinces (templates Region_1 /
                                    Province_E of global/region_1_global.blo; music, events, north_of_the_wall, fow_warning_text
                                    from the spec, defaults empty/0; the template's disable_fow_mission_name and rebel swaps
                                    dropped) and one
                                    CRestartPoint per restart point (copied from global/frontend_global.blo with its camera
                                    and day-cycle children, moved). interaction_context: "stand" (default) = none; "vanilla"
                                    = an own copy of the template's CInteractionContext, moved with the point. Never the
                                    template's own one: that sits at the template's place near Cauda (-1823, 7489), and
                                    loading a save at our point started that interaction there (see "Why restart points")
  <index>                           the location index (--index-from: its rows kept) + one global row for <location>
                                    (copied from the vanilla global/region_1_global row)
Why restart points: loading a save picks the nearest CRestartPoint inside the saved `player_province`
(CGameStateFrontend::LocateSABposition 0x1409e7850, list 0x142f367f0 filled by CRestartPoint::Init), else the nearest one
overall: without one in our province a save made on the island loads at the airfield (-2672, 3639). Only type 6 points are in
that list (CRestartPoint::Init 0x140a99380); game_completed (+0x140) points are skipped in a normal game. After loading,
CGameStateFrontend::UpdateLoadWait 0x140a10d40 hands the chosen point to CMissionManager::SetupFrontendScene 0x140ac93f0:
it activates the CCameraObject child, applies the CDayCycle child and, if CRestartPoint::GetInteractionContext 0x140ac8d10
resolves the point's interaction_context (+0x128), starts that context's CInteraction on the player (0x140a46030), which
moves the player to the context. Hence the checks (check_restart_points): type 6, on dry land (y >= sea level + RP_DRY),
>= RP_EDGE inside its province (the game tests the record's spline, not our polygon), interaction context none or our own
copy next to the point; the editor's regions step also moves a point off water / steep ground (snap_restart_point).
"""
import copy
import json
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "adf"))
import avadf  # noqa: E402
from avadf import decode_instance, encode_instances  # noqa: E402
from avadf.values import Struct, Array, Str  # noqa: E402
from asset_catalog import hashlittle as H  # noqa: E402
import propfile  # noqa: E402
import rtpc  # noqa: E402
import traffic_rule  # noqa: E402

NAME, OID, WORLD, BORDER, WINDING, NAME_HASH, CLASS = 0xD31AB684, 0xCFFF8405, 0x6CA6D4B9, 0x1C1D51A9, 0x9661A8A0, 0x7D3A868C, 0x1473B179
MUSIC = (0xBA3F095C, 0x0FDAE1AB, 0x6B776A01)          # music_track, combat_music_track, heat_music_track
GAME_COMPLETED, RESTART_TYPE = 0xFF7597CB, 0x505A92B2
NORTH, FOW_TEXT, FOW_MISSION = 0x828C3C0F, 0x02E21187, 0xCD8176D4   # CProvince north_of_the_wall, fow_warning_text; CRegion disable_fow_mission_name
DAY_TIME, INTERACTION = 0x8E99176E, 0xBA8240A9                     # CDayCycle set_day_time (hours)
REGION_EVENTS = {"on_enter_event": 0x05D8F404, "on_exit_event": 0xCABBED57, "do_complete_event": 0x4A50D528,
                 "do_battle_mode_event": 0x8F6668B1, "do_peace_mode_event": 0x588098A0, "do_dlc2_mode_event": 0x7A3AB56A,
                 "leave_dlc2_mode_event": 0x6CA5C858}
PROVINCE_EVENTS = {"on_enter_event": 0x05D8F404, "on_exit_event": 0xCABBED57}
RESERVED = ("Region_4", "Region_5", "Region_6")        # would switch on the DLC traffic gates / map hiding
SEA = 1024.0                                           # sea level (world y)
RP_DRY, RP_EDGE, RP_SLOPE = 3.0, 32.0, 35.0            # restart point: m above sea, m inside the province border, max slope (deg)
RP_STARTS = ("stand", "vanilla")


def store():
    from asset_closure import Store
    from location_clone import DB
    return Store(DB)


def record_id(a, b):
    """CRegion/CProvince _object_id (u32 a, u32 b) -> record ID (same packing as the road graph keys)."""
    return ((a & 0xFFFF) << 48) | ((a >> 16) << 32) | ((b & 0xFFFF) << 16)


def object_id(tag):
    """Deterministic object id for a new object (u32 a, u32 b with b < 0x10000)."""
    return H(tag.encode()), H((tag + "#b").encode()) & 0xFFFF


def border_fields(loop, y=1024.0, tension=0.5):
    """Border floats + Clockwise/Center/RadiusSq as the vanilla exporter wrote them (checked on all 3 regions and 29
    provinces): the closed loop + its first 3 points repeated, Center = mean of all listed points (repeats included),
    RadiusSq = max XZ distance^2 from Center, Clockwise = shoelace area in (x, z) > 0."""
    pts = loop + loop[:3]
    floats = []
    for x, z in pts:
        floats += [x, y, z, tension]
    n = len(pts)
    cx, cz = sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n
    r2 = max((p[0] - cx) ** 2 + (p[1] - cz) ** 2 for p in pts)
    area = sum(loop[i][0] * loop[(i + 1) % len(loop)][1] - loop[(i + 1) % len(loop)][0] * loop[i][1]
               for i in range(len(loop))) / 2
    return floats, int(area > 0), [cx, y, cz], r2


def inside(loop, x, z):
    c = False
    for i in range(len(loop)):
        (ax, az), (bx, bz) = loop[i], loop[i - 1]
        if (az > z) != (bz > z) and x < (bx - ax) * (z - az) / (bz - az) + ax:
            c = not c
    return c


def provinces_of(g):
    """The province specs of a region spec, each with its own "border": the "provinces" list (G2) or the one "province"
    sharing the region's border."""
    if g.get("provinces"):
        return g["provinces"]
    if "_province" not in g:                  # one dict for the whole build: prepare() stores the loop / fields in it
        g["_province"] = dict(g["province"], border=g["border"])
    return [g["_province"]]


def dist_to_loop(loop, x, z):
    """Distance of (x, z) to the polygon's boundary."""
    best = float("inf")
    for i in range(len(loop)):
        (ax, az), (bx, bz) = loop[i - 1], loop[i]
        dx, dz = bx - ax, bz - az
        t = 0.0 if dx == dz == 0 else max(0.0, min(1.0, ((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz)))
        best = min(best, math.hypot(x - ax - t * dx, z - az - t * dz))
    return best


def strictly_inside(loop, x, z, eps=1.0):
    return inside(loop, x, z) and dist_to_loop(loop, x, z) > eps


def _inside_np(loop, x, z):
    """inside() for arrays of points."""
    import numpy as np
    p = np.asarray(loop, dtype=float)
    q = np.roll(p, 1, axis=0)
    ax, az, bx, bz = p[:, 0][None], p[:, 1][None], q[:, 0][None], q[:, 1][None]
    x, z = np.asarray(x)[:, None], np.asarray(z)[:, None]
    span = (az > z) != (bz > z)
    with np.errstate(divide="ignore", invalid="ignore"):
        cross = x < (bx - ax) * (z - az) / (bz - az) + ax
    return ((span & cross).sum(axis=1) % 2) == 1


def _dist_np(loop, x, z):
    """dist_to_loop() for arrays of points."""
    import numpy as np
    p = np.asarray(loop, dtype=float)
    q = np.roll(p, 1, axis=0)
    a, d = q[None], (p - q)[None]
    r = np.stack((np.asarray(x), np.asarray(z)), axis=1)[:, None] - a
    t = np.clip((r * d).sum(axis=2) / np.maximum((d * d).sum(axis=2), 1e-12), 0.0, 1.0)
    return np.hypot(r[..., 0] - t * d[..., 0], r[..., 1] - t * d[..., 1]).min(axis=1)


def overlap_area(a, b, n=1500, eps=1.0):
    """How many of the sample points lie more than eps inside both polygons (0 = they only touch or stay apart). UF-6: THE overlap rule, the editor has the
    same one (core/border_overlap.gd, parity: godot/editor/tests/fixtures/overlap/cases.json): neighbours share border points, and 1 cm of noise on a shared
    edge is no overlap. The samples follow each border just inside it (a thin overlap has that border on its side), plus a grid over the common box for what
    has no border in it, at most n per border inside the common box (2 m apart while that fits, so a long shared border costs no more than a short one)."""
    import numpy as np
    x0 = max(min(p[0] for p in a), min(p[0] for p in b))
    x1 = min(max(p[0] for p in a), max(p[0] for p in b))
    z0 = max(min(p[1] for p in a), min(p[1] for p in b))
    z1 = min(max(p[1] for p in a), max(p[1] for p in b))
    if x0 > x1 or z0 > z1:
        return 0
    off = eps * 1.01
    xs, zs = [], []
    for loop in (a, b):
        arr = np.asarray(loop, dtype=float)
        nxt = np.roll(arr, -1, axis=0)
        ln = np.hypot(*(nxt - arr).T)
        cut = (np.maximum(arr[:, 0], nxt[:, 0]) >= x0 - off) & (np.minimum(arr[:, 0], nxt[:, 0]) <= x1 + off) & (
            np.maximum(arr[:, 1], nxt[:, 1]) >= z0 - off) & (np.minimum(arr[:, 1], nxt[:, 1]) <= z1 + off) & (ln > 0)
        if not cut.any():
            continue
        step = max(2.0, ln[cut].sum() / n)
        for p0, p1, L in zip(arr[cut], nxt[cut], ln[cut]):
            k = max(1, int(L / step))
            t = (np.arange(k) + 0.5) / k
            d = (p1 - p0) / L
            for sign in (1.0, -1.0):            # (which side is inside depends on the winding)
                xs.append(p0[0] + (p1[0] - p0[0]) * t - sign * d[1] * off)
                zs.append(p0[1] + (p1[1] - p0[1]) * t + sign * d[0] * off)
    g = (np.arange(32) + 0.5) / 32
    gx, gz = np.meshgrid(x0 + (x1 - x0) * g, z0 + (z1 - z0) * g)
    xs.append(gx.ravel())
    zs.append(gz.ravel())
    x, z = np.concatenate(xs), np.concatenate(zs)
    keep = (x >= x0) & (x <= x1) & (z >= z0) & (z <= z1)
    x, z = x[keep], z[keep]
    if x.size == 0:
        return 0
    hit = _inside_np(a, x, z)
    hit[hit] = _inside_np(b, x[hit], z[hit])
    x, z = x[hit], z[hit]
    if x.size == 0:
        return 0
    return int(((_dist_np(a, x, z) > eps) & (_dist_np(b, x, z) > eps)).sum())


def prepare(g):
    """Border loops and record fields ("_loop", "_fields") of a region spec and of each of its provinces."""
    loop = [(float(x), float(z)) for x, z in g["border"]]
    assert len(loop) >= 4
    assert max(math.dist(loop[i], loop[i - 1]) for i in range(len(loop))) <= 256.0 + 1e-6, "border points > 256 m apart"
    g["_loop"], g["_fields"] = loop, border_fields(loop)
    for p in provinces_of(g):
        p["_loop"] = [(float(x), float(z)) for x, z in p["border"]]
        assert len(p["_loop"]) >= 4, ("province needs >= 4 border points", p["name"])
        assert max(math.dist(p["_loop"][i], p["_loop"][i - 1]) for i in range(len(p["_loop"]))) <= 256.0 + 1e-6, \
            ("province border points > 256 m apart", p["name"])
        p["_fields"] = g["_fields"] if p["_loop"] == loop else border_fields(p["_loop"])
        if p.get("center"):
            p["_fields"] = with_center(p["_loop"], p["_fields"], p["center"])
    if g.get("center"):
        g["_fields"] = with_center(loop, g["_fields"], g["center"])
        for p in provinces_of(g):                          # a province sharing the region's loop shares its Center too, unless it has its own
            if p["_loop"] == loop and not p.get("center"):
                p["_fields"] = g["_fields"]


def with_center(loop, fields, center):
    """border_fields() with the label point (x, z) as Center (y kept) and RadiusSq measured from it: the farthest listed point (the loop plus its
    first three repeated). The engine's containment test (0x140d278d0) rejects points farther than 1.5 x RadiusSq from Center, so every point of
    the polygon stays inside it."""
    floats, cw, c, _ = fields
    cx, cz = float(center[0]), float(center[1])
    pts = loop + loop[:3]
    return floats, cw, [cx, c[1], cz], max((x - cx) ** 2 + (z - cz) ** 2 for x, z in pts)


def check_region(g, n=64):
    """G2 checks of one region spec (loops under "_loop" / province "_loop"): every province inside the region, no two
    provinces overlap, each province's Center (the point that assigns it to its region) inside the region. Returns
    (errors, warnings); the warnings are the documented fallbacks: a gap in the region not covered by any province, a province
    without a restart point (a save made there loads at the nearest restart point overall)."""
    err, warn = [], []
    region, provs = g["_loop"], provinces_of(g)
    if len(provs) == 1 and "provinces" not in g:
        return err, warn
    for p in provs:
        loop, nm = p["_loop"], p["name"]
        out = [q for q in loop if not (inside(region, *q) or dist_to_loop(region, *q) <= 1.0)]
        if out:
            err.append("province %s leaves region %s at %s" % (nm, g["region"]["name"], out[0]))
        cx, _, cz = p["_fields"][2]
        if p.get("center") and not inside(loop, cx, cz):
            err.append("province %s: its Center (%.0f, %.0f) is outside its own border" % (nm, cx, cz))
        if not inside(region, cx, cz):
            err.append("province %s: Center (%.0f, %.0f) is outside region %s" % (nm, cx, cz, g["region"]["name"]))
    for i, p in enumerate(provs):
        for q in provs[:i]:
            k = overlap_area(p["_loop"], q["_loop"])
            if k:
                err.append("provinces %s and %s overlap" % (q["name"], p["name"]))
    xs, zs = [q[0] for q in region], [q[1] for q in region]
    tot = gap = 0
    for i in range(n):
        for j in range(n):
            x = min(xs) + (max(xs) - min(xs)) * (i + 0.5) / n
            z = min(zs) + (max(zs) - min(zs)) * (j + 0.5) / n
            if strictly_inside(region, x, z):
                tot += 1
                gap += not any(inside(p["_loop"], x, z) for p in provs)
    if gap > 0.01 * tot:
        warn.append("region %s: %d%% of its area is in no province (nothing there is 'in a province': hostile DLC traffic "
                    "gates pass, no banner)" % (g["region"]["name"], round(100 * gap / tot)))
    for p in provs:
        if not any(inside(p["_loop"], r["pos"][0], r["pos"][2]) for r in g.get("restart_points", []) if save_point(r)):
            warn.append("province %s has no restart point: a save made in it loads at the nearest restart point overall" % p["name"])
    return err, warn


def save_point(r):
    """A restart point LocateSABposition considers for a normal save: type 6, not game_completed."""
    return int(r.get("type", 6)) == 6 and not r.get("game_completed")


def ground_problems(height, loop, x, z, dry=RP_DRY, edge=RP_EDGE, slope=RP_SLOPE):
    """Why (x, z) is a bad restart point spot (empty = fine): ground under water or at the waterline, steep, too close to the
    province border loop. height(x, z) = terrain world y."""
    out = []
    g = float(height(x, z))
    if g < SEA + dry:
        out.append("ground y %.1f is under water / at the waterline (sea level %g, need >= %g)" % (g, SEA, SEA + dry))
    s = slope_deg(height, x, z)
    if s > slope:
        out.append("slope %.0f deg > %g" % (s, slope))
    if not inside(loop, x, z):
        out.append("outside its province")
    elif dist_to_loop(loop, x, z) < edge:
        out.append("%.0f m from the province border (< %g)" % (dist_to_loop(loop, x, z), edge))
    return out


def slope_deg(height, x, z, d=4.0):
    g = float(height(x, z))
    return math.degrees(math.atan(max(abs(float(height(x + dx, z + dz)) - g) for dx, dz in ((d, 0), (-d, 0), (0, d), (0, -d))) / d))


def snap_restart_point(height, loop, x, z, radius=768.0, step=8.0, **kw):
    """Nearest spot to (x, z) on a grid of `step` m within `radius` where ground_problems() is empty: (x, z), or None."""
    if not ground_problems(height, loop, x, z, **kw):
        return x, z
    n = int(radius // step)
    offs = sorted(((i * step, j * step) for i in range(-n, n + 1) for j in range(-n, n + 1)
                   if 0 < (i * i + j * j) * step * step <= radius * radius), key=lambda o: o[0] ** 2 + o[1] ** 2)
    for dx, dz in offs:
        if inside(loop, x + dx, z + dz) and not ground_problems(height, loop, x + dx, z + dz, **kw):
            return x + dx, z + dz
    return None


def check_restart_points(g):
    """Restart point checks of one region spec (after prepare()): (errors, warnings). Errors: in no province of the region,
    closer than RP_EDGE to its province border, y below sea level + RP_DRY (the spawn would be in the sea), unknown start.
    Warnings: not a load-game point (type != 6 or game_completed)."""
    err, warn = [], []
    loops = [(p["name"], p["_loop"]) for p in provinces_of(g)]
    for k, r in enumerate(g.get("restart_points", [])):
        nm = r.get("name", "#%d" % k)
        x, y, z = (float(v) for v in r["pos"])
        prov = next(((pn, lp) for pn, lp in loops if inside(lp, x, z)), None)
        if prov is None:
            err.append("restart point %s at (%.0f, %.0f) is in no province of region %s" % (nm, x, z, g["region"]["name"]))
        elif dist_to_loop(prov[1], x, z) < RP_EDGE:
            err.append("restart point %s is %.0f m from the border of province %s (keep >= %g m inside: the game tests the "
                       "record's spline)" % (nm, dist_to_loop(prov[1], x, z), prov[0], RP_EDGE))
        if y < SEA + RP_DRY:
            err.append("restart point %s at y %.1f is under water (sea level %g, need >= %g)" % (nm, y, SEA, SEA + RP_DRY))
        if r.get("start", "stand") not in RP_STARTS:
            err.append("restart point %s: start %r is not one of %s" % (nm, r.get("start"), RP_STARTS))
        if not save_point(r) and int(r.get("type", 6)) not in (1, 2):     # types 1 / 2 are settlement points (G4)
            warn.append("restart point %s (type %s%s) is not a load-game point: only type 6 without game_completed is" %
                        (nm, r.get("type", 6), ", game_completed" if r.get("game_completed") else ""))
    return err, warn


def mat_mul(a, b):
    """4x4 row-major product a * b (row vectors: p * a * b)."""
    return [sum(a[4 * i + k] * b[4 * k + j] for k in range(4)) for i in range(4) for j in range(4)]


def rigid_inv(m):
    """Inverse of a rotation + translation matrix (row-major, translation in row 3)."""
    r = [m[4 * j + i] for i in range(3) for j in range(3)]            # transpose of the 3x3
    t = [-sum(m[12 + k] * r[3 * k + j] for k in range(3)) for j in range(3)]
    return r[0:3] + [0] + r[3:6] + [0] + r[6:9] + [0] + t + [1]


def i32(v):
    return struct.pack("<i", struct.unpack("<i", struct.pack("<I", v & 0xFFFFFFFF))[0])


def put(node, h, t, v):
    """Set property h (added in hash order if the template lacks it)."""
    for i, (k, _, _) in enumerate(node.props):
        if k == h:
            node.props[i] = (h, t, v)
            return
    node.props.append((h, t, v))
    node.props.sort(key=lambda p: p[0])


def event_list(ids):
    """RTPC events value: u32 count + (u32 a, u32 b) per target object id given as "AAAAAAAA:b" (hex : decimal)."""
    out = b""
    for i in ids:
        a, _, b = str(i).partition(":")
        assert a and b, ("event target must be 'AAAAAAAA:b' (hex:decimal object id)", i)
        out += struct.pack("<II", int(a, 16), int(b))
    return struct.pack("<I", len(ids)) + out


def music_ids(st):
    """{CMusicTrack name: packed _object_id}. The tracks vanilla regions / provinces use sit in their own region_N_global.blo
    (13 per file: 10 generic names, the same FMOD events in every region, and Region_N_Music_Exp / _Threat / _Heat); the 45
    named tracks of global/global_music.blo are cutscene / mission music. The first definition of a name wins (Region 1's
    ids for the generic names); the two unnamed 'CMusicTrack's of global_music cannot be told apart and are left out."""
    out = {}
    for path in ("global/region_%d_global.blo" % i for i in (1, 2, 3)):
        _, _, data = st.read(path)
        for c in rtpc.parse(data).children:
            if c.get(CLASS) == b"CMusicTrack":
                out.setdefault(c.get(NAME).decode(), c.get(OID))
    _, _, data = st.read("global/global_music.blo")
    for c in rtpc.parse(data).children:
        if c.get(CLASS) == b"CMusicTrack" and c.get(NAME) != b"CMusicTrack":
            out.setdefault(c.get(NAME).decode(), c.get(OID))
    return out


def tmp_adf(st, path, out):
    _, _, data = st.read(path)
    assert data, path
    p = os.path.join(out, "_in_" + os.path.basename(path))
    open(p, "wb").write(data)
    return p


def settlement_edits(rev, edits):
    """SL: vanilla SettlementInfo records edited in place (border / type / invisible) or removed, by Name. Returns warnings (a chaos
    object of the settlement that the new border leaves out: at the next world start it counts for no settlement)."""
    from avadf.values import Array
    import settlement_place
    by = {str(s["Name"]): s for s in rev["Settlements"]}
    warn = []
    for e in edits:
        s = by.get(e["vanilla"])
        assert s is not None, "vanilla settlement %r not found in the revolution records (entity %s)" % (e["vanilla"], e.get("entity"))
        if e.get("remove"):
            rev["Settlements"].remove(s)
            continue
        if e.get("border"):
            old = (settlement_place.loop_of(list(s["Border"])), int(s["Clockwise"]), list(s["Center"]), float(s["RadiusSq"]))
            loop = [(float(x), float(z)) for x, z in e["border"]]
            floats, cw, center, r2 = border_fields(loop, y=float(s["Center"][1]))
            s.update(Border=Array(s["Border"].type, floats), Clockwise=cw, Center=list(center), RadiusSq=r2)
            n = 0
            for c in rev["Chaos"]:
                x, z = c["Position"][0], c["Position"][2]
                if settlement_place.engine_inside(*old, x, z) and not settlement_place.engine_inside(loop, cw, center, r2, x, z):
                    n += 1
            if n:
                warn.append("vanilla settlement %s: %d of its chaos objects lie outside the new border: after the next start they count "
                            "for no settlement (it may then never liberate)" % (e["vanilla"], n))
        if "type" in e:
            s.update(Type=int(e["type"]))
        if "invisible" in e:
            s.update(Invisible=int(bool(e["invisible"])))
    return warn


def pda_movie(st, out, provinces, regions):
    """ui/comm_map.gfx with its province / region pools raised to fit the records (map_movie.py): vanilla's movie has 35 province and 6
    region clips and silently skips a province past them (no name label, no selection highlight; Europe's 57 provinces, 2026-11-06).
    Written only when the records outgrow vanilla's pools, so a project that fits ships no movie of its own."""
    import map_movie
    _, _, data = st.read(map_movie.MOVIE)
    new = map_movie.widen(data, provinces, regions)
    if new is None:
        return
    dst = os.path.join(out, *map_movie.MOVIE.split("/"))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "wb").write(new)
    print(f"{dst}: PDA pools widened to {map_movie.pools(new)} ({provinces} provinces, {regions} regions in the records)")


def records(st, out, regs, ids, loc, sets=(), chaos=(), vedits=()):
    """Append each region's RegionInfo + ProvinceInfo (regs: region specs with their border_fields under "_fields") and, G4, the
    SettlementInfo / ChaosInfo records of `sets` / `chaos`; SL: vanilla settlement edits `vedits` (settlement_edits)."""
    p = tmp_adf(st, "global/revolution.revolutionc", out)
    adf = avadf.load(p)
    lib = adf.type_library()
    rev = decode_instance(adf, adf.instances[0], lib)
    os.remove(p)
    reg_t, prov_t = rev["Regions"][0], rev["Provinces"][0]
    if sets:
        import settlement_place
        bad, soft = settlement_place.split_clash(settlement_place.vanilla_clash(rev, sets), bool(os.environ.get("JC3_WORLD")))
        for w in soft:
            print("WARNING:", w)
        assert not bad, "; ".join(bad)
    names = {str(r["Name"]) for r in rev["Regions"]} | {str(r["Name"]) for r in rev["Provinces"]}
    for spec in regs:
        floats, cw, center, r2 = spec["_fields"]
        rn = spec["region"]["name"]
        assert rn not in names and rn not in RESERVED, rn
        names.add(rn)
        r = Struct(reg_t.type, dict(reg_t))
        r.update(ID=ids[rn][2], Name=Str(rn), LocalizedName=loc[rn], Index=0, Border=Array(reg_t["Border"].type, floats),
                 Clockwise=cw, Center=list(center), RadiusSq=r2, Threshold=10000)
        rev["Regions"].append(r)
        for ps in provinces_of(spec):          # each province's Center decides its region (the first one containing it)
            pn = ps["name"]
            assert pn not in names and pn not in RESERVED, pn
            names.add(pn)
            pf, pcw, pc, pr2 = ps["_fields"]
            q = Struct(prov_t.type, dict(prov_t))
            q.update(ID=ids[pn][2], Name=Str(pn), LocalizedName=loc[pn], Type=0, Border=Array(prov_t["Border"].type, pf),
                     Clockwise=pcw, Center=list(pc), RadiusSq=pr2)
            rev["Provinces"].append(q)
    if sets:
        nc = settlement_place.add_records(rev, sets, chaos)
        print(f"settlements: +{len(sets)} SettlementInfo, +{nc} ChaosInfo")
    if vedits:
        for w in settlement_edits(rev, vedits):
            print("WARNING:", w)
        print("vanilla settlements: %d edited, %d removed" % (sum(1 for e in vedits if not e.get("remove")),
                                                             sum(1 for e in vedits if e.get("remove"))))
    encode_instances(adf, [rev], lib)
    dst = os.path.join(out, "global", "revolution.revolutionc")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    adf.save(dst)
    a2 = avadf.load(dst)
    v2 = decode_instance(a2, a2.instances[0], a2.type_library())
    k = len(regs)
    pnames = [p["name"] for g in regs for p in provinces_of(g)]
    if k:
        assert [str(r["Name"]) for r in v2["Regions"][-k:]] == [g["region"]["name"] for g in regs]
        assert [str(r["Name"]) for r in v2["Provinces"][-len(pnames):]] == pnames
    print(f"{dst}: {len(v2['Regions'])} regions, {len(v2['Provinces'])} provinces")
    pda_movie(st, out, len(v2["Provinces"]), len(v2["Regions"]))


LANGS = ("en", "fr", "de", "it", "es", "ru", "pl", "ja", "pt", "es-419", "ar")     # the 11 languages of the stringlookup, in file order


def texts11(v, n=11):
    """A name given as one text (all languages), n texts in file order, or {lang: text} (a missing language = the "en" text): n texts."""
    if isinstance(v, str):
        return [v] * n
    if isinstance(v, dict):
        return [v.get(l) or v.get("en") for l in LANGS][:n]
    assert len(v) == n, ("a name needs %d texts" % n, v)
    return list(v)


def strings(st, out, labels):
    """labels: {localized hash: text, or per-language texts (texts11)}, added to every language."""
    p = tmp_adf(st, "global/revolution.stringlookup", out)
    adf = avadf.load(p)
    lib = adf.type_library()
    v = decode_instance(adf, adf.instances[0], lib)
    os.remove(p)
    text = v["Text"]
    blob = bytearray(text.data if text.data is not None else bytes(x & 0xFF for x in text))
    pair_t = v["Languages"][0]["SortedPairs"][0].type
    per = {h: texts11(t, len(v["Languages"])) for h, t in labels.items()}
    offs = {}                       # (name, text) -> offset: the languages of one name that read the same share one entry (one-text form: one entry)
    for h in labels:
        for t in per[h]:
            if (h, t) not in offs:
                offs[(h, t)] = len(blob)
                blob += t.encode("utf-8") + b"\0"
    for i, lang in enumerate(v["Languages"]):
        pairs = lang["SortedPairs"]
        assert not any(pp["Hash"] in per for pp in pairs), "localized hash clash"
        new = list(pairs) + [Struct(pair_t, {"Hash": h, "TextOffset": offs[(h, per[h][i])]}) for h in per]
        new.sort(key=lambda pp: pp["Hash"])
        lang["SortedPairs"] = Array(pairs.type, new)
    v["Text"] = (Array(text.type, data=bytes(blob)) if text.data is not None
                 else Array(text.type, [b if b < 128 else b - 256 for b in blob]))
    encode_instances(adf, [v], lib)
    dst = os.path.join(out, "global", "revolution.stringlookup")
    adf.save(dst)
    a2 = avadf.load(dst)
    v2 = decode_instance(a2, a2.instances[0], a2.type_library())
    t2 = v2["Text"]
    b2 = bytes(t2.data) if t2.data is not None else bytes(x & 0xFF for x in t2)
    for i, lang in enumerate(v2["Languages"]):
        hs = [pp["Hash"] for pp in lang["SortedPairs"]]
        assert hs == sorted(hs)
        for pp in lang["SortedPairs"]:
            if pp["Hash"] in per:
                o = pp["TextOffset"]
                assert b2[o:b2.index(b"\0", o)].decode() == per[pp["Hash"]][i]
    print(f"{dst}: +{len(per)} names x {len(v2['Languages'])} languages")


def yaw_matrix(yaw, pos):
    """World matrix (row-major, translation last) facing compass `yaw` (0 = north = -Z; the character faces -Z of its row)."""
    a = math.radians(yaw)
    s, c = math.sin(a), math.cos(a)
    return [c, 0, s, 0, 0, 1, 0, 0, -s, 0, c, 0, pos[0], pos[1], pos[2], 1]     # -row 2 = (sin, 0, -cos)


def restart_points(st, rps, loops, tag):
    """CRestartPoint nodes (with children) copied from the first normal (game_completed 0) vanilla one, re-placed; with start
    "vanilla" each followed by its own copy of the template's CInteractionContext (same offset to the point)."""
    _, _, data = st.read("global/frontend_global.blo")
    src = rtpc.parse(data)
    tpl = next(c for c in src.children if c.get(CLASS) == b"CRestartPoint" and c.get(GAME_COMPLETED) == b"\0\0\0\0"
               and c.get(RESTART_TYPE) == struct.pack("<i", 6))
    ctx_t = next(c for c in src.children if c.get(OID) == tpl.get(INTERACTION))
    rel = mat_mul(list(struct.unpack("<16f", ctx_t.get(WORLD))), rigid_inv(list(struct.unpack("<16f", tpl.get(WORLD)))))
    out = []
    for k, rp in enumerate(rps):
        assert any(inside(lp, rp["pos"][0], rp["pos"][2]) for lp in loops), ("restart point outside the province", rp)
        n = copy.deepcopy(tpl)
        world = yaw_matrix(rp.get("yaw", 0.0), rp["pos"])
        n.set(WORLD, struct.pack("<16f", *world))            # children (camera, day cycle) are parent-relative: kept
        if rp.get("name"):                                   # the template's name main_character_start_pos is not ours
            n.set(NAME, rp["name"].encode())
            n.set(NAME_HASH, i32(H(rp["name"].encode())))
        n.set(RESTART_TYPE, struct.pack("<i", int(rp.get("type", 6))))
        n.set(GAME_COMPLETED, struct.pack("<i", int(rp.get("game_completed", 0))))
        if rp.get("time_of_day") is not None:
            day = next(c for c in n.children if c.get(CLASS) == b"CDayCycle")
            day.set(DAY_TIME, struct.pack("<f", float(rp["time_of_day"])))
        t0 = rp.get("id_tag") or "%s:%s" % (tag, rp.get("name", k))
        todo = [(n, t0)]
        if rp.get("start", "stand") == "vanilla":            # own context next to the point (world-placed, like vanilla's)
            c = copy.deepcopy(ctx_t)
            c.set(WORLD, struct.pack("<16f", *mat_mul(rel, world)))
            c.set(OID, struct.pack("<II", *object_id(t0 + "/context")))
            todo.append((c, t0 + "/context"))
        if rp.get("_settlement_id"):                         # G4: type 1 / 2 points name their settlement (record id, decimal text)
            put(n, 0xE4498BBF, 3, rp["_settlement_id"].encode())
        n.set(INTERACTION, todo[1][0].get(OID) if len(todo) > 1 else b"\0" * 8)   # "stand": none = no interaction on load
        stack = list(todo)
        while stack:
            node, t = stack.pop()
            node.name = H(("jc3mod node " + t).encode())
            if node.get(OID) is not None:
                node.set(OID, struct.pack("<II", *object_id(t)))
            stack += [(c, "%s/%d" % (t, i)) for i, c in enumerate(node.children)]
        out += [m for m, _ in todo]
    return out


def location(st, out, spec, regs, ids):
    """One location with every region's CRegion + CProvinces (each at its border's centre) and all restart points."""
    _, _, data = st.read("global/region_1_global.blo")
    src = rtpc.parse(data)
    reg_t = next(c for c in src.children if c.get(NAME) == b"Region_1")
    prov_t = next(c for c in src.children if c.get(NAME) == b"Province_E")
    nodes, rps, origins = [], [], []
    music = music_ids(st)
    for g in regs:
        n_, r_, o_ = region_nodes(reg_t, prov_t, g, ids, spec["location"], st, music)
        nodes += n_
        rps += r_
        origins.append(o_)
    rules = rule_nodes(st, spec.get("traffic_rules", []))
    sets = spec.get("settlements") or []
    if sets:
        import settlement_place
        sets = settlement_place.nodes(st, sets, music)
    root = rtpc.Node(src.name, list(src.props), sorted(nodes + rps + rules + sets, key=lambda c: c.name))
    blo = rtpc.build(root)
    assert len(rtpc.parse(blo).children) == len(regs) + sum(len(provinces_of(g)) for g in regs) + len(rps) + len(rules) + len(sets)
    bad, ok = check_location(blo)
    assert not bad, ("restart points: " + "; ".join(bad))
    print("check restart points: %s" % (", ".join(ok) or "none"))
    from asset_test import sarc_write
    from landmark import toc_write
    loc = spec["location"]
    bl = sarc_write([(loc + ".blo", blo, None)])
    off = bl.index(blo)
    dst = os.path.join(out, loc + ".bl")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "wb").write(bl)
    open(dst + ".toc", "wb").write(toc_write([(loc + ".blo", off, len(blo))]))
    what = " + ".join("CRegion + %d CProvince + %d CRestartPoint, origin %s" % (
        len(provinces_of(g)), len(g.get("restart_points", [])), o) for g, o in zip(regs, origins))
    if rules:
        what = " + ".join(([what] if what else []) + ["%d CAmbientTrafficRule" % len(rules)])
    if sets:
        what = " + ".join(([what] if what else []) + ["%d CSettlement" % len(sets)])
    print(f"{dst}: {loc}.blo ({len(blo)} bytes: {what}) + .toc")


def check_location(blo):
    """Check of the written objects: every CRestartPoint's interaction_context is none or a CInteractionContext of this
    location within 16 m of the point (the game moves the player to it after loading, SetupFrontendScene 0x140ac93f0), and
    the point is above sea level + RP_DRY. Returns (errors, one "name (x, y, z) start" line per point)."""
    root = rtpc.parse(blo)
    ctx = {c.get(OID): c for c in root.children if c.get(CLASS) == b"CInteractionContext"}
    bad, ok = [], []
    for c in root.children:
        if c.get(CLASS) != b"CRestartPoint":
            continue
        nm = c.get(NAME, b"?").decode()
        p = struct.unpack("<16f", c.get(WORLD))[12:15]
        ic = c.get(INTERACTION)
        if ic not in (None, b"\0" * 8):
            q = ctx.get(ic)
            if q is None:
                bad.append("%s: interaction_context %08X:%08X is not ours (a vanilla one would move the player there)" %
                           ((nm,) + struct.unpack("<II", ic)))
                continue
            d = math.dist(p, struct.unpack("<16f", q.get(WORLD))[12:15])
            if d > 16:
                bad.append("%s: its interaction context is %.0f m away" % (nm, d))
        if p[1] < SEA + RP_DRY:
            bad.append("%s: y %.1f is under water" % (nm, p[1]))
        ok.append("%s (%.0f, %.1f, %.0f) %s" % (nm, p[0], p[1], p[2], "stand" if ic in (None, b"\0" * 8) else "vanilla"))
    return bad, ok


def rule_nodes(st, specs):
    """G3: the CAmbientTrafficRule nodes of the rule specs (checked first: tags select vehicles, fields in range, names unique
    and not vanilla ones)."""
    if not specs:
        return []
    tpls = traffic_rule.templates(st)
    defs = traffic_rule.vehicle_defs(st)
    seen, out = set(), []
    for sp in specs:
        err, warn = traffic_rule.check_rule(sp, defs, tpls)
        if sp["name"] in tpls or sp["name"] in seen:
            err.append("rule name %r is used twice or is a vanilla rule" % sp["name"])
        seen.add(sp["name"])
        for w in warn:
            print("WARNING:", w)
        assert not err, "; ".join(err)
        tname = sp.get("template")
        if not tname:
            m, _ = traffic_rule.select(defs, sp["tags"]) if defs else ([], [])
            tname = traffic_rule.POOL_TEMPLATE[(traffic_rule.pools_of(m) or ["ground"])[0]]
        out.append(traffic_rule.rule_node(tpls[tname], sp))
    return out


def music_id(music, name):
    """Packed _object_id of CMusicTrack `name`; none/empty = the null track (no music of that kind)."""
    if not name or name == "none":
        return b"\0" * 8
    assert name in music, ("unknown music track %r (global/global_music.blo)" % name, sorted(music))
    return music[name]


def part_node(tpl, sp, part, loop, cw, ids, music):
    """CRegion / CProvince node of one border loop (origin = the loop's mean point, rounded; border local to it)."""
    cx, cz = sum(p[0] for p in loop) / len(loop), sum(p[1] for p in loop) / len(loop)
    origin = (round(cx), 1024.0, round(cz))
    local = []
    for x, z in loop + loop[:3]:
        local += [x - origin[0], 0.0, z - origin[2], 0.5]
    M = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, origin[0], origin[1], origin[2], 1]
    name = sp["name"]
    evs = REGION_EVENTS if part == "region" else PROVINCE_EVENTS
    events = sp.get("events") or {}
    assert set(events) <= set(evs), ("unknown %s events" % part, sorted(set(events) - set(evs)))
    by_hash = {v: k for k, v in evs.items()}
    props = [(h, t, event_list(events.get(by_hash.get(h), [])) if t == 14 else v) for h, t, v in tpl.props]   # unnamed: empty
    props = [p for p in props if p[0] != FOW_MISSION]       # CRegion disable_fow_mission_name: template's mf100 (leak)
    n = rtpc.Node(H(("jc3mod node " + name).encode()), props, [])                   # SRebelSwap children dropped ...
    if part == "province" and sp.get("rebel_swaps"):     # ... except on a province that holds a counted settlement (G4c): the
        for k, c in enumerate(tpl.children):             # swaps pick by the province's completion, which now moves
            c = copy.deepcopy(c)
            c.set(OID, struct.pack("<II", *object_id("%s/swap%d" % (sp.get("id_tag") or "jc3mod_" + name.lower(), k))))
            c.name = H(("jc3mod node %s/swap%d" % (name, k)).encode())
            n.children.append(c)
    a, b = ids[name][:2]
    n.set(NAME, name.encode())
    n.set(OID, struct.pack("<II", a, b))
    n.set(NAME_HASH, i32(H(name.encode())))
    n.set(WORLD, struct.pack("<16f", *M))
    n.set(BORDER, struct.pack("<I", len(local)) + struct.pack("<%df" % len(local), *local))
    n.set(WINDING, i32(cw))
    for h, key in zip(MUSIC, ("music_track", "combat_music_track", "heat_music_track")):
        if n.get(h) is not None:
            n.set(h, music_id(music, sp.get(key)))
    if part == "province":
        n.set(NORTH, struct.pack("<i", int(bool(sp.get("north_of_the_wall", 0)))))
        if sp.get("fow_warning_text"):
            put(n, FOW_TEXT, 3, sp["fow_warning_text"].encode())
    return n, origin


def region_nodes(reg_t, prov_t, spec, ids, location_name, st, music):
    """CRegion + CProvinces of one region and its restart points; returns (nodes, restart points, region origin)."""
    n, origin = part_node(reg_t, spec["region"], "region", spec["_loop"], spec["_fields"][1], ids, music)
    nodes = [n]
    provs = provinces_of(spec)
    for ps in provs:
        nodes.append(part_node(prov_t, ps, "province", ps["_loop"], ps["_fields"][1], ids, music)[0])
    return nodes, restart_points(st, spec.get("restart_points", []), [p["_loop"] for p in provs], location_name), origin


def index(out, spec, index_from, add_row=True):
    import location_clone as lc
    rel = spec["index"]
    if index_from:
        idx = propfile.Reader(open(os.path.join(index_from, rel), "rb").read()).node()
    else:
        idx = {"values": {}, "children": {}}
    world = propfile.Reader(open(lc.WORLD_BIN, "rb").read()).node()
    fh = "%08X" % H(b"file")
    src = next(c for c in world["children"].values() if c["values"].get(fh, (0, ""))[1] == "global/region_1_global")
    e = copy.deepcopy(src)
    e["values"][fh] = (3, spec["location"])
    key = "%08X" % H(spec["location"].encode())
    n0 = len(idx["children"])
    if add_row:                                           # SL: False = only the rows of the earlier steps (no location of ours)
        idx["children"][key] = e
    dst = os.path.join(out, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "wb").write(propfile.write_node(idx))
    print(f"{dst}: {n0} rows kept + {spec['location']} (global row)")


def overlap(a, b):
    """Two border loops overlap (overlap_area: more than 1 m inside both). Loops that only touch (neighbouring regions that share border points) do not."""
    return overlap_area(a, b) > 0


def _is_utf8(raw):
    try:
        raw.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def locale_encoding():
    import locale
    return locale.getpreferredencoding(False)


def build(spec_path, out, index_from=None):
    raw = open(spec_path, "rb").read()                    # the editor writes UTF-8; a spec that is not valid UTF-8 keeps the old locale reading
    spec = json.loads(raw.decode("utf-8") if _is_utf8(raw) else raw.decode(locale_encoding()))
    os.makedirs(out, exist_ok=True)
    regs = spec["regions"] if "regions" in spec else ([{k: spec[k] for k in ("region", "province", "provinces", "border", "restart_points")
                                                         if k in spec}] if "region" in spec else [])
    ids, loc = {}, {}
    for g in regs:
        prepare(g)
        for part, sp in [("region", g["region"])] + [("province", p) for p in provinces_of(g)]:
            name = sp["name"]
            assert name not in ids, ("name used twice", name)
            tag = sp.get("id_tag") or "jc3mod_" + name.lower()
            a, b = object_id(tag)
            ids[name] = (a, b, record_id(a, b))
            loc[name] = H((tag + "_name").encode())
        err, warn = check_region(g)
        e2, w2 = check_restart_points(g)
        err, warn = err + e2, warn + w2
        for w in warn:
            print("WARNING:", w)
        assert not err, ("region %s: " % g["region"]["name"] + "; ".join(err))
    for i in range(len(regs)):
        for j in range(i):
            assert not overlap(regs[i]["_loop"], regs[j]["_loop"]), \
                ("region borders overlap", regs[j]["region"]["name"], regs[i]["region"]["name"])
    sets, chaos = spec.get("settlements") or [], spec.get("chaos") or []
    if sets:                                              # G4: settlements, chaos records, restart point links
        import settlement_place
        err, warn = settlement_place.prepare(sets, regs, chaos)
        e2, w2 = settlement_place.link_restart_points(sets, regs)
        for w in warn + w2:
            print("WARNING:", w)
        assert not (err + e2), "; ".join(err + e2)
    st = store()
    vedits = spec.get("settlement_edits") or []
    if vedits and not regs:                               # SL: vanilla settlement edits alone: the records, no location of ours
        records(st, out, regs, ids, loc, (), (), vedits)
        if not spec.get("traffic_rules"):
            index(out, spec, index_from, add_row=False)
            return
    if regs:
        records(st, out, regs, ids, loc, sets, chaos, vedits)
        names = {loc[sp["name"]]: (sp.get("names") or sp["label"]) for g in regs for sp in [g["region"]] + provinces_of(g)}
        if sets:
            names.update(settlement_place.labels(sets))
        strings(st, out, names)
        if sets:
            settlement_place.write_tasks(st, out, sets, regs)
    location(st, out, spec, regs, ids)
    if sets:
        settlement_place.check_written(out, sets, chaos, spec["location"])
    index(out, spec, index_from)


def main(argv):
    if argv[:1] == ["music"]:
        print(chr(10).join(music_ids(store())))
    elif len(argv) >= 3 and argv[0] == "build":
        fi = argv[argv.index("--index-from") + 1] if "--index-from" in argv else None
        build(argv[1], argv[2], fi)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
