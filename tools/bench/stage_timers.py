"""Per-patch stage timers for `terrain_gen.py --timings FILE` (OP-1). No profiler: a handful of wrappers around the generator's own
functions, installed at run time, so the generator's source and its output bytes stay as they are.

Each wrapped function adds its EXCLUSIVE wall time (its own time minus the time of wrapped functions it calls) to one stage, so the
stages add up to the patch's time and nothing is counted twice. What stays in no stage is "other" (the Python glue of the generator
and every unwrapped helper, H lookups included).

    load        terrain_edit.load: decoding the template patch
    mesh        heightfield_mesh, uniform_mesh, fold_mesh, open_edges: the control mesh
    surface     write_mesh / build_patch: the per-quad loop apart from what has its own stage (texel grids, normals, W slabs, buffers)
    displace    HeightSurface.displace / miss / normal: Newton along the slope directions
    classes     texel_classes, memberships, material_weights, forest_cover, painted_weights: the texel material work
    coast       Coast._window / _kind_window / begin_patch: the distance-transform windows
    climate     Climate.*: zone shares, picks, blends (its coast windows count under coast)
    textures    write_textures: the atlas textures, duplex keys, colours
    zlib        terrain_edit.set_buffer: zlib level 9 of every buffer
    collision   build_collision: BVH + Havok packfile (LOD 9)
    vegetation  trees, far forest, small plants
    audio       audio zones (LOD 9, terrain.audio)
    encode      ADF encode (terrain_edit.save apart from the write)
    write       AdfFile.save (the disk write); the cache copy of a build is not timed

One JSON line per generated patch is appended to the file: {"name", "lod", "px", "pz", "pid", "wall", "cpu", "quads", "stages": {..},
"calls": {..}} (seconds; calls = how often each wrapper ran). summarize() / `python stage_timers.py FILE` sum them per LOD.
Cache hits are not timed. The timers add about 1-2 us per wrapped call (the busiest, displace, runs once per quad), so a timed run is
within about 1 % of an untimed one; bench.py measures the untimed time."""
import json
import os
import sys
import time

STAGES = ("load", "mesh", "surface", "displace", "classes", "coast", "climate", "textures", "zlib", "collision", "vegetation", "audio",
          "encode", "write", "other")

# (module, "name" or "Class.name", stage). A module that is not imported in this process is skipped.
HOOKS = [
    ("terrain_edit", "load", "load"),
    ("terrain_edit", "save", "encode"),
    ("terrain_edit", "encode_instances", "encode"),
    ("terrain_edit", "set_buffer", "zlib"),
    ("avadf", "AdfFile.save", "write"),
    ("terrain_gen", "build_patch", "surface"),
    ("terrain_gen", "texel_classes", "classes"),
    ("terrain_gen", "memberships", "classes"),
    ("terrain_gen", "material_weights", "classes"),
    ("terrain_gen", "forest_cover", "classes"),
    ("terrain_gen", "painted_weights", "classes"),
    ("terrain_gen", "write_textures", "textures"),
    ("terrain_gen", "build_collision", "collision"),
    ("terrain_gen", "build_tree_layer", "vegetation"),
    ("terrain_gen", "build_forest", "vegetation"),
    ("terrain_gen", "plant_lists", "vegetation"),
    ("terrain_gen", "cap_plants", "vegetation"),
    ("terrain_gen", "_set_instances", "vegetation"),
    ("terrain_gen", "build_audio", "audio"),
    ("terrain_mesh_adaptive", "heightfield_mesh", "mesh"),
    ("terrain_mesh_adaptive", "uniform_mesh", "mesh"),
    ("terrain_mesh_adaptive", "open_edges", "mesh"),
    ("terrain_mesh_adaptive", "write_mesh", "surface"),
    ("native_patch", "_geometry_adaptive", "surface"),   # RS-6: the Rust pipeline; its mesher, layout and loop are one call (LOD 9 adaptive: mesh and surface together)
    ("native_patch", "_geometry_grid", "surface"),
    ("native_patch", "_classes", "classes"),             # the windows inside count under "coast"
    ("native_patch", "_buffers", "zlib"),                # the six buffers and their zlib level 9
    ("native_patch", "_collision", "collision"),
    ("terrain_mesh_adaptive", "HeightSurface.displace", "displace"),
    ("terrain_mesh_adaptive", "HeightSurface.miss", "displace"),
    ("terrain_mesh_adaptive", "HeightSurface.normal", "displace"),
    ("terrain_coast", "Coast.begin_patch", "coast"),
    ("terrain_coast", "Coast._window", "coast"),
    ("terrain_coast", "Coast._kind_window", "coast"),
    ("terrain_climate", "Climate.begin", "climate"),
    ("terrain_climate", "Climate.end", "climate"),
    ("terrain_climate", "Climate.shares", "climate"),
    ("terrain_climate", "Climate.uniform", "climate"),
    ("terrain_climate", "Climate.pick", "climate"),
    ("terrain_climate", "Climate.blend", "climate"),
    ("terrain_climate", "Climate.canopy_colour", "climate"),
    ("terrain_climate", "Climate.bank_share", "climate"),
    ("terrain_climate", "Climate.bed_share", "climate"),
    ("terrain_climate", "Climate.materials", "climate"),
    ("terrain_climate", "Climate.pick_trees", "climate"),
]

_state = {"installed": False, "stack": [], "acc": None, "calls": None}
_clock = time.perf_counter


def _wrap(fn, stage, label):
    def wrapper(*args, **kw):
        st = _state["stack"]
        if _state["acc"] is None:                    # outside a timed patch: no cost beyond the call
            return fn(*args, **kw)
        frame = [0.0]
        st.append(frame)
        t0 = _clock()
        try:
            return fn(*args, **kw)
        finally:
            dt = _clock() - t0
            st.pop()
            acc = _state["acc"]
            if acc is not None:
                acc[stage] += dt - frame[0]
                _state["calls"][label] = _state["calls"].get(label, 0) + 1
            if st:
                st[-1][0] += dt
    wrapper.__wrapped__ = fn
    wrapper.__name__ = getattr(fn, "__name__", label)
    return wrapper


def install():
    """Wrap the hooks of every module already imported (call once per process, before the first patch). Returns the labels hooked."""
    if _state["installed"]:
        return []
    _state["installed"] = True
    import importlib
    tg = sys.modules.get("terrain_gen")                # also the alias of __main__ when terrain_gen runs as a script (terrain_gen.py line 57)
    mesh = getattr(tg, "MESH", {}) if tg is not None else {}
    if mesh.get("mode") == "adaptive" or mesh.get("directions", "vertical") != "vertical":
        importlib.import_module("terrain_mesh_adaptive")   # the patches use it anyway; terrain_coast / terrain_climate are in by make_heightfield
    hooked = []
    for mod, qual, stage in HOOKS:
        m = sys.modules.get(mod)
        if m is None:
            continue
        owner, _, attr = qual.rpartition(".")
        obj = getattr(m, owner, None) if owner else m
        fn = getattr(obj, attr, None) if obj is not None else None
        if fn is None or not callable(fn):
            continue
        setattr(obj, attr, _wrap(fn, stage, qual))
        hooked.append(qual)
    return hooked


def begin(path, lod, px, pz):
    """Start timing one patch. Returns a token for finish()."""
    install()
    _state["acc"] = {s: 0.0 for s in STAGES}
    _state["calls"] = {}
    _state["stack"] = []
    return {"path": path, "name": "%02d_%02d_%02d" % (lod, px, pz), "lod": lod, "px": px, "pz": pz, "t0": _clock(), "c0": time.process_time()}


def finish(tok, st=None):
    """End the patch: the stages (seconds), the totals, one line appended to the timings file."""
    wall, cpu = _clock() - tok["t0"], time.process_time() - tok["c0"]
    acc, calls = _state["acc"], _state["calls"]
    _state["acc"] = None
    for k, v in ((st or {}).get("stages") or {}).items():       # RS-9: a patch built by the whole-patch path brings the Rust stages (and its Python parts) itself
        acc[k] = acc.get(k, 0.0) + v
    acc["other"] = max(0.0, wall - sum(v for k, v in acc.items() if k != "other"))
    rec = {"name": tok["name"], "lod": tok["lod"], "px": tok["px"], "pz": tok["pz"], "pid": os.getpid(), "wall": round(wall, 4),
           "cpu": round(cpu, 4), "quads": (st or {}).get("quads"), "stages": {k: round(v, 4) for k, v in acc.items()}, "calls": calls}
    with open(tok["path"], "ab") as f:
        f.write((json.dumps(rec, sort_keys=True) + "\n").encode())
    return rec


def record(path, lod, px, pz, stages, wall, quads):
    """One record for a patch whose stages are known from outside (RS-9: the one process builds patches on Rust threads, where the wrappers above cannot run). `stages` in seconds
    by name; what the wall time holds beyond them is "other". cpu is taken as the wall time (the patch is one thread's work). Returns the record."""
    acc = {s: 0.0 for s in STAGES}
    for k, v in stages.items():
        acc[k] = acc.get(k, 0.0) + v
    acc["other"] = max(0.0, wall - sum(v for k, v in acc.items() if k != "other"))
    rec = {"name": "%02d_%02d_%02d" % (lod, px, pz), "lod": lod, "px": px, "pz": pz, "pid": os.getpid(), "wall": round(wall, 4), "cpu": round(wall, 4), "quads": quads,
           "stages": {k: round(v, 4) for k, v in acc.items()}, "calls": {}}
    with open(path, "ab") as f:
        f.write((json.dumps(rec, sort_keys=True) + "\n").encode())
    return rec


def short(rec):
    """One line for the generator's log: the stages above 2 % of the patch's time."""
    w = rec["wall"] or 1.0
    return "[timings %.2f s: %s]" % (rec["wall"], ", ".join("%s %.2f" % (k, v) for k, v in sorted(rec["stages"].items(), key=lambda kv: -kv[1]) if v > 0.02 * w))


def load(path):
    out = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            out = [json.loads(x) for x in f if x.strip()]
    return out


def summarize(recs):
    """{"lods": {lod: {"patches", "wall", "cpu", "stages": {stage: seconds}}}, "all": {...}} from the records."""
    out = {"lods": {}, "all": {"patches": 0, "wall": 0.0, "cpu": 0.0, "stages": {s: 0.0 for s in STAGES}}}
    for r in recs:
        for key in (str(r["lod"]), None):
            d = out["all"] if key is None else out["lods"].setdefault(key, {"patches": 0, "wall": 0.0, "cpu": 0.0, "stages": {s: 0.0 for s in STAGES}})
            d["patches"] += 1
            d["wall"] += r["wall"]
            d["cpu"] += r["cpu"]
            for s, v in r["stages"].items():
                d["stages"][s] = d["stages"].get(s, 0.0) + v
    return out


def table(recs):
    """Markdown table: one row per LOD (and all), seconds per stage and its share of the patch time."""
    s = summarize(recs)
    rows = [("LOD " + k if k else "all", v) for k, v in sorted(s["lods"].items())] + [("all", s["all"])]
    head = "| LOD | patches | wall s | cpu s | " + " | ".join(STAGES) + " |"
    lines = [head, "| " + " | ".join(["---"] * (4 + len(STAGES))) + " |"]
    for name, d in rows:
        w = d["wall"] or 1.0
        lines.append("| %s | %d | %.1f | %.1f | " % (name, d["patches"], d["wall"], d["cpu"]) +
                     " | ".join("%.1f (%.0f%%)" % (d["stages"].get(k, 0.0), 100 * d["stages"].get(k, 0.0) / w) for k in STAGES) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    print(table(load(sys.argv[1])))
