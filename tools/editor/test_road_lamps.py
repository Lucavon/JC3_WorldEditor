"""Offline tests for S3D-L (street lights along roads): tools/editor/road_lamps.py.
From workspace/:  python -m unittest tools.editor.test_road_lamps     No game, no heightmap (a flat ground function stands in).
"""
import math
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
RE = os.path.normpath(os.path.join(HERE, "..", "re"))
sys.path.insert(0, HERE)
sys.path.insert(0, RE)
import road_lamps as rl  # noqa: E402


def straight(name="a", length=400.0, half=6.0, y0=0.0, x0=0.0, props=None, closed=False, bridge=None):
    """A road along +X from (x0, y0) with a constant half width, as road_lamps.line_of would return it."""
    s = np.arange(0.0, length + 1e-9, 1.0)
    xz = np.stack([x0 + s, np.full_like(s, y0)], axis=1)
    return {"name": name, "props": props, "line": {"xz": xz, "s": s, "L": length, "closed": closed, "half": np.full(len(s), half),
                                                   "bridge": np.zeros(len(s), bool) if bridge is None else bridge}}


def loop(name="loop", radius=100.0, half=6.0, props=None):
    n = int(2 * math.pi * radius)
    a = np.arange(n) * 2 * math.pi / n
    xz = np.stack([radius * np.cos(a), radius * np.sin(a)], axis=1)
    seg = np.hypot(*np.diff(np.vstack([xz, xz[:1]]), axis=0).T)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    return {"name": name, "props": props, "line": {"xz": xz, "s": s[:n], "L": float(s[-1]), "closed": True,
                                                   "half": np.full(n, half), "bridge": np.zeros(n, bool)}}


def opts(**kw):
    return rl.options(dict({"lamps": "rural"}, **kw))


def gen(roads, **kw):
    kw.setdefault("location", "t_lamps_roaddecoration")
    return rl.generate(roads, **kw)


def yaw_world(asset_arm, yaw):
    """World direction (x, z) of a model-frame arm under objects_place's yaw matrix (row vector x matrix)."""
    import objects_place
    M = objects_place.yaw_matrix([0, 0, 0], yaw)
    v = np.array([asset_arm[0], 0.0, asset_arm[1], 0.0]) @ M
    return v[0], v[2]


class Options(unittest.TestCase):
    def test_off_is_nothing(self):
        self.assertIsNone(rl.options({}))
        self.assertIsNone(rl.options({"lamps": "off", "lamp_spacing": 3}))
        rows, rep = gen([straight(props=None)])
        self.assertEqual(rows, [])
        self.assertEqual(rep["lamps"], 0)

    def test_defaults_and_validation(self):
        o = opts()
        self.assertEqual((o["lamp_spacing"], o["lamp_side"], o["lamp_offset"], o["lamp_yaw_jitter"]), (40.0, "both", 2.5, 10.0))
        with self.assertRaises(rl.LampError):
            rl.options({"lamps": "neon"})
        with self.assertRaises(rl.LampError):
            opts(lamp_spacing=2)
        with self.assertRaises(rl.LampError):
            opts(lamp_side="middle")

    def test_typed_past_warns(self):
        self.assertTrue(rl.warnings_of("r", opts(lamp_spacing=6)))
        self.assertFalse(rl.warnings_of("r", opts()))

    def test_location_name(self):
        self.assertEqual(rl.location_name("island_roads"), "island_lamps_roaddecoration")
        self.assertEqual(rl.location_name("island_roads", (6, 9)), "island_lamps_c06_09_roaddecoration")
        for bad in ("_roads", "_bridge", "_tunnel"):
            self.assertNotIn(bad, rl.location_name("island_roads", (1, 2)))


class Spacing(unittest.TestCase):
    def test_straight_spacing_and_start(self):
        rows, rep = gen([straight(length=400, props=opts(lamp_side="left", lamp_yaw_jitter=0))])
        xs = sorted(r["pos"][0] for r in rows)
        self.assertEqual(len(xs), 10)
        self.assertAlmostEqual(xs[0], 20.0, 2)
        for a, b in zip(xs, xs[1:]):
            self.assertAlmostEqual(b - a, 40.0, 2)

    def test_both_sides_double(self):
        rows, _ = gen([straight(props=opts())])
        self.assertEqual(len(rows), 20)

    def test_alternate_one_per_spacing_sides_take_turns(self):
        rows, _ = gen([straight(props=opts(lamp_side="alternate", lamp_spacing=50, lamp_seed=3))])
        zs = [r["pos"][2] for r in sorted(rows, key=lambda r: r["pos"][0])]
        self.assertEqual(len(zs), 8)
        self.assertTrue(all(a * b < 0 for a, b in zip(zs, zs[1:])))

    def test_closed_loop_even_step(self):
        r = loop(props=opts(lamp_side="left", lamp_spacing=45, lamp_yaw_jitter=0))
        rows, _ = gen([r])
        n = round(r["line"]["L"] / 45)
        self.assertEqual(len(rows), n)
        P = np.array([[q["pos"][0], q["pos"][2]] for q in rows])
        a = np.sort(np.arctan2(P[:, 1], P[:, 0]))
        gaps = np.diff(np.concatenate([a, [a[0] + 2 * math.pi]]))
        self.assertLess(gaps.max() - gaps.min(), 2e-3)       # all gaps equal: no short last one

    def test_short_road_may_have_none(self):
        rows, _ = gen([straight(length=10, props=opts(lamp_spacing=40))])
        self.assertEqual(rows, [])


class Placement(unittest.TestCase):
    def test_offset_is_half_width_plus_offset_both_sides(self):
        rows, _ = gen([straight(half=6, props=opts(lamp_offset=2.5))])
        for r in rows:
            self.assertAlmostEqual(abs(r["pos"][2]), 8.5, 2)
        self.assertEqual({r["pos"][2] > 0 for r in rows}, {True, False})

    def test_left_is_north_when_travelling_east(self):
        rows, _ = gen([straight(props=opts(lamp_side="left"))])
        self.assertTrue(all(r["pos"][2] < 0 for r in rows))          # -Z is north
        rows, _ = gen([straight(props=opts(lamp_side="right"))])
        self.assertTrue(all(r["pos"][2] > 0 for r in rows))

    def test_width_scale_varying_along_the_road(self):
        r = straight(length=400, props=opts(lamp_side="left"))
        r["line"]["half"] = np.linspace(3.0, 9.0, len(r["line"]["s"]))
        rows, _ = gen([r])
        for q in rows:
            self.assertAlmostEqual(abs(q["pos"][2]), 2.5 + 3.0 + 6.0 * q["pos"][0] / 400, 1)

    def test_arm_points_at_the_road_for_every_style_and_side(self):
        import objects_place
        for style, st in rl.STYLES.items():
            for side, want_z in (("left", +1), ("right", -1)):         # the arm must point from the lamp to the centre line
                rows, _ = gen([straight(props=opts(lamps=style, lamp_side=side, lamp_yaw_jitter=0))])
                for q in rows:
                    dx, dz = yaw_world(st["arm"], q["yaw"])
                    self.assertAlmostEqual(dx, 0.0, 3)
                    self.assertAlmostEqual(dz, want_z, 3, "%s %s yaw %g" % (style, side, q["yaw"]))

    def test_yaw_convention_matches_objects_place(self):
        import objects_place
        for yaw in (0, 37, -90, 123.4):
            M = objects_place.yaw_matrix([0, 0, 0], yaw)
            for arm in ((1, 0), (0, 1), (-1, 0)):
                d = np.array([arm[0], 0, arm[1], 0.0]) @ M
                self.assertAlmostEqual(wrap(rl.yaw_toward(arm, (d[0], d[2]))), wrap(yaw), 3)

    def test_jitter_bounded_and_seeded(self):
        a, _ = gen([straight(props=opts(lamp_side="left", lamp_yaw_jitter=10, lamp_seed=5))])
        b, _ = gen([straight(props=opts(lamp_side="left", lamp_yaw_jitter=10, lamp_seed=5))])
        c, _ = gen([straight(props=opts(lamp_side="left", lamp_yaw_jitter=10, lamp_seed=6))])
        self.assertEqual(a, b)
        self.assertNotEqual([r["yaw"] for r in a], [r["yaw"] for r in c])
        base = rl.yaw_toward(rl.STYLES["rural"]["arm"], (0, 1))
        for r in a:
            self.assertLessEqual(abs(wrap(r["yaw"] - base)), 10.0 + 0.01)

    def test_rows_are_prefabs_in_the_lamp_location(self):
        rows, _ = gen([straight(props=opts(lamps="modern"))])
        for r in rows:
            self.assertEqual(r["with"], "prefab")
            self.assertEqual(r["y"], "ground")
            self.assertEqual(r["location"], "t_lamps_roaddecoration")
            self.assertEqual(r["asset"], rl.STYLES["modern"]["asset"])
            self.assertIs(r["cut"], False)

    def test_order_stable_when_a_road_is_added(self):
        a = straight("b", props=opts())
        rows1, _ = gen([a])
        other = straight("c", y0=300, props=opts(lamp_side="left"))
        rows2, _ = gen([a, other])
        self.assertEqual(rows2[:len(rows1)], rows1)                 # "b" sorts before "c": its rows (and so their ids) keep their place


def wrap(a):
    return (a + 180.0) % 360.0 - 180.0


class Filters(unittest.TestCase):
    def test_crossing_carriageway_is_kept_clear(self):
        r = straight("a", length=400, props=opts(lamp_side="left", lamp_yaw_jitter=0))
        cross = {"name": "x", "props": None,
                 "line": {"xz": np.stack([np.full(101, 100.0), np.arange(-50.0, 51.0)], axis=1), "s": np.arange(101.0), "L": 100.0,
                          "closed": False, "half": np.full(101, 6.0), "bridge": np.zeros(101, bool)}}
        rows, rep = gen([r, cross])
        xs = [q["pos"][0] for q in rows]
        self.assertFalse(any(abs(x - 100) < 7.5 for x in xs))     # the lamp at x=100 sits 2.5 m from the crossing road's edge... dropped
        self.assertGreaterEqual(rep["dropped"].get("carriageway", 0), 1)

    def test_junction_clearing(self):
        r = straight(props=opts(lamp_side="left"))
        rows, rep = gen([r], nodes=[{"x": 100.0, "z": 0.0, "clear": 30.0}])
        self.assertFalse(any(abs(q["pos"][0] - 100) < 30 for q in rows))
        self.assertGreaterEqual(rep["dropped"].get("junction", 0), 1)
        rows2, _ = gen([straight(props=opts(lamp_side="left", lamp_junction_clear=5))], nodes=[{"x": 100.0, "z": 0.0, "clear": 30.0}])
        self.assertTrue(any(abs(q["pos"][0] - 100) < 30 for q in rows2))      # the road's own value replaces the auto one

    def test_a_big_explicit_clearance_reaches_past_the_default_cell(self):
        rows, _ = gen([straight(props=opts(lamp_side="left", lamp_junction_clear=70))], nodes=[{"x": 200.0, "z": 0.0, "clear": 10.0}])
        self.assertFalse(any(abs(q["pos"][0] - 200) < 70 for q in rows))
        self.assertTrue(any(abs(q["pos"][0] - 200) >= 70 for q in rows))

    def test_a_very_wide_road_is_still_kept_clear(self):
        wide = {"name": "w", "props": None,
                "line": {"xz": np.stack([np.arange(0.0, 401.0), np.full(401, -60.0)], axis=1), "s": np.arange(401.0), "L": 400.0,
                         "closed": False, "half": np.full(401, 55.0), "bridge": np.zeros(401, bool)}}
        rows, _ = gen([straight(props=opts(lamp_side="left")), wide])          # the lamps (z = -8.5) lie inside the 55 m half width of "w"
        self.assertEqual(rows, [])

    def test_bridge_stretch_and_override(self):
        r = straight(props=opts(lamp_side="left"))
        br = np.zeros(len(r["line"]["s"]), bool)
        br[150:250] = True
        r["line"]["bridge"] = br
        rows, rep = gen([r])
        self.assertFalse(any(150 <= q["pos"][0] <= 250 for q in rows))
        self.assertGreaterEqual(rep["dropped"].get("bridge", 0), 1)
        r2 = straight(props=opts(lamp_side="left", lamp_on_bridges=True), bridge=br)
        rows2, _ = gen([r2])
        self.assertTrue(any(150 <= q["pos"][0] <= 250 for q in rows2))

    def test_water_and_slope(self):
        r = straight(props=opts(lamp_side="left"))
        rows, rep = gen([r], ground=lambda x, z: 1030.0 if x < 200 else 1024.1)
        self.assertTrue(all(q["pos"][0] < 200 for q in rows))
        self.assertGreaterEqual(rep["dropped"].get("water", 0), 1)
        rows, rep = gen([r], ground=lambda x, z: 1060.0 + (z * 1.5 if x > 200 else 0.0))        # a 56 deg bank beyond x = 200
        self.assertTrue(all(q["pos"][0] < 200 for q in rows))
        self.assertGreaterEqual(rep["dropped"].get("slope", 0), 1)

    def test_user_prop_beside_the_lamp(self):
        r = straight(props=opts(lamp_side="left", lamp_spacing=40))
        rows0, _ = gen([r])
        x, z = rows0[3]["pos"][0], rows0[3]["pos"][2]
        rows, rep = gen([r], avoid=[(x + 0.5, z)])
        self.assertEqual(len(rows), len(rows0) - 1)
        self.assertEqual(rep["dropped"].get("prop"), 1)

    def test_tight_bend_inner_lamps_fall_on_the_road(self):
        small = loop(radius=12, half=6, props=opts(lamp_side="left", lamp_spacing=20))     # clockwise in x/z: left is the inside
        rows, rep = gen([small])
        for q in rows:
            self.assertGreater(math.hypot(q["pos"][0], q["pos"][2]), 6.0)                  # none on the carriageway disc
        self.assertGreaterEqual(rep["dropped"].get("carriageway", 0) + len(rows), 1)

    def test_other_carriageways(self):
        r = straight(props=opts(lamp_side="left"))
        vanilla = {"xz": np.stack([np.arange(0.0, 401.0), np.full(401, -9.0)], axis=1), "half": 6.0}     # runs where the lamps would stand
        rows, rep = gen([r], others=[vanilla])
        self.assertEqual(rows, [])
        self.assertEqual(rep["dropped"].get("carriageway"), 10)

    def test_report_counts(self):
        rows, rep = gen([straight(props=opts())])
        self.assertEqual(rep["lamps"], len(rows))
        self.assertEqual(rep["roads"]["a"]["lamps"], len(rows))

    def test_cost_warning(self):
        rows, rep = gen([straight(length=20000, props=opts(lamp_spacing=40))])
        self.assertGreater(len(rows), rl.MAX_LAMPS_WARN)
        self.assertTrue(any("street lights" in w for w in rep["warnings"]))

    def test_split_by_cell(self):
        rows, _ = gen([straight(length=300, props=opts(lamp_side="left"))], location=lambda x, z: "c%d" % (x // 100))
        self.assertEqual({r["location"] for r in rows}, {"c0", "c1", "c2"})


class RealCurve(unittest.TestCase):
    """line_of over the project's own curve code (r6_track), a closed three-point-wide loop and an open road."""

    def curve(self, **kw):
        pts = [[0, 1030, 0], [200, 1030, 0], [200, 1030, 200], [0, 1030, 200]]
        return dict({"kind": "road", "name": "r", "points": pts, "segments": 4, "shoulder": 8, "closed": True}, **kw)

    def test_closed_loop_half_width_and_length(self):
        import r6_track
        cv = self.curve()
        nets, _ = r6_track.resolve([cv])
        line = rl.line_of(cv, nets[0])
        self.assertTrue(line["closed"])
        self.assertAlmostEqual(float(line["half"].mean()), 6.0, 3)                  # "Asphalt 2 Lanes": 12 m
        self.assertGreater(line["L"], 700)
        rows, _ = gen([{"name": "r", "props": opts(lamp_side="left"), "line": line}])
        self.assertAlmostEqual(len(rows), round(line["L"] / 40), delta=0)

    def test_width_scales_follow_control_points(self):
        import r6_track
        cv = self.curve(width_scales=[1.0, 1.0, 2.0, 2.0])
        nets, _ = r6_track.resolve([cv])
        line = rl.line_of(cv, nets[0])
        self.assertAlmostEqual(float(line["half"].min()), 6.0, 2)
        self.assertAlmostEqual(float(line["half"].max()), 12.0, 2)

    def test_open_road(self):
        import r6_track
        cv = self.curve(closed=False, segments=1)
        nets, _ = r6_track.resolve([cv])
        line = rl.line_of(cv, nets[0])
        self.assertFalse(line["closed"])
        self.assertGreater(line["L"], 400)


class Schema(unittest.TestCase):
    """schema/kinds/road.json and road_lamps agree (defaults, options, grouping), and the step's location rules."""

    @classmethod
    def setUpClass(cls):
        import json
        sch = json.load(open(os.path.join(HERE, "schema", "kinds", "road.json"), encoding="utf-8"))
        cls.defs = {d["name"]: d for d in sch["props"]}

    def test_every_option_has_a_schema_row_with_the_same_default(self):
        for k, v in rl.DEFAULTS.items():
            self.assertIn(k, self.defs)
            d = self.defs[k]
            self.assertEqual(d.get("group"), "Street lights", k)
            if v is not None:
                self.assertEqual(d.get("default"), v, k)
            self.assertTrue(d.get("optional"), k)
            self.assertTrue(d.get("tooltip"), k)

    def test_enum_options_match_the_code(self):
        self.assertEqual([o["value"] for o in self.defs["lamps"]["options"]], ["off"] + list(rl.STYLES))
        self.assertEqual([o["value"] for o in self.defs["lamp_side"]["options"]], list(rl.SIDES))

    def test_spacing_hard_minimum_is_the_codes(self):
        self.assertEqual(self.defs["lamp_spacing"]["hard_min"], rl.SPACING_HARD_MIN)

    def test_presets_are_valid_options(self):
        pre = self.defs["lamps"]["presets"]
        self.assertGreaterEqual(len(pre), 2)
        for p in pre:
            self.assertTrue(p["label"] and p["tooltip"])
            self.assertIsNotNone(rl.options(p["values"]), p["label"])      # valid style / spacing / side
            self.assertTrue(set(p["values"]) <= set(rl.DEFAULTS), p["label"])

    def test_lamp_location_names(self):
        import types
        from steps import road_lamps as step
        b = types.SimpleNamespace(loc={"roads": "island_roads"})
        self.assertTrue(step.is_lamp_location(b, "island_lamps_roaddecoration"))
        self.assertTrue(step.is_lamp_location(b, "island_lamps_c06_09_roaddecoration"))
        self.assertFalse(step.is_lamp_location(b, "island_props"))
        self.assertFalse(step.is_lamp_location(b, "island_roads"))

    def test_location_for_a_bigger_world_splits_by_cell(self):
        import types
        import worldlayout
        from steps import road_lamps as step
        b = types.SimpleNamespace(loc={"roads": "island_roads"})
        old = (worldlayout.SIZE, (worldlayout.OX, worldlayout.OZ), worldlayout.MAPS_OX, worldlayout.MAPS_OZ, worldlayout.MAPS_SIZE,
               worldlayout.NAV_TILES, worldlayout.PDA_SIZE)
        try:
            self.assertIsNone(step.location_for(b))                      # the vanilla layout: one location
            worldlayout.configure(size=65536, origin=(-27648, -39936))
            f = step.location_for(b)
            self.assertEqual(f(-27648 + 10, -39936 + 10), "island_lamps_c00_00_roaddecoration")
            self.assertEqual(f(-27648 + 4096 * 6 + 5, -39936 + 4096 * 9 + 5), "island_lamps_c06_09_roaddecoration")
            self.assertTrue(step.is_lamp_location(b, f(0, 0)))
        finally:
            worldlayout.configure()
            for k, v in zip(("SIZE", "MAPS_OX", "MAPS_OZ", "MAPS_SIZE", "NAV_TILES", "PDA_SIZE"), (old[0],) + old[2:]):
                setattr(worldlayout, k, v)


if __name__ == "__main__":
    unittest.main()
