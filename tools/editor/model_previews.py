"""Model previews for the Godot editor's model browser (U2): a 3/4-view thumbnail per vanilla model, and on demand a glTF
(.glb) of its finest LOD for the rotatable 3D preview. Formats and coverage: docs/model-previews.md.

Usage (from workspace/):
  python tools/editor/model_previews.py one <key> [--glb] [--children] [--force]   one preview (prints its meta json)
  python tools/editor/model_previews.py thumbs --list <file> [--jobs N] [--glb]  thumbnails (--glb: + 3D meshes) for the keys in
                                                                                 <file> (one per line); prints "ready <key>\\t<status>" per key
  python tools/editor/model_previews.py batch [--jobs N] [--limit N] [--force]   every catalogue entry (models, buildings,
                                                                                 plant / decal options); progress lines, then
                                                                                 build/cache/previews/summary.json
  python tools/editor/model_previews.py stats                                    counts of the cached previews by status
  --out DIR: another previews folder (tests; the editor passes its ModelCatalog.previews_dir())
Keys: a model's .lod path (prop / static / plant), "house:<name>" (a building: a house library unit, a model_catalog.BUILDINGS
selection, or the selection itself as JSON; in the frame the build places it by), "chaos:<TYPE>" (the whole vanilla chaos
object of schema options chaos_types.json, as the build places it) or a texture path (.dds / .tga / .ddsc: decal). Output per key, build/cache/previews/<md5(key)[:16]>.{png,json[,glb]}:
  .png   128 px RGBA thumbnail, transparent background (z-sorted flat-shaded faces, colour = the block's diffuse at the face)
  .json  {key, status, reason, dims [x, y, z] m, bbox, tris, verts, blocks {type: n}, rbm, textured, ms[, children, classes]}
         status: ok | partial (some render blocks not decoded) | fallback (no geometry: bounding-box sketch from the RBM
         header) | failed (nothing readable: grey placeholder) | texture (decal: the texture itself)
  .glb   (--glb) the decoded blocks as glTF 2.0: positions, smooth normals, uv, 256 px diffuse (alpha mask when the texture
         has alpha), double-sided. JC3 model space = glTF space (right-handed, +Y up), so no axis change.
"""
import hashlib
import json
import os
import re
import struct
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)

OUT = os.path.join(WS, "build", "cache", "previews")
DB = os.path.join(WS, "build", "assets.db")
CATALOGUE = os.path.join(WS, "build", "cache", "model_catalog.json")
THUMB = 128
END = 0x89ABCDEF
YAW, PITCH = 225.0, 28.0          # camera: from the south-east, 28 degrees down (as landmark.render)
SUN = np.array([0.45, 0.8, 0.4]) / np.linalg.norm([0.45, 0.8, 0.4])
GREY = np.array([0.62, 0.62, 0.6])

NAMES = {0x2CEC5AD5: "GeneralMK3", 0xA7583B2B: "General6", 0x04894ECD: "General3", 0x2EE0F4A9: "GeneralSimple",
         0x566DCE92: "Road", 0xB1F9133D: "FoliageBark2", 0xD79884C6: "VegetationFoliage", 0x5B2003F6: "Window",
         0xDB948BF1: "CarLight", 0x483304D6: "CarPaint14", 0x9D6E332A: "CharacterClothes9", 0x3B630E6D: "Landmark",
         0xC7021EE3: "Layered", 0x35BF53D5: "GeneralSimple3", 0xF99C72A1: "WaterHull", 0x626F5E3B: "CharacterSkin6",
         0xA5D24CCD: "BavariumShield"}


def key_hash(key):
    return hashlib.md5(key.encode("utf-8")).hexdigest()[:16]


def out_path(key, ext):
    return os.path.join(OUT, key_hash(key) + ext)


# ---------------------------------------------------------------- render blocks
class R:
    """Cursor over one block; every count is checked against the bytes left (a wrong layout fails fast, never allocates)."""

    def __init__(self, d, p):
        self.d, self.p = d, p

    def skip(self, n):
        self.p += n

    def u32(self):
        v, = struct.unpack_from("<I", self.d, self.p)
        self.p += 4
        return v

    def f32(self, n=1):
        v = struct.unpack_from("<%df" % n, self.d, self.p)
        self.p += 4 * n
        return v if n > 1 else v[0]

    def textures(self):
        n = self.u32()
        if n > 64:
            raise ValueError("texture count %d" % n)
        out = []
        for _ in range(n):
            k = self.u32()
            if k > 512:
                raise ValueError("texture path length %d" % k)
            out.append(self.d[self.p:self.p + k].decode("latin-1"))
            self.p += k
        return out

    def array(self, stride):
        n = self.u32()
        if n * stride > len(self.d) - self.p:
            raise ValueError("array of %d x %d B past the end" % (n, stride))
        a = self.d[self.p:self.p + n * stride]
        self.p += n * stride
        return n, a


def _snorm_pos(raw, n, stride, scale):
    return np.frombuffer(raw, "<i2").reshape(n, stride // 2)[:, :3].astype(np.float64) / 32767.0 * scale


def _snorm_uv(raw, n, stride, off, ext):
    """2 x s16 at byte `off` of each record, / 32767 x the block's uv extent (as landmark.model_lods; tiles repeat)."""
    a = np.frombuffer(raw, "<i2").reshape(n, stride // 2)[:, off // 2:off // 2 + 2].astype(np.float64)
    return a / 32767.0 * np.asarray(ext[:2], np.float64)


def _float_rows(raw, n, stride, off, k):
    return np.frombuffer(raw, "<f4").reshape(n, stride // 4)[:, off // 4:off // 4 + k].astype(np.float64)


def _indices(r):
    ni, raw = r.array(2)
    return np.frombuffer(raw, "<u2").astype(np.int64)[:ni // 3 * 3].reshape(-1, 3)


def _packed(r, pre, tail=(), pos_stride=8, v2_stride=20, uv_in_pos=None, skinned_extra=0):
    """The s16-position families (General6 / General3 / GeneralSimple / Road / FoliageBark2 / VegetationFoliage): skip `pre`,
    f32 scale, 4 f32 uv extents, then `tail` up to the texture list: ("skip", n) / ("flags", 0) = u32 flags (0x20 = skinned:
    `skinned_extra` more bytes per position record)."""
    r.skip(pre)
    scale = r.f32()
    ext = r.f32(4)
    flags = 0
    for kind, n in tail:
        if kind == "skip":
            r.skip(n)
        else:
            flags = r.u32()
    tex = r.textures()
    r.skip(16)
    stride = pos_stride + (skinned_extra if flags & 0x20 else 0)
    if skinned_extra:
        # Road: some files (bridge tiles, junctions) have 8 more bytes per position with flags 0; the record size is the one
        # after which the vertdata count repeats the vertex count
        n0, = struct.unpack_from("<I", r.d, r.p)
        for st in (pos_stride, pos_stride + skinned_extra):
            q = r.p + 4 + n0 * st
            if q + 4 <= len(r.d) and struct.unpack_from("<I", r.d, q)[0] == n0:
                stride = st
                break
    nv, pos = r.array(stride)
    nv2, v2 = r.array(v2_stride)
    V = _snorm_pos(pos, nv, stride, scale)
    if uv_in_pos is not None:
        uv = _snorm_uv(pos, nv, stride, uv_in_pos, ext)
    else:
        uv = _snorm_uv(v2, nv2, v2_stride, 0, ext) if nv2 == nv else None
    return V, uv, tex


def block_general_mk3(d, p):
    import rbm
    f, e = rbm.parse_mk3(d, p)
    V = _snorm_pos(f["positions"], f["nv"], f["pos_stride"], f["scale"])
    uv = _snorm_uv(f["vertdata"], f["nv2"], 20, 0, f["uv_ext"]) if f["nv2"] == f["nv"] else None
    F = np.frombuffer(f["indices"], "<u2").astype(np.int64)
    return V, uv, F[:len(F) // 3 * 3].reshape(-1, 3), [t.decode("latin-1") for t in f["textures"]], e - 4, f["end"]


def _finish(r, V, uv, tex):
    F = _indices(r)
    end = r.u32()
    return V, uv, F, tex, r.p - 4, end


def block_general6(d, p):
    r = R(d, p)
    V, uv, tex = _packed(r, 13, tail=[("skip", 8), ("flags", 0), ("skip", 24)])
    return _finish(r, V, uv, tex)


def block_general3(d, p):
    r = R(d, p)
    V, uv, tex = _packed(r, 261, tail=[("skip", 8), ("flags", 0)])
    return _finish(r, V, uv, tex)


def block_general_simple(d, p):
    r = R(d, p)
    V, uv, tex = _packed(r, 57, tail=[("skip", 12)])
    return _finish(r, V, uv, tex)


def block_road(d, p):
    r = R(d, p)
    V, uv, tex = _packed(r, 9, tail=[("flags", 0), ("skip", 220)], skinned_extra=8)
    return _finish(r, V, uv, tex)


def block_foliage_bark2(d, p):
    r = R(d, p)
    V, uv, tex = _packed(r, 1, tail=[("skip", 75), ("flags", 0), ("skip", 105)], pos_stride=12, v2_stride=8)
    return _finish(r, V, uv, tex)


def block_vegetation_foliage(d, p):
    r = R(d, p)
    V, uv, tex = _packed(r, 45, tail=[("skip", 32)], pos_stride=12, v2_stride=8, uv_in_pos=8)
    return _finish(r, V, uv, tex)


def block_layered(d, p):
    r = R(d, p)
    V, uv, tex = _packed(r, 17, tail=[("skip", 108)])
    return _finish(r, V, uv, tex)


def block_general_simple3(d, p):
    r = R(d, p)
    V, uv, tex = _packed(r, 109, tail=[("skip", 36)])
    return _finish(r, V, uv, tex)


def block_water_hull(d, p):
    """Boat water-exclusion hull: invisible in game, so parsed (to reach the next block) but drawn with no faces."""
    r = R(d, p)
    r.skip(21)
    nv, raw = r.array(12)
    V = _float_rows(raw, nv, 12, 0, 3)
    _indices(r)
    end = r.u32()
    return V, None, np.zeros((0, 3), np.int64), [], r.p - 4, end


def block_bavarium_shield(d, p):
    r = R(d, p)
    r.skip(1 + 16)
    tex = r.textures()
    r.skip(16)
    nv, raw = r.array(28)                       # 3 f32 pos, 2 f32 uv, u32 normal, u32 tangent
    return _finish(r, _float_rows(raw, nv, 28, 0, 3), _float_rows(raw, nv, 28, 12, 2), tex)


def block_window(d, p):
    r = R(d, p)
    r.skip(1 + 24 + 16)
    tex = r.textures()
    r.skip(16)
    nv, raw = r.array(40)                       # 3 f32 pos, 2 x 2 f32 uv, u32 normal, u32 tangent, f32 colour
    return _finish(r, _float_rows(raw, nv, 40, 0, 3), _float_rows(raw, nv, 40, 12, 2), tex)


def block_car_light(d, p):
    r = R(d, p)
    r.skip(5 + 56 + 1024)
    tex = r.textures()
    r.skip(16)
    nv, pos = r.array(12)
    nv2, v2 = r.array(24)
    return _finish(r, _float_rows(pos, nv, 12, 0, 3), _float_rows(v2, nv2, 24, 0, 2) if nv2 == nv else None, tex)


def block_car_paint14(d, p):
    r = R(d, p)
    r.skip(1)
    flags = r.u32()
    r.skip(4 + 98 * 4 + 1024)
    tex = r.textures()
    r.skip(16)
    deform = flags & 0x1000
    ps, vs = 12 + (12 if deform else 0), 24 + (8 if deform else 0)
    nv, pos = r.array(ps)
    nv2, v2 = r.array(vs)
    if flags & (0x20 | 0x40):
        r.array(8)
    return _finish(r, _float_rows(pos, nv, ps, 0, 3), _float_rows(v2, nv2, vs, 0, 2) if nv2 == nv else None, tex)


def block_character_clothes9(d, p):
    r = R(d, p)
    r.skip(1)
    r.u32()
    scale = r.f32()
    r.f32(2)
    r.skip(92)
    tex = r.textures()
    r.skip(16)
    nv, pos = r.array(24)
    r.skip(12)
    r.array(2)
    return _finish(r, _snorm_pos(pos, nv, 24, scale), _snorm_uv(pos, nv, 24, 16, (1.0, 1.0)), tex)


def block_character_skin6(d, p):
    r = R(d, p)
    r.skip(1)
    flags = r.u32()
    scale = r.f32()
    r.f32(2)
    r.skip(40)
    tex = r.textures()
    r.skip(16)
    stride = 24 + (4 if flags & 0x2 else 0)     # wrinkle map: one more u32 per vertex
    nv, pos = r.array(stride)
    r.skip(12)
    r.array(2)
    return _finish(r, _snorm_pos(pos, nv, stride, scale), _snorm_uv(pos, nv, stride, 16, (1.0, 1.0)), tex)


def block_landmark(d, p):
    import landmark
    r = R(d, p)
    r.skip(1)
    attr = dict(zip(landmark.ATTR, struct.unpack_from(landmark.ATTR_FMT, d, r.p)))
    r.skip(0x58)
    tex = r.textures()
    r.skip(16)
    nv, pos = r.array(8)
    nv2, uvc = r.array(8)
    a = np.frombuffer(pos, "<i2").reshape(nv, 4)
    V = a[:, :3].astype(np.float64) / 32767.0 * attr["scale"]
    u = np.frombuffer(uvc, "<u2").reshape(nv2, 4)[:, :2].astype(np.float64) / 32767.0
    uv = u * np.array([attr["uv0_x"], attr["uv0_y"]]) if nv2 == nv else None
    return _finish(r, V, uv, tex)


BLOCKS = {0x2CEC5AD5: block_general_mk3, 0xA7583B2B: block_general6, 0x04894ECD: block_general3,
          0x2EE0F4A9: block_general_simple, 0x566DCE92: block_road, 0xB1F9133D: block_foliage_bark2,
          0xD79884C6: block_vegetation_foliage, 0x5B2003F6: block_window, 0xDB948BF1: block_car_light,
          0x483304D6: block_car_paint14, 0x9D6E332A: block_character_clothes9, 0x3B630E6D: block_landmark,
          0xC7021EE3: block_layered, 0x35BF53D5: block_general_simple3, 0xF99C72A1: block_water_hull,
          0x626F5E3B: block_character_skin6, 0xA5D24CCD: block_bavarium_shield}


def decode_rbm(d):
    """-> (header bbox, [part dicts {V, uv, F, tex, type}], skipped [(type name, reason)]). Blocks are decoded in order;
    the first one that is unknown or does not end in 0x89ABCDEF stops the walk (the next block's offset is unknown)."""
    import rbm
    h = rbm.header(d)
    p, parts, skipped = h["data"], [], []
    for i in range(h["blocks"]):
        t, = struct.unpack_from("<I", d, p)
        name = NAMES.get(t, "%08x" % t)
        fn = BLOCKS.get(t)
        if fn is None:
            skipped.append((name, "block layout not implemented"))
            break
        try:
            V, uv, F, tex, endp, end = fn(d, p + 4)
        except Exception as e:  # noqa: BLE001
            skipped.append((name, "parse error: %s" % e))
            break
        if end != END:
            skipped.append((name, "layout mismatch (no end marker)"))
            break
        if len(F) and (F.max() >= len(V)):
            skipped.append((name, "index out of range"))
            break
        parts.append({"V": V, "uv": uv, "F": F, "tex": tex, "type": name})
        p = endp + 4
    if len(skipped) == 0 and len(parts) < h["blocks"]:
        skipped.append(("?", "stopped early"))
    rest = h["blocks"] - len(parts) - len(skipped)
    if rest > 0:
        skipped.append(("?", "%d blocks after the first undecoded one" % rest))
    return h["bbox"], parts, skipped


# ---------------------------------------------------------------- textures (AVTX .ddsc)
def _bc_colour(blocks8, four):
    b = blocks8.view("<u2").reshape(-1, 4)
    bits = blocks8.view("<u4").reshape(-1, 2)[:, 1]

    def rgb565(c):
        c = c.astype(np.uint32)
        return np.stack([(c >> 11) & 31, (c >> 5) & 63, c & 31], 1) / np.array([31.0, 63.0, 31.0])
    c0, c1 = rgb565(b[:, 0]), rgb565(b[:, 1])
    four = (b[:, 0] > b[:, 1]) | four
    f = four[:, None]
    pal = np.stack([c0, c1, np.where(f, (2 * c0 + c1) / 3, (c0 + c1) / 2), np.where(f, (c0 + 2 * c1) / 3, 0)], 1)
    sel = (bits[:, None] >> (2 * np.arange(16))) & 3
    rgb = np.take_along_axis(pal, sel[:, :, None].repeat(3, 2), 1)
    a = np.where((~four[:, None]) & (sel == 3), 0.0, 1.0)
    return rgb, a


def _bc_alpha(blocks8):
    a0 = blocks8[:, 0].astype(np.float64) / 255
    a1 = blocks8[:, 1].astype(np.float64) / 255
    bits = np.zeros(len(blocks8), np.uint64)
    for k in range(6):
        bits |= blocks8[:, 2 + k].astype(np.uint64) << np.uint64(8 * k)
    sel = ((bits[:, None] >> (np.arange(16, dtype=np.uint64) * np.uint64(3))) & np.uint64(7)).astype(np.int64)
    eight = (a0 > a1)[:, None]
    i = np.arange(8)
    pal8 = ((7 - i[None, 1:7]) * a0[:, None] + (i[None, 1:7]) * a1[:, None]) / 7          # indices 2..7: interpolated
    pal6 = ((5 - i[None, 1:5]) * a0[:, None] + (i[None, 1:5]) * a1[:, None]) / 5
    p8 = np.concatenate([a0[:, None], a1[:, None], pal8], 1)
    p6 = np.concatenate([a0[:, None], a1[:, None], pal6, np.zeros((len(a0), 1)), np.ones((len(a0), 1))], 1)
    pal = np.where(eight, p8, p6)
    return np.take_along_axis(pal, sel, 1)


# DXGI format -> bytes per 4x4 block (block formats) or per pixel (raw: R8 61, RGBA8 28/29, BGRA8 87/91)
BLOCK = {71: 8, 72: 8, 77: 16, 78: 16, 80: 8, 81: 8, 83: 16, 84: 16}
RAW = {61: 1, 28: 4, 29: 4, 87: 4, 91: 4}


def mip_bytes(fmt, w, h):
    if fmt in BLOCK:
        return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * BLOCK[fmt]
    return w * h * RAW[fmt]


def decode_bc(data, w, h, fmt):
    """BC1 / BC3 / BC4 / BC5 / R8 / RGBA8 / BGRA8 (+ sRGB variants) -> (h, w, 4) float RGBA, or None for other formats.
    BC4 / R8 = grey, BC5 = its two channels as red / green (normal maps: never a diffuse, decoded for completeness)."""
    if fmt in RAW:
        a = np.frombuffer(data, np.uint8, w * h * RAW[fmt]).reshape(h, w, RAW[fmt]).astype(np.float64) / 255
        if RAW[fmt] == 1:
            return np.concatenate([a, a, a, np.ones_like(a)], 2)
        return a[..., [2, 1, 0, 3]] if fmt in (87, 91) else a
    stride = BLOCK.get(fmt)
    if stride is None:
        return None
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    raw = np.frombuffer(data, np.uint8, bw * bh * stride).reshape(-1, stride).copy()
    if fmt in (80, 81):
        g = _bc_alpha(raw)
        rgb, a = np.repeat(g[:, :, None], 3, 2), np.ones_like(g)
    elif fmt in (83, 84):
        rr, gg = _bc_alpha(raw[:, :8]), _bc_alpha(np.ascontiguousarray(raw[:, 8:]))
        rgb, a = np.stack([rr, gg, np.full_like(rr, 0.5)], 2), np.ones_like(rr)
    else:
        rgb, a = _bc_colour(np.ascontiguousarray(raw[:, stride - 8:]), np.full(len(raw), stride == 16))
        if stride == 16:
            a = _bc_alpha(raw[:, :8])
    px = np.concatenate([rgb, a[:, :, None]], 2).reshape(bh, bw, 4, 4, 4)
    return px.transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 4)[:h, :w]


def texture(data, target):
    """Largest inline mip of a .ddsc that is <= target px wide (vanilla keeps 256 px and below inline) -> RGBA float."""
    import avtx
    t = avtx.parse(data)
    if t["fmt"] not in BLOCK and t["fmt"] not in RAW:
        return None
    p = 0x80
    for lvl in range(t["mips"] - t["inline_mips"], t["mips"]):
        w, h = max(1, t["width"] >> lvl), max(1, t["height"] >> lvl)
        size = mip_bytes(t["fmt"], w, h)
        if w <= target or lvl == t["mips"] - 1:
            if p + size > len(data):
                return None
            return decode_bc(data[p:p + size], w, h, t["fmt"])
        p += size
    return None


def diffuse_path(tex):
    """The block's colour map: the first slot named *_dif*, else slot 0; source extensions mapped to .ddsc."""
    names = [t for t in tex if t]
    if not names:
        return ""
    pick = next((t for t in names if "_dif" in t.lower()), tex[0] if tex and tex[0] else "")
    return re.sub(r"\.(dds|tga)$", ".ddsc", pick) if pick else ""


# ---------------------------------------------------------------- geometry sources
class Reader:
    """Bytes by path: the vanilla catalogue (asset_closure.Store), memoised per run for textures shared by many models."""

    def __init__(self):
        from asset_closure import Store
        self.store = Store(DB)
        self.memo = {}

    def __call__(self, path):
        if path in self.memo:
            return self.memo[path]
        try:
            d = self.store.read(path)[2]
        except Exception:  # noqa: BLE001
            d = None
        if path.endswith(".ddsc") and len(self.memo) < 512:
            self.memo[path] = d
        return d


def lod_meshes(read, lod):
    d = read(lod)
    if not d:
        return None
    return [ln.strip() for ln in d.decode("latin-1").splitlines() if ln.strip().endswith(".rbm")]


def model_parts(read, lod):
    """Finest LOD of a model -> (parts, bbox, meta) ; parts carry V / uv / F / tex."""
    meta = {"blocks": {}, "skipped": []}
    meshes = lod_meshes(read, lod)
    if meshes is None:
        raise LookupError("the .lod is not in the archives")
    if not meshes:
        raise LookupError("the .lod lists no meshes")
    d = read(meshes[0])
    if not d:
        raise LookupError("%s not in the archives" % meshes[0])
    bbox, parts, skipped = decode_rbm(d)
    meta["rbm"] = meshes[0]
    meta["lods"] = len(meshes)
    for pt in parts:
        meta["blocks"][pt["type"]] = meta["blocks"].get(pt["type"], 0) + 1
    meta["skipped"] = ["%s: %s" % s for s in skipped]
    return parts, bbox, meta


def _placed_parts(placed, get, meta):
    """The parts of [(model .lod, 4x4 matrix)] moved to their places: each model's finest LOD, read once; counted into meta."""
    parts, cache = [], {}
    for nm, M in placed:
        if nm not in cache:
            meshes = lod_meshes(get, nm) or []
            d = get(meshes[0]) if meshes else None
            cache[nm] = decode_rbm(d)[1:] if d else ([], [("?", nm + " not readable")])
        ps, sk = cache[nm]
        meta["instances"] += 1
        meta["skipped"] += ["%s: %s" % s for s in sk if "%s: %s" % s not in meta["skipped"]]
        for pt in ps:
            q = dict(pt)
            q["V"] = pt["V"] @ M[:3, :3] + M[3, :3]
            q["read"] = get
            parts.append(q)
            meta["blocks"][pt["type"]] = meta["blocks"].get(pt["type"], 0) + 1
    return parts


DEST_MODEL = 0xDC519646                         # CHavokDestructionObject: its .lod (a statue's limbs, a billboard's surface)


def chaos_parts(read, ctype):
    """The whole vanilla chaos object the build places for a type (objects_place "with": "chaos"): the type's model and every other model of
    the object that shows from the start (not its rubble). As it is placed: in the build's posture, y 0 = the ground it stands on."""
    import objects_place as op
    with open(os.path.join(HERE, "schema", "options", "chaos_types.json"), encoding="utf-8") as f:
        lod = next((o["model"] for o in json.load(f)["options"] if o["value"] == ctype and o.get("model")), None)
    if lod is None:
        raise LookupError("no whole vanilla chaos object of type " + ctype)
    tpl = op.chaos_template(read.store, lod, ctype)[2]
    gset = op.chaos_nodes(tpl)
    P = op.chaos_posture(tpl, gset)
    P = np.eye(4) if P is None else P
    gset = [(n, np.asarray(rel, np.float64) @ P) for n, rel in gset if rel is not None]
    ground = op.chaos_ground([(n.get(op.CLASS), M) for n, M in gset])
    placed = [(lod, P)]
    for n, M in gset:
        model = n.get({b"CRigidObject": op.FILENAME, b"CHavokDestructionObject": DEST_MODEL}.get(n.get(op.CLASS), 0))
        nm = op.name_of(read.store, op.i32(model) & 0xFFFFFFFF) if model and op.i32(n.get(op.H("visible")) or b"\1\0\0\0") else None
        if nm:
            placed.append((nm, M))
    meta = {"blocks": {}, "skipped": [], "instances": 0, "rbm": lod}
    parts = _placed_parts(placed, read, meta)
    if not parts:
        raise LookupError("no model of the object decoded")
    y0 = ground if ground is not None else min(p["V"][:, 1].min() for p in parts)
    for p in parts:
        p["V"] = p["V"] - np.array([0.0, y0, 0.0])
    allv = np.vstack([p["V"] for p in parts])
    return parts, tuple(allv.min(0)) + tuple(allv.max(0)), meta


HOUSE = "house:"                                # preview keys of buildings: house:<name>, or house:<the selection as JSON>


def building_props(name):
    """What a building key shows, as the build clones it: a model_catalog.BUILDINGS selection, a house library unit, or the selection itself
    (an entity's source / boxes / match / src_axis / ground_y as JSON)."""
    import model_catalog
    from steps.buildings import unit_source
    if name.startswith("{"):
        return json.loads(name)
    return next((p for k, _, p in model_catalog.BUILDINGS if k == name), None) or unit_source(name)[0]


def building_parts(read, name):
    """A building (building_props): every MDIC instance (.nl + .fl) of the source location inside the boxes whose model name matches, each
    instance's finest LOD moved by its matrix. In the frame the build places it by (buildings_spec): the footprint centre at the ground point
    is the origin and the source axis points along +X, so the entity's position and yaw are all that is left to apply. Foundations and
    downpipes reach below y 0."""
    import buildings_spec
    import location_clone as lc
    from asset_closure import Store
    from steps.buildings import HOUSE_LIB
    props = building_props(name)
    store = lc.LibStore(read.store if isinstance(read, Reader) else Store(DB), HOUSE_LIB)
    loc = lc.Location(store, props["source"])
    own = {}
    for ext in (".nl", ".fl"):
        for n, d, _ in loc.b[ext]:
            if d is not None:
                own.setdefault(n, d)
    get = lambda p: own.get(p) or read(p)
    mn, mf, _, _ = loc.statics()
    rx = re.compile(props["match"])
    placed, meta = [], {"blocks": {}, "skipped": [], "instances": 0}
    for m in (mn, mf):
        for i in range(len(m["idx"])):
            M = m["mats"][i].astype(np.float64)
            nm = m["names"][m["idx"][i]]
            if lc.in_boxes(M[3], props["boxes"]) and rx.search(nm.rsplit("/", 1)[1]):
                placed.append((nm, M))
    parts = _placed_parts(placed, get, meta)
    if not parts:
        raise LookupError("no instance of the selection decoded")
    c, _, _, src_deg = buildings_spec.footprint(store, props)
    F, _ = lc.placement([c[0], props["ground_y"], c[1]], [0.0, 0.0, 0.0], src_deg)
    for p in parts:
        p["V"] = p["V"] @ F[:3, :3] + F[3, :3]
    allv = np.vstack([p["V"] for p in parts])
    meta["rbm"] = props["source"]
    return parts, tuple(allv.min(0)) + tuple(allv.max(0)), meta


def above_ground(parts):
    """What stands above y 0 of a building's parts, for its picture and its size: faces wholly below are left out, the others end at y 0
    (a downpipe that goes 19 m into the ground made the house a speck). Parts that are all below stay as they are."""
    out = []
    for p in parts:
        F = p["F"][(p["V"][p["F"], 1] > 0.0).any(1)] if len(p["F"]) else p["F"]
        if len(F):
            V = p["V"].copy()
            V[:, 1] = np.maximum(V[:, 1], 0.0)
            used, idx = np.unique(F, return_inverse=True)
            out.append(dict(p, V=V[used], F=idx.reshape(F.shape), uv=None if p["uv"] is None else p["uv"][used]))
    return out or parts


# ---------------------------------------------------------------- rendering
def camera(yaw=YAW, pitch=PITCH):
    cy, sy, cp, sp = np.cos(np.radians(yaw)), np.sin(np.radians(yaw)), np.cos(np.radians(pitch)), np.sin(np.radians(pitch))
    return np.array([[cy, 0, -sy], [0, 1, 0], [sy, 0, cy]]) @ np.array([[1, 0, 0], [0, cp, sp], [0, -sp, cp]])


def face_colours(part, read, target=64, tex_cache=None):
    """(m, 3) colour and (m,) coverage of each face: the diffuse at the centroid and the corners (64 px mip)."""
    F = part["F"]
    path = diffuse_path(part["tex"])
    img = None
    if path and part["uv"] is not None:
        key = (path, target)
        if tex_cache is not None and key in tex_cache:
            img = tex_cache[key]
        else:
            d = (part.get("read") or read)(path)
            try:
                img = texture(d, target) if d else None
            except Exception:  # noqa: BLE001
                img = None
            if tex_cache is not None:
                tex_cache[key] = img
    if img is None or not len(F):
        return np.tile(GREY, (len(F), 1)), np.ones(len(F)), False
    h, w = img.shape[:2]
    uv = part["uv"][F]                                                  # (m, 3, 2)
    pts = np.concatenate([uv, uv.mean(1, keepdims=True)], 1) % 1.0
    px = img[(pts[..., 1] * h).astype(int) % h, (pts[..., 0] * w).astype(int) % w]       # (m, 4, 4)
    a = px[..., 3]
    wsum = a.sum(1)
    col = np.where(wsum[:, None] > 1e-6, (px[..., :3] * a[..., None]).sum(1) / np.maximum(wsum, 1e-6)[:, None],
                   px[..., :3].mean(1))
    return col, a.mean(1), True


def render_thumb(parts, read, path, size=THUMB, ss=3):
    """Flat-shaded faces, back to front (painter's), orthographic 3/4 view fitted to the mesh, supersampled ss x."""
    from PIL import Image, ImageDraw
    Rm = camera()
    Vs, Fs, Cs, base, textured = [], [], [], 0, False
    cache = {}
    for pt in parts:
        if not len(pt["F"]):
            continue
        col, cov, tx = face_colours(pt, read, tex_cache=cache)
        textured |= tx
        keep = cov >= 0.35
        if not keep.any():                                              # all cut-out (alpha-tested cards): draw them all
            keep[:] = True
        Vs.append(pt["V"]), Fs.append(pt["F"][keep] + base), Cs.append(col[keep])
        base += len(pt["V"])
    if not Fs or not sum(len(f) for f in Fs):
        raise ValueError("no faces")
    V, F, C = np.vstack(Vs), np.vstack(Fs), np.vstack(Cs)
    W = V[F]                                                            # (m, 3, 3) world
    n = np.cross(W[:, 1] - W[:, 0], W[:, 2] - W[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    view = Rm[:, 2]                                                     # towards the camera (larger depth = nearer)
    n = np.where((n @ view)[:, None] < 0, -n, n)                        # double-sided
    shade = 0.42 + 0.58 * np.clip(n @ SUN, 0, 1)
    rgb = np.clip(C * shade[:, None] * 255, 0, 255).astype(np.uint8)
    P = V @ Rm
    used = np.unique(F)
    lo, hi = P[used].min(0), P[used].max(0)
    S = size * ss
    span = max(hi[0] - lo[0], hi[1] - lo[1], 1e-3)
    s = (S * 0.9) / span
    cx, cy = (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2
    X = S / 2 + (P[:, 0] - cx) * s
    Y = S / 2 - (P[:, 1] - cy) * s
    depth = P[F, 2].mean(1)
    order = np.argsort(depth)                                           # far (small) first
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    xs, ys = X[F], Y[F]
    for t in order:
        c = tuple(int(v) for v in rgb[t]) + (255,)
        dr.polygon([(xs[t, 0], ys[t, 0]), (xs[t, 1], ys[t, 1]), (xs[t, 2], ys[t, 2])], fill=c, outline=c)
    img = img.resize((size, size), Image.LANCZOS)
    img.save(path)
    return len(F), textured


def render_box(bbox, path, size=THUMB, note="no mesh preview"):
    """Fallback: the RBM header's bounding box as a wireframe (same camera), dashed orange, with a note."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    mn, mx = np.asarray(bbox[:3], float), np.asarray(bbox[3:], float)
    if not np.all(np.isfinite(mn)) or np.any(mx < mn):
        mn, mx = -np.ones(3), np.ones(3)
    c = np.array([[x, y, z] for x in (mn[0], mx[0]) for y in (mn[1], mx[1]) for z in (mn[2], mx[2])])
    P = c @ camera()
    span = max(np.ptp(P[:, 0]), np.ptp(P[:, 1]), 1e-3)
    s = size * 0.72 / span
    q = np.stack([size / 2 + (P[:, 0] - (P[:, 0].min() + P[:, 0].max()) / 2) * s,
                  size / 2 - 6 - (P[:, 1] - (P[:, 1].min() + P[:, 1].max()) / 2) * s], 1)
    for a in range(8):
        for b in range(a + 1, 8):
            if bin(a ^ b).count("1") == 1:
                p0, p1 = q[a], q[b]
                for k in range(0, 10, 2):
                    t0, t1 = k / 10, (k + 1) / 10
                    dr.line([tuple(p0 + (p1 - p0) * t0), tuple(p0 + (p1 - p0) * t1)], fill=(240, 160, 60, 255), width=2)
    dr.rectangle([0, size - 16, size, size], fill=(40, 40, 40, 200))
    dr.text((4, size - 14), note, fill=(255, 210, 150, 255))
    img.save(path)


def render_placeholder(path, size=THUMB, note="not readable"):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    dr.rectangle([8, 8, size - 8, size - 24], outline=(130, 130, 130, 255), width=2)
    dr.line([(8, 8), (size - 8, size - 24)], fill=(130, 130, 130, 255), width=2)
    dr.line([(size - 8, 8), (8, size - 24)], fill=(130, 130, 130, 255), width=2)
    dr.text((6, size - 18), note[:22], fill=(200, 200, 200, 255))
    img.save(path)


# ---------------------------------------------------------------- glTF
def smooth_normals(V, F):
    N = np.zeros_like(V)
    fn = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    for k in range(3):
        np.add.at(N, F[:, k], fn)
    ln = np.linalg.norm(N, axis=1, keepdims=True)
    N = np.where(ln > 1e-12, N / np.maximum(ln, 1e-12), np.array([0.0, 1.0, 0.0]))
    return N


def write_glb(parts, read, path, tex_px=256):
    """glTF 2.0 binary: one mesh, one primitive per decoded block, a material per diffuse (embedded PNG, alpha MASK when the
    texture has transparent texels), double-sided, unlit-free PBR (metallic 0, rough 0.9)."""
    import io
    from PIL import Image
    bin_ = bytearray()
    views, accessors, images, textures, materials, prims = [], [], [], [], [], []
    mat_of = {}

    def view(b, target=None):
        while len(bin_) % 4:
            bin_.append(0)
        v = {"buffer": 0, "byteOffset": len(bin_), "byteLength": len(b)}
        if target:
            v["target"] = target
        bin_.extend(b)
        views.append(v)
        return len(views) - 1

    def acc(a, typ, ctype=5126, minmax=False, target=34962):
        a = np.ascontiguousarray(a)
        d = {"bufferView": view(a.tobytes(), target), "componentType": ctype, "count": int(a.shape[0]), "type": typ}
        if minmax:
            d["min"], d["max"] = a.min(0).tolist(), a.max(0).tolist()
        accessors.append(d)
        return len(accessors) - 1

    def material(part):
        p = diffuse_path(part["tex"]) if part["uv"] is not None else ""
        if p in mat_of:
            return mat_of[p]
        m = {"pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 0.9}, "doubleSided": True}
        img = None
        if p:
            d = (part.get("read") or read)(p)
            try:
                img = texture(d, tex_px) if d else None
            except Exception:  # noqa: BLE001
                img = None
        if img is not None:
            buf = io.BytesIO()
            Image.fromarray(np.clip(img * 255, 0, 255).astype(np.uint8), "RGBA").save(buf, "PNG")
            images.append({"bufferView": view(buf.getvalue()), "mimeType": "image/png"})
            textures.append({"source": len(images) - 1, "sampler": 0})
            m["pbrMetallicRoughness"]["baseColorTexture"] = {"index": len(textures) - 1}
            if img[..., 3].min() < 0.5:
                m["alphaMode"], m["alphaCutoff"] = "MASK", 0.4
        else:
            m["pbrMetallicRoughness"]["baseColorFactor"] = GREY.tolist() + [1.0]
        materials.append(m)
        mat_of[p] = len(materials) - 1
        return mat_of[p]

    for pt in parts:
        if not len(pt["F"]):
            continue
        used = np.unique(pt["F"])
        remap = np.full(len(pt["V"]), -1, np.int64)
        remap[used] = np.arange(len(used))
        V = pt["V"][used].astype(np.float32)
        F = remap[pt["F"]]
        attrs = {"POSITION": acc(V, "VEC3", minmax=True), "NORMAL": acc(smooth_normals(V.astype(np.float64), F).astype(np.float32), "VEC3")}
        if pt["uv"] is not None:
            attrs["TEXCOORD_0"] = acc(pt["uv"][used].astype(np.float32), "VEC2")
        prims.append({"attributes": attrs, "indices": acc(F.astype(np.uint32).reshape(-1), "SCALAR", 5125, target=34963),
                      "material": material(pt)})
    g = {"asset": {"version": "2.0", "generator": "jc3 model_previews.py"}, "scene": 0, "scenes": [{"nodes": [0]}],
         "nodes": [{"mesh": 0, "name": "model"}], "meshes": [{"primitives": prims}], "accessors": accessors,
         "bufferViews": views, "buffers": [{"byteLength": len(bin_)}], "materials": materials}
    if images:
        g["images"], g["textures"] = images, textures
        g["samplers"] = [{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497}]
    js = json.dumps(g, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    while len(bin_) % 4:
        bin_.append(0)
    out = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(bin_))
    out += struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(bin_), 0x004E4942) + bytes(bin_)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(out)
    os.replace(tmp, path)


# ---------------------------------------------------------------- one preview
CHILDREN_V = 2                                  # meta "children_v": 1 counted the S* structs too (stale)
DATA_CHILDREN = ("CGrapplingHookPropData",)   # besides the S* structs (SPhysicsParams, SEffects, SDCRef): data, not objects


def children_of(read, lod):
    """The vanilla prop template's sub-objects (lights, effects, other models, ...): what the prefab places besides the
    model (objects_place.find_templates' first template; S* structs and grappling data are its properties, not counted)."""
    import objects_place as op
    ts = op.find_templates(read.store, lod, limit=2)
    if not ts:
        return 0, {}
    classes = {}
    for c in ts[0][2].children:
        k = (c.get(op.CLASS) or b"?").decode("latin-1", "replace")
        if k.startswith("S") or k in DATA_CHILDREN:
            continue
        classes[k] = classes.get(k, 0) + 1
    return sum(classes.values()), classes


def is_texture(key):
    return key.lower().endswith((".dds", ".tga", ".ddsc"))


def make(read, key, glb=False, children=False, force=False):
    """Writes <hash>.png / .json (and .glb) for one key; returns the meta. Never raises: failures become status failed."""
    os.makedirs(OUT, exist_ok=True)
    png, js, gl = out_path(key, ".png"), out_path(key, ".json"), out_path(key, ".glb")
    old = None
    if os.path.exists(js) and os.path.exists(png) and not force:
        try:
            old = json.load(open(js, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            old = None
        if old and (not glb or os.path.exists(gl) or old["status"] in ("fallback", "failed", "texture")) and \
                (not children or old.get("children_v") == CHILDREN_V or old["status"] == "failed"):
            return old
    t0 = time.time()
    meta = {"key": key, "status": "failed", "reason": "", "dims": None, "bbox": None, "tris": 0, "verts": 0, "blocks": {},
            "textured": False}
    try:
        if is_texture(key):
            from PIL import Image
            d = read(re.sub(r"\.(dds|tga)$", ".ddsc", key))
            img = texture(d, 256) if d else None
            if img is None:
                raise LookupError("texture not readable (format or missing)")
            im = Image.fromarray(np.clip(img * 255, 0, 255).astype(np.uint8), "RGBA").resize((THUMB, THUMB), Image.LANCZOS)
            im.save(png)
            meta.update(status="texture", textured=True)
        else:
            if key.startswith(HOUSE):
                parts, bbox, m = building_parts(read, key[len(HOUSE):])
            elif key.startswith("chaos:"):
                parts, bbox, m = chaos_parts(read, key[len("chaos:"):])
            else:
                parts, bbox, m = model_parts(read, key)
            meta.update({k: m[k] for k in ("rbm", "blocks", "skipped", "lods", "instances") if k in m})
            meta["bbox"] = [round(float(v), 3) for v in bbox]
            meta["dims"] = [round(float(bbox[3 + i] - bbox[i]), 2) for i in range(3)]
            if parts and any(len(p["F"]) for p in parts):
                seen = above_ground(parts) if key.startswith(HOUSE) else parts
                allv = np.vstack([p["V"] for p in seen])
                meta["bbox"] = [round(float(v), 3) for v in list(allv.min(0)) + list(allv.max(0))]
                meta["dims"] = [round(float(v), 2) for v in np.ptp(allv, 0)]
                meta["tris"], meta["textured"] = render_thumb(seen, read, png)
                meta["verts"] = int(sum(len(p["V"]) for p in parts))
                meta["status"] = "partial" if m["skipped"] else "ok"
                meta["reason"] = "; ".join(m["skipped"])[:300]
                if glb:
                    write_glb(parts, read, gl)
            else:
                render_box(bbox, png)
                meta["status"] = "fallback"
                meta["reason"] = "; ".join(m["skipped"])[:300] or "no faces"
        if children and not key.startswith((HOUSE, "chaos:")) and not is_texture(key):
            meta["children"], meta["classes"] = children_of(read, key)
            meta["children_v"] = CHILDREN_V
    except Exception as e:  # noqa: BLE001
        meta["reason"] = ("%s: %s" % (type(e).__name__, e))[:300]
        try:
            render_placeholder(png)
        except Exception:  # noqa: BLE001
            pass
    if old and old.get("children_v") == CHILDREN_V and "children" not in meta:
        meta["children"], meta["classes"], meta["children_v"] = old["children"], old.get("classes", {}), CHILDREN_V
    meta["ms"] = int((time.time() - t0) * 1000)
    tmp = js + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f, separators=(",", ":"))
    os.replace(tmp, js)
    return meta


# ---------------------------------------------------------------- catalogue / batch
def catalogue_keys():
    """Every key the browser can show a preview for: catalogue models, buildings, house library units, plant species and decal textures."""
    from steps.buildings import HOUSE_LIB
    keys = []
    if os.path.exists(CATALOGUE):
        k = json.load(open(CATALOGUE, encoding="utf-8"))["kinds"]
        keys += [e["v"] for e in k.get("models", [])]
        keys += [HOUSE + e["v"] for e in k.get("building", [])]
    if os.path.exists(os.path.join(HOUSE_LIB, "index.json")):
        with open(os.path.join(HOUSE_LIB, "index.json"), encoding="utf-8") as f:
            keys += [HOUSE + u["id"] for u in json.load(f)["units"]]
    with open(os.path.join(HERE, "schema", "options", "chaos_types.json"), encoding="utf-8") as f:
        keys += ["chaos:" + o["value"] for o in json.load(f)["options"] if o.get("model")]
    for kind, prop in (("plant", "species"), ("decal", "texture")):
        p = os.path.join(HERE, "schema", "kinds", kind + ".json")
        if os.path.exists(p):
            for pr in json.load(open(p, encoding="utf-8")).get("props", []):
                if pr.get("name") == prop:
                    keys += [str(o["value"]) for o in pr.get("options", []) if o.get("value")]
    seen, out = set(), []
    for k in keys:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


_R = None


def _init(out=None):
    global _R, OUT
    if out:
        OUT = out
    _R = Reader()


def _work(arg):
    key, glb, force = arg
    m = make(_R, key, glb=glb, force=force)
    return key, m["status"], m.get("ms", 0), m.get("reason", "")


def run_many(keys, jobs, glb=False, force=False, every=0):
    """Yields (key, status, ms, reason) as they finish; jobs > 1 = a process pool (each with its own archive reader)."""
    if jobs <= 1 or len(keys) <= 2:
        _init()
        for k in keys:
            yield _work((k, glb, force))
        return
    import multiprocessing as mp
    with mp.Pool(jobs, initializer=_init, initargs=(OUT,)) as pool:
        for r in pool.imap_unordered(_work, [(k, glb, force) for k in keys], chunksize=1 if len(keys) < 200 else 4):
            yield r


def stats():
    out = {}
    if os.path.isdir(OUT):
        for fn in os.listdir(OUT):
            if fn.endswith(".json") and fn != "summary.json":
                try:
                    s = json.load(open(os.path.join(OUT, fn), encoding="utf-8"))["status"]
                except Exception:  # noqa: BLE001
                    s = "unreadable"
                out[s] = out.get(s, 0) + 1
    return out


def _arg(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


def main(argv):
    global OUT
    if not argv:
        sys.exit(__doc__)
    cmd = argv[0]
    if "--out" in argv:
        OUT = os.path.abspath(_arg(argv, "--out"))
    if cmd == "one":
        m = make(Reader(), argv[1], glb="--glb" in argv, children="--children" in argv, force="--force" in argv)
        print(json.dumps(m))
        return 0
    if cmd == "thumbs":
        keys = [ln.strip() for ln in open(_arg(argv, "--list"), encoding="utf-8") if ln.strip()]
        for key, st, ms, _ in run_many(keys, int(_arg(argv, "--jobs", "1")), glb="--glb" in argv):
            print("ready %s\t%s" % (key, st), flush=True)
        return 0
    if cmd == "batch":
        keys = catalogue_keys()
        if "--limit" in argv:
            keys = keys[:int(_arg(argv, "--limit"))]
        jobs = int(_arg(argv, "--jobs", str(max(1, min(12, (os.cpu_count() or 2) - 2)))))
        t0, n, count, times, reasons = time.time(), len(keys), {}, [], {}
        print("previews: %d keys, %d jobs -> %s" % (n, jobs, OUT), flush=True)
        for i, (key, st, ms, why) in enumerate(run_many(keys, jobs, force="--force" in argv), 1):
            count[st] = count.get(st, 0) + 1
            if ms:
                times.append(ms)
            if st in ("fallback", "failed", "partial"):
                r = re.sub(r"\d+", "N", why.split(";")[0])[:90]
                reasons[r] = reasons.get(r, 0) + 1
            if i % 100 == 0 or i == n:
                print("progress %d/%d %s %.0f s" % (i, n, " ".join("%s=%d" % kv for kv in sorted(count.items())),
                                                      time.time() - t0), flush=True)
        summ = {"keys": n, "counts": count, "seconds": round(time.time() - t0),
                "ms_median": int(np.median(times)) if times else 0, "ms_p90": int(np.percentile(times, 90)) if times else 0,
                "reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])[:25])}
        with open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(summ, f, indent=1)
        print(json.dumps(summ, indent=1))
        return 0
    if cmd == "stats":
        print(json.dumps(stats()))
        return 0
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
