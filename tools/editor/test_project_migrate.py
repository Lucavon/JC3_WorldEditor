"""project_migrate.py (updater plan UP-5): an old project is converted with copies kept, an older editor puts the copies back, nothing is
lost, a cut-short conversion runs again cleanly. The format is still schema 1, so the tests register a stand-in conversion to schema 2 on
a copy of the shipped example project (temp folder; nothing in the workspace is written)."""
import hashlib
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import jc3proj  # noqa: E402
import project_migrate as pm  # noqa: E402

EXAMPLE = os.path.join(WS, "projects", "_examples", "volcano_tour.jc3proj")
PAINT = "layers/island/paint/ent_000015faf4f8/2_3.png"


def to2(files):
    """The stand-in conversion: changes project.json and layer.json, adds a file, removes one."""
    pj = files.read("project.json")
    pj["converted"] = True
    files.write("project.json", pj)
    for rel in files.list("layers"):
        if rel.endswith("/layer.json"):
            layer = files.read(rel)
            layer["label"] = layer.get("name", "")
            files.write(rel, layer)
    files.write("layers/island/notes.json", {"hello": 1})
    files.remove(PAINT)
    return ["Layers have a label now"]


def tree(root):
    """{relative path: sha1} of every file."""
    out = {}
    for dp, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root).replace("\\", "/")] = hashlib.sha1(fh.read()).hexdigest()
    return out


class Migrate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jc3_migrate_")
        self.proj = os.path.join(self.tmp, "volcano_tour.jc3proj")
        shutil.copytree(EXAMPLE, self.proj)
        self.before = tree(self.proj)
        self._saved = (pm.SCHEMA, dict(pm.MIGRATIONS), pm._replace)

    def tearDown(self):
        pm.SCHEMA, pm.MIGRATIONS, pm._replace = self._saved[0], self._saved[1], self._saved[2]
        shutil.rmtree(self.tmp, ignore_errors=True)

    def newer_editor(self):
        pm.SCHEMA = 2
        pm.MIGRATIONS = {2: to2}

    def older_editor(self):
        pm.SCHEMA = 1
        pm.MIGRATIONS = {}

    def test_current_project(self):
        self.assertEqual(pm.status(self.proj)["state"], "ok")
        self.assertEqual(pm.migrate(self.proj), [])
        self.assertEqual(pm.restore(self.proj), [])
        self.assertEqual(tree(self.proj), self.before, "nothing written")

    def test_convert_then_an_older_editor_goes_back(self):
        self.newer_editor()
        self.assertEqual(pm.status(self.proj)["state"], "older")
        done = pm.migrate(self.proj, editor="9.9.9")
        self.assertEqual(done, [{"to": 2, "notes": ["Layers have a label now"]}])
        now = tree(self.proj)
        self.assertEqual(jc3proj._load(os.path.join(self.proj, "project.json"))["schema"], 2)
        rec = jc3proj._load(os.path.join(self.proj, "before-schema-2.json"))
        self.assertEqual((rec["changed"], rec["created"], rec["removed"], rec["editor"]),
                         (["layers/island/layer.json", "project.json"], ["layers/island/notes.json"], [PAINT], "9.9.9"))
        for rel in ("project.json", "layers/island/layer.json", PAINT):
            self.assertEqual(now[rel + ".before-schema-2"], self.before[rel], "the copy of %s is the old file" % rel)
        self.assertNotIn(PAINT, now)
        self.assertEqual(pm.status(self.proj)["state"], "ok")

        self.older_editor()
        st = pm.status(self.proj)
        self.assertEqual((st["state"], st["schema"], st["by"]), ("restorable", 2, "9.9.9"))
        self.assertEqual(pm.restore(self.proj), [2])
        back = tree(self.proj)
        for rel, sha in self.before.items():
            self.assertEqual(back.get(rel), sha, "%s is as before the conversion" % rel)
        kept = {r for r in back if r not in self.before}
        self.assertEqual({r for r in kept if not r.startswith("restored-schema-2-")},
                         {"project.json.schema-2", "layers/island/layer.json.schema-2", "layers/island/notes.json.schema-2"},
                         "the newer files are kept beside the old ones")
        self.assertEqual(back["project.json.schema-2"], now["project.json"])
        self.assertEqual(len([r for r in kept if re.match(r"restored-schema-2-\d{8}-\d{6}\.json$", r)]), 1)
        p = jc3proj.Project(self.proj)
        self.assertEqual(jc3proj.validate(p), [], "the older editor's builder reads the project it got back")
        self.assertEqual(pm.status(self.proj)["state"], "ok")

        self.newer_editor()
        pm.migrate(self.proj)                                    # the newer editor again: converts once more, the set-aside files stay
        self.assertEqual(jc3proj._load(os.path.join(self.proj, "project.json"))["schema"], 2)
        self.assertIn("project.json.schema-2", tree(self.proj))

    def test_a_cut_short_conversion_runs_again(self):
        self.newer_editor()
        real = pm._replace

        def cut(path, data):
            if path.endswith("project.json"):
                raise KeyboardInterrupt("power cut")
            real(path, data)
        pm._replace = cut
        with self.assertRaises(KeyboardInterrupt):
            pm.migrate(self.proj)
        self.assertEqual(pm.status(self.proj)["state"], "older", "project.json was not written: still the old schema")
        pm._replace = real
        pm.migrate(self.proj)
        clean = tempfile.mkdtemp(prefix="jc3_migrate_clean_")
        try:
            ref = os.path.join(clean, "p.jc3proj")
            shutil.copytree(EXAMPLE, ref)
            pm.migrate(ref)
            a, b = tree(self.proj), tree(ref)
            a.pop("before-schema-2.json")
            b.pop("before-schema-2.json")
            self.assertEqual(a, b, "the same files as a conversion that was never cut")
        finally:
            shutil.rmtree(clean, ignore_errors=True)

    def test_a_cut_short_restore_finishes(self):
        self.newer_editor()
        pm.migrate(self.proj)
        self.older_editor()
        real = os.replace
        calls = []

        def cut(src, dst):
            calls.append(src)
            if len(calls) == 3:
                raise KeyboardInterrupt("power cut")
            real(src, dst)
        pm.os.replace = cut
        try:
            with self.assertRaises(KeyboardInterrupt):
                pm.restore(self.proj)
        finally:
            pm.os.replace = real
        self.assertEqual(pm.status(self.proj)["state"], "restorable", "project.json goes back last")
        pm.restore(self.proj)
        back = tree(self.proj)
        for rel, sha in self.before.items():
            self.assertEqual(back.get(rel), sha, rel)

    def test_made_by_a_newer_editor(self):
        self.newer_editor()
        pm.migrate(self.proj)
        os.remove(os.path.join(self.proj, "before-schema-2.json"))      # as if it had been made with schema 2
        self.older_editor()
        self.assertEqual(pm.status(self.proj)["state"], "newer")
        frozen = tree(self.proj)
        with self.assertRaises(pm.Refused):
            pm.restore(self.proj)
        with self.assertRaises(pm.Refused):
            pm.migrate(self.proj)
        self.assertEqual(tree(self.proj), frozen, "nothing touched")

    def test_no_conversion_known(self):
        pm.SCHEMA = 3
        pm.MIGRATIONS = {2: to2}
        st = pm.status(self.proj)
        self.assertEqual(st["state"], "bad")
        self.assertIn("schema 3", st["why"])
        with self.assertRaises(pm.Refused):
            pm.migrate(self.proj)
        self.assertEqual(tree(self.proj), self.before)

    def test_paths_stay_inside(self):
        f = pm.Files(self.proj)
        for bad in ("../x.json", "a/../../x", os.path.abspath(self.proj)):
            with self.assertRaises(ValueError):
                f.write(bad, {})

    def test_the_editor_reads_the_same_schema(self):
        gd = os.path.join(WS, "godot", "editor", "core", "jc3proj_loader.gd")
        with open(gd, encoding="utf-8") as f:
            m = re.search(r"^const SCHEMA := (\d+)", f.read(), re.M)
        self.assertIsNotNone(m, "jc3proj_loader.gd declares const SCHEMA")
        self.assertEqual(int(m.group(1)), jc3proj.SCHEMA, "the editor and the builder read the same project format")


if __name__ == "__main__":
    unittest.main()
