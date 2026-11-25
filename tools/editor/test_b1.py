"""B1 tests (docs/work-plans/wave3.md §2.1, B1a / B1b): vanilla destructible bridges placed whole.
From workspace/:  python -m unittest tools.editor.test_b1 -v

Covers (+ B1e: embedded / static / DLC2 bridges placed, the landmark copy): the spans table (C3) against build/b1/table.csv (B1 §5) for every offered bridge; the `bridge` kind (schema options = the
spans list, validation); a placed bridge_town_06 at yaw 0 / 37 / 90: node count, links resolve inside the set, event tokens
renewed (none used once), ids stable across two builds and different per entity tag, matrices = source @ M, bundle order (vanilla
order, renamed location files, .blo last), every .destc and tune file present, the index row AABB holds every node; the identity
rebuild of every offered bridge equals vanilla node for node (selftest); terrain_sites clamp sites; the C4 deck stretch
(r6_track.lay_on_structures / on_structure: points on the deck at deck - 0.4, straight, width 0.75, junction indices, refusals);
the step on build/b1/strait.jc3proj (sites, structures, `@issue` lines with banks off); and, when build/b1/strait has been built,
its outputs (pads at deck height, pillar windows met, road on the deck, one graph edge across, CHECK OK). Writes build/b1_test/.
"""
import contextlib
import csv
import io
import json
import math
import os
import struct
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import bridge_place as bp  # noqa: E402
import jc3proj  # noqa: E402
import r6_track  # noqa: E402
import rtpc  # noqa: E402
import terrain_sites  # noqa: E402

TMP = os.path.join(WS, "build", "b1_test")
STRAIT = os.path.join(WS, "build", "b1", "strait.jc3proj")
STRAIT_OUT = os.path.join(WS, "build", "b1", "strait")
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


_STORE = []


def store():
    if not _STORE:
        from asset_closure import Store
        _STORE.append(Store(bp.lc.DB))
    return _STORE[0]


def place(yaw, tag="test/b1/bridge", pos=(-9000.0, -5000.0), deck_y=1060.0, persist=True):
    item = {"name": "b1", "location": "locations/world_locations/jc3mod_test/test_b1_bridge", "from": "bridge_town_06",
            "pos": list(pos), "yaw": yaw, "deck_y": deck_y, "tag": tag, "persist": persist}
    res, row, rep = quiet(bp.build_one, store(), item, "")
    return item, res, row, rep


def blo_of(res):
    return next(d for n, d, _ in res[".nl"] if n.endswith(".blo"))


class SpansTests(unittest.TestCase):
    def test_table_matches_b1_section5(self):
        rows = {r["dir"]: r for r in csv.DictReader(open(os.path.join(WS, "build", "b1", "table.csv"), encoding="utf-8"))}
        spans = bp.spans()
        dlc = bp.DLC2 if bp.dlc_available("mech_land_assault") else ()
        self.assertEqual(sorted(r["from"] for r in spans), sorted(bp.OFFER + bp.EMBEDDED + bp.STATIC + dlc))
        for r in spans:
            t = rows[r["from"]]
            self.assertAlmostEqual(r["span"], float(t["span_m"]), delta=0.15, msg=r["from"])
            self.assertAlmostEqual(r["deck_y"], float(t["deck_y"]), delta=0.35, msg=r["from"])
            self.assertEqual(r["dlc"], "mech_land_assault" if r["from"] in bp.DLC2 else None, r["from"])
            self.assertEqual(r["embedded"], r["from"] in bp.EMBEDDED, r["from"])
            self.assertEqual(r["static"], r["from"] in bp.STATIC + bp.DLC2, r["from"])
            if r["static"]:                               # B1e: the deck is MDIC instances, no pillars / pieces / scripts
                self.assertEqual((r["n"], r["pillars"], r["persist"], r["obstacle"]), (0, [], 0, 0), r["from"])
                self.assertTrue(r["piers"] and all(p["bottom"] < 0 for p in r["piers"]), r["from"])
                self.assertLess(r["deck_width"], 30.0, r["from"])
                continue
            self.assertEqual(r["n"], round(float(t["spans_48"])), r["from"])
            self.assertEqual(len(r["pillars"]), int(t["pillars"]), r["from"])
            self.assertEqual(sum(2 * p["levels"] for p in r["pillars"]), int(t["mid20_segments"]), r["from"])
            self.assertEqual(r["persist"], int(t["persist"]), r["from"])
            self.assertEqual(r["obstacle"], int(t["obstacles"]), r["from"])
            self.assertEqual(len(r["ends"]), 2)
            self.assertAlmostEqual(r["ends"][0][0], -r["span"] / 2, delta=0.1)
            self.assertAlmostEqual(r["ends"][1][0], r["span"] / 2, delta=0.1)

    def test_pillar_windows_follow_c3(self):
        """window = [deck - 7.4 - 20 n - 85, deck - 7.4 - 20 n - 19] with n = levels - 1 (C3), measured from the foundations."""
        for r in bp.spans():
            for p in r["pillars"]:
                n = p["levels"] - 1
                self.assertAlmostEqual(p["window"][0], -7.4 - 20 * n - 85, delta=0.6, msg=r["from"])
                self.assertAlmostEqual(p["window"][1], -7.4 - 20 * n - 19, delta=0.6, msg=r["from"])
                self.assertEqual(len(p["legs"]), 2, r["from"])

    def test_editor_copy(self):
        """tools/editor/schema/bridge_spans.json (the editor's span table, B1c) = spans --json (rewrite: spans --write)."""
        d = json.load(open(bp.SPANS_JSON, encoding="utf-8"))
        self.assertEqual(d, json.loads(json.dumps(bp.spans_doc())))

    def test_json_cli(self):
        import subprocess
        out = subprocess.run([sys.executable, os.path.join(WS, "tools", "re", "bridge_place.py"), "spans", "--json"], cwd=WS,
                             capture_output=True, text=True, check=True).stdout
        d = json.loads(out)
        need = {"from", "label", "type", "span", "n", "deck_width", "ends", "pillars", "footprint", "dlc", "persist", "obstacle"}
        for r in d["bridges"]:
            self.assertTrue(need <= set(r), need - set(r))


class KindTests(unittest.TestCase):
    def test_schema(self):
        k = jc3proj.load_schema()["kinds"]["bridge"]
        props = {p["name"]: p for p in k["props"]}
        self.assertEqual(set(props), {"from", "deck_y", "banks", "road", "persist", "landmark", "location"})
        self.assertEqual([o["value"] for o in props["from"]["options"]], [r["from"] for r in bp.spans()])
        self.assertEqual([o["label"] for o in props["from"]["options"]], [r["label"] for r in bp.spans()])
        self.assertEqual(props["banks"]["default"], "auto")
        self.assertIs(props["persist"]["default"], True)
        for p in props.values():
            self.assertTrue(p.get("label") and p.get("tooltip"), p["name"])

    def test_validation(self):
        good = {"kind": "bridge", "props": {"from": "bridge_town_06", "road": "r"}}
        ents = [good, {"kind": "road", "name": "r"}]
        self.assertEqual(jc3proj.bridge_errors(good, ents), [])
        self.assertTrue(jc3proj.bridge_errors({"kind": "bridge", "props": {"from": "nope"}}, ents))
        self.assertTrue(jc3proj.bridge_errors({"kind": "bridge", "props": {"from": "bridge_town_06", "road": "x"}}, ents))
        self.assertTrue(jc3proj.bridge_errors({"kind": "bridge", "props": {"from": "bridge_town_06", "banks": "on"}}, ents))
        self.assertEqual(jc3proj.validate(jc3proj.Project(STRAIT)), [])


class WriterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = bp.Source(store(), bp.resolve_from("bridge_town_06")["location"])
        cls.placed = {yaw: place(yaw) for yaw in (0.0, 37.0, 90.0)}

    def test_nodes_and_links(self):
        for yaw, (item, res, row, rep) in self.placed.items():
            root = rtpc.parse(blo_of(res))
            self.assertEqual(len(root.children), len(self.src.root.children), yaw)
            self.assertEqual([c.get(bp.CLASS) for c in root.children], [c.get(bp.CLASS) for c in self.src.root.children])
            os.makedirs(TMP, exist_ok=True)
            from asset_test import sarc_write
            paths = []
            for ext in (".nl", ".fl"):
                p = os.path.join(TMP, "yaw%g%s" % (yaw, ext))
                open(p, "wb").write(sarc_write(res[ext]))
                paths.append(p)
            self.assertEqual(bp.verify(store(), *paths), [], yaw)

    def test_tokens_renewed(self):
        item, res, row, rep = self.placed[37.0]
        old, new = {}, {}
        for tree, out in ((self.src.root, old), (rtpc.parse(blo_of(res)), new)):
            for top in tree.children:
                for m, _ in rtpc.walk(top):
                    for h, t, v in m.props:
                        if t == 14:
                            for i in range(struct.unpack_from("<I", v)[0]):
                                tok = v[4 + 8 * i:12 + 8 * i]
                                out[tok] = out.get(tok, 0) + 1
        self.assertFalse(set(new) & set(old), "a vanilla event token survived")
        self.assertEqual(min(new.values()), 2 if min(new.values()) >= 2 else 0, "a token used once in the copy")
        self.assertEqual(len(new), sum(1 for c in old.values() if c >= 2))

    def test_ids_stable_and_per_tag(self):
        a = blo_of(place(37.0)[1])
        self.assertEqual(a, blo_of(self.placed[37.0][1]), "two builds of the same entity differ")
        b = blo_of(place(37.0, tag="test/b2/bridge")[1])
        ids = lambda d: {m.get(bp.op.NODE_ID) for top in rtpc.parse(d).children for m, _ in rtpc.walk(top) if m.get(bp.op.NODE_ID)}
        self.assertFalse(ids(a) & ids(b), "two bridge entities share object ids")
        self.assertFalse(ids(a) & ids(self.src.blo_bytes), "a copy shares object ids with vanilla")

    def test_matrices(self):
        for yaw, (item, res, row, rep) in self.placed.items():
            M = np.array(rep["M"])
            self.assertTrue(np.allclose(M[:3, :3] @ M[:3, :3].T, np.eye(3), atol=1e-5), "M is rigid")
            for g, w in zip(rtpc.parse(blo_of(res)).children, self.src.root.children):
                if w.get(bp.WORLD) is not None:
                    want = bp.wmat(w) @ M            # float32 storage: rotation 1e-5, translation ~1 ulp at 10 km
                    self.assertLess(np.abs(bp.wmat(g)[:3, :3] - want[:3, :3]).max(), 1e-5 * max(1.0, np.abs(want[:3, :3]).max()) + 1e-5, (yaw, w.get(bp.NAME)))
                    self.assertLess(np.abs(bp.wmat(g)[3, :3] - want[3, :3]).max(), 4e-3, (yaw, w.get(bp.NAME)))
            ends = [bp.wmat(n)[3, :3] for n in rtpc.parse(blo_of(res)).children if n.get(bp.CLASS) == b"CBridgeEnd"]
            mid = (ends[0] + ends[1]) / 2
            self.assertAlmostEqual(float(mid[0]), item["pos"][0], delta=0.05)
            self.assertAlmostEqual(float(mid[2]), item["pos"][1], delta=0.05)
            self.assertAlmostEqual(float(mid[1]), item["deck_y"], delta=0.05)
            axis = (ends[1] - ends[0])[[0, 2]]
            want = bp.rot(yaw, 1.0, 0.0)
            self.assertAlmostEqual(float(np.dot(axis / np.linalg.norm(axis), want)), 1.0, delta=1e-4, msg=yaw)

    def test_bundle_order_and_files(self):
        item, res, row, rep = self.placed[0.0]
        new, old = item["location"], self.src.path
        for ext in (".nl", ".fl"):
            want = [n.replace(old + ".", new + ".") for n, _, _ in self.src.loc.b[ext]]
            self.assertEqual([n for n, _, _ in res[ext]], want, ext)
        self.assertTrue(res[".nl"][-1][0].endswith(".blo"))
        names = {n for ents in res.values() for n, _, _ in ents}
        for n in self.src.root.children:
            if n.get(bp.CLASS) == b"CHavokDestructionObject":
                m = self.src.model(n)
                self.assertIn(m, names)
                self.assertIn(m[:-4] + ".destc", names)
        tunes = bp.op.tune_files(store(), rtpc.parse(blo_of(res)).children)
        self.assertTrue(tunes)
        for p, _ in tunes:
            self.assertTrue(p in names or store().read(p)[2] is not None, p)
        ph = [n for n, d, _ in res[".nl"] if n.endswith(".junction_physicsc")]
        self.assertEqual(ph, [new + ".junction_physicsc"])
        for n in rtpc.parse(blo_of(res)).children:
            if n.get(bp.CLASS) == b"CBridgeEnd":
                self.assertEqual(n.get(bp.END_PHYS).split(b"\0")[0].decode(), new + ".junction_physicsc")

    def test_index_row(self):
        for yaw, (item, res, row, rep) in self.placed.items():
            v = row["values"]
            lo, hi = np.array(v["ABFB1DC7"][1]), np.array(v["B37D021F"][1])
            self.assertEqual(v[bp.HX("file")][1], item["location"])
            for n in rtpc.parse(blo_of(res)).children:
                if n.get(bp.WORLD) is not None:
                    p = bp.wmat(n)[3, :3]
                    self.assertTrue(np.all(p >= lo - 1e-3) and np.all(p <= hi + 1e-3), (yaw, n.get(bp.NAME), p))
            src_v = bp.source_row(self.src.path)["values"]
            for k in ("num_bridge_ends", "num_havok_destruction_objects", "num_dynamic_rigid_objects"):
                if bp.HX(k) in src_v:
                    self.assertEqual(v[bp.HX(k)], src_v[bp.HX(k)], k)
            self.assertAlmostEqual(v[bp.HX("far_load_distance")][1] - v[bp.HX("near_load_distance")][1], 500.0, places=3)

    def test_persist_off(self):
        item, res, row, rep = place(0.0, persist=False)
        classes = [n.get(bp.CLASS) for n in rtpc.parse(blo_of(res)).children]
        self.assertNotIn(b"CGraphScriptGameObject", classes)
        self.assertFalse([n for n, _, _ in res[".nl"] if n.startswith("graphs/mission/mission_persist_boolean")])

    def test_selftest_identity(self):
        self.assertEqual(quiet(bp.selftest, []), 0)


class B1eTests(unittest.TestCase):
    """B1e: an embedded bridge (cut out of its village), the static 80 m stone arch and (with the DLC) a DLC2 viaduct, placed at
    yaw 37: bridge_place build CHECK OK (links, tokens, files, tune files), the village's statics left out, the static deck's
    MDIC instances = source @ M, a landmark copy of the vanilla stand-in."""

    @classmethod
    def setUpClass(cls):
        names = ["56x44", "52x50_traintrack"] + (["dlc2_bridge_01"] if bp.dlc_available("mech_land_assault") else [])
        cls.items = [{"name": n, "location": "locations/world_locations/jc3mod_test/test_%s_bridge" % n, "from": n,
                      "pos": [-9000.0 + 400 * k, -5000.0], "yaw": 37.0, "deck_y": 1060.0, "tag": "test/b1e/" + n, "persist": True}
                     for k, n in enumerate(names)]
        os.makedirs(TMP, exist_ok=True)
        sp = os.path.join(TMP, "b1e_spec.json")
        json.dump({"index": INDEX, "folder": "", "bridges": cls.items}, open(sp, "w"))
        cls.out = os.path.join(TMP, "b1e_out")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cls.rc = bp.build(sp, cls.out)
        cls.log = buf.getvalue()

    def files(self, item):
        from asset_bundles import sarc_entries
        return {ext: [n for n, _, _ in sarc_entries(open(os.path.join(self.out, item["location"] + ext), "rb").read())]
                for ext in (".nl", ".fl")}

    def test_check_ok(self):
        self.assertEqual(self.rc, 0, self.log)
        self.assertIn("CHECK OK", self.log)

    def test_embedded_leaves_the_village_out(self):
        it = self.items[0]
        rec = bp.resolve_from(it["from"])
        fs = self.files(it)
        names = fs[".nl"] + fs[".fl"]
        for suf in (".fl.mdic", ".pfic", ".pfs", ".obc", ".vegc"):
            self.assertNotIn(it["location"] + suf, names)
        self.assertIn(it["location"] + ".junction_physicsc", names)
        src = bp.Source(store(), rec["location"], embedded=True)
        self.assertLess(len(names), len(src.loc.b[".nl"]) + len(src.loc.b[".fl"]))
        classes = {n.get(bp.CLASS) for n in src.nodes}
        self.assertIn(b"CGraphScriptGameObject", classes)                 # the persist script joined through its tokens
        self.assertIn(b"CAIRoadObstacle", classes)
        self.assertEqual(sum(n.get(bp.CLASS) == b"CBridgeEnd" for n in src.nodes), 2)

    def test_static_deck_moves(self):
        it = self.items[1]
        rec = bp.resolve_from(it["from"])
        src = bp.Source(store(), rec["location"])
        c, yaw, _, _ = bp.frame(src)
        M = bp.placement(c, yaw, it["pos"], it["yaw"], it["deck_y"])
        from asset_bundles import sarc_entries
        raw = open(os.path.join(self.out, it["location"] + ".fl"), "rb").read()
        mdic = next(raw[o:o + s] for n, o, s in sarc_entries(raw) if n == it["location"] + ".fl.mdic")
        new, old = bp.lc.mdic_parse(mdic), bp.lc.mdic_parse(src.member(src.path + ".fl.mdic"))
        self.assertEqual(len(new["idx"]), len(old["idx"]))
        for a, b in zip(new["mats"], old["mats"]):
            self.assertLess(np.abs(a - (b.astype(np.float64) @ M)).max(), 1e-2)
        self.assertIn(it["location"] + ".pfs", self.files(it)[".fl"])

    def test_landmark_copy(self):
        import landmark
        it = self.items[1]
        rec = bp.resolve_from(it["from"])
        M = bp.placement(rec["source"]["centre"], rec["source"]["yaw"], it["pos"], it["yaw"], it["deck_y"])
        name = bp.short(rec["location"]) + "_landmark"
        v = landmark.Vanilla()
        src = next((n for n in v.landmarks() if landmark.lm_info(n)["name"] == name), None)
        if src is None:
            self.skipTest("no vanilla landmark %s" % name)
        sp = os.path.join(TMP, "lm_copy.json")
        json.dump({"tag": "test", "mode": "toc", "add": [{"location": it["location"], "name": "t_lm",
                                                          "copy": {"landmark": name, "M": M.reshape(16).tolist()}}]}, open(sp, "w"))
        out = os.path.join(TMP, "lm_out")
        quiet(landmark.build, sp, out)
        blo = rtpc.parse(open(os.path.join(out, "global", "landmarks_gen.blo"), "rb").read())
        new = next(landmark.lm_info(n) for n in blo.children if landmark.lm_info(n)["name"] == "t_lm")
        old = landmark.lm_info(src)
        self.assertEqual(new["filename"], old["filename"])                  # the vanilla model, no new files
        self.assertEqual(new["location"], it["location"])
        self.assertLess(np.abs(new["world"] - old["world"].astype(np.float64) @ M).max(), 1e-2)
        self.assertFalse(os.path.isdir(os.path.join(out, "models")))


class TerrainTests(unittest.TestCase):
    def test_clamp_site(self):
        os.makedirs(TMP, exist_ok=True)
        p = os.path.join(TMP, "sites.json")
        json.dump({"cell": [1, 4], "sites": [{"name": "c", "x": 0.0, "z": 0.0, "yaw": 0.0, "length": 8.0, "width": 8.0,
                                               "clamp": [1000.0, 1010.0], "blend": 10.0, "clear": 3}]}, open(p, "w"))
        st = terrain_sites.Sites(p)
        st.resolve(lambda x, z: np.full(np.shape(x), 990.0))
        self.assertNotIn("y", st.sites[0])
        y = st.apply(np.array([990.0, 1020.0, 1005.0, 990.0]), np.array([0.0, 0.0, 0.0, 30.0]), np.zeros(4))
        self.assertEqual(y.tolist(), [1000.0, 1010.0, 1005.0, 990.0])


def road_cv(points, **kw):
    return dict({"kind": "road", "name": "r", "points": points, "segments": 2, "shoulder": 8.0, "closed": False,
                 "preset": "Asphalt 2 Lanes"}, **kw)


ST = {"road": "r", "a": [-144.0, 99.6, 0.0], "b": [144.0, 99.6, 0.0], "deck_y": 100.0, "width_scale": 0.75, "half": 10.7, "bridge": "t"}


class DeckTests(unittest.TestCase):
    def test_lay_on_deck(self):
        cv = road_cv([[-600, 100, 0], [-300, 100, 0], [0, 50, 3], [300, 100, 0], [600, 100, 0]],
                     junctions=[{"at": 4, "to": {"vanilla": "0", "end": "start"}}])
        out = r6_track.lay_on_structures(cv, [ST])
        P = np.array(out["points"])
        xs = P[:, 0].tolist()
        # the mid point on the deck replaced by: approach ramp, cap, a, deck points every <= 48 m, b, cap, approach ramp (G2 fix)
        self.assertEqual(xs, [-600.0, -300.0, -224.0, -192.0, -160.0, -144.0, -96.0, -48.0, 0.0, 48.0, 96.0, 144.0, 160.0, 192.0,
                              224.0, 300.0, 600.0])
        self.assertTrue(np.all(P[4:13, 1] == 99.6))
        self.assertEqual(out["width_scales"], [1.0] * 5 + [0.75] * 7 + [1.0] * 5)
        self.assertEqual(out["junctions"][0]["at"], 16)
        self.assertTrue(r6_track.struct_spline_ok(out["points"]))
        self.assertEqual(out["opacities"], [255] * 5 + [0] * 7 + [255] * 5)   # round 4: no ribbon between the end origins
        self.assertFalse(r6_track.struct_spline_ok([[-300, 0, 0], [-160, 0, 0], [-144, 0, 0], [144, 0, 0], [160, 0, 0], [300, 0, 0]]),
                         "the phase-1 layout (16 m caps between long segments) overshoots")
        cuts = r6_track.base_cuts(out)
        self.assertFalse([c for c in cuts if -144.0 < xs[c] < 144.0], "no graph node inside the deck: %s" % cuts)
        flat = dict(out, junctions=[])
        D = r6_track.curve_dense(flat, 1.0, r6_track.resolve([flat])[0][0])
        deck = r6_track.on_structure(out, D)
        self.assertTrue(deck.any())
        self.assertLess(np.abs(D[deck, 2]).max(), 1e-6, "straight over the deck")
        self.assertLess(np.abs(D[deck, 1] - 99.6).max(), 1e-6, "level at deck - 0.4")
        self.assertFalse(r6_track.on_structure(cv, D).any(), "a curve without structures masks nothing")

    def test_editor_deck_road(self):
        """The editor's "Create road over the deck": 40 m before end A, A, B, 40 m after B (w3-ui B1c)."""
        cv = road_cv([[-184, 99.6, 0], [-144, 99.6, 0], [144, 99.6, 0], [184, 99.6, 0]], segments=1)
        P = np.array(r6_track.lay_on_structures(cv, [ST])["points"])
        self.assertEqual((P[0, 0], P[-1, 0]), (-184.0, 184.0))
        self.assertEqual([x for x in P[:, 0] if abs(x) in (144.0, 160.0)], [-160.0, -144.0, 144.0, 160.0])
        self.assertTrue(np.all(P[1:-1, 1] == 99.6))
        self.assertTrue(r6_track.struct_spline_ok(P.tolist()))

    def test_reversed_and_refusals(self):
        cv = road_cv([[600, 100, 0], [300, 100, 0], [-300, 100, 0], [-600, 100, 0]])
        P = np.array(r6_track.lay_on_structures(cv, [ST])["points"])
        self.assertEqual(P[0, 0], 600.0)
        self.assertTrue(np.all(np.diff(P[:, 0]) < 0), "a reversed curve is laid reversed")
        self.assertTrue(r6_track.struct_spline_ok(P.tolist()))
        with self.assertRaises(ValueError):                # does not cross
            r6_track.lay_on_structures(road_cv([[-600, 100, 0], [-300, 100, 0], [-300, 100, 500]]), [ST])
        with self.assertRaises(ValueError):                # terrain-following roads cannot cross a deck
            r6_track.lay_on_structures(road_cv([[-600, 100, 0], [600, 100, 0]], terrain="follow"), [ST])
        with self.assertRaises(ValueError):                # a junction on the deck
            r6_track.lay_on_structures(road_cv([[-600, 100, 0], [0, 100, 0], [600, 100, 0]],
                                               junctions=[{"at": 1, "to": {"vanilla": "0", "end": "start"}}]), [ST])

    def test_sites_corridor_stops(self):
        os.makedirs(TMP, exist_ok=True)
        cv = r6_track.lay_on_structures(road_cv([[-600, 100, 0], [-300, 100, 0], [300, 100, 0], [600, 100, 0]]), [ST])
        cp, base, out = (os.path.join(TMP, n) for n in ("r.curve.json", "base_sites.json", "sites_out.json"))
        json.dump(cv, open(cp, "w"))
        json.dump({"cell": [1, 4], "sites": []}, open(base, "w"))
        quiet(r6_track.cmd_sites, base, out, [cp], {})
        cors = json.load(open(out))["corridors"]
        self.assertEqual([c["name"] for c in cors], ["r", "r#1"])
        for c in cors:
            x = np.array(c["points"])[:, 0]
            self.assertTrue(np.all(x <= -144 + 1e-6) or np.all(x >= 144 - 1e-6), "a corridor reaches over the deck")


def strait_build():
    from steps.context import Build
    return Build(jc3proj.Project(STRAIT), os.path.join(TMP, "strait_plan"), None, None, True)


class StepTests(unittest.TestCase):
    def test_sites_structures(self):
        from steps import bridges
        b = strait_build()
        es = bridges.entries(b)
        self.assertEqual(len(es), 1)
        self.assertEqual(es[0]["location"], b.folder + "strait_b1_bridge")
        st = bridges.sites(b)
        pads = [s for s in st if "y" in s]
        clamps = [s for s in st if "clamp" in s]
        self.assertEqual(len(pads), 2)
        self.assertEqual(len(clamps), len(es[0]["rec"]["pillars"]) + 2)        # + the two abutment feet (round 4)
        rec = es[0]["rec"]
        for s_ in pads:                     # round 4: level from 4 m inside the end origin, never past the abutment's front face
            self.assertAlmostEqual(s_["length"], rec["abutment"]["cap"] + bridges.APPROACH + bridges.PAD_INSET, delta=0.01)
            self.assertLessEqual(s_["blend"], rec["abutment"]["x"][1] - bridges.PAD_INSET - rec["abutment"]["x"][0])
        for s in pads:                      # round 6: each bank under its cap's outer-edge top (bank_y)
            self.assertAlmostEqual(s["y"], bridges.bank_y(es[0], s["name"][-1]), places=2)
        sts = bridges.structures(b)
        self.assertEqual(len(sts), 1)
        self.assertAlmostEqual(math.hypot(sts[0]["b"][0] - sts[0]["a"][0], sts[0]["b"][2] - sts[0]["a"][2]), es[0]["rec"]["span"],
                               delta=0.05)

    def test_issues_banks_off(self):
        from steps import bridges
        b = strait_build()
        for f in b.of("bridge"):
            f["props"] = dict(f["props"], banks="off", deck_y=1060.0)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            bridges.check(b)
        lines = [json.loads(l[len("@issue "):]) for l in buf.getvalue().splitlines() if l.startswith("@issue ")]
        self.assertTrue(lines, buf.getvalue())
        for d in lines:
            self.assertEqual(set(d), {"severity", "step", "entity", "pos", "msg"})
            self.assertEqual(d["step"], "bridges")
            self.assertEqual(d["entity"], "b1")
            self.assertTrue(isinstance(d["msg"], str) and d["msg"])
            if d["pos"] is not None:
                self.assertEqual(len(d["pos"]), 2)
                self.assertTrue(all(isinstance(v, float) for v in d["pos"]))
        self.assertTrue(any("pillar" in d["msg"] and "reach" in d["msg"] and d["pos"] for d in lines), "no pillar-window warning")


class RoundTwoTests(unittest.TestCase):
    """Review round 2 (tester-p1 F3 / F7 / issue lines): the road rules skip the deck, the end caps and 40 m approaches; a steep
    approach is a warning; the pillar warning matches the editor's red pin (40 m); road-rule lines name their road."""

    def test_bridge_stretch(self):
        import road_rules
        cv = r6_track.lay_on_structures(road_cv([[-600, 100, 0], [-300, 100, 0], [300, 100, 0], [600, 100, 0]]), [ST])
        D = np.array([[x, 100.0, 0.0] for x in (-250.0, -199.0, -170.0, -150.0, 0.0, 150.0, 199.0, 250.0)])
        self.assertEqual(road_rules.bridge_stretch(cv, D).tolist(), [False, True, True, True, True, True, True, False])
        self.assertFalse(road_rules.bridge_stretch(road_cv([[-600, 100, 0], [600, 100, 0]]), D).any())

    def test_steep_approach_and_pillar_wording(self):
        from steps import bridges
        b = strait_build()
        for f in b.of("bridge"):
            f["props"] = dict(f["props"], deck_y=1050.0)          # the banks' road points stay at 1104: 54 m above the deck road
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            bridges.check(b)
        lines = [json.loads(l[len("@issue "):]) for l in buf.getvalue().splitlines() if l.startswith("@issue ")]
        self.assertTrue(any("too steep to drive" in d["msg"] and d["severity"] == "warning" for d in lines), buf.getvalue())
        self.assertEqual(bridges.SHIFT_WARN, 40.0)                # = core/bridges.gd MAX_SHAPE_M (the red pin)
        self.assertTrue(all("cannot be met" not in d["msg"] for d in lines))

    def test_cap_joint_from_the_model(self):
        """Round 6 (G2 rounds 4 / 5: a dip, then a kerb-high step at end A): each cap's outer-edge top comes from its render model
        skinned with its own bones (bridge_town_06: A -0.515, B -0.282 below the deck; bone 1 pitches too, so its y translation
        alone was 0.37 m off); the road's cap point sits 3 cm under it and the bank 5 cm under the road; static ramps are 6 m."""
        from steps import bridges
        rec = bp.resolve_from("bridge_town_06")
        self.assertEqual(rec["cap_tops"], [-0.515, -0.282])
        self.assertEqual(rec["cap_lens"], [16.0, 16.0])
        self.assertEqual(bp.resolve_from("52x50_traintrack")["cap_lens"], [6.0, 6.0])
        b = strait_build()
        e = bridges.entries(b)[0]
        for side, k in (("a", 0), ("b", 1)):
            self.assertAlmostEqual(bridges.cap_top(e, side), e["deck_y"] + rec["cap_tops"][k], places=3)
            self.assertAlmostEqual(bridges.joint_gap(e, side, bridges.road_cap_y(e, side)), bridges.ROAD_SEAT, places=3)
            self.assertAlmostEqual(bridges.bank_y(e, side), bridges.road_cap_y(e, side) - bridges.BED, places=3)
        pads = {s_["name"]: s_ for s_ in bridges.sites(b) if "y" in s_}
        self.assertAlmostEqual(pads["b1_bank_a"]["y"], bridges.bank_y(e, "a"), places=2)
        st = bridges.structures(b)[0]
        self.assertEqual(st["cap_len"], [16.0, 16.0])
        cv = road_cv([[st["a"][0] - 400, st["cap_y"][0], 2048], [st["b"][0] + 400, st["cap_y"][1], 2048]])
        laid = r6_track.lay_on_structures(cv, [st])
        for _, side, dip, kink in r6_track.struct_profile(laid):
            self.assertLessEqual(dip, 0.05, side)
            self.assertLessEqual(kink, 0.06, side)
        self.assertGreater(bridges.joint_gap(e, "a", e["deck_y"] - 0.96), 0.4)      # round 5's bank at A: the kerb step
        self.assertLess(bridges.joint_gap(e, "a", e["deck_y"] - 0.4), -0.1)        # round 4's: the dip

    def test_rule_issue_entity(self):
        from steps import heightmap
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            heightmap.rule_issues("  ERROR: road bridge_road is not flat across at (-7903, 10551): ...\n"
                                  "  warning: road r2: rule VEG: 3 points (worst at (1.5, -2)) ...\n")
        got = [json.loads(l[len("@issue "):]) for l in buf.getvalue().splitlines()]
        self.assertEqual([(d["severity"], d["entity"], d["pos"]) for d in got],
                         [("error", "bridge_road", [-7903.0, 10551.0]), ("warning", "r2", [1.5, -2.0])])


SLOPE = os.path.join(WS, "build", "b1", "slope", "result.json")


@unittest.skipUnless(os.path.exists(SLOPE), "build/b1/slope_ui.py not run")
class SlopeUiTests(unittest.TestCase):
    """build/b1/slope_ui.py: the editor's own Create road over the deck (headless Godot) on the tester's sloping archipelago island,
    then a build: the road is graded, joins both bank roads at their ENDS, and the project builds (warnings only)."""

    @classmethod
    def setUpClass(cls):
        cls.r = json.load(open(SLOPE, encoding="utf-8"))

    def test_created_road(self):
        p = self.r["create_road"]["props"]
        self.assertEqual(p["terrain"], "graded")
        self.assertEqual(sorted((j["at"], j["to"]["road"], j["to"]["point"]) for j in p["junctions"]),
                         [("end", "road_2", "end"), ("start", "road", "start")])

    def test_builds(self):
        b2 = self.r["build2"]
        self.assertEqual(b2["rc"], 0, b2["tail"])
        self.assertFalse([d for d in b2["issues"] if d["severity"] == "error"])


STRAIT_NOW = os.path.join(WS, "build", "b1", "strait_now")


@unittest.skipUnless(os.path.exists(os.path.join(STRAIT_NOW, "manifest.json")), "build/b1/strait_now not built")
class StraitJointTests(unittest.TestCase):
    def test_joints(self):
        """Round 6: on the built strait (current code) the road and the ground meet both caps' model tops within 5 cm."""
        sys.path.insert(0, os.path.join(WS, "build", "b1"))
        import joint_check
        res = quiet(joint_check.check, STRAIT, STRAIT_NOW)
        self.assertEqual(len(res), 2)
        for r in res:
            self.assertTrue(r["ok"], r)


@unittest.skipUnless(os.path.exists(os.path.join(STRAIT_OUT, "manifest.json")), "build/b1/strait not built")
class StraitBuildTests(unittest.TestCase):
    def test_terrain(self):
        sites = json.load(open(os.path.join(STRAIT_OUT, "work", "heightmap", "sites.json")))["sites"]
        H = r6_track.HM(os.path.join(STRAIT_OUT, "work", "heightmap", "heightmap.npy"), (-16384.0, 0.0))
        for s in sites:
            a = math.radians(s["yaw"])
            u, v = np.meshgrid(np.linspace(-s["length"] / 2 + 1, s["length"] / 2 - 1, 9), np.linspace(-s["width"] / 2 + 1, s["width"] / 2 - 1, 7))
            xs, zs = s["x"] + u * math.cos(a) - v * math.sin(a), s["z"] + u * math.sin(a) + v * math.cos(a)
            h = H(xs, zs)
            if "clamp" in s:
                self.assertTrue(np.all(h >= s["clamp"][0] - 0.3) and np.all(h <= s["clamp"][1] + 0.3), (s["name"], h.min(), h.max()))
            elif s["name"].startswith("b1_bank"):
                self.assertLess(np.abs(h - s["y"]).max(), 0.3, s["name"])

    def test_road_and_graph(self):
        cv = json.load(open(os.path.join(STRAIT_OUT, "work", "heightmap", "road.curve.json")))
        self.assertTrue(cv.get("structures"))
        log = open(os.path.join(STRAIT_OUT, "work", "tracks", "r6_track.log"), encoding="utf-8", errors="replace").read()
        self.assertIn("CHECK OK", log)
        nets, _ = r6_track.resolve([cv])
        segs = r6_track.net_segments(cv, nets[0])
        s = cv["structures"][0]
        a, b = np.array(s["a"]), np.array(s["b"])
        holding = [k for k, (spl, _, _, _) in enumerate(segs)
                   if any(np.allclose(np.asarray(p, float), a, atol=0.01) for p in spl[1:-1])
                   and any(np.allclose(np.asarray(p, float), b, atol=0.01) for p in spl[1:-1])]
        self.assertEqual(len(holding), 1, "the deck is not inside one graph edge")

    def test_bridge_files(self):
        man = json.load(open(os.path.join(STRAIT_OUT, "manifest.json")))
        files = man["files"]
        loc = "locations/world_locations/jc3mod_strait/strait_b1_bridge"
        self.assertEqual(files[loc + ".nl"]["step"], "bridges")
        self.assertEqual(files[loc + ".fl"]["step"], "bridges")
        self.assertIn("global/landmarks_gen.blo", files)
        log = open(os.path.join(STRAIT_OUT, "work", "bridges", "bridge_place.log"), encoding="utf-8").read()
        self.assertIn("CHECK OK", log)


if __name__ == "__main__":
    unittest.main()
