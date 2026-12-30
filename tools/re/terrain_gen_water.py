"""Inland water (T3): lakes, ponds and stepped rivers as CWaterBox objects in a global location of our own.

Usage (from workspace/):
  python tools/re/terrain_gen_water.py boxes <spec.json> <out_root> [--heightmap BAKED.npy --cell CX,CZ]
spec.json: {"location": "global/jc3mod_water", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
            "boxes":  [{"name", "id_tag", "center": [x, surface_y, z], "size": [sx, sz], "depth": m}, ...],
            "rivers": [{"name", "id_tag", "points": [[x, surface_y, z], ...], "width": m, "depth": m}, ...]}
Writes <out_root>/<location>.bl + .bl.toc (bare SARC with <location>.blo: one CWaterBox per box, nodes copied from vanilla's
global/lakes.blo) and <out_root>/<index> with one global row for the location (copied from vanilla's global/lakes row, which
the index loads like the region locations). --heightmap: warn where a box's rim ground lies below its water surface (the
water would end in mid-air) or the whole box lies under the ground.

What a water box is (traced, docs/terrain.md "Water areas"): CWaterBox::SetProperties (0x1409b9f40) reads only `world`;
SetTransform (0x1409b9ff0) makes the AABB = translation +- 0.5 * |row k| (DAT_1422fe254 = 0.5) and m_SurfaceLevel = its top
(translation.y + 0.5 * |row 1|), then NWater::WaterBoxAdd. The renderer (NWater::DrawWaterBoxSurface 0x140368c70) draws the
same AABB (diagonal scale + translation), and the water queries (NWater::GetWaterBoxUnderOrContaining 0x140354ce0: first box
in the list whose X/Z range holds the point and whose bottom is below it; WaterBoxGetWaterLevel = its surface) use it for
swimming, buoyancy, bullets, spawns and AI heights. So a box is axis-aligned whatever the matrix rotation (vanilla's yawed
boxes only contribute their row lengths): we write pure scale + translation. A point above the surface inside the X/Z range
still "has" that water level (the test is bottom <= y), which is how vanilla's 213 m tall boxes work.

Rivers: no sloped water exists, so a river is cut into pieces no longer than twice its width along the polyline; each piece is
the axis-aligned box round its water rectangle (the piece +- width / 2 across it), its surface the lower of the piece's end
heights (so a flat step never stands above the channel downstream): flat steps down the valley (a diagonal river's boxes overlap at the corners; the first box in the list wins there, so
boxes are listed upstream first). The ground check of a river samples its banks (+- width / 2 across the centre line), not the
box ends that continue into the next piece. Every box is scanned linearly per water query (vanilla has 23), hence MAX_BOXES.
"""
import json
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rtpc  # noqa: E402
import worldlayout  # noqa: E402
from asset_catalog import hashlittle as H  # noqa: E402

SEA = 1024.0
MAX_BOXES = 128                 # per project; vanilla ships 23 (21 global/lakes + 2 DLC), every query walks the whole list
SIZE = (1.0, 8192.0)            # m per side (vanilla 134 .. 2,333)
DEPTH = (0.5, 1000.0)           # m from the surface to the box bottom (vanilla 1 .. 274)
Y_RANGE = (-128.0, 4224.0)      # world Y the terrain format covers
SAME_LEVEL, JOIN = 0.05, 0.5    # m: boxes this close in height and side by side are one lake (the editor's WaterCheck)
CLASS, NAME, NAME_HASH, WORLD, OID, TAGS = (H(s) for s in (b"_class", b"name", b"name_hash", b"world", b"_object_id", b"tags"))


class WaterError(Exception):
    pass


def object_id(tag):
    return H(tag.encode()), H((tag + "#b").encode()) & 0xFFFF


def i32(v):
    return struct.pack("<i", struct.unpack("<i", struct.pack("<I", v & 0xFFFFFFFF))[0])


def box_matrix(cx, surface, cz, sx, sz, depth):
    """CWaterBox world matrix: scale = the box size, translation = its centre (surface - depth / 2)."""
    return [sx, 0.0, 0.0, 0.0, 0.0, depth, 0.0, 0.0, 0.0, 0.0, sz, 0.0, cx, surface - depth / 2, cz, 1.0]


def check_box(b):
    nm = b.get("name", "?")
    sx, sz = (float(v) for v in b["size"])
    d = float(b["depth"])
    cx, y, cz = (float(v) for v in b["center"])
    if not (SIZE[0] <= sx <= SIZE[1] and SIZE[0] <= sz <= SIZE[1]):
        raise WaterError("water %s: size %s: each side %g..%g m" % (nm, b["size"], *SIZE))
    if not DEPTH[0] <= d <= DEPTH[1]:
        raise WaterError("water %s: depth %g: %g..%g m from the surface to the box bottom (deeper than the lake bed: below the "
                         "bottom the point is out of the water)" % (nm, d, *DEPTH))
    if not (Y_RANGE[0] + d <= y <= Y_RANGE[1]):
        raise WaterError("water %s: surface Y %g (sea level 1024): the box must lie in world Y %g..%g" % (nm, y, *Y_RANGE))
    wx0, wz0, wx1, wz1 = worldlayout.world_box()                 # W0a: the project's world (vanilla: +-16384)
    if cx - sx / 2 < wx0 - 1e-6 or cx + sx / 2 > wx1 + 1e-6 or cz - sz / 2 < wz0 - 1e-6 or cz + sz / 2 > wz1 + 1e-6:
        raise WaterError("water %s: the box leaves the %d m world" % (nm, worldlayout.SIZE) if worldlayout.SIZE != 32768
                         else "water %s: the box leaves the 32 km world" % nm)
    return cx, y, cz, sx, sz, d


def river_boxes(r, banks=None):
    """Boxes [(name, tag, cx, surface, cz, sx, sz, depth)] of a river: pieces <= 2 x width along the polyline. banks: a dict
    filled with {box name: [(x, z), ...]} bank points (for the ground check)."""
    pts = [tuple(float(v) for v in p) for p in r["points"]]
    if len(pts) < 2:
        raise WaterError("river %s: needs at least 2 points" % r.get("name", "?"))
    w, d = float(r["width"]), float(r["depth"])
    out = []
    k = 0
    for (x0, y0, z0), (x1, y1, z1) in zip(pts, pts[1:]):
        L = math.hypot(x1 - x0, z1 - z0)
        if L == 0:
            continue
        nx_, nz_ = -(z1 - z0) / L * w / 2, (x1 - x0) / L * w / 2         # half-width across the piece
        n = max(1, math.ceil(L / (2 * w)))
        for i in range(n):
            a, c = i / n, (i + 1) / n
            ax, az, ay = x0 + (x1 - x0) * a, z0 + (z1 - z0) * a, y0 + (y1 - y0) * a
            bx, bz, by = x0 + (x1 - x0) * c, z0 + (z1 - z0) * c, y0 + (y1 - y0) * c
            cx_ = [ax + nx_, ax - nx_, bx + nx_, bx - nx_]
            cz_ = [az + nz_, az - nz_, bz + nz_, bz - nz_]
            nm = "%s_%03d" % (r["name"], k)
            out.append((nm, "%s/%d" % (r["id_tag"], k), (min(cx_) + max(cx_)) / 2, min(ay, by), (min(cz_) + max(cz_)) / 2,
                        max(max(cx_) - min(cx_), 1.0), max(max(cz_) - min(cz_), 1.0), d))
            if banks is not None:
                t = [j / 8 for j in range(9)]
                banks[nm] = [(ax + (bx - ax) * u + sg * nx_, az + (bz - az) * u + sg * nz_) for u in t for sg in (1, -1)]
            k += 1
    return out


def all_boxes(spec, banks=None):
    out = []
    for b in spec.get("boxes", []):
        cx, y, cz, sx, sz, d = check_box(b)
        out.append((b["name"], b["id_tag"], cx, y, cz, sx, sz, d))
    for r in spec.get("rivers", []):
        if not 1.0 <= float(r["width"]) <= 512.0:
            raise WaterError("river %s: width %g: 1..512 m" % (r.get("name", "?"), r["width"]))
        for nm, tag, cx, y, cz, sx, sz, d in river_boxes(r, banks):
            check_box({"name": nm, "center": [cx, y, cz], "size": [sx, sz], "depth": d})
            out.append((nm, tag, cx, y, cz, sx, sz, d))
    if len(out) > MAX_BOXES:
        raise WaterError("%d water boxes: at most %d per project (every water query of the game walks the whole list; vanilla "
                         "has 23). Use fewer, larger lakes or a wider river step" % (len(out), MAX_BOXES))
    names = [b[0] for b in out]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise WaterError("water box names must be unique: %s" % ", ".join(dup))
    return out


def goes_on(rim, box, boxes):
    """Which rim points of `box` (z0, z1, x0, x1 edge, as ground_warnings takes them) have a joined box just outside: the water goes on there."""
    import numpy as np
    _, _, cx, y, cz, sx, sz, _ = box
    r = 0.01
    px = np.where(rim[:, 0] <= cx - sx / 2, -JOIN, np.where(rim[:, 0] >= cx + sx / 2, JOIN, 0.0))
    pz = np.where(rim[:, 1] <= cz - sz / 2, -JOIN, np.where(rim[:, 1] >= cz + sz / 2, JOIN, 0.0))
    out = np.zeros(len(rim), bool)
    for b in boxes:
        if b is box or abs(b[3] - y) > SAME_LEVEL:
            continue
        in_x = lambda x: abs(x - b[2]) <= b[5] / 2 + r
        in_z = lambda z: abs(z - b[4]) <= b[6] / 2 + r
        out |= (px != 0) & in_x(rim[:, 0] + px) & in_z(rim[:, 1]) | (pz != 0) & in_x(rim[:, 0]) & in_z(rim[:, 1] + pz)
    return out


def ground_warnings(boxes, heightmap, cell, banks=None):
    """Warnings from the layer's baked heightmap: rim ground below the surface, or the whole box under the ground. Where a box joined to it
    (touching, at the same level) goes on, the water does not end: a lake made of several boxes."""
    import numpy as np
    import terrain_gen
    Hf = terrain_gen.heightfield(cell[0], cell[1], heightmap=heightmap)
    out = []
    for box in boxes:
        nm, _, cx, y, cz, sx, sz, d = box
        x0, x1, z0, z1 = cx - sx / 2, cx + sx / 2, cz - sz / 2, cz + sz / 2
        if x1 < Hf.x0 or x0 > Hf.x0 + Hf.w or z1 < Hf.z0 or z0 > Hf.z0 + Hf.d:
            continue
        t = np.linspace(0, 1, 65)
        rim = np.asarray(banks[nm]) if banks and nm in banks else np.concatenate([np.stack([x0 + (x1 - x0) * t, np.full_like(t, z0)], -1), np.stack([x0 + (x1 - x0) * t, np.full_like(t, z1)], -1),
                              np.stack([np.full_like(t, x0), z0 + (z1 - z0) * t], -1), np.stack([np.full_like(t, x1), z0 + (z1 - z0) * t], -1)])
        g = Hf(rim[:, 0], rim[:, 1])
        ends = ~goes_on(rim, box, () if banks and nm in banks else boxes)
        low = float(((g < y) & ends).mean())
        if low > 0.02:
            what = "banks are" if banks and nm in banks else "rim is"
            out.append("%s: %.0f %% of its %s ground below the water surface %.1f m (lowest %.1f m): the water ends in mid-air "
                       "there; dig the basin wider or lower the surface" % (nm, 100 * low, what, y - SEA, float(g[ends].min()) - SEA))
        X, Z = np.meshgrid(np.linspace(x0, x1, 17), np.linspace(z0, z1, 17))
        if (Hf(X, Z) >= y).all():
            out.append("%s: the ground is above the water surface everywhere in the box (nothing to see; a buried box still makes "
                       "everything inside it count as under water below %.1f m)" % (nm, y - SEA))
        if (Hf(X, Z) < y - d).any():
            out.append("%s: the lake bed drops below the box bottom (%.1f m): deeper water there is not water to the game" % (nm, y - d - SEA))
    return out


def write(spec, out_root, heightmap=None, cell=None):
    from asset_closure import Store
    from location_clone import DB
    banks = {}
    boxes = all_boxes(spec, banks)
    st = Store(DB)
    _, _, data = st.read("global/lakes.blo")
    src = rtpc.parse(data)
    tpl = next(c for c in src.children if c.get(CLASS) == b"CWaterBox")
    nodes = []
    for nm, tag, cx, y, cz, sx, sz, d in boxes:
        props = []
        for h, t, v in tpl.props:
            if h == WORLD:
                v = struct.pack("<16f", *box_matrix(cx, y, cz, sx, sz, d))
            elif h == NAME:
                v = nm.encode()
            elif h == NAME_HASH:
                v = i32(H(nm.encode()))
            elif h == OID:
                a, b_ = object_id(tag)
                v = struct.pack("<II", a, b_)
            props.append((h, t, v))
        nodes.append(rtpc.Node(tpl.name, props, list(tpl.children)))
    loc = spec["location"]
    root = rtpc.Node(src.name, list(src.props), nodes)
    blo = rtpc.build(root)
    back = rtpc.parse(blo)
    assert len(back.children) == len(boxes)
    for n, (nm, _, cx, y, cz, sx, sz, d) in zip(back.children, boxes):
        m = struct.unpack("<16f", n.get(WORLD))
        # the engine's own reading (SetTransform): AABB = t +- 0.5 |row|, surface = top
        assert abs(m[13] + 0.5 * m[5] - y) < 1e-2 and abs(m[0] - sx) < 1e-2 and abs(m[10] - sz) < 1e-2, nm
    from asset_test import sarc_write
    from landmark import toc_write
    bl = sarc_write([(loc + ".blo", blo, None)])
    off = bl.index(blo)
    dst = os.path.join(out_root, loc + ".bl")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "wb").write(bl)
    open(dst + ".toc", "wb").write(toc_write([(loc + ".blo", off, len(blo))]))
    for nm, _, cx, y, cz, sx, sz, d in boxes:
        print("%s: box %.0f x %.0f m at (%.0f, %.0f), surface %.2f m above sea, bottom %.1f m" % (nm, sx, sz, cx, cz, y - SEA, y - d - SEA))
    print("%s: %s.blo, %d CWaterBox + .toc" % (dst, loc, len(boxes)))
    index(out_root, spec)
    if heightmap:
        for w in ground_warnings(boxes, heightmap, cell, banks):
            print("warning: water " + w)
    print("WATER OK")


def index(out_root, spec):
    import copy
    import propfile
    import location_clone as lc
    rel = spec["index"]
    world = propfile.Reader(open(lc.WORLD_BIN, "rb").read()).node()
    fh = "%08X" % H(b"file")
    src = next(c for c in world["children"].values() if c["values"].get(fh, (0, ""))[1] == "global/lakes")
    e = copy.deepcopy(src)
    e["values"][fh] = (3, spec["location"])
    idx = {"values": {}, "children": {"%08X" % H(spec["location"].encode()): e}}
    dst = os.path.join(out_root, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "wb").write(propfile.write_node(idx))
    print("%s: global row for %s (copied from vanilla global/lakes)" % (dst, spec["location"]))


def main(argv):
    if len(argv) < 3 or argv[0] != "boxes":
        sys.exit(__doc__)
    hm = argv[argv.index("--heightmap") + 1] if "--heightmap" in argv else None
    cell = tuple(int(v) for v in argv[argv.index("--cell") + 1].split(",")) if "--cell" in argv else None
    try:
        write(json.load(open(argv[1])), argv[2], hm, cell)
    except WaterError as e:
        sys.exit("ERROR " + e.args[0])


if __name__ == "__main__":
    main(sys.argv[1:])
