"""The 3D sculpt's walkable surfaces under a terrain-following road (a road dragged into a sculpted tunnel follows the bore floor).

A terrain-following road (`"terrain": "follow"`, r6_track.follow_curves) puts its points on the ground. Where a layer's 3D sculpt (its op log,
docs/sculpt3d.md) has made a tunnel, a cave or an overhang, a column has more than one floor: the hill top and the bore floor under it. The 2D ground
(the pads, the heightmap) only knows the top, so the road went over the hill. Here the sculpt kernel (`jc3_sculpt3d`, native_sculpt3d.Volume, the
same kernel and log the bake and the game replay) is asked for the floors of each column, and the road takes, point by point, the floor that keeps it
most level from its neighbours (one shortest path over the floors: the portal's ground leads into the bore, so the bore floor wins). Stretches with
rock over the road become the curve's `"caves"` (the bake, the corridor sites and the road rules leave them alone, as an RD-11 bore: r6_track.in_bore):
without that the bake would level the hill top over the tunnel down to the road.

One implementation for the three callers of r6_track.follow_curves: the build's heightmap step (`r6_track.py follow ... --sculpt3d LOG`), the editor's
road check (tools/editor/road_check.py) and the live road worker (tools/re/lt_live.py, with the editor's current log). Columns no stroke reaches keep
the 2D ground bit for bit (a road away from the sculpt is unchanged). This module is not imported by terrain_gen (its patch cache key does not move).
"""
import ctypes
import hashlib
import math

import numpy as np

import terrain_sculpt3d as ts3

SCAN = 0.5            # m: the smallest step down a column (the kernel's default voxel); crossings are refined to a quarter of it
STEP_MAX = 8.0        # m: the largest step down a column (the field is a distance: a step of 0.8 of it skips no surface)
NEAR = 8.0            # m: a ground sample beside a road point looks for its floor this far up and down from the point's floor first
MARGIN = 24.0         # m: a stroke box this close to a road's points counts as reaching it (follow_key: the 9 samples, the 12 m point spacing)
CAVE_CLEAR = 1.0      # m: a column's top floor at least this far over the road, with the road on a lower floor: a cave (no bake, corridor or rule)
CAVE_STEP = 1.0       # m between the samples that find a cave's ends along the road
CAVE_LINE = 4.0       # m between the points of a cave's line (as a bore's: r6_track.TUNNEL_STEP)
TOP_SNAP = 0.5        # m: a floor this close to the 2D ground IS the 2D ground (the volume's grid ground vs the heightmap's interpolation)
GRADE_COST = 10.0     # cost per metre of a floor change beyond the road's grade (the shortest path keeps the road drivable)


def digest(text):
    """The log's identity (Sculpt3dField's rule: the non-empty lines, stripped)."""
    return hashlib.sha1(("\n".join(l.strip() for l in text.splitlines() if l.strip())).encode("utf-8")).hexdigest()


def _boxes(recs):
    """[(x0, z0, x1, z1, y0, y1)] of the records that change the field: terrain_sculpt3d.stroke_box widened by REACH, heights from the dabs."""
    out = []
    for rec in recs:
        b = ts3.stroke_box(rec)
        dabs = rec.get("dabs") or []
        if b is None or not dabs:
            continue
        r = float(rec.get("r", 0.0))
        ys = [float(d[1]) for d in dabs]
        mv = max(math.hypot(*d[6:9]) if len(d) >= 9 else 0.0 for d in dabs)
        m = r + mv + ts3.REACH
        out.append((b[0], b[1], b[2], b[3], min(ys) - m, max(ys) + m))
    return out


def follow_key(points, text):
    """The 3D sculpt's part of a terrain-following road's spec (steps/heightmap.curves): the log's digest when a stroke reaches the road (its points'
    box + MARGIN), else None. A stroke near a road changes its spec, so the build follows it again (the curves-only settle, RL-8)."""
    if not text or not text.strip() or not points:
        return None
    P = np.asarray(points, float)
    x0, z0 = P[:, 0].min() - MARGIN, P[:, 2].min() - MARGIN
    x1, z1 = P[:, 0].max() + MARGIN, P[:, 2].max() + MARGIN
    for b in _boxes(ts3.strokes(text)):
        if b[0] <= x1 and b[2] >= x0 and b[1] <= z1 and b[3] >= z0:
            return digest(text)
    return None


class Surfaces:
    """The floors of the sculpted columns over a 2D ground `hm` (an r6_track.HM: the follow's own ground) with the op log `text`. The kernel's volume is
    made on the first question (a log no road reaches costs nothing): the ground grid = hm's nodes over the strokes' boxes, then the log replayed."""

    def __init__(self, hm, text):
        self.hm = hm
        self.text = text or ""
        recs = ts3.strokes(self.text) if self.text.strip() else []
        self.vs = float(recs[0].get("vs", ts3.VS)) if recs else ts3.VS
        self.boxes = _boxes(recs)
        self._box = np.asarray(self.boxes, float).reshape(-1, 6)
        self.key = digest(self.text)
        self._vol = None
        self._cols = {}

    def close(self):
        if self._vol is not None:
            self._vol.close()
            self._vol = None

    # -- where the sculpt is
    def covered(self, X, Z):
        """Mask of the columns (x, z) a stroke reaches."""
        X, Z = np.asarray(X, float), np.asarray(Z, float)
        if not self.boxes:
            return np.zeros(np.broadcast(X, Z).shape, bool)
        B = self._box
        x, z = X[..., None], Z[..., None]
        return ((x >= B[:, 0]) & (x <= B[:, 2]) & (z >= B[:, 1]) & (z <= B[:, 3])).any(axis=-1)

    def _yrange(self, x, z):
        B = self._box
        m = (x >= B[:, 0]) & (x <= B[:, 2]) & (z >= B[:, 1]) & (z <= B[:, 3])
        return (float(B[m, 4].min()), float(B[m, 5].max())) if m.any() else (np.inf, -np.inf)

    # -- the kernel
    def volume(self):
        if self._vol is None:
            import native_sculpt3d
            hm = self.hm
            bx0 = min(b[0] for b in self.boxes) - 2 * hm.px
            bz0 = min(b[1] for b in self.boxes) - 2 * hm.px
            bx1 = max(b[2] for b in self.boxes) + 2 * hm.px
            bz1 = max(b[3] for b in self.boxes) + 2 * hm.px
            (ra, ca), (rb, cb) = hm.rc(bx0, bz1), hm.rc(bx1, bz0)           # (row 0 = Z max)
            r0, r1 = max(0, int(np.floor(ra))), min(hm.rows, int(np.ceil(rb)) + 1)
            c0, c1 = max(0, int(np.floor(ca))), min(hm.cols, int(np.ceil(cb)) + 1)
            if r1 - r0 < 2 or c1 - c0 < 2:
                raise ValueError("the 3D sculpt lies outside the road's ground")
            import r6_track
            g = (np.asarray(hm.a[r0:r1, c0:c1], np.float64) + r6_track.SEA).astype(np.float32)
            x0, zmax = hm.xz(r0, c0)
            v = native_sculpt3d.Volume(self.vs)
            v.ground_grid(g, float(x0), float(zmax - (r1 - 1 - r0) * hm.px), float(hm.px), north_up=True)
            v.replay(self.text)
            self._vol = v
            self._fn = native_sculpt3d._dll().s3d_field
            self._p, self._d, self._g = (ctypes.c_double * 3)(), ctypes.c_double(), (ctypes.c_double * 3)()
        return self._vol

    def _field(self, x, y, z):
        """Signed distance (m, + = air) at one point."""
        p = self._p
        p[0], p[1], p[2] = x, y, z
        if self._fn(self._vol._h, p, ctypes.byref(self._d), self._g) != 0:
            import native_sculpt3d
            raise native_sculpt3d.native.NativeError("s3d_field: " + native_sculpt3d._err())
        return self._d.value

    def _crossings(self, x, z, hi, lo):
        """(heights where the column (x, z) goes from air down into rock between hi and lo, the field at hi, the field at lo). Steps down by the
        field (a distance: |d| m is clear of any surface; 0.8 of it, at least SCAN, at most STEP_MAX), each crossing refined to SCAN / 4."""
        out = []
        y, d = hi, self._field(x, hi, z)
        d_hi = d
        while y > lo:
            yn = max(lo, y - min(STEP_MAX, max(SCAN, 0.8 * abs(d))))
            dn = self._field(x, yn, z)
            if d > 0 >= dn:
                a, da, b_, db = y, d, yn, dn
                while a - b_ > SCAN / 4:
                    m = 0.5 * (a + b_)
                    dm = self._field(x, m, z)
                    if dm > 0:
                        a, da = m, dm
                    else:
                        b_, db = m, dm
                out.append(float(a - (a - b_) * da / (da - db)))
            y, d = yn, dn
        return out, d_hi, d

    def floors(self, x, z):
        """The floors of the column (x, z), highest first: heights where air lies over rock. A column no stroke reaches has one, the 2D ground."""
        x, z = float(x), float(z)
        k = (round(x, 3), round(z, 3))
        hit = self._cols.get(k)
        if hit is not None:
            return hit
        top = float(self.hm(x, z))
        lo, hi = self._yrange(x, z)
        if not np.isfinite(lo):
            out = [top]
        else:
            self.volume()
            cr, d_hi, d_lo = self._crossings(x, z, hi, lo)
            out = [top] if top > hi and d_hi <= 0 else []                # the ground over the strokes' reach (untouched rock up to it)
            out += cr
            if top < lo and d_lo > 0:                                    # the ground under the strokes' reach (air down to it)
                out.append(top)
            out = [top if abs(f - top) <= TOP_SNAP else f for f in out]
            if not out:
                out = [top]
        self._cols[k] = out
        return out

    def nearest(self, x, z, want):
        """The floor of the column (x, z) nearest the height `want`: a scan of want +- NEAR only (any floor outside it is farther than one inside), the
        whole column when that window holds none."""
        if not self.covered(x, z):
            return float(self.hm(x, z))
        x, z = float(x), float(z)
        hit = self._cols.get((round(x, 3), round(z, 3)))
        if hit is None:
            lo, hi = self._yrange(x, z)
            a, b = min(hi, want + NEAR), max(lo, want - NEAR)
            if a > b:
                self.volume()
                top = float(self.hm(x, z))
                cr = [top if abs(f - top) <= TOP_SNAP else f for f in self._crossings(x, z, a, b)[0]]
                if cr:
                    return min(cr, key=lambda f: abs(f - want))
            hit = self.floors(x, z)
        return min(hit, key=lambda f: abs(f - want))

    def roofed(self, x, y, z):
        """Rock over the height y in the column (x, z): the column has more than one floor and y lies on a lower one (nearer to it than to the top
        floor, and CAVE_CLEAR under the top). One floor is never a cave: a road a little under a sculpted mound is a cut, the bake's."""
        if not self.covered(x, z):
            return False
        fl = self.floors(x, z)
        if len(fl) < 2 or fl[0] <= y + CAVE_CLEAR:
            return False
        return int(np.argmin(np.abs(np.asarray(fl) - y))) > 0

    # -- a terrain-following road
    def ground(self, P, xs, zs, base, max_grade):
        """The follow ground of a road's points P (n, 3) whose ground samples are xs, zs (n, k; column 0 = the point itself) and whose 2D ground is
        `base` (n,: the median of hm over the samples, r6_track.follow_curves): (ground (n,), True when the sculpt changed it). Points no stroke
        reaches keep `base`. Elsewhere each point takes one of its column's floors: the shortest path over the floors from the first point to the
        last (cost = the height change, plus GRADE_COST per metre beyond max_grade), then the median, over its samples, of each sample's floor
        nearest that one."""
        n = len(P)
        cov = self.covered(xs, zs).any(axis=1)
        if not cov.any():
            return base, False
        cands = [self.floors(P[i, 0], P[i, 2]) if cov[i] else [float(base[i])] for i in range(n)]
        cost = [np.zeros(len(cands[0]))]
        back = [None]
        for i in range(1, n):
            a, b = np.asarray(cands[i - 1]), np.asarray(cands[i])
            L = max(float(np.hypot(P[i, 0] - P[i - 1, 0], P[i, 2] - P[i - 1, 2])), 1e-6)
            dy = np.abs(b[:, None] - a[None, :])
            c = cost[-1][None, :] + dy + GRADE_COST * np.maximum(0.0, dy - max_grade * L)
            j = np.argmin(c, axis=1)                                   # (ties: the higher floor, the list's order)
            cost.append(c[np.arange(len(b)), j])
            back.append(j)
        pick = [int(np.argmin(cost[-1]))]
        for i in range(n - 1, 0, -1):
            pick.append(int(back[i][pick[-1]]))
        pick.reverse()
        out = np.asarray(base, float).copy()
        for i in np.flatnonzero(cov):
            want = cands[i][pick[i]]
            out[i] = float(np.median([want] + [self.nearest(x, z, want) for x, z in zip(xs[i][1:], zs[i][1:])]))
        return out, True

    def caves(self, P, closed=False):
        """The stretches of the road through P (n, 3: the road's points, at the road's height) with rock over them, as bore-like records
        [{"line": [[x, y, z], ...]}] (every CAVE_LINE m, both ends kept): r6_track.in_bore leaves them alone. Found every CAVE_STEP m along the
        straight segments between the points."""
        Q = np.vstack([P, P[:1]]) if closed else np.asarray(P, float)
        pts = []
        for i in range(len(Q) - 1):
            a, b = Q[i], Q[i + 1]
            k = max(1, int(np.ceil(np.hypot(b[0] - a[0], b[2] - a[2]) / CAVE_STEP)))
            t = np.arange(k)[:, None] / k
            pts.append(a[None] + t * (b - a)[None])
        pts.append(Q[-1:])
        S = np.concatenate(pts)
        m = np.zeros(len(S), bool)
        cov = self.covered(S[:, 0], S[:, 2])
        for j in np.flatnonzero(cov):
            m[j] = self.roofed(S[j, 0], S[j, 1], S[j, 2])
        out = []
        edges = np.flatnonzero(np.diff(np.r_[0, m.astype(np.int8), 0]))
        step = int(round(CAVE_LINE / CAVE_STEP))
        for k0, k1 in zip(edges[0::2], edges[1::2]):
            a, b = max(0, k0 - 1), min(len(S), k1 + 1)              # (one sample into the open each side: the portal itself is under the face)
            if b - a < 2:
                continue
            idx = np.unique(np.r_[np.arange(a, b, step), b - 1])
            out.append({"line": np.round(S[idx], 3).tolist()})
        return out
