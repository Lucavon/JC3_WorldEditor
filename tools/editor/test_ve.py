"""Offline tests for VE / PK (edits of vanilla objects made in the editor). From workspace/:
python -m unittest tools.editor.test_ve

The editor (godot/editor/core/vanilla_edits.gd) turns a pick into an `edit` entity: op move with position = the object's origin,
`linked: true` + expect_class for objects, expect_model + expect_position for statics. Here those entities, exactly as the editor
writes them, go through the builder (steps/base_edits.edit_json + the merger's reader) and a real merge against vanilla
(tools/modmerge/test_m5's stand-in root under build/m5/test_root): applied, not orphaned, and the prefab / building moves or
goes as a whole. If the Godot suite ran (tests/run_pk_tests.gd writes build/pk_test/editor_edits.json), its props must equal
the fixtures below, so the two sides cannot drift apart.
"""
import json
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools"))
from steps import base_edits  # noqa: E402
from modmerge import base_edit  # noqa: E402
from modmerge import test_m5 as m5  # noqa: E402
import vanilla_index as vx  # noqa: E402

HOUSE = m5.HOUSE
LAMP = 0x22C44C0A93ED          # the farm street lamp's mesh_full (a prefab of 11 parts)
EXPORT = os.path.join(WS, "build", "pk_test", "editor_edits.json")


def lamp_edit(origin, moved=None):
    """The edit entity the editor makes when the lamp is picked (a no-op: offset 0), then with the user's new position."""
    at = [round(v, 3) for v in origin]
    e = {"name": "edit_streetlight_rural_a", "pos": at, "target": "%s:%012x" % (HOUSE, LAMP), "op": "move",
         "offset": [0.0, 0.0, 0.0], "linked": True, "expect_class": "CRigidObject"}
    if moved:
        del e["offset"]
        e["position"] = [round(v, 3) for v in moved]
    return e


def wall_edit(rec, op="move"):
    at = [round(v, 3) for v in rec["pos"]]
    e = {"name": "edit_rural_wall_c_8m", "pos": at, "target": rec["target"], "op": op, "offset": [0.0, 0.0, 0.0],
         "expect_model": os.path.basename(rec["model"]), "expect_position": at}
    if op != "move":
        del e["offset"]
    return e


class TestEditorEdits(m5.Root):
    def entity(self, props, i=0):
        return {"props": props, "name": props["name"], "id": "ent_ve%010d" % i}

    def file(self, props_list):
        doc = {"format": "jc3-base-edit", "version": 1, "edits": [base_edits.edit_json(self.entity(p, i)) for i, p in
                                                                    enumerate(props_list)]}
        raw = json.dumps(doc).encode()
        base_edit.parse(raw, "ve")                     # what the build step and the merger read
        return doc["edits"]

    def vanilla_blo(self):
        v = self.v.read(HOUSE + ".nl")
        return m5.rtpc.parse([b for n, b, _ in m5.ad_sarc.decode_bundle(v)[1] if n.endswith(".blo")][0])

    def test_object_edit_as_made_by_the_editor(self):
        vr = self.vanilla_blo()
        vi = base_edit.index(vr)
        origin = m5.pos(vi[LAMP][0]).tolist()
        # as picked: offset 0, a true no-op: the merged bundle is vanilla's, byte for byte
        edits = self.file([lamp_edit(origin)])
        self.assertEqual(edits[0]["expect"], {"class": "CRigidObject"})
        self.assertTrue(edits[0]["linked"])
        self.edits("e", edits)
        self.profile("p", ["e"])
        r = self.merge()
        self.assertFalse([x for x in r["edits"] if x["status"] in ("orphaned", "lost")], r["edits"][:2])
        p = os.path.join(self.lay.staging("p"), *(HOUSE + ".nl").split("/"))
        if os.path.exists(p):
            self.assertEqual(self.staged(HOUSE + ".nl"), self.v.read(HOUSE + ".nl"), "a fresh edit changes no byte")
        # the user moved it 10 m east in the Inspector: the whole prefab follows
        moved = [origin[0] + 10.0, origin[1], origin[2]]
        self.edits("e", self.file([lamp_edit(origin, moved)]))
        r = self.merge()
        mr = base_edit.index(m5.rtpc.parse([b for n, b, _ in m5.ad_sarc.decode_bundle(self.staged(HOUSE + ".nl"))[1]
                                            if n.endswith(".blo")][0]))
        np.testing.assert_allclose(m5.pos(mr[LAMP][0]) - m5.pos(vi[LAMP][0]), [10, 0, 0], atol=2e-3)
        linked = {base_edit.oid_of(n) for n in base_edit.linked_nodes(vr, vi[LAMP][0])}
        self.assertGreaterEqual(len(linked), 3)
        for k in linked:
            np.testing.assert_allclose(m5.pos(mr[k][0]) - m5.pos(vi[k][0]), [10, 0, 0], atol=2e-3)
        self.assertTrue(all(x["status"] == "applied" for x in r["edits"]), [x["status"] for x in r["edits"]])

    def test_static_edit_as_made_by_the_editor(self):
        if not os.path.exists(os.path.join(vx.OUT, "manifest.json")):
            self.skipTest("no vanilla index (python tools/editor/vanilla_index.py tiles)")
        rec = vx.find("%s:mdicfl:0" % HOUSE)
        self.assertIsNotNone(rec)
        edits = self.file([wall_edit(rec, "delete")])
        self.assertEqual(set(edits[0]["expect"]), {"model", "position"})
        fresh = self.file([wall_edit(rec)])                  # as picked: move by 0
        self.edits("e", fresh)
        self.profile("p", ["e"])
        self.merge()
        for ext in (".nl", ".fl"):
            p = os.path.join(self.lay.staging("p"), *(HOUSE + ext).split("/"))
            if os.path.exists(p):
                self.assertEqual(self.staged(HOUSE + ext), self.v.read(HOUSE + ext), "a fresh static edit changes no byte (%s)" % ext)
        self.edits("e", edits)
        self.profile("p", ["e"])
        r = self.merge()
        st = [x["status"] for x in r["edits"]]
        self.assertTrue(st and all(s == "applied" for s in st), r["edits"][:2])
        # a wrong guard (another model) orphans it instead of deleting the wrong building
        bad = wall_edit(rec, "delete")
        bad["expect_model"] = "something_else.lod"
        self.edits("e", self.file([bad]))
        r = self.merge()
        self.assertTrue(all(x["status"] == "orphaned" for x in r["edits"]), [x["status"] for x in r["edits"]])


class TestSameAsTheEditor(unittest.TestCase):
    def test_export_matches_fixtures(self):
        if not os.path.exists(EXPORT):
            self.skipTest("run godot tests/run_pk_tests.gd first (writes %s)" % EXPORT)
        with open(EXPORT, encoding="utf-8") as fh:
            got = json.load(fh)
        want_keys = set(lamp_edit([0, 0, 0]))
        lamp = got["object"]
        self.assertEqual(set(lamp) - {"name"}, want_keys - {"name"})
        self.assertEqual((lamp["op"], lamp["linked"], lamp["expect_class"]), ("move", True, "CRigidObject"))
        self.assertEqual(lamp["offset"], [0, 0, 0])
        if "static" in got:
            st = got["static"]
            self.assertEqual(set(st) - {"name"}, set(wall_edit({"pos": [0, 0, 0], "target": "", "model": ""})) - {"name"})
            self.assertNotIn("linked", st)
            self.assertTrue(":mdic" in st["target"])


if __name__ == "__main__":
    unittest.main()
