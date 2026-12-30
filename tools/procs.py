"""Which programs run now, by name: the one place that reads `tasklist`.

tasklist writes in the console's code page, and its "no tasks are running" line is translated (Italian "attivit\u00e0", German
"ausgef\u00fchrt"). Read as UTF-8 (the editor starts Python with -X utf8) or cp1252, that line can fail to decode, and
subprocess.run then leaves stdout None. The rows we look for are plain ASCII, so everything else is replaced, not decoded.

For one known pid use heavy.pid_alive."""
import re
import subprocess

GAME = "JustCause3.exe"


def pids(exe):
    """The process ids of the running programs called `exe` ([] = none runs)."""
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq " + exe, "/FO", "CSV", "/NH"], capture_output=True, text=True, encoding="ascii",
                       errors="replace")
    return [int(p) for p in re.findall(r'^"%s","(\d+)"' % re.escape(exe), r.stdout, re.I | re.M)]


def game_running():
    try:
        return bool(pids(GAME))
    except OSError:
        return False
