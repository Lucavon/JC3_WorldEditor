"""python -E -P tools/editor/test_sculpt_reuse.py : a sculpted ground is replayed once per process and goes on into the next state of its log (native._Open, `jc3_h_relog`),
and says what a fresh replay says: after a stroke more, one less, one put in before the roads' own strokes, over other heights, and after a log that is refused."""
import gc
import json
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "re"), HERE]
import native  # noqa: E402
import terrain_gen as tg  # noqa: E402
import terrain_sculpt3d as ts  # noqa: E402
import test_t6  # noqa: E402

X0, Z0 = tg.worldlayout.cell_origin(1, 5)
CX, CZ = X0 + 1024.0, Z0 + 1024.0


class Hill:
    seed = 1

    def __init__(self, up=0.0):
        self.up = up

    def __call__(self, x, z):
        return tg.SEA + 80.0 + self.up + 25.0 * np.sin((np.asarray(x) - CX) / 60.0) * np.cos((np.asarray(z) - CZ) / 45.0)


def strokes():
    """An extrusion, a wall, a dig, a smooth: overlapping, so each reads what the ones before left."""
    y = float(Hill()(CX, CZ))
    n = (0.0, 1.0, 0.0)
    line = lambda x, z, dx, dz, k, up: [((x + dx * i, y + up, z + dz * i), n) for i in range(k)]      # noqa: E731
    return ts.kernel_strokes([("add", {"radius": 9.0}, line(CX, CZ, 2.0, 0.5, 14, 4.0)), ("dig", {"radius": 6.0}, line(CX + 6, CZ - 8, 0.0, 2.0, 9, 6.0)),
                              ("smooth", {"radius": 8.0, "strength": 0.8}, line(CX + 4, CZ - 2, 2.0, 0.0, 8, 8.0)), ("add", {"radius": 5.0}, line(CX + 20, CZ + 4, 0.0, 1.5, 8, 9.0)),
                              ("tunnel", {"radius": 4.0, "param": 0.5}, line(CX - 12, CZ + 2, 2.0, 0.0, 16, 3.0))])


class Reuse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ground, cls.L = test_t6.baked(Hill(), step=4.0), strokes()
        r = np.random.default_rng(5)
        cls.P = np.stack([r.uniform(CX - 40, CX + 60, 60000), r.uniform(tg.SEA + 50, tg.SEA + 130, 60000), r.uniform(CZ - 40, CZ + 50, 60000)], -1)

    def setUp(self):
        native.forget()
        gc.collect()
        self.calls, call = [], native.call

        def spy(what, fn, *a):
            if what in ("jc3_h_open", "jc3_h_relog"):
                self.calls.append(what)
            return call(what, fn, *a)
        native.call = spy
        self.addCleanup(setattr, native, "call", call)

    def field(self, *k, ground=None):
        return ts.Sculpt3dField(ground or self.ground, "\n".join(self.L[i] for i in k) + "\n")

    def says(self, H):
        s = H.native()
        return s.solid(self.P) + (s(self.P[:, 0], self.P[:, 2]), s.solid_resid(self.P[:4000]), np.asarray(s.solid_info()[1]), s.solid_info()[0])

    def fresh(self, *k, ground=None):
        native.forget()
        gc.collect()
        self.assertFalse([o for o in native._Open.sculpted if o.h], "a sculpted ground is still open")
        self.calls.clear()
        r = self.says(self.field(*k, ground=ground))
        self.assertEqual(self.calls, ["jc3_h_open"])
        return r

    def same(self, a, b):
        for x, y in zip(a, b):
            np.testing.assert_array_equal(x, y)

    def test_one_replay_for_all_who_ask(self):
        """The field, a second field of the same log over the same heights read again, a sampler of its own: one handle, open until the last lets go."""
        a, b = self.field(0, 1), self.field(0, 1, ground=test_t6.baked(Hill(), step=4.0))
        s, t, own = a.native(), b.native(), native.HSampler(a)
        self.assertEqual(self.calls, ["jc3_h_open"])
        self.assertTrue(s._k is t._k is own._k)
        s.close(), a.__dict__.pop("_ns")
        native.forget()
        self.assertGreater(float(t(np.array([CX + 10.0]), np.array([CZ + 2.0]))[0]), float(self.ground(CX + 10.0, CZ + 2.0)) + 1.0)     # (still the rock)

    def test_the_next_log_goes_on(self):
        steps = ((0, 1), (0, 1, 2), (0, 1), (0, 1, 4), (0, 1, 2, 4), (0, 1, 2, 3, 4), (3, 4), (0, 1, 2, 3, 4))
        got, H = [], None
        for k in steps:
            H = None                                           # noqa: F841 (the state before is let go, as the live run lets its field go)
            H = self.field(*k)
            got.append(self.says(H))
        self.assertEqual(self.calls, ["jc3_h_open"] + ["jc3_h_relog"] * (len(steps) - 1))
        del H
        self.assertTrue(all(not np.array_equal(a[0], b[0]) for a, b in zip(got, got[1:])), "two states of the log say the same: the strokes are no test")
        for k, g in zip(steps, got):
            with self.subTest(strokes=k):
                self.same(g, self.fresh(*k))

    def test_a_ground_in_use_is_left_alone(self):
        a = self.field(0, 1)
        was = self.says(a)
        now = self.says(self.field(0, 1, 2))
        self.assertEqual(self.calls, ["jc3_h_open"] * 2)
        self.same(was, self.says(a))
        a = None
        self.same(now, self.fresh(0, 1, 2))

    def test_other_heights_are_replayed(self):
        self.says(self.field(0, 1))
        up = test_t6.baked(Hill(up=3.0), step=4.0)
        now = self.says(self.field(0, 1, ground=up))
        self.assertEqual(self.calls, ["jc3_h_open"] * 2)
        self.same(now, self.fresh(0, 1, ground=up))

    def test_a_refused_log_leaves_nothing_behind(self):
        """The error is the fresh replay's, naming the line; the next log starts anew."""
        self.says(self.field(0, 1))
        bad = ts.Sculpt3dField(self.ground, "\n".join([self.L[0], self.L[1], json.dumps(dict(json.loads(self.L[2]), vs=0.25))]) + "\n")
        with self.assertRaisesRegex(native.NativeError, "line 3: .*voxel size"):
            bad.native()
        self.same(self.says(self.field(0, 1, 2)), self.fresh(0, 1, 2))


if __name__ == "__main__":
    unittest.main()
