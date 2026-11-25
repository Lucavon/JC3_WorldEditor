"""Is this PC ready for the map editor? Every check as one row (docs/work-plans/installer.md section 3, IN-2).

  python tools/setup/doctor.py            the rows as text
  python tools/setup/doctor.py --json     {"ok", "counts", "rows": [{id, group, title, state, detail, fix, action}]}
  python tools/setup/doctor.py --quick    without the slower checks (kernel load, Godot hash)

Reads only; changes nothing. One engine for three readers: the installer wizard, the editor's Setup check, and setup_vanilla.py's
preflight. state: "ok", "info" (nothing to do), "warn" (works, but something is off or slower), "bad" (the editor or the game side
will not work). `fix` says what to do in words; `action` names the thing a window can offer a button for
(godot, python, packages, launch_options, ini, dll, game_data, merger).

The game folder is the folder above workspace\\ (the tools find it that way); the checks say so when that is not a Just Cause 3 folder.
A check never raises: a check that cannot run is a "warn" row saying why.
"""
import ctypes
import glob
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import inifile  # noqa: E402

GB = float(1 << 30)
APP_ID = "225540"                    # Just Cause 3 on Steam (tools/game.py APP_ID)
EXE_TIMESTAMP = 1468490780           # the PE link time of the one exe the DLL supports (mod/src/code_patch.h kExeTimestamp; a test compares)
MIN_PYTHON = (3, 13)                 # what every tool has been run on; lower it only after the suites pass there
MIN_NUMPY = (2, 0)                   # tools/re/native.py reads numpy._core
GODOT = ("Godot_v4.7.2-stable_win64.exe", "Godot_v4.7.2-stable_win64_console.exe")      # the names start_editor.cmd starts
LAUNCH_OPTIONS = "--vfs-fs dropzone --vfs-archive patch_win64 --vfs-archive archives_win64 --vfs-fs ."
GAME_DATA_GB = 5                     # what setup_vanilla.py writes (docs/setup.md)
LONG_PATH = 110                      # a game folder longer than this leaves little of MAX_PATH for build files


class Ctx:
    """Where to look. Tests point it at built folders; `steam` False = do not look for Steam at all."""

    def __init__(self, ws=WS, game=None, steam=None, quick=False):
        self.ws = os.path.abspath(ws)
        self.game = os.path.abspath(game) if game else os.path.dirname(self.ws)
        self.steam = steam
        self.quick = quick

    def version(self):
        """tools/release/version.json of an installed release ({} in a developer checkout)."""
        try:
            with open(os.path.join(self.ws, "tools", "release", "version.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def install(self):
        """workspace/install.json, written by the installer ({} without one)."""
        try:
            with open(os.path.join(self.ws, "install.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}


def row(id, group, title, state, detail, fix="", action=""):
    return {"id": id, "group": group, "title": title, "state": state, "detail": detail, "fix": fix, "action": action}


# ---------------------------------------------------------------- small readers
def pe_timestamp(path):
    """TimeDateStamp of a PE file's header, or None when it is not one."""
    try:
        with open(path, "rb") as f:
            head = f.read(0x40)
            if head[:2] != b"MZ":
                return None
            f.seek(struct.unpack_from("<I", head, 0x3C)[0])
            sig = f.read(12)
            return struct.unpack_from("<I", sig, 8)[0] if sig[:4] == b"PE\0\0" else None
    except (OSError, struct.error):
        return None


def sha(path, algo="sha1"):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


_VDF_TOKEN = re.compile(r'"((?:\\.|[^"\\])*)"|([{}])|//[^\n]*')


def vdf_parse(text):
    """Valve's KeyValues text as nested dicts (a key seen twice: the last wins). Strings are unescaped."""
    root = {}
    stack = [root]
    key = None
    for m in _VDF_TOKEN.finditer(text):
        if m.group(2) == "{":
            d = {}
            if key is not None:
                stack[-1][key] = d
            stack.append(d)
            key = None
        elif m.group(2) == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        elif m.group(1) is not None:
            s = re.sub(r"\\(.)", lambda e: {"n": "\n", "t": "\t"}.get(e.group(1), e.group(1)), m.group(1))
            if key is None:
                key = s
            else:
                stack[-1][key] = s
                key = None
    return root


def vdf_get(d, *path):
    """A nested value by key names, ignoring case (Steam writes "apps" and "Apps"); None when a step is missing."""
    for name in path:
        if not isinstance(d, dict):
            return None
        d = next((v for k, v in d.items() if k.lower() == name.lower()), None)
    return d


def steam_root():
    """Steam's folder from the registry, or None."""
    try:
        import winreg
    except ImportError:
        return None
    for hive, key, name in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath")):
        try:
            with winreg.OpenKey(hive, key) as k:
                p = winreg.QueryValueEx(k, name)[0]
            if p and os.path.isdir(p):
                return os.path.normpath(p)
        except OSError:
            pass
    return None


def launch_options(steam):
    """[(user id, options or None, mtime)] of every Steam user on this PC, newest config first. None = that user has no entry for the game."""
    out = []
    for cfg in glob.glob(os.path.join(steam, "userdata", "*", "config", "localconfig.vdf")):
        try:
            with open(cfg, encoding="utf-8", errors="replace") as f:
                d = vdf_parse(f.read())
        except OSError:
            continue
        app = vdf_get(d, "UserLocalConfigStore", "Software", "Valve", "Steam", "apps", APP_ID)
        opts = vdf_get(app, "LaunchOptions") if isinstance(app, dict) else None
        out.append((os.path.basename(os.path.dirname(os.path.dirname(cfg))), opts if app is not None else None, os.path.getmtime(cfg)))
    return sorted(out, key=lambda r: -r[2])


def options_ok(opts):
    """The launch options mount dropzone ahead of the archives: the four mounts, in this order, whatever else is on the line."""
    words = (opts or "").split()
    want = LAUNCH_OPTIONS.split()
    pairs = [(words[i], words[i + 1]) for i in range(len(words) - 1) if words[i] in ("--vfs-fs", "--vfs-archive")]
    return pairs == [(want[i], want[i + 1]) for i in range(0, len(want), 2)]


# ---------------------------------------------------------------- the checks
def check_game(ctx):
    exe = os.path.join(ctx.game, "JustCause3.exe")
    if not os.path.isfile(exe) or not os.path.isdir(os.path.join(ctx.game, "archives_win64")):
        return [row("game.folder", "Game", "Just Cause 3 folder", "bad",
                    "%s is not a Just Cause 3 folder (no JustCause3.exe with archives_win64\\ in it)" % ctx.game,
                    "The workspace folder must sit inside the game's Steam folder: <Just Cause 3>\\workspace", "game")]
    out = [row("game.folder", "Game", "Just Cause 3 folder", "ok", ctx.game)]
    ts = pe_timestamp(exe)
    if ts == EXE_TIMESTAMP:
        out.append(row("game.exe", "Game", "Game version", "ok", "the Steam build the mod supports"))
    else:
        out.append(row("game.exe", "Game", "Game version", "bad",
                       "JustCause3.exe is another build (link time %s, expected %d): the mod's DLL switches itself off on it" % (ts, EXE_TIMESTAMP),
                       "Use the current Steam version of the game (Steam: Properties > Installed Files > Verify)", "game"))
    dlc = os.path.join(ctx.game, "dlc_win64")
    names = sorted(n for n in os.listdir(dlc) if os.path.isdir(os.path.join(dlc, n))) if os.path.isdir(dlc) else []
    out.append(row("game.dlc", "Game", "DLC", "info", "%d DLC folders%s. Projects shared with others need the same set on both PCs"
                   % (len(names), ": " + ", ".join(names) if names else "")))
    if len(ctx.game) > LONG_PATH:
        out.append(row("game.path", "Game", "Path length", "warn", "the game folder's path has %d characters; build files below it can pass Windows' 260" % len(ctx.game),
                       "If builds fail with 'path not found', move the Steam library to a shorter path"))
    return out


def check_workspace(ctx):
    out = []
    kind = "a developer checkout (git)" if os.path.isdir(os.path.join(ctx.ws, ".git")) else "installed" if ctx.install() else "a copy without install.json"
    v = ctx.version()
    out.append(row("workspace.place", "Workspace", "Workspace folder", "ok" if os.path.basename(ctx.ws).lower() == "workspace" else "warn",
                   "%s, %s%s" % (ctx.ws, kind, ", version %s" % v["version"] if v.get("version") else ""),
                   "" if os.path.basename(ctx.ws).lower() == "workspace" else "The folder should be named workspace"))
    gdir = os.path.join(ctx.ws, "godot")
    missing = [n for n in GODOT if not os.path.isfile(os.path.join(gdir, n))]
    if missing:
        out.append(row("workspace.godot", "Workspace", "Godot 4.7.2", "bad", "not in %s: %s" % (gdir, ", ".join(missing)),
                       "Download Godot 4.7.2 (standard, Windows 64-bit) from godotengine.org and put its two exe files there", "godot"))
    else:
        want = v.get("godot_sha256") or {}
        bad = [] if ctx.quick else [n for n in GODOT if want.get(n) and sha(os.path.join(gdir, n), "sha256") != want[n]]
        out.append(row("workspace.godot", "Workspace", "Godot 4.7.2", "warn" if bad else "ok",
                       "%s differ from the official files" % ", ".join(bad) if bad else "both files are in workspace\\godot",
                       "Replace them with the official download" if bad else "", "godot" if bad else ""))
    return out


def check_python(ctx):
    bits = struct.calcsize("P") * 8
    v = sys.version_info
    name = "Python %d.%d.%d, %d-bit" % (v[0], v[1], v[2], bits)
    need = "%d.%d" % MIN_PYTHON
    if bits != 64:
        out = [row("python.version", "Python", "Python", "bad", "%s (%s)" % (name, sys.executable), "Install the 64-bit Python %s or newer" % need, "python")]
    elif v[:2] < MIN_PYTHON:
        out = [row("python.version", "Python", "Python", "bad", "%s (%s): the tools need %s or newer" % (name, sys.executable, need),
                   "Install Python %s or newer from python.org" % need, "python")]
    else:
        out = [row("python.version", "Python", "Python", "ok", "%s (%s)" % (name, sys.executable))]
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    found, bad = [], []
    for mod, pip, low in (("numpy", "numpy", MIN_NUMPY), ("PIL", "pillow", None)):
        try:
            m = __import__(mod)
            ver = getattr(m, "__version__", "?")
            if low and tuple(int(x) for x in re.findall(r"\d+", ver)[:2]) < low:
                bad.append("%s %s is older than %d.%d" % (pip, ver, low[0], low[1]))
            else:
                found.append("%s %s" % (pip, ver))
        except Exception as e:  # noqa: BLE001  (a broken install raises more than ImportError)
            bad.append("%s is missing (%s)" % (pip, type(e).__name__))
    if bad:
        out.append(row("python.packages", "Python", "Python packages", "bad", "; ".join(bad),
                       "%s -m pip install numpy pillow" % os.path.basename(sys.executable), "packages"))
    else:
        out.append(row("python.packages", "Python", "Python packages", "ok", ", ".join(found)))
    return out


def check_kernel(ctx):
    """The Rust kernels are what builds terrain, navmesh and maps: tools/re/native.py has no Python fallback. They need a CPU with
    AVX2 (x86-64-v3). The answer is native.py's own (`status`), so this row and a build can never disagree."""
    if ctx.quick:
        return []
    script = os.path.join(ctx.ws, "tools", "re", "native.py")
    if not os.path.isfile(script):
        return []
    try:
        r = subprocess.run([sys.executable, "-E", "-P", script, "status"], capture_output=True, text=True, errors="replace", timeout=120, cwd=ctx.ws)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [row("kernel", "Workspace", "Build kernels", "warn", "could not be checked (%s)" % e)]
    lines = dict(l.split(":", 1) for l in r.stdout.splitlines() if ":" in l and not l.startswith(" "))
    if lines.get("cpu x86-64-v3", "").strip() == "False":
        return [row("kernel", "Workspace", "Build kernels", "bad", "this PC's processor has no AVX2, which the build tools need: islands cannot be built here",
                    "A processor from about 2015 or later is needed (Intel Haswell, AMD Excavator or Ryzen, and newer)")]
    if r.returncode != 0:
        return [row("kernel", "Workspace", "Build kernels", "bad",
                    "cannot be used, so nothing can be built: %s" % (lines.get("dll", r.stderr.strip()[-200:] or "no answer").strip()),
                    "Run the installer again (Repair) to put the kernel file back", "dll")]
    stale = lines.get("locks", "").strip()
    if stale and stale != "all in date":
        return [row("kernel", "Workspace", "Build kernels", "warn", "the kernel and the tools beside it are of different versions (%s)" % stale,
                    "Run the installer again (Repair)", "dll")]
    return [row("kernel", "Workspace", "Build kernels", "ok", "in use (%s)" % lines.get("dll", "").strip())]


def check_game_side(ctx):
    """What sits in the game folder: the hook DLL, its ini, the merger's folders."""
    out = []
    dll = os.path.join(ctx.game, "dinput8.dll")
    if not os.path.isfile(dll):
        out.append(row("dll", "Game side", "Mod DLL (dinput8.dll)", "bad", "not in the game folder: the game runs unmodded",
                       "Run the installer again (Repair). If the file keeps vanishing, your antivirus removes it: allow it there", "dll"))
    else:
        try:
            with open(dll, "rb") as f:
                data = f.read()
        except OSError as e:
            data = None
            out.append(row("dll", "Game side", "Mod DLL (dinput8.dll)", "warn", "cannot be read (%s)" % e))
        if data is not None:
            digest = hashlib.sha1(data).hexdigest()
            want = ctx.version().get("dll_sha1")
            if b"jc3mod" not in data:
                out.append(row("dll", "Game side", "Mod DLL (dinput8.dll)", "bad", "the dinput8.dll in the game folder belongs to another mod (sha1 %s)" % digest[:8],
                               "Only one mod can use that file name. The installer backs the other one up when you let it replace it", "dll"))
            elif want and digest != want:
                out.append(row("dll", "Game side", "Mod DLL (dinput8.dll)", "info", "ours, but another build than this version's (sha1 %s, this version %s)" % (digest[:8], want[:8]),
                               "Repair puts this version's DLL back", "dll"))
            else:
                out.append(row("dll", "Game side", "Mod DLL (dinput8.dll)", "ok", "installed (sha1 %s)" % digest[:8]))
    # The kernels dinput8.dll loads for 3D sculpting in the game (tools/setup/install.py GAME_FILES).
    kernels = ("jc3_sculpt3d.dll", "jc3_patchmesh.dll")
    missing = [k for k in kernels if not os.path.isfile(os.path.join(ctx.game, k))]
    if missing:
        out.append(row("game_kernels", "Game side", "3D sculpt kernels", "warn", "%s not in the game folder: 3D sculpting in the game says "
                       "KERNEL NOT LOADED (everything else works)" % " and ".join(missing), "Run the installer again (Repair)", "dll"))
    else:
        out.append(row("game_kernels", "Game side", "3D sculpt kernels", "ok", "installed (%s)" % ", ".join(kernels)))
    ini = os.path.join(ctx.game, "jc3mod.ini")
    if not os.path.isfile(ini):
        out.append(row("ini", "Game side", "Game settings (jc3mod.ini)", "bad", "no jc3mod.ini in the game folder", "Run the installer again (Repair)", "ini"))
    else:
        try:
            with open(ini, "rb") as f:
                text = inifile.decode(f.read())[0]
            if inifile.get_int(text, "dropzone", "over_dlc", 0) != 1 or inifile.get_int(text, "dropzone", "enabled", 1) == 0:
                out.append(row("ini", "Game side", "Game settings (jc3mod.ini)", "bad",
                               "[dropzone] over_dlc is off: no project location loads (no water, buildings, props or regions)",
                               "Set over_dlc=1 under [dropzone] (installing a project from the editor does it too)", "ini"))
            else:
                new = _ini_new_keys(ctx, text)
                out.append(row("ini", "Game side", "Game settings (jc3mod.ini)", "info" if new else "ok",
                               "%d settings of this version are not in your file yet (their defaults apply)" % new if new else "in place",
                               "", "ini" if new else ""))
        except (OSError, ValueError) as e:
            out.append(row("ini", "Game side", "Game settings (jc3mod.ini)", "warn", "cannot be read: %s" % e))
    mods = os.path.join(ctx.game, "special-mods")
    if os.path.isdir(os.path.join(mods, "profiles")):
        out.append(row("merger", "Game side", "Mod merger folders", "ok", mods))
    else:
        out.append(row("merger", "Game side", "Mod merger folders", "warn", "special-mods\\ is not set up yet",
                       "It is made the first time a project is installed from the editor", "merger"))
    return out


def _ini_new_keys(ctx, text):
    try:
        import ini_plan
        with open(os.path.join(ctx.ws, "mod", "jc3mod.ini"), "rb") as f:
            template = inifile.decode(f.read())[0]
        return ini_plan.model(template, text)["counts"]["new"]
    except (OSError, ValueError, KeyError):
        return 0


def check_steam(ctx):
    if ctx.steam is False:
        return []
    steam = ctx.steam or steam_root()
    fix = "Steam: right-click Just Cause 3 > Properties > General > Launch Options, and paste:  " + LAUNCH_OPTIONS
    if not steam:
        return [row("steam.launch_options", "Game side", "Steam launch options", "warn", "Steam was not found, so the options cannot be read", fix, "launch_options")]
    users = launch_options(steam)
    if not users:
        return [row("steam.launch_options", "Game side", "Steam launch options", "warn", "no Steam user settings found in %s" % steam, fix, "launch_options")]
    good = [u for u in users if options_ok(u[1])]
    if good:
        return [row("steam.launch_options", "Game side", "Steam launch options", "ok", "set (Steam user %s)" % good[0][0])]
    uid, opts, _ = users[0]
    if opts:
        detail = "set to something else: %s" % opts
    else:
        detail = "not set. Without them the game never reads dropzone\\: no island shows"
    return [row("steam.launch_options", "Game side", "Steam launch options", "bad", detail + " (Steam saves this setting late: if you just changed it, check again after closing Steam's Properties window)",
                fix, "launch_options")]


def check_game_data(ctx):
    """The data setup_vanilla.py makes from the game's files."""
    script = os.path.join(ctx.ws, "tools", "editor")
    if not os.path.isfile(os.path.join(script, "setup_vanilla.py")):
        return []                                        # (a test's stand-in workspace)
    try:
        sys.path.insert(0, script)
        import setup_vanilla as sv
        if os.path.normcase(sv.WS) != os.path.normcase(ctx.ws):
            return []                                    # a test's stand-in workspace: setup_vanilla looks at the real one
        st = sv.load_state()
        todo = sv.check(st, quiet=True)
    except Exception as e:  # noqa: BLE001  (any failure of the import or the check is a row, not a crash)
        return [row("game_data", "Game data", "Data from the game's files", "warn", "could not be checked (%s: %s)" % (type(e).__name__, e))]
    if not todo:
        return [row("game_data", "Game data", "Data from the game's files", "ok", "all %d steps are there and match this game folder" % len(sv.STEPS))]
    mins = sum(s.minutes for s in todo)
    stale = [s.name for s in todo if sv.status(s, st, sv.BY)[0] == "stale"]
    detail = "%d of %d steps to run, about %d min (%s)" % (len(todo), len(sv.STEPS), mins, ", ".join(s.name for s in todo[:6]) + (" ..." if len(todo) > 6 else ""))
    if stale:
        detail += ". %d are out of date: the game was updated or its DLC set changed" % len(stale)
    return [row("game_data", "Game data", "Data from the game's files", "bad", detail,
                "Prepare the game data (the installer's last step, or Setup check in the editor)", "game_data")]


def memory():
    """{"ram_total", "commit_free", "commit_limit"} in bytes, or None (GlobalMemoryStatusEx; tools/re/pools.py when it is there)."""
    try:
        sys.path.insert(0, os.path.join(WS, "tools", "re"))
        import pools
        return pools.memory()
    except Exception:  # noqa: BLE001
        return None


def check_pc(ctx):
    out = []
    try:
        free = shutil.disk_usage(ctx.ws).free / GB
        need = GAME_DATA_GB if any(r["state"] == "bad" for r in check_game_data(ctx)) else 1
        out.append(row("pc.disk", "This PC", "Free disk space", "ok" if free >= need else "warn", "%.0f GB free on the game's drive" % free,
                       "" if free >= need else "The game data needs about %d GB, builds more" % need))
    except OSError as e:
        out.append(row("pc.disk", "This PC", "Free disk space", "warn", "could not be read (%s)" % e))
    m = memory()
    if m:
        commit = m["commit_limit"] / GB
        out.append(row("pc.memory", "This PC", "Memory", "ok" if commit >= 16 else "warn",
                       "%.0f GB RAM, %.0f GB with the page file, %d CPU threads" % (m["ram_total"] / GB, commit, os.cpu_count() or 1),
                       "" if commit >= 16 else "Builds of big islands may run out of memory: let Windows manage the page file"))
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            out.append(row("pc.admin", "This PC", "Administrator", "info", "running as administrator: files made now belong to the administrator account"))
    except (AttributeError, OSError):
        pass
    return out


CHECKS = (check_game, check_python, check_workspace, check_kernel, check_game_side, check_steam, check_game_data, check_pc)


def rows(ctx=None, checks=CHECKS):
    ctx = ctx or Ctx()
    out = []
    for fn in checks:
        try:
            out.extend(fn(ctx))
        except Exception as e:  # noqa: BLE001  (the promise at the top: a check never raises)
            out.append(row(fn.__name__, "Checks", fn.__name__, "warn", "this check failed to run (%s: %s)" % (type(e).__name__, e)))
    return out


def report(ctx=None):
    rs = rows(ctx)
    counts = {s: sum(1 for r in rs if r["state"] == s) for s in ("ok", "info", "warn", "bad")}
    return {"ok": counts["bad"] == 0, "counts": counts, "rows": rs}


CHECK_NAMES = {"game": check_game, "python": check_python, "workspace": check_workspace, "kernel": check_kernel, "game_side": check_game_side,
               "steam": check_steam, "game_data": check_game_data, "pc": check_pc}


def main(argv):
    game = argv[argv.index("--game") + 1] if "--game" in argv else None
    ws = argv[argv.index("--ws") + 1] if "--ws" in argv else WS              # the setup wizard asks from its engine folder about the game's
    ctx = Ctx(ws=ws, game=game, quick="--quick" in argv)
    if "--only" in argv:                                                    # e.g. --only steam: the Steam page asks just that
        names = argv[argv.index("--only") + 1].split(",")
        unknown = [n for n in names if n not in CHECK_NAMES]
        if unknown:
            print("unknown check(s): %s (known: %s)" % (", ".join(unknown), ", ".join(CHECK_NAMES)))
            return 2
        rs = rows(ctx, checks=tuple(CHECK_NAMES[n] for n in names))
        rep = {"ok": not any(r["state"] == "bad" for r in rs), "counts": {s: sum(1 for r in rs if r["state"] == s) for s in ("ok", "info", "warn", "bad")}, "rows": rs}
    else:
        rep = report(ctx)
    if "--json" in argv:
        print(json.dumps(rep, indent=1))
        return 0 if rep["ok"] else 1
    group = None
    mark = {"ok": "ok  ", "info": "    ", "warn": "WARN", "bad": "BAD "}
    for r in rep["rows"]:
        if r["group"] != group:
            group = r["group"]
            print("\n%s" % group)
        print("  %s %-28s %s" % (mark[r["state"]], r["title"], r["detail"]))
        if r["fix"] and r["state"] in ("warn", "bad"):
            print("       %-28s -> %s" % ("", r["fix"]))
    c = rep["counts"]
    print("\n%d ok, %d to fix, %d warnings" % (c["ok"] + c["info"], c["bad"], c["warn"]))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
