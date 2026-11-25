"""Offline tests for the terrain package T1 (style: palette, species, trees, LOD 10; navmesh, shadows, PDA knobs).
From workspace/:  python -m unittest tools.editor.test_t1     No game; no patch is generated (the build acceptance is `build.py diff`).
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
RE = os.path.normpath(os.path.join(HERE, "..", "re"))
sys.path.insert(0, HERE)
sys.path.insert(0, RE)
import detail  # noqa: E402
import jc3proj  # noqa: E402
import terrain_gen as tg  # noqa: E402
import terrain_gen_materials as tgm  # noqa: E402
import terrain_gen_pda as pda  # noqa: E402
from steps import maps, navmesh, pda as pda_step, terrain as terrain_step  # noqa: E402
from steps.context import StepError  # noqa: E402


class FakeBuild:
    def __init__(self, layer):
        self.layer, self.t = layer, layer.get("terrain", {})
        self.detail = detail.Detail({}, layer, [])


def snapshot():
    return (dict(tg.MAT), {k: list(v) for k, v in tg.VARIANTS.items()}, list(tg.MATS), dict(tg.MAT_ALBEDO), dict(tg.TREES_FOREST),
            tg.TREELINE, tg.TREE_DENSITY, tg.LOD10_MATERIALS)


class StyleTests(unittest.TestCase):
    def tearDown(self):
        tg.apply_style(None)

    def test_default_style_is_todays_constants(self):
        before = snapshot()
        tg.apply_style({})
        self.assertEqual(snapshot(), before)
        tg.apply_style({"palette": {"flat": [74]}, "tree_density": 2})
        self.assertNotEqual(snapshot(), before)
        tg.apply_style(None)                                           # resets completely
        self.assertEqual(snapshot(), before)

    def test_palette_replaces_a_class(self):
        tg.apply_style({"palette": {"flat": [[74, 3], [958, 1]], "rock": 1009}})
        self.assertEqual([v[0] for v in tg.VARIANTS["flat"]], [74, 958])
        self.assertAlmostEqual(tg.VARIANTS["flat"][0][1], 0.75)
        self.assertNotIn("rock", tg.VARIANTS)                          # one material paints the class plainly
        self.assertEqual(tg.MAT["rock"], 1009)
        self.assertIn(958, tg.MATS)
        self.assertEqual(len(tg.MATS), len(set(tg.MATS)))

    def test_palette_guards(self):
        for bad, text in (({"nope": [74]}, "palette class"), ({"flat": [99999]}, "not a terrain material"),
                          ({"flat": [[74, 0]]}, "weight"), ({"flat": []}, "empty")):
            with self.assertRaises(ValueError) as c:
                tg.apply_style({"palette": bad})
            self.assertIn(text, str(c.exception))
        with self.assertRaises(ValueError):
            tg.apply_style({"species": "banana"})

    def test_every_palette_material_has_a_projection_type_and_albedo(self):
        tab = tgm.load()["materials"]
        self.assertGreaterEqual(len(tab), 500)
        for m in (74, 210, 276, 957, 1009):
            self.assertIn(m, tab)
        tg.apply_style({"palette": {"beach": [m for m in tab if tab[m]["proj"] == 5][:3]}})
        for m in tg.MATS:
            self.assertEqual(len(tg.MAT_ALBEDO[m]), 3)

    def test_species_presets(self):
        for sp in terrain_step.SPECIES:
            self.assertIn(sp, tg.SPECIES)
        base = dict(tg.TREES_FOREST)
        for sp in ("evergreen", "snow", "dead"):
            tg.apply_style({"species": sp})
            self.assertTrue(tg.TREES_FOREST, sp)                       # a preset must keep baked trees
            self.assertNotEqual(tg.TREES_FOREST, base, sp)
            tab = tgm.load()["materials"]
            own = [m for m, _, _ in tg.VARIANTS["forest"]] if "forest" in tg.VARIANTS else [tg.MAT["forest"]]
            for h in tg.TREES_FOREST:                                  # billboard objects of the preset's own materials only
                self.assertTrue(any(str(h) in (tab[m].get("tree_hashes") or {}) for m in own), (sp, h))
        tg.apply_style({"species": "oak"})
        self.assertEqual(tg.TREES_FOREST, base)

    def test_tree_mix_empty_material(self):
        self.assertEqual(tg.tree_mix([(8, 1.0)]), {})                  # sea floor grows no trees

    def test_treeline(self):
        tg.apply_style({"treeline": [200, 300]})
        self.assertEqual(tuple(tg.TREELINE), (200, 300))
        tg.apply_style(None)
        self.assertEqual(tg.TREELINE, (480, 620))

    def test_lod10_tint_neutral_for_unseen(self):
        unseen = next(m for m, r in tgm.load()["materials"].items() if "tint" not in r)
        self.assertEqual(tg.lod10_tint(unseen), (127, 127, 127))
        self.assertEqual(len(tg.lod10_tint(1009)), 3)


class StepGuardTests(unittest.TestCase):
    def test_terrain_style_defaults_are_empty(self):
        self.assertEqual(terrain_step.style(FakeBuild({"terrain": {}})), {})
        self.assertEqual(terrain_step.style(FakeBuild({"terrain": {}, "vegetation": {"tree_density": 1.0, "treeline": [480, 620],
                                                                                      "species": "oak", "far_forest": True}})), {})

    def test_terrain_style_values_and_guards(self):
        st = terrain_step.style(FakeBuild({"terrain": {"lod10_materials": True, "palette": {"flat": [74]}},
                                           "vegetation": {"tree_density": 0.5, "treeline": [300, 400], "species": "evergreen"}}))
        self.assertEqual(st["tree_density"], 0.5)
        self.assertEqual(st["treeline"], [300.0, 400.0])
        self.assertEqual((st["species"], st["lod10_materials"]), ("evergreen", True))
        self.assertEqual(terrain_step.style(FakeBuild({"terrain": {}, "vegetation": {"tree_density": 9, "treeline": [0, 5000]}}))["tree_density"], 9.0)     # UF-1: past the usual range: the editor warns
        for veg in ({"tree_density": -1}, {"treeline": [600, 500]}, {"species": "x"}):
            with self.assertRaises(StepError):
                terrain_step.style(FakeBuild({"terrain": {}, "vegetation": veg}))
        with self.assertRaises(StepError):
            terrain_step.style(FakeBuild({"terrain": {"palette": {"flat": [99999]}}}))

    def test_navmesh_layer_dials_and_floor(self):
        b = FakeBuild({"terrain": {}, "navmesh": {"step": 16, "max_slope": 50, "floor": 0.5}})
        navmesh.layer_dials(b)
        self.assertEqual((b.detail.base["navmesh.step"], b.detail.base["navmesh.max_slope"]), (16, 50))
        self.assertEqual(b.detail.patch("navmesh.step", 0, 0, 512), 16)
        self.assertEqual(navmesh.floor(b), 0.5)
        self.assertEqual(navmesh.floor(FakeBuild({"terrain": {}})), navmesh.FLOOR)
        for nm in ({"step": 4}, {"max_slope": -1}):
            with self.assertRaises(StepError):
                navmesh.layer_dials(FakeBuild({"terrain": {}, "navmesh": nm}))
        with self.assertRaises(StepError):
            navmesh.floor(FakeBuild({"terrain": {}, "navmesh": {"floor": "high"}}))

    def test_shadows_and_pda(self):
        self.assertEqual(maps.shadows(FakeBuild({"terrain": {}})), (True, 8.0))
        self.assertEqual(maps.shadows(FakeBuild({"terrain": {}, "shadows": {"terrain": False, "bias": 4}})), (False, 4.0))
        self.assertEqual(maps.shadows(FakeBuild({"terrain": {}, "shadows": {"bias": 100}})), (True, 100.0))     # UF-1
        for sh in ({"bias": -100}, {"terrain": "no"}):
            with self.assertRaises(StepError):
                maps.shadows(FakeBuild({"terrain": {}, "shadows": sh}))
        self.assertEqual(pda_step.style(FakeBuild({"terrain": {}})), (None, {}))
        lv, st = pda_step.style(FakeBuild({"terrain": {}, "pda": {"levels": ["3", "world"], "land": [10, 20, 30], "hillshade": 0.5}}))
        self.assertEqual((lv, st["land"], st["hillshade"]), (["world", "3"], [10.0, 20.0, 30.0], 0.5))
        for p in ({"levels": ["9"]}, {"levels": []}, {"land": [1, 2]}, {"land": [1, 2, 300]}, {"light_elevation": 0}):
            with self.assertRaises(StepError):
                pda_step.style(FakeBuild({"terrain": {}, "pda": p}))


class PdaStyleTests(unittest.TestCase):
    def tearDown(self):
        pda.apply_style(None)

    def test_style_applies_and_resets(self):
        base = (pda.LAND[0].copy(), pda.LAND[1].copy(), pda.LIGHT.copy(), pda.LINE_RGB["road"].copy())
        pda.apply_style({"land": [1, 2, 3], "hillshade": 2, "light_elevation": 45, "road": [9, 9, 9]})
        self.assertEqual(list(pda.LAND[0]), [1, 2, 3])
        self.assertAlmostEqual(float(pda.LAND[1][0]), base[1][0] * 2)
        self.assertAlmostEqual(float(pda.LIGHT[1]), 0.70710678, 5)
        self.assertEqual(list(pda.LINE_RGB["road"]), [9, 9, 9])
        pda.apply_style(None)
        self.assertTrue((pda.LAND[0] == base[0]).all() and (pda.LAND[1] == base[1]).all() and (pda.LIGHT == base[2]).all())
        self.assertTrue((pda.LINE_RGB["road"] == base[3]).all())


class SchemaTests(unittest.TestCase):
    def test_island_schema_has_the_t1_properties(self):
        names = {p["name"] for p in jc3proj.load_schema()["layer_kinds"]["island"]["props"]}
        for n in ("vegetation.tree_density", "vegetation.treeline", "vegetation.species", "vegetation.far_forest", "terrain.palette",
                  "terrain.lod10_materials", "shadows.terrain", "shadows.bias", "pda.levels", "pda.land", "navmesh.step",
                  "navmesh.max_slope", "navmesh.floor"):
            self.assertIn(n, names)

    def test_terrain_constants_exposed_names_exist(self):
        names = {p["name"] for p in jc3proj.load_schema()["layer_kinds"]["island"]["props"]}
        d = json.load(open(os.path.join(HERE, "schema", "constants", "Terrain.json"), encoding="utf-8"))
        for k, v in d["exposed"].items():
            self.assertIn(v, names, k)
        for tier in ("derived", "constants", "hardcoded"):
            for k, v in d[tier].items():
                self.assertTrue(v, "%s %s: a reason is required" % (tier, k))

    def test_defaults_in_schema_match_the_code(self):
        props = {p["name"]: p for p in jc3proj.load_schema()["layer_kinds"]["island"]["props"]}
        self.assertEqual(props["vegetation.treeline"]["default"], terrain_step.TREELINE)
        self.assertEqual(props["shadows.bias"]["default"], maps.BIAS)
        self.assertEqual(props["navmesh.floor"]["default"], navmesh.FLOOR)
        self.assertEqual(props["navmesh.step"]["default"], navmesh.DEFAULTS["navmesh.step"])
        self.assertEqual(props["navmesh.max_slope"]["default"], navmesh.DEFAULTS["navmesh.max_slope"])
        self.assertEqual(list(props["pda.land"]["default"]), [round(float(v), 1) for v in pda._STYLE0[0][0]])
        self.assertEqual(list(props["pda.sea_shallow"]["default"]), [float(v) for v in pda._STYLE0[3]])
        self.assertEqual(list(props["pda.road"]["default"]), [float(v) for v in pda._LINE0["road"]])


if __name__ == "__main__":
    unittest.main()
