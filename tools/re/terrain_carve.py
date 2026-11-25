"""T6c: terrain folds, the cliff / overhang stamp (docs/research/T6_terrain_mesh.md section 6 "T6c" and "D5": vanilla makes caves,
tunnels and overhangs as folds of the LOD 9 patch mesh, never holes; docs/terrain.md "Cliffs and overhangs (T6c)"). This module builds the fold (its cross sections, rasters and
column tops) and checks it; the kernels read those arrays when they mesh a patch (crates/core/src/fold.rs, crates/mesher/src/fold.rs).

**The fold.** A carve is a smooth map M of the ground sheet onto a folded surface: every lattice point p = (x, z) of the heightfield
mesh goes to M(p) = (x, H(x, z), z) + delta(p), with delta = 0 outside the carve's region. The sheet keeps its topology (no hole,
no stitch: the region's border vertices are the heightfield's own), the winding stays outward (rock behind every face, as vanilla;
an underside faces down by itself) and both patches on a border see the same delta (a function of world position). The adaptive
mesher forces 4 m quads where delta != 0 (`FoldField.near`), the kernels' `fold_mesh` moves those vertices onto M with directions = the fold's
normals, and their quads get the surface "fold", whose texels the writer solves along the vertex directions onto M (vanilla bores: displacement ~0, tiles 3 / 5 / 9, T6 section 1). A tunnel bore (wave 4, D13) is another delta of the same kind (a
swept arch profile) and plugs in here as one more carve class with `delta` / `stadium` / `spec`.

**The cliff** (kind `cliff`): a polyline (smoothed, 1 m cross sections), `overhang` O (m: how far the lip reaches out past the foot),
`band` [lo, hi] (m above the ground at the foot: the undercut spans lo..hi), `roughness` 0..1 and `side` (auto = towards the lower
ground). Each cross section is a path from the strip's low border (+W) to its high border (-W): the ground as it is up to a rounded
foot (FILLET), a wall to lo, a scooped underside (quarter ellipse, vertical at lo, horizontal at the lip) to hi, a round nose of
thickness T, then the top back over the scoop at hi + T, meeting the old ground behind (soft max) and fading to it at -W. The strip
lattice maps onto the path by the old ground's own curvature-weighted arc length scaled to the path's (`_wlen`, `Cliff.sigma`):
tight turns get shorter quads, the weighted stretch stays <= STRETCH (which sets W), and a vanishing cliff maps onto the identity.
Over the line's ends the cliff shrinks with tau and is blended into the old ground (`morph`).

**Column top** (`CliffField(H, specs)`, the generator's H when cliffs exist): the highest fold surface over each column (rasterised
triangles, 0.5 m), so far LODs 10-12, plants, baked trees and the material classes see the overhang's top; the navmesh, horizon and
PDA bakes read the baked heightmap and do not (docs/terrain.md: an overhang 12 m wide is sub-texel for the 16 m horizon maps).

Guards (`CliffError`, with the reason): overhang 1..40 m, band 0 <= lo < hi <= 120 m with hi - lo >= 4, line >= 48 m, turn radius
of the smoothed line >= W + 4 (else the cross sections cross), strips of two cliffs apart, and no self-intersection of the folded
sheet (`self_intersections`, ground under the lip included).

Usage: python tools/re/terrain_carve.py check <cliffs.json> --cell X Z --heightmap FILE   (build the fold, print W / extent, guards)
"""
import hashlib
import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import terrain_gen as tg  # noqa: E402

DU = 1.0                 # m: cross sections along the line
DQ = 0.25                # m: profile samples across the strip
RES = 0.5                # m: raster of the fold field (delta) and of the column top
STRETCH = 1.7            # max weighted path length / strip width (quad stretch across the strip)
KAPPA_W = 3.0            # m: the lattice maps onto the path by arc length weighted 1 + KAPPA_W x curvature, so the tight turns (foot
                         # fillet, nose) get shorter quads: the vertex directions then stay close to the surface normal
FILLET = 4.0             # m: radius of the rounded foot (ground into wall); the undercut starts at least this high
W_RANGE = (32.0, 128.0)  # m: strip half width
OVERHANG = (1.0, 40.0)   # m
BAND_MAX = 120.0         # m above the foot
MIN_LENGTH = 48.0        # m of smoothed line
NOISE_SCALE = 16.0       # m: roughness wavelength (fBm, 2 octaves: 16 / 8 m; the fold quads are ~4 m)
EPS = 1e-6


class CliffError(ValueError):
    pass


def _smooth(P, it=4):
    """Chaikin corner cutting of an open polyline, ends kept."""
    for _ in range(it):
        if len(P) < 3:
            return P
        Q = [P[0]]
        for a, b in zip(P[:-1], P[1:]):
            Q += [0.75 * a + 0.25 * b, 0.25 * a + 0.75 * b]
        Q.append(P[-1])
        P = np.array(Q)
    return P


def _resample(P, step):
    seg = np.linalg.norm(np.diff(P, axis=0), axis=1)
    cum = np.concatenate([[0], np.cumsum(seg)])
    n = max(2, int(round(cum[-1] / step)) + 1)
    s = np.linspace(0, cum[-1], n)
    return np.stack([np.interp(s, cum, P[:, 0]), np.interp(s, cum, P[:, 1])], -1), s


def _wlen(P):
    """Cumulative curvature-weighted arc length of a 2-D polyline (segment length + KAPPA_W x turning, turning smoothed over
    9 samples; conservative, so a tiny segment at a joint adds nothing)."""
    seg = np.linalg.norm(np.diff(P, axis=0), axis=1)
    ang = np.unwrap(np.arctan2(np.diff(P[:, 1]), np.diff(P[:, 0])))
    turn = np.convolve(np.concatenate([[0], np.abs(np.diff(ang)), [0]]), np.ones(9) / 9, "same")
    return np.concatenate([[0], np.cumsum(seg + KAPPA_W * 0.5 * (turn[:-1] + turn[1:]))])


def smoothstep(e0, e1, x):
    t = np.clip((np.asarray(x, float) - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def validate(spec):
    """Raise CliffError for a cliff spec the fold cannot take (the step reports it on the entity)."""
    name = spec.get("name", "cliff")
    pts = spec.get("points") or []
    if len(pts) < 2 or not all(isinstance(p, (list, tuple)) and len(p) == 2 for p in pts):
        raise CliffError(f"cliff {name}: needs a line of at least 2 points")
    O = spec.get("overhang", 10.0)
    if isinstance(O, bool) or not isinstance(O, (int, float)) or not OVERHANG[0] <= O <= OVERHANG[1]:
        raise CliffError(f"cliff {name}: overhang {O!r}: {OVERHANG[0]:g}..{OVERHANG[1]:g} m (how far the lip reaches past the foot)")
    band = spec.get("band", [0.0, 30.0])
    if (not isinstance(band, (list, tuple)) or len(band) != 2 or not all(isinstance(v, (int, float)) for v in band)
            or not 0 <= band[0] < band[1] <= BAND_MAX or band[1] - band[0] < 4):
        raise CliffError(f"cliff {name}: band {band!r}: [lo, hi] m above the ground at the foot, 0 <= lo < hi <= {BAND_MAX:g}, "
                         "hi - lo >= 4 (the undercut spans lo..hi)")
    r = spec.get("roughness", 0.3)
    if isinstance(r, bool) or not isinstance(r, (int, float)) or not 0 <= r <= 1:
        raise CliffError(f"cliff {name}: roughness {r!r}: 0..1")
    if spec.get("side", "auto") not in ("auto", "left", "right"):
        raise CliffError(f"cliff {name}: side {spec.get('side')!r}: auto, left or right (where the lip leans out to)")
    T = spec.get("thickness")
    if T is not None and (isinstance(T, bool) or not isinstance(T, (int, float)) or not 2 <= T < 2 * O):
        raise CliffError(f"cliff {name}: thickness {T!r}: 2 m .. 2 x overhang (the lip's nose)")


class Cliff:
    """One cliff: smoothed line, strip half width W, cross-section paths and the delta raster (module doc)."""

    def __init__(self, spec, H):
        validate(spec)
        self.spec, self.name = spec, spec.get("name", "cliff")
        self.O = float(spec.get("overhang", 10.0))
        self.lo, self.hi = (float(v) for v in spec.get("band", [0.0, 30.0]))
        self.rough = float(spec.get("roughness", 0.3))
        self.T = float(spec["thickness"]) if spec.get("thickness") is not None else float(np.clip(0.35 * (self.hi - self.lo), 2.0,
                                                                                                   min(12.0, 1.5 * self.O)))
        self.Os = self.O - self.T / 2                              # scoop reach = the nose's centre line
        if self.Os < 0.5:
            raise CliffError(f"cliff {self.name}: overhang {self.O:g} m is too small for a {self.T:g} m thick lip")
        C, s = _resample(_smooth(np.array(spec["points"], float)), DU)
        self.U = float(s[-1])
        if self.U < MIN_LENGTH:
            raise CliffError(f"cliff {self.name}: line {self.U:.0f} m long, at least {MIN_LENGTH:g} m (its ends fade out)")
        t = np.gradient(C, axis=0)
        t /= np.linalg.norm(t, axis=1, keepdims=True)
        left = np.stack([-t[:, 1], t[:, 0]], -1)
        side = spec.get("side", "auto")
        if side == "auto":                                         # the lip leans out over the lower ground
            a = np.mean(H(*(C + 12 * left).T) - H(*(C - 12 * left).T))
            side = "left" if a < 0 else "right"
        self.n = left if side == "left" else -left                 # outward (towards the air in front of the face)
        self.C, self.s = C, s
        # strip half width: weighted path length <= STRETCH x 2W on flat ground (turns: fillet, scoop, nose ~ 2.5 pi)
        scoop = math.pi / 2 * math.sqrt((self.Os ** 2 + (self.hi - self.lo) ** 2) / 2)
        extra = max(self.lo, FILLET) + scoop + math.pi * self.T / 2 + self.Os + KAPPA_W * 2.5 * math.pi
        self.W = float(np.clip(math.ceil(extra / (2 * (STRETCH - 1)) / 4) * 4, *W_RANGE))
        cr = t[:-1, 0] * t[1:, 1] - t[:-1, 1] * t[1:, 0]
        ang = np.abs(np.arctan2(cr, np.sum(t[:-1] * t[1:], axis=1)))
        radius = DU / max(float(np.convolve(ang, np.ones(5) / 5, "same").max()), EPS)
        if radius < self.W + 4:
            raise CliffError(f"cliff {self.name}: the line turns with a radius of {radius:.0f} m; the strip reaches {self.W:.0f} m "
                             f"each side, so turns need a radius >= {self.W + 4:.0f} m (straighten it or split it)")
        self.Lt = float(np.clip(self.U / 3, 16.0, self.W))         # end fade
        self.tau = smoothstep(0, self.Lt, s) * smoothstep(0, self.Lt, self.U - s)   # cliff size along the line (end fades)
        self.morph = smoothstep(0, 0.4, self.tau)                 # blend with the old ground: done while the cliff is still small
        self.Qg = np.arange(-self.W, self.W + DQ / 2, DQ)
        P = C[:, None, :] + self.n[:, None, :] * self.Qg[None, :, None]
        self.h = H(P[..., 0], P[..., 1])                           # [k, q]: old ground across every cross section
        self.paths = [self._path(k) for k in range(len(C))]
        self.noise = tg.Noise(int(hashlib.sha1(self.name.encode()).hexdigest()[:8], 16) & 0x7FFFFFFF)
        self.amp = self.rough * min(0.05 * (self.hi - self.lo), 0.12 * self.T, 1.2)   # gentle bumps (slope <= ~0.5 at NOISE_SCALE):
                                                                                         # the fold quads must follow them
        self.box = (float(C[:, 0].min() - self.W - 2), float(C[:, 1].min() - self.W - 2),
                    float(C[:, 0].max() + self.W + 2), float(C[:, 1].max() + self.W + 2))

    def _path(self, k):
        """Cross section k: {cum: arc length, cw: curvature-weighted arc length (the lattice maps onto this), x across (+ = out),
        y, nx / ny: 2-D normal, sf0 / sf1: face start / end arc length}. In the end fades the cliff shrinks with tau (and is then
        blended with the old ground by tau): only a small cliff is ever half blended."""
        Q, h = self.Qg, self.h[k]
        y0 = float(np.interp(0.0, Q, h))
        g_ = max(float(self.tau[k]), 0.05)
        W = self.W
        hi, Os, T, rf = self.hi * g_, self.Os * g_, self.T * g_, FILLET * g_
        lo = min(max(self.lo * g_, rf), hi - 2 * g_)                # the undercut starts above the rounded foot
        parts = []
        g = Q[Q >= rf][::-1]                                       # ground: +W -> the fillet
        parts.append(np.stack([g, np.interp(g, Q, h)], -1))
        g0 = float(np.interp(rf, Q, h))
        sl = (float(np.interp(rf + 1, Q, h)) - g0) / 1.0
        b = np.linspace(0, 1, 41)[1:, None]                         # fillet: cubic Bezier, ground slope -> vertical at (0, y0 + rf)
        P0, P1 = np.array([rf, g0]), np.array([rf - 0.55 * rf, g0 - 0.55 * rf * sl])
        P3 = np.array([0.0, max(y0 + rf, g0 + 0.25 * rf)])
        P2 = P3 - [0, 0.55 * (P3[1] - g0)]
        parts.append((1 - b) ** 3 * P0 + 3 * (1 - b) ** 2 * b * P1 + 3 * (1 - b) * b ** 2 * P2 + b ** 3 * P3)
        if y0 + lo > P3[1]:
            v = np.linspace(P3[1], y0 + lo, max(2, int((y0 + lo - P3[1]) / DQ) + 1))[1:]
            parts.append(np.stack([np.zeros_like(v), v], -1))
        th = np.linspace(0, math.pi / 2, 160)[1:]                   # scoop: vertical at lo, horizontal at the lip
        parts.append(np.stack([Os * (1 - np.cos(th)), y0 + lo + (hi - lo) * np.sin(th)], -1))
        ph = np.linspace(0, math.pi, 80)[1:]                        # nose
        parts.append(np.stack([Os + T / 2 * np.sin(ph), y0 + hi + T / 2 - T / 2 * np.cos(ph)], -1))
        q = np.linspace(Os, -W, max(2, int(round((Os + W) / DQ)) + 1))[1:]   # top: back over the scoop to exactly -W
        yt = y0 + hi + T
        hq = np.interp(q, Q, h)
        top = yt + 2.0 * g_ * np.logaddexp(0, (hq - yt) / (2.0 * g_))   # soft max (old ground behind higher than the top: follow it)
        top = top + (hq - top) * smoothstep(-W / 2, -W, q)
        parts.append(np.stack([q, top], -1))
        nf0 = len(parts[0])
        nf1 = nf0 + sum(len(p) for p in parts[1:-1])
        P = np.concatenate(parts)
        cum = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))])
        cw = _wlen(P)
        # the lattice maps onto the path by the OLD ground's own weighted arc length (from +W), scaled to the path's: where the
        # path is the old ground and the cliff vanishes (the end fades) the map is the identity, not a slide along the slope
        aid = _wlen(np.stack([Q[::-1], h[::-1]], -1))               # from +W (Q descending)
        d = np.gradient(P, axis=0)
        d /= np.maximum(np.linalg.norm(d, axis=1, keepdims=True), EPS)
        return {"cum": cum, "cw": cw, "x": P[:, 0], "y": P[:, 1], "nx": -d[:, 1], "ny": d[:, 0], "sf0": cum[nf0 - 1],
                "sf1": cum[nf1 - 1], "qd": Q[::-1], "aid": aid}

    @staticmethod
    def sigma(pa, q):
        """Path fraction (of the weighted length) of lattice offset q across."""
        return np.interp(-q, -pa["qd"], pa["aid"]) / pa["aid"][-1]

    @staticmethod
    def q_of(pa, sig):
        """Lattice offset across of path fraction sig (inverse of sigma)."""
        return -np.interp(sig * pa["aid"][-1], pa["aid"], -pa["qd"])

    def project(self, X, Z):
        """(u along the line, signed q across: + = out, segment index, fraction) of world points."""
        C = self.C
        A, AB = C[:-1], C[1:] - C[:-1]
        L2 = np.sum(AB * AB, axis=1)
        X, Z = np.asarray(X, float).ravel(), np.asarray(Z, float).ravel()
        u, q, kk, ff = (np.empty(len(X)) for _ in range(4))
        for c0 in range(0, len(X), 2048):
            px, pz = X[c0:c0 + 2048, None], Z[c0:c0 + 2048, None]
            t = np.clip(((px - A[:, 0]) * AB[:, 0] + (pz - A[:, 1]) * AB[:, 1]) / L2, 0, 1)
            dx, dz = px - (A[:, 0] + t * AB[:, 0]), pz - (A[:, 1] + t * AB[:, 1])
            k = np.argmin(dx * dx + dz * dz, axis=1)
            r = np.arange(len(k))
            f = t[r, k]
            n = self.n[k] * (1 - f[:, None]) + self.n[k + 1] * f[:, None]
            sgn = np.sign(dx[r, k] * n[:, 0] + dz[r, k] * n[:, 1])
            u[c0:c0 + 2048] = self.s[k] + f * DU
            q[c0:c0 + 2048] = np.where(sgn == 0, 1, sgn) * np.hypot(dx[r, k], dz[r, k])
            kk[c0:c0 + 2048], ff[c0:c0 + 2048] = k, f
        return u, q, kk.astype(int), ff

    def delta_exact(self, X, Z):
        """delta (world X, Y, Z offsets) at world points, from the cross sections (the raster samples this)."""
        X, Z = np.asarray(X, float).ravel(), np.asarray(Z, float).ravel()
        u, q, k, f = self.project(X, Z)
        out = np.zeros((len(X), 3))
        inside = np.abs(q) < self.W
        for kk in np.unique(k[inside]):
            sel = np.flatnonzero(inside & (k == kk))
            for k2 in (kk, kk + 1):
                pa = self.paths[k2]
                cum, sf0, sf1 = pa["cum"], pa["sf0"], pa["sf1"]
                s = np.interp(self.sigma(pa, q[sel]) * pa["cw"][-1], pa["cw"], cum)
                cx, cy = np.interp(s, cum, pa["x"]), np.interp(s, cum, pa["y"])
                if self.amp > 0:
                    win = smoothstep(sf0, sf0 + 2, s) * smoothstep(sf1, sf1 - 2, s)
                    a = self.amp * win * self.noise.fbm(self.s[k2] / NOISE_SCALE, (s - sf0) / NOISE_SCALE, octaves=2)
                    cx, cy = cx + a * np.interp(s, cum, pa["nx"]), cy + a * np.interp(s, cum, pa["ny"])
                dx, dy = cx - q[sel], cy - np.interp(q[sel], self.Qg, self.h[k2])
                w = (1 - f[sel]) if k2 == kk else f[sel]
                t = self.morph[k2] * w
                out[sel, 0] += t * dx * self.n[k2, 0]
                out[sel, 2] += t * dx * self.n[k2, 1]
                out[sel, 1] += t * dy
        return out

    def stadium(self):
        """Reach of the fold round the line (m): the strip half width (the image stays inside it)."""
        return self.W


class FoldField:
    """All carves of a heightfield: delta / M / normals from per-carve rasters, the column top, the solver and the checks."""

    def __init__(self, H, specs):
        self.H = H
        self.specs = list(specs)
        self.cliffs = [Cliff(s, H) for s in self.specs]
        for a in range(len(self.cliffs)):
            for b in range(a + 1, len(self.cliffs)):
                A, B = self.cliffs[a], self.cliffs[b]
                d = np.min(np.linalg.norm(A.C[:, None, :] - B.C[None, ::4, :], axis=2))
                if d < A.W + B.W:
                    raise CliffError(f"cliffs {A.name} and {B.name}: their strips overlap ({d:.0f} m apart, need >= "
                                     f"{A.W + B.W:.0f} m); join them into one line or move them apart")
        self.rasters = [self._raster(c) for c in self.cliffs]
        self.tops, self.gaps = zip(*[self._top(c, r) for c, r in zip(self.cliffs, self.rasters)]) if self.cliffs else ((), ())

    # ---- rasters
    def _raster(self, c):
        x0, z0, x1, z1 = c.box
        nx, nz = int(math.ceil((x1 - x0) / RES)) + 1, int(math.ceil((z1 - z0) / RES)) + 1
        gx, gz = x0 + np.arange(nx) * RES, z0 + np.arange(nz) * RES
        GX, GZ = np.meshgrid(gx, gz)
        D = c.delta_exact(GX, GZ).reshape(nz, nx, 3).astype(np.float64)
        return {"x0": x0, "z0": z0, "nx": nx, "nz": nz, "D": D}

    @staticmethod
    def _bilin(r, A, X, Z):
        u = np.clip((X - r["x0"]) / RES, 0, r["nx"] - 1 - 1e-9)
        v = np.clip((Z - r["z0"]) / RES, 0, r["nz"] - 1 - 1e-9)
        i, j = u.astype(int), v.astype(int)
        fu, fv = (u - i)[..., None] if A.ndim == 3 else u - i, (v - j)[..., None] if A.ndim == 3 else v - j
        return ((A[j, i] * (1 - fu) + A[j, i + 1] * fu) * (1 - fv) + (A[j + 1, i] * (1 - fu) + A[j + 1, i + 1] * fu) * fv)

    def _inbox(self, r, X, Z):
        return (X >= r["x0"]) & (X <= r["x0"] + (r["nx"] - 1) * RES) & (Z >= r["z0"]) & (Z <= r["z0"] + (r["nz"] - 1) * RES)

    def delta(self, X, Z):
        X, Z = np.broadcast_arrays(np.asarray(X, float), np.asarray(Z, float))
        shape, X, Z = X.shape, X.ravel(), Z.ravel()
        out = np.zeros((len(X), 3))
        for r in self.rasters:
            m = self._inbox(r, X, Z)
            if m.any():
                out[m] += self._bilin(r, r["D"], X[m], Z[m])
        return out.reshape(shape + (3,))

    def M(self, X, Z):
        """Fold surface point of the lattice (param) point (world X, Z)."""
        X, Z = np.asarray(X, float), np.asarray(Z, float)
        return np.stack([X, self.H(X, Z), Z], -1) + self.delta(X, Z)

    def frame(self, X, Z, e=0.05):
        """(M, dM/dx, dM/dz) at param points."""
        M = self.M(X, Z)
        Mx = (self.M(X + e, Z) - self.M(X - e, Z)) / (2 * e)
        Mz = (self.M(X, Z + e) - self.M(X, Z - e)) / (2 * e)
        return M, Mx, Mz

    def normal(self, X, Z):
        """Outward unit normal of the fold surface at param points (+Y on unfolded ground: the heightfield's winding)."""
        _, Mx, Mz = self.frame(X, Z)
        n = np.cross(Mz, Mx)
        return n / np.maximum(np.linalg.norm(n, axis=-1, keepdims=True), EPS)

    def influence(self, X, Z, tol=1e-4):
        return np.linalg.norm(self.delta(X, Z), axis=-1) > tol

    def near(self, x0, z0, x1, z1, margin=4.0):
        """Does the world box come within margin of a fold (the mesher forces 4 m quads there)?"""
        cx, cz, hd = (x0 + x1) / 2, (z0 + z1) / 2, math.hypot(x1 - x0, z1 - z0) / 2
        for c in self.cliffs:
            if not (c.box[0] - margin - hd <= cx <= c.box[2] + margin + hd and c.box[1] - margin - hd <= cz <= c.box[3] + margin + hd):
                continue
            if float(np.min(np.hypot(c.C[:, 0] - cx, c.C[:, 1] - cz))) <= c.W + margin + hd + DU:
                return True
        return False

    def digest(self, box, margin=8.0):
        """sha1 of the specs of the folds that reach the world box (patch cache key; '' when none does)."""
        x0, z0, x1, z1 = box
        hit = [c.spec for c in self.cliffs if c.box[0] - margin <= x1 and c.box[2] + margin >= x0
               and c.box[1] - margin <= z1 and c.box[3] + margin >= z0]
        return hashlib.sha1(json.dumps(hit, sort_keys=True).encode()).hexdigest() if hit else ""

    # ---- column top
    def _top(self, c, r):
        """(highest fold surface per raster node, distance of the nearest fold layer to the heightmap there): the triangles of the
        folded raster rasterised in X / Z (max Y, min |Y - H|); NaN / inf where no influenced triangle covers the node."""
        nx, nz, D = r["nx"], r["nz"], r["D"]
        gx, gz = r["x0"] + np.arange(nx) * RES, r["z0"] + np.arange(nz) * RES
        GX, GZ = np.meshgrid(gx, gz)
        Hg = self.H(GX, GZ)
        I = np.stack([GX, Hg, GZ], -1) + D
        infl = np.linalg.norm(D, axis=-1) > 1e-4
        cell = infl[:-1, :-1] | infl[1:, :-1] | infl[:-1, 1:] | infl[1:, 1:]
        jj, ii = np.nonzero(cell)
        top = np.full((nz, nx), -np.inf)
        gap = np.full((nz, nx), np.inf)
        a, b, cc, d = I[jj, ii], I[jj, ii + 1], I[jj + 1, ii], I[jj + 1, ii + 1]
        for t0, t1, t2 in ((a, cc, d), (a, d, b)):
            lo = np.minimum(np.minimum(t0, t1), t2)
            hi = np.maximum(np.maximum(t0, t1), t2)
            i0 = np.ceil((lo[:, 0] - r["x0"]) / RES - 1e-9).astype(int)
            j0 = np.ceil((lo[:, 2] - r["z0"]) / RES - 1e-9).astype(int)
            span = int(max(np.max((hi[:, 0] - lo[:, 0]) / RES), np.max((hi[:, 2] - lo[:, 2]) / RES))) + 2
            ex, ez = t1 - t0, t2 - t0
            den = ex[:, 0] * ez[:, 2] - ex[:, 2] * ez[:, 0]
            ok = np.abs(den) > 1e-9
            for di in range(span):
                for dj in range(span):
                    ni, nj = i0 + di, j0 + dj
                    px, pz = r["x0"] + ni * RES - t0[:, 0], r["z0"] + nj * RES - t0[:, 2]
                    with np.errstate(divide="ignore", invalid="ignore"):
                        wb = (px * ez[:, 2] - pz * ez[:, 0]) / den
                        wc = (ex[:, 0] * pz - ex[:, 2] * px) / den
                    m = ok & (wb >= -1e-6) & (wc >= -1e-6) & (wb + wc <= 1 + 1e-6) & (ni >= 0) & (ni < nx) & (nj >= 0) & (nj < nz)
                    if m.any():
                        y = t0[m, 1] + wb[m] * ex[m, 1] + wc[m] * ez[m, 1]
                        np.maximum.at(top, (nj[m], ni[m]), y)
                        np.minimum.at(gap, (nj[m], ni[m]), np.abs(y - Hg[nj[m], ni[m]]))
        top[~np.isfinite(top)] = np.nan
        return top, gap

    def column_top(self, X, Z):
        """Highest surface over (world X, Z): the fold's top where a fold covers the column, else H."""
        X, Z = np.broadcast_arrays(np.asarray(X, float), np.asarray(Z, float))
        shape, X, Z = X.shape, X.ravel(), Z.ravel()
        y = np.array(self.H(X, Z), float)
        for r, top in zip(self.rasters, self.tops):
            m = self._inbox(r, X, Z)
            if not m.any():
                continue
            u = np.clip((X[m] - r["x0"]) / RES, 0, r["nx"] - 1 - 1e-9)
            v = np.clip((Z[m] - r["z0"]) / RES, 0, r["nz"] - 1 - 1e-9)
            i, j = u.astype(int), v.astype(int)
            fu, fv = u - i, v - j
            c4 = np.stack([top[j, i], top[j, i + 1], top[j + 1, i], top[j + 1, i + 1]], -1)
            w4 = np.stack([(1 - fu) * (1 - fv), fu * (1 - fv), (1 - fu) * fv, fu * fv], -1)
            have = np.isfinite(c4).all(-1)
            t = np.sum(np.nan_to_num(c4) * w4, -1)
            sub = y[m]
            sub[have] = t[have]
            y[m] = sub
        return y.reshape(shape)

    def buried(self, X, Z, tol=1.0):
        """Is the heightmap ground at (world X, Z) gone under a fold (covered, and no fold layer within tol m of it)? The
        navmesh (navmesh_gen --cliffs) drops its triangles there; under an overhang the ground stays."""
        X, Z = np.broadcast_arrays(np.asarray(X, float), np.asarray(Z, float))
        shape, X, Z = X.shape, X.ravel(), Z.ravel()
        out = np.zeros(len(X), bool)
        for r, top, gap in zip(self.rasters, self.tops, self.gaps):
            m = self._inbox(r, X, Z)
            if m.any():
                i = np.clip(np.round((X[m] - r["x0"]) / RES).astype(int), 0, r["nx"] - 1)
                j = np.clip(np.round((Z[m] - r["z0"]) / RES).astype(int), 0, r["nz"] - 1)
                out[m] |= np.isfinite(top[j, i]) & (gap[j, i] > tol)
        return out.reshape(shape)

    # ---- checking
    def covers(self, X, Z, margin=2.0):
        """Points (world X, Z) inside some carve's strip (+ margin): there the target surface is the fold, not H."""
        X, Z = np.asarray(X, float).ravel(), np.asarray(Z, float).ravel()
        out = np.zeros(len(X), bool)
        for c in self.cliffs:
            m = (X >= c.box[0]) & (X <= c.box[2]) & (Z >= c.box[1]) & (Z <= c.box[3])
            if m.any():
                _, q, _, _ = c.project(X[m], Z[m])
                out[np.flatnonzero(m)[np.abs(q) < c.W + margin]] = True
        return out

    def dist(self, P):
        """Distance (m) of world points P (n, 3) to the fold surface: initial param from the point's own cross section (nearest
        point of the path), then Gauss-Newton on |M(p) - P|."""
        P = np.asarray(P, float).reshape(-1, 3)
        p0 = P[:, [0, 2]].copy()
        best = np.full(len(P), np.inf)
        for c in self.cliffs:
            u, q, k, f = c.project(P[:, 0], P[:, 2])
            near = (np.abs(q) < c.W + 2) & (u > 0) & (u < c.U)          # past the line's ends the fold has faded (tau 0)
            for kk in np.unique(k[near]):
                sel = np.flatnonzero(near & (k == kk))
                pa = c.paths[kk]
                px, py = pa["x"], pa["y"]
                qi = c.q_of(pa, pa["cw"] / pa["cw"][-1])              # param across of every path point
                hi_ = np.interp(qi, c.Qg, c.h[kk])
                ax, ay = qi + c.morph[kk] * (px - qi), hi_ + c.morph[kk] * (py - hi_)   # the faded cross section
                d2 = (ax[None, :] - q[sel, None]) ** 2 + (ay[None, :] - P[sel, 1, None]) ** 2
                a = np.argmin(d2, axis=1)
                e = np.sqrt(d2[np.arange(len(sel)), a])
                qq = qi[a]
                base = c.C[kk] + c.n[kk] * qq[:, None]
                upd = e < best[sel]
                p0[sel[upd]], best[sel[upd]] = base[upd], e[upd]
        p = p0
        for _ in range(8):
            M, Mx, Mz = self.frame(p[:, 0], p[:, 1])
            J = np.stack([Mx, Mz], -1)                                 # (n, 3, 2)
            JtJ = np.einsum("nki,nkj->nij", J, J) + 1e-9 * np.eye(2)
            g = np.einsum("nki,nk->ni", J, P - M)
            p = p + np.clip(np.linalg.solve(JtJ, g[..., None])[..., 0], -4, 4)
        return np.linalg.norm(self.M(p[:, 0], p[:, 1]) - P, axis=-1)

    def sheet(self, c_index=0, step=2):
        """Triangles of the folded raster (every `step` nodes, influenced cells + 1 ring) and their cell indices."""
        r = self.rasters[c_index]
        D = r["D"][::step, ::step]
        nz, nx = D.shape[:2]
        gx, gz = r["x0"] + np.arange(nx) * RES * step, r["z0"] + np.arange(nz) * RES * step
        GX, GZ = np.meshgrid(gx, gz)
        I = np.stack([GX, self.H(GX, GZ), GZ], -1) + D
        infl = np.linalg.norm(D, axis=-1) > 1e-4
        cell = infl[:-1, :-1] | infl[1:, :-1] | infl[:-1, 1:] | infl[1:, 1:]
        cell[1:] |= cell[:-1].copy()
        cell[:-1] |= cell[1:].copy()
        cell[:, 1:] |= cell[:, :-1].copy()
        cell[:, :-1] |= cell[:, 1:].copy()
        jj, ii = np.nonzero(cell)
        a, b, cc, d = I[jj, ii], I[jj, ii + 1], I[jj + 1, ii], I[jj + 1, ii + 1]
        tris = np.concatenate([np.stack([a, cc, d], 1), np.stack([a, d, b], 1)])
        ids = np.concatenate([np.stack([jj, ii], -1)] * 2)
        return tris, ids

    def check_sheets(self):
        """CliffError when a folded sheet intersects itself (lip into the ground, the top through the scoop, crossing sections)."""
        for k, c in enumerate(self.cliffs):
            tris, ids = self.sheet(k)
            bad = self_intersections(tris, lambda a, b: np.all(np.abs(ids[a] - ids[b]) <= 1, axis=-1))
            if len(bad):
                t = tris[bad[0][0]].mean(0)
                raise CliffError(f"cliff {c.name}: the folded surface intersects itself near ({t[0]:.0f}, {t[2]:.0f}) (lip into the "
                                 "ground in front, or the line too curved for the overhang): raise the band, lower the overhang or "
                                 "straighten the line")


def self_intersections(tris, adjacent=None, cell=None, eps=1e-6):
    """Pairs (i, j) of triangles (n, 3, 3) that intersect each other, skipping pairs that share a vertex position and pairs
    adjacent(i_array, j_array) marks. Edge-versus-triangle test (Moller-Trumbore) both ways, over a 3-D grid hash."""
    tris = np.asarray(tris, float)
    n = len(tris)
    if n < 2:
        return []
    lo, hi = tris.min(1), tris.max(1)
    cell = cell or max(1.0, float(np.max(hi - lo)) * 1.01)
    c0 = np.floor(lo / cell).astype(np.int64)
    c1 = np.floor(hi / cell).astype(np.int64)
    ent_t, ent_k = [], []
    span = c1 - c0
    for dx in range(int(span[:, 0].max()) + 1):
        for dy in range(int(span[:, 1].max()) + 1):
            for dz in range(int(span[:, 2].max()) + 1):
                m = (span[:, 0] >= dx) & (span[:, 1] >= dy) & (span[:, 2] >= dz)
                c = c0[m] + [dx, dy, dz]
                ent_t.append(np.flatnonzero(m))
                ent_k.append((c[:, 0] * 1000003 + c[:, 1]) * 1000033 + c[:, 2])
    t_ = np.concatenate(ent_t)
    k_ = np.concatenate(ent_k)
    o = np.argsort(k_, kind="stable")
    t_, k_ = t_[o], k_[o]
    starts = np.flatnonzero(np.concatenate([[True], k_[1:] != k_[:-1], [True]]))
    pi, pj = [], []
    for a, b in zip(starts[:-1], starts[1:]):
        if b - a < 2:
            continue
        g = t_[a:b]
        I, J = np.triu_indices(len(g), 1)
        pi.append(g[I])
        pj.append(g[J])
    if not pi:
        return []
    pairs = np.unique(np.stack([np.concatenate(pi), np.concatenate(pj)], -1), axis=0)
    pairs = pairs[np.all(lo[pairs[:, 0]] <= hi[pairs[:, 1]] + eps, 1) & np.all(lo[pairs[:, 1]] <= hi[pairs[:, 0]] + eps, 1)]
    if adjacent is not None and len(pairs):
        pairs = pairs[~adjacent(pairs[:, 0], pairs[:, 1])]
    out = []
    for c0 in range(0, len(pairs), 200000):
        pc = pairs[c0:c0 + 200000]
        A, B = tris[pc[:, 0]], tris[pc[:, 1]]
        share = np.zeros(len(pc), bool)
        for u in range(3):
            for v in range(3):
                share |= np.all(np.abs(A[:, u] - B[:, v]) < 1e-4, axis=1)
        hit = np.zeros(len(pc), bool)
        for S, T in ((A, B), (B, A)):
            v0, e1, e2 = T[:, 0], T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]
            for u in range(3):
                o_, e_ = S[:, u], S[:, (u + 1) % 3] - S[:, u]
                pv = np.cross(e_, e2)
                det = np.sum(e1 * pv, 1)
                ok = np.abs(det) > 1e-12
                inv = np.where(ok, 1 / np.where(ok, det, 1), 0)
                tv = o_ - v0
                uu = np.sum(tv * pv, 1) * inv
                qv = np.cross(tv, e1)
                vv = np.sum(e_ * qv, 1) * inv
                tt = np.sum(e2 * qv, 1) * inv
                hit |= ok & (uu > 1e-4) & (vv > 1e-4) & (uu + vv < 1 - 1e-4) & (tt > 1e-4) & (tt < 1 - 1e-4)
        out += [tuple(p) for p in pc[hit & ~share]]
    return out


class CliffField:
    """The generator's H when a layer has cliffs: H's column top (FoldField.column_top), the fold itself as `.fold`, everything
    else (seed, sites, paint, region_digest, ...) from the wrapped heightfield."""

    def __init__(self, H, specs):
        self.base = H
        self.fold = FoldField(H, specs)
        self.fold.check_sheets()

    def __getattr__(self, k):
        if k in ("base", "fold"):
            raise AttributeError(k)
        return getattr(self.base, k)

    def __call__(self, x, z):
        return self.fold.column_top(x, z)

    def cliffs_digest(self, box):
        return self.fold.digest(box)


def load(path):
    """Cliff specs of a --cliffs file ({"cliffs": [...]})."""
    return json.load(open(path))["cliffs"]


# ---------------------------------------------------------------- the checker's view

def rim_keys(fold, ox, oz, size):
    """Patch-local positions of the patch rim's lattice points (2 m) as the fold moved them (open_edges: rim edges stay open)."""
    g = np.arange(0, size + 1e-6, 2.0)
    pts = np.concatenate([np.stack([g, np.zeros_like(g)], -1), np.stack([g, np.full_like(g, size)], -1),
                          np.stack([np.zeros_like(g), g], -1), np.stack([np.full_like(g, size), g], -1)])
    X, Z = pts[:, 0] + ox, pts[:, 1] + oz
    m = fold.influence(X, Z, 1e-6)
    M = fold.M(X[m], Z[m])
    return np.stack([(M[:, 0] - ox), M[:, 1], (M[:, 2] - oz)], -1)


def main(argv):
    if len(argv) < 2 or argv[0] != "check":
        sys.exit(__doc__)
    opts = {"--heightmap": "", "--hm-range": "-200,800"}
    cell, pos, it = None, [], iter(argv[1:])
    for a in it:
        if a == "--cell":
            cell = (int(next(it)), int(next(it)))
        elif a in opts:
            opts[a] = next(it)
        else:
            pos.append(a)
    H = tg.heightfield(*cell, heightmap=opts["--heightmap"], hm_range=opts["--hm-range"])
    try:
        F = CliffField(H, load(pos[0]))
    except CliffError as e:
        sys.exit(f"ERROR {e}")
    for c in F.fold.cliffs:
        print(f"cliff {c.name}: {c.U:.0f} m, W {c.W:.0f} m, overhang {c.O:g} m, band {c.lo:g}..{c.hi:g} m, lip {c.T:.1f} m, "
              f"box {', '.join(f'{v:.0f}' for v in c.box)}")
    print("folds ok (no self-intersection)")


if __name__ == "__main__":
    main(sys.argv[1:])
