"""Location static collision (`<loc>.pfs`): reader, vanilla-identical writer, and new files from any shapes.

Usage (from workspace/):
  python tools/re/pfs.py info <file.pfs|vanilla path>        body, root compound, instances, child shapes
  python tools/re/pfs.py selftest [N]                         parse + rebuild N vanilla .pfs (all if omitted) byte for byte

File: 'PFX\\0', u32 1, 1, 3, zeros to 0x44, then a Havok 2014.1 packfile (x64). Data section:
  0x000 hkRootLevelContainer ("PhysicsData" -> hknpPhysicsSceneData), hknpPhysicsSceneData -> hknpPhysicsSystemData
        (1 material, no motions, 1 hknpBodyCinfo: m_shape = the root, position +0x30 = location origin, orientation +0x40;
        referencedObjects = [root]); no hkxScene, no names.
  root  hknpStaticCompoundShape (0xd0 header; instances = hkFreeListArray at +0x60 -> inline at +0xd0, 128 B each;
        AABB +0x80; m_shapeData +0xc0), then every child shape graph (pfxc.shape_block) in first-use order, then the
        root's hknpStaticCompoundShapeData (hkcdStaticTree BVH over the instances, terrain_physics Codec3Axis6).
hknpShapeInstance (128 B): 4x4 transform rows; the w lanes carry 0.5f | u32 low bits: row 0 flags (hknpShapeInstance::Flags:
  HAS_TRANSLATION 2, HAS_ROTATION 4, HAS_SCALE 8, IS_ENABLED 64), row 2 the child shape's size in bytes, row 3 the
  instance's leaf node in the BVH; +0x40 scale (x, y, z, 1), +0x50 shape pointer, +0x58 u32 0xffffffff.
"""
import math
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hkpackfile  # noqa: E402
import pfxc  # noqa: E402

MAGIC = b"\x57\xe0\xe0\x57\x10\xc0\xc0\x10"
INST = 128
ROOT_HEAD = 0xd0


class Model:
    """Everything a .pfs is rebuilt from: the wrapper head, the data before the root shape (with its fixups and
    objects), the root header, the instances (raw 128 B + child index), the child shape blocks and the root's BVH data."""


def parse(d):
    assert d[:4] == b"PFX\0" and d.find(MAGIC) == 0x44, "not a .pfs"
    m = Model()
    m.head, pk = d[:0x44], d[0x44:]
    pf = m.pf = hkpackfile.Packfile(pk)
    B = pf.base
    data = pk[B:B + pf.data.lf]
    root, cinfo = pfxc.body_shape(pf)
    m.cinfo = cinfo
    cls = dict(pf.objs)
    assert cls[root] == "hknpStaticCompoundShape", cls[root]
    m.prefix = data[:root]
    m.pre_local = [x for x in pf.local if x[0] < root]
    m.pre_glob = [x for x in pf.glob if x[0] < root]
    m.pre_virt = [x for x in pf.objs if x[0] < root]
    assert all(c < root or c == root for _, c in m.pre_local) and all(c <= root for _, _, c in m.pre_glob)
    m.root_head = data[root:root + ROOT_HEAD]
    n = struct.unpack_from("<i", data, root + 0x68)[0]
    assert pf.ptr.get(root + 0x60) == root + ROOT_HEAD, "instances not inline"
    first_free = struct.unpack_from("<i", data, root + 0x70)[0]
    assert first_free == -1, ("free list in use", first_free)
    p = root + ROOT_HEAD
    m.inst, children = [], []
    for k in range(n):
        s = pf.ptr[p + INST * k + 0x50]
        if s not in children:
            children.append(s)
        m.inst.append([bytearray(data[p + INST * k:p + INST * (k + 1)]), children.index(s)])
    q = p + INST * n
    m.blocks = []
    for s in children:
        assert s == q, ("child shapes not in first-use order", hex(s), hex(q))
        b = pfxc.shape_block(pk, s)
        m.blocks.append(b)
        q += len(b[0])
    sd = pf.ptr[root + 0xc0]
    assert sd == q, ("BVH data not after the children", hex(sd), hex(q))
    assert cls[sd] == "hknpStaticCompoundShapeData" and pf.ptr[sd + 0x10] == sd + 0x40
    m.sd = data[sd:]
    m.root = root
    return m


def build(m):
    """Packfile + wrapper bytes from a Model (fixup tables in vanilla order: the prefix's, the root's (local: instance
    array; global: the instances' shape pointers, then the BVH pointer), each child block's in its own table order, local
    last the BVH node array; objects by offset)."""
    root = len(m.prefix)
    p = root + ROOT_HEAD
    starts, q = [], p + INST * len(m.inst)
    for b in m.blocks:
        starts.append(q)
        q += len(b[0])
    sd = q
    data = m.prefix + bytes(m.root_head) + b"".join(bytes(r) for r, _ in m.inst) + b"".join(b[0] for b in m.blocks) + m.sd
    loc = list(m.pre_local) + [(root + 0x60, p)]
    glo = list(m.pre_glob) + [(p + INST * k + 0x50, 2, starts[c]) for k, (_, c) in enumerate(m.inst)] + [(root + 0xc0, 2, sd)]
    virt = list(m.pre_virt) + [(root, "hknpStaticCompoundShape")]
    sigs = {}
    for b, s in zip(m.blocks, starts):
        loc += [(a + s, c + s) for a, c in b[1]]
        glo += [(a + s, sec, c + s) for a, sec, c in b[2]]
        virt += [(o + s, n) for o, n in b[3]]
        sigs.update(b[4])
    loc += [(sd + 0x10, sd + 0x40)]
    virt += [(sd, "hknpStaticCompoundShapeData")]
    virt.sort()
    return m.head + pfxc._tables(m.pf, data, loc, glo, virt, sigs)


# ---------------------------------------------------------------- generated fields
F32_HALF = 0x3f000000
HAS_TRANSLATION, HAS_ROTATION, HAS_SCALE, IS_ENABLED = 2, 4, 8, 64
SIZE_OF = {"hknpStaticCompoundShape": 0xb0, "hknpDynamicCompoundShape": 0xb0, "hknpCompressedMeshShape": 0x90}


def shape_size(block):
    """Instance row-2 value: the child's runtime size (convex shapes: the object with its inline arrays; compounds 0xb0)."""
    objs = block[3]
    cls = objs[0][1]
    if cls in SIZE_OF:
        return SIZE_OF[cls]
    return (objs[1][0] if len(objs) > 1 else len(block[0])) - objs[0][0]


def instance_bytes(M, size, leaf, enabled=True):
    """128-byte hknpShapeInstance for a 4x4 row-vector transform M (rows 0-2 basis, row 3 translation; scale 1)."""
    M = np.asarray(M, np.float64)
    R, t = M[:3, :3], M[3, :3]
    rows = np.zeros((4, 4), "<f4")
    rows[:3, :3], rows[3, :3] = R, t
    out = bytearray(rows.tobytes())
    # vanilla leaves HAS_ROTATION off for near-identity bases (largest deviation seen without it 4.6e-4, smallest with
    # it 6.1e-3, 9,899 instances in 40 files)
    fl = (IS_ENABLED if enabled else 0) | (HAS_TRANSLATION if np.any(rows[3, :3] != 0) else 0) | \
        (HAS_ROTATION if np.abs(R - np.eye(3)).max() > 1e-3 else 0)
    struct.pack_into("<I", out, 12, F32_HALF | fl)
    struct.pack_into("<I", out, 44, F32_HALF | size)
    struct.pack_into("<I", out, 60, F32_HALF | leaf)
    out += struct.pack("<4f", 1, 1, 1, 1) + bytes(8) + b"\xff\xff\xff\xff" + bytes(0x24)
    assert len(out) == INST
    return out


def poly_fields(raw, off):
    """hknpConvexPolytopeShape fields (pfxc.build_polytope input) of the object at `off` in block bytes `raw`."""
    flags, nkb, disp, radius, user = struct.unpack_from("<HBBfQ", raw, off + 0x10)

    def rel(at, item):
        n, o = struct.unpack_from("<HH", raw, off + at)
        return raw[off + at + o:off + at + o + n * item]
    vb, pb, fb, ib = rel(0x30, 16), rel(0x40, 16), rel(0x44, 4), rel(0x48, 1)
    return {"flags": flags, "nkb": nkb, "dispatch": disp, "radius": radius, "user": user,
            "verts": np.frombuffer(vb, "<f4").reshape(-1, 4), "planes_raw": pb,
            "faces": [struct.unpack_from("<HBB", fb, 4 * k) for k in range(len(fb) // 4)], "indices": list(ib)}


def block_points(block, off=0):
    """All convex vertices of a shape block in the shape's own space, and the largest convex radius."""
    raw, loc, glo, objs, _ = block
    cls = dict(objs)
    ptr = {a: c for a, c in loc}
    ptr.update({a: c for a, _, c in glo})

    def rec(o):
        c = cls[o]
        if c == "hknpConvexPolytopeShape":
            p = poly_fields(raw, o)
            return np.asarray(p["verts"], np.float64)[:, :3], p["radius"]
        if c == "hknpConvexShape":                 # vertices only (same hkRelArray at +0x30)
            radius = struct.unpack_from("<f", raw, o + 0x14)[0]
            nv, ov = struct.unpack_from("<HH", raw, o + 0x30)
            return np.frombuffer(raw, "<f4", 4 * nv, o + 0x30 + ov).reshape(-1, 4)[:, :3].astype(np.float64), radius
        if c in ("hknpStaticCompoundShape", "hknpDynamicCompoundShape"):
            n = struct.unpack_from("<i", raw, o + 0x68)[0]
            ia = ptr[o + 0x60]
            pts, r = [], 0.0
            for k in range(n):
                M = np.frombuffer(raw, "<f4", 16, ia + INST * k).reshape(4, 4).astype(np.float64)
                P, rr = rec(ptr[ia + INST * k + 0x50])
                pts.append(P @ M[:3, :3] + M[3, :3])
                r = max(r, rr)
            return np.vstack(pts), r
        raise ValueError(f"no points for {c}")
    return rec(off)


def tree(boxes):
    """BVH over instance AABBs [(min3, max3)] -> (nodes bytes, leaf node per instance, domain (min3, max3))."""
    import terrain_physics
    if len(boxes) == 1:                            # build_tree needs no special case, but keep the domain = the box
        pass
    return terrain_physics.build_tree([(list(map(float, a)), list(map(float, b))) for a, b in boxes])


def _aabb(lo, hi):
    return struct.pack("<8f", *lo, 0.0, *hi, 0.0)


def compound_parts(header, inst, sd_head, boxes, tree_nodes=None):
    """Shared by both levels: header with count / key bits / AABB, instance leaf indices, BVH data bytes."""
    n = len(inst)
    nodes, leaf, dom = tree(boxes) if tree_nodes is None else tree_nodes
    h = bytearray(header)
    h[0x12] = n.bit_length()
    struct.pack_into("<iI", h, 0x68, n, 0x80000000 | n)
    struct.pack_into("<i", h, 0x70, -1)
    h[0x80:0xa0] = _aabb(*dom)
    for k, r in enumerate(inst):
        struct.pack_into("<I", r, 60, F32_HALF | leaf[k])
    sd = bytearray(sd_head[:0x40])
    struct.pack_into("<iI", sd, 0x18, 2 * n - 1, 0x80000000 | (2 * n - 1))
    sd[0x20:0x40] = _aabb(*dom)
    sd += nodes
    sd += b"\x7f" * (-len(sd) % 16)
    return bytes(h), bytes(sd)


def box_of(points, radius, M):
    P = points @ np.asarray(M, np.float64)[:3, :3] + np.asarray(M, np.float64)[3, :3]
    return P.min(0) - radius, P.max(0) + radius


def new_pfs(template, children, position, quat=(0.0, 0.0, 0.0, 1.0)):
    """New .pfs: the body / material / root header of vanilla file `template` (bytes) with a root compound of
    `children` = [(shape block, 4x4 transform relative to the body)]; equal blocks are stored once. position / quat:
    the body pose (the location origin; .pfic origin). BVH from terrain_physics.build_tree, AABBs from the vertices."""
    m = parse(template)
    pre = bytearray(m.prefix)
    struct.pack_into("<4f4f", pre, m.cinfo + 0x30, *position[:3], 1.0, *quat)
    m.prefix = bytes(pre)
    blocks, inst, boxes = [], [], []
    for b, M in children:
        key = b[0], tuple(b[1]), tuple(b[2])
        idx = next((i for i, x in enumerate(blocks) if (x[0], tuple(x[1]), tuple(x[2])) == key), None)
        if idx is None:
            blocks.append(b)
            idx = len(blocks) - 1
        P, r = block_points(blocks[idx])
        boxes.append(box_of(P, r, M))
        inst.append([instance_bytes(M, shape_size(blocks[idx]), 0), idx])
    m.root_head, m.sd = compound_parts(m.root_head, [r for r, _ in inst], m.sd, boxes)
    m.inst, m.blocks = inst, blocks
    return build(m)


# ---------------------------------------------------------------- nested compound blocks (a model's collision)
def parse_compound_block(block):
    """Nested hknpStaticCompoundShape block -> (header, [(polytope fields, 4x4 M, instance bytes)], compound props +
    mass bytes, [(polytope props + mass bytes)], BVH data bytes); only compounds of polytopes, each used once, in order."""
    raw, loc, glo, objs, _ = block
    cls = dict(objs)
    ptr = {a: c for a, c in loc}
    ptr.update({a: c for a, _, c in glo})
    assert objs[0] == (0, "hknpStaticCompoundShape")
    n = struct.unpack_from("<i", raw, 0x68)[0]
    assert ptr[0x60] == ROOT_HEAD and struct.unpack_from("<i", raw, 0x70)[0] == -1
    props = ptr[0x20]
    q = ROOT_HEAD + INST * n
    assert props == q and cls[q] == "hkRefCountedProperties" and cls[q + 0x20] == "hknpShapeMassProperties"
    cprops = raw[q:q + 0x50]
    q += 0x50
    pieces, pprops = [], []
    for k in range(n):
        s = ptr[ROOT_HEAD + INST * k + 0x50]
        assert s == q and cls[s] == "hknpConvexPolytopeShape", ("not one polytope per instance in order", k)
        pp = ptr[s + 0x20]
        assert cls[pp] == "hkRefCountedProperties" and cls[pp + 0x20] == "hknpShapeMassProperties"
        M = np.frombuffer(raw, "<f4", 16, ROOT_HEAD + INST * k).reshape(4, 4).copy()
        pieces.append((poly_fields(raw, s), M, bytes(raw[ROOT_HEAD + INST * k:ROOT_HEAD + INST * (k + 1)])))
        pprops.append(raw[pp:pp + 0x50])
        q = pp + 0x50
    sd = ptr[0xc0]
    assert sd == q and cls[sd] == "hknpStaticCompoundShapeData"
    return raw[:ROOT_HEAD], pieces, cprops, pprops, raw[sd:]


def compound_block(header, polys, cprops, pprops, sd, sigs, inst=None):
    """Shape block (pfxc.shape_block format) of a nested hknpStaticCompoundShape: `header` (0xd0, the compound's), polys
    = [(polytope fields, 4x4 M)], cprops / pprops[k] = hkRefCountedProperties + hknpShapeMassProperties (0x50 bytes; the
    mass part is written as given), `sd` = BVH data bytes, `sigs` = class signatures (any vanilla block's [4]), `inst` =
    instance bytes (default: instance_bytes, leaf 0; compound_parts sets the leaves). Layout and fixup order as vanilla (docs/asset-pipeline.md 6f)."""
    n = len(polys)
    pb = [pfxc.build_polytope(p) for p, _ in polys]
    if inst is None:
        inst = [instance_bytes(M, len(b), 0) for (p, M), b in zip(polys, pb)]
    q = ROOT_HEAD + INST * n
    cp = q
    q += 0x50
    starts, pps = [], []
    for b in pb:
        starts.append(q)
        q += len(b)
        pps.append(q)
        q += 0x50
    sdo = q
    raw = bytes(header) + b"".join(bytes(r) for r in inst) + bytes(cprops)
    for b, pp in zip(pb, pprops):
        raw += b + bytes(pp)
    raw += bytes(sd)
    loc = [(0x60, ROOT_HEAD), (cp, cp + 0x10)] + [(p, p + 0x10) for p in pps] + [(sdo + 0x10, sdo + 0x40)]
    glo = [(0x20, 2, cp)] + [(ROOT_HEAD + INST * k + 0x50, 2, starts[k]) for k in range(n)] + [(0xc0, 2, sdo)]
    glo += [(cp + 0x10, 2, cp + 0x20)]
    for s, p in zip(starts, pps):
        glo += [(s + 0x20, 2, p), (p + 0x10, 2, p + 0x20)]
    objs = [(0, "hknpStaticCompoundShape"), (cp, "hkRefCountedProperties"), (cp + 0x20, "hknpShapeMassProperties")]
    for s, p in zip(starts, pps):
        objs += [(s, "hknpConvexPolytopeShape"), (p, "hkRefCountedProperties"), (p + 0x20, "hknpShapeMassProperties")]
    objs += [(sdo, "hknpStaticCompoundShapeData")]
    return raw, loc, glo, objs, dict(sigs)


# ---------------------------------------------------------------- new compounds from convex pieces
TEMPLATE_PFS = "locations/world_locations/51x49/51x49_house"                 # body, material, root header
TEMPLATE_COMPOUND = ("locations/world_locations/48x41/48x41_ridge_settlement", 28)   # rural_building_f_01's compound


def quat_from_matrix(R):
    """(x, y, z, w) of a proper rotation matrix (column vectors = rotated axes)."""
    t = np.trace(R)
    if t > 0:
        s = math.sqrt(t + 1.0) * 2
        q = [(R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s, s / 4]
    else:
        i = int(np.argmax(np.diag(R)))
        j, k = (i + 1) % 3, (i + 2) % 3
        s = math.sqrt(1.0 + R[i, i] - R[j, j] - R[k, k]) * 2
        q = [0.0] * 4
        q[i] = s / 4
        q[j] = (R[j, i] + R[i, j]) / s
        q[k] = (R[k, i] + R[i, k]) / s
        q[3] = (R[k, j] - R[j, k]) / s
    q = np.array(q)
    return q / np.linalg.norm(q)


def mass_bytes(volume, com, T):
    """hkCompressedMassProperties (0x20 bytes) for density 1 (mass = volume, as vanilla stores static shapes): COM and
    principal inertia as hkPackedVector3, the principal frame as hkPackedUnitVector<4> (int16 = q * 30000, ^ 0x8000)."""
    w, Q = np.linalg.eigh(T)
    if np.linalg.det(Q) < 0:
        Q[:, 2] = -Q[:, 2]
    q = quat_from_matrix(Q)
    if q[3] < 0:
        q = -q
    axis = struct.pack("<4H", *[(int(round(float(x) * 30000)) & 0xffff) ^ 0x8000 for x in q])
    return pfxc.pack_vec3(com) + pfxc.pack_vec3(np.maximum(w, 1e-9)) + axis + struct.pack("<2f", volume, volume)


def piece_mass(p, inertia_factor=1.5):
    """(volume incl. the convex-radius shell, centre of mass, inertia tensor about the COM) of polytope fields; the
    tensor is inertia_factor x the solid one (vanilla stores more: x1.5-2.8 by shape, docs 6f; only dynamic bodies use
    it)."""
    vol, com, I = pfxc.mass_of(p, 1.0, 1.0)
    V = np.asarray(p["verts"], np.float64)[:, :3]
    area = 0.0
    for fi, cnt, _ in p["faces"]:
        loop = p["indices"][fi:fi + cnt]
        area += 0.5 * np.linalg.norm(sum(np.cross(V[loop[k]] - V[loop[0]], V[loop[k + 1]] - V[loop[0]])
                                         for k in range(1, cnt - 1)))
    vr = vol + area * p["radius"]
    return vr, com, I * inertia_factor * vr / vol


_TEMPLATE = {}


def compound_template(store):
    """(header, polytope user value, compound props+mass bytes, polytope props+mass bytes, BVH data head, class
    signatures) from a vanilla building compound (TEMPLATE_COMPOUND)."""
    if "c" not in _TEMPLATE:
        import location_clone as lc
        loc = lc.Location(store, TEMPLATE_COMPOUND[0])
        m = parse(loc.get(".fl", ".pfs"))
        b = m.blocks[m.inst[TEMPLATE_COMPOUND[1]][1]]
        header, pieces, cprops, pprops, sd = parse_compound_block(b)
        _TEMPLATE["c"] = (header, pieces[0][0]["user"], cprops, pprops[0], sd[:0x40], b[4])
    return _TEMPLATE["c"]


def compound_from_points(store, point_sets, user=None, radius=0.01):
    """New nested hknpStaticCompoundShape block (model space, identity instances, like vanilla buildings) from convex
    point sets [(k, 3)]: one hknpConvexPolytopeShape per set (convex_decomp.polytope_fields), mass properties per piece and
    for the compound (sum, parallel axis), BVH over the pieces. user: the polytopes' userData (surface type; vanilla
    house: 10 / 28), default the template's."""
    header, tuser, cprops_t, pprops_t, sd_head, sigs = compound_template(store)
    polys, pprops, parts, boxes = [], [], [], []
    for P in point_sets:
        import convex_decomp
        p = convex_decomp.polytope_fields(P, radius, tuser if user is None else user)
        vr, com, T = piece_mass(p)
        parts.append((vr, com, T))
        pprops.append(pprops_t[:0x30] + mass_bytes(vr, com, T))
        polys.append((p, np.eye(4)))
        V = np.asarray(p["verts"], np.float64)[:, :3]
        boxes.append((V.min(0) - radius, V.max(0) + radius))
    vol = sum(v for v, _, _ in parts)
    com = sum(v * c for v, c, _ in parts) / vol
    T = np.zeros((3, 3))
    for v, c, Ti in parts:
        d = c - com
        T += Ti + v * (np.dot(d, d) * np.eye(3) - np.outer(d, d))
    cprops = cprops_t[:0x30] + mass_bytes(vol, com, T)
    inst = [instance_bytes(M, len(pfxc.build_polytope(p)), 0) for p, M in polys]
    h, sd = compound_parts(header, inst, sd_head, boxes)
    block = compound_block(h, polys, cprops, pprops, sd, sigs, inst=inst)
    return block, {"pieces": len(polys), "volume": vol, "verts": [len(P) for P in point_sets]}


def vanilla_names():
    from asset_closure import Store
    st = Store(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "assets.db"))
    names = sorted(r[0] for r in st.con.execute("SELECT DISTINCT name FROM bentry WHERE name LIKE '%.pfs' AND offset != 0"))
    return st, names


def selftest(n=None):
    st, names = vanilla_names()
    if n:
        rng = np.random.default_rng(1)
        names = [names[i] for i in sorted(rng.choice(len(names), min(n, len(names)), replace=False))]
    ok = tot = 0
    fails = {}
    for nm in names:
        d = st.read(nm)[2]
        if not d or d[:4] != b"PFX\0":
            continue
        tot += 1
        try:
            m = parse(d)
        except AssertionError as e:
            k = "parse: " + str(e.args[0] if e.args else e)[:60]
            fails.setdefault(k, []).append(nm)
            continue
        out = build(m)
        if out == d:
            ok += 1
        else:
            k = min(len(out), len(d))
            diff = next((i for i in range(k) if out[i] != d[i]), k)
            fails.setdefault("bytes differ", []).append(f"{nm} @{diff:#x} {len(out)} vs {len(d)}")
    print(f"{ok}/{tot} vanilla .pfs rebuild byte for byte")
    for k, v in sorted(fails.items(), key=lambda t: -len(t[1])):
        print(f"  {len(v):4d} {k}: {v[:3]}")
    return ok == tot


def decode_tree(sd):
    """{leaf key: (node index, (min3, max3))} of BVH data bytes (hknpStaticCompoundShapeData)."""
    import terrain_physics
    nn = struct.unpack_from("<i", sd, 0x18)[0]
    dom = np.frombuffer(sd, "<f4", 8, 0x20)
    nodes = sd[0x40:0x40 + 6 * nn]
    leaves = {}
    todo = [(0, ([float(x) for x in dom[:3]], [float(x) for x in dom[4:7]]))]
    while todo:
        i, parent = todo.pop()
        x0, x1, x2, hi, lo = struct.unpack_from("<4BH", nodes, 6 * i)
        box = terrain_physics.decode_child(parent, (x0, x1, x2))
        if hi & 0x80:
            todo += [(i + 1, box), (i + 2 * (lo | (hi & 0x7f) << 16), box)]
        else:
            leaves[lo | hi << 16] = (i, box)
    return leaves


def check_tree(sd, boxes, tol=1e-3):
    """Every instance box lies inside its leaf box; leaf keys are exactly the instances. Returns the worst overhang (m)."""
    leaves = decode_tree(sd)
    assert sorted(leaves) == list(range(len(boxes))), "leaf keys are not the instances"
    worst = 0.0
    for k, (a, b) in enumerate(boxes):
        lo, hi = leaves[k][1]
        worst = max(worst, float(np.max(np.array(lo) - a)), float(np.max(b - np.array(hi))))
    assert worst <= tol, f"instance box outside its leaf by {worst:.4f} m"
    return worst


def gen_selftest(n=40, seed=5):
    """Generator rules against vanilla: (1) every nested compound block of polytopes rebuilds byte for byte from its
    parsed pieces (compound_block, vanilla instance bytes); (2) instance_bytes(M, shape_size, leaf) reproduces vanilla
    instances (root and nested); (3) compound_parts with vanilla's tree reproduces header and BVH data except the AABB w
    lanes; (4) new_pfs from a vanilla file's own children gives a parseable file whose tree covers every instance."""
    st, names = vanilla_names()
    rng = np.random.default_rng(seed)
    names = [names[i] for i in sorted(rng.choice(len(names), min(n, len(names)), replace=False))]
    from collections import Counter
    C = Counter()
    bad = {}
    for nm in names:
        d = st.read(nm)[2]
        try:
            m = parse(d)
        except AssertionError:
            C["file skipped (parse)"] += 1
            continue
        C["files"] += 1
        leaves = decode_tree(m.sd)
        for k, (raw, c) in enumerate(m.inst):
            ok = instance_bytes(np.frombuffer(bytes(raw), "<f4", 16).reshape(4, 4), shape_size(m.blocks[c]),
                                leaves[k][0]) == bytes(raw)
            C["root instance rule " + ("ok" if ok else "differs")] += 1
            if not ok:
                bad.setdefault("root instance", (nm, k))
        for b in m.blocks:
            if b[3][0][1] != "hknpStaticCompoundShape":
                continue
            try:
                header, pieces, cprops, pprops, sd = parse_compound_block(b)
            except AssertionError:
                C["nested compound skipped (layout)"] += 1
                continue
            out = compound_block(header, [(p, M) for p, M, _ in pieces], cprops, pprops, sd, b[4],
                                 inst=[r for _, _, r in pieces])
            same = out[0] == b[0] and out[1] == b[1] and out[2] == b[2] and out[3] == b[3]
            C["nested compound bytes " + ("identical" if same else "differ")] += 1
            if not same:
                bad.setdefault("nested", (nm, [k for k in range(4) if out[k] != b[k]]))
            lv = decode_tree(sd)
            for k, (p, M, r) in enumerate(pieces):
                ok = instance_bytes(M, len(pfxc.build_polytope(p)), lv[k][0]) == r
                C["nested instance rule " + ("ok" if ok else "differs")] += 1
            inst = [bytearray(r) for _, _, r in pieces]
            nodes = sd[0x40:0x40 + 6 * (2 * len(pieces) - 1)]
            dom = np.frombuffer(sd, "<f4", 8, 0x20)
            h2, sd2 = compound_parts(header, inst, sd, None, (nodes, [lv[k][0] for k in range(len(pieces))],
                                                               (dom[:3], dom[4:7])))
            mask = lambda x, o: x[:o + 12] + x[o + 16:o + 28] + x[o + 32:]
            ok = mask(h2, 0x80) == mask(bytes(header), 0x80) and mask(sd2, 0x20) == mask(bytes(sd), 0x20)
            C["compound_parts (w lanes masked) " + ("ok" if ok else "differs")] += 1
        children = []
        for raw, c in m.inst:
            children.append((m.blocks[c], np.frombuffer(bytes(raw), "<f4", 16).reshape(4, 4).copy()))
        pos = struct.unpack_from("<3f", m.prefix, m.cinfo + 0x30)
        try:
            boxes = [box_of(*block_points(b), M) for b, M in children]
        except ValueError:
            C["new_pfs skipped (child without vertices)"] += 1
            continue
        out = new_pfs(d, children, pos, struct.unpack_from("<4f", m.prefix, m.cinfo + 0x40))
        g = parse(out)
        try:
            check_tree(g.sd, boxes)
            C["new_pfs tree covers instances"] += 1
        except AssertionError as e:
            C["new_pfs tree FAILS"] += 1
            bad.setdefault("tree", (nm, str(e)))
        same = len(g.inst) == len(m.inst) and [len(b[0]) for b in g.blocks] == [len(b[0]) for b in m.blocks]
        C["new_pfs same children " + ("ok" if same else "differs")] += 1
    for k, v in sorted(C.items()):
        print(f"{v:7d}  {k}")
    for k, v in bad.items():
        print("  first", k, v)
    return not any("differ" in k or "FAILS" in k for k in C)


def main(argv):
    if not argv:
        sys.exit(__doc__)
    if argv[0] == "selftest":
        sys.exit(0 if selftest(int(argv[1]) if len(argv) > 1 else None) else 1)
    if argv[0] == "gen-selftest":
        sys.exit(0 if gen_selftest(int(argv[1]) if len(argv) > 1 else 40) else 1)
    sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
