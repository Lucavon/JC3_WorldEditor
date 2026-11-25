"""Terrain collision (PhysicsStreamPatchType) bounding volumes: decode / check / refit.

The physics block is a Havok 2014.1 packfile: hknpStaticCompoundShape of one SdfPrimitive per terrain
triangle. Contacts are sampled from the render data at runtime (docs/terrain.md), so after a height edit
only the bounding volumes are stale: the root AABB (stored in the shape and in hknpStaticCompoundShapeData)
and the hkcdStaticTree nodes (Codec3Axis6, 6 bytes each).

Usage: python tools/re/terrain_physics.py check <unpacked_dir> <lod>
       python tools/re/terrain_physics.py selftest <physics.bin> ...   (writer must rebuild vanilla ocean packfiles byte for byte)
"""
import struct
import sys
import os

sys.path.insert(0, os.path.dirname(__file__))


class Packfile:
    def __init__(self, data):
        self.d = bytearray(data)
        self.base, lf, gf, vf, ex, _, _ = struct.unpack_from("<7I", self.d, 0xC0 + 20)
        self.objs = []
        for q in range(self.base + vf, min(self.base + ex, len(self.d) - 11), 12):
            src, _, name = struct.unpack_from("<3I", self.d, q)
            if src == 0xFFFFFFFF:
                break
            end = self.d.index(b"\0", 0x100 + name)
            self.objs.append((src, self.d[0x100 + name:end].decode()))
        self.fix = {}
        for q in range(self.base + lf, self.base + gf, 8):
            a, b = struct.unpack_from("<2I", self.d, q)
            if a == 0xFFFFFFFF:
                break
            self.fix[a] = b

    def obj(self, cls):
        return [o for o, n in self.objs if n == cls]

    def tree(self):
        """Return (domain_offset, nodes_offset, node_count) of the hknpStaticCompoundShapeData tree."""
        scs = self.obj("hknpStaticCompoundShapeData")[0]
        count = struct.unpack_from("<I", self.d, self.base + scs + 0x18)[0] & 0x3FFFFFFF
        return self.base + scs + 0x20, self.base + self.fix[scs + 0x10], count

    def primitive_triangles(self, quad_infos):
        """Triangle index per leaf key: SdfPrimitive+0x38 holds the engine ID quad<<8 | local.

        Not always the identity: triangles without collision are skipped (09_54_61 skips one).
        """
        first = [struct.unpack_from("<I", quad_infos, q * 24)[0] & 0x7FFFFF for q in range(len(quad_infos) // 24)]
        ids = [struct.unpack_from("<I", self.d, self.base + o + 0x38)[0] for o in self.obj("SdfPrimitive")]
        return [first[i >> 8] + (i & 0xFF) for i in ids]

    def shape_aabb_offset(self):
        """Offset of the root AABB copy inside hknpStaticCompoundShape (found by matching the tree domain)."""
        dom, _, _ = self.tree()
        shp = self.base + self.obj("hknpStaticCompoundShape")[0]
        want = bytes(self.d[dom:dom + 32])
        off = self.d.find(want, shp, shp + 0x200)
        assert off >= 0, "shape AABB not found"
        return off


INV226 = 1.0 / 226.0


def decode_child(parent, xyz):
    """Codec3Axis: per axis, high nibble^2 / 226 of the extent off the min, low nibble^2 / 226 off the max."""
    lo, hi = list(parent[0]), list(parent[1])
    for a in range(3):
        ext = parent[1][a] - parent[0][a]
        lo[a] = parent[0][a] + (xyz[a] >> 4) ** 2 * INV226 * ext
        hi[a] = parent[1][a] - (xyz[a] & 15) ** 2 * INV226 * ext
    return lo, hi


def walk(pf):
    """Yield (node_index, aabb, is_leaf, value). value = leaf key, or right-child offset in leaves (2 nodes each)."""
    dom, nodes, count = pf.tree()
    root = (list(struct.unpack_from("<3f", pf.d, dom)), list(struct.unpack_from("<3f", pf.d, dom + 16)))
    out = []

    def rec(i, parent):
        x, y, z, hi, lo = struct.unpack_from("<4BH", pf.d, nodes + i * 6)
        box = decode_child(parent, (x, y, z))
        if hi & 0x80:
            out.append((i, box, False, lo | (hi & 0x7F) << 16))
            rec(i + 1, box)
            rec(i + 2 * (lo | (hi & 0x7F) << 16), box)
        else:
            out.append((i, box, True, lo | hi << 16))
    rec(0, root)
    assert len(out) == count, (len(out), count)
    return out


def _nibble_lo(pmin, ext, target):
    """Largest n with pmin + n^2/226*ext <= target (box only grows)."""
    n = 15
    while n and pmin + n * n * INV226 * ext > target:
        n -= 1
    return n


def _nibble_hi(pmax, ext, target):
    n = 15
    while n and pmax - n * n * INV226 * ext < target:
        n -= 1
    return n


ROOT_STEP = 8.0  # m: the edit path grows the root in steps, so the live editor rarely has to recreate the patch body (LT-3)
SHAPE_AABB = 0x80  # the root AABB copy inside hknpStaticCompoundShape (vanilla: equal to the tree domain; the DLL reads it here)


def tree_bytes(pf):
    """The bytes the live editor writes into the loaded packfile (LTP1 array `collision_tree`, LT-3): tree domain min / max (xyzw,
    32 B), the shape's root AABB copy (32 B), then the nodes (6 B each). Plain data: loadInPlace leaves them as in the file."""
    dom, nodes, count = pf.tree()
    shp = pf.base + pf.obj("hknpStaticCompoundShape")[0] + SHAPE_AABB
    return bytes(pf.d[dom:dom + 32]) + bytes(pf.d[shp:shp + 32]) + bytes(pf.d[nodes:nodes + 6 * count])


def refit(pf, grow, root_step=0.0):
    """Grow leaf boxes and re-encode the tree conservatively.

    grow: {leaf_key: (lo, hi)}, boxes the leaf must cover in addition to its current box.
    Updates the node bytes, the tree domain and the shape's copy of it, in place. Returns the number of node
    records that changed. With an empty `grow`, the tree must come out byte-identical (self-test).
    root_step > 0: a root side that must grow moves out to the next multiple of root_step (the others keep their bytes), so
    a growing stroke changes the root, and the body's broadphase box, only every root_step metres.
    """
    dom, nodes, count = pf.tree()
    shape_off = pf.shape_aabb_offset()
    tree = walk(pf)
    box = {i: (list(b[0]), list(b[1])) for i, b, _, _ in tree}
    info = {i: (leaf, v) for i, _, leaf, v in tree}

    def union(a, b):
        return [min(a[0][k], b[0][k]) for k in range(3)], [max(a[1][k], b[1][k]) for k in range(3)]

    memo = {}

    def need(i):  # bottom-up: the box node i must cover
        if i not in memo:
            leaf, v = info[i]
            if leaf:
                memo[i] = union(box[i], grow[v]) if v in grow else box[i]
            else:
                kids = union(need(i + 1), need(i + 2 * v))
                # children may exceed the parent by float noise (see enc); only grow for real
                grown = any(kids[0][a] < box[i][0][a] - 1e-3 or kids[1][a] > box[i][1][a] + 1e-3 for a in range(3))
                memo[i] = union(box[i], kids) if grown else box[i]
        return memo[i]

    target = need(0)
    root = (list(struct.unpack_from("<3f", pf.d, dom)), list(struct.unpack_from("<3f", pf.d, dom + 16)))
    if target != root and union(root, target) != root:
        if root_step:
            import math
            lo = [math.floor((target[0][a] - 1e-3) / root_step) * root_step if target[0][a] < root[0][a] else root[0][a] for a in range(3)]
            hi = [math.ceil((target[1][a] + 1e-3) / root_step) * root_step if target[1][a] > root[1][a] else root[1][a] for a in range(3)]
            root = (lo, hi)
        else:
            root = union(root, target)
            # float32 round outward
            root = ([struct.unpack("<f", struct.pack("<f", x))[0] - 1e-3 for x in root[0]],
                    [struct.unpack("<f", struct.pack("<f", x))[0] + 1e-3 for x in root[1]])
        struct.pack_into("<3f", pf.d, dom, *root[0])
        struct.pack_into("<3f", pf.d, dom + 16, *root[1])
        struct.pack_into("<3f", pf.d, shape_off, *root[0])
        struct.pack_into("<3f", pf.d, shape_off + 16, *root[1])
    changed = 0

    def enc(i, parent):  # top-down, quantising against the parent's *decoded* box
        nonlocal changed
        t = need(i)
        off = nodes + i * 6
        orig = bytes(pf.d[off:off + 3])
        lo0, hi0 = decode_child(parent, orig)
        # 1 mm tolerance: flat areas have zero-extent axes that Havok encodes as F/F (box inverted by ~1e-5 m)
        if all(lo0[a] <= t[0][a] + 1e-3 and hi0[a] >= t[1][a] - 1e-3 for a in range(3)):
            xyz = list(orig)  # still covers: keep (also keeps untouched subtrees byte-identical)
        else:
            xyz = []
            for a in range(3):
                ext = parent[1][a] - parent[0][a]
                xyz.append(_nibble_lo(parent[0][a], ext, t[0][a]) << 4 | _nibble_hi(parent[1][a], ext, t[1][a]))
        if bytes(pf.d[off:off + 3]) != bytes(xyz):
            pf.d[off:off + 3] = bytes(xyz)
            changed += 1
        dec = decode_child(parent, xyz)
        leaf, v = info[i]
        if not leaf:
            enc(i + 1, dec)
            enc(i + 2 * v, dec)
    enc(0, root)
    return changed


def triangle_aabbs(unpacked_dir, lod):
    """Exact-ish AABBs of every displaced terrain triangle (patch-local X/Z, world Y) from the render data."""
    import terrain_mesh as tm
    idx, verts, disp, w, h = tm.load(unpacked_dir, lod)
    boxes = []
    for t in range(len(idx) // 3):
        pts = list(tm.displaced([0, 1, 2], [verts[i] for i in idx[t * 3:t * 3 + 3]], disp, w, h))
        boxes.append(([min(p[k] for p in pts) for k in range(3)], [max(p[k] for p in pts) for k in range(3)]))
    return boxes


# ---------------------------------------------------------------- writer (any primitive count)
#
# Layout of an ocean-style LOD 9 collision packfile (hk_2014.1.0-r1), identical in every vanilla ocean patch except for the
# marked fields (checked on 12 patches with N = 512..706):
#   0x000 header, 0x040 section headers (__classnames__ @0x100, __types__ empty, __data__ @0x1e0: local/global/virtual fixup
#         offsets, exports = imports = end), 0x100 class names
#   data (16-byte aligned objects, 0x7f padding):
#     0x000 hkRootLevelContainer (1 named variant "SdfCompound") + strings   -> SdfCompound
#     0x050 SdfCompound            +0x30 -> SdfPrimitiveSharedData, +0x38 -> shape
#     0x090 SdfPrimitiveSharedData
#     0x0a0 hknpStaticCompoundShape  +0x12 numShapeKeyBits = N.bit_length() (all vanilla patches, N 512..9366; a copied 10
#           left triangles >= 1024 without collision: user fell through, 2026-10-17), +0x60 instances ptr / +0x68 N / +0x6c 0x80000000|N, +0x80 AABB min.xyzw, +0x90 max, +0xc0 -> data
#     0x170 N instances (128 B): transform with packed W (+0x3c u16 = leaf node index), scale, +0x50 -> primitive
#           N SdfPrimitive (64 B): +0x10 = 3, +0x30 -> SdfPrimitiveSharedData, +0x38 = triangle ID (quad << 8 | local)
#           hknpStaticCompoundShapeData: +0x10 nodes ptr / +0x18 2N-1 / +0x1c 0x80000000|(2N-1), +0x20 domain min, +0x30 max,
#           +0x40 nodes (6 B each)
#   fixup tables padded with 0xff to 16 bytes; global fixups in order root, compound x2, instances, shape->data, primitives.

PACK_TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "extracted", "ocean", "unpacked", "09_09_41",
                             "physics.bin")


def _pad(b, fill, align=16):
    return b + bytes([fill]) * (-len(b) % align)


def build_packfile(ids, leaf_node, nodes, domain, aabb=None, template=PACK_TEMPLATE):
    """Write a collision packfile for len(ids) primitives.

    ids[k]: engine triangle ID of primitive k; leaf_node[k]: index of k's leaf in the tree; nodes: 6 * (2N - 1) bytes of
    hkcdStaticTree nodes (Codec3Axis6, leaf keys = primitive index); domain / aabb: ((x, y, z, w), (x, y, z, w)) for the tree
    domain and the shape's AABB (vanilla: equal).
    """
    t = open(template, "rb").read()
    tp = Packfile(t)
    B = tp.base
    n0 = len(tp.obj("SdfPrimitive"))
    tdata = t[B:]
    cls = {name: None for name in ("hkRootLevelContainer", "SdfCompound", "SdfPrimitiveSharedData", "hknpStaticCompoundShape",
                                   "SdfPrimitive", "hknpStaticCompoundShapeData")}
    _, lf, gf, vf, ex, _, _, _ = struct.unpack_from("<8I", t, 0xC0 + 20)
    for q in range(B + vf, B + ex - 11, 12):
        src, _, name = struct.unpack_from("<3I", t, q)
        if src == 0xFFFFFFFF:
            break
        end = t.index(b"\0", 0x100 + name)
        cls[t[0x100 + name:end].decode()] = name
    inst0, prim0, sd0 = 0x170, 0x170 + n0 * 128, 0x170 + n0 * 192
    n = len(ids)
    assert len(leaf_node) == n and len(nodes) == 6 * (2 * n - 1)
    aabb = aabb or domain
    head = bytearray(tdata[:0x170])
    struct.pack_into("<II", head, 0x108, n, 0x80000000 | n)
    head[0xA0 + 0x12] = n.bit_length()  # hknpShape::m_numShapeKeyBits (+0x10 u16 flags, +0x12 u8 bits, +0x13 u8 dispatch type)
    struct.pack_into("<4f4f", head, 0x120, *aabb[0], *aabb[1])
    inst_t, prim_t = tdata[inst0:inst0 + 128], tdata[prim0:prim0 + 64]
    inst, prim = bytearray(), bytearray()
    for k in range(n):
        b = bytearray(inst_t)
        struct.pack_into("<H", b, 0x3C, leaf_node[k])
        inst += b
        b = bytearray(prim_t)
        struct.pack_into("<I", b, 0x38, ids[k])
        prim += b
    sd = bytearray(tdata[sd0:sd0 + 0x40])
    struct.pack_into("<II", sd, 0x18, 2 * n - 1, 0x80000000 | (2 * n - 1))
    struct.pack_into("<4f4f", sd, 0x20, *domain[0], *domain[1])
    p_inst, p_prim = 0x170, 0x170 + n * 128
    p_sd = p_prim + n * 64
    data = _pad(bytes(head) + bytes(inst) + bytes(prim) + bytes(sd) + bytes(nodes), 0x7F)

    loc = [(0x0, 0x10), (0x10, 0x28), (0x18, 0x40), (0x100, p_inst), (p_sd + 0x10, p_sd + 0x40)]
    glo = [(0x20, 0x50), (0x80, 0x90), (0x88, 0xA0)] + [(p_inst + k * 128 + 0x50, p_prim + k * 64) for k in range(n)] \
        + [(0x160, p_sd)] + [(p_prim + k * 64 + 0x30, 0x90) for k in range(n)]
    vir = [(0x0, cls["hkRootLevelContainer"]), (0x50, cls["SdfCompound"]), (0x90, cls["SdfPrimitiveSharedData"]),
           (0xA0, cls["hknpStaticCompoundShape"])] + [(p_prim + k * 64, cls["SdfPrimitive"]) for k in range(n)] \
        + [(p_sd, cls["hknpStaticCompoundShapeData"])]
    ltab = _pad(b"".join(struct.pack("<2I", a, b) for a, b in loc), 0xFF)
    gtab = _pad(b"".join(struct.pack("<3I", a, 2, b) for a, b in glo), 0xFF)
    vtab = _pad(b"".join(struct.pack("<3I", a, 0, b) for a, b in vir), 0xFF)
    out = bytearray(t[:B])
    l_off = len(data)
    g_off = l_off + len(ltab)
    v_off = g_off + len(gtab)
    e_off = v_off + len(vtab)
    struct.pack_into("<7I", out, 0xC0 + 20, B, l_off, g_off, v_off, e_off, e_off, e_off)
    return bytes(out) + data + ltab + gtab + vtab


def build_tree(boxes):
    """Median-split BVH over leaf AABBs (key = index), depth-first. Returns (nodes bytes, leaf node index per key, root box).

    Root box = union of the boxes rounded outward in float32; nodes are quantised against their parent's decoded box."""
    union = lambda bs: ([min(b[0][a] for b in bs) for a in range(3)], [max(b[1][a] for b in bs) for a in range(3)])
    order = []

    def build(keys):
        me = len(order)
        order.append(None)
        if len(keys) == 1:
            order[me] = (boxes[keys[0]], keys[0], 0)
            return
        cen = {k: [(boxes[k][0][a] + boxes[k][1][a]) / 2 for a in range(3)] for k in keys}
        lo, hi = union([(c, c) for c in cen.values()])
        axis = max(range(3), key=lambda a: hi[a] - lo[a])
        keys = sorted(keys, key=lambda k: cen[k][axis])
        half = len(keys) // 2
        order[me] = (union([boxes[k] for k in keys]), None, half)
        build(keys[:half])
        build(keys[half:])

    sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))
    build(list(range(len(boxes))))
    f32 = lambda x: struct.unpack("<f", struct.pack("<f", x))[0]
    root = union(boxes)
    root = ([f32(x) - 1e-3 for x in root[0]], [f32(x) + 1e-3 for x in root[1]])
    root = ([f32(x) for x in root[0]], [f32(x) for x in root[1]])
    nodes = bytearray(6 * len(order))
    leaf_node = [0] * len(boxes)

    def enc(i, parent):
        box, key, left = order[i]
        xyz = []
        for a in range(3):
            ext = parent[1][a] - parent[0][a]
            xyz.append(_nibble_lo(parent[0][a], ext, box[0][a]) << 4 | _nibble_hi(parent[1][a], ext, box[1][a]))
        if key is None:
            struct.pack_into("<4BH", nodes, i * 6, *xyz, 0x80 | left >> 16, left & 0xFFFF)  # right child = i + 2 * left
            dec = decode_child(parent, xyz)
            enc(i + 1, dec)
            enc(i + 2 * left, dec)
        else:
            struct.pack_into("<4BH", nodes, i * 6, *xyz, key >> 16, key & 0xFFFF)
            leaf_node[key] = i

    enc(0, root)
    return bytes(nodes), leaf_node, root


def selftest(paths):
    """Rebuild vanilla ocean packfiles from their own IDs, leaf indices, nodes and AABBs; must be byte-identical."""
    ok = 0
    for p in paths:
        d = open(p, "rb").read()
        pf = Packfile(d)
        prims = pf.obj("SdfPrimitive")
        n = len(prims)
        ids = [struct.unpack_from("<I", d, pf.base + o + 0x38)[0] for o in prims]
        inst = pf.base + pf.fix[pf.obj("hknpStaticCompoundShape")[0] + 0x60]
        leaf = [struct.unpack_from("<H", d, inst + k * 128 + 0x3C)[0] for k in range(n)]
        dom, nodes, count = pf.tree()
        shp = pf.base + pf.obj("hknpStaticCompoundShape")[0] + 0x80
        rd4 = lambda o: (struct.unpack_from("<4f", d, o), struct.unpack_from("<4f", d, o + 16))
        out = build_packfile(ids, leaf, d[nodes:nodes + 6 * count], rd4(dom), rd4(shp))
        same = out == d
        ok += same
        if not same:
            first = next((i for i in range(min(len(out), len(d))) if out[i] != d[i]), min(len(out), len(d)))
            print(f"{p}: N {n} DIFFERS (len {len(out)} vs {len(d)}, first diff at {first:#x})")
    print(f"byte-identical: {ok} of {len(paths)}")


def check(unpacked_dir, lod):
    pf = Packfile(open(os.path.join(unpacked_dir, "physics.bin"), "rb").read())
    nodes = walk(pf)
    leaves = [n for n in nodes if n[2]]
    keys = sorted(n[3] for n in leaves)
    print(f"{len(nodes)} nodes, {len(leaves)} leaves, keys {keys[0]}..{keys[-1]} unique={len(set(keys)) == len(keys)}")
    tri_boxes = triangle_aabbs(unpacked_dir, int(lod))
    tri_of = pf.primitive_triangles(open(os.path.join(unpacked_dir, "mesh0_QuadInfos.bin"), "rb").read())
    tris = [tri_boxes[t] for t in tri_of]
    worst = [0.0] * 6
    for _, (lo, hi), _, key in leaves:
        tlo, thi = tris[key]
        for a in range(3):
            worst[a] = max(worst[a], lo[a] - tlo[a])      # > 0: triangle sticks out below the leaf box
            worst[3 + a] = max(worst[3 + a], thi[a] - hi[a])  # > 0: sticks out above
    print("worst protrusion of a triangle outside its leaf box (m): min xyz %.2f %.2f %.2f, max xyz %.2f %.2f %.2f"
          % tuple(worst))
    slack = sorted((hi[1] - lo[1]) - (tris[key][1][1] - tris[key][0][1]) for _, (lo, hi), _, key in leaves)
    print("leaf Y slack (box height - triangle height): median %.2f m, p95 %.2f m" % (slack[len(slack) // 2],
                                                                                    slack[int(len(slack) * .95)]))


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "check":
        check(*args)
    elif cmd == "selftest":
        selftest(args)
    else:
        sys.exit(__doc__)
