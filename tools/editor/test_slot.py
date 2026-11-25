"""Game slot lease, Saves backup / restore, `waitfor` and the map-movie wait of `start` in tools/game.py (docs/harness.md "Game slot lease").
Offline: the slot file, the Saves folder and the backup folder are temp dirs, "sessions" are sleeping child processes whose pid
stands in for the Claude session (JC3_SLOT_SESSION_PID / the patched session_pid), the game is faked with a patched game_pid."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import game  # noqa: E402

GAME_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "game.py")


def put(path, text, mode="w"):
    with open(path, mode) as f:
        f.write(text)


def get(path):
    with open(path) as f:
        return f.read()


def _rec():
    with open(game.SAVES_REC, encoding="utf-8") as f:
        return json.load(f)


def sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])


class SlotBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="slot_test_")
        self.saved = (game.SLOT_FILE, game.game_pid, game.session_pid, game.slot_fingerprint, game.SAVES_BACKUPS, game.SAVES_REC)
        game.SLOT_FILE = os.path.join(self.tmp, "slot.json")
        game.SAVES_BACKUPS = os.path.join(self.tmp, "rev_backup")
        game.SAVES_REC = os.path.join(self.tmp, "game_saves.json")
        self.game_running = [None]
        self.fp = [{"dropzone": {"files": 1, "bytes": 1, "newest": 1}, "ini_sha1": "a"}]
        self.sess = {}                                   # thread name -> session pid
        game.game_pid = lambda: self.game_running[0]
        game.session_pid = lambda: self.sess.get(threading.current_thread().name, self.sess.get("*"))
        game.slot_fingerprint = lambda: json.loads(json.dumps(self.fp[0]))
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()
        (game.SLOT_FILE, game.game_pid, game.session_pid, game.slot_fingerprint, game.SAVES_BACKUPS, game.SAVES_REC) = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def session(self, name="*"):
        p = sleeper()
        self.procs.append(p)
        self.sess[name] = p.pid
        return p

    def acq(self, wp, wait=0.0, prio=0, allow=False):
        return game.slot_acquire(wp, wait, prio, allow)


class LeaseTests(SlotBase):
    def test_free_slot_is_granted_and_idempotent(self):
        self.session()
        r = self.acq("a")
        self.assertTrue(r["ok"] and r["state"] == "granted")
        self.assertTrue(self.acq("a")["ok"])
        st = game.slot_status()
        self.assertEqual(st["lease"]["wp"], "a")

    def test_second_session_is_busy_and_not_queued(self):
        self.session("t1")
        self.session("t2")
        self.sess["*"] = self.sess["t1"]
        self.assertTrue(self.acq("a")["ok"])
        self.sess["*"] = self.sess["t2"]
        r = self.acq("b")
        self.assertEqual((r["ok"], r["state"], r["owner"]["wp"]), (False, "busy", "a"))
        self.assertEqual(game.slot_status()["queue"], [])

    def test_fifo_and_priority_with_blocked_waiters(self):
        for n in ("A", "B", "C", "D"):
            self.session(n)
        results = {}

        def worker(name, prio, delay):
            time.sleep(delay)
            results[name] = (time.time(), self.acq(name.lower(), 20, prio))
        self.sess["*"] = self.sess["A"]
        self.assertTrue(self.acq("a")["ok"])
        threading.current_thread().name = "MainT"
        ths = [threading.Thread(target=worker, args=(n, p, d), name=n) for n, p, d in (("B", 0, 0.0), ("C", 0, 0.4), ("D", 5, 0.8))]
        [t.start() for t in ths]
        time.sleep(1.8)
        st = game.slot_status()
        self.assertEqual([q["wp"] for q in st["queue"]], ["d", "b", "c"])          # priority first, then arrival
        order = []
        for n in ("D", "B", "C"):
            self.sess["*"] = self.sess["A"] if not order else self.sess[order[-1]]
            self.assertTrue(game.slot_release(order[-1].lower() if order else "a", "", False)["ok"])
            deadline = time.time() + 10
            while n not in results and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(results[n][1]["ok"], results.get(n))
            order.append(n)
        [t.join(10) for t in ths]
        self.assertEqual(order, ["D", "B", "C"])

    def test_dead_owner_session_is_reclaimed(self):
        a = self.session("t1")
        self.session("t2")
        self.sess["*"] = self.sess["t1"]
        self.assertTrue(self.acq("a")["ok"])
        a.kill()
        a.wait()
        self.sess["*"] = self.sess["t2"]
        r = self.acq("b")
        self.assertTrue(r["ok"])
        evs = [h["ev"] for h in game.slot_status()["last_events"]]
        self.assertIn("lease_reclaimed", evs)

    def test_owner_without_session_lapses_after_ttl(self):
        self.sess["*"] = None
        old = game.SLOT_NO_SESSION_TTL_S
        game.SLOT_NO_SESSION_TTL_S = 0.2
        try:
            self.assertTrue(self.acq("a")["ok"])
            self.assertEqual(self.acq("b")["state"], "busy")
            time.sleep(0.4)
            self.assertTrue(self.acq("b")["ok"])
        finally:
            game.SLOT_NO_SESSION_TTL_S = old

    def test_reused_pid_is_not_the_owner(self):
        self.session()
        self.assertTrue(self.acq("a")["ok"])
        st = game.slot_load()
        st["lease"]["session_t"] = 12345                 # the process at that pid started at another time
        game.slot_save(st)
        self.assertIsNone(game.slot_status()["lease"])

    def test_non_owner_cannot_release_force_can(self):
        self.session("t1")
        self.session("t2")
        self.sess["*"] = self.sess["t1"]
        self.acq("a")
        self.sess["*"] = self.sess["t2"]
        r = game.slot_release("b", "", False)
        self.assertFalse(r["ok"])
        self.assertTrue(game.slot_release("a", "stuck", True)["ok"])
        self.assertIsNone(game.slot_status()["lease"])

    def test_preconditions_game_running_and_freeze(self):
        self.session()
        self.game_running[0] = 4242
        r = self.acq("a")
        self.assertEqual(r["state"], "refused")
        self.assertIn("running", r["reason"])
        self.assertTrue(self.acq("a", allow=True)["ok"])
        game.slot_release("a", "", False)
        self.game_running[0] = None
        game.slot_policy("freeze", "user froze it")
        r = self.acq("a")
        self.assertEqual(r["state"], "refused")
        self.assertIn("frozen", r["reason"])
        game.slot_policy("unfreeze", None)
        self.assertTrue(self.acq("a")["ok"])

    def test_release_with_game_running_warns(self):
        self.session()
        self.acq("a")
        self.game_running[0] = 77
        r = game.slot_release("a", "", False)
        self.assertTrue(r["ok"] and r["game_running"] and "warning" in r)

    def test_grant_reserves_the_free_slot_for_one_wp(self):
        self.session("t1")
        self.session("t2")
        game.slot_policy("grant", ("vip", 600.0))
        self.sess["*"] = self.sess["t1"]
        r = self.acq("other")
        self.assertEqual(r["state"], "busy")
        self.assertIn("reserved for vip", r["reason"])
        self.sess["*"] = self.sess["t2"]
        self.assertTrue(self.acq("vip")["ok"])
        self.assertIsNone(game.slot_load()["reserved"])

    def test_reservation_expires(self):
        self.session()
        game.slot_policy("grant", ("vip", 0.2))
        time.sleep(0.4)
        self.assertTrue(self.acq("other")["ok"])

    def test_changes_since_last_release_are_reported(self):
        self.session()
        self.acq("a")
        game.slot_release("a", "", False)
        self.fp[0]["dropzone"]["files"] = 9                  # somebody touched the dropzone outside the protocol
        r = self.acq("b")
        self.assertTrue(r["ok"])
        self.assertEqual(r["changed_since_last_release"], {"since_release_by": "a", "ini": False, "dropzone": True})

    def test_dead_cli_waiter_is_dropped(self):
        self.session()
        st = game.slot_load()
        st["queue"].append({"wp": "ghost", "session_pid": self.sess["*"], "session_t": 0, "cli_pid": 99999999, "prio": 0, "seq": 1, "since": time.time(), "beat": time.time()})
        game.slot_save(st)
        self.assertEqual(game.slot_status()["queue"], [])

    def test_stale_mutex_directory_is_removed(self):
        self.session()
        lock = game.SLOT_FILE + ".lock"
        os.makedirs(lock)
        old = time.time() - 60
        os.utime(lock, (old, old))
        self.assertTrue(self.acq("a")["ok"])

    def test_concurrent_acquires_never_overlap(self):
        for n in "WXYZ":
            self.session(n)
        iv = []

        def run(n):
            r = self.acq("wp" + n, 60)
            t0 = time.time()
            self.assertTrue(r["ok"], r)
            time.sleep(0.15)
            iv.append((t0, time.time()))
            self.assertTrue(game.slot_release("wp" + n, "", False)["ok"])
        ths = [threading.Thread(target=run, args=(n,), name=n) for n in "WXYZ"]
        [t.start() for t in ths]
        [t.join(60) for t in ths]
        iv.sort()
        self.assertEqual(len(iv), 4)
        for a, b in zip(iv, iv[1:]):
            self.assertLessEqual(a[1], b[0] + 0.001)

    def test_enforce_gate(self):
        self.session("t1")
        self.session("t2")
        self.sess["*"] = self.sess["t1"]
        self.assertIsNone(game.slot_gate("start", []))                       # off by default: nothing changes
        game.slot_policy("enforce", True)
        self.assertIn("nobody holds", game.slot_gate("start", []))
        self.acq("a")
        self.assertIsNone(game.slot_gate("start", []))
        self.assertIsNone(game.slot_gate("stop", ["--if-started"]))          # the SessionEnd hook is never blocked
        self.assertIsNone(game.slot_gate("tp", ["0", "0", "0"]))             # only start / stop / restart / run are gated
        self.sess["*"] = self.sess["t2"]
        self.assertIn("held by a", game.slot_gate("stop", []))
        os.environ["JC3_SLOT_WP"] = "a"
        try:
            self.assertIsNone(game.slot_gate("stop", []))                    # same WP name from another shell of the same work
        finally:
            del os.environ["JC3_SLOT_WP"]

    def test_cli_round_trip(self):
        p = self.session()
        env = dict(os.environ, JC3_SLOT_FILE=game.SLOT_FILE, JC3_SLOT_SESSION_PID=str(p.pid))

        def cli(*a):
            r = subprocess.run([sys.executable, GAME_PY, "slot", *a], capture_output=True, text=True, env=env)
            return r.returncode, json.loads(r.stdout.strip().splitlines()[-1])
        rc, j = cli("acquire", "x", "--allow-running")
        self.assertEqual((rc, j["state"]), (0, "granted"))
        env["JC3_SLOT_SESSION_PID"] = str(self.session("o").pid)
        rc, j = cli("acquire", "y", "--allow-running")
        self.assertEqual((rc, j["state"]), (1, "busy"))
        rc, j = cli("status")
        self.assertEqual(j["lease"]["wp"], "x")
        rc, j = cli("release", "y")
        self.assertEqual(rc, 1)
        rc, j = cli("force-release", "test")
        self.assertEqual(rc, 0)


class SavesTests(SlotBase):
    def setUp(self):
        super().setUp()
        self.saves = os.path.join(self.tmp, "Saves")
        os.makedirs(os.path.join(self.saves, "0"))
        self.write("0/slot1.sav", "one")
        self.write("0/slot2.sav", "two")
        self.write("profile.dat", "p")
        os.environ["JC3_SAVES_DIR"] = self.saves

    def tearDown(self):
        os.environ.pop("JC3_SAVES_DIR", None)
        super().tearDown()

    def write(self, rel, text):
        p = os.path.join(self.saves, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        put(p, text)

    def quiet(self, f, *a, **k):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return f(*a, **k)

    def test_round_trip_restores_exactly_the_backup_and_archives_the_test_saves(self):
        rec = self.quiet(game.saves_backup, "t1")
        self.assertTrue(os.path.isdir(rec["backup"]))
        game.saves_note_pid(1234)
        self.write("0/slot1.sav", "CHANGED BY THE TEST")
        self.write("0/new_autosave.sav", "x")
        os.remove(os.path.join(self.saves, "profile.dat"))
        rc = self.quiet(game.saves_restore, 1234, False)
        self.assertEqual(rc, 0)
        self.assertEqual(get(os.path.join(self.saves, "0/slot1.sav")), "one")
        self.assertTrue(os.path.exists(os.path.join(self.saves, "profile.dat")))
        self.assertFalse(os.path.exists(os.path.join(self.saves, "0/new_autosave.sav")))
        after = [d for d in os.listdir(game.SAVES_BACKUPS) if d.startswith("saves_after_t1")]
        self.assertEqual(len(after), 1)
        self.assertEqual(get(os.path.join(game.SAVES_BACKUPS, after[0], "0/slot1.sav")), "CHANGED BY THE TEST")
        self.assertEqual(self.quiet(game.saves_restore, 1234, False), 1)           # already restored: refuses a second time

    def test_refuses_a_foreign_game_an_old_backup_and_a_missing_record(self):
        self.assertEqual(self.quiet(game.saves_restore, 1, False), 1)               # no record
        rec = self.quiet(game.saves_backup, "t2")
        game.saves_note_pid(500)
        self.write("0/slot1.sav", "user played")
        self.assertEqual(self.quiet(game.saves_restore, 999, False), 1)             # another game process
        self.assertEqual(get(os.path.join(self.saves, "0/slot1.sav")), "user played")
        self.assertEqual(self.quiet(game.saves_restore, None, False), 1)            # game already gone: stop cannot know
        rec["created"] -= 48 * 3600
        put(game.SAVES_REC, json.dumps(rec))
        self.assertEqual(self.quiet(game.saves_restore, 500, False), 1)             # 48 h old
        self.assertEqual(get(os.path.join(self.saves, "0/slot1.sav")), "user played")
        self.assertEqual(self.quiet(game.saves_restore, None, True, True), 0)       # explicit + force

    def test_explicit_restore_and_running_game(self):
        self.quiet(game.saves_backup, "t3")
        self.write("0/slot2.sav", "changed")
        self.game_running[0] = 31
        self.assertEqual(self.quiet(game.saves_restore, None, False, True), 1)      # the game is running
        self.game_running[0] = None
        self.assertEqual(self.quiet(game.saves_restore, None, False, True), 0)
        self.assertEqual(get(os.path.join(self.saves, "0/slot2.sav")), "two")

    def test_fresh_backup_never_overwrites_an_older_one(self):
        a = self.quiet(game.saves_backup, "same")["backup"]
        b = self.quiet(game.saves_backup, "same")["backup"]
        self.assertNotEqual(a, b)
        self.assertTrue(os.path.isdir(a) and os.path.isdir(b))

    def test_name_is_validated(self):
        self.assertIsNone(self.quiet(game.saves_backup, "../evil"))
        self.assertIsNone(self.quiet(game.saves_backup, ""))

    def loud(self, f, *a, **k):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = f(*a, **k)
        return rc, buf.getvalue()

    def test_profile_files_are_left_as_the_game_wrote_them_and_named(self):
        for rel in ("0/achievements", "0/brag_scores", "0/player_save_data", "0/CooldownList"):
            self.write(rel, "baseline " + rel)
        self.quiet(game.saves_backup, "cs")
        game.saves_note_pid(77)
        self.write("0/achievements", "rewritten by the game")                 # profile: differs -> skipped
        os.remove(os.path.join(self.saves, "0/brag_scores"))                  # profile: missing -> skipped (not brought back)
        self.write("0/player_save_data", "rewritten too")
        self.write("0/statistics_pending", "new profile file")                # profile extra -> skipped (not removed)
        self.write("0/slot1.sav", "TEST CHANGED A REAL SAVE")                 # real save -> restored
        self.write("0/extra_autosave.sav", "x")                               # real extra -> removed
        rc, out = self.loud(game.saves_restore, 77, False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(get(os.path.join(self.saves, "0/slot1.sav")), "one")
        self.assertFalse(os.path.exists(os.path.join(self.saves, "0/extra_autosave.sav")))
        self.assertEqual(get(os.path.join(self.saves, "0/achievements")), "rewritten by the game")
        self.assertFalse(os.path.exists(os.path.join(self.saves, "0/brag_scores")))
        self.assertTrue(os.path.exists(os.path.join(self.saves, "0/statistics_pending")))
        self.assertEqual(get(os.path.join(self.saves, "0/CooldownList")), "baseline 0/CooldownList")   # identical -> not touched
        for name in ("achievements", "brag_scores", "player_save_data", "statistics_pending"):
            self.assertIn(name, out)                                          # the output names what was skipped
        self.assertNotIn("CooldownList", out.split("left as the game wrote them")[-1])
        self.assertEqual(sorted(_rec()["skipped"]), ["achievements", "brag_scores", "player_save_data", "statistics_pending"])
        self.assertTrue(_rec()["restored"])

    def test_include_profile_restores_exactly_the_old_way(self):
        self.write("0/achievements", "baseline")
        self.quiet(game.saves_backup, "cs2")
        self.write("0/achievements", "rewritten")
        self.write("0/statistics_pending", "new")
        rc, out = self.loud(game.saves_restore, None, False, True, True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(get(os.path.join(self.saves, "0/achievements")), "baseline")
        self.assertFalse(os.path.exists(os.path.join(self.saves, "0/statistics_pending")))
        self.assertNotIn("left as the game wrote them", out)

    def test_files_with_the_same_content_are_not_rewritten(self):
        self.quiet(game.saves_backup, "cs3")
        p = os.path.join(self.saves, "0/slot2.sav")
        os.utime(p, (1_000_000_000, 1_000_000_000))                           # same bytes, other mtime: a rewrite by the game
        rc, out = self.loud(game.saves_restore, None, False, True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(int(os.path.getmtime(p)), 1_000_000_000)             # untouched: Steam sees no change
        self.assertIn("0 files restored, 0 removed", out)

    def test_profile_names_match_in_any_folder_and_only_by_exact_name(self):
        self.write("deep/er/achievements", "b")
        self.write("0/achievements.bak", "b")
        self.quiet(game.saves_backup, "cs4")
        self.write("deep/er/achievements", "changed")
        self.write("0/achievements.bak", "changed")
        rc, out = self.loud(game.saves_restore, None, False, True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(get(os.path.join(self.saves, "deep/er/achievements")), "changed")       # skipped by basename
        self.assertEqual(get(os.path.join(self.saves, "0/achievements.bak")), "b")               # a different name: restored

    def test_saves_dir_default_is_under_documents(self):
        os.environ.pop("JC3_SAVES_DIR")
        d = game.saves_dir()
        self.assertTrue(d.endswith(os.path.join("Square Enix", "Just Cause 3", "Saves")), d)
        os.environ["JC3_SAVES_DIR"] = self.saves


class SteamWaitTests(unittest.TestCase):
    """start's diagnosis of a Steam dialog (Cloud conflict) that keeps the game from launching, from Steam's console log."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="steamlog_")
        self.log = os.path.join(self.tmp, "console_log.txt")
        os.environ["JC3_STEAM_LOG"] = self.log

    def tearDown(self):
        os.environ.pop("JC3_STEAM_LOG", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, *lines):
        put(self.log, "\n".join(lines) + "\n")

    def test_cloud_conflict_is_named(self):
        self.write("[2026-10-30 15:54:01] ExecuteSteamURL: \"steam://rungameid/225540\"",
                   "[2026-10-30 15:54:02] GameAction [AppID 225540, ActionID 12] : LaunchApp changed task to SynchronizingCloud with \"\"",
                   "[2026-10-30 15:54:02] GameAction [AppID 225540, ActionID 12] : LaunchApp waiting for user response to SynchronizingCloud \"cloudconflict\"")
        self.assertEqual(game.steam_wait_reason(), "Steam is waiting for the user (SynchronizingCloud cloudconflict)")

    def test_progress_after_the_dialog_clears_it_and_other_apps_are_ignored(self):
        self.write("[2026-10-30 15:54:02] GameAction [AppID 225540, ActionID 12] : LaunchApp waiting for user response to SynchronizingCloud \"cloudconflict\"",
                   "[2026-10-30 15:55:00] GameAction [AppID 225540, ActionID 12] : LaunchApp changed task to ProcessingInstallScript with \"\"",
                   "[2026-10-30 15:56:00] GameAction [AppID 1079800, ActionID 3] : LaunchApp waiting for user response to Something \"x\"")
        self.assertIsNone(game.steam_wait_reason())

    def test_old_dialog_before_this_launch_is_not_blamed(self):
        self.write("[2026-10-30 15:54:02] GameAction [AppID 225540, ActionID 12] : LaunchApp waiting for user response to SynchronizingCloud \"cloudconflict\"")
        since = time.mktime(time.strptime("2026-10-30 18:00:00", "%Y-%m-%d %H:%M:%S"))
        self.assertIsNone(game.steam_wait_reason(since))
        self.assertIsNotNone(game.steam_wait_reason(since - 3 * 3600))

    def test_no_log_is_none(self):
        os.environ["JC3_STEAM_LOG"] = os.path.join(self.tmp, "missing.txt")
        self.assertIsNone(game.steam_wait_reason())


class CloudSettleTests(unittest.TestCase):
    """The restore waits for Steam's exit upload (cloud_log.txt) so it cannot rewrite Saves while Steam reads them."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cloudlog_")
        self.log = os.path.join(self.tmp, "cloud_log.txt")
        os.environ["JC3_STEAM_CLOUD_LOG"] = self.log
        self.t0 = time.time()

    def tearDown(self):
        os.environ.pop("JC3_STEAM_CLOUD_LOG", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def line(self, text, app=225540):
        put(self.log, "[%s] [AppID %d] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), app, text), "a")

    def test_waits_until_every_file_is_uploaded(self):
        self.line("Starting sync (up,AC Exit,)")
        self.line("Need to upload file Square Enix/x/achievements")
        self.line("Need to upload file Square Enix/x/brag_scores")
        self.line("Upload batch initiated, ID: 1, ChangeNumber: 9, App Build ID: 2")
        self.line("Upload OK for file Square Enix/x/achievements")

        def finish():
            time.sleep(1.5)
            self.line("Upload OK for file Square Enix/x/brag_scores")
        threading.Thread(target=finish).start()
        t = time.time()
        r = game.steam_cloud_settle(self.t0, timeout=30)
        self.assertTrue(r["exit_sync"] and r["complete"])
        self.assertGreaterEqual(time.time() - t, 1.4)

    def test_failure_lines_count_as_finished(self):
        self.line("Starting sync (up,AC Exit,)")
        self.line("Need to upload file Square Enix/x/achievements")
        self.line("Upload Failure for file Square Enix/x/achievements")
        self.assertTrue(game.steam_cloud_settle(self.t0, timeout=10)["complete"])

    def test_exit_sync_without_uploads_is_finished(self):
        self.line("Starting sync (up,AC Exit,)")
        self.line("Currently already synced to global change number '5', should be nothing to download")
        self.line("Upload complete in build list")
        self.assertTrue(game.steam_cloud_settle(self.t0, timeout=10)["complete"])

    def test_no_exit_sync_gives_up_after_appear_s(self):
        t = time.time()
        r = game.steam_cloud_settle(self.t0, timeout=30, appear_s=1.0)
        self.assertEqual((r["exit_sync"], r["complete"]), (False, True))
        self.assertLess(time.time() - t, 5)

    def test_an_older_exit_sync_or_another_app_is_not_mistaken_for_this_one(self):
        self.line("Starting sync (up,AC Exit,)", app=1079800)
        self.line("Need to upload file x", app=1079800)
        r = game.steam_cloud_settle(self.t0 + 100, timeout=30, appear_s=1.0)          # 'since' later than every line
        self.assertFalse(r["exit_sync"])

    def test_unfinished_upload_times_out_without_hanging(self):
        self.line("Starting sync (up,AC Exit,)")
        self.line("Need to upload file Square Enix/x/achievements")
        t = time.time()
        r = game.steam_cloud_settle(self.t0, timeout=2.5)
        self.assertEqual((r["exit_sync"], r["complete"]), (True, False))
        self.assertLess(time.time() - t, 8)

    def test_missing_log_is_not_an_error(self):
        os.environ["JC3_STEAM_CLOUD_LOG"] = os.path.join(self.tmp, "nope.txt")
        self.assertTrue(game.steam_cloud_settle(self.t0, timeout=5)["complete"])


class WaitforTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="waitfor_")
        self.log = os.path.join(self.tmp, "x.log")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_match_fail_timeout_and_from_end(self):
        put(self.log, "start\nstep 1\n")
        self.assertEqual(game.waitfor(self.log, r"^step 1", None, 5, 0.05, False)["line"], "step 1")
        r = game.waitfor(self.log, "done", None, 0.3, 0.05, False)
        self.assertEqual((r["ok"], r["why"]), (False, "timeout"))
        put(self.log, "Traceback (most recent call last)\n", "a")
        r = game.waitfor(self.log, "done", "Traceback", 5, 0.05, False)
        self.assertEqual((r["ok"], r["why"]), (False, "fail pattern"))
        r = game.waitfor(self.log, "step 1", None, 0.3, 0.05, True)                # from-end ignores the old lines
        self.assertFalse(r["ok"])

    def test_waits_for_a_line_written_later(self):
        put(self.log, "a\n")
        threading.Timer(0.4, lambda: put(self.log, "done in 3 s\n", "a")).start()
        t0 = time.time()
        r = game.waitfor(self.log, r"^done in", "Error", 10, 0.05, True)
        self.assertTrue(r["ok"])
        self.assertLess(time.time() - t0, 3)

    def test_missing_file_times_out_cleanly(self):
        r = game.waitfor(os.path.join(self.tmp, "nope.log"), "x", None, 0.2, 0.05, False)
        self.assertEqual(r["why"], "timeout")

    def test_cli_exit_codes(self):
        put(self.log, "ready\n")
        r = subprocess.run([sys.executable, GAME_PY, "waitfor", self.log, "ready", "--timeout", "5"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(json.loads(r.stdout)["ok"])
        r = subprocess.run([sys.executable, GAME_PY, "waitfor", self.log, "never", "--timeout", "0.3", "--interval", "0.1"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)


class FakeGame:
    """The harness side of `start`: every reply `start` needs; `map status` replies come from `maps` (the last one repeats)."""

    def __init__(self, maps):
        self.maps, self.lines = list(maps), []
        self.frames = 0

    def send(self, line, timeout=5.0):
        self.lines.append(line)
        if line == "status":
            self.frames += 40
            return {"ok": True, "player": True, "teleporting": False, "fast_travel_pending": False, "frames": self.frames, "pos": [1.0, 2.0, 3.0]}
        if line == "map status":
            m = self.maps.pop(0) if len(self.maps) > 1 else self.maps[0]
            if isinstance(m, Exception):
                raise m
            return m
        return {"ok": True}


READY = {"ok": True, "map": {"visible": False, "ready": True}}
NOT_READY = {"ok": True, "map": {"visible": False, "ready": False}}
OLD_DLL = {"ok": True, "map": {"visible": False, "center": [0, 0]}}


class MapReadyTests(SlotBase):
    def setUp(self):
        super().setUp()
        self.saved2 = (game.send, game.archive_logs, game.MARKER, game.MAP_READY_WAIT_S, game.MAP_READY_ATTACH_S, os.startfile)
        self.launches = []
        self.saves = os.path.join(self.tmp, "Saves")
        os.makedirs(self.saves)
        put(os.path.join(self.saves, "slot1.sav"), "one")
        os.environ["JC3_SAVES_DIR"] = self.saves
        game.archive_logs = lambda: None
        game.MARKER = os.path.join(self.tmp, "harness_game.json")
        os.startfile = self.launches.append

    def tearDown(self):
        os.environ.pop("JC3_SAVES_DIR", None)
        (game.send, game.archive_logs, game.MARKER, game.MAP_READY_WAIT_S, game.MAP_READY_ATTACH_S, os.startfile) = self.saved2
        super().tearDown()

    def fake(self, *maps):
        f = FakeGame(maps)
        game.send = f.send
        return f

    def launch_gives_pid(self, pid=42):
        """no game at the first look, the launched one at the second"""
        seq = [None]
        game.game_pid = lambda: seq.pop() if seq else pid

    def start(self, *a, **k):
        o = io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
            r = game.start(30.0, 10.0, *a, **k)
        return r, o.getvalue().splitlines()

    def test_ready_at_once_does_not_wait(self):
        f = self.fake(READY)
        state, waited = game.wait_map_ready(5.0)
        self.assertEqual(state, "ready")
        self.assertLess(waited, 0.2)
        self.assertEqual(f.lines, ["map status"])

    def test_waits_until_the_movie_is_there(self):
        f = self.fake(NOT_READY, NOT_READY, READY)
        self.assertEqual(game.wait_map_ready(5.0)[0], "ready")
        self.assertEqual(len(f.lines), 3)

    def test_timeout_is_a_result_not_an_error(self):
        self.fake(NOT_READY)
        t0 = time.time()
        state, waited = game.wait_map_ready(0.3)
        self.assertEqual(state, "timeout")
        self.assertGreaterEqual(waited, 0.3)
        self.assertLess(time.time() - t0, 2.0)

    def test_old_dll_is_not_waited_for(self):
        for reply in (OLD_DLL, {"ok": False, "error": "unknown command"}, {"ok": True}):
            f = self.fake(reply)
            self.assertEqual(game.wait_map_ready(60.0)[0], "no-report")
            self.assertEqual(f.lines, ["map status"])

    def test_pipe_error_while_the_game_runs_is_retried(self):
        self.game_running[0] = 42
        f = self.fake(game.Unreachable("busy"), READY)
        self.assertEqual(game.wait_map_ready(5.0)[0], "ready")
        self.assertEqual(len(f.lines), 2)

    def test_game_going_away_is_an_error(self):
        self.game_running[0] = None
        self.fake(game.Unreachable("gone"))
        with self.assertRaises(TimeoutError):
            game.wait_map_ready(5.0)

    def test_start_reports_ready_and_keeps_its_last_line(self):
        self.launch_gives_pid()
        f = self.fake(NOT_READY, READY)
        r, lines = self.start()
        self.assertEqual(r, 0)
        self.assertEqual(self.launches, ["steam://rungameid/" + str(game.APP_ID)])
        self.assertTrue(lines[-1].startswith("in game after"), lines[-1])
        self.assertTrue(lines[-2].startswith("map: ready"), lines[-2])
        self.assertGreater(f.lines.index("map status"), max(i for i, l in enumerate(f.lines) if l == "status"))

    def test_start_timeout_does_not_fail_the_start(self):
        game.MAP_READY_WAIT_S = 0.3
        self.launch_gives_pid()
        self.fake(NOT_READY)
        r, lines = self.start()
        self.assertEqual(r, 0)
        self.assertIn("did not load", lines[-2])
        self.assertTrue(lines[-1].startswith("in game after"))

    def test_start_on_an_old_dll_does_not_hang(self):
        game.MAP_READY_WAIT_S = 60.0
        self.launch_gives_pid()
        f = self.fake(OLD_DLL)
        t0 = time.time()
        r, lines = self.start()
        self.assertEqual(r, 0)
        self.assertLess(time.time() - t0, 5.0)
        self.assertIn("does not report", lines[-2])
        self.assertEqual(f.lines.count("map status"), 1)

    def test_start_on_a_running_game_waits_only_briefly(self):
        game.MAP_READY_WAIT_S, game.MAP_READY_ATTACH_S = 60.0, 0.3
        self.game_running[0] = 42
        self.fake(NOT_READY)
        t0 = time.time()
        r, lines = self.start()
        self.assertEqual(r, 0)
        self.assertLess(time.time() - t0, 5.0)
        self.assertEqual(self.launches, [])
        self.assertIn("did not load", lines[-2])

    def test_start_with_a_saves_backup(self):
        game.MAP_READY_WAIT_S = 0.3
        for maps in ((READY,), (NOT_READY,)):     # the record is right whichever way the wait ends
            self.launch_gives_pid(42)
            self.fake(*maps)
            r, _ = self.start(saves="t1")
            self.assertEqual(r, 0)
            rec = _rec()
            self.assertEqual(rec["name"], "t1")
            self.assertEqual(rec["game_pid"], 42)
            self.assertTrue(os.path.exists(os.path.join(rec["backup"], "slot1.sav")))

    def test_start_under_slot_enforcement(self):
        f = self.fake(READY)
        self.session()
        o = io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
            game.slot_policy("enforce", True)
            self.assertNotEqual(game.main(["start"]), 0)     # no lease: refused before any launch or harness call
            self.assertEqual((self.launches, f.lines), ([], []))
            self.assertEqual(self.acq("wp")["state"], "granted")
            self.launch_gives_pid()
            self.assertEqual(game.main(["start", "--timeout", "30"]), 0)
        self.assertEqual(len(self.launches), 1)
        self.assertIn("map status", f.lines)


if __name__ == "__main__":
    unittest.main()
