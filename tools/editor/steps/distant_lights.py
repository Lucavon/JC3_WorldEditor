"""Step distant_lights (O6, wave 3): the project's lights -> entries of the global light list `global/all_lightobjects.light_infoc`
(the distant night dots seen from kilometres away; docs/research/O6_distant_lod.md). Runs after `landmarks`, before `base_edits`.

Layer key `lights.distant`: `off` (default; no stage, nothing written: the island stays byte-identical), `auto` (every light the
locations mark `has_distant_lod` = 1: placed lights with Distant dot on / auto-point, the street / wall-lamp prefabs, the lights
of cloned vanilla buildings), `all` (every light). The file is vanilla's list plus our entries (one global list, merger adapter
ad_adf); the engine reads it once at start (sync_plan: restart). Also the per-entity resolvers props.py / statics.py call:
light_flag (has_distant_lod of a placed light) and apply_object_dials (clip / lod_factor of props and statics from the detail
dials `object.clip` / `object.lod_factor`).
"""
import hashlib
import os
import shutil

from .context import StepError, issue, tree_files, wj

NAME = "distant_lights"
FILE = "global/all_lightobjects.light_infoc"
SCAN = ("locations", "bridges", "props", "statics")        # the steps whose stages hold .blo files with lights
EXT = (".nl", ".fl", ".bl", ".blo")
MODES = ("off", "auto", "all")


def mode(b):
    m = (b.layer.get("lights") or {}).get("distant", "off")
    if m not in MODES:
        raise StepError("lights.distant: %r, one of %s" % (m, ", ".join(MODES)))
    return m


# ---------------------------------------------------------------- per-entity resolvers (props.py / statics.py)
def light_flag(b, f):
    """`distant` spec value of a placed light entity: True (has_distant_lod 1) or None (leave the writer's 0). The entity's own
    Distant dot (on | off) wins; auto / absent follows the detail dial `light.distant` (zone or entity override: auto | on | off),
    and `auto` = a point light when the layer's lights.distant is auto / all (a spot light has no dot of its own)."""
    own = f["props"].get("distant", "auto")
    if own == "auto" and getattr(b, "detail", None) is not None:
        own = b.detail.entity_value("light.distant", f)
    if own == "on":
        return True
    if own == "off":
        return None
    return True if mode(b) != "off" and not f["props"].get("spot") else None


def apply_object_dials(b, f, o):
    """Fill `clip` / `lod_factor` of a prop / static spec object from the detail dials where the entity has no value of its own
    (zone `object.clip` on | off | default, `object.lod_factor` F, 0 = the model's own factor)."""
    if getattr(b, "detail", None) is None:
        return
    if "clip" not in o:
        c = b.detail.entity_value("object.clip", f)
        if c != "default":
            o["clip"] = c == "on"
    if o.get("lod_factor") is None:
        o.pop("lod_factor", None)
        v = b.detail.entity_value("object.lod_factor", f)
        if v:
            o["lod_factor"] = v


# ---------------------------------------------------------------- the step
def sources(b):
    """The .nl / .fl / .bl / .blo files the build wrote (what assemble() would copy), sorted."""
    out = []
    for step in SCAN:
        sd = b.stage(step)
        if os.path.isdir(sd) and os.path.exists(b.d(step, "stamp.json")):
            out += [p for r, p in sorted(tree_files(sd).items()) if r.endswith(EXT)]
    return out


def plan(b):
    m = mode(b)
    if m == "off":
        for f in b.of("light"):
            if f["props"].get("distant") == "on":
                issue("warning", NAME, "light '%s' has Distant dot on, but the island's Lights > distant is off: no dot "
                      "(switch it to auto)" % f["name"], f["id"], [f["world"].pos[0], f["world"].pos[2]])
        if os.path.isdir(b.d(NAME)):
            shutil.rmtree(b.d(NAME))
        return
    b.join()                    # the concurrent steps (bridges ...) have written their stages
    import distant_lights as dl
    srcs = sources(b)
    vanilla = dl.vanilla_bytes()
    out = os.path.join(b.stage(NAME), *FILE.split("/"))

    def do():
        rep = dl.build(out, srcs, m, vanilla=vanilla, report=None)
        wj(b.d(NAME, "report.json"), rep)
        for p in rep["problems"]:
            print("  warning: " + p["msg"], flush=True)
            issue(p["severity"], NAME, p["msg"], None, p["pos"])
        print("  distant_lights (%s): %d dot(s) added to the %d vanilla ones, %d light(s) skipped or re-keyed"
              % (m, len(rep["entries"]), rep["vanilla"], len(rep["problems"])), flush=True)
    b.step(NAME, {"mode": m, "vanilla": hashlib.sha1(vanilla).hexdigest()}, srcs, ["distant_lights.py"], do)
