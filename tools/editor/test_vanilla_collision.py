"""Issue #13: `collision: vanilla` needs no hand-typed location, and terrain_locked survives objects off its map. From workspace/:
python -m unittest tools.editor.test_vanilla_collision
"""
import math
import os
import sys
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import terrain_locked as tl  # noqa: E402
import vanilla_collision_index as vc  # noqa: E402

LOD = "models/a/wall.lod"
GOOD, OTHER = "locations/a/good", "locations/a/other"


class Resolve(unittest.TestCase):
    def run_with(self, ob, found):
        with mock.patch.object(vc, "locations", lambda lod: found):
            return vc.resolve(ob), ob

    def test_other_modes_untouched(self):
        ob = {"asset": LOD, "collision": "decomp"}
        self.assertEqual(self.run_with(dict(ob), [GOOD]), (None, ob))

    def test_blank_is_found(self):
        w, ob = self.run_with({"asset": LOD, "collision": "vanilla"}, [GOOD, OTHER])
        self.assertIsNone(w)
        self.assertEqual(ob["collision_from"], GOOD)

    def test_right_location_stays(self):
        w, ob = self.run_with({"asset": LOD, "collision": "vanilla", "collision_from": OTHER}, [GOOD, OTHER])
        self.assertIsNone(w)
        self.assertEqual(ob["collision_from"], OTHER)

    def test_wrong_location_replaced_with_warning(self):
        w, ob = self.run_with({"asset": LOD, "collision": "vanilla", "collision_from": "locations/a/nope"}, [GOOD])
        self.assertIn("locations/a/nope", w)
        self.assertEqual(ob["collision_from"], GOOD)

    def test_no_vanilla_piece_generates(self):
        w, ob = self.run_with({"asset": LOD, "collision": "vanilla", "collision_from": "locations/a/nope"}, [])
        self.assertIn("generated", w)
        self.assertEqual(ob["collision"], "decomp")
        self.assertNotIn("collision_from", ob)


class LockedWindow(unittest.TestCase):
    """The friend's crash: a road entirely west of the map gave a negative column stop, which numpy reads from the far end."""
    SHAPE = (2049, 2049)

    def test_off_every_side_is_empty(self):
        for box in ((-900, 0, -700, 100), (9000, 0, 9100, 100), (0, -900, 100, -700), (0, 9000, 100, 9100), (-900, -900, -700, -700)):
            rs, cs = tl._window(0.0, 0.0, 2.0, self.SHAPE, box)
            self.assertEqual(np.zeros(self.SHAPE)[rs, cs].size, 0, box)
            self.assertEqual(len(range(rs.start, rs.stop)) * len(range(cs.start, cs.stop)), 0, box)

    def test_inside_unchanged(self):
        rs, cs = tl._window(0.0, 0.0, 2.0, self.SHAPE, (10, 20, 30, 40))
        self.assertEqual((rs, cs), (slice(10, 21), slice(5, 16)))

    def test_draw_roads_off_map_changes_nothing(self):
        out = np.zeros(self.SHAPE, np.uint8)
        line = np.array([[-900.0, 5000.0], [-800.0, 5000.0], [-800.0, 5100.0]])
        site = mock.Mock(corridor_dist=lambda k, x, z: np.full(np.shape(x), math.inf))
        tl.draw_roads(out, site, [("road", line, 4.0)], 0.0, 0.0, 2.0)
        self.assertEqual(int(out.sum()), 0)


if __name__ == "__main__":
    unittest.main()
