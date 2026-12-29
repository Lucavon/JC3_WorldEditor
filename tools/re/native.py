"""The Rust kernels from Python: finds and loads jc3kern.dll (tools/native) and wraps its C ABI. The kernels are the implementation: nothing here falls back to
Python. Without a usable DLL the first call raises `NativeError` with what to do (`python tools/native/build.py`, docs/setup.md "Rust kernels"); a kernel that panics
or refuses its input raises `NativeError` with its text; a memory fault inside a kernel is `KernelCrash` (the process cannot be trusted any more: terrain_gen's
workers end themselves and their supervisor names the patch).

    d = native.lib()                             # the DLL, declared; NativeError when there is none
    native.call("jc3_x", d.jc3_x, ...)           # one ABI call: 0 is done, anything else raises
    native.announce()                            # one log line per run: which DLL (terrain_gen.main)
    native.kernel_digest("patch")                # the hash of the Rust sources a kind of output depends on (cache keys: srckey.py)

The modules beside this one wrap the kernels per tool: native_patch.py (terrain patches), native_nav.py (navmesh), native_raster.py (relief, filters, horizon maps,
block encoders), native_landmark.py (the landmark bake's lookup).

Reference locks: where a Python function still computes what a kernel computes (the generator's Python path builds what the kernels have not got yet: cliff folds, a
sculpted or procedural height field; the trees, the checker and the editor read the same ground rules), `crates/*/reference.lock` names the function and the hash of
its normalised AST at the time the two were proved equal. `python tools/re/native.py lock` lists the ones that changed since; `--renew` records the new hashes after
the kernel was brought in line (and the corpus proved it: tools/bench/oracle.py). Nothing at run time reads the locks: a build never hashes source for them.
`normalised_ast` is also what OP-3's cache keys use: no comments, docstrings, positions or line endings.

Faults for the tests (tools/native/parity/test_native.py): `JC3_NATIVE_FAULT=panic|crash|abort|noavx2|nodll|badabi`.

    python tools/re/native.py status             # the DLL and what it was built from; each lock's state
    python tools/re/native.py lock [--renew [KERNEL ...]]
"""
import ast
import ctypes
import glob
import hashlib
import json
import os
import sys
import weakref

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
CURRENT = os.path.join(WS, "build", "native", "current.json")
BIN = os.path.join(WS, "build", "native", "bin")
CRATES = os.path.join(WS, "tools", "native", "crates")
ABI = 6                         # jc3_core::ABI: the exports this file and the native_*.py modules declare (3: the kernels are required; 4: the patch task carries plants, audio, hard materials and the live ground; 6: the sampler takes a sculpt3d op log)
ENV_FAULT, ENV_ANNOUNCED = "JC3_NATIVE_FAULT", "JC3_NATIVE_ANNOUNCED"
FAULT_KINDS = {"panic": 1, "crash": 2, "abort": 3}
HOW = "build it with `python tools/native/build.py` (needs Rust: docs/setup.md \"Rust kernels\"), or copy build/native from a PC that has it (tools/editor/pack_pc.py)"


class NativeError(RuntimeError):
    """The kernels cannot do what was asked: no usable DLL, or a kernel refused its input or panicked. The text says which."""


class KernelCrash(RuntimeError):
    """A memory fault inside a kernel: what the process holds cannot be trusted."""


_lib = None                     # the loaded DLL
_current = {}                   # current.json of the loaded DLL


# ---------------------------------------------------------------------------------------- loading

def cpu_ok():
    """The DLL is built for x86-64-v3 and may use AVX2 from its first instruction, so this runs before it loads. numpy's own CPU table, else Windows."""
    if os.environ.get(ENV_FAULT) == "noavx2":
        return False
    try:
        from numpy._core._multiarray_umath import __cpu_features__ as f
        return all(f.get(k) for k in ("AVX2", "FMA3", "BMI", "BMI2", "F16C", "LZCNT", "MOVBE"))
    except (ImportError, AttributeError):
        return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))     # PF_AVX2_INSTRUCTIONS_AVAILABLE


def lib():
    """The loaded jc3kern DLL with its exports declared. NativeError when there is none to load."""
    if _lib is None:
        _load()
    return _lib


def _load():
    global _lib, _current
    fault = os.environ.get(ENV_FAULT, "")
    if not cpu_ok():
        raise NativeError("the Rust kernels need a CPU with AVX2 (x86-64-v3), which this one has not: the tools cannot build here")
    why = None
    for _ in range(2):                                          # (twice: a build can prune a DLL between reading current.json and loading it)
        try:
            with open(CURRENT, encoding="utf-8") as f:
                cur = json.load(f)
            path = os.path.join(BIN, cur["dll"])
        except (OSError, ValueError, KeyError):
            raise NativeError(f"the Rust kernels are missing ({os.path.relpath(CURRENT, WS)} names no DLL): {HOW}") from None
        if fault == "nodll":
            path += ".missing"
        if not os.path.exists(path):
            why = f"the kernel DLL {os.path.basename(path)} is missing"
            continue
        try:
            d = ctypes.CDLL(path)
        except OSError as e:
            why = f"the kernel DLL {os.path.basename(path)} does not load ({e})"
            continue
        d.jc3kern_abi.restype = ctypes.c_uint32
        abi = 0 if fault == "badabi" else d.jc3kern_abi()
        if abi != ABI:
            raise NativeError(f"the kernel DLL {os.path.basename(path)} has ABI {abi}, these tools want {ABI}: {HOW}")
        _declare(d)
        if fault in FAULT_KINDS:
            d.jc3kern_set_fault(FAULT_KINDS[fault])
        _lib, _current = d, cur
        return
    raise NativeError(f"{why}: {HOW}")


def _declare(d):
    i64, f64, f32, vp = ctypes.c_int64, ctypes.c_double, ctypes.c_float, ctypes.c_void_p
    i32 = ctypes.c_int32
    for name, args in (("jc3_lower_envelope", (vp, i64, i64, f32, f32, f32, i32, f64)),
                       ("jc3_h_open", (vp, vp)), ("jc3_h_relog", (vp, vp, i64, vp)),
                       ("jc3_h_sample", (vp, vp, vp, i64, vp)),
                       ("jc3_h_seabed", (vp, vp, vp, i64, vp)),
                       ("jc3_h_solid", (vp, vp, vp, vp, i64, vp, vp)), ("jc3_h_solid_resid", (vp, vp, vp, vp, i64, vp)), ("jc3_h_solid_info", (vp, vp, vp)),
                       ("jc3_noise_value", (vp, vp, vp, i64, vp)),
                       ("jc3_noise_fbm", (vp, vp, vp, i64, i32, f64, f64, vp)),
                       ("jc3_math", (i32, vp, vp, i64, vp)),
                       ("jc3_sum_f64", (vp, i64, i64, vp)),
                       ("jc3_sum_f32", (vp, i64, i64, vp)),
                       ("jc3_zlib_compress", (vp, i64, vp, i64, i32, vp))):
        fn = getattr(d, name)
        fn.argtypes, fn.restype = args, i32
    d.jc3_h_close.argtypes, d.jc3_h_close.restype = (vp,), None
    d.jc3kern_last_error.argtypes, d.jc3kern_last_error.restype = (vp, ctypes.c_size_t), ctypes.c_size_t
    d.jc3_zlib_version.argtypes, d.jc3_zlib_version.restype = (vp, ctypes.c_size_t), ctypes.c_size_t
    d.jc3kern_set_fault.argtypes, d.jc3kern_set_fault.restype = (i32,), None


def last_error():
    buf = ctypes.create_string_buffer(2000)
    n = _lib.jc3kern_last_error(buf, len(buf))
    return buf.raw[:min(n, len(buf))].decode("utf-8", "replace")


def call(what, fn, *args):
    """One ABI call that answers with a code: 0 is done. A memory fault is KernelCrash; any other code is NativeError with the kernel's text (1: it panicked,
    2: it refused the input, 3: bad input, 4: io)."""
    try:
        code = fn(*args)
    except OSError as e:                                        # (ctypes catches a memory fault in a foreign call)
        raise KernelCrash(f"kernel {what}: {e}") from None
    if code:
        raise NativeError(f"kernel {what} " + ("panicked" if code == 1 else "refused" if code == 2 else f"failed (code {code})") + f": {last_error()}")


def reset():
    """Forget the loaded state (tests of the loader, in one process)."""
    global _lib, _current
    _lib, _current = None, {}


def announce():
    """The one log line per run saying which DLL builds it. Spawned workers inherit the fact that it was said, and stay quiet."""
    if os.environ.get(ENV_ANNOUNCED):
        return
    lib()
    print("native: " + _current["dll"], flush=True)
    os.environ[ENV_ANNOUNCED] = "1"


def kernel_digest(component):
    """The hash of the Rust sources that `component` ("core", "patch", "nav", "raster", "landmark") of the loaded DLL was built from (tools/native/build.py
    `COMPONENTS`): what a cache key or a step stamp holds of the kernels (srckey.py). It names the DLL that is loaded, not the sources on disk."""
    cur = _current
    if _lib is None:                                            # (a builder that only stamps its steps does not load the DLL for it)
        try:
            with open(CURRENT, encoding="utf-8") as f:
                cur = json.load(f)
        except (OSError, ValueError):
            raise NativeError(f"the Rust kernels are missing ({os.path.relpath(CURRENT, WS)}): {HOW}") from None
    try:
        return cur["sources"][component]
    except KeyError:
        raise NativeError(f"{os.path.relpath(CURRENT, WS)} has no source hash for {component!r} (a DLL from before the kernels became required): {HOW}") from None


# ---------------------------------------------------------------------------------------- the reference locks

def _strip_docstrings(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                node.body = node.body[1:] or [ast.Pass()]
    return tree


def parse(source):
    """The AST of Python source (text or bytes), docstrings gone. Line endings cannot matter: they are normalised first."""
    if isinstance(source, str):
        source = source.encode("utf-8")
    return _strip_docstrings(ast.parse(source.replace(b"\r\n", b"\n").replace(b"\r", b"\n")))


def normalised_ast(node):
    """The normal form of an AST node or of Python source: no comments, docstrings, positions or line endings. Equal forms compile to the same behaviour."""
    if isinstance(node, (str, bytes)):
        node = parse(node)
    return ast.dump(node, annotate_fields=False, include_attributes=False)


def source_digest(path):
    """sha1 of a whole source file's normal form (OP-3's cache keys)."""
    with open(path, "rb") as f:
        return hashlib.sha1(normalised_ast(f.read()).encode()).hexdigest()


_trees = {}


def _tree(rel):
    if rel not in _trees:
        with open(os.path.join(WS, *rel.split("/")), "rb") as f:
            _trees[rel] = parse(f.read())
    return _trees[rel]


def _function(tree, qualname):
    body = tree.body
    node = None
    for part in qualname.split("."):
        node = next((n for n in body if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == part), None)
        if node is None:
            return None
        body = node.body
    return node


def _constant(tree, name):
    for n in tree.body:
        if isinstance(n, ast.Assign) and any(name in [t.id for t in ast.walk(target) if isinstance(t, ast.Name)] for target in n.targets):
            return n
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == name:
            return n
    return None


def kernel_hash(sources):
    """The hash a `reference.lock` records: sources = [{"file": workspace-relative, "functions": ["Class.method", ...], "constants": [...]}, ...]. A name that is gone
    hashes as missing, so renaming a function the lock names shows too."""
    h = hashlib.sha1()
    for s in sources:
        tree = _tree(s["file"])
        for q in s.get("functions", ()):
            node = _function(tree, q)
            h.update(f"{s['file']}:{q}\n".encode() + (normalised_ast(node) if node is not None else "missing").encode() + b"\n")
        for c in s.get("constants", ()):
            node = _constant(tree, c)
            h.update(f"{s['file']}={c}\n".encode() + (normalised_ast(node) if node is not None else "missing").encode() + b"\n")
    return h.hexdigest()


def locks():
    """{lock file: its JSON} of every crate that has Python beside it."""
    out = {}
    for p in sorted(glob.glob(os.path.join(CRATES, "*", "reference.lock"))):
        with open(p, encoding="utf-8") as f:
            out[p] = json.load(f)
    return out


def stale_locks():
    """[kernel] whose Python functions are not the ones its lock was made for (tools/native/parity/test_native.py fails on any)."""
    out = []
    for lock in locks().values():
        for k, ref in lock["kernels"].items():
            try:
                if kernel_hash(ref["sources"]) != ref.get("hash"):
                    out.append(k)
            except (OSError, SyntaxError):
                out.append(k)
    return sorted(out)


# ---------------------------------------------------------------------------------------- kernels

_F4 = np.dtype("<f4")
_F8 = np.dtype("<f8")


def lower_envelope(H, a1, a2, a5, rounds, col0):
    """The chamfer lower envelope of earth_vec.lower_envelope on H in place: a C-order float32 block, the three float32 steps, the global column of column 0."""
    fl = H.flags
    if H.dtype != _F4 or H.ndim != 2 or not (fl.c_contiguous and fl.aligned and fl.writeable):
        raise TypeError(f"lower_envelope: a writeable C-order float32 block, not {H.dtype} {H.shape}")
    r, c = H.shape
    call("lower_envelope", lib().jc3_lower_envelope, H.ctypes.data, r, c, float(a1), float(a2), float(a5), int(rounds), float(col0))


def _contiguous(a, dtype):
    return np.asarray(a, dtype, order="C")


class _HParams(ctypes.Structure):
    _fields_ = [("grid_kind", ctypes.c_int32), ("lowers", ctypes.c_int32), ("grid", ctypes.c_void_p), ("rows", ctypes.c_int64), ("cols", ctypes.c_int64),
                ("path", ctypes.c_char_p), ("sea", ctypes.c_double), ("x0", ctypes.c_double), ("z0", ctypes.c_double), ("w", ctypes.c_double),
                ("d", ctypes.c_double), ("fade", ctypes.c_double), ("base_grid", ctypes.c_void_p), ("base_rows", ctypes.c_int64), ("base_cols", ctypes.c_int64),
                ("hf", ctypes.c_void_p), ("maps_x", ctypes.c_double), ("maps_z", ctypes.c_double),
                ("sculpt_stack", ctypes.c_void_p), ("sculpt_n", ctypes.c_int64), ("sculpt_index", ctypes.c_void_p), ("sculpt_rows", ctypes.c_int64), ("sculpt_cols", ctypes.c_int64),
                ("sculpt_x0", ctypes.c_double), ("sculpt_z0", ctypes.c_double), ("sculpt_lo", ctypes.c_double), ("sculpt_hi", ctypes.c_double),
                ("noise", ctypes.c_void_p), ("island_cx", ctypes.c_double), ("island_cz", ctypes.c_double), ("island_radius", ctypes.c_double), ("island_peak", ctypes.c_double),
                ("island_sea", ctypes.c_double), ("spike", ctypes.c_double), ("spike_sigma", ctypes.c_double), ("spike_x", ctypes.c_double), ("spike_z", ctypes.c_double),
                ("n_rasters", ctypes.c_int64), ("rasters", ctypes.c_void_p), ("n_lines", ctypes.c_int64), ("lines", ctypes.c_void_p),
                ("s3d_log", ctypes.c_void_p), ("s3d_log_len", ctypes.c_int64), ("s3d_vs", ctypes.c_double)]


class _FoldRaster(ctypes.Structure):
    _fields_ = [("x0", ctypes.c_double), ("z0", ctypes.c_double), ("nx", ctypes.c_int64), ("nz", ctypes.c_int64), ("d", ctypes.c_void_p), ("top", ctypes.c_void_p)]


class _FoldLine(ctypes.Structure):
    _fields_ = [("bbox", ctypes.c_double * 4), ("w", ctypes.c_double), ("n", ctypes.c_int64), ("c", ctypes.c_void_p)]


def supports_h(H):
    """True when H is what the Rust sampler reads: a heightmap island (with or without a sculpt layer), the procedural Island, or a CliffField over one of them."""
    if type(H).__name__ == "Sculpt3dField":
        H = H.base
    if type(H).__name__ == "CliffField":
        H = H.base
    return type(H).__name__ in ("HeightmapIsland", "Island")


class _Open:
    """An open kernel handle and what it reads (`keep`, the caller's arrays), for `users` HSamplers; closed with the last one. Opening a sculpted ground replays its
    log, which takes seconds: every HSampler over the same log and heights shares one handle (the field and its patch worker, the near and the far pass), and the
    last one stays open for the next log over those heights (`jc3_h_relog`: an edit adds a stroke or takes one off) until `forget`."""
    sculpted = weakref.WeakSet()
    last = None

    def __init__(self, d, p, plain, log, arrays, keep):
        self.h, self.plain, self.log, self.arrays, self.keep, self.users = ctypes.c_void_p(), plain, log, arrays, keep, 0
        call("jc3_h_open", d.jc3_h_open, ctypes.byref(p), ctypes.byref(self.h))

    @classmethod
    def of(cls, d, p, plain, log, arrays, keep):
        if not log:
            return cls(d, p, plain, log, arrays, keep)
        same = lambda a, b: a is b or (a.shape == b.shape and a.dtype == b.dtype and (a.ctypes.data == b.ctypes.data or np.array_equal(a, b)))      # noqa: E731
        near = [o for o in list(cls.sculpted) if o.h and o.plain == plain and len(o.arrays) == len(arrays) and all(map(same, o.arrays, arrays))]
        got = next((o for o in near if o.log == log), None)
        if got is None and cls.last in near and not cls.last.users and cls.last.relog(d, log):
            got = cls.last
        if got is None:
            cls.last = None                                    # (closed before the next one grows)
            got = cls(d, p, plain, log, arrays, keep)
            cls.sculpted.add(got)
        cls.last = got
        return got

    def relog(self, d, log):
        """Give the handle this log; False = it cannot take it (then it is closed when an error left it halfway)."""
        done = ctypes.c_int32()
        try:
            call("jc3_h_relog", d.jc3_h_relog, self.h, ctypes.c_char_p(log), ctypes.c_int64(len(log)), ctypes.byref(done))
        except NativeError:                                    # (the log's own error: a fresh replay says it)
            self.close()
            return False
        if done.value:
            self.log = log
        return bool(done.value)

    def close(self):
        if self.h:
            _lib.jc3_h_close(self.h)
            self.h = ctypes.c_void_p()

    __del__ = close


def forget():
    """Close the sculpted ground kept for the next log when nobody uses it (it may map a heightmap the build wants to replace)."""
    _Open.last = None


class HSampler:
    """Rust's H(x, z) over a terrain_gen.HeightmapIsland or Island (`supports_h`). It reads the island's own arrays, which it keeps alive. `use_path`: map the `.npy` itself instead of
    reading Python's map (only for an island with a mapped file)."""

    def __init__(self, H, use_path=False):
        import hm_window
        import worldlayout
        self._h, self._k = ctypes.c_void_p(), None
        d = lib()
        self._file = None                                      # a mapped heightmap: its file and the live nodes laid over it (compared in place of its heights)
        self._folds = None
        fold = None
        s3 = None
        if type(H).__name__ == "Sculpt3dField":                 # S3D: a sculpt3d layer's op log, replayed by the kernel (terrain_sculpt3d.py)
            s3, H = H, H.base
        if type(H).__name__ == "CliffField":
            fold, H = H.fold, H.base
        self._fold = fold
        self._s3d = s3.log.encode("utf-8") if s3 is not None else None
        self._s3d_vs = s3.vs if s3 is not None else 0.0
        self._hf = _contiguous(H.hf, _F4)
        if type(H).__name__ == "Island":
            import terrain_gen
            self._noise = _contiguous(H.n.t, _F8)
            p = _HParams(grid_kind=3, x0=H.x0, z0=H.z0, w=H.w, d=H.d, lowers=int(H.lowers), maps_x=worldlayout.VANILLA_MAPS[0], maps_z=worldlayout.VANILLA_MAPS[1],
                         hf=self._hf.ctypes.data, noise=self._noise.ctypes.data, island_cx=H.cx, island_cz=H.cz, island_radius=H.radius, island_peak=H.peak, island_sea=terrain_gen.SEA,
                         spike=H.spike, spike_sigma=H.spike_sigma, spike_x=H.spike_at[0], spike_z=H.spike_at[1])
            self._open(d, p)
            return
        hm = H.hm
        p = _HParams(sea=getattr(hm, "sea", 0.0), x0=H.x0, z0=H.z0, w=H.w, d=H.d, fade=H.fade, lowers=int(H.lowers), maps_x=worldlayout.VANILLA_MAPS[0], maps_z=worldlayout.VANILLA_MAPS[1])
        p.rows, p.cols = hm.shape
        if isinstance(hm, hm_window.Flipped):
            if use_path:
                p.grid_kind, p.path = 2, os.path.abspath(hm.path).encode("utf-8")
            else:
                st = os.stat(hm.path)
                self._file = os.path.abspath(hm.path), st.st_mtime_ns, st.st_size, getattr(hm, "live", None)
                self._grid = np.asarray(hm._view[::-1])          # file order: the map itself, no copy
                if self._grid.dtype != _F4 or not self._grid.flags.c_contiguous:       # the kernel reads rows * cols float32 from the pointer; Python's map takes any order and dtype
                    raise NativeError(f"mapped heightmap of dtype {self._grid.dtype}, C order {bool(self._grid.flags.c_contiguous)}: the sampler takes C-order float32")
                p.grid_kind, p.grid = 1, self._grid.ctypes.data
        else:
            self._grid = _contiguous(hm, _F8)
            p.grid_kind, p.grid = 0, self._grid.ctypes.data
        p.hf = self._hf.ctypes.data
        if H.base_grid is not None:
            self._base = _contiguous(H.base_grid, _F8)
            p.base_grid, (p.base_rows, p.base_cols) = self._base.ctypes.data, self._base.shape
        s = getattr(H, "sculpt", None)
        if s is not None and H.base != "vanilla":              # (a base "vanilla" source returns before the delta; the bake's source reader has no such layer)
            import terrain_gen
            import terrain_sculpt
            self._sculpt = _contiguous(s.stack, _F4), _contiguous(s.index, np.dtype("<i4"))
            p.sculpt_stack, p.sculpt_n, p.sculpt_index = self._sculpt[0].ctypes.data, len(s.stack), self._sculpt[1].ctypes.data
            p.sculpt_rows, p.sculpt_cols = s.index.shape
            p.sculpt_x0, p.sculpt_z0, p.sculpt_lo, p.sculpt_hi = s.x0, s.z0, terrain_gen.SEA + terrain_sculpt.LIMITS[0], terrain_gen.SEA + terrain_sculpt.LIMITS[1]
        self._open(d, p)

    def _open(self, d, p):
        if self._fold is not None and self._fold.rasters:              # terrain_carve.FoldField's arrays, which the kernel reads while this sampler is open
            f = self._fold
            ds = [_contiguous(r["D"], _F8) for r in f.rasters]
            tops = [_contiguous(t, _F8) for t in f.tops]
            cs = [_contiguous(c.C, _F8) for c in f.cliffs]
            rs = (_FoldRaster * len(ds))(*[_FoldRaster(x0=r["x0"], z0=r["z0"], nx=r["nx"], nz=r["nz"], d=a.ctypes.data, top=t.ctypes.data) for r, a, t in zip(f.rasters, ds, tops)])
            ls = (_FoldLine * len(cs))(*[_FoldLine(bbox=tuple(c.box), w=c.W, n=len(a), c=a.ctypes.data) for c, a in zip(f.cliffs, cs)])
            self._folds = (ds, tops, cs, rs, ls)
            p.n_rasters, p.rasters, p.n_lines, p.lines = len(ds), ctypes.addressof(rs), len(cs), ctypes.addressof(ls)
        if self._s3d:                                                  # S3D: the kernel replays the log once per sampler
            p.s3d_log, p.s3d_log_len, p.s3d_vs = ctypes.cast(ctypes.c_char_p(self._s3d), ctypes.c_void_p), len(self._s3d), self._s3d_vs
        f = self._folds
        plain = [getattr(p, n) for n, t in p._fields_ if t is not ctypes.c_void_p and n != "s3d_log_len"], self._file
        arrays = [self._hf] + [getattr(self, n) for n in ("_noise", "_base") if hasattr(self, n)] + list(getattr(self, "_sculpt", ()))
        if self._file is None and hasattr(self, "_grid"):
            arrays.append(self._grid)
        if f is not None:
            plain += ([(r.x0, r.z0, r.nx, r.nz) for r in f[3]], [(tuple(r.bbox), r.w, r.n) for r in f[4]])
            arrays += f[0] + f[1] + f[2]
        self._k = _Open.of(d, p, plain, self._s3d, arrays, (arrays, f, getattr(self, "_grid", None)))
        self._k.users += 1
        self._h = self._k.h

    def _run(self, what, fn, x, z):
        x, z = np.broadcast_arrays(_contiguous(x, _F8), _contiguous(z, _F8))
        x, z = np.ascontiguousarray(x), np.ascontiguousarray(z)
        out = np.empty(x.shape, _F8)
        call(what, fn, self._h, x.ctypes.data, z.ctypes.data, x.size, out.ctypes.data)
        return out

    def __call__(self, x, z):
        return self._run("h_sample", _lib.jc3_h_sample, x, z)

    def seabed(self, x, z):
        return self._run("h_seabed", _lib.jc3_h_seabed, x, z)

    def solid(self, P):
        """S3D: the sculpted solid at the points P (n x 3 world): (signed distance m, negative = rock; does a change reach the column)."""
        P = np.ascontiguousarray(np.asarray(P, _F8).reshape(-1, 3))
        x, y, z = (np.ascontiguousarray(P[:, k]) for k in range(3))
        dist, ch = np.empty(len(P), _F8), np.empty(len(P), np.uint8)
        call("h_solid", _lib.jc3_h_solid, self._h, x.ctypes.data, y.ctypes.data, z.ctypes.data, len(P), dist.ctypes.data, ch.ctypes.data)
        return dist, ch.astype(bool)

    def solid_resid(self, P):
        """S3D: the distance (m) of the points P (n x 3 world) from the sculpted surface by the writer's rule (`jc3_core::solid::resid_far`: the nearest
        crossing among 26 + 2 rays, up to `RESID_REACH` 12 m, which it returns when none is within it)."""
        P = np.ascontiguousarray(np.asarray(P, _F8).reshape(-1, 3))
        x, y, z = (np.ascontiguousarray(P[:, k]) for k in range(3))
        out = np.empty(len(P), _F8)
        call("h_solid_resid", _lib.jc3_h_solid_resid, self._h, x.ctypes.data, y.ctypes.data, z.ctypes.data, len(P), out.ctypes.data)
        return out

    def solid_info(self):
        """S3D: (strokes replayed, -1 without a solid; world box (x0, y0, z0, x1, y1, z1), NaN without a change)."""
        n, b = ctypes.c_int64(), np.empty(6, _F8)
        call("h_solid_info", _lib.jc3_h_solid_info, self._h, ctypes.byref(n), b.ctypes.data)
        return n.value, b

    def close(self):
        if self._k is not None:
            self._k.users -= 1
        self._h, self._k = ctypes.c_void_p(), None

    __del__ = close


def noise_value(noise, x, z):
    """Rust's noise.value(x, z). `noise` = a terrain_gen.Noise."""
    x, z = _contiguous(x, _F8), _contiguous(z, _F8)
    out = np.empty(x.shape, _F8)
    call("noise_value", lib().jc3_noise_value, noise.t.ctypes.data, x.ctypes.data, z.ctypes.data, x.size, out.ctypes.data)
    return out


def noise_fbm(noise, x, z, octaves=6, lac=2.0, gain=0.5):
    """Rust's noise.fbm(x, z, octaves, lac, gain)."""
    x, z = _contiguous(x, _F8), _contiguous(z, _F8)
    out = np.empty(x.shape, _F8)
    call("noise_fbm", lib().jc3_noise_fbm, noise.t.ctypes.data, x.ctypes.data, z.ctypes.data, x.size, int(octaves), float(lac), float(gain), out.ctypes.data)
    return out


def math_op(op, a, b=None):
    """One of the kernels' math functions on arrays, by number (crates/kern jc3_math)."""
    a = _contiguous(a, _F8)
    b = None if b is None else _contiguous(b, _F8)
    out = np.empty(a.shape, _F8)
    call("math", lib().jc3_math, op, a.ctypes.data, None if b is None else b.ctypes.data, a.size, out.ctypes.data)
    return out


def np_sum(a):
    """Rust's a.sum(-1) of a 2-D float32 or float64 array."""
    a = np.ascontiguousarray(a)
    r, c = a.shape
    out = np.empty(r, a.dtype)
    d = lib()
    call("sum", d.jc3_sum_f32 if a.dtype == _F4 else d.jc3_sum_f64, a.ctypes.data, r, c, out.ctypes.data)
    return out


def zlib_compress(data, level=9):
    """Rust's zlib.compress(data, level), through libz-sys."""
    n = len(data)
    cap = n + (n >> 12) + (n >> 14) + (n >> 25) + 64
    out = ctypes.create_string_buffer(cap)
    written = ctypes.c_int64()
    src = (ctypes.c_char * n).from_buffer_copy(data) if n else None
    call("zlib", lib().jc3_zlib_compress, src, n, out, cap, level, ctypes.byref(written))
    return out.raw[:written.value]


def zlib_version():
    buf = ctypes.create_string_buffer(64)
    n = lib().jc3_zlib_version(buf, len(buf))
    return buf.raw[:n].decode()


# ---------------------------------------------------------------------------------------- command line

def _cmd_status():
    print("cpu x86-64-v3:", cpu_ok())
    try:
        lib()
    except NativeError as e:
        print("dll:", e)
        return 1
    print("dll:", _current.get("dll"))
    print("abi:", ABI, " zlib:", zlib_version(), " rustc:", _current.get("rustc", "?"), " built:", _current.get("built", "?"))
    for k, v in sorted(_current.get("sources", {}).items()):
        print(f"  sources of {k}: {v}")
    stale = stale_locks()
    print("locks:", "all in date" if not stale else "Python changed beside " + ", ".join(stale) + " (python tools/re/native.py lock)")
    return 0


def _cmd_lock(args):
    """Compares every lock with the source; `--renew [KERNEL ...]` writes the hashes of the named kernels (all without names). Only once the kernel does what the
    Python now does (the corpus: tools/bench/oracle.py)."""
    renew = "--renew" in args
    names = {a for a in args if a != "--renew"}
    bad = 0
    for path, lock in locks().items():
        changed = False
        for k, ref in lock["kernels"].items():
            h = kernel_hash(ref["sources"])
            if h == ref.get("hash"):
                print(f"{k}: in date")
            elif renew and (not names or k in names):
                print(f"{k}: renewed {ref.get('hash', '-')[:12]} -> {h[:12]}")
                ref["hash"] = h
                changed = True
            else:
                print(f"{k}: PYTHON CHANGED ({os.path.relpath(path, WS)} has {ref.get('hash', '-')[:12]}, the source is {h[:12]})")
                bad += 1
        if changed:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                json.dump(lock, f, indent=1)
                f.write("\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    if sys.argv[1:2] == ["status"]:
        sys.exit(_cmd_status())
    if sys.argv[1:2] == ["lock"]:
        sys.exit(_cmd_lock(sys.argv[2:]))
    print(__doc__)
    sys.exit(2)
