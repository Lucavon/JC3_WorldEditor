"""Build context shared by the builder (build.py) and its steps (steps/<step>.py): paths, the Build object (stamps, tool
runs, concurrency) and small helpers."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # tools/editor
sys.path.insert(0, HERE)
import jc3proj as jp  # noqa: E402
import detail  # noqa: E402
import naming  # noqa: E402
import project_paths  # noqa: E402
import veg_preset  # noqa: E402

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
RE = os.path.join(WS, "tools", "re")
ADF = os.path.join(WS, "tools", "adf")
sys.path.insert(0, RE)
import propfile  # noqa: E402,F401  (steps import it from here)
import srckey  # noqa: E402  (OP-3: normalised-AST digests, stat-keyed file hashes)
import worldlayout  # noqa: E402


STEP_WORKERS = 8       # build.py --step-workers N: how many leaf steps (terrain, maps, pda, navmesh ...) run at the same time (W0a: 1 on a 65 km layer,
                       # where each already uses every core and a pool of processes of its own)
PROGRESS = False       # build.py --progress: one "@progress {json}" line per step start / end (the editor's progress bar)


def progress(ev, **kw):
    """Machine-readable progress line (only with --progress; the default output stays as it was)."""
    if PROGRESS:
        print("@progress " + json.dumps(dict(ev=ev, t=round(time.time(), 2), **kw)), flush=True)


SAID = {}            # step -> the issues it printed since Build.step started its fn()


def issue(severity, step, msg, entity=None, pos=None):
    """C1 (wave 3): one machine-readable build issue line for the editor's map pins and Full-log filter.
    `severity` "error" | "warning"; `entity` = entity id or name (or None); `pos` = [x, z] world metres (or None).
    Always printed (not only with --progress); callers keep their own human-readable text line next to it."""
    assert severity in ("error", "warning"), severity
    pos = None if pos is None else [round(float(pos[0]), 1), round(float(pos[1]), 1)]
    said = dict(severity=severity, step=step, entity=entity, pos=pos, msg=msg)
    SAID.setdefault(step, []).append(said)
    print("@issue " + json.dumps(said), flush=True)


def vanilla_collision(step, f, o):
    """`collision: vanilla` of the entity `f`'s spec object `o`: the location that has the model's piece is found here, nothing to type (issue #13);
    what had to be changed becomes a warning on the entity."""
    if o.get("collision") != "vanilla":
        return
    import vanilla_collision_index                       # reads the archives on its first run (44 s, then cached): only when a project asks for it
    warning = vanilla_collision_index.resolve(o)
    if warning:
        issue("warning", step, "%s: %s" % (f["name"], warning), entity=f["name"], pos=[o["pos"][0], o["pos"][2]])


def sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


KNOWN = "assemble.json"     # work/assemble.json (OP-5): {rel: [st_dev, st_ino, size, mtime_ns, sha1]} of the files the last assemble put in out/


def file_id(path):
    """[volume, file id, size, mtime_ns]: a file that still has these is the file it was (a hard link of it is the same file)."""
    st = os.stat(path)
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def read_known(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def known_sha1s(paths, known, workers=8):
    """{rel: (sha1, file_id)} for paths = {rel: path}: the sha1 in `known` ({rel: file_id + [sha1]}) where the file is still the one it
    names, else read and hashed, on `workers` threads (hashlib and file reads let other threads run). Returns (result, bytes hashed)."""
    from concurrent.futures import ThreadPoolExecutor
    got, todo = {}, []
    for rel, p in paths.items():
        fid = file_id(p)
        k = known.get(rel)
        if k and k[:4] == fid:
            got[rel] = (k[4], fid)
        else:
            todo.append((rel, p, fid))
    if todo:
        with ThreadPoolExecutor(max(1, workers)) as ex:
            for (rel, _, fid), h in zip(todo, ex.map(lambda t: sha1(t[1]), todo)):
                got[rel] = (h, fid)
    return got, sum(t[2][2] for t in todo)


def tree_files(root):
    """{relative path (forward slashes): absolute path} of every file under root."""
    out = {}
    for dp, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(dp, f)
            out[os.path.relpath(p, root).replace("\\", "/")] = p
    return out


def tool_closure(script, seen=None, cut=()):
    """A tool script plus the local modules it can import (srckey.closure: every import statement of the source, anywhere in a file, over tools/re,
    tools/adf, tools/editor), for the step stamps. The stamps hash their normalised AST (srckey.ast_digest), not their bytes, and for the native*.py
    modules among them the Rust sources of the kernels they call (srckey.kernel_digests).
    `cut`: import edges not followed (srckey.closure)."""
    seen = set() if seen is None else seen
    seen.update(srckey.closure([script], cut=cut))
    return seen


# ---------------------------------------------------------------- build context
class Build:
    def __init__(self, proj, out, origin, only, force, jobs=0, layer=None, extra_layers=True):
        """layer: the island layer to build (F10: build.py builds a project with several island layers one layer at a time and
        merges them); None = the project's only enabled island layer. extra_layers: also take the non-island layers' entities
        (base edits ...): the first layer's sub-build does, the others don't."""
        self.proj, self.base, self.only, self.force, self.jobs = proj, out, only, force, jobs
        self.defer, self.deferred = {}, []      # FS: step -> why (build --sync); the steps that were deferred
        self.work = os.path.join(out, "work")
        isl = [l for l in proj.layers if l["kind"] == "island" and l.get("enabled", True)]
        if layer is None and len(isl) != 1:
            sys.exit("schema 1 builder: exactly one enabled island layer, found %d" % len(isl))
        self.layer = layer if layer is not None else isl[0]
        bad = [(e, m) for e in self.layer["_entities"] for m in project_paths.built_problems(e)]
        if bad:                              # every step takes its file names from here (jc3proj.validate lists them all)
            sys.exit("project invalid: entity %s: %s" % (bad[0][0].get("id"), bad[0][1]))
        try:
            veg_preset.apply(self.layer)     # U1: vegetation.preset -> the vegetation fields / palette it stands for (explicit ones win)
        except ValueError as e:
            sys.exit("project invalid: %s" % e)
        w = proj.world                       # W0a: the world layout (project.json world; absent = vanilla)
        worldlayout.configure(w["size"], w["origin"], tuple(w["maps"]), w["pda_size"])
        self.origin = jp.layer_origin(self.layer, origin)
        cx, cz = ((v - o) / jp.CELL12 for v, o in zip(self.origin, w["origin"]))
        if cx != int(cx) or cz != int(cz):
            sys.exit("origin %s is not a LOD 12 cell corner" % (self.origin,))
        self.cell = (int(cx), int(cz))
        self.flat = jp.flatten(proj, origin)
        if layer is not None:
            self.flat = [f for f in self.flat if f["layer"] is layer or (extra_layers and f["layer"].get("kind") != "island")]
        try:
            self.detail = detail.resolve(self)       # presets + detail_zone entities -> dials (detail.py); steps read and record
        except detail.DetailError as e:
            sys.exit("detail: %s" % e)
        self.t = self.layer.get("terrain", {})
        self.loc = self.layer.get("locations", {})
        self.names = naming.Names(proj, self.layer)      # ids / file names per project (naming.py); legacy projects unchanged
        self.folder = self.names.folder
        self.index = proj.meta.get("build", {}).get("index", "dlc/w901_scorpiongun/w901_scorpiongun_world.bin")
        self.hm_range = "%g,%g" % tuple(self.t.get("hm_range", [-200, 800]))
        try:   # the source heightmap: terrain.heightmap, else the rendered terrain.shape (SH1a, tools/re/terrain_shape.py)
            import terrain_shape
            self.png = terrain_shape.layer_source(self.t, self.layer["_dir"])
        except ValueError as e:
            sys.exit("project invalid: %s" % e)
        if self.png is None:
            sys.exit("project invalid: the island layer needs terrain.heightmap or terrain.shape")
        self.index_base = None           # stage dir of the location index the steps append their rows to (the clones'); each
                                         # step starts from this base, assemble() merges their rows (no chain: docs/sync-speed.md)
        self.shared = {}                 # values one step's plan() derives for later steps (see the step modules' accessors)
        self.parts = {}                  # step -> the stamp parts of the run in progress (inputs, files, tools), for its fn() (RL-8: the heightmap step's own record)
        self.ran, self.planned = [], set()
        self.pool, self.futs = ThreadPoolExecutor(STEP_WORKERS), []

    def later(self, *a, **kw):
        """step(), but concurrently: for the leaf steps (terrain, maps, pda, navmesh, landmarks) nothing else reads their output
        before assemble(). Called when the step's inputs exist; join() waits for all and re-raises the first failure."""
        self.__dict__.setdefault("planned", set()).add(a[0])
        self.futs.append(self.pool.submit(self.step, *a, **kw))

    def join(self):
        err = None
        for f in self.futs:
            try:
                f.result()
            except Exception as e:           # StepError of a step; the others still finish
                err = err or e
        self.futs = []
        if err:
            raise err

    def of(self, *kinds):
        return [f for f in self.flat if f["kind"] in kinds]

    def d(self, step, *p):
        return os.path.join(self.work, step, *p)

    def stage(self, step):
        return self.d(step, "stage")

    # -- running tools
    def run(self, step, args, check=None, log=None):
        """Run a tools/re script; stdout+stderr -> work/<step>/<log>.log; check(text) -> error string or None."""
        script = os.path.join(RE, args[0])
        log = log or os.path.splitext(args[0])[0]
        lp = self.d(step, log + ".log")
        t0 = time.time()
        with open(lp, "w", encoding="utf-8") as f:
            f.write("# " + " ".join([sys.executable, script] + [str(a) for a in args[1:]]) + "\n")
            f.flush()
            env = dict(os.environ, PYTHONIOENCODING="utf-8")     # tool output goes to a UTF-8-read log: a lake called Egirdir with a g-breve
                                                                  # must not crash the water tool's print on a cp1252 pipe (W0a)
            env.setdefault("OPENBLAS_NUM_THREADS", "1")          # numpy's OpenBLAS commits 32 MB per CPU thread in each process at import, and a pool has one process per
                                                                  # CPU thread: 8 GB at 16 threads, 32 GB at 32, enough to run a PC out of commit (build/reports/friend-oom.md)
            # W0a: the tools read the world layout from JC3_WORLD (worldlayout.py)
            if worldlayout.env():
                env[worldlayout.ENV] = worldlayout.env()
            else:
                env.pop(worldlayout.ENV, None)
            r = subprocess.run([sys.executable, script] + [str(a) for a in args[1:]], cwd=WS, stdout=f,
                               stderr=subprocess.STDOUT, env=env)
        text = open(lp, encoding="utf-8", errors="replace").read()
        if r.returncode != 0 and check is None:
            raise StepError("%s: %s failed (exit %d), log %s:\n%s" % (step, args[0], r.returncode, lp, tail(text)))
        if check:
            e = check(text, r.returncode)
            if e:
                raise StepError("%s: check %s FAILED: %s (log %s)" % (step, args[0], e, lp))
        print("  %s %s (%.0f s)" % (step, log, time.time() - t0), flush=True)
        return text

    restamp = None       # tools/editor/cachekeys.py restamp: the names of the steps whose stamp is rewritten instead of the step run (None = a normal build)

    def step(self, name, inputs, files, tools, fn, cut=()):
        """Run fn() unless the stamp (inputs json, input file hashes, the normalised AST of the tool sources) is unchanged.
        OP-3: the tool part is srckey's digest of each module in the tools' import closure, so a comment, a docstring, a line ending or a
        `git checkout` of a tool does not re-run a step, and the input files are hashed through srckey's stat-keyed cache (the 4.3 GB
        heightmap once per change, not once per step). stamp.json keeps the parts, so the next run can say what changed. `cut`: import edges
        the closure does not follow (the terrain step passes the generator's own, terrain_gen.DIGEST_CUTS).
        stamp.json also keeps the issues fn() printed: they are true for as long as its output is used, so a run that skips the step prints them again
        (the editor's Problems list shows the last build's)."""
        from . import STEPS
        self.__dict__.setdefault("planned", set()).add(name)      # (steps/__init__.py plan_all: the others are dropped)
        pk = {"step": name, "i": STEPS.index(name) + 1 if name in STEPS else 0, "n": len(STEPS)}
        os.makedirs(self.d(name), exist_ok=True)
        ij = json.dumps(inputs, sort_keys=True)
        h = hashlib.sha1(ij.encode())
        shas = {}
        for f in sorted(files):
            shas[f] = srckey.file_sha1(f)
            h.update(f.encode() + shas[f].encode())
        srcs = set()
        for t in tools:
            tool_closure(os.path.join(RE, t), srcs, cut)
        asts = {srckey.rel(f): srckey.ast_digest(f) for f in sorted(srcs)}
        asts.update(srckey.kernel_digests(srcs))
        for r in sorted(asts):
            h.update(r.encode() + asts[r].encode())
        stamp = h.hexdigest()
        srckey.flush()
        parts = {"inputs": hashlib.sha1(ij.encode()).hexdigest(), "files": shas, "tools": asts}
        sp = self.d(name, "stamp.json")
        doc = json.load(open(sp)) if os.path.exists(sp) else {}
        old = doc.get("stamp")
        if self.restamp is not None:
            return self._restamp(name, sp, doc, stamp, parts)
        skip = (not self.force and old == stamp) or (self.only and name not in self.only)
        if skip:
            if old is None:
                raise StepError("%s: never built (run without --only)" % name)
            print("%s: unchanged, skipped" % name, flush=True)
            for i in doc.get("issues", []):
                issue(**i)
            progress("skip", **pk)
            return
        if name in self.defer and old is not None:        # FS: a live Sync keeps the step's last output (stamp stays old)
            print("%s: deferred to the next full build (Sync: %s)" % (name, self.defer[name]), flush=True)
            self.deferred.append(name)
            for i in doc.get("issues", []):
                issue(**i)
            progress("skip", **pk)
            return
        if os.path.exists(sp):
            os.remove(sp)
        if os.path.isdir(self.stage(name)):
            shutil.rmtree(self.stage(name))
        os.makedirs(self.stage(name))
        t0 = time.time()
        print("%s: building" % name, flush=True)
        why = explain(doc.get("parts"), parts, old)
        if why:
            print("  %s: %s" % (name, why), flush=True)
        progress("start", **pk)
        self.__dict__.setdefault("parts", {})[name] = parts      # (a Build made without __init__, as the stamp tests make one, has none yet)
        SAID[name] = []
        fn()
        json.dump(dict({"stamp": stamp, "seconds": round(time.time() - t0, 1), "parts": parts}, **({"issues": SAID[name]} if SAID[name] else {})), open(sp, "w"))
        self.ran.append(name)
        progress("end", seconds=round(time.time() - t0, 1), **pk)

    def drop(self, name):
        """The step is not planned: what an earlier build of the project left of it goes (not under --only for other steps, nor in a restamp)."""
        if self.restamp is not None or (self.only and name not in self.only) or not os.path.isdir(self.d(name)):
            return
        if os.path.exists(self.d(name, "stamp.json")):
            print("%s: nothing left to build, its last output goes" % name, flush=True)
        shutil.rmtree(self.d(name))

    def _restamp(self, name, sp, doc, stamp, parts):
        """Build.restamp: the step is not run. If its stamp differs and the step is named, the stamp is rewritten (the caller has proved the output
        would not change: tools/editor/cachekeys.py restamp); otherwise it says what it found."""
        old = doc.get("stamp")
        if old is None:
            print("%s: never built, nothing to restamp" % name, flush=True)
        elif old == stamp:
            print("%s: stamp is current" % name, flush=True)
        elif name in self.restamp:
            why = explain(doc.get("parts"), parts, old)
            doc.update(stamp=stamp, parts=parts, restamped={"from": old, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            with open(sp, "w") as f:
                json.dump(doc, f)
            self.ran.append(name)
            print("%s: restamped (%s)" % (name, why), flush=True)
        else:
            print("%s: would re-run (%s)" % (name, explain(doc.get("parts"), parts, old)), flush=True)


def explain(was, now, old_stamp):
    """Why a step's stamp differs, in a line: which of its inputs, input files and tool modules changed since the run that wrote `was` (stamp.json "parts")."""
    if old_stamp is None:
        return "never built"
    if not was:
        return "stamp from before OP-3 (no parts): re-running once"
    out = []
    if was.get("inputs") != now["inputs"]:
        out.append("inputs")
    f = srckey.changed(was.get("files", {}), now["files"])
    if f:
        out.append("files " + ", ".join(os.path.basename(x) for x in f[:4]) + (" ..." if len(f) > 4 else ""))
    t = srckey.changed(was.get("tools", {}), now["tools"])
    if t:
        out.append("code " + ", ".join(t[:4]) + (" ..." if len(t) > 4 else ""))
    return "changed: " + "; ".join(out) if out else "changed: nothing found (forced, or the stamp recipe)"


class StepError(Exception):
    pass


def tail(text, n=25):
    return "\n".join(text.rstrip().splitlines()[-n:])


def ground_sig(H, cell, objs):
    """Terrain heights under the objects that sit on the ground ("y": "ground"). objects_place / statics_place read the
    heightmap only there, so this replaces the whole heightmap in their step stamps: a hill elsewhere does not rerun them."""
    pts = [(o["pos"][0], o["pos"][2]) for o in objs if o.get("y") == "ground"]
    if not pts:
        return []
    import terrain_gen
    hm = terrain_gen.HeightmapIsland(H, *cell)
    return [repr(float(hm(x, z))) for x, z in pts]


def wj(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=1)


def strip(props, *keys):
    return {k: v for k, v in props.items() if k not in keys}
