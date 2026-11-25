"""AI navmesh tiles (ai/tiles/X_Z.navmeshc): parse, rebuild, summarise (docs/navmesh.md).

A tile is a Havok 2014.1 binary packfile (hk_2014.1.0-r1, x64) loaded in place by CHavokAiWorld::CreateMesh:
hkRootLevelContainer with three named variants
    "mesh"       hkaiNavMesh                    (faces, edges, vertices in world space, streaming sets, face/edge data)
    "graph"      hkaiDirectedGraphExplicitCost  (cluster graph: one node per face cluster)
    "statictree" hkcdStaticAabbTree -> hkcdStaticTreeDefaultTreeStorage6 (face BVH for the query mediator)
Layouts are the May-2016 PDB's (tools/re/pdb_types.py); `selftest` proves them by rebuilding vanilla tiles byte for byte.

Usage: python tools/re/navmesh.py extract <game_root> <out_dir>   (every vanilla tile; patch_win64 first)
       python tools/re/navmesh.py info <tile.navmeshc> ...
       python tools/re/navmesh.py selftest <tile.navmeshc | dir> ...
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hkpackfile import Packfile  # noqa: E402
from hash_names import hashlittle  # noqa: E402

TILE = 512.0
WORLD0 = -16384.0
GRID = 64


def tile_uid(x, z):
    """Section UID = hashlittle("ai/tiles/X_Z"): stored as hkaiNavMesh::m_userData and hkaiStreamingSet::m_thisUid."""
    return hashlittle(f"ai/tiles/{x}_{z}".encode())


def _origin(origin):
    """(ox, oz) of the tile grid: None = vanilla's WORLD0 on both axes, a number = the same on both, else a pair. The DLL feature
    world_size (`navmesh`) counts the ids from a per-axis origin (Europe: -27,648 / -39,936, 128 x 128 tiles)."""
    if origin is None:
        return WORLD0, WORLD0
    if isinstance(origin, (int, float)):
        return origin, origin
    return origin[0], origin[1]


def tile_of(wx, wz, origin=None):
    ox, oz = _origin(origin)
    return int((wx - ox) // TILE), int((wz - oz) // TILE)


def tile_bounds(x, z, origin=None):
    """World (x0, z0, x1, z1) of tile x_z. File index i = z * 64 + x (CNavMeshStreamer::BeginQueueLoad); with `origin` (ox, oz) the grid
    starts there (world_size `navmesh`: tile X_Z covers [ox + 512 X, +512) x [oz + 512 Z, +512))."""
    ox, oz = _origin(origin)
    return ox + x * TILE, oz + z * TILE, ox + (x + 1) * TILE, oz + (z + 1) * TILE


# record formats (little endian)
FACE = "<iihhhH"     # startEdge, startUserEdge, numEdges, numUserEdges, clusterIndex, padding (0xcdcd in vanilla)
EDGE = "<iiIIBBH"    # a, b, oppositeEdge, oppositeFace, flags, paddingByte, userEdgeCost (hkHalf, raw)
VEC4 = "<4f"
NODE = "<ii"         # graph node: startEdgeIndex, numEdges
GEDGE = "<HHI"       # graph edge: cost (hkHalf, raw; ~3D distance between cluster positions), flags, target
MESHCONN = "<4i"     # hkaiStreamingSet::NavMeshConnection
GRAPHCONN = "<iiIH2x"  # hkaiStreamingSet::GraphConnection (16 B)
VOLCONN = "<ii"

CLASSES = ["hkClass", "hkClassMember", "hkClassEnum", "hkClassEnumItem", "hkRootLevelContainer", "hkaiNavMesh",
           "hkaiDirectedGraphExplicitCost", "hkcdStaticAabbTree", "hkcdStaticTreeDefaultTreeStorage6"]

EDGE_ORIGINAL = 4
EDGE_EXTERNAL_OPPOSITE = 64


def half_to_float(h):
    """hkHalf = upper 16 bits of a float32 (bfloat16), not IEEE half."""
    return struct.unpack("<f", struct.pack("<I", h << 16))[0]


def float_to_half(f):
    """Round to nearest (vanilla costs sit within 1 ulp of the float)."""
    u = struct.unpack("<I", struct.pack("<f", f))[0]
    return ((u + 0x8000) >> 16) & 0xFFFF


# ---------------------------------------------------------------- parse

def _arr(pf, off, fmt):
    p, n, _ = pf.array(off)
    if p is None:
        assert n == 0
        return []
    size = struct.calcsize(fmt)
    return [struct.unpack_from(fmt, pf.d, pf.base + p + i * size) for i in range(n)]


def _ssets(pf, off):
    p, n, _ = pf.array(off)
    out = []
    for i in range(n):
        o = p + i * 56
        this, opp = struct.unpack_from("<II", pf.d, pf.base + o)
        out.append({"this": this, "opp": opp, "mesh": _arr(pf, o + 8, MESHCONN), "graph": _arr(pf, o + 0x18, GRAPHCONN),
                    "volume": _arr(pf, o + 0x28, VOLCONN)})
    return out


def parse(data):
    pf = Packfile(data)
    B, d = pf.base, pf.d
    nm = pf.obj("hkaiNavMesh")[0]
    mesh = {
        "faces": _arr(pf, nm + 0x10, FACE), "edges": _arr(pf, nm + 0x20, EDGE), "vertices": _arr(pf, nm + 0x30, VEC4),
        "streaming_sets": _ssets(pf, nm + 0x40),
        "face_data": [v[0] for v in _arr(pf, nm + 0x50, "<i")], "edge_data": [v[0] for v in _arr(pf, nm + 0x60, "<i")],
    }
    mesh["face_stride"], mesh["edge_stride"], mesh["flags"] = struct.unpack_from("<iiB", d, B + nm + 0x70)
    mesh["aabb"] = struct.unpack_from("<8f", d, B + nm + 0x80)
    mesh["erosion_radius"], = struct.unpack_from("<f", d, B + nm + 0xA0)
    mesh["user_data"], = struct.unpack_from("<Q", d, B + nm + 0xA8)
    graph = None
    if pf.obj("hkaiDirectedGraphExplicitCost"):
        g = pf.obj("hkaiDirectedGraphExplicitCost")[0]
        graph = {"positions": _arr(pf, g + 0x10, VEC4), "nodes": _arr(pf, g + 0x20, NODE), "edges": _arr(pf, g + 0x30, GEDGE),
                 "node_data": [v[0] for v in _arr(pf, g + 0x40, "<I")], "edge_data": [v[0] for v in _arr(pf, g + 0x50, "<I")],
                 "streaming_sets": _ssets(pf, g + 0x68)}
        graph["node_stride"], graph["edge_stride"] = struct.unpack_from("<ii", d, B + g + 0x60)
    st = pf.obj("hkcdStaticTreeDefaultTreeStorage6")[0]
    p, n, _ = pf.array(st)
    tree = {"nodes": d[B + p:B + p + 6 * n], "domain": struct.unpack_from("<8f", d, B + st + 0x10),
            "should_delete": d[B + pf.obj("hkcdStaticAabbTree")[0] + 0x10]}
    return {"mesh": mesh, "graph": graph, "tree": tree}


# ---------------------------------------------------------------- build

HEADER_TEMPLATE = None  # first 0x1f0 bytes (header, 3 section headers, __classnames__): constant in all vanilla tiles


def _header():
    """Packfile header + section headers + class names, built from scratch (identical to the vanilla bytes)."""
    cn = bytearray()
    names = {}
    sigs = {"hkClass": 0x33d42383, "hkClassMember": 0xb0efa719, "hkClassEnum": 0x8a3609cf, "hkClassEnumItem": 0xce6f8a6c,
            "hkRootLevelContainer": 0x2772c11e, "hkaiNavMesh": 0x6d493bdb, "hkaiDirectedGraphExplicitCost": 0x2f02d92c,
            "hkcdStaticAabbTree": 0x99e8d0cb, "hkcdStaticTreeDefaultTreeStorage6": 0x33735476}
    for c in CLASSES:
        cn += struct.pack("<IB", sigs[c], 9)
        names[c] = len(cn)
        cn += c.encode() + b"\0"
    cn += b"\xff" * (-len(cn) % 16)
    h = bytearray(0x50)
    h[0:8] = b"\x57\xe0\xe0\x57\x10\xc0\xc0\x10"
    struct.pack_into("<II4B5i", h, 8, 0, 11, 8, 1, 0, 1, 3, 2, 0, 0, names["hkRootLevelContainer"])
    h[0x28:0x38] = b"hk_2014.1.0-r1\0\xff"
    struct.pack_into("<IhH", h, 0x38, 0, 0x15, 0x10)
    h[0x40] = 0x14  # predicate array (0x10 bytes): one entry, 20
    secs = bytearray()
    cn_start = 0x50 + 3 * 0x40
    data_start = cn_start + len(cn)
    for tag, start, size in (("__classnames__", cn_start, len(cn)), ("__types__", data_start, 0), ("__data__", data_start, None)):
        s = bytearray(0x40)
        s[:len(tag)] = tag.encode()
        s[19] = 0xFF
        sz = 0 if size is None else size
        struct.pack_into("<7I", s, 20, start, *([sz] * 6))
        s[0x30:] = b"\xff" * 16
        secs += s
    return h, secs, cn, names


class _Writer:
    def __init__(self):
        self.b = bytearray()
        self.local, self.glob, self.virt = [], [], []

    def pad(self, fill=0x7F):
        self.b += bytes([fill]) * (-len(self.b) % 16)

    def put(self, raw):
        off = len(self.b)
        self.b += raw
        return off

    def array_header(self, at, items):
        struct.pack_into("<iI", self.b, at + 8, len(items), 0x80000000 | len(items))

    def array_data(self, at, items, fmt):
        """Write the elements of the hkArray whose header is at `at` (empty arrays: no data, no fixup)."""
        self.array_header(at, items)
        if not items:
            return None
        self.pad()
        off = len(self.b)
        self.local.append((at, off))
        for it in items:
            self.b += struct.pack(fmt, *(it if isinstance(it, tuple) else (it,)))
        return off


def _write_ssets(w, at, ssets):
    w.array_header(at, ssets)
    if not ssets:
        return
    w.pad()
    base = len(w.b)
    w.local.append((at, base))
    for s in ssets:
        w.b += struct.pack("<II", s["this"], s["opp"]) + bytes(48)
    for i, s in enumerate(ssets):  # nested arrays after the set array (order unverified: all vanilla sets are empty)
        o = base + i * 56
        w.array_data(o + 8, s["mesh"], MESHCONN)
        w.array_data(o + 0x18, s["graph"], GRAPHCONN)
        w.array_data(o + 0x28, s["volume"], VOLCONN)


def build(tile):
    mesh, graph, tree = tile["mesh"], tile["graph"], tile["tree"]
    h, secs, cn, names = _header()
    w = _Writer()
    variants = [("mesh", "hkaiNavMesh")] + ([("graph", "hkaiDirectedGraphExplicitCost")] if graph else []) \
        + [("statictree", "hkcdStaticAabbTree")]
    w.put(bytes(16))
    w.array_header(0, variants)
    w.local.append((0, len(w.b)))
    var0 = w.put(bytes(24 * len(variants)))
    for i, (name, cls) in enumerate(variants):
        for k, s in enumerate((name, cls)):
            w.local.append((var0 + i * 24 + 8 * k, len(w.b)))
            w.b += s.encode() + b"\0"
            w.pad()
    objs = {}

    # hkaiNavMesh
    w.pad()
    nm = objs["hkaiNavMesh"] = w.put(bytes(0xB0))
    struct.pack_into("<iiB", w.b, nm + 0x70, mesh["face_stride"], mesh["edge_stride"], mesh["flags"])
    struct.pack_into("<8f", w.b, nm + 0x80, *mesh["aabb"])
    struct.pack_into("<fIQ", w.b, nm + 0xA0, mesh["erosion_radius"], 0, mesh["user_data"])
    w.array_data(nm + 0x10, mesh["faces"], FACE)
    w.array_data(nm + 0x20, mesh["edges"], EDGE)
    w.array_data(nm + 0x30, mesh["vertices"], VEC4)
    _write_ssets(w, nm + 0x40, mesh["streaming_sets"])
    w.array_data(nm + 0x50, mesh["face_data"], "<i")
    w.array_data(nm + 0x60, mesh["edge_data"], "<i")

    if graph:
        w.pad()
        g = objs["hkaiDirectedGraphExplicitCost"] = w.put(bytes(0x78))
        struct.pack_into("<ii", w.b, g + 0x60, graph["node_stride"], graph["edge_stride"])
        w.array_data(g + 0x10, graph["positions"], VEC4)
        w.array_data(g + 0x20, graph["nodes"], NODE)
        w.array_data(g + 0x30, graph["edges"], GEDGE)
        w.array_data(g + 0x40, graph["node_data"], "<I")
        w.array_data(g + 0x50, graph["edge_data"], "<I")
        _write_ssets(w, g + 0x68, graph["streaming_sets"])

    w.pad()
    at = objs["hkcdStaticAabbTree"] = w.put(bytes(0x20))
    w.b[at + 0x10] = tree["should_delete"]
    st = objs["hkcdStaticTreeDefaultTreeStorage6"] = w.put(bytes(0x30))
    w.glob.append((at + 0x18, st))
    struct.pack_into("<8f", w.b, st + 0x10, *tree["domain"])
    n = len(tree["nodes"]) // 6
    struct.pack_into("<iI", w.b, st + 8, n, 0x80000000 | n)
    w.pad()
    w.local.append((st, len(w.b)))
    w.b += tree["nodes"]
    w.pad()

    for i, (_, cls) in enumerate(variants):
        w.glob.insert(i, (var0 + i * 24 + 16, objs[cls]))
    order = ["hkRootLevelContainer", "hkaiNavMesh", "hkaiDirectedGraphExplicitCost", "hkcdStaticAabbTree",
             "hkcdStaticTreeDefaultTreeStorage6"]
    objs["hkRootLevelContainer"] = 0
    virt = [(objs[c], names[c]) for c in order if c in objs]

    def tab(rows, fmt):
        t = b"".join(struct.pack(fmt, *r) for r in rows)
        return t + b"\xff" * (-len(t) % 16)
    lt = tab(w.local, "<2I")  # emission order (vanilla: nested set arrays follow their parent)
    gt = tab([(a, 2, b) for a, b in w.glob], "<3I")
    vt = tab([(a, 0, b) for a, b in virt], "<3I")
    lf = len(w.b)
    gf, vf = lf + len(lt), lf + len(lt) + len(gt)
    end = vf + len(vt)
    struct.pack_into("<6I", secs, 0x80 + 24, lf, gf, vf, end, end, end)
    return bytes(h + secs + cn + w.b + lt + gt + vt)


# ---------------------------------------------------------------- commands

def info(path):
    t = parse(open(path, "rb").read())
    m, g = t["mesh"], t["graph"]
    name = os.path.basename(path).split(".")[0]
    x, z = map(int, name.split("_"))
    print(f"{name}: faces {len(m['faces'])} edges {len(m['edges'])} verts {len(m['vertices'])} "
          f"clusters {len(g['nodes']) if g else '-'} uid {m['user_data']:#x} (expected {tile_uid(x, z):#x}) "
          f"sets {[hex(s['opp']) for s in m['streaming_sets']]} tile {tile_bounds(x, z)} aabb {m['aabb']}")


def extract(root, out):
    """Copy every ai/tiles/X_Z.navmeshc out of the archives: patch_win64 first, then archives_win64, then dlc_win64.

    .tab = 12-byte header, then (name hash, offset, size) records into the .arc. A hit whose data isn't a packfile is a hash
    collision (ai/tiles/51_30.navmeshc vs an FSB5 bank in patch_win64/game4) and is skipped."""
    import glob
    want = {hashlittle(f"ai/tiles/{x}_{z}.navmeshc".encode()): (x, z) for x in range(GRID) for z in range(GRID)}
    hits = {}
    for pat in ("patch_win64/*.tab", "archives_win64/*.tab", "dlc_win64/**/*.tab"):
        for t in sorted(glob.glob(os.path.join(root, pat), recursive=True)):
            d = open(t, "rb").read()
            for q in range(12, len(d) - 11, 12):
                h, off, size = struct.unpack_from("<3I", d, q)
                if h in want:
                    hits.setdefault(want[h], []).append((t, off, size))
    os.makedirs(out, exist_ok=True)
    n = 0
    for (x, z), cands in sorted(hits.items()):
        for t, off, size in cands:
            with open(t[:-3] + "arc", "rb") as f:
                f.seek(off)
                data = f.read(size)
            if data[:8] == b"\x57\xe0\xe0\x57\x10\xc0\xc0\x10":
                open(os.path.join(out, f"{x}_{z}.navmeshc"), "wb").write(data)
                n += 1
                break
            print(f"{x}_{z}: hash collision in {t}, skipped")
    print(f"{n} tiles -> {out}")


def _expand(paths):
    """Directories expand to their *.navmeshc files (Windows argument length)."""
    import glob
    return [q for p in paths for q in (sorted(glob.glob(os.path.join(p, "*.navmeshc"))) if os.path.isdir(p) else [p])]


def selftest(paths):
    paths = _expand(paths)
    ok = 0
    for p in paths:
        d = open(p, "rb").read()
        out = build(parse(d))
        same = out == d
        ok += same
        if not same:
            first = next((i for i in range(min(len(out), len(d))) if out[i] != d[i]), min(len(out), len(d)))
            print(f"{p}: DIFFERS (len {len(out)} vs {len(d)}, first diff at {first:#x})")
    print(f"byte-identical: {ok} of {len(paths)}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "info":
        for a in _expand(args):
            info(a)
    elif cmd == "selftest":
        selftest(args)
    elif cmd == "extract":
        extract(*args)
    else:
        sys.exit(__doc__)
