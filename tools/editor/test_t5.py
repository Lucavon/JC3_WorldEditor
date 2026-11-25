"""T5 tests: world audio zones in generated LOD 9 patches (python -m unittest tools.editor.test_t5)."""
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_edit  # noqa: E402
import terrain_gen as tg  # noqa: E402

HAVE_TEMPLATE = os.path.exists(os.path.join(tg.TEMPLATE_DIR, tg.TEMPLATES[9] + ".streampatch"))


def hill_npy(d):
    """A round hill (peak 120 m) in cell 1,5, sea all round (65 x 65 px = 64 m)."""
    p = os.path.join(d, "h.npy")
    yy, xx = np.mgrid[0:65, 0:65]
    np.save(p, (120 - 0.25 * ((xx - 32) ** 2 + (yy - 32) ** 2)).astype(np.float32))
    return p


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="t5_")
        self.H = tg.heightfield(1, 5, heightmap=hill_npy(self.d))

    def tearDown(self):
        tg.apply_style(None)
        shutil.rmtree(self.d, ignore_errors=True)

    def test_zone_table(self):
        self.assertEqual(len(tg.AUDIO_ZONES), 19)
        self.assertEqual((tg.AUDIO_ZONES[0], tg.AUDIO_ZONES[4], tg.AUDIO_ZONES[15]), ("sea", "mountain", "volcano"))
        with self.assertRaises(ValueError):
            tg.apply_style({"audio": True, "audio_zones": [{"zone": "disco", "poly": [[0, 0], [1, 0], [0, 1]]}]})

    def test_samples(self):
        tg.apply_style({"audio": True})
        ox, oz = -16384 + 14 * 512, -16384 + 44 * 512                   # patch 09_14_44: the hill's east shore (1-1.5 km out)
        cell, zone, x, y, z, depth = tg.audio_samples(self.H, ox, oz, 512.0, 1)
        land = zone != 0
        self.assertTrue(land.any() and (~land).any())                     # land and sea in this patch
        np.testing.assert_allclose(y[land], self.H(x[land], z[land]), atol=1e-6)    # land points on the ground
        self.assertTrue((y[~land] == tg.SEA).all())
        self.assertTrue(((cell >= 0) & (cell < 16)).all())
        self.assertTrue(len(x[~land]) < len(x[land]) / 4)                 # sea 16 m apart, land 6 m

    def test_areas_override_and_silence(self):
        c = (-9984.0, 6400.0)
        circle = [[c[0] + 60 * np.cos(a), c[1] + 60 * np.sin(a)] for a in np.linspace(0, 2 * np.pi, 48, endpoint=False)]
        ring = [[c[0] + 150 * np.cos(a), c[1] + 150 * np.sin(a)] for a in np.linspace(0, 2 * np.pi, 48, endpoint=False)]
        tg.apply_style({"audio": True, "audio_zones": [{"zone": "volcano", "poly": ring}, {"zone": "none", "poly": circle}]})
        ox, oz = -16384 + 12 * 512, -16384 + 44 * 512                   # patch 09_12_44 round the hill top
        cell, zone, x, y, z, depth = tg.audio_samples(self.H, ox, oz, 512.0, 1)
        r = np.hypot(x - c[0], z - c[1])
        self.assertFalse((r < 59).any())                                   # silence: no points
        self.assertTrue((zone[(r > 61) & (r < 149)] == tg.AUDIO_ZONES.index("volcano")).all())

    @unittest.skipUnless(HAVE_TEMPLATE, "needs the LOD 9 template patch (build/clone_c)")
    def test_patch_block_and_check(self):
        import terrain_gen_check as chk
        tg.apply_style({"audio": True})
        dst, st = tg.write_patch(self.d, 9, 14, 44, self.H, 16)
        adf, lib, vals = terrain_edit.load(dst)
        names = [lib[i.type_hash].name for i in adf.instances]
        self.assertEqual(names[-2:], ["StreamPatchBlockHeader", "WorldAudioPatchData"])
        self.assertEqual((vals[-2]["Version"], vals[-2]["MemoryType"]), (3, 1))
        self.assertEqual(st["audio_entries"], len(vals[-1]["ZoneData"]))
        errs = []
        chk.check_audio(dst, self.H, 14, 44, errs)
        self.assertEqual(errs, [])
        tg.apply_style(None)                                               # off: no block, and the check accepts that
        dst2, st2 = tg.write_patch(os.path.join(self.d, "off"), 9, 14, 44, self.H, 16)
        adf2, lib2, _ = terrain_edit.load(dst2)
        self.assertNotIn("WorldAudioPatchData", [lib2[i.type_hash].name for i in adf2.instances])
        self.assertNotIn("audio_entries", st2)

    def test_step_guards(self):
        import jc3proj as jp
        from steps import terrain as T

        class B:
            def __init__(self, t, flats=()):
                self.t, self.flats = t, flats

            def of(self, *k):
                return [f for f in self.flats if f["kind"] in k]
        az = {"kind": "audio_zone", "name": "a", "props": {"shape": "circle", "radius": 50, "zone": "lake"},
              "world": jp.Frame((100.0, 0.0, 200.0), 0.0)}
        self.assertEqual(T.audio(B({})), {})
        self.assertEqual(T.audio(B({"audio": "auto"})), {"audio": True})
        out = T.audio(B({"audio": "auto"}, [az]))
        self.assertEqual(out["audio_zones"][0]["zone"], "lake")
        for bad in (B({"audio": "loud"}), B({}, [az]), B({"audio": "auto"}, [dict(az, props=dict(az["props"], zone="disco"))])):
            with self.assertRaises(Exception):
                T.audio(bad)


if __name__ == "__main__":
    unittest.main()
