"""Offline tests of R4 AI world objects (tools/re/ai_objects.py + the tracks step's ai_spec + the schema entries). From workspace/:
  python -m unittest tools.editor.test_r4 -v

Covers: every object is a copy of its vanilla template with only our fields changed, field ranges and refusals, the streamed
.nl + index row (AABB round the objects and radii), the global air-spline .bl (+ .toc, global index row), the patrol path /
action pair (ai_path = the path's object id), the step's entity -> spec mapping, schema entries with tooltips and vanilla refs.
"""
import json
import os
import shutil
import struct
import sys
import types
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, HERE)
import ai_objects as ao  # noqa: E402
import propfile  # noqa: E402
import r6_build as rb  # noqa: E402
import rtpc  # noqa: E402

TMP = os.path.join(WS, "build", "r4", "tmp")
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"


def spec(tag, **kw):
    base = os.path.join(TMP, tag + "_index")
    os.makedirs(os.path.join(base, os.path.dirname(INDEX)), exist_ok=True)
    with open(os.path.join(base, INDEX), "wb") as f:
        f.write(propfile.write_node({"values": {}, "children": {}}))
    s = {"ai_location": {"location": "locations/world_locations/r4test/%s_ai" % tag, "index": INDEX, "index_from": base},
         "air_location": {"location": "global/r4test_%s_air" % tag, "index": INDEX, "index_from": base}}
    s.update(kw)
    return s


def build(tag, **kw):
    out = os.path.join(TMP, tag)
    shutil.rmtree(out, ignore_errors=True)
    s = spec(tag, **kw)
    rep = ao.build_ai(s, out)
    return out, s, rep


def nodes_of(out, rel, bl=False):
    from asset_bundles import sarc_entries
    d = open(os.path.join(out, rel), "rb").read()
    for n, o, sz in sarc_entries(d):
        if n.endswith(".blo"):
            return rtpc.parse(d[o:o + sz]).children
    raise ValueError(rel)


def f32(n, h):
    return struct.unpack("<f", n.get(h))[0]


def i32(n, h):
    return struct.unpack("<i", n.get(h))[0]


class Zones(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out, cls.s, cls.rep = build("zones", zones=[
            {"name": "z1", "tag": "t z1", "pos": [-10000, 1030, 6000], "radius": 200, "height": 50, "type": "water",
             "no_traffic": False, "no_spawn": True, "traffic_scalar": 0.5, "enabled_from_start": False},
            {"name": "z2", "tag": "t z2", "pos": [-9000, 1030, 6500]}])

    def test_fields(self):
        ns = {n.get(rb.NAME): n for n in nodes_of(self.out, "locations/world_locations/r4test/zones_ai.nl")}
        z1, z2 = ns[b"z1"], ns[b"z2"]
        self.assertEqual((i32(z1, ao.ZONE_TYPE), f32(z1, ao.ZONE_RADIUS), f32(z1, ao.ZONE_HEIGHT)), (2, 200.0, 50.0))
        self.assertEqual((i32(z1, ao.NO_TRAFFIC), i32(z1, ao.NO_SPAWN), f32(z1, ao.TRAFFIC_SCALAR), i32(z1, ao.ENABLED)), (0, 1, 0.5, 0))
        self.assertEqual((i32(z2, ao.ZONE_TYPE), f32(z2, ao.ZONE_RADIUS), f32(z2, ao.ZONE_HEIGHT)), (0, 30.0, 25.0))   # defaults
        self.assertEqual(struct.unpack("<16f", z1.get(rb.WORLD))[12:15], (-10000.0, 1030.0, 6000.0))
        self.assertEqual(z1.get(ao.ENABLE_ON), struct.pack("<I", 0))
        self.assertNotEqual(z1.get(rb.OID), z2.get(rb.OID))

    def test_only_our_fields_differ_from_the_template(self):
        t = ao.template("zone")
        n = {n.get(rb.NAME): n for n in nodes_of(self.out, "locations/world_locations/r4test/zones_ai.nl")}[b"z1"]
        same = {h for h, _, v in n.props if t.get(h) == v}
        differ = {h for h, _, v in n.props if t.get(h) != v}
        self.assertTrue({rb.NAME, rb.NAME_HASH, rb.OID, rb.WORLD, ao.ZONE_RADIUS, ao.ZONE_HEIGHT} <= differ)
        self.assertIn(ao.CLASS, same)
        self.assertEqual(len(n.props), len(t.props))

    def test_index_row_and_aabb(self):
        idx = propfile.Reader(open(os.path.join(self.out, INDEX), "rb").read()).node()
        row = idx["children"][rb.HX("locations/world_locations/r4test/zones_ai")]
        lo, hi = row["values"]["ABFB1DC7"][1], row["values"]["B37D021F"][1]
        self.assertLessEqual(lo[0], -10200 - 10 + 1e-3)                  # z1's radius is inside the box
        self.assertGreaterEqual(hi[0], -9000 + 30 - 1e-3)

    def test_refusals(self):
        for z in ({"name": "a", "tag": "a", "pos": [0, 0, 0], "type": "sky"}, {"name": "a", "tag": "a", "pos": [0, 0, 0], "radius": 0}):
            with self.assertRaises(SystemExit):
                build("badzone", zones=[z])
        with self.assertRaises(SystemExit):                              # two objects with one name
            build("dup", zones=[{"name": "a", "tag": "a1", "pos": [0, 0, 0]}], obstacles=[{"name": "a", "tag": "a2", "pos": [0, 0, 0]}])


class Obstacles(unittest.TestCase):
    def test_fields(self):
        out, _, _ = build("obst", obstacles=[{"name": "o", "tag": "t o", "pos": [-9900, 1030, 6000], "radius": 6.0, "type": "stop",
                                              "faction": "authority"}])
        n = nodes_of(out, "locations/world_locations/r4test/obst_ai.nl")[0]
        self.assertEqual((i32(n, ao.OBST_TYPE), i32(n, ao.OBST_FACTION), f32(n, ao.OBST_RADIUS)), (11, 2, 6.0))
        self.assertEqual(n.get(ao.ENABLE_ON), struct.pack("<I", 0))        # the template's script events are dropped
        self.assertEqual(n.get(ao.DISABLE_ON), struct.pack("<I", 0))

    def test_refusals(self):
        with self.assertRaises(SystemExit):
            build("badobst", obstacles=[{"name": "o", "tag": "o", "pos": [0, 0, 0], "type": "explode"}])
        with self.assertRaises(SystemExit):
            build("badobst", obstacles=[{"name": "o", "tag": "o", "pos": [0, 0, 0], "faction": "aliens"}])


class Patrols(unittest.TestCase):
    def test_pair(self):
        pts = [[-10000, 1030, 6100], [-9950, 1030, 6100], [-9950, 1030, 6150]]
        out, _, _ = build("patrol", patrols=[{"name": "p", "tag": "t p", "points": pts, "max_occupants": 2, "civilian": True}])
        ns = nodes_of(out, "locations/world_locations/r4test/patrol_ai.nl")
        path = next(n for n in ns if n.get(ao.CLASS) == b"CAIPathObject")
        act = next(n for n in ns if n.get(ao.CLASS) == b"CContextActionPatrol")
        self.assertEqual(act.get(ao.AI_PATH), path.get(rb.OID))
        self.assertEqual((i32(act, ao.MAX_OCCUPANTS), i32(act, ao.CIVILIAN), i32(act, ao.STOP_AT_POINTS)), (2, 1, 0))
        v = path.get(ao.PATH_POINTS)
        k = struct.unpack_from("<I", v)[0]
        P = np.frombuffer(v, "<f4", count=k, offset=4).reshape(-1, 4)
        self.assertEqual(len(P), 3)
        self.assertTrue(np.all(P[:, 3] == 0.5))
        origin = np.frombuffer(path.get(rb.WORLD), "<f4").reshape(4, 4)[3, :3]
        self.assertTrue(np.allclose(P[:, :3] + origin, pts, atol=1e-3))

    def test_refusals(self):
        with self.assertRaises(SystemExit):
            build("badpatrol", patrols=[{"name": "p", "tag": "p", "points": [[0, 0, 0]]}])
        with self.assertRaises(SystemExit):
            build("badpatrol", patrols=[{"name": "p", "tag": "p", "points": [[0, 0, 0], [5, 0, 0]], "max_occupants": 4}])


class Air(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pts = [[-10000 + 500 * i, 1500, 6000 + 80 * (i % 3)] for i in range(8)]
        cls.out, cls.s, _ = build("air", air=[{"name": "a", "tag": "t a", "points": cls.pts, "altitude_type": "high",
                                              "authority_only": True}])

    def test_global_location_and_node(self):
        loc = "global/r4test_air_air"
        self.assertTrue(os.path.exists(os.path.join(self.out, loc + ".bl")))
        self.assertTrue(os.path.exists(os.path.join(self.out, loc + ".bl.toc")))
        n = nodes_of(self.out, loc + ".bl")[0]
        self.assertEqual((i32(n, ao.ALTITUDE), i32(n, ao.AUTHORITY_ONLY), i32(n, ao.BACKWARDS)), (1, 1, 0))
        v = n.get(rb.SPLINE)
        P = np.frombuffer(v, "<f4", count=struct.unpack_from("<I", v)[0], offset=4).reshape(-1, 4)
        origin = np.frombuffer(n.get(rb.WORLD), "<f4").reshape(4, 4)[3, :3]
        self.assertTrue(np.allclose(P[:, :3] + origin, self.pts, atol=1e-3))

    def test_index_row_is_global(self):
        idx = propfile.Reader(open(os.path.join(self.out, INDEX), "rb").read()).node()
        row = idx["children"][rb.HX("global/r4test_air_air")]
        self.assertEqual(row["values"][rb.HX("file")][1], "global/r4test_air_air")
        self.assertEqual(row["values"][rb.HX("location_type")][1], 2)               # global

    def test_refusals(self):
        with self.assertRaises(SystemExit):
            build("badair", air=[{"name": "a", "tag": "a", "points": self.pts[:3]}])
        with self.assertRaises(SystemExit):
            build("badair", air=[{"name": "a", "tag": "a", "points": self.pts, "altitude_type": "orbit"}])


class StepSpec(unittest.TestCase):
    """tracks.ai_spec: entities -> the writer's spec."""

    def test_mapping(self):
        from steps import tracks
        import jc3proj

        class W:
            tilted = False

            def __init__(self, pos):
                self.pos = pos

            def point(self, q):
                return [self.pos[0] + q[0], self.pos[1] + q[1], self.pos[2] + q[2]]

        def ent(kind, name, props, pos=(10, 20, 30)):
            return {"kind": kind, "name": name, "props": props, "world": W(pos), "id": "ent_" + name}
        flat = [ent("traffic_zone", "z", {"radius": 10.0, "type": "air"}), ent("road_obstacle", "o", {"type": "stop"}),
                ent("patrol_path", "p", {"points": [[0, 0, 0], [1, 0, 0]], "max_occupants": 2}),
                ent("air_spline", "a", {"points": [[0, 1500, 0]] * 4, "altitude_type": "high"}, pos=(100, 0, 100))]
        names = types.SimpleNamespace(qualify=lambda n: "ns_" + n, tag=lambda f, role="", legacy=None: "%s/%s" % (f["id"], role),
                                      global_location=lambda b: b.replace("global/", "global/ns_"))
        b = types.SimpleNamespace(of=lambda *k: [f for f in flat if f["kind"] in k], names=names, folder="locations/x/",
                                  loc={}, index="idx.bin", index_base="base")
        s = tracks.ai_spec(b)
        self.assertEqual(s["zones"][0]["pos"], [10, 20, 30])
        self.assertEqual((s["zones"][0]["type"], s["zones"][0]["radius"], s["zones"][0]["name"]), ("air", 10.0, "ns_z"))
        self.assertEqual(s["obstacles"][0]["type"], "stop")
        self.assertEqual(s["patrols"][0]["points"], [[10, 20, 30], [11, 20, 30]])
        self.assertEqual(s["air"][0]["points"][0], [100, 1500, 100])
        self.assertEqual(s["ai_location"]["location"], "locations/x/island_ai")
        self.assertEqual(s["air_location"]["location"], "global/ns_jc3mod_air_traffic")
        self.assertEqual(tracks.ai_spec(types.SimpleNamespace(of=lambda *k: [], names=names, folder="", loc={}, index="", index_base="")),
                         {})
        self.assertTrue(jc3proj)


class ObstacleNodes(unittest.TestCase):
    """A road obstacle on a graph node is never taken up by the road (T = 0 / 1): the step warns."""

    def road(self):
        ang = np.linspace(0, 2 * np.pi, 32, endpoint=False)
        pts = [[-10000 + 300 * np.cos(a), 1030.0, 6000 + 300 * np.sin(a)] for a in ang]
        cv = {"kind": "road", "name": "r", "points": pts, "segments": 4}
        return [({"name": "r"}, cv, "x.json")], pts

    def test_on_node_warns_mid_edge_does_not(self):
        from steps import tracks
        roads, pts = self.road()
        node = {"obstacles": [{"entity": "o8", "pos": pts[8]}]}                    # piece boundary (cuts at 0, 8, 16, 24)
        mid = {"obstacles": [{"entity": "o12", "pos": pts[12]}]}
        near = {"obstacles": [{"entity": "o8b", "pos": [pts[8][0] + 2.0, 1030.0, pts[8][2]]}]}
        self.assertEqual(len(tracks.obstacle_warnings(node, roads)), 1)
        self.assertEqual(len(tracks.obstacle_warnings(near, roads)), 1)
        self.assertEqual(tracks.obstacle_warnings(mid, roads), [])
        self.assertEqual(tracks.obstacle_warnings({}, roads), [])


class Schema(unittest.TestCase):
    def test_kinds(self):
        import jc3proj
        kinds = jc3proj.load_schema()["kinds"]
        want = {"traffic_zone": ("type", "radius", "height", "no_traffic", "no_spawn", "traffic_scalar", "enabled_from_start"),
                "road_obstacle": ("type", "radius", "faction", "enabled_from_start"),
                "patrol_path": ("points", "width", "max_occupants", "civilian", "stop_at_points"),
                "air_spline": ("points", "altitude_type", "authority_only")}
        for kind, props in want.items():
            k = kinds[kind]
            self.assertTrue(k["tooltip"] and k["label"])
            names = [p["name"] for p in k["props"]]
            for p in props:
                self.assertIn(p, names)
            for p in k["props"]:
                self.assertTrue(p.get("tooltip"), "%s.%s" % (kind, p["name"]))
                if p["type"] == "enum":
                    self.assertTrue(p["options"])
            self.assertIn(kind, jc3proj.ENTITY_KINDS)

    def test_enum_values_are_the_writers(self):
        import jc3proj
        kinds = jc3proj.load_schema()["kinds"]
        opts = lambda k, n: {o["value"] for p in kinds[k]["props"] if p["name"] == n for o in p["options"]}
        self.assertEqual(opts("traffic_zone", "type"), set(ao.ZONE_TYPES))
        self.assertEqual(opts("road_obstacle", "type"), set(ao.OBSTACLE_TYPES))
        self.assertEqual(opts("road_obstacle", "faction"), set(ao.FACTIONS))
        self.assertEqual(opts("air_spline", "altitude_type"), set(ao.ALTITUDES))

    def test_vanilla_refs_exist(self):
        """Every `vanilla` reference names a property of that class in schema/vanilla (names or hex)."""
        import jc3proj
        vd = os.path.join(HERE, "schema", "vanilla")
        names = {"zone_radius", "zone_height", "zone_type"}
        for kind in ("traffic_zone", "road_obstacle", "patrol_path", "air_spline"):
            for p in jc3proj.load_schema()["kinds"][kind]["props"]:
                v = p.get("vanilla")
                if not v:
                    continue
                cls, prop = v.split(".")
                d = json.load(open(os.path.join(vd, cls + ".json")))["properties"]
                self.assertTrue(prop in d or prop in names or any(x.get("hash") == prop for x in d.values()), v)


if __name__ == "__main__":
    unittest.main()
