"""install.py on a stand-in game folder and built payloads. Nothing of the real game, Steam, the Start menu or the registry is touched:
the shortcut test writes into a temp folder, and the registry is only checked as the values it would write."""
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "release"))
import install  # noqa: E402
import ini_plan  # noqa: E402
import versioninfo  # noqa: E402

TEMPLATE = ini_plan.TEMPLATE
DLL = b"MZ" + b"\0" * 64 + b"jc3mod hook" + b"\0" * 64


def nobody_runs(names):
    return []


class Fake(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="jc3_install_")
        self.game = os.path.join(self.root, "Just Cause 3")
        os.makedirs(os.path.join(self.game, "archives_win64"))
        with open(os.path.join(self.game, "JustCause3.exe"), "wb") as f:
            f.write(b"MZ the game")
        self.ws = os.path.join(self.game, "workspace")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def payload(self, version, files, dll=DLL):
        z = os.path.join(self.root, "payload_%s.zip" % version)
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("tools/release/version.json", json.dumps(versioninfo.build(version=version, when="2026-01-01")))
            f.write(TEMPLATE, "mod/jc3mod.ini")
            f.write(os.path.join(os.path.dirname(TEMPLATE), "jc3mod.meta.json"), "mod/jc3mod.meta.json")
            f.writestr("mod/dinput8.dll", dll)
            for name, body in files.items():
                f.writestr(name, body)
        return z

    def install(self, payload, **kw):
        kw.setdefault("packages", "skip")
        kw.setdefault("godot", False)
        kw.setdefault("venv", False)
        kw.setdefault("is_running", nobody_runs)
        return install.install(payload, self.game, **kw)

    def read(self, *rel):
        with open(os.path.join(*rel), "rb") as f:
            return f.read()

    def test_fresh_install(self):
        p = self.payload("1.0.0", {"tools/a.py": "a = 1\n", "docs/x.md": "x", "projects/_examples/t/project.json": "{}"})
        plan = install.plan(p, self.game)
        self.assertEqual((plan["kind"], plan["dll"], plan["ini"], plan["files"]), ("fresh", "none", "fresh", 6))
        d = self.install(p)
        self.assertEqual(self.read(self.ws, "tools", "a.py"), b"a = 1\n")
        self.assertEqual(self.read(self.game, "dinput8.dll"), DLL)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "mod", "dinput8.dll")), "the DLL goes into the game folder only")
        self.assertEqual(self.read(self.game, "jc3mod.ini"), ini_plan.apply(self.read(TEMPLATE).decode("utf-8")).encode("utf-8"),
                         "a fresh ini is the template with the offers (3D sculpting, the placer) taken")
        rec = json.loads(self.read(self.ws, "install.json"))
        self.assertEqual(rec["version"], "1.0.0")
        self.assertEqual(sorted(rec["files"]), ["docs/x.md", "mod/jc3mod.ini", "mod/jc3mod.meta.json", "projects/_examples/t/project.json",
                                                "tools/a.py", "tools/release/version.json"])
        self.assertEqual(rec["dll"]["backup"], None)
        self.assertFalse(rec["merger"], "no modmerge.py in this payload: a warning, not a failure")
        self.assertFalse(os.path.exists(os.path.join(self.ws, ".setup-staging")))
        self.assertEqual(install.plan(p, self.game)["kind"], "repair")

    def test_update(self):
        self.install(self.payload("1.0.0", {"tools/a.py": "a = 1\n", "tools/old.py": "old\n", "tools/gone/x.py": "x\n", "docs/mine.md": "theirs\n"}))
        with open(os.path.join(self.game, "jc3mod.ini"), "ab") as f:
            f.write(b"\r\n[my_tool]\r\nthing=7\r\n")
        with open(os.path.join(self.ws, "docs", "mine.md"), "wb") as f:
            f.write(b"changed by the player\n")
        os.makedirs(os.path.join(self.ws, "projects", "my_island.jc3proj"))
        with open(os.path.join(self.ws, "projects", "my_island.jc3proj", "project.json"), "w") as f:
            f.write("{}")
        p2 = self.payload("1.1.0", {"tools/a.py": "a = 2\n", "tools/new.py": "new\n"})
        plan = install.plan(p2, self.game)
        self.assertEqual((plan["kind"], plan["old_version"], plan["new_files"], plan["removed_files"], plan["dll"]), ("update", "1.0.0", 1, 3, "ours"))
        self.install(p2)
        self.assertEqual(self.read(self.ws, "tools", "a.py"), b"a = 2\n")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "tools", "old.py")), "an unchanged file of the old version goes")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "tools", "gone")), "and the folder it leaves empty")
        self.assertEqual(self.read(self.ws, "docs", "mine.md"), b"changed by the player\n", "a changed one stays")
        self.assertTrue(os.path.isfile(os.path.join(self.ws, "projects", "my_island.jc3proj", "project.json")), "the player's project stays")
        ini = self.read(self.game, "jc3mod.ini").decode()
        self.assertIn("[my_tool]\r\nthing=7", ini, "the player's ini lines stay")
        self.assertEqual(ini, ini_plan.apply(self.read(TEMPLATE).decode()) + "\r\n[my_tool]\r\nthing=7\r\n",
                         "nothing else to merge: the file is as the player left it (the offers were made once, at the first install)")
        self.assertFalse(os.path.exists(os.path.join(self.game, "jc3mod.ini.before-1.1.0")), "no copy is made of an ini that is not changed")
        rec = json.loads(self.read(self.ws, "install.json"))
        self.assertEqual(rec["version"], "1.1.0")
        self.assertNotIn("docs/mine.md", rec["files"])

    def test_foreign_dll_and_uninstall(self):
        with open(os.path.join(self.game, "dinput8.dll"), "wb") as f:
            f.write(b"MZ another mod")
        p = self.payload("1.0.0", {"tools/a.py": "a\n"})
        self.assertEqual(install.plan(p, self.game)["dll"], "foreign")
        with self.assertRaises(install.SetupError):
            self.install(p)
        self.install(p, replace_foreign=True)
        self.assertEqual(self.read(self.game, "dinput8.dll"), DLL)
        self.assertEqual(self.read(self.game, "dinput8.dll.before-jc3mod"), b"MZ another mod")
        os.makedirs(os.path.join(self.ws, "projects", "mine"))
        with open(os.path.join(self.ws, "projects", "mine", "p.json"), "w") as f:
            f.write("{}")
        out = install.uninstall(self.game, is_running=nobody_runs)
        self.assertEqual(self.read(self.game, "dinput8.dll"), b"MZ another mod", "the other mod's DLL is back")
        self.assertFalse(os.path.exists(os.path.join(self.game, "dinput8.dll.before-jc3mod")))
        self.assertTrue(os.path.isfile(os.path.join(self.game, "jc3mod.ini")), "the ini stays unless asked")
        self.assertTrue(os.path.isfile(os.path.join(self.ws, "projects", "mine", "p.json")), "projects stay unless asked")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "tools")))
        self.assertFalse(os.path.exists(os.path.join(self.ws, "install.json")))
        self.assertTrue(out["workspace_left"])
        self.assertTrue(os.path.isfile(os.path.join(self.game, "JustCause3.exe")), "the game's own files are untouched")
        with self.assertRaises(install.SetupError):
            install.uninstall(self.game, is_running=nobody_runs)

    def test_uninstall_everything(self):
        self.install(self.payload("1.0.0", {"tools/a.py": "a\n"}))
        os.makedirs(os.path.join(self.ws, "projects", "mine"))
        os.makedirs(os.path.join(self.ws, "build", "cache"))
        out = install.uninstall(self.game, remove_ini=True, remove_game_data=True, remove_projects=True, is_running=nobody_runs)
        self.assertFalse(os.path.exists(self.ws), "nothing left: the workspace folder goes")
        self.assertFalse(out["workspace_left"])
        self.assertFalse(os.path.exists(os.path.join(self.game, "jc3mod.ini")))
        self.assertFalse(os.path.exists(os.path.join(self.game, "dinput8.dll")))

    def test_file_count_reaches_the_total(self):
        """The Install page shows the last "files" event: it must end at the total, not at the last multiple of 200."""
        import contextlib
        import io
        files = {"tools/f%04d.py" % i: "x\n" for i in range(450)}
        out = io.StringIO()
        install.PROGRESS = True
        try:
            with contextlib.redirect_stdout(out):
                self.install(self.payload("1.0.0", files))
        finally:
            install.PROGRESS = False
        counts = [json.loads(l[3:]) for l in out.getvalue().splitlines() if l.startswith("@@ ") and '"files"' in l]
        counts = [c for c in counts if c.get("event") == "files"]
        self.assertEqual(counts[-1]["done"], counts[-1]["total"])
        self.assertEqual([c["done"] for c in counts], [200, 400, counts[-1]["total"]])

    def test_game_kernels(self):
        """The 3D sculpt kernels go into the game folder beside dinput8.dll, not into the workspace, and the uninstall takes them away."""
        p = self.payload("1.0.0", {"tools/a.py": "a\n", "mod/jc3_sculpt3d.dll": "MZ s3d", "mod/jc3_patchmesh.dll": "MZ pm"})
        self.assertEqual(install.plan(p, self.game)["files"], 4, "the kernels are not workspace files")
        rec = self.install(p)
        self.assertEqual(self.read(self.game, "jc3_sculpt3d.dll"), b"MZ s3d")
        self.assertEqual(self.read(self.game, "jc3_patchmesh.dll"), b"MZ pm")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "mod", "jc3_sculpt3d.dll")))
        self.assertEqual(sorted(rec["game_kernels"]), ["jc3_patchmesh.dll", "jc3_sculpt3d.dll"])
        install.uninstall(self.game, is_running=nobody_runs)
        self.assertFalse(os.path.exists(os.path.join(self.game, "jc3_sculpt3d.dll")))
        self.assertFalse(os.path.exists(os.path.join(self.game, "jc3_patchmesh.dll")))
        self.assertTrue(os.path.isfile(os.path.join(self.game, "JustCause3.exe")))

    def test_refusals(self):
        p = self.payload("1.0.0", {"tools/a.py": "a\n"})
        with self.assertRaises(install.SetupError):
            self.install(p, is_running=lambda names: ["JustCause3.exe"])
        os.makedirs(os.path.join(self.ws, ".git"))
        self.assertEqual(install.plan(p, self.game)["kind"], "git")
        with self.assertRaisesRegex(install.SetupError, "developer checkout"):
            self.install(p)
        shutil.rmtree(os.path.join(self.ws, ".git"))
        os.remove(os.path.join(self.game, "JustCause3.exe"))
        with self.assertRaisesRegex(install.SetupError, "not a Just Cause 3 folder"):
            self.install(p)
        bad = os.path.join(self.root, "bad.zip")
        with zipfile.ZipFile(bad, "w") as f:
            f.writestr("../escape.txt", "x")
        with zipfile.ZipFile(bad) as zf:
            with self.assertRaisesRegex(install.SetupError, "damaged"):
                install.payload_files(zf)

    def test_choices_reach_the_ini(self):
        self.install(self.payload("1.0.0", {}), choices={"set": {"fast_start.skip_intro": "1"}})
        text = self.read(self.game, "jc3mod.ini").decode()
        self.assertIn("skip_intro=1", text)

    def test_shortcuts_in_a_temp_folder(self):
        exe = os.path.join(self.root, "JC3MapEditor-Setup.exe")
        with open(exe, "wb") as f:
            f.write(b"MZ setup")
        folder = os.path.join(self.root, "Start Menu", "JC3 Map Editor")
        d = self.install(self.payload("1.0.0", {"tools/a.py": "a\n"}), setup_exe=exe, start_menu=folder)
        self.assertEqual(self.read(self.ws, "setup", "JC3MapEditor-Setup.exe"), b"MZ setup", "the setup program is kept for repair and uninstall")
        self.assertEqual(sorted(os.listdir(folder)), ["JC3 Map Editor setup.lnk", "JC3 Map Editor.lnk"])
        self.assertEqual(len(d["start_menu"]), 2)
        install.uninstall(self.game, is_running=nobody_runs)
        self.assertFalse(os.path.exists(folder), "the shortcuts and their folder go with the uninstall")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "setup")))

    def test_desktop_shortcut_starts_the_setup_program(self):
        """The editor's shortcuts (Start menu, desktop) start the kept setup program with --start-editor (no console window); the desktop folder
        itself is never removed, even when the uninstall leaves it empty."""
        import subprocess
        exe = os.path.join(self.root, "JC3MapEditor-Setup.exe")
        with open(exe, "wb") as f:
            f.write(b"MZ setup")
        folder = os.path.join(self.root, "Start Menu", "JC3 Map Editor")
        desk = os.path.join(self.root, "Desktop")
        os.makedirs(desk)
        d = self.install(self.payload("1.0.0", {"tools/a.py": "a\n", "godot/editor/icon.ico": "ico\n"}), setup_exe=exe, start_menu=folder, desktop=desk)
        self.assertEqual(os.listdir(desk), ["JC3 Map Editor.lnk"])
        self.assertEqual(len(d["start_menu"]), 3)
        ps = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:JC3_LNK); $s.TargetPath + '|' + $s.Arguments + '|' + $s.IconLocation")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True,
                           env=dict(os.environ, JC3_LNK=os.path.join(desk, "JC3 Map Editor.lnk")))
        target, args, icon = r.stdout.strip().split("|")
        self.assertEqual((os.path.normcase(target), args), (os.path.normcase(os.path.join(self.ws, "setup", "JC3MapEditor-Setup.exe")), "--start-editor"),
                         "the desktop shortcut runs the kept setup program's --start-editor")
        self.assertEqual(os.path.normcase(icon), os.path.normcase(os.path.join(self.ws, "godot", "editor", "icon.ico") + ",0"),
                         "the editor's shortcuts show the editor's own icon")
        lnk = os.path.join(self.root, "no_icon.lnk")
        os.remove(os.path.join(self.ws, "godot", "editor", "icon.ico"))
        install.editor_shortcut(lnk, self.ws, exe)
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True, env=dict(os.environ, JC3_LNK=lnk))
        self.assertEqual(os.path.normcase(r.stdout.strip().split("|")[2]), os.path.normcase(os.path.join(self.ws, "godot", install.doctor.GODOT[0]) + ",0"),
                         "without its icon (an older payload) the shortcut shows Godot's")
        os.remove(lnk)
        install.uninstall(self.game, is_running=nobody_runs)
        self.assertTrue(os.path.isdir(desk) and not os.listdir(desk), "the desktop shortcut goes, the (now empty) desktop folder stays")

    def test_uninstall_values(self):
        v = install.uninstall_values(r"C:\G\workspace", r"C:\G", r"C:\G\workspace\setup\JC3MapEditor-Setup.exe", "1.2.3", 1234)
        self.assertEqual(v["UninstallString"], r'"C:\G\workspace\setup\JC3MapEditor-Setup.exe" --uninstall --game "C:\G"')
        self.assertEqual((v["DisplayVersion"], v["EstimatedSize"], v["NoRepair"]), ("1.2.3", 1234, 1))
        self.assertIn("not affiliated", v["Comments"])


class Venv(unittest.TestCase):
    """The private Python environment, made for real (about ten seconds): made once, kept on the next run."""

    def test_made_and_kept(self):
        ws = tempfile.mkdtemp(prefix="jc3_venv_")
        try:
            py = install.ensure_venv(ws)
            self.assertTrue(os.path.isfile(py))
            code, out = install.run([py, "-c", "import sys; print(sys.prefix)"])
            self.assertEqual(code, 0)
            self.assertEqual(os.path.normcase(out.strip()), os.path.normcase(os.path.join(ws, ".venv")))
            stamp = os.path.getmtime(os.path.join(ws, ".venv", "pyvenv.cfg"))
            self.assertEqual(install.ensure_venv(ws), py)
            self.assertEqual(os.path.getmtime(os.path.join(ws, ".venv", "pyvenv.cfg")), stamp, "a working environment is kept")
            self.assertEqual(install.install_packages(py, "skip", None), "")
            with self.assertRaisesRegex(install.SetupError, "not in this installer"):
                install.install_packages(py, "wheels", None)
        finally:
            shutil.rmtree(ws, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
