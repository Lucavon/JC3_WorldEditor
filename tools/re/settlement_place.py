"""Settlements, chaos objects and liberation (G4a-c; docs/research/G4_settlements.md §2, docs/revolution.md, handbook 13).

Called by region_place.py (the regions step) with the settlement specs of the region spec:
  "settlements": [{"name", "label", "id_tag", "type" 0-26, "invisible", "counted" (default true), "border": [[x, z], ...] (closed loop
                   without the repeat, >= 4 points, <= 256 m apart), "music_track" | "combat_music_track" | "heat_music_track",
                   "despawn_military_on_liberation" (default 1), "on_complete_reset_heat" (default 0)}],
  "chaos": [rows of objects_place's <name>_chaos.json sidecar: id, record_id, pos, type, name, string_id, amount, required, lights]
and writes, next to the regions' own output:
  SettlementInfo / ChaosInfo records (appended to global/revolution.revolutionc by region_place.records via add_records),
  the settlement names (labels()), the CSettlement objects of the global location (nodes()), restart-point links (prepare) and
  profile/task.onlinec (write_tasks): the tasks the profile stores progress under.
What a settlement does in the game: see the module docs. A settlement with counted false gets no ChaosInfo and no task: it completes
at once when entered (PDA icon, fast travel), and its province stays COMPLETED as every province of this editor (D7).
"""
import copy
import json
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "adf"))
import avadf  # noqa: E402
from avadf import decode_instance, encode_instances  # noqa: E402
from avadf.values import Struct, Array  # noqa: E402
from asset_catalog import hashlittle as H  # noqa: E402
import chaos_types  # noqa: E402
import region_place as rp  # noqa: E402
import rtpc  # noqa: E402

TEMPLATE_BLO = "locations/region_02/fishing_villages/fishing_village_01/fishing_village_01.blo"
TEMPLATE_NAME = b"Vico Gamba"
MAX_CHAOS = 60                      # SSettlementRecord.m_Chaos capacity (revolution builder 0x140df04f0)
TASK_FILE = "profile/task.onlinec"
RESTART_LINK = 0xE4498BBF           # CRestartPoint: the settlement record id as decimal text (types 1 / 2)
TYPES = chaos_types.SETTLEMENT
P = {k: H(k.encode()) for k in ("border", "aabb", "winding", "settlement_type", "invisible", "despawn_military_on_liberation",
                                  "on_complete_reset_heat", "tags")}


# ---------------------------------------------------------------- the engine's border test
def loop_of(border):
    """The border loop (x, z) of a record's Border floats (x, y, z, tension per point; the first 3 points are repeated at the end)."""
    pts = [(border[i], border[i + 2]) for i in range(0, len(border) - 3, 4)]
    return pts[:-3]


def engine_inside(loop, clockwise, center, radius_sq, x, z):
    """Model of the engine's containment test 0x140d278d0 on the polyline of the border points (build/rev_data/inside.py,
    revolution.md §2): within 1.5 x RadiusSq of the Center, then the sign of the cross product at the nearest segment."""
    if (x - center[0]) ** 2 + (z - center[2]) ** 2 > 1.5 * radius_sq:
        return False
    best = None
    n = len(loop)
    for i in range(n):
        (ax, az), (bx, bz) = loop[i], loop[(i + 1) % n]
        dx, dz = bx - ax, bz - az
        t = max(0.0, min(1.0, ((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz or 1e-9)))
        d = (ax + t * dx - x) ** 2 + (az + t * dz - z) ** 2
        if best is None or d < best[0]:
            best = (d, ax, az, bx, bz)
    _, ax, az, bx, bz = best
    c = (bx - ax) * (z - az) - (bz - az) * (x - ax)
    return c > 0 if clockwise else c < 0


def spline_inside(loop, clockwise, center, radius_sq, xs, zs, tension=0.5, per_span=16):
    """The engine's containment test CRevolutionManager::IsInside (0x140d278d0) on the border's cardinal spline, as the game evaluates it
    (2026-11-06; the polyline model engine_inside() above takes the sign at the nearest straight segment, which is wrong in a wedge behind
    every corner, the wider the sparser the points):
      - within 1.5 x RadiusSq of Center (0x1422fe24c = 1.5);
      - CCardinalSpline::GetNearestT (0x140042b90): the nearest control point (1 .. n-2 of the record's n = len(loop) + 3), then a
        bisection on the one span on the side its tangent points to (modelled: the nearest point on the two spans next to it);
      - two samples 10 m of arc before and after that point (GetNextT 0x14003f710, Sample 0x14003e370: Hermite, tangent at point i =
        tension_i * (P[i+1] - P[i-1])), and the sign of the cross product of (after - before) x (p - before), as the polyline model.
    xs, zs: arrays; returns a bool array."""
    import numpy as np
    xs = np.atleast_1d(np.asarray(xs, np.float64))
    zs = np.atleast_1d(np.asarray(zs, np.float64))
    lp = np.asarray(loop, np.float64)
    P = np.vstack([lp, lp[:3]])                                    # the record: the loop + its first 3 points again
    n = len(P)
    spans = np.arange(1, n - 2)                                    # span s runs P[s] -> P[s+1]
    u = np.arange(per_span) / per_span
    h00, h01 = 2 * u ** 3 - 3 * u ** 2 + 1, 3 * u ** 2 - 2 * u ** 3
    h10, h11 = u ** 3 - 2 * u ** 2 + u, u ** 3 - u ** 2
    s = spans[:, None]
    m0 = tension * (P[s + 1] - P[s - 1])
    m1 = tension * (P[s + 2] - P[s])
    S = (P[s] * h00[None, :, None] + P[s + 1] * h01[None, :, None] + m0 * h10[None, :, None] + m1 * h11[None, :, None])
    S = np.vstack([S.reshape(-1, 2), P[n - 2:n - 1]])               # dense curve from P[1] to P[n-2], sample k*per_span = P[k+1]
    seg = np.hypot(*np.diff(S, axis=0).T)
    arc = np.concatenate([[0.0], np.cumsum(seg)])
    near = (xs - center[0]) ** 2 + (zs - center[2]) ** 2 <= 1.5 * radius_sq
    out = np.zeros(xs.shape, bool)
    idx = np.nonzero(near)[0]
    cps = P[1:n - 1]
    for c0 in range(0, len(idx), 2048):
        q = idx[c0:c0 + 2048]
        qx, qz = xs[q], zs[q]
        j = np.argmin((cps[None, :, 0] - qx[:, None]) ** 2 + (cps[None, :, 1] - qz[:, None]) ** 2, axis=1)   # control point 1 + j
        lo = np.clip((j - 1) * per_span, 0, len(S) - 1)
        w = 2 * per_span + 1
        win = np.clip(lo[:, None] + np.arange(w)[None, :], 0, len(S) - 1)
        d = (S[win, 0] - qx[:, None]) ** 2 + (S[win, 1] - qz[:, None]) ** 2
        k = win[np.arange(len(q)), np.argmin(d, axis=1)]
        a = np.clip(np.searchsorted(arc, arc[k] - 10.0, side="left"), 0, len(S) - 1)
        b = np.clip(np.searchsorted(arc, arc[k] + 10.0, side="left"), 0, len(S) - 1)
        A, B = S[a], S[b]
        c = (B[:, 0] - A[:, 0]) * (qz - A[:, 1]) - (B[:, 1] - A[:, 1]) * (qx - A[:, 0])
        out[q] = (c > 0) if clockwise else (c < 0)
    return out


def inside_set(s, x, z):
    return engine_inside(s["_loop"], s["_fields"][1], s["_fields"][2], s["_fields"][3], x, z)


# ---------------------------------------------------------------- specs
def prepare(sets, regs, chaos):
    """Fill the derived fields of the settlement specs (loops, border fields, ids, containing province / region) and mark the
    provinces that get their rebel swaps back and the restart points linked to a settlement. Returns (errors, warnings)."""
    err, warn = [], []
    names = set()
    ps = [(g, p) for g in regs for p in rp.provinces_of(g)]
    for s in sets:
        nm = s["name"]
        if nm in names:
            err.append("settlement name %s used twice" % nm)
        names.add(nm)
        if not isinstance(s.get("type", 0), int) or not 0 <= s.get("type", 0) < len(TYPES):
            err.append("settlement %s: type %r is not 0-%d" % (nm, s.get("type"), len(TYPES) - 1))
        loop = [(float(x), float(z)) for x, z in s["border"]]
        if len(loop) < 4:
            err.append("settlement %s: border needs >= 4 points" % nm)
            continue
        if max(math.dist(loop[i], loop[i - 1]) for i in range(len(loop))) > 256.0 + 1e-6:
            err.append("settlement %s: border points are more than 256 m apart" % nm)
        s["_loop"], s["_fields"] = loop, rp.border_fields(loop)
        tag = s.get("id_tag") or "jc3mod_" + nm.lower()
        a, b = rp.object_id(tag)
        s["_ids"] = (a, b, rp.record_id(a, b))
        s["_loc"] = H((tag + "_name").encode())
        s.setdefault("counted", True)
        cx, _, cz = s["_fields"][2]
        home = next(((g, p) for g, p in ps if engine_inside(p["_loop"], p["_fields"][1], p["_fields"][2], p["_fields"][3], cx, cz)), None)
        if home is None:
            err.append("settlement %s: its centre (%.0f, %.0f) is in none of this project's provinces (it would belong to no province)"
                       % (nm, cx, cz))
        else:
            s["_region"], s["_province"] = home[0]["region"]["name"], home[1]["name"]
            if s["counted"]:
                home[1]["rebel_swaps"] = True
                home[1]["_counted"] = True
    for i, s in enumerate(sets):
        for t in sets[:i]:
            if "_loop" in s and "_loop" in t and rp.overlap(s["_loop"], t["_loop"]):
                err.append("settlements %s and %s overlap (a chaos object belongs to the first one)" % (t["name"], s["name"]))
    per = {}
    for c in chaos:
        owner = next((s for s in sets if "_loop" in s and inside_set(s, c["pos"][0], c["pos"][2])), None)
        c["_settlement"] = owner["name"] if owner else None
        if owner is None:
            warn.append("chaos object %s at (%.0f, %.0f) lies inside no settlement border: it can be destroyed, but counts for none"
                        % (c["asset"].rsplit("/", 1)[-1], c["pos"][0], c["pos"][2]))
            continue
        if not owner["counted"]:
            warn.append("settlement %s is not counted: its chaos object at (%.0f, %.0f) has no record (a destroyed one does nothing "
                        "for the settlement)" % (owner["name"], c["pos"][0], c["pos"][2]))
            continue
        per.setdefault(owner["name"], []).append(c)
    for s in sets:
        cs = per.get(s["name"], [])
        if len(cs) > MAX_CHAOS:
            err.append("settlement %s has %d chaos objects (> %d)" % (s["name"], len(cs), MAX_CHAOS))
        if s["counted"] and not cs:
            warn.append("settlement %s is counted but holds no chaos object: it completes the moment the player enters it" % s["name"])
        elif s["counted"] and not any(c["required"] for c in cs):
            warn.append("settlement %s has no required chaos object: it liberates with the first destroyed one" % s["name"])
        if s["counted"] and s.get("_province"):
            warn.append("province %s holds a counted settlement: it stays DISCOVERED until the settlement is liberated, and rules with "
                        "own_provinces_only (region_status 2) stop there until then" % s["_province"])
    return err, warn


def link_restart_points(sets, regs):
    """Restart points with "settlement": the record id as decimal text under "_settlement_id" (region_place writes E4498BBF).
    Returns (errors, warnings)."""
    err, warn = [], []
    by = {s["name"]: s for s in sets}
    for g in regs:
        for r in g.get("restart_points", []):
            ty, want = int(r.get("type", 6)), r.get("settlement")
            if want:
                if want not in by:
                    err.append("restart point %s: settlement %r does not exist" % (r.get("name"), want))
                elif ty not in (1, 2):
                    err.append("restart point %s: a settlement link needs type 1 (incomplete) or 2 (completed), not %d" % (r.get("name"), ty))
                else:
                    r["_settlement_id"] = str(by[want]["_ids"][2])
            elif ty in (1, 2):
                warn.append("restart point %s: type %d without a settlement link does nothing" % (r.get("name"), ty))
    return err, warn


def labels(sets):
    """{localized hash: the label, or per-language texts when the spec has "names" ({lang: text} or 11 texts; region_place.texts11)}."""
    return {s["_loc"]: (s.get("names") or s["label"]) for s in sets}


# ---------------------------------------------------------------- records
def vanilla_clash(rev, sets):
    """Errors: a settlement centre that a vanilla (earlier) province / region border holds, or a name that exists."""
    err = []
    old = {str(r["Name"]) for r in rev["Settlements"]}
    for s in sets:
        if s["name"] in old:
            err.append("settlement name %s exists in the vanilla records" % s["name"])
        c = s["_fields"][2]
        for kind in ("Regions", "Provinces"):
            for r in rev[kind]:
                if engine_inside(loop_of(list(r["Border"])), r["Clockwise"], list(r["Center"]), r["RadiusSq"], c[0], c[2]):
                    err.append("settlement %s: its centre lies in the vanilla %s %s" % (s["name"], kind[:-1].lower(), r["Name"]))
    return err


def split_clash(errors, own_world):
    """vanilla_clash's errors as (errors, warnings). An own world (JC3_WORLD set by the builder) installs on blank_world, which empties
    vanilla's revolution records, so a vanilla border round a centre is no clash in the game there: a warning. A vanilla name stays an error
    (earth_capitals.py's test builds keep the same rule)."""
    if not own_world:
        return list(errors), []
    hard = [e for e in errors if "exists in the vanilla" in e]
    soft = [e + " (own world: blank_world empties vanilla's records, so this is not a clash in the game)" for e in errors if e not in hard]
    return hard, soft


def add_records(rev, sets, chaos):
    """Append the SettlementInfo (all settlements) and ChaosInfo (the counted settlements' chaos objects) to the decoded revolution."""
    from avadf.values import Str
    set_t, ch_t = rev["Settlements"][0], rev["Chaos"][0]
    for s in sets:
        floats, cw, center, r2 = s["_fields"]
        r = Struct(set_t.type, dict(set_t))
        r.update(ID=s["_ids"][2], Name=Str(s["name"]), LocalizedName=s["_loc"], Type=int(s.get("type", 0)),
                 Invisible=int(bool(s.get("invisible", False))), Center=list(center), Border=Array(set_t["Border"].type, floats),
                 Clockwise=cw, RadiusSq=r2)
        rev["Settlements"].append(r)
    counted = {s["name"] for s in sets if s["counted"]}
    n = 0
    for c in chaos:
        if c.get("_settlement") not in counted:
            continue
        r = Struct(ch_t.type, dict(ch_t))
        lights = (list(c["lights"]) + [0] * 20)[:20]
        r.update(ID=c["record_id"], Name=Str(c["name"]), String_id=H(c["string_id"].encode()) if c["string_id"] else 0xDEADBEEF,
                 Type=int(c["type"]), Required=int(bool(c["required"])), Amount=int(c["amount"]), Position=[float(v) for v in c["pos"]],
                 Light=lights, PoliceStation=0)
        rev["Chaos"].append(r)
        n += 1
    return n


# ---------------------------------------------------------------- objects
def template_node(st):
    import objects_place as op
    from asset_bundles import sarc_entries
    d = st._bundle(op.bundles_with(st, TEMPLATE_BLO)[0])
    for name, o, size in sarc_entries(d):
        if name == TEMPLATE_BLO:
            return next(c for c in rtpc.parse(d[o:o + size]).children if c.get(rp.NAME) == TEMPLATE_NAME)
    raise LookupError(TEMPLATE_BLO)


def nodes(st, sets, music):
    """CSettlement objects (a deep copy of a vanilla civilian settlement, every event list emptied: with nothing wired a settlement
    completes at the last required award, G4-R item 4). Placed at the border's centre, border local to it."""
    tpl = template_node(st)
    out = []
    for s in sets:
        n = copy.deepcopy(tpl)
        n.props = [(h, t, b"\0" * 4 if t == 14 else v) for h, t, v in n.props]
        n.children = []
        n.name = H(("jc3mod node " + s["name"]).encode())
        cx, _, cz = s["_fields"][2]
        local = []
        for x, z in s["_loop"] + s["_loop"][:3]:
            local += [x - cx, 0.0, z - cz, 0.5]
        xs, zs = [p[0] for p in s["_loop"]], [p[1] for p in s["_loop"]]
        n.set(rp.NAME, s["name"].encode())
        n.set(rp.OID, struct.pack("<II", *s["_ids"][:2]))
        n.set(rp.NAME_HASH, rp.i32(H(s["name"].encode())))
        n.set(rp.WORLD, struct.pack("<16f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, cx, 1024.0, cz, 1))
        n.set(P["border"], struct.pack("<I", len(local)) + struct.pack("<%df" % len(local), *local))
        n.set(P["aabb"], struct.pack("<I", 6) + struct.pack("<6f", min(xs), 1024.0 - 64, min(zs), max(xs), 1024.0 + 192, max(zs)))
        n.set(P["winding"], rp.i32(s["_fields"][1]))
        n.set(P["settlement_type"], struct.pack("<i", int(s.get("type", 0))))
        n.set(P["invisible"], struct.pack("<i", int(bool(s.get("invisible", False)))))
        n.set(P["despawn_military_on_liberation"], struct.pack("<i", int(s.get("despawn_military_on_liberation", 1))))
        n.set(P["on_complete_reset_heat"], struct.pack("<i", int(s.get("on_complete_reset_heat", 0))))
        for h, key in zip(rp.MUSIC, ("music_track", "combat_music_track", "heat_music_track")):
            n.set(h, rp.music_id(music, s.get(key)))
        out.append(n)
    return out


# ---------------------------------------------------------------- tasks
def write_tasks(st, out, sets, regs):
    """profile/task.onlinec = the vanilla tasks + one Task per counted settlement (type 2), one per province that holds one (type 4)
    and per region of those (type 5). Without a task the profile stores nothing for the settlement (RegisterTaskAttemptAsync returns
    an error for an unknown name hash) and a loaded save starts it undiscovered; without the province task the province never
    completes. Returns the number of tasks added (0 = nothing written)."""
    counted = [s for s in sets if s["counted"] and s.get("_province")]
    if not counted:
        return 0
    _, _, data = st.read(TASK_FILE)
    tmp = os.path.join(out, "_in_task.onlinec")
    open(tmp, "wb").write(data)
    adf = avadf.load(tmp)
    lib = adf.type_library()
    root = decode_instance(adf, adf.instances[0], lib)
    os.remove(tmp)
    tasks = root["Tasks"]
    tpl = {}
    for t in tasks:
        tpl.setdefault(t["Type"], t)
    have = {t["Name"] for t in tasks}
    want = []
    for s in counted:
        want.append((2, s["name"]))
    for pn in sorted({s["_province"] for s in counted}):
        want.append((4, pn))
    for rn in sorted({s["_region"] for s in counted}):
        want.append((5, rn))
    for ty, nm in want:
        h = H(nm.encode())
        assert h not in have, ("task name hash used already", nm)
        have.add(h)
        t = Struct(tpl[ty].type, dict(tpl[ty]))
        t.update(Name=h)
        tasks.append(t)
    encode_instances(adf, [root], lib)
    dst = os.path.join(out, *TASK_FILE.split("/"))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    adf.save(dst)
    a2 = avadf.load(dst)
    v2 = decode_instance(a2, a2.instances[0], a2.type_library())
    assert [t["Name"] for t in v2["Tasks"][-len(want):]] == [H(nm.encode()) for _, nm in want]
    print(f"{dst}: +{len(want)} tasks ({sum(ty == 2 for ty, _ in want)} settlements)")
    return len(want)


def check_written(out, sets, chaos, location):
    """Read the written files back: every settlement has its record and its CSettlement (same id), every counted chaos object its
    ChaosInfo inside the settlement's border, every counted settlement its task. Raises AssertionError; prints CHECK OK."""
    from asset_bundles import sarc_entries
    a = avadf.load(os.path.join(out, "global", "revolution.revolutionc"))
    rev = decode_instance(a, a.instances[0], a.type_library())
    recs = {int(r["ID"]): r for r in rev["Settlements"]}
    chs = {int(r["ID"]): r for r in rev["Chaos"]}
    d = open(os.path.join(out, location + ".bl"), "rb").read()
    name, o, n = sarc_entries(d)[0]
    objs = {rp.record_id(*struct.unpack("<II", c.get(rp.OID))) for c in rtpc.parse(d[o:o + n]).children if c.get(rp.CLASS) == b"CSettlement"}
    nch = 0
    for s in sets:
        assert s["_ids"][2] in recs and s["_ids"][2] in objs, ("settlement record / object missing", s["name"])
        if s["counted"]:
            for c in [c for c in chaos if c.get("_settlement") == s["name"]]:
                r = chs.get(int(c["record_id"]))
                assert r is not None, ("no ChaosInfo for", c["asset"], c["pos"])
                assert inside_set(s, r["Position"][0], r["Position"][2]), ("ChaosInfo outside its settlement", c["pos"])
                nch += 1
    ids = {t["Name"] for t in decode_task_names(out)} if any(s["counted"] and s.get("_province") for s in sets) else set()
    for s in sets:
        if s["counted"] and s.get("_province"):
            assert H(s["name"].encode()) in ids, ("task missing", s["name"])
    print("check settlements: %d records + objects, %d chaos records, tasks CHECK OK" % (len(sets), nch))


def decode_task_names(out):
    a = avadf.load(os.path.join(out, *TASK_FILE.split("/")))
    return decode_instance(a, a.instances[0], a.type_library())["Tasks"]


def read_sidecar(path):
    """Chaos rows of an objects_place <name>_chaos.json (absent = none)."""
    return json.load(open(path))["chaos"] if path and os.path.exists(path) else []
