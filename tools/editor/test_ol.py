"""OL tests: the w-objects kind files (docs/work-plans/editor-push-2026-10-22.md OL) read well in the Inspector.
From workspace/:  python -m unittest tools.editor.test_ol -v

- every row the Inspector shows by default (not advanced, not hidden) has a label; no label is the raw property name;
- `show_if` names properties of the same kind (or common ones) and, for an enum / bool, values that property can take;
- light spot rows only for spot lights, an edit's rows only for their op, the building clone recipe behind Advanced;
- a tooltip with a technical part has a player sentence first ("<sentence>\\n\\n<technical>"), each part non-empty.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jc3proj  # noqa: E402

KINDS = ["prop", "static", "building", "plant", "light", "decal", "effect", "speaker", "ao_volume", "occluder", "edit", "landmark"]
SEP = "\n\n"


class KindFiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = jc3proj.load_schema()
        cls.common = {p["name"] for p in cls.schema["common"]}

    def props(self, kind):
        return self.schema["kinds"][kind]["props"]

    def test_labels(self):
        for kind in KINDS:
            for p in self.props(kind):
                if p.get("advanced") or p.get("hidden"):
                    continue
                with self.subTest(kind=kind, prop=p["name"]):
                    self.assertTrue(str(p.get("label", "")).strip(), "no label")
                    self.assertNotEqual(p["label"], p["name"], "the label is the raw name")
                    self.assertNotIn("_", p["label"])

    def test_show_if_keys_and_values(self):
        for kind in KINDS:
            own = {p["name"]: p for p in self.props(kind)}
            for p in self.props(kind):
                for key, want in (p.get("show_if") or {}).items():
                    with self.subTest(kind=kind, prop=p["name"], key=key):
                        self.assertTrue(key in own or key in self.common, "show_if names an unknown property")
                        d = own.get(key, {})
                        wants = want if isinstance(want, list) else [want]
                        if d.get("type") == "enum":
                            values = {o["value"] for o in d.get("options", [])}
                            self.assertTrue(set(wants) <= values, "%s not among %s" % (wants, sorted(map(str, values))))
                        if d.get("type") == "bool":
                            self.assertTrue(all(isinstance(w, bool) for w in wants))

    def test_relevant_rows_only(self):
        light = {p["name"]: p for p in self.props("light")}
        for n in ("spot_angle", "spot_inner_angle", "pitch"):
            self.assertEqual(light[n].get("show_if"), {"spot": True}, n)
        edit = {p["name"]: p for p in self.props("edit")}
        for n in ("offset", "position", "world", "turn"):
            self.assertEqual(edit[n]["show_if"], {"op": "move"}, n)
        self.assertEqual(edit["values"]["show_if"], {"op": "set"})
        self.assertEqual(edit["restore"]["show_if"], {"op": "restore"})
        building = {p["name"]: p for p in self.props("building")}
        for n in ("boxes", "match", "src_axis", "ground_y", "margin", "blend", "clear"):
            self.assertTrue(building[n].get("advanced"), n)
        self.assertFalse(building["source"].get("advanced"), "which building it copies stays in view")

    def test_named_rows(self):
        prop = {p["name"]: p for p in self.props("prop")}
        self.assertEqual((prop["asset"]["label"], prop["ground"]["label"], prop["cut"]["label"], prop["health"]["label"]),
                         ("Model", "Snap to ground", "Cut AI navmesh", "Health"))
        self.assertEqual(prop["mass"].get("unit"), "kg")

    def test_tooltips_player_first(self):
        for kind in KINDS:
            for p in self.props(kind):
                t = p.get("tooltip", "")
                if SEP in t:
                    with self.subTest(kind=kind, prop=p["name"]):
                        first, rest = t.split(SEP, 1)
                        self.assertTrue(first.strip() and rest.strip())
                        self.assertLess(len(first), 160, "the player sentence is short")


if __name__ == "__main__":
    unittest.main()
