"""G4 tests: settlements, chaos objects, tasks (tools/re/settlement_place.py, objects_place chaos wiring, region_place settlement hooks,
the regions step's specs, the merger's Task adapter).

python -m unittest tools.editor.test_g4    (from workspace/; the built-output tests need build/g4/out from
`python build/g4/make_project.py && python tools/editor/build.py build build/g4/outpost.jc3proj --out build/g4/out`)
"""
import copy
import json
import os
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, os.path.join(WS, "tools"))
sys.path.insert(0, HERE)
import avadf  # noqa: E402
from avadf import decode_instance  # noqa: E402
import chaos_types  # noqa: E402
import region_place as rp  # noqa: E402
import rtpc  # noqa: E402
import settlement_place as sp  # noqa: E402
from asset_catalog import hashlittle as H  # noqa: E402

TANK = "models/jc_environments/structures/military/elements/fuel_tank_v_01/fuel_tank_shell.lod"
DISH = "models/jc_environments/structures/rural/elements/satellite_dish/rural_satellite_dish_medium_01.lod"
X0, Z0 = -11800.0, 4500.0            # a box inside the island's region (world metres), far from every vanilla border


def rect(x0, z0, x1, z1, step=200.0):
    out = []
    for (ax, az), (bx, bz) in (((x0, z0), (x1, z0)), ((x1, z0), (x1, z1)), ((x1, z1), (x0, z1)), ((x0, z1), (x0, z0))):
        n = max(1, int(-(-max(abs(bx - ax), abs(bz - az)) // step)))
        out += [[ax + (bx - ax) * i / n, az + (bz - az) * i / n] for i in range(n)]
    return out


def settlement(name="G4T_Outpost", box=(-11560, 4600, -11380, 4720), **kw):
    s = {"name": name, "label": "Test Outpost", "id_tag": "g4t_" + name.lower(), "type": 13, "border": rect(*box, step=60.0)}
    s.update(kw)
    return s


def chaos_row(x, z, required=1, **kw):
    c = {"id": "00000001:1", "record_id": 0x0001000000000000 + (int(x) % 1000 << 16), "pos": [x, 1100.0, z], "type": 7, "name": "FUEL TANK",
         "string_id": "chaos_object_fuel_tank", "amount": 1000, "required": required, "lights": [], "asset": TANK}
    c.update(kw)
    return c


def regions(**kw):
    g = {"region": {"name": "G4T_Region", "label": "G4", "id_tag": "g4t_region"},
         "province": {"name": "G4T_Province", "label": "G4P", "id_tag": "g4t_prov"}, "border": rect(X0, Z0, X0 + 1100, Z0 + 1000),
         "restart_points": [{"name": "g4t_rp", "pos": [-11300, 1100, 5000], "yaw": 0, "type": 6}]}
    g.update(kw)
    rp.prepare(g)
    return [g]


class Geometry(unittest.TestCase):
    def test_engine_model_holds_vanilla_regions_and_provinces(self):
        st = rp.store()
        _, _, data = st.read("global/revolution.revolutionc")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r.adf")
            open(p, "wb").write(data)
            adf = avadf.load(p)
            rev = decode_instance(adf, adf.instances[0], adf.type_library())
        for kind in ("Regions", "Provinces"):
            for r in rev[kind]:
                c = list(r["Center"])
                self.assertTrue(sp.engine_inside(sp.loop_of(list(r["Border"])), r["Clockwise"], c, r["RadiusSq"], c[0], c[2]), r["Name"])

    def test_inside_and_outside(self):
        s = settlement()
        sp.prepare([s], regions(), [])
        self.assertTrue(sp.inside_set(s, -11470, 4660))
        self.assertFalse(sp.inside_set(s, -11300, 4660))
        self.assertFalse(sp.inside_set(s, -11470, 4900))

    def test_chaos_types_match_the_game_enum(self):
        enums = json.load(open(os.path.join(HERE, "schema", "vanilla", "enums.json")))["enums"]
        for name, (val, _, sid, amount) in chaos_types.CHAOS.items():
            self.assertEqual(enums["NRevolution::EChaosType"][name], val, name)
            self.assertTrue(sid.startswith("chaos_object_") and amount > 0)
        self.assertEqual(chaos_types.SETTLEMENT, [k for k, v in sorted(enums["NRevolution::ESettlementType"].items(), key=lambda kv: kv[1])][:27])


class VanillaClash(unittest.TestCase):
    ERR = ["settlement City_Berlin: its centre lies in the vanilla region Region 3",
           "settlement name Town_X exists in the vanilla records"]

    def test_vanilla_layout_keeps_every_clash_an_error(self):
        self.assertEqual(sp.split_clash(self.ERR, False), (self.ERR, []))

    def test_own_world_keeps_only_name_clashes(self):
        # own world = blank_world below it, which empties vanilla's revolution records: a border is no clash there, a name still is
        hard, soft = sp.split_clash(self.ERR, True)
        self.assertEqual(hard, [self.ERR[1]])
        self.assertEqual(len(soft), 1)
        self.assertTrue(soft[0].startswith(self.ERR[0]))


class Checks(unittest.TestCase):
    def prep(self, sets, chaos=(), **kw):
        return sp.prepare(sets, regions(**kw), list(chaos))

    def test_good_settlement(self):
        err, warn = self.prep([settlement()], [chaos_row(-11470, 4650)])
        self.assertEqual(err, [])
        self.assertTrue(any("DISCOVERED" in w for w in warn), warn)       # D7: the province stays discovered, said at build time

    def test_centre_outside_every_province(self):
        err, _ = self.prep([settlement(box=(-9000, 4600, -8800, 4700))])
        self.assertTrue(any("none of this project's provinces" in e for e in err), err)

    def test_overlap_and_duplicate_names(self):
        err, _ = self.prep([settlement(), settlement("G4T_B", box=(-11500, 4640, -11300, 4760))])
        self.assertTrue(any("overlap" in e for e in err), err)
        err, _ = self.prep([settlement(), settlement()])
        self.assertTrue(any("used twice" in e for e in err), err)

    def test_chaos_outside_every_settlement(self):
        rows = [chaos_row(-11000, 5200), chaos_row(-11470, 4650)]           # a warning: it can be destroyed but counts for nothing (2026-12-29)
        err, warn = self.prep([settlement()], rows)
        self.assertEqual(err, [])
        self.assertTrue(any("inside no settlement" in w for w in warn), warn)

    def test_more_than_60_chaos(self):
        err, _ = self.prep([settlement()], [chaos_row(-11470 + (i % 6), 4650 + i // 6) for i in range(61)])
        self.assertTrue(any("61 chaos" in e for e in err), err)

    def test_no_required_chaos_warns_and_empty_settlement_warns(self):
        _, warn = self.prep([settlement()], [chaos_row(-11470, 4650, required=0)])
        self.assertTrue(any("no required chaos" in w for w in warn), warn)
        _, warn = self.prep([settlement()])
        self.assertTrue(any("no chaos object" in w for w in warn), warn)

    def test_uncounted_settlement_has_no_province_warning_and_no_records(self):
        s = settlement(counted=False)
        err, warn = self.prep([s], [chaos_row(-11470, 4650)])
        self.assertEqual(err, [])
        self.assertFalse(any("DISCOVERED" in w for w in warn))
        self.assertTrue(any("not counted" in w for w in warn), warn)

    def test_restart_point_links(self):
        s = settlement()
        g = regions(restart_points=[{"name": "a", "pos": [-11500, 1100, 4650], "type": 1, "settlement": s["name"]},
                                    {"name": "b", "pos": [-11300, 1100, 5000], "type": 6, "settlement": s["name"]},
                                    {"name": "c", "pos": [-11300, 1100, 5100], "type": 2}])
        sp.prepare([s], g, [])
        err, warn = sp.link_restart_points([s], g)
        self.assertEqual(g[0]["restart_points"][0]["_settlement_id"], str(s["_ids"][2]))
        self.assertTrue(any("needs type 1" in e for e in err), err)
        self.assertTrue(any("without a settlement link" in w for w in warn), warn)


class Written(unittest.TestCase):
    """region_place.build with a settlement into a temp dir."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        s = settlement()
        spec = {"regions": [{"region": {"name": "G4T_Region", "label": "G4", "id_tag": "g4t_region"},
                             "province": {"name": "G4T_Province", "label": "G4P", "id_tag": "g4t_prov"},
                             "border": rect(X0, Z0, X0 + 1100, Z0 + 1000),
                             "restart_points": [{"name": "g4t_rp", "pos": [-11300, 1100, 5000], "yaw": 0, "type": 6},
                                                {"name": "g4t_rp_s", "pos": [-11500, 1100, 4650], "yaw": 0, "type": 1, "settlement": s["name"]}]}],
                "settlements": [s], "chaos": [chaos_row(-11500, 4660, record_id=0x1111000000000000), chaos_row(-11480, 4660, record_id=0x2222000000000000)],
                "location": "global/g4t_regions", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"}
        cls.s = s
        cls.rid = rp.record_id(*rp.object_id(s["id_tag"]))
        cls.out = os.path.join(cls.dir.name, "out")
        p = os.path.join(cls.dir.name, "spec.json")
        json.dump(spec, open(p, "w"))
        rp.build(p, cls.out)
        cls.rev = cls.load(os.path.join(cls.out, "global", "revolution.revolutionc"))

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    @staticmethod
    def load(path):
        a = avadf.load(path)
        return decode_instance(a, a.instances[0], a.type_library())

    def blo(self):
        from asset_bundles import sarc_entries
        d = open(os.path.join(self.out, "global", "g4t_regions.bl"), "rb").read()
        name, o, n = sarc_entries(d)[0]
        return rtpc.parse(d[o:o + n])

    def test_records(self):
        r = self.rev["Settlements"][-1]
        self.assertEqual((str(r["Name"]), r["Type"], r["ID"]), ("G4T_Outpost", 13, self.rid))
        b = list(r["Border"])
        self.assertEqual(b[:12], b[-12:])                                  # closed: the first 3 points repeated
        self.assertEqual(len(b), 4 * (len(self.s["border"]) + 3))
        self.assertEqual([c["ID"] for c in self.rev["Chaos"][-2:]], [0x1111000000000000, 0x2222000000000000])
        c = self.rev["Chaos"][-1]
        self.assertEqual((c["Type"], c["Required"], c["Amount"], c["String_id"], str(c["Name"])),
                         (7, 1, 1000, H(b"chaos_object_fuel_tank"), "FUEL TANK"))
        self.assertEqual(len(c["Light"]), 20)

    def test_object_matches_record(self):
        n = next(c for c in self.blo().children if c.get(rp.CLASS) == b"CSettlement")
        a, b = struct.unpack("<II", n.get(rp.OID))
        self.assertEqual(rp.record_id(a, b), self.rid)
        self.assertEqual(n.get(rp.NAME), b"G4T_Outpost")
        self.assertEqual(struct.unpack("<i", n.get(sp.P["settlement_type"]))[0], 13)
        self.assertTrue(all(v == struct.pack("<I", 0) for h, t, v in n.props if t == 14), "every event list empty: completes at the last award")
        self.assertEqual(struct.unpack("<i", n.get(sp.P["despawn_military_on_liberation"]))[0], 1)

    def test_province_gets_rebel_swaps_with_own_ids(self):
        prov = next(c for c in self.blo().children if c.get(rp.NAME) == b"G4T_Province")
        reg = next(c for c in self.blo().children if c.get(rp.NAME) == b"G4T_Region")
        self.assertEqual([c.get(rp.CLASS) for c in prov.children], [b"SRebelSwap"] * 4)
        self.assertEqual(len({c.get(rp.OID) for c in prov.children}), 4)
        self.assertEqual(reg.children, [])
        vanilla = {c.get(rp.OID) for c in rtpc.parse(rp.store().read("global/region_1_global.blo")[2]).children}
        self.assertFalse({c.get(rp.OID) for c in prov.children} & vanilla)

    def test_restart_point_link(self):
        rps = {c.get(rp.NAME): c for c in self.blo().children if c.get(rp.CLASS) == b"CRestartPoint"}
        self.assertEqual(rps[b"g4t_rp_s"].get(0xE4498BBF), str(self.rid).encode())
        self.assertEqual(struct.unpack("<i", rps[b"g4t_rp_s"].get(rp.RESTART_TYPE))[0], 1)
        self.assertNotEqual(rps[b"g4t_rp"].get(0xE4498BBF), str(self.rid).encode())

    def test_tasks(self):
        t = self.load(os.path.join(self.out, "profile", "task.onlinec"))["Tasks"]
        van_ = self.load_vanilla_tasks()
        self.assertEqual(len(t), len(van_) + 3)
        self.assertEqual([x["Type"] for x in t[-3:]], [2, 4, 5])
        self.assertEqual([x["Name"] for x in t[-3:]], [H(b"G4T_Outpost"), H(b"G4T_Province"), H(b"G4T_Region")])
        self.assertEqual([x["Name"] for x in t[:len(van_)]], [x["Name"] for x in van_])           # vanilla order kept
        self.assertEqual(t[-3]["RewardThresholds"][0]["Threshold"], 1 << 61)

    @staticmethod
    def load_vanilla_tasks():
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.adf")
            open(p, "wb").write(rp.store().read("profile/task.onlinec")[2])
            return Written.load(p)["Tasks"]

    def test_names(self):
        d = open(os.path.join(self.out, "global", "revolution.stringlookup"), "rb").read()
        self.assertIn(b"Test Outpost", d)


class UncountedAndNone(unittest.TestCase):
    def build(self, **kw):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        spec = {"regions": [{"region": {"name": "G4T_Region", "label": "G4", "id_tag": "g4t_region"},
                             "province": {"name": "G4T_Province", "label": "G4P", "id_tag": "g4t_prov"},
                             "border": rect(X0, Z0, X0 + 1100, Z0 + 1000), "restart_points": []}],
                "location": "global/g4t_regions", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"}
        spec.update(kw)
        p = os.path.join(d.name, "spec.json")
        json.dump(spec, open(p, "w"))
        rp.build(p, os.path.join(d.name, "out"))
        return os.path.join(d.name, "out")

    def test_uncounted_writes_no_chaos_no_tasks_no_swaps(self):
        out = self.build(settlements=[settlement(counted=False)], chaos=[chaos_row(-11470, 4650)])
        rev = Written.load(os.path.join(out, "global", "revolution.revolutionc"))
        self.assertEqual(str(rev["Settlements"][-1]["Name"]), "G4T_Outpost")
        self.assertNotEqual(rev["Chaos"][-1]["ID"], chaos_row(0, 0)["record_id"])
        self.assertFalse(os.path.exists(os.path.join(out, "profile", "task.onlinec")))

    def test_no_settlement_no_change(self):
        out = self.build()
        self.assertFalse(os.path.exists(os.path.join(out, "profile")))
        rev = Written.load(os.path.join(out, "global", "revolution.revolutionc"))
        self.assertEqual(len(rev["Settlements"]), 132)
        from asset_bundles import sarc_entries
        d = open(os.path.join(out, "global", "g4t_regions.bl"), "rb").read()
        name, o, n = sarc_entries(d)[0]
        self.assertTrue(all(not c.children for c in rtpc.parse(d[o:o + n]).children if c.get(rp.CLASS) == b"CProvince"))

    def test_vanilla_province_clash_refused(self):
        with self.assertRaises(AssertionError):
            self.build(settlements=[settlement(box=(0, 0, 160, 120))])      # a Region 3 spot (and outside our province)


class ChaosProps(unittest.TestCase):
    """objects_place: chaos props come with a CChaosReward on a fresh channel and a sidecar row."""

    @classmethod
    def setUpClass(cls):
        import objects_place as op
        cls.op = op
        cls.dir = tempfile.TemporaryDirectory()
        spec = {"name": "g4t", "folder": "locations/world_locations/jc3mod_g4t/", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                "objects": [{"asset": TANK, "pos": [100, 1100, 100], "yaw": 0, "chaos": {"type": "FUEL_TANK"}},
                            {"asset": TANK, "pos": [130, 1100, 100], "yaw": 0, "chaos": {"type": "TRANSFORMER", "amount": 123, "required": False}},
                            {"asset": DISH, "pos": [160, 1100, 100], "yaw": 0, "chaos": {"type": "SATELLITE_DISH"}}]}
        p = os.path.join(cls.dir.name, "spec.json")
        json.dump(spec, open(p, "w"))
        cls.out = os.path.join(cls.dir.name, "o", "out")
        op.build(p, cls.out)
        cls.rows = json.load(open(os.path.join(cls.dir.name, "o", "g4t_chaos.json")))["chaos"]
        from asset_bundles import sarc_entries
        from asset_names import aaf_decompress
        d = aaf_decompress(open(os.path.join(cls.out, "locations", "world_locations", "jc3mod_g4t", "g4t.nl"), "rb").read())
        name, o, n = next(e for e in sarc_entries(d) if e[0].endswith(".blo") and e[1])
        cls.root = rtpc.parse(d[o:o + n])

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_rows(self):
        self.assertEqual([(r["type_name"], r["type"], r["amount"], r["required"]) for r in self.rows],
                         [("FUEL_TANK", 7, 1000, 1), ("TRANSFORMER", 25, 123, 0), ("SATELLITE_DISH", 19, 500, 1)])
        self.assertEqual([r["pos"] for r in self.rows], [[100, 1100, 100], [130, 1100, 100], [160, 1100, 100]])
        self.assertEqual(len({r["record_id"] for r in self.rows}), 3)

    def test_each_reward_listens_to_a_channel_its_prop_sends_on(self):
        op = self.op
        rewards = [c for c in self.root.children if c.get(op.CLASS) == b"CChaosReward"]
        self.assertEqual(len(rewards), 3)
        for r in rewards:
            pairs = set(op.pairs_of(r.get(op.DO_REWARD)))
            self.assertEqual(len(pairs), 1)
            senders = [m for top in self.root.children if top is not r for m, _ in rtpc.walk(top)
                       if any(t == 14 and h != op.DO_REWARD and pairs & set(op.pairs_of(v)) for h, t, v in m.props)]
            self.assertTrue(senders, "nothing sends on the reward's channel")
        self.assertEqual(len({c.get(op.NODE_ID) for c in self.root.children}), len(self.root.children))

    def test_channels_are_not_vanilla_and_not_shared_between_props(self):
        op = self.op
        rewards = [c for c in self.root.children if c.get(op.CLASS) == b"CChaosReward"]
        chans = [op.pairs_of(r.get(op.DO_REWARD))[0] for r in rewards]
        self.assertEqual(len(set(chans)), 3)

    def test_a_prop_that_cannot_be_destroyed_is_a_plain_prop_and_stops_nothing(self):
        # user, 2026-12-29: "models/.../sandbags_hesco_01.lod: chaos needs the vanilla prefab" stopped the whole build. The sandbags have
        # 4,005 destructible vanilla copies, in none of the six smallest bundles (_template_plan); a rock really has none
        rock = "models/jc_environments/biome_global/rocks/rock_boulders/rock_boulder_03.lod"
        sand = "models/jc_environments/structures/military/sandbags/sandbags_hesco_01.lod"
        spec = {"name": "g4u", "folder": "locations/world_locations/jc3mod_g4u/", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
                "objects": [{"asset": rock, "pos": [0, 1100, 0], "yaw": 0, "with": "prefab", "chaos": {"type": "FUEL_TANK"}},
                            {"asset": sand, "pos": [40, 1100, 0], "yaw": 0, "with": "prefab", "chaos": {"type": "WATER_TOWER", "required": True}}]}
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            json.dump(spec, open(p, "w"))
            for _ in range(2):                                          # the second build takes the location from its cache: the same rows
                self.op.build(p, os.path.join(d, "o", "out"))
                side = json.load(open(os.path.join(d, "o", "g4u_chaos.json")))
                self.assertEqual([(r["type_name"], r["asset"]) for r in side["chaos"]], [("WATER_TOWER", sand)])
                self.assertEqual([(r["asset"], r["pos"]) for r in side["plain"]], [(rock, [0, 1100, 0])])

    def test_unknown_type_refused(self):
        with self.assertRaises(SystemExit):
            self.op.add_chaos(None, {"chaos": {"type": "NOPE"}}, None, [], None, "x.lod", "t", False, False)


class StepSpec(unittest.TestCase):
    def test_settlement_specs(self):
        from steps import regions as step

        class W:
            tilted = False
            pos = (0, 0, 0)

            def point(self, q):
                return q

        class N:
            def qualify(self, n):
                return "ns_" + n

            def tag(self, f, role, legacy=None):
                return "ns/%s/%s" % (f["id"], role)

        class B:
            def __init__(self, ents):
                self.ents = ents
                self.loc = {}
                self.d = lambda *a: os.path.join(tempfile.gettempdir(), "nonexistent_g4", *a)

            def of(self, *kinds):
                return [e for e in self.ents if e["kind"] in kinds]

        f = {"kind": "settlement", "id": "s1", "name": "Out", "world": W(),
             "props": {"label": "Out", "points": [[0, 0, 0], [100, 0, 0], [100, 0, 100], [0, 0, 100]], "type": 14, "counted": False}}
        sets, rows = step.settlement_specs(B([f]), N())
        self.assertEqual((sets[0]["name"], sets[0]["type"], sets[0]["counted"], sets[0]["border"][2], rows),
                         ("ns_Out", 14, False, [100, 100], []))
        stat = {"kind": "static", "id": "t", "name": "wall", "world": W(), "props": {"chaos": {"type": "FUEL_TANK"}}}
        with self.assertRaises(step.StepError):
            step.settlement_specs(B([stat]), N())

    def test_schema(self):
        import jc3proj
        k = jc3proj.load_schema()["kinds"]
        self.assertIn("settlement", k)
        self.assertEqual([o["value"] for o in next(p for p in k["settlement"]["props"] if p["name"] == "type")["options"]], list(range(27)))
        self.assertIn("chaos", [p["name"] for p in k["prop"]["props"]])
        self.assertIn("settlement", [p["name"] for p in k["restart_point"]["props"]])


class Merge(unittest.TestCase):
    """Two projects' task files merge with 0 conflicts (keyed by Name), and so do their settlement records."""

    def test_tasks_and_records(self):
        from modmerge import test_m2 as m2
        P = "profile/task.onlinec"
        v = m2.van(P)

        def add(name, ty):
            def fn(vals):
                tasks = vals[0]["Tasks"]
                t = next(x for x in tasks if x["Type"] == ty)
                tasks.append(m2.clone(t, Name=H(name.encode())))
            return fn
        a, b = m2.adf_edit(v, add("proj_a_settlement", 2)), m2.adf_edit(v, add("proj_b_settlement", 2))
        r = m2.merge(P, v, [("a", a), ("b", b)])
        self.assertEqual(r.conflicts, [])
        got = m2.adf_vals(r.data)[0]["Tasks"]
        self.assertEqual(len(got), len(m2.adf_vals(v)[0]["Tasks"]) + 2)
        self.assertEqual([t["Name"] for t in got[-2:]], [H(b"proj_a_settlement"), H(b"proj_b_settlement")])
        # the same name in both = the same task: no conflict (identical records)
        c = m2.adf_edit(v, add("proj_a_settlement", 2))
        self.assertEqual(m2.merge(P, v, [("a", a), ("c", c)]).conflicts, [])


class BuiltProject(unittest.TestCase):
    OUT = os.path.join(WS, "build", "g4", "out", "out")

    def setUp(self):
        if not os.path.exists(os.path.join(self.OUT, "global", "revolution.revolutionc")):
            self.skipTest("build/g4/out not built")

    def test_records_name_the_placed_rewards(self):
        rev = Written.load(os.path.join(self.OUT, "global", "revolution.revolutionc"))
        s = rev["Settlements"][-1]
        self.assertEqual((str(s["Name"]).endswith("Outpost_Test"), s["Type"]), (True, 13))
        ch = rev["Chaos"][-3:]
        self.assertEqual({c["Type"] for c in ch}, {7})
        self.assertTrue(all(c["Required"] == 1 and c["Amount"] == 1000 for c in ch))
        ids = set()
        from asset_bundles import sarc_entries
        from asset_names import aaf_decompress
        base = os.path.join(self.OUT, "locations", "world_locations")
        for dp, _, fs in os.walk(base):
            for f in fs:
                if not f.endswith(".nl") or "props" not in f:
                    continue
                d = aaf_decompress(open(os.path.join(dp, f), "rb").read())
                for name, o, n in sarc_entries(d):
                    if name.endswith(".blo") and o:
                        for c in rtpc.parse(d[o:o + n]).children:
                            if c.get(rp.CLASS) == b"CChaosReward":
                                a, b = struct.unpack("<II", c.get(rp.OID))
                                ids.add(rp.record_id(a, b))
        self.assertEqual({c["ID"] for c in ch}, ids)
        t = Written.load(os.path.join(self.OUT, "profile", "task.onlinec"))["Tasks"]
        self.assertIn(H(str(s["Name"]).encode()), {x["Name"] for x in t})

    def test_merges_with_the_island_without_conflicts(self):
        """The outpost's revolution records and task file merge with another project's (the plain island build) over vanilla."""
        from modmerge import test_m2 as m2
        other = os.path.join(WS, "build", "verify_gb4", "out")
        if not os.path.isdir(other):
            self.skipTest("build/verify_gb4 missing")
        for path in ("global/revolution.revolutionc", "global/revolution.stringlookup", "profile/task.onlinec"):
            mine = open(os.path.join(self.OUT, *path.split("/")), "rb").read()
            theirs = os.path.join(other, *path.split("/"))
            mods = [("g4", mine)] + ([("island", open(theirs, "rb").read())] if os.path.exists(theirs) else [])
            r = m2.merge(path, m2.van(path), mods)
            self.assertEqual(r.conflicts, [], path)


if __name__ == "__main__":
    unittest.main()
