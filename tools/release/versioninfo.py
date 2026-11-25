"""tools/release/version.json: what a release is and what it expects of the PC (docs/work-plans/installer.md section 6).

One writer, three readers: the wizard (C#, from its payload), tools/setup/doctor.py and the editor. The expectations are not
written here: they are the doctor's constants, so the wizard and the doctor can never ask for different things.
`pins.json` beside this file holds what has to be looked up outside the repo (Godot's official sha256, a download URL) and where a
release lives: "release_url" (the page the installer is downloaded from), "issues_url" (where bugs are reported) and
"public_hosts" (their host names, which the release's leak gate then stops treating as private). A key that is not pinned is
left out, and the readers then skip that comparison or show no link.
"""
import datetime
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "setup"))
import doctor  # noqa: E402


def sha(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def commit(ws=WS, ref="HEAD"):
    try:
        r = subprocess.run(["git", "-C", ws, "rev-parse", "--short=12", ref + "^{commit}"], capture_output=True, text=True, timeout=20)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def pins():
    try:
        with open(os.path.join(HERE, "pins.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def build(version="dev", dll=None, when=None, digests=None, ws=WS, ref=None):
    """The dict that becomes version.json. `dll` = the dinput8.dll this release ships (its sha1 lets the doctor tell ours from an older build).
    `digests` = tools/setup/digests.py of the staged tree: what an update compares to say beforehand what it remakes (updater plan UP-0).
    `ws` and `ref` = the repository and ref the release is made from (default: this workspace's HEAD; make_public.py's public one)."""
    p = pins()
    d = {
        "version": version,
        "commit": commit(ws, ref or "HEAD"),
        "built": when or datetime.date.today().isoformat(),
        "app_id": doctor.APP_ID,
        "exe_timestamp": doctor.EXE_TIMESTAMP,
        "godot_files": list(doctor.GODOT),
        "min_python": list(doctor.MIN_PYTHON),
        "min_numpy": list(doctor.MIN_NUMPY),
        "launch_options": doctor.LAUNCH_OPTIONS,
    }
    for key in ("godot_sha256", "godot_url", "python_url", "release_url", "issues_url"):
        if p.get(key):
            d[key] = p[key]
    if dll and os.path.isfile(dll):
        d["dll_sha1"] = sha(dll, "sha1")
    if digests:
        d["digests"] = digests
    return d


def write(path, **kw):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(build(**kw), f, indent=1)
        f.write("\n")
    return path


if __name__ == "__main__":
    print(json.dumps(build(), indent=1))
