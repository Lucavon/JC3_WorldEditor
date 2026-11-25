"""S3D one mesher (build/s3d/board/b-k-eng-one-mesher.md): the editor worker's `s3d` op (terrain_sculpt3d.LiveSculpt) writes every LOD 9 patch a
sculpt reaches byte-equal to the build's own file. Needs a built project with a sculpt (S3D_LIVE_BUILD, default build/s3d/b/out); skipped without one.
    python -m unittest tools.editor.test_s3d_live"""
import hashlib
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(WS, "tools", "re"))

BUILD = os.environ.get("S3D_LIVE_BUILD", os.path.join(WS, "build", "s3d", "b", "out"))
LOG = os.path.join(BUILD, "work", "terrain", "sculpt3d.jsonl")


@unittest.skipUnless(os.path.exists(LOG), "no sculpted build at %s" % BUILD)
class LiveEqualsBaked(unittest.TestCase):
    def test_payloads_are_the_built_files(self):
        import terrain_sculpt3d as t3
        out = tempfile.mkdtemp()
        try:
            L = t3.LiveSculpt().ready(BUILD, LOG, out)
            pts = L.touched()
            self.assertTrue(pts, "the sculpt reaches no patch")
            for px, pz, path, sha in L.build(pts):
                built = os.path.join(BUILD, "out", "terrain", "jc3", "patches", os.path.basename(path))
                with open(built, "rb") as f:
                    self.assertEqual(hashlib.sha1(f.read()).hexdigest(), sha, os.path.basename(path))
        finally:
            shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
