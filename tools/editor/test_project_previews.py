"""Project pictures (tools/editor/project_previews.py): what is drawn, when it is drawn again, damaged and empty projects.
From workspace/:  python -m unittest tools.editor.test_project_previews -v
Writes only to a temporary folder (+ the shared shape cache build/cache/shapes/)."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import new_project  # noqa: E402
import project_previews as pp  # noqa: E402


def quiet(f, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return f(*a, **k)


def edit(path, change):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    change(d)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f)


class Previews(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jc3_previews_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "out")

    def project(self, name="isle", shape="hill"):
        p = os.path.join(self.tmp, "projects", name + ".jc3proj")
        quiet(new_project.new, p, name, (3, 3), shape={"preset": shape})
        return p

    def layer(self, p, rel="layer.json"):
        return os.path.join(p, "layers", "island", rel)

    def index(self):
        with open(os.path.join(self.out, "index.json"), encoding="utf-8") as f:
            return json.load(f)["projects"]

    def test_the_picture(self):
        png, why, _ = pp.ensure(self.project(), self.out)
        self.assertEqual(why, "")
        a = np.asarray(Image.open(png)).astype(int)
        self.assertEqual(a.shape, (pp.HEIGHT, pp.WIDTH, 4))
        self.assertEqual([a[0, 0, 3], a[0, -1, 3], a[-1, 0, 3], a[-1, -1, 3]], [0] * 4, "nothing round the block")
        self.assertEqual(a[pp.HEIGHT // 2, pp.WIDTH // 2, 3], 255)
        solid = a[a[..., 3] == 255]
        green = (solid[:, 1] > solid[:, 0]) & (solid[:, 1] > solid[:, 2] + 25)
        blue = solid[:, 2] > solid[:, 0] + 40
        self.assertGreater(green.mean(), 0.15, "land")
        self.assertGreater(blue.mean(), 0.2, "sea")

    def test_drawn_again_only_when_something_changed(self):
        p = self.project()
        png = pp.ensure(p, self.out)[0]
        os.utime(png, (1, 1))
        os.utime(self.layer(p, "entities.json"))                                    # saved without a change
        edit(self.layer(p), lambda d: d.update(name="Another name"))                 # nothing the picture shows
        self.assertEqual(pp.ensure(p, self.out)[0], png)
        self.assertEqual(os.path.getmtime(png), 1, "the picture on disk is still the first one")
        moved = os.path.join(self.tmp, "elsewhere", "isle.jc3proj")
        shutil.move(p, moved)
        self.assertEqual(pp.ensure(moved, self.out)[0], png, "a moved project keeps its picture")
        self.assertEqual(os.path.getmtime(png), 1)
        self.assertEqual(list(self.index()), [pp.norm(moved)], "the old place is forgotten")
        edit(self.layer(moved), lambda d: d["terrain"]["shape"].update(peak=200.0))
        higher, _, index = pp.ensure(moved, self.out)
        self.assertNotEqual(higher, png, "a higher hill is a new picture")
        pp.prune(self.out, index)
        self.assertEqual([f for f in os.listdir(self.out) if f.endswith(".png")], [os.path.basename(higher)], "and the old one is cleared away")

    def test_roads_lakes_and_paint_show(self):
        p = self.project()
        plain, _, _ = pp.ensure(p, self.out)
        lid = json.load(open(self.layer(p), encoding="utf-8"))["id"]
        ent = {"ent_000000000001": ("road", {"points": [[1500, 1080, 2048], [2048, 1094, 2300], [2600, 1080, 2048]], "preset": "Asphalt 2 Lanes"}, [0, 0, 0]),
               "ent_000000000002": ("water_box", {"size": [500.0, 500.0], "depth": 20.0}, [2048, 1024 + 90, 2048]),
               "ent_000000000003": ("paint_layer", {"look": "sand"}, None)}
        seen = {os.path.basename(plain)}
        for n in range(1, 4):
            rows = [{"id": i, "kind": k, "name": k, "parent": lid, "props": pr, **({"pos": pos, "yaw": 0} if pos else {})}
                    for i, (k, pr, pos) in list(ent.items())[:n]]
            edit(self.layer(p, "entities.json"), lambda d: d.update(entities=rows))
            if n == 3:
                d = self.layer(p, os.path.join("paint", "ent_000000000003"))
                os.makedirs(d)
                Image.new("L", (256, 256), 255).save(os.path.join(d, "4_4.png"))
            png, why, _ = pp.ensure(p, self.out)
            self.assertEqual(why, "")
            seen.add(os.path.basename(png))
        self.assertEqual(len(seen), 4, "every one of them changes the picture")
        a, b = (np.asarray(Image.open(f)).astype(int)[..., :3] for f in (plain, png))
        self.assertGreater((np.abs(a - b).sum(-1) > 60).mean(), 0.02)

    def test_two_islands_in_one_block(self):
        p = self.project()
        shutil.copytree(os.path.join(p, "layers", "island"), os.path.join(p, "layers", "second"))
        edit(os.path.join(p, "project.json"), lambda d: d["layers"].append("second"))
        second = os.path.join(p, "layers", "second", "layer.json")
        edit(second, lambda d: d.update(id="lyr_000000000002", origin=[d["origin"][0] + 4096, d["origin"][1]]))
        islands, drawn, both = pp.collect(p)
        g = pp.Ground(islands, drawn)
        self.assertGreater(g.w, 1.5 * g.d)
        self.assertGreater(g.h[:, :g.cols // 2].max(), 60)
        self.assertGreater(g.h[:, g.cols // 2:].max(), 60)
        edit(second, lambda d: d.update(enabled=False))
        self.assertEqual(len(pp.collect(p)[0]), 1, "a switched-off layer is not drawn")

    def test_a_flat_sea_has_a_picture(self):
        self.assertEqual(pp.ensure(self.project("wet", "flat_sea"), self.out)[1], "")

    def test_nothing_to_draw_and_damaged_projects_say_why(self):
        empty = self.project("empty")
        edit(self.layer(empty), lambda d: d.update(enabled=False))
        self.assertIn("no island", pp.ensure(empty, self.out)[1].lower())
        broken = self.project("broken")
        with open(self.layer(broken), "w") as f:
            f.write("{ not json")
        png, why, _ = pp.ensure(broken, self.out)
        self.assertIsNone(png)
        self.assertIn("cannot be read", why)
        away = self.project("away")
        edit(self.layer(away), lambda d: d.update(terrain={"heightmap": "gone.png"}))
        self.assertIn("gone.png", pp.ensure(away, self.out)[1])
        self.assertEqual(sum("error" in e for e in self.index().values()), 3)

    def test_the_list_the_editor_reads(self):
        good, bad = self.project("good"), self.project("bad")
        edit(self.layer(bad), lambda d: d.update(enabled=False))
        listing = os.path.join(self.tmp, "list.txt")
        with open(listing, "w", encoding="utf-8") as f:
            f.write(bad + "\n" + good + "\n")
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(pp.main(["ensure", "--list", listing, "--out", self.out]), 0)
        rows = [ln.split("\t") for ln in said.getvalue().splitlines()]
        self.assertEqual([r[:2] for r in rows], [["failed", bad], ["ready", good]])
        self.assertTrue(os.path.exists(rows[1][2]))


if __name__ == "__main__":
    unittest.main()
