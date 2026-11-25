"""Offline tests of the mod merger against stand-in game roots in build/m1/test_root/ (never the real dropzone).

Run from workspace/:  python -m unittest tools.modmerge.test_modmerge -v      (or: python tools/modmerge/test_modmerge.py)
The island test also needs build/hm_island_dir/out and build/assets.db (skipped without them).
"""
import hashlib
import json
import os
import shutil
import sys
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from modmerge import adapters, core, install, zipin  # noqa: E402
from modmerge.vanilla import FakeVanilla, Vanilla  # noqa: E402

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
BASE = os.path.join(WS, "build", "m1", "test_root")
ISLAND = os.path.join(WS, "build", "hm_island_dir")
DB = os.path.join(WS, "build", "assets.db")
QUIET = lambda *a: None  # noqa: E731


def put(base, rel, data):
    p = os.path.join(base, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


def tree(base):
    out = {}
    for d, _, files in os.walk(base):
        for f in files:
            p = os.path.join(d, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, base).replace("\\", "/").lower()] = hashlib.sha1(fh.read()).hexdigest()
    return out


class Root(unittest.TestCase):
    """Each test gets a fresh stand-in game root."""

    def setUp(self):
        self.root = os.path.join(BASE, self.id().split(".")[-1])
        if os.path.exists(self.root):
            shutil.rmtree(self.root)
        os.makedirs(os.path.join(self.root, "dropzone"))
        self.lay = core.Layout(self.root)
        self.sm = self.lay.mods
        self.v = FakeVanilla({"shared/vanilla.bin": b"VANILLA", "textures/dlc_thing.ddsc": b"V2"},
                             {"textures/dlc_thing.ddsc": ["dlc_win64/mech_land_assault/arc/game3.tab"]})

    def mod(self, name, files, meta=None):
        for rel, data in files.items():
            put(os.path.join(self.sm, name), rel, data)
        if meta is not None:
            put(os.path.join(self.sm, name), "mod.json", json.dumps(meta).encode())

    def profile(self, name, mods, picks=None):
        core.save_profile(self.lay, name, {"mods": mods, "picks": picks or {}})

    def merge(self, prof="p"):
        return core.merge(self.lay, prof, self.v, log=QUIET)

    def entry(self, r, path):
        return next(e for e in r["paths"] if e["path"].lower() == path)

    def toy(self):
        self.mod("a", {"a_only.bin": b"A1", "shared/x.bin": b"A-x", "shared/same.bin": b"SAME", "shared/vanilla.bin": b"A-v"})
        self.mod("b", {"b_only.bin": b"B1", "shared/x.bin": b"B-x", "shared/same.bin": b"SAME", "shared/vanilla.bin": b"VANILLA"})


class TestMerge(Root):
    def test_disjoint_overlap_order(self):
        self.toy()
        self.profile("p", ["a", "b"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        st = tree(self.lay.staging("p"))
        self.assertEqual(sorted(st), ["a_only.bin", "b_only.bin", "shared/same.bin", "shared/vanilla.bin", "shared/x.bin"])
        e = self.entry(r, "shared/x.bin")
        self.assertEqual((e["case"], e["winner"], e["how"]), ("whole-file", "b", "order"))
        self.assertEqual(e["conflicts"][0]["unit"], "*")
        self.assertEqual(st["shared/x.bin"], hashlib.sha1(b"B-x").hexdigest())
        self.assertEqual(self.entry(r, "shared/same.bin")["case"], "identical")
        self.assertEqual(self.entry(r, "a_only.bin")["how"], "only")
        # b's vanilla.bin equals vanilla: no change, so a's edit wins although b is later
        e = self.entry(r, "shared/vanilla.bin")
        self.assertEqual((e["winner"], e["how"], e["conflicts"]), ("a", "vanilla-equal", []))
        self.assertEqual(st["shared/vanilla.bin"], hashlib.sha1(b"A-v").hexdigest())
        # reversed order flips the order-decided conflict only
        self.profile("q", ["b", "a"])
        r2 = self.merge("q")
        self.assertEqual(self.entry(r2, "shared/x.bin")["winner"], "a")
        self.assertEqual(self.entry(r2, "shared/vanilla.bin")["winner"], "a")
        self.assertIn("shared/x.bin", core.render(r, True))

    def test_pick_and_stale_pick(self):
        self.toy()
        self.profile("p", ["a", "b"], {"shared/x.bin": "a", "nothing/here.bin": "a", "shared/same.bin": "zzz"})
        r = self.merge()
        e = self.entry(r, "shared/x.bin")
        self.assertEqual((e["winner"], e["how"]), ("a", "pick"))
        self.assertEqual(e["conflicts"][0]["how"], "pick")
        self.assertEqual(tree(self.lay.staging("p"))["shared/x.bin"], hashlib.sha1(b"A-x").hexdigest())
        self.assertTrue(any("nothing/here.bin" in w for w in r["warnings"]))
        self.assertTrue(any("stale pick" in w for w in r["warnings"]))

    def test_missing_mod_and_failed_checks(self):
        self.toy()
        self.mod("bad", {"z.bin": b"z"}, {"checks": "failed"})
        self.profile("p", ["a", "ghost", "bad"])
        r = self.merge()
        self.assertTrue(any("ghost" in e for e in r["errors"]))
        self.assertTrue(any("bad" in e and "checks" in e for e in r["errors"]))
        self.assertFalse(os.path.exists(self.lay.staging("p")))

    def test_mod_root_and_ignores(self):
        self.mod("wrapped", {"dropzone/textures/t.ddsc": b"T", "readme.txt": b"hi"}, {"name": "Wrapped", "version": "1.2"})
        self.mod("plain", {"textures/u.ddsc": b"U", "README.md": b"x", "notes/keep.txt": b"k", "docs/skip.pdf": b"p"},
                 {"ignore": ["docs/*"]})
        self.profile("p", ["wrapped", "plain"])
        self.merge()
        self.assertEqual(sorted(tree(self.lay.staging("p"))), ["notes/keep.txt", "textures/t.ddsc", "textures/u.ddsc"])

    def test_case_insensitive_paths(self):
        self.mod("a", {"Textures/Foo.ddsc": b"A"})
        self.mod("b", {"textures/foo.ddsc": b"B"})
        self.profile("p", ["a", "b"])
        r = self.merge()
        self.assertEqual(len(r["paths"]), 1)
        e = r["paths"][0]
        self.assertEqual((e["winner"], e["path"]), ("b", "textures/foo.ddsc"))
        self.assertTrue(any("spelled differently" in n for n in e["notes"]))

    def test_dlc_warning(self):
        self.mod("a", {"textures/dlc_thing.ddsc": b"MOD"})
        self.profile("p", ["a"])
        r = self.merge()
        self.assertTrue(any("DLC" in w for w in r["warnings"]))
        put(self.root, "jc3mod.ini", b"[dropzone]\n; comment\nover_dlc=1\npriority=100\n")
        r = self.merge()
        self.assertFalse(any("DLC" in w for w in r["warnings"]))
        self.assertEqual(self.entry(r, "textures/dlc_thing.ddsc")["dlc"], ["dlc_win64/mech_land_assault/arc/game3.tab"])

    def test_never_reads_dropzone(self):
        self.toy()
        self.profile("p", ["a", "b"])
        self.merge()
        before = tree(self.lay.staging("p"))
        put(self.lay.dropzone, "shared/x.bin", b"GARBAGE")
        put(self.lay.dropzone, "a_only.bin", b"GARBAGE")
        put(self.lay.dropzone, "extra.bin", b"GARBAGE")
        shutil.rmtree(self.lay.state)                 # no cache either: a cold merge
        self.merge()
        self.assertEqual(tree(self.lay.staging("p")), before)

    def test_cache_reuse(self):
        self.toy()
        self.profile("p", ["a", "b"])
        r1 = self.merge()
        self.assertEqual((r1["stats"]["computed"], r1["stats"]["cached"]), (2, 0))      # x.bin and vanilla.bin
        reads = self.v.reads
        r2 = self.merge()
        self.assertEqual((r2["stats"]["computed"], r2["stats"]["cached"]), (0, 2))
        self.assertEqual(r2["stats"]["staged_copied"], 0)
        self.assertEqual(self.v.reads, reads)                                           # no vanilla read on a rerun
        self.assertEqual([e["sha1"] for e in r1["paths"]], [e["sha1"] for e in r2["paths"]])
        put(os.path.join(self.sm, "b"), "shared/x.bin", b"B-x2")
        r3 = self.merge()
        self.assertEqual((r3["stats"]["computed"], r3["stats"]["cached"]), (1, 1))
        self.assertEqual(r3["stats"]["staged_copied"], 1)
        self.assertEqual(tree(self.lay.staging("p"))["shared/x.bin"], hashlib.sha1(b"B-x2").hexdigest())
        # a stray file in staging is removed; a deleted mod file leaves staging
        put(self.lay.staging("p"), "stray.bin", b"s")
        os.remove(os.path.join(self.sm, "a", "a_only.bin"))
        self.merge()
        self.assertNotIn("stray.bin", tree(self.lay.staging("p")))
        self.assertNotIn("a_only.bin", tree(self.lay.staging("p")))


class LineAdapter(adapters.Adapter):
    """Toy adapter for the interface test: '*.cfg' files of 'key=value' lines, merged per key."""
    name, version = "toy-cfg", 1

    def claims(self, path):
        return path.endswith(".cfg")

    def merge(self, path, vanilla, inputs, picks):
        def parse(b):
            if b.startswith(b"BROKEN"):
                raise adapters.CannotMerge("not a cfg")
            return dict(line.split("=", 1) for line in b.decode().splitlines() if line)
        base = parse(vanilla or b"")
        out, conflicts, setby = dict(base), [], {}
        for mod, data in inputs:
            for k, val in parse(data).items():
                if base.get(k) == val:
                    continue
                if k in setby and out[k] != val:
                    win = picks.get(k, mod)
                    conflicts.append(adapters.Conflict(k, {setby[k]: out[k], mod: val}, win, "pick" if k in picks else "order"))
                    if win != mod:
                        continue
                out[k], setby[k] = val, mod
        return adapters.Merged(data="".join("%s=%s\n" % kv for kv in sorted(out.items())).encode(), conflicts=conflicts)


class TestAdapterInterface(Root):
    def setUp(self):
        super().setUp()
        self.ad = adapters.register(LineAdapter())
        self.v.files["settings/t.cfg"] = b"a=1\nb=1\nc=1\n"

    def tearDown(self):
        adapters.unregister(self.ad)

    def test_three_way(self):
        self.mod("m1", {"settings/t.cfg": b"a=2\nb=1\nc=1\n"})
        self.mod("m2", {"settings/t.cfg": b"a=1\nb=3\nc=1\n"})
        self.mod("m3", {"settings/t.cfg": b"a=9\nb=1\nc=1\n"})
        self.profile("p", ["m1", "m2", "m3"], {"settings/t.cfg": {"a": "m1"}})
        r = self.merge()
        e = self.entry(r, "settings/t.cfg")
        self.assertEqual((e["case"], e["how"]), ("merge", "adapter:toy-cfg"))
        with open(os.path.join(self.lay.staging("p"), "settings", "t.cfg"), "rb") as f:
            self.assertEqual(f.read(), b"a=2\nb=3\nc=1\n")
        self.assertEqual([(c["unit"], c["winner"], c["how"]) for c in e["conflicts"]], [("a", "m1", "pick")])
        r2 = self.merge()
        self.assertEqual(r2["stats"]["cached"], 1)

    def test_fallback(self):
        self.mod("m1", {"settings/t.cfg": b"a=2\n"})
        self.mod("m2", {"settings/t.cfg": b"BROKEN"})
        self.profile("p", ["m1", "m2"])
        e = self.entry(self.merge(), "settings/t.cfg")
        self.assertEqual((e["case"], e["winner"]), ("whole-file", "m2"))
        self.assertTrue(any("could not merge" in n for n in e["notes"]))


def make_zip(path, entries, method=zipfile.ZIP_DEFLATED):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w", method) as z:
        for name, data in entries:
            if isinstance(data, zipfile.ZipInfo):
                z.writestr(data, b"x")
            else:
                z.writestr(name, data)


class TestZip(Root):
    def test_good_zip_is_a_mod(self):
        make_zip(os.path.join(self.sm, "zipped.zip"), [("zipped/mod.json", b'{"version": "3"}'),
                                                       ("zipped/textures/z.ddsc", b"Z"), ("zipped/readme.txt", b"r")])
        mods, problems = core.scan(self.lay)
        self.assertEqual(problems, [])
        self.assertEqual(mods["zipped"].meta.get("version"), "3")
        self.profile("p", ["zipped"])
        self.merge()
        self.assertEqual(sorted(tree(self.lay.staging("p"))), ["textures/z.ddsc"])

    def test_malicious_zips(self):
        link = zipfile.ZipInfo("textures/link")
        link.external_attr = (0o120777 << 16)
        cases = {
            "trav": [("../../evil.txt", b"x")],
            "trav2": [("textures/../../evil.txt", b"x")],
            "abs": [("/evil.txt", b"x")],
            "drive": [("C:/evil.txt", b"x")],
            "back": [("..\\evil.txt", b"x")],
            "device": [("textures/con.txt", b"x")],
            "stream": [("textures/a.ddsc:evil", b"x")],
            "dup": [("textures/A.ddsc", b"x"), ("textures/a.ddsc", b"y")],
            "symlink": [("textures/link", link)],
            "bomb": [("textures/zeros.bin", b"\0" * (64 << 20))],
        }
        for name, ents in cases.items():
            make_zip(os.path.join(self.sm, name + ".zip"), ents, zipfile.ZIP_BZIP2 if name == "bomb" else zipfile.ZIP_DEFLATED)
        mods, problems = core.scan(self.lay)
        self.assertEqual(mods, {})
        self.assertEqual(sorted(p.split(".zip")[0] for p in problems), sorted(cases))
        for p in problems:
            self.assertIn("rejected", p)
        # nothing was extracted, nothing escaped
        self.assertEqual(os.listdir(self.lay.zips) if os.path.isdir(self.lay.zips) else [], [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "evil.txt")))
        self.assertFalse(os.path.exists(os.path.join(BASE, "evil.txt")))
        self.profile("p", ["trav"])
        r = self.merge()
        self.assertTrue(any("trav" in e and "traversal" in e for e in r["errors"]))

    def test_size_limits(self):
        z = os.path.join(self.root, "big.zip")
        make_zip(z, [("a.bin", os.urandom(4096)), ("b.bin", os.urandom(4096))])
        with self.assertRaises(zipin.UnsafeZip):
            zipin.extract(z, os.path.join(self.root, "x1"), {"max_file": 1000})
        with self.assertRaises(zipin.UnsafeZip):
            zipin.extract(z, os.path.join(self.root, "x2"), {"max_total": 6000})
        with self.assertRaises(zipin.UnsafeZip):
            zipin.extract(z, os.path.join(self.root, "x3"), {"max_entries": 1})
        self.assertFalse(any(n.startswith("x") for n in os.listdir(self.root)))
        self.assertEqual(zipin.extract(z, os.path.join(self.root, "ok")), 2)

    def test_zip_changes_reextract(self):
        zp = os.path.join(self.sm, "zz.zip")
        make_zip(zp, [("textures/z.ddsc", b"1")])
        core.scan(self.lay)
        make_zip(zp, [("textures/z.ddsc", b"2")])
        mods, _ = core.scan(self.lay)
        self.assertEqual(len(os.listdir(self.lay.zips)), 1)
        with open(mods["zz"].files()["textures/z.ddsc"][1], "rb") as f:
            self.assertEqual(f.read(), b"2")


class TestInstall(Root):
    def test_install_switches_over_dlc_on(self):
        """A DLC-shipped path (the project location index is one) needs over_dlc=1: install writes that one line, nothing else."""
        self.mod("a", {"textures/dlc_thing.ddsc": b"MOD"})
        self.profile("p", ["a"])
        ini = os.path.join(self.root, "jc3mod.ini")
        before = b"[other]\r\nx=1 ; keep\r\n[dropzone]\r\n; comment\r\nover_dlc=0 ; why\r\npriority=100\r\n"
        put(self.root, "jc3mod.ini", before)
        lines = []
        install.install(self.lay, "p", self.v, log=lines.append)
        with open(ini, "rb") as f:
            self.assertEqual(f.read(), before.replace(b"over_dlc=0 ; why", b"over_dlc=1 ; why"))
        self.assertTrue(any("over_dlc=1 written" in l for l in lines))
        self.assertIs(core.over_dlc(self.lay), True)
        lines.clear()
        install.install(self.lay, "p", self.v, log=lines.append)          # already on: untouched, no note
        self.assertFalse(any("over_dlc=1 written" in l for l in lines))

    def test_install_leaves_ini_without_dlc_paths(self):
        self.toy()
        self.profile("p", ["a", "b"])
        put(self.root, "jc3mod.ini", b"[dropzone]\nover_dlc=0\n")
        install.install(self.lay, "p", self.v, log=QUIET)
        with open(os.path.join(self.root, "jc3mod.ini"), "rb") as f:
            self.assertEqual(f.read(), b"[dropzone]\nover_dlc=0\n")

    def test_install_respects_dropzone_disabled(self):
        self.mod("a", {"textures/dlc_thing.ddsc": b"MOD"})
        self.profile("p", ["a"])
        put(self.root, "jc3mod.ini", b"[dropzone]\nenabled=0\nover_dlc=0\n")
        lines = []
        install.install(self.lay, "p", self.v, log=lines.append)
        with open(os.path.join(self.root, "jc3mod.ini"), "rb") as f:
            self.assertEqual(f.read(), b"[dropzone]\nenabled=0\nover_dlc=0\n")
        self.assertTrue(any("enabled=0" in l for l in lines))

    def test_with_over_dlc(self):
        self.assertEqual(core.with_over_dlc("[dropzone]\npriority=100\n"), "[dropzone]\nover_dlc=1\npriority=100\n")
        self.assertEqual(core.with_over_dlc("[a]\r\nk=1\r\n"), "[a]\r\nk=1\r\n\r\n[dropzone]\r\nover_dlc=1\r\n")
        self.assertEqual(core.with_over_dlc("[a]\nover_dlc=0\n[dropzone]\nover_dlc = 0\n"),
                         "[a]\nover_dlc=0\n[dropzone]\nover_dlc = 1\n")       # only the [dropzone] key
        self.assertEqual(core.with_over_dlc(""), "[dropzone]\nover_dlc=1\n")

    def test_install_unmanaged_backup_rollback(self):
        self.toy()
        self.profile("p", ["a", "b"])
        self.profile("only_a", ["a"])
        put(self.lay.dropzone, "user/handmade.bin", b"H")            # unmanaged, no mod ships it
        put(self.lay.dropzone, "a_only.bin", b"A1")                  # unmanaged, identical to the merge -> adopted
        put(self.lay.dropzone, "shared/x.bin", b"OLD")               # unmanaged, differs -> needs agreement
        original = tree(self.lay.dropzone)
        with self.assertRaises(core.MergeError):
            install.install(self.lay, "p", self.v, log=QUIET)
        self.assertEqual(tree(self.lay.dropzone), original)
        p = install.install(self.lay, "p", self.v, dry_run=True, log=QUIET)
        self.assertEqual((p["adopt"], p["unmanaged_conflict"], p["unmanaged_extra"]),
                         (["a_only.bin"], ["shared/x.bin"], ["user/handmade.bin"]))
        install.install(self.lay, "p", self.v, move_unmanaged=True, log=QUIET)
        self.assertEqual(tree(self.lay.dropzone), tree(self.lay.staging("p")))
        um = os.listdir(self.lay.unmanaged)
        self.assertEqual(len(um), 1)
        self.assertEqual(sorted(tree(os.path.join(self.lay.unmanaged, um[0]))), ["shared/x.bin", "user/handmade.bin"])
        self.assertEqual(install.status(self.lay, log=QUIET), 0)
        after_p = tree(self.lay.dropzone)
        # second install with fewer mods: b's files go, x.bin changes; one backup generation
        install.install(self.lay, "only_a", self.v, log=QUIET)
        self.assertEqual(tree(self.lay.dropzone), tree(self.lay.staging("only_a")))
        self.assertFalse(os.path.exists(os.path.join(self.lay.dropzone, "b_only.bin")))
        install.rollback(self.lay, log=QUIET)
        self.assertEqual(tree(self.lay.dropzone), after_p)
        self.assertEqual(core.rj(self.lay.record)["profile"], "p")
        with self.assertRaises(core.MergeError):                     # the generation is used up
            install.rollback(self.lay, log=QUIET)

    def test_rollback_first_install_restores_unmanaged(self):
        self.toy()
        self.profile("p", ["a", "b"])
        put(self.lay.dropzone, "user/handmade.bin", b"H")
        put(self.lay.dropzone, "shared/x.bin", b"OLD")
        original = tree(self.lay.dropzone)
        install.install(self.lay, "p", self.v, move_unmanaged=True, log=QUIET)
        install.rollback(self.lay, log=QUIET)
        self.assertEqual(tree(self.lay.dropzone), original)
        self.assertFalse(os.path.exists(self.lay.record))
        self.assertEqual(os.listdir(self.lay.unmanaged) if os.path.isdir(self.lay.unmanaged) else [], [])

    def test_hand_edit_needs_force(self):
        self.toy()
        self.profile("p", ["a", "b"])
        install.install(self.lay, "p", self.v, log=QUIET)
        put(self.lay.dropzone, "b_only.bin", b"edited")
        self.assertEqual(install.status(self.lay, log=QUIET), 2)
        with self.assertRaises(core.MergeError):
            install.install(self.lay, "p", self.v, log=QUIET)
        install.install(self.lay, "p", self.v, force=True, log=QUIET)
        self.assertEqual(tree(self.lay.dropzone), tree(self.lay.staging("p")))
        with open(os.path.join(self.lay.backup, "files", "b_only.bin"), "rb") as f:
            self.assertEqual(f.read(), b"edited")

    def test_failure_mid_install_rolls_back(self):
        self.toy()
        self.profile("p", ["a", "b"])
        self.profile("only_a", ["a"])
        install.install(self.lay, "p", self.v, log=QUIET)
        before = tree(self.lay.dropzone)
        real = install._apply
        n = [0]

        def flaky(*a):
            n[0] += 1
            if n[0] == 2:
                raise OSError("disk full (simulated)")
            return real(*a)
        install._apply = flaky
        try:
            with self.assertRaises(OSError):
                install.install(self.lay, "only_a", self.v, log=QUIET)
        finally:
            install._apply = real
        self.assertEqual(tree(self.lay.dropzone), before)
        self.assertFalse(os.path.exists(self.lay.journal))
        self.assertEqual(core.rj(self.lay.record)["profile"], "p")

    def test_crash_leaves_journal_then_rollback(self):
        self.toy()
        self.profile("p", ["a", "b"])
        self.profile("only_a", ["a"])
        install.install(self.lay, "p", self.v, log=QUIET)
        before = tree(self.lay.dropzone)
        real_apply, real_undo = install._apply, install._undo
        n = [0]

        def crash(*a):
            n[0] += 1
            if n[0] == 2:
                raise OSError("power cut (simulated)")
            return real_apply(*a)

        def undo_dies(*a, **k):
            raise KeyboardInterrupt("process killed (simulated)")
        install._apply, install._undo = crash, undo_dies
        try:
            with self.assertRaises(KeyboardInterrupt):
                install.install(self.lay, "only_a", self.v, log=QUIET)
        finally:
            install._apply, install._undo = real_apply, real_undo
        self.assertTrue(os.path.exists(self.lay.journal))
        self.assertNotEqual(tree(self.lay.dropzone), before)
        with self.assertRaises(core.MergeError):                     # refuses until rolled back
            install.install(self.lay, "p", self.v, log=QUIET)
        install.rollback(self.lay, log=QUIET)
        self.assertEqual(tree(self.lay.dropzone), before)
        self.assertEqual(core.rj(self.lay.record)["profile"], "p")
        install.install(self.lay, "only_a", self.v, log=QUIET)
        self.assertEqual(tree(self.lay.dropzone), tree(self.lay.staging("only_a")))


class TestLayout(unittest.TestCase):
    def test_nested_folders_refused(self):
        r = os.path.join(BASE, "nested")
        with self.assertRaises(core.MergeError):
            core.Layout(r, dropzone=os.path.join(r, "special-mods", "dz"))
        with self.assertRaises(core.MergeError):
            core.Layout(r, mods=os.path.join(r, "dropzone", "mods"))


@unittest.skipUnless(os.path.isdir(os.path.join(ISLAND, "out")) and os.path.exists(DB), "needs the island build + assets.db")
class TestIsland(Root):
    """One-mod profile = today's island build: staging and an install reproduce it byte for byte (real vanilla db)."""

    def test_island_byte_identical(self):
        shutil.copytree(os.path.join(ISLAND, "out"), os.path.join(self.sm, "hm_island"))
        put(self.root, "jc3mod.ini", b"[dropzone]\nover_dlc=1\n")
        self.profile("island", ["hm_island"])
        v = Vanilla(DB)
        self.addCleanup(v.close)
        r = core.merge(self.lay, "island", v, log=QUIET)
        self.assertEqual(r["errors"], [])
        src = tree(os.path.join(ISLAND, "out"))
        self.assertEqual(len(src), 206)
        self.assertEqual(tree(self.lay.staging("island")), src)
        self.assertEqual(r["stats"]["copy"], 206)
        self.assertFalse(any("DLC" in w for w in r["warnings"]))
        with open(os.path.join(ISLAND, "manifest.json")) as f:
            man = json.load(f)["files"]
        self.assertEqual({k.lower(): v["sha1"] for k, v in man.items()}, src)
        install.install(self.lay, "island", v, log=QUIET, report=r)
        self.assertEqual(tree(self.lay.dropzone), src)
        rec = os.path.join(WS, "build", "dropzone_manifest.json")
        if os.path.exists(rec):                                  # what the real dropzone holds today (build.py record)
            with open(rec) as f:
                self.assertEqual({k.lower(): v["sha1"] for k, v in json.load(f)["files"].items()}, src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
