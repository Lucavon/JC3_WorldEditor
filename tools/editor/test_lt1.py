"""LT-1 tests: the live terrain math (python -m unittest tools.editor.test_lt1; docs/research/LT_live_terrain.md §6.1a, §7).

For 3 vanilla and 3 hm_island LOD 9 patches the LTP1 payload of tools/re/lt_live.py must hold, byte for byte, the arrays inside the
file terrain_gen_vanilla.edit_patch writes for the same delta; the payload's base CRCs must be the unedited file's arrays (what
`lt probe` reports: build/lt/r2_*.json are real in-game replies); one warm patch edit must take <= 0.2 s of math.

Vanilla patches are read through build/assets.db; the island's patches come from build/verify_lt0/out (the frozen island build,
standing in for ..\\dropzone, which these tests never touch). Skipped without them."""
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import unittest
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import lt_live  # noqa: E402
import terrain_edit  # noqa: E402
import terrain_gen_vanilla as tgv  # noqa: E402

ISLAND = os.path.join(WS, "build", "verify_lt0", "out")
HAVE_VANILLA = os.path.exists(os.path.join(WS, "build", "assets.db"))
HAVE_ISLAND = os.path.isdir(os.path.join(ISLAND, "terrain", "jc3", "patches"))
LT = os.path.join(WS, "build", "lt")
# (px, pz, dab X, dab Z, sigma, height): the dabs sit on the patch (some across a 512 m line, so neighbours get edited too)
VANILLA = [(54, 61, 11724.0, 15088.0, 20.0, 10.0), (22, 16, -16384 + 22 * 512 + 250.0, -16384 + 16 * 512 + 300.0, 30.0, -8.0),
           (30, 28, -16384 + 31 * 512 + 0.0, -16384 + 28 * 512 + 256.0, 25.0, 12.0)]
ISLAND_P = [(8, 40, -16384 + 8 * 512 + 260.0, -16384 + 40 * 512 + 250.0, 25.0, 9.0), (10, 43, -16384 + 10 * 512 + 100.0, -16384 + 43 * 512 + 400.0, 40.0, -6.0),
            (12, 45, -16384 + 12 * 512 + 256.0, -16384 + 45 * 512 + 256.0, 20.0, 15.0)]


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def file_arrays(path_or_dec):
    """The arrays of a patch file as the game would hold them, decoded independently of lt_live (struct packing)."""
    dec = path_or_dec
    tp = dec.tp
    mesh = tp["TerrainMesh"][0]
    out = {"positions": zlib.decompress(mesh["Vertices2"].data), "displacement": zlib.decompress(tp["TerrainDisplacementTexture"]["Displacement"].data),
           "quad_infos": zlib.decompress(mesh["QuadInfos"].data)}
    prims = b""
    for p in mesh["TerrainPrimitive"]:
        for k in ("MinW", "MaxW", "DetailMinW", "DetailMaxW"):
            v = p[k]
            prims += struct.pack("<I", v.bits) if hasattr(v, "bits") else struct.pack("<f", v)
    out["primitives"] = prims
    out["cull_buckets"] = b"".join(struct.pack("<HH3h3hH", b["Start"], b["Count"], *b["AABBMin"], *b["AABBMax"], b["BFBCOcludeeHandle"])
                                   for b in tp["CullingInfo"]["CullBuckets"])
    out["bbox"] = [float(v) for v in mesh["BoundingBox"]]
    return out


class Base(unittest.TestCase):
    roots = [ISLAND]

    @classmethod
    def setUpClass(cls):
        if not HAVE_VANILLA:
            raise unittest.SkipTest("build/assets.db missing")
        cls.tmp = tempfile.mkdtemp(prefix="lt1_")
        cls.w = lt_live.Worker(cls.roots)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        os.environ.pop(tgv.VIEW_ENV, None)

    def payloads(self, px, pz, x, z, sigma, h, stroke=1):
        """Run the worker for one dab on a fresh worker; {(x, z): (meta, arrays, E)} for every patch it made."""
        w = lt_live.Worker(self.roots)
        rep = w.delta(lt_live.dab_tiles(x, z, sigma, h), stroke, "set", self.tmp)
        self.assertTrue(rep["ok"])
        out = {}
        for p in rep["patches"]:
            meta, arrs = lt_live.read_payload(_read(p["path"]))
            D, x0, z0 = w.padded(p["x"], p["z"])
            out[(p["x"], p["z"])] = (meta, arrs, lt_live.RasterEdit(w.states[(p["x"], p["z"])].ground, D, x0, z0), w)
        self.assertIn((px, pz), out)
        return out

    def check_patch(self, px, pz, x, z, sigma, h):
        """Every payload of the dab == the arrays inside the file edit_patch writes for the same delta (byte for byte)."""
        os.environ[tgv.VIEW_ENV] = self.roots[0]
        out = self.payloads(px, pz, x, z, sigma, h)
        for (qx, qz), (meta, arrs, E, w) in out.items():
            d = os.path.join(self.tmp, f"file_{qx}_{qz}")
            dst, st = tgv.edit_patch(9, qx, qz, E, d)
            self.assertIsNotNone(dst, f"patch {qx},{qz}: edit_patch wrote nothing")
            adf, lib, values = terrain_edit.load(dst)
            ref = file_arrays(tgv.Decoded(9, qx, qz, adf, lib, values))
            for name in lt_live.ARRAYS:
                self.assertEqual(arrs[name], ref[name], f"patch {qx},{qz} {name} differs from the file edit_patch wrote")
            self.assertEqual(meta["bbox"], ref["bbox"], f"patch {qx},{qz} bbox")
            self.assertEqual((meta["lod"], meta["x"], meta["z"]), (9, qx, qz))
            self.assertEqual(meta["stats"]["texels"], st["texels"])
            # base = the unedited file (what the game holds after loading it)
            dec0 = w.states[(qx, qz)].dec
            ref0 = file_arrays(dec0)
            for name in lt_live.ARRAYS:
                self.assertEqual(meta["base"][name], lt_live.crc(ref0[name]), f"patch {qx},{qz} base crc of {name}")
        return out


class LT1Vanilla(Base):
    def test_arrays_equal_edit_patch_la_galera(self):
        self.check_patch(*VANILLA[0])

    def test_arrays_equal_edit_patch_west(self):
        self.check_patch(*VANILLA[1])

    def test_arrays_equal_edit_patch_across_a_border(self):
        out = self.check_patch(*VANILLA[2])
        self.assertGreaterEqual(len(out), 2, "a dab on a 512 m line must edit both patches")


@unittest.skipUnless(HAVE_ISLAND, "build/verify_lt0/out missing")
class LT1Island(Base):
    def test_arrays_equal_edit_patch_island_0(self):
        self.check_patch(*ISLAND_P[0])

    def test_arrays_equal_edit_patch_island_1(self):
        self.check_patch(*ISLAND_P[1])

    def test_arrays_equal_edit_patch_island_2(self):
        self.check_patch(*ISLAND_P[2])


class LT1Probe(Base):
    """Base CRCs == the arrays `lt probe` reported in game (build/lt/r2_*.json, LT-0 round 2)."""

    def probe(self, name, roots):
        p = os.path.join(LT, name)
        if not os.path.exists(p):
            self.skipTest(f"{p} missing")
        with open(p) as fh:
            pr = json.load(fh)
        d = pr["data"]
        st = lt_live.Worker(roots).state(pr["x"], pr["z"])
        self.assertIsNotNone(st)
        for name_, key in (("positions", "positions"), ("displacement", "displacement"), ("quad_infos", "quad_infos")):
            self.assertEqual(st.base[name_], d["arrays"][key]["crc"], f"{name} {name_}")
            self.assertEqual(len(st.file[name_]), d["arrays"][key]["size"])
        self.assertEqual(st.base["primitives"], d["primitives"]["crc"])
        self.assertEqual(len(st.file["primitives"]) // 16, d["primitives"]["count_guess"])
        self.assertEqual(st.base["cull_buckets"], d["cull"]["buckets_crc"])
        self.assertEqual([float(v) for v in st.dec.tp["TerrainMesh"][0]["BoundingBox"]], d["bbox"])

    def test_probe_la_galera(self):
        self.probe("r2_galera9.json", [ISLAND])

    def test_probe_render_window_edge(self):
        self.probe("r2_edge_w.json", [ISLAND])

    @unittest.skipUnless(HAVE_ISLAND, "build/verify_lt0/out missing")
    def test_probe_island(self):
        self.probe("r2_island9.json", [ISLAND])


class LT1Worker(Base):
    def test_timing_one_patch_math(self):
        """Warm math of one patch edit (decode, ground model and tables cached): target <= 0.2 s."""
        w = lt_live.Worker(self.roots)
        x, z = 11724.0, 15088.0
        w.delta(lt_live.dab_tiles(x, z, 20.0, 10.0), 1, "set", self.tmp)
        st = w.states[(54, 61)]
        best = 1e9
        for k in range(3):
            D, x0, z0 = w.padded(54, 61)
            D = D * (1 + 0.1 * (k + 1))
            E = lt_live.RasterEdit(st.ground, D, x0, z0)
            t = time.perf_counter()
            tgv.edit_arrays(st.dec, E, collision=False)
            best = min(best, time.perf_counter() - t)
        t = time.perf_counter()
        tgv.edit_arrays(st.dec, E, collision=True)
        t_col = time.perf_counter() - t
        print(f"\n  LT-1 timing, patch 54_61: edit_arrays {1000 * best:.0f} ms (best of 3), with collision tree {1000 * t_col:.0f} ms")
        self.assertLessEqual(best, 0.2)

    def test_edit_arrays_does_not_touch_the_decoded_patch(self):
        w = lt_live.Worker(self.roots)
        w.delta(lt_live.dab_tiles(11724.0, 15088.0, 20.0, 10.0), 1, "set", self.tmp)
        st = w.states[(54, 61)]
        before = file_arrays(st.dec)
        D, x0, z0 = w.padded(54, 61)
        E = lt_live.RasterEdit(st.ground, D, x0, z0)
        a1, _ = tgv.edit_arrays(st.dec, E)
        a2, _ = tgv.edit_arrays(st.dec, E)
        self.assertEqual(a1, a2)
        after = file_arrays(st.dec)
        self.assertEqual(before, after)

    def test_base_chain_ack_and_undo(self):
        """Second stroke: base = the first payload's arrays; ack false -> the file's; delta 0 after an edit -> the file's arrays."""
        w = lt_live.Worker(self.roots)
        t1 = lt_live.dab_tiles(11724.0, 15088.0, 20.0, 10.0)
        r1 = w.delta(t1, 1, "set", self.tmp)
        m1, a1 = lt_live.read_payload(_read(r1["patches"][0]["path"]))
        st = w.states[(54, 61)]
        self.assertEqual({k: m1["base"][k] for k in lt_live.ARRAYS}, st.base)
        self.assertEqual(m1["base"][lt_live.TREE], st.tree_base)          # LT-3: the collision tree's base = the file's tree
        r2 = w.delta(lt_live.dab_tiles(11724.0, 15088.0, 20.0, 15.0), 2, "set", self.tmp)
        m2, a2 = lt_live.read_payload(_read([p for p in r2["patches"] if p["x"] == 54][0]["path"]))
        self.assertEqual(m2["base"], {k: lt_live.crc(a1[k]) for k in m2["base"]})
        # the same delta again changes nothing
        r3 = w.delta(lt_live.dab_tiles(11724.0, 15088.0, 20.0, 15.0), 3, "set", self.tmp)
        self.assertEqual(r3["patches"], [])
        # the DLL refused stroke 2: the next payload is vs the file
        w.ack(54, 61, False)
        r4 = w.delta(lt_live.dab_tiles(11724.0, 15088.0, 20.0, 12.0), 4, "set", self.tmp)
        m4, _ = lt_live.read_payload(_read([p for p in r4["patches"] if p["x"] == 54][0]["path"]))
        self.assertEqual({k: m4["base"][k] for k in lt_live.ARRAYS}, st.base)
        # undo: a zero delta sends the file's own arrays back
        zero = {k: np.zeros((256, 256), np.float32) for k in t1}
        r5 = w.delta(zero, 5, "set", self.tmp)
        for p in r5["patches"]:
            if p["x"] == 54:
                m5, a5 = lt_live.read_payload(_read(p["path"]))
                self.assertEqual({k: lt_live.crc(a5[k]) for k in lt_live.ARRAYS}, w.states[(54, 61)].base)

    def test_payload_layout(self):
        w = lt_live.Worker(self.roots)
        r = w.delta(lt_live.dab_tiles(11724.0, 15088.0, 20.0, 10.0), 7, "set", self.tmp)
        raw = _read(r["patches"][0]["path"])
        self.assertEqual(raw[:4], b"LTP1")
        n = struct.unpack_from("<I", raw, 4)[0]
        self.assertEqual((8 + n) % 16, 0)
        meta = json.loads(raw[8:8 + n])
        self.assertEqual(meta["stroke"], 7)
        self.assertEqual([a["name"] for a in meta["arrays"]], list(lt_live.ARRAYS) + [lt_live.TREE])  # collision tree on by default (LT-3)
        for a in meta["arrays"]:
            self.assertEqual(a["offset"] % 16, 0)
        self.assertEqual(set(meta["base"]), set(lt_live.ARRAYS) | {lt_live.TREE})
        self.assertEqual(len(raw), 8 + n + meta["arrays"][-1]["offset"] + ((meta["arrays"][-1]["size"] + 15) & ~15))

    def test_collision_option(self):
        # LT-3: the payload carries the refitted tree (collision_tree, ~70 KB), not the whole packfile; --no-collision drops it
        w = lt_live.Worker(self.roots)
        r = w.delta(lt_live.dab_tiles(11724.0, 15088.0, 20.0, 10.0), 1, "set", self.tmp)
        meta, arrs = lt_live.read_payload(_read(r["patches"][0]["path"]))
        self.assertIn(lt_live.TREE, arrs)
        self.assertNotIn("collision", arrs)
        self.assertEqual((len(arrs[lt_live.TREE]) - 64) % 6, 0)
        w = lt_live.Worker(self.roots, collision=False)
        r = w.delta(lt_live.dab_tiles(11724.0, 15088.0, 20.0, 10.0), 1, "set", self.tmp)
        meta, arrs = lt_live.read_payload(_read(r["patches"][0]["path"]))
        self.assertNotIn(lt_live.TREE, arrs)


if __name__ == "__main__":
    unittest.main()
