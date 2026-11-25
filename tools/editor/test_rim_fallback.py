"""Sliver fix, part 1 (W0a, build/reports/w0a-build.md "The blue slivers"): the fallback rungs keep the slope directions on the rim
(python -m unittest tools.editor.test_rim_fallback).

A LOD 9 patch the slope-direction mesher refuses used to be written with vertical directions only, so its border texels lay on other
lines than those of its slope-mode neighbours (0.5-2.9 m gaps on 36 Europe borders). Now the ladder tries "rim" first (vertical inside,
the slope directions on the rim vertices): the rim vertices of a "rim" patch and of a "slope" patch across the border are identical, the
interior is vertical, and a rung that a guard refuses falls through to the old rungs. Needs build/clone_c (template patches) for the
written-patch test.
"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_gen as tg  # noqa: E402
import terrain_mesh_adaptive as tma  # noqa: E402
import test_t6  # noqa: E402

HAVE_TEMPLATES = os.path.isdir(tg.TEMPLATE_DIR)
PX, PZ = 10, 44                                   # LOD 9 patch (vanilla layout); patch (10, 45) lies south of it (z + 512)
Z_BORDER = 6144.0 + 512.0                         # world z of their shared border


class Wall:
    """A 60 m east-west wall (79 degrees) exactly on the border z = Z_BORDER between patches (10, 44) and (10, 45)."""
    seed = 1

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        return tg.SEA - 30 + 60 / (1 + np.exp(-np.clip((z - Z_BORDER) / 3.0, -60, 60))) + 0 * x + 2 * np.sin(x / 11.0)


def border(cm, zraw):
    """{(x raw, y raw, direction)} of the vertices on the patch side z = zraw (raw units)."""
    return {(xr, yr, d) for xr, yr, zr, d in cm.verts if zr == zraw}


class WrittenPatchTests(unittest.TestCase):
    def test_rim_patch_on_target_and_checked(self):
        """A patch written with "rim" directions: every texel on the ground (writer) and the checker's rules hold."""
        d = tempfile.mkdtemp(prefix="rim_")
        old = dict(tg.MESH)
        try:
            tg.MESH.update(mode="adaptive", budget=2048, tol=4.0, directions="rim")
            H = test_t6.baked(Wall())
            dst, st = tg.write_patch(d, 9, PX, PZ, H, 24)
            self.assertLessEqual(st["miss"], tma.TEXEL_MISS)
            self.assertGreater(st["miss"], 0)                                        # the rim directions were used
            ok, text = test_t6.check_quiet(dst, H)
            self.assertTrue(ok, text)
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
