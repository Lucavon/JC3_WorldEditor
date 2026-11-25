"""Road-graph adapter (`*.roadgraphc`: road, rail, water, pedestrian graphs) and the train-route remap of `routes.routec` (M3).

A road graph (docs/roads.md §3) is one ADF `RoadGraph` (+ `RoadGraphRoadExtraInfo` on road/rail graphs) whose arrays all
hang off the edge index: `Edges`, `EdgeMap` (u64 road object id), `EdgeRegions`, `RoadInfos`, the sorted
`GameObjectToEdgeTable`, `NodeEdges` (CSR per node) and `EdgeSamples` (per 256 m patch). A plain ADF merge would mix indices,
so the unit here is **an edge, keyed by its road object id** (`EdgeMap`; + occurrence number for repeated ids); its value is
everything that belongs to it: both end positions, the edge record, its `RoadInfo` and its samples (patch + offsets + height).
Nodes are matched **by position**.

Per edge (ad_common rules): mods equal to vanilla don't compete; one change (edit, addition, deletion) or identical changes
apply; different changes are a conflict (`edge:<id hex>`) resolved by pick or order. The output is rebuilt from the merged
edge list: vanilla's edges keep their order (so unchanged vanilla edges keep their indices unless a mod deleted an earlier
one), changed vanilla edges are edited in place, then the added edges are appended in mod order with new indices. Nodes:
vanilla's (all kept, also edge-less junction nodes) then new positions in first use. `NodeEdges` is rebuilt (contiguous per
node, sorted, like vanilla), `EdgeMap`, `RoadInfos` and the lookup table follow the edges, `EdgeRegions` = one id per
connected component (the pathfinder needs it): an untouched vanilla component keeps its id (and lends it to added edges joined
to it), a component joining several vanilla components takes the smallest of their ids, a vanilla component split by a deletion
keeps its id on the part with its first edge, other components get new ids (max + 1, ...), `EdgeSamples` keeps vanilla's sample order per patch for unchanged edges and appends the samples of changed
and added edges. The rebuild is checked once per vanilla graph: vanilla rebuilt from its own edges must equal vanilla.
A result whose edge list equals a mod's is that mod's file verbatim.

**Sample grids** (RD-4, europe-roads.md): `EdgeSamples` is PatchCount x PatchCount patches of PatchSize (256) m round the origin
(-PatchCount x PatchSize / 2): vanilla 128, a bigger world 320 (r6_build.sample_patch_count). The exe reads the grid from the file, so
inputs of different PatchCount merge: the result takes the largest one, every graph's patches are compared and moved by their
position (centre-relative patch coordinates, `Graph.wp`), and vanilla's edges stay unchanged edges whatever grid a project wrote them
in. A result equal to a mod's edge list is that mod's file only when it already has the result's grid.

`routes.routec` (`SRoute.RoadInfos[].EdgeId`) indexes the rail graph's edges, so it is bound to the merged
`global/railroadgraph.roadgraphc` (core companion): every input's edge ids are mapped through the rail graph it was built
against (its own, else vanilla's) -> road object id -> index in the merged graph, then the usual ADF merge (routes keyed by
`GameObjectID`) runs on the remapped files.

An edge the merged graph no longer has (blank_world deletes all 30 vanilla rail edges) is not an error at that point: it maps to a
placeholder `GONE + k`, one k per road object id, the same in every input. A vanilla route that an island's copy still carries then
compares equal to vanilla's own (same object ids), so the three-way rule decides it: the deletion by blank_world wins and the route is
gone, the island's own routes survive. Only a route that is still in the result and has a placeholder (a mod edited a route whose
edges another mod deleted, and the edit won) is refused, as before (`CannotMerge`, the core falls back to a whole-file decision).
"""
import hashlib

from .adapters import CannotMerge, Merged, register
from .ad_common import ABSENT, Decoded, Resolver
from .ad_adf import AdfAdapter, decode_adf, _shape, veq
from avadf import encode_instances  # noqa: E402  (ad_adf put tools/adf on sys.path)
from avadf.values import Array, Struct  # noqa: E402

EXTS = (".roadgraphc",)
RAIL_GRAPH = "global/railroadgraph.roadgraphc"
ROUTES = "global/routes.routec"
U16 = 0xFFFF
MAX_SAMPLES = 4_000_000


def _like(proto, **v):
    s = Struct(proto.type, dict(proto), proto.raw)
    s.update(v)
    return s


def _arr(proto, items):
    """A new array shaped like `proto` (an avadf Array or a plain list) holding `items`."""
    if isinstance(proto, Array):
        if proto.data is not None:
            return Array(proto.type, (), bytes(items), proto.own_storage)
        return Array(proto.type, list(items), None, proto.own_storage)
    return list(items)


def _items(a):
    if isinstance(a, Array) and a.data is not None:
        return list(a.data)
    return list(list.__iter__(a)) if isinstance(a, Array) else list(a)


def _canon(v):
    if isinstance(v, Struct):
        return tuple((k, _canon(v[k])) for k in v)
    if isinstance(v, (list, Array)):
        return tuple(_canon(x) for x in _items(v))
    return repr(v)


class Graph:
    """One decoded graph split into per-edge records."""

    def __init__(self, vals):
        if len(vals) not in (1, 2):
            raise CannotMerge("unexpected instance count")
        self.vals = vals
        g = self.g = vals[0]
        ex = self.ex = vals[1] if len(vals) > 1 else None
        try:
            self.N, self.E = _items(g["Nodes"]), _items(g["Edges"])
            self.EM, self.ER = _items(g["EdgeMap"]), _items(g["EdgeRegions"])
            S = g["EdgeSamples"]
            self.ps, self.pc = S["PatchSize"], S["PatchCount"]
            self.po, self.smp = _items(S["PatchOffsets"]), _items(S["Samples"])
            self.RI = _items(ex["RoadInfos"]) if ex is not None else None
        except (KeyError, TypeError) as e:
            raise CannotMerge("not a road graph (%s)" % e)
        ne = len(self.E)
        if len(self.EM) != ne or len(self.ER) != ne or (self.RI is not None and len(self.RI) != ne):
            raise CannotMerge("edge arrays of different lengths")
        if len(self.po) != self.pc * self.pc or len(self.smp) > MAX_SAMPLES:
            raise CannotMerge("bad sample table")
        bounds = self.po + [len(self.smp)]
        if any(bounds[i] > bounds[i + 1] for i in range(len(self.po))) or (self.po and self.po[0] != 0):
            raise CannotMerge("patch offsets not monotonic")
        per_edge = [[] for _ in range(ne)]
        for p in range(len(self.po)):
            for i in range(bounds[p], bounds[p + 1]):
                e = self.smp[i]["EdgeId"]
                if not 0 <= e < ne:
                    raise CannotMerge("sample of a missing edge")
                per_edge[e].append((p, i))
        self.pos = [_canon(n["Position"]) for n in self.N]
        occ, self.keys, self.recs = {}, [], {}
        for e, ed in enumerate(self.E):
            a, b = ed["NodeA"], ed["NodeB"]
            if not (0 <= a < len(self.N) and 0 <= b < len(self.N)):
                raise CannotMerge("edge with a missing node")
            i = occ.get(self.EM[e], 0)
            occ[self.EM[e]] = i + 1
            key = (self.EM[e], i)
            fields = tuple((k, _canon(ed[k])) for k in ed if k not in ("NodeA", "NodeB"))
            smp = sorted((self.wp(p), tuple((k, self.smp[i2][k]) for k in self.smp[i2] if k != "EdgeId")) for p, i2 in per_edge[e])
            sig = hashlib.sha1(repr((self.pos[a], self.pos[b], fields, _canon(self.RI[e]) if self.RI else None,
                                     smp)).encode()).digest()
            self.keys.append(key)
            self.recs[key] = Edge(self, e, sig, per_edge[e])
        self._comp = None

    def wp(self, p):
        """Patch index p as centre-relative patch coordinates: the same ground in any sample grid (a bigger world's graph holds
        vanilla's patches shifted by the same amount in x and z, and its edges must still compare equal to vanilla's)."""
        return (p % self.pc - self.pc // 2, p // self.pc - self.pc // 2)

    def components(self):
        """Connected component (a root node index) of every edge (memoised)."""
        if self._comp is None:
            parent = list(range(len(self.N)))

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x
            for ed in self.E:
                a, b = find(ed["NodeA"]), find(ed["NodeB"])
                if a != b:
                    parent[a] = b
            self._comp = [find(ed["NodeA"]) for ed in self.E]
        return self._comp


class Edge:
    __slots__ = ("g", "e", "sig", "samples")

    def __init__(self, g, e, sig, samples):
        self.g, self.e, self.sig, self.samples = g, e, sig, samples

    def show(self):
        ed = self.g.E[self.e]
        pa, pb = self.g.N[ed["NodeA"]]["Position"], self.g.N[ed["NodeB"]]["Position"]
        return "%.1f m (%.0f, %.0f) -> (%.0f, %.0f) %s" % (ed["Length"] / 10.0, pa[0], pa[2], pb[0], pb[2], self.sig.hex()[:8])


def _eq(a, b):
    if a is ABSENT or b is ABSENT:
        return a is b
    return a.sig == b.sig


def _show(v):
    return "<absent>" if v is ABSENT else v.show()


def _fmt(key):
    return "edge:%016X" % key[0] + ("#%d" % key[1] if key[1] else "")


def regrid_index(p, old, new):
    """Patch index p of an old x old grid as an index of a new x new grid round the same centre (new >= old, both even)."""
    d = (new - old) // 2
    return (p // old + d) * new + p % old + d


def rebuild(base, merged, pc=None):
    """New instance values: `base` (vanilla's Graph) as the container, `merged` = [(key, Edge)] in output order; `pc` = PatchCount of
    the result's sample grid (default: base's; every graph's patches move to it by position, regrid_index)."""
    pc = base.pc if pc is None else pc
    g0, N0 = base.g, base.N
    nodes = [_like(n) for n in N0]
    posidx = {p: i for i, p in enumerate(base.pos)}
    edges, em, inc, srcv = [], [], [[] for _ in nodes], {}
    for j, (key, r) in enumerate(merged):
        G, ed = r.g, r.g.E[r.e]
        ends = []
        for ni in (ed["NodeA"], ed["NodeB"]):
            p = G.pos[ni]
            if p not in posidx:
                posidx[p] = len(nodes)
                nodes.append(_like(G.N[ni]))
                inc.append([])
            ends.append(posidx[p])
        edges.append(_like(ed, NodeA=ends[0], NodeB=ends[1]))
        em.append(key[0])
        for ni in set(ends):
            inc[ni].append(j)
        if G is base:
            srcv[r.e] = j
    if len(nodes) > U16 or len(edges) > U16 or 2 * len(edges) > U16:
        raise CannotMerge("merged graph exceeds u16 indices")
    ne_flat, off = [], 0
    for i, n in enumerate(nodes):
        lst = sorted(inc[i])
        n["EdgesOffset"], n["EdgesCount"] = off, len(lst)
        ne_flat += lst
        off += len(lst)
    # regions: vanilla ids for vanilla edges, components lend them to joined added edges, new components get new ids
    parent = list(range(len(nodes)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for ed in edges:
        a, b = find(ed["NodeA"]), find(ed["NodeB"])
        if a != b:
            parent[a] = b
    # The pathfinder refuses start / goal edges of different regions (roads.md §3), so a merged component that joins several
    # vanilla components (a mod road bridging two networks) takes the smallest of their ids on every edge, and a vanilla id
    # whose component a mod deletion split keeps it on the part holding its first edge, the other parts get new ids. Vanilla
    # components are compared, not ids, so a vanilla graph rebuilt from itself keeps every id.
    vcomp = base.components()
    vreg = {}
    for key, r in merged:
        if key in base.recs:
            vreg[key] = base.ER[base.recs[key].e]
    comps = {}                                          # merged component -> {vanilla component: smallest id of its edges}
    for j, (key, r) in enumerate(merged):
        if key in vreg:
            vc = comps.setdefault(find(edges[j]["NodeA"]), {})
            k = vcomp[base.recs[key].e]
            vc[k] = min(vc.get(k, vreg[key]), vreg[key])
    nxt = (max(base.ER) + 1) if base.ER else 0
    comp_id, keep, used = {}, {}, set()
    for j, (key, r) in enumerate(merged):              # edge order: the first part to reach an id keeps it
        c = find(edges[j]["NodeA"])
        if c in comp_id or c not in comps:
            continue
        free = sorted(i for i in comps[c].values() if i not in used)
        if free:
            comp_id[c] = free[0]
        else:                                           # split off a vanilla component whose id an earlier part kept
            comp_id[c], nxt = nxt, nxt + 1
        used.add(comp_id[c])
        keep[c] = len(comps[c]) == 1 and bool(free)     # an untouched vanilla component: its edges keep their own ids
    regions = []
    for j, (key, r) in enumerate(merged):
        c = find(edges[j]["NodeA"])
        if key in vreg and keep.get(c):
            regions.append(vreg[key])
            continue
        if c not in comp_id:
            comp_id[c] = nxt
            nxt += 1
        regions.append(comp_id[c])
    # samples: vanilla's order per patch for unchanged vanilla edges, then changed/added edges' samples in edge order
    bounds = base.po + [len(base.smp)]
    per_patch = [[] for _ in range(pc * pc)]
    for p in range(base.pc * base.pc):
        q = p if pc == base.pc else regrid_index(p, base.pc, pc)
        for i in range(bounds[p], bounds[p + 1]):
            s = base.smp[i]
            j = srcv.get(s["EdgeId"])
            if j is not None:
                per_patch[q].append(s if j == s["EdgeId"] else _like(s, EdgeId=j))
    for j, (key, r) in enumerate(merged):
        if r.g is base:
            continue
        for p, i in r.samples:
            per_patch[p if r.g.pc == pc else regrid_index(p, r.g.pc, pc)].append(_like(r.g.smp[i], EdgeId=j))
    flat, offs = [], []
    for lst in per_patch:
        offs.append(len(flat))
        flat += lst
    S0 = g0["EdgeSamples"]
    S = _like(S0, Samples=_arr(S0["Samples"], flat), PatchOffsets=_arr(S0["PatchOffsets"], offs), PatchCount=pc)
    g = _like(g0, Nodes=_arr(g0["Nodes"], nodes), Edges=_arr(g0["Edges"], edges), NodeEdges=_arr(g0["NodeEdges"], ne_flat),
              EdgeMap=_arr(g0["EdgeMap"], em), EdgeRegions=_arr(g0["EdgeRegions"], regions), EdgeSamples=S)
    out = [g]
    if base.ex is not None:
        ex0 = base.ex
        ri = [r.g.RI[r.e] for _, r in merged]
        lk0 = ex0["GameObjectToEdgeTable"]
        pairs = sorted((key[0], j) for j, (key, _) in enumerate(merged))
        lk = _like(lk0, GameObjectIDs=_arr(lk0["GameObjectIDs"], [p[0] for p in pairs]),
                   EdgeIds=_arr(lk0["EdgeIds"], [p[1] for p in pairs]))
        out.append(_like(ex0, RoadInfos=_arr(ex0["RoadInfos"], ri), GameObjectToEdgeTable=lk))
    return out


_checked = {}           # sha1(vanilla) -> True / error text (the rebuild self-check, once per vanilla graph per process)


def _vanilla_graph(d):
    adf, lib, vals = decode_adf(d)
    G = Graph(vals)
    h = hashlib.sha1(d).hexdigest()
    if h not in _checked:
        got = rebuild(G, [(k, G.recs[k]) for k in G.keys])
        _checked[h] = all(veq(a, b) for a, b in zip(got, vals))
    if not _checked[h]:
        raise CannotMerge("vanilla graph does not rebuild from its own edges")
    return adf, lib, vals, G


def _graph(d):
    adf, lib, vals = decode_adf(d)
    return adf, lib, vals, Graph(vals)


class RoadGraphAdapter(AdfAdapter):
    name = "roadgraph"
    version = 3                     # 2: one EdgeRegions id per merged component (M5); 3: inputs of different sample grids merge (RD-4)
    wants_older = False

    def claims(self, path):
        return path.endswith(EXTS)

    def merge(self, path, vanilla, inputs, picks, older=()):
        if vanilla is None:
            raise CannotMerge("vanilla has no such graph; no base to merge against")
        dec = Decoded("roadgraph", _graph)
        vadf, vlib, vvals, V = Decoded("roadgraph-vanilla", _vanilla_graph)(vanilla, vanilla=True)
        dec.local[vanilla] = (vadf, vlib, vvals, V)
        ins = []
        for m, d in inputs:
            a, lib, vals, G = dec(d)
            if _shape(a) != _shape(vadf):
                raise CannotMerge("mod %s: type table or instance list differs from vanilla" % m)
            if G.ps != V.ps or G.g["RoadTypeHash"] != V.g["RoadTypeHash"]:
                raise CannotMerge("mod %s: different graph type or sample patch size" % m)
            ins.append((m, G))
        pc = max([V.pc] + [G.pc for _, G in ins])        # RD-4: the result's sample grid is the largest one among the inputs
        if any(G.pc % 2 for G in [V] + [G for _, G in ins]):
            raise CannotMerge("a sample grid with an odd PatchCount cannot be moved onto another")
        res = Resolver([m for m, _ in inputs], picks)
        keys = list(V.keys)
        seen = set(keys)
        for _, G in ins:
            for k in G.keys:
                if k not in seen:
                    seen.add(k)
                    keys.append(k)
        merged = []
        for k in keys:
            r = res.decide(_fmt(k), V.recs.get(k, ABSENT), [(m, G.recs.get(k, ABSENT)) for m, G in ins], eq=_eq, show=_show)
            if r is not ABSENT:
                merged.append((k, r))
        notes = res.finish_notes()
        sig = [(k, r.sig) for k, r in merged]
        same = [m for m, G in ins if G.pc == pc and [(k, G.recs[k].sig) for k in G.keys] == sig]
        if same:
            return Merged(source=same[-1], conflicts=res.conflicts, notes=notes)
        added = sum(1 for k, _ in merged if k not in V.recs)
        changed = sum(1 for k, r in merged if k in V.recs and r is not V.recs[k])
        deleted = len(V.keys) - (len(merged) - added)
        notes.append("%d edges: %d vanilla unchanged, %d vanilla changed, %d deleted, %d added"
                     % (len(merged), len(merged) - added - changed, changed, deleted, added))
        if pc != V.pc or any(G.pc != pc for _, G in ins):
            notes.append("sample grid %d x %d patches (vanilla %d): %s" % (pc, pc, V.pc, ", ".join(
                "%s %d" % (m, G.pc) for m, G in ins)))
        try:
            vals = rebuild(V, merged, pc)
            dec.drop(vanilla)
            Decoded("roadgraph-vanilla", _vanilla_graph).drop(vanilla)     # the container is rewritten by the encode
            encode_instances(vadf, vals, vlib)
            data = vadf.to_bytes()
        except CannotMerge:
            raise
        except Exception as e:  # noqa: BLE001
            raise CannotMerge("merged graph could not be encoded (%s: %s)" % (type(e).__name__, e))
        return Merged(data=data, conflicts=res.conflicts, notes=notes)


# ---------------------------------------------------------------- routes.routec

def _edge_ids(graph_bytes):
    """[road object id per edge index] of a graph file (None -> None)."""
    if graph_bytes is None:
        return None
    _, _, vals = decode_adf(graph_bytes, fit=False)
    return _items(vals[0]["EdgeMap"])


GONE = 0x8000           # EdgeId placeholder base of an edge the merged rail graph lacks (u16; a graph holds < 0x8000 edges)


def remap_routes(d, old_ids, new_index, gone=None):
    """routes.routec bytes with every RoadInfo EdgeId mapped old index -> id -> new index. Returns (bytes, changed?).
    gone: {road object id: placeholder} shared by all inputs of one merge; an edge missing from the merged graph becomes
    GONE + k instead of raising (see the module doc); without it a missing edge is a CannotMerge."""
    adf, lib, vals = decode_adf(d)
    changed = False
    out = []
    for inst in vals:
        if not (isinstance(inst, Struct) and "Routes" in inst):
            out.append(inst)
            continue
        routes = []
        for rt in _items(inst["Routes"]):
            infos = []
            for ri in _items(rt["RoadInfos"]):
                e = ri["EdgeId"]
                if old_ids is None or not 0 <= e < len(old_ids):
                    raise CannotMerge("route %X uses edge %d, not in the merged rail graph" % (rt["GameObjectID"], e))
                if old_ids[e] in new_index:
                    ne = new_index[old_ids[e]]
                elif gone is not None and len(gone) < GONE:
                    ne = gone.setdefault(old_ids[e], GONE + len(gone))
                else:
                    raise CannotMerge("route %X uses edge %d, not in the merged rail graph" % (rt["GameObjectID"], e))
                changed |= ne != e
                infos.append(ri if ne == e else _like(ri, EdgeId=ne))
            routes.append(_like(rt, RoadInfos=_arr(rt["RoadInfos"], infos)))
        out.append(_like(inst, Routes=_arr(inst["Routes"], routes)))
    if not changed:
        return d, False
    encode_instances(adf, out, lib)
    return adf.to_bytes(), True


def _refuse_gone(data, gone):
    """CannotMerge when a route in the merged routes.routec still has a placeholder edge (see the module doc)."""
    if not gone:
        return
    names = {v: k for k, v in gone.items()}
    for inst in decode_adf(data)[2]:
        if isinstance(inst, Struct) and "Routes" in inst:
            for rt in _items(inst["Routes"]):
                for ri in _items(rt["RoadInfos"]):
                    if ri["EdgeId"] >= GONE:
                        raise CannotMerge("route %X uses road object %X, which is not in the merged rail graph"
                                          % (rt["GameObjectID"], names.get(ri["EdgeId"], 0)))


class RoutesAdapter(AdfAdapter):
    """routes.routec: the ADF merge (routes by GameObjectID) after mapping every input onto the merged rail graph's edges."""
    name = "routes"
    version = 2                     # 2: routes whose edges the merged graph lacks are decided by the three-way rule, not refused

    def claims(self, path):
        return path == ROUTES

    def companion(self, path):
        return RAIL_GRAPH

    def dependent(self, path):
        return ROUTES if path == RAIL_GRAPH else None

    def merge(self, path, vanilla, inputs, picks, older=(), companion=None):
        if companion is None or companion.final is None:
            return super().merge(path, vanilla, inputs, picks, older)
        try:
            final_ids = _edge_ids(companion.final)
            new_index = {}
            for i, gid in enumerate(final_ids):
                new_index.setdefault(gid, i)
            notes = []
            van2, gone = vanilla, {}
            if vanilla is not None:
                van2, ch = remap_routes(vanilla, _edge_ids(companion.vanilla), new_index, gone)
                if ch:
                    notes.append("vanilla's routes remapped onto the merged rail graph")
            ins2, remapped = [], {}
            for m, d in inputs:
                d2, ch = remap_routes(d, _edge_ids(companion.seen.get(m, companion.vanilla)), new_index, gone)
                if ch:
                    remapped[m] = d2
                    notes.append("mod %s: route edge ids remapped onto the merged rail graph" % m)
                ins2.append((m, d2))
        except CannotMerge:
            raise
        except Exception as e:  # noqa: BLE001
            raise CannotMerge("routes could not be remapped (%s: %s)" % (type(e).__name__, e))
        if not ins2:                                    # nobody ships routes.routec; only the rail graph changed
            if van2 is vanilla:
                return None
            _refuse_gone(van2, gone)
            return Merged(data=van2, notes=notes)
        if len(ins2) == 1:
            m, d2 = ins2[0]
            r = Merged(source=m) if m not in remapped else Merged(data=d2)
        else:
            r = super().merge(path, van2, ins2, picks, older if van2 is vanilla else ())
        if r.source is not None and r.source in remapped:
            r = Merged(data=remapped[r.source], conflicts=r.conflicts, notes=r.notes)
        if r.data is not None:
            _refuse_gone(r.data, gone)
            if gone:
                left = _items(decode_adf(r.data)[2][0]["Routes"])
                notes.append("%d road object(s) of vanilla's routes are gone from the merged rail graph; %d route(s) left"
                             % (len(gone), len(left)))
        r.notes = notes + r.notes
        return r


def install():
    register(RoutesAdapter())
    register(RoadGraphAdapter())
