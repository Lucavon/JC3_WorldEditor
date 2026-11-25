"""A MeshSet from mesh_import.py -> a placeable game model: .lod + LOD .rbm + textures (S3D-X, docs/asset-pipeline.md "6k").

    m = mesh_model.build(ms, "models/jc3mod/imp/rock_ab12cd34", settings, store)     # rbm_write.Model
    m.install(gen, gen_box)                                                          # into objects_place / statics_place `gen`

The block format, vertex packing, tangent rule, LOD file and block splitting are S3D-M's (`rbm_write.py`, `rbm.py`); this module adds
what an imported model needs on top: several materials (one render block per material and LOD), the user's own UVs and textures
(PNG / JPEG -> BC1 `.ddsc` with mips and the sRGB flag), pivot / scale / sink, and an attribute-aware LOD reducer for UV meshes.

settings (all optional):
  scale     1.0       extra factor on top of the importer's unit
  pivot     "origin" | "bottom" | "centre"   where the model's origin sits (bottom: centre of the box in X/Z, lowest point at y 0)
  sink      0.0       metres the model is lowered (rocks look better a little in the ground)
  tris      30000     triangle budget of LOD 0 (more is reduced by clustering)
  lods      [1.0, 0.4, 0.15]   triangle fractions of the LOD meshes
  lod_factor None     the .lod factor (default: from the model's size, as rbm_write)
  tex_max   1024      largest texture side written
  tile      4.0       metres per texture repeat for box-projected UVs
  materials {<name>: {"mode": "own" | "flat" | "vanilla", "colour": [r, g, b] sRGB 0..1 (flat / tint), "tile": m, "image": <index>}}
            default mode: "own" when the material has a base texture, else "flat"; "vanilla" = the terrain boulder's own textures
            with box-projected UVs (what rbm_write does for a plain mesh).

Materials: a block starts from the terrain boulder's GeneralMK3 material (`rbm_write.MATERIALS["rock"]`, the only block layout that
is written today) and only its texture slots and constants change (`pbr_slots`): 0 albedo (own / flat), 1 gloss = 1 - roughness, 2 metal = base x metallic,
3 normal (Blender's tangent-space map as is), 4 property mask + Emissive_2 for an emissive texture, Emissive_1 for an emissive factor; defaults dummy_black / dummy_nrm.
Setting "pbr": false keeps only the albedo (docs/asset-pipeline.md 6k "Material layout of GeneralMK3").
"""
import hashlib
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import avtx  # noqa: E402
import rbm  # noqa: E402
import rbm_write  # noqa: E402

DUMMY_BLACK = "textures/dummies/dummy_black.ddsc"
DUMMY_NRM = "textures/dummies/dummy_nrm.ddsc"
LIKE_DIF = "models/jc_environments/terrain/terrain_boulder_01_dif.ddsc"      # header donor: type byte and byte 7 of a vanilla _dif
LIKE_DATA = "models/jc_environments/terrain/terrain_boulder_01_glo.ddsc"     # ... of a vanilla _glo / _nrm (BC1, linear data, no sRGB flag)
SLOT_ALBEDO, SLOT_GLOSS, SLOT_METAL, SLOT_NORMAL = 0, 1, 2, 3      # CRenderBlockGeneralMkIII::SGeneralAttributes::EMaterialTextureIndices (PDB)
FLAG_DYNAMIC_EMISSIVE = 8
EMISSIVE_1 = 4            # index into the block's 70 float constants (SMaterialConstantBuffer.Emissive_1)
EMISSIVE_2 = 9            # Emissive_2: the property set the property mask (slot 4, flag USE_PROPERTYMASKING = 64) selects
SLOT_MASK = 4             # TEX_PROPMASKING_MASK
FLAG_PROPMASK = 64
FLIP_V = False            # glTF / OBJ: v = 0 at the image's top row (glTF) / bottom row (OBJ, converted by the caller); see test_s3dx / in-game
DEFAULTS = {"scale": 1.0, "pivot": "origin", "sink": 0.0, "tris": 30000, "lods": [1.0, 0.4, 0.15], "lod_factor": None, "tex_max": 1024,
            "tile": 4.0, "materials": {}, "normal_flip": False, "normal_flip_x": False, "dynamic_emissive": True, "pbr": True}


# ---------------------------------------------------------------- vertex preparation
def weld_ids(V, q=1e-5):
    """(n,) group id per vertex: equal positions (to q metres) share one."""
    _, inv = np.unique(np.round(np.asarray(V, np.float64) / q).astype(np.int64), axis=0, return_inverse=True)
    return np.asarray(inv).reshape(-1)


def smooth_normals(V, F):
    """Area-and-angle weighted vertex normals computed on the position-welded mesh (a UV seam does not make a crease)."""
    w = weld_ids(V)
    nw = int(w.max()) + 1
    Vw = np.zeros((nw, 3))
    Vw[w] = V
    N = rbm_write.vertex_normals(Vw, w[F])
    return N[w]


def split_vertices(V, F, UV=None, N=None):
    """One vertex per distinct (position, uv, normal): the layout a render block needs. -> V, F, UV, N."""
    cols = [np.round(V / 1e-5).astype(np.int64)]
    if UV is not None:
        cols.append(np.round(UV / 1e-5).astype(np.int64))
    if N is not None:
        cols.append(np.round(N / 1e-3).astype(np.int64))
    key = np.hstack(cols)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    order = np.argsort(first)                              # keep first-use order
    rank = np.empty_like(order)
    rank[order] = np.arange(len(order))
    src = first[order]
    return V[src], rank[inv][F], (None if UV is None else UV[src]), (None if N is None else N[src])


def cluster_reduce(V, F, UV, N, target):
    """Attribute-aware vertex clustering (STAND-IN until S3D-K's decimator is wired in through `decimator`): vertices fall into a
    3D cell AND a UV cell of the same relative size, so a UV seam or a different island never merges. Positions, UVs and normals are
    averaged per cluster. -> V, F, UV, N with about `target` triangles."""
    if len(F) <= target:
        return V, F, UV, N
    a, b, c = (V[F[:, i]] for i in range(3))
    area = float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2)
    e = np.linalg.norm(V[F[:, 1]] - V[F[:, 0]], axis=1)
    uvs = 0.0
    if UV is not None:
        du = np.linalg.norm(UV[F[:, 1]] - UV[F[:, 0]], axis=1)
        ok = e > 1e-9
        uvs = float(np.median(du[ok] / e[ok])) if ok.any() else 0.0
    lo = V.min(0)
    h = (area / max(target, 1)) ** 0.5
    best = (V, F, UV, N)
    for _ in range(8):
        cols = [np.floor((V - lo) / h).astype(np.int64)]
        if UV is not None:
            cols.append(np.floor(UV / max(h * uvs, 1e-9)).astype(np.int64))
        _, inv = np.unique(np.hstack(cols), axis=0, return_inverse=True)
        inv = np.asarray(inv).reshape(-1)
        cnt = np.bincount(inv).astype(np.float64)
        P = np.zeros((len(cnt), 3))
        np.add.at(P, inv, V)
        P /= cnt[:, None]
        G = inv[F]
        keep = (G[:, 0] != G[:, 1]) & (G[:, 1] != G[:, 2]) & (G[:, 0] != G[:, 2])
        n = int(keep.sum())
        U2 = None
        if UV is not None:
            U2 = np.zeros((len(cnt), 2))
            np.add.at(U2, inv, UV)
            U2 /= cnt[:, None]
        N2 = None
        if N is not None:
            N2 = np.zeros((len(cnt), 3))
            np.add.at(N2, inv, N)
            N2 /= np.maximum(np.linalg.norm(N2, axis=1), 1e-12)[:, None]
        best = (P, G[keep], U2, N2)
        if abs(n - target) <= 0.1 * target or n == 0:
            break
        h *= (n / target) ** 0.5 if n > 0 else 0.5
    P, G, U2, N2 = best
    used, inv = np.unique(G, return_inverse=True)
    return P[used], np.asarray(inv).reshape(-1, 3), (None if U2 is None else U2[used]), (None if N2 is None else N2[used])


# ---------------------------------------------------------------- textures
def _pow2(n, hi):
    p = 1
    while p < n and p < hi:
        p *= 2
    return p


def encode_bc1(rgb255):
    """(h, w, 3) float32 0..255, h and w multiples of 4 -> BC1 bytes (the Rust encoder)."""
    import native_raster
    from terrain_gen_maps_world import encode_chunked, image_to_blocks
    return encode_chunked(native_raster.bc1_encode_blocks, image_to_blocks(rgb255)).tobytes()


def mip_chain(img):
    """(h, w, 3) sRGB float32 0..255 (power-of-two sides) -> BC1 mip data, largest first, down to 1 x 1; mips are averaged in linear light
    (as landmark.atlas_ddsc); a mip below 4 x 4 is one block with its pixels repeated."""
    import landmark
    lin = landmark.srgb_to_linear(img / 255.0)
    out = []
    while True:
        h, w = lin.shape[:2]
        srgb = (landmark.linear_to_srgb(lin) * 255.0).astype(np.float32)
        if h < 4 or w < 4:
            srgb = np.tile(srgb, (max(1, 4 // h), max(1, 4 // w), 1))[:4, :4]
        out.append(encode_bc1(srgb))
        if h == 1 and w == 1:
            return out
        h2, w2 = max(1, h // 2), max(1, w // 2)
        lin = lin.reshape(h2, h // h2, w2, w // w2, 3).mean((1, 3))


def image_ddsc(arr, tint, max_px, like):
    """RGBA uint8 image (any size) x tint (linear rgb factor) -> .ddsc bytes: power-of-two sides <= max_px, BC1, mips to 1 x 1, sRGB flag
    0x8 (without it the engine reads the values as linear and the model looks washed out, asset-pipeline 6h). Alpha is not used."""
    from PIL import Image as PI
    import landmark
    h, w = arr.shape[:2]
    W, H = _pow2(w, max_px), _pow2(h, max_px)
    im = PI.fromarray(arr[:, :, :3], "RGB")
    if (W, H) != (w, h):
        im = im.resize((W, H), PI.BOX if (W < w or H < h) else PI.BILINEAR)
    rgb = np.asarray(im, np.float64) / 255.0
    if not np.allclose(tint, 1.0):
        rgb = landmark.linear_to_srgb(landmark.srgb_to_linear(rgb) * np.asarray(tint)[None, None, :])
    return avtx.make(W, H, 71, mip_chain((rgb * 255.0).astype(np.float32)), like, flags=0x8)


def flat_ddsc(rgb, like):
    """A 4 x 4 solid-colour .ddsc (rgb = sRGB 0..1)."""
    img = np.tile(np.asarray(rgb, np.float64)[None, None, :] * 255.0, (4, 4, 1)).astype(np.float32)
    return avtx.make(4, 4, 71, mip_chain(img), like, flags=0x8)


def _pow2_img(arr, size):
    """(h, w, c) uint8 -> float32 0..1 (size[1], size[0], c): resized with PIL (box when shrinking)."""
    from PIL import Image as PI
    h, w = arr.shape[:2]
    chans = arr.shape[2]
    im = PI.fromarray(arr[:, :, :chans], "RGBA" if chans == 4 else "RGB") if chans in (3, 4) else PI.fromarray(arr[:, :, 0], "L")
    if (w, h) != tuple(size):
        im = im.resize(tuple(size), PI.BOX if (size[0] < w or size[1] < h) else PI.BILINEAR)
    return np.asarray(im, np.float32) / 255.0


def _mips_data(arr, normal=False):
    """(h, w, 3) float 0..1 (power-of-two sides, linear DATA: no gamma) -> BC1 mip bytes down to 1 x 1; a normal map is renormalised per mip."""
    out = []
    while True:
        h, w = arr.shape[:2]
        px = np.clip(arr * 255.0 + 0.5, 0, 255).astype(np.float32)
        if h < 4 or w < 4:
            px = np.tile(px, (max(1, 4 // h), max(1, 4 // w), 1))[:4, :4]
        out.append(encode_bc1(px))
        if h == 1 and w == 1:
            return out
        h2, w2 = max(1, h // 2), max(1, w // 2)
        arr = arr.reshape(h2, h // h2, w2, w // w2, 3).mean((1, 3))
        if normal:
            v = arr * 2.0 - 1.0
            v /= np.maximum(np.linalg.norm(v, axis=2, keepdims=True), 1e-6)
            arr = v * 0.5 + 0.5


def data_ddsc(arr, like, normal=False, flags=0):
    """A linear data map (normal / gloss) as a BC1 .ddsc with mips; flags 0x8 for sRGB colour (metal)."""
    h, w = arr.shape[:2]
    return avtx.make(w, h, 71, _mips_data(arr, normal), like, flags=flags)


def srgb_of_linear(c):
    import landmark
    return landmark.linear_to_srgb(np.asarray(c, np.float64))


# ---------------------------------------------------------------- model
def transform(ms, st):
    """Applies scale / pivot / sink to the MeshSet's parts (in place) and returns the box (lo, hi)."""
    k = float(st["scale"])
    for p in ms.parts + ms.col_parts:
        p.V = p.V * k
    lo = np.min([p.V.min(0) for p in ms.parts], 0)
    hi = np.max([p.V.max(0) for p in ms.parts], 0)
    if st["pivot"] == "bottom":
        off = np.array([(lo[0] + hi[0]) / 2, lo[1], (lo[2] + hi[2]) / 2])
    elif st["pivot"] == "centre":
        off = (lo + hi) / 2
    else:
        off = np.zeros(3)
    off = off + np.array([0, float(st["sink"]), 0])        # the sink lowers the model: its origin moves up relative to it
    for p in ms.parts + ms.col_parts:                      # the collision objects move with the visible mesh
        p.V = p.V - off
    return lo - off, hi - off


def group_parts(ms):
    """{material index: (V, F, UV | None, N | None)}: the parts of one material merged. UV / normals are kept only when every part of the
    group has them (a mixed group falls back to box projection / computed normals)."""
    out = {}
    for mi in sorted({p.material for p in ms.parts}):
        ps = [p for p in ms.parts if p.material == mi]
        off, Vs, Fs = 0, [], []
        for p in ps:
            Vs.append(p.V)
            Fs.append(p.F + off)
            off += len(p.V)
        V, F = np.vstack(Vs), np.vstack(Fs)
        UV = np.vstack([p.UV for p in ps]) if all(p.UV is not None for p in ps) else None
        N = np.vstack([p.N for p in ps]) if all(p.N is not None for p in ps) else None
        out[mi] = (V, F, UV, N)
    return out


def _closed(V, F):
    """True when the triangles form a closed surface (every edge shared by exactly two triangles, vertices welded to 0.1 mm)."""
    key = np.round(V / 1e-4).astype(np.int64)
    _, ids = np.unique(key, axis=0, return_inverse=True)
    ids = np.asarray(ids).reshape(-1)
    T = ids[F]
    e = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    _, cnt = np.unique(e, axis=0, return_counts=True)
    return bool((cnt == 2).all())


def _components(V, F):
    """[(V, F)] one per connected shell of the triangles (vertices welded to 0.1 mm), so a collision object made of several boxes is decided box by box."""
    key = np.round(V / 1e-4).astype(np.int64)
    _, ids = np.unique(key, axis=0, return_inverse=True)
    ids = np.asarray(ids).reshape(-1)
    parent = np.arange(ids.max() + 1)

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    T = ids[F]
    for a_, b_, c_ in T:
        ra, rb, rc = find(a_), find(b_), find(c_)
        parent[rb] = ra
        parent[find(rc)] = find(ra)
    root = np.array([find(x) for x in T[:, 0]])
    out = []
    for r in np.unique(root):
        out.append((V, F[root == r]))
    return out


def collision_pieces(col_parts, warn=None):
    """The model's authored physics: convex pieces ((k, 3) points, model space) from the file's collision objects. Each connected shell of an object is decided on its
    own: a closed shell whose hull is (nearly) as big as the shell itself is one convex piece (its hull, at most 48 vertices); a concave or open one (a wall ring with a
    door gap, an L) is split by the build's own decomposer (convex_decomp.decompose, merging only what adds nothing, so a door gap stays open). Name hints: `convex` /
    `ucx` / `ubx` = always the hull, `colmesh` / `ucp` = never a single hull. -> (pieces, info per object)."""
    import re
    import convex_decomp as cd
    pieces, info = [], []
    for p in col_parts:
        V0, F0 = np.asarray(p.V, np.float64), np.asarray(p.F, np.int64)
        a, b, c = (V0[F0[:, i]] for i in range(3))
        F0 = F0[np.linalg.norm(np.cross(b - a, c - a), axis=1) > 1e-12]
        if len(F0) < 1:
            if warn:
                warn("collision object %r has no triangles: ignored" % p.name)
            continue
        nm = p.name.lower()
        force_hull, force_mesh = bool(re.search(r"convex|ucx|ubx", nm)), bool(re.search(r"colmesh|ucp", nm))
        pts, hows = [], set()
        for V, F in _components(V0, F0):
            Vu = V[np.unique(F)]
            hull = cd.quickhull(Vu) if float(np.ptp(Vu, axis=0).min()) >= 0.01 else None
            if hull is None:                                      # flat (under 1 cm thick): a plane has no volume to stand on
                if warn:
                    warn("collision object %r has a flat shell (no thickness): ignored; give it a thickness in Blender" % p.name)
                continue
            hv = float(cd.hull_volume(hull))
            if force_hull:
                convex = True
            else:
                vol = abs(float(np.einsum("ij,ij->i", V[F[:, 0]], np.cross(V[F[:, 1]], V[F[:, 2]])).sum() / 6.0)) if _closed(V, F) else 0.0
                convex = vol >= 0.9 * hv
            if convex:
                pts.append(cd.simplify(hull[0], 48))
                hows.add("hull")
            else:
                dp, _ = cd.decompose(V, F, None, 24, 0.02, max_verts=24, merge_tol=0.0005)
                pts += [P for P, _ in dp]
                hows.add("mesh")
        if pts:
            pieces += pts
            info.append({"name": p.name, "how": "+".join(sorted(hows)), "pieces": len(pts), "tris": int(len(F0))})
    return pieces, info


def default_mode(ms, mi):
    return "own" if ms.materials[mi]["image"] is not None else "flat"


def _register(tex_files, tex_paths, path, role, data):
    key = hashlib.sha1(data).hexdigest()
    if key not in tex_paths:
        tex_paths[key] = "%s_%d_%s.ddsc" % (path, len(tex_paths), role)
        tex_files[tex_paths[key]] = data
    return tex_paths[key]


def _fit(n, hi):
    return _pow2(max(1, int(n)), hi)


def pbr_slots(ms, m, cfg, st, path, like_dif, like_data, tex_files, tex_paths, info, colour, has_uv):
    """One imported material -> the GeneralMK3 block's texture slots and constants (PDB EMaterialTextureIndices: 0 albedo, 1 gloss, 2 metallic,
    3 normal). glTF metal / roughness map to the engine's colour-F0 workflow: gloss = 1 - roughness (linear grey), metallic = base x metal
    (sRGB colour, the specular tint), albedo = base x (1 - metal), normal = the tangent-space map as is (BC1, linear; `normal_flip` flips green).
    -> (slots {index: path}, floats {index: value}, flags, uses_uv)."""
    import landmark
    tex_max = int(st["tex_max"])
    tint = np.array(m["base_colour"][:3], np.float64)
    base = None
    if m["image"] is not None and cfg.get("mode", "own") != "flat" and colour is None:
        a = ms.images[cfg.get("image", m["image"])].array()
        base = a[:, :, :3]
    pbr = bool(st.get("pbr", True))                                      # False = albedo only (the first importer's behaviour)
    mr = ms.images[m["mr_image"]].array() if pbr and m.get("mr_image") is not None and has_uv else None
    nrm = ms.images[m["normal_image"]].array() if pbr and m.get("normal_image") is not None and has_uv else None
    if m.get("normal_image") is not None and not has_uv:
        ms.warn("material %r has a normal map but the mesh has no UV: the normal map is not used" % m["name"])
    if base is not None:
        size = (_fit(base.shape[1], tex_max), _fit(base.shape[0], tex_max))
    elif mr is not None:
        size = (_fit(mr.shape[1], tex_max), _fit(mr.shape[0], tex_max))
    else:
        size = (4, 4)
    metal_f = float(cfg.get("metallic", m.get("metallic", 0.0))) if pbr else 0.0
    rough_f = float(cfg.get("roughness", m.get("roughness", 1.0))) if pbr else 1.0
    if base is not None:
        src = _pow2_img(base, size)                                       # sRGB 0..1
    else:
        rgb = np.clip(np.asarray(colour, np.float64), 0, 1) if colour is not None else srgb_of_linear(tint)
        src = np.tile(np.asarray(rgb, np.float32)[None, None, :], (size[1], size[0], 1))
    lin = landmark.srgb_to_linear(src)
    if base is not None and not np.allclose(tint, 1.0):
        lin = lin * tint[None, None, :]
    if mr is not None:
        mrs = _pow2_img(mr, size)
        metal = mrs[:, :, 2] * metal_f
        rough = mrs[:, :, 1] * rough_f
    else:
        metal = np.full(src.shape[:2], metal_f, np.float32)
        rough = np.full(src.shape[:2], rough_f, np.float32)
    slots = {}
    emis = m.get("emissive", [0, 0, 0])
    emi_peak = float(max(emis)) if pbr else 0.0
    emi_img = ms.images[m["emissive_image"]].array() if pbr and has_uv and m.get("emissive_image") is not None and "emissive" not in cfg else None
    mask = None
    if emi_img is not None and emi_peak > 0.0:                      # an emissive TEXTURE: glow only where it is lit (property mask, Emissive_2)
        er = landmark.srgb_to_linear(_pow2_img(emi_img[:, :, :3], size)) * (np.asarray(emis, np.float32) / emi_peak)[None, None, :]
        mask = np.clip(er.max(2), 0.0, 1.0)
        if float(mask.max()) > 0.02:
            ecol = er / np.maximum(er.max(2, keepdims=True), 1e-6)        # the colour of the glow, at full brightness
            lin = lin * (1.0 - mask[:, :, None]) + ecol * mask[:, :, None]
            metal = metal * (1.0 - mask)
        else:
            mask = None
    has_metal = float(metal.max()) > 0.02
    dif_lin = lin * (1.0 - metal[:, :, None]) if has_metal else lin
    d = avtx.make(size[0], size[1], 71, mip_chain((landmark.linear_to_srgb(dif_lin) * 255.0).astype(np.float32)), like_dif, flags=0x8)
    slots[SLOT_ALBEDO] = _register(tex_files, tex_paths, path, "dif", d)
    info["texture"] = [size[0], size[1]] if base is not None else None
    if base is None and mr is None:
        info["colour"] = [round(float(v), 3) for v in src[0, 0]]
    gloss = np.clip(1.0 - rough, 0.0, 1.0)
    if float(gloss.max()) > 0.01:
        g3 = np.repeat(gloss[:, :, None], 3, 2)
        slots[SLOT_GLOSS] = _register(tex_files, tex_paths, path, "glo", data_ddsc(g3, like_data))
        info["gloss"] = round(float(gloss.mean()), 3)
    else:
        slots[SLOT_GLOSS] = DUMMY_BLACK
    if has_metal:
        met_lin = lin * metal[:, :, None]
        d = avtx.make(size[0], size[1], 71, mip_chain((landmark.linear_to_srgb(met_lin) * 255.0).astype(np.float32)), like_dif, flags=0x8)
        slots[SLOT_METAL] = _register(tex_files, tex_paths, path, "met", d)
        info["metallic"] = round(float(metal.mean()), 3)
    else:
        slots[SLOT_METAL] = DUMMY_BLACK
    if nrm is not None:
        nsize = (_fit(nrm.shape[1], tex_max), _fit(nrm.shape[0], tex_max))
        v = _pow2_img(nrm[:, :, :3], nsize) * 2.0 - 1.0
        if cfg.get("normal_flip", st.get("normal_flip", False)):
            v[:, :, 1] = -v[:, :, 1]
        if cfg.get("normal_flip_x", st.get("normal_flip_x", False)):
            v[:, :, 0] = -v[:, :, 0]
        k = float(cfg.get("normal_strength", m.get("normal_scale", 1.0)))
        v[:, :, :2] *= k
        v /= np.maximum(np.linalg.norm(v, axis=2, keepdims=True), 1e-6)
        slots[SLOT_NORMAL] = _register(tex_files, tex_paths, path, "nrm", data_ddsc(v * 0.5 + 0.5, like_data, normal=True))
        info["normal_map"] = [nsize[0], nsize[1]]
    else:
        slots[SLOT_NORMAL] = DUMMY_NRM
    floats, flags = {}, 0
    if mask is not None:
        slots[SLOT_MASK] = _register(tex_files, tex_paths, path, "mpm", data_ddsc(np.repeat(mask[:, :, None], 3, 2), like_data))
        floats[EMISSIVE_2] = float(cfg.get("emissive_mask_strength", emi_peak))
        flags |= FLAG_PROPMASK | FLAG_DYNAMIC_EMISSIVE
        info["emissive_mask"] = True
    emi = 0.0 if not pbr or mask is not None else float(cfg["emissive"]) if "emissive" in cfg else (float(max(m.get("emissive", [0, 0, 0]))) if m.get("emissive_image") is None else
                                                          max(1.0, float(max(m.get("emissive", [0, 0, 0])))))
    if emi > 0.0:
        floats[EMISSIVE_1] = emi
        flags |= FLAG_DYNAMIC_EMISSIVE if cfg.get("dynamic_emissive", st.get("dynamic_emissive", True)) else 0
        info["emissive"] = emi
    for i, v in (cfg.get("floats") or {}).items():
        floats[int(i)] = float(v)
    flags |= int(cfg.get("flags", 0))
    return slots, floats, flags, (base is not None or mr is not None or nrm is not None)


def build(ms, path, settings=None, store=None, decimator=None):
    """The game model `path` (no extension) from `ms` (mutated: scale / pivot / sink applied). -> rbm_write.Model (files, box, textures,
    stats, lod_factor, report)."""
    st = dict(DEFAULTS, **(settings or {}))
    if store is None:
        from asset_closure import Store
        store = Store(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "assets.db"))
    box = transform(ms, st)
    tpl, mat, _tf = rbm_write._template(store, "rock")
    like = store.read(LIKE_DIF)[2]
    like_data = store.read(LIKE_DATA)[2]
    groups = group_parts(ms)
    total = sum(len(g[1]) for g in groups.values())
    budget = max(1, int(st["tris"]))
    m = rbm_write.Model(path)
    m.box = box
    m.report = {"materials": []}
    tex_files, tex_paths = {}, {}                           # sha -> path (shared textures once)
    plan = []
    for mi, (V, F, UV, N) in groups.items():
        ms_ = ms.materials[mi]
        cfg = st["materials"].get(ms_["name"], {})
        mode = cfg.get("mode") or default_mode(ms, mi)
        tile = float(cfg.get("tile") or st["tile"])
        tint = np.array(ms_["base_colour"][:3], np.float64)
        slots = {}                                      # slot -> texture path overrides on the boulder template
        info = {"name": ms_["name"], "mode": mode, "tris": int(len(F)), "uv": "model" if (UV is not None and mode != "vanilla") else "box"}
        floats, flags = {}, 0
        if mode in ("own", "flat"):
            col = cfg.get("colour")
            slots, floats, flags, uv_used = pbr_slots(ms, ms_, cfg, st, path, like, like_data, tex_files, tex_paths, info, col, UV is not None)
            if not uv_used:
                UV = None                                   # one colour and no maps: every UV is fine; box projection stays harmless
        else:                                              # vanilla: the boulder's own textures, box UVs
            UV = None
            tile = float(cfg.get("tile") or mat["tile"])
        keep_uv = UV is not None
        plan.append({"mi": mi, "V": V, "F": F, "UV": UV if keep_uv else None, "N": N, "tile": tile, "tpl": rbm_write._template(store, dict(rbm_write.MATERIALS["rock"], textures=slots, floats=floats, flags=flags))[0], "info": info})
        m.report["materials"].append(info)
    m.files.update(tex_files)
    m.report["textures"] = len(tex_files)
    lods = [float(x) for x in st["lods"]][:5] or [1.0]
    dec = decimator or rbm_write.decimate
    lod_names = []
    for k, frac in enumerate(lods):
        blocks, lo_all, hi_all, tris_k, verts_k = [], None, None, 0, 0
        for pl in plan:
            V, F, UV, N = pl["V"], pl["F"], pl["UV"], pl["N"]
            full = len(F) if total <= budget else max(8, int(budget * len(F) / total))      # this group's share of the LOD 0 budget
            share = max(8, int(full * min(frac, 1.0)))
            reduced = len(F) > share
            if UV is not None:
                base = split_vertices(V, F, UV, N if N is not None else smooth_normals(V, F))
                Vk, Fk, UVk, Nk = cluster_reduce(*base, share) if reduced else base
                V2, F2, N2, uv = Vk, Fk, Nk, np.stack([UVk[:, 0], (1.0 - UVk[:, 1]) if FLIP_V else UVk[:, 1]], 1)
            else:                                           # box projection (vanilla mode, flat colour, a mesh without UV)
                if reduced:
                    Vk, Fk = rbm_write.clean(*dec(*rbm_write.clean(V, F), share))
                    Nk = None
                else:
                    Vk, Fk, Nk = V, F, N
                if Nk is None:
                    Nk = smooth_normals(Vk, Fk)
                V2, F2, N2, uv = rbm_write.box_uv(Vk, Fk, Nk, pl["tile"])
            T, neg = rbm_write.tangents(V2, F2, N2, uv)
            lo, hi = V2.min(0), V2.max(0)
            lo_all = lo if lo_all is None else np.minimum(lo_all, lo)
            hi_all = hi if hi_all is None else np.maximum(hi_all, hi)
            for Vb, Fb in rbm_write.split_blocks(np.hstack([V2, N2, T, neg[:, None], uv]), F2):
                uvb = Vb[:, 10:12]
                blocks.append((rbm.GENERAL_MK3, rbm.mk3_encode(pl["tpl"], Vb[:, 0:3], Fb, uvb, np.zeros_like(uvb), Vb[:, 3:6], Vb[:, 6:9], Vb[:, 9] > 0.5)))
            tris_k += len(F2)
            verts_k += len(V2)
        name = "%s_lod%d.rbm" % (path, k + 1)
        m.files[name] = rbm.write_file(blocks, [*lo_all, *hi_all])
        lod_names.append(name)
        m.stats.append({"lod": k + 1, "tris": tris_k, "verts": verts_k, "blocks": len(blocks), "bytes": len(m.files[name])})
    radius = float(np.linalg.norm(box[1] - box[0]) / 2)
    m.lod_factor = float(st["lod_factor"]) if st["lod_factor"] else max(0.5, round(radius * 1.2 / rbm_write.LOD_DISTANCES[0] * 4) / 4.0)
    m.files[path + ".lod"] = rbm_write.lod_lines(lod_names, m.lod_factor).encode("latin-1")
    m.textures = sorted({t.decode("latin-1") for pl in plan for t in pl["tpl"]["textures"] if t and t.decode("latin-1") not in tex_files})
    m.report["tris_in"] = int(total)
    m.col_pieces = []
    if ms.col_parts:                                        # authored collision objects -> the model's physics (statics_place / objects_place use them for "decomp")
        m.col_pieces, cinfo = collision_pieces(ms.col_parts, ms.warn)
        m.report["collision"] = cinfo
    return m


# ---------------------------------------------------------------- builder entry (statics_place / objects_place spec "new_imports")
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "cache", "s3dx")


def code_version():
    """Short hash of the importer / model code: a cached model is rebuilt after any change of these files."""
    h = hashlib.sha1()
    for fn in ("mesh_import.py", "mesh_model.py", "rbm_write.py", "rbm.py"):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), fn), "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:12]


def install_imports(imports, store, gen, gen_box, cache_dir=None, col=None):
    """imports = {model path (no extension): {"mesh": absolute .glb, "settings": {...}}}: builds every model (or takes it from the cache,
    keyed by path + file hash + settings + code version) and adds its files to `gen` / `gen_box` like rbm_write.Model.install. The
    path already carries a hash of the same inputs (a changed import is a new path), the cache key adds the code. Returns the reports
    {path: m.report + stats}."""
    import json
    import pickle
    import mesh_import
    cache_dir = cache_dir or CACHE
    os.makedirs(cache_dir, exist_ok=True)
    cv, out = code_version(), {}
    for path, e in sorted(imports.items()):
        with open(e["mesh"], "rb") as f:
            src = f.read()
        key = hashlib.sha1(("%s|%s|%s|%s" % (path, hashlib.sha1(src).hexdigest(), json.dumps(e.get("settings") or {}, sort_keys=True), cv)).encode()).hexdigest()[:24]
        cf = os.path.join(cache_dir, key + ".pkl")
        got = None
        if os.path.exists(cf):
            try:
                with open(cf, "rb") as f:
                    got = pickle.load(f)
            except Exception:
                got = None
        if got is None:
            ms = mesh_import.load(e["mesh"])
            m = build(ms, path, e.get("settings"), store)
            got = {"files": m.files, "box": m.box, "stats": m.stats, "report": m.report, "lod_factor": m.lod_factor, "pieces": getattr(m, "col_pieces", [])}
            tmp = cf + ".tmp%d" % os.getpid()
            with open(tmp, "wb") as f:
                pickle.dump(got, f)
            os.replace(tmp, cf)
        gen.update(got["files"])
        gen_box[path + ".lod"] = got["box"]
        if col is not None and got.get("pieces"):            # authored collision: {model .lod path: [(k, 3) convex pieces]}, read by convex_decomp.authored_pieces
            col[path + ".lod"] = got["pieces"]
        out[path] = dict(got["report"], stats=got["stats"], lod_factor=got["lod_factor"])
    return out
