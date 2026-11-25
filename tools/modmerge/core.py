"""Mod merger core: layout, mod scan, profiles, the merge itself and its report (docs/modmerge.md).

dropzone = merge(vanilla, [mod 1, ..., mod n]) is a pure function of the mods' files, the profile and vanilla. `merge()` never
reads dropzone; it writes a staging folder plus a report, and install.py moves the result into dropzone.
"""
import collections
import concurrent.futures
import datetime
import fnmatch
import hashlib
import json
import multiprocessing
import os
import re
import shutil
import sys
import time

from . import adapters, base_edit, builtin
from .vanilla import NoVanilla, Vanilla
from .zipin import UnsafeZip, extract

_SETUP = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "setup"))
if _SETUP not in sys.path:
    sys.path.insert(0, _SETUP)
import inifile  # noqa: E402  (tools/setup: the one jc3mod.ini editor)

builtin.install_all()

ENGINE = "modmerge-3"           # bump when the per-path decision for the same inputs could change (part of the cache key)
NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\- ]{0,63}$")
DLC_RX = re.compile(r"^[a-z0-9_]{1,64}$")     # a DLC folder name under dlc_win64
RESERVED = {"profiles"}         # plus anything starting with '_' or '.'
GAME_TOP = {"accomplishments", "ai", "animations", "characters", "climate", "dlc", "dropzone", "editor", "effects", "entities",
            "environment", "global", "graphs", "locations", "missions", "models", "online", "profile", "scripts", "settings",
            "sound", "terrain", "text", "textures", "ui", "vehicles", "videos", "win64"}   # VFS top-level folders (assets.db)
TOP_IGNORE = ["mod.json", "base_edit.json", "objects.json", "readme*", "*.md", "*.txt", "license*", "changelog*", "*.url", "desktop.ini", "thumbs.db"]


class MergeError(Exception):
    pass


def sha1_file(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def norm(rel):
    return rel.replace("\\", "/").lower()


LINKS_ENV = "JC3_LINKS"         # "off": copy instead of hard-linking (tools/re/linkcopy.py has the same switch for the builder)


def link(src, dst):
    """dst = src as a hard link (OP-5: staging and the published mod hold the build's files, not copies). An existing dst is removed first,
    never truncated: it may be a link. False when no link can be made (another volume, FAT, a share, the link limit, JC3_LINKS=off): the
    caller copies. The rule that makes links safe: a linked file is never written in place, only replaced (a temp name + os.replace)."""
    if os.path.lexists(dst):
        os.remove(dst)
    if os.environ.get(LINKS_ENV, "").strip().lower() in ("off", "0", "no", "false"):
        return False
    try:
        os.link(src, dst)
        return True
    except OSError:
        return False


def wj(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, sort_keys=False)
    os.replace(tmp, path)


def rj(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _inside(a, b):
    """True if real path a is b or inside b."""
    a, b = os.path.normcase(os.path.realpath(a)), os.path.normcase(os.path.realpath(b))
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:              # different drives
        return False


class Layout:
    """Where everything lives. Default root = the game folder (workspace/..); tests pass a stand-in root."""

    def __init__(self, root, dropzone=None, mods=None):
        self.root = os.path.abspath(root)
        self.mods = os.path.abspath(mods or os.path.join(self.root, "special-mods"))
        self.dropzone = os.path.abspath(dropzone or os.path.join(self.root, "dropzone"))
        if _inside(self.dropzone, self.mods) or _inside(self.mods, self.dropzone):
            raise MergeError("dropzone and special-mods must not contain each other (%s, %s)" % (self.dropzone, self.mods))
        self.state = os.path.join(self.mods, "_state")
        self.profiles = os.path.join(self.mods, "profiles")
        self.unmanaged = os.path.join(self.mods, "_unmanaged")
        self.zips = os.path.join(self.state, "zips")
        self.record = os.path.join(self.state, "installed.json")
        self.backup = os.path.join(self.state, "backup")
        self.journal = os.path.join(self.state, "install.journal.json")

    def staging(self, profile):
        return os.path.join(self.state, "staging", profile)

    def staging_index(self, profile):
        return os.path.join(self.state, "staging", profile + ".json")

    def report_path(self, profile, ext="json"):
        return os.path.join(self.state, "reports", "%s.%s" % (profile, ext))

    def is_real_game(self):
        return os.path.exists(os.path.join(self.root, "JustCause3.exe"))


# ---------------------------------------------------------------- hashes (cached by size + mtime)

RACY_NS = 2 * 10 ** 9           # an entry taken less than this after the file's mtime is checked again: a same-size write in the same clock tick keeps the mtime


def _trusted(v, st):
    """v = [size, mtime_ns, sha1(, taken_ns)] still describes the file with stat `st` (entries without taken_ns predate the racy rule)."""
    return v[0] == st.st_size and v[1] == st.st_mtime_ns and (len(v) < 4 or v[3] - v[1] >= RACY_NS)


class HashCache:
    def __init__(self, layout):
        self.path = os.path.join(layout.state, "hashes.json")
        self.d = rj(self.path, {}) or {}
        self.dirty = False

    def file(self, path):
        st = os.stat(path)
        k = os.path.normcase(os.path.abspath(path))
        v = self.d.get(k)
        if v and _trusted(v, st):
            return v[2]
        h = sha1_file(path)
        self.d[k] = [st.st_size, st.st_mtime_ns, h, time.time_ns()]
        self.dirty = True
        return h

    def known(self, path, sha):
        """Record a hash the caller knows without reading the file (OP-5: a hard link or a copy of a file whose sha1 was checked)."""
        st = os.stat(path)
        self.d[os.path.normcase(os.path.abspath(path))] = [st.st_size, st.st_mtime_ns, sha, time.time_ns()]
        self.dirty = True

    def prefetch(self, paths, workers):
        """Hash the files whose cache entry is missing or stale on a thread pool (opening a fresh file is mostly latency:
        virus scanners, cold disks; hashlib releases the GIL). Same entries `file` would write, in the same order."""
        todo = []
        for path in dict.fromkeys(paths):
            st = os.stat(path)
            v = self.d.get(os.path.normcase(os.path.abspath(path)))
            if not (v and _trusted(v, st)):
                todo.append(path)
        if len(todo) < 2:
            return
        def one(path):
            return os.stat(path), sha1_file(path)
        with concurrent.futures.ThreadPoolExecutor(workers) as ex:
            got = list(ex.map(one, todo))
        now = time.time_ns()
        for path, (st, h) in zip(todo, got):         # entries are written here, in path order, like `file` would
            self.d[os.path.normcase(os.path.abspath(path))] = [st.st_size, st.st_mtime_ns, h, now]
            self.dirty = True

    def vanilla(self, vanilla, path):
        if isinstance(vanilla, NoVanilla) or not vanilla.exists(path):
            return None
        k = "vanilla|%s|%s" % (vanilla.stamp, path)
        if k not in self.d:
            self.d[k] = vanilla.sha1(path)
            self.dirty = True
        return self.d[k]

    def older(self, vanilla, path):
        """{archive: sha1} of the superseded vanilla copies of a path (see Vanilla.older)."""
        if isinstance(vanilla, NoVanilla):
            return {}
        k = "older|%s|%s" % (vanilla.stamp, path)
        if k not in self.d:
            self.d[k] = {a: hashlib.sha1(d).hexdigest() for a, d in vanilla.older(path)}
            self.dirty = True
        return self.d[k]

    def save(self):
        if self.dirty:
            wj(self.path, self.d)
            self.dirty = False


# ---------------------------------------------------------------- mods

class Mod:
    def __init__(self, name, kind, source, root, meta, warnings, folder=None):
        self.name = name            # folder name or zip stem
        self.kind = kind            # "folder" | "zip"
        self.source = source        # folder or zip file
        self.root = root            # folder whose layout is the dropzone layout
        self.meta = meta            # parsed mod.json (validated), {} if none
        self.warnings = warnings
        self._files = None
        # where a base_edit.json may sit: the dropzone-layout root and the folders above it up to the mod (or extract) folder
        folder = folder or source
        self.folder = folder        # the mod folder (a zip's extract folder): mod.json's relative folders start here
        self.home, d = [], root
        while True:
            self.home.append(d)
            if os.path.normcase(os.path.abspath(d)) == os.path.normcase(os.path.abspath(folder)) or len(self.home) > 3:
                break
            d = os.path.dirname(d)
            if not _inside(d, folder):
                break

    def files(self):
        """{normalised path: (spelled relpath, abs path)}"""
        if self._files is None:
            self._files = _walk(self)
        return self._files

    def apply_variants(self, vanilla):
        """mod.json `dlc_variants` (map packages, tools/editor/package.py): for each DLC this vanilla has, the files of its folder replace
        the mod's default copies (the defaults are made for a player without that DLC). Returns the DLC names used."""
        used = []
        for dlc, rel in sorted(self.meta.get("dlc_variants", {}).items()):
            if not vanilla.has_dlc(dlc):
                continue
            d = os.path.join(self.folder, *rel.split("/"))
            if not os.path.isdir(d) or _is_link(d) or not _inside(d, self.folder):
                self.warnings.append("dlc_variants: folder %r for %s not found; the default copies stay" % (rel, dlc))
                continue
            sub = Mod(self.name, self.kind, self.source, d, {}, [], self.folder)
            self.files().update(sub.files())
            self.warnings += sub.warnings
            used.append(dlc)
        return used

    def describe(self):
        m = self.meta
        return {"name": self.name, "kind": self.kind, "title": m.get("name", self.name), "version": m.get("version", ""),
                "author": m.get("author", ""), "description": m.get("description", ""), "files": len(self.files()),
                "warnings": list(self.warnings)}


def _read_meta(folder, warnings):
    p = os.path.join(folder, "mod.json")
    if not os.path.isfile(p):
        return {}
    try:
        if os.path.getsize(p) > 1 << 20:
            raise ValueError("mod.json larger than 1 MiB")
        with open(p, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raise ValueError("mod.json is not an object")
    except (ValueError, OSError) as e:
        warnings.append("mod.json ignored: %s" % e)
        return {}
    meta = {}
    for k in ("name", "version", "author", "description", "root", "checks"):
        if k in raw:
            if isinstance(raw[k], str) and len(raw[k]) <= 2000:
                meta[k] = raw[k]
            else:
                warnings.append("mod.json: %r ignored (must be a short string)" % k)
    if "ignore" in raw:
        if isinstance(raw["ignore"], list) and all(isinstance(x, str) for x in raw["ignore"]):
            meta["ignore"] = raw["ignore"][:200]
        else:
            warnings.append("mod.json: 'ignore' must be a list of strings")
    if "base" in raw:          # world bases (B1d, bases.py): which other mod's copy a file was built on; checked after the merge
        meta["base"] = raw["base"] if isinstance(raw["base"], dict) else {}
    if "dlc_variants" in raw:  # map packages: {DLC folder name: folder of the copies made for players with that DLC} (Mod.apply_variants)
        dv = raw["dlc_variants"]
        if isinstance(dv, dict) and len(dv) <= 32 and all(isinstance(k, str) and DLC_RX.match(k) and isinstance(v, str) and _safe_rel(v)
                                                          for k, v in dv.items()):
            meta["dlc_variants"] = {k: _safe_rel(v) for k, v in dv.items()}
        else:
            warnings.append("mod.json: 'dlc_variants' ignored (must map DLC folder names to relative folders)")
    if "root" in meta:
        r = _safe_rel(meta["root"])
        if not r:
            warnings.append("mod.json: unsafe 'root' %r ignored" % meta["root"])
            del meta["root"]
        else:
            meta["root"] = r
    return meta


def _safe_rel(r):
    """A mod.json folder as a plain relative path with '/', or None when it is empty or could leave the mod folder."""
    r = r.replace("\\", "/").strip("/")
    if not r or len(r) > 200 or any(p in ("", ".", "..") for p in r.split("/")) or ":" in r:
        return None
    return r


def _resolve_root(folder, meta, warnings, descend_single):
    """The dropzone-layout folder inside a mod: mod.json "root", else a 'dropzone' subfolder, else the folder itself.
    Zips that wrap everything in one top-level folder are unwrapped once (descend_single)."""
    if descend_single and not os.path.isfile(os.path.join(folder, "mod.json")):
        names = [n for n in os.listdir(folder) if not _top_ignored(n, [])]
        if len(names) == 1 and os.path.isdir(os.path.join(folder, names[0])) and names[0].lower() not in GAME_TOP:
            sub = os.path.join(folder, names[0])
            submeta = _read_meta(sub, warnings)
            return _resolve_root(sub, submeta, warnings, False) + (submeta,)
    if "root" in meta:
        r = os.path.join(folder, *meta["root"].split("/"))
        if os.path.isdir(r) and _inside(r, folder):
            return (r,)
        warnings.append("mod.json 'root' %r not found; using the mod folder" % meta["root"])
    dz = os.path.join(folder, "dropzone")
    if os.path.isdir(dz):
        return (dz,)
    return (folder,)


def _top_ignored(name, extra):
    n = name.lower()
    return any(fnmatch.fnmatchcase(n, g) for g in TOP_IGNORE) or any(fnmatch.fnmatchcase(n, g.lower()) for g in extra)


def _is_link(path):
    return os.path.islink(path) or (hasattr(os.path, "isjunction") and os.path.isjunction(path))


def _walk(mod):
    out, extra = {}, mod.meta.get("ignore", [])
    root = mod.root
    for d, dirs, files in os.walk(root, followlinks=False):
        keep = []
        for x in sorted(dirs):
            if _is_link(os.path.join(d, x)):
                mod.warnings.append("link skipped: %s" % os.path.relpath(os.path.join(d, x), root))
            else:
                keep.append(x)
        dirs[:] = keep
        for f in sorted(files):
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root).replace("\\", "/")
            if "/" not in rel and _top_ignored(f, []):
                continue
            if any(fnmatch.fnmatchcase(rel.lower(), g.lower()) for g in extra):
                continue
            if _is_link(p):
                mod.warnings.append("link skipped: %s" % rel)
                continue
            k = norm(rel)
            if k in out:
                mod.warnings.append("duplicate path (case): %s" % rel)
                continue
            out[k] = (rel, p)
    return out


def scan(layout, hashes=None):
    """All mods in special-mods: folders and *.zip (zips are extracted once into _state/zips with safety checks).
    Returns ({name: Mod}, [problems])."""
    mods, problems = {}, []
    if not os.path.isdir(layout.mods):
        return mods, problems
    entries = sorted(os.listdir(layout.mods))
    folders = {n for n in entries if os.path.isdir(os.path.join(layout.mods, n))}
    for n in entries:
        p = os.path.join(layout.mods, n)
        if n.startswith(("_", ".")) or n.lower() in RESERVED:
            continue
        if n in folders:
            if _is_link(p):
                problems.append("%s: linked mod folders are not allowed (could point into dropzone)" % n)
                continue
            if not NAME_RX.match(n):
                problems.append("%s: unusable mod name (letters, digits, _ . - and spaces, up to 64)" % n)
                continue
            w = []
            meta = _read_meta(p, w)
            r = _resolve_root(p, meta, w, False)
            mods[n] = Mod(n, "folder", p, r[0], meta, w)
        elif n.lower().endswith(".zip"):
            stem = n[:-4]
            if stem in folders:
                problems.append("%s: a folder with the same name exists; the folder is used" % n)
                continue
            if not NAME_RX.match(stem):
                problems.append("%s: unusable mod name" % n)
                continue
            try:
                folder = _zip_folder(layout, stem, p, hashes)
            except UnsafeZip as e:
                problems.append("%s: rejected: %s" % (n, e))
                continue
            w = []
            meta = _read_meta(folder, w)
            r = _resolve_root(folder, meta, w, True)
            if len(r) > 1:
                meta = r[1] or meta
            mods[stem] = Mod(stem, "zip", p, r[0], meta, w, folder)
    return mods, problems


def _zip_folder(layout, stem, zpath, hashes):
    h = hashes.file(zpath) if hashes else sha1_file(zpath)
    dest = os.path.join(layout.zips, "%s-%s" % (stem, h[:12]))
    if not os.path.isdir(dest):
        os.makedirs(layout.zips, exist_ok=True)
        for old in os.listdir(layout.zips):          # one extracted copy per zip name
            if old.startswith(stem + "-") and len(old) == len(stem) + 13:
                shutil.rmtree(os.path.join(layout.zips, old), ignore_errors=True)
        extract(zpath, dest)
    return dest


# ---------------------------------------------------------------- profiles

def profile_path(layout, name):
    if not NAME_RX.match(name) or name != name.strip():
        raise MergeError("bad profile name %r" % name)
    return os.path.join(layout.profiles, name + ".json")


def load_profile(layout, name):
    p = profile_path(layout, name)
    if not os.path.exists(p):
        raise MergeError("no profile %s (%s)" % (name, p))
    prof = rj(p)
    return validate_profile(prof)


def validate_profile(prof):
    if not isinstance(prof, dict) or not isinstance(prof.get("mods"), list) or \
            not all(isinstance(m, str) for m in prof["mods"]):
        raise MergeError("profile needs \"mods\": [names in order, later wins]")
    if len(set(prof["mods"])) != len(prof["mods"]):
        raise MergeError("profile lists a mod twice")
    picks = prof.get("picks", {})
    if not isinstance(picks, dict):
        raise MergeError("profile \"picks\" must be an object {path: mod | {unit: mod}}")
    clean = {}
    for path, v in picks.items():
        if isinstance(v, str):
            v = {"*": v}
        if not isinstance(v, dict) or not all(isinstance(a, str) and isinstance(b, str) for a, b in v.items()):
            raise MergeError("bad pick for %s" % path)
        clean[norm(path)] = v
    out = dict(prof)
    out["picks"] = clean
    return out


def save_profile(layout, name, prof):
    validate_profile(prof)
    wj(profile_path(layout, name), prof)


def list_profiles(layout):
    if not os.path.isdir(layout.profiles):
        return []
    return sorted(f[:-5] for f in os.listdir(layout.profiles) if f.endswith(".json"))


def _ini(layout):
    """(text, codec) of the game's jc3mod.ini; None when there is none or it cannot be read."""
    try:
        with open(os.path.join(layout.root, "jc3mod.ini"), "rb") as f:
            return inifile.decode(f.read())
    except (OSError, ValueError):
        return None


def over_dlc(layout):
    """[dropzone] over_dlc from the game's jc3mod.ini: True / False, None when there is no ini."""
    r = _ini(layout)
    if r is None:
        return None
    text = r[0]
    return inifile.get_int(text, "dropzone", "over_dlc", 0) == 1 and inifile.get_int(text, "dropzone", "enabled", 1) != 0


def with_over_dlc(text):
    """The ini text with [dropzone] over_dlc=1 and nothing else changed (line endings kept; a missing key goes under its section,
    a missing section is appended): tools/setup/inifile.py, the one ini editor of the Python tools."""
    return inifile.set_value(text, "dropzone", "over_dlc", "1")


def ensure_over_dlc(layout):
    """Sets [dropzone] over_dlc=1 in the game's jc3mod.ini when it is off (that one line). Without it every dropzone file that a DLC
    archive also ships loses to the DLC's copy, among them the location index all projects use
    (dlc/w901_scorpiongun/w901_scorpiongun_world.bin): water boxes, buildings, props and regions never load. Returns
    "set" (written), "on" (already on), "no_ini" (no jc3mod.ini: the hook DLL is not installed) or "error: ...".
    [dropzone] enabled=0 is the user's explicit choice and is left alone ("disabled")."""
    od = over_dlc(layout)
    if od is None:
        return "no_ini"
    if od:
        return "on"
    text, codec = _ini(layout)
    if inifile.get_int(text, "dropzone", "enabled", 1) == 0:
        return "disabled"
    try:
        with open(os.path.join(layout.root, "jc3mod.ini"), "wb") as f:
            f.write(with_over_dlc(text).encode(codec))
    except OSError as e:
        return "error: %s" % e
    return "set"


# ---------------------------------------------------------------- the merge

def resolve_whole_file(path, ins, vsha, picks):
    """Whole-file decision for several different inputs. ins = [(mod, sha1)] in order. Returns (winner, how, conflict, notes).
    Mods whose file equals vanilla changed nothing, so they don't compete (a three-way merge at file level)."""
    notes = []
    changed = [(m, h) for m, h in ins if h != vsha] if vsha else list(ins)
    if vsha and len(changed) < len(ins):
        notes.append("unchanged vanilla copy in: %s" % ", ".join(m for m, h in ins if h == vsha))
    distinct = {h for _, h in changed}
    pick = picks.get("*")
    names = [m for m, _ in ins]
    if pick is not None and pick not in names:
        notes.append("pick %r ignored (mod does not ship this path); resolved by order" % pick)
        pick = None
    if len(distinct) == 1 and pick is None:
        win = changed[-1][0]
        return win, ("vanilla-equal" if len(changed) < len(ins) else "identical"), None, notes
    if pick is not None:
        win, how = pick, "pick"
    else:
        win, how = changed[-1][0], "order"
    values = {m: h[:12] + ("  (= vanilla)" if h == vsha else "") for m, h in ins}
    return win, how, adapters.Conflict("*", values, win, how), notes


def merge(layout, profile_name, vanilla, profile=None, log=print, write=True, jobs=1, mods=None):
    """Merge the profile's mods over vanilla into the staging folder. Returns the report (also saved as JSON + text).
    jobs > 1: hash files on threads and decide the cache-missing adapter paths on a spawn process pool (same result as 1).
    mods: {name: Mod} instead of scanning layout.mods (the builder merges its island layers' outputs this way, layers.py)."""
    prof = validate_profile(profile) if profile is not None else load_profile(layout, profile_name)
    hashes = HashCache(layout)
    mods, problems = (dict(mods), []) if mods is not None else scan(layout, hashes)
    errors, warnings = [], []
    sel = []
    for n in prof["mods"]:
        if n not in mods:
            why = [p for p in problems if p.startswith((n + ":", n + ".zip:"))]
            errors.append("profile mod %r not usable: %s" % (n, "; ".join(why) or "not found in " + layout.mods))
        else:
            sel.append(mods[n])
    warnings += problems
    variants = {m.name: v for m in sel for v in [m.apply_variants(vanilla)] if v}
    for m in sel:
        if m.meta.get("checks", "passed") != "passed":
            errors.append("mod %s: mod.json says checks = %r; not merging it" % (m.name, m.meta["checks"]))
        for w in m.warnings:
            warnings.append("mod %s: %s" % (m.name, w))
    edits, n_edits = [], {}
    for m in sel:
        try:
            es, _ = base_edit.load(m)
        except base_edit.EditFileError as e:
            errors.append("mod %s: %s; not merging it" % (m.name, e))
            continue
        edits += es
        n_edits[m.name] = len(es)
    od = over_dlc(layout)
    report = {"engine": ENGINE, "profile": profile_name, "time": datetime.datetime.now().isoformat(timespec="seconds"),
              "root": layout.root, "staging": layout.staging(profile_name), "vanilla": vanilla.stamp,
              "over_dlc": od, "mods": [], "paths": [], "warnings": warnings, "errors": errors, "stats": {}}
    if errors:
        _save_report(layout, report)
        return report
    by_path = {}
    for m in sel:
        for k, (rel, ab) in m.files().items():
            by_path.setdefault(k, []).append((m, rel, ab))
    for m in sel:
        report["mods"].append(dict(m.describe(), source=m.source, **({"edits": n_edits[m.name]} if n_edits.get(m.name) else {}),
                                   **({"dlc_variants": variants[m.name]} if m.name in variants else {})))
    cache_path = os.path.join(layout.state, "cache", "index.json")
    cache = rj(cache_path, {}) or {}
    blobs = os.path.join(layout.state, "cache", "blobs")
    stats = {"paths": 0, "copy": 0, "identical": 0, "whole-file": 0, "merge": 0, "conflicts": 0, "cached": 0, "computed": 0}
    known = not isinstance(vanilla, NoVanilla)
    plan = {}                                           # key -> (rel, source abs path, sha1, size)
    jobs = max(1, int(jobs or 1))
    if jobs > 1:
        hashes.prefetch([ab for k in sorted(by_path) for _, _, ab in by_path[k]], jobs)
    # pass 1: per path, the cheap part (hashes, picks, cache lookup). Cache misses are decided in pass 2, inline or on a pool.
    todo, deferred = [], []
    for k in sorted(by_path):
        ins = by_path[k]
        cad = adapters.find(k)
        if cad is not None and cad.companion(k):        # decided after its companion (below)
            deferred.append(k)
            continue
        ent = {"path": ins[-1][1], "mods": [m.name for m, _, _ in ins], "notes": [], "conflicts": []}
        if len({rel for _, rel, _ in ins}) > 1:
            ent["notes"].append("spelled differently: " + ", ".join(sorted({rel for _, rel, _ in ins})))
        hs = [(m.name, hashes.file(ab)) for m, _, ab in ins]
        picks = _file_picks(prof["picks"].get(k, {}))
        for unit, pm in picks.items():
            if pm not in ent["mods"]:
                warnings.append("stale pick %s [%s] = %r: that mod is not selected or does not ship the path" % (k, unit, pm))
        job = None
        if len(ins) > 1 and len({h for _, h in hs}) > 1:
            ad = adapters.find(k)
            key_src = [ENGINE, (ad.name, ad.version) if ad else "whole", vanilla.stamp, k, hs, sorted(picks.items())]
            ckey = hashlib.sha1(json.dumps(key_src).encode()).hexdigest()
            hit = cache.get(ckey)
            if hit and (hit["source"] or os.path.exists(os.path.join(blobs, hit["sha1"]))):
                job = (ad, ckey, hit)
            else:
                job = (ad, ckey, None)
        todo.append((k, ins, ent, hs, picks, job))
    remote = {}
    if jobs > 1 and isinstance(vanilla, Vanilla):
        remote = _decide_pool([t for t in todo if t[5] and t[5][2] is None and _builtin(t[5][0])], vanilla, hashes, blobs, jobs)
    def finish(k, ins, ent, hs, picks, job, comp=None):
        if job is None and len(ins) == 1:
            m, rel, ab = ins[0]
            ent.update(case="copy", winner=m.name, how="only", sha1=hs[0][1])
            if picks:
                ent["notes"].append("pick ignored: only one mod ships this path")
            src = ab
            stats["copy"] += 1
        elif job is None:
            m, rel, ab = ins[-1]
            ent.update(case="identical", winner=m.name, how="identical", sha1=hs[-1][1])
            src = ab
            stats["identical"] += 1
        else:
            ad, ckey, res = job
            cached = res is not None
            if not cached:
                res = remote[k] if k in remote else _decide(k, ins, hs, ad, vanilla, hashes, picks, blobs, known, comp)
                cache[ckey] = res
            if not ins and not (res["case"] == "merge" and res["source"] is None):
                if res["notes"]:
                    warnings.append("%s: vanilla's copy stays, not derived from the merged %s (%s)"
                                    % (k, comp.path, "; ".join(res["notes"])))
                return
            stats["cached" if cached else "computed"] += 1
            if cached:
                ent["cached"] = True
            ent.update(case=res["case"], winner=res["winner"], how=res["how"], sha1=res["sha1"])
            ent["conflicts"] = res["conflicts"]
            ent["notes"] += res["notes"]
            stats[res["case"]] += 1
            stats["conflicts"] += len(res["conflicts"])
            if res["source"]:
                src = next(ab for m, _, ab in ins if m.name == res["source"])
                ent["path"] = next(rel for m, rel, _ in ins if m.name == res["source"])
            else:
                src = os.path.join(blobs, res["sha1"])
        stats["paths"] += 1
        vs = hashes.vanilla(vanilla, k) if known else None
        if known:
            old = hashes.older(vanilla, k)
            for m, h in hs:
                hit = sorted(a for a, oh in old.items() if oh == h and h != vs)
                if hit:
                    ent["notes"].append("mod %s ships the OLDER vanilla copy from %s (superseded by a patch/DLC; reverts those changes)"
                                        % (m, ", ".join(hit)))
        ent["vanilla"] = "unknown" if not known else ("absent" if vs is None else ("same" if vs == ent["sha1"] else "differs"))
        if ent["vanilla"] == "same":
            ent["notes"].append("identical to vanilla (has no effect)")
        dlc = vanilla.dlc_archives(k)
        if dlc:
            ent["dlc"] = dlc
        plan[k] = (ent["path"], src, ent["sha1"])
        ent["_key"] = k
        report["paths"].append(ent)

    for t in todo:
        finish(*t)
    # base edits (M5): every mod's object edits on top of merge(vanilla, mods), before the companion paths so a bundle's .toc
    # follows the edited bundle
    edited = {}
    if edits:
        edited = _base_edits(edits, [m.name for m in sel], prof, plan, report, vanilla, known, hashes, cache, blobs, by_path,
                             stats, warnings)
    # companion-bound paths (a bundle's .toc, routes.routec): decided against their companion's merged result. Also derived
    # when no mod ships them but the companion got a new encode (its vanilla .toc would point into the old layout).
    for c, _ in list(plan.items()):
        d = adapters.dependent_of(c)
        e = next((x for x in report["paths"] if x.get("_key") == c), None)
        if d and d not in by_path and d not in deferred and known and vanilla.exists(d) and e is not None \
                and e["case"] in ("merge", "edit") and e["winner"] in ("(merged)", "(edited)"):
            deferred.append(d)
    for k in sorted(deferred):
        ins = by_path.get(k, [])
        ad = adapters.find(k)
        cpath = ad.companion(k)
        ent = {"path": ins[-1][1] if ins else k, "mods": [m.name for m, _, _ in ins], "notes": [], "conflicts": []}
        if len({rel for _, rel, _ in ins}) > 1:
            ent["notes"].append("spelled differently: " + ", ".join(sorted({rel for _, rel, _ in ins})))
        hs = [(m.name, hashes.file(ab)) for m, _, ab in ins]
        picks = _file_picks(prof["picks"].get(k, {}))
        for unit, pm in picks.items():
            if pm not in ent["mods"]:
                warnings.append("stale pick %s [%s] = %r: that mod is not selected or does not ship the path" % (k, unit, pm))
        vc_sha = hashes.vanilla(vanilla, cpath) if known else None
        final = plan.get(cpath)
        final_sha = final[2] if final else vc_sha
        ships = {m.name: ab for m, _, ab in by_path.get(cpath, [])}
        seen_sha = {m.name: (hashes.file(ships[m.name]) if m.name in ships else vc_sha) for m, _, _ in ins}
        job = None
        if not ins or (len(ins) > 1 and len({h for _, h in hs}) > 1) or any(h != final_sha for h in seen_sha.values()):
            key_src = [ENGINE, (ad.name, ad.version), vanilla.stamp, k, hs, sorted(picks.items()), cpath, final_sha,
                       sorted(seen_sha.items())]
            ckey = hashlib.sha1(json.dumps(key_src).encode()).hexdigest()
            hit = cache.get(ckey)
            ok = hit and (hit["source"] or hit["case"] == "skip" or os.path.exists(os.path.join(blobs, hit["sha1"])))
            job = (ad, ckey, hit if ok else None)
        comp = None
        if job is not None and job[2] is None:
            vc = vanilla.read(cpath) if known and vc_sha else None
            fin = _read(final[1]) if final else vc
            comp = adapters.Companion(cpath, fin, vc, {m.name: (_read(ships[m.name]) if m.name in ships else vc)
                                                       for m, _, _ in ins})
        elif job is not None:
            comp = adapters.Companion(cpath, None, None, {})
        if job is not None and seen_sha and any(h != final_sha for h in seen_sha.values()):
            ent["notes"].append("rewritten against the merged %s" % cpath)
        finish(k, ins, ent, hs, picks, job, comp)
    if edited:
        _toc_sizes(edited, plan, report, vanilla, known, hashes, blobs, stats)
    for e in report["paths"]:
        e.pop("_key", None)
    for k, v in prof["picks"].items():
        if k not in by_path and _file_picks(v):
            warnings.append("pick for %s: no selected mod ships this path" % k)
    dlc_paths = [e["path"] for e in report["paths"] if e.get("dlc")]
    if dlc_paths and od is not True:
        warnings.append("%d path(s) are also shipped by DLC archives, which outrank dropzone unless [dropzone] over_dlc=1 "
                        "(jc3mod.ini %s; install switches it on): %s" % (len(dlc_paths), "missing" if od is None else "over_dlc=0",
                                                                          _short(dlc_paths)))
    report["stats"] = stats
    from . import bases                 # B1d: mod.json bases: a clash with the copy a mod was built on is no conflict; stale warned
    bases.annotate(report, {m.name: m for m in sel})
    wj(cache_path, cache)
    if write:
        _stage(layout, profile_name, plan, report, log, jobs, hashes)
    hashes.save()
    _save_report(layout, report)
    return report


def _edit_unit(u):
    return u.startswith(("edit:", "static:")) or "/edit:" in u


def _file_picks(picks):
    """A path's picks without the base-edit units (those are the edit pass's, base_edit.py)."""
    return {u: m for u, m in picks.items() if not _edit_unit(u)}


def _base_edits(edits, order, prof, plan, report, vanilla, known, hashes, cache, blobs, by_path, stats, warnings):
    """Apply the mods' base edits (base_edit.py) to the plan: every edited container becomes a new blob, its report entry
    case `edit` (the decision before the edits is kept under `base`). Returns {path: new size} of edited top-level files."""
    def sha(p):
        if p in plan:
            return plan[p][2]
        return hashes.vanilla(vanilla, p) if known else None

    def read(p):
        if p in plan:
            return _read(plan[p][1])
        return vanilla.read(p) if known and vanilla.exists(p) else None

    def vread(p):
        return vanilla.read(p) if known and vanilla.exists(p) else None

    def store(data):
        h = hashlib.sha1(data).hexdigest()
        os.makedirs(blobs, exist_ok=True)
        bp = os.path.join(blobs, h)
        if not os.path.exists(bp):
            tmp = "%s.%d.tmp" % (bp, os.getpid())
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, bp)
        return h

    names = set(order)
    for k, v in prof["picks"].items():
        for u, m in v.items():
            if _edit_unit(u) and m not in names:
                warnings.append("stale pick %s [%s] = %r: that mod is not selected" % (k, u, m))
    ep = base_edit.EditPass(edits, order, prof["picks"], read, sha, vread, cache, vanilla.stamp,
                            base_edit.index_paths(list(plan)))
    ep.store, ep.blob_ok = store, lambda h: os.path.exists(os.path.join(blobs, h))
    ep.run()
    warnings += ep.warnings
    sizes = {}
    for p, o in sorted(ep.outputs.items()):
        e = next((x for x in report["paths"] if x.get("_key") == p), None)
        if e is None:
            e = {"path": p, "mods": [], "notes": [], "conflicts": []}
            report["paths"].append(e)
            e["_key"] = p
            vs = hashes.vanilla(vanilla, p) if known else None
            e["vanilla"] = "unknown" if not known else ("absent" if vs is None else "differs")
            dlc = vanilla.dlc_archives(p)
            if dlc:
                e["dlc"] = dlc
            stats["paths"] += 1
        else:
            e["base"] = {x: e[x] for x in ("case", "how", "winner", "sha1")}
            if e.get("vanilla") == "same":
                e["vanilla"] = "differs"
                e["notes"] = [n for n in e["notes"] if n != "identical to vanilla (has no effect)"]
        e.update(case="edit", how="base_edit", winner="(edited)", sha1=o["sha1"], edited_by=o["edited_by"])
        if o.get("entries"):
            e["notes"].append("base edits in " + ", ".join(o["entries"]))
        e["notes"] += o.get("notes", [])
        e["conflicts"] = e["conflicts"] + o["conflicts"]
        stats["conflicts"] += len(o["conflicts"])
        stats["edit"] = stats.get("edit", 0) + 1
        plan[p] = (e["path"], os.path.join(blobs, o["sha1"]), o["sha1"])
        if not p.endswith(base_edit.ad_sarc.BUNDLE_EXTS):
            sizes[p] = os.path.getsize(plan[p][1])
    report["edits"] = ep.records
    stats["edits"] = sum(1 for r in ep.records if r["status"] == "applied")
    stats["edits_orphaned"] = sum(1 for r in ep.records if r["status"] == "orphaned")
    stats["edits_cached"], stats["edits_computed"] = ep.cached, ep.computed
    return sizes


def _toc_sizes(sizes, plan, report, vanilla, known, hashes, blobs, stats):
    """An edited top-level file keeps its size in its own location's bundle .toc (offset 0 entries list the file size)."""
    for p, size in sorted(sizes.items()):
        loc = p.rsplit(".", 1)[0]
        for t in (loc + ".nl.toc", loc + ".bl.toc"):
            src = plan[t][1] if t in plan else (None if not known or not vanilla.exists(t) else "vanilla")
            if src is None:
                continue
            data = vanilla.read(t) if src == "vanilla" else _read(src)
            try:
                new = base_edit.toc_sizes(data, {p: size})
            except adapters.CannotMerge as x:
                report["warnings"].append("%s: unreadable (%s); the size of the edited %s is not updated in it" % (t, x, p))
                continue
            if new is None:
                continue
            h = hashlib.sha1(new).hexdigest()
            bp = os.path.join(blobs, h)
            if not os.path.exists(bp):
                os.makedirs(blobs, exist_ok=True)
                with open(bp + ".tmp", "wb") as f:
                    f.write(new)
                os.replace(bp + ".tmp", bp)
            e = next((x for x in report["paths"] if x.get("_key") == t), None)
            if e is None:
                e = {"path": t, "mods": [], "notes": [], "conflicts": [], "_key": t, "vanilla": "differs"}
                report["paths"].append(e)
                stats["paths"] += 1
            else:
                e["base"] = {x: e.get(x) for x in ("case", "how", "winner", "sha1")}
            e.update(case="edit", how="base_edit", winner="(edited)", sha1=h)
            e["notes"].append("size of the edited top-level %s updated" % p)
            stats["edit"] = stats.get("edit", 0) + 1
            plan[t] = (e["path"], bp, h)


def _decide(k, ins, hs, ad, vanilla, hashes, picks, blobs, known, comp=None):
    notes = []
    if ad is not None:
        try:
            vbytes = vanilla.read(k) if known else None
            kw = {"older": vanilla.older(k)} if known and ad.wants_older else {}
            if comp is not None:
                kw["companion"] = comp
            r = ad.merge(k, vbytes, [(m.name, _read(ab)) for m, _, ab in ins], picks, **kw)
            if r is None:                               # companion-derived path without inputs: nothing to change
                return {"case": "skip", "winner": None, "how": None, "sha1": None, "source": None, "conflicts": [],
                        "notes": []}
            if r.source is not None:
                sha = dict(hs)[r.source]
            else:
                sha = hashlib.sha1(r.data).hexdigest()
                os.makedirs(blobs, exist_ok=True)
                bp = os.path.join(blobs, sha)
                if not os.path.exists(bp):
                    tmp = "%s.%d.tmp" % (bp, os.getpid())           # pool workers may write the same blob
                    with open(tmp, "wb") as f:
                        f.write(r.data)
                    os.replace(tmp, bp)
            return {"case": "merge", "winner": r.source or "(merged)", "how": "adapter:" + ad.name, "sha1": sha,
                    "source": r.source, "conflicts": [c.to_json() for c in r.conflicts], "notes": list(r.notes)}
        except adapters.CannotMerge as e:
            notes.append("adapter %s could not merge (%s); whole-file decision" % (ad.name, e))
    if not ins:
        return {"case": "skip", "winner": None, "how": None, "sha1": None, "source": None, "conflicts": [], "notes": notes}
    vsha = hashes.vanilla(vanilla, k) if known else None
    win, how, conflict, n2 = resolve_whole_file(k, hs, vsha, picks)
    return {"case": "whole-file", "winner": win, "how": how, "sha1": dict(hs)[win], "source": win,
            "conflicts": [conflict.to_json()] if conflict else [], "notes": notes + n2}


def _read(path):
    with open(path, "rb") as f:
        return f.read()


# ---------------------------------------------------------------- process pool for cache-missing adapter decisions

_Mod = collections.namedtuple("_Mod", "name")
_WORKER = {}


class _FixedHashes:
    """What _decide asks the hash cache for inside a worker: vanilla's sha1 of the path, worked out by the parent."""

    def __init__(self, vsha):
        self.vsha = vsha

    def vanilla(self, vanilla, path):
        return self.vsha


def _builtin(ad):
    """Adapters of this package (a worker has only those registered; test or plug-in adapters are decided inline)."""
    return ad is not None and type(ad).__module__.rsplit(".", 1)[-1].startswith("ad_")


def _worker_init(db):
    _WORKER["vanilla"] = Vanilla(db)


def _worker_decide(k, ins, hs, picks, blobs, vsha):
    return _decide(k, [(_Mod(n), rel, ab) for n, rel, ab in ins], hs, adapters.find(k), _WORKER["vanilla"],
                   _FixedHashes(vsha), picks, blobs, True)


def _decide_pool(items, vanilla, hashes, blobs, jobs):
    """{path: decision} for items = [(k, ins, ent, hs, picks, (ad, ckey, None))] decided on spawned worker processes. Each
    decision is a pure function of its inputs, so the result equals the inline one; the caller still consumes them in path order.
    Fewer than two items: nothing to overlap, the caller decides inline."""
    if len(items) < 2:
        return {}
    items = sorted(items, key=lambda t: -sum(os.path.getsize(ab) for _, _, ab in t[1]))     # big ones first: shortest makespan
    ctx = multiprocessing.get_context("spawn")
    with concurrent.futures.ProcessPoolExecutor(min(jobs, len(items)), mp_context=ctx, initializer=_worker_init,
                                                initargs=(vanilla.db,)) as ex:
        futs = {k: ex.submit(_worker_decide, k, [(m.name, rel, ab) for m, rel, ab in ins], hs, picks, blobs,
                             hashes.vanilla(vanilla, k))
                for k, ins, _, hs, picks, _ in items}
        return {k: f.result() for k, f in futs.items()}


def _short(paths, n=6):
    return ", ".join(paths if len(paths) <= n else paths[:n] + ["... (%d more)" % (len(paths) - n)])


def _copy_hash(src, tmp):
    """Copy src to tmp and return the sha1 of the bytes read (one pass over the source instead of copy + re-read)."""
    h = hashlib.sha1()
    with open(src, "rb") as fi, open(tmp, "wb") as fo:
        for chunk in iter(lambda: fi.read(1 << 20), b""):
            h.update(chunk)
            fo.write(chunk)
    return h.hexdigest()


def _link_hash(src, tmp, hashes):
    """tmp = src, a hard link where it can be (OP-5), else a copy hashed on the way. Returns the source's sha1: for a link the hash cache's
    (the merge read the source through it), so a linked file is not read again."""
    if link(src, tmp):
        return hashes.file(src) if hashes is not None else sha1_file(src)
    return _copy_hash(src, tmp)


def _stage(layout, profile, plan, report, log, jobs=1, hashes=None):
    """Make the staging folder hold exactly the plan (incremental: unchanged files stay). A staged file is a hard link of its source where it
    can be, else a copy hashed on the way; either way the source must still be what was merged. The staged files go into `hashes` with the
    sha1 they were checked against, so install's check does not read them again."""
    st = layout.staging(profile)
    idx_path = layout.staging_index(profile)
    old = rj(idx_path, {}) or {}
    new, copied = {}, 0
    os.makedirs(st, exist_ok=True)
    copies = []
    for k, (rel, src, sha) in sorted(plan.items()):
        dst = os.path.join(st, *rel.split("/"))
        o = old.get(k)
        if o and o["sha1"] == sha and o["rel"] == rel and os.path.exists(dst):
            s = os.stat(dst)
            if s.st_size == o["size"] and s.st_mtime_ns == o["mtime"]:
                new[k] = o
                continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if o and o["rel"] != rel:
            _remove(st, o["rel"])
        copies.append((k, rel, src, sha, dst, dst + ".mmtmp"))
    if jobs > 1 and len(copies) > 1:                   # many small files: the open() latency overlaps
        with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
            hashed = list(ex.map(lambda c: _link_hash(c[2], c[5], hashes), copies))
    else:
        hashed = None
    for n, (k, rel, src, sha, dst, tmp) in enumerate(copies):
        got = hashed[n] if hashed is not None else _link_hash(src, tmp, hashes)
        if got != sha:
            os.remove(tmp)
            raise MergeError("%s changed while merging (expected %s, got %s); run again" % (src, sha[:12], got[:12]))
        os.replace(tmp, dst)
        s = os.stat(dst)
        new[k] = {"rel": rel, "sha1": sha, "size": s.st_size, "mtime": s.st_mtime_ns}
        if hashes is not None:
            hashes.known(dst, sha)
        copied += 1
    for k, o in old.items():
        if k not in new:
            _remove(st, o["rel"])
    # anything else in staging (a crashed run, a hand edit) goes too
    for d, _, files in os.walk(st):
        for f in files:
            k = norm(os.path.relpath(os.path.join(d, f), st))
            if k not in new:
                os.remove(os.path.join(d, f))
    _prune(st)
    wj(idx_path, new)
    report["stats"]["staged_copied"] = copied
    report["stats"]["staged_kept"] = len(new) - copied
    log("staged %d files in %s (%d copied, %d unchanged)" % (len(new), st, copied, len(new) - copied))


def _remove(base, rel):
    p = os.path.join(base, *rel.split("/"))
    if os.path.exists(p):
        os.remove(p)


def _prune(base):
    for d, dirs, files in os.walk(base, topdown=False):
        if d != base and not os.listdir(d):
            os.rmdir(d)


def staged_files(layout, profile):
    return rj(layout.staging_index(profile), {}) or {}


# ---------------------------------------------------------------- report

def _save_report(layout, report):
    wj(layout.report_path(report["profile"]), report)
    os.makedirs(os.path.dirname(layout.report_path(report["profile"], "txt")), exist_ok=True)
    with open(layout.report_path(report["profile"], "txt"), "w", encoding="utf-8") as f:
        f.write(render(report, full=True))


def _j(v):
    s = json.dumps(v)
    if isinstance(v, list) and len(v) == 16:              # a world matrix: its position
        s = "pos(%s)" % ", ".join("%.2f" % x for x in v[12:15])
    return s if len(s) <= 50 else s[:47] + "..."


def render(report, full=False):
    L = []
    s = report.get("stats", {})
    L.append("merge of profile %s (%s), vanilla %s" % (report["profile"], report["time"], report["vanilla"]))
    L.append("mods (later wins): " + (", ".join("%s [%d files]" % (m["name"], m["files"]) for m in report["mods"]) or "-"))
    if s:
        L.append("paths %d: copy %d, identical %d, whole-file %d, merged %d; conflicts %d; decisions cached %d, computed %d"
                 % (s["paths"], s["copy"], s["identical"], s["whole-file"], s["merge"], s["conflicts"], s["cached"],
                    s["computed"]))
    recs = report.get("edits") or []
    if recs:
        L.append("base edits: %d object(s) applied, %d lost / partly, %d orphaned; %d file(s) edited"
                 % (sum(r["status"] == "applied" for r in recs), sum(r["status"] in ("lost", "partly") for r in recs),
                    sum(r["status"] == "orphaned" for r in recs), s.get("edit", 0)))
    for e in report["errors"]:
        L.append("ERROR   " + e)
    for w in report["warnings"]:
        L.append("warning " + w)
    conf = [e for e in report["paths"] if e["conflicts"]]
    if conf:
        L.append("conflicts:")
        for e in conf:
            for c in e["conflicts"]:
                L.append("  %s  [%s]  winner %s by %s   %s" % (e["path"], c["unit"], c["winner"], c["how"],
                                                             "  ".join("%s=%s" % kv for kv in c["values"].items())))
    if full and recs:
        L.append("base edits (vanilla -> base = merged mods -> final):")
        for r in recs:
            if r["status"] == "orphaned":
                L.append("  orphaned  %s #%d %s %s: %s" % (r["mod"], r["n"], r["op"], r["target"], r["why"]))
                continue
            L.append("  %-9s %s %s %s [%s %s] in %s%s%s" % (r["status"], r["mod"], "/".join(r["ops"]), r["target"], r["class"],
                                                         r["name"], r["path"], "/" + r["entry"] if r["entry"] else "",
                                                         "  (deleted)" if r["deleted"] else ""))
            for u in r["units"]:
                L.append("      %-12s %s -> %s -> %s" % (u["prop"], _j(u["vanilla"]), _j(u["base"]), _j(u["final"])))
    if full:
        L.append("paths:")
        for e in report["paths"]:
            extra = []
            if e.get("dlc"):
                extra.append("dlc: " + ",".join(a.split("/")[1] for a in e["dlc"]))
            if e.get("vanilla") not in ("absent", "unknown"):
                extra.append("vanilla " + e["vanilla"])
            extra += e["notes"]
            L.append("  %-10s %-14s %-20s %s%s" % (e["case"], e["how"], e["winner"], e["path"],
                                                  ("   (" + "; ".join(extra) + ")") if extra else ""))
    return "\n".join(L) + "\n"
