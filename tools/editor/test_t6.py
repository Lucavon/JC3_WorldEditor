"""T6 tests: adaptive LOD 9 mesh (T6a), slope directions (T6b), cliff folds (T6c) (python -m unittest tools.editor.test_t6).

Mesher and writer on synthetic heightfields (tools/re/terrain_mesh_adaptive.py), the checker's new rules, the terrain step's
`terrain.mesh` / dial, uniform = byte-identical to the frozen island's patch (needs build/verify_gb4), and the island comparison
uniform vs adaptive (needs build/t6a/uniform and build/t6a/island_adaptive: python tools/editor/build.py build ...; skipped without).
T6b: `vertical` writes what it wrote before, `slope` puts every texel on the ground within 5 cm (uniform and adaptive), directions
shared across patch borders and T-junctions. T6c (tools/re/terrain_carve.py): guards, the fold's shape (lip, underside facing down,
column top), a cliff across a patch border written and checked (no hole, texels on the fold, every surface point in its collision
leaf, no self-intersection, rims shared), the step's cliff specs; the island copy build/t6/island_cliff when built.
`python tools/editor/test_t6.py report` prints the island numbers of the report (quads, tile mix, deviation, borders)."""
import atexit
import contextlib
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from collections import Counter

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import terrain_gen as tg  # noqa: E402
import terrain_gen_check as tgc  # noqa: E402
import terrain_mesh  # noqa: E402
import terrain_mesh_adaptive as tma  # noqa: E402
import terrain_carve as tc  # noqa: E402
import terrain_unpack  # noqa: E402

REF = os.path.join(WS, "build", "verify_rs1", "work")
HAVE_REF = os.path.exists(os.path.join(REF, "heightmap", "heightmap.npy"))
BUILDS = {m: os.path.join(WS, "build", "t6a", d, "out", "terrain", "jc3", "patches") for m, d in
          (("uniform", "uniform"), ("adaptive", "island_adaptive"))}
HAVE_BUILDS = all(os.path.isdir(p) for p in BUILDS.values())
HAVE_TEMPLATES = os.path.isdir(tg.TEMPLATE_DIR)
CELL = (1, 5)
PX, PZ = 10, 44                                # a LOD 9 patch of CELL


class Field:
    """A synthetic world heightfield: sea floor + a ridge + a cliff (callable like terrain_gen's H)."""
    seed = 1

    def __init__(self, flat=False):
        self.flat = flat

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        if self.flat:
            return np.full(np.broadcast(x, z).shape, tg.SEA - 40.0)
        u, v = x + 11008.0, z - 6400.0                          # patch 10_44 origin = (-11264, 6144)
        ridge = 180 * np.exp(-((u - 250) ** 2 + (v - 260) ** 2) / 9000.0)
        cliff = 25 / (1 + np.exp(-(u - 120) / 2.0))
        return tg.SEA - 30 + ridge + cliff + 3 * np.sin(u / 7.0) * np.cos(v / 9.0)


def baked(field, cell=(1, 5), step=1.0):
    """A synthetic field as the kernels read a height field: a heightmap of the cell at `step` m (float32 metres above the sea), no edge fade, no seabed clamp, the field's own
    attributes kept (`native.supports_h`)."""
    d = tempfile.mkdtemp(prefix="bake_")
    atexit.register(shutil.rmtree, d, True)
    x0, z0 = tg.worldlayout.cell_origin(*cell)
    n = int(round(tg.CELL12 / step)) + 1
    X, Z = np.meshgrid(x0 + np.arange(n) * step, z0 + np.arange(n) * step)
    path = os.path.join(d, "hm.npy")
    np.save(path, (np.asarray(field(X, Z), float) - tg.SEA).astype(np.float32)[::-1])
    H = tg.HeightmapIsland(path, *cell, fade=0.0, lower=True)
    for k, v in vars(field).items():
        if not hasattr(H, k):
            setattr(H, k, v)
    return H


def border_line(cm, side):
    """{(along raw, raw Y)} of the mesh vertices on one patch side."""
    out = set()
    for xr, yr, zr, _ in cm.verts:
        x, z = (xr / 64 - 128, zr / 64 - 128)
        if side == "e" and abs(x - 512) < 1e-6:
            out.add((zr, yr))
        elif side == "w" and abs(x) < 1e-6:
            out.add((zr, yr))
    return out


class WrittenTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
    def test_written_patch_passes_checker(self):
        """write_patch with --mesh adaptive on the synthetic field: the checker (incl. vanilla (tile, sphere) pairs, groups, holes)
        finds no error; stats carry the tile mix and the deviation <= tol (+ T-junction slack)."""
        d = tempfile.mkdtemp(prefix="t6_")
        old = dict(tg.MESH)
        try:
            tg.MESH.update(mode="adaptive", budget=2048, tol=4.0)
            H = baked(Field())
            dst, st = tg.write_patch(d, 9, PX, PZ, H, 24)
            self.assertTrue(set(st["tiles"]) <= {3, 5, 9, 17})
            self.assertLess(st["dev"], 6.0)
            self.assertEqual(st["clamped"], 0)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                ok = tgc.check_patch(dst, H)
            self.assertTrue(ok, out.getvalue())
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)
            shutil.rmtree(d, ignore_errors=True)

    def test_checker_rejects_bad_pairs(self):
        self.assertEqual(tgc.VANILLA_SPHERE, {3: (0, 1), 5: (0, 3), 9: (0, 5), 17: (1, 8)})
        for tile, (lo, hi) in tma.SPHERE_CODES.items():               # the writer's choices lie inside vanilla's range
            self.assertTrue(tgc.VANILLA_SPHERE[tile][0] <= lo <= hi <= tgc.VANILLA_SPHERE[tile][1])


class StepTests(unittest.TestCase):
    def B(self, t, preset=None):
        import detail
        layer = {"terrain": t, "id": "island"} if preset is None else {"terrain": t, "id": "island", "detail": preset}

        class B:
            pass
        b = B()
        b.t, b.shared, b.cell, b.origin, b.layer = t, {}, CELL, (-12288.0, 4096.0), layer
        b.of = lambda *k: []
        b.detail = detail.Detail({}, layer, [])
        return b

    def test_mesh_choice(self):
        from steps import terrain
        self.assertIsNone(terrain.mesh(self.B({})))                                  # standard: uniform, today's spec
        self.assertIsNone(terrain.mesh(self.B({}, "draft")))
        self.assertEqual(terrain.mesh(self.B({}, "high")), {"mode": "adaptive", "budget": 2048})
        self.assertEqual(terrain.mesh(self.B({"mesh": "adaptive", "mesh_budget": 600})), {"mode": "adaptive", "budget": 600})
        self.assertIsNone(terrain.mesh(self.B({"mesh": "uniform"}, "ultra")))       # the layer's own choice wins
        for bad in ({"mesh": "fancy"}, {"mesh": "adaptive", "mesh_budget": 100}, {"mesh": "adaptive", "mesh_budget": 9000},
                    {"mesh": "adaptive", "mesh_budget": 1.5}):
            with self.assertRaises(Exception, msg=bad):
                terrain.mesh(self.B(bad))

    def test_schema(self):
        props = {p["name"]: p for p in json.load(open(os.path.join(HERE, "schema", "layers", "island.json"), encoding="utf-8"))["props"]}
        self.assertEqual([o["value"] for o in props["terrain.mesh"]["options"]], ["uniform", "adaptive"])
        self.assertNotIn("default", props["terrain.mesh"])                           # absent = the detail preset decides
        self.assertEqual((props["terrain.mesh_budget"]["min"], props["terrain.mesh_budget"]["max"]), (256, 8192))
        self.assertEqual([o["value"] for o in props["terrain.directions"]["options"]], list(tma.DIRECTIONS))
        self.assertEqual(props["terrain.directions"]["default"], "vertical")
        k = {p["name"]: p for p in json.load(open(os.path.join(HERE, "schema", "kinds", "cliff.json"), encoding="utf-8"))["props"]}
        from steps import terrain
        for name, v in terrain.CLIFF_DEFAULTS.items():                               # the step's defaults = the schema's
            self.assertEqual(k[name]["default"], v, name)
        self.assertEqual((k["overhang"]["min"], k["overhang"]["max"]), tc.OVERHANG)

    def test_directions_and_cliffs(self):
        from steps import terrain
        from steps.context import StepError
        self.assertEqual(terrain.directions(self.B({})), "vertical")
        self.assertEqual(terrain.directions(self.B({"directions": "slope"})), "slope")
        with self.assertRaises(StepError):
            terrain.directions(self.B({"directions": "normal"}))

        class Frame:
            def point(self, q):
                return [q[0] + 100.0, q[1], q[2] - 50.0]
        b = self.B({})
        ent = {"kind": "cliff", "name": "c1", "layer": b.layer, "world": Frame(),
               "props": {"points": [[0, 0, 0], [0, 0, 100]], "overhang": 8, "band": [2, 22]}}
        b.of = lambda *k: [ent] if "cliff" in k else []
        with contextlib.redirect_stdout(io.StringIO()):
            spec, = terrain.cliffs(b)
        self.assertEqual(spec["points"], [[100.0, -50.0], [100.0, 50.0]])
        self.assertEqual((spec["overhang"], spec["band"], spec["roughness"], spec["side"]), (8, [2, 22], 0.3, "auto"))
        ent["props"]["band"] = [5, 6]
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(StepError):
            terrain.cliffs(b)
        self.assertIn("@issue", out.getvalue())


def check_quiet(path, H):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        ok = tgc.check_patch(path, H)
    return ok, out.getvalue()


class DirectionTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
    def test_slope_on_target(self):
        """Uniform grid and adaptive mesh with slope directions: every texel within 5 cm of the ground (writer and checker)."""
        d = tempfile.mkdtemp(prefix="t6b_")
        old = dict(tg.MESH)
        try:
            for mode in ("uniform", "adaptive"):
                tg.MESH.update(mode=mode, budget=2048, tol=4.0, directions="slope")
                H = baked(Field())
                dst, st = tg.write_patch(d, 9, PX, PZ, H, 24)
                self.assertLessEqual(st["miss"], tma.TEXEL_MISS, mode)
                self.assertGreater(st["miss"], 0)                                # sloped directions were used
                self.assertEqual(st["clamped"], 0)
                ok, text = check_quiet(dst, H)
                self.assertTrue(ok, text)
                self.assertIn("texels on target", text)
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)
            shutil.rmtree(d, ignore_errors=True)


class Slope:
    """Synthetic ground for the cliff: a 40 m step rising to the east along x = X0 (patch 10_44 / 10_45), gentle elsewhere."""
    seed = 1
    X0 = -11264 + 256.0

    def __call__(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        return tg.SEA + 20 + 40 / (1 + np.exp(-(x - self.X0) / 6.0)) + 2 * np.sin(z / 37.0) + 0.02 * (x - self.X0)


BORDER_Z = -16384 + 45 * 512.0                                  # between patches 10_44 and 10_45


def cliff_spec(**kw):
    spec = {"name": "c1", "points": [[Slope.X0 - 10, BORDER_Z - 120], [Slope.X0 - 10, BORDER_Z + 120]], "overhang": 12.0,
            "band": [0.0, 30.0], "roughness": 0.3, "side": "auto"}
    spec.update(kw)
    return spec


def micro_tris(path):
    """The written surface as micro-triangles on each triangle's texel lattice (decoded), world-local."""
    with tempfile.TemporaryDirectory() as t:
        with contextlib.redirect_stdout(io.StringIO()):
            terrain_unpack.main(path, t)
        idx, verts, disp, w, h = terrain_mesh.load(t, 9)
    D = np.frombuffer(disp, "<u2").reshape(h, w).astype(float)
    out = []
    for t in range(len(idx) // 3):
        a, b, c = (verts[i] for i in idx[t * 3:t * 3 + 3])
        n = max(1, max(abs(p[2][k] - q[2][k]) for p, q in ((a, b), (b, c), (c, a)) for k in (0, 1)))
        pt = {}
        for i in range(n + 1):
            for j in range(n + 1 - i):
                wa, wb = i / n, j / n
                wc = 1 - wa - wb
                lerp = lambda k, f: wa * a[k][f] + wb * b[k][f] + wc * c[k][f]
                dd = (D[int(lerp(2, 1) + 0.5), int(lerp(2, 0) + 0.5)] * 2 / 65535 - 1) * 64
                pt[i, j] = [lerp(0, f) + lerp(1, f) * dd for f in range(3)]
        for i in range(n):
            for j in range(n - i):
                out.append([pt[i, j], pt[i + 1, j], pt[i, j + 1]])
                if i + j < n - 1:
                    out.append([pt[i + 1, j], pt[i + 1, j + 1], pt[i, j + 1]])
    return np.array(out)


class CliffTests(unittest.TestCase):
    """T6c: the cliff stamp (terrain_carve.py)."""

    @classmethod
    def setUpClass(cls):
        cls.H = baked(Slope())
        cls.F = tc.CliffField(cls.H, [cliff_spec()])
        cls.c = cls.F.fold.cliffs[0]

    def test_guards(self):
        H = Slope()
        bad = [dict(overhang=0.5), dict(overhang=50), dict(band=[10, 12]), dict(band=[0, 200]), dict(roughness=2), dict(side="up"),
               dict(points=[[Slope.X0, 0]]), dict(points=[[Slope.X0, BORDER_Z], [Slope.X0, BORDER_Z + 30]]),
               dict(points=[[Slope.X0 - 10, BORDER_Z - 120], [Slope.X0 - 10, BORDER_Z], [Slope.X0 + 90, BORDER_Z + 20]])]
        for b in bad:
            with self.assertRaises(tc.CliffError, msg=b):
                tc.FoldField(H, [cliff_spec(**b)])
        with self.assertRaises(tc.CliffError):                       # two strips overlapping
            tc.FoldField(H, [cliff_spec(), cliff_spec(name="c2", points=[[Slope.X0 + 20, BORDER_Z - 120], [Slope.X0 + 20, BORDER_Z + 120]])])

    def test_shape(self):
        """Middle cross section: the lip reaches ~overhang out over the low (west) side, the underside faces down, the top lies
        band + thickness above the foot, delta is 0 at the strip border and past the line's ends, the column top >= the ground."""
        c, F = self.c, self.F.fold
        self.assertLess(c.n[len(c.C) // 2][0], -0.99)                # lip leans west (towards the lower ground)
        k = len(c.C) // 2
        q = np.linspace(-c.W, c.W, 401)
        P = c.C[k] + c.n[k] * q[:, None]
        M = F.M(P[:, 0], P[:, 1])
        out = (M[:, [0, 2]] - c.C[k]) @ c.n[k]
        y0 = float(self.H(*c.C[k]))
        above = M[:, 1] > y0 + 2
        self.assertAlmostEqual(out[above].max(), c.O, delta=1.5)                 # the lip
        N = F.normal(P[:, 0], P[:, 1])
        self.assertLess(N[:, 1].min(), -0.7)
        self.assertAlmostEqual(float(np.max(M[np.abs(out) < c.O, 1])), y0 + c.hi + c.T, delta=2.0)
        for p in (c.C[k] + c.n[k] * c.W, c.C[k] - c.n[k] * c.W, c.C[0] - (c.C[1] - c.C[0]) * 5, c.C[k] + c.n[k] * (c.W + 3)):
            self.assertLess(np.linalg.norm(F.delta(*p)), 1e-6)
        X, Z = np.meshgrid(np.linspace(*c.box[0::2], 60), np.linspace(*c.box[1::2], 60))
        self.assertTrue((self.F(X, Z) >= self.H(X, Z) - 0.5).all())                # (the end fades dip <= ~0.3 m)
        lip = c.C[k] + c.n[k] * (c.O - 2)
        self.assertGreater(float(self.F(*lip)) - float(self.H(*lip)), c.hi - 2)  # column top over the lip = the lip's top

    def test_sheet(self):
        tris, ids = self.F.fold.sheet(0)
        adj = lambda a, b: np.all(np.abs(ids[a] - ids[b]) <= 1, axis=-1)
        self.assertEqual(tc.self_intersections(tris, adj), [])
        r = self.F.fold.rasters[0]
        r["D"] = r["D"] * [1, -1.5, 1]                               # a broken fold (lip pushed through the ground) is found
        try:
            tris, ids = self.F.fold.sheet(0)
            self.assertTrue(tc.self_intersections(tris, adj))
        finally:
            r["D"] = r["D"] * [1, -1 / 1.5, 1]

    @unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
    def test_written_variants(self):
        """A curved line (160 m radius) with full roughness, a small and a large overhang, with slope directions: written and
        checked (texels on the fold within 5 cm: the foot fillet, curvature-weighted map and gentle noise keep the 4 m quads'
        directions near the surface normal)."""
        R, cx = 160.0, Slope.X0 - 10 - 160.0
        arc = [[round(cx + R * np.cos(a), 2), round(BORDER_Z + R * np.sin(a), 2)] for a in np.radians(np.linspace(-40, 40, 9))]
        d = tempfile.mkdtemp(prefix="t6c_")
        old = dict(tg.MESH)
        try:
            tg.MESH.update(mode="adaptive", budget=2048, tol=4.0, directions="slope")
            for spec in (cliff_spec(points=arc, roughness=1.0, overhang=15, band=[3, 25]), cliff_spec(overhang=4, band=[0, 8]),
                         cliff_spec(overhang=25, band=[5, 40], roughness=1.0)):
                F = tc.CliffField(self.H, [spec])
                dst, st = tg.write_patch(d, 9, 10, 45, F, 24)
                self.assertLessEqual(st["miss"], tma.TEXEL_MISS, spec)
                ok, text = check_quiet(dst, F)
                self.assertTrue(ok, text)
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)
            shutil.rmtree(d, ignore_errors=True)

    @unittest.skipUnless(HAVE_TEMPLATES, "needs build/clone_c (template patches)")
    def test_written_patches(self):
        """The cliff crosses the 10_44 / 10_45 border: both patches write and pass the checker (no hole, texels on the fold within
        5 cm, every surface point in its collision leaf), have downward-facing triangles, no self-intersecting micro-surface in the
        fold, and share their rim (same vertices, edge texels within 3 cm)."""
        d = tempfile.mkdtemp(prefix="t6c_")
        old = dict(tg.MESH)
        try:
            tg.MESH.update(mode="adaptive", budget=2048, tol=4.0, directions="vertical")
            paths = []
            for pz in (44, 45):
                dst, st = tg.write_patch(d, 9, 10, pz, self.F, 24)
                self.assertLessEqual(st["miss"], tma.TEXEL_MISS)
                self.assertEqual(st["clamped"], 0)
                ok, text = check_quiet(dst, self.F)
                self.assertTrue(ok, text)
                self.assertIn("holes 0", text)
                self.assertIn("on folds", text)
                paths.append(dst)
            ox, oz = -16384 + 10 * 512.0, -16384 + 44 * 512.0
            T = [micro_tris(p) + [ox, 0, oz + 512 * k] for k, p in enumerate(paths)]
            for tris in T:
                n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
                self.assertGreater(int((n[:, 1] < -0.5 * np.linalg.norm(n, axis=1)).sum()), 50)      # the underside
                c = tris.mean(1)
                fold = tris[self.F.fold.covers(c[:, 0], c[:, 2], margin=0)]
                self.assertEqual(tc.self_intersections(fold), [])
            a, b = [decode(p) for p in paths]
            ka = {tuple(np.round(np.array(v[0]) + [0, 0, 0], 2)) for v in a["verts"]}
            kb = {tuple(np.round(np.array(v[0]) + [0, 0, 512], 2)) for v in b["verts"]}
            gx = np.arange(ox, ox + 513, 4.0)                           # rim vertices (4 m quads in the fold) the fold moved
            gx = gx[self.F.fold.influence(gx, np.full_like(gx, BORDER_Z), 1e-6)]
            self.assertGreater(len(gx), 10)
            rim = self.F.fold.M(gx, np.full_like(gx, BORDER_Z)) - [ox, 0, oz]
            for r in rim:
                self.assertTrue(min(np.linalg.norm(np.array(list(ka)) - r, axis=1)) < 0.05)
                self.assertTrue(min(np.linalg.norm(np.array(list(kb)) - r, axis=1)) < 0.05)
            # edge texels along the shared (folded) rim: every one of patch A has a twin in patch B
            near = lambda tris: tris.reshape(-1, 3)[np.min(np.linalg.norm(tris.reshape(-1, 3)[:, None, [0, 2]]
                                                                          - (rim[None, :, [0, 2]] + [ox, oz]), axis=2), axis=1) < 0.02]
            pa, pb = near(T[0]), near(T[1])
            self.assertGreater(len(pa), 20)
            gap = max(float(np.min(np.linalg.norm(pb - x, axis=1))) for x in pa[::7])
            self.assertLess(gap, 0.03)
        finally:
            tg.MESH.clear()
            tg.MESH.update(old)
            shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(HAVE_REF and HAVE_TEMPLATES, "needs build/verify_rs1 (frozen island) and build/clone_c")
class UniformTests(unittest.TestCase):
    def test_uniform_byte_identical(self):
        """The refactored build_patch (texel_classes / write_textures shared with the adaptive writer) writes the frozen island's
        LOD 9 patch byte for byte."""
        d = tempfile.mkdtemp(prefix="t6u_")
        try:
            H = tg.heightfield(*CELL, heightmap=os.path.join(REF, "heightmap", "heightmap.npy"))
            import terrain_sites
            H.sites = terrain_sites.Sites(os.path.join(REF, "heightmap", "sites.json"))
            self.assertEqual(tg.MESH["mode"], "uniform")
            dst, _ = tg.write_patch(d, 9, 12, 44, H, 24)
            ref = os.path.join(REF, "terrain", "stage", "terrain", "jc3", "patches", "patch_09_12_44.streampatch")
            self.assertEqual(open(dst, "rb").read(), open(ref, "rb").read())
        finally:
            shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- island comparison (decoded patches)

def decode(path):
    """Decoded LOD 9 patch: control vertices, triangles, displacement atlas, quad rects."""
    with tempfile.TemporaryDirectory() as t:
        with contextlib.redirect_stdout(io.StringIO()):
            terrain_unpack.main(path, t)
        idx, verts, disp, w, h = terrain_mesh.load(t, 9)
        q = open(os.path.join(t, "mesh0_QuadInfos.bin"), "rb").read()
    rects = [struct.unpack_from("<IIHHHHIf", q, k * 24)[2:6] for k in range(len(q) // 24)]
    return {"idx": idx, "verts": verts, "disp": np.frombuffer(disp, "<u2").reshape(h, w), "rects": rects}


def max_dev(p):
    """Largest |displacement| over the quads' tile texels (m) = how far the control mesh is off the surface."""
    d = np.abs(p["disp"].astype(float) * 2 / 65535 - 1) * 64
    return max(float(d[t0:t1 + 1, s0:s1 + 1].max()) for s0, t0, s1, t1 in p["rects"])


def rim_points(p, side):
    """World-local surface points of the patch's edge texels on one side (control edges lying on the rim, texel by texel)."""
    idx, verts, disp = p["idx"], p["verts"], p["disp"]
    ax, val = {"w": (0, 0.0), "e": (0, 512.0), "s": (2, 0.0), "n": (2, 512.0)}[side]
    pts = []
    for t in range(len(idx) // 3):
        tri = [verts[i] for i in idx[t * 3:t * 3 + 3]]
        for A, B in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            if abs(A[0][ax] - val) > 1e-3 or abs(B[0][ax] - val) > 1e-3:
                continue
            steps = max(abs(A[2][0] - B[2][0]), abs(A[2][1] - B[2][1]))
            for k in range(steps + 1):
                f = k / steps
                s, tt = round(A[2][0] + (B[2][0] - A[2][0]) * f), round(A[2][1] + (B[2][1] - A[2][1]) * f)
                dd = (float(disp[tt, s]) * 2 / 65535 - 1) * 64
                pts.append([A[0][c] + (B[0][c] - A[0][c]) * f + (A[1][c] + (B[1][c] - A[1][c]) * f) * dd for c in range(3)])
    return np.array(pts)


def control_rim(p, side):
    ax, val = {"w": (0, 0.0), "e": (0, 512.0), "s": (2, 0.0), "n": (2, 512.0)}[side]
    return np.array(sorted({v[0] for v in p["verts"] if abs(v[0][ax] - val) < 1e-3}))


def border_gaps(a, b, side):
    """(control gap, surface gap) max in m between patch a's `side` and its neighbour b (east: b's west; north: b's south)."""
    other = {"e": "w", "n": "s"}[side]
    o = 2 if side == "e" else 0
    out = []
    for f in (control_rim, rim_points):
        A, B = f(a, side), f(b, other)
        A, B = A[np.argsort(A[:, o])], B[np.argsort(B[:, o])]
        pos = np.union1d(A[:, o], B[:, o])
        out.append(float(np.abs(np.interp(pos, A[:, o], A[:, 1]) - np.interp(pos, B[:, o], B[:, 1])).max()))
    return out


def island(mode):
    files = sorted(f for f in os.listdir(BUILDS[mode]) if f.startswith("patch_09_"))
    return {tuple(int(v) for v in f[9:-12].split("_")): decode(os.path.join(BUILDS[mode], f)) for f in files}


def summary(mode):
    P = island(mode)
    quads = {k: len(p["rects"]) for k, p in P.items()}
    tiles = Counter(r[2] - r[0] + 1 for p in P.values() for r in p["rects"])
    devs = {k: max_dev(p) for k, p in P.items()}
    gaps = []
    for (x, z), p in P.items():
        for side, nb in (("e", (x + 1, z)), ("n", (x, z + 1))):
            if nb in P:
                gaps.append(border_gaps(p, P[nb], side))
    return {"quads": quads, "tiles": tiles, "dev": devs, "gaps": np.array(gaps)}


@unittest.skipUnless(HAVE_BUILDS, "needs build/t6a/uniform and build/t6a/island_adaptive")
class IslandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.u, cls.a = summary("uniform"), summary("adaptive")

    def test_fewer_quads(self):
        self.assertLess(sum(self.a["quads"].values()), sum(self.u["quads"].values()))

    def test_deviation_not_worse(self):
        self.assertLessEqual(max(self.a["dev"].values()), max(self.u["dev"].values()))

    def test_borders(self):
        """Neighbouring LOD 9 patches: control rims and edge-texel surfaces within 3 cm (terrain.md "Finer quads" v2 tool)."""
        self.assertLessEqual(self.a["gaps"].max(), 0.03)

    def test_vanilla_tiles(self):
        self.assertTrue(set(self.a["tiles"]) <= {3, 5, 9, 17})


def report():
    for m in ("uniform", "adaptive"):
        s = summary(m)
        n = sum(s["quads"].values())
        print(f"{m}: {n} LOD 9 quads in {len(s['quads'])} patches (per patch {min(s['quads'].values())}..{max(s['quads'].values())}); "
              f"tiles " + ", ".join(f"{k}: {v} ({v / n * 100:.1f} %)" for k, v in sorted(s["tiles"].items())))
        dv = np.array(list(s["dev"].values()))
        print(f"  control-mesh deviation per patch: median {np.median(dv):.2f}, max {dv.max():.2f} m")
        print(f"  borders ({len(s['gaps'])} pairs): control max {s['gaps'][:, 0].max():.3f} m, surface max {s['gaps'][:, 1].max():.3f} m")
        if m == "adaptive":
            worse = [f"9_{k[0]}_{k[1]} {s['dev'][k]:.2f} > {u['dev'][k]:.2f}" for k in s["dev"] if s["dev"][k] > u["dev"][k]]
            print(f"  patches whose deviation exceeds uniform's: {len(worse)} {worse[:6]}")
        u = s


if __name__ == "__main__":
    if sys.argv[1:] == ["report"]:
        report()
    else:
        unittest.main()
