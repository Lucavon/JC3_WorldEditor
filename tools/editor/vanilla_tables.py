"""Vanilla value tables for the editor: observed values + counts per property of every RTPC class, plus the decoded
settings tables (road sizes / looks / presets, music tracks) and enums (docs: tools/editor/schema/vanilla/README.md).

Usage (from workspace/):
  python tools/editor/vanilla_tables.py ensure     make schema/vanilla/ if it is missing or older than its inputs (what every
                                                   consumer calls: build.py, leak_check.py, the Godot editor)
  python tools/editor/vanilla_tables.py            regenerate it now (from build/r9/r9_prophist.pkl, made by prophist.py when
                                                   missing, + the live archives in build/assets.db)
  python tools/editor/vanilla_tables.py --no-game  only the class tables (no archives, no PDB)

The output is NOT in git (tools/editor/schema/vanilla/ is ignored except its README); ensure() rebuilds it. Inputs: the pickle
(tools/editor/prophist.py: build/assets.db + build/r5_census/locations.csv), build/assets.db, ghidra-projects/out/hashdict.tsv
(names; tools/re/hash_names.py), this script and schema/vanilla_src/terrain.json (hand-written source of tables/terrain.json).
"""
import json
import os
import pickle
import shutil
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
OUT = os.path.join(HERE, "schema", "vanilla")
SRC = os.path.join(HERE, "schema", "vanilla_src")
PKL = os.path.join(WS, "build", "r9", "r9_prophist.pkl")
ASSETS_DB = os.path.join(WS, "build", "assets.db")
HASHDICT = os.path.join(WS, "ghidra-projects", "out", "hashdict.tsv")
sys.path.insert(0, os.path.join(WS, "tools", "re"))

TOP = 24                                 # values kept per property (most frequent first)
TYPES = {0: "none", 1: "int", 2: "float", 3: "string", 4: "vec2", 5: "vec3", 6: "vec4", 8: "mat4", 9: "int_list",
         10: "float_list", 11: "byte_list", 13: "objectid", 14: "events"}
LISTS = (9, 10, 11, 14)

# Names the audits proved (hashlittle of the name, checked) for hashes hashdict.tsv does not know.
EXTRA_NAMES = ["no_large_vehicles", "fow_warning_text", "disable_fow_mission_name", "north_of_the_wall"]


def load_names():
    from asset_catalog import hashlittle
    names = {}
    p = os.path.join(WS, "ghidra-projects", "out", "hashdict.tsv")
    for line in open(p, encoding="latin-1"):
        q = line.rstrip("\n").split("\t")
        if len(q) >= 2:
            try:
                names[int(q[0], 16)] = q[1]
            except ValueError:
                pass
    for s in EXTRA_NAMES:
        names[hashlittle(s.encode())] = s
    return names


def decode(t, v):
    """JSON value of one histogram key (pickle key = raw bytes; lists/matrices are stored as (len,) / ("m",))."""
    if isinstance(v, tuple):
        return {"len": v[0]} if v[0] != "m" else "mat4"
    if t == 1:
        return struct.unpack("<i", v)[0]
    if t == 2:
        f = struct.unpack("<f", v)[0]
        return float("%.7g" % f)
    if t == 3:
        return v.decode("latin-1")
    if t in (4, 5, 6):
        return [float("%.7g" % x) for x in struct.unpack("<%df" % (len(v) // 4), v)]
    if t == 13:
        a, b = struct.unpack("<II", v)
        return "%08X:%d" % (a, b)
    return repr(v)


def class_table(cls, props, names):
    nodes = max(p[0] for p in props.values())
    out = {}
    for (h, t), (n, locs, vals) in sorted(props.items(), key=lambda kv: (-kv[1][0], kv[0][0])):
        name = names.get(h) or "%08X" % h
        items = sorted(vals.items(), key=lambda kv: (-kv[1], repr(kv[0])))      # ties: by value, so the output depends only on the counts
        e = {"hash": "%08X" % h, "type": TYPES.get(t, str(t)), "n": n, "locations": locs, "distinct": len(items)}
        if n < nodes:
            e["partial"] = True                           # the property is absent from some nodes of the class
        if t == 13 or (t == 1 and name.endswith("_hash")):
            e["distinct"] = len(items)
        shown = items[:TOP]
        if t != 13 or len(items) <= 4:                    # object ids are unique per node: no values
            e["values"] = [{"v": decode(t, k), "n": c} for k, c in shown]
            e["other"] = sum(c for _, c in items[TOP:])
        if len(items) >= 2000:
            e["distinct_capped"] = True                   # the scan keeps 2,000 distinct values per property
        if t in (1, 2) and items:
            nums = [decode(t, k) for k, _ in items]
            e["min"], e["max"] = min(nums), max(nums)
            if t == 1 and set(nums) <= {0, 1}:
                e["hint"] = "bool"
            elif t == 1 and len(items) <= 12:
                e["hint"] = "enum"
        if len(items) == 1 and n == nodes:
            e["constant"] = True
        out[name] = e
    return {"format": 1, "class": cls, "nodes": nodes, "properties": out}


# ---------------------------------------------------------------- settings tables
def tree(n, names, depth=0, key=None):
    """RTPC node -> dict of decoded properties (+ "children" when depth allows)."""
    def val(t, v):
        if t == 1:
            return struct.unpack("<i", v)[0]
        if t == 2:
            return float("%.7g" % struct.unpack("<f", v)[0])
        if t == 3:
            return v.decode("latin-1")
        if t in (4, 5, 6):
            return [float("%.7g" % x) for x in struct.unpack("<%df" % (len(v) // 4), v)]
        if t == 11:
            return list(v[4:])
        if t == 13:
            return "%08X:%d" % struct.unpack("<II", v)
        if t == 14:
            return {"events": struct.unpack_from("<I", v)[0]}
        return repr(v)
    d = {}
    for h, t, v in n.props:
        d[names.get(h) or "%08X" % h] = val(t, v)
    return d


def settings_tables(names):
    import rtpc
    from asset_catalog import hashlittle
    from asset_closure import Store
    from location_clone import DB
    st = Store(DB)

    def root(path):
        _, _, d = st.read(path)
        return rtpc.parse(d)
    tabs = {}
    # road_logic.bin: 6 size classes (id = CRoadObject.size)
    logic = root("settings/road_logic.bin").children[0]
    sizes = sorted((tree(c, names) for c in logic.children), key=lambda r: r["id"])
    for r in sizes:
        r.pop("tunnel_material_id", None)
        r.pop("material_id", None)
    tabs["road_size"] = {"about": "settings/road_logic.bin: CRoadObject.size classes; width in m (rendered half-width = width x 0.5 x "
                         "_width_scale), runoff_width m, num_lanes, traffic_interval (spawn spacing; /traffic_scalar). "
                         "Graph LaneCount/LaneWidth derive from it (R9_roads).", "rows": sizes}
    # road_rendering.bin: node name hash = hashlittle("road_<N>") = CRoadObject.visual_type N
    rend = root("settings/road_rendering.bin").children[0]
    byhash = {hashlittle(("road_%d" % i).encode()): i for i in range(64)}
    rows = []
    for c in rend.children:
        r = tree(c, names)
        r["visual_type"] = byhash.get(c.name, "%08X" % c.name)
        rows.append(r)
    rows.sort(key=lambda r: (isinstance(r["visual_type"], str), r["visual_type"]))
    tabs["road_visual"] = {"about": "settings/road_rendering.bin: the road looks (CRoadObject.visual_type = N of node road_<N>): "
                           "textures, layer_count, marking fields (lane count, edge/centre index, line width), fade.", "rows": rows}
    pres = root("settings/road_presets.bin").children[0]
    rows = [tree(c, names) for c in pres.children]
    rows.sort(key=lambda r: r["name"])
    tabs["road_presets"] = {"about": "settings/road_presets.bin: Avalanche's editor road presets (visual_type + road_size + per-point "
                            "layer2/3/4 ranges + junction model). The natural road picker.", "rows": rows}
    dec = root("settings/roaddecorationtypes.bin")
    tabs["road_decoration"] = {"about": "settings/roaddecorationtypes.bin: decoration sets (CRoadObject.decoration_set): lamps / guard "
                               "rails spawned along a road at runtime.",
                               "tree": [{**tree(c, names), "children": [tree(k, names) for k in c.children]} for c in dec.children]}
    music = root("global/global_music.blo")
    rows = []
    for c, _ in rtpc.walk(music):
        d = tree(c, names)
        if d.get("_class") == "CMusicTrack":
            rows.append(d)
    rows.sort(key=lambda r: r.get("name", ""))
    tabs["music_tracks"] = {"about": "global/global_music.blo: the CMusicTrack objects (CRegion/CProvince music_track, "
                            "combat_music_track, heat_music_track hold their _object_id).", "rows": rows}
    return tabs


def enums(pdb=None):
    """Enums by name from the official PDB of the retail exe (pdb_types.py; it has the retail values, e.g. ESettlementType
    RESEARCH_HUB / WEATHER_STATION the May build lacks), else the May PDB, else the committed copy schema/vanilla_src/enums.json
    (made from the official PDB by setup_vanilla.py make-names) on a PC without PDBs; {name: {label: value}}."""
    want = ["CPhysicsGameObject::EGrapplingMode", "CRestartPoint::ERestartPointType", "CRigidObject::RigidObject_Type",
            "CRoad::ERoadType", "CRoad::ERoadValidStatus", "CRoad::ESpeedLimit", "CRoad::ETrafficFlags",
            "CRoad::ETraverseType", "NRevolution::ESettlementType", "NGraphicsEngine::ELightVolume", "NRevolution::EChaosType"]
    pdb = pdb or next((p for p in (os.path.join(WS, n) for n in ("JustCause3_final.pdb",))
                       if os.path.exists(p)), None)
    out = {}
    if pdb is None:
        src = os.path.join(SRC, "enums.json")
        return json.load(open(src, encoding="utf-8"))["enums"] if os.path.exists(src) else out
    for name in want:
        r = subprocess.run([sys.executable, os.path.join(WS, "tools", "re", "pdb_types.py"), pdb, "^" + name + "$"],
                           capture_output=True, text=True, cwd=WS)
        vals = {}
        for line in r.stdout.splitlines():
            line = line.strip().rstrip(",")
            if " = " in line and not line.startswith(("enum", "}")):
                k, v = line.split(" = ")
                try:
                    vals[k] = int(v)
                except ValueError:
                    pass
        if vals:
            out[name] = vals
    return out


# "<Class>.<property>" -> enum name in enums.json (value = the property's int); hand-picked from the audits
BINDINGS = {
    "CRigidObject.type": "CRigidObject::RigidObject_Type", "CRoadObject.traverse_type": "CRoad::ETraverseType",
    "CRoadObject.speed_limit": "CRoad::ESpeedLimit", "CRoadObject.road_type": "CRoad::ERoadType",
    "CRoadObject.valid": "CRoad::ERoadValidStatus", "CRestartPoint.restart_point_type": "CRestartPoint::ERestartPointType",
    "CDynamicLightObject.volumetric_mode": "NGraphicsEngine::ELightVolume",
}


def wjson(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
        f.write("\n")


def _mtime(p):
    return os.path.getmtime(p) if os.path.exists(p) else 0.0


def ensure(verbose=True):
    """Make schema/vanilla/ when missing or older than its inputs; True if it had to be (re)generated."""
    say = print if verbose else (lambda *a, **k: None)
    stamp = os.path.join(OUT, "index.json")
    if not os.path.exists(ASSETS_DB):
        raise SystemExit("vanilla tables: %s missing; run  python tools/re/asset_catalog.py build  first" % ASSETS_DB)
    if not os.path.exists(HASHDICT):
        if os.path.exists(os.path.join(WS, "..", "JustCause3.exe")):
            say("vanilla tables: building the hash dictionary (tools/re/hash_names.py) ...")
            import setup_vanilla
            setup_vanilla.build_hashdict(HASHDICT)      # exe strings + tools/re/prop_names.txt (+ the official PDB when present)
        else:
            say("vanilla tables: no hash dictionary (%s): property names stay hex" % HASHDICT)
    if not os.path.exists(PKL) or _mtime(PKL) < max(_mtime(ASSETS_DB), _mtime(os.path.join(HERE, "prophist.py"))):
        say("vanilla tables: counting property values over all vanilla locations (tools/editor/prophist.py, ~30 s) ...")
        subprocess.run([sys.executable, os.path.join(HERE, "prophist.py"), PKL], check=True, cwd=WS)
    inputs = [PKL, ASSETS_DB, HASHDICT, os.path.abspath(__file__), os.path.join(SRC, "terrain.json")]
    if os.path.exists(stamp) and _mtime(stamp) >= max(_mtime(p) for p in inputs):
        return False
    say("vanilla tables: generating %s ..." % OUT)
    main([])
    return True


def main(argv):
    if argv[:1] == ["ensure"]:
        ensure()
        return
    names = load_names()
    pkl = pickle.load(open(PKL, "rb"))
    index = {}
    for cls, props in sorted(pkl.items()):
        if not props:
            continue
        t = class_table(cls, props, names)
        wjson(os.path.join(OUT, cls + ".json"), t)
        index[cls] = t["nodes"]
    print("%d class tables" % len(index))
    extra = {}
    if "--no-game" not in argv:
        for name, tab in settings_tables(names).items():
            wjson(os.path.join(OUT, "tables", name + ".json"), dict(format=1, **tab))
            extra[name] = len(tab.get("rows") or tab.get("tree"))
        en = enums()
        if en:
            wjson(os.path.join(OUT, "enums.json"), {"format": 1, "about": "enums from the official PDB of the retail exe (or the "
                                                    "May-2016 PDB, or schema/vanilla_src/enums.json; see enums()); "
                                                    "bindings: '<Class>.<property>' -> enum",
                                                    "enums": en, "bindings": BINDINGS})
    if os.path.exists(os.path.join(SRC, "terrain.json")):
        shutil.copyfile(os.path.join(SRC, "terrain.json"), os.path.join(OUT, "tables", "terrain.json"))
    wjson(os.path.join(OUT, "index.json"), {"format": 1, "classes": index, "tables": extra})
    print("tables:", extra)


if __name__ == "__main__":
    main(sys.argv[1:])
