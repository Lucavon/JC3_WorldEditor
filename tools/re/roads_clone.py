"""Clone the roads of one world cell to another (companion of terrain_clone.py). See docs/roads.md.

Usage: python roads_clone.py <roads.xml> <world.bin> <out_dir> <x0> <z0> <x1> <z1> <dx> <dz> [name] [--roadgraph <in.roadgraphc>]
  roads.xml : Gibbed `ConvertProperty -e` export of a vanilla region_*_roads.blo
  world.bin : the live locations/world.bin (patch_win64/game3)
  keeps CRoadObjects whose spline lies fully inside [x0,x1) x [z0,z1), shifts `world` by (dx, dz) and gives each a new
  object id (the originals' ids would clash whenever both locations are loaded)
Writes <out_dir>/<name>.xml (convert with ConvertProperty -i, pack into .nl with SmallPack),
<out_dir>/locations/world.bin with a new location entry `locations/world_locations/world_roads/<name>` (.nl), and with
--roadgraph <out_dir>/global/roadgraph.roadgraphc with the cloned roads' edges, nodes, samples and lookup entries appended
(dx and dz must then be multiples of the 256 m sample patch).
"""
import copy, math, os, re, struct, sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "adf"))
import propfile
from hash_names import hashlittle

H = lambda s: "%08X" % hashlittle(s)


def graph_id(a, b):
    """RTPC objectid (u32 a, u16 b) -> u64 SObjectID as stored in the road graph (verified on 415 roads)."""
    return (a & 0xFFFF) << 48 | (a >> 16) << 32 | b << 16


def clone_roads(text, x0, z0, x1, z1, dx, dz):
    root_open = re.match(r'(.*?<container[^>]*>\s*<object id="[0-9A-F]+">)', text, re.S).group(1)
    objs = re.findall(r'(\t\t<object id="[0-9A-F]+">.*?\t\t</object>\n)', text, re.S)
    keep, idmap, lo, hi = [], {}, [1e9] * 3, [-1e9] * 3
    for o in objs:
        if 'type="string">CRoadObject<' not in o:
            continue
        w = re.search(r'(<value id="6CA6D4B9" type="mat">)([^<]*)', o)
        s = re.search(r'<value id="4070CCC1" type="vec_float">([^<]*)', o)
        if not w or not s or not s.group(1):
            continue
        m = [float(v) for v in w.group(2).replace(" ", "").split(",")]
        p = [float(v) for v in s.group(1).split(",")]
        pts = [(m[12] + p[i], m[13] + p[i + 1], m[14] + p[i + 2]) for i in range(0, len(p), 4)]
        if not all(x0 <= X < x1 and z0 <= Z < z1 for X, _, Z in pts):
            continue
        m[12] += dx; m[14] += dz
        for X, Y, Z in pts:
            for i, v in enumerate((X + dx, Y, Z + dz)):
                lo[i] = min(lo[i], v); hi[i] = max(hi[i], v)
        mat = ", ".join(",".join("%.7g" % v for v in m[r * 4:r * 4 + 4]) for r in range(4))
        o = o.replace(w.group(0), w.group(1) + mat)
        oid = re.search(r'(<value id="CFFF8405" type="objectid">)(\d+),(\d+)<', o)
        a, b = int(oid.group(2)), int(oid.group(3))
        na = hashlittle("clone %d,%d %g,%g" % (a, b, dx, dz))
        idmap[graph_id(a, b)] = graph_id(na, b)
        o = o.replace(oid.group(0), "%s%d,%d<" % (oid.group(1), na, b))
        keep.append(o)
    xml = root_open + "\n" + "".join(keep) + "\t</object>\n</container>\n"
    return xml, idmap, lo, hi


def add_location(wbin, name, lo, hi, template="world_roads/region_02_roads", folder="locations/world_locations/world_roads/",
                 num_dynamic_rigid_objects=0):
    """Copy a vanilla location (`template` = end of its file path) in world.bin, recompute the derived fields
    (docs/roads.md) and add it as `folder + name` (.nl)."""
    root = propfile.Reader(open(wbin, "rb").read()).node()
    src = next(c for c in root["children"].values()
               if c["values"].get(H("file"), (0, ""))[1].endswith(template))
    e = copy.deepcopy(src)
    path = folder + name
    v = e["values"]
    v[H("file")] = (3, path)
    v[H("extensions")] = (3, ".nl")
    v["B37D021F"] = (5, hi)          # AABB max
    v["ABFB1DC7"] = (5, lo)          # AABB min
    r = math.dist(lo, hi) / 2
    v[H("world_pos")] = (5, [(a + b) / 2 for a, b in zip(lo, hi)])
    v[H("near_load_distance")] = (2, r + 500)
    v[H("far_load_distance")] = (2, r + 1000)
    v[H("num_dynamic_rigid_objects")] = (1, num_dynamic_rigid_objects)   # vanilla: CRigidObjects in the .blo
    root["children"][H(path)] = e
    print("world.bin entry", H(path), path, "near/far %.0f/%.0f" % (r + 500, r + 1000))
    return propfile.write_node(root)


def clone_graph(path, idmap, dx, dz):
    """Append the edges of the roads in idmap (old graph id -> new) to a road graph, translated by (dx, dz)."""
    import avadf
    from avadf import decode_instance, encode_instances
    from avadf.values import Struct, Array

    def struct_like(proto, **vals):
        s = Struct(proto.type, dict(proto), proto.raw)
        s.update(vals)
        return s

    adf = avadf.load(path)
    lib = adf.type_library()
    vals = [decode_instance(adf, i, lib) for i in adf.instances]
    g, ex = vals
    N, E, NE, EM, ER = g["Nodes"], g["Edges"], g["NodeEdges"], g["EdgeMap"], g["EdgeRegions"]
    S = g["EdgeSamples"]
    RI, LK = ex["RoadInfos"], ex["GameObjectToEdgeTable"]
    ps, pc = S["PatchSize"], S["PatchCount"]
    if dx % ps or dz % ps:
        raise SystemExit("dx/dz must be multiples of %d for the road graph" % ps)
    sx, sz = int(dx // ps), int(dz // ps)

    old_edges = [i for i, gid in enumerate(EM) if gid in idmap]
    emap = {o: len(E) + k for k, o in enumerate(old_edges)}
    nmap = {}
    for o in old_edges:
        for n in (E[o]["NodeA"], E[o]["NodeB"]):
            if n not in nmap:
                nmap[n] = len(N) + len(nmap)
    # regions: connected components of the new edges get fresh ids
    par = {n: n for n in nmap.values()}
    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]; x = par[x]
        return x
    for o in old_edges:
        par[find(nmap[E[o]["NodeA"]])] = find(nmap[E[o]["NodeB"]])
    roots = sorted({find(nmap[E[o]["NodeA"]]) for o in old_edges})
    base = max(ER) + 1
    region = {r: base + k for k, r in enumerate(roots)}

    new_edges = [struct_like(E[o], NodeA=nmap[E[o]["NodeA"]], NodeB=nmap[E[o]["NodeB"]]) for o in old_edges]
    incident = {n: [] for n in nmap.values()}
    for k, e in enumerate(new_edges):
        incident[e["NodeA"]].append(len(E) + k)
        incident[e["NodeB"]].append(len(E) + k)
    new_nodes, ne_tail = [], []
    off = len(NE)
    for old, new in sorted(nmap.items(), key=lambda kv: kv[1]):
        p = N[old]["Position"]
        pos = Array(p.type, [p[0] + dx, p[1], p[2] + dz]) if isinstance(p, Array) else [p[0] + dx, p[1], p[2] + dz]
        new_nodes.append(struct_like(N[old], Position=pos, EdgesOffset=off, EdgesCount=len(incident[new])))
        ne_tail += incident[new]; off += len(incident[new])
    if off > 0xFFFF or len(N) + len(new_nodes) > 0xFFFF or len(E) + len(new_edges) > 0xFFFF:
        raise SystemExit("road graph exceeds u16 indices")

    def shifted(arr, n):
        out = list(arr)
        for k in range(0, len(out) - 2, n):
            out[k] += dx; out[k + 2] += dz
        return Array(arr.type, out) if isinstance(arr, Array) else out

    new_infos = []
    for o in old_edges:
        r = RI[o]
        new_infos.append(struct_like(r, SplinePoints=shifted(r["SplinePoints"], 4), AABBMin=shifted(r["AABBMin"], 3),
                                     AABBMax=shifted(r["AABBMax"], 3), GameObjectID=idmap[EM[o]]))

    def extend(arr, items):
        if arr.data is not None:
            arr.data = bytes(arr.data) + bytes(items)
        else:
            arr.extend(items)

    N.extend(new_nodes); E.extend(new_edges); extend(NE, ne_tail)
    extend(EM, [idmap[EM[o]] for o in old_edges])
    extend(ER, [region[find(nmap[E[o]["NodeA"]])] for o in old_edges])
    RI.extend(new_infos)
    pairs = sorted(list(zip(LK["GameObjectIDs"], LK["EdgeIds"])) + [(idmap[EM[o]], emap[o]) for o in old_edges])
    ids, eids = LK["GameObjectIDs"], LK["EdgeIds"]
    for arr, col in ((ids, [p[0] for p in pairs]), (eids, [p[1] for p in pairs])):
        if arr.data is not None:
            raise SystemExit("unexpected byte array in lookup table")
        arr[:] = col

    # samples: same in-patch offsets, patch index shifted by (sx, sz)
    smp, po = S["Samples"], S["PatchOffsets"]
    bounds = list(po) + [len(smp)]
    per_patch = [list(smp[bounds[p]:bounds[p + 1]]) for p in range(pc * pc)]
    added = 0
    for p in range(pc * pc):
        for s in smp[bounds[p]:bounds[p + 1]]:
            if s["EdgeId"] in emap:
                px, pz = p % pc + sx, p // pc + sz
                if not (0 <= px < pc and 0 <= pz < pc):
                    continue
                per_patch[pz * pc + px].append(struct_like(s, EdgeId=emap[s["EdgeId"]]))
                added += 1
    flat, offs = [], []
    for lst in per_patch:
        offs.append(len(flat)); flat += lst
    smp[:] = flat
    po[:] = offs
    encode_instances(adf, vals, lib)
    print("road graph: +%d edges, +%d nodes, +%d samples, regions %d..%d" % (
        len(new_edges), len(new_nodes), added, base, base + len(roots) - 1))
    return adf


def main():
    args = [a for a in sys.argv[1:]]
    rg = None
    if "--roadgraph" in args:
        i = args.index("--roadgraph"); rg = args[i + 1]; del args[i:i + 2]
    xml, wbin, out, x0, z0, x1, z1, dx, dz = args[:9]
    x0, z0, x1, z1, dx, dz = map(float, (x0, z0, x1, z1, dx, dz))
    name = args[9] if len(args) > 9 else "clone_roads"
    new_xml, idmap, lo, hi = clone_roads(open(xml, encoding="utf-8-sig").read(), x0, z0, x1, z1, dx, dz)
    os.makedirs(os.path.join(out, "locations"), exist_ok=True)
    with open(os.path.join(out, name + ".xml"), "w", encoding="utf-8") as f:
        f.write(new_xml)
    print("roads kept:", len(idmap), "AABB", [round(v) for v in lo], [round(v) for v in hi])
    open(os.path.join(out, "locations", "world.bin"), "wb").write(add_location(wbin, name, lo, hi))
    if rg:
        adf = clone_graph(rg, idmap, dx, dz)
        os.makedirs(os.path.join(out, "global"), exist_ok=True)
        adf.save(os.path.join(out, "global", "roadgraph.roadgraphc"))


if __name__ == "__main__":
    main()
