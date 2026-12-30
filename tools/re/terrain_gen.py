"""Generate terrain patches from scratch (generator v1, see docs/terrain.md "Generator").

Usage: python tools/re/terrain_gen.py <out_patches_dir> <cell_x12> <cell_z12> [--seed N] [--grid G] [--lods 9,10,11,12] [--spike M] [--no-forest] [--no-trees] [--hard-materials | --soft-all] [--sites FILE]
                                      [--heightmap FILE [--hm-range LO,HI]] [--fine-grid G [--fine-near roads|corridors] [--fine-reach M]]
                                      [--style FILE] [--cells NX,NZ] [--fade M] [--lower] [--paint FILE] [--waters FILE]
                                      [--mesh uniform|adaptive [--mesh-budget N] [--mesh-tol M]] [--directions vertical|slope] [--cliffs FILE]
       python tools/re/terrain_gen.py height <cell_x12> <cell_z12> <world_x> <world_z> [--seed N] [--heightmap ...]   (print H)

--heightmap: use an image instead of the procedural island (HeightmapIsland: 16-bit PNG / .r16 / .npy over the whole cell,
row 0 = Z max (the south end, the bottom of the editor map; NOT north: north is -Z), pixel 0..max -> LO..HI m above sea).
Earth cells have row 0 = Z min and are flipped by tools/re/earth_layer.py. Pass the same options to terrain_gen_check.py and terrain_gen_maps.py.
--fine-grid G (with --sites; G = 2 x --grid): in LOD 9 patches, the grid cells within --fine-reach m (default 8) of a road's
asphalt edge (--fine-near corridors: also every corridor's bare-ground edge) are split into 2 x 2 quads with --fine-tile 9
(default) texel tiles: smaller quads, same 1.33 m texel spacing. Finer texels (--fine-tile 17) are refused: they render black
in-game (MIN_TEXEL_SPACING; docs/terrain.md "Finer quads under roads"), so this gives no finer material edge.
--mesh adaptive (T6a; default uniform): LOD 9 patches get a quadtree mesh instead of the grid (terrain_mesh_adaptive.py): 32 / 16 /
8 / 4 m quads on 17 / 9 / 5 / 3-texel tiles (one 2 m texel lattice), split while the control mesh is more than --mesh-tol m
(default 4) off the heightmap, at most --mesh-budget quads (default 2048) per patch. LOD 10-12 keep their grid.
--directions slope (T6b): LOD 9 texels are displaced along the smoothed ground normal on slopes (slope_dirs). --cliffs FILE (T6c,
needs --mesh adaptive): cliff / overhang folds (terrain_carve.py); H becomes the column top (CliffField). --sculpt3d FILE (S3D, needs
--mesh adaptive): a layer's 3D sculpt op log (strokes.jsonl): tunnels, caves, overhangs baked into the patch mesh by the kernels
(terrain_sculpt3d.py); H becomes the solid's column top.

Writes every patch under one LOD 12 cell (1 + 4 + 16 + 64 files) with a procedural island in the middle that
fades to the vanilla seabed (global_heightfield.rawc) at the cell edge. Each patch holds only a TerrainPatch
block, built from a regular grid: G x G quads of 2 triangles, one 17x17 atlas tile per quad, one quad per
quad group and per cull bucket (the layout of open-ocean LOD 9 patches). Heights between vertices go into the
displacement atlas (vertical displacement direction), so the surface matches the heightmap at every texel.

--cells NX,NZ / --fade M / --lower (T2): a source image over NX x NZ cells from <cell>, the edge fade (default 250 m, 0 = none)
and heights below the old seabed kept. A baked .npy with an extent sidecar (terrain_sites.py bake) carries them itself
(extent_spec), and every patch of every cell of the extent is written.

--style FILE (JSON): material palette per class, tree species / density / treeline, LOD 10 material map (apply_style; docs/terrain.md
"Style"). Pass the same file to terrain_gen_check.py.

LOD 9 also gets collision (build_collision, any grid: terrain_physics.build_packfile). LOD 12 also gets the far forest
(build_forest: ForestMesh canopy grid + VegetationDataBuffer coverage texture; --no-forest leaves it out). Horizon and ocean
maps: terrain_gen_maps.py. LOD 10 / 12 also get baked trees (build_tree_layer: InstanceDataPatch per LOD 9 / LOD 11 tile,
drawn as billboards 160 m - 1.9 km / 1.9 - 15 km; --no-trees leaves them and the LOD 9 small plants out). Not written yet: small placed plants (LOD 9
files' layers). Templates (for the ADF type library and header fields) are land patches from build/clone_c.
"""
import hashlib
import json
import math
import os
import struct
import sys
import time
import traceback
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
if __name__ in ("__main__", "__mp_main__"):
    # run as a script (and in the spawned pool workers): helpers that `import terrain_gen` (terrain_paint, terrain_sites) get THIS
    # module, with its applied style and MATS, not a second unstyled copy (V1: painted fixed-look materials vanished in workers)
    sys.modules.setdefault("terrain_gen", sys.modules[__name__])
import native  # noqa: E402
import native_patch  # noqa: E402  (the Rust patch pipeline; the builders in this file make what it has not got: native_patch.unsupported)
import terrain_edit  # noqa: E402
from avadf.values import Array, Struct  # noqa: E402  (terrain_edit put tools/adf on the path)
from terrain_mesh import XZ_PACK, disp_range  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "blend"))
import proj_slots  # noqa: E402  (the engine's projection-slot lists, docs/terrain.md "Soft borders: squares")
import worldlayout  # noqa: E402  (W0a: where patch index (0, 0) lies; docs/terrain.md "World layout")
import hm_window  # noqa: E402  (W0a: memory-mapped reads of a heightmap too big for memory)
import linkcopy  # noqa: E402  (OP-5: the cache entry and the stage's patch are one file, hard-linked)
import pools  # noqa: E402  (OP-5: --jobs 0 limited by free commit and RAM, the governor between patches)
import terrain_steep  # noqa: E402  (steep ground: which grid cells the mesh must split, docs/terrain.md "Steep ground")

WS = os.path.join(os.path.dirname(__file__), "..", "..")
TEMPLATES = {12: "patch_12_01_05", 11: "patch_11_02_10", 10: "patch_10_05_20", 9: "patch_09_12_44"}
TEMPLATE_DIR = os.path.join(WS, "build", "clone_c", "terrain", "jc3", "patches")
HEIGHTFIELD = os.path.join(WS, "extracted", "terrain", "terrain", "global_heightfield.rawc")
SEA = 1024.0
CELL12 = 4096
TILE = 17            # atlas tile edge in texels (16 segments); LOD 9 GPU upload allows 3, 5, 9, 17
PITCH = TILE + 1     # tiles start on even texels with a 1-texel gutter holding the surface continued past the edge
                     # (as vanilla: starts 0, 16, 34, 50, ...): half-res colour/material texels and filtering must
                     # not mix two unrelated quads (seen in-game as grass strips along quad edges, gen_v1c)
ATLAS_W = 512

# MaterialDuplexTexture (LOD 9 only): material A in bits 4-13, weight A bits 14-16, B = 1023 (none), low nibble
# 0xd (most common in vanilla land). IDs picked from the clone source by height/slope (docs/terrain.md "Generator").
MAT = {"sea": 8, "beach": 211, "flat": 74, "mid": 160, "rock": 1009, "forest": 210, "shore": 948, "shore2": 1000, "gravel": 16,
       "yard": 160, "pad": 1009, "road": 276}
# "yard" / "pad" = building sites (--sites, tools/re/terrain_sites.py): 160 spawns grass but no trees around a building, 1009
# spawns nothing under it (tools/re/veg_sets.py). "road" = under a road corridor's strip (terrain_sites "road_half"): 276
# (Meta183 "Asphalt", template new_asphalt, audio zone pavement; the most common asphalt rule in vanilla LOD 9 duplex data).
# Vanilla bakes the road surface into the terrain material, and the player and wheels touch the terrain, not the spline
# (in-game 2026-10-20: standing heights on our road = the heightmap within 2 cm, 0.55 m under the spline in places).
# "forest" = texels under the far-forest mask (forest_cover >= 0.5): vanilla material 210 lies under the far forest in
# 46-64 % of its texels (cells 3,3 / 3,5 / 5,3) and its vegetation sets spawn trees (channel 0) in 5 of 6 variants
# (docs/terrain.md "Near vegetation"), so near trees appear where the far canopy is.
ALBEDO = {"sea": (100, 98, 86), "beach": (158, 146, 118), "flat": (98, 104, 70), "mid": (112, 108, 88),
          "rock": (122, 118, 108), "forest": (62, 74, 42),
          "shore": (140, 130, 100), "shore2": (128, 124, 96), "gravel": (124, 118, 100),
          "yard": (112, 108, 88), "pad": (122, 118, 108), "road": (84, 84, 86)}

# Material variety (docs/terrain.md "Material variety"): each land class is split between several vanilla materials by noise.
# Picked from vanilla cell 2,2 (the hill at patch 22_16, tools/re/mat_slope.py): slope bands of normal Y 0.6-0.92 are 957 23 %,
# 164 11 %, 159 8 %, 65 5 %, 156 4 %; below 0.6 bare 1009 / 1011 / 158 with 957 between; flat land 74 / 958 / 163. Most slope
# materials spawn trees and shrubs in some variants k (tools/re/veg_sets.py: 957 k2-3, 164 k2-3, 159 k3, 65 k2-3, 156 k3);
# 1009 / 1011 / 158 spawn nothing (bare rock). All are projection type 0 except 74 / 163 (type 4), so slope mixes stay soft.
# (material, prior share, LOD 10+ albedo)
VARIANTS = {
    "flat": [(74, .45, (98, 104, 70)), (958, .35, (88, 98, 62)), (163, .20, (104, 108, 76))],
    "mid": [(957, .38, (110, 106, 86)), (164, .22, (96, 100, 72)), (159, .15, (116, 110, 90)), (65, .13, (104, 102, 80)),
            (156, .12, (100, 98, 78))],
    "rock": [(1011, .28, (126, 122, 112)), (158, .24, (118, 114, 104)), (1009, .22, (122, 118, 108)), (957, .26, (110, 106, 86))],
    "forest": [(210, .60, (62, 74, 42)), (630, .25, (58, 70, 40)), (57, .15, (66, 76, 46))],
}
VARIANT_SCALES = (55.0, 7.0)   # m: large patches (fBm, 3 octaves) and texel-scale breakup (vanilla: A changes every ~4 texels)
VARIANT_STRENGTH = 16.0         # noise -> log-weight; higher = cleaner patches, lower = more A/B mixing
_PROJ_JSON = os.path.join(WS, "extracted", "terrainsystem_dlc", "projection_types.json")


def _proj_table():
    """ProjectionType per material id (climate/terrainsystem ShaderRules, extracted to projection_types.json)."""
    import json
    t = np.zeros(1024, np.int64)
    if os.path.exists(_PROJ_JSON):
        t[:] = json.load(open(_PROJ_JSON))
    else:                                   # fallback: the generator's original materials
        for c, m in MAT.items():
            t[m] = PROJ_TYPE[c]
    return t


def mat_code(mid):
    return 0xd | mid << 4 | 6 << 14 | 1023 << 17


# ---------------------------------------------------------------- heightmap

class Noise:
    """Smooth 2D value noise (quintic interpolation over a 256x256 random lattice) and fBm."""

    def __init__(self, seed):
        self.t = np.random.default_rng(seed).random((256, 256)) * 2 - 1

    def value(self, x, z):
        xi, zi = np.floor(x), np.floor(z)
        fx, fz = x - xi, z - zi
        xi, zi = xi.astype(np.int64) & 255, zi.astype(np.int64) & 255
        x1, z1 = (xi + 1) & 255, (zi + 1) & 255
        sx = fx * fx * fx * (fx * (fx * 6 - 15) + 10)
        sz = fz * fz * fz * (fz * (fz * 6 - 15) + 10)
        t = self.t
        a = t[zi, xi] + (t[zi, x1] - t[zi, xi]) * sx
        b = t[z1, xi] + (t[z1, x1] - t[z1, xi]) * sx
        return a + (b - a) * sz

    def fbm(self, x, z, octaves=6, lac=2.0, gain=0.5):
        s, amp, norm = 0.0, 1.0, 0.0
        for o in range(octaves):
            s = s + amp * self.value(x + o * 31.7, z - o * 17.3)
            norm += amp
            x, z, amp = x * lac, z * lac, amp * gain
        return s / norm


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# Dot products written out, left to right. `@` and a 1-D np.linalg.norm go through BLAS, whose FMA kernels round differently from plain arithmetic,
# and per CPU and block size. A flip reorders a patch's quads, so these bytes could be matched neither by Rust nor by another PC (tools/native/PORTING.md).
def dot3(a, b):
    """a . b of two 3-vectors (float64 arrays) as a float."""
    a0, a1, a2 = a.tolist()
    b0, b1, b2 = b.tolist()
    return a0 * b0 + a1 * b1 + a2 * b2


def norm3(a):
    """Length of a 3-vector (float64 array) as a float."""
    return math.sqrt(dot3(a, a))


class Island:
    """World height (Y) of a procedural island centred in one LOD 12 cell, blended to the vanilla seabed."""

    def __init__(self, cell_x, cell_z, seed=1, spike=0.0):
        self.x0, self.z0 = worldlayout.cell_origin(cell_x, cell_z)
        self.cell, self.cells, self.w, self.d = (cell_x, cell_z), (1, 1), CELL12, CELL12     # extent (HeightmapIsland: several cells)
        self.lowers = False                    # True: heights may lie below the old ground (seabed lowering, vanilla-land edits)
        self.cx, self.cz = self.x0 + CELL12 / 2, self.z0 + CELL12 / 2
        self.n = Noise(seed)
        self.seed = seed
        self.hf = np.fromfile(HEIGHTFIELD, dtype="<f4").reshape(512, 512)  # row = Z (row 0 = south), col = X, 64 m
        self.radius, self.peak = 1250.0, 360.0
        # Optional test needle on the summit (shadow test): Gaussian, sigma 30 m, `spike` metres tall. The steepest shape that
        # still fits LOD 9's +-64 m displacement on 32 m quads (piecewise-linear residual ~ h/sigma^2 * 32^2 / 8 = 36 m at 250 m).
        self.spike, self.spike_sigma, self.spike_at = 0.0, 30.0, (0.0, 0.0)
        if spike:
            c = np.arange(0, CELL12, 32.0)
            gx, gz = np.meshgrid(self.x0 + c, self.z0 + c)
            y = self(gx, gz)
            j, i = np.unravel_index(np.argmax(y), y.shape)
            self.spike, self.spike_at = float(spike), (float(gx[j, i]), float(gz[j, i]))

    def seabed(self, x, z):
        u = np.clip((x - worldlayout.VANILLA_MAPS[0]) / 64 - 0.5, 0, 511)  # (vanilla's heightfield: the old square, whatever the world
        v = np.clip((z - worldlayout.VANILLA_MAPS[1]) / 64 - 0.5, 0, 511)  # and whatever extents the global maps get later)
        i0, j0 = np.minimum(np.floor(u).astype(int), 510), np.minimum(np.floor(v).astype(int), 510)
        fu, fv = u - i0, v - j0
        h = self.hf
        return ((h[j0, i0] * (1 - fu) + h[j0, i0 + 1] * fu) * (1 - fv) +
                (h[j0 + 1, i0] * (1 - fu) + h[j0 + 1, i0 + 1] * fu) * fv)

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        dx, dz = x - self.cx, z - self.cz
        r = np.hypot(dx, dz)
        ang = np.arctan2(dz, dx)
        n = self.n
        # coast radius: low-frequency noise sampled on a circle, plus domain-warped wobble
        coast = self.radius * (1 + 0.28 * n.fbm(2 + 1.3 * np.cos(ang), 5 + 1.3 * np.sin(ang), 4)
                               + 0.10 * n.fbm(dx / 500 + 40, dz / 500 + 40, 3))
        d = coast - r                                          # metres inland (negative offshore)
        beach = 3.0 * np.tanh(d / 50)
        massif = 0.65 + 0.7 * (n.fbm(dx / 900 + 10, dz / 900 + 3, 4) * 0.5 + 0.5)
        mountain = self.peak * massif * smoothstep(0, coast * 0.85, d) ** 1.4
        ridges = 1 - np.abs(n.fbm(dx / 420 + 7, dz / 420 - 9, 5))  # sharp crests
        detail = (55 * (ridges - 0.6) * smoothstep(150, 700, d) + 6 * n.fbm(dx / 90, dz / 90, 4) * smoothstep(20, 200, d)
                  + 0.6 * n.fbm(dx / 25, dz / 25, 3))
        dropoff = -0.4 * np.maximum(0, -d - 80) - 0.04 * np.minimum(np.maximum(0, -d), 80)
        y = SEA + beach + mountain + detail + dropoff
        bed = self.seabed(x, z)
        y = np.maximum(y, bed)
        edge = np.minimum.reduce([x - self.x0, self.x0 + CELL12 - x, z - self.z0, self.z0 + CELL12 - z])
        w = smoothstep(0, 250, edge)                           # 0 at the cell border: exactly the seabed
        y = bed + (y - bed) * w
        if self.spike:
            y = y + self.spike * np.exp(-((x - self.spike_at[0]) ** 2 + (z - self.spike_at[1]) ** 2) / (2 * self.spike_sigma ** 2))
        return y


FADE = 250.0        # m before the extent border over which an island fades to the old ground (Island, HeightmapIsland)


def extent_spec(path):
    """The extent sidecar of a baked heightmap (`<path>.json`, written by terrain_sites.py bake when the layer is not one cell
    with today's rules): {"cells": [nx, nz], "fade": m, "lower": bool, "base": "seabed" | "vanilla", "vanilla": grid .npy}.
    {} when there is none (= one cell, 250 m fade to the seabed, never below it: every build before T2)."""
    p = path + ".json"
    if path and os.path.exists(p):
        return json.load(open(p))
    return {}


class HeightmapIsland(Island):
    """World height from a heightmap image covering one LOD 12 cell (or `cells` = nx x nz cells) edge to edge, blended to the
    vanilla seabed like Island.

    File: 16-bit greyscale PNG (or 8-bit), .r16/.raw (little-endian u16, square), or .npy (float metres above sea, no
    scaling). Image row 0 = **Z max** (the south end of the extent: north is -Z, the top of the PDA and editor maps; older notes called Z max
    "north"), column 0 = X min (west), so a viewer shows the map upside down; the first and last
    rows/columns lie on the extent borders (4097² = 1 m per pixel over one cell, 1025² = 4 m, ...; two cells side by side =
    (2 * (res - 1) + 1) columns). Integer pixels map linearly to lo..hi metres above sea level (`--hm-range lo,hi`, default
    -200,800). Heights below the vanilla seabed are raised to it unless `lower` (seabed lowering: trenches, deep bays), and the
    last `fade` m (default 250, 0 = none) before the extent border fade to the seabed as in Island.

    base "vanilla" (T2, editing vanilla land; only through a baked .npy with its sidecar, terrain_sites.py bake): the file holds
    the absolute result (vanilla ground + the layer's diff + pads), the old ground (`seabed`) is the decoded vanilla terrain grid
    (terrain_gen_vanilla.py grid) and nothing is clamped or faded here (the bake did that to the diff).

    A .npy with an extent sidecar (extent_spec) takes cells / fade / lower / base from it, so every tool that reads the baked
    heightmap sees the layer's extent without new options.

    sculpt (H1): the layer's sculpt dir (terrain_sculpt.py): its float delta tiles are added to the source height before the
    seabed clamp and the edge fade, clamped to the world's height range. Only the readers of the *source* pass it (the bake,
    buildings_spec.ground, backdrop.py); the baked .npy already holds the sculpt.
    """

    def __init__(self, path, cell_x, cell_z, seed=1, lo=-200.0, hi=800.0, cells=None, fade=None, lower=None, sculpt=None):
        spec = extent_spec(path) if path.lower().endswith(".npy") else {}
        if spec and spec.get("world", "") != worldlayout.env():
            raise SystemExit(f"{path}: baked for the world layout {spec.get('world') or 'vanilla'} but this process has "
                             f"{worldlayout.env() or 'vanilla'} (set JC3_WORLD={spec.get('world', '')!r}, tools/re/worldlayout.py)")
        super().__init__(cell_x, cell_z, seed)
        self.cells = tuple(cells or spec.get("cells") or (1, 1))
        self.w, self.d = self.cells[0] * CELL12, self.cells[1] * CELL12
        self.fade = float(spec.get("fade", FADE) if fade is None else fade)
        self.base = spec.get("base", "seabed")
        self.lowers = bool(spec.get("lower", False) if lower is None else lower) or self.base == "vanilla"
        self.base_grid = None
        if self.base == "vanilla":
            self.base_grid = np.load(spec["vanilla"]).astype(np.float64)[::-1] + SEA     # row 0 = south, world Y
        ext = os.path.splitext(path)[1].lower()
        a = None
        if ext == ".npy" and os.path.getsize(path) > hm_window.MMAP_BYTES:
            self.hm = hm_window.Flipped(path, SEA)             # W0a: a baked heightmap too big for memory is read where it is queried
        elif ext == ".npy":
            a = np.load(path).astype(np.float64)
        else:
            if ext in (".r16", ".raw"):
                raw = np.fromfile(path, "<u2")
                n = int(round(math.sqrt(raw.size)))
                if n * n != raw.size:
                    raise SystemExit(f"{path}: {raw.size} u16 values is not a square")
                v, vmax = raw.reshape(n, n).astype(np.float64), 65535.0
            else:
                from PIL import Image
                im = Image.open(path)
                v = np.asarray(im).astype(np.float64)
                if v.ndim == 3:
                    v = v[..., 0]
                vmax = 255.0 if im.mode in ("L", "P", "RGB", "RGBA", "LA") else 65535.0
            a = lo + v / vmax * (hi - lo)
        if a is not None:
            if a.ndim != 2 or min(a.shape) < 2:
                raise SystemExit(f"{path}: need a 2D heightmap, got shape {a.shape}")
            self.hm = a[::-1] + SEA                            # row 0 = south (Z min) from here on, world Y
        elif min(self.hm.shape) < 2:
            raise SystemExit(f"{path}: need a 2D heightmap, got shape {self.hm.shape}")
        self.path = path
        self.sculpt = None
        if sculpt:
            import terrain_sculpt
            self.sculpt = terrain_sculpt.Deltas(sculpt, self.x0, self.z0, self.cells) or None

    def region_digest(self, x0, z0, x1, z1):
        """Hash of the heightmap pixels a query inside the world box (x0, z0)-(x1, z1) can read (bilinear: the pixel window
        round the box), for the per-patch cache keys of main()."""
        rows, cols = self.hm.shape
        lo_i, hi_i = ((v - self.x0) / self.w * (cols - 1) for v in (x0, x1))
        lo_j, hi_j = ((v - self.z0) / self.d * (rows - 1) for v in (z0, z1))
        i0, i1 = max(0, math.floor(lo_i) - 1), min(cols, math.ceil(hi_i) + 2)
        j0, j1 = max(0, math.floor(lo_j) - 1), min(rows, math.ceil(hi_j) + 2)
        key = (self.hm.shape, i0, i1, j0, j1, self.x0, self.z0)
        if self.cells != (1, 1) or self.fade != FADE or self.lowers:     # T2 options: part of the key (absent = the old keys)
            key += (self.cells, self.fade, self.lowers, self.base)
        h = hashlib.sha1(repr(key).encode())
        h.update(np.ascontiguousarray(self.hm[j0:j1, i0:i1]).tobytes())
        if self.base_grid is not None:
            h.update(np.ascontiguousarray(self.base_grid[j0:j1, i0:i1]).tobytes())
        if self.sculpt is not None:
            h.update(self.sculpt.digest(x0, z0, x1, z1).encode())
        return h.hexdigest()

    @staticmethod
    def _bilinear(hm, u, v):
        rows, cols = hm.shape
        i0, j0 = np.minimum(np.floor(u).astype(int), cols - 2), np.minimum(np.floor(v).astype(int), rows - 2)
        fu, fv = u - i0, v - j0
        return ((hm[j0, i0] * (1 - fu) + hm[j0, i0 + 1] * fu) * (1 - fv) +
                (hm[j0 + 1, i0] * (1 - fu) + hm[j0 + 1, i0 + 1] * fu) * fv)

    def _uv(self, hm, x, z):
        rows, cols = hm.shape
        return (np.clip((x - self.x0) / self.w * (cols - 1), 0, cols - 1),
                np.clip((z - self.z0) / self.d * (rows - 1), 0, rows - 1))

    def seabed(self, x, z):
        """The old ground: the vanilla 64 m heightfield, or (base "vanilla") the decoded vanilla terrain inside the extent."""
        if self.base_grid is None:
            return super().seabed(x, z)
        x, z = np.asarray(x, float), np.asarray(z, float)
        inside = (x >= self.x0) & (x <= self.x0 + self.w) & (z >= self.z0) & (z <= self.z0 + self.d)
        return np.where(inside, self._bilinear(self.base_grid, *self._uv(self.base_grid, x, z)), super().seabed(x, z))

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        y = self._bilinear(self.hm, *self._uv(self.hm, x, z))
        if self.base == "vanilla":
            return y
        if self.sculpt is not None:
            import terrain_sculpt
            y = terrain_sculpt.apply(y, x, z, self.sculpt, SEA)
        if self.lowers and not self.fade:
            return y                                           # (the old ground decides nothing here: no lookups, W0a)
        bed = self.seabed(x, z)
        if not self.lowers:
            y = np.maximum(y, bed)
        if not self.fade:
            return y
        edge = np.minimum.reduce([x - self.x0, self.x0 + self.w - x, z - self.z0, self.z0 + self.d - z])
        return bed + (y - bed) * smoothstep(0, self.fade, edge)


def heightfield(cell_x, cell_z, seed=1, spike=0.0, heightmap=None, hm_range="-200,800", **extent):
    """The generator's H(x, z): the procedural Island, or a HeightmapIsland when `heightmap` is given (extent: cells, fade, lower
    for a source image; a baked .npy carries them in its sidecar)."""
    if heightmap:
        lo, hi = (float(t) for t in hm_range.split(","))
        return HeightmapIsland(heightmap, cell_x, cell_z, seed, lo, hi, **extent)
    return Island(cell_x, cell_z, seed, spike)


def cell_tasks(H, lods, only=()):
    """[(lod, px, pz)] of every patch of the heightfield's extent (all its cells), coarse LODs first."""
    cx, cz = H.cell
    nx, nz = H.cells
    tasks = []
    for lod in sorted(lods, reverse=True):
        n = 1 << (12 - lod)
        for i in range(n * nx):
            for j in range(n * nz):
                if only and f"{cx * n + i:02d}_{cz * n + j:02d}" not in only:
                    continue
                tasks.append((lod, cx * n + i, cz * n + j))
    return tasks


# ---------------------------------------------------------------- patch builder

def classify(h, ny, beach=None):
    """Per-texel surface class (height above sea, normal Y). `beach` (Coast rule, terrain.beach "coast"): the 0..1 factor of
    terrain_coast.beach_factor; the beach class then needs it >= 0.5 as well as h < 4."""
    cls = np.full(h.shape, "flat", dtype=object)
    cls[ny < 0.9] = "mid"
    cls[ny < 0.7] = "rock"
    cls[(h < 4) if beach is None else (h < 4) & (beach >= 0.5)] = "beach"
    cls[h < -3] = "sea"
    return cls


CLASSES = ["sea", "beach", "flat", "mid", "rock", "forest", "shore", "shore2", "gravel", "yard", "pad", "road"]
ZONE_CLASSES = ("flat", "mid", "rock", "forest", "beach", "shore", "shore2", "gravel")       # the classes a climate zone repaints
BANK_CLASSES = ("beach", "shore", "shore2", "gravel")
WEIGHT_MAX = 6   # duplex weight of a texel fully of one material (vanilla's most common A weight; 3 bits, max 7)
_NOISE = {}

# Material space of the soft generator: every material any class can use (variants first-come), with its albedo.
MATS, MAT_ALBEDO = [], {}
for _c in CLASSES:
    for _m, _p, _a in VARIANTS.get(_c, [(MAT[_c], 1.0, ALBEDO[_c])]):
        if _m not in MAT_ALBEDO:
            MATS.append(_m)
            MAT_ALBEDO[_m] = _a


def _noise(seed):
    if seed not in _NOISE:
        _NOISE[seed] = Noise(seed)
    return _NOISE[seed]


def memberships(h, ny, cover, x=None, z=None, seed=1, sites=None, waters=None, coast=None):
    """Soft version of classify (+ forest): per texel a weight per CLASSES entry, summing to 1. The borders of classify's
    thresholds become ramps, so neighbouring texels blend instead of switching (see MaterialDuplex in docs/terrain.md
    "Material blending": the shader blends the strongest materials of the 3-texel footprint by summed barycentric x weight).
    With world x/z: the sand/land border meanders (noise on the height, ~15 m scale) and a shore band of vanilla's sand
    neighbours sits between them (docs/terrain.md "Shore band": 948 / 1000 / 16 within 1-2 texels of vanilla sand), its
    width varying from 0.5 to 1.5 m of height (~7-20 m on our beaches). With `sites` (terrain_sites.Sites) the clearing around
    each building becomes "yard" and the ground under it "pad". With `waters` (terrain_waters.Waters, WVEG) the ground under a
    lake or river box is "sea" (its bed: nothing grows). With `coast` (terrain_coast.Coast, layer setting terrain.beach "coast") the
    beach is only the strip within its reach of the water on a beach slope; the low land beyond is land (flat / mid / rock by normal)."""
    sea = 1 - smoothstep(-5, -1, h)
    zero = np.zeros_like(h)
    if x is None:
        land = smoothstep(2, 6, h)
        beach = (1 - sea) * (1 - land)
        shore = shore2 = gravel = zero
    else:
        nz = _noise(seed + 101)
        hb = h + 0.8 * nz.fbm(x / 14.0, z / 14.0, 4)
        width = 0.5 + 1.0 * smoothstep(-0.3, 0.4, nz.fbm(x / 25.0 + 57.1, z / 25.0 - 13.7, 3))
        land = smoothstep(3, 5, hb)
        s1 = smoothstep(3, 5, hb + width)
        if coast is not None:
            import terrain_coast
            k = terrain_coast.beach_factor(coast, x, z, ny, nz)
            land, s1 = 1 - (1 - land) * k, 1 - (1 - s1) * k       # beyond the beach strip: land from the waterline up
        band = (1 - sea) * np.maximum(s1 - land, 0)
        beach = (1 - sea) * (1 - s1)
        q1 = smoothstep(-0.15, 0.15, nz.fbm(x / 9.0 - 211.3, z / 9.0 + 77.7, 3))   # 948 vs 1000 (same type: soft)
        q2 = smoothstep(0.1, 0.35, nz.fbm(x / 11.0 + 401.9, z / 11.0 - 5.3, 3))    # gravel patches (type 0: graded)
        gravel = band * q2
        shore = (band - gravel) * q1
        shore2 = band - gravel - shore
        # rock outcrops in mid slopes and vegetated ledges in cliffs (~30 m patches), more bare rock towards the peaks
        ny = ny + 0.07 * nz.fbm(x / 30.0 + 733.1, z / 30.0 - 91.4, 3) - 0.06 * smoothstep(300, 650, h)
    rock = land * (1 - smoothstep(0.64, 0.76, ny))
    flat = land * smoothstep(0.86, 0.94, ny)
    mid = land - rock - flat
    f = smoothstep(0.35, 0.65, cover) if cover is not None else zero
    forest = (flat + mid) * f
    m = np.stack([sea, beach, flat * (1 - f), np.maximum(mid, 0) * (1 - f), rock, forest, shore, shore2, gravel, zero, zero,
                  zero], -1)
    m = m / np.maximum(m.sum(-1, keepdims=True), 1e-9)
    if waters is not None and x is not None:
        wm = waters.mask(x, z, h + SEA)
        if wm.any():
            m = m * (1 - wm)[..., None]
            m[..., CLASSES.index("sea")] += wm
    if sites is not None and x is not None:
        # Building pads and clearings are land only. A road's or rail's bed and asphalt follow the track over any ground above
        # the sea (open roads end on the beach; `land` is 0 below ~4 m, which left sand / beach rocks under the asphalt), its
        # yard border stays land only (sand, not grass, beside a road on the beach).
        ground = 1 - sea
        fc = sites.floor(x, z, "corridors") * ground
        c = np.maximum(np.maximum(sites.clear(x, z, "sites"), sites.clear(x, z, "yard_corridors")) * land, fc)
        fl = np.maximum(sites.floor(x, z, "sites") * land, fc)
        m = m * (1 - c)[..., None]
        m[..., CLASSES.index("yard")] += c - np.minimum(fl, c)
        m[..., CLASSES.index("pad")] += np.minimum(fl, c)
        g = sites.surface(x, z, "gravel") * land       # PAD: a gravel pad (class gravel); absent = 0
        if g.any():
            m = m * (1 - g)[..., None]
            m[..., CLASSES.index("gravel")] += g
        r = sites.road(x, z) * ground
        m = m * (1 - r)[..., None]
        m[..., CLASSES.index("road")] += r
    return m


def _spread(out, col, field, vs, w):
    """Add the weight w (...,) of one class / zone to out (..., len(MATS)): one material plainly, several by the noise softmax of
    material_weights (the same arithmetic as the layer's own VARIANTS)."""
    if len(vs) == 1:
        out[..., col[vs[0][0]]] += w
        return
    s = np.stack([math.log(p) + VARIANT_STRENGTH * field(m) for m, p, _ in vs], -1)
    s = np.exp(s - s.max(-1, keepdims=True))
    s /= s.sum(-1, keepdims=True)
    for k, (m, _, _) in enumerate(vs):
        out[..., col[m]] += w * s[..., k]


def material_weights(mc, x, z, seed=1, climate=None, bank=None, bed=None):
    """Class memberships (memberships(), CLASSES order) -> weights per MATS entry. A class with VARIANTS shares its weight
    between them by a softmax of log(prior) + VARIANT_STRENGTH * noise, one noise field per material (large fBm patches +
    texel-scale breakup), so each material forms patches of tens of metres with ragged, mixed edges. The same material in
    two classes (957 in mid and rock) gets the same field, so it runs on across the class border."""
    out = np.zeros(mc.shape[:-1] + (len(MATS),), np.float64)
    col = {m: i for i, m in enumerate(MATS)}
    zone_at = None
    nz = _noise(seed + 202)
    big, small = VARIANT_SCALES
    fields = {}

    def field(m):
        if m not in fields:
            o = (m * 0.6180339887 % 1) * 997.0          # per-material offset into the noise lattice
            fields[m] = 0.7 * nz.fbm(x / big + o, z / big - o * 0.7, 3) + 0.3 * nz.value(x / small - o * 1.3, z / small + o)
        return fields[m]
    for ci, c in enumerate(CLASSES):
        w = mc[..., ci]
        if not w.any():
            continue
        if bed is not None and c == "sea":                     # the ground under rivers and lakes: the zone's bed palette; the rest of the class keeps its material
            if zone_at is None:
                zone_at = climate.pick(x, z)
            for zi in climate.active_zones():
                zone = climate.zones[zi]
                wb = w * bed * zone_at[..., zi]
                if zone.bed and wb.max() >= 1e-4:
                    _spread(out, col, field, zone.bed, wb)
                    w = w - wb
        if climate is not None and c in ZONE_CLASSES:          # CZ2: the materials of the zone each point takes (a mosaic at the borders)
            if zone_at is None:
                zone_at = climate.pick(x, z)
            S = zone_at
            for zi in climate.active_zones():
                wz = w * S[..., zi]
                if wz.max() < 1e-4:
                    continue
                zone = climate.zones[zi]
                if bank is not None and zone.bank and c in BANK_CLASSES:       # lake / river banks: the zone's bank palette
                    wb = wz * bank
                    _spread(out, col, field, zone.bank, wb)
                    wz = wz - wb
                _spread(out, col, field, zone.variants[c], wz)
            continue
        vs = VARIANTS.get(c)
        if not vs:
            out[..., col[MAT[c]]] += w
            continue
        s = np.stack([math.log(p) + VARIANT_STRENGTH * field(m) for m, p, _ in vs], -1)
        s = np.exp(s - s.max(-1, keepdims=True))
        s /= s.sum(-1, keepdims=True)
        for k, (m, _, _) in enumerate(vs):
            out[..., col[m]] += w * s[..., k]
    return out


def painted_weights(H, mc, x, z, h, ny):
    """material_weights, then the painted ground of the heightfield's paint layers (M1, terrain_paint.Paint) when it has any."""
    cl = getattr(H, "climate", None)
    w = material_weights(mc, x, z, H.seed) if cl is None else material_weights(mc, x, z, H.seed, cl, cl.bank_share(H, x, z), cl.bed_share(H, x, z, h + SEA))
    paint = getattr(H, "paint", None)
    return paint.apply(w, mc, x, z, h, ny, H.seed) if paint is not None else w


# Projection type of each class's material (climate/terrainsystem.terrainsystemc ShaderRules[material].ProjectionType;
# docs/terrain.md "Soft borders: squares"). The shader keys blend candidates by (material, projection slot) and the slot
# comes from the texel's normal, so a type-5 material (64 azimuth slots even on flat ground) splits its weight across
# texels while a type-4 one (single slot) never does: soft A/B mixes across types let grass win inside sand in squares.
PROJ_TYPE = {"sea": 5, "beach": 5, "flat": 4, "mid": 0, "rock": 0, "forest": 0, "shore": 5, "shore2": 5, "gravel": 0,
             "yard": 0, "pad": 0, "road": 0}
GRADE_K = 12     # graded borders: weight = 1 + round(GRADE_K * (top - second membership)), clipped to 1..7
PTYPE = _proj_table()


def count_cell_keys(mat, normal):
    """Distinct candidate keys per duplex cell (corners (x,y), (x+1,y), (x,y+1), (x+1,y+1)): the keys `material << 10 | projection slot` of the corners' A and B (none for weight 0), as the
    near-range pass cs_volumetricterrainenumeratetexels forms them: slot from the normal at 2 * texel (read .zyx), the material's projection type (PROJ_TYPE) and the
    projection lists of blend/proj_slots.py. crates/patch/src/textures.rs."""
    return native_patch.count_cell_keys(sys.modules[__name__], mat, normal)


def limit_cell_keys(mat, normal):
    """Near-range terrain keeps at most 4 candidates per duplex cell: cs_volumetricterrainenumeratetexels collects the corners'
    (material, slot) keys in corner order and drops everything after the 4th, whatever its weight, so a dropped dominant key
    shows as a 2 m square (docs/terrain.md "Squares: the 4-candidate limit"). A-only texels give at most 4 keys; soft A/B mixes
    whose corners fall into different projection slots give up to 8. Drop the weakest B in every cell over the limit until no
    cell is (vanilla: <= 0.03 % of cells over). Returns (mat, number of B entries dropped). crates/patch/src/textures.rs."""
    return native_patch.limit_cell_keys(sys.modules[__name__], mat, normal)


# Per-patch limits = the largest values seen in 319 vanilla LOD 9 files (docs/terrain.md "Finer quads under roads"). The
# first fine-grid build (whole patches at grid 48: 2,304 tiles, atlas 512 x 1,496, 2,304 cull buckets) broke in-game (quad-sized
# light/dark squares at sea, dark slabs along the road; cause not traced), so no patch may exceed what vanilla ships.
LIMIT_ATLAS_H = 496
LIMIT_TEXELS = 442368
LIMIT_BUCKETS = 955
MAX_TILES = (LIMIT_ATLAS_H // PITCH) * (ATLAS_W // PITCH)      # 27 rows x 28 = 756 tiles of 17 x 17
# Minimum displacement texel spacing of a LOD 9 quad (quad edge / (tile - 1)). In-game 2026-10-20 (tests E1/E2): 10.67 m quads
# with 17-texel tiles (0.67 m) render black at 64-128 m (the near-range half-resolution morph mesh), the same quads with 9-texel
# tiles (1.33 m) render cleanly; grid 24 = 1.33 m works; vanilla always ~2.1-2.3 m. The material texels are half the
# displacement resolution (the near path reads the material texture at texel >> 1), so they can't get finer than 2.67 m.
MIN_TEXEL_SPACING = 1.33
# LOD 9 mesh (main() --mesh): "uniform" = the G x G grid of build_patch (default, byte-identical); "adaptive" = T6a quadtree of
# terrain_mesh_adaptive.py, at most `budget` quads per patch, quads split while the control mesh is `tol` m off the heightmap.
MESH = {"mode": "uniform", "budget": 2048, "tol": 4.0, "directions": "vertical"}


_SPLIT = {}


def split_cells(sites, px, pz, grid, reach, roads_only):
    """Bool [j, i] mask of the grid x grid cells of LOD 9 patch (px, pz) to split into 2 x 2 fine quads: cells within `reach` m
    of a material edge (road: the asphalt edge road_half; roads_only=False: also every corridor's bare-ground edge half + 0.5),
    nearest first, at most (MAX_TILES - grid^2) / 3 cells so the atlas stays within the vanilla limits. Cached per patch."""
    key = (id(sites), px, pz, grid, reach, roads_only)
    if key in _SPLIT:
        return _SPLIT[key]
    ox, oz = worldlayout.patch_origin(px, pz, 512)
    mask = np.zeros((grid, grid), bool)
    if sites.near_corridor((ox, oz, ox + 512, oz + 512), roads_only, reach):
        s = np.arange(0, 512, 1.0) + 0.5                       # 1 m samples
        X, Z = np.meshgrid(ox + s, oz + s)
        e = np.full(X.shape, np.inf)
        for k in sites.corridors:
            if roads_only and "road_half" not in k:
                continue
            d = sites.corridor_dist(k, X, Z)
            for r in ([k["road_half"]] if "road_half" in k else []) + ([] if roads_only else [k.get("half", 0.0) + 0.5]):
                e = np.minimum(e, np.abs(d - r))
        q = 512 / grid
        cell = np.minimum((s / q).astype(int), grid - 1)
        best = np.full((grid, grid), np.inf)
        np.minimum.at(best, (cell[:, None].repeat(len(s), 1), cell[None, :].repeat(len(s), 0)), e)
        best = best + 0.5                                         # sample spacing
        cand = np.flatnonzero(best.ravel() <= reach)
        cand = cand[np.argsort(best.ravel()[cand], kind="stable")][:max(0, (MAX_TILES - grid * grid) // 3)]
        mask.ravel()[cand] = True
    _SPLIT[key] = mask
    return mask


# ---------------------------------------------------------------- collision (LOD 9)

FOREST_N = 129        # ForestMesh vertices per side (SVegetationForestLayer::m_MeshNumVertices), 32 m apart, row = Z (south first)
FOREST_TEX = 512      # VegetationDataBuffer edge (m_TextureWidth): 8 m texels, same orientation
FOREST_HEIGHT = 4096  # m_WorldHeight: Y = u16 / 65535 * 4096 (vs_terrainshaderforest: (b0 + 256 b1) * WorldHeight / 257)
FOREST_REACH = 24     # vertex Y = highest ground within +-24 m (vanilla: median Y - max = 0 over sea and land)
FOREST_RGB565 = 0x3a03  # BC1 endpoints (0x3a03, 0) with index 3 = (19, 21, 8): vanilla's canopy colour everywhere
TREELINE = (480, 620)   # m above sea where forest fades out (was 260-360 for the 390 m procedural island: hm_v2's 755 m
                        # mountain was bare above that); trees thin out on cliffs anyway (gradient term)


def forest_cover(H, x, z, seed, rule=True):
    """Far-forest coverage 0..1 (texture alpha; the shader drops texels below 0.5): above the beach, below the treeline,
    not on cliffs, broken into stands and clearings by noise. rule False = the painted layers' canopy alone."""
    h = H(x, z) - SEA
    e = 4.0
    grad = np.hypot(H(x + e, z) - H(x - e, z), H(x, z + e) - H(x, z - e)) / (2 * e)
    n = Noise(seed + 101)
    stands = n.fbm(x / 380 + 3, z / 380 - 8, 4) + 0.25 * n.fbm(x / 60, z / 60, 2)
    cl = getattr(H, "climate", None)
    if cl is None:
        c = (smoothstep(8, 30, h) * (1 - smoothstep(TREELINE[0], TREELINE[1], h)) * (1 - smoothstep(0.55, 0.85, grad))
             * smoothstep(-0.12, 0.08, stands + 0.15))
    else:                                                      # CZ2: the zones' lowland limits, treeline and canopy share, blended
        S = cl.shares(x, z)
        can = cl.blend(S, cl.canopy)
        c = (smoothstep(cl.blend(S, cl.fo_lo), cl.blend(S, cl.fo_hi), h) * (1 - smoothstep(cl.blend(S, cl.tl_lo), cl.blend(S, cl.tl_hi), h))
             * (1 - smoothstep(0.55, 0.85, grad)) * smoothstep(-0.12, 0.08, stands + 0.15 - 0.45 * (1 - can)) * smoothstep(0.0, 0.1, can))
    c = np.clip((c - 0.5) * 3 + 0.5, 0, 1) if rule else np.zeros(np.shape(c))
    paint = getattr(H, "paint", None)
    if paint is not None:                                      # V1: the painted layers' canopy (terrain_paint.Paint.cover)
        c = paint.cover(c, x, z, h, np.degrees(np.arctan(grad)), H.seed)
    if getattr(H, "waters", None) is not None:                 # WVEG: no canopy over lakes and rivers
        c = c * (1 - H.waters.mask(x, z, h + SEA))
    if getattr(H, "sites", None) is not None:
        c = c * (1 - H.sites.clear(x, z))                      # clearings around buildings
    return c


def rgb565_index3(rgb):
    """BC1 endpoint c0 (uint16, with c1 = 0 index 3 shows c0 / 3) for the colour (..., 3) 0..255 that index 3 should show."""
    c = np.clip(np.asarray(rgb, np.float64) * 3.0, 0, 255)
    r5, g6, b5 = (np.round(c[..., 0] * 31 / 255).astype(np.uint16), np.round(c[..., 1] * 63 / 255).astype(np.uint16),
                  np.round(c[..., 2] * 31 / 255).astype(np.uint16))
    return (r5 << 11 | g6 << 5 | b5).astype(np.uint16)


def bc3_encode(alpha, rgb=None):
    """BC3 (DXT5) blocks for an alpha image (uint8, H x W); colour = FOREST_RGB565 (index 3) everywhere, or per 4 x 4 block the colour
    `rgb` (H / 4, W / 4, 3) asks index 3 to show (CZ2: a far canopy colour per climate zone)."""
    h, w = alpha.shape
    a = alpha.reshape(h // 4, 4, w // 4, 4).transpose(0, 2, 1, 3).reshape(-1, 16).astype(np.int32)
    a0, a1 = a.max(1), a.min(1)
    k = np.arange(8)
    pal = np.where(k < 2, 0, ((8 - k)[None] * a0[:, None] + (k - 1)[None] * a1[:, None] + 3) // 7)  # 8-value mode (a0 > a1)
    pal[:, 0], pal[:, 1] = a0, a1
    idx = np.abs(a[:, :, None] - pal[:, None, :]).argmin(2).astype(np.uint64)
    idx[a0 == a1] = 0
    bits = np.zeros(len(a), np.uint64)
    for t in range(16):
        bits |= idx[:, t] << np.uint64(3 * t)
    out = np.zeros((len(a), 16), np.uint8)
    out[:, 0], out[:, 1] = a0, a1
    for i in range(6):
        out[:, 2 + i] = (bits >> np.uint64(8 * i)) & np.uint64(255)
    if rgb is None:
        out[:, 8:10] = np.frombuffer(struct.pack("<H", FOREST_RGB565), np.uint8)
    else:
        c0 = rgb565_index3(rgb).reshape(-1)
        out[:, 8], out[:, 9] = (c0 & 255).astype(np.uint8), (c0 >> 8).astype(np.uint8)
    out[:, 12:16] = 0xff
    return out.tobytes()


def forest_ground(H, x, z, seed):
    """The ground the far canopy lies over: H, and under a 3D sculpt the land without it where no canopy grows on the rock. The canopy has one height every 32 m,
    the highest within 24 m: a tower's bare top pulled the forest at its foot up into spikes as high as the tower (2026-12-29). Ground dug away stays H."""
    h = np.asarray(H(x, z))
    solid = getattr(H, "solid", None)
    if solid is None:
        return h
    k = np.flatnonzero(solid.covers(x, z))
    if not len(k):
        return h
    X, Z, out = np.ravel(x)[k], np.ravel(z)[k], h.ravel().copy()
    bare = forest_cover(H, X, Z, seed, rule=not CANOPY_PAINTED) < 0.5
    out[k[bare]] = np.minimum(out[k[bare]], H.base(X[bare], Z[bare]))
    return out.reshape(h.shape)


def build_forest(fm, vb, H, cell_x, cell_z, seed):
    """Fill ForestMesh `fm` and VegetationDataBuffer `vb` (decoded from the template) for one LOD 12 cell."""
    x0, z0 = worldlayout.cell_origin(cell_x, cell_z)
    # Y: max of the ground on an 8 m grid over each vertex's +-24 m square.
    m = FOREST_REACH // 8
    c = np.arange(-FOREST_REACH, CELL12 + FOREST_REACH + 1, 8.0)
    gx, gz = np.meshgrid(x0 + c, z0 + c)
    hm = forest_ground(H, gx, gz, seed)
    win = np.lib.stride_tricks.sliding_window_view(hm, (2 * m + 1, 2 * m + 1)).max(axis=(2, 3))
    y = win[::4, ::4]
    assert y.shape == (FOREST_N, FOREST_N)
    yq = np.clip(np.round(y / FOREST_HEIGHT * 65535), 0, 65535).astype(int)
    yw = yq / 65535 * FOREST_HEIGHT
    # Slope bytes: central difference / 32 (= 2 x gradient, as vanilla), one-sided at the border; byte = (s + 4) / 8 * 255.
    sx, sz = np.gradient(yw, 16.0)
    enc = lambda s: np.clip(np.round((s + 4) / 8 * 255), 0, 255).astype(np.uint8)
    bx, bz = enc(sx), enc(sz)
    assert len(fm["Vertices"]) == FOREST_N * FOREST_N
    for k, e in enumerate(fm["Vertices"]):
        r, q = divmod(k, FOREST_N)
        e["Y"] = int(yq[r, q])
        e["Slope"] = bytes((int(bx[r, q]), int(bz[r, q])))
    fm["BoundingMin"] = [float(x0), float(yw.min()), float(z0)]
    fm["BoundingMax"] = [float(x0 + CELL12), float(yw.max()), float(z0 + CELL12)]
    # Coverage at texel centres.
    t = (np.arange(FOREST_TEX) + 0.5) * (CELL12 / FOREST_TEX)
    tx, tz = np.meshgrid(x0 + t, z0 + t)
    cov = forest_cover(H, tx, tz, seed, rule=not CANOPY_PAINTED)
    alpha = np.round(cov * 255).astype(np.uint8)
    old = bytes(vb["Buffer"].data)
    assert old[:4] == b"DDS " and old[84:88] == b"DXT5" and len(old) == 128 + FOREST_TEX * FOREST_TEX
    rgb = None
    cl = getattr(H, "climate", None)
    if cl is not None and cl.has_rgb:                          # CZ2: the canopy colour of the zones under each 32 m block
        b = (np.arange(FOREST_TEX // 4) + 0.5) * (CELL12 / (FOREST_TEX // 4))
        bx, bz = np.meshgrid(x0 + b, z0 + b)
        rgb = cl.canopy_colour(bx, bz)
        rgb = np.where(np.isfinite(rgb), rgb, (19.0, 21.0, 8.0))
    vb["Buffer"].data = old[:128] + bc3_encode(alpha, rgb)
    return {"forest": float((cov >= 0.5).mean()), "forest_y": (float(yw.min()), float(yw.max()))}


# ---------------------------------------------------------------- baked trees (InstanceDataPatch)
# docs/terrain.md "Mid-range trees". Billboard layer 507522187 draws layer TREE_LAYER instances from the LOD 10 files (one block
# per LOD 9 tile) at 160 m - 1.9 km (where the far canopy fades in); layer 13352569 draws the LOD 12 files' ridge trees
# (per LOD 11 tile) at 1.9 - 15 km. Instance = SVegetationSystemInstance (VegetationSystemPackInstance 0x141e5cc30).

TREE_LAYER = 1098905834
VEG_INFO = os.path.join(WS, "extracted", "veg_patch1", "climate", "vegetation.vegetationinfo")
# Channel 0 objects of material 210's vegetation sets 35, 50, 0 with a billboard impostor; weight = ProbabilityBuffer slots.
TREES_FOREST = {2459900625: 30, 3567735860: 26, 1971568094: 21, 1663622355: 10, 166688184: 7, 4265192924: 7,
                1820515600: 4, 846996764: 2, 536759165: 2, 1564310309: 2, 2642922279: 1}
# Vanilla LOD 12 ridge-tree mix (cells 3,3 / 3,5 / 5,3 / 6,7, counts).
TREES_RIDGE = {1820515600: 652, 1971568094: 414, 2647014007: 317, 3873851722: 299, 2459900625: 116, 957666217: 116}
TREE_SPACING = 8.0       # candidate grid (m); vanilla cell 3,5: ~14k trees/km2 under the forest mask = one per ~8.5 m
TREE_MAX_PER_TILE = 2000  # vanilla max seen in a LOD 9 tile: 1877 (cell 3,5); stay within proven counts
TREE_CLEAR_MARGIN = 6.0  # m: a baked tree is dropped when a clearing / erase / water edge is closer than this (B-4: its collision is the baked list)
TREE_OPEN = 0.04         # acceptance outside the forest mask (vanilla ~950/km2 outside = ~6 % of the forest density)
TREE_CLUMP = 0.25        # extra acceptance inside slope clumps (noise, ~45 m): ~25 % of the land outside the forest
RIDGE_SPACING = 24.0
RIDGE_MAX_PER_TILE = 250  # vanilla 100-260 per LOD 11 tile
# ---------------------------------------------------------------- style (editor T1; docs/terrain.md "Style: palette, trees, LOD 10")
# One JSON file (--style) holds everything the project's island layer lets the user choose; apply_style() rewrites the module
# constants above from it, so the generator code itself stays the same for every setting. Absent keys = today's constants, byte
# for byte. Keys:
#   palette        {class: material id | [id, ...] | [[id, weight], ...]}   CLASSES entry -> materials (ids of terrain_gen_materials.json);
#                  a class with several materials shares its area between them by noise (VARIANTS), one material paints it plainly
#   species        preset of SPECIES: the forest class' materials and, derived from their vegetation sets, the baked tree mix
#   tree_density   factor on the baked trees' acceptance (LOD 10 mid-range and LOD 12 ridge trees); 1 = today
#   treeline       [lo, hi] m above sea where the far canopy and the baked trees fade out
#   lod10_materials  write the MaterialDuplex at LOD 10 and a vanilla-style colour tint (R9_terrain B8 / B9; off = today)
#   small_plants   density factor of the baked LOD 9 small plants / bushes (billboards 40-450 m; T4, SMALL_PLANTS); 0 = none = today
#   paint_ground   {class: [[id, weight], ...]}: the ground a painted biome look of that class gets where the palette's own is bare (PAINT_GROUND)
#   canopy         "painted" = the far forest shows the painted layers' canopy only (CANOPY_PAINTED; absent = the rule's and theirs)
LOD10_MATERIALS = False
TREE_DENSITY = 1.0
_LEGACY = {"MAT": dict(MAT), "ALBEDO": dict(ALBEDO), "VARIANTS": {c: list(v) for c, v in VARIANTS.items()},
           "TREES_FOREST": dict(TREES_FOREST), "TREELINE": TREELINE, "MAT_ALBEDO": dict(MAT_ALBEDO)}
# Species presets: the forest class' palette ([[material, weight], ...]). "oak" is today's (materials 210/630/57 + the TREES_FOREST
# mix copied from 210's sets); the others are vanilla forest-floor materials by template (terrain_gen_materials.py show forest):
# evergreen = new_forest_evergreen 958 "Forest" / 66 "Forest" / 598 "Cavity Forest" (cypress, tall conifers and scrub, ground
# forest_conifer); snow = 965 "Snowy Trees" (snow pines on snow, ground snow_forest); dead = new_forest_dead 226 "Dead Wood" / 974 /
# 475 (leafless trunks). The baked mix follows from their channel 0 sets (tree_mix), so the hand-over from near to mid-range
# keeps the species.
SPECIES = {"oak": None, "evergreen": [[958, .45], [66, .35], [598, .20]], "snow": [[965, 1.0]],
           "dead": [[226, .50], [974, .30], [475, .20]]}
_TABLE = {}


def material_table():
    """terrain_gen_materials.json rows by material id (loaded on first use)."""
    if not _TABLE:
        import terrain_gen_materials
        _TABLE.update(terrain_gen_materials.load()["materials"])
    return _TABLE


def _palette_entries(cls, spec):
    """[(material id, weight)] of one palette value (a bare id, a list of ids or of [id, weight]); ValueError names the problem."""
    items = [spec] if isinstance(spec, (int, float)) else list(spec)
    if not items:
        raise ValueError("palette %s: empty list" % cls)
    out = []
    for it in items:
        m, w = (it, 1.0) if isinstance(it, (int, float)) else (it[0], it[1] if len(it) > 1 else 1.0)
        if int(m) != m or int(m) not in material_table():
            raise ValueError("palette %s: %r is not a terrain material (terrain_gen_materials.json lists %d)" % (cls, m, len(material_table())))
        if not w > 0:
            raise ValueError("palette %s: weight of %d must be > 0" % (cls, m))
        out.append((int(m), float(w)))
    tot = sum(w for _, w in out)
    return [(m, w / tot) for m, w in out]


def _albedo(m):
    return _LEGACY["MAT_ALBEDO"].get(m) or tuple(material_table()[m]["rgb"])


def tree_mix(entries):
    """Baked-tree mix {NameHash: weight} of a forest palette: each material's channel 0 billboard objects (slots of 64 over its 8
    variations), weighted by the material's share. Empty when none of them grows trees."""
    mix = {}
    for m, w in entries:
        hs = material_table()[m].get("tree_hashes") or {}
        tot = sum(hs.values())
        for h, n in hs.items():
            mix[int(h)] = mix.get(int(h), 0.0) + w * n / tot
    return {h: max(1, int(round(v * 1000))) for h, v in mix.items()}


# The rock on sculpted faces (docs/sculpt3d.md "Rock on sculpted faces"): where a 3D sculpt moved the ground, the rocks of the rock class give their place
# to the materials the game itself uses for each form of rock; the kernel picks the form from the slope and the curvature (crates/texel/src/rock.rs).
# Per kind of rock (`group` of terrain_gen_materials.json; "" = every other): the material of each of ROCK_FORMS.
ROCK_FORMS = ("convex", "concave", "eroded", "smooth", "stripes", "rough")
ROCK_FAMILIES = {"": (1008, 1009, 1011, 1012, 1013, 1014), "master_vulcano": (201, 204, 206, 207, 208, 209), "master_snow": (969, 968, 966, 966, 966, 967)}
ROCK_TEMPLATES = ("new_rock_chipped", "new_rock_eroded", "new_rock_rough", "new_rock_smooth", "new_rock_stripes", "new_volcano_eroded_rock")


def is_rock(m):
    """Solid rock (not rubble, not snow): a material whose place the rock rule takes."""
    return str((material_table().get(m) or {}).get("template")).startswith(ROCK_TEMPLATES)


def grows(m):
    """Does the game grow anything on material m (small plants, stones and trees of its vegetation sets)?"""
    e = material_table().get(m) or {}
    return bool(e.get("veg") or e.get("trees"))


def living(m):
    """Ground that needs the open sky: something grows on material m, or its texture shows grass though nothing does (158 "eroded rock with grass", 613). Under a roof it gives
    way to bare rock."""
    return grows(m) or "grass" in str((material_table().get(m) or {}).get("template"))


def rock_rule(entries):
    """(open, bare): the materials of ROCK_FORMS on sculpted faces for a rock palette [(material, weight, ...)], in the open and under a roof, where nothing may grow.
    A palette on which nothing grows has none in the open either. None: no rule, the palette stays (it holds no rock, or it is one material: chosen on purpose)."""
    kinds = {}
    for m, w in ((e[0], e[1]) for e in entries):
        if is_rock(m):
            g = material_table()[m].get("group")
            kinds[g if g in ROCK_FAMILIES else ""] = kinds.get(g if g in ROCK_FAMILIES else "", 0.0) + w
    if len(entries) < 2 or not kinds:
        return None
    fam = ROCK_FAMILIES[max(kinds, key=kinds.get)]
    bare = tuple(fam[ROCK_FORMS.index("smooth")] if grows(m) else m for m in fam)
    return (fam if any(grows(e[0]) for e in entries) else bare), bare


def rock_rules(climate=None):
    """The rules of a run: the layer's own rock class, then each climate zone's."""
    own = VARIANTS.get("rock") or [(MAT["rock"], 1.0)]
    return [rock_rule(own)] + [rock_rule(z.variants["rock"]) for z in (climate.zones if climate is not None else [])]


def rock_materials(H, box):
    """The materials the rock rule adds to the patch on world box (x0, z0, x1, z1): none where no sculpt reaches it."""
    touches = getattr(H, "touches", None)
    if touches is None or not touches(box):
        return []
    rules = rock_rules(getattr(H, "climate", None))
    if getattr(H, "climate", None) is not None:
        rules = rules[:1] + [r for r, on in zip(rules[1:], H.climate.active) if on]
    return sorted({m for r in rules if r for part in r for m in part})


def rock_look(climate=None):
    """The rock on sculpted faces for the game's quick view (preview.json `rock`): the first rule of the run (one for the whole world: a zone's differs from the next one's only
    where one is a volcano's or snow's), what gives way under a roof (`living`), and the materials of the ground's own looks (a texel of any other is painted)."""
    rule = next((r for r in rock_rules(climate) if r), None)
    own = {e[0] for c in CLASSES for e in VARIANTS.get(c) or [(MAT[c],)]} | {m for z in (climate.zones if climate is not None else []) for m in z.materials()}
    return {"open": list(rule[0]) if rule else None, "bare": list(rule[1]) if rule else [MAT["pad"]] * len(ROCK_FORMS), "own": sorted(own | set(rule[0] + rule[1] if rule else ())),
            "grows": [m for m in range(1023) if living(m)], "weight_max": WEIGHT_MAX, "grade_k": GRADE_K}


CLIMATE = None            # CZ2: the parsed terrain.climate (terrain_climate.parse), or None
_FIXED = None             # the layer's own MATS, captured at the first patch (climate_scope)
PAINT_GROUND = {}         # {class: [[material, weight], ...]}: what a painted biome look is made of where the island's own class is bare
CANOPY_PAINTED = False    # the far forest shows the painted canopy only (vegetation.far_forest off, but a painted layer has one)


def standard_ground(cls, species="oak"):
    """[[material, weight], ...] of surface class cls as an island without a palette has it (the forest: of that species)."""
    if cls == "forest" and SPECIES[species]:
        return [[m, w] for m, w in SPECIES[species]]
    v = _LEGACY["VARIANTS"].get(cls)
    return [[m, w] for m, w, _a in v] if v else [[_LEGACY["MAT"][cls], 1.0]]


def apply_style(style):
    """Reset the constants to today's and apply a style dict (see above). Called in the main process and every pool worker."""
    global TREELINE, TREES_FOREST, TREE_DENSITY, LOD10_MATERIALS, SMALL_PLANTS, AUDIO, AUDIO_AREAS, CLIMATE, _FIXED, PAINT_GROUND, CANOPY_PAINTED
    style = style or {}
    CLIMATE, _FIXED = None, None
    PAINT_GROUND = {c: [[int(m), float(w)] for m, w in v] for c, v in (style.get("paint_ground") or {}).items()}
    CANOPY_PAINTED = style.get("canopy") == "painted"
    SMALL_PLANTS = float(style.get("small_plants", 0.0))
    AUDIO = bool(style.get("audio", False))
    AUDIO_AREAS = []
    for a in style.get("audio_zones") or []:
        z = a["zone"]
        if z != "none" and z not in AUDIO_ZONES:
            raise ValueError("audio zone %r: one of none, %s" % (z, ", ".join(AUDIO_ZONES)))
        AUDIO_AREAS.append((np.asarray(a["poly"], np.float64), -1 if z == "none" else AUDIO_ZONES.index(z)))
    MAT.clear(), MAT.update(_LEGACY["MAT"])
    ALBEDO.clear(), ALBEDO.update(_LEGACY["ALBEDO"])
    VARIANTS.clear(), VARIANTS.update({c: list(v) for c, v in _LEGACY["VARIANTS"].items()})
    TREES_FOREST = dict(_LEGACY["TREES_FOREST"])
    TREELINE = tuple(style["treeline"]) if style.get("treeline") else _LEGACY["TREELINE"]
    TREE_DENSITY = float(style.get("tree_density", 1.0))
    LOD10_MATERIALS = bool(style.get("lod10_materials", False))
    palette = {c: _palette_entries(c, v) for c, v in (style.get("palette") or {}).items()}
    sp = style.get("species") or "oak"
    if sp not in SPECIES:
        raise ValueError("species %r: one of %s" % (sp, ", ".join(SPECIES)))
    if SPECIES[sp] and "forest" not in palette:
        palette["forest"] = _palette_entries("forest", SPECIES[sp])
    for cls, ent in palette.items():
        if cls not in CLASSES:
            raise ValueError("palette class %r: one of %s" % (cls, ", ".join(CLASSES)))
        if len(ent) == 1:
            MAT[cls], ALBEDO[cls] = ent[0][0], _albedo(ent[0][0])
            VARIANTS.pop(cls, None)
        else:
            VARIANTS[cls] = [(m, w, _albedo(m)) for m, w in ent]
    if "forest" in palette:
        TREES_FOREST = tree_mix(palette["forest"])
    MATS.clear(), MAT_ALBEDO.clear()
    for c in CLASSES:
        for m, _p, a in VARIANTS.get(c, [(MAT[c], 1.0, ALBEDO[c])]):
            if m not in MAT_ALBEDO:
                MATS.append(m)
                MAT_ALBEDO[m] = a
    PTYPE[:] = _proj_table()
    if style.get("climate"):                                   # CZ2: after the layer's own palette: the zones inherit what they leave out
        import terrain_climate
        CLIMATE = terrain_climate.parse(style["climate"], sys.modules[__name__])


def lod10_tint(m):
    """Vanilla-style LOD 10 colour of material m: the measured tint around 127 (terrain_gen_materials.json), else neutral."""
    return tuple(material_table().get(m, {}).get("tint") or (127, 127, 127))


_HALF = {}


def tree_half_extents():
    """NameHash -> Model.HalfExtents from the vegetation config (layer bounds)."""
    if not _HALF:
        # Decoding the whole vegetation config takes ~130 s per process, so the few numbers needed are cached on disk
        # (build/cache/veg_half.json, keyed by the file's size + mtime; docs/sync-speed.md).
        st = os.stat(VEG_INFO)
        key = [st.st_size, st.st_mtime_ns]
        cache = os.path.join(WS, "build", "cache", "veg_half.json")
        try:
            c = json.load(open(cache))
            if c["key"] == key:
                _HALF.update({int(k): tuple(v) for k, v in c["half"].items()})
                return _HALF
        except (OSError, ValueError, KeyError):
            pass
        sys.path.insert(0, os.path.join(WS, "tools", "adf"))
        from avadf import AdfFile, decode_instance
        adf = AdfFile.load(VEG_INFO)
        world = decode_instance(adf, adf.instances[0], adf.type_library())
        for o in world["VegetationObjects"]:
            _HALF[o["NameHash"]] = tuple(o["Model"]["HalfExtents"])
        try:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            tmp = "%s.%d.tmp" % (cache, os.getpid())
            json.dump({"key": key, "half": {str(k): list(v) for k, v in _HALF.items()}}, open(tmp, "w"))
            os.replace(tmp, cache)
        except (OSError, TypeError):
            pass
    return _HALF


def pack_rotation(q):
    """Quaternion (x, y, z, w) -> u32 as VegetationSystemPackInstance's packer (0x141e5c8d0): bits 30-31 = index of the
    largest |component| (quaternion negated so it is positive), then the other three in ascending index order at bits
    0, 10, 20 as 10-bit sign-magnitude (0x200 = negative), v = trunc((c + sqrt(1/2)) * sqrt(1/2) * 1022 - 511) in float32
    (constants read from the exe), i.e. ~ c * 511 / sqrt(1/2). Unpack -> pack is identical on all vanilla instances."""
    q = np.asarray(q, float)
    a = np.abs(q).astype(np.float32)
    i, j = (0 if a[0] > a[1] else 1), (2 if a[2] > a[3] else 3)    # the exe's comparison order (ties -> later index)
    big = i if a[i] > a[j] else j
    if q[big] < 0:
        q = -q
    r = big << 30
    h = np.float32(0.70710677)
    for slot, i in enumerate(i for i in range(4) if i != big):
        v = int(((np.float32(q[i]) + h) * h * np.float32(1022.0)) - np.float32(511.0))   # float32 as the exe, cvttss2si
        r |= (min(abs(v), 511) | (0x200 if v < 0 else 0)) << (10 * slot)
    return r


def unpack_rotation(r):
    rest = [i for i in range(4) if i != r >> 30]
    q = np.zeros(4)
    for slot, i in enumerate(rest):
        f = (r >> (10 * slot)) & 0x3ff
        m = (f & 0x1ff) + 0.5 if f & 0x1ff else 0.0                     # bin centre (the packer truncates)
        q[i] = (-1 if f & 0x200 else 1) * m / 511 * math.sqrt(0.5)
    q[r >> 30] = math.sqrt(max(0.0, 1 - float((q * q).sum())))
    return q


def tree_room(H, x, z, box):
    """bool per baked tree at (x, z): True when it keeps TREE_CLEAR_MARGIN m from every clearing (road / rail corridor, building
    site, prop / static cut = Sites.clear), water mask and fully erased paint (layers without trees). The trees are the collision
    near the player (docs/terrain.md "Tree collision comes from the baked tree list"), so a tree whose trunk or crown reaches a
    clearing would block the shoulder invisibly. The probabilistic filters above only test the tree's own point."""
    x, z = np.asarray(x, float), np.asarray(z, float)
    ok = np.ones(len(x), bool)
    if not len(x):
        return ok
    r = TREE_CLEAR_MARGIN
    sites = getattr(H, "sites", None)
    if sites is not None:
        ok &= sites.clear(x, z, margin=r) < 0.01
    waters, paint = getattr(H, "waters", None), getattr(H, "paint", None)
    paint = paint if paint is not None and paint.reach(box) else None
    if waters is None and paint is None:
        return ok
    for a in np.arange(8) * math.pi / 4:
        xo, zo = x + r * math.cos(a), z + r * math.sin(a)
        ho = H(xo, zo)
        if waters is not None:
            ok &= waters.mask(xo, zo, ho) < 0.01
        if paint is not None:
            sh = paint.veg_shares(xo, zo, ho - SEA, np.degrees(np.arctan(_slope(H, xo, zo))), H.seed, box)
            bare = sum((s for k, s in sh if paint.veg(k)["trees"] <= 0), np.zeros(len(x)))
            ok &= bare < 0.99
    return ok


def _slope(H, x, z, e=3.0):
    return np.hypot(H(x + e, z) - H(x - e, z), H(x, z + e) - H(x, z - e)) / (2 * e)


def _drawn(keep, cap, lot):
    """The candidates `keep` thinned to `cap`: those with the smallest `lot` (one draw per candidate). As every draw of _instances / _plants, it
    belongs to the candidate and not to its place among the kept: one plant more or less leaves all the others as they are, so an edit changes
    the plants it reaches and not the whole tile (and what the live copy shows next to it stays, docs/research/LT_live_terrain.md §7)."""
    return np.sort(keep[np.argsort(lot[keep], kind="stable")[:cap]]) if len(keep) > cap else keep


def _pick(hashes, weights, u):
    """One of `hashes` per draw u in [0, 1), by the weights."""
    w = np.cumsum(np.asarray(weights, float))
    return np.asarray(list(hashes), np.uint32)[np.minimum(np.searchsorted(w / w[-1], u, side="right"), len(w) - 1)]


BAKED_OFF = 0.02             # m: how far an instance's height may be off the ground of its baked place before that ground's height is taken


def baked_steps(local, size):
    """The u16 X or Z a file holds for tile-local positions (m) in a tile `size` m wide: steps of size / 65536."""
    return np.minimum((np.asarray(local, float) / size * 65536).astype(np.int64), 65535)


def baked_ground(H, x, z, y, ox, oz, size):
    """(ground height, bool) per instance at (x, z) on ground height `y` of the tile at (ox, oz): the ground under the place the file holds, and
    whether something can stand there (more than 1 m above the sea, the rule of the exact place). A step is 2 mm (small plants) or 8 mm (trees):
    nothing on a slope, but on an upright wall or at the edge of an overhang the ground is somewhere else there (Isla Testa, 2026-12-29: one tree
    0.14 m off on an 88 degree wall failed the whole build). Within BAKED_OFF the exact place's height stays, so other files keep their bytes."""
    g = H(ox + baked_steps(x - ox, size) * (size / 65536), oz + baked_steps(z - oz, size) * (size / 65536))
    off = np.abs(g - y) > BAKED_OFF
    return np.where(off, g, y), ~off | (g - SEA > 1.0)


def _instances(H, ox, oz, size, seed, ridge):
    """World (x, y, z), object hash, packed rotation for one tile; deterministic per tile, each tree by its own candidate's draws (_drawn)."""
    rng = np.random.default_rng([seed, 7, int(ox) - worldlayout.OX, int(oz) - worldlayout.OZ, int(ridge)])
    paint = getattr(H, "paint", None)
    # V1: painted trees above vanilla forest density need a finer candidate grid (g x the candidates, acceptance / g)
    g = max(1.0, 0.9 * paint.max_of("trees", (ox, oz, ox + size, oz + size))) if paint is not None and not ridge else 1.0
    sp = (RIDGE_SPACING if ridge else TREE_SPACING) / math.sqrt(g)
    n = int(size // sp)
    c = (np.arange(n) + 0.5) * sp
    gx, gz = np.meshgrid(ox + c, oz + c)
    x = (gx + rng.uniform(-0.45, 0.45, gx.shape) * sp).ravel()
    z = (gz + rng.uniform(-0.45, 0.45, gz.shape) * sp).ravel()
    x = np.clip(x, ox + 0.05, ox + size - 0.05)
    z = np.clip(z, oz + 0.05, oz + size - 0.05)
    cover = forest_cover(H, x, z, seed)
    h = H(x, z) - SEA
    cl = getattr(H, "climate", None)
    S = cl.shares(x, z) if cl is not None else None
    if ridge:
        # ridge = clearly above its 60 m ring and inside (or right next to) the forest
        ring = np.mean([H(x + 60 * math.cos(a), z + 60 * math.sin(a)) for a in np.arange(8) * math.pi / 4], axis=0) - SEA
        p = np.where((h - ring > 6) & (cover > 0.3), 0.6, 0.0)
        mix, cap = TREES_RIDGE, RIDGE_MAX_PER_TILE
    else:
        e = 3.0
        grad = np.hypot(H(x + e, z) - H(x - e, z), H(x, z + e) - H(x, z - e)) / (2 * e)
        if cl is None:
            open_land = smoothstep(4, 12, h) * (1 - smoothstep(TREELINE[1], TREELINE[1] + 100, h)) * (1 - smoothstep(0.9, 1.3, grad))
        else:                                                  # CZ2: the zones' open-land limits, treeline and factor
            hi = cl.blend(S, cl.tl_hi)
            open_land = (smoothstep(cl.blend(S, cl.op_lo), cl.blend(S, cl.op_hi), h) * (1 - smoothstep(hi, hi + 100, h))
                         * (1 - smoothstep(0.9, 1.3, grad)) * cl.blend(S, cl.open_trees))
        # clumps on the open slopes (vanilla hills: groups on ledges and ridges, scattered singles between): the slope
        # materials spawn near trees there too (957 / 164 / 159 / 65 / 156, docs/terrain.md "Material variety")
        clump = smoothstep(0.05, 0.25, _noise(seed + 303).fbm(x / 45.0 + 19.3, z / 45.0 - 71.9, 3))
        p = np.maximum(cover * 0.9, open_land * (TREE_OPEN + TREE_CLUMP * clump))
        mix, cap = TREES_FOREST, TREE_MAX_PER_TILE
    if TREE_DENSITY != 1.0:
        p = np.minimum(1.0, p * TREE_DENSITY)
    if cl is not None:
        p = np.minimum(1.0, p * cl.blend(S, cl.density))
        mix = {h_: 1.0 for h_ in cl.tree_hashes()}             # (truthiness only: the objects come from the zones' mixes below)
    if g != 1.0:
        p = p / g                                              # the rule keeps its density per m2 on the finer grid
    parts = []
    if paint is not None and paint.reach((ox, oz, ox + size, oz + size)):     # V1: p = (1 - S) p_rule + sum s_i 0.9 trees_i
        e = 3.0
        grad = np.hypot(H(x + e, z) - H(x - e, z), H(x, z + e) - H(x, z - e)) / (2 * e)
        sh = paint.veg_shares(x, z, h, np.degrees(np.arctan(grad)), H.seed, (ox, oz, ox + size, oz + size))
        if sh:
            S = sum(s for _, s in sh)
            if ridge:                                          # ridge trees: only where the painted layers have trees
                p = p * ((1 - S) + sum(s * min(1.0, paint.veg(k)["trees"]) for k, s in sh))
            else:
                parts = [(s * 0.9 * paint.veg(k)["trees"] / g, paint.veg(k)["mix"]) for k, s in sh if paint.veg(k)["trees"] > 0]
                p = p * (1 - S)
                rule_p = p
                p = np.minimum(1.0, p + sum(q for q, _ in parts)) if parts else p
    if not mix and not parts:
        return [], int(len(x))
    if getattr(H, "sites", None) is not None:
        p = p * (H.sites.clear(x, z) < 0.01)                   # no baked trees in building clearings
    if getattr(H, "waters", None) is not None:
        p = p * (H.waters.mask(x, z, h + SEA) < 0.01)          # WVEG: none under water
    keep = np.flatnonzero((rng.random(len(x)) < p) & (h > 1.0))
    lot, kind, yaw, tilt, ta = rng.random((5, len(x)))
    keep = _drawn(keep, cap, lot)
    if cl is not None:                                         # CZ2: a zone by its share at the tree, then that zone's mix
        obj = cl.pick_trees(cl.pick(x[keep], z[keep]), kind[keep], ridge)
        some = obj != 0
        keep, obj = keep[some], obj[some]
    elif mix:
        obj = _pick(mix, list(mix.values()), kind[keep])
    else:
        obj = np.zeros(len(keep), np.uint32)
    if parts:                                                  # V1: whose tree each one is, by the share of p (own generator)
        r2 = np.random.default_rng([seed, 13, int(ox) - worldlayout.OX, int(oz) - worldlayout.OZ])
        P = np.stack([rule_p[keep] if mix else np.zeros(len(keep))] + [q[keep] for q, _ in parts], -1)
        cum = np.cumsum(P, -1) / np.maximum(P.sum(-1, keepdims=True), 1e-12)
        whose, kind = r2.random((2, len(x)))
        src = (whose[keep][:, None] > cum).sum(-1)
        for n, (_, m) in enumerate(parts, 1):
            sel = np.flatnonzero(src == n)
            if len(sel):
                obj[sel] = _pick(m, list(m.values()), kind[keep[sel]])
    ok = tree_room(H, x[keep], z[keep], (ox, oz, ox + size, oz + size))
    ground, stands = baked_ground(H, x[keep], z[keep], h[keep] + SEA, ox, oz, size)
    ok &= stands
    yaw, tilt, ta = yaw[keep] * 2 * math.pi, np.radians(tilt[keep] * 3), ta[keep] * 2 * math.pi
    out = []
    for k, i in enumerate(keep):
        if not ok[k]:
            continue
        # yaw about Y, then a small tilt about a horizontal axis: q = tilt * yaw
        qy = np.array([0, math.sin(yaw[k] / 2), 0, math.cos(yaw[k] / 2)])
        ax = (math.cos(ta[k]), 0.0, math.sin(ta[k]))
        s = math.sin(tilt[k] / 2)
        qt = np.array([ax[0] * s, 0, ax[2] * s, math.cos(tilt[k] / 2)])
        q = _qmul(qt, qy)
        out.append((float(x[i]), float(ground[k]) - 0.2, float(z[i]), int(obj[k]), pack_rotation(q)))
    return out, int(len(x))


def _qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return np.array([aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
                     aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz])


def build_tree_layer(idp, H, seed, proto):
    """Fill InstanceDataPatch `idp` (PatchX/Z/Lod already set: LOD 9 tile = mid-range trees, LOD 11 tile = ridge trees).
    `proto` = any decoded template instance (avadf Struct: its type and raw bytes give the field layout)."""
    size = 128 << (idp["PatchLod"] - 7)
    ox, oz = worldlayout.patch_origin(idp["PatchX"], idp["PatchZ"], size)
    ridge = idp["PatchLod"] == 11
    pts, ncand = _instances(H, ox, oz, size, seed, ridge)
    layers = [L for L in idp["InstanceDataLayers"] if L["Name"] == TREE_LAYER]
    assert len(idp["InstanceDataLayers"]) == 1 and layers, "template tree layer"
    L = layers[0]
    n = _set_instances(L, pts, ox, oz, size, proto)
    st = L["VegetationDebugData"]["Stats"]
    st["IsRidge"] = int(ridge)
    if ridge:
        st["NumOnRidges"] = n
        st["NumCulledByThinout"] = ncand - n
    return n


def _set_instances(L, pts, ox, oz, size, proto):
    """Replace the instances of InstanceDataLayer `L` by `pts` (world x, y, z, NameHash, packed rotation) of the tile at (ox, oz),
    `size` m wide: tile-local u16 X/Z, u24 Y, layer bounds widened by the object size, Stats zeroed except NumInstances."""
    half = tree_half_extents()
    insts, lo, hi = [], [1e5, 1e5, 1e5], [-1e5, -1e5, -1e5]
    at = np.array([(p[0] - ox, p[2] - oz) for p in pts]).reshape(-1, 2)
    for (x, y, z, obj, rot), (sx, sz) in zip(pts, baked_steps(at, size).tolist()):
        lx, lz = x - ox, z - oz
        e = Struct(proto.type, proto, raw=proto.raw)
        e.update({"X": sx, "Z": sz,
                  "Y": int(round(y * 4096)) & 0xFFFFFF, "ZoneIndex": 0, "IsPlanted": 0, "IsDestroyed": 0, "Rotation": rot,
                  "Color_R": 127, "Color_G": 127, "Color_B": 127, "NameHash": obj})
        insts.append(e)
        hx, hy, hz = half[obj]
        r = max(hx, hz) * 1.5
        lo = [min(lo[0], lx - r), min(lo[1], y - 8.0), min(lo[2], lz - r)]
        hi = [max(hi[0], lx + r), max(hi[1], y + 2 * hy + 2), max(hi[2], lz + r)]
    old = L["Instances"]
    L["Instances"] = Array(old.type, insts, own_storage=old.own_storage or bool(insts))
    lo, hi = (lo, hi) if insts else ([1e5] * 3, [-1e5] * 3)
    L["BoundingMin"][:], L["BoundingMax"][:] = [float(v) for v in lo], [float(v) for v in hi]
    st = L["VegetationDebugData"]["Stats"]
    for k in st:
        st[k] = 0
    st["NumInstances"] = len(insts)
    return len(insts)


# ---------------------------------------------------------------- baked small plants (LOD 9 InstanceDataPatch, docs/terrain.md)
# Vanilla LOD 9 files carry 16 InstanceDataPatch blocks (LOD 7 tiles, 128 m), two layers each: 779591004 = the objects of model
# channel 9 (billboard layer 3, 60-450 m) and 1597888816 = channel 6 (billboard layer 2, 40-300 m). A baked instance is one of the
# channel's objects in the vegetation set of the ground material under it; the near models (<= 100 m / 60 m) are generated on the
# GPU from the same sets, the billboards beyond come from these. Measured on 96 vanilla tiles: 10,105 of 10,106 baked hashes are in
# the channel 9 / 6 sets of the materials present; count = 0.33 per m2 x the sets' filled share (slots of 512 over the 8 variations).
SMALL_LAYERS = ((1597888816, 6), (779591004, 9))      # (layer name hash, channel)
SMALL_PLANTS = 0.0           # density factor, 0 = none (today's files carry no LOD 9 instance blocks); style "small_plants"
PLANT_SPACING = 1.75         # candidate grid (m): 0.33 candidates per m2 at factor 1, acceptance = the slot being filled
PLANT_LATTICE = 4.0          # material lookup grid (m); the near sampler reads the duplex at 2.67 m texels
PLANT_MAX_PER_TILE = 1500    # vanilla (96-tile sample) max 1,135 per 128 m tile; stay near proven counts
PLANT_MAX_PER_FILE = 11550   # V1: the largest vanilla LOD 9 file seen (16 tiles x 2 layers could hold 48,000; DMR / memory)
PLANT_TILT_MAX = 30.0        # deg, uniform: vanilla's median tilt is 16 deg (billboards ignore it, the models up close do not)
_PLANTS = {}


def plant_slots(mat, ch):
    """512 NameHashes (-1 = empty) of material `mat`'s channel `ch` over its 8 variations (terrain_gen_plants.json)."""
    key = (mat, ch)
    if key not in _PLANTS:
        import terrain_gen_vegetation
        row = terrain_gen_vegetation.load()["plants"].get(str(mat), {}).get(str(ch), {})
        a = np.full(512, -1, np.int64)
        k = 0
        for h, n in row.items():
            a[k:k + n] = int(h)
            k += n
        _PLANTS[key] = a
    return _PLANTS[key]


def plant_room(H, x, z, hgt):
    """bool per small plant at (x, z) on ground height hgt (world m): the filters _plants applies after its density draw (outside building and
    corridor clearings: sites.clear < 0.01; not under water: waters.mask < 0.01, WVEG; more than 1 m above the sea). The live roads' vegetation
    worker (lt_ground.veg_blocks) clears a baked plant with it."""
    ok = np.asarray(hgt, float) - SEA > 1.0
    if getattr(H, "sites", None) is not None:
        ok &= H.sites.clear(x, z) < 0.01
    if getattr(H, "waters", None) is not None:
        ok &= H.waters.mask(x, z, hgt) < 0.01
    return ok


def _plant_ground(H, ox, oz, size):
    """The ground material the small plants of the tile at (ox, oz) stand on, on a coarse lattice, as build_patch classifies it (class memberships -> material weights -> strongest)."""
    m = int(math.ceil(size / PLANT_LATTICE))
    lc = (np.arange(m) + 0.5) * (size / m)
    lx, lz = np.meshgrid(ox + lc, oz + lc)
    eps = 1.0
    hx = H(lx + eps, lz) - H(lx - eps, lz)
    hz = H(lx, lz + eps) - H(lx, lz - eps)
    ny = 2 * eps / np.sqrt(hx * hx + hz * hz + 4 * eps * eps)
    cover = forest_cover(H, lx, lz, H.seed)
    lh = H(lx, lz) - SEA
    mem = memberships(lh, ny, cover, lx, lz, H.seed, getattr(H, "sites", None), getattr(H, "waters", None), getattr(H, "coast", None))
    return np.array(MATS, np.int64)[painted_weights(H, mem, lx, lz, lh, ny).argmax(-1)]


def _plants(H, ox, oz, size, seed, ch, mat=None):
    """(x, y, z, NameHash, rotation) of the baked channel-`ch` small plants of the tile at (ox, oz), `size` m wide. mat: `_plant_ground` of the tile, the same for both channels."""
    mat = _plant_ground(H, ox, oz, size) if mat is None else mat
    rng = np.random.default_rng([seed, 11, int(ox) - worldlayout.OX, int(oz) - worldlayout.OZ, ch])
    dens = max(SMALL_PLANTS, 0.0)
    paint = getattr(H, "paint", None)
    box = (ox, oz, ox + size, oz + size)
    g = max(1.0, dens, paint.max_of("plants", box) if paint is not None else 0.0)     # V1: painted plants up to 3
    sp = PLANT_SPACING / math.sqrt(g)
    keep_p = min(1.0, dens)
    n = int(size // sp)
    c = (np.arange(n) + 0.5) * sp
    gx, gz = np.meshgrid(ox + c, oz + c)
    x = np.clip((gx + rng.uniform(-0.45, 0.45, gx.shape) * sp).ravel(), ox + 0.05, ox + size - 0.05)
    z = np.clip((gz + rng.uniform(-0.45, 0.45, gz.shape) * sp).ravel(), oz + 0.05, oz + size - 0.05)
    m, eps = len(mat), 1.0
    ci = np.minimum(((x - ox) / (size / m)).astype(int), m - 1)
    cj = np.minimum(((z - oz) / (size / m)).astype(int), m - 1)
    cm = mat[cj, ci]
    tab = {int(v): plant_slots(int(v), ch) for v in np.unique(cm)}
    hsh = np.array([tab[int(v)][r] for v, r in zip(cm, rng.integers(0, 512, len(x)))], np.int64)
    hgt = H(x, z)
    if paint is not None and paint.reach(box):                 # V1: density (1 - S) rule + sum s_i plants_i, on a grid for g
        hc = hgt - SEA
        gr = np.hypot(H(x + eps, z) - H(x - eps, z), H(x, z + eps) - H(x, z - eps)) / (2 * eps)
        sh = paint.veg_shares(x, z, hc, np.degrees(np.arctan(gr)), H.seed, box)
        if sh or g != max(1.0, dens):
            S = sum(s for _, s in sh) if sh else 0
            keep_p = (dens * (1 - S) + sum(s * paint.veg(k)["plants"] for k, s in sh)) / g
    p = np.where(hsh >= 0, keep_p, 0.0) * plant_room(H, x, z, hgt)         # none in clearings, under water or at the sea
    keep = np.flatnonzero(rng.random(len(x)) < p)
    lot, yaw, tilt, ta = rng.random((4, len(x)))
    keep = _drawn(keep, PLANT_MAX_PER_TILE, lot)
    ground, stands = baked_ground(H, x[keep], z[keep], hgt[keep], ox, oz, size)
    keep, ground = keep[stands], ground[stands]
    yaw, tilt, ta = yaw[keep] * 2 * math.pi, np.radians(tilt[keep] * PLANT_TILT_MAX), ta[keep] * 2 * math.pi
    out = []
    for k, i in enumerate(keep):
        qy = np.array([0, math.sin(yaw[k] / 2), 0, math.cos(yaw[k] / 2)])
        s = math.sin(tilt[k] / 2)
        qt = np.array([math.cos(ta[k]) * s, 0, math.sin(ta[k]) * s, math.cos(tilt[k] / 2)])
        out.append((float(x[i]), float(ground[k]), float(z[i]), int(hsh[i]), pack_rotation(_qmul(qt, qy))))
    return out


def plant_lists(idp, H, seed):
    """[(layer, instances)] of the two small-plant layers of InstanceDataPatch `idp` (a LOD 7 tile; PatchX/Z already set)."""
    ox, oz = worldlayout.patch_origin(idp["PatchX"], idp["PatchZ"], 128)
    out, mat = [], _plant_ground(H, ox, oz, 128)
    for L in idp["InstanceDataLayers"]:
        ch = dict(SMALL_LAYERS).get(L["Name"])
        assert ch is not None, "template plant layer %r" % L["Name"]
        out.append((L, _plants(H, ox, oz, 128, seed, ch, mat)))
    return out


def fill_plant_tiles(tiles, H, seed, px, pz):
    """Fill the 16 InstanceDataPatch values of a LOD 9 file (the template's, decoded): moved from its patch to (px, pz), the two small-plant layers baked and capped per file.
    Returns (the instance count, what DynamicMemoryRequirements has to grow by)."""
    assert len(tiles) == 16, "LOD 9 template must hold 16 InstanceDataPatch blocks"
    proto = next(L["Instances"][0] for t in tiles for L in t["InstanceDataLayers"] if L["Instances"])
    for idp in tiles:                                          # the template's own tile order, shifted from its patch (12, 44 -> 4 tiles per side) to this one
        idp["PatchLod"] = 7
        idp["PatchX"], idp["PatchZ"] = 4 * px + idp["PatchX"] % 4, 4 * pz + idp["PatchZ"] % 4
    n_template = sum(len(L["Instances"]) for idp in tiles for L in idp["InstanceDataLayers"])
    lists = cap_plants([(idp, plant_lists(idp, H, seed)) for idp in tiles], PLANT_MAX_PER_FILE, seed, px, pz)
    n = sum(_set_instances(L, pts, *worldlayout.patch_origin(idp["PatchX"], idp["PatchZ"], 128), 128, proto) for idp, ls in lists for L, pts in ls)
    # Dynamic blocks are allocated from DynamicMemoryRequirements: vanilla LOD 9 files have sum(MemoryType 1 MemorySize) + 64..168
    # (instance blocks ~37 B per instance + the audio block); the template's value already covers its own 16 blocks, so grow it
    # by 64 B (24 B runtime instance + 37 B block + slack) for every instance beyond the template's.
    return n, 64 * max(0, n - n_template)


def cap_plants(lists, cap, seed, px, pz):
    """Thin [(idp, [(layer, instances)])] of one LOD 9 file to at most `cap` instances in all (each list by the same factor, a
    deterministic random subset by a draw of each plant's own place, as _drawn); unchanged when within the cap."""
    total = sum(len(pts) for _, ls in lists for _, pts in ls)
    if total <= cap:
        return lists
    a, b, c = (int(v) | 1 for v in np.random.default_rng([seed, 17, px, pz]).integers(0, 1 << 63, 3))
    f = cap / total
    out = []
    for idp, ls in lists:
        row = []
        for L, pts in ls:
            k = int(len(pts) * f)
            at = np.array([(p[0], p[2]) for p in pts], np.float64).reshape(-1, 2).view(np.uint64)
            lot = (at[:, 0] * np.uint64(a)) ^ (at[:, 1] * np.uint64(b))          # (products wrap: a hash of the place)
            lot = (lot ^ (lot >> np.uint64(31))) * np.uint64(c)
            row.append((L, [pts[i] for i in _drawn(np.arange(len(pts)), k, lot)]))
        out.append((idp, row))
    return out


# World audio zones (T5; docs/terrain.md "World audio zones", docs/research/T5_audio_zones.md): every vanilla LOD 9 file ends with a
# WorldAudioPatchData block, sample points per (128 m cell, zone) that NWorldAudioSystem (patch map "WorldAudioPatch") sums round
# the listener into the ambient loops of climate/audio_layers.worldaudioinfo_xmlc (AUDIO_ZONES = its Zones, index = ZoneIndex).
# Off by default (today's patches have no block, so the island has no ambient bed); style "audio" turns it on.
AUDIO = False
AUDIO_AREAS = []             # [(world polygon (n, 2), zone index or -1 = silence)] of the layer's audio_zone entities, later wins
AUDIO_ZONES = ("sea", "pavement", "beach_sand", "cliff", "mountain", "grass", "shrub", "forest_leaf", "forest_conifer",
               "pastoral_hayfield", "pastoral_sunflower", "meadow", "snow", "bavarium", "snow_forest", "volcano", "forest_dead", "lake",
               "vineyard")
# per-point depth (m subtracted from the listener distance by AddPositionSimd): vanilla's median per zone (cell 6,7 + 128 patches;
# no physical rule found: near-constant per zone), sea 4.0; zones not in the sample take 0.1
AUDIO_DEPTH = {0: 4.0, 1: 0.01, 2: 0.015, 3: 0.01, 4: 0.12, 5: 0.03, 6: 0.15, 7: 0.15, 8: 0.15, 9: 0.03, 10: 0.005}
AUDIO_STEP = (6.0, 16.0)     # m: land samples (the settings' SampleStepSize) and sea samples (vanilla ~70 per 128 m cell)
AUDIO_WET = 0.5              # m under sea level: ground deeper than this is sea (points at Y 1024), else its material's zone


def _in_poly(poly, x, z):
    inside = np.zeros(x.shape, bool)
    for (ax, az), (bx, bz) in zip(poly, np.roll(poly, -1, 0)):
        inside ^= ((az > z) != (bz > z)) & (x < (bx - ax) * (z - az) / np.where(bz != az, bz - az, 1e-12) + ax)
    return inside


def audio_samples(H, ox, oz, size, seed):
    """[(cell index (row-major, x fastest), zone, x, y, z, depth)] arrays of a LOD 9 patch: jittered 6 m samples on land, 16 m at sea
    (Y = sea level), the zone of the strongest ground material there (terrain_gen_materials.json `audio`), then the audio_zone areas."""
    rng = np.random.default_rng([int(seed), int(ox) - worldlayout.OX, int(oz) - worldlayout.OZ, 7])
    pts = []
    for step, wet in ((AUDIO_STEP[0], False), (AUDIO_STEP[1], True)):
        n = int(size // step)
        c = (np.arange(n) + 0.5) * step
        gx, gz = np.meshgrid(ox + c, oz + c)
        x = np.clip((gx + rng.uniform(-0.45, 0.45, gx.shape) * step).ravel(), ox + 0.01, ox + size - 0.01)
        z = np.clip((gz + rng.uniform(-0.45, 0.45, gz.shape) * step).ravel(), oz + 0.01, oz + size - 0.01)
        h = H(x, z) - SEA
        keep = (h < -AUDIO_WET) if wet else (h >= -AUDIO_WET)
        pts.append((x[keep], z[keep], h[keep], wet))
    (lx, lz, lh, _), (sx, sz, sh, _) = pts
    eps = 1.0
    ny = 2 * eps / np.sqrt((H(lx + eps, lz) - H(lx - eps, lz)) ** 2 + (H(lx, lz + eps) - H(lx, lz - eps)) ** 2 + 4 * eps * eps)
    mem = memberships(lh, ny, forest_cover(H, lx, lz, H.seed), lx, lz, H.seed, getattr(H, "sites", None), None,
                      getattr(H, "coast", None))   # (a lake bed is not "sea" here)
    mat = np.array(MATS, np.int64)[painted_weights(H, mem, lx, lz, lh, ny).argmax(-1)] if len(lx) else np.zeros(0, np.int64)
    tab = material_table()
    zl = np.array([AUDIO_ZONES.index(tab[int(m)].get("audio") or "mountain") for m in mat], np.int64)
    x = np.concatenate([lx, sx])
    z = np.concatenate([lz, sz])
    y = np.concatenate([lh + SEA, np.full(len(sx), SEA)])
    zone = np.concatenate([zl, np.zeros(len(sx), np.int64)])
    for poly, zi in AUDIO_AREAS:
        zone = np.where(_in_poly(poly, x, z), zi, zone)
    keep = zone >= 0
    x, y, z, zone = x[keep], y[keep], z[keep], zone[keep]
    depth = np.array([AUDIO_DEPTH.get(int(k), 0.1) for k in zone])
    cell = np.minimum(((z - oz) // (size / 4)).astype(int), 3) * 4 + np.minimum(((x - ox) // (size / 4)).astype(int), 3)
    return cell, zone, x, y, z, depth


def build_audio(types, lib, H, px, pz, seed):
    """WorldAudioPatchData value of LOD 9 patch (px, pz): one entry per (cell, zone), sorted by cell then zone; points as SoA blocks of
    4 (x4 y4 z4 depth4), padded to a multiple of 4 with the last point; bounds = the points' min / max (vanilla: tight)."""
    t = next(t for t in types if t.name == "WorldAudioPatchData")        # the template carries the type, not the block
    arr_t = lib[t.members[0].type_hash]
    ent_t = lib[arr_t.element_hash]
    pts_t = lib[next(m.type_hash for m in ent_t.members if m.name == "Points")]
    size = 512.0
    ox, oz = worldlayout.patch_origin(px, pz, size)
    cell, zone, x, y, z, depth = audio_samples(H, ox, oz, size, seed)
    entries = []
    for c in range(16):
        for k in sorted(set(zone[cell == c].tolist())):
            m = (cell == c) & (zone == k)
            P = np.stack([x[m], y[m], z[m], depth[m]], -1)
            pad = -len(P) % 4
            if pad:
                P = np.concatenate([P, np.repeat(P[-1:], pad, 0)])
            soa = P.reshape(-1, 4, 4).transpose(0, 2, 1).reshape(-1).astype(np.float32)
            e = {"Points": Array(pts_t, [float(v) for v in soa]), "ZoneIndex": int(k),
                 "MinBounds": [float(v) for v in P[:, :3].min(0).astype(np.float32)],
                 "MaxBounds": [float(v) for v in P[:, :3].max(0).astype(np.float32)]}
            entries.append(Struct(ent_t, {mm.name: e[mm.name] for mm in ent_t.members}))
    return Struct(t, {"ZoneData": Array(arr_t, entries)}), sum(len(e["Points"]) // 4 for e in entries)


class climate_scope:
    """CZ2: for the length of one patch the climate loads the zones its box touches and MATS holds the layer's materials plus theirs
    (a patch in one zone carries that zone's materials only; every per-texel array scales with len(MATS)). No climate: nothing happens.
    Also the start of a patch for the coast windows, with or without a climate (terrain_coast.Coast.begin_patch)."""

    def __init__(self, H, lod, px, pz):
        self.cl, self.key = getattr(H, "climate", None), (lod, px, pz)
        self.coasts = [c for c in (getattr(H, "coast", None), getattr(H, "coast_boxes", None)) if c is not None]

    def __enter__(self):
        global _FIXED
        lod, px, pz = self.key
        size = 512 * 2 ** (lod - 9)
        ox, oz = worldlayout.patch_origin(px, pz, size)
        for c in self.coasts:
            c.begin_patch(ox - 8.0, oz - 8.0, ox + size + 8.0, oz + size + 8.0)
        if self.cl is None:
            return self
        m = CLIMATE_MARGIN[lod]
        self.cl.begin((ox - m, oz - m, ox + size + m, oz + size + m))
        if _FIXED is None:
            _FIXED = list(MATS)
        self.saved = list(MATS)
        MATS[:] = self.cl.materials(_FIXED)
        return self

    def __exit__(self, *exc):
        if self.cl is not None:
            MATS[:] = self.saved
            self.cl.end()
        return False


def write_patch(out_dir, lod, px, pz, H, grid, forest=True, seed=1, soft=True, trees=True, mix_all=False, split=None):
    """One patch as a file, on the layer's own mesh (no ladder): (path, stats). The kernels build it (native_patch.whole_build)."""
    a = {"out": out_dir, "grid": grid, "forest": forest, "seed": seed, "soft": soft, "trees": trees, "mix_all": mix_all}
    return native_patch.whole_build(a, lod, px, pz, H, split, ladder=False)[:2]


def patch_material(lod, px, pz, H, a, box=None):
    """LT-5 live ground: the LOD 9 TerrainMaterialDuplexTexture of patch (px, pz) as write_patch would make it for run `a` (prepare())
    on H, without the file: (raw u32 [h, w] before the 4-key limit, normal (the atlas normal the limit judges), atlas (aw, ah)).
    limit_cell_keys(raw, normal)[0] is the file's map. box = (x0, z0, x1, z1) world: only the quads whose texels reach it get their classes (the costly part); the others come
    back as 0 (the caller merges into its own raw map of the patch)."""
    assert lod == 9, "patch_material: LOD 9 only"
    return native_patch.material(a, lod, px, pz, H, box)


# ---------------------------------------------------------------- per-patch cache and parallel runs
# docs/sync-speed.md "Cache keys". A patch is a pure function of (the generator's code, template patches, vanilla data files, options, and the
# heightmap pixels, sites, paint, water boxes, folds and climate raster within reach of its box). A key hashes exactly those, in two parts:
# `patch_inputs` (the options and the data within CACHE_MARGIN of the box, widened by what the coast windows see) and `tool_digest` (the code).
# The entry's file name carries both parts (`patch_09_12_44.<inputs>.<digest>.streampatch`), so a refactor that is proved byte-equal can be
# re-keyed by renaming (tools/editor/cachekeys.py rebless) and the check can tell "same data, other code" from "other data".
# CACHE_MARGIN = how far outside its box a patch may read: tools/editor/cache_reach.py measures it with a recording H on the corpus
# (build/reports/opt-OP-3.md), --directions slope included: LOD 9 reaches 39.3 m (the mesher's 32 m ring of rim squares, Newton along sloped
# directions; the margin used to be 32), LOD 10 8 m, LOD 11 12 m, LOD 12 58.8 m (the ridge-tree ring). Used: 2.4x / 4x / 2.7x / 2.2x, and
# LOD 9 above the 64 m a vertex can be displaced (terrain_mesh.DISP_RANGE).
CACHE_MARGIN = {9: 96.0, 10: 32.0, 11: 32.0, 12: 128.0}
# The zones a patch's climate loads (climate_scope) are chosen from this margin: it decides MATS and so the bytes, which the key's margin must
# never do. Fixed at the values the reference was made with; the key's margin may grow past it, never fall below (test_cache_keys).
CLIMATE_MARGIN = {9: 32.0, 10: 32.0, 11: 32.0, 12: 96.0}
# S3D: how far outside its box a 3D sculpt can change a patch. LOD 10-12 mesh a sculpt with the LOD 9 mesher on the world shrunk to 1 : 2^(LOD - 9) at most
# (crates/mesher far.rs): FAR_REACH m there (a cell of the coarsest grid mirrored across the border, and the mesher's FINE), and it reads the ground as far as a
# LOD 9 patch does (CACHE_MARGIN[9]) there.
FAR_REACH = 64.0 + 14.0
SCULPT_MARGIN = {9: CACHE_MARGIN[9], **{lod: FAR_REACH * 2 ** (lod - 9) for lod in (10, 11, 12)}}
SCULPT_GROUND = {lod: max(CACHE_MARGIN[lod], CACHE_MARGIN[9] * 2 ** (lod - 9)) for lod in (9, 10, 11, 12)}
CACHE_KEEP = 3          # versions kept per patch (undo / redo of an edit hits the cache)
WORKER_GB = 0.5         # a pool worker's peak, for OP-5's memory limit of --jobs 0 (the runner process is one, at about 1 GB)
TOOLS = os.path.normpath(os.path.join(WS, "tools"))
KEY_VERSION = 3         # the recipe of tool_digest / patch_inputs: bump it when either changes what it hashes
TAG = 20                # hex digits of each key part in an entry's file name
# Imports that sit in a function the generator never calls while making a patch (the builder's or a data tool's), so the code behind them is not an
# input: terrain_waters.spec_boxes -> terrain_gen_water (the maps step's water spec, with the whole location-clone tool chain behind it) and the two
# veg_sets readers that build terrain_gen_materials.json / the vegetation info (their output files are hashed below). test_cache_keys checks on the
# corpus that no module is loaded outside the closure, so a cut that becomes wrong fails there.
DIGEST_CUTS = {("terrain_waters", "terrain_gen_water"), ("terrain_gen_materials", "veg_sets"), ("terrain_gen_vegetation", "veg_sets")}


def tool_digest():
    """What the bytes of a patch can depend on besides its inputs, as one hex string (OP-3a): the normalised AST of every module the generator can
    import (srckey.closure: a static scan of the import statements, so terrain_physics, earth_vec and every lazily imported module count whether or not
    this process has loaded them yet; no comments, docstrings, absolute paths or line endings), the Rust sources of the kernels its native*.py modules call,
    the fan switch (env JC3_FANS, read at import: not in the source) and the template patches and vanilla data files by content. The world layout is
    an input, not code: patch_inputs hashes its values (worldlayout.py is out as a file, so editing its maps / PDA / navmesh parameters does not throw
    away a 21,760-patch cache). So the digest is the same in every project, and a corpus stamp (cachekeys.py) is a statement about it."""
    import srckey
    import terrain_mesh_adaptive as tma
    import terrain_physics
    h = hashlib.sha1(b"tool_digest %d\n" % KEY_VERSION)
    h.update(srckey.closure_digest([os.path.join(TOOLS, "re", "terrain_gen.py")], skip=("worldlayout", "srckey"), cut=DIGEST_CUTS)[0].encode())
    h.update(b"fans=" + repr(bool(tma.FANS)).encode())
    h.update(b"ptype=" + hashlib.sha1(_proj_table().tobytes()).hexdigest().encode())       # the table in use: _proj_table falls back silently when its file is missing
    for f in sorted(os.path.join(TEMPLATE_DIR, t + ".streampatch") for t in TEMPLATES.values()) + [HEIGHTFIELD, VEG_INFO, terrain_physics.PACK_TEMPLATE, os.path.join(TOOLS, "re", "terrain_gen_materials.json"), os.path.join(TOOLS, "re", "terrain_gen_plants.json")]:
        h.update(os.path.basename(f).encode() + srckey.file_sha1(f).encode())
    return h.hexdigest()


_LAYOUT = {}


def layout_sig():
    """The world layout's values a patch can depend on (where patch (px, pz) lies, the extent), as text; memoised per layout."""
    env = worldlayout.env()
    if env not in _LAYOUT:
        _LAYOUT[env] = repr((worldlayout.SIZE, worldlayout.OX, worldlayout.OZ, worldlayout.patch_origin(1, 2, 512), worldlayout.patch_origin(3, 1, 4096),
                             worldlayout.world_box(), worldlayout.cell_origin(2, 5), worldlayout.VANILLA_MAPS))
    return _LAYOUT[env]


def key_pad(H):
    """Metres beyond the key's box that the coast windows can see (OP-3f). Coast.dist answers from water `pad` away; Coast.river_bed / bank / kind_dist, which
    a climate zone with bank or bed asks for, from `kpad` away (2 x PROBE more: the widest point of a water body is looked for round each node). 0: no coast."""
    cl = getattr(H, "climate", None)
    kind = cl is not None and bool(getattr(cl, "has_bank", False) or getattr(cl, "has_bed", False))
    pad = 0.0
    for name in ("coast", "coast_boxes"):
        c = getattr(H, name, None)
        if c is not None:
            pad = max(pad, c.kpad if kind and name == "coast" else c.pad)
    return pad


def sculpt_reach(H, lod, px, pz):
    """S3D: the digest of the layer's 3D sculpt when a stroke lies within SCULPT_MARGIN of the patch, else "": what decides that the patch is built over the sculpt
    (`sculpt_groups`) and that its key holds it (`patch_inputs`)."""
    digest = getattr(H, "sculpt3d_digest", None)
    if digest is None:
        return ""
    size, m = 512 * 2 ** (lod - 9), SCULPT_MARGIN[lod]
    ox, oz = worldlayout.patch_origin(px, pz, size)
    return digest((ox - m, oz - m, ox + size + m, oz + size + m))


def key_reach(H, lod):
    """The farthest (m) from its box that `patch_inputs` hashes heights for a patch of this LOD."""
    return (SCULPT_GROUND if getattr(H, "sculpt3d_digest", None) else CACHE_MARGIN)[lod] + key_pad(H)


def patch_inputs(H, lod, px, pz, flags):
    """The data half of a patch's key (20 hex digits), or None when the heightfield has no region digest (procedural island): the options, and the heightmap
    pixels, sites, paint, water boxes, folds and climate raster within CACHE_MARGIN of the box. The coast reads water further out than that
    (`key_pad`), so the heights and the water boxes are hashed over the box widened by it: a node `pad` inside a coast window sees all the water that matters."""
    if not hasattr(H, "region_digest"):
        return None
    size = 512 * 2 ** (lod - 9)
    ox, oz = worldlayout.patch_origin(px, pz, size)
    m = CACHE_MARGIN[lod]
    box = (ox - m, oz - m, ox + size + m, oz + size + m)
    s3d = sculpt_reach(H, lod, px, pz)
    # (the ground a sculpted patch is meshed on: the heights and the folds, whose column top the far LODs take)
    g = SCULPT_GROUND[lod] if s3d else m
    ground = (ox - g, oz - g, ox + size + g, oz + size + g)
    pad = key_pad(H)
    wide = ground if not pad else (ground[0] - pad, ground[1] - pad, ground[2] + pad, ground[3] + pad)
    h = hashlib.sha1(b"patch_inputs %d\n" % KEY_VERSION)
    h.update(repr((lod, px, pz, flags, H.seed, os.path.splitext(H.path)[1])).encode() + layout_sig().encode())
    h.update(H.region_digest(*wide).encode())
    sites = getattr(H, "sites", None)
    h.update(sites.digest(box).encode() if sites is not None else b"-")
    paint = getattr(H, "paint", None)
    if paint is not None:                                      # M1: only patches a stroke can reach change their key
        h.update(b"paint" + paint.digest(box).encode())
    waters = getattr(H, "waters", None)
    if waters is not None and waters.digest(wide):            # WVEG: only patches a water box reaches (the coast windows see boxes `pad` further out)
        h.update(b"waters" + waters.digest(wide).encode())
    if getattr(H, "cliffs_digest", None) and H.cliffs_digest(ground):    # T6c: only patches a fold reaches
        h.update(b"cliffs" + H.cliffs_digest(ground).encode())
    if s3d:                                                    # S3D: only patches a stroke reaches
        h.update(b"sculpt3d" + s3d.encode())
    climate = getattr(H, "climate", None)
    if climate is not None:                                    # CZ2: the raster values the patch reads
        h.update(b"climate" + climate.digest(box).encode())
    return h.hexdigest()[:TAG]


def patch_key(H, digest, lod, px, pz, flags):
    """Cache key of one patch: `<inputs>.<digest>` (TAG hex digits each), or None when the heightfield has no region digest (procedural island)."""
    inputs = patch_inputs(H, lod, px, pz, flags)
    return None if inputs is None else f"{inputs}.{digest[:TAG]}"


_W = {}      # per-process state of the pool workers


def make_heightfield(a):
    H = heightfield(a["cx"], a["cz"], a["seed"], a["spike"], a["heightmap"], a["hm_range"], **a.get("extent", {}))
    if a["sites"]:
        import terrain_sites
        H.sites = terrain_sites.Sites(a["sites"])
    if a.get("paint"):                                         # M1: painted ground materials (after apply_style: MATS grows)
        import terrain_paint
        H.paint = terrain_paint.Paint(a["paint"])
    if a.get("waters"):                                        # WVEG: lakes / rivers clear the vegetation under them
        import terrain_waters
        H.waters = terrain_waters.Waters(a["waters"])
    beach = (a.get("style") or {}).get("beach")
    if beach:                                                  # EF: terrain.beach "coast": sand only near the water (terrain_coast.py)
        import terrain_coast
        H.coast = terrain_coast.Coast(H, beach.get("reach", 24.0))
    if CLIMATE is not None:                                    # CZ2: terrain.climate (terrain_climate.py)
        import terrain_climate
        H.climate = terrain_climate.Climate(CLIMATE, sys.modules[__name__])
        if H.climate.has_bank and beach and getattr(H, "waters", None) is not None:
            import terrain_coast
            H.coast_boxes = terrain_coast.Coast(H, beach.get("reach", 24.0), level=-1e9)       # distance to the water BOXES only
    if a.get("cliffs"):                                        # T6c: folds; H = the column top (terrain_carve.CliffField)
        import terrain_carve
        H = terrain_carve.CliffField(H, terrain_carve.load(a["cliffs"]))
    if a.get("sculpt3d"):                                      # S3D: a 3D sculpt; H = the solid's column top (terrain_sculpt3d.Sculpt3dField)
        import terrain_sculpt3d
        H = terrain_sculpt3d.wrap(H, a["sculpt3d"])
    return H


def _init(a):
    apply_style(a["style"])
    MESH.update(a["mesh"])
    _W["a"], _W["H"] = a, make_heightfield(a)


_STEEP = {}


def steep_cells(H, lod, px, pz, grid):
    """Bool [j, i] mask of the grid cells of patch (lod, px, pz) whose quad needs a sphere code above 15 (terrain_steep.split:
    a near-vertical wall), split 2 x 2 by build_patch like the road cells. Cached per patch."""
    key = (id(H), lod, px, pz, grid)
    if key not in _STEEP:
        _STEEP[key] = terrain_steep.split(H, lod, px, pz, grid)[0]
    return _STEEP[key]


def patch_split(a, H, lod, px, pz):
    """(split for build_patch or None, cache flags) of one patch. Cells split 2 x 2: with --fine-grid, LOD 9 cells near a material
    edge (split_cells); on the uniform grid of any LOD, cells too steep for their quad's bounding sphere (steep_cells, docs/terrain.md
    "Steep ground"). Such a patch gets its mask and its neighbours' (T-junctions); every other patch keeps a["flags"] (same output,
    same key), and a road split without steep cells keeps today's flags."""
    fine = a["fine"] if lod == 9 else None
    grid = a["grid"]
    uniform = lod != 9 or (MESH["mode"] == "uniform" and MESH["directions"] == "vertical")    # (else not build_patch's grid)
    road = (lambda x, z: split_cells(H.sites, x, z, grid, fine["reach"], fine["near"] == "roads")) if fine else None
    steep = (lambda x, z: steep_cells(H, lod, x, z, grid)) if uniform else None
    if road is None and steep is None:
        return None, a["flags"]

    def m(x, z):
        out = np.zeros((grid, grid), bool)
        for f in (road, steep):
            if f is not None:
                out = out | f(x, z)
        return out

    mask = m(px, pz)
    if not mask.any():
        return None, a["flags"]
    nb = {s: m(px + dx, pz + dz) for s, (dx, dz) in (("w", (-1, 0)), ("e", (1, 0)), ("s", (0, -1)), ("n", (0, 1)))}
    h = hashlib.sha1(mask.tobytes() + b"".join(nb[k].tobytes() for k in "wesn")).hexdigest()
    tile = fine["tile"] if fine else terrain_steep.FINE_TILE
    n_steep = int(steep(px, pz).sum()) if steep else 0
    if fine and not (steep and any(steep(px + dx, pz + dz).any() for dx, dz in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)))):
        flags = a["flags"] + ("split", fine["grid"], fine["reach"], fine["near"], h) + ((fine["tile"],) if fine["tile"] != TILE else ())
    else:
        flags = a["flags"] + ("steep", tile, h) + (("split", fine["grid"], fine["reach"], fine["near"]) if fine else ())
    return {"mask": mask, "nb": nb, "tile": tile, "steep": n_steep}, flags


def write_patch_ladder(a, lod, px, pz, H, split):
    """write_patch, and for a LOD 9 patch of an adaptive layer that the mesher refuses for its steepness a ladder of simpler builds for that patch alone, so a continent of
    mountains does not stop at its first sea cliff: 1. vertical directions (when slope ones were asked), 2. vertical directions with the sphere codes the vanilla tile
    ranges lack written as they are, 3. the uniform grid. Layers with cliff folds keep the strict refusals. Sliver fix: when slope directions were asked, every vertical rung is first
    tried as "rim" (vertical inside, the slope directions on the rim vertices). The rungs are data (native_patch._rungs), the kernels go down them. Returns (path, stats, note):
    note "" = built as asked, else the rung that worked (logged by _job)."""
    return native_patch.whole_build(a, lod, px, pz, H, split)


def _line(dst, st, split, fell_back, nat):
    """The log line of a generated patch (without the timings)."""
    warn = (f" dropped {st['b_dropped']} B" if st.get("b_dropped") else "") + (f" CLAMPED {st['clamped']}" if st["clamped"] else "") + (f" BIGSPHERE {st['too_big']}" if st["too_big"] else "")
    fr = (f", forest {st['forest'] * 100:.0f}% (Y {st['forest_y'][0]:.0f}..{st['forest_y'][1]:.0f})"
          if "forest" in st else "") + (f", {st['trees']} baked trees" if "trees" in st else "") + (f", {st['plants']} baked small plants" if "plants" in st else "") + (
          f", audio {st['audio_entries']} zone entries / {st['audio_points']} points" if "audio_entries" in st else "")
    fine = (f" ({int(split['mask'].sum())} cells split" + (f", {split['steep']} for steep ground" if split.get("steep") else "") +
            f", {st['buckets']} buckets)") if split is not None else ""
    if "tiles" in st:                                          # adaptive mesh: tile mix, groups, largest control-mesh deviation
        fine = (f" ({MESH['mode']}: tiles {' / '.join(f'{k}: {v}' for k, v in sorted(st['tiles'].items()))}, {st['groups']} groups, "
                f"{st['buckets']} buckets, deviation <= {st['dev']:.2f} m" + (f", texels off target <= {st['miss']:.3f} m" if st.get("miss") else "") + ")")
    return (f"{os.path.basename(dst)}{fine}: {st['quads']} quads, atlas {st['atlas'][0]}x{st['atlas'][1]}, "
            f"height {st['y'][0]:.0f}..{st['y'][1]:.0f} m{fr}{warn}" + (f" FALLBACK({fell_back})" if fell_back else "") + nat)


def _used(path):
    """When a cache entry was last stored or hit: _probe marks a hit in the access time and leaves the modification time alone, which every
    link of the entry shares (OP-5: build.py assemble knows a file by that time)."""
    st = os.stat(path)
    return max(st.st_atime_ns, st.st_mtime_ns)


def _store_entry(a, name, dst, entry):
    """The cache entry of a generated patch: the file itself under its key, a hard link where it can be. The old versions go at the end of the
    run (_prune_cache)."""
    os.makedirs(a["cache"], exist_ok=True)
    tmp = f"{entry}.{os.getpid()}.tmp"
    linkcopy.link_or_copy(dst, tmp)
    os.replace(tmp, entry)


def _prune_cache(cache):
    """Every patch's versions past CACHE_KEEP (by last use) and their check markers, from one listing of the cache. This was a glob per stored
    patch, which reads the whole folder each time: 110 ms at Europe's 87,000 files, on the one process' writer thread, so a rebuild of Europe
    into its old cache waited on it for about 800 s (build/reports/opt-OP-5.md). Returns the number of versions removed."""
    if not cache or not os.path.isdir(cache):
        return 0
    by = {}
    for f in os.listdir(cache):
        if f.startswith("patch_") and f.endswith(".streampatch"):
            by.setdefault(f.split(".", 1)[0], []).append(os.path.join(cache, f))
    gone = 0
    for fs in by.values():
        if len(fs) > CACHE_KEEP:
            for f in sorted(fs, key=_used)[:-CACHE_KEEP]:
                for g in (f, f + ".ok"):
                    if os.path.exists(g):
                        os.remove(g)
                gone += 1
    return gone


def _probe(task):
    """The cache half of a patch: (name, split, entry, dst, cached line or None). A hit is copied to the output here."""
    lod, px, pz = task
    a, H = _W["a"], _W["H"]
    name = f"patch_{lod:02d}_{px:02d}_{pz:02d}.streampatch"
    split, flags = patch_split(a, H, lod, px, pz)
    key = patch_key(H, a["digest"], lod, px, pz, flags) if a["cache"] else None
    entry = os.path.join(a["cache"], f"{name[:-len('.streampatch')]}.{key}.streampatch") if key else None
    dst = os.path.join(a["out"], name)
    if entry and os.path.exists(entry):
        linkcopy.link_or_copy(entry, dst)
        os.utime(entry, ns=(time.time_ns(), os.stat(entry).st_mtime_ns))
        return name, split, entry, dst, f"{name}: cached"
    return name, split, entry, dst, None


def _job(task, why=""):
    """Generate (or fetch from the cache) one patch. Returns (patch file name, cache file or None, hit?, log line). `why`: the reason the one process gave the patch
    to a worker (the log line shows it)."""
    lod, px, pz = task
    a, H = _W["a"], _W["H"]
    name, split, entry, dst, cached = _probe(task)
    if cached is not None:
        return name, entry, True, cached
    tm = None
    if a.get("timings"):                                       # --timings FILE: per-stage seconds of this patch (tools/bench/stage_timers.py); no effect on the bytes
        bench = os.path.join(WS, "tools", "bench")
        if bench not in sys.path:
            sys.path.insert(0, bench)
        import stage_timers
        tm = stage_timers.begin(a["timings"], lod, px, pz)
    native_patch.job_begin()
    if why:
        native_patch._note(False, why)
    try:
        dst, st, fell_back = write_patch_ladder(a, lod, px, pz, H, split)
    except SystemExit as e:                                    # a guard in a pool worker: fail the run (imap would wait forever)
        raise RuntimeError(f"{name}: {e}") from None
    if tm is not None:
        trec = stage_timers.finish(tm, st)
    nat = native_patch.job_end() + (" route=worker" if "rust_total" in st else "")
    line = _line(dst, st, split, fell_back, nat)
    if tm is not None:
        line += " " + stage_timers.short(trec)
    if entry:
        _store_entry(a, name, dst, entry)
    return name, entry, False, line


def _runner_worker(a, conn, threads):
    """The one process: the Rust queue over `threads` threads works the patches without trees while this process does what is Python's for each: the cache key and the
    climate scope on the way in, the file, the cache entry and the log line on the way out. Messages in: (k, task) or None. Out: ("ok", k, _job's result), ("redo", k, why) =
    a worker builds this patch (a steep-ground split, what the kernels have not got), ("refused", k, text) = the kernels refuse it (it fails), ("done",) at the end."""
    import threading
    _init(a)
    H = _W["H"]
    try:
        side = native_patch.RunSide(a, H, threads)
    except native_patch.Unsupported as e:
        print(f"native: the one process cannot take this run ({e}): the workers build its patches", flush=True)
        side = None
    lock = threading.Lock()
    state = {"stop": False}
    prof = {"probe": 0.0, "submit": 0.0, "finish": 0.0, "n": 0}

    def send(msg):
        with lock:
            conn.send(msg)

    def finish(pk, meta, res):
        t_fin = time.perf_counter()
        _finish(pk, meta, res)
        prof["finish"] += time.perf_counter() - t_fin

    def _finish(pk, meta, res):
        k, name, lod, px, pz, entry, dst, t_in = meta
        native_patch.job_begin()
        try:
            data, st, note = side.outcome(pk, res)       # (notes the refused rungs, which job_end() below reads as it does for a patch built in a worker)
        except (SystemExit, native.NativeError) as e:    # the kernels refuse this patch, or panicked on it: it fails, as a guard in a worker does, and the run goes on
            send(("refused", k, f"{name}: {e}"))
            return
        t0 = time.perf_counter()
        with open(dst, "wb") as f:
            f.write(data)
        native_patch._note(True)
        nat = native_patch.job_end() + " route=run"
        line = _line(dst, st, None, note, nat)
        if a.get("timings"):
            bench = os.path.join(WS, "tools", "bench")
            if bench not in sys.path:
                sys.path.insert(0, bench)
            import stage_timers
            stages = dict(st["stages"])
            stages["write"] = time.perf_counter() - t0
            line += " " + stage_timers.short(stage_timers.record(a["timings"], lod, px, pz, stages, st["rust_total"] + stages["write"] + t_in, st["quads"]))
        if entry:
            _store_entry(a, name, dst, entry)
        send(("ok", k, (name, entry, False, line)))

    def collect():
        while True:
            try:
                got = side.wait(100) if side is not None else None
            except native.KernelCrash as e:
                print(f"native: {e}", file=sys.stderr, flush=True)
                os._exit(-1073741819)
            if got is None:
                if state["stop"] and not side.pending():
                    return
                if not side.pending():
                    time.sleep(0.002)
                continue
            try:
                finish(*got)
            except native.KernelCrash as e:
                print(f"native: {e}", file=sys.stderr, flush=True)
                os._exit(-1073741819)
            except Exception:                              # a bug (a full disk, ...): the supervisor stops the run with this traceback, as for a worker's
                send(("bug", got[1][0], traceback.format_exc()))
                return

    th = threading.Thread(target=collect, daemon=True)
    if side is not None:
        th.start()
    try:
        while True:
            msg = conn.recv()
            if msg is None:
                break
            k, task = msg
            lod, px, pz = task
            t0 = time.perf_counter()
            try:
                name, split, entry, dst, cached = _probe(task)
                prof["probe"] += time.perf_counter() - t0
                prof["n"] += 1
                if cached is not None:
                    send(("ok", k, (name, entry, True, cached)))
                    continue
                why = "the one process is off" if side is None else (native_patch.unsupported(H) or ("a steep-ground split" if split is not None else ""))
                if why:
                    send(("redo", k, why))
                    continue
                t1 = time.perf_counter()
                side.submit(lod, px, pz, split, (k, name, lod, px, pz, entry, dst, t1 - t0))
                prof["submit"] += time.perf_counter() - t1
            except native.KernelCrash as e:
                print(f"{task}: {e}", file=sys.stderr, flush=True)
                os._exit(-1073741819)
            except Exception:
                send(("bug", k, traceback.format_exc()))
                break
    finally:
        state["stop"] = True
        if side is not None:
            th.join()
            side.close()
        if os.environ.get("JC3_RUN_PROFILE") and prof["n"]:
            print(f"native: the one process, Python per patch (ms): key and cache {prof['probe'] / prof['n'] * 1000:.1f}, submit {prof['submit'] / prof['n'] * 1000:.1f}, finish {prof['finish'] / prof['n'] * 1000:.1f} ({prof['n']} patches)", flush=True)
        send(("done",))


MAX_WORKER_CRASHES = 8     # worker processes lost to crashes in one run before it stops handing out patches (a systematic crash would otherwise respawn once per patch)


def _pool_worker(a, conn):
    """One worker of _pool: tasks in, outcomes out, until None or the pipe closes."""
    _init(a)
    while True:
        msg = conn.recv()
        if msg is None:
            return
        task, why = msg
        try:
            conn.send(("ok", _job(task, why)))
        except native.KernelCrash as e:                        # a memory fault in a kernel: nothing here can be trusted, end as a crash would
            print(f"{task}: {e}", file=sys.stderr, flush=True)
            os._exit(-1073741819)                              # 0xC0000005
        except RuntimeError as e:                              # one patch refused: go on
            conn.send(("refused", str(e)))
        except Exception:                                      # a bug: _pool stops the run with this traceback
            conn.send(("bug", traceback.format_exc()))


def _exit_text(code):
    return "unknown" if code is None else f"0x{code & 0xFFFFFFFF:08X}" if abs(code) > 255 else str(code)


def _pool(a, tasks, jobs, run=frozenset()):
    """Run _job over the tasks on `jobs` spawned workers; yields (task, kind, payload) in task order. kind "ok": payload = _job's result; "refused": the message;
    "crashed": a worker died on this patch, whatever the cause (a hard crash in a native kernel, a SystemExit outside _job's guard): the payload says so. multiprocessing.Pool
    would wait forever for such a task, and concurrent.futures would break all the tasks in flight without saying whose it was. Here a worker has one task at
    a time, so its pipe ending names the patch, the run goes on with a new worker (a 21,760-patch run must show ALL of them), and the step fails at the end.

    `run` = the indices of tasks for the one process (`_runner_worker`): one runner process with `jobs` threads takes many tasks at once, so a crash names every patch that
    was in flight; those are built again by the workers (one patch per process: the one that crashes again is named) and the runner is restarted for the rest, up to
    MAX_WORKER_CRASHES. A patch the runner gives back (a steep-ground split, plants, audio) goes to a worker. The workers start when they have work, and while the runner has work
    too they are at most two, so the two kinds of work do not both ask for every core."""
    import collections
    import multiprocessing
    from multiprocessing.connection import wait
    ctx = multiprocessing.get_context("spawn")

    def start():
        here, there = ctx.Pipe()
        p = ctx.Process(target=_pool_worker, args=(a, there), daemon=True)
        p.start()
        there.close()
        return {"p": p, "c": here, "at": None}

    def start_runner():
        here, there = ctx.Pipe()
        p = ctx.Process(target=_runner_worker, args=(a, there, jobs), daemon=True)
        p.start()
        there.close()
        return {"p": p, "c": here, "flight": {}, "cap": max(4, 2 * jobs), "closed": False}

    names = lambda k: f"patch_{tasks[k][0]:02d}_{tasks[k][1]:02d}_{tasks[k][2]:02d}"       # noqa: E731
    todo_py = collections.deque(k for k in range(len(tasks)) if k not in run)
    todo_run = collections.deque(k for k in range(len(tasks)) if k in run)
    why_of = {}
    out, shown, crashes = {}, 0, 0
    workers, runner = [], None

    gov = pools.Governor("terrain")

    def give(w):
        if todo_py:
            gov.wait()
            k = todo_py.popleft()
            w["at"] = k
            w["c"].send((tasks[k], why_of.get(k, "")))

    def put(k, kind, payload):
        out[k] = (kind, payload)

    try:
        if todo_run:
            runner = start_runner()
        while len(out) + shown < len(tasks):
            if runner is not None:
                while todo_run and len(runner["flight"]) < runner["cap"]:
                    gov.wait()
                    k = todo_run.popleft()
                    runner["flight"][k] = tasks[k]
                    runner["c"].send((k, tasks[k]))
                if not todo_run and not runner["flight"] and not runner["closed"]:
                    runner["c"].send(None)                     # nothing more for it: it ends itself ("done")
                    runner["closed"] = True
            running = todo_run or (runner is not None and runner["flight"])
            want = min(len(todo_py) + sum(w["at"] is not None for w in workers), 2 if running else jobs)
            while len(workers) < want and todo_py:                     # (a worker that died counts until its pipe has been read: one replacement per crash, as before)
                workers.append(start())
            for w in workers:
                if w["at"] is None:
                    give(w)
            conns = {w["c"]: w for w in workers if w["at"] is not None}
            if runner is not None and runner["c"] is not None:
                conns[runner["c"]] = runner
            if not conns:
                break
            for c in wait(list(conns)):
                w = conns[c]
                if w is runner:
                    try:
                        msg = c.recv()
                    except (EOFError, OSError):                # the runner is gone
                        runner["p"].join(30)
                        crashes += 1
                        lost = sorted(runner["flight"])
                        print(f"native: the runner process died (exit code {_exit_text(runner['p'].exitcode)}) with {len(lost)} patches in flight"
                              + (": " + ", ".join(names(k) for k in lost[:20]) + (" ..." if len(lost) > 20 else "") if lost else "")
                              + "; the workers build them again, one per process" + ("" if crashes >= MAX_WORKER_CRASHES else ", and the runner starts again for the rest"), flush=True)
                        for k in lost:
                            why_of[k] = "the runner process died with this patch in flight"
                            todo_py.appendleft(k)
                        runner["c"].close()
                        runner["c"] = None
                        runner["flight"] = {}
                        if crashes >= MAX_WORKER_CRASHES:
                            todo_py.extend(todo_run)
                            todo_run.clear()
                            runner = None
                        elif todo_run:
                            runner = start_runner()
                        else:
                            runner = None
                        continue
                    kind = msg[0]
                    if kind == "ok":
                        runner["flight"].pop(msg[1], None)
                        put(msg[1], "ok", msg[2])
                    elif kind == "redo":
                        runner["flight"].pop(msg[1], None)
                        why_of[msg[1]] = msg[2]
                        todo_py.append(msg[1])
                    elif kind == "refused":
                        runner["flight"].pop(msg[1], None)
                        put(msg[1], "refused", msg[2])
                    elif kind == "bug":
                        raise RuntimeError(f"{tasks[msg[1]]}: the runner raised:\n{msg[2]}")
                    elif kind == "done":
                        runner["c"].close()
                        runner["c"] = None
                    continue
                k = w["at"]
                try:
                    kind, payload = c.recv()
                except (EOFError, OSError):                    # the worker is gone
                    w["p"].join(30)
                    crashes += 1
                    kind, payload = "crashed", f"the worker process died on this patch (exit code {_exit_text(w['p'].exitcode)})"
                    workers.remove(w)
                    c.close()
                    if crashes >= MAX_WORKER_CRASHES:          # too many: what is left is reported as not run
                        todo_py.clear()
                        todo_run.clear()
                if kind == "bug":
                    raise RuntimeError(f"{tasks[k]}: a worker raised:\n{payload}")
                put(k, kind, payload)
                w["at"] = None
            while shown in out:
                yield (tasks[shown], *out.pop(shown))
                shown += 1
        for k in range(shown, len(tasks)):                     # only after too many crashes
            if k in out:
                yield (tasks[k], *out.pop(k))
            else:
                yield (tasks[k], "crashed", f"not run: {crashes} worker processes crashed before it")
    finally:
        for w in workers:
            try:
                w["c"].send(None)
            except OSError:
                pass
            w["c"].close()
        if runner is not None and runner["c"] is not None:
            try:
                runner["c"].send(None)
            except OSError:
                pass
        for w in workers + ([runner] if runner is not None else []):
            w["p"].join(2)
            if w["p"].is_alive():
                w["p"].terminate()


def sculpt_grid(grid):
    """The grid of the LOD 10-12 passes of a layer with a 3D sculpt for the asked one: 8, 16 or 32 cells, the next one up. The far LODs mesh a sculpt with 32 m quads
    of the shrunk world next to the grid's cells (crates/mesher far.rs), so a cell must hold a whole number of them; 12 and 24 do not."""
    return next((g for g in (8, 16) if grid <= g), 32)


def prepare(argv):
    """(a, opts, H) from terrain_gen.py arguments: the run dict the pool workers get, the options and the heightfield (main();
    LT-5: the live material worker rebuilds a build pass's run from its saved argv). Applies the style and the mesh options (globals)."""
    opts = {"--seed": "1", "--grid": "16", "--lods": "9,10,11,12", "--spike": "0", "--heightmap": "", "--hm-range": "-200,800",
            "--only": "", "--sites": "", "--jobs": "1", "--cache": "", "--report": "", "--fine-grid": "0", "--fine-near": "roads", "--fine-reach": "8", "--fine-tile": "9", "--style": "", "--paint": "", "--waters": "",
            "--cells": "", "--fade": "", "--mesh": "uniform", "--mesh-budget": str(MESH["budget"]), "--mesh-tol": str(MESH["tol"]), "--directions": "vertical", "--cliffs": "",
            "--sculpt3d": "", "--timings": ""}
    extent = {"lower": True} if "--lower" in argv else {}
    argv = [a for a in argv if a != "--lower"]
    forest = "--no-forest" not in argv
    soft = "--hard-materials" not in argv
    trees = "--no-trees" not in argv
    mix_all = "--soft-all" in argv
    argv = [a for a in argv if a not in ("--no-forest", "--hard-materials", "--no-trees", "--soft-all")]
    pos = []
    it = iter(argv)
    for a in it:
        if a in opts:
            opts[a] = next(it)
        else:
            pos.append(a)
    seed = int(opts["--seed"])
    if opts["--fade"]:
        extent["fade"] = float(opts["--fade"])
    if pos[0] == "height":
        cx, cz, x, z = int(pos[1]), int(pos[2]), float(pos[3]), float(pos[4])
        if opts["--cells"]:
            extent["cells"] = tuple(int(v) for v in opts["--cells"].split(","))
        I = heightfield(cx, cz, seed, float(opts["--spike"]), opts["--heightmap"], opts["--hm-range"], **extent)
        print(f"H({x}, {z}) = {float(I(x, z)):.1f} (sea level {SEA})" + (f"; spike at {I.spike_at}" if I.spike else ""))
        return None, opts, None
    out_dir, cx, cz = pos[0], int(pos[1]), int(pos[2])
    if opts["--cells"]:          # a source image over several cells (a baked .npy says so in its sidecar instead)
        extent["cells"] = tuple(int(v) for v in opts["--cells"].split(","))
    a = {"cx": cx, "cz": cz, "seed": seed, "spike": float(opts["--spike"]), "heightmap": opts["--heightmap"], "extent": extent,
         "hm_range": opts["--hm-range"], "sites": opts["--sites"], "out": out_dir, "grid": int(opts["--grid"]),
         "forest": forest, "soft": soft, "trees": trees, "mix_all": mix_all, "cache": opts["--cache"],
         "style": json.load(open(opts["--style"])) if opts["--style"] else {}, "paint": opts["--paint"], "waters": opts["--waters"],
         "cliffs": opts["--cliffs"], "timings": os.path.abspath(opts["--timings"]) if opts["--timings"] else ""}
    if opts["--sculpt3d"]:                                     # S3D (absent = today's run dict)
        a["sculpt3d"] = opts["--sculpt3d"]
        import terrain_sculpt3d
        if "9" not in opts["--lods"].split(",") and terrain_sculpt3d.load(a["sculpt3d"]).strip():
            a["grid"] = sculpt_grid(a["grid"])
    apply_style(a["style"])                                    # --style FILE: palette / species / trees / LOD 10 (apply_style)
    a["flags"] = (a["grid"], forest, soft, trees, mix_all, a["spike"], a["hm_range"]) + (
        ("style", hashlib.sha1(json.dumps(a["style"], sort_keys=True).encode()).hexdigest()) if a["style"] else ())
    H = make_heightfield(a)                                    # --sites: building clearings + bare ground (terrain_sites.py)
    # --fine-grid G (= 2 x --grid): split the LOD 9 cells near material edges (split_cells; docs/terrain.md "Finer quads").
    a["fine"] = None
    if int(opts["--fine-grid"]) and "9" in opts["--lods"].split(","):
        if int(opts["--fine-grid"]) != 2 * a["grid"] or opts["--fine-near"] not in ("roads", "corridors") or not a["sites"]:
            raise SystemExit("--fine-grid: needs --sites, G = 2 x --grid, --fine-near roads|corridors")
        a["fine"] = {"grid": int(opts["--fine-grid"]), "near": opts["--fine-near"], "reach": float(opts["--fine-reach"]),
                     "tile": int(opts["--fine-tile"])}
        if a["fine"]["tile"] not in (9, 17):
            raise SystemExit("--fine-tile: 9 or 17")
    # --mesh adaptive (T6a): LOD 9 patches from the quadtree mesher; part of the cache flags only when on (uniform keys unchanged)
    a["mesh"] = {"mode": opts["--mesh"], "budget": int(opts["--mesh-budget"]), "tol": float(opts["--mesh-tol"]),
                 "directions": opts["--directions"]}
    if a["mesh"]["mode"] not in ("uniform", "adaptive") or opts["--directions"] not in ("vertical", "slope"):
        raise SystemExit("--mesh: uniform or adaptive; --directions: vertical or slope")
    if a["cliffs"] and "9" in opts["--lods"].split(",") and a["mesh"]["mode"] != "adaptive":
        raise SystemExit("--cliffs: LOD 9 needs --mesh adaptive (folds are meshed with the adaptive mesher)")
    if a.get("sculpt3d") and "9" in opts["--lods"].split(",") and a["mesh"]["mode"] != "adaptive":
        raise SystemExit("--sculpt3d: LOD 9 needs --mesh adaptive (the sculpt is meshed next to the adaptive mesher's 4 m quads)")
    if opts["--directions"] == "slope":                        # T6b: part of the cache flags only when on (no --fine-grid)
        a["flags"] += ("directions", "slope")
        import terrain_mesh_adaptive  # noqa: F401  (writes the patches; tool_digest follows the import statements, so it does not matter when it is loaded)
        if a["fine"]:
            raise SystemExit("--directions slope: no --fine-grid")
    if a["mesh"]["mode"] == "adaptive":
        import terrain_mesh_adaptive as tma
        if a["fine"]:
            raise SystemExit("--mesh adaptive: no --fine-grid (the adaptive mesh makes its own small quads)")
        if not 256 <= a["mesh"]["budget"] <= tma.MAX_QUADS or a["mesh"]["tol"] <= 0:
            raise SystemExit(f"--mesh-budget: 256..{tma.MAX_QUADS} quads per LOD 9 patch; --mesh-tol > 0 m")
        a["flags"] += ("mesh", "adaptive", a["mesh"]["budget"], a["mesh"]["tol"])
    MESH.update(a["mesh"])
    return a, opts, H


class _NativeTally:
    """The end of a run: how many of the patches built here the kernels made, by which way, and what the rest held that they have not got (the `native=` token of
    each log line)."""

    def __init__(self):
        self.full, self.py, self.why = 0, 0, {}
        self.route = {}

    def add(self, name, line):
        if " native=full" in line:
            self.full += 1
            r = "run" if " route=run" in line else "worker" if " route=worker" in line else "kernels"
            self.route[r] = self.route.get(r, 0) + 1
        elif " native=py(" in line:
            self.py += 1
            for r in line.split(" native=py(", 1)[1].split(")", 1)[0].split(";"):
                self.why[r] = self.why.get(r, 0) + 1

    def finish(self):
        if self.full or self.py:
            top = "; ".join(f"{n} x {r}" for r, n in sorted(self.why.items(), key=lambda kv: -kv[1])[:8])
            print(f"native: {self.full} patches fully through the kernels, {self.py} built by Python" + (f" ({top})" if top else ""), flush=True)
            if self.route:
                print("native: how the kernels' patches were built: " + ", ".join(f"{n} {r}" for r, n in (("run", "in the one process"), ("worker", "by workers with the Rust writer"),
                                                                                                          ("kernels", "by workers, Python assembling the file"))
                                                                                  for n in [self.route.get(r)] if n) + "", flush=True)


def sculpt_groups(a, H, tasks):
    """S3D: [(run dict, H, tasks)] of a run. With a 3D sculpt the patches no stroke reaches (`sculpt_reach`: their key leaves the sculpt
    out, so their bytes must not depend on it) are built over the plain heightfield, the others over the sculpted one: every query of a patch
    over the sculpt's field goes through the kernel's volume, and a network of road tunnels spreads that volume's bounds over half of Europe
    (RD-11: LOD 9 at 240 instead of about 2,000 patches a minute). One group, as before, without a sculpt or when every patch is reached."""
    if getattr(H, "sculpt3d_digest", None) is None:
        return [(a, H, tasks)]
    hit = [bool(sculpt_reach(H, *t[:3])) for t in tasks]
    plain = [t for t, h in zip(tasks, hit) if not h]
    if not plain:
        return [(a, H, tasks)]
    return [({k: v for k, v in a.items() if k != "sculpt3d"}, H.base, plain), (a, H, [t for t, h in zip(tasks, hit) if h])]


def main(argv):
    a, opts, H = prepare(argv)
    if a is None:
        return
    out_dir = a["out"]
    a["digest"] = tool_digest() if a["cache"] else ""
    os.makedirs(out_dir, exist_ok=True)
    only = set(opts["--only"].split(",")) - {""}               # e.g. 12_36: patch X_Z indices (quick tests)
    tasks = cell_tasks(H, [int(l) for l in opts["--lods"].split(",")], only)     # every cell of the extent (H.cells)
    jobs = pools.jobs(int(opts["--jobs"]), WORKER_GB, "terrain", len(tasks)) if tasks else 1
    report, hits, failed = {}, 0, []
    native.announce()                                          # one line: which path this run uses
    tally = _NativeTally()
    patch = lambda t: f"patch_{t[0]:02d}_{t[1]:02d}_{t[2]:02d}.streampatch"     # noqa: E731
    for ga, gH, gtasks in sculpt_groups(a, H, tasks):
        if not gtasks:
            continue
        if jobs > 1:
            run = set()
            if os.environ.get("JC3_RUN", "").lower() != "off" and native_patch.run_eligible(ga, gH):
                run = {k for k, t in enumerate(gtasks) if t[0] == 9}      # the one process takes the LOD 9 patches of an adaptive layer
            for task, kind, payload in _pool(ga, gtasks, jobs, run):   # in task order; LOD 12 (the slowest patch) first
                if kind != "ok":
                    msg = payload if kind == "refused" else f"{patch(task)}: {payload}"
                    failed.append(msg)
                    print("FAILED " + msg, flush=True)
                    continue
                name, entry, hit, line = payload
                print(line, flush=True)
                tally.add(name, line)
                report[name] = {"cache": entry, "hit": hit}
                hits += hit
        else:
            _W["a"], _W["H"] = ga, gH
            for t in gtasks:
                print(f"native: starting {patch(t)}", flush=True)  # in this process, an abort in a kernel ends the run: this line names its patch
                try:
                    name, entry, hit, line = _job(t)
                except native.KernelCrash as e:                    # a memory fault: nothing here can be trusted, no next patch
                    sys.exit(f"FAILED {patch(t)}: {e}")
                except RuntimeError as e:
                    failed.append(str(e))
                    print("FAILED " + str(e), flush=True)
                    continue
                print(line, flush=True)
                tally.add(name, line)
                report[name] = {"cache": entry, "hit": hit}
                hits += hit
    tally.finish()
    if a["cache"]:
        print(f"cache: {hits} of {len(tasks)} patches reused, {len(tasks) - hits} generated ({jobs} jobs), {_prune_cache(a['cache'])} old versions pruned")
    if opts["--report"]:
        json.dump(report, open(opts["--report"], "w"), indent=1)
    if failed:
        print(f"{len(failed)} patch(es) failed:\n  " + "\n  ".join(failed), flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
