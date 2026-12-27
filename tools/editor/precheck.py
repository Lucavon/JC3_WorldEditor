"""Builder pre-check (UI round 3, R3-e; plan §R3.1 "Builder pre-checks"): the build's PRE-CHECKABLE rules (they need only project
data) run without building anything, so the editor can show them within seconds of an edit and Build / Play refuse before writing.

    python tools/editor/build.py check <project.jc3proj> [--entities <overlay.json>] [--json]

`--entities`: the editor's unsaved state, {layer id: [entities in file format]} (as tools/editor/road_check.py takes it). Output with
--json: {"ok", "errors", "warnings", "seconds", "issues": [{rule, severity, entity (id or null), field, text, step, pos ([x, z] world
metres or null: a place without an entity, e.g. a wall too steep for the terrain mesh)}]}; exit 1 when an error is listed. The build runs the same check first (build.py build) and stops with the list before writing anything.

Rules come from three places, each implemented once:
  - jc3proj.validate (the project format) and jc3proj.rule_issues (the schema's declarative rules, shared with the editor);
  - every step's PURE spec functions (PURE below: they derive a tool spec from the project and raise StepError on what the build
    refuses; they write nothing and read no other step's output); a step may add its own check(b) -> (errors, warnings)
    (steps/regions.py: regions, provinces, restart points, settlements and their chaos objects; steps/props.py: chaos props whose
    model can never be destroyed; steps/terrain.py: ground too steep for any terrain mesh, as {text, pos} at its place);
  - the messages are mapped to the editor's rule ids and entity ids (RULES); an unmapped message keeps rule "<step>.refused".
Build-time-only rules (they need build products: the generated ground, the props step's sidecar, the road bake) stay mid-build
failures: the classification table is in build/reports/ui-r3.md (R3-e).
"""
import contextlib
import io
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jc3proj as jp  # noqa: E402
import project_paths  # noqa: E402

## Pure spec functions per step (pre-checkable rules). Each is called with the Build context; StepError = an error of that step.
PURE = {
    "maps": ("shadows", "areas", "water", "occluders"),
    "terrain": ("directions", "cliffs", "mesh", "audio"),
    "population": ("objects", "check_locations"),
    "props": ("check_locations", "objects"),
    "heightmap": ("pad_sites",),
}
## Steps with their own check(b) -> (errors, warnings).
OWN = ("regions", "props", "terrain")

## Builder message -> (rule id, severity override or None, field, how to find the entity: a regex group name holding its name).
RULES = [
    (r"settlement (?P<name>\S+): its centre .* in none of this project's provinces", "settlement.outside_provinces", "points"),
    (r"settlements \S+ and (?P<name>\S+) overlap", "settlement.overlap", "points"),
    (r"chaos object (?P<asset>\S+) at \((?P<x>-?\d+), (?P<z>-?\d+)\) lies inside no settlement border", "chaos.outside_settlement", "chaos"),
    (r"chaos object (?P<asset>\S+) at \((?P<x>-?\d+), (?P<z>-?\d+)\) can never be destroyed", "chaos.not_destructible", "chaos"),
    (r"settlement (?P<name>\S+) has \d+ chaos objects \(> \d+\)", "settlement.too_many_chaos", "points"),
    (r"settlement (?P<name>\S+) is counted but holds no chaos object", "settlement.no_chaos", "type"),
    (r"settlement (?P<name>\S+) has no required chaos object", "settlement.no_required_chaos", ""),
    (r"settlement (?P<name>\S+) is not counted: its chaos object", "settlement.uncounted_chaos", "counted"),
    (r"province (?P<name>\S+) holds a counted settlement", "province.counted_settlement", ""),
    (r"settlement (?P<name>\S+) needs a region with a province", "settlement.needs_region", ""),
    (r"province (?P<name>\S+) leaves region", "province.outside_region", "points"),
    (r"province (?P<name>\S+): Center .* is outside region", "province.centre_outside_region", "points"),
    (r"provinces \S+ and (?P<name>\S+) overlap", "province.overlap", "points"),
    (r"regions \S+ and (?P<name>\S+) overlap", "region.overlap", "points"),
    (r"region (?P<name>\S+): \d+% of its area is in no province", "region.uncovered", ""),
    (r"province (?P<name>\S+) has no restart point", "province.no_restart_point", ""),
    (r"restart point (?P<name>\S+) at \(.*\) is in no province", "restart_point.outside_provinces", "pos"),
    (r"water_box (?P<name>\S+): yaw", "water_box.yaw_steps", "yaw"),
    (r"terrain_occluder (?P<name>\S+): yaw", "terrain_occluder.yaw_steps", "yaw"),
    (r"audio_zone (?P<name>\S+): zone", "audio_zone.zone", "zone"),
    (r"cliff (?P<name>\S+):", "cliff.refused", "points"),
    (r"^(Wall|Ground) too steep here", "terrain.too_steep", ""),
    (r"^3D sculpt: line \d+ of .* is not a stroke", "sculpt3d.bad_line", ""),
    (r"^3D sculpt: the strokes use different voxel sizes", "sculpt3d.voxel_mix", ""),
    (r"^3D sculpt: voxel size .* is coarser than", "sculpt3d.voxel_coarse", ""),
    (r"^3D sculpt: stroke \d+ .* reaches past this layer's terrain", "sculpt3d.outside_layer", ""),
    (r"^3D sculpt: stroke \d+ .* brush, smaller than", "sculpt3d.small_brush", ""),
    (r"^3D sculpt NOT built in the ground patch", "sculpt3d.not_baked", ""),
    (r"^3D sculpt textures stretch on the steep faces here", "sculpt3d.stretch", ""),
]
## The builder's severity says error / warning; a few builder warnings are advice in the editor (they never block anything).
INFO = ("province.counted_settlement", "region.uncovered")


def _entity_of(b, m):
    """The entity id a message names: by name (also the qualified name), or a chaos prop by position."""
    g = m.groupdict()
    if g.get("name"):
        n = g["name"]
        for f in b.flat:
            if f["name"] == n or b.names.qualify(f["name"]) == n:
                return f["id"]
        for f in b.of("region"):  # a region without province children writes one province named by its `province` prop
            pn = str(f["props"].get("province", ""))
            if pn and (pn == n or b.names.qualify(pn) == n):
                return f["id"]
    if g.get("x") is not None:
        x, z = float(g["x"]), float(g["z"])
        best = min((f for f in b.of("prop") if f["props"].get("chaos")),
                   key=lambda f: (f["world"].pos[0] - x) ** 2 + (f["world"].pos[2] - z) ** 2, default=None)
        return best["id"] if best else None
    return None


def to_issue(b, step, severity, text):
    """An issue row of a builder message (a string, or {text, pos} for a place without an entity)."""
    pos = text.get("pos") if isinstance(text, dict) else None
    msg = re.sub(r"^%s: " % step, "", str(text["text"] if isinstance(text, dict) else text))
    for pat, rule, field in RULES:
        m = re.search(pat, msg)
        if m:
            sev = "info" if rule in INFO else severity
            return {"rule": rule, "severity": sev, "entity": _entity_of(b, m), "field": field, "text": msg, "step": step, "pos": pos}
    return {"rule": "%s.refused" % step, "severity": severity, "entity": None, "field": "", "text": msg, "step": step, "pos": pos}


def check_build(b):
    """Issues of one island layer's Build context (no files written)."""
    import importlib
    from steps.context import StepError
    out = []
    sink = io.StringIO()
    for step, fns in PURE.items():
        mod = importlib.import_module("steps." + step)
        for fn in fns:
            try:
                with contextlib.redirect_stdout(sink):
                    getattr(mod, fn)(b)
            except StepError as e:
                out.append(to_issue(b, step, "error", e))
    for step in OWN:
        mod = importlib.import_module("steps." + step)
        with contextlib.redirect_stdout(sink):
            try:
                err, warn = mod.check(b)
            except (StepError, AssertionError) as e:            # (a tool's own assertion, e.g. border points too far apart)
                err, warn = ["%s" % (e.args[0] if isinstance(e, AssertionError) and e.args else e)], []
        out += [to_issue(b, step, "error", e) for e in err] + [to_issue(b, step, "warning", w) for w in warn]
    return out


def check_project(path, entities=None):
    """{"ok", "errors", "warnings", "seconds", "issues"} of a project (entities: the editor's overlay)."""
    from steps.context import Build
    t0 = time.time()
    try:
        proj = jp.Project(path)
    except project_paths.ProjectRefused as e:
        return {"ok": False, "errors": 1, "warnings": 0, "seconds": round(time.time() - t0, 2),
                "issues": [{"rule": "project.refused", "severity": "error", "entity": None, "field": "", "text": str(e), "step": "project"}]}
    if entities:
        for lay in proj.layers:
            if lay["id"] in entities:
                lay["_entities"] = entities[lay["id"]]
    issues = []
    for e in jp.validate(proj):
        issues.append({"rule": "project.invalid", "severity": "error", "entity": _id_in(e, proj), "field": "", "text": e, "step": "project"})
    for r in jp.rule_issues(proj.layers):
        issues.append(dict(r, step="schema"))
    import prefab                                        # S3D-F: prefab.missing / cycle / stale / override_lost (the editor's overlay included)
    for i in prefab.check_entities({l["id"]: l["_entities"] for l in proj.layers}, prefab.project_lookup(path)):
        issues.append(dict(i, field="", step="prefab"))
    if not any(i["rule"] == "project.invalid" and i["entity"] is None for i in issues):
        for lay in proj.layers:
            if lay.get("kind") != "island" or not lay.get("enabled", True):
                continue
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    b = Build(proj, os.path.join(jp.os.path.dirname(path), "_precheck_unused"), None, None, False, 1, layer=lay)
            except SystemExit as e:
                issues.append({"rule": "project.invalid", "severity": "error", "entity": lay["id"], "field": "", "text": str(e), "step": "project"})
                continue
            issues += check_build(b)
            b.pool.shutdown(wait=False)
    seen, uniq = set(), []
    for i in issues:
        k = (i["rule"], i["entity"], i["field"], i["text"], str(i.get("pos")))
        if k not in seen:
            seen.add(k)
            uniq.append(i)
    errs = sum(1 for i in uniq if i["severity"] == "error")
    return {"ok": errs == 0, "errors": errs, "warnings": sum(1 for i in uniq if i["severity"] == "warning"),
            "seconds": round(time.time() - t0, 2), "issues": uniq}


def _id_in(text, proj):
    m = re.search(r"entity (\S+?):", text) or re.search(r"layer (\S+?)[: ]", text)
    if not m:
        return None
    ids = {e.get("id") for l in proj.layers for e in l["_entities"]} | {l.get("id") for l in proj.layers}
    return m.group(1) if m.group(1) in ids else None


def main(argv):
    opts, pos, it = {}, [], iter(argv)
    for a in it:
        if a == "--entities":
            opts[a] = next(it)
        elif a == "--json":
            opts[a] = True
        else:
            pos.append(a)
    if len(pos) != 1:
        sys.exit(__doc__)
    ents = json.load(open(opts["--entities"], encoding="utf-8")) if "--entities" in opts else None
    res = check_project(pos[0], ents)
    if "--json" in opts:
        print(json.dumps(res, ensure_ascii=False))
    else:
        for i in res["issues"]:
            print("%-7s %-34s %-16s %s" % (i["severity"].upper(), i["rule"], i["entity"] or "-", i["text"]))
        print("%d errors, %d warnings (%.1f s)" % (res["errors"], res["warnings"], res["seconds"]))
    sys.exit(1 if res["errors"] else 0)


if __name__ == "__main__":
    main(sys.argv[1:])
