"""OP-5 (docs/work-plans/optimization-plan.md): hard links instead of copies, known SHA-1s passed along, pools that fail instead of hanging, the
memory guard that counts commit, and the heavy-job lease. Stand-in folders only: nothing of the game or of a real build is touched.
From workspace/:  python -m unittest tools.editor.test_op5 -v
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools"))
from steps import context  # noqa: E402  (puts tools/re on the path)
import linkcopy  # noqa: E402
import pools  # noqa: E402
import heavy  # noqa: E402
import mergeinstall  # noqa: E402
from modmerge import core, install  # noqa: E402
from modmerge.vanilla import FakeVanilla  # noqa: E402

QUIET = lambda *a: None  # noqa: E731
TMP = os.path.join(WS, "build", "op5_test")      # on the workspace's volume, as the builds are


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def ino(path):
    return os.stat(path).st_ino


def sha(data):
    return hashlib.sha1(data).hexdigest()


# workers for the pool tests (spawned processes import this module)
def _square(x):
    return x * x


def _bad_init():
    raise RuntimeError("an initializer that fails (as the layout guard does without JC3_WORLD)")


def _die(x):
    os._exit(3)


class Tmp(unittest.TestCase):
    def setUp(self):
        os.makedirs(TMP, exist_ok=True)
        self.d = tempfile.mkdtemp(dir=TMP)
        self.env = mock.patch.dict(os.environ)
        self.env.start()
        for k in ("JC3_LINKS", "JC3_HEAVY", "JC3_HEAVY_HELD", "JC3_MIN_FREE_GB"):
            os.environ.pop(k, None)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.d, ignore_errors=True)

    def p(self, *parts):
        return os.path.join(self.d, *parts)


class TestLinkCopy(Tmp):
    def test_link(self):
        put(self.p("a"), b"one")
        self.assertTrue(linkcopy.link_or_copy(self.p("a"), self.p("b")))
        self.assertEqual(ino(self.p("a")), ino(self.p("b")))
        self.assertEqual(os.stat(self.p("a")).st_nlink, 2)

    def test_existing_dst_is_replaced_not_written(self):
        put(self.p("a"), b"one")
        linkcopy.link_or_copy(self.p("a"), self.p("b"))       # b is a link of a
        put(self.p("c"), b"other")
        linkcopy.link_or_copy(self.p("c"), self.p("b"))       # a copy over b would truncate a too
        self.assertEqual(open(self.p("a"), "rb").read(), b"one")
        self.assertEqual(open(self.p("b"), "rb").read(), b"other")

    def test_off_copies(self):
        os.environ["JC3_LINKS"] = "off"
        put(self.p("a"), b"one")
        self.assertFalse(linkcopy.link_or_copy(self.p("a"), self.p("b")))
        self.assertNotEqual(ino(self.p("a")), ino(self.p("b")))
        self.assertEqual(open(self.p("b"), "rb").read(), b"one")

    def test_no_link_possible_copies(self):
        put(self.p("a"), b"one")
        with mock.patch.object(linkcopy.os, "link", side_effect=OSError(17, "another volume")):
            self.assertFalse(linkcopy.link_or_copy(self.p("a"), self.p("b")))
        self.assertEqual(open(self.p("b"), "rb").read(), b"one")


class TestKnownSha1s(Tmp):
    def test_known_while_same_file(self):
        put(self.p("x", "a.bin"), b"A" * 1000)
        put(self.p("x", "b.bin"), b"B" * 500)
        paths = {"a.bin": self.p("x", "a.bin"), "b.bin": self.p("x", "b.bin")}
        got, n = context.known_sha1s(paths, {})
        self.assertEqual(n, 1500)
        self.assertEqual(got["a.bin"][0], sha(b"A" * 1000))
        known = {rel: got[rel][1] + [got[rel][0]] for rel in got}
        got2, n2 = context.known_sha1s(paths, known)
        self.assertEqual(n2, 0)
        self.assertEqual(got2["b.bin"][0], sha(b"B" * 500))
        put(self.p("x", "b.tmp"), b"C" * 500)                 # a writer replaces b (temp + rename): another file
        os.replace(self.p("x", "b.tmp"), self.p("x", "b.bin"))
        got3, n3 = context.known_sha1s(paths, known)
        self.assertEqual(n3, 500)
        self.assertEqual(got3["b.bin"][0], sha(b"C" * 500))


class TestHashCache(Tmp):
    def test_racy_entry_read_again(self):
        lay = core.Layout(self.d)
        put(self.p("f.bin"), b"one")
        hc = core.HashCache(lay)
        hc.known(self.p("f.bin"), "made up")                  # taken right after the write: racy
        self.assertEqual(hc.file(self.p("f.bin")), sha(b"one"))
        old = time.time_ns() - 10 * 10 ** 9
        os.utime(self.p("f.bin"), ns=(old, old))
        hc.known(self.p("f.bin"), "trusted")
        self.assertEqual(hc.file(self.p("f.bin")), "trusted")


class TestMergerLinks(Tmp):
    """Staging links to the mods' files; dropzone gets copies with the same time, and the hash cache knows both."""

    def setUp(self):
        super().setUp()
        os.makedirs(self.p("dropzone"))
        self.lay = core.Layout(self.d)
        self.v = FakeVanilla({}, {})
        put(os.path.join(self.lay.mods, "a", "terrain", "x.bin"), b"PATCH-1")
        put(os.path.join(self.lay.mods, "a", "ai", "t.bin"), b"TILE-1")
        core.save_profile(self.lay, "p", {"mods": ["a"], "picks": {}})

    def test_staging_linked_dropzone_copied(self):
        install.install(self.lay, "p", self.v, log=QUIET)
        src = os.path.join(self.lay.mods, "a", "terrain", "x.bin")
        st = os.path.join(self.lay.staging("p"), "terrain", "x.bin")
        dz = os.path.join(self.lay.dropzone, "terrain", "x.bin")
        self.assertEqual(ino(st), ino(src))
        self.assertNotEqual(ino(dz), ino(st), "dropzone holds copies (D5)")
        self.assertEqual(os.stat(dz).st_mtime_ns, os.stat(st).st_mtime_ns)
        d = core.HashCache(self.lay).d
        self.assertEqual(d[os.path.normcase(os.path.abspath(dz))][2], sha(b"PATCH-1"))
        self.assertEqual(d[os.path.normcase(os.path.abspath(st))][2], sha(b"PATCH-1"))
        self.assertEqual(open(dz, "rb").read(), b"PATCH-1")

    def test_same_size_hand_edit_is_seen(self):
        install.install(self.lay, "p", self.v, log=QUIET)
        dz = os.path.join(self.lay.dropzone, "terrain", "x.bin")
        put(dz, b"PATCH-X")                                    # same size, other bytes
        with self.assertRaises(core.MergeError):
            install.install(self.lay, "p", self.v, log=QUIET)
        self.assertEqual(open(os.path.join(self.lay.mods, "a", "terrain", "x.bin"), "rb").read(), b"PATCH-1",
                         "the hand edit did not reach the mod")

    def test_new_build_replaces_linked_files_without_touching_the_old(self):
        install.install(self.lay, "p", self.v, log=QUIET)
        old = os.path.join(self.lay.mods, "a", "terrain", "x.bin")
        keep = self.p("kept.bin")
        os.link(old, keep)                                     # another link of the old file (a build's out/)
        tmp = old + ".new"
        put(tmp, b"PATCH-2")
        os.replace(tmp, old)
        install.install(self.lay, "p", self.v, log=QUIET)
        self.assertEqual(open(os.path.join(self.lay.dropzone, "terrain", "x.bin"), "rb").read(), b"PATCH-2")
        self.assertEqual(open(keep, "rb").read(), b"PATCH-1")

    def test_links_off(self):
        os.environ["JC3_LINKS"] = "off"
        install.install(self.lay, "p", self.v, log=QUIET)
        src = os.path.join(self.lay.mods, "a", "terrain", "x.bin")
        self.assertNotEqual(ino(os.path.join(self.lay.staging("p"), "terrain", "x.bin")), ino(src))


class TestPublish(Tmp):
    def build(self):
        bdir = self.p("build")
        files = {"terrain/jc3/patches/p.streampatch": b"P" * 300, "ai/tiles/1_2.navmeshc": b"N" * 200}
        man = {"project": "op5test", "checks": "passed", "files": {}}
        known = {}
        for rel, data in files.items():
            put(os.path.join(bdir, "out", *rel.split("/")), data)
            man["files"][rel] = {"sha1": sha(data), "size": len(data), "step": "terrain"}
            known[rel] = context.file_id(os.path.join(bdir, "out", *rel.split("/"))) + [sha(data)]
        put(os.path.join(bdir, "work", context.KNOWN), json.dumps(known).encode())
        return bdir, man

    def test_links_and_known_hashes(self):
        bdir, man = self.build()
        lay = mergeinstall.layout(dz=self.p("dropzone"))
        with mock.patch.object(context, "sha1", side_effect=AssertionError("read again")):
            pub, changed = mergeinstall.publish(lay, bdir, man, log=QUIET)
        self.assertTrue(changed)
        rel = "terrain/jc3/patches/p.streampatch"
        dst = os.path.join(pub.dir, *rel.split("/"))
        self.assertEqual(ino(dst), ino(os.path.join(bdir, "out", *rel.split("/"))))
        self.assertEqual(core.HashCache(lay).d[os.path.normcase(os.path.abspath(dst))][2], man["files"][rel]["sha1"])

    def test_changed_output_refused(self):
        bdir, man = self.build()
        p = os.path.join(bdir, "out", "ai", "tiles", "1_2.navmeshc")
        put(p + ".tmp", b"X" * 200)
        os.replace(p + ".tmp", p)
        with self.assertRaises(SystemExit):
            mergeinstall.publish(mergeinstall.layout(dz=self.p("dropzone")), bdir, man, log=QUIET)


class TestTerrainCache(Tmp):
    """terrain_gen: the cache entry and the stage's patch are one file; a hit keeps the entry's mtime (assemble knows the file by it), and
    pruning keeps the versions used last."""

    def test_store_links_and_prunes_by_use(self):
        import terrain_gen as tg
        cache, out = self.p("cache"), self.p("stage")
        name = "patch_09_01_02.streampatch"
        now = time.time_ns()
        ents = []
        for k, age in enumerate((400, 300, 200)):
            e = os.path.join(cache, "patch_09_01_02.k%d.streampatch" % k)
            put(e, b"v%d" % k)
            t = now - age * 10 ** 9
            os.utime(e, ns=(t, t))
            ents.append(e)
        os.utime(ents[0], ns=(now, now - 400 * 10 ** 9))      # the oldest was hit a moment ago
        dst = os.path.join(out, name)
        put(dst, b"v3")
        new = os.path.join(cache, "patch_09_01_02.k3.streampatch")
        tg._store_entry({"cache": cache}, name, dst, new)
        self.assertEqual(ino(new), ino(dst))
        self.assertTrue(os.path.exists(ents[1]), "the old versions stay until the run ends")
        put(ents[1] + ".ok", b"checker")
        self.assertEqual(tg._prune_cache(cache), 1)
        self.assertFalse(os.path.exists(ents[1] + ".ok"))
        self.assertTrue(os.path.exists(ents[0]))
        self.assertFalse(os.path.exists(ents[1]), "the version used longest ago goes")
        self.assertTrue(os.path.exists(ents[2]))

    def test_hit_links_and_keeps_mtime(self):
        import terrain_gen as tg
        cache, out = self.p("cache"), self.p("stage")
        os.makedirs(out)
        e = os.path.join(cache, "patch_09_01_02.kk.streampatch")
        put(e, b"cached")
        t = time.time_ns() - 100 * 10 ** 9
        os.utime(e, ns=(t, t))
        with mock.patch.dict(tg._W, {"a": {"cache": cache, "out": out, "digest": "d"}, "H": None}), \
                mock.patch.object(tg, "patch_split", return_value=(None, 0)), mock.patch.object(tg, "patch_key", return_value="kk"):
            name, _, entry, dst, line = tg._probe((9, 1, 2))
        self.assertEqual(line, name + ": cached")
        self.assertEqual(ino(dst), ino(e))
        self.assertEqual(os.stat(e).st_mtime_ns, t)
        self.assertGreater(os.stat(e).st_atime_ns, t)


class TestPools(unittest.TestCase):
    def test_imap_in_order(self):
        with pools.Pool(3, what="test") as p:
            self.assertEqual(list(p.imap(_square, range(40), chunksize=3)), [x * x for x in range(40)])
            self.assertEqual(sorted(p.imap_unordered(_square, range(25), chunksize=2)), sorted(x * x for x in range(25)))
            self.assertEqual(p.map(_square, range(17)), [x * x for x in range(17)])

    def test_failing_initializer_fails(self):
        t0 = time.time()
        with self.assertRaises(pools.PoolBroken):
            with pools.Pool(2, _bad_init, what="test") as p:
                list(p.imap(_square, range(10)))
        self.assertLess(time.time() - t0, 120)

    def test_dead_worker_fails(self):
        with self.assertRaises(pools.PoolBroken):
            with pools.Pool(2, what="test") as p:
                p.map(_die, range(4))

    def test_jobs_by_memory(self):
        gb = 1 << 30
        mem = {"commit_free": 3 * gb, "ram_free": 20 * gb, "commit_limit": 40 * gb, "ram_total": 32 * gb}
        with mock.patch.object(pools, "memory", return_value=mem), mock.patch.object(pools.os, "cpu_count", return_value=16), \
                mock.patch.dict(os.environ, {"JC3_MIN_FREE_GB": "1"}):
            self.assertEqual(pools.jobs(0, 0.5, "test"), 4)           # (3 - 1) GB of commit / 0.5
            self.assertEqual(pools.jobs(12, 0.5, "test"), 12)         # an explicit --jobs is kept
            self.assertEqual(pools.jobs(0, 0.5, "test", n_items=2), 2)
        with mock.patch.object(pools, "memory", return_value=dict(mem, commit_free=64 * gb, ram_free=64 * gb)), \
                mock.patch.object(pools.os, "cpu_count", return_value=16):
            self.assertEqual(pools.jobs(0, 0.5, "test"), 16)

    def test_governor(self):
        gb = 1 << 30
        low = {"commit_free": gb // 2, "ram_free": 8 * gb, "commit_limit": 40 * gb, "ram_total": 32 * gb}
        high = dict(low, commit_free=8 * gb)
        with mock.patch.object(pools, "memory", side_effect=[low, low, high]), mock.patch.object(pools.time, "sleep"):
            pools.Governor("test", 1.0).wait()                       # waits once, then memory is back
        with mock.patch.object(pools, "memory", return_value=low), mock.patch.object(pools, "PATIENCE_S", -1):
            with self.assertRaises(MemoryError):
                pools.Governor("test", 1.0).wait()


class TestHeavyLease(Tmp):
    def setUp(self):
        super().setUp()
        os.environ["JC3_HEAVY_FILE"] = self.p("heavy_slot.json")
        self.poll = mock.patch.object(heavy, "POLL_S", 0.05)
        self.poll.start()

    def tearDown(self):
        self.poll.stop()
        super().tearDown()

    def test_take_share_release(self):
        with heavy.lease("outer", log=QUIET) as tok:
            self.assertEqual(heavy.status()["holder"]["pid"], os.getpid())
            self.assertEqual(heavy.acquire("inner", log=QUIET), "shared")
            r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import heavy; print(heavy.acquire('child', 0))"
                                % os.path.join(WS, "tools")], capture_output=True, text=True, env=dict(os.environ))
            self.assertEqual(r.stdout.strip(), "shared", r.stderr)
            self.assertTrue(tok and tok != "shared")
        self.assertIsNone(heavy.status()["holder"])
        self.assertEqual(heavy.status()["last"]["ended"], "released")

    def test_waits_for_a_live_holder_and_takes_a_dead_ones(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            time.sleep(0.2)
            heavy.save({"holder": {"what": "other", "pid": p.pid, "started": heavy.proc_started(p.pid), "t": time.time(), "token": "x"},
                        "last": None})
            with self.assertRaises(TimeoutError):
                heavy.acquire("me", wait_s=0.2, log=QUIET)
        finally:
            p.kill()
            p.wait()
        tok = heavy.acquire("me", wait_s=1, log=QUIET)
        self.assertTrue(tok)
        self.assertEqual(heavy.status()["last"]["ended"], "lapsed: its process is gone")
        heavy.release(tok)

    def test_off(self):
        os.environ["JC3_HEAVY"] = "off"
        self.assertIsNone(heavy.acquire("x", log=QUIET))
        self.assertFalse(os.path.exists(self.p("heavy_slot.json")))


if __name__ == "__main__":
    unittest.main()
