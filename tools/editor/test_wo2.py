"""w-objects-2 (2026-10-22): tb_race crash hunt. 302 `jc2_barrel_a` with "with": "prefab" took the mission-logic template
(df_r1_radar_01_logic.blo, first by size) and the whole editor project went into ONE location. Pinned here: template_tier
ranks plain world-location .blo files before mission / frenzy / combat ones, best_template picks the single-barrel prefab
(12 nodes: barrel, 5 debris pieces, 3 damage controllers, 2 timers, 1 entity, tokens closed inside the group) from a plain
.blo, and a lamp's template does not change for the worse. From workspace/:  python -m unittest tools.editor.test_wo2
Needs build/assets.db."""
import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools"))
import objects_place as op  # noqa: E402
import rtpc  # noqa: E402

BARREL = "models/jc_environments/props/barrel/jc2_barrel_a.lod"


class TestTiers(unittest.TestCase):
    def test_tier(self):
        t = op.template_tier
        self.assertEqual(t("locations/world_locations/05x59/05x59_props.blo"), 0)
        self.assertEqual(t("locations/world_locations/45x23/45x23.blo"), 0)
        self.assertEqual(t("locations/region_03/towns/town_06/town_06_ai_oppressed.blo"), 1)
        self.assertEqual(t("dlc/sky_fortress/locations/sky_fortress/sky_fortress_drone_factory.blo"), 2)
        for mission in ("locations/rom/region_01/destruction_frenzies/df_r1_radar_01_logic.blo",
                        "locations/region_02/missions/mm220/mm220_main.blo",
                        "locations/region_03/military/pit_mine_01/cava_grande_combat.blo",
                        "locations/rom/scrapyard_scramble/scrapyard_scramble6_pickups.blo"):
            self.assertEqual(t(mission), 3, mission)


@unittest.skipUnless(os.path.exists(op.DB), "needs build/assets.db")
class TestBarrel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.st = op.Store(op.DB)

    def test_first_template_is_plain(self):
        ts = op.find_templates(self.st, BARREL, plain=True)
        self.assertLess(op.template_tier(ts[0][1]), 3, ts[0][1])
        tiers = [op.template_tier(t[1]) for t in ts]
        self.assertEqual(tiers, sorted(tiers), "plain templates first")

    def test_prefab_is_one_closed_barrel(self):
        _, blo, tpl = op.best_template(self.st, BARREL, "prefab")
        self.assertEqual(op.template_tier(blo), 0, blo)
        g = op.prefab_nodes(tpl)
        self.assertEqual(len(g), 12, "one barrel: 12 nodes, not a pile of three")
        classes = sorted(x.get(op.CLASS).decode() for x, _ in g)
        self.assertEqual(classes.count("CRigidObject"), 6)
        self.assertEqual(classes.count("CDamageController"), 3)
        # tokens (events) used by the group are not shared with any node outside it
        root = op.ROOTS[id(tpl)]
        inside = {id(x) for x, _ in g} | {id(tpl)}
        toks = set()
        for x, _ in g:
            toks |= op.node_ids(x)[2]
        outside = [c for c in root.children if id(c) not in inside and op.node_ids(c)[2] & toks]
        self.assertEqual(outside, [], "the group's events stay inside it")

    def test_prefab_shares_one_entity(self):
        """Vanilla: a barrel's 12 nodes share ONE entity id = the node id of its CEntityObject. relink(entity_node) keeps that."""
        _, _, tpl = op.best_template(self.st, BARREL, "prefab")
        nodes = [op.copy_node(tpl)] + [op.copy_node(n) for n, _ in op.prefab_nodes(tpl)]
        op.relink(nodes, "t", share_entities=True, entity_node=True)
        ents = {n.get(op.ENTITY_ID) for n in nodes}
        self.assertEqual(len(ents), 1)
        eo = [n for n in nodes if n.get(op.CLASS) == b"CEntityObject"]
        self.assertEqual(len(eo), 1)
        self.assertEqual(eo[0].get(op.NODE_ID), ents.pop())
        nodes = [op.copy_node(tpl)] + [op.copy_node(n) for n, _ in op.prefab_nodes(tpl)]
        op.relink(nodes, "t")                            # v1 (group): one entity per part
        self.assertGreater(len({n.get(op.ENTITY_ID) for n in nodes}), 1)

    def test_barrel_debris_use_pool_0_and_part_despawn_pool(self):
        """CDespawnPool: ring buffers of 128 / 32 / 16 bodies. A barrel has 6 debris bodies in pool 0 (21 barrels = 126 fit, 302 do not);
        `part_despawn_pool` puts the prefab's other rigid parts in another pool (-1 = none) and leaves the barrel itself alone."""
        import struct
        _, _, tpl = op.best_template(self.st, BARREL, "prefab")
        nodes = [op.copy_node(tpl)] + [op.copy_node(n) for n, _ in op.prefab_nodes(tpl)]
        pool = lambda n: struct.unpack("<i", next(c for c in n.children if c.get(op.CLASS) == b"SPhysicsParams").get(
            next(h for h, _, _ in next(c for c in n.children if c.get(op.CLASS) == b"SPhysicsParams").props if rtpc.names().get(h) == "despawn_pool")))[0]
        rigid = [n for n in nodes if n.get(op.CLASS) == b"CRigidObject"]
        self.assertEqual(sorted(pool(n) for n in rigid), [-1, 0, 0, 0, 0, 0, 0])
        op.apply_prop_settings(nodes[0], nodes, {"part_despawn_pool": -1})
        self.assertEqual({pool(n) for n in rigid}, {-1})
        nodes = [op.copy_node(tpl)] + [op.copy_node(n) for n, _ in op.prefab_nodes(tpl)]
        op.apply_prop_settings(nodes[0], nodes, {"part_despawn_pool": 2})
        self.assertEqual(pool(nodes[0]), -1)
        self.assertEqual(sorted(pool(n) for n in nodes if n.get(op.CLASS) == b"CRigidObject"), [-1, 2, 2, 2, 2, 2, 2])

    def test_part_drop_and_part_physics(self):
        """g-barrels: part_drop leaves classes of the prefab out (the prop itself stays), part_collision_enabled / part_type change
        the other rigid parts only."""
        _, _, tpl = op.best_template(self.st, BARREL, "prefab")
        gset = op.prefab_nodes(tpl)
        cls = lambda g: sorted(n.get(op.CLASS).decode() for n, _ in g)
        self.assertEqual(op.drop_parts(gset, None), gset)
        self.assertEqual(cls(op.drop_parts(gset, "debris")).count("CRigidObject"), 0)
        self.assertEqual(cls(op.drop_parts(gset, "debris,timers")).count("CTimeTrigger"), 0)
        self.assertEqual(cls(op.drop_parts(gset, "debris,timers")).count("CDamageController"), 3)
        self.assertEqual(cls(op.drop_parts(gset, "controllers,CEntityObject")),
                         sorted(c for c in cls(gset) if c not in ("CDamageController", "CEntityObject")))
        nodes = [op.copy_node(tpl)] + [op.copy_node(n) for n, _ in gset]
        op.apply_prop_settings(nodes[0], nodes, {"part_collision_enabled": 0, "part_type": "fixed"})
        val = lambda n, k: struct.unpack("<i", n.get(op.H(k)))[0]
        self.assertEqual(val(nodes[0], "collision_enabled"), 1)
        self.assertEqual(val(nodes[0], "type"), 3)
        parts = [n for n in nodes[1:] if n.get(op.CLASS) == b"CRigidObject"]
        self.assertEqual(len(parts), 6)
        self.assertEqual({(val(n, "collision_enabled"), val(n, "type")) for n in parts}, {(0, 1)})
        with self.assertRaises(SystemExit):
            op.apply_prop_settings(nodes[0], nodes, {"part_type": "flying"})

    def test_id_salt_and_master_off_and_name_drop(self):
        """g-barrels round 2: salt gives each copy new third id parts (references stay closed), part_master_off zeroes the
        controllers' master, part_drop takes name:<node name>."""
        _, _, tpl = op.best_template(self.st, BARREL, "prefab")
        gset = op.prefab_nodes(tpl)
        self.assertEqual(len(op.drop_parts(gset, "name:damage_impact")), len(gset) - 1)

        def made(tag, salt):
            nodes = [op.copy_node(tpl)] + [op.copy_node(n) for n, _ in gset]
            op.relink(nodes, tag, share_entities=True, entity_node=True, salt=salt)
            return nodes
        a, b, plain = made("x", True), made("y", True), made("x", False)
        third = lambda ns: {n.get(op.NODE_ID)[4:6] for n in ns}
        self.assertTrue(third(a).isdisjoint(third(b)) or len(third(a) & third(b)) < 3, "salted copies differ")
        orig = {n.get(op.NODE_ID)[4:6] for n in [tpl] + [n for n, _ in gset]}
        self.assertEqual(third(plain), orig, "no salt: the template's third parts")
        self.assertNotEqual(third(a), orig)
        ids = {n.get(op.NODE_ID) for n in a}
        self.assertEqual(len(ids), len(a), "node ids unique")
        for n in a:                                        # references stay closed
            if n.get(op.CLASS) == b"CDamageController":
                mo = n.get(op.H("master_object"))
                self.assertTrue(mo == bytes(8) or mo in ids)
            for c in n.children:
                if c.get(op.CLASS) == b"SDCRef":
                    self.assertIn(c.get(0x6BBED8FD), ids)
        self.assertEqual({n.get(op.ENTITY_ID) for n in a}, {next(n for n in a if n.get(op.CLASS) == b"CEntityObject").get(op.NODE_ID)})
        op.apply_prop_settings(a[0], a, {"part_master_off": 1})
        for n in a:
            if n.get(op.CLASS) == b"CDamageController":
                self.assertEqual(n.get(op.H("master_object")), bytes(8))

    def test_tune_files_ship_with_a_prefab(self):
        """g-barrels root cause: the barrel's CForcePulse names barrel_explosion.ftune (resource cache = the location's bundle);
        without the .ftunec in the bundle its tuning handle stayed null and the first explosion crashed the game
        (CForcePulse::Explode, null read). The rigid objects' rigid_object_effect_settings_*.etunec (bundle-only) too."""
        _, _, tpl = op.best_template(self.st, BARREL, "prefab")
        nodes = [tpl] + [n for n, _ in op.prefab_nodes(tpl)]
        got = {p: len(d) for p, d in op.tune_files(self.st, nodes)}
        self.assertIn("editor/entities/jc_explosions/structures/barrel_explosion.ftunec", got)
        self.assertIn("editor/entities/jc_environments/shared/rigid_object_effect_settings_default.etunec", got)
        self.assertTrue(all(n > 0 for n in got.values()))

    def test_bench_force_pulse_tune(self):
        """The island's park bench has a CForcePulse (gen_explosion_0.5m_nodamage.ftune): a prop without "with" ships that file only."""
        lod = "models/jc_environments/structures/rural/elements/parkprops/rural_parkprops_bench_01.lod"
        tpl = op.best_template(self.st, lod, "")[2]
        got = [p for p, _ in op.tune_files(self.st, [tpl], (b"CForcePulse",))]
        self.assertEqual(got, ["editor/entities/jc_explosions/gen_explosion_0.5m_nodamage.ftunec"])
        self.assertGreater(len(op.tune_files(self.st, [tpl])), len(got), "the rigid objects' etunec only come with a prefab")

    def test_without_with_keeps_v1_choice(self):
        """The frozen island's hand-written props (no "with") must keep their template: best_template = v1 find_templates."""
        for lod in (BARREL, "models/jc_environments/props/ammo_caches/cache_02/ammo_caches_cache_02_crate.lod"):
            ts = op.find_templates(self.st, lod)
            if ts:
                self.assertEqual(op.best_template(self.st, lod, "")[1], ts[0][1])


if __name__ == "__main__":
    unittest.main()
