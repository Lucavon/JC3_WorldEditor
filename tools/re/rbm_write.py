"""Writes NEW render models (.lod + LOD .rbm) from a triangle mesh: the O7 model writer (docs/asset-pipeline.md "Writing a new
model from a mesh"). The format layer (GeneralMK3 block, vertex packing, byte-identical rebuild of vanilla) is `rbm.py`; this
module is the glue that turns (V, F) into a placeable model:

    m = rbm_write.build_model("models/jc3mod/s3d/arch_01", V, F, material="rock")      # Model
    m.files   {path: bytes}: <path>.lod + <path>_lod1.rbm ... (+ the template's textures are vanilla files, listed in m.textures)
    m.box     (lo, hi) of the full-resolution mesh (model space, metres)
    m.pieces  convex collision pieces (list of (k, 3) points) when collision=True (convex_decomp.decompose of the mesh)
    m.install(gen, gen_box)   the files into a builder's generated-files dict (statics_place / objects_place `gen`)

Geometry in = model space metres, +Y up (the engine's), triangles counter-clockwise seen from outside. The block layout is
the vanilla terrain boulder's GeneralMK3 (`terrain_boulder_a`: diffuse / gloss / normal map of a grey weathered rock, flags 1),
so the model is lit, shadowed and receives shadows like any vanilla rock; the material is data (`MATERIALS`), another vanilla
GeneralMK3 mesh can be added as a template.

Per LOD: vertices welded by box projection (one UV set per dominant face axis), smooth area-weighted normals, tangents from the
UV gradient with the engine's handedness rule (rbm.py), <= 65,535 vertices per block (a bigger mesh becomes several blocks of
the same file). LODs by `decimate` (STAND-IN: uniform vertex clustering; S3D-K's sculpt3d kernel owns decimation, call it
through the `decimator` argument when it ships).

Usage (from workspace/):
  python tools/re/rbm_write.py selftest         # writes + re-reads a generated model, checks the structure (no game)
"""
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rbm  # noqa: E402

# material name -> (template .lod, LOD index of the template block, tile edge in metres of the texture at uv 1.0)
# terrain_boulder_a: its UVs run 0.0318 uv/m (one tile = 31.4 m: a huge boulder); the arch scale wants a denser tile.
MATERIALS = {
    "rock": {"template": "models/jc_environments/terrain/terrain_boulder_a.lod", "lod": 0, "tile": 12.0},
}
MAX_VERTS = 60000          # per block (u16 indices); a larger mesh is split by triangles along its longest axis
LOD_DISTANCES = (10.0, 25.0, 50.0, 100.0, 500.0)    # x file factor: LOD switches and the clip distance (O6_distant_lod.md 2.1)


# ---------------------------------------------------------------- mesh preparation
def clean(V, F, ret_used=False):
    """float64 vertices, int64 triangles without degenerate / unused ones (vertices renumbered)."""
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64).reshape(-1, 3)
    a, b, c = (V[F[:, i]] for i in range(3))
    keep = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2]) & (np.linalg.norm(np.cross(b - a, c - a), axis=1) > 1e-12)
    F = F[keep]
    used, inv = np.unique(F, return_inverse=True)
    return (V[used], inv.reshape(-1, 3)) if not ret_used else (V[used], inv.reshape(-1, 3), used)


def vertex_normals(V, F):
    """Smooth normals, each face weighted by its corner angle (so a fan of slivers does not dominate)."""
    a, b, c = (V[F[:, i]] for i in range(3))
    fn = np.cross(b - a, c - a)
    fn /= np.maximum(np.linalg.norm(fn, axis=1), 1e-30)[:, None]
    N = np.zeros_like(V)
    for i in range(3):
        e1 = V[F[:, (i + 1) % 3]] - V[F[:, i]]
        e2 = V[F[:, (i + 2) % 3]] - V[F[:, i]]
        cosang = (e1 * e2).sum(1) / np.maximum(np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1), 1e-30)
        w = np.arccos(np.clip(cosang, -1, 1))
        np.add.at(N, F[:, i], fn * w[:, None])
    n = np.linalg.norm(N, axis=1)
    N[n < 1e-12] = (0, 1, 0)
    return N / np.maximum(n, 1e-12)[:, None]


def box_uv(V, F, N=None, tile=12.0):
    """Box projection. Each triangle picks the axis its face normal is most aligned with; UV = the two other coordinates / tile.
    Returns (V2, F2, N2, uv): vertices duplicated where triangles of different axes share them (normals stay smooth)."""
    a, b, c = (V[F[:, i]] for i in range(3))
    fn = np.cross(b - a, c - a)
    ax = np.abs(fn).argmax(1)
    key = F * 3 + ax[:, None]
    uk, inv = np.unique(key.reshape(-1), return_inverse=True)
    src, axv = uk // 3, uk % 3
    V2 = V[src]
    uvs = np.stack([np.where(axv == 0, V2[:, 2], V2[:, 0]), np.where(axv == 1, V2[:, 2], V2[:, 1])], 1) / tile
    return V2, inv.reshape(-1, 3), (None if N is None else N[src]), uvs


def tangents(V, F, N, uv):
    """(tangent (n, 3) unit, negative (n,) bool): dP/du Gram-Schmidt against N; negative = the engine's handedness flag
    (dot(N x T, dP/dv) > 0, checked on vanilla in rbm.py)."""
    e1, e2 = V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]
    d1, d2 = uv[F[:, 1]] - uv[F[:, 0]], uv[F[:, 2]] - uv[F[:, 0]]
    det = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0]
    ok = np.abs(det) > 1e-12
    r = 1.0 / np.where(ok, det, 1.0)
    dpu = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) * r[:, None]
    dpv = (e2 * d1[:, 0:1] - e1 * d2[:, 0:1]) * r[:, None]
    Tu = np.zeros_like(V)
    Tv = np.zeros_like(V)
    for i in range(3):
        np.add.at(Tu, F[ok, i], dpu[ok])
        np.add.at(Tv, F[ok, i], dpv[ok])
    T = Tu - N * (Tu * N).sum(1)[:, None]
    n = np.linalg.norm(T, axis=1)
    bad = n < 1e-12
    if bad.any():                                   # no UV gradient: any tangent perpendicular to N
        helper = np.where(np.abs(N[:, 1:2]) < 0.9, np.array([[0.0, 1.0, 0.0]]), np.array([[1.0, 0.0, 0.0]]))
        T[bad] = np.cross(helper[bad], N[bad])
        n = np.linalg.norm(T, axis=1)
    T /= n[:, None]
    neg = (np.cross(N, T) * Tv).sum(1) > 0
    return T, neg


def split_blocks(V, F, max_verts=MAX_VERTS):
    """[(V_i, F_i)]: the mesh in pieces of at most `max_verts` vertices (triangles sorted along the longest axis; vertices shared
    across a cut are duplicated, which box-projected meshes already tolerate)."""
    if len(V) <= max_verts:
        return [(V, F)]
    c = V[F].mean(1)
    order = np.argsort(c[:, np.ptp(c, axis=0).argmax()], kind="stable")
    out, start = [], 0
    step = max_verts // 3
    while start < len(F):
        part = F[order[start:start + step]]
        used, inv = np.unique(part, return_inverse=True)
        out.append((used, inv.reshape(-1, 3)))
        start += step
    # merge neighbouring chunks while they stay under the limit
    merged, cur = [], None
    for used, f in out:
        if cur is None:
            cur = (used, f)
            continue
        u2 = np.union1d(cur[0], used)
        if len(u2) <= max_verts:
            fm = np.concatenate([cur[0][cur[1]], used[f]])
            cur = (u2, np.searchsorted(u2, fm))
        else:
            merged.append(cur)
            cur = (used, f)
    merged.append(cur)
    return [(V[u], f) for u, f in merged]


def decimate(V, F, target_tris):
    """STAND-IN decimation (until S3D-K's kernel is wired in): uniform vertex clustering. The cell size is searched so the
    result has about `target_tris` triangles; cluster position = the mean of its vertices. -> (V2, F2)."""
    if len(F) <= target_tris:
        return V, F
    lo, hi = V.min(0), V.max(0)
    ext = float(np.ptp(V, axis=0).max())
    a, b = ext / 2000.0, ext / 2.0
    best = None
    for _ in range(18):
        h = (a * b) ** 0.5
        cell = np.floor((V - lo) / h).astype(np.int64)
        key = (cell[:, 0] * 100003 + cell[:, 1]) * 100019 + cell[:, 2]
        uk, inv = np.unique(key, return_inverse=True)
        P = np.zeros((len(uk), 3))
        np.add.at(P, inv, V)
        P /= np.bincount(inv)[:, None]
        G = inv[F]
        keep = (G[:, 0] != G[:, 1]) & (G[:, 1] != G[:, 2]) & (G[:, 0] != G[:, 2])
        n = int(keep.sum())
        best = (P, G[keep])
        if n > target_tris:
            a = h
        else:
            b = h
    return clean(*best)


# ---------------------------------------------------------------- model
class Model:
    def __init__(self, path):
        self.path = path
        self.files = {}          # path -> bytes
        self.textures = []
        self.box = None
        self.pieces = None
        self.stats = []

    @property
    def lod_path(self):
        return self.path + ".lod"

    def install(self, gen, gen_box=None):
        """Add the files to a builder's generated-files dict (statics_place / objects_place `gen`). Order matters in bundles
        (meshes, then the .lod): objects_place.lod_closure sorts by extension, so any order here is fine."""
        gen.update(self.files)
        if gen_box is not None:
            gen_box[self.lod_path] = self.box


def _template(store, material):
    """-> (template block fields with the material's texture overrides applied, the material spec, {path: bytes} of its own
    texture files). A material is a MATERIALS name or a dict {"template", "lod", "tile", "textures": {slot index or role suffix
    ("dif", "glo", "nrm"...): "path.ddsc"}, "texture_files": {"path.ddsc": bytes}}."""
    m = MATERIALS[material] if isinstance(material, str) else material
    lines = [ln.strip() for ln in store.read(m["template"])[2].decode("latin-1").splitlines() if ln.strip().endswith(".rbm")]
    d = store.read(lines[m.get("lod", 0)])[2]
    h, bl, end = rbm.blocks(d)
    assert end == len(d) and len(bl) == 1 and bl[0][1]["pos_stride"] == 8 and bl[0][1]["remap"] is None, m["template"]
    tpl = dict(bl[0][1])
    tex = list(tpl["textures"])
    for slot, new_path in (m.get("textures") or {}).items():
        if isinstance(slot, int) or str(slot).isdigit():
            tex[int(slot)] = new_path.encode("latin-1")
        else:
            hit = [i for i, t in enumerate(tex) if t and t.decode("latin-1").lower().endswith("_%s.ddsc" % slot)]
            assert hit, "no texture slot for role %r in %s" % (slot, [t.decode("latin-1") for t in tex if t])
            tex[hit[0]] = new_path.encode("latin-1")
    tpl["textures"] = tex
    if m.get("floats"):                                    # {index: value} into the block's 70-float material constants (SMaterialConstantBuffer: 4 = Emissive_1, 2 = Roughness_1, ...)
        mat = list(struct.unpack("<70f", tpl["material"]))
        for i, v in m["floats"].items():
            mat[int(i)] = float(v)
        tpl["material"] = struct.pack("<70f", *mat)
    if m.get("flags"):                                     # extra SGeneralAttributes flag bits (8 = DYNAMIC_EMISSIVE, 64 = property masking, ...)
        tpl["flags"] = int(tpl["flags"]) | int(m["flags"])
    return tpl, m, dict(m.get("texture_files") or {})


def dds_to_ddsc(dds, like, srgb=False):
    """A .dds file's bytes (BC1 / BC3 / BC4 / BC5 / BGRA8, all mips) -> a .ddsc with every mip inline (avtx.make). `like` = bytes of a
    vanilla .ddsc of the same role (its type byte is copied: the template's _dif for a diffuse, its _nrm for a normal map);
    srgb = True for colour (diffuse) maps."""
    import struct
    import avtx
    assert dds[:4] == b"DDS ", "not a .dds"
    h, w = struct.unpack_from("<I", dds, 12)[0], struct.unpack_from("<I", dds, 16)[0]
    nmip = max(1, struct.unpack_from("<I", dds, 28)[0])
    four = dds[84:88]
    off = 128
    if four == b"DX10":
        dxgi = struct.unpack_from("<I", dds, 128)[0]
        off = 148
        fmt = {71: 71, 72: 71, 74: 77, 75: 77, 77: 77, 78: 77, 80: 80, 81: 80, 83: 83, 84: 83, 87: 87, 91: 87}[dxgi]
    else:
        fmt = {b"DXT1": 71, b"DXT5": 77, b"DXT3": 74, b"ATI2": 83, b"BC5U": 83, b"ATI1": 80, b"BC4U": 80}.get(four)
        if fmt is None:
            assert struct.unpack_from("<I", dds, 88)[0] == 32, "unsupported .dds pixel format %r" % four
            fmt = 87
    bpb = {71: 8, 80: 8, 77: 16, 74: 16, 83: 16}.get(fmt)
    mips, pos = [], off
    for k in range(nmip):
        mw, mh = max(1, w >> k), max(1, h >> k)
        size = max(1, (mw + 3) // 4) * max(1, (mh + 3) // 4) * bpb if bpb else mw * mh * 4
        mips.append(dds[pos:pos + size])
        pos += size
    assert all(mips) and pos <= len(dds), ".dds shorter than its mip chain"
    return avtx.make(w, h, fmt, mips, like, 0x8 if srgb else 0)


def lod_lines(meshes, factor):
    """The .lod text: 5 slots (switches at factor x 10/25/50/100 m, clip at x500, O6_distant_lod.md 2.1), n meshes spread over them."""
    n = len(meshes)
    slots = {1: [0, 0, 0, 0, 0], 2: [0, 0, 0, 1, 1], 3: [0, 0, 1, 1, 2], 4: [0, 1, 1, 2, 3]}.get(n, [0, 1, 2, 3, 4][:n] + [n - 1] * (5 - n))
    return "\r\n".join([meshes[s] for s in slots] + ["%s" % repr(float(factor))]) + "\r\n"


def build_model(path, V, F, material="rock", store=None, lods=(1.0, 0.4, 0.15), tile=None, normals=None, lod_factor=None,
                collision=False, decomp=None, decimator=None, face_mat=None, materials=None):
    """A new model `path` (without extension, e.g. "models/jc3mod/s3d/arch_01") from the mesh (V (n, 3) metres model space,
    F (m, 3) ccw from outside). `lods` = triangle-count fractions of the full mesh per LOD mesh (1.0 = as given; at least 1 and
    at most 5 entries, falling). `tile` = metres per texture repeat (default: the material's). `normals`: optional (n, 3) vertex
    normals of V (e.g. the SDF gradient); default smooth from the triangles. `lod_factor` = the .lod's LOD factor F (default: a
    function of the model's size: the first LOD switch at about 1.2 radii). `collision`: also compute the convex pieces
    (convex_decomp.decompose; `decomp` = its options). `decimator(V, F, target_tris)` replaces the stand-in `decimate`.
    Several materials: `materials` = list of materials (MATERIALS names or dicts, see _template; user textures: "textures" +
    "texture_files" with .ddsc bytes, e.g. from dds_to_ddsc) and `face_mat` = (m,) int per triangle into that list. Every LOD
    mesh then holds one block per material (vanilla's way); the groups are decimated one by one (the seam between two groups
    is not kept watertight in the lower LODs). `material` / `tile` apply when `materials` is None."""
    if store is None:
        from asset_closure import Store
        store = Store(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "assets.db"))
    if materials is None:
        mt = MATERIALS[material] if isinstance(material, str) else material
        materials = [dict(mt, tile=tile) if tile else mt]
    F = np.asarray(F, np.int64).reshape(-1, 3)
    fm = np.zeros(len(F), np.int64) if face_mat is None else np.asarray(face_mat, np.int64)
    assert len(fm) == len(F) and fm.min(initial=0) >= 0 and fm.max(initial=0) < len(materials), "face_mat out of range of materials"
    # drop degenerate triangles here (not in clean) so face_mat stays aligned
    Vf = np.asarray(V, np.float64)
    a_, b_, c_ = (Vf[F[:, i]] for i in range(3))
    keepf = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2]) & (np.linalg.norm(np.cross(b_ - a_, c_ - a_), axis=1) > 1e-12)
    F, fm = F[keepf], fm[keepf]
    V0, F0, used = clean(V, F, True)
    if normals is not None:
        N0 = np.asarray(normals, np.float64)[used]
    else:
        N0 = vertex_normals(V0, F0) if len(materials) > 1 else None      # seams between materials share smooth normals
    tpls = [_template(store, mt) for mt in materials]
    m = Model(path)
    m.box = (V0.min(0), V0.max(0))
    radius = float(np.linalg.norm(np.ptp(V0, axis=0)) / 2)
    decimator = decimator or decimate
    lod_names = []
    for k, frac in enumerate(lods[:5]):
        blocks, lo, hi, nt, nv = [], None, None, 0, 0
        for gi, (tpl, mat, _tf) in enumerate(tpls):
            sel = fm == gi
            if not sel.any():
                continue
            Vg, Fg, ug = clean(V0, F0[sel], True)
            Ng = None if N0 is None else N0[ug]
            if frac < 1.0 and len(Fg) > 8:
                Vg, Fg = decimator(Vg, Fg, max(8, int(len(Fg) * frac)))
                Vg, Fg = clean(Vg, Fg)
                Ng = None
            if Ng is None:
                Ng = vertex_normals(Vg, Fg)
            V2, F2, N2, uv = box_uv(Vg, Fg, Ng, float(mat.get("tile", 12.0)))
            T, neg = tangents(V2, F2, N2, uv)
            lo = V2.min(0) if lo is None else np.minimum(lo, V2.min(0))
            hi = V2.max(0) if hi is None else np.maximum(hi, V2.max(0))
            for Vb, Fb in split_blocks(np.hstack([V2, N2, T, neg[:, None], uv]), F2):
                uvb = Vb[:, 10:12]
                blocks.append((rbm.GENERAL_MK3, rbm.mk3_encode(tpl, Vb[:, 0:3], Fb, uvb, np.zeros_like(uvb), Vb[:, 3:6], Vb[:, 6:9],
                                                               Vb[:, 9] > 0.5)))
            nt += len(F2)
            nv += len(V2)
        name = "%s_lod%d.rbm" % (path, k + 1)
        m.files[name] = rbm.write_file(blocks, [*lo, *hi])
        lod_names.append(name)
        m.stats.append({"lod": k + 1, "tris": int(nt), "verts": int(nv), "blocks": len(blocks), "bytes": len(m.files[name])})
    if lod_factor is None:
        lod_factor = max(0.5, round(radius * 1.2 / LOD_DISTANCES[0] * 4) / 4.0)
    m.lod_factor = float(lod_factor)
    m.files[path + ".lod"] = lod_lines(lod_names, m.lod_factor).encode("latin-1")
    for tpl, _mat, tf in tpls:
        m.files.update(tf)
        for t in tpl["textures"]:
            if t and t.decode("latin-1") not in m.textures:
                m.textures.append(t.decode("latin-1"))
    if collision:
        import convex_decomp as cd
        o = dict(decomp or {})
        pieces, info = cd.decompose(V0, F0, o.get("voxel"), o.get("budget", 8), o.get("tol", 0.04), max_verts=o.get("max_verts", 24))
        m.pieces = [P for P, _ in pieces]
        m.collision_info = info
    return m


def model_from_file(path, opts, store=None):
    """build_model for a builder spec entry: opts = {"mesh": a .npz with V (n, 3) f32 metres, F (m, 3) i32 and optionally N (n, 3)
    vertex normals and FM (m,) int per-triangle material index, "material", "tile", "lods", "lod_factor", "materials"} (the
    project's stored mesh; the .rbm files are derived). "materials": list of MATERIALS names or dicts {"name"/"template", "tile",
    "textures": {role: "path.ddsc"}, "dds": {role: "<file.dds>"}}: a "dds" file is converted to a .ddsc next to the model
    (`<path>_m<i>_<role>.ddsc`, dds_to_ddsc, `dif` as sRGB) and bound to that role of the material."""
    d = np.load(opts["mesh"])
    kw = {k: opts[k] for k in ("material", "tile", "lods", "lod_factor") if k in opts}
    if "lods" in kw:
        kw["lods"] = tuple(kw["lods"])
    if opts.get("materials"):
        if store is None:
            from asset_closure import Store
            store = Store(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "assets.db"))
        mats = []
        for i, mt in enumerate(opts["materials"]):
            mt = dict(MATERIALS[mt] if isinstance(mt, str) else mt)
            for role, fn in (mt.pop("dds", None) or {}).items():
                tpl, _m, _tf = _template(store, mt)
                like = [t.decode("latin-1") for t in tpl["textures"] if t and t.decode("latin-1").lower().endswith("_%s.ddsc" % role)]
                assert like, "material %d: the template has no %r texture to copy the header type from" % (i, role)
                tp = "%s_m%d_%s.ddsc" % (path, i, role)
                mt["textures"] = dict(mt.get("textures") or {}, **{role: tp})
                mt["texture_files"] = dict(mt.get("texture_files") or {}, **{tp: dds_to_ddsc(open(fn, "rb").read(), store.read(like[0])[2], role == "dif")})
            mats.append(mt)
        kw["materials"] = mats
        kw["face_mat"] = d["FM"] if "FM" in d.files else None
        kw.pop("material", None)
    return build_model(path, d["V"], d["F"], normals=d["N"] if "N" in d.files else None, store=store, **kw)


class GenStore:
    """A Store whose read() serves generated files (path -> bytes) before the archives, so objects_place / statics_place /
    convex_decomp see a new model like a vanilla one. Everything else is delegated."""

    def __init__(self, store, gen, col=None):
        self._store, self.gen = store, gen
        self.col = col if col is not None else {}      # S3D-X: authored collision pieces of generated models {.lod path: [(k, 3) points]}

    def read(self, path):
        if path in self.gen:
            return ("generated", {}, self.gen[path])
        return self._store.read(path)

    def __getattr__(self, k):
        return getattr(self._store, k)


def selftest():
    # an icosphere-ish blob: the structure test (render + collision need the game: docs/asset-pipeline.md)
    n = 24
    t = np.linspace(0, 2 * np.pi, n, endpoint=False)
    u = np.linspace(0.05, np.pi - 0.05, n // 2)
    V = np.array([[5 * np.sin(b) * np.cos(a), 5 * np.cos(b) + 5, 5 * np.sin(b) * np.sin(a)] for b in u for a in t])
    F = []
    for i in range(len(u) - 1):
        for j in range(n):
            a, b = i * n + j, i * n + (j + 1) % n
            F += [(a, a + n, b), (b, a + n, b + n)]
    m = build_model("models/jc3mod/s3d/selftest_blob", V, np.array(F), lods=(1.0, 0.5, 0.2))
    for k, d in sorted(m.files.items()):
        print(k, len(d))
        if k.endswith(".rbm"):
            h, bl, end = rbm.blocks(d)
            assert end == len(d) and rbm.rebuild(d) == d
            f = bl[0][1]
            g = rbm.mk3_decode(f)
            assert np.abs(np.linalg.norm(g["nrm"], axis=1) - 1).max() < 0.02
            assert (g["idx"].max() < f["nv"])
    print(m.stats, m.lod_factor)
    print("selftest ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["selftest"]:
        selftest()
    else:
        sys.exit(__doc__)
