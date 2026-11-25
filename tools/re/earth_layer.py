"""Earth cells -> an island layer's heightmap file (the Earth project layer's writer; docs/terrain.md "Earth layer dials").

The Earth pipeline (earth_relief.py) writes `build/earth/<profile>/cells/<cx>_<cz>.npy`: float32 2049 x 2049, metres above sea, **row 0 = north =
Z min**, column 0 = X min, node (r, c) at the cell corner + 2 (c, r). The builder reads `terrain.heightmap` with **row 0 = Z max** (terrain_gen.
HeightmapIsland flips the array: world row 0 = Z min from there on; the labels "row 0 = north" in older comments and in
editor-project-format.md called Z max "north", which is wrong: north is -Z, the top of the PDA map and of the editor map). That file orientation
is shared by the bake (terrain_sites.py), terrain_shape.py, terrain_gen_vanilla.py, the editor's core/height_field.gd and every hm_island
build, so it stays. **The flip happens here, once, when the Earth layer's heightmap is written** (`to_builder`); the cells, the water list,
the marks and the restart points keep the Earth frame (row 0 = Z min) and need nothing. Found in-game 2026-10-30 (europe-look): the game's
ground ray against an unflipped cell was 45 m off on average, 0.10 m with the flip.

A layer may span several cells (`terrain.cells` [nx, nz]): `load_block` stitches them (neighbours share their border nodes: a cell is 4096 m =
2048 segments of 2 m, so a block is nx * 2048 + 1 nodes wide) and the layer's `origin` is the block's north-west corner (min X, min Z), the
cells extend east (+X) and south (+Z, Earth's south).

`apron` is the window-edge treatment: land that touches the edge of the real window (Sahara, Urals, the `edge_cut` marks) is lowered to a
slope-limited envelope that reaches `-depth` m at the border (a coast ending in deep water). It replaces `terrain.edge_fade` there (a 250-500 m
S-curve from a 300-500 m rim down to the sea floor is 70-80 degrees steep and fails the LOD 10 / 11 bounding spheres); the layer then has
`edge_fade` 0 and `lower` true.

Run (from workspace/; python -E -P, numpy only):
  python -E -P tools/re/earth_layer.py heightmap OUT.npy --cells CX,CZ[;CX,CZ...] [--apron nesw] [--eu DIR]
  python -E -P tools/re/earth_layer.py selftest
"""
import json
import math
import os
import sys

import numpy as np

WS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EU = os.path.join(WS, "build", "earth", "europe65")
N = 2049                       # nodes per cell side (2 m)
SEG = N - 1
CELL_M = 4096.0
STEP = 2.0

# Recommended island-layer dials for Earth ground (docs/terrain.md "Earth layer dials", build/reports/earth-layer-fixes.md)
EARTH_TERRAIN = {"mesh": "adaptive", "directions": "slope", "lod10_materials": True, "beach": "coast", "beach_reach": 24.0,
                 "bake_res": N, "lower": True, "edge_fade": 0}


def cell_path(eu, cx, cz):
    return os.path.join(eu, "cells", "%d_%d.npy" % (cx, cz))


def window(eu=EU):
    """The window record of water.json (name, zoom, size, origin of the north-west corner)."""
    with open(os.path.join(eu, "water.json"), encoding="utf-8") as f:
        return json.load(f)["window"]


def load_block(cells, eu=EU):
    """Stitch cells (list of (cx, cz), a full rectangle) into one float32 array in the Earth frame: row 0 = Z min (north), column 0 = X min,
    shape (nz * SEG + 1, nx * SEG + 1). Shared border nodes must agree (earth_relief.finish stitches them bit-identical); the neighbour
    to the east / south does not overwrite."""
    cx0, cz0 = min(c[0] for c in cells), min(c[1] for c in cells)
    nx, nz = max(c[0] for c in cells) - cx0 + 1, max(c[1] for c in cells) - cz0 + 1
    if sorted(set(map(tuple, cells))) != sorted((cx0 + i, cz0 + j) for i in range(nx) for j in range(nz)):
        raise ValueError("cells %r are not a full rectangle" % (cells,))
    out = np.empty((nz * SEG + 1, nx * SEG + 1), np.float32)
    for i in range(nx):
        for j in range(nz):
            a = np.load(cell_path(eu, cx0 + i, cz0 + j))
            if a.shape != (N, N):
                raise ValueError("cell %d_%d: shape %s, expected %s" % (cx0 + i, cz0 + j, a.shape, (N, N)))
            out[j * SEG:j * SEG + N, i * SEG:i * SEG + N] = a
    return out


def to_builder(a):
    """Earth frame (row 0 = Z min) -> the builder's heightmap file (row 0 = Z max): the one flip of the Earth layer."""
    return np.ascontiguousarray(a[::-1])


def from_builder(a):
    """The inverse, for tools that read a layer's heightmap file in the Earth frame."""
    return np.ascontiguousarray(a[::-1])


def smin(a, b, k):
    """Smooth minimum (polynomial, k metres): equals min(a, b) where they differ by more than k."""
    h = np.maximum(k - np.abs(a - b), 0.0) / k
    return np.minimum(a, b) - h * h * k * 0.25


def apron(a, sides="nesw", depth=30.0, slope_deg=30.0, round_m=24.0, spacing=STEP):
    """Window-edge apron on an Earth-frame array (row 0 = north): on each requested side ('n' = row 0, 's' = last row, 'w' = column 0,
    'e' = last column) the ground is limited to the envelope e(d) = -depth + tan(slope) * d, d = metres from that border; at a corner the
    lowest envelope wins. `round_m` rounds the crease where the envelope meets the ground (smooth minimum); the ground is only ever lowered,
    and sea nodes already below the envelope stay. Returns a new float32 array."""
    if not 0 < slope_deg < 80:
        raise ValueError("apron slope %r degrees: 0..80" % (slope_deg,))
    rows, cols = a.shape
    t = math.tan(math.radians(slope_deg))
    r = np.arange(rows, dtype=np.float64)[:, None] * spacing
    c = np.arange(cols, dtype=np.float64)[None, :] * spacing
    d = np.full(a.shape, np.inf)
    for s in sides:
        if s not in "nesw":
            raise ValueError("apron side %r: n, e, s or w" % (s,))
        d = np.minimum(d, {"n": r, "s": (rows - 1) * spacing - r, "w": c, "e": (cols - 1) * spacing - c}[s])
    if not np.isfinite(d).any():
        return a.astype(np.float32, copy=True)
    env = -float(depth) + t * d
    out = smin(a.astype(np.float64), env, round_m) if round_m else np.minimum(a, env)
    return np.where(np.isfinite(d), out, a).astype(np.float32)


def edge_sides(cells, eu=EU):
    """Sides of the block that lie on the window edge ('n' if the block touches cell row 0, 's' the last cell row, 'w' / 'e' columns),
    from the window's cell count (size / 4096)."""
    n = int(round(window(eu)["size"] / CELL_M))
    cx0, cz0 = min(c[0] for c in cells), min(c[1] for c in cells)
    cx1, cz1 = max(c[0] for c in cells), max(c[1] for c in cells)
    return "".join(s for s, on in (("n", cz0 == 0), ("e", cx1 == n - 1), ("s", cz1 == n - 1), ("w", cx0 == 0)) if on)


def layer_heightmap(cells, apron_sides=None, eu=EU, **apron_args):
    """The builder's heightmap file for a block of cells: stitched, apron on `apron_sides` (None = the sides on the window edge, '' = none),
    flipped to the builder's orientation."""
    a = load_block(cells, eu)
    sides = edge_sides(cells, eu) if apron_sides is None else apron_sides
    if sides:
        a = apron(a, sides, **apron_args)
    return to_builder(a)


def block_origin(cells, eu=EU):
    """World (x, z) of the block's north-west corner in the Earth window."""
    ox, oz = window(eu)["origin"]
    return ox + min(c[0] for c in cells) * CELL_M, oz + min(c[1] for c in cells) * CELL_M


def probe(hm_builder, origin, x, z, step=STEP):
    """Height at world (x, z) from a builder-orientation array whose extent starts at `origin` (min X, min Z): row index counts from Z max."""
    rows, cols = hm_builder.shape
    u = (x - origin[0]) / step
    v = (rows - 1) - (z - origin[1]) / step
    i, j = int(math.floor(u)), int(math.floor(v))
    i, j = min(max(i, 0), cols - 2), min(max(j, 0), rows - 2)
    fu, fv = u - i, v - j
    h = hm_builder
    return float((h[j, i] * (1 - fu) + h[j, i + 1] * fu) * (1 - fv) + (h[j + 1, i] * (1 - fu) + h[j + 1, i + 1] * fu) * fv)


def main(argv):
    if not argv or argv[0] not in ("heightmap", "selftest"):
        print(__doc__)
        return 2
    if argv[0] == "selftest":
        a = np.arange(N * N, dtype=np.float32).reshape(N, N)
        b = to_builder(a)
        assert b[0, 0] == a[-1, 0] and b[-1, 0] == a[0, 0] and np.array_equal(from_builder(b), a)
        print("selftest ok")
        return 0
    out = argv[1]
    opts = dict(zip(argv[2::2], argv[3::2]))
    cells = [tuple(int(v) for v in s.split(",")) for s in opts["--cells"].split(";")]
    eu = opts.get("--eu", EU)
    sides = opts.get("--apron")
    h = layer_heightmap(cells, sides, eu)
    np.save(out, h)
    print("%s: %s float32, origin %s, apron %r" % (out, h.shape, block_origin(cells, eu), edge_sides(cells, eu) if sides is None else sides))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
