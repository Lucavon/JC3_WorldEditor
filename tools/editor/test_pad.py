"""PAD tests (docs/work-plans/editor-push-2026-10-22.md §2.5b, docs/terrain.md "Pads without a building"): the `pad` kind, the sites it becomes,
the surface materials, and a build next to a road. From workspace/:  python -m unittest tools.editor.test_pad -v

Covers: the schema kind (props, defaults, labels); pad_sites (yaw convention, dirt = no surface, no pads = nothing); Sites.surface /
Sites.road / memberships (asphalt = road class on the rectangle only, gravel = gravel class, dirt = pad class, a building site is
unaffected); the heightmap step on a base-shape island with a road: the pad is flat at the median ground, blended outside, its
resolved height is in the sites, locked.png marks it; a project without pads is unchanged (no `pads` in the step spec, no
sites_in.json). Writes only build/pad_test/.
"""
import contextlib
import io
import json
import math
import os
import shutil
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import jc3proj  # noqa: E402
import new_project  # noqa: E402
import terrain_gen as tg  # noqa: E402
import terrain_sites  # noqa: E402

TMP = os.path.join(WS, "build", "pad_test")


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def sites_file(sites):
    os.makedirs(TMP, exist_ok=True)
    p = os.path.join(TMP, "sites.json")
    with open(p, "w") as f:
        json.dump({"cell": [1, 4], "sites": sites}, f)
    return p


def site(name, surface=None, x=0.0, z=0.0, yaw=0.0, building=False):
    s = {"name": name, "x": x, "z": z, "yaw": yaw, "length": 40.0, "width": 20.0, "y": 1100.0, "blend": 10.0, "clear": 8.0}
    if surface:
        s["surface"] = surface
    if building:
        s["building"] = [30.0, 12.0]
    return s


def classes(st, x, z):
    """Class memberships on flat dry land 100 m above the sea (no forest) at the points."""
    x, z = np.asarray(x, float), np.asarray(z, float)
    h = np.full(x.shape, 100.0)
    return tg.memberships(h, np.ones_like(h), np.zeros_like(h), x, z, 1, st)


class SchemaTests(unittest.TestCase):
    def test_kind(self):
        k = jc3proj.load_schema()["kinds"]["pad"]
        names = {p["name"]: p for p in k["props"]}
        self.assertEqual(set(names), {"size", "shape", "corner", "surface", "blend", "clear", "pad_y"})
        self.assertEqual(names["size"]["default"], [30, 20])
        self.assertEqual([o["value"] for o in names["surface"]["options"]], ["asphalt", "gravel", "dirt"])
        for p in names.values():
            self.assertTrue(p.get("label") and p.get("tooltip"), p["name"])
        self.assertIn("pad", jc3proj.ENTITY_KINDS)


class SurfaceTests(unittest.TestCase):
    def test_asphalt_only_on_the_rectangle(self):
        st = terrain_sites.Sites(sites_file([site("a", "asphalt")]))
        x = np.array([0.0, 19.0, 21.0, 0.0, 0.0])
        z = np.array([0.0, 0.0, 0.0, 9.0, 11.0])
        r = st.road(x, z)
        self.assertEqual(r.tolist(), [1.0, 1.0, 0.0, 1.0, 0.0])
        self.assertEqual(float(st.surface(x, z, "gravel").max()), 0.0)

    def test_yaw_turns_the_rectangle(self):
        st = terrain_sites.Sites(sites_file([site("a", "asphalt", yaw=90.0)]))      # length along +Z now
        self.assertEqual(float(st.road(np.array([0.0]), np.array([19.0]))[0]), 1.0)
        self.assertEqual(float(st.road(np.array([19.0]), np.array([0.0]))[0]), 0.0)

    def test_memberships(self):
        x, z = np.array([0.0, 100.0]), np.array([0.0, 0.0])           # inside the pad / 80 m outside it
        i = {c: n for n, c in enumerate(tg.CLASSES)}
        m = classes(terrain_sites.Sites(sites_file([site("a", "asphalt")])), x, z)
        self.assertAlmostEqual(float(m[0, i["road"]]), 1.0, 5)
        self.assertEqual(float(m[1, i["road"]]), 0.0)
        m = classes(terrain_sites.Sites(sites_file([site("g", "gravel")])), x, z)
        self.assertAlmostEqual(float(m[0, i["gravel"]]), 1.0, 5)
        self.assertEqual(float(m[0, i["road"]]), 0.0)
        m = classes(terrain_sites.Sites(sites_file([site("d")])), x, z)
        self.assertAlmostEqual(float(m[0, i["pad"]]), 1.0, 5)                      # dirt = the bare pad ground
        m = classes(terrain_sites.Sites(sites_file([site("b", building=True)])), x, z)
        self.assertEqual(float(m[0, i["road"]]), 0.0)
        self.assertAlmostEqual(float(m[0, i["pad"]]), 1.0, 5)
        self.assertAlmostEqual(float(m.sum(-1).min()), 1.0, 5)


class ShapeTests(unittest.TestCase):
    """ST-6: a pad that is not a rectangle (docs/research/ST_shape_stamps.md): everything follows Sites.outside."""

    def shaped(self, shape, **extra):
        s = site("a", "asphalt")
        s["shape"] = shape
        s.update(extra)
        return terrain_sites.Sites(sites_file([s]))

    def test_no_shape_key_is_the_rectangle(self):
        st = terrain_sites.Sites(sites_file([site("a", "asphalt")]))
        x, z = np.array([19.0, 19.5, 25.0]), np.array([9.0, 9.9, 0.0])
        self.assertEqual(st.outside(st.sites[0], x, z).tolist(), [0.0, 0.0, 5.0])

    def test_ellipse_corner_is_outside(self):
        st = self.shaped("ellipse")                                    # 40 x 20 box
        o = st.outside(st.sites[0], np.array([0.0, 19.0, 19.5, 25.0]), np.array([0.0, 0.0, 9.5, 0.0]))
        self.assertEqual(float(o[0]), 0.0)
        self.assertEqual(float(o[1]), 0.0)
        self.assertGreater(float(o[2]), 4.0)                           # the box corner is far from the ellipse
        self.assertAlmostEqual(float(o[3]), 5.0, delta=0.6)
        self.assertEqual(st.road(np.array([19.5]), np.array([9.5]))[0], 0.0)          # no asphalt in the corner
        self.assertEqual(st.road(np.array([0.0]), np.array([0.0]))[0], 1.0)

    def test_rounded_and_hexagon(self):
        r = self.shaped("rounded", corner=1.0)                         # corner 1 = a stadium: the box corner is cut by ~2.9 m
        self.assertGreater(float(r.outside(r.sites[0], np.array([19.9]), np.array([9.9]))[0]), 2.0)
        self.assertEqual(float(r.outside(r.sites[0], np.array([0.0]), np.array([9.0]))[0]), 0.0)
        h = self.shaped("hexagon")
        self.assertEqual(float(h.outside(h.sites[0], np.array([0.0]), np.array([0.0]))[0]), 0.0)
        self.assertGreater(float(h.outside(h.sites[0], np.array([19.9]), np.array([9.9]))[0]), 2.0)

    def test_pad_sites_carries_the_shape_only_when_set(self):
        from steps import heightmap
        class F(dict):
            pass
        class W:
            tilted = False
            pos = (10.0, 0.0, 20.0)
            yaw = 0.0
        class B:
            def of(self, kind):
                return [{"name": "a", "props": {"size": [40, 20]}, "world": W()},
                        {"name": "b", "props": {"size": [40, 20], "shape": "rounded", "corner": 0.5}, "world": W()},
                        {"name": "c", "props": {"size": [40, 20], "shape": "rect"}, "world": W()}]
        a, b, c = heightmap.pad_sites(B())
        self.assertNotIn("shape", a)
        self.assertNotIn("shape", c)
        self.assertEqual((b["shape"], b["corner"]), ("rounded", 0.5))

    def test_median_ignores_ground_outside_the_shape(self):
        st = self.shaped("ellipse")
        st.sites[0]["y"] = None
        st.resolve(lambda x, z: np.where(st.outside(st.sites[0], x, z) > 0, 500.0, 100.0))
        self.assertEqual(st.sites[0]["y"], 100.0)


def island(tag, pads):
    """A 1-cell hill island with a graded road beside the pads' place; pads = entity dicts."""
    d = os.path.join(TMP, tag)
    shutil.rmtree(d, ignore_errors=True)
    p = os.path.join(d, "p.jc3proj")
    quiet(new_project.new, p, "pad", [1, 6], (1, 1), None, {"preset": "hill"})
    with open(os.path.join(p, "layers", "island", "layer.json")) as f:
        layer = json.load(f)
    pts = [[1500.0 + 100 * i, 1024.0, 1700.0] for i in range(8)]
    road = {"id": "ent_road", "kind": "road", "name": "road", "parent": layer["id"], "pos": [0, 0, 0],
            "props": {"points": pts, "segments": 2, "closed": False, "terrain": "follow", "preset": "Asphalt 2 Lanes", "shoulder": 8.0}}
    ents = [road] + [dict(e, parent=layer["id"]) for e in pads]
    with open(os.path.join(p, "layers", "island", "entities.json"), "w") as f:
        json.dump({"entities": ents}, f)
    return p


PAD = {"id": "ent_pad", "kind": "pad", "name": "carpark", "pos": [2050.0, 0.0, 1790.0], "yaw": 30, "props": {"size": [40, 24], "surface": "asphalt", "blend": 12}}


def heightmap_step(p, out):
    from steps import buildings, heightmap
    from steps.context import Build
    b = Build(jc3proj.Project(p), out, None, None, True)
    quiet(buildings.plan, b)
    quiet(heightmap.plan, b)
    return b


class BuildTests(unittest.TestCase):
    def test_no_pads_no_change(self):
        out = os.path.join(TMP, "none", "out")
        b = heightmap_step(island("none", []), out)
        spec = json.load(open(os.path.join(out, "work", "heightmap", "stamps", "heightmap.json"))) if os.path.exists(
            os.path.join(out, "work", "heightmap", "stamps", "heightmap.json")) else {}
        self.assertNotIn("pads", spec)
        self.assertFalse(os.path.exists(b.d("heightmap", "sites_in.json")))

    def test_pad_builds_flat_beside_a_road(self):
        out = os.path.join(TMP, "pad", "out")
        b = heightmap_step(island("pad", [PAD]), out)
        sites = json.load(open(b.d("heightmap", "sites.json")))
        pad = next(s for s in sites["sites"] if s["name"] == "carpark")
        self.assertIsNotNone(pad["y"], "the bake filled in the median ground")
        self.assertEqual(pad["surface"], "asphalt")
        self.assertNotIn("building", pad)
        self.assertEqual(len(sites["corridors"]), 1, "the road's corridor is still there")
        # the baked ground under the rectangle is flat at the pad height
        h = np.load(b.d("heightmap", "heightmap.npy"))       # metres above sea, row 0 = north, 2 m / px over 1 cell
        step = 4096.0 / (h.shape[1] - 1)
        a = math.radians(-PAD["yaw"])
        for u, v in ((0, 0), (15, 6), (-15, -6), (15, -6), (-15, 6)):      # inside 20 x 12
            x = PAD["pos"][0] + u * math.cos(a) - v * math.sin(a)
            z = PAD["pos"][2] + u * math.sin(a) + v * math.cos(a)
            col, row = int(round(x / step)), int(round((4096.0 - z) / step))
            self.assertAlmostEqual(float(h[row, col]), pad["y"] - tg.SEA, delta=0.6, msg="at %s" % ((u, v),))
        # locked.png marks it
        from PIL import Image
        lk = np.asarray(Image.open(b.d("heightmap", "locked.png")))
        self.assertTrue(lk.any())

    def test_round_pad_is_flat_inside_and_not_at_the_box_corner(self):
        """ST-6: an ellipse pad levels the ground inside the ellipse only; the box corner keeps the hill's slope."""
        ell = json.loads(json.dumps(PAD))
        ell["name"] = "round"
        ell["yaw"] = 0
        ell["props"].update({"size": [60, 40], "shape": "ellipse", "blend": 6})
        out = os.path.join(TMP, "round", "out")
        b = heightmap_step(island("round", [ell]), out)
        sites = json.load(open(b.d("heightmap", "sites.json")))
        pad = next(s for s in sites["sites"] if s["name"] == "round")
        self.assertEqual(pad["shape"], "ellipse")
        h = np.load(b.d("heightmap", "heightmap.npy"))
        step = 4096.0 / (h.shape[1] - 1)

        def at(u, v):
            x, z = ell["pos"][0] + u, ell["pos"][2] + v
            return float(h[int(round((4096.0 - z) / step)), int(round(x / step))])
        for u, v in ((0, 0), (20, 0), (-20, 5), (0, 12)):
            self.assertAlmostEqual(at(u, v), pad["y"] - tg.SEA, delta=0.6, msg="inside at %s" % ((u, v),))
        # the corner of the 60 x 40 box is 8+ m outside the ellipse: the ground there is blended / natural, not at pad height
        self.assertGreater(abs(at(29, 19) - (pad["y"] - tg.SEA)), 0.3)


if __name__ == "__main__":
    unittest.main()
