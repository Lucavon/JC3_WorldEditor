"""The navmesh kernel (tools/native/crates/nav, exports in crates/kern/src/nav.rs): the two phases of `navmesh_gen.build`.

    session = native_nav.Session(H, a, jobs)
    session.exists(tiles)                          # phase 1: per tile, whether it holds walkable ground
    session.write(jobs_w, out_dir)                 # phase 2: the files, written by the Rust threads; the numbers of the log lines

A tile the kernel cannot build (a footprint cut that meets the grid exactly, a cluster id the tile format cannot hold) fails the step with its text (native.NativeError), as does a
panic; a memory fault is native.KernelCrash. The cliff folds of T6c are a Python object (terrain_carve.FoldField); `Session` takes what they bury per tile as arrays. The footprints are
`navmesh_gen.merge_cuts`' shapes: a tuple (rectangle), an Outline, or None.
"""
import ctypes
import os
import struct

import numpy as np

import native

_vp, _i32, _i64, _f64 = ctypes.c_void_p, ctypes.c_int32, ctypes.c_int64, ctypes.c_double


class _Shapes(ctypes.Structure):
    _fields_ = [("kind", _vp), ("ptr", _vp), ("xz", _vp), ("centre", _vp)]


class _Cfg(ctypes.Structure):
    _fields_ = [("step", _f64), ("max_slope", _f64), ("floor", _f64), ("origin_x", _f64), ("origin_z", _f64), ("cluster", _i32), ("cliffs", _i32), ("n_cuts", _i64),
                ("cuts", _vp), ("vanilla_dir", ctypes.c_char_p), ("shapes", _Shapes), ("n_gone", _i64), ("gone_tiles", _vp), ("gone", _vp)]


def _shapes(shapes):
    """(n, cuts n x 5, _Shapes, the arrays its pointers point into) of `navmesh_gen.merge_cuts`' list: a tuple is a rectangle (its row of `cuts`), an Outline a merged outline, None a
    footprint an outline absorbed."""
    n = len(shapes)
    kind = np.zeros(n, np.uint8)
    rows, ptr, xz, centre = [], [0], [], []
    for k, s in enumerate(shapes):
        if s is None:
            kind[k] = 2
            rows.append((0.0,) * 5)
        elif hasattr(s, "centre"):
            kind[k] = 1
            rows.append((0.0,) * 5)
            xz += [v for p in s for v in p]
            ptr.append(ptr[-1] + len(s))
            centre += list(s.centre)
        else:
            rows.append(s)
    cuts = np.ascontiguousarray(np.asarray(rows, np.float64).reshape(-1, 5))
    ptr, xz, centre = np.array(ptr, np.int64), np.ascontiguousarray(np.asarray(xz, np.float64)), np.ascontiguousarray(np.asarray(centre, np.float64))
    st = _Shapes(kind=kind.ctypes.data, ptr=ptr.ctypes.data, xz=xz.ctypes.data if len(xz) else None, centre=centre.ctypes.data if len(centre) else None)
    return n, cuts, st, (kind, ptr, xz, centre, cuts)


def _declare(lib):
    if getattr(lib, "_nav_declared", False):
        return
    lib.jc3_nav_exists.argtypes, lib.jc3_nav_exists.restype = (_vp, _vp, _vp, _i64, _i32, _vp), _i32
    lib.jc3_nav_write.argtypes, lib.jc3_nav_write.restype = (_vp, _vp, _vp, _vp, _vp, _i64, _i32, ctypes.c_char_p, _vp, _vp), _i32
    lib.jc3_nav_cut_check.argtypes, lib.jc3_nav_cut_check.restype = (_i64, _vp, _vp, _f64, _f64, _f64, _f64, _f64, _vp, _vp, _vp), _i32
    lib.jc3_nav_polys.argtypes, lib.jc3_nav_polys.restype = (_i64, _vp, _vp, _f64, _f64, _f64, _f64, _f64, _i32, _i32, _vp, _vp, _vp), _i32
    lib.jc3_nav_cut_tri.argtypes, lib.jc3_nav_cut_tri.restype = (_i64, _vp, _vp, _vp, _vp), _i32
    lib.jc3_done_get.argtypes, lib.jc3_done_get.restype = (_vp, _i32, _vp, _vp), _i32
    lib.jc3_done_close.argtypes, lib.jc3_done_close.restype = (_vp,), None
    lib._nav_declared = True


class Session:
    """One run of `build`: the sampler and the parameters, alive while it works."""

    def __init__(self, H, a, jobs, gone=None):
        """gone: {tile: (buried of the triangles (a, b, c), of (a, c, d))} of the tiles a fold reaches (bool n x n per grid quad, row j = z)."""
        self.lib = native.lib()
        _declare(self.lib)
        self.jobs = int(jobs)
        self.hs = native.HSampler(H)                              # keeps H's arrays alive
        n, cuts, shapes, self._keep = _shapes(list(a.get("shapes", a["cuts"])))
        van = a.get("vanilla_dir")
        self.cfg = _Cfg(step=float(a["step"]), max_slope=float(a["max_slope"]), floor=float(a["floor"]), origin_x=float(a["origin"][0]), origin_z=float(a["origin"][1]),
                        cluster=int(a["cluster"]), cliffs=0, n_cuts=n, cuts=cuts.ctypes.data if n else None, shapes=shapes,
                        vanilla_dir=os.path.abspath(van).encode("utf-8") if van else None)
        if gone:
            tiles = np.ascontiguousarray(np.array(sorted(gone), np.int32).reshape(-1, 2))
            data = np.ascontiguousarray(np.concatenate([np.concatenate([np.asarray(gone[(int(x), int(z))][k], np.uint8).ravel() for k in (0, 1)]) for x, z in tiles.tolist()]))
            self._gone = (tiles, data)
            self.cfg.n_gone, self.cfg.gone_tiles, self.cfg.gone = len(tiles), tiles.ctypes.data, data.ctypes.data

    def _checked(self, tiles, st):
        """Every tile must have an answer: one that has none fails the step with the kernel's text (it names the first such tile)."""
        bad = [t for t, s in zip(tiles, st) if s >= 2]
        if bad:
            raise native.NativeError(f"navmesh: {len(bad)} of {len(tiles)} tiles cannot be built: tile {native.last_error()}")

    def exists(self, tiles):
        """Phase 1 over `tiles` [(x, z)]: per tile, True when it holds walkable ground."""
        n = len(tiles)
        t = np.ascontiguousarray(np.asarray(tiles, np.int32).reshape(-1, 2))
        st = np.zeros(n, np.int32)
        native.call("navmesh (phase 1)", self.lib.jc3_nav_exists, ctypes.byref(self.cfg), self.hs._h, t.ctypes.data, n, self.jobs, st.ctypes.data)
        st = st.tolist()
        self._checked(tiles, st)
        return [bool(s) for s in st]

    def write(self, jobs_w, out_dir):
        """Phase 2 over `jobs_w` [((x, z), [neighbours])]: the tile files in `out_dir`, and per tile (terrain faces, vanilla faces, vertices, clusters, bytes)."""
        n = len(jobs_w)
        t = np.ascontiguousarray(np.asarray([j[0] for j in jobs_w], np.int32).reshape(-1, 2))
        cnt = np.asarray([len(j[1]) for j in jobs_w], np.int32)
        nb = np.ascontiguousarray(np.asarray([p for j in jobs_w for p in j[1]], np.int32).reshape(-1, 2))
        st = np.zeros(n, np.int32)
        stats = np.zeros((n, 5), np.int64)
        native.call("navmesh (phase 2)", self.lib.jc3_nav_write, ctypes.byref(self.cfg), self.hs._h, t.ctypes.data, cnt.ctypes.data, nb.ctypes.data if len(nb) else None, n,
                    self.jobs, os.path.abspath(out_dir).encode("utf-8"), st.ctypes.data, stats.ctypes.data)
        self._checked([j[0] for j in jobs_w], st.tolist())
        return stats.tolist()


def line(x, z, nb, s):
    """The log line of a written tile, from the numbers of `Session.write`."""
    return f"{x}_{z}: {s[0]} terrain faces" + (f" + {s[1]} vanilla" if s[1] else "") + f", {s[2]} verts, {s[3]} clusters, {s[4]} B, neighbours {nb}"


def _refusing_call(what, fn, *args):
    """One ABI call. A refusal (the footprint cutter: an edge through a grid vertex) is AssertionError with the kernel's text, as `navmesh_gen.subtract_rect`'s asserts were; the rest of
    `native.call`'s meaning stands."""
    try:
        code = fn(*args)
    except OSError as e:
        raise native.KernelCrash(f"native {what}: {e}") from None
    if code == 0:
        return
    msg = native.last_error()
    if code == 2:
        raise AssertionError(msg)
    raise native.NativeError(f"kernel {what} " + ("panicked" if code == 1 else f"failed (code {code})") + f": {msg}")


def _done_bytes(lib, done):
    ptr, n = _vp(), _i64()
    lib.jc3_done_get(done, 0, ctypes.byref(ptr), ctypes.byref(n))
    data = ctypes.string_at(ptr.value, n.value)
    lib.jc3_done_close(done)
    return data


def cut_failures(shapes, origin, step, max_slope, floor, ranges, heights):
    """navmesh_gen.settle_cuts' test: [index of a footprint the cutter refuses somewhere]. ranges: per footprint (i0, j0, ni, nj) of its lattice window, or (0, 0, -1, -1) for an absorbed one;
    heights: its (nj + 1) x (ni + 1) node heights, one array per footprint with a window."""
    lib = native.lib()
    _declare(lib)
    n, cuts, st, keep = _shapes(list(shapes))
    r = np.ascontiguousarray(np.asarray(ranges, np.int64).reshape(-1, 4))
    y = np.ascontiguousarray(np.concatenate(heights) if heights else np.zeros(0), np.float64)
    bad = np.zeros(n, np.uint8)
    native.call("navmesh (footprint check)", lib.jc3_nav_cut_check, n, cuts.ctypes.data, ctypes.byref(st), float(origin[0]), float(origin[1]), float(step), float(max_slope), float(floor),
                r.ctypes.data, y.ctypes.data if len(y) else None, bad.ctypes.data)
    return np.flatnonzero(bad).tolist()


def polys(shapes, origin, step, max_slope, floor, x, z, Y, gone=None):
    """terrain_polys over the heights `Y` of the tile's (n + 1)^2 nodes: (vertices [(x, y, z)], polygons [[index]], grid quad per polygon [(i, j)]). gone: terrain_polys' two buried arrays."""
    lib = native.lib()
    _declare(lib)
    n, cuts, st, keep = _shapes(list(shapes))
    y = np.ascontiguousarray(Y, np.float64)
    g = np.ascontiguousarray(np.concatenate([np.asarray(gone[0], np.uint8).ravel(), np.asarray(gone[1], np.uint8).ravel()])) if gone is not None else None
    done = _vp()
    _refusing_call("navmesh (terrain polygons)", lib.jc3_nav_polys, n, cuts.ctypes.data if n else None, ctypes.byref(st), float(step), float(max_slope), float(floor), float(origin[0]), float(origin[1]),
                   int(x), int(z), y.ctypes.data, g.ctypes.data if g is not None else None, ctypes.byref(done))
    b = _done_bytes(lib, done)
    nv = struct.unpack_from("<Q", b, 0)[0]
    at = 8
    verts = [tuple(v) for v in np.frombuffer(b, "<f8", nv * 3, at).reshape(-1, 3).tolist()]
    at += nv * 24
    np_ = struct.unpack_from("<Q", b, at)[0]
    at += 8
    start = np.frombuffer(b, "<u4", np_ + 1, at).tolist()
    at += (np_ + 1) * 4
    idx = np.frombuffer(b, "<u4", start[-1], at).tolist()
    at += start[-1] * 4
    quad = [tuple(q) for q in np.frombuffer(b, "<i4", np_ * 2, at).reshape(-1, 2).tolist()]
    return verts, [idx[start[k]:start[k + 1]] for k in range(np_)], quad


def cut_tri(shapes, tri):
    """navmesh_gen.subtract_rects of the triangle `tri` [(x, z)] x 3 (ccw) and all of `shapes`: None = untouched, else its pieces, [[(x, z)] x 3]. AssertionError: the kernel refuses it."""
    lib = native.lib()
    _declare(lib)
    n, cuts, st, keep = _shapes(list(shapes))
    t = np.ascontiguousarray(np.asarray(tri, np.float64).reshape(-1, 2))
    done = _vp()
    _refusing_call("navmesh (footprint cut)", lib.jc3_nav_cut_tri, n, cuts.ctypes.data if n else None, ctypes.byref(st), t.ctypes.data, ctypes.byref(done))
    b = _done_bytes(lib, done)
    k = struct.unpack_from("<q", b, 0)[0]
    if k < 0:
        return None
    p = np.frombuffer(b, "<f8", k * 6, 8).reshape(-1, 3, 2).tolist()
    return [[tuple(q) for q in piece] for piece in p]
