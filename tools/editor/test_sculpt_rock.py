"""The rock on 3D-sculpted faces (tools/native/crates/texel/src/rock.rs, terrain_gen.rock_rule; docs/sculpt3d.md "Rock on sculpted faces"): which materials the rule takes for a palette, and a
patch built with it: a wall is not one rock, nothing that grows lies under a roof, paint on which nothing grows shows there.

  python tools/editor/test_sculpt_rock.py
"""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [HERE, os.path.join(WS, "tools", "re")]
import terrain_gen as tg  # noqa: E402
import terrain_gen_vanilla as tgv  # noqa: E402
import terrain_paint as tp  # noqa: E402
import terrain_sculpt3d  # noqa: E402
import terrain_sites  # noqa: E402
import test_t6  # noqa: E402
import test_v1 as v1  # noqa: E402

LOOKS = os.path.join(WS, "tools", "editor", "schema", "constants", "ground_looks.json")
PX, PZ = 10, 42                                                # the LOD 9 patch on test_v1's painted tile
MID = (v1.T22[0] + 256.0, v1.T22[1] + 256.0)
MOUNTAIN = set(tg.ROCK_FAMILIES[""])


class Rule(unittest.TestCase):
    def test_the_family_follows_the_palette(self):
        rule = lambda *mats: tg.rock_rule([(m, 1.0) for m in mats])                 # noqa: E731
        self.assertEqual(rule(1009, 1011, 957)[0], tg.ROCK_FAMILIES[""], "a palette with plants keeps the rock with a few of them")
        self.assertEqual(rule(1009, 1011, 158)[0], rule(1009, 1011, 158)[1], "a bare one stays bare")
        for name, fam in tg.ROCK_FAMILIES.items():
            own = [m for m in fam if tg.is_rock(m)][:2]
            self.assertLessEqual(set(rule(*own)[1]), set(fam), name)
            self.assertFalse([m for m in rule(*own)[1] if tg.living(m)], "nothing grows under a roof (%s)" % name)

    def test_grass_drawn_on_rock_needs_the_open_sky(self):
        """158 is "eroded rock with grass": the game grows nothing on it, but it put a lawn into the user's bore (2026-12-29)."""
        self.assertFalse(tg.grows(158) or tg.grows(613))
        self.assertTrue(tg.living(158) and tg.living(613) and tg.living(74))
        self.assertFalse([m for m in (211, 1004, 199, *MOUNTAIN - {1008}) if tg.living(m)], "sand, dirt and bare rock lie anywhere")
        look = tg.rock_look()
        self.assertLessEqual({158, 613, 74}, set(look["grows"]), "the game's quick view takes the same list")

    def test_a_choice_of_the_user_stays(self):
        self.assertIsNone(tg.rock_rule([(1011, 1.0)]), "one material")
        self.assertIsNone(tg.rock_rule([(211, 1.0), (74, 1.0)]), "no rock at all")

    def test_only_patches_with_a_sculpt_carry_the_rock(self):
        H = types.SimpleNamespace(touches=lambda box: box[0] < 0.0, climate=None)
        self.assertEqual(tg.rock_materials(H, (0.0, 0.0, 512.0, 512.0)), [])
        self.assertLessEqual({1011, 1012, 1013, 1014}, set(tg.rock_materials(H, (-512.0, 0.0, 0.0, 512.0))))
        self.assertEqual(tg.rock_materials(types.SimpleNamespace(), (0.0, 0.0, 1.0, 1.0)), [], "a ground without a sculpt")

    def test_the_editor_knows_what_shows_under_a_roof(self):
        """`bare` of a look (the brush's word on paint under a roof) = nothing grows on its ground, or it is the rock class, whose rock is the rule's there."""
        with open(LOOKS, encoding="utf-8") as f:
            looks = json.load(f)["looks"]
        for name, L in looks.items():
            if name == "custom":
                continue
            mats = [e[0] for e in L["ground"]] if "ground" in L else [e[0] for e in tg.VARIANTS.get(L["class"]) or [(tg.MAT[L["class"]],)]]
            self.assertEqual(bool(L.get("bare")), L.get("class") == "rock" or not any(tg.living(m) for m in mats), name)


class Ridge:
    """Land 40 m over the sea with a ridge of 90 m along z through the patch's middle."""
    seed = 1

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        return tg.SEA + 40 + 90 * np.exp(-((x - MID[0]) / 45.0) ** 2) + 0 * z


def strokes():
    """A bore through the ridge, and a tower of rock pulled out of the land beside it."""
    bore = [((MID[0] - 110 + 4.0 * i, tg.SEA + 48.0, MID[1]), (0.0, 1.0, 0.0)) for i in range(56)]
    tower = [((MID[0] - 170, tg.SEA + 40.0 + 4.0 * i, MID[1] + 130), (0.0, 1.0, 0.0)) for i in range(22)]
    return "\n".join(terrain_sculpt3d.kernel_strokes([("tunnel", {"radius": 9.0}, bore), ("add", {"radius": 30.0, "strength": 4.0}, tower)])) + "\n"


@unittest.skipUnless(os.path.isdir(tg.TEMPLATE_DIR), "needs build/clone_c (template patches)")
class Patch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="sculpt_rock_")
        cls.H = terrain_sculpt3d.Sculpt3dField(test_t6.baked(Ridge(), (1, 5)), strokes())
        cls.built = {look: cls.build(look) for look in (None, "forest", "sand")}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    @classmethod
    def build(cls, look, sites=None):
        """(world position, normal, main material, second or 1023, tint 0..255) per material texel of the patch, the whole tile painted with `look`."""
        cls.H.paint = tp.Paint(v1.spec("rock_%s" % look, [({"look": look, "slope": [0, 90]}, {(2, 2): v1.FULL})])) if look else None
        cls.H.sites = sites
        run = {"out": os.path.join(cls.d, str(look) + ("_road" if sites else "")), "grid": 24, "forest": True, "seed": 1, "soft": True, "trees": False, "mix_all": False}
        os.makedirs(run["out"])
        old = dict(tg.MESH)
        try:
            tg.MESH.update(mode="adaptive", budget=2048, tol=4.0, directions="vertical")
            path = tg.write_patch_ladder(run, 9, PX, PZ, cls.H, None)[0]
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)
        with open(path, "rb") as f:
            data = f.read()
        real, tgv.vanilla_read = tgv.vanilla_read, lambda _p: data
        try:
            t = tgv._tp(*tgv.load_vanilla(9, PX, PZ, None)[:3])
        finally:
            tgv.vanilla_read = real
        m = tgv.Mesh(t, 9)
        e = m.texels()
        P = m.surface(e) + [v1.T22[0], 0.0, v1.T22[1]]
        even = (e["i"] % 2 == 0) & (e["j"] % 2 == 0)
        raw = lambda k, f, d: np.frombuffer(zlib.decompress(t[k][f].data), d)       # noqa: E731
        w = t["TerrainMaterialDuplexTexture"]["Width"]
        at = (e["j"] // 2 * w + e["i"] // 2)[even]
        word = raw("TerrainMaterialDuplexTexture", "Data", "<u4")[at]
        n = raw("TerrainNormalTexture", "NormalTexture", np.uint8).reshape(-1, 4)[(e["j"] * t["TerrainNormalTexture"]["Width"] + e["i"])[even], :3] / 127.5 - 1
        return types.SimpleNamespace(P=P[even], n=n, a=(word >> 4) & 1023, b=(word >> 17) & 1023, tint=raw("TerrainColorTexture", "Data", np.uint8).reshape(-1, 4)[at, 0])

    def bore(self, r):
        P = r.P
        return (np.abs(P[:, 0] - MID[0]) < 25) & (np.abs(P[:, 2] - MID[1]) < 12) & (P[:, 1] < tg.SEA + 70)

    def tower(self, r):
        return (np.hypot(r.P[:, 0] - MID[0] + 170, r.P[:, 2] - MID[1] - 130) < 60) & (r.P[:, 1] > tg.SEA + 48) & (r.n[:, 1] < 0.6)

    def test_a_wall_is_not_one_rock(self):
        r = self.built[None]
        a = r.a[self.tower(r)]
        self.assertGreater(len(a), 300)
        kinds, n = np.unique(a, return_counts=True)
        self.assertLessEqual(set(kinds.tolist()), MOUNTAIN)
        self.assertGreaterEqual(int((n > 0.03 * len(a)).sum()), 4, dict(zip(kinds.tolist(), n.tolist())))
        self.assertLess(n.max() / len(a), 0.6, "no rock takes the whole wall")

    def test_nothing_grows_in_a_bore(self):
        for look in (None, "forest"):
            r = self.built[look]
            k = self.bore(r)
            self.assertGreater(int(k.sum()), 100)
            on = set(r.a[k].tolist()) | set(r.b[k].tolist()) - {1023}
            self.assertFalse([m for m in on if tg.living(m)], look)

    def test_sand_painted_in_a_bore_shows(self):
        r = self.built["sand"]
        floor = self.bore(r) & (r.n[:, 1] > 0.8)
        self.assertGreater(float((r.a[floor] == 211).mean()), 0.9)

    def test_a_road_does_not_climb_the_wall(self):
        """A road's strip is a stripe of the map: where it meets a sculpted wall its asphalt, bare ground and clearing ran up the rock (2026-12-29, over a tunnel's mouth)."""
        x, z = MID[0] - 170.0, MID[1] + 130.0                      # the tower's axis
        p = os.path.join(self.d, "road.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"cell": [1, 5], "sites": [], "corridors": [{"name": "road", "points": [[x - 70 + 3.0 * i, z] for i in range(47)] + [[x + 68 - 3.0 * i, z] for i in range(45)],
                                                                    "half": 3.0, "clear": 14.0, "road_half": 6.5, "ramp": 4.0}]}, f)
        t = self.build(None, terrain_sites.Sites(p))
        near = (np.abs(t.P[:, 2] - z) < 4.0) & (np.abs(t.P[:, 0] - x) < 60.0)
        wall, land = near & (t.n[:, 1] < 0.5) & (t.P[:, 1] > tg.SEA + 50.0), near & (t.n[:, 1] > 0.95) & (t.P[:, 1] < tg.SEA + 44.0)
        self.assertTrue(wall.sum() > 20 and land.sum() > 20, (wall.sum(), land.sum()))
        self.assertGreater((t.a[land] == 276).mean(), 0.9, "asphalt on the land")
        self.assertEqual(int(np.isin(t.a[wall], (276, 160)).sum()), 0, "rock on the wall")

    def test_hollows_are_darker(self):
        r = self.built[None]
        self.assertGreater(int((r.tint[self.bore(r)] < 118).sum()), 20)
        far = np.abs(r.P[:, 2] - MID[1]) > 200
        self.assertEqual(set(r.tint[far].tolist()), {127}, "the ground no stroke reached keeps the plain tint")


if __name__ == "__main__":
    unittest.main()
