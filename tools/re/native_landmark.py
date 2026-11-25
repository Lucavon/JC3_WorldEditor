"""The landmark bake's source lookup (tools/native/crates/landmark, export `jc3_landmark_lookup` in crates/kern/src/landmark.rs): the closest source triangle per atlas
sample. `landmark.source_lookup` is this function: it only prepares the triangles' normals.

    lookup(P, N, B, T, tn, bits, radius, w_normal, w_bit) -> (out int64 (n,), Q float64 (n, 3))

For every sample point P[i] with normal N[i] and visibility bit B[i]: the triangle of T that minimises distance + w_normal x (1 - cos of the angle between the
normals) + w_bit x (the other bit), among the triangles within the radius, one radius of `radius` after the other for what the smaller one leaves (a uniform grid
of cells 2 x radius wide); -1 where none is in reach. Q is the closest point on that triangle (zeros where none).

Types: float64 points, normals and corners; integer or bool bits; Python numbers for the radii and weights (numpy scalars would change the type the cost is computed
in). Anything else is a TypeError. A kernel refusal or panic is native.NativeError, a memory fault native.KernelCrash.

Threads: the points are independent, so the thread count changes the speed and never a byte. `JC3_LANDMARK_JOBS=N` sets it; by default the cores are shared
with landmark.py's process pool (JC3_LANDMARK_SHARE = its process count, set by landmark.generate_all)."""
import ctypes
import os

import numpy as np

import native

_F8 = np.dtype("<f8")
_I8 = np.dtype("<i8")
_declared = False
CALLS = {"landmark_lookup": 0}


def _jobs():
    env = os.environ.get("JC3_LANDMARK_JOBS")
    if env:
        return max(1, int(env))
    return max(1, (os.cpu_count() or 1) // max(1, int(os.environ.get("JC3_LANDMARK_SHARE", "1") or 1)))


def _dll():
    global _declared
    d = native.lib()
    if not _declared:
        vp, i32, i64, f64 = ctypes.c_void_p, ctypes.c_int32, ctypes.c_int64, ctypes.c_double
        d.jc3_landmark_lookup.argtypes, d.jc3_landmark_lookup.restype = (vp, vp, vp, i64, vp, vp, vp, i64, vp, i64, f64, f64, vp, vp, i32), i32
        _declared = True
    return d


def _floats(a, tail, what):
    a = np.asarray(a)
    if a.dtype != _F8 or a.shape[1:] != tail:
        raise TypeError(f"landmark lookup: {what} is float64 of shape (n, {', '.join(map(str, tail))}), not {a.dtype} {a.shape}")
    return np.ascontiguousarray(a)


def _ints(a, what):
    a = np.asarray(a)
    if a.ndim != 1 or a.dtype.kind not in "biu" or (a.dtype.kind == "u" and a.dtype.itemsize == 8):
        raise TypeError(f"landmark lookup: {what} is a 1-D array of integers or flags, not {a.dtype} {a.shape}")
    return np.ascontiguousarray(a, _I8)


def _weak(v, what):
    if not isinstance(v, (int, float)) or isinstance(v, (bool, np.generic)):
        raise TypeError(f"landmark lookup: {what} is a Python number, not {type(v).__name__}")
    return float(v)


def lookup(P, N, B, T, tn, bits, radius, w_normal, w_bit):
    """(out int64 (n,), Q float64 (n, 3)): see the module's text."""
    P, N, tn, T = _floats(P, (3,), "P"), _floats(N, (3,), "N"), _floats(tn, (3,), "tn"), _floats(T, (3, 3), "T")
    B, bits = _ints(B, "B"), _ints(bits, "bits")
    if len(N) != len(P) or len(B) != len(P) or len(tn) != len(T) or len(bits) != len(T):
        raise TypeError("landmark lookup: one normal and bit per point, one normal and bit per triangle")
    rad = np.array([_weak(r, "a radius") for r in radius], _F8)
    out = np.full(len(P), -1, np.int64)
    Q = np.zeros((len(P), 3), _F8)
    native.call("landmark_lookup", _dll().jc3_landmark_lookup, P.ctypes.data, N.ctypes.data, B.ctypes.data, len(P), T.ctypes.data, tn.ctypes.data, bits.ctypes.data, len(T),
                rad.ctypes.data, len(rad), _weak(w_normal, "w_normal"), _weak(w_bit, "w_bit"), out.ctypes.data, Q.ctypes.data, _jobs())
    CALLS["landmark_lookup"] += 1
    return out, Q
