"""RBM (render block model) container and the GeneralMK3 block: exact-boundary parser and byte-identical rebuild
(groundwork for writing new models, docs/asset-pipeline.md T7).

Usage (from workspace/):
  python tools/re/rbm.py info <file.rbm> [...]                 header, blocks, counts
  python tools/re/rbm.py scan <db> [--n 400] [--seed 1]       random vanilla meshes from the catalogue: block types, and for
                                                              GeneralMK3-only files: parse ends at EOF + rebuild identical?

Container (checked on vanilla files): u32 5, "RBMDL", u32 version (1, 16, 0), 6 floats bounding box (min xyz, max xyz),
u32 block count at 0x2D, u32 (6 in the samples), then per block u32 type hash + block data; every block ends with
u32 0x89ABCDEF.
GeneralMK3 (0x2cec5ad5) field order from RBM-Importer render_blocks/general_mk3.py (it skips the opaque parts; we keep
them as raw bytes): 41 B, f32 scale, 2 f32 UV1 extent, 2 f32 UV2 extent, 12 B, u32 flags, 28 B, 70 f32 material,
u32 n texture paths + (u32 len, bytes) each, 16 B, u32 nv + nv x (3 s16 snorm pos * scale, u16 bone/pad [, 8 B if
skinned 0x20]), u32 nv2 + nv2 x (2 u16 uv1, 2 u16 uv2, u32 packed normal, u32 packed tangent, f32 colour),
[if flags & (0x8000 destruction | 0x20 skinned): 12 B, u32 n + n x u16 remap], u32 ni + ni x u16 indices, u32 0x89ABCDEF.
Texture paths are stored with the compiled extension (.ddsc), 20 slots, unused ones empty.
"""
import os
import random
import struct
import sys

import numpy as np

GENERAL_MK3 = 0x2CEC5AD5
SKINNED, DESTRUCTION = 0x20, 0x8000


def header(d):
    n = struct.unpack_from("<I", d, 0)[0]
    assert d[4:4 + n] == b"RBMDL", d[:12]
    ver = struct.unpack_from("<3I", d, 4 + n)
    bbox = struct.unpack_from("<6f", d, 16 + n)
    count, unk = struct.unpack_from("<II", d, 40 + n)
    return {"version": ver, "bbox": bbox, "blocks": count, "unk": unk, "data": 48 + n}


def parse_mk3(d, p):
    """Fields of one GeneralMK3 block starting after its type hash; returns (fields, end offset)."""
    f = {}
    take = lambda n: (d[p:p + n], p + n)
    f["pre41"], p = take(41)
    f["scale"], = struct.unpack_from("<f", d, p); p += 4
    f["uv_ext"] = struct.unpack_from("<4f", d, p); p += 16
    f["pre12"], p = take(12)
    f["flags"], = struct.unpack_from("<I", d, p); p += 4
    f["pre28"], p = take(28)
    f["material"], p = take(280)
    n, = struct.unpack_from("<I", d, p); p += 4
    f["textures"] = []
    for _ in range(n):
        ln, = struct.unpack_from("<I", d, p); p += 4
        f["textures"].append(d[p:p + ln]); p += ln
    f["pre16"], p = take(16)
    nv, = struct.unpack_from("<I", d, p); p += 4
    stride = 8 + (8 if f["flags"] & SKINNED else 0)
    f["positions"], p = take(nv * stride)
    f["pos_stride"] = stride
    nv2, = struct.unpack_from("<I", d, p); p += 4
    f["vertdata"], p = take(nv2 * 20)
    f["nv"], f["nv2"] = nv, nv2
    f["remap"] = None
    if f["flags"] & (DESTRUCTION | SKINNED):
        pre, p = take(12)
        rn, = struct.unpack_from("<I", d, p); p += 4
        f["remap"] = (pre, d[p:p + 2 * rn]); p += 2 * rn
    ni, = struct.unpack_from("<I", d, p); p += 4
    f["indices"], p = take(2 * ni)
    f["end"], = struct.unpack_from("<I", d, p); p += 4
    return f, p


def write_mk3(f):
    out = bytearray(f["pre41"])
    out += struct.pack("<f", f["scale"]) + struct.pack("<4f", *f["uv_ext"]) + f["pre12"]
    out += struct.pack("<I", f["flags"]) + f["pre28"] + f["material"]
    out += struct.pack("<I", len(f["textures"]))
    for t in f["textures"]:
        out += struct.pack("<I", len(t)) + t
    out += f["pre16"]
    out += struct.pack("<I", len(f["positions"]) // f["pos_stride"]) + f["positions"]
    out += struct.pack("<I", len(f["vertdata"]) // 20) + f["vertdata"]
    if f["remap"] is not None:
        out += f["remap"][0] + struct.pack("<I", len(f["remap"][1]) // 2) + f["remap"][1]
    out += struct.pack("<I", len(f["indices"]) // 2) + f["indices"] + struct.pack("<I", f["end"])
    return bytes(out)


def blocks(d):
    h = header(d)
    p, out = h["data"], []
    for _ in range(h["blocks"]):
        t, = struct.unpack_from("<I", d, p)
        if t != GENERAL_MK3:
            out.append((t, None, p))
            return h, out, None          # unknown block layout: stop
        f, e = parse_mk3(d, p + 4)
        out.append((t, f, p))
        p = e
    return h, out, p


def rebuild(d):
    h, bl, end = blocks(d)
    out = bytearray(d[:h["data"]])
    for t, f, _ in bl:
        out += struct.pack("<I", t) + write_mk3(f)
    return bytes(out)


# ---------------------------------------------------------------- vertex packing (S3D-M, decoded from vanilla)
# Normal / tangent lane = f32 whose value is M / 256, M = x | y << 8 | z << 16 (each byte = (v + 1) / 2 * 255): exact in
# f32 (M < 2^24). Tangent = normalised dP/du, its handedness in the sign of the f32 (negative = -sign(dot(N x T, dP/dv))),
# checked on 12 random vanilla files (100 % agreement). UV = 2 x s16 / 32767 x the block's uv extent (tiles repeat);
# position = 3 x s16 / 32767 x the block's scale (+ u16 w = 32767); colour lane = f32 bits 0x487FFFFF (white) in 450 of 452 sampled blocks.
COLOUR_WHITE = 0x487FFFFF


def pack_dir(v, negative=None):
    """(k, 3) unit vectors -> u32 lanes; `negative` (k,) bool = the f32 sign (tangent handedness)."""
    b = np.rint((np.clip(np.asarray(v, np.float64), -1.0, 1.0) + 1.0) * 0.5 * 255.0).astype(np.int64)
    m = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
    f = (m / 256.0).astype("<f4")
    if negative is not None:
        f = np.where(np.asarray(negative), -f, f).astype("<f4")
    return f.view("<u4")


def unpack_dir(u):
    """u32 lanes -> ((k, 3) vectors from the bytes (/255 * 2 - 1), (k,) bool negative)."""
    f = np.asarray(u, "<u4").view("<f4").astype(np.float64)
    m = np.rint(np.abs(f) * 256.0).astype(np.int64)
    b = np.stack([m & 255, (m >> 8) & 255, (m >> 16) & 255], 1)
    return b / 255.0 * 2.0 - 1.0, f < 0


POS_DT = np.dtype([("p", "<i2", 3), ("w", "<u2")])
VERT_DT = np.dtype([("uv", "<i2", 4), ("n", "<u4"), ("t", "<u4"), ("c", "<u4")])


def mk3_decode(f):
    """Geometry of a parsed GeneralMK3 block as arrays: pos (n, 3) f64, uv1 / uv2 (n, 2), nrm / tan (n, 3), neg (n,) tangent sign
    flag, colour (n,) u32, idx (m, 3) u16 triangles; plus the raw s16 / lane arrays under "raw" (encode(decode(x)) is the identity)."""
    assert f["pos_stride"] == 8, "skinned blocks are not decoded"
    ps = np.frombuffer(f["positions"], POS_DT)
    vd = np.frombuffer(f["vertdata"], VERT_DT)
    ext = np.asarray(f["uv_ext"], np.float64)
    nrm, _ = unpack_dir(vd["n"])
    tan, neg = unpack_dir(vd["t"])
    return {"pos": ps["p"].astype(np.float64) / 32767.0 * f["scale"],
            "uv1": vd["uv"][:, 0:2].astype(np.float64) / 32767.0 * ext[0:2],
            "uv2": vd["uv"][:, 2:4].astype(np.float64) / 32767.0 * ext[2:4],
            "nrm": nrm, "tan": tan, "neg": neg, "colour": vd["c"].copy(), "w": ps["w"].copy(),
            "idx": np.frombuffer(f["indices"], "<u2").reshape(-1, 3)}


def mk3_encode(f, pos, idx, uv1, uv2, nrm, tan, neg, colour=None, w=None, scale=None, uv_ext=None):
    """The block fields `f` (a template: every opaque part, material and texture list are kept) with new geometry. Positions are
    s16 x `scale` (default: the largest |coordinate|), UVs s16 x `uv_ext` (default: the largest |uv| of each map, at least 1).
    Needs <= 65535 vertices (u16 indices). A template with a destruction remap table (flags & 0x8000) keeps it: only valid for the same vertices."""
    n = len(pos)
    assert n <= 65535 and idx.max(initial=0) < n, "a block holds at most 65535 vertices (u16 indices)"
    pos = np.asarray(pos, np.float64)
    scale = float(scale if scale is not None else max(np.abs(pos).max(initial=0.0), 1e-6))
    uv1, uv2 = np.asarray(uv1, np.float64), np.asarray(uv2, np.float64)
    if uv_ext is None:
        uv_ext = (max(float(np.abs(uv1).max(initial=0.0)), 1.0),) * 2 + (max(float(np.abs(uv2).max(initial=0.0)), 1.0),) * 2
    ext = np.asarray(uv_ext, np.float64)
    scale = np.float32(scale)                        # what the file stores; quantise against it
    ps = np.zeros(n, POS_DT)
    ps["p"] = np.clip(np.rint(pos / float(scale) * 32767.0), -32767, 32767).astype("<i2")
    ps["w"] = 32767 if w is None else w
    vd = np.zeros(n, VERT_DT)
    vd["uv"][:, 0:2] = np.clip(np.rint(uv1 / ext[0:2] * 32767.0), -32767, 32767).astype("<i2")
    vd["uv"][:, 2:4] = np.clip(np.rint(uv2 / ext[2:4] * 32767.0), -32767, 32767).astype("<i2")
    vd["n"] = pack_dir(nrm)
    vd["t"] = pack_dir(tan, neg)
    vd["c"] = COLOUR_WHITE if colour is None else colour
    g = dict(f)
    g.update(scale=float(scale), uv_ext=tuple(float(x) for x in ext), positions=ps.tobytes(), vertdata=vd.tobytes(),
             indices=np.ascontiguousarray(idx, "<u2").tobytes(), nv=n, nv2=n, pos_stride=8)
    return g


def write_file(blocks, bbox, version=(1, 16, 0), unk=6):
    """A whole .rbm: header + (type hash, fields) GeneralMK3 blocks. `blocks` = [(GENERAL_MK3, fields)]; bbox = 6 floats."""
    out = bytearray(struct.pack("<I", 5) + b"RBMDL" + struct.pack("<3I", *version) + struct.pack("<6f", *bbox))
    out += struct.pack("<II", len(blocks), unk)
    for t, f in blocks:
        out += struct.pack("<I", t) + write_mk3(f)
    return bytes(out)


def main(argv):
    if argv[:1] == ["info"]:
        for fn in argv[1:]:
            d = open(fn, "rb").read()
            h, bl, end = blocks(d)
            print(os.path.basename(fn), h["version"], "blocks", h["blocks"], "parsed to", end, "of", len(d))
            for t, f, p in bl:
                if f:
                    print(f"  {t:08x} flags {f['flags']:#x} scale {f['scale']:.3f} verts {f['nv']}/{f['nv2']} tris {len(f['indices']) // 6}"
                          f" textures {[x.decode() for x in f['textures']]} end {f['end']:#x}")
                else:
                    print(f"  {t:08x} (layout not implemented)")
            if end == len(d):
                print("  rebuild identical:", rebuild(d) == d)
        return
    if argv[:1] == ["scan"]:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from asset_closure import Store
        store = Store(argv[1])
        n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 400
        random.seed(int(argv[argv.index("--seed") + 1]) if "--seed" in argv else 1)
        names = [r for (r,) in store.con.execute("SELECT DISTINCT name FROM bentry WHERE name LIKE '%.rbm' AND offset != 0")]
        sample = random.sample(names, min(n, len(names)))
        types, mk3_only, exact, same = {}, 0, 0, 0
        for nm in sample:
            where, info, d = store.read(nm)
            if not d:
                continue
            h = header(d)
            p, ts = h["data"], []
            h2, bl, end = blocks(d)
            ts = [t for t, _, _ in bl]
            for t in ts:
                types[t] = types.get(t, 0) + 1
            if all(t == GENERAL_MK3 for t in ts) and len(ts) == h["blocks"]:
                mk3_only += 1
                exact += end == len(d)
                same += end == len(d) and rebuild(d) == d
        print(f"{len(sample)} meshes; first-failing/encountered block types:",
              ", ".join(f"{t:08x}:{c}" for t, c in sorted(types.items(), key=lambda t: -t[1])))
        print(f"GeneralMK3-only files: {mk3_only}; parse ends at EOF: {exact}; rebuild byte-identical: {same}")
        return
    if argv[:1] == ["selftest"]:
        # every GeneralMK3 mesh of the catalogue (or --n N random ones; --match SQL LIKE): parse -> rebuild identical, and
        # decode -> encode (lanes, s16, uv) -> write_file identical
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from asset_closure import Store
        store = Store(argv[1])
        like = argv[argv.index("--match") + 1] if "--match" in argv else "%"
        names = [r for (r,) in store.con.execute("SELECT DISTINCT name FROM bentry WHERE name LIKE '%.rbm' AND offset != 0 AND name LIKE ?", (like,))]
        if "--n" in argv:
            random.seed(1)
            names = random.sample(names, min(int(argv[argv.index("--n") + 1]), len(names)))
        n = skipped = ok1 = ok2 = skin = 0
        bad = []
        for nm in names:
            d = store.read(nm)[2]
            if not d:
                continue
            h, bl, end = blocks(d)
            if not bl or any(t != GENERAL_MK3 for t, _, _ in bl) or end != len(d):
                skipped += 1
                continue
            n += 1
            ok1 += rebuild(d) == d
            if any(f["pos_stride"] != 8 for _, f, _ in bl):
                skin += 1
                continue
            out = []
            for t, f, _ in bl:
                g = mk3_decode(f)
                out.append((t, mk3_encode(f, g["pos"], g["idx"], g["uv1"], g["uv2"], g["nrm"], g["tan"], g["neg"], g["colour"], g["w"],
                                          scale=f["scale"], uv_ext=f["uv_ext"])))
            e = write_file(out, h["bbox"], h["version"], h["unk"])
            if e == d:
                ok2 += 1
            else:
                bad.append(nm)
        print(f"{len(names)} meshes, {skipped} not GeneralMK3-only; {n} GeneralMK3-only: parse+rebuild identical {ok1}; "
              f"{skin} skinned (geometry not decoded); decode->encode->write_file identical {ok2} of {n - skin}")
        for b in bad[:10]:
            print("  differs:", b)
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
