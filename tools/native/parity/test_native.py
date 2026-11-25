"""The kernel loader and the small wrappers (tools/re/native.py, native_raster.py): the kernels are required, so what must work is the errors.

    python -E -P tools/native/parity/test_native.py [-v]

* a missing DLL, a CPU without AVX2 and a DLL of another ABI are one clear error each (never a silent other path);
* a kernel that panics raises NativeError with its text; a memory fault raises KernelCrash;
* every reference lock is in date (Python that still stands beside a kernel has not changed since the two were matched);
* current.json names the Rust sources of every component (the cache keys read them);
* the wrappers take what their docstrings say and nothing else, and a few values that follow from the definitions come out (the kernels' own bits are proved
  by the crates' tests against recorded cases, and by the corpus: tools/bench/oracle.py)."""
import os
import subprocess
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
RE = os.path.join(WS, "tools", "re")
sys.path.insert(0, RE)
import earth_vec  # noqa: E402
import native  # noqa: E402
import native_raster  # noqa: E402
import srckey  # noqa: E402


def run_py(code, fault=None):
    env = dict(os.environ)
    for k in ("JC3_NATIVE_FAULT", "JC3_NATIVE_ANNOUNCED", "PYTHONPATH"):
        env.pop(k, None)
    if fault:
        env["JC3_NATIVE_FAULT"] = fault
    return subprocess.run([sys.executable, "-E", "-P", "-c", "import sys; sys.path.insert(0, %r)\nimport native, numpy as np\n%s" % (RE, code)], env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", cwd=WS)


ENVELOPE = "h = np.zeros((4, 4), np.float32); native.lower_envelope(h, 1.0, 1.5, 2.5, 1, 0); print('DONE')"


class Loader(unittest.TestCase):
    def test_the_dll_loads_and_names_its_sources(self):
        native.lib()
        for c in ("core", "patch", "nav", "raster", "landmark"):
            self.assertRegex(native.kernel_digest(c), r"^[0-9a-f]{16}$")
        self.assertEqual(sorted(srckey.KERNELS.values()), ["core", "landmark", "nav", "patch", "raster"])

    def test_every_lock_is_in_date(self):
        self.assertEqual(native.stale_locks(), [], "Python beside these kernels changed: bring the kernel in line, then `python tools/re/native.py lock --renew`")

    def test_no_dll_is_an_error_that_says_what_to_do(self):
        for fault, text in (("nodll", "is missing"), ("noavx2", "AVX2"), ("badabi", "ABI")):
            r = run_py(ENVELOPE, fault)
            self.assertNotEqual(r.returncode, 0, fault)
            self.assertNotIn("DONE", r.stdout)
            self.assertIn("NativeError", r.stderr, fault)
            self.assertIn(text, r.stderr, fault)
            if fault != "noavx2":
                self.assertIn("tools/native/build.py", r.stderr, fault)

    def test_a_panic_is_an_error_with_the_kernels_text(self):
        r = run_py("try:\n    " + ENVELOPE.replace("; ", "\n    ") + "\nexcept native.NativeError as e:\n    print('ERR', e)", "panic")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ERR kernel lower_envelope panicked: injected panic", r.stdout)
        self.assertNotIn("DONE", r.stdout)

    def test_a_memory_fault_is_a_kernel_crash(self):
        r = run_py("try:\n    " + ENVELOPE.replace("; ", "\n    ") + "\nexcept native.KernelCrash as e:\n    print('CRASH', e)", "crash")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CRASH kernel lower_envelope", r.stdout)


class Wrappers(unittest.TestCase):
    def test_distance_to_is_the_chamfer_distance(self):
        m = np.zeros((7, 9), bool)
        m[3, 4] = True
        d = earth_vec.distance_to(m, spacing=2.0)
        self.assertEqual(d.dtype, np.float32)
        self.assertEqual(float(d[3, 4]), 0.0)
        self.assertEqual(float(d[3, 6]), 4.0)                                    # two steps along the row
        self.assertAlmostEqual(float(d[4, 5]), 2.0 * 2 ** 0.5, places=5)         # one diagonal step
        self.assertAlmostEqual(float(d[5, 5]), 2.0 * 5 ** 0.5, places=5)         # one knight's step
        self.assertEqual(float(earth_vec.distance_to(m, spacing=2.0, limit=3.0).max()), 3.0)

    def test_lower_envelope_takes_a_float32_block_in_place_only(self):
        with self.assertRaises(TypeError):
            earth_vec.lower_envelope(np.zeros((3, 3)), 1.0, inplace=True)            # float64 in place: the caller's array would not be the one computed on
        out = earth_vec.lower_envelope(np.zeros((3, 3)), 1.0)                         # a copy is made float32
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(earth_vec.lower_envelope(np.zeros((0, 3), np.float32), 1.0, inplace=True).shape, (0, 3))

    def test_the_filters_keep_the_type_and_do_what_they_say(self):
        a = np.arange(30, dtype=np.float32).reshape(5, 6)
        mx = native_raster.square_filter(a, 3, np.maximum)
        self.assertEqual(mx.dtype, np.float32)
        p = np.pad(a, 1, mode="edge")
        want = np.max([p[j:j + 5, i:i + 6] for j in range(3) for i in range(3)], 0)
        self.assertTrue(np.array_equal(mx, want))
        flags = (a % 7 == 0).astype(np.uint8)
        mn = native_raster.square_filter(flags, 3, np.minimum)
        self.assertEqual(mn.dtype, np.uint8)
        pf = np.pad(flags, 1, mode="edge")
        self.assertTrue(np.array_equal(mn, np.min([pf[j:j + 5, i:i + 6] for j in range(3) for i in range(3)], 0)))
        self.assertTrue(np.array_equal(native_raster.square_filter(a, 1, np.maximum), a))
        self.assertTrue(np.array_equal(native_raster.closing(a, 3), native_raster.square_filter(mx, 3, np.minimum)))
        self.assertTrue(np.allclose(native_raster.box_mean(np.full((4, 5), 2.5, np.float32), 3), 2.5))
        self.assertEqual(native_raster.box_mean(a.astype(np.int16), 2).dtype, np.float64)
        self.assertTrue(np.array_equal(native_raster.box_mean(a.astype(np.int16), 2), native_raster.box_mean(a, 2)))
        self.assertEqual(native_raster.local_std(np.full((4, 4), 3.0, np.float32), 4).max(), 0.0)
        with self.assertRaises(TypeError):
            native_raster.local_std(np.zeros((4, 4)), 4)                              # float64: the kernel is the float32 one
        with self.assertRaises(TypeError):
            native_raster.square_filter(a, 3, np.add)
        with self.assertRaises(TypeError):
            native_raster.box_mean(np.zeros(5, np.float32), 3)                        # not a 2-D block

    def test_the_sampler_reads_a_sculpted_source_and_the_procedural_island(self):
        import shutil
        import tempfile
        import terrain_gen as tg
        if not os.path.exists(tg.HEIGHTFIELD):
            self.skipTest("no vanilla heightfield")
        d = tempfile.mkdtemp(prefix="sampler_")
        try:
            np.save(os.path.join(d, "hm.npy"), (np.indices((1025, 1025)).sum(0) * 0.03 + 20.0).astype(np.float64))
            sc = os.path.join(d, "sculpt")
            os.makedirs(sc)
            rng = np.random.default_rng(3)
            for name in ("0_0.npy", "3_4.npy", "7_7.npy"):
                np.save(os.path.join(sc, name), rng.normal(0.0, 30.0, (256, 256)).astype(np.float32))
            H = tg.HeightmapIsland(os.path.join(d, "hm.npy"), 1, 5, sculpt=sc)
            self.assertIsNotNone(H.sculpt)
            x = H.x0 - 50.0 + rng.uniform(0.0, 4196.0, 40000)
            z = H.z0 - 50.0 + rng.uniform(0.0, 4196.0, 40000)
            s = native.HSampler(H)
            self.assertEqual(s(x, z).tobytes(), H(x, z).tobytes(), "a sculpted source is bit for bit")
            s.close()
            I = tg.Island(1, 5)
            s = native.HSampler(I)
            a, b = s(x[:20000], z[:20000]), I(x[:20000], z[:20000])
            s.close()
            self.assertLess(float(np.abs(a - b).max()), 2e-12, "np.tanh and the C runtime's differ by one ulp at most")
            self.assertLess(float((a != b).mean()), 0.01)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_noise_and_the_waterline_limit_take_what_they_say(self):
        x = np.linspace(0.0, 9.0, 50)
        n = native_raster.noise(x, x[::-1].copy(), 7)
        self.assertEqual((n.dtype, n.shape), (np.float64, (50,)))
        self.assertTrue(((n >= 0.0) & (n <= 1.0)).all())
        self.assertEqual(float(native_raster.noise(1.25, 2.5, 7)), float(native_raster.noise(np.array([1.25]), np.array([2.5]), 7)[0]))
        self.assertEqual(native_raster.noise(np.zeros(0), np.zeros(0), 1).shape, (0,))
        with self.assertRaises(TypeError):
            native_raster.noise(x.astype(np.float32), x, 7)                           # float32 coordinates are other arithmetic
        h = np.linspace(-3.0, 3.0, 64, dtype=np.float32).reshape(8, 8)
        out = native_raster.waterline_limit(h, 1.3, 4.0, 5)
        self.assertEqual(out.dtype, np.float32)
        self.assertTrue(np.array_equal(np.sign(out), np.sign(h)), "no node changes sign")
        self.assertTrue(np.array_equal(native_raster.waterline_limit(h, 1.3, 4.0, 0), h))
        with self.assertRaises(TypeError):
            native_raster.waterline_limit(h, np.float64(1.3), 4.0, 5)                 # a numpy scalar is a strong type

    def test_the_block_encoders(self):
        v = np.tile(np.linspace(10.0, 200.0, 16, dtype=np.float32), (3, 1))
        b = native_raster.bc4_encode_blocks(v)
        self.assertEqual((b.dtype, b.shape), (np.uint8, (3, 8)))
        self.assertEqual((int(b[0, 0]), int(b[0, 1])), (200, 10))                    # the endpoints: the highest value up, the lowest down
        self.assertEqual(native_raster.island_bc4(v[0]), b[0].tobytes())              # the single-block encoder writes the same block
        self.assertEqual(native_raster.bc4_encode_blocks(np.zeros((0, 16), np.float32)).shape, (0, 8))
        px = np.zeros((2, 16, 3), np.float32)
        px[1, :, 0] = np.linspace(0.0, 255.0, 16)
        c = native_raster.bc1_encode_blocks(px)
        self.assertEqual((c.dtype, c.shape), (np.uint8, (2, 8)))
        self.assertEqual(bytes(c[0]), bytes(8))                                       # a black block
        with self.assertRaises(TypeError):
            native_raster.bc1_encode_blocks(np.zeros((2, 16), np.float32))


if __name__ == "__main__":
    unittest.main()
