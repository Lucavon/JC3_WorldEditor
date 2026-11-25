"""PG-py tests: `new_project.py ground` on the project's islands and on vanilla land (docs/work-plans/editor-push-2026-10-22.md §2.5a PG-py).
From workspace/:  python -m unittest tools.editor.test_pgpy -v

Covers: the frozen island's church square from the last build (the pad, not the raw heightmap), the source fallback without a
build, vanilla town squares from their LOD 9 patch (within 5 m of the decoded ground; skipped without build/assets.db), the
global-heightfield fallback, the CLI's text (Play's regex) and JSON forms. Reads build/verify_n (skipped without it).
"""
import json
import os
import subprocess
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import new_project  # noqa: E402

ISLAND = os.path.join(WS, "projects", "hm_island.jc3proj")
VERIFY = os.path.join(WS, "build", "verify_n")
CHURCH = (-10116.0, 5988.0)                     # island_church pad centre (world X, Z)
HAVE_DB = os.path.exists(os.path.join(WS, "build", "assets.db"))
TOWNS = ("Ponere", "Olivo Moro", "Burgoletto", "Vinialetta")   # flat; a cliff at the centre; flat; hilly


def town(name):
    pl = json.load(open(os.path.join(WS, "build", "backdrop", "vanilla", "places.json")))["settlements"]
    p = next(p for p in pl if p["name"] == name)
    return p["x"], p["z"]


def decoded(x, z):
    """The top surface of the decoded vanilla LOD 9 patch at (x, z): the highest displaced texel within 3 m (m above sea)."""
    import terrain_gen_vanilla as tv
    g = tv.grid_points(9, int((x + 16384) // 512), int((z + 16384) // 512))
    return float(g[np.hypot(g[:, 0] - x, g[:, 2] - z) <= 3.0, 1].max()) - 1024.0


class IslandTests(unittest.TestCase):
    @unittest.skipUnless(os.path.isdir(VERIFY), "needs build/verify_n")
    def test_church_square_from_the_build(self):
        m, src = new_project.ground_at(ISLAND, *CHURCH, VERIFY)
        sites = json.load(open(os.path.join(VERIFY, "work", "heightmap", "sites.json")))["sites"]
        pad = next(s for s in sites if s["name"] == "island_church")["y"] - 1024.0
        self.assertEqual(src, "baked")
        self.assertAlmostEqual(m, pad, delta=0.05)                    # the pad (741.5 m), not the raw mountain (754.9 m)

    def test_source_without_a_build(self):
        m, src = new_project.ground_at(ISLAND, *CHURCH, os.path.join(WS, "build", "pgpy_test", "no_build"))
        self.assertEqual(src, "source")
        self.assertGreater(m, 700.0)

    def test_sea_is_zero(self):
        m, src = new_project.ground_at(ISLAND, -12288 + 30.0, 4096 + 2048.0, os.path.join(WS, "build", "pgpy_test", "no_build"))
        self.assertEqual((m, src), (0.0, "source"))


class VanillaTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_DB, "needs build/assets.db (vanilla LOD 9 patches)")
    def test_town_squares_lod9(self):
        for name in TOWNS:
            with self.subTest(town=name):
                x, z = town(name)
                m, src = new_project.ground_at(ISLAND, x, z)
                self.assertEqual(src, "lod9")
                self.assertLess(abs(m - max(decoded(x, z), 0.0)), 5.0)

    def test_ghf_fallback(self):
        old = new_project.lod9_height
        new_project.lod9_height = lambda x, z: None
        try:
            x, z = town("Ponere")
            m, src = new_project.ground_at(ISLAND, x, z)
        finally:
            new_project.lod9_height = old
        self.assertEqual(src, "ghf")
        if HAVE_DB:
            self.assertLess(abs(m - decoded(x, z)), 5.0)             # a flat town: the 64 m field is close enough there

    def test_cli(self):
        x, z = town("Burgoletto")
        run = lambda *a: subprocess.run([sys.executable, os.path.join(HERE, "new_project.py"), "ground", ISLAND, str(x), str(z)] +
                                        list(a), capture_output=True, text=True, cwd=WS).stdout.strip().splitlines()[-1]
        t = run()
        self.assertRegex(t, r"^GROUND -?[0-9.]+ (lod9|ghf)$")         # Play's regex reads the number (play_flow.gd)
        j = json.loads(run("--json"))
        self.assertIn(j["src"], ("lod9", "ghf"))
        self.assertAlmostEqual(j["ground"], float(t.split()[1]), delta=0.01)


if __name__ == "__main__":
    unittest.main()
