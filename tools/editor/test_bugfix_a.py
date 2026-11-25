"""BUGFIX-A tests (docs/work-plans/editor-push-2026-10-22.md §2.5b): the editor's road junctions, roads on multi-cell / base-shape islands, the
terrain check's patch list, readable road-rule messages, the relief on low islands, the editor's ground before a build.
From workspace/:  python -m unittest tools.editor.test_bugfix_a -v
Full builds (tester-b's loop with its snapped junction, a 2 x 2 base-shape island with a road; minutes) only with JC3_SLOW=1.
Writes only build/bugfix_a_test/.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import jc3proj  # noqa: E402
import new_project  # noqa: E402
import r6_track  # noqa: E402

TMP = os.path.join(WS, "build", "bugfix_a_test")
LOOP = os.path.join(WS, "projects", "tb_loop.jc3proj")
VERIFY = os.path.join(WS, "build", "verify_n")
SLOW = os.environ.get("JC3_SLOW") == "1"
SNAP = {"at": "end", "to": {"road": "road", "point": 6}}        # exactly what the editor's draw-curve snap writes


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def loop_copy(tag, terrain, junction=True):
    """tester-b's loop project (read-only original) with both roads on `terrain` and road_2's end snapped onto loop point 6."""
    d = os.path.join(TMP, tag)
    shutil.rmtree(d, ignore_errors=True)
    p = os.path.join(d, "tb_loop.jc3proj")
    shutil.copytree(LOOP, p)
    ef = os.path.join(p, "layers", "island", "entities.json")
    with open(ef) as f:
        ents = json.load(f)
    for e in ents["entities"]:
        if e["kind"] == "road":
            e["props"]["terrain"] = terrain
            e["props"].pop("junctions", None)
            if e["name"] == "road_2" and junction:
                e["props"]["junctions"] = [json.loads(json.dumps(SNAP))]
    with open(ef, "w") as f:
        json.dump(ents, f)
    return p


def steps(p, out, tracks=False):
    """The buildings + heightmap (+ tracks) steps of a project; the StepError message or None."""
    from steps import buildings, heightmap
    from steps.context import Build, StepError
    b = Build(jc3proj.Project(p), out, None, None, True)
    try:
        quiet(buildings.plan, b)
        quiet(heightmap.plan, b)
        if tracks:
            from steps import tracks as tr
            quiet(tr.plan, b)
            b.join()
    except StepError as e:
        return str(e)
    return None


def shape_island(tag, preset, cells, terrain):
    """A fresh base-shape island with a road drawn the way the editor writes it before any build (points at sea level)."""
    d = os.path.join(TMP, tag)
    shutil.rmtree(d, ignore_errors=True)
    p = os.path.join(d, "p.jc3proj")
    quiet(new_project.new, p, "bfa", [2, 2], cells, None, {"preset": preset})
    lj = os.path.join(p, "layers", "island", "layer.json")
    with open(lj) as f:
        layer = json.load(f)
    W, D = 4096 * cells[0], 4096 * cells[1]
    pts = [[W * (0.3 + 0.4 * i / 7), 1024.0, D * 0.5] for i in range(8)]
    road = {"id": "ent_road", "kind": "road", "name": "road", "parent": layer["id"], "pos": [0, 0, 0],
            "props": {"points": pts, "segments": 2, "closed": False, "terrain": terrain, "preset": "Asphalt 2 Lanes",
                      "shoulder": 8.0}}
    with open(os.path.join(p, "layers", "island", "entities.json"), "w") as f:
        json.dump({"entities": [road]}, f)
    return p


class JunctionTests(unittest.TestCase):
    def test_snapped_junction_builds_on_follow_roads(self):
        """The editor's snap (a control-point index) on the default terrain-following roads: heightmap + tracks build (the
        tracks step used to pass the entity's indices next to the densified curve: 'point 33 is 688 m from the junction')."""
        p = loop_copy("junction_follow", "follow")
        self.assertIsNone(steps(p, os.path.join(TMP, "junction_follow", "out"), tracks=True))

    def test_snapped_junction_builds_on_graded_roads(self):
        p = loop_copy("junction_graded", "graded")
        self.assertIsNone(steps(p, os.path.join(TMP, "junction_graded", "out"), tracks=True))

    def test_junction_distance_is_horizontal(self):
        """Ends snapped onto the target's X / Z build even when the two roads got their heights at different times (sea level
        before the first build, the ground after)."""
        a = {"kind": "road", "name": "a", "closed": False, "segments": 1, "points": [[0, 1024, 0], [200, 1024, 0]]}
        b = {"kind": "road", "name": "b", "closed": False, "segments": 1, "points": [[100, 1300, -300], [100, 1300, 0]],
             "junctions": [{"at": "end", "to": {"road": "a", "point": 1}}]}
        b["points"][1] = [200, 1300, 0]
        nets, classes = r6_track.resolve([a, b])
        self.assertTrue(np.allclose(nets[1]["points"][-1], [200, 1024, 0]))      # moved onto the target, its height too

    def test_far_junction_message(self):
        a = {"kind": "road", "name": "road", "closed": False, "segments": 1, "points": [[0, 1024, 0], [200, 1024, 0]]}
        b = {"kind": "road", "name": "road_2", "closed": False, "segments": 1, "points": [[0, 1024, 500], [50, 1024, 300]],
             "junctions": [{"at": "end", "to": {"road": "road", "point": 1}}]}
        with self.assertRaises(SystemExit) as cm:
            r6_track.resolve([a, b])
        msg = str(cm.exception)
        for part in ("road road_2", "its end", "road road", "drag it onto that point", "remove the junction"):
            self.assertIn(part, msg)
        self.assertNotIn("point 1 is", msg)


class RoadRuleTests(unittest.TestCase):
    def test_crossing_without_junction_says_so(self):
        p = loop_copy("crossing", "follow", junction=False)
        err = steps(p, os.path.join(TMP, "crossing", "out"))
        self.assertIsNotNone(err)
        self.assertIn("it crosses road_2 there without a junction", err)
        self.assertIn("rule FLAT", err)                                           # the details stay after the fix

    def test_multi_cell_shape_island_roads(self):
        """Roads on a 2 x 2-cell base-shape island pass the road rules (road_rules read the baked heightmap without its extent
        sidecar = as one cell: 'ground +312 m from the spline')."""
        for terrain in ("follow", "graded"):
            with self.subTest(terrain=terrain):
                p = shape_island("shape2x2_" + terrain, "volcano", (2, 2), terrain)
                self.assertIsNone(steps(p, os.path.join(TMP, "shape2x2_" + terrain, "out")))


class FollowGradeTests(unittest.TestCase):
    """BUGFIX-A2: terrain-following roads grade their own steep stretches (<= r6_track.FOLLOW_MAX_GRADE between points)."""

    def test_flat_enough_road_unchanged(self):
        P = np.array([[12.0 * i, 0.0, 0.0] for i in range(10)])
        y = 1024.0 + np.array([0, 1, 2.5, 3, 2, 1, 0.5, 2, 3.5, 4.0])           # <= 15 % everywhere
        self.assertTrue(np.array_equal(r6_track.grade_limited(P, y, 0.25, False), y))

    def test_steep_stretch_limited(self):
        P = np.array([[12.0 * i, 0.0, 0.0] for i in range(12)])
        y = 1024.0 + np.array([0, 0, 0, 30, 60, 90, 90, 90, 60, 30, 0, 0.0])   # a 250 % ridge
        g = r6_track.grade_limited(P, y, 0.25, False)
        self.assertLessEqual(float(np.abs(np.diff(g)).max()), 0.25 * 12.0 + 1e-3)
        self.assertGreater(float(g.max()), 1024.0 + 10)                        # it still climbs (a cut through the crest)
        c = r6_track.grade_limited(P[:8], y[:8], 0.25, True)                   # a closed loop includes the last -> first edge
        self.assertLessEqual(float(abs(c[0] - c[-1])), 0.25 * np.hypot(*(P[0] - P[7])[[0, 2]]) + 1e-3)

    def test_rugged_mountain_road_builds(self):
        """A follow road on a 1,500 m, ruggedness 2 mountain (up to 248 % between points before the fix) passes the road rules."""
        d = os.path.join(TMP, "a2_rugged")
        shutil.rmtree(d, ignore_errors=True)
        p = os.path.join(d, "p.jc3proj")
        quiet(new_project.new, p, "bfa", [1, 6], (1, 1), None, {"preset": "island", "peak": 1500.0, "ruggedness": 2.0})
        with open(os.path.join(p, "layers", "island", "layer.json")) as f:
            layer = json.load(f)
        R = 4096 * 0.37 * 0.45
        pts = [[2048 + R * np.cos(np.radians(a)), 1024.0, 2048 + R * np.sin(np.radians(a))] for a in np.linspace(0, 160, 10)]
        road = {"id": "ent_road", "kind": "road", "name": "road", "parent": layer["id"], "pos": [0, 0, 0],
                "props": {"points": [[float(v) for v in q] for q in pts], "segments": 2, "closed": False, "terrain": "follow",
                          "preset": "Asphalt 2 Lanes", "shoulder": 8.0}}
        with open(os.path.join(p, "layers", "island", "entities.json"), "w") as f:
            json.dump({"entities": [road]}, f)
        self.assertIsNone(steps(p, os.path.join(d, "out")))
        log = open(os.path.join(d, "out", "work", "heightmap", "r6_follow.log"), encoding="utf-8").read()
        self.assertIn("graded to <= 25 %", log)


class CheckListTests(unittest.TestCase):
    @unittest.skipUnless(os.path.isdir(os.path.join(VERIFY, "out", "terrain")), "needs build/verify_n")
    def test_patch_list_file(self):
        """terrain_gen_check --list FILE (the terrain step passes the patches that way: a 4 x 4-cell island's ~1,400 paths are
        ~170 K characters, Windows takes ~32 K)."""
        pd = os.path.join(VERIFY, "out", "terrain", "jc3", "patches")
        pts = sorted(os.path.join(pd, f) for f in os.listdir(pd) if f.startswith("patch_09_"))[:2]
        os.makedirs(TMP, exist_ok=True)
        lst = os.path.join(TMP, "check_list.txt")
        with open(lst, "w") as f:
            f.write("".join(q + "\n" for q in pts))
        r = subprocess.run([sys.executable, os.path.join(WS, "tools", "re", "terrain_gen_check.py"), "--list", lst, "--cell", "1",
                            "5", "--heightmap", os.path.join(VERIFY, "work", "heightmap", "heightmap.npy")],
                           capture_output=True, text=True, cwd=WS)
        self.assertIn("files with errors: 0 of 2", r.stdout, r.stdout[-500:] + r.stderr[-500:])
        n44 = sum((4 * 2 ** (12 - lod)) ** 2 for lod in (9, 10, 11, 12))           # patches of a 4 x 4-cell extent
        self.assertGreater(n44 * len(pts[0]), 32767)                                 # why the list is a file

    def test_step_uses_the_list(self):
        src = open(os.path.join(HERE, "steps", "terrain.py"), encoding="utf-8").read()
        self.assertIn('"terrain_gen_check.py", "--list", lst', src)


class ReliefTests(unittest.TestCase):
    def test_low_island_has_contours_and_shading(self):
        import backdrop
        c, zf = backdrop.relief_params(70.0)
        self.assertEqual(c, 10.0)
        self.assertGreater(zf, 3.0)
        self.assertEqual(backdrop.relief_params(755.0), (50.0, 1.0))
        r = np.hypot(*np.meshgrid(np.linspace(-1, 1, 512), np.linspace(-1, 1, 512)))
        H = -60.0 + 130.0 * np.exp(-(r / 0.42) ** 2 * 2)                          # the new-project hill (~70 m)
        img = backdrop.hillshade_rgba(H, 8.0)
        land = H > 5
        lum = img[..., :3].astype(float).mean(-1)
        self.assertGreater(lum[land].std(), 12.0)                                  # shading, not a flat disc
        dark = (lum < np.percentile(lum[land], 5)) & land
        self.assertGreater(int(dark.sum()), 200)                                   # contour lines

    def test_ground_before_first_build(self):
        """heightsrc.py export writes the ground the editor uses before a build: the bake's source heightfield, row 0 = Z max."""
        import heightsrc
        import terrain_sites
        p = shape_island("ground", "island", (1, 1), "follow")
        r = heightsrc.export(p, os.path.join(TMP, "ground", "build"))
        self.assertTrue(r["ok"], r)
        lid = jc3proj.Project(p).layers[0]["id"]
        g = np.load(r["layers"][lid]["ground"])
        H = terrain_sites.source(heightsrc.source_file(jc3proj.Project(p).layers[0]), 2, 2)
        x0, z0 = -16384 + 2 * 4096, -16384 + 2 * 4096
        for rr, cc in ((1024, 1024), (100, 1500), (2048, 0), (700, 1300)):
            want = float(H(np.array([x0 + 2.0 * cc]), np.array([z0 + 4096 - 2.0 * rr]))[0]) - 1024.0
            self.assertAlmostEqual(float(g[rr, cc]), want, delta=2e-3)


@unittest.skipUnless(SLOW, "full builds: set JC3_SLOW=1")
class BuildTests(unittest.TestCase):
    def test_tester_loop_with_its_junction(self):
        p = loop_copy("full_loop", "follow")
        r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "build", p, "--out", os.path.join(TMP, "full_loop", "out")],
                           capture_output=True, text=True, cwd=WS)
        self.assertEqual(r.returncode, 0, r.stdout[-1500:])

    def test_two_by_two_shape_island_with_a_road(self):
        p = shape_island("full_2x2", "volcano", (2, 2), "follow")
        r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "build", p, "--out", os.path.join(TMP, "full_2x2", "out")],
                           capture_output=True, text=True, cwd=WS)
        self.assertEqual(r.returncode, 0, r.stdout[-1500:])


if __name__ == "__main__":
    unittest.main()
