"""PN tests: what is painted grows on every island, also on one where nothing grows by itself (vegetation.preset none): the style keys
`paint_ground` and `canopy` (steps/terrain.py, terrain_gen.apply_style), the painted ground, trees, plants and far canopy they give
(terrain_paint.Paint), and that nothing else of the bare island changes.

  python tools/editor/test_pn.py
"""
import contextlib
import io
import json
import os
import shutil
import sys
import types
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [HERE, os.path.join(WS, "tools", "re")]
import terrain_gen as tg  # noqa: E402
import terrain_paint as tp  # noqa: E402
import test_v1 as v1  # noqa: E402
import veg_preset  # noqa: E402
from steps import terrain  # noqa: E402

FULL, T22, X0, Z0 = v1.FULL, v1.T22, v1.X0, v1.Z0


def style_of(terrain_props=None, **veg):
    """The style the builder writes for an island layer with these fields."""
    layer = {"kind": "island", "terrain": dict(terrain_props or {}), "vegetation": veg}
    veg_preset.apply(layer)
    return terrain.style(types.SimpleNamespace(layer=layer, t=layer["terrain"]))


class StyleTests(unittest.TestCase):
    def test_bare_island_brings_the_ground_of_what_is_painted(self):
        g = style_of(preset="none")["paint_ground"]
        self.assertEqual(sorted(g), sorted(veg_preset.PAINTED_CLASSES))
        self.assertEqual(g["forest"], [[210, .6], [630, .25], [57, .15]])
        self.assertEqual(style_of(preset="none", species="snow")["paint_ground"]["forest"], [[965, 1.0]], "the island's species")

    def test_only_where_the_setting_made_it_bare(self):
        for p in ("normal", "sparse", "dense"):
            self.assertNotIn("paint_ground", style_of(preset=p) or {})
        own = style_of({"palette": {"forest": 1009}}, preset="none")["paint_ground"]
        self.assertNotIn("forest", own, "a palette class the user chose is what they get")

    def test_has_canopy(self):
        L = lambda **k: tp.resolve(dict({"look": "forest"}, **k), (1, 1))
        self.assertTrue(tp.has_canopy([L()]))
        self.assertTrue(tp.has_canopy([L(look="grassland"), L(look="sand", canopy="on")]))
        for off in ([], [L(look="grassland")], [L(canopy="off")], [L(trees=0.2)]):
            self.assertFalse(tp.has_canopy(off))


class BareIslandTests(unittest.TestCase):
    def setUp(self):
        tg.apply_style(dict(style_of(preset="none"), canopy="painted"))

    def tearDown(self):
        tg.apply_style(None)

    def grid(self, at=T22):
        c = np.arange(4, 508, 8.0)
        return np.meshgrid(at[0] + c, at[1] + c)

    def test_trees(self):
        ox, oz = T22
        self.assertEqual(tg._instances(v1.flat(), ox, oz, 512, 1, False)[0], [], "nothing grows by itself")
        H = v1.flat(v1.spec("pn_f", [({"look": "forest"}, {(2, 2): FULL})]))
        self.assertGreater(len(tg._instances(H, ox, oz, 512, 1, False)[0]), 1000)
        self.assertEqual(tg._instances(H, X0, Z0, 512, 1, False)[0], [], "and not beside the paint")

    def test_ground(self):
        x, z = self.grid()
        shape = x.shape
        mc = np.zeros(shape + (len(tg.CLASSES),))
        mc[..., tg.CLASSES.index("flat")] = 1.0
        for look, want in (("forest", {210, 630, 57}), ("meadow", {74, 958, 163}), ("gravel", {16}), ("rock", {1009, 1011, 158})):
            P = tp.Paint(v1.spec("pn_g_" + look, [({"look": look}, {(2, 2): FULL})]))
            w = P.apply(tg.material_weights(mc, x, z, 1), mc, x, z, np.full(shape, 100.0), np.ones(shape))
            got = {tg.MATS[i] for i in np.nonzero(w.reshape(-1, w.shape[-1]).sum(0) > 1e-6)[0]}
            self.assertEqual(got, want, look)

    def test_plants(self):
        ox, oz = T22[0] + 128, T22[1] + 128
        H = v1.flat(v1.spec("pn_p", [({"look": "forest"}, {(2, 2): FULL})]))
        self.assertGreater(sum(len(tg._plants(H, ox, oz, 128, 1, ch)) for _, ch in tg.SMALL_LAYERS), 100)

    def test_far_canopy_is_the_painted_one(self):
        x, z = self.grid()
        H = v1.flat(v1.spec("pn_c", [({"look": "forest"}, {(2, 2): FULL})]))
        self.assertGreater(float(tg.forest_cover(H, x, z, 1, rule=not tg.CANOPY_PAINTED).min()), 0.99)
        xo, zo = self.grid((X0, Z0))
        self.assertEqual(float(tg.forest_cover(H, xo, zo, 1, rule=not tg.CANOPY_PAINTED).max()), 0.0)

    def test_style_goes_back(self):
        tg.apply_style(None)
        self.assertEqual((tg.PAINT_GROUND, tg.CANOPY_PAINTED), ({}, False))


class NeverStopsTheBuildTests(unittest.TestCase):
    """What grows on the paint never stops a build (user, 2026-12-29: one tree on a wall did): a patch refused for its trees and small plants alone is made again without them."""
    TREE = "patch_10_10_22.streampatch: 6301 quads 12760 tris, 546 baked trees  ERRORS ['tree height off ground 0.14 m at (-7100, 4300)']  ONLY ITS TREES AND PLANTS\n"
    PLANT = "patch_09_20_44.streampatch: [full: rung] 900 quads  ERRORS ['plant height off ground 0.06 m at (-6000, 4200)', 'plant in water']  ONLY ITS TREES AND PLANTS\n"
    MESH = "patch_09_20_45.streampatch: 900 quads  ERRORS ['3 open control-mesh edges (holes)', 'tree in water']\n"
    GOOD = "patch_10_11_21.streampatch: 256 quads 512 tris  ok\n"

    def test_only_what_grows(self):
        got = terrain.grown_refused(self.TREE + self.GOOD + self.PLANT + "files with errors: 2 of 3\n")
        self.assertEqual(got, {"patch_10_10_22.streampatch": (10, 10, 22, ["tree height off ground 0.14 m at (-7100, 4300)"]),
                               "patch_09_20_44.streampatch": (9, 20, 44, ["plant height off ground 0.06 m at (-6000, 4200)", "plant in water"])})

    def test_anything_else_still_stops_it(self):
        self.assertEqual(terrain.grown_refused(self.TREE + self.MESH + "files with errors: 2 of 2\n"), {})
        self.assertEqual(terrain.grown_refused(self.TREE), {}, "a checker that did not come to its end")
        self.assertEqual(terrain.grown_refused(self.GOOD + "files with errors: 0 of 1\n"), {})

    def test_the_run_without_what_grows(self):
        run = ["terrain_gen.py", "P", 2, 5, "--lods", "10,11,12", "--grid", 16, "--report", "r.json", "--paint", "p.json"]
        self.assertEqual(terrain.without_grown(run, 10, ["10_22"], "bare.json"),
                         ["terrain_gen.py", "P", 2, 5, "--lods", "10", "--grid", 16, "--report", "bare.json", "--paint", "p.json", "--only", "10_22", "--no-trees"])
        self.assertEqual(terrain.without_grown(run + ["--only", "10_22,11_22"], 10, ["10_22"], "b")[-3:], ["--only", "10_22", "--no-trees"])
        self.assertEqual(run[5], "10,11,12", "the run's own arguments stay")

    def test_the_warning(self):
        for errors, pos in ((["tree height off ground 0.14 m at (-7100, 4300)"], [-7100.0, 4300.0]), (["tree in water"], None)):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                terrain.left_out(10, 10, 22, errors)
            said = json.loads(out.getvalue().split("@issue ", 1)[1])
            self.assertEqual((said["severity"], said["step"]), ("warning", "terrain"))
            self.assertIn("1024 x 1024 m", said["msg"])
            if pos:
                self.assertEqual(said["pos"], pos)

    def test_no_plants_without_trees(self):
        """--no-trees leaves the painted small plants out too."""
        import test_t6
        H = test_t6.baked(v1.FlatH(100.0))                     # (the kernels take no FlatH)
        H.paint, d = tp.Paint(v1.spec("n_bare", [({"look": "grassland", "plants": 1}, {(2, 2): FULL})])), os.path.join(v1.TMP, "bare")
        os.makedirs(d, exist_ok=True)
        px, pz = (int((v - o) // 512) for v, o in zip(T22, tg.worldlayout.patch_origin(0, 0, 512)))
        self.assertGreater(tg.write_patch(d, 9, px, pz, H, 24)[1]["plants"], 1000)
        self.assertNotIn("plants", tg.write_patch(d, 9, px, pz, H, 24, trees=False)[1])


@unittest.skipUnless(os.path.exists(os.path.join(v1.VERIFY, "work", "heightmap", "heightmap.npy")), "needs build/verify_n")
class PatchTests(unittest.TestCase):
    def test_far_patch(self):
        """The LOD 12 patch of a bare island with one painted forest: a canopy at the paint, passing the checker."""
        import contextlib
        import io
        import terrain_gen_check as chk
        import terrain_sites
        st = dict(style_of(preset="none"), canopy="painted")
        out = os.path.join(v1.TMP, "pn_far")
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        try:
            tg.apply_style(st)
            H = tg.heightfield(1, 5, 1, 0.0, os.path.join(v1.VERIFY, "work", "heightmap", "heightmap.npy"), "-200,800")
            H.sites = terrain_sites.Sites(os.path.join(v1.VERIFY, "work", "heightmap", "sites.json"))
            H.paint = tp.Paint(v1.spec("pn_far", [({"look": "forest"}, {(3, 4): FULL})]))
            px, pz = int((X0 + 16384) // 4096), int((Z0 + 16384) // 4096)
            f, _ = tg.write_patch(out, 12, px, pz, H, 16, True, 1, True, True)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok = chk.check_patch(f, H)
            self.assertTrue(ok, buf.getvalue())
            self.assertRegex(buf.getvalue(), r"forest [1-9]\d*%")
        finally:
            tg.apply_style(None)


if __name__ == "__main__":
    unittest.main()
