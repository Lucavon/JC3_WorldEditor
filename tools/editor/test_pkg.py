"""Map packages (tools/editor/package.py, docs/map-packages.md): synthetic builds against a FakeVanilla, the merger's dlc_variants, the
[world_size] keys, and (when this PC has them) the real hm_island build against build/assets.db.
    python -m unittest tools.editor.test_pkg"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ini_world  # noqa: E402
import package  # noqa: E402
import tab_archive  # noqa: E402  (tools/re, on the path through package)
from test_m4 import make_build, tree  # noqa: E402

core, adapters, layers, Vanilla = package._mm()
from modmerge.vanilla import FakeVanilla, NoVanilla  # noqa: E402
import propfile  # noqa: E402  (tools/re, on the path through package)

IDX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"
MLA = "dlc_win64/mech_land_assault/arc/game3.tab"
WAVES = "terrain/test_streamed.rawc"               # 1024^2 u8, merged per texel by the map adapter; streamed (not in package.STARTUP)
HF = "terrain/global_heightfield.rawc"              # read at startup: every player reads the dropzone copy
EUROPE_PROVEN = {"enabled": "1", "size": "65536", "origin_x": "-27648", "origin_z": "-39936", "table": "128", "mask_shaders": "1",
                 "compute_shaders": "1", "tile_mask_shaders": "1", "navmesh": "1", "ocean": "1", "ocean_mask_x": "5120",
                 "ocean_mask_z": "-26624", "global_height": "1", "horizon": "1", "pda_size": "81920", "pda_free_pan": "1", "edge": "1",
                 "missing_patches": "0"}


def key(name):
    """A child key per location name (the game's is hashlittle(file); any stable hash will do here)."""
    return hashlib.sha1(name.encode()).hexdigest()[:8].upper()


def index(entries):
    """A location index (TPropertyFile) with one child per name: {key(name): {values: {"6F57DC91": (3, name)}}}."""
    return propfile.write_node({"values": {}, "children": {
        key(n): {"values": {"6F57DC91": (3, n), "F5B03AC8": (1, 0)}, "children": {}} for n in entries}})


def wave_map(*patches):
    """A 1024^2 water map: 0 everywhere, value v in the rows [r0, r1)."""
    a = bytearray(1024 * 1024)
    for r0, r1, v in patches:
        a[r0 * 1024:r1 * 1024] = bytes([v]) * ((r1 - r0) * 1024)
    return bytes(a)


DLC_WAVES = wave_map((100, 110, 5))                 # the DLC's copy: its own island (rows 100-109)
BASE_WAVES = wave_map()                             # the base game's copy: no DLC island
OURS_WAVES = wave_map((100, 110, 5), (500, 520, 9))  # the map, built on the DLC's copy: + its island (rows 500-519)


def fake_vanilla():
    world = index(["locations/vanilla_a", "locations/vanilla_b"])
    return FakeVanilla(files={"locations/world.bin": world, IDX: b"\x00", WAVES: DLC_WAVES, "global/same.bin": b"as vanilla",
                              "dlc/mech_land_assault/mech_land_assault.dlcinstallinfo": b"mech_land_assault\n7\n0\n400490\n0\n2\n\n"},
                       dlc={IDX: ["dlc_win64/w901_scorpiongun/arc/game0.tab"], WAVES: [MLA],
                            **{"other/in_mla_%d.bin" % n: [MLA.replace("game3", "game%d" % n)] for n in range(6)}},   # the DLC folder: game0-5
                       base={WAVES: ("archives_win64/game1.tab", BASE_WAVES)})


class WorldKeys(unittest.TestCase):
    def test_europe_is_the_proven_set(self):
        self.assertEqual(ini_world.SETS["europe"], EUROPE_PROVEN)

    def test_vanilla_world(self):
        self.assertTrue(ini_world.is_vanilla_world(None))
        self.assertTrue(ini_world.is_vanilla_world({"size": 32768, "origin": [-16384, -16384]}))
        self.assertFalse(ini_world.is_vanilla_world({"size": 65536, "origin": [-16384, -16384]}))

    def test_refuses_what_the_dll_cannot_say(self):
        with self.assertRaises(ValueError):
            ini_world.world_keys({"size": 65536, "origin": [0, 0], "maps": [0, 0, 32768]}, (0, 0))
        with self.assertRaises(ValueError):
            ini_world.world_keys({"size": 65536, "origin": [100, 0]}, (0, 0))
        self.assertEqual(ini_world.world_keys({"size": 98304, "origin": [-49152, -49152]}, (0, 0))["table"], "256")


class Steps(unittest.TestCase):
    def test_index_moves_into_world_bin(self):
        v, warn = fake_vanilla(), []
        files = {IDX: index(["locations/ours_a", "locations/ours_b"]), "x/y.bin": b"1"}
        self.assertEqual(package.move_index(files, v, warn), 2)
        self.assertNotIn(IDX, files)
        names = sorted(c["values"]["6F57DC91"][1] for c in propfile.Reader(files["locations/world.bin"]).node()["children"].values())
        self.assertEqual(names, ["locations/ours_a", "locations/ours_b", "locations/vanilla_a", "locations/vanilla_b"])
        self.assertEqual(warn, [])

    def test_dlc_edit_stays_with_a_warning(self):
        dlc_own = index(["dlc/own"])
        v = FakeVanilla(files={"locations/world.bin": index([]), "dlc/sky/sky_world.bin": dlc_own})
        node = propfile.Reader(dlc_own).node()
        node["children"][key("dlc/own")]["values"]["F5B03AC8"] = (1, 1)       # the map edits the DLC's own location
        node["children"][key("locations/new")] = {"values": {"6F57DC91": (3, "locations/new")}, "children": {}}
        files, warn = {"dlc/sky/sky_world.bin": propfile.write_node(node)}, []
        self.assertEqual(package.move_index(files, v, warn), 1)
        kept = propfile.Reader(files["dlc/sky/sky_world.bin"]).node()
        self.assertEqual(list(kept["children"]), [key("dlc/own")])
        self.assertTrue(any("works only for owners of sky" in w for w in warn))

    def test_rebase_takes_the_dlc_island_out(self):
        v, warn = fake_vanilla(), []
        files = {WAVES: OURS_WAVES}
        variants, recs = package.rebase(files, v, warn)
        self.assertEqual(files[WAVES], wave_map((500, 520, 9)))             # base game + the map's island
        self.assertEqual(variants, {"mech_land_assault": {WAVES: OURS_WAVES}})
        self.assertEqual((recs[0]["dlc"], recs[0]["app"], recs[0]["rebased"], recs[0]["streamed"]), ("mech_land_assault", 400490, 1, 1))
        self.assertEqual(recs[0]["effects"], ["the map's copy of " + WAVES])

    def test_startup_file_stays_as_built(self):
        """A file read before the DLCs mount: every player reads the dropzone copy, so it stays built on the DLC's copy (right for its
        owners) and the record says what a player without the DLC sees."""
        v = fake_vanilla()
        dlc, base = bytes(512 * 512 * 4), b"" * (512 * 512 * 4)
        v.files[HF], v.dlc[HF], v.base_files[HF] = dlc, [MLA], ("archives_win64/game1.tab", base)
        ours = b"" + dlc[1:]
        files, warn = {HF: ours}, []
        variants, recs = package.rebase(files, v, warn)
        self.assertEqual((files[HF], variants), (ours, {}))
        self.assertEqual((recs[0]["streamed"], recs[0]["rebased"], recs[0]["effects"]), (0, 0, []))
        self.assertEqual(recs[0]["non_owner"], [package.NON_OWNER[HF]])


class Export(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = self.tmp.name
        self.b = make_build(os.path.join(self.t, "build"), "My Isle", {
            IDX: index(["locations/world_locations/my_isle/house"]), WAVES: OURS_WAVES,
            "locations/world_locations/my_isle/house.nl": b"house", "objects.json": b"{}", "global/same.bin": b"as vanilla"})
        self.zip = os.path.join(self.t, "out", "my_isle.zip")

    def tearDown(self):
        self.tmp.cleanup()

    def export(self, **kw):
        return package.export(self.b, self.zip, author="me", description="a test", vanilla=fake_vanilla(), log=lambda s: None,
                              root=os.path.join(self.t, "game"), **kw)

    def test_zip_layout_and_check(self):
        res = self.export()
        self.assertEqual(res["requires"]["dll"], "no")              # the DLC owners' copies ride in the DLC folder's next archive
        self.assertEqual(res["requires"]["ini"], {})
        self.assertEqual(res["locations_moved"], 1)
        self.assertEqual((res["dlc"][0]["archive"], res["dlc"][0]["archive_files"]), ("dlc_win64/mech_land_assault/arc/game6", 1))
        z = zipfile.ZipFile(self.zip)
        names = z.namelist()
        self.assertEqual(names[:3], ["mod.json", "README.txt", "files.txt"])
        arc = "dlc_win64/mech_land_assault/arc/game6"
        self.assertEqual(sorted(names[3:]), [arc + ".arc", arc + ".tab", "dropzone/locations/world.bin",
                                             "dropzone/locations/world_locations/my_isle/house.nl",
                                             "dropzone/" + WAVES, "with_dlc/mech_land_assault/" + WAVES])   # same.bin = vanilla: left out
        (h, off, size), = tab_archive.rows(z.read(arc + ".tab"))
        self.assertEqual((h, z.read(arc + ".arc")[off:off + size]), (tab_archive.path_hash(WAVES), OURS_WAVES))   # the DLC-built copy
        meta = json.loads(z.read("mod.json"))
        self.assertEqual((meta["name"], meta["root"], meta["dlc_variants"]),
                         ("My Isle", "dropzone", {"mech_land_assault": "with_dlc/mech_land_assault"}))
        readme = z.read("README.txt").decode()
        self.assertIn(package.LAUNCH, readme)
        self.assertIn("mech_land_assault (Steam app 400490)", readme)
        self.assertIn("game6.tab and game6.arc", readme)
        self.assertTrue(package.check(self.zip)["ok"])

    def test_check_finds_a_broken_archive(self):
        self.export()
        bad = self.zip + ".bad.zip"
        with zipfile.ZipFile(self.zip) as a, zipfile.ZipFile(bad, "w") as b:
            for n in a.namelist():
                b.writestr(n, a.read(n).replace(b"TAB\0", b"TAX\0", 1) if n.endswith("game6.tab") else a.read(n))
        res = package.check(bad)
        self.assertFalse(res["ok"])
        self.assertTrue(any(p.startswith("archive dlc_win64/mech_land_assault/arc/game6") for p in res["problems"]), res["problems"])

    def test_same_build_same_bytes(self):
        self.export()
        a = open(self.zip, "rb").read()
        self.export()
        self.assertEqual(hashlib.sha1(a).hexdigest(), hashlib.sha1(open(self.zip, "rb").read()).hexdigest())

    def test_check_finds_a_changed_file(self):
        self.export()
        bad = self.zip + ".bad.zip"
        with zipfile.ZipFile(self.zip) as a, zipfile.ZipFile(bad, "w") as b:
            for n in a.namelist():
                b.writestr(n, b"changed" if n.endswith("house.nl") else a.read(n))
        res = package.check(bad)
        self.assertFalse(res["ok"])
        self.assertTrue(any("house.nl" in p for p in res["problems"]))

    def test_bigger_world_needs_the_dll(self):
        proj = os.path.join(self.t, "proj.jc3proj")
        os.makedirs(proj)
        json.dump({"world": {"size": 65536, "origin": [-27648, -39936], "pda_size": 81920}}, open(os.path.join(proj, "project.json"), "w"))
        man = json.load(open(os.path.join(self.b, "manifest.json")))
        man["project_path"] = proj
        json.dump(man, open(os.path.join(self.b, "manifest.json"), "w"))
        with self.assertRaises(package.PackageError):                       # no recorded cull window
            self.export()
        os.makedirs(os.path.join(self.b, "work", "maps", "state"))
        json.dump({"ocean_mask_x": 5120.0, "ocean_mask_z": -26624.0}, open(os.path.join(self.b, "work", "maps", "state", "world_maps.json"), "w"))
        res = self.export()
        self.assertEqual(res["requires"]["dll"], "required")
        self.assertEqual(res["requires"]["ini"]["world_size"], EUROPE_PROVEN)
        self.assertIn("ocean_mask_x=5120", zipfile.ZipFile(self.zip).read("README.txt").decode())

    def test_failed_build_is_refused(self):
        b = make_build(os.path.join(self.t, "bad"), "x", {"a.bin": b"1"}, checks="failed")
        with self.assertRaises(package.PackageError):
            package.export(b, self.zip, vanilla=fake_vanilla(), log=lambda s: None)

    def test_merger_takes_the_zip_as_a_mod(self):
        """A player with the merger drops the zip into special-mods: with the DLC the variant replaces the default copy."""
        self.export()
        for v, want in ((fake_vanilla(), OURS_WAVES), (NoVanilla(), wave_map((500, 520, 9)))):
            root = tempfile.mkdtemp(dir=self.t)
            lay = core.Layout(root, os.path.join(root, "dropzone"), os.path.join(root, "special-mods"))
            os.makedirs(lay.mods)
            shutil.copy(self.zip, os.path.join(lay.mods, "my_isle.zip"))
            rep = core.merge(lay, "p", v, profile={"mods": ["my_isle"], "picks": {}}, log=lambda s: None)
            self.assertEqual(rep["errors"], [])
            got = tree(lay.staging("p"))
            self.assertEqual(got[WAVES], want)
            self.assertEqual(sorted(got), ["locations/world.bin", "locations/world_locations/my_isle/house.nl", WAVES])
            self.assertEqual(rep["mods"][0].get("dlc_variants"), ["mech_land_assault"] if want == OURS_WAVES else None)


class MergerVariants(unittest.TestCase):
    def test_bad_dlc_variants_are_ignored_with_a_warning(self):
        with tempfile.TemporaryDirectory() as t:
            for bad in ({"../x": "a"}, {"mla": "../../etc"}, ["mla"]):
                with open(os.path.join(t, "mod.json"), "w") as f:
                    json.dump({"dlc_variants": bad}, f)
                w = []
                self.assertNotIn("dlc_variants", core._read_meta(t, w))
                self.assertTrue(w)


SMALL_DLC = os.path.join(package.WS, "..", "dlc_win64", "w901_scorpiongun", "arc")


@unittest.skipUnless(os.path.isfile(os.path.join(SMALL_DLC, "game0.tab")), "needs the game's w901_scorpiongun DLC")
class ArchiveWriter(unittest.TestCase):
    def test_rebuilds_a_dlc_archive_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(tab_archive.selftest(SMALL_DLC, 0, t), (True, True, 8))


REAL_BUILD = os.path.join(package.WS, "build", "hm_island")
REAL_DB = os.path.join(package.WS, "build", "assets.db")


@unittest.skipUnless(os.path.isfile(os.path.join(REAL_BUILD, "manifest.json")) and os.path.isfile(REAL_DB),
                     "needs build/hm_island and build/assets.db")
class RealIsland(unittest.TestCase):
    """hm_island against this PC's vanilla: the merger with the zip gives the build's own files back (the index moved)."""

    def test_round_trip_through_the_merger(self):
        with tempfile.TemporaryDirectory() as t:
            z = os.path.join(t, "hm_island_pkg.zip")
            res = package.export(REAL_BUILD, z, log=lambda s: None, root=t)
            self.assertTrue(package.check(z)["ok"])
            self.assertEqual(res["warnings"], [])
            v = Vanilla(REAL_DB)
            try:
                lay = core.Layout(t, os.path.join(t, "dropzone"), os.path.join(t, "special-mods"))
                os.makedirs(lay.mods)
                os.replace(z, os.path.join(lay.mods, "hm_island_pkg.zip"))
                rep = core.merge(lay, "p", v, profile={"mods": ["hm_island_pkg"], "picks": {}}, log=lambda s: None)
                man = json.load(open(os.path.join(REAL_BUILD, "manifest.json")))
                want = {rel.lower(): v_["sha1"] for rel, v_ in man["files"].items() if "/" in rel and rel != IDX}
                got = {e["path"]: e["sha1"] for e in rep["paths"]}
                if v.has_dlc("mech_land_assault"):
                    self.assertEqual({k: got[k] for k in want}, want)       # with the DLC: the copies built on it, as the build made them
                self.assertEqual(set(got) - set(want), {"locations/world.bin"})
            finally:
                v.close()


if __name__ == "__main__":
    unittest.main()
