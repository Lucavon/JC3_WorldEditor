"""The raster kernels (tools/native/crates/raster, exports in crates/kern/src/raster.rs): the relief noise, the filters and the waterline limit, the horizon maps and the
block encoders. Each function here is the implementation of the Python function named beside it, which only converts its arguments and calls it:

    terrain_shape.noise            noise(x, z, seed)
    earth_relief.detail            detail(x, z, rough, p)
    terrain_coast.waterline_limit  waterline_limit(h, step, band, sweeps)
    earth_vec.box_mean / local_std / square_filter / closing
    terrain_gen_maps_world.horizon_lines / horizon_values / horizon_slice's tail (horizon_blocks)
    terrain_gen_maps_world.bc4_encode_blocks / bc1_encode_blocks
    terrain_gen_maps._horizon_rect (the island horizon)    island_horizon(...);  terrain_gen_maps.bc4_encode_block    island_bc4(v)

Types are part of the arithmetic (a float32 block is filtered in float32, a Python float is a weak scalar where a numpy one is not: tools/native/PORTING.md), so each
function says what it takes and raises TypeError for anything else instead of converting it to something the caller did not mean. A kernel that refuses or panics raises
native.NativeError, a memory fault native.KernelCrash.

Threads: one thread per call by default (most callers are pool workers, one kernel at a time); `JC3_RASTER_JOBS=N` lets a call use N threads, and `jobs(n)` sets it for
this process (a tool that works one big block at a time on its own). The bytes do not depend on it.
"""
import ctypes
import os

import numpy as np

import native

_F4 = np.dtype("<f4")
_F8 = np.dtype("<f8")
_INT = (int, np.integer)
JOBS = max(1, int(os.environ.get("JC3_RASTER_JOBS", "1") or 1))

_declared = False
CALLS = {}                                                      # kernel -> calls in this process (tests check that a tool really went through one)


def jobs(n):
    """Threads per call from here on in this process."""
    global JOBS
    JOBS = max(1, int(n))


def _dll():
    global _declared
    d = native.lib()
    if not _declared:
        i32, i64, f64, vp = ctypes.c_int32, ctypes.c_int64, ctypes.c_double, ctypes.c_void_p
        sigs = {
            "jc3_raster_noise": (vp, vp, i64, i64, vp, i32),
            "jc3_raster_detail": (vp, vp, vp, i64, vp, i64, f64, i64, vp, i32),
            "jc3_raster_waterline": (vp, i64, i64, f64, f64, i32, vp, i32),
            "jc3_raster_box_mean": (vp, i32, i64, i64, i64, vp, i32),
            "jc3_raster_local_std": (vp, i64, i64, i64, vp, i32),
            "jc3_raster_square_filter": (vp, i32, i64, i64, i64, i32, vp, i32),
            "jc3_raster_closing": (vp, i32, i64, i64, i64, vp, i32),
            "jc3_raster_horizon_lines": (vp, i64, f64, f64, f64, f64, vp, i64, i64, f64, f64, i32),
            "jc3_raster_horizon_values": (vp, i64, i64, f64, f64, f64, i64, f64, f64, f64, vp, i64, vp, i32),
            "jc3_raster_horizon_encode": (vp, i64, f64, vp, i32),
            "jc3_raster_bc4": (vp, i64, vp, i32),
            "jc3_raster_bc1": (vp, i64, vp, i32),
            "jc3_raster_island_horizon": (vp, i64, i64, vp, vp, i32, vp, i64, vp, vp, vp, vp, vp, i64, i64, vp, vp, i32),
            "jc3_raster_island_bc4": (vp, vp),
        }
        for name, args in sigs.items():
            fn = getattr(d, name)
            fn.argtypes, fn.restype = args, i32
        _declared = True
    return d


def _call(kernel, name, *args):
    native.call(kernel, getattr(_dll(), name), *args)
    CALLS[kernel] = CALLS.get(kernel, 0) + 1


def _ptr(a):
    return a.ctypes.data


def _c(a, dtype):
    """`a` as a C-order aligned array of `dtype` (a copy only when it is not one already)."""
    return np.require(a, dtype, ["C", "A"])


def _f64(v, what):
    """A coordinate array as float64. A float32 array would be computed in float32 by numpy, with other bits: refused."""
    a = np.asarray(v)
    if a.dtype != _F8 and a.dtype.kind == "f":
        raise TypeError(f"{what}: float64 coordinates, not {a.dtype}")
    return _c(a, _F8)


def _weak(v, what):
    """A Python float or int: numpy treats those as weak scalars. A numpy scalar is strong and would change the type the arithmetic runs in."""
    if type(v) not in (float, int):
        raise TypeError(f"{what}: a Python number, not {type(v).__name__}")
    return float(v)


def _int(v, what, least=None):
    if not isinstance(v, _INT) or isinstance(v, bool) or (least is not None and v < least):
        raise TypeError(f"{what}: an integer" + (f" of at least {least}" if least is not None else "") + f", not {v!r}")
    return int(v)


def _num(v, what):
    """Any real number (the horizon maths is float64 throughout, so a numpy float64 scalar gives the same bits as a Python float)."""
    if not isinstance(v, (int, float, np.integer, np.floating)) or isinstance(v, bool):
        raise TypeError(f"{what}: a number, not {type(v).__name__}")
    return float(v)


def _block(a, what, dtypes=(_F4, _F8)):
    """A 2-D float block of one of `dtypes`, C order, not empty."""
    if not isinstance(a, np.ndarray) or a.dtype not in dtypes or a.ndim != 2 or not a.size:
        raise TypeError(f"{what}: a 2-D array of {' or '.join(str(d) for d in dtypes)} with at least one element, not {getattr(a, 'dtype', type(a).__name__)} {getattr(a, 'shape', '')}")
    return _c(a, a.dtype)


# ---------------------------------------------------------------------------------------- terrain_shape, earth_relief, terrain_coast

def noise(x, z, seed):
    """Value noise in 0..1 on the integer lattice, quintic interpolation, at float64 x, z (arrays that broadcast, or numbers): float64 of their shape."""
    x, z = np.broadcast_arrays(_f64(x, "noise x"), _f64(z, "noise z"))
    shape = x.shape
    x, z = np.ascontiguousarray(x), np.ascontiguousarray(z)     # (at least 1-D)
    out = np.empty(x.shape, _F8)
    if x.size:
        _call("raster_noise", "jc3_raster_noise", _ptr(x), _ptr(z), x.size, _int(seed, "noise seed"), _ptr(out), JOBS)
    return out.reshape(shape) if shape else out.reshape(-1)[0]


def detail(x, z, rough, p):
    """earth_relief.detail: float64 x, z of one shape, float32 `rough` of that shape or None, p["detail_wavelengths"] (at least 5 Python floats), p["detail_hurst"],
    p["detail_seed"]: the float32 noise."""
    x, z = _f64(x, "detail x"), _f64(z, "detail z")
    if x.shape != z.shape:
        raise TypeError(f"detail: x {x.shape} and z {z.shape} differ in shape")
    if rough is not None:
        if not isinstance(rough, np.ndarray) or rough.dtype != _F4 or rough.shape != x.shape:
            raise TypeError(f"detail: rough is float32 of x's shape {x.shape}, not {getattr(rough, 'dtype', type(rough).__name__)} {getattr(rough, 'shape', '')}")
        rough = _c(rough, _F4)
    lam = [_weak(v, "detail_wavelengths") for v in p["detail_wavelengths"]]
    if len(lam) < 5:
        raise TypeError("detail: at least 5 wavelengths (the ridged share reads the third to fifth)")
    lam = np.array(lam, _F8)
    out = np.empty(x.shape, np.float32)
    if x.size:
        _call("raster_detail", "jc3_raster_detail", _ptr(x), _ptr(z), None if rough is None else _ptr(rough), x.size, _ptr(lam), len(lam), _weak(p["detail_hurst"], "detail_hurst"),
              _int(p["detail_seed"], "detail_seed"), _ptr(out), JOBS)
    return out


def waterline_limit(h, step, band, sweeps):
    """terrain_coast.waterline_limit on a 2-D block (taken as float32, as the function always did); Python floats for step and band; float32 out."""
    h = _c(np.asarray(h, np.float32), _F4)
    if h.ndim != 2:
        raise TypeError(f"waterline_limit: a 2-D block, not {h.shape}")
    step, band, sweeps = _weak(step, "waterline_limit step"), _weak(band, "waterline_limit band"), _int(sweeps, "waterline_limit sweeps", 0)
    if not h.size or not sweeps:
        return h.copy()
    out = np.empty(h.shape, np.float32)
    _call("raster_waterline_limit", "jc3_raster_waterline", _ptr(h), h.shape[0], h.shape[1], step, band, sweeps, _ptr(out), JOBS)
    return out


# ---------------------------------------------------------------------------------------- earth_vec

def _widen(a, what):
    """A block for the filters: float32 and float64 as they are; whole numbers and flags as the smallest float type that holds every value of theirs exactly
    (the filters only add and compare, or pick values). Returns (block, the dtype to give back for a filter that picks values)."""
    a = np.asarray(a)
    if a.dtype.kind in "biu" and a.dtype.itemsize <= 4:
        return _block(a.astype(_F4 if a.dtype.itemsize <= 2 else _F8), what), a.dtype
    return _block(a, what), a.dtype


def box_mean(a, k):
    """Mean over k x k windows (edge-replicated), same shape as `a`: float64 (float64 accumulation)."""
    a, _ = _widen(a, "box_mean")
    out = np.empty(a.shape, _F8)
    _call("raster_filters", "jc3_raster_box_mean", _ptr(a), int(a.dtype == _F8), a.shape[0], a.shape[1], _int(k, "box_mean window", 1), _ptr(out), JOBS)
    return out


def local_std(a, k):
    """Standard deviation over k x k windows of a float32 block: float32."""
    a = _block(a, "local_std", (_F4,))
    out = np.empty(a.shape, np.float32)
    _call("raster_filters", "jc3_raster_local_std", _ptr(a), a.shape[0], a.shape[1], _int(k, "local_std window", 1), _ptr(out), JOBS)
    return out


def _is_max(op):
    if op is not np.maximum and op is not np.minimum:
        raise TypeError("square_filter: op is np.maximum or np.minimum")
    return int(op is np.maximum)


def square_filter(a, k, op):
    """Max / min filter over k x k windows (k odd; an even k is raised by one), op = np.maximum or np.minimum; the type of `a` out."""
    is_max, k = _is_max(op), _int(k, "square_filter window") | 1
    a, back = _widen(a, "square_filter")
    if k <= 1:
        return a.astype(back)
    out = np.empty(a.shape, a.dtype)
    _call("raster_filters", "jc3_raster_square_filter", _ptr(a), int(a.dtype == _F8), a.shape[0], a.shape[1], k, is_max, _ptr(out), JOBS)
    return out if out.dtype == back else out.astype(back)


def closing(a, k):
    """Grey-scale closing with a k x k square (the max filter, then the min filter); the type of `a` out."""
    k = _int(k, "closing window") | 1
    a, back = _widen(a, "closing")
    if k <= 1:
        return a.astype(back)
    out = np.empty(a.shape, a.dtype)
    _call("raster_filters", "jc3_raster_closing", _ptr(a), int(a.dtype == _F8), a.shape[0], a.shape[1], k, _ptr(out), JOBS)
    return out if out.dtype == back else out.astype(back)


# ---------------------------------------------------------------------------------------- terrain_gen_maps_world

def _square(g, what):
    g = _block(g, what, (_F4,))
    if g.shape[0] != g.shape[1]:
        raise TypeError(f"{what}: a square grid, not {g.shape}")
    return g


def horizon_lines(g, side, ux, uz, tan_e, H, s_lo, q_lo):
    """Fills H (float32, (nq, ns), allocated by the caller from its frame) with the suffix-maximum field of one sun over the float32 grid g. The kernel computes the
    frame (s_lo, q_lo, ns, nq) again and refuses one that is not the caller's, bit for bit."""
    g, H = _square(g, "horizon_lines grid"), _block(H, "horizon_lines field", (_F4,))
    _call("raster_horizon", "jc3_raster_horizon_lines", _ptr(g), g.shape[0], _num(side, "side"), _num(ux, "ux"), _num(uz, "uz"), _num(tan_e, "tan_e"), _ptr(H), H.shape[0], H.shape[1],
          _num(s_lo, "s_lo"), _num(q_lo, "q_lo"), JOBS)


def horizon_values(H, s_lo, q_lo, side, n, ux, uz, tan_e, g):
    """The (n, n) float32 world heights at the horizon texel centres, from the line field H and the grid g."""
    g, H = _square(g, "horizon_values grid"), _block(H, "horizon_values field", (_F4,))
    n = _int(n, "horizon_values n", 1)
    out = np.empty((n, n), np.float32)
    _call("raster_horizon", "jc3_raster_horizon_values", _ptr(H), H.shape[0], H.shape[1], _num(s_lo, "s_lo"), _num(q_lo, "q_lo"), _num(side, "side"), n, _num(ux, "ux"), _num(uz, "uz"),
          _num(tan_e, "tan_e"), _ptr(g), g.shape[0], _ptr(out), JOBS)
    return out


def horizon_blocks(vals):
    """The BC4 blocks (N, 8) uint8 of a horizon slice from its float32 (n, n) heights with the bias taken off: clip(v / 4096 * 255, 0, 255), 4 x 4 blocks, BC4."""
    vals = _square(vals, "horizon_blocks")
    n = vals.shape[0]
    if n % 4:
        raise TypeError(f"horizon_blocks: a side that is a multiple of 4, not {n}")
    out = np.empty(((n // 4) ** 2, 8), np.uint8)
    _call("raster_horizon", "jc3_raster_horizon_encode", _ptr(vals), n, 0.0, _ptr(out), JOBS)         # (vals - 0.0 is vals, bit for bit)
    return out


def bc4_encode_blocks(v):
    """v (N, 16) in 0..255 (taken as float32) -> (N, 8) uint8: BC4, the 8-level mode, each texel's nearest palette entry."""
    v = _c(np.asarray(v, np.float32), _F4)
    if v.ndim != 2 or v.shape[1] != 16:
        raise TypeError(f"bc4_encode_blocks: (N, 16) texels, not {v.shape}")
    out = np.empty((len(v), 8), np.uint8)
    if len(v):
        _call("raster_bc4", "jc3_raster_bc4", _ptr(v), len(v), _ptr(out), JOBS)
    return out


def bc1_encode_blocks(px):
    """px (N, 16, 3) (taken as float32) -> (N, 8) uint8: BC1, the 4-colour mode, endpoints = the extremes along the block's dominant axis. A block with a value that
    is not finite is refused (NativeError)."""
    px = _c(np.asarray(px, np.float32), _F4)
    if px.ndim != 3 or px.shape[1:] != (16, 3):
        raise TypeError(f"bc1_encode_blocks: (N, 16, 3) pixels, not {px.shape}")
    out = np.empty((len(px), 8), np.uint8)
    if len(px):
        _call("raster_bc1", "jc3_raster_bc1", _ptr(px), len(px), _ptr(out), JOBS)
    return out


# ---------------------------------------------------------------------------------------- terrain_gen_maps (the island horizon)

def island_jobs():
    """Threads for one rectangle: JC3_HORIZON_JOBS, else every core (bake_horizon bakes its slices one after the other in one process)."""
    env = os.environ.get("JC3_HORIZON_JOBS")
    return max(1, int(env)) if env else max(1, os.cpu_count() or 1)


def island_horizon(isl, ctx, raw, old, j0, j1, i0, i1, band):
    """terrain_gen_maps._horizon_rect from `old` on (the vanilla blocks decoded by the caller): the ray march over the island grid, the float32 result and its BC4
    blocks, written into `raw` (a bytearray of the slice's file). Returns (pixels raised, largest rise, blocks written)."""
    h, c, old = _block(isl.h, "island grid", (_F4,)), _c(ctx["c"], _F8), _block(old, "vanilla horizon", (_F4,))
    if h.shape != (isl.nz, isl.n) or old.shape != (j1 - j0, i1 - i0):
        raise TypeError(f"island_horizon: grid {h.shape} for {isl.nz} x {isl.n} nodes, vanilla block {old.shape} for rows {j0}..{j1}, columns {i0}..{i1}")
    if not isinstance(raw, bytearray) or not isinstance(ctx["vanilla"], bytes) or len(raw) != len(ctx["vanilla"]):
        raise TypeError("island_horizon: raw is a bytearray of the vanilla file's length")
    import terrain_gen_maps
    box = np.array([_num(v, "island grid box") for v in (isl.gx0, isl.gz0, isl.gw, isl.gd, terrain_gen_maps.GRID, isl.bias)], _F8)
    sun = np.array([_num(ctx[k], k) for k in ("ux", "uz", "tan_e", "step", "hmax")], _F8)
    rect = np.array([j0, j1, i0, i1], np.int64)
    bnd = None if band is None else np.array(band, _F8)
    buf = (ctypes.c_char * len(raw)).from_buffer(raw)
    out, rise = np.zeros(2, np.int64), np.zeros(1, _F8)
    _call("raster_island_horizon", "jc3_raster_island_horizon", _ptr(h), isl.n, isl.nz, _ptr(box), _ptr(sun), int(bool(ctx["cap"])), _ptr(c), len(c), _ptr(old),
          _ptr(rect), None if bnd is None else _ptr(bnd), ctypes.addressof(buf), ctx["vanilla"], len(raw), int(ctx["row"]), _ptr(out), _ptr(rise), island_jobs())
    return int(out[0]), float(rise[0]), int(out[1])


def island_bc4(v):
    """terrain_gen_maps.bc4_encode_block: 16 float32 values 0..255 (a 4 x 4 block in row order) -> its 8 BC4 bytes."""
    v = np.asarray(v)
    if v.dtype != _F4 or v.size != 16:
        raise TypeError(f"bc4_encode_block: 16 float32 values, not {v.dtype} {v.shape}")
    v = _c(v.reshape(16), _F4)
    out = np.empty(8, np.uint8)
    _call("raster_island_horizon", "jc3_raster_island_bc4", _ptr(v), _ptr(out))
    return out.tobytes()
