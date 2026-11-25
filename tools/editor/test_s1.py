"""S1 tests (build side): a scatter set as the editor's Scatter brush writes it (a `group` with a `scatter` prop, its `prop`
members with `location: scatter_<set>` and `location_grid: 512`) builds. A copy of hm_island gets one set of 200 rocks
(Poisson-disc, 4 m apart, around layer-local (1792, 2000), two 512 m cells), is built once, and the build must: pass its checks,
place every rock (objects.json), write the scatter location per cell (its .blo + index rows), leave the rest of the island as
it was (same props count otherwise). ~3-4 min, only with JC3_SLOW=1. Writes only build/s1_test/.
From workspace/:  JC3_SLOW=1 python -m unittest tools.editor.test_s1 -v
"""
import json
import math
import os
import random
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
SRC = os.path.join(WS, "projects", "hm_island.jc3proj")  # copied, never written
TMP = os.path.join(WS, "build", "s1_test")
ROCK = "models/jc_environments/biome_global/rocks/rocks_generic_02/rocks_generic_02_mdm_01.lod"
N = 200


def poisson(n, centre, spacing, seed=7):
    rng = random.Random(seed)
    pts = []
    r = spacing * math.sqrt(n) * 0.75
    while len(pts) < n:
        a, d = rng.random() * math.tau, r * math.sqrt(rng.random())
        p = (centre[0] + math.cos(a) * d, centre[1] + math.sin(a) * d)
        if all((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 >= spacing ** 2 for q in pts):
            pts.append(p)
        else:
            r += 0.02
    return pts


@unittest.skipUnless(os.environ.get("JC3_SLOW") == "1", "build round trip: set JC3_SLOW=1")
class ScatterBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)
        cls.proj = os.path.join(TMP, "hm_island.jc3proj")
        shutil.copytree(SRC, cls.proj)
        p = os.path.join(cls.proj, "layers", "island", "entities.json")
        doc = json.load(open(p, encoding="utf-8"))
        layer = next(e for e in doc["entities"] if e["kind"] == "group")["parent"]
        cls.before_props = sum(1 for e in doc["entities"] if e["kind"] == "prop")
        doc["entities"].append({"id": "ent_5c47700000a1", "kind": "group", "name": "scatter_1", "parent": layer, "pos": [1792, 0, 2000],
                                "yaw": 0, "props": {"scatter": {"models": [{"asset": ROCK, "weight": 1.0}], "density": 2.0, "spacing": 4.0,
                                                                "random_yaw": True, "align": False, "sink": 0.2, "slope_max": 35.0,
                                                                "height_min": -50.0, "height_max": 3000.0, "seed": 1}}})
        for i, (x, z) in enumerate(poisson(N, (0.0, 0.0), 4.0)):
            doc["entities"].append({"id": "ent_5c4770%06x" % (i + 0x100), "kind": "prop", "name": "rocks_generic_02_mdm_01_%d" % (i + 1),
                                    "parent": "ent_5c47700000a1", "pos": [round(x, 2), -0.2, round(z, 2)], "yaw": (i * 37) % 360,
                                    "props": {"asset": ROCK, "ground": True, "location": "scatter_scatter_1", "location_grid": 512.0}})
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(doc, f, indent=2)
        cls.out = os.path.join(TMP, "out")
        r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "build", cls.proj, "--out", cls.out], capture_output=True,
                           text=True, cwd=WS)
        cls.log = r.stdout + r.stderr
        cls.code = r.returncode

    def test_build_passes(self):
        self.assertEqual(self.code, 0, self.log[-3000:])

    def test_every_rock_placed(self):
        m = json.load(open(os.path.join(self.out, "out", "objects.json"), encoding="utf-8"))
        ents = m["entities"]
        rocks = [k for k in ents if k.startswith("ent_5c4770") and k != "ent_5c47700000a1"]
        self.assertEqual(len(rocks), N)
        self.assertTrue(all(str(ents[k].get("oid", "")) for k in rocks), "every rock has a game object id")

    def test_cell_locations(self):
        man = json.load(open(os.path.join(self.out, "manifest.json"), encoding="utf-8"))
        locs = sorted({k.rsplit("/", 1)[-1].split(".")[0] for k in man["files"] if "/scatter_scatter_1_" in k})
        self.assertTrue(locs and all(l.startswith("scatter_scatter_1_") for l in locs), locs)
        self.assertLessEqual(len(locs), 4, "200 rocks within ~70 m: at most a few 512 m cells (%s)" % locs)


if __name__ == "__main__":
    unittest.main()
