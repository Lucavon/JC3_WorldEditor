"""Prepare every vanilla-derived file the editor and the builder read, on a fresh clone of the workspace (docs/setup.md
"Preparing the vanilla data").

The workspace must sit inside the Just Cause 3 Steam folder (<JC3>\\workspace): every step reads the game's own archives there and
never writes them. Nothing is downloaded. Python 3.13 with numpy and Pillow.

Usage (from workspace/):
  python tools/editor/setup_vanilla.py                    run every step that is missing or out of date, in dependency order
  python tools/editor/setup_vanilla.py --check            list what is there, missing or out of date; changes nothing (exit 1 = work left)
  python tools/editor/setup_vanilla.py --from <SRC>       first import the derived data from another PC (a copy of its workspace
                                                          folder, or a zip made there with --export), then make what is still missing.
                                                          Refused unless SRC was made from the same game files (version + DLC set:
                                                          the archive list of its build/assets.db matches this game folder's)
  python tools/editor/setup_vanilla.py --export <ZIP>     pack this PC's derived data for --from on another PC (~1 GB)
  python tools/editor/setup_vanilla.py --list             the steps with their outputs and time estimates
  --progress (with a run) / --check --json                for a window that shows the run (the installer, the editor's Setup check):
                                                          --progress adds one line `@@ {json}` per event (plan, step, step_done, done,
                                                          failed) to the normal output; --check --json prints the steps and their states
  options: --only a,b  --skip a,b  --force a,b (redo even when up to date; "all" = every step)  --jobs N (default: all cores)
  python tools/editor/setup_vanilla.py make-names         (maintainer, needs JustCause3_final.pdb and a full setup) refresh the
                                                          committed name lists tools/re/prop_names.txt, tools/re/asset_names.tsv.gz
                                                          and tools/editor/schema/vanilla_src/enums.json

A step is up to date when all its outputs exist and nothing it depends on was redone after it. The record of what ran (the game
files it ran on and the digest of the code that made it) is build/setup_vanilla.json; outputs made by hand before this script existed
count as up to date. A step whose record names other game files (game update, DLC added or removed) or other code (an update of the
editor, an edited tool: code_digest) is redone, and with it every step after it.

Two inputs come from files no fresh PC has, so the repo carries small derived lists instead (both made by `make-names`):
  - asset path names (build/assets.db name table): the Gibbed filelists (community-tools-src/bin, github.com/gibbed/Gibbed.JustCause3,
    zlib licence) plus names mined from the game data -> tools/re/asset_names.tsv.gz. When the filelists are present they are read too.
  - property names (ghidra-projects/out/hashdict.tsv): exe strings + PDB names. The PDBs are never copied or committed; the repo has
    only the property names the vanilla data uses (tools/re/prop_names.txt, from the official PDB), merged with the exe's strings.
    With JustCause3_final.pdb in workspace/ the full dictionary is built instead. --from never imports hashdict.tsv.
"""
import gzip
import dis
import hashlib
import inspect
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import time
import types
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
GAME = os.path.normpath(os.path.join(WS, ".."))
RE = os.path.join(WS, "tools", "re")
sys.path.insert(0, RE)
import srckey  # noqa: E402  (normalised-AST digests: what a step's code is, updater plan UP-4)

DB = os.path.join(WS, "build", "assets.db")
STATE = os.path.join(WS, "build", "setup_vanilla.json")
PROGRESS = False      # --progress: event() prints `@@ {json}` lines
HASHDICT = os.path.join(WS, "ghidra-projects", "out", "hashdict.tsv")
FINAL_PDB = os.path.join(WS, "JustCause3_final.pdb")
PROP_NAMES = os.path.join(RE, "prop_names.txt")
ASSET_NAMES = os.path.join(RE, "asset_names.tsv.gz")
ENUMS_SRC = os.path.join(HERE, "schema", "vanilla_src", "enums.json")
MANIFEST = "setup_vanilla_export.json"
EXE = os.path.join(GAME, "JustCause3.exe")

# Vanilla files the tools read from extracted/ (folder, copy, game paths). copy = which archive copy: "live" = the one the game loads
# (lowest mount priority: DLC < patch < base), "base" = archives_win64. Chosen to match the hand-made folders byte for byte
# (extracted/terrain holds the BASE heightfield; extracted/heightfield_dlc the live one).
EXTRACT = [
    ("extracted/terrain", "base", ["terrain/global_heightfield.rawc"]),
    ("extracted/heightfield_dlc", "live", ["terrain/global_heightfield.rawc"]),
    ("extracted/horizon_dlc", "live", ["textures/landscape/horizon_%d.ddsc" % i for i in range(32)]),
    ("extracted/watermaps_patch6", "live", ["terrain/nv_water_cull_mask.rawc", "terrain/water_gerstner_mod.rawc",
                                            "terrain/water_nvwaveworks_mod.rawc", "textures/water/water_mod.ddsc"]),
    ("extracted/locations_patch", "live", ["locations/world.bin"]),
    ("extracted/map", "live", ["textures/ui/world_map.ddsc"]),
    ("extracted/map_all", "live", ["textures/ui/zoom%d/%d.ddsc" % (z, i) for z in (1, 2, 3) for i in range(4 ** (z + 1))]),
    ("extracted/terrainsystem_dlc", "live", ["climate/terrainsystem.terrainsystemc"]),
    ("extracted/veg_patch1", "live", ["climate/vegetation.vegetationinfo"]),
    ("extracted/roads", "live", ["global/roadgraph.roadgraphc", "global/railroadgraph.roadgraphc",
                                 "locations/world_locations/world_roads/region_02_roads.nl"]),
    ("extracted/spawn_defs", "live", ["settings/spawn_budget_pools.bin"]),
    ("extracted/ocean", "live", ["terrain/jc3/patches/patch_09_09_41.streampatch"]),
    ("extracted/terrocc", "base", ["terrain/jc3/terrain.occludersc"]),
]
# terrain_gen's template patches (TEMPLATE_DIR, TEMPLATES): the clone_c experiment = tools/re/terrain_clone.py of the LOD 12 cell
# (3, 5) into (1, 5) with --vegetation --forest (docs/terrain.md "clone_c (2026-10-16)"), from the base copies. Template -> source.
TEMPLATES = {"patch_09_12_44": "patch_09_28_44", "patch_10_05_20": "patch_10_13_20", "patch_11_02_10": "patch_11_06_10",
             "patch_12_01_05": "patch_12_03_05"}
TEMPLATE_DIR = "build/clone_c/terrain/jc3/patches"
TEMPLATE_SHIFT = (-2 * 4096, 0)      # (1, 5) - (3, 5) LOD 12 cells, metres
ROAD_BLO = "extracted/roads/r02_nl/locations/world_locations/world_roads/region_02_roads.blo"
OCEAN_PHYSICS = "extracted/ocean/unpacked/09_09_41/physics.bin"
PROJ_TYPES = "extracted/terrainsystem_dlc/projection_types.json"


def say(*a):
    print(*a, flush=True)


def rel(p):
    return os.path.relpath(p, WS).replace("\\", "/")


def ws(p):
    return os.path.join(WS, *p.split("/"))


def run(*args, cwd=WS):
    """A tool from tools/ (streams its output); raises on failure."""
    cmd = [sys.executable] + [str(a) for a in args]
    say("  $ python " + " ".join(rel(a) if os.path.isabs(str(a)) and str(a).startswith(WS) else str(a) for a in args))
    r = subprocess.run(cmd, cwd=cwd)
    if r.returncode:
        raise StepFailed("%s exited with %d" % (os.path.basename(str(args[0])), r.returncode))


class StepFailed(Exception):
    pass


# ---------------------------------------------------------------- game identity
def game_archives():
    """[(tab path relative to the game folder, '/' separated, mount priority, entries, total bytes)] of this game folder."""
    from asset_catalog import archives, read_tab
    out = []
    for tab, prio in archives():
        ents = read_tab(os.path.join(GAME, tab))
        out.append((tab.replace("\\", "/"), prio, len(ents), sum(e[2] for e in ents)))
    return sorted(out)


def db_archives(db):
    con = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
    try:
        return sorted(tuple(r) for r in con.execute("SELECT archive, prio, COUNT(*), SUM(size) FROM entry GROUP BY archive, prio"))
    finally:
        con.close()


def fingerprint(arcs):
    return hashlib.sha1(json.dumps(arcs).encode()).hexdigest()[:16]


def archive_diff(mine, theirs):
    a, b = {r[0]: r for r in mine}, {r[0]: r for r in theirs}
    lines = ["  only here:  " + k for k in sorted(set(a) - set(b))] + ["  only there: " + k for k in sorted(set(b) - set(a))]
    lines += ["  differs:    %s (%d files %d B here, %d files %d B there)" % (k, a[k][2], a[k][3], b[k][2], b[k][3])
              for k in sorted(set(a) & set(b)) if a[k] != b[k]]
    return lines


_FP = None


def game_fp():
    global _FP
    if _FP is None:
        _FP = fingerprint(game_archives())
    return _FP


# ---------------------------------------------------------------- state
def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"steps": {}}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(STATE + ".tmp", STATE)


def record(st, name, how, seconds, code=None):
    """code: the digest of the code that made the outputs; default this PC's (code_digest). An import from another PC passes that PC's."""
    st["steps"][name] = {"t": time.time(), "when": time.strftime("%Y-%m-%d %H:%M:%S"), "how": how,
                         "seconds": round(seconds), "game": game_fp(), "code": code or code_digest(BY[name])}
    if not st["steps"][name]["code"]:
        del st["steps"][name]["code"]
    save_state(st)


# ---------------------------------------------------------------- code digests (updater plan UP-4)
CODE_VERSION = 1      # the recipe of code_digest: bump it when it changes what it hashes (every step is then redone once)
_CODE = {}


def _walk_code(fn, funcs, consts, files):
    """What a step function's result can depend on in code, found from its bytecode: the functions of this file it calls (recursively),
    the constants of this file it reads (not the absolute paths of this PC, not private `_` state, not flags), the local modules it
    imports, and the tool scripts it names as "<name>.py" (they run as their own process: steps run(os.path.join(RE, "x.py")) them)."""
    g = globals()
    todo = [fn.__code__]
    while todo:
        co = todo.pop()
        for c in co.co_consts:
            if isinstance(c, types.CodeType):
                todo.append(c)
            for s in (c if isinstance(c, tuple) else (c,)):
                if isinstance(s, str) and s.endswith(".py"):
                    files.update(srckey.module_files(s[:-3]))
        for ins in dis.get_instructions(co):
            if ins.opname == "IMPORT_NAME":
                files.update(srckey.module_files(ins.argval))
        for n in co.co_names:
            v = g.get(n)
            if isinstance(v, types.FunctionType) and v.__module__ == __name__:
                if v not in funcs:
                    funcs.append(v)
                    todo.append(v.__code__)
            elif (n[:1] != "_" and not isinstance(v, bool) and isinstance(v, (str, int, float, tuple, list, dict))
                  and not (isinstance(v, str) and os.path.isabs(v))):
                consts[n] = v


def code_digest(step):
    """sha1 of the code that makes a step's outputs: the normalised AST of its function and of every function of this file it reaches,
    the constants they read, and the import closure (srckey.closure_digest: AST + kernels) of the modules and scripts they use. The same
    on every PC with the same sources (paths are relative, comments and docstrings do not count). A release records it per step
    (tools/release/version.json), so an update says beforehand which game data parts it remakes."""
    if step.name not in _CODE:
        funcs, consts, files = [step.fn], {}, set()
        _walk_code(step.fn, funcs, consts, files)
        files.discard(os.path.abspath(__file__))
        h = hashlib.sha1(b"setup_vanilla code %d\n" % CODE_VERSION)
        for f in sorted(funcs, key=lambda f: f.__name__):
            h.update(f.__name__.encode() + b"\0" + srckey.native.normalised_ast(textwrap.dedent(inspect.getsource(f)).encode()).encode() + b"\n")
        for k in sorted(consts):
            h.update(("%s=%r\n" % (k, consts[k])).encode())
        if files:
            h.update(srckey.closure_digest(sorted(files))[0].encode())
        _CODE[step.name] = h.hexdigest()
    return _CODE[step.name]


def code_digests():
    """{step name: code_digest} of every step."""
    return {s.name: code_digest(s) for s in STEPS}


# ---------------------------------------------------------------- steps
class Step:
    def __init__(self, name, minutes, deps, outputs, fn, about, imports=None, export=True):
        self.name, self.minutes, self.deps, self._outputs, self.fn, self.about = name, minutes, deps, outputs, fn, about
        self._imports = imports
        self.export = export          # copied by --export / --from

    def outputs(self):
        return self._outputs() if callable(self._outputs) else self._outputs

    def imports(self):
        """Paths (files or folders) --from copies; default = the outputs."""
        return self._imports() if callable(self._imports) else (self._imports or self.outputs())


def exists(p):
    q = ws(p)
    return os.path.isdir(q) and bool(os.listdir(q)) if p.endswith("/") else os.path.isfile(q)


def status(step, st, steps):
    """("ok" | "present" | "missing" | "stale", detail)."""
    missing = [p for p in step.outputs() if not exists(p)]
    if missing:
        return "missing", "%d of %d outputs missing (e.g. %s)" % (len(missing), len(step.outputs()), missing[0])
    r = st["steps"].get(step.name)
    if r and r.get("game") != game_fp():
        return "stale", "made from other game files (game updated or DLC set changed)"
    if r and r.get("code") and r["code"] != code_digest(step):
        return "stale", "the code that makes it changed (an update of the editor or an edited tool)"
    if step.name == "assets_db" and not r:
        try:
            if fingerprint(db_archives(DB)) != game_fp():
                return "stale", "build/assets.db does not match this game folder's archives"
        except sqlite3.Error as e:
            return "stale", "build/assets.db unreadable (%s)" % e
    mine = r["t"] if r else min(os.path.getmtime(ws(p)) for p in step.outputs())
    for d in step.deps:
        dr = st["steps"].get(d)
        if dr and dr["t"] > mine + 1:
            return "stale", "%s was redone after it" % d
    if r:
        return "ok", "%s %s" % (r["how"], r["when"])
    return "present", "made before setup_vanilla.py (kept)"


# --- assets.db
def step_assets_db(jobs):
    tmp = DB + ".part"
    for p in (tmp, tmp + "-journal"):
        if os.path.exists(p):
            os.remove(p)
    run(os.path.join(RE, "asset_catalog.py"), "build", tmp)            # every .tab/.arc + the Gibbed filelists if present
    if os.path.exists(ASSET_NAMES):
        n = add_shipped_names(tmp)
        say("  names from %s: %d" % (rel(ASSET_NAMES), n))
    else:
        say("  %s missing: mining names from the game data (~10 min)" % rel(ASSET_NAMES))
        run(os.path.join(RE, "asset_names.py"), tmp)
    run(os.path.join(RE, "asset_bundles.py"), tmp)                      # bundle contents (bentry) + their inner names
    run(os.path.join(RE, "asset_catalog.py"), "stats", tmp)
    os.replace(tmp, DB)


def add_shipped_names(db):
    """asset_names.tsv.gz (source TAB name) -> the name table, kept only where the hash is an archive entry (asset_catalog.add_names)."""
    from asset_catalog import add_names
    by = {}
    with gzip.open(ASSET_NAMES, "rt", encoding="utf-8") as f:
        for line in f:
            src, _, name = line.rstrip("\n").partition("\t")
            by.setdefault(src, []).append(name)
    con = sqlite3.connect(db)
    n = sum(add_names(con, names, src) for src, names in sorted(by.items()))
    con.commit()
    con.close()
    return n


# --- property names
def build_hashdict(out=HASHDICT, verbose=True):
    """hashdict.tsv from the exe's strings + the official PDB when it is in workspace/ + the committed property names. Also called by
    vanilla_tables.ensure() when the dictionary is missing."""
    pdb = FINAL_PDB if os.path.exists(FINAL_PDB) else "-"
    if verbose:
        say("  property names: exe strings%s + %s" % (" + JustCause3_final.pdb" if pdb != "-" else "", rel(PROP_NAMES)))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    args = [os.path.join(RE, "hash_names.py"), "build", EXE, pdb, out + ".part"]
    if os.path.exists(PROP_NAMES):
        args += ["--extra", PROP_NAMES]
    run(*args)
    os.replace(out + ".part", out)


def step_hashdict(jobs):
    build_hashdict()


# --- extracted/
def extract_paths():
    return [d + "/" + p for d, _, ps in EXTRACT for p in ps]


def step_extract(jobs):
    from asset_catalog import hashlittle
    con = sqlite3.connect(DB)
    n = b = 0
    for d, copy, paths in EXTRACT:
        for p in paths:
            rows = con.execute("SELECT archive, offset, size, prio FROM entry WHERE hash = ? ORDER BY prio",
                               (hashlittle(p.encode()),)).fetchall()
            if copy == "base":
                rows = [r for r in rows if r[0].startswith("archives_win64/")]
            if not rows:
                raise StepFailed("%s: not in the game's archives (%s copy)" % (p, copy))
            data = read_arc(*rows[0][:3])
            dst = ws(d + "/" + p)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as f:
                f.write(data)
            n += 1
            b += len(data)
    say("  %d files, %.0f MB" % (n, b / 2 ** 20))


def read_arc(archive, off, size):
    with open(os.path.join(GAME, archive[:-4] + ".arc"), "rb") as f:
        f.seek(off)
        return f.read(size)


def step_navmesh(jobs):
    run(os.path.join(RE, "navmesh.py"), "extract", GAME, ws("extracted/navmesh_all"))


def step_derived(jobs):
    """Files the tools read that are decoded from extracted ones (no game path of their own)."""
    # projection_types.json: ShaderRules[i].ProjectionType of climate/terrainsystem.terrainsystemc (docs/terrain.md, blend emulation);
    # the 505 rules without a name are unused slots and count as 0 (11 of them carry a type; the hand-made file has 0 there)
    sys.path.insert(0, os.path.join(WS, "tools", "adf"))
    from avadf import AdfFile, decode_instance
    adf = AdfFile.load(ws("extracted/terrainsystem_dlc/climate/terrainsystem.terrainsystemc"))
    rules = decode_instance(adf, adf.instances[1], adf.type_library())["ShaderRules"]
    with open(ws(PROJ_TYPES), "w") as f:
        json.dump([int(r["ProjectionType"]) if r["Name"] else 0 for r in rules], f)
    say("  %s: %d materials" % (PROJ_TYPES, len(rules)))
    # region_02_roads.blo: a member of the live region_02_roads.nl (r6_build ROAD_TEMPLATE_BLO)
    from asset_bundles import sarc_entries
    from asset_names import aaf_decompress
    d = aaf_decompress(open(ws("extracted/roads/locations/world_locations/world_roads/region_02_roads.nl"), "rb").read())
    want = "locations/world_locations/world_roads/region_02_roads.blo"
    hit = [(o, s) for nm, o, s in sarc_entries(d) if nm == want and o]
    if not hit:
        raise StepFailed("region_02_roads.nl holds no %s" % want)
    os.makedirs(os.path.dirname(ws(ROAD_BLO)), exist_ok=True)
    with open(ws(ROAD_BLO), "wb") as f:
        f.write(d[hit[0][0]:hit[0][0] + hit[0][1]])
    say("  %s: %d B" % (ROAD_BLO, hit[0][1]))
    # ocean physics.bin: the collision packfile of patch 09_09_41 (terrain_physics.PACK_TEMPLATE)
    out = os.path.dirname(ws(OCEAN_PHYSICS))
    run(os.path.join(RE, "terrain_unpack.py"), ws("extracted/ocean/terrain/jc3/patches/patch_09_09_41.streampatch"), out)


def step_templates(jobs):
    from asset_catalog import hashlittle
    import terrain_clone
    con = sqlite3.connect(DB)
    tmp = ws("build/setup_vanilla_tmp/clone_src")
    os.makedirs(tmp, exist_ok=True)
    os.makedirs(ws(TEMPLATE_DIR), exist_ok=True)
    for dst, src in sorted(TEMPLATES.items()):
        p = "terrain/jc3/patches/%s.streampatch" % src
        row = con.execute("SELECT archive, offset, size FROM entry WHERE hash = ? AND archive LIKE 'archives_win64/%' ORDER BY prio",
                          (hashlittle(p.encode()),)).fetchone()
        if not row:
            raise StepFailed(p + ": not in archives_win64")
        sp = os.path.join(tmp, src + ".streampatch")
        with open(sp, "wb") as f:
            f.write(read_arc(*row))
        kept = terrain_clone.clone_file(sp, ws(TEMPLATE_DIR + "/" + dst + ".streampatch"), TEMPLATE_SHIFT[0], TEMPLATE_SHIFT[1],
                                        True, True)
        say("  %s <- %s (%s)" % (dst, src, ", ".join(sorted(set(kept)))))
    shutil.rmtree(ws("build/setup_vanilla_tmp"), ignore_errors=True)


def step_landmarks(jobs):
    run(os.path.join(RE, "landmark.py"), "extract")


def step_census(jobs):
    run(os.path.join(RE, "r5_census.py"), "all", "-j", jobs)


def step_bridges(jobs):
    for s in ("b1_extract.py", "b1_analyze.py", "b1_table.py"):     # the vanilla bridges bridge_place.spans() offers (build/b1)
        run(os.path.join(RE, s))


def step_houses(jobs):
    run(os.path.join(RE, "hl_census.py"))                   # every vanilla building -> build/hl/census.pkl
    run(os.path.join(RE, "house_lib.py"), "export")       # the house library the editor lists (build/house_lib)


def step_palette(jobs):
    run(os.path.join(RE, "asset_closure.py"), "palette", DB, ws("build/palette.json.part"))
    os.replace(ws("build/palette.json.part"), ws("build/palette.json"))


def step_tables(jobs):
    for p in ("tools/editor/schema/vanilla/index.json", "build/r9/r9_prophist.pkl"):    # ensure() keeps them when newer than its inputs
        if os.path.exists(ws(p)):
            os.remove(ws(p))
    run(os.path.join(HERE, "vanilla_tables.py"), "ensure")


def step_catalog(jobs):
    run(os.path.join(HERE, "model_catalog.py"), "ensure")


def step_scenery(jobs):
    run(os.path.join(RE, "scenery_index.py"), "build")


def step_collision(jobs):
    run(os.path.join(RE, "vanilla_collision_index.py"), "ensure")


def step_events(jobs):
    run(os.path.join(HERE, "event_targets.py"))


def step_texts(jobs):
    run(os.path.join(HERE, "game_texts.py"), "--hud")


def step_vanilla_index(jobs):
    run(os.path.join(HERE, "vanilla_index.py"), "tiles")


def step_previews(jobs):
    run(os.path.join(HERE, "model_previews.py"), "batch", "--jobs", jobs)


STEPS = [
    Step("assets_db", 4, [], ["build/assets.db"], step_assets_db,
         "asset catalogue: every file of every archive, names, bundle contents (asset_catalog, asset_bundles)"),
    Step("hashdict", 1, [], ["ghidra-projects/out/hashdict.tsv"], step_hashdict,
         "property-name dictionary (hash_names.py: exe strings + prop_names.txt [+ official PDB])", export=False),
    Step("extract", 1, ["assets_db"], extract_paths, step_extract, "vanilla files the tools read from extracted/"),
    Step("navmesh", 1, [], ["extracted/navmesh_all/"], step_navmesh, "vanilla navmesh tiles (navmesh.py extract)"),
    Step("derived", 1, ["extract"], [PROJ_TYPES, ROAD_BLO, OCEAN_PHYSICS], step_derived,
         "decoded helpers: material projection types, road template .blo, ocean collision template",
         imports=lambda: [PROJ_TYPES, ROAD_BLO, "extracted/ocean/unpacked/09_09_41/"]),
    Step("templates", 1, ["assets_db"], [TEMPLATE_DIR + "/" + t + ".streampatch" for t in sorted(TEMPLATES)], step_templates,
         "terrain generator template patches (build/clone_c)"),
    Step("landmarks", 1, ["assets_db"], ["build/r3/vanilla/landmarks_gen.bl.sarc", "build/r3/vanilla/landmarks_gen.blo"],
         step_landmarks, "vanilla landmark list (landmark.py extract)", imports=["build/r3/vanilla/"]),
    Step("census", 6, ["assets_db"], ["build/r5_census/" + f for f in ("locations.csv", "locations_full.csv", "objects.npz",
                                                                         "content.pkl", "summary.json")],
         step_census, "census of every vanilla location (r5_census.py all)", imports=["build/r5_census/"]),
    Step("bridges", 1, ["assets_db", "census", "hashdict"], ["build/b1/locations.json", "build/b1/table.csv"], step_bridges,
         "vanilla bridges for Add > Bridge (b1_extract, b1_analyze, b1_table)",
         imports=["build/b1/" + f for f in ("locations.json", "table.csv", "table.md", "bridges.json", "bridges.csv")]),
    Step("houses", 3, ["assets_db", "census"], ["build/house_lib/index.json"], step_houses,
         "vanilla house library for Add > Building (hl_census, house_lib export)",
         imports=["build/house_lib/", "build/hl/census.pkl"]),
    Step("palette", 2, ["assets_db"], ["build/palette.json"], step_palette, "every vanilla model with its files (asset_closure palette)"),
    Step("tables", 1, ["assets_db", "census", "hashdict"], ["tools/editor/schema/vanilla/index.json"], step_tables,
         "vanilla value tables for the property window (vanilla_tables.py)", imports=["tools/editor/schema/vanilla/", "build/r9/r9_prophist.pkl"]),
    Step("catalog", 1, ["palette", "census"], ["build/cache/model_catalog.json"], step_catalog, "model catalogue (model_catalog.py)"),
    Step("scenery", 1, ["census"], ["build/cache/scenery_index.json"], step_scenery, "decal / effect / speaker presets (scenery_index.py)"),
    Step("collision", 1, ["assets_db"], ["build/cache/vanilla_collision.json"], step_collision, "which location holds each model's vanilla collision (vanilla_collision_index.py)"),
    Step("events", 1, ["tables", "hashdict"], ["build/cache/event_targets.json"], step_events, "vanilla event targets (event_targets.py)"),
    Step("texts", 1, ["assets_db"], ["build/cache/text_hud.json"], step_texts, "the game's HUD texts (game_texts.py --hud)"),
    Step("vanilla_index", 1, ["census", "catalog"], ["build/cache/vanilla_index/manifest.json"], step_vanilla_index,
         "vanilla objects on the map, Pick in the game (vanilla_index.py tiles)", imports=["build/cache/vanilla_index/"]),
    Step("previews", 2, ["catalog"], ["build/cache/previews/"], step_previews, "model browser thumbnails (model_previews.py batch)"),
]
BY = {s.name: s for s in STEPS}


def fmt_min(m):
    return "%d min" % m if m < 90 else "%.1f h" % (m / 60)


# ---------------------------------------------------------------- commands
def preflight():
    """Problems that stop every step: the game folder, Python packages. Returns a list of lines (empty = fine). The checks are the
    doctor's (tools/setup/doctor.py), which the installer and the editor's Setup check show as rows."""
    sys.path.insert(0, os.path.join(WS, "tools", "setup"))
    import doctor
    rows = doctor.rows(doctor.Ctx(ws=WS, game=GAME), checks=(doctor.check_game, doctor.check_python))
    return ["%s: %s%s" % (r["title"], r["detail"], "  ->  " + r["fix"] if r["fix"] else "")
            for r in rows if r["state"] == "bad" and r["id"] in ("game.folder", "python.version", "python.packages")]


def event(kind, **data):
    """--progress: one machine-readable line per event, beside the text."""
    if PROGRESS:
        data["event"] = kind
        print("@@ " + json.dumps(data), flush=True)


def check(st, quiet=False):
    todo = []
    for s in STEPS:
        state, why = status(s, st, BY)
        if state in ("missing", "stale"):
            todo.append(s)
        if not quiet:
            say("  %-10s %-8s %s" % (s.name, state, why))
    return todo


def plan(st, only, skip, force):
    """Steps to run, in order: missing / stale / forced ones, and everything downstream of a step that runs."""
    out, redo = [], set()
    for s in STEPS:
        if (only and s.name not in only) or s.name in skip:
            continue
        state, _ = status(s, st, BY)
        if "all" in force or s.name in force or state in ("missing", "stale") or any(d in redo for d in s.deps):
            out.append(s)
            redo.add(s.name)
    return out


def run_steps(todo, st, jobs):
    total = sum(s.minutes for s in todo)
    say("%d step(s) to run, about %s in all: %s" % (len(todo), fmt_min(total), ", ".join(s.name for s in todo)))
    event("plan", minutes=total, steps=[{"name": s.name, "about": s.about, "minutes": s.minutes} for s in todo])
    t_all = time.time()
    left = total
    for i, s in enumerate(todo, 1):
        for d in s.deps:
            if status(BY[d], st, BY)[0] in ("missing", "stale"):
                raise StepFailed("%s needs %s first (skipped or failed)" % (s.name, d))
        say("\n[%d/%d] %s: %s (about %s; about %s left in all)" % (i, len(todo), s.name, s.about, fmt_min(s.minutes), fmt_min(left)))
        event("step", name=s.name, about=s.about, index=i, total=len(todo), minutes=s.minutes, left_minutes=left)
        t0 = time.time()
        s.fn(str(jobs))
        miss = [p for p in s.outputs() if not exists(p)]
        if miss:
            raise StepFailed("%s ran but did not make %s" % (s.name, ", ".join(miss[:3])))
        record(st, s.name, "built", time.time() - t0)
        left -= s.minutes
        say("[%d/%d] %s done in %.0f s" % (i, len(todo), s.name, time.time() - t0))
        event("step_done", name=s.name, index=i, total=len(todo), seconds=round(time.time() - t0), left_minutes=left)
    say("\nall done in %.0f min" % ((time.time() - t_all) / 60))
    event("done", seconds=round(time.time() - t_all))


class Source:
    """--from: another PC's workspace folder or an --export zip."""

    def __init__(self, path):
        self.zip = None
        if os.path.isfile(path):
            self.zip = zipfile.ZipFile(path)
            names = set(self.zip.namelist())
            if MANIFEST not in names:
                raise SystemExit("%s: not made by setup_vanilla.py --export (no %s)" % (path, MANIFEST))
            self.manifest = json.loads(self.zip.read(MANIFEST))
            self.files = {n for n in names if not n.endswith("/")}
            self.archives = [tuple(a) for a in self.manifest["archives"]]
            self.code = self.manifest.get("code", {})
        else:
            root = path
            if not os.path.exists(os.path.join(root, "build", "assets.db")) and os.path.exists(
                    os.path.join(root, "workspace", "build", "assets.db")):
                root = os.path.join(root, "workspace")
            if not os.path.exists(os.path.join(root, "build", "assets.db")):
                raise SystemExit("%s: no build/assets.db there (give the other PC's workspace folder or an --export zip)" % path)
            if os.path.normcase(os.path.abspath(root)) == os.path.normcase(WS):
                raise SystemExit("--from: that is this workspace")
            self.root = root
            self.archives = db_archives(os.path.join(root, "build", "assets.db"))
            try:
                with open(os.path.join(root, "build", "setup_vanilla.json"), encoding="utf-8") as f:
                    self.code = {n: r["code"] for n, r in json.load(f).get("steps", {}).items() if r.get("code")}
            except (OSError, ValueError, AttributeError):
                self.code = {}
        self.name = path

    def has(self, p):
        """Every file under p (a file or a folder ending in /), or [] when missing."""
        if self.zip:
            return sorted(n for n in self.files if (n.startswith(p) if p.endswith("/") else n == p))
        q = os.path.join(self.root, *p.split("/"))
        if p.endswith("/"):
            if not os.path.isdir(q):
                return []
            return sorted(rel_to(os.path.join(dp, f), self.root) for dp, _, fs in os.walk(q) for f in fs)
        return [p] if os.path.isfile(q) else []

    def copy(self, p, dst):
        tmp = dst + ".part"
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if self.zip:
            with self.zip.open(p) as a, open(tmp, "wb") as b:
                shutil.copyfileobj(a, b, 1 << 20)
        else:
            shutil.copyfile(os.path.join(self.root, *p.split("/")), tmp)     # fresh mtime: newer than the scripts it was made by
        os.replace(tmp, dst)


def rel_to(p, root):
    return os.path.relpath(p, root).replace("\\", "/")


def safe(p):
    return not (p.startswith(("/", "\\")) or ":" in p or ".." in p.replace("\\", "/").split("/"))


def import_from(path, st, force):
    src = Source(path)
    mine = game_archives()
    if src.archives != mine:
        say("--from %s: made from other game files, not imported:" % path)
        for line in archive_diff(mine, src.archives)[:20]:
            say(line)
        raise SystemExit("Both PCs need the same game version and the same DLCs (or run setup_vanilla.py without --from).")
    say("importing from %s (same game files: %d archives)" % (path, len(mine)))
    for s in STEPS:
        if not s.export:
            continue
        state, _ = status(s, st, BY)
        if state in ("ok", "present") and s.name not in force and "all" not in force:
            say("  %-10s here already" % s.name)
            continue
        files = []
        for p in s.imports():
            got = src.has(p)
            if not got and p in s.outputs():
                files = None
                break
            files += got
        if not files or any(not safe(f) for f in files):
            say("  %-10s not in the source" % s.name)
            continue
        t0, size = time.time(), 0
        for f in files:
            src.copy(f, ws(f))
            size += os.path.getsize(ws(f))
        if any(not exists(p) for p in s.outputs()):
            say("  %-10s incomplete in the source" % s.name)
            continue
        # the code digest of the PC that made it (an older export has none: then this PC's, as before)
        record(st, s.name, "imported from %s" % os.path.basename(path.rstrip("\\/")), time.time() - t0, code=src.code.get(s.name))
        say("  %-10s imported (%d files, %.0f MB)" % (s.name, len(files), size / 2 ** 20))


def export_zip(path, st):
    if not os.path.exists(DB):
        raise SystemExit("nothing to export: build/assets.db missing")
    arcs = db_archives(DB)
    if fingerprint(arcs) != game_fp():
        raise SystemExit("build/assets.db does not match this game folder; run setup_vanilla.py first")
    files, steps = [], []
    for s in STEPS:
        if not s.export or status(s, st, BY)[0] not in ("ok", "present"):
            continue
        steps.append(s.name)
        for p in s.imports():
            q = ws(p)
            if p.endswith("/"):
                files += [rel(os.path.join(dp, f)) for dp, _, fs in os.walk(q) for f in fs]
            elif os.path.isfile(q):
                files.append(p)
    code = {n: st["steps"].get(n, {}).get("code") for n in steps}
    manifest = {"format": 1, "made": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": steps, "archives": arcs,
                "code": {n: c for n, c in code.items() if c}}
    say("exporting %d steps (%s), %d files, %.0f MB uncompressed -> %s" % (
        len(steps), ", ".join(steps), len(files), sum(os.path.getsize(ws(f)) for f in files) / 2 ** 20, path))
    with zipfile.ZipFile(path + ".part", "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr(MANIFEST, json.dumps(manifest, indent=1))
        for i, f in enumerate(sorted(files)):
            z.write(ws(f), f)
            if i % 2000 == 0:
                say("  %d/%d" % (i, len(files)))
    os.replace(path + ".part", path)
    say("done: %s (%.0f MB). On the other PC:  python tools/editor/setup_vanilla.py --from %s" % (
        path, os.path.getsize(path) / 2 ** 20, os.path.basename(path)))


# ---------------------------------------------------------------- maintainer: the committed name lists
def make_names():
    """prop_names.txt: for every property hash the vanilla data uses (the prophist counts, every name in the schema files and the
    generated tables), the first and last candidate of the full dictionary from the exe + the official PDB (the two names
    rtpc.names() / vanilla_tables.load_names() pick); merged into the exe-only dictionary they resolve exactly as the full one.
    asset_names.tsv.gz: the name table of build/assets.db. enums.json: vanilla_tables.enums() from the official PDB."""
    import pickle
    import re
    from asset_catalog import hashlittle
    if not os.path.exists(FINAL_PDB):
        raise SystemExit("make-names needs %s" % FINAL_PDB)
    full = ws("build/setup_vanilla_tmp/hashdict_final.tsv")
    os.makedirs(os.path.dirname(full), exist_ok=True)
    run(os.path.join(RE, "hash_names.py"), "build", EXE, FINAL_PDB, full)
    want = set()
    for props in pickle.load(open(ws("build/r9/r9_prophist.pkl"), "rb")).values():
        want.update(h for h, _ in props)
    strings = set()

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                strings.add(k)
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, str):
            strings.add(v)
    for root in (os.path.join(HERE, "schema"), ws("build/cache/event_targets.json")):
        files = [root] if os.path.isfile(root) else [os.path.join(dp, f) for dp, _, fs in os.walk(root) for f in fs if f.endswith(".json")]
        for f in files:
            try:
                walk(json.load(open(f, encoding="utf-8")))
            except ValueError:
                pass
    for s in strings:
        if re.fullmatch(r"[0-9A-F]{8}", s):
            want.add(int(s, 16))
        for part in [s] + s.split("."):           # "<Class>.<property>" keys
            want.add(hashlittle(part.encode("latin-1", "replace")))
    def ends(path, keys):
        f, l_ = {}, {}
        for line in open(path, encoding="latin-1"):
            h, _, n = line.rstrip("\n").partition("\t")
            if len(h) == 8 and int(h, 16) in keys:
                f.setdefault(int(h, 16), n)
                l_[int(h, 16)] = n
        return f, l_
    first, last = ends(full, want)
    exe_only = ws("build/setup_vanilla_tmp/hashdict_exe.tsv")
    run(os.path.join(RE, "hash_names.py"), "build", EXE, "-", exe_only)
    ef, el = ends(exe_only, set(first))
    need = [k for k in first if ef.get(k) != first[k] or el.get(k) != last[k]]       # only what the exe's strings get wrong
    names = sorted({first[k] for k in need} | {last[k] for k in need})
    names = [n for n in names if n and n.isprintable() and "\t" not in n]
    with open(PROP_NAMES, "w", encoding="ascii", errors="replace", newline="\n") as f:
        f.write("".join(n + "\n" for n in names))
    say("%s: %d names (the vanilla data uses %d named hashes, the exe's strings alone name %d of them right)" % (
        rel(PROP_NAMES), len(names), len(first), len(first) - len(need)))
    # check: exe-only + the list resolves every wanted hash as the full dictionary does (first- and last-wins)
    test = ws("build/setup_vanilla_tmp/hashdict_test.tsv")
    run(os.path.join(RE, "hash_names.py"), "build", EXE, "-", test, "--extra", PROP_NAMES)
    tf, tl = {}, {}
    for line in open(test, encoding="latin-1"):
        h, _, n = line.rstrip("\n").partition("\t")
        if len(h) == 8 and int(h, 16) in first:
            tf.setdefault(int(h, 16), n)
            tl[int(h, 16)] = n
    bad = [k for k in first if tf.get(k) != first[k] or tl.get(k) != last[k]]
    say("check: %d of %d hashes resolve differently" % (len(bad), len(first)))
    con = sqlite3.connect(DB)
    rows = sorted((n, s) for n, s in con.execute("SELECT name, source FROM name"))
    with open(ASSET_NAMES, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0, filename="") as g:  # same bytes for same rows
        g.write("".join("%s\t%s\n" % (s, n) for n, s in rows).encode("utf-8"))
    say("%s: %d names, %.0f KB" % (rel(ASSET_NAMES), len(rows), os.path.getsize(ASSET_NAMES) / 1024))
    import vanilla_tables
    en = vanilla_tables.enums(FINAL_PDB)
    with open(ENUMS_SRC, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"format": 1, "about": "vanilla_tables.enums() from JustCause3_final.pdb (setup_vanilla.py make-names): used when "
                                         "no PDB is in workspace/", "enums": en}, f, indent=1)
    say("%s: %d enums" % (rel(ENUMS_SRC), len(en)))
    shutil.rmtree(ws("build/setup_vanilla_tmp"), ignore_errors=True)


def opt_set(argv, name):
    return set(argv[argv.index(name) + 1].split(",")) if name in argv else set()


def main(argv):
    if argv[:1] == ["make-names"]:
        make_names()
        return 0
    if "--list" in argv:
        for s in STEPS:
            outs = s.outputs()
            say("%-10s ~%-6s after %-28s %s\n%12s-> %s" % (s.name, fmt_min(s.minutes), ",".join(s.deps) or "-", s.about, "",
                                                           ", ".join(outs[:3]) + (" (+%d)" % (len(outs) - 3) if len(outs) > 3 else "")))
        return 0
    only, skip, force = opt_set(argv, "--only"), opt_set(argv, "--skip"), opt_set(argv, "--force")
    unknown = (only | skip | force) - set(BY) - {"all"}
    if unknown:
        raise SystemExit("unknown step(s): %s (see --list)" % ", ".join(sorted(unknown)))
    jobs = int(argv[argv.index("--jobs") + 1]) if "--jobs" in argv else (os.cpu_count() or 4)
    global PROGRESS
    PROGRESS = "--progress" in argv
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")       # the tools' pools: numpy's OpenBLAS commits 32 MB per CPU thread in each process (steps/context.py run)
    bad = preflight()
    if bad:
        for b in bad:
            say("ERROR: " + b)
        event("failed", error="; ".join(bad))
        return 2
    st = load_state()
    if "--check" in argv and "--json" in argv:
        todo = plan(st, only, skip, force)
        print(json.dumps({"steps": [dict(zip(("state", "why"), status(s, st, BY)), name=s.name, about=s.about, minutes=s.minutes) for s in STEPS],
                          "todo": [s.name for s in todo], "todo_minutes": sum(s.minutes for s in todo)}, indent=1))
        return 1 if todo else 0
    say("workspace %s\ngame      %s (archives %s)" % (WS, GAME, game_fp()))
    if "--check" in argv:
        check(st)
        todo = plan(st, only, skip, force)
        if todo:
            say("\n%d step(s) to run, about %s: python tools/editor/setup_vanilla.py" % (len(todo), fmt_min(sum(s.minutes for s in todo))))
            return 1
        say("\neverything is up to date")
        return 0
    if "--export" in argv:
        export_zip(os.path.abspath(argv[argv.index("--export") + 1]), st)
        return 0
    if "--from" in argv:
        import_from(argv[argv.index("--from") + 1], st, force)
        force = set()
    todo = plan(st, only, skip, force)
    if not todo:
        say("everything is up to date (--check lists it)")
        event("done", seconds=0)
        return 0
    try:
        run_steps(todo, st, jobs)
    except StepFailed as e:
        say("\nSETUP FAILED: %s\n(fix it and run setup_vanilla.py again: finished steps are kept)" % e)
        event("failed", error=str(e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
