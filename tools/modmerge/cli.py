"""Command line of the mod merger; `python tools/modmerge.py -h` (docs/modmerge.md)."""
import argparse
import json
import os
import shutil
import sys

from . import base_edit, core, folder_check, install, view as viewmod
from .core import Layout, MergeError
from .vanilla import NoVanilla, Vanilla

WS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
GAME = os.path.normpath(os.path.join(WS, ".."))
DEFAULT_DB = os.path.join(WS, "build", "assets.db")
TEMPLATES = os.path.join(WS, "special-mods")


def make_vanilla(arg):
    if arg == "none":
        return NoVanilla()
    db = arg or DEFAULT_DB
    if not os.path.exists(db):
        print("warning: no asset database at %s: vanilla unknown (no DLC warnings, no 'equals vanilla' resolution)" % db)
        return NoVanilla()
    return Vanilla(db)


def cmd_list(lay, a):
    mods, problems = core.scan(lay, core.HashCache(lay))
    print("mods in %s:" % lay.mods)
    for n, m in mods.items():
        d = m.describe()
        print("  %-24s %-6s %6d files  %s %s" % (n, m.kind, d["files"], d["title"] if d["title"] != n else "",
                                                d["version"]))
        for w in m.warnings:
            print("      warning: %s" % w)
    if not mods:
        print("  (none)")
    for p in problems:
        print("  problem: %s" % p)
    print("profiles: %s" % (", ".join(core.list_profiles(lay)) or "-"))
    rec = core.rj(lay.record)
    print("installed: %s" % ("%s (%s, %d files)" % (rec["profile"], rec["time"], len(rec["files"])) if rec else "-"))


def cmd_profile(lay, a):
    p = core.profile_path(lay, a.name)
    prof = core.rj(p, {}) or {}
    prof["mods"] = a.mods
    prof.setdefault("picks", {})
    for pk in a.pick or []:
        path, _, mod = pk.rpartition("=")
        if not path:
            raise MergeError("--pick wants <path>=<mod>")
        prof["picks"][path] = mod
    core.save_profile(lay, a.name, prof)
    print("profile %s: %s" % (a.name, " < ".join(a.mods) or "(empty)"))


def cmd_merge(lay, a):
    r = core.merge(lay, a.profile, make_vanilla(a.vanilla_db), jobs=a.jobs)
    print(core.render(r, full=a.full), end="")
    print("report: %s" % lay.report_path(a.profile, "txt"))
    return 1 if r["errors"] else 0


def cmd_install(lay, a):
    install.install(lay, a.profile, make_vanilla(a.vanilla_db), force=a.force, move_unmanaged=a.move_unmanaged,
                    dry_run=a.dry_run, jobs=a.jobs, live=a.live)


def cmd_finish_live(lay, a):
    install.finish_live(lay, force=a.force)


def cmd_view(lay, a):
    out = a.out or (os.path.join(WS, "build", "merge_view") if lay.is_real_game() else os.path.join(lay.state, "view"))
    r, st = viewmod.view(lay, a.profile, a.without or [], make_vanilla(a.vanilla_db), out, jobs=a.jobs)
    print(core.render(r, full=a.full), end="")
    print("view: %s (%d files; profile %s without %s)" % (st, len(r["paths"]), a.profile, ", ".join(a.without or []) or "-"))


def cmd_report(lay, a):
    name = a.profile
    if not name:
        rec = core.rj(lay.record)
        if not rec:
            raise MergeError("no profile given and nothing installed")
        name = rec["profile"]
    r = core.rj(lay.report_path(name))
    if not r:
        raise MergeError("no report for %s yet (run merge)" % name)
    print(core.render(r, full=a.full), end="")


def _view_out(lay, a):
    return a.out or (os.path.join(WS, "build", "merge_view") if lay.is_real_game() else os.path.join(lay.state, "view"))


def cmd_edits(lay, a):
    """The base-edit records of the last merge (or view) of a profile: per edited object vanilla / base / final."""
    p = os.path.join(_view_out(lay, a), "_reports", a.profile + ".json") if a.view else lay.report_path(a.profile)
    r = core.rj(p)
    if not r:
        raise MergeError("no report at %s (run merge / view first)" % p)
    if a.json:
        print(json.dumps(r.get("edits", []), indent=1))
        return
    txt = core.render(dict(r, paths=[], warnings=[], errors=[]), full=True).splitlines()
    print("\n".join(x for x in txt if not x.startswith(("merge of", "mods (", "paths"))) or "no base edits")


def cmd_object(lay, a):
    """One object as a merged folder holds it, next to vanilla (the editor's property window data)."""
    folder = a.dir or (os.path.join(_view_out(lay, a), a.profile) if a.view else lay.staging(a.profile))
    van = make_vanilla(a.vanilla_db)
    try:
        d = base_edit.inspect(a.target, folder, None if isinstance(van, NoVanilla) else van)
    except base_edit.Orphan as e:
        raise MergeError("%s: %s (folder %s)" % (a.target, e, folder))
    if a.json:
        print(json.dumps(d, indent=1))
        return
    print("%s  [%s %s]  in %s%s%s" % (a.target, d["class"], d["name"], d["path"], "/" + d["entry"] if d["entry"] else "",
                                      "" if d["in_vanilla"] else "  (not in vanilla)"))
    for p in d["props"]:
        print("  %s %-14s %s%s" % ("*" if p["changed"] else " ", p["prop"], core._j(p["value"]),
                                   ("   (vanilla %s)" % core._j(p["vanilla"])) if p["changed"] else ""))
    if d["children"]:
        print("  children: " + " ".join(d["children"]))


def cmd_rollback(lay, a):
    install.rollback(lay, force=a.force, live=a.live)


def cmd_status(lay, a):
    return install.status(lay)


def cmd_check(lay, a):
    r = folder_check.check(lay, make_vanilla(a.vanilla_db) if os.path.exists(a.vanilla_db or DEFAULT_DB) else None)
    if a.json:
        print(json.dumps(r))
    else:
        print("%s: %d foreign, %d changed, %d missing" % (r["state"], len(r["foreign"]), len(r["changed"]), len(r["missing"])))
        for k in ("foreign", "changed", "missing"):
            for rel in r[k][:50]:
                print("  %s: %s" % (k, rel))
    return 0


def cmd_move_unmanaged(lay, a):
    try:
        stamp = folder_check.move_foreign(lay, log=(lambda _m: None) if a.json else print)
    except MergeError as e:
        if not a.json:
            raise
        print(json.dumps({"error": str(e)}))
        return 1
    if a.json:
        print(json.dumps({"stamp": stamp}))
    return 0


def cmd_restore_unmanaged(lay, a):
    folder_check.restore_foreign(lay, a.stamp)
    return 0


def cmd_init(lay, a):
    """Create special-mods/ with the launcher, a README and an example profile (never overwrites)."""
    os.makedirs(lay.profiles, exist_ok=True)
    for d, _, files in os.walk(TEMPLATES):
        for f in files:
            src = os.path.join(d, f)
            dst = os.path.join(lay.mods, os.path.relpath(src, TEMPLATES))
            if os.path.exists(dst):
                print("  kept     %s" % dst)
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
            print("  created  %s" % dst)


def cmd_gui(lay, a):
    from . import gui
    gui.run(lay, lambda: make_vanilla(a.vanilla_db))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="modmerge.py", description="JC3 mod merger: dropzone = merge(vanilla, mods). "
                                 "Mods live in <root>/special-mods/<mod>/ (dropzone layout) or as <mod>.zip.")
    ap.add_argument("--root", default=GAME, help="game folder (default: %(default)s)")
    ap.add_argument("--dropzone", help="dropzone folder (default: <root>/dropzone)")
    ap.add_argument("--mods", dest="mods_dir", help="mods folder (default: <root>/special-mods)")
    ap.add_argument("--vanilla-db", help="asset database for vanilla (default: workspace/build/assets.db; 'none' = unknown)")
    ap.add_argument("--jobs", type=int, default=1, metavar="N",
                    help="merge/install: hash and stage files on N threads and decide cache-missing adapter paths on N worker "
                         "processes (default 1 = serial; same result)")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("list", help="mods, profiles, install state").set_defaults(fn=cmd_list)
    p = sp.add_parser("profile", help="create/update a profile: mods in order, later wins")
    p.add_argument("name")
    p.add_argument("mods", nargs="*")
    p.add_argument("--pick", action="append", help="<path>=<mod>: whole-file winner for a conflict")
    p.set_defaults(fn=cmd_profile)
    p = sp.add_parser("merge", help="merge a profile into its staging folder and write the report")
    p.add_argument("profile")
    p.add_argument("--full", action="store_true", help="print every path")
    p.set_defaults(fn=cmd_merge)
    p = sp.add_parser("install", help="merge, check, replace the managed part of dropzone (one backup generation)")
    p.add_argument("profile")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true", help="replace dropzone files changed by hand (backed up)")
    p.add_argument("--live", action="store_true",
                   help="while the game runs: temp + atomic replace, removals deferred until `finish-live`")
    p.add_argument("--move-unmanaged", action="store_true",
                   help="move dropzone files the merger did not write to special-mods/_unmanaged/<time>/")
    p.set_defaults(fn=cmd_install)
    p = sp.add_parser("view", help="merge(vanilla, profile minus --without mods) into build/merge_view/<profile> (read-only)")
    p.add_argument("profile")
    p.add_argument("--without", action="append", help="mod to leave out (repeatable): the project being edited")
    p.add_argument("--out", help="folder (default: workspace/build/merge_view; stand-in roots: <mods>/_state/view)")
    p.add_argument("--full", action="store_true")
    p.set_defaults(fn=cmd_view)
    p = sp.add_parser("edits", help="base edits of the last merge of a profile: vanilla -> base -> final per object")
    p.add_argument("profile")
    p.add_argument("--view", action="store_true", help="of the last view instead")
    p.add_argument("--out", help="view folder (as for view)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_edits)
    p = sp.add_parser("object", help="one object (<location>:<objectid48>) in a merged folder next to vanilla")
    p.add_argument("target")
    p.add_argument("--profile", default="editor", help="its staging folder (default %(default)s)")
    p.add_argument("--view", action="store_true", help="the profile's merge_view folder instead")
    p.add_argument("--out", help="view folder (as for view)")
    p.add_argument("--dir", help="any merged folder in dropzone layout")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_object)
    p = sp.add_parser("report", help="print the last report of a profile (default: the installed one)")
    p.add_argument("profile", nargs="?")
    p.add_argument("--full", action="store_true")
    p.set_defaults(fn=cmd_report)
    p = sp.add_parser("rollback", help="undo the last (or an interrupted) install")
    p.add_argument("--force", action="store_true", help="also when dropzone files changed since that install")
    p.add_argument("--live", action="store_true", help="also while the game runs (then reload the locations)")
    p.set_defaults(fn=cmd_rollback)
    p = sp.add_parser("finish-live", help="apply the removals the last --live install deferred (after the reload)")
    p.add_argument("--force", action="store_true", help="also when a pending file was changed by hand")
    p.set_defaults(fn=cmd_finish_live)
    sp.add_parser("status", help="does dropzone still match the last install?").set_defaults(fn=cmd_status)
    p = sp.add_parser("check", help="names and sizes only: anything in dropzone the merger did not write (the editor's warning at launch)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_check)
    p = sp.add_parser("move-unmanaged", help="move what `check` calls foreign to special-mods/_unmanaged/<time>/")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_move_unmanaged)
    p = sp.add_parser("restore-unmanaged", help="put the files of one move-unmanaged back")
    p.add_argument("stamp")
    p.set_defaults(fn=cmd_restore_unmanaged)
    sp.add_parser("init", help="create special-mods/ with merge.cmd, README, example profile").set_defaults(fn=cmd_init)
    sp.add_parser("gui", help="selection window (tick mods, drag to order, Merge/Install)").set_defaults(fn=cmd_gui)
    a = ap.parse_args(argv)
    try:
        lay = Layout(a.root, a.dropzone, a.mods_dir)
        return a.fn(lay, a) or 0
    except MergeError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
