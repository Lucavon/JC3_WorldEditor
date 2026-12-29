"""Makes a release of the map editor: the staged files, the gates, the payload zip, the setup exe (docs/work-plans/installer.md section 6).

  python tools/release/make_release.py --ref v0.1.0           a release from a git tag (the only source a real release may have); the
                                                              version is the tag's (an explicit one, "0.1.0 --ref v0.1.0", must match)
  python tools/release/make_release.py dev --worktree         a development build from the working tree (tracked and new files);
                                                              gates are reported, not enforced, and the exe says "development build"
  Options: --dll FILE (take this DLL instead of building it)   --kernel DIR (take this folder's current.json and bin/ instead of building)
           --out DIR (default build/release/<version>)   --no-exe (stage and gates only)
           --repo DIR (make the release from that git repository, e.g. the public one of make_public.py; default this workspace)
           --assets-db FILE (the catalogue of the game's files for the game-files gate; default build/assets.db)

What it does, in order:
  1. stage   the files of the ref that tools/release/manifest.txt takes, into <out>/stage (git archive: nothing untracked can come along)
  2. add     the built files: mod/dinput8.dll (built here from the same ref's mod/ folder, in <out>/build_mod, with the version in its
             resource), the kernel DLL with its current.json (built here from the same ref's tools/native, in <out>/kernel, with this
             PC's paths remapped), the game's two 3D sculpt kernels mod/jc3_sculpt3d.dll + mod/jc3_patchmesh.dll (same tree), tools/release/version.json (with the code digests of the staged tree, tools/setup/digests.py, run
             inside it with its own kernel), LICENSE, THIRD-PARTY.md
  3. gates   version (a release: MAJOR.MINOR.PATCH, the ref is the tag v<version>, docs/releases/<version>.md is in it with notes),
             names (no PDB, map, memory or agent file), leak (no path of this PC, user name or private host in any byte),
             dependencies (every DLL import is part of Windows), game files (no staged file is a file of the game's archives),
             kernel (the staged tools load the staged kernel and find it in date with their own Python sources),
             notices (our licence, the third-party list and every linked crate's licence text are there: licenses/index.json)
  4. report  <out>/report.md and <out>/pdb_names.md (what is in the payload that was read from the official PDB: plan P2)
  5. pack    <out>/payload.zip (sorted, fixed dates: the same input gives the same bytes) and the setup exe with its sha256
  6. dist    <out>/dist, the files for the release page: the setup exe, the same files as JC3MapEditor-<version>.zip, our binaries alone
             (JC3MapEditor-<version>-binaries.zip: the DLL, the kernel, the ini template, the licences) and SHA256SUMS.txt

A gate that fails stops a release. Exit code 0 = everything passed (or --worktree).
Both builds run at below normal priority on half the cores. The kernel's first build in an <out> folder compiles every crate
(a few minutes); later runs only what changed.
"""
import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
GAME = os.path.dirname(WS)
sys.path.insert(0, HERE)
import licenses  # noqa: E402
import versioninfo  # noqa: E402

BAD_NAMES = ["*.pdb", "*.map", "*pdb_names*.tsv", "*final_names*.tsv", "*final-names*.tsv", "*.pyc", "*.ilk", "*.obj", "*.exp", "*.lib", "*/__pycache__/*", ".git/*", "*/.git/*", ".claude/*", "*/.claude/*",
             "docs/memories/*", "HANDOFF.md", "AGENTS.md", "CLAUDE.md", "*isla_nicla*", "*.local.json", "*.local.txt", "build/reports/*"]
# DLLs that are part of every Windows 10 and 11. The Universal C Runtime (api-ms-win-crt-*) is; the Visual C++ runtime (vcruntime, msvcp) is not.
SYSTEM_DLLS = {"kernel32.dll", "user32.dll", "gdi32.dll", "advapi32.dll", "shell32.dll", "ole32.dll", "oleaut32.dll", "ws2_32.dll", "bcrypt.dll",
               "bcryptprimitives.dll", "ntdll.dll", "psapi.dll", "windowscodecs.dll", "shlwapi.dll", "version.dll", "winmm.dll", "comctl32.dll",
               "comdlg32.dll", "crypt32.dll", "userenv.dll", "mscoree.dll", "dbghelp.dll", "iphlpapi.dll",
               "d2d1.dll", "dwrite.dll"}                                                       # Direct2D and DirectWrite (the DLL's ui_hd): Windows 7 and later
SYSTEM_PREFIXES = ("api-ms-win-core-", "api-ms-win-crt-", "api-ms-win-security-", "api-ms-win-eventing-")
# The one import that is not part of Windows and is allowed all the same, and only for the kernel DLL: vcruntime140.dll. The kernel is
# loaded by Python and by nothing else, and every CPython for Windows brings that DLL and has it loaded already. Linking the C runtime
# statically instead is ruled out: exp and hypot must be the ucrtbase.dll ones numpy calls, or Rust and Python stop giving the same
# bytes (tools/native/.cargo/config.toml).
HOST_PROVIDES = {"jc3kern-*.dll": ({"vcruntime140.dll"}, "vcruntime140.dll comes with every Python, the only program that loads this DLL")}
ZIP_DATE = (2020, 1, 1, 0, 0, 0)


class Gate:
    """One gate's findings. ok = no finding."""

    def __init__(self, name, about):
        self.name, self.about, self.findings, self.notes = name, about, [], []

    def fail(self, text):
        self.findings.append(text)

    def note(self, text):
        self.notes.append(text)

    @property
    def ok(self):
        return not self.findings


# ---------------------------------------------------------------- 1. stage
def read_manifest(path=None, moves=False):
    """([take patterns], [leave patterns], [keep patterns]): "+", "-" and "!" lines (a "!" takes a file even where a "-" matches).
    moves=True: the "> FROM/ TO/" lines instead, as [(from, to)] (a folder that ships under another path; `shipped`)."""
    lists = {"+": [], "-": [], "!": [], ">": []}
    with open(path or os.path.join(HERE, "manifest.txt"), encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            sign, _, pat = line.partition(" ")
            if sign not in lists or not pat.strip():
                raise ValueError("manifest.txt: cannot read %r" % line)
            lists[sign].append(pat.strip())
    if moves:
        return [tuple(m.split()) for m in lists[">"]]
    return lists["+"], lists["-"], lists["!"]


def shipped(path, moves):
    """The path a file of the tree has in the staged one: the patterns are matched against this."""
    return next((to + path[len(frm):] for frm, to in moves if path.startswith(frm)), path)


def wanted(path, take, leave, keep=()):
    if any(fnmatch.fnmatchcase(path, p) for p in keep):
        return True
    return any(fnmatch.fnmatchcase(path, p) for p in take) and not any(fnmatch.fnmatchcase(path, p) for p in leave)


def git(args, ws=WS, binary=False):
    r = subprocess.run(["git", "-C", ws, "-c", "core.quotepath=off"] + args, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), r.stderr.decode("utf-8", "replace").strip()))
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def stage(out, ref=None, worktree=False, ws=WS, manifest=None):
    """Copies the manifest's files into <out>/stage. Returns the staged relative paths."""
    dest = os.path.join(out, "stage")
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    os.makedirs(dest)
    take, leave, keep = read_manifest(manifest)
    moves = read_manifest(manifest, moves=True)
    staged = []

    def target(rel):
        if rel in staged:
            raise ValueError("two files of the tree would both be %s" % rel)
        staged.append(rel)
        dst = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        return dst
    if worktree:
        names = [n for n in git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], ws).split("\0") if n]
        for n in names:
            src, rel = os.path.join(ws, n), shipped(n, moves)
            if wanted(rel, take, leave, keep) and os.path.isfile(src):
                shutil.copyfile(src, target(rel))
    else:
        with tarfile.open(fileobj=io.BytesIO(git(["archive", "--format=tar", ref], ws, binary=True))) as tar:
            for m in tar:
                rel = shipped(m.name, moves)
                if m.isfile() and wanted(rel, take, leave, keep):
                    with tar.extractfile(m) as src, open(target(rel), "wb") as f:
                        shutil.copyfileobj(src, f)
    return sorted(staged)


# ---------------------------------------------------------------- 2. the built files
def native_build():
    """tools/native/build.py of this workspace, as a module."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("native_build", os.path.join(WS, "tools", "native", "build.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def visual_studio():
    """The Visual Studio folder the DLL is built with: tools/native/build.py's visual_studio() (JC3_VS, else vswhere)."""
    return native_build().visual_studio()


def game_dll_names():
    """The kernels the game loads next to dinput8.dll (tools/native/build.py GAME_DLLS): shipped as mod/<name>, installed into the game folder."""
    return list(native_build().GAME_DLLS.values())


def build_dll(out, version, ref=None, ws=WS, log=print):
    """Builds dinput8.dll from the ref's mod/ folder (the working tree's without a ref) into <out>/build_mod. Returns its path."""
    src = os.path.join(ws, "mod")
    if ref:
        src_root = os.path.join(out, "src")
        if os.path.isdir(src_root):
            shutil.rmtree(src_root)
        with tarfile.open(fileobj=io.BytesIO(git(["archive", "--format=tar", ref, "mod"], ws, binary=True))) as tar:
            tar.extractall(src_root, filter="data")
        src = os.path.join(src_root, "mod")
    vs = visual_studio()
    if not vs:
        raise RuntimeError("no Visual Studio with the C++ tools found (set JC3_VS to its folder): cannot build the DLL (or pass --dll FILE)")
    build = os.path.join(out, "build_mod")
    env = dict(os.environ, JC3_VS=vs)
    log("building dinput8.dll from %s (below normal priority) ..." % src)
    r = subprocess.run([os.path.join(HERE, "build_dll.cmd"), src, build, version if re.fullmatch(r"\d+\.\d+\.\d+", version) else ""],
                       env=env, capture_output=True, text=True, errors="replace")
    with open(os.path.join(out, "build_mod.log"), "w", encoding="utf-8") as f:
        f.write(r.stdout + r.stderr)
    dll = os.path.join(build, "dinput8.dll")
    if r.returncode != 0 or not os.path.isfile(dll):
        raise RuntimeError("the DLL build failed: see %s" % os.path.join(out, "build_mod.log"))
    return dll


def add_built(out, version, dll, kernel_dir, ws=WS, ref=None):
    """The binaries and generated files, at the places the tools read them. Returns {what: staged path or None}."""
    dest = os.path.join(out, "stage")
    added = {}

    def put(src, rel):
        dst = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        return rel

    added["dll"] = put(dll, "mod/dinput8.dll") if dll and os.path.isfile(dll) else None
    added["kernel"] = None
    cur = os.path.join(kernel_dir or "", "current.json")
    if os.path.isfile(cur):
        with open(cur, encoding="utf-8") as f:
            name = json.load(f).get("dll")
        if name and os.path.isfile(os.path.join(kernel_dir, "bin", name)):
            put(cur, "build/native/current.json")
            added["kernel"] = put(os.path.join(kernel_dir, "bin", name), "build/native/bin/" + name)
    # The game's own kernels (3D sculpting), built beside the tools' kernel (build_kernel): <kernel_dir>/target/release/<name>.
    added["game_dlls"] = {}
    for name in game_dll_names():
        src = os.path.join(kernel_dir or "", "target", "release", name)
        added["game_dlls"][name] = put(src, "mod/" + name) if kernel_dir and os.path.isfile(src) else None
    versioninfo.write(os.path.join(dest, "tools", "release", "version.json"), version=version, dll=dll, ws=ws, ref=ref)
    added["version"] = "tools/release/version.json"
    # numpy and Pillow for the private Python environment, installed offline by tools/setup/install.py. They are downloaded once into
    # build/release/wheels (not in git; ask before downloading); without them the setup offers to fetch them from PyPI itself.
    wheels = os.path.join(WS, "build", "release", "wheels")
    added["wheels"] = [put(os.path.join(wheels, f), "wheels/" + f) for f in sorted(os.listdir(wheels)) if f.endswith(".whl")] if os.path.isdir(wheels) else []
    # The licence is a file of the repository (its root): it comes with the ref through the manifest. The notices are release tooling.
    added["LICENSE"] = "LICENSE" if os.path.isfile(os.path.join(dest, "LICENSE")) else None
    src = os.path.join(HERE, "THIRD-PARTY.md")
    added["THIRD-PARTY.md"] = put(src, "THIRD-PARTY.md") if os.path.isfile(src) else None
    return added


def all_files(dest):
    out = []
    for root, _, files in os.walk(dest):
        for f in files:
            out.append(os.path.relpath(os.path.join(root, f), dest).replace("\\", "/"))
    return sorted(out)


def build_kernel(out, ref=None, ws=WS, log=print):
    """Builds the kernel from the ref's tools/native (the working tree's without a ref) in <out>/kernel, a tree of its own: nothing
    of the developer's build/native is read or written, and a session that works on the kernels is not disturbed. Returns the folder
    with current.json and bin/ (<out>/kernel/build/native)."""
    kdir = os.path.join(out, "kernel")
    src = os.path.join(kdir, "tools", "native")
    if os.path.isdir(os.path.join(kdir, "tools")):
        shutil.rmtree(os.path.join(kdir, "tools"))                # the sources are replaced; build/native/target stays for the next run
    if ref:
        with tarfile.open(fileobj=io.BytesIO(git(["archive", "--format=tar", ref, "tools/native"], ws, binary=True))) as tar:
            tar.extractall(kdir, filter="data")
    else:
        names = [n for n in git(["ls-files", "-z", "--cached", "--others", "--exclude-standard", "tools/native"], ws).split("\0") if n]
        for n in names:
            if os.path.isfile(os.path.join(ws, n)):
                dst = os.path.join(kdir, n)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(os.path.join(ws, n), dst)
    log("building the kernel from %s (below normal priority) ..." % (("git %s" % ref) if ref else "the working tree"))
    r = subprocess.run([sys.executable, os.path.join(src, "build.py"), "--jobs", str(max(1, (os.cpu_count() or 2) // 2))],
                       capture_output=True, text=True, errors="replace", creationflags=0x4000)        # BELOW_NORMAL_PRIORITY_CLASS
    with open(os.path.join(out, "build_kernel.log"), "w", encoding="utf-8") as f:
        f.write(r.stdout + r.stderr)
    native = os.path.join(kdir, "build", "native")
    if r.returncode != 0 or not os.path.isfile(os.path.join(native, "current.json")):
        raise RuntimeError("the kernel build failed: see %s" % os.path.join(out, "build_kernel.log"))
    log("  " + (r.stdout.strip().splitlines() or ["built"])[-1])
    # The game's kernels from the same sources, in the same target folder (the shared crates are built once), with the hybrid C runtime.
    r = subprocess.run([sys.executable, os.path.join(src, "build.py"), "--game-dlls", os.path.join(native, "target"), "--jobs",
                        str(max(1, (os.cpu_count() or 2) // 2))], capture_output=True, text=True, errors="replace", creationflags=0x4000)
    with open(os.path.join(out, "build_kernel.log"), "a", encoding="utf-8") as f:
        f.write(r.stdout + r.stderr)
    if r.returncode != 0:
        raise RuntimeError("the game kernels' build failed: see %s" % os.path.join(out, "build_kernel.log"))
    log("  game kernels: %s" % ", ".join(game_dll_names()))
    return native


# ---------------------------------------------------------------- 3. gates
def gate_names(dest):
    g = Gate("names", "no symbol file, agent note or private project by its name")
    for rel in all_files(dest):
        hit = next((p for p in BAD_NAMES if fnmatch.fnmatchcase(rel, p) or fnmatch.fnmatchcase(os.path.basename(rel), p)), None)
        if hit:
            g.fail("%s (matches %s)" % (rel, hit))
    return g


def private_strings(ws=WS, extra_file=None, public_hosts=None):
    """What must not be in any staged byte: this PC's paths and user name, the repository's host, and the lines of deny.local.txt.
    The repository's host stops being private when pins.json names it in "public_hosts": the place releases are downloaded from
    and bugs are reported to (plan D5) has to be linked from the wizard and the editor."""
    public = {h.lower() for h in (versioninfo.pins().get("public_hosts", []) if public_hosts is None else public_hosts)}
    out = set()
    game = os.path.dirname(ws)
    for p in (ws, game, os.path.dirname(os.path.dirname(os.path.dirname(game)))):        # workspace, game folder, the Steam library's root
        if len(p) > 3:
            out.add(p)
            out.add(p.replace("\\", "/"))
    user = os.environ.get("USERNAME", "")
    if len(user) >= 3:
        for sep in ("\\", "/"):
            out.add("Users%s%s" % (sep, user))
    try:
        for line in git(["remote", "-v"], ws).splitlines():
            m = re.search(r"(?:https?://|@)([A-Za-z0-9.-]+\.[A-Za-z]{2,})[:/]", line)
            if m and m.group(1).lower() not in ("github.com", "gitlab.com") and m.group(1).lower() not in public:
                out.add(m.group(1))
    except (RuntimeError, OSError):
        pass
    try:
        with open(extra_file or os.path.join(HERE, "deny.local.txt"), encoding="utf-8") as f:
            out.update(l.strip() for l in f if l.strip() and not l.startswith("#"))
    except OSError:
        pass
    return sorted(out)


_USERS_RX = re.compile(rb"[A-Za-z]:[\\/]+Users[\\/]+(?!Public\b|Default\b|you\b|name\b|user\b|<|%|\$|\{)([A-Za-z0-9._-]{2,40})", re.I)


def gate_leak(dest, strings):
    """Every byte of every staged file, as text and as UTF-16 (strings inside binaries)."""
    g = Gate("leak", "no path of this PC, user name or private host in any staged file")
    needles = []
    for s in strings:
        needles.append((s, s.lower().encode("utf-8")))
        needles.append((s, s.lower().encode("utf-16-le")))
    for rel in all_files(dest):
        with open(os.path.join(dest, rel), "rb") as f:
            data = f.read()
        low = data.lower()
        hits = sorted({s for s, n in needles if n in low})
        for m in _USERS_RX.finditer(data):
            hits.append("a user profile path: " + m.group(0).decode("ascii", "replace"))
        if hits:
            g.fail("%s: %s" % (rel, "; ".join(sorted(set(hits))[:4])))
    return g


def pe_imports(path):
    import pefile
    pe = pefile.PE(path, fast_load=True)
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"], pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
    names = [e.dll.decode("ascii", "replace").lower() for e in getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])]
    names += [e.dll.decode("ascii", "replace").lower() for e in getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", [])]
    pe.close()
    return sorted(set(names))


def gate_dependencies(dest, extra=()):
    g = Gate("dependencies", "every DLL a shipped binary imports is part of Windows 10 and 11 (no redistributable needed)")
    files = [os.path.join(dest, r) for r in all_files(dest) if r.lower().endswith((".dll", ".exe"))] + list(extra)
    try:
        import pefile  # noqa: F401
    except ImportError:
        g.fail("the pefile package is needed to read imports: python -m pip install pefile")
        return g
    for path in files:
        try:
            names = pe_imports(path)
        except Exception as e:  # noqa: BLE001
            g.fail("%s: cannot be read as a program (%s)" % (os.path.basename(path), e))
            continue
        foreign = [n for n in names if n not in SYSTEM_DLLS and not n.startswith(SYSTEM_PREFIXES)]
        why = ""
        for pattern, (allowed, reason) in HOST_PROVIDES.items():
            if fnmatch.fnmatchcase(os.path.basename(path).lower(), pattern) and any(n in allowed for n in foreign):
                foreign = [n for n in foreign if n not in allowed]
                why = "; " + reason
        if foreign:
            g.fail("%s imports %s" % (os.path.basename(path), ", ".join(foreign)))
        else:
            g.note("%s: %d imports, all part of Windows%s" % (os.path.basename(path), len(names), why))
    return g


def gate_game_files(dest, db=None, game=GAME):
    """No staged file is a file of the game: neither one inside a bundle (sha1 in the catalogue) nor one of an archive
    (same size and first bytes in the catalogue, then compared byte for byte with the archive)."""
    g = Gate("game files", "no staged file is a file of the game's archives")
    db = db or os.path.join(WS, "build", "assets.db")
    if not os.path.isfile(db):
        g.fail("the catalogue of the game's files is not there (%s): run tools/editor/setup_vanilla.py first" % db)
        return g
    staged = {}
    for rel in all_files(dest):
        with open(os.path.join(dest, rel), "rb") as f:
            data = f.read()
        if len(data) >= 16:                         # shorter than that proves nothing (an empty file equals an empty file)
            staged[rel] = data
    by_sha = {}
    for rel, data in staged.items():
        by_sha.setdefault(hashlib.sha1(data).hexdigest(), []).append(rel)
    by_size = {}
    for rel, data in staged.items():
        by_size.setdefault(len(data), []).append(rel)
    con = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
    try:
        for (sha,) in con.execute("select distinct sha1 from bentry where sha1 is not null"):
            for rel in by_sha.get(sha, ()):
                g.fail("%s is a file inside one of the game's bundles (sha1 %s)" % (rel, sha[:12]))
        sizes = ",".join(str(s) for s in by_size)
        if sizes:
            for archive, offset, size, magic in con.execute("select archive, offset, size, magic from entry where size in (%s)" % sizes):
                for rel in by_size[size]:
                    data = staged[rel]
                    if magic is not None and data[:len(magic)] != bytes(magic):
                        continue
                    arc = os.path.join(game, archive) if not os.path.isabs(archive) else archive
                    try:
                        with open(arc, "rb") as f:
                            f.seek(offset)
                            same = f.read(size) == data
                    except OSError:
                        continue
                    if same:
                        g.fail("%s is a file of the game (%s at %d)" % (rel, archive, offset))
    finally:
        con.close()
    g.note("%d staged files of 16 bytes or more compared" % len(staged))
    return g


SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def release_notes(path):
    """(flags, text) of a release notes file docs/releases/<version>.md: an optional front matter between two "---" lines of `key: value`
    (true / false / a number / text: what the code cannot know, e.g. rebuild_mods: true), then the notes for players (Markdown)."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    flags = {}
    if lines and lines[0].strip() == "---" and "---" in [l.strip() for l in lines[1:]]:
        end = 1 + [l.strip() for l in lines[1:]].index("---")
        for line in lines[1:end]:
            key, sep, val = line.partition(":")
            if sep and key.strip():
                val = val.strip()
                low = val.lower()
                flags[key.strip()] = True if low == "true" else False if low == "false" else int(val) if val.isdigit() else val
        lines = lines[end + 1:]
    return flags, "\n".join(lines).strip()


def gate_version(dest, version, ref, worktree, ws=WS):
    """A release is made from a tag only: the version is MAJOR.MINOR.PATCH, the ref is the tag v<version> (not a branch that happens to
    point there), and the tag holds the release notes docs/releases/<version>.md with text for players (updater plan UP-0)."""
    g = Gate("version", "a release comes from the tag v<version> and carries its release notes")
    if worktree:
        g.note("development build from the working tree: not checked")
        return g
    if not SEMVER.match(version or ""):
        g.fail("version %r is not MAJOR.MINOR.PATCH" % version)
        return g
    try:
        tag = git(["rev-parse", "--verify", "--quiet", "refs/tags/v%s^{commit}" % version], ws).strip()
        got = git(["rev-parse", "--verify", "--quiet", "%s^{commit}" % ref], ws).strip()
    except RuntimeError:
        tag = got = ""
    if not tag:
        g.fail("there is no tag v%s" % version)
    elif ref != "v" + version and ref != "refs/tags/v" + version:
        g.fail("the ref is %s, not the tag v%s" % (ref, version))
    elif got != tag:
        g.fail("%s is not the commit of the tag v%s" % (ref, version))
    notes = os.path.join(dest, "docs", "releases", version + ".md")
    if not os.path.isfile(notes):
        g.fail("docs/releases/%s.md is not in the tag (release notes for players)" % version)
    else:
        flags, text = release_notes(notes)
        if not text:
            g.fail("docs/releases/%s.md has no text for players" % version)
        else:
            g.note("notes: %d lines%s" % (len(text.splitlines()), ", flags " + ", ".join(sorted(flags)) if flags else ""))
    return g


def stage_digests(out, dest):
    """tools/setup/digests.py run inside the staged tree, with the staged kernel: the release's own code digests. Its hash cache goes to
    <out>/digest_cache and -B keeps bytecode out of the stage, so nothing is written into what is packed."""
    script = os.path.join(dest, "tools", "setup", "digests.py")
    if not os.path.isfile(script):
        return None
    env = dict(os.environ, JC3_CACHE_KEYS_DIR=os.path.join(out, "digest_cache"))
    r = subprocess.run([sys.executable, "-B", "-E", "-P", script], capture_output=True, text=True, errors="replace", cwd=dest, env=env, timeout=600)
    if r.returncode != 0:
        raise RuntimeError("the code digests of the staged tree failed: %s" % r.stderr.strip()[-500:])
    return json.loads(r.stdout)


def gate_kernel(dest):
    """The staged tools must load the staged kernel: tools/re/native.py checks its ABI and compares the kernel's reference locks
    with the Python sources beside it. A kernel that does not fit the tools it ships with would stop every build on the player's PC."""
    g = Gate("kernel", "the staged tools load the staged kernel, and it is in date with their Python sources")
    script = os.path.join(dest, "tools", "re", "native.py")
    if not os.path.isfile(os.path.join(dest, "build", "native", "current.json")):
        g.fail("no kernel in the payload")
        return g
    if not os.path.isfile(script):
        g.fail("tools/re/native.py is not staged")
        return g
    r = subprocess.run([sys.executable, "-B", "-E", "-P", script, "status"], capture_output=True, text=True, errors="replace", cwd=dest, timeout=300)
    lines = dict(l.split(":", 1) for l in r.stdout.splitlines() if ":" in l and not l.startswith(" "))
    if r.returncode != 0:
        g.fail((lines.get("dll") or r.stderr.strip()[-300:] or "native.py status failed").strip())
    elif lines.get("locks", "").strip() != "all in date":
        g.fail("the kernel is older than the Python beside it: %s" % lines.get("locks", "?").strip())
    else:
        g.note("loaded: %s" % lines.get("dll", "").strip())
    return g


def gate_notices(added, licence_entries=(), licence_missing=()):
    g = Gate("notices", "our licence, the list of third-party parts and the licence texts of what is linked in are in the payload")
    if not added.get("LICENSE"):
        g.fail("no LICENSE at the root of this ref")
    if not added.get("THIRD-PARTY.md"):
        g.fail("no tools/release/THIRD-PARTY.md")
    for m in licence_missing:
        g.fail("licence text missing: %s" % m)
    if licence_entries:
        g.note("%d licence texts in licenses/index.json" % len(licence_entries))
    if not added.get("dll"):
        g.fail("no dinput8.dll was given (--dll)")
    for name, rel in (added.get("game_dlls") or {}).items():
        if not rel:
            g.fail("no %s (the game's 3D sculpt kernel: --kernel DIR needs target/release/%s)" % (name, name))
    return g


# ---------------------------------------------------------------- 4. what came from the official PDB (plan P2)
_ADDR = re.compile(rb"0x14[0-9a-fA-F]{7}\b")
_SYM = re.compile(rb"\bC[A-Z][A-Za-z0-9]{2,}::~?[A-Za-z_][A-Za-z0-9_]*")
_SYM_ONLY = re.compile(rb"\b[CS][A-Z][a-z][A-Za-z0-9]{3,}\b")


def pdb_names(dest):
    """Markdown: where names and addresses of the game's code are in the payload, so the developers can be shown exactly what
    would go out. Counts, files, examples; nothing is judged here."""
    rows = []
    total_addr = total_sym = 0
    for rel in all_files(dest):
        with open(os.path.join(dest, rel), "rb") as f:
            data = f.read()
        addrs, syms = _ADDR.findall(data), _SYM.findall(data)
        if rel.lower().endswith(".dll"):
            syms += [s for s in _SYM_ONLY.findall(data) if s not in syms]
        if addrs or syms:
            total_addr += len(addrs)
            total_sym += len(syms)
            ex = sorted({s.decode("ascii", "replace") for s in syms})[:3]
            rows.append((len(addrs) + len(syms), rel, len(addrs), len(set(syms)), ", ".join(ex)))
    rows.sort(reverse=True)
    lines = ["# Names and addresses of the game's code in the payload", "",
             "Made by tools/release/make_release.py (docs/work-plans/installer.md P2, decision D4). The official PDB itself never ships.",
             "This lists what in the payload was read from it or from the exe: code addresses (`0x14xxxxxxx`) and engine names",
             "(`CClass::Method`; in the DLL also bare class names).", "",
             "- files with any: **%d**" % len(rows), "- code addresses: **%d**" % total_addr, "- engine names (occurrences): **%d**" % total_sym, ""]
    for rel, what in (("tools/re/prop_names.txt", "property names (one per line)"), ("tools/editor/schema/vanilla_src/enums.json", "enum tables")):
        p = os.path.join(dest, rel)
        if os.path.isfile(p):
            with open(p, "rb") as f:
                n = f.read().count(b"\n")
            lines.append("- `%s`: %s, %d lines, taken from the PDB (docs/setup.md)" % (rel, what, n))
    lines += ["", "| File | Addresses | Distinct names | Examples |", "| --- | --- | --- | --- |"]
    for _, rel, a, s, ex in rows[:400]:
        lines.append("| `%s` | %d | %d | %s |" % (rel, a, s, ex))
    if len(rows) > 400:
        lines.append("| ... %d more files | | | |" % (len(rows) - 400))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 5. pack
def pack(dest, zip_path):
    """The payload: every staged file, sorted, with one fixed date, so the same stage gives the same bytes."""
    files = all_files(dest)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel in files:
            info = zipfile.ZipInfo(rel, date_time=ZIP_DATE)
            info.compress_type = zipfile.ZIP_STORED if rel.lower().endswith((".png", ".zip", ".gz", ".whl")) else zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with open(os.path.join(dest, rel), "rb") as f:
                z.writestr(info, f.read())
    return len(files), os.path.getsize(zip_path)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


BINARIES =["mod/dinput8.dll", "mod/jc3_*.dll", "build/native/current.json", "build/native/bin/*", "mod/jc3mod.ini", "LICENSE", "THIRD-PARTY.md", "licenses/*"]


def dist(out, version, exe, payload, stage_dir):
    """<out>/dist: what goes on the release page. The setup exe; the same files as a zip for those who install by hand; our binaries
    alone (the hook DLL and the kernel, with the ini template and every licence text); SHA256SUMS.txt over the three."""
    d = os.path.join(out, "dist")
    if os.path.isdir(d):
        shutil.rmtree(d)
    os.makedirs(d)
    names = [os.path.basename(exe), "JC3MapEditor-%s.zip" % version, "JC3MapEditor-%s-binaries.zip" % version]
    shutil.copyfile(exe, os.path.join(d, names[0]))
    shutil.copyfile(payload, os.path.join(d, names[1]))
    with zipfile.ZipFile(os.path.join(d, names[2]), "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel in all_files(stage_dir):
            if any(fnmatch.fnmatchcase(rel, p) for p in BINARIES):
                info = zipfile.ZipInfo(rel, date_time=ZIP_DATE)
                info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
                with open(os.path.join(stage_dir, rel), "rb") as f:
                    z.writestr(info, f.read())
    with open(os.path.join(d, "SHA256SUMS.txt"), "w", encoding="ascii", newline="\n") as f:
        f.writelines("%s  %s\n" % (sha256(os.path.join(d, n)), n) for n in names)
    return d


def run(version, out, ref=None, worktree=False, dll=None, kernel_dir=None, make_exe=True, log=print, repo=WS, assets_db=None):
    """repo = the git repository the release is made from (default this workspace; e.g. the public one that make_public.py makes)."""
    os.makedirs(out, exist_ok=True)
    staged = stage(out, ref=ref, worktree=worktree, ws=repo)
    dest = os.path.join(out, "stage")
    log("staged %d files from %s" % (len(staged), "the working tree" if worktree else ref) + ("" if repo == WS else " of " + repo))
    if not dll:
        dll = build_dll(out, version, ref=None if worktree else ref, ws=repo, log=log)
    if not kernel_dir:
        kernel_dir = build_kernel(out, ref=None if worktree else ref, ws=repo, log=log)
    added = add_built(out, version, dll, kernel_dir, ws=repo, ref=None if worktree else ref)
    digests = stage_digests(out, dest)
    if digests:
        versioninfo.write(os.path.join(dest, added["version"]), version=version, dll=dll, digests=digests, ws=repo,
                          ref=None if worktree else ref)
    native_src = os.path.join(out, "kernel", "tools", "native")
    if not os.path.isfile(os.path.join(native_src, "Cargo.toml")):
        native_src = os.path.join(repo, "tools", "native") if worktree else None     # a kernel given with --kernel: its sources are the tree's
    lic_entries, lic_missing = licenses.collect(dest, native_src)
    gates = [gate_version(dest, version, ref, worktree, repo), gate_names(dest), gate_leak(dest, private_strings()), gate_dependencies(dest),
             gate_game_files(dest, db=assets_db), gate_kernel(dest), gate_notices(added, lic_entries, lic_missing)]
    with open(os.path.join(out, "pdb_names.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(pdb_names(dest))
    count, size = pack(dest, os.path.join(out, "payload.zip"))
    exe = None
    if make_exe:
        sys.path.insert(0, os.path.join(WS, "tools", "setup", "wizard"))
        import build as wizard_build
        exe = wizard_build.build(os.path.join(out, "payload.zip"), os.path.join(out, "JC3MapEditor-Setup-%s.exe" % version))
        gates.append(_exe_gate(exe))
        with open(exe + ".sha256", "w", encoding="ascii", newline="\n") as f:
            f.write("%s  %s\n" % (sha256(exe), os.path.basename(exe)))
    ok = all(g.ok for g in gates)
    rep = ["# Release %s" % version, "",
           "- source: %s" % ("the working tree (a development build: not a release)" if worktree else "git %s" % ref),
           "- payload: %d files, %.1f MB zipped" % (count, size / 1048576.0),
           "- DLL: %s" % (dll if added.get("dll") else "none"),
           "- kernel: %s" % (added.get("kernel") or "none"),
           "- game kernels: %s" % (", ".join("%s %s" % (n, "yes" if r else "MISSING") for n, r in (added.get("game_dlls") or {}).items()) or "none"),
           "- code digests: %s" % ("%d modules, %d game data steps, terrain %s, project schema %s" % (
               len(digests["modules"]), len(digests["setup_vanilla"]), digests["terrain_code"][:12], digests["project_schema"]) if digests else "none"),
           "- setup exe: %s" % ("%s (%.1f MB), sha256 %s" % (os.path.basename(exe), os.path.getsize(exe) / 1048576.0, sha256(exe)) if exe else "not built"),
           "- result: **%s**" % ("every gate passed" if ok else "gates failed: " + ", ".join(g.name for g in gates if not g.ok)), ""]
    for g in gates:
        rep.append("## %s: %s" % (g.name, "passed" if g.ok else "FAILED (%d)" % len(g.findings)))
        rep.append(g.about + ".")
        rep.append("")
        rep += ["- " + x for x in g.findings[:200]] + ["- (note) " + x for x in g.notes]
        rep.append("")
    with open(os.path.join(out, "report.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(rep))
    for g in gates:
        log("gate %-13s %s" % (g.name, "passed" if g.ok else "FAILED: " + "; ".join(g.findings[:3]) + (" ..." if len(g.findings) > 3 else "")))
    log("payload %d files, %.1f MB; report %s" % (count, size / 1048576.0, os.path.join(out, "report.md")))
    if exe:
        log("setup exe %s (%.1f MB)" % (exe, os.path.getsize(exe) / 1048576.0))
        if ok or worktree:
            log("release files in %s" % dist(out, version, exe, os.path.join(out, "payload.zip"), dest))
    return ok, gates


def _exe_gate(exe):
    g = Gate("setup exe", "the setup exe itself needs only what Windows has")
    try:
        names = pe_imports(exe)
        foreign = [n for n in names if n not in SYSTEM_DLLS and not n.startswith(SYSTEM_PREFIXES)]
        if foreign:
            g.fail("%s imports %s" % (os.path.basename(exe), ", ".join(foreign)))
        else:
            g.note("imports: %s" % ", ".join(names))
    except Exception as e:  # noqa: BLE001
        g.fail("cannot be read (%s)" % e)
    return g


def main(argv):
    if not argv or (argv[0].startswith("-") and "--ref" not in argv):
        print(__doc__)
        return 2
    def opt(name, default=None):
        return argv[argv.index(name) + 1] if name in argv else default

    worktree = "--worktree" in argv
    ref = opt("--ref")
    m = re.match(r"^(?:refs/tags/)?v(\d+\.\d+\.\d+)$", ref or "")
    version = argv[0] if not argv[0].startswith("-") else m.group(1) if m else None
    if version is None:
        print("give the version, or --ref v<MAJOR.MINOR.PATCH> to take it from the tag")
        return 2
    if not worktree and not ref:
        print("give --ref <tag> for a release, or --worktree for a development build")
        return 2
    out = os.path.abspath(opt("--out", os.path.join(WS, "build", "release", version)))
    ok, _ = run(version, out, ref=ref, worktree=worktree, dll=opt("--dll"), kernel_dir=opt("--kernel"), make_exe="--no-exe" not in argv,
                repo=os.path.abspath(opt("--repo", WS)), assets_db=opt("--assets-db"))
    if worktree:
        print("development build: gates are reported, not enforced")
        return 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
