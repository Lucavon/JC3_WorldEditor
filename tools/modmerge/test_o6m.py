"""Offline tests of O6b: the merger and the distant-light list (global/all_lightobjects.light_infoc).

Run from workspace/:  python -m unittest tools.modmerge.test_o6m -v          (stand-in roots under build/o6/test_root/)
Needs build/assets.db (the vanilla list and `51x49_house`). Adapter cases use the first 300 entries of the vanilla list as
"vanilla"; the base-edit cases run against the real one (58,619 entries) and the real house location.
"""
import os
import shutil
import struct
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from modmerge import ad_adf, adapters, base_edit  # noqa: E402
from modmerge import test_m5 as t5  # noqa: E402
from modmerge.test_m2 import adf_edit, adf_vals, merge, out_bytes, van  # noqa: E402
from avadf.values import Struct  # noqa: E402
import rtpc  # noqa: E402

LIST = "global/all_lightobjects.light_infoc"
BASE = os.path.join(t5.WS, "build", "o6", "test_root")


def small(n=300):
    """The vanilla list cut to its first n entries (a re-encoded ADF with the same types)."""
    v = van(LIST)

    def cut(vals):
        vals[0]["Lights"] = vals[0]["Lights"].__class__(vals[0]["Lights"].type, list(list.__iter__(vals[0]["Lights"]))[:n],
                                                        None, vals[0]["Lights"].own_storage)
    return adf_edit(v, cut)


def entry(proto, key, x=0.0, y=10.0, z=0.0, rgb=(10, 20, 30), radius=8):
    e = Struct(proto.type, dict(proto), proto.raw)
    e.update(Position=[x, y, z], Diffuse=bytes(rgb), Radius=radius, HasDistantLod=1, ObjectID=key, Ordinal=0,
             CellIndex=int((z + 16384) // 4096) * 8 + int((x + 16384) // 4096))
    return e


def lights_of(data):
    return list(list.__iter__(adf_vals(data)[0]["Lights"]))


class AdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v = small()
        cls.proto = lights_of(cls.v)[0]
        cls.nv = len(lights_of(cls.v))

    def add(self, *entries, drop=()):
        def fn(vals):
            L = vals[0]["Lights"]
            for e in entries:
                L.append(e)
            for i in sorted(drop, reverse=True):
                L.pop(i)
        return adf_edit(self.v, fn)

    def test_claimed_and_keyed_by_objectid(self):
        ad = adapters.find(LIST)
        self.assertIsNotNone(ad)
        self.assertEqual(ad.name, "adf")
        self.assertEqual(ad_adf.KEY_TABLE["LightInfo"], "ObjectID")

    def test_two_mods_adding_lights_merge(self):
        ka, kb = 0x1111_0000_0000_0000, 0x2222_0000_0000_0000
        a = self.add(entry(self.proto, ka, 100, 5, 100), entry(self.proto, ka + 0x10000, 101, 5, 100))
        b = self.add(entry(self.proto, kb, -200, 5, 300))
        r = merge(LIST, self.v, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        got = lights_of(out_bytes(r, [("a", a), ("b", b)]))
        self.assertEqual(len(got), self.nv + 3)
        self.assertEqual([e["ObjectID"] for e in got[self.nv:]], [ka, ka + 0x10000, kb])       # vanilla order, then the mods' in mod order
        self.assertEqual(len({e["ObjectID"] for e in got}), self.nv + 3)

    def test_same_light_added_twice_is_one_entry(self):
        k = 0x3333_0000_0000_0000
        a, b = self.add(entry(self.proto, k, 1, 2, 3)), self.add(entry(self.proto, k, 1, 2, 3))
        r = merge(LIST, self.v, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        self.assertEqual(len(lights_of(out_bytes(r, [("a", a), ("b", b)]))), self.nv + 1)

    def test_same_key_different_light_is_one_entry_the_later_mod_wins(self):
        """An id collision between two mods' lights (48 bits: a freak): one entry, as for every keyed array the later mod's
        fields win (the adapter merges added elements against the first mod's)."""
        k = 0x4444_0000_0000_0000
        a, b = self.add(entry(self.proto, k, 1, 2, 3, rgb=(1, 2, 3))), self.add(entry(self.proto, k, 1, 2, 3, rgb=(9, 9, 9)))
        r = merge(LIST, self.v, [("a", a), ("b", b)])
        got = [e for e in lights_of(out_bytes(r, [("a", a), ("b", b)])) if e["ObjectID"] == k]
        self.assertEqual(len(got), 1)
        self.assertEqual(bytes(got[0]["Diffuse"]), bytes((9, 9, 9)))

    def test_a_mod_moving_one_dot_and_another_recolouring_another_both_apply(self):
        def move(vals):
            vals[0]["Lights"][3]["Position"] = [1.0, 2.0, 3.0]

        def colour(vals):
            vals[0]["Lights"][4]["Diffuse"] = bytes((1, 1, 1))
        a, b = adf_edit(self.v, move), adf_edit(self.v, colour)
        r = merge(LIST, self.v, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        got = lights_of(out_bytes(r, [("a", a), ("b", b)]))
        self.assertEqual(list(got[3]["Position"]), [1.0, 2.0, 3.0])
        self.assertEqual(bytes(got[4]["Diffuse"]), bytes((1, 1, 1)))

    def test_deleted_dot_is_dropped_and_vanilla_equal_mod_does_not_stop_it(self):
        a = self.add(drop=(7,))
        r = merge(LIST, self.v, [("a", a), ("b", self.v)])
        self.assertEqual(r.conflicts, [])
        got = lights_of(out_bytes(r, [("a", a), ("b", self.v)]))
        self.assertEqual(len(got), self.nv - 1)


def key_of(node):
    return base_edit.light_key(*struct.unpack("<II", node.get(base_edit.OID)))


class BaseEditLights(t5.Root):
    """A base edit that moves / deletes a vanilla light (or the prefab holding it) takes the dot with it."""

    LOC = t5.HOUSE
    ENTRY = t5.HOUSE + ".blo"

    def setUp(self):
        super().setUp()
        self.root = os.path.join(BASE, self.id().split(".")[-1])
        if os.path.exists(self.root):
            shutil.rmtree(self.root)
        os.makedirs(os.path.join(self.root, "dropzone"))
        from modmerge import core
        self.lay = core.Layout(self.root)
        self.sm = self.lay.mods
        self.listed = {int(e["ObjectID"]): e for e in lights_of(van(LIST))}
        c = base_edit.Container(self.LOC + ".nl", self.v.read(self.LOC + ".nl"))
        self.raw, self.tree, self.idx = c.tree(self.ENTRY)
        # (light oid, top-level ancestor oid) of the listed lights, the ancestor being a node of the location root
        self.lamps = []
        for oid, (node, parent) in self.idx.items():
            if node.get(base_edit.CLASS) == b"CDynamicLightObject" and key_of(node) in self.listed:
                top, tn = oid, node
                while True:
                    p = self.idx[top][1]
                    if p is self.tree or p is None:
                        break
                    top = base_edit.oid_of(p)
                self.lamps.append((oid, top))
        self.assertGreaterEqual(len(self.lamps), 5)

    def merged_list(self):
        return {int(e["ObjectID"]): e for e in lights_of(self.staged(LIST))}

    def world_positions(self, loc_bytes):
        """{list key: composed world position} of the listed lights of the edited house bundle."""
        c = base_edit.Container(self.LOC + ".nl", loc_bytes)
        _, root, idx = c.tree(self.ENTRY)
        out = {}
        for oid, (node, parent) in idx.items():
            if node.get(base_edit.CLASS) == b"CDynamicLightObject" and key_of(node) in self.listed:
                out[key_of(node)] = dict(base_edit.lights_under(node, base_edit.chain_world(idx, parent)))[key_of(node)]
        return out

    def test_move_the_prefab_moves_its_dots(self):
        light, top = self.lamps[0]
        group = [(o, t) for o, t in self.lamps if t == top]
        self.edits("e", [{"target": self.LOC + ":%012x" % top, "op": "move", "offset": [0, 0, 5]}])
        self.profile("p", ["e"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        ent = self.entry(r, LIST)
        self.assertEqual((ent["case"], ent["edited_by"]), ("edit", ["e"]))
        self.assertTrue(any("moved with their lights" in n for n in ent["notes"]), ent["notes"])
        got = self.merged_list()
        now = self.world_positions(self.staged(self.LOC + ".nl"))
        self.assertEqual(len(got), len(self.listed))                      # nothing added or removed
        moved = 0
        for k, e in got.items():
            if k in now:
                np.testing.assert_allclose(list(e["Position"]), now[k], atol=0.02)
            else:
                self.assertEqual(list(e["Position"]), list(self.listed[k]["Position"]))
        for k, e in got.items():
            if list(e["Position"]) != list(self.listed[k]["Position"]):
                moved += 1
                self.assertEqual(int(e["CellIndex"]), int((e["Position"][2] + 16384) // 4096) * 8 + int((e["Position"][0] + 16384) // 4096))
        self.assertGreaterEqual(moved, len(group))
        self.assertLess(moved, len(self.lamps) + 1)

    def test_move_a_single_nested_light(self):
        light, top = self.lamps[1]
        self.edits("e", [{"target": self.LOC + ":%012x" % light, "op": "move", "offset": [0, 3, 0]}])
        self.profile("p", ["e"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        got = self.merged_list()
        k = key_of(self.idx[light][0])
        self.assertAlmostEqual(got[k]["Position"][1] - self.listed[k]["Position"][1], 3.0, places=2)
        changed = [q for q in got if list(got[q]["Position"]) != list(self.listed[q]["Position"])]
        self.assertEqual(changed, [k])

    def test_delete_the_prefab_drops_its_dots(self):
        light, top = self.lamps[0]
        group = [o for o, t in self.lamps if t == top]
        self.edits("e", [{"target": self.LOC + ":%012x" % top, "op": "delete"}])
        self.profile("p", ["e"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        got = self.merged_list()
        gone = set(self.listed) - set(got)
        self.assertEqual(gone, {key_of(self.idx[o][0]) for o in group})
        self.assertTrue(all(got[k]["Position"] == self.listed[k]["Position"] for k in got))
        self.assertTrue(any("removed" in n for n in self.entry(r, LIST)["notes"]))

    def test_edits_that_do_not_move_a_light_leave_the_list_alone(self):
        light, top = self.lamps[0]
        self.edits("e", [{"target": self.LOC + ":%012x" % light, "op": "set", "props": {"name": "renamed_light"}}])
        self.profile("p", ["e"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        self.assertFalse(any(e["path"] == LIST for e in r["paths"]))
        self.assertFalse(os.path.exists(os.path.join(self.lay.staging("p"), *LIST.split("/"))))

    def test_a_mods_own_list_is_the_base_of_the_edit(self):
        """A mod ships the list with one extra dot; the edit moves a vanilla lamp: both survive."""
        light, top = self.lamps[0]
        k = 0x5555_0000_0000_0000

        def fn(vals):
            L = vals[0]["Lights"]
            L.append(entry(L[0], k, 10, 10, 10))
        modlist = adf_edit(van(LIST), fn)
        self.mod("lights", {LIST: modlist})
        self.edits("e", [{"target": self.LOC + ":%012x" % top, "op": "move", "offset": [0, 0, 5]}])
        self.profile("p", ["lights", "e"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        got = self.merged_list()
        self.assertIn(k, got)
        self.assertEqual(len(got), len(self.listed) + 1)
        self.assertTrue(any(list(got[q]["Position"]) != list(self.listed[q]["Position"]) for q in self.listed))
        ent = self.entry(r, LIST)
        self.assertEqual((ent["case"], ent["how"]), ("edit", "base_edit"))


if __name__ == "__main__":
    unittest.main()
