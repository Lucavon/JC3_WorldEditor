"""SLB (2026-10-22): a "Streetlight rural A" placed from the editor came without its lantern, light, base and joints.
From workspace/:  python -m unittest tools.editor.test_slb

Cause, pinned here: the editor never set `with`, so objects_place copied only the template node (`mesh_full`: pole + curved
arm). tester-b's r1 town build has 1 node per street light, the hand-written island entity ("with": "group") has 12. Fix: the
editor's new props carry "with": "prefab" (core/placement.gd EXTRA), and objects_place.prefab_nodes takes the whole group only
when the template is glued to other parts by object ids (constraints, damage controllers), so a sandbag does not pull in a
47-node wall. Needs build/assets.db; writes build/slb_test/.
"""
import json
import os
import shutil
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools"))
import objects_place as op  # noqa: E402
import rtpc  # noqa: E402
from modmerge import ad_sarc  # noqa: E402

OUT = os.path.join(WS, "build", "slb_test")
LAMP = "models/jc_environments/structures/infrastructure/streetlight/streetlight_rural_a.lod"
SANDBAG = "models/jc_environments/structures/military/sandbags/sandbags_sandbag01.lod"
RAILING = "models/jc_environments/structures/military/walkways/walkway_railing_2m_railing_2m1_dest1.lod"
BARREL = "models/jc_environments/structures/military/checkpoint_a/checkpoint_a_barrel_red_b.lod"
TB_TOWN = os.path.join(WS, "build", "tb_town", "out", "locations", "world_locations", "jc3mod_tb_town", "island_props.nl")
DB_OK = os.path.exists(op.DB)


def blo_of(path):
    with open(path, "rb") as f:
        d = f.read()
    return rtpc.parse([b for n, b, _ in ad_sarc.decode_bundle(d)[1] if n.endswith(".blo")][0])


def pos(n):
    return np.frombuffer(n.get(op.WORLD), "<f4").reshape(4, 4)[3, :3].astype(np.float64)


@unittest.skipUnless(DB_OK, "needs build/assets.db")
class TestPrefabNodes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from asset_closure import Store
        cls.st = Store(op.DB)

    def tpl(self, lod):
        ts = op.find_templates(self.st, lod)
        self.assertTrue(ts, lod)
        return ts[0][2]

    def test_street_light_is_a_prefab(self):
        t = self.tpl(LAMP)
        p = op.prefab_nodes(t)
        self.assertEqual(len(p), len(op.group_nodes(t)))
        cls = sorted(n.get(op.CLASS).decode() for n, _ in p)
        self.assertGreaterEqual(cls.count("CRigidObject"), 5)       # pole pieces, lantern, base
        self.assertEqual(cls.count("CConstraint"), 2)
        self.assertEqual(cls.count("CDamageController"), 2)
        self.assertTrue(any(c.get(op.CLASS) == b"CDynamicLightObject" for n, _ in p for c in n.children), "the lantern's light")

    def test_lone_models_stay_alone(self):
        for lod in (SANDBAG, RAILING, BARREL):
            t = self.tpl(lod)
            self.assertEqual(op.prefab_nodes(t), [], lod)
        self.assertGreater(len(op.group_nodes(self.tpl(SANDBAG))), 20, "\"group\" would pull in a sandbag wall")


@unittest.skipUnless(DB_OK, "needs build/assets.db")
class TestBuild(unittest.TestCase):
    """Builds a three-object props location: the street light as the town project had it (no `with`), as the editor makes it
    now ("prefab"), and a sandbag with "prefab"."""

    @classmethod
    def setUpClass(cls):
        shutil.rmtree(OUT, ignore_errors=True)
        os.makedirs(OUT)
        spec = {"name": "slb_props", "folder": "locations/world_locations/jc3mod_slb/",
                "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                "objects": [{"asset": LAMP, "pos": [8846.56, 1085.17, 5777.31], "yaw": 0},
                            {"asset": LAMP, "pos": [8816.56, 1085.0, 5819.81], "yaw": 90, "with": "prefab"},
                            {"asset": SANDBAG, "pos": [8830.0, 1085.0, 5800.0], "yaw": 0, "with": "prefab"}]}
        sp = os.path.join(OUT, "spec.json")
        with open(sp, "w") as f:
            json.dump(spec, f)
        op.build(sp, os.path.join(OUT, "out"))
        cls.root = blo_of(os.path.join(OUT, "out", "locations", "world_locations", "jc3mod_slb", "slb_props.nl"))

    def nodes_of(self, i):
        loc = "locations/world_locations/jc3mod_slb/slb_props"
        own = {op.H("%s obj %d" % (loc, i))} | {op.H("%s obj %d.%d" % (loc, i, k)) for k in range(1, 64)}
        return [n for n in self.root.children if n.name in own]

    def test_without_with_only_the_pole(self):
        self.assertEqual(len(self.nodes_of(0)), 1)                   # the bug: mesh_full alone

    def test_prefab_street_light_whole(self):
        ns = self.nodes_of(1)
        self.assertEqual(len(ns), 12, [n.get(op.NAME) for n in ns])
        lamp = [n for n in ns if any(c.get(op.CLASS) == b"CDynamicLightObject" for c in n.children)]
        self.assertEqual(len(lamp), 1, "one lantern with its lights")
        # the lantern hangs where it does on the island, whose street light also has yaw 90 (built with "group"):
        # +1.59 m east, +5.96 m up of the pole (build/verify_n island_props: mesh_lamp -9798.41 vs pole -9800.0)
        off = pos(lamp[0]) - pos(ns[0])
        np.testing.assert_allclose(off, [1.59, 5.96, 0.0], atol=0.05)

    def test_prefab_sandbag_alone(self):
        self.assertEqual(len(self.nodes_of(2)), 1)

    def test_town_build_had_the_bug(self):
        if not os.path.exists(TB_TOWN):
            self.skipTest("build/tb_town not built")
        tops = [n for n in blo_of(TB_TOWN).children if n.get(op.FILENAME) and op.i32(n.get(op.FILENAME)) & 0xFFFFFFFF ==
                op.H(LAMP)]
        self.assertTrue(tops)
        self.assertTrue(all(not any(c.get(op.CLASS) == b"CDynamicLightObject" for c in n.children) for n in tops))
        names = [(n.get(op.NAME) or b"").decode() for n in blo_of(TB_TOWN).children]
        self.assertNotIn("mesh_lamp", names, "no lantern part in the r1 town build")


class TestEditorDefault(unittest.TestCase):
    def test_placement_sets_prefab(self):
        with open(os.path.join(WS, "godot", "editor", "core", "placement.gd"), encoding="utf-8") as f:
            self.assertIn('"prop": {"with": "prefab"}', f.read())
        with open(os.path.join(WS, "tools", "editor", "schema", "kinds", "prop.json"), encoding="utf-8") as f:
            w = next(p for p in json.load(f)["props"] if p["name"] == "with")
        self.assertIn("prefab", w["tooltip"])


if __name__ == "__main__":
    unittest.main()
