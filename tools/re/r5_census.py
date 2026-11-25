"""R5: census of the vanilla world (offline). Regenerates everything under build/r5_census/.

Usage (from workspace/, needs build/assets.db from asset_catalog.py + asset_bundles.py):
  python tools/re/r5_census.py all            locations -> content -> terrain -> report
  python tools/re/r5_census.py locations      live location index (world.bin + DLC *_world.bin) -> locations.csv
  python tools/re/r5_census.py content [-j N] per location: bundle sizes, MDIC, .blo objects, .pfic/.pfs, .vegc  (resumable, cache content.pkl)
  python tools/re/r5_census.py terrain        terrain patch files: sizes per LOD, vegetation instances per layer/tile, far-forest blocks
  python tools/re/r5_census.py report         aggregate: summary.json, regions_4096.csv, grid512.csv, classes.csv, ...

Method (docs/research/R5.md): every file is read from the LIVE archive (lowest mount priority in assets.db, i.e. patch/DLC over base),
bundle members via bentry offsets and r5_bundle.Bundle (inflates only the AAF blocks that hold the member).
"""
import collections
import csv
import json
import multiprocessing as mp
import os
import pickle
import struct
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "adf"))
from asset_catalog import hashlittle  # noqa: E402
import propfile  # noqa: E402
import rtpc  # noqa: E402
from r5_bundle import Bundle  # noqa: E402

WS = os.path.join(HERE, "..", "..")
DB = os.path.join(WS, "build", "assets.db")
OUT = os.path.join(WS, "build", "r5_census")
DLCS = ["bavarium_sea_heist", "mech_land_assault", "skin_flame", "sky_fortress", "v0300_preorder", "v0604_preorder",
        "v0805_sportmech", "v1401_preorder", "w142_preorder", "w163_preorder", "w901_scorpiongun"]
HS = lambda s: "%08X" % hashlittle(s.encode())
K = {n: HS(n) for n in ("file", "extensions", "location_type", "near_load_distance", "far_load_distance", "world_pos", "mission",
                        "dependency", "enabled", "num_dynamic_rigid_objects", "num_havok_destruction_objects", "num_landmarks",
                        "num_large_dynamic_rigid_objects", "num_large_havok_destruction_objects", "num_chaos_objects",
                        "num_bridge_ends", "sync_near_and_far_loading")}
K["aabb_max"], K["aabb_min"] = "B37D021F", "ABFB1DC7"
CLASS_H, OBJID_H, WORLD_H, FILENAME_H, NAME_H = (hashlittle(b"_class"), 0xCFFF8405, hashlittle(b"world"), 0x32B409E0, hashlittle(b"name"))
SPLINE_H = hashlittle(b"spline")
ROAD_TYPE_H = hashlittle(b"road_type")
MAPSIZE = 32768.0


def live_map(con):
    return {h: (a, o, s) for h, a, o, s in con.execute(
        """SELECT e.hash, e.archive, e.offset, e.size FROM entry e
           JOIN (SELECT hash, MIN(prio) p FROM entry GROUP BY hash) w ON e.hash = w.hash AND e.prio = w.p""")}


def read_live(top, handles, path):
    h = hashlittle(path.encode("latin-1"))
    if h not in top:
        return None
    a, o, s = top[h]
    b = Bundle(handles, a, o, s)
    return b.read(0, b.total)


def cell(x, size):
    return int(min(max((x + 16384.0) // size, 0), 32768 // size - 1))


# ------------------------------------------------------------------ locations
def stage_locations():
    import sqlite3
    os.makedirs(OUT, exist_ok=True)
    con = sqlite3.connect(DB)
    top, handles = live_map(con), {}
    sources = [("base", "locations/world.bin")] + [(d, f"dlc/{d}/{d}_world.bin") for d in DLCS]
    rows, seen = [], {}
    for src, path in sources:
        d = read_live(top, handles, path)
        if d is None or len(d) < 2:
            print(f"{src}: {path} {'missing' if d is None else 'empty (%d B)' % len(d)}")
            continue
        r = propfile.Reader(d)
        root = r.node()
        assert r.o == len(d)
        for key, c in root["children"].items():
            v = {n: c["values"].get(h, (0, None))[1] for n, h in K.items()}
            f = v["file"]
            mn, mx = v["aabb_min"] or [0, 0, 0], v["aabb_max"] or [0, 0, 0]
            glob = mn[0] > mx[0]     # global locations store an inverted +-1e8 box
            wp = v["world_pos"] or [0, 0, 0]
            exts = (v["extensions"] or "").split()
            rows.append({
                "idx": len(rows), "key": key, "source": src, "file": f, "exts": " ".join(exts), "type": v["location_type"],
                "mission": v["mission"], "dependency": v["dependency"], "enabled": v["enabled"],
                "near": v["near_load_distance"], "far": v["far_load_distance"], "sync": v["sync_near_and_far_loading"],
                "min_x": "" if glob else mn[0], "min_y": "" if glob else mn[1], "min_z": "" if glob else mn[2],
                "max_x": "" if glob else mx[0], "max_y": "" if glob else mx[1], "max_z": "" if glob else mx[2],
                "pos_x": wp[0], "pos_y": wp[1], "pos_z": wp[2], "global": int(glob),
                "idx_dyn_rigid": v["num_dynamic_rigid_objects"], "idx_havok": v["num_havok_destruction_objects"],
                "idx_landmarks": v["num_landmarks"], "idx_large_rigid": v["num_large_dynamic_rigid_objects"],
                "idx_large_havok": v["num_large_havok_destruction_objects"], "idx_chaos": v["num_chaos_objects"],
                "idx_bridge_ends": v["num_bridge_ends"]})
            if key in seen:
                print("duplicate key", key, f, "also", seen[key])
            seen[key] = f
            if hashlittle(f.encode()) != int(key, 16):
                print("key != hashlittle(file):", key, f)
        print(f"{src}: {len(root['children'])} locations")
    write_csv(os.path.join(OUT, "locations.csv"), rows)
    print(len(rows), "locations ->", os.path.join(OUT, "locations.csv"))


def write_csv(path, rows, cols=None):
    cols = cols or list(rows[0].keys())
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([r.get(c, "") if isinstance(r, dict) else r[i] for i, c in enumerate(cols)])


def read_csv(path):
    out = []
    for r in csv.DictReader(open(path)):
        for k, v in list(r.items()):
            if v == "":
                r[k] = None
            else:
                try:
                    r[k] = int(v)
                except ValueError:
                    try:
                        r[k] = float(v)
                    except ValueError:
                        pass
        out.append(r)
    return out


# ------------------------------------------------------------------ content (per location)
G = {}


def init_worker(top):
    G["top"], G["h"] = top, {}


def mdic_info(d):
    """MDIC (location_clone.mdic_parse): header 'MDI\\0', ver, models, instances, string bytes, ?, 2 x 0; names; per-instance arrays
    mats(16 f32), idx(u16), flags(u16), vec(3 f32), val(f32), box(6 f32)."""
    if d[:4] != b"MDI\0":
        return None
    ver, nm, ni, sb = struct.unpack_from("<4I", d, 4)
    names = [n.decode("latin-1") for n in d[32:32 + sb].split(b"\0")[:nm]]
    p = 32 + sb
    mats = np.frombuffer(d, "<f4", ni * 16, p).reshape(ni, 4, 4)
    p += ni * 64
    idx = np.frombuffer(d, "<u2", ni, p)
    return {"names": names, "n": ni, "pos": mats[:, 3, :3].copy(), "idx": idx.copy(), "ver": ver}


def blo_info(d):
    root = rtpc.parse(d)
    allc = collections.Counter()
    objs = []         # top-level: (class, child index, oidA, oidB, x, y, z, filename hash)
    roads = []        # (road_type, length m, x, y, z, ncp)
    keys = []
    for n, dep in rtpc.walk(root):
        allc[(n.get(CLASS_H) or b"?").decode("latin-1")] += 1
        o = n.get(OBJID_H)
        if o and len(o) == 8:
            a, b = struct.unpack("<II", o)
            keys.append((a << 16) | (b & 0xFFFF))
        elif dep > 0:
            keys.append(0)
    for i, c in enumerate(root.children):
        cls = (c.get(CLASS_H) or b"?").decode("latin-1")
        oid = c.get(OBJID_H)
        a, b = struct.unpack("<II", oid) if oid and len(oid) == 8 else (0, 0)
        w = c.get(WORLD_H)
        x = y = z = float("nan")      # no `world` matrix = logic object without a position
        if w:
            x, y, z = struct.unpack_from("<3f", w, 48)
        fn = c.get(FILENAME_H)
        objs.append((cls, i, a, b, x, y, z, struct.unpack("<i", fn)[0] if fn and len(fn) == 4 else 0))
        if cls == "CRoadObject":
            sp = c.get(SPLINE_H)
            L, ncp = 0.0, 0
            if sp:
                n4 = struct.unpack_from("<I", sp)[0] // 4
                pts = np.frombuffer(sp, "<f4", n4 * 4, 4).reshape(n4, 4)[:, :3]
                ncp = n4
                if n4 > 1:
                    L = float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())
            rt = c.get(ROAD_TYPE_H)
            roads.append((struct.unpack("<i", rt)[0] if rt and len(rt) == 4 else -1, L, x, y, z, ncp))
    return {"classes": dict(allc), "keys": np.array(keys, np.uint64), "objs": objs, "roads": roads, "n_top": len(root.children)}


def pfic_info(d):
    if d[:4] != b"PFI\0":
        return None
    n = struct.unpack_from("<I", d, 12)[0]
    org = np.frombuffer(d, "<f4", 16, 16).reshape(4, 4)[3, :3].copy()
    pos, names, p = [], [], 128
    for _ in range(n):
        h, ln = struct.unpack_from("<II", d, p)
        names.append(d[p + 8:p + 8 + ln].decode("latin-1"))
        m = np.frombuffer(d, "<f4", 16, p + 8 + ln).reshape(4, 4)
        pos.append(m[3, :3] + org)
        p += 8 + ln + 64
    return {"n": n, "pos": np.array(pos, np.float32).reshape(n, 3), "names": names}


def vegc_info(d):
    if len(d) < 12:
        return None
    ver, k, n = struct.unpack_from("<3I", d, 0)
    ok = len(d) == 12 + 20 * n
    if not ok:
        return {"n": n, "ok": False, "bytes": len(d)}
    a = np.frombuffer(d, np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("h", "<u4"), ("r", "<u4")]), n, 12)
    return {"n": n, "ok": True, "bytes": len(d), "pos": np.stack([a["x"], a["y"], a["z"]], 1).copy(), "hash": a["h"].copy()}


def work(arg):
    loc, rows_by_ext = arg
    top, handles = G["top"], G["h"]
    f = loc["file"]
    res = {"idx": loc["idx"], "file": f, "bundles": {}, "err": []}
    for ext in loc["exts"].split():
        h = hashlittle((f + ext).encode())
        if h not in top:
            res["bundles"][ext] = None
            continue
        a, o, s = top[h]
        try:
            b = Bundle(handles, a, o, s)
        except Exception as e:           # noqa: BLE001
            res["err"].append(f"{ext}: {e}")
            continue
        info = {"archive": a, "comp": s, "total": b.total, "aaf": b.aaf, "blocks": getattr(b, "count", 1)}
        members = {n: (off, sz) for n, off, sz in rows_by_ext.get(ext, []) if off != 0}
        refs = [n for n, off, sz in rows_by_ext.get(ext, []) if off == 0]
        cat = collections.Counter()
        catb = collections.Counter()
        lods = set()
        for n, (off, sz) in members.items():
            e = n.rsplit(".", 1)[-1]
            cat[e] += 1
            catb[e] += sz
            if e == "lod":
                lods.add(n)
        info["members"] = len(members)
        info["refs"] = len(refs)
        info["cat_n"], info["cat_bytes"] = dict(cat), dict(catb)
        info["lods_embedded"] = sorted(lods)
        info["lods_ref"] = sorted(n for n in refs if n.endswith(".lod"))
        try:
            if ext == ".bl":
                d = b.read(0, b.total)
                if d[:4] == b"RTPC":
                    res["blo_bl"] = blo_info(d)
                    info["blo_bytes"] = len(d)
            for suffix, key in ((".blo", "blo"), (".nl.mdic", "mdic_nl"), (".fl.mdic", "mdic_fl"), (".pfic", "pfic"),
                                (".pfs", "pfs"), (".vegc", "vegc")):
                m = members.get(f + suffix)
                if not m:
                    continue
                info[key + "_bytes"] = m[1]
                if key == "pfs":
                    continue
                d = b.read(*m)
                if key == "blo":
                    res["blo"] = blo_info(d)
                elif key.startswith("mdic"):
                    res[key] = mdic_info(d)
                elif key == "pfic":
                    res[key] = pfic_info(d)
                else:
                    res[key] = vegc_info(d)
        except Exception as e:           # noqa: BLE001
            res["err"].append(f"{ext}: {type(e).__name__} {e}")
        res["bundles"][ext] = info
    return res


def stage_content(jobs):
    import sqlite3
    locs = read_csv(os.path.join(OUT, "locations.csv"))
    con = sqlite3.connect(DB)
    top = live_map(con)
    cache_path = os.path.join(OUT, "content.pkl")
    cache = pickle.load(open(cache_path, "rb")) if os.path.exists(cache_path) else {}
    todo = [l for l in locs if l["idx"] not in cache]
    print(f"{len(cache)} cached, {len(todo)} to do")
    if not todo:
        return
    need = {}
    for l in todo:
        for ext in l["exts"].split():
            need[hashlittle((l["file"] + ext).encode())] = (l["idx"], ext)
    rows = collections.defaultdict(lambda: collections.defaultdict(list))
    for bundle, name, off, size in con.execute("SELECT bundle, name, offset, size FROM bentry"):
        k = need.get(bundle)
        if k:
            rows[k[0]][k[1]].append((name, off, size))
    args = [(l, dict(rows[l["idx"]])) for l in todo]
    t0 = time.time()
    with mp.Pool(jobs, initializer=init_worker, initargs=(top,)) as pool:
        for n, r in enumerate(pool.imap_unordered(work, args, chunksize=4), 1):
            cache[r["idx"]] = r
            if n % 100 == 0:
                print(f"  {n}/{len(todo)}  {time.time() - t0:.0f}s", flush=True)
            if n % 500 == 0:
                pickle.dump(cache, open(cache_path, "wb"))
    pickle.dump(cache, open(cache_path, "wb"))
    errs = [(r["file"], e) for r in cache.values() for e in r["err"]]
    print(f"done in {time.time() - t0:.0f}s, {len(errs)} errors")
    for e in errs[:20]:
        print("  ", e)


# ------------------------------------------------------------------ dedupe (shared assets embedded in many bundles)
def stage_dedupe():
    import sqlite3
    locs = read_csv(os.path.join(OUT, "locations.csv"))
    con = sqlite3.connect(DB)
    kind = {}
    for l in locs:
        for ext in l["exts"].split():
            kind[hashlittle((l["file"] + ext).encode())] = ext
    seen, out = {}, {e: collections.Counter() for e in (".nl", ".fl", ".bl")}
    for bundle, name, off, size, sha in con.execute("SELECT bundle, name, offset, size, sha1 FROM bentry"):
        ext = kind.get(bundle)
        if ext is None or off == 0:
            continue
        e = name.rsplit(".", 1)[-1]
        o = out[ext]
        o["copies_n"] += 1
        o["copies_bytes"] += size
        o["copies_n_" + e] += 1
        o["copies_bytes_" + e] += size
        if sha not in seen:
            seen[sha] = 1
            o["unique_n"] += 1
            o["unique_bytes"] += size
            o["unique_n_" + e] += 1
            o["unique_bytes_" + e] += size
    res = {e: dict(v) for e, v in out.items()}
    json.dump(res, open(os.path.join(OUT, "dedupe.json"), "w"), indent=1)
    for e, v in res.items():
        print(e, {k: v[k] for k in ("copies_n", "copies_bytes", "unique_n", "unique_bytes") if k in v})


# ------------------------------------------------------------------ terrain
def stage_terrain():
    import sqlite3
    from avadf import AdfFile, decode_instance
    con = sqlite3.connect(DB)
    top, handles = live_map(con), {}
    names = {h: n for h, n in con.execute("SELECT hash, name FROM name")}
    rows, tiles, forest = [], [], []
    t0 = time.time()
    for lod in (9, 10, 11, 12):
        n = 64 >> (lod - 9)
        for x in range(n):
            for z in range(n):
                path = "terrain/jc3/patches/patch_%02d_%02d_%02d.streampatch" % (lod, x, z)
                h = hashlittle(path.encode())
                if h not in top:
                    continue
                a, o, s = top[h]
                b = Bundle(handles, a, o, s)
                d = b.read(0, b.total)
                adf = AdfFile.from_bytes(d)
                lib = adf.type_library()
                blocks = collections.Counter()
                nveg = ntrees = 0
                for inst in adf.instances:
                    tn = lib[inst.type_hash].name
                    blocks[tn] += 1
                    if tn == "InstanceDataPatch":
                        v = decode_instance(adf, inst, lib)
                        for L in v["InstanceDataLayers"]:
                            cnt = len(L["Instances"])
                            tiles.append({"file_lod": lod, "fx": x, "fz": z, "tile_lod": v["PatchLod"], "tx": v["PatchX"],
                                          "tz": v["PatchZ"], "layer": L["Name"], "n": cnt})
                    elif tn == "ForestMesh":
                        forest.append({"fx": x, "fz": z})
                rows.append({"lod": lod, "x": x, "z": z, "bytes": s, "archive": a, "blocks": dict(blocks),
                             "has_terrain": int(blocks["TerrainPatch"] > 0), "has_physics": int(blocks["PhysicsStreamPatchType"] > 0),
                             "has_forest": int(blocks["ForestMesh"] > 0), "n_instblocks": blocks["InstanceDataPatch"]})
        print(f"LOD {lod}: {sum(1 for r in rows if r['lod'] == lod)} files, {time.time() - t0:.0f}s", flush=True)
    pickle.dump({"files": rows, "tiles": tiles}, open(os.path.join(OUT, "terrain.pkl"), "wb"))
    print(len(rows), "patch files,", len(tiles), "vegetation layer entries")


# ------------------------------------------------------------------ report
def group_of(l):
    f, parts = l["file"], l["file"].split("/")
    if l["exts"].strip() == ".bl" or parts[0] == "global":
        return "global (.bl)"
    pre = "dlc/" + parts[1] + ":" if parts[0] == "dlc" else ""
    rest = parts[2:] if parts[0] == "dlc" else parts
    if rest[:2] == ["locations", "autogenerated"]:
        return pre + "autogenerated (road decoration)"
    if "world_roads" in rest:
        return pre + "world_roads"
    if rest[:2] == ["locations", "world_locations"]:
        return pre + "world_locations (NNxMM grid)"
    if len(rest) > 2 and rest[1].startswith("region_"):
        return pre + rest[2]
    if rest[:2] == ["locations", "rom"]:
        return pre + "rom"
    return pre + "/".join(rest[1:2]) if len(rest) > 1 else pre + f


def region_of(x, z):
    return cell(x, 4096), cell(z, 4096)


def stage_report():
    locs = read_csv(os.path.join(OUT, "locations.csv"))
    cache = pickle.load(open(os.path.join(OUT, "content.pkl"), "rb"))
    summary = {}
    # ---- per-location table
    LC = []
    class_tot = collections.Counter()
    class_loc = collections.defaultdict(collections.Counter)
    obj_rows, oid_seen, oid_dups_loc = [], collections.Counter(), 0
    grid = collections.defaultdict(collections.Counter)       # (cx, cz) 512 m -> counters
    reg = collections.defaultdict(collections.Counter)         # (rx, rz) 4096 m -> counters
    models_all, lods_all = set(), set()
    fn_hashes = collections.Counter()
    for l in locs:
        r = cache.get(l["idx"])
        row = dict(l)
        row.update({"nl_comp": 0, "nl_total": 0, "fl_comp": 0, "fl_total": 0, "bl_comp": 0, "mdic_nl": 0, "mdic_fl": 0,
                    "mdic_models_nl": 0, "mdic_models_fl": 0, "blo_top": 0, "blo_all": 0, "pfic": 0, "pfs_bytes": 0, "vegc": 0,
                    "blo_bytes": 0, "lods": 0, "err": ""})
        if r is None:
            LC.append(row)
            continue
        row["err"] = ";".join(r["err"])
        cx = cz = None
        if l["global"]:
            cx = cz = -1
        else:
            cx, cz = region_of(l["pos_x"], l["pos_z"])
        row["region"] = f"{cx}_{cz}" if cx >= 0 else "global"
        row["group"] = group_of(l)
        lods = set()
        for ext, b in r["bundles"].items():
            if not b:
                continue
            key = {".nl": "nl", ".fl": "fl", ".bl": "bl"}.get(ext)
            if key:
                row[key + "_comp"] = b["comp"]
                if key != "bl":
                    row[key + "_total"] = b["total"]
            row["pfs_bytes"] += b.get("pfs_bytes", 0)
            row["blo_bytes"] += b.get("blo_bytes", 0) or b.get("blo_bytes", 0)
            lods.update(b.get("lods_embedded", []))
            lods.update(b.get("lods_ref", []))
        row["lods"] = len(lods)
        lods_all |= lods
        for k, tag in (("mdic_nl", "nl"), ("mdic_fl", "fl")):
            m = r.get(k)
            if m:
                row[k] = m["n"]
                row["mdic_models_" + tag] = len(m["names"])
                models_all.update(m["names"])
                for p in m["pos"]:
                    grid[(cell(p[0], 512), cell(p[2], 512))][k] += 1
                    reg[region_of(p[0], p[2])][k] += 1
        for k in ("blo", "blo_bl"):
            m = r.get(k)
            if not m:
                continue
            row["blo_top"] += m["n_top"]
            row["blo_all"] += sum(m["classes"].values())
            for c, n in m["classes"].items():
                class_tot[c] += n
                class_loc[c][l["idx"]] += n
            seen_here = collections.Counter()
            for (cls, i, a, b, x, y, z, fh) in m["objs"]:
                obj_rows.append((l["idx"], i, cls, a, b, x, y, z, fh))
                seen_here[(a, b)] += 1
                oid_seen[(a, b)] += 1
                if fh:
                    fn_hashes[fh & 0xFFFFFFFF] += 1
                if cls in ("CRigidObject", "CHavokDestructionObject", "CChaosObject") and x == x:
                    grid[(cell(x, 512), cell(z, 512))]["dyn_rigid"] += 1
                if x != x:
                    reg[(-1, -1)]["blo_nospatial"] += 1
                    continue
                grid[(cell(x, 512), cell(z, 512))]["blo_top"] += 1
                reg[region_of(x, z)]["blo_top"] += 1
                if cls in ("CRoadObject",):
                    reg[region_of(x, z)]["roads"] += 1
            oid_dups_loc += sum(n - 1 for n in seen_here.values() if n > 1)
            for (rt, L, x, y, z, ncp) in m["roads"]:
                if x != x:
                    continue
                reg[region_of(x, z)]["road_km"] += L / 1000.0
                grid[(cell(x, 512), cell(z, 512))]["road_m"] += L
        m = r.get("pfic")
        if m:
            row["pfic"] = m["n"]
            for p in m["pos"]:
                grid[(cell(p[0], 512), cell(p[2], 512))]["pfic"] += 1
                reg[region_of(p[0], p[2])]["pfic"] += 1
        m = r.get("vegc")
        if m and m.get("ok"):
            row["vegc"] = m["n"]
            for p in m["pos"]:
                grid[(cell(p[0], 512), cell(p[2], 512))]["vegc"] += 1
                reg[region_of(p[0], p[2])]["vegc"] += 1
        # location centre cell bookkeeping
        if cx is not None and cx >= 0:
            reg[(cx, cz)]["locations"] += 1
            reg[(cx, cz)]["nl_comp"] += row["nl_comp"]
            reg[(cx, cz)]["fl_comp"] += row["fl_comp"]
            grid[(cell(l["pos_x"], 512), cell(l["pos_z"], 512))]["locations"] += 1
        LC.append(row)
    write_csv(os.path.join(OUT, "locations_full.csv"), LC, list({k: 0 for r in LC for k in r}.keys()))
    # ---- object tables
    objs = np.array([(r[0], r[1], r[3] if False else r[3], r[4]) for r in obj_rows], np.int64) if False else None
    cls_names = sorted({r[2] for r in obj_rows})
    cid = {c: i for i, c in enumerate(cls_names)}
    np.savez_compressed(os.path.join(OUT, "objects.npz"),
                        loc=np.array([r[0] for r in obj_rows], np.int32), index=np.array([r[1] for r in obj_rows], np.int32),
                        cls=np.array([cid[r[2]] for r in obj_rows], np.int16), oid_a=np.array([r[3] for r in obj_rows], np.uint32),
                        oid_b=np.array([r[4] for r in obj_rows], np.uint32),
                        pos=np.array([r[5:8] for r in obj_rows], np.float32), model_hash=np.array([r[8] for r in obj_rows], np.int32),
                        class_names=np.array(cls_names))
    rows = [{"class": c, "count": n, "locations": len(class_loc[c])} for c, n in class_tot.most_common()]
    write_csv(os.path.join(OUT, "classes.csv"), rows)
    top_cls = collections.Counter(r[2] for r in obj_rows)
    write_csv(os.path.join(OUT, "classes_toplevel.csv"), [{"class": c, "count": n} for c, n in top_cls.most_common()])
    # ---- grids
    gcols = ["mdic_nl", "mdic_fl", "pfic", "vegc", "blo_top", "dyn_rigid", "road_m", "locations"]
    grows = [dict(cx=cx, cz=cz, x0=-16384 + 512 * cx, z0=-16384 + 512 * cz, **{c: (round(v[c], 1) if isinstance(v[c], float) else v[c]) for c in gcols})
             for (cx, cz), v in sorted(grid.items())]
    write_csv(os.path.join(OUT, "grid512.csv"), grows)
    # ---- terrain
    T = pickle.load(open(os.path.join(OUT, "terrain.pkl"), "rb")) if os.path.exists(os.path.join(OUT, "terrain.pkl")) else None
    veg_summary = {}
    if T:
        lay = collections.defaultdict(lambda: collections.Counter())
        for t in T["tiles"]:
            size = 128 << (t["tile_lod"] - 7)
            x0, z0 = -16384 + t["tx"] * size, -16384 + t["tz"] * size
            reg[region_of(x0 + size / 2, z0 + size / 2)]["veg_L%d_layer_%d" % (t["tile_lod"], t["layer"])] += t["n"]
            reg[region_of(x0 + size / 2, z0 + size / 2)]["veg_L%d" % t["tile_lod"]] += t["n"]
            lay[(t["tile_lod"], t["layer"])]["n"] += t["n"]
            lay[(t["tile_lod"], t["layer"])]["tiles"] += 1
            lay[(t["tile_lod"], t["layer"])]["nonempty_tiles"] += int(t["n"] > 0)
            if t["tile_lod"] == 7:
                grid_c = (cell(x0, 512), cell(z0, 512))
                grid[grid_c]["veg_L7"] += t["n"]
            elif t["tile_lod"] == 9:
                grid[(cell(x0, 512), cell(z0, 512))]["veg_L9"] += t["n"]
        veg_summary = {f"tile_lod{k[0]}_layer{k[1]}": dict(v) for k, v in sorted(lay.items())}
        files = T["files"]
        fl = collections.defaultdict(lambda: collections.Counter())
        for f in files:
            c = fl[f["lod"]]
            c["files"] += 1
            c["bytes"] += f["bytes"]
            c["with_terrain"] += f["has_terrain"]
            c["with_physics"] += f["has_physics"]
            c["with_forest"] += f["has_forest"]
            c["veg_blocks"] += f["n_instblocks"]
            size = 512 << (f["lod"] - 9)
            r4 = region_of(-16384 + f["x"] * size + size / 2, -16384 + f["z"] * size + size / 2)
            reg[r4]["terrain_bytes"] += f["bytes"]
            reg[r4]["terrain_files"] += 1
            if f["has_terrain"]:
                reg[r4]["terrain_land_patches_L%d" % f["lod"]] += 1
        summary["terrain_files"] = {str(k): dict(v) for k, v in sorted(fl.items())}
        summary["vegetation"] = veg_summary
        gcols += ["veg_L7", "veg_L9"]
        grows = [dict(cx=cx, cz=cz, x0=-16384 + 512 * cx, z0=-16384 + 512 * cz, **{c: (round(v[c], 1) if isinstance(v[c], float) else v[c]) for c in gcols})
                 for (cx, cz), v in sorted(grid.items())]
        write_csv(os.path.join(OUT, "grid512.csv"), grows)
    allk = sorted({k for v in reg.values() for k in v})
    rrows = [dict(rx=rx, rz=rz, x0=-16384 + 4096 * rx, z0=-16384 + 4096 * rz, cell="12_%02d_%02d" % (rx, rz),
                  **{k: (round(v[k], 2) if isinstance(v[k], float) else v[k]) for k in allk}) for (rx, rz), v in sorted(reg.items())]
    write_csv(os.path.join(OUT, "regions_4096.csv"), rrows, ["rx", "rz", "x0", "z0", "cell"] + allk if False else list({k: 0 for r in rrows for k in r}))
    # ---- per group
    grp = collections.defaultdict(collections.Counter)
    for r in LC:
        g = grp[r.get("group", "?")]
        g["locations"] += 1
        g["bytes"] += r["nl_comp"] + r["fl_comp"] + r["bl_comp"]
        for k in ("mdic_nl", "mdic_fl", "blo_top", "pfic", "vegc"):
            g[k] += r[k] or 0
    write_csv(os.path.join(OUT, "groups.csv"), [dict(group=k, **v) for k, v in sorted(grp.items(), key=lambda kv: -kv[1]["bytes"])],
              ["group", "locations", "bytes", "mdic_nl", "mdic_fl", "blo_top", "pfic", "vegc"])
    # ---- stable-id probes: MDIC (model, quantised position) uniqueness; objectid bit layout
    q = collections.Counter()
    nmd = 0
    for l in LC:
        r = cache.get(l["idx"])
        for k in ("mdic_nl", "mdic_fl"):
            m = r and r.get(k)
            if m:
                for mi, p in zip(m["idx"], m["pos"]):
                    q[(m["names"][mi] if mi < len(m["names"]) else "?", round(float(p[0]) * 50), round(float(p[1]) * 50), round(float(p[2]) * 50))] += 1
                    nmd += 1
    objz = np.load(os.path.join(OUT, "objects.npz"))
    summary_ids = {"mdic_instances": nmd, "mdic_distinct_model_pos_2cm": len(q), "mdic_pos_duplicates": nmd - len(q),
                   "oid_b_max": int(objz["oid_b"].max()), "oid_b_fits_u16": bool((objz["oid_b"] < 65536).all()),
                   "oid_a_distinct": int(len(np.unique(objz["oid_a"])))}
    # ---- summary
    def col(name):
        return sum(r.get(name, 0) or 0 for r in LC)
    tot = {k: col(k) for k in ("nl_comp", "nl_total", "fl_comp", "fl_total", "bl_comp", "mdic_nl", "mdic_fl", "blo_top", "blo_all",
                                "pfic", "pfs_bytes", "vegc", "blo_bytes")}
    summary["locations"] = {"total": len(LC), "by_source": dict(collections.Counter(r["source"] for r in LC)),
                            "by_exts": dict(collections.Counter(r["exts"] for r in LC)),
                            "by_type": dict(collections.Counter(r["type"] for r in LC)),
                            "enabled": sum(1 for r in LC if r["enabled"]), "global_(inverted_aabb)": sum(r["global"] for r in LC),
                            "missing_content": sum(1 for r in LC if r["idx"] not in cache),
                            "with_errors": sum(1 for r in LC if r["err"])}
    summary["totals"] = tot
    summary["unique"] = {"mdic_models": len(models_all), "lod_files_in_bundles": len(lods_all),
                         "object_model_hashes": len(fn_hashes), "object_classes": len(class_tot), "objects_toplevel": len(obj_rows)}
    ids = collections.Counter()
    for (a, b), n in oid_seen.items():
        ids["unique" if n == 1 else "shared"] += 1
    summary["object_ids"] = {"distinct_objectid": len(oid_seen), "objects_with_zero_id": oid_seen.get((0, 0), 0),
                             "ids_used_more_than_once_world": sum(1 for k, n in oid_seen.items() if n > 1 and k != (0, 0)),
                             "extra_copies_world": sum(n - 1 for k, n in oid_seen.items() if n > 1 and k != (0, 0)),
                             "duplicate_ids_inside_one_location": oid_dups_loc}
    allkeys = np.concatenate([np.concatenate([m["keys"] for m in (r.get("blo"), r.get("blo_bl")) if m]) for r in cache.values()
                              if r.get("blo") or r.get("blo_bl")])
    uk, cnt = np.unique(allkeys, return_counts=True)
    summary_ids.update({"nodes_all_depths": int(len(allkeys)), "nodes_without_objectid": int((allkeys == 0).sum()),
                        "distinct_keys_all_depths": int(len(uk)), "keys_used_more_than_once": int((cnt > 1).sum() - (1 if uk[0] == 0 else 0))})
    summary["stable_id_probes"] = summary_ids
    summary["groups"] = {k: dict(v) for k, v in sorted(grp.items(), key=lambda kv: -kv[1]["bytes"])}
    summary["classes_top20"] = class_tot.most_common(20)
    big = sorted(LC, key=lambda r: -(r["nl_comp"] + r["fl_comp"] + r["bl_comp"]))[:25]
    summary["largest_by_bytes"] = [{"file": r["file"], "bytes": r["nl_comp"] + r["fl_comp"] + r["bl_comp"], "nl": r["nl_comp"], "fl": r["fl_comp"]} for r in big]
    big = sorted(LC, key=lambda r: -(r["mdic_nl"] + r["mdic_fl"] + r["blo_top"]))[:25]
    summary["largest_by_objects"] = [{"file": r["file"], "mdic": r["mdic_nl"] + r["mdic_fl"], "blo_top": r["blo_top"], "pfic": r["pfic"]} for r in big]
    big = sorted([r for r in LC if r["max_x"] is not None and not r["global"] and r.get("max_x") is not None and r["max_x"] > r["min_x"]],
                 key=lambda r: -((r["max_x"] - r["min_x"]) * (r["max_z"] - r["min_z"])))[:15]
    summary["largest_by_aabb_area"] = [{"file": r["file"], "size_x": round(r["max_x"] - r["min_x"]), "size_z": round(r["max_z"] - r["min_z"]),
                                        "near": r["near"], "far": r["far"]} for r in big]
    nears = np.array([r["near"] for r in LC if r["near"] and not r["global"]])
    fars = np.array([r["far"] for r in LC if r["far"] and not r["global"]])
    if len(nears):
        summary["load_distances"] = {"near_pct_0_50_90_99_100": [round(float(np.percentile(nears, q))) for q in (0, 50, 90, 99, 100)],
                                     "far_pct_0_50_90_99_100": [round(float(np.percentile(fars, q))) for q in (0, 50, 90, 99, 100)],
                                     "far_minus_near_mode": collections.Counter(round(r["far"] - r["near"]) for r in LC if r["far"] and not r["global"]).most_common(3)}
    json.dump(summary, open(os.path.join(OUT, "summary.json"), "w"), indent=1, default=str)
    print(json.dumps(summary, indent=1, default=str)[:6000])


def main(argv):
    cmd = argv[0] if argv else "all"
    jobs = int(argv[argv.index("-j") + 1]) if "-j" in argv else 6
    if cmd in ("all", "locations"):
        stage_locations()
    if cmd in ("all", "content"):
        stage_content(jobs)
    if cmd in ("all", "dedupe"):
        stage_dedupe()
    if cmd in ("all", "terrain"):
        stage_terrain()
    if cmd in ("all", "report"):
        stage_report()


if __name__ == "__main__":
    main(sys.argv[1:])
