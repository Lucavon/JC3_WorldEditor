"""What each terrain material spawns: VegetationIndex[material * 8 + k] -> set -> ProbabilityBuffer per channel
(docs/terrain.md "Near vegetation", "Tree species"). Channel 0 = trees.

Usage: python tools/re/veg_sets.py <material> [<material> ...]        per variant k: set and filled slots per channel
       python tools/re/veg_sets.py --trees <material> [<material> ...] channel 0 objects by species label (slots summed over k)
       python tools/re/veg_sets.py --species WORD [--min 40]           materials whose trees match WORD (e.g. cypress, snow, pine)
       python tools/re/veg_sets.py --objects <name_hash> [...]         species label of vegetation objects (e.g. TREES_FOREST)
Species label = the object's destruction effect (`dest_tree_lg_cypress_01`, ...): model names are only stored as hashes
(`Model.ModelFilenameHash`, not in the filelists), the effect paths are plain strings in the config. A proxy, not the model.
"""
import collections
import os
import re
import sys

WS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
from avadf import AdfFile, decode_instance  # noqa: E402

VEG_INFO = os.path.join(WS, "extracted", "veg_patch1", "climate", "vegetation.vegetationinfo")


def hashlittle(data, initval=0):
    """Jenkins lookup3 hashlittle (same as tab_find.py)."""
    M = 0xffffffff
    rot = lambda x, k: ((x << k) | (x >> (32 - k))) & M  # noqa: E731
    length = len(data)
    a = b = c = (0xdeadbeef + length + initval) & M
    i = 0
    while length > 12:
        a = (a + int.from_bytes(data[i:i + 4], "little")) & M
        b = (b + int.from_bytes(data[i + 4:i + 8], "little")) & M
        c = (c + int.from_bytes(data[i + 8:i + 12], "little")) & M
        a = (a - c) & M; a ^= rot(c, 4); c = (c + b) & M
        b = (b - a) & M; b ^= rot(a, 6); a = (a + c) & M
        c = (c - b) & M; c ^= rot(b, 8); b = (b + a) & M
        a = (a - c) & M; a ^= rot(c, 16); c = (c + b) & M
        b = (b - a) & M; b ^= rot(a, 19); a = (a + c) & M
        c = (c - b) & M; c ^= rot(b, 4); b = (b + a) & M
        length -= 12
        i += 12
    if length == 0:
        return c
    tail = data[i:] + b"\0" * 12
    a = (a + int.from_bytes(tail[0:4], "little")) & M
    b = (b + int.from_bytes(tail[4:8], "little")) & M
    c = (c + int.from_bytes(tail[8:12], "little")) & M
    c ^= b; c = (c - rot(b, 14)) & M; a ^= c; a = (a - rot(c, 11)) & M; b ^= a; b = (b - rot(a, 25)) & M
    c ^= b; c = (c - rot(b, 16)) & M; a ^= c; a = (a - rot(c, 4)) & M; b ^= a; b = (b - rot(a, 14)) & M
    c ^= b; c = (c - rot(b, 24)) & M
    return c


def load():
    adf = AdfFile.load(VEG_INFO)
    return decode_instance(adf, adf.instances[0], adf.type_library())


def effect_names():
    """hashlittle(path) -> short effect name for every .effc path string in the config."""
    data = open(VEG_INFO, "rb").read()
    out = {}
    for m in re.finditer(rb"[\x20-\x7e]{8,}", data):
        s = m.group().decode()
        if s.endswith(".effc"):
            out[hashlittle(s.encode())] = s.rsplit("/", 1)[-1][:-5]
    return out


def species(obj, eff):
    e = obj["Effects"]
    for k in ("BreakEffect", "CollideEffect", "PassThroughEffect", "FastThroughEffect"):
        if e[k] in eff:
            return eff[e[k]]
    return "?"


def channels(world, set_index):
    """{channel: filled slots of 64} for one set (zone 0)."""
    s = world["VegetationZones"][0]["VegetationSets"][set_index]
    out = {}
    for ch, pb in enumerate(s["ProbabilityBuffer"]):
        n = sum(1 for v in pb["Buffer"] if v >= 0)
        if n:
            out[ch] = n
    return out


def material_trees(world, eff, m):
    """Channel 0 slots of material m over its 8 variants, by species label."""
    objs, vi, sets = world["VegetationObjects"], world["VegetationIndex"], world["VegetationZones"][0]["VegetationSets"]
    c = collections.Counter()
    for k in range(8):
        si = vi[m * 8 + k]["VegetationSetIndex"]
        if si >= 0:
            for i in sets[si]["ProbabilityBuffer"][0]["Buffer"]:
                if i >= 0:
                    c[species(objs[i], eff)] += 1
    return c


def main(argv):
    w = load()
    if argv and argv[0] == "--trees":
        eff = effect_names()
        for m in (int(a) for a in argv[1:]):
            print(f"{m:5d}  " + ", ".join(f"{s} {n}" for s, n in material_trees(w, eff, m).most_common()))
        return
    if argv and argv[0] == "--species":
        word, mn = argv[1], int(argv[argv.index("--min") + 1]) if "--min" in argv else 40
        eff = effect_names()
        rows = []
        for m in range(1024):
            c = material_trees(w, eff, m)
            hit = sum(n for s, n in c.items() if word in s)
            if hit >= mn:
                rows.append((hit, m, c))
        for hit, m, c in sorted(rows, reverse=True):
            print(f"{m:5d}  {word} slots {hit:3d}  " + ", ".join(f"{s} {n}" for s, n in c.most_common(4)))
        return
    if argv and argv[0] == "--objects":
        eff = effect_names()
        by = {o["NameHash"]: o for o in w["VegetationObjects"]}
        for h in (int(a) for a in argv[1:]):
            print(f"{h:10d}  {species(by[h], eff) if h in by else 'not in config'}")
        return
    vi = w["VegetationIndex"]
    for m in (int(a) for a in argv):
        parts = []
        for k in range(8):
            si = vi[m * 8 + k]["VegetationSetIndex"]
            if si < 0:
                parts.append(f"k{k}:-")
                continue
            ch = channels(w, si)
            parts.append(f"k{k}:s{si}[" + " ".join(f"c{c}={n}" for c, n in sorted(ch.items())) + "]")
        print(f"{m:5d}  " + "  ".join(parts))


if __name__ == "__main__":
    main(sys.argv[1:])
