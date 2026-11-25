"""Offline tests of the road rules (tools/re/road_rules.py, r6_track follow / bake / sites; docs/roads.md 6b) on a synthetic
heightmap: a 27 degree side slope with a terrain-following gravel road across it and a flat 7 m beach with a narrow track.
From workspace/:  python -m unittest tools.editor.test_roadrules -v

Covers: the terrain strip derived from the preset (one lane vs two lanes, never narrower than the mesh), the bank on a side slope,
the rules passing on the baked follow roads (flat across the mesh, wide enough, no vegetation-spawning ground), and failing on a
graded road whose strip is narrower than its mesh, on a corridor with too little clearing, and on a banked road (reported only).
"""
import contextlib
import io
import json
import os
import shutil
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import r6_track  # noqa: E402
import road_rules  # noqa: E402

TMP = os.path.join(WS, "build", "road_rules_test")
CELL = (1, 5)
X0, Z0 = -16384.0 + CELL[0] * 4096.0, -16384.0 + CELL[1] * 4096.0
OPTS = {"--cell": "%d,%d" % CELL}
SLOPE_V, BEACH_V = 2000.0, 900.0


def quiet(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = fn(*a, **k)
    return r


def make_heightmap(path):
    """2049 px (2 m), row 0 = north. A plane rising 0.5 m per m towards +Z (27 degrees) clamped to 7..200 m: the road at
    v = 2000 crosses it sideways, the beach strip at v = 900 is 7 m above the sea (land) and flat."""
    v = np.linspace(4096.0, 0.0, 2049)[:, None] * np.ones((1, 2049))      # row 0 = north = largest v
    h = np.clip(60.0 + 0.5 * (v - SLOPE_V), 7.0, 200.0)
    np.save(path, h.astype(np.float32))


def line(v, u0, u1, n=6, y=1030.0):
    return [[X0 + u, y, Z0 + v] for u in np.linspace(u0, u1, n)]


def curve(name, v, preset=None, y=1030.0, **kw):
    cv = {"kind": "road", "name": name, "points": line(v, 1000.0, 1300.0, y=y), "segments": 2, "shoulder": 2.0, "closed": False}
    if preset:
        cv["preset"] = preset
    cv.update(kw)
    return cv


class Baked:
    """follow + bake + sites + rules of a set of curves on the synthetic heightmap."""

    def __init__(self, tag, curves, material=True):
        d = os.path.join(TMP, tag)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        self.hm0, self.hm = os.path.join(d, "pads.npy"), os.path.join(d, "heightmap.npy")
        make_heightmap(self.hm0)
        self.paths = []
        for cv in curves:
            p = os.path.join(d, cv["name"] + ".curve.json")
            json.dump(cv, open(p, "w"))
            self.paths.append(p)
        base = os.path.join(d, "base_sites.json")
        json.dump({"cell": list(CELL), "sites": []}, open(base, "w"))
        self.sites = os.path.join(d, "sites.json")
        if any(c.get("terrain") == "follow" for c in curves):
            quiet(r6_track.cmd_follow, self.hm0, self.paths, OPTS)
        quiet(r6_track.cmd_bake, self.hm0, self.hm, self.paths, OPTS)
        quiet(r6_track.cmd_sites, base, self.sites, self.paths, {})
        self.errors, self.warnings, self.n = road_rules.check_all(self.hm, self.sites, self.paths, CELL, material=material)


class Widths(unittest.TestCase):
    def test_follow_strip_covers_the_mesh_by_lanes(self):
        two = {"kind": "road", "terrain": "follow", "preset": "GRAVEL Track Medium", "half_width": 3.0}
        one = {"kind": "road", "terrain": "follow", "preset": "GRAVEL Track Small", "half_width": 1.0}
        self.assertEqual(r6_track.curve_half_width(two), 6.0)      # 12 m preset: the old half_width 3 was half the mesh
        self.assertEqual(r6_track.curve_half_width(one), 3.0)      # 6 m preset
        self.assertEqual(r6_track.curve_half_width(dict(two, half_width=8.0)), 8.0)      # may widen, never narrow
        self.assertEqual(r6_track.curve_half_width(dict(one, width_scale=2.0)), 6.0)     # width_scale widens the mesh
        self.assertEqual(r6_track.curve_half_width({"kind": "road", "terrain": "follow", "preset": "Asphalt 1 Lane"}), 3.0)

    def test_graded_road_keeps_its_own_half_width(self):
        g = {"kind": "road", "preset": "Asphalt 2 Lanes", "half_width": 4.5}
        self.assertEqual(r6_track.curve_half_width(g), 4.5)
        self.assertEqual(r6_track.curve_half_width({"kind": "road", "preset": "Asphalt 2 Lanes"}), 6.0)   # derived when absent

    def test_bank_widens_on_a_side_slope_only(self):
        os.makedirs(TMP, exist_ok=True)
        make_heightmap(os.path.join(TMP, "slope.npy"))
        hm = r6_track.HM(os.path.join(TMP, "slope.npy"), (X0, Z0))
        D = np.array([[X0 + u, 0.0, Z0 + SLOPE_V] for u in np.arange(1000.0, 1100.0)])
        D[:, 1] = hm(D[:, 0], D[:, 2])
        slope = r6_track.follow_shoulders(hm, D, 6.0)
        self.assertAlmostEqual(slope.min(), 0.5 * 7.0 * r6_track.FOLLOW_BANK, delta=0.1)   # 3.5 m cut / fill at +-7 m, x 1.2
        D2 = np.array([[X0 + u, 0.0, Z0 + BEACH_V] for u in np.arange(1000.0, 1100.0)])
        D2[:, 1] = hm(D2[:, 0], D2[:, 2])
        self.assertTrue(np.allclose(r6_track.follow_shoulders(hm, D2, 6.0), r6_track.FOLLOW_SHOULDER))


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ok = Baked("ok", [curve("slope_road", SLOPE_V, "GRAVEL Track Medium", terrain="follow", half_width=3.0),
                              curve("slope_track", SLOPE_V + 150.0, "GRAVEL Track Small", terrain="follow", half_width=1.5),
                              curve("beach_track", BEACH_V, "GRAVEL Track Small", terrain="follow", half_width=1.5)])

    def test_follow_roads_pass_every_rule(self):
        self.assertEqual(self.ok.n, 3)
        self.assertEqual(self.ok.errors, [], "\n".join(self.ok.errors))

    def test_ground_is_flat_across_the_mesh_on_the_side_slope(self):
        hm = r6_track.HM(self.ok.hm, (X0, Z0))
        for u in (1050.0, 1150.0, 1250.0):
            x = X0 + u
            y = r6_track.HM(self.ok.hm, (X0, Z0))(x, Z0 + SLOPE_V)
            across = hm(np.full(25, x), Z0 + SLOPE_V + np.linspace(-6.0, 6.0, 25))      # +-6 m: the 12 m mesh
            self.assertLess(np.abs(across - y).max(), 0.2)
            self.assertGreater(abs(hm(x, Z0 + SLOPE_V + 12.0) - y), 1.0)               # the bank beyond it is the old slope

    def test_corridor_blocks_plants_and_trees_past_the_mesh(self):
        for k in json.load(open(self.ok.sites))["corridors"]:
            rh = {"slope_road": 6.0, "slope_track": 3.0, "beach_track": 3.0}[k["name"]]
            self.assertGreaterEqual(k["clear"], rh + 1.0)
            self.assertIs(k.get("yard"), False)
            self.assertGreaterEqual(k["half"] + 0.5, rh + 1.0)
            self.assertTrue(k.get("pad", True))

    def test_material_under_the_mesh_spawns_nothing(self):
        import terrain_gen
        import terrain_sites
        terrain_gen.apply_style({})
        H = terrain_gen.heightfield(CELL[0], CELL[1], heightmap=self.ok.hm)
        H.sites = terrain_sites.Sites(self.ok.sites)
        x = np.full(21, X0 + 1150.0)
        z = Z0 + BEACH_V + np.linspace(-2.8, 2.8, 21)
        mem = terrain_gen.memberships(H(x, z) - terrain_gen.SEA, np.ones(21), np.zeros(21), x, z, H.seed, H.sites)
        w = terrain_gen.material_weights(mem, x, z, H.seed)
        self.assertEqual({int(terrain_gen.MATS[i]) for i in w.argmax(-1)}, {1009})

    def test_no_grass_yard_ring_for_a_follow_road(self):
        import terrain_gen
        import terrain_sites
        terrain_gen.apply_style({})
        H = terrain_gen.heightfield(CELL[0], CELL[1], heightmap=self.ok.hm)
        H.sites = terrain_sites.Sites(self.ok.sites)
        x = np.full(41, X0 + 1150.0)
        z = Z0 + BEACH_V + np.linspace(0, 8.0, 41)             # centre line to 5 m past the mesh
        mem = terrain_gen.memberships(H(x, z) - terrain_gen.SEA, np.ones(41), np.zeros(41), x, z, H.seed, H.sites)
        self.assertEqual(float(mem[:, terrain_gen.CLASSES.index("yard")].max()), 0.0)


class Violations(unittest.TestCase):
    def test_narrow_graded_strip_on_a_side_slope_fails_flat_and_width(self):
        b = Baked("narrow", [curve("narrow", SLOPE_V, "Asphalt 2 Lanes", y=1084.0, half_width=0.2)], material=False)
        text = "\n".join(b.errors)
        self.assertIn("rule FLAT", text)
        self.assertIn("rule WIDTH", text)

    def test_graded_road_with_a_full_strip_passes(self):
        b = Baked("graded", [curve("graded", SLOPE_V, "Asphalt 2 Lanes", y=1084.0, half_width=6.0, shoulder=8.0,
                                    corridor={"half": 3.0, "clear": 11.0, "asphalt": 6.5}, bed=0.05)])
        self.assertEqual(b.errors, [], "\n".join(b.errors))

    def test_short_clearing_and_no_bare_ground_are_errors(self):
        b = Baked("veg", [curve("veg", BEACH_V, "GRAVEL Track Medium", terrain="follow")], material=False)
        sites = json.load(open(b.sites))
        k = sites["corridors"][0]
        k.update(clear=4.0, pad=False)
        k.pop("road_half", None)
        p = os.path.join(TMP, "veg", "bad_sites.json")
        json.dump(sites, open(p, "w"))
        cvs, _, _ = r6_track.resolve_files(b.paths)
        errs = road_rules.check_corridor(sites, cvs[0], "veg")
        self.assertEqual(len(errs), 2, errs)
        self.assertTrue(any("cleared" in e for e in errs) and any("bare / asphalt ground" in e for e in errs))

    def test_vegetated_ground_under_the_mesh_is_an_error(self):
        """The old follow road: strip as wide as the old half_width, natural material, grass yard: the material rule fires."""
        b = Baked("grass", [curve("grass", BEACH_V, "GRAVEL Track Medium", terrain="follow")], material=False)
        sites = json.load(open(b.sites))
        k = sites["corridors"][0]
        k.update(pad=False, half=1.0, clear=4.0)
        k.pop("yard", None)
        k.pop("ramp", None)
        p = os.path.join(TMP, "grass", "old_sites.json")
        json.dump(sites, open(p, "w"))
        cvs, _, _ = r6_track.resolve_files(b.paths)
        D = road_rules.dense(cvs[0], r6_track.resolve_files(b.paths)[1][0], 1.0)
        errs = road_rules.check_material(p, b.hm, CELL, "-200,800", cvs[0], D, "grass")
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("vegetation-spawning", errs[0])

    def test_banked_road_is_reported_not_failed(self):
        b = Baked("banked", [curve("banked", SLOPE_V, "Asphalt 2 Lanes", y=1084.0, half_width=1.5, banking=0.2)], material=False)
        self.assertFalse([e for e in b.errors if "rule FLAT" in e])
        self.assertTrue(any("banked" in w for w in b.warnings))


if __name__ == "__main__":
    unittest.main()
