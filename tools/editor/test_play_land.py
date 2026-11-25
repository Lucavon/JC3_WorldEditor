"""Play landing (progress-log 2026-10-22 evening): game.py `tp --land` holds the player until the `ground` ray hits, then places him.
Offline: `send` is replaced by a scripted fake game (collision "streams in" after N ground polls); time is faked."""
import contextlib
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import game  # noqa: E402


class FakeGame:
    """Answers the harness commands used by game.tp --land. `ray_after` ground polls report ghf, then ray at `ray_y`."""

    def __init__(self, ray_after=3, ray_y=1180.0, falls=0, ray_noise=None):
        self.ray_after = ray_after
        self.ray_y = ray_y
        self.falls = falls  # placements that end below the ground (collision not really there yet)
        self.polls = 0
        self.lines = []
        self.pos = [0.0, 0.0, 0.0]
        self.gravity = "game"
        self.ray_noise = ray_noise or []
        self.now = 0.0

    def send(self, line, timeout=5.0):
        self.lines.append(line)
        w = line.split()
        if w[0] == "gravity":
            self.gravity = w[1]
            return {"ok": True}
        if w[0] == "tp":
            self.pos = [float(w[1]), float(w[2]), float(w[3])]
            return {"ok": True}
        if w[0] == "ground":
            self.polls += 1
            if self.polls <= self.ray_after:
                return {"ok": True, "points": [{"x": float(w[1]), "z": float(w[2]), "y": 1100.0, "src": "ghf"}]}
            y = self.ray_y + (self.ray_noise.pop(0) if self.ray_noise else 0.0)
            return {"ok": True, "points": [{"x": float(w[1]), "z": float(w[2]), "y": y, "src": "ray"}]}
        if w[0] == "status":
            pos = list(self.pos)
            if self.gravity == "game" and self.falls > 0:
                self.falls -= 1
                pos[1] = self.ray_y - 40.0
            return {"ok": True, "pos": pos, "player": True, "teleporting": False, "frames": 100}
        return {"ok": False, "error": "unknown " + line}

    def clock(self):
        return self.now

    def sleep(self, s):
        self.now += s


class LandTests(unittest.TestCase):
    def setUp(self):
        self.g = FakeGame()
        self._saved = (game.send, game.time.time, game.time.sleep)

    def tearDown(self):
        game.send, game.time.time, game.time.sleep = self._saved

    def install(self, g):
        self.g = g
        game.send, game.time.time, game.time.sleep = g.send, g.clock, g.sleep

    def test_waits_for_ray_then_places(self):
        self.install(FakeGame(ray_after=5, ray_y=1180.0))
        r = game.land(100.0, 200.0, 90.0)
        self.assertTrue(r["ok"], r)
        tps = [l for l in self.g.lines if l.startswith("tp ")]
        self.assertEqual(tps, ["tp 100 1181.00 200 instant 90"])
        self.assertEqual(self.g.gravity, "game")
        # no placement before the ray hit: the last ghf poll comes before the tp
        self.assertLess(max(i for i, l in enumerate(self.g.lines) if l.startswith("ground")), self.g.lines.index(tps[0]))
        self.assertEqual(r["tries"], 1)
        self.assertGreaterEqual(r["waited"], 5 * game.LAND_POLL_S)

    def test_needs_two_agreeing_rays(self):
        self.install(FakeGame(ray_after=0, ray_y=1180.0, ray_noise=[6.0, 0.0]))  # first ray 6 m off: collision still settling
        r = game.land(0.0, 0.0, 0.0)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["ground"], 1180.0)
        self.assertEqual(self.g.polls, 3)

    def test_timeout_keeps_him_held(self):
        self.install(FakeGame(ray_after=10 ** 6))
        r = game.land(0.0, 0.0, 0.0, timeout=10.0)
        self.assertFalse(r["ok"])
        self.assertTrue(r["held"])
        self.assertIn("did not load within 10 s", r["error"])
        self.assertFalse(any(l.startswith("tp ") or l == "gravity game" for l in self.g.lines), "never released")

    def test_sea_level_and_hint(self):
        self.install(FakeGame(ray_after=0, ray_y=1010.0))  # seabed under the target: he stands on the water
        r = game.land(0.0, 0.0, 0.0)
        self.assertTrue(r["ok"], r)
        self.assertEqual([l for l in self.g.lines if l.startswith("tp ")], ["tp 0 1025.00 0 instant 0"])
        self.install(FakeGame(ray_after=0, ray_y=1180.0))
        r = game.land(0.0, 0.0, 0.0, hint_y=1200.0)  # a bridge deck above the terrain
        self.assertEqual([l for l in self.g.lines if l.startswith("tp ")], ["tp 0 1201.00 0 instant 0"])

    def test_replaces_a_player_who_fell(self):
        self.install(FakeGame(ray_after=0, ray_y=1180.0, falls=1))
        said = []
        r = game.land(0.0, 0.0, 0.0, say=said.append)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["tries"], 2)
        self.assertEqual(len(said), 1)
        self.assertEqual(len([l for l in self.g.lines if l.startswith("tp ")]), 2)
        self.install(FakeGame(ray_after=0, falls=99))
        r = game.land(0.0, 0.0, 0.0, say=lambda m: None)
        self.assertFalse(r["ok"])
        self.assertIn("kept falling", r["error"])

    def test_tp_flag_sequence(self):
        """`tp X Y Z --land`: gravity off, tp load 25 m above the estimate, arrival wait, then the landing."""
        g = FakeGame(ray_after=2, ray_y=1180.0)
        self.install(g)
        real_wait = game.wait_status
        game.wait_status = lambda pred, timeout, what, interval=0.5: {"ok": True, "frames": 1, "pos": [1000.0, 1207.0, 2000.0], "player": True, "teleporting": False}
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = game.tp(["1000", "1182", "2000", "--heading", "45", "--land"])
        finally:
            game.wait_status = real_wait
        self.assertEqual(rc, 0)
        self.assertEqual(g.lines[0], "gravity off")
        self.assertEqual(g.lines[1], "tp 1000.0 1222.0 2000.0 load 45.0")
        self.assertIn("tp 1000 1181.00 2000 instant 45", g.lines)
        self.assertEqual(json.loads(out.getvalue())["ground"], 1180.0)
        self.assertEqual(g.lines.count("gravity game"), 1)


if __name__ == "__main__":
    unittest.main()
