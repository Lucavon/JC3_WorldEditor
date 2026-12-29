"""PN tests: what is painted grows on every island, also on one where nothing grows by itself (vegetation.preset none): the style keys
`paint_ground` and `canopy` (steps/terrain.py, terrain_gen.apply_style), the painted ground, trees, plants and far canopy they give
(terrain_paint.Paint), and that nothing else of the bare island changes.

  python tools/editor/test_pn.py
"""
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
