"""Generate AI navmesh tiles (ai/tiles/X_Z.navmeshc) for a generated island (docs/navmesh.md "Generator").

Per 512 m tile the island touches: a regular grid (--step m) of terrain triangles with Y = the generator's H(x, z), clipped
at the water line (Y >= 1023.5, like vanilla) and dropped where steeper than --max-slope. Faces are wound and connected like
vanilla (clockwise in X/Z, opposite edge/face links, EDGE_ORIGINAL, face/edge data 0), grouped into clusters of about
--cluster x --cluster quads for the cluster graph, indexed by a Codec3Axis6 face tree, and written with navmesh.build (the
writer that rebuilds all 1,366 vanilla tiles byte for byte). Tile borders sit exactly on the 512 m lines with the same
vertices on both sides, so CNavMeshStreamer's runtime edge matching (hkaiStreamingUtils::findEdgeOverlaps) can join them.
Vanilla tiles inside the cell (ships/structures at sea: 10_33, 10_34, 11_33, 11_34, 12_36, 13_32 for cell 1,4) are merged in
unchanged unless --no-vanilla, since a dropzone tile replaces the vanilla file.

Usage: python tools/re/navmesh_gen.py build <out_dir> <cell_x> <cell_z> [--step 8] [--cluster 3] [--max-slope 45]
                                         [--vanilla extracted/navmesh_all | --no-vanilla] [--seed 1] [--heightmap F --hm-range LO,HI]
                                         [--sites sites.json]   (cut building footprints out: terrain_sites.py "building")
                                         [--cutouts a.json,b.json] (cut prop footprints out: objects_place.py *_cutouts.json)
                                         [--jobs N] (processes for the tiles; 0 = all cores)
                                         [--floor Y] (lowest walkable world Y, default 1023.5 = 0.5 m under the sea; higher = no wading)
                                         [--cliffs FILE] (T6c folds, terrain_carve.py: drop the triangles a fold buries under rock)
                                         [--sculpt3d FILE] (S3D, terrain_sculpt3d.py: the navmesh follows a 3D sculpt: bore floors, fill tops)
       python tools/re/navmesh_gen.py cuttest [N]   (footprint cutter vs an independent area computation)
       python tools/re/navmesh_gen.py shift <out_dir> <cell_x> <cell_z> --heightmap BAKED.npy [--vanilla DIR] [--view DIR]
           (vanilla-land edit, T2: the vanilla tiles the edit reaches with their vertices moved by the diff; shift();
           --view: a merge view folder whose ai/tiles win over the vanilla ones, B1d terrain.base "world")
       The extent of a baked heightmap (several cells, terrain_gen.extent_spec) decides which tiles build / shift cover.
       python tools/re/navmesh_gen.py check <dir> [more dirs...] [--jobs N] [--origin X,Z] [--sample [RATE]] [--sample-seed S]   (structure + border matching; also runs on
           vanilla tiles; the tile grid's origin is the world layout's maps origin unless --origin; N processes, 0 = all cores;
           --sample: RATE (default 0.05) of the tiles checked in full, their neighbours read for the border matching; the run prints its seed)
       python tools/re/navmesh_gen.py renumber <src_dir> <dst_dir> <dx> <dz>   (B2c: the same tiles under names shifted by dx, dz: the old
           square's tiles inside the Europe grid; names and uids only, the geometry stays)
       Output: <out_dir>/ai/tiles/X_Z.navmeshc (copy the ai folder into ..\\dropzone)
"""
import math
import os
import struct
import sys
from collections import defaultdict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import navmesh as N  # noqa: E402
import pools  # noqa: E402  (OP-5: pools that fail instead of hanging, sized by free memory)
import worldlayout  # noqa: E402

WORKER_GB = 0.4                 # a pool worker's peak (OP-5's memory limit for --jobs 0; it holds the heightfield through a memory map)
from terrain_physics import decode_child, _nibble_lo, _nibble_hi  # noqa: E402

CUT_MARGIN = 0.5    # m added round a building footprint before cutting it out of the navmesh
WATER = 1023.5      # vanilla navmesh floor: 408 of 1,366 tiles have min vertex Y exactly 1023.5 (sea level 1024)
NONE = 0xFFFFFFFF

f32 = lambda v: struct.unpack("<f", struct.pack("<f", v))[0]  # noqa: E731


# ---------------------------------------------------------------- face tree (hkcdStaticTree, Codec3Axis6)

def build_face_tree(boxes, domain):
    """Median-split BVH over face boxes (leaf key = face index), depth first, left child next. Domain = exact vertex bounds
    (vanilla); child boxes quantised conservatively against the parent's decoded box. Returns the node bytes."""
    order = []

    def build(keys):
        me = len(order)
        order.append(None)
        if len(keys) == 1:
            order[me] = (boxes[keys[0]], keys[0], 0)
            return
        cen = {k: [(boxes[k][0][a] + boxes[k][1][a]) / 2 for a in range(3)] for k in keys}
        axis = max(range(3), key=lambda a: max(c[a] for c in cen.values()) - min(c[a] for c in cen.values()))
        keys = sorted(keys, key=lambda k: cen[k][axis])
        half = len(keys) // 2
        lo = [min(boxes[k][0][a] for k in keys) for a in range(3)]
        hi = [max(boxes[k][1][a] for k in keys) for a in range(3)]
        order[me] = ((lo, hi), None, half)
        build(keys[:half])
        build(keys[half:])

    sys.setrecursionlimit(max(20000, sys.getrecursionlimit()))
    build(list(range(len(boxes))))
    nodes = bytearray(6 * len(order))

    def enc(i, parent):
        box, key, left = order[i]
        xyz = []
        for a in range(3):
            ext = parent[1][a] - parent[0][a]
            xyz.append(_nibble_lo(parent[0][a], ext, box[0][a]) << 4 | _nibble_hi(parent[1][a], ext, box[1][a]))
        if key is None:
            struct.pack_into("<4BH", nodes, i * 6, *xyz, 0x80 | left >> 16, left & 0xFFFF)
            dec = decode_child(parent, xyz)
            enc(i + 1, dec)
            enc(i + 2 * left, dec)
        else:
            struct.pack_into("<4BH", nodes, i * 6, *xyz, key >> 16, key & 0xFFFF)

    enc(0, (list(domain[0]), list(domain[1])))
    return bytes(nodes)


def walk_tree(nodes, domain):
    """[(node, (lo, hi), is_leaf, value)] of a face tree (decoder for check)."""
    out = []

    def rec(i, parent):
        x, y, z, hi, lo = struct.unpack_from("<4BH", nodes, i * 6)
        box = decode_child(parent, (x, y, z))
        if hi & 0x80:
            r = lo | (hi & 0x7F) << 16
            out.append((i, box, False, r))
            rec(i + 1, box)
            rec(i + 2 * r, box)
        else:
            out.append((i, box, True, lo | hi << 16))
    sys.setrecursionlimit(max(20000, sys.getrecursionlimit()))
    rec(0, (list(domain[0]), list(domain[1])))
    return out


# ---------------------------------------------------------------- mesh -> tile

def polygon_area_xz(pts):
    """Shoelace sum(x_i z_i+1 - x_i+1 z_i) / 2: negative for vanilla faces (all 9.87 M)."""
    return sum(pts[k][0] * pts[(k + 1) % len(pts)][2] - pts[(k + 1) % len(pts)][0] * pts[k][2] for k in range(len(pts))) / 2


def rect_corners(r):
    """Oriented rectangle (cx, cz, yaw degrees from +X towards +Z, length, width) -> 4 corners (x, z), counter-clockwise
    in (x, z)."""
    cx, cz, yaw, L, W = r
    a = math.radians(yaw)
    u, v = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    return [(cx + su * L / 2 * u[0] + sv * W / 2 * v[0], cz + su * L / 2 * u[1] + sv * W / 2 * v[1])
            for su, sv in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def _inside(c, p, eps=1e-9):
    """p strictly inside the convex counter-clockwise polygon c."""
    return all((c[(k + 1) % 4][0] - c[k][0]) * (p[1] - c[k][1]) - (c[(k + 1) % 4][1] - c[k][1]) * (p[0] - c[k][0]) > eps
               for k in range(4))


# ---------------------------------------------------------------- merged footprints (2026-11-06)
# Footprints that overlap or share an edge segment (Ctrl+D duplicates in a row: the same z, their 0.5 m margins overlapping) cannot be
# cut one after another: the second one's edge runs through the first one's corners and the cutter refuses. They are cut as ONE
# outline, the outer boundary of their union, by the cutter itself (crates/nav/src/polys.rs: a rectangle's walk over any simple polygon).
# Nothing moves: a prop keeps its place, and so does its hole.

class Outline(list):
    """Corners (x, z), counter-clockwise, of footprints merged into one cut (merge_cuts): a simple polygon. `centre` is a point inside
    it (the centre of the group's first rectangle), for the kernel's centre split of an outline lying wholly inside one triangle."""

    def __init__(self, corners, centre):
        super().__init__(corners)
        self.centre = centre

    def __reduce__(self):                          # pickled into the pool workers with its centre
        return (Outline, (list(self), self.centre))


TOUCH = 1e-6        # m: footprints whose closed rectangles share more than a point of this size are merged (cut_groups)


def _clip_closed(poly, conv):
    """Convex ccw `poly` clipped to the closed convex ccw polygon `conv` (Sutherland-Hodgman; points on an edge count as inside)."""
    out = list(poly)
    for k in range(len(conv)):
        a, b = conv[k], conv[(k + 1) % len(conv)]
        side = [(b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) for p in out]
        src, out = out, []
        for i in range(len(src)):
            p, q, sp, sq = src[i], src[(i + 1) % len(src)], side[i], side[(i + 1) % len(src)]
            if sp >= -1e-9:
                out.append(p)
            if (sp >= -1e-9) != (sq >= -1e-9):
                t = sp / (sp - sq)
                out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
        if not out:
            return []
    return out


def _touch(ra, rb):
    """Do the closed rectangles ra, rb overlap or share an edge segment (not just a corner)?"""
    pts = _clip_closed(ra, rb)
    return any(math.hypot(p[0] - q[0], p[1] - q[1]) > TOUCH for p in pts for q in pts)


def cut_groups(cuts):
    """Footprint indices in groups of connected touching footprints (_touch), each ascending, ordered by their first index; a footprint
    alone is a group of one."""
    rects = [rect_corners(c) for c in cuts]
    box = [(min(p[0] for p in c), min(p[1] for p in c), max(p[0] for p in c), max(p[1] for p in c)) for c in rects]
    parent = list(range(len(cuts)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    order = sorted(range(len(cuts)), key=lambda i: box[i][0])
    for n, i in enumerate(order):                  # sweep on x: only boxes that reach each other are tested
        for j in order[n + 1:]:
            if box[j][0] > box[i][2] + TOUCH:
                break
            if box[j][1] <= box[i][3] + TOUCH and box[i][1] <= box[j][3] + TOUCH and root(i) != root(j) and _touch(rects[i], rects[j]):
                ri, rj = root(i), root(j)
                parent[max(ri, rj)] = min(ri, rj)
    groups = {}
    for i in range(len(cuts)):
        groups.setdefault(root(i), []).append(i)
    return sorted(groups.values())


def merge_cuts(cuts, groups=None):
    """(shapes, groups): `cuts` with every group of more than one footprint replaced by its Outline at the group's first index and None
    at the others (terrain_polys skips them); a footprint alone keeps its tuple, so its cut is the same as ever."""
    if groups is None:
        groups = cut_groups(cuts)
    out = list(cuts)
    for g in groups:
        if len(g) < 2:
            continue
        rs = [rect_corners(cuts[i]) for i in g]
        out[g[0]] = Outline(_union_outline(rs), (sum(p[0] for p in rs[0]) / 4, sum(p[1] for p in rs[0]) / 4))
        for i in g[1:]:
            out[i] = None
    return out, groups


def _on_edge(c, p, d):
    """Where p lies for the convex ccw polygon c: "in" (inside, off the boundary), "out", or on an edge: "same" / "opposite" (that edge
    runs the same way as direction d or against it). Distances to the edges' lines decide, with 1e-7 m slack."""
    on = None
    for k in range(len(c)):
        a, b = c[k], c[(k + 1) % len(c)]
        ex, ez = b[0] - a[0], b[1] - a[1]
        dist = (ex * (p[1] - a[1]) - ez * (p[0] - a[0])) / math.hypot(ex, ez)
        if dist < -1e-7:
            return "out"
        if dist <= 1e-7:
            on = "same" if ex * d[0] + ez * d[1] > 0 else "opposite"
    return on or "in"


def _union_outline(rects):
    """Outer boundary (ccw, straight-through corners dropped) of the union of the convex ccw polygons `rects`, one connected group.
    Every edge is split where another polygon's edge meets it (crossings, and the ends of collinear overlaps); a piece stays when
    its midpoint is outside every other polygon, or on an edge of one running the same way and the piece's polygon comes first (a
    shared edge is kept once; one running the other way is an inner seam). The pieces are linked into loops; holes (an area closed
    in by the group) are dropped: they are filled, the props wall them in anyway."""
    pieces = []
    for i, ri in enumerate(rects):
        for k in range(len(ri)):
            a, b = ri[k], ri[(k + 1) % len(ri)]
            dx, dz = b[0] - a[0], b[1] - a[1]
            ln = math.hypot(dx, dz)
            ts = {0.0, 1.0}
            for j, rj in enumerate(rects):
                if j == i:
                    continue
                for m in range(len(rj)):
                    c, d = rj[m], rj[(m + 1) % len(rj)]
                    ex, ez = d[0] - c[0], d[1] - c[1]
                    den = dx * ez - dz * ex
                    if abs(den) > 1e-12 * ln * math.hypot(ex, ez):
                        t = ((c[0] - a[0]) * ez - (c[1] - a[1]) * ex) / den
                        s = ((c[0] - a[0]) * dz - (c[1] - a[1]) * dx) / den
                        if -1e-9 <= s <= 1 + 1e-9 and 0 < t < 1:
                            ts.add(t)
                    else:                          # parallel: the ends of a collinear overlap are split points
                        for p in (c, d):
                            if abs((p[0] - a[0]) * dz - (p[1] - a[1]) * dx) <= 1e-7 * ln:
                                t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dz) / (ln * ln)
                                if 0 < t < 1:
                                    ts.add(t)
            ts = sorted(ts)
            for t0, t1 in zip(ts, ts[1:]):
                if (t1 - t0) * ln < 1e-7:
                    continue
                tm = (t0 + t1) / 2
                mid = (a[0] + tm * dx, a[1] + tm * dz)
                keep = True
                for j, rj in enumerate(rects):
                    if j == i:
                        continue
                    w = _on_edge(rj, mid, (dx, dz))
                    if w == "in" or w == "opposite" or (w == "same" and j < i):
                        keep = False
                        break
                if keep:
                    pieces.append(((a[0] + t0 * dx, a[1] + t0 * dz), (a[0] + t1 * dx, a[1] + t1 * dz)))

    def key(p):                                    # an end computed on two edges: equal to ~1e-12 m
        return (round(p[0] * 1e6), round(p[1] * 1e6))
    by_start = {}
    for n, (s, _) in enumerate(pieces):
        by_start.setdefault(key(s), []).append(n)
    used, loops = set(), []
    for n0 in range(len(pieces)):
        if n0 in used:
            continue
        loop, n = [], n0
        while n is not None and n not in used:
            used.add(n)
            loop.append(pieces[n][0])
            nxt = [m for m in by_start.get(key(pieces[n][1]), []) if m not in used]
            n = nxt[0] if nxt else None
        loops.append(loop)

    def area(lp):
        return sum(lp[i][0] * lp[(i + 1) % len(lp)][1] - lp[(i + 1) % len(lp)][0] * lp[i][1] for i in range(len(lp))) / 2
    outer = max(loops, key=area)
    assert area(outer) > 0, "merged footprints: no outer boundary"
    changed = True
    while changed and len(outer) > 3:              # drop corners the boundary runs straight through
        changed = False
        for i in range(len(outer)):
            p, q, r = outer[i - 1], outer[i], outer[(i + 1) % len(outer)]
            u, v = (q[0] - p[0], q[1] - p[1]), (r[0] - q[0], r[1] - q[1])
            if abs(u[0] * v[1] - u[1] * v[0]) <= 1e-9 * math.hypot(*u) * math.hypot(*v) and u[0] * v[0] + u[1] * v[1] > 0:
                del outer[i]
                changed = True
                break
    return outer


NUDGE = 0.001       # m: settle_cuts moves a footprint (a merged group as one) by this on x (and half of it on z) per try


def settle_cuts(H, cuts, origin, step, max_slope, floor, tries=8, groups=None):
    """Footprints `cuts` (rect_corners' tuples) that terrain_polys can cut on every triangle, and the indices of those it moved.
    A rectangle whose edge runs exactly through a grid vertex gives subtract_rect an odd number of crossings, and it refuses the
    tile (first seen 2026-11-06 on Europe's capitals: a building edge on the 8 m lattice). The cutter's own triangles are tested
    here (lattice from `origin`, the same floor and slope test, every rectangle hitting the triangle in ascending order, as in
    terrain_polys); the rectangles of a failing triangle move by NUDGE on x and NUDGE / 2 on z, up to `tries` times. Python and Rust both cut
    the returned list, and a footprint that cuts cleanly keeps its exact values, so other projects keep their bytes.
    Footprints that overlap or share an edge are cut as one outline (merge_cuts; `groups` = cut_groups(cuts), computed here when
    None): the outline is what is tested, and a failing group moves as a whole, so its members keep their places to each other.
    (Cliff folds are not applied: a buried triangle is tested too, which can only move a footprint, never miss one.) The cutter's test on the
    triangles of each footprint's window is the kernel's (native_nav.cut_failures), over the heights of H."""
    import native_nav
    cuts = [tuple(c) for c in cuts]
    if not cuts:
        return cuts, []
    if groups is None:
        groups = cut_groups(cuts)
    group_of = {g[0]: g for g in groups}
    ox, oz = origin
    moved = set()
    for _ in range(tries):
        shapes = merge_cuts(cuts, groups)[0]
        ranges, heights = [], []
        for s in shapes:
            if s is None:
                ranges.append((0, 0, -1, -1))
                continue
            c = s if isinstance(s, Outline) else rect_corners(s)
            bx0, bz0, bx1, bz1 = min(p[0] for p in c), min(p[1] for p in c), max(p[0] for p in c), max(p[1] for p in c)
            i0, i1 = int(math.floor((bx0 - ox) / step)), int(math.ceil((bx1 - ox) / step))
            j0, j1 = int(math.floor((bz0 - oz) / step)), int(math.ceil((bz1 - oz) / step))
            X, Z = np.meshgrid(ox + np.arange(i0, i1 + 1) * step, oz + np.arange(j0, j1 + 1) * step)
            heights.append(np.asarray(H(X, Z), float).ravel())
            ranges.append((i0, j0, i1 - i0, j1 - j0))
        bad = set(native_nav.cut_failures(shapes, origin, step, max_slope, floor, ranges, heights))
        if not bad:
            return cuts, sorted(moved)
        for r in sorted({m for b in bad for m in group_of[b]}):           # a merged group moves as a whole
            x, z = cuts[r][0], cuts[r][1]
            cuts[r] = (x + NUDGE, z + NUDGE / 2) + cuts[r][2:]       # not along (1, 1): a corner on a grid triangle's diagonal would stay on it
            moved.add(r)
    raise AssertionError("navmesh footprints %s still cross a grid vertex after %d moves of %.3f m" % (sorted(bad), tries, NUDGE))


def cut_selftest(n=20000, seed=7):
    """Random 8 m triangles minus 1-3 random rectangles (0.2-14 m, often wholly inside the triangle): the area of
    the kernel's triangles (crates/nav/src/polys.rs) must equal area(tri) - area(tri & union(rects)), computed independently by
    inclusion-exclusion over convex intersections (Sutherland-Hodgman). Also: every output triangle ccw, no output
    point inside a rectangle."""
    import itertools
    import native_nav
    rng = np.random.default_rng(seed)

    def clip(poly, conv):          # convex ccw clip polygon
        for k in range(len(conv)):
            a, b = conv[k], conv[(k + 1) % len(conv)]
            side = lambda p: (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
            out = []
            for i in range(len(poly)):
                p, q = poly[i], poly[(i + 1) % len(poly)]
                sp, sq = side(p), side(q)
                if sp >= 0:
                    out.append(p)
                if (sp >= 0) != (sq >= 0):
                    t = sp / (sp - sq)
                    out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
            poly = out
            if not poly:
                return []
        return poly

    area = lambda P: 0.5 * abs(sum(P[i][0] * P[(i + 1) % len(P)][1] - P[(i + 1) % len(P)][0] * P[i][1]
                                    for i in range(len(P)))) if len(P) >= 3 else 0.0
    worst, cut = 0.0, 0
    for it in range(n):
        tri = [tuple(rng.uniform(0, 8, 2)) for _ in range(3)]
        if (tri[1][0] - tri[0][0]) * (tri[2][1] - tri[0][1]) - (tri[1][1] - tri[0][1]) * (tri[2][0] - tri[0][0]) < 0:
            tri[1], tri[2] = tri[2], tri[1]
        if area(tri) < 1:
            continue
        rects, rows = [], []
        for _ in range(rng.integers(1, 4)):
            L, W = rng.uniform(0.2, 14 if rng.random() < 0.5 else 2, 2)
            rows.append((float(rng.uniform(-4, 12)), float(rng.uniform(-4, 12)), float(rng.uniform(0, 360)), float(L), float(W)))
            rects.append(rect_corners(rows[-1]))
        try:
            res = native_nav.cut_tri(rows, tri)
        except AssertionError as e:
            if "through a vertex" in str(e):
                continue
            raise
        want = area(tri)
        for m in range(1, len(rects) + 1):
            for comb in itertools.combinations(rects, m):
                P = tri
                for r in comb:
                    P = clip(P, r)
                want -= (-1) ** (m + 1) * area(P)
        got = area(tri) if res is None else sum(area(t) for t in res)
        cut += res is not None
        worst = max(worst, abs(got - want))
        assert abs(got - want) < 1e-6, (it, got, want, tri, rects)
        for t in res or []:
            a, b, c = t
            assert (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) > 0, ("not ccw", it)
            cen = ((a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3)
            assert not any(_inside(r, cen) for r in rects), ("piece inside a rectangle", it)
    print(f"cut selftest: {n} cases, {cut} cut, max area error {worst:.2e}")


def terrain_polys(H, x, z, step, max_slope, cuts=(), floor=WATER, buried=None, origin=None):
    """Walkable terrain polygons of tile x_z, in the kernel (crates/nav/src/polys.rs, over the heights of H): grid triangles clipped to Y >= floor (WATER = vanilla's
    1023.5), steep ones dropped, building footprints (`cuts`: oriented rectangles, see rect_corners; or merge_cuts' shapes: an Outline for merged footprints, None for the
    footprints it absorbed) cut out. buried(X, Z) -> bool (T6c, terrain_carve.FoldField.buried): triangles whose centre a fold covers with rock and no ground layer
    (behind a cliff's wall) are dropped; the ground under an overhang stays (the navmesh is one layer, from the heightmap: the overhang's top is not walkable for AI).

    Clip points are keyed by their grid edge, so neighbouring triangles (and neighbouring tiles: same H, same arithmetic) share them exactly; the same holds for the
    footprint crossings, and the rest of a cut triangle is triangulated from existing points only, so no T-junctions appear. A footprint the cutter
    refuses is AssertionError with the kernel's text."""
    import native_nav
    x0, z0, _x1, _z1 = N.tile_bounds(x, z, origin)
    n = int(round(N.TILE / step))
    gx = x0 + np.arange(n + 1) * step
    gz = z0 + np.arange(n + 1) * step
    X, Z = np.meshgrid(gx, gz)                    # [j, i]: row = z
    Y = np.asarray(H(X, Z), float)
    gone = None
    if buried is not None:                        # T6c: per grid triangle (a, b, c) / (a, c, d) of every quad
        gone = _buried_arrays(buried, X, Z, step)
    return native_nav.polys(cuts, N._origin(origin), step, max_slope, floor, x, z, Y, gone)


def _buried_arrays(buried, X, Z, step):
    """terrain_polys' two buried arrays from the (n + 1)^2 node grid: per quad, its triangle (a, b, c) at 2/3, 1/3, and (a, c, d) at 1/3, 2/3."""
    cx, cz = X[:-1, :-1] + step * 2 / 3, Z[:-1, :-1] + step / 3
    return np.asarray(buried(cx, cz)), np.asarray(buried(X[:-1, :-1] + step / 3, Z[:-1, :-1] + step * 2 / 3))


def _gone_table(fold, tiles, origin, step):
    """{tile: its two buried arrays} of the tiles that hold ground a fold buries (terrain_carve.FoldField): the kernel takes them per tile."""
    import terrain_carve
    res = terrain_carve.RES
    out = {}
    n = int(round(N.TILE / step))
    for t in tiles:
        x0, z0, x1, z1 = N.tile_bounds(t[0], t[1], origin)
        if not any(x0 <= r["x0"] + (r["nx"] - 1) * res and x1 >= r["x0"] and z0 <= r["z0"] + (r["nz"] - 1) * res and z1 >= r["z0"] for r in fold.rasters):
            continue
        X, Z = np.meshgrid(x0 + np.arange(n + 1) * step, z0 + np.arange(n + 1) * step)
        a, b = _buried_arrays(fold.buried, X, Z, step)
        if a.any() or b.any():
            out[t] = (a, b)
    return out


def _origin():
    """(ox, oz) of the navmesh tile grid = the maps origin of the world layout (worldlayout.py; vanilla: -16,384 on both axes, the Europe
    layout: -27,648 / -39,936 with 128 x 128 tiles). Tile X_Z covers [ox + 512 X, +512) x [oz + 512 Z, +512)."""
    return worldlayout.MAPS_OX, worldlayout.MAPS_OZ


def _vanilla_world():
    """True while the world is vanilla's (32,768 m from -16,384 with vanilla's tile grid): only then do vanilla's tiles of the same name
    describe the same place, and vanilla's ships and structures at sea still exist to be merged in. (B2c: w0a's first Europe stage had
    1,184 of its 2,800 core tiles carrying vanilla's Medici faces.)"""
    return (worldlayout.SIZE, (worldlayout.OX, worldlayout.OZ), (worldlayout.MAPS_OX, worldlayout.MAPS_OZ, worldlayout.MAPS_SIZE)) == (
        worldlayout.VANILLA_SIZE, worldlayout.VANILLA_ORIGIN, worldlayout.VANILLA_MAPS)


def _native_session(a, jobs, tiles=()):
    """native_nav.Session over the parent's own heightfield: the Rust kernel builds the step."""
    import native_nav
    import terrain_gen
    H = terrain_gen.heightfield(a["cell_x"], a["cell_z"], a["seed"], 0.0, a["heightmap"], a["hm_range"])
    print(f"navmesh: Rust kernel, {jobs} threads", flush=True)
    gone = None
    if a.get("cliffs"):                                                # T6c: what the folds of the terrain step bury, as arrays per tile
        import terrain_carve
        gone = _gone_table(terrain_carve.FoldField(H, terrain_carve.load(a["cliffs"])), tiles, a["origin"], a["step"])
    if a.get("sculpt3d"):                                              # S3D: the kernel meets the sculpt itself (crates/nav floors.rs): ground it buries or carves
        import terrain_sculpt3d                                        # away goes, bore floors and fill tops come, joined to the ground at the mouths
        H = terrain_sculpt3d.wrap(H, a["sculpt3d"])
    return native_nav.Session(H, a, jobs, gone)


def _phase1(sess, tiles, a, jobs):
    """[(tile, has terrain)] in the order of `tiles`."""
    return list(zip(tiles, sess.exists(tiles)))


def _phase2(sess, jobs_w, a, jobs):
    """The log line of every tile of `jobs_w`, in order; the files are written by the Rust threads."""
    import native_nav
    return [native_nav.line(j[0][0], j[0][1], len(j[1]), st) for j, st in zip(jobs_w, sess.write(jobs_w, a["out"]))] if jobs_w else []


def build(out_dir, cell_x, cell_z, step=8.0, cluster=3, max_slope=45.0, vanilla_dir=None, seed=1, heightmap="",
          hm_range="-200,800", sites="", cutouts="", jobs=1, floor=WATER, cliffs="", sculpt3d=""):
    import terrain_gen
    cuts = []
    if sites:   # building footprints (terrain_sites.py sites with "building": [length, width]) + CUT_MARGIN all round
        import json
        cuts = [(s["x"], s["z"], s.get("yaw", 0.0), s["building"][0] + 2 * CUT_MARGIN, s["building"][1] + 2 * CUT_MARGIN)
                for s in json.load(open(sites))["sites"] if "building" in s]
        print(f"cutting {len(cuts)} building footprints")
    for path in filter(None, cutouts.split(",")):   # props: {"x", "z", "yaw" (from +X towards +Z), "length", "width"}
        import json
        c = json.load(open(path))["cutouts"]
        cuts += [(r["x"], r["z"], r["yaw"], r["length"] + 2 * CUT_MARGIN, r["width"] + 2 * CUT_MARGIN) for r in c]
        print(f"cutting {len(c)} prop footprints ({path})")
    per = int(terrain_gen.CELL12 // N.TILE)
    ox, oz = _origin()
    groups = cut_groups(cuts)
    if cuts:      # footprints the cutter can't take (an edge through a grid vertex) move by 1 mm, for Python and Rust alike
        cuts, moved = settle_cuts(terrain_gen.heightfield(cell_x, cell_z, seed, 0.0, heightmap, hm_range), cuts, (ox, oz), step, max_slope, floor,
                                  groups=groups)
        if moved:
            print(f"navmesh: {len(moved)} footprints moved by a few mm (an edge or corner met the grid exactly; settle_cuts): {moved}")
    shapes = merge_cuts(cuts, groups)[0]
    merged = [g for g in groups if len(g) > 1]
    if merged:
        print(f"navmesh: {sum(len(g) for g in merged)} footprints that overlap or touch cut as {len(merged)} merged outlines: {merged}")
    tile_x0 = int((worldlayout.OX + cell_x * terrain_gen.CELL12 - ox) // N.TILE)             # tile ids count from the navmesh origin
    tile_z0 = int((worldlayout.OZ + cell_z * terrain_gen.CELL12 - oz) // N.TILE)             # (vanilla: the 64 x 64 square of 32,768 m)
    nx, nz = terrain_gen.extent_spec(heightmap).get("cells", (1, 1)) if heightmap.lower().endswith(".npy") else (1, 1)
    tiles = [(tile_x0 + i, tile_z0 + j) for j in range(per * nz) for i in range(per * nx)]     # every cell of the extent
    nt = worldlayout.NAV_TILES
    if any(not (0 <= x < nt and 0 <= z < nt) for x, z in tiles):                              # W0a: the engine's tile ids stop at nt - 1
        out_of = sum(1 for x, z in tiles if not (0 <= x < nt and 0 <= z < nt))
        print(f"navmesh: {out_of} of {len(tiles)} tiles lie outside the {nt} x {nt} tile square (the engine's navmesh ids), not built")
        tiles = [(x, z) for x, z in tiles if 0 <= x < nt and 0 <= z < nt]
    if vanilla_dir and not _vanilla_world():
        print(f"navmesh: the world is not vanilla's (size {worldlayout.SIZE}, origin {worldlayout.OX}, {worldlayout.OZ}, tile grid {nt} x {nt} from "
              f"{ox}, {oz}): vanilla tiles are not merged in (a tile of the same name there is another place, or vanilla's ships are gone: W0c)")
        vanilla_dir = None
    out = os.path.join(out_dir, "ai", "tiles")
    os.makedirs(out, exist_ok=True)
    a = {"cell_x": cell_x, "cell_z": cell_z, "seed": seed, "heightmap": heightmap, "hm_range": hm_range, "step": step,
         "max_slope": max_slope, "cuts": cuts, "vanilla_dir": vanilla_dir, "cluster": cluster, "out": out, "floor": floor,
         "cliffs": cliffs, "origin": (ox, oz), "world": worldlayout.env(), "shapes": shapes}
    if sculpt3d:                                                       # S3D (absent = today's run dict)
        a["sculpt3d"] = sculpt3d
    jobs = jobs or os.cpu_count() or 1
    has = lambda x, z: bool(vanilla_dir) and os.path.exists(os.path.join(vanilla_dir, f"{x}_{z}.navmeshc"))  # noqa: E731
    sess = _native_session(a, jobs, tiles)                             # the Rust navmesh (native_nav.py)
    exists = set()
    for (x, z), ok in _phase1(sess, tiles, a, jobs):                   # phase 1: which tiles hold walkable ground (one bit each)
        if ok:
            exists.add((x, z))
        elif has(x, z):                                                # vanilla-only tiles stay as they are (no override)
            van = N.parse(open(os.path.join(vanilla_dir, f"{x}_{z}.navmeshc"), "rb").read())
            print(f"{x}_{z}: vanilla only ({len(van['mesh']['faces'])} faces), not written")
    jobs_w = []
    for x, z in sorted(exists, key=lambda t: (t[1], t[0])):
        nb = [(x + dx, z + dz) for dz in (-1, 0, 1) for dx in (-1, 0, 1)
              if (dx or dz) and ((x + dx, z + dz) in exists or has(x + dx, z + dz))]
        jobs_w.append(((x, z), nb))
    print(f"navmesh: {len(exists)} of {len(tiles)} tiles have walkable terrain", flush=True)
    for line in _phase2(sess, jobs_w, a, jobs):                        # phase 2: tile files
        print(line)


# ---------------------------------------------------------------- vanilla-land edits (T2)

def shift(out_dir, cell_x, cell_z, heightmap, vanilla_dir, view=None):
    """Navmesh of an edited vanilla area: every vanilla tile the edit reaches keeps its faces, edges, clusters, streaming sets
    and face data (so the navmesh still follows vanilla's objects, which a regenerated tile would lose), with each vertex and
    cluster position moved up or down by the diff at it (baked heightmap with base "vanilla": H - the decoded vanilla grid).
    The face tree and box are rebuilt for the new heights. Tiles whose vertices do not move are not written. A vertex on a
    tile border moves by the same amount on both sides, so borders still match.
    view (B1d, terrain.base "world"): a merge view folder (dropzone layout) layered over vanilla_dir: a tile the view holds
    (another project's generated tile) is the one shifted."""
    import terrain_gen
    H = terrain_gen.heightfield(cell_x, cell_z, heightmap=heightmap)
    if getattr(H, "base", "seabed") != "vanilla":
        raise SystemExit(f"{heightmap}: not a vanilla-base heightmap (navmesh_gen.py shift is for edits of vanilla land)")

    def delta(x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        inside = (x >= H.x0) & (x <= H.x0 + H.w) & (z >= H.z0) & (z <= H.z0 + H.d)
        d = H(x, z) - H.seabed(x, z)
        return np.where(inside & (np.abs(d) >= 0.01), d, 0.0)
    per = int(terrain_gen.CELL12 // N.TILE)
    tx0 = int((H.x0 - N.WORLD0) // N.TILE)
    tz0 = int((H.z0 - N.WORLD0) // N.TILE)
    out = os.path.join(out_dir, "ai", "tiles")
    os.makedirs(out, exist_ok=True)
    written = 0
    for j in range(per * H.cells[1]):
        for i in range(per * H.cells[0]):
            x, z = tx0 + i, tz0 + j
            src = os.path.join(vanilla_dir, f"{x}_{z}.navmeshc")
            vsrc = os.path.join(view, "ai", "tiles", f"{x}_{z}.navmeshc") if view else None
            if vsrc and os.path.isfile(vsrc):
                src = vsrc
            if not os.path.exists(src):
                continue
            data = open(src, "rb").read()
            t = N.parse(data)
            if N.build(t) != data:
                raise SystemExit(f"{src}: the writer does not rebuild this tile byte for byte; not editing it")
            m, g = t["mesh"], t["graph"]
            V = np.array([v[:3] for v in m["vertices"]], np.float64)
            dv = delta(V[:, 0], V[:, 2]) if len(V) else np.zeros(0)
            if not (dv != 0).any():
                continue
            m["vertices"] = [(f32(v[0]), f32(v[1] + d), f32(v[2]), v[3]) for v, d in zip(m["vertices"], dv)]
            if g is not None and g["positions"]:
                P = np.array([p[:3] for p in g["positions"]], np.float64)
                dp = delta(P[:, 0], P[:, 2])
                g["positions"] = [(p[0], f32(p[1] + d), p[2], p[3]) for p, d in zip(g["positions"], dp)]
            Vn = [v[:3] for v in m["vertices"]]
            lo = [min(v[k] for v in Vn) for k in range(3)]
            hi = [max(v[k] for v in Vn) for k in range(3)]
            boxes = []
            for s, _, n, _, _, _ in m["faces"]:
                pts = [Vn[m["edges"][s + k][0]] for k in range(n)]
                boxes.append(([min(p[k] for p in pts) for k in range(3)], [max(p[k] for p in pts) for k in range(3)]))
            a = m["aabb"]
            m["aabb"] = (a[0], f32(min(a[1], lo[1] - 0.05)), a[2], a[3], a[4], f32(max(a[5], hi[1] + 0.05)), a[6], a[7])
            t["tree"]["nodes"] = build_face_tree(boxes, (lo, hi))
            t["tree"]["domain"] = tuple(lo) + (t["tree"]["domain"][3],) + tuple(hi) + (t["tree"]["domain"][7],)
            open(os.path.join(out, f"{x}_{z}.navmeshc"), "wb").write(N.build(t))
            written += 1
            print(f"{x}_{z}: {int((dv != 0).sum())} of {len(dv)} vertices moved ({dv.min():+.2f}..{dv.max():+.2f} m)")
    print(f"vanilla tiles shifted: {written}")


# ---------------------------------------------------------------- renumber (B2c)

def renumber(src_dir, dst_dir, dx, dz):
    """Copy every tile of src_dir to dst_dir as tile (x + dx, z + dz): the geometry stays (world coordinates do not change: this is for a
    tile grid whose origin moved by (-dx, -dz) tiles, e.g. the old square's tiles inside the Europe grid, dx 22 / dz 46), the name, the
    mesh's user data and every streaming set's uids are the hashes of the new names. A tile baked for the new grid would be byte for
    byte the same (tested), at a fiftieth of the cost. Refuses a tile the writer does not rebuild exactly, whose uid is not its name's,
    or that names a streaming-set partner which is not one of its 8 neighbours."""
    import glob
    os.makedirs(dst_dir, exist_ok=True)
    n = 0
    for path in sorted(glob.glob(os.path.join(src_dir, "*.navmeshc"))):
        x, z = map(int, os.path.basename(path).split(".")[0].split("_"))
        data = open(path, "rb").read()
        t = N.parse(data)
        if N.build(t) != data:
            raise SystemExit(f"{path}: the writer does not rebuild this tile byte for byte; not renumbering it")
        m, g = t["mesh"], t["graph"]
        if m["user_data"] != N.tile_uid(x, z):
            raise SystemExit(f"{path}: uid {m['user_data']:#x} is not the hash of its name (a vanilla ship tile copy?); not renumbering it")
        neighbours = {N.tile_uid(x + i, z + j): (x + i, z + j) for i in (-1, 0, 1) for j in (-1, 0, 1) if i or j}
        new = N.tile_uid(x + dx, z + dz)
        m["user_data"] = new
        for sets in (m["streaming_sets"], g["streaming_sets"] if g else []):
            for st in sets:
                if st["this"] != N.tile_uid(x, z) or st["opp"] not in neighbours:
                    raise SystemExit(f"{path}: a streaming set that is not (this tile, one of its neighbours); not renumbering it")
                a, b = neighbours[st["opp"]]
                st["this"], st["opp"] = new, N.tile_uid(a + dx, b + dz)
        open(os.path.join(dst_dir, f"{x + dx}_{z + dz}.navmeshc"), "wb").write(N.build(t))
        n += 1
    print(f"renumbered {n} tiles by ({dx}, {dz}) -> {dst_dir}")


# ---------------------------------------------------------------- check

def _tol(v):
    """Tolerance (m) for comparing a coordinate that went through float32: 1 mm, or the float32 spacing at v when that is more
    (2 mm from 16,384 m, 4 mm from 32,768 m: the Europe world reaches +-39,936)."""
    return max(1e-3, float(np.spacing(np.float32(abs(v)))))


def check_tile(path, origin=None):
    """Structural invariants that hold for every vanilla tile. Returns (tile dict, errors, {note: count}). origin = the tile grid's
    (ox, oz), default the world layout's maps origin (vanilla: -16,384)."""
    origin = origin or _origin()
    name = os.path.basename(path).split(".")[0]
    x, z = map(int, name.split("_"))
    data = open(path, "rb").read()
    t = N.parse(data)
    err, notes = [], defaultdict(int)
    if N.build(t) != data:
        err.append("writer round trip differs")
    m, g, tr = t["mesh"], t["graph"], t["tree"]
    F, E, V = m["faces"], m["edges"], m["vertices"]
    if m["user_data"] != N.tile_uid(x, z):
        err.append(f"user_data {m['user_data']:#x} != uid {N.tile_uid(x, z):#x} (11 vanilla tiles: ship copies)")
    if any(s["this"] != m["user_data"] for s in m["streaming_sets"]):
        err.append("streaming set thisUid != user_data")
    pos = 0
    for fi, (s, su, n, nu, c, _) in enumerate(F):
        if s != pos or n < 3:
            err.append(f"face {fi}: edges not contiguous / <3")
            break
        pos += n
        for k in range(n):
            if E[s + k][1] != E[s + (k + 1) % n][0]:
                err.append(f"face {fi}: open chain")
        if polygon_area_xz([V[E[s + k][0]] for k in range(n)]) >= 0:
            notes["faces with area_xz >= 0 (vanilla: steep/vertical faces)"] += 1
    if pos != len(E):
        err.append("edge count")
    for ei, (a, b, oe, of, fl, _, _) in enumerate(E):
        if oe != NONE:
            o = E[oe]
            if o[2] != ei or not (F[of][0] <= oe < F[of][0] + F[of][2]):
                err.append(f"edge {ei}: opposite link not reciprocal")
                break
            if o[0] != b or o[1] != a:
                notes["opposite pairs without shared vertices (vanilla: overlap-matched)"] += 1
    lo = [min(v[i] for v in V) for i in range(3)]
    hi = [max(v[i] for v in V) for i in range(3)]
    if tuple(tr["domain"][:3]) != tuple(lo) or tuple(tr["domain"][4:7]) != tuple(hi):
        err.append("tree domain != vertex bounds")
    if any(abs(m["aabb"][i] - (lo[i] - .05)) > _tol(lo[i]) or abs(m["aabb"][4 + i] - (hi[i] + .05)) > _tol(hi[i]) for i in range(3)):
        err.append("aabb != vertex bounds +- 0.05")
    x0, z0, x1, z1 = N.tile_bounds(x, z, origin)
    tx, tz = _tol(max(abs(x0), abs(x1))), _tol(max(abs(z0), abs(z1)))
    if any(not (x0 - tx <= v[0] <= x1 + tx and z0 - tz <= v[2] <= z1 + tz) for v in V):
        err.append("vertex outside tile")
    nodes = walk_tree(tr["nodes"], (tr["domain"][:3], tr["domain"][4:7]))
    leaves = sorted(v for _, _, leaf, v in nodes if leaf)
    if leaves != list(range(len(F))):
        err.append("tree leaves != faces")
    else:
        worst = 0.0
        for _, (blo, bhi), leaf, k in nodes:
            if leaf:
                s, n = F[k][0], F[k][2]
                for q in (V[E[s + j][0]] for j in range(n)):
                    worst = max(worst, max(blo[a] - q[a] for a in range(3)), max(q[a] - bhi[a] for a in range(3)))
        if worst > 0.01:
            err.append(f"face sticks out of its leaf box by {worst:.4f} m")
        notes["max face protrusion out of its leaf box, mm (vanilla: up to a few)"] = max(
            notes["max face protrusion out of its leaf box, mm (vanilla: up to a few)"], round(worst * 1000, 1))
    if g is not None:
        ncl = len(g["nodes"])
        if sorted({f[4] for f in F}) != list(range(ncl)):
            err.append("cluster ids != graph nodes")
        adj = {(f[4], F[E[s][3]][4]) for f in F for s in range(f[0], f[0] + f[2]) if E[s][3] != NONE and F[E[s][3]][4] != f[4]}
        gadj = {(ni, g["edges"][s + k][2]) for ni, (s, n) in enumerate(g["nodes"]) for k in range(n)}
        if adj != gadj:
            err.append(f"graph edges != cluster adjacency ({len(gadj)} vs {len(adj)})")
    return t, err, notes


def border_edges(t, x, z, origin=None):
    """Boundary edges (no opposite) lying on each tile side: {side: [(a, b)]} with world (x, y, z) endpoints."""
    m = t["mesh"]
    V, E = m["vertices"], m["edges"]
    x0, z0, x1, z1 = N.tile_bounds(x, z, origin or _origin())
    out = defaultdict(list)
    for a, b, oe, *_ in E:
        if oe != NONE:
            continue
        A, B = V[a][:3], V[b][:3]
        for side, ax, val in (("x0", 0, x0), ("x1", 0, x1), ("z0", 2, z0), ("z1", 2, z1)):
            if A[ax] == val and B[ax] == val:
                out[side].append((A, B))
    return out


def _border_keys(edges):
    """{side: int array (n, 6)}: the endpoints of each border edge rounded to 1 cm (the runtime quick match: 0.01 m per axis)."""
    return {side: np.array([[round(c / 0.01) for c in A + B] for A, B in lst], np.int64).reshape(-1, 6) for side, lst in edges.items()}


def _check_job(job):
    """Check one tile file; only what the parent needs comes back (never the parsed tile: Europe has ~8,000 of them). `full` False (a neighbour of a sampled tile): only its
    border edges are read, for the border matching."""
    path, origin, full = job
    if full:
        t, err, notes = check_tile(path, origin)
    else:
        with open(path, "rb") as f:
            t, err, notes = N.parse(f.read()), [], {}
    name = os.path.basename(path).split(".")[0]
    x, z = map(int, name.split("_"))
    m = t["mesh"]
    return name, (x, z), err, dict(notes), _border_keys(border_edges(t, x, z, origin)), len(m["faces"]), len(m["edges"])


CHECK_POOL_MIN = 24         # a pool pays from this many tiles on (spawning a worker costs ~1 s)


SAMPLE_RATE = 0.05          # D4: `check --sample` looks at 5 % of the tiles


def _sampled(paths, rate, seed):
    """The tiles `check --sample` looks at: a share `rate` of them, chosen by a hash of the name and `seed` (a run prints its seed, so it can be repeated)."""
    import hashlib
    return [p for p in paths if int.from_bytes(hashlib.sha1(f"{seed}/{os.path.basename(p)}".encode()).digest()[:4], "little") < rate * 2 ** 32]


def check(dirs, jobs=0, origin=None, sample=None, seed=None):
    """Structure of every tile in `dirs` plus the border matching between neighbours. The tiles are checked by a pool when there are
    many (`jobs` workers, 0 = all cores) and only their border edges are kept, so a whole-world check stays small.

    sample (D4): a share of the tiles (0.05 = 5 %) gets the whole check, and their four neighbours are read for the border matching only. The sampled tiles are chosen by a hash of
    the name and `seed`; the seed is printed, and `--sample-seed` repeats the run. The editor's build passes it from RS-11 on, 100 % (no `--sample`) stays the default."""
    import glob
    origin = tuple(origin) if origin else _origin()
    paths = [p for d in dirs for p in sorted(glob.glob(os.path.join(d, "*.navmeshc")))]
    work = [(p, origin, True) for p in paths]
    if sample:
        seed = os.urandom(4).hex() if seed is None else seed
        pick = _sampled(paths, sample, seed) or paths[:1]
        at = {tuple(map(int, os.path.basename(p).split(".")[0].split("_"))): p for p in paths}
        near = set()
        for p in pick:
            x, z = map(int, os.path.basename(p).split(".")[0].split("_"))
            near.update(at[q] for q in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)) if q in at)
        near -= set(pick)
        work = [(p, origin, True) for p in pick] + [(p, origin, False) for p in sorted(near)]
        print(f"check --sample {sample:g} (seed {seed}): {len(pick)} of {len(paths)} tiles checked in full, {len(near)} more read for their borders", flush=True)
        paths = pick
    jobs = pools.jobs(jobs, WORKER_GB, "navmesh check", len(work))
    if jobs > 1 and len(work) > CHECK_POOL_MIN:
        with pools.Pool(min(jobs, len(work)), what="navmesh check") as pool:
            res = pool.map(_check_job, work, chunksize=max(1, min(32, len(work) // (jobs * 8))))
    else:
        res = [_check_job(w) for w in work]
    borders, bad, allnotes, nf, ne = {}, 0, defaultdict(int), 0, 0
    full = {os.path.basename(p).split(".")[0] for p in paths}
    for name, xz, err, notes, bk, f, e in res:
        if name not in full:                     # read for its borders only
            borders[xz] = bk
            continue
        for k, v in notes.items():
            allnotes[k] = max(allnotes[k], v) if k.startswith("max ") else allnotes[k] + v
        borders[xz] = bk
        nf += f
        ne += e
        if err:
            bad += 1
            print(f"{name}: " + "; ".join(sorted(set(err))[:6]))
    print(f"{len(paths)} tiles ({nf} faces, {ne} edges), {bad} with errors; notes: {dict(allnotes)}")
    # border matching: the runtime quick match pairs boundary edges whose endpoints coincide reversed (0.01 m per axis)
    tot = match = 0
    for (x, z), mine_all in borders.items():
        for side, (dx, dz), other_side in (("x1", (1, 0), "x0"), ("z1", (0, 1), "z0")):
            o = borders.get((x + dx, z + dz))
            mine = mine_all.get(side)
            if o is None or mine is None or not len(mine):
                continue
            theirs = o.get(other_side)
            theirs = theirs if theirs is not None else np.zeros((0, 6), np.int64)
            have = {tuple(r) for r in theirs.tolist()}
            m = sum(tuple(r[3:]) + tuple(r[:3]) in have for r in mine.tolist())
            tot += len(mine)
            match += m
            if m != len(mine) or len(theirs) != len(mine):
                print(f"border {x}_{z} {side} / {x + dx}_{z + dz}: {len(mine)} vs {len(theirs)} edges, {m} exact pairs")
    print(f"border edges on shared sides: {tot}, exact reversed pairs: {match}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "check":                         # check DIR... [--jobs N] [--origin X,Z] [--sample [RATE]] [--sample-seed S] (origin: default the world layout's tile grid)
        opts = {"--jobs": "0", "--origin": "", "--sample": "", "--sample-seed": ""}
        dirs, it = [], iter(args)
        for a_ in it:
            if a_ == "--sample":                 # an optional rate: the next word if it is a number
                nxt = next(it, None)
                try:
                    opts[a_] = str(float(nxt))
                except (TypeError, ValueError):
                    if nxt is not None:
                        dirs.append(nxt)
            elif a_ in opts:
                opts[a_] = next(it)
            else:
                dirs.append(a_)
        check(dirs, int(opts["--jobs"]), [float(v) for v in opts["--origin"].split(",")] if opts["--origin"] else None,
              (float(opts["--sample"]) if opts["--sample"] else SAMPLE_RATE) if "--sample" in args else None, opts["--sample-seed"] or None)
    elif cmd == "renumber":                    # renumber SRC_DIR DST_DIR DX DZ (tile names + uids; the geometry stays)
        renumber(args[0], args[1], int(args[2]), int(args[3]))
    elif cmd == "cuttest":
        cut_selftest(int(args[0]) if args else 20000)
    elif cmd == "shift":                       # shift <out_dir> <cell_x> <cell_z> --heightmap BAKED.npy [--vanilla DIR]
        van = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "extracted", "navmesh_all")
        hm = args[args.index("--heightmap") + 1]
        if "--vanilla" in args:
            van = args[args.index("--vanilla") + 1]
        view = args[args.index("--view") + 1] if "--view" in args else None
        if view and not os.path.isdir(view):
            sys.exit(f"--view {view}: no such merge view folder (build.py view)")
        shift(args[0], int(args[1]), int(args[2]), hm, van, view)
    elif cmd == "build":
        opts = {"--step": "8", "--cluster": "3", "--max-slope": "45", "--vanilla": os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..", "extracted", "navmesh_all"), "--seed": "1",
            "--heightmap": "", "--hm-range": "-200,800", "--sites": "", "--cutouts": "", "--jobs": "1", "--floor": str(WATER),
            "--cliffs": "", "--sculpt3d": ""}
        no_van = "--no-vanilla" in args
        args = [a for a in args if a != "--no-vanilla"]
        pos, it = [], iter(args)
        for a in it:
            if a in opts:
                opts[a] = next(it)
            else:
                pos.append(a)
        build(pos[0], int(pos[1]), int(pos[2]), float(opts["--step"]), int(opts["--cluster"]), float(opts["--max-slope"]),
              None if no_van else opts["--vanilla"], int(opts["--seed"]), opts["--heightmap"], opts["--hm-range"],
              opts["--sites"], opts["--cutouts"], int(opts["--jobs"]), float(opts["--floor"]), opts["--cliffs"], opts["--sculpt3d"])
    else:
        sys.exit(__doc__)
