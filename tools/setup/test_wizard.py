"""The setup wizard (C#): it compiles with the compiler that is part of Windows, its locator tests pass, and its windowless modes
answer. No window is ever shown: --locate prints JSON, --render draws a page into a PNG."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "wizard"))
import build as wizard  # noqa: E402


@unittest.skipUnless(os.path.isfile(wizard.CSC), "the .NET Framework 4 C# compiler is not on this PC")
class Wizard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="jc3_wizard_")
        cls.exe = wizard.build(out=os.path.join(cls.dir, "setup.exe"))

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.dir, ignore_errors=True)

    def run_exe(self, *args):
        r = subprocess.run([self.exe] + list(args), capture_output=True, text=True, errors="replace", timeout=180)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_start_editor(self):
        """--start-editor runs godot/editor/start_editor.cmd without a console window (a stand-in cmd writes a marker); --quiet says what is missing."""
        import time
        ws = os.path.join(self.dir, "ws_start")
        r = subprocess.run([self.exe, "--start-editor", "--quiet", "--ws", ws], capture_output=True, text=True, errors="replace", timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("folder was not found", r.stderr)
        os.makedirs(os.path.join(ws, "godot", "editor"))
        r = subprocess.run([self.exe, "--start-editor", "--quiet", "--ws", ws], capture_output=True, text=True, errors="replace", timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("map editor is not in", r.stderr)
        marker = os.path.join(ws, "started.txt")
        with open(os.path.join(ws, "godot", "editor", "start_editor.cmd"), "w") as f:
            f.write('@echo off\r\necho started> "%~dp0..\\..\\started.txt"\r\n')
        r = subprocess.run([self.exe, "--start-editor", "--quiet", "--ws", ws], capture_output=True, text=True, errors="replace", timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Godot is not in", r.stderr)
        open(os.path.join(ws, "godot", "Godot_v4.8-stable_win64.exe"), "wb").close()
        r = subprocess.run([self.exe, "--start-editor", "--quiet", "--ws", ws], capture_output=True, text=True, errors="replace", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        for _ in range(50):
            if os.path.isfile(marker):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.isfile(marker), "the editor's cmd ran")

    def test_locator_tests(self):
        r = subprocess.run([sys.executable, os.path.join(HERE, "wizard", "build.py"), "--out", os.path.join(self.dir, "again.exe"), "--test"],
                           capture_output=True, text=True, errors="replace", timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-2000:])
        self.assertRegex(r.stdout, r"\d+ checks, 0 failed")

    def test_the_exe_says_what_it_is(self):
        """Name, publisher, version and icon in the exe's properties, with the version of the payload."""
        import zipfile
        payload = os.path.join(self.dir, "p123.zip")
        with zipfile.ZipFile(payload, "w") as z:
            z.writestr("tools/release/version.json", '{"version": "1.2.3"}')
        exe = wizard.build(payload, os.path.join(self.dir, "s123.exe"))
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "$v = (Get-Item -LiteralPath $env:JC3_EXE).VersionInfo; $v.ProductName; $v.CompanyName; $v.FileDescription; $v.FileVersion; $v.ProductVersion"],
                           capture_output=True, text=True, errors="replace", timeout=60, env=dict(os.environ, JC3_EXE=exe))
        self.assertEqual(r.stdout.split("\n")[:5], ["JC3 Map Editor", "The JC3 Map Editor contributors", "JC3 Map Editor Setup", "1.2.3.0", "1.2.3"], r.stderr)
        with open(wizard.ICON, "rb") as f, open(exe, "rb") as g:
            ico, data = f.read(), g.read()
        size, offset = (int.from_bytes(ico[6 + k:10 + k], "little") for k in (8, 12))      # the first picture of the .ico
        self.assertIn(ico[offset:offset + size], data)

    def test_payload_and_release(self):
        self.assertEqual(self.run_exe("--payload").split(), ["tools/release/version.json"])

    def test_locate_a_stand_in_game(self):
        game = os.path.join(self.dir, "Just Cause 3")
        os.makedirs(os.path.join(game, "archives_win64"))
        with open(os.path.join(game, "JustCause3.exe"), "wb") as f:
            f.write(b"not the game")
        d = json.loads(self.run_exe("--locate", "--game", game))
        self.assertEqual(d["release"], "dev")
        self.assertEqual((d["game"]["found"], d["game"]["supported"], d["game"]["workspace"]), (True, False, "none"))
        self.assertEqual(d["godot"]["found"], False)
        self.assertEqual(len(d["godot"]["missing"]), 2)
        for p in d["pythons"]:
            self.assertIn("usable", p)

    def test_pages_draw_without_a_window(self):
        game = os.path.join(self.dir, "g2")
        os.makedirs(os.path.join(game, "archives_win64"))
        with open(os.path.join(game, "JustCause3.exe"), "wb") as f:
            f.write(b"not the game")
        for page in (1, 2, 3, 4, 8):
            png = os.path.join(self.dir, "page%d.png" % page)
            self.run_exe("--render", png, "--page", str(page), "--game", game)
            with open(png, "rb") as f:
                data = f.read()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertGreater(len(data), 15000, "page %d: an empty window is about 9 KB; a drawn page is far more" % page)

    def test_game_data_page_part_way(self):
        """The game data page while it runs (--demo running: nothing runs): the progress panel and the parts' box draw."""
        game = os.path.join(self.dir, "g4")
        os.makedirs(os.path.join(game, "archives_win64"))
        with open(os.path.join(game, "JustCause3.exe"), "wb") as f:
            f.write(b"not the game")
        png = os.path.join(self.dir, "data_running.png")
        self.run_exe("--render", png, "--page", "7", "--game", game, "--demo", "running")
        with open(png, "rb") as f:
            data = f.read()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(len(data), 15000)

    def test_themes_draw(self):
        """Light, dark and high contrast (docs/work-plans/installer-style.md): each draws, and they are different pictures."""
        game = os.path.join(self.dir, "g3")
        os.makedirs(os.path.join(game, "archives_win64"))
        with open(os.path.join(game, "JustCause3.exe"), "wb") as f:
            f.write(b"not the game")
        seen = set()
        for theme in ("light", "dark", "hc"):
            png = os.path.join(self.dir, "theme_%s.png" % theme)
            self.run_exe("--render", png, "--page", "1", "--game", game, "--theme", theme)
            with open(png, "rb") as f:
                data = f.read()
            self.assertGreater(len(data), 15000, theme)
            seen.add(data)
        self.assertEqual(len(seen), 3)

    def test_marks_are_centred(self):
        """The step numbers, check marks and crosses sit in the middle of their discs, at every scale and in every theme: within
        half a device pixel (they were up to 1.3 px off when they were font glyphs)."""
        import measure
        for theme in ("light", "dark", "hc"):
            for scale in ("1", "1.25", "1.5", "1.75", "2"):
                png = os.path.join(self.dir, "sheet_%s_%s.png" % (theme, scale))
                self.run_exe("--render-sheet", png, "--theme", theme, "--scale", scale)
                res = measure.measure(png)
                self.assertGreater(len(res), 15)
                for kind, disc_x, disc_y, dx, dy in res:
                    self.assertLess(max(abs(dx), abs(dy)), 0.5, "%s at %s, %s: mark off by (%.2f, %.2f) px" % (kind, theme, scale, dx, dy))
                    self.assertLess(max(abs(disc_x), abs(disc_y)), 0.5, "%s at %s, %s: disc off by (%.2f, %.2f) px" % (kind, theme, scale, disc_x, disc_y))


@unittest.skipUnless(os.path.isfile(wizard.CSC), "the .NET Framework 4 C# compiler is not on this PC")
class LicencesOfAPayload(unittest.TestCase):
    """The last page's Licences window lists the payload's licenses/index.json (tools/release/licenses.py writes it)."""

    def test_index_and_window(self):
        import zipfile
        d = tempfile.mkdtemp(prefix="jc3_wizard_lic_")
        try:
            import json as _json
            sys.path.insert(0, os.path.join(wizard.WS, "tools", "release"))
            import versioninfo
            z = os.path.join(d, "payload.zip")
            with zipfile.ZipFile(z, "w") as f:
                f.writestr("tools/release/version.json", _json.dumps(versioninfo.build()))
                f.writestr("LICENSE", "MIT License\n\nCopyright (c) The JC3 Map Editor contributors\n")
                f.writestr("licenses/rust/rayon-1.12.0/LICENSE-MIT", "rayon's MIT text\n")
                f.writestr("licenses/index.json", _json.dumps([
                    {"title": "JC3 Map Editor", "group": "This program", "file": "LICENSE"},
                    {"title": "gone", "group": "This program", "file": "licenses/gone.txt"},
                    {"title": "rayon 1.12.0: LICENSE-MIT", "group": "Rust crates in the kernel", "file": "licenses/rust/rayon-1.12.0/LICENSE-MIT"}]))
            exe = wizard.build(payload=z, out=os.path.join(d, "setup.exe"))
            r = subprocess.run([exe, "--licenses"], capture_output=True, text=True, errors="replace", timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = r.stdout.strip().splitlines()
            self.assertEqual([l.rsplit(" | ", 1)[0] for l in lines], ["This program | JC3 Map Editor", "Rust crates in the kernel | rayon 1.12.0: LICENSE-MIT"],
                             "the index's rows in order; one whose file is not in the payload is left out")
            self.assertEqual(lines[1].rsplit(" | ", 1)[1], str(len("rayon's MIT text\r\n")))
            png = os.path.join(d, "lic.png")
            r = subprocess.run([exe, "--render-licenses", png], capture_output=True, text=True, errors="replace", timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertGreater(os.path.getsize(png), 8000)
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)

    def test_a_payload_without_licences(self):
        d = tempfile.mkdtemp(prefix="jc3_wizard_lic0_")
        try:
            exe = wizard.build(out=os.path.join(d, "setup.exe"))
            r = subprocess.run([exe, "--licenses"], capture_output=True, text=True, errors="replace", timeout=120)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, ""))
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(os.path.isfile(wizard.CSC), "the .NET Framework 4 C# compiler is not on this PC")
class InstallWithoutAWindow(unittest.TestCase):
    """The exe's --unattended install and --uninstall --quiet, on a stand-in game folder with a small payload: the same Installer the
    Install page runs, the engine unpacked from the exe, install.py run with this Python. Makes a real private Python environment."""

    def setUp(self):
        import zipfile
        sys.path.insert(0, os.path.join(wizard.WS, "tools", "release"))
        import versioninfo
        self.dir = tempfile.mkdtemp(prefix="jc3_wizard_install_")
        z = os.path.join(self.dir, "payload.zip")
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("tools/release/version.json", json.dumps(versioninfo.build(version="9.9.9", when="2026-01-01")))
            for name in ("doctor.py", "inifile.py", "ini_plan.py", "install.py"):
                f.write(os.path.join(HERE, name), "tools/setup/" + name)
            f.write(os.path.join(wizard.WS, "mod", "jc3mod.ini"), "mod/jc3mod.ini")
            f.write(os.path.join(wizard.WS, "mod", "jc3mod.meta.json"), "mod/jc3mod.meta.json")
            f.writestr("mod/dinput8.dll", b"MZ" + b"\0" * 32 + b"jc3mod")
            f.writestr("tools/a.py", "a = 1\n")
        self.exe = wizard.build(payload=z, out=os.path.join(self.dir, "setup.exe"))
        self.game = os.path.join(self.dir, "Just Cause 3")
        os.makedirs(os.path.join(self.game, "archives_win64"))
        with open(os.path.join(self.game, "JustCause3.exe"), "wb") as f:
            f.write(b"MZ the game")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_exe(self, *args):
        return subprocess.run([self.exe] + list(args), capture_output=True, text=True, errors="replace", timeout=600)

    def test_install_and_uninstall(self):
        r = self.run_exe("--unattended", "--game", self.game, "--python", sys.executable, "--packages", "skip", "--no-start-menu", "--no-register", "--no-godot-import")
        self.assertEqual(r.returncode, 0, r.stdout[-2000:] + r.stderr)
        events = [json.loads(l[3:]) for l in r.stdout.splitlines() if l.startswith("@@ ")]
        self.assertIn("done", [e["event"] for e in events])
        ws = os.path.join(self.game, "workspace")
        with open(os.path.join(ws, "install.json"), encoding="utf-8") as f:
            rec = json.load(f)
        self.assertEqual(rec["version"], "9.9.9")
        self.assertIn("tools/a.py", rec["files"])
        self.assertTrue(os.path.isfile(os.path.join(ws, ".venv", "Scripts", "python.exe")), "the private Python environment is made")
        self.assertTrue(os.path.isfile(os.path.join(ws, "setup", "JC3MapEditor-Setup.exe")), "the setup keeps itself for repair and uninstall")
        with open(os.path.join(self.game, "dinput8.dll"), "rb") as f:
            self.assertIn(b"jc3mod", f.read())
        self.assertTrue(os.path.isfile(os.path.join(self.game, "jc3mod.ini")))

        r = self.run_exe("--unattended", "--game", self.game, "--python", sys.executable, "--packages", "skip", "--no-start-menu", "--no-register", "--no-godot-import")
        self.assertEqual(r.returncode, 0, "a second run repairs: " + r.stdout[-1000:])

        r = self.run_exe("--uninstall", "--quiet", "--game", self.game, "--remove-ini")
        self.assertEqual(r.returncode, 0, r.stdout[-2000:] + r.stderr)
        self.assertFalse(os.path.exists(ws), "nothing of the player's was there: the workspace folder goes")
        self.assertFalse(os.path.exists(os.path.join(self.game, "dinput8.dll")))
        self.assertFalse(os.path.exists(os.path.join(self.game, "jc3mod.ini")))
        self.assertTrue(os.path.isfile(os.path.join(self.game, "JustCause3.exe")))

    def test_refusals(self):
        os.makedirs(os.path.join(self.game, "workspace", ".git"))
        r = self.run_exe("--unattended", "--game", self.game, "--python", sys.executable, "--packages", "skip", "--no-start-menu", "--no-register")
        self.assertEqual(r.returncode, 1)
        self.assertIn("developer checkout", r.stdout)
        r = self.run_exe("--unattended", "--game", self.game, "--python", os.path.join(self.dir, "none.exe"))
        self.assertEqual(r.returncode, 1)
        r = self.run_exe("--uninstall", "--quiet", "--game", self.game)
        self.assertEqual(r.returncode, 1, "nothing installed: nothing to remove")


if __name__ == "__main__":
    unittest.main()
