"""S3D-F: a prop whose only vanilla template is a hidden debris piece is made visible (objects_place.py). From workspace/:
    python -E -P tools/editor/test_hidden_template.py
Needs the vanilla game data (like test_slb.py); skipped without it. In the game (2026-11-16): the sandbag models sandbags_sandbag01 / 02 / 03,
used in vanilla only by the debris pieces of dlc2_harbor_01_fence (visible 0, debris 1), stood as objects with no model instance and no body: invisible."""
import os
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
for p in (os.path.join(WS, "tools", "re"), HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

M = "models/jc_environments/structures/military/sandbags/"


def _have_game():
    try:
        import live_ee  # noqa: F401
        return os.path.isdir(os.path.join(WS, "..", "archives_win64"))
    except Exception:
        return False


def _root_ints(dz, slot, names):
    """The int properties `names` of the bundle's top CRigidObject."""
    import rtpc
    from asset_bundles import sarc_entries
    from asset_catalog import hashlittle
    path = os.path.join(dz, "editor", "entities", "jc3mod_live", "slot_%04d.ee" % slot)
    with open(path, "rb") as f:
        d = f.read()
    for name, off, size in sarc_entries(d):
        if name.endswith(".epe"):
            top = rtpc.parse(d[off:off + size]).children[0]
            props = {k: v for k, t, v in top.props if t == 1}
            return {n: struct.unpack("<i", props[hashlittle(n.encode())])[0] for n in names}
    raise AssertionError("no .epe")


@unittest.skipUnless(_have_game(), "needs the vanilla game data")
class TestHiddenTemplate(unittest.TestCase):
    def build(self, slot, props):
        import live_ee
        dz = tempfile.mkdtemp(prefix="hidden_tpl_")
        res = live_ee.build(slot, props, dropzone=dz, work=os.path.join(dz, "work"))
        self.assertTrue(res["objects"])
        return dz

    def test_sandbags_are_visible(self):
        for i, lod in enumerate(("sandbags_sandbag01", "sandbags_sandbag02", "sandbags_sandbag03")):
            dz = self.build(60 + i, {"asset": M + lod + ".lod"})
            v = _root_ints(dz, 60 + i, ("visible", "debris"))
            self.assertEqual(v, {"visible": 1, "debris": 0}, lod)

    def test_the_spec_wins(self):
        dz = self.build(63, {"asset": M + "sandbags_sandbag01.lod", "visible": 0})
        self.assertEqual(_root_ints(dz, 63, ("visible",)), {"visible": 0})

    def test_a_visible_template_is_left_alone(self):
        dz = self.build(64, {"asset": M + "sandbags_sandbags_straight_top.lod"})
        self.assertEqual(_root_ints(dz, 64, ("visible", "debris")), {"visible": 1, "debris": 0})


if __name__ == "__main__":
    unittest.main()
