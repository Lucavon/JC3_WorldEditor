"""RD-11 / S3D-E: a patch the writer refused under a road tunnel is a problem at that road.
    python -E -P tools/editor/test_tunnel_issues.py
steps/sculpt3d.tunnel_issues: FAILED lines of a terrain_gen run for patches a bore (op-log record with `road`) runs through -> `@issue` errors "tunnel refused here: ..."
(entity = the road, pos in the bore); the quad-budget refusals and patches without a bore are left to keep_refused / the plain failure."""
import contextlib
import io
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools", "re"))
from steps import sculpt3d  # noqa: E402
import worldlayout  # noqa: E402


def bore(road, x0, z0, x1, z1):
    n = 8
    dabs = [[x0 + (x1 - x0) * i / n, 1100.0, z0 + (z1 - z0) * i / n, 1, 0, 0] for i in range(n + 1)]
    return {"v": 1, "tool": "tunnel", "shape": "capsule", "r": 7.6, "road": road, "dabs": dabs,
            "bbox": [min(x0, x1) - 8, min(z0, z1) - 8, max(x0, x1) + 8, max(z0, z1) + 8]}


def run(text, recs):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        names = sculpt3d.tunnel_issues(text, recs)
    rows = [json.loads(l[7:]) for l in buf.getvalue().splitlines() if l.startswith("@issue ")]
    return names, rows


class TunnelIssues(unittest.TestCase):
    def setUp(self):
        self.x0, self.z0 = worldlayout.patch_origin(31, 91, 512)
        self.recs = [bore("eu_road_a", self.x0 + 100, self.z0 + 200, self.x0 + 300, self.z0 + 200),
                     bore("eu_road_b", self.x0 + 5000, self.z0 + 5000, self.x0 + 5200, self.z0 + 5000)]

    def test_refused_patch_names_the_road(self):
        text = "FAILED patch_09_31_91.streampatch: patch 9_31_91: texels 4.40 m off their surface\n1 patch(es) failed:\n"
        names, rows = run(text, self.recs)
        self.assertEqual(names, ["eu_road_a"])
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["severity"], r["step"], r["entity"]), ("error", "terrain", "eu_road_a"))
        self.assertTrue(r["msg"].startswith(sculpt3d.TUNNEL_MARK + ": texels 4.40 m off their surface"), r["msg"])
        self.assertIn("Tunnels to off", r["msg"])
        self.assertTrue(self.x0 <= r["pos"][0] < self.x0 + 512 and self.z0 <= r["pos"][1] < self.z0 + 512, r["pos"])

    def test_the_gen_log_repeats_the_patch_prefix(self):
        text = "FAILED patch_09_31_91.streampatch: patch 9_31_91: patch 9_31_91: the sculpted mesh has 2 open edges\n"
        names, rows = run(text, self.recs)
        self.assertEqual(names, ["eu_road_a"])
        self.assertTrue(rows[0]["msg"].startswith(sculpt3d.TUNNEL_MARK + ": the sculpted mesh has 2 open edges"), rows[0]["msg"])

    def test_no_bore_in_the_patch_no_row(self):
        names, rows = run("FAILED patch_09_10_10.streampatch: patch 9_10_10: texel spacing 1.12 m < 1.33 m\n", self.recs)
        self.assertEqual((names, rows), ([], []))

    def test_quad_budget_refusal_is_left_alone(self):
        text = ("FAILED patch_09_31_91.streampatch: 9100 quads after coarsening to 2 m exceed the 8192 a patch holds: the sculpt here is too detailed for one patch "
                "(smooth or optimize it, or spread it over the patch border)\n")
        self.assertEqual(run(text, self.recs), ([], []))

    def test_own_strokes_are_not_a_road(self):
        own = [{"v": 1, "tool": "tunnel", "r": 5.0, "dabs": [[self.x0 + 100, 1100.0, self.z0 + 100, 1, 0, 0]], "bbox": [self.x0 + 90, self.z0 + 90, self.x0 + 110, self.z0 + 110]}]
        self.assertEqual(run("FAILED patch_09_31_91.streampatch: patch 9_31_91: texels 4.40 m off their surface\n", own), ([], []))

    def test_two_roads_two_rows(self):
        recs = self.recs + [bore("eu_road_c", self.x0 + 50, self.z0 + 400, self.x0 + 250, self.z0 + 400)]
        names, rows = run("FAILED patch_09_31_91.streampatch: patch 9_31_91: texels 2.0 m off their surface\n", recs)
        self.assertEqual(names, ["eu_road_a", "eu_road_c"])
        self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
