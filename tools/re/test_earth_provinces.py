"""Tests for earth_provinces (E2: regions, provinces, restart points) on synthetic rasters, no downloaded data needed (~20 s); the last class
checks the generated build/earth/europe65/regions.json when it exists.
Run: python -E -P -m unittest discover -s tools/re -p "test_earth_provinces.py"  (from workspace/)."""
import json
import math
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earth_provinces as ep  # noqa: E402
import earth_vec as ev  # noqa: E402
from earth_proj import PROFILES  # noqa: E402

W65, W32 = PROFILES["europe65"], PROFILES["europe32"]
PX = 8.0
# build_borders' own defaults (default_params) for a window at the origin: 80 m map units, 60 m smoothing, 240 m spacing
BORDER_PARAMS = {"raster_m": PX, "pda_unit_m": 80.0, "smooth_m": 60.0, "spacing_units": 3.0, "min_step_units": 1.1, "merge_units": 0.4,
                 "max_step_m": 252.0, "pda_nudge": True, "origin_m": (0.0, 0.0)}


def unit(i, a3, region="west", px=0):
    return {"id": i, "a3": a3, "key": a3, "record": "Province_" + a3, "region": region, "props": {"NAME_EN": a3}, "px": px, "merged": []}


def circle(h, w, cy, cx, r, val, out=None):
    out = np.zeros((h, w), np.uint8) if out is None else out
    yy, xx = np.mgrid[:h, :w]
    out[(yy - cy) ** 2 + (xx - cx) ** 2 <= r * r] = val
    return out


class Raster(unittest.TestCase):
    def test_nearest_label_matches_brute_force(self):
        rng = np.random.default_rng(3)
        src = np.zeros((70, 90), np.uint8)
        pts = [(int(rng.integers(70)), int(rng.integers(90)), 1 + k % 3) for k in range(14)]
        for y, x, v in pts:
            src[y, x] = v
        near, d5 = ep.nearest_label(src)
        yy, xx = np.mgrid[:70, :90]
        D = np.stack([np.hypot(yy - y, xx - x) for y, x, _ in pts])
        order = np.sort(D, 0)
        best = D.argmin(0)
        lab = np.array([v for _, _, v in pts], np.uint8)[best]
        clear = (order[1] - order[0]) > 0.06 * np.maximum(order[0], 1.0)            # not within the metric's error of a tie
        self.assertTrue((near[clear] == lab[clear]).all())
        err = np.abs(d5 / 5.0 - order[0])
        self.assertLess(float(err.max() / max(order[0].max(), 1)), 0.03)

    def test_checkerboards_are_removed(self):
        F = np.zeros((6, 6), np.uint8)
        F[2, 2] = F[3, 3] = 5
        F[2, 3] = F[3, 2] = 7
        n = ep.fix_pinches(F)
        self.assertGreater(n, 0)
        a, b, c, d = F[:-1, :-1], F[:-1, 1:], F[1:, :-1], F[1:, 1:]
        self.assertFalse(((a == d) & (b == c) & (a != b)).any())

    def test_pocket_is_filled_and_enclave_gets_a_slit(self):
        P = np.zeros((60, 80), np.uint8)
        P[5:55, 5:75] = 1                                   # host
        P[20:24, 30:34] = 0                                 # a pocket of nobody
        P[30:36, 50:56] = 2                                 # an enclave of another province
        P, notes = ep.fill_holes(P, {"slit_px": 3})
        self.assertEqual({n["kind"] for n in notes}, {"pocket_filled", "slit"})
        units = [unit(1, "HOST"), unit(2, "ENC")]
        self.assertEqual(ep.check_partition(P, units), [])
        self.assertTrue((P[20:24, 30:34] == 1).all())
        self.assertGreater(int((P == 2).sum()), 36)         # the slit belongs to the enclave
        L, n = ev.label_components(P == 2, 4)
        self.assertEqual(n, 1)

    def test_diagonal_pocket_counts_as_hole(self):
        P = np.zeros((20, 20), np.uint8)
        P[3:17, 3:17] = 1
        P[10, 10] = 0
        P[2, 2] = 0                                          # the pocket touches nothing; and a corner-only link below
        P[9:11, 9:11] = 1
        P[9, 9] = 0
        P[8, 8] = 0                                          # (9, 9) joins the outside only through a diagonal chain
        P[:8, :8] = 0
        P2, notes = ep.fill_holes(P.copy(), {"slit_px": 3})
        self.assertEqual(ep.check_partition(P2, [unit(1, "A")]), [])

    def test_exclave_rules(self):
        lab = np.zeros((160, 360), np.uint8)
        circle(160, 360, 80, 60, 40, 1, lab)                  # main body of unit 1
        circle(160, 360, 80, 300, 20, 1, lab)                 # big exclave (area ~1250 px)
        circle(160, 360, 20, 200, 3, 1, lab)                  # tiny exclave far away
        circle(160, 360, 80, 140, 5, 2, lab)                  # unit 2, close to unit 1's buffer
        units = [unit(1, "AAA", px=int((lab == 1).sum())), unit(2, "BBB", px=int((lab == 2).sum()))]
        params = {"raster_m": PX, "sea_buffer_m": 8 * PX, "own_min_m2": 600 * PX * PX}
        P, near, d5, dec = ep.resolve_parts(lab, units, params, log=lambda *a: None)
        self.assertEqual(sorted(d["decision"] for d in dec), ["dropped", "own"])
        self.assertEqual(len(units), 3)
        self.assertEqual(units[2]["part_of"], "AAA")
        P, _ = ep.clean_partition(P, lab, dict(params, slit_px=3), log=lambda *a: None)
        self.assertEqual(ep.check_partition(P, units), [])

    def test_sea_goes_to_the_nearest_land_but_not_to_context(self):
        lab = np.zeros((40, 100), np.uint8)
        lab[:, 10:20] = 1
        lab[:, 70:80] = ep.CONTEXT
        P, near, d5 = ep.assign_sea(lab, 12)
        self.assertTrue((P[:, 20:32] == 1).all() and (P[:, 8:10] == 1).all())
        self.assertTrue((P[:, 33:] == 0).all())               # beyond the buffer
        lab2 = np.zeros((40, 100), np.uint8)
        lab2[:, 10:20] = 1
        lab2[:, 40:50] = ep.CONTEXT
        P2, _, _ = ep.assign_sea(lab2, 40)
        self.assertTrue((P2[:, 20:30] == 1).all())            # midway line at x = 30: the context side stays unowned
        self.assertTrue((P2[:, 31:40] == 0).all())

    def test_region_cells_follow_the_nearest_land_and_context_blocks(self):
        lab = np.zeros((40, 120), np.uint8)
        lab[:, 5:10] = 1
        lab[:, 110:115] = 2
        lab[:, 55:60] = ep.CONTEXT
        units = [unit(1, "AAA", region="north"), unit(2, "BBB", region="west")]
        P, _, _ = ep.assign_sea(lab, 3)
        R = ep.region_raster(lab, P, units, {})
        self.assertTrue((R[:, 10:30] == 1).all())
        self.assertTrue((R[:, 40:54] == 0).all())
        self.assertTrue((R[:, 90:109] == 2).all())
        self.assertTrue((R[:, 62:80] == 0).all())             # nearer to the context land than to the province: nobody's
        self.assertTrue((R[:, 55:60] == 0).all())


class Borders(unittest.TestCase):
    def setUp(self):
        self.params = dict(BORDER_PARAMS)

    def partition(self):
        F = np.zeros((70, 110), np.uint8)
        F[10:60, 10:60] = 1
        F[10:60, 60:100] = 2
        circle(70, 110, 35, 80, 12, 3, F)                    # a province inside province 2? no: its own disc touching nothing but 2
        F[10:60, 10:60][np.arange(50)[:, None] < np.arange(50)[None, :] - 20] = 201   # a diagonal wedge of a region cell inside province 1
        return F

    def test_neighbours_share_identical_points(self):
        F = np.zeros((50, 120), np.uint8)
        F[5:45, 5:60] = 1
        F[5:45, 60:115] = 2
        F[5:45, 59:61][np.arange(40) % 7 == 0] = 1          # a ragged border
        chains, w1 = ep.build_borders(np.pad(F, 1), self.params, log=lambda *a: None)
        l1 = ep.link_loops(ep.chain_items(chains, lambda L: L == 1))
        l2 = ep.link_loops(ep.chain_items(chains, lambda L: L == 2))
        self.assertEqual((len(l1), len(l2)), (1, 1))
        s1 = {tuple(np.round(p, 6)) for p in l1[0]}
        s2 = {tuple(np.round(p, 6)) for p in l2[0]}
        self.assertGreater(len(s1 & s2), 4)
        shared = [c for c in chains if {c["right"], c["left"]} == {1, 2}]
        self.assertEqual(len(shared), 1)                      # one chain between the two provinces: the border is traced once
        for lp in (l1[0], l2[0]):
            self.assertLessEqual(float(np.hypot(*(np.roll(lp, -1, 0) - lp).T).max()), BORDER_PARAMS["max_step_m"] / PX + 1e-9)

    def test_loop_area_matches_pixels_and_orientation_is_free(self):
        F = np.zeros((60, 60), np.uint8)
        circle(60, 60, 30, 30, 22, 4, F)
        chains, w1 = ep.build_borders(np.pad(F, 1), self.params, log=lambda *a: None)
        loops = ep.link_loops(ep.chain_items(chains, lambda L: L == 4))
        self.assertEqual(len(loops), 1)
        # a 350 m island: a ring of ~12 points 88 m apart (the record is a spline through them; the chords lose 1 - sin(2pi/n)/(2pi/n))
        self.assertLess(abs(abs(ep.poly_area(loops[0])) - (F == 4).sum()) / (F == 4).sum(), 0.06)
        self.assertTrue(chains[0]["ring"])                    # an island in the sea has no junction

    def test_region_loop_is_made_of_the_same_chains_as_its_provinces(self):
        F = np.zeros((60, 120), np.uint8)
        F[5:55, 5:50] = 1
        F[5:55, 50:90] = 2
        F[5:55, 90:115] = 201                                # region cell (region 1) next to province 2
        chains, w1 = ep.build_borders(np.pad(F, 1), self.params, log=lambda *a: None)
        reg = ep.link_loops(ep.chain_items(chains, lambda L: L in (1, 2, 201)))
        p1 = ep.link_loops(ep.chain_items(chains, lambda L: L == 1))
        p2 = ep.link_loops(ep.chain_items(chains, lambda L: L == 2))
        self.assertEqual(len(reg), 1)
        rs = {tuple(np.round(p, 6)) for p in reg[0]}
        # province 1 sits on the region's outer boundary except for its border with province 2: its outer vertices are the region's
        outer1 = [tuple(np.round(p, 6)) for p in p1[0] if tuple(np.round(p, 6)) in rs]
        self.assertGreater(len(outer1), 3)
        self.assertAlmostEqual(abs(ep.poly_area(reg[0])), abs(ep.poly_area(p1[0])) + abs(ep.poly_area(p2[0])) + (F == 201).sum(), delta=0.03 * (F > 0).sum())

    def test_dp_keeps_the_tolerance_and_subdivision_the_step(self):
        t = np.linspace(0, 2 * math.pi, 400)
        p = np.stack([100 * np.cos(t), 100 * np.sin(t)], 1)
        k = ep.dp_simplify(p, 0.375)
        self.assertLess(len(k), 80)
        q = p[k]
        d = [min(_seg_dist(pt, q[i], q[i + 1]) for i in range(len(q) - 1)) for pt in p]
        self.assertLess(max(d), 0.376)
        line = np.stack([np.arange(101.0), np.zeros(101)], 1)                 # 100 px open chain
        out = ep.simplify_chain(line, False, 3.0, 30.0, 11.0)
        self.assertEqual(len(out), 4)                                           # round(100 / 30) = 3 equal steps
        self.assertTrue(np.allclose(out[0], line[0]) and np.allclose(out[-1], line[-1]))     # the junctions stay
        steps = np.hypot(*np.diff(out, axis=0).T)
        self.assertTrue(np.allclose(steps, steps[0]))
        short = ep.simplify_chain(line[:31], False, 3.0, 30.0, 11.0)          # 30 px chain: one step of 30 px
        self.assertGreaterEqual(float(np.hypot(*np.diff(short, axis=0).T).min()), 5.0 - 1e-9)
        ring = np.stack([20 * np.cos(np.linspace(0, 2 * math.pi, 126)), 20 * np.sin(np.linspace(0, 2 * math.pi, 126))], 1)
        r = ep.simplify_chain(ring, True, 2.0, 30.0, 11.0)
        self.assertTrue(np.allclose(r[0], r[-1]) and len(r) >= 5)               # closed ring, >= 4 distinct points

    def test_pda_poly_counts_repeats_and_step_backs(self):
        q, rep, rev = ep.pda_poly([(0, 0), (10, 0), (100, 0), (100, 100), (170, 100), (100, 100), (0, 100)], 80.0)
        self.assertEqual(q, [(0, 0), (0, 0), (1, 0), (1, 1), (2, 1), (1, 1), (0, 1)])   # floor(x / 80 + 0.5)
        self.assertEqual((rep, rev), (1, 1))                                    # (0,0) twice; (1,1) -> (2,1) -> (1,1) steps back

    def test_staircase_is_smoothed_before_simplifying(self):
        F = np.zeros((90, 90), np.uint8)
        for y in range(10, 80):                              # a diagonal edge: 1 pixel steps
            F[y, 10 + (y - 10) // 1:80] = 1
        chains, w1 = ep.build_borders(np.pad(F, 1), self.params, log=lambda *a: None)
        diag = max(chains, key=lambda c: len(c["v"]))
        self.assertLess(len(diag["pts"]), len(diag["v"]) / 4)

    def test_crossings_are_found(self):
        bow = np.array([[0, 0], [10, 10], [10, 0], [0, 10]], float)
        self.assertEqual(ep.segments_cross_count(bow), 1)
        sq = np.array([[0, 0], [10, 0], [10, 10], [0, 10]], float)
        self.assertEqual(ep.segments_cross_count(sq), 0)


def _seg_dist(p, a, b):
    d = b - a
    t = 0.0 if not d.any() else max(0.0, min(1.0, float(((p - a) @ d) / (d @ d))))
    return float(np.hypot(*(p - a - t * d)))


class Geometry(unittest.TestCase):
    def loop(self, mask):
        chains, w1 = ep.build_borders(np.pad(mask.astype(np.uint8), 1), dict(BORDER_PARAMS), log=lambda *a: None)
        lp = ep.link_loops(ep.chain_items(chains, lambda L: L == 1))[0]
        return ep.loop_world(W65, lp, PX)

    def test_pole_of_a_rectangle_and_a_c_shape(self):
        m = np.zeros((60, 200), bool)
        m[10:50, 10:190] = True
        x, z, d = ep.pole_of_inaccessibility(m, m, self.loop(m), W65.ox, W65.oz, PX)
        self.assertAlmostEqual(d, 20 * PX, delta=1.2 * PX)
        self.assertGreater(x, W65.ox + 10 * PX + 18 * PX)
        c = np.zeros((120, 120), bool)
        c[10:110, 10:110] = True
        c[35:85, 40:110] = False                              # a C open to the east: the pole lies in the thick west arm or a corner arm
        lp = self.loop(c)
        x, z, d = ep.pole_of_inaccessibility(c, c, lp, W65.ox, W65.oz, PX)
        self.assertTrue(bool(ep.points_in_poly(lp, [x], [z])[0]))
        self.assertGreater(d, 12 * PX)                         # the arms are 25-30 px thick
        self.assertFalse(40 * PX < x - W65.ox < 110 * PX and 35 * PX < z - W65.oz < 85 * PX)

    def test_engine_inside_many_equals_the_scalar_model(self):
        import settlement_place as sp
        t = np.linspace(0, 2 * math.pi, 41)[:-1]
        r = 300 + 120 * np.sin(5 * t)
        lp = np.stack([r * np.cos(t), r * np.sin(t)], 1)
        cw = int(ep.poly_area(lp) > 0)
        pts = np.vstack([lp, lp[:3]])
        c = (10.0, 1024.0, -5.0)
        r2 = float(((pts[:, 0] - c[0]) ** 2 + (pts[:, 1] - c[2]) ** 2).max())
        rng = np.random.default_rng(5)
        xs, zs = rng.uniform(-500, 500, 300), rng.uniform(-500, 500, 300)
        got = ep.engine_inside_many(lp, cw, c, r2, xs, zs)
        want = [bool(sp.spline_inside([tuple(p) for p in lp], cw, c, r2, [float(x)], [float(z)])[0]) for x, z in zip(xs, zs)]
        self.assertEqual(got.tolist(), want)
        self.assertTrue(got.any() and not got.all())

    def test_points_in_poly_and_distance(self):
        sq = np.array([[0, 0], [100, 0], [100, 100], [0, 100]], float)
        self.assertEqual(ep.points_in_poly(sq, [50, 150, -1], [50, 50, 50]).tolist(), [True, False, False])
        self.assertAlmostEqual(float(ep.dist_to_loop_many(sq, [50], [30])[0]), 30.0)

    def test_raster_overlap_ignores_touching_loops(self):
        a = np.array([[0, 0], [100, 0], [100, 100], [0, 100]], float)
        b = a + [100, 0]
        c = a + [50, 0]
        self.assertEqual(ep.raster_overlap(a, b), 0)
        self.assertGreater(ep.raster_overlap(a, c), 10)


class Tables(unittest.TestCase):
    def test_regions_and_merges(self):
        self.assertEqual(ep.REGION_KEYS, ["north", "west", "south", "east", "caucasus"])
        for a3 in ("TUR", "CYP", "GEO", "ARM", "AZE"):
            self.assertEqual(ep.COUNTRY_REGION[a3], "caucasus")
        self.assertEqual(ep.COUNTRY_REGION["RUS"], "east")
        self.assertEqual(ep.COUNTRY_REGION["ISL"], "north")
        self.assertEqual(ep.COUNTRY_REGION["LIE"], "west")
        p65, p32 = ep.default_params(W65), ep.default_params(W32)
        self.assertEqual((p65["merge"]["VAT"], p65["merge"]["MCO"]), ("ITA", "FRA"))
        self.assertNotIn("SMR", p65["merge"])                  # E4: San Marino stays at 65 km, merges at 32 km
        self.assertEqual(p32["merge"]["SMR"], "ITA")
        self.assertNotIn("LIE", p65["merge"])
        self.assertAlmostEqual(p32["sea_buffer_m"], p65["sea_buffer_m"] / 2)
        self.assertAlmostEqual(p32["own_min_m2"], p65["own_min_m2"] / 4)

    def test_language_order_and_fallback(self):
        self.assertEqual(len(ep.LANGS), 11)
        self.assertEqual(ep.LANGS[:2], ("en", "fr"))
        n = ep.names11("X", fr="Y")
        self.assertEqual((n["en"], n["fr"], n["de"], n["es-419"]), ("X", "Y", "X", "X"))
        ne = ep.ne_names({"NAME_EN": "Czechia", "NAME_DE": "Tschechien", "NAME_FR": "-99", "NAME_ES": "Chequia", "NAME_RU": ""})
        self.assertEqual((ne["de"], ne["fr"], ne["ru"], ne["es-419"], ne["ar"]), ("Tschechien", "Czechia", "Czechia", "Chequia", "Czechia"))

    def test_part_names_match_by_host_and_distance(self):
        self.assertEqual(ep.part_name("ITA", 9.0, 40.1)[0], "Sardinia")
        self.assertEqual(ep.part_name("FRA", 9.1, 42.2)[0], "Corsica")
        self.assertIsNone(ep.part_name("ESP", 9.0, 40.1)[0])           # right place, wrong host
        self.assertIsNone(ep.part_name("ITA", 20.0, 40.1)[0])

    def test_stable_ids(self):
        self.assertEqual(ep.stable_id("province/FRA"), ep.stable_id("province/FRA"))
        self.assertNotEqual(ep.stable_id("province/FRA"), ep.stable_id("province/DEU"))
        self.assertTrue(ep.stable_id("x").startswith("ent_") and len(ep.stable_id("x")) == 16)


class RegionPlace(unittest.TestCase):
    """The generated entities as region_place specs: patched fast geometry, label point as Center, shared region borders."""

    def doc(self):
        sq = lambda x0, z0, x1, z1: [[x0, 0, z0], [(x0 + x1) / 2, 0, z0], [x1, 0, z0], [x1, 0, (z0 + z1) / 2], [x1, 0, z1], [(x0 + x1) / 2, 0, z1],
                                       [x0, 0, z1], [x0, 0, (z0 + z1) / 2]]
        mk = lambda i, kind, name, parent, pts, cen, extra=None: {"id": i, "kind": kind, "name": name, "parent": parent, "pos": [0, 0, 0], "yaw": 0, "gen": "earth",
                                                                 "props": dict({"label": name, "names": {l: name + "-" + l for l in ep.LANGS}, "points": pts, "center": cen}, **(extra or {}))}
        return {"entities": [
            mk("ent_r1", "region", "Region_T1", "$layer", sq(0, 0, 200, 100), [60, 50]),
            mk("ent_r2", "region", "Region_T2", "$layer", sq(200, 0, 400, 100), [300, 50]),           # touches region 1 along x = 200
            mk("ent_p1", "province", "Province_T1", "ent_r1", sq(0, 0, 100, 100), [50, 50]),
            mk("ent_p2", "province", "Province_T2", "ent_r1", sq(100, 0, 200, 100), [150, 50]),
            mk("ent_p3", "province", "Province_T3", "ent_r2", sq(200, 0, 400, 100), [300, 50]),
            {"id": "ent_rp1", "kind": "restart_point", "name": "rp_t1", "parent": "ent_p1", "pos": [50, 1030, 50], "yaw": 0, "gen": "earth", "props": {"ground": False}},
        ]}

    def test_spec_check_region_and_centres(self):
        """region_place itself: the entity's label point is the Center, touching regions do not overlap, a real overlap still does."""
        try:
            import region_place as rp
        except Exception as e:                                           # noqa: BLE001
            self.skipTest("region_place not importable: %s" % e)
        import copy
        doc = self.doc()
        spec, _ = ep.to_specs(doc, "t")
        self.assertEqual(len(spec["regions"]), 2)
        self.assertEqual(spec["regions"][0]["region"]["name"], "t_Region_T1")
        g = copy.deepcopy(spec["regions"][0])
        rp.prepare(g)
        self.assertEqual(g["_fields"][2][0], 60)                           # the label point, not the mean of the border points
        self.assertEqual(g["provinces"][0]["_fields"][2][0], 50)
        pts = g["_loop"] + g["_loop"][:3]
        self.assertAlmostEqual(g["_fields"][3], max((x - 60) ** 2 + (z - 50) ** 2 for x, z in pts))
        err, warn = rp.check_region(g)
        self.assertEqual(err, [])
        self.assertTrue(any("no restart point" in w for w in warn))       # province 2 has none
        g2 = copy.deepcopy(spec["regions"][1])
        rp.prepare(g2)
        self.assertFalse(rp.overlap(g["_loop"], g2["_loop"]))              # touching along x = 200 is not an overlap
        shifted = [(x + 60, z) for x, z in g["_loop"]]
        self.assertTrue(rp.overlap(shifted, g2["_loop"]))                  # 60 m deep into region 2 is
        g3 = copy.deepcopy(spec["regions"][0])
        g3["provinces"][0]["center"] = [500.0, 500.0]                      # a label point outside its own border is an error
        rp.prepare(g3)
        self.assertTrue(any("outside its own border" in e for e in rp.check_region(g3)[0]))

    def test_names_per_language_and_the_old_form(self):
        try:
            import region_place as rp
        except Exception as e:                                           # noqa: BLE001
            self.skipTest("region_place not importable: %s" % e)
        self.assertEqual(rp.texts11("A"), ["A"] * 11)
        self.assertEqual(rp.texts11({"en": "A", "de": "B"})[:3], ["A", "A", "B"])
        self.assertEqual(rp.texts11(list("abcdefghijk"))[10], "k")
        with self.assertRaises(AssertionError):
            rp.texts11(["only", "two"])

    def test_loop_fast_inside_equals_original(self):
        try:
            import region_place as rp0
        except Exception as e:                                           # noqa: BLE001
            self.skipTest("region_place not importable: %s" % e)
        orig_inside, orig_dist = rp0.inside, rp0.dist_to_loop
        doc = self.doc()
        loop = [(p[0], p[2]) for p in doc["entities"][2]["props"]["points"]]
        with ep.Patched(doc, "t") as rp:
            rng = np.random.default_rng(2)
            for x, z in rng.uniform(-20, 120, (50, 2)):
                self.assertEqual(rp.inside(loop, float(x), float(z)), orig_inside(loop, float(x), float(z)))
                self.assertAlmostEqual(rp.dist_to_loop(loop, float(x), float(z)), orig_dist(loop, float(x), float(z)), places=6)
        self.assertIs(rp0.inside, orig_inside)


class Generated(unittest.TestCase):
    """build/earth/europe65/regions.json (written by `earth_provinces.py build`); skipped when it has not been built."""

    @classmethod
    def setUpClass(cls):
        p = os.path.join(ep.out_dir(W65), "regions.json")
        if not os.path.exists(p):
            raise unittest.SkipTest("regions.json not built")
        with open(p, encoding="utf-8") as fh:
            cls.doc = json.load(fh)
        cls.ents = cls.doc["entities"]

    def kinds(self, k):
        return [e for e in self.ents if e["kind"] == k]

    def test_counts_and_tags(self):
        self.assertEqual(len(self.kinds("region")), 5)
        self.assertGreaterEqual(len(self.kinds("province")), 50)
        self.assertTrue(all(e["gen"] == "earth" for e in self.ents))
        self.assertEqual(len({e["id"] for e in self.ents}), len(self.ents))
        self.assertEqual({r["props"]["gen_key"] for r in self.kinds("region")}, set(ep.REGION_KEYS))

    def test_microstates_and_places(self):
        keys = {p["props"]["gen_key"] for p in self.kinds("province")}
        self.assertNotIn("VAT", keys)
        self.assertNotIn("MCO", keys)
        for k in ("SMR", "LIE", "AND", "MLT", "LUX", "FRO", "KOS", "RUS", "TUR", "CYP", "GEO", "ARM", "AZE"):
            self.assertIn(k, keys)
        self.assertNotIn("CYN", keys)                                     # Northern Cyprus is folded into Cyprus

    def test_loops(self):
        for e in self.kinds("region") + self.kinds("province"):
            pts = np.array([(p[0], p[2]) for p in e["props"]["points"]])
            self.assertGreaterEqual(len(pts), 4)
            self.assertLessEqual(float(np.hypot(*(np.roll(pts, -1, 0) - pts).T).max()), 252.05, e["name"])   # region_place refuses > 256 m
            q, rep, rev = ep.pda_poly(pts, 80.0)
            self.assertLessEqual(rev, 1, e["name"])                           # the PDA's stroker hung on borders that step back

    def test_restart_points_are_inside_their_province_and_above_sea(self):
        byid = {e["id"]: e for e in self.ents}
        for r in self.kinds("restart_point"):
            self.assertGreaterEqual(r["pos"][1], 1024.0 + 3.0)
            prov = byid[r["parent"]]
            lp = np.array([(p[0], p[2]) for p in prov["props"]["points"]])
            self.assertTrue(bool(ep.points_in_poly(lp, [r["pos"][0]], [r["pos"][2]])[0]))
            self.assertGreaterEqual(float(ep.dist_to_loop_many(lp, [r["pos"][0]], [r["pos"][2]])[0]), 32.0)

    def test_every_province_has_all_names(self):
        for e in self.kinds("region") + self.kinds("province"):
            self.assertEqual(set(e["props"]["names"]), set(ep.LANGS))
            self.assertTrue(all(e["props"]["names"][l] for l in ep.LANGS))


if __name__ == "__main__":
    unittest.main()
