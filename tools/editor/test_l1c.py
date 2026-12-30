"""L1c tests: build.py plan (sync_plan.py), objects.json (objects_map.py), the live install through build.py's merger path, and
game.py's TCP mode against the stub link server. Offline; stand-ins under build/l1c_test/ (never the real dropzone).

Run from workspace/:  python -m unittest tools.editor.test_l1c -v
Needs build/l1c_island (the island built with objects.json: `python tools/editor/build.py build projects/hm_island.jc3proj
--out build/l1c_island`); the scenario tests also build/l1c_s1..s3 (build/l1c_make.py + builds, docs/research/L1_live_link.md
§5d); missing builds skip those tests.
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools"))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import objects_map  # noqa: E402
import sync_plan  # noqa: E402

BASE = os.path.join(WS, "build", "l1c_test")
ISLAND = os.path.join(WS, "build", "l1c_island")
S = {k: os.path.join(WS, "build", "l1c_" + k) for k in ("s1", "s2", "s3")}
FOLDER = "locations/world_locations/jc3mod_island/"
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"
PROPS = FOLDER + "island_props"


def sha(b):
    return hashlib.sha1(b).hexdigest()


def make_build(d, files, steps=None):
    """A stand-in build dir: out/<files> + manifest.json."""
    if os.path.exists(d):
        shutil.rmtree(d)
    man = {"schema": 1, "project": "t", "checks": "passed", "files": {}}
    for rel, data in files.items():
        p = os.path.join(d, "out", *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(data)
        man["files"][rel] = {"sha1": sha(data), "size": len(data), "step": (steps or {}).get(rel, "x")}
    json.dump(man, open(os.path.join(d, "manifest.json"), "w"))
    return d


def island_index():
    """The location index of build/l1c_island, or a small made one with the same titles (the plan reads only its rows)."""
    p = os.path.join(ISLAND, "out", *INDEX.split("/"))
    if os.path.exists(p):
        with open(p, "rb") as f:
            return f.read()
    import objects_place as op
    import propfile
    rows = {}
    for i, name in enumerate(("island_props", "island_church", "island_church_fountain", "island_house_a")):
        c, r = [1000.0 + 300 * i, 1060.0, -500.0], [20.0 + i, 9.0, 15.0]
        rows["%08X" % (op.H(FOLDER + name) & 0xFFFFFFFF)] = {"values": {
            sync_plan.ROW_FILE: (3, FOLDER + name), sync_plan.ROW_POS: (5, c),
            sync_plan.ROW_MAX: (5, [x + y for x, y in zip(c, r)]), sync_plan.ROW_MIN: (5, [x - y for x, y in zip(c, r)]),
            sync_plan.ROW_NEAR: (2, 520.0), sync_plan.ROW_FAR: (2, 1020.0)}, "children": {}}
    return propfile.write_node({"values": {}, "children": rows})


def index_variant(fn):
    import propfile
    n = propfile.Reader(island_index()).node()
    n = {"values": n["values"], "children": dict(n["children"])}
    fn(n["children"])
    return propfile.write_node(n)


def key_of(children, title):
    return next(k for k, r in children.items() if sync_plan.row_title(r) == title)


def moved_row(row, d):
    import copy
    r = copy.deepcopy(row)
    for k in (sync_plan.ROW_POS, sync_plan.ROW_MAX, sync_plan.ROW_MIN):
        t, v = r["values"][k]
        r["values"][k] = (t, [a + b for a, b in zip(v, d)])
    return r


class Plan(unittest.TestCase):
    def dirs(self, a, b, sa=None, sb=None):
        base = os.path.join(BASE, "plan", self.id().split(".")[-1])
        return make_build(os.path.join(base, "old"), a, sa), make_build(os.path.join(base, "new"), b, sb)

    def cmds(self, doc, phase="reload"):
        return [c["cmd"] for c in doc["commands"] if c["phase"] == phase]


class TestPlanRules(Plan):
    def setUp(self):
        # hermetic: a running game with the link must not change the plans (every probe answers "no DLL" unless a test says otherwise)
        self._probes = (sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE, sync_plan.NAVRELOAD_PROBE)
        sync_plan.DLL_PROBE = lambda cmd: False
        sync_plan.RESTREAM_PROBE = lambda: False
        sync_plan.NAVRELOAD_PROBE = lambda: False

    def tearDown(self):
        sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE, sync_plan.NAVRELOAD_PROBE = self._probes

    def test_props_location_changed(self):
        o, n = self.dirs({PROPS + ".nl": b"A", "objects.json": b"{}"}, {PROPS + ".nl": b"B", "objects.json": b"{ }"})
        doc = sync_plan.plan(o, n)
        self.assertEqual(self.cmds(doc), ["reload locations " + PROPS])
        self.assertTrue(doc["commands"][0]["wait"])
        self.assertTrue(doc["live"])
        self.assertEqual(doc["restart"], [])
        self.assertEqual(doc["deferred"], [])

    def test_roads_that_left_the_build_lose_their_asphalt(self):
        roads = PROPS.rsplit("/", 1)[0] + "/island_roads"

        def objects(*oids, **other):
            ents = {"ent_%d" % i: {"kind": "road", "objects": [{"oid": o, "class": "CRoadObject"}]} for i, o in enumerate(oids)}
            return json.dumps({"entities": dict(ents, **other)}).encode()
        lamp = {"kind": "prop", "objects": [{"oid": "0000000000ff", "class": "CRigidObject"}]}
        doc = sync_plan.plan(*self.dirs({roads + ".nl": b"A", "objects.json": objects("00000000000a", "00000000000b", ent_l=lamp)},
                                        {roads + ".nl": b"B", "objects.json": objects("00000000000b", "00000000000c")}))
        self.assertEqual(self.cmds(doc), ["reload locations " + roads, "rl gone 00000000000a"], "after the reload: the road in its place is there first")
        self.assertTrue(doc["commands"][1]["optional"] and doc["live"], "an older mod in the running game does not stop the sync")
        doc = sync_plan.plan(*self.dirs({roads + ".nl": b"A", "objects.json": objects("00000000000a")}, {"objects.json": objects()}))
        self.assertEqual(self.cmds(doc)[-1], "rl gone 00000000000a", "the last road: its location is not reloaded")
        many = ["%012x" % (i + 1) for i in range(sync_plan.ROADS_PER_LINE + 1)]
        doc = sync_plan.plan(*self.dirs({"objects.json": objects(*many)}, {"objects.json": objects()}))
        self.assertEqual([len(c.split()) - 2 for c in self.cmds(doc)], [sync_plan.ROADS_PER_LINE, 1])
        doc = sync_plan.plan(*self.dirs({PROPS + ".nl": b"A"}, {PROPS + ".nl": b"B", "objects.json": objects("00000000000a")}))
        self.assertEqual(self.cmds(doc), ["reload locations " + PROPS], "an installed build without objects.json: nothing known")

    def test_global_maps_in_order(self):
        a = {"terrain/jc3/patches/patch_09_08_40.streampatch": b"1", "textures/landscape/horizon_3.ddsc": b"1",
             "terrain/global_heightfield.rawc": b"1", "global/roadgraph.roadgraphc": b"1",
             "climate/vegetation.vegetationinfo": b"1", "climate/terrainsystem.terrainsystemc": b"1"}
        o, n = self.dirs(a, {k: b"2" for k in a})
        old = sync_plan.DLL_PROBE
        try:
            sync_plan.DLL_PROBE = lambda cmd: True           # `world roads` needs a DLL that keeps the old graphs
            doc = sync_plan.plan(o, n)
        finally:
            sync_plan.DLL_PROBE = old
        self.assertEqual(self.cmds(doc), sync_plan.CMD_ORDER)
        self.assertTrue(doc["live"])

    def test_road_graph_needs_a_dll_that_keeps_the_old_graphs(self):
        # crash 2026-10-28: `world roads` (LoadGraphs) released the old graphs / train routes under live trains. Live only when the
        # running DLL answers `world roads status` (it keeps them alive); otherwise (also without a game) a restart.
        a = {"global/roadgraph.roadgraphc": b"1", "global/railroadgraph.roadgraphc": b"1"}
        b = {"global/roadgraph.roadgraphc": b"2", "global/railroadgraph.roadgraphc": b"1"}
        asked = []
        old = sync_plan.DLL_PROBE
        try:
            sync_plan.DLL_PROBE = lambda cmd: asked.append(cmd) or False
            doc = sync_plan.plan(*self.dirs(a, b))
            self.assertEqual([r["path"] for r in doc["restart"]], ["global/roadgraph.roadgraphc"])
            self.assertNotIn("world roads", self.cmds(doc))
            self.assertEqual(asked, ["roads"])
            sync_plan.DLL_PROBE = lambda cmd: True
            doc = sync_plan.plan(*self.dirs(a, b))               # rails in the project, a DLL that keeps the old graphs: live
            self.assertEqual(doc["restart"], [])
            self.assertEqual(self.cmds(doc), ["world roads"])
        finally:
            sync_plan.DLL_PROBE = old

    def test_navtiles_and_locations_together_stay_live(self):
        # crash research 2026-10-28: the unload crash came from retagging several tiles at once (a tile loaded twice), not from the
        # location reload before it; with the sequential `navreload` both are live in one plan
        a = {PROPS + ".nl": b"A", "ai/tiles/33_54.navmeshc": b"1", "ai/tiles/34_54.navmeshc": b"1"}
        b = {PROPS + ".nl": b"B", "ai/tiles/33_54.navmeshc": b"2", "ai/tiles/34_54.navmeshc": b"2"}
        old = sync_plan.NAVRELOAD_PROBE
        try:
            sync_plan.NAVRELOAD_PROBE = lambda: True
            doc = sync_plan.plan(*self.dirs(a, b))
            self.assertEqual(doc["restart"], [])
            self.assertEqual(self.cmds(doc), ["reload locations " + PROPS, "navreload 33 54 34 54"])
            sync_plan.NAVRELOAD_PROBE = lambda: False        # a DLL without the sequential reload: the tiles stay manual
            doc = sync_plan.plan(*self.dirs(a, b))
            self.assertEqual(self.cmds(doc), ["reload locations " + PROPS])
            self.assertEqual(len(doc["manual"]), 2)
        finally:
            sync_plan.NAVRELOAD_PROBE = old

    def test_restart_kinds(self):
        a = {"global/revolution.revolutionc": b"1", "global/revolution.stringlookup": b"1", "global/jc3mod_regions.bl": b"1",
             "global/rails.blo": b"1", "global/railroadgraph.roadgraphc": b"1", "global/routes.routec": b"1",
             "terrain/water_gerstner_mod.rawc": b"1", "terrain/nv_water_cull_mask.rawc": b"1", "textures/water/water_mod.ddsc": b"1",
             "global/hm_island_water.bl": b"1", "sound/x.bnk": b"1",
             FOLDER + "island_sea_lanes.nl": b"1"}
        o, n = self.dirs(a, {k: b"2" for k in a})
        doc = sync_plan.plan(o, n)
        self.assertEqual(sorted(r["path"] for r in doc["restart"]), sorted(a))
        self.assertFalse(doc["live"])
        self.assertTrue(doc["restart_needed"])
        self.assertIn("revolution", next(r["reason"] for r in doc["restart"] if r["path"].endswith("revolutionc")))
        self.assertIn("untested", next(r["reason"] for r in doc["restart"] if r["path"] == "sound/x.bnk"))

    def test_top_level_assets(self):
        o, n = self.dirs({"models/jc3mod/collision/a_col.pfxc": b"1", "models/jc3mod/collision/old_col.pfxc": b"1"},
                         {"models/jc3mod/collision/a_col.pfxc": b"2", "models/jc3mod/collision/new_col.pfxc": b"1"})
        doc = sync_plan.plan(o, n)
        self.assertEqual([r["path"] for r in doc["restart"]], ["models/jc3mod/collision/a_col.pfxc"])
        self.assertIn("resource cache", doc["restart"][0]["reason"])
        self.assertEqual(doc["deferred"], ["models/jc3mod/collision/old_col.pfxc"])
        act = {c["path"]: c["action"] for c in doc["changed"]}
        self.assertEqual(act["models/jc3mod/collision/new_col.pfxc"], "with its location")

    def test_landmarks_and_navmesh(self):
        a = {"global/landmarks_gen.blo": b"1", "global/landmarks_gen.bl.toc": b"1", "ai/tiles/10_40.navmeshc": b"1",
             "models/landmarks/jc3mod/v1/house_landmark.lod": b"1"}
        b = dict(a, **{"global/landmarks_gen.blo": b"2", "global/landmarks_gen.bl.toc": b"2", "ai/tiles/10_40.navmeshc": b"2",
                       "models/landmarks/jc3mod/v1/new_landmark.lod": b"1"})
        doc = sync_plan.plan(*self.dirs(a, b))
        # g-dll (in-game 2026-10-22): the DLL re-queues the flagged global, so landmarks reload live again (+ locreset, harmless)
        self.assertEqual(self.cmds(doc), ["reload locations global/landmarks_gen", "world locreset"])
        self.assertEqual(doc["restart"], [])
        self.assertEqual(doc["later"], [])
        act = {c["path"]: c["action"] for c in doc["changed"]}
        self.assertEqual(act["models/landmarks/jc3mod/v1/new_landmark.lod"], "with the landmarks")
        self.assertEqual([m["path"] for m in doc["manual"]], ["ai/tiles/10_40.navmeshc"])
        self.assertTrue(doc["live"])

    def test_pda_is_later(self):
        """H2: PDA map tiles apply at the next start (no restart prompt); water maps stay restart."""
        a = {"textures/ui/zoom3/162.ddsc": b"1", "textures/ui/world_map.ddsc": b"1", "terrain/water_gerstner_mod.rawc": b"1"}
        doc = sync_plan.plan(*self.dirs(a, {"textures/ui/zoom3/162.ddsc": b"2", "textures/ui/world_map.ddsc": b"2",
                                            "terrain/water_gerstner_mod.rawc": b"1"}))
        self.assertEqual(doc["restart"], [])
        self.assertTrue(doc["live"])
        self.assertEqual(doc["later"], ["textures/ui/world_map.ddsc", "textures/ui/zoom3/162.ddsc"])
        self.assertTrue(any("PDA" in n for n in doc["notes"]))
        doc = sync_plan.plan(*self.dirs(a, dict(a, **{"terrain/water_gerstner_mod.rawc": b"2"})))
        self.assertEqual([r["path"] for r in doc["restart"]], ["terrain/water_gerstner_mod.rawc"])

    def test_wave_maps(self):
        """The ocean's wave maps reload live when the running mod has `world water` (one command for the four files), else a restart says why."""
        a = {p: b"1" for p in ("textures/water/water_mod.ddsc", "terrain/water_nvwaveworks_mod.rawc", "terrain/water_gerstner_mod.rawc",
                               "terrain/nv_water_cull_mask.rawc")}
        b = {p: b"2" for p in a}
        doc = sync_plan.plan(*self.dirs(a, b))
        self.assertEqual({r["path"] for r in doc["restart"]}, set(a))
        self.assertTrue(all("world water" in r["reason"] for r in doc["restart"]))
        asked = []
        sync_plan.DLL_PROBE = lambda cmd: asked.append(cmd) or True
        doc = sync_plan.plan(*self.dirs(a, b))
        self.assertEqual((self.cmds(doc), doc["restart"], asked), (["world water"], [], ["water"]))
        self.assertEqual(sorted(doc["commands"][0]["why"]), sorted(a))
        a["x.txt"] = b"1"
        doc = sync_plan.plan(*self.dirs(a, {"x.txt": b"1"}))        # an edit of vanilla land undone: vanilla's copies are back first
        self.assertEqual([(c["cmd"], c["phase"]) for c in doc["commands"]], [("world water", "after_finish")])

    def test_patches_shown_live(self):
        """--live-files: a finished patch the game shows is not re-streamed; one that differs, or has gone, is; the game forgets the others it keeps."""
        import hashlib
        p = ["terrain/jc3/patches/patch_09_1%d_40.streampatch" % i for i in range(3)]
        a, b = {f: b"1" for f in p}, {p[0]: b"2", p[1]: b"3", p[2]: b"1"}
        sha = lambda v: hashlib.sha1(v).hexdigest()                 # noqa: E731
        sync_plan.RESTREAM_PROBE = lambda: True
        doc = sync_plan.plan(*self.dirs(a, b), live={p[0]: sha(b"2"), p[1]: sha(b"x")}, patches_kept=True)
        self.assertEqual({c["path"]: c["action"] for c in doc["changed"] if c["path"] == p[0]}, {p[0]: "shown live"})
        cmds = self.cmds(doc)
        self.assertEqual(cmds[0], "s3d bake clear")
        self.assertEqual([c for c in cmds[1:] if "restream" in c], ["lt restream 9 11 40"], cmds)
        doc = sync_plan.plan(*self.dirs(a, {p[0]: b"2", p[1]: b"1", p[2]: b"1"}), live={p[0]: sha(b"2")}, patches_kept=True)
        self.assertEqual(self.cmds(doc), ["s3d bake clear"])        # (every changed patch stands on screen: nothing blinks)

    def test_substring_note(self):
        a = {FOLDER + "island_church.nl": b"1", FOLDER + "island_church_fountain.nl": b"1"}
        doc = sync_plan.plan(*self.dirs(a, dict(a, **{FOLDER + "island_church.nl": b"2"})))
        self.assertEqual(self.cmds(doc), ["reload locations " + FOLDER + "island_church"])
        self.assertTrue(any("island_church_fountain" in x for x in doc["notes"]))

    def test_jsonl(self):
        a = {PROPS + ".nl": b"1", "global/revolution.revolutionc": b"1", "models/x/y.lod": b"1", FOLDER + "gone.nl": b"1"}
        doc = sync_plan.plan(*self.dirs(a, {PROPS + ".nl": b"2", "global/revolution.revolutionc": b"2"}))
        lines = [json.loads(x) for x in sync_plan.jsonl(doc)]
        self.assertEqual(lines[0], {"cmd": "world locenable %s 0" % (FOLDER + "gone"), "phase": "reload"},
                         "a location whose every bundle left the build is unloaded first")
        self.assertEqual(lines[1], {"cmd": "reload locations " + PROPS, "phase": "reload", "wait": True})
        self.assertEqual(lines[2], {"restart": ["global/revolution.revolutionc"]})
        self.assertEqual(lines[3], {"deferred": [FOLDER + "gone.nl", "models/x/y.lod"]})

    def test_old_side_folder_without_manifest(self):
        """The published mod folder special-mods/<project>/ (what is installed) as the old side."""
        o, n = self.dirs({PROPS + ".nl": b"A"}, {PROPS + ".nl": b"B", FOLDER + "new.nl": b"N"})
        folder = os.path.join(os.path.dirname(o), "published")
        shutil.copytree(os.path.join(o, "out"), folder, dirs_exist_ok=True)
        open(os.path.join(folder, "mod.json"), "w").write("{}")
        doc = sync_plan.plan(folder, n)
        self.assertEqual(sorted(c["path"] for c in doc["changed"]), sorted([FOLDER + "new.nl", PROPS + ".nl"]))
        self.assertEqual(self.cmds(doc), ["reload locations %s %s" % (PROPS, FOLDER + "new")])   # no index here: reloaded


class TestPlanIndex(Plan):
    def test_new_location_locadd(self):
        old_ix = island_index()

        def add(ch):
            import copy
            r = copy.deepcopy(ch[key_of(ch, PROPS)])
            r["values"][sync_plan.ROW_FILE] = (3, FOLDER + "island_new")
            ch["DEADBEEF"] = r
        new_ix = index_variant(add)
        o, n = self.dirs({INDEX: old_ix}, {INDEX: new_ix, FOLDER + "island_new.nl": b"N"})
        doc = sync_plan.plan(o, n)
        c = [x for x in doc["commands"] if x["cmd"].startswith("world locadd ")]
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["why"], [FOLDER + "island_new"])
        path = c[0]["cmd"][len("world locadd "):]
        self.assertTrue(os.path.isabs(path) and os.path.exists(path))
        _, rows = sync_plan.index_rows(open(path, "rb").read())
        self.assertEqual([sync_plan.row_title(r) for r in rows.values()], [FOLDER + "island_new"])
        self.assertFalse(any(x["cmd"].startswith("reload locations") for x in doc["commands"]),
                         "a new location is not in the live index yet: locadd loads it, no reload")
        self.assertTrue(doc["live"])

    def test_removed_location_locenable_and_deferred(self):
        old_ix = island_index()
        new_ix = index_variant(lambda ch: ch.pop(key_of(ch, PROPS)))
        o, n = self.dirs({INDEX: old_ix, PROPS + ".nl": b"P"}, {INDEX: new_ix})
        doc = sync_plan.plan(o, n)
        self.assertEqual(self.cmds(doc), ["world locenable %s 0" % PROPS])
        self.assertEqual(doc["deferred"], [PROPS + ".nl"])
        self.assertTrue(doc["live"])

    def test_row_moved(self):
        old_ix = island_index()
        far = index_variant(lambda ch: ch.__setitem__(key_of(ch, PROPS), moved_row(ch[key_of(ch, PROPS)], [100, 0, -40])))
        near = index_variant(lambda ch: ch.__setitem__(key_of(ch, PROPS), moved_row(ch[key_of(ch, PROPS)], [3, 0, 0])))
        doc = sync_plan.plan(*self.dirs({INDEX: old_ix}, {INDEX: far}))
        self.assertEqual(self.cmds(doc), ["world locmove %s 100.000 0.000 -40.000" % PROPS])
        doc = sync_plan.plan(*self.dirs({INDEX: old_ix}, {INDEX: near}))
        self.assertEqual(self.cmds(doc), [])
        self.assertTrue(any("keeps the old row" in x for x in doc["notes"]))

    def test_changed_row_is_sent_whole(self):
        """Any change of a row reaches the game, however small: the engine culls the location by the row's box."""
        import copy
        old_ix = island_index()

        def turned(ch):                              # turned on the spot: the centre stays, the box changes
            r = copy.deepcopy(ch[key_of(ch, PROPS)])
            for k, s in ((sync_plan.ROW_MIN, -1), (sync_plan.ROW_MAX, 1)):
                t, v = r["values"][k]
                r["values"][k] = (t, [v[0] + s * 4.0, v[1], v[2] - s * 4.0])
            ch[key_of(ch, PROPS)] = r

        def farther(ch):
            r = copy.deepcopy(ch[key_of(ch, PROPS)])
            r["values"][sync_plan.ROW_NEAR], r["values"][sync_plan.ROW_FAR] = (2, 700.0), (2, 1300.0)
            ch[key_of(ch, PROPS)] = r

        up = lambda ch: ch.__setitem__(key_of(ch, PROPS), moved_row(ch[key_of(ch, PROPS)], [0, 3, 0]))
        old = sync_plan.DLL_PROBE
        try:
            sync_plan.DLL_PROBE = lambda cmd: cmd == "locbox"
            for fn, tail in ((up, "0.00 0.00"), (turned, "0.00 0.00"), (farther, "700.00 1300.00")):
                ix = index_variant(fn)
                doc = sync_plan.plan(*self.dirs({INDEX: old_ix, PROPS + ".nl": b"P"}, {INDEX: ix, PROPS + ".nl": b"Q"}))
                _, rows = sync_plan.index_rows(ix)
                r = rows[key_of(rows, PROPS)]
                box = sync_plan.row_vec(r, sync_plan.ROW_MIN) + sync_plan.row_vec(r, sync_plan.ROW_MAX)
                self.assertEqual(self.cmds(doc)[0], "world locbox %s %s %s" % (PROPS, " ".join("%.2f" % v for v in box), tail))
                self.assertTrue(self.cmds(doc)[1].startswith("reload locations " + PROPS), "the row first, then what is loaded with it")
                self.assertFalse(any("keeps the old row" in x for x in doc["notes"]))
        finally:
            sync_plan.DLL_PROBE = old

    def test_ambiguous_title_refused(self):
        old_ix = island_index()
        church = FOLDER + "island_church"
        new_ix = index_variant(lambda ch: ch.pop(key_of(ch, church)))
        doc = sync_plan.plan(*self.dirs({INDEX: old_ix}, {INDEX: new_ix}))
        self.assertFalse(any("locenable" in c for c in self.cmds(doc)), "island_church would also match the fountain")
        self.assertTrue(doc["restart_needed"])

    def test_old_index_unknown(self):
        near = index_variant(lambda ch: ch.__setitem__(key_of(ch, PROPS), moved_row(ch[key_of(ch, PROPS)], [3, 0, 0])))
        o, n = self.dirs({INDEX: island_index()}, {INDEX: near})
        os.remove(os.path.join(o, "out", *INDEX.split("/")))          # old build rebuilt in place: its files are gone
        doc = sync_plan.plan(o, n)
        self.assertTrue(doc["restart_needed"])
        self.assertIn("not available", doc["restart"][0]["reason"])


class TestPlanBaseEdits(Plan):
    def doc(self, *edits):
        return json.dumps({"format": "jc3-base-edit", "version": 1, "edits": list(edits)}).encode()

    def test_targets(self):
        A = "locations/world_locations/51x49/51x49_house"
        B = "locations/world_locations/50x53/50x53_farm"
        C = "locations/world_locations/48x41/48x41_ridge"
        old = self.doc({"target": A + ":22c44c0a93ed", "op": "move", "offset": [0, 0, 1]},
                       {"target": C + ":mdicfl:3", "op": "delete"})
        new = self.doc({"target": A + ":22c44c0a93ed", "op": "move", "offset": [0, 0, 2]},
                       {"target": B + ".nl:aaaaaaaaaaaa", "op": "delete"}, {"target": "0x7EC007B3:aaaaaaaaaaaa", "op": "delete"})
        doc = sync_plan.plan(*self.dirs({"base_edit.json": old}, {"base_edit.json": new}))
        self.assertEqual(self.cmds(doc), ["reload locations %s %s" % (B, A)])
        self.assertEqual(self.cmds(doc, "after_finish"), ["reload locations " + C])
        self.assertTrue(any("key-form" in r["reason"] for r in doc["restart"]))


class TestObjectsMap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.exists(os.path.join(ISLAND, "out", objects_map.FILE)):
            raise unittest.SkipTest("needs build/l1c_island")
        cls.doc = objects_map.load(ISLAND)
        sys.path.insert(0, os.path.join(WS, "tools", "editor"))
        from steps.context import jp
        cls.proj = jp.Project(os.path.join(WS, "projects", "hm_island.jc3proj"))
        cls.flat = jp.flatten(cls.proj)

    def test_every_entity(self):
        kinds = ("prop", "light", "static", "building", "road")
        want = {f["id"] for f in self.flat if f["kind"] in kinds}
        self.assertEqual(set(self.doc["entities"]), want)
        self.assertEqual(self.doc["format"], "jc3-objects")

    def test_prop_ids_follow_objects_place(self):
        """oid >> 16 = hashlittle("<loc> <i> <asset> node 0") (relink / set_ids, the index-based id); lights "<loc> <i> light"."""
        count = {}
        for f in self.flat:
            if f["kind"] not in ("prop", "light"):
                continue
            e = self.doc["entities"][f["id"]]
            i = count.get(e["location"], 0)
            count[e["location"]] = i + 1
            self.assertEqual(e["index"], i)
            asset = f["props"].get("asset")
            if f["props"].get("new_model"):                        # a scaled copy: the generated .lod path
                asset = f["props"]["new_model"]["path"] + ".lod"
            tag = "%s %d %s" % (e["location"], i, asset if f["kind"] == "prop" else "light")
            self.assertEqual(int(e["oid"], 16) >> 16, objects_map.H(tag + " node 0"), f["name"])
            self.assertEqual(e["target"], "%s:%s" % (e["location"], e["oid"]))
            self.assertEqual(self.doc["by_oid"][e["oid"]], f["id"])

    def test_oids_unique_and_parts(self):
        seen = []
        for e in self.doc["entities"].values():
            for o in [e] + e.get("parts", []) + e.get("objects", []):
                seen += [x for x in [o.get("oid")] + o.get("nested", []) if x]
        self.assertEqual(len(seen), len(set(seen)))
        sl = self.doc["entities"]["ent_f06515e09696"]                 # street light "with": "group": the whole prefab
        self.assertGreaterEqual(len(sl["parts"]), 5)

    def test_statics_and_buildings(self):
        st = [e for e in self.doc["entities"].values() if e["kind"] == "static"]
        self.assertEqual(sorted(e["target"].rsplit(":", 2)[1:] for e in st), [["mdicfl", "0"], ["mdicfl", "1"], ["mdicfl", "2"]])
        self.assertTrue(all(e["model"].endswith("archway_01.lod") for e in st))
        house = self.doc["entities"]["ent_59872228e2fe"]
        self.assertEqual(house["location"], FOLDER + "island_house_a")
        self.assertGreater(house["statics"]["mdicfl"], 0)
        self.assertTrue(all(o["oid"] for o in house["objects"]))

    def test_manifest_and_merger_ignore(self):
        man = json.load(open(os.path.join(ISLAND, "manifest.json")))
        self.assertEqual(man["files"]["objects.json"]["step"], "objects")
        from modmerge import core
        self.assertTrue(core._top_ignored("objects.json", []), "not a game file: the merger never installs it")
        ref = os.path.join(WS, "build", "verify_m", "manifest.json")
        if os.path.exists(ref):
            a = json.load(open(ref))["files"]
            b = {k: v for k, v in man["files"].items() if k != "objects.json"}
            self.assertEqual({k: v["sha1"] for k, v in a.items()}, {k: v["sha1"] for k, v in b.items()},
                             "defaults byte-identical to verify_m apart from objects.json")


def need_scenario():
    for d in [ISLAND] + list(S.values()):
        if not os.path.exists(os.path.join(d, "manifest.json")):
            raise unittest.SkipTest("needs build/l1c_island and build/l1c_s1..s3 (build/l1c_make.py + builds)")


class TestScenarioPlans(Plan):
    @classmethod
    def setUpClass(cls):
        need_scenario()

    def test_s1_moves(self):
        doc = sync_plan.plan(ISLAND, S["s1"], os.path.join(BASE, "scen_locadd"))
        reload = " ".join(self.cmds(doc))
        self.assertIn(PROPS, reload)
        self.assertIn(FOLDER + "island_house_a", reload)
        self.assertTrue(any(c.startswith("world locadd ") for c in self.cmds(doc)))
        self.assertIn("reload terrain", self.cmds(doc))
        e = doc["entities"]
        self.assertIn("ent_ddf9c9126549", e["changed"])          # container moved
        self.assertIn("ent_93ef37f06145", e["oid_changed"])      # boulder: new location
        self.assertNotIn(FOLDER + "island_l1c", reload)          # not in the live index yet: locadd

    def test_s2_deletes(self):
        doc = sync_plan.plan(S["s1"], S["s2"])
        self.assertIn("world locenable %s 0" % (FOLDER + "island_l1c"), self.cmds(doc))
        self.assertIn(FOLDER + "island_l1c.nl", doc["deferred"])
        self.assertEqual(sorted(doc["entities"]["removed"]), ["ent_93ef37f06145", "ent_ddf9c9126549"])
        self.assertTrue(doc["live"], doc["restart"])

    def test_s3_restart(self):
        doc = sync_plan.plan(S["s2"], S["s3"])
        self.assertTrue(doc["restart_needed"])
        self.assertTrue(all("revolution" in r["reason"] or "regions" in r["reason"] for r in doc["restart"]), doc["restart"])


class TestScenarioLiveInstall(unittest.TestCase):
    """build.py's install path (mergeinstall) with live=True into a stand-in dropzone: island -> s1 -> s2 (deferred deletes,
    finish) -> s3 (restart case, dropzone still consistent) -> rollback."""

    @classmethod
    def setUpClass(cls):
        need_scenario()

    def test_sequence(self):
        import mergeinstall
        from modmerge import core, install as inst
        root = os.path.join(BASE, "scen_root")
        if os.path.exists(root):
            shutil.rmtree(root)
        dz = os.path.join(root, "dropzone")
        os.makedirs(dz)
        q = lambda *a: None  # noqa: E731
        kw = dict(dz=dz, vanilla_db="none", log=q)

        def game_files(d):
            return {k: v["sha1"] for k, v in json.load(open(os.path.join(d, "manifest.json")))["files"].items()
                    if k not in ("objects.json", "base_edit.json")}

        def dz_files():
            out = {}
            for d, _, fs in os.walk(dz):
                for f in fs:
                    p = os.path.join(d, f)
                    out[os.path.relpath(p, dz).replace("\\", "/")] = hashlib.sha1(open(p, "rb").read()).hexdigest()
            return out
        lay = mergeinstall.layout(dz=dz)
        mergeinstall.install(ISLAND, **kw)
        self.assertEqual(dz_files(), game_files(ISLAND))
        res = {}
        mergeinstall.install(S["s1"], live=True, result=res, **kw)
        self.assertEqual(dz_files(), game_files(S["s1"]))
        self.assertEqual(res["deferred"], [])
        plan = sync_plan.plan(S["s1"], S["s2"])
        res = {}
        mergeinstall.install(S["s2"], live=True, result=res, **kw)
        self.assertEqual(sorted(res["deferred"]), sorted(plan["deferred"]), "install defers exactly the plan's deletes")
        self.assertEqual(set(dz_files()), set(game_files(S["s2"])) | set(plan["deferred"]))
        self.assertEqual(inst.status(lay, log=q), 0)
        mergeinstall.finish_live(dz=dz, log=q)
        self.assertEqual(dz_files(), game_files(S["s2"]))
        mergeinstall.install(S["s3"], live=True, **kw)
        self.assertEqual(dz_files(), game_files(S["s3"]), "restart case: the live install still writes a consistent dropzone")
        self.assertEqual(inst.status(lay, log=q), 0)
        inst.rollback(lay, log=q, live=True)
        self.assertEqual(dz_files(), game_files(S["s2"]))
        self.assertFalse(any(k.endswith(".mmtmp") for k in dz_files()))
        del core


class TestGamePyTcp(unittest.TestCase):
    """JC3MOD_LINK=tcp: game.py's commands over game_link against build/mod/editor_link_test.exe --serve (stub)."""

    def test_commands(self):
        exe = os.path.join(WS, "build", "mod", "editor_link_test.exe")
        if not os.path.exists(exe):
            self.skipTest("needs build/mod/editor_link_test.exe (tools\\build-mod.cmd)")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        srv = subprocess.Popen([exe, "--serve", str(port), "tok"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        lf = os.path.join(BASE, "link.json")
        os.makedirs(BASE, exist_ok=True)
        json.dump({"port": port, "token": "tok", "pid": 1}, open(lf, "w"))
        env = dict(os.environ)
        os.environ.update(JC3MOD_LINK="tcp", JC3MOD_LINK_FILE=lf)
        import game
        try:
            srv.stdout.readline()

            def run(*argv):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = game.main(list(argv))
                return rc, [json.loads(x) for x in buf.getvalue().splitlines() if x.startswith("{")]
            rc, out = run("status")
            self.assertEqual(rc, 0)
            self.assertEqual(out[0]["pos"], [1, 2, 3])
            rc, out = run("cam", "look", "0", "10", "0", "0", "0", "-10", "50")
            self.assertEqual((rc, out[0]["ok"]), (0, True))                      # the stub answers `cam fixed` with ok only
            rc, out = run("send", "cam", "target", "1", "2", "3")
            self.assertEqual(out[0]["echo"], "cam target 1 2 3")
            rc, out = run("send", "world", "ghf")
            self.assertEqual(out[0]["echo"], "world ghf")
            rc, out = run("god", "on")
            self.assertEqual((rc, out[0]["echo"]), (0, "god on"))
            self.assertIsNotNone(game._link[0], "one session reused across commands")
        finally:
            if game._link[0]:
                game._link[0].close()
                game._link[0] = None
            os.environ.clear()
            os.environ.update(env)
            srv.stdin.close()
            try:
                srv.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()

    def test_unreachable(self):
        lf = os.path.join(BASE, "dead_link.json")
        os.makedirs(BASE, exist_ok=True)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        json.dump({"port": port, "token": "x", "pid": 1}, open(lf, "w"))
        env = dict(os.environ)
        os.environ.update(JC3MOD_LINK="tcp", JC3MOD_LINK_FILE=lf)
        import game
        try:
            with self.assertRaises(game.Unreachable):
                game.send("status", timeout=0.5)
        finally:
            os.environ.clear()
            os.environ.update(env)


LS_TMP = os.path.join(WS, "build", "ls_test")
LS_PROJ = os.path.join(WS, "projects", "hm_island.jc3proj")  # copied, never written
LS_PROP, LS_STATIC, LS_BUILDING = "ent_b068798508e1", "ent_dc182faac504", "ent_732736a385a2"


@unittest.skipUnless(os.environ.get("JC3_SLOW") == "1", "build round trip (~3 min + 3 rebuilds): set JC3_SLOW=1")
class TestLiveSyncGuard(unittest.TestCase):
    """LS (roadmap §2.5): the sync plans of the commonest edits stay live. A copy of hm_island is built once; then one prop, one
    static and one building are moved 5 m, each rebuilt into the same out dir and planned against the build before it. A prop or
    a static move: live, no restart, only location reloads. A building move: a restart only for landmarks."""

    @classmethod
    def setUpClass(cls):
        shutil.rmtree(LS_TMP, ignore_errors=True)
        os.makedirs(LS_TMP)
        cls.proj = os.path.join(LS_TMP, "hm_island.jc3proj")
        shutil.copytree(LS_PROJ, cls.proj)
        cls.out = os.path.join(LS_TMP, "out")
        cls.build()

    @classmethod
    def build(cls):
        r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "build", cls.proj, "--out", cls.out],
                           capture_output=True, text=True, cwd=WS)
        if r.returncode != 0:
            raise AssertionError(r.stdout[-2000:] + r.stderr[-1000:])

    def move(self, tag, eid, d=(5.0, 0.0, 0.0)):
        prev = os.path.join(LS_TMP, "prev_" + tag)
        shutil.rmtree(prev, ignore_errors=True)
        shutil.copytree(os.path.join(self.out, "out"), os.path.join(prev, "out"))
        shutil.copy(os.path.join(self.out, "manifest.json"), prev)
        p = None
        for dp, _, fs in os.walk(os.path.join(self.proj, "layers")):
            if "entities.json" in fs:
                doc = json.load(open(os.path.join(dp, "entities.json"), encoding="utf-8"))
                if any(e["id"] == eid for e in doc["entities"]):
                    p = os.path.join(dp, "entities.json")
                    break
        self.assertIsNotNone(p, eid)
        for e in doc["entities"]:
            if e["id"] == eid:
                e["pos"] = [a + b for a, b in zip(e["pos"], d)]
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(doc, f, indent=2)
        self.build()
        plan = sync_plan.plan(prev, self.out)
        with open(os.path.join(LS_TMP, "plans.txt"), "a", encoding="utf-8") as f:
            f.write("%s: live %s, commands %s, restart %s, later %s, manual %s\n" % (
                tag, plan["live"], [c["cmd"] for c in plan["commands"]], sorted({r["path"] for r in plan["restart"]}),
                plan.get("later"), [m["path"] for m in plan.get("manual", [])]))
        return plan

    def assert_location_reloads_only(self, plan):
        self.assertTrue(plan["live"], plan["restart"])
        self.assertEqual(plan["restart"], [])
        cmds = [c["cmd"] for c in plan["commands"]]
        self.assertTrue(cmds, "something to reload")
        self.assertTrue(all(c.startswith("reload locations ") for c in cmds), cmds)

    def test_1_prop_move(self):
        self.assert_location_reloads_only(self.move("prop", LS_PROP))

    def test_2_static_move(self):
        self.assert_location_reloads_only(self.move("static", LS_STATIC))

    def test_3_building_move(self):
        plan = self.move("building", LS_BUILDING)
        restart = sorted({r["path"] for r in plan["restart"]})
        self.assertTrue(all("landmark" in p for p in restart), restart)   # only a changed landmark model at the same path


if __name__ == "__main__":
    unittest.main()
