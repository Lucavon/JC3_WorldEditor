"""Approximate convex decomposition of a triangle mesh into collision pieces (numpy only).

Usage (from workspace/):
  python tools/re/convex_decomp.py show <model.lod> [--voxel H] [--parts N] [--tol T] [--png out.png]
        decompose a vanilla model's LOD 0 mesh, print the pieces and their fit, optionally draw them (3 views)

Method (docs/asset-pipeline.md 6f):
 1. Voxelize: sample every triangle densely (spacing <= H/2), mark the voxels the samples fall in ("surface"), flood-fill
    the outside from the padded border through non-surface voxels; solid = everything the fill does not reach (closed
    parts are filled, open ones stay shells: a doorway lets the fill into the room).
 2. Split: a part is an axis-aligned box B of the model; its concavity = volume(hull of the surface samples in B) -
    volume(solid voxels in B, surface voxels counted half). The part with the largest concavity is cut by the
    axis-aligned plane (voxel boundaries, up to --cands per axis) that minimises the two halves' summed concavity, until
    every part is below tol x its hull volume (or tol_abs) or there are --parts parts.
 3. Hull: each part's hull is built from the mesh triangles clipped exactly to B (their vertices + the cut points), so
    the pieces follow the real surfaces, not the voxels; then simplified to <= max_verts vertices (k-DOP extremes).
"""
import heapq
import math
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------- mesh input
def mesh_triangles(store, lod, scale=1.0, lod_index=0):
    """(V (n, 3), F (m, 3)) of a model's LOD mesh: every GeneralMK3 block's positions (s16 snorm x block scale) and u16
    triangle-list indices, concatenated."""
    import rbm
    lines = [ln.strip() for ln in store.read(lod)[2].decode("latin-1").splitlines() if ln.strip().endswith(".rbm")]
    d = store.read(lines[lod_index])[2]
    _, bl, end = rbm.blocks(d)
    assert end == len(d), f"{lines[lod_index]}: not GeneralMK3-only"
    Vs, Fs, base = [], [], 0
    for _, f, _ in bl:
        a = np.frombuffer(f["positions"], "<i2").reshape(f["nv"], f["pos_stride"] // 2)[:, :3]
        Vs.append(a.astype(np.float64) / 32767.0 * f["scale"])
        idx = np.frombuffer(f["indices"], "<u2").astype(np.int64).reshape(-1, 3)
        Fs.append(idx + base)
        base += f["nv"]
    return np.vstack(Vs) * scale, np.vstack(Fs)


def authored_pieces(store, lod, scale=None):
    """The convex pieces a generated model brings from its own collision objects (S3D-X: Blender `*_col` meshes, mesh_model.collision_pieces), scaled; None when the
    model has none (then the writers decompose the render mesh as before). `scale` = a float or a per-axis vector."""
    col = getattr(store, "col", None)
    if not col or lod not in col:
        return None
    k = np.asarray(1.0 if scale is None else scale, np.float64)
    return [np.asarray(P, np.float64) * k for P in col[lod]]


# ---------------------------------------------------------------- convex hull (quickhull, numpy-vectorised)
def quickhull(P):
    """Convex hull of points (n, 3) -> (hull vertex array, triangles (k, 3) outward ccw), or None if the points are flat.
    Coplanar input (meshes are full of it) is put in general position by a deterministic jitter of ~1e-6 of the extent;
    the returned vertices are the unjittered input points (so triangles can be slivers: take planes from hull_planes)."""
    h = _hull(P)
    return None if h is None else h[:2]


def _hull(P):
    P = np.unique(np.round(np.asarray(P, np.float64), 5), axis=0)
    if len(P) < 4:
        return None
    ext = float(np.ptp(P, axis=0).max())
    for k in range(4):
        J = P + np.random.default_rng(k).uniform(-1, 1, P.shape) * ext * 1e-6 * 10 ** k
        try:
            h = _quickhull(J, 1e-10 * max(1.0, ext))
        except KeyError:
            continue
        if h is None:
            return None
        used, T = h
        Q = J[used]
        N = np.cross(Q[T[:, 1]] - Q[T[:, 0]], Q[T[:, 2]] - Q[T[:, 0]])
        A = np.linalg.norm(N, axis=1)
        return P[used], T, N / A[:, None], A / 2
    raise RuntimeError("quickhull failed")


def hull_planes(P, merge=True):
    """Outward supporting planes of the hull of P: [(unit normal, d, face area)], normals from the general-position hull,
    d = max over the real points (always a valid outer plane); near-equal planes merged (areas summed)."""
    h = _hull(P)
    if h is None:
        return []
    V, T, N, A = h
    D = (V @ N.T).max(0)
    out = []
    for i in np.argsort(-A):
        if merge:
            for q in out:
                if q[0] @ N[i] > 1 - 1e-6 and abs(q[1] - D[i]) < 1e-5:
                    q[1] = max(q[1], D[i])
                    q[2] += A[i]
                    break
            else:
                out.append([N[i], D[i], A[i]])
        else:
            out.append([N[i], D[i], A[i]])
    return out


def _quickhull(P, tol):
    """Hull of points in general position -> (indices of hull vertices into P, triangles over those) or None."""
    i0 = int(np.argmin(P[:, 0]))
    i1 = int(np.argmax(np.linalg.norm(P - P[i0], axis=1)))
    d01 = P[i1] - P[i0]
    if np.linalg.norm(d01) < tol:
        return None
    i2 = int(np.argmax(np.linalg.norm(np.cross(P - P[i0], d01), axis=1)))
    nrm = np.cross(d01, P[i2] - P[i0])
    if np.linalg.norm(nrm) < tol * np.linalg.norm(d01):
        return None
    nrm /= np.linalg.norm(nrm)
    i3 = int(np.argmax(np.abs((P - P[i0]) @ nrm)))
    if abs((P[i3] - P[i0]) @ nrm) < tol:
        return None
    faces = {}
    edge = {}
    outside = {}
    nid = [0]

    def add(a, b, c):
        u, v = P[b] - P[a], P[c] - P[a]
        n = np.array([u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]])
        n /= math.sqrt(n @ n)
        f = nid[0]
        nid[0] += 1
        faces[f] = (a, b, c, n, float(n @ P[a]))
        for e in ((a, b), (b, c), (c, a)):
            edge[e] = f
        return f

    tet = [(i0, i1, i2), (i0, i2, i3), (i0, i3, i1), (i1, i3, i2)]
    if (P[i3] - P[i0]) @ nrm > 0:
        tet = [(a, c, b) for a, b, c in tet]
    new = [add(*t) for t in tet]

    def assign(pts, fids):
        if len(pts) == 0 or not fids:
            return
        N = np.array([faces[f][3] for f in fids])
        D = np.array([faces[f][4] for f in fids])
        dist = P[pts] @ N.T - D
        best = np.argmax(dist, axis=1)
        far = dist[np.arange(len(pts)), best] > tol
        for k, f in enumerate(fids):
            sel = pts[far & (best == k)]
            if len(sel):
                outside[f] = np.concatenate([outside[f], sel]) if f in outside else sel
    assign(np.setdiff1d(np.arange(len(P)), [i0, i1, i2, i3]), new)
    while outside:
        f = next(iter(outside))
        pts = outside.pop(f)
        a, b, c, n, d = faces[f]
        p = int(pts[np.argmax(P[pts] @ n - d)])
        vis, stack, horizon = {f}, [f], []
        while stack:
            g = stack.pop()
            ga, gb, gc = faces[g][:3]
            for e in ((ga, gb), (gb, gc), (gc, ga)):
                h = edge[(e[1], e[0])]
                if h in vis:
                    continue
                if faces[h][3] @ P[p] - faces[h][4] > tol:
                    vis.add(h)
                    stack.append(h)
                else:
                    horizon.append(e)
        orphan = [pts[pts != p]]
        for g in vis:
            if g in outside:
                orphan.append(outside.pop(g))
            ga, gb, gc = faces.pop(g)[:3]
            for e in ((ga, gb), (gb, gc), (gc, ga)):
                if edge.get(e) == g:
                    del edge[e]
        new = [add(e0, e1, p) for e0, e1 in horizon]
        # an orphan can lie above a face that survives as well as the deleted one (qhull's qh_findbestnew also searches
        # the horizon neighbours), so it is partitioned over all faces
        assign(np.concatenate(orphan), list(faces))
    T = np.array([f[:3] for f in faces.values()])
    used = np.unique(T)
    remap = np.full(len(P), -1)
    remap[used] = np.arange(len(used))
    return used, remap[T]


def hull_volume(h):
    if h is None:
        return 0.0
    V, T = h
    return float(np.einsum("ij,ij->i", V[T[:, 0]], np.cross(V[T[:, 1]], V[T[:, 2]])).sum() / 6.0)


# ---------------------------------------------------------------- voxels
def sample_triangles(V, F, step):
    """Points on every triangle (barycentric grid with spacing <= step, vertices and edges included)."""
    A, B, C = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    L = np.maximum(np.linalg.norm(B - A, axis=1), np.maximum(np.linalg.norm(C - A, axis=1), np.linalg.norm(C - B, axis=1)))
    ns = np.maximum(1, np.ceil(L / step).astype(int))
    out = []
    for n in np.unique(ns):
        sel = ns == n
        i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
        keep = i + j <= n
        u, v = (i[keep] / n)[None, :, None], (j[keep] / n)[None, :, None]
        a, b, c = A[sel][:, None], B[sel][:, None], C[sel][:, None]
        out.append((a + u * (b - a) + v * (c - a)).reshape(-1, 3))
    return np.vstack(out)


class Voxels:
    def __init__(self, V, F, h):
        self.h = h
        lo, hi = V.min(0), V.max(0)
        self.o = lo - 2 * h                                       # one empty layer round the mesh for the fill
        self.shape = tuple(np.ceil((hi - self.o) / h).astype(int) + 2)
        S = sample_triangles(V, F, h / 2)
        self.samples = S
        key = np.floor((S - S.min(0)) / (0.75 * h)).astype(np.int64)
        key = (key[:, 0] * (key[:, 1].max() + 1) + key[:, 1]) * (key[:, 2].max() + 1) + key[:, 2]
        self.thin = S[np.unique(key, return_index=True)[1]]    # one sample per 0.75 h cell: for the split costs
        ijk = np.clip(np.floor((S - self.o) / h).astype(int), 0, np.array(self.shape) - 1)
        self.sample_ijk = ijk
        surf = np.zeros(self.shape, bool)
        surf[ijk[:, 0], ijk[:, 1], ijk[:, 2]] = True
        out = np.zeros(self.shape, bool)
        out[0, :, :] = out[-1, :, :] = out[:, 0, :] = out[:, -1, :] = out[:, :, 0] = out[:, :, -1] = True
        out &= ~surf
        free = ~surf
        while True:                                               # flood fill (6-neighbour dilation inside free space)
            g = out.copy()
            g[1:] |= out[:-1]
            g[:-1] |= out[1:]
            g[:, 1:] |= out[:, :-1]
            g[:, :-1] |= out[:, 1:]
            g[:, :, 1:] |= out[:, :, :-1]
            g[:, :, :-1] |= out[:, :, 1:]
            g &= free
            if g.sum() == out.sum():
                break
            out = g
        self.surface = surf
        self.interior = ~out & ~surf
        self.weight = self.interior.astype(np.float64) + 0.5 * surf      # solid-volume estimate per voxel

    def box_index(self, lo, hi):
        """Voxel index ranges whose centres lie in [lo, hi)."""
        a = np.clip(np.ceil((np.asarray(lo) - self.o) / self.h - 0.5).astype(int), 0, self.shape)
        b = np.clip(np.ceil((np.asarray(hi) - self.o) / self.h - 0.5).astype(int), 0, self.shape)
        return a, b

    def solid_volume(self, lo, hi):
        a, b = self.box_index(lo, hi)
        return float(self.weight[a[0]:b[0], a[1]:b[1], a[2]:b[2]].sum()) * self.h ** 3

    def occupied(self, lo, hi):
        """Tight box (min, max) of the solid/surface voxels in [lo, hi), or None."""
        a, b = self.box_index(lo, hi)
        w = self.weight[a[0]:b[0], a[1]:b[1], a[2]:b[2]] > 0
        if not w.any():
            return None
        idx = [np.nonzero(w.any(axis=tuple(k for k in range(3) if k != ax)))[0] for ax in range(3)]
        mn = np.array([a[ax] + idx[ax][0] for ax in range(3)])
        mx = np.array([a[ax] + idx[ax][-1] + 1 for ax in range(3)])
        # one voxel of slack: a voxel whose centre is outside [lo, hi) can still hold surface inside it
        return np.maximum(self.o + (mn - 1) * self.h, lo), np.minimum(self.o + (mx + 1) * self.h, hi)


# ---------------------------------------------------------------- exact clipping
def clip_points(V, F, lo, hi, eps=1e-9):
    """Vertices of the triangles clipped to the box [lo, hi] (Sutherland-Hodgman against the 6 planes)."""
    A, B, C = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    tmin, tmax = np.minimum(np.minimum(A, B), C), np.maximum(np.maximum(A, B), C)
    touch = np.all(tmax >= lo - eps, axis=1) & np.all(tmin <= hi + eps, axis=1)
    inside = touch & np.all(tmin >= lo - eps, axis=1) & np.all(tmax <= hi + eps, axis=1)
    pts = [A[inside], B[inside], C[inside]]
    for t in np.nonzero(touch & ~inside)[0]:
        poly = [V[F[t, 0]], V[F[t, 1]], V[F[t, 2]]]
        for ax in range(3):
            for s, lim in ((1, lo[ax]), (-1, hi[ax])):
                if not poly:
                    break
                res = []
                for k in range(len(poly)):
                    p, q = poly[k], poly[(k + 1) % len(poly)]
                    dp, dq = s * (p[ax] - lim), s * (q[ax] - lim)
                    if dp >= -eps:
                        res.append(p)
                    if (dp >= -eps) != (dq >= -eps):
                        res.append(p + (q - p) * (dp / (dp - dq)))
                poly = res
        if poly:
            pts.append(np.array(poly))
    pts = [p for p in pts if len(p)]
    return np.vstack(pts) if pts else np.zeros((0, 3))


# ---------------------------------------------------------------- decomposition
class Part:
    def __init__(self, vox, lo, hi, S=None, max_pts=2000):
        self.lo, self.hi = np.asarray(lo, float), np.asarray(hi, float)
        S = vox.thin if S is None else S                      # a parent's samples: only those can be in this box
        m = np.all((S >= self.lo) & (S <= self.hi), axis=1)
        P = self.S = S[m]
        if len(P) > max_pts:
            P = P[np.random.default_rng(len(P)).choice(len(P), max_pts, replace=False)]
        self.n = len(P)
        self.hull = quickhull(P) if len(P) >= 4 else None
        self.hv = hull_volume(self.hull)
        self.sv = vox.solid_volume(self.lo, self.hi)
        self.conc = max(0.0, self.hv - self.sv)


def decompose(V, F, voxel=None, budget=12, tol=0.04, tol_abs=None, cands=8, max_verts=24, min_cut=2, max_parts=32,
              merge_tol=0.01):
    """Pieces [(points (k, 3) of the hull, part box)] covering the mesh. voxel: size in m (default: longest extent / 64,
    at least 0.05); tol: allowed concavity / hull volume per piece; tol_abs: absolute allowed concavity (m^3; default
    0.2 % of the whole hull); min_cut: minimum part thickness in voxels on each side of a cut; max_parts: split limit;
    then pieces are merged (merge()) while a merge adds <= merge_tol x the whole hull's volume or there are more than
    `budget`; max_verts: vertices per piece after simplify()."""
    V = np.asarray(V, np.float64)
    ext = V.max(0) - V.min(0)
    h = voxel or max(0.05, float(ext.max()) / 64)
    vox = Voxels(V, F, h)
    lo, hi = V.min(0) - 1e-6, V.max(0) + 1e-6
    whole = Part(vox, lo, hi)
    if tol_abs is None:
        tol_abs = 0.002 * max(whole.hv, 1e-6)
    parts = [whole]
    heap = [(-whole.conc, 0)]
    alive = {0: whole}
    nxt = 1
    done = []

    def ok(p):
        return p.conc <= max(tol * p.hv, tol_abs)
    while heap and len(alive) + len(done) < max_parts:
        _, k = heapq.heappop(heap)
        p = alive.pop(k)
        if ok(p):
            done.append(p)
            continue
        best = None
        for ax in range(3):
            n = int(round((p.hi[ax] - p.lo[ax]) / h))
            if n < 2 * min_cut:
                continue
            g0 = math.ceil((p.lo[ax] - vox.o[ax]) / h + min_cut)
            g1 = math.floor((p.hi[ax] - vox.o[ax]) / h - min_cut)
            if g1 < g0:
                continue
            grid = np.unique(np.linspace(g0, g1, min(cands, g1 - g0 + 1)).round().astype(int))
            for g in grid:
                x = vox.o[ax] + g * h
                h1, l2 = p.hi.copy(), p.lo.copy()
                h1[ax], l2[ax] = x, x
                a, b = Part(vox, p.lo, h1, p.S), Part(vox, l2, p.hi, p.S)
                cost = a.conc + b.conc
                if best is None or cost < best[0]:
                    best = (cost, a, b)
        if best is None or best[0] >= p.conc * 0.999:
            done.append(p)                                   # no cut helps (or the part is too thin to cut)
            continue
        for q in best[1:]:
            occ = vox.occupied(q.lo, q.hi)
            if occ is None or q.n == 0:
                continue
            q2 = Part(vox, *occ, q.S)                        # shrink the box to what it holds
            alive[nxt] = q2
            heapq.heappush(heap, (-q2.conc, nxt))
            nxt += 1
    done += list(alive.values())
    hulls = []
    for p in done:
        P = clip_points(V, F, p.lo, p.hi)
        if len(P) < 4:
            continue
        hp = quickhull(P)
        if hp is None:                                      # flat piece: give it a thickness of one voxel
            c = P.mean(0)
            _, _, vt = np.linalg.svd(P - c, full_matrices=False)
            n = vt[-1]
            P = np.vstack([P + n * h / 2, P - n * h / 2])
            hp = quickhull(P)
            if hp is None:
                continue
        hulls.append([hp[0], p.lo.copy(), p.hi.copy(), hull_volume(hp)])
    hulls = merge(hulls, h, merge_tol * whole.hv, budget)
    out = [(simplify(H, max_verts), (lo, hi)) for H, lo, hi, _ in hulls]
    return out, {"voxel": h, "whole_hull": whole.hv, "solid": vox.weight.sum() * h ** 3}


def merge(hulls, h, tol, budget):
    """Greedy: join the two touching pieces whose joint hull adds the least volume, while that is <= tol (m^3) or there
    are more than `budget` pieces. hulls = [[points, box lo, box hi, volume]]."""
    def touch(a, b):
        return np.all(a[1] <= b[2] + h) and np.all(b[1] <= a[2] + h)

    def joined(a, b):
        hp = quickhull(np.vstack([a[0], b[0]]))
        v = hull_volume(hp)
        return v - a[3] - b[3], [hp[0], np.minimum(a[1], b[1]), np.maximum(a[2], b[2]), v]
    cache = {}
    while len(hulls) > 1:
        best = None
        for i in range(len(hulls)):
            for j in range(i + 1, len(hulls)):
                if not touch(hulls[i], hulls[j]):
                    continue
                key = (id(hulls[i]), id(hulls[j]))
                if key not in cache:
                    cache[key] = joined(hulls[i], hulls[j])
                if best is None or cache[key][0] < best[0]:
                    best = (cache[key][0], i, j)
        if best is None or (best[0] > tol and len(hulls) <= budget):
            break
        _, i, j = best
        new = cache[(id(hulls[i]), id(hulls[j]))][1]
        hulls = [x for k, x in enumerate(hulls) if k not in (i, j)] + [new]
    return hulls


def fib_dirs(n):
    i = np.arange(n) + 0.5
    phi = np.arccos(1 - 2 * i / n)
    th = math.pi * (1 + 5 ** 0.5) * i
    return np.stack([np.cos(th) * np.sin(phi), np.sin(th) * np.sin(phi), np.cos(phi)], 1)


def halfspace_vertices(N, d, eps=1e-7):
    """Vertices of the bounded polytope {x: N x <= d} (all plane triples, kept if feasible), deduplicated."""
    k = len(N)
    I = np.array([(a, b, c) for a in range(k) for b in range(a + 1, k) for c in range(b + 1, k)])
    A = N[I]
    det = np.linalg.det(A)
    ok = np.abs(det) > 1e-9
    X = np.linalg.solve(A[ok], d[I[ok]][..., None])[..., 0]
    feas = np.all(X @ N.T - d <= eps * max(1.0, float(np.abs(d).max())), axis=1)
    return np.unique(np.round(X[feas], 6), axis=0)


def face_planes(H):
    """Distinct outward planes (normal, d, area) of the hull of H, coplanar triangles merged."""
    return hull_planes(H)


def simplify(H, max_verts, rel=0.002):
    """Hull vertices -> an OUTER approximation with at most max_verts vertices: start from the bounding box and greedily
    add the hull face plane that cuts the most volume away, while the result stays within max_verts (stops early once
    the excess over the true hull is < rel of its volume). Never smaller than the hull, so no surface is lost."""
    if len(H) <= max_verts:
        return H
    true_v = hull_volume(quickhull(H))
    lo, hi = H.min(0), H.max(0)
    N = [np.eye(3)[k] * s for k in range(3) for s in (1, -1)]
    D = [hi[k] if s > 0 else -lo[k] for k in range(3) for s in (1, -1)]
    cand = [(n, dd) for n, dd, _ in face_planes(H) if np.max(np.abs(n)) < 1 - 1e-6]
    cur = halfspace_vertices(np.array(N), np.array(D))
    cur_v = hull_volume(quickhull(cur))
    while cand and cur_v - true_v > rel * true_v:
        best = None
        for i, (n, dd) in enumerate(cand):
            if np.max(cur @ n) <= dd + 1e-6:                  # this plane cuts nothing any more
                continue
            X = halfspace_vertices(np.array(N + [n]), np.array(D + [dd]))
            if len(X) > max_verts or len(X) < 4:
                continue
            v = hull_volume(quickhull(X))
            if best is None or v < best[0]:
                best = (v, i, X)
        if best is None:
            break
        cur_v, i, cur = best
        N.append(cand[i][0])
        D.append(cand[i][1])
        cand.pop(i)
    return cur


# ---------------------------------------------------------------- polytope fields (pfxc.build_polytope input)
def polytope_fields(P, radius=0.01, user=0, ang=1e-5):
    """hknpConvexPolytopeShape fields from a convex point set. Faces come from the general-position hull's triangulation
    (closed and consistent by construction): adjacent triangles whose normals agree within `ang` are flood-merged into one
    polygon (its boundary loop, counter-clockwise seen from outside), the plane = area-weighted normal with d = max over
    the hull vertices; vertices on fewer than three faces (collinear on an edge) are dropped from every loop. Same
    encoding as pfxc.polytope_from_points (flags 0x143, padded vertices/planes, minHalfAngle per face)."""
    V0, T, N, A = _hull(P)
    eface = {}
    for t, (a_, b_, c_) in enumerate(T):
        for e in ((a_, b_), (b_, c_), (c_, a_)):
            eface[e] = t
    group = -np.ones(len(T), int)
    groups = []
    for t in range(len(T)):
        if group[t] >= 0:
            continue
        group[t] = len(groups)
        g, stack = [t], [t]
        while stack:
            u = stack.pop()
            a_, b_, c_ = T[u]
            for e in ((a_, b_), (b_, c_), (c_, a_)):
                w = eface[(e[1], e[0])]
                if group[w] < 0 and N[w] @ N[t] > 1 - ang:
                    group[w] = group[t]
                    g.append(w)
                    stack.append(w)
        groups.append(g)
    loops, normals = [], []
    for g in groups:
        gs = set(g)
        nxt = {}
        for u in g:
            a_, b_, c_ = T[u]
            for e in ((a_, b_), (b_, c_), (c_, a_)):
                if eface[(e[1], e[0])] not in gs:
                    nxt[e[0]] = e[1]
        start = next(iter(nxt))
        loop, cur = [start], nxt[start]
        while cur != start:
            loop.append(cur)
            cur = nxt[cur]
        assert len(loop) == len(nxt), "face region is not a disc"
        n = (N[g] * A[g][:, None]).sum(0)
        loops.append(loop)
        normals.append(n / np.linalg.norm(n))
    count = {}
    for loop in loops:
        for v in loop:
            count[v] = count.get(v, 0) + 1
    loops = [[v for v in loop if count[v] >= 3] for loop in loops]
    used = sorted({v for loop in loops for v in loop})
    assert len(used) <= 255, f"{len(used)} vertices (u8 indices): simplify first"
    remap = {o: i for i, o in enumerate(used)}
    verts = V0[used]
    faces, indices, planes = [], [], bytearray()
    for loop, n in zip(loops, normals):
        d = float((verts @ n).max())
        faces.append([len(indices), len(loop), 0])
        indices += [remap[v] for v in loop]
        planes += struct.pack("<4f", *n, -d)
    owner = {}
    for k, (fi, cnt, _) in enumerate(faces):
        loop = indices[fi:fi + cnt]
        for a, b in zip(loop, loop[1:] + loop[:1]):
            owner[(a, b)] = k
    for k, (fi, cnt, _) in enumerate(faces):
        loop = indices[fi:fi + cnt]
        nb = [owner[(b, a)] for a, b in zip(loop, loop[1:] + loop[:1]) if (b, a) in owner]
        a = min((math.acos(max(-1.0, min(1.0, float(normals[k] @ normals[j])))) for j in nb), default=math.pi / 2)
        faces[k][2] = max(0, min(255, int(a / 2 / (math.pi / 2) * 255)))
    nv = len(verts)
    vpad = np.vstack([verts, np.repeat(verts[-1:], -nv % 4, axis=0)])
    v4 = np.hstack([vpad, np.zeros((len(vpad), 1))]).astype("<f4")
    planes += (b"\xff" * 8 + bytes(8)) * (-len(faces) % 4)
    return {"flags": 0x143, "nkb": 0, "dispatch": 1, "radius": radius, "user": user, "verts": v4,
            "planes_raw": bytes(planes), "faces": [tuple(f) for f in faces], "indices": indices}


# ---------------------------------------------------------------- checks
def planes_of(P):
    """Outward face planes (normals (k, 3), d (k,)) of the hull of P."""
    pl = hull_planes(P)
    return np.array([q[0] for q in pl]), np.array([q[1] for q in pl])


def inside_any(X, pieces, margin=0.0):
    """Mask of points inside at least one piece (pieces = [planes_of(...)]), with an outward margin in m."""
    m = np.zeros(len(X), bool)
    for n, d in pieces:
        m |= np.all(X @ n.T - d <= margin, axis=1)
    return m


def fit(V, F, pieces, vox_h=None, n_test=200000, seed=0):
    """How well the pieces match the mesh: coverage = share of surface samples inside some piece (within 2 cm);
    overfill = share of the pieces' volume (Monte Carlo) in voxels the solid does not occupy (empty space blocked)."""
    V = np.asarray(V, np.float64)
    h = vox_h or max(0.05, float((V.max(0) - V.min(0)).max()) / 64)
    vox = Voxels(V, F, h)
    pl = [planes_of(P) for P, _ in pieces]
    S = vox.samples[np.random.default_rng(seed).choice(len(vox.samples), min(50000, len(vox.samples)), replace=False)]
    cov = float(inside_any(S, pl, 0.02).mean())
    lo, hi = V.min(0) - h, V.max(0) + h
    X = np.random.default_rng(seed + 1).uniform(lo, hi, (n_test, 3))
    inp = inside_any(X, pl)
    ijk = np.clip(np.floor((X - vox.o) / h).astype(int), 0, np.array(vox.shape) - 1)
    solid = (vox.weight > 0)[ijk[:, 0], ijk[:, 1], ijk[:, 2]]
    over = float((inp & ~solid).sum() / max(1, inp.sum()))
    return {"coverage": cov, "overfill": over, "pieces": len(pieces)}


# ---------------------------------------------------------------- preview
def draw(V, F, pieces, path, size=520):
    """Three orthographic views (front -Z, side +X, top) of the mesh (grey) and the piece hull edges (colours)."""
    from PIL import Image, ImageDraw
    views = [((0, 1), "front (x, y)"), ((2, 1), "side (z, y)"), ((0, 2), "top (x, z)")]
    lo, hi = V.min(0), V.max(0)
    img = Image.new("RGB", (size * 3, size), (255, 255, 255))
    dr = ImageDraw.Draw(img)
    cols = [(31, 119, 180), (255, 127, 14), (44, 160, 44), (214, 39, 40), (148, 103, 189), (140, 86, 75), (227, 119, 194),
            (23, 190, 207), (188, 189, 34)]
    for vi, ((a, b), name) in enumerate(views):
        s = (size - 40) / max(hi[a] - lo[a], hi[b] - lo[b])
        tx = lambda p: (vi * size + 20 + (p[a] - lo[a]) * s, size - 20 - (p[b] - lo[b]) * s)
        for t in F[:: max(1, len(F) // 6000)]:
            P = [tx(V[i]) for i in t]
            dr.polygon(P, outline=(200, 200, 200))
        for k, (P, _) in enumerate(pieces):
            H = quickhull(P)
            if H is None:
                continue
            Hv, T = H
            for t in T:
                for e in ((0, 1), (1, 2), (2, 0)):
                    dr.line([tx(Hv[t[e[0]]]), tx(Hv[t[e[1]]])], fill=cols[k % len(cols)], width=1)
        dr.text((vi * size + 6, 4), name, fill=(0, 0, 0))
    img.save(path)


def main(argv):
    if not argv or argv[0] != "show":
        sys.exit(__doc__)
    from asset_closure import Store
    st = Store(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "assets.db"))
    lod = argv[1]
    opt = {"voxel": None, "parts": 12, "tol": 0.04, "png": None}
    i = 2
    while i < len(argv):
        k = argv[i].lstrip("-")
        opt[k] = argv[i + 1]
        i += 2
    V, F = mesh_triangles(st, lod)
    import time
    t0 = time.time()
    pieces, info = decompose(V, F, float(opt["voxel"]) if opt["voxel"] else None, int(opt["parts"]), float(opt["tol"]))
    t1 = time.time()
    print(f"{lod.rsplit('/', 1)[1]}: {len(V)} verts, {len(F)} tris, extent {np.round(V.max(0) - V.min(0), 2)}; voxel "
          f"{info['voxel']:.3f} m; {len(pieces)} pieces in {t1 - t0:.1f} s")
    tot = 0.0
    for k, (P, (lo, hi)) in enumerate(pieces):
        v = hull_volume(quickhull(P))
        tot += v
        print(f"  {k:2d}: {len(P):3d} verts, volume {v:8.2f} m3, box {np.round(lo, 2)} .. {np.round(hi, 2)}")
    single = info["whole_hull"]
    print(f"pieces' volume {tot:.1f} m3 (single hull {single:.1f}, solid estimate {info['solid']:.1f})")
    print("fit:", {k: round(v, 4) if isinstance(v, float) else v for k, v in fit(V, F, pieces).items()})
    print("single hull fit:", {k: round(v, 4) if isinstance(v, float) else v
                               for k, v in fit(V, F, [(V, (V.min(0), V.max(0)))]).items()})
    if opt["png"]:
        draw(V, F, pieces, opt["png"])
        print("wrote", opt["png"])


if __name__ == "__main__":
    main(sys.argv[1:])
