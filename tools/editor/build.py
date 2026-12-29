"""Editor builder: project (*.jc3proj) -> every game file, plus install into ..\\dropzone (docs/editor-project-format.md §6).

Usage (from workspace/):
  python tools/editor/build.py build <project.jc3proj> [--out DIR] [--origin X,Z] [--only step,...] [--force] [--jobs N]
        flatten to world space, run the pipelines, assemble <out>/out (dropzone layout) + <out>/manifest.json.
        --out default: project.json build.out; --origin overrides the island layer's origin (acceptance builds).
        --jobs N: processes per tool that can parallelise (terrain patches, horizon maps, checks); default 0 = all cores.
        --step-workers N: leaf steps (terrain, maps, pda, navmesh, ...) that run at the same time (default 8; W0a: 1 for a 65 km layer,
        where every step already uses all cores and its own process pool, so they run one after the other and the RAM peak is one step's).
        --strict-leaks: the template-leak lint (tools/editor/leak_check.py, runs after every build as a warning) fails the build;
        --no-lint skips it. The lint is cached: unchanged inputs (the build's non-terrain files, schema constants, the lint's
        sources) reprint the last result.
        --sync (FS, the editor's live Play): defer the navmesh step (its last tiles stay; the next full build redoes it) and
        skip the lint, so a Sync of a prop move is not slowed by them. --sync-nav (LT-6R, the editor's auto-settle): the same
        but the navmesh step runs (the plan reloads the changed tiles live with `navreload`).
        --progress (U1): also print one `@progress {json}` line per step start / end / skip (ev, step, i, n, seconds) and for
        the begin, assemble, lint and done phases; the default output is unchanged.
        --priority normal|below|idle (R2a §8, tools/editor/priority.py): lower this build and every tool it starts; the editor's
        auto-settle passes `below`, so a settle never takes the CPU from the running game (default normal: the user waits for it).
  python tools/editor/build.py diff <build dir | manifest.json> <build dir | manifest.json>
  python tools/editor/build.py install <build dir> [--profile NAME] [--dry-run] [--force] [--move-unmanaged] [--legacy]
        [--root DIR] [--dropzone DIR] [--mods DIR] [--vanilla-db DB] [--jobs N]
        the build is a mod: publish it as special-mods/<project>/ (atomic replace, mod.json with build hash, checks: passed) and
        run the mod merger (tools/modmerge.py) with the profile (default `editor`, created on first use with the project; a
        project not yet in it is appended). The merger replaces the managed part of the dropzone in one journaled step (one backup
        generation, `modmerge.py rollback`), adopts identical files it did not write and refuses hand edits (--force) and
        different unmanaged files (--move-unmanaged moves them to special-mods/_unmanaged/). A refused install changes nothing
        (previous mod + profile are put back); --dry-run merges and reports, then undoes publish + profile. Refuses when a check
        failed and while the game runs. --dropzone DIR alone = a stand-in: root = DIR's parent, mods = <parent>/special-mods.
        --legacy: the F9 install (tools/editor/dropzone.py: per-project records in build/dropzone_records/, shared files refused).
        --live (L1c): also while the game runs: every file written to a temp name and swapped in by one rename, removals
        deferred until `finish-live` (they may belong to a loaded location); --json FILE: add/replace/remove/deferred lists.
  python tools/editor/build.py plan <old> <new> [--json FILE | --json - | --jsonl] [--quiet] [--locadd-dir DIR]
        L1c live-sync plan (tools/editor/sync_plan.py): the link commands after `install <new> --live` (reload locations,
        world locreset/locadd/locmove/locenable, reload terrain, world horizon/ghf/roads/vegx/terrx), what needs a restart and
        why, the deferred deletes, entity changes from objects.json. <old> = build dir, manifest, or special-mods/<project>/.
        --live PATH=SHA1 (repeatable, RL-7): the running game already holds these bytes of PATH (the live road graph; a roads location .nl
        the live road worker's `roads_held` names, R2a): its reload
        command carries "unless" and `game_link.py sync` skips it when the installed file has them (the install, not <new>, decides
        them: a profile may merge PATH). --live-files FILE: the same for many files ({PATH: SHA1} JSON): the terrain patches the game shows
        as the finished ones already (the editor's LiveBake): they are not re-streamed, and `s3d bake clear` goes out before the others are.
  python tools/editor/build.py finish-live [--root/--dropzone/--mods] [--force]   apply the deferred removals (after reload)
  python tools/editor/build.py uninstall <project> [--profile NAME] [same options]
        remove the project from the profile and merge (the published mod folder stays). --legacy: delete the F9 record's files.
  python tools/editor/build.py records [--profile NAME] [--root/--dropzone/--mods]   profile, mods (build, files), merger status
  python tools/editor/build.py adopt <build dir> [same options as install]
        = install: the merger adopts dropzone files that are identical to the merge by itself; different ones need
        --move-unmanaged (the old --allow-diff). --legacy: the F9 adopt (record only).
  python tools/editor/build.py check <project.jc3proj> [--entities FILE] [--json]   (R3-e: every pre-checkable rule, nothing built)
  python tools/editor/build.py check-roads <project.jc3proj> [--entities FILE] [--layer ID] [--material] [--json FILE]
        everything the build would refuse about the roads and rails (FLAT / WIDTH / VEG, junctions, rails), in under a second to a
        few seconds, without building: tools/editor/road_check.py (the editor's red marks). Exit 1 = a build would fail.
  python tools/editor/build.py view <project.jc3proj | project> [--profile NAME] [--out DIR] [--root/--dropzone/--mods]
        merge_view: build/merge_view/<profile>/ = merge(vanilla, profile minus this project), cached (docs/modmerge.md)
Steps (one module each in tools/editor/steps/, order = steps.REGISTRY): buildings, heightmap, terrain, maps, pda, locations,
props, statics, tracks, regions, navmesh, landmarks, base_edits (edit entities of base_edit layers -> out/base_edit.json, the
mod's edits of objects it does not own, applied by the mod merger; docs/modmerge.md "Base edits"). assemble() also writes
out/objects.json (objects_map.py, L1c: entity id -> location + objectid48 / static index; not a game file).
"""
import datetime
import hashlib
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from steps import STEPS, plan_all  # noqa: E402
from steps.context import WS, Build, StepError, issue, jp, propfile, sha1, tree_files, wj, progress  # noqa: E402
from steps import context as _ctx  # noqa: E402
import linkcopy  # noqa: E402  (tools/re, on the path through steps.context: OP-5 hard links)

# FS: what a live Sync (build --sync) leaves for the next full build. navmesh: the game re-streams navmesh tiles only when the
# player leaves the area and comes back (sync_plan: "manual"), and it is the slowest step after a prop move.
SYNC_DEFER = {"navmesh": "AI paths update with the next full build; until then the old tiles stay"}
LINT_SKIP_EXT = (".streampatch", ".navmeshc", ".ddsc", ".hmddsc", ".rawc")     # outputs the lint never reads
LINT_SOURCES = [os.path.join(WS, "tools", "editor", "leak_check.py")] + [os.path.join(WS, "tools", "re", f + ".py") for f in (
    "objects_place", "region_place", "r6_build", "rtpc", "asset_closure")]
import dropzone  # noqa: E402
import mergeinstall  # noqa: E402
import objects_map  # noqa: E402
import priority  # noqa: E402
import project_paths  # noqa: E402
import sync_plan  # noqa: E402
from dropzone import load_manifest  # noqa: E402,F401



def rel_ws(path):
    """path relative to workspace/ with forward slashes (the manifest's form); the absolute path when it lies on another drive
    (os.path.relpath raises ValueError there: a project or --out on C: while the workspace is on E:)."""
    try:
        return os.path.relpath(path, WS).replace("\\", "/")
    except ValueError:
        return os.path.abspath(path).replace("\\", "/")


def assemble(b):
    """<base>/out = the stages in step order + manifest. The location index is merged: every step that writes one started
    from the same base (the clones' index) and appended its own rows; the merge is the base plus those rows in step order.
    OP-5: out/ holds hard links of the stage files (tools/re/linkcopy.py; copies where links cannot be made), and a file's sha1 is taken
    from work/assemble.json when the file is still the one the last assemble hashed (same file id, size and time), so a build whose steps
    were skipped reads nothing again. The published mod and the merger's staging link to the same files (mergeinstall.publish)."""
    t0 = time.time()
    out = os.path.join(b.base, "out")
    if os.path.isdir(out):
        shutil.rmtree(out)
    files, put, step_of = {}, {}, {}
    index_writers = []
    made, linked = set(), 0
    for step in STEPS:
        sd = b.stage(step)
        if not os.path.isdir(sd) or not os.path.exists(b.d(step, "stamp.json")):
            continue
        for rel, src in sorted(tree_files(sd).items()):
            if rel == b.index:
                index_writers.append((step, src))
                continue
            if rel in step_of:
                raise StepError("assemble: %s written by both %s and %s" % (rel, step_of[rel], step))
            dst = os.path.join(out, rel)
            d = os.path.dirname(dst)
            if d not in made:
                os.makedirs(d, exist_ok=True)
                made.add(d)
            linked += linkcopy.link_or_copy(src, dst)
            put[rel], step_of[rel] = dst, step
    kp = os.path.join(b.work, _ctx.KNOWN)
    shas, hashed = _ctx.known_sha1s(put, _ctx.read_known(kp), workers=min(16, os.cpu_count() or 4))
    for rel in put:
        files[rel] = {"sha1": shas[rel][0], "size": shas[rel][1][2], "step": step_of[rel]}
    if index_writers:
        base = {"values": {}, "children": {}}
        if b.index_base and os.path.exists(os.path.join(b.index_base, b.index)):
            base = propfile.Reader(open(os.path.join(b.index_base, b.index), "rb").read()).node()
        merged = {"values": base["values"], "children": dict(base["children"])}
        for step, src in index_writers:
            if src == os.path.join(b.index_base or "", b.index):          # the base itself (the clones' own rows)
                continue
            n = propfile.Reader(open(src, "rb").read()).node()
            for k, v in n["children"].items():
                if k not in base["children"]:
                    merged["children"][k] = v
        dst = os.path.join(out, b.index)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        open(dst, "wb").write(propfile.write_node(merged))
        files[b.index] = {"sha1": sha1(dst), "size": os.path.getsize(dst), "step": index_writers[-1][0]}
    # L1c: entity -> (location, objectid48) for the live link, read back from the stages (not a game file: the merger skips it)
    dst = os.path.join(out, objects_map.FILE)
    os.makedirs(out, exist_ok=True)
    try:
        objects_map.write(dst, objects_map.build_map(b))
    except (ValueError, KeyError, AssertionError) as e:
        raise StepError("objects.json: %s" % e)
    files[objects_map.FILE] = {"sha1": sha1(dst), "size": os.path.getsize(dst), "step": "objects"}
    ids = {rel: shas[rel][1] for rel in put}
    for rel in set(files) - set(put):                # the merged index and objects.json: written here, hashed above
        ids[rel] = _ctx.file_id(os.path.join(out, *rel.split("/")))
    wj(kp, {rel: ids[rel] + [files[rel]["sha1"]] for rel in sorted(files)})
    man = {"schema": 1, "project": b.proj.name, "project_path": rel_ws(b.proj.path),
           "origin": [jp.num(v) for v in b.origin], "cells": cells(b),
           "built": datetime.datetime.now().isoformat(timespec="seconds"), "checks": "passed",
           "detail": b.detail.manifest(), "files": dict(sorted(files.items()))}
    wj(os.path.join(b.base, "manifest.json"), man)
    by = {}
    for v in files.values():
        by[v["step"]] = by.get(v["step"], 0) + 1
    print("manifest %s: %d files (%s), %.1f MB" % (os.path.join(b.base, "manifest.json"), len(files),
          ", ".join("%s %d" % kv for kv in by.items()), sum(v["size"] for v in files.values()) / 1e6))
    print("assemble: %d of %d files hard-linked, %.1f GB hashed, %.0f s" % (linked, len(put), hashed / 1024 ** 3, time.time() - t0), flush=True)


def cells(b):
    """LOD 12 cells the island layer covers ("12_XX_ZZ", row by row from the origin): one, or terrain.cells of a multi-cell layer
    (T2; steps/heightmap.extent)."""
    from steps import heightmap
    nx, nz = heightmap.extent(b).get("cells", [1, 1])
    cx, cz = b.cell
    return ["12_%02d_%02d" % (cx + i, cz + j) for j in range(nz) for i in range(nx)]


def layer_extent(layer):
    """(x0, z0, x1, z1) of an island layer: origin + terrain.cells x 4096 m (T2; default one cell)."""
    ox, oz = jp.layer_origin(layer)
    nx, nz = (int(v) for v in layer.get("terrain", {}).get("cells", [1, 1]))
    return ox, oz, ox + nx * jp.CELL12, oz + nz * jp.CELL12


def layer_cells(layer, wo=(jp.WORLD_MIN, jp.WORLD_MIN)):
    """Cells of an island layer; wo = the world origin of the project (W0a: cells count from the patch system's origin)."""
    x0, z0, x1, z1 = layer_extent(layer)
    return ["12_%02d_%02d" % ((x - wo[0]) // jp.CELL12, (z - wo[1]) // jp.CELL12)
            for z in range(int(z0), int(z1), int(jp.CELL12)) for x in range(int(x0), int(x1), int(jp.CELL12))]


def check_layers(islands, wo=(jp.WORLD_MIN, jp.WORLD_MIN)):
    """Island layers may not share a cell (each bakes its cells' terrain patches whole; T2 merges cells inside one layer)."""
    err = []
    for i, a in enumerate(islands):
        for b in islands[i + 1:]:
            ax0, az0, ax1, az1 = layer_extent(a)
            bx0, bz0, bx1, bz1 = layer_extent(b)
            if ax0 < bx1 and bx0 < ax1 and az0 < bz1 and bz0 < az1:
                both = sorted(set(layer_cells(a, wo)) & set(layer_cells(b, wo)))
                err.append("island layers %s and %s overlap on cell(s) %s: one cell belongs to one layer (put both in one "
                           "multi-cell layer, terrain.cells)" % (a["id"], b["id"], ", ".join(both)))
    return err


def build_layers(proj, islands, out, only, force, jobs):
    """F10: a project with several island layers. Each layer is built on its own into <out>/layers/<dir>/ (a full build of that
    layer: the same steps, names namespaced per layer by naming.py; the first layer also takes the non-island layers' entities),
    then the layers' out/ folders are merged with the mod merger's engine (tools/modmerge/layers.py: adapters, max rule for the
    horizon maps and heightfield) into <out>/out/, and <out>/manifest.json lists the merged files."""
    err = check_layers(islands, proj.world["origin"])
    if err:
        sys.exit("project invalid:\n  " + "\n  ".join(err))
    sys.path.insert(0, os.path.join(WS, "tools"))
    from modmerge import layers as mlayers
    from modmerge.vanilla import Vanilla
    mp = os.path.join(out, "manifest.json")
    if os.path.exists(mp):
        os.remove(mp)
    t0, subs, ran = time.time(), [], []
    for i, layer in enumerate(islands):
        d = os.path.basename(layer["_dir"])
        sub = os.path.join(out, "layers", d)
        b = Build(proj, sub, None, only, force, jobs, layer=layer, extra_layers=(i == 0))
        print("layer %s (%s) -> %s: origin %s = cell 12_%02d_%02d" % (layer["id"], d, sub, [jp.num(v) for v in b.origin], *b.cell),
              flush=True)
        try:
            smp = os.path.join(sub, "manifest.json")
            if os.path.exists(smp):
                os.remove(smp)
            plan_all(b)
            assemble(b)
        except StepError as e:
            b.pool.shutdown(wait=True)
            sys.exit("BUILD FAILED (layer %s)\n%s" % (layer["id"], e))
        ran += ["%s:%s" % (d, s) for s in b.ran]
        subs.append((d, sub, b))
    db = os.path.join(WS, "build", "assets.db")
    if not os.path.exists(db):
        sys.exit("BUILD FAILED: merging the layers needs build/assets.db (vanilla)")
    rep = mlayers.merge_builds([(d, os.path.join(sub, "out")) for d, sub, _ in subs], os.path.join(out, "out"),
                               os.path.join(out, "work", "merge"), Vanilla(db), log=lambda *a: None, jobs=max(1, min(jobs or 4, 8)))
    if rep["errors"]:
        sys.exit("BUILD FAILED: merging the layers: " + "; ".join(rep["errors"]))
    whole = [e for e in rep["paths"] if e["case"] == "whole-file" and e["conflicts"]]
    for e in whole:
        print("warning: %s written differently by layers %s; the later layer wins" % (e["path"], ", ".join(e["mods"])))
        issue("warning", "layers", "%s is written differently by layers %s; the later layer wins" % (e["path"], ", ".join(e["mods"])))
    subman = {d: load_manifest(sub) for d, sub, _ in subs}
    files = {}
    for e in rep["paths"]:
        rel = e["path"]
        src = [d for d in e["mods"] if rel in subman[d]["files"]]
        step = subman[src[0]]["files"][rel]["step"] if len(src) == 1 else "layers"
        p = os.path.join(out, "out", *rel.split("/"))
        files[rel] = {"sha1": e["sha1"], "size": os.path.getsize(p), "step": step}
    # detail block: the first layer's sources; zones and per-unit values of every layer (their cells are disjoint)
    for d, sub, _ in subs:                         # base edits (first layer only) stay a file: the merger applies them at install
        if "base_edit.json" in subman[d]["files"]:
            shutil.copyfile(os.path.join(sub, "out", "base_edit.json"), os.path.join(out, "out", "base_edit.json"))
            files["base_edit.json"] = dict(subman[d]["files"]["base_edit.json"])
    ob = os.path.join(out, "out", objects_map.FILE)  # L1c: the layers' entity maps as one (not merged as a game file)
    objects_map.write(ob, objects_map.combine([objects_map.load(sub) for _, sub, _ in subs if objects_map.load(sub)], proj.name))
    files[objects_map.FILE] = {"sha1": sha1(ob), "size": os.path.getsize(ob), "step": "objects"}
    detail = subs[0][2].detail.manifest()
    detail["layers"] = [b.detail.manifest()["layer"] for _, _, b in subs]
    for _, _, b in subs[1:]:
        dm = b.detail.manifest()
        detail["sizes"].update(dm["sizes"])
        detail["zones"] += dm["zones"]
        for dial, units in dm["units"].items():
            detail["units"].setdefault(dial, {}).update(units)
    man = {"schema": 1, "project": proj.name, "project_path": rel_ws(proj.path),
           "origin": [jp.num(v) for v in subs[0][2].origin], "cells": [c for l in islands for c in layer_cells(l, proj.world["origin"])],
           "layers": [{"id": l["id"], "dir": d, "origin": [jp.num(v) for v in b.origin], "cells": layer_cells(l, proj.world["origin"]),
                       "build": rel_ws(sub)} for l, (d, sub, b) in zip(islands, subs)],
           "merge": {"conflicts": rep["stats"]["conflicts"], "merged": rep["stats"]["merge"], "whole_file": [e["path"] for e in whole],
                     "report": rel_ws(os.path.join(out, "work", "merge", "report.txt"))},
           "built": datetime.datetime.now().isoformat(timespec="seconds"), "checks": "passed",
           "detail": detail, "files": dict(sorted(files.items()))}
    wj(mp, man)
    print("manifest %s: %d files from %d island layers (%d merged by adapters, %d conflicts), %.1f MB" % (
        mp, len(files), len(subs), rep["stats"]["merge"], rep["stats"]["conflicts"], sum(v["size"] for v in files.values()) / 1e6))
    print("done in %.0f s; ran: %s" % (time.time() - t0, ", ".join(ran) or "nothing (all unchanged)"))


def cmd_build(argv):
    opts, pos = parse(argv, {"--out", "--origin", "--only", "--jobs", "--step-workers", "--priority"},
                      {"--force", "--strict-leaks", "--no-lint", "--progress", "--sync", "--sync-nav"})
    if len(pos) != 1 or opts.get("--priority", "normal") not in priority.CHOICES:
        sys.exit(__doc__)
    priority.lower(opts.get("--priority", "normal"))  # before any step starts: the step tools inherit it
    _ctx.PROGRESS = "--progress" in opts
    try:                                         # a tool's warning with a non-ASCII name (a lake) must not kill the build on a cp1252 pipe
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    if "--step-workers" in opts:
        _ctx.STEP_WORKERS = max(1, int(opts["--step-workers"]))
    progress("begin", steps=list(STEPS), n=len(STEPS))
    try:
        import vanilla_tables
        vanilla_tables.ensure()                  # schema/vanilla/ (property window, leak lint) is generated, not in git
    except (SystemExit, Exception) as e:         # a build does not need the tables itself: warn, go on
        print("vanilla tables not available: %s" % (e,))
    try:
        proj = jp.Project(pos[0])
    except project_paths.ProjectRefused as e:
        sys.exit("project refused: %s" % e)
    err = jp.validate(proj)
    if err:
        sys.exit("project invalid:\n  " + "\n  ".join(err))
    import precheck                              # R3-e: every pre-checkable rule refuses before anything is written
    pre = precheck.check_project(pos[0])
    for i in pre["issues"]:
        if i["severity"] in ("error", "warning"):
            issue(i["severity"], i["step"], i["text"], entity=i["entity"], pos=i.get("pos"))
    if not pre["ok"]:
        sys.exit("BUILD REFUSED (pre-check, nothing written): %d error(s)\n  " % pre["errors"] +
                 "\n  ".join("%s: %s" % (i["rule"], i["text"]) for i in pre["issues"] if i["severity"] == "error"))
    out = opts.get("--out") or os.path.join(WS, proj.meta.get("build", {}).get("out", "build/" + proj.name))
    out = os.path.abspath(out)
    origin = [float(v) for v in opts["--origin"].split(",")] if "--origin" in opts else None
    only = set(opts["--only"].split(",")) if "--only" in opts else None
    if only and only - set(STEPS):
        sys.exit("unknown steps: %s" % (only - set(STEPS)))
    islands = [l for l in proj.layers if l["kind"] == "island" and l.get("enabled", True)]
    heavy = _heavy()
    n = sum(len(layer_cells(l, proj.world["origin"])) for l in islands)
    with heavy.lease("build %s (%d cells)" % (proj.name, n), when=n >= heavy.HEAVY_CELLS):   # OP-5: one heavy job at a time (tools/heavy.py)
        _build(proj, islands, out, origin, only, opts)


def _heavy():
    t = os.path.join(WS, "tools")
    if t not in sys.path:
        sys.path.append(t)
    import heavy
    return heavy


def _build(proj, islands, out, origin, only, opts):
    if len(islands) > 1:
        if origin is not None:
            sys.exit("--origin moves the island layer; this project has %d (move each layer's origin instead)" % len(islands))
        build_layers(proj, islands, out, only, "--force" in opts, int(opts.get("--jobs", 0)))
        if "--no-lint" not in opts and "--sync" not in opts and "--sync-nav" not in opts:
            lint(out, "--strict-leaks" in opts)
        progress("done")
        return
    b = Build(proj, out, origin, only, "--force" in opts, int(opts.get("--jobs", 0)))
    if "--sync" in opts and "--sync-nav" not in opts:
        b.defer = dict(SYNC_DEFER)
    print("%s -> %s: origin %s = cell 12_%02d_%02d" % (proj.name, out, [jp.num(v) for v in b.origin], *b.cell), flush=True)
    t0 = time.time()
    mp = os.path.join(out, "manifest.json")
    try:
        if os.path.exists(mp):
            os.remove(mp)                # no manifest = not installable until the build finished with all checks
        plan_all(b)
        progress("start", step="assemble", i=len(STEPS) + 1, n=len(STEPS))
        assemble(b)
        progress("end", step="assemble", i=len(STEPS) + 1, n=len(STEPS))
    except StepError as e:
        b.pool.shutdown(wait=True)
        sys.exit("BUILD FAILED\n" + str(e))
    print("done in %.0f s; ran: %s" % (time.time() - t0, ", ".join(b.ran) or "nothing (all unchanged)"))
    if b.deferred:
        print("deferred to the next full build: %s" % ", ".join(b.deferred))
    if "--sync" in opts or "--sync-nav" in opts:
        print("template-leak lint: skipped in a Sync (the next full build runs it)")
    elif "--no-lint" not in opts:
        progress("start", step="lint", i=len(STEPS) + 2, n=len(STEPS))
        lint(out, "--strict-leaks" in opts)
        progress("end", step="lint", i=len(STEPS) + 2, n=len(STEPS))
    progress("done")


def lint_key(out):
    """FS: the lint's inputs (the build's files it reads, by sha1; the schema constants / vanilla tables; its sources); "" when
    the build has no manifest (no cache)."""
    try:
        files = json.load(open(os.path.join(out, "manifest.json"), encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError):
        return ""
    h = hashlib.sha1(json.dumps(sorted((p, e.get("sha1")) for p, e in files.items() if not p.endswith(LINT_SKIP_EXT))).encode())
    schema = os.path.join(WS, "tools", "editor", "schema")
    for d in ("constants", "vanilla"):
        for f in sorted(os.listdir(os.path.join(schema, d))) if os.path.isdir(os.path.join(schema, d)) else []:
            st = os.stat(os.path.join(schema, d, f))
            h.update(("%s/%s:%d:%d" % (d, f, st.st_size, st.st_mtime_ns)).encode())
    for f in LINT_SOURCES:
        if os.path.exists(f):
            h.update(sha1(f).encode())
    return h.hexdigest()


def lint(out, strict):
    """Template-leak lint of the finished build (schema/constants/, docs/editor-wave0.md): a warning, a failure with --strict-leaks."""
    import leak_check
    key, cf = lint_key(out), os.path.join(out, "work", "leak_lint.json")
    try:
        c = json.load(open(cf, encoding="utf-8"))
        lines, n = (c["lines"], c["n"]) if c.get("key") == key else (None, None)
    except (OSError, ValueError, KeyError):
        lines = n = None
    if lines is None:
        try:
            lines, n = leak_check.report(leak_check.lint(out))
        except Exception as e:                      # the lint is advice: a bug in it must not lose a finished build
            print("leak lint failed to run: %r" % (e,))
            return
        if key:
            os.makedirs(os.path.dirname(cf), exist_ok=True)
            with open(cf, "w", encoding="utf-8") as f:
                json.dump({"key": key, "lines": lines, "n": n}, f)
    else:
        print("template-leak lint: inputs unchanged, last result")
    print("\n".join(lines[:1] + lines[-1:]))
    print("  (full list: python tools/editor/leak_check.py %s)" % rel_ws(out))
    if n and strict:
        sys.exit("BUILD FAILED: %d template leaks (--strict-leaks)" % n)


# ---------------------------------------------------------------- diff / install / adopt
def cmd_diff(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    a, b = (load_manifest(p)["files"] for p in argv)
    only_a = sorted(set(a) - set(b))
    only_b = sorted(set(b) - set(a))
    both = sorted(set(a) & set(b))
    changed = [p for p in both if a[p]["sha1"] != b[p]["sha1"]]
    same = [p for p in both if a[p]["sha1"] == b[p]["sha1"]]

    def group(paths):
        g = {}
        for p in paths:
            k = (a.get(p) or b.get(p))["step"]
            g.setdefault(k, []).append(p)
        return g
    for title, paths in (("only in A (install of B deletes)", only_a), ("only in B (new)", only_b),
                         ("changed", changed), ("identical", same)):
        print("%s: %d" % (title, len(paths)))
        for step, ps in group(paths).items():
            show = ps if len(ps) <= 8 or title == "changed" and len(ps) <= 40 else ps[:4] + ["..."] + ps[-2:]
            print("  %-9s %3d  %s" % (step, len(ps), "  ".join(show)))


def cmd_plan(argv):
    """L1c: the live-sync plan of installing <new> over <old> (sync_plan.py): JSON for the editor + a readable summary."""
    opts, pos = parse(argv, {"--json", "--locadd-dir", "--live-files"}, {"--jsonl", "--quiet"}, {"--live", "--stand-in"})
    if len(pos) != 2:
        sys.exit(__doc__)
    live = {}
    for v in opts.get("--live", []):
        rel, _, sha = v.partition("=")
        if not rel or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha.lower()):
            sys.exit("--live %r: PATH=SHA1 (a game path and the 40 hex digits of the bytes the running game holds)" % v)
        live[rel] = sha.lower()
    if opts.get("--live-files"):                              # (the finished terrain patches the game shows: LiveBake.plan_args)
        with open(opts["--live-files"], encoding="utf-8") as f:
            live.update(json.load(f))
    doc = sync_plan.plan(pos[0], pos[1], opts.get("--locadd-dir"), live, patches_kept=bool(opts.get("--live-files")),
                         stand_ins=opts.get("--stand-in", []))
    if opts.get("--json") == "-":
        print(json.dumps(doc, indent=1))
        return
    if "--jsonl" in opts:
        print("\n".join(sync_plan.jsonl(doc)))
        return
    if opts.get("--json"):
        wj(os.path.abspath(opts["--json"]), doc)
    if "--quiet" not in opts:
        print("\n".join(sync_plan.summary(doc)))
    if opts.get("--json"):
        print("plan: %s" % os.path.abspath(opts["--json"]))


def cmd_check(argv):
    """R3-e: the pre-checkable rules without building (tools/editor/precheck.py)."""
    import precheck
    precheck.main(argv)


def cmd_check_roads(argv):
    import road_check
    sys.exit(road_check.main(argv))


def cmd_finish_live(argv):
    opts, pos = parse(argv, MERGER_OPTS | {"--json"}, MERGER_FLAGS)
    gone = mergeinstall.finish_live(force="--force" in opts, **_target(opts))
    if opts.get("--json"):
        wj(os.path.abspath(opts["--json"]), {"removed": gone})


MERGER_OPTS = {"--profile", "--root", "--dropzone", "--mods", "--vanilla-db", "--jobs", "--out"}
MERGER_FLAGS = {"--dry-run", "--force", "--move-unmanaged", "--legacy", "--allow-diff", "--live"}


def _target(opts):
    return {"root": opts.get("--root"), "dz": opts.get("--dropzone"), "mods": opts.get("--mods")}


def _run(opts):
    return dict(_target(opts), profile=opts.get("--profile", mergeinstall.DEFAULT_PROFILE), vanilla_db=opts.get("--vanilla-db"),
                dry="--dry-run" in opts, force="--force" in opts, move_unmanaged="--move-unmanaged" in opts or "--allow-diff" in opts,
                jobs=int(opts.get("--jobs", 1)))


def cmd_install(argv):
    opts, pos = parse(argv, MERGER_OPTS | {"--json"}, MERGER_FLAGS)
    if len(pos) != 1:
        sys.exit(__doc__)
    if "--legacy" in opts:
        if "--live" in opts:
            sys.exit("--live needs the merger install (not --legacy)")
        dropzone.install(pos[0], opts.get("--dropzone"), "--dry-run" in opts, "--force" in opts)
        return
    res = {}
    mergeinstall.install(pos[0], live="--live" in opts, result=res, **_run(opts))
    if res.get("deferred"):
        print("live install: %d removal(s) wait until the reload is done: `python tools/editor/build.py finish-live%s`" % (
            len(res["deferred"]), "".join(" %s %s" % (k, v) for k, v in opts.items() if k in ("--root", "--dropzone", "--mods"))))
    if opts.get("--json"):
        wj(os.path.abspath(opts["--json"]), res)


def cmd_uninstall(argv):
    opts, pos = parse(argv, MERGER_OPTS, MERGER_FLAGS)
    if len(pos) != 1:
        sys.exit(__doc__)
    if "--legacy" in opts:
        dropzone.uninstall(pos[0], opts.get("--dropzone"), "--dry-run" in opts, "--force" in opts)
        return
    mergeinstall.uninstall(pos[0], **_run(opts))


def cmd_adopt(argv):
    opts, pos = parse(argv, MERGER_OPTS, MERGER_FLAGS)
    if len(pos) != 1:
        sys.exit(__doc__)
    if "--legacy" in opts:
        dropzone.adopt(pos[0], opts.get("--dropzone"), "--allow-diff" in opts)
        return
    mergeinstall.install(pos[0], **_run(opts))


def cmd_records(argv):
    opts, pos = parse(argv, MERGER_OPTS, MERGER_FLAGS)
    mergeinstall.records(opts.get("--profile", mergeinstall.DEFAULT_PROFILE), **_target(opts))


def cmd_view(argv):
    opts, pos = parse(argv, MERGER_OPTS, MERGER_FLAGS)
    if len(pos) != 1:
        sys.exit(__doc__)
    mergeinstall.view(pos[0], opts.get("--profile", mergeinstall.DEFAULT_PROFILE), vanilla_db=opts.get("--vanilla-db"),
                      out=opts.get("--out"), jobs=int(opts.get("--jobs", 1)), **_target(opts))


def parse(argv, valued, flags, repeated=()):
    """(options, positionals): `valued` take the next argument (the last one wins), `flags` none, `repeated` collect a list."""
    opts, pos, it = {}, [], iter(argv)
    for a in it:
        if a in repeated:
            opts.setdefault(a, []).append(next(it))
        elif a in valued:
            opts[a] = next(it)
        elif a in flags:
            opts[a] = True
        else:
            pos.append(a)
    return opts, pos


def main(argv):
    if not argv:
        sys.exit(__doc__)
    cmds = {"build": cmd_build, "diff": cmd_diff, "install": cmd_install, "adopt": cmd_adopt, "uninstall": cmd_uninstall,
            "records": cmd_records, "view": cmd_view, "plan": cmd_plan, "finish-live": cmd_finish_live,
            "check-roads": cmd_check_roads, "check": cmd_check}
    if argv[0] not in cmds:
        sys.exit(__doc__)
    cmds[argv[0]](argv[1:])


if __name__ == "__main__":
    main(sys.argv[1:])
