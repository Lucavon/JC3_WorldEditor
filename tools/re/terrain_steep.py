"""Steep ground vs the uniform terrain mesh (docs/terrain.md "Steep ground"): which quads of a patch cannot hold their ground,
and the mesh that can.

Every quad of a terrain patch carries a bounding sphere in its QuadInfo: a centre on the 4 m (x 2^(lod-9)) lattice and a 4-bit
radius code n, radius (n + 1) * unit * sqrt(3). Code 15 is the largest: 110.9 m at LOD 9, 221.7 m at LOD 10, 443 m at LOD 11,
887 m at LOD 12. A quad whose texels reach farther from the centre cannot be written: the engine would cull it while it is still
on screen (terrain_gen_check: "sphere miss"). On ordinary ground nothing comes close; a near-vertical sculpted wall does: a 21.3 m
LOD 9 quad (grid 24) holds about 210 m of height, a 300 m wall at 86 degrees needs more.

The builder adapts per patch (terrain_gen.patch_plan) with the mechanism the generator already proved in-game at LOD 9: the
cells whose quad needs a code above 15 are split 2 x 2 (build_patch's `--fine-grid` split: 9-texel tiles, the same texel
spacing, crack-free T-junctions; docs/terrain.md "Finer quads under roads"). Half the quad edge, half the height a quad has to
hold, a few more quads instead of a finer grid over the whole patch (LOD 10-12 as well: a grid past 32 would grow the atlas to
the size whose LOD 9 build broke in-game). Quad and sphere both double per LOD, so every LOD stops at the same wall: about 87
degrees held over 200 m (LOD 9) / 400 m (LOD 10) of height.
Patches without such a cell keep their bytes. What no mesh can hold (a split quad that still overflows, a LOD 9 patch whose
split no longer fits the vanilla atlas / bucket limits) is listed with its world position: the editor's pre-check shows it as a
problem before any build (tools/editor/steps/terrain.py check), and the writer refuses it (build_patch: "needs sphere code")
instead of capping the code.

quad_codes() is build_patch's own sphere computation, vectorised over the patch (the same lattice quantisation, plane,
displacement rounding and centre rounding), so its codes are the ones the writer computes for an unsplit or a whole-split grid
(a fine quad beside a coarse one moves its rim vertex onto the coarse edge, which changes its plane but not its texels).

Usage (offline): python tools/re/terrain_steep.py <heightmap.npy> <cell_x12> <cell_z12> [--grid9 G] [--grid G]   (the plan per patch)
"""
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from terrain_mesh import XZ_PACK, disp_range  # noqa: E402
import worldlayout  # noqa: E402

CODE_MAX = 15            # QuadInfo bounding sphere: 4-bit radius code
FINE_TILE = 9            # texels per side of a split LOD 9 quad (17 renders black at 64-128 m: docs/terrain.md "Finer quads")
MARGIN = 0.25            # m added to every radius before deciding: the writer's float order may differ in the last bit


def lattice(lod, grid, f=1):
    """Dequantised patch-local lattice coordinates (X = Z) of a grid x grid patch with f lattice steps per quad (build_patch)."""
    size = 512 * 2 ** (lod - 9)
    off, rng, div = XZ_PACK[lod]
    q = size / grid
    return np.array([int(round((i * q / f - off) * div / rng)) * rng / div + off for i in range(grid * f + 1)])


def quad_codes(H, lod, px, pz, grid, f=1, tile=17, margin=0.0):
    """(codes [N, N] int, height range [N, N] m, clamped [N, N] m) of the N = grid * f lattice quads of patch (lod, px, pz),
    [j, i] = [Z, X]: the sphere radius code each quad needs (not capped at CODE_MAX) as build_patch computes it, with `margin` m
    added to the radius, the vertical extent of its texels, and how far its texels miss the ground because their displacement
    left the +-64 * 2^(lod-9) m range (0 = none clamped)."""
    size = 512 * 2 ** (lod - 9)
    ox, oz = worldlayout.patch_origin(px, pz, size)
    lx = lattice(lod, grid, f)
    N, sg = grid * f, tile - 1
    gx, gz = np.meshgrid(lx, lx)
    gy = np.clip(np.round((H(gx + ox, gz + oz) + 128) * 65535 / 4352), 0, 65535).astype(int) * 4352 / 65535 - 128
    toff = np.arange(tile) / sg
    T = lx[:-1, None] + toff[None, :] * (lx[1:] - lx[:-1])[:, None]        # [quad, texel]: local coordinate
    Xw, Zw = np.meshgrid(T.ravel(), T.ravel())
    Y = H(Xw + ox, Zw + oz).reshape(N, tile, N, tile)                       # [J, t, I, s]
    s_, t_ = toff[None, None, None, :], toff[None, :, None, None]
    y00, y10 = gy[:-1, :-1][:, None, :, None], gy[:-1, 1:][:, None, :, None]
    y01, y11 = gy[1:, :-1][:, None, :, None], gy[1:, 1:][:, None, :, None]
    plane = np.where(s_ <= t_, y00 + (y11 - y01) * s_ + (y01 - y00) * t_, y00 + (y10 - y00) * s_ + (y11 - y10) * t_)
    drange = disp_range(lod)
    draw = np.clip(np.round(((Y - plane) / drange + 1) * 65535 / 2), 0, 65535)
    Ys = plane + (draw * 2 / 65535 - 1) * drange                            # the surface as the engine rebuilds it
    clamped = np.abs(Ys - Y).max(axis=(1, 3))
    clamped[clamped < 0.01] = 0.0
    X = np.broadcast_to(T[None, None, :, :], Ys.shape)
    Z = np.broadcast_to(T[:, :, None, None], Ys.shape)
    unit = 4 * 2 ** (lod - 9)
    out = []
    for A in (X, Ys, Z):
        lo, hi = A.min(axis=(1, 3)), A.max(axis=(1, 3))
        out.append((A, lo, hi, np.round((lo + hi) / 2 / unit).astype(int) * unit))
    d2 = sum((A - c[:, None, :, None]) * (A - c[:, None, :, None]) for A, _, _, c in out)
    r = np.sqrt(d2.max(axis=(1, 3))) + 0.5 + margin
    codes = np.maximum(0, np.ceil(r / (unit * math.sqrt(3))) - 1).astype(int)
    return codes, out[1][2] - out[1][1], clamped



def _spot(lod, px, pz, grid, f, j, i, dy):
    """A quad that no mesh holds: {lod, patch, pos [x, z] world (its centre), quad m, rise m}."""
    size = 512 * 2 ** (lod - 9)
    ox, oz = worldlayout.patch_origin(px, pz, size)
    q = size / grid / f
    return {"lod": lod, "patch": "%02d_%02d_%02d" % (lod, px, pz), "quad": round(q, 2), "rise": round(float(dy), 1),
            "pos": [round(float(ox + (i + 0.5) * q), 1), round(float(oz + (j + 0.5) * q), 1)]}


def atlas_fits(grid, cells, tile=FINE_TILE):
    """Does a LOD 9 grid patch with `cells` coarse cells split into 2 x 2 `tile`-texel quads stay within the vanilla limits
    (build_patch's atlas packing: 17-texel tiles at pitch 18, the fine ones at pitch tile + 1 below them; one bucket per cell)?"""
    import terrain_gen as tg
    per_row, sp = tg.ATLAS_W // tg.PITCH, tg.ATLAS_W // (tile + 1)
    top = -(-(grid * grid - cells) // per_row) * tg.PITCH
    ah = -(-(top + -(-4 * cells // sp) * (tile + 1)) // 8) * 8
    return (ah <= tg.LIMIT_ATLAS_H and tg.ATLAS_W * ah <= tg.LIMIT_TEXELS and grid * grid <= tg.LIMIT_BUCKETS
            and grid * grid + 3 * cells <= 8192)


def split(H, lod, px, pz, grid, tile=FINE_TILE, margin=MARGIN):
    """(mask [grid, grid] bool: coarse cells to split 2 x 2, spots: what the split still cannot hold) of patch (lod, px, pz) on
    the uniform grid. A cell is split when its quad needs a sphere code above CODE_MAX, and at LOD 9 also when its displacement
    clamps (the near ground, whose surface is the collision: a wall cut off by up to tens of metres; LOD 10-12 keep their clamps
    as they always had them). An all-False mask = the patch as it always was."""
    codes, _, clamped = quad_codes(H, lod, px, pz, grid, margin=margin)
    mask = (codes > CODE_MAX) | ((clamped > 0) if lod == 9 else False)
    if not mask.any():
        return mask, []
    fine, rise, _ = quad_codes(H, lod, px, pz, grid, 2, tile, margin)
    bad = (fine > CODE_MAX) & np.repeat(np.repeat(mask, 2, 0), 2, 1)
    spots = [_spot(lod, px, pz, grid, 2, j, i, rise[j, i]) for j, i in zip(*np.nonzero(bad))]
    if lod == 9 and not atlas_fits(grid, int(mask.sum()), tile):
        ox, oz = worldlayout.patch_origin(px, pz, 512)
        jj, ii = np.nonzero(mask)
        spots.append({"lod": 9, "patch": "09_%02d_%02d" % (px, pz), "atlas": int(mask.sum()),
                      "pos": [round(float(ox + (ii.mean() + 0.5) * 512 / grid), 1), round(float(oz + (jj.mean() + 0.5) * 512 / grid), 1)]})
    return mask, spots


def overflow(H, lod, px, pz, grid, margin=MARGIN):
    """Spots of a patch that is not split (an adaptive / sloped LOD 9 build writes its own mesh): every quad of the uniform grid
    whose sphere code would pass CODE_MAX."""
    codes, rise, _ = quad_codes(H, lod, px, pz, grid, margin=margin)
    return [_spot(lod, px, pz, grid, 1, j, i, rise[j, i]) for j, i in zip(*np.nonzero(codes > CODE_MAX))]


def gentle(G, lod, grid):
    """Can no quad of a grid patch whose ground slopes at most G (m per m) need a sphere code above CODE_MAX? Bound: a quad of edge
    q holds at most G * q * sqrt(2) of height; its sphere then has at most half its box diagonal + the centre's rounding."""
    unit = 4 * 2 ** (lod - 9)
    q = 512 * 2 ** (lod - 9) / grid + 0.1
    r = 0.5 * math.sqrt(2 * q * q + (G * q * math.sqrt(2) + 0.2) ** 2) + unit * math.sqrt(3) / 2 + 0.5 + MARGIN
    return r <= (CODE_MAX + 1) * unit * math.sqrt(3)


def scan_cell(H, cx, cz, grids, split9=True, step=2.0):
    """[spot] of one LOD 12 cell (cx, cz) that no mesh holds, for the pre-check. grids = {lod: grid or {(px, pz): grid}} (absolute
    patch indices). split9 False: the LOD 9 build is adaptive / sloped (not split), so every LOD 9 overflow counts. The slope of
    H on a `step` m lattice (the bake's 2 m nodes) bounds each patch first (gentle); only patches with steeper ground get
    quad_codes."""
    x0, z0 = worldlayout.cell_origin(cx, cz)
    n_s = int(4096 / step)
    X, Z = np.meshgrid(x0 + np.arange(n_s + 1) * step, z0 + np.arange(n_s + 1) * step)
    Y = H(X, Z)
    sx, sz = np.abs(np.diff(Y, axis=1)) / step, np.abs(np.diff(Y, axis=0)) / step
    G = np.sqrt(np.maximum(sx[:-1], sx[1:]) ** 2 + np.maximum(sz[:, :-1], sz[:, 1:]) ** 2)      # per lattice cell (bilinear)
    spots = []
    for lod in sorted(grids):
        k = int(512 * 2 ** (lod - 9) / step)
        Gp = G.reshape(n_s // k, k, n_s // k, k).max(axis=(1, 3))                                 # per patch
        n = 1 << (12 - lod)
        for j, i in zip(*np.nonzero(Gp >= 0)):
            px, pz = cx * n + int(i), cz * n + int(j)
            g = grids[lod] if isinstance(grids[lod], int) else grids[lod][(px, pz)]
            if gentle(float(Gp[j, i]), lod, g):
                continue
            spots += overflow(H, lod, px, pz, g) if lod == 9 and not split9 else split(H, lod, px, pz, g)[1]
    return spots


def scan(H, grids, split9=True, cells=None):
    """scan_cell over the heightfield's extent (or the given [(cx, cz)] cells), cluster()ed."""
    if cells is None:
        cells = [(H.cell[0] + i, H.cell[1] + j) for j in range(H.cells[1]) for i in range(H.cells[0])]
    return cluster([s for cx, cz in cells for s in scan_cell(H, cx, cz, grids, split9)])


def describe(spot):
    """Plain-language text of a spot for the editor's Problems drawer."""
    if "atlas" in spot:
        return ("Ground too steep here: %d steep places in one 512 m terrain patch need more mesh than a patch can hold. Smooth "
                "some of the walls or lower them with the height brush." % spot["atlas"])
    deg = math.degrees(math.atan2(spot["rise"], spot["quad"] * math.sqrt(2)))
    return ("Wall too steep here: about %.0f m of height within %.0f m (%.0f degrees), more than the terrain mesh can hold. Smooth "
            "it or lower it with the height brush." % (spot["rise"], spot["quad"], deg) +
            (" %d more places like it are not listed." % spot["more"] if spot.get("more") else ""))


PLACES_MAX = 20         # cluster(): at most this many places are listed (a long wall would fill the Problems drawer)


def cluster(spots, reach=128.0):
    """One spot per place: spots within `reach` m of a kept one (any LOD) are merged into it (the tallest rise first); at most
    PLACES_MAX places, the last one then counting the places left out ("more")."""
    out = []
    for s in sorted(spots, key=lambda s: (-s.get("rise", 1e9), s["pos"])):
        if all(math.hypot(s["pos"][0] - o["pos"][0], s["pos"][1] - o["pos"][1]) > reach for o in out):
            out.append(dict(s))
    if len(out) > PLACES_MAX:
        out, rest = out[:PLACES_MAX], len(out) - PLACES_MAX
        out[-1]["more"] = rest
    return out


def main(argv):
    import terrain_gen as tg
    opts = {"--grid9": "24", "--grid": "16"}
    pos, it = [], iter(argv)
    for a in it:
        if a in opts:
            opts[a] = next(it)
        else:
            pos.append(a)
    if len(pos) != 3:
        sys.exit(__doc__)
    H = tg.heightfield(int(pos[1]), int(pos[2]), heightmap=pos[0])
    for lod, px, pz in tg.cell_tasks(H, [9, 10, 11, 12]):
        mask, spots = split(H, lod, px, pz, int(opts["--grid9"] if lod == 9 else opts["--grid"]))
        if mask.any() or spots:
            print("patch_%02d_%02d_%02d: %d cells split%s" % (lod, px, pz, mask.sum(),
                                                             "".join("\n  %s at %s" % (describe(s), s["pos"]) for s in spots)))


if __name__ == "__main__":
    main(sys.argv[1:])
