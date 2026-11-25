"""S2: the editor's road check (tools/editor/road_check.py, `build.py check-roads`) says what the build says.
From workspace/:  python -m unittest tools.editor.test_roadcheck -v

Fixture: a scratch copy of projects/tb_loop.jc3proj (a looping road on the island plus a spur) built into build/road_check_test/.
  - the project as it is: the build passes and the check lists nothing;
  - a second road laid across the loop at another height without a junction: the REAL build (steps buildings + heightmap) fails
    with rules FLAT and WIDTH, and the check lists exactly those error messages, with the failing stretches, the control-point
    segments they lie on and the nodes attached to them (also on the crossing road, as a copy that is not counted twice);
  - a junction point 500 m from its target (r6_track.resolve refuses it), an open rail (steps/tracks refuses it): listed too;
  - unsaved edits: the same crossing given as `entities` over a project on disk that has none.
"""
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import road_check  # noqa: E402

TMP = os.path.join(WS, "build", "road_check_test")
PROJ = os.path.join(TMP, "proj.jc3proj")
OUT = os.path.join(TMP, "out")
ENT = os.path.join(PROJ, "layers", "island", "entities.json")


def road(lyr, name, pts, **props):
    p = {"segments": 2, "closed": False, "terrain": "graded", "preset": "Asphalt 2 Lanes", "shoulder": 8.0, "points": pts}
    p.update(props)
    return {"id": "ent_t_" + name, "kind": "road", "name": name, "parent": lyr, "pos": [0, 0, 0], "yaw": 0, "props": p}


def write(entities):
    json.dump({"entities": entities}, open(ENT, "w"))


def build():
    r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "build", PROJ, "--out", OUT, "--only", "buildings,heightmap",
                        "--no-lint"], capture_output=True, text=True, cwd=WS)
    return r.returncode, r.stdout + r.stderr


def build_errors(text):
    """The ERROR lines of the build's failure report (the road_rules.py block)."""
    return {l.split("ERROR: ", 1)[1].strip() for l in text.splitlines() if "ERROR: " in l and "@issue" not in l}


class RoadCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)
        shutil.copytree(os.path.join(WS, "projects", "tb_loop.jc3proj"), PROJ)
        pj = json.load(open(os.path.join(PROJ, "project.json")))
        pj["build"]["out"] = OUT.replace("\\", "/")
        json.dump(pj, open(os.path.join(PROJ, "project.json"), "w"))
        cls.base = json.load(open(ENT))["entities"]
        cls.lyr = cls.base[0]["parent"]
        cls.roads = [e for e in cls.base if e["kind"] == "road"]
        cls.cross = road(cls.lyr, "crossing", [[1500, 1060, 2048], [1550, 1060, 2048], [1650, 1060, 2048], [1700, 1060, 2048]])

    def test_1_clean_project_builds_and_lists_nothing(self):
        write(self.roads)
        rc, text = build()           # --only: the later steps are "never built", so the exit code is not the verdict
        self.assertIn("heightmap road_rules", text)
        self.assertNotIn("ROAD RULES FAILED", text)
        r = road_check.check_project(PROJ)
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["roads"], r["issues"]), (2, []))

    def test_2_crossing_without_junction_fails_the_build_and_the_check_says_the_same(self):
        write(self.roads + [self.cross])
        rc, text = build()
        self.assertNotEqual(rc, 0)
        self.assertIn("ROAD RULES FAILED", text)
        self.assertIn("rule FLAT", text)
        theirs = build_errors(text)
        self.assertEqual(len(theirs), 2, text)
        r = road_check.check_project(PROJ)            # the failed build left the ground (pads.npy): the same ground
        self.assertFalse(r["ok"])
        own = [i for i in r["issues"] if not i["also"]]
        self.assertEqual({i["msg"] for i in own}, theirs)
        self.assertEqual((r["errors"], r["warnings"]), (2, 0))
        self.assertEqual({i["rule"] for i in own}, {"FLAT", "WIDTH"})
        flat = next(i for i in own if i["rule"] == "FLAT")
        self.assertEqual(flat["name"], "road")
        self.assertTrue(flat["runs"] and all(len(run) >= 2 for run in flat["runs"]))
        self.assertTrue(set(flat["nodes"]) <= {2, 3, 4, 5, 6} and flat["nodes"], flat["nodes"])      # the loop's points near x 1593
        # the other line of the crossing is marked as well (a copy, not counted)
        other = [i for i in r["issues"] if i["also"] and i["name"] == "crossing" and i["rule"] == "FLAT"]
        self.assertEqual(len(other), 1)
        self.assertTrue(other[0]["nodes"] and set(other[0]["nodes"]) <= {1, 2}, other[0]["nodes"])
        # every stretch is where the build says the worst spot is
        x, z = flat["pos"]
        self.assertTrue(any(abs(p[0] - x) < 40 and abs(p[1] - z) < 40 for run in flat["runs"] for p in run))

    def test_3_unsaved_edits_are_checked(self):
        write(self.roads)                              # on disk: fine
        r = road_check.check_project(PROJ, {"entities": self.roads + [self.cross]})
        self.assertFalse(r["ok"])
        self.assertTrue(any(i["rule"] == "FLAT" for i in r["issues"]))
        self.assertTrue(road_check.check_project(PROJ)["ok"])

    def test_4_junction_too_far_is_a_network_error_on_its_node(self):
        spur = [dict(e, props=dict(e["props"], junctions=[{"at": "start", "to": {"road": "road", "point": 3}}]))
                if e["name"] == "road_2" else e for e in self.roads]
        r = road_check.check_project(PROJ, {"entities": spur})
        errs = [i for i in r["issues"] if i["severity"] == "error"]
        self.assertEqual(len(errs), 1, r)
        self.assertEqual((errs[0]["rule"], errs[0]["name"], errs[0]["nodes"]), ("NETWORK", "road_2", [0]))
        self.assertIn("a junction may move a point at most", errs[0]["msg"])

    def test_5_open_rail_is_refused_like_the_build_does(self):
        rail = {"id": "ent_t_rail", "kind": "rail", "name": "rail1", "parent": self.lyr, "pos": [0, 0, 0], "yaw": 0,
                "props": {"segments": 2, "closed": False, "shoulder": 8.0, "points": [[2000, 1024, 2000], [2100, 1024, 2000], [2100, 1024, 2100]]}}
        r = road_check.check_project(PROJ, {"entities": self.roads + [rail]})
        errs = [i for i in r["issues"] if i["severity"] == "error"]
        self.assertEqual([(i["rule"], i["kind"], i["nodes"]) for i in errs], [("RAIL", "rail", [0, 1, 2])])
        from steps import tracks
        self.assertEqual(errs[0]["msg"], tracks.rail_problem("rail1", rail["props"]))
        self.assertIsNone(tracks.rail_problem("ok", {"closed": True}))

    def test_6_cli_exit_code_and_json(self):
        write(self.roads + [self.cross])
        out = os.path.join(TMP, "r.json")
        r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "check-roads", PROJ, "--json", out],
                           capture_output=True, text=True, cwd=WS)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertFalse(json.load(open(out))["ok"])
        write(self.roads)
        r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "check-roads", PROJ], capture_output=True, text=True, cwd=WS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(json.loads(r.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
