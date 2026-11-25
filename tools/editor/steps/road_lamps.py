"""Step road_lamps (S3D-L): street lights along the roads whose `lamps` option is on: whole vanilla street-light prefabs, as fresh
objects of a location of their own (<layer>_lamps_roaddecoration), written by objects_place.py. The rows come from road_lamps.generate()
(docs/roads.md §5c); the step runs after `tracks` (it reads the curve files the heightmap step wrote and the junction report of `tracks`)
and is its own step so a road edit rebuilds the lamps' location only, never the props'."""
import json
import os
import re
import shutil

import numpy as np

import r6_track
import road_lamps
from . import context, heightmap
from .context import StepError, ground_sig, jp, worldlayout, wj

NAME = "road_lamps"
VANILLA_HALF = 6.0                  # m: half width assumed for the vanilla roads near a lamp (the graph has no mesh width)
VANILLA_REACH = 80.0                # m round the lamp roads' bounding box in which vanilla roads count as carriageways


def location_base(b):
    """Name of the lamps' location of a single-cell layer; a bigger world gets one per LOD 12 cell (location_for)."""
    return road_lamps.location_name(b.loc.get("roads", "island_roads"))


def location_for(b):
    """None (a vanilla-layout world: every lamp in the one location) or a function (x, z) -> location name (a bigger world: one
    location per LOD 12 cell, like the road locations)."""
    if worldlayout.is_vanilla():
        return None
    roads = b.loc.get("roads", "island_roads")

    def name(x, z):
        c = (int((x - worldlayout.OX) // worldlayout.CELL12), int((z - worldlayout.OZ) // worldlayout.CELL12))
        return road_lamps.location_name(roads, c)
    return name


def is_lamp_location(b, name):
    """Does `name` belong to this step (props / statics / buildings may not use it)?"""
    base = re.sub(r"_roads$", "", b.loc.get("roads", "island_roads"))
    return re.fullmatch(re.escape(base) + r"_lamps(_c\d\d_\d\d)?" + road_lamps.LOCATION_SUFFIX, name) is not None


def lamp_roads(b):
    """[(entity, options)] of the road entities that ask for lamps (options = road_lamps.options)."""
    out = []
    for f in b.of("road"):
        try:
            o = road_lamps.options(f["props"])
        except road_lamps.LampError as e:
            raise StepError("road %s: %s" % (f["name"], e))
        if o:
            out.append((f, o))
    return out


def curve_files(b):
    """[(entity, curve spec read from its curve file)] of every road of the build: what tracks resolves (follow roads re-pointed, laid on
    bridge decks), so the lamps stand where the road mesh is."""
    out = []
    for f, cv, cp in heightmap.curves(b):
        if cv["kind"] != "road":
            continue
        try:
            out.append((f, json.load(open(cp, encoding="utf-8"))))
        except OSError:
            out.append((f, cv))
    return out


def vanilla_roads(bbox):
    """[{"xz", "half"}] of the vanilla road edges that come within VANILLA_REACH of the bounding box (x0, z0, x1, z1): the carriageways a
    lamp must stay off. The edge splines' control points joined by straight lines at 1 m (a bend is a few cm off the true curve)."""
    x0, z0, x1, z1 = bbox
    _, edges, _, _, _ = r6_track.graph_nodes("vanilla")
    out = []
    for _, _, sp, _ in edges.values():
        if sp is None or len(sp) < 2:
            continue
        if (sp[:, 0].max() < x0 - VANILLA_REACH or sp[:, 0].min() > x1 + VANILLA_REACH or
                sp[:, 2].max() < z0 - VANILLA_REACH or sp[:, 2].min() > z1 + VANILLA_REACH):
            continue
        seg = np.hypot(*np.diff(sp[:, [0, 2]], axis=0).T)
        s = np.concatenate([[0.0], np.cumsum(seg)])
        t = np.arange(0.0, s[-1] + 1e-9, 1.0)
        out.append({"xz": np.stack([np.interp(t, s, sp[:, 0]), np.interp(t, s, sp[:, 2])], axis=1), "half": VANILLA_HALF})
    return out


def junction_nodes(cvs, nets, classes, lines):
    """[{"x", "z", "clear"}] of the junction nodes (degree >= 3) of the build's roads: clear = the widest incident road's half width + 8 m,
    26 m where `tracks` puts (or tries to put) a vanilla junction model (junction_place's own rule: a T or X node of two-lane asphalt roads
    that did not ask for `none`; the model reaches 24 m). The rule is read from junction_place, not from the tracks step's output, so the
    editor's preview and the build agree before any build has run."""
    import junction_place
    rcls = [r6_track.road_class(cv.get("preset"))[0] for cv in cvs]
    out = []
    for key, cl in classes.items():
        if cl["ends"] < 3:
            continue
        pos = np.asarray(cl["pos"], float)
        halves = [float(lines[i]["half"].max()) for i, _ in cl["members"]] + ([VANILLA_HALF] if cl["ext"] is not None else [])
        clear = max(halves, default=VANILLA_HALF) + road_lamps.JUNCTION_AUTO
        if cl["ends"] in (3, 4) and cl["ext"] is None and len(cl["members"]) >= 2:
            want = junction_place.requested(cvs, nets, key)
            plain = all((rcls[i]["size"], rcls[i]["visual_type"]) == (junction_place.ROAD_SIZE, junction_place.ROAD_VISUAL)
                        for i, _ in cl["members"])
            if want != "none" and (want != "auto" or plain):
                clear = max(clear, road_lamps.JUNCTION_MODEL)
        out.append({"x": float(pos[0]), "z": float(pos[2]), "clear": clear})
    return out


def rows_of(b, ground=None, positions=False):
    """(rows, report) of the layer: road_lamps.generate over every road of the build. Rows without lamps -> ([], report)."""
    asked = lamp_roads(b)
    if not asked:
        return [], {"lamps": 0, "dropped": {}, "roads": {}, "warnings": []}
    cvs = curve_files(b)
    try:
        nets, classes = r6_track.resolve([cv for _, cv in cvs])
    except SystemExit as e:                       # the tracks step reports the same problem; lamps need a resolved network
        raise StepError("road_lamps: %s" % e)
    lines = [road_lamps.line_of(cv, net) for (_, cv), net in zip(cvs, nets)]
    opts = {f["name"]: o for f, o in asked}
    roads = [{"name": f["name"], "line": ln, "props": opts.get(f["name"])} for (f, _), ln in zip(cvs, lines)]
    allxz = np.vstack([ln["xz"] for ln in lines])
    bbox = (allxz[:, 0].min(), allxz[:, 1].min(), allxz[:, 0].max(), allxz[:, 1].max())
    avoid = [(f["world"].pos[0], f["world"].pos[2]) for f in b.of("prop", "static", "light")]
    rows, rep = road_lamps.generate(roads, nodes=junction_nodes([cv for _, cv in cvs], nets, classes, lines),
                                    others=vanilla_roads(bbox), ground=ground, avoid=avoid, location=location_for(b),
                                    positions=positions)
    return rows, rep


def plan(b):
    cx, cz = b.cell
    if not lamp_roads(b):                         # no lamps: no step and no old output (a stage left by an earlier build must not ship)
        shutil.rmtree(b.stage(NAME), ignore_errors=True)
        if os.path.exists(b.d(NAME, "stamp.json")):
            os.remove(b.d(NAME, "stamp.json"))
        return
    H = heightmap.H(b)
    import terrain_gen
    hm = terrain_gen.HeightmapIsland(H, cx, cz)
    rows, rep = rows_of(b, ground=lambda x, z: float(hm(x, z)))
    wj(b.d(NAME, "report.json"), rep)
    name = location_base(b)
    drops = ", ".join("%s %d" % kv for kv in sorted(rep["dropped"].items()))
    print("  road_lamps: %d street lights on %d roads%s" % (rep["lamps"], len(rep["roads"]), " (dropped: %s)" % drops if drops else ""),
          flush=True)
    for w in rep["warnings"]:
        print("  road_lamps: WARNING: " + w, flush=True)
        context.issue("warning", NAME, w)
    for road, r in sorted(rep["roads"].items()):
        if r["candidates"] and not r["lamps"]:
            msg = "road %s: no street light fits (%d places, all dropped: %s)" % (
                road, r["candidates"], ", ".join("%s %d" % kv for kv in sorted(r["dropped"].items())))
            context.issue("warning", NAME, msg, entity=road)
    if not rows:                                  # every lamp was dropped: nothing to write
        shutil.rmtree(b.stage(NAME), ignore_errors=True)
        if os.path.exists(b.d(NAME, "stamp.json")):
            os.remove(b.d(NAME, "stamp.json"))
        return
    prev = b.index_base
    spec = {"name": name, "folder": b.folder, "index": b.index, "heightmap": H, "cell": [cx, cz], "objects": rows}

    def do_lamps():
        wj(b.d(NAME, "objects.json"), spec)
        b.run(NAME, ["objects_place.py", "build", b.d(NAME, "objects.json"), b.stage(NAME)] + (["--index-from", prev] if prev else []))
    b.step(NAME, dict(spec, ground=ground_sig(H, (cx, cz), rows)), ([os.path.join(prev, b.index)] if prev else []),
           ["objects_place.py"], do_lamps)
