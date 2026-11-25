"""Edit terrain .streampatch files (hill experiment, see docs/terrain.md).

Usage: python tools/re/terrain_edit.py tint <in.streampatch> <out.streampatch> <r> <g> <b>
    Replace the RGB of TerrainColorTexture with one colour (alpha kept). Geometry is untouched.
       python tools/re/terrain_edit.py bump <in> <out> <world_x> <world_z> <height_m> <sigma_m> [--no-physics] [--no-normals] [--lift-vertices]
    Gaussian hill from the displacement atlas only (max +-64 m incl. existing detail). Widens the render
    bounds, refits the collision bounding volumes (unless --no-physics) and lifts vegetation. A hill that
    crosses a patch edge: run it on every patch it touches with the same world centre.

After any edit, the TerrainPatch block's StreamPatchBlockHeader.MemorySize and the file header's
Size are recomputed (MemorySize = size of the following instance, Size = sum of MemorySizes).
"""
import os
import sys
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "adf"))
from avadf import AdfFile, decode_instance, encode_instances  # noqa: E402


def load(path):
    adf = AdfFile.load(path)
    lib = adf.type_library()
    values = [decode_instance(adf, inst, lib) for inst in adf.instances]
    return adf, lib, values


def save(adf, lib, values, path):
    names = [lib[inst.type_hash].name for inst in adf.instances]
    encode_instances(adf, values, lib)  # first pass: new instance sizes
    for i, name in enumerate(names):
        if name == "StreamPatchBlockHeader":
            values[i]["MemorySize"] = len(adf.instances[i + 1].data)
    header = names.index("StreamPatchFileHeader")
    values[header]["Size"] = sum(v["MemorySize"] for n, v in zip(names, values) if n == "StreamPatchBlockHeader")
    encode_instances(adf, values, lib)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    adf.save(path)


def terrain_patch(adf, lib, values):
    return next(v for inst, v in zip(adf.instances, values) if lib[inst.type_hash].name == "TerrainPatch")


def set_buffer(arr, data):
    """Replace an A[uint8] zlib buffer (compressed like the originals: level 9)."""
    arr.data = zlib.compress(data, 9)


def tint(src, dst, r, g, b):
    adf, lib, values = load(src)
    tex = terrain_patch(adf, lib, values)["TerrainColorTexture"]
    if not tex["Width"]:
        raise SystemExit(f"{src}: no colour texture")
    px = bytearray(zlib.decompress(tex["Data"].data))
    assert len(px) == tex["UncompressedSize"] == tex["Width"] * tex["Height"] * 4
    for i in range(0, len(px), 4):
        px[i:i + 3] = bytes((r, g, b))
    set_buffer(tex["Data"], bytes(px))
    save(adf, lib, values, dst)
    print(f"{dst}: colour {tex['Width']}x{tex['Height']} -> ({r}, {g}, {b}), {os.path.getsize(dst)} bytes")


def _sub(a, b):
    return [a[i] - b[i] for i in range(3)]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def bump(src, dst, wx, wz, height, sigma, physics=True, normals=True, lift_vertices=False):
    """Raise a Gaussian hill (world centre wx/wz, metres) using only the displacement atlas. A negative height
    digs a depression instead.

    Also widens the render bounds that could cull it (TerrainPrimitive W, CullBuckets, mesh BoundingBox),
    refits the collision bounding volumes (terrain_physics.refit) and lifts vegetation instances by the hill
    height at their position. Normals are untouched (normal texture: see `normals`, vertex normals: never).

    lift_vertices: also raise the coarse mesh (Vertices2 Y) by the hill height at each vertex, so the shape is in
    the control mesh (the no-tessellation shadow shaders draw only that) and displacement holds just the residual
    between vertices. Triangles whose vertices moved get fresh W slabs (their plane changed).
    """
    import math
    import struct
    import tempfile
    sys.path.insert(0, os.path.dirname(__file__))
    import terrain_mesh as tm
    import terrain_unpack

    adf, lib, values = load(src)
    with tempfile.TemporaryDirectory() as tmp:
        terrain_unpack.main(src, tmp)
        idx, verts, _, w, h = tm.load(tmp, values[0]["PatchLod"])
    hdr = values[0]
    lod = hdr["PatchLod"]
    size = 512 * 2 ** (lod - 9)
    ox, oz = -16384 + hdr["PatchPositionX"] * size, -16384 + hdr["PatchPositionZ"] * size
    cx, cz = wx - ox, wz - oz
    tp = terrain_patch(adf, lib, values)
    tex = tp["TerrainDisplacementTexture"]
    disp = bytearray(zlib.decompress(tex["Displacement"].data))
    assert (tex["Width"], tex["Height"]) == (w, h)
    hill = lambda x, z: height * math.exp(-((x - cx) ** 2 + (z - cz) ** 2) / (2 * sigma * sigma))
    mesh = tp["TerrainMesh"][0]
    assert not (lift_vertices and normals), "lift_vertices doesn't update the normal texture: use --no-normals"

    # Vertex lift (per Vertices2 position, shared by all Vertices entries that reference it). Y = raw * 4352/65535 - 128.
    lift = {}  # Vertices entry index -> quantised lift (m)
    if lift_vertices:
        vb = zlib.decompress(mesh["Vertices"].data)
        pb = bytearray(zlib.decompress(mesh["Vertices2"].data))
        off, rng, div = tm.XZ_PACK[lod]
        pos_lift = {}
        for pi in range(len(pb) // 12):
            xy, zw = struct.unpack_from("<II", pb, pi * 12)
            x, z = (xy & 0xFFFF) * rng / div + off, (zw & 0xFFFF) * rng / div + off
            rise = hill(x, z)
            if abs(rise) < 0.01:
                continue
            raw = xy >> 16
            nraw = min(65535, max(0, round(raw + rise * 65535 / 4352)))
            pos_lift[pi] = (nraw - raw) * 4352 / 65535
            struct.pack_into("<I", pb, pi * 12, (xy & 0xFFFF) | nraw << 16)
        for vi in range(len(vb) // 8):
            pi = struct.unpack_from("<I", vb, vi * 8)[0]
            if pi in pos_lift:
                lift[vi] = pos_lift[pi]
        set_buffer(mesh["Vertices2"], bytes(pb))

    # Texel -> (undisplaced position, interpolated vertex normal, triangle) for every covered texel.
    # A texel on a shared edge belongs to both triangles: `texel` keeps the first, `tri_texels` lists all.
    texel, tri_texels = {}, {}
    for t in range(len(idx) // 3):
        ia, ib, ic = idx[t * 3:t * 3 + 3]
        a, b, c = verts[ia], verts[ib], verts[ic]
        la, lb, lc = lift.get(ia, 0.0), lift.get(ib, 0.0), lift.get(ic, 0.0)
        (x0, y0), (x1, y1), (x2, y2) = a[2], b[2], c[2]
        den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if den == 0:
            continue
        for j in range(min(y0, y1, y2), max(y0, y1, y2) + 1):
            for i in range(min(x0, x1, x2), max(x0, x1, x2) + 1):
                wa = ((y1 - y2) * (i - x2) + (x2 - x1) * (j - y2)) / den
                wb = ((y2 - y0) * (i - x2) + (x0 - x2) * (j - y2)) / den
                wc = 1 - wa - wb
                if min(wa, wb, wc) < -1e-6:
                    continue
                if (i, j) not in texel:
                    texel[i, j] = ([wa * a[0][k] + wb * b[0][k] + wc * c[0][k] for k in range(3)],
                                   [wa * a[1][k] + wb * b[1][k] + wc * c[1][k] for k in range(3)], t,
                                   wa * la + wb * lb + wc * lc)
                tri_texels.setdefault(t, []).append((i, j))

    # Pass 1: new displacement. Lifting a plane vertically by h = moving it along its unit normal by h * n.y,
    # so d = rise * n.y / |n|^2 (N is not unit length). (Test C used rise / n.y, which smeared steep
    # rock sideways.)
    orig_disp = bytes(disp)
    dval = lambda buf, ij: (struct.unpack_from("<H", buf, (ij[1] * w + ij[0]) * 2)[0] * 2 / 65535 - 1) * tm.disp_range(lod)
    # With lift_vertices, the control mesh already rose by the interpolated vertex lift; displacement only
    # adds the residual (hill curvature between vertices).
    new = {}
    for ij, (p, n, _, vlift) in texel.items():
        rise = hill(p[0], p[2]) - vlift
        nn = sum(x * x for x in n)
        if abs(rise) < 0.01 or nn < 1e-6:
            continue
        d = dval(orig_disp, ij) + rise * n[1] / nn
        new[ij] = min(65535, max(0, round((d / tm.disp_range(lod) + 1) * 65535 / 2)))
    clamped = sum(1 for v in new.values() if v in (0, 65535))
    for (i, j), v in new.items():
        struct.pack_into("<H", disp, (j * w + i) * 2, v)
    set_buffer(tex["Displacement"], bytes(disp))

    def newpos(ij):  # final surface point of a texel
        p, n, _, vlift = texel[ij]
        d = dval(disp, ij)
        return [p[0] + n[0] * d, p[1] + vlift + n[1] * d, p[2] + n[2] * d]

    lifted_tris = {t for t in range(len(idx) // 3) if any(i in lift for i in idx[t * 3:t * 3 + 3])}
    tri_pts = {}
    for t, tl in tri_texels.items():
        if t in lifted_tris or any(ij in new for ij in tl):
            tri_pts[t] = [newpos(ij) for ij in tl]

    # Normal texture: world-space normal in RGB (n * 0.5 + 0.5, Y up; checked against an unmodified patch,
    # median cos 0.988), A kept. Shift each stored normal by the change of the surface normal so the
    # original fine detail survives. Surface normals come from neighbouring texels of the same quad tile.
    quads = zlib.decompress(mesh["QuadInfos"].data)
    quad_of = {}
    for q in range(len(quads) // 24):
        first = struct.unpack_from("<I", quads, q * 24)[0]
        for t in range(first & 0x7FFFFF, (first & 0x7FFFFF) + (first >> 24)):
            quad_of[t] = q
    ntex = tp["TerrainNormalTexture"]
    nbuf = bytearray(zlib.decompress(ntex["NormalTexture"].data))
    assert not ntex["IsGPUCompressed"] and len(nbuf) == w * h * 4

    def unit(v):
        ln = math.sqrt(sum(x * x for x in v)) or 1
        return [x / ln for x in v]

    def surface_normal(ij, buf):
        i, j = ij
        q = quad_of[texel[ij][2]]
        pos = lambda k: [texel[k][0][m] + texel[k][1][m] * dval(buf, k) for m in range(3)]
        same = lambda k: k in texel and quad_of[texel[k][2]] == q
        u1, u0 = ((i + 1, j) if same((i + 1, j)) else ij), ((i - 1, j) if same((i - 1, j)) else ij)
        v1, v0 = ((i, j + 1) if same((i, j + 1)) else ij), ((i, j - 1) if same((i, j - 1)) else ij)
        if u1 == u0 or v1 == v0:
            return None
        du = _sub(pos(u1), pos(u0))
        dv = _sub(pos(v1), pos(v0))
        n = unit(_cross(du, dv))
        if sum(n[k] * texel[ij][1][k] for k in range(3)) < 0:  # tiles can be mirrored: orient like the vertex normal
            n = [-x for x in n]
        return n

    affected = {(i + di, j + dj) for (i, j) in new for di in (-1, 0, 1) for dj in (-1, 0, 1)} & texel.keys()
    if not normals:
        affected = set()
    renormed = 0
    for ij in affected:
        n_old, n_new = surface_normal(ij, orig_disp), surface_normal(ij, disp)
        if n_old is None or n_new is None:
            continue
        o = (ij[1] * w + ij[0]) * 4
        stored = [nbuf[o + k] / 127.5 - 1 for k in range(3)]
        out = unit([stored[k] + n_new[k] - n_old[k] for k in range(3)])
        nbuf[o:o + 3] = bytes(min(255, max(0, round((x + 1) * 127.5))) for x in out)
        renormed += 1
    set_buffer(ntex["NormalTexture"], bytes(nbuf))

    # Pass 2: widen the bounds of every triangle whose surface moved (up or down), from all of its moved texels.
    # W slab (verified on unmodified patches): MinW = -min(n.P), MaxW = -max(n.P) (so MinW > MaxW),
    # n = normalised cross(b-a, c-a) from the winding, never flipped. Margin 3 m for bilinear filtering
    # between texels (1 m left 1.9 m overshoots).
    prims = mesh["TerrainPrimitive"]
    quad_top, quad_bottom = {}, {}
    for t, pts in tri_pts.items():
        a, b, c = ([verts[i][0][0], verts[i][0][1] + lift.get(i, 0.0), verts[i][0][2]] for i in idx[t * 3:t * 3 + 3])
        n = _cross(_sub(b, a), _sub(c, a))
        ln = math.sqrt(sum(x * x for x in n)) or 1
        n = [x / ln for x in n]
        dots = [sum(n[k] * q[k] for k in range(3)) for q in pts]
        if t in lifted_tris:  # plane changed, so the old W is meaningless; 4 m margin (vanilla vs our sampler: <= 3 m)
            for key in ("MaxW", "DetailMaxW"):
                prims[t][key] = -(max(dots) + 4)
            for key in ("MinW", "DetailMinW"):
                prims[t][key] = -(min(dots) - 4)
            q = quad_of[t]
            quad_top[q] = max(quad_top.get(q, -1e9), max(p[1] for p in pts))
            quad_bottom[q] = min(quad_bottom.get(q, 1e9), min(p[1] for p in pts))
            continue
        for key in ("MaxW", "DetailMaxW"):
            prims[t][key] = min(prims[t][key], -(max(dots) + 3))
        for key in ("MinW", "DetailMinW"):
            prims[t][key] = max(prims[t][key], -(min(dots) - 3))
        q = quad_of[t]
        quad_top[q] = max(quad_top.get(q, -1e9), max(p[1] for p in pts))
        quad_bottom[q] = min(quad_bottom.get(q, 1e9), min(p[1] for p in pts))
    top, bottom = max(quad_top.values()), min(quad_bottom.values())
    for bucket in tp["CullingInfo"]["CullBuckets"]:
        members = [q for q in tp["CullingInfo"]["QuadBuffer"][bucket["Start"]:bucket["Start"] + bucket["Count"]]
                   if q in quad_top]
        if members:
            bucket["AABBMax"][1] = max(bucket["AABBMax"][1], math.ceil(max(quad_top[q] for q in members) + 1))
            bucket["AABBMin"][1] = min(bucket["AABBMin"][1], math.floor(min(quad_bottom[q] for q in members) - 1))
    bb = mesh["BoundingBox"]
    bb[4] = max(bb[4], math.ceil(top + 1))
    bb[1] = min(bb[1], math.floor(bottom - 1))
    touched_quads = quad_top

    # Per-quad bounding sphere (QuadInfos +16, the GPU's m_QuadBoundingInfo, used for frustum culling in
    # cs_volumetricterraincalculatetriangles): bits 0-7 / 20-27 centre X / Z in `unit` m +64 (patch-local),
    # bits 8-19 centre Y in `unit` m (world), bits 28-31 radius (n+1) * sqrt(3) * unit, with unit = 4 * 2^(lod-9)
    # (fitted on vanilla LOD 9-12: every quad surface lies inside its sphere). Stale spheres cull the hill when
    # looking up.
    qbuf = bytearray(quads)
    tris_of_quad = {}
    for t, q in quad_of.items():
        tris_of_quad.setdefault(q, []).append(t)
    unit = 4 * 2 ** (lod - 9)
    unit_r = unit * math.sqrt(3)
    too_big = 0
    for q in touched_quads:
        pts = [newpos(ij) for t in tris_of_quad[q] for ij in tri_texels.get(t, ())]
        lo = [min(p[k] for p in pts) for k in range(3)]
        hi = [max(p[k] for p in pts) for k in range(3)]
        c = [round((lo[k] + hi[k]) / 2 / unit) for k in range(3)]
        r = max(math.dist(p, [c[0] * unit, c[1] * unit, c[2] * unit]) for p in pts) + 0.5  # margin: bilinear filtering
        n = max(0, math.ceil(r / unit_r) - 1)
        if n > 15:
            too_big += 1
            n = 15
        qx, qz = c[0] + 64, c[2] + 64  # not cx/cz: `hill` reads those (closure) for the vegetation pass below
        assert 0 <= qx < 256 and 0 <= qz < 256 and 0 <= c[1] < 4096, (q, c)
        struct.pack_into("<I", qbuf, q * 24 + 16, qx | c[1] << 8 | qz << 20 | n << 28)
    if too_big:
        print(f"WARNING: {too_big} quads need a bounding sphere > {16 * unit_r:.0f} m; they may still be culled")
    set_buffer(mesh["QuadInfos"], bytes(qbuf))

    # Collision: grow the leaf boxes of the raised triangles (2 m margin), refit the tree, recompress.
    phys = [v for inst, v in zip(adf.instances, values) if lib[inst.type_hash].name == "PhysicsStreamPatchType"]
    phys_note = "no physics block"
    if phys and physics:
        import terrain_physics
        pv = phys[0]
        raw = zlib.decompress(pv["ResourceContainer"].data)
        assert len(raw) == pv["ResourceContainerSizeUnpacked"]
        pf = terrain_physics.Packfile(raw)
        key_of = {t: k for k, t in enumerate(pf.primitive_triangles(quads))}
        grow = {}
        for t, pts in tri_pts.items():
            if t in key_of:
                grow[key_of[t]] = ([min(p[k] for p in pts) - 2 for k in range(3)],
                                   [max(p[k] for p in pts) + 2 for k in range(3)])
        changed = terrain_physics.refit(pf, grow)
        assert len(pf.d) == len(raw)
        set_buffer(pv["ResourceContainer"], bytes(pf.d))
        phys_note = f"collision: {len(grow)} leaves grown, {changed} tree nodes re-encoded"
    elif phys:
        phys_note = "collision untouched (--no-physics)"

    # Vegetation: absolute heights (Y = world m * 4096, 24 bit) in 128 m tiles (LOD 7), lift by the hill height.
    lifted = 0
    for inst, v in zip(adf.instances, values):
        if lib[inst.type_hash].name != "InstanceDataPatch":
            continue
        tx, tz = -16384 + v["PatchX"] * 128, -16384 + v["PatchZ"] * 128
        for layer in v["InstanceDataLayers"]:
            top_rise, low_rise = 0.0, 0.0
            for it in layer["Instances"]:
                rise = hill(tx + it["X"] / 65536 * 128 - ox, tz + it["Z"] / 65536 * 128 - oz)
                if abs(rise) >= 0.01:
                    it["Y"] = min((1 << 24) - 1, max(0, it["Y"] + round(rise * 4096)))
                    top_rise, low_rise = max(top_rise, rise), min(low_rise, rise)
                    lifted += 1
            layer["BoundingMax"][1] += top_rise
            layer["BoundingMin"][1] += low_rise
    save(adf, lib, values, dst)
    print(f"{dst}: {len(new)} texels moved (clamped {clamped}), {len(touched_quads)} quads, "
          f"surface {bottom - 1024:.1f}..{top - 1024:.1f} m above sea; {len(lift)} vertices lifted; {renormed} normals updated; {phys_note}; "
          f"{lifted} plants moved")


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "tint":
        tint(args[0], args[1], *map(int, args[2:5]))
    elif cmd == "bump":
        bump(args[0], args[1], *map(float, args[2:6]), physics="--no-physics" not in args,
             normals="--no-normals" not in args, lift_vertices="--lift-vertices" in args)
    else:
        sys.exit(__doc__)
