"""F10 tests: several island layers in one project (build.py build_layers, naming per layer, Build(layer=...)).

Run from workspace/:  python -m unittest tools.editor.test_f10 -v
Needs build/f10/two.jc3proj (python build/f10/make_two.py: hm_island + a copy of its island layer one cell east). The full
two-layer build + merge is build/f10/accept.py (minutes); these tests stay offline and fast.
"""
import copy
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build  # noqa: E402
import jc3proj as jp  # noqa: E402
import naming  # noqa: E402
from steps.context import Build  # noqa: E402

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
TWO = os.path.join(WS, "build", "f10", "two.jc3proj")


def lay(lid, origin, cells=None, name="L"):
    t = {"heightmap": "h.png"}
    if cells:
        t["cells"] = cells
    return {"id": lid, "kind": "island", "name": name, "origin": origin, "enabled": True, "terrain": t}


class TestLayers(unittest.TestCase):
    def test_cells_and_overlap(self):
        a = lay("a", [-12288, 4096])
        b = lay("b", [-8192, 4096])
        c = lay("c", [-12288, 0], cells=[1, 2])                      # 12_01_04 + 12_01_05: overlaps a
        self.assertEqual(build.layer_cells(a), ["12_01_05"])
        self.assertEqual(build.layer_cells(c), ["12_01_04", "12_01_05"])
        self.assertEqual(build.check_layers([a, b]), [])               # adjacent cells are fine
        err = build.check_layers([a, b, c])
        self.assertEqual(len(err), 1)
        self.assertIn("12_01_05", err[0])

    def test_naming_per_layer(self):
        class P:
            pass
        p = P()
        p.meta = {"name": "hm_island"}
        a, b = lay("lyr_a", [-12288, 4096], name="Test island"), lay("lyr_b", [-8192, 4096], name="isle b")
        p.layers = [a]
        n = naming.Names(p, a)
        self.assertTrue(n.legacy)
        self.assertEqual(n.folder, naming.LEGACY_FOLDER)                # one layer: today's names
        p.layers = [a, b]
        na, nb = naming.Names(p, a), naming.Names(p, b)
        self.assertEqual((na.legacy, na.folder, na.landmark_tag()), (True, naming.LEGACY_FOLDER, naming.LEGACY_TAG))
        self.assertFalse(nb.legacy)                                     # a further layer of a legacy project is namespaced
        self.assertEqual(nb.folder, "locations/world_locations/jc3mod_hm_island_isle_b/")
        self.assertEqual(nb.qualify("Region_Isle"), "hm_island_isle_b_Region_Isle")
        self.assertNotEqual(na.tag({"id": "ent_x"}, "road 0", legacy="x road 0"), nb.tag({"id": "ent_x"}, "road 0", legacy="x road 0"))

    def test_build_takes_one_layer(self):
        if not os.path.isdir(TWO):
            self.skipTest("run build/f10/make_two.py first")
        proj = jp.Project(TWO)
        self.assertEqual(jp.validate(proj), [])
        isl = [l for l in proj.layers if l["kind"] == "island"]
        self.assertEqual(len(isl), 2)
        with self.assertRaises(SystemExit):                              # the single-layer path refuses two
            Build(proj, os.path.join(WS, "build", "f10", "tmp_a"), None, None, False)
        ba = Build(proj, os.path.join(WS, "build", "f10", "tmp_a"), None, None, False, layer=isl[0])
        bb = Build(proj, os.path.join(WS, "build", "f10", "tmp_b"), None, None, False, layer=isl[1], extra_layers=False)
        self.assertTrue(all(f["layer"] is isl[0] for f in ba.flat))
        self.assertTrue(all(f["layer"] is isl[1] for f in bb.flat))
        self.assertEqual(len(ba.flat), len(bb.flat))
        self.assertEqual((ba.cell, bb.cell), ((1, 5), (2, 5)))
        self.assertNotEqual(ba.folder, bb.folder)
        for b in (ba, bb):
            b.pool.shutdown()


if __name__ == "__main__":
    unittest.main()
