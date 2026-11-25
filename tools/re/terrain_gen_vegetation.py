"""Vegetation data for the terrain generator (editor-gap-plan T4, R9_terrain C1 / C6): the baked small-plant mix per material and
the near vegetation layers of climate/vegetation.vegetationinfo.

Usage: python tools/re/terrain_gen_vegetation.py build            rewrites terrain_gen_plants.json next to this file (~2 min)
       python tools/re/terrain_gen_vegetation.py show             print the 12 near layers
       python tools/re/terrain_gen_vegetation.py patch OUT_DIR SPEC.json    OUT_DIR/climate/vegetation.vegetationinfo with the near layers changed

terrain_gen_plants.json (committed, derived from game files that are not in git):
  layers   the 12 VegetationModelLayers (near vegetation, "channels"): offset of the record in the file, channel, name hash, patch
           lod / map width, range, density, end fade, offset radius, and the 4 billboard layers' source layer hashes
  plants   per material id: {"9": {NameHash: slots}, "6": {...}}   channel 9 / 6 objects of the material's 8 variations' vegetation
           sets (slots of 512 = 8 x 64). These are the objects the baked LOD 9 small-plant layers 779591004 (channel 9) and
           1597888816 (channel 6) carry (docs/terrain.md "Small plants: baked LOD 9 layers"): every baked hash of 10,106 sampled
           vanilla instances is in the union of these sets of the materials under the tile.

Near layers (docs/terrain.md "Near vegetation layers"): CreateVegetationModelLayer 0x140397130 reads the 0x38 B record
  (u32 NameHash, Channel, ConstructionPipelineWidth, StreamPatchLod, PatchLod, PatchMapWidth; f32 Range, Density, EndFadeRange,
  CrossFadeRange; u32 DebugObject; f32 OffsetRadius, FadeOutStart, FadeOutEnd) and sizes everything from it: PatchMapWidth^2 patches
  of PatchLod (128 m x 2^(PatchLod - 7)) around the camera, one shared instance buffer of sum(PatchMapWidth^2) x 0x780 entries.
  The file is patched in place (same size, same layout), like r4b_veg_patch.py.
"""
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.join(HERE, "..", "..")
OUT = os.path.join(HERE, "terrain_gen_plants.json")
VEG_INFO = os.path.join(WS, "extracted", "veg_patch1", "climate", "vegetation.vegetationinfo")
REC = struct.Struct("<IIIIIIffffIfff")          # one VegetationModelLayer, 0x38 B
FIELDS = ("NameHash", "Channel", "ConstructionPipelineWidth", "StreamPatchLod", "PatchLod", "PatchMapWidth", "Range", "Density",
          "EndFadeRange", "CrossFadeRange", "DebugObject", "OffsetRadius", "FadeOutStart", "FadeOutEnd")
PLANT_CHANNELS = (6, 9)
_CACHE = {}


class NearError(ValueError):
    """A near-vegetation setting the engine cannot take; the message says why."""


def load():
    if not _CACHE:
        with open(OUT, encoding="utf-8") as f:
            _CACHE.update(json.load(f))
    return _CACHE


def build():
    import collections
    sys.path.insert(0, HERE)
    import veg_sets
    w = veg_sets.load()
    objs, vi = w["VegetationObjects"], w["VegetationIndex"]
    sets = w["VegetationZones"][0]["VegetationSets"]
    data = open(VEG_INFO, "rb").read()
    layers = []
    for ml in w["VegetationLayers"]["VegetationModelLayer"]:
        vals = [ml[k] for k in FIELDS]
        layers.append({k: (float(v) if isinstance(v, float) else int(v)) for k, v in zip(FIELDS, vals)})
    first = REC.pack(*[layers[0][k] for k in FIELDS])
    off = data.find(first)
    assert off > 0 and data.find(first, off + 1) < 0, "model layer record not unique"
    for i, L in enumerate(layers):
        assert data[off + i * REC.size:off + (i + 1) * REC.size] == REC.pack(*[L[k] for k in FIELDS]), "layer %d" % i
        L["offset"] = off + i * REC.size
    plants = {}
    for m in range(1024):
        row = {}
        for ch in PLANT_CHANNELS:
            c = collections.Counter()
            for k in range(8):
                si = vi[m * 8 + k]["VegetationSetIndex"]
                if si >= 0:
                    for oi in sets[si]["ProbabilityBuffer"][ch]["Buffer"]:
                        if oi >= 0:
                            c[int(objs[oi]["NameHash"])] += 1
            if c:
                row[str(ch)] = {str(h): n for h, n in c.most_common()}
        if row:
            plants[str(m)] = row
    bb = [{"name": b["NameHash"], "source": b["SourceLayerHash"], "stream_lod": b["StreamPatchLod"], "patch_lod": b["PatchLod"],
           "width": b["PatchMapWidth"], "range": b["Range"], "fade_in": [b["FadeInStart"], b["FadeInRange"]],
           "fade_out": [b["FadeOutStart"], b["FadeOutRange"]]} for b in w["VegetationLayers"]["VegetationBillboardLayer"]]
    out = {"format": 1, "about": "tools/re/terrain_gen_vegetation.py build; see its docstring", "size": len(data), "layers": layers,
           "billboards": json.loads(json.dumps(bb, default=float)), "plants": plants}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=0, sort_keys=True)
        f.write("\n")
    print("%d near layers at 0x%x, plants of %d materials -> %s" % (len(layers), layers[0]["offset"], len(plants), OUT))


# ---------------------------------------------------------------- near layers: guards and patch
RANGE_MIN = 12.5            # vanilla's smallest is 25 (channel 2); half of it
DENSITY_MIN = 0.2           # vanilla's smallest is 0.4
COVER_MIN = 1.3             # vanilla's smallest (patch window / 2) / Range is 1.31 (channel 10): the camera must stay inside the window
WIDTH_MAX = 15              # largest PatchMapWidth in vanilla (billboard layers); model layers use 5-9
GROUND_COVER = (2, 8)       # grass tufts and low brush: the layers that make a meadow look green (slope materials 957/164/159 only have 8)
WIDTH_BUDGET = 1.25         # sum of PatchMapWidth^2 over the 12 layers may grow by this factor over vanilla (instance buffer, patch maps)


def vanilla_layers():
    return load()["layers"]


def window_radius(L, width=None):
    """Half the patch window in m: PatchMapWidth patches of 128 m x 2^(PatchLod - 7)."""
    return (width or L["PatchMapWidth"]) * 128.0 * 2.0 ** (L["PatchLod"] - 7) / 2


def resolve_near(spec):
    """spec {"range_scale", "density_scale", "layers": {channel: {"range", "density", "offset_radius"}}} -> (new layer dicts, notes).
    A global scale is clamped to what vanilla has and noted; a per-channel value outside the engine's range is refused (NearError)
    with the reason. A range that no longer fits its patch window widens PatchMapWidth (up to WIDTH_MAX and the budget)."""
    van = vanilla_layers()
    dmax = max(L["Density"] for L in van)
    omax = max(L["OffsetRadius"] for L in van)
    notes = []
    rs, ds = float(spec.get("range_scale", 1.0)), float(spec.get("density_scale", 1.0))
    per = spec.get("layers") or {}
    bad = [k for k in per if not str(k).isdigit() or not 0 <= int(k) < len(van)]
    if bad:
        raise NearError("vegetation.near_layers: channel %s (the near layers are channels 0-%d)" % (bad[0], len(van) - 1))
    new = [dict(L) for L in van]
    for L, V in zip(new, van):
        ch = L["Channel"]
        p = per.get(str(ch)) or {}
        if "range" in p:
            r = p["range"]
            if not RANGE_MIN <= r <= 4 * V["Range"]:
                raise NearError("vegetation.near_layers[%d].range = %r m: %g..%g (vanilla %g; below %g the layer is pointless, above 4x "
                                "the patch window cannot follow)" % (ch, r, RANGE_MIN, 4 * V["Range"], V["Range"], RANGE_MIN))
            L["Range"] = float(r)
        elif rs != 1.0:
            L["Range"] = round(max(RANGE_MIN, V["Range"] * rs), 3)
        if "density" in p:
            d = p["density"]
            if not DENSITY_MIN <= d <= dmax:
                raise NearError("vegetation.near_layers[%d].density = %r: %g..%g (vanilla %g; %g is the densest layer in the game, "
                                "the instance buffer holds 0x780 per patch)" % (ch, d, DENSITY_MIN, dmax, V["Density"], dmax))
            L["Density"] = float(d)
        elif ds != 1.0:
            want = V["Density"] * ds
            L["Density"] = round(min(dmax, max(DENSITY_MIN, want)), 4)
            if want > dmax + 1e-6:
                notes.append("channel %d density %g limited to vanilla's maximum %g" % (ch, want, dmax))
        if "offset_radius" in p:
            o = p["offset_radius"]
            if not 0 <= o <= omax:
                raise NearError("vegetation.near_layers[%d].offset_radius = %r: 0..%g (vanilla's largest)" % (ch, o, omax))
            L["OffsetRadius"] = float(o)
        # the camera must stay inside the patch window: widen PatchMapWidth when the range outgrows it
        while window_radius(L) < COVER_MIN * L["Range"] and L["PatchMapWidth"] < WIDTH_MAX:
            L["PatchMapWidth"] += 1
        if window_radius(L) < COVER_MIN * L["Range"] - 1e-6:
            raise NearError("channel %d: range %g m needs a patch window of %g m radius (x%g); PatchMapWidth %d x %g m patches reach "
                            "only %g m and %d is the engine's largest map width" % (
                                ch, L["Range"], COVER_MIN * L["Range"], COVER_MIN, L["PatchMapWidth"], 128 * 2.0 ** (L["PatchLod"] - 7),
                                window_radius(L), WIDTH_MAX))
        if L["PatchMapWidth"] != V["PatchMapWidth"]:
            notes.append("channel %d: PatchMapWidth %d -> %d for range %g" % (ch, V["PatchMapWidth"], L["PatchMapWidth"], L["Range"]))
    if ds < 1.0:
        thin = [L["Channel"] for L, V in zip(new, van) if L["Channel"] in GROUND_COVER and L["Density"] < V["Density"] - 1e-6]
        if thin:
            notes.append("density_scale %g also thins the ground-cover channels %s (grass / dry brush: bare, grey-looking slopes); "
                         "set them back with near_layers {\"<ch>\": {\"density\": vanilla}} or keep the scale at 1" % (ds, thin))
    tot, van_tot = (sum(L["PatchMapWidth"] ** 2 for L in x) for x in (new, van))
    if tot > van_tot * WIDTH_BUDGET:
        raise NearError("the near layers need %d patch-map cells (vanilla %d); the budget is %d (x%g: every cell is a patch map slot and "
                        "0x780 entries of the shared instance buffer). Lower the ranges" % (tot, van_tot, int(van_tot * WIDTH_BUDGET), WIDTH_BUDGET))
    return new, notes


def patch(data, layers):
    """vegetation.vegetationinfo bytes with the 12 near layer records replaced by `layers` (resolve_near's output)."""
    van = vanilla_layers()
    out = bytearray(data)
    for L, V in zip(layers, van):
        rec = bytes(data[V["offset"]:V["offset"] + REC.size])
        assert rec == REC.pack(*[V[k] for k in FIELDS]), "vegetation.vegetationinfo is not the file this table was built from (channel %d)" % V["Channel"]
        out[V["offset"]:V["offset"] + REC.size] = REC.pack(*[L[k] for k in FIELDS])
    return bytes(out)


def main(argv):
    if argv[:1] == ["build"]:
        build()
    elif argv[:1] == ["show"]:
        for L in vanilla_layers():
            print("channel %2d  lod %d x %d  window radius %6.1f m  range %6.1f  density %4.2f  offset %.3f  end fade %.2f" % (
                L["Channel"], L["PatchLod"], L["PatchMapWidth"], window_radius(L), L["Range"], L["Density"], L["OffsetRadius"], L["EndFadeRange"]))
    elif argv[:1] == ["patch"] and len(argv) == 3:
        layers, notes = resolve_near(json.load(open(argv[2])))
        d = os.path.join(argv[1], "climate")
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "vegetation.vegetationinfo"), "wb").write(patch(open(VEG_INFO, "rb").read(), layers))
        print("patched", d, *notes, sep="\n  ")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
