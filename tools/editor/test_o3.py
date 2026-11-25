"""Offline tests for O3 (standalone scenery kinds: decal, AO volume, effect emitter, speaker). From workspace/:
python -m unittest tools.editor.test_o3

Needs build/assets.db; the template index (build/cache/scenery_index.json) is built on first use (~40 s).
"""
import os
import struct
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import jc3proj  # noqa: E402
import objects_place as op  # noqa: E402
import rtpc  # noqa: E402
from steps import props as props_step  # noqa: E402

H = op.H


class Units(unittest.TestCase):
    def test_relink_keeps_global_ids(self):
        n = rtpc.Node(1, [(op.CLASS, 3, b"CSpeaker"), (op.NODE_ID, 13, struct.pack("<II", 5, 1)),
                          (0xC9084562, 13, struct.pack("<II", 0x8D7AEA13, 0x25E9))])
        m = op.copy_node(n)
        op.relink([n], "t")                                    # default (lights): zeroed
        self.assertEqual(n.get(0xC9084562), bytes(8))
        op.relink([m], "t", keep=op.GLOBAL_IDS)
        self.assertEqual(m.get(0xC9084562), struct.pack("<II", 0x8D7AEA13, 0x25E9))

    def test_global_id_lists_agree(self):
        import location_clone as lc
        self.assertEqual(set(lc.GLOBAL_LINKS), set(op.GLOBAL_IDS))

    def test_compiled_texture(self):
        self.assertEqual(op.compiled_texture("a/b_dif.tga"), "a/b_dif.ddsc")
        self.assertEqual(op.compiled_texture("a/b.DDS"), "a/b.ddsc")

    def test_step_passes_kind_and_frame(self):
        class W:
            pos, yaw, tilted = (1.0, 0.0, 2.0), 30.0, False

            def spec(self, num):
                return {"yaw": 30}

        class B:
            loc = {}

            def of(self, *kinds):
                return [{"kind": "decal", "name": "d", "props": {"texture": "x.tga", "size": [1, 1, 1]}, "world": W()}]
        o = props_step.objects(B())[0]
        self.assertEqual((o["kind"], o["yaw"], o["texture"], o["y"]), ("decal", 30, "x.tga", "ground"))


class BuildingsOnExtents(unittest.TestCase):
    """O3b: buildings on multi-cell and vanilla-base layers (T2 extents)."""

    def test_pads_measured_over_the_whole_extent(self):
        import tempfile
        from PIL import Image
        import buildings_spec
        import terrain_gen
        with tempfile.TemporaryDirectory() as d:
            n = 33
            img = np.zeros((n, 2 * (n - 1) + 1), np.uint16)
            img[:, n:] = 30000                           # second cell high, first cell low
            p = os.path.join(d, "hm.png")
            Image.fromarray(img).save(p)
            spec = {"cell": [1, 5], "hm_range": "-200,800", "extent": {"cells": [2, 1], "edge_fade": 0}}
            H = buildings_spec.ground(spec, p)
            self.assertEqual(tuple(H.cells), (2, 1))
            x2 = -16384 + 2 * 4096 + 1500                 # inside the second cell
            ref = terrain_gen.HeightmapIsland(p, 1, 5, cells=(2, 1), fade=0.0)
            self.assertAlmostEqual(float(H(x2, 4096 + 2000)), float(ref(x2, 4096 + 2000)), places=4)
            self.assertGreater(float(H(x2, 4096 + 2000)), float(H(x2 - 3000, 4096 + 2000)) + 100)
            spec.pop("extent")                            # no extent: one cell, today's heightfield
            self.assertEqual(tuple(buildings_spec.ground(spec, p).cells), (1, 1))

    def test_heightmap_step_no_longer_refuses_buildings(self):
        from steps import heightmap

        class B:
            t = {"cells": [2, 1], "base": "seabed"}
            cell = (1, 5)
            shared = {}

            def of(self, *kinds):
                return [{"kind": "building", "name": "b"}] if "building" in kinds else []
        self.assertEqual(heightmap.extent(B())["cells"], [2, 1])


@unittest.skipUnless(os.path.exists(op.DB), "needs build/assets.db")
class Writer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from asset_closure import Store
        cls.st = Store(op.DB)

    def make(self, **ob):
        return op.make_scenery(self.st, ob, [10.0, 100.0, 20.0])

    def test_schema_options_are_index_keys(self):
        import scenery_index
        idx = scenery_index.load()
        k = jc3proj.load_schema()["kinds"]
        for kind, (cls, key, default) in op.SCENERY.items():
            by = {p["name"]: p for p in k[kind]["props"]}
            vals = {o["value"] for o in by[key]["options"]}
            self.assertEqual(by[key]["default"], default, kind)
            self.assertIn(default, vals, kind)
            n = len(idx[cls]) if kind != "effect" else sum(1 for e in idx[cls].values() if e.get("path"))
            self.assertEqual(len(vals), n, kind)
            for s in op.SCENERY_PROPS:
                if op.SCENERY_PROPS[s][1] is None or kind in op.SCENERY_PROPS[s][1]:
                    self.assertIn(s, by, (kind, s))

    def test_decal(self):
        tex = "models/jc_environments/shared/textures/decals/roads/road_parking_line_alpha_dif.tga"
        n, M, files, _ = self.make(kind="decal", texture=tex, size=[2, 0.5, 5], yaw=90)
        self.assertEqual(n.get(op.CLASS), b"CStaticDecalObject")
        self.assertIn(op.compiled_texture(tex), files)
        W = np.frombuffer(n.get(op.WORLD), "<f4").reshape(4, 4)
        np.testing.assert_allclose(np.linalg.norm(W[:3, :3], axis=1), [2, 0.5, 5], atol=1e-5)
        np.testing.assert_allclose(W[3, :3], [10, 100, 20])
        self.assertEqual(struct.unpack("<i", n.get(H("visible")))[0], 1)

    def test_effect_plays_and_ships_its_files(self):
        n, M, files, _ = self.make(kind="effect", effect="effects/fire/generic_fire_sm_01.effc")
        self.assertEqual(struct.unpack("<i", n.get(H("play_on_enabled")))[0], 1)
        self.assertEqual(files[-1], "effects/fire/generic_fire_sm_01.effc")
        self.assertTrue(any(f.startswith("effects/textures/") for f in files))

    def test_speaker_and_ao(self):
        n, *_ = self.make(kind="speaker", sound="speaker_light_buzz", energy=3)
        self.assertEqual(struct.unpack("<f", n.get(H("energy")))[0], 3.0)
        self.assertNotEqual(n.get(0xC9084562), bytes(8))
        n, *_ = self.make(kind="ao_volume", size=[4, 3, 9], rain_occluder=False, max_ao=0.5)
        self.assertEqual(struct.unpack("<i", n.get(H("RainOccluder")))[0], 0)

    def test_prop_prefab_effect_closure(self):
        # O3c: the street light's zap effect ships with its textures / .trim (vanilla bundles carry them)
        files = op.effect_closure(self.st, "effects/destruction/props/electric_zap_street_light_01.effc")
        self.assertEqual(files[-1], "effects/destruction/props/electric_zap_street_light_01.effc")
        self.assertTrue(any(f.endswith(".ddsc") for f in files))
        self.assertTrue(all(f.startswith("effects/") for f in files))

    def test_refusals(self):
        with self.assertRaises(SystemExit):
            self.make(kind="decal", texture="no/such.tga")
        with self.assertRaises(SystemExit):
            self.make(kind="speaker", falloff=1.0)
        with self.assertRaises(SystemExit):
            self.make(kind="ao_volume", size=[1, 0, 1])


if __name__ == "__main__":
    unittest.main()
