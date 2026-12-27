"""A project, a build folder or a cache made by a stranger (project_paths.py, plaincache.py, dropzone.load_manifest): nothing is read, written,
deleted or run outside the project and the build folder. Everything happens in a temp folder; the names and paths of the rules come from
schema/paths.json, whose examples the editor's suite (godot/editor/tests/run_ppath_tests.gd) runs too."""
import json
import os
import pickle
import shutil
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [HERE, os.path.join(WS, "tools", "re")]
import dropzone  # noqa: E402
import jc3proj  # noqa: E402
import mergeinstall  # noqa: E402
import plaincache  # noqa: E402
import precheck  # noqa: E402
import prefab  # noqa: E402
import project_paths as pp  # noqa: E402
import sync_plan  # noqa: E402
from steps.context import Build, sha1  # noqa: E402

EXAMPLE = os.path.join(WS, "projects", "_examples", "volcano_tour.jc3proj")


class Marker:
    """A pickle of this makes the folder `path` when a normal pickle.load reads it."""

    def __init__(self, path):
        self.path = path

    def __reduce__(self):
        return os.mkdir, (self.path,)


class Temp(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="jc3_paths_")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.proj = os.path.join(self.root, "projects", "x.jc3proj")
        self.layer = os.path.join(self.proj, "layers", "island")

    def put(self, path, obj):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        return path

    def project(self, meta=None, layer=None, ents=(), entities="entities.json"):
        self.put(os.path.join(self.proj, "project.json"), dict({"format": "jc3proj", "schema": 1, "name": "x", "layers": ["island"]}, **(meta or {})))
        self.put(os.path.join(self.layer, "layer.json"), dict({"id": "lyr_1", "kind": "island", "name": "i", "origin": [0, 0], "terrain": {}}, **(layer or {})))
        self.put(os.path.join(self.layer, entities), {"entities": list(ents)})
        return self.proj

    def refused(self, *a, **kw):
        with self.assertRaises(pp.ProjectRefused) as c:
            jc3proj.Project(self.project(*a, **kw))
        return str(c.exception)


class Rules(Temp):
    def test_examples(self):
        for rule, ex in pp.RULES["examples"].items():
            for v in ex["good"]:
                self.assertTrue(pp.fits(v, rule), (rule, v))
            for v in ex["bad"]:
                self.assertFalse(pp.fits(v, rule), (rule, v))

    def test_absolute_build_folder(self):
        self.assertTrue(pp.fits(os.path.join(WS, "build", "x"), "build"))
        self.assertFalse(pp.fits(os.path.join(WS, "projects", "x"), "build"))
        self.assertFalse(pp.fits(os.path.join(WS, "build"), "build"))
        self.assertFalse(pp.fits(os.path.join(WS, "build", "..", "mod"), "build"))

    def test_every_rule_has_a_text(self):
        for kind in ("project", "layer", "entity", "built"):
            for rule in pp.RULES[kind].values():
                self.assertIn(rule.rstrip("?"), pp.RULES["rules"])


class Read(Temp):
    def test_good_projects_open(self):
        jc3proj.Project(self.project())
        self.assertEqual(jc3proj.validate(jc3proj.Project(EXAMPLE)), [])

    def test_project_json(self):
        for bad in ({"name": "../../x"}, {"layers": ["../../.."]}, {"layers": "island"}, {"build": {"out": "projects/x.jc3proj/b"}},
                    {"build": {"out": "build/../mod"}}, {"build": {"out": ""}}, {"build": {"index": "../../../x.bin"}}):
            self.assertIn("project.json: ", self.refused(meta=bad), bad)

    def test_layer_json(self):
        for bad in ({"id": "../../projects"}, {"entities": "../../../x.cmd"}, {"entities": "x.cmd"}, {"locations": {"folder": "../../x/"}},
                    {"locations": {"props": "../../../x"}}, {"locations": {"roads": "a/b"}}, {"landmarks": {"tag": "../../x"}}):
            self.assertIn("layers/island/layer.json: ", self.refused(layer=bad), bad)
        jc3proj.Project(self.project(layer={"locations": {"folder": "", "props": ""}, "landmarks": {}}))       # empty = not set

    def test_entity_ids_are_folder_names(self):
        self.assertIn("entities.json", self.refused(ents=[{"id": "../../../x", "kind": "paint_layer"}]))

    def test_strings_that_leave_the_project(self):
        for s in ("../../../../secret.png", "..\\..\\..\\..\\secret.png", "\\\\server\\share\\x.png", "//server/share/x.png", "a/../../../../.."):
            self.assertIn("outside the project", self.refused(ents=[{"id": "e", "kind": "prop", "props": {"list": [{"asset": s}]}}]), s)
        self.project(ents=[{"id": "e", "kind": "prop"}])
        with open(os.path.join(self.layer, "entities.json"), "w", encoding="utf-8") as f:
            f.write('{"entities": [{"id": "e", "asset": "\\u002e\\u002e/../../../x"}, {"id": "f", "asset": "\\/\\/server\\/share\\/x"}]}')     # escaped: the same strings
        self.assertRaises(pp.ProjectRefused, jc3proj.Project, self.proj)
        ok = [{"id": "e", "kind": "prop", "props": {"asset": "../../prefabs/p.assets/x.glb", "note": "wait... // and/or .. http://x/y"}}]       # inside the project, or no path
        jc3proj.Project(self.project(ents=ok))

    def test_save_writes_only_the_project(self):
        """Save writes the files it read, nothing else."""
        self.refused(layer={"entities": "../../../x.cmd"})
        p = jc3proj.Project(self.project())
        before = {f for _, _, fs in os.walk(self.root) for f in fs}
        p.save()
        self.assertEqual({f for _, _, fs in os.walk(self.root) for f in fs}, before)

    def test_every_reader_refuses(self):
        self.refused(layer={"entities": "../../../x.cmd"})
        r = precheck.check_project(self.proj)
        self.assertEqual((r["ok"], [i["rule"] for i in r["issues"]]), (False, ["project.refused"]))
        self.assertRaises(pp.ProjectRefused, prefab.check_project, self.proj)
        self.assertEqual(prefab._layer_dirs(self.proj), {})
        self.refused(meta={"layers": ["../../.."]})
        self.assertRaises(pp.ProjectRefused, prefab._layer_dirs, self.proj)


class Built(Temp):
    BAD = ({"kind": "building", "name": "../x"}, {"kind": "road", "name": "a/b"}, {"kind": "prop", "name": "p", "props": {"location": "../../x"}})

    def test_names_that_become_files(self):
        for e in self.BAD:
            p = jc3proj.Project(self.project(ents=[dict({"id": "ent_1", "parent": "lyr_1", "pos": [0, 0, 0]}, **e)]))        # opens: the user can correct it
            self.assertTrue([x for x in jc3proj.validate(p) if "ent_1" in x and "must be" in x], e)
            with self.assertRaises(SystemExit) as c:
                Build(p, os.path.join(self.root, "out"), None, None, False)
            self.assertIn("ent_1", str(c.exception))
        self.assertEqual(pp.built_problems({"kind": "region", "name": "North / South?"}), [], "a region's name is no file name")


class Manifest(Temp):
    """A build folder that comes with a manifest whose file names leave the published mod."""

    def build(self, rel):
        b = os.path.join(self.root, "b")
        src = os.path.normpath(os.path.join(b, "out", *rel.replace("\\", "/").split("/")))
        os.makedirs(os.path.dirname(src), exist_ok=True)
        os.makedirs(os.path.join(b, "out"), exist_ok=True)
        with open(src, "wb") as f:
            f.write(b"MZ")
        self.put(os.path.join(b, "manifest.json"), {"project": "x", "checks": "passed", "origin": [0, 0], "files": {rel: {"sha1": sha1(src), "size": 2, "step": "x"}}})
        return b

    def test_install(self):
        dz = os.path.join(self.root, "game", "dropzone")
        os.makedirs(dz)
        for rel in ("../../x.dll", "..\\..\\x.dll", "a/../../../x.dll", "a//x.dll"):
            b = self.build(rel)
            for how in (lambda: mergeinstall.install(b, dz=dz, log=lambda *_: None), lambda: dropzone.install(b, dz), lambda: sync_plan.Side(b),
                        lambda: sync_plan.Side(os.path.join(b, "manifest.json"))):
                with self.assertRaises(SystemExit) as c:
                    how()
                self.assertIn("outside the build", str(c.exception), rel)
            self.assertEqual([f for d, _, fs in os.walk(os.path.join(self.root, "game")) for f in fs], [], rel)

    def test_a_normal_build_loads(self):
        self.assertEqual(list(dropzone.load_manifest(self.build("terrain/jc3/patches/x.streampatch"))["files"]), ["terrain/jc3/patches/x.streampatch"])


class Cache(Temp):
    def setUp(self):
        super().setUp()
        self.p, self.mark = os.path.join(self.root, "c", "x.pkl"), os.path.join(self.root, "ran")

    def evil(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            pickle.dump({"key": "k", "x": Marker(self.mark)}, f)

    def test_no_code_runs(self):
        self.evil(self.p)
        self.assertIsNone(plaincache.load(self.p))
        self.assertFalse(os.path.exists(self.mark))
        with open(self.p, "rb") as f:                        # (the file does run code when a normal pickle reads it)
            pickle.load(f)
        self.assertTrue(os.path.isdir(self.mark))

    def test_landmark_cache(self):
        """landmark.generate_all: a planted result is worked out again, then comes from the cache."""
        import landmark
        old = landmark._lm_key, landmark._lm_init, landmark._lm_job
        self.addCleanup(lambda: [setattr(landmark, n, f) for n, f in zip(("_lm_key", "_lm_init", "_lm_job"), old)])
        runs = []
        landmark._lm_key, landmark._lm_init, landmark._lm_job = lambda a, root: "x", lambda root: None, lambda a: runs.append(1) or {"v": np.arange(3)}
        self.evil(self.p)
        for _ in range(2):
            r = landmark.generate_all([{"location": "l"}], None, 1, os.path.dirname(self.p))
            self.assertEqual(r[0]["v"].tolist(), [0, 1, 2])
        self.assertEqual((runs, os.path.exists(self.mark)), ([1], False))

    def test_no_pickle_in_the_build_folder(self):
        for f in ("objects_place.py", "landmark.py"):
            with open(os.path.join(WS, "tools", "re", f), encoding="utf-8") as fh:
                self.assertNotIn("import pickle", fh.read(), f)

    def test_round_trip(self):
        v = {"b": b"\0x", 3: (1, 2.5, None, True, "ü"), "l": [{1, 2}, {}], "a": np.arange(6, dtype="<f4").reshape(2, 3), "t": np.asfortranarray(np.eye(2)),
             "s": np.float32(0.1), "e": np.zeros((0, 3), "u1"), "n": np.array(["ab", "c"])}
        plaincache.save(self.p, v)
        r = plaincache.load(self.p)
        self.assertEqual((r["b"], r[3], r["l"], r["s"], type(r["s"])), (v["b"], v[3], v["l"], v["s"], np.float32))
        for k in "aten":
            self.assertEqual((r[k].dtype, r[k].shape, r[k].tolist()), (v[k].dtype, v[k].shape, v[k].tolist()))
        r["a"][0, 0] = 9                                     # writable, like a fresh one
        self.assertEqual(os.listdir(os.path.dirname(self.p)), ["x.pkl"])

    def test_what_is_not_plain_is_not_cached(self):
        plaincache.save(self.p, {"x": Marker(self.mark)})
        plaincache.save(self.p, {"x": np.array([{}], dtype=object)})
        self.assertEqual((os.listdir(os.path.dirname(self.p)), os.path.exists(self.mark)), ([], False))
        for bad in (b"", b"junk", pickle.dumps(np.arange(3))):
            with open(self.p, "wb") as f:
                f.write(bad)
            self.assertIsNone(plaincache.load(self.p))
        self.assertRaises(pickle.UnpicklingError, plaincache._array, "O", (1,), b"\0" * 8)


if __name__ == "__main__":
    unittest.main()
