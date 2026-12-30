"""tools/procs.py: the running-program check on a Windows that is not English (a player's report, 2026-12-30: the install crashed on an
Italian Windows). Only the tasklist program is swapped for one that prints given bytes; pipes and decoding are the real ones.
Run from workspace/:  python -E -P tools/editor/test_procs.py"""
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools"))
import dropzone  # noqa: E402
import game  # noqa: E402
import procs  # noqa: E402
from modmerge import install  # noqa: E402

NONE_RUNS = {
    "english": "INFO: No tasks are running which match the specified criteria.\r\n".encode("cp437"),
    "italian": "INFORMAZIONI: nessuna attivit\u00e0 in esecuzione corrispondente ai criteri specificati.\r\n".encode("cp850"),
    "german": "INFORMATION: Es werden keine Aufgaben mit den angegebenen Kriterien ausgef\u00fchrt.\r\n".encode("cp850"),
    "every byte": bytes(range(128, 256)),
}
ROWS = b'"JustCause3.exe","4242","Console","1","2.345.678 K"\r\n"justcause3.exe","77","Console","1","1\xff234 K"\r\n'


def tasklist_prints(raw):
    real = subprocess.run

    def run(args, *a, **k):
        assert args[0] == "tasklist", args
        return real([sys.executable, "-c", "import sys; sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))", raw.hex()], *a, **k)
    return mock.patch.object(subprocess, "run", run)


class Procs(unittest.TestCase):
    def test_no_game_in_any_language(self):
        for lang, raw in NONE_RUNS.items():
            with self.subTest(lang), tasklist_prints(raw):
                self.assertEqual(procs.pids(procs.GAME), [])
                self.assertIs(install.game_running(), False)
                self.assertIs(dropzone.game_running(), False)
                self.assertIsNone(game.game_pid())

    def test_the_game_runs(self):
        with tasklist_prints(ROWS):
            self.assertEqual(procs.pids(procs.GAME), [4242, 77])
            self.assertIs(install.game_running(), True)
            self.assertIs(dropzone.game_running(), True)
            self.assertEqual(game.game_pid(), 4242)

    def test_the_real_tasklist(self):
        me = game._proc_table()[os.getpid()][1]          # not sys.executable: Store Python runs as python3.13.exe
        self.assertIn(os.getpid(), procs.pids(me))
        self.assertEqual(procs.pids("no such program.exe"), [])

    @unittest.skipIf(sys.flags.utf8_mode, "this is the run in UTF-8 mode")
    def test_as_the_editor_starts_python(self):
        r = subprocess.run([sys.executable, "-B", "-X", "utf8", "-E", "-P", os.path.abspath(__file__)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
