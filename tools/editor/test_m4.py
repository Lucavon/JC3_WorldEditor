"""M4: editor install through the mod merger (mergeinstall.py). Stand-in roots in temp folders, no vanilla (`--vanilla-db none`),
no game, no real dropzone / special-mods.   python -m unittest tools.editor.test_m4"""
import hashlib
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mergeinstall  # noqa: E402


def make_build(root, project, files, checks="passed"):
    out = os.path.join(root, "out")
    man = {}
    for rel, data in files.items():
        p = os.path.join(out, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(data)
        man[rel] = {"sha1": hashlib.sha1(data).hexdigest(), "size": len(data), "step": "t"}
    json.dump({"schema": 1, "project": project, "origin": [0, 0], "cells": ["12_00_00"], "checks": checks, "files": man},
              open(os.path.join(root, "manifest.json"), "w"))
    return root


def tree(d):
    o = {}
    for b, _, fs in os.walk(d):
        for f in fs:
            o[os.path.relpath(os.path.join(b, f), d).replace("\\", "/")] = open(os.path.join(b, f), "rb").read()
    return o


class InstallViaMerger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.dz = os.path.join(t, "stand", "dropzone")
        os.makedirs(self.dz)
        self.mods = os.path.join(t, "stand", "special-mods")
        self.a = make_build(os.path.join(t, "a"), "isle_a", {"locations/a/x.bin": b"AAA", "textures/ui/shared.ddsc": b"same"})
        self.b = make_build(os.path.join(t, "b"), "isle_b", {"locations/b/y.bin": b"BBB", "textures/ui/shared.ddsc": b"same"})
        self.kw = dict(dz=self.dz, vanilla_db="none", log=lambda s: None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_publish_install_uninstall(self):
        mergeinstall.install(self.a, **self.kw)
        mj = json.load(open(os.path.join(self.mods, "isle_a", "mod.json")))
        self.assertEqual((mj["checks"], mj["project"]), ("passed", "isle_a"))
        self.assertEqual(json.load(open(os.path.join(self.mods, "profiles", "editor.json")))["mods"], ["isle_a"])
        only_a = tree(self.dz)
        self.assertEqual(sorted(only_a), ["locations/a/x.bin", "textures/ui/shared.ddsc"])
        mergeinstall.install(self.b, **self.kw)
        both = tree(self.dz)
        self.assertEqual(sorted(both), ["locations/a/x.bin", "locations/b/y.bin", "textures/ui/shared.ddsc"])
        self.assertEqual(json.load(open(os.path.join(self.mods, "profiles", "editor.json")))["mods"], ["isle_a", "isle_b"])
        mergeinstall.uninstall("isle_b", **self.kw)
        self.assertEqual(tree(self.dz), only_a)
        self.assertTrue(os.path.isdir(os.path.join(self.mods, "isle_b")))          # the published mod stays
        mergeinstall.install(self.b, **self.kw)                                     # re-adds at the end
        self.assertEqual(tree(self.dz), both)

    def test_first_install_adopts_identical_files(self):
        for rel, data in tree(os.path.join(self.a, "out")).items():
            p = os.path.join(self.dz, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "wb").write(data)
        lines = []
        mergeinstall.install(self.a, dz=self.dz, vanilla_db="none", log=lines.append)
        self.assertTrue(any("0 ops" in s for s in lines), lines)

    def test_republish_replaces_atomically_and_drops_files(self):
        mergeinstall.install(self.a, **self.kw)
        a2 = make_build(os.path.join(self.tmp.name, "a2"), "isle_a", {"locations/a/x.bin": b"AAA2"})
        mergeinstall.install(a2, **self.kw)
        self.assertEqual(tree(self.dz), {"locations/a/x.bin": b"AAA2"})
        self.assertEqual(sorted(tree(os.path.join(self.mods, "isle_a"))), ["locations/a/x.bin", "mod.json"])
        self.assertFalse([n for n in os.listdir(self.mods) if n.startswith(".")])       # no .new / .old left

    def test_failed_checks_and_tampered_build_are_refused(self):
        bad = make_build(os.path.join(self.tmp.name, "bad"), "isle_bad", {"x/y.bin": b"1"}, checks="failed")
        with self.assertRaises(SystemExit):
            mergeinstall.install(bad, **self.kw)
        self.assertFalse(os.path.exists(os.path.join(self.mods, "isle_bad")))
        open(os.path.join(self.a, "out", "locations", "a", "x.bin"), "wb").write(b"changed")
        with self.assertRaises(SystemExit):
            mergeinstall.install(self.a, **self.kw)

    def test_refused_install_changes_nothing(self):
        mergeinstall.install(self.a, **self.kw)
        open(os.path.join(self.dz, "locations", "a", "x.bin"), "wb").write(b"by hand")
        before_mod = tree(os.path.join(self.mods, "isle_a"))
        with self.assertRaises(SystemExit):
            mergeinstall.install(self.b, **self.kw)
        self.assertEqual(tree(os.path.join(self.mods, "isle_a")), before_mod)
        self.assertFalse(os.path.exists(os.path.join(self.mods, "isle_b")))
        self.assertEqual(json.load(open(os.path.join(self.mods, "profiles", "editor.json")))["mods"], ["isle_a"])
        mergeinstall.install(self.b, force=True, **self.kw)
        self.assertEqual(tree(self.dz)["locations/a/x.bin"], b"AAA")

    def test_dry_run_undoes_publish_and_profile(self):
        mergeinstall.install(self.a, dry=True, **self.kw)
        self.assertFalse(os.path.exists(os.path.join(self.mods, "isle_a")))
        self.assertFalse(os.path.exists(os.path.join(self.mods, "profiles", "editor.json")))
        self.assertEqual(os.listdir(self.dz), [])

    def test_other_profile_and_records(self):
        lines = []
        mergeinstall.install(self.a, profile="work", dz=self.dz, vanilla_db="none", log=lines.append)
        self.assertTrue(os.path.exists(os.path.join(self.mods, "profiles", "work.json")))
        mergeinstall.records("work", dz=self.dz, log=lines.append)
        self.assertTrue(any("isle_a" in s and "2 files" in s for s in lines), lines)

    def test_merge_view_leaves_the_project_out(self):
        mergeinstall.install(self.a, **self.kw)
        mergeinstall.install(self.b, **self.kw)
        st = mergeinstall.view("isle_b", dz=self.dz, vanilla_db="none", log=lambda s: None)
        self.assertEqual(sorted(tree(st)), ["locations/a/x.bin", "textures/ui/shared.ddsc"])
        self.assertEqual(sorted(tree(self.dz)), ["locations/a/x.bin", "locations/b/y.bin", "textures/ui/shared.ddsc"])  # dropzone untouched


if __name__ == "__main__":
    unittest.main()
