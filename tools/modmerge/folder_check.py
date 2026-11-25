"""UF-3: is the dropzone what the merger put there? For the editor's warning at launch (godot/editor/ui/game_folder_check.gd).

The install record (`_state/installed.json`) already says what the merger wrote, so no marker file is needed anywhere. `check` compares names and sizes
only (no hashing: 31,639 files, 16 GB) and has to be free of false alarms:

  - the editor's own live tools write previews outside the record: every `jc3mod_live` folder and `editor/live/` (OWN_LIVE) are not foreign;
  - the game's own install ships a file there (GAME_SHIPPED);
  - Windows junk and readmes (TOP_IGNORE, as for a mod's top level) do nothing in the game;
  - a foreign file byte-identical to vanilla does nothing either (compared only while the list is short);
  - removals waiting for `finish-live` are still in the record;
  - a record from before sizes were stored only compares names, and an mtime is never read (it changes when a game folder moves to another PC).

`move_foreign` moves what `check` calls foreign to special-mods/_unmanaged/<time>/ (the merger's folder for that), `restore_foreign` puts it back.
"""
import datetime
import fnmatch
import os
import shutil

from .core import MergeError, TOP_IGNORE, norm, rj
from .install import game_running

OWN_LIVE_DIR = "jc3mod_live"                        # live_ee.py, live_house.py, live_spawn_data.py
OWN_LIVE_PREFIX = "editor/live/"                    # live_ee.py <path.ee>, live_house.py
GAME_SHIPPED = {"videos/corona_video.bikc"}         # a 0-byte file from 2015: the game's own install puts it in the dropzone
VANILLA_COMPARE_MAX = 200                           # above this it is a real mod anyway; reading archives for all of it would only cost time


def is_own_live(key):
    return OWN_LIVE_DIR in key.split("/") or key.startswith(OWN_LIVE_PREFIX)


def is_junk(key):
    return any(fnmatch.fnmatch(key.rsplit("/", 1)[-1], pat) for pat in ("desktop.ini", "thumbs.db")) or (
        "/" not in key and any(fnmatch.fnmatch(key, pat) for pat in TOP_IGNORE))


def _scan(dropzone):
    """{key: (rel, size)} of the dropzone, names and sizes only."""
    out = {}
    for d, _, files in os.walk(dropzone):
        for f in files:
            p = os.path.join(d, f)
            rel = os.path.relpath(p, dropzone).replace("\\", "/")
            try:
                out[norm(rel)] = (rel, os.path.getsize(p))
            except OSError:
                pass
    return out


def _foreign(layout, vanilla=None):
    rec = rj(layout.record, {}) or {}
    managed = rec.get("files", {})
    dz = _scan(layout.dropzone) if os.path.isdir(layout.dropzone) else {}
    keys = [k for k in dz if k not in managed and k not in GAME_SHIPPED and not is_own_live(k) and not is_junk(k)]
    if vanilla is not None and len(keys) <= VANILLA_COMPARE_MAX:
        same = []
        for k in keys:
            try:
                if vanilla.exists(k) and dz[k][1] == len(vanilla.read(k)):
                    with open(os.path.join(layout.dropzone, *dz[k][0].split("/")), "rb") as f:
                        if f.read() == vanilla.read(k):
                            same.append(k)
            except (OSError, ValueError, KeyError):
                pass
        keys = [k for k in keys if k not in same]
    return rec, managed, dz, sorted(keys)


def check(layout, vanilla=None):
    """{state: clean | foreign | interrupted | no_game, profile, foreign: [rel], changed: [rel], missing: [rel]}."""
    if not os.path.isdir(layout.dropzone):
        return {"state": "no_game", "profile": "", "foreign": [], "changed": [], "missing": []}
    rec, managed, dz, keys = _foreign(layout, vanilla)
    changed = sorted(v["rel"] for k, v in managed.items() if k in dz and "size" in v and dz[k][1] != v["size"])
    missing = sorted(v["rel"] for k, v in managed.items() if k not in dz and not v.get("pending_remove"))
    out = {"profile": rec.get("profile", ""), "foreign": [dz[k][0] for k in keys], "changed": changed, "missing": missing}
    if os.path.exists(layout.journal):
        out["state"] = "interrupted"
    else:
        out["state"] = "foreign" if keys or changed or missing else "clean"
    return out


def move_foreign(layout, log=print):
    """Moves every foreign file to special-mods/_unmanaged/<time>/. Returns the stamp ("" = nothing to move)."""
    if layout.is_real_game() and game_running():
        raise MergeError("JustCause3.exe is running: close the game first")
    _, _, dz, keys = _foreign(layout)
    if not keys:
        return ""
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = os.path.join(layout.unmanaged, stamp)
    for k in keys:
        rel = dz[k][0]
        dst = os.path.join(base, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.move(os.path.join(layout.dropzone, *rel.split("/")), dst)
    log("moved %d files to %s" % (len(keys), base))
    return stamp


def restore_foreign(layout, stamp, log=print):
    """Puts the files of one move back. A file that exists in the dropzone by now stays, and its moved copy too."""
    if layout.is_real_game() and game_running():
        raise MergeError("JustCause3.exe is running: close the game first")
    base = os.path.join(layout.unmanaged, stamp)
    if not os.path.isdir(base):
        raise MergeError("nothing moved under %s" % base)
    n = 0
    for d, _, files in os.walk(base):
        for f in files:
            p = os.path.join(d, f)
            dst = os.path.join(layout.dropzone, os.path.relpath(p, base))
            if not os.path.exists(dst):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(p, dst)
                n += 1
    log("put %d files back" % n)
    return n
