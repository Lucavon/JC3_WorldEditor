"""setup_vanilla.py code digests (updater plan UP-4): a step whose code changed is stale, and so is every step after it; nothing else.

Runs on any PC: the game files and the outputs are stood in for (game_fp, exists), a changed tool is a changed digest (srckey.ast_digest
or the source of one function of setup_vanilla.py). Nothing is written: STATE is never saved (record() is not called)."""
import inspect
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import setup_vanilla as sv  # noqa: E402
import srckey  # noqa: E402

HEX = re.compile(r"^[0-9a-f]{40}$")


class CodeDigests(unittest.TestCase):
    def setUp(self):
        self._saved = (sv.game_fp, sv.exists, srckey.ast_digest, sv.inspect.getsource)
        sv.game_fp = lambda: "G"
        sv.exists = lambda p: True
        sv._CODE.clear()
        self.base = sv.code_digests()

    def tearDown(self):
        sv.game_fp, sv.exists, srckey.ast_digest, sv.inspect.getsource = self._saved
        sv._CODE.clear()

    def state(self, digests):
        return {"steps": {n: {"t": 1000.0 + i, "when": "", "how": "built", "seconds": 1, "game": "G", "code": digests[n]}
                          for i, n in enumerate(digests)}}

    def changed_after(self, patch):
        patch()
        sv._CODE.clear()
        now = sv.code_digests()
        return sorted(n for n in now if now[n] != self.base[n])

    def test_every_step_has_a_stable_digest(self):
        self.assertEqual(sorted(self.base), sorted(s.name for s in sv.STEPS))
        self.assertTrue(all(HEX.match(d) for d in self.base.values()))
        self.assertEqual(len(set(self.base.values())), len(self.base), "two steps share a digest")
        sv._CODE.clear()
        self.assertEqual(sv.code_digests(), self.base, "the same code gives the same digests")

    def test_what_the_walk_finds(self):
        def walk(name):
            funcs, consts, files = [sv.BY[name].fn], {}, set()
            sv._walk_code(sv.BY[name].fn, funcs, consts, files)
            return {f.__name__ for f in funcs}, set(consts), {srckey.rel(f) for f in files}
        funcs, consts, files = walk("extract")
        self.assertIn("read_arc", funcs, "a helper of this file it calls")
        self.assertIn("EXTRACT", consts, "a table of this file it reads")
        self.assertIn("re/asset_catalog.py", files, "a module it imports inside the function")
        self.assertNotIn("DB", consts, "absolute paths of this PC are not code")
        funcs, consts, files = walk("bridges")
        self.assertTrue({"re/b1_extract.py", "re/b1_analyze.py", "re/b1_table.py"} <= files, "scripts it runs as their own process")
        self.assertIn("build_hashdict", walk("hashdict")[0])

    def test_a_changed_script_stales_its_steps_and_those_after(self):
        real = srckey.ast_digest
        target = os.path.normcase(os.path.join(sv.RE, "navmesh.py"))
        srckey.ast_digest = lambda p: "changed" if os.path.normcase(os.path.abspath(p)) == target else real(p)
        self.assertEqual(self.changed_after(lambda: None), ["navmesh"], "only the step whose code reaches navmesh.py")
        st = self.state(self.base)
        self.assertEqual(sv.status(sv.BY["navmesh"], st, sv.BY)[0], "stale")
        self.assertEqual(sv.status(sv.BY["census"], st, sv.BY)[0], "ok")
        self.assertEqual([s.name for s in sv.plan(st, set(), set(), set())], ["navmesh"], "navmesh has no step after it")

    def test_a_changed_helper_stales_its_callers_and_their_followers(self):
        real = inspect.getsource
        sv.inspect.getsource = lambda f: real(f) + "    x = 1\n" if f is sv.read_arc else real(f)
        changed = self.changed_after(lambda: None)
        self.assertEqual(changed, ["extract", "templates"], "the two steps that call read_arc")
        todo = [s.name for s in sv.plan(self.state(self.base), set(), set(), set())]
        self.assertEqual(todo[:2], ["extract", "derived"], "derived comes after extract")
        self.assertIn("templates", todo)
        self.assertNotIn("assets_db", todo)
        self.assertNotIn("census", todo)

    def test_a_record_without_a_digest_is_not_judged(self):
        st = self.state(self.base)
        del st["steps"]["census"]["code"]
        self.assertEqual(sv.status(sv.BY["census"], st, sv.BY)[0], "ok", "made before digests were recorded: kept")
        st["steps"]["census"]["code"] = "0" * 40
        state, why = sv.status(sv.BY["census"], st, sv.BY)
        self.assertEqual(state, "stale")
        self.assertIn("code", why)

    def test_the_code_that_made_it_travels_with_an_export(self):
        src = sv.Source.__new__(sv.Source)
        src.code = {"census": "c" * 40}
        st = {"steps": {}}
        saved = sv.save_state
        sv.save_state = lambda s: None
        try:
            sv.record(st, "census", "imported", 1, code=src.code.get("census"))
            sv.record(st, "palette", "imported", 1, code=src.code.get("palette"))
        finally:
            sv.save_state = saved
        self.assertEqual(st["steps"]["census"]["code"], "c" * 40, "the other PC's code, not ours")
        self.assertEqual(st["steps"]["palette"]["code"], self.base["palette"], "an older export without digests: this PC's")


if __name__ == "__main__":
    unittest.main()
