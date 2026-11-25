"""UF-3: the check behind the editor's warning about foreign files in the dropzone. Stand-in game root, never the real dropzone.
Run from workspace/:  python -m unittest tools.modmerge.test_folder_check"""
import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from modmerge import core, folder_check, install  # noqa: E402
from modmerge.test_modmerge import QUIET, FakeVanilla, put  # noqa: E402

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
BASE = os.path.join(WS, "build", "uf3_test")


class Check(unittest.TestCase):
    def setUp(self):
        self.root = os.path.join(BASE, self.id().split(".")[-1])
        if os.path.exists(self.root):
            shutil.rmtree(self.root)
        os.makedirs(os.path.join(self.root, "dropzone"))
        self.lay = core.Layout(self.root)
        self.v = FakeVanilla({"global/vanilla.bin": b"VANILLA"}, {})

    def installed(self):
        put(os.path.join(self.lay.mods, "m"), "locations/x/a.nl", b"AAAA")
        put(os.path.join(self.lay.mods, "m"), "textures/t.ddsc", b"TT")
        core.write_profile(self.lay, "p", ["m"]) if hasattr(core, "write_profile") else self._profile()
        install.install(self.lay, "p", self.v, log=QUIET)

    def _profile(self):
        os.makedirs(self.lay.profiles, exist_ok=True)
        core.wj(os.path.join(self.lay.profiles, "p.json"), {"mods": ["m"], "picks": {}})

    def dz(self, rel, data=b"x"):
        put(self.lay.dropzone, rel, data)

    def test_clean_after_an_install(self):
        self.installed()
        r = folder_check.check(self.lay, self.v)
        self.assertEqual((r["state"], r["foreign"], r["changed"], r["missing"]), ("clean", [], [], []))
        self.assertEqual(r["profile"], "p")

    def test_empty_dropzone_without_a_record_is_clean(self):
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "clean")

    def test_no_game_folder(self):
        shutil.rmtree(self.lay.dropzone)
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "no_game")

    def test_a_foreign_file(self):
        self.installed()
        self.dz("Global/Other_Mod.ddsc")
        r = folder_check.check(self.lay, self.v)
        self.assertEqual((r["state"], r["foreign"]), ("foreign", ["Global/Other_Mod.ddsc"]))

    def test_no_record_and_files_are_foreign(self):
        self.dz("global/mod.bin")
        self.assertEqual(folder_check.check(self.lay, self.v)["foreign"], ["global/mod.bin"])

    def test_the_editors_own_live_files_are_not_foreign(self):
        self.installed()
        for rel in ("editor/entities/jc3mod_live/slot_0001.ee", "locations/world_locations/jc3mod_live/house.nl",
                    "editor/live/houses/house.locadd.bin", "editor/live/proj/k.ee"):
            self.dz(rel)
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "clean")

    def test_the_live_tools_write_where_the_check_expects(self):
        """If a live tool starts writing elsewhere, the warning would fire after every live edit: this fails first."""
        sys.path.insert(0, os.path.join(WS, "tools", "editor"))
        import live_house
        loc, files, add = live_house.paths("h", self.lay.dropzone)
        for p in files + [add]:
            key = core.norm(os.path.relpath(p, self.lay.dropzone).replace("\\", "/"))
            self.assertTrue(folder_check.is_own_live(key), key)
        src = open(os.path.join(WS, "tools", "editor", "live_ee.py"), encoding="utf-8").read()
        self.assertIn('editor/entities/jc3mod_live', src)
        self.assertIn('"editor/live/"', src)

    def test_junk_and_readmes_are_not_foreign(self):
        self.installed()
        for rel in ("desktop.ini", "textures/Thumbs.db", "README.txt", "notes.md"):
            self.dz(rel)
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "clean")
        self.dz("textures/notes.txt")               # inside a game folder a text file could be data
        self.assertEqual(folder_check.check(self.lay, self.v)["foreign"], ["textures/notes.txt"])

    def test_the_games_own_file_is_not_foreign(self):
        self.dz("videos/corona_video.bikc", b"")
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "clean")

    def test_a_copy_of_a_vanilla_file_does_nothing(self):
        self.dz("global/vanilla.bin", b"VANILLA")
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "clean")
        self.dz("global/vanilla.bin", b"CHANGED")
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "foreign")

    def test_a_managed_file_changed_in_size(self):
        self.installed()
        self.dz("locations/x/a.nl", b"LONGER FILE")
        r = folder_check.check(self.lay, self.v)
        self.assertEqual((r["state"], r["changed"]), ("foreign", ["locations/x/a.nl"]))

    def test_same_size_is_not_hashed_at_startup(self):
        self.installed()
        self.dz("locations/x/a.nl", b"BBBB")
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "clean")

    def test_an_old_record_without_sizes(self):
        self.installed()
        rec = core.rj(self.lay.record)
        for v in rec["files"].values():
            v.pop("size", None)
        core.wj(self.lay.record, rec)
        self.dz("locations/x/a.nl", b"LONGER FILE")
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "clean")

    def test_a_missing_managed_file(self):
        self.installed()
        os.remove(os.path.join(self.lay.dropzone, "textures", "t.ddsc"))
        self.assertEqual(folder_check.check(self.lay, self.v)["missing"], ["textures/t.ddsc"])

    def test_interrupted_install(self):
        self.installed()
        core.wj(self.lay.journal, {"ops": []})
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "interrupted")

    def test_move_and_restore(self):
        self.installed()
        self.dz("global/mod.bin", b"MOD")
        self.dz("editor/live/houses/h.locadd.bin")
        stamp = folder_check.move_foreign(self.lay, log=QUIET)
        self.assertTrue(stamp)
        self.assertFalse(os.path.exists(os.path.join(self.lay.dropzone, "global", "mod.bin")))
        self.assertTrue(os.path.exists(os.path.join(self.lay.unmanaged, stamp, "global", "mod.bin")))
        self.assertTrue(os.path.exists(os.path.join(self.lay.dropzone, "editor", "live", "houses", "h.locadd.bin")), "own live files stay")
        self.assertTrue(os.path.exists(os.path.join(self.lay.dropzone, "locations", "x", "a.nl")), "managed files stay")
        self.assertEqual(folder_check.check(self.lay, self.v)["state"], "clean")
        self.assertEqual(folder_check.restore_foreign(self.lay, stamp, log=QUIET), 1)
        self.assertEqual(folder_check.check(self.lay, self.v)["foreign"], ["global/mod.bin"])

    def test_move_with_nothing_to_move(self):
        self.installed()
        self.assertEqual(folder_check.move_foreign(self.lay, log=QUIET), "")


if __name__ == "__main__":
    unittest.main()
