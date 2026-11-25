"""One log file for every Godot run a tool starts (incident 2026-11-08, F5).

Godot writes every run of a project to the SAME rotated file, `%APPDATA%\\Godot\\app_userdata\\<project name>\\logs\\godot.log`, and keeps five. A test run (headless or
not) of the editor project therefore pushes the log of the user's own editor session out of that folder within minutes. `--log-file PATH` makes a run write its engine log
elsewhere and leaves that folder alone: EVERY tool that starts Godot on the editor project (test runners, e2e and game drivers, imports) passes `log_args(name)`.

    from godot_log import log_args
    subprocess.run([GODOT, "--headless", "--path", EDITOR, "-s", ...] + log_args("lt5"), ...)

The file is `build/logs/<name>__godot.log` (the engine rotates a run's own earlier file to `<name>__godot<time>.log` and keeps five of those). The double underscore keeps the
engine's clean-up from reaching a neighbour: it removes files that START WITH the log's base name, so `b1` and `b1c` must not be a prefix of each other.
By hand (a one-off headless run): `Godot_v4.7.2-stable_win64_console.exe --headless --path godot/editor --log-file <ABSOLUTE>/build/logs/mine__godot.log -s res://tests/run_x_tests.gd`;
the path must be absolute (a relative one is read under user://, and Godot then cannot create it).
The editor's own session is logged by the editor itself (godot/editor/core/session_log.gd, user://logs/session-*.log), which no run of the project can rotate away.
"""
from __future__ import annotations

from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
LOG_DIR = WORKSPACE / "build" / "logs"


def log_args(name: str, directory: Path | str | None = None) -> list[str]:
    """The `--log-file` arguments of a Godot run called `name` (creates the folder)."""
    d = Path(directory) if directory else LOG_DIR
    d.mkdir(parents=True, exist_ok=True)
    return ["--log-file", str(d / f"{name}__godot.log")]
