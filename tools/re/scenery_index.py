"""Vanilla template index for the O3 scenery kinds (decal, AO volume, effect emitter, speaker): one vanilla node per key value.

Usage (from workspace/):
  python tools/re/scenery_index.py build          scan every vanilla location .blo / .bl (14 processes, ~1 min)
                                                  -> build/cache/scenery_index.json (generated, not in git)
  python tools/re/scenery_index.py show [CLASS]   key values by use
  python tools/re/scenery_index.py schema        tools/editor/schema/kinds/{decal,ao_volume,effect,speaker}.json

Keys: CStaticDecalObject = diffuse_texture (string), CEffectPointEmitter = effect (hash of the .effc path, resolved through
build/assets.db), CSpeaker = name (the vanilla speaker preset: its sound_object alias and settings come with it),
CAOVolumeObject = name. Per key: the number of vanilla nodes and the chosen template = a node that is a top-level object
(a child of the .blo root) if any exists, then the one with the fewest children, base game before DLC: {"file": location
path, "ext": ".nl" | ".bl", "oid": "<a>:<b>" (CFFF8405), "children": n}.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rtpc  # noqa: E402
from asset_catalog import hashlittle  # noqa: E402

WS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
OUT = os.path.join(WS, "build", "cache", "scenery_index.json")
CLASS, NODE_ID, NAME = 0x1473B179, 0xCFFF8405, 0xD31AB684
DIFFUSE, EFFECT = hashlittle(b"diffuse_texture"), hashlittle(b"effect")
CLASSES = {b"CStaticDecalObject": DIFFUSE, b"CEffectPointEmitter": EFFECT, b"CSpeaker": NAME, b"CAOVolumeObject": NAME}


def key_of(n, kh):
    v = n.get(kh)
    if v is None:
        return None
    if kh == EFFECT:
        return "%08X" % (int.from_bytes(v[:4], "little"))
    return v.split(b"\0")[0].decode("latin-1")


def oid(n):
    v = n.get(NODE_ID)
    if not v:
        return None
    a, b = int.from_bytes(v[:4], "little"), int.from_bytes(v[4:8], "little") & 0xFFFF
    return "%08X:%04X" % (a, b)


def scan_blo(d, f, ext, out):
    root = rtpc.parse(d)
    top = {id(c) for c in root.children}
    for n, _ in rtpc.walk(root):
        cls = n.get(CLASS)
        if cls not in CLASSES:
            continue
        k = key_of(n, CLASSES[cls])
        o = oid(n)
        if k is None or o is None:
            continue
        rank = (0 if id(n) in top else 1, f.startswith("dlc/"), len(n.children))
        e = out.setdefault(cls.decode(), {}).setdefault(k, {"n": 0})
        e["n"] += 1
        if "t" not in e or rank < tuple(e["rank"]):
            e.update(rank=list(rank), t={"file": f, "ext": ext, "oid": o, "children": len(n.children),
                                         "top": id(n) in top})


def work(arg):
    import r5_census as R
    loc, rows = arg
    top, handles = R.G["top"], R.G["h"]
    f, out = loc["file"], {}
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
                scan_blo(b.read(*m), f, ext, out)
            elif ext == ".bl":
                d = b.read(0, b.total)
                if d[:4] == b"RTPC":
                    scan_blo(d, f, ext, out)
    except Exception as e:  # noqa: BLE001
        return {"err": (f, repr(e))}
    return {"out": out}


def build():
    import collections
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
    tot, errs, t0 = {}, [], time.time()
    with mp.Pool(14, initializer=R.init_worker, initargs=(top,)) as pool:
        for r in pool.imap_unordered(work, args, chunksize=2):
            if "err" in r:
                errs.append(r["err"])
                continue
            for cls, keys in r["out"].items():
                c = tot.setdefault(cls, {})
                for k, e in keys.items():
                    t = c.setdefault(k, {"n": 0})
                    t["n"] += e["n"]
                    if "t" not in t or tuple(e["rank"]) < tuple(t["rank"]):
                        t["rank"], t["t"] = e["rank"], e["t"]
    names = dict(con.execute("SELECT hash, name FROM name"))
    for k, e in tot.get("CEffectPointEmitter", {}).items():
        e["path"] = names.get(int(k, 16))
        if e["path"] is None:
            r = con.execute("SELECT name FROM bentry WHERE name_hash = ? LIMIT 1", (int(k, 16),)).fetchone()
            e["path"] = r[0] if r else None
    for c in tot.values():
        for e in c.values():
            e.pop("rank", None)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump({"format": 1, "classes": tot}, open(OUT, "w"), indent=0)
    print("%s: %s in %.0f s, %d errors %s" % (OUT, {c: len(v) for c, v in tot.items()}, time.time() - t0, len(errs), errs[:3]))


def load():
    """The index ({class: {key: {"n", "t", ["path"]}}}); built on first use."""
    if not os.path.exists(OUT):
        build()
    return json.load(open(OUT))["classes"]


STREAMING = [
    {"name": "location", "type": "string", "optional": True, "group": "Streaming", "advanced": True,
     "tooltip": "Location (streamed set of objects) this one goes to; absent = the layer's locations.props (see prop)."},
    {"name": "location_grid", "type": "float", "unit": "m", "optional": True, "min": 64, "max": 4096, "slider": [128, 1024],
     "step": 64, "group": "Streaming", "advanced": True, "tooltip": "Split into grid cells: the location name gets the suffix "
     "_<ix>x<iz> of the cell it stands in (see prop)."},
    {"name": "near_distance", "type": "float", "unit": "m", "optional": True, "min": 50, "max": 10000, "slider": [200, 3000],
     "step": 10, "group": "Streaming", "advanced": True, "tooltip": "Near load distance of its location (see prop); vanilla "
     "median 670 m."}]


def schema(kinds_dir):
    """Write tools/editor/schema/kinds/{decal,ao_volume,effect,speaker}.json from the index (options = vanilla key values by
    use) and the writer's settings (objects_place.SCENERY / SCENERY_PROPS)."""
    import objects_place as op
    idx = load()

    def opts(cls, label=lambda k, e: k):
        return [{"value": k if cls != "CEffectPointEmitter" else e["path"], "label": "%s (%d)" % (label(k, e), e["n"])}
                for k, e in sorted(idx[cls].items(), key=lambda kv: -kv[1]["n"])
                if cls != "CEffectPointEmitter" or e.get("path")]
    stem = lambda p: p.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    common = [{"name": "ground", "type": "bool", "default": True, "tooltip": "true: world y = terrain height + the chain's y."},
              {"name": "size", "type": "vec3", "unit": "m", "optional": True, "min": 0.01, "max": 1000,
               "tooltip": "Scale of the object's matrix along its own X, Y, Z (vanilla stores the size there). Absent = the "
                          "vanilla template's own."},
              {"name": "enabled", "type": "bool", "optional": True, "default": True,
               "tooltip": "Starts enabled (the writer sets 1: a standalone object has no event that would enable it)."}]
    raw = {"name": "rtpc", "type": "dict", "optional": True, "advanced": True,
           "tooltip": "Raw override of any other property of the node {name or 8-digit hash: number} (table: "
                      "schema/vanilla/<Class>.json)."}
    kinds = {
        "decal": ("Decal (CStaticDecalObject)",
                  "A projected decal (graffiti, dirt, cracks, road markings, stencils) copied from a vanilla decal that uses "
                  "the chosen texture, with its textures shipped in the bundle. It projects along its own Y axis: lying flat "
                  "by default; tilt it 90 for a wall. Vanilla: 43,969 decals in 923 locations. objects_place.py.",
                  [{"name": "texture", "type": "enum", "default": op.SCENERY["decal"][2], "options":
                    opts("CStaticDecalObject", lambda k, e: stem(k)),
                    "tooltip": "Diffuse texture (vanilla decal uses in brackets); its normal / gloss / mask textures and "
                               "weights come from the vanilla decal that uses it."},
                   {"name": "visible", "type": "bool", "optional": True, "default": True,
                    "tooltip": "Drawn (35 % of vanilla decals start hidden and appear on an event; ours have none)."},
                   {"name": "color", "type": "vec3", "unit": "rgb 0-255", "optional": True, "tooltip":
                    "Tint (vanilla: 127,127,127 for 74 %)."},
                   {"name": "diffuse_weight", "type": "float", "optional": True, "min": 0, "max": 1, "slider": [0, 1],
                    "tooltip": "Strength of the colour (vanilla 1.0 for 50 %, 0.8, 0.5)."},
                   {"name": "normal_weight", "type": "float", "optional": True, "min": 0, "max": 20, "slider": [0, 10],
                    "tooltip": "Strength of the relief (vanilla 0 for 44 %, 1, 10)."},
                   {"name": "fade_begin", "type": "float", "unit": "m", "optional": True, "min": 0, "max": 2000,
                    "slider": [10, 500], "tooltip": "Distance where it starts to fade out (vanilla 100 for 71 %, 80, 300)."},
                   {"name": "fade_end", "type": "float", "unit": "m", "optional": True, "min": 0, "max": 2000,
                    "slider": [10, 600], "tooltip": "Distance where it is gone (vanilla 125 for 70 %, 170, 400)."}]),
        "ao_volume": ("AO volume / rain occluder (CAOVolumeObject)",
                      "An ambient-occlusion box: darkens what is inside (under eaves, porches, in rooms); with rain_occluder "
                      "it is also the shelter where rain does not fall. Copied from a vanilla preset. Vanilla: 9,300 in "
                      "837 locations. objects_place.py.",
                      [{"name": "preset", "type": "enum", "default": op.SCENERY["ao_volume"][2],
                        "options": opts("CAOVolumeObject"), "tooltip": "Vanilla AO volume the settings come from."},
                       {"name": "falloff", "type": "float", "optional": True, "min": 0, "max": 10, "slider": [0, 4],
                        "tooltip": "Edge falloff (vanilla 2 for 39 %, 1.2, 1, 0.5)."},
                       {"name": "max_ao", "type": "float", "optional": True, "min": 0, "max": 1, "slider": [0, 1],
                        "tooltip": "Darkest occlusion (vanilla 0.2, 0.4, 0.5, 1)."},
                       {"name": "rain_occluder", "type": "bool", "optional": True,
                        "tooltip": "Also blocks rain inside the box (vanilla on for 84 %)."}]),
        "effect": ("Effect emitter (CEffectPointEmitter)",
                   "A particle / sound effect (fire, smoke, steam, sparks, dust, birds, splashes) copied from a vanilla "
                   "emitter of that effect; the .effc and its textures are shipped. Vanilla: 934,920 emitters, 577 effects. "
                   "Many vanilla effects are destruction bursts that only play once. objects_place.py.",
                   [{"name": "effect", "type": "enum", "default": op.SCENERY["effect"][2],
                     "options": opts("CEffectPointEmitter", lambda k, e: e["path"][len("effects/"):-5]),
                     "tooltip": "Effect file (vanilla emitters in brackets)."},
                    {"name": "play", "type": "bool", "optional": True, "default": True,
                     "tooltip": "Play when enabled (play_on_enabled; the writer sets 1, vanilla 12 % because most start "
                                "on events)."},
                    {"name": "play_count", "type": "int", "optional": True, "min": -1, "max": 100,
                     "tooltip": "-1 = loop forever (vanilla 99.8 %), n = n times."},
                    {"name": "retrigger_time", "type": "float", "unit": "s", "optional": True, "min": 0, "max": 60,
                     "tooltip": "Delay before it plays again (vanilla 0)."}]),
        "speaker": ("Speaker (CSpeaker)",
                    "An ambient sound source (light buzz, AC hum, flies, creaking, tunnel reverb ...) copied from a "
                    "vanilla speaker preset with its global sound alias. Vanilla: 54,588 speakers, 164 presets. "
                    "objects_place.py.",
                    [{"name": "sound", "type": "enum", "default": op.SCENERY["speaker"][2], "options": opts("CSpeaker"),
                      "tooltip": "Vanilla speaker preset (its sound and settings)."},
                     {"name": "energy", "type": "float", "optional": True, "min": 0, "max": 20, "slider": [0, 10],
                      "tooltip": "Loudness / reach (vanilla 1 for 68 %, 8, 6, 5)."},
                     {"name": "one_shot", "type": "bool", "optional": True, "tooltip": "Play once (vanilla 3 %)."},
                     {"name": "fade_in_time", "type": "float", "unit": "s", "optional": True, "min": 0, "max": 10,
                      "tooltip": "Fade in (vanilla 0, 0.1, 0.5)."},
                     {"name": "fade_out_time", "type": "float", "unit": "s", "optional": True, "min": 0, "max": 10,
                      "tooltip": "Fade out (vanilla 0, 2, 0.1, 1)."}]),
    }
    for kind, (label, tip, props) in kinds.items():
        allp = props[:1] + common + props[1:] + [raw] + STREAMING
        s = '{\n  "label": %s,\n  "tooltip": %s,\n  "props": [\n%s\n  ]\n}\n' % (
            json.dumps(label), json.dumps(tip), ",\n".join("    " + json.dumps(p, ensure_ascii=False) for p in allp))
        json.loads(s)
        open(os.path.join(kinds_dir, kind + ".json"), "w", encoding="utf-8", newline="\n").write(s)
        print(kind, len(props[0]["options"]), "options")


def main(argv):
    if argv[:1] == ["build"]:
        build()
    elif argv[:1] == ["schema"]:
        schema(argv[1] if len(argv) > 1 else os.path.join(WS, "tools", "editor", "schema", "kinds"))
    elif argv[:1] == ["show"]:
        idx = load()
        for c, keys in idx.items():
            if len(argv) > 1 and c != argv[1]:
                continue
            print("==", c, len(keys))
            for k, e in sorted(keys.items(), key=lambda kv: -kv[1]["n"])[:40]:
                print("  %6d %s %s" % (e["n"], k, e.get("path") or ""), e["t"])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
