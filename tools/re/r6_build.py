"""R6 build: CRoadObjects + RoadGraph edges (+ CTrainRoutes + routes) from closed curves (r6_track.py curve JSON).

spec.json (any number of rails and roads; "rail" / "road" = a one-item list, the schema-1 form):
  {"rails": [{"curve": "build/r6_rail/curve.json", "name": "jc3mod_rail", "trains": 3, "no_events": false, "spawn_tags": "",
              "routes": [{"trains": 3, "reverse": false, "no_events": false}, ...]}],   (routes optional; default: one
                                                                                      forward route of "trains")
   "roads": [{"curve": "build/r6_road/curve.json", "name": "jc3mod_islet_road", "traffic": "all", "direction": "both",
              "preset": "Asphalt 2 Lanes", ...}],       (more per-road keys: build_roads docstring)
   "road_location": {"location": "locations/world_locations/jc3mod_island/island_roads",
                     "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin", "index_from": "../dropzone"}}
  "name" is the (namespaced) object name, "tag" (optional) the base of the object-id tags ("<tag> <k>"; default "<name> road" /
  "<name> track"): the tracks step passes names.qualify / names.tag (tools/editor/naming.py).
  (without "road_location" the first road's location / index / index_from are used, as the schema-1 "road" had them)

Writes under <out> (dropzone layout):
  rails: global/rails.blo (vanilla + every rail's track objects + one CTrainRoute per route),
         global/railroadgraph.roadgraphc (+ one closed chain of edges per rail, each its own EdgeRegions component),
         global/routes.routec (+ one looping route per CTrainRoute: the rail's edges in order, or reversed)
  roads: <location>.nl (SARC: one .blo with every road's CRoadObjects), <index> (entries of index_from + ours),
         global/roadgraph.roadgraphc (+ one closed chain per road)
  sea lanes ("sea_lanes", "sea_location"): <location>.nl + global/waterroadgraph.roadgraphc (build_sea_lanes, R3)
  AI objects ("zones", "obstacles", "patrols", "air", "ai_location", "air_location"): ai_objects.py (R4)
Vanilla inputs come from the game's archives (asset_closure.Store, live copies), never from dropzone (except index_from).
"""
import copy
import hashlib
import json
import os
import pickle
import struct
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "adf"))
from asset_catalog import hashlittle  # noqa: E402
from asset_closure import cache_load, cache_save, sources_key  # noqa: E402
import rtpc  # noqa: E402
import propfile  # noqa: E402
import worldlayout  # noqa: E402
from r6_track import cat_sample, arclen, road_class, resolve, net_segments  # noqa: E402

WS = os.path.join(HERE, "..", "..")
SAMPLE_PATCH = 256              # m: a patch of the graphs' EdgeSamples grid (OffsetX / OffsetZ are u8 metres, so this stays 256)
H = lambda s: hashlittle(s.encode("latin-1") if isinstance(s, str) else s)
HX = lambda s: "%08X" % H(s)

CLASS, NAME, NAME_HASH, OID, WORLD, SPLINE = 0x1473B179, 0xD31AB684, 0x7D3A868C, 0xCFFF8405, 0x6CA6D4B9, 0x4070CCC1
ROAD_TYPE, SIZE, VISUAL = 0xAEE9B37C, 0xE3B6DC5D, 0x1019950C
PER_POINT = {0x0B16C30B: "_layer4", 0x37DDC364: "_layer2", 0x9F4D23D8: "_layer3", 0xA9AD3A57: "_width_scale",
             0xE42C7A43: "_normal_intensity"}
NUM_TRAINS, TRAIN_NAME_PROP = 0xF15F2EB4, NAME
# CRoad::m_TrafficFlags (+0x8c): authority_only 1, no_traffic 2, no_spawn 4 (CRoadObject::SetProperties 0x1404c2a00);
# the ambient spawner turns them into SPAWN_POINT_AUTHORITY_ONLY / HEAT_ONLY / no point (0x140dbfa00). roo.road1 has
# authority_only = 1, which left the islet road with Black Hand traffic only.
AUTHORITY_ONLY, NO_TRAFFIC, NO_SPAWN = 0x953FC088, 0x442E7325, 0xC4280BBF
TRAFFIC = {"all": (0, 0, 0), "authority": (1, 0, 0), "heat": (0, 1, 0), "none": (0, 0, 1)}
# CRoad::ETraverseType (CRoad+0x86, object property traverse_type; graph RoadInfo TraverseType, vanilla always equal):
# 0 BIDIRECTIONAL, 1 ONEWAY_FORWARD (spline order, towards NodeB), 2 ONEWAY_REVERSE. The ambient spawner (0x140dbfa00) only
# makes spawn points facing the allowed way(s); lane counts per side follow it (CRoad::GetLeftLaneCount 0x14052b550).
# roo.road1 is ONEWAY_REVERSE, which made the islet road's traffic run one way only.
TRAVERSE_TYPE = 0xC9B41F98
DIRECTION = {"both": 0, "forward": 1, "reverse": 2}
# More CRoadObject properties (R9_roads A7-A20); hashes verified against schema/vanilla/CRoadObject.json
NO_LARGE_VEHICLES, TRAFFIC_SCALAR, SPEED_LIMIT, SORT_BIAS = 0x49280B47, 0xFF792499, 0x4FFDB294, 0xAFA5EA3B
DECORATION_SET, DECORATION_SEED = 0x3BF2026E, 0xDC021FC6
BANKING, OPACITY = 0xF9EAAD7D, 0xEA5BAA5C
LAYER2, LAYER3, LAYER4, WIDTH_SCALE, NORMAL_INTENSITY = 0x37DDC364, 0x9F4D23D8, 0x0B16C30B, 0xA9AD3A57, 0xE42C7A43
TRAIN_SPAWN_TAGS = 0x34BEEC18

RAILS_BLO = "global/rails.blo"
RAIL_GRAPH = "global/railroadgraph.roadgraphc"
ROAD_GRAPH = "global/roadgraph.roadgraphc"
WATER_GRAPH = "global/waterroadgraph.roadgraphc"
WATER_BLO = "global/water_roads.blo"
ROUTES = "global/routes.routec"
ROAD_TEMPLATE_LOC = "locations/world_locations/world_roads/region_02_roads"
ROAD_TEMPLATE_BLO = os.path.join(WS, "extracted", "roads", "r02_nl", "locations", "world_locations", "world_roads",
                                 "region_02_roads.blo")


_STORE = None
_VANILLA = {}
_VANILLA_SHA = set()        # sha1 of the vanilla files read: load_adf keeps their decode on disk


def store():
    """One archive store per process (opening one reads the whole entry table: ~0.6 s, and a track build asked six times)."""
    global _STORE
    if _STORE is None:
        from asset_closure import Store
        from location_clone import DB
        _STORE = Store(DB)
    return _STORE


def vanilla(path):
    if path not in _VANILLA:                                   # (bytes: immutable, so every caller may share them)
        where, _, data = store().read(path)
        if data is None:
            raise SystemExit("not found: " + path)
        _VANILLA[path] = data
        _VANILLA_SHA.add(hashlib.sha1(data).digest())
    return _VANILLA[path]


# ---------------------------------------------------------------- ids
def oid_bytes(tag):
    """New objectid (a, b): a = hashlittle(tag), b = 16 bits of hashlittle(tag + '#b') (vanilla b is < 0x10000)."""
    return struct.pack("<II", H(tag), H(tag + "#b") & 0xFFFF)


def object_id_of(gid):
    """Inverse of graph_id: the objectid bytes of an EdgeMap value."""
    a = ((gid >> 48) & 0xFFFF) | (((gid >> 32) & 0xFFFF) << 16)
    return struct.pack("<II", a, (gid >> 16) & 0xFFFF)


def graph_id(oid):
    a, b = struct.unpack("<II", oid)
    return (a & 0xFFFF) << 48 | (a >> 16) << 32 | b << 16


def f32list(vals):
    return struct.pack("<I", len(vals)) + struct.pack("<%df" % len(vals), *vals)


def i32(v):
    return struct.pack("<i", v)


# ---------------------------------------------------------------- segments
def segments(curve):
    """Closed loop of control points -> `segments` open splines, each with its two tangent handles (shared points between
    neighbours, so the joints are C1 like vanilla's chains)."""
    P = np.asarray(curve["points"], float)
    m, k = len(P), curve["segments"]
    cuts = [round(i * m / k) for i in range(k)] + [m]
    out = []
    for s in range(k):
        idx = list(range(cuts[s] - 1, cuts[s + 1] + 2))
        out.append(P[[i % m for i in idx]])
    return out


def segment_indices(curve):
    """Per segment, the control-point index (into curve["points"]) of each inner point of its spline (what `segments`
    cuts; the shared end points belong to both neighbours), so per-control-point values give continuous per-point arrays."""
    m, k = len(curve["points"]), curve["segments"]
    cuts = [round(i * m / k) for i in range(k)] + [m]
    return [[i % m for i in range(cuts[s], cuts[s + 1] + 1)] for s in range(k)]


def road_node(tpl, name, spl, origin, tag, overrides=None, arrays=None, clean=False):
    """A CRoadObject from the template node. Per-point arrays (one value per inner control point): `overrides` {hash: fill}
    (rails: constant fills, only where the template has the array); `arrays` {hash: [values]} set as given; `clean` (roads of
    new projects) empties every array not given, instead of keeping the template's values (a copied array of the template's
    length is wrong for any other point count and not what the project asked for)."""
    n = copy.deepcopy(tpl)
    rel = spl - origin
    pts = np.column_stack([rel, np.full(len(rel), 0.5)]).astype(np.float32)
    n.set(SPLINE, f32list(pts.ravel().tolist()))
    M = np.eye(4, dtype=np.float32)
    M[3, :3] = origin
    n.set(WORLD, M.tobytes())
    n.set(NAME, name.encode())
    n.set(NAME_HASH, i32(struct.unpack("<i", struct.pack("<I", H(name)))[0]))
    n.set(OID, oid_bytes(tag))
    inner = len(spl) - 2
    if clean:
        for h in list(PER_POINT) + [BANKING]:
            n.set(h, f32list([]))
        n.set(OPACITY, struct.pack("<I", 0))
    for h in () if clean else PER_POINT:
        v = n.get(h)
        if v is None:
            continue
        old = struct.unpack_from("<%df" % struct.unpack_from("<I", v)[0], v, 4)
        if not old and h not in (overrides or {}):
            continue                                   # empty in the template (vanilla default): keep it empty
        fill = (overrides or {}).get(h, old[len(old) // 2] if old else 1.0)
        n.set(h, f32list([fill] * inner))
    for h, vals in (arrays or {}).items():
        assert len(vals) == inner, "per-point array of %d values for %d inner points" % (len(vals), inner)
        if h == OPACITY:                     # bytes, not floats: u32 count + one byte per inner point
            n.set(h, struct.pack("<I", inner) + bytes(max(0, min(255, int(v))) for v in vals))
            continue
        n.set(h, f32list([float(v) for v in vals]))
    n.name = H("jc3mod node " + tag)
    return n


def insert_sorted(root, nodes):
    have = {c.name for c in root.children}
    for n in nodes:
        assert n.name not in have, "node name clash"
        have.add(n.name)
    root.children = sorted(root.children + nodes, key=lambda c: c.name)


# ---------------------------------------------------------------- road graph append
_DECODED = {}   # (sha1 of ADF bytes, fit) -> the pickled (adf, lib, values) of its first decode
_ADF_CODE = []


def adf_code():
    """The decoder's code as one hex string: what a decode kept on disk is good for."""
    if not _ADF_CODE:
        d = os.path.join(HERE, "..", "adf", "avadf")
        _ADF_CODE.append(sources_key(os.path.join(d, f) for f in ("__init__.py", "container.py", "hashing.py", "types.py", "values.py")))
    return _ADF_CODE[0]


def load_adf(path_or_bytes, fit=True):
    """(adf, type library, decoded instance values) of an ADF file or its bytes. A run decodes the same bytes more than once (the vanilla road graph in
    build_roads and check_network, a written graph in check and its re-encode): the repeats are a pickle load of the first decode (0.06 s for the road
    graph instead of ~1 s of the Python decoder). The decode of a vanilla file (vanilla()) is also kept on disk while the decoder's code is the same: those
    bytes never change and every track build needs them. Every call gets objects of its own, since callers edit them in place.
    fit=False leaves out decode_instance's fit_layout (one more full encode of the file): for a caller that proves the bytes itself (check)."""
    import avadf
    from avadf import decode_instance
    data = path_or_bytes
    if not isinstance(data, (bytes, bytearray, memoryview)):
        with open(data, "rb") as f:
            data = f.read()
    sha = hashlib.sha1(data).digest()
    key = (sha, fit)
    if key in _DECODED:
        return pickle.loads(_DECODED[key])
    disk = "adf_%s.pkl" % sha.hex() if fit and sha in _VANILLA_SHA else None
    kept = cache_load(disk) if disk else None
    if kept is not None and kept["code"] == adf_code():
        _DECODED[key] = kept["decoded"]
        return pickle.loads(kept["decoded"])
    adf = avadf.load(bytes(data))
    lib = adf.type_library()
    r = (adf, lib, [decode_instance(adf, i, lib, fit=fit) for i in adf.instances])
    _DECODED[key] = pickle.dumps(r, protocol=pickle.HIGHEST_PROTOCOL)
    if disk:
        cache_save(disk, {"code": adf_code(), "decoded": _DECODED[key]})
    return r


def decode_graph(path_or_bytes):
    """(RoadGraph, RoadGraphExtraInfo) values of a road / rail graph."""
    _, _, vals = load_adf(path_or_bytes)
    g, ex = vals
    return g, ex


def sample_patch_count():
    """PatchCount of the graphs' EdgeSamples grid for this world: the PDA square in 256 m patches (vanilla's 32,768 m -> 128,
    Europe's 81,920 m -> 320). The exe reads the grid from the file and puts its origin at -PatchCount * PatchSize / 2
    (RoadGraphEnumSamplesRange 0x1410e1940 and its helper 0x1410e1090), so the square that holds every coordinate of the world
    (worldlayout.default_pda_size) holds every sample, and a small world keeps vanilla's 128 and its bytes."""
    return worldlayout.PDA_SIZE // SAMPLE_PATCH


def regrid_samples(S, pc, label):
    """Re-cut the EdgeSamples struct S (decoded, edited in place) to a pc x pc grid of the same 256 m patches round the same centre:
    old patch (px, pz) becomes (px + d, pz + d) with d = (pc - old) / 2. The row-major order of the old patches survives inside
    the bigger grid, so Samples stay as they are; only PatchOffsets and PatchCount change."""
    ps, old = S["PatchSize"], S["PatchCount"]
    if ps != SAMPLE_PATCH or old % 2 or pc % 2 or pc < old:
        raise SystemExit("%s: cannot re-grid the sample grid %d x %d m to %d patches (patch size %d, patch counts must be even "
                         "and not smaller)" % (label, old, ps, pc, SAMPLE_PATCH))
    po = np.asarray(list(S["PatchOffsets"]), np.int64)
    cnt = np.diff(np.append(po, len(S["Samples"]))).reshape(old, old)
    d = (pc - old) // 2
    new = np.zeros((pc, pc), np.int64)
    new[d:d + old, d:d + old] = cnt
    flat = new.ravel()
    S["PatchOffsets"][:] = (np.cumsum(flat) - flat).tolist()
    S["PatchCount"] = pc


def graph_append(path_or_bytes, segs, ids, info_tpl, label):
    """Append one edge per segment (chained: segment k's end node = segment k+1's start node, closed loop) to an ADF road
    graph. info_tpl: RoadInfo fields to copy (lanes, widths, speed...). Returns the adf and the new edge ids."""
    k = len(segs)
    edges = [{"spline": segs[s], "id": ids[s], "info": info_tpl, "a": s, "b": (s + 1) % k} for s in range(k)]
    nodes = {s: {"pos": segs[s][1]} for s in range(k)}
    return graph_network(path_or_bytes, edges, nodes, label)


def _like(proto, **v):
    """A copy of the ADF struct `proto` with the fields `v` set."""
    from avadf.values import Struct
    s = Struct(proto.type, dict(proto), proto.raw)
    s.update(v)
    return s


def _arr_like(proto, vals_):
    from avadf.values import Array
    return Array(proto.type, list(vals_)) if isinstance(proto, Array) else list(vals_)


def _items(arr):
    return list(arr.data) if getattr(arr, "data", None) is not None else list(arr)


def _setall(arr, its):
    if getattr(arr, "data", None) is not None:
        arr.data = bytes(its)
    else:
        arr[:] = its


def edge_shape(spline, label, s):
    """(dense 1 m line, length m) of a graph edge from its piece's control points (handles included); refused when the length does not fit
    the graph's u16 decimetres."""
    d = cat_sample(spline, 1.0)
    L = arclen(d)[-1]
    if int(round(L * 10)) > 0xFFFF:
        raise SystemExit("%s: edge %d is %.0f m long; graph lengths are u16 decimetres (max 6553 m): use more "
                         "segments" % (label, s, L))
    return d, L


def edge_info(proto, spline, dense, length):
    """The geometry fields of an edge's RoadInfo (RoadGraphRoadExtraInfo): spline points (w 0.5), AABB of the dense line, length (m, 0.1)."""
    sp = np.column_stack([spline, np.full(len(spline), 0.5)]).ravel().tolist()
    return dict(SplinePoints=_arr_like(proto["SplinePoints"], [float(v) for v in sp]),
                AABBMin=_arr_like(proto["AABBMin"], [float(v) for v in dense.min(0)]),
                AABBMax=_arr_like(proto["AABBMax"], [float(v) for v in dense.max(0)]),
                Length=float(round(length, 1)))


def edge_samples(spline, pc, ps, label, s):
    """An edge's EdgeSamples (every 5 m along its spline): [(patch index pz * pc + px, OffsetX, OffsetZ, Y decimetres)] in curve order, on the
    pc x pc grid of ps m patches centred on the world origin; refused for a sample outside it."""
    out = []
    for x, y, z in cat_sample(spline, 5.0):
        px, pz = int((x + pc * ps / 2) // ps), int((z + pc * ps / 2) // ps)
        if not (0 <= px < pc and 0 <= pz < pc):    # the exe indexes pz * pc + px, so a sample outside would land in another row
            raise SystemExit("%s: edge %d has a sample at x %.0f z %.0f, outside the sample grid (+-%d m = PatchCount %d x "
                             "%d m, the PDA square %d m, JC3_WORLD): move the road inside it" % (
                                 label, s, x, z, pc * ps // 2, pc, ps, pc * ps))
        ox = int(np.clip(round(x + pc * ps / 2 - px * ps), 0, 255))
        oz = int(np.clip(round(z + pc * ps / 2 - pz * ps), 0, 255))
        out.append((pz * pc + px, ox, oz, int(round(y * 10))))
    return out


def graph_network(path_or_bytes, edges, nodes, label):
    """Append a road network to an ADF road graph. edges: [{"spline" (control points incl. handles), "id" (objectid bytes),
    "info" (RoadInfo fields), "a", "b" (node keys)}] in edge order; nodes: {key: {"pos": [x, y, z], "node": index of an
    existing node of this graph (a vanilla junction) or absent}}. New nodes are numbered in order of first use. NodeEdges
    stays one contiguous sorted slice per node (vanilla's layout): appended for new nodes, rebuilt when an existing node gains
    edges. EdgeRegions = one id per connected component (the pathfinder refuses start / goal edges of different regions,
    FUN_1410e2c30): a component touching existing edges takes their (smallest) id, and existing components it bridges are
    relabelled to it; new components get max + 1, + 2 ... in edge order. Returns the adf and the new edge ids."""
    from avadf import encode_instances
    adf, lib, vals = load_adf(path_or_bytes)
    g = vals[0]
    ex = vals[1] if len(vals) > 1 else None             # the water graph has no RoadGraphRoadExtraInfo (R9_roads D2)
    N, E, NE, EM, ER = g["Nodes"], g["Edges"], g["NodeEdges"], g["EdgeMap"], g["EdgeRegions"]
    S = g["EdgeSamples"]
    RI, LK = (ex["RoadInfos"], ex["GameObjectToEdgeTable"]) if ex is not None else (None, None)
    ps, pc = S["PatchSize"], S["PatchCount"]
    want = sample_patch_count()
    if (ps, pc) != (SAMPLE_PATCH, want):
        regrid_samples(S, want, label)                 # a bigger world: the file's grid is re-cut round the same centre
        pc = want
    k = len(edges)
    n0, e0 = len(N), len(E)
    index, new_nodes = {}, []
    for ed in edges:
        for key in (ed["a"], ed["b"]):
            if key in index:
                continue
            nd = nodes[key]
            if nd.get("node") is not None:
                index[key] = nd["node"]
            else:
                p = nd["pos"]
                index[key] = n0 + len(new_nodes)
                new_nodes.append(_like(N[0], Position=_arr_like(N[0]["Position"], [float(p[0]), float(p[1]), float(p[2])]),
                                      EdgesOffset=0, EdgesCount=0))
    shapes = [edge_shape(ed["spline"], label, s) for s, ed in enumerate(edges)]
    dense, lens = [d for d, _ in shapes], [L for _, L in shapes]
    new_edges = [_like(E[0], NodeA=index[ed["a"]], NodeB=index[ed["b"]], Length=int(round(lens[s] * 10)), Flags=0)
                 for s, ed in enumerate(edges)]
    inc = {}
    for s, ed in enumerate(new_edges):
        inc.setdefault(ed["NodeA"], []).append(e0 + s)
        inc.setdefault(ed["NodeB"], []).append(e0 + s)
    old_ne = _items(NE)
    grown = sorted(n for n in inc if n < n0)
    N.extend(new_nodes)
    if grown:                                     # a vanilla (or earlier) node gains edges: rebuild the CSR in node order
        flat = []
        for i, nd in enumerate(N):
            sl = old_ne[nd["EdgesOffset"]:nd["EdgesOffset"] + nd["EdgesCount"]] if i < n0 else []
            sl = sorted(sl + inc.get(i, []))
            nd["EdgesOffset"], nd["EdgesCount"] = len(flat), len(sl)
            flat += sl
        _setall(NE, flat)
    else:
        off, tail = len(old_ne), []
        for i in range(n0, len(N)):
            sl = sorted(inc.get(i, []))
            N[i]["EdgesOffset"], N[i]["EdgesCount"] = off, len(sl)
            tail += sl
            off += len(sl)
        _setall(NE, old_ne + tail)
    if len(_items(NE)) > 0xFFFF or len(N) > 0xFFFF or e0 + k > 0xFFFF:
        raise SystemExit("road graph exceeds u16 indices")
    # regions: components of the new edges (+ the existing nodes they touch)
    par = {}

    def find(x):
        par.setdefault(x, x)
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for ed in new_edges:
        a, b = find(ed["NodeA"]), find(ed["NodeB"])
        if a != b:
            par[max(a, b)] = min(a, b)
    er = _items(ER)
    touched = {}
    nxt = (max(er) + 1) if er else 0
    comp_region, regions, relabel = {}, [], {}
    old_inc = {}
    for e in range(e0):
        for n in (E[e]["NodeA"], E[e]["NodeB"]):
            if n in inc:
                old_inc.setdefault(n, set()).add(e)
    for n, es in old_inc.items():
        touched.setdefault(find(n), set()).update(er[e] for e in es)
    for s, ed in enumerate(new_edges):
        c = find(ed["NodeA"])
        if c not in comp_region:
            if c in touched:
                rs = sorted(touched[c])
                comp_region[c] = rs[0]
                for r in rs[1:]:
                    relabel[r] = rs[0]
            else:
                comp_region[c] = nxt
                nxt += 1
        regions.append(comp_region[c])
    if relabel:
        er = [relabel.get(r, r) for r in er]
        print(f"{label}: the network joins existing components: regions {sorted(relabel)} relabelled -> "
              f"{sorted(set(relabel.values()))}")
    E.extend(new_edges)
    _setall(EM, _items(EM) + [graph_id(ed["id"]) for ed in edges])
    _setall(ER, er + regions)
    if ex is not None:
        proto = RI[0]
        for s, ed in enumerate(edges):
            fields = dict(edge_info(proto, ed["spline"], dense[s], lens[s]), GameObjectID=graph_id(ed["id"]))
            fields.update({kk: vv for kk, vv in ed["info"].items() if kk in proto})
            RI.append(_like(proto, **fields))
        pairs = sorted(list(zip(LK["GameObjectIDs"], LK["EdgeIds"])) + [(graph_id(ed["id"]), e0 + s) for s, ed in enumerate(edges)])
        LK["GameObjectIDs"][:] = [p[0] for p in pairs]
        LK["EdgeIds"][:] = [p[1] for p in pairs]
    smp, po = S["Samples"], S["PatchOffsets"]
    bounds = list(po) + [len(smp)]
    per_patch = [list(smp[bounds[p]:bounds[p + 1]]) for p in range(pc * pc)]
    added = 0
    for s, ed in enumerate(edges):
        for p, ox, oz, y in edge_samples(ed["spline"], pc, ps, label, s):
            per_patch[p].append(_like(smp[0], OffsetX=ox, OffsetZ=oz, Y=y, EdgeId=e0 + s))
            added += 1
    flat, offs = [], []
    for lst in per_patch:
        offs.append(len(flat))
        flat += lst
    smp[:] = flat
    po[:] = offs
    encode_instances(adf, vals, lib)
    rg = sorted(set(regions))
    print(f"{label}: +{k} edges ({e0}..{e0 + k - 1}), +{len(new_nodes)} nodes"
          + (f" (+ {len(grown)} existing nodes joined)" if grown else "") + f", +{added} samples, region "
          + (str(rg[0]) if len(rg) == 1 else str(rg)) + f", lengths {[round(v) for v in lens]}")
    return adf, list(range(e0, e0 + k))


def graph_update(vals, edges, nodes, first, label, count=None):
    """RL-7 graph fast path: the geometry of edges a road network already has in a decoded road graph (load_adf()[2], edited in place), as
    graph_network writing the whole network again holds it, when only the edges' splines changed (the same edges, nodes and ids): the edges'
    Length, their RoadInfos' spline points / AABB / length, the positions of the network's own nodes at their ends, and their EdgeSamples
    re-cut into the patches (in a patch the network's samples follow the older ones, in edge order, each edge's in curve order: graph_network's
    order). NodeEdges, EdgeMap, EdgeRegions and the sorted GameObjectToEdgeTable stay as they are.

    The same rule gives a profile's merged graph (tools/modmerge/ad_graph.rebuild) for the updated project file: there the network's edges
    are one run among the added edges, and a patch holds vanilla's unchanged edges' samples first, then every other edge's in edge order,
    which is what the samples below `first` kept in their order and the ones from `first` on sorted by edge give (review #2,
    test_rl47.MergedGraph). The merger joins nodes by position, so a node this would move must belong to the network's edges only, and
    its new position must be no other node's.

    edges / nodes: as graph_network takes them ("info" unused); first, count: the network's run (first.. first + count; count None: to the
    end, the project's own file). Returns {"edges": edge indices, "nodes_moved": node indices whose position changed, "samples": samples now
    on the edges}. Raises ValueError when an edge is not one of the network's, a node key is not one graph node (the topology changed:
    write it whole) or a node to move is shared with another road / lands on another node (the merge would decide it)."""
    g = vals[0]
    ex = vals[1] if len(vals) > 1 else None
    N, E, EM = g["Nodes"], g["Edges"], g["EdgeMap"]
    S = g["EdgeSamples"]
    RI = ex["RoadInfos"] if ex is not None else None
    ps, pc = S["PatchSize"], S["PatchCount"]
    if (ps, pc) != (SAMPLE_PATCH, sample_patch_count()):
        raise ValueError("%s: the sample grid (%d patches of %d m) is not this world's (%d)" % (label, pc, ps, sample_patch_count()))
    em = _items(EM)
    stop = len(em) if count is None else first + count
    where = {em[e]: e for e in range(first, stop)}
    idx, node_of, moved = [], {}, []
    for s, ed in enumerate(edges):
        e = where.get(graph_id(ed["id"]))
        if e is None:
            raise ValueError("%s: edge %d (%s) is not an edge of the network in the graph" % (label, s, bytes(ed["id"]).hex()))
        idx.append(e)
        for key, end in ((ed["a"], "NodeA"), (ed["b"], "NodeB")):
            n = E[e][end]
            if node_of.setdefault(key, n) != n:
                raise ValueError("%s: node %r is two graph nodes (%d, %d): the topology changed" % (label, key, node_of[key], n))
    to = {}                                                 # node -> its new position (float32, as the file holds it), nodes that move
    for key, n in node_of.items():
        if nodes[key].get("node") is None:
            p = np.asarray([float(v) for v in nodes[key]["pos"]], np.float32)
            if p.tobytes() != np.asarray([float(v) for v in N[n]["Position"]], np.float32).tobytes():
                to[n] = p
    if to:                                                  # (a merged graph joins nodes by position: ad_graph.rebuild)
        ne = _items(g["NodeEdges"])
        for n in to:
            o, c = N[n]["EdgesOffset"], N[n]["EdgesCount"]
            if any(not first <= x < stop for x in ne[o:o + c]):
                raise ValueError("%s: node %d is shared with a road outside the network (another mod's road meets it there)" % (label, n))
        P = np.asarray([[float(v) for v in nd["Position"]] for nd in N], np.float32)
        for n, p in to.items():
            other = [int(i) for i in np.flatnonzero((P == p).all(1)) if i != n]
            if other:
                raise ValueError("%s: node %d would land on node %d (the merge would join them)" % (label, n, other[0]))
    for key, n in node_of.items():
        nd = nodes[key]
        if nd.get("node") is not None:                      # an existing (vanilla) node: graph_network keeps it as it is
            if nd["node"] != n:
                raise ValueError("%s: node %r is graph node %d, the network says %d" % (label, key, n, nd["node"]))
            continue
        p = [float(v) for v in nd["pos"]]
        old = np.asarray([float(v) for v in N[n]["Position"]], np.float32)
        N[n]["Position"] = _arr_like(N[n]["Position"], p)
        if old.tobytes() != np.asarray(p, np.float32).tobytes():
            moved.append(n)
    # samples: the patches the edges had samples in (their old AABB + one patch round it) and the patches of the new samples
    edited = set(idx)
    smp, po = S["Samples"], S["PatchOffsets"]
    bounds = list(po) + [len(smp)]
    old_p = set()
    for e in idx:
        if RI is None:                                      # (no AABB: every patch)
            old_p = set(range(pc * pc))
            break
        lo, hi = RI[e]["AABBMin"], RI[e]["AABBMax"]
        x0, x1 = int((lo[0] + pc * ps / 2) // ps) - 1, int((hi[0] + pc * ps / 2) // ps) + 1
        z0, z1 = int((lo[2] + pc * ps / 2) // ps) - 1, int((hi[2] + pc * ps / 2) // ps) + 1
        old_p |= {pz * pc + px for pz in range(max(z0, 0), min(z1, pc - 1) + 1) for px in range(max(x0, 0), min(x1, pc - 1) + 1)}
    add, count = {}, 0
    for s, (ed, e) in enumerate(zip(edges, idx)):
        d, L = edge_shape(ed["spline"], label, s)
        E[e]["Length"] = int(round(L * 10))
        if RI is not None:
            RI[e].update(edge_info(RI[e], ed["spline"], d, L))
        for p, ox, oz, y in edge_samples(ed["spline"], pc, ps, label, s):
            add.setdefault(p, []).append(_like(smp[0], OffsetX=ox, OffsetZ=oz, Y=y, EdgeId=e))
            count += 1
    lists = {}
    for p in old_p | set(add):
        cur = smp[bounds[p]:bounds[p + 1]]
        if p not in add and not any(q["EdgeId"] in edited for q in cur):
            continue
        keep = [q for q in cur if q["EdgeId"] not in edited]
        ours = [q for q in keep if q["EdgeId"] >= first] + add.get(p, [])
        ours.sort(key=lambda q: q["EdgeId"])                # stable: an edge's samples keep their curve order
        lists[p] = [q for q in keep if q["EdgeId"] < first] + ours
    if lists:
        flat, at = [], 0
        for p in sorted(lists):
            flat += smp[at:bounds[p]]
            flat += lists[p]
            at = bounds[p + 1]
        flat += smp[at:]
        cnt = np.diff(np.asarray(bounds, np.int64))
        for p, lst in lists.items():
            cnt[p] = len(lst)
        smp[:] = flat
        po[:] = (np.cumsum(cnt) - cnt).tolist()
    return {"edges": idx, "nodes_moved": sorted(set(moved)), "samples": count}


def network_first(vals, gids):
    """The index of a network's first edge in a decoded road graph: its edges (graph ids `gids` in edge order, the tracks report's
    network.json "roads" -> "edges") stand as one run: the graph's last ones in the project's own file (graph_network appends them in one go),
    somewhere after vanilla's kept edges in a profile's merged file (tools/modmerge/ad_graph.rebuild: vanilla's edges, then each mod's added
    ones in mod order). None when there is no such run (not a graph with this network)."""
    em = _items(vals[0]["EdgeMap"])
    gids = list(gids)
    n = len(gids)
    first = len(em) - n
    if not n or (first >= 0 and em[first:] == gids):
        return first if first >= 0 else None
    for i, v in enumerate(em[:first + 1]):
        if v == gids[0] and em[i:i + n] == gids:
            return i
    return None


def network_edges(per_road, classes, infos=None):
    """The road graph edges and nodes of a network as graph_network takes them: per piece of every made road (road_pieces()["roads"], None
    = not made) {"spline", "id", "info" (infos[road index], default {}), "a", "b"} in road / piece order, and per network node (resolve()'s
    classes) {"pos", "node": the vanilla node it joins or None}."""
    edges = []
    for ri, road in enumerate(per_road):
        if road is None:
            continue
        _cfg, pieces, ids, _traverse, _rcls, _size, net = road
        for (spl, _, ca, cb), oid in zip(pieces, ids):
            edges.append({"spline": spl, "id": oid, "info": infos[ri] if infos is not None else {}, "a": net["keys"][ca], "b": net["keys"][cb]})
    nodes = {}
    for key, cl in classes.items():
        x = cl["ext"]
        nodes[key] = {"pos": cl["pos"], "node": x["node"] if x is not None and x["src"] == "vanilla" else None}
    return edges, nodes


def routes_append(data, train_oid, edges, label, reverse=False):
    """One looping route over `edges` (in order) for the CTrainRoute `train_oid`. reverse: vanilla's reversed route
    (Region3TrainRouteReversed's): IsReversed 1 on the route and every RoadInfo, the same first edge, then the others
    backwards."""
    import avadf
    from avadf import decode_instance, encode_instances
    from avadf.values import Struct, Array
    tmp = os.path.join(WS, "build", "r6_research", "_tmp_routes_%d.adf" % os.getpid())
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    open(tmp, "wb").write(data)
    adf = avadf.load(tmp)
    lib = adf.type_library()
    vals = [decode_instance(adf, i, lib) for i in adf.instances]
    rc = vals[0]
    R = rc["Routes"]
    proto = R[0]
    ri_proto = proto["RoadInfos"][0]
    order = [edges[0]] + edges[:0:-1] if reverse else list(edges)
    infos = [Struct(ri_proto.type, dict(ri_proto), ri_proto.raw) for _ in order]
    for s, e in zip(infos, order):
        s.update(EdgeId=e, IsReversed=int(reverse))
    new = Struct(proto.type, dict(proto), proto.raw)
    new.update(GameObjectID=graph_id(train_oid), IsLooping=1, IsReversed=int(reverse),
               RoadInfos=Array(proto["RoadInfos"].type, infos) if isinstance(proto["RoadInfos"], Array) else infos)
    R.append(new)
    encode_instances(adf, vals, lib)
    os.remove(tmp)
    print(f"{label}: route {len(R) - 1} for train route id {graph_id(train_oid):016X}, {len(edges)} edges, looping"
          + (", reversed" if reverse else ""))
    return adf


# ---------------------------------------------------------------- builds
def route_tag(rail, k):
    """Name / id tag of a rail's route k: "<rail> route" for the first (the schema-1 ids), "<rail> route<k+1>" after; the
    CTrainRoute is named the same with "_" ("<rail>_route", "<rail>_route2"). Extra item names go through this one
    function; `rail` arrives namespaced (naming.py `qualify`, unchanged for legacy projects) from the tracks step."""
    return rail + " route" if k == 0 else "%s route%d" % (rail, k + 1)


def train_route(root, tag, rt, origin):
    """A CTrainRoute from vanilla Region3TrainRoute (forward) or Region3TrainRouteReversed (reverse: is_reversed "1",
    spawn_tags "train,military"), without its mission vehicle rules / spawn point (SEffects kept: rolling sound)."""
    src = b"Region3TrainRouteReversed" if rt.get("reverse") else b"Region3TrainRoute"
    tr = copy.deepcopy(next(c for c in root.children if c.get(NAME) == src))
    tr.children = [c for c in tr.children if c.get(CLASS) == b"SEffects"]
    for i, c in enumerate(tr.children):
        for n_, _ in rtpc.walk(c):
            if n_.get(OID) is not None:
                n_.set(OID, oid_bytes(f"{tag} child {i} {n_.name:08X}"))
    name = tag.replace(" ", "_")
    tr.set(NAME, name.encode())
    tr.set(NAME_HASH, i32(struct.unpack("<i", struct.pack("<I", H(name)))[0]))
    tr.set(OID, oid_bytes(tag))
    tr.set(NUM_TRAINS, i32(int(rt.get("trains", 3))))
    if rt.get("spawn_tags"):                           # vehicle set: absent = the vanilla route's (forward ...notwide / reverse)
        tr.set(TRAIN_SPAWN_TAGS, str(rt["spawn_tags"]).encode())
    if rt.get("no_events"):
        # receive events 059EE7F1 (despawn + stop ambient), CBCA8058 (resume), 89B4D12A (reset spawn rules): emptied, so no
        # vanilla script can switch this route's ambient trains off
        for h in (0x059EE7F1, 0xCBCA8058, 0x89B4D12A):
            tr.set(h, struct.pack("<I", 0))
    M = np.eye(4, dtype=np.float32)
    M[3, :3] = origin
    tr.set(WORLD, M.tobytes())
    tr.name = H("jc3mod node " + tag)
    return tr


def rail_routes(cfg):
    """The rail's routes: cfg["routes"], or the schema-1 single forward route (trains, no_events). A route without its own
    spawn_tags takes the rail's."""
    routes = cfg.get("routes") or [{"trains": cfg.get("trains", 3), "no_events": bool(cfg.get("no_events"))}]
    if cfg.get("spawn_tags"):
        routes = [dict(rt, spawn_tags=rt.get("spawn_tags") or cfg["spawn_tags"]) for rt in routes]
    for rt in routes:
        if int(rt.get("trains", 3)) < 0:
            raise SystemExit("rail %s: a route needs trains >= 0 (got %r)" % (cfg.get("name"), rt.get("trains")))
    # a CTrainRoute with number_of_trains 0 crashes the game: CTrainRoute::UpdatePreSim (0x140736900) does
    # (index + 3) % number_of_trains every update (integer divide by zero, seen 2026-10-21 ~6 s into world load). 0 trains =
    # no route at all: the rail stays a track without traffic.
    return [rt for rt in routes if int(rt.get("trains", 3)) > 0]


def build_rails(cfgs, out):
    raw = vanilla(RAILS_BLO)
    root = rtpc.parse(raw)
    assert rtpc.build(root) == raw
    tpl = next(c for c in root.children if c.get(NAME) == b"roo.road17")
    per_rail, added = [], []
    for cfg in cfgs:
        curve = json.load(open(os.path.join(WS, cfg["curve"])))
        segs = segments(curve)
        name = cfg.get("name", "jc3mod_rail")
        origin = np.round(np.asarray(curve["points"], float).mean(0))
        nodes, ids = [], []
        for s, spl in enumerate(segs):
            n = road_node(tpl, f"{name}.track{s}", spl, origin, f"{cfg.get('tag') or name + ' track'} {s}",
                          {0xA9AD3A57: 0.7, 0xE42C7A43: 1.3, 0x37DDC364: 0.2, 0x9F4D23D8: 0.3, 0x0B16C30B: 0.9})
            nodes.append(n)
            ids.append(n.get(OID))
        trs = [(train_route(root, route_tag(name, k), rt, origin), rt) for k, rt in enumerate(rail_routes(cfg))]
        added += nodes + [t for t, _ in trs]
        per_rail.append((segs, ids, trs))
        print(f"{RAILS_BLO}: +{len(nodes)} CRoadObjects (road_type 6) for '{name}', " + ", ".join(
            f"+1 CTrainRoute '{t.get(NAME).decode()}' ({rt.get('trains', 3)} trains{', reversed' if rt.get('reverse') else ''})"
            for t, rt in trs))
    insert_sorted(root, added)
    blo = rtpc.build(root)
    assert rtpc.build(rtpc.parse(blo)) == blo
    w = lambda p, d: (os.makedirs(os.path.dirname(os.path.join(out, p)), exist_ok=True), open(os.path.join(out, p), "wb").write(d))
    w(RAILS_BLO, blo)
    print(f"{RAILS_BLO}: {len(cfgs)} rail(s), {len(raw)} -> {len(blo)} bytes")
    graph, routes = vanilla(RAIL_GRAPH), vanilla(ROUTES)
    for segs, ids, trs in per_rail:                    # each rail appends to the previous rail's output
        adf, edges = graph_append(graph, segs, ids, {}, RAIL_GRAPH)
        adf.save(os.path.join(out, RAIL_GRAPH))
        graph = open(os.path.join(out, RAIL_GRAPH), "rb").read()
        for tr, rt in trs:
            adf = routes_append(routes, tr.get(OID), edges, ROUTES, bool(rt.get("reverse")))
            adf.save(os.path.join(out, ROUTES))
            routes = open(os.path.join(out, ROUTES), "rb").read()


LEGACY_POINTS = 8               # inner control points the template road's `_banking` / `_opacity` arrays cover


def road_flags(cfg):
    """The four CRoad traffic flags: the `traffic` shortcut (all / authority / heat / none), then each flag given on its own."""
    flags = dict(zip(("authority_only", "no_traffic", "no_spawn"), TRAFFIC[cfg.get("traffic", "all")]))
    flags["no_large_vehicles"] = 0
    for k in flags:
        if cfg.get(k) is not None:
            flags[k] = int(bool(cfg[k]))
    return flags


def unit(tag):
    """Deterministic value in [0, 1] from a tag (random wear per control point without a random generator)."""
    return (H(tag) & 0xFFFF) / 65535.0


def road_arrays(cfg, rcls, name, idx, legacy=None):
    """Per-point arrays {hash: values} of one segment (idx = its control-point indices): width scale and banking (a scalar or
    one value per control point), wear layers 2-4 from the preset's range (a range = varying per control point, seeded by
    `wear_seed`; equal ends = constant). Only what the project sets; the rest stays empty (or the template's, road_node)."""
    out = {}

    def pts(lst, scalar):
        return [float(cfg[lst][i % len(cfg[lst])]) for i in idx] if cfg.get(lst) else [float(scalar)] * len(idx)
    ws = pts("width_scales", cfg.get("width_scale", 1.0))
    if cfg.get("width_scales") or any(v != 1.0 for v in ws):
        out[WIDTH_SCALE] = ws
    if cfg.get("opacities"):             # B1 round 4: per control point 0..255 (vanilla: one byte per inner point, 255 drawn)
        out[OPACITY] = [int(cfg["opacities"][i % len(cfg["opacities"])]) for i in idx]
    bk = pts("bankings", cfg.get("banking", 0.0))
    if cfg.get("bankings") or any(v != 0.0 for v in bk):
        out[BANKING] = bk
    if not (cfg.get("legacy_arrays") if legacy is None else legacy):
        seed = int(cfg.get("wear_seed", 0))
        for h, key in ((LAYER2, "layer2"), (LAYER3, "layer3"), (LAYER4, "layer4")):
            lo, hi = rcls[key]
            out[h] = [lo + (hi - lo) * (unit("%s/%s/%d/%d" % (name, key, seed, i)) if hi > lo else 0.0) for i in idx]
    return out


def world_cell(x, z, what):
    """LOD 12 cell (cx, cz) of a world point; refused outside the world (no terrain there, and the name would not be one)."""
    cx, cz = worldlayout.cell_of(x, z)
    if not (0 <= cx < worldlayout.cells() and 0 <= cz < worldlayout.cells()):
        raise SystemExit("%s at x %.0f z %.0f lies outside the world (%d x %d cells of %d m from %d, %d)" % (
            what, x, z, worldlayout.cells(), worldlayout.cells(), worldlayout.CELL12, worldlayout.OX, worldlayout.OZ))
    return cx, cz


def piece_cell(dense, what):
    """Cell of a road piece: the point at half its arc length (its 'edge midpoint'); a road crossing a cell border is in two."""
    cum = arclen(dense)
    m = dense[int(np.searchsorted(cum, cum[-1] / 2))]
    return world_cell(float(m[0]), float(m[2]), what)


def cell_location(base, cell):
    """Name of the road location of a LOD 12 cell: the base name (it must keep '_roads': the engine's name rule loads such a
    location earlier at speed) + _c<cx>_<cz>."""
    return "%s_c%02d_%02d" % (base, cell[0], cell[1])


# The ten per-point arrays of a CRoadObject (CRoad +0xa0 .. +0x1c0, docs/research/RL_roads_live.md §1.2): property hash, and whether it is
# a byte list (opacity, texture index) rather than a float list. Order = the RLP1 contract's (§3.5a).
from junction_place import FADE_MIN, FADE_MAX  # noqa: E402  (the fade cut: CRoad +0x50 / +0x54)
ROAD_ARRAYS = (("banking", BANKING, False), ("layer2", LAYER2, False), ("layer3", LAYER3, False), ("layer4", LAYER4, False),
               ("normal_intensity", NORMAL_INTENSITY, False), ("opacity", OPACITY, True), ("prototype0", H("_prototype0"), False),
               ("prototype1", H("_prototype1"), False), ("texture_index", H("_texture_index"), True), ("width_scale", WIDTH_SCALE, False))


def road_values(n):
    """What a CRoadObject node holds for the live road path (RL): {"oid": 12 hex digits as objects.json (objects_map.oid_hex), "name",
    "world": 16 floats (the mat4 as stored), "spline": float32 (N, 4) x, y, z, w (object-local, both handles), "arrays": {name: values}
    (the ten per-point arrays, ROAD_ARRAYS order; floats, or ints 0..255 for the byte lists; [] = empty), "fade": [_fade_out_min,
    _fade_out_max] (0 / 1 when absent), "crc": the piece CRC of the RLP1 contract (zlib CRC-32 of the 64 world bytes followed by the
    spline's 4 N floats)}. Decoded from the node's bytes: a built .blo's object and a fresh road_pieces() piece decode the same way."""
    import zlib
    ed = os.path.normpath(os.path.join(HERE, "..", "editor"))
    if ed not in sys.path:
        sys.path.append(ed)                                # (after tools/re: no module name is in both folders)
    import objects_map
    world = n.get(WORLD)
    sp = n.get(SPLINE)
    cnt = struct.unpack_from("<I", sp)[0]
    arrays = {}
    for key, h, byte in ROAD_ARRAYS:
        v = n.get(h)
        k = struct.unpack_from("<I", v)[0] if v else 0
        arrays[key] = list(v[4:4 + k]) if byte else (list(struct.unpack_from("<%df" % k, v, 4)) if k else [])
    fmin, fmax = n.get(FADE_MIN), n.get(FADE_MAX)
    return {"oid": objects_map.oid_hex(n), "name": n.get(NAME).decode("latin-1"),
            "world": list(struct.unpack("<16f", world)), "spline": np.frombuffer(sp, "<f4", count=cnt, offset=4).reshape(-1, 4),
            "arrays": arrays, "fade": [struct.unpack("<f", fmin)[0] if fmin else 0.0, struct.unpack("<f", fmax)[0] if fmax else 1.0],
            "crc": "%08x" % (zlib.crc32(world + sp[4:4 + 4 * cnt]) & 0xFFFFFFFF)}


_TPL = []


def road_template():
    """(the parsed template .blo, its roo.road1 node), read once per process (the live worker asks per edit)."""
    if not _TPL:
        src = rtpc.parse(open(ROAD_TEMPLATE_BLO, "rb").read())
        _TPL.append((src, next(c for c in src.children if c.get(NAME) == b"roo.road1")))
    return _TPL[0]


def road_pieces(cfgs, loc_cfg, curves=None, only=None):
    """The CRoadObjects of a road network, one per piece (r6_track.net_segments), as build_roads writes them into the roads location(s);
    pure (nothing written). cfgs: the spec's "roads" (build_roads docstring), loc_cfg its "road_location" (location; split "cell": one
    location per LOD 12 cell of the piece's midpoint); curves: the roads' curve dicts (default: read from cfg["curve"], road_curve);
    only: road indices to make pieces for (the live worker: the roads an edit touches), the junction plan then limited to the nodes they
    meet (junction_place.plan works per node, so their fades are the whole plan's); None = every road.

    Returns {"pieces": [{"road", "piece", "node" (rtpc node), "cell", "loc" (the location title), "dense" (2 m samples), **road_values}],
    "curves", "nets", "classes", "junc" (the junction plan), "jstore", "roads": per road (cfg, pieces, ids, traverse, road class, size, net)
    or None for a road not made}."""
    src, tpl = road_template()
    split = loc_cfg.get("split") == "cell"
    curves = [road_curve(cfg) for cfg in cfgs] if curves is None else curves
    nets, classes = resolve(curves)
    want = set(range(len(cfgs))) if only is None else set(only)
    # R5a: junction objects at T / X nodes of two-lane asphalt roads (junction_place.py; none = no change at all)
    junc, jstore = {"objects": [], "fades": {}, "report": []}, None
    if any(cl["ends"] in (3, 4) for cl in classes.values()):
        import junction_place
        jstore = store()
        cls = classes if only is None else {k: cl for k, cl in classes.items() if any(i in want for i, _ in cl["members"])}
        arms = {i for cl in cls.values() for i, _ in cl["members"]}            # the plan reads the pieces of the roads at its nodes only
        junc = junction_place.plan(curves, nets, cls, [net_segments(cv, nt) if i in arms else None for i, (cv, nt) in enumerate(zip(curves, nets))],
                                   [road_class(cfg.get("preset"))[0] for cfg in cfgs], jstore)
    out, per_road = [], []
    for ri, (cfg, curve, net) in enumerate(zip(cfgs, curves, nets)):
        if ri not in want:
            per_road.append(None)
            continue
        pieces = net_segments(curve, net)
        segs = [p[0] for p in pieces]
        idxs = [p[1] for p in pieces]
        name = cfg.get("name", "jc3mod_road")
        origin = np.round(np.asarray(curve["points"], float).mean(0))
        traverse = DIRECTION[cfg.get("direction", "both")]
        rcls, size = road_class(cfg.get("preset"))
        flags = road_flags(cfg)
        ids = []
        for s, spl in enumerate(segs):
            # the template's `_banking` / `_opacity` (legacy projects keep them for hm_island's bytes) cover LEGACY_POINTS
            # inner points; on a longer segment the game reads past them (folded road sheets in-game on a 22-point beach road,
            # 2026-10-21), so it gets clean arrays: vanilla's default (empty = flat, fully drawn; `_opacity` is one byte per
            # point, 255 drawn / 0 faded, Boom Island 04x60); a shorter one too (RL Finding 1: 8 values on a piece a junction cut
            # to 5 inner points break "points - 2 or empty", and the live path's RLP1 refuses them)
            legacy = bool(cfg.get("legacy_arrays")) and len(idxs[s]) == LEGACY_POINTS
            n = road_node(tpl, f"{name}.road{s}", spl, origin, f"{cfg.get('tag') or name + ' road'} {s}",
                          clean=not legacy,
                          arrays=road_arrays(cfg, rcls, name, idxs[s], legacy))
            n.set(SIZE, i32(rcls["size"]))
            n.set(VISUAL, i32(rcls["visual_type"]))
            for h, k in ((AUTHORITY_ONLY, "authority_only"), (NO_TRAFFIC, "no_traffic"), (NO_SPAWN, "no_spawn"),
                         (NO_LARGE_VEHICLES, "no_large_vehicles")):
                n.set(h, i32(flags[k]))
            n.set(TRAVERSE_TYPE, i32(traverse))
            n.set(TRAFFIC_SCALAR, struct.pack("<f", float(cfg.get("traffic_scalar", 1.0))))
            n.set(SPEED_LIMIT, i32(int(cfg.get("speed_limit", 0))))
            n.set(SORT_BIAS, i32(int(cfg.get("sort_bias", -30000))))
            n.set(DECORATION_SET, i32(int(cfg.get("decoration_set", 0))))
            n.set(DECORATION_SEED, i32(int(cfg.get("decoration_seed", 0))))
            if (ri, s) in junc["fades"]:
                junction_place.set_fades(n, junc["fades"][(ri, s)])
            ids.append(n.get(OID))
            d = cat_sample(spl, 2.0)
            cell = piece_cell(d, "%s.road%d" % (name, s)) if split else None
            out.append(dict(road_values(n), road=ri, piece=s, node=n, cell=cell, dense=d,
                            loc=loc_cfg["location"] if cell is None else cell_location(loc_cfg["location"], cell)))
        per_road.append((cfg, pieces, ids, traverse, rcls, size, net))
    return {"pieces": out, "curves": curves, "nets": nets, "classes": classes, "junc": junc, "jstore": jstore, "roads": per_road,
            "template": src}


def roads_blo(nodes):
    """The bytes of a roads location's .blo holding `nodes` (road pieces, junction objects): the template's root, children in name order."""
    src = road_template()[0]
    root = rtpc.Node(src.name, list(src.props), [])
    insert_sorted(root, nodes)
    return rtpc.build(root)


ROW_MARGIN = 10.0   # m: a roads location's index row reaches this far past its pieces' dense lines


def index_row(name, lo, hi):
    """The location index row of the roads location `name` whose objects lie in the box lo..hi."""
    from objects_place import world_entry
    return world_entry(ROAD_TEMPLATE_LOC, name, lo, hi, 0)


def build_roads(cfgs, loc_cfg, out):
    """Every road's CRoadObjects in one location (loc_cfg: location, index, index_from; split: "cell" = one location per LOD 12
    cell, cell_location()) + one closed chain each in the
    road graph. cfg: preset (road_classes.json: size, look, wear ranges, lane data), traffic / authority_only / no_traffic /
    no_spawn / no_large_vehicles, traffic_scalar, speed_limit, sort_bias, direction, width_scale(s), banking / bankings,
    wear_seed, decoration_set / decoration_seed; legacy_arrays: keep the template's arrays (hm_island's installed build).
    The objects are road_pieces()'."""
    plan = road_pieces(cfgs, loc_cfg)
    src, curves, classes, junc, jstore = plan["template"], plan["curves"], plan["classes"], plan["junc"], plan["jstore"]
    tpl = road_template()[1]
    if jstore is not None:
        import junction_place
    per_road = plan["roads"]
    split = loc_cfg.get("split") == "cell"
    nodes_all = [p["node"] for p in plan["pieces"]]
    cell_of_node = [p["cell"] for p in plan["pieces"]]
    piece_dense = [p["dense"] for p in plan["pieces"]]
    junc_nodes, junc_cell = [], []
    for obj in junc["objects"]:
        name, tag = junction_place.ident(obj, cfgs)             # (the worker addresses the installed junction by the same names)
        junc_nodes.append(junction_place.node(jstore, obj, name, tag, oid_bytes(tag)))
        junc_cell.append(world_cell(obj["pos"][0], obj["pos"][2], name) if split else None)
        print("  junction %s at %s: %s, largest bone bend %.1f deg" % (", ".join(obj["roads"]), np.round(obj["pos"], 1).tolist(),
                                                                       obj["model"], obj["bend"]))
    # locations: one for all roads (the old rule: small worlds keep their names and bytes), or one per LOD 12 cell, each road piece
    # in the cell of its midpoint, a junction object in the cell of its node: a location loads as a whole by the distance to its
    # AABB centre (half diagonal + 500 m), so a continent-wide AABB would keep every road loaded for ever (europe-roads.md §3 #3)
    loc = loc_cfg["location"]
    groups = {}
    for n, cell, d in zip(nodes_all, cell_of_node, piece_dense):
        g = groups.setdefault(cell, {"nodes": [], "dense": [], "models": [], "points": []})
        g["nodes"].append(n)
        g["dense"].append(d)
    for n, cell, obj in zip(junc_nodes, junc_cell, junc["objects"]):
        g = groups.setdefault(cell, {"nodes": [], "dense": [], "models": [], "points": []})
        g["nodes"].append(n)
        g["models"].append(obj["model"])
        g["points"].append(obj["pos"])
    from asset_test import sarc_write
    idx_path = os.path.join(out, loc_cfg["index"])
    index = propfile.Reader(open(os.path.join(WS, loc_cfg["index_from"], loc_cfg["index"]), "rb").read()).node()
    locations = []
    for cell in sorted(groups, key=lambda c: (c is not None, c)):
        g = groups[cell]
        name_ = loc if cell is None else cell_location(loc, cell)
        blo = roads_blo(g["nodes"])
        os.makedirs(os.path.dirname(os.path.join(out, name_)), exist_ok=True)
        ents = []
        if g["models"]:                  # the junction models' files, as vanilla's roads bundles carry them (before the .blo)
            ents = [(p_, None, len(d)) if where == "top-level" else (p_, d, None)
                    for p_, d, where in junction_place.bundle_files(jstore, g["models"])]
        open(os.path.join(out, name_ + ".nl"), "wb").write(sarc_write(ents + [(name_ + ".blo", blo, None)]))
        if g["dense"]:
            D = np.vstack(g["dense"])
            lo, hi = D.min(0) - ROW_MARGIN, D.max(0) + ROW_MARGIN
        else:             # only junction objects: a node just inside a cell whose road pieces have their midpoints next door (review)
            D = np.asarray(g["points"], float)
            lo, hi = D.min(0) - 30, D.max(0) + 30          # the model reaches 24 m round its node (docs/roads.md R5a)
        index["children"][HX(name_)] = index_row(name_, lo, hi)
        locations.append({"location": name_, "cell": None if cell is None else list(cell), "objects": len(g["nodes"]),
                          "aabb": [[float(v) for v in lo], [float(v) for v in hi]]})
        print(f"{name_}.nl: {len(g['nodes'])} CRoadObjects (template roo.road1) of {len(cfgs)} road(s); "
              f"index {len(index['children'])} locations, AABB {np.round(lo).tolist()}..{np.round(hi).tolist()}")
    os.makedirs(os.path.dirname(idx_path), exist_ok=True)
    open(idx_path, "wb").write(propfile.write_node(index))
    # graph: RoadInfo lane data from the road's size (LaneCount = lanes, LaneWidth = width / lanes: exact on all vanilla edges);
    # DistBetweenVehicles / SpeedLimit are 64 / 5.0 on every vanilla edge (copied from the template road's own edge)
    gdata = vanilla(ROAD_GRAPH)
    g, ex = decode_graph(gdata)
    tid = graph_id(tpl.get(OID))
    e = list(g["EdgeMap"]).index(tid)
    ri = ex["RoadInfos"][e]
    infos, report = [], {"roads": [], "junctions": [], "locations": locations, "junction_objects": [
        dict(r, issue=list(r["issue"]) if r.get("issue") else None) for r in junc["report"]]}
    for cfg, pieces, ids, traverse, rcls, size, net in per_road:
        info = {k: ri[k] for k in ("LaneCount", "LaneWidth", "DistBetweenVehicles", "SpeedLimit")}
        info["LaneCount"] = type(ri["LaneCount"])(size["lanes"])
        info["LaneWidth"] = type(ri["LaneWidth"])(size["width"] / size["lanes"])
        info["TraverseType"] = traverse
        infos.append(info)
        print("  road %s: preset %r (size %d, visual %d), road info %s" % (cfg.get("name"), rcls["name"], rcls["size"],
                                                                         rcls["visual_type"], info))
        report["roads"].append({"name": cfg.get("name"), "edges": [graph_id(i) for i in ids], "lanes": size["lanes"],
                                "lane_width": size["width"] / size["lanes"], "traverse": traverse})
    edges, nodes = network_edges(per_road, classes, infos)
    for key, cl in classes.items():
        x = cl["ext"]
        if len(cl["members"]) > 1 or x is not None:
            report["junctions"].append({"pos": [float(v) for v in cl["pos"]], "ends": cl["ends"],
                                        "roads": [curves[i].get("name") for i, _ in cl["members"]],
                                        "outside": None if x is None else {"src": x["src"], "node": x["node"]}})
    # one append for the whole network (with no junctions: every road its own chain and component, as before)
    adf, _ = graph_network(gdata, edges, nodes, ROAD_GRAPH)
    os.makedirs(os.path.dirname(os.path.join(out, ROAD_GRAPH)), exist_ok=True)     # roads without rails: no global/ yet
    adf.save(os.path.join(out, ROAD_GRAPH))
    return report


# ---------------------------------------------------------------- sea lanes (R3)
SEA_LEVEL = 1024.0
SEA_Y_TOLERANCE = 3.0           # m: a lane's spline stays this close to sea level (vanilla: median 1024, rivers / lakes elsewhere)
SEA_SIZES = (1, 2, 3, 4)        # CRoadObject size of a lane: 6 / 12 / 24 / 48 m channel (vanilla: 21 / 67 / 117 / 396 lanes)
SEA_TEMPLATE = b"water_road.road22"
SEA_VISUAL = 1                  # the invisible dummy preset (310 of 601 vanilla lanes; boats don't read the mesh)
_water = []


def water_blo():
    """Parsed global/water_roads.blo (the 601 vanilla lane objects)."""
    if not _water:
        _water.append(rtpc.parse(vanilla(WATER_BLO)))
    return _water[0]


def water_splines():
    """{EdgeMap id: world spline points (incl. the two tangent handles)} of the vanilla lanes in water_roads.blo."""
    out = {}
    for c in water_blo().children:
        if c.get(OID) is None or c.get(SPLINE) is None:
            continue
        v = c.get(SPLINE)
        pts = np.frombuffer(v, "<f4", count=struct.unpack_from("<I", v)[0], offset=4).reshape(-1, 4)[:, :3].astype(float)
        out[graph_id(c.get(OID))] = pts + np.frombuffer(c.get(WORLD), "<f4").reshape(4, 4)[3, :3]
    return out


def sea_curve(cfg):
    """The lane's curve json with the spec's `closed` / `junctions` on top (as road_curve)."""
    curve = json.load(open(os.path.join(WS, cfg["curve"])))
    for k in ("closed", "junctions"):
        if k in cfg:
            curve[k] = cfg[k]
    curve["kind"] = "sea_lane"
    curve.setdefault("name", cfg.get("entity", cfg.get("name")))
    return curve


def build_sea_lanes(cfgs, loc_cfg, out):
    """Sea lanes (R3): one CRoadObject (road_type 1, template water_road.road22 of global/water_roads.blo) per graph edge in
    their own location, + the edges in global/waterroadgraph.roadgraphc (the vanilla file has one ADF instance only: nodes,
    edges, CSR, EdgeMap, EdgeRegions, EdgeSamples; no RoadInfos / lookup). cfg: name, tag, curve, size (1-4), authority_only /
    no_traffic / no_spawn / no_large_vehicles (or `traffic`), traffic_scalar, speed_limit, closed, junctions (to other lanes of
    the build or an end of a vanilla lane / another project's lane)."""
    tpl = next(c for c in water_blo().children if c.get(NAME) == SEA_TEMPLATE)
    root = rtpc.Node(water_blo().name, list(water_blo().props), [])
    curves = [sea_curve(cfg) for cfg in cfgs]
    nets, classes = resolve(curves, "sea_lane")
    nodes_all, dense, per_lane = [], [], []
    for cfg, curve, net in zip(cfgs, curves, nets):
        pieces = net_segments(curve, net)
        name = cfg.get("name", "jc3mod_sea_lane")
        size = int(cfg.get("size", 4))
        if size not in SEA_SIZES:
            raise SystemExit("sea lane %s: size %r is not one of %s" % (name, size, SEA_SIZES))
        flags = road_flags(cfg)
        origin = np.round(np.asarray(curve["points"], float).mean(0))
        ids = []
        for s_, (spl, idx, _, _) in enumerate(pieces):
            dy = float(np.abs(np.asarray(spl)[:, 1] - SEA_LEVEL).max())
            if dy > SEA_Y_TOLERANCE:
                raise SystemExit("sea lane %s: control points %.1f m off sea level (%g): boats float at the sea surface"
                                 % (name, dy, SEA_LEVEL))
            if len(spl) <= 4:             # the ambient spawner skips splines of 4 or fewer points (FUN_140d6fb90: `4 < count`)
                print("  sea lane %s piece %d: %d spline points incl. handles; the ambient spawner makes no boat spawn points on "
                      "a piece of 4 or fewer (boats can still roam it): give it 3+ inner control points" % (name, s_, len(spl)))
            n = road_node(tpl, f"{name}.lane{s_}", spl, origin, f"{cfg.get('tag') or name + ' lane'} {s_}", clean=True)
            n.set(SIZE, i32(size))
            n.set(VISUAL, i32(SEA_VISUAL))
            for h, k in ((AUTHORITY_ONLY, "authority_only"), (NO_TRAFFIC, "no_traffic"), (NO_SPAWN, "no_spawn"),
                         (NO_LARGE_VEHICLES, "no_large_vehicles")):
                n.set(h, i32(flags[k]))
            n.set(TRAVERSE_TYPE, i32(0))
            n.set(TRAFFIC_SCALAR, struct.pack("<f", float(cfg.get("traffic_scalar", 1.0))))
            n.set(SPEED_LIMIT, i32(int(cfg.get("speed_limit", 0))))
            if cfg.get("sort_bias") is not None:
                n.set(SORT_BIAS, i32(int(cfg["sort_bias"])))
            nodes_all.append(n)
            ids.append(n.get(OID))
            dense.append(cat_sample(spl, 2.0))
        per_lane.append((cfg, pieces, ids, net, size))
    insert_sorted(root, nodes_all)
    blo = rtpc.build(root)
    loc = loc_cfg["location"]
    from asset_test import sarc_write
    os.makedirs(os.path.dirname(os.path.join(out, loc)), exist_ok=True)
    open(os.path.join(out, loc + ".nl"), "wb").write(sarc_write([(loc + ".blo", blo, None)]))
    D = np.vstack(dense)
    lo, hi = D.min(0) - 10, D.max(0) + 10
    from objects_place import world_entry
    idx_path = os.path.join(out, loc_cfg["index"])
    # the index already holds this build's road location when the road writer ran first
    src_idx = idx_path if os.path.exists(idx_path) else os.path.join(WS, loc_cfg["index_from"], loc_cfg["index"])
    index = propfile.Reader(open(src_idx, "rb").read()).node()
    index["children"][HX(loc)] = world_entry(ROAD_TEMPLATE_LOC, loc, lo, hi, 0)
    os.makedirs(os.path.dirname(idx_path), exist_ok=True)
    open(idx_path, "wb").write(propfile.write_node(index))
    print(f"{loc}.nl: {len(nodes_all)} sea-lane CRoadObjects (template {SEA_TEMPLATE.decode()}) of {len(cfgs)} lane(s); "
          f"index {len(index['children'])} locations, AABB {np.round(lo).tolist()}..{np.round(hi).tolist()}")
    gdata = vanilla(WATER_GRAPH)
    edges, report = [], {"lanes": [], "junctions": []}
    for cfg, pieces, ids, net, size in per_lane:
        report["lanes"].append({"name": cfg.get("name"), "edges": [graph_id(i) for i in ids], "size": size})
        for (spl, _, ca, cb), oid in zip(pieces, ids):
            edges.append({"spline": spl, "id": oid, "info": {}, "a": net["keys"][ca], "b": net["keys"][cb]})
    nodes = {}
    for key, cl in classes.items():
        x = cl["ext"]
        nodes[key] = {"pos": cl["pos"], "node": x["node"] if x is not None and x["src"] == "vanilla" else None}
        if len(cl["members"]) > 1 or x is not None:
            report["junctions"].append({"pos": [float(v) for v in cl["pos"]], "ends": cl["ends"],
                                        "lanes": [curves[i].get("name") for i, _ in cl["members"]],
                                        "outside": None if x is None else {"src": x["src"], "node": x["node"]}})
    adf, _ = graph_network(gdata, edges, nodes, WATER_GRAPH)
    os.makedirs(os.path.dirname(os.path.join(out, WATER_GRAPH)), exist_ok=True)
    adf.save(os.path.join(out, WATER_GRAPH))
    return report


def road_curve(cfg):
    """The road's curve json, with the spec's `closed` / `junctions` on top (the tracks step passes only `closed`: the curve's
    own junctions are the ones `r6_track follow` remapped to its densified points)."""
    curve = json.load(open(os.path.join(WS, cfg["curve"])))
    for k in ("closed", "junctions"):
        if k in cfg:
            curve[k] = cfg[k]
    curve.setdefault("kind", "road")
    curve.setdefault("name", cfg.get("entity", cfg.get("name")))
    return curve


def build(spec_path, out):
    spec = json.load(open(spec_path))
    rails = spec.get("rails") or ([spec["rail"]] if "rail" in spec else [])
    roads = spec.get("roads") or ([spec["road"]] if "road" in spec else [])
    lanes = spec.get("sea_lanes") or []
    for kind, items in (("rail", rails), ("road", roads), ("sea lane", lanes)):
        names = [c.get("name") for c in items]
        if len(set(names)) != len(names):
            raise SystemExit(f"two {kind}s share a name {names}: names make the object ids")
    if rails:
        build_rails(rails, out)
    report = None
    if roads:
        report = build_roads(roads, spec.get("road_location") or roads[0], out)
        # the network report sits next to the spec (the step's work dir), never in the mod output
        json.dump(report, open(os.path.join(os.path.dirname(os.path.abspath(spec_path)), "network.json"), "w"), indent=1)
    sea_report = None
    if lanes:
        sea_report = build_sea_lanes(lanes, spec.get("sea_location") or lanes[0], out)
        json.dump(sea_report, open(os.path.join(os.path.dirname(os.path.abspath(spec_path)), "sea_network.json"), "w"), indent=1)
    if any(spec.get(k) for k in ("zones", "obstacles", "patrols", "air")):
        import ai_objects                                     # R4: zones, obstacles, patrol paths, air splines
        ai_objects.build_ai(spec, out)
    if not check(out, report, sea_report):
        raise SystemExit(1)


# ---------------------------------------------------------------- check
def reencode(p):
    """Does encoding the file's decoded values give the file again? The fit (own_storage of empty arrays) only when the plain decode does not."""
    from avadf import encode_instances
    for fit in (False, True):
        a, lib, vals = load_adf(p, fit=fit)
        encode_instances(a, vals, lib)
        tmp = p + ".re"
        a.save(tmp)
        same = open(tmp, "rb").read() == open(p, "rb").read()
        os.remove(tmp)
        if same:
            return "identical"
    return "DIFFERENT"


def check(out, report=None, sea_report=None):
    ok = True
    for gp in (RAIL_GRAPH, ROAD_GRAPH):
        p = os.path.join(out, gp)
        if not os.path.exists(p):
            continue
        g, ex = load_adf(p, fit=False)[2]
        N, E, NE = g["Nodes"], g["Edges"], list(g["NodeEdges"])
        ne = len(E)
        bad = 0
        for i, n in enumerate(N):
            for e in NE[n["EdgesOffset"]:n["EdgesOffset"] + n["EdgesCount"]]:
                if i not in (E[e]["NodeA"], E[e]["NodeB"]):
                    bad += 1
        lk = list(zip(ex["GameObjectToEdgeTable"]["GameObjectIDs"], ex["GameObjectToEdgeTable"]["EdgeIds"]))
        srt = lk == sorted(lk)
        lk_ok = all(g["EdgeMap"][e] == i for i, e in lk)
        S = g["EdgeSamples"]
        po = list(S["PatchOffsets"])
        mono = all(po[i] <= po[i + 1] for i in range(len(po) - 1))
        ri_ok = len(ex["RoadInfos"]) == ne == len(g["EdgeMap"]) == len(g["EdgeRegions"])
        print(f"check {gp}: {len(N)} nodes, {ne} edges, CSR bad {bad}, lookup sorted {srt} consistent {lk_ok}, "
              f"patch offsets monotonic {mono}, arrays aligned {ri_ok}, re-encode {reencode(p)}")
        ok &= bad == 0 and srt and lk_ok and mono and ri_ok
        for x in check_samples(g, gp):
            print("  %s ERROR: %s" % (gp, x))
            ok = False
        ok &= check_network(gp, g, ex, report if gp == ROAD_GRAPH else None)
    p = os.path.join(out, WATER_GRAPH)
    if os.path.exists(p):
        ok &= check_water(p, sea_report)
    p = os.path.join(out, RAILS_BLO)
    if os.path.exists(p):
        r = rtpc.parse(open(p, "rb").read())
        names = [c.name for c in r.children]
        print(f"check {RAILS_BLO}: {len(r.children)} nodes, sorted {names == sorted(names)}, unique {len(set(names)) == len(names)}")
        ok &= names == sorted(names)
    print("CHECK", "OK" if ok else "FAILED")
    return ok


def check_samples(g, what):
    """Errors of a graph's sample grid (RD-4): PatchSize 256 and the world's PatchCount (a graph written for another world would
    hide roads from the exe's lookup), one offset per patch, the first at 0 and none past the samples, every sample on an edge."""
    S = g["EdgeSamples"]
    pc, errs = S["PatchCount"], []
    if (S["PatchSize"], pc) != (SAMPLE_PATCH, sample_patch_count()):
        errs.append("%s: sample grid %d x %d m, this world's is %d x %d m (JC3_WORLD pda_size)" % (
            what, pc, S["PatchSize"], sample_patch_count(), SAMPLE_PATCH))
    po = list(S["PatchOffsets"])
    if len(po) != pc * pc:
        errs.append("%s: %d patch offsets for a %d x %d grid" % (what, len(po), pc, pc))
    elif po and (po[0] != 0 or po[-1] > len(S["Samples"])):
        errs.append("%s: patch offsets start at %d and end at %d of %d samples" % (what, po[0], po[-1], len(S["Samples"])))
    if len(S["Samples"]) and max(s["EdgeId"] for s in S["Samples"]) >= len(g["Edges"]):
        errs.append("%s: a sample belongs to an edge that does not exist" % what)
    return errs


def check_water(p, report=None):
    """Graph check of the water graph (one ADF instance): arrays aligned, CSR complete, one EdgeRegions id per connected
    component, vanilla's edges / nodes untouched, patch offsets monotonic, ids unique, re-encode identical; every lane of this
    build is in it (graph_network checks edge lengths and node ends while it appends)."""
    g = load_adf(p)[2][0]
    v = load_adf(vanilla(WATER_GRAPH))[2][0]
    N, E, NE, EM, ER = g["Nodes"], g["Edges"], list(g["NodeEdges"]), list(g["EdgeMap"]), list(g["EdgeRegions"])
    errs = []
    if not len(E) == len(EM) == len(ER):
        errs.append("Edges / EdgeMap / EdgeRegions lengths differ")
    nv = len(v["Edges"])

    def key(e):
        return (e["NodeA"], e["NodeB"], e["Length"], e["Flags"])
    if len(E) < nv or any(key(E[i]) != key(v["Edges"][i]) or EM[i] != v["EdgeMap"][i] for i in range(nv)):
        errs.append("vanilla edges changed")
    if len(N) < len(v["Nodes"]) or any(tuple(N[i]["Position"]) != tuple(v["Nodes"][i]["Position"])
                                       for i in range(len(v["Nodes"]))):
        errs.append("vanilla node positions changed")
    want = {}
    for e, ed in enumerate(E):
        want.setdefault(ed["NodeA"], []).append(e)
        want.setdefault(ed["NodeB"], []).append(e)
    off = 0
    for i, n in enumerate(N):
        if n["EdgesCount"] and n["EdgesOffset"] != off:
            errs.append("node %d: NodeEdges slice not contiguous" % i)
            break
        off += n["EdgesCount"]
        if sorted(NE[n["EdgesOffset"]:n["EdgesOffset"] + n["EdgesCount"]]) != sorted(want.get(i, [])):
            errs.append("node %d: NodeEdges differ from the edges ending there" % i)
            break
    if off != len(NE):
        errs.append("NodeEdges has %d entries, nodes count %d" % (len(NE), off))
    par = list(range(len(N)))

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for ed in E:
        a, b = find(ed["NodeA"]), find(ed["NodeB"])
        if a != b:
            par[a] = b
    comp, reg = {}, {}
    for e, ed in enumerate(E):
        comp.setdefault(find(ed["NodeA"]), set()).add(ER[e])
        reg.setdefault(ER[e], set()).add(find(ed["NodeA"]))
    if any(len(r) > 1 for r in comp.values()):
        errs.append("a connected component carries several region ids (no path across it)")
    if any(len(c) > 1 for c in reg.values()):
        errs.append("a region id spans several components")
    if len(set(EM)) != len(EM):
        errs.append("an object id maps to two edges")
    po = list(g["EdgeSamples"]["PatchOffsets"])
    if not all(po[i] <= po[i + 1] for i in range(len(po) - 1)):
        errs.append("patch offsets not monotonic")
    errs += check_samples(g, WATER_GRAPH)
    if report:
        have = set(EM)
        miss = [r["name"] for r in report["lanes"] if any(m not in have for m in r["edges"])]
        if miss:
            errs.append("lanes missing from the graph: %s" % miss)
    for x in errs:
        print("  water graph ERROR: " + x)
    print(f"check {WATER_GRAPH}: {len(N)} nodes, {len(E)} edges (+{len(E) - nv}), {len(comp)} components = {len(reg)} regions, "
          f"re-encode {reencode(p)}, {len(errs)} errors")
    return not errs


def check_network(gp, g, ex, report=None):
    """Graph check of a network (R2): CSR complete (every edge listed once per end, contiguous slices), one EdgeRegions id
    per connected component and vice versa (the pathfinder needs it, FUN_1410e2c30), vanilla's edges untouched, and for the
    added edges: node = spline's 2nd / 2nd-to-last point, >= 4 control points, length; per road the same lane data on
    every piece; no node where one-way traffic can enter but not leave; degree histogram of the added edges' nodes."""
    v, _ = decode_graph(vanilla(gp))
    N, E, NE, EM, ER = g["Nodes"], g["Edges"], list(g["NodeEdges"]), list(g["EdgeMap"]), list(g["EdgeRegions"])
    RI = ex["RoadInfos"]
    nv, ne = len(v["Edges"]), len(E)
    errs, warns = [], []
    # vanilla part: edges, ids and node positions as in the game's file (only NodeEdges / regions may change)
    vE, vEM = v["Edges"], list(v["EdgeMap"])
    vpos = [tuple(n["Position"]) for n in v["Nodes"]]
    if ne < nv or any(tuple(E[e][k] for k in ("NodeA", "NodeB", "Length", "Flags")) !=
                      tuple(vE[e][k] for k in ("NodeA", "NodeB", "Length", "Flags")) or EM[e] != vEM[e] for e in range(nv)):
        # our builds never edit vanilla roads (report given); a merged file may (a mod's edit or deletion)
        (errs if report else warns).append("vanilla edges changed")
    if len(N) < len(vpos) or any(tuple(N[i]["Position"]) != vpos[i] for i in range(len(vpos))):
        (errs if report else warns).append("vanilla node positions changed")
    # CSR: contiguous, each edge once per end (twice at a self loop)
    off, want = 0, {}
    for e, ed in enumerate(E):
        want.setdefault(ed["NodeA"], []).append(e)
        want.setdefault(ed["NodeB"], []).append(e)
    for i, n in enumerate(N):
        if n["EdgesOffset"] != off and n["EdgesCount"]:
            errs.append("node %d: NodeEdges slice not contiguous" % i)
            break
        off += n["EdgesCount"]
        if sorted(NE[n["EdgesOffset"]:n["EdgesOffset"] + n["EdgesCount"]]) != sorted(want.get(i, [])):
            errs.append("node %d: NodeEdges %s, edges ending there %s" % (
                i, NE[n["EdgesOffset"]:n["EdgesOffset"] + n["EdgesCount"]], want.get(i, [])))
            break
    if off != len(NE):
        errs.append("NodeEdges has %d entries, nodes count %d" % (len(NE), off))
    # connected components <-> regions
    par = list(range(len(N)))

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for ed in E:
        a, b = find(ed["NodeA"]), find(ed["NodeB"])
        if a != b:
            par[a] = b
    comp_regions, region_comps = {}, {}
    for e, ed in enumerate(E):
        c = find(ed["NodeA"])
        comp_regions.setdefault(c, set()).add(ER[e])
        region_comps.setdefault(ER[e], set()).add(c)
    split = [c for c, r in comp_regions.items() if len(r) > 1]
    shared = [r for r, c in region_comps.items() if len(c) > 1]
    if split:
        errs.append("%d connected components carry several region ids (no path across them)" % len(split))
    if shared:
        errs.append("region ids %s span several components" % shared[:5])
    # added edges: geometry at the nodes
    deg = {}
    for e in range(nv, ne):
        ed = E[e]
        sp = np.asarray(list(RI[e]["SplinePoints"]), float).reshape(-1, 4)[:, :3]
        if len(sp) < 4:
            errs.append("edge %d: %d control points (junction turn splines need >= 4)" % (e, len(sp)))
            continue
        for k, idx in (("NodeA", 1), ("NodeB", -2)):
            if np.abs(np.asarray(list(N[ed[k]]["Position"])) - sp[idx]).max() > 1e-3:
                errs.append("edge %d: %s is not at the spline's %s inner point" % (e, k, "first" if idx == 1 else "last"))
        L = arclen(cat_sample(sp, 1.0))[-1]
        if abs(L * 10 - ed["Length"]) > 1.5:
            errs.append("edge %d: Length %d dm, spline %.1f m" % (e, ed["Length"], L))
        for k in ("NodeA", "NodeB"):
            deg[ed[k]] = N[ed[k]]["EdgesCount"]
    if len(set(EM)) != len(EM):
        errs.append("an object id maps to two edges")
    hist = {}
    for d in deg.values():
        hist[d] = hist.get(d, 0) + 1
    joined = sorted(n for n in deg if n < len(vpos))
    # lane data: the same on every piece of a road, from its preset and direction
    if report:
        eidx = {m: e for e, m in enumerate(EM)}
        for r in report["roads"]:
            es = [eidx[m] for m in r["edges"] if m in eidx]
            if len(es) != len(r["edges"]):
                errs.append("road %s: pieces missing from the graph" % r["name"])
            got = {(RI[e]["LaneCount"], round(RI[e]["LaneWidth"], 3), RI[e]["TraverseType"]) for e in es}
            if got != {(r["lanes"], round(r["lane_width"], 3), r["traverse"])}:
                errs.append("road %s: lane data %s, expected %s" % (r["name"], sorted(got),
                                                                    (r["lanes"], r["lane_width"], r["traverse"])))
    # directions at the nodes: traverse 1 = NodeA -> NodeB, 2 = NodeB -> NodeA, 0 = both
    for n in sorted(deg):
        lst = NE[N[n]["EdgesOffset"]:N[n]["EdgesOffset"] + N[n]["EdgesCount"]]
        enter = leave = 0
        for e in lst:
            t = RI[e]["TraverseType"]
            at_a, at_b = E[e]["NodeA"] == n, E[e]["NodeB"] == n
            enter += (t == 0) or (t == 1 and at_b) or (t == 2 and at_a)
            leave += (t == 0) or (t == 1 and at_a) or (t == 2 and at_b)
        if len(lst) == 1 and RI[lst[0]]["TraverseType"] != 0:
            warns.append("node %d: one-way road %d ends here (cars turn back against its direction)" % (n, lst[0]))
        elif len(lst) > 1 and (enter == 0 or leave == 0):
            errs.append("node %d: one-way roads only %s (traffic gets stuck)" % (n, "leave" if enter == 0 else "enter"))
        if len(lst) >= 3:
            dirs = []
            for e in lst:
                sp = np.asarray(list(RI[e]["SplinePoints"]), float).reshape(-1, 4)[:, [0, 2]]
                d = sp[2] - sp[1] if E[e]["NodeA"] == n else sp[-3] - sp[-2]
                dirs.append(np.degrees(np.arctan2(d[1], d[0])))
            gaps = [abs((a - b + 180) % 360 - 180) for i, a in enumerate(dirs) for b in dirs[i + 1:]]
            if min(gaps) < 10:
                warns.append("node %d: two roads leave at %.0f deg from each other (turn splines overlap)" % (n, min(gaps)))
    for w in warns:
        print("  network warning: " + w)
    for x in errs:
        print("  network ERROR: " + x)
    print(f"check {gp} network: +{ne - nv} edges, their nodes' degrees {dict(sorted(hist.items()))}, "
          f"{len(joined)} existing nodes joined, {len(comp_regions)} components = {len(region_comps)} regions, "
          f"{len(errs)} errors, {len(warns)} warnings")
    return not errs
