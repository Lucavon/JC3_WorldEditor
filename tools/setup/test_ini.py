"""inifile.py (the targeted jc3mod.ini editor) and ini_plan.py (the installer's overview and merge). Files only in a temp folder."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ini_plan  # noqa: E402
import inifile  # noqa: E402


def template():
    return ini_plan.read_text(ini_plan.TEMPLATE)[0]


def is_subsequence(a, b):
    """Every line of a appears in b, in order."""
    it = iter(b)
    return all(any(x == y for y in it) for x in a)


OLD_INI = ("; my notes\r\n"
           "[waves]\r\n"
           "enabled=1\r\n"
           "wind_speed_scale=3.5 ; storm\r\n"
           "\r\n"
           "[dropzone]\r\n"
           "; old default\r\n"
           "over_dlc=0\r\n"
           "priority=100\r\n"
           "\r\n"
           "[my_tool]\r\n"
           "thing=7\r\n"
           "\r\n"
           "[teleport]\r\n"
           "enabled=1\r\n"
           "key1=F5\r\n"
           "pos1=-9586 1030 6293\r\n")


class IniFile(unittest.TestCase):
    def test_set_existing_keeps_everything_else(self):
        before = "[other]\r\nx=1 ; keep\r\n[dropzone]\r\n; comment\r\nover_dlc=0 ; why\r\npriority=100\r\n"
        self.assertEqual(inifile.set_value(before, "dropzone", "over_dlc", "1"), before.replace("over_dlc=0 ; why", "over_dlc=1 ; why"))
        self.assertEqual(inifile.set_value("[a]\nover_dlc=0\n[dropzone]\nover_dlc = 0\n", "dropzone", "over_dlc", 1),
                         "[a]\nover_dlc=0\n[dropzone]\nover_dlc = 1\n")

    def test_insert_top_end_and_new_section(self):
        self.assertEqual(inifile.set_value("[dropzone]\npriority=100\n", "dropzone", "over_dlc", "1"), "[dropzone]\nover_dlc=1\npriority=100\n")
        self.assertEqual(inifile.set_value("[a]\r\nk=1\r\n", "dropzone", "over_dlc", "1"), "[a]\r\nk=1\r\n\r\n[dropzone]\r\nover_dlc=1\r\n")
        self.assertEqual(inifile.set_value("", "dropzone", "over_dlc", "1"), "[dropzone]\nover_dlc=1\n")
        self.assertEqual(inifile.set_value("[a]\nk=1\n\n\n[b]\nz=2\n", "a", "n", "5", where="end", comment=["why", ""]),
                         "[a]\nk=1\n; why\n;\nn=5\n\n\n[b]\nz=2\n")
        self.assertEqual(inifile.set_value("[a]\r\nk=1", "a", "n", "5", where="end"), "[a]\r\nk=1\r\nn=5")
        self.assertEqual(inifile.set_value("[a]\r\nk=1\r\n", "a", "n", "5", where="end"), "[a]\r\nk=1\r\nn=5\r\n")

    def test_values_are_read_like_the_dll(self):
        t = "﻿[Mods]\nPaths = mods\\island;mods\\two\nq=\"a b\"\nn=12 ; twelve\nbad=x\n[mods]\npaths=second\n"
        self.assertEqual(inifile.get(t, "mods", "paths"), "mods\\island;mods\\two")        # no inline comments, first section wins, case ignored
        self.assertEqual(inifile.get(t, "mods", "q"), "a b")
        self.assertEqual(inifile.get_int(t, "mods", "n"), 12)
        self.assertEqual(inifile.get_int(t, "mods", "bad"), 0)
        self.assertEqual(inifile.get_int(t, "mods", "none", 7), 7)
        self.assertIsNone(inifile.get(t, "nope", "paths"))
        self.assertEqual(inifile.set_value(t, "mods", "paths", "x"), t.replace("Paths = mods\\island;mods\\two", "Paths = x"))
        self.assertEqual(inifile.get("[a]\n;k=1\n", "a", "k"), None)                        # a commented-out key is no key

    def test_parse(self):
        secs = inifile.parse("junk=1\n[a]\n; about a\n; more\nk=1\n\n; loose\n\n; about n\nn=2\n;x=3\n[b]\n")
        self.assertEqual([s["name"] for s in secs], ["a", "b"])
        self.assertEqual(secs[0]["comment"], ["about a", "more"])
        self.assertEqual([(k["key"], k["value"], k["comment"]) for k in secs[0]["keys"]], [("k", "1", ["about a", "more"]), ("n", "2", ["about n"])])
        self.assertEqual(secs[1]["keys"], [])

    def test_decode(self):
        self.assertEqual(inifile.decode(b"[a]\nk=\xc3\xa4\n")[1], "utf-8")
        text, codec = inifile.decode(b"[a]\nk=\xe4\n")
        self.assertEqual(codec, "latin-1")
        self.assertEqual(text.encode(codec), b"[a]\nk=\xe4\n")
        with self.assertRaises(ValueError):
            inifile.decode(b"\xff\xfe[\x00a\x00")


class Meta(unittest.TestCase):
    def test_meta_and_template_agree(self):
        meta = ini_plan.load_meta()
        secs = {s["name"]: s for s in inifile.parse(template())}
        self.assertEqual(sorted(secs), sorted(meta["sections"]), "every section of mod/jc3mod.ini needs an entry in mod/jc3mod.meta.json, and the reverse")
        groups = {g["id"] for g in meta["groups"]}
        for name, m in meta["sections"].items():
            keys = {k["key"] for k in secs[name]["keys"]}
            self.assertIn(m["group"], groups, name)
            self.assertIn(m["when"], ("live", "restart"), name)
            for k in [m.get("switch")] + m.get("toggles", []) + m.get("fields", []):
                if k is not None:
                    self.assertIn(k, keys, "[%s] %s is named in the meta file but is not a key of the template" % (name, k))
        for r in meta["recommended"]:
            if r.get("offer"):          # a feature the template ships off (new features ship with enabled=0) and the setup offers to switch on
                self.assertNotEqual(inifile.get(template(), r["section"], r["key"]), r["value"], "an offer changes the template's value")
            else:
                self.assertEqual(inifile.get(template(), r["section"], r["key"]), r["value"], "a recommended value must be the template's own")

    def test_gates_are_on_in_the_template(self):
        meta = ini_plan.load_meta()
        for name, m in meta["sections"].items():
            if m.get("gate"):
                self.assertEqual(inifile.get_int(template(), name, m["switch"]), 1, name)


class Plan(unittest.TestCase):
    def test_fresh_install_is_the_template(self):
        t = template()
        self.assertEqual(ini_plan.apply(t, None, {"recommended": []}), t, "with the offers unticked a fresh install is the template")
        offers = [(r["section"], r["key"], r["value"]) for r in ini_plan.load_meta()["recommended"] if r.get("offer")]
        on = ini_plan.apply(t)                                                                  # the offers are ticked unless unticked
        for sec, key, value in offers:
            self.assertEqual(inifile.get(on, sec, key), value, "[%s] %s" % (sec, key))
        self.assertEqual(sum(1 for a, b in zip(t.split("\n"), on.split("\n")) if a != b), len(offers))
        self.assertEqual([r["id"] for r in ini_plan.model(t)["recommended"]], ["%s.%s" % (s, k) for s, k, _ in offers])
        new = ini_plan.apply(t, None, {"set": {"fast_start.skip_intro": "1", "coords.enabled": "1"}, "recommended": []})
        self.assertEqual(inifile.get(new, "fast_start", "skip_intro"), "1")
        self.assertEqual(inifile.get(new, "coords", "enabled"), "1")
        self.assertEqual(sum(1 for a, b in zip(t.split("\n"), new.split("\n")) if a != b), 2)
        m = ini_plan.model(t)
        self.assertEqual(m["mode"], "fresh")
        self.assertEqual(sum(len(g["sections"]) for g in m["groups"]), len(inifile.parse(t)))
        dz = next(s for g in m["groups"] for s in g["sections"] if s["name"] == "dropzone")
        self.assertTrue(dz["on"])
        with self.assertRaises(ValueError):
            ini_plan.apply(t, None, {"set": {"world_size.enabled": "1"}})
        with self.assertRaises(ValueError):
            ini_plan.apply(t, None, {"set": {"nope.enabled": "1"}})

    def test_update_keeps_the_players_file(self):
        t = template()
        new = ini_plan.apply(t, OLD_INI)
        self.assertNotIn("\n", new.replace("\r\n", ""), "CRLF file: every line, added ones too, ends in CRLF")
        self.assertTrue(is_subsequence([l for l in OLD_INI.split("\r\n") if l != "over_dlc=0"], new.split("\r\n")), "the player's lines stay, in order")
        self.assertEqual(inifile.get(new, "waves", "wind_speed_scale"), "3.5 ; storm")
        self.assertEqual(inifile.get(new, "waves", "enabled"), "1")
        self.assertEqual(inifile.get(new, "teleport", "pos1"), "-9586 1030 6293")
        self.assertEqual(inifile.get(new, "my_tool", "thing"), "7")
        self.assertEqual(inifile.get(new, "dropzone", "over_dlc"), "1")                       # the recommended change
        self.assertEqual(inifile.get(new, "waves", "amplitude_scale"), "1")                   # a key the old file lacked
        self.assertEqual(inifile.get(new, "level_design", "enabled"), "1")                    # a section the old file lacked
        for s in inifile.parse(t):
            for k in s["keys"]:
                self.assertIsNotNone(inifile.get(new, s["name"], k["key"]), "[%s] %s" % (s["name"], k["key"]))
        mine = OLD_INI + "\r\n[world_size]\r\nenabled=1\r\nsize=65536\r\n"                    # the editor's section: not completed, not touched
        new = ini_plan.apply(t, mine)
        self.assertEqual(inifile.section_block(new, "world_size"), ["[world_size]", "enabled=1", "size=65536"])
        ws = next(s for g in ini_plan.model(t, mine)["groups"] for s in g["sections"] if s["name"] == "world_size")
        self.assertEqual((ws["state"], ws["readonly"]), ("kept", True))
        self.assertEqual({k["state"] for k in ws["keys"]}, {"kept", "absent"})
        self.assertEqual(ini_plan.apply(t, new), new, "a second run changes nothing")
        self.assertEqual(ini_plan.apply(t, t), t, "the template itself needs no change")

    def test_recommended_can_be_unticked(self):
        t = template()
        new = ini_plan.apply(t, OLD_INI, {"recommended": []})
        self.assertEqual(inifile.get(new, "dropzone", "over_dlc"), "0")
        new = ini_plan.apply(t, OLD_INI, {"recommended": ["dropzone.over_dlc"], "set": {"waves.enabled": "0"}})
        self.assertEqual(inifile.get(new, "dropzone", "over_dlc"), "1")
        self.assertEqual(inifile.get(new, "waves", "enabled"), "0")

    def test_offers_are_made_once(self):
        """A player who has the key decided already: an update keeps sculpt3d off, where the fix (over_dlc) is offered every time."""
        t = template()
        mine = inifile.set_value(OLD_INI + "\r\n[sculpt3d]\r\nenabled=0\r\n", "dropzone", "over_dlc", "0")
        ids = [r["id"] for r in ini_plan.model(t, mine)["recommended"]]
        self.assertNotIn("sculpt3d.enabled", ids)
        self.assertIn("sculpt3d_live.enabled", ids, "a section the file lacks is still offered")
        new = ini_plan.apply(t, mine)
        self.assertEqual(inifile.get(new, "sculpt3d", "enabled"), "0")
        self.assertEqual(inifile.get(new, "sculpt3d_live", "enabled"), "1")
        self.assertEqual(ini_plan.apply(t, new), new, "a second run changes nothing")

    def test_model_of_an_update(self):
        m = ini_plan.model(template(), OLD_INI)
        self.assertEqual(m["mode"], "update")
        self.assertEqual([r["id"] for r in m["recommended"]], ["dropzone.over_dlc", "sculpt3d.enabled", "sculpt3d_live.enabled", "place_tool.enabled"],
                         "the fix, and the offers of the sections this old file lacks")
        self.assertIn({"section": "my_tool", "key": "thing", "value": "7"}, m["unknown"])
        self.assertIn({"section": "teleport", "key": "key1", "value": "F5"}, m["unknown"])      # commented out in the template: the player's own
        secs = {s["name"]: s for g in m["groups"] for s in g["sections"]}
        self.assertEqual(secs["waves"]["state"], "changed")                # it gains keys
        self.assertEqual(secs["dropzone"]["state"], "recommended")
        self.assertEqual(secs["level_design"]["state"], "new")
        self.assertTrue(secs["waves"]["on"])
        self.assertFalse(secs["dropzone"]["on"])
        wind = next(k for k in secs["waves"]["keys"] if k["key"] == "wind_speed_scale")
        self.assertEqual((wind["state"], wind["differs"], wind["shown"]), ("kept", True, "field"))
        self.assertGreater(m["counts"]["new"], 50)

    def test_world_size_sets_round_trip(self):
        """tools/editor/ini_world.py's key sets through the same editor: europe then off gives the template's section back."""
        sys.path.insert(0, os.path.join(ini_plan.WS, "tools", "editor"))
        import ini_world
        t = template()
        eu = t
        for k, v in ini_world.SETS["europe"].items():
            eu = inifile.set_value(eu, "world_size", k, v, where="end")
        self.assertEqual(inifile.get(eu, "world_size", "origin_z"), "-39936")
        self.assertEqual(len(eu.split("\n")), len(t.split("\n")), "every key of the set is in the template: no line is added")
        off = eu
        for k, v in ini_world.SETS["off"].items():
            off = inifile.set_value(off, "world_size", k, v, where="end")
        self.assertEqual(off, t)

    def test_install_writes_a_backup(self):
        d = tempfile.mkdtemp(prefix="jc3_ini_")
        try:
            ini = os.path.join(d, "jc3mod.ini")
            r = ini_plan.install(ini, tag="0.1.0")
            self.assertEqual((r["mode"], r["changed"], r["backup"]), ("fresh", True, None))
            with open(ini, "rb") as f:
                self.assertEqual(f.read(), ini_plan.apply(template()).encode("utf-8"), "a fresh install is the template with the offers taken")
            with open(ini, "wb") as f:
                f.write(OLD_INI.encode("utf-8").replace(b"storm", b"st\xfcrm"))            # not UTF-8: bytes must survive
            r = ini_plan.install(ini, tag="0.1.0", dry_run=True)
            self.assertTrue(r["changed"])
            self.assertFalse(os.path.exists(ini + ".before-0.1.0"))
            r = ini_plan.install(ini, tag="0.1.0")
            self.assertEqual(r["backup"], ini + ".before-0.1.0")
            with open(r["backup"], "rb") as f:
                self.assertIn(b"over_dlc=0", f.read())
            with open(ini, "rb") as f:
                raw = f.read()
            self.assertIn(b"st\xfcrm", raw)
            self.assertIn(b"over_dlc=1", raw)
            self.assertFalse(ini_plan.install(ini, tag="0.1.1")["changed"])
            self.assertFalse(os.path.exists(ini + ".before-0.1.1"))
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
