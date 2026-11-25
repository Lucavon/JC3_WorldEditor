"""L1c: the merger's live install (install(..., live=True), finish_live, rollback(live=True)) against stand-in roots in
build/l1c_test/live/ (never the real dropzone). Run from workspace/:  python -m unittest tools.modmerge.test_live -v
"""
import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from modmerge import core, install  # noqa: E402
from modmerge.core import MergeError  # noqa: E402
from modmerge.test_modmerge import QUIET, Root, put, tree  # noqa: E402

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
BASE = os.path.join(WS, "build", "l1c_test", "live")

V1 = {"locations/x/props.nl": b"PROPS-1", "locations/x/gone.nl": b"GONE", "models/x/keep.lod": b"KEEP",
      "models/x/col_old.pfxc": b"COL-OLD"}
V2 = {"locations/x/props.nl": b"PROPS-2", "models/x/keep.lod": b"KEEP", "models/x/col_new.pfxc": b"COL-NEW"}


class Live(Root):
    def setUp(self):
        self.root = os.path.join(BASE, self.id().split(".")[-1])
        if os.path.exists(self.root):
            shutil.rmtree(self.root)
        os.makedirs(os.path.join(self.root, "dropzone"))
        self.lay = core.Layout(self.root)
        self.sm = self.lay.mods
        from modmerge.vanilla import FakeVanilla
        self.v = FakeVanilla({}, {})

    def publish(self, files):
        d = os.path.join(self.sm, "isle")
        if os.path.exists(d):
            shutil.rmtree(d)
        self.mod("isle", files)
        self.profile("p", ["isle"])

    def inst(self, files, **kw):
        self.publish(files)
        return install.install(self.lay, "p", self.v, log=QUIET, **kw)

    def dz(self):
        return tree(self.lay.dropzone)

    def want(self, files):
        import hashlib
        return {k.lower(): hashlib.sha1(v).hexdigest() for k, v in files.items()}

    def tmp_left(self):
        return [k for k in self.dz() if k.endswith(".mmtmp")]


class TestLiveInstall(Live):
    def test_replace_add_and_deferred_removals(self):
        self.inst(V1)
        p = self.inst(V2, live=True)
        dz = self.dz()
        self.assertEqual(sorted(p["deferred"]), ["locations/x/gone.nl", "models/x/col_old.pfxc"])
        self.assertEqual(dz["locations/x/props.nl"], self.want(V2)["locations/x/props.nl"])
        self.assertIn("models/x/col_new.pfxc", dz)
        self.assertIn("locations/x/gone.nl", dz, "removals wait for finish_live")
        self.assertEqual(self.tmp_left(), [])
        rec = core.rj(self.lay.record)
        self.assertTrue(rec["files"]["locations/x/gone.nl"]["pending_remove"])
        self.assertEqual(install.status(self.lay, log=QUIET), 0, "dropzone matches the record while removals are pending")
        self.assertEqual(install.pending(self.lay), p["deferred"])
        gone = install.finish_live(self.lay, log=QUIET)
        self.assertEqual(sorted(gone), sorted(p["deferred"]))
        self.assertEqual(self.dz(), self.want(V2))
        self.assertFalse(os.path.exists(install.pending_path(self.lay)))
        self.assertFalse(any(v.get("pending_remove") for v in core.rj(self.lay.record)["files"].values()))
        self.assertFalse(os.path.isdir(os.path.join(self.lay.dropzone, "locations", "x", "gone")))
        self.assertEqual(install.status(self.lay, log=QUIET), 0)
        install.finish_live(self.lay, log=QUIET)            # nothing pending: no-op
        install.rollback(self.lay, log=QUIET)               # the whole live install (incl. the finished removals) undone
        self.assertEqual(self.dz(), self.want(V1))
        self.assertEqual(set(core.rj(self.lay.record)["files"]), set(self.want(V1)))

    def test_rollback_before_finish(self):
        self.inst(V1)
        self.inst(V2, live=True)
        install.rollback(self.lay, log=QUIET)
        self.assertEqual(self.dz(), self.want(V1))
        self.assertEqual(install.pending(self.lay), [])
        self.assertEqual(install.finish_live(self.lay, log=QUIET), [])

    def test_game_running(self):
        """Normal install and rollback refuse while the game runs; live ones don't."""
        self.inst(V1)
        real, run = core.Layout.is_real_game, install.game_running
        core.Layout.is_real_game = lambda self: True
        install.game_running = lambda: True
        try:
            self.publish(V2)
            with self.assertRaisesRegex(MergeError, "running"):
                install.install(self.lay, "p", self.v, log=QUIET)
            self.assertEqual(self.dz(), self.want(V1), "a refused install changes nothing")
            install.install(self.lay, "p", self.v, log=QUIET, live=True)
            with self.assertRaisesRegex(MergeError, "running"):
                install.rollback(self.lay, log=QUIET)
            install.rollback(self.lay, log=QUIET, live=True)
            self.assertEqual(self.dz(), self.want(V1))
        finally:
            core.Layout.is_real_game, install.game_running = real, run

    def test_targets_never_missing(self):
        """Live: all temp copies exist before the first rename, and no managed target is ever absent (atomic swap)."""
        self.inst(V1)
        self.publish(V2)
        seen = []
        real = install._replace

        def check(src, dst, tries=8):
            for rel in ("locations/x/props.nl", "models/x/keep.lod", "locations/x/gone.nl", "models/x/col_old.pfxc"):
                self.assertTrue(os.path.exists(os.path.join(self.lay.dropzone, *rel.split("/"))), rel)
            self.assertTrue(os.path.exists(os.path.join(self.lay.dropzone, "models", "x", "col_new.pfxc.mmtmp")) or
                            os.path.exists(os.path.join(self.lay.dropzone, "models", "x", "col_new.pfxc")))
            seen.append(os.path.basename(dst))
            real(src, dst, tries)
        install._replace = check
        try:
            install.install(self.lay, "p", self.v, log=QUIET, live=True)
        finally:
            install._replace = real
        self.assertEqual(sorted(seen), ["col_new.pfxc", "props.nl"])

    def test_failure_mid_swap_rolls_back(self):
        self.inst(V1)
        self.publish(V2)
        real, n = install._replace, [0]

        def boom(src, dst, tries=8):
            n[0] += 1
            if n[0] == 2:
                raise OSError("simulated: target locked")
            real(src, dst, tries)
        install._replace = boom
        try:
            with self.assertRaises(OSError):
                install.install(self.lay, "p", self.v, log=QUIET, live=True)
        finally:
            install._replace = real
        self.assertEqual(self.dz(), self.want(V1))
        self.assertFalse(os.path.exists(self.lay.journal))
        self.assertEqual(install.pending(self.lay), [])

    def test_locked_target_retried(self):
        """A target the game holds open for a moment (PermissionError on rename) is retried."""
        self.inst(V1)
        self.publish(V2)
        real, n = os.replace, [0]

        def flaky(src, dst):
            if dst.startswith(self.lay.dropzone) and dst.endswith("props.nl") and n[0] < 2:
                n[0] += 1
                raise PermissionError("simulated: in use")
            return real(src, dst)
        install.os.replace = flaky
        try:
            install.install(self.lay, "p", self.v, log=QUIET, live=True)
        finally:
            install.os.replace = real
        self.assertEqual(n[0], 2)
        self.assertEqual(self.dz()["locations/x/props.nl"], self.want(V2)["locations/x/props.nl"])

    def test_normal_install_after_live_removes_pending(self):
        self.inst(V1)
        self.inst(V2, live=True)
        self.inst(V2)
        self.assertEqual(self.dz(), self.want(V2))
        self.assertFalse(os.path.exists(install.pending_path(self.lay)))

    def test_live_twice_keeps_pending(self):
        self.inst(V1)
        self.inst(V2, live=True)
        v3 = dict(V2, **{"locations/x/props.nl": b"PROPS-3"})
        p = self.inst(v3, live=True)
        self.assertEqual(sorted(p["deferred"]), ["locations/x/gone.nl", "models/x/col_old.pfxc"])
        install.finish_live(self.lay, log=QUIET)
        self.assertEqual(self.dz(), self.want(v3))
        install.rollback(self.lay, log=QUIET)               # one generation: back to V2 + the still-pending files
        self.assertEqual(set(self.dz()), set(self.want(V1)) | {"models/x/col_new.pfxc"})

    def test_only_removals(self):
        self.inst(V1)
        p = self.inst({k: v for k, v in V1.items() if k != "locations/x/gone.nl"}, live=True)
        self.assertEqual(p["deferred"], ["locations/x/gone.nl"])
        install.finish_live(self.lay, log=QUIET)
        self.assertNotIn("locations/x/gone.nl", self.dz())
        install.rollback(self.lay, log=QUIET)
        self.assertEqual(self.dz(), self.want(V1))

    def test_hand_edit_of_pending(self):
        self.inst(V1)
        self.inst(V2, live=True)
        put(self.lay.dropzone, "locations/x/gone.nl", b"HAND")
        with self.assertRaisesRegex(MergeError, "by hand"):
            install.finish_live(self.lay, log=QUIET)
        self.assertIn("locations/x/gone.nl", self.dz())
        install.finish_live(self.lay, force=True, log=QUIET)
        self.assertEqual(self.dz(), self.want(V2))
        install.rollback(self.lay, force=True, log=QUIET)
        self.assertEqual(self.dz()["locations/x/gone.nl"], self.want({"a": b"HAND"})["a"], "the hand edit is backed up")

    def test_finish_failure_restores(self):
        self.inst(V1)
        self.inst(V2, live=True)
        real, n = install._apply, [0]

        def boom(layout, op, bdir, profile):
            n[0] += 1
            if n[0] == 2:
                raise OSError("simulated")
            real(layout, op, bdir, profile)
        install._apply = boom
        try:
            with self.assertRaises(OSError):
                install.finish_live(self.lay, log=QUIET)
        finally:
            install._apply = real
        self.assertIn("locations/x/gone.nl", self.dz())
        self.assertIn("models/x/col_old.pfxc", self.dz())
        self.assertEqual(len(install.pending(self.lay)), 2, "still pending after a failed finish")
        self.assertFalse(os.path.exists(self.lay.journal))
        install.finish_live(self.lay, log=QUIET)
        self.assertEqual(self.dz(), self.want(V2))

    def test_refuses_move_unmanaged(self):
        self.inst(V1)
        self.publish(V2)
        with self.assertRaisesRegex(MergeError, "unmanaged"):
            install.install(self.lay, "p", self.v, log=QUIET, live=True, move_unmanaged=True)

    def test_dry_run_live(self):
        self.inst(V1)
        p = self.inst(V2, live=True, dry_run=True)
        self.assertEqual(self.dz(), self.want(V1))
        self.assertEqual(sorted(p["remove"]), ["locations/x/gone.nl", "models/x/col_old.pfxc"])


if __name__ == "__main__":
    unittest.main()
