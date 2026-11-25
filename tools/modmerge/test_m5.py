"""Offline tests of M5: the base_edit layer (base_edit.py) and the road-graph region fix (ad_graph.rebuild).

Run from workspace/:  python -m unittest tools.modmerge.test_m5 -v          (stand-in roots under build/m5/test_root/)
Needs build/assets.db (vanilla `51x49_house`, `51x49_re`, `traffic_lights_test`, the road graph) and build/m3/isle_b/out
(our second test island, project m3_isle_b). Edits are written as base_edit.json files of edit-only mods.
"""
import json
import os
import shutil
import struct
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from modmerge import ad_graph, ad_sarc, base_edit, core  # noqa: E402
from modmerge.vanilla import FakeVanilla  # noqa: E402
from modmerge import test_modmerge as tm  # noqa: E402
from modmerge.test_m2 import van, merge as ad_merge, out_bytes  # noqa: E402
from modmerge.test_m3 import decode, graph_of, quiet, TMP  # noqa: E402
import rtpc  # noqa: E402
import r6_build  # noqa: E402
from hash_names import hashlittle  # noqa: E402

WS = tm.WS
BASE = os.path.join(WS, "build", "m5", "test_root")
ISLE_B = os.path.join(WS, "build", "m3", "isle_b", "out")
HOUSE = "locations/world_locations/51x49/51x49_house"
LAMP, BEAM = 0xEC42983C279A, 0xE3C61C980292                 # CRigidObject 'RigidObject', 'beam_debris' in 51x49_house.blo
PROPS = "locations/world_locations/jc3mod_m3_isle_b/island_props"
CARGO, FENCE = 0x59B324958E48, 0x66E06C8289E0              # isle_b: cargo_container_a_full, metal_fence_a_4m_01
TLT = "locations/world_locations/55x46/traffic_lights_test"
RE = "locations/world_locations/51x49/51x49_re"
ROAD = "global/roadgraph.roadgraphc"
WORLD = base_edit.WORLD


def obj(data, path, oid, loc=None):
    """The node with that id in a staged container (bundle or top-level .blo), or None."""
    c = base_edit.Container(path, data)
    ok, entry = c.find(loc or path.rsplit(".", 1)[0], oid)
    return c.tree(entry)[2][oid][0] if ok else None


def pos(node):
    return np.frombuffer(node.get(WORLD), "<f4").reshape(4, 4)[3, :3].astype(np.float64)


def first_oid(blo_bytes, cls=b"CRigidObject"):
    root = rtpc.parse(blo_bytes)
    for c in root.children:
        if (cls is None or c.get(base_edit.CLASS) == cls) and base_edit.oid_of(c) is not None:
            return base_edit.oid_of(c), c
    raise AssertionError("no %s" % cls)


class Root(tm.Root):
    """Fresh stand-in root per test under build/m5/test_root; real vanilla unless a test swaps it."""

    def setUp(self):
        self.root = os.path.join(BASE, self.id().split(".")[-1])
        if os.path.exists(self.root):
            shutil.rmtree(self.root)
        os.makedirs(os.path.join(self.root, "dropzone"))
        self.lay = core.Layout(self.root)
        self.sm = self.lay.mods
        van(HOUSE + ".nl")                                  # skips without assets.db
        from modmerge.test_m2 import _VAN
        self.v = _VAN[0]

    def edits(self, name, edits, files=None):
        self.mod(name, files or {})
        tm.put(os.path.join(self.sm, name), "base_edit.json",
               json.dumps({"format": "jc3-base-edit", "version": 1, "edits": edits}).encode())

    def staged(self, path, prof="p"):
        with open(os.path.join(self.lay.staging(prof), *path.split("/")), "rb") as f:
            return f.read()

    def isle_b(self, name="m3_isle_b"):
        p = os.path.join(ISLE_B, *(PROPS + ".nl").split("/"))
        if not os.path.exists(p):
            raise unittest.SkipTest("build/m3/isle_b/out missing")
        with open(p, "rb") as f:
            self.mod(name, {PROPS + ".nl": f.read()})


# ---------------------------------------------------------------- base edits on vanilla and on another mod's objects

class TestBaseEdit(Root):
    def test_move_vanilla_object(self):
        self.edits("e", [{"target": HOUSE + ":%012x" % LAMP, "op": "move", "offset": [0, 0, 5], "expect": {"class": "CRigidObject"}}])
        self.profile("p", ["e"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        ent = self.entry(r, HOUSE + ".nl")
        self.assertEqual((ent["case"], ent["winner"], ent["edited_by"]), ("edit", "(edited)", ["e"]))
        v = self.v.read(HOUSE + ".nl")
        out = self.staged(HOUSE + ".nl")
        a, b = obj(v, HOUSE + ".nl", LAMP), obj(out, HOUSE + ".nl", LAMP)
        np.testing.assert_allclose(pos(b) - pos(a), [0, 0, 5], atol=1e-3)
        self.assertEqual([p for p in a.props if p[0] != WORLD], [p for p in b.props if p[0] != WORLD])
        # every other entry and every other object unchanged
        ve, oe = ad_sarc.decode_bundle(v)[1], ad_sarc.decode_bundle(out)[1]
        self.assertEqual([(n, x) for n, x, _ in ve if not n.endswith(".blo")], [(n, x) for n, x, _ in oe if not n.endswith(".blo")])
        vi = base_edit.index(rtpc.parse([x for n, x, _ in ve if n.endswith(".blo")][0]))
        oi = base_edit.index(rtpc.parse([x for n, x, _ in oe if n.endswith(".blo")][0]))
        self.assertEqual(set(vi), set(oi))
        diff = [k for k in vi if vi[k][0].props != oi[k][0].props]
        self.assertEqual(diff, [LAMP])
        rec = r["edits"][0]
        self.assertEqual((rec["status"], rec["class"], rec["oid"]), ("applied", "CRigidObject", "%012x" % LAMP))
        self.assertEqual(rec["units"][0]["prop"], "world")
        self.assertEqual(rec["units"][0]["vanilla"], rec["units"][0]["base"])          # no mod changed it before
        self.assertAlmostEqual(rec["units"][0]["final"][14] - rec["units"][0]["vanilla"][14], 5, places=3)

    def test_set_delete_and_yaw_on_another_mods_object(self):
        self.isle_b()
        self.edits("e", [
            {"target": PROPS + ":%012x" % CARGO, "op": "move", "position": [-5700, 1180, 5270], "yaw": 90},
            {"target": PROPS + ":%012x" % CARGO, "op": "set", "props": {"name": "moved_container"}},
            {"target": PROPS + ":0x%012x" % FENCE, "op": "delete"}])
        self.profile("p", ["m3_isle_b", "e"])
        self.v = FakeVanilla({})
        r = self.merge()
        self.assertEqual(r["errors"], [])
        out = self.staged(PROPS + ".nl")
        c = obj(out, PROPS + ".nl", CARGO)
        np.testing.assert_allclose(pos(c), [-5700, 1180, 5270], atol=1e-3)
        M = np.frombuffer(c.get(WORLD), "<f4").reshape(4, 4)
        with open(os.path.join(ISLE_B, *(PROPS + ".nl").split("/")), "rb") as f:
            orig = obj(f.read(), PROPS + ".nl", CARGO)
        M0 = np.frombuffer(orig.get(WORLD), "<f4").reshape(4, 4)
        np.testing.assert_allclose(M[0, :3], M0[0, :3] @ base_edit._yaw(90), atol=1e-5)
        self.assertEqual(c.get(base_edit.NAME), b"moved_container")
        self.assertIsNone(obj(out, PROPS + ".nl", FENCE))
        self.assertIsNotNone(obj(out, PROPS + ".nl", CARGO))
        st = {x["oid"]: x for x in r["edits"]}
        self.assertTrue(st["%012x" % FENCE]["deleted"])
        self.assertFalse(st["%012x" % CARGO]["in_vanilla"])
        self.assertEqual({u["prop"] for u in st["%012x" % CARGO]["units"]}, {"world", "name"})

    def test_conflict_order_pick_identical(self):
        e1 = [{"target": HOUSE + ":%012x" % LAMP, "op": "move", "offset": [1, 0, 0]}]
        e2 = [{"target": HOUSE + ":%012x" % LAMP, "op": "move", "offset": [0, 0, 2]}]
        self.edits("a", e1)
        self.edits("b", e2)
        self.edits("c", e2)
        self.profile("p", ["a", "b"])
        v = obj(self.v.read(HOUSE + ".nl"), HOUSE + ".nl", LAMP)
        r = self.merge()
        unit = "entry:%s.blo/edit:%012x/prop:%08x" % (HOUSE, LAMP, WORLD)
        cf = self.entry(r, HOUSE + ".nl")["conflicts"]
        self.assertEqual([(x["unit"], x["winner"], x["how"]) for x in cf], [(unit, "b", "order")])
        np.testing.assert_allclose(pos(obj(self.staged(HOUSE + ".nl"), HOUSE + ".nl", LAMP)) - pos(v), [0, 0, 2], atol=1e-3)
        self.assertEqual({x["mod"]: x["status"] for x in r["edits"]}, {"a": "lost", "b": "applied"})
        self.profile("p", ["a", "b"], picks={HOUSE + ".nl": {unit: "a"}})
        r = self.merge()
        np.testing.assert_allclose(pos(obj(self.staged(HOUSE + ".nl"), HOUSE + ".nl", LAMP)) - pos(v), [1, 0, 0], atol=1e-3)
        self.assertEqual(self.entry(r, HOUSE + ".nl")["conflicts"][0]["how"], "pick")
        self.assertFalse([w for w in r["warnings"] if "stale pick" in w or "no selected mod ships" in w])
        self.profile("p", ["b", "c"])                       # identical edits: no conflict
        r = self.merge()
        self.assertEqual(self.entry(r, HOUSE + ".nl")["conflicts"], [])

    def test_one_mods_moves_compose(self):
        self.edits("a", [{"target": HOUSE + ":%012x" % LAMP, "op": "move", "offset": [1, 0, 0]},
                         {"target": HOUSE + ":%012x" % LAMP, "op": "move", "offset": [0, 0, 2]}])
        self.profile("p", ["a"])
        self.merge()
        v = obj(self.v.read(HOUSE + ".nl"), HOUSE + ".nl", LAMP)
        np.testing.assert_allclose(pos(obj(self.staged(HOUSE + ".nl"), HOUSE + ".nl", LAMP)) - pos(v), [1, 0, 2], atol=1e-3)

    def test_delete_vs_edit(self):
        self.edits("a", [{"target": HOUSE + ":%012x" % BEAM, "op": "delete"}])
        self.edits("b", [{"target": HOUSE + ":%012x" % BEAM, "op": "set", "props": {"name": "kept"}}])
        self.profile("p", ["a", "b"])
        r = self.merge()
        cf = self.entry(r, HOUSE + ".nl")["conflicts"]
        self.assertEqual([(x["unit"], x["winner"]) for x in cf], [("entry:%s.blo/edit:%012x" % (HOUSE, BEAM), "b")])
        self.assertEqual(obj(self.staged(HOUSE + ".nl"), HOUSE + ".nl", BEAM).get(base_edit.NAME), b"kept")
        self.profile("p", ["a", "b"], picks={HOUSE + ".nl": {"entry:%s.blo/edit:%012x" % (HOUSE, BEAM): "a"}})
        self.merge()
        self.assertIsNone(obj(self.staged(HOUSE + ".nl"), HOUSE + ".nl", BEAM))

    def test_edit_over_a_mods_change_and_restore(self):
        """Mod m moved the lamp (ships the whole bundle); edit mod e moves it on and another restores it to vanilla."""
        v = self.v.read(HOUSE + ".nl")
        blk, ents = ad_sarc.decode_bundle(v)
        new = []
        for n, b, s in ents:
            if n.endswith(".blo"):
                root = rtpc.parse(b)
                node = base_edit.index(root)[LAMP][0]
                M = np.frombuffer(node.get(WORLD), "<f4").reshape(4, 4).copy()
                M[3, 1] += 10
                node.set(WORLD, M.astype("<f4").tobytes())
                b = rtpc.build(root)
                s = len(b)
            new.append((n, b, s))
        self.mod("m", {HOUSE + ".nl": ad_sarc.encode_bundle(new, blk)})
        self.edits("e", [{"target": HOUSE + ":%012x" % LAMP, "op": "move", "offset": [0, 0, 3]}])
        self.profile("p", ["m", "e"])
        r = self.merge()
        p0 = pos(obj(v, HOUSE + ".nl", LAMP))
        np.testing.assert_allclose(pos(obj(self.staged(HOUSE + ".nl"), HOUSE + ".nl", LAMP)) - p0, [0, 10, 3], atol=1e-3)
        ent = self.entry(r, HOUSE + ".nl")
        self.assertEqual((ent["base"]["case"], ent["base"]["winner"], ent["conflicts"]), ("copy", "m", []))
        u = r["edits"][0]["units"][0]
        self.assertAlmostEqual(u["base"][13] - u["vanilla"][13], 10, places=3)          # three values: vanilla / mod / ours
        self.assertAlmostEqual(u["final"][14] - u["base"][14], 3, places=3)
        self.edits("e", [{"target": HOUSE + ":%012x" % LAMP, "op": "restore", "props": ["world"]}])
        self.merge()
        np.testing.assert_allclose(pos(obj(self.staged(HOUSE + ".nl"), HOUSE + ".nl", LAMP)), p0, atol=1e-6)
        self.edits("e", [{"target": HOUSE + ":%012x" % LAMP, "op": "restore"}])           # "all": the object = vanilla's
        self.merge()
        self.assertEqual(obj(self.staged(HOUSE + ".nl"), HOUSE + ".nl", LAMP).props, obj(v, HOUSE + ".nl", LAMP).props)

    def test_orphans_key_form_and_expect(self):
        key = hashlittle(HOUSE.encode())
        self.edits("e", [
            {"target": "0x%08X:%012x" % (key, LAMP), "op": "move", "offset": [0, 1, 0]},
            {"target": HOUSE + ":000000000001", "op": "delete"},
            {"target": HOUSE + ":%012x" % BEAM, "op": "delete", "expect": {"class": "CDamageController"}},
            {"target": "locations/nowhere/none:%012x" % LAMP, "op": "delete"},
            {"target": "0x00000001:%012x" % LAMP, "op": "delete"},
            {"target": HOUSE + ":%012x" % BEAM, "op": "set", "props": {"no_such_prop": 1}}])
        self.profile("p", ["e"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        orph = [x for x in r["edits"] if x["status"] == "orphaned"]
        self.assertEqual(sorted(x["n"] for x in orph), [1, 2, 3, 4, 5])
        self.assertEqual(len([w for w in r["warnings"] if w.startswith("base edit orphaned")]), 5)
        self.assertEqual([x["status"] for x in r["edits"] if x["status"] != "orphaned"], ["applied"])
        self.assertIsNotNone(obj(self.staged(HOUSE + ".nl"), HOUSE + ".nl", BEAM))

    def test_bad_file_refuses_the_mod(self):
        self.edits("e", [{"target": "no-colon", "op": "move", "offset": [0, 0, 1]}])
        self.profile("p", ["e"])
        r = self.merge()
        self.assertTrue(any("base_edit.json edit #0" in x for x in r["errors"]))
        self.edits("e", [{"target": HOUSE + ":%012x" % LAMP, "op": "move", "offset": [0, 0]}])
        self.assertTrue(any("finite numbers" in x for x in self.merge()["errors"]))
        self.edits("e", [{"target": HOUSE + ":%012x" % LAMP, "op": "move", "offset": [0, 0, 1], "evil": 1}])
        self.assertTrue(any("unknown field" in x for x in self.merge()["errors"]))
        tm.put(os.path.join(self.sm, "e"), "base_edit.json", b"\xff not json")
        self.assertTrue(any("not JSON" in x for x in self.merge()["errors"]))

    def test_cache_and_no_vanilla_reads_on_rerun(self):
        self.edits("e", [{"target": HOUSE + ":%012x" % LAMP, "op": "move", "offset": [0, 0, 5]}])
        self.profile("p", ["e"])
        r1 = self.merge()
        self.assertEqual((r1["stats"]["edits_computed"], r1["stats"]["edits_cached"]), (1, 0))
        r2 = self.merge()
        self.assertEqual((r2["stats"]["edits_computed"], r2["stats"]["edits_cached"]), (0, 1))
        self.assertEqual(r2["edits"], r1["edits"])
        self.assertEqual(self.entry(r2, HOUSE + ".nl")["sha1"], self.entry(r1, HOUSE + ".nl")["sha1"])
        self.assertEqual(r2["stats"]["staged_copied"], 0)
        # base_edit.json is not a game file, and a mod with nothing but edits stages nothing of its own
        self.assertEqual(sorted(tm.tree(self.lay.staging("p"))), [HOUSE + ".nl"])

    def test_toc_follows_edited_bundle(self):
        oid, _ = first_oid([b for n, b, _ in ad_sarc.decode_bundle(self.v.read(TLT + ".nl"))[1] if n.endswith(".blo")][0], None)
        self.edits("e", [{"target": TLT + ":%012x" % oid, "op": "set", "props": {"name": "a much longer name than before"}}])
        self.profile("p", ["e"])
        r = self.merge()
        toc = self.entry(r, TLT + ".nl.toc")
        self.assertEqual((toc["case"], toc["mods"]), ("merge", []))
        out = self.staged(TLT + ".nl")
        idx = {n: (o, s) for n, o, s in ad_sarc.sarc_index(ad_sarc.unpack(out)[1])}
        for n, o, s in ad_sarc.toc_parse(self.staged(TLT + ".nl.toc")):
            if o not in (0, 0xFFFFFFFF):
                self.assertEqual((o, s), idx[n])

    def test_top_level_blo_and_its_toc_size(self):
        root = rtpc.parse(self.v.read(RE + ".blo"))
        oid = next(base_edit.oid_of(c) for c in root.children if c.get(WORLD) is not None)
        self.edits("e", [{"target": RE + ":%012x" % oid, "op": "set", "props": {"name": "x" * 64}}])
        self.profile("p", ["e"])
        r = self.merge()
        self.assertEqual(self.entry(r, RE + ".blo")["case"], "edit")
        new = self.staged(RE + ".blo")
        self.assertEqual(obj(new, RE + ".blo", oid).get(base_edit.NAME), b"x" * 64)
        listed = {n.lower(): (o, s) for n, o, s in ad_sarc.toc_parse(self.v.read(RE + ".nl.toc"))}
        if listed.get(RE + ".blo", (1, 0))[0] == 0:
            self.assertEqual(self.entry(r, RE + ".nl.toc")["case"], "edit")
            got = {n.lower(): (o, s) for n, o, s in ad_sarc.toc_parse(self.staged(RE + ".nl.toc"))}
            self.assertEqual(got[RE + ".blo"], (0, len(new)))
            self.assertEqual({k: v for k, v in got.items() if k != RE + ".blo"},
                             {k: v for k, v in listed.items() if k != RE + ".blo"})

    def test_profile_without_edits_unchanged(self):
        self.isle_b()
        self.profile("p", ["m3_isle_b"])
        r = self.merge()
        self.assertNotIn("edits", r)
        self.assertEqual(self.entry(r, PROPS + ".nl")["case"], "copy")


# ---------------------------------------------------------------- ad_graph: one region per connected component

def comps_regions(d):
    G = graph_of(d)
    comp = G.components()
    c2r, r2c = {}, {}
    for e, c in enumerate(comp):
        c2r.setdefault(c, set()).add(G.ER[e])
        r2c.setdefault(G.ER[e], set()).add(c)
    return G, c2r, r2c


class TestGraphRegions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v = van(ROAD)
        cls.G, c2r, _ = comps_regions(cls.v)
        assert all(len(r) == 1 for r in c2r.values())
        comp = cls.G.components()
        # two vanilla components with nodes 300 m - 3 km apart, picked deterministically
        first = {}
        for e, c in enumerate(comp):
            first.setdefault(c, e)
        cs = sorted(first, key=first.get)
        pos = lambda e: np.array(cls.G.N[cls.G.E[e]["NodeA"]]["Position"])
        cls.pair = None
        for i, a in enumerate(cs):
            for b in cs[i + 1:]:
                da = np.linalg.norm(pos(first[a])[[0, 2]] - pos(first[b])[[0, 2]])
                if 300 < da < 3000:
                    cls.pair = (cls.G.E[first[a]]["NodeA"], cls.G.E[first[b]]["NodeA"])
                    break
            if cls.pair:
                break
        assert cls.pair

    def bridge(self, tag):
        na, nb = self.pair
        pa, pb = (np.array(self.G.N[n]["Position"], np.float64) for n in (na, nb))
        d = (pb - pa) / 3
        spline = np.array([pa - d, pa, pa + d, pb - d, pb, pb + d])
        os.makedirs(TMP, exist_ok=True)
        p = os.path.join(TMP, "%s_%d.adf" % (tag, os.getpid()))
        with open(p, "wb") as f:
            f.write(self.v)
        adf, _ = quiet(r6_build.graph_network, p, [{"spline": spline, "id": r6_build.oid_bytes(tag), "info": {},
                                                     "a": "A", "b": "B"}], {"A": {"node": na}, "B": {"node": nb}}, tag)
        os.remove(p)
        return adf.to_bytes()

    def test_bridge_of_two_vanilla_networks_gets_one_region(self):
        from modmerge.test_m3 import add_chain
        a = self.bridge("m5_bridge")
        b, _, _ = add_chain(self.v, "m5_far", -11000, 6000, 3)
        _, c2r, _ = comps_regions(a)
        self.assertTrue(all(len(r) == 1 for r in c2r.values()))       # r6_build relabels in the mod's own file
        r = ad_merge(ROAD, self.v, [("a", a), ("b", b)])
        m = out_bytes(r, [("a", a), ("b", b)])
        G, c2r, r2c = comps_regions(m)
        self.assertTrue(all(len(x) == 1 for x in c2r.values()), [x for x in c2r.values() if len(x) > 1])
        self.assertTrue(all(len(x) == 1 for x in r2c.values()))
        ra, rb = (self.G.ER[next(e for e, ed in enumerate(self.G.E) if n in (ed["NodeA"], ed["NodeB"]))] for n in self.pair)
        joined = {G.ER[e] for e in range(len(G.E)) if self.pair[0] in (G.E[e]["NodeA"], G.E[e]["NodeB"])}
        self.assertEqual(joined, {min(ra, rb)})
        # vanilla edges elsewhere keep their ids
        other = [e for e in range(len(self.G.E)) if self.G.ER[e] not in (ra, rb)]
        self.assertEqual([G.ER[e] for e in other], [self.G.ER[e] for e in other])

    def test_vanilla_with_itself_unchanged(self):
        r = ad_merge(ROAD, self.v, [("x", self.v), ("y", self.v)])
        self.assertEqual(out_bytes(r, [("x", self.v), ("y", self.v)]), self.v)

    def test_split_component_gets_a_new_id(self):
        """A mod deleting a vanilla edge that splits its component: one part keeps the id, the other gets a new one."""
        G = self.G
        deg = {}
        for ed in G.E:
            for n in (ed["NodeA"], ed["NodeB"]):
                deg[n] = deg.get(n, 0) + 1
        cut = None
        for e, ed in enumerate(G.E[:600]):
            if deg[ed["NodeA"]] < 2 or deg[ed["NodeB"]] < 2:
                continue
            rest = [(k, G.recs[k]) for k in G.keys if k != G.keys[e]]
            sub = ad_graph.rebuild(G, rest)
            par = list(range(len(sub[0]["Nodes"])))

            def find(x):
                while par[x] != x:
                    par[x] = par[par[x]]
                    x = par[x]
                return x
            for x in sub[0]["Edges"]:
                a2, b2 = find(x["NodeA"]), find(x["NodeB"])
                if a2 != b2:
                    par[a2] = b2
            same = [i - (i > e) for i in range(len(G.E)) if i != e and G.ER[i] == G.ER[e]]     # its region's edges, new indices
            parts = {find(sub[0]["Edges"][j]["NodeA"]) for j in same}
            if len(parts) > 1:
                cut = (e, sub, same, parts, find)
                break
        if cut is None:
            self.skipTest("no splitting edge among the first 600")
        e, sub, same, parts, find = cut
        ER = list(sub[0]["EdgeRegions"])
        per = {}
        for j in same:
            per.setdefault(find(sub[0]["Edges"][j]["NodeA"]), set()).add(ER[j])
        self.assertTrue(all(len(x) == 1 for x in per.values()))
        got = sorted(next(iter(x)) for x in per.values())
        self.assertIn(G.ER[e], got)
        self.assertEqual(len(set(got)), len(parts))
        self.assertTrue(all(i > max(G.ER) for i in got if i != G.ER[e]))
        others = [i for i in range(len(G.E)) if i != e and G.ER[i] != G.ER[e]]
        self.assertEqual([ER[i - (i > e)] for i in others], [G.ER[i] for i in others])


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- the builder's base_edit layer (tools/editor/steps/base_edits.py)

class TestBuilderLayer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(WS, "tools", "editor"))
        import jc3proj
        from steps import base_edits
        cls.jp, cls.be = jc3proj, base_edits

    def f(self, props, name="e1", eid="ent_x"):
        return {"props": props, "name": name, "id": eid}

    def test_entity_to_edit(self):
        t = HOUSE + ":%012x" % LAMP
        j = self.be.edit_json(self.f({"target": t, "op": "move", "offset": [0, 0, 6], "turn": 45, "expect_class": "CRigidObject"}))
        self.assertEqual(j, {"target": t, "op": "move", "offset": [0, 0, 6], "yaw": 45, "expect": {"class": "CRigidObject"},
                             "note": "e1 (ent_x)"})
        self.assertEqual(self.be.edit_json(self.f({"target": t, "op": "set", "values": {"name": "x"}}))["props"], {"name": "x"})
        self.assertEqual(self.be.edit_json(self.f({"target": t, "op": "restore"}))["props"], "all")
        self.assertEqual(self.be.edit_json(self.f({"target": t, "op": "restore", "restore": ["world"]}))["props"], ["world"])
        d = self.be.edit_json(self.f({"target": t, "op": "delete"}))
        self.assertEqual(set(d), {"target", "op", "note"})
        doc = json.dumps({"format": "jc3-base-edit", "version": 1, "edits": [j, d]}).encode()
        self.assertEqual(len(base_edit.parse(doc, "p")), 2)              # what the merger reads

    def test_project_validation(self):
        src = os.path.join(WS, "build", "m5", "edit_proj.jc3proj")
        if not os.path.isdir(src):
            self.skipTest("run build/m5/make_edit_project.py first")
        tmp = os.path.join(BASE, "proj_check")
        shutil.rmtree(tmp, ignore_errors=True)
        dst = os.path.join(tmp, "p.jc3proj")
        shutil.copytree(src, dst)
        self.assertEqual(self.jp.validate(self.jp.Project(dst)), [])
        ef = os.path.join(dst, "layers", "edits", "entities.json")
        ents = json.load(open(ef))
        ents["entities"].append({"id": "ent_bad000000001", "kind": "prop", "name": "x", "parent": "lyr_m5edits0001",
                                 "props": {"asset": "a"}})
        ents["entities"][0]["props"].pop("target")
        json.dump(ents, open(ef, "w"))
        err = self.jp.validate(self.jp.Project(dst))
        self.assertTrue(any("edit entities belong in base_edit layers" in e for e in err), err)
        self.assertTrue(any("props.target missing" in e for e in err), err)
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- static buildings (MDIC + .pfs collision + .obc) and linked objects

def statics_of(nl_bytes, fl_bytes, loc=HOUSE):
    import location_clone as lc
    import pfs as P
    nl = {n: b for n, b, _ in ad_sarc.decode_bundle(nl_bytes)[1]}
    fl = {n: b for n, b, _ in ad_sarc.decode_bundle(fl_bytes)[1]}
    pm = P.parse(fl[loc + ".pfs"])
    return (lc.mdic_parse(nl[loc + ".nl.mdic"]), lc.mdic_parse(fl[loc + ".fl.mdic"]), lc.pfic_parse(nl[loc + ".pfic"]), pm,
            nl[loc + ".obc"])


def obc_centres(o):
    n = struct.unpack_from("<I", o, 4)[0]
    return np.array([np.frombuffer(o, "<f4", 3, 8 + 76 * b + 60) for b in range(n)])


class TestStatics(Root):
    def vanilla(self):
        return statics_of(self.v.read(HOUSE + ".nl"), self.v.read(HOUSE + ".fl"))

    def merged(self, prof="p"):
        return statics_of(self.staged(HOUSE + ".nl", prof), self.staged(HOUSE + ".fl", prof))

    def test_move_building_with_twin_collision_and_occluder(self):
        """fl:3 (annex roof) has a twin fl:4 (annex walls) at the same matrix, two collision pieces and occluder box 0."""
        import pfs as P
        self.edits("e", [{"target": HOUSE + ":mdicfl:3", "op": "move", "offset": [20, 0, 0],
                          "expect": {"model": "building_side_a_roof_02", "position": [9902.2, 1126.9, 9153.9]}}])
        self.profile("p", ["e"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        vn, vf, vpc, vpm, vobc = self.vanilla()
        mn, mf, pc, pm, obc = self.merged()
        moved = [i for i in range(len(vf["idx"])) if not np.allclose(vf["mats"][i], mf["mats"][i])]
        self.assertEqual(moved, [3, 4])
        for i in moved:
            np.testing.assert_allclose(mf["mats"][i][3, :3] - vf["mats"][i][3, :3], [20, 0, 0], atol=1e-3)
            np.testing.assert_allclose(mf["box"][i] - vf["box"][i], [20, 0, 0, 20, 0, 0], atol=1e-3)
        np.testing.assert_array_equal(mn["mats"], vn["mats"])
        pmoved = [j for j in range(len(vpc["ents"])) if not np.allclose(vpc["ents"][j][2], pc["ents"][j][2])]
        self.assertEqual(len(pmoved), 2)
        for j in pmoved:
            a = np.frombuffer(bytes(vpm.inst[j][0][48:60]), "<f4")
            b = np.frombuffer(bytes(pm.inst[j][0][48:60]), "<f4")
            np.testing.assert_allclose(b - a, [20, 0, 0], atol=1e-3)                  # the .pfs instance went along
            np.testing.assert_allclose(pc["ents"][j][2][3, :3], b, atol=1e-3)         # .pfic = .pfs, still paired
        boxes = []
        for rr, c in pm.inst:
            M = np.frombuffer(bytes(rr[:64]), "<f4").reshape(4, 4).astype(np.float64)
            pts, rad = P.block_points(pm.blocks[c])
            boxes.append(P.box_of(pts, rad, M))
        self.assertLessEqual(P.check_tree(pm.sd, boxes), 1e-3)                       # BVH regenerated over the new boxes
        # the annex's occluder reaches 1.8 m into the main house: removed, not moved (in-game it showed as a black slab)
        np.testing.assert_allclose(obc_centres(obc), obc_centres(vobc)[1:], atol=1e-6)
        rec = r["edits"][0]
        self.assertEqual((rec["status"], rec["class"], rec["oid"], rec["linked"]["collision"], rec["linked"]["occluders"],
                          rec["linked"]["occluders_removed"]), ("applied", "static", "mdicfl:3", 2, 0, 1))
        self.assertEqual(rec["linked"]["instances"], ["mdicfl:4"])

    def test_main_house_takes_its_occluder(self):
        """fl:5 (rural_core_building_b_01) owns box 2, which lies inside it: the box moves with the house."""
        self.edits("e", [{"target": HOUSE + ":mdicfl:5", "op": "move", "offset": [0, 0, -30],
                          "expect": {"model": "rural_core_building_b_01"}}])
        self.profile("p", ["e"])
        r = self.merge()
        *_, obc = self.merged()
        vobc = self.vanilla()[4]
        dc = obc_centres(obc) - obc_centres(vobc)
        self.assertEqual([b for b in range(len(dc)) if np.abs(dc[b]).max() > 1e-3], [2])
        np.testing.assert_allclose(dc[2], [0, 0, -30], atol=1e-3)
        self.assertEqual((r["edits"][0]["linked"]["occluders"], r["edits"][0]["linked"]["occluders_removed"]), (1, 0))

    def test_unlinked_delete_and_yaw(self):
        import pfs as P
        self.edits("e", [{"target": HOUSE + ":mdicfl:3", "op": "move", "offset": [0, 0, 1], "yaw": 90, "linked": False},
                         {"target": HOUSE + ":mdicfl:22", "op": "delete", "expect": {"model": "rural_building_c_01.lod"}}])
        self.profile("p", ["e"])
        r = self.merge()
        vn, vf, vpc, vpm, vobc = self.vanilla()
        mn, mf, pc, pm, obc = self.merged()
        self.assertEqual(len(mf["idx"]), len(vf["idx"]) - 1)                         # fl:22 gone (and nothing else)
        self.assertNotIn("rural_building_c_01", " ".join(mf["names"][i] for i in mf["idx"]))
        self.assertTrue(np.allclose(mf["mats"][4], vf["mats"][4]))                    # unlinked: the twin stays
        np.testing.assert_allclose(mf["mats"][3][:3, :3], vf["mats"][3][:3, :3] @ base_edit._yaw(90), atol=1e-5)
        dis = [j for j in range(len(pm.inst)) if not struct.unpack_from("<I", pm.inst[j][0], 12)[0] & P.IS_ENABLED]
        self.assertTrue(dis and all(pc["ents"][j][1].endswith("rural_building_c_01_col.pfxc") for j in dis), dis)
        R = lambda r: np.frombuffer(bytes(r[:64]), "<f4").reshape(4, 4)[:3, :3]     # noqa: E731
        rot = [j for j in range(len(pm.inst)) if not np.allclose(R(pm.inst[j][0]), R(vpm.inst[j][0]), atol=1e-5)]
        self.assertEqual(len(rot), 1)                                                   # fl:3's own piece turned, not the twin's
        self.assertTrue(struct.unpack_from("<I", pm.inst[rot[0]][0], 12)[0] & P.HAS_ROTATION)
        self.assertEqual(obc_centres(obc).shape, obc_centres(vobc).shape)               # unlinked move: occluders stay
        self.assertEqual([x["status"] for x in r["edits"]], ["applied", "applied"])

    def test_same_building_through_two_members_conflicts(self):
        self.edits("a", [{"target": HOUSE + ":mdicfl:3", "op": "move", "offset": [5, 0, 0]}])
        self.edits("b", [{"target": HOUSE + ":mdicfl:4", "op": "move", "offset": [0, 0, 5]}])
        self.profile("p", ["a", "b"])
        r = self.merge()
        cf = self.entry(r, HOUSE + ".nl")["conflicts"]
        self.assertEqual([(c["unit"], c["winner"]) for c in cf], [("static:mdicfl:3", "b")])
        vn, vf, *_ = self.vanilla()
        mn, mf, *_ = self.merged()
        np.testing.assert_allclose(mf["mats"][3][3, :3] - vf["mats"][3][3, :3], [0, 0, 5], atol=1e-3)
        self.profile("p", ["a", "b"], picks={HOUSE + ".fl": {"static:mdicfl:3": "a"}})
        r = self.merge()
        self.assertFalse([w for w in r["warnings"] if "stale pick" in w or "no selected mod ships" in w], r["warnings"])
        mn, mf, *_ = self.merged()
        np.testing.assert_allclose(mf["mats"][4][3, :3] - vf["mats"][4][3, :3], [5, 0, 0], atol=1e-3)

    def test_orphans_and_restore(self):
        self.edits("e", [{"target": HOUSE + ":mdicfl:999", "op": "delete"},
                         {"target": HOUSE + ":mdicfl:3", "op": "delete", "expect": {"model": "rural_wall_c_8m"}},
                         {"target": HOUSE + ":mdicnl:0", "op": "restore"}])
        self.profile("p", ["e"])
        r = self.merge()
        st = sorted((x["n"] if "n" in x else x["edits"][0], x["status"]) for x in r["edits"])
        self.assertEqual(st, [(0, "orphaned"), (1, "orphaned"), (2, "applied")])
        self.assertFalse(os.path.exists(os.path.join(self.lay.staging("p"), *(HOUSE + ".fl").split("/"))))  # nothing changed

    def test_set_on_static_refused(self):
        self.edits("e", [{"target": HOUSE + ":mdicfl:3", "op": "set", "props": {"name": "x"}}])
        self.profile("p", ["e"])
        self.assertTrue(any("not set" in x for x in self.merge()["errors"]))


class TestLinkedObjects(Root):
    def test_street_lamp_moves_with_its_parts(self):
        """mesh_full (22c44c0a93ed) is one piece of a street-lamp prefab: pole pieces, base, constraints and controllers
        within 10 m that reference each other move along with "linked": true."""
        LAMPF = 0x22C44C0A93ED
        self.edits("e", [{"target": HOUSE + ":%012x" % LAMPF, "op": "move", "offset": [0, 0, 6], "linked": True}])
        self.profile("p", ["e"])
        r = self.merge()
        v = self.v.read(HOUSE + ".nl")

        def blo(d):
            return rtpc.parse([b for n, b, _ in ad_sarc.decode_bundle(d)[1] if n.endswith(".blo")][0])
        vr, mr = blo(v), blo(self.staged(HOUSE + ".nl"))
        vi, mi = base_edit.index(vr), base_edit.index(mr)
        linked = {base_edit.oid_of(n) for n in base_edit.linked_nodes(vr, vi[LAMPF][0])}
        self.assertGreaterEqual(len(linked), 3, "a prefab, not a lone object")
        moved = {k for k in vi if vi[k][1] is vr and vi[k][0].get(WORLD) is not None
                 and vi[k][0].get(WORLD) != mi[k][0].get(WORLD)}
        self.assertEqual(moved, linked | {LAMPF})
        for k in moved:
            np.testing.assert_allclose(pos(mi[k][0]) - pos(vi[k][0]), [0, 0, 6], atol=1e-3)
        self.assertEqual(len([x for x in r["edits"] if x["status"] == "applied"]), len(moved))
        self.assertTrue(all("xform" in x["ops"] for x in r["edits"] if x["oid"] != "%012x" % LAMPF))
