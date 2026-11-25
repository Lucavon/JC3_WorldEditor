"""Live spawn slot file (LS, docs/live-spawn.md): one placed prop as a spawnable entity bundle, for the editor's instant placement.

  python tools/editor/live_ee.py <slot> <props.json | -> [--dropzone DIR] [--work DIR]

props.json = the entity's props (the editor sends them on stdin with `-`): asset, with, collision, scale, ... (pose keys are ignored:
the spawn matrix places it). The prop is built by objects_place.py at the origin (yaw 0, no ground snap) exactly as the props step
builds it, and the bundle is written as <dropzone>/editor/entities/jc3mod_live/slot_NNNN.ee: the props bundle's entries (models,
textures, collision, tune files in dependency order) with its .blo renamed to slot_NNNN.epe, the layout of a vanilla .ee
(definition jc3mod_live_NNNN of tools/editor/live_spawn_data.py points at it).

Prints one JSON line: {"ok", "slot", "path", "bytes", "objects": [{"oid", "class", "name", "pos" (local), "nested"}]} (the first
object is the prop, the rest its prefab parts, as in objects.json), or {"ok": false, "error"}.

LO bundles (docs/research/LO_live_objects.md, the DLL's `lo load` / `lo add`):

  python tools/editor/live_ee.py <path.ee> <props.json | -> --ids build --loc LOCATION --index I [--dropzone DIR] [--work DIR]
  python tools/editor/live_ee.py <path.ee> <props.json | -> --ids fresh [--dropzone DIR] [--work DIR]
  python tools/editor/live_ee.py --where PROJECT_DIR [ITEMS.json]   (file or stdin [{"id","layer","props","pos"}] -> {"ok","where":{id: location title}})

The same bundle (built at the origin; resources + <path>.epe) written to <dropzone>/<path.ee> (a VFS path, e.g.
editor/live/<project>/<key>.ee), with the ids its objects will have in the game's object map:
  --ids build  the ids the next build writes for this entity: LOCATION = the location as the builder names it (folder + name,
               e.g. locations/world_locations/jc3mod_island/island_props) and I = the entity's index among that location's
               objects (objects_place.py tags "<LOCATION> <I> <kind>"), so the live object and the built one share their keys;
  --ids fresh  new ids no build uses (tag "jc3mod_live/<random>"): a second copy of the same prop can live next to the first.
  --ids instance  fresh ids whose user-data word is 1 (every objectid of the set and every event token): the engine's
               FixProperties gives such words a new value per load (CEntityResourceLoader) and the DLL's `lo add ... inst` per
               add, so ONE bundle per model serves any number of placed copies, each with its own keys (16 hex digits, as live
               spawn's). Ids outside the set (global sound aliases) keep their 0.
User data stays 0 with build / fresh (as the build's; CEntityResourceLoader only re-words non-zero user data), so `obj get <oid48>`
finds the object. The reply adds "ids" and, for build, "loc" / "index".
"""
import json
import os
import secrets
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
RE = os.path.join(WS, "tools", "re")
for p in (RE, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import live_spawn_data as lsd  # noqa: E402

POSE = {"name", "pos", "yaw", "pitch", "tilt", "roll", "ground", "location", "location_grid", "origin", "parent", "near_distance",
        "far_distance", "persistent"}
DROPZONE = os.path.normpath(os.path.join(WS, "..", "dropzone"))


SCENERY = ("decal", "ao_volume", "effect", "speaker")   # = steps/props.py SCENERY: objects_place's O3 kinds


def spec_object(props):
    """The objects_place spec object of an entity's props, at the origin (the DLL's pose places it). props["kind"] (the editor adds it
    for other kinds than prop): "light" keeps its beam `pitch` (a light setting, not the frame) and drops `distant`, as steps/props.py;
    a scenery kind (decal, AO volume, effect, speaker) keeps its key and size."""
    kind = props.get("kind", "prop")
    if kind == "light":
        o = {k: v for k, v in props.items() if (k not in POSE or k == "pitch") and k not in ("kind", "distant")}
        o.update(kind="light", pos=[0.0, 0.0, 0.0], yaw=0.0)
        return o
    o = {k: v for k, v in props.items() if k not in POSE and k != "kind"}
    if kind in SCENERY:
        o.update(kind=kind, pos=[0.0, 0.0, 0.0], yaw=0.0)
        return o
    if kind != "prop":
        raise ValueError("kind %r is not placed live (prop, light, %s)" % (kind, ", ".join(SCENERY)))
    if not o.get("asset"):
        raise ValueError("the entity has no asset")
    o.update(pos=[0.0, 0.0, 0.0], yaw=0.0)
    return o


def inline_references(ents):
    """LO bundles: entries the props bundle only references (offset 0: a vanilla file the location's .toc / the resident cache supplies,
    e.g. a decal's textures) get their bytes, so `lo load` (CEntityResourceLoader, no .toc) has them; the cache keeps the first copy
    of anything already resident. In place on {name: bytes}."""
    missing = [n for n, d in ents.items() if not d and n.endswith((".ddsc", ".hmddsc"))]
    if not missing:
        return
    from asset_closure import Store
    from objects_place import DB
    st = Store(DB)
    for n in missing:
        _, _, d = st.read(n)
        if d:
            ents[n] = d


def where(project, items):
    """LO: the location title the build writes each entity into (steps/props.py bucket: its `location`, else the layer's props location, plus the
    `location_grid` cell of its world position), for entities the editor places live. items = [{"id", "layer" (layer id), "props", "pos"
    (world)}] -> {id: title}. The project's world layout is configured as a build does (the grid counts cells from the world corner)."""
    from types import SimpleNamespace
    import jc3proj
    import naming
    import worldlayout
    from steps import props as props_step
    proj = jc3proj.Project(project)
    w = proj.world
    worldlayout.configure(w["size"], w["origin"], tuple(w["maps"]), w["pda_size"])
    layers = {l.get("id"): l for l in proj.layers}
    out = {}
    for it in items:
        layer = layers.get(it.get("layer")) or (proj.layers[0] if proj.layers else {})
        names = naming.Names(proj, layer)
        f = {"name": it.get("id", "?"), "props": it.get("props", {}), "world": SimpleNamespace(pos=it["pos"])}
        out[it["id"]] = names.folder + props_step.bucket(f, layer.get("locations", {}).get("props", "island_props"))
    return out, proj


ITEM_HALF = 2.0   # m: an object's extent around its position (objects_place grows a row by the objects' model boxes, then 2 m)


def rows(proj, items, titles):
    """LO: the index row the next build writes for each location that gets live objects outside its built box: the built row's box (the
    last build's index) grown by the items (pos +- ITEM_HALF, then objects_place's 2 m), distances by objects_place.world_entry (half
    diagonal + 500 / + 1000, an item's near_distance / far_distance by stream_settings), never below the built row's. Locations whose
    built box already holds the items are left out. -> {title: {"lo", "hi", "near", "far"}} for `world locbox`."""
    import numpy as np
    import objects_place
    import propfile
    bmeta = proj.meta.get("build", {})
    idx = os.path.join(WS, bmeta.get("out", "build/" + proj.name), "out", *bmeta.get("index", "dlc/w901_scorpiongun/w901_scorpiongun_world.bin").split("/"))
    built = propfile.Reader(open(idx, "rb").read()).node()["children"] if os.path.exists(idx) else {}
    by = {}
    for it in items:
        by.setdefault(titles[it["id"]], []).append(it)
    out = {}
    for t, its in by.items():
        pos = np.array([it["pos"] for it in its], dtype=np.float64)
        ilo, ihi = pos.min(0) - ITEM_HALF, pos.max(0) + ITEM_HALF
        row = built.get(objects_place.HX(t))
        if row is not None:
            v = row["values"]
            blo, bhi = np.array(v["ABFB1DC7"][1]), np.array(v["B37D021F"][1])
            if (ilo >= blo).all() and (ihi <= bhi).all():
                continue
            lo, hi = np.minimum(blo, ilo - 2), np.maximum(bhi, ihi + 2)
        else:
            blo = bhi = None
            lo, hi = ilo - 2, ihi + 2
        ss = objects_place.stream_settings([it.get("props", {}) for it in its], t)
        e = objects_place.world_entry("locations/world_locations/world_roads/region_02_roads", t, lo, hi, 0, ss["near"], ss["far"])
        near, far = e["values"][objects_place.HX("near_load_distance")][1], e["values"][objects_place.HX("far_load_distance")][1]
        if row is not None:
            near = max(near, row["values"][objects_place.HX("near_load_distance")][1])
            far = max(far, row["values"][objects_place.HX("far_load_distance")][1])
        out[t] = {"lo": [round(float(x), 3) for x in lo], "hi": [round(float(x), 3) for x in hi], "near": round(float(near), 2),
                  "far": round(float(far), 2), "built": row is not None}
    return out


def split_loc(loc):
    """"locations/world_locations/jc3mod_island/island_props" -> (folder with its slash, name), as objects_place joins them."""
    loc = loc.strip().replace("\\", "/").rstrip("/")
    if "/" not in loc or loc.startswith("/") or ".." in loc:
        raise ValueError("--loc must be the location's folder + name, e.g. locations/world_locations/jc3mod_island/island_props")
    folder, name = loc.rsplit("/", 1)
    return folder + "/", name


def _retag(loc, new_prefix):
    """objects_place.relink wrapper: the tags of a one-object build ("<loc> 0 <kind>") get `new_prefix` instead of "<loc> 0"."""
    import objects_place
    orig = objects_place.relink
    head = loc + " 0"

    def relink(nodes, tag, *a, **k):
        if tag == head or tag.startswith(head + " "):
            tag = new_prefix + tag[len(head):]
        return orig(nodes, tag, *a, **k)
    return orig, relink


def mark_instance(root, word=1):
    """User-data word `word` on every objectid of the bundle's own set (each node's _object_id / _entity_object_id and every
    reference to one of them) and on every event token (objects_place.relink keeps only the tokens shared inside the set), so the
    engine's FixProperties re-words them per load / per `lo add ... inst`. Other objectids (global aliases) are left as they are."""
    import struct
    import rtpc
    from objects_place import ENTITY_ID, NODE_ID
    own = set()
    for n, _ in rtpc.walk(root):
        for h, t, v in n.props:
            if t == 13 and h in (NODE_ID, ENTITY_ID) and v != bytes(8):
                own.add(v[:6])
    w = struct.pack("<H", word)
    for n, _ in rtpc.walk(root):
        for i, (h, t, v) in enumerate(n.props):
            if t == 13 and v[:6] in own:
                n.props[i] = (h, t, v[:6] + w)
            elif t == 14:
                cnt = struct.unpack_from("<I", v)[0]
                toks = b"".join(v[4 + 8 * j:10 + 8 * j] + w for j in range(cnt))
                n.props[i] = (h, t, v[:4] + toks)
    return root


def build(slot, props, dropzone=DROPZONE, work=None, path=None, ids=None, loc=None, index=None):
    """slot = the LS slot (path None), or path = an LO bundle's VFS path (ids "build" with loc + index, or "fresh")."""
    import objects_place
    import rtpc
    from asset_test import sarc_write
    from objects_map import bundle, describe
    obj = spec_object(props)
    prefix = None
    if path is None:
        name, folder, vfs = "slot_%04d" % slot, lsd.FOLDER, lsd.slot_path(slot)
    else:
        vfs = path.replace("\\", "/")
        if not vfs.endswith(".ee") or vfs.startswith("/") or ":" in vfs or ".." in vfs:
            raise ValueError("the bundle path must be a relative VFS path ending in .ee (e.g. editor/live/test/stub.ee)")
        if ids == "build":
            if loc is None or index is None or index < 0:
                raise ValueError("--ids build needs --loc LOCATION and --index I (the entity's index in that location)")
            folder, name = split_loc(loc)
            prefix = "%s%s %d" % (folder, name, index)
        elif ids in ("fresh", "instance"):
            folder, name = "editor/live/", "live"
            prefix = "jc3mod_live/%s" % secrets.token_hex(8)
        else:
            raise ValueError("--ids must be build, fresh or instance")
        obj["_live_ids"] = prefix  # objects_place's location cache key covers the objects: never a cached bundle of other ids
    work = work or tempfile.mkdtemp(prefix="live_ee_")
    os.makedirs(work, exist_ok=True)
    spec = {"name": name, "folder": folder, "index": "live_ee_index.bin", "objects": [obj]}
    sp = os.path.join(work, name + ".json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump(spec, f)
    out = os.path.join(work, "out")
    so = sys.stdout
    sys.stdout = sys.stderr      # objects_place reports on stdout: keep ours one JSON line
    orig = None
    if prefix is not None:
        orig, objects_place.relink = _retag(folder + name, prefix)
    try:
        objects_place.build(sp, out)
    finally:
        sys.stdout = so
        if orig is not None:
            objects_place.relink = orig
    nl = os.path.join(out, *(folder + name + ".nl").split("/"))
    ents = bundle(nl)
    blo_name = folder + name + ".blo"
    if blo_name not in ents:
        raise ValueError("objects_place wrote no %s" % blo_name)
    root = rtpc.parse(ents[blo_name])
    if path is not None and obj.get("kind") in SCENERY:   # a decal names its textures itself; a prop's models bring theirs (inlining a
        inline_references(ents)                         # prop prefab's 24 references made a 69 MB bundle: past the 32 MB AAF block rule)
    if ids == "instance":
        ents[blo_name] = rtpc.build(mark_instance(root))
    epe = vfs[:-3] + ".epe"
    entries = [(n if n != blo_name else epe, d, 0) for n, d in ents.items()]
    data = sarc_write(entries)
    dst = os.path.join(dropzone, *vfs.split("/"))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, dst)          # the game never sees half a file
    r = {"ok": True, "path": vfs, "bytes": len(data), "objects": [describe(c) for c in root.children]}
    if path is None:
        r["slot"] = slot
    else:
        r["ids"] = ids
        if ids == "build":
            r.update(loc=folder + name, index=index)
    return r


def main(argv):
    if len(argv) in (2, 3) and argv[0] == "--where":   # LO: location titles of entities placed live (a JSON file or stdin, see where())
        try:
            src = open(argv[2], encoding="utf-8").read() if len(argv) == 3 else sys.stdin.read()
            items = json.loads(src)
            titles, proj = where(argv[1], items)
            r = {"ok": True, "where": titles, "rows": rows(proj, items, titles)}
        except Exception as e:
            r = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    if len(argv) < 2:
        print(__doc__)
        return 2
    opt = lambda k: argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else None  # noqa: E731
    lo = argv[0].endswith(".ee")
    slot = None if lo else int(argv[0])
    dz, work = opt("--dropzone") or DROPZONE, opt("--work")
    t0 = time.time()
    try:
        if not lo and ("--ids" in argv or "--loc" in argv or "--index" in argv):
            raise ValueError("--ids / --loc / --index are for LO bundles (first argument a .ee path), not slots")
        src = sys.stdin.read() if argv[1] == "-" else open(argv[1], encoding="utf-8").read()
        if lo:
            index = opt("--index")
            r = build(None, json.loads(src), dz, work, path=argv[0], ids=opt("--ids") or "fresh", loc=opt("--loc"),
                      index=int(index) if index is not None else None)
        else:
            r = build(slot, json.loads(src), dz, work)
        r["seconds"] = round(time.time() - t0, 2)
    except Exception as e:  # one line for the editor, whatever failed
        r = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        r.update({"path": argv[0]} if lo else {"slot": slot})
    print(json.dumps(r))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
