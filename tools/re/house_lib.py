"""HL-3: the house library (docs/research/HL_houses_live.md §6, §7). Every vanilla house type, exported once into a placeable unit:
a location pair at the unit origin (its ground point at (0, 0, 0), vanilla orientation), built by location_clone from the census'
instance indices (no box + regex slicing), plus unit.json. The builder places a `building` entity with `unit` by cloning that unit
(steps/buildings.py), the editor lists build/house_lib/index.json.

Usage (from workspace/):
  python tools/re/hl_census.py                       (once: build/hl/census.pkl, every vanilla building with its MDIC indices)
  python tools/re/house_lib.py export [--top N] [--out DIR] [--only ID,...]
                                                     the N most common house types (default 77 = 80 % of vanilla houses; 0 = all)
  python tools/re/house_lib.py list [--out DIR]      the library
  python tools/re/house_lib.py check [--out DIR]     re-open every unit (pairing, links / files resolve)

A unit:  <out>/locations/world_locations/jc3mod_lib/<id>.nl|.fl  (SARC; archive files stay references, only what lives inside a
vanilla bundle is embedded) and <out>/units/<id>.json: {id, label, location, source (provenance), source_centre, ground_y (source
world Y of the ground point), size [x, y, z], footprint [x0, z0, x1, z1] (unit space), shells, counts, bytes, version}.
Defaults taken (HL-3): contents "shell" (walls, roofs, night lights + their lamps, facade decals); ground point = the footprint
centre at the median shell pivot height - 0.2 m (matches the hand-set ground_y of the hm_island houses within 2 cm); the source
orientation is kept (entity yaw 0 = as in vanilla); one representative per type (the first one the census met).
"""
import collections
import json
import os
import pickle
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import hl_census as hc  # noqa: E402
import location_clone as lc  # noqa: E402
from asset_catalog import hashlittle  # noqa: E402
from asset_test import sarc_write  # noqa: E402

OUT = os.path.join(WS, "build", "house_lib")
FOLDER = "locations/world_locations/jc3mod_lib/"
VERSION = 1
GROUND_DROP = 0.2  # m below the median shell pivot


def house_types(census):
    """[(key, [(location, building), ...])] of the house clusters, most common first."""
    types = collections.defaultdict(list)
    for base, ok, blds in census:
        if ok != "ok":
            continue
        for b in blds:
            if hc.is_house(b):
                types[tuple(b["shells"])].append((base, b))
    return sorted(types.items(), key=lambda kv: (-len(kv[1]), kv[0]))


def unit_id(key, b):
    first = key[0] if key else "house"
    return "%s_%s_%06x" % (b["cats"][0] if b["cats"] else "house", first, hashlittle(" ".join(key).encode()) & 0xffffff)


def label(key):
    c = collections.Counter(key)
    return ", ".join(("%d x %s" % (n, k)) if n > 1 else k for k, n in c.most_common(4)) + (" ..." if len(c) > 4 else "")


def export_one(st, key, inst, out):
    base, b = inst[0]
    uid = unit_id(key, b)
    if "fl_idx" not in b:
        raise SystemExit("census.pkl has no MDIC indices: run python tools/re/hl_census.py again")
    ground = b["pivot_y"] - GROUND_DROP
    cx, cz = b["centre"][0], b["centre"][2]
    x0, _, z0, x1, _, z1 = b["box"]
    item = {"name": uid, "source": base, "indices": {"fl": b["fl_idx"], "nl": b["nl_idx"]}, "pfic_all": True,
            "boxes": [[x0 - 0.5, z0 - 0.5, x1 + 0.5, z1 + 0.5]], "match": "",
            "pivot": [cx, ground, cz], "target": [0.0, 0.0, 0.0], "yaw": 0.0}
    res, lo, hi, counts = lc.clone(st, item, FOLDER)
    nbytes = 0
    for ext, ents in res.items():
        p = os.path.join(out, FOLDER + uid + ext)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        data = sarc_write(ents)
        open(p, "wb").write(data)
        nbytes += len(data)
    rec = {"id": uid, "label": label(key), "location": FOLDER + uid, "source": base, "source_centre": [round(v, 2) for v in b["centre"]],
           "ground_y": round(ground, 3), "size": [round(float(v), 2) for v in (np.asarray(hi) - np.asarray(lo))],
           "footprint": [round(float(lo[0]), 2), round(float(lo[2]), 2), round(float(hi[0]), 2), round(float(hi[2]), 2)],
           "categories": b["cats"], "shells": list(key), "instances": {"fl": len(b["fl_idx"]), "nl": len(b["nl_idx"])},
           "vanilla_count": len(inst), "bytes": nbytes, "version": VERSION}
    os.makedirs(os.path.join(out, "units"), exist_ok=True)
    json.dump(rec, open(os.path.join(out, "units", uid + ".json"), "w"), indent=1)
    return rec


def write_index(out, everything=False):
    """index.json = the usable units (check did not mark them bad); everything=True lists all (for check itself)."""
    units = []
    ud = os.path.join(out, "units")
    for f in sorted(os.listdir(ud)) if os.path.isdir(ud) else []:
        if f.endswith(".json"):
            r = json.load(open(os.path.join(ud, f)))
            if r.get("bad") and not everything:
                continue
            units.append({k: r[k] for k in ("id", "label", "location", "size", "footprint", "categories", "vanilla_count", "bytes")})
    units.sort(key=lambda r: (-r["vanilla_count"], r["id"]))
    json.dump({"format": "jc3-house-lib", "version": VERSION, "folder": FOLDER, "units": units}, open(os.path.join(out, "index.json"), "w"),
              indent=1)
    return units


def export(argv):
    out, top, only = OUT, 77, None
    if "--out" in argv:
        out = argv[argv.index("--out") + 1]
    if "--top" in argv:
        top = int(argv[argv.index("--top") + 1])
    if "--only" in argv:
        only = set(argv[argv.index("--only") + 1].split(","))
    census = pickle.load(open(os.path.join(WS, "build", "hl", "census.pkl"), "rb"))
    types = house_types(census)
    if top:
        types = types[:top]
    st = lc.Store(lc.DB)
    done, failed = 0, []
    for key, inst in types:
        uid = unit_id(key, inst[0][1])
        if only and uid not in only:
            continue
        try:
            rec = export_one(st, key, inst, out)
            done += 1
            print(f"unit {rec['id']}: {rec['label']} ({len(inst)} in vanilla), {rec['size']} m, {rec['bytes'] / 1e6:.2f} MB")
        except (Exception, SystemExit) as e:  # noqa: BLE001  (one bad source must not stop the library)
            failed.append((uid, repr(e)[:160]))
            print(f"unit {uid}: FAILED {repr(e)[:160]}")
    units = write_index(out)
    print(f"exported {done}, failed {len(failed)}; library {out}: {len(units)} units, "
          f"{sum(u['bytes'] for u in units) / 2**20:.1f} MiB")
    for f in failed:
        print("  failed", *f)


def check(argv):
    out = argv[argv.index("--out") + 1] if "--out" in argv else OUT
    st = lc.LibStore(lc.Store(lc.DB), out)
    bad = 0
    for u in write_index(out, everything=True):
        problem = None
        try:
            loc = lc.Location(st, u["location"])
            mn, mf, pc, pfs = loc.statics()
            lc.check_pairing(pc, pfs, enabled=False)
            n_on = sum(1 for i in range(pfs.n) if pfs.flags(i) & lc.IS_ENABLED)
            probs = lc.verify_location(st, os.path.join(out, u["location"] + ".nl"), os.path.join(out, u["location"] + ".fl"))
            print(f"{u['id']}: {len(mf['idx'])} far + {len(mn['idx'])} near instances, {n_on} collision pieces on"
                  + (f", PROBLEMS {probs[:3]}" if probs else ""))
            if probs or n_on == 0 or len(mf["idx"]) == 0:
                problem = probs[:3] if probs else "no far statics or no collision"
        except (Exception, SystemExit) as e:  # noqa: BLE001
            problem = repr(e)[:200]
            print(f"{u['id']}: FAILED {problem}")
        p = os.path.join(out, "units", u["id"] + ".json")
        rec = json.load(open(p))
        rec.pop("bad", None)
        if problem:
            bad += 1
            rec["bad"] = problem          # left out of index.json (a build of it would fail verify_location)
        json.dump(rec, open(p, "w"), indent=1)
    units = write_index(out)
    print("check:", "OK" if not bad else f"{bad} bad units (left out of the index)", f"- index: {len(units)} usable units")
    return bad


def main(argv):
    if not argv:
        sys.exit(__doc__)
    if argv[0] == "export":
        export(argv[1:])
    elif argv[0] == "list":
        out = argv[argv.index("--out") + 1] if "--out" in argv else OUT
        for u in write_index(out):
            print(f"{u['id']:60s} {u['vanilla_count']:4d} x  {u['size']} m  {u['label']}")
    elif argv[0] == "check":
        sys.exit(1 if check(argv[1:]) else 0)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
