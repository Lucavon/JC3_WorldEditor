"""Tests of tools/editor/road_window.py (RD-7: the road check on a window of the layer) against the whole-layer check it replaces for big layers.

    python -E -P tools/editor/test_road_window.py          (from workspace/; writes only below a temp folder and build/road_check/)

A 2 x 2-cell layer on Europe's world (67 MB of ground, a flat plain with a ridge) and a few roads: the window answer for the changed road must be what the whole-layer
check says about that road, the selection and the window must be what they are documented to be, and a change too big for a window is answered with a note.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import road_check as rc  # noqa: E402
import road_window as rw  # noqa: E402

WORLD = {"size": 65536, "origin": [-27648, -39936]}
ORIGIN = [-15360, -19456]        # three cells east and five south of Europe's corner: on Europe's 4096 m grid, off the vanilla one. heightsrc.grids counts the layer's cell from the project's world corner
#                                  (it counted from the vanilla one before heightsrc VERSION 2), so the editor export is the file here and the window check agrees with the whole-layer check
LID = "lyr_00000000a002"
PER = 2048


def road(i, name, pts, junctions=None, parent=LID):
    props = {"points": [[float(x), float(y), float(z)] for x, y, z in pts], "segments": 4, "closed": False, "preset": "Asphalt 2 Lanes", "shoulder": 8.0}
    if junctions:
        props["junctions"] = junctions
    return {"id": "ent_0000000000%02x" % i, "kind": "road", "name": name, "parent": parent, "pos": [0, 0, 0], "yaw": 0, "props": props}


def make_project(root, ridge=True, cells=(2, 2), edge_fade=True):
    pdir = os.path.join(root, "rw.jc3proj")
    ldir = os.path.join(pdir, "layers", "earth")
    os.makedirs(ldir)
    nx, nz = cells
    with open(os.path.join(pdir, "project.json"), "w") as fh:
        json.dump({"format": "jc3proj", "schema": 1, "name": "rw", "layers": ["earth"], "world": WORLD,
                   "build": {"out": os.path.relpath(os.path.join(root, "bld"), WS).replace("\\", "/"), "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"}}, fh)
    with open(os.path.join(ldir, "layer.json"), "w") as fh:
        json.dump({"id": LID, "kind": "island", "name": "T", "origin": ORIGIN, "enabled": True, "entities": "entities.json",
                   "terrain": dict({"heightmap": "heightmap.npy", "bake_res": 2049, "cells": [nx, nz]}, **({"edge_fade": 0, "lower": True} if edge_fade else {}))}, fh)
    h = np.full((nz * PER + 1, nx * PER + 1), 10.0, dtype=np.float32)       # a plain 10 m above the sea
    if ridge:                                                               # a ridge across x = 3000 .. 3060 m of the layer: 30 m high
        c0 = int(3000 / 2)
        h[:, c0:c0 + 6] += 150.0
    np.save(os.path.join(ldir, "heightmap.npy"), h)
    return pdir, ldir


def write_entities(ldir, ents):
    with open(os.path.join(ldir, "entities.json"), "w") as fh:
        json.dump({"entities": ents}, fh)


def world_pts(*xz):
    """layer-frame points at the plain's height (world y = 1024 + 10)."""
    return [(x, 1034.0, z) for x, z in xz]


class Selection(unittest.TestCase):
    def test_select_and_window(self):
        a = road(1, "a", world_pts((100, 100), (1500, 100)))
        b = road(2, "b", world_pts((1500, 100), (1500, 1500)), junctions=[{"at": "start", "to": {"road": "a", "point": "end"}}])
        c = road(3, "c", world_pts((100, 3000), (1000, 3000)))                   # far from a and b
        d = road(4, "d", world_pts((1530, 120), (2400, 120)))                    # within 60 m of a's end
        seeds, lines, _ = rw.select([a, b, c, d], (0.0, 0.0), {"ent_000000000001"})
        self.assertEqual([e["name"] for e in seeds], ["a"])
        self.assertEqual(sorted(e["name"] for e in lines), ["a", "b", "d"])      # b names a in its junctions, d is next to it, c is not touched
        seeds, lines, _ = rw.select([a, b, c, d], (0.0, 0.0), {"ent_000000000003"})
        self.assertEqual(sorted(e["name"] for e in lines), ["c"])
        self.assertEqual(rw.window_cells([c], (0.0, 0.0), (2, 2)), (0, 0, 1, 1))
        far = road(5, "far", world_pts((6000, 6000), (6500, 6100)))
        self.assertEqual(rw.window_cells([far], (0.0, 0.0), (2, 2)), (1, 1, 1, 1))
        self.assertEqual(rw.window_cells([a, far], (0.0, 0.0), (2, 2)), (0, 0, 2, 2))

    def test_foreign_junctions_of_neighbours_are_dropped(self):
        a = road(1, "a", world_pts((100, 100), (1500, 100)))
        b = road(2, "b", world_pts((1500, 100), (1500, 1500)), junctions=[{"at": "start", "to": {"road": "a", "point": "end"}}, {"at": "end", "to": {"road": "z", "point": "start"}}])
        z = road(3, "z", world_pts((1500, 1500), (1500, 3500)))
        seeds, lines, _ = rw.select([a, b, z], (0.0, 0.0), {"ent_000000000001"})
        self.assertEqual(sorted(e["name"] for e in lines), ["a", "b"])
        bl = next(e for e in lines if e["name"] == "b")
        self.assertEqual([j["to"]["road"] for j in bl["props"]["junctions"]], ["a"])        # the one to z is gone, the one to a stays


class Checking(unittest.TestCase):
    def setUp(self):
        os.makedirs(os.path.join(WS, "build", "road_check"), exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="rw_test_", dir=os.path.join(WS, "build", "road_check"))   # on the workspace drive: project.json build.out is relative to it
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def issues_of(self, res, name):
        return sorted((i["rule"], i["severity"], i["msg"]) for i in res["issues"] if i["name"] == name and not i["also"])

    def test_ground_slice_is_the_window(self):
        pdir, ldir = make_project(self.tmp, ridge=False)
        p = os.path.join(ldir, "heightmap.npy")
        h = np.array(np.load(p, mmap_mode="r"))
        h[:] = np.arange(h.shape[1], dtype=np.float32)[None, :] + np.arange(h.shape[0], dtype=np.float32)[:, None] * 0.001
        np.save(p, h)
        s = rw.ground_slice(p, [2, 2], (1, 0, 1, 1))
        self.assertEqual(s.shape, (2049, 2049))
        self.assertTrue(np.array_equal(s, h[2048:4097, 2048:4097]))                  # cells x1 z0: row 0 of the file is Z max, so z0 is the LAST rows; the slice keeps the orientation
        s = rw.ground_slice(p, [2, 2], (0, 1, 2, 1))
        self.assertTrue(np.array_equal(s, h[0:2049, :]))
        with self.assertRaises(ValueError):
            rw.ground_slice(p, [3, 2], (0, 0, 1, 1))

    def test_the_slice_is_what_the_editor_export_holds(self):
        """The ground the whole-layer check copies (heightsrc's export) and the window's slice of the file are the same numbers, in the same orientation."""
        import heightsrc
        pdir, ldir = make_project(self.tmp, ridge=False)
        p = os.path.join(ldir, "heightmap.npy")
        h = np.array(np.load(p))
        h[:] = np.arange(h.shape[1], dtype=np.float32)[None, :] * 0.01 + np.arange(h.shape[0], dtype=np.float32)[:, None] * 0.05        # x and z ramps: a mirror shows
        np.save(p, h)
        r = heightsrc.export(pdir, out=os.path.join(self.tmp, "bx"), only=LID)
        self.assertFalse(r.get("errors"), r)
        g = np.load(os.path.join(self.tmp, "bx", "editor", LID + "_ground.npy"))
        self.assertTrue(np.allclose(g, h, atol=1e-3))
        for cells in ((1, 0, 1, 1), (0, 1, 2, 1), (1, 1, 1, 1)):
            s = rw.ground_slice(p, [2, 2], cells)
            cx, cz, nx, nz = cells
            rows = g.shape[0]
            want = g[rows - 1 - (cz + nz) * 2048:rows - cz * 2048, cx * 2048:(cx + nx) * 2048 + 1]
            self.assertTrue(np.allclose(s, want, atol=1e-3), cells)

    def test_same_answer_as_the_whole_layer(self):
        pdir, ldir = make_project(self.tmp, ridge=True)
        # a runs along z = 500 across the ridge (x 3000..3060): 30 m in 60 m; b is a quiet road on the plain joined to a; c is far away on the plain;
        # d crosses b 30 m above the plain without a junction (fails b's FLAT / WIDTH, as the build does: test_multi_cell_check_says_what_the_build_says)
        a = road(1, "a", world_pts((5, 500), (1500, 500), (2900, 500), (3100, 500), (3500, 500), (5000, 500)))
        b = road(2, "b", world_pts((1500, 500), (1500, 1400), (1500, 2200)), junctions=[{"at": "start", "to": {"road": "a", "point": 1}}])
        c = road(3, "c", world_pts((500, 6000), (1500, 6000)))
        d = road(4, "d", [(1200, 1064.0, 1400), (1500, 1064.0, 1400), (1800, 1064.0, 1400)])
        ents = [a, b, c, d]
        write_entities(ldir, ents)
        full = rc.check_project(pdir, {"entities": ents})
        win = rw.check_window(pdir, {"entities": ents}, ["ent_000000000001"])
        self.assertIsNotNone(win)
        self.assertEqual((win["window"]["seeds"], win["window"]["lines"]), (1, 2))   # a and b (b names a); d is 900 m from a
        self.assertEqual(win["window"]["cells"], [0, 0, 2, 1])
        self.assertGreater(full["errors"], 0, "the crossing must make a road fail something, or this test proves nothing (here: b, where d crosses it)")
        self.assertEqual((win["errors"], win["ok"]), (0, True))                       # a is the seed: its own verdict is clean, b (a neighbour) is not reported
        self.assertEqual(self.issues_of(win, "a"), self.issues_of(full, "a"))
        self.assertEqual([i for i in win["issues"] if i["name"] == "c"], [])
        win_b = rw.check_window(pdir, {"entities": ents}, ["ent_000000000002"])
        self.assertEqual(self.issues_of(win_b, "b"), self.issues_of(full, "b"))
        self.assertTrue(self.issues_of(full, "b"))
        self.assertIn("heightmap", win["note"])

    def test_multi_cell_check_says_what_the_build_says(self):
        """RL-2: on a layer of several cells the check reads the baked ground with its extent (before, the baked heightmap had no extent sidecar
        and road_rules read 2 x 2 cells as one: road b on the plain 'failed FLAT' on 1,686 of 1,703 samples while the build passed it)."""
        import subprocess
        pdir, ldir = make_project(self.tmp, ridge=True)
        a = road(1, "a", world_pts((5, 500), (1500, 500), (2900, 500), (3100, 500), (3500, 500), (5000, 500)))
        b = road(2, "b", world_pts((1500, 500), (1500, 1400), (1500, 2200)), junctions=[{"at": "start", "to": {"road": "a", "point": 1}}])
        d = road(4, "d", [(1200, 1064.0, 1400), (1500, 1064.0, 1400), (1800, 1064.0, 1400)])
        for ents in ([a, b], [a, b, d]):
            write_entities(ldir, ents)
            r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "build", pdir, "--only", "buildings,heightmap", "--no-lint"],
                               capture_output=True, text=True, cwd=WS)
            text = r.stdout + r.stderr
            theirs = sorted({l.split("ERROR: ", 1)[1].strip() for l in text.splitlines() if "ERROR: " in l and "@issue" not in l})
            full = rc.check_project(pdir, {"entities": ents})
            ours = sorted(i["msg"] for i in full["issues"] if not i["also"] and i["severity"] == "error")
            self.assertEqual(ours, theirs, text[-2000:])
            self.assertEqual(len(ours), 2 if len(ents) == 3 else 0)

    def test_a_broken_junction_gives_the_same_answer(self):
        pdir, ldir = make_project(self.tmp, ridge=False)
        b = road(2, "b", world_pts((1500, 500), (1500, 1400), (1500, 2200)))
        e = road(5, "e", world_pts((1700, 900), (2400, 900), (2400, 1500)), junctions=[{"at": "start", "to": {"road": "b", "point": 1}}])      # b's point 1 is 200 m from e's start
        ents = [b, e]
        write_entities(ldir, ents)
        full = rc.check_project(pdir, {"entities": ents})
        win = rw.check_window(pdir, {"entities": ents}, ["ent_000000000005"])
        self.assertGreater(full["errors"], 0)
        self.assertEqual((win["errors"], win["ok"]), (full["errors"], False))
        self.assertEqual(self.issues_of(win, "e"), self.issues_of(full, "e"))
        self.assertEqual(win["issues"][0]["rule"], "NETWORK")

    def test_nothing_changed_and_too_big(self):
        pdir, ldir = make_project(self.tmp, ridge=False)
        a = road(1, "a", world_pts((200, 500), (1500, 500)))
        write_entities(ldir, [a])
        res = rw.check_window(pdir, {"entities": [a]}, ["not_a_road"])
        self.assertTrue(res["ok"] and res["issues"] == [] and "nothing to check" in res["note"])
        old = rw.MAX_CELLS
        rw.MAX_CELLS = 1
        try:
            far = road(2, "far", world_pts((6000, 6000), (6500, 6100)))
            res = rw.check_window(pdir, {"entities": [a, far]}, ["ent_000000000001", "ent_000000000002"])
        finally:
            rw.MAX_CELLS = old
        self.assertTrue(res["ok"] and "too much to check here" in res["note"] and res["issues"] == [])

    def test_an_island_with_an_edge_fade_falls_back(self):
        pdir, ldir = make_project(self.tmp, ridge=False, edge_fade=False)
        a = road(1, "a", world_pts((200, 500), (1500, 500)))
        self.assertIsNone(rw.check_window(pdir, {"entities": [a]}, ["ent_000000000001"]))

    def test_a_line_under_a_group_falls_back(self):
        pdir, ldir = make_project(self.tmp, ridge=False)
        a = road(1, "a", world_pts((200, 500), (1500, 500)), parent="ent_group")
        self.assertIsNone(rw.check_window(pdir, {"entities": [a]}, ["ent_000000000001"]))


def make_fixture(out):
    """For godot/editor/tests/run_rd_tests.gd: OUT/rw.jc3proj (2 x 2 cells on Europe's world, lower on, edge_fade 0) holding road b, road e whose junction to b is 200 m off,
    and road a on the plain; prints the project path."""
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    pdir, ldir = make_project(out, ridge=False)
    a = road(1, "a", world_pts((200, 500), (1500, 500), (2500, 500)))
    b = road(2, "b", world_pts((1500, 500), (1500, 1400), (1500, 2200)), junctions=[{"at": "start", "to": {"road": "a", "point": 1}}])
    e = road(5, "e", world_pts((1700, 900), (2400, 900), (2400, 1500)), junctions=[{"at": "start", "to": {"road": "b", "point": 1}}])
    write_entities(ldir, [a, b, e])
    print(pdir)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fixture":
        make_fixture(sys.argv[2])
    else:
        unittest.main()
