"""objects.json (L1c): every built entity -> the game objects it became, for the live link (docs/research/L1_live_link.md §3b,
§5d; pick / live move / Sync use it).

Written by build.py assemble() into <out>/out/objects.json (in the manifest, step "objects"; the mod merger and the installs
ignore it: not a game file). It is read back from the staged bundles the steps wrote, not predicted, so it is exact:
  props, lights, decals, AO volumes, effects, speakers (step props): the top-level nodes objects_place named
      hashlittle("<loc> obj <i>") / "<loc> obj <i>.<k>" (k = prefab parts, "with") in <loc>.nl (.bl when persistent);
      oid = the node's `_object_id` as objectid48 ((a << 16) | (b & 0xFFFF), the base_edit / probe form);
  statics, plants (step statics): MDIC instance <i> of <loc>.fl.mdic / .nl.mdic -> target "<loc>:mdicfl:<i>" / "mdicnl:<i>"
      (the merger's static target form), occluders: box <j> of <loc>.obc ("<loc>:obc:<j>", informational);
  buildings (step locations): the clone location <folder><name> with its top-level .blo objects (lamps, lights, doors) and
      MDIC counts;
  roads: the layer's roads location (reload target) and the road pieces' oids per road (RL-6: tracks network.json + spec.json).
Ids: a prop's oid is hashlittle("<loc> <i> <asset> node <k>") (objects_place.relink / set_ids), i = its index among the
objects of its location in file order. So it is stable while the entity keeps its location, its asset and its place in the
order (move, turn, any other prop field: same oid); adding or removing an earlier entity of the same location, or changing
the asset / location, gives new oids (the editor must re-read objects.json after every build). Static indices shift the same
way (per location and MDIC side). Building objects keep the clone's ids (location_clone relinks per building).
"""
import json
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RE = os.path.join(os.path.dirname(HERE), "re")
if RE not in sys.path:
    sys.path.insert(0, RE)

FILE = "objects.json"
FORMAT, VERSION = "jc3-objects", 1
OID, CLASS, NAME, WORLD = 0xCFFF8405, 0x1473B179, 0xD31AB684, 0x6CA6D4B9


def H(s):
    from asset_catalog import hashlittle
    return hashlittle(s.encode("latin-1"))


def bundle(path):
    """{entry name: bytes or None (reference)} of a .nl / .fl / .bl file (raw SARC or AAF)."""
    from asset_bundles import sarc_entries
    from asset_names import aaf_decompress
    with open(path, "rb") as f:
        d = aaf_decompress(f.read())
    ents = sarc_entries(d)
    if ents is None:
        raise ValueError("%s: not a SARC bundle" % path)
    return {n: (d[o:o + s] if o else None) for n, o, s in ents}


def oid48(raw):
    """The 8 `_object_id` bytes (u32 a, u32 b) as objectid48 hex: (a << 16) | (b & 0xFFFF)."""
    a, b = struct.unpack("<II", raw)
    return "%012x" % ((a << 16) | (b & 0xFFFF))


def oid_hex(node):
    for h, t, v in node.props:
        if h == OID and t == 13:
            return oid48(v)
    return None


def _s(node, h):
    v = node.get(h)
    return v.decode("latin-1") if isinstance(v, bytes) and h in (CLASS, NAME) else None


def _pos(node):
    w = node.get(WORLD)
    if not w or len(w) != 64:
        return None
    return [round(v, 4) for v in struct.unpack("<16f", w)[12:15]]


def describe(node):
    """One object: oid, class, name, world position, and the oids of every node below it (prefab sub-objects)."""
    import rtpc
    nested = []
    for m, _ in rtpc.walk(node):
        if m is not node:
            o = oid_hex(m)
            if o:
                nested.append(o)
    d = {"oid": oid_hex(node), "class": _s(node, CLASS), "name": _s(node, NAME)}
    p = _pos(node)
    if p:
        d["pos"] = p
    if nested:
        d["nested"] = nested
    return d


def mdic_info(data):
    """[(model, position)] per instance of a .mdic (location_clone.mdic_parse's layout, without numpy)."""
    assert data[:4] == b"MDI\0"
    _, nm, ni, sb, _ = struct.unpack_from("<5I", data, 4)
    names = [n.decode() for n in data[32:32 + sb].split(b"\0")[:nm]]
    mats = 32 + sb
    idx = mats + 64 * ni
    out = []
    for i in range(ni):
        pos = struct.unpack_from("<3f", data, mats + 64 * i + 48)
        out.append((names[struct.unpack_from("<H", data, idx + 2 * i)[0]], [round(v, 4) for v in pos]))
    return out


def _find(stage, loc, exts):
    for ext in exts:
        p = os.path.join(stage, *(loc + ext).split("/"))
        if os.path.isfile(p):
            return p, ext
    return None, None


def props_entities(b, out, locs):
    from steps import props
    import rtpc
    ents = b.of("prop", "light", *props.SCENERY)
    if not ents or not os.path.exists(b.d("props", "stamp.json")):
        return
    default = b.loc.get("props", "island_props")
    stage = b.stage("props")
    count, roots = {}, {}
    for f in ents:
        bname = props.bucket(f, default)
        loc = b.folder + bname
        i = count.get(loc, 0)
        count[loc] = i + 1
        if loc not in roots:
            path, ext = _find(stage, loc, (".nl", ".bl"))
            if not path:
                raise ValueError("objects.json: %s has no bundle in the props stage" % loc)
            blo = bundle(path).get(loc + ".blo")
            root = rtpc.parse(blo)
            roots[loc] = ({c.name: c for c in root.children}, ext)
        by_name, ext = roots[loc]
        top = by_name.get(H("%s obj %d" % (loc, i)))
        if top is None:
            raise ValueError("objects.json: %s object %d (%s) not found in %s%s" % (loc, i, f["id"], loc, ext))
        parts, k = [], 1
        while H("%s obj %d.%d" % (loc, i, k)) in by_name:
            parts.append(describe(by_name[H("%s obj %d.%d" % (loc, i, k))]))
            k += 1
        e = dict(describe(top), kind=f["kind"], name=f["name"], step="props", location=loc, file=ext, index=i)
        e["target"] = "%s:%s" % (loc, e["oid"])
        if parts:
            e["parts"] = parts
        out[f["id"]] = e
        locs.setdefault(loc, {"step": "props", "files": [ext], "entities": []})["entities"].append(f["id"])


def statics_entities(b, out, locs):
    from steps import statics
    ents = b.of("static", "plant", "occluder")
    if not ents or not os.path.exists(b.d("statics", "stamp.json")):
        return
    specs = statics.objects(b)
    default = b.loc.get("statics", "island_statics")
    stage = b.stage("statics")
    count, mdics = {}, {}
    for f, o in zip(ents, specs):
        loc = b.folder + statics.location_of(f, default)
        if loc not in mdics:
            m = {}
            for ext in (".fl", ".nl"):
                p = os.path.join(stage, *(loc + ext).split("/"))
                ent = bundle(p) if os.path.isfile(p) else {}
                m[ext] = mdic_info(ent[loc + ext + ".mdic"]) if ent.get(loc + ext + ".mdic") else []
            mdics[loc] = m
            locs.setdefault(loc, {"step": "statics", "files": [".fl", ".nl"], "entities": []})
        locs[loc]["entities"].append(f["id"])
        if f["kind"] == "occluder":
            side, ext = "obc", None
        else:
            ext = ".nl" if o.get("bundle", "far") == "near" else ".fl"
            side = "mdic" + ext[1:]
        i = count.get((loc, side), 0)
        count[(loc, side)] = i + 1
        e = {"kind": f["kind"], "name": f["name"], "step": "statics", "location": loc, "index": i,
             "target": "%s:%s:%d" % (loc, side, i)}
        if ext:
            inst = mdics[loc][ext]
            # O6c: lod_factor draws the model through its <stem>_lf<F>.lod copy
            import objects_place
            sk = objects_place.scale_vec(o)         # gz-scale-build: a scaled entity draws its scaled model copy
            if sk is not None:
                want = objects_place.scaled_path(o["asset"], sk, o.get("lod_factor")) + ".lod"
                bad = i >= len(inst) or inst[i][0] != want
            else:
                bad = i >= len(inst) or inst[i][0] != o["asset"] and not (o.get("lod_factor") and inst[i][0].startswith(o["asset"][:-4] + "_lf"))
            if bad:
                raise ValueError("objects.json: %s %s instance %d is %r, expected %s (%s)" % (
                    loc, side, i, inst[i][0] if i < len(inst) else None, o["asset"], f["id"]))
            e.update(model=o["asset"], pos=inst[i][1], file=ext)
        if f["props"].get("own_location") and f["kind"] == "static":
            e["own"] = True                         # SL-B4: alone in its location: the game moves it whole (house_live)
        out[f["id"]] = e


def building_xf(yaw_deg, at):
    """Row-major 4x4 (rows = axes, row 3 = position) as the editor's pose_now builds it from yaw (Transforms.rot3: row 0 =
    (cos, 0, -sin)) and the pad point `at` (world x, y, z)."""
    a = math.radians(yaw_deg)
    c, s = round(math.cos(a), 6), round(math.sin(a), 6)
    return [c, 0.0, -s, 0.0, 0.0, 1.0, 0.0, 0.0, s, 0.0, c, 0.0, float(at[0]), float(at[1]), float(at[2]), 1.0]


def building_entities(b, out, locs):
    import rtpc
    ents = b.of("building")
    if not ents or not os.path.exists(b.d("locations", "stamp.json")):
        return
    stage = b.stage("locations")
    targets = {}
    bj = b.d("buildings", "buildings.json")
    if os.path.exists(bj):
        targets = {it["name"]: it.get("target") for it in json.load(open(bj)).get("items", [])}
    for f in ents:
        loc = b.folder + f["name"]
        e = {"kind": "building", "name": f["name"], "step": "locations", "location": loc, "objects": [], "statics": {}}
        t = targets.get(f["name"])
        if t and t[1] is not None:  # HL-2: the frame it was built at (the editor's pose then: world yaw + pad height), for live moves
            e["xf"] = building_xf(f["world"].yaw, t)
        for ext in (".nl", ".fl"):
            p = os.path.join(stage, *(loc + ext).split("/"))
            if not os.path.isfile(p):
                continue
            ent = bundle(p)
            if ent.get(loc + ext + ".mdic"):
                e["statics"]["mdic" + ext[1:]] = len(mdic_info(ent[loc + ext + ".mdic"]))
            if ext == ".nl" and ent.get(loc + ".blo"):
                e["objects"] = [describe(c) for c in rtpc.parse(ent[loc + ".blo"]).children]
        out[f["id"]] = e
        locs[loc] = {"step": "locations", "files": [".nl", ".fl"], "entities": [f["id"]]}


def road_entities(b, out, locs):
    ents = b.of("road")
    if not ents or not os.path.exists(b.d("tracks", "stamp.json")):
        return
    loc = b.folder + b.loc.get("roads", "island_roads")
    pieces = road_piece_oids(b)
    for f in ents:
        out[f["id"]] = {"kind": "road", "name": f["name"], "step": "tracks", "location": loc}
        if pieces.get(f["name"]):  # RL-6: a click on the road in the game names a piece; by_oid leads it to this entity
            out[f["id"]]["objects"] = [{"oid": o, "class": "CRoadObject"} for o in pieces[f["name"]]]
    locs[loc] = {"step": "tracks", "files": [".nl"], "entities": [f["id"] for f in ents]}


def road_piece_oids(b):
    """RL-6: road entity name -> the objectid48s of its pieces (CRoadObjects), from the tracks step's own records: network.json's
    `edges` per road are the pieces' graph edge ids (r6_build.graph_id of each piece's object id), spec.json names each road's entity.
    The pieces have no root object of their own here (no `oid`), so nothing moves them live: they only map a click back (by_oid)."""
    net, spec = b.d("tracks", "network.json"), b.d("tracks", "spec.json")
    if not (os.path.exists(net) and os.path.exists(spec)):
        return {}
    from r6_build import object_id_of
    with open(spec, encoding="utf-8") as fh:
        entity = {r["name"]: r.get("entity", r["name"]) for r in json.load(fh).get("roads", [])}
    with open(net, encoding="utf-8") as fh:
        roads = json.load(fh).get("roads", [])
    out = {}
    for r in roads:
        out.setdefault(entity.get(r.get("name"), r.get("name")), []).extend(oid48(object_id_of(int(g))) for g in r.get("edges", []))
    return out


def revolution_entities(b, out, locs):
    """SL: region / province / settlement entities -> their revolution record names ("records": [[kind, name], ...], kind s / p / r),
    for the live `settle` commands (DLL settle_live). A region without province children also names its own province (same border)."""
    names = getattr(b, "names", None)
    if names is None or not os.path.exists(b.d("regions", "stamp.json")):
        return
    for f in b.of("region"):
        recs = [["r", names.qualify(f["name"])]]
        if not any(q["parent"] == f["id"] for q in b.of("province")) and f["props"].get("province"):
            recs.append(["p", names.qualify(f["props"]["province"])])
        out[f["id"]] = {"kind": "region", "name": f["name"], "step": "regions", "records": recs}
    for kind, k in (("province", "p"), ("settlement", "s")):
        for f in b.of(kind):
            rec = str(f["props"].get("vanilla") or "") or names.qualify(f["name"])      # SL: a vanilla edit keeps the vanilla Name
            out[f["id"]] = {"kind": kind, "name": f["name"], "step": "regions", "records": [[k, rec]]}


def build_map(b):
    """The objects.json document of one (layer) build: {format, version, project, entities, locations, by_oid}."""
    ents, locs = {}, {}
    for fn in (props_entities, statics_entities, building_entities, road_entities, revolution_entities):
        fn(b, ents, locs)
    return finish({"format": FORMAT, "version": VERSION, "project": b.proj.name, "entities": ents, "locations": locs})


def finish(doc):
    """Add the reverse map by_oid (every oid of every object, nested ones included -> entity id) and sort."""
    by = {}
    for eid, e in doc["entities"].items():
        objs = [e] + e.get("parts", []) + e.get("objects", [])
        for o in objs:
            for x in [o.get("oid")] + o.get("nested", []):
                if x:
                    by.setdefault(x, eid)
    doc["entities"] = dict(sorted(doc["entities"].items()))
    doc["locations"] = dict(sorted(doc["locations"].items()))
    doc["by_oid"] = dict(sorted(by.items()))
    return doc


def combine(docs, project):
    """F10: the layers' objects.json documents as one (entity ids are unique per project; locations are per layer)."""
    out = {"format": FORMAT, "version": VERSION, "project": project, "entities": {}, "locations": {}}
    for d in docs:
        out["entities"].update(d["entities"])
        out["locations"].update(d["locations"])
    return finish(out)


def write(path, doc):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=1, sort_keys=False)
        fh.write("\n")


def load(build_dir):
    """objects.json of a build dir (or None: built before L1c)."""
    p = os.path.join(build_dir, "out", FILE)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)
