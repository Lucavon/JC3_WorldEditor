"""Offline tests of the M2 adapters (RTPC, property file, ADF, map blocks) on real vanilla files read from build/assets.db.

Run from workspace/:  python -m unittest tools.modmerge.test_m2 -v          (stand-in roots under build/m2/test_root/)
Needs build/assets.db (read-only; the game archives it points at); the island tests also need build/hm_island_dir/out.
Mods are synthetic: vanilla file + a few edits, written with our own codecs.
"""
import hashlib
import os
import struct
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from modmerge import adapters, ad_adf, ad_maps, ad_tree, core  # noqa: E402,F401
from modmerge.vanilla import Vanilla  # noqa: E402
from modmerge import test_modmerge as tm  # noqa: E402
from modmerge.test_modmerge import Root, put, tree  # noqa: E402
import avadf  # noqa: E402
from avadf import decode_instance, encode_instances  # noqa: E402
from avadf.values import Array, Str, Struct  # noqa: E402
import propfile  # noqa: E402
import rtpc  # noqa: E402

WS = tm.WS
DB = tm.DB
OUT = os.path.join(WS, "build", "hm_island_dir", "out")
_VAN = []


def van(path):
    if not _VAN:
        if not os.path.exists(DB):
            raise unittest.SkipTest("build/assets.db missing")
        _VAN.append(Vanilla(DB))
    d = _VAN[0].read(path)
    if d is None:
        raise unittest.SkipTest("no vanilla " + path)
    return d


def merge(path, vanilla, mods, picks=None):
    ad = adapters.find(path)
    assert ad is not None, path
    return ad.merge(path, vanilla, mods, picks or {})


def out_bytes(r, mods):
    return r.data if r.data is not None else dict(mods)[r.source]


def conf_units(r):
    return {c.unit: c for c in r.conflicts}


# ---------------------------------------------------------------- RTPC

def rt_edit(d, fn):
    r = rtpc.parse(d)
    fn(r)
    return rtpc.build(r)


def float_bytes(x):
    return struct.pack("<f", x)


def first_float(node):
    for h, t, v in node.props:
        if t == 2:
            return h
    raise LookupError


class TestRtpc(unittest.TestCase):
    P = "global/rails.blo"

    def setUp(self):
        self.v = van(self.P)
        self.root = rtpc.parse(self.v)
        self.c = self.root.children
        self.fl = [i for i, c in enumerate(self.c) if any(t == 2 for _, t, _ in c.props)]
        self.i1, self.i2, self.i3 = self.fl[:3]

    def edit(self, idx, val, add=None):
        def f(r):
            n = r.children[idx]
            n.set(first_float(n), float_bytes(val))
            if add is not None:
                r.children.append(add)
                r.children.sort(key=lambda c: c.name)
        return rt_edit(self.v, f)

    def test_disjoint_and_sorted_add(self):
        new = rtpc.Node(0x00000005, [(0x11, 1, struct.pack("<i", 7))])
        a = self.edit(self.i1, 1.5)
        b = self.edit(self.i2, 2.5, add=new)
        r = merge(self.P, self.v, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        self.assertIsNone(r.source)
        m = rtpc.parse(r.data)
        n1, n2 = m.children[self.i1 + 1], m.children[self.i2 + 1]       # the new child sorts first
        self.assertEqual(m.children[0].name, 5)
        self.assertEqual(n1.get(first_float(n1)), float_bytes(1.5))
        self.assertEqual(n2.get(first_float(n2)), float_bytes(2.5))
        self.assertEqual([c.name for c in m.children], sorted(c.name for c in m.children))
        self.assertEqual(len(m.children), len(self.c) + 1)
        # the rest is vanilla
        self.assertEqual(rtpc.build(m)[:8], self.v[:8])

    def test_conflict_order_and_picks(self):
        a, b = self.edit(self.i1, 1.5), self.edit(self.i1, 2.5)
        h = first_float(self.c[self.i1])
        r = merge(self.P, self.v, [("a", a), ("b", b)])
        self.assertEqual(len(r.conflicts), 1)
        c = r.conflicts[0]
        self.assertEqual((c.winner, c.how), ("b", "order"))
        self.assertIn("%08x" % h, c.unit)
        self.assertIn("(vanilla)", c.values)
        self.assertEqual(r.source, "b")             # equals b's tree -> b verbatim
        r = merge(self.P, self.v, [("a", a), ("b", b)], {"*": "a"})
        self.assertEqual((r.conflicts[0].winner, r.conflicts[0].how, r.source), ("a", "pick", "a"))
        r = merge(self.P, self.v, [("a", a), ("b", b)], {c.unit: "a"})
        self.assertEqual(r.source, "a")
        # a pick for a mod that kept vanilla's value: vanilla wins
        r = merge(self.P, self.v, [("a", a), ("b", b), ("c", self.v)], {c.unit: "c"})
        self.assertEqual(rtpc.build(rtpc.parse(r.data if r.data else dict([("c", self.v)])[r.source])), self.v)

    def test_identical_change_no_conflict_and_one_mod_verbatim(self):
        a = self.edit(self.i1, 1.5)
        r = merge(self.P, self.v, [("a", a), ("b", a)])
        self.assertEqual((r.conflicts, r.source), ([], "b"))
        r = merge(self.P, self.v, [("a", a), ("b", self.v)])
        self.assertEqual((r.conflicts, r.source), ([], "a"))
        self.assertEqual(out_bytes(r, [("a", a)]), a)

    def test_vanilla_with_itself(self):
        r = merge(self.P, self.v, [("a", self.v), ("b", self.v)])
        self.assertEqual(out_bytes(r, [("a", self.v), ("b", self.v)]), self.v)

    def test_delete_vs_edit(self):
        a = rt_edit(self.v, lambda r: r.children.pop(self.i3))
        b = self.edit(self.i3, 9.0)
        r = merge(self.P, self.v, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts[0].values.get("a"), "(deleted)")
        self.assertEqual(r.conflicts[0].winner, "b")
        self.assertEqual(len(rtpc.parse(out_bytes(r, [("b", b)])).children), len(self.c))
        r = merge(self.P, self.v, [("a", a), ("b", b)], {"*": "a"})
        self.assertEqual(len(rtpc.parse(out_bytes(r, [("a", a)])).children), len(self.c) - 1)
        # a delete alone is clean
        r = merge(self.P, self.v, [("a", a), ("b", self.v)])
        self.assertEqual((r.conflicts, r.source), ([], "a"))

    def test_object_id_key_and_nested_edit(self):
        """Children carrying _object_id are keyed by it: a renamed (re-hashed) duplicate name does not confuse the merge."""
        v = rt_edit(self.v, lambda r: [r.children[i].props.append((ad_tree.OID, 13, struct.pack("<II", 100 + i, 7))) for i in (0, 1)])
        a = rt_edit(v, lambda r: r.children[0].children.append(rtpc.Node(0x77, [(1, 1, struct.pack("<i", 1))])))
        b = rt_edit(v, lambda r: setattr(r.children[1], "name", 0xABCDEF))
        r = merge(self.P, v, [("a", a), ("b", b)])
        m = rtpc.parse(out_bytes(r, [("a", a), ("b", b)]))
        self.assertEqual(m.children[1].name, 0xABCDEF)
        self.assertEqual(sorted(c.name for c in m.children[0].children),
                         sorted([0x77] + [c.name for c in rtpc.parse(v).children[0].children]))

    def test_garbage_falls_back(self):
        with self.assertRaises(adapters.CannotMerge):
            merge(self.P, self.v, [("a", b"RTPC" + b"\x01\0\0\0" + b"\xff" * 40), ("b", self.v)])
        with self.assertRaises(adapters.CannotMerge):
            merge(self.P, self.v, [("a", b"junk"), ("b", self.v)])

    def test_node_bomb_rejected(self):
        # a node whose children point back at itself: 44 bytes that expand to an endless tree
        bomb = b"RTPC" + struct.pack("<I", 1) + struct.pack("<IIHH", 1, 20, 0, 2) + struct.pack("<IIHH", 2, 20, 0, 2) * 2
        with self.assertRaises(adapters.CannotMerge):
            merge(self.P, self.v, [("a", bomb), ("b", self.v)])

    def test_landmarks_gen(self):
        p = "global/landmarks_gen.blo"
        v = van(p)
        r0 = rtpc.parse(v)
        n = len(r0.children)
        a = rt_edit(v, lambda r: r.children.append(rtpc.Node(0x00000001, [(0x22, 2, float_bytes(1.0))])) or r.children.sort(key=lambda c: c.name))
        b = rt_edit(v, lambda r: r.children.append(rtpc.Node(0xFFFFFF00, [(0x22, 2, float_bytes(2.0))])) or r.children.sort(key=lambda c: c.name))
        r = merge(p, v, [("a", a), ("b", b)])
        m = rtpc.parse(r.data)
        self.assertEqual((len(m.children), r.conflicts), (n + 2, []))


# ---------------------------------------------------------------- property file

def find_value(node, want=2):
    for k, (t, v) in node["values"].items():
        if t == want:
            return node, k
    for c in node["children"].values():
        r = find_value(c, want)
        if r:
            return r
    return None


class TestPropfile(unittest.TestCase):
    P = "locations/world.bin"

    @classmethod
    def setUpClass(cls):
        cls.v = van(cls.P)
        cls.tree = propfile.Reader(cls.v).node()
        assert propfile.write_node(cls.tree) == cls.v

    def mod(self, ci, val, add=None):
        t = propfile.Reader(self.v).node()
        keys = [k for k, c in t["children"].items() if find_value(c)]
        node, k = find_value(t["children"][keys[ci]])
        node["values"][k] = (2, val)
        if add:
            t["children"][add] = {"values": {"0000ABCD": (1, 5)}, "children": {}}
        return propfile.write_node(t), (keys[ci], k)

    def test_disjoint_conflict_verbatim(self):
        a, ka = self.mod(0, 1.25)
        b, kb = self.mod(1, 2.5, add="0BADF00D")
        r = merge(self.P, self.v, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        m = propfile.Reader(r.data).node()
        keys = list(m["children"])
        self.assertIn("0BADF00D", m["children"])
        na, _ = find_value(m["children"][ka[0]])
        self.assertEqual(na["values"][ka[1]], (2, 1.25))
        nb, _ = find_value(m["children"][kb[0]])
        self.assertEqual(nb["values"][kb[1]], (2, 2.5))
        a2, _ = self.mod(0, 7.0)
        r = merge(self.P, self.v, [("a", a), ("b", a2)])
        self.assertEqual(len(r.conflicts), 1)
        self.assertEqual((r.conflicts[0].winner, r.source), ("b", "b"))
        r = merge(self.P, self.v, [("a", a), ("b", a2)], {"*": "a"})
        self.assertEqual(r.source, "a")
        r = merge(self.P, self.v, [("a", a), ("b", self.v)])
        self.assertEqual((r.source, r.conflicts), ("a", []))
        r = merge(self.P, self.v, [("a", self.v), ("b", self.v)])
        self.assertEqual(out_bytes(r, [("a", self.v), ("b", self.v)]), self.v)

    def test_trailing_garbage_rejected(self):
        with self.assertRaises(adapters.CannotMerge):
            merge(self.P, self.v, [("a", self.v + b"\0\0"), ("b", self.v)])


# ---------------------------------------------------------------- ADF

def adf_edit(d, fn):
    adf = avadf.load(d)
    lib = adf.type_library()
    vals = [decode_instance(adf, i, lib) for i in adf.instances]
    fn(vals)
    encode_instances(adf, vals, lib)
    return adf.to_bytes()


def adf_vals(d):
    return ad_adf.decode_adf(d)[2]


def clone(s, **kw):
    n = Struct(s.type, dict(s), s.raw)
    n.update(kw)
    return n


class TestAdf(unittest.TestCase):
    P = "global/revolution.revolutionc"

    @classmethod
    def setUpClass(cls):
        cls.v = van(cls.P)

    def test_fields_arrays_and_conflicts(self):
        def a_fn(vals):
            rv = vals[0]
            rv["Settlements"][2]["Name"] = Str("A renamed")
            rv["Settlements"].append(clone(rv["Settlements"][0], ID=0x1111000000000000, Name=Str("A town")))
            rv["Regions"][0]["Threshold"] = 12345

        def b_fn(vals):
            rv = vals[0]
            rv["Settlements"][5]["Invisible"] = 1
            rv["Settlements"].append(clone(rv["Settlements"][0], ID=0x2222000000000000, Name=Str("B town")))
            rv["Chaos"].pop(10)
            rv["Regions"][0]["Index"] = 1                # different field of the same record as a's Threshold
        a, b = adf_edit(self.v, a_fn), adf_edit(self.v, b_fn)
        r = merge(self.P, self.v, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        got = adf_vals(r.data)[0]
        van_ = adf_vals(self.v)[0]
        self.assertEqual(len(got["Settlements"]), len(van_["Settlements"]) + 2)
        self.assertEqual(str(got["Settlements"][2]["Name"]), "A renamed")
        self.assertEqual(got["Settlements"][5]["Invisible"], 1)
        names = [str(s["Name"]) for s in got["Settlements"][-2:]]
        self.assertEqual(names, ["A town", "B town"])
        self.assertEqual(len(got["Chaos"]), len(van_["Chaos"]) - 1)
        self.assertEqual((got["Regions"][0]["Threshold"], got["Regions"][0]["Index"]), (12345, 1))
        # same field of the same record differently -> conflict with unit + values; order and pick
        c = adf_edit(self.v, lambda vals: vals[0]["Settlements"][2].__setitem__("Name", Str("C renamed")))
        r = merge(self.P, self.v, [("a", a), ("c", c)])
        self.assertEqual(len(r.conflicts), 1)
        cf = r.conflicts[0]
        self.assertIn("Settlements/[", cf.unit)
        self.assertTrue(cf.unit.endswith("/Name"))
        self.assertEqual((cf.winner, cf.how), ("c", "order"))
        self.assertEqual(set(cf.values), {"(vanilla)", "a", "c"})
        self.assertEqual(str(adf_vals(r.data)[0]["Settlements"][2]["Name"]), "C renamed")
        r = merge(self.P, self.v, [("a", a), ("c", c)], {cf.unit: "a"})
        self.assertEqual(str(adf_vals(out_bytes(r, [("a", a), ("c", c)]))[0]["Settlements"][2]["Name"]), "A renamed")

    def test_key_not_position(self):
        """Mod b deletes record 0, mod a edits record 1: keyed by ID, so the edit is not applied to the wrong record."""
        a = adf_edit(self.v, lambda vals: vals[0]["Settlements"][1].__setitem__("Invisible", 1))
        b = adf_edit(self.v, lambda vals: vals[0]["Settlements"].pop(0))
        r = merge(self.P, self.v, [("a", a), ("b", b)])
        got, v0 = adf_vals(r.data)[0], adf_vals(self.v)[0]
        self.assertEqual(r.conflicts, [])
        self.assertEqual(len(got["Settlements"]), len(v0["Settlements"]) - 1)
        self.assertEqual(got["Settlements"][0]["ID"], v0["Settlements"][1]["ID"])
        self.assertEqual(got["Settlements"][0]["Invisible"], 1)

    def test_verbatim_and_self(self):
        a = adf_edit(self.v, lambda vals: vals[0]["Regions"][0].__setitem__("Threshold", 5))
        r = merge(self.P, self.v, [("a", a), ("b", self.v)])
        self.assertEqual((r.source, r.conflicts), ("a", []))
        r = merge(self.P, self.v, [("a", self.v), ("b", self.v)])
        self.assertEqual(out_bytes(r, [("a", self.v), ("b", self.v)]), self.v)

    def test_routes_positional_or_generic_key(self):
        p = "global/routes.routec"
        v = van(p)

        def add(gid):
            def f(vals):
                R = vals[0]["Routes"]
                R.append(clone(R[0], GameObjectID=gid))
            return f
        a, b = adf_edit(v, add(0x5555)), adf_edit(v, add(0x6666))
        r = merge(p, v, [("a", a), ("b", b)])
        ids = [x["GameObjectID"] for x in adf_vals(r.data)[0]["Routes"]]
        self.assertEqual(ids[-2:], [0x5555, 0x6666])
        self.assertEqual(r.conflicts, [])

    def test_stringlookup(self):
        p = "global/revolution.stringlookup"
        v = van(p)

        def adder(h, text, lang=0):
            def f(vals):
                s = vals[0]
                blob = bytes(s["Text"].data)
                s["Text"] = Array(s["Text"].type, (), blob + text + b"\0", s["Text"].own_storage)
                pairs = s["Languages"][lang]["SortedPairs"]
                pairs.append(clone(pairs[0], Hash=h, TextOffset=len(blob)))
                pairs.sort(key=lambda e: e["Hash"])
            return f
        a, b = adf_edit(v, adder(0x7000001, b"alpha text")), adf_edit(v, adder(0x7000002, b"beta text"))
        r = merge(p, v, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        texts, _ = ad_adf._lookup_texts(adf_vals(r.data)[0])
        vt, _ = ad_adf._lookup_texts(adf_vals(v)[0])
        self.assertEqual(texts[(0, 0x7000001)], b"alpha text")
        self.assertEqual(texts[(0, 0x7000002)], b"beta text")
        self.assertEqual({k: x for k, x in texts.items() if k in vt}, vt)
        self.assertEqual(len(texts), len(vt) + 2)
        c = adf_edit(v, adder(0x7000001, b"gamma text"))
        r = merge(p, v, [("a", a), ("c", c)])
        self.assertEqual(r.conflicts[0].unit, "text:0/07000001")
        self.assertEqual(ad_adf._lookup_texts(adf_vals(out_bytes(r, [("a", a), ("c", c)]))[0])[0][(0, 0x7000001)], b"gamma text")
        r = merge(p, v, [("a", a), ("b", v)])
        self.assertEqual(r.source, "a")


# ---------------------------------------------------------------- maps

def set_block(d, level, idx, payload, k):
    lv = ad_maps.decode_map("x.ddsc", d).levels[level]
    o = lv.off + idx * lv.rb
    b = bytearray(d)
    b[o:o + lv.rb] = payload
    return bytes(b)


class TestMaps(unittest.TestCase):
    H = "textures/landscape/horizon_3.ddsc"
    W = "textures/water/water_mod.ddsc"

    @classmethod
    def setUpClass(cls):
        cls.h = van(cls.H)
        cls.w = van(cls.W)

    def test_horizon_disjoint_conflict_verbatim(self):
        a = set_block(set_block(self.h, 0, 10, b"\x10\x20" + bytes(6), 0), 0, 11, b"\x30\x40" + bytes(6), 0)
        b = set_block(self.h, 0, 5000, b"\x50\x60" + bytes(6), 0)
        r = merge(self.H, self.h, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        rows = ad_maps.decode_map(self.H, r.data).rows[0]
        self.assertEqual(bytes(rows[10][:2]), b"\x10\x20")
        self.assertEqual(bytes(rows[5000][:2]), b"\x50\x60")
        v = ad_maps.decode_map(self.H, self.h).rows[0]
        self.assertTrue((np.nonzero((rows != v).any(1))[0] == [10, 11, 5000]).all())
        b2 = set_block(self.h, 0, 10, b"\xaa\xbb" + bytes(6), 0)
        r = merge(self.H, self.h, [("a", a), ("b", b2)])
        # horizon maps: the max rule (M5) merges a mip-0 block two mods changed per texel, no conflict
        self.assertEqual(r.conflicts, [])
        self.assertTrue(any("per-texel max" in n for n in r.notes), r.notes)
        rows = ad_maps.decode_map(self.H, r.data).rows[0]
        self.assertTrue(np.allclose(ad_maps.bc4_decode_blocks(rows[10]), 170))       # max(16, 170) in the whole block
        self.assertEqual(bytes(rows[11][:2]), b"\x30\x40")           # a's other block survives
        self.assertEqual(merge(self.H, self.h, [("b", b2), ("a", a)]).data, r.data)  # order does not matter
        r = merge(self.H, self.h, [("a", a), ("b", b2)], {"*": "a"})
        self.assertEqual((r.conflicts[0].winner, r.conflicts[0].how, r.source), ("a", "pick", "a"))
        r = merge(self.H, self.h, [("a", a), ("b", self.h)])
        self.assertEqual((r.source, r.conflicts), ("a", []))
        r = merge(self.H, self.h, [("a", self.h), ("b", self.h)])
        self.assertEqual(out_bytes(r, [("a", self.h), ("b", self.h)]), self.h)

    def test_header_mismatch_falls_back(self):
        bad = bytearray(self.h)
        bad[12] = 1
        with self.assertRaises(adapters.CannotMerge):
            merge(self.H, self.h, [("a", bytes(bad)), ("b", self.h)])

    def test_coarse_block_reencoded(self):
        m = ad_maps.decode_map(self.W, self.w)
        self.assertEqual(len(m.levels), 11)
        k, i = 3, 100
        lv, fl = m.levels[k], m.levels[k - 1]
        by, bx = divmod(i, lv.bw)
        kids = [(2 * by + dy) * fl.bw + 2 * bx + dx for dy in (0, 1) for dx in (0, 1)]
        a = set_block(self.w, k, i, b"\xff\xff\x00\x00\x55\x55\x55\x55", 0)
        a = set_block(a, k - 1, kids[0], b"\x1f\x00\x00\x00\x00\x00\x00\x00", 0)       # a also changed a finer block
        b = set_block(self.w, k, i, b"\x00\xf8\x00\x00\xaa\xaa\xaa\xaa", 0)
        r = merge(self.W, self.w, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        self.assertTrue(any("re-encoded" in n for n in r.notes))
        got = ad_maps.decode_map(self.W, r.data)
        fine = got.rows[k - 1]
        self.assertEqual(bytes(fine[kids[0]]), b"\x1f\x00\x00\x00\x00\x00\x00\x00")
        want = ad_maps.downsample_block("bc1", [[fine[kids[0]], fine[kids[1]]], [fine[kids[2]], fine[kids[3]]]])
        self.assertEqual(bytes(got.rows[k][i]), want)
        self.assertNotIn(bytes(got.rows[k][i]), (b"\xff\xff\x00\x00\x55\x55\x55\x55", b"\x00\xf8\x00\x00\xaa\xaa\xaa\xaa"))
        # everything else equals vanilla except the three edited blocks
        diff = sum(int((x != y).any(1).sum()) for x, y in zip(got.rows, m.rows))
        self.assertEqual(diff, 2)
        # a conflict at mip 0 is reported (nothing to re-encode from)
        a0 = set_block(self.w, 0, 7, b"\x01" * 8, 0)
        b0 = set_block(self.w, 0, 7, b"\x02" * 8, 0)
        r = merge(self.W, self.w, [("a", a0), ("b", b0)])
        self.assertEqual(r.conflicts[0].unit, "mip0")

    def test_raw_maps(self):
        p = "terrain/global_heightfield.rawc"
        v = van(p)
        hf = np.frombuffer(v, "<f4").copy()
        ha, hb = hf.copy(), hf.copy()
        ha[100] = 5.0
        hb[200] = 6.0
        hc = hf.copy()
        hc[100] = 7.0
        r = merge(p, v, [("a", ha.tobytes()), ("b", hb.tobytes())])
        got = np.frombuffer(r.data, "<f4")
        self.assertEqual((got[100], got[200], r.conflicts), (5.0, 6.0, []))
        r = merge(p, v, [("c", hc.tobytes()), ("a", ha.tobytes())])
        self.assertEqual((r.conflicts, r.source), ([], "c"))          # max rule (M5): the higher ground wins in any order
        r = merge(p, v, [("a", ha.tobytes()), ("c", hc.tobytes())], {"*": "a"})
        self.assertEqual((r.conflicts[0].winner, r.conflicts[0].how, r.source), ("a", "pick", "a"))      # a pick still wins
        # cull mask: two mods flip different bits of the same byte
        p = "terrain/nv_water_cull_mask.rawc"
        v = van(p)
        a, b = bytearray(v), bytearray(v)
        a[500] ^= 0x80
        b[500] ^= 0x01
        r = merge(p, v, [("a", bytes(a)), ("b", bytes(b))])
        self.assertEqual((r.data[500], r.conflicts), (v[500] ^ 0x81, []))
        r = merge(p, v, [("a", bytes(a)), ("b", bytes(a))])
        self.assertEqual(r.source, "b")


# ---------------------------------------------------------------- island + a toy mod

class TestIslandPlusToy(unittest.TestCase):
    def need(self, rel):
        p = os.path.join(OUT, *rel.split("/"))
        if not os.path.exists(p):
            raise unittest.SkipTest("no island build output")
        with open(p, "rb") as f:
            return f.read()

    def test_horizon_map(self):
        rel = "textures/landscape/horizon_5.ddsc"
        isl, v = self.need(rel), van(rel)
        ir = ad_maps.decode_map(rel, isl).rows[0]
        vr = ad_maps.decode_map(rel, v).rows[0]
        changed = (ir != vr).any(1)
        self.assertGreater(int(changed.sum()), 100)
        free = np.nonzero(~changed)[0]
        j = int(free[-1])
        toy = set_block(v, 0, j, b"\xc8\x64" + bytes(6), 0)
        r = merge(rel, v, [("island", isl), ("toy", toy)])
        self.assertEqual(r.conflicts, [])
        mr = ad_maps.decode_map(rel, r.data).rows[0]
        self.assertTrue((mr[changed] == ir[changed]).all())
        self.assertEqual(bytes(mr[j][:2]), b"\xc8\x64")
        self.assertTrue((mr[~changed][np.arange((~changed).sum()) != int((np.cumsum(~changed) - 1)[j])] == vr[~changed][np.arange((~changed).sum()) != int((np.cumsum(~changed) - 1)[j])]).all())

    def test_revolution(self):
        rel = "global/revolution.revolutionc"
        isl, v = self.need(rel), van(rel)
        toy = adf_edit(v, lambda vals: vals[0]["ROMs"][0].__setitem__("Name", Str("toy_rom")))
        r = merge(rel, v, [("island", isl), ("toy", toy)])
        self.assertEqual(r.conflicts, [])
        got, ig, vv = adf_vals(r.data)[0], adf_vals(isl)[0], adf_vals(v)[0]
        self.assertEqual(str(got["ROMs"][0]["Name"]), "toy_rom")
        for k in ("Settlements", "Provinces", "Regions", "Chaos"):
            self.assertEqual(len(got[k]), len(ig[k]))
        self.assertGreater(len(ig["Regions"]), len(vv["Regions"]) - 1)
        # the toy's other records and the island's additions are intact
        self.assertTrue(ad_adf.veq(got["Regions"], ig["Regions"]))
        # stringlookup: island's file + vanilla -> island's file (nothing to merge)
        rel = "global/revolution.stringlookup"
        isl, v = self.need(rel), van(rel)
        r = merge(rel, v, [("island", isl), ("toy", v)])
        self.assertEqual(out_bytes(r, [("island", isl), ("toy", v)]), isl)

    def test_location_index_and_blo(self):
        rel = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"
        isl = self.need(rel)
        try:
            v = van(rel)
        except unittest.SkipTest:
            v = None
        if v is not None:
            # vanilla's DLC index is an empty root; the island adds its location nodes, the toy adds one of its own
            t = propfile.Reader(v).node()
            t["children"]["0BADF00D"] = {"values": {"0000ABCD": (1, 5)}, "children": {}}
            toy = propfile.write_node(t)
            r = merge(rel, v, [("island", isl), ("toy", toy)])
            self.assertEqual(r.conflicts, [])
            m = propfile.Reader(r.data).node()
            ik = set(propfile.Reader(isl).node()["children"])
            self.assertGreater(len(ik), 0)
            self.assertEqual(set(m["children"]), ik | {"0BADF00D"})
            t["children"]["0BADF00D"]["values"]["0000ABCD"] = (1, 6)
            toy2 = propfile.write_node(t)
            r = merge(rel, v, [("toy", toy), ("toy2", toy2)])
            self.assertEqual(r.conflicts[0].winner, "toy2")
        for rel in ("global/rails.blo", "global/landmarks_gen.blo"):
            isl, v = self.need(rel), van(rel)
            toy = rt_edit(v, lambda r: r.children[0].props.append((0x0DDBA11, 1, struct.pack("<i", 1))))
            r = merge(rel, v, [("island", isl), ("toy", toy)])
            self.assertEqual(r.conflicts, [])
            mt, it = rtpc.parse(out_bytes(r, [("island", isl), ("toy", toy)])), rtpc.parse(isl)
            self.assertEqual(len(mt.children), len(it.children))
            self.assertTrue(any(h == 0x0DDBA11 for h, _, _ in mt.children[0].props))


# ---------------------------------------------------------------- "value equals an older vanilla"

def older_of(path):
    van(path)
    return _VAN[0].older(path)


class TestOlderVanilla(unittest.TestCase):
    CASES = ["global/revolution.revolutionc", "global/revolution.stringlookup", "locations/world.bin",
             "textures/water/water_mod.ddsc", "textures/landscape/horizon_5.ddsc"]

    def test_older_copies_exist_and_differ(self):
        for p in self.CASES:
            old = older_of(p)
            self.assertTrue(old, p)
            self.assertNotEqual(old[0][1], van(p), p)

    def test_stale_flagged_per_adapter(self):
        for p in self.CASES:
            v, old = van(p), older_of(p)
            r = merge_older(p, v, [("stale", old[0][1]), ("plain", v)], old)
            notes = [n for n in r.notes if n.startswith("stale: mod stale ")]
            self.assertEqual(len(notes), 1, (p, r.notes))
            self.assertIn(old[0][0], notes[0])
            self.assertFalse([n for n in r.notes if "mod plain" in n], p)

    def test_no_note_without_stale_values(self):
        p = "global/revolution.revolutionc"
        v, old = van(p), older_of(p)
        a = adf_edit(v, lambda vals: vals[0]["Regions"][0].__setitem__("Threshold", 5))
        r = merge_older(p, v, [("a", a), ("b", v)], old)
        self.assertFalse([n for n in r.notes if n.startswith("stale")])
        # result unchanged by the older list
        self.assertEqual(merge(p, v, [("a", a), ("b", v)]).source, r.source)

    def test_core_flags_whole_file_older_copy(self):
        p = "textures/ui/zoom1/8.ddsc"
        # FakeVanilla path: a mod that ships the older copy of an unclaimed file
        r = _core_older(self, p)
        self.assertTrue(any("OLDER vanilla copy" in n for n in r))


def merge_older(path, vanilla, mods, older, picks=None):
    return adapters.find(path).merge(path, vanilla, mods, picks or {}, older=older)


def _core_older(tc, p):
    from modmerge.vanilla import FakeVanilla
    root = os.path.join(WS, "build", "m2", "test_root", "core_older")
    import shutil
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(os.path.join(root, "dropzone"))
    lay = core.Layout(root)
    fv = FakeVanilla({p: b"CURRENT"}, older={p: [("archives_win64/game5.tab", b"OLD")]})
    put(os.path.join(lay.mods, "a"), p, b"OLD")
    put(os.path.join(lay.mods, "b"), p, b"OTHER")
    core.save_profile(lay, "p", {"mods": ["a", "b"], "picks": {}})
    rep = core.merge(lay, "p", fv, log=lambda *a: None)
    return next(e for e in rep["paths"] if e["path"].lower() == p)["notes"]


# ---------------------------------------------------------------- end to end through core

class TestCoreIntegration(Root):
    def setUp(self):
        old, tm.BASE = tm.BASE, os.path.join(WS, "build", "m2", "test_root")
        try:
            super().setUp()
        finally:
            tm.BASE = old

    def test_two_mods_merge_report_and_cache(self):
        p = "global/rails.blo"
        v = van(p)
        self.v.files[p] = v
        r0 = rtpc.parse(v)
        i1, i2 = [i for i, c in enumerate(r0.children) if any(t == 2 for _, t, _ in c.props)][:2]
        a = rt_edit(v, lambda r: r.children[i1].set(first_float(r.children[i1]), float_bytes(1.5)))
        b = rt_edit(v, lambda r: r.children[i2].set(first_float(r.children[i2]), float_bytes(2.5)))
        self.mod("a", {p: a})
        self.mod("b", {p: b})
        self.profile("p", ["a", "b"])
        r = self.merge()
        e = self.entry(r, p)
        self.assertEqual((e["case"], e["how"], e["conflicts"]), ("merge", "adapter:rtpc", []))
        st = tree(self.lay.staging("p"))
        sp = os.path.join(self.lay.staging("p"), *p.split("/"))
        with open(sp, "rb") as f:
            staged = f.read()
        m = rtpc.parse(staged)
        self.assertEqual(m.children[i1].get(first_float(m.children[i1])), float_bytes(1.5))
        self.assertEqual(m.children[i2].get(first_float(m.children[i2])), float_bytes(2.5))
        self.assertEqual(hashlib.sha1(staged).hexdigest(), st[p])
        r2 = self.merge()
        self.assertEqual((r2["stats"]["computed"], r2["stats"]["cached"]), (0, 1))
        # a conflict shows up in the report with the unit; the pick moves the winner
        c = rt_edit(v, lambda r: r.children[i1].set(first_float(r.children[i1]), float_bytes(3.5)))
        self.mod("c", {p: c})
        self.profile("p", ["a", "b", "c"])
        r = self.merge()
        e = self.entry(r, p)
        self.assertEqual(len(e["conflicts"]), 1)
        self.assertEqual(e["conflicts"][0]["winner"], "c")
        self.profile("p", ["a", "b", "c"], {p: {"*": "a"}})
        r = self.merge()
        self.assertEqual(self.entry(r, p)["conflicts"][0]["winner"], "a")

    def test_fallback_when_adapter_cannot(self):
        p = "global/rails.blo"
        self.v.files[p] = b"RTPC-not-really"
        self.mod("a", {p: b"junk-a"})
        self.mod("b", {p: b"junk-b"})
        self.profile("p", ["a", "b"])
        r = self.merge()
        e = self.entry(r, p)
        self.assertEqual((e["case"], e["winner"]), ("whole-file", "b"))
        self.assertTrue(any("could not merge" in n for n in e["notes"]))


if __name__ == "__main__":
    unittest.main()
