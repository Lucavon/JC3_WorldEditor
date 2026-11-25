"""B1: decode the vanilla bridge locations extracted by b1_extract.py and match them against the live road/rail graphs.

Usage (from workspace/, after `python tools/re/b1_extract.py`):
  python tools/re/b1_analyze.py            -> build/b1/bridges.json, build/b1/bridges.csv, build/b1/events/<loc>.txt

Per location: class counts, the CBridgeEnds (transform, model, skeleton, junction_info, _physics_file/_physics_index,
bone count of _baked_skinning), span (distance between the two ends), CHavokDestructionObjects (models via
model_filename = hashlittle(.lod), destc via 9371EA89 = hashlittle(.destc), health, chaos), CConstraints (breakable
thresholds), CAIRoadObstacle (type/radius/position), the persist graph script, MDIC/.pfs/.junction_physicsc presence,
the event wiring between them (send/receive slots traced in CHavokDestructionObject/CEventRepeater/CAIRoadObstacle
SetProperties), and the road-graph / rail-graph edges whose curve passes both bridge ends.
"""
import collections
import csv
import json
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "adf"))
from asset_catalog import hashlittle  # noqa: E402
import rtpc  # noqa: E402

WS = os.path.join(HERE, "..", "..")
B1 = os.path.join(WS, "build", "b1")
H = lambda s: hashlittle(s.encode())  # noqa: E731
CLASS, NAME, WORLD, OID = H("_class"), H("name"), H("world"), 0xCFFF8405
MODEL_FILENAME, DESTC = 0xDC519646, 0x9371EA89

# event slots by class: (hash -> (slot name, 'send' | 'recv')). Traced: CHavokDestructionObject::SetProperties 0x140bd62d0
# (FUN_14008b7c0 = receive registration, FUN_140085bb0 = send), CEventRepeater::SetProperties 0x140a6a910,
# CAIRoadObstacle::SetProperties 0x1405d9720. Names from the hash dictionary where known.
SLOTS = {
    "CHavokDestructionObject": {0xF68F92D4: ("showonevent", "recv"), 0xC7CA479B: ("hideonevent", "recv"),
                                0x1B9E22CB: ("1B9E22CB", "recv"), 0x1BE3EDA3: ("1BE3EDA3", "recv"),
                                0xB4ADAA33: ("B4ADAA33", "recv"), 0x3ADC9A11: ("3ADC9A11", "send"),
                                0x0D5A02ED: ("0D5A02ED", "send"), 0x322059BE: ("322059BE", "send"),
                                0xD350B0CA: ("D350B0CA", "send")},
    "CEventRepeater": {0x3CE0F67D: ("in", "recv"), 0x73A1EE77: ("out", "send")},
    "CAIRoadObstacle": {0x1523C5BF: ("enable_on_event", "recv"), 0xAF2C988F: ("disable_on_event", "recv")},
}


def f32(v):
    return struct.unpack("<f", v)[0]


def i32(v):
    return struct.unpack("<i", v)[0]


def mat(v):
    return struct.unpack("<16f", v)


def s(v):
    return v.decode("latin-1") if isinstance(v, bytes) else v


def cls(n):
    c = n.get(CLASS)
    return c.decode() if c else "?"


def events(t, v):
    n = struct.unpack_from("<I", v)[0]
    return ["%08X:%04X" % (a, b & 0xFFFF) for a, b in zip(*[iter(struct.unpack_from("<%dI" % (2 * n), v, 4))] * 2)]


def walk(n, depth=0, parent=None):
    yield n, depth, parent
    for c in n.children:
        yield from walk(c, depth + 1, n)


def lod_names(locdir):
    names = {}
    for line in open(os.path.join(locdir, "members.txt")):
        p = line.rstrip("\n").split("\t")
        if len(p) == 4:
            names[hashlittle(p[3].encode())] = p[3]
    return names


def members(locdir):
    out = collections.defaultdict(list)
    for line in open(os.path.join(locdir, "members.txt")):
        p = line.rstrip("\n").split("\t")
        if len(p) == 4:
            out[p[0]].append((int(p[1]), int(p[2]), p[3]))
    return out


# ---------------------------------------------------------------- graphs
def catmull(points, step=2.0):
    """Evaluate the vanilla road spline (x, y, z, tension) with handles at both ends -> dense polyline."""
    out = []
    for i in range(1, len(points) - 2):
        p0, p1, p2, p3 = points[i - 1], points[i], points[i + 1], points[i + 2]
        t = p1[3] if len(p1) > 3 else 0.5
        seg = math.dist(p1[:3], p2[:3])
        n = max(2, int(seg / step))
        for k in range(n):
            u = k / n
            m1 = [t * (p2[j] - p0[j]) for j in range(3)]
            m2 = [t * (p3[j] - p1[j]) for j in range(3)]
            h00, h10, h01, h11 = 2 * u**3 - 3 * u**2 + 1, u**3 - 2 * u**2 + u, -2 * u**3 + 3 * u**2, u**3 - u**2
            out.append([h00 * p1[j] + h10 * m1[j] + h01 * p2[j] + h11 * m2[j] for j in range(3)])
    out.append(list(points[-2][:3]))
    return out


def load_graph(path):
    import avadf
    from avadf import decode_instance
    from asset_closure import Store
    from location_clone import DB
    where, _, data = Store(DB).read(path)
    tmp = os.path.join(B1, "_" + os.path.basename(path))
    open(tmp, "wb").write(data)
    adf = avadf.load(tmp)
    lib = adf.type_library()
    g, ex = [decode_instance(adf, i, lib) for i in adf.instances][:2]
    edges = []
    for e, (ed, ri) in enumerate(zip(g["Edges"], ex["RoadInfos"])):
        flat = list(ri["SplinePoints"])
        sp = [tuple(flat[i:i + 4]) for i in range(0, len(flat) - 3, 4)]
        edges.append({"edge": e, "id": g["EdgeMap"][e], "nodes": (ed["NodeA"], ed["NodeB"]), "len_m": ed["Length"] / 10.0,
                      "lanes": ri.get("NumLanes", ri.get("LaneCount")), "traverse": ri.get("TraverseType"),
                      "region": g["EdgeRegions"][e], "spline": sp, "where": where,
                      "aabb": (ri["AABBMin"], ri["AABBMax"])})
    return g, edges


def vec(v):
    if isinstance(v, dict):
        return (v["x"], v["y"], v["z"])
    return tuple(v[:3])


def near_edges(edges, a, b, tol=12.0):
    """Edges whose evaluated curve passes within tol (m, horizontal) of both points a and b."""
    out = []
    for e in edges:
        lo, hi = vec(e["aabb"][0]), vec(e["aabb"][1])
        if not all(lo[i] - 60 <= p[i] <= hi[i] + 60 for p in (a, b) for i in (0, 2)):
            continue
        if len(e["spline"]) < 4:
            continue
        poly = catmull(e["spline"])
        da = min(range(len(poly)), key=lambda i: (poly[i][0] - a[0]) ** 2 + (poly[i][2] - a[2]) ** 2)
        db = min(range(len(poly)), key=lambda i: (poly[i][0] - b[0]) ** 2 + (poly[i][2] - b[2]) ** 2)
        ha = math.hypot(poly[da][0] - a[0], poly[da][2] - a[2])
        hb = math.hypot(poly[db][0] - b[0], poly[db][2] - b[2])
        if ha < tol and hb < tol:
            lo_i, hi_i = sorted((da, db))
            mid = poly[(lo_i + hi_i) // 2]
            out.append({"edge": e["edge"], "id": "%016X" % e["id"], "len_m": e["len_m"], "region": e["region"],
                        "traverse": e["traverse"], "lanes": e["lanes"], "dist_end_a": round(ha, 2),
                        "dist_end_b": round(hb, 2), "dy_end_a": round(poly[da][1] - a[1], 2),
                        "dy_end_b": round(poly[db][1] - b[1], 2), "spline_mid_y": round(mid[1], 2),
                        "spline_points": len(e["spline"]), "edge_starts_on_bridge": min(da, db) < 3 or
                        max(da, db) > len(poly) - 4})
    return out


# ---------------------------------------------------------------- analysis
def analyze(meta, road_edges, rail_edges, events_dir):
    d = os.path.join(B1, "loc", meta["dir"])
    f = meta["file"]
    blo_path = os.path.join(d, f.replace("/", "__") + ".blo")
    root = rtpc.parse(open(blo_path, "rb").read())
    names = lod_names(d)
    mem = members(d)
    top = collections.Counter(cls(c) for c in root.children)
    alln = collections.Counter(cls(n) for n, _, _ in walk(root) if n is not root)
    res = {"location": f, "dir": meta["dir"], "source": meta["source"], "enabled": meta["enabled"],
           "pos": [round(float(meta[k]), 1) for k in ("pos_x", "pos_y", "pos_z")],
           "aabb": [[round(float(meta[k]), 1) for k in ("min_x", "min_y", "min_z")],
                    [round(float(meta[k]), 1) for k in ("max_x", "max_y", "max_z")]],
           "index_counts": {k: meta[k] for k in ("idx_bridge_ends", "idx_havok", "idx_chaos", "idx_dyn_rigid")},
           "near_far": [meta["near"], meta["far"]], "top_level": len(root.children),
           "classes_top": dict(top.most_common()), "classes_all": dict(alln.most_common())}
    ends = []
    for n in root.children:
        if cls(n) == "CBridgeEnd":
            m = mat(n.get(WORLD))
            sk = n.get(0xE491C9AB)
            nb = (struct.unpack_from("<I", sk)[0] // 12) if sk else 0
            ends.append({"pos": [round(x, 2) for x in m[12:15]], "yaw_deg": round(math.degrees(math.atan2(m[8], m[10])), 1),
                         "fwd": [round(x, 4) for x in m[8:11]],
                         "objectid": "%08X:%04X" % (struct.unpack("<II", n.get(OID))[0], struct.unpack("<II", n.get(OID))[1] & 0xFFFF),
                         "model": s(n.get(0x0F94740B)), "skeleton": s(n.get(0x26FA86FE)),
                         "junction_info": s(n.get(0x606010FE)), "physics_file": s(n.get(0x450DF3E7)),
                         "physics_index": s(n.get(0x412DC54E)), "bones": nb,
                         "baked_skinning": list(struct.unpack_from("<%df" % (nb * 12), sk, 4)) if sk else []})
    res["bridge_ends"] = ends
    if len(ends) >= 2:
        a, b = ends[0]["pos"], ends[1]["pos"]
        res["span_3d"] = round(math.dist(a, b), 1)
        res["span_h"] = round(math.hypot(a[0] - b[0], a[2] - b[2]), 1)
        res["deck_dy"] = round(b[1] - a[1], 2)
        res["heading_deg"] = round(math.degrees(math.atan2(b[0] - a[0], b[2] - a[2])), 1)
    hdo = []
    chaos = 0
    for n in root.children:
        if cls(n) == "CHavokDestructionObject":
            mf = n.get(MODEL_FILENAME)
            mh = (i32(mf) & 0xFFFFFFFF) if mf else None
            de = n.get(DESTC)
            dh = (i32(de) & 0xFFFFFFFF) if de else None
            c = n.get(0x86536E75)
            chaos += i32(c) if c else 0
            hdo.append({"name": s(n.get(NAME)), "model": names.get(mh, "%08X" % mh if mh else None),
                        "destc": names.get(dh, "%08X" % dh if dh else None),
                        "health": f32(n.get(0x54885263)) if n.get(0x54885263) else None,
                        "chaos": i32(c) if c else None,
                        "is_chaos_object": i32(n.get(0xB4E6CF44)) if n.get(0xB4E6CF44) else None,
                        "pos": [round(x, 1) for x in mat(n.get(WORLD))[12:15]] if n.get(WORLD) else None})
    res["destruction_pieces"] = len(hdo)
    res["destruction_models"] = dict(collections.Counter(h["model"] for h in hdo).most_common())
    res["destruction_destc"] = dict(collections.Counter(h["destc"] for h in hdo).most_common())
    res["destruction_health"] = dict(collections.Counter(h["health"] for h in hdo).most_common())
    res["chaos_sum"] = chaos
    res["pieces"] = hdo
    thr = collections.Counter()
    ctypes = collections.Counter()
    for n, dep, par in walk(root):
        if cls(n) == "CConstraintBreakableDecoratorData":
            v = n.get(0xBFAA26CE)
            thr[f32(v) if v else None] += 1
        if cls(n) == "CConstraint":
            for c in n.children:
                for cc, _, _ in walk(c):
                    if cls(cc).startswith("CConstraint") and cls(cc) != "CConstraintBreakableDecoratorData":
                        ctypes[cls(cc)] += 1
    res["constraints"] = top.get("CConstraint", 0)
    res["constraint_types"] = dict(ctypes)
    res["break_thresholds"] = {str(k): v for k, v in thr.most_common()}
    obst = []
    for n in root.children:
        if cls(n) == "CAIRoadObstacle":
            obst.append({"pos": [round(x, 1) for x in mat(n.get(WORLD))[12:15]], "radius": f32(n.get(0x7C2653B5)),
                         "type": i32(n.get(0xFFA9DF47)), "faction": i32(n.get(0xF0DAEF36)),
                         "enabled_from_start": i32(n.get(0x6A0D2CA3)), "enable_on_event": events(14, n.get(0x1523C5BF))})
    res["road_obstacles"] = obst
    gs = []
    for n in root.children:
        if cls(n) == "CGraphScriptGameObject":
            gs.append({"name": s(n.get(NAME)), "script": s(n.get(0xE1E4AD4A)), "mission": s(n.get(0x7BED73F2)),
                       "slots": {"%08X" % h: events(t, v) for h, t, v in n.props if t == 14}})
    res["graph_scripts"] = gs
    # files
    res["files"] = {"nl.mdic": any(x[2].endswith(".nl.mdic") for x in mem[".nl"]),
                    "fl.mdic": any(x[2].endswith(".fl.mdic") for x in mem.get(".fl", [])),
                    "pfs": any(x[2].endswith(".pfs") for x in mem.get(".fl", [])),
                    "junction_physicsc": [x[1] for x in mem[".nl"] if x[2].endswith(".junction_physicsc")],
                    "destc": sorted(x[2].rsplit("/", 1)[-1] for x in mem[".nl"] if x[2].endswith(".destc")),
                    "landmark": sorted(x[2] for x in mem[".nl"] if "/landmarks/" in x[2] and x[2].endswith(".lod")),
                    "nl_members": len(mem[".nl"]), "fl_members": len(mem.get(".fl", []))}
    # event wiring (tokens used in >= 2 slots)
    tok = collections.defaultdict(list)
    for n, dep, par in walk(root):
        c = cls(n)
        slots = SLOTS.get(c, {})
        for h, t, v in n.props:
            if t == 14:
                for e in events(t, v):
                    nm, role = slots.get(h, (rtpc.names().get(h, "%08X" % h), "?"))
                    tok[e].append((c, s(n.get(NAME)), nm, role))
    with open(os.path.join(events_dir, meta["dir"] + ".txt"), "w") as fo:
        for e, l in sorted(tok.items(), key=lambda kv: -len(kv[1])):
            if len(l) < 2:
                continue
            cnt = collections.Counter(l)
            fo.write(e + "\n" + "".join("   %3d x %s %r .%s (%s)\n" % (k, *x) for x, k in cnt.most_common()))
    # roads
    if len(ends) >= 2:
        res["road_edges"] = near_edges(road_edges, ends[0]["pos"], ends[1]["pos"])
        res["rail_edges"] = near_edges(rail_edges, ends[0]["pos"], ends[1]["pos"])
    return res


def bridge_type(r):
    m = " ".join(r["destruction_models"]) + " " + " ".join(r["files"]["destc"]) + " " + " ".join(e["model"] or "" for e in r["bridge_ends"])
    if "train" in m:
        return "rail viaduct (bridge_tiles_train)"
    if "bridge_tiles_small" in m or "small_skinned_end" in m:
        return "small concrete (bridge_tiles_small)"
    if "bridge_tiles" in m:
        return "concrete (bridge_tiles)"
    if "dlc2" in m or "mech" in m:
        return "DLC2"
    return "other"


def main():
    metas = json.load(open(os.path.join(B1, "locations.json")))
    _, road = load_graph("global/roadgraph.roadgraphc")
    _, rail = load_graph("global/railroadgraph.roadgraphc")
    ev = os.path.join(B1, "events")
    os.makedirs(ev, exist_ok=True)
    out = []
    for m in metas:
        r = analyze(m, road, rail, ev)
        r["type"] = bridge_type(r)
        out.append(r)
        print("%-34s ends %d span %6s h %6s pieces %3d constr %3d obst %d gs %d road %s rail %s" % (
            m["dir"], len(r["bridge_ends"]), r.get("span_3d"), r.get("span_h"), r["destruction_pieces"], r["constraints"],
            len(r["road_obstacles"]), len(r["graph_scripts"]), [e["edge"] for e in r.get("road_edges", [])],
            [e["edge"] for e in r.get("rail_edges", [])]))
    json.dump(out, open(os.path.join(B1, "bridges.json"), "w"), indent=1)
    cols = ["dir", "location", "source", "enabled", "type", "span_3d", "span_h", "deck_dy", "heading_deg", "pos",
            "destruction_pieces", "constraints", "chaos_sum", "road", "rail", "obstacle", "persist", "end_model", "jp_bytes"]
    with open(os.path.join(B1, "bridges.csv"), "w", newline="") as fo:
        w = csv.writer(fo)
        w.writerow(cols)
        for r in out:
            w.writerow([r["dir"], r["location"], r["source"], r["enabled"], r["type"], r.get("span_3d"), r.get("span_h"),
                        r.get("deck_dy"), r.get("heading_deg"), " ".join(map(str, r["pos"])), r["destruction_pieces"],
                        r["constraints"], r["chaos_sum"], " ".join(str(e["edge"]) for e in r.get("road_edges", [])),
                        " ".join(str(e["edge"]) for e in r.get("rail_edges", [])),
                        ";".join("t%d r%g" % (o["type"], o["radius"]) for o in r["road_obstacles"]),
                        ";".join(g["script"] for g in r["graph_scripts"]),
                        ";".join(sorted({(e["model"] or "").rsplit("/", 1)[-1] for e in r["bridge_ends"]})),
                        " ".join(map(str, r["files"]["junction_physicsc"]))])


if __name__ == "__main__":
    main()
