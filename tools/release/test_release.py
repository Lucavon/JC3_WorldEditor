"""make_release.py: the manifest, staging from git, and every gate with a planted failure. Works in temp folders; the two gates
that need real files (a DLL that imports the Visual C++ runtime, the game's catalogue) build stand-ins or skip."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import make_release as mr  # noqa: E402


def put(root, rel, data=b"x" * 32):
    p = os.path.join(root, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    return p


class Temp(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="jc3_release_")
        self.stage = os.path.join(self.root, "stage")
        os.makedirs(self.stage)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)


class Manifest(unittest.TestCase):
    def test_the_real_manifest(self):
        take, leave, keep = mr.read_manifest()
        yes = ["tools/editor/build.py", "tools/re/terrain_gen.py", "tools/setup/doctor.py", "tools/modmerge/core.py", "tools/game.py",
               "godot/editor/ui/main.gd", "godot/editor/project.godot",
               "projects/_examples/volcano_tour.jc3proj/project.json", "mod/jc3mod.ini", "mod/jc3mod.meta.json", "special-mods/README.txt",
               "tools/third_party/python-fsb5/LICENSE", "LICENSE", "godot/editor/ui/theme/icons/godot/LICENSE.txt", "docs/releases/0.1.0.md"]
        no = ["tools/editor/test_b1.py", "tools/setup/test_ini.py", "tools/re/test_x.py", "godot/editor/tests/run_boot_tests.gd", "tools/native/Cargo.toml",
              "tools/native/crates/kern/src/lib.rs", "tools/build-mod.cmd", "tools/setup/wizard/src/Program.cs", "tools/release/make_release.py",
              "tools/release/deny.local.txt", "tools/bench/pc_check.py", "tools/ghidra-scripts/XrefsTo.java", "tools/editor/pack_pc.py",
              "mod/src/main.cpp", "mod/CMakeLists.txt", "docs/memories/jc3-user-at-pc.md", "docs/setup.md", "HANDOFF.md", "AGENTS.md",
              "build/reports/europe-content.md", "projects/hm_island.jc3proj/project.json", "JustCause3_final.pdb", "tools/editor/__pycache__/a.pyc",
              "docs/handbook/01-start.md", "docs/img/handbook/09_new_project.png"]
        for p in yes:
            self.assertTrue(mr.wanted(p, take, leave, keep), p)
        for p in no:
            self.assertFalse(mr.wanted(p, take, leave, keep), p)

    def test_the_public_manifest(self):
        """public.txt (make_public.py): all of our code, tests and examples; no notes, reports, symbol files or private tools."""
        take, leave, keep = mr.read_manifest(os.path.join(HERE, "public.txt"))
        yes = ["README.md", "LICENSE", ".gitignore", ".gitattributes", "mod/src/main.cpp", "mod/CMakeLists.txt", "mod/tests/rl_test.cpp",
               "tools/native/Cargo.toml", "tools/native/crates/kern/src/lib.rs", "tools/build-mod.cmd", "tools/setup/wizard/src/Program.cs",
               "tools/release/make_release.py", "tools/release/THIRD-PARTY.md", "tools/editor/test_b1.py", "godot/editor/tests/run_boot_tests.gd",
               "projects/hm_island.jc3proj/project.json", "tools/re/prop_names.txt", "special-mods/README.txt", "docs/releases/0.1.0.md"]
        no = ["docs/setup.md", "docs/memories/jc3-user-at-pc.md", "docs/handbook/01-start.md", "build/reports/europe-content.md",
              "build/w0a/roads_look.py", "HANDOFF.md", "AGENTS.md", "CLAUDE.md", ".claude/settings.json", "tools/editor/pack_pc.py",
              "tools/release/deny.local.txt", "tools/re/x1_props.py", "tools/re/o6_guess_addr.py", "tools/editor/__pycache__/a.pyc",
              "projects/my_island.jc3proj/project.json", "projects/my_island.jc3proj/layers/island/entities.json"]
        for p in yes:
            self.assertTrue(mr.wanted(p, take, leave, keep), p)
        for p in no:
            self.assertFalse(mr.wanted(p, take, leave, keep), p)

    def test_a_moved_folder(self):
        moves = mr.read_manifest(os.path.join(HERE, "public.txt"), moves=True)
        self.assertEqual(mr.shipped("projects-old/_examples/a.jc3proj/project.json", moves), "projects/_examples/a.jc3proj/project.json")
        self.assertEqual(mr.shipped("tools/a.py", moves), "tools/a.py")
        self.assertIn(("projects-old/_examples/", "projects/_examples/"), mr.read_manifest(moves=True))

    def test_a_minus_always_wins(self):
        self.assertFalse(mr.wanted("a/test_b.py", ["a/*"], ["*/test_*.py"]))
        self.assertTrue(mr.wanted("a/b.py", ["a/*"], ["*/test_*.py"]))

    def test_a_keep_line_beats_a_minus(self):
        self.assertTrue(mr.wanted("docs/releases/1.0.0.md", ["*"], ["docs/*"], ["docs/releases/*"]))
        self.assertFalse(mr.wanted("docs/setup.md", ["*"], ["docs/*"], ["docs/releases/*"]))
        self.assertFalse(mr.wanted("c/b.py", ["a/*"], []))


class Stage(Temp):
    def git(self, *args):
        r = subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false"] + list(args),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_only_git_files_and_only_the_manifests(self):
        self.repo = os.path.join(self.root, "repo")
        os.makedirs(self.repo)
        self.git("init", "-q")
        put(self.repo, "tools/a.py", "a")
        put(self.repo, "tools/test_a.py", "t")
        put(self.repo, "secret/notes.md", "n")
        put(self.repo, ".gitignore", "*.pdb\n")
        manifest = put(self.root, "manifest.txt", "+ tools/*\n- */test_*.py\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "one")
        put(self.repo, "tools/new.py", "new")              # untracked
        put(self.repo, "tools/game.pdb", "pdb")            # ignored
        out = os.path.join(self.root, "out")
        self.assertEqual(mr.stage(out, ref="HEAD", ws=self.repo, manifest=manifest), ["tools/a.py"], "a ref: committed files only")
        self.assertEqual(mr.stage(out, worktree=True, ws=self.repo, manifest=manifest), ["tools/a.py", "tools/new.py"],
                         "the working tree: new files too, ignored ones never")
        self.assertEqual(mr.all_files(os.path.join(out, "stage")), ["tools/a.py", "tools/new.py"])
        moved = put(self.root, "moved.txt", "+ code/*\n> tools/ code/\n")
        for how in ({"ref": "HEAD"}, {"worktree": True}):
            self.assertIn("code/a.py", mr.stage(out, ws=self.repo, manifest=moved, **how), "a moved folder ships under its new path")
            self.assertTrue(os.path.isfile(os.path.join(out, "stage", "code", "a.py")))


class VersionGate(Temp):
    """Gate "version" (updater plan UP-0): a release only from the tag v<version>, with its notes in the tag."""
    git = Stage.git

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.root, "repo")
        os.makedirs(self.repo)
        self.git("init", "-q")
        put(self.repo, "tools/a.py", "a")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "one")

    def test_the_tag_and_its_notes(self):
        self.git("tag", "v1.2.0")
        g = mr.gate_version(self.stage, "1.2.0", "v1.2.0", False, ws=self.repo)
        self.assertFalse(g.ok)
        self.assertIn("docs/releases/1.2.0.md", g.findings[0], "no notes")
        put(self.stage, "docs/releases/1.2.0.md", "---\nrebuild_mods: false\n---\n\n")
        self.assertIn("no text for players", mr.gate_version(self.stage, "1.2.0", "v1.2.0", False, ws=self.repo).findings[0])
        put(self.stage, "docs/releases/1.2.0.md", "---\nrebuild_mods: true\n---\n- Roads cross rivers.\n")
        g = mr.gate_version(self.stage, "1.2.0", "v1.2.0", False, ws=self.repo)
        self.assertTrue(g.ok, g.findings)
        self.assertTrue(mr.gate_version(self.stage, "1.2.0", "refs/tags/v1.2.0", False, ws=self.repo).ok)

    def test_refusals(self):
        put(self.stage, "docs/releases/1.2.0.md", "- a fix\n")
        self.assertIn("no tag v1.2.0", mr.gate_version(self.stage, "1.2.0", "HEAD", False, ws=self.repo).findings[0])
        self.git("tag", "v1.2.0")
        self.git("branch", "rel")
        self.assertIn("not the tag", mr.gate_version(self.stage, "1.2.0", "rel", False, ws=self.repo).findings[0],
                      "a branch at the same commit is still not the tag")
        self.assertIn("MAJOR.MINOR.PATCH", mr.gate_version(self.stage, "1.2", "v1.2", False, ws=self.repo).findings[0])
        g = mr.gate_version(self.stage, "dev", None, True, ws=self.repo)
        self.assertTrue(g.ok and g.notes, "a development build is not checked")

    def test_notes_format(self):
        p = put(self.root, "n.md", "---\r\nrebuild_mods: true\r\nrebuild_mods_why: roads\r\nlevel: 2\r\nquiet: FALSE\r\n---\r\n- One.\r\n- Two.\r\n")
        flags, text = mr.release_notes(p)
        self.assertEqual(flags, {"rebuild_mods": True, "rebuild_mods_why": "roads", "level": 2, "quiet": False})
        self.assertEqual(text, "- One.\n- Two.")
        p = put(self.root, "m.md", "- Only notes.\n---\n")
        self.assertEqual(mr.release_notes(p), ({}, "- Only notes.\n---"), "front matter only at the top")

    def test_version_from_the_tag(self):
        calls = []
        real = mr.run
        mr.run = lambda version, out, **kw: calls.append((version, kw["ref"])) or (True, [])
        try:
            self.assertEqual(mr.main(["--ref", "v2.0.1", "--out", self.root]), 0)
            self.assertEqual(mr.main(["2.0.1", "--ref", "v2.0.1", "--out", self.root]), 0)
            self.assertEqual(mr.main(["--ref", "main", "--out", self.root]), 2, "no version and the ref is not a version tag")
        finally:
            mr.run = real
        self.assertEqual(calls, [("2.0.1", "v2.0.1"), ("2.0.1", "v2.0.1")])


class Gates(Temp):
    def test_names(self):
        put(self.stage, "tools/a.py")
        self.assertTrue(mr.gate_names(self.stage).ok)
        for bad in ("JustCause3_final.pdb", "x/AVAMain.map", "tools/re/pdb_final_names.tsv", "docs/memories/a.md", "HANDOFF.md", "tools/__pycache__/a.pyc",
                    "projects/isla_nicla.jc3proj/project.json", "tools/release/deny.local.txt", ".claude/settings.json"):
            p = put(self.stage, bad)
            g = mr.gate_names(self.stage)
            self.assertEqual(len(g.findings), 1, bad)
            self.assertIn(bad, g.findings[0])
            os.remove(p)

    def test_leak(self):
        strings = ["Q:\\Games\\Just Cause 3", "Users\\somebody", "git.example.invalid"]
        put(self.stage, "tools/clean.py", "path = r'C:\\Users\\<you>\\AppData'\nother = 'C:/Users/Public/x'\n")
        self.assertTrue(mr.gate_leak(self.stage, strings).ok)
        cases = {"tools/a.py": b"ROOT = r'q:\\games\\just cause 3\\workspace'\n",                                    # another case
                 "mod/x.dll": b"\x00\x01" + "Q:\\Games\\Just Cause 3\\mod\\src\\main.cpp".encode("utf-16-le") + b"\x00",  # UTF-16 inside a binary
                 "tools/b.cmd": b"set VS=C:\\" + b"Users\\anyone\\vs\n",                                                  # a profile path nobody listed
                 "tools/c.py": b"URL = 'https://git.example.invalid/x'\n"}
        for rel, data in cases.items():
            p = put(self.stage, rel, data)
            g = mr.gate_leak(self.stage, strings)
            self.assertEqual(len(g.findings), 1, rel)
            self.assertTrue(g.findings[0].startswith(rel))
            os.remove(p)

    def test_private_strings_of_this_pc(self):
        s = mr.private_strings()
        self.assertIn(mr.WS, s)
        self.assertIn(mr.GAME.replace("\\", "/"), s)
        self.assertTrue(any(x.startswith("Users\\") for x in s))
        # The git remote's host is private until pins.json names it as the public place of the releases (plan D5): naming a
        # string as a public host can take that one string off the list and nothing else.
        private = set(mr.private_strings(public_hosts=[]))
        for h in private:
            self.assertLessEqual(private - set(mr.private_strings(public_hosts=[h.upper()])), {h})

    def test_game_files(self):
        game = os.path.join(self.root, "game")
        arc = put(game, "archives_win64/game0.arc", b"A" * 100 + b"RBMDL-the-model-bytes-0123456789" + b"B" * 50)
        self.assertTrue(os.path.isfile(arc))
        db = os.path.join(self.root, "assets.db")
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE entry(hash INTEGER, archive TEXT, offset INTEGER, size INTEGER, magic BLOB, prio INTEGER)")
        con.execute("CREATE TABLE bentry(bundle INTEGER, name TEXT, name_hash INTEGER, offset INTEGER, size INTEGER, sha1 TEXT)")
        con.execute("INSERT INTO entry VALUES (1, 'archives_win64/game0.arc', 100, 32, ?, 0)", (b"RBMD",))
        texture = b"DDS " + b"t" * 60
        con.execute("INSERT INTO bentry VALUES (1, 'a.ddsc', 2, 0, 64, ?)", (hashlib.sha1(texture).hexdigest(),))
        con.commit()
        con.close()
        put(self.stage, "tools/ours.bin", b"RBMDL-our-own-bytes-of-that-size")           # same size and magic, other bytes
        put(self.stage, "tools/tiny", b"A")
        self.assertTrue(mr.gate_game_files(self.stage, db, game).ok)
        put(self.stage, "godot/editor/icon.png", b"RBMDL-the-model-bytes-0123456789")
        put(self.stage, "docs/img/t.png", texture)
        g = mr.gate_game_files(self.stage, db, game)
        self.assertEqual(len(g.findings), 2, g.findings)
        self.assertTrue(any("icon.png" in f and "game0.arc" in f for f in g.findings))
        self.assertTrue(any("t.png" in f and "bundle" in f for f in g.findings))
        self.assertFalse(mr.gate_game_files(self.stage, os.path.join(self.root, "none.db"), game).ok, "no catalogue: the gate cannot pass")

    def test_dependencies(self):
        try:
            import pefile  # noqa: F401
        except ImportError:
            self.skipTest("pefile is not installed")
        system = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32")
        shutil.copy(os.path.join(system, "dinput8.dll"), os.path.join(self.stage, "plain.dll"))
        g = mr.gate_dependencies(self.stage)
        self.assertFalse(g.ok, "Windows' own dinput8.dll imports the old msvcrt.dll, which we do not allow ourselves")
        os.remove(os.path.join(self.stage, "plain.dll"))
        put(self.stage, "broken.dll", b"MZ not a program")
        self.assertFalse(mr.gate_dependencies(self.stage).ok)
        os.remove(os.path.join(self.stage, "broken.dll"))
        self.assertTrue(mr.gate_dependencies(self.stage).ok)
        kernel = os.path.join(mr.WS, "build", "native", "current.json")
        if os.path.isfile(kernel):
            with open(kernel, encoding="utf-8") as f:
                name = json.load(f)["dll"]
            src = os.path.join(mr.WS, "build", "native", "bin", name)
            names = mr.pe_imports(src)
            self.assertIn("kernel32.dll", names)
            if "vcruntime140.dll" in names:
                # Under the kernel's own name the import is allowed (Python brings that DLL); under any other name it is not.
                shutil.copy(src, os.path.join(self.stage, name))
                g = mr.gate_dependencies(self.stage)
                self.assertTrue(g.ok, g.findings)
                self.assertIn("comes with every Python", g.notes[0])
                os.rename(os.path.join(self.stage, name), os.path.join(self.stage, "other.dll"))
                self.assertFalse(mr.gate_dependencies(self.stage).ok)

    def test_kernel(self):
        self.assertFalse(mr.gate_kernel(self.stage).ok, "no kernel staged")
        put(self.stage, "build/native/current.json", "{}")
        self.assertFalse(mr.gate_kernel(self.stage).ok, "no native.py staged")
        script = "import sys\nprint('cpu x86-64-v3: True')\nprint('dll: %s')\nprint('locks: %s')\nsys.exit(%d)\n"
        put(self.stage, "tools/re/native.py", script % ("jc3kern-1.dll", "all in date", 0))
        g = mr.gate_kernel(self.stage)
        self.assertTrue(g.ok, g.findings)
        self.assertIn("jc3kern-1.dll", g.notes[0])
        put(self.stage, "tools/re/native.py", script % ("the kernel DLL has ABI 4, these tools want 5", "", 1))
        g = mr.gate_kernel(self.stage)
        self.assertIn("ABI 4", g.findings[0])
        put(self.stage, "tools/re/native.py", script % ("jc3kern-1.dll", "Python changed beside patch", 0))
        self.assertIn("older than the Python", mr.gate_kernel(self.stage).findings[0])

    def test_licence_index(self):
        import licenses
        put(self.stage, "LICENSE", "MIT License\n")
        put(self.stage, "tools/third_party/python-fsb5/LICENSE", "MIT\n")
        entries, missing = licenses.collect(self.stage, None)
        self.assertEqual([e["file"] for e in entries], ["LICENSE", "tools/third_party/python-fsb5/LICENSE"])
        self.assertEqual(len(missing), 3, missing)                    # THIRD-PARTY.md, the icons' licence, the kernel's sources
        with open(os.path.join(self.stage, "licenses", "index.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), entries)
        g = mr.gate_notices({"LICENSE": "LICENSE", "THIRD-PARTY.md": None, "dll": "x"}, entries, missing)
        self.assertEqual(len(g.findings), 4)
        native = os.path.join(mr.WS, "tools", "native")
        if licenses.find_cargo() and os.path.isfile(os.path.join(native, "Cargo.toml")):
            entries, missing = licenses.collect(self.stage, native)
            crates = [e for e in entries if e["group"] == "Rust crates in the kernel"]
            self.assertGreater(len(crates), 20)
            self.assertFalse([m for m in missing if m.startswith("crate ")], "every linked crate has a licence file")
            self.assertTrue(any(e["title"] == "zlib" for e in entries))
            for e in entries:
                self.assertTrue(os.path.isfile(os.path.join(self.stage, e["file"])), e["file"])

    def test_notices(self):
        self.assertTrue(mr.gate_notices({"LICENSE": "LICENSE", "THIRD-PARTY.md": "THIRD-PARTY.md", "dll": "mod/dinput8.dll", "kernel": "k"}).ok)
        g = mr.gate_notices({"LICENSE": None, "THIRD-PARTY.md": "THIRD-PARTY.md", "dll": None, "kernel": None})
        self.assertEqual(len(g.findings), 2)


class Pack(Temp):
    def test_same_stage_same_bytes(self):
        put(self.stage, "tools/b.py", "b" * 100)
        put(self.stage, "tools/a.py", "a" * 100)
        put(self.stage, "docs/img/x.png", b"\x89PNG" + b"p" * 50)
        z1, z2 = os.path.join(self.root, "1.zip"), os.path.join(self.root, "2.zip")
        self.assertEqual(mr.pack(self.stage, z1)[0], 3)
        os.utime(os.path.join(self.stage, "tools", "a.py"), (1, 1))
        mr.pack(self.stage, z2)
        with open(z1, "rb") as a, open(z2, "rb") as b:
            self.assertEqual(a.read(), b.read())
        with zipfile.ZipFile(z1) as z:
            self.assertEqual(z.namelist(), ["docs/img/x.png", "tools/a.py", "tools/b.py"])
            self.assertEqual(z.getinfo("docs/img/x.png").compress_type, zipfile.ZIP_STORED)

    def test_dist(self):
        for rel in ("mod/dinput8.dll", "build/native/current.json", "build/native/bin/jc3kern-x.dll", "mod/jc3mod.ini", "LICENSE",
                    "THIRD-PARTY.md", "licenses/rust/a.txt", "tools/a.py"):
            put(self.stage, rel)
        payload, exe = os.path.join(self.root, "payload.zip"), put(self.root, "JC3MapEditor-Setup-1.2.3.exe", b"MZ setup")
        mr.pack(self.stage, payload)
        d = mr.dist(self.root, "1.2.3", exe, payload, self.stage)
        names = ["JC3MapEditor-Setup-1.2.3.exe", "JC3MapEditor-1.2.3.zip", "JC3MapEditor-1.2.3-binaries.zip"]
        self.assertEqual(sorted(os.listdir(d)), sorted(names + ["SHA256SUMS.txt"]))
        with zipfile.ZipFile(os.path.join(d, names[2])) as z:
            self.assertEqual(z.namelist(), ["LICENSE", "THIRD-PARTY.md", "build/native/bin/jc3kern-x.dll", "build/native/current.json",
                                            "licenses/rust/a.txt", "mod/dinput8.dll", "mod/jc3mod.ini"], "our binaries and notices, no tools")
        with open(os.path.join(d, "SHA256SUMS.txt"), encoding="ascii") as f:
            sums = dict(reversed(l.split("  ")) for l in f.read().splitlines())
        self.assertEqual(sums[names[0]], mr.sha256(exe))
        self.assertEqual(sorted(sums), sorted(names))

    def test_pdb_names(self):
        put(self.stage, "tools/re/a.py", "# CPhysicsSystem::CastRayTerrain (0x140286ce0), also 0x140081dae\nx = 1\n")
        put(self.stage, "tools/re/prop_names.txt", "a\nb\nc\n")
        put(self.stage, "tools/plain.py", "x = 0x10\n")
        md = mr.pdb_names(self.stage)
        self.assertIn("files with any: **1**", md)
        self.assertIn("code addresses: **2**", md)
        self.assertIn("CPhysicsSystem::CastRayTerrain", md)
        self.assertIn("prop_names.txt`: property names (one per line), 3 lines", md)


class Version(unittest.TestCase):
    def test_version_json(self):
        sys.path.insert(0, HERE)
        import versioninfo
        d = versioninfo.build(version="1.2.3", when="2026-01-01")
        self.assertEqual((d["version"], d["built"], d["app_id"]), ("1.2.3", "2026-01-01", "225540"))
        self.assertEqual(d["min_python"], [3, 13])
        self.assertEqual(len(d["godot_files"]), 2)
        self.assertIn("--vfs-fs dropzone", d["launch_options"])
        json.dumps(d)


if __name__ == "__main__":
    unittest.main()
