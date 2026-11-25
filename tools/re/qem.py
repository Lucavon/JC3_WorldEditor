"""Quadric error metric mesh simplifier (Garland & Heckbert 1997), numpy + heapq only. Used by the landmark generator
(landmark.py) when a location's coarsest LODs still exceed the triangle budget.

  simplify(V, F, target, groups=None, face_weight=None) -> (V2, F2, kept)   kept[i] = index into F of the face that survived as F2[i]
                                                          (face attributes such as colour / visibility bit follow it)
  weld(V, F, groups=None, eps=1e-3) -> (V2, F2)           merge coincident vertices (only within one group)

Rules: vertices of different groups are never welded, so parts with different visibility bits stay separate meshes and a
collapse can never join them (collapses only follow existing edges). Boundary edges get a perpendicular penalty plane so
open borders and silhouettes keep their shape; a collapse that flips a remaining face's normal (or makes it a sliver)
is rejected. Self-test: python tools/re/qem.py selftest
"""
import heapq
import sys

import numpy as np


def weld(V, F, groups=None, eps=1e-3):
    """Merge vertices with the same quantised position (and the same group id, if given)."""
    V, F = np.asarray(V, np.float64), np.asarray(F, np.int64)
    key = np.round(V / eps).astype(np.int64)
    if groups is not None:
        g = np.zeros(len(V), np.int64)
        g[F.reshape(-1)] = np.repeat(np.asarray(groups, np.int64), 3)       # group of a vertex = group of its faces
        key = np.concatenate([key, g[:, None]], 1)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    return V[first], inv[F]


def _face_planes(V, F):
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    a = np.linalg.norm(n, axis=1)
    ok = a > 1e-12
    n[ok] /= a[ok, None]
    d = -(n * V[F[:, 0]]).sum(1)
    return n, d, a * 0.5, ok


def _quadric(n, d, w):
    """(k, 4, 4) quadrics w * p p^T for planes p = (n, d)."""
    p = np.concatenate([n, d[:, None]], 1)
    return w[:, None, None] * p[:, :, None] * p[:, None, :]


def simplify(V, F, target, groups=None, boundary_weight=8.0, max_cost=None, face_weight=None):
    """face_weight: optional (len F) multiplier of a face's quadric (and of its boundary planes): parts that matter more
    than their area says (a mast's thin frame) collapse later."""
    V, F = np.asarray(V, np.float64), np.asarray(F, np.int64)
    nf0 = len(F)
    if nf0 <= target:
        return V.copy(), F.copy(), np.arange(nf0)
    n, d, area, ok = _face_planes(V, F)
    Q = np.zeros((len(V), 4, 4))
    fw = np.ones(nf0) if face_weight is None else np.asarray(face_weight, np.float64)
    fq = _quadric(n, d, (np.where(ok, area, 0.0) + 1e-9) * fw)
    for k in range(3):
        np.add.at(Q, F[:, k], fq)
    # boundary edges: plane through the edge, perpendicular to its face
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    ef = np.tile(np.arange(nf0), 3)
    es = np.sort(e, 1)
    _, inv, cnt = np.unique(es, axis=0, return_inverse=True, return_counts=True)
    bnd = cnt[inv.reshape(-1)] == 1
    if bnd.any():
        a, b, f = e[bnd, 0], e[bnd, 1], ef[bnd]
        t = V[b] - V[a]
        L = np.linalg.norm(t, axis=1) + 1e-12
        pn = np.cross(t / L[:, None], n[f])
        pl = np.linalg.norm(pn, axis=1) + 1e-12
        pn /= pl[:, None]
        pd = -(pn * V[a]).sum(1)
        bq = _quadric(pn, pd, boundary_weight * L * L * fw[f])
        np.add.at(Q, a, bq)
        np.add.at(Q, b, bq)

    # inner loop in plain Python floats (numpy calls on 3-vectors cost more than the arithmetic)
    pos = V.tolist()
    Qs = Q[:, [0, 0, 0, 0, 1, 1, 1, 2, 2, 3], [0, 1, 2, 3, 1, 2, 3, 2, 3, 3]].tolist()   # a b c d e f g h i j (symmetric)
    faces = [list(f) for f in F.tolist()]
    alive = [True] * nf0
    vf = [set() for _ in range(len(V))]
    for i, f in enumerate(faces):
        for v in f:
            vf[v].add(i)
    stamp = [0] * len(V)
    live = nf0

    def qerr(q, x, y, z):
        a, b, c, d, e, f, g, h, i, j = q
        return (a * x * x + 2 * b * x * y + 2 * c * x * z + 2 * d * x + e * y * y + 2 * f * y * z + 2 * g * y
                + h * z * z + 2 * i * z + j)

    def cost(u, v):
        q = [p + r for p, r in zip(Qs[u], Qs[v])]
        a, b, c, d, e, f, g, h, i, j = q
        pu, pv = pos[u], pos[v]
        cands = [pu, pv, [(pu[0] + pv[0]) / 2, (pu[1] + pv[1]) / 2, (pu[2] + pv[2]) / 2]]
        # optimum: [[a b c][b e f][c f h]] x = -(d g i), Cramer's rule
        det = a * (e * h - f * f) - b * (b * h - f * c) + c * (b * f - e * c)
        if abs(det) > 1e-10:
            x = (-d * (e * h - f * f) + b * (g * h - f * i) - c * (g * f - e * i)) / det
            y = (-a * (g * h - i * f) + d * (b * h - f * c) - c * (b * i - g * c)) / det
            z = (-a * (e * i - g * f) + b * (b * i - g * c) - d * (b * f - e * c)) / det
            m = cands[2]
            L2 = (pu[0] - pv[0]) ** 2 + (pu[1] - pv[1]) ** 2 + (pu[2] - pv[2]) ** 2
            # keep the optimum near the edge (far-away optima come from nearly flat quadrics)
            if (x - m[0]) ** 2 + (y - m[1]) ** 2 + (z - m[2]) ** 2 <= 4 * L2 + 1e-12:
                cands.insert(0, [x, y, z])
        best = min(cands, key=lambda c: qerr(q, *c))
        return max(qerr(q, *best), 0.0), best

    heap = []
    seen = set()
    for f in faces:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            k = (a, b) if a < b else (b, a)
            if k in seen:
                continue
            seen.add(k)
            c, x = cost(*k)
            heap.append((c, k[0], k[1], 0, 0, x))
    heapq.heapify(heap)

    def cross(p, q, r):
        ux, uy, uz = q[0] - p[0], q[1] - p[1], q[2] - p[2]
        vx, vy, vz = r[0] - p[0], r[1] - p[1], r[2] - p[2]
        return uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx

    def flips(v, other, x):
        """Would moving v to x (and merging other into it) flip or degenerate a surviving face round v?"""
        for fi in vf[v]:
            f = faces[fi]
            if other in f:
                continue                        # this face collapses
            P = [pos[w] for w in f]
            o = cross(*P)
            P = [x if w == v else P[k] for k, w in enumerate(f)]
            n = cross(*P)
            lo = (o[0] * o[0] + o[1] * o[1] + o[2] * o[2]) ** 0.5
            ln = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]) ** 0.5
            if lo < 1e-12:
                continue
            if ln < 1e-3 * lo or o[0] * n[0] + o[1] * n[1] + o[2] * n[2] < 0.3 * lo * ln:
                return True
        return False

    while live > target and heap:
        c, u, v, su, sv, x = heapq.heappop(heap)
        if max_cost is not None and c > max_cost:
            break
        if su != stamp[u] or sv != stamp[v] or not vf[u] or not vf[v]:
            continue
        if flips(u, v, x) or flips(v, u, x):
            continue
        # collapse v into u at x
        stamp[u] += 1
        stamp[v] += 1
        pos[u] = x
        Qs[u] = [p + r for p, r in zip(Qs[u], Qs[v])]
        for fi in list(vf[v]):
            f = faces[fi]
            if u in f:
                alive[fi] = False
                live -= 1
                for w in f:
                    vf[w].discard(fi)
            else:
                f[f.index(v)] = u
                vf[u].add(fi)
        vf[v] = set()
        nb = {w for fi in vf[u] for w in faces[fi] if w != u}
        for w in nb:
            cc, xx = cost(u, w)
            a, b = (u, w) if u < w else (w, u)
            heapq.heappush(heap, (cc, a, b, stamp[a], stamp[b], xx))
    kept = np.array([i for i in range(nf0) if alive[i]], np.int64)
    F2 = np.array([faces[i] for i in kept], np.int64).reshape(-1, 3)
    used, F2 = np.unique(F2, return_inverse=True)
    V2 = np.array([pos[i] for i in used], np.float64).reshape(-1, 3)
    return V2, F2.reshape(-1, 3), kept


def selftest():
    import time
    # a subdivided sphere: 20k faces -> 1k, check the shape stays round and nothing flips
    t = np.linspace(0, np.pi, 71)
    p = np.linspace(0, 2 * np.pi, 141)[:-1]
    T, P = np.meshgrid(t[1:-1], p, indexing="ij")
    V = np.stack([np.sin(T) * np.cos(P), np.cos(T), np.sin(T) * np.sin(P)], -1).reshape(-1, 3)
    V = np.vstack([V, [[0, 1, 0], [0, -1, 0]]])
    rows, cols = T.shape
    idx = lambda r, c: r * cols + c % cols
    F = []
    for r in range(rows - 1):
        for c in range(cols):
            F += [(idx(r, c), idx(r + 1, c), idx(r + 1, c + 1)), (idx(r, c), idx(r + 1, c + 1), idx(r, c + 1))]
    top, bot = len(V) - 2, len(V) - 1
    for c in range(cols):
        F += [(top, idx(0, c), idx(0, c + 1))[::-1], (bot, idx(rows - 1, c + 1), idx(rows - 1, c))[::-1]]
    F = np.array(F)
    t0 = time.time()
    V2, F2, kept = simplify(V, F, 1000)
    r = np.linalg.norm(V2, axis=1)
    n0 = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    out0 = np.sign((n0 * V[F].mean(1)).sum(1))
    n2 = np.cross(V2[F2[:, 1]] - V2[F2[:, 0]], V2[F2[:, 2]] - V2[F2[:, 0]])
    out2 = np.sign((n2 * V2[F2].mean(1)).sum(1))
    print("sphere %d -> %d faces in %.1fs, radius %.3f..%.3f, orientation kept %s" % (
        len(F), len(F2), time.time() - t0, r.min(), r.max(), (out2 == np.median(out0)).mean()))
    # two boxes with different groups must not merge
    box = np.array([[x, y, z] for x in (0, 1) for y in (0, 1) for z in (0, 1)], float)
    bf = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6], [0, 2, 6],
                   [0, 6, 4], [1, 5, 7], [1, 7, 3]])
    V = np.vstack([box, box + [1, 0, 0]])
    F = np.vstack([bf, bf + 8])
    Vw, Fw = weld(V, F, groups=np.repeat([1, 2], 12))
    assert len(Vw) == 16, len(Vw)
    Vw, Fw = weld(V, F)
    assert len(Vw) == 12, len(Vw)
    print("weld ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["selftest"]:
        selftest()
