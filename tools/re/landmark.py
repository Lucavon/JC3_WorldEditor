"""Landmarks (far stand-ins of whole locations, R3): exact reader/writer for the landmark model and the CLandmark objects.

Usage (from workspace/):
  python tools/re/landmark.py extract                      vanilla global/landmarks_gen.{bl,bl.toc,blo} -> build/r3/vanilla
  python tools/re/landmark.py selftest                     every landmark .rbm and the .blo rebuild byte for byte
  python tools/re/landmark.py list [regex]                 CLandmarks: name, location, world translation, object ids
  python tools/re/landmark.py show <name>                  one landmark: CLandmark fields, model header, mesh stats
  python tools/re/landmark.py stats                        lane statistics over all 700 models
  python tools/re/landmark.py build <spec.json> <out_dir> [--root DIR] [--jobs N] [--cache DIR]  replace / add / move / remove landmarks (spec: see
                                                           build()); our own locations are read from DIR (default
                                                           ..\\dropzone; the editor build passes its output dir)
                                                           copy <out_dir>/* into ..\\dropzone, live: location_reload
                                                           filter=landmarks_gen + world_reload locreset (hot-reload.md)
Generator v2 (soup + make_model, default; R3 follow-up 2026-10-19): everything the location shows before it is destroyed:
.fl.mdic shells and .nl.mdic details (id -1), visible .blo CRigidObjects / CHavokDestructionObjects (id 0, or the id of the
CChaosReward they belong to, matched by event token, so destroyed chaos objects vanish from the stand-in like vanilla's);
small / thin-and-short parts dropped; per-part LOD chosen greedily within the triangle budget; if the coarsest levels still
exceed it, QEM simplification (qem.py) down to the budget. Flat shaded. Albedo (bake_atlas, default): a 256² BC1 _dif atlas
with mips like vanilla's: box-projected charts per (bit, normal axis) piece on their mean-normal plane, sub-2 px pieces as
2x2 palette cells, each texel sampled from the closest matching point of the source triangles before QEM (plus the
dropped small parts: windows, shutters), header flag 0x8 = sRGB; vertex colour white. "atlas": false = per-face albedo
(mean of the block's diffuse at 10 barycentric points) as linear vertex colour, texture slot 0 = the vanilla dummy white.
Shared vertices (u16 indices: up to 65,535). Spec entries with "gen": 1 use generator v1 (location_soup: .fl.mdic shells
only, one common LOD level, no simplifier, vertex colour). render() draws models offline (z-buffered, the _dif sampled per
pixel) for side-by-side checks.

Bundle rules (each one found in-game 2026-10-19 by a landmark that loaded but stayed invisible, or a load that never finished):
  - .lod text ends with "-1.0" (lod_text); without it the model never draws.
  - the .bl / .toc are ordered textures -> meshes -> .lod -> .blo and load in that order: new files go at the end of their
    type group (grouped()); a .lod before its .rbm, or anything after the .blo, never shows.
  - a rewritten .bl is AAF with 32 MB blocks and no entry may straddle a block boundary (sarc_write(block=32 MB)); our SARC
    + aaf_compress rebuild the vanilla bundle's SARC byte for byte. Mode "toc" (default for edits) avoids rewriting it.
  - new model paths are fine (models/landmarks/jc3mod/<tag>/...), so replacements never reuse a vanilla path (6e).

What a landmark is (decoded 2026-10-19, docs/research/R3.md):
  global/landmarks_gen  a global location (.bl SARC + .bl.toc + top-level .blo). The .blo holds 700 CLandmark objects; the
                        .bl holds per landmark <stem>.lod (text: the _lod1.rbm path once per LOD), <stem>_lod1.rbm (one
                        Landmark render block) and <stem>_dif.ddsc (256x256 BC1 with mips, 43,832 bytes).
                        <stem> = models/landmarks/<location path below locations/>/<location basename>_landmark.
  CLandmark (.blo)      filename = <stem>.model_xml, world = mat4 (the model is in location-local space), location_key =
                        the location path; the landmark registers under GetFastHash(basename(location_key)) and is hidden
                        while that location is near/far loaded (CLandmarkManager::NotifyLandmarkLocation(Un)Loaded).
                        AAEE1EFB = u32 pairs = m_GameObjectIDs (u64); one visibility bit per id (bit i = ids[i]); an id
                        whose object is gone (destroyed chaos object) clears its bit, and the render block hides those
                        vertices. visibility_bitmask -1, auto_update 1, include_havok_destruction_objects 1.
  Landmark block        hash 0x3B630E6D: u8 version 7, SLandmarkAttribute (0x58: depth bias, gloss, reflectivity, emissive,
                        diffuse wrap, fresnel, vec4 diffuse modulator, back light, min-ToD emissive, emissive fade dist^2,
                        SPackedAttribute {i32 format 1, f32 scale, vec2 uv0 extent, vec2 uv1 extent, f32 colour extent,
                        rgba8 colour}, u32 flags), u32 n textures + (u32 len, path) each (dif, dummy_nrm, dummy_white),
                        16 B material constants, u32 nv + nv x (3 s16 snorm pos * scale, s16 w), u32 nv + nv x (2 u16 uv
                        (/32767 * uv extent), f32 colour), u32 ni + ni x u16, u32 0x89ABCDEF.
                        w (vs_landmark): high byte = index into the engine's 256-entry normal table (normal_table()), low
                        byte = visibility bit (0..63, into m_GameObjectIDs). colour: four 6-bit channels in one float,
                        frac(c * (1, 1/64, 1/4096, 1/262144)) = (r, g, b, a), linear, multiplied into the texture sample;
                        a drives the dithered fade. Vanilla: every vertex white (0x487FFFFF), albedo from the baked _dif atlas.
  Origin                Avalanche baked these offline with Simplygon (strings JCLandmark_SimplygonSettingsOverride,
                        CRigidObject_LandmarkInclusion; a .blo property 4A26A9A1 names bin/applications/simplygon...); the
                        game has no generator, only the renderer and CLandmark/CLandmarkManager.
"""
import os
import re
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import native_landmark  # noqa: E402  (source_lookup)
import pools  # noqa: E402  (OP-5: pools that fail instead of hanging, sized by free memory)
import rbm  # noqa: E402
import rtpc  # noqa: E402

WS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
VAN = os.path.join(WS, "build", "r3", "vanilla")
LANDMARK = 0x3B630E6D
END = 0x89ABCDEF
BLO_PATH = "global/landmarks_gen.blo"
BL_PATH = "global/landmarks_gen.bl"

# CLandmark property hashes
P_FILENAME, P_WORLD, P_NAME, P_NAME_HASH, P_LOCKEY = 0x32B409E0, 0x6CA6D4B9, 0xD31AB684, 0x7D3A868C, 0xAD3759BA
P_IDS, P_OBJID, P_VISIBLE, P_LOCAL = 0xAAEE1EFB, 0xCFFF8405, 0x641D73F0, 0xF71D379A
ATTR = ("depth_bias", "gloss", "reflectivity", "emissive", "diffuse_wrap", "fresnel", "mod_r", "mod_g", "mod_b", "mod_a",
        "back_light", "min_tod_emissive", "emissive_fade_sq", "format", "scale", "uv0_x", "uv0_y", "uv1_x", "uv1_y",
        "colour_extent", "colour", "flags")
ATTR_FMT = "<13fi6fIi"     # 0x58 bytes; colour = rgba8 as u32


# ---------------------------------------------------------------- model (.rbm with one Landmark block)
def parse_model(d):
    h = rbm.header(d)
    p = h["data"]
    assert h["blocks"] == 1 and struct.unpack_from("<I", d, p)[0] == LANDMARK, (h, d[p:p + 4].hex())
    p += 4
    m = {"bbox": h["bbox"], "unk": h["unk"], "version": d[p]}
    p += 1
    m["attr"] = dict(zip(ATTR, struct.unpack_from(ATTR_FMT, d, p)))
    p += 0x58
    n = struct.unpack_from("<I", d, p)[0]
    p += 4
    m["textures"] = []
    for _ in range(n):
        k = struct.unpack_from("<I", d, p)[0]
        m["textures"].append(d[p + 4:p + 4 + k].decode("latin-1"))
        p += 4 + k
    m["material"] = d[p:p + 16]
    p += 16
    nv = struct.unpack_from("<I", d, p)[0]
    m["pos"] = np.frombuffer(d, "<i2", nv * 4, p + 4).reshape(-1, 4).copy()
    p += 4 + nv * 8
    nv2 = struct.unpack_from("<I", d, p)[0]
    m["uvc"] = np.frombuffer(d, "<u4", nv2 * 2, p + 4).reshape(-1, 2).copy()     # u32 = 2 x u16 uv, f32 colour bits
    p += 4 + nv2 * 8
    ni = struct.unpack_from("<I", d, p)[0]
    m["idx"] = np.frombuffer(d, "<u2", ni, p + 4).copy()
    p += 4 + ni * 2
    assert struct.unpack_from("<I", d, p)[0] == END and p + 4 == len(d), (p, len(d))
    return m


def write_model(m):
    name = b"RBMDL"
    out = bytearray(struct.pack("<I", len(name)) + name + struct.pack("<3I", 1, 16, 0))
    out += struct.pack("<6f", *m["bbox"]) + struct.pack("<II", 1, m.get("unk", 6))
    out += struct.pack("<IB", LANDMARK, m.get("version", 7))
    out += struct.pack(ATTR_FMT, *(m["attr"][k] for k in ATTR))
    out += struct.pack("<I", len(m["textures"]))
    for t in m["textures"]:
        b = t.encode("latin-1")
        out += struct.pack("<I", len(b)) + b
    out += m["material"]
    out += struct.pack("<I", len(m["pos"])) + m["pos"].astype("<i2").tobytes()
    out += struct.pack("<I", len(m["uvc"])) + m["uvc"].astype("<u4").tobytes()
    out += struct.pack("<I", len(m["idx"])) + m["idx"].astype("<u2").tobytes()
    out += struct.pack("<I", END)
    return bytes(out)


def mesh(m):
    """-> (positions (n,3) float local, uv (n,2) float, colour bits (n,) u32, w lane (n,) u16, triangles (t,3))."""
    s = m["attr"]["scale"]
    pos = m["pos"][:, :3].astype(np.float64) / 32767.0 * s
    uv16 = m["uvc"][:, 0]
    uv = np.stack([(uv16 & 0xFFFF) / 32767.0 * m["attr"]["uv0_x"], (uv16 >> 16) / 32767.0 * m["attr"]["uv0_y"]], 1)
    return pos, uv, m["uvc"][:, 1], m["pos"][:, 3].view(np.uint16), m["idx"].reshape(-1, 3)


# ---------------------------------------------------------------- bundle (.bl SARC + .toc)
def toc_parse(t):
    p, ents = 0, []
    while p < len(t):
        n = struct.unpack_from("<I", t, p)[0]
        name = t[p + 4:p + 4 + n].split(b"\0")[0].decode("latin-1")
        off, size = struct.unpack_from("<II", t, p + 4 + n)
        p += 12 + n
        ents.append((name, off, size))
    return ents


def toc_write(ents):
    out = bytearray()
    for name, off, size in ents:
        b = name.encode("latin-1")
        out += struct.pack("<I", len(b)) + b + struct.pack("<II", off, size)
    return bytes(out)


class Vanilla:
    """The vanilla landmark set: .bl entries (SARC order), .toc, CLandmark nodes."""

    def __init__(self, folder=VAN):
        from asset_bundles import sarc_entries
        self.sarc = open(os.path.join(folder, "landmarks_gen.bl.sarc"), "rb").read()
        self.entries = [(n, self.sarc[o:o + s] if o else None, s) for n, o, s in sarc_entries(self.sarc)]
        self.files = {n: d for n, d, _ in self.entries}
        self.toc_raw = open(os.path.join(folder, "landmarks_gen.bl.toc"), "rb").read()
        self.toc = toc_parse(self.toc_raw)
        self.blo_raw = open(os.path.join(folder, "landmarks_gen.blo"), "rb").read()
        self.blo = rtpc.parse(self.blo_raw)
        self.top = {}     # top-level (patched) files the .toc points at with offset 0, if extracted
        tdir = os.path.join(folder, "top")
        if os.path.isdir(tdir):
            for name, off, _ in self.toc:
                p = os.path.join(tdir, name)
                if off == 0 and os.path.exists(p):
                    self.top[name] = open(p, "rb").read()

    def landmarks(self):
        return [n for n in self.blo.children if n.get(0x1473B179) == b"CLandmark"]

    def file(self, name):
        """Live bytes of a bundle file: the top-level copy when the .toc says offset 0, else the embedded one."""
        return self.top.get(name, self.files.get(name))


def lm_info(n):
    s = lambda h: (n.get(h) or b"").decode("latin-1")
    world = np.frombuffer(n.get(P_WORLD), "<f4").reshape(4, 4)
    ids = np.frombuffer(n.get(P_IDS) or b"\0" * 4, "<i4")
    ids = ids[1:1 + ids[0]] if len(ids) else ids
    return {"name": s(P_NAME), "filename": s(P_FILENAME), "location": s(P_LOCKEY), "world": world,
            "ids": ids.view("<i8") if len(ids) % 2 == 0 else ids, "node": n}


def stem_of(filename):
    assert filename.endswith(".model_xml"), filename
    return filename[:-len(".model_xml")]


# ---------------------------------------------------------------- vertex lanes
NORMAL_TABLE_VA = 0x142330060    # .rdata: 256 x float4, read by the landmark VS through a 1D texture (index = w >> 8)


def normal_table():
    """The engine's 256 landmark normals (spherical Fibonacci: y = (2k+1)/256 - 1, golden-angle azimuth), read from the exe."""
    exe = open(os.path.join(WS, "..", "JustCause3.exe"), "rb").read()
    pe = struct.unpack_from("<I", exe, 0x3C)[0]
    ns, opt = struct.unpack_from("<H", exe, pe + 6)[0], struct.unpack_from("<H", exe, pe + 20)[0]
    for i in range(ns):
        _, vs, va, rs, ra = struct.unpack_from("<8sIIII", exe, pe + 24 + opt + 40 * i)
        rva = NORMAL_TABLE_VA - 0x140000000
        if va <= rva < va + vs:
            t = np.frombuffer(exe, "<f4", 1024, ra + rva - va).reshape(256, 4)[:, :3].astype(np.float64)
            k = np.arange(256)
            assert np.allclose(t[:, 1], (2 * k + 1) / 256 - 1), "normal table not where expected"
            return t
    raise RuntimeError("section not found")


def srgb_to_linear(c):
    c = np.clip(np.asarray(c, np.float64), 0, 1)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c):
    c = np.clip(np.asarray(c, np.float64), 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def colour_pack(rgb, a=1.0):
    """(n,3) floats 0..1 -> f32 bit patterns the VS unpacks as frac(c * (1, 1/64, 1/4096, 1/262144)) = (r, g, b, a):
    c = A*4096 + B*64 + G + r with A, B, G 6-bit integers (vanilla white = 0x487FFFFF)."""
    rgb = np.clip(np.asarray(rgb, np.float64), 0, 1)
    q = lambda x: np.minimum(np.floor(x * 64), 63)
    c = q(np.full(len(rgb), a)) * 4096 + q(rgb[:, 2]) * 64 + q(rgb[:, 1]) + np.minimum(rgb[:, 0], 63 / 64)
    return c.astype("<f4").view("<u4")


# ---------------------------------------------------------------- source meshes (a location's static instances)
def bc1_decode(d, w, h, stride=8):
    """BC1 blocks -> (h, w, 3) float RGB. stride 16 = the colour half of BC3 blocks (always 4-colour)."""
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    raw = np.frombuffer(d, np.uint8, bw * bh * stride).reshape(-1, stride)[:, stride - 8:].copy()
    b = raw.view("<u2").reshape(-1, 4)
    bits = raw.view("<u4").reshape(-1, 2)[:, 1]

    def rgb565(c):
        c = c.astype(np.uint32)
        return np.stack([(c >> 11) & 31, (c >> 5) & 63, c & 31], 1) / np.array([31.0, 63.0, 31.0])
    c0, c1 = rgb565(b[:, 0]), rgb565(b[:, 1])
    four = (b[:, 0] > b[:, 1])[:, None] | (stride == 16)
    pal = np.stack([c0, c1, np.where(four, (2 * c0 + c1) / 3, (c0 + c1) / 2), np.where(four, (c0 + 2 * c1) / 3, 0)], 1)
    sel = (bits[:, None] >> (2 * np.arange(16))) & 3
    px = np.take_along_axis(pal, sel[:, :, None].repeat(3, 2), 1).reshape(bh, bw, 4, 4, 3)
    return px.transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 3)[:h, :w]


def texture_mips(data, target=None):
    """Inline mips of a BC1 / BC3 .ddsc -> [(h, w, 3) sRGB float], largest first (vanilla keeps 256 px and below inline,
    the rest in the .hmddsc); [] for other formats. target: only the largest mip <= target px wide (decoding is the cost)."""
    import avtx
    t = avtx.parse(data)
    stride = {71: 8, 72: 8, 77: 16, 78: 16}.get(t["fmt"])
    if stride is None:
        return []
    out, p = [], 0x80
    for lvl in range(t["mips"] - t["inline_mips"], t["mips"]):
        w, h = max(1, t["width"] >> lvl), max(1, t["height"] >> lvl)
        size = max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * stride
        if target is None or (w <= target and not out):
            out.append(bc1_decode(data[p:p + size], w, h, stride))
        p += size
    return out


def texture_level(read, path, want, max_px=1024):
    """The mip of a BC1 / BC3 texture whose width is closest (log2) to `want` px, <= max_px -> (h, w, 3) sRGB float, or
    None. Mips above the inline ones come from the sibling .hmddsc (vanilla: 512, 1024, 2048 px, one element each,
    `external` 1, offset into the .hmddsc); falls back to the largest inline mip if the .hmddsc is missing."""
    import avtx
    data = read(path)
    if not data:
        return None
    t = avtx.parse(data)
    stride = {71: 8, 72: 8, 77: 16, 78: 16}.get(t["fmt"])
    if stride is None:
        return None
    first = t["mips"] - t["inline_mips"]
    dims = [(max(1, t["width"] >> l), max(1, t["height"] >> l)) for l in range(t["mips"])]
    size = lambda l: max(1, (dims[l][0] + 3) // 4) * max(1, (dims[l][1] + 3) // 4) * stride
    ok = [l for l in range(t["mips"]) if dims[l][0] <= max_px]
    lvl = min(ok, key=lambda l: (abs(np.log2(dims[l][0]) - np.log2(max(want, 1))), l))
    if lvl < first:
        ext = {e[1]: e[0] for e in t["elements"] if e[1] and e[4]}         # size -> offset in the .hmddsc
        try:
            hm = read(path[:-len(".ddsc")] + ".hmddsc") if size(lvl) in ext else None
        except Exception:
            hm = None
        if hm and len(hm) >= ext[size(lvl)] + size(lvl):
            o = ext[size(lvl)]
            return bc1_decode(hm[o:o + size(lvl)], dims[lvl][0], dims[lvl][1], stride)
        lvl = first
    p = 0x80 + sum(size(l) for l in range(first, lvl))
    return bc1_decode(data[p:p + size(lvl)], dims[lvl][0], dims[lvl][1], stride)


def texture_small(data, target=64):
    """Largest inline mip of a BC1 / BC3 .ddsc that is <= target px wide -> (h, w, 3), or None."""
    m = texture_mips(data, target)
    return m[0] if m else None


class DzStore:
    """Store that reads ../dropzone first (our own locations live only there), then the vanilla catalogue."""

    def __init__(self, store, root=os.path.join(WS, "..", "dropzone")):
        self.store, self.root = store, root

    def read(self, path):
        p = os.path.join(self.root, path)
        if os.path.isfile(p):
            return "dropzone", {}, open(p, "rb").read()
        return self.store.read(path)


class Source:
    """File reader for one vanilla location: its own .nl/.fl entries first, then the catalogue (memoised)."""

    def __init__(self, store, loc_path):
        from location_clone import Location
        self.store, self.loc = store, Location(store, loc_path)
        self.own, self.memo = {}, {}
        for ext in (".nl", ".fl"):
            for n, d, _ in self.loc.b[ext]:
                if d is not None:
                    self.own.setdefault(n, d)

    def read(self, p):
        if p in self.own:
            return self.own[p]
        if p not in self.memo:
            self.memo[p] = self.store.read(p)[2]
        return self.memo[p]


BARY = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [.5, .5, 0], [0, .5, .5], [.5, 0, .5], [1 / 3, 1 / 3, 1 / 3],
                 [2 / 3, 1 / 6, 1 / 6], [1 / 6, 2 / 3, 1 / 6], [1 / 6, 1 / 6, 2 / 3]])


def model_lods(src, lod, colour_mip=16):
    """[(V, F, face colour (m, 3), corner uv (m, 3, 2), diffuse path per face (m,) object, corner normals (m, 3, 3))] per
    LOD level of a model (normals: the packed float at byte 8 of each 20-byte vertdata record, x/y/z = frac(f / 1, 256,
    65536) * 2 - 1, as RBM-Importer);
    GeneralMK3 blocks only (others skipped). Face colour = mean of the block's diffuse (texture slot 0) at 10 barycentric
    points, from the largest inline mip <= colour_mip px. The uv / path lanes feed the atlas bake (bake_atlas)."""
    lines = [ln.strip() for ln in src.read(lod).decode("latin-1").splitlines() if ln.strip().endswith(".rbm")]
    out, tex = [], {}
    for ln in lines:
        d = src.read(ln)
        Vs, Fs, Cs, Us, Ts, Ns, base = [], [], [], [], [], [], 0
        if d is not None:
            _, bl, _ = rbm.blocks(d)
            for t, f, _ in bl:
                if f is None:
                    continue
                V = np.frombuffer(f["positions"], "<i2").reshape(f["nv"], f["pos_stride"] // 2)[:, :3] / 32767.0 * f["scale"]
                F = np.frombuffer(f["indices"], "<u2").astype(np.int64).reshape(-1, 3)
                uv = np.frombuffer(f["vertdata"], "<i2").reshape(f["nv2"], 10)[:, :2] / 32767.0 * np.array(f["uv_ext"][:2])
                nf = np.abs(np.frombuffer(f["vertdata"], "<f4").reshape(f["nv2"], 5)[:, 2].astype(np.float64))
                N = np.stack([np.mod(nf, 1), np.mod(nf / 256, 1), np.mod(nf / 65536, 1)], 1) * 2 - 1
                N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-9)
                tp = f["textures"][0].decode("latin-1") if f["textures"] else ""
                if tp not in tex:
                    td = src.read(tp) if tp else None
                    tex[tp] = texture_small(td, colour_mip) if td else None
                img = tex[tp]
                if img is None or not len(F):
                    C = np.full((len(F), 3), 0.5)
                else:
                    h, w = img.shape[:2]
                    # face average: 10 barycentric points (corners, edge midpoints, inner points) on a small mip, so a
                    # facade face gets the wall's overall tone, not whichever window or wall texel its corners hit
                    pts = np.einsum("kj,mjc->mkc", BARY, uv[F]) % 1.0
                    px = img[(pts[..., 1] * h).astype(int) % h, (pts[..., 0] * w).astype(int) % w]
                    C = px.mean(1)
                Vs.append(V), Fs.append(F + base), Cs.append(C), Us.append(uv[F])
                Ts.append(np.full(len(F), tp if img is not None else "", object)), Ns.append(N[F])
                base += len(V)
        out.append((np.vstack(Vs) if Vs else np.zeros((0, 3)), np.vstack(Fs) if Fs else np.zeros((0, 3), int),
                    np.vstack(Cs) if Cs else np.zeros((0, 3)), np.concatenate(Us) if Us else np.zeros((0, 3, 2)),
                    np.concatenate(Ts) if Ts else np.zeros(0, object), np.concatenate(Ns) if Ns else np.zeros((0, 3, 3))))
    return out


def location_soup(store, loc_path, budget=4000, bundles=(".fl",), lod=None):
    """Triangles of a location's static instances (MDIC of the given bundles) in location-local space, at the finest
    common LOD level whose total stays within budget (or the given level). -> (V, F, face colour, origin, level, stats)."""
    from location_clone import mdic_parse, pfic_parse
    src = Source(store, loc_path)
    pc = src.loc.get(".nl", ".pfic")
    origin = np.asarray(pfic_parse(pc)["origin"], np.float64).reshape(-1)[-4:-1] if pc else None
    inst, cache = [], {}
    for ext in bundles:
        d = src.loc.get(ext, ext + ".mdic")
        if not d:
            continue
        m = mdic_parse(d)
        for i, mi in enumerate(m["idx"]):
            name = m["names"][mi]
            if name not in cache:
                cache[name] = model_lods(src, name)
            inst.append((m["mats"][i].astype(np.float64), cache[name]))
    if origin is None:
        origin = np.mean([M[3, :3] for M, _ in inst], 0) if inst else np.zeros(3)
    pick = lambda lods, k: lods[min(k, len(lods) - 1)][:3] if lods else (np.zeros((0, 3)), np.zeros((0, 3), int), np.zeros((0, 3)))
    levels = [lod] if lod is not None else range(8)
    for k in levels:
        n = sum(len(pick(l, k)[1]) for _, l in inst)
        if lod is not None or n <= budget or k == 7:
            break
    Vs, Fs, Cs, base = [], [], [], 0
    for M, lods in inst:
        V, F, C = pick(lods, k)
        if not len(F):
            continue
        W = V @ M[:3, :3] + M[3, :3] - origin                              # rows = basis vectors, row 3 = translation
        Vs.append(W), Fs.append(F + base), Cs.append(C)
        base += len(W)
    stats = {"instances": len(inst), "models": len(cache), "level": k, "tris": base and sum(len(f) for f in Fs)}
    return np.vstack(Vs), np.vstack(Fs), np.vstack(Cs), origin, k, stats


# ---------------------------------------------------------------- generator v2: every visible part, per-part LOD, QEM
# CRigidObject / CHavokDestructionObject properties (names from hashdict.tsv)
B_CLASS, B_MODEL, B_VISIBLE, B_DEBRIS = 0x1473B179, 0xDC519646, 0x641D73F0, 0x07DCDDE1
_LOD_NAMES = None


def lod_names():
    """hashlittle(path) -> .lod path for every .lod named in any bundle (CRigidObject.filename and
    CHavokDestructionObject.model_filename are such hashes). Cached in build/r3/lod_names.tsv (made once from assets.db)."""
    global _LOD_NAMES
    if _LOD_NAMES is None:
        p = os.path.join(WS, "build", "r3", "lod_names.tsv")
        if not os.path.exists(p):
            import sqlite3
            from location_clone import DB
            rows = sqlite3.connect(DB).execute("SELECT DISTINCT name_hash, name FROM bentry WHERE name LIKE '%.lod'")
            with open(p, "w") as f:
                for h, n in rows:
                    f.write("%d\t%s\n" % (h, n))
        _LOD_NAMES = {}
        for ln in open(p):
            h, n = ln.rstrip("\n").split("\t")
            _LOD_NAMES[int(h)] = n
    return _LOD_NAMES


def game_id(oid):
    """RTPC objectid (u32 a, u32 b) -> the u64 a CLandmark stores in m_GameObjectIDs (same packing as the road graph,
    roads_clone.graph_id; checked: every vanilla landmark id other than 0 / -1 is a CChaosReward of its location)."""
    a, b = struct.unpack("<II", oid)
    return (a & 0xFFFF) << 48 | (a >> 16) << 32 | (b & 0xFFFF) << 16


def _tokens(v):
    n = struct.unpack_from("<I", v)[0]
    return [v[4 + 8 * j:12 + 8 * j] for j in range(n)]


def blo_parts(src, loc_path):
    """Model objects of a location's .blo that are there before anything is destroyed -> ([(lod path, world 4x4, reward
    game id or 0)], sorted reward ids, skip counts).
    Kept: CRigidObject (filename) and CHavokDestructionObject (model_filename) with visible != 0 and debris == 0; a hidden
    object's subtree is skipped (destroyed states and debris are hidden until an event shows them). Nested nodes' world is
    relative to the parent. Chaos link: a CChaosReward is the m_GameObjectIDs entry of a destructible (vanilla, all 700
    landmarks); the object belongs to the reward it shares an event token with (hideonevent / destroyed events), tokens
    that several rewards share are ignored; children inherit the parent's reward. Checked on radar_01_chaos: 954 of 980
    visible chaos objects match exactly one reward."""
    from asset_catalog import hashlittle
    import collections
    d = src.loc.get(".nl", ".blo") or src.loc.get(".fl", ".blo") or src.read(loc_path + ".blo")
    if not d:
        return [], [], {}
    root = rtpc.parse(d)
    names = dict(lod_names())
    for ext in (".nl", ".fl"):
        for n, _, _ in src.loc.b[ext]:
            if n.endswith(".lod"):
                names[hashlittle(n.encode("latin-1"))] = n
    tok_rew, rewards = collections.defaultdict(set), []
    for c in root.children:
        if c.get(B_CLASS) == b"CChaosReward" and c.get(P_OBJID):
            g = game_id(c.get(P_OBJID))
            rewards.append(g)
            for k, t, v in c.props:
                if t == 14:
                    for tk in _tokens(v):
                        tok_rew[tk].add(g)
    own = {tk: next(iter(r)) for tk, r in tok_rew.items() if len(r) == 1}
    parts, skipped = [], collections.Counter()
    i32 = lambda n, h, dflt: struct.unpack("<i", n.get(h))[0] if n.get(h) is not None else dflt

    def walk(n, W, key, depth):
        w = n.get(P_WORLD)
        if w is not None and len(w) == 64:
            L = np.frombuffer(w, "<f4").reshape(4, 4).astype(np.float64)
            W = L if depth == 1 else L @ W
        cls = n.get(B_CLASS)
        if cls in (b"CRigidObject", b"CHavokDestructionObject"):
            if not i32(n, B_VISIBLE, 1) or i32(n, B_DEBRIS, 0):
                skipped["hidden/debris"] += 1
                return
            hits = {own[tk] for k, t, v in n.props if t == 14 for tk in _tokens(v) if tk in own}
            if len(hits) == 1:
                key = hits.pop()
            fh = n.get(P_FILENAME if cls == b"CRigidObject" else B_MODEL)
            if fh is not None and len(fh) == 4:
                h = struct.unpack("<I", fh)[0]
                if h in names:
                    parts.append((names[h], W, key))
                else:
                    skipped["model name unknown"] += 1
        for c in n.children:
            walk(c, W, key, depth + 1)

    for c in root.children:
        walk(c, np.eye(4), 0, 1)
    return parts, sorted(set(rewards)), skipped


def soup(store, loc_path, budget=4000, sources=("fl", "nl", "blo"), min_size=1.5, lod=None, finest=0, max_rewards=62,
         bake_lod="drawn", lattice=1.0, keep_frames=0.0):
    """Generator v2: triangles of everything a location shows before it is destroyed, in location-local space.
    sources: "fl" = .fl.mdic shells, "nl" = .nl.mdic details (both visibility id -1: hidden while the far bundle draws
    them), "blo" = .blo models (id 0, or their CChaosReward's id: hidden once destroyed). Parts whose second-largest
    extent is below min_size m are dropped unless their longest is >= 6 x min_size (1 px is ~1.7 m at 1.6 km: fence beams,
    cables, small props go; masts, gantries and lattice towers stay). LOD per part:
    start at the level with the fewest triangles, then refine greedily where it buys the most (estimated error
    bbox diagonal / sqrt(tris), per added triangle) while the total stays within budget; never finer than `finest`;
    `lod` forces one level for all (v1 behaviour). If the coarsest levels alone exceed the budget, the soup
    is QEM-simplified (qem.py) to it, parts with different ids never merged.
    -> dict V, F, C (face colour), bits (face -> index into ids), ids (m_GameObjectIDs: 0, rewards..., -1), origin, stats,
    bake (the source the atlas is baked from, with corner uv and diffuse; bake_atlas()): every part including the dropped
    small ones, at the level drawn ("drawn", default: the triangles before QEM, small parts at their cheapest level; the far
    LODs' *_proxy_dif atlases carry Avalanche's baked windows and dirt) or at its most detailed level ("finest": crisper
    windows on the farm, but recessed windows lose to the wall plane and the walls go flat; fishing village worse)."""
    import heapq
    import collections
    from location_clone import mdic_parse, pfic_parse
    src = Source(store, loc_path)
    pc = src.loc.get(".nl", ".pfic")
    origin = np.asarray(pfic_parse(pc)["origin"], np.float64).reshape(-1)[-4:-1] if pc else None
    parts, rewards, skipped = [], [], {}
    for ext in (".fl", ".nl"):
        if ext[1:] not in sources:
            continue
        d = src.loc.get(ext, ext + ".mdic")
        if d:
            m = mdic_parse(d)
            parts += [(m["names"][mi], m["mats"][i].astype(np.float64), -1, ext + ".mdic") for i, mi in enumerate(m["idx"])]
    if "blo" in sources:
        bp, rewards, skipped = blo_parts(src, loc_path)
        parts += [(p, M, k, ".blo") for p, M, k in bp]
    if origin is None:
        origin = np.mean([M[3, :3] for _, M, _, _ in parts], 0) if parts else np.zeros(3)
    rewards = rewards[:max_rewards]
    ids = [0] + rewards + [-1]
    bit_of = {g: i for i, g in enumerate(ids)}
    cache, items, dropped, small = {}, [], 0, []
    for path, M, key, kind in parts:
        if path not in cache:
            try:
                cache[path] = [l for l in model_lods(src, path) if len(l[1])]
            except Exception:                   # unreadable model (missing file, unknown block layout)
                cache[path] = []
        lods = cache[path]
        if not lods:
            continue
        V = lods[-1][0] @ M[:3, :3]
        ext = np.sort(V.max(0) - V.min(0))[::-1]
        if ext[1] < min_size and ext[0] < 6 * min_size:   # small, or thin and short (fence beams, cables): sub-pixel
            dropped += 1                        # not drawn, but still a bake source: windows, shutters, doors on the walls
            pick = max if bake_lod == "finest" else min
            small.append((pick(lods, key=lambda l: len(l[1])), M, bit_of.get(key, 0)))
            continue
        if lod is None:                         # refinement path: fewest triangles first (a few .lod lists are not sorted)
            seq = sorted(range(max(finest, 0), len(lods)) or [len(lods) - 1], key=lambda k: (len(lods[k][1]), -k))
        else:
            seq = [min(lod, len(lods) - 1)]
        items.append({"path": path, "lods": [lods[k] for k in seq], "lvls": seq, "M": M, "bit": bit_of.get(key, 0), "kind": kind,
                      "thin": bool(ext[1] < min_size),        # kept only for its length: pipe, pole, cable
                      "size": float(np.linalg.norm(ext)), "at": 0})
    tri = lambda it, k: len(it["lods"][k][1])
    total = sum(tri(it, 0) for it in items)
    err = lambda it, k: it["size"] / np.sqrt(max(tri(it, k), 1))
    heap = []

    def push(j):
        it = items[j]
        k = it["at"]
        if k + 1 < len(it["lods"]):
            dt = tri(it, k + 1) - tri(it, k)
            heapq.heappush(heap, (-(err(it, k) - err(it, k + 1)) / max(dt, 1), j, dt))
    for j in range(len(items)):
        push(j)
    while heap:
        _, j, dt = heapq.heappop(heap)
        if total + dt > budget:
            continue                            # this part stays; cheaper upgrades of others may still fit
        items[j]["at"] += 1
        total += dt
        push(j)
    # lattice frames (mast segments, gantries, water-tower legs: >= 5 m long, surface < 35 % of the bbox surface): vanilla's
    # Simplygon bake keeps them as thin solid geometry; QEM collapses them first. They are kept out of the QEM and added back
    # whole; a module repeated >= 20 times (252 mast segments) is thinned to one per 0.6 x its length.
    def frame(it):
        V = it["lods"][it["at"]][0] @ it["M"][:3, :3]
        F = it["lods"][it["at"]][1]
        e = np.sort(np.ptp(V, axis=0))[::-1]
        t = V[F]
        a = 0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum()
        lattice_like = e[0] >= 5.0 and e[1] >= min_size and a < keep_frames * 2 * (e[0] * e[1] + e[0] * e[2] + e[1] * e[2])
        pole = e[0] >= 8.0 and 0.8 <= e[1] <= 0.12 * e[0]    # long poles (gantry posts); thinner = cables, downpipes (dropped)
        return len(F) <= 400 and (lattice_like and len(F) <= 200 or pole), e[0] / len(F) * (6 if pole else 1)
    if keep_frames > 0 and sum(tri(it, it["at"]) for it in items) > budget:     # only when the QEM will run
        count = collections.Counter(it["path"] for it in items)
        kept_at = collections.defaultdict(list)
        keep_items = []
        for it in items:
            ok, e0 = frame(it)
            it["frame"] = ok
            if ok and count[it["path"]] >= 20:
                c = it["M"][3, :3]
                if any(np.linalg.norm(c - q) < 0.6 * e0 for q in kept_at[it["path"]]):
                    small.append((it["lods"][0], it["M"], it["bit"]))     # thinned out: still a bake source
                    dropped += 1
                    continue
                kept_at[it["path"]].append(c)
            keep_items.append(it)
        items = keep_items
        cap, used_t = 0.5 * budget, 0           # frames may not exceed half the budget: cheapest length per triangle first (poles x 6)
        for it in sorted((i for i in items if i["frame"]), key=lambda i: -frame(i)[1]):
            n = len(it["lods"][it["at"]][1])
            if used_t + n > cap:
                it["frame"] = False             # back to the QEM
            else:
                used_t += n
        if os.environ.get("LM_DEBUG"):
            fc = collections.Counter()
            for it in items:
                if it["frame"]:
                    fc[it["path"].split("/")[-1]] += len(it["lods"][it["at"]][1])
            print("frame tris by model:", fc.most_common(14))
    # ground under thin parts: downpipes (gutter_addon_vert_30m) and cables run 6-23 m into the terrain, which hides them;
    # the landmark has no terrain, so they hung below the farm (vanilla's bake drops them). Ground = lowest point of the
    # solid parts within 3 m (else 10 m); thin parts are clamped to it (vertices raised, so a pipe ends at the ground).
    solid = [(it["lods"][0][0] @ it["M"][:3, :3] + it["M"][3, :3] - origin) for it in items if not it["thin"]]
    gpts = np.vstack(solid) if solid else np.zeros((0, 3))

    def ground_clamp(W):
        if not len(gpts):
            return W
        W = W.copy()
        for r in (3.0, 10.0):
            d2 = ((W[:, None, [0, 2]] - gpts[None, :, [0, 2]]) ** 2).sum(2) if len(W) * len(gpts) < 4e7 else None
            if d2 is None:                      # large: per vertex
                g = np.array([gpts[((gpts[:, [0, 2]] - w[[0, 2]]) ** 2).sum(1) <= r * r, 1].min(initial=np.inf) for w in W])
            else:
                g = np.where(d2 <= r * r, gpts[None, :, 1], np.inf).min(1)
            ok = np.isfinite(g)
            if ok.any():
                W[ok, 1] = np.maximum(W[ok, 1], g[ok])
                return W
        return W
    Vs, Fs, Cs, Bs, Ws, Ks, base = [], [], [], [], [], [], 0
    sT, sU, sC, sB, sP, sN = [], [], [], [], [], []   # bake source: triangles before QEM (+ small parts), uv, texture, normals
    for it in items:
        V, F, C, U, T, N = it["lods"][it["at"]]
        Vs.append(V @ it["M"][:3, :3] + it["M"][3, :3] - origin)     # rows = basis vectors, row 3 = translation
        if it["thin"]:
            Vs[-1] = ground_clamp(Vs[-1])
        Fs.append(F + base), Cs.append(C), Bs.append(np.full(len(F), it["bit"]))
        # QEM weight: a part whose surface is far smaller than the footprint it covers (a mast's thin frame, a gantry, a
        # water-tower leg) has tiny quadrics and was collapsed first, so lattice vanished (radar_01_chaos). Weight =
        # footprint (two longest extents) / surface area, 1..`lattice`, for parts of >= 3 m only.
        W = Vs[-1]
        ext = np.sort(np.ptp(W, axis=0))[::-1]
        area = 0.5 * np.linalg.norm(np.cross(W[F[:, 1]] - W[F[:, 0]], W[F[:, 2]] - W[F[:, 0]]), axis=1).sum()
        wt = 1.0 if ext[0] < 3.0 or lattice <= 1 else float(np.clip(ext[0] * ext[1] / max(area, 1e-6), 1.0, lattice))
        Ws.append(np.full(len(F), wt))
        Ks.append(np.full(len(F), bool(it.get("frame"))))
        base += len(V)
        if bake_lod == "finest":                # the most detailed level of this part (seq is sorted by triangles)
            V, F, C, U, T, N = it["lods"][-1]
            sT.append((V @ it["M"][:3, :3] + it["M"][3, :3] - origin)[F])
        else:
            sT.append(Vs[-1][F])
        sU.append(U), sC.append(C), sB.append(np.full(len(F), it["bit"])), sP.append(T), sN.append(N @ it["M"][:3, :3])
    for (V, F, C, U, T, N), M, bit in small:
        sT.append((V @ M[:3, :3] + M[3, :3] - origin)[F]), sU.append(U), sC.append(C), sB.append(np.full(len(F), bit))
        sP.append(T), sN.append(N @ M[:3, :3])
    if not items:
        raise NothingToDraw("%s: nothing to draw (sources %s)" % (loc_path, sources))
    V, F, C, B, FW, KF = np.vstack(Vs), np.vstack(Fs), np.vstack(Cs), np.concatenate(Bs), np.concatenate(Ws), np.concatenate(Ks)
    paths = np.concatenate(sP)
    tex, tidx = np.unique(paths.astype(str), return_inverse=True)
    sN = np.concatenate(sN)
    sN /= np.maximum(np.linalg.norm(sN, axis=2, keepdims=True), 1e-9)
    bake = {"T": np.concatenate(sT), "UV": np.concatenate(sU), "C": np.concatenate(sC), "bits": np.concatenate(sB), "N": sN,
            "tex": [t for t in tex], "tidx": np.where(tex[tidx] == "", -1, tidx), "read": src.read}
    import collections
    stats = {"parts": len(parts), "drawn": len(items), "small": dropped, "models": len(cache),
             "by_kind": dict(collections.Counter(it["kind"] for it in items)), "rewards": len(rewards),
             "levels": dict(collections.Counter(it["lvls"][it["at"]] for it in items)), "tris": len(F), "skipped": dict(skipped)}
    if len(F) > budget:
        import qem
        nk = int(KF.sum())
        stats["frames"] = nk
        hold = np.flatnonzero(KF)                 # lattice frames: out of the QEM, back in whole afterwards
        rest = np.flatnonzero(~KF)
        target = max(budget - nk, budget // 3)
        V2, F2 = qem.weld(V, F[rest], groups=B[rest])
        V2, F2, kept = qem.simplify(V2, F2, target, groups=B[rest], face_weight=FW[rest])
        k0 = np.unique(F[hold]) if nk else np.zeros(0, np.int64)
        remap = np.full(len(V), -1, np.int64)
        remap[k0] = len(V2) + np.arange(len(k0))
        V, F = np.vstack([V2, V[k0]]), np.vstack([F2, remap[F[hold]]])
        C, B = np.vstack([C[rest][kept], C[hold]]), np.concatenate([B[rest][kept], B[hold]])
        stats["qem"] = "%d -> %d (+%d frame tris)" % (stats["tris"], len(F2), nk)
    used = np.unique(B)
    stats["tris_per_bit"] = {int(b): int((B == b).sum()) for b in used}
    return {"V": V, "F": F, "C": C, "bits": B, "ids": ids, "origin": origin, "stats": stats, "bake": bake}


# ---------------------------------------------------------------- atlas bake: a 256² _dif like vanilla's, vertex colour white
ATLAS = 1024      # as vanilla: 1024² _dif, mips 256..1 inline in the .ddsc, 512 + 1024 in the sibling .hmddsc


def charts(V, F, bits, size=ATLAS, gutter=1, fill=0.8, tiny=2.0):
    """UV charts by box projection: faces grouped by (visibility bit, dominant normal axis +-X/Y/Z), split into connected
    pieces (shared corner positions), each projected onto the plane of its mean normal and turned to its smallest
    bounding rectangle; pieces larger than half the atlas (at the
    estimated density) are cut on a grid. Packed into size² (shelf packing, 90 deg turns, `gutter` px around each chart)
    at the largest uniform density that fits (binary search). Charts below `tiny` px in both directions (most of a
    location's triangles are small details) get no chart: they are left for a palette strip of 2x2 cells at the bottom
    (one flat colour each, placed by bake_atlas). Mirroring and turns do not matter: texels are baked from 3D positions.
    -> (uv (m, 3, 2) in 0..1 (zero for palette faces), texels per metre, chart count, [face index array per palette
    chart], first palette row)."""
    V, F = np.asarray(V, np.float64), np.asarray(F, np.int64)
    m = len(F)
    T = V[F]
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    ax = np.abs(n).argmax(1)
    label = np.asarray(bits, np.int64) * 6 + ax * 2 + (n[np.arange(m), ax] < 0)
    _, vid = np.unique(np.round(V / 0.01).astype(np.int64), axis=0, return_inverse=True)
    FV = vid.reshape(-1)[F]
    parent = list(range(m))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    seen = {}
    for f in range(m):
        for v in FV[f]:
            g = seen.setdefault((int(label[f]), int(v)), f)
            if g != f:
                ra, rb = find(f), find(g)
                if ra != rb:
                    parent[ra] = rb
    comp = np.unique(np.array([find(f) for f in range(m)]), return_inverse=True)[1].reshape(-1)
    # each piece is projected onto the plane of its area-weighted mean normal (a wall of a building that is not aligned
    # with the world axes keeps its full size) and turned to its smallest bounding rectangle (3 degree steps)
    nc = comp.max() + 1
    mn = np.zeros((nc, 3))
    np.add.at(mn, comp, n)
    axn = np.zeros((m, 3))
    axn[np.arange(m), ax] = np.where(n[np.arange(m), ax] < 0, -1.0, 1.0)
    fb = np.zeros((nc, 3))
    fb[comp] = axn
    ln = np.linalg.norm(mn, axis=1, keepdims=True)
    mn = np.where(ln > 1e-9, mn / np.maximum(ln, 1e-12), fb)
    helper = np.where(np.abs(mn[:, 1:2]) > 0.9, [[1.0, 0, 0]], [[0, 1.0, 0]])
    e1 = np.cross(helper, mn)
    e1 /= np.linalg.norm(e1, axis=1, keepdims=True)
    e2 = np.cross(mn, e1)
    P2 = np.stack([np.einsum("mkc,mc->mk", T, e1[comp]), np.einsum("mkc,mc->mk", T, e2[comp])], -1)   # (m, 3, 2) m
    th = np.radians(np.arange(0, 90, 3))
    cs, sn = np.cos(th), np.sin(th)
    x = P2[..., 0, None] * cs - P2[..., 1, None] * sn                    # (m, 3, angles)
    y = P2[..., 0, None] * sn + P2[..., 1, None] * cs
    box = []
    for z in (x, y):
        lo_, hi_ = np.full((nc, len(th)), np.inf), np.full((nc, len(th)), -np.inf)
        np.minimum.at(lo_, comp, z.min(1))
        np.maximum.at(hi_, comp, z.max(1))
        box.append(hi_ - lo_)
    best_a = (box[0] * box[1]).argmin(1)[comp]
    c, s_ = cs[best_a][:, None], sn[best_a][:, None]
    P2 = np.stack([P2[..., 0] * c - P2[..., 1] * s_, P2[..., 0] * s_ + P2[..., 1] * c], -1)

    def bounds(cid):
        u, inv = np.unique(cid, return_inverse=True)
        inv = inv.reshape(-1)
        lo = np.full((len(u), 2), np.inf)
        hi = np.full((len(u), 2), -np.inf)
        np.minimum.at(lo, inv, P2.min(1))
        np.maximum.at(hi, inv, P2.max(1))
        return inv, lo, hi
    inv, lo, hi = bounds(comp)
    ext = hi - lo
    s0 = np.sqrt(fill * size * size / max(np.prod(np.maximum(ext, 0.01), 1).sum(), 1e-6))
    lmax = 0.5 * size / s0
    big = (ext > lmax).any(1)[inv]
    if big.any():                                                       # cut oversized charts on an lmax grid
        cell = np.floor(P2.mean(1) / lmax).astype(np.int64)
        key = np.where(big[:, None], cell, -(1 << 40))
        _, inv = np.unique(np.column_stack([inv, key]), axis=0, return_inverse=True)
        inv, lo, hi = bounds(inv.reshape(-1))
        ext = hi - lo

    def pack(s):
        small = (ext * s).max(1) < tiny
        top = size - 2 * -(-2 * int(small.sum()) // size)                  # palette rows: size / 2 cells of 2x2 per row
        w = np.ceil(np.maximum(ext * s, 1)).astype(int) + 2 * gutter
        turn = w[:, 1] > w[:, 0]
        w[turn] = w[turn][:, ::-1]
        order = np.argsort(-w[:, 1], kind="stable")
        at = np.zeros((len(w), 2), int)
        x = y = row = 0
        for c in order:
            if small[c]:
                continue
            if w[c, 0] > size:
                return None
            if x + w[c, 0] > size:
                x, y, row = 0, y + row, 0
            at[c] = x, y
            x += w[c, 0]
            row = max(row, w[c, 1])
        return (at, turn, small, top) if y + row <= top else None
    a, b = 0.0, s0 * 4
    best = None
    for _ in range(30):
        s = (a + b) / 2
        r = pack(s)
        if r is None:
            b = s
        else:
            a, best = s, (s, r)
    assert best is not None, "charts do not fit even at the lowest density (%d charts)" % len(lo)
    s, (at, turn, small, top) = best
    L = (P2 - lo[inv][:, None, :]) * s
    L = np.where(turn[inv][:, None, None], L[..., ::-1], L)
    uv = (L + gutter + at[inv][:, None, :]) / size
    uv[small[inv]] = 0
    pal = [np.nonzero(inv == c)[0] for c in np.nonzero(small)[0]]
    return uv, s, len(lo), pal, top


def _bary(q, a, b, c):
    ab, ac, aq = b - a, c - a, q - a
    d00, d01, d11 = (ab * ab).sum(-1), (ab * ac).sum(-1), (ac * ac).sum(-1)
    d20, d21 = (aq * ab).sum(-1), (aq * ac).sum(-1)
    den = d00 * d11 - d01 * d01
    den = np.where(np.abs(den) > 1e-18, den, 1e-18)
    v = np.clip((d11 * d20 - d01 * d21) / den, 0, 1)
    w = np.clip((d00 * d21 - d01 * d20) / den, 0, 1 - v)
    return np.stack([1 - v - w, v, w], -1)


def source_lookup(P, N, B, src, radius=(1.0, 3.0, 10.0), w_normal=3.0, w_bit=2.0):
    """For each sample point P (n, 3) with normal N and visibility bit B: the source triangle that minimises distance +
    w_normal x (1 - cos normal angle) + w_bit x (other bit) within `radius` (a uniform grid; a second, wider pass for
    what the first leaves) -> (triangle index or -1, closest point (n, 3)). The search is native_landmark.lookup."""
    T = src["T"]
    tn = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    tn /= np.maximum(np.linalg.norm(tn, axis=1, keepdims=True), 1e-12)
    return native_landmark.lookup(P, N, B, T, tn, src["bits"], radius, w_normal, w_bit)


def _zmax_raster(X, Y, Z, F, W, H, chunk=4_000_000):
    """Highest Z per pixel of triangles F over vertices (X, Y in pixels, Z height) -> (H, W) map, -inf where empty.
    Vectorised: every triangle's bounding-box pixels are enumerated at once (in chunks), tested barycentrically."""
    zmap = np.full(H * W, -np.inf)
    T = np.stack([X[F], Y[F], Z[F]], -1)                                 # (m, 3, 3)
    lo = np.clip(np.floor(T[:, :, :2].min(1)).astype(np.int64), 0, [W - 1, H - 1])
    hi = np.clip(np.ceil(T[:, :, :2].max(1)).astype(np.int64), 0, [W - 1, H - 1])
    span = hi - lo + 1
    cnt = span[:, 0] * span[:, 1]
    ends = np.cumsum(cnt)
    start = 0
    while start < len(F):
        stop = max(start + 1, int(np.searchsorted(ends, ends[start] - cnt[start] + chunk)))
        t = np.repeat(np.arange(start, stop), cnt[start:stop])
        k = np.arange(len(t)) - np.repeat(np.cumsum(cnt[start:stop]) - cnt[start:stop], cnt[start:stop])
        px = lo[t, 0] + k % span[t, 0] + 0.5
        py = lo[t, 1] + k // span[t, 0] + 0.5
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = (T[t, j].T for j in range(3))
        den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        den = np.where(np.abs(den) > 1e-12, den, np.inf)
        l1 = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / den
        l2 = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / den
        l3 = 1 - l1 - l2
        ok = (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
        np.maximum.at(zmap, (py[ok].astype(np.int64)) * W + px[ok].astype(np.int64), (l1 * az + l2 * bz + l3 * cz)[ok])
        start = stop
    return zmap.reshape(H, W)


def sky_visibility(V, F, P, N, dirs=24, max_px=768):
    """Ambient occlusion as seen from the sky: for `dirs` directions over the upper hemisphere (spherical Fibonacci), the
    mesh V, F is rasterised into a height map along the direction (orthographic, <= max_px across); a point P (offset
    along its normal N by 1.5 px) sees that direction if nothing in its pixel is higher than itself + a slope-scaled bias
    (2 px + 2 px x tan of the angle to the normal). -> per point
    cosine-weighted share of visible sky (1 = open, 0 = fully covered); points facing down (no sky in their hemisphere)
    get 0.5. Terrain is not part of the mesh, so walls are not darkened toward the ground."""
    k = np.arange(dirs) + 0.5
    y = 0.08 + 0.92 * k / dirs                                           # elevations 5..90 deg
    phi = k * np.pi * (3 - np.sqrt(5))
    D = np.stack([np.sqrt(1 - y * y) * np.cos(phi), y, np.sqrt(1 - y * y) * np.sin(phi)], 1)
    acc, wsum = np.zeros(len(P)), np.zeros(len(P))
    allp = np.vstack([V, P])
    for d in D:
        e1 = np.cross(d, [0.0, 1.0, 0.0] if abs(d[1]) < 0.99 else [1.0, 0.0, 0.0])
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(d, e1)
        u, v = allp @ e1, allp @ e2
        r = max(np.ptp(u), np.ptp(v)) / (max_px - 2) or 1.0
        u0, v0 = u.min() - r, v.min() - r
        W, H = int(np.ptp(u) / r) + 3, int(np.ptp(v) / r) + 3
        zmap = _zmax_raster((V @ e1 - u0) / r, (V @ e2 - v0) / r, V @ d, F, W, H)
        Q = P + N * 1.5 * r
        px = np.clip(((Q @ e1 - u0) / r).astype(np.int64), 0, W - 1)
        py = np.clip(((Q @ e2 - v0) / r).astype(np.int64), 0, H - 1)
        w = np.maximum(N @ d, 0)
        c = np.clip(w, 0.1, 1)
        bias = r * (2 + 2 * np.sqrt(1 - c * c) / c)                    # slope-scaled: grazing directions span more height
        acc += w * (Q @ d + bias >= zmap[py, px])
        wsum += w
    return np.where(wsum > 1e-6, acc / np.maximum(wsum, 1e-12), 0.5)


def bake_atlas(V, F, C, bits, bake, size=ATLAS, gutter=None, ss=1, mip_bias=4.0, ao=0.0):
    """Bake a size² diffuse atlas for the (simplified) mesh V, F from its source (soup()["bake"]): charts() for the uv,
    then ss x ss samples per texel, each mapped to the closest matching point on the ORIGINAL triangles (QEM moved the
    vertices, so the simplified mesh's own uv would be wrong) and read from that triangle's diffuse at the mip (inline or
    .hmddsc, <= 1024 px) whose texel spacing is closest to the sample spacing x mip_bias. Default ss 1, mip_bias 4: a point
    sample from a 4x sharper mip keeps dark windows and stone mottling like vanilla's atlas; matched mips with 2x2
    supersampling box-filtered them into grey (in-game 2026-10-19, R3 "Atlas sharpness"). Averaged in linear light, gutters dilated, stored
    as sRGB values (the shader samples the _dif as sRGB). Samples with no source within 10 m take the face colour C.
    ao > 0: darkened by 1 - ao x (1 - sky_visibility()). Off by default: vanilla's atlases have no baked lighting
    (vanilla atlas / source colour = 1.00 in every sky-visibility and facing bin, build/r3/x2/vanlight.py); their soft
    shading comes from smoothed vertex normals (make_model).
    -> (uv (m, 3, 2), image (size, size, 3) sRGB 0..1, stats)."""
    V, F = np.asarray(V, np.float64), np.asarray(F, np.int64)
    bits = np.broadcast_to(np.asarray(bits, np.int64), (len(F),))
    gutter = gutter or max(1, size // 512)                              # 1 px at 256, 2 px at 1024
    uv, dens, nch, pal, top = charts(V, F, bits, size, gutter)
    T = V[F]
    fn = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    in_pal = np.zeros(len(F), bool)
    for fa in pal:
        in_pal[fa] = True
    # samples: ss x ss per texel inside each face (a face too small for any sample still gets its centroid); palette
    # faces: 10 barycentric points each, averaged per palette chart (ts = -1 - chart)
    G = size * ss
    Ps, fs, ts = [], [], []
    for k, fa in enumerate(pal):
        Ps.append(np.einsum("kj,mjc->mkc", BARY, T[fa]).reshape(-1, 3))
        fs.append(np.repeat(fa, len(BARY)))
        ts.append(np.full(len(fa) * len(BARY), -1 - k))
    for f in np.nonzero(~in_pal)[0]:
        A = uv[f] * G
        x0, y0 = np.floor(A.min(0)).astype(int)
        x1, y1 = np.ceil(A.max(0)).astype(int)
        X, Y = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        (ax, ay), (bx, by), (cx, cy) = A
        den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        ins = None
        if abs(den) > 1e-12:
            l1 = ((by - cy) * (X - cx) + (cx - bx) * (Y - cy)) / den
            l2 = ((cy - ay) * (X - cx) + (ax - cx) * (Y - cy)) / den
            l3 = 1 - l1 - l2
            ins = (l1 >= -1e-6) & (l2 >= -1e-6) & (l3 >= -1e-6) & (X < G) & (Y < G)
        if ins is not None and ins.any():
            lam = np.stack([l1[ins], l2[ins], l3[ins]], 1)
            px = np.stack([X[ins], Y[ins]], 1)
        else:
            lam, px = np.full((1, 3), 1 / 3), A.mean(0, keepdims=True)
        Ps.append(lam @ T[f])
        fs.append(np.full(len(lam), f))
        ts.append(np.clip((px[:, 1] // ss).astype(int), 0, size - 1) * size + np.clip((px[:, 0] // ss).astype(int), 0, size - 1))
    P, fs, ts = np.vstack(Ps), np.concatenate(fs), np.concatenate(ts)
    hit, Q = source_lookup(P, fn[fs], bits[fs], bake)
    # mip per texture: texture px per metre ~ sample density (ss x atlas texels per metre)
    sT, sUV = bake["T"], bake["UV"]
    warea = np.linalg.norm(np.cross(sT[:, 1] - sT[:, 0], sT[:, 2] - sT[:, 0]), axis=1)
    du, dv = sUV[:, 1] - sUV[:, 0], sUV[:, 2] - sUV[:, 0]
    uarea = np.abs(du[:, 0] * dv[:, 1] - du[:, 1] * dv[:, 0])
    rho = np.sqrt(uarea / np.maximum(warea, 1e-9))                      # uv units per metre
    lin = srgb_to_linear(np.asarray(C, np.float64))[fs]                  # fallback: the face colour
    got = hit >= 0
    tid = np.where(got, bake["tidx"][np.maximum(hit, 0)], -1)
    flat = got & (tid < 0)
    lin[flat] = srgb_to_linear(bake["C"][hit[flat]])
    mips_used = {}
    for t in np.unique(tid[tid >= 0]):
        sel = np.nonzero(tid == t)[0]
        r = float(np.median(rho[bake["tidx"] == t])) or 1.0
        img = texture_level(bake["read"], bake["tex"][t], ss * dens / r * mip_bias)
        if img is None:
            lin[sel] = srgb_to_linear(bake["C"][hit[sel]])
            continue
        mips_used[bake["tex"][t].split("/")[-1]] = img.shape[1]
        h = hit[sel]
        lam = _bary(Q[sel], sT[h, 0], sT[h, 1], sT[h, 2])
        u = np.einsum("nk,nkc->nc", lam, sUV[h]) % 1.0
        ih, iw = img.shape[:2]
        lin[sel] = srgb_to_linear(img[(u[:, 1] * ih).astype(int) % ih, (u[:, 0] * iw).astype(int) % iw])
    if ao:                                      # optional baked sky occlusion (dark under eaves, in corners)
        vis = sky_visibility(V, F, P, fn[fs])
        lin *= (1 - ao * (1 - vis))[:, None]
    acc = np.zeros((size * size, 3))
    n = np.zeros(size * size)
    np.add.at(acc, ts[ts >= 0], lin[ts >= 0])
    np.add.at(n, ts[ts >= 0], 1)
    img = np.zeros((size, size, 3))
    filled = (n > 0).reshape(size, size)
    img[filled] = acc[n > 0] / n[n > 0, None]
    if pal:                                     # palette: 2x2 cells sorted by luminance (BC1 blocks stay coherent)
        pc = np.zeros((len(pal), 3))
        pn = np.zeros(len(pal))
        np.add.at(pc, -1 - ts[ts < 0], lin[ts < 0])
        np.add.at(pn, -1 - ts[ts < 0], 1)
        pc /= np.maximum(pn, 1)[:, None]
        per_row = size // 2
        for slot, k in enumerate(np.argsort(pc @ np.array([0.2126, 0.7152, 0.0722]), kind="stable")):
            x, y = slot % per_row * 2, top + slot // per_row * 2
            img[y:y + 2, x:x + 2] = pc[k]
            filled[y:y + 2, x:x + 2] = True
            uv[pal[k]] = (x + 1.0) / size, (y + 1.0) / size
    for _ in range(4 * gutter + 4):                                     # dilate into the gutters (mips read them too)
        if filled.all():
            break
        pad = np.pad(img * filled[..., None], ((1, 1), (1, 1), (0, 0)))
        pw = np.pad(filled.astype(np.float64), 1)
        s = sum(pad[1 + dy:1 + dy + size, 1 + dx:1 + dx + size] for dy in (-1, 0, 1) for dx in (-1, 0, 1))
        c = sum(pw[1 + dy:1 + dy + size, 1 + dx:1 + dx + size] for dy in (-1, 0, 1) for dx in (-1, 0, 1))
        new = ~filled & (c > 0)
        img[new] = s[new] / c[new, None]
        filled |= new
    if (~filled).any():
        img[~filled] = img[filled].mean(0)
    stats = {"charts": nch, "palette": len(pal), "texels_per_m": round(float(dens), 2), "samples": len(P),
             "unmatched": int((~got).sum()), "coverage": round(float((n > 0).mean()), 3),
             "mips": dict(sorted(mips_used.items(), key=lambda kv: -kv[1])[:6])}
    return uv, linear_to_srgb(img), stats


def bc1_encode(img):
    """(h, w, 3) 0..1 -> BC1 blocks (bytes), 4-colour mode: endpoints = the block's extremes along its principal axis
    (power iteration), nearest palette entry; a flat block gets c0 = c1, all indices 0."""
    h, w = img.shape[:2]
    H, W = max(4, -(-h // 4) * 4), max(4, -(-w // 4) * 4)
    im = np.pad(np.asarray(img, np.float64), ((0, H - h), (0, W - w), (0, 0)), mode="edge") * 255
    p = im.reshape(H // 4, 4, W // 4, 4, 3).transpose(0, 2, 1, 3, 4).reshape(-1, 16, 3)
    mean = p.mean(1)
    d = p - mean[:, None]
    cov = np.einsum("nki,nkj->nij", d, d)
    axis = np.ones((len(p), 3)) / np.sqrt(3)
    for _ in range(8):
        axis = np.einsum("nij,nj->ni", cov, axis) + 1e-9
        axis /= np.linalg.norm(axis, axis=1, keepdims=True)
    t = np.einsum("nki,ni->nk", d, axis)
    q565 = lambda c: (np.clip(np.round(c[:, 0] * 31 / 255), 0, 31).astype(np.int64) << 11 |
                      np.clip(np.round(c[:, 1] * 63 / 255), 0, 63).astype(np.int64) << 5 |
                      np.clip(np.round(c[:, 2] * 31 / 255), 0, 31).astype(np.int64))
    a0 = q565(mean + axis * t.max(1, keepdims=True))
    a1 = q565(mean + axis * t.min(1, keepdims=True))
    e0, e1 = np.maximum(a0, a1), np.minimum(a0, a1)
    un = lambda e: np.stack([(e >> 11) & 31, (e >> 5) & 63, e & 31], 1) * np.array([255 / 31, 255 / 63, 255 / 31])
    c0, c1 = un(e0), un(e1)
    pal = np.stack([c0, c1, (2 * c0 + c1) / 3, (c0 + 2 * c1) / 3], 1)
    idx = ((p[:, :, None, :] - pal[:, None, :, :]) ** 2).sum(-1).argmin(2).astype(np.uint64)
    idx[e0 == e1] = 0
    bits = (idx << (2 * np.arange(16, dtype=np.uint64))).sum(1)
    out = np.zeros(len(p), [("c0", "<u2"), ("c1", "<u2"), ("b", "<u4")])
    out["c0"], out["c1"], out["b"] = e0, e1, bits
    return out.tobytes()


def atlas_ddsc(img, like, mip_tint=False):
    """sRGB image (size², 0..1) -> (.ddsc bytes, .hmddsc bytes or None) like vanilla's _dif: BC1 with every mip down to 1x1
    (averaged in linear light). 1024²: vanilla's own header (11 mips, 256..1 inline = 9, elements 512 at .hmddsc offset 0
    and 1024 at 131,072, flags 9) and a .hmddsc = mip 512 + mip 1024; the game streams it in (vanilla landmarks draw at
    1024², not the inline 256²). Other sizes: everything inline (avtx.make), flags 0x8. Flag 0x8 = sRGB: without it the
    engine reads the values as linear (washed out in-game). `like` = a vanilla landmark _dif. mip_tint: test atlas, every
    level multiplied by its own colour (1024 red, 512 green, 256 blue, 128 yellow) to see which mip the GPU samples."""
    import avtx
    lin, mips = srgb_to_linear(img), []
    tints = np.array([(1, .15, .15), (.15, 1, .15), (.15, .3, 1), (1, 1, .15)])
    while True:
        lv = len(mips)
        mips.append(bc1_encode(linear_to_srgb(lin * (tints[lv] if mip_tint and lv < 4 else 1))))
        if lin.shape[0] == 1 and lin.shape[1] == 1:
            break
        h, w = max(1, lin.shape[0] // 2), max(1, lin.shape[1] // 2)
        lin = lin[:h * 2, :w * 2].reshape(h, 2, w, 2, 3).mean((1, 3))
    ref = avtx.parse(like)
    if img.shape[:2] == (1024, 1024) and (ref["width"], ref["height"], ref["mips"], ref["inline_mips"]) == (1024, 1024, 11, 9):
        el = [e for e in ref["elements"] if e[1]]
        assert el == [(0x80, sum(map(len, mips[2:])), 16, 0, 0), (0, len(mips[1]), 16, 0, 1),
                      (len(mips[1]), len(mips[0]), 16, 0, 1)], el
        return like[:avtx.HEADER] + b"".join(mips[2:]), mips[1] + mips[0]
    return avtx.make(img.shape[1], img.shape[0], 71, mips, like, flags=0x8), None


def smooth_normals(P, fn, area, bits, radius=2.0, crease=75.0, by_area=False):
    """Corner normals averaged over the surface around each corner, as vanilla's (Simplygon) look: every face contributes
    its normal at its corners and centroid (weight 1 each, or area / 4 with by_area; x (1 - distance / radius)) to the
    corners within
    `radius` m that have the same visibility bit and whose own face normal is within `crease` degrees. Unlike averaging only
    faces that share the exact position, a wall corner next to a separate roof model leans toward the roof, so N.L
    shades big walls with gradients (vanilla's soft diagonal "shadows" under the eaves). P = corners (3m, 3) of faces
    with unit normals fn (m, 3). -> (3m, 3) unit normals."""
    m = len(fn)
    S = np.concatenate([P, P.reshape(m, 3, 3).mean(1)])                 # sample points: 3 corners + centroid per face
    sf = np.concatenate([np.arange(m).repeat(3), np.arange(m)])
    sw = area[sf] / 4 if by_area else np.ones(len(sf))                 # default: each nearby face sample counts once
    cf = np.arange(m).repeat(3)                                         # face of each corner
    key = lambda X: [tuple(r) for r in np.floor(X / radius).astype(np.int64)]
    from collections import defaultdict
    cells = defaultdict(list)
    for j, k in enumerate(key(S)):
        cells[k].append(j)
    cells = {k: np.array(v) for k, v in cells.items()}
    ckeys = np.floor(P / radius).astype(np.int64)
    _, cgrp = np.unique(ckeys, axis=0, return_inverse=True)
    cgrp = cgrp.reshape(-1)
    out = np.repeat(fn, 3, 0).copy()
    cos_c = np.cos(np.radians(crease))
    order = np.argsort(cgrp, kind="stable")
    bounds = np.searchsorted(cgrp[order], np.arange(cgrp.max() + 2))
    for g in range(cgrp.max() + 1):
        cs = order[bounds[g]:bounds[g + 1]]
        if not len(cs):
            continue
        cx = ckeys[cs[0]]
        cand = [cells[k] for k in ((cx[0] + a, cx[1] + b, cx[2] + c) for a in (-1, 0, 1) for b in (-1, 0, 1) for c in (-1, 0, 1))
                if k in cells]
        J = np.concatenate(cand)
        d = np.linalg.norm(P[cs][:, None, :] - S[J][None], axis=2)
        w = sw[J][None] * np.clip(1 - d / radius, 0, None)
        w *= (fn[sf[J]] @ fn[cf[cs]].T).T > cos_c
        w *= bits[sf[J]][None] == bits[cf[cs]][:, None]
        acc = w @ fn[sf[J]]
        ln = np.linalg.norm(acc, axis=1)
        good = ln > 1e-9
        out[cs[good]] = acc[good] / ln[good, None]
    return out


def eave_normals(P, fn, bits, strength=1.0, side=1.35, down=0.3, mid_down=0.05, top=1.0, reach=2.0, end=0.75, area=None,
                 overhang=0.15):
    """Vanilla-like wall shading without vanilla's topology (heuristic, R3 "Shading"). Simplygon's landmarks bend the
    normals of wall corners under an eave down (toward the soffit) and outward along the wall (toward the side wall):
    e.g. (-0.88, -0.18, -0.44) on a wall facing (-0.89, 0, 0.45), 54 deg; mid-wall corners ~6 deg. Lit by the current sun,
    the big wall triangles then shade into the diagonal "roof shadow" that moves with the time of day. Our QEM mesh has a
    different topology, so averaging cannot reproduce it (flat fits vanilla's big walls better: 16 vs 40+ deg). Here:
    wall faces (|n.y| < 0.3) are grouped into connected coplanar regions; a corner within `top` m of its region's top,
    with roof surface (n.y > 0.3) overhanging it (`overhang`..reach m in front of the wall plane, within reach m along it,
    -0.2..reach m above; wall caps and fence tops lie within the wall and do not count), gets n + strength x
    (down x (0, -1, 0) + side x outward tangent) if it is within `end` m of the region's horizontal end, else
    mid_down x (0, -1, 0) (full down tilt there darkened whole facade tops in the fishing village, in-game). Roof faces
    (n.y > 0.3) get smooth_normals (shared positions, crease 75 deg) when `area` is given, like vanilla's evenly lit roofs.
    Other corners flat.
    P = corners (3m, 3) of faces with unit normals fn (m, 3) -> (3m, 3) unit corner normals."""
    m = len(fn)
    out = np.repeat(fn, 3, 0).copy()
    if not strength:
        return out
    wall = np.abs(fn[:, 1]) < 0.3
    roof = fn[:, 1] > 0.3
    if not wall.any() or not roof.any():
        return out
    # coplanar connected wall regions: snapped normal + plane offset (0.3 m), joined through shared corner positions
    nid = (fn @ normal_table().T).argmax(1)
    T = P.reshape(m, 3, 3)
    off = np.round(np.einsum("mc,mc->m", T.mean(1), normal_table()[nid]) / 0.3).astype(np.int64)
    _, vid = np.unique(np.round(P / 0.02).astype(np.int64), axis=0, return_inverse=True)
    FV = vid.reshape(m, 3)
    parent = list(range(m))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    seen = {}
    for f in np.nonzero(wall)[0]:
        for v in FV[f]:
            g = seen.setdefault((int(bits[f]), int(nid[f]), int(off[f]), int(v)), f)
            if g != f:
                ra, rb = find(f), find(g)
                if ra != rb:
                    parent[ra] = rb
    reg = np.array([find(f) for f in range(m)])
    if area is not None:                        # roofs: smooth per shared vertex
        sm = smooth_normals(P, fn, area, bits, radius=0.05, crease=75.0, by_area=True)
        rc = np.repeat(roof, 3)
        out[rc] = sm[rc]
    up = np.array([0.0, 1.0, 0.0])
    rs = np.concatenate([T[roof].reshape(-1, 3), T[roof].mean(1)])      # roof sample points
    for r in np.unique(reg[wall]):
        fa = np.nonzero((reg == r) & wall)[0]
        n = fn[fa].mean(0)
        n /= np.linalg.norm(n)
        t = np.cross(up, n)
        if np.linalg.norm(t) < 1e-6:
            continue
        t /= np.linalg.norm(t)
        C = T[fa].reshape(-1, 3)
        ytop, s = C[:, 1].max(), C @ t
        smin, smax = s.min(), s.max()
        for k, c in enumerate(C):
            if c[1] < ytop - top:
                continue
            dv = rs - c                          # an eave overhangs: roof surface in front of the wall plane (wall caps,
            dy, out_, along = dv[:, 1], dv @ n, dv @ t   # fence and garden-wall tops lie within the wall's thickness)
            if not ((dy >= -0.2) & (dy <= reach) & (out_ >= overhang) & (out_ <= reach) & (np.abs(along) <= reach)).any():
                continue
            if s[k] <= smin + end:
                bend = -down * up - side * t
            elif s[k] >= smax - end:
                bend = -down * up + side * t
            else:                               # top corner along the wall: vanilla bends these ~11 deg, mostly down
                bend = -mid_down * up
            v = n + strength * bend
            out[fa[k // 3] * 3 + k % 3] = v / np.linalg.norm(v)
    return out


def make_model(V, F, C, template, bit=1, uv=None, dif=None, smooth=0, radius=0.05, by_area=True, eave=1.0, eave_kw=None):
    """Landmark model from local triangles + per-face colours (+ per-face visibility bits: `bit` is one int or
    an array). Vertex-colour mode (uv None): texture slot 0 is the vanilla dummy white, so the vertex colour is the albedo.
    Atlas mode (uv = per-corner (m, 3, 2) in 0..1 from bake_atlas, dif = its .ddsc path): slot 0 = dif, vertex colour
    white (0x487FFFFF) and uv0 extent 1, as vanilla. Normals (vanilla's wall "roof shadows" come from bent corner
    normals, R3 "Shading"): default flat + eave_normals(eave strength: wall corners under an eave lean down and outward);
    smooth > 0 instead = smooth_normals() (mean of the surface within `radius` m, crease `smooth` degrees: fits vanilla
    worse on our topology); eave 0 and smooth 0 = flat. Snapped to the engine's 256-entry table. Corners that agree in
    position, normal index, uv, colour and bit share one vertex (u16 indices: up to 65,535 vertices; chart seams add some)."""
    V, F = np.asarray(V, np.float64), np.asarray(F, np.int64)
    bits = np.broadcast_to(np.asarray(bit, np.int64), (len(F),))
    nrm = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    area = np.linalg.norm(nrm, axis=1)
    keep = area > 1e-9
    F, C, nrm, bits = F[keep], np.asarray(C)[keep], nrm[keep] / area[keep, None], bits[keep]
    if uv is not None:
        uv = np.asarray(uv)[keep]
    P = V[F.reshape(-1)]
    scale = float(np.abs(P).max()) or 1.0
    cn = np.repeat(nrm, 3, 0)                                          # corner normals, flat
    if smooth:
        cn = smooth_normals(P, nrm, area[keep], bits, radius, smooth, by_area)
    elif eave:
        cn = eave_normals(P, nrm, bits, eave, area=area[keep], **(eave_kw or {}))
    nidx = (cn @ normal_table().T).argmax(1)
    pos = np.zeros((len(P), 4), np.int16)
    pos[:, :3] = np.round(P / scale * 32767).astype(np.int16)
    pos[:, 3] = ((nidx << 8) | bits.repeat(3)).astype(np.uint16).view(np.int16)
    uvc = np.zeros((len(P), 2), np.uint32)
    # C is sampled from sRGB textures; the shader multiplies the vertex colour into the already linearised texture sample, so
    # it must be linear (in-game 2026-10-19: sRGB values used as-is rendered washed out, near white)
    if uv is None:
        uvc[:, 1] = colour_pack(srgb_to_linear(np.repeat(C, 3, 0)))
    else:
        q = np.clip(np.round(uv.reshape(-1, 2) * 32767), 0, 32767).astype(np.uint32)
        uvc[:, 0] = q[:, 0] | q[:, 1] << 16
        uvc[:, 1] = colour_pack(np.ones((len(P), 3)))
    key = np.concatenate([pos.view(np.uint16).astype(np.uint64), uvc.astype(np.uint64)], 1)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    order = np.argsort(first)                   # vertices in first-use order
    rank = np.empty_like(order)
    rank[order] = np.arange(len(order))
    pos, uvc, idx = pos[first[order]], uvc[first[order]], rank[inv.reshape(-1)]
    assert len(pos) <= 65535, "too many vertices for u16 indices: %d (lower the budget, or \"atlas\": false)" % len(pos)
    m = {"bbox": tuple(P.min(0).tolist()) + tuple(P.max(0).tolist()), "unk": template["unk"], "version": template["version"],
         "attr": dict(template["attr"]), "material": struct.pack("<3fI", 0.01, 65536.0, 65536.0, 0),
         "textures": [dif or "textures/dummies/dummy_white.ddsc", "textures/dummies/dummy_nrm.ddsc",
                      "textures/dummies/dummy_white.ddsc"],
         "pos": pos, "uvc": uvc, "idx": idx.astype(np.uint16)}
    m["attr"].update(scale=scale, uv0_x=1.0, uv0_y=1.0)
    return m


def emissive(m, o):
    """Spec "emissive": value (or {"value": v, "fade_m": metres}): sets SLandmarkAttribute.emissive and the fade distance.
    ps_landmark writes G-buffer emissive = Emissive (cbuffer) x properties map (3rd texture, blue; dummy_white = 1) x
    saturate(1 - 1e-4 (d^2 - EmissiveStartFadeDistSq)): full inside the fade distance, gone ~3 m beyond it (vanilla: emissive 0,
    fade^2 2000 = 45 m, so far stand-ins never glow). Whole-model test knob; a per-texel mask needs its own texture."""
    e = o.get("emissive")
    if e:
        v, fade = (e["value"], e.get("fade_m", 3000.0)) if isinstance(e, dict) else (float(e), 3000.0)
        m["attr"] = dict(m["attr"], emissive=float(v), emissive_fade_sq=float(fade) ** 2)
    return m


def tinted(m, rgb):
    """Copy of a model whose vertex colour is rgb (the texture stays): an unmistakable in-game marker."""
    m = dict(m)
    m["uvc"] = m["uvc"].copy()
    m["uvc"][:, 1] = colour_pack(np.tile(rgb, (len(m["uvc"]), 1)))      # rgb is linear
    return m


# ---------------------------------------------------------------- build (replace / add / move / remove)
def lod_text(rbm_path, n=5):
    """As every vanilla landmark .lod: the mesh once per LOD, then "-1.0" (without that line the model never draws:
    in-game 2026-10-19, the landmark loaded but stayed invisible)."""
    return ("\r\n".join([rbm_path] * n) + "\r\n-1.0\r\n").encode("latin-1")


def set_ids(n, ids):
    """m_GameObjectIDs (AAEE1EFB): u32 count of i32 words, then the u64 ids (bit i of a vertex = ids[i])."""
    ids64 = np.array([x - (1 << 64) if x >= 1 << 63 else x for x in ids], "<i8").view("<i4")
    n.set(P_IDS, struct.pack("<I", len(ids64)) + ids64.tobytes())


def generate(store, location, o):
    """One spec entry -> (V, F, C, bits, ids, origin, stats, atlas) in location space. "gen": 2 (default) = soup() with
    "budget", "sources", "min_size", "lod", "finest", "bake_lod", then (unless "atlas": false) bake_atlas() with "ss",
    "mip_bias" -> atlas = (corner uv,
    sRGB image); "gen": 1 = location_soup() (.fl.mdic shells, one common level, vertex colour only)."""
    if o.get("gen", 2) == 1:
        V, F, C, origin, k, st = location_soup(store, location, o.get("budget", 4000), tuple(o.get("bundles", [".fl"])),
                                               o.get("lod"))
        return V, F, C, 1, [0, -1], origin, st, None
    kw = {k: o[k] for k in ("budget", "min_size", "lod", "finest", "bake_lod", "lattice", "keep_frames") if k in o}
    if "sources" in o:
        kw["sources"] = tuple(o["sources"])
    g = soup(store, location, **kw)
    st = {k: v for k, v in g["stats"].items() if k != "tris_per_bit"}
    atlas = None
    if o.get("atlas", True):
        kw = {k: o[k] for k in ("ss", "mip_bias", "ao") if k in o}
        if "atlas_size" in o:
            kw["size"] = o["atlas_size"]
        uv, img, ast = bake_atlas(g["V"], g["F"], g["C"], g["bits"], g["bake"], **kw)
        st["atlas"] = ast
        atlas = (uv, img)
    return g["V"], g["F"], g["C"], g["bits"], g["ids"], g["origin"], st, atlas


def new_node(template, name, filename, location, world, ids=(0, -1)):
    import copy
    from asset_catalog import hashlittle
    n = copy.deepcopy(template)
    h = hashlittle(name.encode("latin-1"))
    n.name = hashlittle(("jc3mod/landmark/" + name).encode())
    n.set(P_NAME, name.encode("latin-1"))
    n.set(P_NAME_HASH, struct.pack("<i", struct.unpack("<i", struct.pack("<I", h))[0]))
    n.set(P_FILENAME, filename.encode("latin-1"))
    n.set(P_LOCKEY, location.encode("latin-1"))
    n.set(P_WORLD, np.asarray(world, "<f4").reshape(16).tobytes())
    set_ids(n, ids)
    # 48-bit objectid: word 0 + high half of word 1; the low half of word 1 is 0 in all 700 vanilla landmarks
    n.set(P_OBJID, struct.pack("<II", hashlittle(("jc3mod/landmark/obj/" + name).encode()),
                               (hashlittle(("jc3mod/landmark/oid/" + name).encode()) & 0xFFFF) << 16))
    n.set(0xCE458D96, str(struct.unpack("<i", struct.pack("<I", hashlittle(("jc3mod/" + name).encode())))[0]).encode())
    return n


GROUP_ORDER = (".ddsc", ".rbm", ".lod", ".blo")


def grouped(entries, new):
    """Insert new (name, ...) rows at the end of their type group. The vanilla bundle (and its .toc) is ordered by dependency,
    textures -> meshes -> .lod models -> the .blo, and loads in that order: a .lod placed before its .rbm, or a model after
    the .blo whose CLandmarks ask for it, never shows (in-game 2026-10-19: the landmark loads but stays invisible)."""
    out = list(entries)
    for row in new:
        g = GROUP_ORDER.index(os.path.splitext(row[0])[1])
        at = max((i + 1 for i, e in enumerate(out) if GROUP_ORDER.index(os.path.splitext(e[0])[1]) <= g), default=0)
        out.insert(at, row)
    return out


def translation(t):
    M = np.eye(4)
    M[3, :3] = t
    return M


class NothingToDraw(ValueError):
    """Every part of the location is too small to be seen from where a stand-in shows."""


def shared_key(a):
    """What makes two `add` entries with "placed" show the same model: the type of thing they place and the generator's options. None = its own."""
    import json
    if "placed" not in a:
        return None
    return json.dumps([a["placed"]["type"], {k: v for k, v in a.items() if k not in ("location", "name", "placed")}], sort_keys=True)


_LW = {}
HERE_TOOLS = os.path.dirname(os.path.abspath(__file__))


def _lm_init(root):
    from asset_closure import Store
    from location_clone import DB
    _LW["store"] = DzStore(Store(DB), **({'root': root} if root else {}))


def _lm_job(a):
    """generate() of one `add` entry + the placement it was made at ("placed", else None); None = an "optional" one with nothing to draw."""
    try:
        return generate(_LW["store"], a["location"], a) + (a.get("placed", {}).get("M"),)
    except NothingToDraw:
        if a.get("optional"):
            return None
        raise


def _lm_key(a, root):
    """Cache key of one `add` entry's _lm_job() result: its options, the location's files in `root` (with "placed": what it places, wherever it
    stands: a moved house keeps its model), every tool source."""
    import glob
    import hashlib
    import json
    h = hashlib.sha1((shared_key(a) or json.dumps(a, sort_keys=True)).encode())
    for base in (HERE_TOOLS, os.path.join(HERE_TOOLS, "..", "adf")):
        for f in sorted(glob.glob(os.path.join(base, "**", "*.py"), recursive=True)):
            h.update(f.encode() + hashlib.sha1(open(f, "rb").read()).digest())
    for f in sorted(glob.glob(os.path.join(root or os.path.join(WS, "..", "dropzone"), a["location"] + "*"))) if "placed" not in a else ():
        h.update(f.encode() + hashlib.sha1(open(f, "rb").read()).digest())
    return h.hexdigest()


def generate_all(adds, root, jobs, cache_dir=None):
    """[_lm_job() result per `add` entry], in order. jobs > 1 (0 = all cores) runs them in a process pool; cache_dir keeps
    each result (plaincache) keyed by _lm_key, so only the changed landmark is regenerated (docs/sync-speed.md)."""
    import plaincache
    res = [None] * len(adds)
    keys = [_lm_key(a, root) if cache_dir else None for a in adds]
    for k, key in enumerate(keys):
        res[k] = plaincache.load(os.path.join(cache_dir, key + ".pkl")) if key else None
        if res[k] is not None:
            print("landmark %s: cached" % adds[k]["location"])
    todo = [k for k in range(len(adds)) if res[k] is None]
    jobs = pools.jobs(jobs, 0.5, "landmarks", len(todo))
    os.environ["JC3_LANDMARK_SHARE"] = str(max(1, jobs))                 # the Rust lookup's threads: the cores shared by the pool's processes
    if jobs > 1:
        with pools.Pool(jobs, _lm_init, (root,), what="landmarks") as pool:
            done = pool.map(_lm_job, [adds[k] for k in todo], chunksize=1)
    else:
        _lm_init(root)
        done = [_lm_job(adds[k]) for k in todo]
    for k, r in zip(todo, done):
        res[k] = r
        if keys[k]:
            plaincache.save(os.path.join(cache_dir, keys[k] + ".pkl"), r)
    return res


def build(spec_path, out, root=None, jobs=1, cache_dir=None):
    """spec (JSON): {"tag": "v1", "mode": "full" | "toc",
      "replace": [{"landmark": <name>, "source": "location" | "vanilla", "budget": 4000, "tint": [r, g, b], "atlas": true, "eave": 1, "smooth": 0,
                   generator options (generate()): "gen": 2 | 1, "sources": ["fl", "nl", "blo"], "min_size": 1.5,
                   "lod": k, "finest": k, "lattice": 4 (QEM weight cap for thin frames, default 1 = off), "keep_frames": 0.35 (lattice parts out of the QEM; default 0 = off:
                   use it for masts / gantries, radar_01_chaos),
                   "emissive": value | {"value", "fade_m"} (night glow test), "mip_tint": true (test atlas, one colour per mip); v1 only: "bundles": [".fl"]}],
                                               regenerate from its location (or re-emit the vanilla mesh) under a new path;
                                               v2 also rewrites the landmark's m_GameObjectIDs (0, chaos rewards, -1)
      "add":     [{"location": <path>, "budget": ..., "tint": ...}],   a landmark for a location that has none
                   "placed": {"type": <what it is a copy of>, "M": 16 floats (row-vector placement)}: entries of one type (and options)
                   share one model, made once and placed by each one's M; "optional": true = none when every part is too small
      "copy":    [{"landmark": <vanilla name>, "location": <new path>, "name": <new name>, "M": 16 floats (row-vector placement
                   of the copied location), "fallback": {add options}}]   a placed copy of a vanilla location (B1 bridges)
                                               keeps the vanilla stand-in model: new CLandmark, world = vanilla world @ M,
                                               the vanilla model (no new files); a missing source landmark = "add" instead;
                                               an "add" entry with "copy": {landmark, M} is the same
      "move":    [{"landmark": <name>, "offset": [dx, dy, dz]}],
      "remove":  [<name>, ...]}
    New models never reuse a vanilla path (6e): models/landmarks/jc3mod/<tag>/<name>{.lod,_lod1.rbm,_dif.ddsc} (+ a loose
    _dif.hmddsc with the 512 / 1024 mips, not in the .toc, as vanilla). "atlas"
    (gen 2, default true): bake a 256² _dif atlas like vanilla's (white vertex colour); false = per-face vertex colour.
    mode full = the whole .bl (plain SARC: vanilla entries + new ones) + .toc + .blo; mode toc = only .toc + .blo + the new
    files as top-level files (.toc offset 0), the vanilla .bl stays."""
    import hashlib
    import json
    from asset_closure import Store
    from location_clone import DB
    from asset_test import sarc_write
    from asset_bundles import sarc_entries
    spec = json.load(open(spec_path))
    tag, mode = spec.get("tag", "v1"), spec.get("mode", "full")
    v = Vanilla()
    store = None
    nodes = {lm_info(n)["name"]: n for n in v.landmarks()}
    tmpl_node = nodes["51x49_house_landmark"]
    tmpl_model = parse_model(v.file(stem_of(lm_info(tmpl_node)["filename"]) + "_lod1.rbm"))
    new_files, log, loose = [], [], []
    r_stem = {r["landmark"]: r["stem"] for r in spec.get("replace", []) if "stem" in r}   # explicit model path (tests)

    tmpl_dif = v.file(stem_of(lm_info(tmpl_node)["filename"]) + "_dif.ddsc")

    def stem_for(name, location):
        if r_stem.get(name):
            return r_stem[name]
        if spec.get("paths") == "structured":     # vanilla layout: models/landmarks/<location below locations/>/<base>_landmark
            return "models/landmarks/%s/%s_landmark" % (location[len("locations/"):], location.rstrip("/").split("/")[-1])
        return "models/landmarks/jc3mod/%s/%s" % (tag, name)

    def model(V, F, C, bits, atlas, name, location, opts):
        sm = {k: opts[k] for k in ("smooth", "radius", "eave") if k in opts}
        if atlas is None:
            return emissive(make_model(V, F, C, tmpl_model, bits, **sm), opts)
        dif = stem_for(name, location) + "_dif.ddsc"
        dd, hm = atlas_ddsc(atlas[1], tmpl_dif, opts.get("mip_tint", False))
        new_files.append((dif, dd))                                    # .ddsc: grouped() puts it with the textures
        if hm is not None:                     # not in the .bl / .toc (vanilla's aren't either): a loose top-level file
            loose.append((dif[:-len(".ddsc")] + ".hmddsc", hm))
        return emissive(make_model(V, F, C, tmpl_model, bits, uv=atlas[0], dif=dif, **sm), opts)

    def emit(name, m, location):
        stem = stem_for(name, location)
        new_files.append((stem + ".lod", lod_text(stem + "_lod1.rbm")))
        new_files.append((stem + "_lod1.rbm", write_model(m)))
        return stem + ".model_xml"

    for r in spec.get("replace", []):
        n = nodes[r["landmark"]]
        i = lm_info(n)
        if r.get("source", "location") == "vanilla":
            m = parse_model(v.file(stem_of(i["filename"]) + "_lod1.rbm"))
            what = "vanilla mesh"
            if "normals" in r:                  # experiment: vanilla geometry + atlas, our normals ("flat" or "smooth")
                pos, uv, _, w, tri = mesh(m)
                m = make_model(pos, tri, np.ones((len(tri), 3)), tmpl_model, (w[tri[:, 0]] & 0xFF).astype(np.int64),
                               uv=uv[tri], dif=m["textures"][0], smooth=0 if r["normals"] == "flat" else r.get("smooth", 88.0))
                what += ", %s normals" % r["normals"]
        else:
            store = store or DzStore(Store(DB), **({'root': root} if root else {}))
            V, F, C, bits, ids, origin, st, atlas = generate(store, i["location"], r)
            V = V + origin - i["world"][3, :3]          # into the landmark's frame (= location origin for vanilla ones)
            m = model(V, F, C, bits, atlas, i["name"], i["location"], r)
            set_ids(n, ids)
            what = "generated %s, %d ids" % (st, len(ids))
        if "tint" in r:
            m = tinted(m, r["tint"])
        n.set(P_FILENAME, emit(i["name"], m, i["location"]).encode("latin-1"))
        log.append("replace %s: %s, %d tris" % (i["name"], what, len(m["idx"]) // 3))
    copies = list(spec.get("copy", []))
    for a in list(spec.get("add", [])):              # an "add" entry with a "copy" key = a copy (the editor's landmarks step)
        if "copy" in a:
            spec["add"].remove(a)
            copies.append(dict(a["copy"], location=a["location"], name=a.get("name"),
                               fallback={k: x for k, x in a.items() if k not in ("copy", "location", "name")}))
    for c in copies:
        # B1: a vanilla location placed elsewhere (a bridge copy) keeps the vanilla stand-in: a new CLandmark that reuses the
        # vanilla model (no new files), world = the vanilla landmark's world @ M (the location's placement), hidden while the
        # new location is loaded (location key). An unknown source falls back to "add" (generated) via c["fallback"].
        src = nodes.get(c["landmark"])
        name = c.get("name") or c["location"].rstrip("/").split("/")[-1] + "_landmark"
        assert name not in nodes, name
        if src is None:
            spec.setdefault("add", []).append(dict(c.get("fallback", {}), location=c["location"], name=name))
            log.append("copy %s: no vanilla landmark %s; generated instead" % (name, c["landmark"]))
            continue
        i = lm_info(src)
        M = np.asarray(c["M"], np.float64).reshape(4, 4)
        W = i["world"].astype(np.float64) @ M
        ids = [int(x) for x in i["ids"]] if len(i["ids"]) else [0, -1]
        node = new_node(src, name, i["filename"], c["location"], W, ids)
        import bisect
        at = bisect.bisect([x.name for x in v.blo.children], node.name)
        v.blo.children.insert(at, node)
        nodes[name] = node
        log.append("copy %s: vanilla %s at %s (model %s)" % (name, c["landmark"], np.round(W[3, :3], 2).tolist(), i["filename"]))
    adds = spec.get("add", [])
    slot, uniq = {}, []                                  # shared_key (or the entry's own index) -> its place in uniq
    for k, a in enumerate(adds):
        if slot.setdefault(shared_key(a) or k, len(uniq)) == len(uniq):
            uniq.append(a)
    gens, made = generate_all(uniq, root, jobs, cache_dir), {}
    for k, a in enumerate(adds):
        key = shared_key(a)
        g = gens[slot[key or k]]
        name = a.get("name", a["location"].rstrip("/").split("/")[-1] + "_landmark")
        assert name not in nodes, name
        if g is None:
            log.append("no landmark for %s: all of it is too small to be seen that far" % a["location"])
            continue
        V, F, C, bits, ids, origin, st, atlas, M0 = g
        centre = np.array([(V[:, 0].min() + V[:, 0].max()) / 2, V[:, 1].min(), (V[:, 2].min() + V[:, 2].max()) / 2])
        V, origin = V - centre, origin + centre          # an added landmark's frame is ours: bottom centre of its geometry
        world = translation(origin)
        if key is None or key not in made:
            stem = name if key is None else "shared_" + hashlib.sha1(key.encode()).hexdigest()[:12]
            m = model(V, F, C, bits, atlas, stem, a["location"], a)
            if "tint" in a:
                m = tinted(m, a["tint"])
            made[key or k] = (emit(stem, m, a["location"]), len(m["idx"]) // 3)
        file, tris = made[key or k]
        if key is not None:                              # made at M0 (the first of its type, maybe in an earlier build), stands at M
            M0, M = (np.asarray(x, np.float64).reshape(4, 4) for x in (M0, a["placed"]["M"]))
            world = world @ np.linalg.inv(M0) @ M
            ids = [i if i in (0, -1) else 0 for i in ids]    # chaos rewards belong to one copy
            st = "shared model"
        node = new_node(tmpl_node, name, file, a["location"], world, ids)
        import bisect                                   # the .blo children are sorted by node name, as in vanilla
        at = bisect.bisect([c.name for c in v.blo.children], node.name)
        v.blo.children.insert(at, node)
        nodes[name] = node
        log.append("add %s at %s: %s, %d tris" % (name, np.round(world[3, :3], 2).tolist(), st, tris))
    for mv in spec.get("move", []):
        i = lm_info(nodes[mv["landmark"]])
        w = i["world"].copy()
        w[3, :3] += mv["offset"]
        nodes[mv["landmark"]].set(P_WORLD, w.astype("<f4").tobytes())
        log.append("move %s by %s" % (mv["landmark"], mv["offset"]))
    for name in spec.get("remove", []):
        v.blo.children.remove(nodes.pop(name))
        log.append("remove %s" % name)

    g = os.path.join(out, "global")
    os.makedirs(g, exist_ok=True)
    open(os.path.join(g, "landmarks_gen.blo"), "wb").write(rtpc.build(v.blo))
    toc = list(v.toc)
    replaced = {p: d for p, d in new_files if p in v.files}
    new_files = [(p, d) for p, d in new_files if p not in v.files]
    if mode == "full":
        ents = grouped([(n, replaced.get(n, d), len(replaced[n]) if n in replaced else s) for n, d, s in v.entries],
                       [(p, d, len(d)) for p, d in new_files])
        sarc = sarc_write(ents, block=32 << 20)
        off = {n: (o, s) for n, o, s in sarc_entries(sarc)}
        toc = [(n, 0 if o == 0 else off[n][0], s if o == 0 else off[n][1]) for n, o, s in v.toc]
        add = [(p, off[p][0], off[p][1]) for p, _ in new_files]
        from asset_names import aaf_compress
        open(os.path.join(g, "landmarks_gen.bl"), "wb").write(aaf_compress(sarc))   # plain SARC: never finished loading
    else:
        add = [(p, 0, len(d)) for p, d in new_files]
        toc = [(n, 0, len(replaced[n])) if n in replaced else (n, o, sz) for n, o, sz in toc]
        for p, d in new_files + list(replaced.items()):
            fp = os.path.join(out, p)
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            open(fp, "wb").write(d)
    toc = grouped(toc, add)
    open(os.path.join(g, "landmarks_gen.bl.toc"), "wb").write(toc_write(toc))
    for p, d in loose:
        fp = os.path.join(out, p)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        open(fp, "wb").write(d)
    for p, d in new_files + list(replaced.items()):      # sanity: our models parse back
        if p.endswith(".rbm"):
            parse_model(d)
    print("\n".join(log))
    print("wrote %s (mode %s, %d new files, %d replaced in place)" % (out, mode, len(new_files), len(replaced)))


def face_colours(m, tex_bytes=None):
    """Per-face albedo as the shader sees it: texture (if given; sampled at the face's corner/centroid UVs) x vertex colour."""
    pos, uv, col, w, tri = mesh(m)
    c = col.view("<f4").astype(np.float64)[:, None] * np.array([1, 1 / 64, 1 / 4096])
    vc = c - np.floor(c)
    fc = linear_to_srgb(vc[tri].mean(1))          # display space (the texture samples below are sRGB already)
    if tex_bytes is not None:
        img = texture_small(tex_bytes, 256)
        h, wd = img.shape[:2]
        pts = np.concatenate([uv[tri], uv[tri].mean(1, keepdims=True)], 1) % 1.0
        fc = fc * img[(pts[..., 1] * h).astype(int) % h, (pts[..., 0] * wd).astype(int) % wd].mean(1)
    return fc


def raster(P, tri, rgb, w, h, bg=(150, 170, 190), tex=None, uv=None):
    """Z-buffered rasteriser: P (n,3) in pixels (x right, y down, z = depth, smaller = nearer). Flat colour rgb (t,3)
    uint8, or with tex (an (h, w, 3) 0..1 image) and uv (n,2): per-pixel texture x rgb (t,3) float modulator."""
    img = np.empty((h, w, 3), np.uint8)
    img[:] = bg
    zb = np.full((h, w), np.inf)
    T = P[tri]
    lo = np.floor(T[:, :, :2].min(1)).astype(int)
    hi = np.ceil(T[:, :, :2].max(1)).astype(int)
    for t in np.nonzero((hi[:, 0] >= 0) & (lo[:, 0] < w) & (hi[:, 1] >= 0) & (lo[:, 1] < h))[0]:
        x0, y0 = max(lo[t, 0], 0), max(lo[t, 1], 0)
        x1, y1 = min(hi[t, 0], w - 1), min(hi[t, 1], h - 1)
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = T[t]
        den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        if abs(den) < 1e-12:
            continue
        X, Y = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        l1 = ((by - cy) * (X - cx) + (cx - bx) * (Y - cy)) / den
        l2 = ((cy - ay) * (X - cx) + (ax - cx) * (Y - cy)) / den
        l3 = 1 - l1 - l2
        inside = (l1 >= -1e-6) & (l2 >= -1e-6) & (l3 >= -1e-6)
        if not inside.any():
            # sub-pixel triangle: still covers its centre pixel (far-away look keeps thin parts visible)
            X, Y = np.array([[int((ax + bx + cx) / 3)]]), np.array([[int((ay + by + cy) / 3)]])
            if not (0 <= X[0, 0] < w and 0 <= Y[0, 0] < h):
                continue
            x0, y0, inside, z = X[0, 0], Y[0, 0], np.array([[True]]), np.array([[(az + bz + cz) / 3]])
            l1, l2, l3 = np.full((1, 1), 1 / 3), np.full((1, 1), 1 / 3), np.full((1, 1), 1 / 3)
        else:
            z = l1 * az + l2 * bz + l3 * cz
        sub = zb[y0:y0 + inside.shape[0], x0:x0 + inside.shape[1]]
        m = inside & (z < sub)
        sub[m] = z[m]
        if tex is None:
            img[y0:y0 + inside.shape[0], x0:x0 + inside.shape[1]][m] = rgb[t]
        else:
            ta, tb, tc = uv[tri[t]]
            u = (l1[m, None] * ta + l2[m, None] * tb + l3[m, None] * tc) % 1.0
            th, tw = tex.shape[:2]
            px = tex[(u[:, 1] * th).astype(int) % th, (u[:, 0] * tw).astype(int) % tw] * rgb[t]
            img[y0:y0 + inside.shape[0], x0:x0 + inside.shape[1]][m] = np.clip(px * 255, 0, 255).astype(np.uint8)
    return img


def render(models, path, size=640, yaw=225.0, pitch=25.0, extent=None, scale=1):
    """Side-by-side oblique views of [(label, model, _dif bytes or None)] (with a _dif: sampled per pixel at its 256 px
    mip through the model's uv, x vertex colour; without: vertex colour only): z-buffered, sun-lit through the engine's
    normal table, one shared scale, each view centred on its own bounding box. scale > 1 renders larger and averages
    down (anti-aliasing); extent = metres across a tile (default: the largest model)."""
    from PIL import Image, ImageDraw
    table = normal_table()
    sun = np.array([0.4, 0.8, 0.45])
    sun /= np.linalg.norm(sun)
    cy, sy, cp, sp = np.cos(np.radians(yaw)), np.sin(np.radians(yaw)), np.cos(np.radians(pitch)), np.sin(np.radians(pitch))
    R = np.array([[cy, 0, -sy], [0, 1, 0], [sy, 0, cy]]) @ np.array([[1, 0, 0], [0, cp, sp], [0, -sp, cp]])
    views = []
    for label, m, tex in models:
        pos, uv, col, w, tri = mesh(m)
        P = pos @ R
        img = texture_small(tex, 256) if tex is not None else None
        fc = face_colours(m) if img is not None else face_colours(m, tex)     # textured: per pixel in raster()
        fn = table[(w[tri] >> 8).astype(int)].mean(1)                   # mean of the corner normals (smooth shading)
        views.append((label, P, tri, fc, fn / np.linalg.norm(fn, axis=1, keepdims=True).clip(1e-9), img, uv))
    span = extent or max(float(np.ptp(v[1][:, :2], 0).max()) for v in views)
    S = size * scale
    s = (S - 40 * scale) / span
    tiles = []
    for label, P, tri, fc, fn, img, uv in views:
        shade = 0.35 + 0.65 * np.clip(fn @ sun, 0, 1)
        c = (P.min(0) + P.max(0)) / 2
        Q = np.stack([S / 2 + (P[:, 0] - c[0]) * s, S / 2 - (P[:, 1] - c[1]) * s, -P[:, 2]], 1)
        if img is None:
            rgb = np.clip(fc * shade[:, None] * 255, 0, 255).astype(np.uint8)
            t = Image.fromarray(raster(Q, tri, rgb, S, S))
        else:
            t = Image.fromarray(raster(Q, tri, fc * shade[:, None], S, S, tex=img, uv=uv))
        if scale > 1:
            t = t.resize((size, size), Image.LANCZOS)
        ImageDraw.Draw(t).text((6, 4), "%s (%d tris)" % (label, len(tri)), fill=(0, 0, 0))
        tiles.append(t)
    img = Image.new("RGB", (size * len(views), size))
    for i, t in enumerate(tiles):
        img.paste(t, (i * size, 0))
    img.save(path)


# ---------------------------------------------------------------- commands
def extract():
    from asset_closure import Store
    from asset_names import aaf_decompress
    from location_clone import DB
    s = Store(DB)
    os.makedirs(os.path.join(VAN, "top"), exist_ok=True)
    for p in (BL_PATH, BL_PATH + ".toc", BLO_PATH):
        where, _, data = s.read(p)
        print(p, where, len(data))
        open(os.path.join(VAN, os.path.basename(p)), "wb").write(data)
    open(os.path.join(VAN, "landmarks_gen.bl.sarc"), "wb").write(
        aaf_decompress(open(os.path.join(VAN, "landmarks_gen.bl"), "rb").read()))
    for name, off, _ in toc_parse(open(os.path.join(VAN, "landmarks_gen.bl.toc"), "rb").read()):
        if off == 0 and name != BLO_PATH:
            where, _, data = s.read(name)
            print(" top-level", name, where, None if data is None else len(data))
            if data:
                p = os.path.join(VAN, "top", name)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "wb").write(data)


def selftest():
    v = Vanilla()
    bad = n = 0
    for name, d, _ in v.entries:
        for dd, where in ((d, "bl"), (v.top.get(name), "top")):
            if dd is None or not name.endswith(".rbm"):
                continue
            n += 1
            if write_model(parse_model(dd)) != dd:
                bad += 1
                print("MISMATCH", where, name)
    print("models: %d/%d identical" % (n - bad, n))
    print("blo:", "identical" if rtpc.build(v.blo) == v.blo_raw else "MISMATCH")
    print("toc:", "identical" if toc_write(v.toc) == v.toc_raw else "MISMATCH")


def cmd_list(rx=""):
    v = Vanilla()
    for n in v.landmarks():
        i = lm_info(n)
        if re.search(rx, i["name"] + " " + i["location"]):
            t = i["world"][3, :3]
            print("%-50s %-70s (%8.1f %7.1f %8.1f) ids=%s" % (i["name"], i["location"], t[0], t[1], t[2], list(i["ids"])))


def show(name):
    v = Vanilla()
    for n in v.landmarks():
        i = lm_info(n)
        if i["name"] != name:
            continue
        rtpc.dump(n)
        stem = stem_of(i["filename"])
        print(v.file(stem + ".lod").decode("latin-1").split()[0])
        m = parse_model(v.file(stem + "_lod1.rbm"))
        pos, uv, col, w, tri = mesh(m)
        print("bbox", m["bbox"], "textures", m["textures"], "material", m["material"].hex())
        print({k: m["attr"][k] for k in ATTR})
        print("verts %d tris %d, colours %s, w low bytes %s" % (len(pos), len(tri), np.unique(col)[:8],
                                                               np.unique(w & 0xFF)))


def stats():
    v = Vanilla()
    rows = []
    for n in v.landmarks():
        i = lm_info(n)
        stem = stem_of(i["filename"])
        m = parse_model(v.file(stem + "_lod1.rbm"))
        pos, uv, col, w, tri = mesh(m)
        rows.append((i["name"], len(i["ids"]), len(pos), len(tri), sorted(set((w & 0xFF).tolist())), len(set(col.tolist())),
                     m["textures"][0] == stem + "_dif.ddsc", m["material"].hex(), m["attr"]["colour"] & 0xFFFFFFFF,
                     m["attr"]["flags"], round(m["attr"]["emissive"], 3)))
    import collections
    print("tris: min %d median %d max %d" % (min(r[3] for r in rows), sorted(r[3] for r in rows)[len(rows) // 2],
                                             max(r[3] for r in rows)))
    print("ids per landmark:", collections.Counter(r[1] for r in rows).most_common(12))
    print("w low-byte sets vs id count (first 25):")
    for r in sorted(rows, key=lambda r: -r[1])[:25]:
        print("  %-48s ids %3d  low bytes %s" % (r[0], r[1], r[4][:12] if len(r[4]) < 13 else (r[4][:6], "...", len(r[4]))))
    print("distinct colour values per model:", collections.Counter(min(r[5], 5) for r in rows))
    print("own dif texture:", collections.Counter(r[6] for r in rows))
    print("material:", collections.Counter(r[7] for r in rows).most_common(5))
    print("attr colour/flags/emissive:", collections.Counter((hex(r[8]), r[9], r[10]) for r in rows).most_common(6))
    print("low byte <= ids:", sum(1 for r in rows if max(r[4]) <= max(r[1], 1)), "/", len(rows))


def main(argv):
    if not argv:
        print(__doc__)
        return
    c, a = argv[0], argv[1:]
    if c == "build":                          # build <spec> <out> [--root DIR] [--jobs N] [--cache DIR]
        kw = {}
        for flag, name, conv in (("--root", "root", str), ("--jobs", "jobs", int), ("--cache", "cache_dir", str)):
            if flag in a:
                i = a.index(flag)
                kw[name] = conv(a[i + 1])
                del a[i:i + 2]
        return build(*a, **kw)
    {"extract": extract, "selftest": selftest, "list": cmd_list, "show": show, "stats": stats, "build": build}[c](*a)


if __name__ == "__main__":
    main(sys.argv[1:])
