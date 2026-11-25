"""VX: vanilla object index for the Godot editor, in 512 m world tiles (draw and hit-test vanilla objects near the view).

Usage (from workspace/):
  python tools/editor/vanilla_index.py tiles [--out DIR] [--force] [--json]   make the index if missing or older than its inputs
                                                                            (~15 s; a no-op when the manifest key matches)
  python tools/editor/vanilla_index.py query X Z [R] [--out DIR] [--json]   indexed objects within R m (default 25) of world X/Z
  python tools/editor/vanilla_index.py find TARGET [--out DIR] [--json]     one object by <loc>:<objectid48> or <loc>:mdicnl|mdicfl:<i>

Inputs (the R5 census, tools/re/r5_census.py): build/r5_census/objects.npz (3.07 M top-level .blo objects: location index,
class, `_object_id` a/b, world position, model filename hash), locations.csv (location index rows), content.pkl (per location
MDIC instances: `.nl.mdic` near details, `.fl.mdic` far shells, position + model). Model names: build/cache/model_catalog.json
(optional; the MDIC names always). Census positions are world space for every location incl. the DLC ones (checked 2026-10-22:
2,982,308 of 2,983,889 positioned objects of non-global locations lie inside their own location's AABB + 50 m; the 1,581
outside are landmarks, bookmarks, road objects and AI helpers). The DLC islands lie inside the 32 km map; only two music
tracks sit outside it (not indexed). Tile coordinates are not clamped all the same.

Output: DIR (default build/cache/vanilla_index/):
  manifest.json  {"format": "jc3-vanilla-index", "version": 1, "key": <sha1 of the inputs + VERSION>, "tile_m": 512,
                  "world_min": -16384, "categories": [{id, label, default}], "classes": [{id, name, category}],
                  "locations": [{file, key, source}] (loc id = list index), "models": {"%08x" hash: .lod path},
                  "tiles": {"<tx>_<tz>": count}, "total": N, "by_category": {cat: N}}
  <tx>_<tz>.bin  one tile, tx = floor((x + 16384) / 512), tz likewise (0..63 today; not clamped). Column-major so a
                 reader slices whole arrays (Godot: PackedByteArray.slice(..).to_float32_array()):
                 header 32 B: b"VXT1", u32 count n, i32 tx, i32 tz, 16 B zero; then the columns, each n entries:
                 x f32, z f32, y f32, cls i32 (manifest classes id), loc i32 (manifest locations id), oid i64 (oid48 for .blo
                 objects = (a << 16) | (b & 0xFFFF); the instance index for statics), model u32 (hashlittle of the .lod path,
                 the .blo `filename` hash), bits i32 (src | flags << 8; src 0 = .blo object, 1 = mdicnl, 2 = mdicfl; flag 1 =
                 near-detail twin: a .nl.mdic instance at the position of a .fl.mdic instance of the same location).
Target strings the editor writes into `edit` entities (docs/modmerge.md "Ids"): `<loc file>:<oid48 as 12 hex>`, statics
`<loc file>:mdicnl:<i>` / `<loc file>:mdicfl:<i>`.

Class filter: only objects worth editing are indexed (CATEGORIES); logic objects (triggers, AI splines, rules, cover points,
constraints, damage controllers, ...) are left out. Objects without a `world` matrix (41,642) have no position and are left out.
No rotation in the census: the index has positions only (footprints with yaw need a rescan; VE).
"""
import hashlib
import json
import os
import pickle
import struct
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))

VERSION = 1
CENSUS = os.path.join(WS, "build", "r5_census")
CATALOG = os.path.join(WS, "build", "cache", "model_catalog.json")
OUT = os.path.join(WS, "build", "cache", "vanilla_index")
TILE_M = 512.0
WORLD_MIN = -16384.0
MAGIC = b"VXT1"
HEADER = 32
STATIC_CLASS = "static"  # pseudo class of MDIC instances
SRC_BLO, SRC_MDICNL, SRC_MDICFL = 0, 1, 2
FLAG_TWIN = 1

# (category id, label, default shown, classes). Order = draw order (statics under props).
CATEGORIES = [
    ("static", "Static buildings", True, [STATIC_CLASS]),
    ("prop", "Props", True, ["CRigidObject", "CHavokDestructionObject", "CScrapObject", "CSkeletalAnimatedObject"]),
    ("light", "Lights", True, ["CDynamicLightObject"]),
    ("effect", "Effects", False, ["CEffectPointEmitter", "CEffectBoxEmitter", "CEffectLineEmitter"]),
    ("decal", "Decals", False, ["CStaticDecalObject"]),
    ("sound", "Sounds", False, ["CSpeaker", "CSoundLayerEmitter"]),
    ("ao", "AO volumes", False, ["CAOVolumeObject"]),
]
COLUMNS = [("x", "<f4"), ("z", "<f4"), ("y", "<f4"), ("cls", "<i4"), ("loc", "<i4"), ("oid", "<i8"), ("model", "<u4"),
           ("bits", "<i4")]


def tile_of(x, z):
    """(tx, tz) of world X/Z: floor((v - WORLD_MIN) / TILE_M), not clamped."""
    return int((x - WORLD_MIN) // TILE_M), int((z - WORLD_MIN) // TILE_M)


def tile_name(tx, tz):
    return "%d_%d" % (tx, tz)


def oid48(a, b):
    return (int(a) << 16) | (int(b) & 0xFFFF)


def target_of(loc_file, src, oid):
    """The merger's target string of an index record."""
    if src == SRC_BLO:
        return "%s:%012x" % (loc_file, oid)
    return "%s:%s:%d" % (loc_file, "mdicnl" if src == SRC_MDICNL else "mdicfl", oid)


def parse_target(t):
    """`<loc>:<12 hex>` -> (loc, SRC_BLO, oid); `<loc>:mdicnl|mdicfl:<i>` -> (loc, src, i); else None."""
    parts = t.rsplit(":", 2)
    if len(parts) == 3 and parts[1] in ("mdicnl", "mdicfl") and parts[2].isdigit():
        return parts[0], SRC_MDICNL if parts[1] == "mdicnl" else SRC_MDICFL, int(parts[2])
    loc, _, h = t.rpartition(":")
    try:
        return (loc, SRC_BLO, int(h, 16)) if loc and h else None
    except ValueError:
        return None


# --- inputs ------------------------------------------------------------------------------------

def inputs(census=CENSUS, catalog=CATALOG):
    paths = [os.path.join(census, n) for n in ("objects.npz", "locations.csv", "content.pkl")]
    if os.path.exists(catalog):
        paths.append(catalog)
    return paths


def input_key(paths):
    """sha1 over VERSION, this script and every input's bytes (content.pkl is 330 MB: ~1 s)."""
    h = hashlib.sha1(b"vx%d" % VERSION)
    with open(os.path.abspath(__file__), "rb") as f:
        h.update(f.read())
    for p in paths:
        h.update(os.path.basename(p).encode())
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 22), b""):
                h.update(chunk)
    return h.hexdigest()


def read_locations(path):
    import csv
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for i, r in enumerate(rows):
        if int(r["idx"]) != i:
            raise ValueError("locations.csv row %d has idx %s (expected the row number)" % (i, r["idx"]))
    return [{"file": r["file"], "key": r["key"], "source": r["source"]} for r in rows]


def model_names(catalog):
    """{hash: .lod path} from the model catalogue (empty when it is missing)."""
    if not os.path.exists(catalog):
        return {}
    from asset_catalog import hashlittle
    with open(catalog, encoding="utf-8") as f:
        d = json.load(f)
    return {hashlittle(m["v"].encode("latin-1")): m["v"] for m in d.get("kinds", {}).get("models", [])}


# --- build -------------------------------------------------------------------------------------

def collect(census=CENSUS):
    """Every indexed object as column arrays (dict of numpy arrays) + the class list + MDIC model names."""
    from asset_catalog import hashlittle
    z = np.load(os.path.join(census, "objects.npz"))
    names = [str(c) for c in z["class_names"]]
    classes = []  # [(name, category)]
    for cat, _, _, cl in CATEGORIES:
        classes += [(c, cat) for c in cl]
    cid = {c: i for i, (c, _) in enumerate(classes)}
    census_to_ours = np.full(len(names), -1, np.int32)
    for i, n in enumerate(names):
        census_to_ours[i] = cid.get(n, -1)
    pos = z["pos"]
    ours = census_to_ours[z["cls"]]
    keep = (ours >= 0) & ~np.isnan(pos[:, 0])
    blo = {
        "x": pos[keep, 0], "z": pos[keep, 2], "y": pos[keep, 1], "cls": ours[keep], "loc": z["loc"][keep].astype(np.int32),
        "oid": (z["oid_a"][keep].astype(np.int64) << 16) | (z["oid_b"][keep].astype(np.int64) & 0xFFFF),
        "model": z["model_hash"][keep].view(np.uint32), "bits": np.zeros(int(keep.sum()), np.int32)}
    # MDIC statics from content.pkl
    with open(os.path.join(census, "content.pkl"), "rb") as f:
        content = pickle.load(f)
    st = {k: [] for k, _ in COLUMNS}
    mdic_names = {}
    sc = cid[STATIC_CLASS]
    for li in sorted(content):
        r = content[li]
        far = r.get("mdic_fl")
        far_pos = set()
        if far:
            far_pos = {tuple(p) for p in np.round(far["pos"].astype(np.float64), 2)}
        for key, src in (("mdic_nl", SRC_MDICNL), ("mdic_fl", SRC_MDICFL)):
            m = r.get(key)
            if not m or not m["n"]:
                continue
            p = m["pos"]
            n = int(m["n"])
            hashes = np.array([hashlittle(s.encode("latin-1")) for s in m["names"]], np.uint32)
            for s, hv in zip(m["names"], hashes):
                mdic_names[int(hv)] = s
            twin = np.zeros(n, np.int32)
            if src == SRC_MDICNL and far_pos:
                twin = np.array([FLAG_TWIN if tuple(q) in far_pos else 0 for q in np.round(p.astype(np.float64), 2)], np.int32)
            st["x"].append(p[:, 0]); st["z"].append(p[:, 2]); st["y"].append(p[:, 1])
            st["cls"].append(np.full(n, sc, np.int32)); st["loc"].append(np.full(n, int(li), np.int32))
            st["oid"].append(np.arange(n, dtype=np.int64)); st["model"].append(hashes[m["idx"].astype(np.int64)])
            st["bits"].append(src | (twin << 8))
    cols = {}
    for k, dt in COLUMNS:
        parts = [blo[k]] + st[k]
        cols[k] = np.concatenate(parts).astype(dt)
    return cols, classes, mdic_names


def write_tiles(cols, out):
    """Writes one .bin per non-empty tile; returns {name: count}."""
    tx = np.floor((cols["x"].astype(np.float64) - WORLD_MIN) / TILE_M).astype(np.int64)
    tz = np.floor((cols["z"].astype(np.float64) - WORLD_MIN) / TILE_M).astype(np.int64)
    key = (tx + 4096) * 8192 + (tz + 4096)
    order = np.argsort(key, kind="stable")
    ks = key[order]
    bounds = np.flatnonzero(np.diff(ks)) + 1
    starts = np.concatenate([[0], bounds])
    ends = np.concatenate([bounds, [len(ks)]])
    counts = {}
    for a, b in zip(starts, ends):
        idx = order[a:b]
        t = (int(tx[idx[0]]), int(tz[idx[0]]))
        name = tile_name(*t)
        n = len(idx)
        tmp = os.path.join(out, name + ".bin.tmp")
        with open(tmp, "wb") as f:
            f.write(MAGIC + struct.pack("<Iii", n, t[0], t[1]) + bytes(HEADER - 16))
            for k, dt in COLUMNS:
                f.write(cols[k][idx].astype(dt).tobytes())
        os.replace(tmp, os.path.join(out, name + ".bin"))
        counts[name] = n
    return counts


def build(out=OUT, census=CENSUS, catalog=CATALOG, force=False):
    """Makes the index when its key differs from the manifest's (or force). Returns the manifest (+ "built": bool, "ms")."""
    t0 = time.time()
    paths = inputs(census, catalog)
    missing = [p for p in paths[:3] if not os.path.exists(p)]
    if missing:
        raise FileNotFoundError("census inputs missing (run tools/re/r5_census.py all): " + ", ".join(missing))
    key = input_key(paths)
    man_path = os.path.join(out, "manifest.json")
    if not force and os.path.exists(man_path):
        try:
            with open(man_path, encoding="utf-8") as f:
                man = json.load(f)
            if man.get("key") == key and man.get("version") == VERSION:
                man["built"] = False
                man["ms"] = int((time.time() - t0) * 1000)
                return man
        except (OSError, ValueError):
            pass
    os.makedirs(out, exist_ok=True)
    for n in os.listdir(out):
        if n.endswith(".bin"):
            os.remove(os.path.join(out, n))
    cols, classes, mdic_names = collect(census)
    counts = write_tiles(cols, out)
    names = model_names(catalog)
    names.update(mdic_names)
    used = np.unique(cols["model"])
    cat_of = np.array([CATEGORIES.index(next(c for c in CATEGORIES if c[0] == cat)) for _, cat in classes])
    by_cat = np.bincount(cat_of[cols["cls"]], minlength=len(CATEGORIES))
    man = {"format": "jc3-vanilla-index", "version": VERSION, "key": key, "tile_m": TILE_M, "world_min": WORLD_MIN,
           "header_bytes": HEADER, "columns": [[k, dt] for k, dt in COLUMNS],
           "categories": [{"id": c, "label": lab, "default": d} for c, lab, d, _ in CATEGORIES],
           "classes": [{"id": i, "name": n, "category": c} for i, (n, c) in enumerate(classes)],
           "locations": read_locations(os.path.join(census, "locations.csv")),
           "models": {"%08x" % int(h): names[int(h)] for h in used if int(h) in names},
           "tiles": counts, "total": int(len(cols["x"])),
           "by_category": {CATEGORIES[i][0]: int(by_cat[i]) for i in range(len(CATEGORIES))}}
    tmp = man_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(man, f, separators=(",", ":"))
    os.replace(tmp, man_path)
    man["built"] = True
    man["ms"] = int((time.time() - t0) * 1000)
    return man


# --- reading (tests, query/find) ---------------------------------------------------------------

def read_tile(path):
    """{column: numpy array} of one tile file."""
    with open(path, "rb") as f:
        d = f.read()
    if d[:4] != MAGIC:
        raise ValueError("%s: not a VXT1 tile" % path)
    n, tx, tz = struct.unpack_from("<Iii", d, 4)
    p = HEADER
    out = {"tx": tx, "tz": tz, "n": n}
    for k, dt in COLUMNS:
        a = np.frombuffer(d, dt, n, p)
        out[k] = a
        p += a.nbytes
    if p != len(d):
        raise ValueError("%s: %d bytes, expected %d" % (path, len(d), p))
    return out


def record(man, t, i):
    cls = man["classes"][int(t["cls"][i])]
    loc = man["locations"][int(t["loc"][i])]
    bits = int(t["bits"][i])
    src = bits & 0xFF
    oid = int(t["oid"][i])
    model = int(t["model"][i])
    return {"pos": [float(t["x"][i]), float(t["y"][i]), float(t["z"][i])], "class": cls["name"], "category": cls["category"],
            "location": loc["file"], "target": target_of(loc["file"], src, oid), "model": man["models"].get("%08x" % model, ""),
            "model_hash": "%08x" % model, "twin": bool((bits >> 8) & FLAG_TWIN)}


def load_manifest(out=OUT):
    with open(os.path.join(out, "manifest.json"), encoding="utf-8") as f:
        return json.load(f)


def query(x, z, r=25.0, out=OUT):
    man = load_manifest(out)
    res = []
    a = tile_of(x - r, z - r)
    b = tile_of(x + r, z + r)
    for tx in range(a[0], b[0] + 1):
        for tz in range(a[1], b[1] + 1):
            p = os.path.join(out, tile_name(tx, tz) + ".bin")
            if not os.path.exists(p):
                continue
            t = read_tile(p)
            d = np.hypot(t["x"] - x, t["z"] - z)
            for i in np.flatnonzero(d <= r):
                rec = record(man, t, i)
                rec["dist"] = round(float(d[i]), 3)
                res.append(rec)
    res.sort(key=lambda e: e["dist"])
    return res


def find(target, out=OUT):
    """The index record of a target string, or None (searched in the tiles of its location's objects)."""
    man = load_manifest(out)
    pt = parse_target(target)
    if not pt:
        return None
    loc, src, oid = pt
    li = next((i for i, l in enumerate(man["locations"]) if l["file"].lower() == loc.lower()), -1)
    if li < 0:
        return None
    for name in man["tiles"]:
        t = read_tile(os.path.join(out, name + ".bin"))
        hit = np.flatnonzero((t["loc"] == li) & (t["oid"] == oid) & ((t["bits"] & 0xFF) == src))
        if len(hit):
            return record(man, t, hit[0])
    return None


def _opt(argv, name, default=None):
    if name in argv:
        i = argv.index(name)
        v = argv[i + 1]
        del argv[i:i + 2]
        return v
    return default


def main(argv):
    argv = list(argv)
    out = _opt(argv, "--out", OUT)
    as_json = "--json" in argv
    force = "--force" in argv
    argv = [a for a in argv if a not in ("--json", "--force")]
    cmd = argv[0] if argv else "tiles"
    if cmd == "tiles":
        man = build(out, force=force)
        summary = {"ok": True, "dir": os.path.abspath(out), "built": man["built"], "ms": man["ms"], "total": man["total"],
                   "tiles": len(man["tiles"]), "by_category": man["by_category"], "key": man["key"]}
        print(json.dumps(summary) if as_json else "%s: %d objects in %d tiles (%s) %s in %.1f s" % (
            summary["dir"], summary["total"], summary["tiles"], ", ".join("%s %d" % kv for kv in man["by_category"].items()),
            "built" if man["built"] else "up to date", man["ms"] / 1000))
        return 0
    if cmd == "query" and len(argv) >= 3:
        res = query(float(argv[1]), float(argv[2]), float(argv[3]) if len(argv) > 3 else 25.0, out)
        if as_json:
            print(json.dumps({"ok": True, "objects": res}))
        else:
            for e in res:
                print("%7.1f m  %-24s %-8s %s  %s" % (e["dist"], e["class"], e["category"], e["target"], e["model"]))
        return 0
    if cmd == "find" and len(argv) >= 2:
        rec = find(argv[1], out)
        print(json.dumps({"ok": rec is not None, "object": rec}) if as_json else (rec or "not found"))
        return 0 if rec else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
