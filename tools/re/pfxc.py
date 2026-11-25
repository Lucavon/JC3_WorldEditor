"""Collision files of props (`*_col.pfxc`): reader, vanilla-identical writer, and new convex shapes from mesh geometry.

Usage (from workspace/):
  python tools/re/pfxc.py info <file.pfxc|vanilla path>          objects, shapes, convex polytopes
  python tools/re/pfxc.py survey [N]                              shape types / encodings over N vanilla _col.pfxc
  python tools/re/pfxc.py selftest [N]                            rebuild N vanilla single-convex files byte for byte
  python tools/re/pfxc.py compound-selftest [N]                   rebuild every vanilla compound file from one template

File: 'PFX\\0', u32 1, u32 1, u32 3, 56 zero bytes (0x44 total), then a Havok 2014.1 binary packfile (x64): data section
objects hkRootLevelContainer -> hkxScene + hknpPhysicsSceneData -> hknpPhysicsSystemData (materials, motion properties,
motion/body cinfos, referenced objects, name) -> the body's shape: one hknpConvexPolytopeShape (box-like props) or an
hknpStaticCompoundShape of several (rocks). Each shape -> hkRefCountedProperties -> hknpShapeMassProperties.
"""
import math
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hkpackfile  # noqa: E402

PFX_HEAD_LEN = 0x44


def split(data):
    i = data.find(b"\x57\xe0\xe0\x57\x10\xc0\xc0\x10")
    assert data[:4] == b"PFX\0" and i == PFX_HEAD_LEN, (data[:4], i)
    return data[:i], data[i:]


class File:
    def __init__(self, data):
        self.head, pk = split(data)
        self.pf = hkpackfile.Packfile(pk)
        self.d = self.pf.d
        self.base = self.pf.base
        ends = sorted(o for o, _ in self.pf.objs) + [self.pf.data.lf]
        self.size = {o: ends[ends.index(o) + 1] - o for o, _ in self.pf.objs}

    def objs(self, cls=None):
        return [o for o, n in self.pf.objs if cls is None or n == cls]

    def raw(self, off, n):
        return self.d[self.base + off:self.base + off + n]

    def polytope(self, off):
        """hknpConvexPolytopeShape at data offset `off` (relative arrays are offsets from the array header itself)."""
        r = self.raw(off, 0x50)
        flags, nkb, disp, radius, user = struct.unpack_from("<HBBfQ", r, 0x10)

        def rel(at, item, fmt=None):
            n, o = struct.unpack_from("<HH", r, at)
            b = self.raw(off + at + o, n * item)
            return n, o, b
        nv, ov, vb = rel(0x30, 16)
        np_, op, pb = rel(0x40, 16)
        nf, of, fb = rel(0x44, 4)
        ni, oi, ib = rel(0x48, 1)
        return {"off": off, "flags": flags, "nkb": nkb, "dispatch": disp, "radius": radius, "user": user,
                "verts": np.frombuffer(vb, "<f4").reshape(-1, 4), "vert_w": np.frombuffer(vb, "<u4").reshape(-1, 4)[:, 3],
                "planes": np.frombuffer(pb, "<f4").reshape(-1, 4), "planes_raw": pb,
                "faces": [struct.unpack_from("<HBB", fb, 4 * k) for k in range(nf)], "indices": list(ib),
                "rel": [(nv, ov), (np_, op), (nf, of), (ni, oi)], "size": self.size.get(off)}

    def mass(self, off):
        """hknpShapeMassProperties: hkCompressedMassProperties at +0x10."""
        r = self.raw(off + 0x10, 0x20)
        return {"com": struct.unpack_from("<4h", r, 0), "inertia": struct.unpack_from("<4h", r, 8),
                "axis": struct.unpack_from("<4h", r, 16), "mass": struct.unpack_from("<f", r, 24)[0],
                "volume": struct.unpack_from("<f", r, 28)[0]}


def build_polytope(p, head=None):
    """hknpConvexPolytopeShape object bytes: 0x50 header (hkReferencedObject 16 bytes, hknpShape fields, then the four
    hkRelArray {u16 count, u16 offset from the field}), then inline arrays: vertices (16 B, w = 0x3f000000 | index; padded to a
    multiple of 4 by repeating the last vertex), planes
    (16 B: normal, d; padded to a multiple of 4 with NaN NaN + 8 junk bytes), faces (u16 first index, u8 count, u8
    minHalfAngle), indices (u8) starting 16-aligned; padding 0x7f, object padded to 16."""
    nv, nf, ni = len(p["verts"]), len(p["faces"]), len(p["indices"])
    planes = p["planes_raw"]
    np_ = len(planes) // 16
    assert np_ % 4 == 0 and np_ >= nf
    o_v = 0x50
    o_p = o_v + 16 * nv
    o_f = o_p + 16 * np_
    o_i = (o_f + 4 * nf + 15) & ~15
    out = bytearray(head if head is not None else bytes(16))
    out += struct.pack("<HBBfQ", p["flags"], p["nkb"], p["dispatch"], p["radius"], p["user"]) + bytes(8)   # properties ptr: fixup
    out += bytes(8)
    out += struct.pack("<HH", nv, o_v - 0x30) + bytes(12)
    out += struct.pack("<HHHHHH", np_, o_p - 0x40, nf, o_f - 0x44, ni, o_i - 0x48) + bytes(4)
    assert len(out) == 0x50
    v = np.asarray(p["verts"], "<f4").copy()
    vb = bytearray(v.tobytes())
    real = max(p["indices"]) + 1                  # the vertex array is padded to a multiple of 4 with the last vertex
    for k in range(nv):
        struct.pack_into("<I", vb, 16 * k + 12, 0x3f000000 | min(k, real - 1))
    out += vb + planes
    out += b"".join(struct.pack("<HBB", *f) for f in p["faces"])
    out += b"\x7f" * (o_i - len(out)) + bytes(p["indices"])
    out += b"\x7f" * (-len(out) % 16)
    return bytes(out)


def replace_object(pk, off, new):
    """Packfile bytes with the data-section object at `off` replaced by `new` (16-aligned length; the object's own
    fixup sources must lie in its first 0x30 bytes, as for convex shapes): later data, fixup targets/sources, virtual
    fixups and the section header offsets move by the size difference."""
    pf = hkpackfile.Packfile(pk)
    ends = sorted(o for o, _ in pf.objs) + [pf.data.lf]
    end = ends[ends.index(off) + 1]
    delta = len(new) - (end - off)
    assert len(new) % 16 == 0 and delta % 16 == 0
    mv = lambda x: x + delta if x >= end else x
    ds = pf.data
    b = pf.base
    data = pk[b:b + off] + new + pk[b + end:b + ds.lf]
    loc = b"".join(struct.pack("<2I", mv(a), mv(c)) for a, c in pf.local)
    loc += b"\xff" * (ds.gf - ds.lf - len(loc))
    glo = b"".join(struct.pack("<3I", mv(a), s, mv(c)) for a, s, c in pf.glob)
    glo += b"\xff" * (ds.vf - ds.gf - len(glo))
    vir = b""
    for q in range(b + ds.vf, b + ds.ex - 11, 12):
        a, s, c = struct.unpack_from("<3I", pk, q)
        vir += struct.pack("<3I", mv(a) if a != 0xFFFFFFFF else a, s, c)
    vir += pk[b + ds.vf + len(vir):b + ds.ex]
    tail = pk[b + ds.ex:b + ds.end]
    out = bytearray(pk[:b]) + data + loc + glo + vir + tail + pk[b + ds.end:]
    h = pf.sec_base + 0x40 * pf.contents_section + 20
    struct.pack_into("<7I", out, h, ds.start, *(x + delta for x in (ds.lf, ds.gf, ds.vf, ds.ex, ds.im, ds.end)))
    return bytes(out)


def rebuild(data):
    """Parse every convex polytope and write it back through build_polytope + replace_object (writer self-test)."""
    f = File(data)
    pk = f.d
    for o in sorted(f.objs("hknpConvexPolytopeShape"), reverse=True):
        p = f.polytope(o)
        pk = replace_object(pk, o, build_polytope(p, f.raw(o, 16)))
    return f.head + pk


# ---------------------------------------------------------------- geometry: hull, polygon faces, mass properties
def convex_hull(pts, eps=1e-6):
    """Incremental 3D convex hull (numpy only). pts (n, 3) -> (vertex array, triangles (k, 3) outward ccw)."""
    P = np.unique(np.round(np.asarray(pts, np.float64), 4), axis=0)
    assert len(P) >= 4
    i0 = int(np.argmin(P[:, 0]))
    i1 = int(np.argmax(np.linalg.norm(P - P[i0], axis=1)))
    d01 = P[i1] - P[i0]
    i2 = int(np.argmax(np.linalg.norm(np.cross(P - P[i0], d01), axis=1)))
    nrm = np.cross(d01, P[i2] - P[i0])
    i3 = int(np.argmax(np.abs((P - P[i0]) @ nrm)))
    assert abs((P[i3] - P[i0]) @ nrm) > eps, "flat point set"
    faces = [(i0, i1, i2), (i0, i2, i3), (i0, i3, i1), (i1, i3, i2)]
    if (P[i3] - P[i0]) @ nrm > 0:
        faces = [(a, c, b) for a, b, c in faces]
    scale = max(1.0, float(np.abs(P).max()))
    tol = eps * scale

    def plane(f):
        a, b, c = P[list(f)]
        n = np.cross(b - a, c - a)
        n /= np.linalg.norm(n)
        return n, float(n @ a)
    F = {f: plane(f) for f in faces}
    for k in np.argsort(-np.linalg.norm(P - P.mean(0), axis=1)):   # far points first: fewer interior faces created
        p = P[k]
        vis = [f for f, (n, d) in F.items() if n @ p - d > tol]
        if not vis:
            continue
        edges = {}
        for a, b, c in vis:
            for e in ((a, b), (b, c), (c, a)):
                edges[e] = edges.get(e, 0) + 1
        horizon = [e for e in edges if (e[1], e[0]) not in edges]
        for f in vis:
            del F[f]
        for a, b in horizon:
            f = (a, b, int(k))
            F[f] = plane(f)
    tris = np.array(list(F.keys()))
    used = np.unique(tris)
    remap = {int(o): i for i, o in enumerate(used)}
    return P[used], np.vectorize(remap.get)(tris)


def merge_faces(V, T, ang=1e-3, dist=1e-3):
    """Coplanar hull triangles -> convex polygons (ccw seen from outside). Returns [(vertex index list, normal, d)]."""
    n = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    n /= np.linalg.norm(n, axis=1)[:, None]
    d = np.einsum("ij,ij->i", n, V[T[:, 0]])
    group = -np.ones(len(T), int)
    groups = []
    for i in range(len(T)):
        if group[i] >= 0:
            continue
        g = [j for j in range(len(T)) if group[j] < 0 and n[i] @ n[j] > 1 - ang and abs(d[j] - d[i]) < dist]
        for j in g:
            group[j] = len(groups)
        groups.append(g)
    out = []
    for g in groups:
        edges = {}
        for j in g:
            a, b, c = T[j]
            for e in ((a, b), (b, c), (c, a)):
                edges[e] = True
        bnd = {a: b for (a, b) in edges if (b, a) not in edges}
        start = next(iter(bnd))
        loop, cur = [start], bnd[start]
        while cur != start:
            loop.append(cur)
            cur = bnd[cur]
        # drop collinear points
        Q = V[loop]
        keep = [k for k in range(len(loop))
                if np.linalg.norm(np.cross(Q[k] - Q[k - 1], Q[(k + 1) % len(loop)] - Q[k])) > 1e-6]
        loop = [loop[k] for k in keep]
        nn = sum(n[j] * np.linalg.norm(np.cross(V[T[j][1]] - V[T[j][0]], V[T[j][2]] - V[T[j][0]])) for j in g)
        nn /= np.linalg.norm(nn)
        out.append((loop, nn, float(max(nn @ V[v] for v in loop))))
    return out


def polytope_from_points(pts, radius=0.01, user=0):
    """New hknpConvexPolytopeShape fields from a point cloud (convex hull, coplanar triangles merged)."""
    V, T = convex_hull(pts)
    polys = merge_faces(V, T)
    used = sorted({v for loop, _, _ in polys for v in loop})
    assert len(used) <= 255, f"hull has {len(used)} vertices (u8 indices): simplify the input"
    remap = {o: i for i, o in enumerate(used)}
    verts = V[used]
    faces, indices, planes = [], [], bytearray()
    for loop, nn, dd in polys:
        faces.append([len(indices), len(loop), 0])
        indices += [remap[v] for v in loop]
        planes += struct.pack("<4f", *nn, -dd)
    # minHalfAngle: 127 for 90-degree edges (vanilla boxes); here half the smallest angle to an edge neighbour on the same
    # scale (vanilla's exact rule for shallow edges differs; it only feeds contact welding)
    owner = {}
    for k, (fi, cnt, _) in enumerate(faces):
        loop = indices[fi:fi + cnt]
        for a, b in zip(loop, loop[1:] + loop[:1]):
            owner[(a, b)] = k
    N = [np.array(struct.unpack_from("<3f", planes, 16 * k)) for k in range(len(faces))]
    for k, (fi, cnt, _) in enumerate(faces):
        loop = indices[fi:fi + cnt]
        nb = [owner[(b, a)] for a, b in zip(loop, loop[1:] + loop[:1]) if (b, a) in owner]
        a = min(math.acos(max(-1.0, min(1.0, float(N[k] @ N[j])))) for j in nb)
        faces[k][2] = max(0, min(255, int(a / 2 / (math.pi / 2) * 255)))
    nv = len(verts)
    vpad = np.vstack([verts, np.repeat(verts[-1:], -nv % 4, axis=0)])
    v4 = np.hstack([vpad, np.zeros((len(vpad), 1))]).astype("<f4")
    planes += (b"\xff" * 8 + bytes(8)) * (-len(faces) % 4)
    return {"flags": 0x143, "nkb": 0, "dispatch": 1, "radius": radius, "user": user, "verts": v4,
            "planes_raw": bytes(planes), "faces": [tuple(f) for f in faces], "indices": indices}


def mass_of(p, density=1.0, inertia_factor=1.5):
    """Volume, centre of mass, inertia tensor (about the COM) of the polytope (faces fan-triangulated, tetrahedra from the
    origin), without the convex radius. inertia_factor: vanilla stores ~1.5 x the solid inertia (measured on boxes)."""
    V = np.asarray(p["verts"], np.float64)[:, :3]
    vol, c1 = 0.0, np.zeros(3)
    C = np.zeros((3, 3))
    can = np.array([[2, 1, 1], [1, 2, 1], [1, 1, 2]]) / 120.0
    for fi, cnt, _ in p["faces"]:
        loop = p["indices"][fi:fi + cnt]
        for k in range(1, cnt - 1):
            A = np.array([V[loop[0]], V[loop[k]], V[loop[k + 1]]])
            dv = np.linalg.det(A) / 6.0
            vol += dv
            c1 += dv * A.sum(0) / 4.0
            C += np.linalg.det(A) * (A.T @ can @ A)
    com = c1 / vol
    C = C - vol * np.outer(com, com)                    # covariance about the COM
    I = (np.trace(C) * np.eye(3) - C) * density * inertia_factor
    return vol, com, I


def pack_vec3(v):
    """hkPackedVector3: 3 x int16 and a power-of-two scale whose float32 high half is the 4th int16 (value = i * 65536 * s)."""
    m = float(np.max(np.abs(v)))
    e = math.frexp(m)[1] if m > 0 else -30
    s = 2.0 ** (e - 31)                                  # |v| / (65536 s) < 2^15
    i = [int(round(float(x) / (65536 * s))) for x in v]
    w = struct.unpack("<I", struct.pack("<f", s))[0] >> 16
    return struct.pack("<3hH", *i, w)


def unpack_vec3(raw):
    x, y, z, w = struct.unpack("<3hH", raw)
    s = struct.unpack("<f", struct.pack("<I", w << 16))[0]
    return np.array([x, y, z]) * 65536 * s


def mesh_points(store, lod, scale=1.0, lod_index=0):
    """Positions of a model's LOD mesh (GeneralMK3 blocks: s16 snorm x block scale) x scale."""
    import rbm
    lines = [ln.strip() for ln in store.read(lod)[2].decode("latin-1").splitlines() if ln.strip().endswith(".rbm")]
    d = store.read(lines[lod_index])[2]
    h, bl, end = rbm.blocks(d)
    assert end == len(d), f"{lines[lod_index]}: not GeneralMK3-only"
    pts = []
    for _, f, _ in bl:
        a = np.frombuffer(f["positions"], "<i2").reshape(f["nv"], f["pos_stride"] // 2)[:, :3]
        pts.append(a.astype(np.float64) / 32767.0 * f["scale"])
    return np.vstack(pts) * scale


IDENTITY_AXIS = struct.pack("<4h", -32765, -32768, 32765, -2768)   # majorAxisSpace of the axis-aligned container box
                                                                   # (its stored inertia order is Ixx, Iyy, Izz)


def make_collision(template, pts, radius=None, user=None, density=1.0):
    """New single-convex `_col.pfxc` from a point cloud, written into a single-polytope vanilla file (`template`, e.g.
    cargo_container_a_full_col.pfxc): the polytope is replaced (replace_object), the hknpShapeMassProperties and the
    body's hknpMotionCinfo get the hull's volume, centre of mass and inertia. Names/strings stay the template's."""
    f = File(template)
    (po,) = f.objs("hknpConvexPolytopeShape")
    (mo,) = f.objs("hknpShapeMassProperties")
    t = f.polytope(po)
    p = polytope_from_points(pts, t["radius"] if radius is None else radius, t["user"] if user is None else user)
    vol, com, I = mass_of(p, density)
    area = 0.0
    V = np.asarray(p["verts"], np.float64)[:, :3]
    for fi, cnt, _ in p["faces"]:
        loop = p["indices"][fi:fi + cnt]
        area += 0.5 * np.linalg.norm(sum(np.cross(V[loop[k]] - V[loop[0]], V[loop[k + 1]] - V[loop[0]])
                                         for k in range(1, cnt - 1)))
    vol_r = vol + area * p["radius"]                  # vanilla: stored volume includes the convex-radius shell
    mass = vol_r * density
    Id = np.diag(I) * (mass / (vol * density))
    pk = bytearray(f.d)
    b = f.base
    struct.pack_into("<8s8s8sff", pk, b + mo + 0x10, pack_vec3(com), pack_vec3(Id), IDENTITY_AXIS, mass, vol_r)
    # hknpPhysicsSystemData +0x30 motionCinfos hkArray -> first hknpMotionCinfo (0x70)
    (so,) = f.objs("hknpPhysicsSystemData")
    mc = f.pf.ptr[so + 0x30]
    struct.pack_into("<f", pk, b + mc + 4, 1.0 / mass)
    struct.pack_into("<4f", pk, b + mc + 0x20, *(1.0 / Id), 0.0)
    struct.pack_into("<3f", pk, b + mc + 0x30, *com)
    struct.pack_into("<4f", pk, b + mc + 0x40, 0.0, 0.0, 0.0, 1.0)
    out = f.head + replace_object(bytes(pk), po, build_polytope(p, f.raw(po, 16)))
    g = File(out)
    assert rebuild(out) == out
    q = g.polytope(g.objs("hknpConvexPolytopeShape")[0])
    assert len(q["faces"]) == len(p["faces"]) and q["indices"] == p["indices"]
    return out, {"verts": len(V), "faces": len(p["faces"]), "volume": vol_r, "com": com, "aabb": (V.min(0), V.max(0))}


# ---------------------------------------------------------------- compound files from location .pfs pieces
def _pad16(n):
    return n + (-n % 16)


def _sizes(pf):
    starts = sorted(o for o, _ in pf.objs)
    ends = starts[1:] + [pf.data.lf]
    return dict(zip(starts, (e - s for s, e in zip(starts, ends))))


def shape_block(pk, root):
    """The object graph under the shape at data offset `root` of packfile bytes `pk` as a relocatable block: (raw bytes,
    local fixups [(src, dst)], global fixups [(src, section, dst)], objects [(off, class)], {class: signature}), offsets
    relative to `root`,
    fixups in table order. Havok writes a shape's graph contiguously (the shape, its hkRefCountedProperties and
    hknpShapeMassProperties, each child shape with its own, then the hknpStaticCompoundShapeData), in a location .pfs as
    in a _col.pfxc; the block of a nested building compound in a .pfs is byte-identical to the model's own _col.pfxc
    shape block where one exists (docs/asset-pipeline.md 6d)."""
    pf = hkpackfile.Packfile(pk)
    cls = dict(pf.objs)
    size = _sizes(pf)
    starts = sorted(cls)

    def owner(o):
        return max(s for s in starts if s <= o)
    seen, todo = set(), [root]
    while todo:
        o = todo.pop()
        if o in seen:
            continue
        seen.add(o)
        todo += [owner(d) for s, d in pf.ptr.items() if o <= s < o + size[o] and not o <= d < o + size[o]]
    lo, hi = root, max(o + size[o] for o in seen)
    assert min(seen) == root and sum(size[o] for o in seen) == hi - lo, "shape graph not contiguous"
    loc = [(a - lo, c - lo) for a, c in pf.local if lo <= a < hi]
    glo = [(a - lo, s, c - lo) for a, s, c in pf.glob if lo <= a < hi]
    assert all(0 <= c < hi - lo for _, c in loc) and all(0 <= c < hi - lo for _, _, c in glo)
    sig = {n: g for g, n in pf.classnames.values()}
    return (pf.d[pf.base + lo:pf.base + hi], loc, glo, [(o - lo, cls[o]) for o in sorted(seen)],
            {cls[o]: sig[cls[o]] for o in seen})


def body_shape(pf):
    """Data offset of the first body's shape (hknpPhysicsSystemData +0x40 bodyCinfos -> hknpBodyCinfo.m_shape) and of
    that cinfo."""
    (so,) = pf.obj("hknpPhysicsSystemData")
    cinfo = pf.ptr[so + 0x40]
    return pf.ptr[cinfo], cinfo


def _tables(pf, data, loc, glo, virt, sigs=None):
    """Packfile bytes with the data section's contents and fixup tables replaced (tables padded with 0xff to 16).
    `virt` = [(object offset, class name)]; __classnames__ is regenerated as vanilla writes it: the four hkClass*
    entries, then each class once in first-use order (u32 signature, 0x09, name, NUL; 0xff padding to 16). Signatures
    come from `pf` or `sigs` {name: signature}; the __types__ section (empty) and the data section move behind it."""
    ds = pf.data
    cn, ty = pf.sections[0], pf.sections[1]
    assert ds.ex == ds.im == ds.end and len(pf.d) == pf.base + ds.end, "exports/imports not handled"
    assert pf.contents_section == 2 and ty.end == 0 and ty.start == ds.start, "unexpected section layout"
    sig = {n: s for s, n in pf.classnames.values()}
    for n, s in (sigs or {}).items():
        assert sig.setdefault(n, s) == s, ("class signature differs", n)
    order = [n for _, (_, n) in sorted(pf.classnames.items())][:4]
    assert order == ["hkClass", "hkClassMember", "hkClassEnum", "hkClassEnumItem"], order
    for _, n in virt:
        if n not in order:
            order.append(n)
    t_cn, at = b"", {}
    for n in order:
        at[n] = len(t_cn) + 5
        t_cn += struct.pack("<IB", sig[n], 9) + n.encode() + b"\0"
    t_cn += b"\xff" * (-len(t_cn) % 16)
    t_loc = b"".join(struct.pack("<2I", *x) for x in loc)
    t_loc += b"\xff" * (-len(t_loc) % 16)
    t_glo = b"".join(struct.pack("<3I", *x) for x in glo)
    t_glo += b"\xff" * (-len(t_glo) % 16)
    t_vir = b"".join(struct.pack("<3I", o, 0, at[n]) for o, n in virt)
    t_vir += b"\xff" * (-len(t_vir) % 16)
    out = bytearray(pf.d[:cn.start]) + t_cn + data + t_loc + t_glo + t_vir
    start = cn.start + len(t_cn)
    lf = len(data)
    gf = lf + len(t_loc)
    vf = gf + len(t_glo)
    ex = vf + len(t_vir)
    h = pf.sec_base
    struct.pack_into("<7I", out, h + 20, cn.start, *[len(t_cn)] * 6)
    struct.pack_into("<7I", out, h + 0x40 + 20, start, 0, 0, 0, 0, 0, 0)
    struct.pack_into("<7I", out, h + 0x80 + 20, start, lf, gf, vf, ex, ex, ex)
    return bytes(out)


def _virtual(pf):
    """[(object offset, class name)] in virtual-fixup order."""
    return [(o, n) for o, n in pf.objs]


def with_shape(pk, block):
    """Packfile `pk` (a vanilla _col.pfxc packfile whose body shape graph ends the data section) with that graph replaced
    by `block` (shape_block). Pointers from outside into the old graph must all target its root (body m_shape,
    referencedObjects); classes the template lacks are added to __classnames__ with the block's signatures."""
    pf = hkpackfile.Packfile(pk)
    root, _ = body_shape(pf)
    raw, bl, bg, bo, bsig = block
    assert shape_block(pk, root)[0].__len__() == pf.data.lf - root, "body shape graph is not the end of the data"
    assert all(c < root for a, c in pf.local if a < root)
    assert all(c < root or c == root for a, s, c in pf.glob if a < root)
    data = pf.d[pf.base:pf.base + root] + raw
    loc = [x for x in pf.local if x[0] < root] + [(a + root, c + root) for a, c in bl]
    glo = [x for x in pf.glob if x[0] < root] + [(a + root, s, c + root) for a, s, c in bg]
    virt = [x for x in _virtual(pf) if x[0] < root] + [(o + root, n) for o, n in bo]
    return _tables(pf, data, loc, glo, virt, bsig)


def set_string(pk, at, s):
    """Packfile `pk` with the string at data offset `at` (NUL-terminated, padded to 16 with 0x7f) replaced by `s`: later
    data and every fixup source/target behind the old string move by the padded size difference."""
    pf = hkpackfile.Packfile(pk)
    b = pf.base
    old = pf.d[b + at:pf.d.index(b"\0", b + at)]
    end = at + _pad16(len(old) + 1)
    assert not pf.d[b + at + len(old) + 1:b + end].strip(b"\x7f"), "string padding not 0x7f"
    new = s.encode("latin-1") + b"\0"
    new += b"\x7f" * (-len(new) % 16)
    delta = len(new) - (end - at)
    mv = lambda x: x + delta if x >= end else x
    data = pf.d[b:b + at] + new + pf.d[b + end:b + pf.data.lf]
    loc = [(mv(a), mv(c)) for a, c in pf.local]
    glo = [(mv(a), s_, mv(c)) for a, s_, c in pf.glob]
    virt = [(mv(a), n) for a, n in _virtual(pf)]
    return _tables(pf, data, loc, glo, virt)


def names(pk):
    """[(data offset, string)] of a _col.pfxc packfile's hkxScene m_modeller ("Maya 2014", "Maya 2014 x64"), m_asset (Maya
    source path) and first body name, in file order."""
    pf = hkpackfile.Packfile(pk)
    (sc,) = pf.obj("hkxScene")
    _, cinfo = body_shape(pf)
    return [(at, pf.d[pf.base + at:pf.d.index(b"\0", pf.base + at)].decode("latin-1"))
            for at in (pf.ptr[sc + 0x10], pf.ptr[sc + 0x18], pf.ptr[cinfo + 0x20])]


def motion_cinfo(pk):
    """(data offset, 0x70 bytes) of the first hknpMotionCinfo (hknpPhysicsSystemData +0x30)."""
    pf = hkpackfile.Packfile(pk)
    (so,) = pf.obj("hknpPhysicsSystemData")
    mc = pf.ptr[so + 0x30]
    return mc, pf.d[pf.base + mc:pf.base + mc + 0x70]


def motion_rule(pk):
    """hknpMotionCinfo bytes derived from the body shape's hknpShapeMassProperties (vanilla compound files: the body mass
    M = 1 / m_inverseMass stays 500; +0x08 = M / stored mass (the stored mass is the volume, density 1), +0x20 inverse
    local inertia = 1 / (I * M / stored mass) with w 1, +0x30 centre of mass, +0x40 orientation = the majorAxisSpace
    quaternion (hkPackedUnitVector<4>: int16 ^ 0x8000 as signed / 30000; vanilla stores the unquantized quaternion, so this
    rule matches to ~1e-4, the COM and inertia to float rounding). Only used if the body is ever made dynamic."""
    pf = hkpackfile.Packfile(pk)
    mc, raw = motion_cinfo(pk)
    out = bytearray(raw)
    root, _ = body_shape(pf)
    mo = pf.ptr[pf.ptr[root + 0x20] + 0x10]
    r = pf.d[pf.base + mo + 0x10:pf.base + mo + 0x30]
    com, inertia = unpack_vec3(r[0:8]), unpack_vec3(r[8:16])
    q = np.array([((v ^ 0x8000) - 0x10000 if v ^ 0x8000 >= 0x8000 else v ^ 0x8000) / 30000.0
                  for v in struct.unpack_from("<4H", r, 16)])
    q /= np.linalg.norm(q)
    mass = struct.unpack_from("<f", r, 24)[0]
    M = 1.0 / struct.unpack_from("<f", raw, 4)[0]
    struct.pack_into("<f", out, 8, M / mass)
    struct.pack_into("<4f", out, 0x20, *(1.0 / (inertia * M / mass)), 1.0)
    struct.pack_into("<4f", out, 0x30, *com, 0.0)
    struct.pack_into("<4f", out, 0x40, *q)
    return bytes(out)


def material(pk):
    """(data offset, 0x48 value bytes from +0x08) of the first hknpMaterial (hknpPhysicsSystemData +0x10): everything
    behind the m_name pointer (vanilla _col.pfxc: an empty string; location .pfs: null). The surface velocity pointer
    (+0x30) must be null."""
    pf = hkpackfile.Packfile(pk)
    (so,) = pf.obj("hknpPhysicsSystemData")
    m = pf.ptr[so + 0x10]
    assert not any(m + 8 <= a < m + 0x50 for a in pf.ptr), "material with a surface velocity"
    return m + 8, pf.d[pf.base + m + 8:pf.base + m + 0x50]


def motion_properties(pk):
    """(data offset, bytes) of the first hknpMotionProperties (hknpPhysicsSystemData +0x20; damping, solver and
    deactivation settings), up to the motion cinfos that follow it."""
    pf = hkpackfile.Packfile(pk)
    (so,) = pf.obj("hknpPhysicsSystemData")
    m = pf.ptr[so + 0x20]
    assert pf.array(so + 0x20)[1] == 1 and pf.ptr[so + 0x30] > m
    return m, pf.d[pf.base + m:pf.base + pf.ptr[so + 0x30]]


def inertia_world(mc):
    """Inertia tensor (model frame) and COM described by hknpMotionCinfo bytes: R diag(1 / inverse inertia) R^T with R
    from the +0x40 quaternion. Two frames that order the principal axes differently describe the same body."""
    v = np.frombuffer(mc, "<f4").astype(np.float64)
    x, y, z, w = v[16:20]
    R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    return R @ np.diag(1.0 / v[8:11]) @ R.T, v[12:15]


def half(x):
    """hknpMaterial stores friction / restitution as the upper 16 bits of an IEEE float (hkHalf): 0.5 -> 0x3f00."""
    return struct.pack("<f", float(x))[2:]


def set_surface(data, friction=None, restitution=None, quality=None):
    """Copy of a whole _col.pfxc with the physics material's dynamic + static friction (hknpMaterial value +0x0a / +0x0c, 0.5
    for 99 % of vanilla files, else 0.7), restitution (+0x0e: 0.4, 0.2, 0.01; a location .pfs body uses 0) and / or the body's
    m_qualityId (255 for 95 %, 1, 3, 6) changed. Same size, nothing else touched (R9 C2, C3)."""
    head, pk = split(data)
    pf = hkpackfile.Packfile(pk)
    b = pf.base
    m, mat = material(pk)
    mat = bytearray(mat)
    if friction is not None:
        mat[0x0a:0x0c] = mat[0x0c:0x0e] = half(friction)
    if restitution is not None:
        mat[0x0e:0x10] = half(restitution)
    pk = bytearray(pk)
    pk[b + m:b + m + 0x48] = mat
    if quality is not None:
        _, cinfo = body_shape(pf)
        pk[b + cinfo + 0x10] = int(quality)
    return head + bytes(pk)


def compound_file(template, block, strings=None, motion="rule", mat=None, quality=None, pose=None, mprops=None):
    """New _col.pfxc: a vanilla compound _col.pfxc (`template`, whole file) with its body shape replaced by `block`
    (shape_block; e.g. a building's nested hknpStaticCompoundShape from a location .pfs). `strings` = (modeller, asset,
    body name) replace the template's (informational: nothing in the engine was found to look them up). `motion`: "rule"
    (motion_rule from the new shape's mass properties), 0x70 bytes, or None (keep the template's). `mat`: the 0x48
    value bytes of an hknpMaterial (material()) (friction, restitution...; e.g. the location .pfs's), `quality`: the
    body's m_qualityId (u8), `pose`: the body's m_position + m_orientation (32 bytes at hknpBodyCinfo +0x30; the template's
    is the identity, which a model-space shape needs), `mprops`: hknpMotionProperties bytes (motion_properties())."""
    head, pk = split(template)
    pk = with_shape(pk, block)
    if strings is not None:
        for k in (2, 1, 0):                     # from the back, so the earlier strings' offsets stay valid
            pk = set_string(pk, names(pk)[k][0], strings[k])
    b = hkpackfile.Packfile(pk).base
    if motion is not None:
        mc, _ = motion_cinfo(pk)
        new = motion_rule(pk) if motion == "rule" else motion
        pk = pk[:b + mc] + new + pk[b + mc + 0x70:]
    if mat is not None:
        m, _ = material(pk)
        pk = pk[:b + m] + mat + pk[b + m + 0x48:]
    if quality is not None:
        _, cinfo = body_shape(hkpackfile.Packfile(pk))
        pk = pk[:b + cinfo + 0x10] + bytes([quality]) + pk[b + cinfo + 0x11:]
    if pose is not None:
        _, cinfo = body_shape(hkpackfile.Packfile(pk))
        pk = pk[:b + cinfo + 0x30] + pose + pk[b + cinfo + 0x50:]
    if mprops is not None:
        m, old = motion_properties(pk)
        assert len(old) == len(mprops)
        pk = pk[:b + m] + mprops + pk[b + m + len(old):]
    return head + pk


def layout(pk):
    """Non-shape structure of a _col.pfxc packfile: classes of the objects before the body shape, hknpPhysicsSystemData
    array counts (materials, motion properties, motion cinfos, bodies, constraints, referenced objects) and the number of
    local/global fixups before the body shape."""
    pf = hkpackfile.Packfile(pk)
    root, _ = body_shape(pf)
    (so,) = pf.obj("hknpPhysicsSystemData")
    m = pf.ptr[so + 0x10]
    return (tuple(n for o, n in pf.objs if o < root), tuple(pf.array(so + k)[1] for k in range(0x10, 0x70, 0x10)),
            sum(a < root for a, _ in pf.local), sum(a < root for a, _, _ in pf.glob),
            "material name" if m in pf.ptr else "")


def compound_selftest(template_name="models/jc_environments/structures/rural/elements/electrical_addons/"
                                    "electrical_addons_conduit_box_02_col.pfxc", n=None, files=None):
    """Every vanilla _col.pfxc whose body shape is an hknpStaticCompoundShape, rebuilt from another vanilla compound file
    (`template_name`) + its own shape block, its three strings, motion cinfo and motion properties, material values, body
    quality and body pose, must come out byte for byte (`files`: [(name, bytes)] instead of reading all from the DB); motion_rule is compared numerically on the bodies it applies to (identity pose, mass
    500: the others store the COM in the posed frame or use another mass)."""
    from asset_closure import Store
    st = Store(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "assets.db"))
    tmpl = st.read(template_name)[2]
    ok = tot = 0
    worst = {}
    other = {}
    rule_n = 0
    ident = None
    bad_rule = []
    for nm, d in files if files is not None else vanilla_files(n):
        _, pk = split(d)
        pf = hkpackfile.Packfile(pk)
        root, _ = body_shape(pf)
        if dict(pf.objs)[root] != "hknpStaticCompoundShape":
            continue
        lay = layout(pk)
        if lay != layout(split(tmpl)[1]):
            # not the template's non-shape layout (e.g. a material with an empty name string, several bodies): the
            # writer only swaps the shape graph, strings and fixed-size settings, so these are out of its scope
            other[lay] = other.get(lay, 0) + 1
            continue
        tot += 1
        mc = motion_cinfo(pk)[1]
        cinfo = body_shape(pf)[1]
        pose = pf.d[pf.base + cinfo + 0x30:pf.base + cinfo + 0x50]
        if ident is None:
            tp = hkpackfile.Packfile(split(tmpl)[1])
            tc = body_shape(tp)[1]
            ident = tp.d[tp.base + tc + 0x30:tp.base + tc + 0x50]
        out = compound_file(tmpl, shape_block(pk, root), [s for _, s in names(pk)], mc, material(pk)[1],
                            pf.d[pf.base + cinfo + 0x10], pose, motion_properties(pk)[1])
        if out == d:
            ok += 1
        elif tot - ok <= 5:
            k = min(len(out), len(d))
            diff = [i for i in range(k) if out[i] != d[i]]
            print(f"DIFF {nm}: {len(out)} vs {len(d)} B, first diffs {[hex(i) for i in diff[:8]]}")
        if pose != ident or struct.unpack_from("<f", mc, 4)[0] != np.float32(0.002):
            continue
        rule_n += 1
        rule = motion_rule(pk)
        a = np.frombuffer(rule, "<f4")
        v = np.frombuffer(mc, "<f4")
        e = {"+08 M/mass": abs(a[2] - v[2]) / abs(v[2])}
        Ia, ca = inertia_world(rule)
        Iv, cv = inertia_world(mc)
        e["inertia tensor (model frame)"] = float(np.abs(Ia - Iv).max() / np.abs(Iv).max())
        e["com"] = float(np.abs(ca - cv).max())
        for k, x in e.items():
            worst[k] = max(worst.get(k, 0.0), x)
        if e["inertia tensor (model frame)"] > 1e-3:
            bad_rule.append(nm)
        assert mc[:8] == motion_rule(pk)[:8] and mc[0x50:] == motion_rule(pk)[0x50:]
    print(f"{ok}/{tot} compound files with the template's layout rebuild byte for byte from "
          f"{template_name.rsplit('/', 1)[1]}; other layouts (skipped): {sum(other.values())}")
    for lay, c in sorted(other.items(), key=lambda t: -t[1])[:5]:
        print(f"  {c:4d} x {lay}")
    print(f"motion_rule vs vanilla motion cinfo ({rule_n} identity-pose mass-500 bodies): {len(bad_rule)} with an inertia "
          f"tensor off by > 0.1 % {bad_rule[:3]}; worst errors:", {k: f"{v:.1e}" for k, v in worst.items()})
    return ok == tot


def selftest(n):
    ok = tot = 0
    kinds = {}
    for nm, d in vanilla_files(n):
        f = File(d)
        k = tuple(sorted(set(c for _, c in f.pf.objs) - {"hkRootLevelContainer", "hkxScene", "hknpPhysicsSceneData",
                                                          "hknpPhysicsSystemData", "hkRefCountedProperties",
                                                          "hknpShapeMassProperties"}))
        kinds[k] = kinds.get(k, 0) + 1
        if not f.objs("hknpConvexPolytopeShape"):
            continue
        tot += 1
        if rebuild(d) == d:
            ok += 1
        else:
            print("DIFF", nm)
    for k, c in sorted(kinds.items(), key=lambda t: -t[1]):
        print(f"  {c:5d} {', '.join(k)}")
    print(f"{ok}/{tot} files with convex polytopes rebuild byte for byte")
    return ok == tot


def info(f):
    pf = f.pf
    for o, n in pf.objs:
        print(f"  {o:#7x} {f.size[o]:#6x} {n}")
    for o in f.objs("hknpConvexPolytopeShape"):
        p = f.polytope(o)
        print(f"  polytope {o:#x}: flags {p['flags']:#x} radius {p['radius']:.4f} user {p['user']} verts {len(p['verts'])} "
              f"planes {len(p['planes'])} faces {len(p['faces'])} indices {len(p['indices'])} rel {p['rel']}")
    for o in f.objs("hknpShapeMassProperties"):
        print(f"  mass {o:#x}: {f.mass(o)}")


def vanilla_files(n=None, seed=1):
    from asset_closure import Store
    st = Store(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "assets.db"))
    names = sorted({r[0] for r in st.con.execute("SELECT DISTINCT name FROM bentry WHERE name LIKE '%.pfxc' AND offset != 0")})
    if n:
        rng = np.random.default_rng(seed)
        names = [names[i] for i in sorted(rng.choice(len(names), min(n, len(names)), replace=False))]
    for nm in names:
        d = st.read(nm)[2]
        if d and d[:4] == b"PFX\0":
            yield nm, d


def main(argv):
    if not argv:
        sys.exit(__doc__)
    if argv[0] == "info":
        p = argv[1]
        if os.path.exists(p):
            d = open(p, "rb").read()
        else:
            d = next(dd for nm, dd in vanilla_files() if nm == p)
        info(File(d))
    elif argv[0] == "selftest":
        sys.exit(0 if selftest(int(argv[1]) if len(argv) > 1 else 300) else 1)
    elif argv[0] == "compound-selftest":
        sys.exit(0 if compound_selftest(n=int(argv[1]) if len(argv) > 1 else None) else 1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
