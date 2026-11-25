"""Steep ground tests (steep-sculpt, docs/terrain.md "Steep ground"; python -m unittest tools.editor.test_steep).

tools/re/terrain_steep.py on synthetic walls: its sphere codes are the writer's (build_patch) code for code; the writer refuses a
quad whose sphere needs a code above 15 instead of capping it; patch_split splits exactly the cells that need it (LOD 9 and
LOD 10), the split patch passes terrain_gen_check; a wall no split holds is a spot with its place; gentle ground keeps
today's split / flags (no byte changes). The editor side: the pre-check (build.py check) lists a sculpted tower too steep for
any mesh as terrain.too_steep errors at its place on a copy of hm_island (build/steep_test), and a wall the split holds as none.
Needs build/clone_c (template patches) for the written-patch tests, build/verify_gb4 for the frozen-island test."""
import contextlib
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from collections import Counter

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_gen as tg  # noqa: E402
import terrain_gen_check as tgc  # noqa: E402
import terrain_steep as ts  # noqa: E402
import terrain_unpack  # noqa: E402
import test_t6  # noqa: E402

HAVE_TEMPLATES = os.path.isdir(tg.TEMPLATE_DIR)
REF = os.path.join(WS, "build", "verify_gb4", "work")
HAVE_REF = os.path.exists(os.path.join(REF, "heightmap", "heightmap.npy"))
ISLAND = os.path.join(WS, "projects", "hm_island.jc3proj")
X0, Z0 = -11264.0, 6144.0                      # origin of LOD 9 patch (10, 44) and LOD 10 patch (5, 22) (vanilla layout)
LOD10_AT = 5.5 * 1024 / 24                     # 234.67 m: the middle of a LOD 10 grid-24 quad


class _Wall:
    """Sea floor with a wall along Z at x = X0 + at: `rise` m over a logistic step of `width` m (steepest slope rise / (4 width)).
    at 224 m = the middle of a LOD 9 grid-24 quad (10.5 x 21.33 m) and the edge between two of its split quads; LOD10_AT the same
    for LOD 10."""
    seed = 1

    def __init__(self, rise, width, at=224.0):
        self.rise, self.width, self.at = rise, width, at

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        u = (x - X0 - self.at) / self.width
        return tg.SEA - 30 + self.rise / (1 + np.exp(-np.clip(u, -60, 60))) + 0 * z


_WALLS = {}


def Wall(rise, width, at=224.0):
    """The wall as the kernels read a height field (test_t6.baked), one per set of numbers."""
    key = (rise, width, at)
    if key not in _WALLS:
        _WALLS[key] = test_t6.baked(_Wall(rise, width, at))
    return _WALLS[key]


def file_codes(path):
    """Counter of the sphere radius codes in a patch's QuadInfos."""
    with tempfile.TemporaryDirectory() as d:
        with contextlib.redirect_stdout(io.StringIO()):
            terrain_unpack.main(path, d)
        q = open(os.path.join(d, "mesh0_QuadInfos.bin"), "rb").read()
    return Counter(struct.unpack_from("<IIHHHHIf", q, k * 24)[6] >> 28 for k in range(len(q) // 24))


def run(grid=24):
    """The run dict patch_split reads (prepare() makes it from the command line)."""
    return {"fine": None, "grid": grid, "flags": (grid, True, True, True, False, 0.0, "-200,800")}


class Codes(unittest.TestCase):
    def test_bound_numbers(self):
        """Code 15 = 16 * unit * sqrt(3): 110.9 m at LOD 9, 221.7 m at LOD 10 (the module doc's numbers)."""
        self.assertAlmostEqual(16 * 4 * 3 ** 0.5, 110.85, 2)
        self.assertAlmostEqual(16 * 8 * 3 ** 0.5, 221.70, 2)

    def test_flat_needs_small_codes(self):
        c, rise, cl = ts.quad_codes(Wall(0, 1), 9, 10, 44, 24)
        self.assertEqual(c.shape, (24, 24))
        self.assertLessEqual(c.max(), 3)
        self.assertEqual(float(rise.max()), 0.0)
        self.assertEqual(float(cl.max()), 0.0)

    def test_gentle_bound(self):
        self.assertTrue(ts.gentle(1.0, 9, 24))                  # 45 degrees: a 21 m quad holds 30 m
        self.assertFalse(ts.gentle(12.5, 9, 24))                # 85 degrees
        self.assertTrue(ts.gentle(5.0, 10, 24))

    @unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
    def test_codes_are_the_writers(self):
        """On a wall the grid still holds (codes up to 15), quad_codes gives the written file's codes, quad for quad (histogram)."""
        H = Wall(200, 4)
        c, _, _ = ts.quad_codes(H, 9, 10, 44, 24)
        self.assertGreater(c.max(), 8)                          # well above vanilla's 17-texel range: a real test
        self.assertLessEqual(c.max(), ts.CODE_MAX)
        d = tempfile.mkdtemp(prefix="steep_")
        try:
            dst, st = tg.write_patch(d, 9, 10, 44, H, 24)
            self.assertEqual(file_codes(dst), Counter(c.ravel().tolist()))
        finally:
            shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
class Writer(unittest.TestCase):
    def test_refuses_instead_of_capping(self):
        """A 300 m wall at 85 degrees in one 21 m quad: the writer used to cap the code at 15 (terrain_gen_check: sphere miss);
        now it refuses with the place and the reason."""
        d = tempfile.mkdtemp(prefix="steep_")
        try:
            with self.assertRaises(SystemExit) as e:
                tg.write_patch(d, 9, 10, 44, Wall(300, 4), 24)
            self.assertIn("needs sphere code", str(e.exception))
            self.assertRegex(str(e.exception), r"a quad at \(-110[34]\d, \d+\)")
            self.assertIn("needs sphere code", str(e.exception))   # the adaptive ladder treats it as a mesh refusal
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def check_split(self, lod, px, pz, H):
        tg._STEEP.clear()
        a = run()
        mask, spots = ts.split(H, lod, px, pz, 24)
        self.assertTrue(mask.any())
        self.assertEqual(spots, [])
        split, flags = tg.patch_split(a, H, lod, px, pz)
        self.assertTrue((split["mask"] == mask).all())
        self.assertEqual(split["tile"], ts.FINE_TILE)
        self.assertEqual(split["steep"], int(mask.sum()))
        self.assertEqual(flags[:len(a["flags"])], a["flags"])
        self.assertEqual(flags[len(a["flags"]):][:2], ("steep", ts.FINE_TILE))
        cols = np.nonzero(mask.any(axis=0))[0]
        self.assertTrue(all(abs((i + 0.5) * 512 * 2 ** (lod - 9) / 24 - H.at) < 64 * 2 ** (lod - 9) for i in cols))   # only at the wall
        d = tempfile.mkdtemp(prefix="steep_")
        try:
            dst, st = tg.write_patch(d, lod, px, pz, H, 24, split=split)
            self.assertEqual(st["quads"], 576 + 3 * int(mask.sum()))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                ok = tgc.check_patch(dst, H)
            self.assertTrue(ok, out.getvalue())
            self.assertNotIn("sphere miss", out.getvalue())
            return st
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_lod9_wall_split_and_checked(self):
        st = self.check_split(9, 10, 44, Wall(300, 4))
        self.assertEqual(st["clamped"], 0)                      # LOD 9: the split cells also no longer clamp

    def test_lod10_wall_split_and_checked(self):
        self.check_split(10, 5, 22, Wall(600, 8, LOD10_AT))

    def test_clamped_lod9_cells_split(self):
        """A 140 m step in 4 m: the sphere fits a 21 m quad, the displacement (+-64 m off the quad's plane) does not; at LOD 9 those
        cells are split too (their surface is the collision), at LOD 10 a clamp stays as it always was."""
        H = Wall(140, 1, 229)                                    # off the quad's middle: far off its plane
        c, _, cl = ts.quad_codes(H, 9, 10, 44, 24)
        self.assertLessEqual(c.max(), ts.CODE_MAX)
        self.assertGreater(float(cl.max()), 1.0)
        mask, spots = ts.split(H, 9, 10, 44, 24)
        self.assertTrue(((cl > 0) <= mask).all() and mask.any())
        _, _, fcl = ts.quad_codes(H, 9, 10, 44, 24, 2, ts.FINE_TILE)
        self.assertEqual(float(fcl.max()), 0.0)
        self.assertFalse(ts.split(Wall(140, 1, 229), 10, 5, 22, 24)[0].any())


class Impossible(unittest.TestCase):
    def test_spot_with_place_and_fix(self):
        """1,500 m in 4 m: no split holds it; the spot names its place (the wall's line) and the fix in plain words."""
        mask, spots = ts.split(Wall(1500, 1), 9, 10, 44, 24)
        self.assertTrue(mask.any() and spots)
        for s in spots:
            self.assertLess(abs(s["pos"][0] - (X0 + 224)), 12)
            self.assertTrue(Z0 <= s["pos"][1] <= Z0 + 512)
        places = ts.cluster(spots)
        self.assertLessEqual(len(places), 5)                    # a 512 m wall: a few places, 128 m apart
        t = ts.describe(places[0])
        self.assertIn("Wall too steep here", t)
        self.assertIn("Smooth it or lower it", t)
        self.assertIn("degrees", t)

    def test_cluster_caps(self):
        spots = [{"pos": [i * 1000.0, 0.0], "rise": 500.0, "quad": 10.67} for i in range(30)]
        out = ts.cluster(spots)
        self.assertEqual(len(out), ts.PLACES_MAX)
        self.assertEqual(out[-1]["more"], 30 - ts.PLACES_MAX)
        self.assertIn("10 more places", ts.describe(out[-1]))

    def test_unsplit_layer_overflow(self):
        """An adaptive / sloped LOD 9 build does not split: overflow lists every 21 m quad the wall overfills."""
        self.assertTrue(ts.overflow(Wall(300, 4), 9, 10, 44, 24))
        self.assertEqual(ts.overflow(Wall(100, 4), 9, 10, 44, 24), [])


class Unchanged(unittest.TestCase):
    def test_gentle_patch_keeps_flags(self):
        tg._STEEP.clear()
        a = run()
        self.assertEqual(tg.patch_split(a, Wall(100, 20), 9, 10, 44), (None, a["flags"]))
        self.assertEqual(tg.patch_split(a, Wall(100, 20), 11, 2, 11), (None, a["flags"]))

    def test_adaptive_layer_not_split(self):
        tg._STEEP.clear()
        old = dict(tg.MESH)
        try:
            tg.MESH.update(mode="adaptive")
            a = run()
            self.assertEqual(tg.patch_split(a, Wall(300, 4), 9, 10, 44), (None, a["flags"]))
            self.assertIsNotNone(tg.patch_split(a, Wall(600, 8, LOD10_AT), 10, 5, 22)[0])      # LOD 10-12 stay uniform grids
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)

    @unittest.skipUnless(HAVE_REF, "needs build/verify_gb4 (frozen island)")
    def test_frozen_island_has_no_steep_cell(self):
        """The frozen island (and so every patch byte-identity test on it) has no cell the steep split would touch."""
        H = tg.heightfield(1, 5, heightmap=os.path.join(REF, "heightmap", "heightmap.npy"))
        self.assertEqual(ts.scan(H, {9: 24, 10: 16, 11: 16, 12: 16}), [])
        for lod, px, pz in tg.cell_tasks(H, [9, 10, 11, 12]):
            self.assertFalse(ts.split(H, lod, px, pz, 24 if lod == 9 else 16)[0].any(), (lod, px, pz))


@unittest.skipUnless(os.path.isdir(ISLAND), "needs projects/hm_island.jc3proj")
class PreCheck(unittest.TestCase):
    """build.py check (precheck.check_project) on copies of hm_island with a sculpt tile."""

    @classmethod
    def copy(cls, name, rise, width):
        import jc3proj as jp
        d = os.path.join(WS, "build", "steep_test", name + ".jc3proj")
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(ISLAND, d)
        lay = jp.Project(d).layers[0]
        sd = os.path.join(lay["_dir"], "sculpt")
        os.makedirs(sd, exist_ok=True)
        c = np.arange(256) * 2.0
        step = lambda u: 1 / (1 + np.exp(-np.clip(u / width, -60, 60)))
        # a block 230..470 m x 128..384 m of the tile, every side as steep as its wall (inside the tile: its edge would be a cliff)
        tile = rise * (step(c - 230) * step(470 - c))[None, :] * (step(c - 128) * step(384 - c))[:, None]
        path = os.path.join(sd, "3_3.npy")
        np.save(path, np.ascontiguousarray(tile, dtype=np.float32))
        return d, lay["origin"]

    def issues(self, d):
        import precheck
        return [i for i in precheck.check_project(d)["issues"] if i["rule"] == "terrain.too_steep"]

    def test_tower_is_an_error_at_its_place(self):
        d, (ox, oz) = self.copy("tower", 1500, 1)
        found = self.issues(d)
        self.assertTrue(found)
        for i in found:
            self.assertEqual(i["severity"], "error")
            self.assertIsNone(i["entity"])
            self.assertEqual(i["step"], "terrain")
            self.assertTrue(ox + 3 * 512 + 180 <= i["pos"][0] <= ox + 3 * 512 + 520, i["pos"])     # on the block's sides
            self.assertTrue(oz + 3 * 512 + 80 <= i["pos"][1] <= oz + 3 * 512 + 432, i["pos"])
            self.assertIn("Smooth it or lower it", i["text"])

    def test_wall_the_split_holds_is_fine(self):
        d, _ = self.copy("wall", 300, 4)
        self.assertEqual(self.issues(d), [])

    def adaptive(self, d):
        import jc3proj as jp
        lay = jp.Project(d).layers[0]
        p = os.path.join(lay["_dir"], "layer.json")
        with open(p, encoding="utf-8") as f:
            j = json.load(f)
        j.setdefault("terrain", {})["mesh"] = "adaptive"
        with open(p, "w", encoding="utf-8") as f:
            json.dump(j, f, indent=2)

    def test_adaptive_layer_leaves_lod9_to_the_mesher(self):
        """An adaptive LOD 9 (terrain.mesh, a cliff or a 3D sculpt) splits a quad over its sphere code itself: a wall the uniform grid
        could hold only split is fine there (2026-11-21: isla_nicla's shelf walls after its first 3D sculpt stroke); a tower no LOD 10
        mesh holds stays an error."""
        d, _ = self.copy("adaptive_wall", 300, 4)
        self.adaptive(d)
        self.assertEqual(self.issues(d), [])
        d, _ = self.copy("adaptive_tower", 1500, 1)
        self.adaptive(d)
        self.assertTrue(self.issues(d))

    def test_cli_json_has_pos(self):
        import subprocess
        d, _ = self.copy("tower_cli", 1500, 1)
        r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "check", d, "--json"], capture_output=True, text=True,
                           cwd=WS)
        self.assertEqual(r.returncode, 1)
        res = json.loads(r.stdout.strip().splitlines()[-1])
        steep = [i for i in res["issues"] if i["rule"] == "terrain.too_steep"]
        self.assertTrue(steep and all(isinstance(i["pos"], list) and len(i["pos"]) == 2 for i in steep))


if __name__ == "__main__":
    unittest.main()
