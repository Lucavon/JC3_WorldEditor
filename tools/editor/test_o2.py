"""Offline tests for O2 (complete building clones: contents "full"). From workspace/:  python -m unittest tools.editor.test_o2

Synthetic units need nothing; the house C / church checks read vanilla locations through build/assets.db (no game, no dropzone).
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
import location_clone as lc  # noqa: E402
import objects_place as op  # noqa: E402
import rtpc  # noqa: E402

H = op.H
HOUSE_C = {"name": "t_house_c", "source": "locations/world_locations/48x41/48x41_ridge_settlement",
           "boxes": [[8490, 5154, 8512, 5174]], "match": "^(?!rural_wall|rural_gate|grass|flower|bush|rocks_)",
           "pivot": [8500.0, 1138.2, 5164.0], "target": [-9800.0, 1138.2, 5292.0], "yaw": 120.0, "contents": "full"}


def oid(a, b=1):
    return struct.pack("<II", a, b)


def node(name, cls, nid, ent=None, world=None, extra=()):
    props = [(lc.CLASS, 3, cls), (lc.NODE_ID, 13, nid)] + list(extra)
    if ent is not None:
        props.append((op.ENTITY_ID, 13, ent))
    if world is not None:
        props.append((lc.WORLD, 8, np.asarray(world, "<f4").tobytes()))
    return rtpc.Node(name, props)


class Schema(unittest.TestCase):
    def test_building_props(self):
        k = jc3proj.load_schema()["kinds"]["building"]
        by = {p["name"]: p for p in k["props"]}
        self.assertEqual({o["value"] for o in by["contents"]["options"]}, {"shell", "full"})
        self.assertEqual(by["contents"]["default"], "shell")
        self.assertEqual(by["content_margin"]["default"], lc.CONTENT_MARGIN)
        self.assertEqual(by["content_exclude"]["type"], "string")


class Units(unittest.TestCase):
    def test_share_entities(self):
        # two top-level nodes with the same source entity id: shared by default only with share_entities
        e = oid(0x1234, 7)
        for share in (False, True):
            a, b = node(1, b"CRigidObject", oid(1), e), node(2, b"CDamageController", oid(2), e)
            op.relink([a, b], "t", share_entities=share)
            same = a.get(op.ENTITY_ID) == b.get(op.ENTITY_ID)
            self.assertEqual(same, share)

    def test_verify_blo(self):
        root = rtpc.Node(0, [], [node(1, b"CRigidObject", oid(1)), node(2, b"CConstraint", oid(2),
                                   extra=[(0x3E44CF13, 13, oid(1)), (0x3F9C2508, 13, oid(99))])])
        self.assertEqual(len(lc.verify_blo(rtpc.build(root))), 1)           # the link to 99 does not resolve
        root.children[1].set(0x3F9C2508, oid(2))
        self.assertEqual(lc.verify_blo(rtpc.build(root)), [])
        ev = (0xAAAA, 14, struct.pack("<I", 1) + oid(5, 6))
        root.children[0].props.append(ev)
        self.assertEqual(len(lc.verify_blo(rtpc.build(root))), 1)           # an event token used once
        root.children[1].props.append(ev)
        self.assertEqual(lc.verify_blo(rtpc.build(root)), [])

    def test_obc_vegc_select(self):
        he = np.array([[1, 2, 3], [1, 1, 1]], "<f4")
        M0 = np.stack([np.eye(4), np.eye(4)]).astype("<f4")
        M0[0, 3, :3] = (10, 5, 20)
        M0[1, 3, :3] = (500, 5, 500)
        obc = struct.pack("<II", 1, 2) + np.concatenate([he, M0.reshape(2, 16)], 1).tobytes()
        M, _ = lc.placement([10, 5, 20], [100, 6, 200], 90.0)
        out, n, big = lc.obc_select(obc, [[0, 0, 50, 50]], M)
        self.assertEqual((n, big), (1, 3.0))
        a = np.frombuffer(out, "<f4", 19, 8)
        np.testing.assert_allclose(a[15:18], (100, 6, 200), atol=1e-4)      # the pivot lands on the target
        self.assertIsNone(lc.obc_select(obc, [[0, 0, 5, 5]], M)[0])
        veg = struct.pack("<3I", 3, 3, 2) + struct.pack("<3fII", 11, 5, 20, 0xABCD, 0) + struct.pack("<3fII", 400, 5, 400, 1, 0)
        out, n = lc.vegc_select(veg, [[0, 0, 50, 50]], M)
        self.assertEqual(n, 1)
        x, y, z, h, zero = struct.unpack_from("<3fII", out, 12)
        self.assertEqual((h, zero), (0xABCD, 0))
        np.testing.assert_allclose((x, y, z), (100.0, 6.0, 199.0), atol=1e-3)   # +1 m along +X, yaw 90 turns +X to -Z


CHURCH = {"name": "t_church", "source": "locations/region_02/civilian/town_01/town_01", "boxes": [[-425, 2325, -378, 2378]],
          "match": "^romanesque_", "pivot": [-400.0, 1133.1, 2350.0], "target": [-10116.0, 1133.1, 5990.0], "yaw": 0.0,
          "contents": "full", "content_exclude": "platform|chimney|flag_post"}


class Support(unittest.TestCase):
    """A kept object must stand on / hang from something the clone has (location_clone.support_check)."""

    ST = [("wall", np.array([0, 0, 0.0]), np.array([10, 8, 1.0]), None), ("steps", np.array([20, 0, 0.0]), np.array([24, 1, 4.0]), None)]
    cloned = staticmethod(lambda name, c: name == "wall")

    def check(self, parts, keep=None):
        return lc.support_check([[(np.array(p), m) for p, m in parts]], self.ST, self.cloned, 0.0, keep)[0]

    def test_cases(self):
        self.assertEqual(self.check([((5, 4, 0.5), "lamp")])[:2], (True, "shell"))             # on the cloned wall
        self.assertEqual(self.check([((22, 1.0, 2), "spot")])[:2][0], False)                    # on a steps piece left out, 1 m up
        self.assertEqual(self.check([((22, 0.3, 2), "spot")])[:2], (True, "ground"))            # low enough: the terrain carries it
        self.assertEqual(self.check([((50, 6, 50), "pole")])[:2], (True, "terrain"))            # nothing under it
        self.assertEqual(self.check([((22, 1.0, 2), "spot")], __import__("re").compile("spot"))[:2], (True, "content_keep"))
        # the lowest part is the anchor: a pole's lamp 6 m up does not matter
        self.assertTrue(self.check([((22, 0.1, 2), "pole"), ((22, 6, 2), "lamp")])[0])


class Church(unittest.TestCase):
    def test_floating_lamps_dropped(self):
        from asset_closure import Store
        st = Store(lc.DB)
        loc = lc.Location(st, CHURCH["source"])
        M, _ = lc.placement(CHURCH["pivot"], CHURCH["target"], CHURCH["yaw"])
        fb = lc.full_blo(st, CHURCH, M, "locations/t/t_church", loc)
        self.assertEqual(fb["counts"].get("CRigidObject", 0), 0)                          # 4 floor spotlights + wall lamp (+ one blank) all dropped
        dropped = fb["support"]["dropped"]
        spots = [d for d in dropped if any("floor_projector" in m for m in d["models"])]
        self.assertEqual(len(spots), 4)
        self.assertTrue(any(any("wall_small_002" in m for m in d["models"]) for d in dropped))
        # content_keep brings them back
        fb2 = lc.full_blo(st, dict(CHURCH, content_keep="floor_projector"), M, "locations/t/t_church", loc)
        self.assertGreater(fb2["counts"].get("CRigidObject", 0), 0)
        self.assertEqual(lc.verify_blo(fb["blo"]), [])


class HouseC(unittest.TestCase):
    """The real source location: the written .blo is complete and self-contained."""

    @classmethod
    def setUpClass(cls):
        from asset_closure import Store
        cls.st = Store(lc.DB)
        cls.loc = lc.Location(cls.st, HOUSE_C["source"])
        cls.M, _ = lc.placement(HOUSE_C["pivot"], HOUSE_C["target"], HOUSE_C["yaw"])
        cls.fb = lc.full_blo(cls.st, HOUSE_C, cls.M, "locations/t/t_house_c", cls.loc)

    def test_objects_copied(self):
        c = self.fb["counts"]
        for cls in ("CRigidObject", "CConstraint", "CDamageController", "CStaticDecalObject", "CAOVolumeObject", "CSpeaker"):
            self.assertGreater(c.get(cls, 0), 0, cls)
        self.assertNotIn("CRevolutionChecker", c)
        self.assertNotIn("CContextActionRule", c)

    def test_links_resolve_and_ids_are_new(self):
        self.assertEqual(lc.verify_blo(self.fb["blo"]), [])
        old = {m.get(lc.NODE_ID) for m, _ in rtpc.walk(rtpc.parse(self.st.read(HOUSE_C["source"] + ".blo")[2]))}
        new = {m.get(lc.NODE_ID) for m, _ in rtpc.walk(rtpc.parse(self.fb["blo"])) if m.get(lc.NODE_ID)}
        self.assertFalse(old & new)

    def test_no_context_action_children(self):
        for m, _ in rtpc.walk(rtpc.parse(self.fb["blo"])):
            self.assertFalse((m.get(lc.CLASS) or b"").startswith(lc.FULL_PRUNE))

    def test_lights_keep_the_shell_count_minus_dropped(self):
        shell = lc.light_blo(self.st, HOUSE_C, self.M, "x")
        n = sum(m.get(lc.CLASS) == b"CDynamicLightObject" for m, _ in rtpc.walk(rtpc.parse(self.fb["blo"])))
        self.assertEqual(n, shell[1] + shell[2] - 2)        # minus the 2 lights of the wall projectors hanging on a neighbour's wall (dropped)

    def test_shell_has_no_lamp_object_lights(self):
        # O3f: a shell clone keeps only the standalone lights; lamp-object lights would float without their lamps
        blo, na, nb = lc.light_blo(self.st, HOUSE_C, self.M, "x")
        n = sum(m.get(lc.CLASS) == b"CDynamicLightObject" for m, _ in rtpc.walk(rtpc.parse(blo)))
        self.assertEqual(n, na)
        self.assertGreater(nb, 0)
        names = {(m.get(op.NAME) or b"").decode() for m, _ in rtpc.walk(rtpc.parse(blo))}
        self.assertNotIn("light_spot", names)               # the source's street-lamp head light (house C's floating cone)

    def test_transform_moves_pivot_to_target(self):
        # a node at the pivot would land on the target: the decals' mean position moved by the same rigid motion
        src = rtpc.parse(self.st.read(HOUSE_C["source"] + ".blo")[2])
        dec = [np.frombuffer(n.get(lc.WORLD), "<f4").reshape(4, 4) for n in src.children if n.get(lc.CLASS) == b"CStaticDecalObject"]
        mine = [np.frombuffer(n.get(lc.WORLD), "<f4").reshape(4, 4) for n in rtpc.parse(self.fb["blo"]).children
                if n.get(lc.CLASS) == b"CStaticDecalObject"]
        self.assertEqual(len(dec), len(mine))
        d0 = np.linalg.norm(dec[0][3, [0, 2]] - np.array(HOUSE_C["pivot"])[[0, 2]])
        d1 = np.linalg.norm(mine[0][3, [0, 2]] - np.array(HOUSE_C["target"])[[0, 2]])
        self.assertAlmostEqual(d0, d1, 2)

    def test_exclude_drops_whole_prefabs(self):
        # house A's farm box holds two hinged gates (rural_gate_01 + constraints + damage controllers)
        src = {"name": "t_a", "source": "locations/world_locations/50x53/50x53_single_farm", "boxes": [[9380, 11018, 9405, 11042]]}
        loc = lc.Location(self.st, src["source"])
        root = rtpc.parse(self.st.read(src["source"] + ".blo")[2])
        by_hash = lc.bundle_names(loc)
        full, _ = lc.full_nodes(root, src["boxes"], lc.CONTENT_MARGIN, None, by_hash)
        less, left = lc.full_nodes(root, src["boxes"], lc.CONTENT_MARGIN, "rural_gate", by_hash)
        count = lambda ns, c: sum(n.get(lc.CLASS) == c for n in ns)
        self.assertEqual(count(full, b"CRigidObject") - count(less, b"CRigidObject"), 2)
        self.assertGreaterEqual(count(full, b"CConstraint") - count(less, b"CConstraint"), 1)
        self.assertEqual(left["excluded CRigidObject"], 2)

    def test_street_lights_and_bench_stay(self):
        c = self.fb["support"]["kept"]
        self.assertGreater(sum(c.values()), 0)
        models = {m for d in self.fb["support"]["dropped"] for m in d["models"]}
        self.assertTrue(all("wall_projector" in m for m in models), models)               # only the projectors on the neighbour's wall

    def test_default_is_shell(self):
        item = {k: v for k, v in HOUSE_C.items() if k != "contents"}
        res, lo, hi, counts = lc.clone(self.st, item, "locations/t/")
        self.assertEqual(lo.shape, (3,))
        # O3g/O3j: the shell carries no doors or fences: only the standalone lights, the lamps with their lights and facade decals
        self.assertTrue(set(counts) <= {"CRigidObject", "CConstraint", "CDamageController", "CTimeTrigger", "CEventTrigger",
                                        "CEffectPointEmitter", "CSpeaker", "CDynamicLightObject", "CForcePulse", "CEntityObject",
                                        "CStaticDecalObject"},
                        counts)

    def test_shell_decals(self):
        # O3j: the shell carries the source's visible facade decals that project onto the cloned walls, with their textures
        item = {k: v for k, v in HOUSE_C.items() if k != "contents"}
        res, lo, hi, counts = lc.clone(self.st, item, "locations/t/")
        names = {n for ext in res for n, _, _ in res[ext]}
        blo = next(d for n, d, _ in res[".nl"] if n.endswith(".blo"))
        decals = [m for m in rtpc.parse(blo).children if m.get(lc.CLASS) == b"CStaticDecalObject"]
        self.assertEqual(len(decals), 6)
        self.assertEqual(counts["CStaticDecalObject"], 6)
        for m in decals:
            self.assertEqual(struct.unpack("<i", m.get(H("visible")))[0], 1)
            tex = m.get(H("diffuse_texture")).split(b"\0")[0].decode()
            self.assertIn(op.compiled_texture(tex), names)

    def test_shell_lamps_bring_their_visible_lanterns(self):
        # O3i: the wall lanterns' intact model ('whole', visible) is wired to the light piece by events only; every lamp light
        # must have a visible rigid model within 1.5 m (house C's door lanterns were missing)
        item = {k: v for k, v in HOUSE_C.items() if k != "contents"}
        fb = lc.full_blo(self.st, item, self.M, "x", lc.Location(self.st, item["source"]), lamps_only=True)
        vis = lambda n: n.get(op.FILENAME) and (n.get(H("visible")) is None or struct.unpack("<i", n.get(H("visible")))[0] == 1)
        pos = lambda n: np.frombuffer(n.get(lc.WORLD), "<f4").reshape(4, 4)
        shown = [pos(n)[3, :3] for n in fb["nodes"] if n.get(lc.CLASS) == b"CRigidObject" and vis(n)]
        lights = [(pos(c).astype(float) @ pos(n).astype(float))[3, :3] for n in fb["nodes"] if n.get(lc.CLASS) == b"CRigidObject"
                  for c in n.children if c.get(lc.CLASS) == b"CDynamicLightObject"]
        self.assertTrue(lights)
        for p in lights:
            self.assertLess(min(np.linalg.norm(q - p) for q in shown), 1.5)

    def test_shell_lights_all_have_their_lamps(self):
        # O3g: every light in a shell is either a standalone vanilla light (kind A) or a child of a copied lamp object, and
        # every copied lamp prefab passed the support check (stands on the cloned wall / the ground / the terrain)
        item = {k: v for k, v in HOUSE_C.items() if k != "contents"}
        fb = lc.full_blo(self.st, item, self.M, "x", lc.Location(self.st, item["source"]), lamps_only=True)
        lamps = [n for n in fb["nodes"] if any(c.get(lc.CLASS) == b"CDynamicLightObject" for c in n.children)]
        self.assertGreater(len(lamps), 0)
        self.assertTrue(all(n.get(lc.CLASS) != b"CDynamicLightObject" for n in fb["nodes"]))     # no loose top-level light
        for n in lamps:
            self.assertEqual(n.get(lc.CLASS), b"CRigidObject")
            self.assertIsNotNone(n.get(op.FILENAME))                                                # the fixture's model


if __name__ == "__main__":
    unittest.main()
