"""R3-k tests: a chaos prop is built as the WHOLE vanilla chaos object (objects_place "with": "chaos", chaos_nodes): a sphere tank
comes with its base platform, legs, rubble and the position-less event repeater that shows the rubble, one CChaosReward of its own
type; the editor's chaos presets name models that the builder finds in a vanilla chaos object of that type.

python tools/editor/test_r3k.py    (from workspace/; reads the game's bundles through build/assets.db, ~1 min the first time)
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools"))
import rtpc  # noqa: E402

SPHERE = "models/jc_environments/structures/military/spheretank/spheretank_spheretank.lod"
OPTIONS = os.path.join(WS, "tools", "editor", "schema", "options", "chaos_types.json")


class WholeChaosObject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import objects_place as op
        cls.op = op
        cls.dir = tempfile.TemporaryDirectory()
        spec = {"name": "r3k", "folder": "locations/world_locations/jc3mod_r3k/", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                "objects": [{"asset": SPHERE, "pos": [100, 1100, 100], "yaw": 30, "chaos": {"type": "SPHERE_TANK"}}]}
        p = os.path.join(cls.dir.name, "spec.json")
        json.dump(spec, open(p, "w"))
        out = os.path.join(cls.dir.name, "o", "out")
        op.build(p, out)
        from asset_bundles import sarc_entries
        from asset_names import aaf_decompress
        d = aaf_decompress(open(os.path.join(out, "locations", "world_locations", "jc3mod_r3k", "r3k.nl"), "rb").read())
        name, o, n = next(e for e in sarc_entries(d) if e[0].endswith(".blo") and e[1])
        cls.root = rtpc.parse(d[o:o + n])
        cls.models = {(op.name_of(op.Store(op.DB), op.i32(c.get(op.FILENAME)) & 0xFFFFFFFF) or "?").rsplit("/", 1)[-1]
                      for c in cls.root.children if c.get(op.CLASS) == b"CRigidObject" and c.get(op.FILENAME)}

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_the_base_and_the_rubble_come_along(self):
        for m in ("spheretank_spheretank.lod", "spheretank_base_platform.lod", "spheretank_base_leg.lod", "spheretank_support_leg.lod",
                  "spheretank_platform_debris_00.lod", "chaos_sphere_base01.lod"):
            self.assertIn(m, self.models)
        self.assertGreater(len(self.root.children), 150)

    def test_the_rubble_repeater_keeps_no_position(self):
        op = self.op
        reps = [c for c in self.root.children if c.get(op.CLASS) == b"CEventRepeater"]
        self.assertTrue(reps)
        self.assertTrue(all(c.get(op.WORLD) is None for c in reps))

    def test_one_reward_of_its_own_type(self):
        op = self.op
        rewards = [c for c in self.root.children if c.get(op.CLASS) == b"CChaosReward"]
        self.assertEqual(len(rewards), 1)
        self.assertEqual(rewards[0].get(op.REWARD_TYPE).rstrip(b"\0"), b"SPHERE TANK")

    def test_ids_are_unique(self):
        op = self.op
        ids = [m.get(op.NODE_ID) for c in self.root.children for m, _ in rtpc.walk(c) if m.get(op.NODE_ID) is not None]
        self.assertEqual(len(ids), len(set(ids)))


class Posture(unittest.TestCase):
    """2026-12-29: a chaos object whose lead model lies in the object (the fuel tank's is a pipe elbow turned by 90 degrees) lay on its side."""

    def place(self, ctype, **kw):
        import objects_place as op
        lod = {o["value"]: o for o in json.load(open(OPTIONS, encoding="utf-8"))["options"]}[ctype]["model"]
        with tempfile.TemporaryDirectory() as d:
            json.dump({"name": "r3p", "folder": "locations/world_locations/jc3mod_r3p/", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                       "objects": [dict({"asset": lod, "pos": [100, 1100, 100], "yaw": 40, "with": "prefab", "chaos": {"type": ctype}}, **kw)]},
                      open(os.path.join(d, "s.json"), "w"))
            op.build(os.path.join(d, "s.json"), os.path.join(d, "o", "out"))
            from asset_bundles import sarc_entries
            from asset_names import aaf_decompress
            b = aaf_decompress(open(os.path.join(d, "o", "out", "locations", "world_locations", "jc3mod_r3p", "r3p.nl"), "rb").read())
        name, o, n = next(e for e in sarc_entries(b) if e[0].endswith(".blo") and e[1])
        return op, rtpc.parse(b[o:o + n]).children

    def mats(self, op, nodes, cls):
        import numpy as np
        ms = [np.frombuffer(c.get(op.WORLD), "<f4").reshape(4, 4).astype(float) for c in nodes if c.get(op.CLASS) == cls and c.get(op.WORLD)]
        for M in ms:
            M[:3, :3] /= np.linalg.norm(M[:3, :3], axis=1, keepdims=True)                             # (a decal's size is in its matrix)
        return ms

    def test_a_fuel_tank_stands_upright_on_the_ground(self):
        op, nodes = self.place("FUEL_TANK", stand=True)
        decals = self.mats(op, nodes, b"CStaticDecalObject")
        self.assertTrue(decals and all(abs(M[:3, 1]).max() > 0.999 for M in decals))                # its scorch marks lie flat
        self.assertLess(abs(sorted(M[3, 1] for M in decals)[len(decals) // 2] - 1100), 0.01)          # at the height it was placed at
        up = [abs(M[:3, 1]).max() > 0.999 for M in self.mats(op, nodes, b"CRigidObject")]
        self.assertGreater(sum(up) / len(up), 0.75)

    def test_what_stood_upright_is_placed_as_before(self):
        import objects_place as op
        st = op.Store(op.DB)
        opts = {o["value"]: o for o in json.load(open(OPTIONS, encoding="utf-8"))["options"]}
        for t, turned in (("SPHERE_TANK", False), ("SATELLITE_DISH", False), ("BAV_DUMP_TRAILER", False), ("FUEL_TANK", True), ("DOPPLER_RADAR", True)):
            tpl = op.chaos_template(st, opts[t]["model"], t)[2]                                       # (the trailer stood on a slope: level)
            self.assertEqual(op.chaos_posture(tpl, op.chaos_nodes(tpl)) is not None, turned, t)


class Presets(unittest.TestCase):
    def test_preset_models_are_in_a_vanilla_chaos_object_of_their_type(self):
        import objects_place as op
        st = op.Store(op.DB)
        opts = {o["value"]: o for o in json.load(open(OPTIONS, encoding="utf-8"))["options"]}
        for t in ("SPHERE_TANK", "SATELLITE_DISH", "DOPPLER_RADAR"):
            ts = op.chaos_template(st, opts[t]["model"], t)
            self.assertIsNotNone(ts, t)
            self.assertGreaterEqual(len(op.chaos_nodes(ts[2])) + 1, opts[t]["parts"] // 2, t)

    def test_the_satellite_dish_stands_on_its_base(self):
        # in-game 2026-10-30: the dish preset lay tipped (a wall-mounted vanilla dish); presets now give the common form
        # (r3_chaos_parts.common_form_anchor): 72 of the 113 vanilla dishes stand on attachable_radar_a_base, 41 hang on a wall
        import objects_place as op
        st = op.Store(op.DB)
        opts = {o["value"]: o for o in json.load(open(OPTIONS, encoding="utf-8"))["options"]}
        self.assertTrue(opts["SATELLITE_DISH"]["model"].endswith("/attachable_radar_a_base.lod"))
        ts = op.chaos_template(st, opts["SATELLITE_DISH"]["model"], "SATELLITE_DISH")
        models = {(op.name_of(st, op.i32(n.get(op.FILENAME)) & 0xFFFFFFFF) or "?").rsplit("/", 1)[-1]
                  for n in [ts[2]] + [x[0] for x in op.chaos_nodes(ts[2])] if n.get(op.CLASS) == b"CRigidObject" and n.get(op.FILENAME)}
        for m in ("attachable_radar_a_base.lod", "attachable_radar_a_swivel.lod", "attachable_radar_a_dish.lod"):
            self.assertIn(m, models)
        self.assertNotIn("attachable_radar_a_wallmount.lod", models)


if __name__ == "__main__":
    unittest.main()
