"""earth_climate: the share raster and its reader, on synthetic classes (no downloaded data). Run: python -E -P tools/re/test_earth_climate.py"""
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earth_climate as ec  # noqa: E402
import earth_proj  # noqa: E402

WINDOW = earth_proj.PROFILES["europe65"]


def lookup_by_lon(rows, cols):
    """Everything west of 10 E is Cfb (15), east of it BWh (4), and south of 30 N sea (0): the three cases in one map."""
    lon = cols / float(ec.KG_PER_DEGREE) - 180.0
    lat = 90.0 - rows / float(ec.KG_PER_DEGREE)
    out = np.where(lon[None, :] < 10.0, 15, 4).astype(np.uint8)
    out = np.broadcast_to(out, (len(rows), len(cols))).copy()
    out[lat < 30.0, :] = 0
    return out


class Raster(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shares = ec.compute(lookup_by_lon, WINDOW, texel=256, ss=2, blur_m=512, arctic_lat=70.0, arctic_band_m=1024)
        cls.tmp = tempfile.TemporaryDirectory()
        ec.write(cls.tmp.name, ec.to_bytes(cls.shares), {"profile": "europe65", "texel": 256, "ox": float(WINDOW.ox), "oz": float(WINDOW.oz), "size": int(WINDOW.size)})
        cls.c = ec.load(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        del cls.c
        cls.tmp.cleanup()

    def at(self, lon, lat):
        x, z = WINDOW.lonlat_to_world(lon, lat)
        w = self.c.weights(np.array([x]), np.array([z]))[0]
        return {n: float(v) for n, v in zip(self.c.zones, w)}

    def test_shares_sum_to_one(self):
        np.testing.assert_allclose(self.shares.sum(axis=2), 1.0, atol=1e-9)
        x = np.linspace(WINDOW.ox, WINDOW.ox + WINDOW.size, 50)
        z = np.linspace(WINDOW.oz, WINDOW.oz + WINDOW.size, 50)
        np.testing.assert_allclose(self.c.weights(x, z).sum(axis=-1), 1.0, atol=1e-5)

    def test_zones_land_on_their_side(self):
        self.assertGreater(self.at(-2.0, 50.0)["temperate"], 0.99)
        self.assertGreater(self.at(25.0, 50.0)["desert"], 0.99)

    def test_row_zero_is_north(self):
        self.assertGreater(self.at(-2.0, 72.5)["arctic"], 0.99)
        self.assertEqual(self.at(-2.0, 50.0)["arctic"], 0.0)

    def test_sea_takes_the_land_around_it(self):
        """South of 30 N the map is sea: a coast of ours there must still get a zone, the one to its north."""
        w = self.at(-2.0, 27.0)
        self.assertGreater(w["temperate"], 0.9)
        self.assertAlmostEqual(sum(w.values()), 1.0, places=4)

    def test_blur_blends_the_border(self):
        mid = self.at(10.0, 50.0)
        self.assertGreater(mid["temperate"], 0.2)
        self.assertGreater(mid["desert"], 0.2)

    def test_arctic_overlay_scales_the_others(self):
        _, z_line = WINDOW.lonlat_to_world(0.0, 70.0)
        x = np.array([WINDOW.ox + 8000.0])
        w = self.c.weights(x, np.array([z_line]))[0]
        i = self.c.zones.index("arctic")
        self.assertGreater(w[i], 0.25)
        self.assertLess(w[i], 0.75)
        self.assertAlmostEqual(float(w.sum()), 1.0, places=5)

    def test_any_shape_and_outside_the_window(self):
        x = np.full((3, 4), -1e7)
        z = np.full((3, 4), 1e7)
        self.assertEqual(self.c.weights(x, z).shape, (3, 4, len(ec.ZONES)))
        self.assertEqual(self.c.weights(np.zeros(0), np.zeros(0)).shape, (0, len(ec.ZONES)))

    def test_weights_agree_with_a_box_read(self):
        """Reading one point or a whole box must give the same number: the window read is only an optimisation."""
        x, z = WINDOW.lonlat_to_world(10.0, 50.0)
        xs, zs = np.meshgrid(np.linspace(x - 700, x + 700, 21), np.linspace(z - 700, z + 700, 21))
        whole = self.c.weights(xs, zs)
        for r, col in ((0, 0), (10, 10), (20, 3)):
            one = self.c.weights(xs[r, col:col + 1], zs[r, col:col + 1])[0]
            np.testing.assert_allclose(one, whole[r, col], atol=1e-5)

    def test_zones_in_and_digest(self):
        x, z = WINDOW.lonlat_to_world(-2.0, 50.0)
        self.assertEqual(self.c.zones_in(x - 256, z - 256, x + 256, z + 256), [self.c.zones.index("temperate")])
        x2, z2 = WINDOW.lonlat_to_world(10.0, 50.0)
        wide = self.c.zones_in(x2 - 256, z2 - 256, x2 + 256, z2 + 256)
        self.assertIn(self.c.zones.index("temperate"), wide)
        self.assertIn(self.c.zones.index("desert"), wide)
        a = self.c.digest(x - 256, z - 256, x + 256, z + 256)
        self.assertEqual(a, self.c.digest(x - 256, z - 256, x + 256, z + 256))
        self.assertNotEqual(a, self.c.digest(x2 - 256, z2 - 256, x2 + 256, z2 + 256))


class Helpers(unittest.TestCase):
    def test_a_narrow_tundra_band_stays_and_leaves_no_trace(self):
        s = np.zeros((64, 64, len(ec.ZONES)))
        s[..., ec.ZI["temperate"]] = 1.0
        s[:, 31:33, ec.ZI["temperate"]] = 0.0
        s[:, 31:33, ec.ZI["tundra"]] = 1.0
        out = ec.blend(s, 8, 1)
        self.assertGreater(out[32, 32, ec.ZI["tundra"]], 0.4)
        self.assertLess(out[32, 20, ec.ZI["tundra"]], 1e-6)
        np.testing.assert_allclose(out.sum(axis=2), 1.0, atol=1e-9)

    def test_every_class_has_a_zone(self):
        t = ec.zone_table()
        for k in range(1, 31):
            self.assertLess(t[k], len(ec.ZONES), k)
        self.assertEqual(t[0], ec.SEA)
        self.assertEqual(sorted(set(ec.KOPPEN.values()) | {"arctic"}), sorted(ec.ZONES))

    def test_pull_push_keeps_valid_texels(self):
        s = np.zeros((8, 8, 2))
        s[:4, :, 0] = 1.0
        valid = np.zeros((8, 8), dtype=bool)
        valid[:4] = True
        out = ec.pull_push(s, valid)
        np.testing.assert_array_equal(out[:4], s[:4])
        np.testing.assert_allclose(out[4:].sum(axis=2), 1.0)

    def test_blur_keeps_a_constant(self):
        a = np.full((16, 16, 2), 0.25)
        np.testing.assert_allclose(ec.box_blur(a, 3), a)


if __name__ == "__main__":
    unittest.main()
