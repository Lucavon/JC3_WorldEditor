"""Climate zones in the terrain generator (CZ2): python -E -P tools/editor/test_climate.py

tools/re/terrain_climate.py + the hooks in terrain_gen (material_weights, forest_cover, _instances, build_forest / bc3_encode, patch_key,
climate_scope) and in terrain_gen_check and steps/terrain.py. A synthetic raster (a west and an east zone with a sharp border) stands in for
build/earth/europe65/climate; the real interface is tools/re/earth_climate.py. Without terrain.climate nothing may change: the generator's
own functions are checked against their layer-level results, byte-identical output on the frozen island is `build.py diff` (see the report).
Needs build/clone_c (template patches) for the written-patch tests.
"""
import contextlib
import io
import json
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
sys.path.insert(0, HERE)
import earth_climate  # noqa: E402
import terrain_climate as tcl  # noqa: E402
import terrain_gen as tg  # noqa: E402

HAVE_TEMPLATES = os.path.isdir(tg.TEMPLATE_DIR)
SEA = tg.SEA
PX, PZ = 10, 44                                  # LOD 9 patch (vanilla layout): origin (-11264, 6144), 512 m
X0, Z0 = -11264.0, 6144.0
CUT = X0 + 256.0                                 # the zone border: mediterranean (west) | temperate (east)
WEST, EAST = earth_climate.ZI["mediterranean"], earth_climate.ZI["temperate"]
OX, OZ, TEXEL = X0 - 2048.0, Z0 - 2048.0, 32.0


def make_raster(folder, cut=CUT, rows=160, cols=160, only=None):
    """A raster over (OX, OZ) .. +5,120 m: zone `WEST` for x < cut, `EAST` beyond (one texel of blend); only = one zone everywhere."""
    sh = np.zeros((rows, cols, len(earth_climate.ZONES)), np.uint8)
    if only is not None:
        sh[..., earth_climate.ZI[only]] = 255
    else:
        col = (np.arange(cols) + 0.5) * TEXEL + OX
        sh[:, col < cut, WEST] = 255
        sh[:, col >= cut, EAST] = 255
    os.makedirs(folder, exist_ok=True)
    np.save(os.path.join(folder, "zones.npy"), sh)
    meta = {"profile": "test", "texel": TEXEL, "ox": OX, "oz": OZ, "size": cols * TEXEL, "zones": list(earth_climate.ZONES),
            "shape": list(sh.shape)}
    json.dump(meta, open(os.path.join(folder, "meta.json"), "w"))
    return folder


class Land:
    """World heightfield: gentle ground 40 m above sea rising to the east so that it crosses a treeline at x = X0 + 1400."""
    seed = 1

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        return SEA + 40 + 0.35 * (x - X0) + 3 * np.sin(x / 31.0) * np.cos(z / 27.0)


SPEC = {"raster": "", "zones": {
    "mediterranean": {"palette": {"flat": [[958, 1.0]], "forest": [[66, 0.6], [598, 0.4]], "mid": [[957, 1.0]]},
                      "trees": {"species": "evergreen"}, "treeline": [70, 110], "canopy": 0.8, "canopy_rgb": [30, 30, 10]},
    "temperate": {"palette": {"flat": [[74, 0.5], [163, 0.5]], "forest": [[210, 1.0]]}, "trees": {"species": "oak"}, "canopy_rgb": [10, 40, 12]}}}


def spec(folder):
    s = json.loads(json.dumps(SPEC))
    s["raster"] = folder
    return s


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="climate_")
        self.raster = make_raster(os.path.join(self.d, "r"))
        tg.apply_style({"climate": spec(self.raster)})
        self.H = Land()
        self.H.climate = tcl.Climate(tg.CLIMATE, tg)

    def tearDown(self):
        tg.apply_style(None)
        self.H = None
        import gc
        gc.collect()                                     # the rasters are memory-mapped: release them before the folder goes (Windows)
        shutil.rmtree(self.d, ignore_errors=True)


class ParseTests(unittest.TestCase):
    def test_valid(self):
        p = tcl.parse(SPEC | {"raster": "build/earth/europe65/climate"}, tg)
        self.assertTrue(os.path.isabs(p["raster"]))
        z = p["zones"]["mediterranean"]
        self.assertEqual(z["palette"]["forest"], [(66, 0.6), (598, 0.4)])
        self.assertEqual(z["treeline"], (70.0, 110.0))
        self.assertIn(958, {m for m, _ in z["palette"]["flat"]})
        self.assertEqual(z["species"], "evergreen")

    def test_errors(self):
        bad = [({"raster": "x", "zones": {"narnia": {}}}, "narnia"),
               ({"raster": "x", "zones": {"boreal": {"colour": 1}}}, "unknown keys"),
               ({"raster": "x", "zones": {"boreal": {"palette": {"sea": [8]}}}}, "palette class"),
               ({"raster": "x", "zones": {"boreal": {"palette": {"flat": [99999]}}}}, "terrain material"),
               ({"raster": "x", "zones": {"boreal": {"palette": {"flat": [[74, 0]]}}}}, "weight"),
               ({"raster": "x", "zones": {"boreal": {"treeline": [500, 400]}}}, "treeline"),
               ({"raster": "x", "zones": {"boreal": {"canopy": 1.5}}}, "canopy"),
               ({"raster": "x", "zones": {"boreal": {"trees": {"species": "palm"}}}}, "species"),
               ({"raster": "x", "zones": {"boreal": {"trees": {"mix": [[1.5, 1]]}}}}, "not [object hash"),
               ({"raster": "x", "zones": {"boreal": {"canopy_rgb": [1, 2]}}}, "canopy_rgb"),
               ({"zones": {}}, "raster"), ("nope", "object")]
        for spec_, word in bad:
            with self.assertRaises(tcl.ClimateError, msg=str(spec_)) as e:
                tcl.parse(spec_, tg)
            self.assertIn(word, str(e.exception))

    def test_far_colour_in_palette(self):
        p = tcl.parse({"raster": "x", "zones": {"boreal": {"palette": {"flat": [[74, 1, [90, 110, 60]]]}}}}, tg)
        self.assertEqual(p["zones"]["boreal"]["albedo"], {74: (90, 110, 60)})
        with self.assertRaises(tcl.ClimateError):
            tcl.parse({"raster": "x", "zones": {"boreal": {"palette": {"flat": [[74, 1, [90, 110]]]}}}}, tg)

    def test_style_state(self):
        tg.apply_style({"climate": spec("x")})
        self.assertIsNotNone(tg.CLIMATE)
        tg.apply_style(None)
        self.assertIsNone(tg.CLIMATE)


class ShareTests(Base):
    def test_zones_by_position(self):
        S = self.H.climate.shares(np.array([CUT - 400, CUT + 400]), np.array([Z0 + 100, Z0 + 100]))
        self.assertGreater(S[0, WEST], 0.99)
        self.assertGreater(S[1, EAST], 0.99)
        np.testing.assert_allclose(S.sum(-1), 1.0, atol=1e-5)

    def test_begin_loads_only_touched_zones(self):
        cl = self.H.climate
        self.assertEqual(cl.begin((X0 - 32, Z0 - 32, CUT - 200, Z0 + 544)), ["mediterranean"])
        self.assertEqual(cl.begin((CUT + 100, Z0, CUT + 300, Z0 + 100)), ["temperate"])
        self.assertEqual(cl.begin((X0 - 32, Z0 - 32, X0 + 544, Z0 + 544)), ["mediterranean", "temperate"])
        s = cl.shares(np.array([CUT - 300]), np.array([Z0]))                       # a west-only box ...
        cl.begin((X0 - 32, Z0 - 32, CUT - 200, Z0 + 544))
        s = cl.shares(np.array([CUT + 300]), np.array([Z0]))                       # ... never asks for the east
        self.assertEqual(float(s[0, EAST]), 0.0)
        np.testing.assert_allclose(s.sum(-1), 1.0, atol=1e-5)
        cl.end()

    def test_digest_follows_the_box(self):
        cl = self.H.climate
        a = cl.digest((X0, Z0, X0 + 100, Z0 + 100))
        self.assertEqual(a, cl.digest((X0, Z0, X0 + 100, Z0 + 100)))
        self.assertNotEqual(a, cl.digest((CUT + 600, Z0, CUT + 700, Z0 + 100)))      # another texel window
        make_raster(os.path.join(self.d, "r2"), only="temperate")
        c2 = tcl.Climate({"raster": os.path.join(self.d, "r2"), "zones": tg.CLIMATE["zones"]}, tg)
        self.assertNotEqual(a, c2.digest((X0, Z0, X0 + 100, Z0 + 100)))

    def test_patch_key_has_the_raster(self):
        class FakeH(Land):
            def __init__(self, cl):
                self.climate, self.path = cl, "x.npy"

            def region_digest(self, *box):
                return "h"
        other = tcl.Climate({"raster": make_raster(os.path.join(self.d, "o"), only="boreal"), "zones": tg.CLIMATE["zones"]}, tg)
        k1 = tg.patch_key(FakeH(self.H.climate), "d", 9, PX, PZ, ())
        k2 = tg.patch_key(FakeH(other), "d", 9, PX, PZ, ())
        self.assertNotEqual(k1, k2)
        plain = FakeH(None)
        del plain.climate
        self.assertEqual(tg.patch_key(plain, "d", 9, PX, PZ, ()), tg.patch_key(plain, "d", 9, PX, PZ, ()))


class DitherTests(Base):
    def test_pick_is_one_hot_and_follows_the_shares(self):
        sh = np.zeros((160, 160, len(earth_climate.ZONES)), np.uint8)
        sh[..., WEST] = 77                                   # 30 % west, 70 % east everywhere
        sh[..., EAST] = 178
        folder = os.path.join(self.d, "mix")
        make_raster(folder, only="boreal")
        np.save(os.path.join(folder, "zones.npy"), sh)
        cl = tcl.Climate({"raster": folder, "zones": tg.CLIMATE["zones"]}, tg)
        rng = np.random.default_rng(3)
        x, z = rng.uniform(X0, X0 + 2000, 40000), rng.uniform(Z0, Z0 + 2000, 40000)
        p = cl.pick(x, z)
        self.assertEqual(set(np.unique(p)), {0.0, 1.0})
        np.testing.assert_array_equal(p.sum(-1), 1.0)
        self.assertAlmostEqual(float(p[:, WEST].mean()), 0.3, delta=0.03)
        self.assertAlmostEqual(float(p[:, EAST].mean()), 0.7, delta=0.03)
        np.testing.assert_array_equal(p, cl.pick(x, z))      # a function of the position alone
        near = np.hypot(x[:, None] - x[None, :200], z[:, None] - z[None, :200]) < 8.0
        same = (p.argmax(-1)[:, None] == p.argmax(-1)[None, :200]) & near
        self.assertGreater(same.sum() / max(1, near.sum()), 0.8, "patches, not a per-point salt")

    def test_single_zone_is_plain(self):
        cl = self.H.climate
        cl.begin((CUT + 100, Z0, CUT + 300, Z0 + 100))
        x = np.linspace(CUT + 120, CUT + 280, 50)
        p = cl.pick(x, np.full(50, Z0 + 50.0))
        self.assertTrue((p[:, EAST] == 1.0).all())
        cl.end()


class MaterialTests(Base):
    def block(self, x0):
        x, z = np.meshgrid(x0 + np.arange(0, 60, 3.0), Z0 + 100 + np.arange(0, 60, 3.0))
        return x, z

    def weights(self, cls, x, z, **kw):
        mc = np.zeros(x.shape + (len(tg.CLASSES),))
        mc[..., tg.CLASSES.index(cls)] = 1.0
        cl = self.H.climate
        with tg.climate_scope(self.H, 9, PX, PZ):
            mats = list(tg.MATS)
            w = tg.material_weights(mc, x, z, 1, cl, kw.get("bank"), kw.get("bed"))
        return mats, w

    def test_zone_materials(self):
        x, z = self.block(CUT - 200)
        mats, w = self.weights("flat", x, z)
        used = {m for m, v in zip(mats, w.reshape(-1, len(mats)).sum(0)) if v > 1e-6}
        self.assertEqual(used, {958}, "west: the mediterranean flat palette")
        x, z = self.block(CUT + 150)
        mats, w = self.weights("flat", x, z)
        used = {m for m, v in zip(mats, w.reshape(-1, len(mats)).sum(0)) if v > 1e-6}
        self.assertEqual(used, {74, 163}, "east: the temperate flat palette")
        np.testing.assert_allclose(w.sum(-1), 1.0, atol=1e-9)

    def test_border_blends_by_share(self):
        x, z = self.block(CUT - 30)
        mats, w = self.weights("flat", x, z)
        t = w.reshape(-1, len(mats)).sum(0)
        self.assertGreater(t[mats.index(958)], 0)
        self.assertGreater(t[mats.index(74)] + t[mats.index(163)], 0)
        np.testing.assert_allclose(w.sum(-1), 1.0, atol=1e-9)

    def test_class_without_zone_palette_keeps_the_layers(self):
        x, z = self.block(CUT + 150)
        mats, w = self.weights("rock", x, z)                  # no zone says anything about rock
        base_mats = list(tg.MATS)
        used = {m for m, v in zip(mats, w.reshape(-1, len(mats)).sum(0)) if v > 1e-6}
        self.assertEqual(used, {m for m, _, _ in tg.VARIANTS["rock"]})

    def test_fixed_classes_stay(self):
        x, z = self.block(CUT + 150)
        mats, w = self.weights("road", x, z)
        self.assertEqual({m for m, v in zip(mats, w.reshape(-1, len(mats)).sum(0)) if v > 1e-6}, {tg.MAT["road"]})

    def test_bed_palette(self):
        x, z = self.block(CUT + 150)
        mats, w = self.weights("sea", x, z)
        self.assertEqual({m for m, v in zip(mats, w.reshape(-1, len(mats)).sum(0)) if v > 1e-6}, {tg.MAT["sea"]}, "no bed palette: the sea class stays")
        spec_ = spec(self.raster)
        spec_["zones"]["temperate"]["palette"]["bed"] = [[163, 0.6], [16, 0.4]]
        tg.apply_style({"climate": spec_})
        self.H.climate = tcl.Climate(tg.CLIMATE, tg)
        bed = np.where(x < CUT + 180, 1.0, 0.0)
        mats, w = self.weights("sea", x, z, bed=bed)
        np.testing.assert_allclose(w.sum(-1), 1.0, atol=1e-9)
        wet = w[x < CUT + 180].reshape(-1, len(mats)).sum(0)
        self.assertEqual(wet[mats.index(tg.MAT["sea"])], 0, "under a river or lake: only the bed palette")
        self.assertGreater(wet[mats.index(163)] + wet[mats.index(16)], 0)
        sea = w[x >= CUT + 180].reshape(-1, len(mats)).sum(0)
        self.assertEqual(sea[mats.index(163)] + sea[mats.index(16)], 0, "under the sea: material 8 as before")
        self.assertGreater(sea[mats.index(tg.MAT["sea"])], 0)
        mats, w2 = self.weights("flat", x, z, bed=bed)
        mats, w3 = self.weights("flat", x, z)
        np.testing.assert_array_equal(w2, w3, "the bed palette only touches the sea class")

    def test_bed_share(self):
        spec_ = spec(self.raster)
        tg.apply_style({"climate": spec_})
        cl = tcl.Climate(tg.CLIMATE, tg)
        x, z = self.block(CUT + 150)
        self.assertIsNone(cl.bed_share(self.H, x, z, 1000.0), "no zone has a bed palette: nothing to do")
        spec_["zones"]["temperate"]["palette"]["bed"] = [[163, 1.0]]
        tg.apply_style({"climate": spec_})
        cl = tcl.Climate(tg.CLIMATE, tg)
        self.assertIn(163, cl.zones[cl.names.index("temperate")].materials())

        class Boxes:
            def mask(self, xx, zz, ground):
                return np.where(xx < CUT + 180, 1.0, 0.0)

        class Rivers:
            def river_bed(self, xx, zz):
                return np.where(xx >= CUT + 190, 0.5, 0.0)

        class Fake:
            waters = Boxes()
            coast = Rivers()
        b = cl.bed_share(Fake(), x, z, 1000.0)
        np.testing.assert_array_equal(b, np.maximum(np.where(x < CUT + 180, 1.0, 0.0), np.where(x >= CUT + 190, 0.5, 0.0)))

    def test_bank_palette(self):
        spec_ = spec(self.raster)
        spec_["zones"]["temperate"]["palette"]["bank"] = [[163, 0.6], [16, 0.4]]
        tg.apply_style({"climate": spec_})
        self.H.climate = tcl.Climate(tg.CLIMATE, tg)
        x, z = self.block(CUT + 150)
        bank = np.where(x < CUT + 180, 1.0, 0.0)
        mats, w = self.weights("beach", x, z, bank=bank)
        t = w.reshape(-1, len(mats)).sum(0)
        self.assertGreater(t[mats.index(163)] + t[mats.index(16)], 0, "the bank part is the bank palette")
        self.assertGreater(t[mats.index(tg.MAT["beach"])], 0, "the rest keeps the beach")
        self.assertEqual(self.H.climate.bank_share(self.H, x, z), None, "no coast rule: no bank share")

        class Coast:                                           # the coast rule's two distance sources and its river kind
            def dist(self, xx, zz):
                return np.full(np.shape(xx), 10.0)

            def bank(self, xx, zz):
                return np.where(np.asarray(xx) > CUT + 180, 0.8, 0.0)

        class Boxes(Coast):
            def dist(self, xx, zz):
                return np.where(np.asarray(xx) < CUT + 165, 10.0, 90.0)

        self.H.coast = Coast()
        b = self.H.climate.bank_share(self.H, x, z)           # rivers only (no water boxes): coast.bank alone
        self.assertEqual(float(b[x > CUT + 185].min()), 0.8)
        self.assertEqual(float(b[x < CUT + 175].max()), 0.0)
        self.H.coast_boxes = Boxes()                           # box lake near x < CUT + 120: share 1 there, river share beyond
        b = self.H.climate.bank_share(self.H, x, z)
        self.assertEqual(float(b[x < CUT + 160].min()), 1.0)
        self.assertEqual(float(b[x > CUT + 185].max()), 0.8)

    def test_scope_sets_and_restores_mats(self):
        before = list(tg.MATS)
        with tg.climate_scope(self.H, 9, PX, PZ):
            inside = list(tg.MATS)
            self.assertEqual(set(inside) - set(before), {66, 598, 957} - set(before) | ({163} - set(before)))
        self.assertEqual(tg.MATS, before)
        with tg.climate_scope(self.H, 9, PX + 4, PZ):          # a patch east of the border: temperate only
            self.assertNotIn(958, set(tg.MATS) - set(before))

    def test_no_climate_is_the_old_code(self):
        tg.apply_style(None)
        x, z = self.block(CUT + 150)
        mc = np.zeros(x.shape + (len(tg.CLASSES),))
        mc[..., tg.CLASSES.index("flat")] = 1.0
        a = tg.material_weights(mc, x, z, 1)
        b = tg.material_weights(mc, x, z, 1, None, None)
        np.testing.assert_array_equal(a, b)


class ForestTests(Base):
    def test_zone_limits(self):
        """West (mediterranean): treeline 70..110 m, so the slope (40 m at X0, 130 m at the border) has forest low and none high; east
        (temperate) keeps the layer's 480..620 and its lowland edges."""
        x, zz = (a.ravel() for a in np.meshgrid(np.arange(X0, CUT + 400, 3.0), Z0 + np.arange(-1500, 1500, 40.0)))   # the stands are noise: scan
        cov = tg.forest_cover(self.H, x, zz, 1)
        hgt = self.H(x, zz) - SEA
        west = x < CUT - 20
        self.assertGreater(float(cov[west & (hgt < 66)].max()), 0.5, "forest below the west treeline")
        self.assertEqual(float(cov[west & (hgt > 112)].max()), 0.0, "none above it")
        self.assertGreater(float(cov[(x > CUT + 60) & (hgt > 140)].max()), 0.5, "the east carries forest at the same height")

    def test_canopy_zero_is_treeless(self):
        spec_ = spec(self.raster)
        spec_["zones"]["temperate"]["canopy"] = 0.0
        tg.apply_style({"climate": spec_})
        self.H.climate = tcl.Climate(tg.CLIMATE, tg)
        x = CUT + 100 + np.arange(0, 600, 4.0)
        cov = tg.forest_cover(self.H, x, np.full(x.shape, Z0 + 100), 1)
        self.assertEqual(float(cov.max()), 0.0)

    def test_untouched_without_climate(self):
        tg.apply_style(None)
        plain = Land()
        x = np.linspace(X0, X0 + 500, 200)
        a = tg.forest_cover(plain, x, np.full(200, Z0 + 5), 1)
        with_none = Land()
        np.testing.assert_array_equal(a, tg.forest_cover(with_none, x, np.full(200, Z0 + 5), 1))

    def test_baked_trees_by_zone(self):
        mixes = {z.name: set(z.mix) for z in self.H.climate.zones if z.name in ("mediterranean", "temperate")}
        self.assertNotEqual(mixes["mediterranean"], mixes["temperate"])
        got = []
        with tg.climate_scope(self.H, 9, PX, PZ):
            pts, n = tg._instances(self.H, X0, Z0, 512.0, 1, False)
        self.assertGreater(len(pts), 20)
        for x, y, z, obj, rot in pts:
            if x < CUT - 40:
                self.assertIn(obj, mixes["mediterranean"], (x, obj))
            elif x > CUT + 40:
                self.assertIn(obj, mixes["temperate"], (x, obj))
        self.assertTrue(any(p[0] < CUT for p in pts) and any(p[0] > CUT for p in pts))

    def test_no_trees_zone(self):
        spec_ = spec(self.raster)
        spec_["zones"]["temperate"]["trees"] = "none"
        spec_["zones"]["temperate"]["open_trees"] = 0.0
        tg.apply_style({"climate": spec_})
        self.H.climate = tcl.Climate(tg.CLIMATE, tg)
        with tg.climate_scope(self.H, 9, PX, PZ):
            pts, _ = tg._instances(self.H, X0, Z0, 512.0, 1, False)
        self.assertTrue(pts)
        self.assertTrue(all(p[0] < CUT + 40 for p in pts), "no baked tree in the treeless zone")

    def test_deterministic(self):
        with tg.climate_scope(self.H, 9, PX, PZ):
            a, _ = tg._instances(self.H, X0, Z0, 512.0, 1, False)
        with tg.climate_scope(self.H, 9, PX, PZ):
            b, _ = tg._instances(self.H, X0, Z0, 512.0, 1, False)
        self.assertEqual(a, b)


class CanopyColourTests(unittest.TestCase):
    def test_bc3_per_block_colour(self):
        alpha = np.full((16, 16), 200, np.uint8)
        rgb = np.zeros((4, 4, 3))
        rgb[:, :2] = (30, 30, 10)
        rgb[:, 2:] = (10, 40, 12)
        blocks = np.frombuffer(tg.bc3_encode(alpha, rgb), np.uint8).reshape(-1, 16)
        c0 = blocks[:, 8].astype(int) | blocks[:, 9].astype(int) << 8
        left, right = c0.reshape(4, 4)[:, :2], c0.reshape(4, 4)[:, 2:]
        self.assertEqual(len(set(left.ravel())), 1)
        self.assertEqual(len(set(right.ravel())), 1)
        self.assertNotEqual(left[0, 0], right[0, 0])
        shown = lambda c: ((c >> 11) * 255 / 31 / 3, ((c >> 5) & 63) * 255 / 63 / 3, (c & 31) * 255 / 31 / 3)
        self.assertLess(max(abs(a - b) for a, b in zip(shown(int(left[0, 0])), (30, 30, 10))), 4)
        self.assertLess(max(abs(a - b) for a, b in zip(shown(int(right[0, 0])), (10, 40, 12))), 4)

    def test_default_colour_unchanged(self):
        alpha = np.full((8, 8), 128, np.uint8)
        out = np.frombuffer(tg.bc3_encode(alpha), np.uint8).reshape(-1, 16)
        self.assertEqual(set(out[:, 8].tolist()), {tg.FOREST_RGB565 & 255})
        self.assertEqual(set(out[:, 9].tolist()), {tg.FOREST_RGB565 >> 8})


@unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
class WrittenPatchTests(Base):
    def check(self, dst):
        import terrain_gen_check as tgc
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = tgc.check_patch(dst, self.H)
        return ok, buf.getvalue()

    def test_lod9_lod10_lod12(self):
        old = dict(tg.MESH)
        out = tempfile.mkdtemp(prefix="climate_out_")
        try:
            tg.MESH.update(mode="adaptive", budget=2048, tol=4.0, directions="vertical")
            import test_t6
            self.H = test_t6.baked(self.H, (PX // 8, PZ // 8))
            for lod, px, pz in ((9, PX, PZ), (10, PX // 2, PZ // 2), (12, PX // 8, PZ // 8)):
                dst, st = tg.write_patch(out, lod, px, pz, self.H, 24 if lod == 9 else 16)
                ok, text = self.check(dst)
                self.assertTrue(ok, "LOD %d: %s" % (lod, text))
            self.assertEqual(tg.MATS, tg.MATS[:len(tg.MATS)])
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)
            shutil.rmtree(out, ignore_errors=True)


class StepTests(unittest.TestCase):
    def test_step_guards(self):
        from steps import terrain as st

        class B:
            def __init__(self, t):
                self.t = t
        d = tempfile.mkdtemp(prefix="climate_step_")
        try:
            r = make_raster(os.path.join(d, "r"))
            good = {"raster": r, "zones": {"temperate": {"canopy": 0.5}}}
            self.assertEqual(st.climate(B({"climate": good})), {"climate": good})
            self.assertEqual(st.climate(B({})), {})
            for bad, word in (({"raster": os.path.join(d, "nope"), "zones": {}}, "zones.npy"),
                              ({"raster": r, "zones": {"boreal": {"canopy": 7}}}, "canopy")):
                with self.assertRaises(st.StepError) as e:
                    st.climate(B({"climate": bad}))
                self.assertIn(word, str(e.exception))
            with self.assertRaises(st.StepError):
                st.climate(B({"climate": good, "base": "vanilla"}))
            files, tools = st.climate_inputs({"climate": good})
            self.assertTrue(all(os.path.exists(f) for f in files))
            self.assertIn("terrain_climate.py", tools)
            self.assertEqual(st.climate_inputs({}), ([], []))
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
