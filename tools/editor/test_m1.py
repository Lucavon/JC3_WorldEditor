"""M1 tests: painted ground materials (tools/re/terrain_paint.py, steps/terrain.py paint_spec, schema kind paint_layer;
docs/brush-design.md §4, "M1 as built"). From workspace/:  python -m unittest tools.editor.test_m1 -v

Covers: the looks catalogue resolves (biome = the class's palette, fixed = a material mix, custom needs materials); shares from
the tiles (exact at nodes, bilinear, 0 elsewhere); a full share replaces the ground, a 50 % share gives about half the area in
clumps; slope / height limits; pads / yards / roads / sea are never painted; the cache digest only reaches patches near a tile;
a painted LOD 9 patch keeps 0 cells over 4 keys and gains the look's material; no paint / an erased layer = no spec (the build
is byte-identical); the step's guards. Uses the frozen island's last build (build/verify_n) for the patch test (skipped
without it). Writes only build/m1_test/.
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

TMP = os.path.join(WS, "build", "m1_test")
VERIFY = os.path.join(WS, "build", "verify_n")
X0, Z0 = -12288.0, 4096.0


def tile_png(path, a):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.fromarray(np.asarray(a, np.uint8), "L").save(path)


def spec(tag, layers):
    """A paint spec with one tile per layer: layers = [(look props, {(i, j): uint8 array})]."""
    d = os.path.join(TMP, tag)
    shutil.rmtree(d, ignore_errors=True)
    out = []
    for n, (props, tiles) in enumerate(layers):
        r = tp.resolve(props, (1, 1))
        ts = {}
        for (i, j), a in tiles.items():
            p = os.path.join(d, "L%d" % n, "%d_%d.png" % (i, j))
            tile_png(p, a)
            ts["%d_%d" % (i, j)] = p
        out.append(dict(r, id="L%d" % n, tiles=ts, sha={k: "x" for k in ts}))
    sp = os.path.join(d, "paint.json")
    with open(sp, "w") as f:
        json.dump({"origin": [X0, Z0], "cells": [1, 1], "layers": out}, f)
    return sp


def onehot(shape, cls):
    m = np.zeros(shape + (len(tg.CLASSES),))
    m[..., tg.CLASSES.index(cls)] = 1.0
    return m


class LookTests(unittest.TestCase):
    def test_catalogue(self):
        L = tp.looks()
        for name in ("forest", "meadow", "rock", "oak_forest", "bare_rock", "snow_pines", "custom"):
            self.assertIn(name, L)
        self.assertEqual(tp.resolve({"look": "meadow"}, (1, 1))["class"], "flat")
        self.assertEqual(tp.resolve({"look": "oak_forest"}, (1, 1))["ground"], [[210, 1.0]])
        with self.assertRaises(ValueError):
            tp.resolve({"look": "custom"}, (1, 1))                       # a custom look needs materials
        self.assertEqual(tp.resolve({"look": "custom", "ground": [[965, 2], [74, 1]]}, (1, 1))["ground"], [[965, 2.0], [74, 1.0]])
        for bad in ({"look": "nope"}, {"look": "custom", "ground": [[99999, 1]]}, {"look": "forest", "slope": [40, 10]}):
            with self.assertRaises(ValueError):
                tp.resolve(bad, (1, 1))


class ShareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tg.apply_style({})

    def test_shares(self):
        a = np.zeros((256, 256))
        a[10, 20], a[10, 21] = 255, 51
        P = tp.Paint(spec("shares", [({"look": "oak_forest"}, {(2, 3): a})]))
        x, z = X0 + 2 * 512 + 40.0, Z0 + 3 * 512 + 20.0
        self.assertAlmostEqual(float(P.share(0, x, z)), 1.0)
        self.assertAlmostEqual(float(P.share(0, x + 2, z)), 0.2)
        self.assertAlmostEqual(float(P.share(0, x + 1, z)), 0.6)
        self.assertEqual(float(P.share(0, X0 + 100, Z0 + 100)), 0.0)
        self.assertIn(210, tg.MATS)
        self.assertNotEqual(P.digest((x - 10, z - 10, x + 10, z + 10)), "")
        self.assertEqual(P.digest((X0, Z0, X0 + 400, Z0 + 400)), "")          # a patch far from the tile: same cache key

    def test_full_and_half_shares(self):
        n = 200
        x, z = np.meshgrid(X0 + 1024 + np.arange(n) * 2.0, Z0 + 1024 + np.arange(n) * 2.0)
        mc = onehot(x.shape, "flat")
        h, ny = np.full(x.shape, 100.0), np.ones(x.shape)
        w = tg.material_weights(mc, x, z, 1)
        full = tp.Paint(spec("full", [({"look": "bare_rock"}, {(2, 2): np.full((256, 256), 255)})]))
        out = full.apply(w, mc, x, z, h, ny)
        self.assertGreater(float(out[..., tg.MATS.index(1009)].mean()), 0.97)
        half = tp.Paint(spec("half", [({"look": "bare_rock"}, {(2, 2): np.full((256, 256), 128)})]))
        out = half.apply(w, mc, x, z, h, ny)
        top = np.array(tg.MATS)[out.argmax(-1)]
        frac = float((top == 1009).mean())
        self.assertTrue(0.3 < frac < 0.7, "a 50 %% share = about half the area in clumps (%.2f)" % frac)
        # clumps, not salt and pepper: most neighbours agree
        same = float(((top[:, 1:] == 1009) == (top[:, :-1] == 1009)).mean())
        self.assertGreater(same, 0.8)

    def test_limits_and_locked(self):
        n = 50
        x, z = np.meshgrid(X0 + 1024 + np.arange(n) * 2.0, Z0 + 1024 + np.arange(n) * 2.0)
        P = tp.Paint(spec("limits", [({"look": "bare_rock", "slope": [0, 20], "height": [10, 200]}, {(2, 2): np.full((256, 256), 255)})]))
        for cls, h, ny, painted in (("flat", 100.0, 1.0, True), ("flat", 100.0, np.cos(np.radians(45)), False),
                                    ("flat", 300.0, 1.0, False), ("pad", 100.0, 1.0, False), ("road", 100.0, 1.0, False),
                                    ("sea", 100.0, 1.0, False)):
            with self.subTest(cls=cls, h=h, ny=ny):
                mc = onehot(x.shape, cls)
                out = P.apply(tg.material_weights(mc, x, z, 1), mc, x, z, np.full(x.shape, h), np.full(x.shape, ny))
                frac = float((np.array(tg.MATS)[out.argmax(-1)] == 1009).mean())
                if painted:
                    self.assertGreater(frac, 0.95)
                elif cls != "pad":          # a pad's own material is 1009: test that its weights are untouched instead
                    self.assertLess(frac, 0.05)
                else:
                    np.testing.assert_array_equal(out[..., :len(tg.MATS)], tg.material_weights(mc, x, z, 1))

    def test_biome_look_follows_the_palette(self):
        n = 40
        x, z = np.meshgrid(X0 + 1024 + np.arange(n) * 2.0, Z0 + 1024 + np.arange(n) * 2.0)
        mc = onehot(x.shape, "mid")
        P = tp.Paint(spec("biome", [({"look": "meadow"}, {(2, 2): np.full((256, 256), 255)})]))
        out = P.apply(tg.material_weights(mc, x, z, 1), mc, x, z, np.full(x.shape, 100.0), np.ones(x.shape))
        top = set(np.array(tg.MATS)[out.argmax(-1)].ravel().tolist())
        flat = {m for m, _, _ in tg.VARIANTS.get("flat", [(tg.MAT["flat"], 1, None)])}
        self.assertTrue(top <= flat, "meadow paint = the island's flat-ground materials (%s vs %s)" % (top, flat))


@unittest.skipUnless(os.path.exists(os.path.join(VERIFY, "work", "heightmap", "heightmap.npy")), "needs build/verify_n")
class PatchTests(unittest.TestCase):
    def test_painted_patch(self):
        """One LOD 9 patch of the frozen island with an oak-forest disc: 0 cells over 4 keys, more 210 texels than without."""
        import terrain_sites
        sys.path.insert(0, os.path.join(WS, "build", "brush_exp"))
        tg.apply_style({})
        cx, cz = 1792.0, 2304.0
        c = np.arange(256) * 2.0
        X, Z = np.meshgrid(3 * 512 + c, 4 * 512 + c)
        disc = 255 * (1 - np.clip((np.hypot(X - cx, Z - cz) - 105) / 15, 0, 1))
        sp = spec("patch", [({"look": "oak_forest"}, {(3, 4): disc})])

        def build(tag, paint):
            H = tg.heightfield(1, 5, 1, 0.0, os.path.join(VERIFY, "work", "heightmap", "heightmap.npy"), "-200,800")
            H.sites = terrain_sites.Sites(os.path.join(VERIFY, "work", "heightmap", "sites.json"))
            if paint:
                H.paint = tp.Paint(paint)
            out = os.path.join(TMP, "patch_" + tag)
            os.makedirs(out, exist_ok=True)
            px, pz = int((X0 + cx + 16384) // 512), int((Z0 + cz + 16384) // 512)
            dst, _ = tg.write_patch(out, 9, px, pz, H, 24, True, 1, True, True)
            return dst

        import zlib
        import terrain_edit

        def stats(p):
            adf, lib, vals = terrain_edit.load(p)
            t = next(v for inst, v in zip(adf.instances, vals) if lib[inst.type_hash].name == "TerrainPatch")
            dt, nt = t["TerrainMaterialDuplexTexture"], t["TerrainNormalTexture"]
            mat = np.frombuffer(zlib.decompress(dt["Data"].data), "<u4").reshape(dt["Height"], dt["Width"])
            nrm = np.frombuffer(zlib.decompress(nt["NormalTexture"].data), np.uint8).reshape(nt["Height"], nt["Width"], 4)
            a = (mat >> 4) & 1023
            return int((tg.count_cell_keys(mat, nrm) > 4).sum()), int((a == 210).sum())
        plain = stats(build("plain", None))
        tg.apply_style({})
        painted = stats(build("painted", sp))
        self.assertEqual(painted[0], 0, "no 2 m squares (4-key limit)")
        self.assertGreater(painted[1], plain[1] + 1000)


class StepTests(unittest.TestCase):
    def test_paint_spec_and_guards(self):
        import types
        import jc3proj
        from steps import terrain
        from steps.context import StepError
        d = os.path.join(TMP, "proj.jc3proj")
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(os.path.join(WS, "projects", "hm_island.jc3proj"), d)
        proj = jc3proj.Project(d)
        layer = proj.layers[0]

        def b_of(props_list):
            flat = [{"layer": layer, "id": eid, "kind": "paint_layer", "props": pr} for eid, pr in props_list]
            return types.SimpleNamespace(of=lambda *k: flat if "paint_layer" in k else [], layer=layer, origin=(X0, Z0),
                                         t=layer["terrain"], cell=(1, 5), shared={}, proj=proj,
                                         d=lambda *p: os.path.join(TMP, "build", *p))
        self.assertIsNone(terrain.paint_spec(b_of([])))                         # no paint layer: as before
        self.assertIsNone(terrain.paint_spec(b_of([("ent_p", {"look": "forest"})])))   # a layer with no tiles (erased)
        tile_png(os.path.join(d, "layers", "island", "paint", "ent_p", "1_1.png"), np.full((256, 256), 200))
        s = terrain.paint_spec(b_of([("ent_p", {"look": "forest"})]))
        self.assertEqual((len(s["layers"]), s["layers"][0]["class"], list(s["layers"][0]["tiles"])), (1, "forest", ["1_1"]))
        with self.assertRaises(StepError):
            terrain.paint_spec(b_of([("ent_p", {"look": "nope"})]))
        tile_png(os.path.join(d, "layers", "island", "paint", "ent_p", "2_2.png"), np.zeros((100, 100)))
        with self.assertRaises(StepError):
            terrain.paint_spec(b_of([("ent_p", {"look": "forest"})]))


if __name__ == "__main__":
    unittest.main()
