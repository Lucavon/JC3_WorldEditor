"""S3D-ENG test meshes for the live patch swap (`s3d swap FILE`, mod/src/features/sculpt3d_live.h; docs/research/S3_sculpt3d_engine.md).

    python -E -P tools/re/s3d_mesh.py info FILE                         # patches, counts, bounds of an S3M1 file
    python -E -P tools/re/s3d_mesh.py profile FILE [--step 8]           # the top surface on the 8 m grid (rows of heights, to pick a hill)
    python -E -P tools/re/s3d_mesh.py tunnel IN OUT --x0 X --x1 X --z Z [--floor Y] [--height 10] [--trench 3] [--step 8]
                                          [--rock X Y Z SIZE] [--origin -16384]
        IN = `s3d read 9 PX PZ FILE` of the loaded patch. OUT = the patch rebuilt as a grid of the top surface with a bore through the
        hill along X from x0 to x1 at row z (16 m wide, --height tall, floor --floor or 0.5 m under the lowest trench node), an open
        trench of --trench cells at each mouth, portal walls, and optionally a floating closed box (a disconnected piece).
    python -E -P tools/re/s3d_mesh.py check FILE [--dll PATH]           # run jc3_patchmesh.dll on it offline (the DLL's own conversion)

S3M1 = "S3M1", u32 count, per patch: i32 lod, px, pz; u32 nverts, nquads, ntris, flags (1 normals, 2 materials); f32 pos[3n]; [f32 nrm[3n]];
[u32 mat[n]]; u32 quads[4q]; u32 tris[3t] (sculpt3d_live_math.h ParseS3m). Faces are outward by the right-hand rule: cross(b - a, c - a).
"""
import argparse
import ctypes
import os
import struct
import sys

import numpy as np


def read_s3m(path):
    b = open(path, "rb").read()
    assert b[:4] == b"S3M1", "not an S3M1 file"
    (count,) = struct.unpack_from("<I", b, 4)
    at = 8
    out = []
    for _ in range(count):
        lod, px, pz, nv, nq, nt, fl = struct.unpack_from("<iiiIIII", b, at)
        at += 28
        pos = np.frombuffer(b, np.float32, 3 * nv, at).reshape(-1, 3).copy()
        at += 12 * nv
        nrm = mat = None
        if fl & 1:
            nrm = np.frombuffer(b, np.float32, 3 * nv, at).reshape(-1, 3).copy()
            at += 12 * nv
        if fl & 2:
            mat = np.frombuffer(b, np.uint32, nv, at).copy()
            at += 4 * nv
        quads = np.frombuffer(b, np.uint32, 4 * nq, at).reshape(-1, 4).copy()
        at += 16 * nq
        tris = np.frombuffer(b, np.uint32, 3 * nt, at).reshape(-1, 3).copy()
        at += 12 * nt
        out.append(dict(lod=lod, px=px, pz=pz, pos=pos, nrm=nrm, mat=mat, quads=quads, tris=tris))
    assert at == len(b), "trailing bytes"
    return out


def write_s3m(path, recs):
    parts = [b"S3M1", struct.pack("<I", len(recs))]
    for r in recs:
        pos = np.asarray(r["pos"], np.float32).reshape(-1, 3)
        quads = np.asarray(r.get("quads", np.zeros((0, 4))), np.uint32).reshape(-1, 4)
        tris = np.asarray(r.get("tris", np.zeros((0, 3))), np.uint32).reshape(-1, 3)
        nrm, mat = r.get("nrm"), r.get("mat")
        fl = (1 if nrm is not None else 0) | (2 if mat is not None else 0)
        parts.append(struct.pack("<iiiIIII", r["lod"], r["px"], r["pz"], len(pos), len(quads), len(tris), fl))
        parts.append(pos.tobytes())
        if nrm is not None:
            parts.append(np.asarray(nrm, np.float32).tobytes())
        if mat is not None:
            parts.append(np.asarray(mat, np.uint32).tobytes())
        parts.append(quads.tobytes())
        parts.append(tris.tobytes())
    with open(path, "wb") as f:
        f.write(b"".join(parts))


def top_surface(r, xs, zs):
    """Highest up-facing surface of the mesh's triangles at the grid nodes (NaN where none)."""
    p = r["pos"].astype(np.float64)
    t = r["tris"] if len(r["tris"]) else np.zeros((0, 3), np.uint32)
    if len(r["quads"]):
        q = r["quads"]
        t = np.concatenate([t, q[:, [0, 1, 2]], q[:, [0, 2, 3]]])
    H = np.full((len(zs), len(xs)), np.nan)
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    n = np.cross(b - a, c - a)
    up = n[:, 1] > 1e-9
    x0, dx, z0 = xs[0], xs[1] - xs[0], zs[0]
    for k in np.nonzero(up)[0]:
        A, B, C = a[k], b[k], c[k]
        lo = np.minimum(np.minimum(A, B), C)
        hi = np.maximum(np.maximum(A, B), C)
        i0, i1 = int(np.ceil((lo[0] - x0) / dx - 1e-9)), int(np.floor((hi[0] - x0) / dx + 1e-9))
        j0, j1 = int(np.ceil((lo[2] - z0) / dx - 1e-9)), int(np.floor((hi[2] - z0) / dx + 1e-9))
        i0, j0 = max(i0, 0), max(j0, 0)
        i1, j1 = min(i1, len(xs) - 1), min(j1, len(zs) - 1)
        if i1 < i0 or j1 < j0:
            continue
        X, Z = np.meshgrid(xs[i0:i1 + 1], zs[j0:j1 + 1])
        d = (B[0] - A[0]) * (C[2] - A[2]) - (C[0] - A[0]) * (B[2] - A[2])
        if abs(d) < 1e-12:
            continue
        w1 = ((X - A[0]) * (C[2] - A[2]) - (C[0] - A[0]) * (Z - A[2])) / d
        w2 = ((B[0] - A[0]) * (Z - A[2]) - (X - A[0]) * (B[2] - A[2])) / d
        w0 = 1 - w1 - w2
        inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
        y = w0 * A[1] + w1 * B[1] + w2 * C[1]
        sub = H[j0:j1 + 1, i0:i1 + 1]
        upd = inside & (np.isnan(sub) | (y > sub))
        sub[upd] = y[upd]
    return H


def grid_of(r, step, origin):
    size = 512.0 * (1 << (r["lod"] - 9))
    ox, oz = origin + r["px"] * size, origin + r["pz"] * size
    n = int(round(size / step))
    xs = ox + step * np.arange(n + 1)
    zs = oz + step * np.arange(n + 1)
    H = top_surface(r, xs, zs)
    if np.isnan(H).any():  # fill gaps (rim nodes outside every triangle) from neighbours
        for _ in range(4):
            m = np.isnan(H)
            if not m.any():
                break
            Hp = np.pad(H, 1, constant_values=np.nan)
            nb = np.stack([Hp[:-2, 1:-1], Hp[2:, 1:-1], Hp[1:-1, :-2], Hp[1:-1, 2:]])
            H[m] = np.nanmean(nb, 0)[m]
        H[np.isnan(H)] = np.nanmean(H)
    return xs, zs, H


class Mesh:
    def __init__(self):
        self.pos, self.key, self.quads, self.tris = [], {}, [], []

    def v(self, key, p):
        if key not in self.key:
            self.key[key] = len(self.pos)
            self.pos.append(p)
        return self.key[key]

    def _n(self, ids):
        P = [np.array(self.pos[i]) for i in ids]
        n = np.zeros(3)
        for k in range(1, len(P) - 1):
            n += np.cross(P[k] - P[0], P[k + 1] - P[0])
        return n

    def quad(self, ids, want):
        if np.dot(self._n(ids), want) < 0:
            ids = ids[::-1]
        self.quads.append(ids)

    def tri(self, ids, want):
        if np.dot(self._n(ids), want) < 0:
            ids = ids[::-1]
        self.tris.append(ids)


def tunnel(a):
    r = read_s3m(a.inp)[0]
    step = a.step
    xs, zs, H = grid_of(r, step, a.origin)
    n = len(xs) - 1
    i0 = int(round((a.x0 - xs[0]) / step))
    i1 = int(round((a.x1 - xs[0]) / step))
    j0 = int(round((a.z - zs[0]) / step)) - 1  # strip = rows j0 .. j0 + 2 (16 m), centred on z
    ia, ib = i0 - a.trench, i1 + a.trench
    assert 1 <= ia < i0 < i1 < ib <= n - 1 and 1 <= j0 and j0 + 2 <= n - 1, "tunnel / trench outside the patch"
    strip = [j0, j0 + 1, j0 + 2]
    trench_i = list(range(ia, i0 + 1)) + list(range(i1, ib + 1))
    yf = a.floor if a.floor is not None else min(H[j, i] for i in trench_i for j in strip) - 0.5
    yc = yf + a.height
    hill = min(H[j, i] for i in range(i0, i1 + 1) for j in strip)
    print(f"floor {yf:.2f}  ceiling {yc:.2f}  lowest hill node over the bore {hill:.2f} (rock {hill - yc:.2f} m)")
    assert hill - yc >= 3.0, "not enough rock over the bore (>= 3 m): pick another x0 / x1 / z or a lower --height"
    m = Mesh()
    G = lambda i, j: m.v(("g", i, j), (xs[i], H[j, i], zs[j]))
    F = lambda i, j: m.v(("f", i, j), (xs[i], yf, zs[j]))
    C = lambda i, j: m.v(("c", i, j), (xs[i], yc, zs[j]))
    UP, DN = (0, 1, 0), (0, -1, 0)
    open_cell = lambda i, j: j in (j0, j0 + 1) and (ia <= i < i0 or i1 <= i < ib)
    for j in range(n):
        for i in range(n):
            if not open_cell(i, j):
                m.quad([G(i, j), G(i, j + 1), G(i + 1, j + 1), G(i + 1, j)], UP)
    for j in (j0, j0 + 1):
        for i in range(ia, ib):
            m.quad([F(i, j), F(i, j + 1), F(i + 1, j + 1), F(i + 1, j)], UP)  # trench floor + bore floor
        for i in range(i0, i1):
            m.quad([C(i, j), C(i, j + 1), C(i + 1, j + 1), C(i + 1, j)], DN)  # bore ceiling
    for jr, into in ((j0, (0, 0, 1)), (j0 + 2, (0, 0, -1))):
        for i in list(range(ia, i0)) + list(range(i1, ib)):
            if i == i0 - 1:  # last trench wall before the portal: its x(i0) edge carries the ceiling vertex
                m.tri([F(i, jr), F(i + 1, jr), C(i + 1, jr)], into)
                m.tri([F(i, jr), C(i + 1, jr), G(i + 1, jr)], into)
                m.tri([F(i, jr), G(i + 1, jr), G(i, jr)], into)
            elif i == i1:
                m.tri([F(i, jr), F(i + 1, jr), C(i, jr)], into)
                m.tri([C(i, jr), F(i + 1, jr), G(i + 1, jr)], into)
                m.tri([C(i, jr), G(i + 1, jr), G(i, jr)], into)
            else:
                m.quad([F(i, jr), F(i + 1, jr), G(i + 1, jr), G(i, jr)], into)
        for i in range(i0, i1):
            m.quad([F(i, jr), F(i + 1, jr), C(i + 1, jr), C(i, jr)], into)  # bore walls
    for j in (j0, j0 + 1):
        m.quad([G(ia, j), G(ia, j + 1), F(ia, j + 1), F(ia, j)], (1, 0, 0))   # trench end walls
        m.quad([G(ib, j), G(ib, j + 1), F(ib, j + 1), F(ib, j)], (-1, 0, 0))
        m.quad([C(i0, j), C(i0, j + 1), G(i0, j + 1), G(i0, j)], (-1, 0, 0))  # portal walls
        m.quad([C(i1, j), C(i1, j + 1), G(i1, j + 1), G(i1, j)], (1, 0, 0))
    if a.rock:
        x, y, z, s = a.rock
        h = s / 2
        cs = [(x + dx * h, y + dy * h, z + dz * h) for dx in (-1, 1) for dy in (-1, 1) for dz in (-1, 1)]
        R = [m.v(("r", k), cs[k]) for k in range(8)]
        idx = lambda dx, dy, dz: R[(dx > 0) * 4 + (dy > 0) * 2 + (dz > 0)]
        for ax in range(3):
            for sgn in (-1, 1):
                want = [0, 0, 0]
                want[ax] = sgn
                face = []
                for u, v in ((-1, -1), (-1, 1), (1, 1), (1, -1)):
                    c = [0, 0, 0]
                    c[ax] = sgn
                    o = [k for k in range(3) if k != ax]
                    c[o[0]], c[o[1]] = u, v
                    face.append(idx(*c))
                m.quad(face, tuple(want))
    rec = dict(lod=r["lod"], px=r["px"], pz=r["pz"], pos=np.array(m.pos, np.float32), quads=np.array(m.quads, np.uint32),
               tris=np.array(m.tris, np.uint32).reshape(-1, 3), mat=None, nrm=None)
    if r.get("mat") is not None and len(r["mat"]):
        rec["mat"] = np.full(len(m.pos), int(r["mat"][0]), np.uint32)
    write_s3m(a.out, [rec])
    cx = (xs[i0] + xs[i1]) / 2
    print(f"wrote {a.out}: {len(m.pos)} vertices, {len(m.quads)} quads, {len(m.tris)} triangles")
    print(f"bore: x {xs[i0]:.1f} .. {xs[i1]:.1f}, z {zs[j0]:.1f} .. {zs[j0 + 2]:.1f}; inside at ({cx:.1f}, {yf + 1.0:.1f}, {zs[j0 + 1]:.1f})")
    print(f"mouths at x {xs[i0]:.1f} / {xs[i1]:.1f}; trench floor {yf:.2f}; hill over the middle {H[j0 + 1, (i0 + i1) // 2]:.1f}")


def info(a):
    for r in read_s3m(a.file):
        p = r["pos"]
        print(f"LOD {r['lod']} {r['px']}_{r['pz']}: {len(p)} vertices, {len(r['quads'])} quads, {len(r['tris'])} triangles; "
              f"x {p[:, 0].min():.1f}..{p[:, 0].max():.1f} y {p[:, 1].min():.1f}..{p[:, 1].max():.1f} z {p[:, 2].min():.1f}..{p[:, 2].max():.1f}"
              f"{'; material ' + str(r['mat'][0]) if r['mat'] is not None and len(r['mat']) else ''}")


def profile(a):
    r = read_s3m(a.file)[0]
    xs, zs, H = grid_of(r, a.step, a.origin)
    every = max(1, len(xs) // 16)
    print("z \\ x " + " ".join(f"{x:7.0f}" for x in xs[::every]))
    for j in range(0, len(zs), every):
        print(f"{zs[j]:7.0f} " + " ".join(f"{h:7.1f}" for h in H[j, ::every]))


class PmIn(ctypes.Structure):
    _fields_ = [("abi", ctypes.c_uint32), ("lod", ctypes.c_int32), ("px", ctypes.c_int32), ("pz", ctypes.c_int32), ("ox", ctypes.c_double),
                ("oz", ctypes.c_double), ("bbox_xz", ctypes.c_double * 4), ("pos", ctypes.c_void_p), ("nrm", ctypes.c_void_p),
                ("mat", ctypes.c_void_p), ("nverts", ctypes.c_uint32), ("quads", ctypes.c_void_p), ("nquads", ctypes.c_uint32),
                ("tris", ctypes.c_void_p), ("ntris", ctypes.c_uint32), ("default_mat", ctypes.c_uint32), ("template_", ctypes.c_void_p),
                ("template_len", ctypes.c_uint32), ("margin", ctypes.c_double),
                ("skirt_sides", ctypes.c_uint32), ("skirt_pad", ctypes.c_uint32), ("skirt_depth", ctypes.c_double), ("skirt_lip", ctypes.c_double),
                # ABI 3: the bake's tiles / sculpt flags per quad and the texel solve (None here: displacement 0)
                ("quad_tiles", ctypes.c_void_p), ("quad_solid", ctypes.c_void_p), ("solve_fn", ctypes.c_void_p), ("solve_user", ctypes.c_void_p),
                # ABI 4: the ground quads' texels (None here: displacement 0)
                ("ground_fn", ctypes.c_void_p),
                # ABI 6: the file's material texels (world x, z + duplex word) and per-vertex keep-my-material flags (None here: one per corner)
                ("old_xz", ctypes.c_void_p), ("old_word", ctypes.c_void_p), ("n_old", ctypes.c_uint64), ("bare", ctypes.c_void_p)]
assert ctypes.sizeof(PmIn) == 0xf8, "PmIn layout (capi.rs / sculpt3d_live_math.h)"


class PmOut(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint32) for n in ("abi", "index_size", "nindices", "nrecords", "npositions", "nquads", "ntris", "nbuckets")] + \
               [(n, ctypes.c_void_p) for n in ("indices", "vertices", "positions", "quad_infos", "triangle_indices", "group_tri_indices", "prims",
                                              "buckets", "quad_buffer")] + \
               [("bbox", ctypes.c_float * 6), ("aw", ctypes.c_uint32), ("ah", ctypes.c_uint32)] + \
               [(n, ctypes.c_void_p) for n in ("tmap", "disp", "normal")] + [("mw", ctypes.c_uint32), ("mh", ctypes.c_uint32)] + \
               [(n, ctypes.c_void_p) for n in ("material", "color", "baked")] + [("iw", ctypes.c_uint32), ("ih", ctypes.c_uint32)] + \
               [(n, ctypes.c_void_p) for n in ("indirection", "ssdf", "collision")] + \
               [(n, ctypes.c_uint32) for n in ("collision_len", "paired", "singles", "fine", "code_max", "collision_tris")] + \
               [("min_edge", ctypes.c_double), ("owner", ctypes.c_void_p), ("skirt_quads", ctypes.c_uint32), ("skirt_dropped", ctypes.c_uint32)] +                [(n, ctypes.c_uint32) for n in ("solved_quads", "solved_texels", "solve_far", "solve_miss")] + [("solve_ms", ctypes.c_double)] + \
               [("ground_quads", ctypes.c_uint32), ("ground_texels", ctypes.c_uint32), ("ground_ms", ctypes.c_double)] + \
               [("colour_only", ctypes.c_uint32), ("colour_texels", ctypes.c_uint32)]   # ABI 5


def check(a):
    here = os.path.dirname(os.path.abspath(__file__))
    ws = os.path.normpath(os.path.join(here, "..", ".."))
    dll = a.dll or next((p for p in [os.path.join(ws, "build", "mod", "cargo", "release", "jc3_patchmesh.dll"),
                                     os.path.join(ws, "build", "s3d", "eng", "target", "release", "jc3_patchmesh.dll")] if os.path.exists(p)), None)
    lib = ctypes.CDLL(dll)
    lib.pm_convert.argtypes = [ctypes.POINTER(PmIn), ctypes.POINTER(ctypes.POINTER(PmOut))]
    lib.pm_last_error.argtypes = [ctypes.c_char_p, ctypes.c_uint32]
    tpl = open(os.path.join(ws, "extracted", "ocean", "unpacked", "09_09_41", "physics.bin"), "rb").read()
    tbuf = ctypes.create_string_buffer(tpl, len(tpl))
    for r in read_s3m(a.file):
        size = 512.0 * (1 << (r["lod"] - 9))
        ox, oz = a.origin + r["px"] * size, a.origin + r["pz"] * size
        pos = np.ascontiguousarray(r["pos"], np.float32)
        q = np.ascontiguousarray(r["quads"], np.uint32)
        t = np.ascontiguousarray(r["tris"], np.uint32)
        mat = np.ascontiguousarray(r["mat"], np.uint32) if r["mat"] is not None else None
        nrm = np.ascontiguousarray(r["nrm"], np.float32) if r["nrm"] is not None else None
        i = PmIn(6, r["lod"], r["px"], r["pz"], ox, oz, (ctypes.c_double * 4)(ox - 64, oz - 64, ox + size + 64, oz + size + 64),
                 pos.ctypes.data, nrm.ctypes.data if nrm is not None else None, mat.ctypes.data if mat is not None else None, len(pos),
                 q.ctypes.data if len(q) else None, len(q), t.ctypes.data if len(t) else None, len(t), 0,
                 ctypes.cast(tbuf, ctypes.c_void_p) if r["lod"] == 9 else None, len(tpl) if r["lod"] == 9 else 0, 0.0)
        o = ctypes.POINTER(PmOut)()
        rc = lib.pm_convert(ctypes.byref(i), ctypes.byref(o))
        if rc:
            e = ctypes.create_string_buffer(600)
            lib.pm_last_error(e, 600)
            print(f"{r['lod']}_{r['px']}_{r['pz']}: refused ({rc}): {e.value.decode()}")
            continue
        v = o.contents
        print(f"{r['lod']}_{r['px']}_{r['pz']}: {v.nquads} quads ({v.paired} paired, {v.singles} single triangles), {v.ntris} triangles, "
              f"{v.npositions} positions, index {v.index_size} B, atlas {v.aw}x{v.ah}, {v.nbuckets} buckets, sphere code max {v.code_max}, "
              f"fine quads {v.fine} (min edge {v.min_edge:.2f} m), collision {v.collision_len} B / {v.collision_tris} triangles, "
              f"bbox y {v.bbox[1]:.0f}..{v.bbox[4]:.0f}")
        lib.pm_free(o)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("info")
    p.add_argument("file")
    p = sp.add_parser("profile")
    p.add_argument("file")
    p.add_argument("--step", type=float, default=8.0)
    p.add_argument("--origin", type=float, default=-16384.0)
    p = sp.add_parser("tunnel")
    p.add_argument("inp")
    p.add_argument("out")
    p.add_argument("--x0", type=float, required=True)
    p.add_argument("--x1", type=float, required=True)
    p.add_argument("--z", type=float, required=True)
    p.add_argument("--floor", type=float)
    p.add_argument("--height", type=float, default=10.0)
    p.add_argument("--trench", type=int, default=3)
    p.add_argument("--step", type=float, default=8.0)
    p.add_argument("--rock", type=float, nargs=4)
    p.add_argument("--origin", type=float, default=-16384.0)
    p = sp.add_parser("check")
    p.add_argument("file")
    p.add_argument("--dll")
    p.add_argument("--origin", type=float, default=-16384.0)
    a = ap.parse_args()
    {"info": info, "profile": profile, "tunnel": tunnel, "check": check}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
