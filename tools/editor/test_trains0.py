"""A rail with trains 0 writes no CTrainRoute (a route with number_of_trains 0 divides by zero in the game, 2026-10-21 crash).
From workspace/:  python -m unittest tools.editor.test_trains0 -v"""
import contextlib
import io
import json
import os
import shutil
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
import r6_build  # noqa: E402
import rtpc  # noqa: E402

TMP = os.path.join(WS, "build", "r3", "tmp", "trains0")


def build(cfg_extra):
    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(TMP)
    a = np.linspace(0, 2 * np.pi, 16, endpoint=False)
    pts = [[-9000 + 400 * np.cos(t), 1060.0, 6000 + 400 * np.sin(t)] for t in a]
    cp = os.path.join(TMP, "rail.json")
    json.dump({"kind": "rail", "points": pts, "segments": 4}, open(cp, "w"))
    cfg = dict({"curve": cp, "name": "t0rail"}, **cfg_extra)
    with contextlib.redirect_stdout(io.StringIO()):
        r6_build.build_rails([cfg], TMP)
    root = rtpc.parse(open(os.path.join(TMP, r6_build.RAILS_BLO), "rb").read())
    return [c for c in root.children if c.get(r6_build.CLASS_H if hasattr(r6_build, "CLASS_H") else 0x1473B179) == b"CTrainRoute"]


class Trains0(unittest.TestCase):
    def test_zero_trains_no_route(self):
        vanilla = len(build({"trains": 3}))
        self.assertEqual(len(build({"trains": 0})), vanilla - 1)                        # ours is the one missing
        self.assertFalse(os.path.exists(os.path.join(TMP, r6_build.ROUTES)))             # routes.routec not written at all
        self.assertTrue(os.path.exists(os.path.join(TMP, r6_build.RAIL_GRAPH)))          # the track itself is still there

    def test_other_routes_survive(self):
        n3 = len(build({"trains": 3}))
        n = len(build({"routes": [{"trains": 0}, {"trains": 2, "reverse": True}]}))
        self.assertEqual(n, n3)                                                           # one route written (the second)

    def test_negative_refused(self):
        with self.assertRaises(SystemExit):
            build({"trains": -1})


if __name__ == "__main__":
    unittest.main()
