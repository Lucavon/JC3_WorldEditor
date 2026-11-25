"""PDA / world map for a generated island (terrain_gen.py): paints the island into the map textures.

Usage: python tools/re/terrain_gen_pda.py <out_root> <cell_x12> <cell_z12> [--seed N] [--heightmap FILE [--hm-range LO,HI]]
           [--levels world,1,2,3] [--curves KIND:CURVE.json[,KIND:CURVE.json...] | @FILE] [--style FILE]

--curves draws roads and rail track (r6_track.py curve files: closed Catmull-Rom loops of [x, y, z] points; KIND = road |
rail) on top, in vanilla's style (measured on zoom tiles round X 1100..1450, Z -6836..-5900): light-blue lines a constant
few pixels wide at every level (anti-aliased), rail darker with cross ties every ~15 px on zoom3 only.

--style FILE (JSON, all keys optional, absent = the fitted vanilla style below): land [r, g, b] (base colour of lit flat land),
hillshade (factor on the relief term, 1), light_elevation (deg, 5), sea_shallow / sea_deep [r, g, b], road / rail [r, g, b].
--levels: which pyramid levels to paint (world = 1024², 1 / 2 / 3 = the zoom tiles); a level left out stays vanilla.

Writes under out_root (copy into ..\\dropzone, restart): textures/ui/world_map.ddsc (1024², 32 m/px) and the zoom pyramid
textures/ui/zoomN/<i>.ddsc (zoom1 4×4, zoom2 8×8, zoom3 16×16 tiles of 512² = 16, 8, 4 m/px), only the tiles the cell touches.
All AVTX BC3 (DXGI 77), one mip, data at 0x80, **row 0 = Z −16384 (south), column 0 = X −16384**, tile i = row·n + col (the same
orientation as global_heightfield.rawc: agreement of the land mask 0.98 world map, 0.998 zoom mosaics).

Style fitted on vanilla (zoom2 tile 43 = cell 3,5 against its LOD 9 terrain, docs/world-data.md "PDA map"):
  land (h >= 0): alpha 255, rgb = (24.8, 35.5, 47.4) + (16.7, 20.0, 23.3) · (n · L), L = light from −Z at 5° elevation
                 (hillshade correlation 0.57; ~7 % of vanilla land pixels are brighter overlays: roads, contours, icons)
  water:         rgb teal (41, 189, 181) deep → (47, 193, 189) shallow; alpha = DEPTH_ALPHA(depth): 0 below ~150 m,
                 ramping to ~250 at the shore (the shallow rim)
Each pixel blends from vanilla to that by how far the island rises above the old seabed (30 m smoothstep), so the cell edges
and untouched sea stay vanilla. Labels and icons are not drawn; roads/rails only with --curves.

A bigger PDA square (B2b; P = worldlayout.PDA_SIZE, project.json world.pda_size, the DLL's [world_size] pda_size; absent = 32,768 = all of the
above, untouched): the pyramid covers [-P/2, P/2]² centred on world 0 whatever the world's origin: world map at P / 1024 m/px, zoom1 / 2 / 3 at
P / 2048, / 4096, / 8192 (Europe: P 81,920 = 80, 40, 20, 10 m/px); same files, tile counts and format. Row 0 = Z -P/2, column 0 = X -P/2 (north
is -Z, so row 0 is the top of the map: the "south" above is an old label). Vanilla's pictures are at the wrong scale there, so nothing blends
into them: every pixel comes from the height, averaged over --supersample N x N points (default up to 4, at most one point per 2 m), and what
lies outside the layer is open sea (teal, alpha 0: the PDA's background shows, as on vanilla's deep sea).
--background on: every tile of the pyramid is written; off: only the blocks of the tiles the layer touches, over vanilla's bytes (the
merger then takes those blocks and keeps a bigger layer's for the rest); auto (default): on if the layer covers at least half the world.
--water FILE: JSON {"boxes": [{"center": [x, surface_y, z], "size": [sx, sz]}, ...]}: water boxes (lakes above the sea) drawn as water where
the ground lies below their surface. --jobs N: tiles on N processes (same bytes), reading through the heightmap's memory map, 310-470 MB of commit
each (measured). The whole Europe pyramid: 337 files, 87 MB, 50 s on 4 jobs, 100 s on 2.
"""
import json
import math
import os
import struct
import sys

if len(os.environ.get("JC3_WORLD", "").split(",")) == 7:       # a bigger PDA square: one process per tile, so one BLAS thread each (measured: 310 MB
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")         # of commit per process instead of 790); the vanilla path keeps what it has always run on
import numpy as np  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import avtx  # noqa: E402
import terrain_gen  # noqa: E402
import worldlayout  # noqa: E402

WS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
BASE = os.path.join(WS, "extracted", "map_all", "textures", "ui")          # zoomN/<i>.ddsc (archives_win64/game5)
WORLD_BASE = os.path.join(WS, "extracted", "map", "textures", "ui", "world_map.ddsc")
WORLD = 32768.0
LEVELS = {"world": (1, 1024), "1": (4, 512), "2": (8, 512), "3": (16, 512)}   # tiles per side, tile size (px)
LAND = np.array([24.8, 35.5, 47.4]), np.array([16.7, 20.0, 23.3])  # slope = regression slope / r (0.574): variance-matched,
# the plain regression (9.6, 11.5, 13.4) flattens the relief
LIGHT = np.array([0.0, np.sin(np.radians(5)), -np.cos(np.radians(5))])
TEAL_DEEP, TEAL_SHALLOW = np.array([41.0, 189.0, 181.0]), np.array([47.0, 193.0, 189.0])
DEPTH_ALPHA = ([-160, -100, -70, -52, -40, -25, -15, -11.5, -8.5, -4, -2.5, -1.5, -0.5, 0],   # height above sea (m)
               [0, 10, 30, 51, 75, 95, 155, 191, 207, 225, 235, 241, 249, 255])               # vanilla median alpha


_STYLE0 = (LAND, LIGHT, TEAL_DEEP, TEAL_SHALLOW)


def apply_style(style):
    """Reset the look constants to the fitted vanilla style, then apply a style dict (see the module docstring)."""
    global LAND, LIGHT, TEAL_DEEP, TEAL_SHALLOW
    style = style or {}
    LAND, LIGHT, TEAL_DEEP, TEAL_SHALLOW = _STYLE0
    if "land" in style or "hillshade" in style:
        LAND = (np.array(style["land"], float) if "land" in style else LAND[0],
                LAND[1] * float(style.get("hillshade", 1.0)))
    if "light_elevation" in style:
        e = np.radians(float(style["light_elevation"]))
        LIGHT = np.array([0.0, np.sin(e), -np.cos(e)])
    if "sea_deep" in style:
        TEAL_DEEP = np.array(style["sea_deep"], float)
    if "sea_shallow" in style:
        TEAL_SHALLOW = np.array(style["sea_shallow"], float)
    for k in ("road", "rail"):
        LINE_RGB[k] = np.array(style[k], float) if k in style else _LINE0[k]


# ---------------------------------------------------------------- BC3

def bc3_decode(d, off=0x80):
    w, h = struct.unpack_from("<HH", d, 0xC)
    b = np.frombuffer(d, np.uint8, offset=off, count=w * h).reshape(h // 4, w // 4, 16)
    a0, a1 = b[..., 0].astype(np.float32), b[..., 1].astype(np.float32)
    bits = np.zeros(b.shape[:2], np.uint64)
    for i in range(6):
        bits |= b[..., 2 + i].astype(np.uint64) << np.uint64(8 * i)
    ai = np.stack([(bits >> np.uint64(3 * k)) & np.uint64(7) for k in range(16)], -1).astype(np.int64)
    k = np.arange(8, dtype=np.float32)
    p8 = ((8 - k) * a0[..., None] + (k - 1) * a1[..., None]) / 7
    p6 = ((6 - k) * a0[..., None] + (k - 1) * a1[..., None]) / 5
    p6[..., 6], p6[..., 7] = 0, 255
    pal = np.where((a0 > a1)[..., None], p8, p6)
    pal[..., 0], pal[..., 1] = a0, a1
    A = np.take_along_axis(pal, ai, -1)
    c = b[..., 8:16]
    c0 = c[..., 0].astype(np.uint32) | c[..., 1].astype(np.uint32) << 8
    c1 = c[..., 2].astype(np.uint32) | c[..., 3].astype(np.uint32) << 8
    rgb = lambda v: np.stack([((v >> 11) & 31) * 255 / 31, ((v >> 5) & 63) * 255 / 63, (v & 31) * 255 / 31], -1).astype(np.float32)
    p0, p1 = rgb(c0), rgb(c1)
    cp = np.stack([p0, p1, (2 * p0 + p1) / 3, (p0 + 2 * p1) / 3], -2)          # BC3 colour blocks are always 4-colour
    cb = c[..., 4].astype(np.uint32) | c[..., 5].astype(np.uint32) << 8 | c[..., 6].astype(np.uint32) << 16 | c[..., 7].astype(np.uint32) << 24
    ci = np.stack([(cb >> (2 * k)) & 3 for k in range(16)], -1).astype(np.int64)
    C = np.take_along_axis(cp, ci[..., None].repeat(3, -1), -2)
    px = np.concatenate([C, A[..., None]], -1)
    return px.reshape(h // 4, w // 4, 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(h, w, 4)


def to565(c):
    c = np.clip(np.round(c), 0, 255).astype(np.int64)
    return ((c[..., 0] * 31 + 127) // 255) << 11 | ((c[..., 1] * 63 + 127) // 255) << 5 | (c[..., 2] * 31 + 127) // 255


def from565(v):
    return np.stack([((v >> 11) & 31) * 255 / 31, ((v >> 5) & 63) * 255 / 63, (v & 31) * 255 / 31], -1)


def bc3_encode_blocks(px):
    """px: (N, 16, 4) float RGBA -> (N, 16) uint8 BC3 blocks. Colour endpoints = extremes along the luminance axis
    (c0 >= c1 for 4-colour order), alpha = 8-value mode (a0 > a1)."""
    n = len(px)
    out = np.zeros((n, 16), np.uint8)
    a = np.clip(np.round(px[..., 3]), 0, 255)
    a0, a1 = a.max(1), a.min(1)
    k = np.arange(8)
    pal = ((8 - k)[None] * a0[:, None] + (k - 1)[None] * a1[:, None] + 3) // 7
    pal[:, 0], pal[:, 1] = a0, a1
    ai = np.abs(a[:, :, None] - pal[:, None, :]).argmin(2).astype(np.uint64)
    ai[a0 == a1] = 0
    bits = np.zeros(n, np.uint64)
    for t in range(16):
        bits |= ai[:, t] << np.uint64(3 * t)
    out[:, 0], out[:, 1] = a0, a1
    for i in range(6):
        out[:, 2 + i] = (bits >> np.uint64(8 * i)) & np.uint64(255)
    rgb = px[..., :3]
    lum = rgb @ np.array([0.3, 0.59, 0.11])
    hi = rgb[np.arange(n), lum.argmax(1)]
    lo = rgb[np.arange(n), lum.argmin(1)]
    e0, e1 = to565(hi), to565(lo)
    swap = e0 < e1
    e0, e1 = np.where(swap, e1, e0), np.where(swap, e0, e1)
    p0, p1 = from565(e0), from565(e1)
    cp = np.stack([p0, p1, (2 * p0 + p1) / 3, (p0 + 2 * p1) / 3], 1)          # (N, 4, 3)
    ci = ((rgb[:, :, None, :] - cp[:, None, :, :]) ** 2).sum(-1).argmin(2).astype(np.uint32)
    ci[e0 == e1] = 0
    cb = np.zeros(n, np.uint32)
    for t in range(16):
        cb |= ci[:, t] << np.uint32(2 * t)
    out[:, 8], out[:, 9] = e0 & 255, e0 >> 8
    out[:, 10], out[:, 11] = e1 & 255, e1 >> 8
    for i in range(4):
        out[:, 12 + i] = (cb >> np.uint32(8 * i)) & np.uint32(255)
    return out


# ---------------------------------------------------------------- painting

def paint(H, xs, zs, spacing):
    """New RGBA (float) and blend weight at world points xs, zs (2D arrays)."""
    y = H(xs, zs)
    e = max(spacing, 4.0)
    dx = (H(xs + e, zs) - H(xs - e, zs)) / (2 * e)
    dz = (H(xs, zs + e) - H(xs, zs - e)) / (2 * e)
    n = np.stack([-dx, np.ones_like(dx), -dz], -1)
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    h = y - terrain_gen.SEA
    land = h >= 0
    rgba = np.zeros(y.shape + (4,))
    rgba[..., :3] = np.where(land[..., None], LAND[0] + LAND[1] * (n @ LIGHT)[..., None], 0)
    t = np.clip(-h / 150.0, 0, 1)[..., None]                    # 0 at the shore, 1 at 150 m deep
    rgba[..., :3] = np.where(land[..., None], rgba[..., :3], TEAL_SHALLOW * (1 - t) + TEAL_DEEP * t)
    rgba[..., 3] = np.where(land, 255.0, np.interp(h, *DEPTH_ALPHA))
    rise = y - H.seabed(xs, zs)                                   # how far the island rises above the old seabed
    w = terrain_gen.smoothstep(0, 30, np.abs(rise) if H.lowers else rise)    # (or sinks below it: seabed lowering)
    return rgba, w


# vanilla line style: colour, core half-width (px) per level; rails get ties on zoom3
LINE_RGB = {"road": np.array([134.0, 170.0, 202.0]), "rail": np.array([114.0, 149.0, 173.0])}
_LINE0 = dict(LINE_RGB)
LINE_HALF = {"world": 0.5, "1": 0.7, "2": 1.0, "3": 1.5}
TIE_EVERY, TIE_HALF, TIE_THICK = 15.0, 3.5, 1.0     # zoom3 pixels


def load_curves(spec):
    """[(kind, dense xz polyline, arclength)] from 'kind:path,kind:path' or '@FILE' of 'kind:path' lines (r6_track.expand_lists: a network
    does not fit on a command line); closed loops end on their first point, open roads don't."""
    import json
    import r6_track
    out = []
    for item in r6_track.expand_lists(filter(None, spec.split(","))):
        kind, path = item.split(":", 1)
        assert kind in LINE_RGB, kind
        d = r6_track.curve_line(json.load(open(path)), 1.0)
        out.append((kind, d, r6_track.arclen(d)))
    return out


def line_cover(curves, lev, x0, z0, mpp, shape):
    """Per-pixel coverage (0..1) and colour of the curves on a pixel grid whose (0, 0) centre is (x0, z0)."""
    cov = np.zeros(shape)
    rgb = np.zeros(shape + (3,))
    h, w = shape
    for kind, d, s in curves:
        half = LINE_HALF[lev]
        step = mpp / 3
        n = max(2, int(s[-1] / step))
        t = np.linspace(0, s[-1], n)
        px = (np.interp(t, s, d[:, 0]) - x0) / mpp
        pz = (np.interp(t, s, d[:, 1]) - z0) / mpp
        stamps = [(px, pz, half)]
        if kind == "rail" and lev == "3":                  # cross ties
            k = np.arange(0, s[-1], TIE_EVERY * mpp)
            tx, tz = np.interp(k, s, d[:, 0]), np.interp(k, s, d[:, 1])
            dx = np.interp(k + 1, s, d[:, 0]) - tx
            dz = np.interp(k + 1, s, d[:, 1]) - tz
            ln = np.hypot(dx, dz) + 1e-9
            nx, nz = -dz / ln, dx / ln
            u = np.linspace(-TIE_HALF, TIE_HALF, 15)
            stamps.append(((((tx - x0) / mpp)[:, None] + nx[:, None] * u).ravel(),
                           (((tz - z0) / mpp)[:, None] + nz[:, None] * u).ravel(), TIE_THICK))
        dist = np.full(shape, np.inf)
        for sx, sz, r in stamps:
            ok = (sx > -3) & (sx < w + 3) & (sz > -3) & (sz < h + 3)
            sx, sz = sx[ok], sz[ok]
            for oy in range(-3, 4):
                for ox in range(-3, 4):
                    ix = np.round(sx).astype(int) + ox
                    iz = np.round(sz).astype(int) + oy
                    m = (ix >= 0) & (ix < w) & (iz >= 0) & (iz < h)
                    dd = np.hypot(ix[m] - sx[m], iz[m] - sz[m]) - r
                    np.minimum.at(dist, (iz[m], ix[m]), dd)
        c = np.clip(0.5 - dist, 0, 1)                      # 1 inside, linear 1-px anti-aliased edge
        rgb = np.where((c > cov)[..., None], LINE_RGB[kind], rgb)
        cov = np.maximum(cov, c)
    return cov, rgb


def bake(H, out_root, levels, curves=()):
    # the extent (one cell, or the layer's cells), the part inside the map square (W0a: the PDA map is the old 32 km square whatever
    # the layer's world; a layer inside it keeps its extent)
    x0, z0, W, D = worldlayout.clip_to_maps(H.x0, H.z0, H.w, H.d)
    mox, moz = worldlayout.MAPS_OX, worldlayout.MAPS_OZ
    world = float(worldlayout.MAPS_SIZE)
    if W <= 0 or D <= 0:
        print("pda: the layer lies outside the map square, nothing to paint")
        return
    for lev in levels:
        n, tpx = LEVELS[lev]
        mpp = world / (n * tpx)                                  # metres per pixel
        tsize = tpx * mpp                                        # metres per tile
        c0, c1 = int((x0 - mox) // tsize), int((x0 + W - mox - 1) // tsize)
        r0, r1 = int((z0 - moz) // tsize), int((z0 + D - moz - 1) // tsize)
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                src = WORLD_BASE if lev == "world" else os.path.join(BASE, f"zoom{lev}", f"{r * n + c}.ddsc")
                d = open(src, "rb").read()
                assert d[:4] == b"AVTX" and d[8] == 77 and struct.unpack_from("<HH", d, 0xC) == (tpx, tpx), src
                old = bc3_decode(d)
                # pixel centres of the part of this tile inside the cell (whole 4x4 blocks)
                tx0, tz0 = mox + c * tsize, moz + r * tsize
                pc0 = max(0, int((x0 - tx0) // mpp) // 4 * 4)
                pc1 = min(tpx, -(-int((x0 + W - tx0) / mpp) // 4) * 4)
                pr0 = max(0, int((z0 - tz0) // mpp) // 4 * 4)
                pr1 = min(tpx, -(-int((z0 + D - tz0) / mpp) // 4) * 4)
                xs = tx0 + (np.arange(pc0, pc1) + 0.5) * mpp
                zs = tz0 + (np.arange(pr0, pr1) + 0.5) * mpp
                gx, gz = np.meshgrid(xs, zs)
                inside = (gx >= x0) & (gx < x0 + W) & (gz >= z0) & (gz < z0 + D)
                rgba, w = paint(H, gx, gz, mpp)
                w = np.where(inside, w, 0.0)
                region = old[pr0:pr1, pc0:pc1]
                new = region * (1 - w[..., None]) + rgba * w[..., None]
                if curves:
                    cov, lrgb = line_cover(curves, lev, xs[0], zs[0], mpp, w.shape)
                    cov = np.where(inside, cov, 0.0)
                    new[..., :3] = new[..., :3] * (1 - cov[..., None]) + lrgb * cov[..., None]
                    new[..., 3] = np.maximum(new[..., 3], 255 * cov)
                    w = np.maximum(w, cov)
                # re-encode only blocks with any weight
                bh, bw = (pr1 - pr0) // 4, (pc1 - pc0) // 4
                wb = w.reshape(bh, 4, bw, 4).max((1, 3)) > 1e-3
                if not wb.any():
                    continue
                blocks = new.reshape(bh, 4, bw, 4, 4).transpose(0, 2, 1, 3, 4).reshape(bh, bw, 16, 4)
                enc = bc3_encode_blocks(blocks[wb])
                raw = bytearray(d)
                br, bc_ = np.nonzero(wb)
                for k, (i, j) in enumerate(zip(br, bc_)):
                    o = 0x80 + (((pr0 // 4) + i) * (tpx // 4) + (pc0 // 4) + j) * 16
                    raw[o:o + 16] = enc[k].tobytes()
                rel = "world_map.ddsc" if lev == "world" else os.path.join(f"zoom{lev}", f"{r * n + c}.ddsc")
                dst = os.path.join(out_root, "textures", "ui", rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                open(dst, "wb").write(bytes(raw))
                print(f"{rel}: {int(wb.sum())} blocks re-encoded ({mpp:g} m/px)")


# ---------------------------------------------------------------- a bigger PDA square: the whole pyramid from the height (B2b)

OFF_LAYER = -200.0              # height above sea outside the layer: open sea (DEPTH_ALPHA reads alpha 0 there)
MAX_SS = 4                      # points per pixel side
SS_M = 2.0                      # no denser than this (the heightmaps' node spacing)
BAND = 256                      # pixel rows painted at a time (memory: BAND x tile width x ss² x a dozen arrays of 8 B)


def tile_header(side):
    """Vanilla's 0x80 header of a BC3 map tile (every world_map / zoomN file has exactly this, tested)."""
    return avtx.write_header({"version": 1, "dim": 4, "b7": 2, "fmt": 77, "width": side, "height": side, "depth": 1, "flags": 0, "mips": 1,
                              "inline_mips": 1, "pad": bytes(10), "elements": [(avtx.HEADER, side * side, 16, 0, 0)] + [(0, 0, 0, 0, 0)] * 7,
                              "tail": b""})


def supersample(mpp, ss=None):
    return int(ss) if ss else min(MAX_SS, max(1, math.ceil(mpp / SS_M)))


def box_mean(a, k):
    if k == 1:
        return a
    return a.reshape(a.shape[0] // k, k, a.shape[1] // k, k).mean((1, 3))


def ground_grid(H, ext, xs, zs):
    """Height above sea on the grid zs x xs (float32); OFF_LAYER outside the layer's box (H itself clamps there)."""
    x0, z0, x1, z1 = ext
    ix, iz = (xs >= x0) & (xs <= x1), (zs >= z0) & (zs <= z1)
    g = np.full((len(zs), len(xs)), OFF_LAYER, np.float32)
    if ix.any() and iz.any():
        g[np.ix_(iz, ix)] = H(*np.meshgrid(xs[ix], zs[iz])) - terrain_gen.SEA
    return g


def water_level(g, boxes, xs, zs):
    """g with water boxes applied: height above the box's surface wherever the ground lies below it."""
    h = g
    for x0, z0, x1, z1, s in boxes:
        i0, i1 = np.searchsorted(xs, (x0, x1))
        j0, j1 = np.searchsorted(zs, (z0, z1))
        if i0 < i1 and j0 < j1:
            if h is g:
                h = g.copy()
            sub = h[j0:j1, i0:i1]
            sub[g[j0:j1, i0:i1] < s] -= s
    return h


def paint_band(H, ext, boxes, x0, z0, nx, nz, mpp, ss):
    """Straight-alpha RGBA (float32, nz x nx) of a pixel block whose corner is world (x0, z0). The look is paint()'s; a pixel holds its
    points' mean height (relief from the neighbouring pixels' means) and is land by the share of its points above water."""
    xs = x0 + (np.arange(-ss, (nx + 1) * ss) + 0.5) * mpp / ss
    zs = z0 + (np.arange(-ss, (nz + 1) * ss) + 0.5) * mpp / ss
    g = ground_grid(H, ext, xs, zs)
    h = water_level(g, boxes, xs, zs)
    Y = box_mean(g, ss)
    he = box_mean(h, ss)[1:-1, 1:-1].astype(np.float64)
    f = box_mean((h >= 0).astype(np.float32), ss)[1:-1, 1:-1].astype(np.float64)
    dx = (Y[1:-1, 2:] - Y[1:-1, :-2]) / (2 * mpp)
    dz = (Y[2:, 1:-1] - Y[:-2, 1:-1]) / (2 * mpp)
    n = np.stack([-dx, np.ones_like(dx), -dz], -1).astype(np.float64)
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    land = LAND[0] + LAND[1] * (n @ LIGHT)[..., None]
    t = np.clip(-he / 150.0, 0, 1)[..., None]
    sea = TEAL_SHALLOW * (1 - t) + TEAL_DEEP * t
    a_land = 255.0 * f
    a_sea = (1 - f) * np.interp(np.minimum(he, 0.0), *DEPTH_ALPHA)
    a = a_land + a_sea
    rgba = np.empty(he.shape + (4,), np.float32)
    weight = np.divide(a_land, a, out=np.where(f > 0, 1.0, 0.0), where=a > 0)[..., None]
    rgba[..., :3] = land * weight + sea * (1 - weight)
    rgba[..., 3] = a
    return rgba


def _overlap(ext, x0, z0, side):
    return ext[0] < x0 + side and ext[2] > x0 and ext[1] < z0 + side and ext[3] > z0


def full_tile(ctx, lev, r, c):
    """Paint one file of the pyramid; returns its log line or None (nothing to write)."""
    n, tpx = LEVELS[lev]
    P, ext = ctx["P"], ctx["ext"]
    mpp = P / (n * tpx)
    side = tpx * mpp
    x0, z0 = -P / 2 + c * side, -P / 2 + r * side
    rel = "world_map.ddsc" if lev == "world" else os.path.join(f"zoom{lev}", f"{r * n + c}.ddsc")
    margin = 8 * mpp
    curves = [cv for cv in ctx["curves"] if cv[1][:, 0].min() < x0 + side + margin and cv[1][:, 0].max() > x0 - margin
              and cv[1][:, 1].min() < z0 + side + margin and cv[1][:, 1].max() > z0 - margin]
    touched = _overlap(ext, x0, z0, side)
    if not touched and not curves:
        if not ctx["background"]:
            return None
        raw = ctx["blank"].get(tpx)
        if raw is None:                         # open sea: one constant block
            px = np.zeros((1, 16, 4))
            px[..., :3] = TEAL_DEEP
            raw = ctx["blank"][tpx] = tile_header(tpx) + bc3_encode_blocks(px).tobytes() * (tpx * tpx // 16)
        how = "open sea"
    else:
        ss = supersample(mpp, ctx["ss"])
        new = np.empty((tpx, tpx, 4), np.float32)
        for b in range(0, tpx, BAND):
            new[b:b + BAND] = paint_band(ctx["H"], ext, ctx["boxes"], x0, z0 + b * mpp, tpx, min(BAND, tpx - b), mpp, ss)
        mask = None
        if not ctx["background"]:               # the pixels this layer owns: its box and its lines
            cols = x0 + (np.arange(tpx) + 0.5) * mpp
            rows = z0 + (np.arange(tpx) + 0.5) * mpp
            mask = np.outer((rows >= ext[1]) & (rows <= ext[3]), (cols >= ext[0]) & (cols <= ext[2]))
        if curves:
            cov, lrgb = line_cover(curves, lev, x0 + 0.5 * mpp, z0 + 0.5 * mpp, mpp, (tpx, tpx))
            new[..., :3] = new[..., :3] * (1 - cov[..., None]) + lrgb * cov[..., None]
            new[..., 3] = np.maximum(new[..., 3], 255 * cov)
            if mask is not None:
                mask = mask | (cov > 0)
        bn = tpx // 4
        blocks = new.reshape(bn, 4, bn, 4, 4).transpose(0, 2, 1, 3, 4).reshape(bn * bn, 16, 4).astype(np.float64)
        if mask is None:
            raw = tile_header(tpx) + bc3_encode_blocks(blocks).tobytes()
            how = "whole"
        else:
            wb = mask.reshape(bn, 4, bn, 4).any((1, 3)).ravel()
            if not wb.any():
                return None
            src = WORLD_BASE if lev == "world" else os.path.join(BASE, f"zoom{lev}", f"{r * n + c}.ddsc")
            d = bytearray(open(src, "rb").read())
            assert d[:0x80] == tile_header(tpx) and len(d) == 0x80 + tpx * tpx, src
            enc = bc3_encode_blocks(blocks[wb])
            for k, i in enumerate(np.nonzero(wb)[0]):
                o = 0x80 + int(i) * 16
                d[o:o + 16] = enc[k].tobytes()
            raw = bytes(d)
            how = f"{int(wb.sum())} blocks"
    dst = os.path.join(ctx["out_root"], "textures", "ui", rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "wb") as fh:
        fh.write(raw)
    return f"{rel}: {how} ({mpp:g} m/px)"


def full_tiles(levels):
    return [(lev, r, c) for lev in levels for r in range(LEVELS[lev][0]) for c in range(LEVELS[lev][0])]


def load_boxes(path):
    """[(x0, z0, x1, z1, surface above sea)] of the water boxes file."""
    if not path:
        return []
    with open(path, encoding="utf-8") as f:
        boxes = json.load(f)["boxes"]
    return [(b["center"][0] - b["size"][0] / 2, b["center"][2] - b["size"][1] / 2, b["center"][0] + b["size"][0] / 2,
             b["center"][2] + b["size"][1] / 2, b["center"][1] - terrain_gen.SEA) for b in boxes]


def make_ctx(H, out_root, background="auto", curves=(), boxes=(), ss=None):
    """What a full-pyramid tile needs. background: on / off / auto (on when the layer covers at least half the world)."""
    P = worldlayout.PDA_SIZE
    ext = (H.x0, H.z0, H.x0 + H.w, H.z0 + H.d)
    if max(abs(ext[0]), abs(ext[1]), abs(ext[2]), abs(ext[3])) > P / 2:
        print(f"pda: warning: the layer reaches beyond the PDA square +-{P // 2} m; that part has no map")
    if background not in ("on", "off", "auto"):
        raise ValueError("--background %r: on, off or auto" % (background,))
    bg = background == "on" or (background == "auto" and H.w * H.d * 2 >= worldlayout.SIZE ** 2)
    return {"P": P, "H": H, "ext": ext, "out_root": out_root, "background": bg, "curves": list(curves), "boxes": list(boxes), "ss": ss,
            "blank": {}}


def bake_full(ctx, levels):
    """Serial: the whole pyramid (or the layer's part of it) for worldlayout.PDA_SIZE."""
    for t in full_tiles(levels):
        line = full_tile(ctx, *t)
        if line:
            print(line)


def open_height(cx, cz, seed, heightmap, hm_range):
    """terrain_gen.heightfield for a bigger PDA square. A baked file's sidecar names the layout it was baked for and HeightmapIsland refuses any
    other string, but the PDA square and the maps extents (the string's tail) do not change a height: a file of the same size and origin stays
    good, also one baked before world.pda_size was set (the heightmap step does not re-bake for it)."""
    want = worldlayout.env()
    baked = terrain_gen.extent_spec(heightmap).get("world") if heightmap.lower().endswith(".npy") else None
    if baked is None or baked == want or baked.split(",")[:3] != want.split(",")[:3]:
        return terrain_gen.heightfield(cx, cz, seed, 0.0, heightmap, hm_range)
    worldlayout.from_env(baked)
    try:
        return terrain_gen.heightfield(cx, cz, seed, 0.0, heightmap, hm_range)
    finally:
        worldlayout.from_env(want)


_POOL_CTX = None


def _pool_init(spec, style):
    global _POOL_CTX
    H = open_height(spec["cx"], spec["cz"], spec["seed"], spec["heightmap"], spec["hm_range"])
    apply_style(style)
    _POOL_CTX = make_ctx(H, spec["out_root"], spec["background"], load_curves(spec["curves"]), load_boxes(spec["water"]), spec["ss"])


def _pool_tile(t):
    return full_tile(_POOL_CTX, *t)


def main(argv):
    opts = {"--seed": "1", "--heightmap": "", "--hm-range": "-200,800", "--levels": "world,1,2,3", "--curves": "", "--style": "",
            "--background": "auto", "--water": "", "--supersample": "0", "--jobs": "1"}
    pos, it = [], iter(argv)
    for a in it:
        if a in opts:
            opts[a] = next(it)
        else:
            pos.append(a)
    if len(pos) != 3:
        sys.exit(__doc__)
    out_root, cx, cz = pos[0], int(pos[1]), int(pos[2])
    vanilla_square = worldlayout.PDA_SIZE == worldlayout.VANILLA_PDA
    H = (terrain_gen.heightfield(cx, cz, int(opts["--seed"]), 0.0, opts["--heightmap"], opts["--hm-range"]) if vanilla_square else
         open_height(cx, cz, int(opts["--seed"]), opts["--heightmap"], opts["--hm-range"]))
    style = {}
    if opts["--style"]:
        style = json.load(open(opts["--style"]))
        apply_style(style)
    levels = opts["--levels"].split(",")
    if vanilla_square:
        bake(H, out_root, levels, load_curves(opts["--curves"]))
        return
    jobs, ss = int(opts["--jobs"]), int(opts["--supersample"]) or None
    ctx = make_ctx(H, out_root, opts["--background"], load_curves(opts["--curves"]), load_boxes(opts["--water"]), ss)
    print(f"pda: square {worldlayout.PDA_SIZE} m, background {'on' if ctx['background'] else 'off'}, {jobs} job(s)")
    if jobs <= 1:
        bake_full(ctx, levels)
        return
    spec = {"cx": cx, "cz": cz, "seed": int(opts["--seed"]), "heightmap": opts["--heightmap"], "hm_range": opts["--hm-range"],
            "out_root": out_root, "background": opts["--background"], "curves": opts["--curves"], "water": opts["--water"], "ss": ss}
    import pools                                 # OP-5: a pool that fails instead of hanging
    with pools.Pool(jobs, _pool_init, (spec, style), what="pda") as pool:
        for line in pool.imap_unordered(_pool_tile, full_tiles(levels), chunksize=2):
            if line:
                print(line, flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
