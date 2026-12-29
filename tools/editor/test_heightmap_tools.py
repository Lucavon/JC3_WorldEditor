"""Tests of tools/editor/heightmap_tools.py (gap 2: import a heightmap, bake the sculpt into it).

    python -E -P tools/editor/test_heightmap_tools.py          (from workspace/; writes only below build/road_check/ scratch folders)

The bake is proved against the editor's own ground (`heightsrc.export`, source + sculpt tiles): the ground of (old file + tiles) and of (baked file, no tiles) is the same.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import heightmap_tools as ht  # noqa: E402
import worldlayout  # noqa: E402

WORLD = {"size": 65536, "origin": [-27648, -39936]}
ORIGIN = [-15360, -19456]     # three cells east and five south of Europe's corner: on Europe's 4096 m grid, off the vanilla one (heightsrc.grids counts the cell from the project's world corner since VERSION 2)
LID = "lyr_00000000a003"


def make_project(root, cells=(1, 1), hm=None, hm_name="heightmap.npy", terrain=None):
    pdir = os.path.join(root, "ht.jc3proj")
    ldir = os.path.join(pdir, "layers", "earth")
    os.makedirs(ldir)
    with open(os.path.join(pdir, "project.json"), "w") as fh:
        json.dump({"format": "jc3proj", "schema": 1, "name": "ht", "layers": ["earth"], "world": WORLD,
                   "build": {"out": os.path.relpath(os.path.join(root, "bld"), WS).replace("\\", "/"), "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"}}, fh)
    t = {"heightmap": hm_name, "bake_res": 2049, "cells": list(cells), "edge_fade": 0, "lower": True}
    t.update(terrain or {})
    with open(os.path.join(ldir, "layer.json"), "w") as fh:
        json.dump({"id": LID, "kind": "island", "name": "T", "origin": ORIGIN, "enabled": True, "entities": "entities.json", "terrain": t}, fh)
    with open(os.path.join(ldir, "entities.json"), "w") as fh:
        json.dump({"entities": []}, fh)
    shape = ht.grid_shape(cells)
    np.save(os.path.join(ldir, "heightmap.npy"), np.full(shape, 10.0, dtype=np.float32) if hm is None else hm)
    return pdir, ldir


def write_tile(ldir, i, j, data):
    d = os.path.join(ldir, "sculpt")
    os.makedirs(d, exist_ok=True)
    np.save(os.path.join(d, "%d_%d.npy" % (i, j)), data.astype(np.float32))


class Base(unittest.TestCase):
    def setUp(self):
        os.makedirs(os.path.join(WS, "build", "road_check"), exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="ht_test_", dir=os.path.join(WS, "build", "road_check"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(worldlayout.configure)      # the project's bigger world is set for the whole process


class Resample(unittest.TestCase):
    def test_a_ramp_stays_a_ramp_and_the_corners_stay(self):
        a = (np.arange(5, dtype=np.float32)[None, :] * 10.0 + np.arange(3, dtype=np.float32)[:, None] * 100.0)
        b = ht.resample(a, (9, 17))
        self.assertEqual(b.shape, (9, 17))
        self.assertTrue(np.allclose(b[0, 0], a[0, 0]) and np.allclose(b[-1, -1], a[-1, -1]) and np.allclose(b[0, -1], a[0, -1]) and np.allclose(b[-1, 0], a[-1, 0]))
        x = np.linspace(0, 4, 17)
        y = np.linspace(0, 2, 9)
        want = (x[None, :] * 10.0 + y[:, None] * 100.0).astype(np.float32)
        self.assertLess(float(np.abs(b - want).max()), 0.01)                       # bilinear is exact on a linear function
        self.assertIs(ht.resample(a, a.shape), a)


class Import(Base):
    def test_a_16_bit_png_north_up(self):
        from PIL import Image
        pdir, ldir = make_project(self.tmp, hm=np.zeros(ht.grid_shape([1, 1]), np.float32))
        img = np.zeros((3, 3), dtype=np.uint16)
        img[0, 0] = 65535                                                           # the north-west corner (image top-left)
        img[2, 2] = 32768
        p = os.path.join(self.tmp, "h.png")
        Image.fromarray(img).save(p)
        r = ht.import_heightmap(pdir, p, low=-100.0, high=900.0)
        self.assertTrue(r["ok"] and r["file"] == "heightmap_import.npy" and r["shape"] == [2049, 2049] and r["resampled"] and r["kind"] == "image")
        a = np.load(os.path.join(ldir, r["file"]))
        self.assertEqual(a.dtype, np.float32)
        self.assertAlmostEqual(float(a[-1, 0]), 900.0, places=2)                    # the image's top row is the file's LAST row (row 0 = Z max = south)
        self.assertAlmostEqual(float(a[0, -1]), -100.0 + 32768 / 65535 * 1000.0, places=1)
        self.assertAlmostEqual(float(a[0, 0]), -100.0, places=2)
        r2 = ht.import_heightmap(pdir, p, low=-100.0, high=900.0, south_up=True)
        self.assertEqual(r2["file"], "heightmap_import_2.npy")                       # never an existing file
        b = np.load(os.path.join(ldir, r2["file"]))
        self.assertAlmostEqual(float(b[0, 0]), 900.0, places=2)                     # south up: as it is
        with open(os.path.join(ldir, "layer.json")) as fh:
            self.assertEqual(json.load(fh)["terrain"]["heightmap"], "heightmap.npy")  # the layer is not touched: the editor points it at the new file

    def test_an_npy_is_metres(self):
        pdir, ldir = make_project(self.tmp)
        src = np.full(ht.grid_shape([1, 1]), 123.5, dtype=np.float64)
        np.save(os.path.join(self.tmp, "m.npy"), src)
        r = ht.import_heightmap(pdir, os.path.join(self.tmp, "m.npy"), name="mine.npy")
        self.assertEqual((r["file"], r["resampled"], r["kind"], r["min"], r["max"]), ("mine.npy", False, "npy", 123.5, 123.5))

    def test_refusals(self):
        pdir, ldir = make_project(self.tmp)
        with self.assertRaises(ht.HeightmapError):
            ht.import_heightmap(pdir, os.path.join(self.tmp, "nothing.png"))
        big, _ = make_project(os.path.join(self.tmp, "big"), cells=(9, 1), hm=np.zeros((10, 10), np.float32)) if os.makedirs(os.path.join(self.tmp, "big")) is None else (None, None)
        with self.assertRaises(ht.HeightmapError) as cm:
            ht.import_heightmap(big, os.path.join(self.tmp, "x.npy"))
        self.assertIn("stop at 8 cells", str(cm.exception))


class Bake(Base):
    def test_tiles_land_on_their_nodes(self):
        pdir, ldir = make_project(self.tmp)
        d = np.zeros((256, 256), np.float32)
        d[0, 0] = 1.0                                                               # the tile's smallest-Z, smallest-X node
        d[3, 5] = 2.5
        write_tile(ldir, 2, 1, d)                                                   # tile (2, 1): nodes x 512.., z 256..
        r = ht.bake_sculpt(pdir)
        self.assertTrue(r["ok"] and r["file"] == "heightmap_baked.npy" and r["tiles"] == 1 and r["max_delta"] == 2.5)
        a = np.load(os.path.join(ldir, r["file"]))
        rows = a.shape[0]
        self.assertAlmostEqual(float(a[rows - 1 - 256, 512]), 11.0)                 # z node 256 is file row rows-1-256 (row 0 = Z max)
        self.assertAlmostEqual(float(a[rows - 1 - 259, 517]), 12.5)
        self.assertEqual(int((a != 10.0).sum()), 2)
        self.assertTrue(np.array_equal(np.load(os.path.join(ldir, "heightmap.npy")), np.full(a.shape, 10.0, np.float32)))   # the old file is untouched

    def test_same_ground_as_file_plus_tiles(self):
        """The editor's ground (heightsrc: source + sculpt tiles) of the old file with its tiles = that of the baked file without them."""
        import heightsrc
        rng = np.random.default_rng(3)
        base = rng.uniform(0, 200, ht.grid_shape([1, 1])).astype(np.float32)
        pdir, ldir = make_project(self.tmp, hm=base)
        for (i, j) in ((0, 0), (3, 2), (7, 7)):
            write_tile(ldir, i, j, rng.uniform(-5, 5, (256, 256)))
        bdir1 = os.path.join(self.tmp, "b1")
        r1 = heightsrc.export(pdir, out=bdir1, only=LID)
        self.assertFalse(r1.get("errors"), r1)
        g1 = np.load(os.path.join(bdir1, "editor", LID + "_ground.npy"))
        baked = ht.bake_sculpt(pdir)
        shutil.rmtree(os.path.join(ldir, "sculpt"))
        lj = os.path.join(ldir, "layer.json")
        lay = json.load(open(lj))
        lay["terrain"]["heightmap"] = baked["file"]
        json.dump(lay, open(lj, "w"))
        bdir2 = os.path.join(self.tmp, "b2")
        r2 = heightsrc.export(pdir, out=bdir2, only=LID)
        self.assertFalse(r2.get("errors"), r2)
        g2 = np.load(os.path.join(bdir2, "editor", LID + "_ground.npy"))
        self.assertEqual(g1.shape, g2.shape)
        self.assertLess(float(np.abs(g1 - g2).max()), 1e-3)
        self.assertGreater(float(np.abs(g1 - base[::-1]).max()), 1.0, "the tiles must have changed the ground, or this proves nothing")

    def test_refusals(self):
        pdir, ldir = make_project(self.tmp)
        with self.assertRaises(ht.HeightmapError) as cm:
            ht.bake_sculpt(pdir)
        self.assertIn("nothing is sculpted", str(cm.exception))
        write_tile(ldir, 0, 0, np.ones((256, 256)))
        lj = os.path.join(ldir, "layer.json")
        lay = json.load(open(lj))
        lay["terrain"]["heightmap"] = "heightmap.png"
        json.dump(lay, open(lj, "w"))
        with self.assertRaises(ht.HeightmapError) as cm:
            ht.bake_sculpt(pdir)
        self.assertIn(".npy", str(cm.exception))
        lay["terrain"]["heightmap"] = ""
        json.dump(lay, open(lj, "w"))
        with self.assertRaises(ht.HeightmapError):
            ht.bake_sculpt(pdir)
        np.save(os.path.join(ldir, "coarse.npy"), np.zeros((1025, 1025), np.float32))
        lay["terrain"]["heightmap"] = "coarse.npy"
        json.dump(lay, open(lj, "w"))
        with self.assertRaises(ht.HeightmapError) as cm:
            ht.bake_sculpt(pdir)
        self.assertIn("2 m", str(cm.exception))

    def test_info(self):
        pdir, ldir = make_project(self.tmp, cells=(2, 3), hm=np.zeros(ht.grid_shape([2, 3]), np.float32))
        i = ht.info(pdir)
        self.assertEqual((i["cells"], i["shape"], i["tiles"], i["too_big"]), ([2, 3], [6145, 4097], 0, False))


def make_fixture(out):
    """For godot/editor/tests/run_hm_tests.gd: OUT/ht.jc3proj, one cell, heightmap 10 m, one sculpt tile (0, 0) of +2 m with a +5 m node; prints the project path."""
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    pdir, ldir = make_project(out)
    d = np.full((256, 256), 2.0, np.float32)
    d[0, 0] = 5.0
    write_tile(ldir, 0, 0, d)
    print(pdir)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fixture":
        make_fixture(sys.argv[2])
    else:
        unittest.main()
