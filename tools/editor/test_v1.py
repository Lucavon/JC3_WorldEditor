"""V1 tests: painted vegetation (paint_layer trees / canopy / plants: tools/re/terrain_paint.py Paint.veg / veg_shares / cover,
the hooks in terrain_gen.forest_cover / _instances / _plants / write_patch, the per-file plant cap, terrain_gen_check --paint;
docs/brush-design.md §4, "V1 as built"). From workspace/:  python -m unittest tools.editor.test_v1 -v

Covers: the settings resolve (trees auto = the look's, canopy auto / on / off, plants, bad values, the tree-less-ground warning);
the painted canopy replaces the rule's cover where painted and nowhere else; painted trees use the layer ground's tree objects,
trees 0 clears a forest, trees 3 is denser than 1; painted plants follow their factor; a tile the paint does not reach is
identical to an unpainted build (trees, plants, cover); the per-file plant cap; a painted LOD 9 / LOD 10 patch of the frozen
island passes the checker (plants in the file, painted trees known). Writes only build/v1_test/.
"""
import json
import os
import shutil
import sys
import unittest

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_gen as tg  # noqa: E402
import terrain_paint as tp  # noqa: E402

TMP = os.path.join(WS, "build", "v1_test")
VERIFY = os.path.join(WS, "build", "verify_n")
X0, Z0 = -12288.0, 4096.0


def spec(tag, layers):
    """A paint spec: layers = [(props, {(i, j): uint8 array})] (tiles of 256 x 256 nodes, 2 m)."""
    d = os.path.join(TMP, tag)
    shutil.rmtree(d, ignore_errors=True)
    out = []
    for n, (props, tiles) in enumerate(layers):
        r = tp.resolve(props, (1, 1))
        ts = {}
        for (i, j), a in tiles.items():
            p = os.path.join(d, "L%d" % n, "%d_%d.png" % (i, j))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            Image.fromarray(np.asarray(a, np.uint8), "L").save(p)
            ts["%d_%d" % (i, j)] = p
        out.append(dict(r, id="L%d" % n, tiles=ts, sha={k: "x" for k in ts}))
    sp = os.path.join(d, "paint.json")
    with open(sp, "w") as f:
        json.dump({"origin": [X0, Z0], "cells": [1, 1], "layers": out}, f)
    return sp


class FlatH:
    """A flat island `h` m above sea (no sites): at 100 m the rule grows forest (its stands noise), at 700 m (above the
    treeline) almost nothing."""
    seed = 1

    def __init__(self, h):
        self.h = h

    def __call__(self, x, z):
        return np.full(np.broadcast(np.asarray(x, float), np.asarray(z, float)).shape, tg.SEA + self.h)


def flat(paint=None, h=100.0):
    H = FlatH(h)
    if paint:
        H.paint = tp.Paint(paint)
    return H


FULL = np.full((256, 256), 255)
T22 = (X0 + 1024, Z0 + 1024)       # tile (2, 2) of the layer = one LOD 9 tile (512 m)


class ResolveTests(unittest.TestCase):
    def test_settings(self):
        r = tp.resolve({"look": "oak_forest"}, (1, 1))
        self.assertEqual((r["trees"], r["canopy"], r["plants"]), (1.0, "auto", 1.0))
        self.assertEqual(tp.resolve({"look": "grassland"}, (1, 1))["trees"], 0.1)
        self.assertEqual(tp.resolve({"look": "sand"}, (1, 1))["trees"], 0.0)
        self.assertIsNone(tp.resolve({"look": "custom", "ground": [[965, 1]]}, (1, 1))["trees"])     # custom: auto from its ground
        r = tp.resolve({"look": "forest", "trees": 2.5, "canopy": "off", "plants": 0}, (1, 1))
        self.assertEqual((r["trees"], r["canopy"], r["plants"]), (2.5, "off", 0.0))
        self.assertEqual(tp.resolve({"look": "forest", "trees": "auto"}, (1, 1))["trees"], 1.0)
        for bad in ({"trees": 4}, {"trees": -1}, {"trees": True}, {"canopy": "maybe"}, {"plants": 9}, {"plants": "lots"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                tp.resolve(dict({"look": "forest"}, **bad), (1, 1))
        self.assertIn("dead_forest", tp.looks())
        self.assertEqual(tp.warnings(tp.resolve({"look": "oak_forest", "trees": 2}, (1, 1))), [])
        self.assertTrue(tp.warnings(tp.resolve({"look": "sand", "trees": 1}, (1, 1))), "trees over sand: warned")

    def test_schema_matches_catalogue(self):
        k = json.load(open(os.path.join(HERE, "schema", "kinds", "paint_layer.json"), encoding="utf-8"))
        props = {p["name"]: p for p in k["props"]}
        self.assertEqual({o["value"] for o in props["look"]["options"]}, set(tp.looks()))
        for n in ("trees", "canopy", "plants"):
            self.assertEqual(props[n].get("group"), "Vegetation")


class VegTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tg.apply_style({})

    def grid(self, n=120, step=4.0, at=T22):
        return np.meshgrid(at[0] + 20 + np.arange(n) * step, at[1] + 20 + np.arange(n) * step)

    def test_veg_params(self):
        P = tp.Paint(spec("params", [({"look": "evergreen_forest"}, {(2, 2): FULL}), ({"look": "bare_rock"}, {(2, 2): FULL}),
                                     ({"look": "sand", "trees": 2}, {(2, 2): FULL}), ({"look": "forest", "canopy": "off"}, {(2, 2): FULL})]))
        ev, rock, sand, forest = (P.veg(k) for k in range(4))
        self.assertEqual((ev["trees"], ev["canopy"]), (1.0, 1.0))
        self.assertEqual(set(ev["mix"]), set(tg.tree_mix([(958, 0.6), (66, 0.4)])))
        self.assertEqual((rock["trees"], rock["canopy"], rock["mix"]), (0.0, 0.0, {}))
        self.assertEqual(sand["trees"], 0.0, "no tree objects on sand: no trees, whatever was asked")
        self.assertEqual((forest["mix"], forest["canopy"]), (tg.TREES_FOREST, 0.0))
        self.assertEqual(P.max_of("trees", (T22[0], T22[1], T22[0] + 512, T22[1] + 512)), 1.0)
        self.assertEqual(P.max_of("trees", (X0, Z0, X0 + 400, Z0 + 400)), 0.0, "tile (0, 0): nothing painted near")

    def test_canopy(self):
        x, z = self.grid()
        self.assertEqual(float(tg.forest_cover(flat(h=700), x, z, 1).max()), 0.0, "above the treeline: no canopy")
        self.assertGreater(float((tg.forest_cover(flat(), x, z, 1) >= 0.5).mean()), 0.5, "at 100 m: the rule's forest")
        on = tg.forest_cover(flat(spec("c_on", [({"look": "oak_forest"}, {(2, 2): FULL})]), 700), x, z, 1)
        self.assertGreater(float(on.min()), 0.99, "painted forest = full canopy, above the treeline too")
        off = tg.forest_cover(flat(spec("c_off", [({"look": "bare_rock"}, {(2, 2): FULL})])), x, z, 1)
        self.assertLess(float(off.max()), 0.01, "painted bare rock = a hole in the canopy")
        xo, zo = self.grid(at=(X0, Z0))
        np.testing.assert_array_equal(tg.forest_cover(flat(spec("c_far", [({"look": "bare_rock"}, {(2, 2): FULL})])), xo, zo, 1),
                                      tg.forest_cover(flat(), xo, zo, 1))

    def test_trees(self):
        ox, oz = T22
        plain, _ = tg._instances(flat(h=700), ox, oz, 512, 1, False)
        ev, _ = tg._instances(flat(spec("t_ev", [({"look": "evergreen_forest"}, {(2, 2): FULL})]), 700), ox, oz, 512, 1, False)
        mix = set(tg.tree_mix([(958, 0.6), (66, 0.4)]))
        self.assertGreater(len(ev), len(plain), "a painted forest: more trees than the rule's stands (%d vs %d)" % (len(ev), len(plain)))
        inner = {p[3] for p in ev if p[0] - ox < 508 and p[2] - oz < 508}     # the last 2 m blend into the unpainted next tile
        self.assertTrue(inner <= mix, "all the ground's own tree objects")
        bare, _ = tg._instances(flat(spec("t_bare", [({"look": "bare_rock"}, {(2, 2): FULL})])), ox, oz, 512, 1, False)
        self.assertEqual([p for p in bare if p[0] - ox < 508 and p[2] - oz < 508], [], "trees 0 clears the forest")
        # a 60 m disc (below the per-tile cap): trees 3 > trees 1
        c = np.arange(256) * 2.0
        X, Z = np.meshgrid(1024 + c, 1024 + c)
        disc = 255 * (np.hypot(X - 1280, Z - 1280) < 60)
        n1 = len(tg._instances(flat(spec("t_1", [({"look": "oak_forest", "trees": 1}, {(2, 2): disc})]), 700), ox, oz, 512, 1, False)[0])
        n3 = len(tg._instances(flat(spec("t_3", [({"look": "oak_forest", "trees": 3}, {(2, 2): disc})]), 700), ox, oz, 512, 1, False)[0])
        self.assertGreater(n3, n1 * 1.8, "trees 3 is denser (%d vs %d)" % (n3, n1))
        # a tile the paint does not reach: the same trees as unpainted
        far = flat(spec("t_far", [({"look": "evergreen_forest", "trees": 3}, {(2, 2): FULL})]))
        self.assertEqual(tg._instances(far, X0, Z0, 512, 1, False), tg._instances(flat(), X0, Z0, 512, 1, False))
        self.assertEqual(tg._instances(far, X0, Z0, 2048, 1, True)[0], tg._instances(flat(), X0, Z0, 2048, 1, True)[0])

    def test_plants(self):
        ox, oz = T22[0] + 128, T22[1] + 128
        old = tg.SMALL_PLANTS
        try:
            tg.SMALL_PLANTS = 0.0
            self.assertEqual(tg._plants(flat(), ox, oz, 128, 1, 6), [])
            counts = []
            for f in (0.0, 1.0, 2.5):
                H = flat(spec("p_%g" % f, [({"look": "grassland", "plants": f}, {(2, 2): FULL})]))
                counts.append(sum(len(tg._plants(H, ox, oz, 128, 1, ch)) for _, ch in tg.SMALL_LAYERS))
            self.assertEqual(counts[0], 0)
            self.assertGreater(counts[1], 100)
            self.assertGreater(counts[2], counts[1] * 1.8, "plants 2.5 > plants 1: %s" % counts)
            tg.SMALL_PLANTS = 1.0                               # the rule's plants stay outside the paint
            far = flat(spec("p_far", [({"look": "bare_rock", "plants": 0}, {(2, 2): FULL})]))
            for ch in (6, 9):
                self.assertEqual(tg._plants(far, X0, Z0, 128, 1, ch), tg._plants(flat(), X0, Z0, 128, 1, ch))
        finally:
            tg.SMALL_PLANTS = old

    def test_on_the_ground_of_the_place_the_file_holds(self):
        """X and Z are steps of 8 mm (trees) or 2 mm (small plants) in the file: on an upright wall the ground is somewhere else there, and one tree
        0.14 m off failed the user's whole build (2026-12-29). Every instance stands on the ground of its stored place, none in the sea."""
        lift = {"slope": [0, 90], "height": [-1152, 3200], "trees": 3, "plants": 3}
        paint = spec("w_wall", [(dict(lift, look="oak_forest"), {(2, 2): FULL})])
        ox, oz = T22

        class Walls(FlatH):                                    # a wall every 4 m, 300 m high and 1 cm thick, down to 5 m under the sea
            def __call__(self, x, z):
                x, z = np.broadcast_arrays(np.asarray(x, float), np.asarray(z, float))
                f = np.mod(x, 8.0)
                return tg.SEA - 5 + 300.0 * np.clip(f / 0.01, 0, 1) * np.clip((4.0 - f) / 0.01, 0, 1)

        H = Walls(0)
        H.paint = tp.Paint(paint)
        for what, size, pts, sink in (("trees", 512, tg._instances(H, ox, oz, 512, 1, False)[0], 0.2),
                                      ("plants", 128, [p for ch in (6, 9) for i in range(4) for p in tg._plants(H, ox + 128 * i, oz, 128, 1, ch)], 0.0)):
            self.assertGreater(len(pts), 300, what)
            x, y, z = np.array([p[:3] for p in pts]).T
            tx = ox + np.floor((x - ox) / size) * size
            bx, bz = tx + tg.baked_steps(x - tx, size) * (size / 65536), oz + tg.baked_steps(z - oz, size) * (size / 65536)
            self.assertLessEqual(float(np.abs(y + sink - H(bx, bz)).max()), tg.BAKED_OFF + 1e-9, what)
            self.assertGreater(float(H(bx, bz).min()), tg.SEA, what + ": none in the sea")
        # on ordinary ground nothing changes: the height of the exact place
        x = np.array([ox + 100.0031, ox + 200.0077])
        g, stands = tg.baked_ground(lambda x, z: tg.SEA + 50 + (x - ox) * 0.8, x, x * 0 + oz, tg.SEA + 50 + (x - ox) * 0.8, ox, oz, 512)
        np.testing.assert_array_equal(g, tg.SEA + 50 + (x - ox) * 0.8)
        self.assertTrue(stands.all())

    def test_an_edit_changes_the_plants_it_reaches(self):
        """A plant's object and turn are drawn for its place, not in the order of what grows: a new hill or a cleared spot leaves the rest of the tile
        as it is (before, one tree less re-rolled every tree behind it), also where the tile's cap thins the list."""
        class Bumped(FlatH):
            def __call__(self, x, z):
                return super().__call__(x, z) + 60.0 * np.exp(-((np.asarray(x) - ox - 200) ** 2 + (np.asarray(z) - oz - 300) ** 2) / (2 * 15.0 ** 2))
        ox, oz = T22
        a, b = Bumped(100.0), flat()
        old, tg.TREE_MAX_PER_TILE = tg.TREE_MAX_PER_TILE, 700
        old_p, tg.SMALL_PLANTS = tg.SMALL_PLANTS, 1.0
        try:
            for name, one, two in (("trees", *(tg._instances(H, ox, oz, 512, 1, False)[0] for H in (a, b))),
                                   ("plants", *(tg._plants(H, ox + 128, oz + 256, 128, 1, 9) for H in (a, b)))):
                far = lambda p: np.hypot(p[0] - ox - 200, p[2] - oz - 300) > 75                      # noqa: E731
                A, B = ({(p[0], p[2], *p[3:]) for p in q if far(p)} for q in (one, two))     # (all but the height)
                self.assertNotEqual(one, two, name)
                self.assertGreater(len(A), 100, name)
                self.assertLess(len(A ^ B), 0.06 * len(A), "%s: only the cap's edge moves (%d of %d)" % (name, len(A ^ B), len(A)))
        finally:
            tg.TREE_MAX_PER_TILE, tg.SMALL_PLANTS = old, old_p

    def test_file_cap(self):
        lists = [("idp%d" % i, [("L%d" % c, [(i * 128 + k * 0.1, 1100.0, k * 0.13 + c, 5, 0) for k in range(n)]) for c, n in ((6, 900), (9, 500))])
                 for i in range(16)]
        out = tg.cap_plants(lists, 11550, 1, 3, 4)
        total = sum(len(p) for _, ls in out for _, p in ls)
        self.assertLessEqual(total, 11550)
        self.assertGreater(total, 11550 - 40)
        self.assertEqual(out, tg.cap_plants(lists, 11550, 1, 3, 4), "deterministic")
        small = [("idp", [("L6", [1, 2, 3])])]
        self.assertIs(tg.cap_plants(small, 11550, 1, 3, 4), small)


@unittest.skipUnless(os.path.exists(os.path.join(VERIFY, "work", "heightmap", "heightmap.npy")), "needs build/verify_n")
class PatchTests(unittest.TestCase):
    def test_painted_patches_check(self):
        """LOD 9 + LOD 10 patches of the frozen island under an evergreen disc: plants in the LOD 9 file, painted trees in the LOD 10
        file, both pass terrain_gen_check (with --paint's knowledge)."""
        import io
        import contextlib
        import terrain_sites
        import terrain_gen_check as chk
        tg.apply_style({})
        cx, cz = 1792.0, 2304.0
        c = np.arange(256) * 2.0
        X, Z = np.meshgrid(3 * 512 + c, 4 * 512 + c)
        disc = 255 * (1 - np.clip((np.hypot(X - cx, Z - cz) - 105) / 15, 0, 1))
        sp = spec("patch", [({"look": "evergreen_forest", "plants": 2}, {(3, 4): disc})])
        H = tg.heightfield(1, 5, 1, 0.0, os.path.join(VERIFY, "work", "heightmap", "heightmap.npy"), "-200,800")
        H.sites = terrain_sites.Sites(os.path.join(VERIFY, "work", "heightmap", "sites.json"))
        H.paint = tp.Paint(sp)
        out = os.path.join(TMP, "patches")
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        px, pz = int((X0 + cx + 16384) // 512), int((Z0 + cz + 16384) // 512)
        f9, s9 = tg.write_patch(out, 9, px, pz, H, 24, True, 1, True, True)
        f10, s10 = tg.write_patch(out, 10, px // 2, pz // 2, H, 16, True, 1, True, True)
        self.assertGreater(s9.get("plants", 0), 200, "painted plants baked into the LOD 9 file")
        self.assertGreater(s10.get("trees", 0), 100)
        mix = set(tg.tree_mix([(958, 0.6), (66, 0.4)]))
        self.assertFalse(mix <= set(tg.TREES_FOREST), "the evergreen trees are not the rule's")
        for f in (f9, f10):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok = chk.check_patch(f, H)
            self.assertTrue(ok, buf.getvalue())


class StepTests(unittest.TestCase):
    def test_warnings_printed(self):
        d = os.path.join(TMP, "spec")
        shutil.rmtree(d, ignore_errors=True)
        p = os.path.join(d, "paint", "ent_s", "0_0.png")
        os.makedirs(os.path.dirname(p))
        Image.fromarray(np.full((256, 256), 9, np.uint8), "L").save(p)
        s = tp.spec_for(d, (X0, Z0), (1, 1), [("ent_s", {"look": "sand", "trees": 1})])
        self.assertEqual(len(s["warnings"]), 1)
        self.assertIn("ent_s", s["warnings"][0])
        self.assertNotIn("warnings", s["layers"][0])


if __name__ == "__main__":
    unittest.main()
