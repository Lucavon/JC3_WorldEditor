"""RD-6: a road network for the Earth layer (docs/work-plans/europe-roads.md §5, §6). The source says which places connect, the terrain decides where
the centre line runs: GeoJSON lines -> filtered, projected, merged, simplified, planarised (every crossing a junction) -> a ring and a spur at each
capital -> routed inside a band -> heights over the whole network -> real corridor bake and real road_rules, repaired or dropped per edge until they pass.

    python -E -P tools/re/earth_roads.py invent  OUT.geojson [--capitals capitals.json] [--profile europe65]    # D2's no-download alternative, same schema as Natural Earth
    python -E -P tools/re/earth_roads.py build   --source FILE.geojson|FILE.shp --tier S|M|L|XL|all --out DIR
                                                 [--heightmap heightmap.npy] [--waters waters.json] [--capitals capitals.json] [--profile europe65] [--no-material] [--baked h.npy] [--style style.json] [--window CX,CZ,NX,NZ]
    python -E -P tools/re/earth_roads.py count   --source FILE.geojson|FILE.shp [--profile europe65]                     # features and real km per tier (§5's table on the real file)

Output in DIR: `roads.json` (jc3proj-entities, `gen: earth_roads`, frame world), `road_marks.json` (the region marks' format: dropped roads, water fills, deep cuts, moved
capital ends, pass-overs), `summary.json`, `preview.png` and one `preview_<city>.png`; scratch: `curves/`, `sites.json`, `h.npy` (a baked copy of the map).

The read side is the same as the rest of earth_*: the source file is untrusted data (GeoJSON through json only), run as `python -E -P`.

Decisions taken from the plan's defaults (§9): D2 tier S then M (`--tier`); D4 fill across narrow channels, marked, no sea crossings: a wet run wider than `fill_max_m`
drops the road; D5 12 % grade, a mark above 40 m of cut. Natural Earth has no bridge data, so a crossing is only left without a junction when a feature has the
property `pass_over: true`; such a crossing is listed and needs a bridge entity (RD-11).

Capitals: a ring road just outside the settlement border, every road that reaches the city ends on the ring (what ran inside is cut out), one spur from the ring to the city's
free centre that keeps off the buildings. The buildings stand on their own street plan, which a 1:10M line knows nothing about.

The network heights are exact, not relaxed: L = the largest grade-limited profile under the ground, U = the smallest over it (one Dijkstra each over all control
points), y = (L + U) / 2, raised to the grade-limited floor over water. A mean or max of grade-limited profiles is grade limited, and a junction is one graph node so its arms share it.
That profile ramps at half the limit, which spreads every hill far along the road, so sweeps then pull each point towards the ground as far as its neighbours allow: still grade limited, about half the earthwork.
Near a lake the solution is capped so that no bank reaches the water (the road cuts uphill instead); an edge that would then cut deeper than lake_cut_max_m goes (`lake_fill`,
`drop_lake_cuts`). Rerouting can't do this: Europe's slopes are ~12x the real ones, so no route inside the band stays under the grade (docs/roads.md §6e).
"""
import argparse
import hashlib
import heapq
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
import earth_data as ed  # noqa: E402
from earth_proj import PROFILES  # noqa: E402
import r6_track as T  # noqa: E402
import worldlayout  # noqa: E402

WORKSPACE = ed.WORKSPACE
SEA = T.SEA
GEN = "earth_roads"
FERRY = ("Ferry", "Ferry Route", "Ferry, seasonal")
TIERS = {      # §5: Natural Earth's `type`; S is a selection from M (select_pilot)
    "S": {"Major Highway"},
    "M": {"Major Highway"},
    "L": {"Major Highway", "Secondary Highway"},
    "XL": None,
    "all": None,
}
# D2's alternative: hubs and links of the invented network (lon, lat; only geography, no real road). Crossing links are meant to cross, so the planariser is exercised.
HUBS = {
    "Brussels": (4.35, 50.85), "Cologne": (6.96, 50.94), "Hanover": (9.73, 52.37), "Frankfurt": (8.68, 50.11), "Munich": (11.58, 48.14), "Zurich": (8.54, 47.37),
    "Lyon": (4.84, 45.76), "Milan": (9.19, 45.46), "Bologna": (11.34, 44.49), "Florence": (11.25, 43.77), "Vienna": (16.37, 48.21), "Prague": (14.42, 50.08),
    "Venice": (12.33, 45.44), "Strasbourg": (7.75, 48.58), "Birmingham": (-1.89, 52.48), "Manchester": (-2.24, 53.48), "Bristol": (-2.59, 51.45),
}
LINKS = [
    ("Paris", "Brussels"), ("Brussels", "Cologne"), ("Cologne", "Hanover"), ("Hanover", "Berlin"), ("Paris", "Strasbourg"), ("Strasbourg", "Munich"), ("Munich", "Vienna"),
    ("Paris", "Lyon"), ("Lyon", "Milan"), ("Milan", "Bologna"), ("Bologna", "Florence"), ("Florence", "Rome"), ("Berlin", "Prague"), ("Prague", "Vienna"), ("Vienna", "Venice"),
    ("Venice", "Bologna"), ("Cologne", "Frankfurt"), ("Frankfurt", "Munich"), ("Frankfurt", "Prague"), ("Hanover", "Munich"), ("Strasbourg", "Zurich"), ("Zurich", "Milan"),
    ("Munich", "Milan"), ("Zurich", "Venice"),
    ("London", "Birmingham"), ("Birmingham", "Manchester"), ("London", "Bristol"), ("Bristol", "Birmingham"),
]
CONTINENT_FAR = {"london"}          # D4: Great Britain has its own network, no sea crossing


class Cfg:
    """The dials. Every length is game metres, marked [E] in the plan where it is an estimate. A keyword overrides one (tests)."""
    margin_m = 64.0          # no road this close to the window's edge
    end_join_m = 1.0         # shared ends of two features (the same coordinates in the file)
    dup_m = 20.0             # lines closer than this over dup_run_m are one road
    dup_run_m = 60.0
    simplify_m = 15.0        # Douglas-Peucker tolerance (§6)
    merge_m = 24.0           # nodes closer than this are one junction (R5a: a junction model needs 24 m arms)
    dangle_m = 100.0         # a line's end this close to another line joins it [E]: 10 km of real gap; Natural Earth's features often stop short of each other
    stub_m = 120.0           # dead ends shorter than this go (overshoots)
    min_net_km = 3.0         # a network smaller than this, away from the capitals, goes with a mark [E]: 61 of tier M's 92 pieces are under 1 km
    band_m = 500.0           # router's band round the source line (§6)
    grid_m = 16.0
    coarse_m = 64.0          # edges over piece_route_m are routed coarse first, then in pieces on the fine grid
    piece_route_m = 3000.0
    fine_band_m = 160.0
    slope_k = 40.0           # cost of a move = length x (1 + k x slope^2) x (water_k on water); k = 40 is the prototype's
    water_k = 30.0
    clear_m = 24.0           # routed lines keep this far from other edges (outside node_free_m of their own ends): no crossing, no shared bed
    node_free_m = 72.0
    detour_max = 1.6         # a route longer than this x the source falls back to the source
    point_m = 60.0           # control points (§6)
    spur_point_m = 24.0      # a capital's spur winds between buildings: 60 m points would cut its corners
    piece_m = 700.0          # road objects stay under 800 m with the 60 m points (§6)
    grade = 0.12             # D5: the user's 12 % (2026-11-05, build/reports/rd-decide.md); was 8 %
    grade_margin = 0.9       # the control points are solved under grade x this: the spline between them runs a little steeper
    plateau_m = 48.0         # round a junction the arms run nearly level, so one arm's strip is at the other's height
    plateau_grade = 0.015
    plateau_max_m = 240.0
    floor_m = 3.0            # the road stays this far over the water
    lake_banks = True        # near a lake (a water box over the sea) the road takes its height difference as cut uphill, so no bank reaches the water (solve_heights, lake_fill)
    lake_reach_m = 400.0     # lakes farther than this don't limit a road's height (a 400 m bank = 245 m of fill, more than any road has)
    lake_cut_max_m = 100.0   # an edge held low by a lake that would cut deeper than this goes (drop_lake_cuts) [E]
    lake_rounds = 4
    cut_warn_m = 40.0        # D5
    tunnel_fill_m = 0.0      # RD-11: > 0 = no road stands more than this over its ground; the rest is taken as cut, which the build bores where it runs deep enough
                             # (r6_track bores). Off by default (orchestrator 2026-11-16): at 40 m Europe's fill over 40 m fell 21.6 -> 0.2 km, but a 98 m cut in
                             # Spain broke a plain patch (build/reports/rd11-tunnels.md, open question)
    fill_max_m = 150.0       # D4 [E]: 15 km of real water; wider = a sea crossing
    ring_extra_m = 40.0      # ring road outside the settlement border
    ring_point_m = 60.0
    ring_gap_m = 60.0        # a ring stops at water wider than this (a capital on the sea has an open ring: Rome), narrower water is filled and marked
    capture_m = 300.0        # a road's end this close to a ring is taken onto it
    spur_grid_m = 8.0
    building_clear_m = 11.0  # spur's centre line off a building's footprint, if it can (mesh 6 m + strip 1 m + bank 4 m)
    mesh_clear_m = 7.0       # at the least: the mesh and its strip stay off the footprint
    centre_m = 60.0          # a spur ends this close to the city's centre, if a landmark stands too near the exact spot
    shoulder = 8.0
    spur_shoulder = 4.0      # 2 m failed FLAT at Paris: where a ditch crosses at an angle the bank falls inside one 2 m pixel of the mesh's edge
    preset = "Asphalt 2 Lanes"
    repair_rounds = 16

    def __init__(self, **kw):
        for k, v in kw.items():
            if not hasattr(self, k):
                raise TypeError("no dial %s" % k)
            setattr(self, k, v)


# ---------------------------------------------------------------- polylines
def arclen(xz):
    return np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(xz, axis=0).T))])


def length(xz):
    return float(arclen(xz)[-1])


def sub_line(xz, s, a, b):
    """The polyline between arc positions a < b (s = arclen(xz)), its ends interpolated."""
    i0, i1 = int(np.searchsorted(s, a, "right")), int(np.searchsorted(s, b, "left"))
    return np.vstack([at_arc(xz, s, a), xz[i0:i1], at_arc(xz, s, b)])


def at_arc(xz, s, a):
    return np.array([np.interp(a, s, xz[:, 0]), np.interp(a, s, xz[:, 1])])


def resample(xz, every, lo=2):
    """Even points about `every` m apart, the ends kept exactly."""
    s = arclen(xz)
    n = max(lo, int(math.ceil(s[-1] / every)))
    t = np.linspace(0.0, s[-1], n + 1)
    out = np.column_stack([np.interp(t, s, xz[:, 0]), np.interp(t, s, xz[:, 1])])
    out[0], out[-1] = xz[0], xz[-1]
    return out


def densify(xz, every):
    """The same line with no segment longer than `every` m (the vertices stay)."""
    out = [xz[0]]
    for a, b in zip(xz[:-1], xz[1:]):
        k = int(math.ceil(math.hypot(*(b - a)) / every))
        for j in range(1, k):
            out.append(a + (b - a) * j / k)
        out.append(b)
    return np.array(out)


def simplify(xz, tol):
    """Douglas-Peucker, the ends kept."""
    keep = np.zeros(len(xz), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(xz) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, d = xz[i], xz[j] - xz[i]
        p = xz[i + 1:j] - a
        L2 = float(d @ d)
        if L2 < 1e-9:
            dist = np.hypot(p[:, 0], p[:, 1])
        else:
            dist = np.abs(p[:, 0] * d[1] - p[:, 1] * d[0]) / math.sqrt(L2)
        k = int(np.argmax(dist))
        if dist[k] > tol:
            k += i + 1
            keep[k] = True
            stack += [(i, k), (k, j)]
    return xz[keep]


def point_segment(p, a, b):
    """(distance, t along a -> b clamped to 0..1)."""
    d = b - a
    L2 = float(d @ d)
    t = 0.0 if L2 < 1e-12 else min(1.0, max(0.0, float((p - a) @ d) / L2))
    return float(np.hypot(*(p - a - d * t))), t


class Snap:
    """Node registry: a point within `tol` of a known node is that node (first come keeps its place)."""

    def __init__(self, tol):
        self.tol, self.cell = tol, max(tol, 1.0)
        self.pts, self.grid = [], {}

    def add(self, p, force=False):
        cx, cz = int(math.floor(p[0] / self.cell)), int(math.floor(p[1] / self.cell))
        if not force:
            best, bd = None, self.tol
            for i in range(cx - 1, cx + 2):
                for j in range(cz - 1, cz + 2):
                    for n in self.grid.get((i, j), ()):
                        d = math.hypot(self.pts[n][0] - p[0], self.pts[n][1] - p[1])
                        if d <= bd:
                            best, bd = n, d
            if best is not None:
                return best
        self.pts.append((float(p[0]), float(p[1])))
        self.grid.setdefault((cx, cz), []).append(len(self.pts) - 1)
        return len(self.pts) - 1


class LineIndex:
    """Grid over the segments of many lines: what is near a point or a box."""

    def __init__(self, cell=128.0):
        self.cell, self.grid, self.lines = cell, {}, {}

    def cells(self, x0, z0, x1, z1):
        c = self.cell
        for i in range(int(math.floor(x0 / c)), int(math.floor(x1 / c)) + 1):
            for j in range(int(math.floor(z0 / c)), int(math.floor(z1 / c)) + 1):
                yield i, j

    def add(self, key, xz):
        """Replaces the line `key` (old cells keep a stale key, which queries read from the current line)."""
        self.lines[key] = xz
        for a, b in zip(xz[:-1], xz[1:]):
            for c in self.cells(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])):
                g = self.grid.setdefault(c, set())
                g.add(key)

    def remove(self, key):
        self.lines.pop(key, None)

    def near(self, x0, z0, x1, z1):
        out = set()
        for c in self.cells(x0, z0, x1, z1):
            out |= self.grid.get(c, set())
        return [k for k in out if k in self.lines]

    def dist(self, p, r):
        """Distance from p to the nearest line within r (r if none)."""
        best = r
        for k in self.near(p[0] - r, p[1] - r, p[0] + r, p[1] + r):
            xz = self.lines[k]
            d = dist_points_line(p[None], xz)[0]
            best = min(best, float(d))
        return best


def dist_points_line(P, xz):
    """Distance of each point of P (N, 2) to the polyline xz."""
    a, d = xz[:-1], np.diff(xz, axis=0)
    L2 = np.maximum((d * d).sum(1), 1e-12)
    out = np.full(len(P), np.inf)
    step = 2048
    for k in range(0, len(a), step):
        A, D, L = a[k:k + step], d[k:k + step], L2[k:k + step]
        rx, rz = P[:, 0, None] - A[:, 0], P[:, 1, None] - A[:, 1]
        t = np.clip((rx * D[:, 0] + rz * D[:, 1]) / L, 0.0, 1.0)
        out = np.minimum(out, np.hypot(rx - t * D[:, 0], rz - t * D[:, 1]).min(1))
    return out


def crossings(lines, self_too=True, cell=256.0, every=240.0):
    """All meeting points of the given polylines: [(i, s on i, j, s on j, point)], i <= j. Neighbouring segments of one line never count."""
    grid = {}
    segs = []
    for i, xz in enumerate(lines):
        d = densify(np.asarray(xz, float), every)
        s = arclen(d)
        for k in range(len(d) - 1):
            ax, az, bx, bz = float(d[k, 0]), float(d[k, 1]), float(d[k + 1, 0]), float(d[k + 1, 1])
            n = len(segs)
            segs.append((i, k, ax, az, bx - ax, bz - az, float(s[k]), float(s[k + 1])))
            for cx in range(int(math.floor(min(ax, bx) / cell)), int(math.floor(max(ax, bx) / cell)) + 1):
                for cz in range(int(math.floor(min(az, bz) / cell)), int(math.floor(max(az, bz) / cell)) + 1):
                    grid.setdefault((cx, cz), []).append(n)
    found, seen = [], set()
    for items in grid.values():
        for u in range(len(items)):
            sa = segs[items[u]]
            for v in range(u + 1, len(items)):
                sb = segs[items[v]]
                if sa[0] == sb[0] and (not self_too or abs(sa[1] - sb[1]) <= 1):
                    continue
                den = sa[4] * sb[5] - sa[5] * sb[4]
                if den * den <= 1e-12 * (sa[4] * sa[4] + sa[5] * sa[5]) * (sb[4] * sb[4] + sb[5] * sb[5]):
                    continue                 # parallel to 1e-6 rad: t and w mean nothing (two near-collinear segments sharing an end gave a point 10 m off it)
                rx, rz = sb[2] - sa[2], sb[3] - sa[3]
                t = (rx * sb[5] - rz * sb[4]) / den
                if t < -1e-9 or t > 1.0 + 1e-9:
                    continue
                w = (rx * sa[5] - rz * sa[4]) / den
                if w < -1e-9 or w > 1.0 + 1e-9:
                    continue
                key = (items[u], items[v]) if items[u] < items[v] else (items[v], items[u])
                if key in seen:
                    continue
                seen.add(key)
                p = (sa[2] + t * sa[4], sa[3] + t * sa[5])
                sta, stb = sa[6] + t * (sa[7] - sa[6]), sb[6] + w * (sb[7] - sb[6])
                if sa[0] <= sb[0]:
                    found.append((sa[0], sta, sb[0], stb, p))
                else:
                    found.append((sb[0], stb, sa[0], sta, p))
    return found


# ---------------------------------------------------------------- source
def read_dbf(path):
    """Records of a dBASE file as dicts, plain struct reads (Natural Earth's zips; numbers as float or None, text as utf-8)."""
    with open(path, "rb") as fh:
        d = fh.read()
    n, head, size = struct.unpack_from("<IHH", d, 4)
    fields, o = [], 32
    while d[o] != 0x0D:
        name = d[o:o + 11].split(b"\0")[0].decode("ascii", "replace")
        fields.append((name, chr(d[o + 11]), d[o + 16]))
        o += 32
    out = []
    for r in range(n):
        o = head + r * size + 1
        row = {}
        for name, kind, w in fields:
            v = d[o:o + w].decode("utf-8", "replace").strip()
            o += w
            if kind in "NF":
                try:
                    row[name] = float(v)
                except ValueError:
                    row[name] = None
            else:
                row[name] = v
        out.append(row)
    return out


def read_shp(path):
    """A shapefile of polylines (type 3) with its .dbf as GeoJSON-like features, plain struct reads, no package."""
    with open(path, "rb") as fh:
        d = fh.read()
    props = read_dbf(os.path.splitext(path)[0] + ".dbf")
    feats, o, i = [], 100, 0
    while o + 8 <= len(d):
        words = struct.unpack_from(">I", d, o + 4)[0]
        kind = struct.unpack_from("<i", d, o + 8)[0]
        if kind == 3:
            nparts, npts = struct.unpack_from("<ii", d, o + 8 + 36)
            parts = struct.unpack_from("<%di" % nparts, d, o + 8 + 44)
            xy = np.frombuffer(d, "<f8", npts * 2, o + 8 + 44 + 4 * nparts).reshape(-1, 2)
            ends = list(parts[1:]) + [npts]
            geom = {"type": "MultiLineString", "coordinates": [xy[a:b].tolist() for a, b in zip(parts, ends)]}
        else:
            geom = None
        feats.append({"type": "Feature", "properties": props[i] if i < len(props) else {}, "geometry": geom})
        o += 8 + 2 * words
        i += 1
    return feats


def load_features(path):
    """Features of a source: GeoJSON or a shapefile (the source is untrusted data: json or struct only)."""
    if path.lower().endswith(".shp"):
        return read_shp(path)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["features"]


def feature_lines(features, win):
    """[{xz (world), name, type, continent, over}] of every line part of the features, in the file's order."""
    out = []
    for f in features:
        pr = f.get("properties") or {}
        for ll in ed.lines_of(f):
            if len(ll) < 2:
                continue
            x, z = win.lonlat_to_world(ll[:, 0], ll[:, 1])
            out.append({"xz": np.column_stack([x, z]), "name": pr.get("name") or pr.get("label") or "", "type": pr.get("type"),
                        "continent": pr.get("continent"), "over": bool(pr.get("pass_over"))})
    return out


def keep_type(ln, tier, continents):
    types = TIERS[tier]
    if ln["type"] in FERRY:
        return False
    if continents and ln["continent"] not in continents:
        return False
    return types is None or ln["type"] in types


def clip_lines(lines, win, margin):
    """Only what lies inside the window less the margin; a line that leaves it becomes parts."""
    x0, z0, x1, z1 = win.ox + margin, win.oz + margin, win.ox + win.size - margin, win.oz + win.size - margin
    out = []
    for ln in lines:
        cur = []
        for a, b in zip(ln["xz"][:-1], ln["xz"][1:]):
            d = b - a
            t0, t1 = 0.0, 1.0
            for p, q in ((-d[0], a[0] - x0), (d[0], x1 - a[0]), (-d[1], a[1] - z0), (d[1], z1 - a[1])):
                if abs(p) < 1e-12:
                    if q < 0:
                        t0, t1 = 1.0, 0.0
                elif p < 0:
                    t0 = max(t0, q / p)
                else:
                    t1 = min(t1, q / p)
            if t0 > t1:
                if len(cur) > 1:
                    out.append(dict(ln, xz=np.array(cur)))
                cur = []
                continue
            pa, pb = a + d * t0, a + d * t1
            if cur and np.hypot(*(np.array(cur[-1]) - pa)) > 1e-6:
                if len(cur) > 1:
                    out.append(dict(ln, xz=np.array(cur)))
                cur = []
            if not cur:
                cur = [pa]
            cur.append(pb)
        if len(cur) > 1:
            out.append(dict(ln, xz=np.array(cur)))
    return out


def merge_shared_ends(lines, tol):
    """Features that continue each other at an end only two of them share become one line, so simplifying leaves no kink at the old seam."""
    snap = Snap(tol)
    ends = {}
    for i, ln in enumerate(lines):
        for side, p in ((0, ln["xz"][0]), (1, ln["xz"][-1])):
            ends.setdefault(snap.add(p), []).append((i, side))
    links = {}
    for n, es in ends.items():
        if len(es) == 2 and es[0][0] != es[1][0] and lines[es[0][0]]["over"] == lines[es[1][0]]["over"]:
            links[es[0]], links[es[1]] = es[1], es[0]
    used = set()
    out = []
    order = [i for i in range(len(lines)) if (i, 0) not in links or (i, 1) not in links] + list(range(len(lines)))
    for i in order:
        if i in used:
            continue
        # walk from a free end (cycles: from anywhere, the first pass over `order` holds only lines with a free end)
        used.add(i)
        side = 1 if (i, 0) not in links else 0
        if side == 0 and (i, 1) in links:
            side = 1
        xz = lines[i]["xz"]
        if side == 0:
            xz = xz[::-1]
        names = [lines[i]["name"]]
        cur = (i, side)
        while cur in links:
            j, s = links[cur]
            if j in used:
                break
            used.add(j)
            part = lines[j]["xz"] if s == 0 else lines[j]["xz"][::-1]
            xz = np.vstack([xz, part[1:]])
            if lines[j]["name"] not in names:
                names.append(lines[j]["name"])
            cur = (j, 1 - s)
        out.append(dict(lines[i], xz=xz, name=" / ".join(n for n in names if n)))
    return out


def conflate(lines, dup_m, run_m, step=10.0):
    """Exact duplicates, reversed copies and parallel lines closer than dup_m: the longer line stays, and what runs along it is cut out of the shorter. The cut ends lie
    within dup_m of the kept line, so planarise joins them. Returns (lines, metres removed)."""
    idx = LineIndex()
    out, gone = [], 0.0
    for i in sorted(range(len(lines)), key=lambda k: -length(lines[k]["xz"])):
        ln = lines[i]
        d = densify(ln["xz"], step)
        s = arclen(d)
        near = np.array([idx.dist(p, dup_m) < dup_m for p in d])
        cuts = []
        j = 0
        while j < len(d):
            if near[j]:
                k = j
                while k + 1 < len(d) and near[k + 1]:
                    k += 1
                if s[k] - s[j] >= run_m:
                    cuts.append((s[j], s[k]))
                j = k + 1
            else:
                j += 1
        keep, a = [], 0.0
        for c0, c1 in cuts:
            if c0 > a:
                keep.append((a, c0))
            a = c1
        if a < s[-1]:
            keep.append((a, s[-1]))
        gone += sum(c1 - c0 for c0, c1 in cuts)
        for a, b in keep:
            if b - a < 2.0 * step and cuts:
                gone += b - a
                continue
            part = dict(ln, xz=sub_line(d, s, a, b) if cuts else ln["xz"])
            out.append(part)
            idx.add(len(out) - 1, part["xz"])
    return out, gone


# ---------------------------------------------------------------- planar network
class Net:
    """nodes[n] = [x, z]; edges = {id: {a, b, xz (a -> b, the ends exactly on the nodes), src (the line it came from), name, fixed, city, shoulder, over}}."""

    def __init__(self):
        self.nodes, self.edges, self.protect = [], {}, set()
        self.next_edge = 0
        self.pass_overs = []
        self.duplicates = 0
        self.road_edges = {}                 # road name -> its edges, as the last check_network made them

    def add(self, a, b, xz, **attrs):
        e = dict(attrs, a=a, b=b, xz=xz, src=xz.copy())
        self.edges[self.next_edge] = e
        self.next_edge += 1
        return self.next_edge - 1

    def inc(self):
        out = {}
        for k, e in self.edges.items():
            out.setdefault(e["a"], []).append(k)
            if e["b"] != e["a"]:
                out.setdefault(e["b"], []).append(k)
        return out

    def km(self):
        return sum(length(e["xz"]) for e in self.edges.values()) / 1000.0


def planarise(lines, cfg, dangling=True):
    """A planar graph of the lines: every crossing and every end near a line is a node shared by all of them, except where a line has `over` (pass_over). Repeats until moving
    points onto nodes has left no new crossing."""
    work = [dict(ln, xz=np.asarray(ln["xz"], float)) for ln in lines]
    for _ in range(6):
        net = _planar_pass(work, cfg, dangling)
        dangling = False
        bad = real_crossings(net)
        if not bad:
            return net
        work = [dict(fixed=e.get("fixed", False), city=e.get("city"), shoulder=e.get("shoulder"), name=e.get("name", ""), over=e.get("over", False), xz=e["xz"]) for e in net.edges.values()]
    raise RuntimeError("planarise did not converge: %d crossings left" % len(bad))


def _planar_pass(lines, cfg, dangling):
    splits = [[(0.0, ln["xz"][0]), (length(ln["xz"]), ln["xz"][-1])] for ln in lines]
    passes = []
    if dangling:
        _join_dangling(lines, splits, cfg)
        for i, ln in enumerate(lines):
            splits[i][1] = (length(ln["xz"]), ln["xz"][-1])
    net = Net()
    snap = Snap(cfg.merge_m)
    # capital lines first: their nodes keep their place. Ends and joins before crossings, and one node per crossing for both lines, so they cannot snap apart
    order = sorted(range(len(lines)), key=lambda k: (not lines[k].get("city"), k))
    placed = {}
    for i in order:
        placed[i] = [(s, snap.add(q)) for s, q in splits[i]]
    for i, si, j, sj, p in crossings([ln["xz"] for ln in lines]):
        if lines[i].get("over") or lines[j].get("over"):
            if i != j:
                passes.append({"at": [round(p[0], 1), round(p[1], 1)], "roads": [lines[i].get("name", ""), lines[j].get("name", "")]})
            continue
        n = snap.add(p)
        placed[i].append((si, n))
        placed[j].append((sj, n))
    net.pass_overs = passes
    for i in order:
        ln = lines[i]
        xz, s = ln["xz"], arclen(ln["xz"])
        attrs = {k: ln.get(k) for k in ("name", "fixed", "city", "shoulder", "over")}
        pts = sorted(placed[i], key=lambda t: t[0])
        for (s0, n0), (s1, n1) in zip(pts[:-1], pts[1:]):
            if s1 - s0 < 1e-6:
                continue
            if n0 == n1:
                if s1 - s0 < 3.0 * cfg.merge_m:
                    continue                 # collapsed onto one junction
                mid = 0.5 * (s0 + s1)        # a loop: two edges, resolve has no road from a node to itself
                nm = snap.add(at_arc(xz, s, mid), force=True)
                _add_piece(net, snap, xz, s, s0, mid, n0, nm, attrs)
                _add_piece(net, snap, xz, s, mid, s1, nm, n1, attrs)
            else:
                _add_piece(net, snap, xz, s, s0, s1, n0, n1, attrs)
    net.nodes = [list(p) for p in snap.pts]
    _drop_duplicate_edges(net, cfg)
    return net


def _add_piece(net, snap, xz, s, s0, s1, n0, n1, attrs):
    part = sub_line(xz, s, s0, s1)
    part[0], part[-1] = snap.pts[n0], snap.pts[n1]
    keep = np.concatenate([[True], np.hypot(*np.diff(part, axis=0).T) > 1e-6])
    part = part[keep]
    if len(part) == 1:
        return
    part[-1] = snap.pts[n1]
    net.add(n0, n1, part, **attrs)


def _join_dangling(lines, splits, cfg):
    """A line's end within dangle_m of another line (or far along its own) is joined to it: the end is extended to the nearest point there."""
    idx = LineIndex(max(128.0, cfg.dangle_m))
    for i, ln in enumerate(lines):
        idx.add(i, densify(ln["xz"], 200.0))
    for i, ln in enumerate(lines):
        if ln.get("over") or ln.get("city"):
            continue                         # a ring has no ends; a spur starts on the city's centre and stays there
        for side in (0, 1):
            xz = ln["xz"]
            p = xz[0] if side == 0 else xz[-1]
            r = cfg.dangle_m
            best = None
            for j in idx.near(p[0] - r, p[1] - r, p[0] + r, p[1] + r):
                if lines[j].get("over"):
                    continue
                other = lines[j]["xz"]
                s = arclen(other)
                for k in range(len(other) - 1):
                    d, t = point_segment(p, other[k], other[k + 1])
                    at = s[k] + t * (s[k + 1] - s[k])
                    if j == i and (at < 3.0 * r if side == 0 else at > s[-1] - 3.0 * r):
                        continue                 # its own line near this end
                    if d < r and (best is None or d < best[0]):
                        best = (d, j, at, other[k] + (other[k + 1] - other[k]) * t)
            if best is None:
                continue
            d, j, at, q = best
            if d > 1e-6:
                ln["xz"] = np.vstack([q, xz]) if side == 0 else np.vstack([xz, q])
                if side == 0:                    # arc positions on this line grew by d
                    splits[i] = [(s_ + d, v) for s_, v in splits[i]]
                    splits[i][0] = (0.0, q)
                if j == i and side == 0:
                    at += d
            splits[j].append((at, q))


def real_crossings(net, tol=1.0):
    """Meeting points of the net's edges that are not a node the two edges share."""
    ids = list(net.edges)
    lines = [net.edges[k]["xz"] for k in ids]
    bad = []
    for i, _, j, _, p in crossings(lines):
        a, b = net.edges[ids[i]], net.edges[ids[j]]
        if a.get("over") or b.get("over"):
            continue
        shared = {a["a"], a["b"]} & {b["a"], b["b"]}
        if any(math.hypot(net.nodes[n][0] - p[0], net.nodes[n][1] - p[1]) <= tol for n in shared):
            continue
        bad.append((ids[i], ids[j], p))
    return bad


def _drop_duplicate_edges(net, cfg):
    by = {}
    for k, e in net.edges.items():
        by.setdefault(tuple(sorted((e["a"], e["b"]))), []).append(k)
    for ks in by.values():
        if len(ks) < 2:
            continue
        ks.sort(key=lambda k: (not net.edges[k].get("city"), length(net.edges[k]["xz"])))      # a capital's own line stays: the other is cut out of the city anyway
        for k in ks[1:]:
            if k not in net.edges:
                continue
            P = resample(net.edges[k]["xz"], 20.0)
            for o in ks:
                if o != k and o in net.edges and dist_points_line(P, net.edges[o]["xz"]).max() < cfg.dup_m + cfg.merge_m:
                    del net.edges[k]
                    net.duplicates += 1
                    break


def prune_stubs(net, stub_m, marks=None):
    """Dead ends shorter than stub_m go, until none is left (an overshoot past a crossing; nodes in net.protect stay). `marks`: gets one per stub (what a dropped road leaves behind)."""
    gone = 0
    while True:
        inc = net.inc()
        drop = [es[0] for n, es in inc.items() if len(es) == 1 and n not in net.protect and es[0] in net.edges and length(net.edges[es[0]]["xz"]) < stub_m]
        if not drop:
            return gone
        for k in set(drop):
            if marks is not None:
                e = net.edges[k]
                marks.append({"kind": "road_stub_removed", "road": e.get("name", ""), "at": [round(float(e["xz"][0, 0]), 1), round(float(e["xz"][0, 1]), 1)], "length_m": round(length(e["xz"])),
                              "why": "a dead end under %g m" % stub_m})
            del net.edges[k]
            gone += 1


def dissolve_degree2(net):
    """Nodes where only two edges of the same kind meet stop being nodes, so the router sees the whole stretch."""
    while True:
        inc = net.inc()
        done = True
        for n, es in inc.items():
            if len(es) != 2 or n in net.protect:
                continue
            p, q = net.edges[es[0]], net.edges[es[1]]
            if p["a"] == p["b"] or q["a"] == q["b"] or (p.get("fixed"), p.get("city"), p.get("shoulder")) != (q.get("fixed"), q.get("city"), q.get("shoulder")):
                continue
            a = p["xz"] if p["b"] == n else p["xz"][::-1]
            b = q["xz"] if q["a"] == n else q["xz"][::-1]
            na, nb = (p["a"] if p["b"] == n else p["b"]), (q["b"] if q["a"] == n else q["a"])
            if na == nb:
                continue                     # would be a loop
            names = [v for v in (p.get("name"), q.get("name")) if v]
            attrs = {k: p.get(k) for k in ("fixed", "city", "shoulder", "over")}
            del net.edges[es[0]], net.edges[es[1]]
            net.add(na, nb, np.vstack([a, b[1:]]), name=names[0] if len(set(names)) == 1 else " / ".join(dict.fromkeys(names)), **attrs)
            done = False
            break
        if done:
            return


def components(net):
    """{node: component id} over the net's edges."""
    par = {}

    def find(x):
        par.setdefault(x, x)
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for e in net.edges.values():
        ra, rb = find(e["a"]), find(e["b"])
        if ra != rb:
            par[ra] = rb
    return {n: find(n) for n in list(par)}


# ---------------------------------------------------------------- capitals
def load_capitals(path, lib_path=None):
    """[{key, name, site [x, z], radius, footprints [(x, z, r)]}] from capitals.json (world frame). Footprints are discs round the buildings' and props' places."""
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    lib = {}
    lib_path = lib_path or os.path.join(WORKSPACE, "build", "house_lib", "index.json")
    if os.path.exists(lib_path):
        with open(lib_path, encoding="utf-8") as fh:
            lib = {u["id"]: u for u in json.load(fh)["units"]}
    groups = {e["id"]: e for e in d["entities"] if e["kind"] == "group"}
    out = []
    for c in d["cities"]:
        g = next(e for e in groups.values() if e["name"] == c["key"])
        fp, rects, discs = [], [], []
        for e in d["entities"]:
            if e.get("parent") != g["id"] or e["kind"] not in ("building", "prop"):
                continue
            u = lib.get((e.get("props") or {}).get("unit"))
            r = 5.0
            if u:
                x0, z0, x1, z1 = u["footprint"]
                r = 0.5 * math.hypot(x1 - x0, z1 - z0) + 1.5
                rects.append((c["site"][0] + e["pos"][0], c["site"][1] + e["pos"][2], x1 - x0, z1 - z0, float(e.get("yaw", 0.0))))
            else:
                discs.append((c["site"][0] + e["pos"][0], c["site"][1] + e["pos"][2], r))
            fp.append((c["site"][0] + e["pos"][0], c["site"][1] + e["pos"][2], r))
        out.append({"key": c["key"], "name": c["name"], "site": list(c["site"]), "radius": float(c["radius_m"]), "footprints": fp, "rects": rects, "discs": discs, "far": c["key"] in CONTINENT_FAR})
    return out


def ring_radius(cap, cfg):
    return cap["radius"] + cfg.ring_extra_m


def footprint_gap(c, x, z):
    """Distance from the points to the nearest footprint's edge: buildings as their real rectangles (turned as earth_capitals.rect_corners), the rest as discs. A capital without `rects` (a test) has only discs."""
    x, z = np.asarray(x, float), np.asarray(z, float)
    gap = np.full(x.shape, np.inf)
    for fx, fz, L, W, yaw in c.get("rects", ()):
        a = math.radians(yaw)
        dx, dz = x - fx, z - fz
        u, v = dx * math.cos(a) - dz * math.sin(a), dx * math.sin(a) + dz * math.cos(a)
        gap = np.minimum(gap, np.hypot(np.maximum(np.abs(u) - 0.5 * L, 0.0), np.maximum(np.abs(v) - 0.5 * W, 0.0)))
    for fx, fz, fr in c.get("discs", c["footprints"]):
        gap = np.minimum(gap, np.hypot(x - fx, z - fz) - fr)
    return gap


def capital_lines(caps, hm, water, cfg, marks):
    """Ring and spur of each capital, as fixed lines for planarise. The spur runs from the free centre over the ring (the overshoot goes as a stub)."""
    out = []
    for c in caps:
        cx, cz = c["site"]
        R = ring_radius(c, cfg)
        n = max(12, int(2.0 * math.pi * R / cfg.ring_point_m))
        t = np.linspace(0.0, 2.0 * math.pi, n + 1)
        ring = np.column_stack([cx + R * np.cos(t), cz + R * np.sin(t)])
        ring[-1] = ring[0]
        for part in ring_parts(ring, hm, water, cfg):
            out.append({"xz": part, "name": "%s ring" % c["name"], "fixed": True, "city": c["key"], "shoulder": cfg.shoulder, "over": False})
        spur = spur_line(c, R, hm, water, cfg)
        if spur is None:
            marks.append({"kind": "capital_no_spur", "name": c["name"], "at": [cx, cz], "why": "no way from the ring to the centre past the buildings: the city has only its ring"})
            continue
        out.append({"xz": spur, "name": "%s centre" % c["name"], "fixed": True, "city": c["key"], "shoulder": cfg.spur_shoulder, "over": False, "centre": True})
    return out


def ring_parts(ring, hm, water, cfg):
    """The ring less its wet runs wider than ring_gap_m: one closed line if there is none, else open arcs."""
    d = densify(ring, 4.0)
    s = arclen(d)
    wide = [(s[a], s[min(b, len(d) - 1)]) for a, b in _runs(water.wet(d[:, 0], d[:, 1], hm(d[:, 0], d[:, 1]))) if s[min(b, len(d) - 1)] - s[a] > cfg.ring_gap_m]
    if not wide:
        return [ring]
    keep, at = [], 0.0
    for a, b in wide:
        if a > at:
            keep.append((at, a))
        at = b
    if at < s[-1]:
        keep.append((at, s[-1]))
    if len(keep) > 1 and keep[0][0] == 0.0 and keep[-1][1] == s[-1]:      # the seam at s = 0 is dry: first and last arc are one
        last, first = keep.pop(), keep.pop(0)
        return [np.vstack([sub_line(ring, arclen(ring), *last), sub_line(ring, arclen(ring), *first)[1:]])] + [sub_line(ring, arclen(ring), a, b) for a, b in keep]
    return [sub_line(ring, arclen(ring), a, b) for a, b in keep]


def spur_line(c, R, hm, water, cfg):
    step = cfg.spur_grid_m
    cx, cz = c["site"]
    pad = R + 24.0 + 2.0 * step
    x0, z0 = math.floor((cx - pad) / step) * step, math.floor((cz - pad) / step) * step
    nx = nz = int(2.0 * pad / step) + 2
    gx, gz = np.meshgrid(x0 + np.arange(nx) * step, z0 + np.arange(nz) * step)
    H = hm(gx, gz) - SEA
    mult = np.where(water.wet(gx, gz, H + SEA), cfg.water_k, 1.0)
    dist = np.hypot(gx - cx, gz - cz)
    gap = footprint_gap(c, gx, gz)
    for clear in (cfg.building_clear_m + 2.0 * step, cfg.building_clear_m + step, cfg.building_clear_m, cfg.mesh_clear_m + 0.5):
        allowed = (dist < R + 24.0) & (gap > clear)
        exact = float(footprint_gap(c, np.array([cx]), np.array([cz]))[0]) >= cfg.mesh_clear_m
        if exact:
            allowed |= dist < 12.0
        near = np.where(allowed & (dist <= cfg.centre_m), dist, np.inf)     # the plaza's nearest free spot: landmarks stand round the centre
        start = np.unravel_index(int(np.argmin(near)), near.shape)
        if not np.isfinite(near[start]):
            continue
        start = (int(start[0]), int(start[1]))
        if exact:
            start = (int(round((cz - z0) / step)), int(round((cx - x0) / step)))
        goals = (dist > R + 12.0) & allowed
        path = grid_dijkstra(H, mult, allowed, start, goals, step, cfg.slope_k)
        if path is not None:
            xz = np.array([(x0 + i * step, z0 + j * step) for j, i in path])
            if exact:
                xz[0] = (cx, cz)
            for line in (smooth(xz, 9), smooth(xz, 5), xz):    # the finished line counts: smoothing cuts corners towards a building
                d = resample(line, 2.0)
                if float(footprint_gap(c, d[:, 0], d[:, 1]).min()) >= cfg.mesh_clear_m:
                    return line
    return None


def capture_ends(lines, caps, cfg, marks):
    """A road's end that stops short of a ring (within capture_m) is extended straight to the ring, so it meets it."""
    for ln in lines:
        if ln.get("fixed") or ln.get("over"):
            continue
        for side in (0, 1):
            p = ln["xz"][0] if side == 0 else ln["xz"][-1]
            for c in caps:
                R = ring_radius(c, cfg)
                v = np.array(c["site"]) - p
                d = float(np.hypot(*v))
                if R < d <= R + cfg.capture_m:
                    q = p + v / d * (d - R + 6.0)
                    ln["xz"] = np.vstack([q, ln["xz"]]) if side == 0 else np.vstack([ln["xz"], q])
                    marks.append({"kind": "capital_end_snapped", "name": c["name"], "road": ln.get("name", ""), "from": [round(float(p[0]), 1), round(float(p[1]), 1)],
                                  "to": [round(float(q[0]), 1), round(float(q[1]), 1)], "distance_m": round(d - R, 1)})
                    break
    return lines


def cut_inside_rings(net, caps, cfg):
    """What ran inside a ring goes: the city has its own streets. Its ring and spur stay."""
    gone = 0.0
    for c in caps:
        R = ring_radius(c, cfg)
        for k, e in list(net.edges.items()):
            if e.get("city") == c["key"]:
                continue
            m = at_arc(e["xz"], arclen(e["xz"]), 0.5 * length(e["xz"]))
            if math.hypot(m[0] - c["site"][0], m[1] - c["site"][1]) < R - 1.0:
                gone += length(e["xz"])
                del net.edges[k]
    return gone


def protect_centres(net, caps, cfg):
    """The centres' nodes are not stubs, and {key: the node that stands for the capital} (the centre, else the ring's first node)."""
    inc = net.inc()
    out = {}
    for c in caps:
        nodes = [(math.hypot(net.nodes[n][0] - c["site"][0], net.nodes[n][1] - c["site"][1]), n) for n in inc]
        if not nodes:
            continue
        d, n = min(nodes)
        if d <= max(cfg.merge_m, cfg.centre_m):
            net.protect.add(n)
            out[c["key"]] = n
        else:
            ring = [(abs(dd - ring_radius(c, cfg)), n2) for dd, n2 in nodes if abs(dd - ring_radius(c, cfg)) < cfg.merge_m]
            if ring:
                out[c["key"]] = min(ring)[1]
                net.protect.add(out[c["key"]])
    return out


def drop_fragments(net, centres, cfg, marks):
    """Pieces of network too small to drive anywhere: gone, with a mark. A piece with a capital stays."""
    comp = components(net)
    km, parts = {}, {}
    for k, e in net.edges.items():
        c = comp[e["a"]]
        km[c] = km.get(c, 0.0) + length(e["xz"]) / 1000.0
        parts.setdefault(c, []).append(k)
    stay = {comp.get(n) for n in centres.values()}
    gone = 0
    for c, v in km.items():
        if v >= cfg.min_net_km or c in stay:
            continue
        first = net.edges[parts[c][0]]
        marks.append({"kind": "road_dropped", "road": first.get("name", ""), "at": [round(float(first["xz"][0, 0]), 1), round(float(first["xz"][0, 1]), 1)], "length_m": round(v * 1000.0), "rule": "fragment",
                      "from": [round(float(first["xz"][0, 0]), 1), round(float(first["xz"][0, 1]), 1)], "to": [round(float(first["xz"][-1, 0]), 1), round(float(first["xz"][-1, 1]), 1)],
                      "why": "a separate piece of %.1f km (limit %g km), no capital on it" % (v, cfg.min_net_km)})
        for k in parts[c]:
            del net.edges[k]
        gone += 1
    return gone


def select_pilot(net, caps, centres, near_m=800.0):
    """Tier S: the shortest roads between the continental capitals, plus what lies within near_m of a capital's centre (its short network)."""
    inc = net.inc()
    keep = set()

    def shortest(src):
        dist, prev = {src: 0.0}, {}
        q = [(0.0, src)]
        while q:
            d, n = heapq.heappop(q)
            if d > dist[n]:
                continue
            for k in inc.get(n, ()):
                e = net.edges[k]
                m = e["b"] if e["a"] == n else e["a"]
                nd = d + length(e["xz"])
                if nd < dist.get(m, math.inf):
                    dist[m], prev[m] = nd, (n, k)
                    heapq.heappush(q, (nd, m))
        return prev
    conts = [c for c in caps if not c["far"] and c["key"] in centres]
    for c in conts:
        prev = shortest(centres[c["key"]])
        for o in conts:
            n = centres[o["key"]]
            while n in prev:
                n, k = prev[n]
                keep.add(k)
    for k, e in net.edges.items():
        m = e["xz"][len(e["xz"]) // 2]
        if e.get("city") or any(math.hypot(m[0] - c["site"][0], m[1] - c["site"][1]) < near_m for c in caps):
            keep.add(k)
    for k in list(net.edges):
        if k not in keep:
            del net.edges[k]


# ---------------------------------------------------------------- water
class Water:
    """The sea (ground under `wet_m` above sea level) and the water boxes of waters.json ([x0, z0, x1, z1, level], ground under the level)."""
    wet_m = 0.5

    def __init__(self, path=None, boxes=None):
        if path:
            with open(path) as fh:
                boxes = json.load(fh)["boxes"]
        self.b = np.asarray(boxes if boxes is not None else [], float).reshape(-1, 5)

    def _boxes(self, x, z):
        if not len(self.b):
            return self.b
        b = self.b
        return b[(b[:, 2] >= np.min(x)) & (b[:, 0] <= np.max(x)) & (b[:, 3] >= np.min(z)) & (b[:, 1] <= np.max(z))]

    def level(self, x, z):
        """Water level at the points: the highest box over them, else the sea."""
        x, z = np.asarray(x, float), np.asarray(z, float)
        lv = np.full(x.shape, SEA)
        for x0, z0, x1, z1, y in self._boxes(x, z):
            lv = np.where((x >= x0) & (x <= x1) & (z >= z0) & (z <= z1) & (y > lv), y, lv)
        return lv

    def wet(self, x, z, y):
        """True where the world ground y lies under water at (x, z)."""
        return np.asarray(y) < self.level(x, z) + np.where(self.level(x, z) == SEA, self.wet_m, 0.0)


# ---------------------------------------------------------------- router
NB = [(-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1), (-2, -1), (-2, 1), (2, -1), (2, 1), (-1, -2), (1, -2), (-1, 2), (1, 2)]
NL = [math.hypot(*n) for n in NB]


def grid_dijkstra(H, mult, allowed, start, goals, step, k):
    """Least-cost path on a grid: a move costs length x (1 + k x slope^2) x mult of the node it enters. `goals`: a (j, i) node or a bool array. [(j, i)] or None."""
    nz, nx = H.shape
    Hl, ml, al = H.tolist(), mult.tolist(), allowed.tolist()
    if isinstance(goals, tuple):
        gl = None
        goal = goals
    else:
        gl, goal = goals.tolist(), None
    dist = [[math.inf] * nx for _ in range(nz)]
    prev = {}
    dist[start[0]][start[1]] = 0.0
    q = [(0.0, start)]
    moves = [(dj, di, L * step) for (dj, di), L in zip(NB, NL)]
    while q:
        d, (j, i) = heapq.heappop(q)
        if d > dist[j][i]:
            continue
        if (j, i) == goal or (gl is not None and gl[j][i]):
            path = [(j, i)]
            while path[-1] != start:
                path.append(prev[path[-1]])
            return path[::-1]
        h0 = Hl[j][i]
        for dj, di, L in moves:
            u, v = j + dj, i + di
            if 0 <= u < nz and 0 <= v < nx and al[u][v]:
                s = (Hl[u][v] - h0) / L
                nd = d + L * (1.0 + k * s * s) * ml[u][v]
                if nd < dist[u][v]:
                    dist[u][v] = nd
                    prev[(u, v)] = (j, i)
                    heapq.heappush(q, (nd, (u, v)))
    return None


def smooth(xz, width=9):
    """Box filter over the grid staircase, the ends kept."""
    if len(xz) < 3:
        return xz
    ker = np.ones(width) / width
    h = width // 2
    x = np.convolve(np.pad(xz[:, 0], h, "edge"), ker, "valid")
    z = np.convolve(np.pad(xz[:, 1], h, "edge"), ker, "valid")
    out = np.column_stack([x, z])
    out[0], out[-1] = xz[0], xz[-1]
    return out


def route_band(src, hm, water, idx, skip, free, band, step, cfg):
    """Least-cost path along the polyline src, inside `band` m of it, off every other line of idx by clear_m (except within node_free_m of the points in `free`). None if there is none."""
    pad = band + 2.0 * step
    x0, z0 = math.floor((src[:, 0].min() - pad) / step) * step, math.floor((src[:, 1].min() - pad) / step) * step
    nx, nz = int((src[:, 0].max() + pad - x0) / step) + 2, int((src[:, 1].max() + pad - z0) / step) + 2
    allowed = np.zeros((nz, nx), bool)
    rw = int(math.ceil(band / step)) + 1
    gi, gj = x0 + np.arange(nx) * step, z0 + np.arange(nz) * step
    for p in resample(src, max(step * 2.0, band / 2.0)):
        i, j = int((p[0] - x0) / step), int((p[1] - z0) / step)
        a, b, c, d = max(0, j - rw), min(nz, j + rw + 1), max(0, i - rw), min(nx, i + rw + 1)
        allowed[a:b, c:d] |= np.hypot(gi[c:d][None, :] - p[0], gj[a:b][:, None] - p[1]) <= band
    H = np.zeros(allowed.shape)
    mult = np.ones(allowed.shape)
    jj, ii = np.nonzero(allowed)
    wx, wz = gi[ii], gj[jj]
    y = hm(wx, wz)
    H[jj, ii] = y - SEA
    mult[jj, ii] = np.where(water.wet(wx, wz, y), cfg.water_k, 1.0)
    clear = max(cfg.clear_m, 1.25 * step)
    free_r = max(cfg.node_free_m, 2.0 * step)
    for k in idx.near(x0, z0, x0 + nx * step, z0 + nz * step):
        if k in skip:
            continue
        line = idx.lines[k]
        for a, b in zip(line[:-1], line[1:]):
            if max(a[0], b[0]) + clear < x0 or min(a[0], b[0]) - clear > x0 + nx * step or max(a[1], b[1]) + clear < z0 or min(a[1], b[1]) - clear > z0 + nz * step:
                continue
            i0, i1 = max(0, int((min(a[0], b[0]) - clear - x0) / step)), min(nx, int((max(a[0], b[0]) + clear - x0) / step) + 2)
            j0, j1 = max(0, int((min(a[1], b[1]) - clear - z0) / step)), min(nz, int((max(a[1], b[1]) + clear - z0) / step) + 2)
            if i0 >= i1 or j0 >= j1:
                continue
            d = b - a
            L2 = max(float(d @ d), 1e-9)
            rx, rz = gi[i0:i1][None, :] - a[0], gj[j0:j1][:, None] - a[1]
            t = np.clip((rx * d[0] + rz * d[1]) / L2, 0.0, 1.0)
            allowed[j0:j1, i0:i1] &= np.hypot(rx - t * d[0], rz - t * d[1]) > clear
    for p in free:
        i, j = int((p[0] - x0) / step), int((p[1] - z0) / step)
        rf = int(free_r / step) + 1
        a, b, c, e = max(0, j - rf), min(nz, j + rf + 1), max(0, i - rf), min(nx, i + rf + 1)
        if a < b and c < e:
            mask = np.hypot(gi[c:e][None, :] - p[0], gj[a:b][:, None] - p[1]) <= free_r
            sub = allowed[a:b, c:e]
            new = mask & ~sub                # outside the band or behind a barrier: no height read yet
            if new.any():
                nj, ni = np.nonzero(new)
                wy = hm(gi[c:e][ni], gj[a:b][nj])
                H[a:b, c:e][nj, ni] = wy - SEA
                mult[a:b, c:e][nj, ni] = np.where(water.wet(gi[c:e][ni], gj[a:b][nj], wy), cfg.water_k, 1.0)
            sub |= mask
    start = (int(round((src[0, 1] - z0) / step)), int(round((src[0, 0] - x0) / step)))
    goal = (int(round((src[-1, 1] - z0) / step)), int(round((src[-1, 0] - x0) / step)))
    for j, i in (start, goal):
        allowed[j, i] = True
    path = grid_dijkstra(H, mult, allowed, start, goal, step, cfg.slope_k)
    if path is None:
        return None
    xz = np.array([(x0 + i * step, z0 + j * step) for j, i in path])
    if len(xz) < 2:
        return src
    xz[0], xz[-1] = src[0], src[-1]
    return xz


def route_edge(net, k, hm, water, idx, cfg):
    """The edge's line from the terrain, inside the band. Returns the new line, or None to stay on the source."""
    e = net.edges[k]
    src = e["src"]
    L = length(src)
    if L < 2.0 * cfg.node_free_m:
        return None
    free = [src[0], src[-1]]
    skip = {k}
    if L > cfg.piece_route_m:
        coarse = route_band(src, hm, water, idx, skip, free, cfg.band_m, cfg.coarse_m, cfg)
        if coarse is None:
            coarse = src
        coarse = smooth(coarse, 3)
        s = arclen(coarse)
        n = max(1, int(round(s[-1] / cfg.piece_route_m)))
        cuts = np.linspace(0.0, s[-1], n + 1)
        parts = []
        for a, b in zip(cuts[:-1], cuts[1:]):
            part = sub_line(coarse, s, a, b)
            r = route_band(part, hm, water, idx, skip, free, cfg.fine_band_m, cfg.grid_m, cfg)
            if r is None:
                return None
            parts.append(r if not parts else r[1:])
        line = np.vstack(parts)
    else:
        line = route_band(src, hm, water, idx, skip, free, cfg.band_m, cfg.grid_m, cfg)
        if line is None:
            return None
    line = smooth(line)
    if length(line) > cfg.detour_max * max(L, 1.0):
        return None
    return line


def route_network(net, hm, water, cfg, log=lambda m: None):
    """Routes every edge that is not fixed, longest first. The other edges' current lines are barriers, so a planar net stays planar at every step."""
    idx = LineIndex(256.0)
    for k, e in net.edges.items():
        if not e.get("over"):
            idx.add(k, e["xz"])
    routed = kept = 0
    t0 = time.process_time()
    for k in sorted(net.edges, key=lambda q: -length(net.edges[q]["xz"])):
        e = net.edges[k]
        if e.get("fixed") or e.get("over"):
            continue
        line = route_edge(net, k, hm, water, idx, cfg)
        if line is None:
            kept += 1
            continue
        e["xz"] = line
        idx.add(k, line)
        routed += 1
    log("routed %d edges, %d stayed on the source, %.1f CPU-s" % (routed, kept, time.process_time() - t0))
    return routed, kept


# ---------------------------------------------------------------- heights
def _tighten(y, ground, floor, adj, sweeps=60, ceiling=None):
    """Each point as near its ground as its neighbours allow. A point stays between max(neighbour - w) and min(neighbour + w), so every sweep keeps the profile grade limited.
    `ceiling`: a grade-consistent upper bound (an envelope) a point never rises over, unless its floor is higher."""
    y = y.tolist()
    g, f = ground.tolist(), floor.tolist()
    c = ceiling.tolist() if ceiling is not None else [math.inf] * len(y)
    order = list(range(len(y)))
    for sw in range(sweeps):
        moved = 0.0
        for i in (order if sw % 2 == 0 else reversed(order)):
            lo, hi = f[i], max(c[i], f[i])
            for j, w in adj[i]:
                lo = max(lo, y[j] - w)
                hi = min(hi, y[j] + w)
            v = min(max(g[i], lo), hi)
            moved = max(moved, abs(v - y[i]))
            y[i] = v
        if moved < 1e-3:
            break
    return np.array(y)


def _envelope(values, adj):
    """Smallest value reachable: dist[i] = min over j of (values[j] + weighted distance j -> i)."""
    dist = list(values)
    q = [(v, i) for i, v in enumerate(dist)]
    heapq.heapify(q)
    while q:
        d, i = heapq.heappop(q)
        if d > dist[i]:
            continue
        for j, w in adj[i]:
            nd = d + w
            if nd < dist[j]:
                dist[j] = nd
                heapq.heappush(q, (nd, j))
    return np.array(dist)


def lake_fill(d, y, water, cfg):
    """Fill allowed over the ground at the points d (ground y) before the road's bank reaches a lake. The corridor bake runs a road's bank out to mesh_clear_m +
    max(shoulder, r6_track.CORRIDOR_BANK x fill), so at distance D from a water box over the sea the road may stand (D - mesh_clear_m) / CORRIDOR_BANK over its ground
    (0 once D - mesh_clear_m is under the shoulder: its bank reaches the water at any height). inf where no lake is near; the sea's coast is D4's business. A point
    under a box's surface gets 0 (its floor, the water crossing, wins in solve_heights)."""
    out = np.full(len(d), np.inf)
    lakes = water.b[water.b[:, 4] > SEA] if len(water.b) else water.b
    if not cfg.lake_banks or not len(lakes):
        return out
    reach = cfg.lake_reach_m
    x, z = d[:, 0], d[:, 1]
    near = lakes[(lakes[:, 2] + reach >= x.min()) & (lakes[:, 0] - reach <= x.max()) & (lakes[:, 3] + reach >= z.min()) & (lakes[:, 1] - reach <= z.max())]
    for x0, z0, x1, z1, lv in near:
        D = np.hypot(np.maximum(np.maximum(x0 - x, x - x1), 0.0), np.maximum(np.maximum(z0 - z, z - z1), 0.0))
        free = D - cfg.mesh_clear_m
        out = np.minimum(out, np.where((D < reach) & (y > lv), np.where(free >= cfg.shoulder, free / T.CORRIDOR_BANK, 0.0), np.inf))
    return out


def solve_heights(net, hm, water, cfg, plateau=None, sample=8.0):
    """Control points (`e["cp"]` every point_m) and heights (`e["y"]`) of every edge, one solution over the whole network (the module's doc). `plateau`: {node: radius} over plateau_m."""
    plateau = plateau or {}
    inc = net.inc()
    n_nodes = len(net.nodes)
    ground, floor, ceil = {}, {}, {}
    ids = n_nodes
    per = {}
    gv, fv, cv, adj = {}, {}, {}, {}
    tcap, tv = {}, {}                                                  # RD-11: the fill cap's ceilings (tunnel_fill_m over the ground)

    def link(a, b, w):
        adj.setdefault(a, []).append((b, w))
        adj.setdefault(b, []).append((a, w))
    for k, e in net.edges.items():
        step_cp = cfg.spur_point_m if e.get("shoulder") == cfg.spur_shoulder else cfg.point_m
        cp = resample(e["xz"], step_cp)
        e["cp"] = cp
        s_cp = arclen(cp)
        d = resample(e["xz"], sample)
        s_d = arclen(d)
        y = hm(d[:, 0], d[:, 1])
        fl = water.level(d[:, 0], d[:, 1]) + cfg.floor_m
        top = y + lake_fill(d, y, water, cfg)
        cap = y + (cfg.tunnel_fill_m if cfg.tunnel_fill_m > 0 else np.inf)
        h = step_cp * 0.5
        g_cp, f_cp, c_cp, t_cp = np.zeros(len(cp)), np.zeros(len(cp)), np.zeros(len(cp)), np.zeros(len(cp))
        for i, s in enumerate(s_cp):
            m = np.abs(s_d - s) <= h
            if not m.any():
                m[int(np.argmin(np.abs(s_d - s)))] = True
            g_cp[i] = np.maximum(y[m], fl[m]).mean()
            f_cp[i] = fl[m].max()
            c_cp[i] = top[m].min()
            t_cp[i] = min(cap[m].min(), c_cp[i])
        idx = [e["a"]] + list(range(ids, ids + len(cp) - 2)) + [e["b"]]
        ids += len(cp) - 2
        per[k] = idx
        for i, n in enumerate(idx):
            if n >= n_nodes:
                gv[n], fv[n], cv[n], tv[n] = float(g_cp[i]), float(f_cp[i]), float(c_cp[i]), float(t_cp[i])
            else:
                ground.setdefault(n, []).append(float(g_cp[i]))
                floor.setdefault(n, []).append(float(f_cp[i]))
                ceil.setdefault(n, []).append(float(c_cp[i]))
                tcap.setdefault(n, []).append(float(t_cp[i]))
        for i in range(len(idx) - 1):
            L = float(s_cp[i + 1] - s_cp[i])
            grade = cfg.grade * cfg.grade_margin * e.get("grade_k", 1.0)
            for end, dist0 in ((e["a"], s_cp[i]), (e["b"], s_cp[-1] - s_cp[i + 1])):
                if len(inc.get(end, ())) >= 3 or end in plateau:
                    if dist0 < plateau.get(end, cfg.plateau_m):
                        grade = cfg.plateau_grade
            link(idx[i], idx[i + 1], L * grade)
    for n, v in ground.items():
        gv[n] = float(np.mean(v))
        fv[n] = float(np.max(floor[n]))
        cv[n] = float(np.min(ceil[n]))
        tv[n] = float(np.min(tcap[n]))
    # compact index for the arrays
    keys = sorted(gv)
    pos = {n: i for i, n in enumerate(keys)}
    adjl = [[(pos[b], w) for b, w in adj.get(n, ())] for n in keys]
    g = np.array([gv[n] for n in keys])
    f = np.array([fv[n] for n in keys])
    c = np.array([cv[n] for n in keys])
    tc = np.array([tv[n] for n in keys])
    L = _envelope(g.tolist(), adjl)
    U = -_envelope((-g).tolist(), adjl)
    F = -_envelope((-f).tolist(), adjl)
    C = _envelope(np.where(np.isfinite(c), c, 1e9).tolist(), adjl)      # the highest grade-limited profile that keeps every bank out of the lakes
    held = C < 0.5 * (L + U) - 0.5                                     # the lakes hold these points lower than the solve would put them
    if cfg.tunnel_fill_m > 0:                                          # RD-11: the fill cap as well (it holds no edge for drop_lake_cuts: its deep cuts are bored)
        C = _envelope(np.where(np.isfinite(tc), tc, 1e9).tolist(), adjl)
    Y = _tighten(np.maximum(np.minimum(0.5 * (L + U), C), F), g, f, adjl, ceiling=C)
    for k, e in net.edges.items():
        e["y"] = np.array([Y[pos[n]] for n in per[k]])
        e["lake_held"] = bool(any(held[pos[n]] for n in per[k]))
    node_y = {n: float(Y[pos[n]]) for n in keys if n < n_nodes}
    return node_y


# ---------------------------------------------------------------- roads
def _away(e, n, r=48.0):
    """Unit vector from node n into edge e."""
    xz = e["xz"] if e["a"] == n else e["xz"][::-1]
    s = arclen(xz)
    p = at_arc(xz, s, min(r, s[-1]))
    v = p - xz[0]
    return v / max(float(np.hypot(*v)), 1e-9)


def build_strokes(net, max_turn=45.0):
    """Edges chained into roads that run straight through their junctions (vanilla: the through road is one line, the branch joins it): [[(edge, reversed)]]. A road never visits a node twice."""
    inc = net.inc()
    used, strokes = set(), []
    cos_t = math.cos(math.radians(max_turn))
    for k in sorted(net.edges, key=lambda q: (-length(net.edges[q]["xz"]), q)):
        if k in used:
            continue
        used.add(k)
        e0 = net.edges[k]
        seq = [(k, False)]
        seen = {e0["a"], e0["b"]}
        for side in (1, 0):            # 1: on from b; 0: back from a
            cur = e0["b"] if side else e0["a"]
            last = k
            while True:
                cands = [q for q in inc.get(cur, ()) if q not in used and net.edges[q].get("shoulder") == e0.get("shoulder")]
                if not cands:
                    break
                back = _away(net.edges[last], cur)
                best, bv = None, -2.0
                for q in cands:
                    v = -float(back @ _away(net.edges[q], cur))
                    if v > bv:
                        best, bv = q, v
                if len(inc[cur]) > 2 and bv < cos_t:
                    break
                ne = net.edges[best]
                other = ne["b"] if ne["a"] == cur else ne["a"]
                if other in seen:
                    break
                used.add(best)
                seen.add(other)
                if side:
                    seq.append((best, ne["b"] == cur))
                else:
                    seq.insert(0, (best, ne["a"] == cur))
                cur, last = other, best
        strokes.append(seq)
    return strokes


def emit_roads(net, strokes, cfg):
    """Road curves (r6_track's format) of the strokes. A junction names the first road at its node as the target."""
    roads, at_node = [], {}
    for r, seq in enumerate(strokes):
        pts, nodes = [], {}
        names = []
        for k, rev in seq:
            e = net.edges[k]
            cp, y = (e["cp"][::-1], e["y"][::-1]) if rev else (e["cp"], e["y"])
            first, last = (e["b"], e["a"]) if rev else (e["a"], e["b"])
            start = len(pts) - 1 if pts else 0
            row = [[round(float(cp[i, 0]), 3), round(float(y[i]), 3), round(float(cp[i, 1]), 3)] for i in range(len(cp))]
            pts += row if not pts else row[1:]
            nodes[start] = first
            nodes[len(pts) - 1] = last
            if e.get("name") and e["name"] not in names:
                names.append(e["name"])
        L = float(np.hypot(*np.diff(np.array(pts)[:, [0, 2]], axis=0).T).sum())
        road = {"kind": "road", "name": "eu_%04d" % r, "points": pts, "segments": max(1, int(math.ceil(L / cfg.piece_m))), "closed": False, "preset": cfg.preset,
                "shoulder": float(net.edges[seq[0][0]].get("shoulder") or cfg.shoulder), "source": " / ".join(names)[:200]}
        roads.append(road)
        for i, n in nodes.items():
            at_node.setdefault(n, []).append((r, i, len(pts)))
    for n, ms in at_node.items():
        if len(ms) < 2:
            continue
        t, ti, tm = ms[0]

        def ref(i, m):
            return "start" if i == 0 else "end" if i == m - 1 else i
        for r, i, m in ms[1:]:
            roads[r].setdefault("junctions", []).append({"at": ref(i, m), "to": {"road": roads[t]["name"], "point": ref(ti, tm)}})
    return roads, at_node


def network_regions(roads):
    """EdgeRegions as r6_build.graph_network gives them, over the resolved network: {node key: region}, and per road its nets. Regions = connected components of the road objects."""
    nets, classes = T.resolve(roads)
    par = {}

    def find(x):
        par.setdefault(x, x)
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    edges = []
    for cv, net in zip(roads, nets):
        keys = net["keys"]
        for _, _, a, b in T.net_segments(cv, net):
            edges.append((keys[a], keys[b]))
            par[find(keys[a])] = find(keys[b])
    return {k: find(k) for k in list(par)}, nets, classes, edges


def piece_lengths(roads, nets):
    out = []
    for cv, net in zip(roads, nets):
        for spl, _, _, _ in T.net_segments(cv, net):
            out.append(float(T.arclen(T.cat_sample(spl, 2.0))[-1]))
    return out


def dense_lines(roads, nets, step=4.0):
    return [T.curve_dense(cv, step, net) for cv, net in zip(roads, nets)]


def crossings_without_junction(roads, nets, classes, net_passes=(), step=4.0, tol=12.0):
    """Meeting points of the final splines that are no shared node of both roads (or a road with itself), declared pass-overs aside: [(road, road, x, z)]. This is the plan's acceptance count."""
    lines = dense_lines(roads, nets, step)
    shared = {}
    for cl in classes.values():
        ms = sorted({i for i, _ in cl["members"]})
        for a in range(len(ms)):
            for b in range(a, len(ms)):
                shared.setdefault((ms[a], ms[b]), []).append(cl["pos"])
    bad, seen = [], set()
    for i, _, j, _, p in crossings([d[:, [0, 2]] for d in lines], every=64.0):
        if any(math.hypot(q[0] - p[0], q[2] - p[1]) <= tol for q in shared.get((i, j), ())):
            continue
        if any(math.hypot(o["at"][0] - p[0], o["at"][1] - p[1]) <= tol and all(any(n in roads[q].get("source", "") for n in o["roads"]) for q in (i, j)) for o in net_passes):
            continue
        key = (i, j, round(p[0] / 8.0), round(p[1] / 8.0))      # a sample on the crossing touches two segments
        if key not in seen:
            seen.add(key)
            bad.append((roads[i]["name"], roads[j]["name"], round(p[0], 1), round(p[1], 1)))
    return bad


# ---------------------------------------------------------------- bake and rules (real corridor code, real road_rules; the map stays a read-only memory map)
class Baker:
    """r6_track.BakePlan over one scratch copy of the map: each bake writes only the touched blocks and gives back the blocks the last bake touched and this one does not, so a
    repair round costs the corridors, not a 4.3 GB copy."""

    def __init__(self, pads, out, origin):
        self.pads, self.out = pads, out
        self.hm = T.HM(pads, origin, mapped=True)
        self.touched = set()
        if not os.path.exists(out) or os.path.getsize(out) != os.path.getsize(pads):
            shutil.copyfile(pads, out)
        else:                                   # a run before this one left its blocks in the copy
            self.touched = self._read_touched()
        side = pads + ".json"
        if os.path.exists(side):
            shutil.copyfile(side, out + ".json")

    def _state(self):
        return self.out + ".touched.json"

    def _read_touched(self):
        if not os.path.exists(self._state()):
            return {"all"}
        with open(self._state()) as fh:
            return {tuple(v) for v in json.load(fh)}

    def bake(self, paths):
        hm = self.hm
        plan = T.BakePlan(hm, paths)
        B = plan.block
        mm = np.load(self.out, mmap_mode="r+")
        if self.touched == {"all"}:
            mm[:] = np.asarray(hm.a)
            self.touched = set()
        for br, bc in self.touched - set(plan.work):
            b0, b1, c0, c1 = br * B, min((br + 1) * B, hm.rows), bc * B, min((bc + 1) * B, hm.cols)
            mm[b0:b1, c0:c1] = hm.a[b0:b1, c0:c1]
        mm.flush()
        del mm
        stats = plan.run(self.out, sorted(plan.work))
        self.touched = set(plan.work)
        with open(self._state(), "w") as fh:
            json.dump(sorted(self.touched), fh)
        return {"blocks": len(plan.work), "samples": sum(len(m.D) for m in plan.members.values()),
                "cut_m": round(max((v[3] for v in stats.values()), default=0.0), 1), "fill_m": round(max((v[4] for v in stats.values()), default=0.0), 1)}


def write_curves(roads, out):
    """One curve json per road and the list, as the heightmap step writes them."""
    d = os.path.join(out, "curves")
    os.makedirs(d, exist_ok=True)
    for f in os.listdir(d):
        os.remove(os.path.join(d, f))
    paths = []
    for r in roads:
        p = os.path.join(d, r["name"] + ".curve.json")
        with open(p, "w") as fh:
            json.dump({k: v for k, v in r.items() if k != "source"}, fh)
        paths.append(p)
    with open(os.path.join(out, "list.txt"), "w") as fh:
        fh.write("\n".join(os.path.basename(p) for p in paths) + "\n")
    return paths


def write_sites(paths, out):
    """The real r6_track.cmd_sites."""
    base = os.path.join(out, "sites_base.json")
    with open(base, "w") as fh:
        json.dump({"cell": [0, 0], "sites": []}, fh)
    sites = os.path.join(out, "sites.json")
    stdout, sys.stdout = sys.stdout, open(os.devnull, "w")
    try:
        T.cmd_sites(base, sites, paths, {})
    finally:
        sys.stdout.close()
        sys.stdout = stdout
    return sites


def run_rules(baked, sites, paths, origin, material, style=None, hm_range="-200,800"):
    """The real road_rules.check_all, with the layer's generator style: Europe's climate zones decide the materials under a road."""
    import road_rules
    spans = []
    err, warn, n = road_rules.check_all(baked, sites, paths, tuple(int(v) for v in worldlayout.cell_of(*origin)), hm_range, material, spans, style=style)
    return err, warn, n, spans


def load_style(path):
    """A generator style file. The test corpus names its own folder `@in`."""
    if not path:
        return None
    with open(path, encoding="utf-8") as fh:
        return json.loads(fh.read().replace("@in", os.path.dirname(os.path.abspath(path)).replace(os.sep, "/")))


def set_world(hm_path):
    """The layout the heightmap was made for, from its sidecar: the rules' material check refuses any other."""
    side = hm_path + ".json"
    world = None
    if os.path.exists(side):
        with open(side) as fh:
            world = json.load(fh).get("world")
    if world:
        os.environ[worldlayout.ENV] = world
        worldlayout.from_env(world)


# ---------------------------------------------------------------- repair
def edge_near(net, x, z, within=40.0, skip_city=False, among=None):
    """The nearest edge within `within`. `among`: only these (the road that failed), else any."""
    if among:
        k = edge_near(net, x, z, within, skip_city)
        best, bd = None, within
        p = np.array([[x, z]])
        for q in among:
            e = net.edges.get(q)
            if e is None or (skip_city and e.get("city")):
                continue
            d = float(dist_points_line(p, e["xz"])[0])
            if d < bd:
                best, bd = q, d
        return best if best is not None else k
    best, bd = None, within
    p = np.array([[x, z]])
    for k, e in net.edges.items():
        if skip_city and e.get("city"):
            continue
        xz = e["xz"]
        if xz[:, 0].min() - bd > x or xz[:, 0].max() + bd < x or xz[:, 1].min() - bd > z or xz[:, 1].max() + bd < z:
            continue
        d = float(dist_points_line(p, xz)[0])
        if d < bd:
            best, bd = k, d
    return best


def must_keep(net, k, centres, caps):
    """True if taking edge k out separates two capitals that are connected now."""
    comp = components(net)
    e = net.edges.pop(k)
    after = components(net)
    net.edges[k] = e
    for c in caps:
        for o in caps:
            a, b = centres.get(c["key"]), centres.get(o["key"])
            if a is None or b is None or a == b:
                continue
            if comp.get(a) is not None and comp.get(a) == comp.get(b) and (after.get(a) is None or after.get(a) != after.get(b)):
                return True
    return False


def repair_step(net, spans, state, centres, caps, cfg, marks):
    """One round of repairs for the failed rule runs. Per place: first a longer level stretch round the junction it is near, then the edge goes back on its source line, then half its
    grade (a sag at a bend takes the strip off the spline by a few cm over the limit), then the edge goes (with a mark), unless it holds capitals together or is a capital's own: that error
    stays listed. Returns the number of changes."""
    changed = 0
    done = set()
    inc = net.inc()
    for sp in spans:
        for run in sp["runs"]:
            mid = run[len(run) // 2]
            cross = sp["rule"] == "CROSS"     # the splines cross: a level stretch or a lower grade changes nothing, and a capital's own line is not the one to move
            k = edge_near(net, mid[0], mid[1], skip_city=cross, among=net.road_edges.get(sp["road"]))
            if k is None or k in done:
                continue
            done.add(k)
            e = net.edges[k]
            lvl = state["level"].get(k, 0)
            near = [n for n in (e["a"], e["b"]) if math.hypot(net.nodes[n][0] - mid[0], net.nodes[n][1] - mid[1]) < max(cfg.plateau_max_m, 2.0 * state["plateau"].get(n, cfg.plateau_m))
                    and len(inc.get(n, ())) >= 2]
            grown = False
            for n in () if cross else near:
                r = state["plateau"].get(n, cfg.plateau_m)
                if r < cfg.plateau_max_m:
                    state["plateau"][n] = min(cfg.plateau_max_m, r * 2.0)
                    grown = True
                    marks.append({"kind": "road_moved", "road": e.get("name", ""), "at": mid, "how": "level for %g m round its junction" % state["plateau"][n], "why": "rule %s" % sp["rule"]})
            if grown:
                changed += 1
                continue
            if lvl == 0 and not e.get("fixed") and not np.array_equal(e["xz"], e["src"]):
                e["xz"] = e["src"].copy()
                state["level"][k] = 1
                changed += 1
                marks.append({"kind": "road_moved", "road": e.get("name", ""), "at": mid, "how": "back on the source line", "why": "rule %s" % sp["rule"]})
                continue
            if not cross and e.get("grade_k", 1.0) > 0.25:
                e["grade_k"] = e.get("grade_k", 1.0) * 0.5
                changed += 1
                marks.append({"kind": "road_moved", "road": e.get("name", ""), "at": mid, "how": "grade x %g" % e["grade_k"], "why": "rule %s" % sp["rule"]})
                continue
            if e.get("city") and e.get("shoulder") == cfg.spur_shoulder:     # the ring holds the city: the capital stands on its ring from here on
                key = e["city"]
                ring = e["b"] if centres.get(key) == e["a"] else e["a"]
                centres[key] = ring
                net.protect.add(ring)
                marks.append({"kind": "capital_no_spur", "name": key, "at": mid, "why": "rule %s still fails on the spur: the city has only its ring" % sp["rule"]})
                del net.edges[k]
                changed += 1
                continue
            if must_keep(net, k, centres, caps) or e.get("city"):
                state["kept"].add(k)
                continue
            m = run[len(run) // 2]
            marks.append({"kind": "road_dropped", "road": e.get("name", ""), "at": m, "length_m": round(length(e["xz"])), "rule": sp["rule"],
                          "from": [round(v, 1) for v in net.nodes[e["a"]]], "to": [round(v, 1) for v in net.nodes[e["b"]]],
                          "why": "rule %s still fails after a level stretch at the junction and the source line" % sp["rule"]})
            del net.edges[k]
            changed += 1
    return changed


# ---------------------------------------------------------------- checks on the result
def _runs(mask):
    """(start, stop) index pairs of the True runs."""
    d = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))


def water_runs(xz, hm, water, step=4.0, min_m=8.0):
    """Wet stretches of a line: [{from, to, width_m, depth_m, kind}]. kind: `sea` (under sea level) or `lake` (a water box)."""
    d = resample(xz, step)
    y = hm(d[:, 0], d[:, 1])
    lv = water.level(d[:, 0], d[:, 1])
    w = water.wet(d[:, 0], d[:, 1], y)
    s = arclen(d)
    out = []
    for a, b in _runs(w):
        b1 = min(b, len(d) - 1)
        if s[b1] - s[a] < min_m:
            continue
        out.append({"from": [round(float(d[a, 0]), 1), round(float(d[a, 1]), 1)], "to": [round(float(d[b1, 0]), 1), round(float(d[b1, 1]), 1)], "width_m": round(float(s[b1] - s[a]), 1),
                    "depth_m": round(float((lv[a:b] - y[a:b]).max()), 1), "kind": "sea" if float(lv[a:b].max()) <= SEA else "lake"})
    return out


def drop_wide_water(net, hm, water, centres, caps, cfg, marks):
    """D4: no sea crossings. An edge with a wet run wider than fill_max_m goes; if it holds capitals together, it stays and is marked (a decision for the user)."""
    gone = 0
    for k, e in list(net.edges.items()):
        if e.get("fixed"):
            continue
        wide = [r for r in water_runs(e["xz"], hm, water) if r["width_m"] > cfg.fill_max_m]
        if not wide:
            continue
        if must_keep(net, k, centres, caps):
            marks.append({"kind": "road_wide_water_kept", "road": e.get("name", ""), "water": wide, "why": "holds capitals together"})
            continue
        marks.append({"kind": "road_dropped", "road": e.get("name", ""), "at": wide[0]["from"], "length_m": round(length(e["xz"])), "rule": "D4",
                      "from": [round(v, 1) for v in net.nodes[e["a"]]], "to": [round(v, 1) for v in net.nodes[e["b"]]],
                      "why": "a wet run of %.0f m (limit %.0f m): a sea crossing (D4)" % (wide[0]["width_m"], cfg.fill_max_m)})
        del net.edges[k]
        gone += 1
    return gone


def edge_cut(e, hm, step=8.0):
    """Deepest cut (m) under an edge's solved control points, and where: (depth, [x, z])."""
    cp, y = e["cp"], e["y"]
    s = arclen(cp)
    t = np.arange(0.0, max(float(s[-1]), step), step)
    x, z, yy = np.interp(t, s, cp[:, 0]), np.interp(t, s, cp[:, 1]), np.interp(t, s, y)
    dy = hm(x, z) - yy
    j = int(np.argmax(dy))
    return float(dy[j]), [round(float(x[j]), 1), round(float(z[j]), 1)]


def drop_lake_cuts(net, hm, water, centres, caps, cfg, marks, plateau=None, log=lambda m: None):
    """Lakes keep their water (solve_heights holds roads low near them) but a road coming down a slope far steeper than the grade then cuts deep into the hill above
    the shore. An edge the lakes hold whose cut goes deeper than lake_cut_max_m goes, with a mark (a tunnel or hairpins would be its way down, RD-11), unless it holds
    capitals together; then the heights are solved again, since the network changed. Returns the number of edges dropped."""
    gone = 0
    lake_cfg = Cfg(**dict(vars(cfg), tunnel_fill_m=0.0))      # RD-11: the lakes' rule on the heights without the fill cap (its deeper cuts are bored, they drop no edge)
    for _ in range(cfg.lake_rounds):
        solve_heights(net, hm, water, lake_cfg, plateau)
        bad = []
        for k, e in net.edges.items():
            if e.get("lake_held") and not e.get("lake_kept"):
                depth, at = edge_cut(e, hm)
                if depth > cfg.lake_cut_max_m:
                    bad.append((depth, k, at))
        dropped = 0
        for depth, k, at in sorted(bad, key=lambda b: (-b[0], b[1])):
            if k not in net.edges:
                continue
            e = net.edges[k]
            if must_keep(net, k, centres, caps) or e.get("city"):
                marks.append({"kind": "road_lake_cut_kept", "road": e.get("name", ""), "at": at, "depth_m": round(depth, 1), "why": "holds capitals together"})
                e["lake_kept"] = True
                continue
            marks.append({"kind": "road_dropped", "road": e.get("name", ""), "at": at, "length_m": round(length(e["xz"])), "rule": "LAKE",
                          "from": [round(v, 1) for v in net.nodes[e["a"]]], "to": [round(v, 1) for v in net.nodes[e["b"]]],
                          "why": "kept off the lake, it would cut %.0f m deep into the slope above (limit %.0f m)" % (depth, cfg.lake_cut_max_m)})
            del net.edges[k]
            dropped += 1
        gone += dropped
        log("lakes: %d edges held low by a lake cut over %.0f m deep, %d dropped" % (len(bad), cfg.lake_cut_max_m, dropped))
        if not dropped:
            break
        prune_stubs(net, cfg.stub_m, marks)
    return gone


def earthwork_marks(roads, nets, hm, cfg):
    """D5: stretches cut deeper than cut_warn_m; the high fills beside them. And the worst numbers."""
    marks = []
    worst_cut = worst_fill = worst_grade = 0.0
    for cv, net in zip(roads, nets):
        D = T.curve_dense(cv, 8.0, net)
        dy = hm(D[:, 0], D[:, 2]) - D[:, 1]
        L = np.maximum(np.hypot(*np.diff(D[:, [0, 2]], axis=0).T), 1e-6)
        worst_grade = max(worst_grade, float((np.abs(np.diff(D[:, 1])) / L).max()) if len(L) else 0.0)
        worst_cut, worst_fill = max(worst_cut, float(dy.max())), max(worst_fill, float(-dy.min()))
        for kind, mask, v in (("road_deep_cut", dy > cfg.cut_warn_m, dy), ("road_high_fill", -dy > cfg.cut_warn_m, -dy)):
            for a, b in _runs(mask):
                j = a + int(np.argmax(v[a:b]))
                marks.append({"kind": kind, "road": cv["name"], "at": [round(float(D[j, 0]), 1), round(float(D[j, 2]), 1)], "depth_m": round(float(v[j]), 1), "length_m": round(8.0 * (b - a))})
    return marks, {"cut_m": round(worst_cut, 1), "fill_m": round(worst_fill, 1), "grade": round(worst_grade, 4)}


def entities(roads, win, profile, cfg, summary):
    """The file the importer reads, as regions.json: world frame, parent the placeholder $layer, each entity tagged."""
    ents = []
    for r in roads:
        props = {k: v for k, v in r.items() if k not in ("kind", "name", "source")}
        h = hashlib.sha1(("%s %s %s" % (r["name"], r["points"][0], r["points"][-1])).encode()).hexdigest()[:12]
        e = {"id": "ent_" + h, "kind": "road", "name": r["name"], "parent": "$layer", "pos": [0, 0, 0], "yaw": 0, "gen": GEN, "props": props}
        if r.get("source"):
            e["source"] = r["source"]
        ents.append(e)
    return {"format": "jc3proj-entities", "schema": 1, "gen": GEN, "profile": profile, "window": win.to_dict(), "frame": "world", "layer_parent": "$layer",
            "note": "RD-6 road network (docs/work-plans/europe-roads.md). Points are WORLD coordinates [x, y, z] with y = world road height; the importer sets the layer id and subtracts the layer origin. "
                    "`gen` = re-import replaces them; `source` = the source features' names.",
            "params": {k: getattr(cfg, k) for k in dir(Cfg) if not k.startswith("_") and not callable(getattr(cfg, k))}, "counts": summary["counts"], "entities": ents}


def marks_file(marks, win):
    kinds = {}
    for m in marks:
        kinds[m["kind"]] = kinds.get(m["kind"], 0) + 1
    return {"window": win.to_dict(), "kinds": kinds, "marks": marks}


# ---------------------------------------------------------------- pipeline
def prepare(features, win, tier, cfg, hm, water, caps, continents=("Europe",), log=lambda m: None):
    """Source -> planar net with the capitals' rings and spurs: everything before the router. Returns (net, centres, marks, counts)."""
    marks = []
    lines = feature_lines(features, win)
    counts = {"features_in": len(features), "lines_in": len(lines)}
    lines = [ln for ln in lines if keep_type(ln, tier, continents)]
    counts["lines_tier"] = len(lines)
    lines = clip_lines(lines, win, cfg.margin_m)
    counts["lines_window"] = len(lines)
    counts["km_source"] = round(sum(length(ln["xz"]) for ln in lines) / 1000.0, 1)
    over = [ln for ln in lines if ln["over"]]
    lines = merge_shared_ends([ln for ln in lines if not ln["over"]], cfg.end_join_m) + over
    counts["lines_merged"] = len(lines)
    lines, gone = conflate(lines, cfg.dup_m, cfg.dup_run_m)
    counts["km_duplicate"] = round(gone / 1000.0, 1)
    for ln in lines:
        ln["xz"] = simplify(ln["xz"], cfg.simplify_m)
    lines = capture_ends(lines, caps, cfg, marks)
    lines = capital_lines(caps, hm, water, cfg, marks) + lines
    net = planarise(lines, cfg)
    counts["km_planar"] = round(net.km(), 1)
    counts["duplicate_edges"] = net.duplicates
    counts["km_inside_rings"] = round(cut_inside_rings(net, caps, cfg) / 1000.0, 1)
    centres = protect_centres(net, caps, cfg)
    counts["stubs"] = prune_stubs(net, cfg.stub_m)
    dissolve_degree2(net)
    counts["fragments"] = drop_fragments(net, centres, cfg, marks)
    if tier == "S":
        select_pilot(net, caps, centres)
        prune_stubs(net, cfg.stub_m)
        dissolve_degree2(net)
    if real_crossings(net):
        raise RuntimeError("the net is not planar after its clean-up")
    for o in net.pass_overs:
        marks.append({"kind": "road_pass_over", "at": o["at"], "roads": o["roads"], "why": "pass_over in the source: no junction here; needs a bridge entity (RD-11)"})
    counts["km_net"] = round(net.km(), 1)
    log("prepared: %s" % counts)
    return net, centres, marks, counts


def check_network(net, cfg):
    """The roads of the net as they stand, resolved. (roads, at_node, regions, nets, classes)."""
    strokes = build_strokes(net)
    roads, at_node = emit_roads(net, strokes, cfg)
    net.road_edges = {r["name"]: {k for k, _ in seq} for r, seq in zip(roads, strokes)}
    regions, nets, classes, edges = network_regions(roads)
    return roads, at_node, regions, nets, classes, edges


def settle_crossings(net, log=lambda m: None, marks=None):
    """An edge put back on its source line can cross a line routed after it: those go back on theirs too. The sources are planar, so this ends."""
    while True:
        bad = real_crossings(net)
        if not bad:
            return
        log("%d crossings after routing: those edges go back on their source lines" % len(bad))
        moved = False
        for a, b, _ in bad:
            for k in (a, b):
                if not np.array_equal(net.edges[k]["xz"], net.edges[k]["src"]):
                    net.edges[k]["xz"] = net.edges[k]["src"].copy()
                    moved = True
                    if marks is not None:
                        marks.append({"kind": "road_moved", "road": net.edges[k].get("name", ""), "how": "back on the source line", "why": "its route crossed another road's"})
        if not moved:
            raise RuntimeError("source lines cross: %s" % (bad[:3],))


def say(msg):
    print(msg, flush=True)


def build(features, win, profile, tier, hm_path, water, caps, out, cfg=None, material=True, log=say, continents=("Europe",), baked=None, style=None):
    """The whole of RD-6 on one source. `style`: the layer's generator style (dict) for the material check. Returns the summary."""
    cfg = cfg or Cfg()
    set_world(hm_path)
    os.makedirs(out, exist_ok=True)
    origin = (win.ox, win.oz)
    hm0 = T.HM(hm_path, origin, mapped=True)
    times = {}

    def lap(what, t):
        times[what] = round(times.get(what, 0.0) + time.process_time() - t, 2)
    t = time.process_time()
    net, centres, marks, counts = prepare(features, win, tier, cfg, hm0, water, caps, continents, log)
    lap("prepare", t)
    t = time.process_time()
    routed, kept = route_network(net, hm0, water, cfg, log)
    counts.update(edges_routed=routed, edges_on_source=kept)
    gone = drop_wide_water(net, hm0, water, centres, caps, cfg, marks)
    if gone:
        prune_stubs(net, cfg.stub_m, marks)
    lap("route", t)
    settle_crossings(net, log, marks)
    t = time.process_time()
    counts["lake_dropped"] = drop_lake_cuts(net, hm0, water, centres, caps, cfg, marks, log=log)
    lap("lakes", t)
    state = {"level": {}, "plateau": {}, "kept": set()}
    baker = Baker(hm_path, baked or os.path.join(out, "h.npy"), origin)
    rounds = []
    err = warn = spans = None
    for rnd in range(cfg.repair_rounds + 1):
        t = time.process_time()
        solve_heights(net, hm0, water, cfg, state["plateau"])
        roads, at_node, regions, nets, classes, edges = check_network(net, cfg)
        lap("heights and roads", t)
        t = time.process_time()
        paths = write_curves(roads, out)
        sites = write_sites(paths, out)
        lap("sites", t)
        t = time.process_time()
        bk = baker.bake(paths)
        lap("bake", t)
        t = time.process_time()
        err, warn, n, spans = run_rules(baker.out, sites, paths, origin, False, style)
        lap("rules, no material", t)
        t = time.process_time()
        cross = crossings_without_junction(roads, nets, classes, net.pass_overs)
        lap("crossings", t)
        spans = spans + [{"road": c[0], "rule": "CROSS", "runs": [[[c[2], c[3]]]]} for c in cross]
        rounds.append({"round": rnd, "roads": n, "errors": len(err), "crossings": len(cross), "warnings": len(warn), "km": round(net.km(), 1), "bake": bk, "first_errors": [e[:320] for e in err[:6]]})
        log("round %d: %d roads, %.1f km, %d rule errors, %d crossings without a junction, %d warnings (%s)" % (rnd, n, net.km(), len(err), len(cross), len(warn), bk))
        if (not err and not cross) or rnd == cfg.repair_rounds:
            break
        if not repair_step(net, spans, state, centres, caps, cfg, marks):
            break
        prune_stubs(net, cfg.stub_m, marks)
        settle_crossings(net, log, marks)
    if material:
        t = time.process_time()
        err, warn, n, spans = run_rules(baker.out, sites, paths, origin, True, style)
        lap("rules, with material", t)
        log("with material: %d errors, %d warnings" % (len(err), len(warn)))
    t = time.process_time()
    hm1 = hm0
    passes = net.pass_overs
    cross = crossings_without_junction(roads, nets, classes, passes)
    wet = []
    for cv, nt in zip(roads, nets):
        D = T.curve_dense(cv, 4.0, nt)
        for w in water_runs(D[:, [0, 2]], hm1, water):
            wet.append(dict(w, kind_mark=w["kind"], road=cv["name"]))
    for w in wet:
        marks.append(dict({k: v for k, v in w.items() if k != "kind_mark"}, kind="road_water_fill", water=w["kind_mark"]))
    over = [w for w in wet if w["width_m"] > cfg.fill_max_m]
    earth, worst = earthwork_marks(roads, nets, hm1, cfg)
    marks += earth
    pieces = piece_lengths(roads, nets)
    deg = {}
    for cl in classes.values():
        deg[cl["ends"]] = deg.get(cl["ends"], 0) + 1
    reach = {}
    for c in caps:
        n = centres.get(c["key"])
        if n is None or n not in at_node:
            reach[c["key"]] = None
            continue
        r, i, _ = at_node[n][0]
        reach[c["key"]] = regions.get(next(iter(nets[r]["keys"].values())))      # a road's objects are all one region, and a ring node need not be a cut of its road
    conts = [reach[c["key"]] for c in caps if not c["far"]]
    region_names = {}
    for v in regions.values():
        region_names.setdefault(v, len(region_names))
    counts.update(roads=len(roads), edges=len(edges), km=round(sum(pieces) / 1000.0, 1), regions=len(region_names), nodes=len(classes), node_ends={str(k): deg[k] for k in sorted(deg)},
                  dead_ends=deg.get(1, 0), piece_max_m=round(max(pieces), 1) if pieces else 0.0, piece_median_m=round(float(np.median(pieces)), 1) if pieces else 0.0, water_fills=len(wet), control_points=sum(len(r["points"]) for r in roads))
    lap("checks", t)
    summary = {"tier": tier, "profile": profile, "counts": counts, "rounds": rounds, "rule_errors": err, "rule_warnings_n": len(warn), "crossings_without_junction": cross,
               "pass_overs": passes, "fills_over_limit": over, "reach": {k: (region_names.get(v) if v in region_names else v) for k, v in reach.items()},
               "continental_one_region": bool(conts) and all(v is not None and v == conts[0] for v in conts), "worst": worst, "cpu_s": times,
               "decisions": {"D2": "tier %s" % tier, "D4": "fill up to %g m, no sea crossings, no ferries, marked" % cfg.fill_max_m, "D5": "grade %g, mark above %g m of cut" % (cfg.grade, cfg.cut_warn_m)}}
    with open(os.path.join(out, "roads.json"), "w", encoding="utf-8") as fh:
        json.dump(entities(roads, win, profile, cfg, summary), fh)
    with open(os.path.join(out, "road_marks.json"), "w", encoding="utf-8") as fh:
        json.dump(marks_file(marks, win), fh, indent=0)
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    t = time.process_time()
    preview(roads, nets, caps, marks, hm1, water, win, os.path.join(out, "preview.png"))
    for c in caps:
        R = ring_radius(c, cfg) + 200.0
        preview(roads, nets, caps, marks, hm1, water, win, os.path.join(out, "preview_%s.png" % c["key"]), box=(c["site"][0] - R, c["site"][1] - R, c["site"][0] + R, c["site"][1] + R), size=900)
    lap("preview", t)
    return summary


# ---------------------------------------------------------------- invented source (D2's no-download alternative)
def invent(caps, win, seed=1, every=300.0):
    """A GeoJSON network between the capitals, over the hubs of HUBS, in Natural Earth's schema. It holds what a real file has: a line split in two features, a reversed copy of a feature (a
    duplicate), an end that stops short of its hub (a dangling end) and crossing links."""
    rng = np.random.default_rng(seed)
    places = {c["name"]: tuple(float(v) for v in win.world_to_lonlat(*c["site"])) for c in caps}
    places.update(HUBS)
    feats = []

    def feature(name, xz):
        lon, lat = win.world_to_lonlat(xz[:, 0], xz[:, 1])
        feats.append({"type": "Feature", "properties": {"name": name, "type": "Major Highway", "continent": "Europe", "scalerank": 5},
                      "geometry": {"type": "LineString", "coordinates": [[round(float(a), 7), round(float(b), 7)] for a, b in zip(lon, lat)]}})
    for li, (a, b) in enumerate(LINKS):
        pa, pb = np.array(win.lonlat_to_world(*places[a]), float), np.array(win.lonlat_to_world(*places[b]), float)
        L = float(np.hypot(*(pb - pa)))
        n = max(3, int(L / every))
        t = np.linspace(0.0, 1.0, n + 1)
        nrm = np.array([-(pb - pa)[1], (pb - pa)[0]]) / L
        wob = sum(rng.uniform(-0.012, 0.012) * L * np.sin(math.pi * k * t) for k in (1, 2, 3))
        xz = pa[None] * (1 - t[:, None]) + pb[None] * t[:, None] + nrm[None] * wob[:, None]
        name = "%s - %s" % (a, b)
        if li == 19:                     # a dangling end: stops 30 m short of its hub
            xz[0] += (xz[1] - xz[0]) / np.hypot(*(xz[1] - xz[0])) * 30.0
        if li % 4 == 1:                  # one road in two features, sharing an end
            h = n // 2
            feature(name, xz[:h + 1])
            feature(name, xz[h:])
        else:
            feature(name, xz)
        if li == 6:                      # the same road twice, reversed
            feature(name, xz[::-1])
    return {"type": "FeatureCollection", "name": "invented_roads", "features": feats}


# ---------------------------------------------------------------- preview
def preview(roads, nets, caps, marks, hm, water, win, png, box=None, size=1800, pad=600.0):
    """A map for the user: north up, land shaded by height, water blue, roads red, capitals' rings white, dropped roads and water fills marked."""
    from PIL import Image, ImageDraw
    D = [T.curve_dense(cv, 8.0, nt)[:, [0, 2]] for cv, nt in zip(roads, nets)]
    if box is None:
        if D:
            allp = np.vstack(D)
            box = (allp[:, 0].min() - pad, allp[:, 1].min() - pad, allp[:, 0].max() + pad, allp[:, 1].max() + pad)
        else:
            box = (win.ox, win.oz, win.ox + win.size, win.oz + win.size)
    x0, z0, x1, z1 = box
    m_px = max(x1 - x0, z1 - z0) / size
    w, h = int((x1 - x0) / m_px), int((z1 - z0) / m_px)
    gx, gz = np.meshgrid(x0 + (np.arange(w) + 0.5) * m_px, z0 + (np.arange(h) + 0.5) * m_px)
    Y = hm(gx, gz)
    wet = water.wet(gx, gz, Y)
    H = Y - SEA
    dx = np.gradient(H, axis=1) / m_px
    dz = np.gradient(H, axis=0) / m_px
    shade = np.clip(0.75 + 0.35 * (-dx - dz) * min(1.0, m_px / 8.0 + 0.3), 0.35, 1.25)
    t = np.clip(H / 1400.0, 0.0, 1.0) ** 0.6
    img = np.zeros((h, w, 3))
    for i, (lo, hi) in enumerate(((116, 214), (152, 196), (94, 170))):
        img[..., i] = (lo + (hi - lo) * t) * shade
    img[wet] = (58, 104, 170)
    im = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))
    dr = ImageDraw.Draw(im)

    def px(p):
        return ((p[0] - x0) / m_px, (p[1] - z0) / m_px)
    lw = max(2, int(14.0 / m_px))
    for d in D:
        dr.line([px(p) for p in d], fill=(200, 30, 30), width=lw)
    for m in marks:
        if m["kind"] == "road_water_fill":
            dr.line([px(m["from"]), px(m["to"])], fill=(0, 230, 255), width=lw + 2)
        elif m["kind"] == "road_dropped":
            a, b = px(m["from"]), px(m["to"])
            dr.line([a, b], fill=(255, 0, 255), width=lw)
        elif m["kind"] == "road_deep_cut":
            p = px(m["at"])
            dr.ellipse([p[0] - 4, p[1] - 4, p[0] + 4, p[1] + 4], outline=(255, 160, 0), width=2)
    for c in caps:
        p = px(c["site"])
        r = c["radius"] / m_px
        dr.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], outline=(255, 255, 255), width=1)
        dr.ellipse([p[0] - 3, p[1] - 3, p[0] + 3, p[1] + 3], fill=(255, 230, 0))
        dr.text((p[0] + 6, p[1] + 6), c["name"], fill=(255, 255, 255))
        for fx, fz, fr in c["footprints"]:
            q = px((fx, fz))
            s = max(1.0, fr / m_px)
            dr.rectangle([q[0] - s, q[1] - s, q[0] + s, q[1] + s], outline=(90, 255, 90))
    dr.text((8, 8), "%d roads, %.1f km; red road, cyan water fill, magenta dropped, orange cut > 40 m; %.1f m/px" % (len(roads), sum(length(d) for d in D) / 1000.0, m_px), fill=(255, 255, 255))
    im.save(png)


# ---------------------------------------------------------------- command line
def sub_window(win, cx, cz, nx, nz):
    """The window of LOD 12 cells (cx, cz) .. of a profile (a square one)."""
    if nx != nz:
        raise ValueError("a window is square")
    p = 8                                    # LOD 9 patches (tiles) per cell
    return type(win)(win.zoom, win.x0 + cx * p, win.y0 + cz * p, nx * p, nx * win.cell_m, win.ox + cx * win.cell_m, win.oz + cz * win.cell_m, "%s_c%d_%d_%d" % (win.name, cx, cz, nx))


def tier_counts(features, win, continents=("Europe",)):
    """§5's table on a file: features and real km per tier in the window (by the file's own `length_km` when it has one)."""
    out = {}
    for tier in ("M", "L", "XL"):
        n, km, in_win = 0, 0.0, 0
        for f in features:
            pr = f.get("properties") or {}
            if not keep_type({"type": pr.get("type"), "continent": pr.get("continent")}, tier, continents):
                continue
            parts = ed.lines_of(f)
            inside = False
            for ll in parts:
                x, z = win.lonlat_to_world(ll[:, 0], ll[:, 1])
                inside |= bool(win.contains_world(x, z).any())
            if not inside:
                continue
            n += 1
            km += float(pr.get("length_km") or 0.0)
        out[tier] = {"features": n, "real_km": round(km, 1)}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("invent", "build", "count"))
    ap.add_argument("out", nargs="?")
    ap.add_argument("--source")
    ap.add_argument("--tier", default="M", choices=sorted(TIERS))
    ap.add_argument("--profile", default="europe65")
    ap.add_argument("--heightmap", default=os.path.join(WORKSPACE, "build", "opt", "oracle", "europe", "in", "heightmap.npy"))
    ap.add_argument("--waters", default=os.path.join(WORKSPACE, "build", "opt", "oracle", "europe", "in", "waters.json"))
    ap.add_argument("--capitals", default=os.path.join(WORKSPACE, "build", "earth", "europe65", "capitals.json"))
    ap.add_argument("--no-material", action="store_true")
    ap.add_argument("--window", help="CX,CZ,NX,NZ: only these LOD 12 cells of the profile (a pilot; --heightmap then holds just them)")
    ap.add_argument("--style", help="the layer's generator style for the material check (default: style.json beside --heightmap, if any)")
    ap.add_argument("--baked", help="the scratch copy of the map (4.3 GB on Europe): runs one after the other can share it; default DIR/h.npy")
    ap.add_argument("--out", dest="out_dir")
    a = ap.parse_args(argv)
    win = PROFILES[a.profile]
    if a.window:
        win = sub_window(win, *(int(v) for v in a.window.split(",")))
    caps = load_capitals(a.capitals)
    if a.cmd == "invent":
        if not a.out:
            ap.error("invent needs OUT.geojson")
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(invent(caps, win), fh)
        print("wrote", a.out)
        return 0
    features = load_features(a.source)
    if a.cmd == "count":
        print(json.dumps(tier_counts(features, win), indent=1))
        return 0
    if not a.out_dir:
        ap.error("build needs --out DIR")
    style = a.style or os.path.join(os.path.dirname(os.path.abspath(a.heightmap)), "style.json")
    caps = [c for c in caps if bool(win.contains_world(c["site"][0], c["site"][1]))]
    s = build(features, win, a.profile, a.tier, a.heightmap, Water(a.waters), caps, a.out_dir, material=not a.no_material, baked=a.baked, style=load_style(style if os.path.exists(style) else None))
    print(json.dumps({k: s[k] for k in ("counts", "reach", "continental_one_region", "worst", "cpu_s")}, indent=1))
    print("crossings without a junction: %d; rule errors: %d" % (len(s["crossings_without_junction"]), len(s["rule_errors"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
