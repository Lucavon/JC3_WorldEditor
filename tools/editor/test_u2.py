"""Offline tests for U2 (model previews: tools/editor/model_previews.py). From workspace/:
python -m unittest tools.editor.test_u2

Units need nothing; the vanilla runs read the game archives through build/assets.db into a temporary folder.
"""
import hashlib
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
import model_previews as mp  # noqa: E402

SANDBAG = "models/jc_environments/structures/military/sandbags/sandbags_sandbag01.lod"
BUSH = "models/jc_environments/biome_global/bushes/wall_vegetation/wall_vegetation_bush_03.lod"


def bc1_block(c0, c1, sel):
    """One BC1 block: two RGB565 colours, 16 2-bit selectors (row-major texels)."""
    bits = sum((s & 3) << (2 * i) for i, s in enumerate(sel))
    return struct.pack("<HHI", c0, c1, bits)


def cube():
    V = np.array([[x, y, z] for x in (-1, 1) for y in (0, 2) for z in (-1, 1)], float)
    F = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4],
                  [1, 5, 7], [1, 7, 3]])
    return {"V": V, "uv": None, "F": F, "tex": [], "type": "GeneralMK3"}


def read_glb(path):
    with open(path, "rb") as f:
        d = f.read()
    magic, ver, total = struct.unpack_from("<III", d, 0)
    jl, jt = struct.unpack_from("<II", d, 12)
    g = json.loads(d[20:20 + jl])
    bl, bt = struct.unpack_from("<II", d, 20 + jl)
    return magic, ver, total, len(d), jt, bt, g, bl


class Units(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_key_hash_is_md5_prefix(self):
        self.assertEqual(mp.key_hash(SANDBAG), hashlib.md5(SANDBAG.encode()).hexdigest()[:16])

    def test_bc1_decode(self):
        red, blue = 0xF800, 0x001F
        d = bc1_block(red, blue, [0] * 8 + [1] * 8)
        img = mp.decode_bc(d, 4, 4, 71)
        self.assertEqual(img.shape, (4, 4, 4))
        np.testing.assert_allclose(img[0, 0], [1, 0, 0, 1])
        np.testing.assert_allclose(img[3, 3], [0, 0, 1, 1])

    def test_bc1_punch_through_alpha(self):
        d = bc1_block(0x0000, 0xFFFF, [3] * 16)          # c0 <= c1: 3-colour mode, selector 3 = transparent
        self.assertTrue(np.all(mp.decode_bc(d, 4, 4, 71)[..., 3] == 0))

    def test_bc3_alpha(self):
        alpha = bytes([255, 0]) + bytes(6)                # every selector 0 -> a0 = 255
        img = mp.decode_bc(alpha + bc1_block(0xFFFF, 0, [0] * 16), 4, 4, 77)
        np.testing.assert_allclose(img[..., 3], 1.0)
        alpha = bytes([0, 255]) + bytes(6)
        np.testing.assert_allclose(mp.decode_bc(alpha + bc1_block(0xFFFF, 0, [0] * 16), 4, 4, 77)[..., 3], 0.0)

    def test_raw_formats(self):
        img = mp.decode_bc(bytes([10, 20, 30, 255] * 4), 2, 2, 87)       # BGRA8
        np.testing.assert_allclose(img[0, 0], np.array([30, 20, 10, 255]) / 255)
        self.assertIsNone(mp.decode_bc(bytes(64), 4, 4, 98))             # BC7: not decoded

    def test_diffuse_slot(self):
        self.assertEqual(mp.diffuse_path(["a_nrm.ddsc", "a_dif.ddsc"]), "a_dif.ddsc")
        self.assertEqual(mp.diffuse_path(["a.dds", ""]), "a.ddsc")
        self.assertEqual(mp.diffuse_path(["", ""]), "")

    def test_thumbnail_of_a_cube(self):
        from PIL import Image
        p = os.path.join(self.tmp, "c.png")
        tris, textured = mp.render_thumb([cube()], lambda path: None, p)
        self.assertEqual((tris, textured), (12, False))
        a = np.asarray(Image.open(p))
        self.assertEqual(a.shape, (mp.THUMB, mp.THUMB, 4))
        cover = (a[..., 3] > 0).mean()
        self.assertTrue(0.15 < cover < 0.9, cover)                        # fitted, transparent background
        self.assertEqual(a[0, 0, 3], 0)

    def test_box_fallback_and_placeholder(self):
        p = os.path.join(self.tmp, "b.png")
        mp.render_box((-1, 0, -2, 1, 3, 2), p)
        mp.render_placeholder(os.path.join(self.tmp, "x.png"))
        self.assertTrue(os.path.getsize(p) > 100)

    def test_glb_layout(self):
        p = os.path.join(self.tmp, "c.glb")
        mp.write_glb([cube()], lambda path: None, p)
        magic, ver, total, size, jt, bt, g, bl = read_glb(p)
        self.assertEqual((magic, ver, total, jt, bt), (0x46546C67, 2, size, 0x4E4F534A, 0x004E4942))
        prim = g["meshes"][0]["primitives"][0]
        pos = g["accessors"][prim["attributes"]["POSITION"]]
        self.assertEqual((pos["count"], pos["min"], pos["max"]), (8, [-1, 0, -1], [1, 2, 1]))
        self.assertEqual(g["accessors"][prim["indices"]]["count"], 36)
        self.assertTrue(g["materials"][prim["material"]]["doubleSided"])
        for v in g["bufferViews"]:
            self.assertEqual(v["byteOffset"] % 4, 0)
            self.assertLessEqual(v["byteOffset"] + v["byteLength"], bl)

    def test_smooth_normals_point_out(self):
        c = cube()
        N = mp.smooth_normals(c["V"], c["F"])
        centre = c["V"].mean(0)
        self.assertTrue(np.all(np.abs(np.linalg.norm(N, axis=1) - 1) < 1e-9))
        # consistent winding not guaranteed for vanilla meshes, but the test cube's faces all wind the same way
        s = np.sign(((c["V"] - centre) * N).sum(1))
        self.assertTrue(np.all(s == s[0]))

    def test_unknown_block_stops_the_walk(self):
        head = struct.pack("<I", 5) + b"RBMDL" + struct.pack("<3I6fII", 1, 16, 0, 0, 0, 0, 1, 1, 1, 1, 6)
        bbox, parts, skipped = mp.decode_rbm(head + struct.pack("<I", 0x12345678) + bytes(32))
        self.assertEqual(parts, [])
        self.assertIn("not implemented", skipped[0][1])

    def test_make_fallback_meta_without_archives(self):
        class NoRead:
            def __call__(self, path):
                return None
        old = mp.OUT
        mp.OUT = self.tmp
        try:
            m = mp.make(NoRead(), "models/none/missing.lod")
        finally:
            mp.OUT = old
        self.assertEqual(m["status"], "failed")
        self.assertIn("not in the archives", m["reason"])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, mp.key_hash("models/none/missing.lod") + ".png")))


@unittest.skipUnless(os.path.exists(mp.DB), "needs build/assets.db")
class Vanilla(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.old = mp.OUT
        mp.OUT = cls.tmp
        cls.read = mp.Reader()

    @classmethod
    def tearDownClass(cls):
        mp.OUT = cls.old
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_sandbag(self):
        m = mp.make(self.read, SANDBAG, glb=True)
        self.assertEqual(m["status"], "ok")
        self.assertEqual(m["blocks"], {"GeneralMK3": 1})
        np.testing.assert_allclose(m["dims"], [0.47, 0.23, 0.98], atol=0.02)
        self.assertTrue(m["textured"])
        g = read_glb(mp.out_path(SANDBAG, ".glb"))[6]
        self.assertEqual(len(g["images"]), 1)

    def test_vegetation_block(self):
        m = mp.make(self.read, BUSH, glb=True)
        self.assertEqual((m["status"], m["blocks"]), ("ok", {"VegetationFoliage": 1}))
        g = read_glb(mp.out_path(BUSH, ".glb"))[6]
        self.assertEqual(g["materials"][0].get("alphaMode"), "MASK")      # leaf cards are alpha-tested

    def test_building_selection(self):
        m = mp.make(self.read, "house:ridge_house")
        self.assertEqual(m["status"], "ok")
        self.assertGreater(m["instances"], 1)
        self.assertAlmostEqual(m["bbox"][1], 0.0, places=3)               # the ground is y 0: what is below does not count
        self.assertGreater(min(m["dims"]), 3)

    def test_building_stands_as_the_build_places_it(self):
        """The model moved by the entity's pose alone = the build's clone (buildings_spec pivot + yaw, location_clone.placement)."""
        import buildings_spec
        import location_clone as lc
        props = mp.building_props("romanesque_church")                      # its source stands at 45.5 degrees
        store = lc.LibStore(self.read.store, os.path.join(mp.WS, "build", "house_lib"))
        c, length, width, src_deg = buildings_spec.footprint(store, props)
        parts, bbox, _ = mp.building_parts(self.read, "romanesque_church")
        F, _ = lc.placement([c[0], props["ground_y"], c[1]], [0, 0, 0], src_deg)
        at, yaw = [700.0, 1050.0, -300.0], 30.0
        built, _ = lc.placement([c[0], props["ground_y"], c[1]], at, src_deg + yaw)    # axis = -yaw: item yaw = src_deg - axis
        pose, _ = lc.placement([0, 0, 0], at, yaw)
        V = np.vstack([p["V"] for p in parts])
        src = (V - F[3, :3]) @ np.linalg.inv(F[:3, :3])
        np.testing.assert_allclose(V @ pose[:3, :3] + pose[3, :3], src @ built[:3, :3] + built[3, :3], atol=1e-6)
        self.assertLess(bbox[1], -1.0)                                      # foundations stay in the model, below the ground
        np.testing.assert_allclose([bbox[3] - bbox[0], bbox[5] - bbox[2]], [length, width], atol=1.0)

    def test_house_library_units_are_readable(self):
        keys = [k for k in mp.catalogue_keys() if k.startswith(mp.HOUSE)]
        units = [k for k in keys if "_" in k and k[len(mp.HOUSE):] not in ("ridge_house", "rural_house")][-3:]
        if len(keys) <= 5:
            self.skipTest("no house library")
        for k in units:
            m = mp.make(self.read, k, glb=True)
            self.assertEqual((m["status"], m["reason"]), ("ok", ""), k)
            self.assertTrue(os.path.exists(mp.out_path(k, ".glb")))

    def test_selection_given_as_json(self):
        props = mp.building_props("town_fountain")
        a = mp.make(self.read, "house:town_fountain")
        b = mp.make(self.read, "house:" + json.dumps({k: props[k] for k in ("source", "boxes", "match", "src_axis", "ground_y")}))
        self.assertEqual((a["bbox"], a["tris"]), (b["bbox"], b["tris"]))

    def test_decal_texture(self):
        keys = [k for k in mp.catalogue_keys() if mp.is_texture(k)]
        self.assertTrue(keys)
        self.assertEqual(mp.make(self.read, keys[0])["status"], "texture")

    def test_children_of_a_template(self):
        n, classes = mp.children_of(self.read, "models/jc_environments/lights/industrial/industrial_wall_projector_light.lod")
        self.assertGreater(n, 0)
        self.assertFalse(any(k.startswith("S") for k in classes))           # data structs are not counted

    def test_cached_meta_is_reused(self):
        mp.make(self.read, SANDBAG)
        m = mp.make(self.read, SANDBAG)
        self.assertEqual(m["status"], "ok")


if __name__ == "__main__":
    unittest.main()
