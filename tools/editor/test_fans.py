"""Fan quads (sliver fix part 2): python -E -P tools/editor/test_fans.py

A quad with the vertices of smaller neighbours inside its edges (T-junctions of the adaptive mesh) is written as a centre fan: the
same surface, but its edge has the same two endpoints as the neighbours' edges (the Near hull derives an edge's tessellation factor
from its endpoints only, so a T-junction cracked: build/reports/ws-dll-followups.md section 8). tools/re/terrain_mesh_adaptive.py
fan_polygons / write_mesh. Needs build/clone_c (template patches) for the written-patch tests.
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_gen as tg  # noqa: E402
import terrain_mesh  # noqa: E402
import terrain_mesh_adaptive as tma  # noqa: E402
import terrain_unpack  # noqa: E402
import test_t6  # noqa: E402

HAVE_TEMPLATES = os.path.isdir(tg.TEMPLATE_DIR)
PX, PZ = test_t6.PX, test_t6.PZ


class Rugged(test_t6.Field):
    """test_t6.Field with a steeper ridge so the mesher splits unevenly (many T-junctions)."""

    def __call__(self, x, z):
        y = super().__call__(x, z)
        u, v = np.asarray(x, float) + 11008.0, np.asarray(z, float) - 6400.0
        return y + 40 * np.exp(-((u - 90) ** 2 + (v - 140) ** 2) / 1500.0) + 25 * np.exp(-((u - 380) ** 2 + (v - 400) ** 2) / 2500.0)


class WrittenTests(unittest.TestCase):
    def write(self, H, fans, directions="vertical"):
        old, oldf = dict(tg.MESH), tma.FANS
        d = tempfile.mkdtemp(prefix="fans_")
        try:
            tg.MESH.update(mode="adaptive", budget=2048, tol=4.0, directions=directions)
            tma.FANS = fans
            dst, st = tg.write_patch(d, 9, PX, PZ, H, 24)
            data = open(dst, "rb").read()
            return dst, st, data, d
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)
            tma.FANS = oldf

    def check(self, dst, H):
        import terrain_gen_check as tgc
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = tgc.check_patch(dst, H)
        return ok, buf.getvalue()

    def test_no_t_junction_is_byte_identical(self):
        H = test_t6.baked(test_t6.Field(True))
        _, st_a, a, da = self.write(H, True)
        _, st_b, b, db = self.write(H, False)
        try:
            self.assertEqual(st_a["fans"], 0)
            self.assertEqual(a, b)
        finally:
            shutil.rmtree(da, ignore_errors=True)
            shutil.rmtree(db, ignore_errors=True)

    def test_fan_patch_passes_the_checker_and_follows_the_ground(self):
        for directions in ("vertical", "slope"):
            H = test_t6.baked(Rugged())
            dst, st, data, d = self.write(H, True, directions)
            try:
                self.assertGreater(st["fans"], 3, directions)
                self.assertGreater(st["tris"], 2 * st["quads"], directions)
                ok, text = self.check(dst, H)
                self.assertTrue(ok, text)
                # the engine's own reading: every texel's point from its triangle's vertices and uv, against the ground (the fan's T and
                # centre vertices carry the tile's edge / centre texels)
                with tempfile.TemporaryDirectory() as t:
                    with contextlib.redirect_stdout(io.StringIO()):
                        terrain_unpack.main(dst, t)
                    idx, verts, disp, w, h = terrain_mesh.load(t, 9)
                self.assertGreater(len(idx) // 3, 2 * st["quads"])
                P = np.array(list(terrain_mesh.displaced(idx, verts, disp, w, h, terrain_mesh.disp_range(9))))
                x0, z0 = tg.worldlayout.patch_origin(PX, PZ, 512)
                err = np.abs(P[:, 1] - H(P[:, 0] + x0, P[:, 2] + z0))
                self.assertLess(float(np.percentile(err, 99)), 0.5 if directions == "vertical" else 1.0, directions)
            finally:
                shutil.rmtree(d, ignore_errors=True)

    def test_same_surface_as_the_two_triangle_patch(self):
        H = test_t6.baked(Rugged())
        a, sta, _, da = self.write(H, True)
        b, stb, _, db = self.write(H, False)
        try:
            self.assertEqual(sta["quads"], stb["quads"])
            self.assertGreater(sta["tris"], stb["tris"])
            self.assertEqual(stb["tris"], 2 * stb["quads"])
            pa = []
            for dst in (a, b):
                with tempfile.TemporaryDirectory() as t:
                    with contextlib.redirect_stdout(io.StringIO()):
                        terrain_unpack.main(dst, t)
                    idx, verts, disp, w, h = terrain_mesh.load(t, 9)
                P = np.array(list(terrain_mesh.displaced(idx, verts, disp, w, h, terrain_mesh.disp_range(9))))
                pa.append(P)
            ha = lambda P: {(round(p[0], 1), round(p[2], 1)): p[1] for p in P}
            A, B = ha(pa[0]), ha(pa[1])
            common = set(A) & set(B)
            self.assertGreater(len(common), 1000)
            self.assertLess(max(abs(A[c] - B[c]) for c in common), 0.3)
        finally:
            shutil.rmtree(da, ignore_errors=True)
            shutil.rmtree(db, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
