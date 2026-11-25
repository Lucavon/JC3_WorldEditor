"""H1 tests: sculpt delta tiles in the source heightfield (docs/brush-design.md §3.2-§3.4, "H1 as built").
From workspace/:  python -m unittest tools.editor.test_h1 -v

Covers: the tile format and its checks; deltas exact at the bake nodes and bilinear between them; no tiles = today's
heightfield and bake bytes; a delta bump bakes to the same bytes as the same edit made in the heightmap; seabed clamp unless
`terrain.lower`; the edge fade; pads and corridors win over the sculpt; only the LOD 9 patches under a stroke change their cache
keys; vanilla-base layers (EditedVanilla); buildings_spec's pad ground; locked.png; the builder's and jc3proj's guards; the
backdrop's cache key and relief. Writes only build/h1_test/.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import types
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_gen as tg  # noqa: E402
import terrain_locked  # noqa: E402
import terrain_sculpt as ts  # noqa: E402
import terrain_sites  # noqa: E402

TMP = os.path.join(WS, "build", "h1_test")
ISLAND = os.path.join(WS, "projects", "hm_island.jc3proj")
CELL = (1, 5)                                   # hm_island's origin cell (-12288, 4096)
X0, Z0 = -16384.0 + CELL[0] * 4096.0, -16384.0 + CELL[1] * 4096.0
SHORE = [1.0, 0.35, 0.15]                       # hm_island's terrain.shore


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def dyadic(a, q=1024.0):
    """Values on a 1/q m grid: sums of them are exact in float64 (the byte-identity tests need exact arithmetic)."""
    return np.round(np.asarray(a, np.float64) * q) / q


def bump(i, j, centre=(256.0, 256.0), radius=100.0, height=40.0):
    """A tile (i, j) with a smooth bump of `height` m round the tile-local point `centre` (m), 0 beyond `radius`."""
    c = np.arange(ts.TILE) * ts.STEP
    X, Z = np.meshgrid(c, c)                    # row 0 = tile Z min
    r = np.hypot(X - centre[0], Z - centre[1]) / radius
    return dyadic(height * np.where(r < 1, (1 - r * r) ** 2, 0.0)).astype(np.float32)


def write_tiles(d, tiles):
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    for (i, j), a in tiles.items():
        np.save(os.path.join(d, "%d_%d.npy" % (i, j)), a)
    return d


def dense(tiles, cells=(1, 1), res=2049):
    """The tiles as one node grid over the extent, row 0 = Z min (what Deltas returns at the nodes)."""
    g = np.zeros((cells[1] * (res - 1) + 1, cells[0] * (res - 1) + 1))
    for (i, j), a in tiles.items():
        g[j * 256:j * 256 + 256, i * 256:i * 256 + 256] = a
    return g


_SRC = {}


def island_source():
    """hm_island's source heightmap sampled on the 2 m bake grid, dyadic, as a .npy (row 0 = north = Z max)."""
    if "p" not in _SRC:
        os.makedirs(TMP, exist_ok=True)
        H = tg.heightfield(*CELL, heightmap=os.path.join(ISLAND, "layers", "island", "heightmap.png"))
        c = np.linspace(0, 4096, 2049)
        X, Z = np.meshgrid(X0 + c, Z0 + c)
        a = dyadic(H._bilinear(H.hm, *H._uv(H.hm, X, Z)) - tg.SEA)[::-1]
        p = os.path.join(TMP, "island_src.npy")
        np.save(p, a)
        _SRC["p"], _SRC["a"] = p, a
    return _SRC["p"], _SRC["a"]


def sites(path, items=(), corridors=()):
    json.dump({"cell": list(CELL), "sites": list(items), "corridors": list(corridors)}, open(path, "w"))
    return path


class TileTests(unittest.TestCase):
    def setUp(self):
        self.d = os.path.join(TMP, "tiles")

    def test_exact_at_nodes_bilinear_between(self):
        a = np.zeros((256, 256), np.float32)
        a[10, 20], a[10, 21] = 4.0, 8.0
        D = ts.Deltas(write_tiles(self.d, {(2, 3): a}), X0, Z0)
        x, z = X0 + 2 * 512 + 2 * 20, Z0 + 3 * 512 + 2 * 10
        self.assertEqual(float(D(x, z)), 4.0)
        self.assertEqual(float(D(x + 2, z)), 8.0)
        self.assertEqual(float(D(x + 1, z)), 6.0)               # bilinear along X
        self.assertEqual(float(D(x, z + 1)), 2.0)               # half way to the zero row below
        self.assertEqual(float(D(X0 + 100, Z0 + 100)), 0.0)     # no tile there
        self.assertEqual(float(D(X0 - 5000, Z0)), 0.0)          # outside the grid

    def test_tile_borders_meet(self):
        """Row 0 = Z min: the last node row of tile (0, 0) and the first of tile (0, 1) are 2 m apart, interpolated between."""
        a, b = np.zeros((256, 256), np.float32), np.zeros((256, 256), np.float32)
        a[255, :], b[0, :] = 2.0, 6.0
        D = ts.Deltas(write_tiles(self.d, {(0, 0): a, (0, 1): b}), X0, Z0)
        self.assertEqual(float(D(X0 + 100, Z0 + 510)), 2.0)
        self.assertEqual(float(D(X0 + 100, Z0 + 511)), 4.0)
        self.assertEqual(float(D(X0 + 100, Z0 + 512)), 6.0)

    def test_memory_is_the_tiles(self):
        """Two tiles in opposite corners of a 4 x 4-cell layer: memory = the two tiles (not a dense grid over their bounding
        box: 8194² float64 = 537 MB); values exact at the nodes, 0 in between."""
        a, b = np.full((256, 256), 1.5, np.float32), np.full((256, 256), -2.25, np.float32)
        D = ts.Deltas(write_tiles(self.d, {(0, 0): a, (31, 31): b}), X0, Z0, (4, 4))
        self.assertLess(D.nbytes(), 10 * 1024 * 1024)
        self.assertLess(D.nbytes(), 2 * 256 * 256 * 4 + 64 * 1024)
        x = np.array([X0 + 100.0, X0 + 31 * 512 + 100.0, X0 + 8000.0, X0 + 511.0])
        z = np.array([Z0 + 100.0, Z0 + 31 * 512 + 100.0, Z0 + 8000.0, Z0 + 100.0])
        np.testing.assert_array_equal(D(x, z), [1.5, -2.25, 0.0, 0.75])      # 511 m: half way to the empty tile (1, 0)

    def test_check(self):
        d = write_tiles(self.d, {(0, 0): np.zeros((256, 256), np.float32), (9, 0): np.zeros((256, 256), np.float32)})
        np.save(os.path.join(d, "1_0.npy"), np.zeros((256, 256), np.float64))
        np.save(os.path.join(d, "2_0.npy"), np.zeros((255, 256), np.float32))
        np.save(os.path.join(d, "3_0.npy"), np.full((256, 256), np.nan, np.float32))
        open(os.path.join(d, "notes.txt"), "w").write("x")
        err, warn = ts.check(d, (1, 1))
        self.assertEqual(len(err), 4, err)
        self.assertTrue(any("1_0.npy: dtype" in e for e in err) and any("2_0.npy: shape" in e for e in err))
        self.assertTrue(any("3_0.npy: non-finite" in e for e in err) and any("notes.txt" in e for e in err))
        self.assertEqual(len(warn), 1)                          # 9_0 is outside one cell (tiles 0..7)
        self.assertEqual(ts.check(d, (2, 1))[1], [])            # ... and inside two
        self.assertEqual([os.path.basename(p) for p in ts.inputs(d, (1, 1))], ["0_0.npy", "1_0.npy", "2_0.npy", "3_0.npy"])
        self.assertEqual(ts.check(os.path.join(TMP, "missing"), (1, 1)), ([], []))

    def test_world_limits(self):
        a = np.full((256, 256), 5000.0, np.float32)
        D = ts.Deltas(write_tiles(self.d, {(0, 0): a}), X0, Z0)
        y = ts.apply(np.array([tg.SEA + 100.0]), np.array([X0 + 50]), np.array([Z0 + 50]), D, tg.SEA)
        self.assertEqual(float(y[0]), tg.SEA + ts.LIMITS[1])
        self.assertIs(ts.apply(7.0, 0.0, 0.0, ts.Deltas(None, 0, 0), tg.SEA), 7.0)


class BakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(TMP, exist_ok=True)
        cls.src, cls.a = island_source()
        cls.no_sites = sites(os.path.join(TMP, "no_sites.json"))

    def bake(self, tag, src, sculpt=None, sites_path=None, **kw):
        out = os.path.join(TMP, tag + ".npy")
        quiet(terrain_sites.bake, sites_path or self.no_sites, src, out, 2049, "-200,800", SHORE, sculpt=sculpt, **kw)
        return out

    def test_no_tiles_same_bytes(self):
        """An empty or missing sculpt dir = today's call: same heightfield class and options, same baked bytes."""
        empty = write_tiles(os.path.join(TMP, "empty"), {})
        self.assertIsNone(getattr(terrain_sites.source(self.src, *CELL, sculpt=empty), "sculpt", None))
        a = open(self.bake("none", self.src), "rb").read()
        self.assertEqual(open(self.bake("empty", self.src, sculpt=empty), "rb").read(), a)

    def test_delta_equals_heightmap_edit(self):
        """A bump across four tiles bakes to the same bytes as the same bump added to the heightmap itself (shore remap and
        a pad under the bump included)."""
        tiles = {(3, 4): bump(3, 4, (500.0, 500.0)), (4, 4): bump(4, 4, (-12.0, 500.0)),
                 (3, 5): bump(3, 5, (500.0, -12.0)), (4, 5): bump(4, 5, (-12.0, -12.0))}
        d = write_tiles(os.path.join(TMP, "bump4"), tiles)
        edit = os.path.join(TMP, "island_edit.npy")
        np.save(edit, self.a + dense(tiles)[::-1])
        pad = [{"name": "p", "x": X0 + 2048.0, "z": Z0 + 2560.0, "yaw": 30, "length": 30, "width": 20, "y": None, "blend": 15,
                "clear": 20}]
        sp = sites(os.path.join(TMP, "pad_sites.json"), pad)
        a = open(self.bake("sculpted", self.src, d, sp), "rb").read()
        self.assertEqual(open(self.bake("edited", edit, None, sp), "rb").read(), a)
        self.assertNotEqual(open(self.bake("plain", self.src, None, sp), "rb").read(), a)
        got = json.load(open(os.path.join(TMP, "sculpted_sites.json")))["sites"][0]["y"]
        self.assertEqual(got, json.load(open(os.path.join(TMP, "edited_sites.json")))["sites"][0]["y"])

    def test_seabed_clamp_and_lower(self):
        """Lowering offshore below the vanilla seabed is clamped unless terrain.lower."""
        d = write_tiles(os.path.join(TMP, "deep"), {(0, 4): np.full((256, 256), -900.0, np.float32)})
        x, z = np.array([X0 + 400.0]), np.array([Z0 + 2300.0])  # 400 m from the west border, at sea
        H = terrain_sites.source(self.src, *CELL, sculpt=d)
        HL = terrain_sites.source(self.src, *CELL, lower=True, sculpt=d)
        bed = float(H.seabed(x, z)[0])
        self.assertEqual(float(H(x, z)[0]), bed)
        self.assertLess(float(HL(x, z)[0]), bed - 100)

    def test_edge_fade(self):
        """The edge fade forces the old ground at the extent border whatever the sculpt adds."""
        d = write_tiles(os.path.join(TMP, "edge"), {(0, 4): np.full((256, 256), 300.0, np.float32)})
        H = terrain_sites.source(self.src, *CELL, sculpt=d)
        x, z = np.array([X0, X0 + 300.0]), np.array([Z0 + 2300.0, Z0 + 2300.0])
        y, bed = H(x, z), H.seabed(x, z)
        raw = tg.HeightmapIsland(self.src, *CELL, fade=0.0, lower=True)(x, z)
        self.assertEqual(float(y[0]), float(bed[0]))
        self.assertEqual(float(y[1]), max(float(raw[1]) + 300.0, float(bed[1])))   # past the 250 m band: the sculpt in full

    def test_pads_win(self):
        """A pad on a sculpted bump is flat at the median of the sculpted ground."""
        tiles = {(4, 5): bump(4, 5, (256.0, 256.0), 150.0, 30.0)}
        d = write_tiles(os.path.join(TMP, "padbump"), tiles)
        s = {"name": "p", "x": X0 + 4 * 512 + 256.0, "z": Z0 + 5 * 512 + 256.0, "yaw": 0, "length": 40, "width": 30, "y": None,
             "blend": 15, "clear": 20}
        sp = sites(os.path.join(TMP, "pad1.json"), [s])
        h = np.load(self.bake("padded", self.src, d, sp))[::-1]       # row 0 = Z min
        ys = json.load(open(os.path.join(TMP, "padded_sites.json")))["sites"][0]["y"]
        quiet(terrain_sites.bake, sp, self.src, os.path.join(TMP, "padplain.npy"), 2049, "-200,800", SHORE)
        y0 = json.load(open(os.path.join(TMP, "padplain_sites.json")))["sites"][0]["y"]
        self.assertGreater(ys - y0, 25.0)                              # the pad rose with the bump (~30 m at its centre)
        r0, c0 = int((s["z"] - Z0) / 2), int((s["x"] - X0) / 2)
        inner = h[r0 - 7:r0 + 8, c0 - 10:c0 + 11]                     # 28 x 40 m inside the 30 x 40 m rectangle
        np.testing.assert_allclose(inner + tg.SEA, ys, atol=1e-3)

    def test_corridors_win(self):
        """A rail loop's bed stays at the rail's height on a sculpted bump; locked.png marks the strip."""
        import r6_track
        d = os.path.join(TMP, "rail")
        os.makedirs(d, exist_ok=True)
        cx, cz, R = X0 + 2 * 512 + 256.0, Z0 + 6 * 512 + 256.0, 120.0
        ang = np.linspace(0, 2 * np.pi, 24, endpoint=False)
        y = tg.SEA + 40.0
        cv = {"kind": "rail", "name": "loop", "points": [[cx + R * np.cos(t), y, cz + R * np.sin(t)] for t in ang],
              "segments": 2, "half_width": 3.0, "shoulder": 4.0}
        cp = os.path.join(d, "loop.curve.json")
        json.dump(cv, open(cp, "w"))
        tiles = {(2, 6): bump(2, 6, (256.0, 256.0), 250.0, 60.0)}
        sd = write_tiles(os.path.join(TMP, "railbump"), tiles)
        beds = []
        for tag, scu in (("rail_plain", None), ("rail_sculpt", sd)):
            pads = self.bake(tag, self.src, scu)
            out = os.path.join(d, tag + "_hm.npy")
            quiet(r6_track.cmd_bake, pads, out, [cp], {"--cell": "%d,%d" % CELL})
            beds.append(np.load(out)[::-1])
        D = r6_track.closed_dense(np.asarray(cv["points"], float), 3.0)[:, [0, 2]]
        c = np.arange(2049) * 2.0
        X, Z = np.meshgrid(X0 + c, Z0 + c)
        st = terrain_sites.Sites(self.no_sites)
        win = (slice(int((cz - Z0 - 150) / 2), int((cz - Z0 + 150) / 2)), slice(int((cx - X0 - 150) / 2), int((cx - X0 + 150) / 2)))
        dist = st.corridor_dist({"P": D, "clear": 10.0}, X[win], Z[win])
        strip = dist <= r6_track.curve_half_width(cv) + 0.5
        self.assertGreater(int(strip.sum()), 500)
        np.testing.assert_array_equal(beds[0][win][strip], beds[1][win][strip])     # the bed ignores the sculpt
        self.assertGreater(float(np.abs(beds[1][win] - beds[0][win]).max()), 20.0)  # ... the ground round it does not
        sj = os.path.join(d, "sites.json")
        quiet(r6_track.cmd_sites, self.no_sites, sj, [cp], {})
        m = terrain_locked.mask(sj, [cp], CELL)
        self.assertTrue((m[win][strip] & terrain_locked.ROAD).all())
        self.assertFalse((m[win][dist > r6_track.curve_half_width(cv) + 1.0 + 2.0] & terrain_locked.ROAD).any())

    def test_only_touched_patches_change(self):
        """terrain_gen's per-patch cache keys (region_digest over the patch + its margin) change only under the stroke."""
        d = write_tiles(os.path.join(TMP, "small"), {(3, 4): bump(3, 4, (256.0, 256.0), 90.0, 20.0)})
        a = tg.HeightmapIsland(self.bake("p_plain", self.src), *CELL)
        b = tg.HeightmapIsland(self.bake("p_sculpt", self.src, d), *CELL)
        changed = set()
        for lod in (9, 10):
            size, m = 512 * 2 ** (lod - 9), tg.CACHE_MARGIN[lod]
            n = 4096 // size
            for i in range(n):
                for j in range(n):
                    ox, oz = X0 + i * size, Z0 + j * size
                    box = (ox - m, oz - m, ox + size + m, oz + size + m)
                    if a.region_digest(*box) != b.region_digest(*box):
                        changed.add((lod, i, j))
        self.assertEqual(changed, {(9, 3, 4), (10, 1, 2)})

    def test_vanilla_base(self):
        """On a vanilla-base layer the sculpt adds to the diff before the fade (EditedVanilla)."""
        van, diff = os.path.join(TMP, "vgrid.npy"), os.path.join(TMP, "vdiff.npy")
        np.save(van, np.full((2049, 2049), 20.0, np.float32))
        np.save(diff, np.zeros((2049, 2049), np.float32))
        d = write_tiles(os.path.join(TMP, "vsculpt"), {(4, 4): np.full((256, 256), 12.5, np.float32)})
        H = terrain_sites.source(diff, *CELL, vanilla=van, sculpt=d)
        x, z = np.array([X0 + 2048 + 100.0, X0 + 100.0]), np.array([Z0 + 2048 + 100.0, Z0 + 100.0])
        np.testing.assert_allclose(H(x, z), [tg.SEA + 32.5, tg.SEA + 20.0])
        self.assertIsNone(terrain_sites.source(diff, *CELL, vanilla=van).sculpt)

    def test_buildings_ground(self):
        """buildings_spec.ground measures pads on the bake's own (sculpted) heightfield."""
        import buildings_spec
        d = write_tiles(os.path.join(TMP, "bground"), {(4, 4): np.full((256, 256), 10.0, np.float32)})
        spec = {"cell": list(CELL), "hm_range": "-200,800", "sculpt": d}
        x, z = np.array([X0 + 2048 + 100.0]), np.array([Z0 + 2048 + 100.0])
        np.testing.assert_array_equal(buildings_spec.ground(spec, self.src)(x, z), terrain_sites.source(self.src, *CELL, sculpt=d)(x, z))
        plain = buildings_spec.ground({"cell": list(CELL), "hm_range": "-200,800"}, self.src)(x, z)
        self.assertAlmostEqual(float(buildings_spec.ground(spec, self.src)(x, z)[0] - plain[0]), 10.0, places=6)


class LockedTests(unittest.TestCase):
    def test_pads_and_fade(self):
        os.makedirs(TMP, exist_ok=True)
        s = {"name": "p", "x": X0 + 2000.0, "z": Z0 + 1000.0, "yaw": 0, "length": 40, "width": 20, "y": 1050.0, "blend": 16,
             "clear": 20}
        sp = sites(os.path.join(TMP, "locked_sites.json"), [s])
        out = os.path.join(TMP, "locked.png")
        quiet(terrain_locked.write, out, sp, [], CELL, (1, 1), 2049, 250.0)
        from PIL import Image
        m = np.asarray(Image.open(out))
        self.assertEqual(m.shape, (2049, 2049))
        r, c = 500, 1000                                         # row 0 = Z min: z = Z0 + 2 r
        self.assertTrue(m[r, c] & terrain_locked.PAD and m[r, c + 13] & terrain_locked.PAD)   # 26 m: rectangle + 6 m of blend
        self.assertFalse(m[r, c + 15] & terrain_locked.PAD)     # 30 m: past half the blend
        self.assertTrue(m[1024, 124] & terrain_locked.FADE and not m[1024, 125] & terrain_locked.FADE)
        self.assertTrue(m[0, 1024] & terrain_locked.FADE and m[2048, 1024] & terrain_locked.FADE)
        side = json.load(open(os.path.join(TMP, "locked.json")))
        self.assertEqual((side["origin"], side["res"], side["m_per_px"]), ([X0, Z0], 2049, 2.0))


class GuardTests(unittest.TestCase):
    def project_copy(self):
        d = os.path.join(TMP, "proj.jc3proj")
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(ISLAND, d)
        return d

    def test_jc3proj_and_step(self):
        import jc3proj
        from steps import heightmap
        from steps.context import StepError
        d = self.project_copy()
        proj = jc3proj.Project(d)
        self.assertEqual(jc3proj.validate(proj), [])
        sd = os.path.join(d, "layers", "island", "sculpt")
        write_tiles(sd, {(1, 1): np.ones((256, 256), np.float32)})
        self.assertEqual(jc3proj.validate(proj), [])
        layer = proj.layers[0]
        b = types.SimpleNamespace(proj=proj, layer=layer, t=layer["terrain"], cell=CELL, shared={})
        sdir, tiles = heightmap.sculpt(b)
        self.assertEqual((sdir, [os.path.basename(p) for p in tiles]), (sd, ["1_1.npy"]))
        np.save(os.path.join(sd, "2_2.npy"), np.ones((256, 256), np.float64))
        errs = jc3proj.validate(proj)
        self.assertEqual(len(errs), 1)
        self.assertIn("2_2.npy: dtype", errs[0])
        with self.assertRaises(StepError):
            heightmap.sculpt(types.SimpleNamespace(proj=proj, layer=layer, t=layer["terrain"], cell=CELL, shared={}))

    def test_backdrop(self):
        import backdrop
        hm = b"heightmap"
        old = backdrop.sha1(f"backdrop v{backdrop.VERSION}|{-200.0!r}|{800.0!r}|1x1|".encode() + hm)[:16]
        self.assertEqual(backdrop.island_key(hm, -200, 800, (1, 1)), old)        # no tiles: the key of every earlier build
        sd = write_tiles(os.path.join(TMP, "bd"), {(0, 0): np.full((256, 256), 3.0, np.float32)})
        k1 = backdrop.island_key(hm, -200, 800, (1, 1), ts.inputs(sd))
        np.save(os.path.join(sd, "0_0.npy"), np.full((256, 256), 4.0, np.float32))
        self.assertNotIn(backdrop.island_key(hm, -200, 800, (1, 1), ts.inputs(sd)), (old, k1))
        H = backdrop.sculpted(np.zeros((2048, 2048)), (1, 1), (2048, 2048), sd)
        self.assertEqual((float(H[0, 0]), float(H[100, 100]), float(H[255, 0]), float(H[300, 300])), (4.0, 4.0, 2.0, 0.0))

    def test_backdrop_big_map(self):
        """A 65 km map: the key is read from the file in pieces, the relief reads every step-th node, a slope comes out the same."""
        import backdrop
        import heightsrc
        path = os.path.join(TMP, "bd_big.npy")
        rows, cols = 4097, 4097
        hm = (np.arange(cols, dtype=np.float32) * 0.5)[None, :] + (np.arange(rows, dtype=np.float32)[::-1] * 0.25)[:, None]
        np.save(path, hm)
        self.assertEqual(backdrop.island_key(path, -200, 800, (2, 2)), backdrop.island_key(open(path, "rb").read(), -200, 800, (2, 2)))
        res = (256, 256)
        U, V = np.meshgrid((np.arange(256) + 0.5) / 256 * (cols - 1), (np.arange(256) + 0.5) / 256 * (rows - 1))
        H = backdrop.heights_on_grid(backdrop.read_heightmap(path, -200.0, 800.0), (2, 2), res)
        self.assertLess(float(np.abs(H - (U * 0.5 + V * 0.25)).max()), 0.01)    # row 0 = Z min
        self.assertEqual(heightsrc.MAX_CELLS, 8)


if __name__ == "__main__":
    unittest.main()
