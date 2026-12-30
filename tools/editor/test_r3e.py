"""R3-e: the builder pre-check (tools/editor/precheck.py, build.py check / build). Run: python tools/editor/test_r3e.py
Uses hm_island with an overlay of extra entities (never saved) and a copy of it under build/r3e for the refused build."""
import copy
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import precheck  # noqa: E402

PROJ = os.path.join(WS, "projects", "hm_island.jc3proj")
LAYER = "lyr_e5baced1cc46"
REGION = "ent_0a9ee7d99d66"


def base_entities():
    return json.load(open(os.path.join(PROJ, "layers", "island", "entities.json"), encoding="utf-8"))["entities"]


def ent(i, kind, name, parent, pos, yaw=0, **props):
    return {"id": i, "kind": kind, "name": name, "parent": parent, "pos": pos, "yaw": yaw, "props": props}


def square(s):
    return [[0, 0, 0], [s, 0, 0], [s, 0, s], [0, 0, s]]


def dense(corners, step=200.0):
    """A closed outline through the corners with points at most `step` m apart (the editor draws borders that way)."""
    out = []
    for (ax, az), (bx, bz) in zip(corners, corners[1:] + corners[:1]):
        n = max(1, int(-(-max(abs(bx - ax), abs(bz - az)) // step)))
        out += [[ax + (bx - ax) * k / n, 0, az + (bz - az) * k / n] for k in range(n)]
    return out


def broken():
    ents = base_entities()
    ents += [
        # a settlement far outside the region's province (its centre is in no province)
        ent("ent_r3e_far", "settlement", "far_town", LAYER, [12000, 0, 12000], label="Far", type=13, points=square(100)),
        # a chaos prop in no settlement
        ent("ent_r3e_chaos", "prop", "lonely_tank", LAYER, [2300, 0, 600], asset="models/x.modelc", chaos={"type": "FUEL_TANK", "required": True}),
        # a water box turned 45 degrees (the engine keeps water boxes axis-aligned)
        ent("ent_r3e_wb", "water_box", "tilted_pond", LAYER, [2200, 10, 500], yaw=45, size=[40, 40], depth=5),
    ]
    return {LAYER: ents}


class PreCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clean = precheck.check_project(PROJ)
        cls.bad = precheck.check_project(PROJ, broken())

    def rules(self, res):
        return {(i["rule"], i["entity"]) for i in res["issues"]}

    def test_clean_project_has_no_error(self):
        self.assertTrue(self.clean["ok"], [i for i in self.clean["issues"] if i["severity"] == "error"])

    def test_pre_checkable_rules_found_with_their_entities(self):
        r = self.rules(self.bad)
        self.assertIn(("settlement.outside_provinces", "ent_r3e_far"), r)
        self.assertIn(("chaos.outside_settlement", "ent_r3e_chaos"), r)
        self.assertIn(("water_box.yaw_steps", "ent_r3e_wb"), r)
        self.assertFalse(self.bad["ok"])

    def test_same_rule_ids_as_the_editor(self):
        # the editor's own (warning) checks use these ids: the builder's error wins the de-duplication there
        gd = open(os.path.join(WS, "godot", "editor", "ui", "inspector", "section_rules.gd"), encoding="utf-8").read()
        for rid in ("settlement.no_chaos", "settlement.too_many_chaos", "chaos.outside_settlement", "settlement.uncounted_chaos",
                    "settlement.no_required_chaos", "chaos.not_destructible"):
            self.assertIn('"%s"' % rid, gd)
            self.assertTrue(any(p[1] == rid for p in precheck.RULES), rid)

    def test_restart_points_count_for_their_province(self):
        # R3-f in-game check 2026-10-30: the pre-check ran the region check before adding the restart points, so every province
        # was "without a restart point"; a province drawn round hm_island's beach start (restart point inside) has none
        ents = [dict(e) for e in base_entities()]
        ents.append(ent("ent_r3e_prov", "province", "start_prov", REGION, [0, 0, 0], label="P",
                        points=dense([[1868, 240], [2738, 240], [2738, 1346], [1868, 1346]])))
        res = precheck.check_project(PROJ, {LAYER: ents})
        self.assertNotIn(("province.no_restart_point", "ent_r3e_prov"), self.rules(res))
        far = ents + [ent("ent_r3e_prov2", "province", "far_prov", REGION, [0, 0, 0], label="Q",
                          points=dense([[3000, 240], [3400, 240], [3400, 640], [3000, 640]]))]
        self.assertIn(("province.no_restart_point", "ent_r3e_prov2"), self.rules(precheck.check_project(PROJ, {LAYER: far})))

    def test_chaos_model_that_cannot_be_destroyed(self):
        # R3-f in-game check: Add chaos objects made rocks chaos objects and the build failed mid-way; now a pre-check error
        from steps import props
        cat = os.path.join(WS, "build", "r3e", "catalogue.json")
        os.makedirs(os.path.dirname(cat), exist_ok=True)
        json.dump({"kinds": {"models": [{"v": "models/rock.lod", "dmg": 0}, {"v": "models/crate.lod", "dmg": 3},
                                        {"v": "models/old.lod"}]}}, open(cat, "w"))
        opts = json.load(open(os.path.join(HERE, "schema", "options", "chaos_types.json"), encoding="utf-8"))["options"]
        whole = next(o["model"] for o in opts if o["value"] == "SPHERE_TANK")
        self.assertIs(props.chaos_capable("models/rock.lod", cat), False)
        self.assertIs(props.chaos_capable("models/crate.lod", cat), True)
        self.assertIsNone(props.chaos_capable("models/old.lod", cat))       # a catalogue made before `dmg`: not known
        self.assertIsNone(props.chaos_capable("models/unknown.lod", cat))
        self.assertIs(props.chaos_capable(whole, cat), True)                # a whole vanilla chaos object's model
        if os.path.exists(props.CATALOGUE):
            rock = "models/jc_environments/biome_global/rocks/rock_boulders/rock_boulder_03.lod"
            if props.chaos_capable(rock) is False:
                ents = base_entities() + [ent("ent_r3e_rock", "prop", "rock", LAYER, [2168, 0, 440], asset=rock,
                                              chaos={"type": "FUEL_TANK", "required": True})]
                r = self.rules(precheck.check_project(PROJ, {LAYER: ents}))
                self.assertIn(("chaos.not_destructible", "ent_r3e_rock"), r)

    def test_fast(self):
        self.assertLess(self.bad["seconds"], 5.0)

    def test_cli_json(self):
        p = os.path.join(WS, "build", "r3e", "overlay.json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        json.dump(broken(), open(p, "w", encoding="utf-8"))
        r = subprocess.run([sys.executable, "-X", "utf8", os.path.join(HERE, "build.py"), "check", PROJ, "--entities", p, "--json"],
                           capture_output=True, text=True, encoding="utf-8")
        res = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(r.returncode, 1)
        self.assertGreaterEqual(res["errors"], 2)                # (the chaos object outside every settlement is a warning)

    def test_refused_build_writes_nothing(self):
        d = os.path.join(WS, "build", "r3e", "proj.jc3proj")
        out = os.path.join(WS, "build", "r3e", "out")
        for x in (d, out):
            if os.path.isdir(x):
                shutil.rmtree(x)
        shutil.copytree(PROJ, d)
        f = os.path.join(d, "layers", "island", "entities.json")
        json.dump({"entities": broken()[LAYER]}, open(f, "w", encoding="utf-8"), indent=1)
        r = subprocess.run([sys.executable, "-X", "utf8", os.path.join(HERE, "build.py"), "build", d, "--out", out],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("BUILD REFUSED (pre-check, nothing written)", r.stderr + r.stdout)
        self.assertFalse(os.path.exists(out), "the refused build created its output folder")


if __name__ == "__main__":
    unittest.main()
