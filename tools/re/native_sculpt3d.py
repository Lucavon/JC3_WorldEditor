"""The S3D sculpt kernel from Python (tools/native/crates/sculpt3d, the `s3d_*` exports of jc3kern.dll; docs/sculpt3d.md "Kernel"). The same code the game's
sculpt tool runs (jc3_sculpt3d.dll): one implementation for game, editor and builder.

    import native_sculpt3d as s3d
    v = s3d.Volume(voxel=0.5)
    v.ground_grid(h, x0, z0, step, north_up=True, key=k)    # h: float32 (rows, cols); (x0, z0) = the minimum-x, minimum-z sample; north_up = row 0 holds max z
    v.replay(open("strokes.jsonl").read())                  # the op log -> bricks (bit-identical to the game's)
    line = v.stroke("tunnel", [(x, y, z), ...], radius=4, strength=1, param=0.6)    # draw a stroke here; returns its op-log line
    v.undo(); v.redo(); v.stats(); v.field((x, y, z)); v.raycast(o, d, 500)
    v.changed_chunks()                                      # chunk columns changed since the last call (int32 (n, 2)): the patches to preview again
    v.save_snapshot(path, log_text); v.load_snapshot(path, log_text) -> False when it does not match (replay then)
    p = v.preview(9, px, pz, ox, oz)                        # the build's LOD 9 mesher over the volume (grid ground): {"pos": float64 (n, 3), "quads": uint32 (m, 4), "solid": uint8 (m,)}

Errors: native.NativeError with the kernel's text (bad input, a refusal, a panic). `JC3_S3D_DLL=<path>` loads that DLL instead of the published jc3kern (tests of
an unpublished build). Objects are not thread-safe: one thread per Volume."""
import ctypes
import os

import numpy as np

import native

ABI = 3
# ABI 1 (a jc3kern published before the old mesher went) has every function used here but s3d_changed_chunks
ABIS = (1, 2, 3)
TOOLS = ("add", "dig", "inflate", "deflate", "smooth", "flatten", "pinch", "crease", "grab", "noise", "fill", "carve", "tunnel", "optimize", "extrude")
FALLOFFS = ("smooth", "linear", "sharp", "constant")

vp, i32, i64, u32, u64, f64, sz = ctypes.c_void_p, ctypes.c_int32, ctypes.c_int64, ctypes.c_uint32, ctypes.c_uint64, ctypes.c_double, ctypes.c_size_t


class Brush(ctypes.Structure):
    _fields_ = [("tool", i32), ("shape", i32), ("falloff", i32), ("flags", u32), ("radius", f64), ("strength", f64), ("hardness", f64), ("param", f64),
                ("seed", u32), ("pad", u32), ("plane", f64 * 4)]


class Dab(ctypes.Structure):
    _fields_ = [("p", f64 * 3), ("n", f64 * 3), ("d", f64 * 3)]


class PreviewOpts(ctypes.Structure):
    _fields_ = [("budget", i64), ("tol", f64), ("directions", i32), ("pad", i32), ("tan_from", f64), ("tan_to", f64)]


class Stats(ctypes.Structure):
    _fields_ = [("bricks", u64), ("bytes", u64), ("undo", u64), ("redo", u64), ("regions", u64), ("stroke_active", u32), ("pad", u32), ("voxel", f64)]


HEIGHTS_FN = ctypes.CFUNCTYPE(None, vp, ctypes.POINTER(f64), ctypes.POINTER(f64), i64)

_d = None


def _dll():
    global _d
    if _d is None:
        path = os.environ.get("JC3_S3D_DLL")
        d = ctypes.CDLL(path) if path else native.lib()
        if not hasattr(d, "s3d_abi"):
            raise native.NativeError(f"the kernel DLL has no sculpt kernel (s3d_*): rebuild it, {native.HOW}")
        d.s3d_abi.restype = u32
        if d.s3d_abi() not in ABIS:
            raise native.NativeError(f"the sculpt kernel has ABI {d.s3d_abi()}, this module wants {ABI}: {native.HOW}")
        decl = {
            "s3d_last_error": ((vp, sz), sz), "s3d_create": ((f64, vp), i32), "s3d_destroy": ((vp,), None), "s3d_set_threads": ((vp, i32), i32),
            "s3d_ground_grid": ((vp, vp, i64, i64, f64, f64, f64, i32, u64), i32), "s3d_ground_callback": ((vp, HEIGHTS_FN, vp, u64), i32),
            "s3d_ground_flat": ((vp, f64, u64), i32), "s3d_stroke_begin": ((vp, vp), i32), "s3d_stroke_dab": ((vp, vp), i32),
            "s3d_stroke_end": ((vp, vp, sz, vp), i32), "s3d_last_stroke_json": ((vp, sz, vp), i32), "s3d_apply_json": ((vp, ctypes.c_char_p), i32),
            "s3d_replay": ((vp, ctypes.c_char_p, vp), i32), "s3d_undo": ((vp, vp), i32), "s3d_redo": ((vp, vp), i32), "s3d_clear": ((vp,), i32),
            "s3d_stats": ((vp, vp), i32), "s3d_sculpted_chunks": ((vp, vp, i64, vp), i32), "s3d_field": ((vp, vp, vp, vp), i32),
            "s3d_raycast": ((vp, vp, vp, f64, vp, vp, vp), i32),
            "s3d_snapshot_save": ((vp, ctypes.c_char_p, ctypes.c_char_p), i32), "s3d_snapshot_load": ((vp, ctypes.c_char_p, ctypes.c_char_p), i32),
            # the live preview: the build's LOD 9 mesher over the volume
            "s3d_patch_preview": ((vp, i32, i32, i32, f64, f64, vp, vp), i32), "s3d_preview_counts": ((vp, vp, vp), i32),
            "s3d_preview_read": ((vp, vp, vp, vp, vp), i32), "s3d_preview_free": ((vp,), None), "s3d_preview_load": ((vp, ctypes.c_char_p, vp), i32),
        }
        if d.s3d_abi() >= 2:
            decl["s3d_changed_chunks"] = ((vp, vp, i64, vp), i32)
        for name, (args, res) in decl.items():
            fn = getattr(d, name)
            fn.argtypes, fn.restype = args, res
        _d = d
    return _d


def _err():
    buf = ctypes.create_string_buffer(4000)
    n = _dll().s3d_last_error(buf, len(buf))
    return buf.raw[:min(n, len(buf))].decode("utf-8", "replace")


def _call(what, fn, *args):
    """0 is done; 2 (refused) is returned for the caller to handle where it says so; anything else raises."""
    try:
        code = fn(*args)
    except OSError as e:
        raise native.KernelCrash(f"sculpt kernel {what}: {e}") from None
    if code not in (0, 2):
        raise native.NativeError(f"sculpt kernel {what} " + ("panicked" if code == 1 else f"failed (code {code})") + f": {_err()}")
    return code


def _ok(what, fn, *args):
    if _call(what, fn, *args) == 2:
        raise native.NativeError(f"sculpt kernel {what} refused: {_err()}")


def _v3(p):
    a = (f64 * 3)(*[float(x) for x in p])
    return a


def brush(tool, radius=4.0, strength=0.25, hardness=0.0, falloff="smooth", shape="capsule", param=0.0, seed=0, plane=(0.0, 0.0, 0.0, 0.0), flags=0):
    """A Brush struct from names (tool / falloff / shape as their names or numbers)."""
    t = TOOLS.index(tool) if isinstance(tool, str) else int(tool)
    fo = FALLOFFS.index(falloff) if isinstance(falloff, str) else int(falloff)
    sh = {"sphere": 0, "capsule": 1}[shape] if isinstance(shape, str) else int(shape)
    return Brush(t, sh, fo, int(flags), float(radius), float(strength), float(hardness), float(param), int(seed), 0, (f64 * 4)(*map(float, plane)))


class Volume:
    """The sparse SDF volume over a ground. Untouched = the ground; strokes change bricks; undo / redo per stroke."""

    def __init__(self, voxel=0.5, threads=0):
        self._h = None                          # (close() from __del__ when the create below fails)
        d = _dll()
        h = vp()
        _ok("create", d.s3d_create, float(voxel), ctypes.byref(h))
        self._h = h
        self._keep = None                       # a ground grid or callback kept alive while the volume uses it
        if threads:
            _ok("set_threads", d.s3d_set_threads, h, int(threads))

    def close(self):
        if self._h:
            _dll().s3d_destroy(self._h)
            self._h = None

    __del__ = close

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def ground_grid(self, h, x0, z0, step, north_up=True, key=0):
        """A height grid (float32 (rows, cols), copied by the kernel)."""
        h = np.ascontiguousarray(h, np.float32)
        if h.ndim != 2:
            raise TypeError("ground grid: a 2-D float32 array (rows, cols)")
        _ok("ground_grid", _dll().s3d_ground_grid, self._h, h.ctypes.data, h.shape[1], h.shape[0], float(x0), float(z0), float(step), int(bool(north_up)),
            int(key) & (2 ** 64 - 1))

    def ground_callback(self, fn, key=0):
        """fn(xz float64 (n, 2)) -> heights (n,). Called from the kernel's threads: keep it pure."""
        def cb(_user, xz, out, n):
            a = np.ctypeslib.as_array(xz, shape=(n, 2))
            np.ctypeslib.as_array(out, shape=(n,))[:] = fn(a)
        c = HEIGHTS_FN(cb)
        self._keep = c
        _ok("ground_callback", _dll().s3d_ground_callback, self._h, c, None, int(key) & (2 ** 64 - 1))

    def ground_flat(self, h=0.0, key=0):
        _ok("ground_flat", _dll().s3d_ground_flat, self._h, float(h), int(key) & (2 ** 64 - 1))

    def begin(self, tool, **kw):
        b = brush(tool, **kw)
        _ok("stroke_begin", _dll().s3d_stroke_begin, self._h, ctypes.byref(b))

    def dab(self, p, n=(0.0, 1.0, 0.0), d=(0.0, 0.0, 0.0)):
        _ok("stroke_dab", _dll().s3d_stroke_dab, self._h, ctypes.byref(Dab(_v3(p), _v3(n), _v3(d))))

    def end(self):
        """End the stroke; its op-log line ('' if it changed nothing: it is no undo step then)."""
        dll = _dll()
        n = sz()
        _ok("stroke_end", dll.s3d_stroke_end, self._h, None, 0, ctypes.byref(n))
        buf = ctypes.create_string_buffer(n.value + 1)
        _ok("last_stroke_json", dll.s3d_last_stroke_json, buf, len(buf), None)
        return buf.value.decode("utf-8")

    def stroke(self, tool, points, normals=None, moves=None, **kw):
        """One whole stroke: dabs at `points` (normals default up). Returns its op-log line."""
        self.begin(tool, **kw)
        for i, p in enumerate(points):
            self.dab(p, normals[i] if normals is not None else (0.0, 1.0, 0.0), moves[i] if moves is not None else (0.0, 0.0, 0.0))
        return self.end()

    def apply(self, line):
        _ok("apply_json", _dll().s3d_apply_json, self._h, line.encode("utf-8"))

    def replay(self, text):
        n = u32()
        _ok("replay", _dll().s3d_replay, self._h, text.encode("utf-8"), ctypes.byref(n))
        return n.value

    def undo(self):
        r = i32()
        _ok("undo", _dll().s3d_undo, self._h, ctypes.byref(r))
        return bool(r.value)

    def redo(self):
        r = i32()
        _ok("redo", _dll().s3d_redo, self._h, ctypes.byref(r))
        return bool(r.value)

    def clear(self):
        _ok("clear", _dll().s3d_clear, self._h)

    def stats(self):
        s = Stats()
        _ok("stats", _dll().s3d_stats, self._h, ctypes.byref(s))
        return {k: getattr(s, k) for k, _ in Stats._fields_ if k != "pad"}

    def sculpted_chunks(self):
        """int32 (n, 2): the 32 m chunk columns (cx, cz; x from cx * 32) whose surface differs from the ground."""
        n = i64()
        _ok("sculpted_chunks", _dll().s3d_sculpted_chunks, self._h, None, 0, ctypes.byref(n))
        out = np.zeros((n.value, 2), np.int32)
        _ok("sculpted_chunks", _dll().s3d_sculpted_chunks, self._h, out.ctypes.data, n.value, ctypes.byref(n))
        return out

    def changed_chunks(self):
        """int32 (n, 2): the chunk columns whose field may have changed since the last call (the boxes of strokes, undo / redo, replay; a
        superset of what changed), and clears that set."""
        if not hasattr(_dll(), "s3d_changed_chunks") or _dll().s3d_abi() < 2:
            raise native.NativeError(f"the sculpt kernel is ABI 1 (no s3d_changed_chunks): rebuild it, {native.HOW}")
        n = i64()
        cap = len(self.sculpted_chunks()) + 4096
        out = np.zeros((cap, 2), np.int32)
        _ok("changed_chunks", _dll().s3d_changed_chunks, self._h, out.ctypes.data, cap, ctypes.byref(n))
        if n.value > cap:
            raise native.NativeError(f"sculpt kernel changed_chunks: {n.value} chunks, room for {cap}")
        return out[:n.value]

    def field(self, p):
        """(distance m, + = air; gradient (3,))."""
        dist, g = f64(), (f64 * 3)()
        _ok("field", _dll().s3d_field, self._h, _v3(p), ctypes.byref(dist), g)
        return dist.value, np.array(g[:])

    def raycast(self, origin, direction, max_dist=1000.0):
        """(pos (3,), normal (3,)) of the first rock along the ray, or None."""
        pos, nrm, hit = (f64 * 3)(), (f64 * 3)(), i32()
        _ok("raycast", _dll().s3d_raycast, self._h, _v3(origin), _v3(direction), float(max_dist), pos, nrm, ctypes.byref(hit))
        return (np.array(pos[:]), np.array(nrm[:])) if hit.value else None

    def preview_load(self, json_path):
        """A build's preview.json (terrain_sculpt3d.py preview): its ground grid becomes this volume's ground; returns the build's mesher
        values (a PreviewOpts) for preview(..., opts=...)."""
        o = PreviewOpts()
        _ok("preview_load", _dll().s3d_preview_load, self._h, os.fspath(json_path).encode("utf-8"), ctypes.byref(o))
        return o

    def preview(self, lod, px, pz, ox, oz, budget=2048, tol=4.0, directions=0, tan_from=0.36397023426620234, tan_to=0.7002075382097097, opts=None):
        """The control mesh of LOD `lod` patch (px, pz), origin (ox, oz), from the build's own mesher over this volume and its ground grid:
        {"pos": float64 (n, 3) world, "quads": uint32 (m, 4) corners 00, 10, 01, 11, outward, "solid": uint8 (m,) 1 = sculpted}."""
        dll = _dll()
        o = opts if opts is not None else PreviewOpts(int(budget), float(tol), int(directions), 0, float(tan_from), float(tan_to))
        m = vp()
        _ok("patch_preview", dll.s3d_patch_preview, self._h, int(lod), int(px), int(pz), float(ox), float(oz), ctypes.byref(o), ctypes.byref(m))
        try:
            nv, nq = i64(), i64()
            _ok("preview_counts", dll.s3d_preview_counts, m, ctypes.byref(nv), ctypes.byref(nq))
            pos = np.zeros((nv.value, 3), np.float32)
            quads = np.zeros((nq.value, 4), np.uint32)
            solid = np.zeros(nq.value, np.uint8)
            origin = (f64 * 3)(float(ox), 0.0, float(oz))
            if nv.value:
                _ok("preview_read", dll.s3d_preview_read, m, origin, pos.ctypes.data, quads.ctypes.data, solid.ctypes.data)
            return {"pos": pos.astype(np.float64) + np.array([ox, 0.0, oz]), "quads": quads, "solid": solid}
        finally:
            dll.s3d_preview_free(m)

    def save_snapshot(self, path, log_text=None):
        _ok("snapshot_save", _dll().s3d_snapshot_save, self._h, os.fspath(path).encode("utf-8"), None if log_text is None else log_text.encode("utf-8"))

    def load_snapshot(self, path, log_text=None):
        """True when loaded; False when the snapshot does not match (voxel size, ground key, the log): replay the log then."""
        code = _call("snapshot_load", _dll().s3d_snapshot_load, self._h, os.fspath(path).encode("utf-8"), None if log_text is None else log_text.encode("utf-8"))
        return code == 0

