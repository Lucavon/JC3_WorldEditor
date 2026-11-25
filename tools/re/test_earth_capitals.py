"""Tests for earth_capitals (E3) on a synthetic flat world with a river, no downloaded data needed (~5 s); the last class checks the generated
build/earth/europe65/capitals.json when it exists.
Run: python -E -P -m unittest discover -s tools/re -p "test_earth_capitals.py"  (from workspace/)."""
import json
import math
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earth_capitals as ec  # noqa: E402
import earth_provinces as ep  # noqa: E402
from earth_proj import PROFILES  # noqa: E402


class FakeCtx:
    """A flat 6 m world with a 30 m river along z = 130 m east of the origin; the library units get varied footprints."""

    def __init__(self):
        self.win = PROFILES["europe65"]
        self.boxes, self.discs = [], []
        self.lib = {}
        k = 0
        for ids in ec.UNITS.values():
            for u in ids:
                k += 1
                self.lib[u] = {"id": u, "footprint": [-4.0 - k % 5, -3.0 - k % 4, 4.0 + k % 6, 3.0 + k % 3]}
        self.x0 = ec.PROFILES["europe65"].ox

    def grid(self, x0, z0, nx, nz, step_m):
        h = np.full((nz, nx), 6.0)
        zs = z0 + np.arange(nz) * step_m
        h[np.abs(zs - 130.0)[:, None].repeat(nx, 1) < 15.0] = -2.0
        return h


class Geometry(unittest.TestCase):
    def test_corners_follow_the_yaw_convention(self):
        c = ec.rect_corners(0, 0, 20, 10, 0)
        self.assertEqual(sorted(set(np.round(c[:, 0]))), [-10.0, 10.0])
        c = ec.rect_corners(0, 0, 20, 10, 90)                               # +90 turns +X to -Z: the long side now runs along z
        self.assertEqual(sorted(set(np.round(c[:, 1]))), [-10.0, 10.0])
        d = ec.rect_corners(5, 5, 20, 10, 30)
        self.assertAlmostEqual(float(np.hypot(*(d[1] - d[0]))), 20.0)
        self.assertAlmostEqual(float(np.hypot(*(d[2] - d[1]))), 10.0)

    def test_rects_overlap(self):
        a = ec.rect_corners(0, 0, 10, 10, 0)
        self.assertTrue(ec.rects_overlap(a, ec.rect_corners(5, 0, 10, 10, 0)))
        self.assertFalse(ec.rects_overlap(a, ec.rect_corners(11, 0, 10, 10, 0)))
        self.assertTrue(ec.rects_overlap(a, ec.rect_corners(7, 7, 10, 10, 45)))
        self.assertFalse(ec.rects_overlap(a, ec.rect_corners(14, 14, 10, 10, 45)))

    def test_distance_to_quad(self):
        q = ec.rect_corners(0, 0, 10, 10, 0)
        self.assertEqual(ec._dist_to_quad(np.array([0.0, 0.0]), q), 0.0)
        self.assertAlmostEqual(ec._dist_to_quad(np.array([15.0, 0.0]), q), 10.0)
        self.assertAlmostEqual(ec._dist_to_quad(np.array([8.0, 9.0]), q), math.hypot(3, 4))

    def test_correlate_is_a_disc_sum(self):
        a = np.ones((60, 60))
        k = ec.disc_kernel(5)
        f = ec.correlate(a, k)
        self.assertAlmostEqual(float(f[30, 30]), float(k.sum()))
        self.assertLess(float(f[0, 0]), float(k.sum()))                      # the corner sees only a quarter

    def test_the_record_center_is_the_mean_of_the_listed_points(self):
        pts = ec.circle_points(ec.R_BORDER)
        self.assertEqual(len(pts), ec.N_BORDER)
        self.assertLessEqual(max(math.dist((p[0], p[2]), (q[0], q[2])) for p, q in zip(pts, pts[1:] + pts[:1])), 256.0)
        loop = [(p[0], p[2]) for p in pts]
        b = ec.border_bias()
        import region_place as rp
        _, _, centre, _ = rp.border_fields(loop)                               # the exporter's rule: mean of the loop + its first 3 points
        self.assertAlmostEqual(centre[0], b[0], delta=0.01)
        self.assertAlmostEqual(centre[2], b[1], delta=0.01)
        self.assertLess(math.hypot(*b), 30.0)                                  # 48 points keep it near the middle (16 would shift it 60 m)


class Layout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = FakeCtx()
        cls.prm = ec.default_params()
        cls.city = dict(ec.CITY["paris"], seed=5)
        cls.site = {"x": 0.0, "z": 0.0}
        cls.lay = ec.make_layout(cls.ctx, cls.city, cls.site, cls.prm)

    def test_count_and_roles(self):
        lay = self.lay
        self.assertIn("buildings", lay)
        self.assertGreaterEqual(len(lay["buildings"]), 50)
        self.assertLessEqual(len(lay["buildings"]), 80)
        units = {b["unit"] for b in lay["buildings"]}
        self.assertIn(ec.UNITS["church"][0], units)
        self.assertEqual(len(lay["chaos"]), 10)
        self.assertEqual(len(lay["districts"]), 4)

    def test_buildings_are_dry_clear_of_each_other_and_inside(self):
        quads = []
        for b in self.lay["buildings"]:
            L, W = ec.unit_dims(self.ctx, b["unit"])
            q = ec.rect_corners(b["x"], b["z"], L, W, b["yaw"])
            quads.append(q)
            self.assertTrue(all(math.hypot(x, z) <= ec.R_BORDER - 12 + 1e-6 for x, z in q))
            self.assertTrue((np.abs(q[:, 1] - 130.0) > 15.0).all(), "a corner in the river")
        for i in range(len(quads)):
            for j in range(i):
                self.assertFalse(ec.rects_overlap(quads[i], quads[j]))

    def test_center_stays_free(self):
        cx, cz = ec.border_bias()
        for b in self.lay["buildings"]:
            L, W = ec.unit_dims(self.ctx, b["unit"])
            self.assertGreater(ec._dist_to_quad(np.array([cx, cz]), ec.rect_corners(b["x"], b["z"], L, W, b["yaw"])), 10.0)
        self.assertEqual(self.lay["center"], [cx, cz])

    def test_chaos_props_are_clear_spaced_and_typed(self):
        ch = self.lay["chaos"]
        quads = [ec.rect_corners(b["x"], b["z"], *ec.unit_dims(self.ctx, b["unit"]), b["yaw"]) for b in self.lay["buildings"]]
        for c in ch:
            self.assertTrue(all(ec._dist_to_quad(np.array([c["x"], c["z"]]), q) >= self.prm["chaos_clear_m"] - 0.1 for q in quads))
            self.assertLessEqual(math.hypot(c["x"], c["z"]), ec.R_CITY)
            self.assertAlmostEqual(abs(c["z"] - 130.0) > 15.0, True)
        for i in range(len(ch)):
            for j in range(i):
                self.assertGreaterEqual(math.hypot(ch[i]["x"] - ch[j]["x"], ch[i]["z"] - ch[j]["z"]), self.prm["chaos_spacing_m"] - 0.1)
        self.assertEqual({c["type"] for c in ch}, {t for t, _, _, _ in ec.CHAOS_PROPS})
        self.assertTrue(all(c["with"] in ("prefab", "group") for c in ch))

    def test_wide_chaos_objects_have_room(self):
        """The whole vanilla chaos objects (objects_place "with": "chaos"): a fuel tank, generator and circuit breaker need their reach clear of
        every building and a flat dry disc."""
        terr = ec.Terrain(self.ctx, 0.0, 0.0, ec.R_BORDER + 60.0, self.prm)
        quads = [ec.rect_corners(b["x"], b["z"], *ec.unit_dims(self.ctx, b["unit"]), b["yaw"]) for b in self.lay["buildings"]]
        wide = [c for c in self.lay["chaos"] if c["type"] in ec.CHAOS_REACH]
        self.assertEqual({c["type"] for c in wide}, set(ec.CHAOS_REACH))
        for c in wide:
            reach = ec.CHAOS_REACH[c["type"]]
            self.assertTrue(all(ec._dist_to_quad(np.array([c["x"], c["z"]]), q) >= reach + 1.0 for q in quads), c["type"])
            self.assertTrue(ec.flat_disc(terr, c["x"], c["z"], reach, ec.CHAOS_DISC_RANGE_M), c["type"])

    def test_flat_disc_refuses_a_hill_and_water(self):
        class Hill(FakeCtx):
            def grid(self, x0, z0, nx, nz, step_m):
                h = super().grid(x0, z0, nx, nz, step_m)
                xs = x0 + np.arange(nx) * step_m
                zs = z0 + np.arange(nz) * step_m
                h[(np.abs(xs - 50.0)[None, :] < 12.0) & (np.abs(zs + 0.0)[:, None] < 12.0)] += 8.0
                return h
        terr = ec.Terrain(Hill(), 0.0, 0.0, 120.0, self.prm)
        self.assertFalse(ec.flat_disc(terr, 50.0, 0.0, 16.0, 3.0))           # on the hill
        self.assertFalse(ec.flat_disc(terr, 40.0, 0.0, 16.0, 3.0))           # the hill within the reach
        self.assertTrue(ec.flat_disc(terr, -80.0, -40.0, 16.0, 3.0))
        self.assertFalse(ec.flat_disc(terr, -40.0, 120.0, 16.0, 3.0))        # the river along z = 130

    def test_restart_spot(self):
        rp = self.lay["restart"]
        self.assertIsNotNone(rp)
        self.assertGreaterEqual(math.hypot(rp["x"] - self.lay["center"][0], rp["z"]) - 0, 0)
        self.assertTrue(0 <= rp["yaw"] < 360)

    def test_deterministic_per_seed(self):
        again = ec.make_layout(self.ctx, self.city, self.site, self.prm)
        self.assertEqual(json.dumps(again, sort_keys=True), json.dumps(self.lay, sort_keys=True))
        other = ec.make_layout(self.ctx, dict(self.city, seed=6), self.site, self.prm)
        self.assertNotEqual(json.dumps(other["buildings"]), json.dumps(self.lay["buildings"]))

    def test_too_rough_terrain_gives_no_city(self):
        class Rough(FakeCtx):
            def grid(self, x0, z0, nx, nz, step_m):
                rng = np.random.default_rng(1)
                return 6.0 + rng.uniform(-6, 6, (nz, nx))
        lay = ec.make_layout(Rough(), self.city, self.site, self.prm)
        self.assertTrue(lay is None or "failed" in lay)


class Entities(unittest.TestCase):
    def test_city_entities_schema(self):
        ctx = FakeCtx()
        city = dict(ec.CITY["rome"], seed=9)
        prm = ec.default_params()
        lay = ec.make_layout(ctx, city, {"x": 0.0, "z": 0.0}, prm)
        site = {"x": 1936.0, "z": 8368.0}
        ents = ec.city_entities(city, site, lay, ctx)
        kinds = {}
        for e in ents:
            kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
        self.assertEqual(kinds["group"], 1)
        self.assertEqual(kinds["settlement"], 1)
        self.assertEqual(kinds["building"], len(lay["buildings"]))
        self.assertEqual(kinds["prop"], len(lay["chaos"]))
        grp = ents[0]
        self.assertEqual((grp["parent"], grp["pos"]), ("$layer", [1936.0, 0, 8368.0]))
        st = next(e for e in ents if e["kind"] == "settlement")
        self.assertEqual((st["props"]["type"], st["props"]["counted"], st["props"]["label"]), (2, True, "Rome"))
        self.assertEqual(len(st["props"]["points"]), ec.N_BORDER)
        self.assertEqual(set(st["props"]["names"]), set(ep.LANGS))
        self.assertEqual(st["props"]["names"]["ru"], "Рим")
        self.assertTrue(all(e["parent"] == grp["id"] for e in ents[1:]))
        self.assertEqual(len({e["id"] for e in ents}), len(ents))
        self.assertEqual(len({e["name"] for e in ents}), len(ents))
        self.assertTrue(all("gen" not in e for e in ents))
        self.assertTrue(all(e["props"]["chaos"]["required"] for e in ents if e["kind"] == "prop"))
        self.assertEqual([e["id"] for e in ents], [e["id"] for e in ec.city_entities(city, site, lay, ctx)])      # ids are stable
        rp = next(e for e in ents if e["kind"] == "restart_point")
        self.assertEqual((rp["props"]["type"], rp["props"]["ground"]), (6, True))

    def test_names_and_params(self):
        for c in ec.CITIES:
            self.assertEqual(set(c["names"]), set(ep.LANGS))
            self.assertTrue(50 <= c["count"] <= 80)
        self.assertEqual({c["iso"] for c in ec.CITIES}, {"GBR", "FRA", "DEU", "ITA"})
        self.assertEqual(ec.CITY["berlin"]["names"]["ja"], "ベルリン")
        self.assertEqual(ec.R_BORDER, 400.0)

    def test_project_origins_are_distinct_free_cells(self):
        self.assertEqual(len(set(ec.CAP_ORIGINS.values())), 4)
        for ox, oz in ec.CAP_ORIGINS.values():
            self.assertEqual((ox + 16384) % 4096, 0)
            self.assertEqual((oz + 16384) % 4096, 0)


class Generated(unittest.TestCase):
    """build/earth/europe65/capitals.json (written by `earth_capitals.py build`); skipped when it has not been built."""

    @classmethod
    def setUpClass(cls):
        p = os.path.join(ep.out_dir(PROFILES["europe65"]), "capitals.json")
        if not os.path.exists(p) or not os.path.exists(os.path.join(ec.LIB, "index.json")):
            raise unittest.SkipTest("capitals.json or the house library is missing")
        with open(p, encoding="utf-8") as fh:
            cls.doc = json.load(fh)

    def test_counts(self):
        self.assertEqual([c["key"] for c in self.doc["cities"]], ["london", "paris", "berlin", "rome"])
        for c in self.doc["cities"]:
            self.assertTrue(50 <= c["buildings"] <= 80, c)
            self.assertGreaterEqual(c["chaos"], 8)
            self.assertLess(c["moved_m"], 200.0)
        self.assertTrue(self.doc["authored"])
        self.assertTrue(all("gen" not in e for e in self.doc["entities"]))

    def test_the_check_passes(self):
        self.assertTrue(ec.check("europe65", log=lambda *a: None)["ok"])


if __name__ == "__main__":
    unittest.main()
