"""Model catalogue for the Godot editor's model browser (E3): which vanilla models / buildings can be placed per entity kind.

Usage (from workspace/):
  python tools/editor/model_catalog.py ensure    make build/cache/model_catalog.json if missing or older than its inputs
                                                 (what the editor calls; ~1-2 min the first time: scans every vanilla location)
  python tools/editor/model_catalog.py           regenerate it now
  python tools/editor/model_catalog.py show [N]  the N most used prop models

Output (generated, never in git): {"format": 1, "kinds": {
  "models":   [{"v": .lod path, "label": stem, "cat": folder, "n": vanilla CRigidObject uses, "kb": bytes to copy / 1024,
                "dlc": dlc name or "", "col": has <model>_col.pfxc, "dmg": the vanilla uses with a CDamageController (> 0 = can
                be destroyed, so it can be a chaos object: objects_place.add_chaos)}, ...]   every model of build/palette.json, most used as a
              vanilla CRigidObject first. For `prop`: n > 0 = a vanilla template exists (objects_place.find_templates, the
              prefab with all its children); n = 0 with col = the generic template with the model's own collision; neither =
              needs `collision: hull` (the editor sets it). For `static` every model works (statics_place writes collision),
  "building": [{"v": name, "label", "cat": source location, "props": {source, boxes, match, src_axis, ground_y, margin,
                blend, clear[, pad_y]}}]   vanilla selections that built and were checked in-game (BUILDINGS)}}
Inputs: build/palette.json (asset_closure.py palette), build/assets.db + build/r5_census/locations.csv (the location scan,
as tools/re/scenery_index.py). Decal / effect / speaker / plant / AO presets are not here: their schema options already list
the vanilla values with their use counts (scenery_index.py schema).
"""
import collections
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
from asset_catalog import hashlittle  # noqa: E402

OUT = os.path.join(WS, "build", "cache", "model_catalog.json")
PALETTE = os.path.join(WS, "build", "palette.json")
CLASS, FILENAME = 0x1473B179, 0x32B409E0
ENTITY_ID, NODE_ID = 0x73D4D940, 0xCFFF8405

# Building selections (building kind: a vanilla location's static part, box + regex) that built and were checked in-game
# (the hm_island houses and church, asset-pipeline.md 6b). A scan for more candidates is a follow-up (needs footprints and
# ground levels per vanilla house: buildings_spec.py / location_clone.py).
_NOFENCE = "^(?!rural_wall|rural_gate|grass|flower|bush|rocks_)"
BUILDINGS = [
    ("romanesque_church", "Romanesque church (town_01)", {
        "source": "locations/region_02/civilian/town_01/town_01", "boxes": [[-425, 2325, -378, 2378]], "match": "^romanesque_",
        "src_axis": [[-410.3, 2343.9], [-391.9, 2362.6]], "ground_y": 1133.1, "margin": 4, "blend": 18, "clear": 22}),
    ("town_fountain", "Town fountain (town_01)", {
        "source": "locations/region_02/civilian/town_01/town_01", "boxes": [[-435, 2331, -421, 2346]], "match": "^fountain_a_",
        "src_axis": [[-410.3, 2343.9], [-391.9, 2362.6]], "ground_y": 1133.1, "margin": 2, "blend": 6, "clear": 8}),
    ("single_farm_house", "Farm house (50x53 single farm)", {
        "source": "locations/world_locations/50x53/50x53_single_farm", "boxes": [[9380, 11018, 9405, 11042]], "match": _NOFENCE,
        "src_axis": [[0, 0], [1, 0]], "ground_y": 1066.2, "margin": 3, "blend": 14, "clear": 16}),
    ("rural_house", "Rural house (51x49 house)", {
        "source": "locations/world_locations/51x49/51x49_house", "boxes": [[9893, 9143, 9917, 9170]], "match": _NOFENCE,
        "src_axis": [[0, 0], [1, 0]], "ground_y": 1126.7, "margin": 3, "blend": 14, "clear": 16}),
    ("ridge_house", "Ridge settlement house (48x41)", {
        "source": "locations/world_locations/48x41/48x41_ridge_settlement", "boxes": [[8490, 5154, 8512, 5174]], "match": _NOFENCE,
        "src_axis": [[0, 0], [1, 0]], "ground_y": 1138.2, "margin": 3, "blend": 14, "clear": 16}),
]


def scan_blo(d, out):
    """out[hash] += 1 per CRigidObject of the model; out["dmg", hash] += 1 when it can be destroyed: a CDamageController of the
    .blo is in its subtree or referenced from it (SDCRef objectids, as objects_place.own_damage_controllers finds them), or the
    controller references the object (master_object: billboards, statues, circuit breakers)."""
    import rtpc

    def refs(n):
        return {v for m, _ in rtpc.walk(n) for k, t, v in m.props if t == 13 and k != ENTITY_ID and v != bytes(8)}

    dcs, dc_refs, rigid = set(), set(), []
    for n, _ in rtpc.walk(rtpc.parse(d)):
        c = n.get(CLASS)
        if c == b"CRigidObject":
            rigid.append(n)
        elif c == b"CDamageController" and n.get(NODE_ID):
            dcs.add(n.get(NODE_ID))
            dc_refs |= {v for k, t, v in n.props if t == 13 and k not in (ENTITY_ID, NODE_ID) and v != bytes(8)}
    for n in rigid:
        v = n.get(FILENAME)
        if not v:
            continue
        h = int.from_bytes(v[:4], "little")
        out[h] += 1
        if dcs and (n.get(NODE_ID) in dc_refs or refs(n) & dcs):
            out["dmg", h] += 1


def work(arg):
    import r5_census as R
    loc, rows = arg
    top, handles = R.G["top"], R.G["h"]
    f, out = loc["file"], collections.Counter()
    try:
        for ext in loc["exts"].split():
            h = hashlittle((f + ext).encode())
            if h not in top:
                continue
            a, o, s = top[h]
            b = R.Bundle(handles, a, o, s)
            members = {n: (off, sz) for n, off, sz in rows.get(ext, []) if off}
            m = members.get(f + ".blo")
            if m:
                scan_blo(b.read(*m), out)
            elif ext == ".bl":
                d = b.read(0, b.total)
                if d[:4] == b"RTPC":
                    scan_blo(d, out)
    except Exception as e:  # noqa: BLE001
        return {"err": (f, repr(e))}
    return {"out": out}


def rigid_counts():
    """{filename hash: CRigidObject nodes using it} over every vanilla location (the r5 census list)."""
    import multiprocessing as mp
    import sqlite3
    import r5_census as R
    locs = R.read_csv(os.path.join(R.OUT, "locations.csv"))
    con = sqlite3.connect(R.DB)
    top = R.live_map(con)
    need = {}
    for l in locs:
        for ext in l["exts"].split():
            need[hashlittle((l["file"] + ext).encode())] = (l["idx"], ext)
    rows = collections.defaultdict(lambda: collections.defaultdict(list))
    for bundle, name, off, size in con.execute("SELECT bundle, name, offset, size FROM bentry"):
        k = need.get(bundle)
        if k:
            rows[k[0]][k[1]].append((name, off, size))
    args = [(l, dict(rows[l["idx"]])) for l in locs]
    tot, errs = collections.Counter(), []
    with mp.Pool(max(1, min(14, (os.cpu_count() or 2) - 1)), initializer=R.init_worker, initargs=(top,)) as pool:
        for r in pool.imap_unordered(work, args, chunksize=2):
            if "err" in r:
                errs.append(r["err"])
            else:
                tot.update(r["out"])
    if errs:
        print("  %d locations not read, e.g. %s" % (len(errs), errs[:2]))
    return tot


def entry(m, n, dmg=0):
    path = m["model"]
    parts = path.split("/")
    dlc = parts[1] if parts[0] == "dlc" else ""
    rel = parts[2:] if dlc else parts
    if rel and rel[0] == "models":
        rel = rel[1:]
    return {"v": path, "label": parts[-1].rsplit(".", 1)[0], "cat": "/".join(rel[:-1]), "n": n,
            "kb": round(m.get("bytes_to_copy", 0) / 1024), "dlc": dlc, "dmg": dmg,
            "col": any(f["role"] == "collision" for f in m["files"])}


def build():
    t0 = time.time()
    pal = json.load(open(PALETTE))
    counts = rigid_counts()
    hs = {m["model"]: hashlittle(m["model"].encode("latin-1")) for m in pal}
    models = [entry(m, counts.get(hs[m["model"]], 0), counts.get(("dmg", hs[m["model"]]), 0)) for m in pal if not m.get("missing")]
    models.sort(key=lambda e: (-e["n"], not e["col"], e["dlc"] != "", e["v"]))
    out = {"format": 1, "kinds": {"models": models, "building": [
        {"v": k, "label": lab, "cat": p["source"], "props": p} for k, lab, p in BUILDINGS]}}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, separators=(",", ":"))
    os.replace(tmp, OUT)
    print("%s: %d models (%d placed as vanilla CRigidObject, %d destructible), %d buildings in %.0f s" % (
        OUT, len(models), sum(1 for e in models if e["n"]), sum(1 for e in models if e["dmg"]), len(BUILDINGS), time.time() - t0))


def stale():
    if not os.path.exists(OUT):
        return True
    t = os.path.getmtime(OUT)
    return any(os.path.exists(p) and os.path.getmtime(p) > t for p in (PALETTE, os.path.abspath(__file__)))


def main(argv):
    if argv and argv[0] == "ensure":
        if stale():
            build()
        return 0
    if argv and argv[0] == "show":
        k = json.load(open(OUT))["kinds"]
        for e in k["models"][:int(argv[1]) if len(argv) > 1 else 30]:
            print("%6d  %5d kB  %s%s" % (e["n"], e["kb"], e["v"], "" if e["col"] else "  (no _col)"))
        return 0
    build()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
