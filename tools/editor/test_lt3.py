"""LT-3 tests: the collision tree the live editor writes (python -m unittest tools.editor.test_lt3; docs/research/LT_live_terrain.md §3, §7).

The LTP1 array `collision_tree` (terrain_physics.tree_bytes: tree domain, root AABB copy, nodes) of tools/re/lt_live.py must be, byte
for byte, the tree inside the physics packfile terrain_gen_vanilla.edit_patch writes for the same delta; its structure bytes (child
offsets, leaf keys) must equal the unedited file's (the DLL writes it over the loaded packfile in place); the root only grows, in
8 m steps; every grown leaf covers the box the edit asked for. Also writes the fixtures mod/tests/lt3_test.cpp reads
(build/lt/lt3_*.ltp1, *_file_tree.bin, *.json).

Same data as test_lt1: vanilla patches through build/assets.db, the island's from build/verify_lt0/out. Skipped without them."""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import lt_live  # noqa: E402
import terrain_edit  # noqa: E402
import terrain_gen_vanilla as tgv  # noqa: E402
import terrain_physics as tph  # noqa: E402

ISLAND = os.path.join(WS, "build", "verify_lt0", "out")
HAVE_VANILLA = os.path.exists(os.path.join(WS, "build", "assets.db"))
LT = os.path.join(WS, "build", "lt")
SMALL = (-16384 + 54 * 512 + 256.0, 15088.0)  # the middle of La Galera's patch 54,61
# (px, pz, dab X, dab Z, sigma, height): small strokes (leaves only) and a tall one (the root grows)
DABS = [(54, 61, 11724.0, 15088.0, 20.0, 10.0), (22, 16, -16384 + 22 * 512 + 250.0, -16384 + 16 * 512 + 300.0, 30.0, -8.0),
        (30, 28, -16384 + 31 * 512 + 0.0, -16384 + 28 * 512 + 256.0, 25.0, 12.0), (54, 61, 11724.0, 15088.0, 40.0, 220.0)]


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def file_tree(dec):
    """tree_bytes of the physics packfile inside a decoded patch."""
    return tph.tree_bytes(tph.Packfile(dec.phys_raw))


def parse(blob):
    """(domain (lo, hi), root AABB copy (lo, hi), nodes bytes, count) of a collision_tree blob."""
    f = struct.unpack_from("<16f", blob, 0)
    nodes = blob[64:]
    assert len(nodes) % 6 == 0
    return (f[0:3], f[4:7]), (f[8:11], f[12:15]), nodes, len(nodes) // 6


def walk_blob(blob):
    """[(index, (lo, hi), is_leaf, key)] decoded from the blob alone (Codec3Axis6, as terrain_physics.walk)."""
    dom, _, nodes, count = parse(blob)
    out = []
    stack = [(0, (list(dom[0]), list(dom[1])))]
    while stack:
        i, parent = stack.pop()
        x, y, z, hi, lo = struct.unpack_from("<4BH", nodes, i * 6)
        box = tph.decode_child(parent, (x, y, z))
        if hi & 0x80:
            v = lo | (hi & 0x7F) << 16
            out.append((i, box, False, v))
            stack.append((i + 2 * v, box))
            stack.append((i + 1, box))
        else:
            out.append((i, box, True, lo | hi << 16))
    assert len(out) == count, (len(out), count)
    return out


def diff_counts(a, b):
    """(node records whose box bytes differ, of them leaves, structure bytes equal) between two trees of one patch."""
    _, _, na, n = parse(a)
    _, _, nb, m = parse(b)
    assert n == m
    changed = leaves = 0
    same = True
    for i in range(n):
        o = 6 * i
        same &= na[o + 3:o + 6] == nb[o + 3:o + 6]
        if na[o:o + 3] != nb[o:o + 3]:
            changed += 1
            leaves += not (nb[o + 3] & 0x80)
    return changed, leaves, same


class LT3(unittest.TestCase):
    roots = [ISLAND]

    @classmethod
    def setUpClass(cls):
        if not HAVE_VANILLA:
            raise unittest.SkipTest("build/assets.db missing")
        cls.tmp = tempfile.mkdtemp(prefix="lt3_")
        cls.grows = []
        cls._refit = tph.refit

        def spy(pf, grow, root_step=0.0):  # keep what each refit was asked to cover
            cls.grows.append(dict(grow))
            return cls._refit(pf, grow, root_step)
        tph.refit = spy

    @classmethod
    def tearDownClass(cls):
        tph.refit = cls._refit
        shutil.rmtree(cls.tmp, ignore_errors=True)
        os.environ.pop(tgv.VIEW_ENV, None)

    def dab(self, x, z, sigma, h, stroke=1, w=None):
        """{(px, pz): (meta, arrays, E, worker, grow)} for every patch one dab made (fresh worker unless given)."""
        w = w or lt_live.Worker(self.roots)
        out = {}
        tiles = lt_live.dab_tiles(x, z, sigma, h)
        w.tiles.update({k: v.copy() for k, v in tiles.items()})
        cand = sorted({(a + dx, b + dz) for a, b in tiles for dx in (-1, 0, 1) for dz in (-1, 0, 1)})
        for px, pz in cand:
            n = len(self.grows)
            data, info = w.edit(px, pz, stroke)
            if data is None:
                continue
            meta, arrs = lt_live.read_payload(data)
            D, x0, z0 = w.padded(px, pz)
            grow = self.grows[n] if len(self.grows) > n else None
            out[(px, pz)] = (meta, arrs, lt_live.RasterEdit(w.states[(px, pz)].ground, D, x0, z0), w, grow, data)
        return out

    def test_tree_equals_the_file_edit_patch_writes(self):
        os.environ[tgv.VIEW_ENV] = self.roots[0]
        seen = 0
        for px, pz, x, z, sigma, h in DABS:
            out = self.dab(x, z, sigma, h)
            self.assertIn((px, pz), out)
            for (qx, qz), (meta, arrs, E, w, _, _) in out.items():
                if lt_live.TREE not in arrs:
                    continue
                seen += 1
                dst, _ = tgv.edit_patch(9, qx, qz, E, os.path.join(self.tmp, f"f_{qx}_{qz}_{h}"))
                adf, lib, values = terrain_edit.load(dst)
                ref = file_tree(tgv.Decoded(9, qx, qz, adf, lib, values))
                self.assertEqual(arrs[lt_live.TREE], ref, f"patch {qx},{qz} (dab {h} m): payload tree != the tree in edit_patch's file")
                # base = the unedited file's tree (what the game holds after loading it)
                self.assertEqual(meta["base"][lt_live.TREE], lt_live.crc(file_tree(w.states[(qx, qz)].dec)), f"patch {qx},{qz} base")
        self.assertGreaterEqual(seen, 4)

    def test_structure_kept_root_grows_in_8_m_steps(self):
        grew = 0
        for px, pz, x, z, sigma, h in DABS:
            for (qx, qz), (meta, arrs, E, w, _, _) in self.dab(x, z, sigma, h).items():
                if lt_live.TREE not in arrs:
                    continue
                new, old = arrs[lt_live.TREE], file_tree(w.states[(qx, qz)].dec)
                self.assertEqual(len(new), len(old))
                changed, leaves, same = diff_counts(old, new)
                self.assertTrue(same, f"patch {qx},{qz}: structure bytes changed (the DLL writes the tree in place)")
                self.assertGreater(changed, 0)
                (dlo0, dhi0), _, _, _ = parse(old)
                (dlo, dhi), (alo, ahi), _, _ = parse(new)
                self.assertEqual((dlo, dhi), (alo, ahi), "domain and the shape's AABB copy must agree")
                for a in range(3):
                    self.assertLessEqual(dlo[a], dlo0[a])
                    self.assertGreaterEqual(dhi[a], dhi0[a])
                    for v, v0 in ((dlo[a], dlo0[a]), (dhi[a], dhi0[a])):
                        if v != v0:
                            self.assertEqual(v % tph.ROOT_STEP, 0.0, f"patch {qx},{qz}: a grown root side ({v}) is not on the 8 m grid")
                grew += (dlo, dhi) != (dlo0, dhi0)
        self.assertGreaterEqual(grew, 1, "the tall dab must grow a root")

    def test_small_stroke_on_a_low_spot_keeps_the_root(self):
        # +1 m in the middle of La Galera's patch: the leaves grow (+2 m margin), the root (up to 1122 m) does not: no body recreate in
        # the game. (Near a patch border the 2 m margin pushes the root out in X / Z once: to the next 8 m line.)
        out = self.dab(SMALL[0], SMALL[1], 15.0, 1.0)
        meta, arrs, E, w, _, _ = out[(54, 61)]
        (dlo, dhi), _, _, _ = parse(arrs[lt_live.TREE])
        (dlo0, dhi0), _, _, _ = parse(file_tree(w.states[(54, 61)].dec))
        self.assertEqual((dlo, dhi), (dlo0, dhi0))

    def test_grown_leaves_cover_the_edit(self):
        for px, pz, x, z, sigma, h in DABS:
            for (qx, qz), (meta, arrs, E, w, grow, _) in self.dab(x, z, sigma, h).items():
                if lt_live.TREE not in arrs:
                    continue
                self.assertTrue(grow)
                worst = 0.0
                for _, (lo, hi), leaf, key in walk_blob(arrs[lt_live.TREE]):
                    if leaf and key in grow:
                        g = grow[key]
                        worst = max(worst, max(max(lo[a] - g[0][a], g[1][a] - hi[a]) for a in range(3)))
                self.assertLess(worst, 2e-3, f"patch {qx},{qz}: a grown leaf misses its edit box by {worst:.4f} m")

    def test_refit_without_growth_is_byte_identical(self):
        dec = tgv.Decoded.load(9, 54, 61)
        pf = tph.Packfile(dec.phys_raw)
        before = bytes(pf.d)
        tph.refit(pf, {}, root_step=tph.ROOT_STEP)
        self.assertEqual(bytes(pf.d), before)

    def test_worker_sends_the_tree_only_when_it_changed(self):
        w = lt_live.Worker(self.roots)
        a = self.dab(11724.0, 15088.0, 20.0, 10.0, 1, w)[(54, 61)]
        self.assertIn(lt_live.TREE, a[1])
        b = self.dab(11724.0, 15088.0, 20.0, 10.5, 2, w)[(54, 61)]
        if lt_live.TREE in b[1]:
            self.assertEqual(b[0]["base"][lt_live.TREE], lt_live.crc(a[1][lt_live.TREE]))
        # back to 0: render arrays = the file's again, the grown tree stays in the game (not sent again)
        st = w.states[(54, 61)]
        w.tiles = {k: v * 0 for k, v in w.tiles.items()}
        data, info = w.edit(54, 61, 3)
        if data is not None:
            meta, arrs = lt_live.read_payload(data)
            self.assertNotIn(lt_live.TREE, arrs)
        w.ack(54, 61, False)
        self.assertEqual(st.tree_installed, st.tree_base)
        w2 = lt_live.Worker(self.roots, collision=False)
        self.assertNotIn(lt_live.TREE, self.dab(11724.0, 15088.0, 20.0, 10.0, 1, w2)[(54, 61)][1])

    def test_write_fixtures_for_lt3_test(self):
        """build/lt/lt3_54_61{,_small}.ltp1 + _file_tree.bin + .json: what mod/tests/lt3_test.cpp checks its C++ side against."""
        os.makedirs(LT, exist_ok=True)
        for tag, (x, z, sigma, h) in (("", (11724.0, 15088.0, 40.0, 220.0)), ("_small", (SMALL[0], SMALL[1], 15.0, 1.0))):
            meta, arrs, E, w, grow, data = self.dab(x, z, sigma, h)[(54, 61)]
            old = file_tree(w.states[(54, 61)].dec)
            new = arrs[lt_live.TREE]
            changed, leaves, same = diff_counts(old, new)
            (dlo0, dhi0), _, _, _ = parse(old)
            (dlo, dhi), _, _, _ = parse(new)
            with open(os.path.join(LT, f"lt3_54_61{tag}.ltp1"), "wb") as fh:
                fh.write(data)
            with open(os.path.join(LT, "lt3_54_61_file_tree.bin"), "wb") as fh:
                fh.write(old)
            exp = {"nodes": len(old[64:]) // 6, "changed": changed, "changed_leaves": leaves, "structure_same": same,
                   "root_grew": (dlo, dhi) != (dlo0, dhi0), "file_crc": lt_live.crc(old), "tree_crc": lt_live.crc(new),
                   "domain": list(dlo) + list(dhi), "file_domain": list(dlo0) + list(dhi0)}
            with open(os.path.join(LT, f"lt3_54_61{tag}.json"), "w") as fh:
                json.dump(exp, fh, indent=1)
            self.assertEqual(exp["root_grew"], tag == "")


if __name__ == "__main__":
    unittest.main()
