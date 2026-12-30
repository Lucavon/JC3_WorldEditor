"""The Rust patch pipeline (tools/native/crates/kern: patch.rs, whole.rs, coastwin.rs, tex.rs over the texel, surface, mesher, buffers and patch crates): how terrain
patches are built. The kernels are the implementation; this module prepares their inputs and reads their answers.

`whole_build(a, lod, px, pz, H, split)` / `RunSide` (the queue of the one process) build a patch in one Rust call: geometry, coast windows, texel classes, buffers, collision,
atlas textures and the ADF file, with the ladder of simpler meshes for ground too steep for the layer's mesh. What is Python's for good is done here first: the cache key and
the climate scope (terrain_gen), the trees, the far forest, the LOD 9 small plants and the audio block (encoded with `avadf` and handed over as bytes), the rungs of the ladder
as data, the file's header values. `material(a, lod, px, pz, H, box)` is the same call for the live ground (terrain_gen.patch_material): the LOD 9 duplex and normal, no file.

A height field the kernels' sampler does not read (`unsupported`: a test's own class) is native.NativeError. When a kernel refuses a patch (a mesh guard on the last rung of the ladder, a
table it cannot hold) the patch fails with the kernel's text (SystemExit, as a guard of the generator does); a panic is native.NativeError; a memory fault is native.KernelCrash. The
checker and the vanilla painter ask for the 4-key limit (`limit_cell_keys`).

The shared tables of the texel kernel are built once per worker from `H` (`_ctx_arrays`) and sent as one image; the climate raster is the mapped `zones.npy` itself.

What happened to each patch is told by `job_begin()` / `job_end()` (terrain_gen._job adds it to the log line: `native=full` or `native=py(reason)`).
"""
import ctypes
import io
import json
import math
import os
import re
import struct
import threading
import time
import weakref

import numpy as np

import native

CLASSES = ["sea", "beach", "flat", "mid", "rock", "forest", "shore", "shore2", "gravel", "yard", "pad", "road"]
CLASS_INDEX = {c: i for i, c in enumerate(CLASSES)}
ZONE_CLASSES = ("flat", "mid", "rock", "forest", "beach", "shore", "shore2", "gravel")
SHAPES = {"rect": 0, "rounded": 1, "ellipse": 2, "hexagon": 3}
NAN = float("nan")

class Unsupported(Exception):
    """This patch (or this run) holds something the kernels have not got: the generator's Python builds it. The text is the reason."""


# ------------------------------------------------------------------------------------------------------- the ABI structures

_vp, _i32, _i64, _f64 = ctypes.c_void_p, ctypes.c_int32, ctypes.c_int64, ctypes.c_double


class _WorkerCfg(ctypes.Structure):
    _fields_ = [("world_box", _f64 * 4), ("tan_from", _f64), ("tan_to", _f64), ("fans", _i32), ("forest", _i32), ("soft", _i32), ("_pad", _i32),
                ("template", _vp), ("template_len", _i64), ("ctx", _vp), ("ctx_len", _i64), ("raster", _vp), ("raster_rows", _i64), ("raster_cols", _i64)]


# ------------------------------------------------------------------------------------------------------- state

_state = {"key": None, "worker": None}
_job = {"calls": []}


def release():
    """Close this process's patch worker (its tables and the height field it holds, which may map a baked heightmap: a file Windows then
    cannot replace); the next patch opens it again. The live terrain worker calls it before a settle replaces the build's files
    (lt_live.py `roads_release`)."""
    close_worker()
    native.forget()


def close_worker():
    """Close the patch worker alone: its height field is about to be replaced by the next state of the same ground (`native._Open` keeps the sculpt for it)."""
    w = _state["worker"]
    _state["key"], _state["worker"] = None, None
    if w is not None and not isinstance(w, Exception):
        w.close()


def job_begin():
    _job["calls"] = []


def job_end():
    """Who built the patch just made, as a log token: `native=full` when the kernels did (after N rungs of the ladder that a guard refused), else `native=py(reasons)`:
    what it holds that the kernels have not got."""
    if not _job["calls"]:
        return ""
    calls = _job["calls"]
    reasons = [r for ok, r in calls if not ok]
    if calls[-1][0]:
        return " native=full" + (f"(after {len(reasons)} refused: {_short(reasons[0])})" if reasons else "")
    return " native=py(" + "; ".join(sorted({_short(r) for r in reasons})) + ")"


def _short(reason):
    """A reason as one token of the log line: no spaces, no parentheses or semicolons (job_end and the tallies split on them)."""
    return re.sub(r"[();]", "", reason.replace("\n", " ").replace("\r", " "))[:160].replace(" ", "_")


def _note(ok, reason=""):
    _job["calls"].append((ok, reason))


# ------------------------------------------------------------------------------------------------------- the shared tables

def _pals(pals):
    """[(None | [(material, p, albedo) ...]) ...] -> (ptr, mat, logp): a palette is absent when it is None or empty (Python's `if not vs`)."""
    ptr, mat, logp = [0], [], []
    for p in pals:
        for m, pr, _a in (p or []):
            mat.append(int(m))
            logp.append(math.log(pr))
        ptr.append(len(mat))
    return np.array(ptr, np.int64), np.array(mat, np.int64), np.array(logp, np.float64)


def _ctx_arrays(tg, H, forest, soft):
    """(meta, arrays) of the tables of a run: what the texel kernel needs of `H`, `apply_style`'s tables, the sites, waters, climate and paint
    (crates/texel/src/seamio.rs `CtxTables` reads them)."""
    seed = H.seed
    meta = {"forest": int(forest), "soft": int(soft)}
    arrays = {}
    sites, waters, coast, boxes = (getattr(H, n, None) for n in ("sites", "waters", "coast", "coast_boxes"))
    climate, paint = getattr(H, "climate", None), getattr(H, "paint", None)
    arrays["consts"] = np.array([tg.SEA, tg.TREELINE[0], tg.TREELINE[1], tg.VARIANT_SCALES[0], tg.VARIANT_SCALES[1], tg.VARIANT_STRENGTH,
                                 coast.reach if coast is not None else NAN], np.float64)
    arrays["n101"], arrays["n202"] = tg._noise(seed + 101).t, tg._noise(seed + 202).t
    if coast is not None:                                   # RS-9: the levels of the two Coast objects, for the Rust coast windows
        arrays["coast_cfg"] = np.array([coast.level, boxes.level if boxes is not None else NAN], np.float64)
    arrays["class_mat"] = np.array([tg.MAT[c] for c in CLASSES], np.int64)
    arrays["pal_ptr"], arrays["pal_mat"], arrays["pal_logp"] = _pals([tg.VARIANTS.get(c) for c in CLASSES])
    if getattr(H, "solid", None) is not None:               # the rock on sculpted faces: crates/texel/src/kernel.rs `RockTables`
        arrays["rock_kinds"] = np.array([tg.living(m) + 2 * tg.is_rock(m) for m in range(1024)], np.uint8)
        arrays["rock_mat"] = np.array([[*r[0], *r[1]] if r else [-1] * 12 for r in tg.rock_rules(climate)], np.int64).ravel()
    meta.update(has_sites=int(sites is not None), has_waters=int(waters is not None), has_coast=int(coast is not None), has_boxes=int(boxes is not None),
                has_climate=int(climate is not None), has_paint=int(paint is not None))
    if sites is not None:
        sf, si = [], []
        for s in sites.sites:
            shape = s.get("shape", "rect")
            sf.append([s["x"], s["z"], s.get("yaw", 0.0), s["length"], s["width"], s.get("clear", 20.0), float(s.get("corner", 0.25))])
            si.append([SHAPES[shape] if "shape" in s else 0, int(s.get("surface") == "asphalt"), int(s.get("surface") == "gravel")])
        arrays["site_f"] = np.array(sf, np.float64).reshape(-1, 7)
        arrays["site_i"] = np.array(si, np.int64).reshape(-1, 3)
        cf, ci, pts, flat = [], [], [], []
        for n, k in enumerate(sites.corridors):
            flat += [[n, *e] for e in k.get("flat", ())]
            cf.append([k["clear"], k.get("half", NAN), k.get("road_half", NAN), k["ramp"] if "ramp" in k else NAN])
            ci.append([int(k.get("pad", True)), int(k.get("yard", True)), len(k["P"])])
            pts.append(np.asarray(k["P"], np.float64))
        arrays["cor_f"] = np.array(cf, np.float64).reshape(-1, 4)
        arrays["cor_i"] = np.array(ci, np.int64).reshape(-1, 3)
        arrays["cor_flat"] = np.array(flat, np.float64).reshape(-1, 5)
        arrays["cor_pts"] = np.concatenate(pts).reshape(-1, 2) if pts else np.zeros((0, 2))
    if waters is not None:
        arrays["waters"] = np.array(waters.boxes, np.float64).reshape(-1, 5)
    if climate is not None:
        nz = climate.nz
        meta["nz"] = nz
        meta["has_bank"], meta["has_bed"] = int(climate.has_bank), int(climate.has_bed)
        arrays["cl_f"] = np.stack([climate.tl_lo, climate.tl_hi, climate.fo_lo, climate.fo_hi, climate.canopy]).astype(np.float64)
        slots = []
        for z in climate.zones:
            slots += [z.variants[c] if c in ZONE_CLASSES else None for c in CLASSES] + [z.bank, z.bed]
        arrays["zp_ptr"], arrays["zp_mat"], arrays["zp_logp"] = _pals(slots)
        arrays["cl_q"] = np.asarray(climate._q, np.float64)
        arrays["cl_fp"] = np.linspace(0.0, 1.0, len(climate._q))
        arrays["ndither"] = climate._noise.t
        r = climate.raster
        arrays["cl_geo"] = np.array([r.texel, r.ox, r.oz], np.float64)
        meta["rows"], meta["cols"] = int(r.rows), int(r.cols)
    if paint is not None:
        meta["nl"] = len(paint.layers)
        arrays["n909"] = tg._noise(seed + 909).t
        arrays["pt_geo"] = np.array([paint.x0, paint.z0], np.float64)
        pf, pi, index, tiles, gmat, gw, gtot = [], [], [], [], [], [], []
        for k, L in enumerate(paint.layers):
            st = paint._stacks[k]
            pf.append([L["slope"][0], L["slope"][1], L["height"][0], L["height"][1], paint.veg(k)["canopy"]])
            is_class = bool(L.get("class"))
            row = [0 if is_class else 1, CLASS_INDEX[L["class"]] if is_class else 0, int(st is not None), 0, 0, 0, 0, 0, len(gmat)]
            if st is not None:
                rows, cols = st["index"].shape
                row[3:8] = [st["i0"], st["j0"], rows, cols, len(st["stack"])]
                index.append(st["index"].astype(np.int32).ravel())
                tiles.append(st["stack"].ravel())
            gtot.append(sum(wt for _, wt in L["ground"]) if not is_class else 0.0)        # CPython's own sum (compensated): the kernel takes the total as it is
            for m, wt in (L["ground"] if not is_class else []):
                gmat.append(int(m))
                gw.append(float(wt))
            pi.append(row + [len(gmat)])
        arrays["pt_f"] = np.array(pf, np.float64).reshape(-1, 5)
        arrays["pt_i"] = np.array(pi, np.int64).reshape(-1, 10)
        arrays["pt_index"] = np.concatenate(index) if index else np.zeros(0, np.int32)
        arrays["pt_tiles"] = np.concatenate(tiles) if tiles else np.zeros(0, np.uint8)
        arrays["pt_gmat"], arrays["pt_gw"], arrays["pt_gtot"] = np.array(gmat, np.int64), np.array(gw, np.float64), np.array(gtot, np.float64)
    meta["ns"] = len(sites.sites) if sites is not None else 0
    meta["nk"] = len(sites.corridors) if sites is not None else 0
    return meta, arrays


def _seam_image(meta, arrays):
    """The tables as one image, as `jc3_core::seam::Case::from_bytes` reads it: magic, the entry count, then per entry its name and its bytes (a `.npy` image per
    array; `__meta__` is JSON)."""
    entries = [("__meta__", json.dumps(meta).encode())]
    for k, a in arrays.items():
        b = io.BytesIO()
        np.save(b, np.ascontiguousarray(a), allow_pickle=False)
        entries.append((k, b.getvalue()))
    out = [b"JC3SEAM1", struct.pack("<I", len(entries))]
    for k, v in entries:
        n = k.encode()
        out += [struct.pack("<I", len(n)), n, struct.pack("<Q", len(v)), v]
    return b"".join(out)


def _style_fingerprint(tg):
    """What `apply_style` leaves in the module that the texel tables hold."""
    return repr((tg.MAT, tg.VARIANTS, tg.TREELINE, tg.VARIANT_SCALES, tg.VARIANT_STRENGTH, tg.SEA))


# ------------------------------------------------------------------------------------------------------- the worker

class _Worker:
    def __init__(self, tg, tma, H, forest, soft):
        import terrain_physics
        import worldlayout
        lib = native.lib()
        _declare(lib)
        self.hs = native.HSampler(H)                           # the sampler (it keeps H's arrays alive)
        climate = getattr(H, "climate", None)
        self.keep = []
        cfg = _WorkerCfg()
        cfg.world_box[:] = list(worldlayout.world_box())
        cfg.tan_from, cfg.tan_to = math.tan(math.radians(tma.SLOPE_FROM)), math.tan(math.radians(tma.SLOPE_TO))
        cfg.fans, cfg.forest, cfg.soft = int(tma.FANS), int(forest), int(soft)
        with open(terrain_physics.PACK_TEMPLATE, "rb") as f:
            template = f.read()
        self.keep.append(template)
        cfg.template, cfg.template_len = ctypes.cast(ctypes.c_char_p(template), _vp).value, len(template)
        image = _seam_image(*_ctx_arrays(tg, H, forest, soft))
        cfg.ctx, cfg.ctx_len = ctypes.cast(ctypes.c_char_p(image), _vp).value, len(image)
        if climate is not None:
            r = climate.raster.raster
            if r.dtype != np.uint8 or r.ndim != 3 or r.shape[2] != climate.nz or not r.flags.c_contiguous:
                raise native.NativeError("the climate raster is not a C-order uint8 [rows, cols, zones] array")
            self.keep.append(r)
            cfg.raster, cfg.raster_rows, cfg.raster_cols = r.ctypes.data, r.shape[0], r.shape[1]
        self.w = _vp()
        self.tg, self.tma, self.H = tg, tma, H
        self.lib = lib
        _call("jc3_worker_open", self.hs._h, ctypes.byref(cfg), ctypes.byref(self.w))     # (the kernel decodes the image here and keeps its own tables: nothing of it is held after)
        fault = os.environ.get(native.ENV_FAULT, "")           # patch-panic | patch-crash | patch-abort: the fault starts after the worker is open, so it fires inside a patch
        if fault.startswith("patch-") and fault[6:] in native.FAULT_KINDS:
            lib.jc3kern_set_fault(native.FAULT_KINDS[fault[6:]])

    def close(self):
        w, hs = getattr(self, "w", None), getattr(self, "hs", None)      # (a worker whose open failed has neither)
        if w:
            self.lib.jc3_worker_close(w)
            self.w = _vp()
        if hs is not None:
            hs.close()
        self.H = None                                          # (this object and its `_Whole` hold each other: the field would stay until a garbage collection)

    __del__ = close


class _Refused(Exception):
    """A kernel refused this patch (code 2). The text is the kernel's."""


def _call(fn, *args):
    """One ABI call of the patch pipeline. 0: done. 2: the kernel refuses this patch (`_Refused` with its text: a guard, as the generator's own). Anything else is
    native.NativeError (a panic, bad input), a memory fault native.KernelCrash."""
    try:
        code = getattr(native.lib(), fn)(*args)
    except OSError as e:                                         # (ctypes catches a memory fault in a foreign call)
        raise native.KernelCrash(f"native {fn}: {e}") from None
    if code == 0:
        return
    msg = native.last_error()
    if code == 2:
        raise _Refused(msg[len("refused: "):] if msg.startswith("refused: ") else msg)
    raise native.NativeError(f"kernel {fn} " + ("panicked" if code == 1 else f"failed (code {code})") + f": {msg}")


def _declare(lib):
    """The exports of patch.rs and whole.rs on the loaded DLL."""
    if getattr(lib, "_patch_declared", False):
        return
    for name, args in (("jc3_worker_open", (_vp, _vp, _vp)), ("jc3_whole_config", (_vp, _vp)), ("jc3_whole_skeleton", (_vp, _i32, _vp, _i64)), ("jc3_whole_run", (_vp, _vp, _vp)),
                       ("jc3_run_open", (_vp, _i32, _vp)), ("jc3_run_submit", (_vp, _vp)), ("jc3_run_wait", (_vp, _i32, _vp)), ("jc3_done_get", (_vp, _i32, _vp, _vp)),
                       ("jc3_cell_keys", (_vp, _vp, _i64, _i64, _vp, _i64, _i64, _i32, _vp, _vp))):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, _i32
    for name in ("jc3_worker_close", "jc3_run_close", "jc3_done_close"):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = (_vp,), None
    lib.jc3_done_info.argtypes, lib.jc3_done_info.restype = (_vp, _vp), None
    lib.jc3kern_set_fault_patch.argtypes, lib.jc3kern_set_fault_patch.restype = (_i32, _i32, _i32, _i32), None
    lib._patch_declared = True


def _worker(tg, tma, H, forest, soft):
    key = (weakref.ref(H), forest, soft, _style_fingerprint(tg), tuple(id(getattr(H, n, None)) for n in ("sites", "paint", "waters", "climate", "coast", "coast_boxes")), tma.FANS)
    old = _state["key"]
    if old is not None and old[0]() is H and old[1:] == key[1:]:
        if isinstance(_state["worker"], Exception):            # the tables were refused: the same answer for every patch, without building them again
            raise _state["worker"]
        return _state["worker"]
    if _state["worker"] is not None and not isinstance(_state["worker"], Exception):
        _state["worker"].close()
    _state["key"], _state["worker"] = key, None
    try:
        w = _Worker(tg, tma, H, forest, soft)
    except _Refused as e:                                      # a table the kernels cannot hold: no patch of this run can be built
        _state["worker"] = native.NativeError(f"the terrain kernels cannot take this run's tables: {e}")
        raise _state["worker"] from None
    except native.NativeError as e:
        _state["worker"] = e
        raise
    _state["worker"] = w
    return w


# ------------------------------------------------------------------------------------------------------- what the kernels have not got

def unsupported(H):
    """What of this patch the kernels have not got ("" if they build it)."""
    if not native.supports_h(H):
        return f"height field {type(H).__name__} (the kernels' sampler takes a HeightmapIsland or the procedural Island)"
    return ""


def _hard_tables(tg, lod):
    """The hard-material path (`--hard-materials`): per class of CLASSES the colour and the duplex word of a patch of this LOD."""
    colour, code = np.zeros((len(CLASSES), 4), np.uint8), np.zeros(len(CLASSES), np.uint32)
    for k, name in enumerate(CLASSES):
        if name in tg.MAT:
            m = tg.MAT[name]
            colour[k] = (127, 127, 127, 255) if lod == 9 else (tg.lod10_tint(m) + (255,) if tg.LOD10_MATERIALS and lod == 10 else tg.ALBEDO[name] + (0,))
            code[k] = tg.mat_code(m)
    return colour, code


# ======================================================================================================= the whole patch in one call
#
# `whole_build` (a pool worker's patch, any LOD) and `RunSide` (the one process for the patches without trees) hand a task to crates/kern/src/whole.rs, which does everything
# after the climate scope: geometry, coast windows, texel classes, buffers, collision, atlas textures and the ADF file. What stays here is what is Python's for good: the cache
# key and the climate scope (terrain_gen), the trees, the forest and the other instances that are not plain buffers (encoded here with `avadf` and handed over as bytes),
# the rungs of the ladder in the order they are tried, and the header values of the file.

LADDER = (("rim", "adaptive", "rim", False), ("rim-spheres", "adaptive", "rim", True), ("vertical", "adaptive", "vertical", False),
          ("vertical-spheres", "adaptive", "vertical", True), ("uniform-grid", "uniform", "vertical", False))
_DIRS = {"vertical": 0, "slope": 1, "rim": 2}
_HEADERS = ("StreamPatchFileHeader", "StreamPatchBlockHeader")
_u32 = ctypes.c_uint32
SCOPE_LOCK = threading.RLock()  # the climate scope is module state: threads of one process take turns in it


class _WholeCfgIn(ctypes.Structure):
    _fields_ = [("ptype", _vp), ("nptype", _i64), ("proj", _vp), ("nproj", _i64), ("proj_lens", _vp), ("nlists", _i64), ("weight_max", _f64), ("grade_k", _f64),
                ("lod10_materials", _i32), ("mix_all", _i32), ("texel_miss", _f64)]


class _RungDesc(ctypes.Structure):
    _fields_ = [("kind", _i32), ("directions", _i32), ("relax", _i32), ("split_tile", _i32), ("budget", _i64), ("tol", _f64), ("grid", _i64), ("mask", _vp), ("nb", _vp * 4)]


class _PartDesc(ctypes.Structure):
    _fields_ = [("kind", _i32), ("a", _u32), ("b", _u32), ("c", _i32), ("d", _i32), ("e", _i32), ("data", _vp), ("len", _i64)]


class _TaskDesc(ctypes.Structure):
    _fields_ = [("token", ctypes.c_uint64), ("lod", _i32), ("px", _i32), ("pz", _i32), ("variant", _i32), ("ox", _f64), ("oz", _f64), ("patch_box", _f64 * 4), ("mats", _vp),
                ("nm", _i64), ("albedo", _vp), ("tinted", _i32), ("active", _vp), ("nz", _i64), ("rungs", _vp), ("nrungs", _i64), ("parts", _vp), ("nparts", _i64), ("flags", _i64),
                ("live_box", _f64 * 4), ("hard_colour", _vp), ("hard_code", _vp), ("nclasses", _i64)]


_FLAG_MATERIAL, _FLAG_LIVE_BOX, _FLAG_ROCK = 1, 2, 4                          # whole.rs


class _DoneInfo(ctypes.Structure):
    _fields_ = [("token", ctypes.c_uint64), ("code", _i32), ("rung", _i32), ("b_dropped", _i64), ("nrefused", _i64)]


class _Layout:
    """The shape of the output file for one LOD and set of blocks: the template, the kept instances (as `_write_patch` keeps them), their header values, and the skeleton."""

    def __init__(self, st, lod, forest, trees, plants, audio):
        import terrain_edit  # noqa: F401  (puts tools/adf on the path)
        from avadf import AdfFile, decode_instance
        from avadf.container import Instance
        tg = st.tg
        self.lod = lod
        adf = AdfFile.load(os.path.join(tg.TEMPLATE_DIR, tg.TEMPLATES[lod] + ".streampatch"))
        lib = adf.type_library()
        names = [lib[i.type_hash].name for i in adf.instances]
        blocks = ["TerrainPatch"] + (["PhysicsStreamPatchType"] if lod == 9 else []) + (["VegetationDataBuffer", "ForestMesh"] if lod == 12 and forest else [])
        tree_blocks = trees and lod in (10, 12)
        keep = [names.index("StreamPatchFileHeader")]
        for k, n in enumerate(names):
            if n in blocks or ((tree_blocks or plants) and n == "InstanceDataPatch"):
                assert names[k - 1] == "StreamPatchBlockHeader"
                keep += [k - 1, k]
        self.adf, self.lib, self.keep = adf, lib, keep
        self.kept = [names[k] for k in keep]
        self.hdr = {i: decode_instance(adf, adf.instances[k], lib, fit=False) for i, k in enumerate(keep) if names[k] in _HEADERS}
        first = adf.instances[keep[0]]
        insts = [Instance(first.name, first.type_hash, b"", first.name_hash)] + [Instance(str(n), adf.instances[k].type_hash, b"") for n, k in enumerate(keep[1:], 1)]
        self.audio_type = self.audio_idx = None
        if audio:                                              # the template carries the type, not the block (build_audio); its header is the terrain block's type, Version 3, dynamic
            self.audio_type = next(t.type_hash for t in adf.types if t.name == "WorldAudioPatchData")
            head = adf.instances[keep[1]].type_hash
            self.hdr[len(insts)] = {"Version": 3, "MemoryType": 1}
            self.audio_idx = len(insts) + 1
            insts += [Instance(str(len(insts)), head, b""), Instance(str(len(insts) + 1), self.audio_type, b"")]
            self.kept += ["StreamPatchBlockHeader", "WorldAudioPatchData"]
        self.skeleton = AdfFile(insts, list(adf.types), [], adf.comment, None, adf.header_tail).to_bytes()
        self.id = st.add_skeleton(self.skeleton)
        self.python_idx = [i for i, n in enumerate(self.kept) if n not in _HEADERS + ("TerrainPatch", "PhysicsStreamPatchType", "WorldAudioPatchData")]
        self.tiles = [i for i, n in enumerate(self.kept) if n == "InstanceDataPatch"]
        self.dmr = self.hdr[0]["DynamicMemoryRequirements"]


class _Whole:
    """The whole-patch state of a worker: the tables sent to Rust, the layouts and their skeletons."""

    def __init__(self, w, tg, tma, a):
        self.w, self.tg, self.tma = w, tg, tma
        self.layouts, self.nskel = {}, 0
        c = _tex_consts(tg)
        cfg = _WholeCfgIn(ptype=c.ptype, nptype=c.nptype, proj=c.proj, nproj=c.nproj, proj_lens=c.proj_lens, nlists=c.nlists, weight_max=c.weight_max, grade_k=c.grade_k,
                          lod10_materials=int(bool(tg.LOD10_MATERIALS)), mix_all=int(bool(a["mix_all"])), texel_miss=float(tma.TEXEL_MISS))
        _call("jc3_whole_config", w.w, ctypes.byref(cfg))
        self.key = _whole_key(tg, tma, a)
        fault = os.environ.get(native.ENV_FAULT, "")           # run-panic | run-crash | run-abort, with JC3_NATIVE_FAULT_AT=lod_px_pz: the fault hits that one patch
        if fault.startswith("run-") and (fault[4:] in native.FAULT_KINDS or fault == "run-decline"):
            try:
                lod, px, pz = (int(v) for v in os.environ.get("JC3_NATIVE_FAULT_AT", "").split("_"))
                w.lib.jc3kern_set_fault_patch(native.FAULT_KINDS.get(fault[4:], 4), lod, px, pz)
            except ValueError:
                pass

    def add_skeleton(self, data):
        buf = ctypes.create_string_buffer(bytes(data), len(data))
        _call("jc3_whole_skeleton", self.w.w, self.nskel, ctypes.cast(buf, _vp).value, len(data))       # (the kernel parses it into its own structure)
        self.nskel += 1
        return self.nskel - 1

    def layout(self, lod, forest, trees, plants, audio):
        key = (lod, forest, trees, plants, audio)
        if key not in self.layouts:
            self.layouts[key] = _Layout(self, lod, forest, trees, plants, audio)
        return self.layouts[key]


def _whole_key(tg, tma, a):
    """What `_Whole` copies into the kernel from the modules' constants."""
    return bool(a["mix_all"]), bool(tg.LOD10_MATERIALS), float(tma.TEXEL_MISS)


def _whole_state(tg, tma, H, a):
    w = _worker(tg, tma, H, a["forest"] and not tg.CANOPY_PAINTED, a["soft"])   # painted canopy only: no forest floor by the rule
    st = getattr(w, "_whole", None)
    if st is None or st.key != _whole_key(tg, tma, a):
        st = w._whole = _Whole(w, tg, tma, a)
    return st


def _mesh_kinds():
    """The highest mesh kind the loaded kernel takes (`jc3kern_mesh_kinds`; 2 for a kernel without the export)."""
    f = getattr(native.lib(), "jc3kern_mesh_kinds", None)
    if f is None:
        return 2
    f.restype = ctypes.c_uint32
    return int(f())


def _rungs(tg, tma, a, lod, split, H, ladder):
    """[(note, kind, directions, relax, with_split)] in the order `write_patch_ladder` builds them, from the layer's own mesh settings. Not `ladder`: the first alone (write_patch)."""
    M = tg.MESH
    adaptive_first = lod == 9 and (M["mode"] == "adaptive" or M["directions"] != "vertical")
    rungs = []
    if lod >= 10 and getattr(H, "solid", None) is not None and _mesh_kinds() >= 3:     # S3D far LODs: the LOD 9 mesher on the shrunk world (kernel mesh kind 3; the grid where no sculpt shows)
        rungs.append(("", 3, M["directions"] if M["directions"] != "rim" else "vertical", False, True))
        if ladder:
            rungs.append(("grid (the far mesh of the 3D sculpt was refused)", 2, "vertical", False, True))
        return rungs
    if adaptive_first:
        rungs.append(("", 0 if M["mode"] == "adaptive" else 1, M["directions"], bool(tma.RELAX), False))
    else:
        rungs.append(("", 2, "vertical", False, True))
    if ladder and lod == 9 and M["mode"] == "adaptive" and getattr(H, "fold", None) is None:
        # (with a 3D sculpt the adaptive rungs too: they mesh the sculpt as the first rung does, only the height field's directions / spheres differ; a
        # road cut's wall then gets the same second chances as on a plain patch (S3D-K2, RD-11's lakes refusals). Not the uniform grid: it has no sculpt)
        solid = getattr(H, "solid", None) is not None
        for note, mode, directions, relax in LADDER:
            if note.startswith("rim") and M["directions"] != "slope":
                continue
            if note == "vertical" and M["directions"] == "vertical":
                continue
            if solid and mode != "adaptive":
                continue
            rungs.append((note, 0 if mode == "adaptive" else 2, directions, relax, mode == "uniform"))
    return rungs


class _Pack:
    """One task for Rust, with the arrays its pointers point into."""

    def __init__(self):
        self.keep = []
        self.notes = []
        self.stats = {}
        self.t_python = 0.0


def _file_parts(st, a, lod, px, pz, H, pk):
    """The parts of the file of patch (lod, px, pz), in the template's order, as `_write_patch` makes them: the blocks only Python builds (baked trees at LOD 10 and 12, the far forest at
    LOD 12, the small plants and the audio block at LOD 9) encoded here, with the DynamicMemoryRequirements that go with them. Returns (the _PartDesc array, the layout)."""
    tg = st.tg
    import worldlayout
    paint = getattr(H, "paint", None)
    pbx, pbz = worldlayout.patch_origin(px, pz, 512.0)
    plants = lod == 9 and a["trees"] and (tg.SMALL_PLANTS > 0 or (paint is not None and paint.max_of("plants", (pbx, pbz, pbx + 512.0, pbz + 512.0)) > 0))   # V1: painted plants
    audio = lod == 9 and bool(tg.AUDIO)
    forest, trees = a["forest"], a["trees"]
    lay = st.layout(lod, forest, bool(trees), plants, audio)
    dmr = lay.dmr
    blob, stats = {}, {}
    place = {}                                                 # index of a tile's StreamPatchBlockHeader -> (x, z, lod)
    if lay.python_idx or audio:
        from avadf import decode_instance
        from avadf.values import Encoder
        adf, lib = lay.adf, lay.lib
        vals = {i: decode_instance(adf, adf.instances[lay.keep[i]], lib) for i in lay.python_idx}
        tiles = [vals[i] for i in lay.tiles]
        if plants:
            stats["plants"], grow = tg.fill_plant_tiles(tiles, H, a["seed"], px, pz)
            dmr += grow
        elif tiles:
            assert len(tiles) == 4, "template must hold 4 InstanceDataPatch blocks"
            proto = next(L["Instances"][0] for t in tiles for L in t["InstanceDataLayers"] if L["Instances"])
            for t, idp in enumerate(tiles):
                idp["PatchLod"] = lod - 1
                idp["PatchX"], idp["PatchZ"] = 2 * px + t // 2, 2 * pz + t % 2
            n_template = sum(len(L["Instances"]) for idp in tiles for L in idp["InstanceDataLayers"])
            stats_trees = sum(tg.build_tree_layer(idp, H, a["seed"], proto) for idp in tiles)
            dmr += 24 * (stats_trees - n_template)
            stats["trees"] = stats_trees
        for i in lay.tiles:
            place[i - 1] = (vals[i]["PatchX"], vals[i]["PatchZ"], vals[i]["PatchLod"])
        names = {n: i for i, n in enumerate(lay.kept)}
        if "ForestMesh" in names:
            stats.update(tg.build_forest(vals[names["ForestMesh"]], vals[names["VegetationDataBuffer"]], H, px, pz, a["seed"]))
        for i in lay.python_idx:
            enc = Encoder(lib)
            s, e = enc.instance(lib[adf.instances[lay.keep[i]].type_hash], vals[i])
            blob[i] = bytes(enc.buf[s:e])
        if audio:                                              # the last block, as in vanilla (`_write_patch`)
            value, stats["audio_points"] = tg.build_audio(adf.types, lib, H, px, pz, a["seed"])
            stats["audio_entries"] = len(value["ZoneData"])
            enc = Encoder(lib)
            s, e = enc.instance(lib[lay.audio_type], value)
            blob[lay.audio_idx] = bytes(enc.buf[s:e])
            dmr += len(blob[lay.audio_idx])                    # dynamic blocks are allocated from DynamicMemoryRequirements (docs/terrain.md): the audio block's MemorySize
    parts = (_PartDesc * len(lay.kept))()
    for i, name in enumerate(lay.kept):
        p = parts[i]
        if name == "StreamPatchFileHeader":
            p.kind, p.a, p.b, p.c, p.d, p.e = 0, lay.hdr[0]["Version"], dmr, px, pz, lod
        elif name == "StreamPatchBlockHeader":
            h = lay.hdr[i]
            cx, cz, plod = place.get(i, (px, pz, lod))
            p.kind, p.a, p.b, p.c, p.d, p.e = 1, h["Version"], h["MemoryType"], cx, cz, plod
        elif name == "TerrainPatch":
            p.kind = 2
        elif name == "PhysicsStreamPatchType":
            p.kind = 3
        else:
            b = blob[i]
            buf = ctypes.create_string_buffer(b, len(b))
            pk.keep.append(buf)
            p.kind, p.data, p.len = 4, ctypes.cast(buf, _vp).value, len(b)
    pk.stats = stats
    return parts, lay


def _pack(st, a, lod, px, pz, H, split, token, ladder=True, live=None):
    """The task of patch (lod, px, pz) from inside the climate scope: `MATS`, the zones, the albedo, the rungs, the file's parts. `live` (the tuple `(box or None,)`): the task of the
    live ground, which has no file."""
    tg, tma = st.tg, st.tma
    import worldlayout
    t0 = time.perf_counter()
    size = 512 * 2 ** (lod - 9)
    ox, oz = worldlayout.patch_origin(px, pz, size)
    pk = _Pack()
    keep = pk.keep
    tinted = bool(tg.LOD10_MATERIALS and lod == 10)
    # sculpted rock: its materials where the file stores materials; a far patch stores a colour, the rock palette's, darker in the hollows
    rock = tg.rock_materials(H, (ox - 8.0, oz - 8.0, ox + size + 8.0, oz + size + 8.0)) if a["soft"] and (lod == 9 or tinted) else []
    mats = np.array([*tg.MATS, *(m for m in rock if m not in tg.MATS)], np.int64)
    alb = np.ascontiguousarray([tg.lod10_tint(m) if tinted else tg.MAT_ALBEDO.get(m) or tg._albedo(m) for m in mats.tolist()], np.float32).reshape(-1, 3)
    cl = getattr(H, "climate", None)
    active = np.ascontiguousarray(cl.active, np.uint8) if cl is not None else np.zeros(0, np.uint8)
    keep += [mats, alb, active]
    if live is None:
        parts, lay = _file_parts(st, a, lod, px, pz, H, pk)
        nparts, variant = len(parts), lay.id
        keep.append(parts)
    else:
        parts, nparts, variant = None, 0, 0
    pk.t_python = time.perf_counter() - t0
    rungs = _rungs(tg, tma, a, lod, split, H, ladder)
    rd = (_RungDesc * len(rungs))()
    for r, (note, kind, directions, relax, with_split) in zip(rd, rungs):
        r.kind, r.directions, r.relax = kind, _DIRS[directions], int(relax)
        if kind in (0, 3):
            r.budget, r.tol = int(tg.MESH["budget"]), float(tg.MESH["tol"])
        if kind != 0:
            r.grid = int(a["grid"])                           # (kind 3: the rim ring = the LOD's own grid cells)
            if with_split and split is not None:
                mask = np.ascontiguousarray(split["mask"], np.uint8)
                keep.append(mask)
                r.split_tile, r.mask = int(split.get("tile", 17)), mask.ctypes.data
                for k, side in enumerate("wesn"):
                    nb = split["nb"].get(side)
                    if nb is not None:
                        nb = np.ascontiguousarray(nb, np.uint8)
                        keep.append(nb)
                        r.nb[k] = nb.ctypes.data
        pk.notes.append(note)
    keep.append(rd)
    t = _TaskDesc(token=token, lod=lod, px=px, pz=pz, variant=variant, ox=ox, oz=oz, mats=mats.ctypes.data, nm=len(mats), albedo=alb.ctypes.data, tinted=int(tinted),
                  active=active.ctypes.data, nz=len(active), rungs=ctypes.addressof(rd), nrungs=len(rd), parts=ctypes.addressof(parts) if parts is not None else None, nparts=nparts)
    t.patch_box[:] = [ox - 8.0, oz - 8.0, ox + size + 8.0, oz + size + 8.0]
    if rock:
        t.flags |= _FLAG_ROCK
    if live is not None:
        t.flags |= _FLAG_MATERIAL
        if live[0] is not None:
            t.flags |= _FLAG_LIVE_BOX
            t.live_box[:] = [float(v) for v in live[0]]
    if not a["soft"]:
        colour, code = _hard_tables(tg, lod)
        keep += [colour, code]
        t.hard_colour, t.hard_code, t.nclasses = colour.ctypes.data, code.ctypes.data, len(code)
    pk.task, pk.name = t, "patch_%02d_%02d_%02d.streampatch" % (lod, px, pz)
    pk.rung_kinds = [r[1] for r in rungs]
    return pk


class _Result:
    """A finished task of Rust (a `Done`): the answer and its parts."""

    def __init__(self, lib, h):
        self.lib, self.h = lib, h
        info = _DoneInfo()
        lib.jc3_done_info(h, ctypes.byref(info))
        self.token, self.code, self.rung, self.b_dropped, self.nrefused = info.token, info.code, info.rung, info.b_dropped, info.nrefused

    def part(self, ident):
        ptr, n = _vp(), _i64()
        self.lib.jc3_done_get(self.h, ident, ctypes.byref(ptr), ctypes.byref(n))
        return ctypes.string_at(ptr.value, n.value) if n.value else b""

    def refused(self):
        t = self.part(4).decode("utf-8", "replace")
        return t.split("\n") if t else []

    def message(self):
        return self.part(3).decode("utf-8", "replace")

    def stats(self):
        return np.frombuffer(self.part(1), np.float64)

    def times(self):
        return np.frombuffer(self.part(2), np.float64)

    def close(self):
        if self.h:
            self.lib.jc3_done_close(self.h)
            self.h = _vp()

    __del__ = close


def _stats_dict(tg, s, kind, rung_b_dropped):
    from collections import Counter
    out = {"quads": int(s[0]), "atlas": (int(s[1]), int(s[2])), "y": (float(s[3]) - tg.SEA, float(s[4]) - tg.SEA), "clamped": int(s[5]), "too_big": int(s[6]),
           "b_dropped": int(rung_b_dropped), "buckets": int(s[18])}
    if kind in (0, 1):
        out.update({"tris": int(s[7]), "fans": int(s[8]), "groups": int(s[9]), "dev": float(s[10]), "spacing": float(s[11]), "miss": float(s[12]),
                    "tiles": Counter({e: int(n) for e, n in zip((3, 5, 9, 17), s[13:17]) if n})})
    return out


_STAGE_OF = ("surface", "zlib", "collision", "coast", "classes", "textures", "encode", "zlib")      # whole.rs times[0..8]: geometry, buffers, collision, windows, classes, textures, writer, the collision's zlib


def outcome(st, pk, res, a):
    """Turns a finished task into (bytes, stats, note). A patch the kernels refuse (a guard on the last rung of its ladder, a table they cannot hold) is SystemExit with
    what each rung said; a panic or a bad answer is native.NativeError."""
    tg = st.tg
    if res.code == 0:
        for r in res.refused()[:res.rung]:
            _note(False, r)
        t = res.times()
        stats = _stats_dict(tg, res.stats(), pk.rung_kinds[res.rung], res.b_dropped)
        stats.update(pk.stats)
        stats["stages"] = {}
        for n, v in zip(_STAGE_OF, t):
            stats["stages"][n] = stats["stages"].get(n, 0.0) + float(v)
        stats["rust_total"] = float(t[8])
        return res.part(0), stats, pk.notes[res.rung]
    msg = res.message()
    if res.code == 2:
        said = res.refused() or [msg or "refused"]
        raise SystemExit(f"patch {pk.task.lod}_{pk.task.px}_{pk.task.pz}: " + said[-1] + (f" (after {len(said) - 1} simpler meshes were refused too: {'; '.join(said[:-1])})" if len(said) > 1 else ""))
    raise native.NativeError(f"the patch kernel " + ("panicked" if res.code == 1 else f"failed (code {res.code})") + f" on patch {pk.task.lod}_{pk.task.px}_{pk.task.pz}: {msg}")


def _run_task(st, pk):
    done = _vp()
    try:
        st.w.lib.jc3_whole_run(st.w.w, ctypes.byref(pk.task), ctypes.byref(done))
    except OSError as e:                                         # (ctypes catches a memory fault in a foreign call)
        raise native.KernelCrash(f"native jc3_whole_run: {e}") from None
    return _Result(st.w.lib, done)


def whole_build(a, lod, px, pz, H, split, ladder=True):
    """The patch as a file, built by the kernels in one call: (path, stats, note), note = "" or the rung of the ladder that built it.
    Not `ladder`: only the layer's own mesh is tried (write_patch)."""
    st, pk = whole_task(a, lod, px, pz, H, split, ladder)
    return whole_write(st, pk, _run_task(st, pk), a)


def whole_task(a, lod, px, pz, H, split, ladder=True):
    """What `_run_task` needs for the patch: (st, pk). Several can run at once, one a thread (`_run_task` leaves Python), also while the next is
    made, as long as they stand on the same `H`: another one closes the worker (`_worker`)."""
    import terrain_gen as tg
    import terrain_mesh_adaptive as tma
    why = unsupported(H)
    if why:
        raise native.NativeError(f"patch {lod}_{px}_{pz}: {why}")
    st = _whole_state(tg, tma, H, a)
    with tg.climate_scope(H, lod, px, pz):
        pk = _pack(st, a, lod, px, pz, H, split, 0, ladder=ladder)
    return st, pk


def whole_write(st, pk, res, a):
    """A finished task (`_run_task`) as `whole_build`'s file and answer."""
    data, stats, note = outcome(st, pk, res, a)
    dst = os.path.join(a["out"], pk.name)
    t0 = time.perf_counter()
    os.makedirs(a["out"], exist_ok=True)
    with open(dst, "wb") as f:
        f.write(data)
    stats["stages"]["vegetation"] = pk.t_python
    stats["stages"]["write"] = time.perf_counter() - t0
    _note(True)
    return dst, stats, note


def material(a, lod, px, pz, H, box):
    """terrain_gen.patch_material in one call of the kernels: (raw u32 [h, w] duplex before the 4-key limit, normal u8 [ah, aw, 4], atlas (aw, ah)). The ladder is the build's, so a patch the
    build made on a simpler mesh is judged on that mesh. With `box` (world x0, z0, x1, z1) only the calls whose texels reach it get their classes."""
    import terrain_gen as tg
    import terrain_mesh_adaptive as tma
    why = unsupported(H)
    if why:
        raise native.NativeError(f"patch {lod}_{px}_{pz}: {why}")
    job_begin()
    st = _whole_state(tg, tma, H, a)
    with tg.climate_scope(H, lod, px, pz):
        split, _flags = tg.patch_split(a, H, lod, px, pz)
        pk = _pack(st, a, lod, px, pz, H, split, 0, live=(box,))
    res = _run_task(st, pk)
    data, stats, _note_ = outcome(st, pk, res, a)
    aw, ah = stats["atlas"]
    raw = np.frombuffer(data, np.uint32).reshape((ah + 1) // 2, (aw + 1) // 2).copy()
    normal = np.frombuffer(res.part(5), np.uint8).reshape(ah, aw, 4).copy()
    return raw, normal, (aw, ah)


# ------------------------------------------------------------------------------------------------------- the 4-key limit for the checker and the vanilla painter

class _TexConsts(ctypes.Structure):
    _fields_ = [("ptype", _vp), ("nptype", _i64), ("proj", _vp), ("nproj", _i64), ("proj_lens", _vp), ("nlists", _i64), ("weight_max", _f64), ("grade_k", _f64)]


_tex = {}


def projections(tg):
    """(PTYPE, proj_slots.LISTS flattened, the length of each list): what the limit of 4 keys per cell needs; the live preview takes them along (terrain_sculpt3d.preview)."""
    lists = tg.proj_slots.LISTS
    flat = np.ascontiguousarray(np.concatenate([np.asarray(L, np.float64).reshape(-1, 3) for L in lists]), np.float64)
    return np.ascontiguousarray(tg.PTYPE, np.int64), flat, np.array([len(L) for L in lists], np.int64)


def _tex_consts(tg):
    """The kernel's view of PTYPE, proj_slots.LISTS, WEIGHT_MAX and GRADE_K (one per process: they never change)."""
    c = _tex.get("c")
    if c is None:
        _declare(native.lib())
        ptype, flat, lens = projections(tg)
        c = _TexConsts(ptype=ptype.ctypes.data, nptype=len(ptype), proj=flat.ctypes.data, nproj=flat.size, proj_lens=lens.ctypes.data, nlists=len(lens),
                       weight_max=float(tg.WEIGHT_MAX), grade_k=float(tg.GRADE_K))
        _tex["c"], _tex["keep"] = c, (ptype, flat, lens)
    return c


def _cell_keys(tg, mat, normal, mode):
    c = _tex_consts(tg)
    m = np.array(mat, np.uint32, order="C", copy=True)
    h, w = m.shape
    n = np.ascontiguousarray(normal, np.uint8)
    if n.ndim != 3 or n.shape[0] < 2 * h - 1 or n.shape[1] < 2 * w - 1 or n.shape[2] != 4:
        raise ValueError(f"cell keys: a normal texture {n.shape} for a duplex {m.shape}")
    count = np.zeros((max(h - 1, 0), max(w - 1, 0)), np.uint8)
    dropped = _i64()
    native.call("jc3_cell_keys", native.lib().jc3_cell_keys, ctypes.byref(c), m.ctypes.data, h, w, n.ctypes.data, n.shape[0], n.shape[1], mode, count.ctypes.data, ctypes.byref(dropped))
    return m, count, dropped.value


def limit_cell_keys(tg, mat, normal):
    """(mat with the weakest Bs dropped until no cell holds more than 4 keys, the number dropped). crates/patch/src/textures.rs"""
    m, _count, dropped = _cell_keys(tg, mat, normal, 0)
    return m, dropped


def count_cell_keys(tg, mat, normal):
    """Distinct candidate keys per duplex cell, u8 [h - 1, w - 1]."""
    return _cell_keys(tg, mat, normal, 1)[1]


# ------------------------------------------------------------------------------------------------------- S3D on vanilla land (kern/src/vanilla.rs)

class _VFillIn(ctypes.Structure):
    _fields_ = [("px", _i32), ("pz", _i32), ("ox", _f64), ("oz", _f64), ("budget", _i64), ("tol", _f64), ("directions", _i32), ("_pad", _i32), ("gap", _f64),
                ("index", _vp), ("n_index", _i64), ("verts", _vp), ("n_verts", _i64), ("pos", _vp), ("n_pos", _i64), ("qinfo", _vp), ("n_quads", _i64),
                ("tri_idx", _vp), ("n_tri_idx", _i64), ("group_tri", _vp), ("prims", _vp), ("buckets", _vp), ("n_buckets", _i64), ("qbuf", _vp), ("n_qbuf", _i64),
                ("bbox", _vp), ("tri_boxes", _vp), ("aw", _i64), ("ah", _i64), ("disp", _vp), ("normal", _vp), ("tmap", _vp), ("duplex", _vp), ("color", _vp),
                ("baked", _vp), ("indir", _vp), ("indir_w", _i64), ("indir_h", _i64), ("indir_new", ctypes.c_float), ("_pad2", _i32), ("mat_xz", _vp),
                ("mat_word", _vp), ("n_mat", _i64), ("bare", ctypes.c_uint32), ("grey", ctypes.c_uint32),
                ("rule", _vp), ("ptype", _vp), ("weight_max", _f64), ("grade_k", _f64),
                ("surf_st", _vp), ("surf_p", _vp), ("surf_t", _vp), ("n_surf", _i64)]


_bare = {"key": None, "w": None}


def bare_worker(H):
    """A worker over H (with its sculpt) without texel tables: the geometry and the buffers only (`jc3_vanilla_fill`). Kept while H lives."""
    import terrain_mesh_adaptive as tma
    import terrain_physics
    import worldlayout
    if _bare["key"] is not None and _bare["key"]() is H:
        return _bare["w"]
    lib = native.lib()
    _declare(lib)
    lib.jc3_vanilla_fill.argtypes, lib.jc3_vanilla_fill.restype = (_vp, _vp, _vp), _i32

    class W:
        pass
    w = W()
    w.lib, w.hs = lib, native.HSampler(H)
    cfg = _WorkerCfg()
    cfg.world_box[:] = list(worldlayout.world_box())
    cfg.tan_from, cfg.tan_to = math.tan(math.radians(tma.SLOPE_FROM)), math.tan(math.radians(tma.SLOPE_TO))
    cfg.fans = int(tma.FANS)
    with open(terrain_physics.PACK_TEMPLATE, "rb") as f:
        w.template = f.read()
    cfg.template, cfg.template_len = ctypes.cast(ctypes.c_char_p(w.template), _vp).value, len(w.template)
    w.w = _vp()
    _call("jc3_worker_open", w.hs._h, ctypes.byref(cfg), ctypes.byref(w.w))
    old = _bare["w"]
    if old is not None:
        lib.jc3_worker_close(old.w)
        old.hs.close()
    _bare["key"], _bare["w"] = weakref.ref(H), w
    return w


def vanilla_fill(H, px, pz, ox, oz, arrays, gap=8.0, budget=2048, tol=0.5, directions=1):
    """`jc3_vanilla_fill`: H's 3D sculpt baked into the vanilla LOD 9 patch whose decoded arrays are `arrays` (terrain_gen_vanilla.sculpt_fill). Returns
    the kernel's named parts as numpy arrays, {} when the patch has no sculpt quad. A refusal raises SystemExit with the kernel's text."""
    import terrain_gen as tg
    w = bare_worker(H)
    keep = []

    def ptr(name, dtype):
        a = np.ascontiguousarray(arrays[name], dtype)
        keep.append(a)
        return a.ctypes.data, a
    a = _VFillIn(px=px, pz=pz, ox=ox, oz=oz, budget=budget, tol=tol, directions=directions, gap=gap)
    for name, dt, count in (("index", np.uint32, "n_index"), ("verts", np.uint32, None), ("pos", np.uint32, None), ("qinfo", np.uint32, None),
                            ("tri_idx", np.uint32, "n_tri_idx"), ("group_tri", np.uint8, None), ("prims", np.uint32, None), ("buckets", np.int32, None),
                            ("qbuf", np.uint16, "n_qbuf"), ("bbox", np.float64, None), ("tri_boxes", np.float64, None), ("disp", np.uint16, None),
                            ("normal", np.uint8, None), ("tmap", np.uint8, None), ("duplex", np.uint32, None), ("color", np.uint32, None),
                            ("baked", np.uint16, None), ("indir", np.float32, None), ("mat_xz", np.float64, None), ("mat_word", np.uint32, None),
                            ("surf_st", np.int32, None), ("surf_p", np.float64, None), ("surf_t", np.uint32, None)):
        p, arr = ptr(name, dt)
        setattr(a, name, p)
        if count:
            setattr(a, count, arr.size)
    a.n_verts, a.n_pos, a.n_quads = arrays["verts"].size // 2, arrays["pos"].size // 3, arrays["qinfo"].size // 6
    a.n_buckets, a.n_mat = arrays["buckets"].size // 9, arrays["mat_word"].size
    a.aw, a.ah = arrays["aw"], arrays["ah"]
    a.indir_w, a.indir_h, a.indir_new = arrays["indir_w"], arrays["indir_h"], arrays["indir_new"]
    a.bare, a.grey = arrays["bare"], arrays["grey"]
    c, (a.rule, _rule) = _tex_consts(tg), ptr("rule", np.int64)
    a.ptype, a.weight_max, a.grade_k = c.ptype, c.weight_max, c.grade_k
    a.n_surf = arrays["surf_t"].size
    d = _vp()
    try:
        _call("jc3_vanilla_fill", w.w, ctypes.byref(a), ctypes.byref(d))
    except _Refused as e:
        raise SystemExit(str(e)) from None
    try:
        p, n = ctypes.c_void_p(), ctypes.c_int64()
        _call("jc3_done_get", d, 0, ctypes.byref(p), ctypes.byref(n))
        raw = ctypes.string_at(p, n.value)
    finally:
        w.lib.jc3_done_close(d)
    out, at = {}, 0
    while at < len(raw):
        name = raw[at:at + 16].rstrip(b"\0").decode()
        ln = struct.unpack_from("<Q", raw, at + 16)[0]
        out[name] = raw[at + 24:at + 24 + ln]
        at += 24 + ln
    if "none" in out:
        return {}
    return out


# ------------------------------------------------------------------------------------------------------- the one process

def run_eligible(a, H):
    """Whether this run's LOD 9 patches can go through the one process: the adaptive mesh (no steep-ground split to compute per patch), no plants or audio, and the whole-patch path
    usable. (Grid patches need `patch_split`, which costs 100 ms or more in Python per patch, so they stay with the pool, where it runs in parallel.)"""
    import terrain_gen as tg
    if tg.MESH["mode"] != "adaptive" or tg.AUDIO or tg.SMALL_PLANTS > 0 or getattr(H, "paint", None) is not None:
        return False
    return not unsupported(H)


class RunSide:
    """The runner process: the Rust queue over `threads` threads, and the tokens of the patches in flight."""

    def __init__(self, a, H, threads):
        import terrain_gen as tg
        import terrain_mesh_adaptive as tma
        why = unsupported(H)
        if why:
            raise Unsupported(why)
        self.tg, self.tma, self.a, self.H = tg, tma, a, H
        self.st = _whole_state(tg, tma, H, a)
        self.lib = self.st.w.lib
        self.h = _vp()
        _call("jc3_run_open", self.st.w.w, int(threads), ctypes.byref(self.h))
        self.flight, self.token = {}, 0

    def submit(self, lod, px, pz, split, meta):
        """Prepares and queues one patch (the climate scope is entered and left here); `meta` comes back with the result."""
        tg = self.tg
        self.token += 1
        with SCOPE_LOCK, tg.climate_scope(self.H, lod, px, pz):
            pk = _pack(self.st, self.a, lod, px, pz, self.H, split, self.token)
        self.flight[self.token] = (pk, meta)
        pk.keep.append(pk.task)
        try:
            self.lib.jc3_run_submit(self.h, ctypes.byref(pk.task))
        except OSError as e:
            raise native.KernelCrash(f"native jc3_run_submit: {e}") from None
        pk.keep = []                      # Rust copied everything out of Python's memory
        return self.token

    def wait(self, timeout_ms=200):
        """(pack, meta, result) of the next finished patch, or None."""
        done = _vp()
        try:
            code = self.lib.jc3_run_wait(self.h, int(timeout_ms), ctypes.byref(done))
        except OSError as e:
            raise native.KernelCrash(f"native jc3_run_wait: {e}") from None
        if code != 0:
            return None
        res = _Result(self.lib, done)
        pk, meta = self.flight.pop(res.token)
        return pk, meta, res

    def outcome(self, pk, res):
        return outcome(self.st, pk, res, self.a)

    def pending(self):
        return len(self.flight)

    def close(self):
        if self.h:
            self.lib.jc3_run_close(self.h)
            self.h = _vp()
