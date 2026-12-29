"""The live bake (tools/re/lt_bake.py, lt_maps.py) writes what the build writes: every patch a 3D sculpt reaches and the ocean's wave maps, byte for
byte. Needs a build with a sculpt made by the generator as it is now: S3D_LIVE_BUILD, else the first one under build/; skipped without one.
    python -m unittest tools.editor.test_s3d_live"""
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(WS, "tools", "re"))

import terrain_gen as tg  # noqa: E402

LOG = os.path.join("work", "terrain", "sculpt3d.jsonl")


def current(build):
    """Did the generator of now write the build's patches? (their cache keys end with its digest)"""
    try:
        with open(os.path.join(build, "work", "terrain", "gen_0.json"), encoding="utf-8") as f:
            entry = next(e["cache"] for e in json.load(f).values() if e.get("cache"))
        return os.path.basename(entry).split(".")[2] == tg.tool_digest()[:tg.TAG]
    except (OSError, ValueError, StopIteration, IndexError):
        return False


def find():
    named = os.environ.get("S3D_LIVE_BUILD")
    all_ = [named] if named else [p[:-len(LOG) - 1] for p in sorted(glob.glob(os.path.join(WS, "build", "*", LOG)) + glob.glob(os.path.join(WS, "build", "s3d", "*", "out", LOG)))]
    return next((b for b in all_ if os.path.exists(os.path.join(b, LOG)) and current(b)), None)


BUILD = find()


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


@unittest.skipUnless(BUILD, "no sculpted build by the generator as it is now")
class LiveEqualsBuilt(unittest.TestCase):
    """The live state is the build's own, the game's files are vanilla's: everything is made again."""

    @classmethod
    def setUpClass(cls):
        import lt_bake
        import terrain_sculpt3d
        cls.tmp = tempfile.mkdtemp(prefix="s3d_live_")
        os.makedirs(os.path.join(cls.tmp, "work", "terrain", "cache"))
        keys = os.path.join(cls.tmp, "keys.json")
        with open(keys, "w") as f:
            f.write("{}")
        with open(os.path.join(BUILD, LOG), encoding="utf-8") as f:
            boxes = [b for b in (terrain_sculpt3d.stroke_box(json.loads(t)) for t in f if t.strip()) if b is not None]
        cls.inputs = {"id": 1, "hash": "h", "dir": BUILD, "keys": keys, "boxes": [], "all": [list(b) for b in boxes[:1]], "sculpt3d": os.path.join(BUILD, LOG)}
        cls.live = lt_bake.LiveBake(BUILD, "h")
        for lod, _lods in lt_bake.PASSES:                          # (the build's passes, but a cache without its files: nothing can be copied)
            cls.live.run(lod, cls.tmp, cls.inputs)
        cls.live.build, cls.work = cls.tmp, os.path.join(BUILD, "work")

    @classmethod
    def tearDownClass(cls):
        cls.live.release()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_patches(self):
        rep = self.live.bake({"out": self.tmp, "inputs": self.inputs, "roots": []})
        self.assertEqual((rep["left"], rep["refused"]), (0, []))
        self.assertGreaterEqual({p["lod"] for p in rep["patches"]}, {9, 10, 11, 12})
        for p in rep["patches"]:
            name = "patch_%02d_%02d_%02d.streampatch" % (p["lod"], p["x"], p["z"])
            self.assertEqual(p["sha1"], sha(os.path.join(BUILD, "out", "terrain", "jc3", "patches", name)), name)
        # the game did not take the slice, or not all of it (nothing was edited since): those come again, the others do not
        key = lambda ps: {(p["lod"], p["x"], p["z"]): p["sha1"] for p in ps}         # noqa: E731
        some, old = rep["patches"][2:], dict(rep["patches"][1], sha1="an older one", inputs="of an older edit")
        self.assertEqual(key(self.live.bake({"out": self.tmp, "inputs": self.inputs, "roots": []})["patches"]), key(rep["patches"]))
        self.assertEqual(key(self.live.bake({"out": self.tmp, "inputs": self.inputs, "roots": [], "shown": some + [old]})["patches"]), key(rep["patches"][:2]))
        self.assertIsNone(self.live.bake({"out": self.tmp, "inputs": self.inputs, "roots": [], "shown": rep["patches"]})["container"])

    def test_plant_records(self):
        """The set of one plant layer gives the build's new list byte for byte: gone, moved and new plants, also in a layer that had none."""
        import lt_bake
        rng = np.random.default_rng(3)
        old = rng.integers(0, 256, (60, 24), np.uint8)
        new = np.delete(old, [0, 7, 8, 59], 0)
        new[5, 4:7] = 9
        new = np.insert(new, [0, 3, 30, len(new)], rng.integers(0, 256, (4, 24), np.uint8), 0)
        for a, b in ((old, new), (new, old), (old[:0], new), (new, old[:0]), (old, old)):
            rem, ys, add = lt_bake.record_changes(a.tobytes(), b.tobytes())
            c = a.copy()
            for i, y in ys:
                c[i, 4:7] = [y & 255, y >> 8 & 255, y >> 16]
            out = [bytes(r) for r in np.delete(c, rem, 0)]
            for at, *w in add:                                 # (as live_veg_math.h Result: each at its place)
                out.insert(at, np.array(w, "<u4").tobytes())
            self.assertEqual(b"".join(out), b.tobytes())
        self.assertEqual((rem, ys, add), ([], [], []))

    def test_held(self):
        """The build's patches the game shows already, asked the way the editor does (over the pipe, its numbers with a decimal point)."""
        name = "patch_09_%02d_%02d.streampatch"
        with open(os.path.join(BUILD, "manifest.json"), encoding="utf-8") as f:
            files = json.load(f)["files"]
        rel = next(r for r in sorted(files) if "/patch_09_" in r)
        x, z = (float(v) for v in rel.split("patch_09_")[1].split(".")[0].split("_"))
        self.assertTrue(rel.endswith(name % (x, z)))
        shown = [{"lod": 9.0, "x": x, "z": z, "sha1": files[rel]["sha1"], "veg_rest": 0.0}, {"lod": 9.0, "x": x, "z": z + 1, "sha1": "0" * 40}]
        r = subprocess.run([sys.executable, "-E", os.path.join(WS, "tools", "re", "lt_bake.py"), "serve"], capture_output=True, text=True, timeout=60,
                           input=json.dumps({"op": "held", "build": BUILD, "shown": shown}) + "\n")
        self.assertEqual(json.loads(r.stdout), {"ok": True, "live": {rel: files[rel]["sha1"]}, "slices": []})

    def test_far_forest(self):
        """A LOD 12 patch is shown already only when the game loaded the same far forest: a swap leaves that sheet alone, so another one reloads the patch."""
        import lt_bake
        with open(os.path.join(BUILD, "manifest.json"), encoding="utf-8") as f:
            files = json.load(f)["files"]
        rel = next(r for r in sorted(files) if "/patch_12_" in r)
        x, z = (float(v) for v in rel.split("patch_12_")[1].split(".")[0].split("_"))
        with open(os.path.join(BUILD, "out", rel), "rb") as f:
            data = f.read()
        sheet = lt_bake.forest_sheet(data)
        self.assertEqual(len(sheet), 2)
        at = data.find(sheet[0][-4000:])                          # (inside the canopy's vertices)
        self.assertGreater(at, 0)
        other = data[:at] + bytes([data[at] ^ 1]) + data[at + 1:]
        self.assertNotEqual(lt_bake.forest_sheet(other), sheet)
        shown = [{"lod": 12.0, "x": x, "z": z, "sha1": files[rel]["sha1"], "veg_rest": 0.0}]
        root = os.path.join(self.tmp, "forest")
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        req = {"build": BUILD, "roots": [root], "out": self.tmp, "loaded": [[12.0, x, z]]}
        for had, live in ((data, {rel: files[rel]["sha1"]}), (other, {})):
            with open(path, "wb") as f:
                f.write(had)
            self.assertEqual(lt_bake.held(BUILD, shown, [root]), live)
            self.assertEqual(lt_bake.new_files(req, live, {}), [])
        self.assertEqual(lt_bake.held(BUILD, shown), {})

    def test_new_files(self):
        """The loaded patches the build changed and the game does not show go in from the build's files: not the ones it shows, the unchanged ones, or one
        the installed game does not have."""
        import lt_bake
        with open(os.path.join(BUILD, "manifest.json"), encoding="utf-8") as f:
            files = json.load(f)["files"]
        rels = [r for r in sorted(files) if "/patch_09_" in r][:4]
        at = [[float(v) for v in os.path.basename(r)[6:].split(".")[0].split("_")] for r in rels]
        root = os.path.join(self.tmp, "installed")
        for i, r in enumerate(rels[:3]):                          # (0: shown, 1: another file, 2: the same file, 3: none)
            os.makedirs(os.path.dirname(os.path.join(root, r)), exist_ok=True)
            shutil.copyfile(os.path.join(BUILD, "out", rels[3] if i < 2 else r), os.path.join(root, r))
        got = lt_bake.new_files({"build": BUILD, "roots": [root], "out": self.tmp, "loaded": at[:3]}, {rels[0]: files[rels[0]]["sha1"]}, {})
        self.assertEqual([[p["file"] for p in s["patches"]] for s in got], [[rels[1]]] if not self.rest(rels[3], rels[1]) else [])
        for s in got:
            self.assertEqual((s["patches"][0]["sha1"], s["patches"][0]["veg_rest"]), (files[rels[1]]["sha1"], 0))
            self.assertTrue(os.path.getsize(s["container"]) > 1000)

    def test_changed_ground(self):
        """The ground plants are made again where the patch's ground or material is another one, and nowhere else."""
        import lt_bake
        with open(os.path.join(BUILD, "manifest.json"), encoding="utf-8") as f:
            rel = next(r for r in sorted(json.load(f)["files"]) if "/patch_09_" in r)
        p = tuple(int(v) for v in os.path.basename(rel)[6:].split(".")[0].split("_"))
        with open(os.path.join(BUILD, "out", rel), "rb") as f:
            data = f.read()
        self.assertEqual(lt_bake.changed_ground(*p, data, data), [])
        old, new = lt_bake.ground_points(*p, data), lt_bake.ground_points(*p, data)
        x0, z0, x1, z1 = lt_bake.box_of(*p)
        self.assertTrue((old[:, 0].min() / 64, old[:, 2].min() / 64) == (x0, z0) and (old[:, 0].max() / 64, old[:, 2].max() / 64) == (x1, z1), "a whole patch")
        near = lambda x, z: int(np.abs(old[:, [0, 2]] / 64 - [x0 + x, z0 + z]).sum(1).argmin())        # noqa: E731
        ground, look = near(100, 100), near(400, 300)
        new[ground, 1] += 64                                      # (one texel a metre higher, one of another material)
        new[look, 3] ^= 1
        points = lt_bake.ground_points
        for order in (np.arange(len(new)), np.r_[1:len(new), 0], np.r_[0:len(new), 0]):              # (also other quads: the texels in another order or number)
            seq = iter((old, new[order]))
            lt_bake.ground_points = lambda *_a: next(seq)
            try:
                got = lt_bake.changed_ground(*p, b"", b"")
            finally:
                lt_bake.ground_points = points
            for i in (ground, look):
                x, z = old[i, 0] / 64, old[i, 2] / 64
                self.assertTrue(any(r[0] <= x - 4 and r[1] <= z - 4 and r[2] >= x + 4 and r[3] >= z + 4 for r in got), "the plants round a changed texel")
            self.assertEqual(len(got), 2)
            self.assertTrue(all(r[2] - r[0] <= 40 and r[3] - r[1] <= 40 for r in got))

    def test_which_plants(self):
        """What the game shows decides: its finished patch, else the file; a live mesh has no bytes, and no changed box is dropped, however many there are."""
        import lt_bake
        entry = os.path.join(self.tmp, "entry.bin")
        with open(entry, "wb") as f:
            f.write(b"finished")
        at = {"path": entry, "sha1": sha(entry)}
        self.assertEqual([lt_bake.game_bytes(e, b"file") for e in (None, at, dict(at, sha1="0"), dict(at, path=entry + "x"), {"sha1": "0"})],
                         [b"file", b"finished", None, None, None])
        x0, z0, x1, z1 = lt_bake.box_of(9, 19, 44)
        live, was = self.live, self.live.changed
        try:
            live.changed = [[x0 + 2.5 * i, z0 + 200, x0 + 2.5 * i + 2.5, z0 + 210] for i in range(200)]     # (a road across the patch, a box per sample)
            got = live.grass((9, 19, 44), None, b"")
            self.assertEqual((len(got), min(r[0] for r in got), max(r[2] for r in got)), (200, x0, x1))
            live.changed = []
            self.assertEqual((live.grass((9, 19, 44), None, b""), live.grass((10, 9, 22), None, b"")), ([[x0, z0, x1, z1]], []))
        finally:
            live.changed = was

    @staticmethod
    def rest(a, b):
        import lt_bake
        import lt_ground
        blocks = [lt_ground.instance_blocks(open(os.path.join(BUILD, "out", r), "rb").read()) for r in (a, b)]
        return lt_bake.veg_edits(*blocks)[1]

    def test_wave_maps(self):
        import lt_bake
        import lt_maps
        import terrain_gen_maps as tgm
        H = lt_bake.plain(self.live.run(9, self.tmp, self.inputs).H)
        w = lt_maps.LiveWater([], self.work)                       # (the game has vanilla's sea: the whole layer changed)
        self.assertGreater(w.update(H, [[H.x0 + 600, H.z0 + 600, H.x0 + H.w - 600, H.z0 + H.d - 600]]), 0)
        d = w.write(self.tmp)
        for rel in tgm.WATER_FILES:
            self.assertEqual(sha(os.path.join(d, rel)), sha(os.path.join(BUILD, "out", rel)), rel)
        w.drop()
        self.assertFalse(os.path.exists(d))

    def test_shadow_maps(self):
        """The terrain's sun shadow: the slices the game holds, made whole (a build before this one) and round an edit only, are the build's files."""
        import lt_bake
        import lt_maps
        import terrain_gen_maps as tgm
        H = lt_bake.plain(self.live.run(9, self.tmp, self.inputs).H)
        m = lt_maps.LiveHorizon(self.work)
        want = {k: sha(os.path.join(BUILD, "out", "textures", "landscape", "horizon_%d.ddsc" % k)) for k in (3, 15)}
        m.update(H, [3, 15])                                       # (the state is this build's: copied)
        d = m.write(self.tmp)
        self.assertEqual({k: sha(os.path.join(d, "horizon_%d.ddsc" % k)) for k in want}, want)
        first = m.id()
        m.update(H, [3, 16])
        self.assertNotEqual(m.id(), first, "other slices are other maps")
        old = shutil.copytree(m.state, os.path.join(self.tmp, "before"))      # the state of a build before a hill was drawn
        isl = tgm.IslandGrid(0, 0, 0, bias=m.bias, H=H)
        low = isl.h.copy()
        j, i = low.shape[0] // 2, low.shape[1] // 3
        low[j - 6:j + 6, i - 6:i + 6] -= 30.0
        np.save(os.path.join(old, "island_h.npy"), low)
        with open(os.path.join(old, "meta.json"), "r+") as f:
            meta = dict(json.load(f), digest=tgm.horizon_digest())
            f.seek(0), f.truncate(), json.dump(meta, f)
        m.state = old
        for k in (3, 15):                                          # (its files: the ground without the hill)
            isl.h = low
            with open(os.path.join(old, "horizon", "horizon_%d.ddsc" % k), "wb") as f:
                f.write(tgm.horizon_bytes(isl, k)[0])
        m.update(H, [3, 15])
        d = m.write(self.tmp)
        self.assertEqual({k: sha(os.path.join(d, "horizon_%d.ddsc" % k)) for k in want}, want, "the hill's shadow, made round it only")
        m.drop()
        with self.assertRaises(lt_maps.NoMaps):
            lt_maps.LiveHorizon(self.tmp)


if __name__ == "__main__":
    unittest.main()
