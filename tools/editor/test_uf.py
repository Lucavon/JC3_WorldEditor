"""UF-6: the builder's side of the overlap rule against the fixture the editor's suite reads too (run_uf_tests.gd): godot/editor/tests/fixtures/overlap/cases.json.
Run from workspace/:  python -m unittest tools.editor.test_uf"""
import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import region_place  # noqa: E402


class Parity(unittest.TestCase):
    def test_the_fixture(self):
        with open(os.path.join(WS, "godot", "editor", "tests", "fixtures", "overlap", "cases.json"), encoding="utf-8") as f:
            cases = json.load(f)["cases"]
        for c in cases:
            a, b = [tuple(p) for p in c["a"]], [tuple(p) for p in c["b"]]
            with self.subTest(c["name"]):
                self.assertEqual(region_place.overlap_area(a, b) > 0, c["overlap"])
                self.assertEqual(region_place.overlap_area(b, a) > 0, c["overlap"])
                self.assertEqual(region_place.overlap(a, b), c["overlap"])

    def test_a_long_shared_border_stays_cheap(self):
        """A 400 km border of 4,000 points shared by two provinces, as Europe's are."""
        import math
        zig = [(1000.0 * i / 10, 40.0 * math.sin(i / 5.0)) for i in range(4001)]
        a = zig + [(400000.0, 50000.0), (0.0, 50000.0)]
        b = zig + [(400000.0, -50000.0), (0.0, -50000.0)]
        t = time.time()
        self.assertEqual(region_place.overlap_area(a, b), 0)
        self.assertLess(time.time() - t, 5.0)


class SchemaAgreesWithTheBuilder(unittest.TestCase):
    """A field must not say "applied, with a warning" for a value the build then refuses."""

    def defs(self, rel):
        with open(os.path.join(HERE, "schema", rel), encoding="utf-8") as f:
            return {d["name"]: d for d in json.load(f)["props"]}

    def test_the_refusals_are_the_builders(self):
        sys.path.insert(0, HERE)
        from steps import terrain
        island = self.defs("layers/island.json")
        d = island["terrain.mesh_budget"]
        self.assertEqual((d["hard_min"], d["hard_max"]), terrain.MESH_BUDGET[:2])
        for k in ("vegetation.near_range", "vegetation.near_density"):
            self.assertEqual((island[k]["hard_min"], island[k]["hard_max"]), terrain.NEAR_SCALE[k])
        water = self.defs("kinds/water_area.json")
        self.assertEqual((water["waves"]["hard_max"], water["swell"]["hard_max"]), (1, 1))
        rule = self.defs("kinds/traffic_rule.json")
        self.assertEqual((rule["time_start"]["hard_max"], rule["time_end"]["hard_max"]), (2359, 2359))


if __name__ == "__main__":
    unittest.main()
