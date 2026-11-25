"""RL-10 worker tests: the baked trees, ridge trees and small plants a live road corridor clears (build/rl10/plan.md §6; lt_ground.veg_blocks,
lt_live.py `roads_veg`). From workspace/:  python -m unittest tools.editor.test_rl10 -v

Data (each part skipped when missing; read only, scratch in build/rl10/test_*):
- the island build with its terrain passes (test_rl47.ISLAND: build/hm_island), Europe build/europe65_final with its passes;
- vanilla-base: build/assets.db and test_t2's La Galera patch cache build/t2/test_cache (read only: new decodes go to a temp cache);
- the DLL's offline test build/rl10/mod/veg_test.exe (rl-dll's RL-10 build): run on the worker's own payload when present.
The rule is checked per record by brute force with the build's functions (terrain_gen.tree_room, terrain_gen_check.room_in_cell,
terrain_gen.plant_room) on the build's own run of the pass that made the file, not through veg_blocks.
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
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
import terrain_gen as tg  # noqa: E402
import terrain_gen_check as tgc  # noqa: E402
import terrain_gen_vanilla as tgv  # noqa: E402
import test_rl23 as T  # noqa: E402
import test_rl47 as R  # noqa: E402

SCRATCH = os.path.join(WS, "build", "rl10")
VEG_TEST = os.path.join(SCRATCH, "mod", "veg_test.exe")
ISLAND = R.ISLAND
HAVE_ISLAND10 = ISLAND is not None and lt_ground.pass_argv(ISLAND, 10) is not None
HAVE_EUROPE10 = R.HAVE_EUROPE_PASS and lt_ground.pass_argv(R.EUROPE, 10) is not None
T2_CACHE = os.path.join(WS, "build", "t2", "test_cache")
HAVE_VANILLA = os.path.exists(os.path.join(WS, "build", "assets.db")) and os.path.isdir(T2_CACHE)


def records(raw):
    return [raw[i:i + 24] for i in range(0, len(raw), 24)]


def rule_clears(H, key, raw):
    """bool per record of block `key`: the generated build's rule clears it (brute force, one record at a time)."""
    L, tx, tz, tl, name = key
    import worldlayout
    s = lt_ground.tile_size(tl)
    ox, oz = worldlayout.patch_origin(tx, tz, s)
    rec = np.frombuffer(raw, lt_ground.RECORD)
    x, z = tgv.record_xz(rec["x"], rec["z"], s, ox, oz)
    box, q = (ox, oz, ox + s, oz + s), s / 65536.0
    out = []
    for xi, zi in zip(x, z):
        if tl == 7:
            corners = [(xi + dx, zi + dz) for dx in (0.0, q) for dz in (0.0, q)]
            ok = [bool(tg.plant_room(H, np.array([cx]), np.array([cz]), H(np.array([cx]), np.array([cz])))[0]) for cx, cz in corners]
            out.append(not any(ok))
        else:
            a, b = np.array([xi]), np.array([zi])
            out.append(not tg.tree_room(H, a, b, box)[0] and not tgc.room_in_cell(H, a, b, box, q)[0])
    return np.array(out, bool)


def island_tiles(build):
    """[(stream LOD, tile LOD, tx, tz)] of every instance tile the build's own out/ files hold, and a reader of the files the game loads."""
    w = lt_live.Worker([os.path.join(build, "out")], True, 64)
    tiles = []
    pdir = os.path.join(build, "out", "terrain", "jc3", "patches")
    for f in sorted(os.listdir(pdir)):
        lod, hx, hz = (int(v) for v in f[len("patch_"):-len(".streampatch")].split("_"))
        if lod in (9, 10, 12):
            blocks, _src = w.veg_file(lod, hx, hz)
            tiles += [(lod, tl, tx, tz) for tx, tz, tl in blocks or {}]
    return tiles, w


def write_fixture(path, w):
    """build/rl10/make_veg_payload.py's P.expect.json / P.records.bin for the worker's payload `path` (veg_test.exe's fixture input):
    the file records of every block and the count / CRC the survivors must have, computed here in file order."""
    pay = json.load(open(path, encoding="utf-8"))
    stem = os.path.splitext(path)[0]
    exp = []
    with open(stem + ".records.bin", "wb") as fh:
        for b in pay["blocks"]:
            tx, tz, tl = b["tile"]
            L = b["stream_lod"]
            blocks, _ = w.veg_file(L, tx >> (L - tl), tz >> (L - tl))
            raw = next(r for n, _c, _crc, _mn, _mx, r in blocks[(tx, tz, tl)] if "%08x" % n == b["layer"])
            gone = set(b["remove"])
            keep = b"".join(r for i, r in enumerate(records(raw)) if i not in gone)
            exp.append({"stream_lod": L, "tile": b["tile"], "layer": b["layer"], "file": b["count"], "base": b["base"],
                        "after": b["count"] - len(gone), "crc_after": "%08x" % zlib.crc32(keep) if keep else "00000000", "offset": fh.tell()})
            fh.write(raw)
    with open(stem + ".expect.json", "w", encoding="utf-8") as fh:
        json.dump({"blocks": exp}, fh)


@unittest.skipUnless(HAVE_ISLAND10, "no island build with its terrain passes")
class IslandRule(unittest.TestCase):
    def test_baseline_removes_nothing(self):
        """The build's own sites: the rule keeps every tree and ridge tree of the island's files (the files are consistent with it)."""
        tiles, w = island_tiles(ISLAND)
        got, skipped = lt_ground.veg_blocks(ISLAND, lt_ground.KEEP, [], w.veg_file, {}, tiles)
        total = sum(c for _k, c, _crc, _r in got)
        gone = {k: len(r) for k, _c, _crc, r in got if r}
        print("  island baseline: %d blocks, %d instances, removed %s, skipped %d" % (len(got), total, gone, len(skipped)), flush=True)
        self.assertGreater(total, 10000)
        self.assertEqual(gone, {})

    def test_plant_room_is_plants_rule(self):
        """terrain_gen._plants with the live sites keeps exactly the plants of its run with the build's sites that plant_room passes (the
        selection draws do not depend on the sites); on their baked records veg_blocks removes 0 with the build's sites and exactly the others with
        the live ones (the rounding cell is 2 mm)."""
        spec = R.read_json(os.path.join(ISLAND, "work", "heightmap", "sites.json"))
        x0, z0, x1, z1 = -10650.0, 6450.0, -10520.0, 6580.0          # build/rl10/plan.md §7's test road
        n = 66
        line = [[x0 + (x1 - x0) * i / (n - 1), z0 + (z1 - z0) * i / (n - 1)] for i in range(n)]
        d = tempfile.mkdtemp(prefix="rl10p_")
        self.addCleanup(shutil.rmtree, d, True)
        live = os.path.join(d, "live_sites.json")
        with open(live, "w", encoding="utf-8") as fh:
            json.dump(lt_ground.live_sites(spec, {"t": {"name": "t", "points": line + line[-2:0:-1], "half": 3.0, "clear": 11.0}}), fh)
        Hb = lt_ground.LiveGround(ISLAND, 9).ready(lt_ground.KEEP, lt_ground.KEEP).H
        Hl = lt_ground.LiveGround(ISLAND, 9).ready(lt_ground.KEEP, live).H
        import worldlayout
        tx, tz = worldlayout.patch_of(-10590.0, 6510.0, 128)
        ox, oz = worldlayout.patch_origin(tx, tz, 128)
        old = tg.SMALL_PLANTS
        tg.SMALL_PLANTS = 1.0
        try:
            base = tg._plants(Hb, ox, oz, 128, Hb.seed, 9)              # (channel 6 has no plant for this ground's materials)
            after = tg._plants(Hl, ox, oz, 128, Hl.seed, 9)
        finally:
            tg.SMALL_PLANTS = old
        self.assertLess(len(base), tg.PLANT_MAX_PER_TILE, "no subsampling (it would draw other plants)")
        xs, zs = np.array([p[0] for p in base]), np.array([p[2] for p in base])
        room = tg.plant_room(Hl, xs, zs, Hl(xs, zs))
        # (x, y, z, object): the rotations are drawn after the selection (their draws depend on the count), the rule does not touch them
        self.assertEqual([p[:4] for p, ok in zip(base, room) if ok], [p[:4] for p in after])
        self.assertGreater(int((~room).sum()), 20, "the test road clears plants")
        # the baked records (terrain_gen._set_instances' rounding) through veg_blocks
        raw = b"".join(int(min(int((x - ox) / 128 * 65536), 65535)).to_bytes(2, "little") +
                       int(min(int((z - oz) / 128 * 65536), 65535)).to_bytes(2, "little") + bytes(20) for x, _y, z, _h, _r in base)
        name = next(n for n, ch in tg.SMALL_LAYERS if ch == 9)
        fake = {(tx, tz, 7): [(name, len(base), "%08x" % zlib.crc32(raw), [0.0] * 3, [0.0] * 3, raw)]}
        read = lambda L, hx, hz: (fake, "fake") if L == 9 else (None, "none")   # noqa: E731
        for sites, want in ((lt_ground.KEEP, []), (live, [i for i, ok in enumerate(room) if not ok])):
            got, _ = lt_ground.veg_blocks(ISLAND, sites, [], read, {}, [(9, 7, tx, tz)])
            self.assertEqual([k for k, *_ in got], [(9, tx, tz, 7, name)])
            self.assertEqual(got[0][3], want)
        print("  plants: %d in the tile, %d cleared by the test road" % (len(base), int((~room).sum())), flush=True)


class WorkerCase:
    """A final `roads` round moves a road; `roads_veg` sends exactly the build's rule's sets, nothing when nothing changed, a refused
    block again, and the file's lists back after the undo."""
    BUILD = GRID = None
    TAG = ""

    def setUp(self):
        self.out = os.path.join(SCRATCH, "test_" + self.TAG)
        shutil.rmtree(self.out, ignore_errors=True)
        os.makedirs(self.out)
        self.env = T.world_env(self.BUILD) if self.GRID == 128 else ""

    def edit(self, ents):
        """ents with the test's move."""
        raise NotImplementedError

    def check_payload(self, w, rep, H):
        pay = json.load(open(rep["payload"], encoding="utf-8"))
        self.assertEqual(pay["format"], "VEG1")
        self.assertEqual(pay["stroke"], rep["stroke"])
        self.assertEqual(len(pay["blocks"]), rep["blocks"])
        cleared = 0
        for b in pay["blocks"]:
            tx, tz, tl = b["tile"]
            L = b["stream_lod"]
            blocks, _src = w.veg_file(L, tx >> (L - tl), tz >> (L - tl))
            name, count, crc, _mn, _mx, raw = next(v for v in blocks[(tx, tz, tl)] if "%08x" % v[0] == b["layer"])
            self.assertEqual((b["count"], b["base"]), (count, crc))
            self.assertEqual(b["remove"], sorted(set(b["remove"])))
            clears = rule_clears(H[9] if tl == 7 else H[10], (L, tx, tz, tl, name), raw)
            self.assertEqual(b["remove"], [int(i) for i in np.flatnonzero(clears)], "block %s: removed = what the rule clears" % b["tile"])
            cleared += len(b["remove"])
        return pay, cleared

    def grounds(self, w):
        sites = w.roads.write_sites()
        return {lod: lt_ground.LiveGround(self.BUILD, lod).ready(lt_ground.KEEP, sites).H for lod in (9, 10)}

    def veg_test(self, path, w):
        if not os.path.exists(VEG_TEST):
            print("  (no %s: the DLL's compaction is not run on this payload)" % VEG_TEST, flush=True)
            return
        write_fixture(path, w)
        res = subprocess.run([VEG_TEST, path], capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout[-3000:])
        self.assertIn("all passed", res.stdout)
        print("  veg_test.exe on the worker's payload: %s" % res.stdout.strip().splitlines()[-1], flush=True)

    @staticmethod
    def ack(w, pay, result, why=None, only=None):
        """`veg_ack` for the blocks of payload `pay` (or those of `only`, [stream_lod, tx, tz, tl] lists) as the editor maps a `veg set` reply."""
        rows = [dict({"stream_lod": b["stream_lod"], "tile": b["tile"], "layer": b["layer"], "result": result}, **({"why": why} if why else {}))
                for b in pay["blocks"] if only is None or [b["stream_lod"]] + b["tile"] in only]
        return w.veg_ack({"op": "veg_ack", "blocks": rows})

    def test_move_stale_undo(self):
        layer, ents0 = T.lines_of(self.BUILD)
        w = lt_live.Worker([os.path.join(self.BUILD, "out")], True, self.GRID)
        T.op(w, self.BUILD, layer, ents0, [], 1, self.out)
        v0 = w.roads_veg({"stroke": 1, "out": self.out})
        self.assertIsNone(v0["payload"], "nothing moved yet")
        ents, rid = self.edit(copy.deepcopy(ents0))
        fin = T.op(w, self.BUILD, layer, ents, [rid], 2, self.out)
        self.assertIsNone(fin["settle"], fin)
        self.assertGreaterEqual(fin["corridors_moved"], 1)
        v = w.roads_veg({"stroke": 2, "out": self.out})
        print("  %s move: %s" % (self.TAG, json.dumps({k: v[k] for k in ("blocks", "removed", "restored", "rest_at_settle", "ms")})), flush=True)
        self.assertIsNotNone(v["payload"], v)
        self.assertFalse(w.roads.veg_rects, "consumed")
        H = self.grounds(w)
        pay, cleared = self.check_payload(w, v, H)
        self.assertGreater(cleared, 0, "the moved road clears baked vegetation")
        self.assertEqual((v["removed"], v["pending"], v["pending_removed"]), (0, len(pay["blocks"]), cleared), "sent, not confirmed")
        self.assertTrue(v["rest_at_settle"], "a corridor of the build moved")
        self.veg_test(v["payload"], w)
        # the tile is not loaded: the DLL keeps the set for its stream-in (review2 #3): pending, and not sent again
        k = self.ack(w, pay, "kept")
        self.assertEqual((k["acked"]["kept"], k["kept"], k["removed"], k["pending"]), (len(pay["blocks"]),) * 2 + (0, len(pay["blocks"])))
        v1 = w.roads_veg({"stroke": 2, "out": self.out})
        self.assertIsNone(v1["payload"], "a kept block is not sent twice")
        self.assertEqual((v1["kept"], v1["removed"]), (len(pay["blocks"]), 0))
        a = self.ack(w, pay, "applied")                          # (its stream-in applied it)
        self.assertEqual((a["acked"]["applied"], a["removed"], a["pending"], a["kept"]), (len(pay["blocks"]), cleared, 0, 0))
        # nothing changed: no payload
        v2 = w.roads_veg({"stroke": 3, "out": self.out})
        self.assertIsNone(v2["payload"], v2)
        self.assertEqual(v2["removed"], cleared)
        # refused `stale base`: that block again, with its set
        b0 = pay["blocks"][0]
        st = [b0["stream_lod"], b0["tile"][0], b0["tile"][1], b0["tile"][2]]
        v3 = w.roads_veg({"stroke": 4, "out": self.out, "stale": [st]})
        p3 = json.load(open(v3["payload"], encoding="utf-8"))
        self.assertEqual([(b["tile"], b["remove"]) for b in p3["blocks"]],
                         [(b["tile"], b["remove"]) for b in pay["blocks"] if [b["stream_lod"]] + b["tile"] == st])
        # a set made against another file (a settle's install: the DLL dropped it) is sent again
        self.ack(w, p3, "applied")
        k = next(iter(w.veg_sent))
        here, crc, rem, state = w.veg_sent[k]
        self.assertEqual(state, "applied")
        w.veg_sent[k] = (("elsewhere", (0, 0)), crc, rem, state)
        v4 = w.roads_veg({"stroke": 5, "out": self.out})
        p4 = json.load(open(v4["payload"], encoding="utf-8"))
        self.assertEqual([(b["stream_lod"], b["tile"][0], b["tile"][1], b["tile"][2], int(b["layer"], 16)) for b in p4["blocks"]], [k])
        self.assertEqual(p4["blocks"][0]["remove"], list(rem))
        # released: no file is read, nothing sent
        w.roads_release()
        v5 = w.roads_veg({"stroke": 6, "out": self.out})
        self.assertTrue(v5.get("released"))
        self.assertIsNone(v5["payload"])
        w.roads_rebind()
        # the undo: every block gets its file's list back
        fin = T.op(w, self.BUILD, layer, copy.deepcopy(ents0), [rid], 7, self.out)
        self.assertIsNone(fin["settle"], fin)
        v6 = w.roads_veg({"stroke": 7, "out": self.out})
        p6 = json.load(open(v6["payload"], encoding="utf-8"))
        self.assertEqual(sorted((b["stream_lod"], tuple(b["tile"]), b["layer"]) for b in p6["blocks"]),
                         sorted((b["stream_lod"], tuple(b["tile"]), b["layer"]) for b in pay["blocks"]))
        self.assertEqual({len(b["remove"]) for b in p6["blocks"]}, {0})
        self.assertEqual((v6["restored"], v6["removed"], v6["pending"], v6["rest_at_settle"]), (len(pay["blocks"]), 0, len(pay["blocks"]), False))
        self.veg_test(v6["payload"], w)
        # the restore refused (rl5-editor.md §12.4's gap): owed, the next call sends it again, empty set and all
        b6 = p6["blocks"][0]
        s6 = [b6["stream_lod"]] + b6["tile"]
        r6 = self.ack(w, p6, "refused", why="stale base: the game holds 3 records", only=[s6])
        self.assertEqual(r6["acked"]["owed"], 1)
        v7 = w.roads_veg({"stroke": 8, "out": self.out})
        p7 = json.load(open(v7["payload"], encoding="utf-8"))
        self.assertEqual([(b["tile"], b["remove"]) for b in p7["blocks"]], [(b6["tile"], [])])
        self.ack(w, p6, "applied")
        self.ack(w, p7, "applied")
        self.assertEqual(w.veg_sent, {}, "every restore applied: nothing live")
        # named stale after its record went (the editor's own `stale` path): sent again, empty set and all
        v8 = w.roads_veg({"stroke": 9, "out": self.out, "stale": [s6]})
        p8 = json.load(open(v8["payload"], encoding="utf-8"))
        self.assertEqual([(b["tile"], b["remove"]) for b in p8["blocks"]], [(b6["tile"], [])])
        self.ack(w, p8, "applied")
        v9 = w.roads_veg({"stroke": 10, "out": self.out})
        self.assertIsNone(v9["payload"])
        self.assertEqual((v9["removed"], v9["pending"]), (0, 0))
        # an answer for a block the worker never sent counts as unknown
        self.assertEqual(w.veg_ack({"blocks": [{"stream_lod": 10, "tile": [0, 0, 9], "layer": "417ff8ea", "result": "applied"}]})["acked"]["unknown"], 1)


@unittest.skipUnless(HAVE_ISLAND10, "no island build with its terrain passes")
class IslandWorker(WorkerCase, unittest.TestCase):
    """The islet road: point 10 moved 20 m across the road (-Z, towards the trees south of it; test_rl47.IslandMaterial's +X slides it
    along the road and clears none: the islet's trees keep 17 m from the line)."""
    BUILD, GRID, TAG = ISLAND, 64, "island"

    def edit(self, ents):
        road = next(e for e in ents if e["kind"] == "road")
        P = road["props"]["points"]
        P[10] = [P[10][0], P[10][1], P[10][2] - 20.0]
        return ents, road["id"]


@unittest.skipUnless(HAVE_EUROPE10, "no build/europe65_final with its terrain passes")
class EuropeWorker(WorkerCase, unittest.TestCase):
    """The Europe test road T.EU_ROAD (southern Italy; eu_0022 until 2026-11-13): point 32 moved 30 m across the road (+Z; test_rl47.EuropeMaterial's +X clears none): the 65 km world's origin."""
    BUILD, GRID, TAG = R.EUROPE, 128, "europe"

    def edit(self, ents):
        road = next(e for e in ents if e["name"] == T.EU_ROAD)
        P = road["props"]["points"]
        P[32] = [P[32][0], P[32][1], P[32][2] + 30.0]
        return ents, road["id"]

    def test_baseline_near_the_road(self):
        """The build's own sites on Europe's tiles round the test road (T.EU_ROAD): nothing removed (a wrong world origin would test other ground)."""
        spec = R.read_json(os.path.join(self.BUILD, "work", "heightmap", "sites.json"))
        P = np.array(next(k for k in spec["corridors"] if k["name"] == T.EU_ROAD)["points"], float)    # world x, z (the entity's are the layer's)
        w = lt_live.Worker([os.path.join(self.BUILD, "out")], True, 128)
        box = (P[:, 0].min() - 40, P[:, 1].min() - 40, P[:, 0].max() + 40, P[:, 1].max() + 40)
        got, skipped = lt_ground.veg_blocks(self.BUILD, lt_ground.KEEP, [box], w.veg_file, {})
        total = sum(c for _k, c, _crc, _r in got)
        print("  Europe baseline round %s: %d blocks, %d instances, skipped %d" % (T.EU_ROAD, len(got), total, len(skipped)), flush=True)
        self.assertGreater(total, 1000)
        self.assertEqual({k: len(r) for k, _c, _crc, r in got if r}, {})


@unittest.skipUnless(HAVE_VANILLA, "needs build/assets.db and build/t2/test_cache (test_t2's vanilla patches)")
class VanillaBase(unittest.TestCase):
    """A vanilla-base project (terrain_gen_vanilla.edit_patch) on La Galera with road A built and road B added live: veg_blocks on the
    file the build wrote (A cleared) with the live sites (A + B) leaves exactly the records edit_patch writes for A + B, byte for byte
    (trees of LOD 10 (27, 30) and plants of LOD 9 (54, 61)); the build's own sites remove nothing."""

    @classmethod
    def setUpClass(cls):
        import terrain_gen_vanilla as V
        import terrain_sites
        from test_t2 import CELL, save_png16
        cls.V = V
        cls.d = tempfile.mkdtemp(prefix="rl10v_")
        hd = os.path.join(cls.d, "build", "work", "heightmap")
        os.makedirs(hd)
        cls.build = os.path.join(cls.d, "build")
        cls.cache = os.path.join(cls.d, "cache")
        res = 257
        van = os.path.join(cls.d, "van.npy")
        V.build_grid(van, *CELL, res=res, cache=T2_CACHE, jobs=1)
        src = os.path.join(cls.d, "diff.png")
        save_png16(src, np.full((res, res), 32768.0))                           # no height edit: the clearing alone
        base = os.path.join(cls.d, "sites0.json")
        json.dump({"cell": list(CELL), "sites": []}, open(base, "w"))
        cls.hm = os.path.join(hd, "heightmap.npy")
        terrain_sites.bake(base, src, cls.hm, res=res, hm_range="-16,16", vanilla=van)

        def road(name, a, b, half=4.0, clear=12.0):
            n = 40
            line = [[a[0] + (b[0] - a[0]) * i / (n - 1), a[1] + (b[1] - a[1]) * i / (n - 1)] for i in range(n)]
            return {"name": name, "points": line + line[-2:0:-1], "half": half, "clear": clear}
        A = road("a", (11300.0, 14900.0), (11450.0, 15060.0))
        B = road("b", (11480.0, 15120.0), (11700.0, 15330.0))
        cls.sites_b = os.path.join(hd, "sites.json")                            # the build's
        json.dump({"cell": list(CELL), "sites": [], "corridors": [A]}, open(cls.sites_b, "w"))
        cls.sites_l = os.path.join(cls.d, "live_sites.json")
        json.dump({"cell": list(CELL), "sites": [], "corridors": [A, B]}, open(cls.sites_l, "w"))
        cls.files, cls.refs = {}, {}
        for tag, sites, store in (("built", cls.sites_b, cls.files), ("ref", cls.sites_l, cls.refs)):
            E = V.Edit(cls.hm, *CELL, None, sites)
            o = os.path.join(cls.d, tag)
            os.makedirs(o)
            for lod, px, pz in ((10, 27, 30), (9, 54, 61)):
                dst, st = V.edit_patch(lod, px, pz, E, o, cls.cache)
                assert dst is not None and st.get("cleared"), (tag, lod, st)
                with open(dst, "rb") as fh:
                    store[(lod, px, pz)] = lt_ground.instance_blocks(fh.read())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def read(self, L, hx, hz):
        b = self.files.get((L, hx, hz))
        return (b, "built") if b is not None else (None, "none")

    def test_build_base(self):
        self.assertEqual(lt_ground.build_base(self.build), "vanilla")
        self.assertEqual(lt_ground.build_base(ISLAND or self.d), "generated")

    def test_survivors_equal_edit_patch(self):
        tiles = [(10, 9, 54, 61)] + [(9, 7, 54 * 4 + a, 61 * 4 + b) for a in range(4) for b in range(4)]
        base, _ = lt_ground.veg_blocks(self.build, lt_ground.KEEP, [], self.read, {}, tiles)
        self.assertEqual({k: len(r) for k, _c, _crc, r in base if r}, {}, "the build's own sites")
        got, skipped = lt_ground.veg_blocks(self.build, self.sites_l, [], self.read, {}, tiles)
        self.assertEqual(skipped, [])
        n = {7: [0, 0], 9: [0, 0]}
        for (L, tx, tz, tl, name), count, crc, rem in got:
            built = next(v for v in self.files[(L, tx >> (L - tl), tz >> (L - tl))][(tx, tz, tl)] if v[0] == name)
            ref = next(v for v in self.refs[(L, tx >> (L - tl), tz >> (L - tl))][(tx, tz, tl)] if v[0] == name)
            gone = set(rem)
            keep = b"".join(r for i, r in enumerate(records(built[5])) if i not in gone)
            self.assertEqual(keep, ref[5], "tile %s layer %08x: survivors = edit_patch's records with the live sites" % ((tx, tz, tl), name))
            n[tl][0] += count
            n[tl][1] += len(rem)
        print("  vanilla base: trees %d, %d cleared live; plants %d, %d cleared live" % (n[9][0], n[9][1], n[7][0], n[7][1]), flush=True)
        self.assertGreater(n[9][1], 0, "road B clears vanilla trees")


if __name__ == "__main__":
    unittest.main()
