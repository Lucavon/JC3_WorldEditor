"""Vanilla terrain material table for the generator and the editor palette (editor-gap-plan T1, R9_terrain B1 / B8 / B9).

Usage: python tools/re/terrain_gen_materials.py build      rewrites terrain_gen_materials.json next to this file (~3 min)
       python tools/re/terrain_gen_materials.py show [ID...|NAME]   print rows

terrain_gen_materials.json (committed, derived from game files that are not in git) holds, per material id (= ShaderRules index of
climate/terrainsystem.terrainsystemc, the number in the LOD 9 MaterialDuplex):
  name      rule name ("Meta<n>/Rule<id>", "default_beach01/Rule0" ...),
            user = the artists display name    group   meta material (artist's name of the paintable group)
  template  rule template ("new_forest_oak", ...): what it looks like     audio  AudioZone     proj  ProjectionType (0 / 4 / 5)
  game      GameMaterial of the first variation (footsteps, impacts)       veg   VegetationSet names of the 4 variations
  rgb       estimated albedo: the engine's per-material mean colour (extracted/terrainsystem_dlc/material_colours.json, stored as
            BGR at ~1/3 scale) x 3, clipped. Only used for LOD 11/12 colours of palette materials the generator never had.
  tint      measured LOD 10 colour texture (mean RGB of the texels where this is the only material) and its texel count `n`, from
            the 16 vanilla LOD 10 patches in extracted/: the colour is a neutral tint around 127, NOT an albedo (the albedo comes
            from the material textures through the LOD 10 material map, R9_terrain B8 / B9)
  trees     channel 0 (trees) slots of 64 over the 8 variations by species label (veg_sets.species); tree_hashes = the same by
            NameHash, only objects with a billboard impostor (what the baked mid-range layer can draw)
"""
import collections
import glob
import json
import os
import re
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.join(HERE, "..", "..")
OUT = os.path.join(HERE, "terrain_gen_materials.json")
TS = os.path.join(WS, "extracted", "terrainsystem_dlc", "climate", "terrainsystem.terrainsystemc")
COLOURS = os.path.join(WS, "extracted", "terrainsystem_dlc", "material_colours.json")
_CACHE = {}


def load():
    """The table (cached): {"materials": {id: row}, "species": {...}}."""
    if not _CACHE:
        with open(OUT, encoding="utf-8") as f:
            d = json.load(f)
        d["materials"] = {int(k): v for k, v in d["materials"].items()}
        _CACHE.update(d)
    return _CACHE


def _rules():
    sys.path.insert(0, os.path.join(WS, "tools", "adf"))
    from avadf import AdfFile, decode_instance
    adf = AdfFile.load(TS)
    v = decode_instance(adf, adf.instances[1], adf.type_library())
    metas = {m["Id"]: m["Name"] for m in v["MetaMaterials"]}
    return v["ShaderRules"], metas


def _lod10_tints():
    sys.path.insert(0, HERE)
    import zlib
    import terrain_edit
    files = sorted(set(glob.glob(os.path.join(WS, "extracted", "*", "terrain", "jc3", "patches", "patch_10_*.streampatch")) +
                       glob.glob(os.path.join(WS, "extracted", "*", "*", "terrain", "jc3", "patches", "patch_10_*.streampatch"))))
    acc = collections.defaultdict(lambda: np.zeros(4))
    for f in files:
        try:
            adf, lib, vals = terrain_edit.load(f)
            tp = terrain_edit.terrain_patch(adf, lib, vals)
        except Exception:
            continue
        c, d = tp["TerrainColorTexture"], tp["TerrainMaterialDuplexTexture"]
        if not d["Width"] or (c["Width"], c["Height"]) != (d["Width"], d["Height"]):
            continue
        col = np.frombuffer(zlib.decompress(c["Data"].data), np.uint8).reshape(c["Height"], c["Width"], 4)
        dup = np.frombuffer(zlib.decompress(d["Data"].data), np.uint32).reshape(d["Height"], d["Width"])
        a, b, wb = (dup >> 4) & 1023, (dup >> 17) & 1023, (dup >> 27) & 7
        only = (wb == 0) | (b == 1023)
        for m in np.unique(a[only]):
            k = only & (a == m) & (col[..., 3] > 0)         # alpha 0 = no data (the sea floor patches, material 0)
            if k.any():
                acc[int(m)] += [k.sum(), *col[k][:, :3].astype(float).sum(0)]
    return {m: {"rgb": [int(round(v)) for v in a[1:] / a[0]], "n": int(a[0])} for m, a in acc.items() if a[0] > 0}


def build():
    import veg_sets
    rules, metas = _rules()
    tints = _lod10_tints()
    colours = json.load(open(COLOURS))
    w = veg_sets.load()
    eff = veg_sets.effect_names()
    objs, vi = w["VegetationObjects"], w["VegetationIndex"]
    sets = w["VegetationZones"][0]["VegetationSets"]
    mats = {}
    for i in range(1024):
        r = rules[i]
        if not r["Name"]:
            continue                                        # the 505 placeholder slots (0xdeadbeef rule)
        m = re.match(r"Meta(\d+)/Rule(\d+)$", r["Name"])
        vms = list(r["VariationMaterials"])
        trees, hashes = collections.Counter(), collections.Counter()
        for k in range(8):
            si = vi[i * 8 + k]["VegetationSetIndex"]
            if si >= 0:
                for oi in sets[si]["ProbabilityBuffer"][0]["Buffer"]:
                    if oi >= 0:
                        trees[veg_sets.species(objs[oi], eff)] += 1
                        mo = objs[oi]["Model"]
                        if mo["UseBillboard"] and mo["Impostor"] >= 0:      # the baked LOD 10 layer draws billboards only
                            hashes[objs[oi]["NameHash"]] += 1
        bgr = colours[i]
        row = {"name": r["Name"], "user": r["UserName"], "group": metas.get(int(m.group(1)), "") if m else "", "template": r["Template"],
               "audio": r["AudioZone"], "proj": r["ProjectionType"],
               "game": vms[0]["GameMaterial"], "veg": sorted({v["VegetationSet"] for v in vms if v["VegetationSet"]}),
               "rgb": [min(255, 3 * c) for c in reversed(bgr)]}
        if i in tints:
            row["tint"], row["n"] = tints[i]["rgb"], tints[i]["n"]
        if trees:
            row["trees"], row["tree_hashes"] = dict(trees.most_common()), {str(h): n for h, n in hashes.most_common()}
        mats[str(i)] = row
    out = {"format": 1, "about": "tools/re/terrain_gen_materials.py build; see its docstring", "count": len(mats), "materials": mats}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=0, sort_keys=True)
        f.write("\n")
    print("%d materials, %d with a measured LOD 10 tint, %d with trees -> %s" % (
        len(mats), sum("tint" in r for r in mats.values()), sum("trees" in r for r in mats.values()), OUT))


def show(args):
    d = load()["materials"]
    for a in args or sorted(d):
        rows = [int(a)] if str(a).isdigit() else [k for k, r in d.items() if a in r["name"] + r["template"] + r["group"]]
        for k in rows:
            r = d.get(k)
            if r:
                print(k, r["name"], r["template"], r["audio"], "proj", r["proj"], r["game"], r.get("tint"), r.get("trees"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["build"]:
        build()
    elif sys.argv[1:2] == ["show"]:
        show(sys.argv[2:])
    else:
        sys.exit(__doc__)
