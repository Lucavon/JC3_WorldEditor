"""Installs, updates and uninstalls the map editor from a release's payload (docs/work-plans/installer.md step 6, IN-6).

The setup wizard extracts its engine (tools/setup, mod/jc3mod.ini, mod/jc3mod.meta.json, tools/release/version.json) to a
temporary folder and runs this file there with the Python the player chose; the payload zip is a file beside it.

  python install.py plan    --payload ZIP --game GAME                    what an install would do, as JSON (the Install page)
  python install.py install --payload ZIP --game GAME [options]          install, update or repair
      --choices FILE          the game settings the player chose on the overview (tools/setup/ini_plan.py)
      --packages MODE         wheels (from the payload, offline; the default), online (pip from PyPI; only when the player agreed),
                              skip (none: the editor then cannot build, the Done page says so)
      --replace-foreign-dll   another mod's dinput8.dll is moved aside as dinput8.dll.before-jc3mod (otherwise the install stops)
      --setup-exe EXE         the wizard itself: copied to workspace\\setup\\ as the repair and uninstall program
      --start-menu DIR        shortcuts there ("JC3 Map Editor", "JC3 Map Editor setup"); default none
      --desktop DIR           the "JC3 Map Editor" shortcut there too (the desktop folder); default none. The editor's shortcuts start the
                              kept setup program with --start-editor (no console window), else godot/editor/start_editor.cmd
      --register              the entry in Windows' installed apps (HKCU); default off
      --no-godot-import       skip Godot's import pass (tests)
  python install.py uninstall --game GAME [--remove-ini] [--remove-game-data] [--remove-projects] [--keep-packages]
  Every command: --progress adds one line `@@ {json}` per event (step, step_done, warning, done, failed) to the normal output.

What it writes: <game>\\workspace\\ (the payload's files, the private Python environment .venv\\, install.json),
<game>\\dinput8.dll with the game's 3D sculpt kernels beside it (jc3_sculpt3d.dll, jc3_patchmesh.dll), <game>\\jc3mod.ini (merged, a copy jc3mod.ini.before-<version> first), <game>\\special-mods\\ templates
(only files that are not there). Never touched: projects\\ (other than the shipped _examples), build\\ and extracted\\ data,
dropzone\\, the player's own mods, Saves, the game's own files.
An update removes the files the old install listed and the new one lacks, if they are unchanged; a changed one stays and is named.
install.json is written last: an install that stopped part way has the old one (or none), and running the wizard again repairs it.
"""
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import doctor  # noqa: E402
import ini_plan  # noqa: E402

PROGRESS = False
SKIP_PREFIXES = ("wheels/",)                       # in the payload, but not installed as files: the packages for the venv
GAME_FILES = {"mod/dinput8.dll": "dinput8.dll",    # payload path -> its place in the game folder (not in the workspace)
              "mod/jc3_sculpt3d.dll": "jc3_sculpt3d.dll", "mod/jc3_patchmesh.dll": "jc3_patchmesh.dll"}   # the game's 3D sculpt kernels
PACKAGES = ["numpy>=2", "pillow"]                  # what the tools import beyond the standard library (doctor.check_python)
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\JC3MapEditor"
SETUP_NAME = "JC3MapEditor-Setup.exe"
GAME_DATA = ["build", "extracted", os.path.join("ghidra-projects", "out", "hashdict.tsv")]   # made by setup_vanilla.py and builds
NO_WINDOW = 0x08000000                             # CREATE_NO_WINDOW: no console flashes up from a wizard without one


class SetupError(Exception):
    pass


def event(kind, **data):
    if PROGRESS:
        data["event"] = kind
        print("@@ " + json.dumps(data), flush=True)


def say(text):
    print(text, flush=True)


def step(name, title):
    say("== " + title)
    event("step", name=name, title=title)


def warn(text):
    say("WARNING: " + text)
    event("warning", text=text)


def sha1_bytes(data):
    return hashlib.sha1(data).hexdigest()


def sha1_file(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def run(cmd, timeout=900, cwd=None, env=None):
    """(exit code, output). Never raises for a program that cannot start: that is exit code -1 with the reason."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=cwd, env=env,
                           creationflags=NO_WINDOW)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)


# ---------------------------------------------------------------- reading what is there
def paths(game):
    game = os.path.abspath(game)
    ws = os.path.join(game, "workspace")
    return game, ws, os.path.join(ws, "install.json")


def read_install(ws):
    try:
        with open(os.path.join(ws, "install.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def running(names):
    """The program names of `names` that run now (tasklist; no extra package)."""
    code, out = run(["tasklist", "/fo", "csv", "/nh"], timeout=30)
    if code != 0:
        return []
    now = {line.split('","')[0].strip('"').lower() for line in out.splitlines() if line.strip()}
    return [n for n in names if n.lower() in now]


def payload_files(zf):
    """[(zip name, size)] of what goes into the workspace. Refuses a name that would land outside it: our payload has none."""
    out = []
    for i in zf.infolist():
        n = i.filename
        if n.endswith("/") or n.startswith(SKIP_PREFIXES) or n in GAME_FILES:
            continue
        if n.startswith(("/", "\\")) or ":" in n or ".." in n.replace("\\", "/").split("/"):
            raise SetupError("the installer's files are damaged (%s)" % n)
        out.append((n, i.file_size))
    return out


def version_of(zf):
    try:
        return json.loads(zf.read("tools/release/version.json").decode("utf-8"))
    except (KeyError, ValueError):
        return {}


def check_target(game, ws):
    """The things that stop an install before anything is written."""
    if not os.path.isfile(os.path.join(game, "JustCause3.exe")) or not os.path.isdir(os.path.join(game, "archives_win64")):
        raise SetupError("%s is not a Just Cause 3 folder (no JustCause3.exe with archives_win64 beside it)" % game)
    if os.path.isdir(os.path.join(ws, ".git")):
        raise SetupError("%s is a developer checkout (git): the installer never writes into one" % ws)
    if not can_write(game):
        raise SetupError("your account cannot write into %s" % game)


def can_write(folder):
    try:
        fd, p = tempfile.mkstemp(prefix="jc3setup-", suffix=".tmp", dir=folder)
        os.close(fd)
        os.remove(p)
        return True
    except OSError:
        return False


def dll_state(game):
    """("none" | "ours" | "foreign", sha1 or None)."""
    p = os.path.join(game, "dinput8.dll")
    if not os.path.isfile(p):
        return "none", None
    with open(p, "rb") as f:
        data = f.read()
    return ("ours" if b"jc3mod" in data else "foreign"), sha1_bytes(data)


# ---------------------------------------------------------------- plan
def plan(payload, game):
    game, ws, _ = paths(game)
    old = read_install(ws)
    old_files = old.get("files") or {}
    with zipfile.ZipFile(payload) as zf:
        files = payload_files(zf)
        ver = version_of(zf)
        wheels = sum(1 for n in zf.namelist() if n.startswith("wheels/") and n.endswith(".whl"))
        template = zf.read("mod/jc3mod.ini").decode("utf-8")
    new = {n for n, _ in files}
    kind = "update" if old else ("fresh" if not os.path.isdir(ws) or not os.listdir(ws) else "other")
    if os.path.isdir(os.path.join(ws, ".git")):
        kind = "git"
    if old and old.get("version") == ver.get("version"):
        kind = "repair"
    ini = os.path.join(game, "jc3mod.ini")
    ini_model = ini_plan.model(template, ini_plan.read_text(ini)[0] if os.path.isfile(ini) else None)
    state, _ = dll_state(game)
    size = sum(s for _, s in files)
    try:
        free = shutil.disk_usage(game).free
    except OSError:
        free = None
    return {"kind": kind, "game": game, "workspace": ws, "version": ver.get("version"), "old_version": old.get("version"),
            "files": len(files), "bytes": size, "new_files": len(new - set(old_files)), "removed_files": len(set(old_files) - new),
            "dll": state, "ini": ini_model["mode"], "ini_counts": ini_model["counts"], "wheels": wheels, "free_bytes": free,
            "running": running(["JustCause3.exe"] + list(doctor.GODOT)), "venv": os.path.isfile(venv_python(ws))}


# ---------------------------------------------------------------- the steps
def install_files(zf, ws, old_files):
    """Stages every payload file, then moves each into place. Returns ({rel: sha1}, [removed], [kept because changed])."""
    staging = os.path.join(ws, ".setup-staging")
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    new = {}
    files = payload_files(zf)
    for n, _ in files:
        dst = os.path.join(staging, n.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        data = zf.read(n)
        with open(dst, "wb") as f:
            f.write(data)
        new[n] = sha1_bytes(data)
    for i, (n, _) in enumerate(files):
        src, dst = os.path.join(staging, n.replace("/", os.sep)), os.path.join(ws, n.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.replace(src, dst)
        except PermissionError:
            raise SetupError("%s is in use: close the editor and every tool of it, then run the setup again" % n) from None
        if (i + 1) % 200 == 0 or i + 1 == len(files):           # the last one too: the count ends at the total
            event("files", done=i + 1, total=len(files))
    shutil.rmtree(staging, ignore_errors=True)
    removed, kept = remove_listed(ws, {r: h for r, h in old_files.items() if r not in new})
    return new, removed, kept


def remove_listed(ws, listed):
    """Deletes the listed files that are unchanged ({rel: sha1 when installed}). Returns (removed, kept): kept are "rel (why)", a file
    changed since the install or one in use. Empty folders go too."""
    removed, kept = [], []
    for rel, h in sorted(listed.items()):
        p = os.path.join(ws, rel.replace("/", os.sep))
        if not os.path.isfile(p):
            continue
        if sha1_file(p) != h:
            kept.append(rel + " (changed after the install)")
            continue
        try:
            os.remove(p)
            removed.append(rel)
        except OSError:
            kept.append(rel + " (in use)")
            continue
        d = os.path.dirname(p)
        while os.path.normcase(d) != os.path.normcase(ws) and os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
            d = os.path.dirname(d)
    return removed, kept


def install_dll(zf, game, replace_foreign):
    data = zf.read("mod/dinput8.dll")
    dst = os.path.join(game, "dinput8.dll")
    backup = None
    state, _ = dll_state(game)
    if state == "foreign":
        if not replace_foreign:
            raise SetupError("the game folder has another mod's dinput8.dll; only one mod can use that name (run the setup again and let it "
                             "move the other one aside)")
        backup = dst + ".before-jc3mod"
        if os.path.exists(backup):
            os.remove(dst)                              # the first one of those stays the backup
        else:
            os.replace(dst, backup)
    tmp = dst + ".new"
    with open(tmp, "wb") as f:
        f.write(data)
    try:
        os.replace(tmp, dst)
    except PermissionError:
        os.remove(tmp)
        raise SetupError("dinput8.dll is in use: quit Just Cause 3, then run the setup again") from None
    return sha1_bytes(data), backup


def install_game_kernels(zf, game):
    """The other GAME_FILES (the DLLs dinput8.dll loads at run time: 3D sculpting) into the game folder. Returns {file name: sha1}.
    A payload without one (an older release) installs the rest."""
    names = set(zf.namelist())
    done = {}
    for rel, name in GAME_FILES.items():
        if name == "dinput8.dll" or rel not in names:
            continue
        data = zf.read(rel)
        dst = os.path.join(game, name)
        with open(dst + ".new", "wb") as f:
            f.write(data)
        try:
            os.replace(dst + ".new", dst)
        except PermissionError:
            os.remove(dst + ".new")
            raise SetupError("%s is in use: quit Just Cause 3, then run the setup again" % name) from None
        done[name] = sha1_bytes(data)
    return done


def venv_python(ws):
    return os.path.join(ws, ".venv", "Scripts", "python.exe")


def ensure_venv(ws):
    """The private Python environment, made from the Python this runs on. An existing one is kept when it runs and has the same
    major.minor version (a new Python makes a new one). Returns its python.exe."""
    py = venv_python(ws)
    want = "%d.%d" % sys.version_info[:2]
    if os.path.isfile(py):
        code, out = run([py, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], timeout=60)
        if code == 0 and out.strip() == want:
            return py
        shutil.rmtree(os.path.join(ws, ".venv"), ignore_errors=True)
    code, out = run([sys.executable, "-m", "venv", os.path.join(ws, ".venv")], timeout=600)
    if code != 0 or not os.path.isfile(py):
        raise SetupError("the private Python environment could not be made (%s)" % out.strip()[-300:])
    return py


def packages_ok(py):
    code, out = run([py, "-I", "-c", "import numpy, PIL; print(numpy.__version__, PIL.__version__)"], timeout=120)
    return out.strip() if code == 0 else None


def install_packages(py, mode, wheels):
    """numpy and Pillow into the private environment. Returns what is there afterwards ("" = nothing)."""
    have = packages_ok(py)
    if have or mode == "skip":
        return have or ""
    args = [py, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--quiet"]
    if mode == "wheels":
        if not wheels:
            raise SetupError("numpy and Pillow are not in this installer: allow the download from PyPI, or install them later")
        args += ["--no-index", "--find-links", wheels]
    code, out = run(args + PACKAGES, timeout=1800)
    if code != 0:
        raise SetupError("numpy and Pillow could not be installed: %s" % out.strip()[-400:])
    return packages_ok(py) or ""


def merger_init(py, ws, game):
    code, out = run([py, os.path.join(ws, "tools", "modmerge.py"), "--root", game, "init"], timeout=120)
    if code != 0:
        warn("the mod merger's folder could not be set up (%s); installing a project from the editor does it later" % out.strip()[-200:])
        return False
    return True


def godot_import(ws):
    console = os.path.join(ws, "godot", doctor.GODOT[1])
    if not os.path.isfile(console):
        return "no Godot"
    logs = os.path.join(ws, "build", "logs")
    os.makedirs(logs, exist_ok=True)
    code, out = run([console, "--headless", "--path", os.path.join(ws, "godot", "editor"), "--log-file",
                     os.path.join(logs, "import__godot.log"), "--import"], timeout=900)
    if code != 0:
        warn("Godot's first import did not finish (exit %s); the editor does it when it starts" % code)
        return "failed"
    return "done"


def make_shortcut(lnk, target, args="", workdir="", icon="", minimized=False):
    """A Windows shortcut, through the shell's own COM object (PowerShell; the values travel in environment variables, never in the
    command text, so no path needs quoting)."""
    env = dict(os.environ, JC3_LNK=lnk, JC3_TARGET=target, JC3_ARGS=args, JC3_WD=workdir, JC3_ICON=icon, JC3_WS="7" if minimized else "1")
    ps = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:JC3_LNK); $s.TargetPath = $env:JC3_TARGET; "
          "$s.Arguments = $env:JC3_ARGS; $s.WorkingDirectory = $env:JC3_WD; $s.WindowStyle = [int]$env:JC3_WS; "
          "if ($env:JC3_ICON) { $s.IconLocation = $env:JC3_ICON }; $s.Save()")
    code, out = run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps], timeout=60, env=env)
    if code != 0 or not os.path.isfile(lnk):
        raise SetupError("the shortcut %s could not be made (%s)" % (lnk, out.strip()[-200:]))


START_MENU_FOLDER = "JC3 Map Editor"   # the installer's own Start menu folder (the only shortcut folder the uninstall may remove)


def editor_shortcut(lnk, ws, setup_exe):
    """The "JC3 Map Editor" shortcut: the kept setup program's `--start-editor` (no console window: it runs godot/editor/start_editor.cmd hidden and
    says in a window what is missing, if anything), else the cmd itself (minimized: a console shows in the taskbar while Godot imports)."""
    editor = os.path.join(ws, "godot", "editor", "start_editor.cmd")
    icon = os.path.join(ws, "godot", "editor", "icon.ico")  # the editor's own icon (tools/release/make_icon.py); Godot's when a payload lacks it
    icon = (icon if os.path.isfile(icon) else os.path.join(ws, "godot", doctor.GODOT[0])) + ",0"
    if setup_exe and os.path.isfile(setup_exe):
        make_shortcut(lnk, setup_exe, "--start-editor", os.path.dirname(editor), icon)
    else:
        make_shortcut(lnk, os.environ.get("ComSpec", r"C:\Windows\System32\cmd.exe"), '/c "%s"' % editor, os.path.dirname(editor), icon, minimized=True)


def shortcuts(folder, ws, setup_exe, desktop=None):
    """Start menu shortcuts in `folder` (the editor, the setup for repair / uninstall; None = none) and the editor's on the desktop (`desktop` = that
    folder, None = none). Returns every shortcut made (install.json "start_menu": the uninstall removes them)."""
    made = []
    if folder:
        os.makedirs(folder, exist_ok=True)
        lnk = os.path.join(folder, "JC3 Map Editor.lnk")
        editor_shortcut(lnk, ws, setup_exe)
        made.append(lnk)
        if setup_exe and os.path.isfile(setup_exe):
            lnk = os.path.join(folder, "JC3 Map Editor setup.lnk")
            make_shortcut(lnk, setup_exe, "", os.path.dirname(setup_exe), setup_exe + ",0")
            made.append(lnk)
    if desktop and os.path.isdir(desktop):
        lnk = os.path.join(desktop, "JC3 Map Editor.lnk")
        editor_shortcut(lnk, ws, setup_exe)
        made.append(lnk)
    return made


def uninstall_values(ws, game, setup_exe, version, size_kb):
    """The values of the entry in Windows' installed apps (Settings > Apps): its own name for the program, the version, and the
    command that removes it (the setup exe in the workspace)."""
    quoted = '"%s"' % setup_exe
    return {"DisplayName": "JC3 Map Editor", "DisplayVersion": version or "", "Publisher": "JC3 Map Editor contributors",
            "InstallLocation": ws, "DisplayIcon": setup_exe, "UninstallString": '%s --uninstall --game "%s"' % (quoted, game),
            "ModifyPath": '%s --game "%s"' % (quoted, game), "NoRepair": 1, "EstimatedSize": int(size_kb),
            "Comments": "Unofficial fan tool for Just Cause 3; not affiliated with Avalanche Studios or Square Enix."}


def register(values, key=UNINSTALL_KEY):
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
        for name, v in values.items():
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD if isinstance(v, int) else winreg.REG_SZ, v)


def unregister(key=UNINSTALL_KEY):
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        return True
    except OSError:
        return False


def write_json(path, d):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(d, f, indent=1)
        f.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- install
def install(payload, game, choices=None, packages="wheels", replace_foreign=False, setup_exe=None, start_menu=None, desktop=None, do_register=False,
            godot=True, is_running=running, venv=True):
    game, ws, record = paths(game)
    step("check", "Checking the game folder")
    check_target(game, ws)
    busy = is_running(["JustCause3.exe"] + list(doctor.GODOT))
    if busy:
        raise SetupError("%s is running: close it, then run the setup again" % " and ".join(busy))
    old = read_install(ws)
    os.makedirs(ws, exist_ok=True)
    with zipfile.ZipFile(payload) as zf:
        ver = version_of(zf)
        version = ver.get("version") or "dev"

        step("files", "Copying the editor's files")
        files, removed, kept = install_files(zf, ws, old.get("files") or {})
        say("  %d files, %d old ones removed" % (len(files), len(removed)))
        for rel in kept:
            warn("an old file stays: %s" % rel)

        step("dll", "Installing the game's mod DLL (dinput8.dll)")
        dll_sha1, dll_backup = install_dll(zf, game, replace_foreign)
        if dll_backup:
            say("  the other mod's DLL is now %s" % dll_backup)
        game_kernels = install_game_kernels(zf, game)
        if game_kernels:
            say("  and %s" % ", ".join(sorted(game_kernels)))

        step("ini", "Writing the game settings (jc3mod.ini)")
        ini = ini_plan.install(os.path.join(game, "jc3mod.ini"), os.path.join(ws, "mod", "jc3mod.ini"), choices, tag=version)

        step("python", "Making the private Python environment")
        py = ensure_venv(ws) if venv else sys.executable           # (venv=False: tests that do not need one)
        wheels_dir = None
        whl = [n for n in zf.namelist() if n.startswith("wheels/") and n.endswith(".whl")]
        tmp = tempfile.mkdtemp(prefix="jc3setup-wheels-")
        try:
            if whl:
                for n in whl:
                    zf.extract(n, tmp)
                wheels_dir = os.path.join(tmp, "wheels")
            step("packages", "Installing numpy and Pillow")
            have = install_packages(py, packages, wheels_dir)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if not have:
            warn("numpy and Pillow are not installed: the editor cannot build until they are")

    step("merger", "Setting up the mod merger's folder")
    merger = merger_init(py if have else sys.executable, ws, game)

    imported = "skipped"
    if godot:
        step("godot", "Preparing the editor for its first start")
        imported = godot_import(ws)

    exe = None
    if setup_exe and os.path.isfile(setup_exe):
        step("setup", "Keeping the setup program for repair and uninstall")
        exe = os.path.join(ws, "setup", SETUP_NAME)
        if os.path.normcase(os.path.abspath(setup_exe)) != os.path.normcase(exe):
            os.makedirs(os.path.dirname(exe), exist_ok=True)
            shutil.copyfile(setup_exe, exe + ".new")
            os.replace(exe + ".new", exe)

    links = []
    if start_menu or desktop:
        step("shortcuts", "Shortcuts")
        try:
            links = shortcuts(start_menu, ws, exe, desktop)
        except SetupError as e:
            warn(str(e))

    registered = False
    if do_register and exe:
        step("register", "Adding the editor to Windows' installed apps")
        size_kb = sum(os.path.getsize(os.path.join(ws, r.replace("/", os.sep))) for r in files) // 1024
        register(uninstall_values(ws, game, exe, version, size_kb))
        registered = True

    step("record", "Writing install.json")
    d = {"version": version, "commit": ver.get("commit", ""), "installed": datetime.datetime.now().isoformat(timespec="seconds"),
         "game": game, "python": py if have else sys.executable, "base_python": sys.executable, "venv": py, "packages": have,
         "dll": {"sha1": dll_sha1, "backup": dll_backup}, "game_kernels": game_kernels, "ini": ini, "merger": merger, "godot_import": imported,
         "setup_exe": exe, "start_menu": links, "registered": registered, "files": files}
    write_json(record, d)
    event("done", version=version, files=len(files), removed=len(removed), kept=kept, packages=have, python=d["python"])
    say("installed %s into %s" % (version, ws))
    return d


# ---------------------------------------------------------------- uninstall
def uninstall(game, remove_ini=False, remove_game_data=False, remove_projects=False, keep_packages=False, is_running=running):
    game, ws, record = paths(game)
    d = read_install(ws)
    if not d:
        raise SetupError("no install.json in %s: there is no install of this setup to remove" % ws)
    busy = is_running(["JustCause3.exe"] + list(doctor.GODOT))
    if busy:
        raise SetupError("%s is running: close it first" % " and ".join(busy))
    out = {"removed": 0, "kept": [], "dll": None, "ini": "kept"}

    step("files", "Removing the editor's files")
    removed, kept = remove_listed(ws, d.get("files") or {})
    out["removed"], out["kept"] = len(removed), kept
    for rel in kept:
        warn("a file stays: %s" % rel)
    for name in doctor.GODOT:
        p = os.path.join(ws, "godot", name)
        if os.path.isfile(p):
            os.remove(p)
    for sub in ([] if keep_packages else [".venv"]) + [os.path.join("godot", "editor", ".godot")]:
        shutil.rmtree(os.path.join(ws, sub), ignore_errors=True)

    step("dll", "Removing the game's mod DLL")
    dll = os.path.join(game, "dinput8.dll")
    state, h = dll_state(game)
    if state == "ours":
        try:
            os.remove(dll)
            out["dll"] = "removed"
        except OSError:
            raise SetupError("dinput8.dll is in use: quit Just Cause 3, then run the uninstall again") from None
    for name in d.get("game_kernels") or {}:                       # our own names: nothing else ships them
        p = os.path.join(game, name)
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                raise SetupError("%s is in use: quit Just Cause 3, then run the uninstall again" % name) from None
    backup = (d.get("dll") or {}).get("backup")
    if backup and os.path.isfile(backup) and not os.path.exists(dll):
        os.replace(backup, dll)
        out["dll"] = "the other mod's DLL is back"

    ini = os.path.join(game, "jc3mod.ini")
    if remove_ini and os.path.isfile(ini):
        os.remove(ini)
        out["ini"] = "removed"

    if remove_game_data:
        step("data", "Removing the game data")
        for rel in GAME_DATA:
            p = os.path.join(ws, rel)
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            elif os.path.isfile(p):
                os.remove(p)
    if remove_projects:
        step("projects", "Removing your projects")
        shutil.rmtree(os.path.join(ws, "projects"), ignore_errors=True)

    step("shortcuts", "Removing shortcuts and the installed-apps entry")
    for lnk in d.get("start_menu") or []:
        try:
            os.remove(lnk)
        except OSError:
            pass
        folder = os.path.dirname(lnk)
        if os.path.basename(folder) == START_MENU_FOLDER and os.path.isdir(folder) and not os.listdir(folder):  # never the desktop
            os.rmdir(folder)
    if d.get("registered"):
        unregister()

    os.remove(record)
    setup_dir = os.path.join(ws, "setup")                   # the running uninstaller is a copy elsewhere (the wizard sees to that)
    shutil.rmtree(setup_dir, ignore_errors=True)
    for root, dirs, files in os.walk(ws, topdown=False):    # empty folders left behind
        if not os.listdir(root) and os.path.normcase(root) != os.path.normcase(ws):
            os.rmdir(root)
    if os.path.isdir(ws) and not os.listdir(ws):
        os.rmdir(ws)
    out["workspace_left"] = os.path.isdir(ws)
    event("done", **out)
    say("uninstalled; %s" % ("the workspace folder is gone" if not out["workspace_left"] else "kept in the workspace: your projects and data"))
    return out


# ---------------------------------------------------------------- command line
def _opt(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


def main(argv):
    global PROGRESS
    PROGRESS = "--progress" in argv
    if not argv or argv[0] not in ("plan", "install", "uninstall"):
        print(__doc__)
        return 2
    cmd, game = argv[0], _opt(argv, "--game")
    if not game:
        print("--game is needed")
        return 2
    try:
        if cmd == "plan":
            print(json.dumps(plan(_opt(argv, "--payload"), game), indent=1))
            return 0
        if cmd == "install":
            choices = None
            if _opt(argv, "--choices"):
                with open(_opt(argv, "--choices"), encoding="utf-8") as f:
                    choices = json.load(f)
            install(_opt(argv, "--payload"), game, choices=choices, packages=_opt(argv, "--packages", "wheels"),
                    replace_foreign="--replace-foreign-dll" in argv, setup_exe=_opt(argv, "--setup-exe"), start_menu=_opt(argv, "--start-menu"),
                    desktop=_opt(argv, "--desktop"),
                    do_register="--register" in argv, godot="--no-godot-import" not in argv)
            return 0
        uninstall(game, remove_ini="--remove-ini" in argv, remove_game_data="--remove-game-data" in argv,
                  remove_projects="--remove-projects" in argv, keep_packages="--keep-packages" in argv)
        return 0
    except SetupError as e:
        say("SETUP FAILED: %s" % e)
        event("failed", error=str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
