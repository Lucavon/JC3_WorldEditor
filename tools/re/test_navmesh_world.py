"""B2c tests: navmesh tiles over a tile grid that is not vanilla's (Europe: 128 x 128 tiles of 512 m from -27,648 / -39,936).

Run: python -m unittest tools/re/test_navmesh_world.py   (from workspace/; a synthetic island, no game data, ~1 min)

What they pin down: the tile names / bounds follow the world layout's maps origin on both axes, all-sea tiles are not written and the
streaming sets list only tiles that exist, vanilla tiles are not merged into a grid that is not vanilla's, the checker's tolerance covers
float32 spacing far from the origin, `check` gives the same text with a pool as in one process, and `renumber` turns the tiles of one
grid into byte for byte the tiles a bake for the other grid makes.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import navmesh as N  # noqa: E402
import navmesh_gen as G  # noqa: E402
import worldlayout as wl  # noqa: E402

SIZE, ORIGIN = 65536, (-27648, -39936)
EUROPE = (ORIGIN[0], ORIGIN[1], SIZE)           # maps = the world: 128 x 128 tiles
OLD = wl.VANILLA_MAPS                           # maps = the old square: 64 x 64 tiles from -16,384


class Layout:
    """The Europe world with the given navmesh grid, restored to vanilla afterwards."""

    def __init__(self, maps):
        self.maps = maps

    def __enter__(self):
        wl.configure(SIZE, ORIGIN, maps=self.maps)
        return self

    def __exit__(self, *a):
        wl.configure()


def island(path, maps, rotate=False):
    """One cell (4096 m, 513 px = 8 m) of sea with an island, a 66 degree scarp (x 2,500) and a lagoon; row 0 = Z max (the builder's file order).
    The sidecar tags the file for the layout (HeightmapIsland refuses another)."""
    n = 513
    x = np.linspace(0, 4096, n)[None, :]
    z = np.linspace(0, 4096, n)[:, None]
    h = 70 * np.exp(-((x - 2000) ** 2 + (z - 2200) ** 2) / (2 * 450.0 ** 2)) - 9
    h += 110 / (1 + np.exp(-(x - 2500) / 12.0)) * np.exp(-((z - 2200) ** 2) / (2 * 500.0 ** 2))        # the scarp
    h -= 14 * np.exp(-((x - 1500) ** 2 + (z - 2000) ** 2) / (2 * 150.0 ** 2))                           # a lagoon in the island
    np.save(path, np.ascontiguousarray(h[::-1]).astype(np.float32))
    with wl_env(maps) as env:
        json.dump({"cells": [1, 1], "fade": 0.0, "lower": True, "base": "seabed", "world": env}, open(path + ".json", "w"))


@contextlib.contextmanager
def wl_env(maps):
    with Layout(maps):
        yield wl.env()


def build(out, cell, heightmap, maps, jobs=1, vanilla_dir=None):
    with Layout(maps), contextlib.redirect_stdout(io.StringIO()) as buf:
        G.build(out, cell[0], cell[1], heightmap=heightmap, jobs=jobs, vanilla_dir=vanilla_dir)
    return buf.getvalue()


def read(path):
    with open(path, "rb") as f:
        return f.read()


def names(out):
    return sorted(os.path.splitext(f)[0] for f in os.listdir(os.path.join(out, "ai", "tiles")) if f.endswith(".navmeshc"))


def check(out, maps, jobs):
    with Layout(maps), contextlib.redirect_stdout(io.StringIO()) as buf:
        G.check([os.path.join(out, "ai", "tiles")], jobs=jobs)
    return buf.getvalue()


class NavmeshWorldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="b2c_")
        cls.eu_hm, cls.old_hm = (os.path.join(cls.d, "eu.npy"), os.path.join(cls.d, "old.npy"))
        island(cls.eu_hm, EUROPE)
        island(cls.old_hm, OLD)
        cls.cell = (3, 5)                      # world x -15,360 .. -11,264, z -19,456 .. -15,360: half of it beyond the old square (z < -16,384)
        cls.eu = os.path.join(cls.d, "eu")
        cls.out = build(cls.eu, cls.cell, cls.eu_hm, EUROPE)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def test_origin_parameter(self):
        self.assertEqual(N.tile_bounds(3, 4), (-16384 + 3 * 512, -16384 + 4 * 512, -16384 + 4 * 512, -16384 + 5 * 512))
        self.assertEqual(N.tile_bounds(3, 4, ORIGIN), (-27648 + 3 * 512, -39936 + 4 * 512, -27648 + 4 * 512, -39936 + 5 * 512))
        self.assertEqual(N.tile_of(-27648 + 512 * 3 + 5, -39936 + 512 * 4 + 5, ORIGIN), (3, 4))
        self.assertEqual(N.tile_of(-16384 + 512 * 3 + 5, -16384 + 512 * 4 + 5), (3, 4))
        self.assertEqual(N.tile_bounds(3, 4, -16384.0), N.tile_bounds(3, 4))

    def test_names_follow_the_europe_grid(self):
        got = names(self.eu)
        self.assertTrue(got)
        for n in got:
            x, z = map(int, n.split("_"))
            self.assertTrue(0 <= x < 128 and 0 <= z < 128, n)
            # the cell's tiles: x from (-15360 + 27648) / 512 = 24 (8 per cell), z from (-19456 + 39936) / 512 = 40
            self.assertTrue(24 <= x < 32 and 40 <= z < 48, n)

    def test_vertices_inside_their_tile_and_checker_passes(self):
        txt = check(self.eu, EUROPE, 1)
        self.assertIn(", 0 with errors", txt, txt)

    def test_sea_only_tiles_are_not_written_and_streaming_sets_list_existing_tiles(self):
        got = {tuple(map(int, n.split("_"))) for n in names(self.eu)}
        allt = {(x, z) for x in range(24, 32) for z in range(40, 48)}
        self.assertLess(len(got), len(allt))                 # the corners of the cell are sea
        self.assertIn("tiles have walkable terrain", self.out)
        for x, z in sorted(got):
            t = N.parse(read(os.path.join(self.eu, "ai", "tiles", "%d_%d.navmeshc" % (x, z))))
            want = sorted(N.tile_uid(x + dx, z + dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1) if (dx or dz) and (x + dx, z + dz) in got)
            self.assertEqual(sorted(s["opp"] for s in t["mesh"]["streaming_sets"]), want, (x, z))
            self.assertEqual(sorted(s["opp"] for s in t["graph"]["streaming_sets"]), want, (x, z))
            self.assertEqual(t["mesh"]["user_data"], N.tile_uid(x, z))

    def test_scarp_is_not_walkable(self):
        """The scarp at local x 2,500 is 66 degrees (max_slope 45): no face has all its corners inside the band over it."""
        faces = inside = 0
        for n in names(self.eu):
            t = N.parse(read(os.path.join(self.eu, "ai", "tiles", n + ".navmeshc")))
            V, E = t["mesh"]["vertices"], t["mesh"]["edges"]
            for s, _, k, *_ in t["mesh"]["faces"]:
                p = [V[E[s + i][0]] for i in range(k)]
                faces += 1
                if all(2490 < q[0] + 15360 < 2510 and abs(q[2] + 19456 - 2200) < 300 for q in p):
                    inside += 1
        self.assertGreater(faces, 400)
        self.assertEqual(inside, 0)

    def test_vanilla_tiles_are_not_merged_into_a_foreign_grid(self):
        """A stand-in 'vanilla' directory holding a tile named like one of ours: merged in the vanilla grid, ignored in the Europe grid."""
        van = os.path.join(self.d, "van")
        os.makedirs(van, exist_ok=True)
        some = names(self.eu)[0]
        shutil.copyfile(os.path.join(self.eu, "ai", "tiles", some + ".navmeshc"), os.path.join(van, some + ".navmeshc"))
        out = os.path.join(self.d, "eu_van")
        txt = build(out, self.cell, self.eu_hm, EUROPE, vanilla_dir=van)
        self.assertIn("vanilla tiles are not merged in", txt)
        # the old square's grid inside the Europe world: the same names are vanilla's Medici, not merged either (w0a's first stage had 1,184)
        old_hm = os.path.join(self.d, "old_van.npy")
        island(old_hm, OLD)
        ref = os.path.join(self.d, "old_ref")
        build(ref, (6, 10), old_hm, OLD)
        van2 = os.path.join(self.d, "van2")
        os.makedirs(van2, exist_ok=True)
        some2 = names(ref)[0]
        shutil.copyfile(os.path.join(ref, "ai", "tiles", some2 + ".navmeshc"), os.path.join(van2, some2 + ".navmeshc"))
        out2 = os.path.join(self.d, "old_van_out")
        txt2 = build(out2, (6, 10), old_hm, OLD, vanilla_dir=van2)
        self.assertIn("vanilla tiles are not merged in", txt2)
        self.assertEqual(read(os.path.join(ref, "ai", "tiles", some2 + ".navmeshc")), read(os.path.join(out2, "ai", "tiles", some2 + ".navmeshc")))

    def test_check_with_a_pool_prints_what_one_process_prints(self):
        old, G.CHECK_POOL_MIN = G.CHECK_POOL_MIN, 3           # the pool is used above CHECK_POOL_MIN tiles
        try:
            self.assertGreater(len(names(self.eu)), 3)
            self.assertEqual(check(self.eu, EUROPE, 1), check(self.eu, EUROPE, 3))
        finally:
            G.CHECK_POOL_MIN = old

    def test_far_from_the_origin_the_checker_tolerates_float32_spacing(self):
        """Cell (15, 0): x 33,792 .. 37,888, z -39,936 .. -35,840: float32 steps of 4 mm (the old 1 mm tolerance is 1/4 of one)."""
        hm = os.path.join(self.d, "far.npy")
        island(hm, EUROPE)
        out = os.path.join(self.d, "far")
        build(out, (15, 0), hm, EUROPE)
        got = names(out)
        self.assertTrue(got)
        self.assertTrue(all(0 <= int(n.split("_")[0]) < 128 for n in got))
        self.assertGreater(max(int(n.split("_")[0]) for n in got), 118)          # (33,792 + 27,648) / 512 = 120
        self.assertIn(", 0 with errors", check(out, EUROPE, 1))
        self.assertGreater(G._tol(37000.0), 1e-3)
        self.assertEqual(G._tol(10000.0), 1e-3)

    def test_renumber_is_a_bake_for_the_other_grid(self):
        """The same ground baked for the old square's grid and renumbered by (22, 46) = the bake for the Europe grid, byte for byte.
        (The old square holds the cell at tiles x (-15,360 + 16,384) / 512 = 2.. ; only cells inside it can be compared.)"""
        cell_old = (6, 10)                                                   # world x -3,072 .. 1,024, z 1,024 .. 5,120
        old_hm, eu_hm = os.path.join(self.d, "o2.npy"), os.path.join(self.d, "e2.npy")
        island(old_hm, OLD)
        island(eu_hm, EUROPE)
        a, b, c = (os.path.join(self.d, k) for k in ("ren_old", "ren_eu", "ren_new"))
        build(a, cell_old, old_hm, OLD)
        build(b, cell_old, eu_hm, EUROPE)
        with contextlib.redirect_stdout(io.StringIO()):
            G.renumber(os.path.join(a, "ai", "tiles"), os.path.join(c, "ai", "tiles"), 22, 46)
        self.assertEqual(names(b), names(c))
        self.assertTrue(names(b))
        for n in names(b):
            self.assertEqual(read(os.path.join(b, "ai", "tiles", n + ".navmeshc")), read(os.path.join(c, "ai", "tiles", n + ".navmeshc")), n)

    def test_step_lists_every_tile_of_the_europe_grid(self):
        """steps/navmesh.tile_values on the 16 x 16 cell layer: all 128 x 128 ids with the Europe grid, 64 x 64 with the old square's."""
        sys.path.insert(0, os.path.join(HERE, "..", "editor"))
        from steps import navmesh as nav_step

        class B:
            origin = (float(ORIGIN[0]), float(ORIGIN[1]))
            cell = (0, 0)
            shared = {"extent": {"cells": [16, 16]}}

            class detail:
                @staticmethod
                def patch(d, x, z, s):
                    return 8 if d.endswith("step") else 45.0

                @staticmethod
                def record(*a):
                    pass
            t = {}
        with Layout(EUROPE):
            tv = nav_step.tile_values(B())
        self.assertEqual(len(tv), 128 * 128)
        self.assertIn("0_0", tv)
        self.assertIn("127_127", tv)
        with Layout(OLD):
            tv = nav_step.tile_values(B())
        self.assertEqual(len(tv), 64 * 64)
        self.assertIn("63_63", tv)

    def test_step_with_no_tile_in_the_square_builds_nothing(self):
        """A layer wholly outside the engine's tile square (window cell 3, 14 with the old square's grid) has no tiles: plan() must not
        index an empty group list (IndexError, found by w0a-build) and must drop the output of an earlier build of the same directory."""
        sys.path.insert(0, os.path.join(HERE, "..", "editor"))
        from steps import navmesh as nav_step
        from steps import terrain as terrain_step
        work = os.path.join(self.d, "nostep")

        class B:
            origin = (ORIGIN[0] + 3 * 4096.0, ORIGIN[1] + 14 * 4096.0)
            cell = (3, 14)
            jobs = 1
            layer = {}
            shared = {"extent": {"cells": [1, 1]}}
            t = {}

            class detail:
                layer, base = {}, {}

                @staticmethod
                def patch(d, x, z, s):
                    return 8 if d.endswith("step") else 45.0

                @staticmethod
                def record(*a):
                    pass

            def d(self, *p):
                return os.path.join(work, *p)

            def stage(self, n):
                return self.d(n, "stage")

            def later(self, *a):
                raise AssertionError("a step was scheduled")
        b = B()
        os.makedirs(os.path.join(b.stage("navmesh"), "ai", "tiles"))
        open(b.d("navmesh", "stamp.json"), "w").write("{}")
        saved = (nav_step.heightmap.H, nav_step.heightmap.S, nav_step.heightmap.extent, nav_step.props.cutouts, terrain_step.cliffs)
        nav_step.heightmap.H, nav_step.heightmap.S = (lambda b: "H.npy"), (lambda b: "S.json")
        nav_step.heightmap.extent, nav_step.props.cutouts, terrain_step.cliffs = (lambda b: {"cells": [1, 1]}), (lambda b: None), (lambda b: [])
        try:
            with Layout(OLD), contextlib.redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(nav_step.tile_values(b), {})
                nav_step.plan(b)
        finally:
            nav_step.heightmap.H, nav_step.heightmap.S, nav_step.heightmap.extent, nav_step.props.cutouts, terrain_step.cliffs = saved
        self.assertIn("nothing to build", buf.getvalue())
        self.assertFalse(os.path.isdir(b.stage("navmesh")))
        self.assertFalse(os.path.exists(b.d("navmesh", "stamp.json")))

    def test_renumber_refuses_a_foreign_uid(self):
        src, dst = os.path.join(self.d, "rs"), os.path.join(self.d, "rd")
        os.makedirs(src, exist_ok=True)
        some = names(self.eu)[0]
        x, z = map(int, some.split("_"))
        t = N.parse(read(os.path.join(self.eu, "ai", "tiles", some + ".navmeshc")))
        t["mesh"]["user_data"] ^= 1
        with open(os.path.join(src, "%d_%d.navmeshc" % (x, z)), "wb") as f:
            f.write(N.build(t))
        with self.assertRaises(SystemExit):
            G.renumber(src, dst, 1, 1)


class SettleCutsTests(unittest.TestCase):
    """2026-11-06: Europe's capitals put a building edge exactly on the 8 m lattice and the cutter refused the tile."""
    H = staticmethod(lambda X, Z: np.full(np.shape(X), 1030.0))

    def polys(self, cuts):
        return G.terrain_polys(self.H, 0, 0, 8.0, 45.0, cuts, 1023.5, None, (0, 0))

    def test_edge_on_the_lattice_is_moved_and_then_cuts(self):
        for cut in ((100.0, 100.0, 0.0, 16.0, 8.0), (100.0, 100.0, 0.0, 12.0, 12.0)):      # an edge on a grid line; corners on the diagonals
            with self.assertRaises(AssertionError):
                self.polys([cut])
            cuts, moved = G.settle_cuts(self.H, [cut], (0, 0), 8.0, 45.0, 1023.5)
            self.assertEqual(moved, [0])
            self.assertLess(max(abs(cuts[0][0] - cut[0]), abs(cuts[0][1] - cut[1])), 0.01)
            self.assertTrue(self.polys(cuts)[1])

    def walkable(self, cuts):
        verts, polys, _ = self.polys(G.merge_cuts(cuts)[0])
        return sum(abs(G.polygon_area_xz([verts[i] for i in p])) for p in polys)

    def test_touching_footprints_are_cut_as_one_outline_without_moving(self):
        """2026-11-06 isla_nicla: Ctrl+D containers in a row (same z, 3.38 m apart, 0.5 m margins overlapping) share their edge lines,
        and cut one after another the second one's edge runs through the first one's corners. Merged, they are one outline: nothing
        moves, and the walkable area loses exactly the union's area."""
        full = self.walkable([])
        w, l = 2.885 + 1.0, 7.828 + 1.0
        cases = [  # (footprints, area of their union)
            ([(103.242 + 3.38 * k, 110.281, 0.0, w, l) for k in range(4)], (3 * 3.38 + w) * l),                    # a row of containers
            ([(102.247, 103.413, 0.0, 1.617, 1.673), (103.37, 103.413, 0.0, 1.617, 1.673), (104.49, 103.413, 0.0, 1.617, 1.673)],
             (104.49 - 102.247 + 1.617) * 1.673),                                                                    # a row of chairs
            ([(100.3, 100.3, 0.0, 10.0, 2.0), (104.3, 104.3, 0.0, 2.0, 10.0)], 20.0 + 20.0 - 2.0 * 2.0),            # an L (not convex)
            ([(100.0, 100.0, 0.0, 6.0, 4.0), (106.0, 100.0, 0.0, 6.0, 4.0)], 12.0 * 4.0),                           # sharing an edge exactly
        ]
        for row, union in cases:
            with self.assertRaises(AssertionError):
                self.polys(row)                    # one after another: refused (as before the merge)
            self.assertEqual(len(G.cut_groups(row)), 1)
            cuts, moved = G.settle_cuts(self.H, row, (0, 0), 8.0, 45.0, 1023.5)
            self.assertEqual((cuts, moved), (row, []))    # nothing moves
            self.assertAlmostEqual(full - self.walkable(row), union, places=6)
        row = [(103.242 + 3.38 * k, 110.281, 0.0, w, l) for k in range(4)]
        outline = G.merge_cuts(row)[0][0]
        self.assertIsInstance(outline, G.Outline)
        self.assertEqual(len(outline), 4)                  # a row's union is one rectangle: its straight-through corners are dropped

    def test_turned_overlapping_footprints_are_merged(self):
        cuts = [(100.0, 100.0, 30.0, 8.0, 3.0), (103.0, 102.0, 30.0, 8.0, 3.0), (130.0, 130.0, 0.0, 2.0, 2.0)]
        self.assertEqual(G.cut_groups(cuts), [[0, 1], [2]])
        shapes = G.merge_cuts(cuts)[0]
        self.assertIsInstance(shapes[0], G.Outline)
        self.assertIsNone(shapes[1])
        self.assertEqual(shapes[2], cuts[2])               # a footprint alone stays a rectangle (same cut as ever)
        self.assertTrue(self.polys(shapes)[1])

    def test_corner_contact_is_not_merged(self):
        self.assertEqual(G.cut_groups([(100.0, 100.0, 0.0, 4.0, 4.0), (104.0, 104.0, 0.0, 4.0, 4.0)]), [[0], [1]])

    def test_clean_footprints_keep_their_exact_values(self):
        cuts = [(101.3, 97.7, 17.0, 9.0, 5.0), (140.25, 60.75, 0.0, 10.0, 6.0)]
        self.assertEqual(G.settle_cuts(self.H, cuts, (0, 0), 8.0, 45.0, 1023.5), (cuts, []))


if __name__ == "__main__":
    unittest.main(verbosity=2)
