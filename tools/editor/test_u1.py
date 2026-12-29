"""U1 tests (editor UX fixes, Python side): vegetation.preset expansion, new_project cells / preset / overlap, build.py --progress lines,
the landmark rule of the sync plan. Run from workspace/:  python -m unittest tools.editor.test_u1
Offline and quick: no build is run here (the vegetation build + island diff are in docs/editor-handbook.md / HANDOFF)."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import new_project  # noqa: E402
import sync_plan  # noqa: E402
import veg_preset  # noqa: E402
from steps import context as ctx  # noqa: E402


class TestVegPreset(unittest.TestCase):
    def layer(self, **veg):
        return {"kind": "island", "terrain": {"heightmap": "h.png"}, "vegetation": dict(veg)}

    def test_absent_and_normal_change_nothing(self):
        l = {"kind": "island", "terrain": {"heightmap": "h.png"}}
        before = json.dumps(l, sort_keys=True)
        self.assertEqual(veg_preset.apply(l), [])
        self.assertEqual(json.dumps(l, sort_keys=True), before)
        n = self.layer(preset="normal")
        veg_preset.apply(n)
        self.assertEqual(n["vegetation"], {"preset": "normal"})
        self.assertNotIn("palette", n["terrain"])

    def test_none_expands_to_the_fields(self):
        l = self.layer(preset="none")
        keys = veg_preset.apply(l)
        v = l["vegetation"]
        self.assertEqual((v["tree_density"], v["far_forest"], v["small_plants"]), (0.0, False, 0.0))
        self.assertNotIn("near_density", v)                # climate/vegetation.vegetationinfo holds for the whole game and for painted ground
        self.assertEqual(sorted(l["_bare"]), sorted(veg_preset.BARE_CLASSES))
        pal = l["terrain"]["palette"]
        self.assertEqual(sorted(pal), sorted(veg_preset.BARE_CLASSES))
        for cls in pal.values():
            self.assertEqual(cls, [1009, 1011, 158])
        self.assertIn("vegetation.far_forest", keys)

    def test_explicit_fields_win(self):
        l = self.layer(preset="none", tree_density=0.5, far_forest=True)
        l["terrain"]["palette"] = {"flat": 74, "beach": 211}
        veg_preset.apply(l)
        self.assertEqual(l["vegetation"]["tree_density"], 0.5)
        self.assertTrue(l["vegetation"]["far_forest"])
        self.assertEqual(l["terrain"]["palette"]["flat"], 74)              # the layer's own class stays
        self.assertNotIn("flat", l["_bare"])                               # ... and is the user's choice, also where it is painted
        self.assertEqual(l["terrain"]["palette"]["mid"], [1009, 1011, 158])  # the rest follows the preset

    def test_dense_and_sparse(self):
        d = self.layer(preset="dense")
        veg_preset.apply(d)
        self.assertEqual((d["vegetation"]["tree_density"], d["vegetation"]["small_plants"], d["vegetation"]["near_density"]), (1.5, 1.0, 1.5))
        s = self.layer(preset="sparse")
        veg_preset.apply(s)
        self.assertEqual((s["vegetation"]["tree_density"], s["vegetation"]["near_density"]), (0.4, 0.5))

    def test_bad_preset(self):
        with self.assertRaises(ValueError):
            veg_preset.apply(self.layer(preset="jungle"))

    def test_palette_and_values_are_valid_for_the_generator(self):
        import terrain_gen
        l = self.layer(preset="none")
        veg_preset.apply(l)
        st = {"palette": l["terrain"]["palette"]}
        try:
            terrain_gen.apply_style(st)                       # the generator's own validation of classes / material ids
        finally:
            terrain_gen.apply_style(None)
        mats = terrain_gen.material_table()
        for m in veg_preset.BARE:
            self.assertEqual(mats[m].get("veg"), [], "material %d must spawn no near vegetation" % m)

    def test_lives_in_the_schema(self):
        with open(os.path.join(HERE, "schema", "layers", "island.json"), encoding="utf-8") as f:
            props = json.load(f)["props"]
        self.assertEqual(props[0]["name"], "vegetation.preset")
        self.assertEqual([o["value"] for o in props[0]["options"]], list(veg_preset.NAMES))
        names = {p["name"] for p in props}
        for o in props[0]["options"]:                      # `sets`: the one table of what each choice means (builder and editor)
            self.assertLessEqual(set(o.get("sets", {})), names)
        self.assertEqual(props[0]["default"], "normal")


class TestNewProject(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="u1_")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def make(self, name, **kw):
        p = os.path.join(self.d, name + ".jc3proj")
        with redirect_stdout(io.StringIO()):
            new_project.new(p, name, kw.pop("cell", [1, 6]), **kw)
        return p

    def layer(self, p):
        with open(os.path.join(p, "layers", "island", "layer.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_single_cell_is_as_before(self):
        l = self.layer(self.make("one"))
        self.assertNotIn("cells", l["terrain"])
        self.assertNotIn("vegetation", l)

    def test_multi_cell_heightmap_and_cells(self):
        p = self.make("multi", cells=(2, 2), veg="none")
        l = self.layer(p)
        self.assertEqual(l["terrain"]["cells"], [2, 2])
        self.assertEqual(l["vegetation"], {"preset": "none"})
        # SH1b: no image; the base shape (the hill) spans the cells edge to edge when rendered
        self.assertEqual(l["terrain"]["shape"], {"preset": "hill"})
        self.assertFalse(os.path.exists(os.path.join(p, "layers", "island", "heightmap.png")))
        sys.path.insert(0, os.path.join(HERE, "..", "re"))
        import terrain_shape
        self.assertEqual(terrain_shape.render(l["terrain"]["shape"], (2, 2), 1025).shape, (2049, 2049))

    def test_outside_the_world_refused(self):
        with self.assertRaises(SystemExit):
            self.make("out", cell=[7, 7], cells=(2, 1))

    def test_overlap(self):
        land, area = new_project.overlap(-4096, -4096, 1, 1)
        self.assertGreater(land / area, 0.9)                  # the middle of the world is land
        land, area = new_project.overlap(-16384, 0, 1, 1)
        self.assertEqual(land, 0.0)                           # open sea


class TestProgressLines(unittest.TestCase):
    def test_default_output_is_silent(self):
        ctx.PROGRESS = False
        buf = io.StringIO()
        with redirect_stdout(buf):
            ctx.progress("start", step="terrain", i=3, n=13)
        self.assertEqual(buf.getvalue(), "")

    def test_progress_line_is_json(self):
        ctx.PROGRESS = True
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                ctx.progress("start", step="terrain", i=3, n=13)
            line = buf.getvalue().strip()
            self.assertTrue(line.startswith("@progress "))
            ev = json.loads(line[len("@progress "):])
            self.assertEqual((ev["ev"], ev["step"], ev["i"], ev["n"]), ("start", "terrain", 3, 13))
        finally:
            ctx.PROGRESS = False


class TestLandmarkPlan(unittest.TestCase):
    def test_landmark_files_reload_live(self):
        self.assertEqual(sync_plan.classify("global/landmarks_gen.blo")[0], "landmarks")
        a = {"global/landmarks_gen.blo": {"sha1": "1", "size": 1, "step": "landmarks"}}
        b = {"global/landmarks_gen.blo": {"sha1": "2", "size": 1, "step": "landmarks"}}
        d = tempfile.mkdtemp(prefix="u1_plan_")
        try:
            for n, files in (("a", a), ("b", b)):
                os.makedirs(os.path.join(d, n))
                with open(os.path.join(d, n, "manifest.json"), "w") as f:
                    json.dump({"project": "x", "files": files}, f)
            doc = sync_plan.plan(os.path.join(d, "a"), os.path.join(d, "b"))
            # g-dll (in-game 2026-10-22): the DLL re-queues the flagged global, the waited reload comes back in ~1 s
            self.assertEqual([c["cmd"] for c in doc["commands"]], ["reload locations global/landmarks_gen", "world locreset"])
            self.assertTrue(doc["commands"][0]["wait"])
            self.assertEqual(doc["restart"], [])
            self.assertEqual(doc["later"], [])
            self.assertTrue(doc["live"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
