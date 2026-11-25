"""RL-6 tests: objects.json lists each road entity's pieces (CRoadObjects), so a click on a road in the game (its piece's object id) finds
the entity through by_oid (objects_map.road_entities / road_piece_oids). Offline; the island check reads build/hm_island when it is there.

  python -E -m unittest test_rl6        (from tools/editor)
"""
import json
import os
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import objects_map  # noqa: E402
from r6_build import graph_id  # noqa: E402  (tools/re, put on the path by objects_map)

ISLAND = os.path.normpath(os.path.join(HERE, "..", "..", "build", "hm_island"))


class FakeBuild:
    """The parts of a layer build road_entities reads: the road entities, the work dir, the roads location."""

    def __init__(self, work, roads):
        self.work, self.roads, self.folder, self.loc = work, roads, "locations/world_locations/x/", {"roads": "x_roads"}

    def of(self, kind):
        return self.roads if kind == "road" else []

    def d(self, *a):
        return os.path.join(self.work, *a)


def put(path, obj):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def oid_raw(a, b):
    return struct.pack("<II", a, b)


class RoadPieces(unittest.TestCase):
    def make(self, tmp, with_net=True):
        os.makedirs(os.path.join(tmp, "tracks"))
        put(os.path.join(tmp, "tracks", "stamp.json"), {})
        put(os.path.join(tmp, "tracks", "spec.json"), {"roads": [{"name": "ns_main", "entity": "Main"}, {"name": "ns_side", "entity": "Side"}]})
        self.pieces = {"Main": [oid_raw(0x12345678, 0x9abc), oid_raw(0x0badf00d, 0x1234)], "Side": [oid_raw(0x01020304, 0x0506)]}
        if with_net:
            put(os.path.join(tmp, "tracks", "network.json"), {"roads": [{"name": "ns_main", "edges": [graph_id(o) for o in self.pieces["Main"]]},
                                                                  {"name": "ns_side", "edges": [graph_id(o) for o in self.pieces["Side"]]}],
                                                        "junctions": []})
        return FakeBuild(tmp, [{"id": "ent_main", "name": "Main"}, {"id": "ent_side", "name": "Side"}, {"id": "ent_new", "name": "New"}])

    def test_pieces_reach_by_oid(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = self.make(tmp)
            out, locs = {}, {}
            objects_map.road_entities(b, out, locs)
            doc = objects_map.finish({"entities": out, "locations": locs})
            want = {objects_map.oid48(o): "ent_main" for o in self.pieces["Main"]}
            want.update({objects_map.oid48(o): "ent_side" for o in self.pieces["Side"]})
            self.assertEqual(want["123456789abc"], "ent_main")  # (a << 16) | (b & 0xFFFF)
            self.assertEqual(doc["by_oid"], want)
            self.assertEqual([o["class"] for o in out["ent_main"]["objects"]], ["CRoadObject", "CRoadObject"])
            self.assertNotIn("oid", out["ent_main"])            # no root object: nothing moves a road's pieces live
            self.assertNotIn("objects", out["ent_new"])         # a road the tracks step did not make (yet) has none
            self.assertEqual(out["ent_main"]["location"], "locations/world_locations/x/x_roads")

    def test_no_network_no_pieces(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = self.make(tmp, with_net=False)
            out = {}
            objects_map.road_entities(b, out, {})
            self.assertEqual(out["ent_main"], {"kind": "road", "name": "Main", "step": "tracks", "location": "locations/world_locations/x/x_roads"})

    def test_oid_hex_unchanged(self):
        class N:
            props = [(objects_map.OID, 13, oid_raw(0x62d061d5, 0x59e))]
        self.assertEqual(objects_map.oid_hex(N()), "62d061d5059e")

    @unittest.skipUnless(os.path.exists(os.path.join(ISLAND, "work", "tracks", "network.json")), "build/hm_island not built")
    def test_island_islet_road(self):
        """The islet road's four pieces, as the game's road objects name them (in-game rl probe / rl pick, 2026-11-07)."""
        b = FakeBuild(os.path.join(ISLAND, "work"), [])
        got = objects_map.road_piece_oids(b)
        self.assertEqual(got.get("jc3mod_islet_road"), ["62d061d5059e", "16e64b7ab563", "46a82d3a47ac", "558a4d6ec110"])


if __name__ == "__main__":
    unittest.main()
