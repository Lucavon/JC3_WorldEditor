"""Project models: Blender (glTF / OBJ) meshes imported into a project (S3D-X). The dialog's backend and the builder's lookup.

A project model is a folder of the project: models/<name>/model.json (the record) + models/<name>/mesh.glb (the imported mesh in engine
space: +Y up, metres, textures embedded: the project is self-contained, whatever the source format was). Entities name it
`project:<name>` in their `asset`; the build turns that into the model path models/jc3mod/imp/<name>_<hash8> (a changed model is a new
path, asset-pipeline.md 6e) and writes the game files (tools/re/mesh_model.py). Records are files, not a document list, so they are
not part of the editor's undo history (the placed entities are).

CLI (from workspace/; JSON on stdout, what the Godot dialog reads):
  python tools/editor/import_mesh.py plan <file> [--up y|z] [--unit F] [--glb OUT.glb]     what the file holds (+ a preview .glb)
  python tools/editor/import_mesh.py apply <project dir> <name> <file> [--up y|z] [--unit F] [--settings JSON | --settings-file PATH] [--overwrite]
  python tools/editor/import_mesh.py list <project dir>
  python tools/editor/import_mesh.py remove <project dir> <name>
  python tools/editor/import_mesh.py info <project dir> <name>                             the record
  python tools/editor/import_mesh.py terrain-record <project dir> <name> X Y Z [--yaw DEG] [--scale F] [--op add|sub] [--voxel M] [--band M]
                                                                                          the op-log record that stamps the model into the sculpt volume
  python tools/editor/import_mesh.py settings <project dir> <name> <JSON>                  new settings (a new built path, a new preview)
"""
import hashlib
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "re"))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import mesh_import  # noqa: E402

PREFIX = "project:"
MODELS = "models"
MODEL_ROOT = "models/jc3mod/imp/"
NAME_RX = re.compile(r"[a-z0-9_]{1,40}")
SETTING_KEYS = ("scale", "pivot", "sink", "tris", "lods", "lod_factor", "tex_max", "tile", "materials", "collision", "decomp", "kind", "normal_flip", "normal_flip_x", "dynamic_emissive", "pbr", "terrain_looks")
TRIS_REFUSE = 2_000_000          # the importer reads this much; above it the dialog says to reduce the mesh in Blender


class ModelError(ValueError):
    pass


def model_dir(proj_dir, name):
    """<project>/models/<name>; `@<prefab id>/<name>` = a model that travels with a prefab (tools/editor/prefab.py "FILES OF A PREFAB"):
    <project>/prefabs/<prefab id>.assets/models/<name>."""
    if name.startswith("@"):
        pid, _, nm = name[1:].partition("/")
        if not (re.fullmatch(r"[a-z0-9_]+", pid) and NAME_RX.fullmatch(nm)):
            raise ModelError("model reference %r: @<prefab id>/<name> expected" % name)
        return os.path.join(proj_dir, "prefabs", pid + ".assets", MODELS, nm)
    return os.path.join(proj_dir, MODELS, name)


def valid_name(name):
    return bool(NAME_RX.fullmatch(name or ""))


def slug(text):
    s = re.sub(r"[^a-z0-9_]+", "_", os.path.splitext(os.path.basename(text))[0].lower()).strip("_")
    return (s or "model")[:40]


def clean_settings(settings):
    return {k: v for k, v in (settings or {}).items() if k in SETTING_KEYS}


def plan(path, up="y", unit=1.0, glb_out=None):
    """What the dialog shows: the MeshSet's info (+ default material modes) and, with `glb_out`, a preview .glb of the engine-space mesh."""
    ms = mesh_import.load(path, up, unit)
    info = ms.info()
    if info["tris"] > TRIS_REFUSE:
        raise ModelError("the mesh has %d triangles; more than %d is not read (decimate it in Blender)" % (info["tris"], TRIS_REFUSE))
    for m in info["materials"]:
        m["mode"] = "own" if m["texture"] else "flat"
    notes = []
    for m in info["materials"]:
        if m["texture"] and not m["has_uv"]:
            notes.append("material %r has a texture but its mesh has no UV coordinates: it is projected from the sides (box mapping)" % m["name"])
    if max(info["size"]) > 200:
        notes.append("the model is %.0f m across: a terrain target (sculpt volume) suits that size better" % max(info["size"]))
    if max(info["size"]) < 0.05:
        notes.append("the model is only %.3f m across: is the unit right (metres / centimetres)?" % max(info["size"]))
    if info["tris"] > 100_000:
        notes.append("%d triangles: the game model keeps 30,000 for the nearest LOD (more is reduced)" % info["tris"])
    if info.get("collision"):
        notes.append("%d collision object(s) (%s): they are not drawn, they make the model's physics (statics and props)" % (
            len(info["collision"]), ", ".join(c["name"] for c in info["collision"][:4]) + (" ..." if len(info["collision"]) > 4 else "")))
    info["notes"] = notes
    if glb_out:
        mesh_import.write_glb(ms, glb_out, collision=False)
        info["glb"] = glb_out
    return info


def model_path(name, mesh_bytes, settings):
    """models/jc3mod/imp/<name>_<8 hex of the mesh file + settings>: a changed model is a new path."""
    h = hashlib.sha1(mesh_bytes + json.dumps(clean_settings(settings), sort_keys=True).encode()).hexdigest()[:8]
    return "%s%s_%s" % (MODEL_ROOT, name.rsplit("/", 1)[-1], h)      # a prefab's model (@id/name) is named by its own name


def load_record(proj_dir, name):
    p = os.path.join(model_dir(proj_dir, name), "model.json")
    if not os.path.isfile(p):
        raise ModelError("the project has no model %r" % name)
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def list_models(proj_dir):
    root = os.path.join(proj_dir, MODELS)
    out = []
    if os.path.isdir(root):
        for n in sorted(os.listdir(root)):
            if os.path.isfile(os.path.join(root, n, "model.json")):
                try:
                    out.append(load_record(proj_dir, n))
                except (ValueError, OSError):
                    continue
    return out


def apply(proj_dir, name, path, up="y", unit=1.0, settings=None, overwrite=False):
    """Imports `path` as the project model `name` (files under <proj>/models/<name>/). Returns the record."""
    if not valid_name(name):
        raise ModelError("model name %r: lower-case letters, digits and _ (1-40)" % name)
    d = model_dir(proj_dir, name)
    if os.path.isdir(d) and not overwrite:
        raise ModelError("the project already has a model called %r" % name)
    ms = mesh_import.load(path, up, unit)
    if ms.tris() > TRIS_REFUSE:
        raise ModelError("the mesh has %d triangles; more than %d is not read" % (ms.tris(), TRIS_REFUSE))
    os.makedirs(d, exist_ok=True)
    data = mesh_import.write_glb(ms)
    with open(os.path.join(d, "mesh.glb"), "wb") as f:
        f.write(data)
    info = ms.info()
    rec = {"name": name, "source": os.path.basename(path), "up": up, "unit": unit, "mesh": "mesh.glb", "settings": clean_settings(settings),
           "tris": info["tris"], "size": info["size"], "materials": [m["name"] for m in info["materials"]]}
    return _write_record(proj_dir, rec, data)


def _write_record(proj_dir, rec, mesh_bytes=None):
    """Writes model.json (with the built model's path `lod`, which the editor's browser reads: its preview key) and makes the preview."""
    d = model_dir(proj_dir, rec["name"])
    if mesh_bytes is None:
        with open(os.path.join(d, rec["mesh"]), "rb") as f:
            mesh_bytes = f.read()
    rec["lod"] = model_path(rec["name"], mesh_bytes, rec["settings"]) + ".lod"
    with open(os.path.join(d, "model.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(rec, f, indent=2)
        f.write("\n")
    try:
        rec["preview"] = previews(proj_dir, rec["name"]).get("status", "")
    except Exception as e:  # noqa: BLE001  (no vanilla database, a broken mesh: the model still imports, the browser shows a placeholder)
        rec["preview"] = "failed: %s" % e
    return rec


def previews(proj_dir, name):
    """The browser's thumbnail / 3D preview / size of the model AS THE GAME WILL SHOW IT: the model is built in memory
    (tools/re/mesh_model.py, the builder's own code) and drawn by model_previews.py under its built path (build/cache/previews)."""
    import mesh_model
    import model_previews
    lod, entry, rec = resolve(proj_dir, PREFIX + name)
    reader = model_previews.Reader()
    ms = mesh_import.load(entry["mesh"])
    m = mesh_model.build(ms, lod[:-4], entry["settings"], reader.store)
    files = dict(m.files)
    return model_previews.make(lambda p: files[p] if p in files else reader(p), lod, glb=True, force=True)


def set_settings(proj_dir, name, settings):
    rec = load_record(proj_dir, name)
    rec["settings"] = clean_settings(settings)
    rec.pop("preview", None)
    return _write_record(proj_dir, rec)


def remove(proj_dir, name):
    d = model_dir(proj_dir, name)
    if not valid_name(name) or not os.path.isfile(os.path.join(d, "model.json")):
        raise ModelError("the project has no model %r" % name)
    shutil.rmtree(d)


def resolve(proj_dir, asset):
    """The builder's lookup: `project:<name>` -> (model path with .lod, entry for the spec's new_imports {"mesh", "settings"}, record)."""
    name = asset[len(PREFIX):]
    rec = load_record(proj_dir, name)
    mesh = os.path.abspath(os.path.join(model_dir(proj_dir, name), rec.get("mesh", "mesh.glb")))
    if not os.path.isfile(mesh):
        raise ModelError("model %r: %s is missing" % (name, rec.get("mesh", "mesh.glb")))
    with open(mesh, "rb") as f:
        path = model_path(name, f.read(), rec.get("settings"))
    return path + ".lod", {"mesh": mesh, "settings": rec.get("settings") or {}}, rec


def terrain_record(proj_dir, name, pos, yaw=0.0, scale=1.0, op="add", voxel=0.5, band=0.0):
    """The op-log record that stamps project model `name` into the terrain (the sculpt volume's mesh stamp, tools/native/crates/sculpt3d/src/stamp.rs,
    docs/sculpt3d.md "Mesh stamp"): {"v", "vs", "tool": "stamp", "op": "add" | "sub", "m": [16] (row-major world = M (x, y, z, 1)), "nv", "nt", "verts"
    (base64 f32 xyz), "idx" (base64 u32 triangles), "band"} + the keys the editor's log adds ("bbox" [x0, z0, x1, z1] world, "ed"). `pos` = the world
    point of the model's origin (its pivot), `yaw` = heading in degrees (0 = north = -Z, 90 = east). The model's own settings (pivot, sink, scale) apply;
    `scale` multiplies on top. The mesh is welded to 1 mm. The mesh's materials ride along as `mats` [{name, look}] + `fm` (zlib base64, one byte per triangle) when a material maps to a ground look: the builder paints them (stamp_paint.py); the kernel ignores both."""
    import base64
    import math
    import numpy as np
    import mesh_model
    rec = load_record(proj_dir, name)
    if op not in ("add", "sub"):
        raise ModelError("op: add or sub")
    ms = mesh_import.load(os.path.join(model_dir(proj_dir, name), rec.get("mesh", "mesh.glb")))
    st = dict(mesh_model.DEFAULTS, **(rec.get("settings") or {}))
    mesh_model.transform(ms, st)
    V, F, FM, off = [], [], [], 0
    for p in ms.parts:
        V.append(p.V)
        F.append(p.F + off)
        FM.append(np.full(len(p.F), p.material, np.int64))
        off += len(p.V)
    V, F, FM = np.vstack(V), np.vstack(F), np.concatenate(FM)
    key = np.round(V / 1e-3).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    V, F = V[first], np.asarray(inv).reshape(-1)[F]
    keep = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
    F, FM = F[keep], FM[keep]
    used, inv = np.unique(F, return_inverse=True)
    V, F = V[used], np.asarray(inv).reshape(-1, 3)
    h = math.radians(float(yaw))
    c, sn, k = math.cos(h), math.sin(h), float(scale)
    m = [c * k, 0.0, -sn * k, float(pos[0]), 0.0, k, 0.0, float(pos[1]), sn * k, 0.0, c * k, float(pos[2]), 0.0, 0.0, 0.0, 1.0]
    M = np.array(m).reshape(4, 4)
    W = V @ M[:3, :3].T + M[:3, 3]
    r = {"v": 1, "vs": float(voxel), "tool": "stamp", "op": op, "m": [round(x, 9) for x in m], "nv": int(len(V)), "nt": int(len(F)),
         "verts": base64.b64encode(V.astype("<f4").tobytes()).decode(), "idx": base64.b64encode(F.astype("<u4").tobytes()).decode(),
         "band": float(band), "bbox": [round(float(W[:, 0].min()), 3), round(float(W[:, 2].min()), 3), round(float(W[:, 0].max()), 3), round(float(W[:, 2].max()), 3)],
         "name": name}
    mats = terrain_materials(ms, rec.get("settings"), FM)
    if mats:                                                       # the mesh's materials -> the terrain's looks (stamp_paint.py: the builder paints them)
        import stamp_paint
        r["mats"], r["fm"] = mats[0], stamp_paint.pack_fm(mats[1])
    return r


def terrain_materials(ms, settings, fm):
    """([{"name", "look"}], per-triangle index into it) of a stamped mesh, or None when no material maps to a look. The look of a Blender material is the model
    setting `terrain_looks` {material name: look key of ground_looks.json | "" = the terrain's own rule}, else what its name suggests (stamp_paint.auto_look)."""
    import numpy as np
    import stamp_paint
    want = (settings or {}).get("terrain_looks") or {}
    used = sorted({int(v) for v in np.unique(fm)})
    mats, remap = [], {}
    for mi in used:
        nm = ms.materials[mi]["name"]
        look = want[nm] if nm in want else stamp_paint.auto_look(nm)
        remap[mi] = len(mats)
        mats.append({"name": nm, "look": look or None})
    if not any(m["look"] for m in mats):
        return None
    return mats, np.array([remap[int(v)] for v in fm], np.uint8)


def _opt(argv, key, default=None):
    return argv[argv.index(key) + 1] if key in argv else default


def _json_arg(argv, flag, default="{}"):
    """A JSON argument given inline (`flag JSON`) or as a file (`flag-file PATH`: what the editor uses, Windows mangles quotes in arguments)."""
    if flag + "-file" in argv:
        with open(argv[argv.index(flag + "-file") + 1], encoding="utf-8") as f:
            return json.load(f)
    return json.loads(_opt(argv, flag, default))


def main(argv):
    try:
        cmd = argv[0] if argv else ""
        if cmd == "plan":
            out = plan(argv[1], _opt(argv, "--up", "y"), float(_opt(argv, "--unit", 1.0)), _opt(argv, "--glb"))
        elif cmd == "apply":
            out = apply(argv[1], argv[2], argv[3], _opt(argv, "--up", "y"), float(_opt(argv, "--unit", 1.0)),
                        _json_arg(argv, "--settings"), "--overwrite" in argv)
        elif cmd == "list":
            out = list_models(argv[1])
        elif cmd == "remove":
            remove(argv[1], argv[2])
            out = {"removed": argv[2]}
        elif cmd == "info":
            out = load_record(argv[1], argv[2])
        elif cmd == "terrain-record":
            out = terrain_record(argv[1], argv[2], [float(x) for x in argv[3:6]], float(_opt(argv, "--yaw", 0)), float(_opt(argv, "--scale", 1)),
                                 _opt(argv, "--op", "add"), float(_opt(argv, "--voxel", 0.5)), float(_opt(argv, "--band", 0)))
        elif cmd == "settings":
            out = set_settings(argv[1], argv[2], _json_arg(argv, "--settings", argv[3] if len(argv) > 3 and not argv[3].startswith("--") else "{}"))
        else:
            sys.exit(__doc__)
    except (ModelError, mesh_import.ImportError_) as e:
        print(json.dumps({"error": str(e)}))
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
