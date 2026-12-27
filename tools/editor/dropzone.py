"""LEGACY install (`build.py ... --legacy`): since M4 the editor installs through the mod merger (mergeinstall.py, docs/modmerge.md);
this module stays for the F9 records, `load_manifest` and as a fallback.

Install of a build into a dropzone with one install record per project (editor-gap-plan F9, until the mod merger M4).

A record says which files of the dropzone a project's install wrote (path -> sha1/size/step). Records live in
build/dropzone_records/<project>.json for the real dropzone (..\\dropzone) and in <dropzone>.records/ next to any other
(stand-in) dropzone; the old single record build/dropzone_manifest.json is read as the record of the project it names and
moved to dropzone_manifest.json.migrated when that project is installed again.

Rules
  - install P: copy P's files, delete what P's previous record had and P's new build does not. Other projects' files are never
    touched: a path that another record owns is a CONFLICT and the install is refused as a whole (the shared files, e.g. the
    road graph, horizon maps and location index, are rewritten whole by every project until the merger takes over).
  - files in the dropzone that no record owns are replaced with a note ("unmanaged"), as before;
  - files changed by hand since the last install are only overwritten with --force (backed up first).
  - uninstall P: delete P's files (hand-changed ones need --force), drop its record.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys

from steps.context import WS, sha1, tree_files, wj
import naming

if os.path.join(WS, "tools") not in sys.path:
    sys.path.append(os.path.join(WS, "tools"))
from modmerge.zipin import UnsafeZip, safe_member_path  # noqa: E402  (the rule for the files of a mod)

DROPZONE = os.path.normpath(os.path.join(WS, "..", "dropzone"))
RECORDS = os.path.join(WS, "build", "dropzone_records")
LEGACY_RECORD = os.path.join(WS, "build", "dropzone_manifest.json")
BACKUPS = os.path.join(WS, "build", "dropzone_backup_install")


def game_running():
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq JustCause3.exe"], capture_output=True, text=True)
        return "JustCause3.exe" in r.stdout
    except OSError:
        return False


def load_manifest(p):
    """The manifest of a build. A build folder can come with a project, and its file names are where an install writes: one that is not a plain
    path below the dropzone stops everything."""
    if os.path.isdir(p):
        p = os.path.join(p, "manifest.json")
    if not os.path.exists(p):
        raise SystemExit("no manifest: %s (build not finished or failed)" % p)
    with open(p) as f:
        man = json.load(f)
    for rel in man["files"]:
        try:
            ok = safe_member_path(rel) == rel
        except UnsafeZip:
            ok = False
        if not ok:
            raise SystemExit("%s names a file outside the build: %r. Nothing was done; build the project again" % (p, rel))
    return man


class Target:
    """A dropzone and its records."""
    def __init__(self, dropzone=None):
        self.dz = os.path.normpath(os.path.abspath(dropzone)) if dropzone else DROPZONE
        self.real = self.dz == DROPZONE
        self.records = RECORDS if self.real else self.dz + ".records"
        self.backups = BACKUPS if self.real else os.path.join(self.records, "backups")
        self.legacy = LEGACY_RECORD if self.real else None

    def path(self, rel):
        return os.path.join(self.dz, rel)

    def load(self):
        """{project: record}."""
        recs = {}
        if os.path.isdir(self.records):
            for f in sorted(os.listdir(self.records)):
                if f.endswith(".json"):
                    r = json.load(open(os.path.join(self.records, f)))
                    recs[r["project"]] = r
        if self.legacy and os.path.exists(self.legacy):
            r = json.load(open(self.legacy))
            recs.setdefault(r["project"], r)
        return recs

    def save(self, project, rec):
        wj(os.path.join(self.records, naming.slug(project) + ".json"), rec)
        if self.legacy and os.path.exists(self.legacy) and json.load(open(self.legacy)).get("project") == project:
            os.replace(self.legacy, self.legacy + ".migrated")         # the per-project record replaces it

    def drop(self, project):
        p = os.path.join(self.records, naming.slug(project) + ".json")
        if os.path.exists(p):
            os.remove(p)
        if self.legacy and os.path.exists(self.legacy) and json.load(open(self.legacy)).get("project") == project:
            os.replace(self.legacy, self.legacy + ".migrated")


def _show(ps, n=12):
    return "  ".join(ps if len(ps) <= n else ps[:8] + ["..."] + ps[-3:])


def owners(recs, project):
    """{path: owning project} over every record but `project`'s."""
    return {rel: q for q, r in recs.items() if q != project for rel in r["files"]}


def install(bdir, dropzone=None, dry=False, force=False):
    """Returns 0, or exits with the reason."""
    t = Target(dropzone)
    bdir = os.path.abspath(bdir)
    man = load_manifest(bdir)
    if man.get("checks") != "passed":
        raise SystemExit("manifest checks did not pass; not installing")
    if not dry and t.real and game_running():
        raise SystemExit("JustCause3.exe is running: close the game first")
    project = man["project"]
    recs = t.load()
    prev = recs.get(project, {}).get("files")
    if prev is None:
        print("no install record of %s (%s): files not in this manifest are left alone" % (project, t.records))
        prev = {}
    new = man["files"]
    out = os.path.join(bdir, "out")
    for rel, v in new.items():                       # the build output must still be what the manifest says
        if sha1(os.path.join(out, rel)) != v["sha1"]:
            raise SystemExit("%s changed since the build (hash mismatch); rebuild" % rel)
    own = owners(recs, project)
    conflict = {}
    for rel in new:
        if rel in own:
            conflict.setdefault(own[rel], []).append(rel)
    if conflict:
        lines = ["%s owns %d of this build's files: %s" % (q, len(ps), _show(sorted(ps))) for q, ps in conflict.items()]
        raise SystemExit("install of %s refused (nothing changed):\n  %s\n  until the mod merger (M4) takes over install, a path belongs to "
                         "one project: `build.py uninstall %s` first, or install the other project instead" % (
                             project, "\n  ".join(lines), " / ".join(conflict)))
    copy, delete, hand, unmanaged = [], [], [], []
    for rel, v in new.items():
        dz = t.path(rel)
        cur = sha1(dz) if os.path.exists(dz) else None
        if cur != v["sha1"]:
            copy.append(rel)
            if cur is not None and rel in prev and cur != prev[rel]["sha1"]:
                hand.append(rel)
            if cur is not None and rel not in prev:
                unmanaged.append(rel)
    for rel, v in prev.items():
        if rel not in new:
            dz = t.path(rel)
            if os.path.exists(dz):
                delete.append(rel)
                if sha1(dz) != v["sha1"]:
                    hand.append(rel)
    print("install %s (origin %s) -> %s: copy %d, delete %d, unchanged %d" % (
        project, man["origin"], t.dz, len(copy), len(delete), len(new) - len(copy)))
    for title, ps in (("copy", copy), ("delete", delete), ("changed by hand since the last install", hand),
                      ("replaces files no record owns", unmanaged)):
        if ps:
            print("  %s (%d): %s" % (title, len(ps), _show(ps)))
    if hand and not force:
        raise SystemExit("dropzone files were changed by hand (listed above); --force overwrites them (backed up first)")
    if dry:
        print("dry run: nothing changed")
        return 0
    bk = os.path.join(t.backups, datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    for rel in copy + delete:
        dz = t.path(rel)
        if os.path.exists(dz):
            os.makedirs(os.path.dirname(os.path.join(bk, rel)), exist_ok=True)
            shutil.copy2(dz, os.path.join(bk, rel))
    for rel in copy:
        dz = t.path(rel)
        os.makedirs(os.path.dirname(dz), exist_ok=True)
        shutil.copyfile(os.path.join(out, rel), dz)
    for rel in delete:
        _remove(t, rel)
    _record(t, man, bdir, new)
    print("installed; backup of replaced/deleted files: %s" % (bk if copy or delete else "-"))
    return 0


def _remove(t, rel):
    os.remove(t.path(rel))
    d = os.path.dirname(t.path(rel))
    while os.path.normcase(d) != os.path.normcase(t.dz) and not os.listdir(d):
        os.rmdir(d)
        d = os.path.dirname(d)


def _record(t, man, bdir, files):
    try:
        build = os.path.relpath(bdir, WS).replace("\\", "/")
    except ValueError:                                         # another drive: the absolute path
        build = bdir
    rec = {"installed": datetime.datetime.now().isoformat(timespec="seconds"),
           "build": build, "project": man["project"], "origin": man["origin"],
           "files": files}
    t.save(man["project"], rec)
    print("record %s: %d files" % (os.path.join(t.records, naming.slug(man["project"]) + ".json"), len(files)))


def uninstall(project, dropzone=None, dry=False, force=False):
    t = Target(dropzone)
    recs = t.load()
    if project not in recs:
        raise SystemExit("no install record of %r in %s (records: %s)" % (project, t.records, ", ".join(recs) or "none"))
    if not dry and t.real and game_running():
        raise SystemExit("JustCause3.exe is running: close the game first")
    files = recs[project]["files"]
    gone, hand = [], []
    for rel, v in files.items():
        dz = t.path(rel)
        if os.path.exists(dz):
            gone.append(rel)
            if sha1(dz) != v["sha1"]:
                hand.append(rel)
    print("uninstall %s from %s: delete %d of %d recorded files" % (project, t.dz, len(gone), len(files)))
    if hand:
        print("  changed by hand (%d): %s" % (len(hand), _show(hand)))
        if not force:
            raise SystemExit("--force deletes them too (backed up first)")
    if dry:
        print("dry run: nothing changed")
        return 0
    bk = os.path.join(t.backups, datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + "_uninstall_" + naming.slug(project))
    for rel in gone:
        os.makedirs(os.path.dirname(os.path.join(bk, rel)), exist_ok=True)
        shutil.copy2(t.path(rel), os.path.join(bk, rel))
        _remove(t, rel)
    t.drop(project)
    print("uninstalled; backup: %s" % (bk if gone else "-"))
    return 0


def adopt(bdir, dropzone=None, allow_diff=False):
    """Record the dropzone's current copies of the manifest's paths as installed (their real hashes)."""
    t = Target(dropzone)
    man = load_manifest(os.path.abspath(bdir))
    files, diff, missing = {}, [], []
    for rel, v in man["files"].items():
        dz = t.path(rel)
        if not os.path.exists(dz):
            missing.append(rel)
            continue
        h = sha1(dz)
        files[rel] = {"sha1": h, "size": os.path.getsize(dz), "step": v["step"]}
        if h != v["sha1"]:
            diff.append(rel)
    print("dropzone vs manifest: %d identical, %d different, %d missing" % (len(files) - len(diff), len(diff), len(missing)))
    for title, ps in (("different", diff), ("missing", missing)):
        for p in ps:
            print("  %s %s %s" % (title, man["files"][p]["step"], p))
    if (diff or missing) and not allow_diff:
        raise SystemExit("not adopting (--allow-diff records the dropzone copies as they are)")
    own = owners(t.load(), man["project"])
    clash = sorted(set(files) & set(own))
    if clash:
        raise SystemExit("not adopting: %d files are owned by another record (%s): %s" % (
            len(clash), ", ".join(sorted({own[r] for r in clash})), _show(clash)))
    extra = sorted(set(tree_files(t.dz)) - set(man["files"]))
    print("not managed (left alone): %s" % ("  ".join(extra) or "-"))
    _record(t, man, os.path.abspath(bdir), files)
    return 0


def records(dropzone=None):
    t = Target(dropzone)
    recs = t.load()
    print("%s: %d install record(s) in %s" % (t.dz, len(recs), t.records))
    for p, r in sorted(recs.items()):
        print("  %-20s %4d files, installed %s from %s, origin %s" % (p, len(r["files"]), r["installed"], r["build"], r["origin"]))
