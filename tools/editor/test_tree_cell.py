"""Tree clearance check with the rounding cell: python -E -P tools/editor/test_tree_cell.py

The generator tests a tree's exact point (terrain_gen.tree_room) and bakes X / Z as the floor of a 16-bit fraction of the tile; the checker
(terrain_gen_check.check_trees) sees the baked point, which can be one rounding step (q = size / 65536) off the tested one. A tree that fails at its baked
point is a real failure only when all four corners of its rounding cell [baked, baked + q) fail (terrain_gen_check.room_in_cell). Europe rebuild
2026-11-02: three LOD 10 patches had one marginal tree each (water mask 0.011 against 0.01) at 6 m from a lake box.
"""
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import terrain_gen as tg  # noqa: E402
import terrain_gen_check as tgc  # noqa: E402

SIZE = 512.0
Q = SIZE / 65536.0                       # 0.0078125 m: a power of two, so the numbers below are exact in float64
R = tg.TREE_CLEAR_MARGIN                 # 6.0


class Lake:
    """A water 'mask' that is 1 west of EDGE and 0 east of it (a hard box edge); the tree room test samples it on a ring of radius R."""

    def __init__(self, edge):
        self.edge = edge

    def mask(self, x, z, h):
        return (np.asarray(x) < self.edge).astype(float)


class Ground:
    def __init__(self, edge, axis="x"):
        self.waters = Lake(edge)
        self.axis = axis

    def __call__(self, x, z):
        return np.zeros(np.broadcast(x, z).shape)


class RoomInCell(unittest.TestCase):
    def setUp(self):
        self.box = (0.0, 0.0, SIZE, SIZE)
        self.edge = 100.0 + 0.5 * Q              # a tree passes when its ring sample at x - R is not west of this edge: x >= 106.0 + 0.5 Q
        self.H = Ground(self.edge)

    def room(self, x):
        return tg.tree_room(self.H, np.array([x]), np.array([200.0]), self.box)[0]

    def cell(self, x):
        return tgc.room_in_cell(self.H, np.array([x]), np.array([200.0]), self.box, Q)[0]

    def test_exact_point_passes_baked_point_fails(self):
        exact = 106.0 + 0.75 * Q                 # the generator's point: clear of the edge by 0.25 Q at the west ring sample
        baked = np.floor(exact / Q) * Q          # = 106.0: what the file holds
        self.assertTrue(self.room(exact))
        self.assertFalse(self.room(baked))       # the plain check would flag it
        self.assertTrue(self.cell(baked))        # the corner baked + Q is clear: some position that rounds to it passed

    def test_one_cell_over_passes_two_fail(self):
        base = 106.0
        self.assertFalse(self.room(base))
        self.assertTrue(self.cell(base))                          # one cell short: the far corner (baked + Q) clears the edge
        self.assertFalse(self.cell(base - 1.0 * Q))               # baked + Q is still west of the edge by half a cell
        self.assertFalse(self.cell(base - 2.0 * Q))

    def test_tree_clearly_inside_fails(self):
        for x in (103.0, 100.0, 50.0):
            self.assertFalse(self.cell(x), x)

    def test_tree_clear_passes_without_the_cell(self):
        self.assertTrue(self.room(130.0))

    def test_z_axis_corner(self):
        """a hard edge along z: the rounding cell has to be tried on z as well"""
        class LakeZ(Lake):
            def mask(self, x, z, h):
                return (np.asarray(z) < self.edge).astype(float)
        H = Ground(0.0)
        H.waters = LakeZ(self.edge)
        x, z = np.array([200.0]), np.array([106.0])
        self.assertFalse(tg.tree_room(H, x, z, self.box)[0])
        self.assertTrue(tgc.room_in_cell(H, x, z, self.box, Q)[0])
        self.assertFalse(tgc.room_in_cell(H, x, z - 2 * Q, self.box, Q)[0])

    def test_vectorised(self):
        x = np.array([106.0, 130.0, 100.0, 106.0 - 2 * Q])
        z = np.full(4, 200.0)
        out = tgc.room_in_cell(self.H, x, z, self.box, Q)
        self.assertEqual(out.tolist(), [True, True, False, False])


if __name__ == "__main__":
    unittest.main()
