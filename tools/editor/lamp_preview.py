"""Where the street lights of a project's roads would stand (S3D-L): the editor's map dots. The same road_lamps.generate the build runs
(steps/road_lamps.rows_of), on the roads as they are now (unsaved edits via --entities) and on the ground of the project's last build
(heightmap.npy: the water / slope tests; without a build there is no ground and those two tests are skipped, said in "ground").

  python tools/editor/lamp_preview.py <project.jc3proj> [--entities FILE] [--layer ID] [--json FILE]

Output (stdout, or --json FILE): {"ok", "lamps", "roads": {road name: {"style", "lamps", "dropped", "at": [[x, z], ...]}},
"warnings": [...], "ground": bool, "seconds"}. Positions are world metres.
"""
import contextlib
import io
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from steps.context import WS, Build, StepError, jp  # noqa: E402

sys.path.insert(0, os.path.join(WS, "tools", "re"))
import r6_track  # noqa: E402


def last_ground(b, layer):
    """The ground function of the project's last build (heightmap.npy of its heightmap step: the baked ground with the road corridors, the
    one the build puts the lamps on; pads.npy before the corridors as the fallback), or None."""
    bdir = os.path.join(WS, b.proj.meta.get("build", {}).get("out", "build/" + b.proj.name))
    for p in (os.path.join(bdir, "work", "heightmap", "heightmap.npy"), os.path.join(bdir, "work", "heightmap", "pads.npy")):
        if os.path.exists(p):
            hm = r6_track.HM(p, r6_track.cell_origin({"--cell": "%d,%d" % b.cell}))
            return lambda x, z: float(hm(x, z))
    return None


def preview_layer(proj, layer, entities=None):
    from steps import road_lamps as step
    if entities is not None:
        layer["_entities"] = entities
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        b = Build(proj, tmp, None, None, True, 1, layer=layer, extra_layers=False)
        b.pool.shutdown(wait=False)
        ground = last_ground(b, layer)
        with contextlib.redirect_stdout(io.StringIO()):
            rows, rep = step.rows_of(b, ground=ground, positions=True)
    return rep, ground is not None


def preview_project(path, entities=None, layer=None):
    t0 = time.time()
    proj = jp.Project(path)
    res = {"ok": True, "lamps": 0, "roads": {}, "warnings": [], "ground": True, "error": None}
    for lay in proj.layers:
        if lay.get("kind") != "island" or not lay.get("enabled", True) or (layer and lay["id"] != layer):
            continue
        ents = None
        if entities is not None:
            ents = entities["entities"] if "entities" in entities else entities.get(lay["id"])
        try:
            rep, ground = preview_layer(proj, lay, ents)
        except (StepError, SystemExit) as e:
            res.update(ok=False, error=str(e))
            continue
        res["lamps"] += rep["lamps"]
        res["warnings"] += rep["warnings"]
        res["ground"] = res["ground"] and ground
        for name, r in rep["roads"].items():
            res["roads"][name] = {"style": r["style"], "lamps": r["lamps"], "dropped": r["dropped"], "at": r.get("at", [])}
    res["seconds"] = round(time.time() - t0, 2)
    return res


def main(argv):
    opts, pos, it = {}, [], iter(argv)
    for a in it:
        if a in ("--entities", "--layer", "--json"):
            opts[a] = next(it)
        else:
            pos.append(a)
    if len(pos) != 1:
        sys.exit(__doc__)
    ents = json.load(open(opts["--entities"], encoding="utf-8")) if "--entities" in opts else None
    res = preview_project(pos[0], ents, opts.get("--layer"))
    text = json.dumps(res, ensure_ascii=False)
    if "--json" in opts:
        open(opts["--json"], "w", encoding="utf-8").write(text)
        print("lamp preview: %d lamps on %d roads (%.1f s)" % (res["lamps"], len(res["roads"]), res["seconds"]))
    else:
        print(text)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
