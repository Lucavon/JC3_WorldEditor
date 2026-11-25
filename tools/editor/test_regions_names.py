"""The regions step's props.names / props.center (E3: the Europe map's regions, provinces and settlements carry per-language names and a
label point). Absent props must leave every spec as it was (existing projects build byte-identical).

python -m unittest tools.editor.test_regions_names    (from workspace/)
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, os.path.join(WS, "tools"))
sys.path.insert(0, HERE)
import jc3proj as jp  # noqa: E402
import region_place as rp  # noqa: E402
from steps import regions as step  # noqa: E402

LOOP = [[0, 0, 0], [100, 0, 0], [100, 0, 100], [0, 0, 100]]


class N:
    def qualify(self, n):
        return "ns_" + n

    def tag(self, f, role, legacy=None):
        return "ns/%s/%s" % (f["id"], role)


class B:
    def __init__(self, ents):
        self.ents = ents
        self.loc = {}
        self.d = lambda *a: os.path.join(tempfile.gettempdir(), "nonexistent_regions_names", *a)

    def of(self, *kinds):
        return [e for e in self.ents if e["kind"] in kinds]


def ent(kind, props, pos=(0, 0, 0), yaw=0.0):
    return {"kind": kind, "id": kind[0] + "1", "name": kind.capitalize(), "world": jp.Frame(pos, yaw), "props": props}


NAMES = {"en": "Paris", "fr": "Paris", "de": "Paris", "ja": "パリ", "ar": "باريس"}


class Names(unittest.TestCase):
    def test_absent_is_none(self):
        self.assertIsNone(step.names_of(ent("region", {"label": "R"})))
        self.assertIsNone(step.names_of(ent("region", {"label": "R", "names": {}})))

    def test_dict_and_list(self):
        self.assertEqual(step.names_of(ent("region", {"names": NAMES})), NAMES)
        texts = ["t%d" % i for i in range(len(rp.LANGS))]
        self.assertEqual(step.names_of(ent("region", {"names": texts})), texts)
        self.assertEqual(rp.texts11(NAMES)[rp.LANGS.index("ja")], "パリ")
        self.assertEqual(rp.texts11(NAMES)[rp.LANGS.index("pl")], "Paris")           # a missing language = the "en" text

    def test_refused(self):
        for bad in ({"fr": "Paris"}, {"en": "P", "xx": "Q"}, {"en": ""}, ["a", "b"], 5):
            with self.assertRaises(step.StepError, msg=repr(bad)):
                step.names_of(ent("province", {"names": bad}))

    def test_province_spec(self):
        plain = step.province_spec(ent("province", {"label": "P"}), N(), LOOP)
        self.assertNotIn("names", plain)
        self.assertNotIn("center", plain)
        got = step.province_spec(ent("province", {"label": "P", "names": NAMES, "center": [40, 60]}), N(), LOOP)
        self.assertEqual((got["names"], got["center"]), (NAMES, [40, 60]))
        self.assertEqual({k: v for k, v in got.items() if k not in ("names", "center")}, plain)       # nothing else changes

    def test_own_province_of_a_region_is_not_touched(self):
        f = ent("region", {"label": "R", "province": "P", "province_label": "PL", "names": NAMES, "center": [1, 2]})
        got = step.province_spec(f, N(), LOOP)
        self.assertNotIn("names", got)
        self.assertNotIn("center", got)

    def test_settlement_specs(self):
        base = {"label": "Out", "points": LOOP, "type": 14}
        sets, _ = step.settlement_specs(B([ent("settlement", dict(base))]), N())
        self.assertNotIn("names", sets[0])
        sets, _ = step.settlement_specs(B([ent("settlement", dict(base, names=NAMES))]), N())
        self.assertEqual(sets[0]["names"], NAMES)


class Center(unittest.TestCase):
    def test_absent_is_none(self):
        self.assertIsNone(step.center_of(ent("region", {})))

    def test_world_frame(self):
        self.assertEqual(step.center_of(ent("province", {"center": [40, 60]})), [40, 60])
        self.assertEqual(step.center_of(ent("province", {"center": [40, 60]}, pos=(1000, 5, -2000))), [1040, -1940])
        f = ent("province", {"center": [40, 60]}, pos=(10, 0, 20), yaw=90.0)
        w = f["world"].point([40, 0, 60])
        self.assertEqual(step.center_of(f), [round(w[0], 2), round(w[2], 2)])

    def test_refused(self):
        for bad in ([1], [1, 2, 3], "x,y", 7):
            with self.assertRaises(step.StepError, msg=repr(bad)):
                step.center_of(ent("region", {"center": bad}))


if __name__ == "__main__":
    unittest.main()
