"""Install: merge into staging, check, then make the managed part of dropzone equal to staging in one journaled step, keeping
one backup generation (docs/modmerge.md "Install").

Dropzone is never a merge input. It is only compared with the install record (`_state/installed.json`, the files the merger
wrote last time) to find hand edits and files the merger never wrote ("unmanaged"). Unmanaged files at paths the merge writes
with identical content are simply adopted; anything else unmanaged is listed and moved to `special-mods/_unmanaged/<time>/`
only with --move-unmanaged (the user's agreement).

Every change is an op in `_state/install.journal.json`, written before dropzone is touched: replaced and removed files are
moved (same volume, instant) into `_state/backup.new/`, new content is copied in via a temp name + rename. A failure rolls the
ops back; a crash leaves the journal, and every later install refuses until `rollback` has run. After success the backup
becomes `_state/backup/` (one generation) and `rollback` can undo the whole install later.

Dropzone files are real copies, never hard links to staging (OP-5, D5: the game reads them, and a hand edit there must not reach a
build). A copy keeps its source's modification time, and its sha1 goes into the hash cache (core.HashCache), so the next install
knows the dropzone without reading it again; a hand edit changes the time and is read.

Live install (`live=True`, L1c; docs/modmerge.md "Live install"): allowed while the game runs. Every new file is first copied
to `<name>.mmtmp` next to its target and every replaced file is *copied* (not moved) into the backup, then all targets are
swapped with one `os.replace` each in a tight loop, so the streamer never sees a missing or half-written file. Removals are not
applied: a removed file may still belong to a loaded location, so they are returned (`p["deferred"]`) and kept in
`_state/live_pending.json` (still in the install record, so `status` stays consistent) until `finish_live()` runs after the
caller has unloaded / reloaded the locations (`build.py plan` says which). `finish_live` moves them into the same backup
generation (its own journal while it runs), so `rollback` (game closed, or `live=True`) still undoes the whole install.
"""
import datetime
import os
import shutil
import subprocess
import time

from .core import HashCache, MergeError, ensure_over_dlc, merge, norm, rj, sha1_file, staged_files, wj


def _staged_size(layout, profile, rel):
    """The size for the record: `folder_check` compares it at the editor's start, without hashing."""
    return os.path.getsize(os.path.join(layout.staging(profile), *rel.split("/")))


def game_running():
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq JustCause3.exe"], capture_output=True, text=True)
        return "JustCause3.exe" in r.stdout
    except OSError:
        return False


def dropzone_files(layout):
    out = {}
    if not os.path.isdir(layout.dropzone):
        return out
    for d, _, files in os.walk(layout.dropzone):
        for f in files:
            rel = os.path.relpath(os.path.join(d, f), layout.dropzone).replace("\\", "/")
            out[norm(rel)] = rel
    return out


def plan(layout, profile, hashes=None):
    """Compare staging with dropzone and the install record. Returns a dict of path lists (keys normalised). hashes: a core.HashCache
    for the dropzone files (None = read them all)."""
    staged = staged_files(layout, profile)
    rec = rj(layout.record, {}) or {}
    managed = rec.get("files", {})
    dz = dropzone_files(layout)
    p = {"add": [], "replace": [], "unchanged": [], "adopt": [], "remove": [], "hand": [], "unmanaged_conflict": [],
         "unmanaged_extra": [], "first_run": not rec}
    cur_sha = {}
    for k in set(dz) & (set(staged) | set(managed)):
        path = os.path.join(layout.dropzone, dz[k])
        cur_sha[k] = hashes.file(path) if hashes is not None else sha1_file(path)
    for k, s in sorted(staged.items()):
        if k not in dz:
            p["add"].append(k)
            continue
        cur = cur_sha[k]
        if k in managed:
            if cur != managed[k]["sha1"]:
                p["hand"].append(k)
            (p["unchanged"] if cur == s["sha1"] else p["replace"]).append(k)
        elif cur == s["sha1"]:
            p["adopt"].append(k)
        else:
            p["unmanaged_conflict"].append(k)
    for k, m in sorted(managed.items()):
        if k not in staged and k in dz:
            p["remove"].append(k)
            if cur_sha[k] != m["sha1"]:
                p["hand"].append(k)
    p["unmanaged_extra"] = sorted(k for k in dz if k not in staged and k not in managed)
    p["_dz"], p["_staged"], p["_managed"] = dz, staged, managed
    return p


def _short(keys, rels, n=10):
    xs = [rels.get(k, k) for k in keys]
    return "  ".join(xs if len(xs) <= n else xs[:n - 2] + ["... (%d more)" % (len(xs) - n + 1)] + xs[-1:])


def describe(p, log):
    rels = dict(p["_dz"])
    rels.update({k: v["rel"] for k, v in p["_staged"].items()})
    log("dropzone: add %d, replace %d, remove %d, unchanged %d, adopt %d (unmanaged, identical)" % (
        len(p["add"]), len(p["replace"]), len(p["remove"]), len(p["unchanged"]), len(p["adopt"])))
    for title, key in (("add", "add"), ("replace", "replace"), ("remove", "remove"),
                       ("changed by hand since the last install", "hand"),
                       ("unmanaged and different from the merge (needs --move-unmanaged)", "unmanaged_conflict"),
                       ("unmanaged, no mod ships it (still loads; --move-unmanaged moves it to special-mods/_unmanaged)",
                        "unmanaged_extra")):
        if p[key]:
            log("  %s (%d): %s" % (title, len(p[key]), _short(p[key], rels)))


def pending_path(layout):
    """Deferred removals of the last live install (finish_live applies them)."""
    return os.path.join(layout.state, "live_pending.json")


def pending(layout):
    return (rj(pending_path(layout), {}) or {}).get("remove", [])


def _dlc_order(layout, report, live, log):
    """A merge with paths that DLC archives also ship needs [dropzone] over_dlc=1, or the DLC copies win: the project location
    index (a DLC file) then stays the DLC's empty one and none of the project's locations load (water boxes, buildings, props).
    The install switches that one ini line on; the DLL reads it at startup, so a running game needs a restart."""
    if not any(e.get("dlc") for e in report["paths"]):
        return
    r = ensure_over_dlc(layout)
    if r == "set":
        log("note: [dropzone] over_dlc=1 written to jc3mod.ini: dropzone files now win over DLC archives (the project's location "
            "index is one)" + ("; the running game read the old value at startup: restart it" if live else ""))
    elif r == "no_ini":
        log("warning: no jc3mod.ini in the game folder: install the hook DLL (tools\\build-mod.cmd install); without its "
            "[dropzone] over_dlc=1 the DLC archives outrank these files")
    elif r == "disabled":
        log("warning: [dropzone] enabled=0 in jc3mod.ini: DLC archives outrank the dropzone, so the project's locations "
            "(water, buildings, props) do not load")
    elif r.startswith("error"):
        log("warning: could not set [dropzone] over_dlc=1 in jc3mod.ini (%s): set it by hand" % r[len("error: "):])


def install(layout, profile, vanilla, force=False, move_unmanaged=False, dry_run=False, log=print, report=None, jobs=1,
            live=False):
    if os.path.exists(layout.journal):
        raise MergeError("a previous install was interrupted (%s); run `rollback` first" % layout.journal)
    if not dry_run and not live and layout.is_real_game() and game_running():
        raise MergeError("JustCause3.exe is running: close the game first (or install --live)")
    if live and move_unmanaged:
        raise MergeError("--live does not move unmanaged files (a moved file may belong to a loaded location); "
                         "install with the game closed")
    report = report or merge(layout, profile, vanilla, log=log, jobs=jobs)
    if report["errors"]:
        raise MergeError("merge failed: " + "; ".join(report["errors"]))
    hashes = HashCache(layout)                       # OP-5: staging and the dropzone are known by size + time, not read on every install
    # check: staging must be exactly the merge result
    staged = staged_files(layout, profile)
    want = {norm(e["path"]): e["sha1"] for e in report["paths"]}
    if set(staged) != set(want):
        raise MergeError("staging does not match the merge report; merge again")
    for k, s in staged.items():
        if s["sha1"] != want[k] or hashes.file(os.path.join(layout.staging(profile), *s["rel"].split("/"))) != s["sha1"]:
            raise MergeError("staged %s does not match its hash; merge again" % s["rel"])
    for w in report["warnings"]:
        log("warning " + w)
    p = plan(layout, profile, hashes)
    hashes.save()
    if p["first_run"]:
        log("first install by the merger: dropzone files it did not write are listed as unmanaged")
    describe(p, log)
    refuse = []
    if p["hand"] and not force:
        refuse.append("dropzone files changed by hand since the last install (listed above); --force replaces them "
                      "(backed up)")
    if p["unmanaged_conflict"] and not move_unmanaged:
        refuse.append("unmanaged dropzone files differ from the merge (listed above); --move-unmanaged moves every "
                      "unmanaged file to special-mods/_unmanaged/ first")
    if dry_run:
        for r in refuse:
            log("would refuse: " + r)
        log("dry run: dropzone not changed")
        return p
    if refuse:
        raise MergeError("; ".join(refuse))
    _dlc_order(layout, report, live, log)
    stamp =datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    new_rec = {"profile": profile, "time": stamp, "report": layout.report_path(profile),
               "files": {k: {"rel": v["rel"], "sha1": v["sha1"], "size": _staged_size(layout, profile, v["rel"])} for k, v in p["_staged"].items()}}
    deferred = []
    if live:
        # removals wait for finish_live(): they stay managed (in the record) until then
        for k in p["remove"]:
            new_rec["files"][k] = {"rel": p["_dz"][k], "sha1": p["_managed"][k]["sha1"], "pending_remove": True}
            deferred.append(p["_dz"][k])
    p["deferred"] = deferred
    if not (p["add"] or p["replace"] or (p["remove"] and not live) or deferred or
            (move_unmanaged and (p["unmanaged_conflict"] or p["unmanaged_extra"]))):
        wj(layout.record, new_rec)                   # nothing to change: keep the existing backup generation
        if os.path.exists(pending_path(layout)):     # (a normal install removes pending files itself: still managed)
            os.remove(pending_path(layout))
        log("installed profile %s: dropzone already matches (0 ops); record updated" % profile)
        return p
    ops = []
    for k in p["add"]:
        ops.append({"op": "add", "rel": p["_staged"][k]["rel"], "sha1": p["_staged"][k]["sha1"]})
    for k in p["replace"]:
        ops.append({"op": "replace", "rel": p["_dz"][k], "new": p["_staged"][k]["rel"], "sha1": p["_staged"][k]["sha1"]})
    if not live:
        for k in p["remove"]:
            ops.append({"op": "remove", "rel": p["_dz"][k]})
    if move_unmanaged:
        for k in p["unmanaged_conflict"]:
            ops.append({"op": "unmanage", "rel": p["_dz"][k], "to": os.path.join("_unmanaged", stamp)})
            ops.append({"op": "add", "rel": p["_staged"][k]["rel"], "sha1": p["_staged"][k]["sha1"]})
        for k in p["unmanaged_extra"]:
            ops.append({"op": "unmanage", "rel": p["_dz"][k], "to": os.path.join("_unmanaged", stamp)})
    bnew = layout.backup + ".new"
    if os.path.exists(bnew):
        shutil.rmtree(bnew)
    os.makedirs(bnew)
    prev = rj(layout.record)
    journal = {"state": "running", "profile": profile, "time": stamp, "backup": bnew, "prev_record": prev, "ops": ops}
    if live:
        journal["live"] = True
    wj(layout.journal, journal)
    done = 0
    try:
        if live:
            for op in ops:                           # slow part first: temp copies + backup copies, dropzone untouched
                _prepare_live(layout, op, bnew, profile)
            for op in ops:                           # then one atomic rename per file, back to back
                _replace(_dz(layout, op.get("new", op["rel"])) + ".mmtmp", _dz(layout, op.get("new", op["rel"])))
                done += 1
        else:
            for op in ops:
                _apply(layout, op, bnew, profile)
                done += 1
        wj(layout.record, new_rec)
    except BaseException as e:
        log("install failed after %d of %d ops (%s); rolling back" % (done, len(ops), e))
        _undo(layout, journal, log, check=False)
        os.remove(layout.journal)
        raise
    for op in ops:                                   # the copies' sha1 is the staged file's, which was checked above
        if op["op"] in ("add", "replace"):
            hashes.known(_dz(layout, op.get("new", op["rel"])), op["sha1"])
    hashes.save()
    journal["state"] = "done"
    wj(os.path.join(bnew, "journal.json"), journal)
    if os.path.exists(layout.backup):
        shutil.rmtree(layout.backup)
    os.rename(bnew, layout.backup)
    if deferred:
        wj(pending_path(layout), {"profile": profile, "time": stamp, "remove": deferred})
    elif os.path.exists(pending_path(layout)):
        os.remove(pending_path(layout))
    os.remove(layout.journal)
    for op in ops:
        if op["op"] in ("remove", "unmanage"):
            _prune_up(layout.dropzone, op["rel"])
    log("installed profile %s%s: %d ops; one backup generation in %s (undo with `rollback`)" % (
        profile, " (live)" if live else "", len(ops), layout.backup))
    if deferred:
        log("live: %d removal(s) deferred until the locations are reloaded (finish_live / `finish-live`): %s" % (
            len(deferred), _short(deferred, {})))
    return p


def finish_live(layout, force=False, log=print):
    """Apply the removals a live install deferred (after the caller unloaded / reloaded the locations that used them). They
    join the install's backup generation, so `rollback` restores them. Returns the removed paths."""
    pend = rj(pending_path(layout))
    if not pend or not pend.get("remove"):
        log("finish-live: nothing pending")
        return []
    if os.path.exists(layout.journal):
        raise MergeError("a previous install was interrupted (%s); run `rollback` first" % layout.journal)
    rec = rj(layout.record) or {"files": {}}
    jpath = os.path.join(layout.backup, "journal.json")
    gen = rj(jpath)
    if not gen or gen.get("time") != pend.get("time"):
        raise MergeError("the pending removals belong to install %s, but the backup generation is %s; install again"
                         % (pend.get("time"), (gen or {}).get("time")))
    ops, changed = [], []
    for rel in pend["remove"]:
        k = norm(rel)
        m = rec["files"].get(k)
        dst = _dz(layout, rel)
        if not m or not m.get("pending_remove"):
            continue                                 # re-added or no longer managed since: nothing to do
        if not os.path.exists(dst):
            continue
        if sha1_file(dst) != m["sha1"]:
            changed.append(rel)
        ops.append({"op": "remove", "rel": rel})
    if changed and not force:
        raise MergeError("pending removals changed by hand since the live install: %s; --force removes them anyway "
                         "(backed up)" % "  ".join(changed[:10]))
    bfin = layout.backup + ".fin"
    if os.path.exists(bfin):
        shutil.rmtree(bfin)
    os.makedirs(bfin)
    journal = {"state": "running", "profile": pend.get("profile"), "time": pend.get("time"), "backup": bfin,
               "prev_record": rec, "ops": ops, "finish_live": True}
    wj(layout.journal, journal)
    new_rec = dict(rec, files={k: v for k, v in rec["files"].items() if not v.get("pending_remove")})
    done = 0
    try:
        for op in ops:
            _apply(layout, op, bfin, None)
            done += 1
        wj(layout.record, new_rec)
    except BaseException as e:
        log("finish-live failed after %d of %d removals (%s); restoring them" % (done, len(ops), e))
        _undo(layout, journal, log, check=False)
        os.remove(layout.journal)
        shutil.rmtree(bfin)
        raise
    for op in ops:                                   # into the install's backup generation, so rollback undoes all of it
        src = os.path.join(bfin, "files", *op["rel"].split("/"))
        dst = os.path.join(layout.backup, "files", *op["rel"].split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.replace(src, dst)
    gen["ops"] = gen["ops"] + ops
    gen["finished_live"] = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    wj(jpath, gen)
    shutil.rmtree(bfin)
    os.remove(pending_path(layout))
    os.remove(layout.journal)
    for op in ops:
        _prune_up(layout.dropzone, op["rel"])
    log("finish-live: %d file(s) removed (in the backup generation %s)" % (len(ops), layout.backup))
    return [op["rel"] for op in ops]


def _replace(src, dst, tries=8):
    """os.replace with a short retry: the game may hold the target open for a moment while it streams it."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05 * (i + 1))


def _prepare_live(layout, op, bdir, profile):
    """Live install, phase 1: the new content as <target>.mmtmp; a replaced file is copied (not moved) into the backup."""
    if op["op"] == "replace":
        b = os.path.join(bdir, "files", *op["rel"].split("/"))
        os.makedirs(os.path.dirname(b), exist_ok=True)
        shutil.copy2(_dz(layout, op["rel"]), b)
    rel = op.get("new", op["rel"])
    dst = _dz(layout, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(os.path.join(layout.staging(profile), *rel.split("/")), dst + ".mmtmp")     # a copy, keeping the time (hash cache)


def _dz(layout, rel):
    return os.path.join(layout.dropzone, *rel.split("/"))


def _apply(layout, op, bdir, profile):
    dz = _dz(layout, op["rel"])
    if op["op"] in ("replace", "remove"):
        b = os.path.join(bdir, "files", *op["rel"].split("/"))
        os.makedirs(os.path.dirname(b), exist_ok=True)
        os.replace(dz, b)
    if op["op"] == "unmanage":
        t = os.path.join(layout.mods, op["to"], *op["rel"].split("/"))
        os.makedirs(os.path.dirname(t), exist_ok=True)
        os.replace(dz, t)
    if op["op"] in ("add", "replace"):
        rel = op.get("new", op["rel"])
        dst = _dz(layout, rel)
        src = os.path.join(layout.staging(profile), *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".mmtmp"
        shutil.copy2(src, tmp)                       # a copy, never a link (D5), keeping the time (hash cache)
        os.replace(tmp, dst)


def _undo(layout, journal, log, check=True):
    """Reverse a journal's ops (idempotent, tolerant of a half-finished run)."""
    bdir = journal["backup"]
    changed = []
    if check:
        for op in journal["ops"]:
            if op["op"] in ("add", "replace"):
                dst = _dz(layout, op.get("new", op["rel"]))
                if os.path.exists(dst) and sha1_file(dst) != op["sha1"]:
                    changed.append(op.get("new", op["rel"]))
        if changed:
            raise MergeError("dropzone files changed since that install: %s; rollback --force restores anyway"
                             % "  ".join(changed[:10]))
    for op in reversed(journal["ops"]):
        b = os.path.join(bdir, "files", *op["rel"].split("/"))
        if op["op"] in ("add", "replace"):
            dst = _dz(layout, op.get("new", op["rel"]))
            if os.path.exists(dst + ".mmtmp"):
                os.remove(dst + ".mmtmp")
            if os.path.exists(dst) and not (op["op"] == "replace" and os.path.exists(b) and
                                            os.path.normcase(dst) == os.path.normcase(_dz(layout, op["rel"]))):
                os.remove(dst)                       # a replaced file is put back by one rename below (atomic: live)
        if op["op"] in ("replace", "remove"):
            if os.path.exists(b):
                os.makedirs(os.path.dirname(_dz(layout, op["rel"])), exist_ok=True)
                _replace(b, _dz(layout, op["rel"]))
        if op["op"] == "unmanage":
            t = os.path.join(layout.mods, op["to"], *op["rel"].split("/"))
            if os.path.exists(t) and not os.path.exists(_dz(layout, op["rel"])):
                os.makedirs(os.path.dirname(_dz(layout, op["rel"])), exist_ok=True)
                os.replace(t, _dz(layout, op["rel"]))
    if journal["prev_record"] is None:
        if os.path.exists(layout.record):
            os.remove(layout.record)
    else:
        wj(layout.record, journal["prev_record"])
    for op in journal["ops"]:
        if op["op"] in ("add", "replace"):
            _prune_up(layout.dropzone, op.get("new", op["rel"]))
    for base in {os.path.join(layout.mods, op["to"]) for op in journal["ops"] if op["op"] == "unmanage"}:
        if os.path.isdir(base):
            _prune_dirs(base)
            if not os.listdir(base):
                os.rmdir(base)


def rollback(layout, force=False, log=print, live=False):
    """Undo an interrupted install (journal present) or the last completed one (backup generation). live: also while the game
    runs (replaced files come back by one rename each; then reload what `build.py plan <new> <old>` lists)."""
    if not live and layout.is_real_game() and game_running():
        raise MergeError("JustCause3.exe is running: close the game first (or rollback --live)")
    if os.path.exists(layout.journal):
        j = rj(layout.journal)
        log("rolling back the interrupted install of %s (%d ops)" % (j["profile"], len(j["ops"])))
        _undo(layout, j, log, check=False)
        os.remove(layout.journal)
        if os.path.exists(j["backup"]):
            shutil.rmtree(j["backup"])
        return
    jp = os.path.join(layout.backup, "journal.json")
    if not os.path.exists(jp):
        raise MergeError("nothing to roll back (no backup generation in %s)" % layout.backup)
    j = rj(jp)
    j["backup"] = layout.backup
    log("rolling back the install of %s from %s (%d ops)" % (j["profile"], j["time"], len(j["ops"])))
    _undo(layout, j, log, check=not force)
    shutil.rmtree(layout.backup)
    if os.path.exists(pending_path(layout)):         # removals a live install deferred: that install is undone
        os.remove(pending_path(layout))
    log("dropzone restored to its state before that install; the backup generation is used up")


def status(layout, log=print):
    rec = rj(layout.record)
    if os.path.exists(layout.journal):
        log("INTERRUPTED install pending: run `rollback`")
    if not rec:
        log("no install record: the merger has not installed into %s yet" % layout.dropzone)
        return 1
    dz = dropzone_files(layout)
    hand, missing = [], []
    for k, v in rec["files"].items():
        if k not in dz:
            missing.append(v["rel"])
        elif sha1_file(os.path.join(layout.dropzone, dz[k])) != v["sha1"]:
            hand.append(v["rel"])
    extra = [dz[k] for k in dz if k not in rec["files"]]
    log("installed profile %s at %s: %d files; dropzone: %d changed by hand, %d missing, %d unmanaged" % (
        rec["profile"], rec["time"], len(rec["files"]), len(hand), len(missing), len(extra)))
    for t, xs in (("changed", hand), ("missing", missing), ("unmanaged", extra)):
        if xs:
            log("  %s: %s" % (t, "  ".join(sorted(xs)[:20]) + (" ..." if len(xs) > 20 else "")))
    log("backup generation: %s" % ("yes" if os.path.exists(os.path.join(layout.backup, "journal.json")) else "none"))
    pend = pending(layout)
    if pend:
        log("live install: %d removal(s) pending until `finish-live`: %s" % (len(pend), "  ".join(pend[:10])))
    return 0 if not (hand or missing) else 2


def _prune_up(base, rel):
    """Remove the now-empty folders above rel (only those), up to base."""
    d = os.path.dirname(os.path.join(base, *rel.split("/")))
    while os.path.normcase(d) != os.path.normcase(base) and os.path.isdir(d) and not os.listdir(d):
        os.rmdir(d)
        d = os.path.dirname(d)


def _prune_dirs(base):
    if not os.path.isdir(base):
        return
    for d, _, _ in os.walk(base, topdown=False):
        if os.path.normcase(d) != os.path.normcase(base) and not os.listdir(d):
            os.rmdir(d)
