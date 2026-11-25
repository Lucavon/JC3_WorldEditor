"""R5a: junction objects (CJunctionObject) at the T and X nodes of a project's road network (docs/research/R5_junctions.md §3).

A vanilla junction is a flat skinned model (`junction_t_12_12_001`, `junction_t_12_12_sharp_001`, `junction_x_12_12_sharp_001`)
whose skeleton has one chain of six bones per arm (bind positions 4, 8 ... 24 m along the arm). `_baked_skinning` holds one
rigid 3 x 4 matrix per bone (rows [R | t], v' = R v + t, junction-local) that puts bone k on the arm's road curve where the
curve is 4k m (straight line) from the junction origin, turned along the curve (yaw / pitch, no roll); the reference bone stays
identity. The roads under the model are faded out, not cut: `_fade_out_min` / `_fade_out_max` = the road object's uniform
spline parameter where its curve is 24 m from the origin (road mesh alpha 0 beyond it, CRoadMeshManager). Vanilla junctions
have no collision (their `.junction_physicsc` never shipped), so none is written (DECISION, R5 §3 item 5).

r6_build.build_roads calls plan() with the resolved network; the result names the junction objects, the fade values per road
object and the model files the roads bundle embeds (vanilla order: .bsk, textures, .rbm, .lod, then the .blo).

Usage (from workspace/, needs build/assets.db):
  python tools/re/junction_place.py vanilla [--json OUT]    rebuild the 20 baked vanilla junctions from their roads and compare
                                                            (bones, frame, road fade parameters); docs/roads.md "Junction objects"
"""
import json
import os
import struct
import sys
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rtpc  # noqa: E402
from asset_catalog import hashlittle  # noqa: E402

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
H = lambda s: hashlittle(s.encode("latin-1") if isinstance(s, str) else s)

DIR = "models/jc_environments/roads/junctions/"
# model -> (arms, skeleton stem); vanilla pairs (build/r5j/junctions.json). The two T skeletons are the same file (sha1 2c3a5c6e).
MODELS = {"junction_t_12_12_001": (3, "junction_t_12m_12m_001"),
          "junction_t_12_12_sharp_001": (3, "junction_t_12_12_sharp_001"),
          "junction_x_12_12_sharp_001": (4, "junction_x_12_12_sharp_001")}
# auto: the preset's model (settings/road_presets.bin names junction_t_12_12_001 for "Asphalt 2 Lanes"), the only X model for X.
# Eligible roads: size 2 (12 m, 2 lanes) with visual 6 (asphalt 2 lanes): every vanilla junction sits on those; the military
# preset's junction_t_12_12_military_sharp_001 is named by road_presets.bin but ships in no archive.
AUTO = {3: "junction_t_12_12_001", 4: "junction_x_12_12_sharp_001"}
ROAD_SIZE, ROAD_VISUAL = 2, 6
STEP = 4.0                 # m between bones along an arm (skeleton bind pose)
BONES = 6                  # bones per arm chain
CUT = 24.0                 # m: the road fades out where its curve is this far (straight line) from the junction origin
MAX_BEND = 35.0            # deg: largest bone rotation (vanilla max 34, p90 10); beyond it the model tears
ROUTE_TEMPLATE = "locations/world_locations/world_roads/region_01_north_roads.blo"   # its first junction: no road GUID links

CLASS, NAME, NAME_HASH, OID, WORLD = 0x1473B179, 0xD31AB684, 0x7D3A868C, 0xCFFF8405, 0x6CA6D4B9
MODEL, SKELETON, INFO, SKINNING = 0x42C0C3D8, 0x32AD8CC9, 0x606010FE, 0xE491C9AB
PHYSICS_FILE, PHYSICS_INDEX = 0x450DF3E7, 0x412DC54E
ROAD_LINKS = (0x13DCF27C, 0x5391B265, 0x3EC515EA)            # road1 / road2 / road3: editor GUID paths, never read (R5 §1)
FADE_MIN, FADE_MAX = H("_fade_out_min"), H("_fade_out_max")


def model_paths(model):
    """(model_xml, lod, skeleton, junction_info, bsk) of a junction model name."""
    sk = MODELS[model][1]
    return (DIR + model + ".model_xml", DIR + model + ".lod", DIR + sk + ".skeleton", DIR + sk + ".junction_info",
            DIR + sk + ".bsk")


# ---------------------------------------------------------------- skeleton
_skel = {}


def chains(store, model):
    """[(bone indices of the arm's 6 bones, bind direction (unit, junction-local), bind positions (6, 3))] per arm, in
    skeleton order, and the bone count. Bind positions are 4k m along the arm (X skeleton: 4.0045 k, so the bones use
    their own bind distance)."""
    if model not in _skel:
        import hkpackfile
        _, _, data = store.read(model_paths(model)[4])
        assert data, model_paths(model)[4]
        pf = hkpackfile.Packfile(data)
        sk = pf.obj("hkaSkeleton")[0]
        par_off, npar, _ = pf.array(sk + 0x18)
        pose_off, nb, _ = pf.array(sk + 0x38)
        parents = struct.unpack_from("<%dh" % npar, pf.d, pf.base + par_off)
        M = []
        for i in range(nb):
            t = np.frombuffer(pf.d, "<f4", 12, pf.base + pose_off + 48 * i).astype(float)
            x, y, z, w = t[4:8]
            q = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w)],
                          [2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w)],
                          [2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y)]])
            L = np.eye(4)
            L[:3, :3] = q * t[8:11][:, None]
            L[3, :3] = t[0:3]
            M.append(L @ M[parents[i]] if parents[i] >= 0 else L)
        arms = []
        for i in range(nb):
            if parents[i] == 0:
                arms.append([i])
            elif parents[i] > 0:
                next(a for a in arms if a[-1] == parents[i]).append(i)
        out = []
        for a in arms:
            assert len(a) == BONES, (model, a)
            pos = np.array([M[k][3, :3] for k in a])
            assert np.allclose(np.linalg.norm(pos, axis=1), STEP * np.arange(1, BONES + 1), atol=0.01), (model, pos)
            out.append((a, pos[-1] / np.linalg.norm(pos[-1]), pos))
        _skel[model] = (out, nb)
    return _skel[model]


# ---------------------------------------------------------------- curve helpers
def cr_dense(Q, step=0.01):
    """Dense samples of a uniform Catmull-Rom spline (the game's road spline) through Q[1..n-2] with handles Q[0], Q[n-1]:
    (points (N, 3), uniform spline parameter (N,): (segment + local t) / (n - 3), 0 at Q[1], 1 at Q[n-2])."""
    Q = np.asarray(Q, float)
    n = len(Q) - 2
    pts, par = [], []
    for i in range(n - 1):
        P0, P1, P2, P3 = Q[i], Q[i + 1], Q[i + 2], Q[i + 3]
        m = max(2, int(np.ceil(np.linalg.norm(P2 - P1) / step)))
        t = np.arange(m)[:, None] / m
        pts.append(0.5 * ((2 * P1) + (-P0 + P2) * t + (2 * P0 - 5 * P1 + 4 * P2 - P3) * t ** 2 + (-P0 + 3 * P1 - 3 * P2 + P3) * t ** 3))
        par.append((i + t[:, 0]) / (n - 1))
    pts.append(Q[-2][None])
    par.append(np.array([1.0]))
    return np.concatenate(pts), np.concatenate(par)


def at_radius(C, par, o, r):
    """First point of the polyline C (from the junction outward) at straight distance r from o, linearly interpolated:
    (point, unit tangent along C, parameter) or None when C never gets that far."""
    d = np.linalg.norm(C - o, axis=1)
    hit = np.nonzero(d >= r)[0]
    if not len(hit) or hit[0] == 0:
        return None
    i = int(hit[0])
    f = (r - d[i - 1]) / max(d[i] - d[i - 1], 1e-12)
    p = C[i - 1] + f * (C[i] - C[i - 1])
    a, b = C[max(i - 2, 0)], C[min(i + 1, len(C) - 1)]
    tan = (b - a) / np.linalg.norm(b - a)
    return p, tan, float(par[i - 1] + f * (par[i] - par[i - 1]))


def yaw_pitch(d0, t):
    """Rotation (3 x 3, column convention v' = R v) taking the horizontal unit d0 to the unit t with no roll (up stays in the
    vertical plane through t)."""
    up = np.array([0.0, 1.0, 0.0])

    def frame(f):
        s = np.cross(up, f)
        s /= np.linalg.norm(s)
        return np.column_stack([s, np.cross(f, s), f])
    return frame(t) @ frame(d0).T


def angle(R):
    return float(np.degrees(np.arccos(np.clip((np.trace(R) - 1) / 2, -1, 1))))


def bones(arms, W3, o, nb):
    """_baked_skinning of one junction: arms = [(chain bone indices, bind direction, bind positions, arm curve (C, par) from
    the origin outward)] in junction-local terms of the frame W3 (rows = local axes in world) at world origin o. Bone k goes
    where the curve is |bind_k| (4k m) from the origin, turned from the bind direction onto the curve's tangent. Returns
    (palette (nb, 3, 4), [per arm: [(P_k world, tangent world)]], largest bone rotation in degrees) or None if an arm is
    too short."""
    pal = np.zeros((nb, 3, 4))
    pal[:, :, :3] = np.eye(3)
    posed, bend = [], 0.0
    for chain, d0, bind, (C, par) in arms:
        got = []
        for b, v in zip(chain, bind):
            hit = at_radius(C, par, o, float(np.linalg.norm(v)))
            if hit is None:
                return None
            p, tan, _ = hit
            pl, tl = (p - o) @ W3.T, tan @ W3.T
            R = yaw_pitch(d0, tl / np.linalg.norm(tl))
            pal[b, :, :3] = R
            pal[b, :, 3] = pl - R @ v
            bend = max(bend, angle(R))
            got.append((p, tan))
        posed.append(got)
    return pal, posed, bend


def frame_for(dirs, binds):
    """Junction frame for arm directions `dirs` (world, horizontal units, from the origin to each arm's 24 m point) and the
    model's bind directions: the yaw and the arm -> chain assignment with the least squared angular misfit. Returns
    (W3 rows = local X, Y, Z in world, assignment list chain index per arm, worst misfit deg)."""
    import itertools
    phi = np.array([np.arctan2(d[0], d[2]) for d in dirs])
    beta = np.array([np.arctan2(b[0], b[2]) for b in binds])
    best = None
    for perm in itertools.permutations(range(len(binds)), len(dirs)):
        diff = phi - beta[list(perm)]
        th = float(np.arctan2(np.sin(diff).sum(), np.cos(diff).sum()))
        err = (diff - th + np.pi) % (2 * np.pi) - np.pi
        cost = float((err ** 2).sum())
        if best is None or cost < best[0]:
            best = (cost, th, list(perm), float(np.degrees(np.abs(err).max())))
    _, th, perm, worst = best
    c, s = np.cos(th), np.sin(th)
    return np.array([[c, 0.0, -s], [0.0, 1.0, 0.0], [s, 0.0, c]]), perm, worst


# ---------------------------------------------------------------- network -> junctions
def arm_curves(curves, nets, cl, pieces):
    """The arms of one node: [(road index, piece index, 'min' | 'max', C (from the node outward), par)]."""
    out = []
    for i, c in cl["members"]:
        for s, (spl, _idx, ca, cb) in enumerate(pieces[i]):
            if ca == c:
                C, par = cr_dense(spl)
                out.append((i, s, "min", C, par))
            if cb == c:
                C, par = cr_dense(spl)
                out.append((i, s, "max", C[::-1], par[::-1]))
    return out


def requested(curves, nets, key):
    """The `model` of the junction entries that make node `key` ("auto" when none says otherwise; "none" wins)."""
    from r6_track import point_index
    want = set()
    by_name = {cv.get("name"): i for i, cv in enumerate(curves)}
    for i, cv in enumerate(curves):
        for j in cv.get("junctions") or []:
            m = j.get("model", "auto")
            hits = [nets[i]["keys"].get(point_index(cv, j.get("at"), "junction at"))]
            to = j.get("to") or {}
            if to.get("road") in by_name:
                t = by_name[to["road"]]
                hits.append(nets[t]["keys"].get(point_index(curves[t], to.get("point", "start"), "junction target point")))
            if key in hits:
                want.add(m)
    if "none" in want:
        return "none"
    named = sorted(w for w in want if w != "auto")
    return named[0] if named else "auto"


def plan(curves, nets, classes, pieces, rclasses, store):
    """Junction objects of a road network. curves / nets / classes = r6_track.resolve(); pieces[i] = net_segments of curve i;
    rclasses[i] = the road class of curve i (road_class()[0]). Returns {"objects": [{key, model, world (4 x 4), palette, pos,
    roads, arms}], "fades": {(road, piece): {"min" | "max": t}}, "report": [per node of degree 3 / 4: {pos, roads, model, ...,
    "issue"?: (severity, message)}]}."""
    out = {"objects": [], "fades": {}, "report": []}
    for key, cl in sorted(classes.items(), key=lambda kv: repr(kv[0])):
        if cl["ends"] not in (3, 4) or len(cl["members"]) < 2 and cl["ext"] is None:
            continue
        roads = sorted({curves[i].get("name") for i, _ in cl["members"]})
        pos = [float(v) for v in cl["pos"]]
        want = requested(curves, nets, key)
        rep = {"pos": pos, "roads": roads, "ends": cl["ends"], "model": None, "asked": want}
        out["report"].append(rep)
        if want == "none":
            continue

        def skip(msg):
            rep["issue"] = ("warning", where + ": " + msg + ("" if want == "auto" else " (model %s asked for)" % want))
        where = "junction at (%.0f, %.0f) of road%s %s" % (pos[0], pos[2], "s" if len(roads) > 1 else "", ", ".join(roads))
        bad = [curves[i].get("name") for i, _ in cl["members"]
               if (rclasses[i]["size"], rclasses[i]["visual_type"]) != (ROAD_SIZE, ROAD_VISUAL)]
        if want == "auto" and (bad or cl["ext"] is not None):
            continue                     # not a crossing of our two-lane asphalt roads: a plain graph node, as vanilla's 892
        if cl["ext"] is not None:
            skip("it joins a road outside the project, whose mesh cannot be faded: no junction model")
            continue
        model = AUTO[cl["ends"]] if want == "auto" else want
        if model not in MODELS:
            skip("unknown junction model %r (%s): no junction model" % (model, ", ".join(sorted(MODELS))))
            continue
        if MODELS[model][0] != cl["ends"]:
            skip("%s has %d arms, the junction %d: no junction model" % (model, MODELS[model][0], cl["ends"]))
            continue
        if bad:
            rep["issue"] = ("warning", where + ": %s is not a two-lane asphalt road (preset 'Asphalt 2 Lanes'); the model's "
                                               "markings and width may not match" % ", ".join(sorted(set(bad))))
        arms = arm_curves(curves, nets, cl, pieces)
        o = np.asarray(cl["pos"], float)
        far = [at_radius(C, par, o, CUT) for _, _, _, C, par in arms]
        if any(f is None for f in far):
            short = sorted({curves[a[0]].get("name") for a, f in zip(arms, far) if f is None})
            skip("road %s ends or bends back within %g m of the junction (the model's arms are %g m long): no junction "
                 "model" % (", ".join(short), CUT, CUT))
            continue
        dirs = []
        for f in far:
            d = f[0] - o
            d[1] = 0.0
            dirs.append(d / np.linalg.norm(d))
        ch, nb = chains(store, model)
        W3, perm, worst = frame_for(dirs, [c[1] for c in ch])
        res = bones([(*ch[p], (C, par)) for p, (_, _, _, C, par) in zip(perm, arms)], W3, o, nb)
        if res is None or res[2] > MAX_BEND:
            skip("the roads leave the junction too far from the model's arms (largest bend %.0f deg, the model follows up to "
                 "%g deg): no junction model; make the arms straighter for %g m" % (res[2] if res else worst, MAX_BEND, CUT))
            continue
        pal, _, bend = res
        for (i, s, side, _, _), f in zip(arms, far):
            out["fades"].setdefault((i, s), {})[side] = f[2]
        W = np.eye(4)
        W[:3, :3] = W3
        W[3, :3] = o
        obj = {"key": key, "model": model, "world": W, "palette": pal, "pos": pos, "roads": roads,
               "member": min(cl["members"]), "bend": round(bend, 1), "arms": [(i, s, side) for i, s, side, _, _ in arms]}
        out["objects"].append(obj)
        rep.update(model=model, bend=round(bend, 1), misfit=round(worst, 1))
    return out


# ---------------------------------------------------------------- writer
_tpl = []


def template(store):
    """A vanilla CJunctionObject without road links and physics (R5 §3 item 5: no collision resource is requested)."""
    if not _tpl:
        _, _, d = store.read(ROUTE_TEMPLATE)
        root = rtpc.parse(d)
        n = next(c for c in root.children if c.get(CLASS) == b"CJunctionObject" and c.get(ROAD_LINKS[2]) is None)
        n.props = [p for p in n.props if p[0] not in (PHYSICS_FILE, PHYSICS_INDEX) + ROAD_LINKS]
        _tpl.append(n)
    import copy
    return copy.deepcopy(_tpl[0])


def node(store, obj, name, tag, oid):
    """The CJunctionObject RTPC node of a plan() object."""
    n = template(store)
    xml, _lod, skel, info, _bsk = model_paths(obj["model"])
    n.set(NAME, name.encode())
    n.set(NAME_HASH, struct.pack("<i", struct.unpack("<i", struct.pack("<I", H(name)))[0]))
    n.set(OID, oid)
    n.set(WORLD, np.asarray(obj["world"], np.float32).tobytes())
    n.set(MODEL, xml.encode())
    n.set(SKELETON, skel.encode())
    n.set(INFO, info.encode())
    pal = np.asarray(obj["palette"], np.float32).ravel()
    n.set(SKINNING, struct.pack("<I", len(pal)) + pal.tobytes())
    n.name = H("jc3mod node " + tag)
    return n


def bundle_files(store, models):
    """[(path, bytes, where)] the roads bundle carries for these models, vanilla order: skeletons, textures, meshes, .lod.
    where 'top-level' = a reference entry (the archive has the file), else embedded (vanilla embeds the junction markings)."""
    from objects_place import lod_closure
    first, rest, seen = [], [], set()
    for m in sorted(set(models)):
        bsk = model_paths(m)[4]
        if bsk not in seen:
            seen.add(bsk)
            where, _, d = store.read(bsk)
            first.append((bsk, d, "embedded"))
        for path, d, where in lod_closure(store, model_paths(m)[1], None):
            if path not in seen:
                seen.add(path)
                rest.append((path, d, where))
    rank = {"ddsc": 0, "rbm": 1, "lod": 2}
    return first + sorted(rest, key=lambda e: rank[e[0].rsplit(".", 1)[1]])


def set_fades(n, fades):
    """Road object node n: _fade_out_min / _fade_out_max from {"min": t, "max": t} (the other end keeps 0 / 1)."""
    if "min" in fades:
        n.set(FADE_MIN, struct.pack("<f", fades["min"]))
    if "max" in fades:
        n.set(FADE_MAX, struct.pack("<f", fades["max"]))


# ---------------------------------------------------------------- live (RL-9: build/reports/rl9-junction.md §3.3, §5)
def ident(obj, cfgs):
    """(name, tag) of the CJunctionObject that build_roads writes for plan() object `obj` (its objectid = r6_build.oid_bytes(tag));
    cfgs = the spec's roads in the plan's road order. (r6_build.build_roads should call this instead of its own three lines.)"""
    i, c = obj["member"]
    base = cfgs[i].get("name", "jc3mod_road")
    return "%s.junction%d" % (base, c), "%s junction %d" % (cfgs[i].get("tag") or base + " road", c)


def _objects_map():
    ed = os.path.normpath(os.path.join(HERE, "..", "editor"))
    if ed not in sys.path:
        sys.path.append(ed)                                # (after tools/re, as r6_build.road_values does)
    import objects_map
    return objects_map


def oid_of(tag):
    """The objectid48 (12 hex digits, objects.json form) a tag gets: r6_build.oid_bytes as objects_map.oid48 prints it."""
    import r6_build
    return _objects_map().oid48(r6_build.oid_bytes(tag))


def crc(world, palette):
    """The junction CRC of the live contract (both sides, mod/src/features/live_junctions_math.h JunctionCrc): zlib CRC-32 over the 16
    world floats then the palette's 12 floats per bone, as float32."""
    return zlib.crc32(np.ascontiguousarray(world, "<f4").tobytes() + np.ascontiguousarray(palette, "<f4").tobytes()) & 0xFFFFFFFF


def installed(blo):
    """{oid (objects.json form): {"name", "model", "world" (16 float32), "palette" (n x 12 float32), "crc"}} of the CJunctionObjects of
    a roads location's .blo bytes: what the game loads (and what a live re-pose is checked against)."""
    om = _objects_map()
    out = {}
    for n in rtpc.parse(blo).children:
        if n.get(CLASS) != b"CJunctionObject":
            continue
        sk = n.get(SKINNING)
        cnt = struct.unpack_from("<I", sk)[0]
        pal = np.frombuffer(sk, "<f4", cnt, 4).reshape(-1, 12)
        w = np.frombuffer(n.get(WORLD), "<f4", 16)
        out[om.oid_hex(n)] = {
            "name": n.get(NAME).decode("latin-1"), "model": os.path.basename(n.get(MODEL).decode("latin-1")).replace(".model_xml", ""),
            "world": w, "palette": pal, "crc": crc(w, pal)}
    return out


def node_rows(curves, nets, key):
    """The identity of junction node `key` across edits: the (road name, row index) of every junction row whose `at` point is in the
    node. Rows keep their order and partner through inserts (the editor's Junctions.reindex), point indices do not, and neither do the
    object ids (ident(): the member's cut index), so a live edit pairs the installed object with the recomputed one through these."""
    from r6_track import point_index
    out = set()
    for i, cv in enumerate(curves):
        for k, j in enumerate(cv.get("junctions") or []):
            if nets[i]["keys"].get(point_index(cv, j.get("at"), "junction at")) == key:
                out.add((cv.get("name"), k))
    return frozenset(out)


def live_entries(old, new, cfgs, files, only=None, loc_of=None):
    """RL-9: what the game must show at the junction nodes an edit reaches. old / new = (curves, nets, classes, plan) of the binding (the
    installed build's curves) and of the edited curves, `plan` = plan() over the nodes of the roads `only` (r6_build.road_pieces(only=...)
    ["junc"]); cfgs = the spec's roads in plan order; files = {oid: installed() values (+ "loc")} of the installed roads locations;
    loc_of(pos) = the roads location a junction at pos belongs to (Europe's per-cell split), None = no split.

    Returns {"entries": [{"oid", "name", "loc", "model", "show", "world" (16 f32) / "palette" (n x 12 f32) with show, "file_crc"}] (one
    per installed junction at a reached node, wanted state; the caller sends those the game does not hold), "settle": [{"pos": [x, z], "why"}] (junctions
    that cannot follow live: a model that appears, a model change, a node into another cell), "uncut": [(road index, piece, "min" | "max")]
    (the arms of an appearing junction: their pieces keep the installed fade, not the new cut, so no 24 m hole shows until the settle)}."""
    oc, on, ocl, op = old
    nc, nn, ncl, np_ = new
    want = set(range(len(nc))) if only is None else set(only)
    by_rows = {}
    for o in op["objects"]:
        oid = oid_of(ident(o, cfgs)[1])
        rows = node_rows(oc, on, o["key"])
        if oid in files and rows:
            by_rows[rows] = oid
    out = {"entries": [], "settle": [], "uncut": []}
    done = set()
    for o in np_["objects"]:
        rows = node_rows(nc, nn, o["key"])
        where = "junction at (%.0f, %.0f) of %s" % (o["pos"][0], o["pos"][2], ", ".join(o["roads"]))
        at = [round(float(o["pos"][0]), 1), round(float(o["pos"][2]), 1)]
        oid = by_rows.get(rows) if rows else None
        if oid is None:
            out["settle"].append({"pos": at, "why": "%s: its model appears at the next settle" % where})
            out["uncut"] += list(o["arms"])
            continue
        done.add(rows)
        f = files[oid]
        if o["model"] != f["model"]:
            out["settle"].append({"pos": at, "why": "%s: model %s -> %s at the next settle" % (where, f["model"], o["model"])})
            continue
        if loc_of is not None and f.get("loc") and loc_of(o["pos"]) != f["loc"]:
            out["settle"].append({"pos": at, "why": "%s: it moves into another cell's roads location at the next settle" % where})
            continue
        out["entries"].append({"oid": oid, "name": f["name"], "loc": f.get("loc"), "model": o["model"], "show": True,
                               "world": np.asarray(o["world"], "<f4").ravel(), "palette": np.asarray(o["palette"], "<f4").reshape(-1, 12),
                               "file_crc": "%08x" % f["crc"]})
    scope = {node_rows(nc, nn, k) for k, cl in ncl.items() if cl["ends"] in (3, 4) and any(i in want for i, _ in cl["members"])}
    for rows, oid in sorted(by_rows.items(), key=lambda kv: kv[1]):
        if rows in scope and rows not in done:          # the build would drop it (bent past MAX_BEND, an arm under 24 m, model "none")
            f = files[oid]
            out["entries"].append({"oid": oid, "name": f["name"], "loc": f.get("loc"), "model": f["model"], "show": False,
                                   "file_crc": "%08x" % f["crc"]})
    return out


def rlp1_entries(entries, offset=0):
    """The RLP1 "junctions" array of live_entries() entries and its data blobs (palette f32 12 per bone, 16-byte aligned), offsets from
    `offset` (the end of the pieces' data in the same file): (metas, blobs)."""
    metas, blobs = [], []
    for e in entries:
        m = {"oid": e["oid"], "name": e.get("name"), "loc": e.get("loc"), "model": e.get("model"), "show": bool(e["show"]),
             "file_crc": e.get("file_crc")}
        if e["show"]:
            pal = np.ascontiguousarray(e["palette"], "<f4")
            b = pal.tobytes()
            m["world"] = [float(v) for v in np.asarray(e["world"], "<f4").ravel()]
            m["palette"] = {"offset": offset, "n": int(pal.shape[0])}
            blobs.append(b)
            offset += (len(b) + 15) & ~15
        metas.append(m)
    return metas, blobs


# ---------------------------------------------------------------- vanilla check
def vanilla(store):
    """Rebuild every baked vanilla junction from the roads that end at it, in vanilla's own frame and in ours. Per arm:
    posed-bone errors (position m, rotation deg) against vanilla's palette, and the fade parameter of the road end."""
    import r5_junctions as r5
    js = r5.junctions(store)
    roads = []
    for _, n in r5.nodes(store):
        if n.get(r5.K["_class"]) == b"CRoadObject" and n.get(r5.K["spline"]):
            W = r5.mat(n.get(r5.K["world"]))
            sp = r5.f32s(n.get(r5.K["spline"])).reshape(-1, 4)
            fmin = n.get(FADE_MIN)
            fmax = n.get(FADE_MAX)
            roads.append({"name": r5.s(n.get(r5.K["name"])), "Q": sp[:, :3] @ W[:3, :3] + W[3, :3],
                          "fade": (struct.unpack("<f", fmin)[0] if fmin else 0.0, struct.unpack("<f", fmax)[0] if fmax else 1.0)})
    out = []
    for j in js:
        B = np.array(j["bones"])
        model = os.path.basename(j["model"]).replace(".model_xml", "")
        if np.allclose(B[:, :, :3], np.eye(3)[None], atol=1e-6) and np.allclose(B[:, :, 3], 0):
            out.append({"junction": j["name"], "pos": j["pos"], "model": model, "baked": False})
            continue
        W = np.array(j["world"])
        W3, o = W[:3, :3], np.array(j["pos"])
        ch, nb = chains(store, model)
        arms = []
        for rd in roads:
            Q = rd["Q"]
            for e, side in ((1, "min"), (-2, "max")):
                if np.linalg.norm(Q[e] - o) > 3:
                    continue
                C, par = cr_dense(Q if side == "min" else Q, 0.01)
                if side == "max":
                    C, par = C[::-1], par[::-1]
                arms.append({"road": rd["name"], "side": side, "C": C, "par": par,
                             "fade": rd["fade"][0 if side == "min" else 1]})
        far = [at_radius(a["C"], a["par"], o, CUT) for a in arms]
        keep = [(a, f) for a, f in zip(arms, far) if f is not None]
        # vanilla's frame: each arm to the chain whose bind direction (in vanilla's frame) is nearest its 24 m direction
        rows = []
        used = set()
        for a, f in keep:
            dl = (f[0] - o) @ W3.T
            dl[1] = 0
            dl /= np.linalg.norm(dl)
            c = int(np.argmax([dl @ x[1] for x in ch]))
            if c in used or dl @ ch[c][1] < 0.7:
                continue
            used.add(c)
            res = bones([(*ch[c], (a["C"], a["par"]))], W3, o, nb)
            if res is None:
                continue
            pal = res[0]
            errs = []
            for b, bind in zip(ch[c][0], ch[c][2]):
                pv = B[b][:, :3] @ bind + B[b][:, 3]
                pm = pal[b][:, :3] @ bind + pal[b][:, 3]
                errs.append((float(np.linalg.norm(pv - pm)), angle(B[b][:, :3].T @ pal[b][:, :3])))
            Cl = (a["C"] - o) @ W3.T
            off = [float(np.min(np.linalg.norm(Cl - (B[b][:, :3] @ v + B[b][:, 3]), axis=1))) for b, v in zip(ch[c][0], ch[c][2])]
            rows.append({"road": a["road"], "chain": c, "pos_err": [e[0] for e in errs], "rot_err": [e[1] for e in errs],
                         "off_curve": off, "fade": a["fade"], "fade_ours": f[2],
                         "fade_err_m": fade_err(a, o)})
        dirs = []
        for a, f in keep:
            d = f[0] - o
            d[1] = 0
            dirs.append(d / np.linalg.norm(d))
        W3o, _, worst = frame_for(dirs, [x[1] for x in ch]) if len(dirs) == MODELS[model][0] else (None, None, None)
        yaw = None if W3o is None else angle(W3 @ W3o.T)
        out.append({"junction": j["name"], "pos": j["pos"], "model": model, "baked": True, "arms": rows,
                    "frame_yaw_diff": yaw, "frame_misfit": worst})
    return out


def fade_err(a, o):
    """| straight distance from the junction origin of the road's point at its vanilla fade parameter - CUT | (m), or None
    for an untrimmed end."""
    if a["fade"] in (0.0, 1.0):
        return None
    idx = np.argsort(a["par"])
    p = np.array([np.interp(a["fade"], a["par"][idx], a["C"][idx, k]) for k in range(3)])
    return float(abs(np.linalg.norm(p - o) - CUT))


def cmd_vanilla(argv):
    from asset_closure import Store
    store = Store(os.path.join(WS, "build", "assets.db"))
    res = vanilla(store)
    pe = np.array([e for j in res if j["baked"] for a in j["arms"] for e in a["pos_err"]])
    re_ = np.array([e for j in res if j["baked"] for a in j["arms"] for e in a["rot_err"]])
    clean = [a for j in res if j["baked"] for a in j["arms"] if max(a["off_curve"]) < 0.03]
    pc = np.array([e for a in clean for e in a["pos_err"]])
    fe = np.array([a["fade_err_m"] for j in res if j["baked"] for a in j["arms"] if a["fade_err_m"] is not None])
    print("%d junctions (%d baked), %d arms" % (len(res), sum(j["baked"] for j in res), sum(len(j.get("arms", [])) for j in res)))
    print("posed bones vs vanilla: position median %.3f p90 %.3f max %.3f m; rotation median %.2f p90 %.2f max %.2f deg" % (
        np.median(pe), np.percentile(pe, 90), pe.max(), np.median(re_), np.percentile(re_, 90), re_.max()))
    print("arms whose vanilla bones still lie on today's road (< 3 cm): %d, position median %.3f p90 %.3f max %.3f m" % (
        len(clean), np.median(pc), np.percentile(pc, 90), pc.max()))
    print("vanilla fade parameter -> straight distance from the origin: %d ends, |d - 24| median %.3f max %.3f m" % (
        len(fe), np.median(fe), fe.max()))
    yaws = [j["frame_yaw_diff"] for j in res if j.get("frame_yaw_diff") is not None]
    print("our frame vs vanilla's: yaw difference median %.1f max %.1f deg" % (np.median(yaws), max(yaws)))
    if "--json" in argv:
        json.dump(res, open(argv[argv.index("--json") + 1], "w"), indent=1)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("vanilla",):
        sys.exit(__doc__)
    {"vanilla": cmd_vanilla}[sys.argv[1]](sys.argv[2:])
