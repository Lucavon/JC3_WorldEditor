"""F1a tests of the editor's height-source helper (tools/editor/heightsrc.py export; docs/brush-design.md §3.6).
From workspace/:  python -m unittest tools.editor.test_f1 -v

Covers: the arrays' grid and orientation (row 0 = Z min) against terrain_gen's own heightfield, the bake's composite rule
reproduced from source + floor (+ a sculpt delta), caching by key (json rewritten, arrays kept), errors as JSON. Writes only
build/f1_test/ (and, for the world-corner cases, build/f1_test/world/).
"""
import json
import os
import shutil
import subprocess
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import heightsrc  # noqa: E402
import terrain_gen as tg  # noqa: E402
import terrain_sites  # noqa: E402
import worldlayout  # noqa: E402

TMP = os.path.join(WS, "build", "f1_test", "py")
ISLAND = os.path.join(WS, "projects", "hm_island.jc3proj")
LID = "lyr_e5baced1cc46"
X0, Z0 = -12288.0, 4096.0


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)
        cls.r = heightsrc.export(ISLAND, os.path.join(TMP, "build"))
        cls.src = np.load(cls.r["layers"][LID]["source"])
        cls.floor = np.load(cls.r["layers"][LID]["floor"])
        cls.meta = json.load(open(cls.r["layers"][LID]["meta"]))

    def test_grid(self):
        self.assertTrue(self.r["ok"], self.r)
        self.assertEqual((self.src.shape, self.src.dtype, self.floor.shape), ((2049, 2049), np.float32, (2049, 2049)))
        self.assertEqual((self.meta["origin"], self.meta["cells"], self.meta["step"], self.meta["row0"]), ([X0, Z0], [1, 1], 2.0, "zmin"))

    def test_matches_the_bake_source(self):
        """Node (r, c) = world (X0 + 2c, Z0 + 2r): the composite of source + floor is terrain_sites.source() (the bake's H)."""
        H = terrain_sites.source(os.path.join(ISLAND, "layers", "island", "heightmap.png"), 1, 5)
        rc = np.array([[0, 0], [100, 1500], [1024, 1024], [1800, 300], [2048, 2048], [1500, 900]])
        x, z = X0 + 2.0 * rc[:, 1], Z0 + 2.0 * rc[:, 0]
        s, b = self.src[rc[:, 0], rc[:, 1]].astype(float), self.floor[rc[:, 0], rc[:, 1]].astype(float)
        edge = np.minimum.reduce([x - X0, X0 + 4096 - x, z - Z0, Z0 + 4096 - z])
        y = b + (np.maximum(s, b) - b) * tg.smoothstep(0, 250, edge)
        np.testing.assert_allclose(y + tg.SEA, H(x, z), atol=2e-3)              # float32 arrays
        self.assertGreater(self.src.max(), 600.0)                                # the mountain is in it, not flipped away
        r, c = np.unravel_index(np.argmax(self.src), self.src.shape)
        self.assertAlmostEqual(float(H(np.array([X0 + 2.0 * c]), np.array([Z0 + 2.0 * r]))[0]) - tg.SEA, float(self.src.max()), delta=0.01)

    def test_with_sculpt(self):
        """The same composite with a delta = the bake's heightfield with a sculpt tile."""
        sd = os.path.join(TMP, "sculpt")
        os.makedirs(sd, exist_ok=True)
        np.save(os.path.join(sd, "3_3.npy"), np.full((256, 256), 25.0, np.float32))
        H = terrain_sites.source(os.path.join(ISLAND, "layers", "island", "heightmap.png"), 1, 5, sculpt=sd)
        r, c = 3 * 256 + 100, 3 * 256 + 50
        x, z = np.array([X0 + 2.0 * c]), np.array([Z0 + 2.0 * r])
        y = max(float(self.src[r, c]) + 25.0, float(self.floor[r, c]))
        self.assertAlmostEqual(float(H(x, z)[0]) - tg.SEA, y, delta=2e-3)

    def test_cache_and_cli(self):
        out = os.path.join(TMP, "build")
        p = subprocess.run([sys.executable, os.path.join(HERE, "heightsrc.py"), "export", ISLAND, "--out", out, "--json"],
                           capture_output=True, text=True, cwd=WS)
        j = json.loads(p.stdout.strip().splitlines()[0])
        self.assertEqual(p.returncode, 0)
        self.assertTrue(j["layers"][LID]["cached"])
        self.assertFalse(heightsrc.export(ISLAND, out, force=True)["layers"][LID]["cached"])

    def test_errors(self):
        d = os.path.join(TMP, "bad.jc3proj")
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(ISLAND, d)
        lj = os.path.join(d, "layers", "island", "layer.json")
        layer = json.load(open(lj))
        layer["terrain"]["base"] = "vanilla"
        json.dump(layer, open(lj, "w"))
        r = heightsrc.export(d, os.path.join(TMP, "badbuild"))
        self.assertFalse(r["ok"])
        self.assertIn("needs one build first", r["errors"][0])


EUROPE = {"size": 65536, "origin": [-27648, -39936], "maps": [-32768, -40960, 65536], "pda_size": 65536}
CASES = [                 # (label, project world, layer origin, the layout the process starts with)
    ("no world in the project (vanilla)", None, (-16384 + 4096 * 3, -16384 + 4096 * 5), None),
    ("an own world on the vanilla grid", {"size": 40960, "origin": [-20480, -20480], "maps": [-20480, -20480, 40960], "pda_size": 40960}, (-20480 + 4096, -20480 + 8192), None),
    ("Europe's corner, an editor process (vanilla layout)", EUROPE, (-27648 + 4096 * 3, -39936 + 4096 * 5), None),
    ("Europe's corner, a process that has Europe's layout (build.py check)", EUROPE, (-27648 + 4096 * 3, -39936 + 4096 * 5), EUROPE),
]


def layout(w):
    if w:
        worldlayout.configure(w["size"], w["origin"], tuple(w["maps"]), w["pda_size"])
    else:
        worldlayout.configure()


class WorldCornerTests(unittest.TestCase):
    """The layer's cell is counted from the project's world corner (heightsrc VERSION 2). Before, the cell came from the vanilla corner: on Europe's corner a layer of up to 8 cells
    was exported from ground 1,024 m (a process with vanilla layout) or 12,288 m (Europe's layout) away from the file. A 2 x 2-cell layer with a ground that varies along both
    axes (a mirror, a shift or a swapped axis shows): the `_ground.npy` export is the file at every node, the `_source.npy` its mirror (row 0 = Z min)."""
    CELLS = (2, 2)

    def tearDown(self):
        worldlayout.configure()
        shutil.rmtree(os.path.join(TMP, "world"), ignore_errors=True)

    def project(self, world, origin):
        root = os.path.join(TMP, "world")
        shutil.rmtree(root, ignore_errors=True)
        pdir, ldir = os.path.join(root, "w.jc3proj"), os.path.join(root, "w.jc3proj", "layers", "e")
        os.makedirs(ldir)
        meta = {"format": "jc3proj", "schema": 1, "name": "w", "layers": ["e"], "build": {"out": "build/f1_test/world/bld", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"}}
        if world:
            meta["world"] = world
        with open(os.path.join(pdir, "project.json"), "w") as fh:
            json.dump(meta, fh)
        with open(os.path.join(ldir, "layer.json"), "w") as fh:
            json.dump({"id": "ly", "kind": "island", "name": "T", "origin": list(origin), "enabled": True, "entities": "entities.json",
                       "terrain": {"heightmap": "heightmap.npy", "bake_res": 2049, "cells": list(self.CELLS), "edge_fade": 0, "lower": True}}, fh)
        with open(os.path.join(ldir, "entities.json"), "w") as fh:
            json.dump({"entities": []}, fh)
        rows, cols = self.CELLS[1] * 2048 + 1, self.CELLS[0] * 2048 + 1
        v, u = np.meshgrid(np.arange(rows, dtype=float), np.arange(cols, dtype=float), indexing="ij")
        h = (20 + u * 0.03 + v * 0.011 + 25 * np.sin(u / 97.0) * np.cos(v / 61.0)).astype(np.float32)           # no symmetry along either axis
        np.save(os.path.join(ldir, "heightmap.npy"), h)
        return pdir, h

    def test_the_export_is_the_file(self):
        for label, world, origin, proc in CASES:
            with self.subTest(label):
                pdir, h = self.project(world, origin)
                layout(proc)
                r = heightsrc.export(pdir, out=os.path.join(TMP, "world", "out"), only="ly", force=True)
                self.assertTrue(r["ok"] and not r["errors"], r)
                e = r["layers"]["ly"]
                self.assertEqual(float(np.abs(np.load(e["ground"]).astype(np.float64) - h).max()), 0.0)             # row 0 = Z max like the file
                self.assertEqual(float(np.abs(np.load(e["source"]).astype(np.float64) - h[::-1]).max()), 0.0)       # row 0 = Z min
                if world:          # the export leaves the process with the project's layout (as a build process has it), not the one it started with
                    self.assertEqual((worldlayout.OX, worldlayout.OZ), tuple(world["origin"]))

    def test_the_key_carries_the_version(self):
        """An export made before the cell fix (VERSION 1) is made again: the version is part of the cache key."""
        pdir, _ = self.project(CASES[2][1], CASES[2][2])
        proj = heightsrc.jc3proj.Project(pdir)
        layer = proj.layers[0]
        now = heightsrc.key_of(proj, layer, heightsrc.build_dir(proj))
        old, heightsrc.VERSION = heightsrc.VERSION, 1
        try:
            self.assertNotEqual(now, heightsrc.key_of(proj, layer, heightsrc.build_dir(proj)))
        finally:
            heightsrc.VERSION = old
        self.assertGreaterEqual(heightsrc.VERSION, 2)


if __name__ == "__main__":
    unittest.main()
