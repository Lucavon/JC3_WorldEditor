"""Project models (S3D-X): `asset: "project:<name>"` of a prop / static entity -> the generated model path, and the spec's
`new_imports` that objects_place.py / statics_place.py turn into files (mesh_model.install_imports). Not a build step of its own: the
two steps that place models call resolve() while they write their spec."""
import os

from .context import StepError

PREFIX = "project:"


def is_project(asset):
    return isinstance(asset, str) and asset.startswith(PREFIX)


def resolve(b, f, o):
    """Rewrites the spec object `o` of entity `f` when its asset is a project model: `o["asset"]` = the model's .lod, the model's
    own collision default when the entity names none. Collects the import entry in b.shared["imports"]."""
    import import_mesh                      # tools/editor (on sys.path while building)
    asset = o.get("asset")
    if not is_project(asset):
        return
    try:
        lod, entry, rec = import_mesh.resolve(b.proj.path, asset)
    except import_mesh.ModelError as e:
        raise StepError("%s: %s" % (f["name"], e))
    b.shared.setdefault("imports", {})[lod[:-4]] = entry
    o["asset"] = lod
    if "collision" not in o and f["kind"] == "prop":
        o["collision"] = (rec.get("settings") or {}).get("collision", "decomp")
    if (rec.get("settings") or {}).get("decomp") and "decomp" not in o:
        o["decomp"] = rec["settings"]["decomp"]


def entries(b, objs):
    """{model path: entry} of the project models the spec objects `objs` use."""
    imp = b.shared.get("imports", {})
    return {lod[:-4]: imp[lod[:-4]] for lod in {o.get("asset") for o in objs if isinstance(o.get("asset"), str)}
            if lod.endswith(".lod") and lod[:-4] in imp}


def files(ents):
    return [e["mesh"] for e in ents.values()]
