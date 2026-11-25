"""Offline tests of the M3 adapters (road graphs + train routes, SARC bundles + .toc) on real vanilla files from build/assets.db.

Run from workspace/:  python -m unittest tools.modmerge.test_m3 -v          (stand-in roots under build/m3/test_root/)
Needs build/assets.db; the two-island test also needs build/hm_island_dir/out and build/m3/isle_b/out (the island project
copied to cell 12_02_05 with another project id: build/m3/isle_b.jc3proj, built with tools/editor/build.py).
Synthetic mods = a real vanilla file + edits written with our codecs (r6_build.graph_append / routes_append, sarc_write).
"""
import contextlib
import io
import os
import shutil
import struct
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from modmerge import adapters, ad_graph, ad_sarc, core  # noqa: E402
from modmerge.adapters import CannotMerge, Companion  # noqa: E402
from modmerge.vanilla import Vanilla  # noqa: E402
from modmerge import test_modmerge as tm  # noqa: E402
from modmerge.test_m2 import van, merge, out_bytes, conf_units, rt_edit  # noqa: E402
import avadf  # noqa: E402
from avadf import decode_instance, encode_instances  # noqa: E402
import rtpc  # noqa: E402
import r6_build  # noqa: E402

WS = tm.WS
DB = tm.DB
BASE = os.path.join(WS, "build", "m3", "test_root")
TMP = os.path.join(WS, "build", "m3", "tmp")
ISLE_A = os.path.join(WS, "build", "hm_island_dir", "out")
ISLE_B = os.path.join(WS, "build", "m3", "isle_b", "out")
RAIL = "global/railroadgraph.roadgraphc"
ROAD = "global/roadgraph.roadgraphc"
ROUTES = "global/routes.routec"
NL = "locations/world_locations/55x46/traffic_lights_test.nl"


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def decode(d):
    adf = avadf.load(d)
    lib = adf.type_library()
    return adf, lib, [decode_instance(adf, i, lib) for i in adf.instances]


def g_edit(d, fn):
    adf, lib, vals = decode(d)
    fn(vals)
    encode_instances(adf, vals, lib)
    return adf.to_bytes()


def g_delete(d, edge):
    adf, lib, vals = decode(d)
    G = ad_graph.Graph(vals)
    key = G.keys[edge]
    encode_instances(adf, ad_graph.rebuild(G, [(k, G.recs[k]) for k in G.keys if k != key]), lib)
    return adf.to_bytes()


def loop_segs(cx, cz, k, r=300.0, n=12, y=1030.0):
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    pts = np.column_stack([cx + r * np.cos(a), np.full(n, y), cz + r * np.sin(a)])
    return r6_build.segments({"points": pts, "segments": k})


def add_chain(base, tag, cx, cz, k, info=None):
    """base graph + one closed chain of k edges (r6_build.graph_append). Returns (bytes, [u64 ids], [edge indices])."""
    os.makedirs(TMP, exist_ok=True)
    p = os.path.join(TMP, "%s_%d.adf" % (tag, os.getpid()))
    with open(p, "wb") as f:
        f.write(base)
    ids = [r6_build.oid_bytes("%s_%d" % (tag, s)) for s in range(k)]
    adf, edges = quiet(r6_build.graph_append, p, loop_segs(cx, cz, k), ids, info or {}, tag)
    os.remove(p)
    return adf.to_bytes(), [r6_build.graph_id(i) for i in ids], edges


def add_route(base_routes, tag, edges):
    adf = quiet(r6_build.routes_append, base_routes, r6_build.oid_bytes(tag + "_train"), edges, tag)
    return adf.to_bytes()


def graph_of(d):
    return ad_graph.Graph(decode(d)[2])


def r6_check(files):
    """r6_build.check (the build's CHECK OK) over {path: bytes} written to a scratch dropzone."""
    out = os.path.join(TMP, "check_%d" % os.getpid())
    shutil.rmtree(out, ignore_errors=True)
    for p, d in files.items():
        tm.put(out, p, d)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok = r6_build.check(out)
    shutil.rmtree(out, ignore_errors=True)
    return ok, buf.getvalue()


# ---------------------------------------------------------------- road graph

class TestRoadGraph(unittest.TestCase):
    P = RAIL

    @classmethod
    def setUpClass(cls):
        cls.v = van(cls.P)
        cls.V = graph_of(cls.v)
        cls.a, cls.a_ids, cls.a_edges = add_chain(cls.v, "m3_a", -11000, 6000, 3)
        cls.b, cls.b_ids, cls.b_edges = add_chain(cls.v, "m3_b", -7000, 6000, 4)

    def edit_len(self, d, e, delta):
        def fn(vals):
            vals[0]["Edges"][e]["Length"] += delta
        return g_edit(d, fn)

    def test_vanilla_rebuilds_and_with_itself(self):
        r = merge(self.P, self.v, [("x", self.v), ("y", self.v)])
        self.assertEqual(out_bytes(r, [("x", self.v), ("y", self.v)]), self.v)
        self.assertEqual(r.conflicts, [])

    def test_single_change_is_verbatim(self):
        mods = [("van", self.v), ("a", self.a)]
        r = merge(self.P, self.v, mods)
        self.assertEqual(r.source, "a")

    def test_disjoint_additions(self):
        mods = [("a", self.a), ("b", self.b)]
        r = merge(self.P, self.v, mods)
        self.assertIsNotNone(r.data)
        self.assertEqual(r.conflicts, [])
        G = graph_of(r.data)
        n0 = len(self.V.E)
        self.assertEqual(len(G.E), n0 + 7)
        self.assertEqual(G.EM[:n0], self.V.EM)                       # vanilla edges keep their indices
        self.assertEqual(G.EM[n0:n0 + 3], self.a_ids)                # a's then b's, in mod order
        self.assertEqual(G.EM[n0 + 3:], self.b_ids)
        A, B = graph_of(self.a), graph_of(self.b)
        self.assertEqual(len(G.smp), len(self.V.smp) + (len(A.smp) - len(self.V.smp)) + (len(B.smp) - len(self.V.smp)))
        ra, rb = set(G.ER[n0:n0 + 3]), set(G.ER[n0 + 3:])
        self.assertEqual(len(ra), 1)
        self.assertEqual(len(rb), 1)
        self.assertNotEqual(ra, rb)
        self.assertGreater(min(ra | rb), max(self.V.ER))
        for k in G.keys[n0:]:                                         # same edge content as in the mod that added it
            src = A if k in A.recs else B
            self.assertEqual(G.recs[k].sig, src.recs[k].sig)
        ok, log = r6_check({self.P: r.data})
        self.assertTrue(ok, log)
        self.assertIn("re-encode identical", log)

    def test_same_edge_conflict_order_and_pick(self):
        c, d = self.edit_len(self.v, 5, 10), self.edit_len(self.v, 5, 20)
        mods = [("c", c), ("d", d)]
        r = merge(self.P, self.v, mods)
        unit = "edge:%016X" % self.V.EM[5]
        cu = conf_units(r)
        self.assertIn(unit, cu)
        self.assertEqual((cu[unit].winner, cu[unit].how), ("d", "order"))
        self.assertEqual(r.source, "d")
        r = merge(self.P, self.v, mods, {unit: "c"})
        self.assertEqual((conf_units(r)[unit].winner, conf_units(r)[unit].how), ("c", "pick"))
        self.assertEqual(r.source, "c")
        r = merge(self.P, self.v, mods, {"*": "c"})
        self.assertEqual(r.source, "c")

    def test_identical_changes_no_conflict(self):
        c = self.edit_len(self.v, 5, 10)
        r = merge(self.P, self.v, [("c", c), ("c2", c)])
        self.assertEqual(r.conflicts, [])

    def test_edit_plus_addition_in_place(self):
        c = self.edit_len(self.v, 5, 10)
        r = merge(self.P, self.v, [("c", c), ("a", self.a)])
        self.assertEqual(r.conflicts, [])
        G = graph_of(r.data)
        self.assertEqual(G.E[5]["Length"], self.V.E[5]["Length"] + 10)
        self.assertEqual(G.EM[len(self.V.E):], self.a_ids)
        ok, log = r6_check({self.P: r.data})
        self.assertTrue(ok, log)

    def test_delete_vs_edit_conflict(self):
        e, c = g_delete(self.v, 7), self.edit_len(self.v, 7, 10)
        r = merge(self.P, self.v, [("e", e), ("c", c)])
        unit = "edge:%016X" % self.V.EM[7]
        self.assertEqual(conf_units(r)[unit].winner, "c")
        r = merge(self.P, self.v, [("e", e), ("c", c)], {unit: "e"})
        self.assertEqual(r.source, "e")

    def test_deletion_and_addition(self):
        e = g_delete(self.v, 7)
        r = merge(self.P, self.v, [("e", e), ("a", self.a)])
        G = graph_of(r.data)
        self.assertEqual(len(G.E), len(self.V.E) - 1 + 3)
        self.assertNotIn(self.V.EM[7], G.EM)
        self.assertEqual(G.EM[7], self.V.EM[8])                      # later vanilla edges move up by one
        ok, log = r6_check({self.P: r.data})
        self.assertTrue(ok, log)

    def test_bad_input(self):
        for bad in (b"garbage", self.a[:-40], van(ROAD)):
            with self.assertRaises(CannotMerge):
                merge(self.P, self.v, [("x", bad), ("a", self.a)])
        with self.assertRaises(CannotMerge):
            merge(self.P, None, [("a", self.a), ("b", self.b)])


class TestRoutes(unittest.TestCase):
    """routes.routec follows the merged rail graph (companion)."""

    @classmethod
    def setUpClass(cls):
        cls.v = van(RAIL)
        cls.vr = van(ROUTES)
        cls.a, cls.a_ids, ea = add_chain(cls.v, "m3_ra", -11000, 6000, 3)
        cls.b, cls.b_ids, eb = add_chain(cls.v, "m3_rb", -7000, 6000, 4)
        cls.ra, cls.rb = add_route(cls.vr, "m3_ra", ea), add_route(cls.vr, "m3_rb", eb)
        cls.ea, cls.eb = ea, eb

    def route_edges(self, d):
        _, _, vals = decode(d)
        return {rt["GameObjectID"]: [ri["EdgeId"] for ri in rt["RoadInfos"]] for rt in vals[0]["Routes"]}

    def test_remap_onto_merged_graph(self):
        g = merge(RAIL, self.v, [("a", self.a), ("b", self.b)]).data
        comp = Companion(RAIL, g, self.v, {"a": self.a, "b": self.b})
        r = adapters.find(ROUTES).merge(ROUTES, self.vr, [("a", self.ra), ("b", self.rb)], {}, companion=comp)
        routes = self.route_edges(out_bytes(r, []))
        G = graph_of(g)
        tid = lambda t: r6_build.graph_id(r6_build.oid_bytes(t + "_train"))   # noqa: E731
        self.assertEqual([G.EM[e] for e in routes[tid("m3_ra")]], self.a_ids)
        self.assertEqual([G.EM[e] for e in routes[tid("m3_rb")]], self.b_ids)
        self.assertNotEqual(routes[tid("m3_rb")], self.eb)            # b's edges moved behind a's
        for gid, edges in self.route_edges(self.vr).items():
            self.assertEqual(routes[gid], edges)                      # vanilla routes unchanged

    def test_no_remap_needed_is_verbatim(self):
        comp = Companion(RAIL, self.a, self.v, {"a": self.a})
        r = adapters.find(ROUTES).merge(ROUTES, self.vr, [("a", self.ra)], {}, companion=comp)
        self.assertEqual(r.source, "a")

    def test_unknown_edge(self):
        comp = Companion(RAIL, self.v, self.v, {"a": self.a})        # final graph lacks a's edges
        with self.assertRaises(CannotMerge):
            adapters.find(ROUTES).merge(ROUTES, self.vr, [("a", self.ra)], {}, companion=comp)


# ---------------------------------------------------------------- SARC bundles

def first_int(node):
    return next(h for h, t, v in node.props if t == 1)


def bundle_values(d):
    return {n: b for n, b, _ in ad_sarc.decode_bundle(d)[1]}


def toc_check(toc, bundle):
    """Every embedded .toc entry points at the right bytes of the bundle."""
    raw = ad_sarc.unpack(bundle)[1]
    ents = bundle_values(bundle)
    bad = []
    for n, o, s in ad_sarc.toc_parse(toc):
        if o in (0, 0xFFFFFFFF):
            continue
        if n not in ents or ents[n] is None or raw[o:o + s] != ents[n]:
            bad.append(n)
    return bad


def make_toc(bundle, extra=()):
    """A .toc for `bundle`: vanilla's toc order with this bundle's offsets, its other embedded entries in group order,
    plus `extra` (name, offset 0 / 0xFFFFFFFF, size) references."""
    idx = ad_sarc.sarc_index(ad_sarc.unpack(bundle)[1])
    offs = {n: (o, s) for n, o, s in idx if o}
    vt = ad_sarc.toc_parse(van(NL + ".toc"))
    names = [n for n, _, _ in vt if n in offs]
    for n, _, _ in idx:
        if n in offs and n not in names:
            ad_sarc.insert_grouped(names, n)
    out = [(n,) + offs[n] for n in names]
    for e in extra:
        out.append(e)
    return ad_sarc.toc_write(out)


class TestSarc(unittest.TestCase):
    P = NL

    @classmethod
    def setUpClass(cls):
        cls.v = van(NL)
        cls.vt = van(NL + ".toc")
        cls.blk, cls.ents = ad_sarc.decode_bundle(cls.v)
        cls.blo = next(n for n, _, _ in cls.ents if n.endswith(".blo"))

    def with_entries(self, edit, aaf=False):
        ents = [list(e) for e in self.ents]
        edit(ents)
        return ad_sarc.encode_bundle([(n, b, len(b) if b is not None else s) for n, b, s in ents], aaf)

    def blo_edit(self, k, value):
        """Set the first int property of root child k of the bundle's .blo (traffic_lights_test.blo: two objects)."""
        def fn(r):
            n = r.children[k]
            h = first_int(n)
            n.props = [(p, t, struct.pack("<i", value) if p == h else v) for p, t, v in n.props]

        def ed(ents):
            e = next(e for e in ents if e[0] == self.blo)
            e[1] = rt_edit(e[1], fn)
        return ed

    def add(self, name, data):
        def ed(ents):
            ents.append([name, data, len(data)])
        return ed

    def test_vanilla_toc_matches_vanilla_bundle(self):
        self.assertEqual(toc_check(self.vt, self.v), [])

    def test_vanilla_with_itself(self):
        r = merge(self.P, self.v, [("x", self.v), ("y", self.v)])
        self.assertEqual(out_bytes(r, [("x", self.v), ("y", self.v)]), self.v)

    def test_disjoint_and_inner_blo_merge(self):
        x = self.with_entries(lambda e: (self.add("models/jc3mod/x/x_lod1.rbm", b"RBMX" * 10)(e),
                                         self.add("models/jc3mod/x/x.lod", b"models/jc3mod/x/x_lod1.rbm\r\n-1.0")(e),
                                         self.blo_edit(0, 125)(e)))
        y = self.with_entries(lambda e: (self.add("textures/jc3mod/y_dif.ddsc", b"DDSY" * 8)(e), self.blo_edit(1, 250)(e)))
        r = merge(self.P, self.v, [("x", x), ("y", y)])
        self.assertEqual(r.conflicts, [])
        self.assertIsNotNone(r.data)
        out = ad_sarc.decode_bundle(r.data)
        names = [n for n, _, _ in out[1]]
        self.assertEqual(set(names), {n for n, _, _ in self.ents} | {"models/jc3mod/x/x_lod1.rbm", "models/jc3mod/x/x.lod",
                                                                     "textures/jc3mod/y_dif.ddsc"})
        groups = [ad_sarc.group(n) for n in names]
        pos = {n: i for i, n in enumerate(names)}
        self.assertLess(pos["textures/jc3mod/y_dif.ddsc"], pos["models/jc3mod/x/x_lod1.rbm"])
        self.assertLess(pos["models/jc3mod/x/x_lod1.rbm"], pos["models/jc3mod/x/x.lod"])
        self.assertEqual(names[-1], self.blo)
        self.assertEqual(groups[-1], 7)
        self.assertIsNone(out[0])                                     # the latest mod's file was raw SARC: so is the result
        blo = rtpc.parse(dict((n, b) for n, b, _ in out[1])[self.blo])
        c0, c1 = blo.children[:2]
        self.assertEqual(dict((h, v) for h, t, v in c0.props)[first_int(c0)], struct.pack("<i", 125))
        self.assertEqual(dict((h, v) for h, t, v in c1.props)[first_int(c1)], struct.pack("<i", 250))

    def test_entry_conflict_order_pick(self):
        name = next(n for n, _, _ in self.ents if n.endswith(".ddsc"))

        def rep(data):
            def ed(ents):
                next(e for e in ents if e[0] == name)[1] = data
            return ed
        x, y = self.with_entries(rep(b"X" * 64)), self.with_entries(rep(b"Y" * 64))
        r = merge(self.P, self.v, [("x", x), ("y", y)])
        c = conf_units(r)["entry:" + name]
        self.assertEqual((c.winner, c.how), ("y", "order"))
        self.assertEqual(r.source, "y")
        r = merge(self.P, self.v, [("x", x), ("y", y)], {"entry:" + name: "x"})
        self.assertEqual(r.source, "x")

    def test_inner_blo_conflict_unit_pick(self):
        x, y = self.with_entries(self.blo_edit(0, 100)), self.with_entries(self.blo_edit(0, 200))
        r = merge(self.P, self.v, [("x", x), ("y", y)])
        (c,) = [c for c in r.conflicts]
        self.assertTrue(c.unit.startswith("entry:%s/obj:" % self.blo), c.unit)
        self.assertEqual(c.winner, "y")
        r = merge(self.P, self.v, [("x", x), ("y", y)], {c.unit: "x"})
        self.assertEqual(r.source, "x")

    def test_delete_vs_edit(self):
        name = next(n for n, _, _ in self.ents if n.endswith(".lod"))
        x = self.with_entries(lambda ents: ents.remove(next(e for e in ents if e[0] == name)))
        y = self.with_entries(lambda ents: next(e for e in ents if e[0] == name).__setitem__(1, b"other lod"))
        r = merge(self.P, self.v, [("x", x), ("y", y)])
        self.assertEqual(conf_units(r)["entry:" + name].winner, "y")

    def test_aaf_output_and_block_rule(self):
        x = self.with_entries(self.add("models/jc3mod/x.rbm", b"R" * 100), aaf=True)
        y = self.with_entries(self.add("models/jc3mod/y.rbm", b"Q" * 100), aaf=True)
        r = merge(self.P, self.v, [("x", x), ("y", y)])
        self.assertEqual(r.data[:4], b"AAF\0")
        self.assertIn("models/jc3mod/y.rbm", bundle_values(r.data))
        big = [("a.ddsc", b"\1" * (20 << 20), 20 << 20), ("b.rbm", b"\2" * (20 << 20), 20 << 20)]
        raw = ad_sarc.encode_bundle(big)
        o = {n: off for n, off, _ in ad_sarc.sarc_index(raw)}
        self.assertEqual(o["b.rbm"], 32 << 20)                       # would straddle the 32 MB boundary: moved onto it

    def test_bad_bundles(self):
        x = self.with_entries(self.add("a.rbm", b"1"))
        bomb = b"AAF\0" + struct.pack("<I", 1) + b"AVALANCHEARCHIVEFORMATISCOOL" + struct.pack("<3I", 1 << 31, 1 << 20, 2048)
        dup = ad_sarc.encode_bundle([("a.rbm", b"1", 1), ("a.rbm", b"2", 1)])
        for bad in (b"junk", b"\4\0\0\0SARC\2\0\0\0\xff\xff\0\0", bomb, dup, x[:40]):
            with self.assertRaises(CannotMerge):
                merge(self.P, self.v, [("bad", bad), ("x", x)])
        with self.assertRaises(CannotMerge):
            merge(self.P + ".toc", self.vt, [("bad", b"\x05\0\0\0ab"), ("x", self.vt)])


class TestTocCore(tm.Root):
    """Bundles + .toc through core: the .toc follows the merged bundle."""

    def setUp(self):
        self.root = os.path.join(BASE, self.id().split(".")[-1])
        if os.path.exists(self.root):
            shutil.rmtree(self.root)
        os.makedirs(os.path.join(self.root, "dropzone"))
        self.lay = core.Layout(self.root)
        self.sm = self.lay.mods
        if not os.path.exists(DB):
            raise unittest.SkipTest("build/assets.db missing")
        self.v = Vanilla(DB)
        self.van = van(NL)
        self.ents = ad_sarc.decode_bundle(self.van)[1]

    def tearDown(self):
        self.v.close()

    def bundle(self, extra):
        return ad_sarc.encode_bundle([(n, b, len(b) if b is not None else s) for n, b, s in self.ents] + extra)

    def staged(self, rel):
        with open(os.path.join(self.lay.staging("p"), *rel.split("/")), "rb") as f:
            return f.read()

    def test_both_ship_bundle_and_toc(self):
        x = self.bundle([("models/jc3mod/x.rbm", b"X" * 50, 50)])
        y = self.bundle([("textures/jc3mod/y.ddsc", b"Y" * 70, 70)])
        self.mod("x", {NL: x, NL + ".toc": make_toc(x)})
        self.mod("y", {NL: y, NL + ".toc": make_toc(y, [("models/jc3mod/y_top.lod", 0, 33)])})
        self.profile("p", ["x", "y"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        e = self.entry(r, NL + ".toc")
        self.assertEqual(e["how"], "adapter:toc")
        b, t = self.staged(NL), self.staged(NL + ".toc")
        self.assertEqual(toc_check(t, b), [])
        names = {n for n, _, _ in ad_sarc.toc_parse(t)}
        self.assertTrue({"models/jc3mod/x.rbm", "textures/jc3mod/y.ddsc", "models/jc3mod/y_top.lod"} <= names)
        r2 = self.merge()                                             # rerun: everything from the cache
        self.assertEqual(r2["stats"]["computed"], 0)

    def test_toc_only_mod_with_bundle_mod(self):
        """landmark 'toc mode': x ships only a .toc with a new top-level reference; y repacks the bundle."""
        y = self.bundle([("textures/jc3mod/y.ddsc", b"Y" * 70, 70)])
        vt = ad_sarc.toc_parse(van(NL + ".toc"))
        self.mod("x", {NL + ".toc": ad_sarc.toc_write(vt + [("models/jc3mod/x_top.lod", 0, 21)])})
        self.mod("y", {NL: y, NL + ".toc": make_toc(y)})
        self.profile("p", ["x", "y"])
        r = self.merge()
        b, t = self.staged(NL), self.staged(NL + ".toc")
        self.assertEqual(b, y)
        self.assertEqual(toc_check(t, b), [])
        self.assertIn("models/jc3mod/x_top.lod", {n for n, _, _ in ad_sarc.toc_parse(t)})
        self.assertIn("rewritten against the merged", " ".join(self.entry(r, NL + ".toc")["notes"]))

    def test_toc_derived_when_no_mod_ships_it(self):
        x = self.bundle([("models/jc3mod/x.rbm", b"X" * 50, 50)])
        y = self.bundle([("textures/jc3mod/y.ddsc", b"Y" * 70, 70)])
        self.mod("x", {NL: x})
        self.mod("y", {NL: y})
        self.profile("p", ["x", "y"])
        r = self.merge()
        e = self.entry(r, NL + ".toc")
        self.assertEqual((e["mods"], e["winner"]), ([], "(merged)"))
        b, t = self.staged(NL), self.staged(NL + ".toc")
        self.assertEqual(toc_check(t, b), [])
        names = {n for n, _, _ in ad_sarc.toc_parse(t)}
        self.assertTrue({"models/jc3mod/x.rbm", "textures/jc3mod/y.ddsc"} <= names)

    def test_single_bundle_mod_without_toc_untouched(self):
        x = self.bundle([("models/jc3mod/x.rbm", b"X" * 50, 50)])
        self.mod("x", {NL: x})
        self.profile("p", ["x"])
        r = self.merge()
        self.assertEqual([e["path"] for e in r["paths"]], [NL])      # a plain copy: the merger adds nothing

    def test_routes_follow_merged_rail_graph(self):
        v, vr = van(RAIL), van(ROUTES)
        a, a_ids, ea = add_chain(v, "m3_ca", -11000, 6000, 3)
        b, b_ids, eb = add_chain(v, "m3_cb", -7000, 6000, 4)
        self.mod("a", {RAIL: a, ROUTES: add_route(vr, "m3_ca", ea)})
        self.mod("b", {RAIL: b, ROUTES: add_route(vr, "m3_cb", eb)})
        self.profile("p", ["a", "b"])
        r = self.merge()
        self.assertEqual(self.entry(r, ROUTES)["how"], "adapter:routes")
        G = graph_of(self.staged(RAIL))
        _, _, vals = decode(self.staged(ROUTES))
        got = {rt["GameObjectID"]: [G.EM[ri["EdgeId"]] for ri in rt["RoadInfos"]] for rt in vals[0]["Routes"]}
        tid = lambda t: r6_build.graph_id(r6_build.oid_bytes(t + "_train"))   # noqa: E731
        self.assertEqual(got[tid("m3_ca")], a_ids)
        self.assertEqual(got[tid("m3_cb")], b_ids)


# ---------------------------------------------------------------- two islands side by side

@unittest.skipUnless(os.path.isdir(ISLE_A) and os.path.isdir(ISLE_B) and os.path.exists(DB),
                     "needs build/hm_island_dir/out, build/m3/isle_b/out and assets.db")
class TestTwoIslands(TestTocCore):
    def setUp(self):
        super().setUp()
        shutil.copytree(ISLE_A, os.path.join(self.sm, "hm_island"))
        shutil.copytree(ISLE_B, os.path.join(self.sm, "isle_b"))

    def test_two_islands(self):
        self.profile("p", ["hm_island", "isle_b"])
        r = self.merge()
        self.assertEqual(r["errors"], [])
        shared = [e for e in r["paths"] if len(e["mods"]) == 2]
        lines = []
        for e in shared:
            fb = [n for n in e["notes"] if "could not merge" in n]
            lines.append("%-55s %-10s %-16s conflicts %d %s" % (e["path"], e["case"], e["how"], len(e["conflicts"]),
                                                                 "FALLBACK " + fb[0] if fb else ""))
        report = "\n".join(lines)
        print("\n" + report)
        self.assertFalse([e["path"] for e in shared if e["case"] == "whole-file"], report)
        self.assertTrue(shared)
        A, B = (os.path.join(self.sm, m) for m in ("hm_island", "isle_b"))
        def rd(base, p):
            with open(os.path.join(base, *p.split("/")), "rb") as f:
                return f.read()
        # road and rail graphs: vanilla + both islands' edges, graph checks pass
        files = {}
        for p in (ROAD, RAIL):
            V, GA, GB, G = graph_of(van(p)), graph_of(rd(A, p)), graph_of(rd(B, p)), graph_of(self.staged(p))
            add_a = [k for k in GA.keys if k not in V.recs]
            add_b = [k for k in GB.keys if k not in V.recs]
            self.assertTrue(add_a and add_b, p)
            self.assertEqual(G.keys, V.keys + add_a + add_b, p)
            files[p] = self.staged(p)
        files["global/rails.blo"] = self.staged("global/rails.blo")
        ok, log = r6_check(files)
        print(log)
        self.assertTrue(ok, log)
        # routes: every route's edges are a chain of the merged rail graph
        G = graph_of(self.staged(RAIL))
        _, _, vals = decode(self.staged(ROUTES))
        routes = list(vals[0]["Routes"])
        for name in ("hm_island", "isle_b"):
            _, _, mv = decode(rd(os.path.join(self.sm, name), ROUTES))
            GM = graph_of(rd(os.path.join(self.sm, name), RAIL))
            for rt in mv[0]["Routes"]:
                mine = next(x for x in routes if x["GameObjectID"] == rt["GameObjectID"])
                self.assertEqual([G.EM[ri["EdgeId"]] for ri in mine["RoadInfos"]],
                                 [GM.EM[ri["EdgeId"]] for ri in rt["RoadInfos"]])
        for rt in routes:
            infos = list(rt["RoadInfos"])
            for x, y in zip(infos, infos[1:] + infos[:1]):
                ex, ey = G.E[x["EdgeId"]], G.E[y["EdgeId"]]
                ends_x = {ex["NodeA"], ex["NodeB"]}
                self.assertTrue(ends_x & {ey["NodeA"], ey["NodeB"]}, "route %X breaks" % rt["GameObjectID"])
        # shared bundles and their .toc: hold both islands' entries, offsets match
        for p in [e["path"] for e in shared if e["path"].endswith(ad_sarc.BUNDLE_EXTS)]:
            names = set(bundle_values(self.staged(p)))
            self.assertTrue(set(bundle_values(rd(A, p))) | set(bundle_values(rd(B, p))) <= names, p)
            if os.path.exists(os.path.join(self.lay.staging("p"), *(p + ".toc").split("/"))):
                self.assertEqual(toc_check(self.staged(p + ".toc"), self.staged(p)), [], p)
        for p in [e["path"] for e in shared if e["path"].endswith(".toc")]:
            names = {n for n, _, _ in ad_sarc.toc_parse(self.staged(p))}
            for base in (A, B):
                self.assertTrue({n for n, _, _ in ad_sarc.toc_parse(rd(base, p))} <= names, p)
        # every inner .blo of a shared bundle holds both islands' objects
        for p in [e["path"] for e in shared if e["path"].endswith(ad_sarc.BUNDLE_EXTS)]:
            got = bundle_values(self.staged(p))
            for n, d in got.items():
                if n.endswith(".blo") and d:
                    oids = {c.name for c in rtpc.parse(d).children}
                    for base in (A, B):
                        src = bundle_values(rd(base, p)).get(n)
                        if src:
                            self.assertTrue({c.name for c in rtpc.parse(src).children} <= oids, (p, n))


if __name__ == "__main__":
    unittest.main()
