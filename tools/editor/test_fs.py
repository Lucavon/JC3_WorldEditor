"""FS tests: objects_place.py's caches (fast prop Sync). The props spec of a built island (build/ls_test or build/l1c_island,
work/props/objects.json) split into two locations; built cold, built again unchanged (every location from the location cache,
byte-identical), then with one prop moved (only its location rebuilt; the result equals a cold build of the moved spec).
From workspace/:  python -m unittest tools.editor.test_fs -v   (~30 s; skipped without such a build). Writes only build/fs_test/.
"""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
TMP = os.path.join(WS, "build", "fs_test")
OP = os.path.join(WS, "tools", "re", "objects_place.py")


def source():
    for b in ("ls_test/out", "l1c_island"):
        spec = os.path.join(WS, "build", *b.split("/"), "work", "props", "objects.json")
        idx = os.path.join(WS, "build", *b.split("/"), "work", "locations", "stage")
        if os.path.exists(spec) and os.path.isdir(idx):
            return spec, idx
    return None, None


def tree(root):
    out = {}
    for d, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(d, f)
            out[os.path.relpath(p, root)] = hashlib.sha1(open(p, "rb").read()).hexdigest()
    return out


def build(spec, out, idx):
    r = subprocess.run([sys.executable, OP, "build", spec, out, "--index-from", idx], capture_output=True, text=True, cwd=WS)
    if r.returncode != 0:
        raise AssertionError(r.stdout[-2000:] + r.stderr[-1000:])
    return r.stdout


class LocationCache(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src, cls.idx = source()
        if src is None:
            raise unittest.SkipTest("needs a built island (build/ls_test or build/l1c_island)")
        shutil.rmtree(TMP, ignore_errors=True)
        os.makedirs(TMP)
        spec = json.load(open(src, encoding="utf-8"))
        for i, o in enumerate(spec["objects"]):
            if i % 2:
                o["location"] = "fs_second"            # two locations: island_props + fs_second
        cls.spec = os.path.join(TMP, "spec.json")
        json.dump(spec, open(cls.spec, "w"), indent=1)
        moved = copy.deepcopy(spec)
        moved["objects"][1]["pos"][0] += 3.0          # one prop of fs_second moves 3 m
        cls.moved = os.path.join(TMP, "moved.json")
        json.dump(moved, open(cls.moved, "w"), indent=1)

    def test_cache(self):
        out = os.path.join(TMP, "a", "stage")
        build(self.spec, out, self.idx)
        first = tree(out)
        log = build(self.spec, out, self.idx)
        self.assertEqual(log.count("location cache"), 2, "both locations from the cache")
        self.assertEqual(tree(out), first, "byte-identical to the cold build")
        log = build(self.moved, out, self.idx)
        self.assertEqual(log.count("location cache"), 1, "a moved prop rebuilds its own location only")
        cold = os.path.join(TMP, "b", "stage")
        build(self.moved, cold, self.idx)
        self.assertEqual(tree(out), tree(cold), "the cached + rebuilt result equals a cold build of the moved spec")
        self.assertEqual(open(os.path.join(TMP, "a", "island_props_cutouts.json")).read(),
                         open(os.path.join(TMP, "b", "island_props_cutouts.json")).read(), "navmesh cutouts too")


if __name__ == "__main__":
    unittest.main()
