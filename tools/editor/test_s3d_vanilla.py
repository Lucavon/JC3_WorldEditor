"""S3D on vanilla land (terrain_gen_vanilla.py edit --sculpt3d -> sculpt_fill -> jc3kern jc3_vanilla_fill; build/s3d/board/b-vanilla-sculpt-plan.md).

- the hillside sample (a bore and an overhang lip, patch 09_52_09 of cell 6,1) bakes, and check_sculpt finds vanilla's control vertices and every
  kept quad's texels equal to the height edit's;
- the knife-ridge sample (a road bore through 09_52_15, vanilla's atlas full, a spiky hole) bakes too: coarse ground blocks and strip quads keep
  the fill inside the atlas the hole frees, and the check finds vanilla's part unchanged; its steep faces keep coarser tiles there (the atlas), which
  the edit line warns about at the place;
- a sculpt the kernel cannot take (moved onto the patch border: the hole would reach the rim) is said in the edit's line, never silent
  (review V-1), and the patch is not written.

Needs build/assets.db and S3D-B's inputs in build/s3d/b/van (hm61.npy, strokes61.jsonl, cache61); skipped otherwise.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
D = os.path.join(WS, "build", "s3d", "b", "van")
HAVE = all(os.path.exists(os.path.join(D, f)) for f in ("hm61.npy", "strokes61.jsonl", "s52b.jsonl", "cache61")) and os.path.exists(os.path.join(WS, "build", "assets.db"))


@unittest.skipUnless(HAVE, "needs build/assets.db and build/s3d/b/van (S3D-B's vanilla sample)")
class VanillaSculpt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="s3dvan_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def edit(self, strokes, tag, patch=(9, 52, 15)):
        import terrain_gen_vanilla as V
        out = os.path.join(self.d, tag)
        os.makedirs(out)
        V._W.clear()
        V._init({"heightmap": os.path.join(D, "hm61.npy"), "cx": 6, "cz": 1, "paint": None, "out": out, "cache": os.path.join(D, "cache61"),
                 "sites": None, "sculpt3d": strokes})
        return V, V._edit_job(patch)

    def test_the_sample_bakes_and_keeps_vanilla(self):
        V, (name, dst, line) = self.edit(os.path.join(D, "s52b.jsonl"), "sample", (9, 52, 9))
        self.assertIsNotNone(dst, line)
        self.assertIn("3D sculpt:", line)
        self.assertNotIn("WARNING", line)                 # an ordinary hillside: no thin-walls warning either
        self.assertEqual(V.check_patch(dst, V._W["E"], os.path.join(D, "cache61")), [])

    def test_the_ridge_bakes_and_keeps_vanilla(self):
        V, (name, dst, line) = self.edit(os.path.join(D, "strokes61.jsonl"), "ridge")
        self.assertIsNotNone(dst, line)
        self.assertNotIn("not baked", line)
        # a bore through the knife edge: its steep faces stretch their texels (tall quads on a 70 degree flank; the tile-by-length rule that fixes
        # them is off until the shared-edge rule lands), said at the place (steps/terrain.py makes it the issue sculpt3d.stretch)
        self.assertRegex(line, r"WARNING 3D sculpt texels stretch on steep faces at \(-?\d+, -?\d+\): \d+ of \d+ texel steps over 6 m")
        self.assertEqual(V.check_patch(dst, V._W["E"], os.path.join(D, "cache61")), [])

    def test_a_refused_sculpt_is_said(self):
        moved = os.path.join(self.d, "moved.jsonl")
        with open(os.path.join(D, "strokes61.jsonl"), encoding="utf-8") as f, open(moved, "w", encoding="utf-8") as g:
            for line in f:
                r = json.loads(line)
                r["dabs"] = [[d[0] - 200.0, d[1], d[2]] + d[3:] for d in r["dabs"]]        # onto the patch's west border (x 10240)
                g.write(json.dumps(r) + "\n")
        V, (name, dst, line) = self.edit(moved, "moved")
        self.assertIn("WARNING 3D sculpt not baked here", line)
        self.assertIn("rim", line)


if __name__ == "__main__":
    unittest.main()
