"""Raster tools for the Earth pipeline, numpy only (no scipy / shapely / GDAL): scanline polygon fill, segment stamping, the chamfer
"lower envelope" (slope cap and distance transform in one), integral-image filters, connected components.

Coordinates are GLOBAL NODE coordinates (earth_proj.Window.lonlat_to_node): x = i east, y = j south, node (i, j) on the integer lattice
of the 2 m grid. Every function takes the block it should fill as (i0, j0, ni, nj) so a cell worker computes exactly the arithmetic any
other cell would at the same node (cells agree on their shared border nodes without sharing state).
"""
import math

import numpy as np

import native
import native_raster

SQRT2 = math.sqrt(2.0)
SQRT5 = math.sqrt(5.0)
BIG = np.float32(1e7)


def smoothstep(e0, e1, x):
    t = np.clip((np.asarray(x) - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


# ---------------------------------------------------------------------------------------- geometry containers

class PolySet:
    """Polygons in node coordinates: `verts` (V, 2) float64, `ring_off` (R + 1), `poly_ring` (P + 1: ring range of each polygon), `bbox` (P, 4)
    = i0, j0, i1, j1, and `attr` (list of dicts). Ring 0 of a polygon is its outer ring, the rest are holes (even-odd fill)."""

    def __init__(self, polys, attrs):
        verts, ring_off, poly_ring, bbox = [], [0], [0], []
        for rings in polys:
            for r in rings:
                verts.append(r)
                ring_off.append(ring_off[-1] + len(r))
            poly_ring.append(len(ring_off) - 1)
            o = np.concatenate(rings) if rings else np.zeros((1, 2))
            bbox.append((o[:, 0].min(), o[:, 1].min(), o[:, 0].max(), o[:, 1].max()))
        self.verts = np.concatenate(verts) if verts else np.zeros((0, 2))
        self.ring_off = np.asarray(ring_off, np.int64)
        self.poly_ring = np.asarray(poly_ring, np.int64)
        self.bbox = np.asarray(bbox, np.float64).reshape(-1, 4)
        self.attr = list(attrs)

    def __len__(self):
        return len(self.poly_ring) - 1

    def rings(self, p):
        return [self.verts[self.ring_off[r]:self.ring_off[r + 1]] for r in range(self.poly_ring[p], self.poly_ring[p + 1])]

    def select(self, i0, j0, i1, j1, margin=0.0):
        b = self.bbox
        return np.flatnonzero((b[:, 2] >= i0 - margin) & (b[:, 0] <= i1 + margin) & (b[:, 3] >= j0 - margin) & (b[:, 1] <= j1 + margin))

    def area(self, p):
        """Polygon area (node^2): outer ring minus holes (shoelace)."""
        a = 0.0
        for k, r in enumerate(self.rings(p)):
            s = 0.5 * abs(float(np.sum(r[:-1, 0] * r[1:, 1] - r[1:, 0] * r[:-1, 1])))
            a += s if k == 0 else -s
        return a

    def save(self, path):
        np.savez(path, verts=self.verts, ring_off=self.ring_off, poly_ring=self.poly_ring, bbox=self.bbox)

    @staticmethod
    def load(path, attrs):
        z = np.load(path)
        ps = PolySet([], [])
        ps.verts, ps.ring_off, ps.poly_ring, ps.bbox, ps.attr = z["verts"], z["ring_off"], z["poly_ring"], z["bbox"], attrs
        return ps


class LineSet:
    """Polylines in node coordinates (`verts`, `line_off`, `bbox`, `attr`)."""

    def __init__(self, lines, attrs):
        self.verts = np.concatenate(lines) if lines else np.zeros((0, 2))
        off = [0]
        for ln in lines:
            off.append(off[-1] + len(ln))
        self.line_off = np.asarray(off, np.int64)
        self.bbox = np.asarray([(ln[:, 0].min(), ln[:, 1].min(), ln[:, 0].max(), ln[:, 1].max()) for ln in lines], np.float64).reshape(-1, 4)
        self.attr = list(attrs)

    def __len__(self):
        return len(self.line_off) - 1

    def line(self, k):
        return self.verts[self.line_off[k]:self.line_off[k + 1]]


def project_ring(win, lonlat):
    """(N, 2) lon/lat -> (N, 2) global node coordinates (i, j)."""
    i, j = win.lonlat_to_node(lonlat[:, 0], lonlat[:, 1])
    return np.stack([i, j], 1)


# ---------------------------------------------------------------------------------------- scanline polygon fill

def _parity(rings, i0, j0, ni, nj):
    """Even-odd fill of the rings over the node block: bool (nj, ni). Node (i, j) is inside iff the horizontal ray from it to +x crosses an
    odd number of edges; edges own the half-open row span [ymin, ymax), so shared vertices count once."""
    ex0, ey0, ex1, ey1 = [], [], [], []
    for r in rings:
        if len(r) < 2:
            continue
        ex0.append(r[:-1, 0]); ey0.append(r[:-1, 1]); ex1.append(r[1:, 0]); ey1.append(r[1:, 1])
    if not ex0:
        return np.zeros((nj, ni), bool)
    x0, y0, x1, y1 = (np.concatenate(a) for a in (ex0, ey0, ex1, ey1))
    sw = y0 > y1
    xa, ya = np.where(sw, x1, x0), np.where(sw, y1, y0)
    xb, yb = np.where(sw, x0, x1), np.where(sw, y0, y1)
    ok = yb > ya
    xa, ya, xb, yb = xa[ok], ya[ok], xb[ok], yb[ok]
    r_lo = np.maximum(np.ceil(ya).astype(np.int64), j0)
    r_hi = np.minimum(np.ceil(yb).astype(np.int64) - 1, j0 + nj - 1)
    cnt = r_hi - r_lo + 1
    k = cnt > 0
    if not k.any():
        return np.zeros((nj, ni), bool)
    xa, ya, xb, yb, r_lo, cnt = xa[k], ya[k], xb[k], yb[k], r_lo[k], cnt[k]
    tot = int(cnt.sum())
    e = np.repeat(np.arange(len(cnt)), cnt)
    start = np.cumsum(cnt) - cnt
    row = r_lo[e] + (np.arange(tot) - start[e])
    x = xa[e] + (row - ya[e]) * ((xb - xa) / (yb - ya))[e]
    col = np.clip(np.ceil(x).astype(np.int64) - i0, 0, ni)
    counts = np.bincount((row - j0) * (ni + 1) + col, minlength=nj * (ni + 1)).reshape(nj, ni + 1)
    return ((np.cumsum(counts.astype(np.uint8), axis=1, dtype=np.uint8) & 1)[:, :ni]).astype(bool)


def fill_polys(ps, idx, i0, j0, ni, nj, out=None):
    """Union of the polygons `idx` of PolySet `ps` rasterised on the node block; ORed into `out` (bool, allocated if None)."""
    if out is None:
        out = np.zeros((nj, ni), bool)
    for p in idx:
        bb = ps.bbox[p]
        a0, b0 = max(int(math.floor(bb[0])) - 1, i0), max(int(math.floor(bb[1])) - 1, j0)
        a1, b1 = min(int(math.ceil(bb[2])) + 1, i0 + ni - 1), min(int(math.ceil(bb[3])) + 1, j0 + nj - 1)
        if a1 < a0 or b1 < b0:
            continue
        sub = _parity(ps.rings(p), a0, b0, a1 - a0 + 1, b1 - b0 + 1)
        out[b0 - j0:b1 - j0 + 1, a0 - i0:a1 - i0 + 1] |= sub
    return out


# ---------------------------------------------------------------------------------------- segment stamping (river channels)

def stamp_segments(seg, i0, j0, ni, nj, W=None, B=None):
    """Channel weights from line segments. `seg` rows: xa, ya, xb, yb, half, ramp, bed (node units, bed in metres). W = 1 within `half`
    of a segment, falling smoothly to 0 over `ramp`; B = the bed height of the segment that owns the node (largest W)."""
    if W is None:
        W = np.zeros((nj, ni), np.float32)
        B = np.zeros((nj, ni), np.float32)
    for xa, ya, xb, yb, half, ramp, bed in seg:
        r = half + ramp
        a0, a1 = max(int(math.floor(min(xa, xb) - r)) - i0, 0), min(int(math.ceil(max(xa, xb) + r)) - i0 + 1, ni)
        b0, b1 = max(int(math.floor(min(ya, yb) - r)) - j0, 0), min(int(math.ceil(max(ya, yb) + r)) - j0 + 1, nj)
        if a1 <= a0 or b1 <= b0:
            continue
        gx = np.arange(a0, a1, dtype=np.float64)[None, :] + (i0 - xa)
        gy = np.arange(b0, b1, dtype=np.float64)[:, None] + (j0 - ya)
        dx, dy = xb - xa, yb - ya
        l2 = max(dx * dx + dy * dy, 1e-12)
        t = np.clip((gx * dx + gy * dy) / l2, 0.0, 1.0)
        d = np.hypot(gx - t * dx, gy - t * dy)
        w = (1.0 - smoothstep(half, half + ramp, d)).astype(np.float32)
        sw = W[b0:b1, a0:a1]
        m = w > sw
        sw[m] = w[m]
        B[b0:b1, a0:a1][m] = bed
    return W, B


# ---------------------------------------------------------------------------------------- chamfer lower envelope

def lower_envelope(H, slope, spacing=2.0, rounds=1, inplace=False, col0=0):
    """Lipschitz lower envelope: H(p) <- min over q of H(q) + slope * |p - q|, |.| the 16-neighbour chamfer metric (steps 1, sqrt2, sqrt5
    node spacings; at most 2.8 % above Euclid), in two sweeps (forward, backward) with in-row cumulative minima. `slope` is metres per
    metre. With H = 0 on a mask and 1e7 elsewhere and slope 1 it is the distance transform (metres). One round is exact for this metric;
    `rounds` > 1 only repeats (kept for the convergence test). float32 in, float32 out. `col0` = the global column index of column 0: the
    in-row accumulation runs in float64 on global columns, so two blocks that overlap give bit-identical results on the shared nodes."""
    if not inplace:
        H = np.array(H, np.float32, copy=True)
    if H.size:
        # the kernel (crates/core envelope.rs): per row the 16-neighbour steps from the two rows before it, then the in-row minima both ways in float64
        native.lower_envelope(H, np.float32(slope * spacing), np.float32(slope * spacing * SQRT2), np.float32(slope * spacing * SQRT5), rounds, col0)
    return H


def distance_to(mask, spacing=2.0, limit=None, col0=0):
    """Distance (m) of every node to the nearest True node of `mask` within the block (float32; BIG-ish where none). The result is clipped
    to `limit` when given."""
    H = np.where(mask, np.float32(0), BIG).astype(np.float32)
    lower_envelope(H, 1.0, spacing, inplace=True, col0=col0)
    if limit is not None:
        np.minimum(H, np.float32(limit), out=H)
    return H


# ---------------------------------------------------------------------------------------- integral-image filters

def box_mean(a, k):
    """Mean over k x k windows (edge-replicated: k // 2 nodes before, (k - 1) // 2 after), same shape as `a`; float64, from two running sums in float64."""
    return native_raster.box_mean(a, k)


def local_std(a, k=4):
    """Standard deviation over k x k windows of a float32 block (sqrt(max(box_mean(a^2) - box_mean(a)^2, 0)) in float64), float32."""
    return native_raster.local_std(a, k)


# ---------------------------------------------------------------------------------------- grey-scale morphology (square windows, van Herk)

def square_filter(a, k, op):
    """Max / min filter (op = np.maximum / np.minimum) over k x k windows (k odd; even k is raised by one), centred, edge-replicated, separable (van Herk:
    O(1) per node); NaN propagates as in np.maximum. A 2-D block of floats, whole numbers or flags; its own type out."""
    return native_raster.square_filter(a, k, op)


def closing(a, k):
    """Grey-scale closing with a k x k square (the max filter, then the min filter): fills every valley narrower than k nodes up to the level of what
    surrounds it (>= a)."""
    return native_raster.closing(a, k)


# ---------------------------------------------------------------------------------------- connected components

def label_components(mask, connectivity=8):
    """Connected components of a boolean raster by run-length union-find. Returns (labels int32 with 0 = background, count)."""
    H, W = mask.shape
    pad = np.zeros((H, W + 2), np.int8)
    pad[:, 1:-1] = mask
    d = np.diff(pad, axis=1)
    rs, cs = np.nonzero(d == 1)
    re, ce = np.nonzero(d == -1)
    n = len(rs)
    parent = np.arange(n)

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    row_start = np.searchsorted(rs, np.arange(H + 1))
    ext = 1 if connectivity == 8 else 0
    for r in range(1, H):
        a0, a1 = row_start[r - 1], row_start[r]
        b0, b1 = row_start[r], row_start[r + 1]
        if a0 == a1 or b0 == b1:
            continue
        i, j = a0, b0
        while i < a1 and j < b1:                                       # two-pointer sweep over the sorted runs of both rows
            if cs[j] < ce[i] + ext and cs[i] < ce[j] + ext:
                x, y = find(i), find(j)
                if x != y:
                    parent[max(x, y)] = min(x, y)
            if ce[i] < ce[j]:
                i += 1
            else:
                j += 1
    root = np.array([find(k) for k in range(n)]) if n else np.zeros(0, np.int64)
    _, lab = np.unique(root, return_inverse=True) if n else (None, np.zeros(0, np.int64))
    labels = np.zeros((H, W), np.int32)
    for k in range(n):
        labels[rs[k], cs[k]:ce[k]] = lab[k] + 1
    return labels, int(lab.max() + 1) if n else 0
