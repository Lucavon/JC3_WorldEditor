"""Terrain materials of a stamped Blender mesh (S3D-X): the stamp record's per-triangle material -> the existing paint path.

A "stamp" record of the sculpt log (docs/sculpt3d.md "Mesh stamp") may carry `"mats": [{"name", "look"}]` and `"fm"` = base64(zlib(u8 material index per triangle)).
The kernel ignores both (it only needs the field). The builder (steps/terrain.py paint_spec) turns them into ordinary paint layers: seen from above, the
highest triangle over each 2 m paint node (the lowest one for a `sub` stamp: the pit's floor) decides the node's look; one 8-bit tile layer per look
(`terrain_paint`: 256 x 256 tiles of 2 m nodes, row 0 = Z min). The paint then mixes the look's ground into the generator's rule exactly as a hand-painted
layer does (docs/brush-design.md 4.2). No second writer: terrain_paint.spec_for / Paint.apply are the only code that turns tiles into materials.
`looks` are the keys of tools/editor/schema/constants/ground_looks.json; a material without a look keeps the terrain's own rule (slope / height classes).
"""
import base64
import hashlib
import os
import re
import zlib

import numpy as np

TILE, STEP, TILE_M, TILES_PER_CELL = 256, 2.0, 512.0, 8

# material name (Blender) -> look when the importer's settings do not say: word stems, first match wins
NAME_LOOKS = [
    (r"snow|ice|frost", "snow_pines"), (r"sand|beach|dune", "beach"), (r"gravel|pebble|shingle", "gravel"),
    (r"grass|moss|lawn|meadow|turf|green|plant|leaf", "meadow"), (r"forest|tree|wood", "forest"),
    (r"scrub|bush|shrub|dirt|soil|mud|earth|clay", "scrub"), (r"rock|stone|cliff|boulder|granite|basalt|slate|strata|marble|brick|concrete", "rock"),
]


def auto_look(name, colour=None):
    """The look a material name suggests; None = leave it to the terrain (no hint in the name)."""
    n = (name or "").lower()
    for rx, look in NAME_LOOKS:
        if re.search(rx, n):
            return look
    return None


def pack_fm(fm):
    return base64.b64encode(zlib.compress(np.asarray(fm, np.uint8).tobytes(), 9)).decode()


def unpack_fm(text, nt):
    fm = np.frombuffer(zlib.decompress(base64.b64decode(text)), np.uint8)
    if len(fm) != nt:
        raise ValueError("stamp materials: %d triangles in fm, %d in the record" % (len(fm), nt))
    return fm


def _world_mesh(rec):
    V = np.frombuffer(base64.b64decode(rec["verts"]), "<f4").reshape(-1, 3).astype(np.float64)
    F = np.frombuffer(base64.b64decode(rec["idx"]), "<u4").reshape(-1, 3).astype(np.int64)
    M = np.asarray(rec["m"], np.float64).reshape(4, 4)
    return V @ M[:3, :3].T + M[:3, 3], F


def top_materials(rec, origin):
    """-> (gi0, gj0, grid (rows, cols) int16: the material index of the top (sub: lowest) triangle over each 2 m paint node, -1 = none). Node (gj, gi) is at
    origin + (STEP gi, STEP gj)."""
    W, F = _world_mesh(rec)
    fm = unpack_fm(rec["fm"], len(F))
    x0, z0 = origin
    lo = np.floor((W[:, [0, 2]].min(0) - (x0, z0)) / STEP).astype(np.int64) - 1
    hi = np.ceil((W[:, [0, 2]].max(0) - (x0, z0)) / STEP).astype(np.int64) + 1
    cols, rows = int(hi[0] - lo[0] + 1), int(hi[1] - lo[1] + 1)
    sub = rec.get("op") == "sub"
    best = np.full((rows, cols), np.inf if sub else -np.inf)
    grid = np.full((rows, cols), -1, np.int16)
    P = W[F]                                                       # (nt, 3, 3)
    for t in range(len(F)):
        a, b, c = P[t]
        den = (b[2] - c[2]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[2] - c[2])
        if abs(den) < 1e-12:
            continue
        i0 = int(np.floor((min(a[0], b[0], c[0]) - x0) / STEP)) - lo[0]
        i1 = int(np.ceil((max(a[0], b[0], c[0]) - x0) / STEP)) - lo[0]
        j0 = int(np.floor((min(a[2], b[2], c[2]) - z0) / STEP)) - lo[1]
        j1 = int(np.ceil((max(a[2], b[2], c[2]) - z0) / STEP)) - lo[1]
        ii, jj = np.meshgrid(np.arange(max(i0, 0), min(i1, cols - 1) + 1), np.arange(max(j0, 0), min(j1, rows - 1) + 1))
        px, pz = x0 + (ii + lo[0]) * STEP, z0 + (jj + lo[1]) * STEP
        l1 = ((b[2] - c[2]) * (px - c[0]) + (c[0] - b[0]) * (pz - c[2])) / den
        l2 = ((c[2] - a[2]) * (px - c[0]) + (a[0] - c[0]) * (pz - c[2])) / den
        l3 = 1.0 - l1 - l2
        inside = (l1 >= -1e-9) & (l2 >= -1e-9) & (l3 >= -1e-9)
        if not inside.any():
            continue
        y = l1 * a[1] + l2 * b[1] + l3 * c[1]
        better = inside & ((y < best[jj, ii]) if sub else (y > best[jj, ii]))
        best[jj[better], ii[better]] = y[better]
        grid[jj[better], ii[better]] = fm[t]
    return int(lo[0]), int(lo[1]), grid


def write_layers(records, origin, cells, out_dir):
    """The stamp records' material masks as paint tiles under out_dir/paint/<id>/<i>_<j>.png -> [(id, props)] for terrain_paint.spec_for (props: look, full slope and
    height range, as the user painted the faces on purpose). One layer per look and stamp."""
    from PIL import Image
    ents = []
    for n, rec in enumerate(records):
        if rec.get("tool") != "stamp" or not rec.get("fm") or not rec.get("mats"):
            continue
        gi0, gj0, grid = top_materials(rec, origin)
        by_look = {}
        for mi, mt in enumerate(rec["mats"]):
            if mt.get("look"):
                by_look.setdefault(mt["look"], np.zeros(grid.shape, bool))
                by_look[mt["look"]] |= grid == mi
        for look, sel in sorted(by_look.items()):
            if not sel.any():
                continue
            eid = "stamp_%s_%s" % (hashlib.sha1(rec["verts"][:64].encode() + str(rec["m"]).encode()).hexdigest()[:8], look)
            d = os.path.join(out_dir, "paint", eid)
            os.makedirs(d, exist_ok=True)
            jj, ii = np.nonzero(sel)
            gi, gj = ii + gi0, jj + gj0
            tiles = {}
            for a_, b_ in zip(gi, gj):
                if a_ < 0 or b_ < 0 or a_ >= cells[0] * TILES_PER_CELL * TILE or b_ >= cells[1] * TILES_PER_CELL * TILE:   # outside the layer's extent
                    continue
                t = tiles.setdefault((int(a_ // TILE), int(b_ // TILE)), np.zeros((TILE, TILE), np.uint8))
                t[int(b_ % TILE), int(a_ % TILE)] = 255
            for (i, j), arr in tiles.items():
                Image.fromarray(arr, "L").save(os.path.join(d, "%d_%d.png" % (i, j)))
            if tiles:
                ents.append((eid, {"look": look, "slope": [0, 90], "height": [-1152, 3200]}))
    return ents
