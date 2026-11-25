"""Run every Godot editor test suite (godot/editor/tests/run_*tests.gd) headless, one after another, and print a table.

    python tools/editor/run_godot_tests.py                  # import once, run all suites
    python tools/editor/run_godot_tests.py --only a2,e4     # suites by short name (run_<name>_tests.gd; run_tests.gd is "tests")
    python tools/editor/run_godot_tests.py --skip u1        # all but these
    python tools/editor/run_godot_tests.py --no-import      # skip the --import pass
    python tools/editor/run_godot_tests.py --list           # only list the suites
    python tools/editor/run_godot_tests.py --json out.json  # machine readable result as well

Each suite's full output goes to build/godot_tests/<name>.log. A suite passes when ALL of these hold:
  - its process exits 0 and its last "N checks, M failed" line says M = 0;
  - its log has no engine error: `SCRIPT ERROR`, `Parse Error`, `Failed to load script` (a suite that crashed partway still prints
    "0 failed" for the checks it reached, so the summary line alone proves nothing);
  - it ran at least as many checks as its baseline (build/godot_tests/baseline.json: the most checks a suite ever passed with; it is
    raised automatically when a suite passes with more). A suite that stops early shows fewer checks. `--accept` lowers the baseline
    to what a passing run reports (use it when checks were removed on purpose).
Every suite runs with JC3_LINK_FILE / JC3_INI_FILE pointing at files that do not exist, so none can attach to a game or edit jc3mod.ini;
a suite that tries to run game.py / game_link.py / build.py install fails (TL-BLOCKED).
A suite that provokes engine errors on purpose prints `EXPECTED-ENGINE-ERRORS: N` first (up to N error lines are then fine).
Exit code 0 = every selected suite passed.

Two sessions must not run `--import` at the same time (the global class cache): pass --no-import when another run is in
progress. Suites write only below build/ (never the game, ..\\jc3mod.ini or ..\\dropzone); see docs/editor-architecture.md §12.10.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from godot_log import log_args  # every run writes its own engine log (F5: the user's editor log must survive a test run)

WORKSPACE = Path(__file__).resolve().parents[2]
EDITOR = WORKSPACE / "godot" / "editor"
TESTS = EDITOR / "tests"
LOGS = WORKSPACE / "build" / "godot_tests"
ENGINE_LOGS = LOGS / "engine"  # `--log-file` of every suite: nothing here ever touches the editor's own user-data logs folder (godot_log.py)
BASELINE = LOGS / "baseline.json"
BLOCKED_MARK = "TL-BLOCKED real game job"  # printed by BuildRunner when a headless run tried to start game.py / install (ui/build_runner.gd)
NO_GAME_FILES = {"JC3_LINK_FILE": str(WORKSPACE / "build" / "godot_tests" / "no_game_link.json"),
                 "JC3_INI_FILE": str(WORKSPACE / "build" / "godot_tests" / "no_game.ini")}  # nonexistent on purpose: a suite must never reach a real game
ENGINE_ERRORS = ("SCRIPT ERROR", "Parse Error", "Failed to load script")
ENGINE_ERROR_GRACE_S = 10.0
CRASH_EXIT_CODES = (3221225477, -1073741819, 139, -11)  # access violation / segfault
SUMMARY = re.compile(r"(\d+) checks?, (\d+) failed(?:, (\d+) skipped)?")


def godot_exe() -> Path:
    for name in ("Godot_v4.7.2-stable_win64_console.exe", "Godot_v4.7.2-stable_win64.exe"):
        p = WORKSPACE / "godot" / name
        if p.exists():
            if "console" in name:  # S3D-E 2026-11-16: the console launcher answered "CreateProcess failed, error 193" for hours while the real exe ran fine (stdout redirects work): use the real one then
                try:
                    probe = subprocess.run([str(p), "--version"], capture_output=True, text=True, timeout=60)
                    if probe.returncode != 0 or "CreateProcess failed" in probe.stdout + probe.stderr:
                        continue
                except (OSError, subprocess.SubprocessError):
                    continue
            return p
    raise SystemExit("no Godot executable in workspace/godot/")


def suites() -> dict[str, Path]:
    """short name -> script. run_tests.gd is the suite called "tests"."""
    out: dict[str, Path] = {}
    for p in sorted(TESTS.glob("run_*tests.gd")):
        name = p.stem[len("run_"):]
        name = name[: -len("_tests")] if name.endswith("_tests") else name
        out[name or "tests"] = p
    return out


def run_import(exe: Path) -> bool:
    r = subprocess.run([str(exe), "--headless", "--path", str(EDITOR), "--import"] + log_args("_import", ENGINE_LOGS), capture_output=True, text=True, errors="replace")
    LOGS.mkdir(parents=True, exist_ok=True)
    (LOGS / "_import.log").write_text(r.stdout + r.stderr, encoding="utf-8")
    return r.returncode == 0


def kill_tree(proc: subprocess.Popen) -> None:
    """The console Godot exe starts the real one as a child: kill the whole tree (by PID, never by image name)."""
    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)


def run_suite(exe: Path, name: str, script: Path, timeout: int) -> dict:
    """run_once, and once more when the engine died at startup (a crash code, no summary line, no script error): it happens when another Godot
    process starts at the same moment, and is not the suite's fault. The retry is noted in `note`."""
    res = run_once(exe, name, script, timeout)
    if res["exit"] in CRASH_EXIT_CODES and res["checks"] == 0 and not res["note"]:
        res = run_once(exe, name, script, timeout)
        res["note"] = (res["note"] + " " if res["note"] else "") + "(retried once: the first start crashed before any check)"
    return res


def run_once(exe: Path, name: str, script: Path, timeout: int) -> dict:
    """Runs one suite, streaming its output. A suite that hits an engine error (SCRIPT ERROR / Parse Error) inside a coroutine never reaches
    quit() and would hang until the timeout, so the process is killed ENGINE_ERROR_GRACE_S seconds after the first engine error."""
    t0 = time.time()
    res = {"suite": name, "script": script.name, "checks": 0, "failed": 0, "exit": None, "ok": False, "seconds": 0.0, "note": ""}
    lines: list[str] = []
    env = dict(os.environ)
    env.update(NO_GAME_FILES)
    proc = subprocess.Popen([str(exe), "--headless", "--path", str(EDITOR), "-s", f"res://tests/{script.name}"] + log_args(name, ENGINE_LOGS),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", env=env)

    def pump() -> None:
        for ln in proc.stdout:  # type: ignore[union-attr]
            lines.append(ln)

    th = threading.Thread(target=pump, daemon=True)
    th.start()
    first_err = None
    while proc.poll() is None:
        time.sleep(0.2)
        now = time.time()
        if first_err is None and any(any(e in ln for e in ENGINE_ERRORS) for ln in lines[-200:]):
            first_err = now
        if first_err is not None and now - first_err > ENGINE_ERROR_GRACE_S:
            kill_tree(proc)
            res["note"] = "killed after an engine error (the suite did not finish)"
            break
        if now - t0 > timeout:
            kill_tree(proc)
            res["note"] = f"timeout after {timeout}s"
            break
    proc.wait()
    th.join(timeout=5)
    out = "".join(lines)
    res["exit"] = proc.returncode
    res["seconds"] = round(time.time() - t0, 1)
    LOGS.mkdir(parents=True, exist_ok=True)
    (LOGS / f"{name}.log").write_text(out, encoding="utf-8")
    m = None
    for m in SUMMARY.finditer(out):
        pass
    if m:
        res["checks"], res["failed"] = int(m.group(1)), int(m.group(2))
    fails = [ln.strip() for ln in out.splitlines() if ln.lstrip().startswith("FAIL")]
    parse_errors = [ln.strip() for ln in out.splitlines() if "Parse Error" in ln or "SCRIPT ERROR" in ln]
    if parse_errors and not res["note"]:
        res["note"] = parse_errors[0][:90]
    elif fails and not res["note"]:
        res["note"] = fails[0][:90]
    errs = [ln.strip() for ln in out.splitlines() if any(e in ln for e in ENGINE_ERRORS)]
    exp = re.search(r"EXPECTED-ENGINE-ERRORS: (\d+)", out)  # a suite that compiles a broken script on purpose (boot) says how many errors that prints
    if exp and len(errs) <= int(exp.group(1)):
        errs = []
    blocked = [ln.strip() for ln in out.splitlines() if BLOCKED_MARK in ln]
    # an access violation AFTER the summary line is an exit crash (roadmap 1.9, WP EXIT): a thread still running, an object in a static var. It
    # fails the suite (the checks themselves were fine, the note says so) so that it is fixed, not tolerated.
    exit_crash = res["exit"] in CRASH_EXIT_CODES and m is not None and res["failed"] == 0 and not errs and not blocked
    res["ok"] = res["exit"] == 0 and m is not None and res["failed"] == 0 and not errs and not blocked
    if exit_crash:
        res["note"] = "all checks passed, but the engine crashed at exit: unjoined thread or object in a static var (EditorTeardown, roadmap 1.9)"
    if blocked:
        res["note"] = "the suite tried to touch the real game: " + blocked[0][:100]
    if errs and not res["note"]:
        res["note"] = "engine error: " + errs[0][:80]
    elif errs:
        res["note"] = "engine error: " + errs[0][:80]
    return res


def load_baseline() -> dict:
    try:
        return json.loads(BASELINE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--only", default="", help="comma separated suite names")
    ap.add_argument("--skip", default="", help="comma separated suite names")
    ap.add_argument("--no-import", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--timeout", type=int, default=900, help="seconds per suite")
    ap.add_argument("--json", default="", help="write the result table as JSON")
    ap.add_argument("--accept", action="store_true", help="lower the baselines to what the selected passing suites ran (checks removed on purpose)")
    a = ap.parse_args()
    avail = suites()
    if a.list:
        for n, p in avail.items():
            print(f"{n:10s} {p.name}")
        return 0
    only = [s for s in a.only.split(",") if s]
    skip = {s for s in a.skip.split(",") if s}
    unknown = [s for s in only + sorted(skip) if s not in avail]
    if unknown:
        print("unknown suite(s): " + ", ".join(unknown) + "  (known: " + ", ".join(avail) + ")")
        return 2
    chosen = {n: p for n, p in avail.items() if (not only or n in only) and n not in skip}
    exe = godot_exe()
    if not a.no_import:
        print("importing (class cache)...", flush=True)
        if not run_import(exe):
            print("  --import failed, see build/godot_tests/_import.log (continuing)")
    results = []
    baseline = load_baseline()
    print(f"{'suite':10s} {'checks':>7s} {'failed':>7s} {'exit':>5s} {'sec':>6s}  result")
    for n, p in chosen.items():
        r = run_suite(exe, n, p, a.timeout)
        results.append(r)
        base = int(baseline.get(n, 0))
        if r["ok"] and r["checks"] < base and not a.accept:
            r["ok"] = False
            r["note"] = f"only {r['checks']} checks, baseline {base} (the suite stopped early? --accept if checks were removed on purpose)"
        if r["ok"] and (r["checks"] > base or a.accept):
            baseline[n] = r["checks"]
        status = "PASS" if r["ok"] else "FAIL"
        print(f"{n:10s} {r['checks']:7d} {r['failed']:7d} {str(r['exit']):>5s} {r['seconds']:6.1f}  {status}{('  ' + r['note']) if r['note'] and (not r['ok'] or 'crashed at exit' in r['note']) else ''}", flush=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    BASELINE.write_text(json.dumps(dict(sorted(baseline.items())), indent=1), encoding="utf-8")
    bad = [r for r in results if not r["ok"]]
    total = sum(r["checks"] for r in results)
    print(f"\n{len(results) - len(bad)}/{len(results)} suites passed, {total} checks; logs in build/godot_tests/")
    if a.json:
        Path(a.json).write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
