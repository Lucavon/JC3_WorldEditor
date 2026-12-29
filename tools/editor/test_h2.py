"""H2 tests: sculpt sync (docs/work-plans/editor-push-2026-10-22.md H2, docs/brush-design.md §3.7, "H2 as built").
From workspace/:  python -m unittest tools.editor.test_h2 -v
The build round trip (a copy of hm_island built once, then one interior stroke and one shore stroke, each rebuilt and planned;
~3 min) only with JC3_SLOW=1. Writes only build/h2_test/.

Covers: how every file a sculpt changes is brought into the running game (sync_plan rules: terrain patches = `reload terrain`,
horizon = `world horizon`, global heightfield = `world ghf`, water maps / PDA = restart, navmesh = re-stream); an interior
stroke rebuilds only the steps and LOD 9 patches under it within 30 s and needs no restart but the PDA; a stroke reaching the
shore lists the water maps as restart; build times are logged.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import sync_plan  # noqa: E402

TMP = os.path.join(WS, "build", "h2_test")
ISLAND = os.path.join(WS, "projects", "hm_island.jc3proj")
SLOW = os.environ.get("JC3_SLOW") == "1"
INTERIOR = (3, 4, 1792.0, 2304.0)       # tile and layer-local centre: 496 m from every entity / curve point, ground ~429 m
SHORE = (2, 1, 1357.0, 600.0)           # beside the islet road on 8 m ground: the bump reaches the waterline


def bump(tile, cx, cz, radius=150.0, height=20.0):
    i, j = tile
    c = np.arange(256) * 2.0
    X, Z = np.meshgrid(i * 512 + c, j * 512 + c)
    q = np.hypot(X - cx, Z - cz) / radius
    return (height * np.where(q < 1, (1 - q * q) ** 2, 0.0)).astype(np.float32)


class RuleTests(unittest.TestCase):
    def test_sculpt_outputs(self):
        want = {"terrain/jc3/patches/patch_09_11_43.streampatch": ("cmd", "reload terrain"),
                "textures/landscape/horizon_7.ddsc": ("cmd", "world horizon"),
                "terrain/global_heightfield.rawc": ("cmd", "world ghf"),
                "terrain/water_gerstner_mod.rawc": ("dll", "world water"),
                "terrain/nv_water_cull_mask.rawc": ("dll", "world water"),
                "textures/water/water_mod.ddsc": ("dll", "world water"),
                "textures/ui/zoom3/162.ddsc": ("later", None),
                "ai/tiles/11_43.navmeshc": ("navtile", None),     # LT-6R: `navreload` when the DLL has it, else manual (plan)
                "locations/world_locations/jc3mod_island/island_house_a.nl": ("location", None)}
        for path, (kind, detail) in want.items():
            with self.subTest(path=path):
                k, d, _ = sync_plan.classify(path)
                self.assertEqual(k, kind)
                if detail:
                    self.assertEqual(d, detail)


class SculptPlanTests(unittest.TestCase):
    def test_sculpt_only_plan_is_live(self):
        """What an open-country stroke changes (patches, horizon, heightfield, PDA tiles, navmesh, landmarks): live commands (the
        landmarks reload live since g-dll), the PDA as a note for the next start, no restart (no prompt after a sculpt Sync)."""
        from test_l1c import make_build
        files = ["terrain/jc3/patches/patch_09_11_43.streampatch", "textures/landscape/horizon_7.ddsc",
                 "terrain/global_heightfield.rawc", "textures/ui/zoom3/162.ddsc", "textures/ui/world_map.ddsc",
                 "ai/tiles/11_43.navmeshc", "global/landmarks_gen.blo"]
        base = os.path.join(TMP, "plan")
        shutil.rmtree(base, ignore_errors=True)
        o = make_build(os.path.join(base, "old"), {f: b"1" for f in files})
        n = make_build(os.path.join(base, "new"), {f: b"2" for f in files})
        doc = sync_plan.plan(o, n)
        self.assertEqual([c["cmd"] for c in doc["commands"]], ["reload locations global/landmarks_gen", "world locreset",
                                                               "reload terrain", "world vegx 4", "world horizon", "world ghf"])
        self.assertEqual(doc["restart"], [])
        self.assertTrue(doc["live"])
        self.assertEqual(doc["later"], ["textures/ui/world_map.ddsc", "textures/ui/zoom3/162.ddsc"])
        self.assertEqual([m["path"] for m in doc["manual"]], ["ai/tiles/11_43.navmeshc"])

    def test_restream_needs_no_vegx(self):
        """A DLL with `lt restream`: the changed patches are re-streamed and NO `world vegx 4` follows (the restream cascade rebuilds those cells, vegetation too); without it
        `reload terrain` keeps its `world vegx 4` (F9 does not rebuild the vegetation)."""
        from test_l1c import make_build
        files = ["terrain/jc3/patches/patch_09_11_43.streampatch", "terrain/jc3/patches/patch_10_05_21.streampatch", "textures/landscape/horizon_7.ddsc"]
        base = os.path.join(TMP, "plan_rs")
        shutil.rmtree(base, ignore_errors=True)
        o = make_build(os.path.join(base, "old"), {f: b"1" for f in files})
        n = make_build(os.path.join(base, "new"), {f: b"2" for f in files})
        try:
            sync_plan.RESTREAM_PROBE = lambda: True
            cmds = [c["cmd"] for c in sync_plan.plan(o, n)["commands"]]
            self.assertEqual(cmds, ["lt restream 9 11 43 10 5 21", "world horizon"], "restream, and no vegx after it")
            sync_plan.RESTREAM_PROBE = lambda: False
            cmds = [c["cmd"] for c in sync_plan.plan(o, n)["commands"]]
            self.assertEqual(cmds, ["reload terrain", "world vegx 4", "world horizon"], "an old DLL: reload terrain, and its vegx")
        finally:
            sync_plan.RESTREAM_PROBE = None


def build(proj, out):
    t0 = time.time()
    r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "build", proj, "--out", out], capture_output=True,
                       text=True, cwd=WS)
    if r.returncode != 0:
        raise AssertionError(r.stdout[-2000:] + r.stderr[-1000:])
    ran = re.search(r"ran: (.*)", r.stdout)
    gen = [int(m) for m in re.findall(r"(\d+) generated", open(os.path.join(out, "work", "terrain", "gen_0.log"),
                                                                   encoding="utf-8", errors="replace").read())]
    return time.time() - t0, (ran.group(1).split(", ") if ran else []), gen


@unittest.skipUnless(SLOW, "build round trip: set JC3_SLOW=1")
class SyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)
        os.makedirs(TMP)
        cls.proj = os.path.join(TMP, "hm_island.jc3proj")
        shutil.copytree(ISLAND, cls.proj)
        cls.sd = os.path.join(cls.proj, "layers", "island", "sculpt")
        os.makedirs(cls.sd)
        cls.out = os.path.join(TMP, "out")
        cls.first = build(cls.proj, cls.out)
        cls.log = []

    def snapshot(self, tag):
        d = os.path.join(TMP, "prev_" + tag)
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(os.path.join(self.out, "out"), os.path.join(d, "out"))
        shutil.copy(os.path.join(self.out, "manifest.json"), d)
        return d

    def stroke(self, tag, where):
        prev = self.snapshot(tag)
        i, j, cx, cz = where
        np.save(os.path.join(self.sd, "%d_%d.npy" % (i, j)), bump((i, j), cx, cz))
        secs, ran, gen = build(self.proj, self.out)
        doc = sync_plan.plan(prev, self.out)
        with open(os.path.join(TMP, "times.txt"), "a") as f:
            f.write("%s: %.1f s, ran %s, LOD 9 generated %s, commands %s, restart %s\n" % (
                tag, secs, ran, gen, [c["cmd"] for c in doc["commands"]], sorted({r["path"] for r in doc["restart"]})))
        return secs, ran, gen, doc

    def test_1_interior_stroke(self):
        secs, ran, gen, doc = self.stroke("interior", INTERIOR)
        self.assertLessEqual(set(ran), {"buildings", "heightmap", "terrain", "maps", "pda", "navmesh"})
        self.assertEqual(gen[0], 1, "one LOD 9 patch under the stroke")
        self.assertEqual([c["cmd"] for c in doc["commands"]], ["reload terrain", "world vegx 4", "world horizon", "world ghf"])
        self.assertEqual(doc["restart"], [])                                       # the PDA tiles wait for the next start
        self.assertTrue(doc["live"])
        self.assertTrue(any(p.startswith("textures/ui/") for p in doc["later"]))
        self.assertLessEqual(secs, 30.0 + 10.0, "the build of a stroke (the Python start and the plan on top)")

    def test_2_shore_stroke(self):
        secs, ran, gen, doc = self.stroke("shore", SHORE)
        waves = {r["path"] for r in doc["restart"]} | {p for c in doc["commands"] if c["cmd"] == "world water" for p in c["why"]}
        self.assertTrue({"terrain/water_gerstner_mod.rawc", "textures/water/water_mod.ddsc"} & waves, waves)
        self.assertIn("reload terrain", [c["cmd"] for c in doc["commands"]])


if __name__ == "__main__":
    unittest.main()
