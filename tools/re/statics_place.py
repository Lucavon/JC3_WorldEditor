"""Place static models (houses, walls, ruins: MDIC instances like vanilla buildings) with collision written from scratch.

Usage (from workspace/):
  python tools/re/statics_place.py build <statics.json> <out_dir> [--index-from DIR]

statics.json: {"name": "island_statics", "folder": "locations/world_locations/jc3mod_island/",
               "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin", "heightmap": "build/hm_v4/heightmap.npy",
               "cell": [cx, cz] (LOD 12 cell the heightmap covers; needed by "y": "ground"),
               "objects": [{"asset": "models/.../x.lod", "pos": [x, y, z], "y": "ground" (y = terrain + pos[1]), "yaw": deg,
                            "pitch", "roll": deg (optional; objects_place.ob_matrix, the project convention),
                            "collision": "decomp" (default) | "hull" | "vanilla" (+ "collision_from": location, the editor's step fills it: vanilla_collision_index) | "none",
                            "decomp": {"budget": 8, "voxel": m, "tol": 0.04, "max_verts": 24} (optional),
                            "user": int (polytope userData / surface type; default the template house's),
                            O6c: "clip": false (MDIC flags bit 1 off: drawn at its last LOD while the location is loaded
                            instead of vanishing at its clip distance; default true = flags 3, vanilla's),
                            "lod_factor": F (LOD switches / clip distance x F: the model's .lod copied as <stem>_lf<F>.lod),
                            O4 streaming: "location": name (default <name>: one location per name, own AABB and row),
                            "bundle": "far" (default: .fl.mdic, drawn from the far distance) | "near" (.nl.mdic, drawn
                            from the near distance; its collision stays in the .fl's .pfs),
                            "near_distance", "far_distance": m (the location's: largest explicit value of its objects;
                            absent = the template row's, objects_place.set_distances)},
                           O5: {"kind": "occluder", "pos", "yaw" (+ "pitch", "roll"), "y": "ground", "half_extents": [x, y, z]
                            m, "location"}: one box of the location's .obc (in the .nl, after the .pfic)]}
Writes per location <out>/<folder><loc>.fl (the .pfs first, then the far models' closure: textures, meshes, .lod; then
<loc>.fl.mdic), <out>/<folder><loc>.nl (the near models' closure, the .nl.mdic, the .pfic, an empty .blo), the location index
(with --index-from, the entries of an existing index are kept) and <out>/../<name>_report.json (pieces per model, origin,
AABB; one <loc>_report.json per location when there are several).

The .pfs (docs/asset-pipeline.md 6f): pfs.new_pfs on the body/material of pfs.TEMPLATE_PFS, one root instance per object
(transform relative to the location origin = the mean object position), each model's collision one nested compound
shape (stored once per model): "decomp" = convex_decomp.decompose -> pfs.compound_from_points, "hull" = one outer-
simplified hull of the LOD 0 mesh, "vanilla" = the model's shape block from that location's .pfs. The .pfic lists
"<model>_col.pfxc" + the same relative transform per instance, in the same order (the vanilla pairing).
"""
import json
import struct
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from asset_catalog import hashlittle  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402
from asset_closure import Store  # noqa: E402
from asset_test import sarc_write  # noqa: E402
import convex_decomp as cd  # noqa: E402
import location_clone as lc  # noqa: E402
import objects_place as op  # noqa: E402
import pfs  # noqa: E402
import pfxc  # noqa: E402
import propfile  # noqa: E402
import rtpc  # noqa: E402

H = lambda s: hashlittle(s.encode("latin-1"))


def decomposition(store, ob, lod, mode, scale=None):
    """(convex piece points, fit stats) of a model: the slow part (30 s for 3 archways), cached on disk in
    build/cache/decomp keyed by model, mode, options and the decomposer's source, so moving a static is instant."""
    import hashlib
    import pickle
    o = ob.get("decomp", {})
    gen = getattr(store, "gen", None)       # S3D-M: a generated model's mesh changes under the same path: its bytes key the cache
    key = hashlib.sha1(json.dumps([lod, mode, o] + ([scale] if scale else []) + ([hashlib.sha1(gen[lod]).hexdigest()] if gen and lod in gen else []) + [sorted(hashlib.sha1(open(f, "rb").read()).hexdigest() for f in (
        cd.__file__, os.path.join(os.path.dirname(cd.__file__), "asset_closure.py")))], sort_keys=True).encode()).hexdigest()
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "cache", "decomp", key + ".pkl")
    try:
        return pickle.load(open(path, "rb"))
    except (OSError, pickle.PickleError, EOFError):
        pass
    if mode != "hull":                       # S3D-X: a Blender model's own collision objects replace the decomposition of its render mesh
        own = cd.authored_pieces(store, lod, scale)
        if own is not None:
            return own, {"coverage": 1.0, "overfill": 0.0, "authored": True}
    V, F = cd.mesh_triangles(store, lod, scale or 1.0)
    if mode == "hull":
        pts = [cd.simplify(cd.quickhull(V)[0], o.get("max_verts", 48))]
        fit = cd.fit(V, F, [(pts[0], None)])
    else:
        pieces, dinfo = cd.decompose(V, F, o.get("voxel"), o.get("budget", 8), o.get("tol", 0.04),
                                     max_verts=o.get("max_verts", 24))
        pts = [P for P, _ in pieces]
        fit = cd.fit(V, F, pieces)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        pickle.dump((pts, fit), open(tmp, "wb"))
        os.replace(tmp, path)
    except OSError:
        pass
    return pts, fit


def collision_block(store, ob, cache):
    """(shape block, info) of an object's collision, cached per (model, mode, options)."""
    lod = ob["asset"]
    mode = ob.get("collision", "decomp")
    sk = op.scale_vec(ob)                     # entity scale: the collision of the scaled model copy (per axis)
    key = (lod, mode, json.dumps(ob.get("decomp", {}), sort_keys=True), ob.get("collision_from"), ob.get("user"),
           tuple(sk) if sk else None)
    if key in cache:
        return cache[key]
    if mode == "vanilla":
        loc = lc.Location(store, ob["collision_from"])
        pc = lc.pfic_parse(loc.get(".nl", ".pfic"))
        want = lod[:-4] + "_col.pfxc"
        k = next(i for i, e in enumerate(pc["ents"]) if e[1] == want)
        m = pfs.parse(loc.get(".fl", ".pfs"))
        block = m.blocks[m.inst[k][1]]
        info = {"mode": mode, "from": ob["collision_from"], "classes": [n for _, n in block[3]].count("hknpConvexPolytopeShape")}
        if sk:                                # the piece's convex shapes scaled
            pieces = [P * np.asarray(sk) for P in op.block_pieces(block)]
            block, binfo = pfs.compound_from_points(store, pieces, ob.get("user"))
            info.update(scale=sk, classes=binfo["pieces"])
    else:
        pts, fit = decomposition(store, ob, lod, mode, sk)
        block, binfo = pfs.compound_from_points(store, pts, ob.get("user"))
        info = {"mode": mode, "pieces": binfo["pieces"], "verts": binfo["verts"], "volume": round(float(binfo["volume"]), 3),
                "coverage": round(fit["coverage"], 4), "overfill": round(fit["overfill"], 4)}
    cache[key] = (block, info)
    return block, info


def empty_mdic():
    return {"ver": 12, "unk": 0, "names": [], "mats": np.zeros((0, 4, 4), "<f4"), "idx": np.zeros(0, "<u2"),
            "flags": np.zeros(0, "<u2"), "vec": np.zeros((0, 3), "<f4"), "val": np.zeros(0, "<f4"),
            "box": np.zeros((0, 6), "<f4")}


def build(spec_path, out, index_from=None):
    spec = json.load(open(spec_path))
    st = Store(lc.DB)
    name, folder = spec["name"], spec["folder"]
    ground = [None]

    def ground_pos(ob):
        pos = list(map(float, ob["pos"]))
        if ob.get("y") == "ground":
            if ground[0] is None:
                import terrain_gen
                if "cell" not in spec:
                    sys.exit('"y": "ground" needs "cell": [cx, cz] in the spec (the LOD 12 cell of the heightmap)')
                cx, cz = spec["cell"]
                ground[0] = (terrain_gen.HeightmapIsland(spec["heightmap"], cx, cz) if spec.get("heightmap")
                             else terrain_gen.Island(cx, cz))
            pos[1] = float(ground[0](pos[0], pos[2])) + pos[1]
        return pos
    idx_path = os.path.join(out, spec["index"])
    if index_from:
        index = propfile.Reader(open(os.path.join(index_from, spec["index"]), "rb").read()).node()
    else:
        index = {"values": {}, "children": {}}
    root_src = propfile.Reader(open(lc.WORLD_BIN, "rb").read()).node()
    cache = {}
    gen, gen_box = {}, {}                     # O6c: generated .lod copies (lod_factor): path -> bytes / box
    if spec.get("new_meshes"):                # S3D-M: models written from a mesh (rbm_write.py): {"<model path>": {"mesh": .npz, ...}}
        import rbm_write
        for mpath, mopts in spec["new_meshes"].items():
            rbm_write.model_from_file(mpath, mopts, st).install(gen, gen_box)
        st = rbm_write.GenStore(st, gen)      # reads (model box, collision decomposition, closure) see them like vanilla files
    if spec.get("new_imports"):               # S3D-X: models imported from Blender meshes (mesh_model.install_imports)
        import mesh_model
        import rbm_write
        imp_col = {}                           # authored collision pieces of the imported models (convex_decomp.authored_pieces)
        for mpath, rep in mesh_model.install_imports(spec["new_imports"], st, gen, gen_box, col=imp_col).items():
            print("  imported model %s: %s" % (mpath, ", ".join("LOD%d %d tris" % (x["lod"], x["tris"]) for x in rep["stats"])
                                               + (", collision objects: %s" % ", ".join("%s %s x%d" % (c["name"], c["how"], c["pieces"]) for c in rep["collision"]) if rep.get("collision") else "")))
        st = rbm_write.GenStore(st, gen, imp_col)
    groups = op.buckets(spec["objects"], name)
    # O4: every static goes to its "location" (default: the spec's name): each location its own .nl/.fl, .pfs, AABB, index row
    for bname, bobjs in groups.items():
        sset = op.stream_settings(bobjs, bname)
        if sset["persistent"]:
            sys.exit("location %s: persistent is not supported for statics (no vanilla global location carries a .pfs; "
                     "untested)" % bname)
        loc = folder + bname
        objs, occ = [], []
        for ob in bobjs:
            pos = ground_pos(ob)
            if ob.get("kind") == "occluder":
                occ.append((ob, pos, op.ob_matrix(pos, ob).astype(np.float64)))
                continue
            if ob.get("bundle", "far") not in SIDES:
                sys.exit("%s: bundle %r: one of %s" % (ob["asset"], ob["bundle"], ", ".join(SIDES)))
            objs.append((ob, pos, op.ob_matrix(pos, ob).astype(np.float64)))
        origin = np.mean([p for _, p, _ in (objs or occ)], axis=0)
        children, pfic_ents, report = [], [], []
        mdic = {".fl": empty_mdic(), ".nl": empty_mdic()}
        names = {".fl": [], ".nl": []}
        files, order = {".fl": {}, ".nl": {}}, {".fl": [], ".nl": []}
        lo, hi = np.full(3, 1e9), np.full(3, -1e9)
        for i, (ob, pos, M) in enumerate(objs):
            lod = ob["asset"]
            side = SIDES[ob.get("bundle", "far")]
            sk = op.scale_vec(ob)
            if sk is not None:                    # entity scale: a scaled copy of the model (MDIC statics: route (a), docs/asset-pipeline.md)
                mlod = op.new_model(st, lod, op.scaled_path(lod, sk, ob.get("lod_factor")), sk, gen, gen_box, ob.get("lod_factor"))
            else:
                mlod = lod if ob.get("lod_factor") is None else op.lod_variant(st, lod, ob["lod_factor"], gen, gen_box)   # O6c
            R = M.copy()
            R[3, :3] -= origin
            if ob.get("collision", "decomp") != "none":
                # collision of near statics too: the whole static collision is the far bundle's .pfs (vanilla: near-MDIC
                # models have their pieces there as well)
                block, info = collision_block(st, ob, cache)
                children.append((block, R))
                cname = (mlod if sk is not None else lod)[:-4] + "_col.pfxc"      # a scaled model's shape is its own piece
                pfic_ents.append([H(cname.rsplit("/", 1)[1]), cname, R.astype("<f4")])
            else:
                info = {"mode": "none"}
            if mlod not in names[side]:
                # the model's files go into the bundle of the MDIC that draws it (vanilla: a near-MDIC model's .lod and
                # meshes are in the .nl; a model drawn from both sides is in both)
                names[side].append(mlod)
                for path, d, where in op.lod_closure(st, mlod, None, gen):
                    if path not in files[side]:
                        files[side][path] = (d, where)
                        order[side].append(path)
            mlo, mhi = gen_box[mlod] if (sk is not None or mlod in gen_box) else op.model_box(st, lod)
            c = np.array([[x, y, z, 1] for x in (mlo[0], mhi[0]) for y in (mlo[1], mhi[1]) for z in (mlo[2], mhi[2])]) @ M
            blo, bhi = c[:, :3].min(0), c[:, :3].max(0)
            lo, hi = np.minimum(lo, blo), np.maximum(hi, bhi)
            m = mdic[side]
            m["mats"] = np.concatenate([m["mats"], M.astype("<f4")[None]])
            m["idx"] = np.append(m["idx"], np.uint16(names[side].index(mlod)))
            # MDIC flags (O6_distant_lod.md 2.2): bit 0 shadow, bit 1 clip on distance (the instance vanishes at its LOD factor x
            # {10, 25, 50, 100, 500} m); vanilla building instances: 3. "clip": false = drawn at its last LOD while loaded
            m["flags"] = np.append(m["flags"], np.uint16(3 if ob.get("clip", True) else 1))
            m["vec"] = np.concatenate([m["vec"], np.zeros((1, 3), "<f4")])
            m["val"] = np.append(m["val"], np.float32(-1.0))
            m["box"] = np.concatenate([m["box"], np.concatenate([blo, bhi]).astype("<f4")[None]])
            report.append({"i": i, "asset": lod, "pos": [round(x, 3) for x in pos], "yaw": ob.get("yaw", 0.0),
                           **{k: ob[k] for k in ("pitch", "roll") if ob.get(k)},
                           **({"bundle": "near"} if side == ".nl" else {}),
                           **({"clip": False} if not ob.get("clip", True) else {}),
                           **({"scale": sk} if sk is not None else {}),
                           **({"lod_factor": ob["lod_factor"]} if ob.get("lod_factor") is not None else {}),
                           **({"lod": mlod} if mlod != lod else {}), **info})
            tilt = f" pitch {ob['pitch']} roll {ob['roll']}" if ob.get("pitch") or ob.get("roll") else ""
            print(f"  {i}: {lod.rsplit('/', 1)[1]} at {np.round(pos, 2).tolist()} yaw {ob.get('yaw', 0)}{tilt}"
                  f"{' (near bundle)' if side == '.nl' else ''}: collision {info}")
        for s in SIDES.values():
            mdic[s]["names"] = names[s]
        col = []                                  # (.pfs, .pfic) entries; none when no static of the location has collision
        if children:                              # (vanilla: 129 of 1,323 .nl .fl locations have neither file)
            template = lc.Location(st, pfs.TEMPLATE_PFS)
            pfs_bytes = pfs.new_pfs(template.get(".fl", ".pfs"), children, origin)
            m = pfs.parse(pfs_bytes)
            assert pfs.build(m) == pfs_bytes and len(m.inst) == len(pfic_ents)
            boxes = [pfs.box_of(*pfs.block_points(b), R) for b, R in children]
            pfs.check_tree(m.sd, boxes)
            pfic = {"head": (1, 3), "origin": np.eye(4, dtype="<f4"), "extra": bytes(48), "ents": pfic_ents}
            pfic["origin"][3, :3] = origin
            pfic_bytes = lc.pfic_write(pfic)
            assert lc.pfic_write(lc.pfic_parse(pfic_bytes)) == pfic_bytes
            lc.check_pairing(lc.pfic_parse(pfic_bytes), lc.Pfs(pfs_bytes, pfic["origin"][3]))
            col = [(loc + ".pfs", pfs_bytes, None), (loc + ".pfic", pfic_bytes, None)]
        rank = {"ddsc": 0, "rbm": 1, "lod": 2}
        closure = {}
        for s in SIDES.values():
            order[s].sort(key=lambda p: rank[p.rsplit(".", 1)[1]])
            closure[s] = []
            for p in order[s]:
                d, where = files[s][p]
                closure[s].append((p, None, len(d)) if where == "top-level" else (p, d, None))
        # vanilla member order: .fl = .pfs, textures, meshes, .lod, .fl.mdic; .nl = textures, meshes, .lod, .nl.mdic, .pfic,
        # .blo (asset-pipeline.md 6h)
        obc = []
        if occ:
            # O5 occluder boxes (.obc, E_LRT_OcclusionBoxCollection 31, CreateResource 0x140510ba0): after the .pfic, as in
            # vanilla .nl bundles; they count for the location's AABB
            data, olo, ohi = obc_bytes(occ)
            obc = [(loc + ".obc", data, None)]
            lo, hi = np.minimum(lo, olo), np.maximum(hi, ohi)
            for ob, pos, _ in occ:
                print(f"  occluder at {np.round(pos, 2).tolist()} yaw {ob.get('yaw', 0)} half extents {ob['half_extents']}")
        fl = col[:1] + closure[".fl"] + [(loc + ".fl.mdic", lc.mdic_write(mdic[".fl"]), None)]
        blo = rtpc.build(rtpc.Node(H(loc)))
        nl = (closure[".nl"] + [(loc + ".nl.mdic", lc.mdic_write(mdic[".nl"]), None)] + col[1:] + obc +
              [(loc + ".blo", blo, None)])
        for ext, ents in ((".fl", fl), (".nl", nl)):
            dst = os.path.join(out, loc + ext)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            open(dst, "wb").write(sarc_write(ents, block=op.AAF_BLOCK))
            assert [e[0] for e in sarc_entries(open(dst, "rb").read())] == [e[0] for e in ents]
            print(f"{dst}: {len(ents)} entries ({sum(1 for e in ents if e[1] is None)} references), "
                  f"{os.path.getsize(dst) / 1e6:.2f} MB")
        e = lc.world_entry(root_src, pfs.TEMPLATE_PFS, loc, lo - 2, hi + 2)
        op.set_distances(e, sset["near"], sset["far"], bname)
        index["children"][lc.H(loc)] = e
        for w in op.stream_warnings(loc, e):
            print("  warning: " + w)
        print(f"{bname}: origin {np.round(origin, 2).tolist()}; AABB {np.round(lo).tolist()} .. {np.round(hi).tolist()}; "
              f".pfs {f'{len(pfs_bytes)} B, {len(m.blocks)} shapes' if col else 'none (no collision)'}; near instances "
              f"{len(mdic['.nl']['idx'])}, far {len(mdic['.fl']['idx'])}")
        rp = os.path.join(out, "..", (name if len(groups) == 1 else bname) + "_report.json")
        json.dump({"location": loc, "origin": origin.tolist(), "objects": report}, open(rp, "w"), indent=1)
        print("report", os.path.normpath(rp))
    os.makedirs(os.path.dirname(idx_path), exist_ok=True)
    open(idx_path, "wb").write(propfile.write_node(index))
    print(f"index {idx_path}: {len(index['children'])} locations")


SIDES = {"far": ".fl", "near": ".nl"}          # static "bundle": which MDIC draws the instance (B1)
OCC_MAX_HALF = 2000.0                          # vanilla's largest region occluder half extent is ~1.4 km; refuse beyond


def obc_bytes(occ):
    """.obc of occluder spec objects [(ob, pos, M)]: u32 1, u32 n, n x (3 f32 half extents, 4x4 f32 matrix: rotation rows +
    translation row 3, the MDIC convention; location_clone.obc_select). -> (bytes, AABB lo, AABB hi)."""
    out = [struct.pack("<II", 1, len(occ))]
    lo, hi = np.full(3, 1e9), np.full(3, -1e9)
    for ob, pos, M in occ:
        he = [float(v) for v in ob["half_extents"]]
        if len(he) != 3 or not all(0 < v <= OCC_MAX_HALF for v in he):
            sys.exit("occluder at %s: half_extents %r: three values in (0, %g] m" % (pos, ob["half_extents"], OCC_MAX_HALF))
        out.append(np.array(he, "<f4").tobytes() + M.astype("<f4").tobytes())
        c = np.array([[x, y, z, 1] for x in (-he[0], he[0]) for y in (-he[1], he[1]) for z in (-he[2], he[2])]) @ M
        lo, hi = np.minimum(lo, c[:, :3].min(0)), np.maximum(hi, c[:, :3].max(0))
    return b"".join(out), lo, hi


def main(argv):
    if len(argv) >= 3 and argv[0] == "build":
        build(argv[1], argv[2], argv[argv.index("--index-from") + 1] if "--index-from" in argv else None)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
