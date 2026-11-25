"""R5-R: vanilla CJunctionObject survey (bones, roads, physics variants, road junction cuts).

Usage (from workspace/, needs build/assets.db):
  python tools/re/r5_junctions.py dump            -> every junction of the four world road locations: model, skeleton, info,
                                                     physics file / index, bones (_baked_skinning), world, road links;
                                                     writes build/r5j/junctions.json and the referenced files to build/r5j/files/
  python tools/re/r5_junctions.py roads           -> per junction the road objects whose spline ends are near it (end frame:
                                                     position, tangent, _width_scale, _fade_out_min/max), build/r5j/roads.json
  python tools/re/r5_junctions.py cuts            -> histogram of _fade_out_min/max over all roads and which ones touch a junction
"""
import json
import os
import struct
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rtpc  # noqa: E402
from asset_catalog import hashlittle  # noqa: E402
from asset_closure import Store  # noqa: E402

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
OUT = os.path.join(WS, "build", "r5j")
DB = os.path.join(WS, "build", "assets.db")
ROADS = [f"locations/world_locations/world_roads/{n}.blo" for n in ("region_01_north_roads", "region_01_south_roads",
                                                                      "region_02_roads", "region_03_roads")]


def H(s):
    return hashlittle(s.encode())


K = {k: H(k) for k in ("_class", "name", "world", "spline", "junction_model", "junction_skeleton", "junction_info",
                       "_physics_file", "_physics_index", "_baked_skinning", "road1", "road2", "_fade_out_min", "_fade_out_max",
                       "_width_scale", "size", "visual_type", "road_type", "_banking")}
K["road3"] = 0x3EC515EA
GUIDS = (0x28662C6E, 0xD17C6071)          # unresolved ids on junction-linked roads (R9_roads A24)


def f32s(raw):
    n = struct.unpack_from("<I", raw)[0]
    return np.frombuffer(raw, "<f4", n, 4)


def mat(raw):
    return np.array(struct.unpack("<16f", raw), np.float64).reshape(4, 4)


def s(raw):
    return raw.decode("latin1") if isinstance(raw, bytes) else raw


def nodes(store):
    """[(file, node)] of every child of the four road locations' roots."""
    out = []
    for f in ROADS:
        _, _, d = store.locate(f)
        root = rtpc.parse(d)
        for c in root.children:
            out.append((f, c))
    return out


def junctions(store):
    js = []
    for f, n in nodes(store):
        if n.get(K["_class"]) != b"CJunctionObject":
            continue
        W = mat(n.get(K["world"]))
        sk = f32s(n.get(K["_baked_skinning"])).reshape(-1, 3, 4) if n.get(K["_baked_skinning"]) else np.zeros((0, 3, 4))
        j = {"file": f, "name": s(n.get(K["name"])), "world": W.tolist(), "pos": W[3, :3].tolist(),
             "model": s(n.get(K["junction_model"])), "skeleton": s(n.get(K["junction_skeleton"])),
             "info": s(n.get(K["junction_info"])), "physics_file": s(n.get(K["_physics_file"])),
             "physics_index": s(n.get(K["_physics_index"])), "bones": sk.tolist(),
             "road1": s(n.get(K["road1"])), "road2": s(n.get(K["road2"])), "road3": s(n.get(K["road3"])),
             "props": {"%08X" % k: t for k, t, _ in n.props}}
        js.append(j)
    return js


def cmd_dump(_):
    store = Store(DB)
    js = junctions(store)
    os.makedirs(os.path.join(OUT, "files"), exist_ok=True)
    seen = set()
    for j in js:
        print(f"{j['name']:40s} {os.path.basename(j['model'] or '-'):40s} bones {len(j['bones'])} pos "
              f"({j['pos'][0]:.1f}, {j['pos'][1]:.1f}, {j['pos'][2]:.1f}) phys {os.path.basename(j['physics_file'] or '-')}#{j['physics_index']}")
        for p in (j["model"], j["skeleton"], j["info"], j["physics_file"]):
            if not p or p in seen:
                continue
            seen.add(p)
            cands = [p]
            if p.endswith(".model_xml"):
                cands += [p[:-10] + ext for ext in (".lod", ".modelc", ".xml")]
            if p.endswith(".skeleton"):
                cands += [p[:-9] + ".bsk"]
            for q in cands:
                try:
                    _, _, d = store.locate(q)
                except Exception:
                    d = None
                if d:
                    open(os.path.join(OUT, "files", q.replace("/", "__")), "wb").write(d)
                    print(f"    {q}: {len(d)} B")
    json.dump(js, open(os.path.join(OUT, "junctions.json"), "w"), indent=1)


def road_ends(store):
    """[(file, name, end 0/1, pos, tangent (unit, pointing out of the road), width_scale at that end, fade min, max, size, visual)]"""
    out = []
    for f, n in nodes(store):
        if n.get(K["_class"]) != b"CRoadObject" or not n.get(K["spline"]):
            continue
        W = mat(n.get(K["world"]))
        sp = f32s(n.get(K["spline"])).reshape(-1, 4)
        P = sp[:, :3] @ W[:3, :3] + W[3, :3]
        ws = f32s(n.get(K["_width_scale"])) if n.get(K["_width_scale"]) else None
        fmin = struct.unpack("<f", n.get(K["_fade_out_min"]))[0] if n.get(K["_fade_out_min"]) is not None else None
        fmax = struct.unpack("<f", n.get(K["_fade_out_max"]))[0] if n.get(K["_fade_out_max"]) is not None else None
        size = struct.unpack("<i", n.get(K["size"]))[0] if n.get(K["size"]) is not None else None
        vis = struct.unpack("<i", n.get(K["visual_type"]))[0] if n.get(K["visual_type"]) is not None else None
        rt = struct.unpack("<i", n.get(K["road_type"]))[0] if n.get(K["road_type"]) is not None else None
        g = [s(n.get(h)) if n.get(h) is not None else None for h in GUIDS]
        name = s(n.get(K["name"]))
        # points 1 .. n-2 are on the curve; 0 and n-1 are tangent handles
        a, b = P[1], P[-2]
        ta = P[1] - P[2]
        tb = P[-2] - P[-3]
        for end, p, t, w in ((0, a, ta, ws[0] if ws is not None and len(ws) else None),
                             (1, b, tb, ws[-1] if ws is not None and len(ws) else None)):
            out.append({"file": f, "name": name, "end": end, "pos": p.tolist(), "tan": (t / max(np.linalg.norm(t), 1e-9)).tolist(),
                        "width_scale": None if w is None else float(w), "fade_min": fmin, "fade_max": fmax, "size": size,
                        "visual": vis, "road_type": rt, "npts": len(P), "guids": g, "length_hint": float(np.linalg.norm(np.diff(P[1:-1], axis=0), axis=1).sum())})
    return out


def cmd_roads(argv):
    store = Store(DB)
    js = junctions(store)
    ends = road_ends(store)
    E = np.array([e["pos"] for e in ends])
    res = []
    for j in js:
        p = np.array(j["pos"])
        d = np.linalg.norm(E - p, axis=1)
        near = np.argsort(d)[:8]
        W = np.array(j["world"])
        print(f"== {j['name']} ({os.path.basename(j['model'])}) at ({p[0]:.1f}, {p[1]:.1f}, {p[2]:.1f}) "
              f"x-axis ({W[0, 0]:.2f}, {W[0, 1]:.2f}, {W[0, 2]:.2f}) z-axis ({W[2, 0]:.2f}, {W[2, 1]:.2f}, {W[2, 2]:.2f}); "
              f"links {j['road1']} | {j['road2']} | {j['road3']}")
        lst = []
        for i in near:
            if d[i] > 60:
                break
            e = ends[i]
            loc = (np.array(e["pos"]) - p) @ np.linalg.inv(W[:3, :3])     # junction-local (row vectors)
            tl = np.array(e["tan"]) @ np.linalg.inv(W[:3, :3])
            print(f"   {e['name']:36s} end {e['end']} d {d[i]:5.1f} local ({loc[0]:6.2f}, {loc[1]:5.2f}, {loc[2]:6.2f}) "
                  f"tan ({tl[0]:5.2f}, {tl[1]:5.2f}, {tl[2]:5.2f}) ws {e['width_scale']} fade {e['fade_min']}..{e['fade_max']} "
                  f"size {e['size']} vis {e['visual']} guids {e['guids']}")
            lst.append(dict(e, local=loc.tolist(), tan_local=tl.tolist(), dist=float(d[i])))
        res.append({"junction": j["name"], "ends": lst})
    json.dump(res, open(os.path.join(OUT, "roads.json"), "w"), indent=1)


def cmd_cuts(argv):
    store = Store(DB)
    ends = road_ends(store)
    js = junctions(store)
    J = np.array([j["pos"] for j in js])
    seen = {}
    for e in ends:
        seen.setdefault((e["file"], e["name"]), []).append(e)
    rows = []
    for (f, name), es in seen.items():
        e0 = es[0]
        dj = [float(np.min(np.linalg.norm(J - np.array(e["pos"]), axis=1))) for e in es]
        rows.append((name, e0["fade_min"], e0["fade_max"], dj, e0["length_hint"], e0["size"], e0["road_type"]))
    odd = [r for r in rows if not (r[1] in (None, 0.0) and r[2] in (None, 1.0))]
    print(f"{len(rows)} roads, {len(odd)} with fade_out_min/max != 0 / 1")
    for r in sorted(odd, key=lambda r: min(r[3])):
        print(f"   {r[0]:40s} fade {r[1]:.4f}..{r[2]:.4f} len {r[4]:7.1f} size {r[5]} type {r[6]} junction dist start {r[3][0]:6.1f} end {r[3][1]:6.1f}"
              f"   cut start {r[1] * r[4]:.2f} m, cut end {(1 - r[2]) * r[4]:.2f} m")



def cmd_users(argv):
    """users: every bundle that embeds a .junction_physicsc: classes in its .blo that carry _physics_file (CJunctionObject,
    CBridgeEnd, ...), their models and physics indices -> build/r5j/users.json"""
    import collections
    import sqlite3
    con = sqlite3.connect(DB)
    store = Store(DB)
    rows = list(con.execute("SELECT bundle, name FROM bentry WHERE name LIKE '%.junction_physicsc'"))
    out = []
    cnt = collections.Counter()
    for b, name in rows:
        blo = name[:-len(".junction_physicsc")] + ".blo"
        try:
            _, _, d = store.locate(blo)
        except Exception:
            d = None
        if not d:
            print(f"{name}: no {blo}")
            continue
        root = rtpc.parse(d)
        users = []

        def rec(n):
            pf = n.get(K["_physics_file"])
            if pf is not None:
                users.append({"class": s(n.get(K["_class"])), "model": s(n.get(K["junction_model"]) or n.get(0x0F94740B) or b""),
                              "index": s(n.get(K["_physics_index"])), "file": s(pf),
                              "bones": len(f32s(n.get(K["_baked_skinning"]))) // 12 if n.get(K["_baked_skinning"]) else 0})
            for c in n.children:
                rec(c)
        rec(root)
        for u in users:
            cnt[(u["class"], os.path.basename(u["model"]))] += 1
        out.append({"physics": name, "blo": blo, "users": users})
    for (c, m), k in cnt.most_common():
        print(f"{k:5d} {c:20s} {m}")
    json.dump(out, open(os.path.join(OUT, "users.json"), "w"), indent=1)




def cmd_cutfit(argv):
    """cutfit: for every road end within 3 m of a junction and a trimmed parameter, the straight distance from the junction
    origin to the cut point under two readings of t: arc length (t * L) and spline parameter (segment index = t * (n - 1)
    over the n curve points, linear inside a segment)."""
    store = Store(DB)
    js = junctions(store)
    J = np.array([j["pos"] for j in js])
    rows = []
    for f, n in nodes(store):
        if n.get(K["_class"]) != b"CRoadObject" or not n.get(K["spline"]):
            continue
        fmin = struct.unpack("<f", n.get(K["_fade_out_min"]))[0] if n.get(K["_fade_out_min"]) is not None else 0.0
        fmax = struct.unpack("<f", n.get(K["_fade_out_max"]))[0] if n.get(K["_fade_out_max"]) is not None else 1.0
        if fmin == 0.0 and fmax == 1.0:
            continue
        W = mat(n.get(K["world"]))
        P = (f32s(n.get(K["spline"])).reshape(-1, 4)[:, :3] @ W[:3, :3] + W[3, :3])[1:-1]
        seg = np.linalg.norm(np.diff(P, axis=0), axis=1)
        cum = np.r_[0, np.cumsum(seg)]
        L = cum[-1]

        def at_arc(t):
            return np.array([np.interp(t * L, cum, P[:, k]) for k in range(3)])

        def at_par(t):
            u = t * (len(P) - 1)
            i = min(int(u), len(P) - 2)
            return P[i] + (u - i) * (P[i + 1] - P[i])
        for end, t in ((0, fmin), (1, fmax)):
            if (end == 0 and t == 0.0) or (end == 1 and t == 1.0):
                continue
            e = P[0] if end == 0 else P[-1]
            dj = np.linalg.norm(J - e, axis=1)
            k = int(np.argmin(dj))
            if dj[k] > 3:
                rows.append((s(n.get(K["name"])), end, t, None, None, None, len(P), L))
                continue
            rows.append((s(n.get(K["name"])), end, t, os.path.basename(js[k]["model"]),
                         float(np.linalg.norm(at_arc(t) - J[k])), float(np.linalg.norm(at_par(t) - J[k])), len(P), L))
    print(f"{len(rows)} trimmed road ends")
    for model in sorted(set(r[3] for r in rows if r[3])):
        a = np.array([r[4] for r in rows if r[3] == model])
        p = np.array([r[5] for r in rows if r[3] == model])
        print(f"  {model:34s} n {len(a):3d}  arc reading: {np.round(np.percentile(a, [0, 50, 100]), 2)} m"
              f"   parameter reading: {np.round(np.percentile(p, [0, 50, 100]), 2)} m")
    far = [r for r in rows if r[3] is None]
    print(f"  trimmed ends not at a junction object: {len(far)}: " + ", ".join(f"{r[0]}#{r[1]} t {r[2]:.3f}" for r in far[:20]))




def skeleton(path):
    """hkaSkeleton of a .bsk (Havok 2014 x64): [(name, parent, translation (3,), quaternion xyzw (4,), scale (3,))]."""
    import hkpackfile
    pf = hkpackfile.Packfile(open(path, "rb").read())
    sk = pf.obj("hkaSkeleton")[0]
    par_off, npar, _ = pf.array(sk + 0x18)
    bone_off, nb, _ = pf.array(sk + 0x28)
    pose_off, npose, _ = pf.array(sk + 0x38)
    parents = struct.unpack_from(f"<{npar}h", pf.d, pf.base + par_off)
    out = []
    for i in range(nb):
        nameptr = pf.ptr.get(bone_off + 16 * i)
        name = pf.d[pf.base + nameptr:pf.d.index(b"\0", pf.base + nameptr)].decode() if nameptr is not None else "?"
        t = np.frombuffer(pf.d, "<f4", 12, pf.base + pose_off + 48 * i)
        out.append((name, parents[i], t[0:3].astype(float), t[4:8].astype(float), t[8:11].astype(float)))
    return out


def quat_m(q):
    x, y, z, w = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w)],
                     [2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w)],
                     [2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y)]])   # row-vector convention


def model_bones(path):
    """Bind pose in model space (row-vector 4x4 per bone) from the local reference pose and the parent chain."""
    sk = skeleton(path)
    M = []
    for name, p, t, q, sc in sk:
        L = np.eye(4)
        L[:3, :3] = quat_m(q) * sc[:, None]
        L[3, :3] = t
        M.append(L @ M[p] if p >= 0 else L)
    return sk, M


def cmd_skel(argv):
    for p in argv:
        sk, M = model_bones(p)
        print(f"== {os.path.basename(p)}: {len(sk)} bones")
        for (name, par, t, q, sc), m in zip(sk, M):
            print(f"   {name:16s} parent {par:3d} local t ({t[0]:6.2f}, {t[1]:5.2f}, {t[2]:6.2f}) q ({q[0]:.3f}, {q[1]:.3f}, {q[2]:.3f}, {q[3]:.3f}) "
                  f"model pos ({m[3, 0]:6.2f}, {m[3, 1]:5.2f}, {m[3, 2]:6.2f})")




SKEL_FILES = {}


def cr_dense(Pall, step=0.05):
    """Dense Catmull-Rom samples (tension 0.5) of a spline incl. handles: (points (N, 3), arc length (N,), parameter t (N,))."""
    n = len(Pall) - 2
    pts, par = [], []
    for i in range(n - 1):
        P0, P1, P2, P3 = Pall[i], Pall[i + 1], Pall[i + 2], Pall[i + 3]
        m = max(2, int(np.linalg.norm(P2 - P1) / step))
        t = np.linspace(0, 1, m, endpoint=False)[:, None]
        pts.append(0.5 * ((2 * P1) + (-P0 + P2) * t + (2 * P0 - 5 * P1 + 4 * P2 - P3) * t ** 2 + (-P0 + 3 * P1 - 3 * P2 + P3) * t ** 3))
        par.append((i + t[:, 0]) / (n - 1))
    pts.append(Pall[-2][None])
    par.append(np.array([1.0]))
    P = np.concatenate(pts)
    arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))]
    return P, arc, np.concatenate(par)


def bone_fit(store=None, verbose=True):
    """Per junction and arm: posed bone positions (baked skinning applied to the bind pose, junction-local) against the
    road that ends there: distance of each posed bone to the curve, and arc distance along the road from the junction-end
    point; also the tangent angle (bone chain direction vs road tangent)."""
    store = store or Store(DB)
    js = junctions(store)
    roads = []
    for f, n in nodes(store):
        if n.get(K["_class"]) == b"CRoadObject" and n.get(K["spline"]):
            W = mat(n.get(K["world"]))
            sp = f32s(n.get(K["spline"])).reshape(-1, 4)
            roads.append((s(n.get(K["name"])), sp[:, :3] @ W[:3, :3] + W[3, :3]))
    files = {os.path.basename(p).split("__")[-1][:-4]: os.path.join(OUT, "files", p) for p in os.listdir(os.path.join(OUT, "files")) if p.endswith(".bsk")}
    res = []
    for j in js:
        skn = os.path.basename(j["skeleton"]).replace(".skeleton", "")
        sk, M = model_bones(files[skn])
        B = np.array(j["bones"])
        W = np.array(j["world"])
        Wi = np.linalg.inv(W[:3, :3])
        o = np.array(j["pos"])
        if np.allclose(B[:, :, :3], np.eye(3)[None], atol=1e-6) and np.allclose(B[:, :, 3], 0):
            res.append({"junction": j["name"], "identity": True})
            if verbose:
                print(f"== {j['name']} at {np.round(o, 1)}: all bones identity (unbaked)")
            continue
        posed = np.array([Bk[:, :3] @ m[3, :3] + Bk[:, 3] for Bk, m in zip(B, M)])
        arms = {}
        for i, (name, par, *_), in enumerate(sk):
            if par == 0:
                arms[i] = [i]
            elif par > 0:
                for a, lst in arms.items():
                    if lst[-1] == par:
                        lst.append(i)
        out = {"junction": j["name"], "arms": []}
        for a, chain in arms.items():
            d0 = np.array([M[k][3, :3] for k in chain])
            axis = d0[-1] / np.linalg.norm(d0[-1])
            best = None
            for rn, P in roads:
                for e in (1, -2):
                    if np.linalg.norm(P[e] - o) > 3:
                        continue
                    Q = P if e == 1 else P[::-1]
                    L = (Q - o) @ Wi
                    dl = L[2] - L[1]
                    if dl @ axis / max(np.linalg.norm(dl), 1e-9) > 0.7:
                        best = (rn, Q)
            if best is None:
                out["arms"].append({"arm": sk[a][0], "road": None})
                continue
            rn, Q = best
            C, arc, _ = cr_dense(Q)
            CL = (C - o) @ Wi
            rows = []
            for k, b in zip(chain, posed[chain]):
                dd = np.linalg.norm(CL - b, axis=1)
                i = int(np.argmin(dd))
                rows.append((sk[k][0], float(dd[i]), float(arc[i]), float(np.linalg.norm(b)), float(np.linalg.norm(M[k][3, :3]))))
            out["arms"].append({"arm": sk[a][0], "road": rn, "bones": rows})
            if verbose:
                print(f"   {j['name'][:20]:20s} {sk[a][0]:13s} road {rn:24s} off-curve {np.round([r[1] for r in rows], 2)} "
                      f"arc {np.round([r[2] for r in rows], 2)}")
        res.append(out)
    return res


def cmd_bones(argv):
    res = bone_fit()
    off = [b[1] for r in res for a in r.get("arms", []) if a.get("road") for b in a["bones"]]
    arc = [b[2] - b[4] for r in res for a in r.get("arms", []) if a.get("road") for b in a["bones"]]
    print(f"{len(off)} posed bones on matched roads: off-curve median {np.median(off):.3f} m, p90 {np.percentile(off, 90):.3f}, max {max(off):.3f}; "
          f"arc - bind distance median {np.median(arc):.3f} m, p10..p90 {np.percentile(arc, 10):.3f}..{np.percentile(arc, 90):.3f}")
    json.dump(res, open(os.path.join(OUT, "bone_fit.json"), "w"), indent=1)


if __name__ == "__main__":
    {"dump": cmd_dump, "roads": cmd_roads, "cuts": cmd_cuts, "users": cmd_users, "cutfit": cmd_cutfit,
     "skel": cmd_skel, "bones": cmd_bones}[sys.argv[1]](sys.argv[2:])
