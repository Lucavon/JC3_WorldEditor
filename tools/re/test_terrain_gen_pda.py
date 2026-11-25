"""Tests for the bigger PDA square of tools/re/terrain_gen_pda.py (B2b). Synthetic heights; a few tests read vanilla through build/assets.db and
extracted/map*. The vanilla-layout path is covered by tools/editor/test_w0a.py and the byte comparison in build/reports/b2b-pda.md.

Run (from workspace/): python -m unittest tools.re.test_terrain_gen_pda -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import terrain_gen  # noqa: E402
import terrain_gen_pda as pda  # noqa: E402
import worldlayout as wl  # noqa: E402

WS = os.path.dirname(os.path.dirname(HERE))
SEA = terrain_gen.SEA
EUROPE = (65536, (-27648, -39936))
P = 81920


class Box:
    """H(x, z): a flat island `h` m above the sea on a world rectangle, sea at -300 m elsewhere; the layer's extent in x0 / z0 / w / d."""

    def __init__(self, ext, rect, h=20.0):
        self.x0, self.z0 = ext[0], ext[1]
        self.w, self.d = ext[2] - ext[0], ext[3] - ext[1]
        self.rect, self.h = rect, h

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        r = self.rect
        return SEA + np.where((x >= r[0]) & (x < r[2]) & (z >= r[1]) & (z < r[3]), self.h, -300.0)


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="b2b_")
        wl.configure(EUROPE[0], EUROPE[1], pda_size=P)
        pda.apply_style(None)

    def tearDown(self):
        wl.configure()
        pda.apply_style(None)
        shutil.rmtree(self.d, ignore_errors=True)

    def tile(self, lev, i=0):
        rel = "world_map.ddsc" if lev == "world" else os.path.join("zoom%s" % lev, "%d.ddsc" % i)
        return open(os.path.join(self.d, "textures", "ui", rel), "rb").read()

    def europe_ext(self):
        return (EUROPE[1][0], EUROPE[1][1], EUROPE[1][0] + EUROPE[0], EUROPE[1][1] + EUROPE[0])


class Header(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(pda.WORLD_BASE), "needs extracted/map")
    def test_equals_vanilla(self):
        self.assertEqual(pda.tile_header(1024), open(pda.WORLD_BASE, "rb").read()[:0x80])
        self.assertEqual(pda.tile_header(512), open(os.path.join(pda.BASE, "zoom3", "100.ddsc"), "rb").read()[:0x80])


class Geometry(Base):
    def test_all_files_and_format(self):
        self.assertTrue(pda.make_ctx(Box(self.europe_ext(), (1000, 2000, 1400, 2300)), self.d)["background"])
        ctx = pda.make_ctx(Box((0.0, 0.0, 4096.0, 4096.0), (1000, 2000, 1400, 2300)), self.d, background="on")
        pda.bake_full(ctx, ["world", "1", "2", "3"])
        names = []
        for r, _, fs in os.walk(os.path.join(self.d, "textures", "ui")):
            names += [os.path.join(r, f) for f in fs]
        self.assertEqual(len(names), 1 + 16 + 64 + 256)
        self.assertEqual(len(self.tile("world")), 0x80 + 1024 * 1024)
        self.assertEqual(self.tile("world")[:0x80], pda.tile_header(1024))
        self.assertEqual(self.tile("3", 255)[:0x80], pda.tile_header(512))
        self.assertEqual(len(self.tile("3", 255)), 0x80 + 512 * 512)

    def check_rect(self, lev, rect):
        """The land pixels of a level are exactly the rectangle's (row 0 = Z -P/2, column 0 = X -P/2, tile i = row * n + col)."""
        n, tpx = pda.LEVELS[lev]
        mpp = P / (n * tpx)
        col = int((rect[0] + P / 2) // (tpx * mpp))
        row = int((rect[1] + P / 2) // (tpx * mpp))
        px = pda.bc3_decode(self.tile(lev, row * n + col))
        x = -P / 2 + col * tpx * mpp + (np.arange(tpx) + 0.5) * mpp
        z = -P / 2 + row * tpx * mpp + (np.arange(tpx) + 0.5) * mpp
        want = np.outer((z >= rect[1]) & (z < rect[3]), (x >= rect[0]) & (x < rect[2]))
        land = px[..., 3] > 127
        # blocks at the rim mix: compare away from the rectangle's 4 x 4 block rim
        rim = np.zeros(want.shape, bool)
        ys, xs = np.nonzero(want)
        for a, b in ((ys.min(), xs.min()), (ys.max(), xs.max())):
            rim[max(0, a - 8):a + 8, :] = True
            rim[:, max(0, b - 8):b + 8] = True
        self.assertTrue(want.any())
        self.assertEqual(int((land != want)[~rim].sum()), 0, lev)

    def test_mapping_every_level(self):
        # London's neighbourhood, off-centre and asymmetric, so a flip or a swap of X / Z cannot pass
        rect = (-7261.0, -1918.0, -6061.0, -1318.0)
        pda.bake_full(pda.make_ctx(Box((-8192.0, -4096.0, -4096.0, 0.0), rect), self.d, background="on"), ["world", "1", "2", "3"])
        for lev in ("world", "1", "2", "3"):
            self.check_rect(lev, rect)

    def test_outside_the_layer_is_transparent_sea(self):
        pda.bake_full(pda.make_ctx(Box(self.europe_ext(), (-7261, -1918, -6061, -1318)), self.d), ["world"])
        px = pda.bc3_decode(self.tile("world"))
        # the world's east edge x 37,888 = column 985.6: beyond it nothing, even with land in H there (the box clamps H)
        self.assertEqual(float(px[:, 990:, 3].max()), 0.0)
        self.assertLess(abs(float(px[0, 1000, 1]) - pda.TEAL_DEEP[1]), 4)

    def test_extent_clip_with_land_at_the_layer_edge(self):
        ext = (-4096.0, -4096.0, 0.0, 0.0)
        H = Box(ext, (-1e6, -1e6, 1e6, 1e6))             # all land, H would clamp to land outside too
        pda.bake_full(pda.make_ctx(H, self.d, background="on"), ["world"])
        px = pda.bc3_decode(self.tile("world"))
        a = px[..., 3] > 127
        rows, cols = np.nonzero(a)
        mpp = P / 1024
        self.assertEqual((cols.min() // 4, cols.max() // 4), (int((-4096 + P / 2) / mpp) // 4, (int(P / 2 / mpp) - 1) // 4))
        self.assertEqual((rows.min() // 4, rows.max() // 4), (int((-4096 + P / 2) / mpp) // 4, (int(P / 2 / mpp) - 1) // 4))

    def test_look_equals_the_vanilla_painter_at_one_point_per_pixel(self):
        H = Box(self.europe_ext(), (-1e6, -1e6, 0, 1e6), 40.0)
        rgba = pda.paint_band(H, pda.make_ctx(H, self.d)["ext"], [], -4000.0, 0.0, 16, 8, 40.0, 1)
        H.seabed, H.lowers = (lambda x, z: np.zeros_like(x)), False
        x, z = np.meshgrid(-4000.0 + (np.arange(16) + 0.5) * 40, (np.arange(8) + 0.5) * 40)
        want, _ = pda.paint(H, x, z, 40.0)
        np.testing.assert_allclose(rgba, want, atol=1e-3)

    def test_supersampling_gives_a_soft_coast(self):
        H = Box(self.europe_ext(), (-1e6, -1e6, 25.0, 1e6))
        ctx = pda.make_ctx(H, self.d)
        rgba = pda.paint_band(H, ctx["ext"], [], 0.0, 0.0, 8, 4, 10.0, 4)        # land up to x 25: the third pixel is half land
        a = rgba[0, :, 3]
        self.assertEqual(float(a[0]), 255.0)
        self.assertTrue(100 < a[2] < 255)
        self.assertLess(float(a[3]), a[2])

    def test_water_box(self):
        ground = 30.0
        H = Box(self.europe_ext(), (-1e6, -1e6, 1e6, 1e6), ground)
        boxes = [(100.0, 100.0, 300.0, 300.0, 50.0)]       # surface 50 m, ground 30 m: 20 m deep
        rgba = pda.paint_band(H, pda.make_ctx(H, self.d)["ext"], boxes, 0.0, 0.0, 40, 40, 10.0, 1)
        self.assertEqual(float(rgba[20, 20, 3]), float(np.interp(-20.0, *pda.DEPTH_ALPHA)))
        self.assertEqual(float(rgba[5, 5, 3]), 255.0)
        boxes = [(100.0, 100.0, 300.0, 300.0, 10.0)]       # surface below the ground: no water
        rgba = pda.paint_band(H, pda.make_ctx(H, self.d)["ext"], boxes, 0.0, 0.0, 40, 40, 10.0, 1)
        self.assertEqual(float(rgba[20, 20, 3]), 255.0)

    def test_road_lands_on_its_tile(self):
        d = np.array([[1000.0 + i * 2, 2000.0] for i in range(200)])
        s = np.arange(200) * 2.0
        H = Box((-1e5, -1e5, -2e4, -2e4), (-1e6, -1e6, -1e5, -1e5))     # the layer lies elsewhere: only the road's tiles are painted
        pda.bake_full(pda.make_ctx(H, self.d, background="on", curves=[("road", d, s)]), ["3"])
        n, tpx = pda.LEVELS["3"]
        col = int((1000 + P / 2) // 5120)
        row = int((2000 + P / 2) // 5120)
        px = pda.bc3_decode(self.tile("3", row * n + col))
        r = int((2000 + P / 2 - row * 5120) / 10)
        c = int((1200 + P / 2 - col * 5120) / 10)
        self.assertGreater(float(px[r, c, 3]), 200)
        self.assertLess(abs(float(px[r, c, 2]) - pda.LINE_RGB["road"][2]), 30)
        self.assertLess(float(px[r + 12, c, 3]), 10)      # 120 m off the road: open sea


class SmallLayer(Base):
    @unittest.skipUnless(os.path.exists(pda.WORLD_BASE), "needs extracted/map")
    def test_small_layer_writes_only_its_blocks_over_vanilla(self):
        ext = (0.0, 0.0, 4096.0, 4096.0)
        ctx = pda.make_ctx(Box(ext, (1000, 1000, 2000, 2000)), self.d)
        self.assertFalse(ctx["background"])
        pda.bake_full(ctx, ["world", "1"])
        self.assertEqual(len(os.listdir(os.path.join(self.d, "textures", "ui", "zoom1"))), 1)
        new, old = self.tile("world"), open(pda.WORLD_BASE, "rb").read()
        self.assertNotEqual(new, old)
        a = np.frombuffer(new, np.uint8, offset=0x80).reshape(256, 256, 16)
        b = np.frombuffer(old, np.uint8, offset=0x80).reshape(256, 256, 16)
        changed = (a != b).any(-1)
        rows, cols = np.nonzero(changed)
        k = 4 * P / 1024                                    # metres per block
        self.assertGreaterEqual(rows.min(), int(P / 2 // k))
        self.assertLessEqual(rows.max(), int((P / 2 + 4096) // k))
        self.assertGreaterEqual(cols.min(), int(P / 2 // k))
        self.assertLessEqual(cols.max(), int((P / 2 + 4096) // k))


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="b2b_")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def run_tool(self, out, *args):
        env = dict(os.environ, JC3_WORLD="65536,-27648,-39936,-16384,-16384,32768,81920")
        p = subprocess.run([sys.executable, os.path.join(HERE, "terrain_gen_pda.py"), out, "6", "9"] + list(args), env=env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def test_jobs_give_the_same_bytes(self):
        hm = os.path.join(self.d, "h.npy")
        n = 2 * 32 + 1
        a = np.full((n, n), -40.0, np.float32)
        a[20:40, 10:30] = 60.0
        np.save(hm, a)
        json.dump({"cells": [2, 2], "fade": 0.0, "lower": True, "base": "seabed", "world": "65536,-27648,-39936,-16384,-16384,32768,81920"},
                  open(hm + ".json", "w"))
        wf = os.path.join(self.d, "water.json")
        json.dump({"boxes": [{"center": [-2000.0, SEA + 80, 0.0], "size": [300.0, 300.0]}]}, open(wf, "w"))
        o1, o2 = os.path.join(self.d, "o1"), os.path.join(self.d, "o2")
        common = ["--heightmap", hm, "--levels", "world,1", "--background", "on", "--water", wf]
        self.run_tool(o1, *common)
        self.run_tool(o2, *common, "--jobs", "2")
        for r, _, fs in os.walk(os.path.join(o1, "textures")):
            for f in fs:
                p = os.path.join(r, f)
                self.assertEqual(open(p, "rb").read(), open(p.replace(o1, o2), "rb").read(), f)
        self.assertEqual(len(os.listdir(os.path.join(o2, "textures", "ui", "zoom1"))), 16)

    def test_a_heightmap_baked_before_pda_size_was_set_still_loads(self):
        hm = os.path.join(self.d, "h.npy")
        np.save(hm, np.full((65, 65), 60.0, np.float32))
        json.dump({"cells": [2, 2], "fade": 0.0, "lower": True, "base": "seabed", "world": "65536,-27648,-39936"}, open(hm + ".json", "w"))
        o = os.path.join(self.d, "o")
        self.run_tool(o, "--heightmap", hm, "--levels", "world", "--background", "on")
        px = pda.bc3_decode(open(os.path.join(o, "textures", "ui", "world_map.ddsc"), "rb").read())
        self.assertEqual(float(px[..., 3].max()), 255.0)
        # another size or origin is a different heightmap: still refused
        json.dump({"cells": [2, 2], "fade": 0.0, "lower": True, "base": "seabed", "world": "65536,-16384,-16384"}, open(hm + ".json", "w"))
        env = dict(os.environ, JC3_WORLD="65536,-27648,-39936,-16384,-16384,32768,81920")
        p = subprocess.run([sys.executable, os.path.join(HERE, "terrain_gen_pda.py"), o, "6", "9", "--heightmap", hm], env=env, capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)


@unittest.skipUnless(os.path.exists(pda.WORLD_BASE) and os.path.exists(os.path.join(WS, "build", "assets.db")), "needs extracted/map and assets.db")
class Orientation(unittest.TestCase):
    """Row 0 = Z min, column 0 = X min, checked on vanilla's own map: the full-pyramid painter at P = 32,768 from vanilla's heightfield."""

    def tearDown(self):
        wl.configure()

    def test_vanilla_land_mask(self):
        sys.path.insert(0, os.path.join(WS, "tools"))
        from modmerge.vanilla import Vanilla
        raw = Vanilla(os.path.join(WS, "build", "assets.db")).read("terrain/global_heightfield.rawc")
        hf = np.frombuffer(raw, np.float32).reshape(512, 512)       # row = z (Z min first), 64 m

        class H:
            x0, z0, w, d = -16384.0, -16384.0, 32768.0, 32768.0

            def __call__(self, x, z):
                i = np.clip(((np.asarray(x) + 16384) / 64).astype(int), 0, 511)
                j = np.clip(((np.asarray(z) + 16384) / 64).astype(int), 0, 511)
                return hf[j, i].astype(np.float64)
        wl.configure()
        ctx = pda.make_ctx(H(), None)
        ctx["P"] = 32768
        rgba = pda.paint_band(H(), ctx["ext"], [], -16384.0, -16384.0, 1024, 1024, 32.0, 1)
        ours = rgba[..., 3] > 250
        px = pda.bc3_decode(open(pda.WORLD_BASE, "rb").read())
        van = px[..., 3] > 250
        self.assertGreater(float((ours == van).mean()), 0.95)
        self.assertLess(float((ours[::-1] == van).mean()), float((ours == van).mean()) - 0.05)      # flipped rows are clearly worse


if __name__ == "__main__":
    unittest.main()
