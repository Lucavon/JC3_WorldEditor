"""T4 tests: near vegetation layer guards/patch, vegetation dials, small-plant style key. python -m unittest tools.editor.test_t4"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import detail  # noqa: E402
import terrain_gen as tg  # noqa: E402
import terrain_gen_vegetation as tv  # noqa: E402


class NearLayers(unittest.TestCase):
    def test_vanilla_is_identity(self):
        van = tv.vanilla_layers()
        new, notes = tv.resolve_near({})
        self.assertEqual(new, van)
        self.assertEqual(notes, [])
        if os.path.exists(tv.VEG_INFO):
            data = open(tv.VEG_INFO, "rb").read()
            self.assertEqual(tv.patch(data, new), data)

    def test_scale_and_clamp(self):
        new, notes = tv.resolve_near({"density_scale": 1.5})
        self.assertEqual(new[0]["Density"], 6.0)               # vanilla's maximum
        self.assertTrue(any("channel 0" in n for n in notes))

    def test_thinning_ground_cover_is_noted(self):
        _, notes = tv.resolve_near({"density_scale": 0.8})
        self.assertTrue(any("ground-cover" in n for n in notes))
        _, notes = tv.resolve_near({"density_scale": 0.8, "layers": {"2": {"density": 0.4}, "8": {"density": 1.7}}})
        self.assertFalse(any("ground-cover" in n for n in notes))

    def test_widens_window(self):
        new, _ = tv.resolve_near({"layers": {"2": {"range": 40.0}}})
        self.assertGreater(new[2]["PatchMapWidth"], tv.vanilla_layers()[2]["PatchMapWidth"])

    def test_refusals(self):
        for spec in ({"layers": {"3": {"density": 9}}}, {"layers": {"3": {"range": 1}}}, {"layers": {"12": {"range": 50}}},
                     {"range_scale": 1.5, "layers": {"4": {"range": 1400}}}, {"layers": {"3": {"offset_radius": 5}}}):
            with self.assertRaises(tv.NearError, msg=spec):
                tv.resolve_near(spec)
        with self.assertRaises(tv.NearError):                  # total patch-map budget
            tv.resolve_near({"range_scale": 1.5})


class Dials(unittest.TestCase):
    def test_presets_complete_and_standard_is_today(self):
        for p in detail.PRESETS.values():
            self.assertEqual(set(p), set(detail.DIALS))
        self.assertEqual(detail.STANDARD["vegetation.tree_density"], 1.0)
        self.assertEqual(detail.STANDARD["vegetation.small_plants"], 0.0)
        with self.assertRaises(detail.DetailError):
            detail.guard("vegetation.small_plants", -1)


class Plants(unittest.TestCase):
    def test_style_key(self):
        tg.apply_style({"small_plants": 2})
        self.assertEqual(tg.SMALL_PLANTS, 2.0)
        tg.apply_style(None)
        self.assertEqual(tg.SMALL_PLANTS, 0.0)

    def test_slots(self):
        a = tg.plant_slots(74, 9)
        self.assertEqual(len(a), 512)


if __name__ == "__main__":
    unittest.main()
