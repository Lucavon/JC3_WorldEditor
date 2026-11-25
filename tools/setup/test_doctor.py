"""doctor.py on built folders: a stand-in game folder, workspace and Steam. Nothing of the real game or Steam is read, except the
three constants the doctor shares with other files (the exe's link time, the app id, Godot's file names)."""
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import doctor  # noqa: E402

REAL_WS = doctor.WS


def put(path, data=b""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))


def fake_exe(timestamp):
    """The smallest thing with a PE header: MZ, e_lfanew, "PE", machine, section count, link time."""
    return b"MZ" + b"\0" * 0x3A + struct.pack("<I", 0x40) + b"PE\0\0" + struct.pack("<HHI", 0x8664, 1, timestamp) + b"\0" * 64


def vdf(options=None, apps="apps"):
    app = '"%s"\n{\n"LastPlayed" "1"\n%s}\n' % (doctor.APP_ID, '"LaunchOptions"\t\t"%s"\n' % options.replace("\\", "\\\\").replace('"', '\\"') if options is not None else "")
    return '"UserLocalConfigStore"\n{\n"Software"\n{\n"Valve"\n{\n"Steam"\n{\n// a comment\n"%s"\n{\n"730"\n{\n"LaunchOptions" "-novid"\n}\n%s}\n}\n}\n}\n}\n' % (apps, app)


class Fake(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="jc3_doctor_")
        self.game = os.path.join(self.root, "Just Cause 3")
        self.ws = os.path.join(self.game, "workspace")
        self.steam = os.path.join(self.root, "Steam")
        put(os.path.join(self.game, "JustCause3.exe"), fake_exe(doctor.EXE_TIMESTAMP))
        os.makedirs(os.path.join(self.game, "archives_win64"))
        os.makedirs(os.path.join(self.game, "dlc_win64", "sky_fortress"))
        for n in doctor.GODOT:
            put(os.path.join(self.ws, "godot", n), b"godot")
        shutil.copy(os.path.join(REAL_WS, "mod", "jc3mod.ini"), os.path.join(self.game, "jc3mod.ini"))
        os.makedirs(os.path.join(self.ws, "mod"))
        shutil.copy(os.path.join(REAL_WS, "mod", "jc3mod.ini"), os.path.join(self.ws, "mod", "jc3mod.ini"))
        put(os.path.join(self.game, "dinput8.dll"), b"MZ...jc3mod.ini...")
        os.makedirs(os.path.join(self.game, "special-mods", "profiles"))
        put(os.path.join(self.steam, "userdata", "11", "config", "localconfig.vdf"), vdf(doctor.LAUNCH_OPTIONS))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def rows(self, **kw):
        ctx = doctor.Ctx(ws=self.ws, steam=self.steam, quick=True, **kw)
        return {r["id"]: r for r in doctor.rows(ctx)}

    def state(self, id, **kw):
        return self.rows(**kw)[id]["state"]

    def test_a_good_install(self):
        rows = self.rows()
        for id in ("game.folder", "game.exe", "workspace.place", "workspace.godot", "python.version", "python.packages", "dll", "ini", "merger",
                   "steam.launch_options", "pc.disk"):
            self.assertEqual(rows[id]["state"], "ok", rows[id])
        self.assertEqual(rows["game.dlc"]["state"], "info")
        self.assertIn("sky_fortress", rows["game.dlc"]["detail"])
        for r in rows.values():
            self.assertEqual(sorted(r), ["action", "detail", "fix", "group", "id", "state", "title"])
            self.assertIn(r["state"], ("ok", "info", "warn", "bad"))
        self.assertNotIn("game_data", rows, "a stand-in workspace: the real one's game data is not this check's business")

    def test_game_folder(self):
        os.remove(os.path.join(self.game, "JustCause3.exe"))
        rows = self.rows()
        self.assertEqual(rows["game.folder"]["state"], "bad")
        self.assertNotIn("game.exe", rows)
        put(os.path.join(self.game, "JustCause3.exe"), fake_exe(doctor.EXE_TIMESTAMP + 1))
        self.assertEqual(self.state("game.exe"), "bad")
        put(os.path.join(self.game, "JustCause3.exe"), b"not an exe")
        self.assertEqual(self.state("game.exe"), "bad")

    def test_godot(self):
        os.remove(os.path.join(self.ws, "godot", doctor.GODOT[1]))
        r = self.rows()["workspace.godot"]
        self.assertEqual((r["state"], r["action"]), ("bad", "godot"))
        self.assertIn(doctor.GODOT[1], r["detail"])
        put(os.path.join(self.ws, "godot", doctor.GODOT[1]), b"godot")
        put(os.path.join(self.ws, "tools", "release", "version.json"), '{"version": "0.1.0", "godot_sha256": {"%s": "00"}}' % doctor.GODOT[0])
        ctx = doctor.Ctx(ws=self.ws, steam=False)                           # not quick: the pinned hash is compared
        r = {x["id"]: x for x in doctor.rows(ctx, checks=(doctor.check_workspace,))}
        self.assertEqual(r["workspace.godot"]["state"], "warn")
        self.assertIn("0.1.0", r["workspace.place"]["detail"])

    def test_dll(self):
        dll = os.path.join(self.game, "dinput8.dll")
        put(dll, b"MZ some other mod's proxy")
        self.assertEqual(self.state("dll"), "bad")
        os.remove(dll)
        r = self.rows()["dll"]
        self.assertEqual(r["state"], "bad")
        self.assertIn("antivirus", r["fix"])
        put(dll, b"MZ...jc3mod...")
        put(os.path.join(self.ws, "tools", "release", "version.json"), '{"dll_sha1": "%s"}' % ("0" * 40))
        self.assertEqual(self.state("dll"), "info")
        put(os.path.join(self.ws, "tools", "release", "version.json"), '{"dll_sha1": "%s"}' % doctor.sha(dll))
        self.assertEqual(self.state("dll"), "ok")

    def test_ini(self):
        ini = os.path.join(self.game, "jc3mod.ini")
        put(ini, "[dropzone]\r\nover_dlc=0\r\n")
        self.assertEqual(self.state("ini"), "bad")
        put(ini, "[dropzone]\r\nenabled=0\r\nover_dlc=1\r\n")
        self.assertEqual(self.state("ini"), "bad")
        put(ini, "[dropzone]\r\nover_dlc=1 ; needed\r\n")
        r = self.rows()["ini"]
        self.assertEqual(r["state"], "info")                                 # works; the template has keys this file lacks
        self.assertRegex(r["detail"], r"^\d+ settings")
        os.remove(ini)
        self.assertEqual(self.state("ini"), "bad")

    def test_launch_options(self):
        cfg = os.path.join(self.steam, "userdata", "11", "config", "localconfig.vdf")
        put(cfg, vdf("-novid"))
        r = self.rows()["steam.launch_options"]
        self.assertEqual((r["state"], r["action"]), ("bad", "launch_options"))
        self.assertIn("-novid", r["detail"])
        self.assertIn(doctor.LAUNCH_OPTIONS, r["fix"])
        put(cfg, vdf(None))
        self.assertIn("not set", self.rows()["steam.launch_options"]["detail"])
        put(cfg, vdf('-novid  --vfs-fs dropzone --vfs-archive patch_win64 --vfs-archive archives_win64 --vfs-fs . -w "1920"', apps="Apps"))
        self.assertEqual(self.state("steam.launch_options"), "ok")
        put(cfg, vdf("-novid"))
        put(os.path.join(self.steam, "userdata", "22", "config", "localconfig.vdf"), vdf(doctor.LAUNCH_OPTIONS))
        self.assertEqual(self.state("steam.launch_options"), "ok", "any Steam user of this PC with the options counts")
        shutil.rmtree(os.path.join(self.steam, "userdata"))
        self.assertEqual(self.state("steam.launch_options"), "warn")
        self.assertNotIn("steam.launch_options", {r["id"] for r in doctor.rows(doctor.Ctx(ws=self.ws, steam=False, quick=True))})

    def test_merger_and_never_raises(self):
        shutil.rmtree(os.path.join(self.game, "special-mods"))
        self.assertEqual(self.state("merger"), "warn")
        rep = doctor.report(doctor.Ctx(ws=os.path.join(self.root, "nowhere", "workspace"), steam=os.path.join(self.root, "no steam"), quick=True))
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["counts"]["bad"], sum(1 for r in rep["rows"] if r["state"] == "bad"))

        def boom(ctx):
            raise RuntimeError("x")
        r = doctor.rows(doctor.Ctx(ws=self.ws, steam=False), checks=(boom,))
        self.assertEqual((r[0]["state"], r[0]["id"]), ("warn", "boom"))


class Readers(unittest.TestCase):
    def test_options_ok(self):
        ok = doctor.options_ok
        self.assertTrue(ok(doctor.LAUNCH_OPTIONS))
        self.assertTrue(ok("  -novid " + doctor.LAUNCH_OPTIONS + "  %command%"))
        self.assertFalse(ok(""))
        self.assertFalse(ok(None))
        self.assertFalse(ok("--vfs-fs dropzone"))                                           # alone it hides the game's own archives
        self.assertFalse(ok("--vfs-archive patch_win64 --vfs-fs dropzone --vfs-archive archives_win64 --vfs-fs ."))     # dropzone must come first
        self.assertFalse(ok("--vfs-fs Dropzone2 --vfs-archive patch_win64 --vfs-archive archives_win64 --vfs-fs ."))

    def test_vdf(self):
        d = doctor.vdf_parse('"a"\n{\n\t"k"\t\t"v \\"q\\" c:\\\\x"\n\t"B" { "n" "1" } // note\n "k2" "2"\n}\n')
        self.assertEqual(d, {"a": {"k": 'v "q" c:\\x', "B": {"n": "1"}, "k2": "2"}})
        self.assertEqual(doctor.vdf_get(d, "A", "b", "N"), "1")
        self.assertIsNone(doctor.vdf_get(d, "a", "k", "x"))
        self.assertIsNone(doctor.vdf_get(d, "zz"))
        self.assertEqual(doctor.vdf_parse('"a" { "b" {'), {"a": {"b": {}}})                   # cut off: what was read stays

    def test_pe_timestamp(self):
        d = tempfile.mkdtemp(prefix="jc3_pe_")
        try:
            p = os.path.join(d, "x.exe")
            put(p, fake_exe(123456))
            self.assertEqual(doctor.pe_timestamp(p), 123456)
            put(p, b"MZ")
            self.assertIsNone(doctor.pe_timestamp(p))
            self.assertIsNone(doctor.pe_timestamp(os.path.join(d, "none.exe")))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class SharedConstants(unittest.TestCase):
    """The doctor repeats three facts that live elsewhere; these fail when one side changes alone."""

    def read(self, *rel):
        p = os.path.join(REAL_WS, *rel)
        if not os.path.exists(p):
            self.skipTest("%s is not in this copy (an installed release has no DLL source)" % os.path.join(*rel))
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read()

    def test_exe_timestamp(self):
        m = re.search(r"kExeTimestamp\s*=\s*(\d+)", self.read("mod", "src", "code_patch.h"))
        self.assertEqual(int(m.group(1)), doctor.EXE_TIMESTAMP)

    def test_app_id(self):
        m = re.search(r"^APP_ID\s*=\s*(\d+)", self.read("tools", "game.py"), re.M)
        self.assertEqual(m.group(1), doctor.APP_ID)

    def test_godot_names(self):
        cmd = self.read("godot", "editor", "start_editor.cmd")
        for n in doctor.GODOT:
            self.assertIn(n, cmd)


if __name__ == "__main__":
    unittest.main()
