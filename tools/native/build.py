"""Builds jc3kern.dll and publishes it for tools/re/native.py (docs/work-plans/optimization-plan.md section 4 "Deployment").

    python tools/native/build.py [--force] [--online] [--vcvars] [--jobs N] [--check]
    python tools/native/build.py --game-dlls TARGET_DIR [--online] [--vcvars] [--jobs N]

The second form builds only the two kernels the game loads (jc3_sculpt3d.dll, jc3_patchmesh.dll; GAME_DLLS) into TARGET_DIR/release and
publishes nothing: mod/CMakeLists.txt and the release builder call it.

Runs cargo, copies the result to build/native/bin/jc3kern-<source hash>.dll and updates build/native/current.json. A loaded DLL is never replaced: a new
source hash is a new file, and old files are pruned when Windows lets them go (a loaded one refuses). The tools need this DLL (tools/re/native.py: there
is no Python fallback); a PC without Rust gets build/native from one that has it (tools/editor/pack_pc.py). current.json also holds, per kind of output
(`COMPONENTS`), the hash of the Rust sources it depends on: the cache keys and step stamps carry it (tools/re/srckey.py), so an edit of a kernel reaches
exactly the caches it can change. Exit status 1: cargo failed, or with --check the published DLL is not of these sources.

--online lets cargo download (tools/native/.cargo/config.toml says offline: a new PC needs this once). --vcvars runs cargo through vcvars64.bat, which
happens by itself when a plain run cannot find the MSVC linker or compiler. --jobs sets CARGO_BUILD_JOBS (side by side with other sessions: 4)."""
import ctypes
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
OUT = os.path.join(WS, "build", "native")
BIN = os.path.join(OUT, "bin")
CURRENT = os.path.join(OUT, "current.json")
TARGET = os.path.join(OUT, "target")
sys.path.insert(0, os.path.join(WS, "tools", "re"))


def find_cargo():
    """On PATH, or where rustup puts it: a session inherits the app's PATH from when it started."""
    p = shutil.which("cargo")
    if p:
        return p
    p = os.path.join(os.path.expanduser("~"), ".cargo", "bin", "cargo.exe")
    return p if os.path.isfile(p) else None


SHARED = ("Cargo.toml", "Cargo.lock", "rust-toolchain.toml", ".cargo/config.toml", "crates/core", "crates/kern/Cargo.toml", "crates/kern/src/lib.rs")
# What each kind of output is computed by, beside SHARED: crates and the modules of crates/kern (tools/re/native_<name>.py is its Python side; "core" = native.py's
# own exports: the height sampler, the noise, the chamfer envelope). The coast windows of a patch use the raster crate's square filter.
COMPONENTS = {
    "core": (),
    "patch": ("crates/texel", "crates/surface", "crates/mesher", "crates/buffers", "crates/patch", "crates/raster", "crates/kern/src/patch.rs",
              "crates/kern/src/whole.rs", "crates/kern/src/coastwin.rs", "crates/sculpt3d", "crates/kern/src/solid.rs", "crates/kern/src/vanilla.rs"),
    "nav": ("crates/nav", "crates/kern/src/nav.rs", "crates/sculpt3d", "crates/kern/src/solid.rs"),
    "raster": ("crates/raster", "crates/kern/src/raster.rs"),
    "landmark": ("crates/landmark", "crates/kern/src/landmark.rs"),
}


def _files_of(rel):
    """The source files under a path of tools/native (a file, or a crate's folder without its tests and examples: neither can change the DLL)."""
    path = os.path.join(HERE, *rel.split("/"))
    if os.path.isfile(path):
        return [path]
    files = []
    for root, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if d not in ("tests", "examples", "target")]
        files += [os.path.join(root, n) for n in names if n.endswith((".rs", ".toml", ".lock"))]
    return files


def source_files():
    """Everything that can change the DLL's bytes."""
    return sorted({f for rel in ("Cargo.toml", "Cargo.lock", "rust-toolchain.toml", ".cargo/config.toml", "crates") for f in _files_of(rel)})


def _hash(files, seed=b""):
    """sha256 over the files with normalised line endings (a git checkout writes CRLF here, core.autocrlf)."""
    h = hashlib.sha256(seed)
    for f in sorted(files):
        with open(f, "rb") as fh:
            body = fh.read().replace(b"\r\n", b"\n")
        h.update(os.path.relpath(f, HERE).replace(os.sep, "/").encode() + b"\0" + hashlib.sha256(body).digest())
    return h.hexdigest()


def component_hashes():
    """{component: 16 hex digits} over the sources each one is built from. No compiler version in it: the arithmetic is the sources' (no fast-math, no contraction), so
    two PCs with the same sources have the same keys."""
    return {name: _hash({f for rel in SHARED + extra for f in _files_of(rel)})[:16] for name, extra in COMPONENTS.items()}


def source_hash(rustc):
    """The hash of all sources and the compiler's version; 16 hex digits name the DLL."""
    return _hash(source_files(), rustc.encode())[:16]


def rustc_version(cargo):
    rustc = os.path.join(os.path.dirname(cargo), "rustc.exe")
    r = subprocess.run([rustc if os.path.isfile(rustc) else "rustc", "-vV"], capture_output=True, text=True, cwd=HERE)
    return r.stdout.strip()


def visual_studio():
    """The Visual Studio folder with the C++ tools: JC3_VS if set, else the newest install vswhere knows (tools/build-mod.cmd looks the
    same way). None when there is none."""
    roots = [os.environ["JC3_VS"]] if os.environ.get("JC3_VS") else []
    vswhere = os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Microsoft Visual Studio", "Installer", "vswhere.exe")
    if os.path.isfile(vswhere):
        r = subprocess.run([vswhere, "-latest", "-prerelease", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                            "-property", "installationPath"], capture_output=True, text=True)
        roots += [line.strip() for line in r.stdout.splitlines() if line.strip()]
    for root in roots:
        if os.path.isfile(os.path.join(root, "VC", "Auxiliary", "Build", "vcvars64.bat")):
            return root
    return None


def vcvars():
    """vcvars64.bat of visual_studio(), or None."""
    root = visual_studio()
    return os.path.join(root, "VC", "Auxiliary", "Build", "vcvars64.bat") if root else None


def run_cargo(cargo, args, env, use_vcvars):
    """cargo in tools/native (its .cargo/config.toml is found from the current folder). Returns (exit status, output, whether vcvars was used)."""
    cmd = [cargo] + args
    if not use_vcvars:
        r = subprocess.run(cmd, cwd=HERE, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        out = r.stdout + r.stderr
        if r.returncode == 0 or not any(s in out for s in ("link.exe", "linker `link", "cl.exe", "failed to find tool", "not been able to find")):
            return r.returncode, out, False
        print("a plain cargo did not find the MSVC tools: trying vcvars64.bat", flush=True)
    bat = vcvars()
    if bat is None:
        return 1, "vcvars64.bat not found (Visual Studio with the C++ tools?)", True
    with tempfile.NamedTemporaryFile("w", suffix=".cmd", delete=False) as f:
        f.write('@echo off\r\ncall "%s" >nul || exit /b 1\r\n"%s" %s\r\n' % (bat, cargo, " ".join('"%s"' % a for a in args)))
    try:
        r = subprocess.run(["cmd", "/c", f.name], cwd=HERE, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    finally:
        os.remove(f.name)
    return r.returncode, r.stdout + r.stderr, True


def remap_args():
    """cargo arguments that keep this PC's paths out of the DLL. rustc writes the full path of every source file that can panic into
    the binary: for the crates of the registry that is `C:\\Users\\<name>\\.cargo\\registry\\...`, the Windows user name included (the
    release's leak gate found it, docs/work-plans/installer.md section 0). --remap-path-prefix renames the prefix in those strings
    and changes nothing else. Passed with --config, which adds to build.rustflags of .cargo/config.toml (cargo joins the arrays), so
    no source file changes and no cache key moves. A DLL that is already published keeps its old strings: a new source hash is the
    first clean one, and a release builds its own (tools/release/make_release.py)."""
    home = os.environ.get("CARGO_HOME") or os.path.join(os.path.expanduser("~"), ".cargo")
    flags = ["--remap-path-prefix=%s=cargo" % home, "--remap-path-prefix=%s=jc3" % WS]
    quote = "'''" if any("'" in f for f in flags) else "'"                # TOML literal strings: backslashes stay as they are
    return ["--config", "build.rustflags=[%s]" % ", ".join(quote + f + quote for f in flags)]


# The two kernels the GAME loads next to dinput8.dll (mod/src/features/sculpt3d_tool.cpp, sculpt3d_live.cpp): package -> DLL.
GAME_DLLS = {"jc3-sculpt3d": "jc3_sculpt3d.dll", "jc3-patchmesh": "jc3_patchmesh.dll"}
# Their C runtime is the "hybrid" one: vcruntime linked in (static, +crt-static pulls libcmt and libvcruntime), the Universal CRT from
# Windows (ucrtbase.dll, part of Windows 10 and 11). The game process has no vcruntime140.dll of its own, so a plain cdylib would need
# the Visual C++ redistributable on the player's PC; this way it needs nothing. exp / hypot still come from ucrtbase.dll, the ones the
# jc3kern DLL and numpy use (.cargo/config.toml), so the arithmetic is the same. Only the final link differs: the flags go to the
# cdylib alone (cargo rustc), the dependencies are the same artefacts as for jc3kern.
HYBRID_CRT = ["-C", "target-feature=+crt-static", "-C", "link-arg=/NODEFAULTLIB:libucrt.lib", "-C", "link-arg=/DEFAULTLIB:ucrt.lib"]


def build_game_dlls(target_dir, online=False, use_vcvars=False, jobs=None, log=print):
    """Builds GAME_DLLS with the hybrid C runtime and this PC's paths remapped, into <target_dir>/release. Used by mod/CMakeLists.txt
    (tools/build-mod.cmd) and by the release builder (tools/release/make_release.py). Returns (exit status, [DLL paths])."""
    cargo = find_cargo()
    if cargo is None:
        log("no cargo: the game's kernels (%s) cannot be built" % ", ".join(GAME_DLLS.values()))
        return 1, []
    env = dict(os.environ, CARGO_TARGET_DIR=os.path.abspath(target_dir))
    if jobs:
        env["CARGO_BUILD_JOBS"] = str(jobs)
    out = []
    for pkg, dll in GAME_DLLS.items():                              # one cargo at a time on the shared target folder
        args = ["rustc", "--release", "-q", "-p", pkg, "--lib", "--crate-type", "cdylib"] + remap_args() + \
               (["--config", "net.offline=false"] if online else []) + ["--"] + HYBRID_CRT
        code, text, used = run_cargo(cargo, args, env, use_vcvars)
        use_vcvars = use_vcvars or used
        if code != 0:
            log(text)
            log("cargo failed for %s (exit %d)" % (dll, code))
            return 1, out
        out.append(os.path.join(target_dir, "release", dll))
    return 0, out


def write_current(obj):
    os.makedirs(OUT, exist_ok=True)
    tmp = "%s.%d.tmp" % (CURRENT, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=1)
        f.write("\n")
    os.replace(tmp, CURRENT)


def prune(keep):
    """Remove the other DLLs that nothing has loaded (Windows refuses a loaded one)."""
    n = 0
    for f in glob.glob(os.path.join(BIN, "jc3kern-*.dll")):
        if os.path.basename(f) != keep:
            try:
                os.remove(f)
                n += 1
            except OSError:
                pass
    return n


def read_current():
    try:
        with open(CURRENT, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def main(argv):
    force, online, use_vcvars, check = "--force" in argv, "--online" in argv, "--vcvars" in argv, "--check" in argv
    if "--game-dlls" in argv:
        code, dlls = build_game_dlls(argv[argv.index("--game-dlls") + 1], online, use_vcvars, argv[argv.index("--jobs") + 1] if "--jobs" in argv else None)
        for d in dlls:
            print("%s: built" % d)
        return code
    env = dict(os.environ)
    env.pop("CARGO_TARGET_DIR", None)                           # a session's own target folder is for its cargo test, not for what is published
    env["CARGO_TARGET_DIR"] = TARGET
    if "--jobs" in argv:
        env["CARGO_BUILD_JOBS"] = argv[argv.index("--jobs") + 1]
    cargo = find_cargo()
    if cargo is None:
        print("no cargo: not on PATH, not in %USERPROFILE%\\.cargo\\bin. Install Rust (docs/setup.md \"Rust kernels\"), or copy build/native from a PC that built the kernels.")
        return 1
    rustc = rustc_version(cargo)
    src = source_hash(rustc)
    name = "jc3kern-%s.dll" % src
    path = os.path.join(BIN, name)
    cur = read_current()
    if check:
        ok = cur.get("source_hash") == src and os.path.isfile(path)
        print("%s: %s" % (name, "published" if ok else "NOT published (current: %s)" % cur.get("dll")))
        return 0 if ok else 1
    if os.path.isfile(path) and cur.get("source_hash") == src and cur.get("sources") == component_hashes() and not force:
        print("%s: already published" % name)
        return 0
    args = ["build", "--release", "-p", "jc3kern"] + remap_args() + (["--config", "net.offline=false"] if online else [])
    t0 = time.time()
    code, out, used_vcvars = run_cargo(cargo, args, env, use_vcvars)
    if code != 0:
        print(out)
        print("cargo failed (exit %d); nothing published" % code)
        return 1
    built = os.path.join(TARGET, "release", "jc3kern.dll")
    os.makedirs(BIN, exist_ok=True)
    if not os.path.isfile(path):
        tmp = "%s.%d.tmp" % (path, os.getpid())
        shutil.copyfile(built, tmp)
        os.replace(tmp, path)
    d = ctypes.CDLL(path)                                       # it must load before anyone is told about it
    d.jc3kern_abi.restype = ctypes.c_uint32
    buf = ctypes.create_string_buffer(64)
    d.jc3_zlib_version.argtypes, d.jc3_zlib_version.restype = (ctypes.c_void_p, ctypes.c_size_t), ctypes.c_size_t
    n = d.jc3_zlib_version(buf, 64)
    write_current({"dll": name, "source_hash": src, "abi": d.jc3kern_abi(), "zlib": buf.raw[:n].decode(), "rustc": rustc.splitlines()[0] if rustc else "?",
                   "target_cpu": "x86-64-v3", "vcvars": used_vcvars, "built": time.strftime("%Y-%m-%d %H:%M:%S"), "sources": component_hashes()})
    gone = prune(name)
    print("%s: published in %.0f s%s%s" % (name, time.time() - t0, " (through vcvars64.bat)" if used_vcvars else "", ", %d old DLL(s) pruned" % gone if gone else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
