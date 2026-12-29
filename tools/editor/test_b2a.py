"""B2a tests: the global maps of a world bigger than vanilla's square (tools/re/terrain_gen_maps_world.py; run the file directly:
python -E -P tools/editor/test_b2a.py). Small synthetic worlds (4,096 m / 8,192 m), no game, no downloaded data; the vanilla extracts the
water table needs (extracted/watermaps_patch6, extracted/heightfield_dlc, extracted/horizon_dlc) are used when present (those tests skip)."""
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import avtx  # noqa: E402
import horizon_fit  # noqa: E402
import terrain_gen  # noqa: E402
import terrain_gen_maps as tgm  # noqa: E402
import terrain_gen_maps_world as tw  # noqa: E402
import worldlayout as wl  # noqa: E402

SEA = 1024.0
HAVE_VANILLA = all(os.path.exists(p) for p in (tgm.WATER_TEX_BASE, os.path.join(tgm.HORIZON_BASE, "horizon_0.ddsc"), tgm.HEIGHTFIELD_BASE))


def world(size, origin=(-2048, -2048)):
    wl.configure(size, origin, (origin[0], origin[1], size))



def ground(g, xl, zl):
    """Bilinear ground at local metres from the 8 m grid g [z, x], open sea outside the world: the march the horizon lines are checked against."""
    n = g.shape[0]
    fx, fz = xl / tw.GRID, zl / tw.GRID
    inside = (fx >= 0) & (fx <= n - 1) & (fz >= 0) & (fz <= n - 1)
    fx, fz = np.clip(fx, 0, n - 1.000001), np.clip(fz, 0, n - 1.000001)
    i, j = fx.astype(np.int64), fz.astype(np.int64)
    ax, az = fx - i, fz - j
    v = (g[j, i] * (1 - ax) + g[j, i + 1] * ax) * (1 - az) + (g[j + 1, i] * (1 - ax) + g[j + 1, i + 1] * ax) * az
    return np.where(inside, v, tw.OPEN_SEA_FILL)

class Encoders(unittest.TestCase):
    def test_bc4_vector_equals_scalar(self):
        rng = np.random.default_rng(1)
        blocks = np.concatenate([rng.uniform(0, 255, (400, 16)), np.full((20, 16), 100.0), np.full((20, 16), 0.0), np.full((20, 16), 255.0),
                                 rng.uniform(60, 64, (200, 16))]).astype(np.float32)
        vec = tw.bc4_encode_blocks(blocks)
        for k in range(len(blocks)):
            self.assertEqual(bytes(vec[k]), tgm.bc4_encode_block(blocks[k]), msg="block %d" % k)

    def test_bc1_vector_matches_scalar(self):
        rng = np.random.default_rng(2)
        base = rng.uniform(0, 255, (600, 1, 3))
        blocks = np.clip(base + rng.normal(0, 12, (600, 16, 3)), 0, 255).astype(np.float32)
        blocks[:30] = blocks[:30, :1]                      # flat blocks
        vec = tw.bc1_encode_blocks(blocks)
        same = sum(bytes(vec[k]) == tgm.bc1_encode_block(blocks[k]) for k in range(len(blocks)))
        self.assertGreaterEqual(same, len(blocks) - 3, "%d of %d blocks equal" % (same, len(blocks)))

    def test_image_to_blocks_order(self):
        a = np.arange(8 * 12).reshape(8, 12)
        b = tw.image_to_blocks(a)
        self.assertEqual(b.shape, (6, 16))
        self.assertEqual(list(b[0]), [0, 1, 2, 3, 12, 13, 14, 15, 24, 25, 26, 27, 36, 37, 38, 39])      # block (0, 0), row-major inside
        self.assertEqual(list(b[1][:4]), [4, 5, 6, 7])                                                   # block (0, 1) follows in the block row
        self.assertEqual(list(b[3][:4]), [48, 49, 50, 51])                                               # block row 1 starts at pixel row 4

    def test_mip_chain_layout(self):
        img = np.random.default_rng(3).uniform(0, 255, (64, 64, 3)).astype(np.float32)
        chain = tw.bc1_mip_chain(img)
        self.assertEqual(len(chain), 7)                                                                  # 64, 32, 16, 8, 4, 2, 1
        self.assertEqual([len(c) for c in chain], [(max(1, (64 >> m) // 4)) ** 2 * 8 for m in range(7)])

    @unittest.skipUnless(HAVE_VANILLA, "vanilla extracts missing")
    def test_avtx_make_reproduces_a_vanilla_horizon(self):
        d = open(os.path.join(tgm.HORIZON_BASE, "horizon_0.ddsc"), "rb").read()
        h = avtx.parse(d)
        self.assertEqual(avtx.make(h["width"], h["height"], h["fmt"], [d[0x80:]], d, flags=h["flags"]), d)


def synthetic(d, size, f):
    """A one-layer world: size x size m, 2 m nodes (cells = size / 4096 per side; the file is (size/2 + 1)^2), ground f(x_local, z_local) metres
    above sea (x, z from the world's north-west corner); builder orientation (row 0 = z max). Returns (heightmap path, hm array [z min first])."""
    n = size // 2 + 1
    xs = np.arange(n) * 2.0
    X, Z = np.meshgrid(xs, xs)
    a = f(X, Z).astype(np.float32)                              # [z, x] z min first
    p = os.path.join(d, "heightmap.npy")
    np.save(p, np.ascontiguousarray(a[::-1]))
    json.dump({"cells": [size // 4096, size // 4096], "fade": 0.0, "lower": True, "world": wl.env()}, open(p + ".json", "w"))
    return p, a


def pillars(X, Z):
    """sea -800 m; an island (x 800..1800, z 600..1400) 30 m; a 200 m pillar at x 2400, z 2000 (a 40 m square) and a 3 m flat at x 3400, z 3400."""
    g = np.full(X.shape, -800.0)
    g[(X >= 800) & (X <= 1800) & (Z >= 600) & (Z <= 1400)] = 30.0
    g[(X >= 2380) & (X <= 2420) & (Z >= 1980) & (Z <= 2020)] = 200.0
    g[(X >= 3300) & (X <= 3500) & (Z >= 3300) & (Z <= 3500)] = 3.0
    return g


class WorldMaps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="b2a_test_")
        world(4096)
        cls.hm, cls.ground = synthetic(cls.tmp, 4096, pillars)
        cls.out = os.path.join(cls.tmp, "out")
        cls.state = os.path.join(cls.tmp, "state")
        cls.log = []
        if HAVE_VANILLA:
            cls.side = tw.bake([cls.out, "0", "0", "--heightmap", cls.hm, "--state", cls.state, "--jobs", "1", "--slices", "0,8,15,31"], cls.log.append)
        wl.configure()

    @classmethod
    def tearDownClass(cls):
        wl.configure()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        world(4096)

    def tearDown(self):
        wl.configure()

    # --- the layout
    def test_is_world_only_for_a_bigger_maps_square(self):
        wl.configure()
        self.assertFalse(tw.is_world())
        world(4096)
        self.assertTrue(tw.is_world())
        wl.configure(32768, (-16384, -16384), (-16384, -16384, 32768))
        self.assertFalse(tw.is_world())
        wl.configure(65536, (-27648, -39936), (-27648, -39936, 65536))
        p = tw.Plan()
        self.assertEqual((p.water_n, p.horizon_n, p.rawc_n, p.hf_n, p.grid_n), (2048, 4096, 1024, 512, 8193))
        self.assertEqual(p.window(), 32768.0)

    # --- the ground grid
    def test_fast_ground_equals_the_heightfield(self):
        h = terrain_gen.heightfield(0, 0, 1, 0.0, self.hm, "-200,800")
        rng = np.random.default_rng(5)
        X = rng.uniform(-2048, 2048, 5000)
        Z = rng.uniform(-2048, 2048, 5000)
        self.assertTrue(np.array_equal(tw.fast_ground(h, X, Z), h(X, Z)))

    def test_grid_nodes_are_the_ground(self):
        plan = tw.Plan()
        h = terrain_gen.heightfield(0, 0, 1, 0.0, self.hm, "-200,800")
        g = tw.ground_grid(h, plan, os.path.join(self.tmp, "g.npy"), self.hm, "-200,800", 1, lambda *a: None)
        self.assertEqual(g.shape, (513, 513))
        self.assertAlmostEqual(float(g[75, 100]) - SEA, 30.0, places=3)          # x 800, z 600 is the island's corner node
        self.assertAlmostEqual(float(g[250, 300]) - SEA, 200.0, places=3)        # x 2400, z 2000: the pillar
        self.assertAlmostEqual(float(g[10, 10]) - SEA, -800.0, places=3)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "g.npy.key")))
        said = []
        g2 = tw.ground_grid(h, plan, os.path.join(self.tmp, "g.npy"), self.hm, "-200,800", 1, said.append)
        self.assertTrue(said and "reused" in said[0])
        self.assertTrue(np.array_equal(g, g2))

    # --- the horizon lines
    def test_horizon_equals_a_brute_force_march(self):
        plan = tw.Plan()
        n = plan.grid_n
        X, Z = np.meshgrid(np.arange(n) * 8.0, np.arange(n) * 8.0)
        g = (SEA + 250 * np.sin(X / 700.0 + 0.4) * np.cos(Z / 520.0) + 120 * np.sin((X + 2 * Z) / 310.0)).astype(np.float32)       # smooth hills
        rng = np.random.default_rng(7)
        for k in (0, 6, 15, 31):
            ux, uz, tan_e = tw.sun_dir(k)
            H, s_lo, q_lo, ns, nq = tw.horizon_lines(g, plan, ux, uz, tan_e)
            vals = tw.horizon_values(H, s_lo, q_lo, plan, ux, uz, tan_e, g)
            pts = rng.integers(0, plan.horizon_n, (300, 2))
            pitch = plan.S / plan.horizon_n
            err = []
            for j, i in pts:
                x, z = (i + 0.5) * pitch, (j + 0.5) * pitch
                s = np.arange(0.0, 6000.0, 1.0)
                ref = float(np.max(ground(g, x + s * ux, z + s * uz) - s * tan_e))
                err.append(abs(ref - float(vals[j, i])))
            self.assertLess(max(err), 3.5, "slice %d: worst |line - march| %.2f m" % (k, max(err)))
            self.assertLess(float(np.percentile(err, 95)), 1.2, "slice %d: p95 |line - march|" % k)

    def test_pillar_shadow_points_away_from_the_sun(self):
        plan = tw.Plan()
        h = terrain_gen.heightfield(0, 0, 1, 0.0, self.hm, "-200,800")
        g = tw.ground_grid(h, plan, os.path.join(self.tmp, "g.npy"), self.hm, "-200,800", 1, lambda *a: None)
        ux, uz, tan_e = tw.sun_dir(4)
        H, s_lo, q_lo, ns, nq = tw.horizon_lines(g, plan, ux, uz, tan_e)
        vals = tw.horizon_values(H, s_lo, q_lo, plan, ux, uz, tan_e, g)
        pitch = plan.S / plan.horizon_n

        def at(x, z):
            return float(vals[int(z // pitch), int(x // pitch)]) - SEA

        px, pz = 2400.0, 2000.0
        for d, expect_shadow in ((-120.0, True), (120.0, False)):        # d < 0: down-sun of the pillar (the sun is at +u)
            x, z = px + d * ux, pz + d * uz
            if expect_shadow:
                self.assertAlmostEqual(at(x, z), 200.0 - abs(d) * tan_e, delta=9.0)
            else:
                self.assertLess(at(x, z), 5.0)                             # up-sun of it: the sea floor (-60 m) or the flat, nothing above
        self.assertAlmostEqual(at(2400.0, 2000.0), 200.0, delta=4.0)

    # --- the outputs
    @unittest.skipUnless(HAVE_VANILLA, "vanilla extracts missing")
    def test_files_and_sizes(self):
        for rel, size in (("terrain/water_nvwaveworks_mod.rawc", 1024 * 1024), ("terrain/water_gerstner_mod.rawc", 1024 * 1024),
                          ("terrain/nv_water_cull_mask.rawc", 512 * 512 // 8), ("terrain/global_heightfield.rawc", 512 * 512 * 4)):
            self.assertEqual(os.path.getsize(os.path.join(self.out, rel)), size, rel)
        d = open(os.path.join(self.out, "textures", "water", "water_mod.ddsc"), "rb").read()
        h = avtx.parse(d)
        self.assertEqual((h["width"], h["height"], h["fmt"], h["mips"]), (128, 128, 71, 8))
        self.assertEqual(len(d), 0x80 + sum(max(1, (128 >> m) // 4) ** 2 * 8 for m in range(8)))
        d = open(os.path.join(self.out, "textures", "landscape", "horizon_15.ddsc"), "rb").read()
        h = avtx.parse(d)
        self.assertEqual((h["width"], h["height"], h["fmt"], h["mips"], len(d)), (256, 256, 80, 1, 0x80 + 256 * 256 // 2))
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "textures", "landscape"))), ["horizon_%d.ddsc" % k for k in sorted((0, 8, 15, 31), key=str)])

    @unittest.skipUnless(HAVE_VANILLA, "vanilla extracts missing")
    def test_water_maps_orientation(self):
        S = 4096.0
        r = np.frombuffer(open(os.path.join(self.out, "terrain", "water_nvwaveworks_mod.rawc"), "rb").read(), np.uint8).reshape(1024, 1024)
        sea = int(r[5, 5])
        self.assertGreater(sea, 200)                                           # open sea: the table's deep end
        # the island's centre, x 1300 z 1000 (local): column x / S * 1023, row (S - z) / S * 1023 (north-up: row 0 = z max)
        col, row = int(round(1300 / S * 1023)), int(round((S - 1000) / S * 1023))
        self.assertLess(int(r[row, col]), sea - 100)
        mirrored = int(round(1000 / S * 1023))                                  # the z-mirrored row (south-up reading) must be sea
        self.assertGreater(int(r[mirrored, col]), 200)
        # water_mod: south-up (row 0 = z min), 32 m texels: texel of the island = column 1300 / 32, row 1000 / 32
        d = open(os.path.join(self.out, "textures", "water", "water_mod.ddsc"), "rb").read()
        img = tgm.bc1_decode(d)                                                 # mip 0
        self.assertLess(float(img[1000 // 32, 1300 // 32, 0]), sea - 100)
        self.assertGreater(float(img[(4096 - 1000) // 32, 1300 // 32, 0]), 200)

    @unittest.skipUnless(HAVE_VANILLA, "vanilla extracts missing")
    def test_global_heightfield_nodes(self):
        hf = np.fromfile(os.path.join(self.out, "terrain", "global_heightfield.rawc"), "<f4").reshape(512, 512)
        step = 4096.0 / 512                                                     # 8 m
        j, i = int(2000 / step), int(2400 / step)                               # the pillar
        self.assertAlmostEqual(float(hf[j, i]) - SEA, 200.0, places=2)
        self.assertLess(float(hf[int(1980 / step) - 8, int(2400 / step) - 8]) - SEA, 0.0)       # well off the pillar: sea
        self.assertGreater(float(hf[int(1000 / step), int(1300 / step)]) - SEA, 29.0)           # the island
        self.assertLess(float(hf[0].max()), SEA)                                                 # the outer rings are open sea
        self.assertLess(float(hf[:, -1].max()), SEA)
        self.assertEqual(self.side["heightfield_edge_land_nodes"], 0)

    @unittest.skipUnless(HAVE_VANILLA, "vanilla extracts missing")
    def test_cull_mask_bits(self):
        bits = np.unpackbits(np.frombuffer(open(os.path.join(self.out, "terrain", "nv_water_cull_mask.rawc"), "rb").read(), np.uint8)).reshape(512, 512)
        # the world (4,096 m = 64 cells) sits at the window's south-west corner: column x / 64, row 511 - z / 64
        self.assertEqual(self.side["ocean_mask_x"], -2048.0)
        self.assertEqual(self.side["ocean_mask_z"], -2048.0)
        self.assertEqual(int(bits[511 - 1000 // 64, 1300 // 64]), 0)           # the island: land cell, no ocean
        self.assertEqual(int(bits[511 - 100 // 64, 100 // 64]), 1)             # sea
        self.assertEqual(int(bits[511 - 2000 // 64, 2400 // 64]), 1)           # the 40 m pillar: its 64 m cell also holds sea, so water
        self.assertEqual(int(bits[511 - 3400 // 64, 3400 // 64]), 0)           # the 3 m flat: more than 2 m above the sea = land
        self.assertEqual(int(bits[100, 400]), 1)                               # beyond the world: never culled

    @unittest.skipUnless(HAVE_VANILLA, "vanilla extracts missing")
    def test_horizon_files_decode_to_the_line_field(self):
        plan = tw.Plan()
        h = terrain_gen.heightfield(0, 0, 1, 0.0, self.hm, "-200,800")
        g = tw.ground_grid(h, plan, os.path.join(self.tmp, "g.npy"), self.hm, "-200,800", 1, lambda *a: None)
        ux, uz, tan_e = tw.sun_dir(15)
        H, s_lo, q_lo, ns, nq = tw.horizon_lines(g, plan, ux, uz, tan_e)
        vals = np.clip(tw.horizon_values(H, s_lo, q_lo, plan, ux, uz, tan_e, g) - tw.DEFAULT_BIAS, 0, 4095.99)
        dec = horizon_fit.read_bc4(os.path.join(self.out, "textures", "landscape", "horizon_15.ddsc"))
        self.assertEqual(dec.shape, vals.shape)
        err = np.abs(dec - vals)
        blk = vals.reshape(64, 4, 64, 4)
        rng = np.repeat(np.repeat((blk.max((1, 3)) - blk.min((1, 3))), 4, 0), 4, 1)
        self.assertTrue((err <= rng / 14.0 + 2.5).all(), "BC4: half a palette step (range / 14) plus the 16 m endpoint granularity: worst excess %.2f" % float((err - rng / 14.0).max()))


VANILLA_HF = os.path.join(WS, "extracted", "heightfield_dlc", "terrain", "global_heightfield.rawc")


@unittest.skipUnless(HAVE_VANILLA and os.path.exists(tgm.RAWC_BASE), "vanilla extracts missing")
class VanillaFidelity(unittest.TestCase):
    """The big-world bakes applied to vanilla's own ground (its 64 m global heightfield, bilinear to the 8 m grid) reproduce vanilla's maps:
    the orientations, the mappings and the semantics are the engine's."""

    @classmethod
    def setUpClass(cls):
        wl.configure(32768, (-16384, -16384), (-16384, -16384, 32768))
        cls.plan = tw.Plan()
        hf = np.fromfile(VANILLA_HF, "<f4").reshape(512, 512).astype(np.float64)
        n = cls.plan.grid_n
        xs = np.clip((np.arange(n) * 8.0 - 32.0) / 64.0, 0, 511 - 1e-6)           # node i at 64 i + 32 (horizon_fit.py's fit)
        i = xs.astype(int)
        a = xs - i
        rows = hf[i] * (1 - a)[:, None] + hf[i + 1] * a[:, None]
        cls.g = (rows[:, i] * (1 - a)[None, :] + rows[:, i + 1] * a[None, :]).astype(np.float32)
        cls.hf = hf
        cls.tmp = tempfile.mkdtemp(prefix="b2a_van_")
        cls.log = []

    @classmethod
    def tearDownClass(cls):
        wl.configure()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_water_maps(self):
        tw.bake_water(self.g, self.plan, self.tmp, (), self.log.append, sheltered=False)          # (the depth function; steep shores are calmed on purpose)
        vimg = tgm.bc1_decode(open(tgm.WATER_TEX_BASE, "rb").read())
        mine = tgm.bc1_decode(open(os.path.join(self.tmp, "textures", "water", "water_mod.ddsc"), "rb").read())
        self.assertLess(float(np.median(np.abs(mine[..., 0] - vimg[..., 0]))), 2.0)            # R: the WaveWorks scale
        self.assertLess(float(np.percentile(np.abs(mine[..., 0] - vimg[..., 0]), 90)), 12.0)
        for name in ("water_nvwaveworks_mod.rawc", "water_gerstner_mod.rawc"):                  # north-up, S/1023: the vanilla files themselves
            v = np.frombuffer(open(os.path.join(tgm.RAWC_BASE, name), "rb").read(), np.uint8).reshape(1024, 1024).astype(float)
            m = np.frombuffer(open(os.path.join(self.tmp, "terrain", name), "rb").read(), np.uint8).reshape(1024, 1024).astype(float)
            self.assertLess(float(np.median(np.abs(m - v))), 3.0, name)

    def test_cull_mask_agrees_with_vanillas(self):
        lo = tw.lowest_by_cell(self.g, self.plan)
        mx, mz, st, bits = tw.bake_cull(lo, self.plan, self.tmp, tw.CULL_MARGIN, None, self.log.append)
        self.assertTrue(st["whole_world"])
        vm = np.unpackbits(np.frombuffer(open(os.path.join(tgm.RAWC_BASE, "nv_water_cull_mask.rawc"), "rb").read(), np.uint8)).reshape(512, 512)
        self.assertGreater(float((vm == bits).mean()), 0.97)

    def test_heightfield_never_undercuts_vanillas_land(self):
        out, edge = tw.bake_heightfield(self.g, self.plan, self.tmp, self.log.append)
        d = out.astype(np.float64) - self.hf
        self.assertEqual(int((d[2:-2, 2:-2] < -10.0).sum()), 0)
        self.assertLess(abs(float(np.median(d))), 8.0)

    def test_horizon_slice_matches_vanillas(self):
        import horizon_fit
        k = 15                                                                     # high sun: vanilla stores the shadow height - 8 m there
        ux, uz, tan_e = tw.sun_dir(k)
        H, s_lo, q_lo, ns, nq = tw.horizon_lines(self.g, self.plan, ux, uz, tan_e)
        mine = tw.horizon_values(H, s_lo, q_lo, self.plan, ux, uz, tan_e, self.g) - tw.DEFAULT_BIAS
        van = horizon_fit.read_bc4(os.path.join(tgm.HORIZON_BASE, "horizon_%d.ddsc" % k))
        land = self.g[1::2, 1::2][:2048, :2048] > SEA + 6
        self.assertLess(float(np.median(np.abs(van - mine)[land])), 6.0)          # horizon_fit's own prediction: median 3-5 m, p95 17-25 m
        self.assertLess(float(np.percentile(np.abs(van - mine)[land], 95)), 30.0)


class Areas(unittest.TestCase):
    @unittest.skipUnless(HAVE_VANILLA, "vanilla extracts missing")
    def test_wave_area_sets_the_ocean_in_its_outline(self):
        world(4096)
        try:
            plan = tw.Plan()
            n = plan.grid_n
            g = np.full((n, n), SEA - 800.0, np.float32)
            area = {"name": "calm", "poly": [[-1000.0, -1000.0], [0.0, -1000.0], [0.0, 0.0], [-1000.0, 0.0]], "waves": 0.2, "swell": 0.5, "blend": 0.0}
            rg = tw.water_rg(g, plan, tw.water_depth_table(), (area,))
            # world x, z -1000..0 = local 1048..2048: texel column / row = local / 32
            self.assertAlmostEqual(float(rg[50, 50, 0]), 51.0, delta=1.5)
            self.assertAlmostEqual(float(rg[50, 50, 1]), 127.5, delta=1.5)
            self.assertGreater(float(rg[10, 10, 0]), 200.0)
        finally:
            wl.configure()


class LiveRect(unittest.TestCase):
    @unittest.skipUnless(HAVE_VANILLA, "vanilla extracts missing")
    def test_a_part_made_again_is_the_whole_bakes(self):
        """lt_maps.py: after an edit only the 4 km squares round it are made again; mips 0..5, the CPU maps and the cull mask equal a whole bake's."""
        wl.configure(16384, (-8192, -8192), (-8192, -8192, 16384))
        tmp = tempfile.mkdtemp(prefix="b2a_rect_")
        try:
            plan, table = tw.Plan(), tw.water_depth_table()
            y, x = np.mgrid[0:plan.grid_n, 0:plan.grid_n].astype(np.float32)
            before = (SEA - 50 + 45 * np.sin(x / 90) * np.cos(y / 70)).astype(np.float32)
            after = np.maximum(before, np.where((np.abs(x - 700) < 90) & (np.abs(y - 1000) < 3), SEA + 3, -1e9)).astype(np.float32)     # a bar near a square's edge
            area = {"name": "a", "poly": [[-3000, -500], [-1000, -500], [-1000, 900], [-3000, 900]], "waves": 0.1, "swell": 0.7, "blend": 200}
            made = []
            for name, g in (("old", before), ("new", after)):
                d = os.path.join(tmp, name)
                tw.bake_water(g, plan, d, (area,), lambda s: None)
                tw.bake_cull(tw.lowest_by_cell(g, plan), plan, d, log=lambda s: None)
                made.append(tgm.read_water(lambda rel, d=d: os.path.join(d, rel)))
            old, new = made
            self.assertNotEqual(bytes(old[0]), bytes(new[0]))
            for rect in ((128, 128, 128, 128), (128, 256, 128, 128), (0, 128, 128, 128), (0, 256, 128, 128), (256, 128, 128, 128), (256, 256, 128, 128)):
                tw.water_rect(after, plan, old, rect, table, (area,), (plan.ox, plan.oz))
            end = 0x80 + sum((512 >> m) ** 2 // 2 for m in range(6))
            self.assertEqual(bytes(old[0][:end]), bytes(new[0][:end]))
            for k in (1, 2, 3):
                self.assertTrue(np.array_equal(old[k], new[k]), k)
        finally:
            wl.configure()
            shutil.rmtree(tmp, ignore_errors=True)


class Window(unittest.TestCase):
    def test_window_follows_the_low_inland_land(self):
        wl.configure(65536, (-27648, -39936), (-27648, -39936, 65536))
        plan = tw.Plan()
        lo = np.full((1024, 1024), SEA - 100.0, np.float32)                     # all sea
        lo[700:800, 100:300] = SEA + 5.0                                        # a low land block, cells (x 100..300, z 700..800)
        lo[100:200, 900:1000] = SEA + 5.0                                       # another, far away
        mx, mz, st = tw.choose_window(lo, plan)
        self.assertFalse(st["whole_world"])
        self.assertEqual((mx - plan.ox) % 512, 0)
        self.assertEqual((mz - plan.oz) % 512, 0)
        i0, j0 = int((mx - plan.ox) / 64), int((mz - plan.oz) / 64)
        self.assertTrue(i0 <= 100 and i0 + 512 >= 300 and j0 <= 700 and j0 + 512 >= 800, (i0, j0))
        wl.configure()

    def test_small_world_is_its_own_window(self):
        world(8192)
        plan = tw.Plan()
        lo = np.full((128, 128), SEA + 50.0, np.float32)
        mx, mz, st = tw.choose_window(lo, plan)
        self.assertEqual((mx, mz, st["whole_world"]), (-2048.0, -2048.0, True))
        bits = tw.cull_bits(lo, plan, mx, mz)
        self.assertEqual(bits.shape, (512, 512))
        self.assertTrue(bits[:384].all() and bits[:, 128:].all())               # outside the 128 x 128 cells of the world: water
        self.assertFalse(bits[384:, :128].any())                                # inside: all land (50 m)
        wl.configure()


class Vanilla(unittest.TestCase):
    def test_vanilla_layout_is_not_a_world(self):
        wl.configure()
        self.assertFalse(tw.is_world())


class WholeWorldFlag(unittest.TestCase):
    @unittest.skipUnless(HAVE_VANILLA, "vanilla extracts missing")
    def test_a_heightmap_baked_for_the_three_field_layout_can_still_be_a_world(self):
        tmp = tempfile.mkdtemp(prefix="b2a_ww_")
        try:
            wl.configure(4096, (-2048, -2048))                                  # maps extents still vanilla's: JC3_WORLD has 3 fields
            self.assertEqual(wl.env(), "4096,-2048,-2048")
            self.assertFalse(tw.is_world())
            hm, a = synthetic(tmp, 4096, pillars)
            out = os.path.join(tmp, "out")
            side = tw.bake([out, "0", "0", "--heightmap", hm, "--state", os.path.join(tmp, "st"), "--slices", "15", "--whole-world"], lambda *x: None)
            self.assertEqual(side["plan"]["size"], 4096)
            self.assertEqual(side["plan"]["origin"], [-2048, -2048])
            self.assertEqual(side["ocean_mask_x"], -2048.0)
            self.assertEqual(os.path.getsize(os.path.join(out, "terrain", "global_heightfield.rawc")), 512 * 512 * 4)
        finally:
            wl.configure()
            shutil.rmtree(tmp, ignore_errors=True)


class StepModule(unittest.TestCase):
    def test_no_function_of_steps_maps_shadows_a_module_import(self):
        """The world-maps print in do_maps reads `json`; an `import json` further down the same function made it a local (UnboundLocalError in a build)."""
        import symtable
        src = open(os.path.join(HERE, "steps", "maps.py"), encoding="utf-8").read()
        top = symtable.symtable(src, "maps.py", "exec")
        self.assertIn("json", [s.get_name() for s in top.get_symbols() if s.is_imported()])

        def walk(t):
            for ch in t.get_children():
                if ch.get_type() == "function":
                    for name in ("json", "os"):
                        try:
                            s = ch.lookup(name)
                        except KeyError:
                            continue
                        self.assertFalse(s.is_local() and not s.is_parameter() and s.is_referenced() and s.is_imported(),
                                         "%s() imports %s locally (shadows the module import)" % (ch.get_name(), name))
                walk(ch)

        walk(top)


class Guards(unittest.TestCase):
    def test_free_ram_and_the_stop(self):
        f = tw.free_ram_gb()
        if f is None:
            self.skipTest("free RAM not readable here")
        self.assertGreater(f, 0.0)
        tw.check_ram(0.0, "x")                                                   # off
        tw.check_ram(0.001, "x")
        with self.assertRaises(MemoryError):
            tw.check_ram(1e6, "the test")

    def test_priority_values(self):
        self.assertTrue(tw.set_priority("normal"))
        self.assertFalse(tw.set_priority("fast"))

    @unittest.skipUnless(os.name == "nt", "Windows priority classes")
    def test_below_normal_really_applies(self):
        import subprocess
        code = ("import sys; sys.path.insert(0, %r); import terrain_gen_maps_world as tw, os, subprocess; ok = tw.set_priority('below'); "
                "print(ok, subprocess.run(['powershell', '-NoProfile', '-Command', '(Get-Process -Id %%d).PriorityClass' %% os.getpid()], "
                "capture_output=True, text=True).stdout.strip())" % os.path.join(WS, "tools", "re"))
        out = subprocess.run([sys.executable, "-E", "-P", "-c", code], capture_output=True, text=True).stdout.split()
        self.assertEqual(out, ["True", "BelowNormal"])


if __name__ == "__main__":
    unittest.main()
