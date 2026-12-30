"""Edit vanilla land (T2): decode the game's own terrain patches into a height grid, then raise / lower / repaint them in place.

Usage (from workspace/):
  python tools/re/terrain_gen_vanilla.py grid <out.npy> <cell_x12> <cell_z12> [--cells NX,NZ] [--res 2049] [--cache DIR] [--jobs N]
      the vanilla ground of the extent as a heightmap (metres above sea, row 0 = north, edge to edge, --res pixels per cell side;
      the format terrain_sites.py bake and terrain_gen.HeightmapIsland read), from the live LOD 9 patches (displaced surface,
      every atlas texel), binned to the grid and hole-filled.
  python tools/re/terrain_gen_vanilla.py edit <out_patches_dir> <cell_x12> <cell_z12> --heightmap BAKED.npy [--paint paint.json]
                                         [--lods 9,10,11,12] [--cache DIR] [--jobs N] [--report FILE]
      every vanilla patch (LOD 9-12) the edit reaches, rewritten: new height = vanilla + (H - vanilla grid) of the baked
      heightmap (its sidecar names the grid, terrain_gen.extent_spec), paint = [{"material": id, "mask": PNG over the extent,
      "weight": 1..7 (default 6)}] (LOD 9 material map, >= 50 % of the mask = painted). Patches the edit does not reach are not
      written (the game keeps its own).
  python tools/re/terrain_gen_vanilla.py check <patch> [...] --heightmap BAKED.npy [--paint paint.json]
      decode each edited patch against its vanilla original: surface moved by the diff (<= 5 cm), no clamped texel, quad spheres /
      cull boxes / mesh box / collision leaves cover the new surface, <= 4 material keys in every painted duplex cell.
  --sites FILE (edit, check; B1 round 4): the layer's sites.json (pads + road corridors): under them the ground lands on the baked
      heightmap itself (not old ground + diff), trees / plants of the old ground in their clear radius are removed and the LOD 9
      material map is painted like an island's (road strip 276, bed 1009, yard 160)
  --view DIR (grid, edit, check; B1d terrain.base "world"): a merge view folder (dropzone layout, `build.py view`) layered over
      vanilla: a patch the view holds (another project's) is the base instead of the game's own.
  --sculpt3d LOG (edit, check; S3D): the layer's 3D sculpt (strokes.jsonl), baked into the LOD 9 patches it reaches: a hole of whole vanilla
      quad groups round it, filled by the one mesher + the builder's writer and spliced in (sculpt_fill, kern/src/vanilla.rs); trees / plants it
      buries or leaves in the air are removed at every LOD. A sculpt within ~30 m of a 512 m patch border is refused (the rim stays vanilla's).

The edit keeps everything vanilla put into the patch (its adaptive mesh and 3-D displacement directions, materials, colour,
small plants and trees, audio zones) and changes what docs/terrain.md "What a terrain height edit must update" lists: control
mesh vertices (Y, quantised; so LOD 10-12 shadows and the +-64 m limit follow), the displacement residual along each texel's
direction (rise * n.y / |n|^2), TerrainPrimitive W slabs (fresh +-4 m for triangles with moved vertices), quad bounding
spheres, cull-bucket and mesh boxes, LOD 9 collision leaves + tree (refit, grows only), vegetation instance heights, block
sizes. The normal texture is left alone (edited slopes are lit like the old ground: docs/terrain.md TODO 1, writing it showed
squares). This is terrain_edit.py bump generalised from a Gaussian to any diff and vectorised.
"""
import copy
import hashlib
import json
import math
import os
import struct
import sys
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import terrain_edit  # noqa: E402
import terrain_gen  # noqa: E402
import terrain_mesh as tm  # noqa: E402
from avadf import AdfFile, decode_instance  # noqa: E402  (terrain_edit put tools/adf on the path)

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
ASSETS_DB = os.path.join(WS, "build", "assets.db")
SEA = terrain_gen.SEA
EPS = 0.01                 # m: a texel / vertex that moves less is left alone (terrain_sites.DEAD_ZONE)
MAX_ERR = 0.05             # m: check tolerance of the new surface against vanilla + diff (u16 Y steps of the control mesh 6.6 cm,
                           #    compensated in the 2 mm displacement steps)
MAX_BAD_SHARE = 0.005      # check: share of moved texels allowed past MAX_ERR, and the worst miss allowed (m). The misses are texels
MAX_WORST = 1.0            #    whose vanilla direction is near horizontal on cliffs (the 2 m grid is no model of the ground there):
                           #    42 of 14,747 on the La Galera test hill, <= 16 cm at LOD 9, <= 47 cm at LOD 10-11 (seen from > 1 km)
_V = {}
VIEW_ENV = "JC3_TERRAIN_VIEW"


def view_dir():
    """B1d (terrain.base "world"): a merge view folder (dropzone layout, build.py view) layered over vanilla, or None. Set by
    --view; travels in the environment so the spawned workers see it too."""
    return os.environ.get(VIEW_ENV) or None


def view_file(path):
    """The merge view's copy of `path` (a file another project ships), or None (vanilla's copy is the base there)."""
    v = view_dir()
    p = os.path.join(v, *path.split("/")) if v else None
    return p if p and os.path.isfile(p) else None


def vanilla_read(path):
    """Bytes of the copy of `path` the game loads without dropzone (live archives in VFS order, build/assets.db), or None.
    With a merge view (--view): the view's copy when it holds one (the installed world without this project)."""
    vp = view_file(path)
    if vp:
        with open(vp, "rb") as fh:
            return fh.read()
    if "v" not in _V:
        sys.path.insert(0, os.path.join(WS, "tools"))
        from modmerge.vanilla import Vanilla
        if not os.path.exists(ASSETS_DB):
            raise SystemExit(f"{ASSETS_DB} missing: the vanilla-land edit reads the game's patches through the asset catalogue")
        _V["v"] = Vanilla(ASSETS_DB)
    return _V["v"].read(path)


def patch_path(lod, px, pz):
    return f"terrain/jc3/patches/patch_{lod:02d}_{px:02d}_{pz:02d}.streampatch"


def load_vanilla(lod, px, pz, cache=None):
    """(adf, lib, values) of a vanilla patch (cached as a file under `cache`, keyed by its bytes)."""
    data = None
    if cache and view_file(patch_path(lod, px, pz)):       # another project's patch: read it from the view, never the cache
        cache = None
    if cache:
        p = os.path.join(cache, os.path.basename(patch_path(lod, px, pz)))
        if os.path.exists(p):
            with open(p, "rb") as fh:
                data = fh.read()
    if data is None:
        data = vanilla_read(patch_path(lod, px, pz))
        if data is None:
            raise SystemExit(f"no vanilla file {patch_path(lod, px, pz)}")
        if cache:
            os.makedirs(cache, exist_ok=True)
            with open(os.path.join(cache, os.path.basename(patch_path(lod, px, pz))), "wb") as fh:
                fh.write(data)
    adf = AdfFile.from_bytes(data)
    lib = adf.type_library()
    return adf, lib, [decode_instance(adf, inst, lib) for inst in adf.instances], data


def _tp(adf, lib, values):
    for inst, v in zip(adf.instances, values):
        if lib[inst.type_hash].name == "TerrainPatch":
            return v
    return None


# ---------------------------------------------------------------- decode: texels of a patch

class Mesh:
    """Decoded TerrainMesh[0] + displacement of one patch, vectorised. Positions are patch-local X/Z + world Y (terrain_mesh)."""

    def __init__(self, tp, lod):
        self.lod = lod
        mesh = tp["TerrainMesh"][0]
        self.mesh = mesh
        isz = mesh["IndexTypeSize"]
        self.idx = np.frombuffer(zlib.decompress(mesh["Indices"].data), "<u2" if isz == 2 else "<u4").astype(np.int64)
        vb = np.frombuffer(zlib.decompress(mesh["Vertices"].data), "<u4").reshape(-1, 2)
        self.pb = np.frombuffer(zlib.decompress(mesh["Vertices2"].data), "<u4").reshape(-1, 3).copy()
        tex = tp["TerrainDisplacementTexture"]
        self.w, self.h = tex["Width"], tex["Height"]
        self.disp = np.frombuffer(zlib.decompress(tex["Displacement"].data), "<u2").reshape(self.h, self.w).copy()
        self.vpi = vb[:, 0].astype(np.int64)                         # Vertices -> Vertices2 index
        uv = vb[:, 1]
        self.tc = np.stack([(uv & 0xFFFF).astype(np.int64) * self.w // 65536, (uv >> 16).astype(np.int64) * self.h // 65536], -1)
        self.off, self.rng_xz, self.div = tm.XZ_PACK[lod]
        self.drng = tm.disp_range(lod)
        self.quads = np.frombuffer(zlib.decompress(mesh["QuadInfos"].data), np.uint8).copy()
        self._positions()

    def _positions(self):
        xy, zw, n = self.pb[:, 0], self.pb[:, 1], self.pb[:, 2]
        self.p2 = np.stack([(xy & 0xFFFF) * self.rng_xz / self.div + self.off, (xy >> 16) * 4352 / 65535 - 128,
                            (zw & 0xFFFF) * self.rng_xz / self.div + self.off], -1)
        s8 = lambda b: np.where(b > 127, b.astype(np.int64) - 256, b.astype(np.int64)) / 127      # noqa: E731
        self.n2 = np.stack([s8(n & 255), s8((n >> 8) & 255), s8((n >> 16) & 255)], -1)

    def texels(self, lift=None):
        """Every (triangle, texel) pair a triangle covers (barycentric over its texel box, as terrain_mesh / terrain_edit):
        dict of arrays t, i, j, wa, wb, wc, p (undisplaced point), n (interpolated direction), vl (vertex lift)."""
        T = len(self.idx) // 3
        tri = self.idx.reshape(T, 3)
        tc = self.tc[tri]                                           # (T, 3, 2)
        lo, hi = tc.min(1), tc.max(1)
        span = (hi - lo).max(1) + 1
        out = {k: [] for k in ("t", "i", "j", "wa", "wb", "wc")}
        for s in np.unique(span):
            sel = np.nonzero(span == s)[0]
            r = np.arange(s)
            I = lo[sel, 0][:, None, None] + r[None, None, :]
            J = lo[sel, 1][:, None, None] + r[None, :, None]
            (x0, y0), (x1, y1), (x2, y2) = ((tc[sel, k, 0][:, None, None], tc[sel, k, 1][:, None, None]) for k in range(3))
            den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
            with np.errstate(divide="ignore", invalid="ignore"):
                wa = ((y1 - y2) * (I - x2) + (x2 - x1) * (J - y2)) / den
                wb = ((y2 - y0) * (I - x2) + (x0 - x2) * (J - y2)) / den
            wc = 1 - wa - wb
            ok = (den != 0) & (np.minimum(np.minimum(wa, wb), wc) >= -1e-6) & (I < self.w) & (J < self.h)
            ok &= np.ones_like(I, bool)
            tt = np.broadcast_to(sel[:, None, None], I.shape)
            for k, v in (("t", tt), ("i", np.broadcast_to(I, ok.shape)), ("j", np.broadcast_to(J, ok.shape)),
                         ("wa", wa), ("wb", wb), ("wc", wc)):
                out[k].append(np.broadcast_to(v, ok.shape)[ok])
        e = {k: np.concatenate(v) for k, v in out.items()}
        order = np.lexsort((e["i"], e["j"], e["t"]))
        e = {k: v[order] for k, v in e.items()}
        vi = tri[e["t"]]                                             # (N, 3) Vertices indices
        w3 = np.stack([e["wa"], e["wb"], e["wc"]], -1)[..., None]
        pi = self.vpi[vi]
        e["p"] = (w3 * self.p2[pi]).sum(1)
        e["n"] = (w3 * self.n2[pi]).sum(1)
        e["vl"] = (w3[..., 0] * lift[vi]).sum(1) if lift is not None else np.zeros(len(e["t"]))
        return e

    def dval(self, i, j, disp=None):
        d = self.disp if disp is None else disp
        return (d[j, i].astype(np.float64) * 2 / 65535 - 1) * self.drng

    def surface(self, e, disp=None):
        """Displaced points (N, 3) of texel entries e (local X/Z, world Y)."""
        d = self.dval(e["i"], e["j"], disp)
        return e["p"] + e["n"] * d[:, None] + np.stack([np.zeros_like(d), e["vl"], np.zeros_like(d)], -1)


def patch_box(lod, px, pz):
    size = 512 * 2 ** (lod - 9)
    return -16384 + px * size, -16384 + pz * size, size


# ---------------------------------------------------------------- grid

def ground_y(wx, wz):
    """Vanilla ground (world Y) at world X, Z from the game's own LOD 9 terrain patch there (decoded displaced texels, ~1.3 m apart),
    or None (no asset DB, no game archives, no patch). ~0.1-0.2 s per call. On cliffs several surfaces share an X/Z (texels stacked up
    the wall: 74 / 93 / 203 m at Olivo Moro's centre): of the texels within 2 m the top surface (within 5 m of the highest) wins, its
    inverse-distance mean (on top, never inside a wall); with none that close, the inverse-distance mean of the 4 nearest. Users: Play's landing (new_project.lod9_height), objects_place's `"y": "ground"`
    outside the project's own heightfield."""
    try:
        g = grid_points(9, int((wx + 16384) // 512), int((wz + 16384) // 512))
    except (Exception, SystemExit) as e:                 # no asset DB, no game archives: the caller's coarse fallback
        print("ground: LOD 9 patch unavailable (%s)" % e, file=sys.stderr)
        return None
    if g is None or not len(g):
        return None
    d = np.hypot(g[:, 0] - wx, g[:, 2] - wz)
    near = d <= 2.0
    if near.any():
        top = near & (g[:, 1] >= g[near, 1].max() - 5.0)   # the top surface (texels of a wall below it left out), inverse-distance mean
        w = 1.0 / np.maximum(d[top], 1e-3)                    # (the highest texel alone sat 2.5 m above the slope at (-1674, 4888))
        return float((g[top, 1] * w).sum() / w.sum())
    k = np.argsort(d)[:4]
    w = 1.0 / np.maximum(d[k], 1e-3)
    return float((g[k, 1] * w).sum() / w.sum())


def grid_points(lod, px, pz, cache=None):
    """World (x, y, z) of every displaced texel of a vanilla patch, or None when it has no TerrainPatch."""
    adf, lib, values, _ = load_vanilla(lod, px, pz, cache)
    tp = _tp(adf, lib, values)
    if tp is None or not tp["TerrainMesh"]:
        return None
    m = Mesh(tp, lod)
    e = m.texels()
    s = m.surface(e)
    ox, oz, _ = patch_box(lod, px, pz)
    return np.stack([s[:, 0] + ox, s[:, 1], s[:, 2] + oz], -1)


def _grid_job(a):
    lod, px, pz, cache = a
    return (px, pz), grid_points(lod, px, pz, cache)


def build_grid(out, cx, cz, cells=(1, 1), res=2049, cache=None, jobs=1):
    nx, nz = cells
    x0, z0 = -16384 + cx * terrain_gen.CELL12, -16384 + cz * terrain_gen.CELL12
    cols, rows = nx * (res - 1) + 1, nz * (res - 1) + 1
    step = terrain_gen.CELL12 / (res - 1)
    tasks = [(9, cx * 8 + i, cz * 8 + j, cache) for j in range(8 * nz) for i in range(8 * nx)]
    jobs = min(jobs or os.cpu_count() or 1, len(tasks))
    if jobs > 1:
        import multiprocessing
        with multiprocessing.get_context("spawn").Pool(jobs) as pool:
            res_ = pool.map(_grid_job, tasks, chunksize=1)
    else:
        res_ = [_grid_job(t) for t in tasks]
    acc = np.zeros(rows * cols)
    cnt = np.zeros(rows * cols)
    for _, pts in res_:
        if pts is None:
            continue
        c = np.rint((pts[:, 0] - x0) / step).astype(np.int64)
        r = np.rint((pts[:, 2] - z0) / step).astype(np.int64)
        ok = (c >= 0) & (c < cols) & (r >= 0) & (r < rows)
        k = r[ok] * cols + c[ok]
        np.add.at(acc, k, pts[ok, 1])
        np.add.at(cnt, k, 1)
    g = np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan).reshape(rows, cols)      # row 0 = south
    holes = int(np.isnan(g).sum())
    hf = terrain_gen.Island(cx, cz)
    for _ in range(64):                                            # fill holes from their neighbours (texel gaps are 1-2 px)
        m = np.isnan(g)
        if not m.any():
            break
        p = np.pad(g, 1, constant_values=np.nan)
        nb = np.stack([p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]])
        with np.errstate(invalid="ignore"):
            fill = np.nanmean(nb, 0)
        g = np.where(m & ~np.isnan(fill), fill, g)
    if np.isnan(g).any():                                          # no patch data at all (open ocean without LOD 9 terrain)
        X, Z = np.meshgrid(x0 + np.arange(cols) * step, z0 + np.arange(rows) * step)
        g = np.where(np.isnan(g), hf.seabed(X, Z), g)
    a = (g - SEA)[::-1].astype(np.float32)                           # row 0 = north
    np.save(out, a)
    print(f"{out}: vanilla ground {cols}x{rows} px ({step:.2f} m), {int((cnt > 0).sum())} px from "
          f"{sum(p is not None for _, p in res_)} LOD 9 patches, {holes} holes filled, {a.min():.1f}..{a.max():.1f} m")


# ---------------------------------------------------------------- the diff and paint of a layer

class Edit:
    """delta(x, z) = baked H - vanilla grid (world metres), paint masks over the extent."""

    def __init__(self, heightmap, cx, cz, paint=None, sites=None, sculpt3d=None):
        self.H = terrain_gen.heightfield(cx, cz, heightmap=heightmap)
        # S3D: the layer's 3D sculpt (its strokes.jsonl), baked into the LOD 9 patches it reaches (sculpt_fill); None without strokes
        self.s3d = None
        if sculpt3d:
            import terrain_sculpt3d
            S = terrain_sculpt3d.wrap(self.H, sculpt3d)
            self.s3d = S if S is not self.H else None
        # B1 round 4: the layer's sites (pads, road corridors; terrain_sites.py, the heightmap step's sites.json): the ground under
        # them is absolute (texels land on the baked heightmap itself, not on old ground + diff: the 2 m grid's binning error on
        # steep old ground showed as 0.4-0.6 m wedges through a bridge cap), and they clear / paint like an island's (trees and
        # plants of the old ground removed in their clear radius; road strip 276, bed 1009, yard 160 as terrain_gen's classes)
        import terrain_sites
        self.sites = terrain_sites.Sites(sites) if sites else None
        if getattr(self.H, "base", "seabed") != "vanilla":
            raise SystemExit(f"{heightmap}: not a vanilla-base heightmap (its sidecar must say base vanilla: terrain_sites.py bake --vanilla)")
        self.paint = []
        for p in json.load(open(paint)) if paint else []:
            from PIL import Image
            m = np.asarray(Image.open(p["mask"]).convert("L")).astype(np.float64)[::-1] / 255.0        # row 0 = south
            self.paint.append((int(p["material"]), int(p.get("weight", 6)), m))
        self.digest = hashlib.sha1(open(heightmap, "rb").read() + json.dumps(json.load(open(paint)) if paint else []).encode() +
                                   (open(sites, "rb").read() if sites else b"") + (self.s3d.log.encode() if self.s3d else b"")).hexdigest()

    def sculpt_gone(self, x, y, z):
        """True for trees / plants (world x, y, z of the old ground) the 3D sculpt buries or leaves in the air: where a change reaches, rock
        0.3 m over the record or air 0.5 m under it (the field's sign: + air). All False without a sculpt."""
        x, y, z = (np.asarray(v, float).ravel() for v in (x, y, z))
        if self.s3d is None or not len(x):
            return np.zeros(len(x), bool)
        y = y + self.delta(x, z)
        S = self.s3d.native()
        over, changed = S.solid(np.stack([x, y + 0.3, z], -1))
        under, _ = S.solid(np.stack([x, y - 0.5, z], -1))
        return changed & ((over < 0) | (under > 0))

    def absolute(self, x, z):
        """Weight 0..1 of 'the ground here is the baked heightmap itself' (pads and road beds: terrain_sites floor), None without
        sites."""
        return None if self.sites is None else self.sites.floor(np.asarray(x, float), np.asarray(z, float))

    def cleared(self, x, z):
        """True where the sites clear trees and plants (terrain_sites clear >= 0.5); all False without sites."""
        x, z = np.asarray(x, float), np.asarray(z, float)
        return np.zeros(x.shape, bool) if self.sites is None else self.sites.clear(x, z) >= 0.5

    def delta(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        H = self.H
        inside = (x >= H.x0) & (x <= H.x0 + H.w) & (z >= H.z0) & (z <= H.z0 + H.d)
        d = H(x, z) - H.seabed(x, z)
        return np.where(inside & (np.abs(d) >= EPS), d, 0.0)

    def slope(self, x, z, e=1.0):
        """(dY/dx, dY/dz) of the edited ground (vanilla grid + diff), central differences over +-e m."""
        g = lambda x_, z_: self.H.seabed(x_, z_) + self.delta(x_, z_)       # noqa: E731
        return (g(x + e, z) - g(x - e, z)) / (2 * e), (g(x, z + e) - g(x, z - e)) / (2 * e)

    def offset(self, x, z, y):
        """y minus the vanilla grid at (x, z): a point's height relative to the decoded ground (check: must change by delta)."""
        return y - self.H.seabed(x, z)

    def painted(self, x, z):
        """(material id or -1, weight) per point: the last mask covering it >= 50 %."""
        x, z = np.asarray(x, float), np.asarray(z, float)
        mat = np.full(x.shape, -1, np.int64)
        wt = np.zeros(x.shape, np.int64)
        H = self.H
        if self.sites is not None:          # as terrain_gen's classes: yard (clear radius) 160, bed / pad 1009, road strip 276
            st = self.sites
            yard = np.maximum(st.clear(x, z, "sites"), st.clear(x, z, "yard_corridors"))
            for mid, m_ in ((terrain_gen.MAT["yard"], yard), (terrain_gen.MAT["pad"], st.floor(x, z)), (terrain_gen.MAT["road"], st.road(x, z))):
                hit = m_ >= 0.5
                mat = np.where(hit, mid, mat)
                wt = np.where(hit, 6, wt)
        for mid, w, m in self.paint:
            rows, cols = m.shape
            u = np.clip((x - H.x0) / H.w * (cols - 1), 0, cols - 1)
            v = np.clip((z - H.z0) / H.d * (rows - 1), 0, rows - 1)
            inside = (x >= H.x0) & (x <= H.x0 + H.w) & (z >= H.z0) & (z <= H.z0 + H.d)
            hit = inside & (terrain_gen.HeightmapIsland._bilinear(m, u, v) >= 0.5)
            mat = np.where(hit, mid, mat)
            wt = np.where(hit, w, wt)
        return mat, wt

    def touches(self, lod, px, pz):
        """Does the edit reach this patch (8 m samples over its box + 16 m)?"""
        ox, oz, size = patch_box(lod, px, pz)
        if self.s3d is not None and self.s3d.touches((ox - 16, oz - 16, ox + size + 16, oz + size + 16)):
            return True                       # S3D: the LOD 9 fill, and trees / plants the sculpt buries at every LOD
        c = np.arange(-16.0, size + 16.0 + 1e-6, 8.0)
        X, Z = np.meshgrid(ox + c, oz + c)
        if (np.abs(self.delta(X, Z)) > 0).any():
            return True
        if lod == 9 and (self.paint or self.sites is not None) and (self.painted(X, Z)[0] >= 0).any():
            return True
        return lod >= 10 and self.sites is not None and bool(self.cleared(X, Z).any())


# ---------------------------------------------------------------- edit one patch

class Decoded:
    """One decoded patch file plus the delta-independent parts of its height edit, built once: the mesh decode (Mesh), the primitive
    slabs, the cull buckets, the physics container. edit_arrays never mutates it, so the live worker (lt_live.py) keeps one per
    patch; edit_patch makes a fresh one per call."""

    def __init__(self, lod, px, pz, adf, lib, values, raw=None):
        self.lod, self.px, self.pz = lod, px, pz
        self.adf, self.lib, self.values, self.raw = adf, lib, values, raw
        self.tp = _tp(adf, lib, values)
        self.has_mesh = self.tp is not None and bool(self.tp["TerrainMesh"])
        self._c = {}

    @classmethod
    def load(cls, lod, px, pz, cache=None):
        adf, lib, values, raw = load_vanilla(lod, px, pz, cache)
        return cls(lod, px, pz, adf, lib, values, raw)

    @classmethod
    def from_bytes(cls, lod, px, pz, data):
        adf = AdfFile.from_bytes(data)
        lib = adf.type_library()
        return cls(lod, px, pz, adf, lib, [decode_instance(adf, inst, lib) for inst in adf.instances], data)

    @property
    def mesh(self):
        if "m" not in self._c:
            self._c["m"] = Mesh(self.tp, self.lod)
        return self._c["m"]

    @property
    def prims(self):
        """(T, 4) float64: MinW, MaxW, DetailMinW, DetailMaxW per triangle."""
        if "prims" not in self._c:
            self._c["prims"] = np.array([[p["MinW"], p["MaxW"], p["DetailMinW"], p["DetailMaxW"]]
                                         for p in self.tp["TerrainMesh"][0]["TerrainPrimitive"]], np.float64).reshape(-1, 4)
        return self._c["prims"]

    @property
    def prim_bits(self):
        """(T, 4) uint32: the slabs as the file holds them (a NaN slab keeps its bit pattern, avadf NaN32)."""
        if "pbits" not in self._c:
            self._c["pbits"] = prim_bits(self.tp)
        return self._c["pbits"]

    @property
    def cull(self):
        """Cull buckets as arrays: start, count, handle (int64), lo, hi (B, 3 int64), and the QuadBuffer."""
        if "cull" not in self._c:
            ci = self.tp["CullingInfo"]
            bs = list(ci["CullBuckets"])
            self._c["cull"] = {"start": np.array([b["Start"] for b in bs], np.int64), "count": np.array([b["Count"] for b in bs], np.int64),
                               "lo": np.array([list(b["AABBMin"]) for b in bs], np.int64).reshape(-1, 3),
                               "hi": np.array([list(b["AABBMax"]) for b in bs], np.int64).reshape(-1, 3),
                               "handle": np.array([b["BFBCOcludeeHandle"] for b in bs], np.int64),
                               "qbuf": np.array(list(ci["QuadBuffer"]), np.int64)}
        return self._c["cull"]

    @property
    def phys(self):
        if "phys" not in self._c:
            p = [v for inst, v in zip(self.adf.instances, self.values) if self.lib[inst.type_hash].name == "PhysicsStreamPatchType"]
            self._c["phys"] = p[0] if p else None
        return self._c["phys"]

    @property
    def phys_raw(self):
        if "praw" not in self._c:
            self._c["praw"] = zlib.decompress(self.phys["ResourceContainer"].data)
        return self._c["praw"]


def prim_bits(tp):
    """(T, 4) uint32: a patch's TerrainPrimitive slabs as the file holds them (a NaN slab keeps its bit pattern, avadf NaN32)."""
    pr = tp["TerrainMesh"][0]["TerrainPrimitive"]
    b = np.array([[p[k] for k in ("MinW", "MaxW", "DetailMinW", "DetailMaxW")] for p in pr], np.float32).reshape(-1, 4).view(np.uint32).copy()
    for t, p in enumerate(pr):
        for k, key in enumerate(("MinW", "MaxW", "DetailMinW", "DetailMaxW")):
            if hasattr(p[key], "bits"):
                b[t, k] = p[key].bits
    return b


def pack_cull(c, lo, hi):
    """CullBuckets as the game holds them (18 B: Start, Count u16, AABBMin, AABBMax 3 x i16, occludee handle u16)."""
    a = np.zeros(len(c["start"]), np.dtype([("s", "<u2"), ("c", "<u2"), ("lo", "<i2", 3), ("hi", "<i2", 3), ("h", "<u2")]))
    a["s"], a["c"], a["lo"], a["hi"], a["h"] = c["start"], c["count"], lo, hi, c["handle"]
    return a.tobytes()


def edit_arrays(dec, E, collision=True):
    """The height edit of one patch as pure math (no file IO, `dec` untouched): returns (arrays, stats).

    arrays (bytes, in the layout the game holds them): positions (Vertices2, u32 x 3), displacement (u16 atlas), quad_infos (u32 x 6),
    primitives (f32 x 4: MinW, MaxW, DetailMinW, DetailMaxW), cull_buckets (18 B each), bbox (6 floats), and with `collision` and a
    physics container the refitted collision packfile (`collision`). Empty when the patch has no mesh. edit_patch writes them into
    the file; lt_live.py puts them in an LTP1 payload."""
    arrays, st, _ = _edit_core(dec, E, collision)
    return arrays, st


def _edit_core(dec, E, collision=True):
    lod, px, pz, tp = dec.lod, dec.px, dec.pz, dec.tp
    ox, oz, size = patch_box(lod, px, pz)
    st = {"texels": 0, "clamped": 0, "verts": 0, "plants": 0, "painted": 0, "b_dropped": 0}
    if not dec.has_mesh:
        return {}, st, None
    m0 = dec.mesh
    m = m0
    # control mesh: every Vertices2 position rises by the diff at it (quantised to the u16 Y step)
    rise_v = E.delta(m.p2[:, 0] + ox, m.p2[:, 2] + oz)
    raw_y = (m.pb[:, 0] >> 16).astype(np.int64)
    new_y = np.clip(np.rint(raw_y + rise_v * 65535 / 4352), 0, 65535).astype(np.int64)
    new_y = np.where(rise_v != 0, new_y, raw_y)
    plift = (new_y - raw_y) * 4352 / 65535
    moved_v = new_y != raw_y
    st["verts"] = int(moved_v.sum())
    pb = m.pb.copy()
    pb[:, 0] = (pb[:, 0] & 0xFFFF) | (new_y.astype(np.uint32) << 16)
    lift = plift[m.vpi]                                          # per Vertices entry
    e = m.texels(lift)
    surf_old = m.surface(dict(e, vl=np.zeros_like(e["vl"])))
    rise = E.delta(surf_old[:, 0] + ox, surf_old[:, 2] + oz)
    wabs = E.absolute(surf_old[:, 0] + ox, surf_old[:, 2] + oz)
    absadd = np.zeros(len(rise)) if wabs is None else wabs * (E.H.seabed(surf_old[:, 0] + ox, surf_old[:, 2] + oz) - surf_old[:, 1])
    absadd = np.where(np.abs(rise) > 0, absadd, 0.0)           # only where the layer edits (a site off the diff stays vanilla)
    rise = rise + absadd
    # first entry per texel decides its value (texels on shared edges belong to two triangles)
    lin = e["j"] * m.w + e["i"]
    _, first = np.unique(lin, return_index=True)
    f = first[(rise[first] - e["vl"][first] != 0) | (rise[first] != 0)]
    n = e["n"][f]
    nn = (n * n).sum(1)
    res = rise[f] - e["vl"][f]
    # Move along the texel's own direction n by t so the point lands on the shifted surface (old ground + diff), locally
    # planar: n.y t = (grad G + grad delta) . n.xz t + res  ->  t = res / (n.y - (gG + gD) . n.xz). Vanilla directions are
    # 3-D (A4: median 34 deg off vertical), so bump's res * n.y / |n|^2 (exact only for n along the surface normal) missed
    # by up to 45 cm on the test hill. Near-tangent directions fall back to that formula.
    qx, qz = surf_old[f, 0] + ox, surf_old[f, 2] + oz
    gx, gz = E.slope(qx, qz)
    den = n[:, 1] - gx * n[:, 0] - gz * n[:, 2]
    safe = np.abs(den) > 0.2 * np.sqrt(np.maximum(nn, 1e-12))
    t = np.where(safe, res / np.where(safe, den, 1.0), res * n[:, 1] / np.maximum(nn, 1e-12))
    # Newton on the exact target (the diff is curved: a 25 m hill of sigma 25 m bends within the metres a texel slides):
    # f(t) = vl + n.y t - (G(q + n.xz t) - G(q)) - delta(q + n.xz t) = 0, G = the decoded vanilla grid
    g0 = E.H.seabed(qx, qz)

    def resid(t_):
        x1_, z1_ = qx + n[:, 0] * t_, qz + n[:, 2] * t_
        return e["vl"][f] + n[:, 1] * t_ - (E.H.seabed(x1_, z1_) - g0) - E.delta(x1_, z1_) - absadd[f], x1_, z1_
    best_t, (best_f, x1_, z1_) = t, resid(t)
    for _ in range(6):                        # damped: a step is kept only where it lowers |f| (cliffs, near-tangent n)
        sx, sz = E.slope(x1_, z1_)
        d1 = n[:, 1] - sx * n[:, 0] - sz * n[:, 2]
        ok1 = np.abs(d1) > 0.2 * np.sqrt(np.maximum(nn, 1e-12))
        t_new = np.where(ok1, best_t - best_f / np.where(ok1, d1, 1.0), best_t)
        f_new, xn, zn = resid(t_new)
        better = np.abs(f_new) < np.abs(best_f)
        best_t, best_f = np.where(better, t_new, best_t), np.where(better, f_new, best_f)
        x1_, z1_ = np.where(better, xn, x1_), np.where(better, zn, z1_)
    t = best_t
    dnew = m.dval(e["i"][f], e["j"][f]) + np.where(nn > 1e-6, t, 0.0)
    q = np.rint((dnew / m.drng + 1) * 65535 / 2)
    st["clamped"] = int(((q < 0) | (q > 65535)).sum())
    q = np.clip(q, 0, 65535).astype(np.uint16)
    disp = m.disp.copy()
    old_q = disp[e["j"][f], e["i"][f]].astype(np.int64)
    disp[e["j"][f], e["i"][f]] = q
    st["texels"] = int((q.astype(np.int64) != old_q).sum())
    # gutter texels (outside every triangle, the surface continued past the tile edge): the change of their covered neighbour
    cov = np.zeros((m.h, m.w), bool)
    cov[e["j"], e["i"]] = True
    dq = np.zeros((m.h, m.w), np.int64)
    dq[e["j"][f], e["i"][f]] = q.astype(np.int64) - old_q
    for dj, di in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
        src = np.roll(np.roll(dq, dj, 0), di, 1)
        srcc = np.roll(np.roll(cov, dj, 0), di, 1)
        g = ~cov & srcc & (src != 0)
        disp[g] = np.clip(disp[g].astype(np.int64) + src[g], 0, 65535).astype(np.uint16)
        cov = cov | g
    arrays = {"displacement": disp.tobytes(), "positions": pb.astype("<u4").tobytes()}
    m = copy.copy(m0)                               # the edited mesh; m0 (the cache) stays as decoded
    m.pb = pb
    m._positions()
    m.disp = disp
    # new surface (with the lifted control mesh) of every entry
    e2 = m.texels()
    pts = m.surface(e2)
    moved_tri = np.zeros(len(m.idx) // 3, bool)
    tri = m.idx.reshape(-1, 3)
    moved_tri |= moved_v[m.vpi[tri]].any(1)
    lin2 = e2["j"] * m.w + e2["i"]
    chg = np.zeros(m.h * m.w, bool)
    chg[lin[f][q.astype(np.int64) != old_q]] = True
    moved_tri[np.unique(e2["t"][chg[lin2]])] = True
    # W slabs: MinW = -min(n.P), MaxW = -max(n.P), n = face normal of the (lifted) triangle
    P = m.p2[m.vpi[tri]]
    fn = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    dots = (fn[e2["t"]] * pts).sum(1)
    T = len(tri)
    dmax = np.full(T, -np.inf)
    dmin = np.full(T, np.inf)
    np.maximum.at(dmax, e2["t"], dots)
    np.minimum.at(dmin, e2["t"], dots)
    lifted_tri = moved_v[m.vpi[tri]].any(1)
    pr = dec.prims.copy()                              # columns MinW, MaxW, DetailMinW, DetailMaxW
    sel_t = moved_tri & np.isfinite(dmax)
    lt_, nt_ = sel_t & lifted_tri, sel_t & ~lifted_tri
    for k in (1, 3):
        pr[lt_, k] = -(dmax[lt_] + 4)
        pr[nt_, k] = np.where(-(dmax[nt_] + 3) < pr[nt_, k], -(dmax[nt_] + 3), pr[nt_, k])      # python min(): a NaN slab stays
    for k in (0, 2):
        pr[lt_, k] = -(dmin[lt_] - 4)
        pr[nt_, k] = np.where(-(dmin[nt_] - 3) > pr[nt_, k], -(dmin[nt_] - 3), pr[nt_, k])
    pchg = (pr != dec.prims) & ~(np.isnan(pr) & np.isnan(dec.prims))          # a NaN slab stays as the file has it
    arrays["primitives"] = np.where(pchg, pr.astype("<f4").view(np.uint32), dec.prim_bits).astype("<u4").tobytes()
    # quads: triangle -> quad, touched quads get fresh spheres; cull buckets and the mesh box grow to the new surface
    nq = len(m.quads) // 24
    qi = m.quads.copy().view("<u4").reshape(nq, 6)
    first_t = (qi[:, 0] & 0x7FFFFF).astype(np.int64)
    cnt_t = (qi[:, 0] >> 24).astype(np.int64)
    quad_of = np.full(T, -1, np.int64)
    for qq in range(nq):
        quad_of[first_t[qq]:first_t[qq] + cnt_t[qq]] = qq
    tq = quad_of[e2["t"]]
    touched = np.zeros(nq, bool)
    mq = quad_of[moved_tri]
    touched[mq[mq >= 0]] = True
    sel = touched[tq] & (tq >= 0)
    qlo = np.full((nq, 3), np.inf)
    qhi = np.full((nq, 3), -np.inf)
    for k in range(3):
        np.minimum.at(qlo[:, k], tq[sel], pts[sel, k])
        np.maximum.at(qhi[:, k], tq[sel], pts[sel, k])
    unit = 4 * 2 ** (lod - 9)
    unit_r = unit * math.sqrt(3)
    with np.errstate(invalid="ignore"):
        cen = np.rint(np.where(np.isfinite(qlo), (qlo + qhi) / 2, 0.0) / unit)
    dist = np.linalg.norm(pts[sel] - cen[tq[sel]] * unit, axis=1)
    rad = np.zeros(nq)
    np.maximum.at(rad, tq[sel], dist)
    too_big = 0
    for qq in np.nonzero(touched & np.isfinite(qlo[:, 0]))[0]:
        r = rad[qq] + 0.5
        nr = max(0, math.ceil(r / unit_r) - 1)
        cx_, cy_, cz_ = (int(v) for v in cen[qq])
        if nr > 15:                    # never capped: the vanilla mesh is kept, so a quad cannot be split (docs/terrain.md "Steep ground")
            raise SystemExit(f"patch {lod}_{px}_{pz}: the edit makes a vanilla quad at ({ox + cx_ * unit:.0f}, {oz + cz_ * unit:.0f}) need "
                             f"sphere code {nr} (> 15, the 4-bit maximum: {16 * unit_r:.0f} m): the ground there is too steep for the "
                             "game's own mesh; smooth or lower the edit")
        qx, qz = cx_ + 64, cz_ + 64
        assert 0 <= qx < 256 and 0 <= qz < 256 and 0 <= cy_ < 4096, (qq, cen[qq])
        qi[qq, 4] = qx | cy_ << 8 | qz << 20 | nr << 28
    st["too_big"] = too_big
    arrays["quad_infos"] = qi.astype("<u4").tobytes()
    c = dec.cull
    top_q = np.where(touched, qhi[:, 1], -np.inf)
    bot_q = np.where(touched, qlo[:, 1], np.inf)
    lo, hi = c["lo"].copy(), c["hi"].copy()
    for b in range(len(c["start"])):
        mem = c["qbuf"][c["start"][b]:c["start"][b] + c["count"][b]]
        mem = mem[touched[mem]]
        if len(mem):
            hi[b, 1] = max(hi[b, 1], math.ceil(top_q[mem].max() + 1))
            lo[b, 1] = min(lo[b, 1], math.floor(bot_q[mem].min() - 1))
    arrays["cull_buckets"] = pack_cull(c, lo, hi)
    bb = [float(v) for v in tp["TerrainMesh"][0]["BoundingBox"]]
    if touched.any():
        bb[4] = max(bb[4], math.ceil(top_q.max() + 1))
        bb[1] = min(bb[1], math.floor(bot_q.min() - 1))
    arrays["bbox"] = bb
    # collision (LOD 9): grow the leaves of the moved triangles to their new points + 2 m, refit the tree
    if collision and dec.phys is not None and moved_tri.any():
        import terrain_physics
        praw = dec.phys_raw
        pf = terrain_physics.Packfile(praw)
        key_of = {t: k for k, t in enumerate(pf.primitive_triangles(arrays["quad_infos"]))}
        tlo = np.full((T, 3), np.inf)
        thi = np.full((T, 3), -np.inf)
        for k in range(3):
            np.minimum.at(tlo[:, k], e2["t"], pts[:, k])
            np.maximum.at(thi[:, k], e2["t"], pts[:, k])
        grow = {key_of[int(t)]: ((tlo[t] - 2).tolist(), (thi[t] + 2).tolist())
                for t in np.nonzero(moved_tri & np.isfinite(tlo[:, 0]))[0] if int(t) in key_of}
        terrain_physics.refit(pf, grow, root_step=terrain_physics.ROOT_STEP)
        assert len(pf.d) == len(praw)
        arrays["collision"] = bytes(pf.d)
        arrays["collision_tree"] = terrain_physics.tree_bytes(pf)  # what the live editor writes into the loaded packfile (LT-3)
        st["leaves"] = len(grow)
    ctx = {"m": m, "e2": e2, "pts": pts, "pr": pr, "pchg": pchg, "lo": lo, "hi": hi}
    return arrays, st, ctx


def record_xz(X, Z, tsize, ox, oz):
    """World (x, z) float64 arrays of vegetation instance records (X, Z: u16, the position in their tile in 1/65536 of its side) of the tile whose
    corner is (ox, oz) and whose side is tsize m. edit_patch clears records with it, and so does the live roads' vegetation worker
    (lt_ground.veg_blocks): one expression, so a record on a clearing's border lands on the same side in both."""
    return np.asarray(X, np.float64) / 65536 * tsize + ox, np.asarray(Z, np.float64) / 65536 * tsize + oz


def edit_patch(lod, px, pz, E, out_dir, cache=None):
    """Rewrite one vanilla patch with the edit. Returns (dst or None, stats)."""
    dec = Decoded.load(lod, px, pz, cache)
    adf, lib, values, tp = dec.adf, dec.lib, dec.values, dec.tp
    ox, oz, size = patch_box(lod, px, pz)
    arrays, st, ctx = _edit_core(dec, E)
    if ctx is not None:
        m, e2, pts = ctx["m"], ctx["e2"], ctx["pts"]
        mesh = tp["TerrainMesh"][0]
        terrain_edit.set_buffer(tp["TerrainDisplacementTexture"]["Displacement"], arrays["displacement"])
        terrain_edit.set_buffer(mesh["Vertices2"], arrays["positions"])
        terrain_edit.set_buffer(mesh["QuadInfos"], arrays["quad_infos"])
        prims = mesh["TerrainPrimitive"]
        for t, k in zip(*np.nonzero(ctx["pchg"])):
            prims[int(t)][("MinW", "MaxW", "DetailMinW", "DetailMaxW")[k]] = float(ctx["pr"][t, k])
        for b, bucket in enumerate(tp["CullingInfo"]["CullBuckets"]):
            bucket["AABBMax"][1] = int(ctx["hi"][b, 1])
            bucket["AABBMin"][1] = int(ctx["lo"][b, 1])
        bb = mesh["BoundingBox"]
        bb[4], bb[1] = arrays["bbox"][4], arrays["bbox"][1]
        if "collision" in arrays:
            terrain_edit.set_buffer(dec.phys["ResourceContainer"], arrays["collision"])
        # paint (LOD 9 material map, half resolution: duplex texel (i, j) = atlas texel (2i, 2j))
        if lod == 9 and (E.paint or E.sites is not None):
            dt = tp["TerrainMaterialDuplexTexture"]
            dw, dh = dt["Width"], dt["Height"]
            mat = np.frombuffer(zlib.decompress(dt["Data"].data), "<u4").reshape(dh, dw).copy()
            ev = (e2["i"] % 2 == 0) & (e2["j"] % 2 == 0)
            di, dj = e2["i"][ev] // 2, e2["j"][ev] // 2
            ok = (di < dw) & (dj < dh)
            di, dj, pp = di[ok], dj[ok], pts[ev][ok]
            mid, wt = E.painted(pp[:, 0] + ox, pp[:, 2] + oz)
            hit = mid >= 0
            if hit.any():
                code = (0xd | mid[hit].astype(np.uint64) << 4 | wt[hit].astype(np.uint64) << 14 | np.uint64(1023) << 17).astype(np.uint32)
                mat[dj[hit], di[hit]] = code
                st["painted"] = int(len(np.unique(dj[hit] * dw + di[hit])))
                nt = tp["TerrainNormalTexture"]
                normal = np.frombuffer(zlib.decompress(nt["NormalTexture"].data), np.uint8).reshape(m.h, m.w, 4)
                region = np.zeros((dh, dw), bool)
                region[dj[hit], di[hit]] = True
                mat, st["b_dropped"] = limit_keys_near(mat, normal, region)
                terrain_edit.set_buffer(dt["Data"], mat.astype("<u4").tobytes())
        # S3D: the 3D sculpt, cut into the edited patch (after the paint: the fill takes the painted material where it rebuilds ground)
        if lod == 9 and E.s3d is not None and E.s3d.touches((ox, oz, ox + size, oz + size)):
            try:
                r = sculpt_fill(tp, dec.phys, E, px, pz)
            except SystemExit as e:              # the kernel cannot bake it here (patch border, atlas full): vanilla's ground stays, said loudly
                st["sculpt_refused"] = str(e)
                r = None
            if r is not None:
                st["sculpt"] = r
    # world audio points (T5): land points sit on the ground, so they move with it (sea points stay at sea level); bounds refit
    for inst, v in zip(adf.instances, values):
        if lib[inst.type_hash].name != "WorldAudioPatchData":
            continue
        for e in v["ZoneData"]:
            if e["ZoneIndex"] == 0 or not len(e["Points"]):
                continue
            p = np.array(e["Points"], np.float64).reshape(-1, 4, 4)
            r = E.delta(p[:, 0], p[:, 2])
            if not (r != 0).any():
                continue
            p[:, 1] += r
            e["Points"][:] = [float(f) for f in p.reshape(-1).astype(np.float32)]
            e["MinBounds"][1] = float(np.float32(p[:, 1].min()))
            e["MaxBounds"][1] = float(np.float32(p[:, 1].max()))
            st["audio"] = st.get("audio", 0) + int((r != 0).sum())
    # vegetation instances: absolute heights (Y = world m * 4096, 24 bit) in tiles of the block's PatchLod
    for inst, v in zip(adf.instances, values):
        if lib[inst.type_hash].name != "InstanceDataPatch":
            continue
        tsize = 512 * 2 ** (v["PatchLod"] - 9)
        tx, tz = -16384 + v["PatchX"] * tsize, -16384 + v["PatchZ"] * tsize
        for layer in v["InstanceDataLayers"]:
            its = layer["Instances"]
            if not its:
                continue
            xs, zs = record_xz([it["X"] for it in its], [it["Z"] for it in its], tsize, tx, tz)
            gone = E.cleared(xs, zs) | E.sculpt_gone(xs, [it["Y"] / 4096 for it in its], zs)
            if gone.any():                    # trees / plants of the old ground in a site's clear radius (an island clears them)
                from avadf.values import Array
                keep = [it for it, g in zip(its, gone) if not g]
                layer["Instances"] = its = Array(its.type, keep, own_storage=its.own_storage or bool(keep))
                dbg = layer.get("VegetationDebugData") if hasattr(layer, "get") else None
                if dbg is not None and "NumInstances" in dbg["Stats"]:
                    dbg["Stats"]["NumInstances"] = len(keep)
                st["cleared"] = st.get("cleared", 0) + int(gone.sum())
                if not keep:
                    continue
                xs, zs = xs[~gone], zs[~gone]
            r = E.delta(xs, zs)
            if not (r != 0).any():
                continue
            for it, rr in zip(its, r):
                if rr != 0:
                    it["Y"] = min((1 << 24) - 1, max(0, it["Y"] + round(float(rr) * 4096)))
            layer["BoundingMax"][1] += float(max(0.0, r.max()))
            layer["BoundingMin"][1] += float(min(0.0, r.min()))
            st["plants"] += int((r != 0).sum())
    if st.get("cleared") and lod >= 10:
        values[0]["DynamicMemoryRequirements"] -= 24 * st["cleared"]   # 24 B per vegetation instance (terrain_gen, LOD 10-12)
    if not (st["texels"] or st["verts"] or st["plants"] or st["painted"] or st.get("cleared") or st.get("sculpt")):
        return None, st
    dst = os.path.join(out_dir, os.path.basename(patch_path(lod, px, pz)))
    terrain_edit.save(adf, lib, values, dst)
    return dst, st


BARE = 1009          # S3D: the material of a texel the old surface has none for (terrain_gen's bed / pad: bare ground)


def fill_rock(mat):
    """The rock of a sculpt on this patch (terrain_gen.rock_rule): of the kind the patch has most of, the mountain's where it has none. mat: its duplex words."""
    ids, n = np.unique((mat >> 4) & 1023, return_counts=True)
    seen = [(int(m), int(k)) for m, k in zip(ids, n) if terrain_gen.is_rock(int(m))]
    return terrain_gen.rock_rule([*seen, *((m, 0) for m in terrain_gen.ROCK_FAMILIES[""])])


def _tex(t, key):
    return zlib.decompress(t[key].data)


def sculpt_fill(tp, phys, E, px, pz):
    """S3D on vanilla land: the layer's 3D sculpt baked into this LOD 9 patch (`tp`, as the height edit left it), in place: a hole of whole
    vanilla quad groups round the sculpt, filled by the one mesher and the builder's writer and spliced in (kern/src/vanilla.rs
    `jc3_vanilla_fill`; build/s3d/board/b-vanilla-sculpt-plan.md). Everything vanilla had outside the hole stays as it was, the rim too.
    Returns its stats, None when the patch holds no sculpt quad; SystemExit with the kernel's text when it cannot be baked."""
    import native_patch
    lod = 9
    ox, oz, _ = patch_box(lod, px, pz)
    m = Mesh(tp, lod)
    mesh = tp["TerrainMesh"][0]
    T = len(m.idx) // 3
    e = m.texels()
    pts = m.surface(e)
    lo, hi = np.full((T, 3), np.inf), np.full((T, 3), -np.inf)
    for k in range(3):
        np.minimum.at(lo[:, k], e["t"], pts[:, k])
        np.maximum.at(hi[:, k], e["t"], pts[:, k])
    tri = m.idx.reshape(T, 3)
    vp = m.p2[m.vpi[tri]]                                       # a triangle without texels: its corners
    none = ~np.isfinite(lo[:, 0])
    lo[none], hi[none] = vp[none].min(1), vp[none].max(1)
    dt = tp["TerrainMaterialDuplexTexture"]
    dw, dh = dt["Width"], dt["Height"]
    mat = np.frombuffer(_tex(dt, "Data"), "<u4").reshape(dh, dw)
    ev = (e["i"] % 2 == 0) & (e["j"] % 2 == 0)
    di, dj = e["i"][ev] // 2, e["j"][ev] // 2
    ok = (di < dw) & (dj < dh)
    lin, first = np.unique(dj[ok] * dw + di[ok], return_index=True)
    pp = pts[ev][ok][first]
    ind_t = tp["TerrainIndirectionTexture"]
    ind = np.frombuffer(_tex(ind_t, "Data"), "<f4")
    ss = np.frombuffer(_tex(tp["TerrainSSDFAtlas"], "Data"), np.uint8).reshape(-1, 256)
    if len(np.unique(ind)) == 1:
        new_ind = float(ind[0])
    else:
        new_ind = next((float(i) for i in range(len(ss)) if (ss[i] == 255).all()), 0.0)
    ci = tp["CullingInfo"]
    arrays = {
        "index": m.idx.astype(np.uint32), "verts": np.frombuffer(zlib.decompress(mesh["Vertices"].data), "<u4"), "pos": m.pb.astype(np.uint32).ravel(),
        "qinfo": m.quads.view("<u4"), "tri_idx": np.frombuffer(zlib.decompress(mesh["TriangleIndices"].data), "<u4"),
        "group_tri": np.frombuffer(zlib.decompress(mesh["GroupTriIndices"].data), np.uint8), "prims": prim_bits(tp).ravel(),
        "buckets": np.array([[b["Start"], b["Count"], *b["AABBMin"], *b["AABBMax"], b["BFBCOcludeeHandle"]] for b in ci["CullBuckets"]], np.int32).ravel(),
        "qbuf": np.array(list(ci["QuadBuffer"]), np.uint16), "bbox": np.array([float(v) for v in mesh["BoundingBox"]]),
        "tri_boxes": np.concatenate([lo, hi], 1).ravel(), "aw": m.w, "ah": m.h, "disp": m.disp,
        "normal": np.frombuffer(_tex(tp["TerrainNormalTexture"], "NormalTexture"), np.uint8),
        "tmap": np.frombuffer(_tex(tp["TerrainTriangleMapTexture"], "Data"), np.uint8), "duplex": mat.ravel(),
        "color": np.frombuffer(_tex(tp["TerrainColorTexture"], "Data"), "<u4"),
        "baked": np.frombuffer(_tex(tp["BakedDetailedDisplacementTexture"], "Data"), "<u2"),
        "indir": ind, "indir_w": ind_t["Width"], "indir_h": ind_t["Height"], "indir_new": new_ind,
        "mat_xz": np.stack([pp[:, 0] + ox, pp[:, 2] + oz], -1).ravel(), "mat_word": mat.ravel()[lin].astype(np.uint32),
        "bare": 0xd | BARE << 4 | 6 << 14 | 1023 << 17, "grey": 127 | 127 << 8 | 127 << 16 | 255 << 24, "rule": np.array(fill_rock(mat), np.int64).ravel(),
        # the displaced surface texel by texel (the band's 3-D ground in the kernel: a cliff stays a cliff)
        "surf_st": np.stack([e["i"], e["j"]], -1).astype(np.int32).ravel(), "surf_p": pts.astype(np.float64).ravel(), "surf_t": e["t"].astype(np.uint32),
    }
    if arrays["tri_idx"].size == 0 or arrays["qbuf"].size != len(m.quads) // 24:
        raise SystemExit(f"patch 09_{px}_{pz}: an unexpected vanilla layout for the sculpt fill")
    out = native_patch.vanilla_fill(E.s3d, px, pz, ox, oz, arrays)
    if not out:
        return None
    a = lambda name, dt_: np.frombuffer(out[name], dt_)          # noqa: E731
    st = a("stats", "<f8")
    aw, ah, iw, ih = (int(v) for v in a("sizes", "<i8"))
    # the mesh
    terrain_edit.set_buffer(mesh["Indices"], a("index", "<u4").astype("<u2").tobytes())
    mesh["UncompressedIndexSize"] = a("index", "<u4").size * 2
    for key, size_key, name in (("Vertices", "UncompressedVertexSize", "verts"), ("Vertices2", "UncompressedVertexSize2", "pos"),
                                ("QuadInfos", "UncompressedQuadInfosSize", "qinfo"), ("TriangleIndices", "UncompressedTriangleIndicesSize", "tri_idx"),
                                ("GroupTriIndices", "UncompressedGroupTriIndicesSize", "group_tri")):
        terrain_edit.set_buffer(mesh[key], out[name])
        mesh[size_key] = len(out[name])
    prims = mesh["TerrainPrimitive"]
    kept = a("kept_tris", "<u4")
    pb = a("prims", "<u4").reshape(-1, 4)
    keys = ("MinW", "MaxW", "DetailMinW", "DetailMaxW")
    new = [copy.copy(prims[int(t)]) for t in kept]          # (a kept triangle split at T vertices: its pieces share its slab)
    for row in pb[len(kept):]:
        p = copy.copy(prims[0])
        for k, key in enumerate(keys):
            p[key] = float(row[k:k + 1].view("<f4")[0])
        new.append(p)
    from avadf.values import Array
    mesh["TerrainPrimitive"] = Array(prims.type, new, own_storage=prims.own_storage)
    mesh["BoundingBox"][:] = [float(v) for v in a("bbox", "<f8")]
    bk = a("buckets", "<i4").reshape(-1, 9)
    tmpl = ci["CullBuckets"][0]
    bl = []
    for b in bk:
        c = copy.deepcopy(tmpl)
        c["Start"], c["Count"], c["BFBCOcludeeHandle"] = int(b[0]), int(b[1]), int(b[8])
        c["AABBMin"][:] = [int(v) for v in b[2:5]]
        c["AABBMax"][:] = [int(v) for v in b[5:8]]
        bl.append(c)
    ci["CullBuckets"] = Array(ci["CullBuckets"].type, bl, own_storage=ci["CullBuckets"].own_storage)
    ci["QuadBuffer"] = Array(ci["QuadBuffer"].type, [int(v) for v in a("qbuf", "<u2")], own_storage=ci["QuadBuffer"].own_storage)
    # the textures
    for key, field, name, w, h, bpp in (("TerrainDisplacementTexture", "Displacement", "disp", aw, ah, 2), ("TerrainNormalTexture", "NormalTexture", "normal", aw, ah, 4),
                                       ("TerrainTriangleMapTexture", "Data", "tmap", aw, ah, 1), ("TerrainMaterialDuplexTexture", "Data", "duplex", aw // 2, ah // 2, 4),
                                       ("TerrainColorTexture", "Data", "color", aw // 2, ah // 2, 4),
                                       ("BakedDetailedDisplacementTexture", "Data", "baked", aw // 2, ah // 2, 2), ("TerrainIndirectionTexture", "Data", "indir", iw, ih, 4)):
        t = tp[key]
        if len(out[name]) != w * h * bpp:
            raise SystemExit(f"patch 09_{px}_{pz}: the sculpt fill's {name} has {len(out[name])} bytes, not {w} x {h} x {bpp}")
        terrain_edit.set_buffer(t[field], out[name])
        t["Width"], t["Height"], t["UncompressedSize"] = w, h, len(out[name])
    # the 4-key rule round the fill's material texels (vanilla's own cells stay as shipped)
    dt = tp["TerrainMaterialDuplexTexture"]
    mat2 = np.frombuffer(_tex(dt, "Data"), "<u4").reshape(ah // 2, aw // 2).copy()
    region = a("fillmask", np.uint8).reshape(mat2.shape) > 0
    nrm2 = np.frombuffer(_tex(tp["TerrainNormalTexture"], "NormalTexture"), np.uint8).reshape(ah, aw, 4)
    mat2, dropped = limit_keys_near(mat2, nrm2, region)
    terrain_edit.set_buffer(dt["Data"], mat2.astype("<u4").tobytes())
    # the collision
    if phys is not None:
        terrain_edit.set_buffer(phys["ResourceContainer"], out["collision"])
        phys["ResourceContainerSizeUnpacked"] = len(out["collision"])
    names = ("hole_quads", "lattice_quads", "band_tris", "atlas_rows", "atlas_h", "buckets", "bare_texels", "band_texels", "clamped", "miss",
             "box_x0", "box_z0", "box_x1", "box_z1", "sculpt_quads", "flipped_edges", "ground3_texels", "stretch_pairs", "stretch_all", "stretch_x",
             "stretch_z", "step_aim")
    r = {k: float(v) for k, v in zip(names, st)}
    r["b_dropped"] = int(dropped)
    r["loop"] = a("loop", "<f8").reshape(-1, 2).tolist()
    return r


def sphere_out(m, e, s):
    """Per quad: how far (m) its farthest texel lies outside its bounding sphere (QuadInfos +16), -inf for quads without texels."""
    nq = len(m.quads) // 24
    qi = m.quads.view("<u4").reshape(nq, 6)
    unit = 4 * 2 ** (m.lod - 9)
    sph = qi[:, 4]
    c = np.stack([(sph & 255).astype(np.int64) - 64, (sph >> 8) & 4095, ((sph >> 20) & 255).astype(np.int64) - 64], -1) * unit
    rad = (((sph >> 28) & 15) + 1) * math.sqrt(3) * unit
    first_t = (qi[:, 0] & 0x7FFFFF).astype(np.int64)
    cnt_t = (qi[:, 0] >> 24).astype(np.int64)
    quad_of = np.full(len(m.idx) // 3, -1, np.int64)
    for qq in range(nq):
        quad_of[first_t[qq]:first_t[qq] + cnt_t[qq]] = qq
    tq = quad_of[e["t"]]
    ok = tq >= 0
    out = np.full(nq, -np.inf)
    np.maximum.at(out, tq[ok], np.linalg.norm(s[ok] - c[tq[ok]], axis=1) - rad[tq[ok]])
    return out


def limit_keys_near(mat, normal, region):
    """terrain_gen.limit_cell_keys restricted to the cells round the painted texels (vanilla's own cells over the limit, 0.01-0.03 %,
    stay as vanilla shipped them). Returns (mat, B entries dropped)."""
    ys, xs = np.nonzero(region)
    y0, y1 = max(0, ys.min() - 2), min(mat.shape[0], ys.max() + 3)
    x0, x1 = max(0, xs.min() - 2), min(mat.shape[1], xs.max() + 3)
    sub = mat[y0:y1, x0:x1]
    nsub = normal[2 * y0:2 * y1, 2 * x0:2 * x1]
    fixed, _ = terrain_gen.limit_cell_keys(sub, nsub)
    # keep vanilla's own over-limit cells away from the paint untouched: only accept changes near painted texels
    near = np.zeros(sub.shape, bool)
    r = region[y0:y1, x0:x1]
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            near |= np.roll(np.roll(r, dy, 0), dx, 1)
    out = mat.copy()
    out[y0:y1, x0:x1] = np.where(near, fixed, sub)
    return out, int((out != mat).sum())


# ---------------------------------------------------------------- check

def check_sculpt(name, tp, m1, E, cache=None):
    """Errors of a LOD 9 patch the 3D sculpt was baked into (sculpt_fill): vanilla's part is the height edit's output byte for byte (every Vertices2
    entry, so the rim, and every atlas row the edit wrote), the patch decodes texel by texel, and its surface has no NaN. The fill's own seams (no
    open edge over the whole patch) the kernel checked before it wrote."""
    lod, px, pz = (int(v) for v in name.split("_")[1:])
    dec = Decoded.load(lod, px, pz, cache)
    ref, _ = edit_arrays(dec, E, collision=False)
    m0 = dec.mesh
    pos0 = np.frombuffer(ref["positions"], "<u4").reshape(-1, 3) if "positions" in ref else m0.pb
    disp0 = np.frombuffer(ref["displacement"], "<u2").reshape(m0.h, m0.w) if "displacement" in ref else m0.disp
    errs = []
    if len(m1.pb) <= len(pos0) or not np.array_equal(m1.pb[:len(pos0)], pos0):
        errs.append(f"{name}: vanilla's control vertices are not the height edit's (the rim must not move)")
    # the kept quads (their atlas rects are still in QuadInfos) hold the height edit's texels, gutters included
    # (a band quad may sit in a freed slot with a hole quad's old rect: a kept quad is known by its rect, sphere and metric together)
    w0, w1 = m0.quads.view("<u4").reshape(-1, 6), m1.quads.view("<u4").reshape(-1, 6)
    r1 = {tuple(r) for r in w1[:, 2:6].tolist()}
    keep = np.zeros((m0.h, m0.w), bool)
    for r in w0[:, 2:6].tolist():
        if tuple(r) in r1:
            s0, t0, s1, t1 = r[0] & 0xFFFF, r[0] >> 16, r[1] & 0xFFFF, r[1] >> 16
            keep[t0:t1 + 2, s0:s1 + 2] = True
    if m1.h < m0.h or m1.w != m0.w or not np.array_equal(m1.disp[:m0.h][keep], disp0[keep]):
        errs.append(f"{name}: the kept vanilla quads' texels are not the height edit's")
    e = m1.texels()
    s = m1.surface(e)
    if not np.isfinite(s).all():
        errs.append(f"{name}: NaN in the sculpted surface")
    st = (f"{name}: 3D sculpt baked, {len(m1.quads) // 24} quads ({len(m0.quads) // 24} vanilla), atlas {m1.w}x{m1.h}"
          + (" ERRORS" if errs else " ok"))
    print(st)
    return errs


def check_patch(path, E, cache=None):
    """Errors (list of str) of one edited patch against its vanilla original and the edit."""
    name = os.path.basename(path)[:-len(".streampatch")]
    lod, px, pz = (int(v) for v in name.split("_")[1:])
    ox, oz, _ = patch_box(lod, px, pz)
    errs = []
    adf0, lib0, val0, _ = load_vanilla(lod, px, pz, cache)
    tp0 = _tp(adf0, lib0, val0)
    adf, lib, values = terrain_edit.load(path)
    tp = _tp(adf, lib, values)
    if (tp0 is None) != (tp is None):
        return [f"{name}: TerrainPatch presence differs from vanilla"]
    worst = 0.0
    if tp is not None and tp["TerrainMesh"]:
        m0, m1 = Mesh(tp0, lod), Mesh(tp, lod)
        if lod == 9 and E.s3d is not None and len(m0.pb) != len(m1.pb):
            return check_sculpt(name, tp, m1, E, cache)
        if len(m0.idx) != len(m1.idx) or len(m0.pb) != len(m1.pb):
            return [f"{name}: topology changed"]
        e0, e1 = m0.texels(), m1.texels()
        s0, s1 = m0.surface(e0), m1.surface(e1)
        # each texel moved along its own direction: it must sit on old ground + diff at its new X/Z. The old ground between
        # the two X/Z is the decoded grid's change (locally planar), so err = dY - dGrid - delta(new X/Z).
        x0_, z0_, x1_, z1_ = s0[:, 0] + ox, s0[:, 2] + oz, s1[:, 0] + ox, s1[:, 2] + oz
        want = E.delta(x1_, z1_) + E.H.seabed(x1_, z1_) - E.H.seabed(x0_, z0_)
        wabs = E.absolute(x1_, z1_)
        if wabs is not None:           # under pads / road beds the target is the baked heightmap itself (round 4)
            want = np.where(want != 0, want + wabs * (E.H(x1_, z1_) - s0[:, 1] - want), want)
        err = np.abs((s1[:, 1] - s0[:, 1]) - want)
        # a texel shared by two triangles holds one value: compare each texel's first entry only
        lin = e1["j"] * m1.w + e1["i"]
        _, first = np.unique(lin, return_index=True)
        worst = float(err[first].max()) if len(first) else 0.0
        bad = int((err[first] > MAX_ERR).sum())
        moved = max(1, int((np.abs(want[first]) > 0).sum()))
        if bad > MAX_BAD_SHARE * moved or worst > MAX_WORST:
            k = first[err[first] > MAX_ERR]
            gx, gz = E.slope(x1_[k], z1_[k])
            g0x, g0z = (np.asarray(v) for v in E.slope(x0_[k], z0_[k]))
            steep = float(np.hypot(gx - g0x, gz - g0z).max()) if len(k) else 0.0
            at = f" near X {x0_[k[np.argmax(err[k])]]:.0f}, Z {z0_[k[np.argmax(err[k])]]:.0f}" if len(k) else ""
            errs.append(f"{name}: {bad} of {moved} moved texels off the diff by > {MAX_ERR} m (max {worst:.3f} m){at}"
                        + (f"; the diff is steep there (slope change up to {steep:.1f}): vanilla's texels can only slide along their "
                           f"own directions, so walls steeper than about 45 deg cannot be cut into vanilla land. Widen the edit's "
                           f"slopes" if steep > 1 else ""))
        # quad spheres contain every point (as well as vanilla's own spheres did: a few vanilla quads poke out a little)
        o1, o0 = sphere_out(m1, e1, s1), sphere_out(m0, e0, s0)
        worse = (o1 > 0.5) & (o1 > o0 + 0.05)
        if worse.any():
            errs.append(f"{name}: {int(worse.sum())} quads whose sphere misses the surface by > 0.5 m (max {o1[worse].max():.2f} m)")
        bb = m1.mesh["BoundingBox"]
        # (as far past it as vanilla's own surface was: a few vanilla LOD 10 boxes miss their surface by ~2 m, and a trees-only edit keeps them)
        bb0 = m0.mesh["BoundingBox"]
        lo_ok, hi_ok = min(bb[1], s0[:, 1].min() if bb0[1] == bb[1] else bb[1]), max(bb[4], s0[:, 1].max() if bb0[4] == bb[4] else bb[4])
        if s1[:, 1].max() > hi_ok + 0.01 or s1[:, 1].min() < lo_ok - 0.01:
            errs.append(f"{name}: surface Y {s1[:, 1].min():.1f}..{s1[:, 1].max():.1f} outside the mesh box {bb[1]}..{bb[4]}")
        phys = [v for inst, v in zip(adf.instances, values) if lib[inst.type_hash].name == "PhysicsStreamPatchType"]
        if phys:
            import terrain_physics
            pf = terrain_physics.Packfile(zlib.decompress(phys[0]["ResourceContainer"].data))
            tri_of = pf.primitive_triangles(bytes(m1.quads))
            T = len(m1.idx) // 3
            tlo = np.full((T, 3), np.inf)
            thi = np.full((T, 3), -np.inf)
            for k in range(3):
                np.minimum.at(tlo[:, k], e1["t"], s1[:, k])
                np.maximum.at(thi[:, k], e1["t"], s1[:, k])
            prot = 0.0
            for _, (lo, hi), leaf, key in terrain_physics.walk(pf):
                if leaf and np.isfinite(tlo[tri_of[key], 0]):
                    t = tri_of[key]
                    prot = max(prot, float(max(lo[1] - tlo[t, 1], thi[t, 1] - hi[1])))
            if prot > 0.5:
                errs.append(f"{name}: a triangle sticks {prot:.2f} m out of its collision leaf box")
        if wabs is not None:           # every triangle's texels (not only the first entry) on a flat pad / road bed: <= 15 cm
            on = (wabs >= 0.99) & (np.abs(E.delta(x1_, z1_)) > 0)
            if on.any():
                off = float(np.abs(s1[on, 1] - E.H(x1_[on], z1_[on])).max())
                if off > 0.15:
                    errs.append(f"{name}: ground under a pad / road bed is up to {off:.2f} m off it")
        if lod == 9 and (E.paint or E.sites is not None):
            dt = tp["TerrainMaterialDuplexTexture"]
            field = "Data"
            dw, dh = dt["Width"], dt["Height"]
            mat = np.frombuffer(zlib.decompress(dt[field].data), "<u4").reshape(dh, dw)
            mat0 = np.frombuffer(zlib.decompress(tp0["TerrainMaterialDuplexTexture"][field].data), "<u4").reshape(dh, dw)
            nt = tp["TerrainNormalTexture"]
            normal = np.frombuffer(zlib.decompress(nt["NormalTexture"].data), np.uint8).reshape(m1.h, m1.w, 4)
            over = terrain_gen.count_cell_keys(mat, normal) > 4
            over0 = terrain_gen.count_cell_keys(mat0, normal) > 4
            new_over = int((over & ~over0).sum())
            if new_over:
                errs.append(f"{name}: {new_over} duplex cells over 4 material keys that vanilla did not have")
    print(f"{name}: {'OK' if not errs else 'ERRORS'} (worst diff error {worst * 100:.1f} cm" +
          (f", {bad} of {moved} moved texels > {MAX_ERR * 100:.0f} cm)" if tp is not None and tp["TerrainMesh"] else ")"))
    for e in errs:
        print("  ERROR " + e)
    return errs


# ---------------------------------------------------------------- CLI

_W = {}
# S3D: the share of a baked sculpt's texel steps over 6 m (the kernel's stretch stats) that gets the stretch warning (left where the atlas forced coarser
# tiles on steep faces, or where the 1.33 m floor stops them)
STRETCH_WARN = 0.01


def _init(a):
    _W["E"] = Edit(a["heightmap"], a["cx"], a["cz"], a["paint"], a.get("sites"), a.get("sculpt3d"))
    _W["a"] = a


def _touch_job(t):
    return t, _W["E"].touches(*t)


def _edit_job(t):
    a = _W["a"]
    lod, px, pz = t
    dst, st = edit_patch(lod, px, pz, _W["E"], a["out"], a["cache"])
    name = os.path.basename(patch_path(lod, px, pz))
    refused = (f"; WARNING 3D sculpt not baked here, the game's ground stays: {st['sculpt_refused']}" if st.get("sculpt_refused") else "")
    sc = st.get("sculpt") or {}
    if sc and sc.get("step_aim") not in (3.0, 0.0, None):   # the steep faces got fewer texels than the mesher aims at: vanilla's atlas here is full
        refused = (", steep faces at %s (vanilla's atlas is full)" % ("%.1f m texel steps" % sc["step_aim"] if sc.get("step_aim") else "3-texel tiles")) + refused
    if sc.get("stretch_all") and sc["stretch_pairs"] / sc["stretch_all"] > STRETCH_WARN:
        refused += ("; WARNING 3D sculpt texels stretch on steep faces at (%.0f, %.0f): %d of %d texel steps over 6 m%s"
                    % (sc["stretch_x"], sc["stretch_z"], sc["stretch_pairs"], sc["stretch_all"], " (vanilla's atlas here is full)" if sc.get("step_aim") not in (3.0, 0.0, None) else ""))
    if dst is None:
        return name, None, f"{name}: reached but unchanged, not written{refused}"
    return name, dst, (f"{name}: {st['texels']} texels, {st['verts']} vertices moved" + (f" (CLAMPED {st['clamped']})" if st["clamped"] else "") +
                       (f", {st['plants']} plants" if st["plants"] else "") + (f", {st['painted']} texels painted" if st["painted"] else "") +
                       (f", {st.get('leaves', 0)} collision leaves" if st.get("leaves") else "") +
                       (f", {st['b_dropped']} B dropped" if st["b_dropped"] else "") +
                       (f", {st['cleared']} trees / plants cleared" if st.get("cleared") else "") + (f", {st['too_big']} big spheres" if st.get("too_big") else "") +
                       (", 3D sculpt: %(hole_quads)d vanilla quads -> %(lattice_quads)d mesher quads (%(sculpt_quads)d sculpt) + %(band_tris)d band, atlas +%(atlas_rows)d rows"
                        % st["sculpt"] if st.get("sculpt") else "") +
                       refused)


def _check_job(f):
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        errs = check_patch(f, _W["E"], _W["a"]["cache"])
    return errs, buf.getvalue()


def _pool(a, fn, items, jobs):
    if jobs > 1 and len(items) > 1:
        import multiprocessing
        with multiprocessing.get_context("spawn").Pool(min(jobs, len(items)), _init, (a,)) as pool:
            return pool.map(fn, items, chunksize=1)
    _init(a)
    return [fn(i) for i in items]


def main(argv):
    opts = {"--cells": "1,1", "--res": "2049", "--cache": "", "--jobs": "1", "--heightmap": "", "--paint": "", "--lods": "9,10,11,12",
            "--report": "", "--view": "", "--sites": "", "--sculpt3d": ""}
    pos, it = [], iter(argv)
    for a in it:
        if a in opts:
            opts[a] = next(it)
        else:
            pos.append(a)
    if not pos:
        sys.exit(__doc__)
    if opts["--view"]:
        if not os.path.isdir(opts["--view"]):
            sys.exit(f"--view {opts['--view']}: no such merge view folder (build.py view)")
        os.environ[VIEW_ENV] = os.path.abspath(opts["--view"])
    jobs = int(opts["--jobs"]) or os.cpu_count() or 1
    cache = opts["--cache"] or None
    if pos[0] == "grid" and len(pos) == 4:
        build_grid(pos[1], int(pos[2]), int(pos[3]), tuple(int(v) for v in opts["--cells"].split(",")), int(opts["--res"]), cache, jobs)
    elif pos[0] == "edit" and len(pos) == 4 and opts["--heightmap"]:
        out, cx, cz = pos[1], int(pos[2]), int(pos[3])
        os.makedirs(out, exist_ok=True)
        a = {"heightmap": opts["--heightmap"], "cx": cx, "cz": cz, "paint": opts["--paint"] or None, "out": out, "cache": cache,
             "sites": opts["--sites"] or None, "sculpt3d": opts["--sculpt3d"] or None}
        H = terrain_gen.heightfield(cx, cz, heightmap=opts["--heightmap"])
        tasks = terrain_gen.cell_tasks(H, [int(v) for v in opts["--lods"].split(",")])
        reach = [t for t, hit in _pool(a, _touch_job, tasks, jobs) if hit]
        print(f"edit reaches {len(reach)} of {len(tasks)} patches")
        report = {}
        for name, dst, line in _pool(a, _edit_job, reach, jobs):
            print(line, flush=True)
            if dst:
                report[name] = {"cache": None, "hit": False}
        if opts["--report"]:
            json.dump(report, open(opts["--report"], "w"), indent=1)
        print(f"written: {len(report)} patches")
    elif pos[0] == "check" and len(pos) >= 2 and opts["--heightmap"]:
        files = []
        for p in pos[1:]:
            files += sorted(os.path.join(p, f) for f in os.listdir(p) if f.endswith(".streampatch")) if os.path.isdir(p) else [p]
        name = os.path.basename(files[0]) if files else ""
        cx = cz = 0
        if name:
            lod, px, pz = (int(v) for v in name[:-len(".streampatch")].split("_")[1:])
            n = 1 << (12 - lod)
            cx, cz = px // n, pz // n
        a = {"heightmap": opts["--heightmap"], "cx": cx, "cz": cz, "paint": opts["--paint"] or None, "out": None, "cache": cache,
             "sites": opts["--sites"] or None, "sculpt3d": opts["--sculpt3d"] or None}
        res = _pool(a, _check_job, files, jobs)
        bad = 0
        for errs, text in res:
            print(text, end="")
            bad += bool(errs)
        print(f"edited patches with errors: {bad} of {len(files)}")
        # the editor's build summary (godot/editor/ui/build_runner.gd check_results) looks for this island-check line in
        # work/terrain/check.log; without it every build of a vanilla-base project showed "a check FAILED" and stopped Play and the
        # auto-settle (found 2026-10-29, vanilla terrain test)
        print(f"files with errors: {bad} of {len(files)}")
        sys.exit(1 if bad else 0)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
