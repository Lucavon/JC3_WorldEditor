"""Source keys: what the build caches and step stamps hash instead of file bytes (plan OP-3, docs/sync-speed.md "Cache keys").

A cache key or a stamp has to change when the code that makes the output changes, and only then. File bytes change with a comment, a
docstring, a line ending, a re-indent or a `git checkout`; the normalised AST (native.normalised_ast: no comments, docstrings, positions or
line endings) changes exactly when the behaviour can. And the set of files must not depend on what one process happened to import first:
`closure` follows every import statement in the source, anywhere in the file (function bodies and `try` blocks included), so a module that
`terrain_gen` imports lazily (terrain_physics, earth_vec, ...) is in the key whether or not the run that made the key had loaded it yet.

    closure([script, ...])        every local module reachable by an import statement (tools/re, tools/re/blend, tools/adf, tools/editor, tools)
    closure_digest([script, ...]) (sha1, {relative path: digest of its normalised AST})
    ast_digest(path)              one file; the raw bytes' sha1 if it does not parse
    file_sha1(path)               sha1 of any file; a persistent cache keyed by path, size and mtime (a 4.3 GB heightmap is hashed once)

The Rust kernels are part of what makes an output, so a closure that holds a `native*.py` module also holds, as `kernels/<component>`, the hash of the Rust
sources behind it (`kernel_digests`: tools/native/build.py records them per component in build/native/current.json, for the DLL that is loaded). This file is
never part of a closure (how a key is made is not an input of what it keys). `skip` names more modules to leave out (tool_digest passes `worldlayout`: its
values go into the key instead).
A change in how a digest is made that should change them all bumps NORMAL_FORM (or terrain_gen.KEY_VERSION).
Not followed: a module imported through a computed name (`import_module(name)`); `dynamic_imports` lists those, and the test fails on any in the
generator's closure.

The hash cache is `build/cache_keys/hashes.json` (override the folder with JC3_CACHE_KEYS_DIR). A file whose mtime is younger than RACY seconds
is not remembered (it may still be written to), and a cache that cannot be read or written only costs time.
"""
import ast
import atexit
import hashlib
import json
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
TOOLS = os.path.join(WS, "tools")
SEARCH = (os.path.join(TOOLS, "re"), os.path.join(TOOLS, "re", "blend"), os.path.join(TOOLS, "adf"), os.path.join(TOOLS, "editor"), TOOLS)
NORMAL_FORM = 1         # bump when the normal form changes (native.normalised_ast is the normaliser; a change there changes every digest once)
RACY = 3.0              # s: a file modified more recently than this is hashed again next time

sys.path.insert(0, HERE)
import native  # noqa: E402


def keys_dir():
    return os.environ.get("JC3_CACHE_KEYS_DIR") or os.path.join(WS, "build", "cache_keys")


# ---------------------------------------------------------------- persistent hash cache

_store = None          # {path: {"size", "mtime", "sha1", "ast"}}
_dirty = False
_lock = threading.RLock()      # the builder's leaf steps compute their stamps on threads


def _store_path():
    return os.path.join(keys_dir(), "hashes.json")


def _load():
    global _store
    with _lock:
        return _load_locked()


def _load_locked():
    global _store
    if _store is None:
        try:
            with open(_store_path(), encoding="utf-8") as f:
                d = json.load(f)
            _store = d["files"] if d.get("form") == NORMAL_FORM else {}
        except (OSError, ValueError, KeyError, TypeError):
            _store = {}
    return _store


def flush():
    """Write the entries added since the last flush (merged into what another process wrote meanwhile). Best effort."""
    global _dirty, _store
    with _lock:
        _flush_locked()


def _flush_locked():
    global _dirty, _store
    if not _dirty or _store is None:
        return
    path = _store_path()
    try:
        merged = {}
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if d.get("form") == NORMAL_FORM:
                merged = d["files"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        merged.update(_store)
        gone = [p for p in merged if not os.path.exists(p)]         # (a build folder that was deleted)
        for p in gone:
            del merged[p]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"form": NORMAL_FORM, "files": merged}, f)
        os.replace(tmp, path)
        _store, _dirty = merged, False
    except OSError:
        pass


atexit.register(flush)


def _remember(path, st, **kw):
    global _dirty
    if time.time_ns() - st.st_mtime_ns < RACY * 1e9:
        return
    with _lock:
        e = _load().get(path)
        if e is None or (e["size"], e["mtime"]) != (st.st_size, st.st_mtime_ns):
            e = _store[path] = {"size": st.st_size, "mtime": st.st_mtime_ns}
        e.update(kw)
        _dirty = True


def _known(path, st, kind):
    e = _load().get(path)
    if e is not None and e["size"] == st.st_size and e["mtime"] == st.st_mtime_ns:
        return e.get(kind)
    return None


def file_sha1(path):
    """sha1 hex of a file's bytes. Remembered by path, size and mtime (nanoseconds): an unchanged 4.3 GB heightmap costs one stat."""
    path = os.path.abspath(path)
    st = os.stat(path)
    got = _known(path, st, "sha1")
    if got:
        return got
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    if os.stat(path).st_mtime_ns == st.st_mtime_ns:                 # not changed while it was read
        _remember(path, st, sha1=h.hexdigest())
    return h.hexdigest()


# ---------------------------------------------------------------- normalised AST

def ast_digest(path):
    """sha1 of a Python file's normal form (no comments, docstrings, positions, line endings). A file that does not parse hashes by its bytes."""
    path = os.path.abspath(path)
    st = os.stat(path)
    got = _known(path, st, "ast")
    if got:
        return got
    with open(path, "rb") as f:
        raw = f.read()
    try:
        d = hashlib.sha1(native.normalised_ast(raw).encode()).hexdigest()
    except (SyntaxError, ValueError, RecursionError):
        d = "raw:" + hashlib.sha1(raw).hexdigest()
    _remember(path, st, ast=d)
    return d


# ---------------------------------------------------------------- import closure

_imp = {}              # path -> ((size, mtime), ([(module, [names], level)], [line numbers of imports through a computed name]))


def _scan(path):
    """([(dotted module, [from-names], relative level)] of every import statement in the file, [line numbers of imports through a computed name])."""
    st = os.stat(path)
    e = _imp.get(path)
    if e and e[0] == (st.st_size, st.st_mtime_ns):
        return e[1]
    with open(path, "rb") as f:
        raw = f.read()
    found, dyn = [], []
    try:
        tree = ast.parse(raw)           # (the parser takes any line ending)
    except (SyntaxError, ValueError):
        tree = None
    for node in ast.walk(tree) if tree is not None else ():
        if isinstance(node, ast.Import):
            found += [(a.name, [], 0) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            found.append((node.module or "", [a.name for a in node.names], node.level))
        elif isinstance(node, ast.Call):
            f = node.func
            fn = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if fn in ("__import__", "import_module"):
                a0 = node.args[0] if node.args else None
                if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                    found.append((a0.value, [], 0))
                else:
                    dyn.append(node.lineno)
    out = (sorted(set((m, tuple(n), lv) for m, n, lv in found)), dyn)
    _imp[path] = ((st.st_size, st.st_mtime_ns), out)
    return out


KERNELS = {"native.py": "core", "native_patch.py": "patch", "native_nav.py": "nav", "native_raster.py": "raster", "native_landmark.py": "landmark"}


def kernel_digests(files):
    """{"kernels/<component>": the hash of the Rust sources of that component of the kernel DLL} for the native*.py modules among `files`: what a key or a stamp
    holds of the kernels a tool calls (native.kernel_digest; native.NativeError when there is no DLL: nothing can be built then)."""
    return {"kernels/" + c: native.kernel_digest(c) for c in sorted({KERNELS[b] for b in (os.path.basename(f) for f in files) if b in KERNELS})}


def _find(root, parts):
    """(files, package folder or None) of the module path `parts` under `root`: the __init__.py of each package on the way, then the module itself."""
    files, cur = [], root
    for i, p in enumerate(parts):
        pkg = os.path.join(cur, p)
        if os.path.isfile(os.path.join(pkg, "__init__.py")):
            files.append(os.path.join(pkg, "__init__.py"))
            cur = pkg
        elif i == len(parts) - 1 and os.path.isfile(pkg + ".py"):
            return files + [pkg + ".py"], None
        elif os.path.isdir(pkg) and i < len(parts) - 1:         # (a folder without __init__.py, like re/blend: only its modules count)
            cur = pkg
        else:
            return [], None
    return files, cur


def module_files(mod, names=(), level=0, here=None):
    """The files one import statement can mean: `mod` (dotted) in any search folder (relative ones: next to the importing file), and for `from mod import n`
    the submodule n if there is one. Union over the search folders: Python takes the first, a key must not depend on the order."""
    parts = [p for p in mod.split(".") if p]
    roots = list(SEARCH)
    if level:                                                  # `from . import x` is the importing file's folder, each further dot one folder up
        up = here
        for _ in range(level - 1):
            up = os.path.dirname(up)
        roots = [up]
    out = []
    for root in roots:
        files, pkg = _find(root, parts) if parts else ([], root)
        out += files
        if pkg:
            for n in names:
                out += _find(pkg, [n])[0]
    return sorted({os.path.abspath(p) for p in out})


def closure(scripts, skip=(), cut=()):
    """Sorted absolute paths of `scripts` and every local module they reach through import statements (never this file, never a module named in `skip`).
    `cut` = {(importing module name, imported module name)}: edges not followed (an import inside a function that no build of the output calls)."""
    seen, todo = set(), [os.path.abspath(s) for s in scripts]
    skip, cut = set(skip), set(cut)
    while todo:
        f = todo.pop()
        me = os.path.splitext(os.path.basename(f))[0]
        if f in seen or me == "srckey" or me in skip:
            continue
        seen.add(f)
        for mod, names, level in _scan(f)[0]:
            if (me, mod.split(".")[0]) in cut or mod.split(".")[0] in skip:
                continue
            todo += [p for p in module_files(mod, names, level, os.path.dirname(f)) if p not in seen]
    return sorted(seen)


def dynamic_imports(files):
    """[(file, line)] of imports through a computed name in `files`: the closure cannot follow these."""
    return [(f, ln) for f in files for ln in _scan(f)[1]]


def rel(path):
    """The path as keys name it: relative to tools/, forward slashes (a moved checkout keeps its keys)."""
    try:
        return os.path.relpath(path, TOOLS).replace("\\", "/")
    except ValueError:
        return os.path.abspath(path).replace("\\", "/")


def closure_digest(scripts, skip=(), cut=()):
    """(hex, {relative path: AST digest}) of the closure of `scripts`, with the kernels its native modules call (`kernel_digests`). The hex covers names and
    digests, so adding or removing a module changes it."""
    paths = closure(scripts, skip, cut)
    files = {rel(f): ast_digest(f) for f in paths}
    files.update(kernel_digests(paths))
    h = hashlib.sha1(b"closure %d\n" % NORMAL_FORM)
    for r in sorted(files):
        h.update(r.encode() + b"\0" + files[r].encode() + b"\n")
    return h.hexdigest(), files


def changed(old, new):
    """Names of the files whose digest differs between two {path: digest} dicts, added and removed ones included (for 'why did this step run')."""
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
