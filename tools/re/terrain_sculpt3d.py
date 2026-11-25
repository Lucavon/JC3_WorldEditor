"""S3D bake: a layer's 3D sculpt (`layers/<layer>/sculpt3d/strokes.jsonl`, the sculpt kernel's op log) as the terrain generator's H.

    python -E -P tools/re/terrain_sculpt3d.py info  STROKES --heightmap NPY --cell X Z        # replay through the kernel: strokes, world box
    python -E -P tools/re/terrain_sculpt3d.py sample OUT --heightmap NPY --cell X Z [--tunnel X0,Z0,X1,Z1] [--overhang X,Z]
    python -E -P tools/re/terrain_sculpt3d.py ground OUT.raw --heightmap NPY --cell X Z [--step M]   # the bake's ground for the game's volume (S3D-G)
    python -E -P tools/re/terrain_sculpt3d.py preview BUILD_DIR OUT_DIR [--cell CX CZ]   # ground.raw + preview.json (the build's MeshParams) for the live preview (S3D-K)
                                                                                            # a scripted tunnel + overhang (docs/terrain.md "3D sculpt")

The kernels do all of it (docs/terrain.md "3D sculpt: baked terrain"): `native.HSampler` hands the log to jc3kern, which replays it into the sculpt kernel's volume
(crates/sculpt3d) over this heightfield's ground; the patch kernels then mesh the sculpted region as a closed dual quad mesh (crates/mesher sculpt.rs) and H is the column
top (the highest surface). This module only wraps the heightfield (as terrain_carve.CliffField does for folds), keys the patch cache and writes the scripted sample.
"""
import ctypes
import hashlib
import json
import math
import os
import sys

import numpy as np

VS = 0.5          # the kernel's default voxel size (m); a log line carries its own "vs"
REACH = 16.0      # m a change reaches beyond its dabs' spheres: the mesher's 4 m quads around it (crates/mesher sculpt.rs FINE) and the volume's brick rounding


def load(path):
    """The op log's text ("" when the file is missing or empty)."""
    if not path or not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8") as f:
        return f.read()


def strokes(text):
    """The log's records (dicts), in order."""
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def stroke_box(rec):
    """World (x0, z0, x1, z1) a record can change: its `bbox` when it has one, else its dabs' spheres (radius, the grab move) widened by REACH; None for a record without dabs
    (e.g. optimize regions change no field)."""
    if rec.get("bbox"):
        x0, z0, x1, z1 = rec["bbox"]
        return (x0 - REACH, z0 - REACH, x1 + REACH, z1 + REACH)
    dabs = rec.get("dabs") or []
    if not dabs:
        return None
    r = float(rec.get("r", 0.0))
    xs, zs, ms = [d[0] for d in dabs], [d[2] for d in dabs], [math.hypot(*(d[6:9] if len(d) >= 9 else (0, 0, 0))) for d in dabs]
    m = r + max(ms) + REACH
    return (min(xs) - m, min(zs) - m, max(xs) + m, max(zs) + m)


class Sculpt3dField:
    """The generator's H when a layer has a 3D sculpt: the column top of the solid (the kernel's), `.log` / `.vs` for native.HSampler, `.solid` for the checker,
    everything else (seed, sites, region_digest, a CliffField's fold, ...) from the wrapped heightfield."""

    def __init__(self, H, text):
        self.base = H
        self.log = text
        recs = strokes(text)
        self.vs = float(recs[0].get("vs", VS)) if recs else VS
        self.boxes = [b for b in (stroke_box(r) for r in recs) if b]
        self._digest = hashlib.sha1(("\n".join(l.strip() for l in text.splitlines() if l.strip())).encode("utf-8")).hexdigest()
        self.solid = Solid(self)

    def __getattr__(self, k):
        if k in ("base", "log", "vs", "boxes", "solid", "_digest", "_ns"):
            raise AttributeError(k)
        return getattr(self.base, k)

    def __getstate__(self):                     # pool workers rebuild the kernel's sampler on their side
        d = dict(self.__dict__)
        d.pop("_ns", None)
        return d

    def __setstate__(self, d):
        self.__dict__.update(d)

    def native(self):
        """The kernel's sampler over this field (one replay of the log per process)."""
        ns = self.__dict__.get("_ns")
        if ns is None:
            import native
            ns = self.__dict__["_ns"] = native.HSampler(self)
        return ns

    def __call__(self, x, z):
        if not self.boxes:
            return self.base(x, z)
        shape = np.broadcast(np.asarray(x), np.asarray(z)).shape
        out = self.native()(x, z).reshape(shape)
        return float(out) if shape == () else out

    def touches(self, box):
        """Does a stroke reach the world box (x0, z0, x1, z1)?"""
        return any(b[0] <= box[2] and b[2] >= box[0] and b[1] <= box[3] and b[3] >= box[1] for b in self.boxes)

    def sculpt3d_digest(self, box):
        """Cache key part of a patch: the whole log when a stroke reaches the box (a stroke reads what earlier ones left, so a part of the log is not enough), else ""."""
        return self._digest if self.touches(box) else ""


class Solid:
    """The checker's view of the sculpted solid (as terrain_carve.FoldField is a fold's): `covers` = a change reaches the column, `dist` = distance from the zero set."""

    def __init__(self, F):
        self.F = F

    def covers(self, X, Z):
        X, Z = np.asarray(X, float).ravel(), np.asarray(Z, float).ravel()
        if not self.F.boxes:
            return np.zeros(len(X), bool)
        return self.F.native().solid(np.stack([X, np.zeros_like(X), Z], -1))[1]

    def dist(self, P):
        """Distance (m) of the points P (n, 3) from the zero set: the writer's own rule (`jc3_core::solid::resid_far` through `native.HSampler.solid_resid`:
        the nearest crossing among the 26 cube rays and the field's normal both ways, up to 12 m, 12 when none). One implementation: a Python copy with the
        26 rays only (4 m, "5.0" when none) failed texels the writer passes (S3D-K2, 2026-11-17, Europe 9_35_92 / 72_102)."""
        return self.F.native().solid_resid(P)



def wrap(H, path):
    """H with the layer's sculpt (`--sculpt3d FILE`), or H itself when the log is empty."""
    text = load(path)
    return Sculpt3dField(H, text) if text.strip() else H


# ---------------------------------------------------------------- live == baked (build/s3d/board/b-k-eng-one-mesher.md): the editor worker's `s3d` op

class LiveSculpt:
    """The touched LOD 9 patches of a build with the editor's current op log, made by the build's own call (`terrain_gen.prepare` on the build's
    saved LOD 9 pass with `--sculpt3d` = that log, then `patch_split` + `write_patch_ladder` per patch, as `terrain_gen._job` does), so a payload
    IS the file the next build writes for that patch (no second mesher or writer; tools/re/lt_live.py `s3d`). LOD 10-12 (the column top seen
    from afar) wait for the settle build, as live terrain's do."""

    def __init__(self):
        self.key = None
        self.a = self.H = None

    def ready(self, build_dir, log, out):
        import lt_ground
        import terrain_gen as tg
        import worldlayout
        argv = lt_ground.pass_argv(build_dir, 9)
        if argv is None:
            raise RuntimeError("%s has no saved terrain pass (work/terrain/gen_*.args.json): build once with this version" % build_dir)
        argv = lt_ground.with_overrides(argv, {})
        if "--sculpt3d" in argv:
            i = argv.index("--sculpt3d")
            argv = argv[:i] + argv[i + 2:]
        argv = [os.path.abspath(out)] + argv[1:] + ["--sculpt3d", os.path.abspath(log)]
        st = os.stat(log)
        key = (tuple(argv), st.st_mtime_ns, st.st_size)
        if key != self.key:
            w = lt_ground.run_world(argv)
            if w != worldlayout.env():
                worldlayout.from_env(w)
            self.a, _opts, self.H = tg.prepare(argv)
            self.key = key
        return self

    def touched(self, since=None):
        """LOD 9 patches (px, pz) whose cache box a stroke with n > since reaches (all strokes when since is None; a record without "n" counts by its line)."""
        import terrain_gen as tg
        import worldlayout
        H = self.H
        if not isinstance(H, Sculpt3dField):
            return []
        m, size = tg.CACHE_MARGIN[9], 512.0
        out = set()
        for i, rec in enumerate(strokes(H.log)):
            if since is not None and int(rec.get("n", i + 1)) <= since:      # (the editor numbers its records; a scripted log counts by line)
                continue
            b = stroke_box(rec)
            if b is None:
                continue
            (a0, b0), (a1, b1) = worldlayout.patch_of(b[0] - m, b[1] - m, size), worldlayout.patch_of(b[2] + m, b[3] + m, size)
            out |= {(px, pz) for px in range(a0, a1 + 1) for pz in range(b0, b1 + 1)}
        return sorted(out)

    def build(self, patches):
        """[(px, pz, path, sha1)] of the patches written into the out folder."""
        import terrain_gen as tg
        res = []
        for px, pz in patches:
            split, _flags = tg.patch_split(self.a, self.H, 9, px, pz)
            tg.native_patch.job_begin()
            try:
                dst, _st, _note = tg.write_patch_ladder(self.a, 9, px, pz, self.H, split)
            finally:
                tg.native_patch.job_end()
            with open(dst, "rb") as f:
                res.append((px, pz, dst, hashlib.sha1(f.read()).hexdigest()))
        return res


# ---------------------------------------------------------------- the scripted sample (S3D-B item 5): strokes made by the kernel's own brushes

class _Brush(ctypes.Structure):
    _fields_ = [("tool", ctypes.c_int32), ("shape", ctypes.c_int32), ("falloff", ctypes.c_int32), ("flags", ctypes.c_uint32), ("radius", ctypes.c_double),
                ("strength", ctypes.c_double), ("hardness", ctypes.c_double), ("param", ctypes.c_double), ("seed", ctypes.c_uint32), ("pad", ctypes.c_uint32),
                ("plane", ctypes.c_double * 4)]


class _Dab(ctypes.Structure):
    _fields_ = [("p", ctypes.c_double * 3), ("n", ctypes.c_double * 3), ("d", ctypes.c_double * 3)]


TOOLS = ["add", "dig", "inflate", "deflate", "smooth", "flatten", "pinch", "crease", "grab", "noise", "fill", "carve", "tunnel", "optimize"]


def kernel_strokes(strokes_in, vs=VS):
    """Runs strokes through the kernel's brushes and returns their op-log lines. strokes_in: [(tool, {radius, strength, hardness, param, shape}, [(p, n), ...])]."""
    import native
    d = native.lib()
    vp = ctypes.c_void_p
    d.s3d_create.argtypes, d.s3d_create.restype = (ctypes.c_double, ctypes.POINTER(vp)), ctypes.c_int32
    d.s3d_stroke_begin.argtypes, d.s3d_stroke_begin.restype = (vp, ctypes.POINTER(_Brush)), ctypes.c_int32
    d.s3d_stroke_dab.argtypes, d.s3d_stroke_dab.restype = (vp, ctypes.POINTER(_Dab)), ctypes.c_int32
    d.s3d_stroke_end.argtypes, d.s3d_stroke_end.restype = (vp, ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)), ctypes.c_int32
    d.s3d_destroy.argtypes, d.s3d_destroy.restype = (vp,), None
    v = vp()
    if d.s3d_create(vs, ctypes.byref(v)):
        raise RuntimeError("s3d_create failed")
    out = []
    try:
        for tool, o, dabs in strokes_in:
            b = _Brush(tool=TOOLS.index(tool), shape=1 if o.get("shape", "capsule") == "capsule" else 0, falloff=0, radius=o["radius"], strength=o.get("strength", 1.0),
                       hardness=o.get("hardness", 0.8), param=o.get("param", 0.0))
            if d.s3d_stroke_begin(v, ctypes.byref(b)):
                raise RuntimeError("s3d_stroke_begin failed")
            for p, n in dabs:
                if d.s3d_stroke_dab(v, ctypes.byref(_Dab(p=(ctypes.c_double * 3)(*p), n=(ctypes.c_double * 3)(*n)))):
                    raise RuntimeError("s3d_stroke_dab failed")
            buf, n_ = ctypes.create_string_buffer(1 << 20), ctypes.c_size_t()
            if d.s3d_stroke_end(v, buf, len(buf), ctypes.byref(n_)):
                raise RuntimeError("s3d_stroke_end failed")
            out.append(buf.value.decode("utf-8"))
    finally:
        d.s3d_destroy(v)
    return out


def sample(H, tunnel, overhang):
    """The scripted sample's strokes over the heightfield H: a road-size bore (radius 7 m, flat floor 3.5 m under the axis) from `tunnel[:2]` to `tunnel[2:]`, its floor
    on the ground at both mouths and straight between them, and an overhang: a 24 m rock lip (radius 6 m) along the contour at `overhang`, its axis 6 m over the ground, so it grows out of
    the slope (on a 40 degree slope the axis is 4.5 m from the hillside) and hangs 4-6 m over the ground below its outer half."""
    x0, z0, x1, z1 = tunnel
    g0, g1 = float(H(np.array([x0]), np.array([z0]))[0]), float(H(np.array([x1]), np.array([z1]))[0])
    n = max(2, int(math.hypot(x1 - x0, z1 - z0) / 2.0) + 1)          # a dab every 2 m along the bore
    dabs = [((x0 + (x1 - x0) * t, g0 + (g1 - g0) * t + 3.5, z0 + (z1 - z0) * t), (0.0, 1.0, 0.0)) for t in np.linspace(0, 1, n)]
    out = [("tunnel", {"radius": 7.0, "strength": 1.0, "hardness": 0.9, "param": 0.5}, dabs)]
    ox, oz = overhang
    e = 2.0
    gx = float((H(np.array([ox + e]), np.array([oz])) - H(np.array([ox - e]), np.array([oz])))[0] / (2 * e))
    gz = float((H(np.array([ox]), np.array([oz + e])) - H(np.array([ox]), np.array([oz - e])))[0] / (2 * e))
    gl = math.hypot(gx, gz) or 1.0
    ux, uz = gx / gl, gz / gl                                             # uphill
    tx, tz = -uz, ux                                                      # along the contour
    lip = []
    for s in np.linspace(-12, 12, 13):
        px, pz = ox + tx * s, oz + tz * s
        gy = float(H(np.array([px]), np.array([pz]))[0])
        lip.append(((px, gy + 6.0, pz), (-ux, 0.0, -uz)))
    out.append(("fill", {"radius": 6.0, "strength": 1.0, "hardness": 0.8}, lip))
    return kernel_strokes(out)


def _heightfield(opts):
    import terrain_gen as tg
    return tg.heightfield(int(opts["--cell"][0]), int(opts["--cell"][1]), 1, 0.0, opts["--heightmap"], "-200,800")


def ground(H, out, step=2.0):
    """The bake's ground (H's base heights: what a missing brick stands for in the build) as raw little-endian float32, row-major from the minimum-x / minimum-z
    corner (north_up 0), for the game's volume (`s3d ground PATH COLS ROWS X0 Z0 STEP NORTH_UP KEY`). Returns those arguments; KEY = the file's first 16 hex of sha1."""
    cols, rows = int(round(H.w / step)) + 1, int(round(H.d / step)) + 1
    xs, zs = H.x0 + np.arange(cols) * step, H.z0 + np.arange(rows) * step
    X, Z = np.meshgrid(xs, zs)
    g = np.asarray(H(X.ravel(), Z.ravel()), np.float32).reshape(rows, cols)
    data = np.ascontiguousarray(g).astype("<f4").tobytes()
    with open(out, "wb") as f:
        f.write(data)
    key = int(hashlib.sha1(data).hexdigest()[:16], 16)
    return [os.path.abspath(out), cols, rows, H.x0, H.z0, step, 0, key]


class _Cell:
    """H seen through one square of the extent: ground() reads x0 / z0 / w / d and calls it."""

    def __init__(self, H, x0, z0, size):
        self.H, self.x0, self.z0, self.w, self.d = H, x0, z0, size, size

    def __call__(self, x, z):
        return self.H(x, z)


COLOUR10_STEP = 4.0


def colour10(build_dir, out_dir, step=COLOUR10_STEP):
    """The build's LOD 10 colour as a world grid (S3D-ENG, live LOD 10): (path, cols, rows, x0, z0, step) of out_dir/colour10.raw, or None
    without LOD 10 files. Every texel of every LOD 10 file gives its colour to the cell under its displaced X / Z; empty cells take the nearest
    filled one."""
    import glob
    import zlib
    import terrain_gen_vanilla as tgv
    files = sorted(glob.glob(os.path.join(build_dir, "out", "terrain", "jc3", "patches", "patch_10_*.streampatch")))
    if not files:
        return None
    boxes = []
    for f in files:
        lod, px, pz = (int(v) for v in os.path.basename(f)[len("patch_"):-len(".streampatch")].split("_"))
        boxes.append((f, lod, px, pz, tgv.patch_box(lod, px, pz)))
    x0 = min(b[4][0] for b in boxes)
    z0 = min(b[4][1] for b in boxes)
    x1 = max(b[4][0] + b[4][2] for b in boxes)
    z1 = max(b[4][1] + b[4][2] for b in boxes)
    cols, rows = int(round((x1 - x0) / step)), int(round((z1 - z0) / step))
    grid = np.zeros((rows, cols), np.uint32)
    have = np.zeros((rows, cols), bool)
    real = tgv.vanilla_read
    try:
        for f, lod, px, pz, (ox, oz, _size) in boxes:
            with open(f, "rb") as fh:
                data = fh.read()
            tgv.vanilla_read = lambda _p, d=data: d
            adf, lib, values, _ = tgv.load_vanilla(lod, px, pz, None)
            tp = tgv._tp(adf, lib, values)
            c = tp["TerrainColorTexture"]
            if not tp["TerrainMesh"] or not c["Width"]:
                continue
            col = np.frombuffer(zlib.decompress(c["Data"].data), np.uint32).reshape(c["Height"], c["Width"])
            m = tgv.Mesh(tp, lod)
            m.tp = tp
            e = m.texels()
            pts = m.surface(e)
            ci = np.clip(e["i"] // 2, 0, c["Width"] - 1)
            cj = np.clip(e["j"] // 2, 0, c["Height"] - 1)
            gx = np.clip(((pts[:, 0] + ox - x0) / step).astype(np.int64), 0, cols - 1)
            gz = np.clip(((pts[:, 2] + oz - z0) / step).astype(np.int64), 0, rows - 1)
            grid[gz, gx] = col[cj, ci]
            have[gz, gx] = True
    finally:
        tgv.vanilla_read = real
    for _ in range(64):                                        # holes: the nearest filled cell (grows one cell a pass)
        if have.all():
            break
        for dz, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            src_have = np.roll(have, (dz, dx), (0, 1))
            src = np.roll(grid, (dz, dx), (0, 1))
            take = ~have & src_have
            grid[take] = src[take]
            have |= take
    path = os.path.join(out_dir, "colour10.raw")
    grid.astype("<u4").tofile(path)
    return "colour10.raw", cols, rows, float(x0), float(z0), float(step)


def rock_rgba():
    """The rock class's LOD 10 colour, A = 0: terrain_gen.VARIANTS["rock"] blended by their weights (what a steep texel averages to)."""
    import terrain_gen as tg
    v = tg.VARIANTS.get("rock") or [(tg.MAT["rock"], 1.0, tg.ALBEDO["rock"])]
    w = sum(e[1] for e in v)
    r, g, b = (int(round(sum(e[1] * e[2][k] for e in v) / w)) for k in range(3))
    return r | g << 8 | b << 16


def preview(build_dir, out_dir, step=2.0, cell=None):
    """What the game's live preview (jc3_sculpt3d.dll, S3D-K) needs to mesh a patch as the build does (build/s3d/board/b-k-eng-one-mesher.md): the
    build's ground as a grid (ground(): ground.raw) and the MeshParams the build's LOD 9 pass used (terrain_gen.MESH after prepare() on the build's
    saved argv; the slope ramp of terrain_mesh_adaptive), written to out_dir/preview.json. Returns its path. The rim of a preview patch is the grid's
    bilinear ground (the build reads the heightmap itself); the settle's exact patch (op s3d) replaces it.
    cell = (CX, CZ): only that 4096 m cell from the build extent's minimum corner (a 65 km world gridded whole is 4.3 GB; one cell 16 MB)."""
    import lt_ground
    import terrain_gen as tg
    import terrain_mesh_adaptive as tma
    import worldlayout
    argv = lt_ground.pass_argv(build_dir, 9)
    if argv is None:
        raise RuntimeError("%s has no saved terrain pass (work/terrain/gen_*.args.json): build once with this version" % build_dir)
    argv = lt_ground.with_overrides(argv, {})
    w = lt_ground.run_world(argv)
    if w != worldlayout.env():
        worldlayout.from_env(w)
    _a, _opts, H = tg.prepare(argv)
    if isinstance(H, Sculpt3dField):      # the ground WITHOUT the sculpt: the game replays the strokes on it (the script runs the module: __main__)
        H = H.base
    os.makedirs(out_dir, exist_ok=True)
    if cell is not None:
        H = _Cell(H, H.x0 + int(cell[0]) * 4096, H.z0 + int(cell[1]) * 4096, 4096)
    g = ground(H, os.path.join(out_dir, "ground.raw"), step)
    a10 = lt_ground.pass_argv(build_dir, 10)                   # live LOD 10 (kind 3): its ring is the LOD 10 pass's grid
    grid10 = int(a10[a10.index("--grid") + 1]) if a10 and "--grid" in a10 else 16
    spec = {"v": 1, "build": os.path.abspath(build_dir),
            "ground": dict(zip(("path", "cols", "rows", "x0", "z0", "step", "north_up", "key"), g)),
            "mesh": {"budget": int(tg.MESH["budget"]), "tol": float(tg.MESH["tol"]), "directions": tg.MESH["directions"], "diagonal": "best",
                     "tan_from": math.tan(math.radians(tma.SLOPE_FROM)), "tan_to": math.tan(math.radians(tma.SLOPE_TO)), "mode": tg.MESH["mode"],
                     "grid_lod10": grid10}}
    c10 = colour10(build_dir, out_dir)                          # live LOD 10 colour (S3D-ENG): the build's own LOD 10 colour
    if c10 is not None:
        spec["colour10"] = dict(zip(("path", "cols", "rows", "x0", "z0", "step"), c10))
        spec["colour10"]["rock_rgba"] = rock_rgba()
    path = os.path.join(out_dir, "preview.json")
    with open(path, "w", encoding="utf-8", newline=chr(10)) as f:
        json.dump(spec, f, indent=1)
    return path


def main(argv):
    if argv[:1] == ["preview"] and len(argv) in (3, 6) and (len(argv) == 3 or argv[3] == "--cell"):
        print(preview(argv[1], argv[2], cell=(int(argv[4]), int(argv[5])) if len(argv) == 6 else None))
        return
    if len(argv) < 2 or argv[0] not in ("info", "sample", "ground"):
        sys.exit(__doc__)
    opts, pos, it = {"--heightmap": "", "--cell": None, "--step": "2", "--tunnel": "-10605,6140,-10380,6140", "--overhang": "-10652,6052"}, [], iter(argv[1:])
    for a in it:
        if a == "--cell":
            opts[a] = (next(it), next(it))
        elif a in opts:
            opts[a] = next(it)
        else:
            pos.append(a)
    if not opts["--heightmap"] or not opts["--cell"] or len(pos) != 1:
        sys.exit(__doc__)
    H = _heightfield(opts)
    if argv[0] == "ground":
        print("s3d ground " + " ".join(str(v) for v in ground(H, pos[0], float(opts["--step"]))))
        return
    if argv[0] == "sample":
        t = [float(v) for v in opts["--tunnel"].split(",")]
        o = [float(v) for v in opts["--overhang"].split(",")]
        lines = sample(H, t, o)
        os.makedirs(os.path.dirname(os.path.abspath(pos[0])), exist_ok=True)
        with open(pos[0], "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(l + "\n" for l in lines))
        print("%s: %d strokes (tunnel %s, overhang at %s)" % (pos[0], len(lines), t, o))
    F = Sculpt3dField(H, load(pos[0]))
    n, box = F.native().solid_info()
    print("replayed %d strokes; changed box x %.1f..%.1f  y %.1f..%.1f  z %.1f..%.1f" % (n, box[0], box[3], box[1], box[4], box[2], box[5]))


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    # run the IMPORTED module, not this __main__ copy: terrain_gen wraps the ground with terrain_sculpt3d.Sculpt3dField, and a second copy of the
    # class makes every isinstance against it miss (2026-11-22: preview() kept the sculpt in the ground it hands the game, which then applied
    # the sculpt twice: spikes in isla_nicla's tunnel)
    import terrain_sculpt3d
    terrain_sculpt3d.main(sys.argv[1:])
