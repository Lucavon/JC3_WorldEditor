"""Offline tests for gz-scale-build (entity `scale` on props and statics: a scaled model copy + scaled collision). From workspace/:
python -m unittest tools.editor.test_sb

Units need nothing; the writer runs read vanilla data through build/assets.db (no game, no dropzone).
"""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import jc3proj  # noqa: E402
import objects_place as op  # noqa: E402
import statics_place as sp  # noqa: E402
import sync_plan  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402

CHAIR = "models/jc_environments/structures/modern/cafe_furniture_c/cafe_furniture_c_chair_b.lod"
BENCH = "models/jc_environments/structures/rural/elements/parkprops/rural_parkprops_bench_01.lod"
FOLDER = "locations/world_locations/sb_test/"
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"


def rbm_bbox(d):
    n = struct.unpack_from("<I", d, 0)[0]
    return np.array(struct.unpack_from("<6f", d, 16 + n))


def bundle(out, name, ext):
    data = open(os.path.join(out, FOLDER + name + ext), "rb").read()
    return data, {n: (o, s) for n, o, s in sarc_entries(data)}


def entry(data, ents, name):
    o, s = ents[name]
    assert o, "%s is a reference to a top-level file (offset 0)" % name
    return data[o:o + s]


def col_box(store_read, data):
    """(lo, hi) of the vertices of a _col.pfxc's convex pieces."""
    import hkpackfile
    import pfxc
    head, pk = pfxc.split(data)
    pf = hkpackfile.Packfile(pk)
    sh, _ = pfxc.body_shape(pf)
    pts = np.vstack(op.block_pieces(pfxc.shape_block(pk, sh)))
    return pts.min(0), pts.max(0)


class Units(unittest.TestCase):
    def test_scale_vec(self):
        self.assertIsNone(op.scale_vec({}))
        self.assertIsNone(op.scale_vec({"scale": 1}))
        self.assertIsNone(op.scale_vec({"scale": [1.0, 1.0, 1.0004]}))
        self.assertEqual(op.scale_vec({"scale": 2}), [2.0, 2.0, 2.0])
        self.assertEqual(op.scale_vec({"scale": [1, 2, 3.0004]}), [1.0, 2.0, 3.0])
        self.assertEqual(op.scale_vec({"scale": 1000}), [1000.0, 1000.0, 1000.0])     # UF-1: past the usual range: the editor warns
        for bad in (0, -1, [1, 2], "x", [1, 2, 0]):
            with self.assertRaises(SystemExit, msg=repr(bad)):
                op.scale_vec({"scale": bad})

    def test_scaled_path(self):
        a = op.scaled_path(CHAIR, [2.0, 2.0, 2.0])
        self.assertEqual(a, op.scaled_path(CHAIR, [2.0, 2.0, 2.0]))
        self.assertTrue(a.startswith(op.SCALED_DIR) and a.endswith("_x2"), a)
        self.assertNotEqual(a, op.scaled_path(CHAIR, [2.0, 2.0, 2.5]))
        self.assertNotEqual(a, op.scaled_path(BENCH, [2.0, 2.0, 2.0]))
        self.assertNotEqual(a, op.scaled_path(CHAIR, [2.0, 2.0, 2.0], factor=2))
        self.assertTrue(op.scaled_path(CHAIR, [1.5, 1.5, 1.5]).endswith("_x1p5"))
        self.assertTrue(op.scaled_path(CHAIR, [1.0, 2.0, 0.5]).endswith("_x1x2x0p5"))

    def test_schema_fields(self):
        k = jc3proj.load_schema()["kinds"]
        for kind in ("prop", "static"):
            d = {p["name"]: p for p in k[kind]["props"]}["scale"]
            self.assertEqual((d["type"], d["default"], d["optional"]), ("vec3", [1, 1, 1], True))
            self.assertGreater(len(d["tooltip"]), 60)

    def test_validation(self):
        f = jc3proj.scale_errors
        self.assertEqual(f("prop", {"scale": 2}), [])
        self.assertEqual(f("static", {"scale": [1, 2.5, 1]}), [])
        self.assertTrue(f("light", {"scale": 2}))
        self.assertTrue(f("prop", {"scale": 0}))
        self.assertTrue(f("prop", {"scale": -2}))
        self.assertTrue(f("prop", {"scale": [1, 2]}))
        self.assertTrue(f("prop", {"scale": [2]}))
        self.assertTrue(f("prop", {"scale": "big"}))
        self.assertTrue(f("prop", {"scale": True}))
        self.assertTrue(f("prop", {"scale": 500}))

    def test_scale_rbm_equal_axes_are_the_number(self):
        import rbm
        from asset_test import scale_rbm
        from asset_closure import Store
        import location_clone as lc
        st = Store(lc.DB)
        ld = st.read(CHAIR)[2].decode("latin-1").split()
        r = st.read(next(x for x in ld if x.endswith(".rbm")))[2]
        self.assertEqual(scale_rbm(rbm, r, 2.0), scale_rbm(rbm, r, [2.0, 2.0, 2.0]))
        a = scale_rbm(rbm, r, [1.0, 2.0, 3.0])
        np.testing.assert_allclose(rbm_bbox(a), rbm_bbox(r) * np.array([1, 2, 3, 1, 2, 3]), rtol=1e-6)
        _, b0, _ = rbm.blocks(r)
        _, b1, _ = rbm.blocks(a)
        for (_, f0, _), (_, f1, _) in zip(b0, b1):         # decoded positions are the old ones per axis
            p0 = np.frombuffer(f0["positions"], "<i2").reshape(-1, f0["pos_stride"] // 2)[:, :3] / 32767.0 * f0["scale"]
            p1 = np.frombuffer(f1["positions"], "<i2").reshape(-1, f1["pos_stride"] // 2)[:, :3] / 32767.0 * f1["scale"]
            np.testing.assert_allclose(p1, p0 * np.array([1, 2, 3]), atol=f1["scale"] / 32767.0)


class Writers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sb_")
        from asset_closure import Store
        import location_clone as lc
        cls.st = Store(lc.DB)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def build_props(self, name, objs):
        p = os.path.join(self.tmp, name + ".json")
        json.dump({"name": name, "folder": FOLDER, "index": INDEX, "objects": objs}, open(p, "w"))
        out = os.path.join(self.tmp, name, "stage")
        os.makedirs(out, exist_ok=True)
        op.build(p, out)
        return out

    def build_statics(self, name, objs):
        p = os.path.join(self.tmp, name + ".json")
        json.dump({"name": name, "folder": FOLDER, "index": INDEX, "objects": objs}, open(p, "w"))
        out = os.path.join(self.tmp, name, "stage")
        os.makedirs(out, exist_ok=True)
        sp.build(p, out)
        return out

    def vanilla_box(self, lod):
        lo, hi = op.model_box(self.st, lod)
        return np.array(lo), np.array(hi)

    def test_prop_scale_2(self):
        objs = [{"asset": CHAIR, "pos": [-12000.0, 100.0, 5000.0], "scale": 2.0},
                {"asset": CHAIR, "pos": [-11990.0, 100.0, 5000.0], "scale": 2},
                {"asset": CHAIR, "pos": [-11980.0, 100.0, 5000.0]}]
        out = self.build_props("t_p2", objs)
        data, ents = bundle(out, "t_p2", ".nl")
        path = op.scaled_path(CHAIR, [2.0] * 3)
        names = list(ents)
        # one scaled copy shared by the two chairs, the unscaled chair keeps the vanilla model
        self.assertEqual(sum(n == path + ".lod" for n in names), 1)
        self.assertIn(CHAIR, names)
        self.assertTrue(any(n.startswith(path + "_c") and n.endswith("_col.pfxc") for n in names), names)
        # mesh bounds 2x
        lo, hi = self.vanilla_box(CHAIR)
        ld = entry(data, ents, path + ".lod").decode("latin-1").split()
        boxes = [rbm_bbox(entry(data, ents, r)) for r in ld if r.endswith(".rbm")]
        self.assertTrue(boxes)
        for b0, r in zip(boxes, [r for r in ld if r.endswith(".rbm")]):
            np.testing.assert_allclose(b0, rbm_bbox(self.st.read(self.vanilla_rbm_of(r, ld))[2]) * 2, rtol=1e-6)
        # collision pieces 2x
        col = next(n for n in names if n.startswith(path + "_c") and n.endswith("_col.pfxc"))
        clo, chi = col_box(self.st.read, entry(data, ents, col))
        vcol = self.st.read(CHAIR[:-4] + "_col.pfxc")[2]
        vlo, vhi = col_box(self.st.read, vcol)
        np.testing.assert_allclose(clo, vlo * 2, atol=0.03)
        np.testing.assert_allclose(chi, vhi * 2, atol=0.03)
        # navmesh cutouts: the scaled chairs' footprint is 2x the plain one
        cut = json.load(open(os.path.join(self.tmp, "t_p2", "t_p2_cutouts.json")))["cutouts"]
        self.assertEqual(len(cut), 3)
        self.assertAlmostEqual(cut[0]["length"], cut[2]["length"] * 2, places=2)
        self.assertAlmostEqual(cut[0]["width"], cut[2]["width"] * 2, places=2)
        self.assertEqual(cut[0]["asset"], path + ".lod")

    def vanilla_rbm_of(self, scaled_rbm, scaled_ld):
        """The vanilla .rbm that scaled mesh k (the lod lists the generated ones in the vanilla order) was made from."""
        van = [x for x in self.st.read(CHAIR)[2].decode("latin-1").split() if x.endswith(".rbm")]
        mine = [x for x in scaled_ld if x.endswith(".rbm")]
        return van[mine.index(scaled_rbm)]

    def test_prop_per_axis_decomp(self):
        objs = [{"asset": CHAIR, "pos": [-12000.0, 100.0, 5000.0], "scale": [1.0, 2.0, 3.0], "collision": "decomp"}]
        out = self.build_props("t_pa", objs)
        data, ents = bundle(out, "t_pa", ".nl")
        path = op.scaled_path(CHAIR, [1.0, 2.0, 3.0])
        lo, hi = self.vanilla_box(CHAIR)
        ld = entry(data, ents, path + ".lod").decode("latin-1").split()
        k = np.array([1, 2, 3, 1, 2, 3])
        for r in [x for x in ld if x.endswith(".rbm")]:
            np.testing.assert_allclose(rbm_bbox(entry(data, ents, r)), rbm_bbox(self.st.read(self.vanilla_rbm_of(r, ld))[2]) * k, rtol=1e-5)
        col = next(n for n in ents if n.endswith("_col.pfxc") and n.startswith(path))
        clo, chi = col_box(self.st.read, entry(data, ents, col))
        np.testing.assert_allclose(clo, lo * k[:3], atol=0.1)
        np.testing.assert_allclose(chi, hi * k[:3], atol=0.1)

    def test_prop_scale_one_is_the_unscaled_build(self):
        a = self.build_props("t_u0", [{"asset": CHAIR, "pos": [-12000.0, 100.0, 5000.0]}])
        b = self.build_props("t_u1", [{"asset": CHAIR, "pos": [-12000.0, 100.0, 5000.0], "scale": 1.0}])
        da, _ = bundle(a, "t_u0", ".nl")
        db, _ = bundle(b, "t_u1", ".nl")
        # same files, same entry names; the .blo differs only by the location name hash, so compare the model entries
        ea, eb = bundle(a, "t_u0", ".nl")[1], bundle(b, "t_u1", ".nl")[1]
        self.assertEqual([n for n in ea if not n.endswith(".blo")], [n for n in eb if not n.endswith(".blo")])
        for n in ea:
            if not n.endswith(".blo") and ea[n][0]:
                self.assertEqual(entry(da, ea, n), entry(db, eb, n), n)

    def test_static_scale(self):
        objs = [{"asset": BENCH, "pos": [-12000.0, 100.0, 5010.0], "scale": 1.5},
                {"asset": BENCH, "pos": [-11990.0, 100.0, 5010.0]}]
        out = self.build_statics("t_s15", objs)
        path = op.scaled_path(BENCH, [1.5] * 3)
        fdata, fents = bundle(out, "t_s15", ".fl")
        names = list(fents)
        self.assertIn(path + ".lod", names)
        self.assertIn(BENCH, names)
        lo, hi = self.vanilla_box(BENCH)
        ld = entry(fdata, fents, path + ".lod").decode("latin-1").split()
        van = [x for x in self.st.read(BENCH)[2].decode("latin-1").split() if x.endswith(".rbm")]
        mine = [x for x in ld if x.endswith(".rbm")]
        for r, v in zip(mine, van):
            np.testing.assert_allclose(rbm_bbox(entry(fdata, fents, r)), rbm_bbox(self.st.read(v)[2]) * 1.5, rtol=1e-6)
        # MDIC box of the scaled instance is 1.5x the plain one's (both at the same ground height difference: compare sizes)
        import location_clone as lc
        m = lc.mdic_parse(entry(fdata, fents, FOLDER + "t_s15.fl.mdic"))
        sz = m["box"][:, 3:] - m["box"][:, :3]
        np.testing.assert_allclose(sz[0], sz[1] * 1.5, rtol=1e-3)
        # collision: .pfs holds both shapes; the scaled one is 1.5x (extent of all points of the two instances)
        rep = json.load(open(os.path.join(self.tmp, "t_s15", "t_s15_report.json")))
        self.assertEqual(rep["objects"][0]["scale"], [1.5, 1.5, 1.5])
        self.assertNotIn("scale", rep["objects"][1])
        self.assertGreater(rep["objects"][0]["verts"][0] if "verts" in rep["objects"][0] else 1, 0)
        import pfs
        pm = pfs.parse(entry(fdata, fents, FOLDER + "t_s15.pfs"))
        ext = []
        for k in range(2):
            pts = pfs.block_points(pm.blocks[pm.inst[k][1]])[0]
            ext.append(pts.max(0) - pts.min(0))
        np.testing.assert_allclose(ext[0], ext[1] * 1.5, atol=0.08)


class Sync(unittest.TestCase):
    """A changed scale is a new model path, not a changed file: the live sync reloads the location, no restart."""

    def test_scale_change_needs_no_restart(self):
        tmp = tempfile.mkdtemp(prefix="sb_sync_")
        try:
            def side(name, scale):
                root = os.path.join(tmp, name)
                p = op.scaled_path(CHAIR, [scale] * 3)
                for rel, body in (("locations/world_locations/x/props.nl", b"loc " + name.encode()),
                                  (p + ".lod", b"lod" + name.encode()), (p + "_lod1.rbm", b"rbm" + name.encode()),
                                  (p + "_c1_col.pfxc", b"col" + name.encode())):
                    fp = os.path.join(root, *rel.split("/"))
                    os.makedirs(os.path.dirname(fp), exist_ok=True)
                    open(fp, "wb").write(body)
                return root
            a, b = side("old", 2.0), side("new", 3.0)
            plan = sync_plan.plan(a, b, out_dir=os.path.join(tmp, "plan"))
            self.assertEqual(plan["restart"], [])
            by = {c["path"]: c for c in plan["changed"]}
            added = [c for c in by.values() if c["path"].startswith("models/") and c["change"] == "added"]
            self.assertEqual(len(added), 3)
            self.assertTrue(all(c.get("action") == "with its location" for c in added), added)
            self.assertTrue(any(c["change"] == "removed" for c in by.values()))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
