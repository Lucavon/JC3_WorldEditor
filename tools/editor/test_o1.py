"""Offline tests for O1 (prop physics / flags, light properties, collision surface, prop name_hash).
From workspace/:  python -m unittest tools.editor.test_o1

Needs build/assets.db (the writers read vanilla templates); no game, no dropzone.
"""
import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import jc3proj  # noqa: E402
import objects_place as op  # noqa: E402
import pfxc  # noqa: E402
import rtpc  # noqa: E402


def f32(n, key):
    return struct.unpack("<f", n.get(op.H(key)))[0]


def i32(n, key):
    return struct.unpack("<i", n.get(op.H(key)))[0]


class SchemaAgreement(unittest.TestCase):
    """The schema's prop / light properties are the writer's spec keys, and the preset options are the writer's presets."""

    @classmethod
    def setUpClass(cls):
        cls.kinds = jc3proj.load_schema()["kinds"]

    def names(self, kind):
        return {p["name"] for p in self.kinds[kind]["props"]}

    def test_prop_keys_in_schema(self):
        self.assertFalse(set(op.PROP_KEYS) - self.names("prop"))

    def test_presets_in_schema(self):
        d = next(p for p in self.kinds["prop"]["props"] if p["name"] == "preset")
        self.assertEqual({o["value"] for o in d["options"]} - {"default"}, set(op.PROP_PRESETS))

    def test_preset_values_are_known_keys(self):
        for name, p in op.PROP_PRESETS.items():
            self.assertFalse(set(p) - set(op.PROP_KEYS), name)

    def test_light_keys_in_schema(self):
        self.assertFalse(set(op.LIGHT_DEFAULTS) - self.names("light")
                         - {"color", "spot", "shadow", "yaw", "volumetric", "ground"})

    def test_light_defaults_are_schema_defaults(self):
        key = {"fade_in": "fade_in"}
        for p in self.kinds["light"]["props"]:
            if "default" in p and p["name"] in op.LIGHT_DEFAULTS and p["name"] not in ("volumetric_mode", "pitch"):
                self.assertEqual(p["default"], op.LIGHT_DEFAULTS[key.get(p["name"], p["name"])], p["name"])


class Surface(unittest.TestCase):
    def test_set_surface(self):
        from asset_closure import Store
        t = Store(op.DB).read(op.HULL_TEMPLATE)[2]
        self.assertEqual(pfxc.set_surface(t), t)
        o = pfxc.set_surface(t, 0.7, 0.2, 1)
        self.assertEqual(len(o), len(t))
        m = pfxc.material(pfxc.split(o)[1])[1]
        half = lambda b: struct.unpack("<f", b"\0\0" + b)[0]
        self.assertAlmostEqual(half(m[10:12]), 0.7, 2)
        self.assertAlmostEqual(half(m[12:14]), 0.7, 2)
        self.assertAlmostEqual(half(m[14:16]), 0.2, 2)


class Lights(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from asset_closure import Store
        cls.st = Store(op.DB)

    def test_defaults_match_the_template_the_old_writer_copied(self):
        """O1 writes every field explicitly; with defaults the bytes equal what the template's values gave before."""
        lamp = op.find_templates(self.st, op.LIGHT_TEMPLATE[0])[0][2]
        src = next(c for c in lamp.children if c.get(op.NAME) == op.LIGHT_TEMPLATE[1])
        n, _ = op.make_light(self.st, {})
        same = ("near_cap", "priority", "specular_multiplier", "volume_intensity", "fade_out_duration", "duration",
                "2EDC1454", "08B484C3", "D43E40DF")
        for k in same:
            h = int(k, 16) if k in ("2EDC1454", "08B484C3", "D43E40DF") else op.H(k)
            self.assertEqual(n.get(h), src.get(h), k)

    def test_overrides(self):
        n, _ = op.make_light(self.st, {"spot_angle": 60, "cull_distance": 200, "on_during_daytime": 1, "volumetric_mode": 2,
                                       "priority": 10, "rtpc": {"2EDC1454": 0.5}})
        self.assertEqual(f32(n, "spot_angle"), 60.0)
        self.assertEqual(f32(n, "cull_distance"), 200.0)
        self.assertEqual(i32(n, "on_during_daytime"), 1)
        self.assertEqual(i32(n, "volumetric_mode"), 2)
        self.assertEqual(i32(n, "priority"), 10)
        self.assertEqual(struct.unpack("<f", n.get(0x2EDC1454))[0], 0.5)

    def test_legacy_volumetric_bool(self):
        self.assertEqual(i32(op.make_light(self.st, {"volumetric": True})[0], "volumetric_mode"), 1)
        self.assertEqual(i32(op.make_light(self.st, {})[0], "volumetric_mode"), 0)


class PropSettings(unittest.TestCase):
    def test_preset_then_explicit(self):
        s = op.prop_settings({"preset": "dynamic", "mass": 100, "collision_enabled": 0})
        self.assertEqual((s["type"], s["mass"], s["collision_enabled"]), ("dynamic", 100, 0))

    def test_absent_means_template(self):
        self.assertEqual(op.prop_settings({"asset": "x.lod", "pos": [0, 0, 0]}), {})
        self.assertEqual(op.prop_settings({"preset": "default"}), {})

    def test_unknown_preset(self):
        with self.assertRaises(SystemExit):
            op.prop_settings({"preset": "bouncy"})

    def test_apply(self):
        from asset_closure import Store
        st = Store(op.DB)
        _, _, tpl = op.generic_template(st)
        n = op.copy_node(tpl)
        w = op.apply_prop_settings(n, [n], dict(op.prop_settings({"preset": "dynamic", "grappling_mode": "ungrappable"}),
                                                              rtpc={"4589F9D7": 0.6}))
        self.assertEqual(w, [])
        self.assertEqual(i32(n, "type"), 3)
        self.assertEqual(i32(n, "grappling_mode"), 2)
        self.assertEqual(struct.unpack("<f", n.get(0x4589F9D7))[0], struct.unpack("<f", struct.pack("<f", 0.6))[0])
        sp = next(c for c in n.children if c.get(op.CLASS) == b"SPhysicsParams")
        self.assertEqual(f32(sp, "mass"), 30.0)
        self.assertEqual(i32(sp, "override_mass"), 1)

    def test_unknown_raw_property_refused(self):
        from asset_closure import Store
        n = op.copy_node(op.generic_template(Store(op.DB))[2])
        with self.assertRaises(SystemExit):
            op.set_value(n, "no_such_property", 1)


if __name__ == "__main__":
    unittest.main()
