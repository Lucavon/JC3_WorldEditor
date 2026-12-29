"""road_check: everything the build refuses about the roads and rails of a project, without building it (the editor's red marks).

Usage (from workspace/):
  python tools/editor/road_check.py <project.jc3proj> [--entities FILE] [--layer ID] [--material] [--json FILE]
  python tools/editor/build.py check-roads <same arguments>

It runs the builder's own code on the roads and rails only, on the ground the real heightmap step starts from:
  1. the curve files (steps/heightmap.curves: the same flattening, bridge laying and junction remapping as a build),
  2. rail_problem (steps/tracks: rails are closed loops without junctions),
  3. r6_track follow + bake + sites (the corridors) on the ground, 4. road_rules (FLAT, WIDTH, VEG) and the junction /
     network errors r6_track.resolve raises (a junction point too far from its target, an open rail ...).
  Steps 3 and 4 run in memory through road_window.window (RL-2: the function the live road worker runs too); the baked ground keeps
  the layer's extent (before RL-2 the baked file had no extent sidecar and a layer of several cells was read as one).
Ground: the last build's `work/heightmap/pads.npy` (pads and sculpt baked in, roads not) when it is at least as new as the editor
export `<build>/editor/<layer>_ground.npy` (heightsrc.py), else that export (made when missing). Buildings' own pads are only in
the first. `--entities FILE`: the layer's entities as the editor holds them (JSON `{"entities": [...]}` or `{layer id: [...]}`, the
shape of entities.json), so unsaved edits are checked; the project on disk supplies everything else.
`--material`: also the VEG test on the generator's material weights (slow: loads the terrain generator; the build always runs it).

Output (stdout, or --json FILE): one JSON object
  {"ok": bool, "errors": n, "warnings": n, "roads": n, "seconds": s, "note": text | null,
   "issues": [{"severity": "error" | "warning", "rule": "FLAT" | "WIDTH" | "VEG" | "JUNCTION" | "NETWORK" | "RAIL" | ...,
               "kind": "road" | "rail", "entity": id, "name": text, "msg": the build's own message, "pos": [x, z] | null,
               "runs": [[[x, z], ...], ...]  (the failing stretches, world metres; [] = the whole line / not a stretch),
               "also": true (a copy for the OTHER line of a crossing: marks it too, not counted),
               "segments": [i, ...]  (control-point segments i..i+1 the stretches lie on),
               "nodes": [i, ...]  (control points attached to them)}]}
Exit code 1 when an error is listed (as a failing build would). The issues are the build's messages: nothing here judges a road.
"""
import contextlib
import io
import json
import math
import os
import re
import shutil
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from steps import context as ctx  # noqa: E402
from steps.context import WS, Build, StepError, jp  # noqa: E402

sys.path.insert(0, os.path.join(WS, "tools", "re"))
import r6_track  # noqa: E402
import road_rules  # noqa: E402

_WHO = re.compile(r"^(road|rail) ([^\s:]+)")
_AT = re.compile(r"\((-?\d+(?:\.\d+)?), (-?\d+(?:\.\d+)?)\)")
_RULE = re.compile(r"rule ([A-Z]+)")
_CROSSES = re.compile(r"it crosses ([^\s:]+) there without a junction")


def _ground(b, layer, out_dir):
    """(path of the ground heightmap copy in out_dir, source path, note). pads.npy of the last build, else the editor export."""
    from steps import heightmap
    bdir = os.path.join(WS, b.proj.meta.get("build", {}).get("out", "build/" + b.proj.name))
    lid = layer["id"]
    d = os.path.basename(layer["_dir"])
    export = os.path.join(bdir, "editor", lid + "_ground.npy")
    pads = [os.path.join(bdir, "layers", d, "work", "heightmap", "pads.npy"), os.path.join(bdir, "work", "heightmap", "pads.npy")]
    pads = next((p for p in pads if os.path.exists(p)), None)
    if pads and (not os.path.exists(export) or os.path.getmtime(pads) >= os.path.getmtime(export)):
        src, note = pads, None
    else:
        if not os.path.exists(export):
            import heightsrc
            r = heightsrc.export(b.proj.path, out=bdir, only=lid)
            if r.get("errors") or not os.path.exists(export):
                return None, None, "no ground to check on: %s" % "; ".join(r.get("errors") or ["export failed"])
        src, note = export, "checked on the terrain without buildings' pads (no build of this project yet or its sculpt is newer)"
    dst = os.path.join(out_dir, "pads.npy")
    shutil.copyfile(src, dst)
    side = src + ".json"
    ex = heightmap.extent(b)
    if os.path.exists(side):
        shutil.copyfile(side, dst + ".json")
    elif ex.get("cells"):
        with open(dst + ".json", "w") as fh:
            json.dump({"cells": ex["cells"]}, fh)
    return dst, src, note


def segment_of(cv_pts, closed, pts):
    """For each [x, z] of pts the index i of the control-point segment (i -> i + 1) of the road's spline it lies on (the nearest of
    the spline's samples; the spline is r6_track's Catmull-Rom, as follow_points evaluates it)."""
    P = np.asarray(cv_pts, float)
    n = len(P)
    Q = np.vstack([P[-1:], P, P[:2]]) if closed else np.vstack([2 * P[0] - P[1], P, 2 * P[-1] - P[-2]])
    xs, ids = [], []
    for i in range(n if closed else n - 1):
        for t in np.linspace(0.0, 1.0, 17):
            q = r6_track.cat_eval(Q, i + 1, t)
            xs.append([q[0], q[2]])
            ids.append(i)
    xs, ids = np.asarray(xs), np.asarray(ids)
    out = []
    for p in pts:
        out.append(int(ids[int(np.argmin(np.hypot(xs[:, 0] - p[0], xs[:, 1] - p[1])))]))
    return out


def _nodes(segs, n, closed):
    s = set()
    for i in segs:
        s.add(i)
        s.add((i + 1) % n if closed else min(i + 1, n - 1))
    return sorted(s)


def _split(msg):
    who, at = _WHO.match(msg), _AT.search(msg)
    rule = _RULE.search(msg)
    return (who.group(2) if who else None), ((float(at.group(1)), float(at.group(2))) if at else None), (rule.group(1) if rule else None)


class Issues(list):
    """The issue rows of one check (the output format above). ents: {line name: {"id", "kind", "points" (the entity's control points,
    world), "closed"}}; origin: the layer's (x, z) (a message naming "(0, 0)" is in the road's own frame)."""

    def __init__(self, ents, origin):
        super().__init__()
        self.ents, self.origin = ents, origin
        self.bores = []                      # RD-11: the road tunnels the check's ground gives (bore_rows), for the map layer

    def add(self, severity, rule, kind, name, msg, pos=None, runs=None, segs=None, n=0, closed=True, also=False):
        e = self.ents.get(name, {})
        ox, oz = self.origin
        if pos is not None and abs(pos[0]) < 1e-6 and abs(pos[1]) < 1e-6:     # the build names a point in the road's own frame ("at (0, 0)"): say the real place
            real = runs[0][len(runs[0]) // 2] if runs else ([e["points"][0][0] + ox, e["points"][0][2] + oz] if e else None)
            if real is not None:
                pos = (real[0], real[1])
                msg = msg.replace("(0, 0)", "(%d, %d)" % (round(real[0]), round(real[1])), 1)
        nodes = _nodes(segs or [], n, closed) if segs else []
        if not nodes and e:       # not a stretch: the control point nearest to the place the message names, else every point (a rail)
            P = e["points"]
            nodes = ([int(np.argmin([math.hypot(q[0] - pos[0], q[2] - pos[1]) for q in P]))] if pos is not None
                     else list(range(len(P))))
        self.append({"severity": severity, "rule": rule, "kind": kind or e.get("kind", "road"), "entity": e.get("id"), "name": name,
                     "msg": msg, "pos": None if pos is None else [round(pos[0], 1), round(pos[1], 1)], "runs": runs or [],
                     "segments": segs or [], "nodes": nodes, "also": also})

    def network(self, e):
        """The row of a refused network (SystemExit of r6_track.resolve / base_cuts: junction too far, unknown preset, open road with one
        point ...)."""
        msg = str(e.code) if not isinstance(e.code, int) else "road network refused (exit %s)" % e.code
        name, at, _ = _split(msg)
        self.add("error", "NETWORK", self.ents.get(name, {}).get("kind"), name, msg, at)

    def rules(self, errors, warnings, spans):
        """The rows of road_rules' messages, with the failing stretches (spans), the control-point segments and nodes they lie on."""
        ents = self.ents
        by = {}
        for sp in spans:
            by.setdefault((sp["road"], sp["rule"]), []).extend(sp["runs"])
        for severity, lines in (("error", errors), ("warning", warnings)):
            for msg in lines:
                name, at, rule = _split(msg)
                e = ents.get(name, {})
                if rule is None:
                    rule = "BANKED" if "banked" in msg else ("FLAT" if "off the spline" in msg else "ROAD")
                runs = by.get((name, rule), []) if severity == "error" else []
                segs = sorted(set(segment_of(e["points"], e["closed"], [p for r in runs for p in r]))) if runs and e else []
                self.add(severity, rule, "road", name, msg, at, runs, segs, len(e.get("points", [])), e.get("closed", True))
                x = _CROSSES.search(msg)           # "... it crosses <other> there without a junction": the other line is as much at fault
                if x and x.group(1) in ents and x.group(1) != name and runs:
                    o = ents[x.group(1)]
                    osegs = sorted(set(segment_of(o["points"], o["closed"], [p for r in runs for p in r])))
                    self.add(severity, rule, o["kind"], x.group(1), msg, at, runs, osegs, len(o["points"]), o["closed"], True)


def line_curves(b):
    """(curves, issues so far): steps/heightmap.curves of the build's lines (the same flattening, bridge laying and junction remapping as
    a build) and the rows of what refuses them (a curve the step refuses, an open or joined rail). Issues.ents holds the lines' entity
    points (the control points the editor's marks name)."""
    from steps import heightmap, tracks
    issues = Issues({}, jp.layer_origin(b.layer))
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            cs = heightmap.curves(b)
        except StepError as e:
            cs = []
            issues.append({"severity": "error", "rule": "CURVE", "kind": "road", "entity": None, "name": None, "msg": str(e),
                           "pos": None, "runs": [], "segments": [], "nodes": [], "also": False})
    for f, cv, _ in cs:
        issues.ents[f["name"]] = {"id": f["id"], "kind": f["kind"], "points": cv["points"], "closed": r6_track.curve_closed(cv)}
    for f, cv, _ in cs:
        if f["kind"] == "rail":
            m = tracks.rail_problem(f["name"], f["props"])
            if m:
                issues.add("error", "RAIL", "rail", f["name"], m)
    return cs, issues


def _material(out, cell, hm_range):
    """The `material` factory of road_window.window for the VEG test on the generator's weights, which reads files: the baked map and the
    sites are written to `out` (heightmap.npy with its extent sidecar, sites.json) first."""
    def make(hm, sites):
        h, s = os.path.join(out, "heightmap.npy"), os.path.join(out, "sites.json")
        mm = np.lib.format.open_memmap(h, mode="w+", dtype=np.float32, shape=(hm.rows, hm.cols))
        for r in range(0, hm.rows, 1024):
            mm[r:r + 1024] = np.asarray(hm.a[r:min(r + 1024, hm.rows), 0:hm.cols], dtype=np.float32)
        mm.flush()
        del mm
        with open(h + ".json", "w") as fh:
            json.dump({"cells": [int(round(hm.width / r6_track.CELL)), int(round(hm.depth / r6_track.CELL))]}, fh)
        with open(s, "w") as fh:
            json.dump(sites, fh)
        return road_rules.Material(s, h, cell, hm_range)
    return make


def bore_rows(strokes):
    """The map layer's rows of the road tunnels r6_track.bore_curves found: [{"road", "line": [[x, z], ...] (world, along the road), "y0", "y1" (the road height at
    the ends), "length", "r"}] (strokes: [(curve index, op-log record)], the dabs every 4 m along the bore, from r m before its portal to r m past the other)."""
    out = []
    for _k, rec in strokes:
        d = rec.get("dabs") or []
        if len(d) < 2:
            continue
        r = float(rec.get("r", 0.0))
        line = [[round(a[0], 1), round(a[2], 1)] for a in d]
        length = sum(((line[i + 1][0] - line[i][0]) ** 2 + (line[i + 1][1] - line[i][1]) ** 2) ** 0.5 for i in range(len(line) - 1))
        out.append({"road": rec.get("road"), "line": line, "y0": round(d[0][1], 1), "y1": round(d[-1][1], 1), "length": round(max(0.0, length - 2 * r), 1), "r": round(r, 2)})
    return out


def check_layer(proj, layer, entities=None, material=False, tmp=None):
    """Issues of one island layer: (issues, number of roads, note). The corridor work is road_window.window over the whole layer (every
    block a corridor reaches), in memory: the same bake, corridors and rules as the build's heightmap step."""
    import road_window
    if entities is not None:
        layer["_entities"] = entities
    out = tmp or os.path.join(WS, "build", "road_check", proj.name, layer["id"])
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    b = Build(proj, out, None, None, True, 1, layer=layer, extra_layers=False)
    b.pool.shutdown(wait=False)
    note = None
    cs, issues = line_curves(b)
    roads = [c for c in cs if c[0]["kind"] == "road"]
    if any(i["severity"] == "error" and i["rule"] == "RAIL" for i in issues) or not cs:
        return issues, len(roads), note
    gpath, _, note = _ground(b, layer, out)
    if gpath is None:
        return issues, len(roads), note
    cell = b.cell
    hm = r6_track.HM(gpath, r6_track.cell_origin({"--cell": "%d,%d" % cell}))
    cvs = [json.loads(json.dumps(cv)) for _, cv, _ in cs]          # the build writes the curve files and its tools read them back
    labels = [os.path.join(out, os.path.basename(cp)) for _, _, cp in cs]
    spans = []
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            if any(cv.get("terrain") == "follow" or cv.get("sculpt3d") for cv in cvs):
                from steps import heightmap
                text = heightmap.sculpt3d_text(b) if any(cv.get("sculpt3d") for cv in cvs) else ""
                import sculpt3d_surface               # (a follow road through the layer's 3D sculpt: its floors, as the build)
                r6_track.follow_curves(hm, cvs, labels, sculpt=sculpt3d_surface.Surfaces(hm, text) if text else None)
            nets, classes = r6_track.resolve(cvs)
            if any(cv["kind"] == "road" for cv in cvs):
                strokes = r6_track.bore_curves(hm, cvs, nets)     # RD-11: the build's bores (the ground over them is not checked)
                issues.bores = bore_rows(strokes)
            w = road_window.window(hm, cvs, nets, classes, labels=labels, sites={"cell": list(cell), "sites": []}, rules=bool(roads),
                                   material=_material(out, cell, b.hm_range) if material else None, spans=spans)
    except SystemExit as e:
        issues.network(e)
        return issues, len(roads), note
    issues.rules(w["errors"], w["warnings"], spans)
    return issues, len(roads), note


def check_project(path, entities=None, layer=None, material=False):
    t0 = time.time()
    proj = jp.Project(path)
    res = {"ok": True, "errors": 0, "warnings": 0, "roads": 0, "note": None, "issues": [], "bores": []}
    for lay in proj.layers:
        if lay.get("kind") != "island" or not lay.get("enabled", True) or (layer and lay["id"] != layer):
            continue
        ents = None
        if entities is not None:
            ents = entities["entities"] if "entities" in entities else entities.get(lay["id"])
        issues, n, note = check_layer(proj, lay, ents, material)
        res["issues"] += issues
        res["bores"] += getattr(issues, "bores", [])
        res["roads"] += n
        res["note"] = res["note"] or note
    own = [i for i in res["issues"] if not i["also"]]
    res["errors"] = sum(1 for i in own if i["severity"] == "error")
    res["warnings"] = len(own) - res["errors"]
    res["ok"] = res["errors"] == 0
    res["seconds"] = round(time.time() - t0, 2)
    return res


def main(argv):
    opts, pos, it = {}, [], iter(argv)
    for a in it:
        if a in ("--entities", "--layer", "--json"):
            opts[a] = next(it)
        elif a == "--material":
            opts[a] = True
        else:
            pos.append(a)
    if len(pos) != 1:
        sys.exit(__doc__)
    ents = json.load(open(opts["--entities"], encoding="utf-8")) if "--entities" in opts else None
    res = check_project(pos[0], ents, opts.get("--layer"), "--material" in opts)
    text = json.dumps(res, ensure_ascii=False)
    if "--json" in opts:
        open(opts["--json"], "w", encoding="utf-8").write(text)
        for i in res["issues"]:
            if not i["also"]:
                print("  %s: %s" % (i["severity"].upper(), i["msg"]))
        print("road check: %d roads, %d errors, %d warnings (%.1f s)" % (res["roads"], res["errors"], res["warnings"], res["seconds"]))
    else:
        print(text)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
