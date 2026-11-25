"""Global maps for a generated island (terrain_gen.py): terrain sun shadows and ocean wave maps.

A world whose maps square is not vanilla's (worldlayout.maps_box; the Europe layout) is baked by terrain_gen_maps_world.py instead (B2a: no
vanilla base, every map over the whole world, the formats of the DLL's world_size keys); this file's bake is then not used.

Usage: python tools/re/terrain_gen_maps.py <out_root> <cell_x12> <cell_z12> [--areas WAVES.json] [--seed N] [--only horizon|water|heightfield] [--spike M] [--heightmap FILE [--hm-range LO,HI]] [--jobs N] [--state DIR] [--bias M] [--no-horizon]

Writes, under out_root (copy into ..\\dropzone; needs [dropzone] over_dlc=1 and a game restart):
  textures/landscape/horizon_0..31.ddsc   terrain sun-shadow heights (docs/world-data.md "Generating horizon maps")
  textures/water/water_mod.ddsc           ocean shader: R = WaveWorks scale, G = Gerstner shore swell (docs/terrain.md "Ocean maps")
  terrain/water_nvwaveworks_mod.rawc, terrain/water_gerstner_mod.rawc, terrain/nv_water_cull_mask.rawc   CPU copies
  terrain/global_heightfield.rawc          coarse 64 m height grid for boat land checks and AI height probes (bake_heightfield)

--bias M: metres subtracted from the shadow height (default 8, vanilla's). A bigger bias lets less terrain shade the island's
own pixels (softer / smaller shade edges), 0 = exact heights. --no-horizon: leave the 32 horizon maps out (the island casts no
terrain sun shadow beyond what vanilla's seabed did; the files stay the game's own).

Extent (T2): a baked heightmap with an extent sidecar (several cells, terrain_gen.extent_spec) is baked in one run over all its
cells, so neighbouring cells of one layer never overwrite each other's border blocks. Layers that may lower the ground (lower,
base vanilla) set heightfield nodes to their new ground; a vanilla-land edit (base vanilla) rewrites only the horizon blocks its
changed ground shades, the water blocks / pixels / cull bits it reaches and the heightfield nodes it changes (none: not written).

Horizon maps: the island only raises the terrain (terrain_gen.Island >= vanilla seabed), so every slice becomes
max(vanilla, island shadow), the island shadow being H(p) = max over s >= 0 of h(p + s*u) - s*tan(e) with the island
heightmap (8 m grid) and the slice's sun (sun_path.py at 5.5 + 13 k / 31 h). Only BC4 blocks that change are re-encoded.
Base: the set the game streams (dlc_win64/mech_land_assault game3, extracted/horizon_dlc).

Water maps: vanilla R and G are a tight function of water depth (medians per depth band over the whole map, fitted here at
start-up from the vanilla texture + global_heightfield.rawc). Inside the cell each pixel blends from vanilla to that function
by how far the island rises above the old seabed, so the cell edges stay vanilla. Bases: live copies (patch_win64/game6 for
water_mod.ddsc, the DLC/patch6 .rawc maps, which differ from game0/game1's).
"""
import json
import math
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import horizon_fit  # noqa: E402
import native_raster  # noqa: E402  (the island horizon's rectangles, the BC4 block)
import sun_path  # noqa: E402
import terrain_gen  # noqa: E402
import worldlayout  # noqa: E402

WS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
HORIZON_BASE = os.path.join(WS, "extracted", "horizon_dlc", "textures", "landscape")
WATER_TEX_BASE = os.path.join(WS, "extracted", "watermaps_patch6", "textures", "water", "water_mod.ddsc")
RAWC_BASE = os.path.join(WS, "extracted", "watermaps_patch6", "terrain")
HEIGHTFIELD_BASE = os.path.join(WS, "extracted", "heightfield_dlc", "terrain", "global_heightfield.rawc")  # live copy:
# dlc_win64/mech_land_assault game3 (differs from game1's in 3841 nodes, rows 8-198 / cols 213-388)
HEIGHTFIELD = terrain_gen.HEIGHTFIELD
SEA = 1024.0
GRID = 8.0  # island heightmap sample spacing for the shadow ray-march (m)
BIAS = 8.0  # stored H = shadow height - BIAS, like vanilla's -8 m at high sun: without it BC4 quantisation and the
            # height range inside a 16 m pixel darken 43 % of lit island pixels at noon (measured on gen_v1e_maps)


# ---------------------------------------------------------------- island heightmap

class OutsideMaps(Exception):
    """The layer lies wholly outside the square the global maps cover (W0a): nothing to bake."""


HORIZON_REACH = 16000.0    # m: how far beyond the maps square a ray can still meet ground that shades it (W0a; vanilla layers never reach it)
RAY_CAP_NODES = 1 << 24    # grids of more nodes than this (4,096^2: 33 km at 8 m) cap their rays (see IslandGrid.cap_rays)
GRID_ROWS = 1 << 22        # grid nodes evaluated at a time (the Europe window's grid is 7,000^2 nodes)


class IslandGrid:
    """The layer's ground on an 8 m grid. x0, z0, w, d = the part of the layer's extent inside the maps square (worldlayout.maps_box: the
    vanilla world square, which is all the global maps, PDA and navmesh cover); the grid itself (gx0, gz0, gw, gd) reaches HORIZON_REACH
    further into the layer on every side where it continues beyond the maps square, so the ground outside still shades the horizon
    maps. A layer inside the maps square (every vanilla-layout layer): the grid is the extent, as it always was."""

    def __init__(self, cell_x, cell_z, seed, spike=0.0, heightmap="", hm_range="-200,800", bias=BIAS):
        self.bias = float(bias)
        self.H = terrain_gen.heightfield(cell_x, cell_z, seed, spike, heightmap, hm_range)
        ex0, ez0, ew, ed = self.H.x0, self.H.z0, self.H.w, self.H.d      # the extent: one cell, or all cells of the layer (baked together, T2)
        self.x0, self.z0, self.w, self.d = worldlayout.clip_to_maps(ex0, ez0, ew, ed)
        if self.w <= 0 or self.d <= 0:
            raise OutsideMaps("the layer's extent (x %g..%g, z %g..%g) lies outside the maps square %s" % (
                ex0, ex0 + ew, ez0, ez0 + ed, worldlayout.maps_box()))
        bx0, bz0, bx1, bz1 = worldlayout.maps_box()
        gx0 = max(ex0, bx0 - HORIZON_REACH) if ex0 < bx0 else self.x0
        gz0 = max(ez0, bz0 - HORIZON_REACH) if ez0 < bz0 else self.z0
        gx1 = min(ex0 + ew, bx1 + HORIZON_REACH) if ex0 + ew > bx1 else self.x0 + self.w
        gz1 = min(ez0 + ed, bz1 + HORIZON_REACH) if ez0 + ed > bz1 else self.z0 + self.d
        gx0 = self.x0 - math.ceil((self.x0 - gx0) / GRID) * GRID          # on the GRID lattice of x0
        gz0 = self.z0 - math.ceil((self.z0 - gz0) / GRID) * GRID
        self.gx0, self.gz0, self.gw, self.gd = gx0, gz0, gx1 - gx0, gz1 - gz0
        nx, nz = int(self.gw / GRID) + 1, int(self.gd / GRID) + 1
        self.n, self.nz = nx, nz
        # rays stop where no ground could still rise above what the pixel has (RAY_CAP): always on a bigger world / grid, so every
        # layer of the old size keeps its bytes (the cap drops only samples <= old + 0.5 m: a BC4 rounding difference at most)
        self.cap_rays = (not worldlayout.is_vanilla()) or nx * nz > RAY_CAP_NODES
        self.vanilla = getattr(self.H, "base", "seabed") == "vanilla"
        self.h = np.empty((nz, nx), np.float32)      # [z, x], samples on the grid
        # T2: samples whose ground the layer changed (|H - old ground| > 1 cm), for layers that may lower the ground (seabed
        # lowering, vanilla-land edits); None = an island that only raises (every build before T2: whole extent as always).
        self.changed = np.empty((nz, nx), bool) if self.H.lowers else None
        step = max(1, GRID_ROWS // nx)
        for j0 in range(0, nz, step):                # in row blocks: a 65 km layer's grid is 50 M nodes (its float64 meshgrids 3 GB)
            j1 = min(nz, j0 + step)
            gx, gz = np.meshgrid(self.gx0 + np.arange(nx) * GRID, self.gz0 + np.arange(j0, j1) * GRID)
            self.h[j0:j1] = self.H(gx, gz)
            if self.changed is not None:
                self.changed[j0:j1] = np.abs(self.h[j0:j1].astype(np.float64) - self.H.seabed(gx, gz)) > 0.01
        self.h_true = self.h
        if self.vanilla:      # unchanged vanilla ground is already in vanilla's maps: only the edited ground casts (new) shadows
            self.h = np.where(self.changed, self.h, -1e4).astype(np.float32)

    def sample(self, x, z):
        """Bilinear island height at world x, z (inside the grid; callers mask the rest)."""
        fx = np.clip((x - self.gx0) / GRID, 0, self.n - 1.001)
        fz = np.clip((z - self.gz0) / GRID, 0, self.nz - 1.001)
        i, j = fx.astype(np.int32), fz.astype(np.int32)
        ax, az = fx - i, fz - j
        h = self.h
        return (h[j, i] * (1 - ax) + h[j, i + 1] * ax) * (1 - az) + (h[j + 1, i] * (1 - ax) + h[j + 1, i + 1] * ax) * az


# ---------------------------------------------------------------- BC4 / BC1

def bc4_encode_block(v):
    """16 float32 values 0..255 (a 4 x 4 block) -> 8 bytes, BC4 in the 8-level mode (r0 > r1), every texel its nearest palette entry."""
    return native_raster.island_bc4(v)


def to565(c):
    r, g, b = (int(round(min(255, max(0, x)))) for x in c)
    return (r * 31 + 127) // 255 << 11 | (g * 63 + 127) // 255 << 5 | (b * 31 + 127) // 255


def from565(c):
    return np.array([((c >> 11) & 31) * 255 // 31, ((c >> 5) & 63) * 255 // 63, (c & 31) * 255 // 31], np.float32)


def bc1_encode_block(px):
    """4x4x3 float RGB -> 8 bytes (4-colour mode). Endpoints = extremes along the block's dominant axis."""
    p = px.reshape(16, 3)
    mean = p.mean(0)
    cov = (p - mean).T @ (p - mean)
    axis = np.linalg.eigh(cov)[1][:, -1] if cov.any() else np.array([1.0, 0, 0])
    t = (p - mean) @ axis
    a, b = to565(mean + axis * t.max()), to565(mean + axis * t.min())
    if a < b:
        a, b = b, a
    if a == b:
        return struct.pack("<HHI", a, b, 0)
    c0, c1 = from565(a), from565(b)
    pal = np.stack([c0, c1, (2 * c0 + c1) / 3, (c0 + 2 * c1) / 3])
    idx = np.argmin(((p[:, None, :] - pal[None]) ** 2).sum(-1), 1)
    bits = 0
    for k, ix in enumerate(idx):
        bits |= int(ix) << (2 * k)
    return struct.pack("<HHI", a, b, bits)


# ---------------------------------------------------------------- horizon maps

def horizon_digest():
    """sha1 of what the baked slices depend on besides the island grid: the sources and the vanilla base maps."""
    import hashlib
    h = hashlib.sha1()
    here = os.path.dirname(os.path.abspath(__file__))
    for f in ("terrain_gen_maps.py", "horizon_fit.py", "sun_path.py"):
        h.update(hashlib.sha1(open(os.path.join(here, f), "rb").read()).digest())
    for k in range(32):
        st = os.stat(os.path.join(HORIZON_BASE, f"horizon_{k}.ddsc"))
        h.update(repr((st.st_size, st.st_mtime_ns)).encode())
    return h.hexdigest()


def plan_dirty(isl, state, step):
    """Compare the island grid with the one the state's maps were baked from. Returns None (bake everything: no usable
    state), "same" (nothing changed) or the world box (x0, z0, x1, z1) of every sample a changed grid node can reach."""
    import json
    try:
        meta = json.load(open(os.path.join(state, "meta.json")))
        prev = np.load(os.path.join(state, "island_h.npy"))
    except (OSError, ValueError):
        return None
    if (meta.get("digest") != horizon_digest() or meta.get("step") != step or meta.get("bias", BIAS) != isl.bias or meta.get("hmax") != float(isl.h.max())
            or prev.shape != isl.h.shape or not all(os.path.exists(os.path.join(state, "horizon", f"horizon_{k}.ddsc"))
                                                    for k in range(32))):
        return None                  # hmax decides which pixels may rise (the candidate test), so a new maximum bakes all
    ch = prev != isl.h
    if not ch.any():
        return "same"
    js, is_ = np.nonzero(ch)
    # a sample reads nodes i, i + 1 (j, j + 1): x in [x0 + (imin - 1) * GRID, x0 + (imax + 1) * GRID]; + one node margin
    return (isl.gx0 + (is_.min() - 2) * GRID, isl.gz0 + (js.min() - 2) * GRID,
            isl.gx0 + (is_.max() + 3) * GRID, isl.gz0 + (js.max() + 3) * GRID)


def save_state(isl, out_root, state, step):
    import json
    import shutil
    tmp = state + ".tmp"
    if os.path.isdir(tmp):
        shutil.rmtree(tmp)
    os.makedirs(os.path.join(tmp, "horizon"))
    np.save(os.path.join(tmp, "island_h.npy"), isl.h)
    for k in range(32):
        shutil.copyfile(os.path.join(out_root, "textures", "landscape", f"horizon_{k}.ddsc"),
                        os.path.join(tmp, "horizon", f"horizon_{k}.ddsc"))
    json.dump({"digest": horizon_digest(), "step": step, "bias": isl.bias, "hmax": float(isl.h.max())}, open(os.path.join(tmp, "meta.json"), "w"))
    if os.path.isdir(state):
        shutil.rmtree(state)
    os.replace(tmp, state)


def bake_horizon(isl, out_root, slices=range(32), step=GRID, state=""):
    """The slices are baked one after the other, each on all cores (the kernel of `_horizon_rect`: well under a second a slice).
    state = a directory that keeps the island grid and the 32 maps of the previous bake: when only part of the island changed,
    just the 4x4 blocks that a ray from a changed sample can reach are baked again and every other block is the previous
    bake's bytes (identical to a full bake: all per-pixel work is the same, hmax unchanged). Needs all 32 slices."""
    os.makedirs(os.path.join(out_root, "textures", "landscape"), exist_ok=True)
    slices = list(slices)
    full = slices == list(range(32))
    plan = plan_dirty(isl, state, step) if state and full else None
    if plan == "same":
        import shutil
        for k in slices:
            shutil.copyfile(os.path.join(state, "horizon", f"horizon_{k}.ddsc"),
                            os.path.join(out_root, "textures", "landscape", f"horizon_{k}.ddsc"))
        print("horizon: island unchanged since the saved state, 32 maps copied")
        return
    dirty = (plan, os.path.join(state, "horizon")) if plan else None
    if dirty:
        print("horizon: changed island samples within x %.0f..%.0f, z %.0f..%.0f: baking only the blocks they can shade"
              % (plan[0], plan[2], plan[1], plan[3]))
    for k in slices:
        print(horizon_slice(isl, out_root, k, step, dirty))
    if state and full:
        save_state(isl, out_root, state, step)


def horizon_slice(isl, out_root, k, step=GRID, dirty=None):
    """Bake slice k of the horizon maps; returns its log line. dirty = (world box of changed island samples, directory of the
    previous bake's maps): only the blocks of the box's shadow band are recomputed (in tiles that touch the band), the rest
    is copied from there."""
    W, px_m = 2048, worldlayout.MAPS_SIZE / 2048
    c = worldlayout.MAPS_OX + (np.arange(W) + 0.5) * px_m           # (the maps square is square: one origin for X and Z)
    name = f"horizon_{k}.ddsc"
    lx, ly, lz = sun_path.light(5.5 + 13.0 * k / 31.0)
    horiz = math.hypot(lx, lz)
    ux, uz, tan_e = -lx / horiz, -lz / horiz, -ly / horiz
    base = os.path.join(HORIZON_BASE, name)
    vanilla = open(base, "rb").read()
    ctx = dict(isl=isl, c=c, W=W, ux=ux, uz=uz, tan_e=tan_e, step=step, base=base, vanilla=vanilla, k=k,
               hmax=float(isl.h.max()), row=W // 4 * 8, cap=getattr(isl, "cap_rays", False))
    if dirty is None:
        raw = bytearray(vanilla)
        px, mx, nb = _horizon_rect(ctx, raw, 0, W, 0, W, None)
        tiles = 1
    else:
        # R is hit by the ray of pixel P iff P + s u is in R for some s >= 0: P lies in the band across(P) in R's across range
        # and along(P) <= R's along max (any distance back: pixels outside the cell enter it at s0 > 0)
        (rx0, rz0, rx1, rz1), prev = dirty
        corners = [(rx0, rz0), (rx1, rz0), (rx0, rz1), (rx1, rz1)]
        al = [p * ux + q * uz for p, q in corners]
        ac = [-p * uz + q * ux for p, q in corners]
        band = (max(al) + px_m, min(ac) - px_m, max(ac) + px_m)
        raw = bytearray(open(os.path.join(prev, name), "rb").read())
        px, mx, nb, tiles = 0, 0.0, 0, 0
        T = 128
        for j0 in range(0, W, T):
            for i0 in range(0, W, T):
                xs = (c[i0] - px_m, c[i0 + T - 1] + px_m)
                zs = (c[j0] - px_m, c[j0 + T - 1] + px_m)
                cs = [(x, z) for x in xs for z in zs]
                bs = [-x * uz + z * ux for x, z in cs]
                if min(x * ux + z * uz for x, z in cs) > band[0] or max(bs) < band[1] or min(bs) > band[2]:
                    continue
                p_, m_, n_ = _horizon_rect(ctx, raw, j0, j0 + T, i0, i0 + T, band)
                px, mx, nb, tiles = px + p_, max(mx, m_), nb + n_, tiles + 1
    os.makedirs(os.path.join(out_root, "textures", "landscape"), exist_ok=True)
    open(os.path.join(out_root, "textures", "landscape", name), "wb").write(raw)
    e = math.degrees(math.atan(tan_e))
    return f"horizon_{k}: sun {e:5.1f} deg, {px} px raised (max +{mx:.0f} m), {nb} blocks" + (
        "" if dirty is None else f" ({tiles} tiles of 128 px near the changed samples)")


def _horizon_rect(ctx, raw, j0, j1, i0, i1, band):
    """Bake the pixel rectangle rows j0..j1, columns i0..i1 (multiples of 4) of one slice into `raw`. band = None (all pixels,
    blocks written only where something rises) or (along max, across min, across max): the blocks with a pixel in the band are
    reset to the vanilla bytes first and the pixels outside them are not computed. Returns (px raised, max rise, blocks).

    Per pixel: the ray toward the sun is cut to the island grid's box (slab method, s >= 0); a pixel is a candidate when the
    grid's highest node could still rise over the vanilla value by more than 0.5 (`hmax` - s0 tan e - bias > old + 0.5); a
    candidate's ray is marched in `step` m from s0 to s1 (with ctx["cap"]: no further than where even hmax cannot exceed old + 0.5),
    the best of IslandGrid.sample(p + s u) - s tan e - bias is kept, and new = max(old, best) as float32. Blocks holding a pixel that
    rose by more than 0.5 are encoded again (bc4_encode_block of new / 4096 * 255). The kernel: crates/raster island_horizon.rs."""
    old = horizon_fit.read_bc4(ctx["base"], (j0 // 4, j1 // 4, i0 // 4, i1 // 4)).astype(np.float32) if band else horizon_fit.read_bc4(ctx["base"]).astype(np.float32)
    return native_raster.island_horizon(ctx["isl"], ctx, raw, old, j0, j1, i0, i1, band)


# ---------------------------------------------------------------- water maps

def bc1_decode(d):
    w, h = struct.unpack_from("<HH", d, 0xC)
    b = np.frombuffer(d, np.uint8, offset=0x80, count=w * h // 2).reshape(h // 4, w // 4, 8)
    c0 = b[..., 0].astype(np.uint32) | b[..., 1].astype(np.uint32) << 8
    c1 = b[..., 2].astype(np.uint32) | b[..., 3].astype(np.uint32) << 8
    rgb = lambda c: np.stack([((c >> 11) & 31) * 255 // 31, ((c >> 5) & 63) * 255 // 63, (c & 31) * 255 // 31], -1).astype(np.float32)
    p0, p1 = rgb(c0), rgb(c1)
    four = (c0 > c1)[..., None]
    pal = np.stack([p0, p1, np.where(four, (2 * p0 + p1) / 3, (p0 + p1) / 2), np.where(four, (p0 + 2 * p1) / 3, 0)], -2)
    bits = b[..., 4].astype(np.uint32) | b[..., 5].astype(np.uint32) << 8 | b[..., 6].astype(np.uint32) << 16 | b[..., 7].astype(np.uint32) << 24
    idx = np.stack([(bits >> (2 * k)) & 3 for k in range(16)], -1).astype(np.int64)
    px = np.take_along_axis(pal, idx[..., None].repeat(3, -1), -2)
    return px.reshape(h // 4, w // 4, 4, 4, 3).transpose(0, 2, 1, 3, 4).reshape(h, w, 3)


def depth_table(img):
    """Median R and G of vanilla water per depth band (depth from the global heightfield at 32 m)."""
    hf = np.fromfile(HEIGHTFIELD, np.float32).reshape(512, 512)
    hf32 = np.repeat(np.repeat(hf, 2, 0), 2, 1)
    depth = SEA - hf32
    edges = np.concatenate([[-1e9, 0], np.geomspace(1, 2000, 40), [1e9]])
    mids, R, G = [], [], []
    for a, b in zip(edges, edges[1:]):
        m = (depth >= a) & (depth < b)
        if m.sum() < 30:
            continue
        mids.append(min(max((a + b) / 2, -10), 3000) if a > -1e8 else -10)
        R.append(np.median(img[..., 0][m]))
        G.append(np.median(img[..., 1][m]))
    return np.array(mids), np.array(R), np.array(G)


def area_weights(areas, w, h):
    """Per water_mod pixel (row 0 = south, 32 m): [(weight 0..1, waves or None, swell or None)] of each wave area, in list order
    (a later area wins where they overlap). An area = {"name", "poly": [[x, z], ...] world, "waves", "swell" (0..1 of the map's
    255), "blend": m (linear from the border inwards; 0 = hard)}."""
    import numpy as np
    res = worldlayout.MAPS_SIZE / w
    out = []
    for a in areas:
        poly = np.asarray(a["poly"], np.float64)
        x0, z0 = poly.min(0)
        x1, z1 = poly.max(0)
        i0, i1 = max(0, int((x0 - worldlayout.MAPS_OX) // res)), min(w, int((x1 - worldlayout.MAPS_OX) // res) + 1)
        j0, j1 = max(0, int((z0 - worldlayout.MAPS_OZ) // res)), min(h, int((z1 - worldlayout.MAPS_OZ) // res) + 1)
        if i1 <= i0 or j1 <= j0:                                   # W0a: an area wholly outside the maps square
            out.append((np.zeros((h, w)), a.get("waves"), a.get("swell")))
            continue
        X, Z = np.meshgrid(worldlayout.MAPS_OX + (np.arange(i0, i1) + 0.5) * res, worldlayout.MAPS_OZ + (np.arange(j0, j1) + 0.5) * res)
        inside = np.zeros(X.shape, bool)
        dist = np.full(X.shape, np.inf)
        for (ax, az), (bx, bz) in zip(poly, np.roll(poly, -1, 0)):
            cross = ((az > Z) != (bz > Z)) & (X < (bx - ax) * (Z - az) / np.where(bz != az, bz - az, 1e-12) + ax)
            inside ^= cross
            dx, dz = bx - ax, bz - az
            t = np.clip(((X - ax) * dx + (Z - az) * dz) / max(dx * dx + dz * dz, 1e-12), 0, 1)
            dist = np.minimum(dist, np.hypot(X - ax - t * dx, Z - az - t * dz))
        b = float(a.get("blend", 0.0))
        wt = np.where(inside, np.clip(dist / b, 0, 1) if b > 0 else 1.0, 0.0)
        full = np.zeros((h, w))
        full[j0:j1, i0:i1] = wt
        out.append((full, a.get("waves"), a.get("swell")))
    return out


def bake_water(isl, out_root, areas=()):
    """Water look + CPU maps over the extent. A vanilla-land edit (isl.vanilla) re-encodes only the blocks / pixels / cull cells
    its changed ground reaches and writes nothing when the change does not reach the water at all. areas (T3 wave areas,
    area_weights): R (WaveWorks scale) / G (shore swell) set to the area's waves / swell * 255 inside, blended over its border;
    they may lie anywhere on the map, and only the blocks they touch are re-encoded besides the extent's."""
    if areas:
        return bake_water_areas(isl, out_root, areas)
    d = bytearray(open(WATER_TEX_BASE, "rb").read())
    w, h = struct.unpack_from("<HH", d, 0xC)
    img = bc1_decode(bytes(d))                                           # mip 0, row 0 = Z -16384 (south-up)
    mids, R, G = depth_table(img)
    # Extent pixels at 32 m (mip 0): island vs old seabed
    res = worldlayout.MAPS_SIZE / w
    i0, j0 = int((isl.x0 - worldlayout.MAPS_OX) / res), int((isl.z0 - worldlayout.MAPS_OZ) / res)
    nx, nz = int(isl.w / res), int(isl.d / res)
    cx = isl.x0 + (np.arange(nx) + 0.5) * res
    cz = isl.z0 + (np.arange(nz) + 0.5) * res
    XX, ZZ = np.meshgrid(cx, cz)
    hi = isl.H(XX, ZZ)
    bed = isl.H.seabed(XX, ZZ)
    depth = SEA - hi
    tabR, tabG = np.interp(depth, mids, R), np.interp(depth, mids, G)
    rise = hi - bed
    alpha = terrain_gen.smoothstep(0, 30, np.abs(rise) if isl.H.lowers else rise)    # 0 where the island didn't change the seabed
    cell = img[j0:j0 + nz, i0:i0 + nx].copy()
    cell[..., 0] = cell[..., 0] * (1 - alpha) + tabR * alpha
    cell[..., 1] = cell[..., 1] * (1 - alpha) + tabG * alpha
    only = alpha > 0 if isl.vanilla else None                           # pixels a vanilla-land edit may rewrite
    print(f"water: depth table {len(mids)} bands (land R {R[0]:.0f} G {G[0]:.0f}); " +
          (f"cell {nx}x{nz} px" if (nx, nz) == (128, 128) else f"extent {nx}x{nz} px") +
          f", {int((alpha > 0.01).sum())} px changed, land {int((hi > SEA).sum())} px")
    if only is not None and not only.any():
        print("water: the edit does not change any water pixel, maps not written")
        return

    # water_mod.ddsc: all mips in one stream after 0x80; re-encode the extent's blocks at mips 0..5 (cell >= 1 block)
    off, mw, level, cur = 0x80, w, 0, cell
    while mw >= 4:
        size = mw * mw // 2
        if level <= 5:
            bi0, bj0, nbx, nbz = (i0 >> level) // 4, (j0 >> level) // 4, (nx >> level) // 4, (nz >> level) // 4
            row = mw // 4 * 8
            if only is not None:                                         # blocks whose mip-0 footprint holds a changed pixel
                f = 4 << level
                ob = only.reshape(nz // f, f, nx // f, f).any((1, 3))
            for bj in range(nbz):
                for bi in range(nbx):
                    if only is not None and not ob[bj, bi]:
                        continue
                    o = off + (bj0 + bj) * row + (bi0 + bi) * 8
                    d[o:o + 8] = bc1_encode_block(cur[bj * 4:bj * 4 + 4, bi * 4:bi * 4 + 4])
            cur = cur.reshape(cur.shape[0] // 2, 2, cur.shape[1] // 2, 2, 3).mean((1, 3)) if min(cur.shape[:2]) >= 8 else cur
        off += size
        mw //= 2
        level += 1
    assert off <= len(d)
    os.makedirs(os.path.join(out_root, "textures", "water"), exist_ok=True)
    open(os.path.join(out_root, "textures", "water", "water_mod.ddsc"), "wb").write(d)

    # .rawc copies: 1024^2 u8, north-up (row 0 = Z +16384) = the texture's R / G flipped
    os.makedirs(os.path.join(out_root, "terrain"), exist_ok=True)
    for name, ch in (("water_nvwaveworks_mod.rawc", 0), ("water_gerstner_mod.rawc", 1)):
        m = np.frombuffer(open(os.path.join(RAWC_BASE, name), "rb").read(), np.uint8).reshape(1024, 1024).copy()
        rows = 1023 - (j0 + np.arange(nz))
        val = np.clip(np.round(cell[..., ch]), 0, 255).astype(np.uint8)
        if only is not None:
            val = np.where(only, val, m[rows[:, None], i0 + np.arange(nx)[None, :]])
        m[rows[:, None], i0 + np.arange(nx)[None, :]] = val
        open(os.path.join(out_root, "terrain", name), "wb").write(m.tobytes())
    # cull mask: 512^2 bits (64 m), north-up, MSB first, 1 = water; 0 where the whole 64 m cell is above sea
    cm = np.unpackbits(np.frombuffer(open(os.path.join(RAWC_BASE, "nv_water_cull_mask.rawc"), "rb").read(), np.uint8)).reshape(512, 512)
    nx64, nz64 = nx // 2, nz // 2
    lo = hi.reshape(nz64, 2, nx64, 2).min((1, 3))
    o64 = only.reshape(nz64, 2, nx64, 2).any((1, 3)) if only is not None else None
    c64i, c64j = i0 // 2, j0 // 2
    for jj in range(nz64):
        for ii in range(nx64):
            if o64 is not None and not o64[jj, ii]:
                continue
            cm[511 - (c64j + jj), c64i + ii] = 0 if lo[jj, ii] > SEA + 2 else 1
    open(os.path.join(out_root, "terrain", "nv_water_cull_mask.rawc"), "wb").write(np.packbits(cm.reshape(-1)).tobytes())
    print(f"water: cull mask {int((lo > SEA + 2).sum())} land cells of 64 m")


def bake_water_areas(isl, out_root, areas):
    """bake_water with wave areas: the same extent blend, then the areas on the whole map, one block mask for every mip."""
    d = bytearray(open(WATER_TEX_BASE, "rb").read())
    w, h = struct.unpack_from("<HH", d, 0xC)
    img = bc1_decode(bytes(d))
    mids, R, G = depth_table(img)
    res = worldlayout.MAPS_SIZE / w
    i0, j0 = int((isl.x0 - worldlayout.MAPS_OX) / res), int((isl.z0 - worldlayout.MAPS_OZ) / res)
    nx, nz = int(isl.w / res), int(isl.d / res)
    XX, ZZ = np.meshgrid(isl.x0 + (np.arange(nx) + 0.5) * res, isl.z0 + (np.arange(nz) + 0.5) * res)
    hi = isl.H(XX, ZZ)
    rise = hi - isl.H.seabed(XX, ZZ)
    alpha = terrain_gen.smoothstep(0, 30, np.abs(rise) if isl.H.lowers else rise)
    new = img.copy()
    cell = new[j0:j0 + nz, i0:i0 + nx]
    cell[..., 0] = cell[..., 0] * (1 - alpha) + np.interp(SEA - hi, mids, R) * alpha
    cell[..., 1] = cell[..., 1] * (1 - alpha) + np.interp(SEA - hi, mids, G) * alpha
    mask = np.zeros((h, w), bool)
    mask[j0:j0 + nz, i0:i0 + nx] = (alpha > 0) if isl.vanilla else True
    for wt, waves, swell in area_weights(areas, w, h):
        for ch, v in ((0, waves), (1, swell)):
            if v is not None:
                new[..., ch] = new[..., ch] * (1 - wt) + 255.0 * float(v) * wt
        mask |= wt > 0
    print(f"water: {len(areas)} wave areas, {int(mask.sum())} px rewritten (extent {nx}x{nz} px, {int((alpha > 0.01).sum())} px "
          f"changed by the ground)")
    off, mw, level, cur, m = 0x80, w, 0, new, mask
    while mw >= 4:
        size = mw * mw // 2
        if level <= 5:
            row = mw // 4 * 8
            mb = m.reshape(mw // 4, 4, mw // 4, 4).any((1, 3))
            for bj, bi in zip(*np.nonzero(mb)):
                o = off + bj * row + bi * 8
                d[o:o + 8] = bc1_encode_block(cur[bj * 4:bj * 4 + 4, bi * 4:bi * 4 + 4])
            cur = cur.reshape(mw // 2, 2, mw // 2, 2, 3).mean((1, 3))
            m = m.reshape(mw // 2, 2, mw // 2, 2).any((1, 3))
        off += size
        mw //= 2
        level += 1
    os.makedirs(os.path.join(out_root, "textures", "water"), exist_ok=True)
    open(os.path.join(out_root, "textures", "water", "water_mod.ddsc"), "wb").write(d)
    os.makedirs(os.path.join(out_root, "terrain"), exist_ok=True)
    for name, ch in (("water_nvwaveworks_mod.rawc", 0), ("water_gerstner_mod.rawc", 1)):
        r = np.frombuffer(open(os.path.join(RAWC_BASE, name), "rb").read(), np.uint8).reshape(1024, 1024).copy()
        val = np.clip(np.round(new[..., ch]), 0, 255).astype(np.uint8)[::-1]                 # north-up
        r = np.where(mask[::-1], val, r)
        open(os.path.join(out_root, "terrain", name), "wb").write(r.tobytes())
    cm = np.unpackbits(np.frombuffer(open(os.path.join(RAWC_BASE, "nv_water_cull_mask.rawc"), "rb").read(), np.uint8)).reshape(512, 512)
    nx64, nz64 = nx // 2, nz // 2
    lo = hi.reshape(nz64, 2, nx64, 2).min((1, 3))
    m64 = mask[j0:j0 + nz, i0:i0 + nx].reshape(nz64, 2, nx64, 2).any((1, 3))
    ground = (alpha > 0).reshape(nz64, 2, nx64, 2).any((1, 3)) if isl.vanilla else np.ones_like(m64)
    for jj, ii in zip(*np.nonzero(m64 & ground)):
        cm[511 - (j0 // 2 + jj), i0 // 2 + ii] = 0 if lo[jj, ii] > SEA + 2 else 1
    open(os.path.join(out_root, "terrain", "nv_water_cull_mask.rawc"), "wb").write(np.packbits(cm.reshape(-1)).tobytes())
    print(f"water: cull mask {int((lo > SEA + 2).sum())} land cells of 64 m")


def bake_heightfield(isl, out_root):
    """terrain/global_heightfield.rawc: 512² f32 world Y, row = Z (south first), node (i, j) at world (i·64 − 16384, j·64 − 16384),
    sampled bilinearly by FUN_14034bf90 (boat CheckIfOnLand, AI GetMaximumTerrainHeight, spawns). Nodes inside the cell get
    max(vanilla, highest island ground within ±32 m), so the coarse grid never undercuts the land between nodes."""
    base = np.fromfile(HEIGHTFIELD_BASE, "<f4").reshape(512, 512).copy()
    c0, r0 = int((isl.x0 - worldlayout.MAPS_OX) // 64), int((isl.z0 - worldlayout.MAPS_OZ) // 64)
    k = int(64 // GRID)                                         # grid samples per node
    h = isl.h_true
    oi, oj = int(round((isl.x0 - isl.gx0) / GRID)), int(round((isl.z0 - isl.gz0) / GRID))     # the maps square's corner in the grid
    changed = 0
    for j in range(int(isl.d) // 64 + 1):
        for i in range(int(isl.w) // 64 + 1):
            r, c = r0 + j, c0 + i
            if not (0 <= r < 512 and 0 <= c < 512):
                continue
            sl = (slice(max(0, oj + j * k - k // 2), oj + j * k + k // 2 + 1), slice(max(0, oi + i * k - k // 2), oi + i * k + k // 2 + 1))
            win = h[sl]
            if isl.changed is not None:          # lowering allowed: a node the layer changed = its highest new ground
                if not isl.changed[sl].any():
                    continue
                v = float(win.max())
                changed += abs(v - base[r, c]) > 0.01
                base[r, c] = v
                continue
            v = max(float(base[r, c]), float(win.max()))
            changed += v > base[r, c] + 0.01
            base[r, c] = v
    if isl.vanilla and not changed:
        print("global_heightfield.rawc: no node changed, not written")
        return
    os.makedirs(os.path.join(out_root, "terrain"), exist_ok=True)
    base.astype("<f4").tofile(os.path.join(out_root, "terrain", "global_heightfield.rawc"))
    print(f"global_heightfield.rawc: {changed} nodes " + ("changed" if isl.changed is not None else "raised"))


def main(argv):
    import terrain_gen_maps_world as world        # B2a: a maps square that is not vanilla's is a generated world: no vanilla base, its own bake
    if world.is_world() or "--whole-world" in argv:      # (--whole-world: the maps square = the whole world although the extents say vanilla's, see there)
        world.bake(argv)
        return
    opts = {"--seed": "1", "--only": "", "--spike": "0", "--heightmap": "", "--hm-range": "-200,800", "--jobs": "1", "--state": "", "--areas": "",
            "--bias": str(BIAS)}
    no_horizon = "--no-horizon" in argv
    argv = [a for a in argv if a != "--no-horizon"]
    pos, it = [], iter(argv)
    for a in it:
        if a in opts:
            opts[a] = next(it)
        else:
            pos.append(a)
    out_root, cx, cz = pos[0], int(pos[1]), int(pos[2])
    try:
        isl = IslandGrid(cx, cz, int(opts["--seed"]), float(opts["--spike"]), opts["--heightmap"], opts["--hm-range"], float(opts["--bias"]))
    except OutsideMaps as e:
        print("maps: %s: no horizon, water or heightfield map baked" % e)
        return
    if opts["--only"] in ("", "water"):
        bake_water(isl, out_root, json.load(open(opts["--areas"])) if opts["--areas"] else ())
    if opts["--only"] in ("", "heightfield"):
        bake_heightfield(isl, out_root)
    if opts["--only"] in ("", "horizon") and not no_horizon:
        bake_horizon(isl, out_root, state=opts["--state"])


if __name__ == "__main__":
    main(sys.argv[1:])
