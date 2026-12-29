"""RL-4 / RL-7 tests: the live road material (RL-4) and the road graph fast path (RL-7). docs/research/RL_roads_live.md §2, §3.5, §3.5a.
From workspace/:  python -m unittest tools.editor.test_rl47 -v

Data (each part skipped when missing; read only, scratch in build/rl47/test_*):
- RL-4 needs a build with the saved LOD 9 terrain pass (work/terrain/gen_*.args.json, LT-5): Europe build/europe65_final; the island
  build/hm_island when it has the pass, else build/rl47/island (`build.py build projects/hm_island.jc3proj --out build/rl47/island`).
  The "rebuild" of an edit is the builder's own tools on the worker's live curves: `r6_track.py sites` (the heightmap step's corridor
  writer) and `terrain_gen.py` with the build's own LOD 9 pass on those sites (`--only` the patches), whose files hold the duplex the
  game would load. As in the live path the generator's ground is the build's heightmap (only the corridors changed).
- RL-7 needs the installed graphs (build/hm_island, build/europe65_final: out/global/roadgraph.roadgraphc).
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zlib

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import lt_ground  # noqa: E402
import lt_live  # noqa: E402
import test_rl23 as T  # noqa: E402

SCRATCH = os.path.join(WS, "build", "rl47")
EUROPE = T.EUROPE
HAVE_EUROPE_PASS = T.HAVE_EUROPE and lt_ground.pass_argv(EUROPE) is not None


def island_with_pass():
    """An island build with its baked ground, its LOD 9 pass and a manifest (a build that finished; build/hm_island has none since rl5 §8.1)."""
    for b in (T.ISLAND, os.path.join(SCRATCH, "island")):
        if (os.path.exists(os.path.join(b, "work", "heightmap", "pads.npy")) and lt_ground.pass_argv(b) is not None
                and os.path.exists(os.path.join(b, "manifest.json"))):
            return b
    return None


ISLAND = island_with_pass()


def read_json(p):
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def duplex(path, px, pz):
    """The LOD 9 TerrainMaterialDuplexTexture of a patch file, as u32 [h, w]."""
    import terrain_gen_vanilla as tgv
    with open(path, "rb") as fh:
        dec = tgv.Decoded.from_bytes(9, px, pz, fh.read())
    t = dec.tp["TerrainMaterialDuplexTexture"]
    return np.frombuffer(zlib.decompress(t["Data"].data), "<u4").reshape(t["Height"], t["Width"])


class Units(unittest.TestCase):
    def test_overrides(self):
        argv = ["OUT", "0", "0", "--lods", "9", "--sites", "S", "--paint", "P", "--jobs", "14", "--cache", "C", "--report", "R", "--only", "1_2"]
        self.assertEqual(lt_ground.with_overrides(argv, {}), ["OUT", "0", "0", "--lods", "9", "--sites", "S", "--paint", "P", "--jobs", "1"])
        self.assertEqual(lt_ground.with_overrides(argv, {"--paint": None}), ["OUT", "0", "0", "--lods", "9", "--sites", "S", "--jobs", "1"])
        self.assertEqual(lt_ground.with_overrides(argv, {"--paint": "Q", "--sites": "L"}),
                         ["OUT", "0", "0", "--lods", "9", "--jobs", "1", "--paint", "Q", "--sites", "L"])
        self.assertEqual(lt_ground.with_overrides(["OUT", "--heightmap", "H"], {"--heightmap": "PIN"}), ["OUT", "--jobs", "1", "--heightmap", "PIN"])
        self.assertTrue(lt_ground.follows_corridors(["o", "--fine-grid", "48"]))
        self.assertFalse(lt_ground.follows_corridors(["o", "--fine-grid", "0"]))
        self.assertFalse(lt_ground.follows_corridors(["o", "--grid", "24"]))

    def test_saved_types(self):
        """The editor's entities (every number a float, Godot's JSON) get the builder's ints back where the saved project has ints: the
        schema's int props and the junctions' point indices (rl-roleplay Europe: "junction at 86.0 is not a point of its 175 points")."""
        sent = [{"id": "r", "kind": "road", "name": "eu_x", "props": {
            "segments": 4.0, "sort_bias": -30000.0, "half_width": 5.0, "points": [[1.0, 2.0, 3.0], [4.5, 2.0, 3.0]],
            "junctions": [{"at": 86.0, "to": {"road": "eu_y", "point": 3.0}}, {"at": "end", "to": {"road": "eu_z", "point": "start"}}]}},
            {"id": "t", "kind": "rail", "name": "r1", "props": {"segments": 4.0, "trains": 20.0, "half_width": 2.5}}]
        got = lt_live.saved_types(json.loads(json.dumps(sent)))
        p, q = got[0]["props"], got[1]["props"]
        self.assertEqual([type(v) for v in (p["segments"], p["sort_bias"], q["segments"], q["trains"])], [int] * 4)
        self.assertEqual((p["junctions"][0]["at"], p["junctions"][0]["to"]["point"]), (86, 3))
        self.assertIs(type(p["junctions"][0]["at"]), int)
        self.assertEqual(p["junctions"][1], {"at": "end", "to": {"road": "eu_z", "point": "start"}})
        self.assertEqual([type(v) for v in (p["half_width"], p["points"][0][0], q["half_width"])], [float] * 3, "floats stay floats")
        self.assertEqual(sent[0]["props"]["segments"], 4.0, "the request is not changed")

    def test_live_sites_in_place(self):
        spec = {"cell": [0, 0], "sites": [{"name": "s"}], "corridors": [{"name": "a", "v": 1}, {"name": "b", "v": 1}, {"name": "c", "v": 1}]}
        got = lt_ground.live_sites(spec, {"b": {"name": "b", "v": 2}, "d": {"name": "d", "v": 1}})
        self.assertEqual([(c["name"], c["v"]) for c in got["corridors"]], [("a", 1), ("b", 2), ("c", 1), ("d", 1)])
        self.assertEqual(spec["corridors"][1]["v"], 1, "the build's spec is not changed")


class MaterialCase:
    """The live road material of an edit equals the scratch rebuild's duplex on every patch the material op looked at."""
    BUILD = None
    GRID = 64

    def setUp(self):
        self.out = os.path.join(SCRATCH, "test_%s" % self.TAG)
        shutil.rmtree(self.out, ignore_errors=True)
        os.makedirs(self.out)
        self.env = T.world_env(self.BUILD) if self.GRID == 128 else ""
        self.held = {}                                        # (px, pz) -> the duplex the game holds after the payloads

    def rebuild(self, w, patches):
        """{(px, pz): duplex} of the patches by the builder's own tools on the worker's live curves, and the live sites dict."""
        r = w.roads
        cdir = os.path.join(self.out, "curves")
        shutil.rmtree(cdir, ignore_errors=True)
        os.makedirs(cdir)
        paths = []
        for cv in r.cvs:
            p = os.path.join(cdir, cv["name"] + ".curve.json")
            with open(p, "w") as fh:
                json.dump(cv, fh)
            paths.append(p)
        lst = os.path.join(cdir, "curves.txt")
        with open(lst, "w") as fh:
            fh.write("".join(p + "\n" for p in paths))
        env = dict(os.environ, OPENBLAS_NUM_THREADS="1")
        if self.env:
            env["JC3_WORLD"] = self.env
        else:
            env.pop("JC3_WORLD", None)
        sites = os.path.join(self.out, "sites_cli.json")
        # the build's sites.json as the base: every corridor in it is replaced (the step's base has none), its "sites" are the build's
        res = subprocess.run([sys.executable, os.path.join(WS, "tools", "re", "r6_track.py"), "sites", r.sites_file, sites, "@" + lst],
                             capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, res.stdout[-2000:] + res.stderr[-2000:])
        pdir = os.path.join(self.out, "patches")
        shutil.rmtree(pdir, ignore_errors=True)
        args = lt_ground.with_overrides(lt_ground.pass_argv(r.build), {"--sites": sites})
        args[0] = pdir
        args += ["--only", ",".join("%d_%d" % p for p in sorted(patches))]
        t = time.perf_counter()
        res = subprocess.run([sys.executable, os.path.join(WS, "tools", "re", "terrain_gen.py")] + args, capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, res.stdout[-3000:] + res.stderr[-3000:])
        print("  rebuild of %d patches: %.1f s" % (len(patches), time.perf_counter() - t), flush=True)
        got = {p: duplex(os.path.join(pdir, "patch_09_%02d_%02d.streampatch" % p), *p) for p in patches}
        return got, read_json(sites)

    def held_map(self, w, p):
        if p in self.held:
            return self.held[p]
        st = w.state(*p)
        return duplex(st.tag, *p) if st.tag != "vanilla" else None

    def material(self, w, stroke, fin):
        self.assertTrue(fin["material_pending"], fin)
        rep = w.roads_material({"op": "roads_material", "stroke": stroke, "out": self.out})
        print("  material op: %s, %d payloads %s, skipped %s" % (json.dumps(rep["ms"]), len(rep["patches"]),
                                                                 [(p["x"], p["z"], p["ms"], p["partial"]) for p in rep["patches"]],
                                                                 [(s.get("x"), s.get("z"), s["skipped"]) for s in rep["skipped"]]), flush=True)
        self.assertFalse(w.roads.material_rects, "consumed")
        for s in rep["skipped"]:
            self.assertEqual(s["skipped"], "unchanged", s)
        for p in rep["patches"]:
            with open(p["path"], "rb") as fh:
                meta, arrs = lt_live.read_payload(fh.read())
            self.assertEqual(set(arrs), {lt_live.MATERIAL})
            self.assertEqual(meta["kind"], "roads")
            st = w.state(p["x"], p["z"])
            self.held[(p["x"], p["z"])] = np.frombuffer(arrs[lt_live.MATERIAL], "<u4").reshape(st.mat_shape)
        return rep, {(p["x"], p["z"]) for p in rep["patches"]} | {(s["x"], s["z"]) for s in rep["skipped"]}

    def check(self, w, looked, label):
        want, sites = self.rebuild(w, looked)
        self.assertEqual(read_json(w.roads.write_sites()), sites, "live sites == r6_track.py sites over the live curves")
        changed = 0
        for p in sorted(looked):
            got = self.held_map(w, p)
            self.assertEqual(got.shape, want[p].shape, p)
            bad = int((got != want[p]).sum())
            self.assertEqual(bad, 0, "%s patch %s: %d of %d texels differ from the rebuild" % (label, p, bad, got.size))
            base = duplex(w.state(*p).tag, *p)
            changed += int((base != got).sum())
        print("  %s: %d patches equal the rebuild, %d texels differ from the installed files" % (label, len(looked), changed), flush=True)
        return changed


@unittest.skipUnless(HAVE_EUROPE_PASS, "no build/europe65_final with its LOD 9 pass")
class EuropeMaterial(MaterialCase, unittest.TestCase):
    """The Europe test road T.EU_ROAD (southern Italy; eu_0022 until 2026-11-13): point 32 moved 30 m, then a point inserted after 32 (+25 m) (RL doc §2's cases)."""
    BUILD, GRID, TAG = EUROPE, 128, "europe_mat"

    def test_move_insert(self):
        layer, ents0 = T.lines_of(EUROPE)
        w = lt_live.Worker([os.path.join(EUROPE, "out")], True, 128)
        rep = T.op(w, EUROPE, layer, ents0, [], 1, self.out)
        self.assertIsNone(rep["settle"])
        self.assertFalse(rep["material_pending"])
        ents = copy.deepcopy(ents0)
        road = next(e for e in ents if e["name"] == T.EU_ROAD)
        P = road["props"]["points"]
        total = 0
        for stroke, mode in ((2, "move"), (3, "insert")):
            if mode == "move":
                P[32] = [P[32][0] + 30.0, P[32][1], P[32][2]]
            else:
                m = [(P[32][k] + P[33][k]) / 2 for k in range(3)]
                T.insert_point(ents, T.EU_ROAD, 33, [m[0] + 25.0, m[1], m[2]])
            fin = T.op(w, EUROPE, layer, ents, [road["id"]], stroke, self.out)
            self.assertIsNone(fin["settle"], fin)
            self.assertEqual(fin["corridors_moved"], 1)
            _rep, looked = self.material(w, stroke, fin)
            total += self.check(w, looked, "Europe %s" % mode)
        self.assertGreater(total, 50, "the moved road changed the material")


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class IslandMaterial(MaterialCase, unittest.TestCase):
    """The islet road: point 10 moved 20 m, then a point inserted (as test_rl23)."""
    BUILD, GRID, TAG = ISLAND, 64, "island_mat"

    def test_move_insert(self):
        layer, ents0 = T.lines_of(ISLAND)
        w = lt_live.Worker([os.path.join(ISLAND, "out")], True, 64)
        T.op(w, ISLAND, layer, ents0, [], 1, self.out)
        ents = copy.deepcopy(ents0)
        road = next(e for e in ents if e["kind"] == "road")
        P = road["props"]["points"]
        total = 0
        for stroke, mode in ((2, "move"), (3, "insert")):
            if mode == "move":
                P[10] = [P[10][0] + 20.0, P[10][1], P[10][2]]
            else:
                m = [(P[20][k] + P[21][k]) / 2 for k in range(3)]
                T.insert_point(ents, road["name"], 21, [m[0] + 12.0, m[1], m[2] + 6.0])
            fin = T.op(w, ISLAND, layer, ents, [road["id"]], stroke, self.out)
            self.assertIsNone(fin["settle"], fin)
            _rep, looked = self.material(w, stroke, fin)
            total += self.check(w, looked, "island %s" % mode)
        self.assertGreater(total, 50)


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class IslandUndo(MaterialCase, unittest.TestCase):
    """rl-roleplay N2: a bend (a point inserted, then dragged) and its two undos, each a final round with its material op: afterwards the live
    ground is the installed one again: the material the game holds equals the installed patch texel for texel, the live sites equal the
    build's sites.json, the TOTAL tiles are 0 and every patch's ground arrays are the file's."""
    BUILD, GRID, TAG = ISLAND, 64, "island_undo"

    def test_bend_then_undo(self):
        layer, ents0 = T.lines_of(ISLAND)
        w = lt_live.Worker([os.path.join(ISLAND, "out")], True, 64)
        T.op(w, ISLAND, layer, ents0, [], 1, self.out)
        road0 = next(e for e in ents0 if e["kind"] == "road")
        P0 = road0["props"]["points"]
        m = [(P0[10][k] + P0[11][k]) / 2 for k in range(3)]
        bent1 = copy.deepcopy(ents0)
        T.insert_point(bent1, road0["name"], 11, [m[0] + 6.0, m[1], m[2] + 3.0])
        bent2 = copy.deepcopy(bent1)
        r2 = next(e for e in bent2 if e["id"] == road0["id"])
        r2["props"]["points"][11] = [m[0] + 24.0, m[1], m[2] + 12.0]
        looked, lag = set(), []
        for stroke, (label, ents) in enumerate((("insert", bent1), ("drag", bent2), ("undo drag", bent1), ("undo insert", ents0)), 2):
            fin = T.op(w, ISLAND, layer, copy.deepcopy(ents), [road0["id"]], stroke, self.out)
            self.assertIsNone(fin["settle"], (label, fin))
            lag.append((label, fin["material_pending"], fin["corridors_moved"]))
            if fin["material_pending"]:
                _rep, lk = self.material(w, stroke, fin)
                looked |= lk
        print("  material pending / corridors moved per round: %s" % lag, flush=True)
        self.assertTrue(looked, "the bend changed the material")
        r = w.roads
        site = r.write_sites()
        live = read_json(r.sites_file) if site is lt_ground.KEEP else read_json(site)
        self.assertEqual(live, read_json(r.sites_file), "the live sites are the build's again")
        bad = {}
        for p in sorted(looked):
            got, file = self.held_map(w, p), duplex(w.state(*p).tag, *p)
            n = int((got != file).sum())
            if n:
                bad[p] = n
            self.assertEqual(w.state(*p).mat_installed, w.state(*p).mat_base, p)
        self.assertEqual(bad, {}, "texels that differ from the installed patch after the undo")
        nz = {k: float(np.abs(t).max()) for k, t in w.tiles.items() if np.abs(t).max() > 0}
        self.assertEqual(nz, {}, "TOTAL tiles after the undo")
        self.assertEqual([k for k, st in w.states.items() if st.installed != st.base], [], "patches whose ground is not the file's")


def fake_sync(doc, refuse=None):
    """The lines game_link.run_plan sends of the reload phase (a fake link answering ok, but for lines that begin with `refuse`), and the
    skipped ones."""
    sys.path.insert(0, os.path.join(WS, "tools"))
    import game_link

    class Link:
        def __init__(self):
            self.sent = []

        def world(self, line, **kw):
            self.sent.append("world " + line)
            return {"ok": True}

        def cmd(self, line, **kw):
            self.sent.append(line)
            return {"ok": True} if refuse is None or not line.startswith(refuse) else {"ok": False, "error": "refused"}

        def reload_locations(self, arg, wait):
            self.sent.append("reload locations " + arg)
            return {"ok": True}, {"pending": 0}
    link = Link()
    done = game_link.run_plan(link, doc, "reload", 0, log=lambda s: None)
    return link.sent, [line for line, r, _ in done if r.get("skipped")]


class SettlePlan(unittest.TestCase):
    """RL-7 at the settle: a road graph the game already loaded live keeps its `world roads` with "unless" (review #2): `game_link.py sync`
    skips it after the install when the installed file has the live bytes (the merged file on a merging profile), and sends it when not."""

    def setUp(self):
        import sync_plan
        self.dz = os.path.join(SCRATCH, "test_plan_dz")
        shutil.rmtree(self.dz, ignore_errors=True)
        os.makedirs(os.path.join(self.dz, "global"))
        self.saved = (sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE, sync_plan.DROPZONE)
        sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE, sync_plan.DROPZONE = (lambda cmd: True), (lambda: False), self.dz

    def tearDown(self):
        import sync_plan
        sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE, sync_plan.DROPZONE = self.saved

    def installed(self, data):
        with open(os.path.join(self.dz, "global", "roadgraph.roadgraphc"), "wb") as fh:
            fh.write(data)

    def run_plan(self, doc):
        return fake_sync(doc)

    def test_live_graph_is_not_reloaded_again(self):
        import hashlib
        import sync_plan
        import test_l1c
        base = os.path.join(SCRATCH, "test_plan")
        a = {"global/roadgraph.roadgraphc": b"1", "terrain/jc3/patches/patch_09_08_40.streampatch": b"1"}
        b = {"global/roadgraph.roadgraphc": b"2", "terrain/jc3/patches/patch_09_08_40.streampatch": b"2"}
        o, n = test_l1c.make_build(os.path.join(base, "old"), a), test_l1c.make_build(os.path.join(base, "new"), b)
        cmds = lambda doc: [c["cmd"] for c in doc["commands"]]                   # noqa: E731
        plain = sync_plan.plan(o, n)
        self.assertIn("world roads", cmds(plain))
        self.assertFalse([c for c in plain["commands"] if c.get("unless")])
        live = {"global/roadgraph.roadgraphc": hashlib.sha1(b"M").hexdigest()}  # the game loaded a merged live file "M"
        doc = sync_plan.plan(o, n, live=live)
        roads = [c for c in doc["commands"] if c["cmd"] == "world roads"]
        self.assertEqual(roads[0]["unless"], [{"file": os.path.join(self.dz, "global", "roadgraph.roadgraphc"),
                                               "sha1": live["global/roadgraph.roadgraphc"]}])
        self.assertEqual([c["action"] for c in doc["changed"] if c["path"] == "global/roadgraph.roadgraphc"], ["unless live"])
        self.assertIn("reload terrain", cmds(doc), "the other files keep their commands")
        self.installed(b"M")                                   # the install wrote the live bytes (the profile's merge of "2")
        sent, skipped = self.run_plan(doc)
        self.assertNotIn("world roads", sent)
        self.assertEqual(skipped, ["world roads"])
        self.assertIn("reload terrain", sent)
        self.installed(b"N")                                   # the install wrote other bytes (an edit after the live load): reload
        sent, skipped = self.run_plan(doc)
        self.assertIn("world roads", sent)
        self.assertEqual(skipped, [])
        os.remove(os.path.join(self.dz, "global", "roadgraph.roadgraphc"))
        self.assertIn("world roads", self.run_plan(doc)[0], "no installed file: reload")

    def test_live_roads_location(self):
        """R2a: a roads location file the game shows live gets its own `reload locations` with "unless" (skipped when the installed file has
        those bytes); the other locations batch as before; a title with another changed file the game does not hold reloads."""
        import hashlib
        import sync_plan
        import test_l1c
        base = os.path.join(SCRATCH, "test_plan_roads")
        loc, other = "locations/world_locations/jc3mod_t/t_roads", "locations/world_locations/jc3mod_t/t_house"
        a = {loc + ".nl": b"1", other + ".nl": b"1", other + ".fl": b"1"}
        b = {loc + ".nl": b"2", other + ".nl": b"2", other + ".fl": b"2"}
        o, n = test_l1c.make_build(os.path.join(base, "old"), a), test_l1c.make_build(os.path.join(base, "new"), b)
        reloads = lambda doc: {c["cmd"]: c.get("unless") for c in doc["commands"] if c["cmd"].startswith("reload locations")}  # noqa: E731
        self.assertEqual(reloads(sync_plan.plan(o, n)), {"reload locations %s %s" % (other, loc): None})
        sha = hashlib.sha1(b"2").hexdigest()
        doc = sync_plan.plan(o, n, live={loc + ".nl": sha})
        dz_file = os.path.join(self.dz, *(loc + ".nl").split("/"))
        self.assertEqual(reloads(doc), {"reload locations " + other: None,
                                        "reload locations " + loc: [{"file": dz_file, "sha1": sha}]})
        self.assertEqual({c["path"]: c["action"] for c in doc["changed"]},
                         {loc + ".nl": "unless live", other + ".nl": "location", other + ".fl": "location"})
        sent, skipped = fake_sync(doc)
        self.assertEqual((sent, skipped), (["reload locations " + other, "reload locations " + loc], []), "not installed yet: reload")
        os.makedirs(os.path.dirname(dz_file), exist_ok=True)
        with open(dz_file, "wb") as fh:                         # the install wrote the bytes the game shows
            fh.write(b"2")
        self.assertEqual(fake_sync(doc), (["reload locations " + other], ["reload locations " + loc]))
        doc = sync_plan.plan(o, n, live={other + ".nl": sha})    # its .fl changed too and is not held: the title reloads with the rest
        self.assertEqual(reloads(doc), {"reload locations %s %s" % (other, loc): None})

    def test_build_plan_live_flag(self):
        """`build.py plan OLD NEW --live PATH=SHA1` (repeatable) passes {PATH: SHA1} to sync_plan.plan; a malformed value is refused."""
        import contextlib
        import hashlib
        import io
        import build
        import test_l1c
        base = os.path.join(SCRATCH, "test_plan_flag")
        a = {"global/roadgraph.roadgraphc": b"1", "terrain/global_heightfield.rawc": b"1"}
        b = {"global/roadgraph.roadgraphc": b"2", "terrain/global_heightfield.rawc": b"2"}
        o, n = test_l1c.make_build(os.path.join(base, "old"), a), test_l1c.make_build(os.path.join(base, "new"), b)

        def plan(*extra):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                build.cmd_plan([o, n, "--json", "-"] + list(extra))
            doc = json.loads(out.getvalue())
            return {c["cmd"]: c.get("unless") for c in doc["commands"]}, {c["path"]: c["action"] for c in doc["changed"]}
        cmds, act = plan()
        self.assertIsNone(cmds["world roads"])
        sha = hashlib.sha1(b"2").hexdigest()
        cmds, act = plan("--live", "global/roadgraph.roadgraphc=" + sha.upper(), "--live",
                         "terrain/global_heightfield.rawc=" + hashlib.sha1(b"9").hexdigest())
        self.assertEqual([u["sha1"] for u in cmds["world roads"]], [sha])
        self.assertEqual(act["global/roadgraph.roadgraphc"], "unless live")
        self.assertEqual([u["sha1"] for u in cmds["world ghf"]], [hashlib.sha1(b"9").hexdigest()], "the second flag counted too")
        for bad in ("global/roadgraph.roadgraphc", "global/roadgraph.roadgraphc=xyz", "=" + sha):
            with self.assertRaises(SystemExit, msg=bad):
                plan("--live", bad)


def scratch_build(src, dst):
    """A copy of build `src` the test may replace files in: manifest, work/heightmap (without its stage), work/tracks, the terrain passes'
    argv (paths moved to the copy), out/ as hard links (read only here)."""
    shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(os.path.join(dst, "work", "terrain"))
    shutil.copy2(os.path.join(src, "manifest.json"), dst)
    shutil.copytree(os.path.join(src, "work", "heightmap"), os.path.join(dst, "work", "heightmap"), ignore=shutil.ignore_patterns("stage"))
    shutil.copytree(os.path.join(src, "work", "tracks"), os.path.join(dst, "work", "tracks"), ignore=shutil.ignore_patterns("stage"))
    shutil.copytree(os.path.join(src, "out"), os.path.join(dst, "out"), copy_function=os.link)
    s, d = os.path.abspath(src), os.path.abspath(dst)
    t = os.path.join(src, "work", "terrain")
    for f in os.listdir(t):
        if f.endswith(".json") and os.path.isfile(os.path.join(t, f)):
            body = read_json(os.path.join(t, f))
            if f.endswith(".args.json"):
                body = [a.replace(s, d) for a in body]
            with open(os.path.join(dst, "work", "terrain", f), "w", encoding="utf-8") as fh:
                json.dump(body, fh)
    return dst


def bump_manifest(build):
    """A new build of the same project in place (an install of a rebuild leaves that): one file's sha1 in the scratch build's manifest.json
    changed, so its hash (mergeinstall.build_hash) is another."""
    import hashlib
    mp = os.path.join(build, "manifest.json")
    man = read_json(mp)
    k = sorted(man["files"])[0]
    man["files"][k] = dict(man["files"][k], sha1=hashlib.sha1((man["files"][k]["sha1"] + "+").encode()).hexdigest())
    with open(mp + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(man, fh)
    os.replace(mp + ".tmp", mp)


def baked(r, pads, curves=None):
    """The heightmap step's bake of `pads` (layer nodes, float64) with the binding's curves (r6_track.BakePlan over every block)."""
    import r6_track
    plan = r6_track.BakePlan(r.hm.with_nodes(pads), [json.loads(json.dumps(cv)) for cv in (curves or r.cvs)])
    b = pads.copy()
    for k in plan.work:
        (q0, q1, e0, e1), a, _ = plan.bake_block(k)
        b[q0:q1, e0:e1] = a
    return b


def with_tiles(r, base, tiles):
    """Layer nodes `base` (float64) plus the tiles {(px, pz): (256, 256), row = z} where they lie."""
    g = np.array(base, np.float64)
    for (px, pz), t in tiles.items():
        a0, a1, b0, b1, j0, j1, i0, i1 = T.tile_nodes(r, px, pz)
        g[a0:a1, b0:b1] += np.asarray(t, np.float64)[j0:j1, i0:i1][::-1]
    return g


def install(w, pads, heightmap, bump=True):
    """The settle's install of the bound build, as the worker sees it: released, pads.npy / heightmap.npy replaced by the build's writer rule
    (decision #4: sharedfile.make_room frees the name, the worker's shared maps keep their bytes; a plain os.replace onto a mapped file is
    refused by Windows), the manifest's hash changed (a new build), then the end of the build job chain (`roads_rebind`)."""
    import sharedfile
    r = w.roads
    hdir = os.path.dirname(r.h_path)
    w.roads_release()
    for f, arr in (("pads.npy", pads), ("heightmap.npy", heightmap)):
        p = os.path.join(hdir, f)
        np.save(p + ".new.npy", np.asarray(arr, np.float32))
        sharedfile.make_room(p)
        os.replace(p + ".new.npy", p)
    if bump:
        bump_manifest(r.build)
    w.roads_rebind()


def totals_against(test, w, sculpt):
    """Every node of every TOTAL tile equals float32(bake(pads + sculpt) - heightmap.npy) of the binding's files (the plain sculpt where the
    bake leaves the ground). Returns the number of nodes."""
    r = w.roads
    g = with_tiles(r, r.hm.a, sculpt)
    b = baked(r, g)
    p, h = np.asarray(r.hm.a, np.float64), np.asarray(r.h, np.float64)
    n = 0
    for (px, pz), tile in w.tiles.items():
        a0, a1, b0, b1, j0, j1, i0, i1 = T.tile_nodes(r, px, pz)
        d = g[a0:a1, b0:b1] - p[a0:a1, b0:b1]
        bb = b[a0:a1, b0:b1]
        want = np.where((bb == g[a0:a1, b0:b1]) & (h[a0:a1, b0:b1] == p[a0:a1, b0:b1]), d,
                        bb.astype(np.float32).astype(np.float64) - h[a0:a1, b0:b1]).astype(np.float32)
        got = tile[j0:j1, i0:i1][::-1]
        test.assertEqual(int((got != want).sum()), 0, (px, pz))
        n += got.size
    return n


class IslandScratch:
    """A scratch copy of the island build (its files may be replaced) with the islet road bound."""

    @classmethod
    def setUpClass(cls):
        cls.build = scratch_build(ISLAND, os.path.join(SCRATCH, "test_%s_build" % cls.TAG))
        cls.layer, cls.ents = T.lines_of(cls.build)
        cls.road = next(e for e in cls.ents if e["kind"] == "road")

    def setUp(self):
        self.out = os.path.join(SCRATCH, "test_%s" % self.TAG)
        shutil.rmtree(self.out, ignore_errors=True)

    def edit(self, ents, k, dx):
        road = next(e for e in ents if e["id"] == self.road["id"])
        P = road["props"]["points"]
        P[k] = [P[k][0] + dx, P[k][1], P[k][2]]
        return road

    @staticmethod
    def dab():
        return lt_live.dab_tiles(-11144.0, 4740.0, 25.0, 6.0)          # across the islet road (RL doc §2's spot)

    def bound(self, root=None):
        w = lt_live.Worker([root or os.path.join(self.build, "out")], True, 64)
        rep = T.op(w, self.build, self.layer, copy.deepcopy(self.ents), [], 1, self.out)
        self.assertIsNone(rep["settle"], rep)
        return w


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class Release(IslandScratch, unittest.TestCase):
    """`roads_release` (RL-3 / RL-8): the worker lets go of every map of the build's files, so a build can replace them."""
    TAG = "release"

    def test_release_keeps_the_live_state(self):
        """Release and rebind between two edits (a build that changed nothing): the same tiles, pieces, corridors and material as a worker
        that never released."""
        ws = [lt_live.Worker([os.path.join(self.build, "out")], True, 64) for _ in range(2)]
        reps = []
        for i, w in enumerate(ws):
            o = os.path.join(self.out, str(i))
            ents = copy.deepcopy(self.ents)
            T.op(w, self.build, self.layer, ents, [], 1, o)
            w.delta(self.dab(), 2, "set", o)
            road = self.edit(ents, 10, 15.0)
            T.op(w, self.build, self.layer, ents, [road["id"]], 3, o)
            if i == 0:
                rel = w.roads_release()
                self.assertNotIn(os.path.abspath(w.roads.h_path), [os.path.abspath(p) for p in rel["released"]],
                                 "decision #4: the road binding keeps its (shared) maps over a build")
                self.assertFalse(w.roads.released)
                self.assertEqual(w.roads_rebind(), {"ok": True})
            road = self.edit(ents, 14, -12.0)
            fin = T.op(w, self.build, self.layer, ents, [road["id"]], 4, o)
            self.assertIsNone(fin["settle"], fin)
            mat = w.roads_material({"stroke": 4, "out": o})
            reps.append((fin, mat))
        a, b = ws
        self.assertFalse(a.roads.released, "the next op mapped the files again")
        self.assertEqual(sorted(a.tiles), sorted(b.tiles))
        for k in a.tiles:
            self.assertTrue(np.array_equal(a.tiles[k], b.tiles[k]), k)
        self.assertEqual({k: lt_live.piece_key(v) for k, v in a.roads.held.items()}, {k: lt_live.piece_key(v) for k, v in b.roads.held.items()})
        self.assertEqual(a.roads.live_corridors, b.roads.live_corridors)
        self.assertEqual([(p["x"], p["z"]) for p in reps[0][1]["patches"]], [(p["x"], p["z"]) for p in reps[1][1]["patches"]])
        for pa, pb in zip(reps[0][1]["patches"], reps[1][1]["patches"]):          # (headers differ by their timings)
            ma, aa = lt_live.read_payload(open(pa["path"], "rb").read())
            mb, ab = lt_live.read_payload(open(pb["path"], "rb").read())
            self.assertEqual((ma["base"], aa), (mb["base"], ab))

    def test_release_then_install_binds_the_new_files(self):
        """Every file mapped (the 65 km rule forced on: pads, heightmap and the LOD 9 run's height field), released, both files replaced with
        os.replace (Windows refuses that while a map is open) by a new build, rebind: the next sculpt binds the new files and forgets the
        TOTAL tiles composed against the old ones (the install holds them, rl5 §8.4); its own tiles equal the bake of (new pads + sculpt)
        with the build's curves minus the new heightmap.npy, per node."""
        import hm_window
        old = hm_window.MMAP_BYTES
        hm_window.MMAP_BYTES = 0
        try:
            w = self.bound()
            self.assertTrue(w.roads.hm.mapped)
            sculpt = self.dab()
            w.delta(sculpt, 2, "set", self.out)
            ents = copy.deepcopy(self.ents)
            road = self.edit(ents, 10, 15.0)
            fin = T.op(w, self.build, self.layer, ents, [road["id"]], 3, self.out)
            self.assertTrue(fin["material_pending"])
            mat = w.roads_material({"stroke": 3, "out": self.out})
            self.assertTrue(mat["patches"], mat)
            self.assertIsInstance(w.ground.H.hm, hm_window.Flipped, "the LOD 9 run maps the heightmap too")
            old_r = w.roads
            hdir = os.path.dirname(w.roads.h_path)
            for f in ("pads.npy", "heightmap.npy"):                     # control: while mapped, Windows refuses the replace
                p = os.path.join(hdir, f)
                shutil.copyfile(p, p + ".same.npy")
                with self.assertRaises(OSError, msg=f):
                    os.replace(p + ".same.npy", p)
                os.remove(p + ".same.npy")
            pads, h = np.load(os.path.join(hdir, "pads.npy")) + np.float32(1.0), np.load(os.path.join(hdir, "heightmap.npy")) + np.float32(1.0)
            install(w, pads, h)                                          # raises PermissionError while a map is open
            rep = w.delta(sculpt, 4, "set", self.out)                    # the next op: binds the new files
            self.assertIsNone(rep["settle"], rep)
            self.assertIsNot(w.roads, old_r, "a new binding")
            self.assertFalse(w.roads.stale())
            self.assertTrue(rep["patches"])
            n = totals_against(self, w, sculpt)
            print("  release + install: %d nodes of %d tiles equal the bake against the new files" % (n, len(w.tiles)), flush=True)
            self.assertFalse(w.roads.material_rects, "the install brought the moved corridor")
            self.assertIsNone(w.roads.graph_state(), "the install brought the edits: nothing pending")
        finally:
            hm_window.MMAP_BYTES = old
            w = None
            import gc
            gc.collect()


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class Released(IslandScratch, unittest.TestCase):
    """Review #1: from `roads_release` to `roads_rebind` every op answers without opening a file or changing anything, so the build and the
    install can replace the files while the editor keeps sending."""
    TAG = "released"

    def test_ops_while_released(self):
        import hm_window
        old = hm_window.MMAP_BYTES
        hm_window.MMAP_BYTES = 0                                         # (every file mapped, as on a 65 km world)
        try:
            w = self.bound()
            w.delta(self.dab(), 2, "set", self.out)
            ents = copy.deepcopy(self.ents)
            road = self.edit(ents, 10, 15.0)
            fin = T.op(w, self.build, self.layer, ents, [road["id"]], 3, self.out)
            self.assertTrue(fin["material_pending"])
            r = w.roads

            def state():
                return ({k: t.tobytes() for k, t in w.tiles.items()}, {k: lt_live.piece_key(v) for k, v in r.held.items()},
                        set(r.pending), list(r.material_rects), set(r.graph_roads), json.dumps(r.live_corridors, sort_keys=True),
                        {k: dict(st.installed) for k, st in w.states.items()}, [cv["points"] for cv in r.cvs])
            before = state()
            w.roads_release()
            road = self.edit(ents, 14, -12.0)
            rep = T.op(w, self.build, self.layer, ents, [road["id"]], 4, self.out)
            self.assertEqual((rep["settle"], rep.get("released"), rep["pieces"]), (lt_live.RELEASED, True, None))
            self.assertTrue(rep["material_pending"], "still pending for after the build")
            rep = T.op(w, self.build, self.layer, ents, [road["id"]], 4, self.out, warm=True)
            self.assertEqual(rep["settle"], lt_live.RELEASED)
            for got in (w.delta(self.dab(), 5, "set", self.out), w.resend([(10, 41)], 5, self.out), w.warm([[10, 41]])):
                self.assertEqual(got, {"ok": False, "error": lt_live.RELEASED, "settle": lt_live.RELEASED, "released": True})
            m = w.roads_material({"stroke": 5, "out": self.out})
            self.assertEqual((m["settle"], m["patches"]), (lt_live.RELEASED, []))
            g = w.roads_graph({"stroke": 5, "out": self.out})
            self.assertEqual((g["settle"], g["graph"]), (lt_live.RELEASED, None))
            self.assertEqual(state(), before, "nothing changed while released")
            # the build and the dropzone (here the build's out) files can be replaced: the patch file is not open, and the road binding's
            # pads.npy / heightmap.npy maps are shared (decision #4): the build's writer rule frees their names (sharedfile.make_room)
            import sharedfile
            hdir = os.path.dirname(r.h_path)
            patch = os.path.join(self.build, "out", "terrain", "jc3", "patches", "patch_09_10_41.streampatch")
            for p in (os.path.join(hdir, "pads.npy"), os.path.join(hdir, "heightmap.npy"), patch):
                shutil.copyfile(p, p + ".same")
                sharedfile.make_room(p)
                os.replace(p + ".same", p)
            self.assertEqual(w.roads_rebind(), {"ok": True})
            rep = T.op(w, self.build, self.layer, ents, [road["id"]], 6, self.out)
            self.assertIsNone(rep["settle"], rep)
            self.assertTrue(rep["payloads"] and rep["pieces"])
        finally:
            hm_window.MMAP_BYTES = old


def stand_in(build, dst, graph=None, installed=True, profile=True, full=True):
    """A stand-in of the game's install layout (mergeinstall.layout(dz=DST/dropzone)): DST/dropzone = hard links of the build's out/ (its
    road graph replaced by `graph` bytes when given), DST/special-mods/<project>/mod.json with the build's hash (another one when not
    `installed`), the install record and its profile (listing the project when `profile`). Without `full` the dropzone holds only the
    graph (the worker then reads the patches from a second root). Returns the dropzone folder."""
    import mergeinstall
    shutil.rmtree(dst, ignore_errors=True)
    dz = os.path.join(dst, "dropzone")
    if full:
        shutil.copytree(os.path.join(build, "out"), dz, copy_function=os.link)
    else:
        os.makedirs(os.path.join(dz, "global"))
    if graph is not None:
        p = os.path.join(dz, "global", "roadgraph.roadgraphc")
        if os.path.exists(p):
            os.remove(p)
        with open(p, "wb") as fh:
            fh.write(graph)
    man = read_json(os.path.join(build, "manifest.json"))
    name = mergeinstall.mod_name(man["project"])
    mods = os.path.join(dst, "special-mods")
    os.makedirs(os.path.join(mods, name))
    os.makedirs(os.path.join(mods, "_state"))
    os.makedirs(os.path.join(mods, "profiles"))
    h = mergeinstall.build_hash(man) if installed else "0" * 40
    with open(os.path.join(mods, name, "mod.json"), "w", encoding="utf-8") as fh:
        json.dump({"name": man["project"], "build_hash": h}, fh)
    with open(os.path.join(mods, "_state", "installed.json"), "w", encoding="utf-8") as fh:
        json.dump({"profile": "t", "files": {}}, fh)
    with open(os.path.join(mods, "profiles", "t.json"), "w", encoding="utf-8") as fh:
        json.dump({"mods": [name] if profile else [], "picks": {}}, fh)
    return dz


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class Installed(IslandScratch, unittest.TestCase):
    """Review #5 / #9: the worker binds only the build the game holds (the install record), and a sculpt whose road binding cannot be made
    says so."""
    TAG = "installed"

    def test_binds_only_the_installed_build(self):
        dst = os.path.join(SCRATCH, "test_installed_layout")
        dz = stand_in(self.build, dst, installed=False)
        w = lt_live.Worker([dz], True, 64)
        rep = T.op(w, self.build, self.layer, copy.deepcopy(self.ents), [], 1, self.out)
        self.assertIn("the game holds another build", rep["settle"])
        self.assertIsNone(w.roads)
        dz = stand_in(self.build, dst, installed=True, profile=False)
        rep = T.op(w, self.build, self.layer, copy.deepcopy(self.ents), [], 1, self.out)
        self.assertIn("is not in the profile installed", rep["settle"])
        dz = stand_in(self.build, dst, installed=True)
        rep = T.op(w, self.build, self.layer, copy.deepcopy(self.ents), [], 1, self.out)
        self.assertIsNone(rep["settle"], rep)
        self.assertIsNotNone(w.roads)
        # a build of the folder starts (its manifest goes first): decision #4, the binding of the install the game holds goes on answering
        mp = os.path.join(self.build, "manifest.json")
        w.roads_release()
        os.replace(mp, mp + ".away")
        try:
            w.roads_rebind()
            pin = w.pins[os.path.abspath(self.build)][2]
            self.assertEqual(w.held_heightmap(self.build), pin, "the game holds the install the release pinned")
            rep = T.op(w, self.build, self.layer, copy.deepcopy(self.ents), [], 2, self.out)
            self.assertIsNone(rep["settle"], rep)
            sculpt = self.dab()
            rep = w.delta(sculpt, 3, "set", self.out)
            self.assertIsNone(rep["settle"], rep)
            self.assertTrue(rep["patches"])
            # the game installs another build meanwhile: the binding is stale, and no new one can be made while the folder has no
            # manifest: a sculpt says why (#9)
            import mergeinstall
            mj = os.path.join(dst, "special-mods", mergeinstall.mod_name(read_json(mp + ".away")["project"]), "mod.json")
            meta = read_json(mj)
            meta["build_hash"] = "0" * 40
            with open(mj, "w", encoding="utf-8") as fh:
                json.dump(meta, fh)
            self.assertIs(w.held_heightmap(self.build), lt_ground.KEEP, "another build is installed: the pin is not its ground")
            rep = w.delta(sculpt, 4, "set", self.out)
            self.assertIn("no manifest.json", rep["settle"] or "")
            for k, t in sculpt.items():                                   # the plain sculpt (the road beds wait for the settle)
                self.assertTrue(np.array_equal(w.tiles[k], t), k)
            self.assertTrue(rep["patches"])
        finally:
            os.replace(mp + ".away", mp)
            stand_in(self.build, dst, installed=True)
        rep = w.delta(sculpt, 4, "set", self.out)                         # the build is back (and installed): the bed is the bake's again
        self.assertIsNone(rep["settle"], rep)
        self.assertIsNotNone(w.roads)


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class Double(IslandScratch, unittest.TestCase):
    """rl5 §8.4 item 2: the editor's `reset` "tiles" did not reach the worker from 2026-10-25 until rl-editor's wire() fix, and the worker
    then applied a settled sculpt a second time (build/rl47/probe_double.json, on the code before this fix: A 3.59 m left in the TOTAL tile
    and 1 payload; B the neighbour tile sent again). Now an install the binding finds forgets the totals (A); without a road binding the
    worker cannot know whose patch an install rewrote, so B stays the editor's `reset` (documented here)."""
    TAG = "double"

    def settled(self, w, sculpt):
        """The settle's files: the sculpt in pads.npy (terrain_sites bake --sculpt) and the bake of that in heightmap.npy."""
        r = w.roads
        g = with_tiles(r, r.hm.a, sculpt)
        return g, baked(r, g)

    def test_install_found_without_reset(self):
        w = self.bound()
        sculpt = self.dab()
        w.delta(sculpt, 2, "set", self.out)
        self.assertTrue(any(np.abs(t).max() > 1.0 for t in w.tiles.values()))
        install(w, *self.settled(w, sculpt))
        rep = T.op(w, self.build, self.layer, copy.deepcopy(self.ents), [], 3, self.out)      # the next road op, no reset in between
        self.assertIsNone(rep["settle"], rep)
        self.assertEqual(rep["payloads"], [], "nothing sent again")
        self.assertEqual({k: float(np.abs(t).max()) for k, t in w.tiles.items() if np.abs(t).max() > 0}, {}, "the install holds the sculpt")

    def test_install_with_reset(self):
        w = self.bound()
        sculpt = self.dab()
        w.delta(sculpt, 2, "set", self.out)
        install(w, *self.settled(w, sculpt))
        w.reset(tiles=True)                                               # the editor's after_sync (rl-editor's fix)
        self.assertIsNone(w.road_key, "the editor binds again with its next road request")
        rep = T.op(w, self.build, self.layer, copy.deepcopy(self.ents), [], 3, self.out)
        self.assertEqual((rep["settle"], rep["payloads"]), (None, []))
        self.assertEqual(w.tiles, {})

    def test_no_road_layer(self):
        """B: a dab across tiles (9,41) / (10,41), the patch files re-stamped (an install), a dab on (11,41): with the editor's reset the
        neighbour is not sent again; without it the worker sends its stored total again (the protocol needs the reset there)."""
        for reset in (True, False):
            build = scratch_build(ISLAND, os.path.join(SCRATCH, "test_double_b"))
            root = os.path.join(build, "out")
            w = lt_live.Worker([root], True, 64)
            d1 = lt_live.dab_tiles(-11264.0 + 2.0, 4740.0, 30.0, 5.0)
            rep = w.delta(d1, 1, "set", self.out)
            self.assertEqual(sorted(d1), [(9, 41), (10, 41)])
            for p in rep["patches"]:
                q = w.states[(p["x"], p["z"])].tag
                shutil.copyfile(q, q + ".new")
                os.replace(q + ".new", q)
                st = os.stat(q)
                os.utime(q, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
            if reset:
                w.reset(tiles=True)
            d2 = lt_live.dab_tiles(-16384 + 11 * 512 + 256.0, -16384 + 41 * 512 + 256.0, 10.0, 1.0)
            rep = w.delta(d2, 2, "set", self.out)
            again = [(p["x"], p["z"]) for p in rep["patches"] if (p["x"], p["z"]) in d1]
            self.assertEqual(again, [] if reset else [(10, 41)], "reset %s" % reset)


class Pin(unittest.TestCase):
    """lt_ground.pin_heightmap: the bytes of the install stay when a build replaces heightmap.npy; one pin per tag."""

    def test_pin_keeps_the_old_file(self):
        with tempfile.TemporaryDirectory() as d:
            hd, td = os.path.join(d, "work", "heightmap"), os.path.join(d, "work", "terrain")
            os.makedirs(hd)
            os.makedirs(td)
            hm = os.path.join(hd, "heightmap.npy")
            with open(os.path.join(td, "gen_0.args.json"), "w") as fh:
                json.dump(["OUT", "0", "0", "--lods", "9", "--heightmap", hm], fh)
            np.save(hm, np.zeros((3, 3), "<f4"))
            with open(hm + ".json", "w") as fh:
                json.dump({"world": ""}, fh)
            one = lt_ground.pin_heightmap(d, "one")
            self.assertTrue(os.path.samefile(one, hm), "a hard link, no copy")
            self.assertTrue(os.path.exists(one + ".json"), "the extent sidecar goes with it")
            self.assertEqual(lt_ground.pin_heightmap(d, "one"), one)
            os.remove(hm)                                             # a build frees the name and writes a new file
            np.save(hm, np.ones((3, 3), "<f4"))
            self.assertEqual(float(np.load(one).max()), 0.0, "the install's bytes")
            two = lt_ground.pin_heightmap(d, "two")
            self.assertEqual(float(np.load(two).max()), 1.0)
            self.assertFalse(os.path.exists(one), "only the held build's pin stays")

    def test_no_pin_without_a_baked_heightmap(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(lt_ground.pin_heightmap(d, "one"))


class NewJoinRows(unittest.TestCase):
    def test_only_new_rows_go(self):
        keep = {"at": "end", "to": {"road": "B", "point": 3}}
        add = {"at": "start", "to": {"road": "C", "point": 1}}
        old = [{"name": "A", "junctions": [keep]}, {"name": "B"}]
        new = [{"name": "A", "junctions": [keep, add]}, {"name": "B", "junctions": [add]}]
        got = lt_live.without_new_joins(new, old)
        self.assertEqual(got, [{"name": "A", "junctions": [keep]}, {"name": "B"}])
        self.assertEqual(new[0]["junctions"], [keep, add], "the caller's curves stay")
        self.assertIs(lt_live.without_new_joins(old, old)[0], old[0], "no new row: the same curve")


TWO_ROADS = os.path.join(WS, "build", "rl_inc", "rp", "build")


@unittest.skipUnless(os.path.exists(os.path.join(TWO_ROADS, "manifest.json")), "no build with two open roads (build/rl_inc/rp/build)")
class NewJoin(unittest.TestCase):
    """2026-11-08: a new junction waited for the settle (the road froze, several seconds). The road that moved goes live as a plain road now."""

    def test_a_new_join_is_live(self):
        build = scratch_build(TWO_ROADS, os.path.join(SCRATCH, "test_newjoin_build"))
        out = os.path.join(SCRATCH, "test_newjoin")
        shutil.rmtree(out, ignore_errors=True)
        layer, ents = T.lines_of(build)
        w = lt_live.Worker([os.path.join(build, "out")], True, 64)
        rep = T.op(w, build, layer, copy.deepcopy(ents), [], 1, out)
        self.assertIsNone(rep["settle"], rep)
        ed = copy.deepcopy(ents)
        a = next(e for e in ed if e["name"] == "road")
        b = next(e for e in ed if e["name"] == "road_2")
        k = len(a["props"]["points"]) // 2
        b["props"]["points"][-1] = [a["props"]["points"][k][0], b["props"]["points"][-1][1], a["props"]["points"][k][2]]
        b["props"]["junctions"] = [{"at": "end", "to": {"road": "road", "point": k}}]
        rep = T.op(w, build, layer, copy.deepcopy(ed), [b["id"]], 2, out)
        self.assertIsNone(rep["settle"], rep)
        self.assertEqual(rep["later"], "a junction was added", rep)
        self.assertTrue(rep["pieces"], rep)
        self.assertNotIn("junctions", next(cv for cv in w.roads.cvs if cv["name"] == "road_2"), "the binding stays plain roads until the settle")
        rep = T.op(w, build, layer, copy.deepcopy(ed), [b["id"]], 3, out)
        self.assertIn("junction", rep["settle"] or "", "the same join again, nothing moved: only the settle has something to do")


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class CancelledBuild(IslandScratch, unittest.TestCase):
    """2026-11-08, the user's squares: a settle an edit cancelled had replaced heightmap.npy; the next material round ran on it and sent a map in
    another slot order (a quad's atlas slot is its rank by edge length) to the game's quads. The run now reads the pin of the install, and a
    run on any other ground is refused."""
    TAG = "cancel"

    def cancelled_build(self):
        """What a build leaves behind when it is cancelled after the heightmap step: no manifest, a new heightmap.npy with other heights."""
        import sharedfile
        mp = os.path.join(self.build, "manifest.json")
        hp = os.path.join(self.build, "work", "heightmap", "heightmap.npy")
        a = np.load(hp)
        tilted = a + np.linspace(0.0, 40.0, a.shape[0], dtype=a.dtype)[:, None]       # every quad's edges change
        np.save(hp + ".new.npy", tilted)
        os.replace(mp, mp + ".away")
        sharedfile.make_room(hp)
        os.replace(hp + ".new.npy", hp)

    def final(self, w, ents, stroke):
        road = self.edit(ents, 10, 6.0)
        fin = T.op(w, self.build, self.layer, ents, [road["id"]], stroke, self.out)
        self.assertTrue(fin["material_pending"], fin)
        return w.roads_material({"stroke": stroke, "out": self.out})

    def test_material_after_a_cancelled_build(self):
        w = self.bound()
        ents = copy.deepcopy(self.ents)
        first = self.final(w, ents, 2)
        self.assertTrue(first["patches"], first)
        w.roads_release()                                             # a settle begins
        pin = w.pins[os.path.abspath(self.build)][2]
        self.assertTrue(pin and os.path.exists(pin), w.pins)
        held = np.load(pin).copy()
        self.cancelled_build()
        w.roads_rebind()                                              # an edit cancelled it
        self.assertEqual(w.held_heightmap(self.build), pin)
        self.assertTrue(np.array_equal(np.load(pin), held), "the pin keeps the installed bytes")
        rep = self.final(w, ents, 3)
        self.assertTrue(rep["patches"], rep)
        self.assertEqual([s for s in rep["skipped"] if s["skipped"] != "unchanged"], [], "the run reads the ground the game holds")
        # no pin known (a worker started after the build): the run sees the new file, and the check refuses it: no payload, the settle brings it
        w.pins.clear()
        rep = self.final(w, ents, 4)
        self.assertEqual(rep["patches"], [], rep)
        self.assertTrue(rep["skipped"], rep)
        for s in rep["skipped"]:
            self.assertIn("not the patch the game holds", s["skipped"], s)


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class MaterialRects(IslandScratch, unittest.TestCase):
    """Review #6: the road material's rects come from r6_track.curve_diff (CurveDiff.rects widened by the corridor reach + 8 m): every place
    where the live sites answer differently from the build's (clearing, bed floor, asphalt: terrain_sites, what the LOD 9 material reads)
    lies inside them."""
    TAG = "rects"

    def test_rects_hold_every_change(self):
        import terrain_sites
        w = self.bound()
        ents = copy.deepcopy(self.ents)
        road = self.edit(ents, 10, 20.0)
        fin = T.op(w, self.build, self.layer, ents, [road["id"]], 2, self.out)
        self.assertEqual(fin["corridors_moved"], 1)
        r = w.roads
        rects = np.array(r.material_rects, float)
        self.assertTrue(len(rects))
        S = [terrain_sites.Sites(r.sites_file), terrain_sites.Sites(r.write_sites())]
        lo, hi = rects[:, :2].min(0) - 40.0, rects[:, 2:].max(0) + 40.0      # (the rects and 40 m round them: world metres)
        X, Z = np.meshgrid(np.arange(lo[0], hi[0], 1.0), np.arange(lo[1], hi[1], 1.0))
        diff = np.zeros(X.shape, bool)
        for f in ("clear", "floor", "road"):
            diff |= getattr(S[0], f)(X, Z) != getattr(S[1], f)(X, Z)
        self.assertTrue(diff.any())
        inside = np.zeros(X.shape, bool)
        for a, b, c, e in rects:
            inside |= (X >= a) & (X <= c) & (Z >= b) & (Z <= e)
        self.assertEqual(int((diff & ~inside).sum()), 0)
        print("  rects: %d, %d m2 changed, %.0f m2 inside the rects" % (len(rects), int(diff.sum()), float(inside.sum())), flush=True)


def as_editor(ents):
    """The road / rail entities as the editor sends them: every number a float (live_roads.gd entities_of round-trips them through Godot's
    JSON.parse_string), so the project's `segments: 4` arrives as 4.0."""
    return json.loads(json.dumps(ents), parse_int=float)


def installed_island():
    """build/hm_island when it is a whole build (the installed one: manifest.json), else the island build the other tests use."""
    return T.ISLAND if os.path.exists(os.path.join(T.ISLAND, "manifest.json")) else ISLAND


@unittest.skipUnless(installed_island() is not None, "no island build with a manifest (build/hm_island or build/rl47/island)")
class EditorTypes(unittest.TestCase):
    """rl-roleplay round 1b (regression of review #6): with the entities as the EDITOR sends them (numbers as floats) a road insert + drag
    went to the settle ("rail jc3mod_rail: rails follow at the next start"): r6_track.same_curve compares curves as JSON, the bound rail has
    `segments: 4` / `trains: 20` from the build's files, the request 4.0 / 20.0. same_curve now compares by value (as the worker did before
    #6): the road goes live, the rail is not moved; a real rail move still waits for the settle."""

    def test_road_edit_with_the_island_rail(self):
        B = installed_island()
        out = os.path.join(SCRATCH, "test_editor_types")
        shutil.rmtree(out, ignore_errors=True)
        layer, ents0 = T.lines_of(B)
        rail = next(e for e in ents0 if e["kind"] == "rail")
        self.assertTrue([k for k, v in rail["props"].items() if type(v) is int], "the rail has an int field the editor sends as a float")
        sent = as_editor(ents0)
        self.assertNotEqual(json.dumps(sent, sort_keys=True), json.dumps(ents0, sort_keys=True))
        w = lt_live.Worker([os.path.join(B, "out")], True, 64)
        rep = T.op(w, B, layer, sent, [], 1, out)
        self.assertIsNone(rep["settle"], rep)
        r = w.roads
        rail_cv, rail_member = next(cv for cv in r.cvs if cv["name"] == rail["name"]), r.members[rail["name"]]
        ents = as_editor(copy.deepcopy(ents0))
        road = next(e for e in ents if e["kind"] == "road")
        P = road["props"]["points"]
        m = [(P[10][k] + P[11][k]) / 2 for k in range(3)]
        T.insert_point(ents, road["name"], 11, [m[0] + 6.0, m[1], m[2] + 3.0])
        fin = T.op(w, B, layer, ents, [road["id"]], 2, out)
        self.assertIsNone(fin["settle"], fin)
        self.assertTrue(fin["pieces"] and fin["payloads"], "the insert is live")
        P = road["props"]["points"]
        P[11] = [P[11][0] + 18.0, P[11][1], P[11][2] + 9.0]
        pre = T.op(w, B, layer, ents, [road["id"]], 3, out, preview=True)
        self.assertIsNone(pre["settle"], pre)
        self.assertTrue(pre["pieces"], "the drag's preview is live")
        fin = T.op(w, B, layer, ents, [road["id"]], 4, out)
        self.assertIsNone(fin["settle"], fin)
        self.assertTrue(fin["payloads"], "the drag's final is live (its ground)")
        self.assertIs(next(cv for cv in r.cvs if cv["name"] == rail["name"]), rail_cv, "the rail did not move: the bound curve stays")
        self.assertIs(r.members[rail["name"]], rail_member, "the rail's bake member stays")
        self.assertNotIn(rail["name"], fin.get("checked") or [], "no rail rows")
        moved_rail = next(e for e in ents if e["id"] == rail["id"])
        Q = moved_rail["props"]["points"]
        Q[5] = [Q[5][0] + 10.0, Q[5][1], Q[5][2]]
        rep = T.op(w, B, layer, ents, [rail["id"]], 5, out)
        self.assertIn("rails follow", rep["settle"] or "", "a real rail move waits for the settle")


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class PiecesAck(IslandScratch, unittest.TestCase):
    """Review #3: `ack` "oids" (the game does not hold these pieces) makes the next op send exactly them again."""
    TAG = "ack"

    def test_ack_resends(self):
        w = self.bound()
        ents = copy.deepcopy(self.ents)
        road = self.edit(ents, 10, 15.0)
        fin = T.op(w, self.build, self.layer, ents, [road["id"]], 2, self.out)
        sent = [s["oid"] for s in fin["sent"]]
        self.assertGreaterEqual(len(sent), 2, fin["sent"])
        json.dumps(sent)                                                  # (the editor sends them back as JSON)
        self.assertEqual(w.roads_ack(json.loads(json.dumps(sent[:2]))), {"ok": True, "unsure": 2})
        self.assertEqual(w.roads_ack(["no such piece"]), {"ok": True, "unsure": 0})
        again = T.op(w, self.build, self.layer, ents, [road["id"]], 3, self.out)      # nothing moved
        self.assertIsNone(again["settle"], again)
        self.assertEqual([s["oid"] for s in again["sent"]], sent[:2])
        self.assertEqual(again["payloads"], [], "no ground work: no curve moved")
        last = T.op(w, self.build, self.layer, ents, [road["id"]], 4, self.out)
        self.assertEqual((last.get("sent", []), last["pieces"]), ([], None), "held again: nothing to send")


def rebuilt_roads(r, dst, drawn=()):
    """The settle's roads location files of the binding's live curves, made by the build's own writer: r6_build.build_roads on the build's
    spec (as `r6_build.build`, the tracks step, calls it) with each road's curve file replaced by its live curve, and the specs `drawn` of the
    roads the build does not have. {game path: bytes}."""
    import contextlib
    import io
    import r6_build
    shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst)
    spec = read_json(os.path.join(r.build, "work", "tracks", "spec.json"))
    live = {cv["name"]: cv for cv in r.cvs}
    cfgs = []
    for cfg in spec["roads"] + list(drawn):
        cv = live[cfg.get("entity", cfg.get("name"))]
        p = os.path.join(dst, "%s.curve.json" % cv["name"])
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(cv, fh)
        cfg = dict(cfg, curve=p)
        for k in ("closed", "junctions"):                     # (road_curve puts the spec's on top: the live curve's are the new ones)
            cfg.pop(k, None)
            if k in cv:
                cfg[k] = cv[k]
        cfgs.append(cfg)
    out = os.path.join(dst, "out")
    with contextlib.redirect_stdout(io.StringIO()):
        r6_build.build_roads(cfgs, spec["road_location"], out)
    got = {}
    for d, _, names in os.walk(os.path.join(out, "locations")):
        for f in names:
            if f.endswith(".nl"):
                with open(os.path.join(d, f), "rb") as fh:
                    got[os.path.relpath(os.path.join(d, f), out).replace(os.sep, "/")] = fh.read()
    return got


def place(build, files):
    """A new build in the build folder as the settle's build leaves it: each out/ file of `files` {game path: bytes} replaced (os.replace: a
    hard link elsewhere, the dropzone's or the original build's, keeps the old bytes) and named with its sha1 in the manifest."""
    import hashlib
    mp = os.path.join(build, "manifest.json")
    man = read_json(mp)
    for rel, data in files.items():
        p = os.path.join(build, "out", *rel.split("/"))
        with open(p + ".new", "wb") as fh:
            fh.write(data)
        os.replace(p + ".new", p)
        man["files"][rel] = dict(man["files"][rel], sha1=hashlib.sha1(data).hexdigest(), size=len(data))
    with open(mp + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(man, fh)
    os.replace(mp + ".tmp", mp)


def with_blo(data, loc, fn):
    """The .nl bytes `data` with fn(root) applied to its .blo's parsed root (re-encoded by rtpc.build), the other entries as they are."""
    import rtpc
    from asset_test import sarc_write
    ents = []
    for n, d, s in lt_live.bundle_parts(data):
        if n == loc + ".blo":
            root = rtpc.parse(d)
            fn(root)
            d = rtpc.build(root)
        ents.append((n, d, None) if d is not None else (n, None, s))
    return sarc_write(ents)


def bump_array(oid):
    """fn for with_blo: the first non-empty per-point array of piece `oid` gets another first value (its CRC, world + spline, stays)."""
    import struct
    import objects_map
    import r6_build

    def fn(root):
        n = next(c for c in root.children if objects_map.oid_hex(c) == oid)
        for key, h, byte in r6_build.ROAD_ARRAYS:
            v = n.get(h)
            if v and struct.unpack_from("<I", v)[0]:
                b = bytearray(v)
                if byte:
                    b[4] ^= 1
                else:
                    struct.pack_into("<f", b, 4, struct.unpack_from("<f", b, 4)[0] + 0.25)
                n.set(h, bytes(b))
                fn.key = key
                return
        raise AssertionError("piece %s has no per-point array" % oid)
    return fn


def registry(r, drop=(), extra=None):
    """The `rl status` reply (no OIDs) of a game that applied every piece the binding sent (live = kept = the sent CRC), without `drop`, plus
    `extra` entries."""
    st = {o: {"live": r.held[o]["crc"], "kept": r.held[o]["crc"], "state": "live"} for o in r.road_of if o not in drop}
    return dict({"ok": True}, **st, **(extra or {}))


class HeldCase:
    """R2a (`roads_held`, fix_plan2.md): after a final live edit, the settle's roads location (the build's own writer on the live curves) is
    the file the game shows; a variant of it is not."""

    def edited(self, root=None):
        w = self.bound(root)
        ents = copy.deepcopy(self.ents)
        road = self.edit(ents, 10, 15.0)
        fin = T.op(w, self.build, self.layer, ents, [road["id"]], 2, self.out)
        self.assertIsNone(fin["settle"], fin)
        self.assertTrue(fin["sent"])
        files = rebuilt_roads(w.roads, os.path.join(SCRATCH, "test_%s_new" % self.TAG))
        self.assertEqual(len(files), 1, sorted(files))
        rel = next(iter(files))
        return w, rel, files[rel], [s["oid"] for s in fin["sent"]]

    def held(self, w, status):
        return w.roads_held({"op": "roads_held", "build": self.build, "status": status})


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class Held(HeldCase, IslandScratch, unittest.TestCase):
    TAG = "held"

    def test_equal_and_variants(self):
        import hashlib
        w, rel, data, sent = self.edited()
        r, loc = w.roads, rel[:-len(".nl")]
        rep = self.held(w, registry(r))
        self.assertEqual((rep["ok"], rep["live"], rep["reload"]), (True, {}, {}), "the build still holds the installed file: nothing to decide")
        self.assertNotEqual(data, r.raw[loc], "the edit changed the file")
        cases = [("equal", data, registry(r), None),
                 ("re-encoded", with_blo(data, loc, lambda root: None), registry(r), None),
                 ("a sent piece not confirmed", data, registry(r, drop=sent[:1]), "does not confirm"),
                 ("no registry", data, None, "registry was not read"),
                 ("one array differs", with_blo(data, loc, bump_array(sent[0])), registry(r), "other values than the game shows"),
                 ("a piece missing", with_blo(data, loc, lambda root: root.children.pop(0)), registry(r), "added or removed")]
        for label, new, status, why in cases:
            place(self.build, {rel: new})
            rep = self.held(w, status)
            if why is None:
                self.assertEqual((rep["live"], rep["reload"]), ({rel: hashlib.sha1(new).hexdigest()}, {}), label)
            else:
                self.assertEqual(rep["live"], {}, label)
                self.assertIn(why, rep["reload"].get(rel, ""), (label, rep["reload"]))
        # a kept entry this binding did not make (another editor process's edit, arrays the CRC cannot show): the binding's view of one sent
        # piece is dropped, the DLL still keeps it
        place(self.build, {rel: data})
        other = sent[0]
        road = r.road_of.pop(other)
        try:
            self.assertIn("did not send", self.held(w, registry(r, extra={other: {"live": r.held[other]["crc"], "kept": r.held[other]["crc"],
                                                                                   "state": "live"}}))["reload"][rel])
            self.assertIn("not sent live", self.held(w, registry(r))["reload"][rel], "no entry either: the file is not the game's")
        finally:
            r.road_of[other] = road
        w.roads_release()                                     # (the settle's order: released while it builds; the op still answers)
        place(self.build, {rel: data})
        self.assertEqual(self.held(w, registry(r))["live"], {rel: hashlib.sha1(data).hexdigest()})


@unittest.skipUnless(os.path.exists(os.path.join(TWO_ROADS, "manifest.json")), "no build with two open roads (build/rl_inc/rp/build)")
class Drawn(unittest.TestCase):
    """A road drawn since the install: its pieces go to the game as objects (bundles for `lo add`), later edits as `rl set`, and the settle's
    file, which holds them too, is the one the game shows (no reload)."""

    def setUp(self):
        self.build = scratch_build(TWO_ROADS, os.path.join(SCRATCH, "test_drawn_build"))
        self.out = os.path.join(SCRATCH, "test_drawn")
        shutil.rmtree(self.out, ignore_errors=True)
        self.layer, self.ents = T.lines_of(self.build)
        self.w = lt_live.Worker([os.path.join(self.build, "out")], True, 64)
        self.bundles = {"dir": os.path.join(self.out, "dz"), "path": "editor/live/ptest"}
        self.stroke = 0
        self.assertIsNone(self.op(self.ents, [])["settle"])
        a = next(e for e in self.ents if e["name"] == "road")
        self.new = copy.deepcopy(a)
        self.new.update(id="ent_drawn", name="drawn")
        self.new["props"].pop("junctions", None)
        for p in self.new["props"]["points"]:
            p[2] += 40.0

    def op(self, ents, changed, **kw):
        self.stroke += 1
        kw.setdefault("bundles", self.bundles)
        return self.w.roads_op(dict({"op": "roads", "build": self.build, "layer": self.layer, "entities": copy.deepcopy(ents), "changed": changed,
                                     "stroke": self.stroke, "out": self.out}, **kw))

    def objects(self, rep):
        """{oid: node} of the objects the reply's bundles make, read as the game reads them (one .epe entry named like its .ee)."""
        import objects_map
        import rtpc
        got = {}
        for b in rep["objects"]["add"]:
            with open(os.path.join(self.bundles["dir"], *b["bundle"].split("/")), "rb") as fh:
                parts = lt_live.bundle_parts(fh.read())
            self.assertEqual([p[0] for p in parts], [b["bundle"][:-3] + ".epe"])
            nodes = rtpc.parse(parts[0][1]).children
            self.assertEqual(sorted(b["oids"]), sorted(objects_map.oid_hex(n) for n in nodes))
            self.assertEqual({b["loc"]}, {self.w.roads.loc_cfg["location"]})
            got.update({objects_map.oid_hex(n): n for n in nodes})
        return got

    def cfg(self, e):
        from steps import tracks
        b, cs, _ = self.w.roads.specs(lt_live.saved_types([e]))
        return [tracks.road_cfg(b, f, cv, cp) for f, cv, cp in cs]

    def settled(self, e):
        """The settle's roads file with the drawn road `e`, in the build folder; `roads_held`'s answer to a game that did what it was sent."""
        files = rebuilt_roads(self.w.roads, os.path.join(SCRATCH, "test_drawn_new"), self.cfg(e))
        self.old = {rel: self.w.roads.raw[rel[:-3]] for rel in files}
        place(self.build, files)
        r = self.w.roads
        st = {o: {"live": r.held[o]["crc"], "kept": r.held[o]["crc"] if o not in r.added or r.held[o]["crc"] != r.added[o]["crc"] else None}
              for o in r.road_of}
        return files, lambda **more: self.w.roads_held({"build": self.build, "status": dict({"ok": True}, **dict(st, **more))}), st

    def test_drawn_edited_settled(self):
        import rtpc
        r = self.w.roads
        rep = self.op(self.ents + [self.new], ["ent_drawn"], preview=True)
        self.assertEqual((rep["settle"], rep["objects"] if "objects" in rep else None, r.added), (None, None, {}), "a preview makes no object")
        rep = self.op(self.ents + [self.new], ["ent_drawn"])
        self.assertIsNone(rep["settle"], rep)
        self.assertTrue(rep["payloads"] and rep["material_pending"] and rep["pieces"] is None, "its bed and its material as any edit's")
        self.assertIsNone(rep["graph"], "traffic comes with the settle's graph")
        self.assertEqual(rep["objects"]["rm"], [])
        got = self.objects(rep)
        files, held, _ = self.settled(self.new)
        rel, data = next(iter(files.items()))
        blo = next(d for n, d, _ in lt_live.bundle_parts(data) if n.endswith(".blo"))
        import objects_map
        built = {objects_map.oid_hex(n): n for n in rtpc.parse(blo).children}
        for oid, n in got.items():
            self.assertEqual((n.name, n.props), (built[oid].name, built[oid].props), "the object the build writes")
        h = held()
        self.assertEqual((list(h["live"]), h["reload"]), ([rel], {}), "the settle's file is what the game shows")
        oid = next(iter(got))
        for label, more, why in (("not in the game", {oid: {"live": None, "kept": None}}, "does not confirm"),
                                 ("another curve", {oid: {"live": "00000000", "kept": None}}, "does not confirm")):
            self.assertIn(why, held(**more)["reload"][rel], label)
        place(self.build, self.old)                           # (the settle did not go through: the installed build again)
        # a point moved: `rl set` on the live objects, against the bundle's values (what a stream-in brings back)
        ed = copy.deepcopy(self.new)
        ed["props"]["points"][0][0] += 6.0
        rep = self.op(self.ents + [ed], ["ent_drawn"])
        self.assertTrue(rep["pieces"] and rep["objects"] is None, rep)
        with open(rep["pieces"], "rb") as fh:
            _, ps = lt_live.read_pieces(fh.read())
        self.assertEqual({p["oid"]: p["file_crc"] for p in ps}, {p["oid"]: r.added[p["oid"]]["crc"] for p in ps})
        place(self.build, files)
        self.assertIn("other values", held()["reload"][rel], "the file holds the road as it was")
        _, held, _ = self.settled(ed)
        self.assertEqual(held()["reload"], {})
        # the settle's file without it (drawn while it built)
        bump_array(next(o for o in built if o not in got))(root := rtpc.parse(blo))
        root.children = [c for c in root.children if objects_map.oid_hex(c) not in got]
        place(self.build, {rel: with_blo(data, rel[:-3], lambda r_: setattr(r_, "children", root.children))})
        self.assertIn("drawn since", held()["reload"][rel])

    def test_shape_flags_and_undo(self):
        r = self.w.roads
        n0 = len(self.op(self.ents + [self.new], ["ent_drawn"])["objects"]["add"][0]["oids"])
        same = self.op(self.ents + [self.new], ["ent_drawn"])
        self.assertEqual((same["pieces"], same["objects"], same["payloads"]), (None, None, []), "sent again: nothing to do")
        more = copy.deepcopy(self.new)
        more["props"]["segments"] = n0 + 1
        rep = self.op(self.ents + [more], ["ent_drawn"])
        self.assertIsNone(rep["settle"], rep)
        self.assertEqual((len(rep["objects"]["add"][0]["oids"]), rep["objects"]["rm"]), (1, []), "one more piece: one more object")
        rep = self.op(self.ents + [self.new], ["ent_drawn"])
        self.assertEqual((rep["objects"]["add"], len(rep["objects"]["rm"])), ([], 1))
        for k, v in (("preset", next(p for p in ("Asphalt 1 Lane: Randomized", "Asphalt 2 Lanes") if p != self.new["props"].get("preset"))), ("no_traffic", True)):
            more = copy.deepcopy(self.new)
            more["props"][k] = v
            rep = self.op(self.ents + [more], ["ent_drawn"])
            self.assertEqual((rep["settle"], len(rep["objects"]["add"][0]["oids"])), (None, n0), "%s: every piece is made again" % k)
        named = dict(copy.deepcopy(more), name="other_name")
        rep = self.op(self.ents + [named], ["ent_drawn"])
        self.assertEqual((len(rep["objects"]["add"][0]["oids"]), rep["objects"]["rm"], {a["road"] for a in r.added.values()}), (n0, [], {"other_name"}),
                         "renamed: the same ids, other names")
        gone = sorted(r.added)
        rep = self.op(self.ents, ["ent_drawn"], preview=True)
        self.assertEqual((rep["settle"], sorted(r.added)), (None, gone))
        rep = self.op(self.ents, ["ent_drawn"])
        self.assertEqual((rep["objects"], r.added, r.live_corridors), ({"rm": gone, "rows": [], "new": [], "add": []}, {}, {}), "taken back: the build's state again")
        self.assertTrue(rep["payloads"], "its bed goes")
        self.assertFalse(any(np.any(t) for t in self.w.tiles.values()), "the ground is the installed one")

    def test_join_ack_and_refusals(self):
        r = self.w.roads
        a = next(e for e in self.ents if e["name"] == "road")
        j = copy.deepcopy(self.new)
        j["props"]["points"][0] = list(a["props"]["points"][-1])
        j["props"]["junctions"] = [{"at": "start", "to": {"road": "road", "point": len(a["props"]["points"]) - 1}}]
        rep = self.op(self.ents + [j], ["ent_drawn"])
        self.assertEqual((rep["settle"], rep["later"]), (None, "a junction was added"), "joined to a road of the build: the surface now, the junction later")
        self.assertTrue(rep["objects"]["add"])
        oids = rep["objects"]["add"][0]["oids"]
        self.assertEqual(self.w.roads_ack(oids), {"ok": True, "unsure": len(oids)})
        rep = self.op(self.ents + [j], [])
        self.assertEqual(sorted(rep["objects"]["add"][0]["oids"]), sorted(oids), "not in the game: made again")
        self.assertFalse(r.unsure or r.resend)
        # another road moves: the drawn one stays, and the graph of the built ones can be written
        ed = copy.deepcopy(self.ents)
        b = next(e for e in ed if e["name"] == "road_2")
        b["props"]["points"][0][0] += 4.0
        rep = self.op(ed + [j], [b["id"]])
        self.assertTrue(rep["settle"] is None and rep["pieces"] and rep["objects"] is None, rep)
        self.assertEqual(rep["graph"], "reload")
        self.assertIsNone(self.w.roads_graph({"op": "roads_graph", "out": self.out, "stroke": 9})["settle"])
        # what does not follow live
        rep = self.op(ed + [j], [], bundles=None)
        self.assertNotIn("added, removed", rep["settle"] or "", "nothing new to make")
        self.assertIn("added, removed", self.op(ed + [j, dict(self.new, id="ent_3", name="third")], ["ent_3"], bundles=None)["settle"])
        self.assertIn("added, removed", self.op([e for e in ed if e["name"] != "road_2"] + [j], [b["id"]])["settle"], "a road of the build is gone")
        self.assertEqual({x["road"] for x in r.added.values()}, {"drawn"}, "refused: nothing changed")

    def test_first_road(self):
        """A layer without a road in the installed build: the game has no roads location, the pieces stand in a live one until the settle."""
        import glob
        import propfile
        import r6_build
        import rtpc
        hdir = os.path.join(self.build, "work", "heightmap")
        for f in glob.glob(os.path.join(hdir, "*.curve.json")) + [os.path.join(hdir, "curves.txt"), os.path.join(self.build, "work", "tracks", "spec.json")]:
            if os.path.exists(f):
                os.remove(f)
        loc_cfg = self.w.roads.loc_cfg
        loc, idx = loc_cfg["location"], os.path.join(self.build, "out", *loc_cfg["index"].split("/"))
        with open(idx, "rb") as fh:
            node = propfile.Reader(fh.read()).node()
        del node["children"][r6_build.HX(loc)]
        with open(idx + ".new", "wb") as fh:
            fh.write(propfile.write_node(node))
        os.replace(idx + ".new", idx)
        self.w = lt_live.Worker([os.path.join(self.build, "out")], True, 64)
        rep = self.op([self.new], ["ent_drawn"], bundles=None)
        self.assertIn("added, removed", rep["settle"])
        rep = self.op([self.new], ["ent_drawn"])
        r = self.w.roads
        self.assertIsNone(rep["settle"], rep)
        self.assertEqual(r.built, set())
        self.assertEqual((r.loc_cfg["location"], r.loc_cfg["index"]), (loc, loc_cfg["index"]), "where the settle puts it")
        new, = rep["objects"]["new"]
        self.assertIn("/jc3mod_live/", new["title"])
        self.assertEqual([(b["loc"], b["stand_in"]) for b in rep["objects"]["add"]], [(new["title"], True)])
        with open(new["file"], "rb") as fh:
            (name, blo, _), = lt_live.bundle_parts(fh.read())
        self.assertEqual((name, rtpc.parse(blo).children), (new["title"] + ".blo", []), "an empty location")
        with open(new["locadd"], "rb") as fh:
            row, = propfile.Reader(fh.read()).node()["children"].values()
        import objects_place
        lo, hi = objects_place.row_values(row)[:2]
        P = np.array([p for p in next(cv for cv in r.cvs if cv["name"] == "drawn")["points"]], float)
        self.assertTrue((lo[[0, 2]] <= P[:, [0, 2]].min(0)).all() and (hi[[0, 2]] >= P[:, [0, 2]].max(0)).all(), "its row holds the road")
        second = copy.deepcopy(self.new)
        second.update(id="ent_2", name="second")
        for p in second["props"]["points"]:
            p[2] += 400.0
        rep = self.op([self.new, second], ["ent_2"])
        self.assertEqual((rep["objects"]["new"], {b["loc"] for b in rep["objects"]["add"]}), ([], {new["title"]}), "the same live location again")
        self.assertEqual([x["title"] for x in rep["objects"]["rows"]], [new["title"]], "and its row grows")
        rep = self.op([], ["ent_drawn", "ent_2"])
        self.assertEqual((rep["settle"], r.added), (None, {}))
        import sync_plan
        saved = sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE
        sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE = (lambda cmd: True), (lambda: False)
        try:
            doc = sync_plan.plan(self.build, self.build, out_dir=os.path.join(self.out, "plan"), stand_ins=[new["title"]])
        finally:
            sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE = saved
        self.assertEqual([c["cmd"] for c in doc["commands"]], ["lo rm tag=%s handover" % new["title"], "world locenable %s 0" % new["title"]])
        self.assertEqual(fake_sync(doc, refuse="lo rm")[0], [c["cmd"] for c in doc["commands"]], "nothing there any more: the plan goes on")
        self.assertLessEqual(len("tag=" + new["title"]), 64, "a tag the mod takes (live_locations_math.h)")

    def test_rows_grow_with_the_road(self):
        r = self.w.roads
        far = copy.deepcopy(self.new)
        rep = self.op(self.ents + [far], ["ent_drawn"])
        import objects_place
        lo, hi = objects_place.row_values(r.row(r.loc_cfg["location"]))[:2]
        for row in rep["objects"]["rows"]:
            self.assertTrue((np.array(row["lo"]) <= lo + 0.01).all() and (np.array(row["hi"]) >= hi - 0.01).all(), "never smaller than the built row")
        for p in far["props"]["points"]:
            p[2] += 900.0
        rep = self.op(self.ents + [far], ["ent_drawn"])
        self.assertIsNone(rep["settle"], rep)
        z = [q[2] for q in next(cv for cv in r.cvs if cv["name"] == "drawn")["points"]]
        row, = rep["objects"]["rows"]
        self.assertTrue(rep["pieces"] and not rep["objects"]["add"], "the same objects, moved")
        self.assertTrue(row["lo"][2] <= min(lo[2], *z) and row["hi"][2] >= max(z), "the location streams where the road is")
        self.assertGreater(row["near"], (row["hi"][2] - row["lo"][2]) / 2)
        self.assertIsNone(self.op(self.ents + [far], ["ent_drawn"])["objects"], "told once")


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class HeldInstalled(HeldCase, IslandScratch, unittest.TestCase):
    """The same through the install layout (the merger's dropzone and special-mods, a profile): the plan of installing the new build keeps the
    roads location's reload with "unless", `game_link.py sync` skips it once the install wrote those bytes."""
    TAG = "held_dz"

    def test_plan_skips_the_held_location(self):
        import hashlib
        import sync_plan
        dst = os.path.join(SCRATCH, "test_held_dz_layout")
        dz = stand_in(self.build, dst)
        old = os.path.join(dst, "installed_manifest.json")       # (the install's side of the plan)
        shutil.copy2(os.path.join(self.build, "manifest.json"), old)
        w, rel, data, sent = self.edited(dz)
        sha = hashlib.sha1(data).hexdigest()
        place(self.build, {rel: data})
        rep = self.held(w, registry(w.roads))
        self.assertEqual((rep["live"], rep["reload"]), ({rel: sha}, {}))
        saved = (sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE, sync_plan.DROPZONE)
        sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE, sync_plan.DROPZONE = (lambda cmd: True), (lambda: False), dz
        try:
            doc = sync_plan.plan(old, self.build, out_dir=os.path.join(dst, "plan"), live=rep["live"])
            cmd = [c for c in doc["commands"] if c["cmd"].startswith("reload locations")]
            self.assertEqual([(c["cmd"], c.get("unless")) for c in cmd],
                             [("reload locations " + rel[:-len(".nl")], [{"file": os.path.join(dz, *rel.split("/")), "sha1": sha}])])
            self.assertEqual(fake_sync(doc)[0], [cmd[0]["cmd"]], "before the install the dropzone holds the old file: reload")
            p = os.path.join(dz, *rel.split("/"))
            with open(p + ".new", "wb") as fh:                  # the install (a new file in place of the link)
                fh.write(data)
            os.replace(p + ".new", p)
            self.assertEqual(fake_sync(doc), ([], [cmd[0]["cmd"]]))
        finally:
            sync_plan.DLL_PROBE, sync_plan.RESTREAM_PROBE, sync_plan.DROPZONE = saved
        self.assertEqual(self.held(w, registry(w.roads))["live"], {}, "installed now: the game's file, nothing to decide")
        with open(p + ".new", "wb") as fh:                      # a dropzone file the binding did not read (another install): reload
            fh.write(data + b"\0")
        os.replace(p + ".new", p)
        self.assertIn("not the one the live pieces were made against", self.held(w, registry(w.roads))["reload"][rel])
        mp = os.path.join(dst, "special-mods", next(d for d in os.listdir(os.path.join(dst, "special-mods")) if not d.startswith(("_", "profiles"))), "mod.json")
        with open(mp, "w", encoding="utf-8") as fh:             # another install of the project than the binding's
            json.dump({"build_hash": "1" * 40}, fh)
        self.assertIn("another install", self.held(w, registry(w.roads))["reload"][rel])


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass (build/hm_island or build/rl47/island)")
class Transaction(IslandScratch, unittest.TestCase):
    """Review #3: a final op that raises in its last step changes nothing (pieces held, pending, the crossing hints' lines, the TOTAL tiles,
    the patch states, the graph and material state); the same op afterwards gives what a worker that never failed gives. A builder tool's
    SystemExit is a settle, not the end of the worker."""
    TAG = "transaction"

    def state(self, w):
        r = w.roads
        return ({k: t.tobytes() for k, t in w.tiles.items()}, {k: lt_live.piece_key(v) for k, v in r.held.items()}, set(r.pending),
                set(r.unsure), list(r.material_rects), set(r.graph_roads), r.graph_reload, json.dumps(r.live_corridors, sort_keys=True),
                {k: (dict(st.installed), st.edited) for k, st in w.states.items()}, json.dumps([cv["points"] for cv in r.cvs]),
                r.lines.cvs is r.cvs, sorted(r.lines.done), sorted(r.lines.boxes))

    def test_failed_op_changes_nothing(self):
        import r6_build
        outs = [os.path.join(self.out, n) for n in ("a", "b")]
        ws = []
        for o in outs:
            w = lt_live.Worker([os.path.join(self.build, "out")], True, 64)
            T.op(w, self.build, self.layer, copy.deepcopy(self.ents), [], 1, o)
            ents = copy.deepcopy(self.ents)
            T.op(w, self.build, self.layer, ents, [self.edit(ents, 10, 15.0)["id"]], 2, o)
            ws.append((w, ents))
        (a, ents), (b, ents_b) = ws
        road = self.edit(ents, 22, 9.0)
        self.edit(ents_b, 22, 9.0)
        before = self.state(a)
        real = a.emit

        def boom(*args, **kw):
            real(*args, **kw)
            raise RuntimeError("disk full")
        a.emit = boom
        with self.assertRaises(RuntimeError):
            T.op(a, self.build, self.layer, ents, [road["id"]], 3, outs[0])
        del a.emit
        self.assertEqual(self.state(a), before, "a failed op changed the worker")
        ra = T.op(a, self.build, self.layer, ents, [road["id"]], 3, outs[0])
        rb = T.op(b, self.build, self.layer, ents_b, [road["id"]], 3, outs[1])
        self.assertEqual(self.state(a), self.state(b))
        self.assertEqual([s["oid"] for s in ra["sent"]], [s["oid"] for s in rb["sent"]])
        self.assertEqual([(p["x"], p["z"]) for p in ra["payloads"]], [(p["x"], p["z"]) for p in rb["payloads"]])
        for pa, pb in zip(ra["payloads"], rb["payloads"]):
            ma, xa = lt_live.read_payload(open(pa["path"], "rb").read())
            mb, xb = lt_live.read_payload(open(pb["path"], "rb").read())
            self.assertEqual((ma["base"], xa), (mb["base"], xb))
        # a builder tool's sys.exit in the graph step: a settle, and the worker answers on
        real_update = r6_build.graph_update

        def refuse(*args, **kw):
            raise SystemExit("edge 3 is 7000 m long")
        r6_build.graph_update = refuse
        try:
            a.roads.graph_reload = True
            g = a.roads_graph({"stroke": 4, "out": outs[0]})
        finally:
            r6_build.graph_update = real_update
        self.assertIn("7000 m", g["settle"])
        self.assertIsNone(a.roads.graph)
        rep = T.op(a, self.build, self.layer, ents, [self.edit(ents, 12, 5.0)["id"]], 5, outs[0])
        self.assertIsNone(rep["settle"], rep)


class GraphCase:
    """RL-7: after each live edit the fast-path graph (`roads_graph`) equals, byte for byte, the road graph `r6_track.py build` (the tracks
    step's writer) makes from the worker's live roads; the final reply's policy says "reload" exactly when a graph node moved."""
    BUILD, GRID, TAG, ENV = None, 64, None, False

    def edits(self, w, ents, road):
        raise NotImplementedError

    def test_fast_path_equals_full_write(self):
        import r6_build
        import r6_track
        out = os.path.join(SCRATCH, "test_%s" % self.TAG)
        shutil.rmtree(out, ignore_errors=True)
        env = T.world_env(self.BUILD) if self.ENV else ""
        layer, ents0 = T.lines_of(self.BUILD)
        w = lt_live.Worker([os.path.join(self.BUILD, "out")], True, self.GRID)
        rep = T.op(w, self.BUILD, layer, ents0, [], 1, out)
        self.assertIsNone(rep["graph"])
        self.assertEqual(w.roads_graph({"stroke": 1, "out": out})["graph"], None, "nothing to write")
        ents = copy.deepcopy(ents0)
        road = self.pick(ents)
        for stroke, (mode, edit, node) in enumerate(self.edits(w, ents, road), 2):
            edit()
            fin = T.op(w, self.BUILD, layer, ents, [road["id"]], stroke, out)
            self.assertIsNone(fin["settle"], fin)
            if node is not None:                                          # (an insert moves a node only when a cut lands on another point)
                self.assertEqual(fin["graph_node_moved"], node, mode)
            self.assertEqual(fin["graph"], "reload" if fin["graph_node_moved"] else "settle", mode)
            g = w.roads_graph({"stroke": stroke, "out": out})
            self.assertIsNone(g["settle"], g)
            self.assertEqual(bool(g["nodes_moved"]), fin["graph_node_moved"], "%s: the policy says what the graph says" % mode)
            self.assertIsNone(w.roads.graph_state(), "written")
            t = time.perf_counter()
            T.rebuild_blo(w.roads, os.path.join(out, "full"), env)
            full = open(os.path.join(out, "full", *r6_build.ROAD_GRAPH.split("/")), "rb").read()
            print("  %s %s: roads_graph %s, %d edges, %d nodes moved, %d samples; full write (r6_track.py build) %.1f s" % (
                self.TAG, mode, json.dumps(g["ms"]), g["edges"], g["nodes_moved"], g["samples"], time.perf_counter() - t), flush=True)
            with open(g["graph"], "rb") as fh:
                got = fh.read()
            self.assertEqual(len(got), len(full), mode)
            self.assertTrue(got == full, "%s: the fast-path graph differs from the full write" % mode)
        self.assertNotEqual(full, open(os.path.join(self.BUILD, "out", *r6_build.ROAD_GRAPH.split("/")), "rb").read())
        del r6_track

    @staticmethod
    def inner(w, name):
        """A control point of road `name` that is no cut and no cut's neighbour (moving it moves no graph node)."""
        k = next(i for i, cv in enumerate(w.roads.cvs) if cv["name"] == name)
        cuts = set(w.roads.nets[k]["cuts"])
        n = len(w.roads.nets[k]["points"])
        return next(i for i in range(2, n - 2) if not ({i - 1, i, i + 1} & cuts))


class IslandEdits:
    BUILD, GRID, TAG, ENV = ISLAND, 64, "island_graph", False

    def pick(self, ents):
        return next(e for e in ents if e["kind"] == "road")

    def edits(self, w, ents, road):
        P = road["props"]["points"]
        i = self.inner(w, road["name"])
        cuts = sorted(w.roads.nets[next(k for k, cv in enumerate(w.roads.cvs) if cv["name"] == road["name"])]["cuts"])

        def move():
            P[i] = [P[i][0] + 15.0, P[i][1], P[i][2] + 5.0]

        def cut():
            c = cuts[1]
            P[c] = [P[c][0] + 8.0, P[c][1], P[c][2]]

        def insert():
            m = [(P[20][k] + P[21][k]) / 2 for k in range(3)]
            T.insert_point(ents, road["name"], 21, [m[0] + 12.0, m[1], m[2] + 6.0])
        return [("inner move", move, False), ("cut point move", cut, True), ("insert", insert, None)]


class EuropeEdits:
    BUILD, GRID, TAG, ENV = EUROPE, 128, "europe_graph", True

    def pick(self, ents):
        return next(e for e in ents if e["name"] == T.EU_ROAD)

    def edits(self, w, ents, road):
        P = road["props"]["points"]
        i = self.inner(w, T.EU_ROAD)

        def move():
            P[i] = [P[i][0] + 30.0, P[i][1], P[i][2]]

        def insert():
            m = [(P[32][k] + P[33][k]) / 2 for k in range(3)]
            T.insert_point(ents, T.EU_ROAD, 33, [m[0] + 25.0, m[1], m[2]])

        def extend():
            P.append([P[-1][0] + 60.0, P[-1][1], P[-1][2]])
        return [("inner move", move, False), ("insert", insert, None), ("extend", extend, True)]


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass and manifest (build/hm_island or build/rl47/island)")
class IslandGraph(IslandEdits, GraphCase, unittest.TestCase):
    pass


@unittest.skipUnless(T.HAVE_EUROPE, "no build/europe65_final")
class EuropeGraph(EuropeEdits, GraphCase, unittest.TestCase):
    pass


GAME = os.path.dirname(WS)


def vanilla_graph():
    """Vanilla's global/roadgraph.roadgraphc (build/assets.db), or None."""
    sys.path.insert(0, os.path.join(WS, "tools"))
    from modmerge import cli
    from modmerge.vanilla import NoVanilla
    import r6_build
    v = cli.make_vanilla(None)
    return None if isinstance(v, NoVanilla) else v.read(r6_build.ROAD_GRAPH)


def merged(vanilla, inputs):
    """The road graph the merger installs for these (mod name, bytes) inputs in this order (tools/modmerge/ad_graph.py, its own adapter)."""
    import r6_build
    from modmerge import ad_graph
    m = ad_graph.RoadGraphAdapter().merge(r6_build.ROAD_GRAPH, vanilla, inputs, {})
    return m.data if m.data is not None else dict(inputs)[m.source]


class MergedCase:
    """Review #2: on a profile that merges road graphs (the editor's: hm_island + isla_nicla; Europe's: blank_world + europe65) the game holds
    the merger's file. The worker starts from that file (the dropzone's), and after each live edit `roads_graph` equals, byte for byte, the
    merger's merge of the full write of the live roads (`r6_track.py build`) with the other project's graph, in either mod order."""
    PARTNER, ORDERS = None, ()

    def test_fast_path_equals_the_merge(self):
        import r6_build
        V = vanilla_graph()
        if V is None:
            self.skipTest("no build/assets.db (vanilla road graph)")
        pp = os.path.join(GAME, "special-mods", self.PARTNER, *r6_build.ROAD_GRAPH.split("/"))
        if not os.path.exists(pp):
            self.skipTest("no %s" % pp)
        other = open(pp, "rb").read()
        own0 = open(os.path.join(self.BUILD, "out", *r6_build.ROAD_GRAPH.split("/")), "rb").read()
        env = T.world_env(self.BUILD) if self.ENV else ""
        layer, ents0 = T.lines_of(self.BUILD)
        for oi, order in enumerate(self.ORDERS):
            out = os.path.join(SCRATCH, "test_%s_merged_%d" % (self.TAG, oi))
            shutil.rmtree(out, ignore_errors=True)
            t = time.perf_counter()
            M0 = merged(V, [(m, own0 if m == "own" else other) for m in order])
            print("  %s %s: the profile's merge %.1f s" % (self.TAG, "<".join(order), time.perf_counter() - t), flush=True)
            self.assertNotEqual(M0, own0, "a merge, not the project's file")
            dz = stand_in(self.BUILD, os.path.join(out, "layout"), graph=M0, full=False)
            w = lt_live.Worker([dz, os.path.join(self.BUILD, "out")], True, self.GRID)
            self.assertIsNone(T.op(w, self.BUILD, layer, ents0, [], 1, out)["settle"])
            ents = copy.deepcopy(ents0)
            road = self.pick(ents)
            for stroke, (mode, edit, node) in enumerate(self.edits(w, ents, road), 2):
                edit()
                fin = T.op(w, self.BUILD, layer, ents, [road["id"]], stroke, out)
                self.assertIsNone(fin["settle"], fin)
                g = w.roads_graph({"stroke": stroke, "out": out})
                self.assertIsNone(g["settle"], g)
                T.rebuild_blo(w.roads, os.path.join(out, "full"), env)
                full = open(os.path.join(out, "full", *r6_build.ROAD_GRAPH.split("/")), "rb").read()
                t = time.perf_counter()
                want = merged(V, [(m, full if m == "own" else other) for m in order])
                got = open(g["graph"], "rb").read()
                print("  %s %s %s: roads_graph %s, the merger's merge of the full write %.1f s, %d bytes" % (
                    self.TAG, "<".join(order), mode, json.dumps(g["ms"]), time.perf_counter() - t, len(want)), flush=True)
                self.assertEqual(len(got), len(want), mode)
                self.assertTrue(got == want, "%s %s: the live graph differs from the merger's" % ("<".join(order), mode))


@unittest.skipUnless(ISLAND is not None, "no island build with its LOD 9 pass and manifest (build/hm_island or build/rl47/island)")
class IslandMergedGraph(IslandEdits, MergedCase, GraphCase, unittest.TestCase):
    TAG, PARTNER, ORDERS = "island_graph", "isla_nicla", (("own", "isla_nicla"), ("isla_nicla", "own"))
    test_fast_path_equals_full_write = None

    def test_shared_node_waits_for_the_settle(self):
        """Another mod's road meeting ours at a node (the merger joins nodes by position): moving that node is the merge's to decide."""
        import r6_build
        from avadf import encode_instances
        V = vanilla_graph()
        if V is None:
            self.skipTest("no build/assets.db (vanilla road graph)")
        own0 = open(os.path.join(self.BUILD, "out", *r6_build.ROAD_GRAPH.split("/")), "rb").read()
        adf, lib, vals = r6_build.load_adf(own0)
        net = read_json(os.path.join(self.BUILD, "work", "tracks", "network.json"))
        gids = [gid for r in net["roads"] for gid in r["edges"]]
        first = r6_build.network_first(vals, gids)
        em = r6_build._items(vals[0]["EdgeMap"])
        r6_build._setall(vals[0]["EdgeMap"], em[:first] + [v + 1 for v in em[first:]])    # the same roads under other ids: another mod
        encode_instances(adf, vals, lib)
        twin = adf.to_bytes()
        out = os.path.join(SCRATCH, "test_island_graph_shared")
        shutil.rmtree(out, ignore_errors=True)
        dz = stand_in(self.BUILD, os.path.join(out, "layout"), graph=merged(V, [("own", own0), ("twin", twin)]), full=False)
        layer, ents0 = T.lines_of(self.BUILD)
        w = lt_live.Worker([dz, os.path.join(self.BUILD, "out")], True, self.GRID)
        T.op(w, self.BUILD, layer, ents0, [], 1, out)
        ents = copy.deepcopy(ents0)
        road = self.pick(ents)
        steps = dict((m, e) for m, e, _ in self.edits(w, ents, road))
        steps["cut point move"]()
        fin = T.op(w, self.BUILD, layer, ents, [road["id"]], 2, out)
        self.assertEqual(fin["graph"], "reload")
        g = w.roads_graph({"stroke": 2, "out": out})
        self.assertIn("shared with a road outside the network", g["settle"] or "", g)
        self.assertIsNone(g["graph"])


@unittest.skipUnless(T.HAVE_EUROPE, "no build/europe65_final")
class EuropeMergedGraph(EuropeEdits, MergedCase, GraphCase, unittest.TestCase):
    TAG, PARTNER, ORDERS = "europe_graph", "blank_world", (("blank_world", "own"),)
    test_fast_path_equals_full_write = None


def file_junctions(path):
    """The "junctions" of an RLP1 piece file (build/rl9/contract.md §1), each with its palette read from the data: {oid: meta + "pal"}."""
    with open(path, "rb") as fh:
        meta, body = lt_live.unpack(fh.read(), lt_live.RLP1)
    out = {}
    for j in meta.get("junctions") or []:
        pal = None
        if j["show"]:
            pal = np.frombuffer(body, "<f4", 12 * j["palette"]["n"], j["palette"]["offset"]).reshape(-1, 12)
        out[j["oid"]] = dict(j, pal=pal)
    return out


def junction_registry(r):
    """`rl status` entries of a game that applied every junction the binding sent (contract.md §3)."""
    return {o: {"kind": "junction", "live": h["crc"], "kept": h["crc"], "state": "live", "hidden": not h["show"]} for o, h in r.jheld.items()}


@unittest.skipUnless(HAVE_EUROPE_PASS, "no build/europe65_final")
class EuropeJunctions(unittest.TestCase):
    """RL-9 worker (rl9-junction.md §5.4 item 1, build/rl9/contract.md) on Europe's T junction b0e56b3d5192 (europe65_eu_0013.junction25,
    rl9's in-game spot) and its neighbour 2cc9bec1f21a (junction27): the junctions in the piece file are what the next build writes, the
    held ones are not sent again, `ack` false sends one again, a bend past the model's limit hides one, the undo shows it in its installed
    pose, the settle's file of a re-posed junction holds (§3.1) and an appearing one keeps its arms' installed fade (F1)."""
    J, J2, ROAD = "b0e56b3d5192", "2cc9bec1f21a", "eu_0013"

    def setUp(self):
        self.out = os.path.join(SCRATCH, "test_junctions")
        shutil.rmtree(self.out, ignore_errors=True)
        os.makedirs(self.out)

    def edit(self, ents, k, lateral):
        road = next(e for e in ents if e["name"] == self.ROAD)
        P = road["props"]["points"]
        a, b = np.array(P[k - 1], float), np.array(P[k + 1], float)
        t = (b - a) / np.linalg.norm(b - a)
        P[k] = [P[k][0] - lateral * t[2], P[k][1], P[k][2] + lateral * t[0]]
        return road

    def test_junction_round_trip(self):
        import junction_place as jp
        layer, ents0 = T.lines_of(EUROPE)
        w = lt_live.Worker([os.path.join(EUROPE, "out")], True, 128)
        rep = T.op(w, EUROPE, layer, ents0, [], 1, self.out)
        self.assertEqual(rep.get("sent_junctions", []), [])
        r = w.roads
        # 0. the road selected (warm): the binding's junctions at its nodes are planned now, not at the first release
        rid = next(e for e in ents0 if e["name"] == self.ROAD)["id"]
        wr = T.op(w, EUROPE, layer, ents0, [rid], 1, self.out, warm=True)
        self.assertGreaterEqual(wr["warm_junctions"], 2, wr)
        # 1. the junction point moved 3 m: both junctions on that road re-posed, as the next build writes them
        ents = copy.deepcopy(ents0)
        road = self.edit(ents, 25, 3.0)
        fin = T.op(w, EUROPE, layer, ents, [road["id"]], 2, self.out)
        self.assertIsNone(fin["settle"], fin)
        self.assertEqual(fin["junctions_settle"], [])
        self.assertEqual(sorted(j["oid"] for j in fin["sent_junctions"]), sorted([self.J, self.J2]))
        got = file_junctions(fin["pieces"])
        files = rebuilt_roads(r, os.path.join(SCRATCH, "test_junctions_new"))
        built = {}
        for rel, data in files.items():
            loc = rel[:-len(".nl")]
            blo = next(d for n, d, _ in lt_live.bundle_parts(data) if n == loc + ".blo")
            built.update({k: dict(v, rel=rel) for k, v in jp.installed(blo).items()})
        for oid in (self.J, self.J2):
            g, b = got[oid], built[oid]
            self.assertTrue(g["show"])
            self.assertEqual(np.asarray(g["world"], "<f4").tobytes(), b["world"].tobytes(), oid)
            self.assertEqual(g["pal"].tobytes(), np.ascontiguousarray(b["palette"], "<f4").tobytes(), oid)
            self.assertEqual(r.jheld[oid]["crc"], "%08x" % b["crc"])
            self.assertEqual(g["file_crc"], "%08x" % r.jfiles[g["loc"]][oid]["crc"])
        print("  junctions re-posed: %s, ms %s" % ([(o, got[o]["palette"]["n"]) for o in got], fin["ms"].get("junctions")), flush=True)
        # 2. the settle's file of that location holds (R2a with junctions): every piece and junction as sent, the DLL confirming
        rel = built[self.J]["rel"]
        loc = rel[:-len(".nl")]
        status = dict(registry(r), **junction_registry(r))
        self.assertIsNone(r.holds(loc, files[rel], status))
        self.assertIn("does not confirm", r.holds(loc, files[rel], {k: v for k, v in status.items() if k != self.J}))
        # 3. held: the same edit again sends no junction; `ack` false on one sends it again
        again = T.op(w, EUROPE, layer, copy.deepcopy(ents), [road["id"]], 3, self.out)
        self.assertEqual(again["sent_junctions"], [])
        self.assertEqual(w.roads_ack([self.J])["unsure"], 1)
        self.assertIn(self.J, r.unsure)
        self.assertIn("may not be in the game", r.holds(loc, files[rel], status))
        res = T.op(w, EUROPE, layer, copy.deepcopy(ents), [], 4, self.out)
        self.assertEqual([j["oid"] for j in res["sent_junctions"]], [self.J])
        self.assertNotIn(self.J, r.unsure)
        # 4. a bend past the model's limit near junction27 hides it, as the next build drops it
        bent = copy.deepcopy(ents)
        self.edit(bent, 26, 18.0)
        fb = T.op(w, EUROPE, layer, bent, [road["id"]], 5, self.out)
        hid = {j["oid"]: j["show"] for j in fb["sent_junctions"]}
        self.assertIs(hid.get(self.J2), False, fb["sent_junctions"])
        self.assertIsNone(file_junctions(fb["pieces"])[self.J2]["pal"])
        files_b = rebuilt_roads(r, os.path.join(SCRATCH, "test_junctions_bent"))
        nodes = set()
        for rel_b, data in files_b.items():
            blo = next(d for n, d, _ in lt_live.bundle_parts(data) if n == rel_b[:-len(".nl")] + ".blo")
            nodes |= set(jp.installed(blo))
        self.assertNotIn(self.J2, nodes, "the next build has no junction there either")
        # 5. the undo: both shown in their installed pose
        fu = T.op(w, EUROPE, layer, copy.deepcopy(ents0), [road["id"]], 6, self.out)
        gu = file_junctions(fu["pieces"])
        for oid in (self.J, self.J2):
            f = r.jfiles[gu[oid]["loc"]][oid]
            self.assertTrue(gu[oid]["show"])
            self.assertTrue(lt_live.same_junction(r.jheld[oid], {"show": True, "world": f["world"], "palette": f["palette"]}), oid)
        # 6. F1: a junction the installed build lacks appears with the edit (emulated: the installed node taken from the binding's files):
        #    settle "appears", and its arms keep the installed fade of that end, not the new cut
        jloc = next(lc for lc, d in r.jfiles.items() if self.J in d)
        gone = r.jfiles[jloc].pop(self.J)
        self.addCleanup(r.jfiles[jloc].__setitem__, self.J, gone)
        r.jheld.pop(self.J, None)
        fa = T.op(w, EUROPE, layer, copy.deepcopy(ents), [road["id"]], 7, self.out)
        self.assertEqual(len(fa["junctions_settle"]), 1, fa["junctions_settle"])
        row = fa["junctions_settle"][0]
        self.assertEqual(sorted(row), ["pos", "why"])                 # contract.md §4: {"pos": [x, z], "why"}
        self.assertEqual(len(row["pos"]), 2)
        self.assertIn("appears", row["why"])
        self.assertNotIn(self.J, {j["oid"] for j in fa["sent_junctions"]})
        with open(fa["pieces"], "rb") as fh:
            _meta, pieces = lt_live.read_pieces(fh.read())
        by = {p["oid"]: p for p in pieces}
        nb = {}
        for rel_n, data in files.items():                      # the next build's pieces of the 3 m edit (the cut a full build makes)
            blo = next(d for n, d, _ in lt_live.bundle_parts(data) if n == rel_n[:-len(".nl")] + ".blo")
            import r6_build
            import rtpc
            for n in rtpc.parse(blo).children:
                if lt_live.is_road_node(n):
                    v = r6_build.road_values(n)
                    nb[v["oid"]] = v
        arms = 0
        obj = next(o for o in r.old_junc[1].values() if jp.oid_of(jp.ident(o, [r.cfgs[n] for n in r.old_junc[0]])[1]) == self.J)
        cfg_order = [r.cfgs[n] for n in r.old_junc[0]]
        self.assertLess(float(np.hypot(row["pos"][0] - obj["pos"][0], row["pos"][1] - obj["pos"][2])), 5.0, "the row is at J's node")
        for ri, si, side in obj["arms"]:
            k = 0 if side == "min" else 1
            oid = next(p for p in nb.values() if p["name"] == "%s.road%d" % (cfg_order[ri].get("name"), si))["oid"]
            inst = r.installed_value(oid, by[oid]["loc"] if oid in by else r.loc_cfg["location"])
            if oid in by:
                self.assertEqual(np.float32(by[oid]["fade"][k]), np.float32(inst["fade"][k]), (oid, side))
                arms += 1
            self.assertNotEqual(np.float32(nb[oid]["fade"][k]), np.float32(inst["fade"][k]), "the new plan cuts it elsewhere")
        self.assertGreater(arms, 0)
        print("  F1: %d arm ends kept at the installed fade" % arms, flush=True)


if __name__ == "__main__":
    unittest.main()
