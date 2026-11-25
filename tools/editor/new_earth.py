"""New Earth project: a window of the generated Earth (build/earth/<profile>/cells) as an island project (File > New Earth project... in the editor, W5).

    python -E -P tools/editor/new_earth.py windows [--json]
    python -E -P tools/editor/new_earth.py plan   --window europe65 --cells all|CX,CZ,NX,NZ [--json]
    python -E -P tools/editor/new_earth.py create NAME --window europe65 --cells all|CX,CZ,NX,NZ [--out DIR] [--priority idle|below] [--json]

A window is the generated Earth of one profile (today `europe65`: 16 x 16 cells of 4,096 m on the 65 km world from (-27648, -39936)); a project takes the whole window or a
block of its cells ("custom": any nx x nz block). The project keeps the window's WORLD (so the generated regions and capitals fit it: Import Earth data), its layer covers
only the chosen cells. Nothing is generated here: the cells are the Earth pipeline's output (earth_relief.py), `create` stitches the chosen ones into the layer's heightmap
(streaming, 17 MB per cell) and writes project.json, layer.json (the Earth dials, the climate table) and the lakes inside the block as water boxes. The whole world
is not generated yet (docs/work-plans/world-map.md): it is listed with the reason. The writer is build/w0a/make_project.py (the W0a project writer), used as it is.
"""
import argparse
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import priority  # noqa: E402  (tools/editor/priority.py: the process priority, shared with build.py)

EARTH = os.environ.get("JC3_EARTH_ROOT") or os.path.join(WS, "build", "earth")
CELL_M = 4096.0
NODES_PER_CELL = 2048
NAME_RX = re.compile(r"^[a-z][a-z0-9_]*$")


class NewEarthError(Exception):
    """The window / cells / name can't be made into a project (the message says why)."""


def windows(earth=None):
    """The windows the dialog offers: [{id, label, available, why, cells (per side), size, origin, have (cells with data)}]."""
    earth = earth or EARTH
    out = [{"id": "world", "label": "The whole world", "available": False, "cells": 8, "size": 32768.0, "origin": [-16384.0, -16384.0], "have": 0,
            "why": "The whole world is not generated yet: it needs the world elevation download and its own build (docs/work-plans/world-map.md)."}]
    for prof, label in (("europe65", "Europe"),):
        d = os.path.join(earth, prof, "cells")
        n_cells = 16
        have = len([f for f in os.listdir(d) if f.endswith(".npy")]) if os.path.isdir(d) else 0
        out.append({"id": prof, "label": label, "available": have > 0, "cells": n_cells, "size": 65536.0, "origin": [-27648.0, -39936.0], "have": have,
                    "why": "" if have > 0 else "The Europe cells are not generated (build/earth/%s/cells). Run tools/re/earth_relief.py." % prof})
    return out


def parse_cells(spec, window):
    """'all' or 'CX,CZ,NX,NZ' as (cx0, cz0, nx, nz); checked against the window's cells."""
    n = int(window["cells"])
    if spec in (None, "", "all"):
        return (0, 0, n, n)
    try:
        cx, cz, nx, nz = (int(v) for v in spec.split(","))
    except ValueError:
        raise NewEarthError("cells must be 'all' or CX,CZ,NX,NZ (got %r)" % spec)
    if nx < 1 or nz < 1 or cx < 0 or cz < 0 or cx + nx > n or cz + nz > n:
        raise NewEarthError("cells %s are outside the window's %d x %d cells" % (spec, n, n))
    return (cx, cz, nx, nz)


def plan(window_id, cells_spec, earth=None):
    """What a project of these cells is: origin, size, the heightmap's bytes, the cells that have no data. Raises NewEarthError for what can't be made."""
    earth = earth or EARTH
    win = next((w for w in windows(earth) if w["id"] == window_id), None)
    if win is None:
        raise NewEarthError("unknown window %r (have %s)" % (window_id, ", ".join(w["id"] for w in windows(earth))))
    if not win["available"]:
        raise NewEarthError(win["why"])
    cx, cz, nx, nz = parse_cells(cells_spec, win)
    missing = [(i, j) for j in range(cz, cz + nz) for i in range(cx, cx + nx) if not os.path.isfile(os.path.join(earth, window_id, "cells", "%d_%d.npy" % (i, j)))]
    nodes = (nx * NODES_PER_CELL + 1) * (nz * NODES_PER_CELL + 1)
    return {"window": window_id, "cells": [cx, cz, nx, nz], "origin": [win["origin"][0] + cx * CELL_M, win["origin"][1] + cz * CELL_M],
            "extent_km": [nx * CELL_M / 1000.0, nz * CELL_M / 1000.0], "heightmap_bytes": nodes * 4, "missing": missing, "whole_window": (nx, nz) == (win["cells"], win["cells"])}


def _maker():
    spec = importlib.util.spec_from_file_location("make_project_w0a", os.path.join(WS, "build", "w0a", "make_project.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def create(name, window_id, cells_spec, out_dir, earth=None, build_out=None):
    """Writes `<out_dir>/<name>.jc3proj`. Refuses a bad name, an existing project, a window without data. Returns the project path."""
    if not NAME_RX.match(name or ""):
        raise NewEarthError("the name must start with a letter and use only a-z, 0-9 and _ (got %r)" % name)
    p = plan(window_id, cells_spec, earth)
    if p["missing"]:
        raise NewEarthError("no Earth data for %d of the cells (e.g. %s)" % (len(p["missing"]), "%d_%d" % tuple(p["missing"][0])))
    pdir = os.path.join(out_dir, name + ".jc3proj")
    if os.path.exists(pdir):
        raise NewEarthError("%s already exists" % pdir)
    cx, cz, nx, nz = p["cells"]
    mk = _maker()
    argv = [name, "--cells", "%d,%d,%d,%d" % (cx, cz, nx, nz), "--out", os.path.abspath(out_dir), "--build", build_out or "build/" + name,
            "--climate", "tools/editor/schema/options/climate_default.json"]
    if mk.main(argv) != 0 or not os.path.isfile(os.path.join(pdir, "project.json")):
        raise NewEarthError("the project writer failed")
    return pdir


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("windows", "plan", "create"))
    ap.add_argument("name", nargs="?")
    ap.add_argument("--window", default="europe65")
    ap.add_argument("--cells", default="all")
    ap.add_argument("--out", default=os.path.join(WS, "projects"))
    ap.add_argument("--priority", choices=priority.CHOICES, default="below")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    priority.lower(a.priority)
    try:
        if a.cmd == "windows":
            res = windows()
        elif a.cmd == "plan":
            res = plan(a.window, a.cells)
        else:
            if not a.name:
                ap.error("create needs a NAME")
            res = {"project": create(a.name, a.window, a.cells, a.out), "plan": plan(a.window, a.cells)}
    except NewEarthError as e:
        sys.exit("new_earth: %s" % e)
    print(json.dumps(res) if a.json else json.dumps(res, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
