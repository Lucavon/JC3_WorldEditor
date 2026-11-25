"""Step statics: static, plant and occluder entities in their locations (statics_place.py): MDIC instances, generated
.pfs collision, .obc occluder boxes."""
import os
import re

from .context import StepError, ground_sig, jp, strip, vanilla_collision, wj
from . import distant_lights, heightmap, models
from .props import STREAM, bucket

NAME = "statics"
PLANT_SPECIES = "models/jc_environments/biome_global/bushes/wall_vegetation/wall_vegetation_bush_03.lod"  # most used
PLANT_BUNDLE, PLANT_COLLISION = "near", "none"   # vanilla vegetation MDIC instances (35,663): 77 % in the .nl, 97 % without collision


def location_of(f, default):
    """The location of a static / plant / occluder: SL-B4 `own_location` = a location of its own (<statics>_<entity name>), so the
    running game moves it whole with its collision (house_live, like a building); else the O4 bucket."""
    if f["props"].get("own_location") and f["kind"] == "static":
        name = "%s_%s" % (default, re.sub(r"[^a-z0-9_]+", "_", f["name"].lower()).strip("_"))
        if f["props"].get("location") or f["props"].get("location_grid"):
            raise StepError("%s: own_location and location / location_grid exclude each other" % f["name"])
        return name
    return bucket(f, default)


import json  # noqa: E402

MESH_DIR = "models/jc3mod/s3d/"


def mesh_file(b, f):
    """S3D-M: absolute path of the .npz a static entity's `mesh` prop names (relative to its layer folder), or None."""
    m = f["props"].get("mesh")
    if not m:
        return None
    p = m if os.path.isabs(m) else os.path.join(f["layer"]["_dir"], m)
    if not os.path.isfile(p):
        raise StepError("%s: mesh %s not found" % (f["name"], p))
    return p


def mesh_dds(f):
    """{(material index, role): absolute .dds path} of an entity's mesh_opts.materials[*].dds (relative to its layer folder)."""
    out = {}
    for i, mt in enumerate((f["props"].get("mesh_opts") or {}).get("materials") or []):
        for role, fn in ((mt.get("dds") if isinstance(mt, dict) else None) or {}).items():
            p = fn if os.path.isabs(fn) else os.path.join(f["layer"]["_dir"], fn)
            if not os.path.isfile(p):
                raise StepError("%s: texture %s not found" % (f["name"], p))
            out[(i, role)] = p
    return out


def mesh_asset(b, f):
    """Model path (without .lod) of an entity with a `mesh`: <stem>_<hash of the mesh file + options + texture files>: a changed
    mesh is a new path (the engine keeps the first copy of a path), equal meshes share one model."""
    import hashlib
    import json
    p = mesh_file(b, f)
    h = hashlib.sha1(open(p, "rb").read() + json.dumps(f["props"].get("mesh_opts", {}), sort_keys=True).encode())
    for k, q in sorted(mesh_dds(f).items()):
        h.update(open(q, "rb").read())
    stem = re.sub(r"[^a-z0-9_]+", "_", os.path.splitext(os.path.basename(p))[0].lower()).strip("_")
    return "%s%s_%s" % (MESH_DIR, stem, h.hexdigest()[:8])


def new_meshes(b):
    """{model path: {"mesh": .npz, + mesh_opts}} of the static entities that carry a mesh (statics_place spec `new_meshes`);
    the .dds paths of its materials are made absolute."""
    out = {}
    for f in b.of("static"):
        if f["props"].get("mesh"):
            o = json.loads(json.dumps(f["props"].get("mesh_opts", {})))
            for (i, role), q in mesh_dds(f).items():
                o["materials"][i]["dds"][role] = q
            out[mesh_asset(b, f)] = dict(o, mesh=mesh_file(b, f))
    return out


def objects(b):
    """statics_place spec objects of the static, plant and occluder entities."""
    num = jp.num
    st = []
    default = b.loc.get("statics", "island_statics")
    for f in b.of("static", "plant", "occluder"):
        w, p = f["world"], f["props"]
        if f["kind"] == "occluder":                            # O5: a box of the location's .obc
            o = {"kind": "occluder", "pos": [num(v) for v in w.pos]}
        elif f["kind"] == "plant":                             # O5: a vanilla vegetation model as a near, collision-less MDIC
            asset = p.get("asset") or p.get("species") or PLANT_SPECIES   # instance, as vanilla places hedges and ivy
            o = {"asset": asset, "pos": [num(v) for v in w.pos], "bundle": p.get("bundle", PLANT_BUNDLE),
                 "collision": p.get("collision", PLANT_COLLISION)}
        else:
            o = {"asset": (mesh_asset(b, f) + ".lod") if p.get("mesh") else p["asset"], "pos": [num(v) for v in w.pos]}
        if p.get("ground", True):
            o["y"] = "ground"
        o.update(w.spec(num), **strip(p, "ground", "asset", "species", "own_location", "mesh", "mesh_opts", *STREAM))
        models.resolve(b, f, o)                                # S3D-X: asset "project:<name>" -> the imported model's path
        if f["kind"] == "static":
            vanilla_collision(NAME, f, o)
        if f["kind"] != "occluder":
            distant_lights.apply_object_dials(b, f, o)         # O6c: clip / lod_factor of the detail zone (only when not default)
        loc = location_of(f, default)
        if loc != default:                                     # O4; only when set, so default projects keep today's bytes
            o["location"] = loc
        st.append(o)
    return st


def plan(b):
    cx, cz = b.cell
    H = heightmap.H(b)
    st = objects(b)
    if st:
        sspec = {"name": b.loc.get("statics", "island_statics"), "folder": b.folder, "index": b.index, "heightmap": H,
                 "cell": [cx, cz], "objects": st}
        nm = new_meshes(b)
        if nm:                                               # S3D-M: models written from a stored mesh (rbm_write.py)
            sspec["new_meshes"] = nm
        imp = models.entries(b, st)
        if imp:                                              # S3D-X: models imported from Blender meshes
            sspec["new_imports"] = imp
        prev = b.index_base

        def do_statics():
            wj(b.d("statics", "statics.json"), sspec)
            b.run("statics", ["statics_place.py", "build", b.d("statics", "statics.json"), b.stage("statics")] +
                  (["--index-from", prev] if prev else []))
        b.step("statics", dict(sspec, ground=ground_sig(H, (cx, cz), st)), ([os.path.join(prev, b.index)] if prev else []) + [m["mesh"] for m in nm.values()] + models.files(imp) + [q for m in nm.values() for mt in (m.get("materials") or []) if isinstance(mt, dict) for q in (mt.get("dds") or {}).values()],
               ["statics_place.py"], do_statics)
