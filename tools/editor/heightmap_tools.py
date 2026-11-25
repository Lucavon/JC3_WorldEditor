"""heightmap_tools: a layer's heightmap from inside the editor (gap 2 of build/reports/stamp-gap-research.md, docs/brush-design.md §3.2). Two jobs, both writing a NEW file
in the layer folder and never changing one that exists (the editor then points `terrain.heightmap` at it in one undo step, so undo gives the old file back):

    python -E -P tools/editor/heightmap_tools.py import  PROJECT --src FILE [--layer ID] [--name NAME] [--low M --high M] [--south-up] [--json]
    python -E -P tools/editor/heightmap_tools.py bake    PROJECT [--layer ID] [--name NAME] [--json]
    python -E -P tools/editor/heightmap_tools.py info    PROJECT [--layer ID] [--json]

import: a `.npy` (metres above sea, any float / int dtype) or an image (PNG / TIFF, 8 or 16 bit grey: value 0..max = `--low`..`--high` metres, default the layer's `terrain.hm_range`)
  resampled (bilinear) to the layer's grid, (cells x 2048 + 1) nodes a side, and written as float32 metres, row 0 = Z max. Images are read with north at the TOP (how an image
  viewer shows a map), so they are flipped to the file's convention unless `--south-up`.
bake: the layer's sculpt deltas (`sculpt/<i>_<j>.npy`, 256 x 256 float32 metres at the 2 m nodes, row 0 = the tile's smallest Z) added to the heightmap: the new file is the ground the
  build has been making from file + tiles (the builder adds the deltas to the source before its clamp and fade, so file' = file + deltas gives the same ground).
Only layers up to MAX_CELLS cells a side (the height brush's own guard, heightsrc.MAX_CELLS) and a heightmap on the 2 m grid. The new file's name is unique (`heightmap_baked.npy`,
`heightmap_baked_2.npy` ...). Prints one JSON object with --json: {"ok", "file", "shape", "min", "max", ...} or {"ok": false, "error"}.
"""
import argparse
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jc3proj as jp  # noqa: E402

MAX_CELLS = 8           # heightsrc.MAX_CELLS: the height brush and these tools stop here (a 65 km layer is the Rust port's job)
NODES_PER_CELL = 2048
TILE = 256
STEP = 2.0


class HeightmapError(Exception):
    """The request cannot be done (the message says why)."""


def _layer(proj, layer_id):
    isl = [l for l in proj.layers if l.get("kind") == "island"]
    if layer_id:
        isl = [l for l in isl if l["id"] == layer_id or os.path.basename(l["_dir"]) == layer_id]
    if len(isl) != 1:
        raise HeightmapError("the project has %d matching island layers: name one with --layer" % len(isl))
    return isl[0]


def _cells(lay):
    c = [int(v) for v in lay.get("terrain", {}).get("cells", [1, 1])]
    if max(c) > MAX_CELLS:
        raise HeightmapError("this layer is %d x %d cells: heightmap import and bake stop at %d cells a side (the 65 km layers are rebuilt by the build tools)" % (c[0], c[1], MAX_CELLS))
    return c


def grid_shape(cells):
    return cells[1] * NODES_PER_CELL + 1, cells[0] * NODES_PER_CELL + 1


def unique_name(folder, base):
    stem, ext = os.path.splitext(base)
    name, i = base, 1
    while os.path.exists(os.path.join(folder, name)):
        i += 1
        name = "%s_%d%s" % (stem, i, ext)
    return name


def read_source(path, low, high):
    """(array float32 metres, kind): a .npy as it is, an image mapped from 0..max to low..high."""
    if path.lower().endswith(".npy"):
        a = np.load(path, mmap_mode="r")
        if a.ndim != 2:
            raise HeightmapError("%s is not a 2-D array (shape %s)" % (os.path.basename(path), a.shape))
        return np.asarray(a, dtype=np.float32), "npy"
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    im = Image.open(path)
    if im.mode in ("RGB", "RGBA", "P", "LA"):
        im = im.convert("L")
    a = np.asarray(im)
    if a.ndim != 2:
        raise HeightmapError("%s has %d channels: use a grey image" % (os.path.basename(path), a.ndim))
    top = {np.dtype("uint8"): 255.0, np.dtype("uint16"): 65535.0}.get(a.dtype)
    if top is None:
        return a.astype(np.float32), "image"                      # float / int images are metres already
    return (low + a.astype(np.float32) / top * (high - low)).astype(np.float32), "image"


def resample(a, shape):
    """Bilinear to `shape` (rows, cols) with the corners kept (node 0 and node n-1 are the same places)."""
    if a.shape == shape:
        return a
    from PIL import Image
    im = Image.fromarray(np.ascontiguousarray(a, dtype=np.float32), mode="F")
    # PIL maps pixel centres; stretching by (n-1)/(m-1) keeps the corner nodes: resize via an affine transform
    sy, sx = (a.shape[0] - 1) / (shape[0] - 1), (a.shape[1] - 1) / (shape[1] - 1)
    out = im.transform((shape[1], shape[0]), Image.AFFINE, (sx, 0, 0.5 - 0.5 * sx, 0, sy, 0.5 - 0.5 * sy), resample=Image.BILINEAR)
    return np.asarray(out, dtype=np.float32)


def import_heightmap(project, src, layer_id=None, name=None, low=None, high=None, south_up=False):
    proj = jp.Project(project)
    lay = _layer(proj, layer_id)
    cells = _cells(lay)
    if not os.path.isfile(src):
        raise HeightmapError("no such file: %s" % src)
    hm_range = lay.get("terrain", {}).get("hm_range", [-200, 800])
    lo = float(hm_range[0] if low is None else low)
    hi = float(hm_range[1] if high is None else high)
    a, kind = read_source(src, lo, hi)
    shape = grid_shape(cells)
    out = resample(a, shape)
    if kind == "image" and not south_up:
        out = out[::-1]                                      # an image has north (Z min) on top; the file has Z max in row 0
    folder = lay["_dir"]
    fname = unique_name(folder, name or "heightmap_import.npy")
    np.save(os.path.join(folder, fname), np.ascontiguousarray(out, dtype=np.float32))
    return {"ok": True, "file": fname, "shape": list(shape), "min": float(out.min()), "max": float(out.max()), "resampled": tuple(a.shape) != shape, "kind": kind,
            "range": [lo, hi] if kind == "image" else None, "source_shape": list(a.shape), "layer": lay["id"]}


def sculpt_tiles(folder):
    d = os.path.join(folder, "sculpt")
    out = {}
    if os.path.isdir(d):
        for f in os.listdir(d):
            b, ext = os.path.splitext(f)
            if ext == ".npy" and "_" in b:
                i, j = b.split("_", 1)
                if i.lstrip("-").isdigit() and j.lstrip("-").isdigit():
                    out[(int(i), int(j))] = os.path.join(d, f)
    return out


def bake_sculpt(project, layer_id=None, name=None):
    proj = jp.Project(project)
    lay = _layer(proj, layer_id)
    cells = _cells(lay)
    folder = lay["_dir"]
    hm_name = lay.get("terrain", {}).get("heightmap", "")
    if not hm_name:
        raise HeightmapError("the layer has no heightmap file (it is made from a base shape): nothing to bake into")
    hm_path = hm_name if os.path.isabs(hm_name) else os.path.join(folder, hm_name)
    if not hm_path.lower().endswith(".npy"):
        raise HeightmapError("the heightmap is %s: bake works on a .npy (import it first)" % os.path.basename(hm_name))
    hm = np.array(np.load(hm_path), dtype=np.float32)
    shape = grid_shape(cells)
    if hm.shape != shape:
        raise HeightmapError("the heightmap is %s nodes, the layer's grid is %s (a 1 m heightmap cannot take the 2 m sculpt tiles)" % (hm.shape, shape))
    tiles = sculpt_tiles(folder)
    rows, cols = shape
    biggest = 0.0
    n = 0
    for (ti, tj), p in tiles.items():
        d = np.load(p)
        if d.shape != (TILE, TILE):
            raise HeightmapError("sculpt tile %s is %s, not %d x %d" % (os.path.basename(p), d.shape, TILE, TILE))
        x0, z0 = ti * TILE, tj * TILE                         # first node of the tile; z counts from the layer's smallest Z
        if x0 < 0 or z0 < 0 or x0 >= cols or z0 >= rows:
            continue
        x1, z1 = min(x0 + TILE, cols), min(z0 + TILE, rows)   # the extent's last row / column has no tile of its own: a tile may reach one past it
        sub = d[:z1 - z0, :x1 - x0]
        r_hi = rows - 1 - z0                                  # file row of z node z0 (row 0 = Z max)
        hm[r_hi - (z1 - z0) + 1:r_hi + 1, x0:x1] += sub[::-1]
        biggest = max(biggest, float(np.abs(sub).max()))
        n += 1
    if n == 0:
        raise HeightmapError("nothing is sculpted: there is nothing to bake")
    fname = unique_name(folder, name or "heightmap_baked.npy")
    np.save(os.path.join(folder, fname), hm)
    return {"ok": True, "file": fname, "shape": list(shape), "min": float(hm.min()), "max": float(hm.max()), "tiles": n, "max_delta": biggest, "layer": lay["id"]}


def info(project, layer_id=None):
    proj = jp.Project(project)
    lay = _layer(proj, layer_id)
    c = [int(v) for v in lay.get("terrain", {}).get("cells", [1, 1])]
    return {"ok": True, "layer": lay["id"], "cells": c, "shape": list(grid_shape(c)), "heightmap": lay.get("terrain", {}).get("heightmap", ""), "too_big": max(c) > MAX_CELLS,
            "tiles": len(sculpt_tiles(lay["_dir"])), "max_cells": MAX_CELLS}


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("import", "bake", "info"))
    ap.add_argument("project")
    ap.add_argument("--src")
    ap.add_argument("--layer")
    ap.add_argument("--name")
    ap.add_argument("--low", type=float)
    ap.add_argument("--high", type=float)
    ap.add_argument("--south-up", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "import":
            if not a.src:
                ap.error("import needs --src")
            res = import_heightmap(a.project, a.src, a.layer, a.name, a.low, a.high, a.south_up)
        elif a.cmd == "bake":
            res = bake_sculpt(a.project, a.layer, a.name)
        else:
            res = info(a.project, a.layer)
    except HeightmapError as e:
        res = {"ok": False, "error": str(e)}
    print(json.dumps(res) if a.json else json.dumps(res, indent=1))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
