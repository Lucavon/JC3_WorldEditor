"""Tests for earth_lakes (lake boxes that hide in the ground) on synthetic worlds. Run: python -E -P -m unittest discover -s tools/re -p "test_earth_lakes.py"."""
import math
import os
import sys
import types
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earth_lakes as el  # noqa: E402
import earth_vec as ev  # noqa: E402

PX = 2.0
Q = el.params(None)


def ellipse(cx, cz, rx, rz, n=96):
    t = np.linspace(0, 2 * math.pi, n, endpoint=False)
    ring = np.stack([cx + rx * np.cos(t), cz + rz * np.sin(t)], 1)
    return np.vstack([ring, ring[:1]])


class FakePlan:
    """What carve() reads: .lakes (PolySet) and .rects (i0, j0, i1, j1, level, lake index)."""

    def __init__(self, rings_list, rects):
        self.lakes = ev.PolySet([[r] for r in rings_list], [{} for _ in rings_list])
        self.rects = np.array(rects, np.float64).reshape(-1, 6)


class FakeHf:
    """The generator's heightfield as ground_warnings sees it: bilinear heights + 1,024 over the Earth frame (row 0 = Z min)."""

    def __init__(self, a, ox=0.0, oz=0.0):
        self.a, self.x0, self.z0 = a, ox, oz
        self.w, self.d = (a.shape[1] - 1) * PX, (a.shape[0] - 1) * PX

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        u = np.clip((x - self.x0) / PX, 0, self.a.shape[1] - 1)
        v = np.clip((z - self.z0) / PX, 0, self.a.shape[0] - 1)
        i0, j0 = np.minimum(np.floor(u).astype(int), self.a.shape[1] - 2), np.minimum(np.floor(v).astype(int), self.a.shape[0] - 2)
        fu, fv = u - i0, v - j0
        a = self.a
        return 1024.0 + ((a[j0, i0] * (1 - fu) + a[j0, i0 + 1] * fu) * (1 - fv) + (a[j0 + 1, i0] * (1 - fu) + a[j0 + 1, i0 + 1] * fu) * fv)


def real_ground_warnings(a, rect, level, depth):
    """terrain_gen_water.ground_warnings (the rule of the build's 'rim below the water surface' warnings) on a fake heightfield."""
    try:
        import terrain_gen_water as tw
    except Exception as e:                                       # pragma: no cover
        raise unittest.SkipTest("terrain_gen_water not importable: %s" % e)
    i0, j0, i1, j1 = rect
    box = ("lake", "tag", (i0 + i1) * PX / 2, 1024.0 + level, (j0 + j1) * PX / 2, (i1 - i0) * PX, (j1 - j0) * PX, depth)
    stub = types.ModuleType("terrain_gen")
    stub.heightfield = lambda cx, cz, heightmap=None: FakeHf(a)
    old = sys.modules.get("terrain_gen")
    sys.modules["terrain_gen"] = stub
    try:
        return tw.ground_warnings([box], "x.npy", (0, 0))
    finally:
        if old is None:
            del sys.modules["terrain_gen"]
        else:
            sys.modules["terrain_gen"] = old


def world(n=520, m=440, level=20.0, lowland=True, seed=5):
    """A valley that rises to both sides (natural ground), a lowland strip 8 m below the lake in the west, noise; row index = z, column = x."""
    rng = np.random.default_rng(seed)
    z, x = np.mgrid[0:m, 0:n].astype(np.float64)
    h = level - 3.0 + 0.05 * np.abs(z - m / 2) * 2.0 + 0.002 * (x - n / 2) ** 2 / 10.0
    h += ev.box_mean(rng.normal(0, 1.0, (m, n)), 9) * 3.0
    if lowland:
        h[:, 100:150] = np.minimum(h[:, 100:150], level - 8.0)       # a lowland strip 8 m under the lake, running into the rectangle's west edge
    return h.astype(np.float32)


def lake_setup(level=20.0, lowland=True):
    h = world(level=level, lowland=lowland)
    m, n = h.shape
    ring = ellipse(260, 220, 110, 55)
    bbox = (ring[:, 0].min(), ring[:, 1].min(), ring[:, 0].max(), ring[:, 1].max())
    rect = el.rect_for(bbox, Q)
    plan = FakePlan([ring], [(*rect, level, 0)])
    return h, plan, rect, ring


class Profiles(unittest.TestCase):
    def test_depth_is_smooth_monotone_and_capped(self):
        d = el.depth(np.linspace(0, 200, 400), Q)
        self.assertLess(float(d[0]), 0.7)
        self.assertTrue((np.diff(d) >= -1e-9).all())
        self.assertLessEqual(float(d.max()), Q["depth_max"] + 1e-6)
        self.assertLess(float(np.abs(np.diff(d)).max()), Q["depth_slope"] * 0.5 + 1e-3)       # a gentle bed: no step between samples 0.5 m apart

    def test_bank_rises_from_the_waterline_to_full_height_within_the_reach(self):
        b = el.bank(np.linspace(0, 100, 400), Q, PX)
        self.assertAlmostEqual(float(b[0]), Q["bank_m"], places=6)
        self.assertAlmostEqual(float(b[-1]), Q["bank_m"] + Q["bank_rise_m"], places=6)
        self.assertTrue((np.diff(b) >= -1e-9).all())
        reach = Q["margin_nodes"] * PX
        self.assertAlmostEqual(float(el.bank(np.array([reach]), Q, PX)[0]), Q["bank_m"] + Q["bank_rise_m"], places=6)   # the rim is at full height


class RectFor(unittest.TestCase):
    def test_rect_surrounds_the_bbox_with_the_margin_on_integer_nodes(self):
        i0, j0, i1, j1 = el.rect_for((10.3, 20.6, 50.2, 80.9), Q)
        self.assertEqual((i0, j0, i1, j1), (10 - Q["margin_nodes"], 20 - Q["margin_nodes"], 51 + Q["margin_nodes"], 81 + Q["margin_nodes"]))


class Carve(unittest.TestCase):
    def setUp(self):
        self.level = 20.0
        self.h0, self.plan, self.rect, self.ring = lake_setup(self.level)
        self.sea = np.zeros(self.h0.shape, bool)
        self.h = self.h0.copy()
        self.carved = el.carve(self.h, self.sea, self.plan, 0, 0, PX, Q)
        m, n = self.h.shape
        self.water = ev.fill_polys(self.plan.lakes, [0], 0, 0, n, m)

    def test_water_is_below_the_surface_and_everything_else_in_the_rectangle_above_it(self):
        i0, j0, i1, j1 = self.rect
        inside = np.zeros(self.h.shape, bool)
        inside[j0:j1 + 1, i0:i1 + 1] = True
        self.assertGreater(int(self.water.sum()), 5000)
        self.assertTrue((self.h[self.water] < self.level - 0.2).all())
        land = inside & ~self.water
        self.assertTrue((self.h[land] >= self.level + Q["bank_m"] - 1e-5).all())          # nothing in the rectangle is flooded
        rim = np.zeros(self.h.shape, bool)
        rim[j0, i0:i1 + 1] = rim[j1, i0:i1 + 1] = rim[j0:j1 + 1, i0] = rim[j0:j1 + 1, i1] = True
        self.assertTrue((self.h[rim] >= self.level + Q["bank_m"] + Q["bank_rise_m"] - 1e-4).all())   # the rim is on the full-height bank

    def test_the_builds_rim_rule_finds_nothing(self):
        warnings = real_ground_warnings(self.h, self.rect, self.level, Q["depth_max"] + Q["box_extra_depth"])
        self.assertEqual(warnings, [])
        old = real_ground_warnings(self.h0, self.rect, self.level, Q["depth_max"] + Q["box_extra_depth"])
        self.assertTrue(any("rim" in w or "banks" in w for w in old))                       # the uncarved ground does trip the rule: the test means something

    def test_ground_only_rises_outside_the_water_and_only_near_the_rectangle(self):
        d = self.h - self.h0
        self.assertTrue((d[~self.water] >= -1e-6).all())
        i0, j0, i1, j1 = self.rect
        reach = Q["skirt_reach_nodes"]
        far = np.ones(self.h.shape, bool)
        far[max(j0 - reach - 2, 0):j1 + reach + 3, max(i0 - reach - 2, 0):i1 + reach + 3] = False
        self.assertTrue((d[far] == 0).all())
        self.assertTrue(self.carved[j0:j1 + 1, i0:i1 + 1].all())

    def test_no_wall_at_the_rectangle_edge_or_in_the_skirt(self):
        # the lowland strip (8 m under the lake) lies west of the rectangle: the raised ground must fall away at the skirt slope, not as a cliff
        i0, j0, i1, j1 = self.rect
        gx = np.abs(np.diff(self.h, axis=1)) / PX
        gz = np.abs(np.diff(self.h, axis=0)) / PX
        steepest_skirt = max(float(gx[j0:j1, max(i0 - 12, 0):i0 + 1].max()), float(gz[:, :1].max()))
        self.assertLess(steepest_skirt, math.tan(math.radians(Q["skirt_deg"])) + 0.25)
        # the shoreline where the natural ground is level with the lake: bed to bank in one node at most ~38 degrees (a natural valley wall
        # beside the polygon is not ours to flatten)
        pair = self.water[:, :-1] & ~self.water[:, 1:] & (self.h0[:, 1:] <= self.level + 1.0)
        self.assertGreater(int(pair.sum()), 10)
        self.assertLess(float(np.abs(np.diff(self.h, axis=1))[pair].max()) / PX, 0.8)

    def test_a_lake_that_needs_no_raise_leaves_the_land_alone(self):
        h0, plan, rect, ring = lake_setup(self.level, lowland=False)
        h = h0.copy()
        el.carve(h, np.zeros(h.shape, bool), plan, 0, 0, PX, Q)
        w = ev.fill_polys(plan.lakes, [0], 0, 0, h.shape[1], h.shape[0])
        land = ~w
        raised = float((h[land] - h0[land] > 1e-6).mean())
        self.assertLess(raised, 0.35)                                                      # only the lifted strip beside the shore, the rest is natural

    def test_outline_over_a_steep_bank_is_land_not_a_pit(self):
        # the generalised outline reaches over a hill whose DEM is far above the lake level: that ground stays land (raised to the bank), no trench
        h0, plan, rect, ring = lake_setup(self.level, lowland=False)
        hr = np.full(h0.shape, 200.0, np.float32)                       # real m; the test curve is x 0.1: 20 game m = the lake level
        hr[190:250, 240:300] = 400.0
        h = h0.copy()
        el.carve(h, np.zeros(h.shape, bool), plan, 0, 0, PX, Q, hr, lambda a: a * 0.1)
        hill = np.zeros(h.shape, bool)
        hill[190:250, 240:300] = True
        w = ev.fill_polys(plan.lakes, [0], 0, 0, h.shape[1], h.shape[0]) & hill
        self.assertGreater(int(w.sum()), 500)                            # the hill really is inside the outline
        self.assertTrue((h[w] >= self.level + Q["bank_m"] - 1e-5).all())
        self.assertTrue((h[w] >= h0[w] - 1e-6).all())                    # never dug

    def test_a_lake_a_few_metres_above_the_sea_is_never_dug_below_sea_level(self):
        h0, plan, rect, ring = lake_setup(4.5, lowland=False)
        h = h0.copy()
        el.carve(h, np.zeros(h.shape, bool), plan, 0, 0, PX, Q)
        w = ev.fill_polys(plan.lakes, [0], 0, 0, h.shape[1], h.shape[0])
        self.assertGreaterEqual(float(h[w].min()), Q["bed_floor_m"] - 1e-6)
        self.assertLess(float(np.percentile(h[w], 50)), 4.5 - 1.0)                      # it is still a lake, not a puddle

    def test_outline_outside_every_rectangle_becomes_bank_not_a_mud_flat(self):
        h0, plan, rect, ring = lake_setup(20.0, lowland=False)
        i0, j0, i1, j1 = rect
        half = (i0 + i1) // 2
        plan.rects = np.array([[i0, j0, half, j1, 20.0, 0, i0, j0, half, j1]], np.float64)       # one rectangle over the west half only
        h = np.full(h0.shape, 20.0, np.float32)
        el.carve(h, np.zeros(h.shape, bool), plan, 0, 0, PX, Q)
        w = ev.fill_polys(plan.lakes, [0], 0, 0, h.shape[1], h.shape[0])
        east = w.copy()
        east[:, :half + 1] = False
        self.assertGreater(int(east.sum()), 1000)
        self.assertTrue((h[east] >= 20.0 + Q["bank_m"] - 1e-5).all())

    def test_sea_nodes_are_never_raised(self):
        sea = np.zeros(self.h0.shape, bool)
        sea[:, :40] = True
        h = self.h0.copy()
        el.carve(h, sea, self.plan, 0, 0, PX, Q)
        self.assertTrue(np.array_equal(h[sea], self.h0[sea]))


class SameWhateverTheBlock(unittest.TestCase):
    def test_two_blocks_agree_where_both_are_inside_their_margin(self):
        h0, plan, rect, ring = lake_setup(20.0)
        m, n = h0.shape
        a, b = h0.copy(), h0[:, 64:].copy()
        el.carve(a, np.zeros(a.shape, bool), plan, 0, 0, PX, Q)
        el.carve(b, np.zeros(b.shape, bool), plan, 64, 0, PX, Q)
        margin = 30                                                        # the distance-limited steps reach < 25 nodes
        ca = a[:, 64 + margin:]
        cb = b[:, margin:]
        self.assertTrue(np.array_equal(ca, cb))


def plan_world(n=900, m=700):
    """A plan with a land polygon over the whole block and no sea."""
    land = ev.PolySet([[np.array([[-50.0, -50.0], [n + 50.0, -50.0], [n + 50.0, m + 50.0], [-50.0, m + 50.0], [-50.0, -50.0]])]], [{}])
    plan = types.SimpleNamespace(land=land, rects=np.zeros((0, 6)), info={})
    return plan, n, m


class FakeTiles:
    def __init__(self, dem):
        self.dem = dem

    def nodes(self, i0, j0, ni, nj, fill=None):
        out = np.full((nj, ni), 5.0, np.float32)
        for k, (a0, b0, a1, b1, v) in enumerate(self.dem):
            ii = np.arange(i0, i0 + ni)
            jj = np.arange(j0, j0 + nj)
            out[np.ix_((jj >= b0) & (jj <= b1), (ii >= a0) & (ii <= a1))] = v
        return out


class PlanBoxes(unittest.TestCase):
    def build(self, lakes, dem=(), q=None):
        """lakes: list of (rings, kind, level, area, name)."""
        plan, n, m = plan_world()
        keep = [([r], nm) for r, kind, lv, ar, nm in lakes]
        attrs = []
        for r, kind, lv, ar, nm in lakes:
            attrs.append({"name": nm, "kind": kind, "surface_game": lv, "surface_real": lv * 10, "area_node2": float(ev.PolySet([[r]], [{}]).area(0)),
                          "centroid_node": [float(r[:-1, 0].mean()), float(r[:-1, 1].mean())], "bbox": [float(v) for v in (r[:, 0].min(), r[:, 1].min(), r[:, 0].max(), r[:, 1].max())]})
        plan.lakes = ev.PolySet([[r] for r, *_ in lakes], [{} for _ in lakes])
        plan.lake_kind = np.array([k for _, k, *_ in lakes], np.uint8)
        plan.lake_level = np.array([lv for _, _, lv, *_ in lakes], np.float32)
        win = types.SimpleNamespace(size=n * 2.0, px_m=2.0, node_to_world=lambda i, j: (i * 2.0, j * 2.0))
        p = {"core_half_m": 1.0e9}
        qq = el.params(q)
        info = el.plan_boxes(win, dict(p, lakes2=qq), plan, FakeTiles(dem), keep, attrs, lambda a: np.clip(a, 0, None) * 0.1)
        return plan, attrs, info

    def test_one_box_per_lake_with_the_rectangle_clear_of_the_shore(self):
        plan, attrs, info = self.build([(ellipse(300, 300, 90, 50), 3, 20.0, 0, "A"), (ellipse(650, 300, 80, 60), 3, 20.0, 0, "B")], dem=[(0, 0, 900, 700, 200.0)])
        self.assertEqual(len(plan.rects), 2)
        self.assertEqual([int(k) for k in plan.lake_kind], [2, 2])
        for r in plan.rects:
            i0, j0, i1, j1 = r[:4]
            self.assertGreaterEqual(i1 - i0, 2 * Q["margin_nodes"])
        self.assertEqual(len(attrs[0]["rects"]), 1)

    def test_overlapping_water_keeps_only_the_first_lake(self):
        # B's rectangle covers part of A's water: B is dropped
        plan, attrs, info = self.build([(ellipse(300, 300, 90, 50), 3, 20.0, 0, "A"), (ellipse(395, 300, 40, 30), 3, 20.0, 0, "B")], dem=[(0, 0, 900, 700, 200.0)])
        self.assertEqual([int(k) for k in plan.lake_kind], [2, 3])
        self.assertEqual(info["rejected"]["overlap"], 1)

    def test_rectangle_touching_the_sea_or_a_basin_is_dropped(self):
        plan, n, m = plan_world()
        # a lake whose rectangle leaves the land polygon: sea inside the rectangle
        p, attrs, info = self.build([(ellipse(30, 300, 60, 40), 3, 20.0, 0, "coast")], dem=[(0, 0, 900, 700, 200.0)])
        self.assertEqual(len(p.rects), 0)
        self.assertEqual(info["rejected"]["window"] + info["rejected"]["sea"], 1)
        p, attrs, info = self.build([(ellipse(300, 300, 90, 50), 3, 20.0, 0, "A"), (ellipse(330, 300, 20, 10), 1, 1.0, 0, "pit")], dem=[(0, 0, 900, 700, 200.0)])
        self.assertEqual(info["rejected"]["basin"], 1)

    def test_a_lake_perched_far_above_its_surroundings_is_dropped_not_walled_in(self):
        # the ground around the lake is 300 m (30 game m) lower than its surface
        plan, attrs, info = self.build([(ellipse(300, 300, 90, 50), 3, 80.0, 0, "perched")], dem=[(0, 0, 900, 700, 100.0)])
        self.assertEqual(len(plan.rects), 0)
        self.assertEqual(info["rejected"]["raise"], 1)

    def test_budget_and_order(self):
        lakes = [(ellipse(100 + 150 * (k % 5), 100 + 150 * (k // 5), 30, 20), 3, 20.0, 0, "L%d" % k) for k in range(10)]
        plan, attrs, info = self.build(lakes, dem=[(0, 0, 900, 700, 200.0)], q={"budget": 4, "min_area_node2": 100.0})
        self.assertEqual(len(plan.rects), 4)
        self.assertEqual(sum(1 for k in plan.lake_kind if k == 2), 4)

    def test_a_lake_whose_outline_does_not_match_the_dem_is_dropped(self):
        # the DEM inside the outline is 20 game m above the lake level everywhere: it is a plateau, not a lake
        plan, attrs, info = self.build([(ellipse(300, 300, 90, 50), 3, 20.0, 0, "plateau")], dem=[(0, 0, 900, 700, 400.0)])
        self.assertEqual(len(plan.rects), 0)
        self.assertEqual(info["rejected"]["fit"], 1)

    def test_a_big_lake_next_to_a_basin_is_cut_in_two_by_a_land_bridge(self):
        big = ellipse(300, 300, 250, 60)
        pit = ellipse(520, 378, 30, 15)                      # a sea-level basin just beyond the end of the big lake
        plan, attrs, info = self.build([(big, 3, 20.0, 0, "big"), (pit, 1, 1.0, 0, "pit")], dem=[(0, 0, 900, 700, 200.0)])
        self.assertGreaterEqual(info["split_pieces"], 2)
        self.assertEqual(int(plan.lake_kind[0]), 2)
        self.assertGreaterEqual(len(attrs[0]["rects"]), 2)
        pit_mask_all = ev.fill_polys(plan.lakes, [1], 0, 0, 900, 700)
        for r in plan.rects:
            i0, j0, i1, j1 = (int(v) for v in r[:4])
            self.assertFalse(pit_mask_all[j0:j1 + 1, i0:i1 + 1].any())               # no rectangle reaches the basin
        # the pieces together: carve the ground, every box passes the build rim rule, and water is cut by a bridge between the boxes
        h = np.full((700, 900), 26.0, np.float32)
        h[:, :] = 20.0                                                              # natural ground exactly at the lake level: uncovered land would stay at 20.0
        wp = types.SimpleNamespace(lakes=plan.lakes, rects=plan.rects)
        el.carve(h, np.zeros(h.shape, bool), wp, 0, 0, PX, Q)
        for r in plan.rects:
            rect = tuple(int(v) for v in r[:4])
            self.assertEqual(real_ground_warnings(h, rect, 20.0, Q["depth_max"] + Q["box_extra_depth"]), [])
        whole = ev.fill_polys(plan.lakes, [0], 0, 0, 900, 700)
        self.assertLess(float((h[whole] < 20.0).sum()), float(whole.sum()))             # some of the outline became bridge
        inbetween = whole & (h >= 19.9)
        self.assertTrue((h[inbetween] >= 20.0 + Q["bank_m"] - 1e-5).all())            # every outline node is water or bank: no uncovered strip left at the surface

    def test_small_lakes_get_no_box(self):
        plan, attrs, info = self.build([(ellipse(300, 300, 12, 8), 3, 20.0, 0, "pond")], dem=[(0, 0, 900, 700, 200.0)])
        self.assertEqual(len(plan.rects), 0)
        self.assertEqual(info["rejected"]["area"], 1)


if __name__ == "__main__":
    unittest.main()
