"""Injected faults for terrain_gen_check (OP-4): python -E -P tools/editor/test_checker_faults.py

Writes good patches with the generator (synthetic ground, templates in build/clone_c), breaks each in one way that the engine would
punish, and checks that terrain_gen_check names the fault. A checker that is made faster must keep catching every one of these; the
same file runs against the frozen reference bundle's (older) checker and generator with
    JC3_CHECKER_ROOT=build/opt/ref python -E -P tools/editor/test_checker_faults.py
The faults: a collision leaf missing, a wrong bounding sphere, a hole in the control mesh, a bad DynamicMemoryRequirements, and a
broken fan quad (the centre vertex of one fan triangle moved off its fan; the centre's texel coordinates outside its tile).
SculptFaults (3D sculpt, docs/sculpt3d.md): a rock arm across a patch border on a steep hillside passes, and every rule for ground and sculpt beside each other still
catches its fault there; a rule taken out of the checker, or sculpt_quads without one of its conditions, fails at least one of them. SculptQuads: sculpt_quads alone.
The faults are written through terrain_edit (the generator's own ADF writer), not through the checker's decoder.
"""
import contextlib
import io
import json
import os
import re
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
if ROOT == WS:                                   # (the reference bundle has no sculpt)
    import terrain_sculpt3d  # noqa: E402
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


class CliffHill:
    """A steep hillside: a slope of 0.5 with a cliff of 26 m over about 4 m across it (slope up to 6), its edge winding along x: ground like that of the build of 2026-12-28 whose
    sculpted walls, just beside the changed columns, were measured as ground."""
    seed, mid = 1, 6400.0                                      # (mid: the z of the cliff)

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        v = z - self.mid
        return tg.SEA + 40 + 40 * (1 + np.tanh(v / 80.0)) + 13 * (1 + np.tanh((v - 4.0 * np.sin(x / 19.0)) / 2.0))


class BorderCliff(CliffHill):
    """The same cliff along the border z = 6144 between two rows of patches."""
    mid = 6144.0


ARM = [(-10771.18, 1106.96, 6393.94), (-10763.09, 1105.62, 6392.83), (-10755.0, 1104.28, 6391.73), (-10746.91, 1102.94, 6390.62), (-10738.82, 1101.6, 6389.52)]
# another one, 20 m long, whose rock meets the border so flat that the mesher puts a border vertex off the plane x = -10752, 0.28 m into patch 10
ARM_OFF_PLANE = [(-10762.56, 1106.83, 6394.13), (-10757.66, 1108.54, 6393.54), (-10752.75, 1110.25, 6392.94), (-10747.84, 1111.96, 6392.35), (-10742.93, 1113.67, 6391.75)]


def arm(up=0.0, path=ARM):
    """The op log of one extruded arm, 33 m long and 12 m thick, out of that cliff and across the border x = -10752 of two patches (`up`: the same arm that much higher; `path`:
    another one)."""
    return json.dumps({"v": 1, "vs": 0.5, "tool": "extrude", "shape": "capsule", "falloff": "smooth", "r": 6.0, "s": 1.0, "hard": 0.0, "param": 4.5,
                       "dabs": [[x, y + up, z, 0.0, 1.0, 0.0] for x, y, z in path]}) + "\n"


class Mesh9:
    """A LOD 9 file's control mesh and displacement as arrays to break (from the ADF values, not through the checker's decoder); `write` puts them back."""
    STEP = np.array([1 / 64, 4352 / 65535, 1 / 64])            # m of one unit of a position entry
    TEXEL = 128.0 / 65535                                      # m of one unit of a displacement texel

    def __init__(self, names, values, px, pz):
        tp = instance(names, values, "TerrainPatch")
        self.mesh, self.tex = tp["TerrainMesh"][0], tp["TerrainDisplacementTexture"]
        self.w, self.h = self.tex["Width"], self.tex["Height"]
        self.vb = np.frombuffer(raw_of(self.mesh["Vertices"]), "<u4").reshape(-1, 2).copy()
        pb = np.frombuffer(raw_of(self.mesh["Vertices2"]), "<u4").reshape(-1, 3).astype(np.int64)
        self.raw = np.stack([pb[:, 0] & 0xFFFF, pb[:, 0] >> 16, pb[:, 1] & 0xFFFF], 1)        # (x, y, z) in units
        self.w3, self.dir = pb[:, 1] >> 16, pb[:, 2]
        flat, _, self.isize = index_list(self.mesh)
        self.tri = np.array(flat, np.int64).reshape(-1, 3)
        self.disp = np.frombuffer(raw_of(self.tex["Displacement"]), "<u2").copy()
        q = raw_of(self.mesh["QuadInfos"])
        a = np.array([QUAD.unpack_from(q, k * 24)[0] for k in range(len(q) // 24)], np.int64)
        self.start, self.cnt = a & 0x7FFFFF, a >> 24
        self.org = np.array([*tg.worldlayout.patch_origin(px, pz, 512.0)])[[0, 0, 1]] * [1, 0, 1]

    def corners(self, k):
        """The vertex entries of quad k: 00, 01, 11, 10 of a two-triangle quad (its triangles are 00 01 11 and 00 11 10); all of a fan's."""
        t = self.tri[self.start[k]:self.start[k] + self.cnt[k]]
        return [t[0][0], t[0][1], t[0][2], t[1][2]] if self.cnt[k] == 2 else sorted(set(t.ravel().tolist()))

    def at(self, v):
        """World points of the vertex entries v."""
        return self.raw[self.vb[v, 0]] * self.STEP - 128.0 + self.org

    def is_ground(self, k):
        """A height-field quad: a fan, or four corners on a rectangle along x / z, on the mesher's 2 m lattice."""
        c = self.at(self.corners(k))[:, [0, 2]].tolist()
        return self.cnt[k] != 2 or (all(v % 2.0 == 0.0 for p in c for v in p) and len({tuple(p) for p in c}) == 4 and len({p[0] for p in c}) == 2 and len({p[1] for p in c}) == 2)

    def move(self, v, d):
        """The vertex of entry v moves by d units, for every quad that has it (each entry at that point, so no hole opens)."""
        self.raw[(self.raw == self.raw[self.vb[v, 0]]).all(1)] += np.asarray(d, np.int64)

    def direction(self, v):
        n = int(self.dir[self.vb[v, 0]])
        b = np.array([n & 255, n >> 8 & 255, n >> 16 & 255])
        return np.where(b > 127, b - 256, b) / 127.0

    def texel(self, *vs):
        """The index of the texel halfway between the vertex entries `vs` of one quad (tiles are odd: there is one)."""
        uv = self.vb[list(vs), 1].astype(np.int64)
        u, v = ((uv & 0xFFFF) * self.w // 65536).sum(), ((uv >> 16) * self.h // 65536).sum()
        assert u % len(vs) == 0 and v % len(vs) == 0
        return int(v // len(vs) * self.w + u // len(vs))

    def shift(self, texel, d):
        """That texel moves d m along its direction."""
        self.disp[texel] = int(self.disp[texel]) + round(d / self.TEXEL)

    def write(self):
        r = self.raw
        assert r.min() >= 0 and r.max() < 65536
        put(self.mesh, "Vertices2", "UncompressedVertexSize2", np.stack([r[:, 0] | r[:, 1] << 16, r[:, 2] | self.w3 << 16, self.dir], 1).astype("<u4").tobytes())
        put(self.mesh, "Indices", "UncompressedIndexSize", self.tri.astype("<u%d" % self.isize).tobytes())
        self.tex["Displacement"].data = zlib.compress(self.disp.astype("<u2").tobytes(), 9)


def lax_quads(rect, reach):
    """tgc.sculpt_quads with one of its two conditions left out: a height-field quad stands on a rectangle and its texels are not too close, a sculpt quad has a change within
    SCULPT_REACH. A fault such a checker lets through is one that condition is there for."""
    def fn(pos, v3, start, cnt, seg, ox, oz, solid):
        out = np.zeros(len(cnt), bool)
        o = np.linspace(-tgc.SCULPT_REACH, tgc.SCULPT_REACH, 7)
        for k in np.flatnonzero(cnt == 2):
            c = pos[v3[start[k]:start[k] + 2].ravel()][:, [0, 2]]
            box = all(len(np.unique(np.round(c[:, i], 3))) == 2 for i in (0, 1))
            X, Z = np.broadcast_arrays(c[:, 0, None, None] + ox + o[None, :, None], c[:, 1, None, None] + oz + o[None, None, :])
            dense = np.ptp(c, axis=0).max() < (tgc.tg.MIN_TEXEL_SPACING - 0.005) * seg[k]
            out[k] = (not rect or not box or dense) and (not reach or solid.covers(X, Z).any())
        return out
    return fn


class Breaking:
    """What the fault cases share: `broken` writes a file with one fault, `caught` checks it."""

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

    def only(self, dst, H, message):
        """caught, and by nothing else: without the check that says `message` the file would pass."""
        text = self.caught(dst, H, message)
        self.assertEqual(len(re.findall(r"'[^']+'", text.split("ERRORS")[-1])), 1, text)
        return text


@unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
class Faults(Breaking, unittest.TestCase):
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

    # ---- a tree off the ground: named with its place, and marked as a patch that is fine without its trees (the terrain step then leaves them out)

    @unittest.skipIf(os.environ.get("JC3_CHECKER_ROOT"), "the reference's checker does not say so")
    def test_a_tree_off_the_ground(self):
        def lift(names, values):
            t = next(v for n, v in zip(names, values) if n == "InstanceDataPatch" and v["InstanceDataLayers"][0]["Instances"])
            i = t["InstanceDataLayers"][0]["Instances"][5]
            i["Y"] = i["Y"] + 4096 // 2
            ox, oz = tgc.worldlayout.patch_origin(t["PatchX"], t["PatchZ"], 512)
            self.at = "tree height off ground 0.50 m at (%.0f, %.0f)" % (ox + i["X"] / 128, oz + i["Z"] / 128)

        def both(names, values):
            lift(names, values)
            mesh = instance(names, values, "TerrainPatch")["TerrainMesh"][0]
            q = bytearray(raw_of(mesh["QuadInfos"]))
            a = QUAD.unpack_from(q, 0)
            QUAD.pack_into(q, 0, *a[:6], (a[6] & ~255) | ((a[6] & 255) + 128) % 256, a[7])
            put(mesh, "QuadInfos", "UncompressedQuadInfosSize", q)
        ok, text = run_checker(self.broken("tree_off", self.p10, lift), self.H10)
        self.assertFalse(ok)
        self.assertIn(self.at, text)
        self.assertTrue(text.rstrip().endswith(tgc.ONLY_GROWN), text)
        ok, text = run_checker(self.broken("tree_and_sphere", self.p10, both), self.H10)
        self.assertIn(self.at, text)
        self.assertIn("sphere", text)
        self.assertNotIn(tgc.ONLY_GROWN, text, "a mesh fault still stops the build")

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


@unittest.skipIf(os.environ.get("JC3_CHECKER_ROOT"), "the reference's checker measures a sculpt by its columns alone")
@unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
class SculptFaults(Breaking, unittest.TestCase):
    """A 3D sculpt (docs/sculpt3d.md): an extruded arm over a cliff and across a patch border, written as a build writes it (the ladder of meshes). `near` = beside the sculpt: the column
    is unchanged and a change lies within SCULPT_REACH; `far` = over 40 m from any change."""
    PZ = 44
    TARGET, CORNER, SPACING = "texels off their target surface", "corners off the heightfield", "texel spacing"

    @classmethod
    def setUpClass(cls):
        cls.d, cls.looked = tempfile.mkdtemp(prefix="checker_sculpt_"), {}
        ground = test_t6.baked(CliffHill(), (1, 5))
        cls.H, cls.high = terrain_sculpt3d.Sculpt3dField(ground, arm()), terrain_sculpt3d.Sculpt3dField(ground, arm(up=14.0))
        cls.files = cls.write(cls.H, cls.d)

    @classmethod
    def write(cls, H, out, pxs=(10, 11), pz=None):
        """The files of the patches pxs of row pz (default: both patches of the arm), as a build writes them: {px: path}."""
        run = {"out": out, "grid": 24, "forest": True, "seed": 1, "soft": True, "trees": True, "mix_all": False}
        old = dict(tg.MESH)
        try:
            tg.MESH.update(mode="adaptive", budget=2048, tol=4.0, directions="vertical")
            return {px: tg.write_patch_ladder(run, 9, px, pz or cls.PZ, H, None)[0] for px in pxs}
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def look(self, px):
        """(once per patch) The good patch px as arrays, and per vertex entry how far (m, along x or z) the nearest changed column is (0 = its own column is changed)."""
        if px in self.looked:
            return self.looked[px]
        _, lib, values = adf = terrain_edit.load(self.files[px])
        m = Mesh9([lib[i.type_hash].name for i in adf[0].instances], values, px, self.PZ)
        x0, _, z0 = m.org
        X, Z = (g.ravel() for g in np.meshgrid(np.arange(x0 - 16, x0 + 529), np.arange(z0 - 16, z0 + 529)))
        c = self.H.solid.covers(X, Z)
        P = m.at(np.arange(len(m.vb)))
        d = np.array([np.maximum(np.abs(X[c] - p[0]), np.abs(Z[c] - p[2])).min() for p in P])
        d[self.H.solid.covers(P[:, 0], P[:, 2])] = 0.0
        self.looked[px] = m, d
        return m, d

    def fault(self, name, px, fn):
        """The file of patch px after fn(its arrays)."""
        def broken(names, values):
            m = Mesh9(names, values, px, self.PZ)
            fn(m)
            m.write()
        return self.broken(name, self.files[px], broken)

    def slope(self, p, e=1.0):
        x, _, z = p
        return float(np.hypot(self.H(x + e, z) - self.H(x - e, z), self.H(x, z + e) - self.H(x, z - e))) / (2 * e)

    def ground_quad(self, m, d, name, border=False, slope=(0.3, 1.0)):
        """A 4 m or larger height-field quad of two triangles on ground of that slope, away from the patch's sides or with an edge on the border to the other patch. "near": no column
        of it is changed, but one within SCULPT_REACH of a corner is; "far": none within 40 m."""
        for k in np.flatnonzero(m.cnt == 2):
            c = m.corners(k)
            P = m.at(c)
            on = int((np.abs(P[:, 0] + 10752.0) < 1e-6).sum())
            inside = (np.minimum(P - m.org, m.org + 512.0 - P)[:, [0, 2]] > 8.0).all()
            if (m.is_ground(k) and (0 < d[c].min() <= tgc.SCULPT_REACH if name == "near" else d[c].min() > 40.0) and (on == 2 if border else inside)
                    and all(slope[0] <= self.slope(p) <= slope[1] for p in P)):
                return int(k)
        self.fail("no such quad: the scene changed")

    # ---- the good patches

    def test_an_arm_over_a_cliff_across_a_border_passes(self):
        texts = {}
        for px, p in self.files.items():
            ok, text = run_checker(p, self.H)
            self.assertTrue(ok, text)
            self.assertIn("on folds", text)                    # (texels were held against the solid)
            m, d = self.look(px)
            self.assertGreater(sum(not m.is_ground(k) for k in range(len(m.cnt))), 100)       # (the arm is there, in both patches)
            for k in range(len(m.cnt)):                        # what sculpt_quads relies on: a quad off the rectangle has a change in reach
                self.assertTrue(m.is_ground(k) or d[m.corners(k)].min() <= tgc.SCULPT_REACH, "quad %d of patch %d" % (k, px))
            with mock.patch.object(tgc, "sculpt_quads", lambda pos, v3, start, cnt, *a: np.zeros(len(cnt), bool)):      # the rule before: the column under corner 00 alone
                texts[px] = run_checker(p, self.H)[1]
        self.assertIn(self.TARGET, texts[10])                  # what refused the build of 2026-12-28: the scene has those walls
        self.assertIn(self.SPACING + " 1.0", texts[10])

    def test_a_border_vertex_off_the_border_plane_is_no_hole(self):
        """Where the rock meets a border too flat, the mesher puts the cell's vertex on the rock beside the border plane, the same in both patches (mesher/src/sculpt.rs `off_plane`), and
        counts it as rim (`SculptStats.rim_extra`, mesher/src/patch.rs). Until 2026-12-29 the checker refused such a patch: "2 open control-mesh edges (holes)", each of which is an edge
        of the other patch too."""
        d = os.path.join(self.d, "off_plane")
        H = terrain_sculpt3d.Sculpt3dField(self.H.base, arm(path=ARM_OFF_PLANE))
        for p in self.write(H, d).values():
            ok, text = run_checker(p, H)
            self.assertTrue(ok, text)

    def test_a_sculpt_quad_on_four_lattice_vertices_is_no_ground(self):
        """One point of a 3 m carve on a cliff along a patch border: the patch on the other side gets sculpt quads whose four corners are the mesher's own lattice vertices, up to some
        20 m high on a footprint of exactly 4 x 4 m. The writer lays 4 texels along it by its height. While sculpt_quads called every rectangle ground, the patch was refused as the build of
        2026-12-28 was: "texel spacing 1.00 m", "texels off their target surface by 0.348 m". (The footprint alone cannot tell it from ground: test_ground_quad_off_the_ground.)"""
        H = terrain_sculpt3d.Sculpt3dField(test_t6.baked(BorderCliff(), (1, 5)), json.dumps({
            "v": 1, "vs": 0.5, "tool": "carve", "shape": "capsule", "falloff": "smooth", "r": 3.0, "s": 1.0, "hard": 0.0, "dabs": [[-10992.8, 1131.4, 6154.0, 0.0, 1.0, 0.0]]}) + "\n")
        ok, text = run_checker(self.write(H, os.path.join(self.d, "lattice"), (10,), 43)[10], H)
        self.assertTrue(ok, text)

    # ---- a rim vertex or texel beyond its limit

    def test_rim_vertex_off_the_ground(self):
        """A border vertex 0.33 m up. Beside the sculpt its quads may be the sculpt's (then only the corner rule sees it): its own column is unchanged, so it must stand on the ground."""
        m, d = self.look(10)
        P = m.at(np.arange(len(m.vb)))
        border = [int(v) for v in np.flatnonzero(np.abs(P[:, 0] + 10752.0) < 1e-6)]
        sculpt = {v for k in range(len(m.cnt)) if not m.is_ground(k) for v in m.corners(k)}
        for name, v in (("near", next(v for v in border if v in sculpt and 0 < d[v] <= tgc.SCULPT_REACH)), ("far", next(v for v in border if d[v] > 40.0))):
            self.caught(self.fault("rim_vertex_" + name, 10, lambda m: m.move(v, (0, 5, 0))), self.H, self.CORNER)

    def test_rim_texel_off_the_ground(self):
        """The middle texel of a height-field quad's edge on the border, 0.15 m up: no corner, so only the texel rule sees it."""
        m, d = self.look(10)
        for name in ("near", "far"):
            k = self.ground_quad(m, d, name, border=True, slope=(0.1, 1.0))
            edge = [v for v in m.corners(k) if abs(m.at([v])[0, 0] + 10752.0) < 1e-6]
            self.only(self.fault("rim_texel_" + name, 10, lambda m: m.shift(m.texel(*edge), 0.15)), self.H, self.TARGET)

    def test_sculpt_rim_beyond_the_limit(self):
        """A border vertex of the sculpt, and a border quad's own corner texel, 4.5 m or more off the solid are errors; 2 to 3.5 m off is what the writer allows itself (SOLID_APPROX)."""
        m, d = self.look(10)
        P = m.at(np.arange(len(m.vb)))
        rim = [int(v) for v in np.flatnonzero((d == 0) & (np.abs(P[:, 0] + 10752.0) < 1e-6))]
        cases = [("vertex", lambda v, n: P[v] + [0, 10 * n * Mesh9.STEP[1], 0], lambda v, n: lambda m: m.move(v, (0, 10 * n, 0))),
                 ("texel", lambda v, n: P[v] + n * 0.5 * m.direction(v), lambda v, n: lambda m: m.shift(m.texel(v), n * 0.5))]
        for name, point, fault in cases:
            for lo, hi, bad in ((4.5, 9.0, True), (2.0, 3.5, False)):
                v, n = next((v, n) for v in rim for n in range(2, 24) if lo < float(self.H.solid.dist(point(v, n)[None])[0]) < hi)
                dst = self.fault("sculpt_rim_%s_%s" % (name, bad), 10, fault(v, n))
                if bad:
                    self.caught(dst, self.H, self.TARGET)
                else:
                    self.assertNotIn(self.TARGET, run_checker(dst, self.H)[1])

    def test_a_patch_of_another_sculpt(self):
        """The files against the log of an arm 14 m higher: nothing in the file is wrong, only the solid's own rule can say it."""
        for p in self.files.values():
            text = self.caught(p, self.high, self.TARGET)
            self.assertIn("% of the sculpt texels more than", text)
            self.assertEqual(text.split("ERRORS")[-1].count("',"), 1, text)               # (these two and nothing else)

    def test_far_patches(self):
        """LOD 10, 11 and 12 of the same scene (kernel mesh kind 3) have the arm and pass; against the log of the higher arm the share of texels off the solid is an error.
        The plain grid of a far patch, which draws the sculpt as a curtain, is only warned about: a sculpt the far mesh refuses must not stop a build."""
        run = {"out": self.d, "grid": 16, "forest": True, "seed": 1, "soft": True, "trees": True, "mix_all": False}
        for lod, px, pz in ((10, 5, 22), (11, 2, 11), (12, 1, 5)):
            path, st, note = tg.write_patch_ladder(run, lod, px, pz, self.H, None)
            self.assertEqual(note, "")
            self.assertGreater(st["quads"], 256)
            ok, text = run_checker(path, self.H)
            self.assertTrue(ok, text)
            self.assertIn("%% of the sculpt texels more than %g m off" % 2 ** (lod - 10), text)
            self.only(path, self.high, "% of the sculpt texels more than")
        path = tg.write_patch_ladder(run, 10, 5, 22, test_t6.baked(CliffHill(), (1, 5)), None)[0]
        text = run_checker(path, self.H)[1]                    # (its trees stand on the ground without the sculpt: that is an error)
        self.assertRegex(text, r"WARNING [\d.]+ % of the sculpt texels")
        self.assertNotIn("sculpt texels", text.partition("ERRORS")[2])

    # ---- a sculpt quad that is missing, too short or flipped

    def closed(self, m):
        """The sculpt quads of two triangles with a neighbour at each of their four whole edges, the nearest to the border between the patches first."""
        at = lambda k: [tuple(m.raw[m.vb[v, 0]]) for v in m.corners(k)]
        n = {}
        edges = {k: [frozenset(e) for e in zip(c, c[1:] + c[:1])] for k, c in ((k, at(k)) for k in range(len(m.cnt)) if m.cnt[k] == 2)}
        for es in edges.values():
            for e in es:
                n[e] = n.get(e, 0) + 1
        ks = [k for k, es in edges.items() if not m.is_ground(k) and all(n[e] == 2 for e in es)]
        return sorted(ks, key=lambda k: np.abs(m.at(m.corners(k))[:, 0] + 10752.0).min())

    def test_missing_sculpt_quad(self):
        """A hole in the sculpt, away from the border and right beside it (whatever the checker comes to take as rim there)."""
        m, _d = self.look(10)
        ks = self.closed(m)
        beside = ks[0]
        self.assertLess(np.abs(m.at(m.corners(beside))[:, 0] + 10752.0).min(), 2.0)

        for name, k in (("beside", beside), ("away", ks[-1])):
            def fn(m):
                t = slice(m.start[k], m.start[k] + 2)
                m.tri[t] = m.tri[t][:, :1]                     # (two triangles of one point each: the quad draws nothing)
            self.assertRegex(self.caught(self.fault("missing_" + name, 10, fn), self.H, "open control-mesh edges"), r"[2-4] open control-mesh edges")

    def test_short_sculpt_quad(self):
        """A sculpt quad shrunk towards its corner 00 until no side of it is over 2.4 m (1.2 m a texel): on a changed column, and beside one, where only sculpt_quads says it is the
        sculpt's (its spacing is then taken in 3-D, so a rule that takes too much would let it through)."""
        m, d = self.look(10)

        def longest(k):
            c = m.at(m.corners(k))
            return max(np.linalg.norm(c[1] - c[0]), np.linalg.norm(c[3] - c[0]), *np.ptp(c[:, [0, 2]], axis=0))
        for name, lo, hi in (("changed", -1.0, 0.0), ("beside", 0.0, tgc.SCULPT_REACH)):
            k = min((k for k in range(len(m.cnt)) if not m.is_ground(k) and lo < d[m.corners(k)[0]] <= hi), key=longest)
            f = 2.4 / longest(k) - 1

            def fn(m):
                c = m.corners(k)
                for v in c[1:]:
                    m.move(v, np.round((m.raw[m.vb[v, 0]] - m.raw[m.vb[c[0], 0]]) * f))
            self.assertRegex(self.caught(self.fault("short_" + name, 10, fn), self.H, self.SPACING + " 1."), r"texel spacing 1\.(19|2\d) m < 1\.33 m")

    def test_flipped_sculpt_quad(self):
        """A sculpt quad wound the other way: an error under --strict-winding (tools/bench/oracle.py), a WARNING with the count in a build's check."""
        m, _d = self.look(10)
        k = self.closed(m)[0]

        def fn(m):
            t = slice(m.start[k], m.start[k] + 2)
            m.tri[t] = m.tri[t][:, ::-1]
        dst, said = self.fault("flipped", 10, fn), "control mesh: 0 edges of more than two triangles, 4 edges whose two triangles are wound the same way"
        with mock.patch.dict(os.environ, {"JC3_CHECK_STRICT_WINDING": "1"}):
            self.assertTrue(run_checker(self.files[10], self.H)[0])
            self.only(dst, self.H, said)
        self.assertIn("WARNING " + said, run_checker(dst, self.H)[1])

    # ---- height-field quads beside a sculpt are ground, and so are odd ones away from it

    def test_ground_quad_off_the_ground(self):
        """The middle texel of a height-field quad 0.15 m up, beside the sculpt and far from it. The first is ground because it stands on a rectangle: without that condition it passes."""
        m, d = self.look(10)
        for name in ("near", "far"):
            k = self.ground_quad(m, d, name)
            dst = self.fault("ground_" + name, 10, lambda m: m.shift(m.texel(*m.corners(k)), 0.15))
            self.only(dst, self.H, self.TARGET)
            with mock.patch.object(tgc, "sculpt_quads", lax_quads(rect=False, reach=True)):
                self.assertEqual(run_checker(dst, self.H)[0], name == "near")

    def test_odd_ground_quad_is_no_sculpt(self):
        """Height-field quads that stand on no rectangle any more, with no change within SCULPT_REACH (just past it, and far): still ground. A corner slid 0.25 m sideways leaves texels
        off the ground; a quad on the cliff shrunk to a footprint of 2.4 m is too short however high it is. A checker that took every odd quad for the sculpt's passes both."""
        m, d = self.look(10)
        of = {}                                                # position -> the quads that have it
        for k in range(len(m.cnt)):
            for v in m.corners(k):
                of.setdefault(tuple(m.raw[m.vb[v, 0]]), set()).add(k)
        P, past = m.at(np.arange(len(m.vb))), tgc.SCULPT_REACH + 4.5
        inside = (np.minimum(P - m.org, m.org + 512.0 - P)[:, [0, 2]] > 8.0).all(1)

        def vertex(lo, hi, slope):                             # all its quads two triangles, none with a change in reach
            for v in np.flatnonzero((d > lo) & (d <= hi) & inside):
                ks = of[tuple(m.raw[m.vb[v, 0]])]
                if slope[0] <= self.slope(P[v]) <= slope[1] and all(m.cnt[k] == 2 and m.is_ground(k) and d[m.corners(k)].min() > tgc.SCULPT_REACH + 0.5 for k in ks):
                    return int(v)
            self.fail("no such vertex: the scene changed")
        lax = mock.patch.object(tgc, "sculpt_quads", lax_quads(rect=True, reach=False))
        for name, lo, hi in (("past", past, 40.0), ("far", 40.0, 400.0)):
            v = vertex(lo, hi, (0.3, 0.8))
            dst = self.fault("skew_" + name, 10, lambda m: m.move(v, (0, 0, 16)))
            self.caught(dst, self.H, self.TARGET)
            with lax:
                self.assertNotIn(self.TARGET, run_checker(dst, self.H)[1])
            k = next(k for k in np.flatnonzero(m.cnt == 2) if m.is_ground(k) and lo < d[m.corners(k)].min() <= hi and np.ptp(m.at(m.corners(k))[:, 1]) > 8.0
                     and np.ptp(m.at(m.corners(k))[:, 0]) == 4.0)

            def fn(m):
                c = m.corners(k)
                for n, v in enumerate(c[1:]):
                    to = (m.raw[m.vb[v, 0]] - m.raw[m.vb[c[0], 0]]) * [0.6, 1.0, 0.6] + [2 * n, 0, 0]          # (2 / 64 m askew: no rectangle)
                    m.move(v, np.round(to) - (m.raw[m.vb[v, 0]] - m.raw[m.vb[c[0], 0]]))
            dst = self.fault("small_" + name, 10, fn)
            self.caught(dst, self.H, self.SPACING + " 1.2")
            with lax:
                self.assertNotIn(self.SPACING + " 1.2", run_checker(dst, self.H)[1].split("ERRORS")[-1])


@unittest.skipIf(ROOT != WS, "the reference's checker has no sculpt_quads")
class SculptQuads(unittest.TestCase):
    """terrain_gen_check.sculpt_quads on single quads: the reach to the metre, the rectangle, the texels on it, fans; and sculpt_rim. Needs no templates."""
    ODD = [(0, 0, 0), (0.1, 9, 4), (4, 9, 4), (4, 0, 0)]                          # corners 00, 01, 11, 10: a wall whose foot is no rectangle

    class Change:
        """Changed columns: x from x0 on, in bricks of 4 m as the volume has them."""

        def __init__(self, x0):
            self.x0 = x0

        def covers(self, X, Z):
            return (np.asarray(X, float) >= self.x0).ravel()

    def marked(self, corners, x0, tris=2, seg=2):
        pos = np.array(corners, float)
        v3 = np.array([(0, 1, 2), (0, 2, 3), (0, 3, 1)][:tris])
        return bool(tgc.sculpt_quads(pos, v3, np.array([0]), np.array([tris]), np.array([seg]), 100.0, 200.0, self.Change(100.0 + x0))[0])

    def test_reach(self):
        self.assertEqual(tgc.SCULPT_REACH, 6.0)
        self.assertTrue(self.marked(self.ODD, 4 + 5.9))
        self.assertFalse(self.marked(self.ODD, 4 + 6.1))

    def test_a_rectangle_is_ground_however_steep(self):
        for c in ([(0, 0, 0), (0, 9, 4), (4, 9, 4), (4, 0, 0)], [(0, 0, 0), (4, 0, 0), (4, 9, 4), (0, 9, 4)]):       # (either order of the corners)
            self.assertFalse(self.marked(c, 0.0))
            self.assertFalse(self.marked(c, 0.0, seg=3))       # 1.333 m a texel: as close as a height field's may be
            self.assertTrue(self.marked(c, 0.0, seg=4))        # 1 m: laid by the height, the sculpt's
            self.assertFalse(self.marked(c, 4 + 6.1, seg=4))   # no change in reach: a fault

    def test_a_rectangle_off_the_lattice_is_the_sculpts(self):
        c = [(4, 6.1, 0), (0, 6, 0), (0, 0, 3.922), (4, 0, 3.922)]                 # fuzz seed 466: both corners of a side slid 8 cm along the border
        self.assertTrue(self.marked(c, 0.0))
        self.assertFalse(self.marked(c, 4 + 6.1))              # no change in reach: a fault

    def test_the_rim_beside_the_border(self):
        pos = np.array([(0, 5, 40), (1.9, 5, 40), (2.05, 5, 40), (300, 5, 510.1), (300, 5, 1.0), (-1.9, 5, 60)], float)
        rim = lambda x0: sorted(map(tuple, tgc.sculpt_rim(self.Change(100.0 + x0), pos, 100.0, 200.0, 512.0)))
        self.assertEqual(rim(0.0), [(1.9, 5, 40), (300, 5, 1.0), (300, 5, 510.1)])
        self.assertEqual(rim(200.0), [(300, 5, 1.0), (300, 5, 510.1)])
        self.assertEqual(rim(306.1), [])

    def test_the_straight_edge_beside_a_finer_sculpt_quad(self):
        """Two quads side by side along x = 4: the right one is the sculpt's with 5 texels. Only the left one's points on that edge count, by their distance from it."""
        pos = np.array([(0, 0, 0), (0, 0, 4), (4, 9, 4), (4, 0, 0), (8, 9, 4), (8, 0, 0)], float)     # left: 00 01 11 10 = 0 1 2 3; right = 3 2 4 5
        v3 = np.array([(0, 1, 2), (0, 2, 3), (3, 2, 4), (3, 4, 5)])
        far = lambda q, k=0, tile=(2, 4), sc=(False, True): float(tgc.shared_chords(np.array([q], float), np.array([k]), pos, pos, v3, np.array([0, 2]), np.array([2, 2]), np.array(tile),
                                                                                      np.array(sc))[0])
        self.assertAlmostEqual(far((4, 4.5, 2)), 0.0)
        self.assertAlmostEqual(far((4.15, 4.5, 2)), 0.15)
        self.assertAlmostEqual(far((0, 0, 2)), (16 + 4 * 81 / 97) ** 0.5)      # on another edge of it: 4.4 m from this one
        for lost in (dict(k=1), dict(tile=(2, 2)), dict(tile=(4, 4)), dict(sc=(False, False)), dict(sc=(True, True))):
            self.assertEqual(far((4, 4.5, 2), **lost), np.inf)

    def test_a_fan_is_ground(self):
        self.assertTrue(self.marked(self.ODD, 0.0))
        self.assertFalse(self.marked(self.ODD, 0.0, tris=3))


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
