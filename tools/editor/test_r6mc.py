"""r6_track.HM on multi-cell extents (T2 sidecar `<npy>.json` with "cells"): coordinates, containment and the road tools' reads.
From workspace/:  python -m unittest tools.editor.test_r6mc -v"""
import json
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import r6_track  # noqa: E402

TMP = os.path.join(WS, "build", "r6mc", "tmp")


def make(name, cols, rows, cells):
    os.makedirs(TMP, exist_ok=True)
    p = os.path.join(TMP, name + ".npy")
    yy, xx = np.mgrid[0:rows, 0:cols]
    np.save(p, (xx * 0.01 + yy * 0.001).astype(np.float32))        # height rises 1 m per 100 columns: easy to check
    sc = p + ".json"
    if cells == [1, 1]:
        if os.path.exists(sc):
            os.remove(sc)
    else:
        json.dump({"cells": cells}, open(sc, "w"))
    return p


class MultiCellHM(unittest.TestCase):
    def test_one_cell_is_as_before(self):
        hm = r6_track.HM(make("one", 129, 129, [1, 1]), (-12288.0, 4096.0))
        self.assertEqual((hm.width, hm.depth, hm.px), (4096.0, 4096.0, 32.0))
        r, c = hm.rc(-12288.0, 8192.0)
        self.assertEqual((float(r), float(c)), (0.0, 0.0))
        x, z = hm.xz(128, 128)
        self.assertEqual((float(x), float(z)), (-8192.0, 4096.0))

    def test_two_cells_wide(self):
        hm = r6_track.HM(make("two", 257, 129, [2, 1]), (-12288.0, 4096.0))
        self.assertEqual((hm.width, hm.depth, hm.px), (8192.0, 4096.0, 32.0))
        x, z = hm.xz(0, 256)
        self.assertEqual((float(x), float(z)), (-4096.0, 8192.0))               # the far (east) border
        r, c = hm.rc(-8192.0, 6144.0)                                              # the seam
        self.assertEqual((float(r), float(c)), (64.0, 128.0))
        self.assertAlmostEqual(float(hm(-8192.0, 6144.0)) - r6_track.SEA, 128 * 0.01 + 64 * 0.001, places=4)
        self.assertTrue(bool(hm.contains(-5000.0, 5000.0)))
        self.assertFalse(bool(hm.contains(-3000.0, 5000.0)))
        self.assertFalse(bool(hm.contains(-5000.0, 3000.0)))

    def test_two_cells_tall(self):
        hm = r6_track.HM(make("tall", 129, 257, [1, 2]), (-12288.0, 4096.0))
        self.assertEqual((hm.width, hm.depth), (4096.0, 8192.0))
        r, c = hm.rc(-12288.0, 12288.0)
        self.assertEqual((float(r), float(c)), (0.0, 0.0))

    def test_bake_reaches_across_the_seam(self):
        p = make("bake", 257, 129, [2, 1])
        cv = {"kind": "road", "name": "r", "segments": 1, "closed": False, "shoulder": 4.0, "half_width": 6.0,
              "points": [[-8400.0, 1030.0, 6144.0], [-8300.0, 1030.0, 6144.0], [-8100.0, 1030.0, 6144.0], [-7900.0, 1030.0, 6144.0]]}
        cp = os.path.join(TMP, "bake_curve.json")
        json.dump(cv, open(cp, "w"))
        out = os.path.join(TMP, "baked.npy")
        r6_track.cmd_bake(p, out, [cp], {"--cell": "1,5"})
        a = np.load(out)
        hm = r6_track.HM(p, (-12288.0, 4096.0))
        for x in (-8400.0, -8192.0, -8000.0):                                      # both sides of the seam are levelled to 6 m
            r, c = hm.rc(x, 6144.0)
            self.assertAlmostEqual(float(a[int(round(r)), int(round(c))]), 6.0 - 0.05, delta=0.6)


if __name__ == "__main__":
    unittest.main()
