"""Editor install through the mod merger (editor-gap-plan §3.3, M4): a build is published as the mod special-mods/<project>/ and
the merger (tools/modmerge) writes the dropzone from the active profile. `dropzone.py` (F9 per-project records) stays as the
`--legacy` path.

  publish   build/<x>/out + manifest -> special-mods/<project>/ (dropzone layout) + mod.json, replaced atomically
            (.<project>.new -> rename; the previous folder waits as .<project>.old until the install went through)
  install   publish, add the project to the profile (default `editor`, created on first use), merge, check, replace the managed
            part of the dropzone. A refused install (hand edits, unmanaged files, game running) puts the previous mod and
            profile back: nothing changes, as with the old install.  --dry-run does all of it and then undoes publish + profile.
  uninstall remove the project from the profile and install; the published mod folder stays (re-adding is free)
  records    the profile, its mods (build hash, build time, files) and whether the dropzone still matches the merger's record
  view       build/merge_view/<profile> = merge(vanilla, profile minus the project)  (python tools/modmerge.py view)

Layout (root / dropzone / mods): the game folder by default. `--dropzone DIR` alone means a stand-in: the root is DIR's parent
folder and the mods folder is <parent>/special-mods, so nothing of the real game is touched; give --root/--mods to choose.
"""
import datetime
import hashlib
import json
import os
import shutil
import sys

from steps.context import KNOWN, WS, known_sha1s, read_known, wj
import dropzone
import linkcopy  # noqa: E402  (tools/re: OP-5 hard links)
import naming

GAME = os.path.normpath(os.path.join(WS, ".."))
DEFAULT_PROFILE = "editor"
WORLD_FILE = "world_base.json"         # out/ of a terrain.base "world" build (steps/heightmap.WORLD_FILE): not a game file
MODMERGE = os.path.join(WS, "tools")


def _mm():
    if MODMERGE not in sys.path:
        sys.path.insert(0, MODMERGE)
    from modmerge import cli, core, install, view
    return cli, core, install, view


def layout(root=None, dz=None, mods=None):
    """modmerge.Layout for the editor's options (see the module docstring for the stand-in rule)."""
    _, core, _, _ = _mm()
    if dz and not root:
        root = os.path.dirname(os.path.abspath(dz))
    return core.Layout(root or GAME, dz, mods)


def mod_name(project):
    return naming.slug(project)


def build_hash(man):
    h = hashlib.sha1()
    for rel, v in sorted(man["files"].items()):
        h.update(("%s:%s\n" % (rel, v["sha1"])).encode())
    return h.hexdigest()


def _rmtree(p):
    if os.path.isdir(p):
        shutil.rmtree(p)


class Published:
    """The state of special-mods/<name>/ before a publish, so the publish can be undone until `commit()`."""

    def __init__(self, lay, name):
        self.lay, self.name = lay, name
        self.dir = os.path.join(lay.mods, name)
        self.new = os.path.join(lay.mods, "." + name + ".new")
        self.old = os.path.join(lay.mods, "." + name + ".old")
        self.had = False
        self.swapped = False

    def recover(self):
        """A crash between the two renames left no folder but a .old one: put it back."""
        if not os.path.isdir(self.dir) and os.path.isdir(self.old):
            os.replace(self.old, self.dir)

    def meta(self):
        try:
            return json.load(open(os.path.join(self.dir, "mod.json"), encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def swap_in(self):
        _rmtree(self.old)
        self.had = os.path.isdir(self.dir)
        if self.had:
            os.replace(self.dir, self.old)
        os.replace(self.new, self.dir)
        self.swapped = True

    def revert(self):
        if not self.swapped:
            _rmtree(self.new)
            return
        _rmtree(self.dir)
        if self.had:
            os.replace(self.old, self.dir)
        self.swapped = False

    def commit(self):
        _rmtree(self.old)


def verify_build(bdir, man):
    """{rel: path in out/} of the manifest's files, after checking that out/ still holds exactly what the manifest says (assemble's sha1
    while it is the same file, else read). SystemExit names the first file that changed since the build."""
    out = os.path.join(bdir, "out")
    paths = {rel: os.path.join(out, *rel.split("/")) for rel in man["files"]}
    for rel, p in paths.items():
        if not os.path.isfile(p):
            raise SystemExit("%s changed since the build (missing); rebuild" % rel)
    got, _ = known_sha1s(paths, read_known(os.path.join(bdir, "work", KNOWN)), workers=min(16, os.cpu_count() or 4))
    for rel, v in man["files"].items():
        if got[rel][0] != v["sha1"]:
            raise SystemExit("%s changed since the build (hash mismatch); rebuild" % rel)
    return paths


def publish(lay, bdir, man, log=print):
    """The build's files as special-mods/<project>/ (+ mod.json): hard links of out/ where they can be (OP-5), else copies. The merger's
    hash cache gets their sha1s, so the merge does not read them again. Returns (Published, changed)."""
    name = mod_name(man["project"])
    pub = Published(lay, name)
    out = os.path.join(bdir, "out")
    paths = verify_build(bdir, man)
    os.makedirs(lay.mods, exist_ok=True)
    pub.recover()
    bh = build_hash(man)
    base = world_bases(out, man)
    cur = pub.meta()
    if cur.get("build_hash") == bh and cur.get("checks") == "passed" and _same_files(pub.dir, man):
        log("publish %s: special-mods/%s already holds this build (%s)" % (man["project"], name, bh[:12]))
        return pub, False
    _rmtree(pub.new)
    made = set()
    for rel in man["files"]:
        if rel == WORLD_FILE:                            # not a game file: folded into mod.json `base` below
            continue
        dst = os.path.join(pub.new, *rel.split("/"))
        if os.path.dirname(dst) not in made:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            made.add(os.path.dirname(dst))
        linkcopy.link_or_copy(paths[rel], dst, copy=shutil.copy2)
    try:
        rel_build = os.path.relpath(bdir, WS).replace("\\", "/")
    except ValueError:
        rel_build = bdir
    wj(os.path.join(pub.new, "mod.json"), {
        "name": man["project"], "version": bh[:12], "author": "JC3 map editor",
        "description": "Built by tools/editor/build.py from %s (origin %s, cell %s)" % (
            man.get("project_path", "?"), man.get("origin"), ", ".join(man.get("cells", []))),
        "checks": "passed", "project": man["project"], "build_hash": bh, "built": man.get("built", ""), "build": rel_build,
        **({"base": base} if base else {})})
    pub.swap_in()
    _, core, _, _ = _mm()
    hc = core.HashCache(lay)
    for rel, v in man["files"].items():                  # their sha1 was checked above (a link is the same file, a copy2 the same bytes and time)
        if rel != WORLD_FILE:
            hc.known(os.path.join(pub.dir, *rel.split("/")), v["sha1"])
    hc.save()
    log("publish %s: special-mods/%s, %d files (build %s)%s" % (
        man["project"], name, len(man["files"]), bh[:12], "" if pub.had else " (new mod)"))
    return pub, True


def _same_files(folder, man):
    """The published folder still holds exactly the manifest's files (sizes), nothing more (mod.json aside)."""
    have = {}
    for d, _, fs in os.walk(folder):
        for f in fs:
            rel = os.path.relpath(os.path.join(d, f), folder).replace("\\", "/")
            if rel != "mod.json":
                have[rel] = os.path.getsize(os.path.join(d, f))
    return have == {rel: v["size"] for rel, v in man["files"].items() if rel != WORLD_FILE}


def world_bases(out, man):
    """B1d: {path: "<mod>@<sha1>"} of the build's out/world_base.json (terrain.base "world": the other projects' patches / tiles
    the build edited) restricted to the files the build ships; {} when it has none. Goes into mod.json `base`, which the
    merger checks (tools/modmerge/bases.py: based on a current copy = no conflict; changed since = stale)."""
    if WORLD_FILE not in man["files"]:
        return {}
    doc = json.load(open(os.path.join(out, WORLD_FILE), encoding="utf-8"))
    ships = {rel.lower() for rel in man["files"]}
    return {p: v for p, v in sorted(doc.get("files", {}).items()) if p.lower() in ships}


def _profile(lay, name, project, log):
    """Add `project` at the end of the profile (created if missing). Returns the previous profile dict (None = new)."""
    _, core, _, _ = _mm()
    path = core.profile_path(lay, name)
    prev = core.rj(path)
    prof = json.loads(json.dumps(prev)) if prev else {"mods": [], "picks": {}}
    if project not in prof.get("mods", []):
        prof.setdefault("mods", []).append(project)
        if prev is None:
            log("profile %s created with %s" % (name, project))
        else:
            log("profile %s: %s added at the end" % (name, project))
        core.save_profile(lay, name, prof)
    return prev


def _restore_profile(lay, name, prev):
    _, core, _, _ = _mm()
    path = core.profile_path(lay, name)
    if prev is None:
        if os.path.exists(path):
            os.remove(path)
    else:
        core.wj(path, prev)


def _migrate_records(project, dz):
    """The F9 record of this project is obsolete once the merger owns the files: keep it as *.migrated."""
    t = dropzone.Target(dz)
    p = os.path.join(t.records, naming.slug(project) + ".json")
    moved = []
    if os.path.exists(p):
        os.replace(p, p + ".migrated")
        moved.append(p)
    if t.legacy and os.path.exists(t.legacy):
        if json.load(open(t.legacy)).get("project") == project:
            os.replace(t.legacy, t.legacy + ".migrated")
            moved.append(t.legacy)
    return moved


def install(bdir, profile=DEFAULT_PROFILE, root=None, dz=None, mods=None, vanilla_db=None, dry=False, force=False,
            move_unmanaged=False, jobs=1, log=print, live=False, result=None):
    """result: a dict that gets the install's outcome (add / replace / remove / deferred paths), for `build.py install --json`.
    live: install while the game runs (modmerge install.py "Live install"); removals are deferred, see finish_live()."""
    cli, core, inst, _ = _mm()
    bdir = os.path.abspath(bdir)
    man = dropzone.load_manifest(bdir)
    if man.get("checks") != "passed":
        raise SystemExit("manifest checks did not pass; not installing")
    lay = layout(root, dz, mods)
    project = man["project"]
    name = mod_name(project)
    pub, changed = publish(lay, bdir, man, log)
    prev = _profile(lay, profile, name, log)
    ok = False
    try:
        p = inst.install(lay, profile, cli.make_vanilla(vanilla_db), force=force, move_unmanaged=move_unmanaged, dry_run=dry,
                         log=log, jobs=jobs, live=live)
        ok = not dry
    except core.MergeError as e:
        raise SystemExit("install of %s refused (nothing changed: the previous mod and profile are back):\n  %s" % (project, e))
    finally:
        if not ok:
            pub.revert()
            _restore_profile(lay, profile, prev)
    if result is not None:
        rels = dict(p["_dz"])
        rels.update({k: v["rel"] for k, v in p["_staged"].items()})
        result.update({k: [rels.get(x, x) for x in p[k]] for k in ("add", "replace", "remove")})
        result.update(dropzone=lay.dropzone, live=live, dry_run=dry, deferred=list(p.get("deferred", [])))
    pub.commit()
    for p in _migrate_records(project, lay.dropzone):
        log("F9 record %s retired (*.migrated): the merger's install record is authoritative" % p)
    return 0


def finish_live(root=None, dz=None, mods=None, force=False, log=print):
    """Apply the removals the last live install deferred (after `reload` brought the locations back). Returns the paths."""
    _, core, inst, _ = _mm()
    try:
        return inst.finish_live(layout(root, dz, mods), force=force, log=log)
    except core.MergeError as e:
        raise SystemExit("finish-live refused: %s" % e)


def uninstall(project, profile=DEFAULT_PROFILE, root=None, dz=None, mods=None, vanilla_db=None, dry=False, force=False,
              move_unmanaged=False, jobs=1, log=print):
    cli, core, inst, _ = _mm()
    lay = layout(root, dz, mods)
    name = mod_name(project)
    prev = core.rj(core.profile_path(lay, profile))
    if prev is None or name not in prev.get("mods", []):
        raise SystemExit("profile %s does not list %r (mods: %s)" % (profile, name, ", ".join((prev or {}).get("mods", [])) or "none"))
    prof = dict(prev, mods=[m for m in prev["mods"] if m != name])
    core.save_profile(lay, profile, prof)
    ok = False
    try:
        inst.install(lay, profile, cli.make_vanilla(vanilla_db), force=force, move_unmanaged=move_unmanaged, dry_run=dry,
                     log=log, jobs=jobs)
        ok = not dry
    except core.MergeError as e:
        raise SystemExit("uninstall of %s refused (nothing changed): %s" % (project, e))
    finally:
        if not ok:
            core.wj(core.profile_path(lay, profile), prev)
    log("%s removed from profile %s; special-mods/%s stays (not deleted)" % (name, profile, name))
    return 0


def records(profile=DEFAULT_PROFILE, root=None, dz=None, mods=None, log=print):
    _, core, inst, _ = _mm()
    lay = layout(root, dz, mods)
    rec = core.rj(lay.record)
    prof = core.rj(core.profile_path(lay, profile))
    log("%s: merger state in %s" % (lay.dropzone, lay.state))
    if rec:
        log("  installed profile %s at %s: %d files" % (rec["profile"], rec["time"], len(rec["files"])))
    else:
        log("  the merger has not installed into this dropzone yet")
    log("  profile %s: %s" % (profile, " < ".join(prof["mods"]) if prof and prof.get("mods") else "(none)"))
    mods_d, problems = core.scan(lay)
    for n in (prof or {}).get("mods", []):
        m = mods_d.get(n)
        if not m:
            log("    %-20s missing in %s" % (n, lay.mods))
            continue
        try:
            meta = json.load(open(os.path.join(m.source, "mod.json"), encoding="utf-8")) if m.kind == "folder" else {}
        except (OSError, ValueError):
            meta = {}
        log("    %-20s %4d files, build %s, built %s from %s" % (n, len(m.files()), meta.get("version", "-"),
                                                                  meta.get("built", "-"), meta.get("build", "-")))
    for p in problems:
        log("  problem: %s" % p)
    if rec:
        inst.status(lay, log=lambda s: log("  " + s))
    t = dropzone.Target(lay.dropzone)
    old = t.load()
    if old:
        log("  legacy F9 records still present (%s): %s; they are ignored (the next install retires them)" % (
            t.records, ", ".join(sorted(old))))
    return 0


def view(project, profile=DEFAULT_PROFILE, root=None, dz=None, mods=None, vanilla_db=None, out=None, jobs=1, log=print):
    """Refresh merge_view for `project` (a project name or a .jc3proj path); returns the folder."""
    cli, core, _, vw = _mm()
    lay = layout(root, dz, mods)
    if project.lower().endswith(".jc3proj") or os.path.isdir(project):
        from steps.context import jp
        project = jp.Project(project).name
    out = out or (os.path.join(WS, "build", "merge_view") if lay.is_real_game() else os.path.join(lay.state, "view"))
    rep, st = vw.view(lay, profile, [mod_name(project)], cli.make_vanilla(vanilla_db), out, log=log, jobs=jobs)
    for w in rep["warnings"]:                                    # B1d: the other mods' world bases (core.merge checks them)
        if " is STALE: " in w:
            log("warning " + w)
    log("merge_view %s: %s (%d files, without %s)" % (profile, st, len(rep["paths"]), mod_name(project)))
    return st
