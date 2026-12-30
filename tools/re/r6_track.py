"""R6: roads and rail track from curves (research R6, docs/research/R6.md).

A road or a track is a chain of CRoadObjects (RTPC, one per graph edge) + edges in an ADF RoadGraph; trains additionally need a
CTrainRoute object whose object id has a route (edge list) in global/routes.routec. Rails must sit in an always-loaded (global)
location because trains read each edge's spline from the *loaded* CRoad (CRoadManager::GetCardinalSplineByEdgeId).

Usage (from workspace/; --cell CX,CZ = the LOD 12 cell the heightmap covers, e.g. 1,4 = X -12288.., Z 0..):
  python tools/re/r6_track.py path rail <heightmap.npy> <out.json> --cell CX,CZ [--level M] [--harmonics N] [--avoid F]
                                     rail loop round the main island
  python tools/re/r6_track.py path road <heightmap.npy> <out.json> --cell CX,CZ [--level M] [--harmonics N] [--avoid F]
                                     road loop round the SW islet
  Anywhere a command takes <curve.json> [...], `@list.txt` (one path per line) stands for the paths in that file: a big network does not fit on a command line.
  python tools/re/r6_track.py bake <heightmap.npy> <out.npy> <curve.json> [...] --cell CX,CZ [--jobs N] [--block N]
                                     cut/fill corridors into a heightmap, block by block (BakePlan; a big layer is memory-mapped, N processes
                                     share the blocks, the bytes do not depend on either)
                                     [--from PREV --was @old.txt [--changes FILE]]: from PREV, the bake of the curves old.txt on the same
                                     heightmap: only the blocks whose work changed are baked again (RL-8, same bytes; cmd_rebake)
  python tools/re/r6_track.py build <spec.json> <out_dir>                                         objects, graphs, routes, index
  python tools/re/r6_track.py show <heightmap.npy> <png> <curve.json> [...] --cell CX,CZ [--avoid F]   map with the curves
  --avoid F: places the path must keep clear of (reported, drawn by show): a JSON list [{"name", "x", "z"}, ...] or a
             terrain_sites sites.json (its "sites"); the editor build writes build/<project>/work/avoid.json
  python tools/re/r6_track.py sites <base_sites.json> <out_sites.json> <curve.json> [...] [--asphalt M]
                                     terrain_sites corridors from the curves (clearing, bare bed, asphalt under roads);
                                     --asphalt overrides every road's asphalt half-width
  python tools/re/r6_track.py follow <heightmap.npy> <curve.json>... --cell CX,CZ
                                     put the points of every "terrain": "follow" road on the terrain (rewrites those curves)
  python tools/re/r6_track.py bores <pads.npy> <curve.json>... --cell CX,CZ [--strokes OUT.jsonl]
                                     RD-11 road tunnels: the stretches of every graded road that run deep enough under the ground (the
                                     pads) become bores (written into those curves); OUT gets one 3D-sculpt tunnel stroke per bore
  python tools/re/r6_track.py rules <heightmap.npy> <sites.json> <curve.json>... --cell CX,CZ [--hm-range LO,HI]
                                     road rules on the baked heightmap / sites (flat across the mesh, wide enough, nothing grows
                                     on it; tools/re/road_rules.py, docs/roads.md 6b); exit 1 on a violation
  python tools/re/r6_track.py check <out_dir>                                                     re-read the outputs, consistency
  python tools/re/r6_track.py roads-near <x> <z> [--radius M] [--graph vanilla|<build out folder>] [--net sea]
                                     road graph edges near a world point: ids, end nodes and degrees (junction targets)

Curve JSON: {"kind": "rail"|"road", "points": [[x, y, z], ...] (closed loop of control points, world coords, no handles),
             "segments": N (CRoadObjects / graph edges the loop is split into), "half_width": m, "shoulder": m,
             optional "bed": m (terrain under the spline, default 0.05), "corridor": {"half": m (bare bed material 1009, default
             half_width + 1 for rails, half_width - 3 for roads), "clear": m (no trees, default half_width + shoulder), "asphalt": m
             (roads only: terrain material 276 up to this distance from the centre line, default half_width + 0.5; 0 = none),
             "ramp": m (width of the linear material edge, default 2 LOD 9 material texels = 5.33 m for roads and for rails with an
             asphalt bed, none for other rails)}}
             optional "ground_material" (rails): "asphalt" = terrain material 276 under the track bed (up to corridor.half + 0.5,
             or corridor.asphalt), absent / "rock" = the bare bed 1009 only
             optional "terrain" (roads): "graded" (default: the terrain is baked to a graded profile with a bed, bare pad and
             asphalt) or "follow" (vanilla beach roads and mountain tracks, Boom Island 04x60: the road lies on the natural
             ground; the `follow` command puts every point on the terrain, the bake only smooths a strip of half_width +
             FOLLOW_SHOULDER m to the spline, no bare pad, no asphalt, trees cleared to half_width + 1 m)
             optional "preset": road preset name (schema/constants/road_classes.json), "width_scale"/"width_scales": the road's
             size width / 2 x scale is the half width when "half_width" is absent (curve_half_width); a dirt / gravel / mud preset
             has no asphalt material by default
             optional "pins" (following roads): [[x, y, z], ...] points held on the floor nearest y where the 3D sculpt gives several; "beds" (the
             stretches on sculpted ground) "caves" (those in a dug tunnel) and "arches" (those under rock over the 2D ground) are written by `follow`;
             optional "tunnels" (graded roads): "auto" (default: deep stretches are bored, RD-11) or "off"; "bores" is written by
             the `bores` command ([{"line": [[x, y, z], ...], "r": m, "floor": fraction}]): no bed, corridor or road rule there
             optional "closed": false = open polyline (first to last point; ends without a junction are dead ends);
             optional "junctions": [{"at": "start" | "end" | i, "to": {"road": <curve name>, "point": "start" | "end" | j} |
             {"vanilla": <graph id hex>, "end": "start" | "end"} | {"mod": <build out folder>, "object": <id>, "end": ...}}]
             (resolve(): shared graph nodes, T-junctions split the road joined in the middle; docs/roads.md §3a)
The road mesh is about half_width wide each side and its texture has gaps (damage) that show the terrain, so the asphalt reaches
the mesh edge. Its border must not be a step: LOD 9 material texels are 2.67 m (grid 24) and the shader takes the materials
from bilinear-weighted sums of the 4 nearest texels, so a 0.5 m soft edge snaps to the texel grid (stair steps, docs/roads.md
§6). "ramp" makes the edge linear across ~2 texels, which the bilinear interpolation reproduces as a smooth curve.
"""
import collections
import copy
import json
import math
import os
import shutil
import struct
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "adf"))

import hm_window  # noqa: E402
import sharedfile  # noqa: E402
import worldlayout  # noqa: E402

SEA = 1024.0
CELL = 4096.0                                        # LOD 12 cell size (m); the cell itself comes from --cell


# ---------------------------------------------------------------- road classes (preset -> size / look / width)
CLASSES_JSON = os.path.join(HERE, "..", "editor", "schema", "constants", "road_classes.json")
_classes = []


def road_classes():
    """schema/constants/road_classes.json: the 6 road sizes and the 16 editor presets (R9_roads A3-A5)."""
    if not _classes:
        _classes.append(json.load(open(CLASSES_JSON)))
    return _classes[0]


def road_class(preset=None):
    """(preset row, size row) of a preset name (None = the default, "Asphalt 2 Lanes")."""
    rc = road_classes()
    name = preset or rc["defaults"]["preset"]
    p = next((r for r in rc["presets"] if r["name"] == name), None)
    if p is None:
        sys.exit("unknown road preset %r (one of: %s)" % (name, ", ".join(r["name"] for r in rc["presets"])))
    return p, rc["sizes"][p["size"]]


def rendered_half_width(cv):
    """Half width of the road mesh: size width / 2 x the largest _width_scale (vanilla: width x 0.5 x _width_scale)."""
    _, size = road_class(cv.get("preset"))
    sc = [float(v) for v in cv.get("width_scales") or []] + [float(cv.get("width_scale", 1.0))]
    return size["width"] * 0.5 * max(sc)


MIN_STRIP_HALF = 1.5             # m: no terrain strip narrower than 3 m (the heightmap has 2 m pixels; cars need ground)


def curve_half_width(cv):
    """The terrain strip's half width: the curve's own `half_width`, else the road's rendered half width. A terrain-following
    road (curve_follows) never gets a strip narrower than its mesh (road rules, docs/roads.md 6b): `half_width` can only
    widen it."""
    hw = float(cv["half_width"]) if cv.get("half_width") is not None else None
    if cv.get("kind") == "road" and cv.get("terrain", "graded") == "follow":
        return max(rendered_half_width(cv), hw or 0.0, MIN_STRIP_HALF)
    return hw if hw is not None else rendered_half_width(cv)


def cell_origin(opts):
    """--cell CX,CZ (LOD 12 cell indices, terrain_gen convention) -> world (x0, z0) of its south-west corner. The layout is the
    build's (worldlayout, JC3_WORLD): Europe's cell (0, 0) lies at (-27,648, -39,936), not at the vanilla -16,384."""
    if "--cell" not in opts:
        sys.exit("need --cell CX,CZ (the LOD 12 cell the heightmap covers)")
    cx, cz = (int(t) for t in opts["--cell"].split(","))
    x0, z0 = worldlayout.cell_origin(cx, cz)
    return float(x0), float(z0)


def load_avoid(opts):
    """[(x, z, name)] from --avoid (a list of {"name", "x", "z"} or a sites.json), [] without it."""
    if "--avoid" not in opts:
        return []
    d = json.load(open(opts["--avoid"]))
    if isinstance(d, dict):
        d = d["sites"]
    return [(float(a["x"]), float(a["z"]), a.get("name", "?")) for a in d]


# ---------------------------------------------------------------- heightmap
class HM:
    """hm_v4-style .npy: metres above sea, row 0 = north (Z max), col 0 = west, edge to edge over the cell whose
    south-west corner is `origin` (world x0, z0). A multi-cell island (T2: extent sidecar `<path>.json` with "cells": [nx, nz])
    is a rectangle of nx x nz cells from the origin cell: `width` / `depth` m, square pixels.

    A file above hm_window.MMAP_BYTES (Europe: 32,769^2 float32 nodes = 4.3 GB) is memory-mapped read-only instead of loaded as
    float64 (8.6 GB): `a` is then the float32 map itself and a query converts only the nodes it touches (float32 -> float64 is
    exact), so every answer equals the in-memory class's bit for bit. `mapped` forces either (tests, the bench). Commands that
    need the array whole refuse a mapped layer (whole())."""

    def __init__(self, path, origin, mapped=None):
        self.mapped = os.path.getsize(path) > hm_window.MMAP_BYTES if mapped is None else bool(mapped)
        self.a = sharedfile.load(path) if self.mapped else np.load(path).astype(np.float64)   # (shared: a build may replace the file meanwhile)
        self.rows, self.cols = self.a.shape
        sc = os.path.join(os.path.dirname(os.path.abspath(path)), os.path.basename(path) + ".json")
        cells = json.load(open(sc)).get("cells", [1, 1]) if os.path.exists(sc) else [1, 1]
        self.width, self.depth = CELL * cells[0], CELL * cells[1]
        self.n = self.rows                               # (one cell: square, as before)
        self.px = self.width / (self.cols - 1)
        self.x0, self.z0 = origin

    def rc(self, x, z):
        return (self.z0 + self.depth - np.asarray(z)) / self.px, (np.asarray(x) - self.x0) / self.px

    def xz(self, r, c):
        return self.x0 + np.asarray(c) * self.px, self.z0 + self.depth - np.asarray(r) * self.px

    def contains(self, x, z):
        """Mask of the world points inside the heightmap's extent."""
        x, z = np.asarray(x), np.asarray(z)
        return (x >= self.x0) & (x <= self.x0 + self.width) & (z >= self.z0) & (z <= self.z0 + self.depth)

    def __call__(self, x, z):
        """World Y (bilinear)."""
        r, c = self.rc(x, z)
        r = np.clip(r, 0, self.rows - 1.001); c = np.clip(c, 0, self.cols - 1.001)
        r0, c0 = np.floor(r).astype(int), np.floor(c).astype(int)
        fr, fc = r - r0, c - c0
        a = self.a

        def g(i, j):
            return np.asarray(a[i, j], dtype=np.float64)           # the nodes of a mapped float32 map, exact; no copy of a float64 array
        h = ((g(r0, c0) * (1 - fc) + g(r0, c0 + 1) * fc) * (1 - fr) + (g(r0 + 1, c0) * (1 - fc) + g(r0 + 1, c0 + 1) * fc) * fr)
        return h + SEA

    def whole(self, what):
        """The whole map as float64, for the commands that need it; refuses a mapped layer."""
        if self.mapped:
            sys.exit("%s needs the whole heightmap in memory; this layer (%d x %d nodes) is memory-mapped. Use a smaller layer." % (
                what, self.rows, self.cols))
        return self.a

    def with_nodes(self, a):
        """The same map (extent, origin, node spacing) reading its nodes from `a` instead: an array of the same shape or a node source
        such as Overlay (the live ground: pads + sculpt, or a heightmap with baked blocks on top). Treated like a mapped layer (whole()
        refuses it)."""
        if tuple(a.shape) != (self.rows, self.cols):
            raise ValueError("node source %s for a %d x %d map" % (tuple(a.shape), self.rows, self.cols))
        h = copy.copy(self)
        h.a, h.mapped = a, True
        return h


class Overlay:
    """A heightmap's nodes as HM reads them (`shape`, `[r0:r1, c0:c1]` and `[rows, cols]` with index arrays, as float64) from a base
    array (in memory or memory-mapped, never written) with boxes of other values on top, applied in order: `put` replaces the nodes of
    a box (a baked block), `add` adds to them (a live sculpt delta). Nodes outside every box are the base's, bit for bit."""

    def __init__(self, base):
        self.base, self.shape, self.boxes = base, tuple(base.shape), []

    def put(self, r0, c0, arr):
        self.boxes.append((int(r0), int(c0), np.asarray(arr, np.float64), False))

    def add(self, r0, c0, arr):
        self.boxes.append((int(r0), int(c0), np.asarray(arr, np.float64), True))

    def __getitem__(self, key):
        r, c = key
        if isinstance(r, slice):
            r0, r1, _ = r.indices(self.shape[0])
            c0, c1, _ = c.indices(self.shape[1])
            out = np.array(self.base[r0:r1, c0:c1], dtype=np.float64)
            for b0, q0, arr, add in self.boxes:
                a0, a1 = max(r0, b0), min(r1, b0 + arr.shape[0])
                d0, d1 = max(c0, q0), min(c1, q0 + arr.shape[1])
                if a0 < a1 and d0 < d1:
                    src = arr[a0 - b0:a1 - b0, d0 - q0:d1 - q0]
                    if add:
                        out[a0 - r0:a1 - r0, d0 - c0:d1 - c0] += src
                    else:
                        out[a0 - r0:a1 - r0, d0 - c0:d1 - c0] = src
            return out
        r, c = np.broadcast_arrays(np.asarray(r), np.asarray(c))
        out = np.asarray(self.base[r, c], dtype=np.float64).copy()
        for b0, q0, arr, add in self.boxes:
            m = (r >= b0) & (r < b0 + arr.shape[0]) & (c >= q0) & (c < q0 + arr.shape[1])
            if m.any():
                v = arr[r[m] - b0, c[m] - q0]
                out[m] = out[m] + v if add else v
        return out


# ---------------------------------------------------------------- splines (Catmull-Rom, tension = w per control point)
def cat_eval(P, i, t, tau=0.5):
    p0, p1, p2, p3 = P[i - 1], P[i], P[i + 1], P[i + 2]
    m1, m2 = tau * (p2 - p0), tau * (p3 - p1)
    t2, t3 = t * t, t * t * t
    if np.ndim(t):                      # an array of t: one row per t, the same arithmetic per element as a scalar t
        t, t2, t3 = t[:, None], t2[:, None], t3[:, None]
    return (2 * t3 - 3 * t2 + 1) * p1 + (t3 - 2 * t2 + t) * m1 + (-2 * t3 + 3 * t2) * p2 + (t3 - t2) * m2


def cat_sample(P, step=2.0):
    """Points along a Catmull-Rom spline from P[1] to P[-2] (P includes the two tangent handles), about `step` m apart."""
    out = []
    for i in range(1, len(P) - 2):
        n = max(2, int(np.linalg.norm(P[i + 1] - P[i]) / step) + 1)
        out.append(cat_eval(P, i, np.linspace(0, 1, n, endpoint=False)))
    out.append(np.asarray(P[-2], float)[None])
    return np.concatenate(out)


def closed_dense(points, step=2.0):
    """Dense samples round a closed loop of control points."""
    P = np.asarray(points, float)
    Q = np.vstack([P[-1:], P, P[:2]])
    return cat_sample(Q, step)[:-1]


def arclen(p):
    return np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])


# ---------------------------------------------------------------- road networks (R2, docs/roads.md §3a)
# How the game sees a network (traced, docs/roads.md §3a): a junction is a graph node shared by every road object ending
# there (SRoadGraphNode EdgesOffset / EdgesCount into NodeEdges); a road passing through a junction is split into two
# objects / edges at it (vanilla: 757 T-junctions = a straight pair + a branch, all split); each object's 2nd / 2nd-to-last
# control point is the node. Dead ends (degree 1) make cars turn back on the same edge (NAIUtil::GetNextRoadByPreference
# 0x140694360). Turn splines at a node are built at run time from the incident roads (CAITrafficManager::GetJunctionData
# 0x140693400, needs every incident CRoad loaded and >= 4 control points), lanes are per edge (no lane links). The road
# pathfinder refuses a start and goal edge of different EdgeRegions (FUN_1410e2c30), so a joined network has one region id.
SNAP_MAX = 10.0                  # m: a junction moves a point at most this far onto its target (else the build refuses)


def curve_closed(cv):
    """Closed loop (the default, the schema-1 roads) or open polyline (`"closed": false`)."""
    return bool(cv.get("closed", True))


FOLLOW_SHOULDER = 1.5            # m: a terrain-following road smooths only this far past its strip (no bank)
FOLLOW_SAMPLE = 1.5              # m: radius of the ground sample under a terrain-following road's point
FOLLOW_BANK = 1.2                # m of bank per metre of cut / fill beside the strip (side slopes; flat across the strip)
CORRIDOR_BANK = 1.6              # the same for a road with its own heights (not terrain-following): its shoulder widens to this x the cut / fill
FOLLOW_PAD = 2.0                 # m: pad (1009: grows nothing) radius past the mesh; its 5.33 m ramp is centred 0.5 m further out
FOLLOW_CLEAR = 3.0               # m: no trees / baked plants this far past the mesh edge
FOLLOW_MAX_GRADE = 0.25         # BUGFIX-A2: a terrain-following road climbs at most 25 % between its points; steeper stretches of
                                 # the ground are graded (cut / filled by the corridor bake, banked like any follow road)
FOLLOW_STEP = 12.0               # m: control-point spacing of a terrain-following road (its spline must stay on the ground
                                 # between points; vanilla's Boom Island beach roads: 7-37 points)


def curve_follows(cv):
    """A road that lies on the natural ground (`"terrain": "follow"`): vanilla's beach roads and mountain tracks."""
    return cv.get("kind") == "road" and cv.get("terrain", "graded") == "follow"


def curve_bed(cv):
    """Terrain this far under the spline: the curve's `bed`, else 0.05 (graded) / 0 (follow: vanilla's ground = spline)."""
    return float(cv.get("bed", 0.0 if curve_follows(cv) else 0.05))


def base_cuts(cv):
    """Control-point indices where the curve is split into `segments` objects (graph nodes): a loop as r6_build.segments
    always did; an open polyline from its first to its last point."""
    m, k = len(cv["points"]), int(cv["segments"])
    if curve_closed(cv):
        return deck_free([round(i * m / k) for i in range(k)], cv)
    if m < 2:
        sys.exit("road %s: an open road needs at least 2 points" % cv.get("name"))
    k = max(1, min(k, m - 1))
    return deck_free(sorted({round(i * (m - 1) / k) for i in range(k + 1)}), cv)


def deck_free(cuts, cv):
    """No graph node strictly between a structure's end origins (C4): the deck stays one edge, so its broken-bridge obstacle
    (near mid-span) lies inside an edge (a node there is T = 0 / 1 and never joins the road, R4c)."""
    sts = cv.get("structures") or []
    if not sts:
        return cuts
    P = np.asarray(cv["points"], float)
    out = []
    for c in cuts:
        on = False
        for s in sts:
            t, d = struct_tl(s, P[c:c + 1, 0], P[c:c + 1, 2])
            on |= bool(1e-3 < t[0] < 1 - 1e-3 and d[0] < float(s.get("half", 12.0)) + 2.0)
        if not on:
            out.append(c)
    return out


def point_index(cv, at, what):
    """`start` / `end` (open roads) or a control-point index -> index into cv["points"]."""
    m = len(cv["points"])
    if at in ("start", "end"):
        if curve_closed(cv):
            sys.exit("road %s: %s %r: a closed road has no start / end (give a point index)" % (cv.get("name"), what, at))
        return 0 if at == "start" else m - 1
    if not isinstance(at, int) or isinstance(at, bool) or not (-m <= at < m):
        sys.exit("road %s: %s %r is not a point of its %d points" % (cv.get("name"), what, at, m))
    return at % m


# ---------------------------------------------------------------- structures (B1 bridges, contract C4 of docs/work-plans/wave3.md)
# A structure is a deck stretch the curve is laid on: {"a", "b": [x, y, z] (the deck's end origins at the road height), "deck_y",
# "width_scale", "half" (m: half the deck width)}. lay_on_structures() puts the curve on it (heightmap.curves); the corridor bake,
# the corridor sites and the road rules leave the stretch between a and b alone (on_structure()), so no bed is cut / filled across
# the gap and no road rule runs on the deck (vanilla: one edge over the bridge, its spline 0.1-0.9 m under the deck ends, B1 §3).
STRUCT_CAP = 16.0                # m: the bridge end cap; the curve runs level and straight this far past each end origin
STRUCT_REACH = 8.0               # m beyond the caps (along the deck axis): control points there belong to the stretch (removed);
                                 # the editor's deck road (40 m before end A, A, B, 40 m after B) keeps its two outer points
STRUCT_DECK_STEP = 48.0          # m: the deck between the end origins gets a control point at least this often (one span)
STRUCT_RAMP = (32.0, 64.0, 128.0, 256.0)   # m: approach points beyond each cap, towards the bank's next control point
# Why the extra points (G2, 2026-10-22: no AI car entered the deck): the game's road splines are uniform cardinal splines through the
# control points, so a 16 m cap segment between a 336 m approach and a 288 m deck got tangents of ~170 m: the curve overshot past
# the end origin and came back (graph edge length 55.5 m for a 16 m chord) and cars turned round there. Neighbouring segments within
# about 1:3 keep every edge's spline monotone along its chord (struct_spline_ok()).


def struct_spline_ok(points, closed=False):
    """True when the uniform Catmull-Rom spline through `points` (the game's road splines: cardinal, tension 0.5) moves forward
    along every segment's chord (no overshoot / doubling back), checked at 16 samples per segment."""
    P = np.asarray(points, float)[:, [0, 2]]
    n = len(P)
    for i in range(n - 1 + bool(closed)):
        p0, p1 = P[i - 1] if (i > 0 or closed) else P[i], P[i]
        p2 = P[(i + 1) % n]
        p3 = P[(i + 2) % n] if (i + 2 < n or closed) else p2
        c = p2 - p1
        L = float(np.hypot(*c))
        if L < 1e-6:
            continue
        tt = np.linspace(0, 1, 17)[:, None]
        q = 0.5 * ((2 * p1) + (-p0 + p2) * tt + (2 * p0 - 5 * p1 + 4 * p2 - p3) * tt ** 2 + (-p0 + 3 * p1 - 3 * p2 + p3) * tt ** 3)
        x = (q - p1) @ (c / L)
        if np.any(np.diff(x) < -1e-6) or x.min() < -1e-3 or x.max() > L + 1e-3:
            return False
    return True


def struct_profile(cv, reach=60.0, step=0.5):
    """Round 5 check: the road's height profile from each cap's outer end (STRUCT_CAP past the end origin: the cap itself bends
    down on purpose, its baked skinning) outward over `reach` m of approach, from the curve's own dense samples. Returns [(structure, side, worst dip m, worst kink m/m)] where a dip = how far the profile goes below
    the straight line between its ends' neighbours (a local low that comes back up), a kink = the largest change of slope between
    2 m steps. A smooth approach has dip ~0 and kink < 0.05."""
    cv = dict(cv, junctions=[])                  # the curve alone (its joins to other roads only move its end points)
    nets, _ = resolve([cv])
    D = curve_dense(cv, step, nets[0])
    out = []
    for s in cv.get("structures") or []:
        t, d = struct_tl(s, D[:, 0], D[:, 2])
        L = float(np.hypot(s["b"][0] - s["a"][0], s["b"][2] - s["a"][2]))
        c0, c1 = STRUCT_CAP / L, (reach + STRUCT_CAP) / L
        for side, sel in (("a", (t <= -c0) & (t > -c1)), ("b", (t >= 1 + c0) & (t < 1 + c1))):
            sel &= d < float(s.get("half", 12.0)) + 2.0
            if sel.sum() < 8:
                continue
            k = np.abs(np.where(side == "a", t, t - 1)[sel]) * L
            y = D[sel, 1]
            o = np.argsort(k)
            k, y = k[o], y[o]
            g = np.interp(np.arange(0, k.max(), 2.0), k, y)
            hull = np.maximum.accumulate(g)                  # from the end origin outward: a dip = below what came before and after
            back = np.maximum.accumulate(g[::-1])[::-1]
            dip = float(np.max(np.minimum(hull, back) - g)) if len(g) else 0.0
            kink = float(np.max(np.abs(np.diff(np.diff(g) / 2.0)))) if len(g) > 2 else 0.0
            out.append((s.get("bridge", "?"), side, round(dip, 3), round(kink, 4)))
    return out


def _ramp(cap, far, y_cap, ws_):
    """Approach points from a cap point towards the bank's next control point `far` (excluded), at STRUCT_RAMP distances while
    the rest stays at least as long as the last step; y interpolated cap -> far."""
    cap, far = np.asarray(cap, float), np.asarray(far, float)
    D = float(np.hypot(*(far - cap)[[0, 2]]))
    out = []
    for r in STRUCT_RAMP:
        if D - r < r * 0.5 or r > D * 0.8:
            break
        q = cap + (far - cap) * (r / D)
        out.append([float(q[0]), float(y_cap + (far[1] - y_cap) * r / D), float(q[2])])
    return out, [ws_] * len(out)


def _struct_frame(s):
    a, b = np.asarray(s["a"], float), np.asarray(s["b"], float)
    u = (b - a)[[0, 2]]
    L = float(np.hypot(*u))
    return a, b, u / max(L, 1e-9), L


def struct_tl(s, x, z):
    """(t along a -> b in deck lengths, lateral distance m) of points (x, z)."""
    a, _, u, L = _struct_frame(s)
    dx, dz = np.asarray(x, float) - a[0], np.asarray(z, float) - a[2]
    return (dx * u[0] + dz * u[1]) / L, np.abs(-dx * u[1] + dz * u[0])


def on_structure(cv, D):
    """True where a dense sample (x, _, z) of the curve lies on one of its structures (between the end origins)."""
    m = np.zeros(len(D), bool)
    for s in cv.get("structures") or []:
        t, d = struct_tl(s, D[:, 0], D[:, 2])
        m |= (t > 0.0) & (t < 1.0) & (d < float(s.get("half", 12.0)) + 2.0)
    return m


def lay_on_structures(cv, sts):
    """The curve with its control points on the deck of every structure in `sts` (C4): the points on the deck and within cap +
    STRUCT_REACH m of its ends (along its axis, inside its width + 20 m) are replaced by four level points cap - a - b - cap (straight: their Catmull-Rom
    tangents are colinear, so the spline runs straight over the deck and the caps), y = the structure's a / b height; per-point
    width scales (the structure's on a and b, the curve's own elsewhere); junction point indices remapped. Returns the new cv
    (a copy) or raises ValueError when the curve does not cross the deck."""
    if not sts:
        return cv
    cv = json.loads(json.dumps(cv))
    if curve_follows(cv):
        raise ValueError("%s %s crosses a bridge deck: a terrain-following road cannot (set its Terrain to graded)" % (
            cv.get("kind"), cv.get("name")))
    P = [list(map(float, p)) for p in cv["points"]]
    n0 = len(P)
    ws0 = [float(v) for v in cv.get("width_scales") or []]
    ws = [ws0[i % len(ws0)] if ws0 else float(cv.get("width_scale", 1.0)) for i in range(n0)]
    idx = list(range(n0))                       # original index of each current point (None = inserted)
    closed = curve_closed(cv)
    for s in sts:
        a, b, u, L = _struct_frame(s)
        e0 = (STRUCT_CAP + STRUCT_REACH) / L
        half = float(s.get("half", 12.0)) + 20.0
        A = np.asarray(P)
        t, d = struct_tl(s, A[:, 0], A[:, 2])
        drop = (t > -e0) & (t < 1 + e0) & (d < half)
        keep = [i for i in range(len(P)) if not drop[i]]
        if len(keep) < 2:
            raise ValueError("%s %s: no control points left off bridge %s's deck (it needs points on both banks)" % (
                cv.get("kind"), cv.get("name"), s.get("bridge", "?")))
        pairs = list(zip(keep, keep[1:])) + ([(keep[-1], keep[0])] if closed else [])
        hit = [(j, k) for j, k in pairs if (t[j] <= 0 <= 1 <= t[k] or t[k] <= 0 <= 1 <= t[j]) and d[j] < 200 and d[k] < 200]
        if len(hit) != 1:
            raise ValueError("%s %s does not cross bridge %s's deck once (its curve must run from one bank over both deck ends "
                             "to the other bank; %d crossings)" % (cv.get("kind"), cv.get("name"), s.get("bridge", "?"), len(hit)))
        j, k = hit[0]
        ya, yb = float(s["a"][1]), float(s["b"][1])
        wsc = float(s.get("width_scale", 1.0))
        jj, kk = (j, k) if t[j] < t[k] else (k, j)           # the kept point before end A / after end B
        yca, ycb = (float(v) for v in s.get("cap_y", [ya, yb]))     # round 6: just under each cap's outer-edge top (its model)
        la, lb = (float(v) for v in s.get("cap_len", [STRUCT_CAP, STRUCT_CAP]))   # the caps' lengths (16 m; static ramps 6 m)
        cap_a = [a[0] - u[0] * la, yca, a[2] - u[1] * la]
        cap_b = [b[0] + u[0] * lb, ycb, b[2] + u[1] * lb]
        n_deck = max(1, int(math.ceil(L / STRUCT_DECK_STEP - 1e-6)))
        deck = [[a[0] + (b[0] - a[0]) * i / n_deck, ya + (yb - ya) * i / n_deck, a[2] + (b[2] - a[2]) * i / n_deck]
                for i in range(n_deck + 1)]
        ra, ra_ws = _ramp(cap_a, P[jj], yca, ws[jj])
        rb, rb_ws = _ramp(cap_b, P[kk], ycb, ws[kk])
        ins = ra[::-1] + [cap_a] + deck + [cap_b] + rb
        ins_ws = ra_ws[::-1] + [ws[jj]] + [wsc] * len(deck) + [ws[kk]] + rb_ws
        if t[j] > t[k]:
            ins, ins_ws = ins[::-1], ins_ws[::-1]
        pos = keep.index(j) + 1
        P = [P[i] for i in keep]
        ws = [ws[i] for i in keep]
        idx = [idx[i] for i in keep]
        P[pos:pos] = ins
        ws[pos:pos] = ins_ws
        idx[pos:pos] = [None] * len(ins)
    gone = sorted(set(range(n0)) - {i for i in idx if i is not None})
    old2new = {o: n for n, o in enumerate(idx) if o is not None}
    for jn in cv.get("junctions") or []:
        at = jn.get("at")
        if isinstance(at, int) and not isinstance(at, bool):
            if at % n0 in gone:
                raise ValueError("%s %s: junction at point %d lies on a bridge deck" % (cv.get("kind"), cv.get("name"), at))
            jn["at"] = old2new[at % n0]
    cv["points"] = [[round(float(v), 3) for v in p] for p in P]
    if cv.get("kind") == "road" and (ws0 or any(v != 1.0 for v in ws)):
        cv["width_scales"] = ws
        cv.pop("width_scale", None)
    cv["structures"] = [dict(s) for s in sts]
    if cv.get("kind") == "road":         # round 4: not drawn between the end origins (the deck carries its own surface; vanilla's
        A_ = np.asarray(cv["points"], float)            # ribbon 0.3-0.6 m under the deck hung over a collapsed span, G2)
        on = np.zeros(len(A_), bool)
        for s in sts:
            t_, d_ = struct_tl(s, A_[:, 0], A_[:, 2])
            on |= (t_ > -1e-3) & (t_ < 1 + 1e-3) & (d_ < float(s.get("half", 12.0)) + 2.0)
        cv["opacities"] = [0 if o else 255 for o in on]
    cv["_point_map"] = {"n0": n0, "map": [old2new.get(i) for i in range(n0)]}
    return cv


# ---------------------------------------------------------------- bores (RD-11): road tunnels carved by the 3D sculpt (docs/roads.md §6g)
# Where a graded road runs deep under its ground (Europe's 12x slopes: cuts over 100 m), the build keeps the ground and bores the road
# through it instead: `bores` finds the stretches on the pads (the ground before any corridor), writes them into the curve (`"bores"`)
# and writes one sculpt-kernel "tunnel" stroke per bore (the op log format of docs/sculpt3d.md, the terrain step bakes it with the layer's
# own sculpt: the one carving path). The bake, the corridor sites and the road rules leave a bore's stretch alone, as a bridge deck's
# (off_ground()). The road object, its graph edge and its traffic stay as they are: the spline runs through the bore over its floor.
TUNNEL_FLOOR = 0.4          # the bore's flat floor this fraction of its radius under the axis (the kernel's tunnel `param`)
TUNNEL_ROCK = 6.0           # m of rock over the crown, across the bore's width and its 2 m margin, along the whole bore
TUNNEL_DEPTH = 30.0         # m: a stretch is bored only if the road would cut at least this deep somewhere in it
TUNNEL_MIN = 60.0           # m: shorter stretches stay cuts
TUNNEL_TRIM = 48.0          # m: no bore this close to the curve's ends or to another road / rail (junctions, crossings: plateau_m)
TUNNEL_STEP = 4.0           # m between a bore's dabs (the kernel's floor is straight between two dabs; 12 % grade = 0.5 m per dab)
TUNNEL_HARD = 0.6           # the stroke's hardness (blend r x 0.1 m at the walls, as the in-game tunnel tool)
TUNNEL_VOXEL = 0.5          # m: the kernel's default voxel; the layer's own strokes must use the same (steps/sculpt3d.py findings)
TUNNEL_PORTAL_PAD = 12.0    # m: the corridor sites (asphalt, pad, clearing) run this far into a bore: a corridor ending at the portal fades its asphalt
                            # over the road's last metres (Europe: 26-27 % grass under the mesh edge at 9 portals, rule VEG); under the roof the
                            # texels are bare anyway


def curve_tunnels(cv):
    """Does the build look for bores on this curve? Graded roads, unless the curve says `"tunnels": "off"` (absent / "auto" = yes)."""
    return cv.get("kind") == "road" and not curve_follows(cv) and cv.get("tunnels", "auto") != "off"


def bore_radius(cv, past=1.0):
    """The bore's radius: its flat floor (at TUNNEL_FLOOR x r under the axis) is the road's strip wide (mesh half width + `past` m each side, 1 =
    the bake's flat strip): r = (half + 1) / sqrt(1 - f^2). Asphalt 2 Lanes (12 m mesh): r 7.64 m, floor 14 m, crown 10.7 m over it."""
    return (curve_half_width(cv) + past) / math.sqrt(1.0 - TUNNEL_FLOOR ** 2)


def _frame(D):
    """Unit tangents and normals (x, z) of a dense centre line."""
    tg = np.gradient(D[:, [0, 2]], axis=0)
    tg = tg / (np.linalg.norm(tg, axis=1)[:, None] + 1e-9)
    return tg, np.stack([-tg[:, 1], tg[:, 0]], 1)


def _near_lines(lines, cell=64.0):
    """A point grid of centre lines for distance tests: {cell: (n, 3) array of x, z, line index}; lines = [(n, 2) points]."""
    grid = {}
    pts = [np.c_[q, np.full(len(q), i, float)] for i, q in enumerate(lines) if len(q)]
    if pts:
        pts = np.concatenate(pts)
        keys = np.floor(pts[:, :2] / cell).astype(np.int64)
        order = np.lexsort((keys[:, 1], keys[:, 0]))
        keys, pts = keys[order], pts[order]
        cut = np.flatnonzero(np.any(np.diff(keys, axis=0) != 0, axis=1)) + 1
        for ks, ps in zip(np.split(keys, cut), np.split(pts, cut)):
            grid[(int(ks[0, 0]), int(ks[0, 1]))] = ps
    return grid


def _within(grid, P, dist, skip=-1, cell=64.0):
    """True where a point of P (n, 2) lies within `dist` (<= cell) of a grid point of a line other than `skip`."""
    out = np.zeros(len(P), bool)
    if not grid:
        return out
    keys = np.floor(P / cell).astype(np.int64)
    for i, (kx, kz) in enumerate(keys):
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                g = grid.get((int(kx) + dx, int(kz) + dz))
                if g is not None and ((np.hypot(g[:, 0] - P[i, 0], g[:, 1] - P[i, 1]) < dist) & (g[:, 2] != skip)).any():
                    out[i] = True
                    break
            if out[i]:
                break
    return out


def bore_spans(hm, cv, D, others=None, me=-1):
    """[(k0, k1)] sample ranges [k0, k1) of the 1 m centre line D (curve_dense) that the road bores through: every sample has
    TUNNEL_ROCK m of the ground `hm` (the pads: no corridor yet) over the crown across the bore's width + 2 m, the stretch is at least
    TUNNEL_MIN m long and cuts at least TUNNEL_DEPTH m deep somewhere, and stays TUNNEL_TRIM m from the curve's ends and from `others`
    (a _near_lines grid of the curves' centre lines, `me` = this curve's index in it: junctions and crossings stay in the open)."""
    if not curve_tunnels(cv) or len(D) < 2:
        return []
    y = D[:, 1] - curve_bed(cv)                                        # the floor: the ground the bake would give the strip
    coarse = slice(None, None, 8)
    if float((hm(D[coarse, 0], D[coarse, 2]) - D[coarse, 1]).max()) < TUNNEL_DEPTH - 8.0:
        return []                                                       # (a quick no: Europe's 500 roads in seconds)
    r = bore_radius(cv)
    crown = (1.0 + TUNNEL_FLOOR) * r
    _, nrm = _frame(D)
    w = r + 2.0
    side = np.min([hm(D[:, 0] + o * nrm[:, 0], D[:, 2] + o * nrm[:, 1]) for o in np.linspace(-w, w, 7)], axis=0)
    ok = side - y >= crown + TUNNEL_ROCK
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(D[:, [0, 2]], axis=0).T))])
    if not curve_closed(cv):
        ok &= (s >= TUNNEL_TRIM) & (s <= s[-1] - TUNNEL_TRIM)
    cand = np.flatnonzero(ok)
    if len(cand) and others:
        ok[cand[_within(others, D[cand][:, [0, 2]], TUNNEL_TRIM, me)]] = False
    deep = hm(D[:, 0], D[:, 2]) - D[:, 1]
    out = []
    edges = np.flatnonzero(np.diff(np.r_[0, ok.astype(np.int8), 0]))
    for k0, k1 in zip(edges[0::2], edges[1::2]):
        if s[k1 - 1] - s[k0] >= TUNNEL_MIN and float(deep[k0:k1].max()) >= TUNNEL_DEPTH:
            out.append((int(k0), int(k1)))
    return out


def bore_of(cv, D, k0, k1):
    """The curve's record of one bore (`cv["bores"]`): its centre line at the road's height every TUNNEL_STEP m (both ends kept), radius,
    floor fraction. off_ground() reads the line; the stroke is written from it (bore_stroke)."""
    idx = np.unique(np.r_[np.arange(k0, k1, int(TUNNEL_STEP)), k1 - 1])
    return {"line": np.round(D[idx], 3).tolist(), "r": round(bore_radius(cv), 3), "floor": TUNNEL_FLOOR}


def bore_stroke(bore, D, k0, k1, cv, step=TUNNEL_STEP, **more):
    """The sculpt kernel's op-log record of a bore (docs/sculpt3d.md "Files"; tool tunnel, capsule): dabs every TUNNEL_STEP m along the
    road from r m before the portal to r m past the other (the round ends lie in the open cut), the axis TUNNEL_FLOOR x r over the floor
    (the floor = the road's bed, as the bake's strip). step: m between two dabs; more: keys of the record that differ (bed_strokes)."""
    r = bore["r"]
    a, b = max(0, k0 - int(math.ceil(r))), min(len(D), k1 + int(math.ceil(r)))
    idx = np.unique(np.r_[np.arange(a, b, int(step)), b - 1])
    tg, _ = _frame(D)
    up = D[idx, 1] - curve_bed(cv) + TUNNEL_FLOOR * r
    dabs = [[round(float(D[i, 0]), 3), round(float(u), 3), round(float(D[i, 2]), 3), round(float(tg[i, 0]), 4), 0.0, round(float(tg[i, 1]), 4)]
            for i, u in zip(idx, up)]
    X, Z = D[idx, 0], D[idx, 2]
    return {"v": 1, "vs": TUNNEL_VOXEL, "tool": "tunnel", "shape": "capsule", "falloff": "smooth", "r": r, "s": 1.0, "hard": TUNNEL_HARD,
            "param": TUNNEL_FLOOR, "bbox": [round(float(X.min()) - r, 2), round(float(Z.min()) - r, 2), round(float(X.max()) + r, 2),
                                           round(float(Z.max()) + r, 2)],
            "road": cv.get("name"), "dabs": dabs, **more}


BED_FLAG = 4                # the kernel's TUNNEL_BED: the stroke also fills under its floor
BED_PAST = 4.0              # m a bed is flat past the road's edge: the LOD 9 mesh has triangles of up to 8 m, and the game's collision and the drape of a road's
#                             first and last segment (RL_roads_live.md, GenerateRoad) use that mesh. With 1 m it fell away from 4 m off the centre line on, up to
#                             1.4 m at the road's edge, and a road's end hung down the rock's side (seen in the game, 2026-12-28)
BED_STEP = 1.0              # m between a bed's dabs: in a climbing bend each piece of floor is level across its own direction, so long pieces tilt


def bed_strokes(cvs, nets):
    """The strokes that plane the roads' strips into sculpted ground (the curves' `"beds"`, follow_curves): one tunnel stroke with BED_FLAG per bed, from
    a radius before it to a radius past it but not into a stretch under rock without a bed, [(curve index, op-log record)] in curve order. Where a road simply ends
    on the rock, the bed goes on BED_PAST m at the end's slope, as it does past the road's edges. They are replayed
    after the layer's own strokes (steps/sculpt3d.py, lt_live.py), which make the ground they lie in."""
    out = []
    nodes = collections.Counter(key for net in nets for key in net["keys"].values())
    for k, (cv, net) in enumerate(zip(cvs, nets)):
        if not cv.get("beds"):
            continue
        D = curve_dense(cv, 1.0, net)
        m = [_along(cv, [bed], D, ends=0.75) for bed in cv["beds"]]
        roof = in_bore(cv, D) & ~np.any(m, axis=0)
        r = round(bore_radius(cv, BED_PAST), 3)
        D, m, roof = _past_ends(cv, net, nodes, D, m, roof)
        for bed, m in zip(cv["beds"], m):
            for k0, k1 in zip(*np.flatnonzero(np.diff(np.r_[0, m.astype(np.int8), 0])).reshape(-1, 2).T):
                more = int(math.ceil(r))
                lo, hi = np.flatnonzero(roof[max(0, k0 - more):k0]), np.flatnonzero(roof[k1:k1 + more])
                lo = max(0, k0 - more) + int(lo[-1]) + 1 if len(lo) else 0
                hi = k1 + int(hi[0]) if len(hi) else len(D)
                st = bore_stroke({"r": r}, D[lo:hi], int(k0) - lo, int(k1) - lo, cv, BED_STEP, flags=BED_FLAG, vs=bed["vs"])
                out.append((k, st))
    return out


def _past_ends(cv, net, nodes, D, on, roof):
    """bed_strokes' samples with BED_PAST m more past each end of an open road that lies on a bed and that no other road goes on from: straight, at the
    end's slope. Without them the rock starts right behind the last bit of asphalt, and the terrain mesh cuts into it (seen in the game, 2026-12-29)."""
    if curve_closed(cv):
        return D, on, roof
    last = len(net["points"]) - 1
    joined = {point_index(cv, j.get("at"), "junction at") for j in cv.get("junctions") or []}
    for p in (last, 0):
        e, i = (len(D) - 1, len(D) - 2) if p else (0, 1)
        if p in joined or nodes[net["keys"].get(p)] > 1 or roof[e] or not any(m[e] for m in on):
            continue
        step = (D[e] - D[i]) / np.hypot(*(D[e] - D[i])[[0, 2]])
        more = D[e] + step * np.arange(1.0, BED_PAST + 1.0)[:, None]
        join = (lambda a, b: np.concatenate([a, b])) if p else (lambda a, b: np.concatenate([b[::-1], a]))
        D, roof = join(D, more), join(roof, np.zeros(len(more), bool))
        on = [join(m, np.full(len(more), m[-1 if p else 0])) for m in on]
    return D, on, roof


def has_bores(cv):
    """Does the curve have stretches under rock: RD-11 bores, or caves (a road through the layer's own 3D sculpt)?"""
    return bool(cv.get("bores") or cv.get("caves"))


def in_bore(cv, D):
    """True where a dense sample (x, _, z) of the curve lies in one of its bores (or caves): its nearest point on the bore's line is between the ends of
    it and lies within the road's strip + 2 m (the same test for any sampling of the curve, as on_structure's)."""
    return _along(cv, (cv.get("bores") or []) + (cv.get("caves") or []), D)   # (caves: under the layer's own 3D sculpt, sculpt3d_surface)


def under_rock(cv, D, ends=0.0):
    """True where a dense sample of the curve has the layer's own sculpted rock over it: its caves (dug into the 2D ground) and its arches (rock over the 2D
    ground). What the corridor sites paint would show on that rock (open_pieces). ends: so does one this close (m) to it."""
    return _along(cv, (cv.get("caves") or []) + (cv.get("arches") or []), D, ends=ends)


def on_sculpt(cv, D):
    """True where a dense sample of the curve lies on sculpted ground (its `"beds"`, sculpt3d_surface.Surfaces.beds), the beds' ends too (a road may
    end on the rock)."""
    return _along(cv, cv.get("beds") or [], D, ends=0.75)


def _along(cv, stretches, D, inset=0.0, ends=0.0):
    """True where a dense sample of the curve lies along one of `stretches` (records with a `line`), more than `inset` m from either end; see in_bore.
    ends: so does one this close (m) to it."""
    m = np.zeros(len(D), bool)
    w = curve_half_width(cv) + 2.0
    for bo in stretches:
        L = np.asarray(bo["line"], float)[:, [0, 2]]
        if len(L) < 2:
            continue
        A, V = L[:-1], np.diff(L, axis=0)
        ln = np.maximum((V ** 2).sum(1), 1e-12)
        cum = np.r_[0.0, np.cumsum(np.sqrt(ln))]
        P = D[:, [0, 2]]
        lo, hi = L.min(0) - w, L.max(0) + w
        near = np.flatnonzero((P[:, 0] >= lo[0]) & (P[:, 0] <= hi[0]) & (P[:, 1] >= lo[1]) & (P[:, 1] <= hi[1]))
        if not len(near):
            continue
        Q = P[near]
        t = np.clip((((Q[:, None, :] - A[None]) * V[None]).sum(2)) / ln[None], 0.0, 1.0)
        d = np.hypot(*(Q[:, None, :] - (A[None] + t[..., None] * V[None])).transpose(2, 0, 1))
        j = np.argmin(d, axis=1)
        sa = cum[j] + t[np.arange(len(Q)), j] * np.sqrt(ln[j])
        e = max(float(inset), 1e-3)
        dj = d[np.arange(len(Q)), j]
        m[near] |= (dj < w) & (sa > e) & (sa < cum[-1] - e) | (dj < ends)
    return m


def off_ground(cv, D):
    """Dense samples with no road ground of their own: on a bridge deck (on_structure) or in a bore (in_bore). The bake, the corridor sites and the
    road rules leave these stretches alone (the sites from another place on: open_pieces). The bake and the rules leave a stretch on sculpted ground
    alone too (on_sculpt); the sites do not: its road is the top, cleared and bare as any."""
    return on_structure(cv, D) | in_bore(cv, D)


def bore_curves(hm, cvs, nets, log=print):
    """The bores of every graded road of a resolved network on the ground `hm` (bore_spans on the pads): each curve's `"bores"` set (or
    removed when it has none), in place. Returns the tunnel strokes [(curve index, op-log record)] in curve order. The build's heightmap
    step (cmd_bores) and the editor's road check (tools/editor/road_check.py) both run this."""
    dense = [curve_dense(cv, 1.0, net) for cv, net in zip(cvs, nets)]
    others = _near_lines([d[::4][:, [0, 2]] for d in dense])
    out = []
    for k, cv in enumerate(cvs):
        spans = bore_spans(hm, cv, dense[k], others, k) if curve_tunnels(cv) else []
        bores = [bore_of(cv, dense[k], k0, k1) for k0, k1 in spans]
        for bo, (k0, k1) in zip(bores, spans):
            out.append((k, bore_stroke(bo, dense[k], k0, k1, cv)))
            D = dense[k]
            log(f"{cv.get('name')}: bore {k1 - k0} m from ({D[k0, 0]:.0f}, {D[k0, 2]:.0f}) to ({D[k1 - 1, 0]:.0f}, {D[k1 - 1, 2]:.0f}), "
                f"road {D[k0, 1]:.0f} -> {D[k1 - 1, 1]:.0f} m, r {bo['r']:.2f} m")
        if bores:
            cv["bores"] = bores
        else:
            cv.pop("bores", None)
    return out


def cmd_bores(hm_path, curves, opts):
    """bores <pads.npy> <curve.json>... --cell CX,CZ [--strokes OUT.jsonl]: bore_curves on the curve files: each file gets its `"bores"`
    (removed when none; rewritten in place like `follow`'s, and only when that changes it), OUT one tunnel stroke per bore (an op-log line,
    in curve order; an empty file when there is none). With `--beds OUT.jsonl` also the strokes of the roads on sculpted ground (bed_strokes), a file
    of their own: they are replayed after the layer's own strokes."""
    hm = HM(hm_path, cell_origin(opts))
    cvs, nets, _ = resolve_files(curves)
    strokes = bore_curves(hm, cvs, nets)
    for cp, cv in zip(curves, cvs):
        raw = json.load(open(cp))
        if raw.get("bores") != cv.get("bores"):
            if cv.get("bores"):
                raw["bores"] = cv["bores"]
            else:
                raw.pop("bores", None)
            with open(cp, "w") as fh:
                json.dump(raw, fh)
    beds = bed_strokes(cvs, nets)
    for key, rows in (("--strokes", strokes), ("--beds", beds)):
        if key in opts:
            with open(opts[key], "w", encoding="utf-8", newline="\n") as fh:
                fh.write(stroke_lines(rows))
    for k, st in beds:
        print(f"{cvs[k].get('name')}: {len(st['dabs']) * BED_STEP:.0f} m on sculpted ground, planed flat for the road")
    km = sum(len(st["dabs"]) for _, st in strokes) * TUNNEL_STEP / 1000
    print(f"bores: {len(strokes)} (about {km:.2f} km of strokes)")


def stroke_lines(strokes):
    """The op-log lines of [(curve index, record)]."""
    return "".join(json.dumps(st, separators=(",", ":")) + "\n" for _, st in strokes)


_graphs = {}


def graph_nodes(src, net="road"):
    """Nodes of a road graph for junction targets: src "vanilla" (the game's roadgraph, never dropzone) or a mod / build
    output folder holding global/roadgraph.roadgraphc (another project). net "sea" = the water graph instead (one ADF
    instance, no RoadInfos: the splines come from the CRoadObjects of global/water_roads.blo, ids without one get None).
    Returns (label, {edge id u64: (NodeA, NodeB, spline points or None, edge index)}, positions (float32 as decoded),
    degrees, regions per edge id)."""
    key = (src, net)
    if key not in _graphs:
        import r6_build
        gp = r6_build.WATER_GRAPH if net == "sea" else r6_build.ROAD_GRAPH
        if src == "vanilla":
            data, label = r6_build.vanilla(gp), "vanilla"
        else:
            p = os.path.join(r6_build.WS, src, gp)
            if not os.path.exists(p):
                sys.exit("junction target: no %s in %s" % (gp, src))
            data, label = open(p, "rb").read(), os.path.normcase(os.path.abspath(os.path.join(r6_build.WS, src)))
        if net == "sea":
            g = r6_build.load_adf(data)[2][0]
            splines = r6_build.water_splines() if src == "vanilla" else {}
            RI = None
        else:
            g, ex = r6_build.decode_graph(data)
            RI = ex["RoadInfos"]
        E, EM = g["Edges"], list(g["EdgeMap"])
        edges = {}
        for e, ed in enumerate(E):
            if RI is not None:
                sp = np.asarray(list(RI[e]["SplinePoints"]), float).reshape(-1, 4)[:, :3]
            else:
                sp = splines.get(EM[e])
            edges.setdefault(EM[e], (ed["NodeA"], ed["NodeB"], sp, e))
        pos = [tuple(float(v) for v in n["Position"]) for n in g["Nodes"]]
        deg = [n["EdgesCount"] for n in g["Nodes"]]
        _graphs[key] = (label, edges, pos, deg, list(g["EdgeRegions"]))
    return _graphs[key]


def parse_id(v):
    if isinstance(v, int):
        return v
    return int(str(v), 16)


def ext_target(to, who, net="road"):
    """A junction target outside the project: {"vanilla": <road graph id>, "end": "start"|"end"} or {"mod": <folder>,
    "object": <id>, "end": ...}. Ids are the u64 EdgeMap value (hex), as `r6_track.py roads-near` prints them. Only a road's
    ends are graph nodes; joining the middle of a road we don't own would need that road split (an edit of its object)."""
    src = "vanilla" if "vanilla" in to else to.get("mod")
    oid = to.get("vanilla", to.get("object"))
    if src is None or oid is None:
        sys.exit("%s: junction target %r: give {road, point}, {vanilla, end} or {mod, object, end}" % (who, to))
    label, edges, pos, deg, _ = graph_nodes(src, net)
    oid = parse_id(oid)
    if oid not in edges:
        sys.exit("%s: junction target %016X: no such road in the %s road graph" % (who, oid, label))
    end = to.get("end", "start")
    if end not in ("start", "end"):
        sys.exit("%s: junction target %016X: end must be start or end (the middle of a road we don't own is not a graph node; "
                 "split it with a base edit, M5)" % (who, oid))
    na, nb, sp, _ = edges[oid]
    node = na if end == "start" else nb
    nbr = None if sp is None else (sp[2] if end == "start" else sp[-3])    # target edge's inner point next to the node (C1 handle)
    return {"key": ("ext", label, node), "src": src, "node": node, "pos": pos[node], "deg": deg[node], "nbr": nbr}


def junction_far_message(cvs, i, c, cl, anchors, find, d):
    """What a designer can do about a junction whose point is too far from where it joins (BUGFIX-A: no indices of
    densified points, the road names, the place and the fix)."""
    cv = cvs[i]
    what = ("its start" if c == 0 else "its end" if c == len(cv["points"]) - 1 else "a point") if not curve_closed(cv) else "a point"
    p = np.asarray(cv["points"][c], float)
    others = [cvs[j].get("name") for j, _ in cl["members"] if j != i]
    to = "road %s" % others[0] if others else ("the outside road it joins" if cl["ext"] is not None else "its target")
    return ("road %s: %s at (%.0f, %.0f) is %.0f m from %s at (%.0f, %.0f) (a junction may move a point at most %g m): drag it "
            "onto that point on the map, or remove the junction (road properties > junctions)" % (
                cv.get("name"), what, p[0], p[2], d, to, cl["pos"][0], cl["pos"][2], SNAP_MAX))


def resolve(cvs, kind="road"):
    """The network of a set of curves (rails and roads of one build). Per curve: snapped points, cuts (control points that are
    graph nodes), the node key of each cut, and the end handles of open roads. Junctions (`"junctions": [{"at": "start" |
    "end" | i, "to": {"road": name, "point": "start" | "end" | j} | {"vanilla": id, "end"} | {"mod": dir, "object": id,
    "end"}}]`) join a point of this road to a point of another road of the build (that road is split there) or to an end of
    a road outside it; the point is moved onto its target (at most SNAP_MAX m). Returns (nets, classes): nets[i] = {"points",
    "cuts", "keys" {cut: class}, "handles" (h0, h1) or None, "group"}, classes[c] = {"pos", "ext", "members", "ends"}."""
    by_name = {}
    for i, cv in enumerate(cvs):
        if cv.get("kind") == kind and cv.get("name") is not None:
            by_name[cv["name"]] = i
    pts = [np.asarray(cv["points"], float).copy() for cv in cvs]
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb, key=repr)] = min(ra, rb, key=repr)
    cuts = [set(base_cuts(cv)) for cv in cvs]
    exts, anchors = {}, []
    for i, cv in enumerate(cvs):
        js = cv.get("junctions") or []
        if js and cv.get("kind") != kind:
            sys.exit("%s %s: junctions are for roads (rails: trains follow explicit looping routes, docs/roads.md §3a)" % (
                cv.get("kind"), cv.get("name")))
        if cv.get("kind") == "rail" and not curve_closed(cv):
            sys.exit("rail %s: rails are closed loops (open rails / branches: not traced, docs/roads.md §3a)" % cv.get("name"))
        for j in js:
            who = "road %s junction %r" % (cv.get("name"), j.get("at"))
            p = point_index(cv, j.get("at"), "junction at")
            cuts[i].add(p)
            to = j.get("to") or {}
            ref = "lane" if kind == "sea_lane" else "road"          # a sea lane names another lane: {"lane": name, "point": ...}
            if ref in to:
                if to[ref] not in by_name:
                    sys.exit("%s: no %s %r in this build" % (who, ref, to[ref]))
                t = by_name[to[ref]]
                q = point_index(cvs[t], to.get("point", "start"), "junction target point")
                if (t, q) == (i, p):
                    sys.exit("%s: joins itself" % who)
                cuts[t].add(q)
                union(("pt", i, p), ("pt", t, q))
                anchors.append((("pt", i, p), ("pt", t, q)))
            else:
                x = ext_target(to, who, "sea" if kind == "sea_lane" else "road")
                exts[x["key"]] = x
                union(("pt", i, p), x["key"])
                anchors.append((("pt", i, p), x["key"]))
    classes = {}
    for i, cv in enumerate(cvs):
        for c in sorted(cuts[i]):
            classes.setdefault(find(("pt", i, c)), {"members": [], "ext": None})["members"].append((i, c))
    for k, x in exts.items():
        cl = classes.setdefault(find(k), {"members": [], "ext": None})
        if cl["ext"] is not None and cl["ext"]["key"] != k:
            sys.exit("two outside roads' nodes %s and %s joined into one junction" % (cl["ext"]["key"], k))
        cl["ext"] = x
    # position of each junction: the outside node, else the first-named target point (declaration order)
    first_tgt = {}
    for a, b in anchors:
        first_tgt.setdefault(find(b), b)
    for r, cl in classes.items():
        if cl["ext"] is not None:
            cl["pos"] = np.asarray(cl["ext"]["pos"], float)
        else:
            tgt = first_tgt.get(r)
            i, c = (tgt[1], tgt[2]) if tgt else cl["members"][0]
            cl["pos"] = pts[i][c].copy()
        for i, c in cl["members"]:
            # horizontal distance: the editor's snap puts the end exactly on the target's X / Z, but each road's heights come
            # from the ground known when it was drawn (sea level before the first build), so y may differ by hundreds of m
            d = float(np.hypot(*(pts[i][c] - cl["pos"])[[0, 2]]))
            if d > SNAP_MAX:
                sys.exit(junction_far_message(cvs, i, c, cl, anchors, find, d))
            pts[i][c] = cl["pos"]
        # edge ends meeting here: 2 per point inside a road (or on a loop), 1 per open end, the outside node's own degree
        cl["ends"] = sum(1 if (not curve_closed(cvs[i]) and c in (0, len(pts[i]) - 1)) else 2 for i, c in cl["members"]) + (
            cl["ext"]["deg"] if cl["ext"] is not None else 0)
    # groups: curves joined to each other (their terrain corridors are baked as one union)
    gpar = list(range(len(cvs)))

    def gfind(x):
        while gpar[x] != x:
            gpar[x] = gpar[gpar[x]]
            x = gpar[x]
        return x
    for cl in classes.values():
        for i, _ in cl["members"][1:]:
            a, b = gfind(cl["members"][0][0]), gfind(i)
            if a != b:
                gpar[max(a, b)] = min(a, b)
    nets = []
    for i, cv in enumerate(cvs):
        P = pts[i]
        net = {"points": P, "cuts": sorted(cuts[i]), "keys": {c: find(("pt", i, c)) for c in cuts[i]}, "group": gfind(i),
               "handles": None}
        if not curve_closed(cv):
            hs = []
            for c, inner in ((0, 1), (len(P) - 1, len(P) - 2)):
                cl = classes[find(("pt", i, c))]
                other = None
                if cl["ends"] == 2:               # a plain continuation: tangent from the other road's next point (C1)
                    others = [(j, q) for j, q in cl["members"] if (j, q) != (i, c)]
                    if cl["ext"] is not None and not others:
                        other = cl["ext"]["nbr"]                # None: no spline known (water graph), straight on
                    elif len(others) == 1 and cl["ext"] is None:
                        j, q = others[0]
                        Q = pts[j]
                        other = Q[1] if q == 0 else Q[-2]
                hs.append(np.asarray(other, float) if other is not None else 2 * P[c] - P[inner])
            net["handles"] = tuple(hs)
        nets.append(net)
    return nets, classes


def net_segments(cv, net):
    """[(spline with its two tangent handles, inner control-point indices, cut a, cut b)] of one resolved curve. A loop
    without junctions gives exactly r6_build.segments (shared end points, C1 joints like vanilla's chains)."""
    P, cuts = net["points"], net["cuts"]
    m = len(P)
    out = []
    if curve_closed(cv):
        cc = cuts + [cuts[0] + m]
        for s in range(len(cuts)):
            idx = list(range(cc[s] - 1, cc[s + 1] + 2))
            out.append((P[[i % m for i in idx]], [i % m for i in range(cc[s], cc[s + 1] + 1)], cuts[s], cc[s + 1] % m))
        return out
    h0, h1 = net["handles"]
    for s in range(len(cuts) - 1):
        a, b = cuts[s], cuts[s + 1]
        before = P[a - 1] if a > 0 else h0
        after = P[b + 1] if b < m - 1 else h1
        out.append((np.vstack([before, P[a:b + 1], after]), list(range(a, b + 1)), a, b))
    return out


def curve_dense(cv, step, net=None):
    """Dense centre line of a curve: a loop as closed_dense (unchanged output), an open road from its first to its last
    point (with the network's end handles when given, else straight extensions)."""
    if curve_closed(cv) and net is None:
        return closed_dense(cv["points"], step)
    if curve_closed(cv):
        return closed_dense(net["points"], step)
    if net is None:
        net = resolve([dict(cv, junctions=[])])[0][0]
    h0, h1 = net["handles"]
    return cat_sample(np.vstack([h0, net["points"], h1]), step)


def curve_line(cv, step=1.0):
    """Dense xz polyline for drawing (PDA map, show): closed loops end on their first point, open roads don't."""
    d = curve_dense(cv, step)[:, [0, 2]]
    return np.vstack([d, d[:1]]) if curve_closed(cv) else d


def resolve_files(paths):
    """resolve() over curve json files (bake / sites / show see the whole build's network)."""
    cvs = [json.load(open(p)) for p in paths]
    nets, classes = resolve(cvs)
    return cvs, nets, classes


# ---------------------------------------------------------------- path design
def polar_loop(hm, mask, level, harmonics, inset, n=720):
    """Closed curve round `mask`: from the mask centroid, the outermost crossing of `level` m per angle, moved `inset` m
    towards the centre, then low-pass filtered (first `harmonics` Fourier terms of r(theta)) so it bends gently."""
    rr, cc = np.nonzero(mask)
    cx, cz = hm.xz(rr.mean(), cc.mean())
    th = np.linspace(0, 2 * np.pi, n, endpoint=False)
    rad = np.zeros(n)
    rmax = 2500.0
    s = np.arange(0, rmax, hm.px / 2)
    for k, t in enumerate(th):
        x, z = cx + s * np.cos(t), cz + s * np.sin(t)
        r, c = hm.rc(x, z)
        ok = (r >= 0) & (r < hm.rows - 1) & (c >= 0) & (c < hm.cols - 1)
        r, c = np.clip(r.astype(int), 0, hm.rows - 1), np.clip(c.astype(int), 0, hm.cols - 1)
        inside = ok & mask[r, c] & (hm.a[r, c] > level)
        idx = np.nonzero(inside)[0]
        rad[k] = s[idx.max()] if len(idx) else 0.0
    rad = np.maximum(rad - inset, 10.0)
    F = np.fft.rfft(rad)
    F[harmonics + 1:] = 0
    rs = np.fft.irfft(F, n)
    return np.stack([cx + rs * np.cos(th), cz + rs * np.sin(th)], 1), (cx, cz)


def resample_closed(xz, spacing):
    p = np.vstack([xz, xz[:1]])
    s = arclen(p)
    m = max(4, int(round(s[-1] / spacing)))
    t = np.linspace(0, s[-1], m, endpoint=False)
    return np.stack([np.interp(t, s, p[:, 0]), np.interp(t, s, p[:, 1])], 1)


def profile(hm, xz, spacing_dense, min_y, smooth_m, max_grade):
    """Track heights for a closed loop: terrain, smoothed (box filter over smooth_m, circular), floored at min_y, then
    grade-limited (forward/backward passes, so it never climbs/falls more than max_grade per metre)."""
    dense = closed_dense(np.column_stack([xz[:, 0], np.zeros(len(xz)), xz[:, 1]]), spacing_dense)
    y = hm(dense[:, 0], dense[:, 2])
    k = max(1, int(smooth_m / spacing_dense))
    ys = np.convolve(np.concatenate([y[-k:], y, y[:k]]), np.ones(2 * k + 1) / (2 * k + 1), "same")[k:-k]
    ys = np.maximum(ys, min_y)
    d = np.linalg.norm(np.diff(np.vstack([dense, dense[:1]])[:, [0, 2]], axis=0), axis=1)
    for _ in range(4):
        for i in range(1, len(ys)):
            ys[i] = min(max(ys[i], ys[i - 1] - max_grade * d[i - 1]), ys[i - 1] + max_grade * d[i - 1])
        for i in range(len(ys) - 2, -1, -1):
            ys[i] = min(max(ys[i], ys[i + 1] - max_grade * d[i]), ys[i + 1] + max_grade * d[i])
    return dense, ys


def curvature_radius(p):
    d = np.diff(np.vstack([p[-1:], p, p[:1]])[:, [0, 2]], axis=0)
    h = np.arctan2(d[:, 1], d[:, 0])
    dh = np.abs((np.diff(h) + np.pi) % (2 * np.pi) - np.pi)
    L = np.linalg.norm(d, axis=1)
    return (L[1:] + L[:-1]) / 2 / np.maximum(dh, 1e-9)


def cmd_path(kind, hm_path, out, opts):
    hm = HM(hm_path, cell_origin(opts))
    land = hm.whole("path") > 0.5
    lab = label(land)
    sizes = np.bincount(lab.ravel())
    sizes[0] = 0
    order = np.argsort(sizes)[::-1]
    main_id, islet_id = order[0], order[1]
    if kind == "rail":
        level = float(opts.get("--level", 25))
        harm = int(opts.get("--harmonics", 7))
        inset = float(opts.get("--inset", 0))
        xz, c = polar_loop(hm, lab == main_id, level, harm, inset)
        spacing, segs, half, shoulder = 120.0, 4, 5.0, 14.0
        min_y, smooth_m, grade = SEA + 8.0, float(opts.get("--smooth", 300)), float(opts.get("--grade", 0.03))
    else:
        level = float(opts.get("--level", 6))
        harm = int(opts.get("--harmonics", 4))
        inset = float(opts.get("--inset", 0))
        xz, c = polar_loop(hm, lab == islet_id, level, harm, inset)
        spacing, segs, half, shoulder = 30.0, 4, 4.5, 8.0
        min_y, smooth_m, grade = SEA + 2.5, float(opts.get("--smooth", 60)), float(opts.get("--grade", 0.08))
    ctrl = resample_closed(xz, spacing)
    dense, ys = profile(hm, ctrl, 2.0, min_y, smooth_m, grade)
    # control-point heights = the profile at the control points (dense samples start at ctrl[0], one block per span)
    per = len(dense) // len(ctrl)
    idx = [np.argmin(np.linalg.norm(dense[:, [0, 2]] - p, axis=1)) for p in ctrl]
    cy = ys[idx]
    pts = np.column_stack([ctrl[:, 0], cy, ctrl[:, 1]])
    D = closed_dense(pts, 2.0)
    terr = hm(D[:, 0], D[:, 2])
    R = curvature_radius(D)
    L = arclen(np.vstack([D, D[:1]]))[-1]
    grade_real = np.abs(np.diff(D[:, 1])) / np.maximum(np.linalg.norm(np.diff(D[:, [0, 2]], axis=0), axis=1), 1e-6)
    print(f"{kind}: centre ({c[0]:.0f}, {c[1]:.0f}), {len(pts)} control points, length {L:.0f} m, "
          f"Rmin {np.percentile(R, 0.5):.0f} m (0.5 %), max grade {grade_real.max():.3f}, "
          f"cut max {np.max(terr - D[:, 1]):.1f} m, fill max {np.max(D[:, 1] - terr):.1f} m, "
          f"Y {D[:, 1].min() - SEA:.1f}..{D[:, 1].max() - SEA:.1f} m above sea")
    for ax, az, nm in load_avoid(opts):
        d = np.min(np.hypot(D[:, 0] - ax, D[:, 2] - az))
        print(f"  {nm}: {d:.0f} m from the centre line" + ("  <-- TOO CLOSE" if d < half + shoulder + 25 else ""))
    json.dump({"kind": kind, "points": np.round(pts, 3).tolist(), "segments": segs, "half_width": half,
               "shoulder": shoulder}, open(out, "w"), indent=1)
    print("wrote", out)


def label(mask):
    """4-connected components (no scipy): run-length union-find over rows."""
    h, w = mask.shape
    lab = np.zeros(mask.shape, np.int32)
    parent = [0]

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    prev = []
    for r in range(h):
        row = mask[r]
        d = np.diff(np.concatenate([[0], row.astype(np.int8), [0]]))
        starts, ends = np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]
        cur = []
        j = 0
        for s, e in zip(starts, ends):
            lid = len(parent); parent.append(lid)
            while j < len(prev) and prev[j][1] <= s:
                j += 1
            k = j
            while k < len(prev) and prev[k][0] < e:
                a, b = find(prev[k][2]), find(lid)
                parent[max(a, b)] = min(a, b)
                k += 1
            cur.append((s, e, lid))
            lab[r, s:e] = lid
        prev = cur
    roots = np.array([find(i) for i in range(len(parent))])
    _, comp = np.unique(roots, return_inverse=True)
    return comp[lab].astype(np.int32)


# ---------------------------------------------------------------- terrain corridor
def follow_shoulders(hm, D, half):
    """Bank width per centre-line sample of a terrain-following road: the strip (half + 1 m each side) is flat across, so on a
    side slope the ground beside it is cut / filled by dy; the bank is FOLLOW_BANK m per metre of that (at least
    FOLLOW_SHOULDER), the largest within +-6 m along the road so it does not flicker (a pinch: a bank that starts and stops)."""
    tg = np.gradient(D[:, [0, 2]], axis=0)
    tg = tg / (np.linalg.norm(tg, axis=1)[:, None] + 1e-9)
    nx, nz = -tg[:, 1], tg[:, 0]
    e = half + 1.0
    dy = np.maximum(np.abs(hm(D[:, 0] + e * nx, D[:, 2] + e * nz) - D[:, 1]),
                    np.abs(hm(D[:, 0] - e * nx, D[:, 2] - e * nz) - D[:, 1]))
    need = np.maximum(FOLLOW_SHOULDER, FOLLOW_BANK * dy)
    k = 6
    pad = np.concatenate([np.full(k, need[0]), need, np.full(k, need[-1])])
    return np.max([pad[i:i + len(need)] for i in range(2 * k + 1)], axis=0)


JOB_BLOCKS = 8          # touched blocks per worker at least: fewer and the bake stays in one process (a worker starts in about a second)
BLOCK = 1024            # nodes per side of a bake block (RD-1: 256 / 1,024 / 2,048 took 0.56 / 0.66 / 0.99 GB private on 249 km of road)


class CorridorMember:
    """One centre line prepared for the bake: what the sample loop needs per sample (bank width, height rule, bridge decks) and the
    window of nodes each sample reaches (rows r0:r1, columns c0:c1)."""

    def __init__(self, hm, cv, D):
        self.D = D
        self.half = curve_half_width(cv)
        self.bed = curve_bed(cv)
        self.follow = curve_follows(cv)
        if self.follow:
            self.shs = follow_shoulders(hm, D, self.half)       # the road lies on the ground: a bank only where it is cut / filled
            # a following road climbs: a pixel takes the spline's height at the foot of its perpendicular (the nearest sample's
            # height plus the slope times the distance along the road), not the nearest sample's (up to 0.5 m x slope off)
            tg = np.gradient(D, axis=0)
            nrm = np.linalg.norm(tg[:, [0, 2]], axis=1) + 1e-9
            self.slope, self.tx, self.tz = tg[:, 1] / nrm, tg[:, 0] / nrm, tg[:, 2] / nrm
        else:
            # per sample: shoulder widens with the cut/fill depth there (bank slope 1:CORRIDOR_BANK, about 32 degrees)
            dy = np.abs(hm(D[:, 0], D[:, 2]) - D[:, 1])
            self.shs = np.maximum(cv["shoulder"], CORRIDOR_BANK * dy)
        self.deck = off_ground(cv, D) | on_sculpt(cv, D)        # C4: no bed across a bridge deck (the gap stays as it is), RD-11: nor in a bore, nor on sculpted ground
        rw = np.ceil((self.half + 1.0 + self.shs) / hm.px).astype(np.int64) + 1
        r, c = hm.rc(D[:, 0], D[:, 2])
        ri, ci = np.trunc(r).astype(np.int64), np.trunc(c).astype(np.int64)
        self.r0, self.r1 = np.maximum(0, ri - rw), np.minimum(hm.rows, ri + rw + 2)
        self.c0, self.c1 = np.maximum(0, ci - rw), np.minimum(hm.cols, ci + rw + 2)

    def rows(self):
        """Per sample (a row each) everything block_fields reads of it besides the member's scalars: position, bank width, deck, and a
        following road's slope frame. curve_diff compares two members by these rows."""
        cols = [self.D, self.shs[:, None], self.deck[:, None].astype(np.float64)]
        if self.follow:
            cols += [self.slope[:, None], self.tx[:, None], self.tz[:, None]]
        return np.ascontiguousarray(np.hstack(cols), dtype=np.float64)

    def windows(self, mask=None):
        """(r0, r1, c0, c1) arrays of the samples a bake applies (not on a bridge deck, a window inside the map); `mask`: of those samples only."""
        ok = (self.r0 < self.r1) & (self.c0 < self.c1) & ~self.deck
        if mask is not None:
            ok &= mask
        return self.r0[ok], self.r1[ok], self.c0[ok], self.c1[ok]


def block_fields(hm, m, idx, b0, b1, c0, c1):
    """Per node of the block rows b0:b1, cols c0:c1: weight (1 on the strip + 1 m, smoothstep to 0 at the bank's foot), height of
    the nearest centre-line sample, distance to it; for the samples `idx` (ascending: a tie goes to the first) of member m."""
    shape = (b1 - b0, c1 - c0)
    best_w, best_y, best_d = np.zeros(shape), np.zeros(shape), np.full(shape, np.inf)
    half, D, shs = m.half, m.D, m.shs
    for k in idx:
        if m.deck[k]:
            continue
        r0, r1, q0, q1 = max(m.r0[k], b0), min(m.r1[k], b1), max(m.c0[k], c0), min(m.c1[k], c1)
        if r0 >= r1 or q0 >= q1:
            continue                              # outside the block (or the cell: a road joining another island / vanilla land)
        p, s_ = D[k], shs[k]
        gx, gz = hm.xz(np.arange(r0, r1)[:, None], np.arange(q0, q1)[None, :])
        d = np.hypot(gx - p[0], gz - p[2])
        t = np.clip((d - half - 1.0) / s_, 0, 1)
        w = 1 - t * t * (3 - 2 * t)
        sl = (slice(r0 - b0, r1 - b0), slice(q0 - c0, q1 - c0))
        sub = best_w[sl]
        np.maximum(sub, w, out=sub)
        sd = best_d[sl]
        mk = (d < sd) & (w > 0)
        sd[mk] = d[mk]
        if m.follow:
            best_y[sl][mk] = (p[1] + m.slope[k] * ((gx - p[0]) * m.tx[k] + (gz - p[2]) * m.tz[k]))[mk]
        else:
            best_y[sl][mk] = p[1]
    return best_w, best_y, best_d


def corridor_fields(hm, cv, D):
    """block_fields over the whole map (a small layer): weight, height and distance per node."""
    hm.whole("corridor_fields")                                # refuses a mapped layer: use BakePlan
    return block_fields(hm, CorridorMember(hm, cv, D), np.arange(len(D)), 0, hm.rows, 0, hm.cols)


def bake_steps(nets):
    """The bake's steps in the order of the curves: a junction group is one step at the place of its first curve (the union of its
    corridors), a lone curve its own. Lists of curve indices."""
    groups = {}
    for i, n in enumerate(nets):
        groups.setdefault(n["group"], []).append(i)
    steps, done = [], set()
    for gi in range(len(nets)):
        g = groups[nets[gi]["group"]]
        if len(g) > 1:
            if gi in done:
                continue
            done.update(g)
            steps.append(g)
        else:
            steps.append([gi])
    return steps


def bake_dense(cv, net, alone):
    """The centre line the bake samples (1 m): a closed loop baked on its own (a step of one curve, no junctions) round its own
    points, anything else along the resolved network's points and end handles."""
    if alone and curve_closed(cv) and not cv.get("junctions"):
        return closed_dense(np.asarray(cv["points"], float), 1.0)
    return curve_dense(cv, 1.0, net)


def bake_members(hm, cvs, nets, prev=None):
    """{curve index: CorridorMember} of every curve, as the bake makes them (BakePlan's default). prev = (cvs, nets, members) of an
    earlier version of the network on the SAME ground: a curve that is the same there (same_curve) and baked the same way (a step of its
    own or not: bake_dense) keeps that member object, which tells curve_diff that its samples did not change."""
    old = {}
    if prev is not None:
        pcv, pnet, pmem = prev
        palone = {i: len(st) == 1 for st in bake_steps(pnet) for i in st}
        for i, cv in enumerate(pcv):
            if i in pmem:
                old.setdefault(cv.get("name"), []).append((cv, pnet[i], palone[i], pmem[i]))
    out = {}
    for st in bake_steps(nets):
        for i in st:
            alone = len(st) == 1
            hit = next((m for cv, net, al, m in old.get(cvs[i].get("name"), ())
                        if al == alone and same_curve((cv, net), (cvs[i], nets[i]))), None)
            out[i] = hit if hit is not None else CorridorMember(hm, cvs[i], bake_dense(cvs[i], nets[i], alone))
    return out


class BakePlan:
    """The corridor bake as a loop over blocks of `block` x `block` nodes (RD-1, docs/work-plans/europe-roads.md). A node's value
    after the bake depends only on its own earlier values and on the samples that reach it, so applying the steps in the same
    order block by block gives the bytes of one pass over the whole map, whatever the cut. The map stays read-only (HM, mapped when
    big); memory is a few blocks plus the samples (about 0.17 GB per million), not the layer.

    curves: curve json paths, or the curve dicts themselves (then `nets` may give their resolve() result). members: {curve index:
    CorridorMember} the caller has (RL: a window bakes with the members of the curves that reach it, cached by the live worker); the
    steps stay those of the whole network, a curve without a member adds nothing, so the blocks those members reach bake to the bytes
    of the whole bake. None = every curve's member, made here."""

    def __init__(self, hm, curves, block=BLOCK, nets=None, members=None):
        self.hm, self.block = hm, block
        if curves and isinstance(curves[0], dict):
            self.cvs = list(curves)
            if nets is None:
                nets, _ = resolve(self.cvs)
        else:
            self.cvs, nets, _ = resolve_files(curves)
        self.steps = bake_steps(nets)
        self.members = dict(members) if members is not None else bake_members(hm, self.cvs, nets)
        self.work = self.index()

    def index(self):
        """{(block row, block col): {step: {curve: ascending sample indices}}} for the samples whose window touches the block."""
        hm, B = self.hm, self.block
        ncol = (hm.cols - 1) // B + 1
        work = {}

        def add(br, bc, si, i, ks):
            work.setdefault((br, bc), {}).setdefault(si, {}).setdefault(i, []).append(ks)
        for si, st in enumerate(self.steps):
            for i in st:
                m = self.members.get(i)
                if m is None:
                    continue
                br0, br1 = m.r0 // B, (m.r1 - 1) // B
                bc0, bc1 = m.c0 // B, (m.c1 - 1) // B
                valid = (m.r0 < m.r1) & (m.c0 < m.c1) & ~m.deck
                one = valid & (br0 == br1) & (bc0 == bc1)
                sel = np.flatnonzero(one)
                if len(sel):
                    key = br0[sel] * ncol + bc0[sel]
                    order = np.argsort(key, kind="stable")          # stable: a block's samples stay in ascending order
                    sel, key = sel[order], key[order]
                    for part in np.split(sel, np.flatnonzero(np.diff(key)) + 1):
                        add(int(br0[part[0]]), int(bc0[part[0]]), si, i, part)
                for k in np.flatnonzero(valid & ~one):              # a window across a block border: every block it touches
                    for br in range(int(br0[k]), int(br1[k]) + 1):
                        for bc in range(int(bc0[k]), int(bc1[k]) + 1):
                            add(br, bc, si, i, np.array([k]))
        for w in work.values():
            for s in w.values():
                for i in s:
                    s[i] = np.sort(np.concatenate(s[i]))
        return work

    def box(self, key):
        """(b0, b1, c0, c1): the rows and columns of block `key`."""
        hm, B = self.hm, self.block
        return key[0] * B, min((key[0] + 1) * B, hm.rows), key[1] * B, min((key[1] + 1) * B, hm.cols)

    def bake_block(self, key):
        """((b0, b1, c0, c1), the block's nodes after every step as float64, {step: (nodes in the corridor, largest change, sum of
        changes inside, deepest cut, highest fill)})."""
        hm = self.hm
        b0, b1, c0, c1 = self.box(key)
        a = np.asarray(hm.a[b0:b1, c0:c1], dtype=np.float64)
        stats = {}
        for si in sorted(self.work[key]):
            st, have = self.steps[si], self.work[key][si]
            if len(st) > 1:
                # joined roads (junctions): one corridor, the union: weight = max, height and bed from the nearest centre line
                # of any of them, so the beds meet without one road's bank cutting into the other's strip
                W = Y = Dm = BED = None
                for i in st:
                    if i not in have:
                        continue                    # none of this curve's samples reaches the block: w = 0 here, it changes nothing
                    w, y, d = block_fields(hm, self.members[i], have[i], b0, b1, c0, c1)
                    bed = self.members[i].bed
                    if W is None:
                        W, Y, Dm, BED = w, y, d, np.full(w.shape, bed)
                        continue
                    mk = (d < Dm) & (w > 0)
                    Y = np.where(mk, y, Y)
                    BED = np.where(mk, bed, BED)
                    Dm = np.where(mk, d, Dm)
                    W = np.maximum(W, w)
                target = Y - SEA - BED
            else:
                i = st[0]
                W, Y, _ = block_fields(hm, self.members[i], have[i], b0, b1, c0, c1)
                target = Y - SEA - self.members[i].bed          # ground just under the strip: the player and wheels stand on the terrain
            inside = W > 0
            new = np.where(inside, a + (target - a) * W, a)
            ch = np.abs(new - a)
            stats[si] = (int(inside.sum()), float(ch.max()), float(ch[inside].sum()), float(max((a - new).max(), 0.0)),
                         float(max((new - a).max(), 0.0)))
            a = new
        return (b0, b1, c0, c1), a, stats

    def run(self, out, keys):
        """Bake the blocks `keys` into the map file `out` (a copy of the pads, opened r+: untouched nodes stay as copied). Returns the
        per-step statistics, summed over the blocks."""
        mm = np.load(out, mmap_mode="r+")
        total = {}
        for key in keys:
            (b0, b1, c0, c1), a, stats = self.bake_block(key)
            mm[b0:b1, c0:c1] = a.astype(np.float32)
            for si, s in stats.items():
                t = total.get(si, (0, 0.0, 0.0, 0.0, 0.0))
                total[si] = (t[0] + s[0], max(t[1], s[1]), t[2] + s[2], max(t[3], s[3]), max(t[4], s[4]))
        mm.flush()
        del mm
        return total


def _bake_worker(hm_path, out, curves, origin, block, part, parts):
    """One bake worker (a spawned process): its own plan, every `parts`-th block from `part`."""
    plan = BakePlan(HM(hm_path, origin), curves, block)
    return plan.run(out, sorted(plan.work)[part::parts])


def copy_pads(src, out):
    """`out` = the pads map as float32: a file copy when it already is one (same bytes as np.save of its array), else converted."""
    a = np.load(src, mmap_mode="r")
    if a.dtype == np.float32 and a.flags.c_contiguous:
        del a
        shutil.copyfile(src, out)
        return
    mm = np.lib.format.open_memmap(out, mode="w+", dtype=np.float32, shape=a.shape)
    for r in range(0, a.shape[0], BLOCK):
        mm[r:r + BLOCK] = np.asarray(a[r:r + BLOCK], dtype=np.float32)
    mm.flush()


def cmd_bake(hm_path, out, curves, opts):
    """Cut / fill the corridors of `curves` into a copy of the heightmap `hm_path` (the pads) at `out`, block by block (BakePlan).
    --jobs N: that many processes share the blocks (default 1); --block: nodes per block side. --from PREV --was CURVES: from an earlier
    bake instead (cmd_rebake)."""
    if "--from" in opts:
        return cmd_rebake(hm_path, out, curves, opts)
    hm = HM(hm_path, cell_origin(opts))
    plan = BakePlan(hm, curves, int(opts.get("--block", BLOCK)))
    keys = sorted(plan.work)
    copy_pads(hm_path, out)
    jobs = min(max(1, int(opts.get("--jobs", 1))), len(keys) // JOB_BLOCKS)       # a few blocks cost less than a worker's start
    jobs = max(jobs, 1)
    if jobs > 1:
        import concurrent.futures
        import multiprocessing
        origin = (hm.x0, hm.z0)
        with concurrent.futures.ProcessPoolExecutor(jobs - 1, mp_context=multiprocessing.get_context("spawn")) as ex:
            futs = [ex.submit(_bake_worker, hm_path, out, list(curves), origin, plan.block, j, jobs) for j in range(1, jobs)]
            parts = [plan.run(out, keys[0::jobs])] + [f.result() for f in futs]
    else:
        parts = [plan.run(out, keys)]
    total = {}
    for p in parts:
        for si, s in p.items():
            t = total.get(si, (0, 0.0, 0.0, 0.0, 0.0))
            total[si] = (t[0] + s[0], max(t[1], s[1]), t[2] + s[2], max(t[3], s[3]), max(t[4], s[4]))
    for si, st in enumerate(plan.steps):
        n, big, tot, cut, fill = total.get(si, (0, 0.0, 0.0, 0.0, 0.0))
        if len(st) > 1:
            print(f"junction group {[plan.cvs[i].get('name') for i in st]}: {n} px in the corridor, max change {big:.1f} m, "
                  f"cut {cut:.1f} m, fill {fill:.1f} m")
        else:
            print(f"{curves[st[0]]}: {n} px in the corridor, max change {big:.1f} m, "
                  f"mean {tot / n if n else 0:.2f} m, cut {cut:.1f} m, fill {fill:.1f} m")
    print("wrote", out)


REBAKE_BLOCK = 256      # nodes per block side of a re-bake (cmd_rebake): small blocks bake few nodes again; any size gives the same bytes (RD-1)


def cmd_rebake(hm_path, out, curves, opts):
    """bake --from PREV --was CURVES [--changes FILE]: the bake of `curves` on the pads `hm_path`, made from PREV, the bake of the curves
    CURVES (`@list.txt`, or one curve file) on the same pads (RL-8: the heightmap step's last output and its curves). Only the
    blocks the changed samples reach (curve_diff(...).blocks) are baked again (or go back to the pads where no corridor reaches them
    any more), so the bytes are those of cmd_bake. Written as a new file (out.tmp, then replaced: build files may be hard links, and
    PREV may be `out` itself). --changes: what changed (CurveDiff.record), for the road rules and locked.png; --block: block size."""
    t0 = time.time()
    hm = HM(hm_path, cell_origin(opts))
    block = int(opts.get("--block", REBAKE_BLOCK))
    ocv, onet, ocl = resolve_files(expand_lists([opts["--was"]]))
    ncv, nnet, ncl = resolve_files(curves)
    old = BakePlan(hm, ocv, block, nets=onet)
    new = BakePlan(hm, ncv, block, nets=nnet, members=bake_members(hm, ncv, nnet, prev=(ocv, onet, old.members)))
    diff = curve_diff((ocv, onet, ocl), (ncv, nnet, ncl), members=(old.members, new.members))
    keys = set(old.work) | set(new.work)
    dirty = sorted(diff.blocks(block))
    prev, tmp = opts["--from"], out + ".tmp"
    pv = np.load(prev, mmap_mode="r")
    if pv.shape != (hm.rows, hm.cols) or pv.dtype != np.float32:
        sys.exit("bake --from %s: %s %s, not the pads' %d x %d float32 map" % (prev, pv.shape, pv.dtype, hm.rows, hm.cols))
    shutil.copy2(prev, tmp)                     # CopyFile2 on Windows (about 2 s for Europe's 4.3 GB); the time is set new below
    mm = np.load(tmp, mmap_mode="r+")
    boxes, nodes = [], 0
    for k in dirty:
        if k in new.work:
            (b0, b1, c0, c1), a, _ = new.bake_block(k)
        else:                                   # no corridor reaches the block any more: the pads, as cmd_bake's copy leaves them
            b0, b1, c0, c1 = new.box(k)
            a = hm.a[b0:b1, c0:c1]
        a = np.asarray(a).astype(np.float32)
        d = a != pv[b0:b1, c0:c1]
        if d.any():
            r, c = np.flatnonzero(d.any(1)), np.flatnonzero(d.any(0))
            x0, z1 = hm.xz(b0 + r[0], c0 + c[0])
            x1, z0 = hm.xz(b0 + r[-1], c0 + c[-1])
            boxes.append([float(x0), float(z0), float(x1), float(z1)])
            nodes += int(d.sum())
            mm[b0:b1, c0:c1] = a
    mm.flush()
    del mm, pv
    os.utime(tmp)                               # a new file: srckey's stat-keyed hashes must not take it for PREV (copy2 copied its time)
    sharedfile.make_room(out)                   # (the live worker may map the installed heightmap: its view stays, §11)
    os.replace(tmp, out)
    ch = diff.record(nodes=boxes)
    if "--changes" in opts:
        with open(opts["--changes"], "w", encoding="utf-8") as fh:
            json.dump(ch, fh)
    print("re-bake from %s: %d of %d blocks (%d nodes per side) baked again, %d nodes changed; curves changed: %s (%.1f s)" % (
        prev, len(dirty), len(keys), block, nodes, ", ".join(ch["curves"]) or "none", time.time() - t0))
    print("wrote", out)


def corridor_line(cv, net, step=3.0):
    """The centre line a curve's terrain corridor is measured from (cmd_sites, terrain_locked): a loop without junctions round its own points,
    anything else along the network's line; an open road there and back again (terrain_sites measures the distance to a closed line, so the
    closing segment must lie on the road)."""
    if curve_closed(cv) and not cv.get("junctions"):
        return closed_dense(np.asarray(cv["points"], float), step)
    D = curve_dense(cv, step, net)
    return D if curve_closed(cv) else np.vstack([D, D[-2:0:-1]])


GEOMETRY = ("points", "junctions", "pins", "sculpt3d")      # curve keys whose change shows in the resolved line; any other key changes the whole corridor


def rows_only(A, B):
    """Per row of the 2-D array A: True where B has no byte-equal row. The one test of "what changed" between two versions (a member's
    bake samples, a corridor line's segments: curve_diff). Bytes are stricter than values (-0.0 / 0.0), so the answer is never too small."""
    A = np.ascontiguousarray(A, dtype=np.float64)
    B = np.ascontiguousarray(B, dtype=np.float64)
    if not len(B) or B.shape[1:] != A.shape[1:]:
        return np.ones(len(A), bool)
    have = {r.tobytes() for r in B}
    return np.fromiter((r.tobytes() not in have for r in A), bool, len(A))


def _first_rows(R, keep):
    """The distinct rows of R where `keep`, in the order of their first occurrence (as bytes)."""
    seen, out = set(), []
    for r in R[keep]:
        b = r.tobytes()
        if b not in seen:
            seen.add(b)
            out.append(b)
    return out


def segment_rows(L):
    """The segments of the closed line L (x, z; segment i joins points i and i + 1, the last one closes the loop as terrain_sites measures
    it) as rows (x, z of one end, x, z of the other), the ends in sorted order: a segment is the same either way round."""
    A, B = L, np.roll(L, -1, 0)
    swap = ((B[:, 0] < A[:, 0]) | ((B[:, 0] == A[:, 0]) & (B[:, 1] < A[:, 1])))[:, None]
    return np.hstack([np.where(swap, B, A), np.where(swap, A, B)])


def span_boxes(L, bad):
    """Boxes [x0, z0, x1, z1] round the runs of segments `bad` (a mask over segment_rows(L)) of the closed line L, one box per run."""
    n, out = len(L), []
    if not n or not bad.any():
        return out
    for run in np.split(np.arange(n), np.flatnonzero(np.diff(bad.astype(np.int8))) + 1):
        if bad[run[0]]:
            P = L[np.r_[run, (run[-1] + 1) % n]]
            out.append([float(P[:, 0].min()), float(P[:, 1].min()), float(P[:, 0].max()), float(P[:, 1].max())])
    return out


def _plain(cv):
    """A curve's keys other than GEOMETRY, as JSON (types count, as the build reads them)."""
    return json.dumps({k: x for k, x in cv.items() if k not in GEOMETRY}, sort_keys=True)


def _joints(classes):
    """(x, z) of the junction nodes of a resolved network (a node two curve points, or a point and an outside road, share)."""
    return {(float(c["pos"][0]), float(c["pos"][2])) for c in classes.values() if len(c["members"]) + (c["ext"] is not None) >= 2}


def same_curve(a, b):
    """Two versions a, b = (cv, net) of one curve give the same everything (its corridor, its bake samples, its pieces): the same curve
    dict BY VALUE (4 == 4.0: the live worker's request comes from the editor, whose JSON makes every number a float, while the build's
    curve files keep the project's ints; every reader takes the numbers as numbers; rl-lag regression of review #6, rl-roleplay round 1b)
    and the same resolved points, cuts and end handles. The net's group id is left out (ids follow the curve order; curve_diff compares
    the bake steps by name)."""
    (ca, na), (cb, nb) = a, b
    if ca is not cb and ca != cb:
        return False
    if list(na["cuts"]) != list(nb["cuts"]) or not np.array_equal(na["points"], nb["points"]):
        return False
    ha, hb = na["handles"], nb["handles"]
    if (ha is None) != (hb is None):
        return False
    return ha is None or all(np.array_equal(p, q) for p, q in zip(ha, hb))


class LineVersion:
    """One version (side 0: old, 1: new) of a curve a CurveDiff names: its index on that side, the curve and its net, its corridor line
    (x, z of corridor_line: closed) and `seg`, per segment of that line (segment_rows) True when the other version lacks it."""

    def __init__(self, side, index, cv, net):
        self.side, self.index, self.cv, self.net, self.name = side, index, cv, net, cv.get("name")
        self.line = corridor_line(cv, net)[:, [0, 2]]
        self.seg = np.ones(len(self.line), bool)
        self._entries = None

    @property
    def entries(self):
        """Its terrain_sites corridors ({name: entry}, curve_corridors: one per piece of a curve on a bridge), made when first asked for."""
        if self._entries is None:
            self._entries = curve_corridors([self.cv], [self.net], [self.name], {}, log=False)
        return self._entries


class CurveDiff:
    """What changed between two resolved versions of one network of curves (RL review #6): the one answer to "what does this edit reach"
    for the re-bake (cmd_rebake), the live worker's bake and road material (lt_live), terrain_locked and the road rules (record()). Made by
    curve_diff; the curves are matched by name.

      changed: the names whose curve or resolved line differs (same_curve), added or removed: new order, then the removed ones; order: the
        names both versions have come in another order; junctions: [x, z] of the junction nodes only one version has.
      lines (the line level: what terrain_sites, terrain_locked and the road rules measure from): a LineVersion per version of each changed
        name, its `seg` the segments of its corridor line the other version lacks; all of them when the curve was added / removed or a key
        other than GEOMETRY differs (widths, presets, structures: every corridor field, the pieces past a bridge).
      bake (the bake level, with members): (side, index, name, member, mask) per member with changed samples: the samples (rows) the other
        version's member lacks; all of them when (a) the members' scalars (half, bed, follow) differ, (b) the curve's bake step differs (a
        junction group gained or lost a curve), (c) its step sits elsewhere among the steps both versions have (steps apply one after
        another), or (d) the samples both members have come in another order (block_fields gives a distance tie to the first sample).

    A block no changed sample's window touches keeps its bytes on the same ground: every step reaching it has the same curves in the same
    order, each with the same samples there in the same order and the same scalars, and block_fields reads nothing else (RD-1: the bake is
    exact per block). So blocks() holds every block whose nodes a whole bake would change, and a node outside every window keeps its value."""

    def __init__(self, old, new, members=None):
        (ocv, onet, ocl), (ncv, nnet, ncl) = old, new
        on, nn = [cv.get("name") for cv in ocv], [cv.get("name") for cv in ncv]
        for names in (on, nn):
            if None in names or len(set(names)) != len(names):
                raise ValueError("curve_diff: every curve needs a name of its own")
        oi, ni = {n: i for i, n in enumerate(on)}, {n: i for i, n in enumerate(nn)}
        sides = ((oi, ocv, onet), (ni, ncv, nnet))
        every = nn + [n for n in on if n not in ni]
        self.order = [n for n in on if n in ni] != [n for n in nn if n in oi]
        self.changed = [n for n in every if n not in oi or n not in ni
                        or not same_curve((ocv[oi[n]], onet[oi[n]]), (ncv[ni[n]], nnet[ni[n]]))]
        self.lines = []
        for n in self.changed:
            ver = [LineVersion(s, idx[n], cvs[idx[n]], nets[idx[n]]) for s, (idx, cvs, nets) in enumerate(sides) if n in idx]
            if len(ver) == 2 and _plain(ver[0].cv) == _plain(ver[1].cv):
                S = [segment_rows(v.line) for v in ver]
                ver[0].seg, ver[1].seg = rows_only(S[0], S[1]), rows_only(S[1], S[0])
            self.lines += ver
        self.junctions = [list(p) for p in sorted(_joints(ocl) ^ _joints(ncl))]
        self.bake = []
        if members is not None:
            self._bake(sides, every, members)

    def _bake(self, sides, every, members):
        def steps(cvs, nets):
            return [tuple(cvs[i].get("name") for i in st) for st in bake_steps(nets)]
        so, sn = (steps(cvs, nets) for _, cvs, nets in sides)
        common = set(so) & set(sn)
        po, pn = [s for s in so if s in common], [s for s in sn if s in common]
        whole = {n for s in set(so) ^ set(sn) for n in s}                       # (b) a step only one version has: its curves
        whole |= {n for a, b in zip(po, pn) if a != b for n in a + b}           # (c) a common step at another place
        for n in every:
            ms = [members[s].get(idx[n]) if n in idx else None for s, (idx, _, _) in enumerate(sides)]
            a, b = ms
            if (a is None and b is None) or (a is b and n not in whole):
                continue
            if a is None or b is None or n in whole or (a.half, a.bed, a.follow) != (b.half, b.bed, b.follow):
                marks = [None if m is None else np.ones(len(m.D), bool) for m in ms]
            else:
                ra, rb = a.rows(), b.rows()
                marks = [rows_only(ra, rb), rows_only(rb, ra)]
                if _first_rows(ra, ~marks[0]) != _first_rows(rb, ~marks[1]):     # (d)
                    marks = [np.ones(len(ra), bool), np.ones(len(rb), bool)]
            for s, (m, mk) in enumerate(zip(ms, marks)):
                if m is not None and mk.any():
                    self.bake.append((s, sides[s][0][n], n, m, mk))

    def windows(self):
        """[(r0, r1, c0, c1)]: the node windows of the changed bake samples of both versions (those a bake applies: CorridorMember.windows)."""
        out = set()
        for _, _, _, m, mk in self.bake:
            out.update(zip(*(w.tolist() for w in m.windows(mk))))
        return sorted(out)

    def blocks(self, block):
        """{(block row, block col)}: the bake blocks of `block` x `block` nodes those windows touch (any block size)."""
        keys = set()
        for _, _, _, m, mk in self.bake:
            r0, r1, c0, c1 = m.windows(mk)
            if not len(r0):
                continue
            span = np.unique(np.stack([r0 // block, (r1 - 1) // block, c0 // block, (c1 - 1) // block], 1), axis=0)
            for a0, a1, b0, b1 in span.tolist():
                keys.update((br, bc) for br in range(a0, a1 + 1) for bc in range(b0, b1 + 1))
        return keys

    def node_boxes(self, hm):
        """The windows as world boxes [x0, z0, x1, z1] (hm: the node grid the members were made on): road_rules.affected's "nodes" when the
        changed nodes were not measured (a node outside every window keeps its value)."""
        W = np.array(self.windows(), float).reshape(-1, 4)
        x0, z1 = hm.xz(W[:, 0], W[:, 2])
        x1, z0 = hm.xz(W[:, 1] - 1, W[:, 3] - 1)
        return np.stack([x0, z0, x1, z1], 1).tolist()

    def rects(self, widen):
        """{name: [[x0, z0, x1, z1]]}: per changed segment of each version's corridor line, its box widened by widen(version) m (the road
        material: the corridor entries' reach + a margin); only the names with a changed segment."""
        out = {}
        for v in self.lines:
            if not v.seg.any():
                continue
            S = segment_rows(v.line)[v.seg]
            r = float(widen(v))
            lo, hi = np.minimum(S[:, :2], S[:, 2:]) - r, np.maximum(S[:, :2], S[:, 2:]) + r
            out.setdefault(v.name, []).extend(np.hstack([lo, hi]).tolist())
        return out

    def record(self, nodes=None):
        """The diff as JSON for the readers in other processes (road_rules.py / terrain_locked.py --changes): {"curves": changed, "order",
        "lines": per version {"name", "boxes": its changed stretches (one box per run of changed segments), "half": its corridor strip half
        width, "rh": its mesh half width, "clear": its widest corridor clearing}, "junctions"}, plus "nodes" (boxes of the heightmap nodes
        that changed: measured by cmd_rebake, or node_boxes) when given."""
        lines = [{"name": v.name, "boxes": span_boxes(v.line, v.seg), "half": float(curve_half_width(v.cv)),
                  "rh": float(rendered_half_width(v.cv) if v.cv.get("kind") == "road" else curve_half_width(v.cv)),
                  "clear": max([float(c["clear"]) for c in v.entries.values()] or [0.0])} for v in self.lines]
        out = {"curves": list(self.changed), "order": self.order, "lines": lines, "junctions": self.junctions}
        if nodes is not None:
            out["nodes"] = nodes
        return out


def curve_diff(old, new, members=None):
    """What changed between two resolved versions of one network (CurveDiff): old, new = (cvs, nets, classes) (resolve / resolve_files);
    every curve needs a name of its own (ValueError). members: None (the line level only) or (old {index: CorridorMember}, new {...}) on
    one node grid (the bake level): a curve whose member is the same object on both sides has no changed samples (bake_members(prev=),
    the live worker's cache), one with a member on one side only has all its samples changed."""
    return CurveDiff(old, new, members)


def follow_points(cv):
    """Control points of a terrain-following road every <= FOLLOW_STEP m along its spline (the original points kept, extra
    ones inserted between them) and the map old index -> new index."""
    P = np.asarray(cv["points"], float)
    closed = curve_closed(cv)
    Q = np.vstack([P[-1:], P, P[:2]]) if closed else np.vstack([2 * P[0] - P[1], P, 2 * P[-1] - P[-2]])
    out, idx = [], []
    for i in range(len(P) if closed else len(P) - 1):
        idx.append(len(out))
        out.append(P[i])
        n = int(np.ceil(np.linalg.norm(Q[i + 2] - Q[i + 1]) / FOLLOW_STEP))
        for t in np.arange(1, n) / n:
            out.append(cat_eval(Q, i + 1, t))
    if not closed:
        idx.append(len(out))
        out.append(P[-1])
    return np.array(out), idx


def grade_limited(P, y, max_grade, closed, iters=400):
    """Heights y at the points P (x, _, z) with no segment steeper than max_grade (m per m): every too steep segment moves
    both ends half way towards the allowed slope, repeated until none is left (as the editor's rail heights, placement.gd); then
    one light smoothing pass where something moved, so the graded stretch has no kink. Flat-enough roads come back unchanged."""
    y = np.asarray(y, float).copy()
    n = len(y)
    if n < 2:
        return y
    j = np.arange(n) if closed else np.arange(n - 1)
    k = (j + 1) % n
    L = np.maximum(np.hypot(P[k, 0] - P[j, 0], P[k, 2] - P[j, 2]), 1e-6)
    moved = np.zeros(n, bool)
    for _ in range(iters):
        dy = y[k] - y[j]
        excess = np.abs(dy) - max_grade * L
        bad = excess > 1e-4
        if not bad.any():
            break
        corr = np.where(bad, np.sign(dy) * excess / 2.0, 0.0)
        np.add.at(y, j, corr)
        np.add.at(y, k, -corr)
        moved[j[bad]] = True
        moved[k[bad]] = True
    if moved.any():
        sm = y.copy()
        for i in np.flatnonzero(moved):
            a, b = (i - 1) % n if closed or i > 0 else i, (i + 1) % n if closed or i < n - 1 else i
            sm[i] = (y[a] + 2 * y[i] + y[b]) / 4.0
        y = sm
        for _ in range(iters):                 # the smoothing must not bring a too steep segment back
            dy = y[k] - y[j]
            excess = np.abs(dy) - max_grade * L
            bad = excess > 1e-4
            if not bad.any():
                break
            corr = np.where(bad, np.sign(dy) * excess / 2.0, 0.0)
            np.add.at(y, j, corr)
            np.add.at(y, k, -corr)
    return y


def cmd_follow(hm_path, curves, opts):
    """Terrain-following roads onto the ground: control points every FOLLOW_STEP m (follow_points), y = median height within
    FOLLOW_SAMPLE m; the bake then only smooths their strip to the spline. Junction point indices that refer to such a road
    (its own `at`, other roads' `to.point`) are remapped. Pass every curve of the build; the files are rewritten in place.
    --sculpt3d LOG: the layer's 3D sculpt (its op log): a road through a sculpted tunnel follows the bore floor (follow_curves)."""
    hm = HM(hm_path, cell_origin(opts))
    cvs = [json.load(open(cp)) for cp in curves]
    for k in follow_curves(hm, cvs, curves, sculpt=sculpt_surfaces(hm, opts.get("--sculpt3d"))):
        json.dump(cvs[k], open(curves[k], "w"))


def sculpt_surfaces(hm, log):
    """sculpt3d_surface.Surfaces of the op log file `log` over the ground `hm`, or None (no file, or no stroke in it)."""
    if not log or not os.path.isfile(log):
        return None
    with open(log, encoding="utf-8") as fh:
        text = fh.read()
    if not text.strip():
        return None
    import sculpt3d_surface
    return sculpt3d_surface.Surfaces(hm, text)


def pinned(cv, P, idx):
    """Per point of a following road's P (follow_points; idx: its control points) the height it is pinned to, NaN = free: the curve's `pins`
    [[x, y, z], ...] (a point put on a level in the game), each for the control point at its x, z (sculpt3d_surface.PIN_NEAR). None: no pins."""
    pins = np.asarray(cv.get("pins") or [], float).reshape(-1, 3)
    if not len(pins):
        return None
    from sculpt3d_surface import PIN_NEAR
    want = np.full(len(P), np.nan)
    for i in idx:
        d = np.hypot(pins[:, 0] - P[i, 0], pins[:, 2] - P[i, 2])
        if d.min() <= PIN_NEAR:
            want[i] = pins[int(np.argmin(d)), 1]
    return want


def _put_rows(cv, found):
    """Sets the curve's keys to the rows found for them (none: no key). True when that changed it."""
    changed = False
    for key, rows in found.items():
        if rows != (cv.get(key) or []):
            changed = True
            if rows:
                cv[key] = rows
            else:
                cv.pop(key, None)
    return changed


def follow_curves(hm, cvs, labels=None, sculpt=None):
    """cmd_follow on curve dicts (changed in place) and a ground `hm`: the indices of the curves that changed (points or junction
    indices). labels: what the log line names per curve (the paths; default the names). sculpt: a sculpt3d_surface.Surfaces of the
    layer's 3D sculpt over `hm` (None: the 2D ground only): a road whose points a stroke reaches takes the floors of the sculpted
    columns (a bore floor rather than the hill over it; at a point of its `pins` the floor nearest the pin). Every road's stretches under
    the sculpt's rock, a graded one's too, become its `"caves"` (in_bore: no bake, corridor or rule there; `"arches"` where the rock stands
    over the 2D ground: no corridor there), those on sculpted ground its
    `"beds"` (on_sculpt, bed_strokes): in a tunnel only a graded road has them, for it does not take the floor's height, the floor takes its.
    A road no stroke reaches is unchanged."""
    ang = np.linspace(0, 2 * np.pi, 8, endpoint=False)
    labels = labels or [cv.get("name") for cv in cvs]
    maps = {}
    for cp, cv in zip(labels, cvs):
        if not curve_follows(cv):
            continue
        P, idx = follow_points(cv)
        xs = P[:, 0][:, None] + np.r_[0, FOLLOW_SAMPLE * np.cos(ang)][None]
        zs = P[:, 2][:, None] + np.r_[0, FOLLOW_SAMPLE * np.sin(ang)][None]
        ground = np.median(hm(xs, zs), axis=1)
        floors = False
        if sculpt is not None:
            ground, floors = sculpt.ground(P, xs, zs, ground, FOLLOW_MAX_GRADE, pinned(cv, P, idx))
        P[:, 1] = grade_limited(P, ground, FOLLOW_MAX_GRADE, curve_closed(cv))
        off = np.abs(P[:, 1] - ground)
        P[:, 1] = np.round(P[:, 1], 3)
        maps[cv.get("name")] = (idx, len(cv["points"]))
        rock = sculpt.caves(np.round(P, 3), curve_closed(cv)) if floors else {}
        under = sum(map(len, rock.values()))
        print(f"{cp}: {len(cv['points'])} -> {len(P)} points, on the ground" +
              (f"; {int((off > 0.05).sum())} points graded to <= {100 * FOLLOW_MAX_GRADE:.0f} % (up to {off.max():.1f} m "
               f"cut / fill)" if (off > 0.05).any() else "") +
              (f"; {under} stretch(es) under the 3D sculpt's rock" if under else ""))
        cv["points"] = np.round(P, 3).tolist()
        _put_rows(cv, {"caves": [], "arches": [], **rock})

    def remap(name, at):
        if name not in maps or not isinstance(at, int) or isinstance(at, bool):
            return at
        idx, m = maps[name]
        return idx[at % m]

    out = []
    for k, cv in enumerate(cvs):
        changed = cv.get("name") in maps
        if cv.get("kind") == "road":
            graded = not curve_follows(cv)
            found = {"beds": []}
            if graded:
                found.update(caves=[], arches=[])
            if sculpt is not None:
                D = curve_dense(cv, 1.0)
                if sculpt.covered(D[:, 0], D[:, 2]).any():
                    if graded:
                        found.update(sculpt.caves(D, curve_closed(cv), graded=True))
                    if not cv.get("structures"):
                        under = in_bore({**cv, "caves": None} if graded else cv, D)
                        found["beds"] = sculpt.beds(D, _frame(D)[1], D[:, 1] - curve_bed(cv), curve_half_width(cv) + 1.0, under)
            changed |= _put_rows(cv, found)
        for j in cv.get("junctions") or []:
            a = remap(cv.get("name"), j.get("at"))
            if a != j.get("at"):
                j["at"], changed = a, True
            to = j.get("to") or {}
            if "road" in to and "point" in to:
                q = remap(to["road"], to["point"])
                if q != to["point"]:
                    to["point"], changed = q, True
        if changed:
            out.append(k)
    return out


def cmd_show(hm_path, png, curves, opts):
    from PIL import Image, ImageDraw
    hm = HM(hm_path, cell_origin(opts))
    h = hm.whole("show")
    v = np.clip(h / 750, 0, 1)
    img = np.zeros(h.shape + (3,), np.uint8)
    land = h > 0
    img[..., 1] = np.where(land, 60 + v * 195, 0)
    img[..., 0] = np.where(land, v * 200, 0)
    img[..., 2] = np.where(land, 0, np.clip(120 + h / 6, 0, 255))
    im = Image.fromarray(img)
    dr = ImageDraw.Draw(im)
    cvs, nets, _ = resolve_files(curves)
    for cv, net in zip(cvs, nets):
        D = curve_dense(cv, 4.0, net)
        r, c = hm.rc(D[:, 0], D[:, 2])
        col = (255, 60, 60) if cv["kind"] == "rail" else (255, 255, 0)
        dr.line(list(zip(c, r)) + ([(c[0], r[0])] if curve_closed(cv) else []), fill=col, width=3)
        P = net["points"]
        r, c = hm.rc(P[:, 0], P[:, 2])
        for i, (rr, cc) in enumerate(zip(r, c)):
            dr.ellipse([cc - 3, rr - 3, cc + 3, rr + 3], outline=(255, 255, 255))
    for ax, az, nm in load_avoid(opts):
        r, c = hm.rc(ax, az)
        dr.rectangle([c - 5, r - 5, c + 5, r + 5], outline=(255, 0, 255), width=2)
    im.save(png)
    print("wrote", png)


ROAD_RAMP = 2 * 512 / 24 / 8   # m: 2 LOD 9 material texels (grid 24: 21.3 m quads, 16 segments, duplex at half resolution)


def cmd_sites(base, out, curves, opts):
    """Corridors for terrain_sites / terrain_gen --sites: dense centre line every 3 m plus the widths from each curve."""
    spec = json.load(open(base))
    spec.setdefault("corridors", [])
    cvs, nets, _ = resolve_files(curves)
    fresh = curve_corridors(cvs, nets, curves, opts)
    spec["corridors"] = [k for k in spec["corridors"] if k["name"] not in fresh] + list(fresh.values())
    tmp = out + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(json.dumps(spec))          # json.dump's bytes (the C encoder: 0.2 s instead of 0.7 s for Europe's 8.5 MB)
    os.replace(tmp, out)                    # a new file (build files may be hard links)
    print("wrote", out)


def open_pieces(cv, D):
    """The stretches of a road's dense line where the terrain under the open sky is its ground, for the corridor sites: [(points, flat ends)].
    C4: they stop at the bridge deck ends, so nothing is cleared, bedded or painted across the gap. RD-11: and TUNNEL_PORTAL_PAD inside a bore (the
    ground over it keeps its trees and materials; the bore itself is the sculpt's). Under the layer's own sculpt (`caves`, `arches`) they stop at the
    mouth, with a flat end there ([x, z, dx, dz], out along the road: terrain_sites "flat"): the slope over a dug tunnel may be gentle, and what is
    painted past the mouth shows on it."""
    rock = (cv.get("caves") or []) + (cv.get("arches") or [])
    if not (cv.get("structures") or cv.get("bores") or rock):
        return None
    under = under_rock(cv, D)
    off = on_structure(cv, D) | _along(cv, cv.get("bores") or [], D, TUNNEL_PORTAL_PAD) | under
    mouths = np.round(np.array([bo["line"][e] for bo in rock for e in (0, -1)], float).reshape(-1, 3), 2)   # (as corridor_entry rounds the points: the end is one of them)
    edges = np.flatnonzero(np.diff(np.r_[1, off.astype(np.int8), 1]))
    out = []
    for a, b in zip(edges[0::2], edges[1::2]):
        q, flat = D[a:b], []
        if len(q) < 2:
            continue
        for at, past in ((0, a - 1), (-1, b)):
            if not (0 <= past < len(D) and under[past]):
                continue
            m = mouths[np.argmin(np.hypot(*(mouths - q[at])[:, [0, 2]].T))]
            v = (m - q[at])[[0, 2]]
            if np.hypot(*v) < 0.05:                              # (the sample is the mouth)
                v = (q[at] - q[1 if at == 0 else -2])[[0, 2]]
                q = np.vstack([m, q[1:]] if at == 0 else [q[:-1], m])
            else:
                q = np.vstack([m, q] if at == 0 else [q, m])
            v = v / np.hypot(*v)
            flat.append([float(m[0]), float(m[2]), round(float(v[0]), 4), round(float(v[1]), 4)])
        out.append((q, flat))
    return out


def curve_corridors(cvs, nets, labels, opts, which=None, log=True):
    """The terrain_sites corridors of resolved curves, {name: corridor} in the order cmd_sites writes them (a repeated name keeps the
    last, at the end). labels: per curve what names a corridor whose curve has no name (its path); which: only these curve indices
    (None = all); log: print a line per corridor."""
    fresh = {}                                                  # name -> this run's corridor; a repeated name keeps the last, at the end
    for k, (cp, cv, net) in enumerate(zip(labels, cvs, nets)):
        if which is not None and k not in which:
            continue
        cor = cv.get("corridor", {})
        D = corridor_line(cv, net)
        pieces = open_pieces(cv, D[:len(D) // 2 + 1] if not curve_closed(cv) else D)
        if pieces is None:
            pieces = [(D, [])]
        else:                                                   # each there and back again (the closed-centre-line rule above)
            pieces = [(np.vstack([q, q[-2:0:-1]]) if len(q) > 2 else np.vstack([q, q[:1]]), flat) for q, flat in pieces]
        hw = curve_half_width(cv)
        follow = curve_follows(cv)
        for q, (piece, flat) in enumerate(pieces):
            c = corridor_entry(cv, cp, cor, piece, q, hw, follow, opts)
            if flat:
                c["flat"] = flat
            fresh.pop(c["name"], None)
            fresh[c["name"]] = c
            if log:
                print(f"{c['name']}: {len(piece)} points, bed {c['half']} m, clear {c['clear']} m, asphalt {c.get('road_half', '-')} m, "
                      f"ramp {c.get('ramp', '-')} m")
    return fresh


def corridor_entry(cv, cp, cor, D, q, hw, follow, opts):
    """One terrain_sites corridor of a curve (cmd_sites); piece q > 0 (C4: the stretch past a bridge) gets the name <name>#q."""
    c = {"name": cv.get("name", os.path.basename(os.path.dirname(cp)) or cp) + ("#%d" % q if q else ""),
         "points": np.round(D[:, [0, 2]], 2).tolist(),
         "half": cor.get("half", hw + (1.0 if cv["kind"] == "rail" else FOLLOW_PAD if follow else -3.0)),
         "clear": cor.get("clear", hw + (FOLLOW_CLEAR if follow else cv["shoulder"]))}
    if follow:
        # road rules (docs/roads.md 6b): nothing grows on a road. Bare ground (pad 1009: no near vegetation, no baked plants)
        # under the whole mesh + margin with a linear edge, no grass "yard" ring round it, trees / plants cleared past it
        c["yard"] = False
        c["ramp"] = float(cor.get("ramp", ROAD_RAMP))
    if follow and "asphalt" not in cor:
        pass                      # no asphalt unless the corridor asks for it
    elif cv["kind"] == "road":
        # dirt / gravel / mud presets: no asphalt material under the road (terrain material under them is not measured)
        dflt = 0.0 if cv.get("preset") and road_class(cv["preset"])[0]["surface"] == "dirt" else hw + 0.5
        a = float(opts.get("--asphalt", cor.get("asphalt", dflt)))
        if a > 0:
            c["road_half"] = a
    if cv["kind"] == "rail" and cv.get("ground_material") == "asphalt":
        # track bed: asphalt (terrain material 276, like a road; the far view of the rail mesh not streamed in yet) up to
        # the bare bed's edge + 0.5 m, a linear ramp like the roads'
        a = float(opts.get("--asphalt", cor.get("asphalt", c["half"] + 0.5)))
        if a > 0:
            c["road_half"] = a
    ramp = cor.get("ramp", ROAD_RAMP if "road_half" in c else None)
    if ramp:
        c["ramp"] = float(ramp)
    return c


def cmd_roads_near(x, z, opts):
    """Road graph edges within --radius m (default 500) of (x, z): what a junction's "to" names."""
    src = opts.get("--graph", "vanilla")
    net = "sea" if opts.get("--net") == "sea" else "road"
    label, edges, pos, deg, regions = graph_nodes(src, net)
    rad = float(opts.get("--radius", 500))
    rows = []
    for oid, (na, nb, sp, e) in edges.items():
        D = cat_sample(sp, 5.0) if sp is not None else np.array([pos[na], pos[nb]])
        d = float(np.min(np.hypot(D[:, 0] - x, D[:, 2] - z)))
        if d <= rad:
            rows.append((d, oid, na, nb, e))
    print(f"{label} {'water' if net == 'sea' else 'road'} graph: {len(rows)} edges within {rad:g} m of ({x:g}, {z:g})")
    for d, oid, na, nb, e in sorted(rows):
        a, b = pos[na], pos[nb]
        print(f"  {oid:016X}  {d:6.0f} m  edge {e}  region {regions[e]}  start ({a[0]:.1f}, {a[1]:.1f}, {a[2]:.1f}) "
              f"degree {deg[na]}  end ({b[0]:.1f}, {b[1]:.1f}, {b[2]:.1f}) degree {deg[nb]}")


def argv_rules(args, opts):
    """road_rules.main's argument list from the parsed command line."""
    return args[1:] + ["--cell", opts["--cell"]] + (["--hm-range", opts["--hm-range"]] if "--hm-range" in opts else [])


def expand_lists(args):
    """An argument `@file` stands for the paths in that file, one per line (blank lines skipped): a network's curve files do not fit on a Windows command line
    (32,767 characters: 313 roads did not). Every tool that takes curve paths accepts it (r6_track.py, road_rules.py, terrain_locked.py)."""
    out = []
    for a in args:
        if a.startswith("@") and len(a) > 1:
            with open(a[1:], encoding="utf-8") as fh:
                out += [ln.strip() for ln in fh if ln.strip()]
        else:
            out.append(a)
    return out


def main(argv):
    if not argv:
        sys.exit(__doc__)
    opts = {}
    args = []
    i = 0
    while i < len(argv):
        if argv[i].startswith("--"):
            opts[argv[i]] = argv[i + 1]; i += 2
        else:
            args.append(argv[i]); i += 1
    args = expand_lists(args)
    cmd = args[0]
    if cmd == "path":
        cmd_path(args[1], args[2], args[3], opts)
    elif cmd == "bake":
        cmd_bake(args[1], args[2], args[3:], opts)
    elif cmd == "sites":
        cmd_sites(args[1], args[2], args[3:], opts)
    elif cmd == "show":
        cmd_show(args[1], args[2], args[3:], opts)
    elif cmd == "follow":
        cmd_follow(args[1], args[2:], opts)
    elif cmd == "bores":
        cmd_bores(args[1], args[2:], opts)
    elif cmd == "rules":
        import road_rules
        sys.exit(road_rules.main(argv_rules(args, opts)))
    elif cmd == "build":
        import r6_build
        r6_build.build(args[1], args[2])
    elif cmd == "roads-near":
        cmd_roads_near(float(args[1]), float(args[2]), opts)
    elif cmd == "check":
        import r6_build
        r6_build.check(args[1])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
