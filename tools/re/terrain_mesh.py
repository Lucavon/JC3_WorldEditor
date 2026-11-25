"""Decode terrain .streampatch geometry: bounds check and OBJ export.

Usage: python tools/re/terrain_mesh.py check <unpacked_dir> <lod>
           rebuild the displaced surface of an unpacked patch (terrain_unpack.py) and print its bounds
           (compare with the collision AABB)
       python tools/re/terrain_mesh.py obj <out_dir> <patch.streampatch> [...] [--origin X Z] [--step N]
           tessellated OBJ per patch for Blender (see export())

Decoding (see docs/terrain.md):
  Vertices  (8 B):  u32 index into Vertices2, u16 u, u16 v (texel = floor(raw * texSize / 65536))
  Vertices2 (12 B): u16 X, u16 Y, u16 Z, u16 0, s8 nx, s8 ny, s8 nz, u8 ?
  X/Z local  = raw * range / 65535 + offset   (per-LOD table, LOD 9 uses / 65536)
  Y world    = raw * 4352 / 65535 - 128
  displaced  = P + N * ((disp * 2 / 65535 - 1) * 64 * 2^(lod-9))   (N = interpolated s8 normal / 127, not normalised)
"""
import json
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import terrain_unpack  # noqa: E402
import worldlayout  # noqa: E402

XZ_PACK = {9: (-128.0, 1024.0, 65536.0), 10: (-256.0, 1536.0, 65535.0), 11: (-512.0, 3072.0, 65535.0),
           12: (-1024.0, 6144.0, 65535.0), 13: (-2048.0, 12288.0, 65535.0)}
DISP_RANGE = 64.0  # at LOD 9; scales with the LOD, see disp_range()


def disp_range(lod):
    """Displacement half-range in metres: 64 * 2^(lod-9). Construct (0x1410ca280) feeds the GPU 128 * 2^(lod-9) and
    -64 * 2^(lod-9) (constants 0x14233b80c / 0x14235c77c); fits vanilla LOD 11/12 against LOD 9 (2026-10-17)."""
    return DISP_RANGE * 2 ** (lod - 9)


def s8(b):
    return b - 256 if b > 127 else b


def mesh_arrays(ib, vb, pb, idx_size, lod, w, h):
    """Decode the three mesh buffers (inflated Indices, Vertices, Vertices2) into numpy arrays: (idx int64 (3 * triangles,), pos float64 (n, 3),
    nrm float64 (n, 3), tc int64 (n, 2)), element for element what load() lists (same operations in the same order, so the same floats)."""
    idx = np.frombuffer(ib, "<u2" if idx_size == 2 else "<u4", len(ib) // idx_size).astype(np.int64)
    v = np.frombuffer(vb, "<u4", len(vb) // 8 * 2).reshape(-1, 2).astype(np.int64)
    p = np.frombuffer(pb, "<u4", len(pb) // 12 * 3).reshape(-1, 3)[v[:, 0]].astype(np.int64)
    xy, zw, n, uv = p[:, 0], p[:, 1], p[:, 2], v[:, 1]
    off, rng, div = XZ_PACK[lod]
    pos = np.empty((len(v), 3))
    pos[:, 0] = (xy & 0xffff) * rng / div + off
    pos[:, 1] = (xy >> 16) * 4352 / 65535 - 128
    pos[:, 2] = (zw & 0xffff) * rng / div + off
    nrm = np.empty((len(v), 3))
    for c in range(3):
        b = (n >> (8 * c)) & 255
        nrm[:, c] = np.where(b > 127, b - 256, b) / 127
    tc = np.stack([(uv & 0xffff) * w // 65536, (uv >> 16) * h // 65536], axis=1)
    return idx, pos, nrm, tc


def listed(idx, pos, nrm, tc):
    """mesh_arrays' result as load() returns it: (idx tuple, verts [(pos, nrm, texel)] tuples)."""
    return tuple(idx.tolist()), [(tuple(a), tuple(b), tuple(c)) for a, b, c in zip(pos.tolist(), nrm.tolist(), tc.tolist())]


def load(d, lod):
    def rd(n):
        with open(os.path.join(d, n), "rb") as f:
            return f.read()
    with open(os.path.join(d, "summary.json")) as f:
        summary = json.load(f)
    tp = next(v for k, v in summary.items() if k.endswith("TerrainPatch"))
    tex = tp["textures"]["TerrainDisplacementTexture"]
    w, h = tex["Width"], tex["Height"]
    idx, verts = listed(*mesh_arrays(rd("mesh0_Indices.bin"), rd("mesh0_Vertices.bin"), rd("mesh0_Vertices2.bin"), tp["meshes"][0]["IndexTypeSize"], lod, w, h))
    return idx, verts, rd("TerrainDisplacementTexture.bin"), w, h


def from_unpacked(u, lod):
    """load() for a patch read in memory (terrain_unpack.read): the same (idx, verts, disp, w, h), no folder."""
    tp = u.first("TerrainPatch")
    tex = tp["TerrainDisplacementTexture"]
    w, h = tex["Width"], tex["Height"]
    idx, verts = listed(*mesh_arrays(u.bufs["mesh0_Indices"], u.bufs["mesh0_Vertices"], u.bufs["mesh0_Vertices2"], tp["TerrainMesh"][0]["IndexTypeSize"], lod, w, h))
    return idx, verts, u.bufs["TerrainDisplacementTexture"], w, h


def displaced(idx, verts, disp, w, h, rng=DISP_RANGE):
    """Yield one displaced point per texel covered by each triangle (barycentric over texel coords)."""
    for t in range(len(idx) // 3):
        a, b, c = (verts[i] for i in idx[t * 3:t * 3 + 3])
        steps = max(1, max(abs(p[2][k] - q[2][k]) for p, q in ((a, b), (b, c), (c, a)) for k in (0, 1)))
        for i in range(steps + 1):
            for j in range(steps + 1 - i):
                wa, wb = i / steps, j / steps
                wc = 1 - wa - wb
                lerp = lambda k, f: wa * a[k][f] + wb * b[k][f] + wc * c[k][f]
                tx, ty = int(lerp(2, 0) + 0.5), int(lerp(2, 1) + 0.5)
                raw = struct.unpack_from("<H", disp, (min(ty, h - 1) * w + min(tx, w - 1)) * 2)[0]
                dd = (raw * 2 / 65535 - 1) * rng
                yield tuple(lerp(0, f) + lerp(1, f) * dd for f in range(3))


def check(d, lod):
    idx, verts, disp, w, h = load(d, int(lod))
    pts = list(displaced(idx, verts, disp, w, h, disp_range(int(lod))))
    xs, ys, zs = ([p[k] for p in pts] for k in range(3))
    print(f"{d}: {len(idx) // 3} tris, {len(verts)} verts, {len(pts)} samples; "
          f"X {min(xs):.2f}..{max(xs):.2f} Y {min(ys):.2f}..{max(ys):.2f} Z {min(zs):.2f}..{max(zs):.2f}")


def patch_origin(lod, x, z):
    size = 512 * 2 ** (lod - 9)
    return worldlayout.patch_origin(x, z, size)


def bilinear_u16(buf, w, h, x, y):
    """Sample a u16 texture at texel coordinate (x, y), texel centres at integers, clamped."""
    x = min(max(x, 0.0), w - 1.0)
    y = min(max(y, 0.0), h - 1.0)
    x0, y0 = int(x), int(y)
    x1, y1 = min(x0 + 1, w - 1), min(y0 + 1, h - 1)
    fx, fy = x - x0, y - y0
    g = lambda i, j: struct.unpack_from("<H", buf, (j * w + i) * 2)[0]
    return (g(x0, y0) * (1 - fx) + g(x1, y0) * fx) * (1 - fy) + (g(x0, y1) * (1 - fx) + g(x1, y1) * fx) * fy


def export(path, out_dir, origin, step):
    """One OBJ per patch, tessellated at displacement-texel resolution (every `step` texels), bilinearly
    displaced like the domain shader (filter mode assumed), shared vertices merged, vertex colours from
    TerrainColorTexture (RGBA). Frame: X/Z = world - origin, Y = height - 1024, Y up."""
    name = os.path.splitext(os.path.basename(path))[0]
    _, lod, px, pz = name.split("_")
    lod, px, pz = int(lod), int(px), int(pz)
    u = terrain_unpack.read(path)
    idx, verts, disp, w, h = from_unpacked(u, lod)
    ct = u.first("TerrainPatch")["TerrainColorTexture"]
    color = u.bufs["TerrainColorTexture"]
    cw, ch = ct["Width"], ct["Height"]
    ox, oz = patch_origin(lod, px, pz)
    ox -= origin[0]
    oz -= origin[1]

    vmap, vlist, faces = {}, [], []

    def vertex(p, tx, ty):
        key = (round(p[0], 2), round(p[1], 2), round(p[2], 2))
        if key not in vmap:
            rgb = (0.5, 0.5, 0.5)
            if cw and color:
                cx = min(max(int(tx * cw / w), 0), cw - 1)
                cy = min(max(int(ty * ch / h), 0), ch - 1)
                r, g, b, _ = color[(cy * cw + cx) * 4:(cy * cw + cx) * 4 + 4]  # RGBA (checked visually)
                rgb = (r / 255, g / 255, b / 255)
            vmap[key] = len(vlist) + 1
            vlist.append((p[0] + ox, p[1] - 1024, p[2] + oz) + rgb)
        return vmap[key]

    for t in range(len(idx) // 3):
        a, b, c = (verts[i] for i in idx[t * 3:t * 3 + 3])
        span = max(abs(p[2][k] - q[2][k]) for p, q in ((a, b), (b, c), (c, a)) for k in (0, 1))
        n = max(1, round(span / step))
        grid = {}
        for i in range(n + 1):
            for j in range(n + 1 - i):
                wa, wb = i / n, j / n
                wc = 1 - wa - wb
                lerp = lambda k, f: wa * a[k][f] + wb * b[k][f] + wc * c[k][f]
                tx, ty = lerp(2, 0), lerp(2, 1)
                dd = (bilinear_u16(disp, w, h, tx, ty) * 2 / 65535 - 1) * disp_range(lod)
                p = tuple(lerp(0, f) + lerp(1, f) * dd for f in range(3))
                grid[i, j] = vertex(p, tx, ty)
        for i in range(n):
            for j in range(n - i):
                faces.append((grid[i, j], grid[i + 1, j], grid[i, j + 1]))
                if i + j + 1 < n:
                    faces.append((grid[i + 1, j], grid[i + 1, j + 1], grid[i, j + 1]))

    out = os.path.join(out_dir, name + ".obj")
    with open(out, "w") as f:
        f.write(f"# {name}: LOD {lod}, patch ({px}, {pz}); X/Z = world - origin {origin}, Y = height - 1024\n")
        f.write(f"o {name}\n")
        for v in vlist:
            f.write("v %.3f %.3f %.3f %.3f %.3f %.3f\n" % v)
        for fa in faces:
            f.write("f %d %d %d\n" % fa)
    ys = [v[1] for v in vlist]
    print(f"{out}: {len(vlist)} verts, {len(faces)} faces, height {min(ys):.1f}..{max(ys):.1f} m above sea level")


def obj_main(argv):
    step, origin, files = 1, None, []
    it = iter(argv[1:])
    for a in it:
        if a == "--step":
            step = int(next(it))
        elif a == "--origin":
            origin = (float(next(it)), float(next(it)))
        else:
            files.append(a)
    if origin is None:
        _, lod, px, pz = os.path.splitext(os.path.basename(files[0]))[0].split("_")
        origin = patch_origin(int(lod), int(px), int(pz))
    os.makedirs(argv[0], exist_ok=True)
    for path in files:
        export(path, argv[0], origin, step)



if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "check":
        check(*args)
    elif cmd == "obj":
        obj_main(args)
    else:
        sys.exit(__doc__)
