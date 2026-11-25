"""Offline tests of the road tools at scale (RD-1, RD-3; docs/work-plans/europe-roads.md): a corridor bake in blocks gives the bytes of one pass
over the whole map, however the map is cut and however many processes share it; a memory-mapped heightmap answers bit for bit like the
in-memory one; the origin follows the build's world layout; the road rules' faster loops give the old answers; the material check sees a
climate zone's ground.
From workspace/:  python -m unittest tools.editor.test_roadscale -v
"""
import json
import os
import subprocess
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import r6_track  # noqa: E402
import road_rules  # noqa: E402
import worldlayout  # noqa: E402

TMP = os.path.join(WS, "build", "road_scale_test")
CELL = (1, 5)
X0, Z0 = -16384.0 + CELL[0] * 4096.0, -16384.0 + CELL[1] * 4096.0
OPTS = {"--cell": "%d,%d" % CELL}
CORPUS = os.path.join(WS, "build", "opt", "oracle", "europe", "in")


def ground(x, z):
    """A rolling land of 20..80 m above the sea (smooth enough for roads to cut and fill by metres)."""
    return 50.0 + 22.0 * np.sin((x - X0) / 410.0) * np.cos((z - Z0) / 530.0) + 8.0 * np.sin((x + z) / 150.0)


def make_map(path, n=2049):
    xs = X0 + np.arange(n) * (4096.0 / (n - 1))
    zs = Z0 + 4096.0 - np.arange(n) * (4096.0 / (n - 1))
    np.save(path, ground(xs[None, :], zs[:, None]).astype(np.float32))


def road(name, pts, **kw):
    cv = {"kind": "road", "name": name, "segments": 2, "shoulder": 6.0, "closed": False, "preset": "Asphalt 2 Lanes",
          "points": [[X0 + u, r6_track.SEA + float(ground(X0 + u, Z0 + v)) + dy, Z0 + v] for u, v, dy in pts]}
    cv.update(kw)
    return cv


def write_curves(d, cvs):
    os.makedirs(d, exist_ok=True)
    out = []
    for cv in cvs:
        p = os.path.join(d, cv["name"] + ".curve.json")
        json.dump(cv, open(p, "w"))
        out.append(p)
    return out


def network():
    """A lone road, a junction group of three (a through road, a spur joined at its middle, a spur joined to the spur's end), a lone road
    that crosses the block borders at an angle, and a closed rail loop."""
    a = road("a", [(300, 800, 1.0), (900, 900, 1.5), (1500, 1100, 0.5), (2100, 1300, 2.0), (2700, 1250, 0.0), (3300, 1500, 1.0)])
    b = road("b", [(1500, 1100, 0.5), (1600, 1700, 1.0), (1650, 2300, 0.0)], junctions=[{"at": "start", "to": {"road": "a", "point": 2}}])
    c = road("c", [(1650, 2300, 0.0), (2200, 2700, 1.0), (2900, 2800, 2.0)], junctions=[{"at": "start", "to": {"road": "b", "point": "end"}}],
             terrain="graded")
    d = road("d", [(200, 3500, 0.0), (1100, 3200, 3.0), (2000, 3000, 0.0), (3000, 3600, 1.0), (3900, 3700, 2.0)], shoulder=10.0)
    r = {"kind": "rail", "name": "loop", "segments": 4, "shoulder": 8.0, "closed": True, "half_width": 5.0,
         "points": [[X0 + 2800 + 600 * np.cos(t), r6_track.SEA + float(ground(X0 + 2800 + 600 * np.cos(t), Z0 + 2000 + 600 * np.sin(t))) + 1.0,
                     Z0 + 2000 + 600 * np.sin(t)] for t in np.linspace(0, 2 * np.pi, 9)[:-1]]}
    return [a, b, c, d, r]


def reference_bake(pads, out, curves, opts):
    """What the bake meant before it was cut into blocks: the whole map through corridor_fields, step by step in the curves' order (a junction group is
    one step at its first curve; its roads' weights combine by the nearest centre line)."""
    hm = r6_track.HM(pads, r6_track.cell_origin(opts))
    a = hm.a.copy()
    cvs, nets, _ = r6_track.resolve_files(curves)
    groups = {}
    for i, n in enumerate(nets):
        groups.setdefault(n["group"], []).append(i)
    done = set()
    for gi in range(len(curves)):
        g = groups[nets[gi]["group"]]
        if len(g) > 1:
            if gi in done:
                continue
            done.update(g)
            W = Y = Dm = BED = None
            for i in g:
                D = r6_track.curve_dense(cvs[i], 1.0, nets[i])
                w, y, d = r6_track.corridor_fields(hm, cvs[i], D)
                bed = r6_track.curve_bed(cvs[i])
                if W is None:
                    W, Y, Dm, BED = w, y, d, np.full(w.shape, bed)
                    continue
                m = (d < Dm) & (w > 0)
                Y, BED, Dm, W = np.where(m, y, Y), np.where(m, bed, BED), np.where(m, d, Dm), np.maximum(W, w)
            old = a.copy()
            a = np.where(W > 0, old + (Y - r6_track.SEA - BED - old) * W, old)
            continue
        cv = cvs[gi]
        D = (r6_track.closed_dense(np.asarray(cv["points"], float), 1.0) if r6_track.curve_closed(cv) and not cv.get("junctions")
             else r6_track.curve_dense(cv, 1.0, nets[gi]))
        w, y, _ = r6_track.corridor_fields(hm, cv, D)
        old = a.copy()
        a = np.where(w > 0, old + (y - r6_track.SEA - r6_track.curve_bed(cv) - old) * w, old)
    np.save(out, a.astype(np.float32))


class BlockBake(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(TMP, exist_ok=True)
        cls.pads = os.path.join(TMP, "pads.npy")
        make_map(cls.pads)
        cls.curves = write_curves(os.path.join(TMP, "net"), network())
        cls.ref = os.path.join(TMP, "ref.npy")
        reference_bake(cls.pads, cls.ref, cls.curves, OPTS)
        cls.want = np.load(cls.ref)

    def bake(self, tag, **opts):
        out = os.path.join(TMP, tag + ".npy")
        r6_track.cmd_bake(self.pads, out, self.curves, dict(OPTS, **opts))
        return np.load(out)

    def test_changes_the_map(self):
        pads = np.load(self.pads)
        self.assertGreater(int((self.want != pads).sum()), 20000)          # the network really cuts and fills

    def test_blocks_of_any_size_give_the_whole_map_bytes(self):
        for B in (64, 250, 1024, 4096):
            got = self.bake("b%d" % B, **{"--block": B})
            self.assertEqual(got.tobytes(), self.want.tobytes(), "block %d" % B)

    def test_mapped_heightmap_gives_the_same_bytes(self):
        keep, r6_track.hm_window.MMAP_BYTES = r6_track.hm_window.MMAP_BYTES, 0
        try:
            self.assertTrue(r6_track.HM(self.pads, (X0, Z0)).mapped)
            got = self.bake("mapped", **{"--block": 300})
        finally:
            r6_track.hm_window.MMAP_BYTES = keep
        self.assertEqual(got.tobytes(), self.want.tobytes())

    def test_two_processes_give_the_same_bytes(self):
        got = self.bake("jobs2", **{"--block": 256, "--jobs": 2})
        self.assertEqual(got.tobytes(), self.want.tobytes())

    def test_a_curve_outside_the_map_changes_nothing(self):
        far = road("far", [(300, 800, 0.0), (900, 900, 0.0), (1500, 1100, 0.0)])
        far["points"] = [[x + 90000.0, y, z] for x, y, z in far["points"]]
        out = os.path.join(TMP, "far.npy")
        r6_track.cmd_bake(self.pads, out, write_curves(os.path.join(TMP, "far"), [far]), OPTS)
        self.assertEqual(np.load(out).tobytes(), np.load(self.pads).tobytes())


class MappedHM(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(TMP, exist_ok=True)
        cls.pads = os.path.join(TMP, "pads_hm.npy")
        make_map(cls.pads, 513)

    def test_queries_equal_bit_for_bit(self):
        mem, mapped = r6_track.HM(self.pads, (X0, Z0), mapped=False), r6_track.HM(self.pads, (X0, Z0), mapped=True)
        self.assertFalse(mem.mapped)
        self.assertEqual(mapped.a.dtype, np.float32)                       # the file itself, not a float64 copy
        rng = np.random.default_rng(3)
        x, z = X0 - 300 + rng.uniform(0, 4700, 5000), Z0 - 300 + rng.uniform(0, 4700, 5000)      # some beyond the edges
        self.assertEqual(mem(x, z).tobytes(), mapped(x, z).tobytes())
        self.assertEqual(float(mem(X0 + 1234.5, Z0 + 777.7)), float(mapped(X0 + 1234.5, Z0 + 777.7)))

    def test_commands_that_need_the_array_refuse_a_mapped_layer(self):
        with self.assertRaises(SystemExit):
            r6_track.HM(self.pads, (X0, Z0), mapped=True).whole("show")
        self.assertIs(r6_track.HM(self.pads, (X0, Z0), mapped=False).whole("show").dtype, np.dtype(np.float64))

    def test_big_files_map_themselves(self):
        keep, r6_track.hm_window.MMAP_BYTES = r6_track.hm_window.MMAP_BYTES, 1000
        try:
            self.assertTrue(r6_track.HM(self.pads, (X0, Z0)).mapped)
        finally:
            r6_track.hm_window.MMAP_BYTES = keep
        self.assertFalse(r6_track.HM(self.pads, (X0, Z0)).mapped)


class Origin(unittest.TestCase):
    def test_cell_origin_follows_the_world_layout(self):
        self.assertEqual(r6_track.cell_origin({"--cell": "1,5"}), (-12288.0, 4096.0) if worldlayout.is_vanilla() else r6_track.cell_origin({"--cell": "1,5"}))
        keep = (worldlayout.SIZE, (worldlayout.OX, worldlayout.OZ), (worldlayout.MAPS_OX, worldlayout.MAPS_OZ, worldlayout.MAPS_SIZE), worldlayout.PDA_SIZE)
        try:
            worldlayout.configure(65536, (-27648, -39936), (-27648, -39936, 65536), 81920)
            self.assertEqual(r6_track.cell_origin({"--cell": "0,0"}), (-27648.0, -39936.0))
            self.assertEqual(r6_track.cell_origin({"--cell": "3,2"}), (-27648.0 + 3 * 4096, -39936.0 + 2 * 4096))
        finally:
            worldlayout.configure(keep[0], keep[1], keep[2], keep[3])
        self.assertEqual(r6_track.cell_origin({"--cell": "1,5"}), (-12288.0, 4096.0) if worldlayout.is_vanilla() else r6_track.cell_origin({"--cell": "1,5"}))


class RulesLoops(unittest.TestCase):
    def test_flat_strip_width_equals_the_run_search(self):
        rng = np.random.default_rng(5)
        for n_off in (1, 2, 7, 25):
            offs = np.linspace(-6.0, 6.0, n_off)
            ok = rng.uniform(size=(n_off, 400)) < 0.8
            c = int(np.argmin(np.abs(offs)))
            want = np.zeros(400)
            for j in range(400):
                a = b = c
                while a > 0 and ok[a - 1, j]:
                    a -= 1
                while b < n_off - 1 and ok[b + 1, j]:
                    b += 1
                want[j] = offs[b] - offs[a]
            a = c - np.cumprod(ok[:c][::-1], axis=0, dtype=np.int32).sum(axis=0)
            b = c + np.cumprod(ok[c + 1:], axis=0, dtype=np.int32).sum(axis=0)
            self.assertEqual((offs[b] - offs[a]).tobytes(), want.tobytes())

    def test_junction_index_equals_the_loop_over_all_junctions(self):
        rng = np.random.default_rng(7)
        classes = {i: {"members": [(0, 1), (1, 2)] if i % 3 else [(0, 1)], "ext": None if i % 5 else {"key": 1}, "pos": np.array([rng.uniform(0, 3000), 0.0, rng.uniform(0, 3000)])}
                   for i in range(60)}
        for _ in range(20):
            s = rng.uniform(0, 2500, 2)
            t = np.linspace(0, 1, 300)
            D = np.column_stack([s[0] + 500 * t, np.zeros(300), s[1] + 400 * t])
            rh = float(rng.uniform(2, 8))
            want = np.ones(len(D), bool)
            for cl in classes.values():
                if len(cl["members"]) + (cl["ext"] is not None) >= 2:
                    want &= np.hypot(D[:, 0] - cl["pos"][0], D[:, 2] - cl["pos"][2]) > road_rules.JUNCTION_R + 2 * rh
            self.assertTrue(np.array_equal(road_rules.JunctionIndex(classes).mask(D, rh), want))

    def test_resolve_finds_the_first_named_target(self):
        a = road("a", [(300, 800, 0), (900, 900, 0), (1500, 1100, 0), (2100, 1300, 0)])
        b = road("b", [(900, 900, 0), (1000, 1500, 0), (1100, 2100, 0)], junctions=[{"at": "start", "to": {"road": "a", "point": 1}}])
        c = road("c", [(2100, 1300, 0), (2200, 1900, 0), (2300, 2500, 0)], junctions=[{"at": "start", "to": {"road": "a", "point": "end"}}])
        nets, classes = r6_track.resolve([a, b, c])
        joined = [cl for cl in classes.values() if len(cl["members"]) >= 2]
        self.assertEqual(len(joined), 2)
        self.assertEqual({tuple(np.round(cl["pos"], 1)) for cl in joined},
                         {tuple(np.round(np.array(a["points"][1]), 1)), tuple(np.round(np.array(a["points"][3]), 1))})


@unittest.skipUnless(os.path.isdir(CORPUS), "the frozen Europe corpus copy build/opt/oracle/europe/in is not here")
class ClimateMaterial(unittest.TestCase):
    """A road on natural ground (no bare bed, no asphalt under it) stands on whatever the generator makes of that ground: with the project's
    style that is the climate zone's palette. One layer cell cut from the corpus (steppe, flat land at world (-8720..-8520, 11104)), the
    zone's flat palette set to a bare material and to grass."""
    CELLC = (1, 6)

    @classmethod
    def setUpClass(cls):
        os.makedirs(TMP, exist_ok=True)
        cls.hm = os.path.join(TMP, "steppe.npy")
        H = np.load(os.path.join(CORPUS, "heightmap.npy"), mmap_mode="r")
        x0, z1 = -16384 + 4096 * cls.CELLC[0], -16384 + 4096 * (cls.CELLC[1] + 1)
        c0, r0 = (x0 + 27648) // 2, (25600 - z1) // 2
        np.save(cls.hm, np.asarray(H[r0:r0 + 2049, c0:c0 + 2049]))
        cls.sites = os.path.join(TMP, "steppe_sites.json")
        t = np.linspace(-8720.0, -8520.0, 70)
        cls.xy = (t, np.full(70, 11104.0))
        json.dump({"cell": list(cls.CELLC), "sites": [], "corridors": [
            {"name": "far", "points": [[-8000.0, 11000.0], [-7900.0, 11000.0]], "half": 3.0, "clear": 6.0},         # a corridor far from the road
            {"name": "natural", "points": np.round(np.column_stack([np.r_[t, t[-2:0:-1]], np.full(138, 11104.0)]), 2).tolist(), "half": 3.0,
             "clear": 8.0, "pad": False, "yard": False}]}, open(cls.sites, "w"))

    def style(self, ground):
        """The corpus climate raster, every zone's land classes set to `ground` (a palette: [[material, weight], ...]): the road stands near a border."""
        classes = ("flat", "mid", "rock", "forest", "beach", "shore", "shore2", "gravel")
        zones = ("mediterranean", "temperate", "continental", "boreal", "arctic", "tundra", "steppe", "desert")
        return {"climate": {"raster": os.path.join(CORPUS, "climate"), "zones": {z: {"palette": {c: ground for c in classes}} for z in zones}}}

    def check(self, style):
        D = np.column_stack([self.xy[0], np.full(70, r6_track.SEA + 97.0), self.xy[1]])
        cv = {"kind": "road", "name": "natural", "preset": "Asphalt 2 Lanes", "points": D.tolist(), "segments": 1, "shoulder": 8.0}
        D = r6_track.curve_dense(cv, 1.0)
        return road_rules.check_material(self.sites, self.hm, self.CELLC, "-200,800", cv, D, "natural", style=style)

    def test_a_zone_with_grass_fails_and_a_bare_zone_passes(self):
        keep = (worldlayout.SIZE, (worldlayout.OX, worldlayout.OZ), (worldlayout.MAPS_OX, worldlayout.MAPS_OZ, worldlayout.MAPS_SIZE), worldlayout.PDA_SIZE)
        try:
            self.assertEqual(self.check(self.style([[1009, 1.0]])), [])
            err = self.check(self.style([[106, 1.0]]))
            self.assertEqual(len(err), 1)
            self.assertIn("rule VEG", err[0])
            self.assertIn("vegetation-spawning ground material", err[0])
        finally:
            worldlayout.configure(keep[0], keep[1], keep[2], keep[3])

    def test_the_default_style_does_not_know_the_zone(self):
        # without the style the flat ground is the generator's own flat material (a bushes / grass mix): a different verdict from the bare zone's
        self.assertNotEqual(self.check({}), [])


class RoadStyle(unittest.TestCase):
    """steps/heightmap.road_style: the generator style the road rules' material check gets (review of RD-3: a vanilla-base layer with roads must not call terrain.style,
    whose beach() / climate() refuse a non-seabed base, so the build keeps passing as it did)."""

    def setUp(self):
        sys.path.insert(0, HERE)
        from steps import heightmap, terrain
        self.hm, self.terrain = heightmap, terrain
        self.keep = (heightmap.curves, heightmap.extent, terrain.style)
        heightmap.curves = lambda b: [({"kind": "road"}, {}, "p")]

    def tearDown(self):
        self.hm.curves, self.hm.extent, self.terrain.style = self.keep

    def test_a_vanilla_base_gets_no_style_and_never_asks_for_one(self):
        def refuse(b):
            raise AssertionError("terrain.style() must not be called for a vanilla-base layer")
        self.hm.extent, self.terrain.style = (lambda b: {"base": "vanilla"}), refuse
        self.assertEqual(self.hm.road_style(None), {})

    def test_a_seabed_layer_gets_the_keys_that_change_a_material(self):
        self.hm.extent = lambda b: {}
        self.terrain.style = lambda b: {"beach": {"mode": "coast", "reach": 24.0}, "tree_density": 2.0, "small_plants": 1.0, "palette": {"flat": [[1009, 1.0]]}}
        self.assertEqual(self.hm.road_style(None), {"beach": {"mode": "coast", "reach": 24.0}, "palette": {"flat": [[1009, 1.0]]}})

    def test_a_layer_without_roads_gets_none(self):
        self.hm.curves = lambda b: [({"kind": "rail"}, {}, "p")]
        self.terrain.style = lambda b: {"palette": {"flat": [[1009, 1.0]]}}
        self.assertEqual(self.hm.road_style(None), {})


class ListFile(unittest.TestCase):
    """`@list.txt` stands for the curve paths in that file (r6_track.py, road_rules.py, terrain_locked.py): a network with more roads than fit on a Windows command line
    (32,767 characters; the 313 roads of the Paris pilot did not)."""
    N = 480

    @classmethod
    def setUpClass(cls):
        cls.dir = os.path.join(TMP, "a_rather_long_folder_name_for_the_curve_files_of_a_big_network_so_that_the_paths_fill_the_command_line")
        os.makedirs(cls.dir, exist_ok=True)
        cls.pads = os.path.join(TMP, "pads_list.npy")
        make_map(cls.pads, 513)
        cvs = []
        for i in range(cls.N):
            u, v = 150 + (i % 24) * 150.0, 150 + (i // 24) * 190.0
            cv = road("r%04d" % i, [(u, v, 0.5), (u + 100.0, v + 20.0, 0.5)])
            cv["segments"] = 1
            cvs.append(cv)
        cls.paths = write_curves(cls.dir, cvs)
        cls.list = os.path.join(TMP, "curves.txt")
        with open(cls.list, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("".join(p + "\n" for p in cls.paths))
        cls.base = os.path.join(TMP, "list_base_sites.json")
        json.dump({"cell": list(CELL), "sites": []}, open(cls.base, "w"))

    def run_tool(self, script, *args):
        return subprocess.run([sys.executable, "-E", os.path.join(WS, "tools", "re", script)] + [str(a) for a in args], cwd=WS, capture_output=True, text=True)

    def test_the_old_form_does_not_fit_and_the_list_does(self):
        out = os.path.join(TMP, "list_sites.json")
        if os.name == "nt":
            self.assertGreater(sum(len(p) + 1 for p in self.paths), 32767)
            with self.assertRaises(OSError):                                          # WinError 206: the filename or extension is too long
                self.run_tool("r6_track.py", "sites", self.base, out, *self.paths)
        r = self.run_tool("r6_track.py", "sites", self.base, out, "@" + self.list)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(json.load(open(out))["corridors"]), self.N)

    def test_bake_rules_and_locked_take_the_list(self):
        want = os.path.join(TMP, "list_want.npy")
        r6_track.cmd_bake(self.pads, want, self.paths, OPTS)                           # in this process: no command line
        got = os.path.join(TMP, "list_got.npy")
        r = self.run_tool("r6_track.py", "bake", self.pads, got, "@" + self.list, "--cell", "%d,%d" % CELL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(open(got, "rb").read(), open(want, "rb").read())
        self.assertGreater(int((np.load(got) != np.load(self.pads)).sum()), 1000)
        sites = os.path.join(TMP, "list_sites2.json")
        self.assertEqual(self.run_tool("r6_track.py", "sites", self.base, sites, "@" + self.list).returncode, 0)
        r = self.run_tool("road_rules.py", got, sites, "@" + self.list, "--cell", "%d,%d" % CELL)
        self.assertIn("road rules: %d roads" % self.N, r.stdout, r.stdout[-400:] + r.stderr[-400:])
        png, png2 = os.path.join(TMP, "list_locked.png"), os.path.join(TMP, "list_locked2.png")
        self.assertEqual(self.run_tool("terrain_locked.py", png, sites, "@" + self.list, "--cell", "%d,%d" % CELL, "--res", 129).returncode, 0)
        self.assertEqual(self.run_tool("terrain_locked.py", png2, sites, *(self.paths[:5] + ["--cell", "%d,%d" % CELL, "--res", 129])).returncode, 0)
        self.assertNotEqual(open(png, "rb").read(), open(png2, "rb").read())           # more roads are locked than the first five: the list was read whole


if __name__ == "__main__":
    unittest.main()
