"""T2 tests: multi-cell extents, edge fade / seabed lowering, vanilla-land edits (python -m unittest tools.editor.test_t2).

The vanilla-edit tests read the game's patches through build/assets.db and extracted/navmesh_all (skipped without them)."""
import json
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
import terrain_gen as tg  # noqa: E402
import terrain_sites  # noqa: E402

HAVE_VANILLA = os.path.exists(os.path.join(WS, "build", "assets.db"))
HAVE_NAV = os.path.isdir(os.path.join(WS, "extracted", "navmesh_all"))
CELL = (6, 7)                                  # La Galera; the hill-test spot X 11724, Z 15088 (docs/terrain.md test C)
X0, Z0 = -16384 + CELL[0] * 4096, -16384 + CELL[1] * 4096


def save_png16(path, v):
    from PIL import Image
    Image.fromarray(np.asarray(v, np.uint16)).save(path)


class ExtentTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="t2_")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def hm(self, cols, rows, fill):
        p = os.path.join(self.d, "h_%d_%d.npy" % (cols, rows))
        np.save(p, np.full((rows, cols), fill, np.float32))
        return p

    def test_one_cell_unchanged(self):
        """The default HeightmapIsland is today's formula: max(heightmap, seabed), 250 m smoothstep fade at the cell border."""
        p = self.hm(65, 65, 100.0)
        H = tg.HeightmapIsland(p, 1, 5)
        self.assertEqual((H.cells, H.w, H.fade, H.lowers), ((1, 1), 4096, 250.0, False))
        x = np.array([-12288 + 2048.0, -12288 + 10.0])
        z = np.array([4096 + 2048.0, 4096 + 2048.0])
        bed = H.seabed(x, z)
        want = bed + (np.maximum(1124.0, bed) - bed) * tg.smoothstep(0, 250, np.array([2048.0, 10.0]))
        np.testing.assert_array_equal(H(x, z), want)
        self.assertFalse(os.path.exists(p + ".json"))

    def test_two_cells_sidecar(self):
        p = self.hm(129, 65, 50.0)
        json.dump({"cells": [2, 1], "fade": 0.0, "lower": True, "base": "seabed"}, open(p + ".json", "w"))
        H = tg.heightfield(1, 5, heightmap=p)
        self.assertEqual((H.cells, H.w, H.d, H.fade, H.lowers), ((2, 1), 8192, 4096, 0.0, True))
        # no fade: the border itself is the heightmap; the second cell is inside the extent
        self.assertAlmostEqual(float(H(-12288.0, 6000.0)), 1074.0, 4)
        self.assertAlmostEqual(float(H(-6000.0, 6000.0)), 1074.0, 4)
        self.assertEqual(len(tg.cell_tasks(H, [9, 10, 11, 12])), 170)

    def test_lower_keeps_trench(self):
        p = self.hm(65, 65, -900.0)
        deep = tg.HeightmapIsland(p, 1, 5, fade=0.0, lower=True)
        clamp = tg.HeightmapIsland(p, 1, 5, fade=0.0)
        x, z = -10240.0, 6144.0
        self.assertAlmostEqual(float(deep(x, z)), 124.0, 4)
        self.assertEqual(float(clamp(x, z)), float(clamp.seabed(x, z)))

    def test_bake_sidecar_only_when_needed(self):
        sites = os.path.join(self.d, "sites.json")
        json.dump({"cell": [1, 5], "sites": []}, open(sites, "w"))
        src = os.path.join(self.d, "src.png")
        save_png16(src, np.full((65, 129), 30000))
        out = os.path.join(self.d, "out.npy")
        terrain_sites.bake(sites, src, out, res=65, cells=(2, 1), fade=0.0)
        self.assertEqual(np.load(out).shape, (65, 129))
        self.assertEqual(json.load(open(out + ".json"))["cells"], [2, 1])
        save_png16(src, np.full((65, 65), 30000))
        terrain_sites.bake(sites, src, out, res=65)
        self.assertFalse(os.path.exists(out + ".json"))        # default again: the stale sidecar is removed

    def test_step_guards(self):
        from steps import heightmap

        class B:
            def __init__(self, t, kinds=()):
                self.t, self.shared, self.cell = t, {}, (6, 7)
                self.kinds = kinds

            def of(self, *k):
                return [{"kind": x} for x in self.kinds if x in k]
        self.assertEqual(heightmap.extent(B({})), {})
        self.assertEqual(heightmap.extent(B({"cells": [2, 1], "edge_fade": 0})), {"cells": [2, 1], "edge_fade": 0.0})
        for bad in ({"cells": [3, 1]}, {"cells": [0, 1]}, {"edge_fade": -1}, {"base": "lava"}, {"base": "vanilla", "lower": True},
                    {"paint": [{"material": 276, "mask": "x.png"}]}):
            with self.assertRaises(Exception, msg=bad):
                heightmap.extent(B(bad))
        # buildings and landmarks on multi-cell / vanilla-base layers (O3b: buildings_spec measures the pads over the extent)
        self.assertEqual(heightmap.extent(B({"cells": [2, 1]}, kinds=("building", "landmark"))), {"cells": [2, 1]})
        self.assertEqual(heightmap.extent(B({"cells": [2, 1]}, kinds=("road", "rail", "sea_lane"))), {"cells": [2, 1]})   # R6mc


@unittest.skipUnless(HAVE_VANILLA, "needs build/assets.db (vanilla patches)")
class VanillaEditTests(unittest.TestCase):
    """A 6 m hill on the La Galera beach (two LOD 9 patches, as test C), painted asphalt in its middle."""

    @classmethod
    def setUpClass(cls):
        import terrain_gen_vanilla as V
        cls.V = V
        cls.d = tempfile.mkdtemp(prefix="t2v_")
        cls.cache = os.path.join(WS, "build", "t2", "test_cache")
        res = 257                                                # 16 m grid is plenty for the grid-based height model here
        van = os.path.join(cls.d, "van.npy")
        V.build_grid(van, *CELL, res=res, cache=cls.cache, jobs=1)
        c = np.linspace(0, 4096, res)
        X, Z = np.meshgrid(X0 + c, Z0 + c)
        diff = 6 * np.exp(-((X - 11724) ** 2 + (Z - 15088) ** 2) / (2 * 40.0 ** 2))
        src = os.path.join(cls.d, "diff.png")
        save_png16(src, np.round((diff + 16) / 32 * 65535)[::-1])
        mask = os.path.join(cls.d, "mask.png")
        from PIL import Image
        Image.fromarray(((np.hypot(X - 11724, Z - 15088) < 20) * 255).astype(np.uint8)[::-1]).save(mask)
        sites = os.path.join(cls.d, "sites.json")
        json.dump({"cell": list(CELL), "sites": []}, open(sites, "w"))
        cls.hm = os.path.join(cls.d, "hm.npy")
        terrain_sites.bake(sites, src, cls.hm, res=res, hm_range="-16,16", vanilla=van)
        cls.paint = os.path.join(cls.d, "paint.json")
        json.dump([{"material": 276, "mask": mask}], open(cls.paint, "w"))
        cls.E = V.Edit(cls.hm, *CELL, cls.paint)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def test_sidecar_and_reach(self):
        spec = tg.extent_spec(self.hm)
        self.assertEqual(spec["base"], "vanilla")
        self.assertTrue(self.E.touches(9, 54, 61))
        self.assertFalse(self.E.touches(9, 50, 60))             # 2 km away: untouched, vanilla keeps its file
        self.assertEqual(float(self.E.delta(9000.0, 13000.0)), 0.0)

    def test_edit_and_check(self):
        out = os.path.join(self.d, "patches")
        os.makedirs(out, exist_ok=True)
        dst, st = self.V.edit_patch(9, 54, 61, self.E, out, self.cache)
        self.assertIsNotNone(dst)
        self.assertGreater(st["verts"], 0)
        self.assertGreater(st["painted"], 0)
        self.assertEqual(st["clamped"], 0)
        self.assertEqual(self.V.check_patch(dst, self.E, self.cache), [])

    def test_unreached_patch_not_written(self):
        out = os.path.join(self.d, "patches_far")
        os.makedirs(out, exist_ok=True)
        dst, _ = self.V.edit_patch(9, 50, 60, self.E, out, self.cache)
        self.assertIsNone(dst)
        self.assertEqual(os.listdir(out), [])

    @unittest.skipUnless(HAVE_NAV, "needs extracted/navmesh_all")
    def test_navmesh_shift(self):
        import navmesh as N
        import navmesh_gen
        out = os.path.join(self.d, "nav")
        navmesh_gen.shift(out, *CELL, self.hm, os.path.join(WS, "extracted", "navmesh_all"))
        tiles = os.listdir(os.path.join(out, "ai", "tiles"))
        self.assertEqual(tiles, ["54_61.navmeshc"])
        a = N.parse(open(os.path.join(WS, "extracted", "navmesh_all", tiles[0]), "rb").read())
        b = N.parse(open(os.path.join(out, "ai", "tiles", tiles[0]), "rb").read())
        self.assertEqual(len(a["mesh"]["faces"]), len(b["mesh"]["faces"]))
        va, vb = np.array([v[:3] for v in a["mesh"]["vertices"]]), np.array([v[:3] for v in b["mesh"]["vertices"]])
        dy = vb[:, 1] - va[:, 1]
        want = self.E.delta(va[:, 0], va[:, 2])
        np.testing.assert_allclose(dy, want, atol=1e-3)
        self.assertEqual(navmesh_gen.check_tile(os.path.join(out, "ai", "tiles", tiles[0]))[1], [])

    def test_maps_only_touch_the_edit(self):
        import terrain_gen_maps as M
        isl = M.IslandGrid(*CELL, 1, 0.0, self.hm)
        self.assertTrue(isl.vanilla)
        out = os.path.join(self.d, "maps")
        M.bake_heightfield(isl, out)
        a = np.fromfile(M.HEIGHTFIELD_BASE, "<f4")
        b = np.fromfile(os.path.join(out, "terrain", "global_heightfield.rawc"), "<f4")
        ch = np.nonzero(a != b)[0]
        self.assertTrue(0 < len(ch) < 30)
        r, c = ch // 512, ch % 512                              # all within 200 m of the hill
        self.assertTrue((np.abs(c * 64 - 16384 - 11724) <= 200).all() and (np.abs(r * 64 - 16384 - 15088) <= 200).all())


class VanillaCheckSummary(unittest.TestCase):
    def test_check_prints_the_line_the_editor_reads(self):
        """2026-10-29: the editor's build summary (build_runner.gd check_results) reads `files with errors: N of M` from work/terrain/check.log;
        a vanilla-base check printed only `edited patches with errors`, so every build of such a project showed "a check FAILED" and Play /
        the auto-settle stopped. The check prints both lines."""
        src = open(os.path.join(WS, "tools", "re", "terrain_gen_vanilla.py"), encoding="utf-8").read()
        self.assertIn('print(f"edited patches with errors: {bad} of {len(files)}")', src)
        self.assertIn('print(f"files with errors: {bad} of {len(files)}")', src)


if __name__ == "__main__":
    unittest.main()
