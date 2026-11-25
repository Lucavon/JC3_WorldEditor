"""Earth elevation data: Terrarium tile reader and windowed mosaics (docs/work-plans/world-map.md §1 stage 1, europe-map.md §5).

The downloaded data (build/earth_data/) is untrusted: run every script that reads it as `python -E -P tools/re/<script>.py` (no script
directory or cwd on sys.path, no PYTHON* variables; `-I` itself hides the user-site numpy), keep scripts out of the data folders, and
treat files as plain data: PNG through PIL only, GeoJSON through json only.

Terrarium encoding: height m = R*256 + G + B/256 - 32768 (256 x 256 px per web-map tile). With the profile's size / n = 512 m one tile is
one LOD 9 patch at 2 m per source pixel, so a game node (2 m lattice) sits on a pixel CORNER: its height is the mean of the 4 pixels around
it. Everything here is in window-relative pixel / node indices (0 = the window's north-west corner), so a cell worker never needs the
whole 32,769 x 32,769 raster (4.3 GB as float32): `nodes(i0, j0, ni, nj)` reads only the tiles that block touches.

    t = TerrariumTiles(PROFILES["europe65"])
    z = t.nodes(2048, 2048, 2049, 2049)        # metres, row 0 = north, includes a 1-px apron outside the window by edge replication
"""
import collections
import json
import os

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.normpath(os.path.join(HERE, "..", ".."))
DATA_ROOT = os.path.join(WORKSPACE, "build", "earth_data")
TILE_PX = 256


class MissingTiles(RuntimeError):
    def __init__(self, tiles):
        super().__init__("%d elevation tile(s) not downloaded yet, e.g. %s" % (len(tiles), sorted(tiles)[:3]))
        self.tiles = tiles


def decode_terrarium(path):
    """One Terrarium tile -> float32 (256, 256) metres."""
    with Image.open(path) as im:
        a = np.asarray(im.convert("RGB"), np.float32)
    return a[..., 0] * 256.0 + a[..., 1] + a[..., 2] * (1.0 / 256.0) - 32768.0


class TerrariumTiles:
    """Tile reader with a small LRU cache of decoded tiles. `missing` collects tiles that were asked for and are not on disk."""

    def __init__(self, win, root=None, cache_tiles=640):
        self.win = win
        self.dir = os.path.join(root or DATA_ROOT, "terrarium_z%d" % win.zoom)
        self.derive_dir = None                         # no tiles at this zoom: average the 2 x 2 children of the next zoom (europe32 from the z9 download)
        hi = os.path.join(root or DATA_ROOT, "terrarium_z%d" % (win.zoom + 1))
        if not os.path.isdir(self.dir) and os.path.isdir(hi):
            self.derive_dir = hi
        self.cache = collections.OrderedDict()
        self.cache_tiles = cache_tiles
        self.missing = set()

    def path(self, tx, ty):
        return os.path.join(self.dir, "%d_%d_%d.png" % (self.win.zoom, tx, ty))

    def children(self, tx, ty):
        z = self.win.zoom + 1
        return [os.path.join(self.derive_dir, "%d_%d_%d.png" % (z, 2 * tx + dx, 2 * ty + dy)) for dy in (0, 1) for dx in (0, 1)]

    def have(self, tx, ty):
        if self.derive_dir:
            return all(os.path.exists(c) for c in self.children(tx, ty))
        return os.path.exists(self.path(tx, ty))

    def count_present(self):
        w = self.win
        return sum(1 for ty in range(w.y0, w.y0 + w.n) for tx in range(w.x0, w.x0 + w.n) if self.have(tx, ty))

    def read(self, tx, ty):
        """Decoded tile (float32 256 x 256, metres) or None when the file is missing / unreadable."""
        key = (tx, ty)
        a = self.cache.get(key)
        if a is not None:
            self.cache.move_to_end(key)
            return a
        p = self.path(tx, ty)
        try:
            if self.derive_dir:
                c = [decode_terrarium(q) for q in self.children(tx, ty)]
                big = np.block([[c[0], c[1]], [c[2], c[3]]])
                a = (0.25 * (big[0::2, 0::2] + big[0::2, 1::2] + big[1::2, 0::2] + big[1::2, 1::2])).astype(np.float32)
            else:
                a = decode_terrarium(p)
        except (OSError, ValueError):
            self.missing.add(key)
            return None
        self.cache[key] = a
        if len(self.cache) > self.cache_tiles:
            self.cache.popitem(last=False)
        return a

    # ------------------------------------------------------------------ window-relative pixel blocks
    def pixels(self, px0, py0, w, h, fill=None):
        """Float32 (h, w) block of window-relative source pixels [py0, py0+h) x [px0, px0+w). Pixels outside the window repeat the nearest
        edge pixel (the map edge continues as itself). Tiles that are not on disk: raise MissingTiles, or become `fill` when given."""
        win = self.win
        npx = win.n * TILE_PX
        out = np.empty((h, w), np.float32)
        # clipped source range, then edge-pad to the requested block
        sx0, sx1 = max(px0, 0), min(px0 + w, npx)
        sy0, sy1 = max(py0, 0), min(py0 + h, npx)
        if sx1 <= sx0 or sy1 <= sy0:                                  # block entirely outside: replicate the nearest edge pixel
            cx = min(max(px0, 0), npx - 1)
            cy = min(max(py0, 0), npx - 1)
            return np.full((h, w), self.pixels(cx, cy, 1, 1, fill)[0, 0], np.float32)
        core = np.empty((sy1 - sy0, sx1 - sx0), np.float32)
        miss = []
        for ty in range(sy0 // TILE_PX, (sy1 - 1) // TILE_PX + 1):
            for tx in range(sx0 // TILE_PX, (sx1 - 1) // TILE_PX + 1):
                a = self.read(win.x0 + tx, win.y0 + ty)
                x0, y0 = max(sx0, tx * TILE_PX), max(sy0, ty * TILE_PX)
                x1, y1 = min(sx1, (tx + 1) * TILE_PX), min(sy1, (ty + 1) * TILE_PX)
                if a is None:
                    miss.append((win.x0 + tx, win.y0 + ty))
                    if fill is None:
                        continue
                    core[y0 - sy0:y1 - sy0, x0 - sx0:x1 - sx0] = fill
                else:
                    core[y0 - sy0:y1 - sy0, x0 - sx0:x1 - sx0] = a[y0 - ty * TILE_PX:y1 - ty * TILE_PX, x0 - tx * TILE_PX:x1 - tx * TILE_PX]
        if miss and fill is None:
            raise MissingTiles(miss)
        out[:] = np.pad(core, ((sy0 - py0, py0 + h - sy1), (sx0 - px0, px0 + w - sx1)), mode="edge")
        return out

    def nodes(self, i0, j0, ni, nj, fill=None):
        """Real heights (m) at the 2 m lattice nodes [j0, j0+nj) x [i0, i0+ni) (global node indices from the window's NW corner): the mean of
        the four source pixels round each node. Row 0 = north."""
        if abs(self.win.px_m - 2.0) > 1e-9:
            raise ValueError("nodes() assumes 2 m source pixels (window size / n = 512 m)")
        p = self.pixels(i0 - 1, j0 - 1, ni + 1, nj + 1, fill)
        return (0.25 * (p[:-1, :-1] + p[:-1, 1:] + p[1:, :-1] + p[1:, 1:])).astype(np.float32)

    def sample(self, i, j, fill=np.nan):
        """Bilinear real height (m) at fractional global node coordinates (arrays); the pixel centres are at node - 0.5. NaN where a tile is
        missing. Groups the points by tile so a polyline costs one decode per tile it crosses."""
        i = np.asarray(i, np.float64)
        j = np.asarray(j, np.float64)
        npx = self.win.n * TILE_PX
        u = np.clip(i - 0.5, 0.0, npx - 1.001)
        v = np.clip(j - 0.5, 0.0, npx - 1.001)
        u0, v0 = np.floor(u).astype(np.int64), np.floor(v).astype(np.int64)
        fu, fv = u - u0, v - v0
        out = np.full(u.shape, np.nan, np.float64)
        flat = out.reshape(-1)
        tx, ty = (u0 // TILE_PX).reshape(-1), (v0 // TILE_PX).reshape(-1)
        key = ty * 4096 + tx
        order = np.argsort(key, kind="stable")
        ks = key[order]
        cuts = np.flatnonzero(np.diff(ks)) + 1
        for grp in np.split(order, cuts):
            if grp.size == 0:
                continue
            gx0 = int(tx[grp[0]]) * TILE_PX
            gy0 = int(ty[grp[0]]) * TILE_PX
            blk = self.pixels(gx0, gy0, TILE_PX + 1, TILE_PX + 1, fill=np.nan)     # one extra row / column for the bilinear neighbours
            ru, rv = u0.reshape(-1)[grp] - gx0, v0.reshape(-1)[grp] - gy0
            fuu, fvv = fu.reshape(-1)[grp], fv.reshape(-1)[grp]
            flat[grp] = (blk[rv, ru] * (1 - fuu) * (1 - fvv) + blk[rv, ru + 1] * fuu * (1 - fvv) + blk[rv + 1, ru] * (1 - fuu) * fvv
                         + blk[rv + 1, ru + 1] * fuu * fvv)
        return out

    def missing_tiles(self):
        w = self.win
        return [(tx, ty) for ty in range(w.y0, w.y0 + w.n) for tx in range(w.x0, w.x0 + w.n) if not self.have(tx, ty)]


# ---------------------------------------------------------------------------------------- Natural Earth (GeoJSON, plain data)

NE_DIR = os.path.join(DATA_ROOT, "naturalearth")
NE_FILES = {n: "ne_10m_%s.geojson" % n for n in
            ("admin_0_countries", "land", "minor_islands", "lakes", "lakes_europe", "rivers_lake_centerlines", "rivers_europe")}


def load_geojson(name, root=None):
    """Features (list of dicts with 'properties' and 'geometry') of one Natural Earth layer."""
    p = os.path.join(root or NE_DIR, NE_FILES.get(name, name))
    with open(p, encoding="utf-8") as fh:
        d = json.load(fh)
    return d["features"]


def polygons_of(feature):
    """Polygon parts of a feature as lists of rings (lon/lat arrays, outer ring first)."""
    g = feature["geometry"]
    if g is None:
        return []
    if g["type"] == "Polygon":
        parts = [g["coordinates"]]
    elif g["type"] == "MultiPolygon":
        parts = g["coordinates"]
    else:
        return []
    return [[np.asarray(r, np.float64)[:, :2] for r in part] for part in parts]


def lines_of(feature):
    """Line parts of a feature as (N, 2) lon/lat arrays."""
    g = feature["geometry"]
    if g is None:
        return []
    if g["type"] == "LineString":
        return [np.asarray(g["coordinates"], np.float64)[:, :2]]
    if g["type"] == "MultiLineString":
        return [np.asarray(c, np.float64)[:, :2] for c in g["coordinates"]]
    return []


# ---------------------------------------------------------------------------------------- generated cells (output of earth_relief)

class CellStore:
    """Read side of build/earth/<profile>/cells: windows and samples across cell borders without loading the whole raster.
    Cell (cx, cz) holds 2049 x 2049 nodes; global node (i, j) lives in cell (i // 2048, j // 2048) at local (i % 2048, j % 2048)
    (the last cell also owns node 2048)."""

    NODES = 2048

    def __init__(self, win, out_dir):
        self.win, self.dir = win, out_dir
        self._mm = {}

    def path(self, cx, cz):
        return os.path.join(self.dir, "cells", "%d_%d.npy" % (cx, cz))

    def cell(self, cx, cz):
        key = (cx, cz)
        if key not in self._mm:
            p = self.path(cx, cz)
            self._mm[key] = np.load(p, mmap_mode="r") if os.path.exists(p) else None
        return self._mm[key]

    def present(self):
        return [(cx, cz) for cz in range(self.win.cells) for cx in range(self.win.cells) if os.path.exists(self.path(cx, cz))]

    def block(self, i0, j0, ni, nj, step=1):
        """Heights at global nodes i0 + k * step, j0 + m * step (k < ni, m < nj) as float32 (nj, ni); NaN where the node is outside the window or
        its cell has not been built."""
        N = self.NODES
        gi = i0 + np.arange(ni) * step
        gj = j0 + np.arange(nj) * step
        out = np.full((nj, ni), np.nan, np.float32)
        last = self.win.cells - 1
        okx, oky = (gi >= 0) & (gi <= self.win.cells * N), (gj >= 0) & (gj <= self.win.cells * N)
        cxs, czs = np.minimum(gi // N, last), np.minimum(gj // N, last)
        for cz in np.unique(czs[oky]):
            rj = np.flatnonzero(oky & (czs == cz))
            for cx in np.unique(cxs[okx]):
                a = self.cell(int(cx), int(cz))
                if a is None:
                    continue
                ri = np.flatnonzero(okx & (cxs == cx))
                out[np.ix_(rj, ri)] = a[np.ix_(gj[rj] - cz * N, gi[ri] - cx * N)]
        return out

    def nodes_at(self, gi, gj):
        """Heights at integer global nodes (arrays, any shape); NaN outside the window or where the cell is missing."""
        N = self.NODES
        gi, gj = np.asarray(gi, np.int64), np.asarray(gj, np.int64)
        out = np.full(gi.shape, np.nan)
        ok = (gi >= 0) & (gj >= 0) & (gi <= self.win.cells * N) & (gj <= self.win.cells * N)
        cx, cz = np.minimum(gi // N, self.win.cells - 1), np.minimum(gj // N, self.win.cells - 1)
        key = np.where(ok, cz * 1024 + cx, -1)
        for k in np.unique(key):
            if k < 0:
                continue
            a = self.cell(int(k % 1024), int(k // 1024))
            if a is None:
                continue
            m = key == k
            out[m] = a[gj[m] - (k // 1024) * N, gi[m] - (k % 1024) * N]
        return out

    def sample(self, x, z):
        """Bilinear height (m above sea) at world x, z (arrays); NaN where the data is missing."""
        w = self.win
        i = (np.asarray(x, np.float64) - w.ox) / w.px_m
        j = (np.asarray(z, np.float64) - w.oz) / w.px_m
        i0, j0 = np.floor(i).astype(np.int64), np.floor(j).astype(np.int64)
        fi, fj = i - i0, j - j0
        return (self.nodes_at(i0, j0) * (1 - fi) * (1 - fj) + self.nodes_at(i0 + 1, j0) * fi * (1 - fj)
                + self.nodes_at(i0, j0 + 1) * (1 - fi) * fj + self.nodes_at(i0 + 1, j0 + 1) * fi * fj)
