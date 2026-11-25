"""Sculpt delta tiles of an island layer (docs/brush-design.md §3.2-§3.3, H1): what the editor's height brush writes.

Data: `layers/<dir>/sculpt/<i>_<j>.npy`, float32 256 x 256 = metres added to the layer's source height at the 2 m bake-grid
nodes of the 512 m tile (i, j), counted from the layer origin (x0, z0) = the extent's minimum corner. Node (r, c) of tile
(i, j) lies at world (x0 + 512 i + 2 c, z0 + 512 j + 2 r): **row 0 = the tile's minimum world Z** (the top of the editor map),
column 0 = minimum X, no flips (the backdrop's convention). Nodes without a tile (and the extent's last row / column of nodes)
are 0. Deltas are applied in one place, the source heightfield (terrain_gen.HeightmapIsland / terrain_sites.EditedVanilla),
after reading the source and before the edge fade and the seabed clamp, so the bake, buildings_spec.ground and backdrop.py
agree.

Usage (from workspace/):
  python tools/re/terrain_sculpt.py check <sculpt dir> [--cells NX,NZ]     validate the tiles (exit 1 on errors)
  python tools/re/terrain_sculpt.py stats <sculpt dir>                     tiles, delta range, digest
"""
import hashlib
import math
import os
import re
import sys

import numpy as np

TILE = 256                  # nodes per tile side
STEP = 2.0                  # m between nodes (the 2049 bake grid of one LOD 12 cell)
TILE_M = TILE * STEP        # 512 m: one LOD 9 patch
TILES_PER_CELL = 8          # 4096 m / 512 m
LIMITS = (-1152.0, 3200.0)  # m above sea: the world's height range (Y -128 .. 4224 as u16, docs/terrain.md); deltas clamp to it
NAME = re.compile(r"^(\d+)_(\d+)\.npy$")


def tile_files(d):
    """{(i, j): path} of the tile files in a sculpt dir (names that do not match `<i>_<j>.npy` are skipped; check() reports
    them). {} when the dir does not exist."""
    out = {}
    if not d or not os.path.isdir(d):
        return out
    for n in sorted(os.listdir(d)):
        m = NAME.match(n)
        if m:
            out[(int(m.group(1)), int(m.group(2)))] = os.path.join(d, n)
    return out


def load_tile(path):
    """The tile as float64, or a ValueError with the reason (shape, dtype, non-finite values)."""
    try:
        a = np.load(path, allow_pickle=False)
    except Exception as e:
        raise ValueError("not a .npy file (%s)" % e)
    if a.shape != (TILE, TILE):
        raise ValueError("shape %s, need %d x %d" % (a.shape, TILE, TILE))
    if a.dtype != np.float32:
        raise ValueError("dtype %s, need float32" % a.dtype)
    if not np.isfinite(a).all():
        raise ValueError("non-finite values (NaN / inf)")
    return a.astype(np.float64)


def check(d, cells=(1, 1)):
    """(errors, warnings) of a sculpt dir: bad file names, shapes, dtypes and values are errors; tiles outside the extent
    (after `terrain.cells` shrank) are warnings, the builder ignores them and never deletes them."""
    err, warn = [], []
    if not d or not os.path.isdir(d):
        return err, warn
    nx, nz = (int(v) for v in cells)
    for n in sorted(os.listdir(d)):
        p = os.path.join(d, n)
        if os.path.isdir(p):
            continue
        m = NAME.match(n)
        if not m:
            err.append("sculpt/%s: tile names are <i>_<j>.npy (512 m tiles from the layer origin)" % n)
            continue
        i, j = int(m.group(1)), int(m.group(2))
        if i >= nx * TILES_PER_CELL or j >= nz * TILES_PER_CELL:
            warn.append("sculpt/%s: outside the extent (%d x %d cells = tiles 0..%d, 0..%d), ignored"
                        % (n, nx, nz, nx * TILES_PER_CELL - 1, nz * TILES_PER_CELL - 1))
            continue
        try:
            load_tile(p)
        except ValueError as e:
            err.append("sculpt/%s: %s" % (n, e))
    return err, warn


def inputs(d, cells=(1, 1)):
    """Sorted paths of the tiles a build reads (inside the extent): the step stamps hash them. [] = no sculpt."""
    nx, nz = (int(v) for v in cells)
    return [p for (i, j), p in sorted(tile_files(d).items()) if i < nx * TILES_PER_CELL and j < nz * TILES_PER_CELL]


def window_digest(nodes, index, ox, oz, x0, z0, x1, z1):
    """sha1 of the node samples in the window round world box (x0, z0, x1, z1) (origin ox, oz; STEP m nodes; +1 node), or "" when
    no tile of `index` ([tile row, tile column] -> stack slot, -1 none) overlaps it. Shared by the sculpt and paint digests."""
    i0, i1 = math.floor((x0 - ox) / STEP) - 1, math.ceil((x1 - ox) / STEP) + 2
    j0, j1 = math.floor((z0 - oz) / STEP) - 1, math.ceil((z1 - oz) / STEP) + 2
    rows, cols = index.shape
    ti0, ti1 = max(0, i0 // TILE), min(cols - 1, (i1 - 1) // TILE)
    tj0, tj1 = max(0, j0 // TILE), min(rows - 1, (j1 - 1) // TILE)
    if ti0 > ti1 or tj0 > tj1 or not (index[tj0:tj1 + 1, ti0:ti1 + 1] >= 0).any():
        return ""
    gi, gj = np.meshgrid(np.arange(i0, i1), np.arange(j0, j1))
    v = nodes(gi, gj)
    if not v.any():
        return ""
    h = hashlib.sha1(repr((i0, i1, j0, j1)).encode())
    h.update(np.ascontiguousarray(v, np.float64).tobytes())
    return h.hexdigest()


class Deltas:
    """Bilinear sculpt delta (m) at world (x, z) for a layer whose extent starts at (x0, z0). Only the tiles inside the extent
    (cells) are read; everything else is 0. Memory = the tiles themselves: a float32 stack (one 256 KB slice per tile) and a
    small index over the extent's tile grid, whatever their spread (a dense grid over two far corners of a 4 x 4-cell layer
    would be 0.5 GB). The bilinear maths runs in float64 on the float32 samples, so a query at a bake-grid node returns the
    stored value exactly (byte-identical to the same delta baked into a heightmap)."""

    def __init__(self, d, x0, z0, cells=(1, 1)):
        self.dir, self.x0, self.z0 = d, float(x0), float(z0)
        nx, nz = (int(v) for v in cells)
        self.tiles = {k: p for k, p in tile_files(d).items() if k[0] < nx * TILES_PER_CELL and k[1] < nz * TILES_PER_CELL}
        self.stack = None
        self.sha = {}
        if not self.tiles:
            return
        self.index = np.full((nz * TILES_PER_CELL, nx * TILES_PER_CELL), -1, np.int32)     # [tile row j, tile column i]
        self.stack = np.empty((len(self.tiles), TILE, TILE), np.float32)
        for n, ((i, j), p) in enumerate(sorted(self.tiles.items())):
            try:
                self.stack[n] = load_tile(p)
            except ValueError as e:
                raise SystemExit("%s: %s" % (p, e))
            self.sha[(i, j)] = hashlib.sha1(open(p, "rb").read()).hexdigest()
            self.index[j, i] = n

    def __bool__(self):
        return self.stack is not None

    def nbytes(self):
        """Memory held by the tiles (the stack and the index)."""
        return 0 if self.stack is None else self.stack.nbytes + self.index.nbytes

    def nodes(self, gi, gj):
        """Samples (float64) at global node indices (column gi, row gj from the origin); 0 where no tile."""
        ti, tj = np.floor_divide(gi, TILE), np.floor_divide(gj, TILE)
        rows, cols = self.index.shape
        ok = (ti >= 0) & (tj >= 0) & (ti < cols) & (tj < rows)
        n = np.where(ok, self.index[np.clip(tj, 0, rows - 1), np.clip(ti, 0, cols - 1)], -1)
        has = n >= 0
        out = np.zeros(np.shape(gi))
        out[has] = self.stack[n[has], (gj - tj * TILE)[has], (gi - ti * TILE)[has]]
        return out

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        if self.stack is None:
            return np.zeros(np.broadcast(x, z).shape)
        x, z = np.broadcast_arrays(x, z)
        u, v = (x - self.x0) / STEP, (z - self.z0) / STEP
        i0, j0 = np.floor(u).astype(np.int64), np.floor(v).astype(np.int64)
        fu, fv = u - i0, v - j0
        return ((self.nodes(i0, j0) * (1 - fu) + self.nodes(i0 + 1, j0) * fu) * (1 - fv) +
                (self.nodes(i0, j0 + 1) * (1 - fu) + self.nodes(i0 + 1, j0 + 1) * fu) * fv)

    def digest(self, x0, z0, x1, z1):
        """Hash of the samples a query inside the world box can read (the node window round the box, one node of bilinear reach),
        for cache keys: a stroke only changes the keys of the patches whose window it touches (LT-5: a tile-level hash made every
        patch overlapping a touched 512 m tile rebuild). "" when the window holds no tile."""
        if self.stack is None:
            return ""
        return window_digest(self.nodes, self.index, self.x0, self.z0, x0, z0, x1, z1)


def apply(y, x, z, deltas, sea):
    """World Y `y` plus the sculpt delta, clamped to the world's height range (LIMITS above `sea`). No deltas = y unchanged."""
    if not deltas:
        return y
    return np.clip(y + deltas(x, z), sea + LIMITS[0], sea + LIMITS[1])


def main(argv):
    if len(argv) >= 2 and argv[0] == "check":
        cells = tuple(int(v) for v in argv[argv.index("--cells") + 1].split(",")) if "--cells" in argv else (1, 1)
        err, warn = check(argv[1], cells)
        for w in warn:
            print("warning: " + w)
        for e in err:
            print("ERROR: " + e)
        print("SCULPT %s (%d tiles)" % ("OK" if not err else "FAILED", len(inputs(argv[1], cells))))
        sys.exit(1 if err else 0)
    elif len(argv) >= 2 and argv[0] == "stats":
        t = tile_files(argv[1])
        for (i, j), p in sorted(t.items()):
            a = load_tile(p)
            print("%d_%d: %+.2f .. %+.2f m, %d nodes != 0" % (i, j, a.min(), a.max(), int(np.count_nonzero(a))))
        print("%d tiles" % len(t))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
