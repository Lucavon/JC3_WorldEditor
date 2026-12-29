"""Global maps for a world bigger than vanilla's 32,768 m square (B2a; docs/terrain.md "Global maps for a bigger world").

`terrain_gen_maps.py` bakes the vanilla square: vanilla's maps are the base and the layer is blended into them. When the maps square of the
layout (worldlayout.maps_box) is not vanilla's, the world is entirely generated ground and there is no vanilla base: every map is computed
from the layer's ground over the whole world square [ox, ox + S)^2 and written in the format the DLL's `world_size` keys expect
(build/reports/ws-p2p4.md section 4; everything south-up unless noted, texel (i, j) = world x = ox + ..i.., z = oz + ..j..):

  textures/water/water_mod.ddsc        BC1, S/32 square (32 m texels, 2048 at 65,536 m), full mip chain, south-up, texel centres: R = WaveWorks
                                       scale, G = Gerstner (shore swell) as a function of the water depth (vanilla's fitted table)
  terrain/water_nvwaveworks_mod.rawc   1,024^2 u8, NORTH-up (row 0 = z oz + S), texel i at x = ox + i S/1023, row j at z = oz + S - j S/1023
  terrain/water_gerstner_mod.rawc      the same for G
  terrain/nv_water_cull_mask.rawc      512^2 bits, MSB first, 64 m cells, north-up, covering the 32,768 m window whose south-west corner is
                                       (ocean_mask_x, ocean_mask_z) (the DLL key): 1 = water, 0 = land cell; outside the window the ocean is
                                       never culled. The window is chosen over the low inland land (choose_window)
  terrain/global_heightfield.rawc      512^2 f32 world Y, row = z (south first), node (i, j) at (ox + i S/512, oz + j S/512): the highest ground
                                       within half a node spacing; the outer ring (row / column 0 and 511) is forced to open sea (the engine
                                       pairs the last row / column with the first)
  textures/landscape/horizon_0..31.ddsc BC4, S/16 square (16 m texels, 4096 at 65,536 m), one mip, south-up; value * 4096 = world height below
                                       which a point is in the terrain's sun shadow (docs/world-data.md "Generating horizon maps")

The ground is the layer's heightfield sampled once on an 8 m grid (`ground_grid`, a float32 .npy of (S/8 + 1)^2 nodes, mapped by every
worker); the water, heightfield and cull maps come from it, and so does the horizon: for the sun of a slice H(P) = max over s >= 0 of
g(P + s u) - s tan e is the suffix maximum along the line through P in the sun direction, so it is computed **for whole lines at once**
(`horizon_slice`: lines parallel to u every 8 m, samples every 8 m, one reverse running maximum per line, then each pixel reads its two
neighbouring lines and samples bilinearly). That is exact for the samples it uses and costs one sample per 8 m x 8 m of world per slice
whatever the sun's height, where marching a ray per pixel costs up to 8,000 steps (slices 0 and 31 have a 0.3 degree sun whose shadows
cross the whole world).

Usage (the world layout comes from JC3_WORLD = "size,ox,oz,maps_ox,maps_oz,maps_size", worldlayout.py):
  python tools/re/terrain_gen_maps_world.py <out_root> <cell_x12> <cell_z12> --heightmap FILE [--hm-range LO,HI] [--seed N] [--jobs N]
        [--state DIR] [--areas WAVES.json] [--bias M] [--no-horizon] [--only water|heightfield|cull|horizon] [--slices 0,15,31]
        [--ocean-window X,Z] [--preview DIR] [--priority below|normal] [--min-free-gb G]
  --whole-world: treat the layout's whole world as the maps square although its maps extents are still vanilla's (the heightmap was baked for
  that 3-field JC3_WORLD, so the layout stays as it is for reading it; used until the builder sets the maps extents itself).
  --priority below: Windows BELOW_NORMAL priority class for this process and its workers (they inherit it), so a long build next to it is not starved.
  --min-free-gb G: stop (a clear error) when less than G GB of RAM is free at the start of a stage or of a horizon slice.
`terrain_gen_maps.py` calls `bake()` with the same options when the maps square is not vanilla's.
"""
import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import avtx  # noqa: E402
import native_raster  # noqa: E402  (horizon lines / values / blocks, BC4, BC1)
import sun_path  # noqa: E402
import terrain_gen  # noqa: E402
import terrain_gen_maps as tgm  # noqa: E402
import worldlayout  # noqa: E402

SEA = 1024.0
GRID = 8.0                    # ground grid spacing (m)
LINE_SPACING = 8.0            # lateral spacing of the horizon lines (m)
LINE_STEP = 4.0               # sample spacing along a horizon line (m): 8 m misses crests by up to 5 m at a 0.3 degree sun, 4 m by 2 m
DEFAULT_BIAS = tgm.BIAS       # metres subtracted from the shadow height (vanilla's -8)
VANILLA_BOX = (-16384, -16384, 16384, 16384)
OPEN_SEA_FILL = SEA - 1000.0  # ground where the layer has none (outside its extent): deep open sea
CULL_WINDOW = 32768.0         # the cull mask's window (512 cells of 64 m)
CULL_MARGIN = 2.0             # a 64 m cell whose lowest ground is more than this above the sea is land (no ocean drawn): vanilla's rule
HF_EDGE = 1                   # outer ring of the global heightfield forced to open sea (the engine pairs the last row / column with the first)
HF_EDGE_Y = SEA - 4.0
HORIZON_SLICES = 32
HORIZON_MAX_JOBS = 6          # a slice holds its line array (up to ~0.6 GB at 65,536 m) next to the mapped grid
GRID_ROWS = 1 << 22           # grid nodes evaluated at a time


def free_ram_gb():
    """Free physical RAM in GB (Windows GlobalMemoryStatusEx); None when it cannot be read."""
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32), ("ullTotalPhys", ctypes.c_uint64),
                        ("ullAvailPhys", ctypes.c_uint64), ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                        ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64), ("sullAvailExtendedVirtual", ctypes.c_uint64)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return None
        return m.ullAvailPhys / float(1 << 30)
    except (AttributeError, OSError, ImportError):
        return None


def set_priority(level):
    """'below' = BELOW_NORMAL_PRIORITY_CLASS for this process (child processes inherit it); 'normal' leaves it. False when it did not apply."""
    if level != "below":
        return level == "normal"
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p            # a 64-bit pseudo handle (-1): the default int return / argument type breaks it
        k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k.SetPriorityClass.restype = ctypes.c_int
        return bool(k.SetPriorityClass(k.GetCurrentProcess(), 0x4000))
    except (AttributeError, OSError):
        return False


def check_ram(min_gb, where):
    if min_gb > 0:
        f = free_ram_gb()
        if f is not None and f < min_gb:
            raise MemoryError("world maps: %.1f GB of RAM free (< --min-free-gb %g) at %s: stopped" % (f, min_gb, where))


def is_world():
    """True when the maps square is not vanilla's (then `bake` replaces terrain_gen_maps' vanilla bake)."""
    return tuple(int(v) for v in worldlayout.maps_box()) != VANILLA_BOX


class Plan:
    """Sizes of every map for the maps square of the layout (square, origin ox / oz, side S, a multiple of 4,096 m)."""

    def __init__(self):
        x0, z0, x1, z1 = (int(v) for v in worldlayout.maps_box())
        self.ox, self.oz, self.S = x0, z0, x1 - x0
        if x1 - x0 != z1 - z0 or self.S % 4096:
            raise ValueError("maps square %s: a square whose side is a multiple of 4,096 m" % (worldlayout.maps_box(),))
        self.water_n = self.S // 32          # water_mod texels per side (32 m, vanilla's)
        self.horizon_n = self.S // 16        # horizon texels per side (16 m, vanilla's)
        self.rawc_n = 1024
        self.hf_n = 512
        self.cull_n = 512
        self.grid_n = int(self.S // GRID) + 1    # ground grid nodes per side

    def node_x(self, i):
        return self.ox + np.asarray(i) * GRID

    def window(self):
        return min(float(self.S), CULL_WINDOW)

    def json(self):
        return {"origin": [self.ox, self.oz], "size": self.S, "water_mod": self.water_n, "horizon": self.horizon_n, "rawc": self.rawc_n,
                "global_heightfield": self.hf_n, "grid": GRID}


# ---------------------------------------------------------------- the ground grid

def fast_ground(H, X, Z):
    """The layer's ground at world X, Z. HeightmapIsland's own __call__ minus the vanilla-seabed lookup and the fade when the layer has
    neither (an Earth layer: `lower` true, fade 0): the same bilinear on the baked heightmap, bit for bit (test_b2a)."""
    if getattr(H, "sculpt", None) is None and (H.base == "vanilla" or (H.lowers and not H.fade)) and hasattr(H, "_uv"):
        return H._bilinear(H.hm, *H._uv(H.hm, X, Z))
    return H(X, Z)


def grid_nodes(H, plan, js, is_):
    """The ground grid's nodes at rows js, columns is_ (index arrays), float32."""
    X, Z = np.meshgrid(plan.ox + is_ * GRID, plan.oz + js * GRID)
    y = fast_ground(H, X, Z)
    out = ((X < H.x0) | (X > H.x0 + H.w) | (Z < H.z0) | (Z > H.z0 + H.d))
    if out.any():
        y = np.where(out, OPEN_SEA_FILL, y)
    return y.astype(np.float32)


class LiveGrid:
    """The ground grid of a heightfield that is read where it is asked for (g[rows, cols], two slices): a part of the water maps needs no whole grid."""

    def __init__(self, H, plan):
        self.H, self.plan, self.shape = H, plan, (plan.grid_n, plan.grid_n)

    def __getitem__(self, at):
        return grid_nodes(self.H, self.plan, *(np.arange(*s.indices(n)) for s, n in zip(at, self.shape)))


def grid_key(plan, heightmap, hm_range, seed, H):
    h = hashlib.sha1()
    st = os.stat(heightmap)
    sc = heightmap + ".json"
    h.update(repr((plan.json(), os.path.abspath(heightmap), st.st_size, st.st_mtime_ns, hm_range, seed, H.x0, H.z0, H.w, H.d, H.base, H.lowers,
                   H.fade, os.stat(sc).st_mtime_ns if os.path.exists(sc) else 0, "v1")).encode())
    return h.hexdigest()[:16]


def ground_grid(H, plan, path, heightmap="", hm_range="", seed=1, log=print):
    """Write (or reuse) the ground grid float32 (grid_n, grid_n) [z, x] at `path` (+ .key); returns the read-only memory map."""
    key = grid_key(plan, heightmap, hm_range, seed, H) if heightmap and os.path.exists(heightmap) else None
    kf = path + ".key"
    if key and os.path.exists(path) and os.path.exists(kf) and open(kf).read() == key:
        log("world maps: ground grid reused (%s)" % os.path.basename(path))
        return np.load(path, mmap_mode="r")
    t0 = time.time()
    n = plan.grid_n
    mm = np.lib.format.open_memmap(path + ".tmp.npy", "w+", np.float32, (n, n))
    step = max(1, GRID_ROWS // n)
    for j0 in range(0, n, step):
        mm[j0:min(n, j0 + step)] = grid_nodes(H, plan, np.arange(j0, min(n, j0 + step)), np.arange(n))
    mm.flush()
    del mm
    os.replace(path + ".tmp.npy", path)
    if key:
        open(kf, "w").write(key)
    log("world maps: ground grid %d x %d nodes of %g m in %.0f s" % (n, n, GRID, time.time() - t0))
    return np.load(path, mmap_mode="r")


# ---------------------------------------------------------------- BC1 / BC4

def bc4_encode_blocks(v):
    """v (N, 16) in 0..255 -> (N, 8) uint8, BC4 in the 8-level mode: the endpoints are the block's highest value rounded up and its lowest rounded down
    (one moved apart when they are equal), every texel takes the nearest of the 8 palette entries (the first of equals)."""
    return native_raster.bc4_encode_blocks(v)


def image_to_blocks(a):
    """(H, W[, C]) image -> (N, 16[, C]) blocks in raster block order, pixels in row-major order inside a block."""
    h, w = a.shape[:2]
    c = a.shape[2:]
    return a.reshape((h // 4, 4, w // 4, 4) + c).swapaxes(1, 2).reshape((-1, 16) + c)


def bc1_encode_blocks(px):
    """px (N, 16, 3) -> (N, 8) uint8, BC1 in the 4-colour mode: the endpoints are the extremes of the block along its dominant colour axis (the
    eigenvector of the largest eigenvalue of its covariance; red for a flat block), rounded to 5:6:5, every pixel takes the nearest of the 4 colours."""
    return native_raster.bc1_encode_blocks(px)


def encode_chunked(fn, blocks, chunk=1 << 16):
    return np.concatenate([fn(blocks[i:i + chunk]) for i in range(0, len(blocks), chunk)]) if len(blocks) else np.empty((0, 8), np.uint8)


def bc1_mip_chain(img):
    """img (N, N, 3) float32 -> list of BC1 byte strings for mips N, N/2, ... 1 (a mip below 4 x 4 is one block with its pixels repeated)."""
    out, cur = [], np.asarray(img, np.float32)
    while True:
        s = cur.shape[0]
        if s >= 4:
            blk = image_to_blocks(cur)
        else:
            pad = np.tile(cur, (4 // s, 4 // s, 1))
            blk = image_to_blocks(pad)
        out.append(encode_chunked(bc1_encode_blocks, blk).tobytes())
        if s == 1:
            break
        cur = cur.reshape(s // 2, 2, s // 2, 2, 3).mean((1, 3))
    return out


# ---------------------------------------------------------------- water maps (water_mod, the two rawc)

def water_depth_table():
    """(mids, R, G) of vanilla water per depth band (terrain_gen_maps.depth_table: the vanilla texture against the vanilla heightfield)."""
    img = tgm.bc1_decode(open(tgm.WATER_TEX_BASE, "rb").read())
    return tgm.depth_table(img)


def by_block(g, k, rect, op, rows=64):
    """op (np.max / np.min) of the k x k grid nodes from the south-west corner of each block of the rect (i0, j0, nx, nz) of blocks, [nz, nx] float32."""
    i0, j0, nx, nz = rect
    out = np.empty((nz, nx), np.float32)
    for a in range(0, nz, rows):
        b = min(nz, a + rows)
        blk = np.asarray(g[(j0 + a) * k:(j0 + b) * k, i0 * k:(i0 + nx) * k])
        out[a:b] = op(blk.reshape(b - a, k, nx, k), axis=(1, 3))
    return out


def water_rg(g, plan, table, areas=(), sheltered=True, rect=None):
    """(nz, nx, 2) float32 R / G at the water_mod texel centres of the texel rect (i0, j0, nx, nz), None = the map (row 0 = south): the vanilla function
    of the depth at the texel's ground; a wave area (T3, terrain_gen_maps.area_weights) then sets R / G inside its outline. The centres lie on grid
    nodes (32 m texels, 8 m grid). sheltered: near a shore the water is a coast's whatever its depth (terrain_gen_maps.shelter)."""
    n = plan.water_n
    res = plan.S / n
    k = int(round(res / GRID))
    want = rect or (0, 0, n, n)
    pad = int(tgm.SHELTER_END // res) + 2 if sheltered else 0                 # texels round the rect whose land shelters it
    i0, j0 = max(0, want[0] - pad), max(0, want[1] - pad)
    nx, nz = min(n, want[0] + want[2] + pad) - i0, min(n, want[1] + want[3] + pad) - j0
    ground = np.asarray(g[j0 * k + k // 2:(j0 + nz) * k:k, i0 * k + k // 2:(i0 + nx) * k:k], np.float32)
    mids, R, G = table
    depth = SEA - ground
    rg = np.stack([np.interp(depth, mids, R), np.interp(depth, mids, G)], -1).astype(np.float32)
    if sheltered:
        tgm.shelter(rg, by_block(g, k, (i0, j0, nx, nz), np.max) > SEA, res, table, col0=i0)     # (any grid node of the texel, as tgm.water_cell)
    rg = rg[want[1] - j0:want[1] - j0 + want[3], want[0] - i0:want[0] - i0 + want[2]]
    for wt, waves, swell in tgm.area_weights(areas, n, n) if areas else ():
        wt = wt[want[1]:want[1] + want[3], want[0]:want[0] + want[2]]
        for ch, v in ((0, waves), (1, swell)):
            if v is not None:
                rg[..., ch] = rg[..., ch] * (1 - wt) + 255.0 * float(v) * wt
    return rg


def cpu_maps(rg, plan, at=(0, 0), into=None):
    """The two CPU maps (uint8, north-up) of the R / G texels rg, whose first texel is `at` (i0, j0): node i at x = ox + i S/1023, row j at
    z = oz + S - j S/1023, bilinear from the 32 m texels (centres). into: change only the nodes that read nothing but rg's texels."""
    n, r = plan.water_n, plan.rawc_n
    out = into or [np.empty((r, r), np.uint8) for _ in range(2)]
    res = plan.S / n
    xs = np.clip((np.arange(r) * plan.S / (r - 1)) / res - 0.5, 0, n - 1.000001)
    zs = np.clip(((plan.S - np.arange(r) * plan.S / (r - 1))) / res - 0.5, 0, n - 1.000001)
    cols, rows = (np.nonzero((v >= a) & (v.astype(np.int64) + 1 < a + m))[0] for v, a, m in ((xs, at[0], rg.shape[1]), (zs, at[1], rg.shape[0])))
    X, Z = np.meshgrid(xs[cols], zs[rows])
    i, j = X.astype(np.int64), Z.astype(np.int64)
    ax, az = X - i, Z - j
    i, j = i - at[0], j - at[1]
    for ch in range(2):
        c = rg[..., ch]
        v = (c[j, i] * (1 - ax) + c[j, i + 1] * ax) * (1 - az) + (c[j + 1, i] * (1 - ax) + c[j + 1, i + 1] * ax) * az
        out[ch][np.ix_(rows, cols)] = np.clip(np.rint(v), 0, 255).astype(np.uint8)
    return out


def bake_water(g, plan, out_root, areas=(), log=print, sheltered=True):
    like = open(tgm.WATER_TEX_BASE, "rb").read()
    table = water_depth_table()
    rg = water_rg(g, plan, table, areas, sheltered)
    n = plan.water_n
    img = np.concatenate([rg, np.zeros((n, n, 1), np.float32)], -1)
    chain = bc1_mip_chain(img)
    hdr = avtx.parse(like)
    tex = avtx.make(n, n, hdr["fmt"], chain, like, flags=hdr["flags"])
    maps = cpu_maps(rg, plan)
    for rel, v in zip(tgm.WATER_FILES, (tex, maps[0].tobytes(), maps[1].tobytes())):
        p = os.path.join(out_root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(v)
    log("water: water_mod %dx%d BC1 with %d mips, rawc %dx%d (R %d..%d, G %d..%d)" % (
        n, n, len(chain), plan.rawc_n, plan.rawc_n, maps[0].min(), maps[0].max(), maps[1].min(), maps[1].max()))
    return rg


def water_rect(g, plan, files, rect, table, areas, window):
    """Make the WATER_ALIGN texel rect of the world's water maps `files` (terrain_gen_maps.read_water) what `bake_water` and `bake_cull` (its window at
    `window`) write there, but for the mips below 5 (a texel of them is 2 km and more)."""
    n, (i0, j0, nx, nz) = plan.water_n, rect
    a0, b0 = max(0, i0 - 2), max(0, j0 - 2)                                  # (a CPU map's node reads the texels on both sides of it)
    wide = water_rg(g, plan, table, areas, rect=(a0, b0, min(n, i0 + nx + 2) - a0, min(n, j0 + nz + 2) - b0))
    rg = wide[j0 - b0:j0 - b0 + nz, i0 - a0:i0 - a0 + nx]
    tgm.put_texels(files[0], n, rect, np.concatenate([rg, np.zeros((nz, nx, 1), np.float32)], -1))
    cpu_maps(wide, plan, (a0, b0), files[1:3])
    cells = tuple(v // 2 for v in rect)
    cull_bits(by_block(g, int(64 // GRID), cells, np.min), plan, window[0], window[1], at=cells[:2], into=files[3])


# ---------------------------------------------------------------- cull mask + its window

def lowest_by_cell(g, plan, cell=64.0):
    """(n64, n64) lowest ground of every 64 m cell ([z, x], world Y; the 8 x 8 grid nodes from the cell's corner), from the 8 m grid."""
    n64 = int(plan.S // cell)
    return by_block(g, int(cell // GRID), (0, 0, n64, n64), np.min)


def window_score(lo, margin=CULL_MARGIN):
    """Per 64 m cell: how much culling the ocean there is worth. Land cells (lowest ground more than `margin` above the sea) are the ones the
    mask removes the ocean from: low land (up to 12 m: waves and storm swell still reach it) counts 1, high land (the ocean is hidden below it
    anyway, but still drawn) counts 0.25."""
    land = lo > SEA + margin
    return np.where(land, np.where(lo <= SEA + 12.0, 1.0, 0.25), 0.0)


def choose_window(lo, plan, margin=CULL_MARGIN, step_m=512.0):
    """The cull window (32,768 m, south-west corner on a `step_m` lattice inside the world) with the highest total of window_score; the whole
    world when it is not bigger than the window. Returns (mask_x, mask_z, stats)."""
    sc = window_score(lo, margin).astype(np.float64)
    n64 = sc.shape[0]
    w = int(plan.window() // 64)
    if plan.S <= CULL_WINDOW:
        return float(plan.ox), float(plan.oz), {"whole_world": True, "land_cells": int((lo > SEA + margin).sum()), "score": float(sc.sum())}
    ii = np.pad(sc, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    st = int(step_m // 64)
    best = (-1.0, 0, 0)
    for j in range(0, n64 - w + 1, st):
        for i in range(0, n64 - w + 1, st):
            v = ii[j + w, i + w] - ii[j, i + w] - ii[j + w, i] + ii[j, i]
            if v > best[0]:
                best = (v, i, j)
    v, i, j = best
    land = lo > SEA + margin
    return float(plan.ox + i * 64), float(plan.oz + j * 64), {
        "whole_world": False, "score": float(v), "score_world": float(sc.sum()), "land_cells_in_window": int(land[j:j + w, i:i + w].sum()),
        "land_cells_world": int(land.sum()), "low_land_cells_in_window": int((land & (lo <= SEA + 12.0))[j:j + w, i:i + w].sum()),
        "low_land_cells_world": int((land & (lo <= SEA + 12.0)).sum())}


def cull_bits(lo, plan, mask_x, mask_z, margin=CULL_MARGIN, at=(0, 0), into=None):
    """The 512 x 512 bit mask (bool, [row, col] as stored: row 0 = the window's north edge): 1 = water; 0 = a land cell of the world inside
    the window; cells outside the world stay 1. lo: the lowest ground of the cells from cell `at` (column, row) on; into: a mask to change only there."""
    bits = np.ones((plan.cull_n, plan.cull_n), bool) if into is None else into
    di, dj = at[0] - int(round((mask_x - plan.ox) / 64)), at[1] - int(round((mask_z - plan.oz) / 64))      # lo's corner in window cells
    a, b, c, d = max(0, di), max(0, dj), min(plan.cull_n, di + lo.shape[1]), min(plan.cull_n, dj + lo.shape[0])
    if a < c and b < d:
        bits[plan.cull_n - d:plan.cull_n - b, a:c] = (lo[b - dj:d - dj, a - di:c - di] <= SEA + margin)[::-1]      # (north-up)
    return bits


def window_stats(lo, plan, mx, mz, margin=CULL_MARGIN):
    """What a window at (mx, mz) holds: its land cells and its low land (up to 12 m above the sea) against the world's."""
    w = int(plan.window() // 64)
    i0, j0 = int(round((mx - plan.ox) / 64)), int(round((mz - plan.oz) / 64))
    land = lo > SEA + margin
    low = land & (lo <= SEA + 12.0)
    sl = (slice(max(0, j0), j0 + w), slice(max(0, i0), i0 + w))
    return {"land_cells_in_window": int(land[sl].sum()), "land_cells_world": int(land.sum()), "low_land_cells_in_window": int(low[sl].sum()),
            "low_land_cells_world": int(low.sum())}


def bake_cull(lo, plan, out_root, margin=CULL_MARGIN, window=None, log=print):
    """window = (mask_x, mask_z) to force the cull window (a 512 m lattice point inside the world), else choose_window's."""
    if window is None:
        mx, mz, stats = choose_window(lo, plan, margin)
    else:
        mx, mz = float(window[0]), float(window[1])
        if not (plan.ox <= mx <= plan.ox + plan.S - plan.window() and plan.oz <= mz <= plan.oz + plan.S - plan.window()):
            raise SystemExit("--ocean-window %g,%g: the %g m window must lie inside the world (x %g..%g, z %g..%g)" % (
                mx, mz, plan.window(), plan.ox, plan.ox + plan.S - plan.window(), plan.oz, plan.oz + plan.S - plan.window()))
        stats = dict(window_stats(lo, plan, mx, mz, margin), forced=True)
    bits = cull_bits(lo, plan, mx, mz, margin)
    os.makedirs(os.path.join(out_root, "terrain"), exist_ok=True)
    open(os.path.join(out_root, "terrain", "nv_water_cull_mask.rawc"), "wb").write(np.packbits(bits.reshape(-1)).tobytes())
    log("cull mask: window from x %.0f, z %.0f (ocean_mask_x / ocean_mask_z), %s" % (mx, mz, json.dumps(stats)))
    return mx, mz, stats, bits


# ---------------------------------------------------------------- global heightfield

def bake_heightfield(g, plan, out_root, log=print):
    """512^2 nodes at S/512: the highest ground within half a node spacing round the node (the coarse grid never undercuts land); the outer
    HF_EDGE rings are open sea."""
    n = plan.hf_n
    k = int(round(plan.S / n / GRID))          # grid nodes per heightfield node
    r = k // 2                                  # half spacing in grid nodes
    gn = g.shape[0]
    out = np.empty((n, n), np.float32)
    for j in range(n):
        j0, j1 = max(0, j * k - r), min(gn, j * k + r + 1)
        rows = np.asarray(g[j0:j1]).max(0)                                      # (gn,) highest over the rows of this node row
        pad = np.pad(rows, (r, r), mode="constant", constant_values=-1e9)
        win = np.lib.stride_tricks.sliding_window_view(pad, 2 * r + 1).max(1)    # highest over the columns j-window
        out[j] = win[::k][:n]
    edge = np.zeros((n, n), bool)
    edge[:HF_EDGE], edge[-HF_EDGE:], edge[:, :HF_EDGE], edge[:, -HF_EDGE:] = True, True, True, True
    land_edge = int((edge & (out > HF_EDGE_Y)).sum())
    out = np.where(edge, np.minimum(out, HF_EDGE_Y), out).astype(np.float32)
    os.makedirs(os.path.join(out_root, "terrain"), exist_ok=True)
    out.astype("<f4").tofile(os.path.join(out_root, "terrain", "global_heightfield.rawc"))
    log("global_heightfield.rawc: %dx%d nodes of %g m, Y %.1f..%.1f, %d edge-ring nodes forced to open sea" % (
        n, n, plan.S / n, out.min(), out.max(), land_edge))
    return out, land_edge


# ---------------------------------------------------------------- horizon maps

def sun_dir(k):
    lx, ly, lz = sun_path.light(5.5 + 13.0 * k / (HORIZON_SLICES - 1))
    h = math.hypot(lx, lz)
    return -lx / h, -lz / h, -ly / h


def horizon_lines(g, plan, ux, uz, tan_e):
    """The suffix-maximum field of one sun: (H, s_lo, q_lo, ns, nq) with H[m, j] (float32 world Y) = max over s >= s_j of g(q_m n + s u) -
    (s - s_j) tan e for the lines q_m = q_lo + m LINE_SPACING and the samples s_j = s_lo + j LINE_STEP, n = (-uz, ux), coordinates local to the
    world's corner; samples outside the world count as open sea."""
    S = float(plan.S)
    cs = [0.0 * ux + 0.0 * uz, S * ux, S * uz, S * (ux + uz)]
    cq = [0.0, -S * uz, S * ux, S * (ux - uz)]
    s_lo, q_lo = math.floor(min(cs) / LINE_STEP) * LINE_STEP - LINE_STEP, math.floor(min(cq) / LINE_SPACING) * LINE_SPACING - LINE_SPACING
    ns = int(math.ceil((max(cs) - s_lo) / LINE_STEP)) + 2
    nq = int(math.ceil((max(cq) - q_lo) / LINE_SPACING)) + 2
    H = np.empty((nq, ns), np.float32)
    native_raster.horizon_lines(g, S, ux, uz, tan_e, H, s_lo, q_lo)      # the ground along each line is read bilinearly from g (OPEN_SEA_FILL outside the world)
    return H, s_lo, q_lo, ns, nq


def horizon_values(H, s_lo, q_lo, plan, ux, uz, tan_e, g):
    """World height (float32 (N, N), row 0 = z min) at the horizon texel centres: the pixel's own ground, or the line field of the first sample
    AHEAD of it (toward the sun) carried back to the pixel (- the distance x tan e), read bilinearly between the two neighbouring lines; the
    samples behind the pixel are not part of its ray. The centres lie on grid nodes (the pitch is two grid spacings)."""
    n = plan.horizon_n
    pitch = plan.S / n
    assert abs(pitch - 2 * GRID) < 1e-9, "the horizon texel centres are meant to lie on the 8 m grid (16 m texels)"
    return native_raster.horizon_values(H, s_lo, q_lo, plan.S, n, ux, uz, tan_e, g)


def horizon_slice(g, plan, k, bias, out_root, like):
    """Bake slice k: returns its log line."""
    t0 = time.time()
    ux, uz, tan_e = sun_dir(k)
    H, s_lo, q_lo, ns, nq = horizon_lines(g, plan, ux, uz, tan_e)
    vals = horizon_values(H, s_lo, q_lo, plan, ux, uz, tan_e, g) - np.float32(bias)
    del H
    blocks = native_raster.horizon_blocks(vals)                           # clip(vals / 4096 * 255, 0, 255) in 4 x 4 blocks, BC4
    hdr = avtx.parse(like)
    n = plan.horizon_n
    data = avtx.make(n, n, hdr["fmt"], [blocks.tobytes()], like, flags=hdr["flags"])
    d = os.path.join(out_root, "textures", "landscape")
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "horizon_%d.ddsc" % k), "wb").write(data)
    e = math.degrees(math.atan(tan_e))
    return "horizon_%d: sun %5.1f deg, lines %d x %d, Y %.0f..%.0f m, %.0f s" % (k, e, nq, ns, float(vals.min()), float(vals.max()), time.time() - t0)


_W = {}


def _horizon_init(grid_path, plan_args, bias, out_root, like_path, priority="normal", min_free=0.0):
    set_priority(priority)
    _W["min_free"] = min_free
    worldlayout.configure(*plan_args)
    _W["g"], _W["plan"], _W["bias"], _W["out"] = np.load(grid_path, mmap_mode="r"), Plan(), bias, out_root
    _W["like"] = open(like_path, "rb").read()


def _horizon_job(k):
    check_ram(_W["min_free"], "horizon slice %d" % k)
    return k, horizon_slice(_W["g"], _W["plan"], k, _W["bias"], _W["out"], _W["like"])


def bake_horizon(grid_path, g, plan, out_root, bias=DEFAULT_BIAS, slices=range(HORIZON_SLICES), jobs=1, log=print, priority="normal", min_free=0.0):
    like = os.path.join(tgm.HORIZON_BASE, "horizon_0.ddsc")
    slices = list(slices)
    import pools                                 # OP-5: a pool that fails instead of hanging, sized by free commit and RAM too
    jobs = min(pools.jobs(jobs, 1.0, "world horizon maps", len(slices)), HORIZON_MAX_JOBS)
    if jobs > 1:
        layout = (worldlayout.SIZE, (worldlayout.OX, worldlayout.OZ), (worldlayout.MAPS_OX, worldlayout.MAPS_OZ, worldlayout.MAPS_SIZE))
        with pools.Pool(jobs, _horizon_init, (grid_path, layout, bias, out_root, like, priority, min_free), what="world horizon maps") as pool:
            lines = dict(pool.imap_unordered(_horizon_job, slices))
        for k in slices:
            log(lines[k])
    else:
        like_b = open(like, "rb").read()
        for k in slices:
            check_ram(min_free, "horizon slice %d" % k)
            log(horizon_slice(g, plan, k, bias, out_root, like_b))


# ---------------------------------------------------------------- previews

def previews(dirname, plan, out_root, rg, hf, bits, lo, window, slices=(0, 8, 15, 23, 31)):
    """PNGs (geographic: north = -Z at the top, west left; the arrays' own row 0 is z min = north, so nothing is flipped except the stored cull
    mask, whose row 0 is the window's z max)."""
    from PIL import Image
    os.makedirs(dirname, exist_ok=True)

    def save(name, a, size=1024):
        im = Image.fromarray(a)
        if max(im.size) > size:
            im = im.resize((size, size), Image.BILINEAR)
        im.save(os.path.join(dirname, name))

    save("water_R.png", np.clip(rg[..., 0], 0, 255).astype(np.uint8))
    save("water_G.png", np.clip(rg[..., 1], 0, 255).astype(np.uint8))
    save("heightfield.png", np.clip((hf - SEA + 100.0) / 700.0 * 255.0, 0, 255).astype(np.uint8))
    save("cull_mask.png", (bits[::-1] * 255).astype(np.uint8), 512)
    land = np.clip((lo - SEA + 20.0) / 300.0 * 255.0, 0, 255).astype(np.uint8)
    rgb = np.stack([land, land, land], -1)
    mx, mz = window
    i0, j0 = int(round((mx - plan.ox) / 64)), int(round((mz - plan.oz) / 64))
    w = int(plan.window() // 64)
    sl = (slice(max(0, j0), j0 + w), slice(max(0, i0), i0 + w), 2)
    rgb[sl] = np.maximum(rgb[sl], 90)
    save("cull_window.png", rgb)
    import horizon_fit
    for k in slices:
        p = os.path.join(out_root, "textures", "landscape", "horizon_%d.ddsc" % k)
        if os.path.exists(p):
            a = horizon_fit.read_bc4(p)
            save("horizon_%d.png" % k, np.clip((a - SEA + 200.0) / 1000.0 * 255.0, 0, 255).astype(np.uint8))


# ---------------------------------------------------------------- the bake

def parse_opts(argv):
    opts = {"--seed": "1", "--only": "", "--spike": "0", "--heightmap": "", "--hm-range": "-200,800", "--jobs": "1", "--state": "", "--areas": "",
            "--bias": str(DEFAULT_BIAS), "--slices": "", "--preview": "", "--ocean-window": "", "--priority": "normal", "--min-free-gb": "0"}
    flags = {"--no-horizon": False, "--whole-world": False}
    pos, it = [], iter(argv)
    for a in it:
        if a in opts:
            opts[a] = next(it)
        elif a in flags:
            flags[a] = True
        else:
            pos.append(a)
    return pos, opts, flags


def bake(argv, log=print):
    """The big-world bake from terrain_gen_maps.main's command line; returns the sidecar dict (also written to <state>/world_maps.json)."""
    pos, opts, flags = parse_opts(argv)
    out_root, cx, cz = pos[0], int(pos[1]), int(pos[2])
    g = None
    seed = int(opts["--seed"])
    min_free = float(opts["--min-free-gb"])
    if opts["--priority"] not in ("normal", "below"):
        raise SystemExit("--priority: below or normal")
    if not set_priority(opts["--priority"]):
        log("world maps: priority %s could not be set" % opts["--priority"])
    check_ram(min_free, "the start")
    only = opts["--only"]
    if not opts["--heightmap"]:
        raise SystemExit("world maps: the layer needs a heightmap (--heightmap FILE)")
    H = terrain_gen.heightfield(cx, cz, seed, float(opts["--spike"]), opts["--heightmap"], opts["--hm-range"])     # (checks the heightmap's layout)
    if flags["--whole-world"]:
        worldlayout.configure(worldlayout.SIZE, (worldlayout.OX, worldlayout.OZ), (worldlayout.OX, worldlayout.OZ, worldlayout.SIZE))
    plan = Plan()
    state = opts["--state"]
    tmp = None
    if state:
        os.makedirs(state, exist_ok=True)
    else:
        tmp = state = tempfile.mkdtemp(prefix="world_maps_")
    t0 = time.time()
    try:
        grid_path = os.path.join(state, "world_grid.npy")
        g = ground_grid(H, plan, grid_path, opts["--heightmap"], opts["--hm-range"], seed, log)
        areas = json.load(open(opts["--areas"])) if opts["--areas"] else ()
        side = {"plan": plan.json()}
        rg = hf = bits = lo = None
        window = (float(plan.ox), float(plan.oz))
        lo = lowest_by_cell(g, plan)
        check_ram(min_free, "the water maps")
        if only in ("", "water"):
            rg = bake_water(g, plan, out_root, areas, log)
        if only in ("", "heightfield"):
            hf, edge = bake_heightfield(g, plan, out_root, log)
            side["heightfield_edge_land_nodes"] = edge
        if only in ("", "cull"):
            force = tuple(float(v) for v in opts["--ocean-window"].split(",")) if opts["--ocean-window"] else None
            mx, mz, stats, bits = bake_cull(lo, plan, out_root, CULL_MARGIN, force, log)
            window = (mx, mz)
            side.update({"ocean_mask_x": mx, "ocean_mask_z": mz, "cull_window": stats})
        if only in ("", "horizon") and not flags["--no-horizon"]:
            sl = [int(v) for v in opts["--slices"].split(",")] if opts["--slices"] else list(range(HORIZON_SLICES))
            check_ram(min_free, "the horizon maps")
            bake_horizon(grid_path, g, plan, out_root, float(opts["--bias"]), sl, int(opts["--jobs"]), log, opts["--priority"], min_free)
        side["seconds"] = round(time.time() - t0)
        if opts["--preview"] and rg is not None and hf is not None and bits is not None:
            previews(opts["--preview"], plan, out_root, rg, hf, bits, lo, window)
        if opts["--state"]:
            json.dump(side, open(os.path.join(state, "world_maps.json"), "w"), indent=1)
        log("world maps: done in %.0f s" % (time.time() - t0))
        return side
    finally:
        g = None
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    bake(sys.argv[1:])
