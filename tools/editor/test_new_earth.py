"""Tests of tools/editor/new_earth.py (File > New Earth project...: the window choice and a project of a window's cells).

    python -E -P tools/editor/test_new_earth.py          (from workspace/)

The planning tests need nothing; the creating tests need the generated Europe cells (build/earth/europe65/cells) and write only below a temp folder.
They never create the whole window (that is a 4.3 GB file): a block of 2 x 2 cells (8 km, 67 MB) is the biggest.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import new_earth as ne  # noqa: E402
import earth_import as ei  # noqa: E402
import jc3proj as jp  # noqa: E402

HAVE = os.path.isfile(os.path.join(WS, "build", "earth", "europe65", "cells", "4_9.npy"))


class Planning(unittest.TestCase):
    def test_windows(self):
        w = {x["id"]: x for x in ne.windows()}
        self.assertFalse(w["world"]["available"])
        self.assertIn("not generated", w["world"]["why"])
        self.assertEqual((w["europe65"]["cells"], w["europe65"]["size"], w["europe65"]["origin"]), (16, 65536.0, [-27648.0, -39936.0]))
        self.assertEqual(w["europe65"]["available"], w["europe65"]["have"] > 0)

    def test_windows_without_data(self):
        with tempfile.TemporaryDirectory() as t:
            w = {x["id"]: x for x in ne.windows(t)}
            self.assertFalse(w["europe65"]["available"])
            self.assertIn("not generated", w["europe65"]["why"])
            with self.assertRaises(ne.NewEarthError):
                ne.plan("europe65", "all", t)

    def test_parse_cells(self):
        win = {"cells": 16}
        self.assertEqual(ne.parse_cells("all", win), (0, 0, 16, 16))
        self.assertEqual(ne.parse_cells("4,9,2,2", win), (4, 9, 2, 2))
        for bad in ("4,9,2", "a,b,c,d", "15,0,2,1", "0,0,0,1", "-1,0,1,1", "0,16,1,1", "0,0,17,1"):
            with self.assertRaises(ne.NewEarthError, msg=bad):
                ne.parse_cells(bad, win)

    @unittest.skipUnless(HAVE, "no Europe cells")
    def test_plan(self):
        p = ne.plan("europe65", "4,9,2,2")
        self.assertEqual((p["cells"], p["origin"], p["extent_km"], p["missing"], p["whole_window"]), ([4, 9, 2, 2], [-11264.0, -3072.0], [8.192, 8.192], [], False))
        self.assertEqual(p["heightmap_bytes"], 4097 * 4097 * 4)
        whole = ne.plan("europe65", "all")
        self.assertTrue(whole["whole_window"])
        self.assertEqual(whole["heightmap_bytes"], 32769 * 32769 * 4)                           # 4.29 GB: why the dialog says so before it starts
        self.assertEqual(whole["origin"], [-27648.0, -39936.0])
        self.assertEqual(ne.plan("europe65", "5,10,1,1")["origin"], [-7168.0, 1024.0])         # Paris' cell x5 z10
        with self.assertRaises(ne.NewEarthError):
            ne.plan("world", "all")
        with self.assertRaises(ne.NewEarthError):
            ne.plan("atlantis", "all")


@unittest.skipUnless(HAVE, "no Europe cells")
class Creating(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="new_earth_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_refusals(self):
        for bad in ("", "Paris", "1abc", "a b", "a-b"):
            with self.assertRaises(ne.NewEarthError, msg=bad):
                ne.create(bad, "europe65", "5,10,1,1", self.tmp)
        with self.assertRaises(ne.NewEarthError):
            ne.create("ok", "world", "all", self.tmp)
        with self.assertRaises(ne.NewEarthError):
            ne.create("ok", "europe65", "15,15,2,2", self.tmp)
        os.makedirs(os.path.join(self.tmp, "taken.jc3proj"))
        with self.assertRaises(ne.NewEarthError) as cm:
            ne.create("taken", "europe65", "5,10,1,1", self.tmp)
        self.assertIn("already exists", str(cm.exception))
        self.assertEqual(os.listdir(os.path.join(self.tmp, "taken.jc3proj")), [])          # an existing folder is never cleared
        self.assertEqual(sorted(os.listdir(self.tmp)), ["taken.jc3proj"])

    def test_london_and_paris_window(self):
        pdir = ne.create("london_paris", "europe65", "4,9,2,2", self.tmp)
        self.assertEqual(os.path.basename(pdir), "london_paris.jc3proj")
        proj = jp.Project(pdir)
        self.assertEqual((proj.world["size"], proj.world["origin"]), (65536, [-27648, -39936]))      # Europe's world: the generated regions and capitals fit
        lay = proj.layers[0]
        self.assertEqual((lay["origin"], lay["terrain"]["cells"], lay["terrain"]["beach"], "climate" in lay["terrain"]), ([-11264.0, -3072.0], [2, 2], "coast", True))
        import numpy as np
        hm = np.load(os.path.join(pdir, "layers", "earth", "heightmap.npy"), mmap_mode="r")
        self.assertEqual(hm.shape, (4097, 4097))
        self.assertEqual(jp.validate(proj), [])
        with open(os.path.join(pdir, "project.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["build"]["out"], "build/london_paris")
        # the sources fit this world: London and Paris are inside the layer, the countries are mostly not (a warning, not an error)
        info = ei.sources_for_world(proj.world)
        self.assertIn("europe65", [s["profile"] for s in info])
        s = ei.import_earth(pdir, dry_run=True, regions="default", capitals="default", cities=["london", "paris"])
        self.assertEqual(s["errors"], [])
        self.assertEqual({k: v["added"] for k, v in s["kinds"].items() if k in ("group", "settlement")}, {"group": 2, "settlement": 2})
        self.assertEqual([w for w in s["warnings"] if "outside" in w][:1] != [], True)


if __name__ == "__main__":
    unittest.main()
