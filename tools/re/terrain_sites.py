"""Building sites on a heightmap island: flat pads blended into the slope, and tree-free clearings around them.

Usage (from workspace/):
  python tools/re/terrain_sites.py bake <sites.json> <in heightmap> <out.npy> [--res 2049] [--hm-range LO,HI]
                                        [--shore STEP,WIDTH,OFFSET]
      writes a float heightmap (metres above sea, row 0 = north, as terrain_gen.HeightmapIsland reads .npy) with every pad
      baked in, resampled to --res pixels per side (2049 = 2 m), so all tools that take --heightmap see the pads.
      --shore: waterline remap of the input heights before the pads (shore(); docs/terrain.md "Waterline").
      [--cells NX,NZ] [--fade M] [--lower] [--vanilla GRID.npy] (T2): an input over NX x NZ cells (--res stays per cell),
      the edge fade (default 250 m, 0 = none), heights below the old seabed kept; --vanilla = the input is a diff on the decoded
      vanilla ground (terrain_gen_vanilla.py grid). Any of them writes <out>.json, the extent sidecar terrain_gen reads.
      [--sculpt DIR] (H1): the layer's sculpt delta tiles (terrain_sculpt.py) added to the input before the fade / clamp.
  python tools/re/terrain_sites.py show <sites.json> <heightmap>     pad heights (auto = median of the ground under the pad)

sites.json: {"cell": [1, 4], "sites": [{"name", "x", "z", "yaw" (degrees, long axis from +X towards +Z), "length", "width"
(flat rectangle, m), "y" (world Y of the pad, or null = median ground), "clamp" (optional, [lo, hi] world Y, B1 bridges: instead
of a level, the ground under the rectangle is clamped into this range: a pillar foot's foundation reach), "blend" (m of slope blend outside the rectangle),
"clear" (m around the rectangle without trees), "surface" (optional, PAD: "asphalt" / "gravel" paints the rectangle with that
material, else the bare pad ground; a site without "building" is a pad without a building: it cuts no navmesh)}, ...],
"corridors" (optional, R6 roads/rails): [{"name", "points": [[x, z], ...] (dense centre line, closed loop), "half" (m: bare
ground "pad" up to this distance), "clear" (m: no trees up to this distance), "road_half" (optional, m: asphalt material
276 up to this distance, for roads), "ramp" (optional, m: the pad and asphalt edges become linear ramps this wide, centred on
half + 0.5 / road_half), "pad" (optional, false: no bare ground at all, a road on the natural ground), "flat" (optional, [[x, z, dx, dz], ...]: ends of
the line, with the direction out of it, that nothing reaches past: a road's round end would be painted on the hill over a tunnel's mouth)}]}. Corridors only clear and paint; their heights are baked by tools/re/r6_track.py bake.
Why "ramp": the terrain shader picks materials by bilinear-weighted sums of the 4 nearest duplex texels (2.67 m at LOD 9, grid
24). A step edge (0.5 m smoothstep) makes every texel all-or-nothing, so the border snaps to the texel grid (stair steps along
the road, docs/roads.md §6). A linear ramp at least ~2 texels wide keeps the weights linear in the distance across the border,
and the bilinear interpolation of a linear function puts the 50 % line on the true curve.
terrain_gen.py --sites <sites.json> then paints material 1009 (spawns nothing) under the rectangle and 160 (grass, no trees:
tools/re/veg_sets.py 160) in the clearing, and keeps the far forest and baked trees out of it (docs/terrain.md "Building sites").
"""
import json
import math
import os
import sys
import weakref

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import terrain_gen  # noqa: E402
import terrain_sculpt  # noqa: E402
import worldlayout  # noqa: E402


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------- which corridors and sites a query can meet
#
# A table holds every road and building of a world (Europe: 509 roads of 405,002 points, 280 sites); a query is a patch's trees or a
# bin of 128 m. Testing every corridor's every segment for each query made one LOD 12 patch of Europe cost 36 s (50 of 53 profiled
# seconds in corridor_dist). The helpers below rule a corridor or a site out from its bounding box, which changes no result:
# * a corridor none of whose segments is near the query has the distance inf at every point (corridor_dist's own answer), and clear /
#   floor / road then get exactly +0.0 from it, which np.maximum leaves out of a maximum that is never -0.0 (`_cullable`: the numbers
#   this is proved for);
# * a rectangle further from every point than its clearing (and than 1 m, floor's reach) gives exactly +0.0 as well (`_site_far`).
# tools/native/crates/texel/src/sites.rs holds the same reasoning for the terrain's texels.

FLAT_FALL = 4.0  # m of distance per metre past a corridor's flat end: its asphalt is gone 1.4 m past it, its clearing 3 m (tools/native texel/src/sites.rs: the same)
_SEG = {}       # id(P) -> (weakref to P, (A, B, min(A, B), max(A, B), box of P or None)): what corridor_dist needs of a corridor's points, made once


def _segments(P):
    e = _SEG.get(id(P))
    if e is not None and e[0]() is P:
        return e[1]
    A, B = P, np.roll(P, -1, 0)
    box = (float(P[:, 0].min()), float(P[:, 1].min()), float(P[:, 0].max()), float(P[:, 1].max())) if len(P) and np.isfinite(P).all() else None
    data = (A, B, np.minimum(A, B), np.maximum(A, B), box)
    try:
        key = id(P)
        _SEG[key] = (weakref.ref(P, lambda _r, key=key: _SEG.pop(key, None)), data)
    except TypeError:               # (not an ndarray: nothing to remember it by)
        pass
    return data


def _far(box, q, r):
    """True when no segment of a corridor with the point box `box` can be near the query box q = (x min, x max, z min, z max): every
    segment's box, widened by r, misses it (the widest of them is the point box widened by r)."""
    return box is not None and not (box[2] + r >= q[0] and box[0] - r <= q[1] and box[3] + r >= q[2] and box[1] - r <= q[3])


def _sane(*vs):
    return all(isinstance(v, (int, float)) and math.isfinite(v) and abs(v) < 1e9 for v in vs)


def _cullable(k):
    """True when a corridor that is nowhere near a query may be left out of clear / floor / road: each of them gives exactly 0 at an
    infinite distance (a ramp that is not positive, or a number that is not finite, is not reasoned about)."""
    if k.get("pad", True) and "half" not in k:      # floor() raises a KeyError for it: it still must, wherever the query lies
        return False
    return _sane(k["clear"], k.get("half", 0.0), k.get("road_half", 0.0)) and ("ramp" not in k or (_sane(k["ramp"]) and k["ramp"] > 0))


def _qbox(x, z):
    """(x min, x max, z min, z max) of a query, or None for an empty one."""
    return (x.min(), x.max(), z.min(), z.max()) if x.size and z.size else None


def _site_far(s, q, need):
    """True when the plain rectangle of site s is more than `need` m from every point of the query box q (and 1 m to spare): its
    nearest point is at most half its diagonal from its centre."""
    if q is None or "shape" in s or not _sane(s["x"], s["z"], s["length"], s["width"], need):
        return False
    r = math.hypot(s["length"], s["width"]) / 2 + max(need, 0.0) + 1.0
    return s["x"] + r < q[0] or s["x"] - r > q[1] or s["z"] + r < q[2] or s["z"] - r > q[3]


class Sites:
    def __init__(self, path):
        spec = json.load(open(path))
        self.cell = spec.get("cell", [1, 4])
        self.sites = spec["sites"]
        self.corridors = [dict(c, P=np.asarray(c["points"], float)) for c in spec.get("corridors", [])]

    def corridor_dist(self, c, x, z, binned=False, margin=0.0):
        """Distance (m) from a corridor's closed centre line; only segments near the query box are tested (`margin`: m of
        extra reach for callers that subtract it, clear(margin=))."""
        x, z = np.broadcast_arrays(np.asarray(x, float), np.asarray(z, float))
        d = np.full(x.shape, np.inf)
        if x.size == 0:
            return d
        A, B, seg_lo, seg_hi, box = _segments(c["P"])
        r = c["clear"] + 1.0 + margin
        q = _qbox(x, z)
        if _far(box, q, r):                         # no segment is near: what the test below would find, without making it
            return d
        if x.size > 4096 and not binned:
            # Large query (a texture's worth of points): one pass over every segment near the whole box costs |points| x
            # |segments|. Bin the points into 128 m cells and give each bin only the segments near it. Each point still gets
            # the exact distance to every segment within clear + 1 m of it, which is all that clear() / floor() / road() use
            # (they saturate beyond that), so their results are bit-identical (docs/sync-speed.md).
            fx, fz = x.ravel(), z.ravel()
            cell = (np.floor(fx / 128.0).astype(np.int64) << 24) + np.floor(fz / 128.0).astype(np.int64)
            order = np.argsort(cell, kind="stable")
            cuts = np.flatnonzero(np.diff(cell[order])) + 1
            out = np.empty(fx.shape)
            for idx in np.split(order, cuts):
                out[idx] = self.corridor_dist(c, fx[idx], fz[idx], True, margin)   # one bin: never split again
            return out.reshape(x.shape)
        lo = seg_lo - r
        hi = seg_hi + r
        near = (hi[:, 0] >= q[0]) & (lo[:, 0] <= q[1]) & (hi[:, 1] >= q[2]) & (lo[:, 1] <= q[3])
        for a, b in zip(A[near], B[near]):
            ab = b - a
            L2 = max(float(ab[0] * ab[0] + ab[1] * ab[1]), 1e-9)   # written out: `@` goes through BLAS (terrain_gen.dot3)
            t = np.clip(((x - a[0]) * ab[0] + (z - a[1]) * ab[1]) / L2, 0, 1)
            d = np.minimum(d, np.hypot(x - a[0] - t * ab[0], z - a[1] - t * ab[1]))
        line = d
        for x0, z0, dx, dz in c.get("flat", ()):    # past a flat end, where that end is the nearest of the line
            past = (x - x0) * dx + (z - z0) * dz
            d = np.where((past > 0) & (np.hypot(x - x0, z - z0) <= line + 1e-6), d + FLAT_FALL * past, d)
        return d

    def digest(self, box, margin=0.0):
        """Text that changes iff something that can influence a query inside box = (x0, z0, x1, z1) changes: the sites whose
        clearing (plus `margin`, the baked trees' extra clearance) reaches the box and, per corridor, its scalar fields and the
        segments within reach (per-patch cache keys of terrain_gen.py, docs/sync-speed.md)."""
        x0, z0, x1, z1 = box
        out = []
        for s in self.sites:
            r = math.hypot(s["length"], s["width"]) / 2 + max(s.get("clear", 20.0) + margin, s.get("blend", 15.0)) + 2.0
            if s["x"] + r >= x0 and s["x"] - r <= x1 and s["z"] + r >= z0 and s["z"] - r <= z1:
                out.append(json.dumps(s, sort_keys=True))
        for k in self.corridors:
            r = max(corridor_reach(k), k["clear"] + margin + 2.0)
            A, B, seg_lo, seg_hi, pbox = _segments(k["P"])
            if _far(pbox, (x0, x1, z0, z1), r):      # no segment within reach: nothing of this corridor is in the text
                continue
            lo, hi = seg_lo - r, seg_hi + r
            near = (hi[:, 0] >= x0) & (lo[:, 0] <= x1) & (hi[:, 1] >= z0) & (lo[:, 1] <= z1)
            if near.any():
                out.append(json.dumps({a: v for a, v in k.items() if a not in ("points", "P")}, sort_keys=True) + repr(
                    [(a.tolist(), b.tolist()) for a, b in zip(A[near], B[near])]))
        return "\n".join(out)

    def near_corridor(self, box, roads_only=True, margin=8.0):
        """True if a corridor's material edge (road: road_half, else max(half + 0.5, road_half), plus its ramp and `margin`
        m) reaches box = (x0, z0, x1, z1): the LOD 9 patches terrain_gen.py --fine-grid makes finer. roads_only: only
        corridors with "road_half" (asphalt)."""
        x0, z0, x1, z1 = box
        for k in self.corridors:
            if roads_only and "road_half" not in k:
                continue
            r = (k["road_half"] if roads_only else max(k.get("half", 0.0) + 0.5, k.get("road_half", 0.0))) + k.get("ramp", 0.0)
            P = k["P"]
            seg = np.hypot(*(np.roll(P, -1, 0) - P).T).max() / 2         # dense centre line: test the points, widened
            r += margin + seg
            if ((P[:, 0] >= x0 - r) & (P[:, 0] <= x1 + r) & (P[:, 1] >= z0 - r) & (P[:, 1] <= z1 + r)).any():
                return True
        return False

    def outside(self, s, x, z):
        """Distance (m) from the site's flat rectangle, 0 inside."""
        a = math.radians(s.get("yaw", 0.0))
        dx, dz = np.asarray(x, float) - s["x"], np.asarray(z, float) - s["z"]
        pu = dx * math.cos(a) + dz * math.sin(a)
        pv = -dx * math.sin(a) + dz * math.cos(a)
        if "shape" in s:                                              # ST-6: a pad that is not a rectangle
            return shape_outside(s, pu, pv)
        u = np.abs(pu) - s["length"] / 2
        v = np.abs(pv) - s["width"] / 2
        return np.hypot(np.maximum(u, 0), np.maximum(v, 0))

    def resolve(self, H):
        """Fill in y = median ground under the rectangle where it is null (not on clamp sites: they have no level)."""
        for s in self.sites:
            if s.get("y") is None and "clamp" not in s:
                a = math.radians(s.get("yaw", 0.0))
                u, v = np.meshgrid(np.linspace(-s["length"] / 2, s["length"] / 2, 25), np.linspace(-s["width"] / 2, s["width"] / 2, 17))
                xs = s["x"] + u * math.cos(a) - v * math.sin(a)
                zs = s["z"] + u * math.sin(a) + v * math.cos(a)
                h = H(xs, zs)
                if "shape" in s:                                      # only the ground inside the shape counts
                    inside = self.outside(s, xs, zs) <= 0.0
                    h = h[inside] if inside.any() else h
                s["y"] = round(float(np.median(h)), 2)

    def near_sites(self, x0, z0, x1, z1):
        """The sites whose pad or blend can reach the world box (x0, z0)-(x1, z1) (a conservative test: outside it their weight is
        exactly 0, so applying only these gives the same heights as applying all, bake's chunked path)."""
        return [s for s in self.sites
                if math.hypot(s["length"], s["width"]) / 2 + s.get("blend", 15.0) + 1.0 >=
                math.hypot(max(x0 - s["x"], 0.0, s["x"] - x1), max(z0 - s["z"], 0.0, s["z"] - z1))]

    def apply(self, y, x, z, sites=None):
        """Heights with the pads blended in (world Y). sites: a subset to apply (near_sites), default all."""
        for s in (self.sites if sites is None else sites):
            w = 1 - smoothstep(0, s.get("blend", 15.0), self.outside(s, x, z))
            # a clamp site (B1 bridge pillar foot): the ground under the rectangle brought into [lo, hi], not levelled
            t = np.clip(y, *s["clamp"]) if "clamp" in s else s["y"]
            y = y * (1 - w) + t * w
        return y

    def clear(self, x, z, part=None, margin=0.0):
        """1 within `clear` m of a rectangle (no trees), fading over the last 6 m. part: "sites" / "corridors" = only the
        building pads / only the road and rail corridors (terrain_gen.memberships masks them differently), else both.
        margin: m added to every `clear` (a baked tree of that radius is cleared when its trunk or crown reaches the clearing)."""
        x, z = np.asarray(x, float), np.asarray(z, float)
        c = np.zeros(np.broadcast(x, z).shape)
        q = _qbox(x, z)
        for s in self.sites if part not in ("corridors", "yard_corridors") else ():
            r = s.get("clear", 20.0)
            if _sane(r, margin) and _site_far(s, q, r + margin):
                continue           # beyond its clearing everywhere: exactly 0
            c = np.maximum(c, 1 - smoothstep(r - 6, r, self.outside(s, x, z) - margin))
        for k in self.corridors if part != "sites" else ():
            if part == "yard_corridors" and not k.get("yard", True):
                continue           # "yard": false = a road that clears trees / plants but paints no grass "yard" round it
            r = k["clear"]
            if self._misses(k, q, margin):
                continue
            c = np.maximum(c, 1 - smoothstep(r - 4, r, self.corridor_dist(k, x, z, margin=margin) - margin))
        return c

    @staticmethod
    def _misses(k, q, margin=0.0):
        """True when corridor k can be left out of a query with the box q: none of its segments is near it and each of its uses is then
        exactly 0 (see the note above `_segments`)."""
        return q is not None and _sane(margin) and _cullable(k) and _far(_segments(k["P"])[4], q, k["clear"] + 1.0 + margin)

    def floor(self, x, z, part=None):
        """1 under a rectangle (bare ground beneath the building), 1 m soft edge. part: see clear()."""
        x, z = np.asarray(x, float), np.asarray(z, float)
        c = np.zeros(np.broadcast(x, z).shape)
        q = _qbox(x, z)
        for s in self.sites if part != "corridors" else ():
            if _site_far(s, q, 1.0):
                continue
            c = np.maximum(c, 1 - smoothstep(0, 1.0, self.outside(s, x, z)))
        for k in self.corridors if part != "sites" else ():
            if k.get("pad", True) and not self._misses(k, q):     # "pad": false = a terrain-following road on the natural ground (no bare bed)
                c = np.maximum(c, edge(k, k["half"] + 0.5, 0.5, self.corridor_dist(k, x, z)))
        return c


    def road(self, x, z):
        """1 on a road corridor's surface or an asphalt pad (asphalt terrain material), 0.5 m soft edge."""
        c = self.surface(x, z, "asphalt")
        q = _qbox(np.asarray(x, float), np.asarray(z, float))
        for k in self.corridors:
            if "road_half" in k and not self._misses(k, q):
                c = np.maximum(c, edge(k, k["road_half"] + 0.25, 0.25, self.corridor_dist(k, x, z)))
        return c

    def surface(self, x, z, kind):
        """PAD: 1 on the flat rectangle of every site whose "surface" is `kind` ("asphalt" -> road material 276, "gravel" ->
        class gravel; no surface = the bare pad ground), 0.5 m soft edge. Building sites have no surface."""
        x, z = np.asarray(x, float), np.asarray(z, float)
        c = np.zeros(np.broadcast(x, z).shape)
        q = _qbox(x, z)
        for s in self.sites:
            if s.get("surface") == kind and not _site_far(s, q, 0.5):
                c = np.maximum(c, 1 - smoothstep(0, 0.5, self.outside(s, x, z)))
        return c


def shape_outside(s, pu, pv):
    """ST-6: distance (m, 0 inside) from the edge of a pad shape: "rounded" (corner = share of the smaller half side), "ellipse",
    "hexagon" (pointy along the length), fitted to the length x width box in the pad's own frame (pu along the length, pv across).
    The same formulas as the editor's StampAsset parametric shapes (godot/editor/core/stamps/stamp_asset.gd)."""
    hl, hw = s["length"] / 2, s["width"] / 2
    kind = s["shape"]
    if kind == "rounded":
        r = min(max(float(s.get("corner", 0.25)), 0.0), 1.0) * min(hl, hw)
        qx = np.abs(pu) - hl + r
        qy = np.abs(pv) - hw + r
        d = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - r
    elif kind == "ellipse":
        k0 = np.hypot(pu / hl, pv / hw)
        k1 = np.hypot(pu / (hl * hl), pv / (hw * hw))
        d = np.where(k1 < 1e-9, -min(hl, hw), k0 * (k0 - 1.0) / np.maximum(k1, 1e-9))
    elif kind == "hexagon":
        an = math.pi / 6
        ang = np.mod(np.arctan2(pv / hw, pu / hl) + an, 2 * an) - an
        d = (np.hypot(pu / hl, pv / hw) * np.cos(ang) - math.cos(an)) * min(hl, hw)
    else:
        raise ValueError("pad shape %r" % (kind,))
    return np.maximum(d, 0.0)


def corridor_reach(k):
    """m from a corridor's centre line within which it can change a query: its clearing, bed and asphalt edges with their ramps, + 2 m. Sites.digest
    keys the patches by it; the live roads widen a changed stretch by it (lt_live, the material rects)."""
    return max(k["clear"], k.get("half", 0.0) + 0.5 * k.get("ramp", 0.0), k.get("road_half", 0.0) + 0.5 * k.get("ramp", 0.0)) + 2.0


def edge(k, centre, soft, d):
    """1 inside, 0 outside a corridor edge at `centre` m: linear over the corridor's "ramp" width (see the module doc), else
    the old smoothstep over centre -+ soft (kept for corridors without "ramp": their output stays byte-identical)."""
    if "ramp" in k:
        return np.clip(0.5 - (d - centre) / k["ramp"], 0.0, 1.0)
    return 1 - smoothstep(centre - soft, centre + soft, d)


def shore(h, step, width, offset, taper=(3.0, 8.0)):
    """Waterline remap of heights h (m above sea). Vanilla coasts step down fast at the waterline (per m of coast: 1.0 m of
    sea 0..-0.5 m, 2.0 m of -0.5..-1.5, 1.1 m of land 0..+0.5; cell 3,5), heightmaps drawn or synthesised by hand put broad
    flats at sea level (ours: 5.5 / 4.1 / 8.3 m, 40 % of the -3..3 m ground within +-0.5 m), where even calm waves wash
    over the sand and civilian boats run aground. h -> h + offset + step * tanh((h + offset) / width), faded out between
    taper[0] and taper[1] m from sea level (monotonic; hills, pads and the seabed unchanged): the waterline moves to
    -offset, flats at exactly 0 m become dry land ~step*tanh(offset/width) + offset above the water."""
    s = offset + step * np.tanh((h + offset) / width)
    return h + s * (1 - smoothstep(taper[0], taper[1], np.abs(h)))


class EditedVanilla:
    """H(x, z) of a vanilla-land edit before the pads: the decoded vanilla ground (terrain_gen_vanilla.py grid) + the layer's
    diff image (metres, faded to 0 over the last `fade` m before the extent border so the patches round it stay vanilla).
    sculpt (H1): the layer's sculpt dir; its delta tiles add to the diff before the fade."""

    def __init__(self, src, vanilla, cx, cz, cells, fade, hm_range, sculpt=None):
        lo, hi = (float(t) for t in hm_range.split(","))
        self.diff = terrain_gen.HeightmapIsland(src, cx, cz, lo=lo, hi=hi, cells=cells, fade=0.0, lower=True)  # Y = SEA + diff
        self.base = terrain_gen.HeightmapIsland(vanilla, cx, cz, cells=cells, fade=0.0, lower=True)
        self.x0, self.z0, self.w, self.d, self.fade = self.diff.x0, self.diff.z0, self.diff.w, self.diff.d, fade
        self.sculpt = terrain_sculpt.Deltas(sculpt, self.x0, self.z0, cells) if sculpt else None

    def delta(self, x, z):
        d = self.diff(x, z) - terrain_gen.SEA
        d = np.where(np.abs(d) < DEAD_ZONE, 0.0, d)
        if self.sculpt:
            d = d + self.sculpt(x, z)
        if self.fade:
            edge = np.minimum.reduce([x - self.x0, self.x0 + self.w - x, z - self.z0, self.z0 + self.d - z])
            d = d * terrain_gen.smoothstep(0, self.fade, edge)
        return d

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        y = self.base(x, z) + self.delta(x, z)
        if self.sculpt:
            y = np.clip(y, terrain_gen.SEA + terrain_sculpt.LIMITS[0], terrain_gen.SEA + terrain_sculpt.LIMITS[1])
        return y


DEAD_ZONE = 0.01     # m: |diff| below this is no edit (a 16-bit PNG cannot hit 0 exactly; 1 cm keeps untouched patches vanilla)


def source(src, cx, cz, hm_range="-200,800", cells=(1, 1), fade=terrain_gen.FADE, lower=False, vanilla=None, sculpt=None):
    """The layer's source heightfield H(x, z) before shore remap and pads: the one constructor the bake and
    buildings_spec.ground share, so pads are measured on the ground the bake uses. sculpt = the layer's sculpt dir (H1;
    None or no tiles = no sculpt)."""
    cells = tuple(cells)
    if sculpt and not terrain_sculpt.inputs(sculpt, cells):
        sculpt = None
    if vanilla:
        return EditedVanilla(src, vanilla, cx, cz, cells, fade, hm_range, sculpt)
    if cells == (1, 1) and fade == terrain_gen.FADE and not lower and not sculpt:
        return terrain_gen.heightfield(cx, cz, heightmap=src, hm_range=hm_range)            # today's call, byte for byte
    return terrain_gen.heightfield(cx, cz, heightmap=src, hm_range=hm_range, cells=cells, fade=fade, lower=lower, sculpt=sculpt)


def spec_source(spec, hm):
    """source() from a buildings_in.json spec (buildings_spec.py): {"cell", "hm_range", "extent": {cells, edge_fade, lower,
    base, vanilla}, "sculpt": dir}, the pads' ground."""
    ex = spec.get("extent") or {}
    return source(hm, spec["cell"][0], spec["cell"][1], spec.get("hm_range", "-200,800"), ex.get("cells", (1, 1)),
                  ex.get("edge_fade", terrain_gen.FADE), bool(ex.get("lower")), ex.get("vanilla") if ex.get("base") == "vanilla"
                  else None, spec.get("sculpt"))


CHUNK_NODES = 1 << 26        # bakes of more nodes than this (8,192^2: a 4 x 4-cell layer at 2 m is 8,193^2) run in row blocks (W0a)


def bake_chunked(st, H, out, res, cells, shore_args, block_rows=None):
    """The bake of a layer too big for memory (the Europe window: 32,769^2 nodes, 4.3 GB as float32): the same pointwise pipeline
    (H, shore, pads) over blocks of rows, written into a memory-mapped .npy. Every output node is computed from the same inputs as in
    bake(), so the file equals the unchunked one (tested, tools/editor/test_w0a.py). Returns (min, max) of the metres above sea."""
    x0, z0 = H.x0, H.z0
    cols, rows = (cells[0] * (res - 1) + 1, cells[1] * (res - 1) + 1)
    cxs = np.linspace(0, cells[0] * terrain_gen.CELL12, cols)
    czs = np.linspace(0, cells[1] * terrain_gen.CELL12, rows)
    block_rows = block_rows or max(1, (1 << 22) // cols)
    mm = np.lib.format.open_memmap(out, mode="w+", dtype=np.float32, shape=(rows, cols))
    lo, hi = np.inf, -np.inf
    for k0 in range(0, rows, block_rows):
        k1 = min(rows, k0 + block_rows)
        X, Z = np.meshgrid(x0 + cxs, z0 + czs[k0:k1])               # rows k0..k1 of the south-first grid
        y = H(X, Z)
        if shore_args:
            y = terrain_gen.SEA + shore(y - terrain_gen.SEA, *shore_args)
        y = st.apply(y, X, Z, st.near_sites(X[0, 0], Z[0, 0], X[0, -1], Z[-1, 0]))
        a = (y - terrain_gen.SEA)[::-1].astype(np.float32)          # row 0 = north: the block lands mirrored
        mm[rows - k1:rows - k0] = a
        lo, hi = min(lo, float(a.min())), max(hi, float(a.max()))
    mm.flush()
    del mm
    return lo, hi


def bake(sites_path, src, out, res=2049, hm_range="-200,800", shore_args=None, cells=(1, 1), fade=terrain_gen.FADE, lower=False,
         vanilla=None, sculpt=None, block_rows=None):
    """cells / fade / lower (T2): the layer's extent and edge rules; anything but one cell, 250 m, False writes the extent sidecar
    `<out>.json` (terrain_gen.extent_spec) that every later reader of the baked file picks up. vanilla = the decoded vanilla
    ground grid (.npy): `src` is then a diff in metres on top of it (base "vanilla", no shore remap). sculpt (H1): the layer's
    sculpt dir (delta tiles, terrain_sculpt.py); the sidecar does not carry it (the baked file holds the result)."""
    st = Sites(sites_path)
    cx, cz = st.cell
    cells = tuple(cells)
    H = source(src, cx, cz, hm_range, cells, fade, lower, vanilla, sculpt)
    if getattr(H, "sculpt", None):
        print(f"sculpt: {len(H.sculpt.tiles)} delta tiles from {sculpt}")
    st.resolve(H)
    x0, z0 = H.x0, H.z0
    cols, rows = (cells[0] * (res - 1) + 1, cells[1] * (res - 1) + 1)
    if block_rows or rows * cols > CHUNK_NODES:                 # W0a: a layer too big for memory is baked in row blocks
        if vanilla:
            raise SystemExit("terrain.base vanilla/world: the chunked bake is for generated terrain (extent %d x %d nodes)" % (cols, rows))
        lo, hi = bake_chunked(st, H, out, res, cells, shore_args, block_rows)
        a = None
    else:
        c = np.linspace(0, terrain_gen.CELL12, res)
        cxs = c if cells[0] == 1 else np.linspace(0, cells[0] * terrain_gen.CELL12, cols)
        czs = c if cells[1] == 1 else np.linspace(0, cells[1] * terrain_gen.CELL12, rows)
        X, Z = np.meshgrid(x0 + cxs, z0 + czs)                  # row 0 = south here
        y = H(X, Z)
        if shore_args and not vanilla:
            y = terrain_gen.SEA + shore(y - terrain_gen.SEA, *shore_args)
        y = st.apply(y, X, Z)
        a = (y - terrain_gen.SEA)[::-1].astype(np.float32)      # row 0 = north (HeightmapIsland flips it back)
        np.save(out, a)
        lo, hi = a.min(), a.max()
    side = out + ".json"
    if vanilla or cells != (1, 1) or fade != terrain_gen.FADE or lower:
        spec = {"cells": list(cells), "fade": fade, "lower": bool(lower), "base": "vanilla" if vanilla else "seabed"}
        if vanilla:
            spec["vanilla"] = os.path.abspath(vanilla)
        if not worldlayout.is_vanilla():            # W0a: the layout the patch indices of this extent count from
            spec["world"] = worldlayout.env()
        json.dump(spec, open(side, "w"), indent=1)
        print(f"{side}: extent {spec}")
    elif os.path.exists(side):
        os.remove(side)
    for s in st.sites:
        lvl = "clamp %g..%g" % tuple(s["clamp"]) if "clamp" in s else "pad Y %.2f" % s["y"]
        print(f"{s['name']}: {lvl} at ({s['x']}, {s['z']}), {s['length']} x {s['width']} m, yaw {s.get('yaw', 0)}")
    print(f"{out}: {cols}x{rows}, {terrain_gen.CELL12 / (res - 1):.1f} m/px, {lo:.1f}..{hi:.1f} m")
    resolved = os.path.splitext(out)[0] + "_sites.json"
    json.dump({"cell": st.cell, "sites": st.sites}, open(resolved, "w"), indent=1)
    print(f"{resolved}: sites with pad heights filled in (pass this one to terrain_gen.py --sites)")


def main(argv):
    if len(argv) >= 4 and argv[0] == "bake":
        res = int(argv[argv.index("--res") + 1]) if "--res" in argv else 2049
        hr = argv[argv.index("--hm-range") + 1] if "--hm-range" in argv else "-200,800"
        sh = [float(v) for v in argv[argv.index("--shore") + 1].split(",")] if "--shore" in argv else None
        cells = [int(v) for v in argv[argv.index("--cells") + 1].split(",")] if "--cells" in argv else (1, 1)
        fade = float(argv[argv.index("--fade") + 1]) if "--fade" in argv else terrain_gen.FADE
        van = argv[argv.index("--vanilla") + 1] if "--vanilla" in argv else None
        scu = argv[argv.index("--sculpt") + 1] if "--sculpt" in argv else None
        bake(argv[1], argv[2], argv[3], res, hr, sh, cells, fade, "--lower" in argv, van, scu)
    elif len(argv) >= 3 and argv[0] == "show":
        st = Sites(argv[1])
        H = terrain_gen.heightfield(*st.cell, heightmap=argv[2])
        st.resolve(H)
        for s in st.sites:
            print(s)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
