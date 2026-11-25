"""Injected faults for terrain_gen_check (OP-4): python -E -P tools/editor/test_checker_faults.py

Writes good patches with the generator (synthetic ground, templates in build/clone_c), breaks each in one way that the engine would
punish, and checks that terrain_gen_check names the fault. A checker that is made faster must keep catching every one of these; the
same file runs against the frozen reference bundle's (older) checker and generator with
    JC3_CHECKER_ROOT=build/opt/ref python -E -P tools/editor/test_checker_faults.py
The faults: a collision leaf missing, a wrong bounding sphere, a hole in the control mesh, a bad DynamicMemoryRequirements, and a
broken fan quad (the centre vertex of one fan triangle moved off its fan; the centre's texel coordinates outside its tile).
The faults are written through terrain_edit (the generator's own ADF writer), not through the checker's decoder.
"""
import contextlib
import io
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zlib
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
ROOT = os.path.abspath(os.path.join(WS, os.environ["JC3_CHECKER_ROOT"])) if os.environ.get("JC3_CHECKER_ROOT") else WS
sys.path.insert(0, os.path.join(ROOT, "tools", "re"))
import terrain_edit  # noqa: E402
import terrain_gen as tg  # noqa: E402
import terrain_gen_check as tgc  # noqa: E402
import terrain_mesh_adaptive as tma  # noqa: E402
import terrain_physics as tph  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_t6  # noqa: E402

HAVE_TEMPLATES = os.path.isdir(tg.TEMPLATE_DIR)
PX, PZ = 10, 44                                  # the LOD 9 patch (origin (-11264, 6144)) and its LOD 10 parent's neighbour below
QUAD = struct.Struct("<IIHHHHIf")                # QuadInfos record: start | count << 24, group, s0 t0 s1 t1, bounding sphere, metric


class Hills:
    """A sea floor with a ridge and a cliff and two steep bumps, so the adaptive mesher splits unevenly (T-junctions, fans)."""
    seed = 1

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        u, v = x + 11008.0, z - 6400.0
        ridge = 180 * np.exp(-((u - 250) ** 2 + (v - 260) ** 2) / 9000.0)
        cliff = 25 / (1 + np.exp(-(u - 120) / 2.0))
        bump = 40 * np.exp(-((u - 90) ** 2 + (v - 140) ** 2) / 1500.0) + 25 * np.exp(-((u - 380) ** 2 + (v - 400) ** 2) / 2500.0)
        return tg.SEA - 30 + ridge + cliff + bump + 3 * np.sin(u / 7.0) * np.cos(v / 9.0)


class Land:
    """Gentle forested land 25 m above the sea, so a LOD 10 patch bakes thousands of trees."""
    seed = 1

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        return tg.SEA + 25 + 18 * np.sin(x / 180.0) * np.cos(z / 230.0) + 12 * np.sin(x / 41.0 + z / 53.0)


def raw_of(arr):
    return zlib.decompress(bytes(arr.data))


def put(mesh, field, size_field, data):
    mesh[field].data = zlib.compress(bytes(data), 9)
    mesh[size_field] = len(data)


def instance(names, values, name):
    return values[names.index(name)]


def index_list(mesh):
    """(triangle corner -> vertex entry list, struct code, size) of a mesh's index buffer."""
    size = mesh["IndexTypeSize"]
    fmt = "<H" if size == 2 else "<I"
    ib = raw_of(mesh["Indices"])
    return struct.unpack(f"<{len(ib) // size}{fmt[1]}", ib), fmt, size


def shifted_copy(mesh, vi, dx_raw):
    """Append a position entry (vertex entry vi's, dx_raw position units off in X) and a vertex entry that uses it with the same texel
    coordinate. Returns (Vertices bytes, Vertices2 bytes, the new vertex entry's index)."""
    vb, pb = bytearray(raw_of(mesh["Vertices"])), bytearray(raw_of(mesh["Vertices2"]))
    pi, uv = struct.unpack_from("<II", vb, vi * 8)
    xy, zw, n = struct.unpack_from("<III", pb, pi * 12)
    assert (xy & 0xFFFF) + dx_raw < 65536
    pb += struct.pack("<III", ((xy & 0xFFFF) + dx_raw) | (xy >> 16 << 16), zw, n)
    vb += struct.pack("<II", len(pb) // 12 - 1, uv)
    return vb, pb, len(vb) // 8 - 1


def run_checker(path, H):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok = tgc.check_patch(path, H)
    return ok, buf.getvalue()


def mutate(src, dst, fn):
    """Load src with the generator's ADF reader, let fn break something in (names, values), write dst."""
    adf, lib, values = terrain_edit.load(src)
    names = [lib[i.type_hash].name for i in adf.instances]
    fn(names, values)
    terrain_edit.save(adf, lib, values, dst)


def fan_quads(q):
    """Quad indices whose triangles are a centre fan (5 or more triangles)."""
    return [k for k in range(len(q) // 24) if QUAD.unpack_from(q, k * 24)[0] >> 24 >= 5]


def centre_vertex(idx, start, cnt):
    """The vertex entry that every triangle of the quad has: a fan's centre."""
    common = set(idx[start * 3:start * 3 + 3])
    for t in range(start + 1, start + cnt):
        common &= set(idx[t * 3:t * 3 + 3])
    return common.pop() if len(common) == 1 else None


@unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
class Faults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="checker_faults_")
        old = dict(tg.MESH), tma.FANS
        try:
            tg.MESH.update(mode="adaptive", budget=2048, tol=4.0, directions="vertical")
            tma.FANS = True
            cls.H9 = test_t6.baked(Hills(), (1, 5))
            cls.p9, cls.st9 = tg.write_patch(cls.d, 9, PX, PZ, cls.H9, 24)
        finally:
            tg.MESH.clear()
            tg.MESH.update(old[0])
            tma.FANS = old[1]
        cls.H10 = test_t6.baked(Land(), (2, 5))
        cls.p10, cls.st10 = tg.write_patch(cls.d, 10, 10, 22, cls.H10, 16)
        cls.p11, _ = tg.write_patch(cls.d, 11, 5, 11, cls.H10, 16)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def broken(self, name, src, fn):
        """src with fn's fault in a folder of its own: the checker reads the LOD and patch coordinates from the file name."""
        folder = os.path.join(self.d, name)
        os.makedirs(folder, exist_ok=True)
        dst = os.path.join(folder, os.path.basename(src))
        mutate(src, dst, fn)
        return dst

    def caught(self, dst, H, message):
        ok, text = run_checker(dst, H)
        if os.environ.get("JC3_FAULTS_VERBOSE"):
            print("%s: %s" % (os.path.basename(os.path.dirname(dst)), text.strip().splitlines()[-1][:600]), file=sys.stderr)
        self.assertFalse(ok, text)
        self.assertIn(message, text)
        return text

    # ---- the good patches pass, so a fault is the only difference

    def test_good_patches_pass(self):
        for p, H in ((self.p9, self.H9), (self.p10, self.H10), (self.p11, self.H10)):
            ok, text = run_checker(p, H)
            self.assertTrue(ok, text)
        self.assertGreater(self.st9["fans"], 3)                        # the LOD 9 patch has fan quads to break
        self.assertGreater(self.st10["trees"], 1000)

    # ---- a patch from other ground (port review, finding 4): both tiers, also on the types whose full check had no height verdict

    @unittest.skipIf(os.environ.get("JC3_CHECKER_ROOT"), "the reference's checker has no such rule")
    def test_a_patch_from_the_wrong_ground_is_caught_by_both_tiers(self):
        class Off:
            def __init__(self, H, dy):
                self.H, self.dy = H, dy

            def __call__(self, x, z):
                return self.H(x, z) + self.dy

            def __getattr__(self, k):
                return getattr(self.H, k)
        for p, H in ((self.p9, self.H9), (self.p10, self.H10), (self.p11, self.H10)):
            for dy in (1.0, 100.0):
                ok, text = run_checker(p, Off(H, dy))
                self.assertFalse(ok, text)
                self.assertIn("corners off the heightfield", text)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), mock.patch.object(tgc, "sample_reasons", lambda *a: []):
                    ok = tgc.check_patch(p, Off(H, dy), (0.0, 0))
                self.assertFalse(ok, buf.getvalue())
                self.assertIn("[light]", buf.getvalue())
                self.assertIn("corners off the heightfield", buf.getvalue())

    # ---- 1. a collision leaf missing

    def test_missing_leaf(self):
        def fn(names, values):
            v = instance(names, values, "PhysicsStreamPatchType")
            pf = tph.Packfile(raw_of(v["ResourceContainer"]))
            _, nodes, _ = pf.tree()
            leaves = [(i, key) for i, _, leaf, key in tph.walk(pf) if leaf]
            i = leaves[len(leaves) // 2][0]
            other = leaves[len(leaves) // 3][1]                         # a leaf takes another leaf's key: its own triangle has none left
            pf.d[nodes + i * 6 + 3] = other >> 16
            struct.pack_into("<H", pf.d, nodes + i * 6 + 4, other & 0xFFFF)
            v["ResourceContainer"].data = zlib.compress(bytes(pf.d), 9)
        dst = self.broken("missing_leaf", self.p9, fn)
        self.caught(dst, self.H9, "collision leaf keys")

    # ---- 2. a wrong bounding sphere

    def test_wrong_sphere(self):
        def fn(names, values):
            mesh = instance(names, values, "TerrainPatch")["TerrainMesh"][0]
            q = bytearray(raw_of(mesh["QuadInfos"]))
            k = (len(q) // 24) // 2
            a, g, s0, t0, s1, t1, bi, m = QUAD.unpack_from(q, k * 24)
            cx = bi & 255
            bi = (bi & ~255) | ((cx + 40) % 256 if cx + 40 < 256 else cx - 40)       # the centre 40 sphere units (160 m) away
            QUAD.pack_into(q, k * 24, a, g, s0, t0, s1, t1, bi, m)
            put(mesh, "QuadInfos", "UncompressedQuadInfosSize", q)
        dst = self.broken("wrong_sphere", self.p9, fn)
        self.caught(dst, self.H9, "sphere miss")

    # ---- 3. a hole in the control mesh

    def test_hole(self):
        """One corner of a plain quad gets a position of its own (3 m off): its edges no longer meet the neighbours' edges."""
        def fn(names, values):
            mesh = instance(names, values, "TerrainPatch")["TerrainMesh"][0]
            qb = raw_of(mesh["QuadInfos"])
            k = next(k for k in range(len(qb) // 24 // 2, len(qb) // 24) if QUAD.unpack_from(qb, k * 24)[0] >> 24 == 2)      # a two-triangle quad
            start, cnt = QUAD.unpack_from(qb, k * 24)[0] & 0x7FFFFF, 2
            idx, fmt, size = index_list(mesh)
            vi = idx[start * 3]
            vb, pb, new = shifted_copy(mesh, vi, 200)
            ib = bytearray(raw_of(mesh["Indices"]))
            for p in range(start * 3, (start + cnt) * 3):                              # both triangles of the quad move together
                if idx[p] == vi:
                    struct.pack_into(fmt, ib, p * size, new)
            put(mesh, "Vertices", "UncompressedVertexSize", vb)
            put(mesh, "Vertices2", "UncompressedVertexSize2", pb)
            put(mesh, "Indices", "UncompressedIndexSize", ib)
        dst = self.broken("hole", self.p9, fn)
        self.caught(dst, self.H9, "open control-mesh edges (holes)")

    # ---- 4. a bad DynamicMemoryRequirements

    def test_bad_dynamic_memory_requirements(self):
        def fn(names, values):
            head = instance(names, values, "StreamPatchFileHeader")
            head["DynamicMemoryRequirements"] = head["DynamicMemoryRequirements"] - 24 * 7000     # the trees' share, and more, missing
        dst = self.broken("bad_dmr", self.p10, fn)
        self.caught(dst, self.H10, "DynamicMemoryRequirements")

    # ---- 5. a broken fan quad

    def test_fan_centre_off_its_fan(self):
        """One fan triangle uses a copy of the centre vertex that sits 1.9 m away: the fan's inner edges no longer meet."""
        def fn(names, values):
            mesh = instance(names, values, "TerrainPatch")["TerrainMesh"][0]
            qb = raw_of(mesh["QuadInfos"])
            fans = fan_quads(qb)
            start, cnt = QUAD.unpack_from(qb, fans[len(fans) // 2] * 24)[0] & 0x7FFFFF, QUAD.unpack_from(qb, fans[len(fans) // 2] * 24)[0] >> 24
            idx, fmt, size = index_list(mesh)
            vi = centre_vertex(idx, start, cnt)
            vb, pb, new = shifted_copy(mesh, vi, 120)
            ib = bytearray(raw_of(mesh["Indices"]))
            p = next(p for p in range(start * 3, start * 3 + 3) if idx[p] == vi)          # the first triangle only
            struct.pack_into(fmt, ib, p * size, new)
            put(mesh, "Vertices", "UncompressedVertexSize", vb)
            put(mesh, "Vertices2", "UncompressedVertexSize2", pb)
            put(mesh, "Indices", "UncompressedIndexSize", ib)
        dst = self.broken("fan_crack", self.p9, fn)
        self.caught(dst, self.H9, "open control-mesh edges (holes)")

    def test_fan_centre_texel_outside_its_tile(self):
        """The fan's centre vertex carries a texel coordinate outside the quad's tile: its triangles cover texels of other quads."""
        def fn(names, values):
            tp = instance(names, values, "TerrainPatch")
            mesh = tp["TerrainMesh"][0]
            w = tp["TerrainDisplacementTexture"]["Width"]
            qb = raw_of(mesh["QuadInfos"])
            a, g, s0, t0, s1, t1, bi, m = QUAD.unpack_from(qb, fan_quads(qb)[0] * 24)
            idx, fmt, size = index_list(mesh)
            vi = centre_vertex(idx, a & 0x7FFFFF, a >> 24)
            vb = bytearray(raw_of(mesh["Vertices"]))
            pi, uv = struct.unpack_from("<II", vb, vi * 8)
            tx = s0 - 4 if s0 >= 4 else s1 + 4                                         # four texels outside the tile, still inside the atlas
            self.assertTrue(0 <= tx < w)
            struct.pack_into("<II", vb, vi * 8, pi, -(-tx * 65536 // w) | (uv >> 16) << 16)       # ceil: floor(u * w / 65536) = tx
            put(mesh, "Vertices", "UncompressedVertexSize", vb)
        dst = self.broken("fan_uv", self.p9, fn)
        self.caught(dst, self.H9, "texel outside tile")


class OpenEdges(unittest.TestCase):
    """terrain_gen_check.open_edges on a 512 m patch filled by two columns: the left quad (two triangles) meets three right-hand quads' worth of
    triangles at x = 256, where the right side has a vertex T in the middle of the left quad's edge (a T-junction). Needs no templates."""
    A, B, C, D = (0, 0, 0), (256, 0, 0), (256, 0, 512), (0, 0, 512)
    E, G, H, T = (512, 0, 0), (512, 0, 256), (512, 0, 512), (256, 0, 256)
    POINTS = [A, B, C, D, E, G, H, T]
    TRIS = [(0, 1, 2), (0, 2, 3), (1, 4, 5), (1, 5, 7), (7, 5, 6), (7, 6, 2)]       # A B C, A C D, B E G, B G T, T G H, T H C

    def holes(self, tris, rim_extra=None):
        idx = [i for t in tris for i in t]
        verts = [(tuple(float(c) for c in p), (0.0, 1.0, 0.0), (0, 0)) for p in self.POINTS]
        return tgc.open_edges(idx, verts, 512.0, rim_extra)

    def test_a_t_junction_matched_against_the_pieces_is_no_hole(self):
        self.assertEqual(self.holes(self.TRIS), [])

    def test_a_missing_triangle_leaves_its_inner_edges_open(self):
        self.assertEqual(len(self.holes(self.TRIS[:4] + self.TRIS[5:])), 2)           # T G H gone: T-G and T-H are used once, off the rim

    def test_rim_extra_points_count_as_rim(self):
        self.assertEqual(self.holes(self.TRIS[:4] + self.TRIS[5:], [self.T]), [])


if __name__ == "__main__":
    unittest.main()
