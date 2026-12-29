"""RL-2 / RL-3 tests: the builder's road pieces and corridor window (RL-2) and the live road worker op `roads` (RL-3) against what a build makes.
docs/research/RL_roads_live.md §2, §3.3, §3.5a.   From workspace/:  python -m unittest tools.editor.test_rl23 -v

Data: the installed island build build/hm_island and the Europe build build/europe65_final (each skipped when missing); everything is read only,
scratch goes to build/rl23/test_*. The "rebuild" of an edit is the builder's own tools on the worker's live curve set: `r6_track.py bake` on the
build's pads.npy (island: the whole heightmap; Europe: r6_track.BakePlan over the whole network with fresh members and 1,024-node blocks on the
touched tiles, the same code as `bake` without writing a 4.3 GB copy) and `r6_track.py build` (the tracks step's writer) for the .blo.
Timings (warm) are printed; they are this PC's (main PC, other sessions running).
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
import zlib

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")      # one OpenBLAS thread here and in the tools this starts (32 MB of commit each)
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import lt_live  # noqa: E402
import r6_build  # noqa: E402
import r6_track  # noqa: E402

ISLAND = os.path.join(WS, "build", "hm_island")
EUROPE = os.path.join(WS, "build", "europe65_final")
HAVE_ISLAND = os.path.exists(os.path.join(ISLAND, "work", "heightmap", "pads.npy"))
HAVE_EUROPE = os.path.exists(os.path.join(EUROPE, "work", "heightmap", "pads.npy"))
SCRATCH = os.path.join(WS, "build", "rl23")


def project_of(build):
    import jc3proj as jp
    pp = json.load(open(os.path.join(build, "manifest.json"), encoding="utf-8"))["project_path"]
    return jp.Project(pp if os.path.isabs(pp) else os.path.join(WS, pp))


def lines_of(build):
    """(layer id, the island layer's road / rail entities as the project holds them)."""
    lay = [l for l in project_of(build).layers if l.get("kind") == "island"][0]
    return lay["id"], [e for e in lay["_entities"] if e["kind"] in ("road", "rail")]


def europe_road(source, points):
    """Name of the Europe build's road made from the source line(s) `source` with `points` control points. The tests pick their Europe roads by
    what they are, not by name: a regenerated network numbers its roads anew (2026-11-13, the lake rule: eu_0022 became eu_0020, eu_0099 eu_0095)."""
    _lay, ents = lines_of(EUROPE)
    hits = [e["name"] for e in ents if e.get("source") == source and len(e["props"]["points"]) == points]
    if len(hits) != 1:
        raise AssertionError("Europe test road %r with %d points: %d in the build (%s); pick another one" % (source, points, len(hits), hits))
    return hits[0]


EU_ROAD = europe_road("933 / 90 / 90 / 45 / 45", 64) if HAVE_EUROPE else "eu_0022"   # southern Italy; point 32 in forest
EU_ROAD_2 = europe_road("932", 18) if HAVE_EUROPE else "eu_0099"                       # its neighbour


def world_env(build):
    import worldlayout
    w = project_of(build).world
    worldlayout.configure(w["size"], w["origin"], tuple(w["maps"]), w["pda_size"])
    return worldlayout.env()


def insert_point(ents, name, at, p):
    """A point inserted before index `at` of road `name`, junction indices moved as the editor's Junctions.reindex moves them (>= at: + 1)."""
    e = next(x for x in ents if x["name"] == name)
    e["props"]["points"].insert(at, p)
    for x in ents:
        for j in x["props"].get("junctions") or []:
            if x is e and isinstance(j.get("at"), int) and j["at"] >= at:
                j["at"] += 1
            to = j.get("to") or {}
            if x is not e and to.get("road") == name and isinstance(to.get("point"), int) and to["point"] >= at:
                to["point"] += 1


def op(w, build, layer, ents, changed, stroke, out, preview=False, **kw):
    return w.roads_op(dict({"op": "roads", "stroke": stroke, "out": out, "build": build, "layer": layer, "preview": preview,
                            "changed": changed, "entities": ents}, **kw))


def tile_nodes(r, px, pz):
    """(node rows a0:a1, columns b0:b1 of the layer, tile rows j0:j1, columns i0:i1) of tile (px, pz) clipped to the layer: tile row j is node
    row R0 - j."""
    tr0, tc0, R0 = r.tile_box(px, pz)
    a0, a1, b0, b1 = max(tr0, 0), min(R0 + 1, r.hm.rows), max(tc0, 0), min(tc0 + lt_live.TILE, r.hm.cols)
    return a0, a1, b0, b1, R0 - (a1 - 1), R0 - a0 + 1, b0 - tc0, b1 - tc0


def compare_tiles(test, w, rebuilt):
    """Every node of every TOTAL tile equals rebuild - heightmap.npy as float32, and heightmap.npy + the tile rounds to the rebuild's own float32
    (what LiveRoads.live_heightmap writes); rebuilt(a0, a1, b0, b1) = the rebuild's nodes (float32 values as float64). Returns the number of
    nodes compared."""
    r = w.roads
    n = 0
    for (px, pz), tile in sorted(w.tiles.items()):
        a0, a1, b0, b1, j0, j1, i0, i1 = tile_nodes(r, px, pz)
        if a0 >= a1 or b0 >= b1:
            continue
        new, h = rebuilt(a0, a1, b0, b1), np.asarray(r.h[a0:a1, b0:b1], np.float64)
        want = (new - h).astype(np.float32)
        got = tile[j0:j1, i0:i1][::-1]
        bad = int(((got.astype(np.float32) != want) | ((h + got).astype(np.float32) != new.astype(np.float32))).sum())
        test.assertEqual(bad, 0, "tile %s: %d of %d nodes differ from the rebuild" % ((px, pz), bad, got.size))
        n += got.size
    return n


def plan_rebuild(r):
    """The rebuild's nodes for a node box: r6_track.BakePlan over the worker's whole live network on pads.npy (fresh members, 1,024-node
    blocks), as `r6_track.py bake` computes them."""
    plan = r6_track.BakePlan(r.hm, [json.loads(json.dumps(cv)) for cv in r.cvs])
    done = {}

    def nodes(a0, a1, b0, b1):
        B = plan.block
        out = np.asarray(r.hm.a[a0:a1, b0:b1], np.float64).astype(np.float32).astype(np.float64)
        for br in range(a0 // B, (a1 - 1) // B + 1):
            for bc in range(b0 // B, (b1 - 1) // B + 1):
                k = (br, bc)
                if k not in plan.work:
                    continue
                if k not in done:
                    done[k] = plan.bake_block(k)[:2]
                (q0, q1, e0, e1), a = done[k]
                u0, u1, v0, v1 = max(a0, q0), min(a1, q1), max(b0, e0), min(b1, e1)
                if u0 < u1 and v0 < v1:
                    out[u0 - a0:u1 - a0, v0 - b0:v1 - b0] = a[u0 - q0:u1 - q0, v0 - e0:v1 - e0].astype(np.float32)
        return out
    return nodes


def rebuild_blo(r, out, env):
    """{oid: road_values + loc} of every road object `r6_track.py build` (the tracks step's writer) makes from the worker's live roads with the
    build's own tracks spec."""
    import objects_map
    import rtpc
    shutil.rmtree(out, ignore_errors=True)
    cdir = os.path.join(out, "_curves")
    os.makedirs(cdir)
    spec = json.load(open(os.path.join(r.work, "tracks", "spec.json"), encoding="utf-8"))
    by = {cv["name"]: cv for cv in r.cvs}
    for c in spec["roads"]:
        p = os.path.join(cdir, c["entity"] + ".curve.json")
        json.dump(by[c["entity"]], open(p, "w"))
        c["curve"] = p
    spec = {"roads": spec["roads"], "road_location": spec["road_location"]}
    sp = os.path.join(cdir, "spec.json")
    json.dump(spec, open(sp, "w"))
    e = dict(os.environ, OPENBLAS_NUM_THREADS="1")
    if env:
        e["JC3_WORLD"] = env
    else:
        e.pop("JC3_WORLD", None)
    res = subprocess.run([sys.executable, os.path.join(WS, "tools", "re", "r6_track.py"), "build", sp, out], capture_output=True, text=True, env=e)
    assert res.returncode == 0 and "CHECK OK" in res.stdout, res.stdout[-2000:] + res.stderr[-2000:]
    got = {}
    for d, _, fs in os.walk(os.path.join(out, "locations")):
        for f in fs:
            if f.endswith(".nl"):
                p = os.path.join(d, f)
                loc = os.path.relpath(p, out).replace("\\", "/")[:-3]
                blo = objects_map.bundle(p).get(loc + ".blo")
                for n in rtpc.parse(blo).children:
                    if n.get(r6_build.SPLINE) is not None:
                        v = r6_build.road_values(n)
                        got[v["oid"]] = dict(v, loc=loc)
    return got


def same_piece(test, a, b, what):
    test.assertEqual((a["oid"], a["name"], a["loc"], a["crc"]), (b["oid"], b["name"], b["loc"], b["crc"]), what)
    test.assertEqual(lt_live.piece_key(a), lt_live.piece_key(b), what)


def check_pieces(test, w, rebuilt):
    """What the game holds after the live edits (every piece sent, the installed file's for the rest) is what the rebuild's .blo holds."""
    r = w.roads
    for oid, v in rebuilt.items():
        held = r.held_value(oid, v["loc"])
        test.assertIsNotNone(held, oid)
        same_piece(test, held, v, "%s (%s)" % (v["name"], oid))


def print_ms(tag, rep):
    print("  %-28s %s%s" % (tag, json.dumps(rep["ms"]), "" if not rep.get("settle") else "  settle: " + rep["settle"]), flush=True)


# ---------------------------------------------------------------- RL-2
class Pieces(unittest.TestCase):
    """road_pieces() gives the values the built .blo holds (decoded independently: struct over the node bytes; CRC over the raw bytes)."""

    def check(self, build, names=None, env=""):
        import objects_map
        import rtpc
        if env:
            world_env(build)
        spec = json.load(open(os.path.join(build, "work", "tracks", "spec.json"), encoding="utf-8"))
        cfgs = spec["roads"]
        only = None if names is None else [i for i, c in enumerate(cfgs) if c["entity"] in names]
        plan = r6_build.road_pieces(cfgs, spec["road_location"], only=only)
        self.assertTrue(plan["pieces"])
        files = {}
        for p in plan["pieces"]:
            if p["loc"] not in files:
                blo = objects_map.bundle(os.path.join(build, "out", *(p["loc"] + ".nl").split("/")))[p["loc"] + ".blo"]
                files[p["loc"]] = {}
                for n in rtpc.parse(blo).children:
                    if n.get(r6_build.SPLINE) is not None:
                        files[p["loc"]][r6_build.road_values(n)["oid"]] = n
            n = files[p["loc"]][p["oid"]]
            raw_w, raw_s = n.get(r6_build.WORLD), n.get(r6_build.SPLINE)
            cnt = int.from_bytes(raw_s[:4], "little")
            self.assertEqual(p["crc"], "%08x" % (zlib.crc32(raw_w + raw_s[4:4 + 16 * cnt]) & 0xFFFFFFFF))
            self.assertEqual(p["node"].props, n.props, p["name"])                 # the whole object, byte for byte
            v = dict(r6_build.road_values(n), loc=p["loc"])
            same_piece(self, p, v, p["name"])
            self.assertEqual(len(p["arrays"]), 10)
            for key, _, _ in r6_build.ROAD_ARRAYS:
                self.assertIn(len(p["arrays"][key]), (0, len(p["spline"]) - 2), key)
        return plan

    @unittest.skipUnless(HAVE_ISLAND, "no build/hm_island")
    def test_island_pieces_equal_the_built_blo(self):
        plan = self.check(ISLAND)
        self.assertEqual(len(plan["pieces"]), 4)
        # hm_island keeps legacy arrays, but its pieces have 9 inner points (> LEGACY_POINTS): clean arrays, as the build writes them
        self.assertTrue(all(p["arrays"]["banking"] == [] and p["arrays"]["opacity"] == [] for p in plan["pieces"]))

    @unittest.skipUnless(HAVE_EUROPE, "no build/europe65_final")
    def test_europe_pieces_equal_the_built_blo(self):
        """The test road (EU_ROAD) and roads at junction models (fades: the plan limited to their nodes gives the whole plan's values), in their cell locations."""
        env = world_env(EUROPE)
        net = json.load(open(os.path.join(EUROPE, "work", "tracks", "network.json")))
        jroads = [n for j in net["junction_objects"] if j.get("model") for n in j["roads"]][:4]
        names = {EU_ROAD} | {n[len("europe65_"):] if n.startswith("europe65_") else n for n in jroads}
        plan = self.check(EUROPE, names, env)
        self.assertTrue(any(p["fade"] != [0.0, 1.0] for p in plan["pieces"]), "no faded arm among %s" % sorted(names))
        self.assertTrue(len({p["loc"] for p in plan["pieces"]}) > 1)


class Window(unittest.TestCase):
    """The window bake of the installed curves (the live worker's members, 128-node blocks) gives heightmap.npy on every node it bakes."""

    def check(self, build, grid, names=None):
        layer, ents = lines_of(build)
        w = lt_live.Worker([os.path.join(build, "out")], True, grid)
        rep = op(w, build, layer, ents, [], 1, os.path.join(SCRATCH, "test_window"))
        self.assertIsNone(rep["settle"])
        r = w.roads
        import road_window
        import r6_track
        ents_ = {k: r.members[cv["name"]] for k, cv in enumerate(r.cvs)}
        mine = {k: e[1] for k, e in ents_.items() if names is None or r.cvs[k]["name"] in names}
        # the blocks those corridors reach: every sample of theirs is a change against no member (r6_track.curve_diff, review #6)
        net = (r.cvs, r.nets, r.classes)
        keys = r6_track.curve_diff(net, net, members=({}, mine)).blocks(lt_live.ROAD_BLOCK)
        mem = r.reaching(ents_, [r.block_box(k) for k in keys])
        wres = road_window.window(r.ground(), r.cvs, r.nets, r.classes, keys=keys, block=lt_live.ROAD_BLOCK, members=mem, check=set())
        n = 0
        for (r0, r1, c0, c1), a in wres["baked"].values():
            self.assertTrue(np.array_equal(a.astype(np.float32), np.asarray(r.h[r0:r1, c0:c1])), (r0, c0))
            n += a.size
        self.assertGreater(n, 0)
        return n, len(keys)

    @unittest.skipUnless(HAVE_ISLAND, "no build/hm_island")
    def test_island_every_corridor(self):
        n, k = self.check(ISLAND, 64)
        print("  island: %d nodes in %d blocks equal heightmap.npy" % (n, k))

    @unittest.skipUnless(HAVE_EUROPE, "no build/europe65_final")
    def test_europe_roads_and_junctions(self):
        net = json.load(open(os.path.join(EUROPE, "work", "tracks", "network.json")))
        jroads = [n[len("europe65_"):] for j in net["junction_objects"][:3] for n in j["roads"]]
        n, k = self.check(EUROPE, 128, {EU_ROAD, EU_ROAD_2} | set(jroads))
        print("  Europe: %d nodes in %d blocks equal heightmap.npy" % (n, k))


# ---------------------------------------------------------------- RL-3
class Contract(unittest.TestCase):
    def test_rlp1_layout(self):
        sp = np.arange(24, dtype=np.float32).reshape(6, 4)
        arrays = {k: ([] if k in ("prototype0", "prototype1") else (list(range(4)) if b else [0.5, 1.0, 1.5, 2.0]))
                  for k, _, b in r6_build.ROAD_ARRAYS}
        piece = {"oid": "0123456789ab", "name": "r.road0", "loc": "locations/x/y_roads", "world": [float(v) for v in np.eye(4).ravel()],
                 "spline": sp, "arrays": arrays, "fade": [0.25, 1.0], "file_crc": None}
        data = lt_live.pack_pieces(7, "lyr_x", [piece, dict(piece, oid="ba9876543210", file_crc="deadbeef")])
        self.assertEqual(data[:4], b"RLP1")
        n = int.from_bytes(data[4:8], "little")
        self.assertEqual((8 + n) % 16, 0)
        meta, got = lt_live.read_pieces(data)
        self.assertEqual((meta["stroke"], meta["layer"], len(got)), (7, "lyr_x", 2))
        for m in meta["pieces"]:
            self.assertEqual(sorted(m["arrays"]), sorted(k for k, _, _ in r6_build.ROAD_ARRAYS))
            offs = [m["spline"]["offset"]] + [a["offset"] for a in m["arrays"].values()]
            self.assertTrue(all(o % 16 == 0 for o in offs))
            self.assertEqual(m["arrays"]["prototype0"]["n"], 0)
        self.assertTrue(np.array_equal(got[0]["spline"], sp))
        self.assertEqual(got[0]["arrays"], {k: [float(x) for x in v] if not b else v for (k, _, b), v in zip(r6_build.ROAD_ARRAYS, arrays.values())})
        self.assertEqual((got[0]["file_crc"], got[1]["file_crc"]), (None, "deadbeef"))

    def test_ltp1_unchanged(self):
        """The LTP1 packer now shares pack() with RLP1: the same bytes as its old body (offsets 16-aligned after the JSON)."""
        arrays = {"positions": b"\x01" * 37, "displacement": b"\x02" * 16, "bbox": [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]}
        data = lt_live.pack_payload(9, 3, 4, 2, {"positions": "00000000"}, arrays, {"ms": 1})
        meta, arr = lt_live.read_payload(data)
        self.assertEqual(arr["positions"], arrays["positions"])
        self.assertEqual(arr["displacement"], arrays["displacement"])
        self.assertEqual([a["offset"] for a in meta["arrays"]], [0, 48])
        js = json.dumps(meta, separators=(",", ":")).encode()
        self.assertEqual(data[8:8 + len(js)], js)


@unittest.skipUnless(HAVE_ISLAND, "no build/hm_island")
class Island(unittest.TestCase):
    """hm_island: the islet road (a closed loop: 'after the end' = a point added after the last one, on the closing stretch)."""

    @classmethod
    def setUpClass(cls):
        cls.out = os.path.join(SCRATCH, "test_island")
        shutil.rmtree(cls.out, ignore_errors=True)
        os.makedirs(cls.out)
        cls.layer, cls.ents = lines_of(ISLAND)
        cls.road = next(e for e in cls.ents if e["kind"] == "road")

    def bake_cli(self, w):
        """`r6_track.py bake` on pads.npy with the worker's live curve set (files): the rebuild's heightmap."""
        r = w.roads
        cdir = os.path.join(self.out, "curves")
        shutil.rmtree(cdir, ignore_errors=True)
        os.makedirs(cdir)
        paths = []
        for cv in r.cvs:
            p = os.path.join(cdir, cv["name"] + ".curve.json")
            json.dump(cv, open(p, "w"))
            paths.append(p)
        h = os.path.join(self.out, "rebuild.npy")
        res = subprocess.run([sys.executable, os.path.join(WS, "tools", "re", "r6_track.py"), "bake", r.pads_path, h] + paths +
                             ["--cell", "%d,%d" % r.cell], capture_output=True, text=True, env=dict(os.environ, OPENBLAS_NUM_THREADS="1"))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return np.load(h)

    def test_move_insert_extend(self):
        w = lt_live.Worker([os.path.join(ISLAND, "out")], True, 64)
        rep = op(w, ISLAND, self.layer, self.ents, [], 1, self.out)
        self.assertEqual((rep["settle"], rep["pieces"], rep["payloads"]), (None, None, []))
        print_ms("island bind", rep)
        ents = copy.deepcopy(self.ents)
        road = next(e for e in ents if e["id"] == self.road["id"])
        P = road["props"]["points"]
        for stroke, mode in ((2, "move"), (3, "insert"), (4, "extend")):
            if mode == "move":                                            # RL doc §2: islet road point 10 moved 20 m
                P[10] = [P[10][0] + 20.0, P[10][1], P[10][2]]
            elif mode == "insert":
                m = [(P[20][k] + P[21][k]) / 2 for k in range(3)]
                insert_point(ents, road["name"], 21, [m[0] + 12.0, m[1], m[2] + 6.0])
            else:
                e_, f_ = P[-1], P[0]
                P.append([(e_[0] + f_[0]) / 2 + 10.0, (e_[1] + f_[1]) / 2, (e_[2] + f_[2]) / 2])
            pv = op(w, ISLAND, self.layer, ents, [road["id"]], stroke, self.out, preview=True)
            self.assertIsNone(pv["settle"], pv)
            self.assertEqual(pv["payloads"], [])                         # a preview moves the road objects only
            self.assertTrue(pv["pieces"])
            fin = op(w, ISLAND, self.layer, ents, [road["id"]], stroke, self.out)
            self.assertIsNone(fin["settle"], fin)
            self.assertTrue(fin["payloads"], fin)
            print_ms("island %s preview" % mode, pv)
            print_ms("island %s final" % mode, fin)
            H1 = self.bake_cli(w).astype(np.float64)
            n = compare_tiles(self, w, lambda a0, a1, b0, b1: H1[a0:a1, b0:b1])
            cover = np.zeros(H1.shape, bool)
            for (px, pz) in w.tiles:
                a0, a1, b0, b1 = tile_nodes(w.roads, px, pz)[:4]
                cover[a0:a1, b0:b1] = True
            H0 = np.asarray(w.roads.h, np.float64)
            self.assertEqual(int(((H1 != H0) & ~cover).sum()), 0, "the rebuild changed nodes outside the TOTAL tiles")
            self.assertGreater(int((np.abs(H1 - H0) > 0.01).sum()), 100)
            print("  island %s: %d nodes equal the rebuild, %d nodes changed > 1 cm" % (mode, n, int((np.abs(H1 - H0) > 0.01).sum())))
            for p in fin["payloads"]:
                meta, _ = lt_live.read_payload(open(p["path"], "rb").read())
                self.assertEqual((meta["lod"], meta["x"], meta["z"], meta["stroke"]), (9, p["x"], p["z"], stroke))
        check_pieces(self, w, rebuild_blo(w.roads, os.path.join(self.out, "blo"), ""))
        # a piece file holds what the game is told: the last one of the edits holds the latest values of its pieces
        meta, got = lt_live.read_pieces(open(pv["pieces"], "rb").read())
        for p in got:
            same_piece(self, dict(p, crc="%08x" % (zlib.crc32(np.asarray(p["world"], "<f4").tobytes() + p["spline"].tobytes()) & 0xFFFFFFFF)),
                       w.roads.held[p["oid"]], p["name"])
            inst = w.roads.installed(p["loc"]).get(p["oid"])
            self.assertEqual(p["file_crc"], inst["crc"] if inst else None)

    def test_sculpt_far_from_roads_is_todays_payload(self):
        """A layer bound or not, a sculpt tile no corridor reaches gives the same payload bytes."""
        a = lt_live.Worker([os.path.join(ISLAND, "out")], True, 64)
        b = lt_live.Worker([os.path.join(ISLAND, "out")], True, 64)
        op(b, ISLAND, self.layer, self.ents, [], 1, os.path.join(self.out, "b"))
        r = b.roads
        ents_ = {k: r.members[cv["name"]] for k, cv in enumerate(r.cvs)}
        spot = None
        for px, pz, x, z in ((12, 45, -16384 + 12 * 512 + 256.0, -16384 + 45 * 512 + 256.0), (8, 40, -16384 + 8 * 512 + 260.0, -16384 + 40 * 512 + 250.0),
                             (10, 43, -16384 + 10 * 512 + 100.0, -16384 + 43 * 512 + 400.0)):
            tiles = lt_live.dab_tiles(x, z, 20.0, 9.0)
            boxes = []
            for (qx, qz) in tiles:
                r0, c0, _ = r.tile_box(qx, qz)
                boxes.append((r0, r0 + 256, c0, c0 + 256))
            if not r.reaching(ents_, boxes) and r.hm.contains(x, z):
                spot = tiles
                break
        self.assertIsNotNone(spot, "no island spot away from every corridor")
        ra = a.delta(spot, 5, "set", os.path.join(self.out, "a"))
        rb = b.delta(spot, 5, "set", os.path.join(self.out, "b"))
        self.assertTrue(ra["patches"])
        self.assertEqual([(p["x"], p["z"]) for p in ra["patches"]], [(p["x"], p["z"]) for p in rb["patches"]])
        for pa, pb in zip(ra["patches"], rb["patches"]):
            self.assertEqual(open(pa["path"], "rb").read(), open(pb["path"], "rb").read())

    def test_sculpt_over_the_road_keeps_the_bed(self):
        """A sculpt raise across the islet road: the TOTAL tiles are the bake of (pads + sculpt) with the live curves minus heightmap.npy."""
        w = lt_live.Worker([os.path.join(ISLAND, "out")], True, 64)
        op(w, ISLAND, self.layer, self.ents, [], 1, self.out)
        r = w.roads
        x, z = -11144.0, 4740.0                                            # on the islet road (RL doc §2's spot)
        tiles = lt_live.dab_tiles(x, z, 25.0, 6.0)
        rep = w.delta(tiles, 6, "set", os.path.join(self.out, "s"))
        self.assertTrue(rep["patches"])
        # the rebuild: pads + sculpt as one array, a fresh plan over every curve
        g = np.array(r.hm.a, np.float64)
        for (px, pz), t in tiles.items():
            a0, a1, b0, b1, j0, j1, i0, i1 = tile_nodes(r, px, pz)
            g[a0:a1, b0:b1] += np.asarray(t, np.float64)[j0:j1, i0:i1][::-1]
        plan = r6_track.BakePlan(r.hm.with_nodes(g), [json.loads(json.dumps(cv)) for cv in r.cvs])
        b = g.copy()
        for k in plan.work:
            (q0, q1, e0, e1), a, _ = plan.bake_block(k)
            b[q0:q1, e0:e1] = a
        p = np.asarray(r.hm.a, np.float64)
        h = np.asarray(r.h, np.float64)
        flat = 0
        for (px, pz), tile in w.tiles.items():
            a0, a1, b0, b1, j0, j1, i0, i1 = tile_nodes(r, px, pz)
            d = g[a0:a1, b0:b1] - p[a0:a1, b0:b1]
            bb = b[a0:a1, b0:b1]
            want = np.where((bb == g[a0:a1, b0:b1]) & (h[a0:a1, b0:b1] == p[a0:a1, b0:b1]), d,
                            bb.astype(np.float32).astype(np.float64) - h[a0:a1, b0:b1]).astype(np.float32)
            got = tile[j0:j1, i0:i1][::-1]
            self.assertEqual(int((got != want).sum()), 0)
            flat += int(((np.abs(d) > 0.01) & (np.abs(got - d) > 0.01)).sum())
        self.assertGreater(flat, 100, "the corridor must keep its bed under the raise")
        print("  island sculpt over the road: %d raised nodes kept by the bed" % flat)

    def test_drag_back_to_the_start(self):
        """A drag previewed away and released where it began: the final op sends the road objects back to what the file holds."""
        w = lt_live.Worker([os.path.join(ISLAND, "out")], True, 64)
        op(w, ISLAND, self.layer, self.ents, [], 1, self.out)
        ents = copy.deepcopy(self.ents)
        road = next(e for e in ents if e["id"] == self.road["id"])
        P = road["props"]["points"]
        P[5] = [P[5][0] + 15.0, P[5][1], P[5][2]]
        pv = op(w, ISLAND, self.layer, ents, [road["id"]], 2, self.out, preview=True)
        self.assertTrue(pv["sent"])
        fin = op(w, ISLAND, self.layer, self.ents, [road["id"]], 2, self.out)
        self.assertEqual(sorted(s["oid"] for s in fin["sent"]), sorted(s["oid"] for s in pv["sent"]))
        self.assertEqual(fin["payloads"], [])
        for s in fin["sent"]:
            r = w.roads
            same_piece(self, r.held[s["oid"]], r.installed(r.held[s["oid"]]["loc"])[s["oid"]], s["name"])
        self.assertEqual(w.roads.pending, set())

    def test_settle_reasons(self):
        w = lt_live.Worker([os.path.join(ISLAND, "out")], True, 64)
        op(w, ISLAND, self.layer, self.ents, [], 1, self.out)
        rail = next(e for e in self.ents if e["kind"] == "rail")
        cases = [("rail", rail, lambda p: p["points"].__setitem__(5, [p["points"][5][0] + 30, p["points"][5][1], p["points"][5][2]]), "rails follow"),
                 ("segments", self.road, lambda p: p.__setitem__("segments", 3), "segments changed"),
                 ("preset", self.road, lambda p: p.__setitem__("preset", "Asphalt 1 Lane"), "preset changed")]
        for tag, ent, fn, want in cases:
            ents = copy.deepcopy(self.ents)
            fn(next(e for e in ents if e["id"] == ent["id"])["props"])
            rep = op(w, ISLAND, self.layer, ents, [ent["id"]], 9, self.out)
            self.assertIn(want, rep["settle"] or "", tag)
            self.assertEqual((rep["pieces"], rep["payloads"]), (None, []))
        ents = copy.deepcopy(self.ents) + [dict(copy.deepcopy(self.road), id="ent_new", name="new_road")]
        rep = op(w, ISLAND, self.layer, ents, ["ent_new"], 9, self.out)
        self.assertIn("added", rep["settle"])
        rep = w.roads_op({"op": "roads", "stroke": 9, "out": self.out, "build": os.path.join(SCRATCH, "no_such_build"), "changed": [], "entities": []})
        self.assertIn("no build", rep["settle"])


@unittest.skipUnless(HAVE_EUROPE, "no build/europe65_final")
class Europe(unittest.TestCase):
    """europe65_final: the test road EU_ROAD (eu_0022 until 2026-11-13) as RL doc §2: point 32 moved 30 m, a point inserted after 32 (+25 m), one added after the end (+60 m)."""

    def test_move_insert_extend(self):
        env = world_env(EUROPE)
        out = os.path.join(SCRATCH, "test_europe")
        shutil.rmtree(out, ignore_errors=True)
        layer, ents0 = lines_of(EUROPE)
        w = lt_live.Worker([os.path.join(EUROPE, "out")], True, 128)
        t = time.perf_counter()
        rep = op(w, EUROPE, layer, ents0, [], 1, out)
        self.assertIsNone(rep["settle"])
        print("  Europe bind %.2f s (members of %d curves %.0f ms)" % (time.perf_counter() - t, len(w.roads.cvs), w.roads.ms_bind))
        ents = copy.deepcopy(ents0)
        road = next(e for e in ents if e["name"] == EU_ROAD)
        rep = op(w, EUROPE, layer, ents, [road["id"]], 1, out, warm=True)
        self.assertTrue(rep["warm"])
        for p in rep["warm"]:                                             # the editor's warm-up: the patches along the selected road
            w.warm([p])
        P = road["props"]["points"]
        for stroke, mode in ((2, "move"), (3, "insert"), (4, "extend")):
            if mode == "move":
                P[32] = [P[32][0] + 30.0, P[32][1], P[32][2]]
            elif mode == "insert":
                m = [(P[32][k] + P[33][k]) / 2 for k in range(3)]
                insert_point(ents, EU_ROAD, 33, [m[0] + 25.0, m[1], m[2]])
            else:
                P.append([P[-1][0] + 60.0, P[-1][1], P[-1][2]])
            pv = op(w, EUROPE, layer, ents, [road["id"]], stroke, out, preview=True)
            fin = op(w, EUROPE, layer, ents, [road["id"]], stroke, out)
            self.assertIsNone(pv["settle"], pv)
            self.assertIsNone(fin["settle"], fin)
            self.assertTrue(pv["pieces"])
            self.assertTrue(fin["payloads"], fin)
            print_ms("Europe %s preview" % mode, pv)
            print_ms("Europe %s final" % mode, fin)
            n = compare_tiles(self, w, plan_rebuild(w.roads))
            print("  Europe %s: %d nodes of %d tiles equal the rebuild" % (mode, n, len(w.tiles)))
        check_pieces(self, w, rebuild_blo(w.roads, os.path.join(out, "blo"), env))


ISLAND_J = os.path.join(WS, "build", "rl_rp", "island_build_j")
HAVE_ISLAND_J = os.path.exists(os.path.join(ISLAND_J, "work", "tracks", "spec.json"))


def array_faults(v):
    """The per-point arrays of a road object that break "0 or points - 2 values" (docs/roads.md §2; the RLP1 rule the DLL checks)."""
    n = len(v["spline"])
    return [(k, len(a)) for k, a in v["arrays"].items() if len(a) not in (0, n - 2)]


@unittest.skipUnless(HAVE_ISLAND_J, "no build/rl_rp/island_build_j (rl-roleplay's junction project)")
class JunctionArrays(unittest.TestCase):
    """RL Finding 1 (build/reports/rl-roleplay.md §14.6, rl23-python.md §8): island_j (hm_island + a side road T'd onto the islet road's point
    4) cuts pieces shorter than LEGACY_POINTS; the legacy branch gave them the template's 8 `_banking` / `_opacity` values, and the game refused
    the first live edit next to the junction. Every piece, all ten arrays, from the build's writer and from the worker."""

    def test_build_pieces_keep_the_array_rule(self):
        spec = json.load(open(os.path.join(ISLAND_J, "work", "tracks", "spec.json"), encoding="utf-8"))
        plan = r6_build.road_pieces(spec["roads"], spec["road_location"])
        short = [p for p in plan["pieces"] if len(p["spline"]) - 2 < r6_build.LEGACY_POINTS]
        self.assertTrue(short, "the junction must cut pieces shorter than LEGACY_POINTS, or this test proves nothing")
        self.assertTrue(all(spec_r.get("legacy_arrays") for spec_r in spec["roads"]))
        for p in plan["pieces"]:
            self.assertEqual(array_faults(p), [], "%s (%s), %d points" % (p["name"], p["oid"], len(p["spline"])))
            self.assertEqual(len(p["arrays"]), 10)

    def test_worker_piece_file_after_the_e1_edit(self):
        """E1 A as the editor sends it: entities with Godot's numbers (every one a float), point 5 of the islet road moved 10 m."""
        out = os.path.join(SCRATCH, "test_island_j")
        shutil.rmtree(out, ignore_errors=True)
        lay = [l for l in project_of(ISLAND_J).layers if l.get("kind") == "island"][0]
        ef = os.path.join(lay["_dir"], lay.get("entities", "entities.json"))
        ents = [e for e in json.load(open(ef, encoding="utf-8"), parse_int=float)["entities"] if e["kind"] in ("road", "rail")]
        w = lt_live.Worker([os.path.join(ISLAND_J, "out")], True, 64)
        self.assertIsNone(op(w, ISLAND_J, lay["id"], ents, [], 1, out)["settle"])
        e2 = copy.deepcopy(ents)
        road = next(e for e in e2 if e["name"] == "jc3mod_islet_road")
        P = road["props"]["points"]
        P[5] = [P[5][0], P[5][1], P[5][2] - 10.0]
        pv = op(w, ISLAND_J, lay["id"], e2, [road["id"]], 2, out, preview=True)
        self.assertIsNone(pv["settle"], pv)
        _, pieces = lt_live.read_pieces(open(pv["pieces"], "rb").read())
        oids = {p["oid"] for p in pieces}
        self.assertIn("62d061d5059e", oids)                          # the refused piece 0 of the islet road (7 points)
        for p in pieces:
            self.assertEqual(array_faults(p), [], "%s (%s), %d points" % (p["name"], p["oid"], len(p["spline"])))
        fin = op(w, ISLAND_J, lay["id"], e2, [road["id"]], 2, out)
        self.assertIsNone(fin["settle"], fin)
        self.assertTrue(fin["payloads"])


if __name__ == "__main__":
    unittest.main()
