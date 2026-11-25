"""G2 tests: provinces of a region (region_place geometry checks, spec shapes, the test project's built output).

python -m unittest tools.editor.test_g2    (from workspace/; the build test needs build/g2/out from `build.py build build/g2/g2.jc3proj`)
"""
import copy
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
import region_place as rp  # noqa: E402


def rect(x0, z0, x1, z1, step=200.0):
    out = []
    for (ax, az), (bx, bz) in (((x0, z0), (x1, z0)), ((x1, z0), (x1, z1)), ((x1, z1), (x0, z1)), ((x0, z1), (x0, z0))):
        n = max(1, int(-(-max(abs(bx - ax), abs(bz - az)) // step)))
        out += [[ax + (bx - ax) * i / n, az + (bz - az) * i / n] for i in range(n)]
    return out


def region(provs, rps=()):
    return {"region": {"name": "R"}, "border": rect(0, 0, 1000, 1000),
            "provinces": [{"name": n, "border": b} for n, b in provs],
            "restart_points": [{"pos": [x, 1100, z]} for x, z in rps]}


def checked(g):
    g = copy.deepcopy(g)
    rp.prepare(g)
    return rp.check_region(g)


class Provinces(unittest.TestCase):
    def test_split_ok(self):
        err, warn = checked(region([("A", rect(0, 0, 500, 1000)), ("B", rect(500, 0, 1000, 1000))], [(250, 500), (750, 500)]))
        self.assertEqual(err, [])
        self.assertEqual(warn, [])

    def test_overlap(self):
        err, _ = checked(region([("A", rect(0, 0, 600, 1000)), ("B", rect(500, 0, 1000, 1000))]))
        self.assertTrue(any("overlap" in e for e in err), err)

    def test_identical_is_overlap(self):
        err, _ = checked(region([("A", rect(0, 0, 500, 500)), ("B", rect(0, 0, 500, 500))]))
        self.assertTrue(any("overlap" in e for e in err), err)

    def test_outside_region(self):
        err, _ = checked(region([("A", rect(0, 0, 500, 1000)), ("B", rect(500, 0, 1200, 1000))]))
        self.assertTrue(any("leaves region" in e for e in err), err)

    def test_gap_and_no_restart_point_are_warnings(self):
        err, warn = checked(region([("A", rect(0, 0, 400, 1000))], [(100, 100)]))
        self.assertEqual(err, [])
        self.assertTrue(any("in no province" in w for w in warn), warn)
        err, warn = checked(region([("A", rect(0, 0, 500, 1000)), ("B", rect(500, 0, 1000, 1000))], [(100, 100)]))
        self.assertEqual(err, [])
        self.assertEqual([w for w in warn if "no restart point" in w], ["province B has no restart point: a save made in it "
                                                                         "loads at the nearest restart point overall"])

    def test_legacy_single_province_shares_the_region_border(self):
        g = {"region": {"name": "R"}, "province": {"name": "P"}, "border": rect(0, 0, 1000, 1000)}
        rp.prepare(g)
        (p,) = rp.provinces_of(g)
        self.assertIs(p["_fields"], g["_fields"])
        self.assertEqual(rp.check_region(g), ([], []))

    def test_edge_spacing(self):
        g = region([("A", [[0, 0], [1000, 0], [1000, 1000], [0, 1000]])])
        with self.assertRaises(AssertionError):
            rp.prepare(g)


class RestartPoints(unittest.TestCase):
    """Restart point checks (load-game spawn: LocateSABposition + SetupFrontendScene, docs/revolution.md §6)."""

    @staticmethod
    def height(x, z):
        """Sea (1014) west of x 300, land (1100) east of it, a 60 deg cliff band at x 600-650."""
        if 600 <= x <= 650:
            return 1100 + (x - 600) * 1.73
        return 1014.0 if x < 300 else 1100.0

    def test_underwater_and_edge_are_errors(self):
        g = region([("A", rect(0, 0, 500, 1000)), ("B", rect(500, 0, 1000, 1000))])
        g["restart_points"] = [{"name": "wet", "pos": [250, 1018.5, 500]}, {"name": "edge", "pos": [510, 1100, 500]},
                               {"name": "ok", "pos": [750, 1100, 500]}]
        rp.prepare(g)
        err, warn = rp.check_restart_points(g)
        self.assertEqual(len(err), 2, err)
        self.assertIn("wet at y 1018.5 is under water", err[0])
        self.assertIn("edge is 10 m from the border of province B", err[1])
        self.assertEqual(warn, [])

    def test_type_and_completed_are_warnings_and_do_not_count(self):
        g = region([("A", rect(0, 0, 1000, 1000))])
        g["restart_points"] = [{"name": "m", "pos": [500, 1100, 500], "type": 0},
                               {"name": "c", "pos": [500, 1100, 500], "game_completed": 1}]
        rp.prepare(g)
        self.assertEqual(len(rp.check_restart_points(g)[1]), 2)
        self.assertTrue(any("no restart point" in w for w in rp.check_region(g)[1]))

    def test_snap_moves_off_water_inside_the_province(self):
        loop = [tuple(p) for p in rect(0, 0, 1000, 1000)]
        self.assertTrue(rp.ground_problems(self.height, loop, 250, 500))
        x, z = rp.snap_restart_point(self.height, loop, 250, 500)
        self.assertEqual((x, z), (306.0, 500))            # first dry 8 m grid spot whose 4 m slope probes are dry too
        self.assertEqual(rp.ground_problems(self.height, loop, x, z), [])
        self.assertIsNone(rp.snap_restart_point(self.height, [tuple(p) for p in rect(0, 0, 250, 1000)], 100, 500))

    def test_snap_leaves_a_good_spot_and_avoids_cliffs(self):
        loop = [tuple(p) for p in rect(0, 0, 1000, 1000)]
        self.assertEqual(rp.snap_restart_point(self.height, loop, 800, 500), (800, 500))
        self.assertIn("slope", rp.ground_problems(self.height, loop, 620, 500)[0])

    def test_objects_stand_and_vanilla(self):
        try:
            st = rp.store()
            st.read("global/frontend_global.blo")
        except Exception as e:                            # needs the asset database
            self.skipTest("no asset store: %s" % e)
        loops = [[tuple(p) for p in rect(-12000, 4200, -8300, 8000)]]
        rps = [{"name": "a", "pos": [-10120, 1032.5, 4536], "yaw": 90}, {"name": "b", "pos": [-10000, 1040, 5000], "start": "vanilla"}]
        nodes = rp.restart_points(st, rps, loops, "t")
        self.assertEqual([n.get(rp.CLASS) for n in nodes], [b"CRestartPoint", b"CRestartPoint", b"CInteractionContext"])
        self.assertEqual(nodes[0].get(rp.INTERACTION), b"\0" * 8)           # stand: no interaction after loading
        self.assertEqual(nodes[1].get(rp.INTERACTION), nodes[2].get(rp.OID))
        import math
        import struct
        p = struct.unpack("<16f", nodes[2].get(rp.WORLD))[12:15]
        self.assertLess(math.dist(p, (-10000, 1040, 5000)), 6)              # vanilla offset: ~4 m
        import rtpc
        blo = rtpc.build(rtpc.Node(1, [], nodes))
        self.assertEqual(rp.check_location(blo)[0], [])
        nodes[0].set(rp.INTERACTION, bytes.fromhex("9E0B48D28F200000"))     # the template's (near Cauda)
        bad = rp.check_location(rtpc.build(rtpc.Node(1, [], nodes)))[0]
        self.assertTrue(bad and "is not ours" in bad[0], bad)


class BuiltProject(unittest.TestCase):
    """build/g2/out: the region with three provinces and a legacy region with one."""

    def test_records_and_objects(self):
        out = os.path.join(WS, "build", "g2", "out", "out")
        if not os.path.exists(os.path.join(out, "global", "revolution.revolutionc")):
            self.skipTest("build/g2 not built")
        import avadf
        from avadf import decode_instance
        a = avadf.load(os.path.join(out, "global", "revolution.revolutionc"))
        v = decode_instance(a, a.instances[0], a.type_library())
        provs = [str(r["Name"]) for r in v["Provinces"]]
        for n in ("g2_Province_IsleNorth", "g2_Province_IsleMid", "g2_Province_IsleSouth", "g2_Province_IsleWest"):
            self.assertIn(n, provs)
        self.assertEqual(str(v["Regions"][-2]["Name"]), "g2_Region_Isle")


if __name__ == "__main__":
    unittest.main()
