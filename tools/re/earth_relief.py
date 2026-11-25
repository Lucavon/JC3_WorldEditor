"""Earth relief: Terrarium DEM + Natural Earth vectors -> game heightmap cells with water and marks (docs/work-plans/world-map.md §5, §8;
europe-map.md §5). Library first, thin CLI at the bottom; the editor's Earth dialog will call the same functions.

Output per profile in build/earth/<profile>/ :
  cells/<cx>_<cz>.npy        float32 (2049, 2049): metres above sea level on the 2 m lattice of one LOD 12 cell (4,096 m), row 0 = north,
                             node (r, c) at world (cell x0 + 2 c, cell z0 + 2 r); the last row / column is the neighbour's first (every cell
                             evaluates the same function of the global node position; `finish` stitches the last float32 ulp)
  cells/<cx>_<cz>.json       sidecar: rect, min / max, land share, stats, timing
  cells/<cx>_<cz>.coarse.npz 32 m blocks for the marks (dry land below sea level, capped relief)
  plan.json / plan.npz       the global prepass: islands, lakes (basin / box / high), river channels
  water.json                 boxes (<= 128, the T3 water_box fields), basins, channels
  marks.json                 the debt register (world-map.md §8)
  manifest.json              parameters, timings, memory, disk

Rules (world-map.md §5 with the europe-map.md dial; `top` scales with the map: 650 m at 32,768 m, 1,300 m at 65,536 m):
  land    h_g = top * (h / 5642) ^ 1.25 ; slope cap 35 deg as the lower envelope over sea (0 m) and the valley-FILLED ground (`smooth`: closing over
          10 km real, valleys carved back at 40 % of their depth, walls <= 40 deg: smoothed_relief), apron >= top / tan(cap)
  sea     real 0..-200 -> 0..-20 m, -200..-3,000 -> -20..-400, -3,000..-6,000 -> -400..-750, -6,000..-11,000 -> -750..-1,100 (+ a thin
          coastal dip so the shore step has a sea side; no-bathymetry tiles (exactly 0 m) filled by distance; the depth is limited to the
          slope cap from the shore and from every other sea node), coast = Natural Earth land (own scanline fill), profile continuous through 0
  shore   terrain_sites.shore (1.0, 0.35, 0.15) is APPLIED HERE: bake the project layer with terrain.shore off
  marks   dry land below sea level -> +0.6 m + `depression`; islands < 3 node^2 -> 8 m blob + `island_min`; rivers: sea-level channels
          where the banks are <= 3 m game, else `river_upland`; lakes: sea-level basins <= 3.1 m, else <= 128 water boxes (the lakes named in
          europe-map.md §2 first, then the core square by area; 4 / 2 / 1 rectangles by size), else `lake_high`

Run (from workspace/): python -E -P tools/re/earth_relief.py all [--profile europe65] [--jobs 12]
"""
import ctypes
import hashlib
import json
import math
import multiprocessing
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import earth_data  # noqa: E402
import earth_depthfix  # noqa: E402  (sea-floor repair: no-data plateaus and staircase edges; terrain_gen does not import it)
import earth_lakes  # noqa: E402  (one box per lake, the ground shaped to hide it; terrain_gen does not import it)
import earth_proj  # noqa: E402
import earth_vec as ev  # noqa: E402
import native_raster  # noqa: E402  (detail)
import terrain_coast  # noqa: E402  (shore_adaptive: the waterline remap faded out on steep coasts; a pure function, we only call it)
import terrain_shape  # noqa: E402  (value noise only: resolution independent, the same function at any sampling)

VERSION = 1
OUT_ROOT = os.path.join(earth_data.WORKSPACE, "build", "earth")
NODES_PER_CELL = 2048
BLOCK = 16                         # nodes per coarse mark block (32 m)


# ---------------------------------------------------------------------------------------- parameters

def default_params(win):
    p = {
        "top": 650.0 * win.size / 32768.0,          # game m of the highest real point (Elbrus 5,642 m): 650 at 32 km, 1,300 at 65 km
        "power": 1.25, "ref": 5642.0, "cap_deg": 35.0,
        "shelf_real": [-11000.0, -6000.0, -3000.0, -200.0, 0.0], "shelf_game": [-1100.0, -750.0, -400.0, -20.0, 0.0],
        "coast_dip": 0.45, "coast_dip_m": 30.0,
        "sea_fill_start_m": 48.0, "sea_fill_real_per_m": 2.0, "sea_fill_max": 200.0,   # sea pixels with no bathymetry (exactly 0 m, > 48 m offshore)
        "sea_cap": True,                            # the sea floor obeys the slope cap too (Terrarium has tile-sized bathymetry steps)
            # extra sea-side depth at the coast fading over 30 m: the shore step needs a sea side
        "dry_clamp": 0.6, "depression_inland_m": 40.0,     # dry land below sea level is a `depression` mark this far (m) from the sea; nearer = coast misfit
       
        "shore": [1.0, 0.35, 0.15],                 # terrain_sites.shore(step, width, offset); null = off
        "detail_wavelengths": [256.0, 128.0, 64.0, 32.0, 16.0, 8.0], "detail_hurst": 0.85,
        "detail_flat": 2.5, "detail_rough": 10.0, "detail_r0": 0.05, "detail_r1": 1.0, "detail_seed": 11,
        "island_min_node2": 3.0, "island_radius_m": 8.0, "island_peak_m": 1.2, "island_max": 4000,
        "lake_min_node2": 6.0, "basin_max_surface": 3.0, "basin_tol": 0.1, "core_half_m": 16384.0, "box_budget": 128, "box_prefer": ["lake geneva", "bodensee", "lago di garda", "lago maggiore", "lago di como", "lake balaton", "lake ohrid", "lake prespa", "lake sevan", "lake van"],
        "box_tiers": [[8000.0, 4], [3000.0, 2], [0.0, 1]],      # rectangles per lake by area (node^2): big lakes keep their shape, small ones get one box
         "box_min_side_nodes": 6, "box_depth_max": 6.0,
        "river_max_bank": 3.0, "river_min_nodes": 12.0, "river_bank_px": 3.0, "river_step_nodes": 6.0,
        "river_width": {"0": 30, "1": 30, "2": 28, "3": 26, "4": 22, "5": 20, "6": 17, "7": 14, "8": 12, "9": 10, "10": 9, "11": 8, "12": 8},
        "block_margin": 48,
        # smoothed-ground cap (user decision 2026-10-30: W 10 km, k 0.4, walls 40 deg; docs: smoothed_relief). W in REAL km at 50 N: the game width is
        # W_km x win.game_m_per_real_km(50) (101.8 m at 65 km, 50.9 m at 32 km), so both layouts fill the same real-world valleys. None = the plain cap.
        "smooth": {"W_km": 10.0, "k": 0.4, "wall_deg": 40.0, "blur": 0.5},
        "depthfix": earth_depthfix.params(None),    # sea-floor repair (earth_depthfix): no-data plateaus and straight steps; None = off (plans made before 2026-11-01 have no key = off)
        # water colour and beach terraces (earth-layer-fixes, in-game A/B 2026-11-02, docs/water-colour.md); a missing / None key = the first build
        "shore_adaptive": [0.12, 0.45],             # [g0, g1] (m per m): terrain_coast.shore_adaptive at the waterline step, the remap faded out on steep coasts (the stepped beach terraces)
        "shore_limit": 1.3,                         # terrain_coast.waterline_limit(h, step, 4 m band, sweeps) right after it: the step between neighbours at the waterline <= this (m)
        "shore_limit_sweeps": 40,                   # its dependency radius in nodes (the rewritten, continuous waterline_limit closes half the excess per sweep; 24 left up to 1.5 m); < the 48-node block margin
        "river_depth": [0.2, 3.5, 6.0],             # sea-level river bed depth = clip(k x width, min, max) m (was 0.12, 1.5, 3.0): below ~4 m the bed is the dark sea class, the water is sea blue
        "river_ramp": [10.0, 20.0],                 # bank ramp = clip(2.5 x (depth + 3), lo, hi) m (was 6, 14): the slope stays <= ~0.35
        "shelf_north": {"lat0": 43.0, "lat1": 51.0, "gain": 1.2, "scale_m": 3.0, "fade_m": [6.0, 14.0]},   # shelf depth x (1 + gain x smoothstep(lat0, lat1, lat)) at the shore end, faded out between 6 and 14 m of depth (Mediterranean 1 x, North Sea 2.2 x)
        "sea_fill_ramp": True,                      # no-bathymetry sea (exactly 0 m) deepens from the coast instead of staying 0 m for 30-48 m (False / missing = the first build)
        "lakes2": earth_lakes.params(None),         # lake pass (earth_lakes): one box per lake, basin carved, rim on raised ground; None = the first Europe build's inner rectangles
    }
    p["apron"] = int(math.ceil(p["top"] / math.tan(math.radians(p["cap_deg"])) / win.px_m)) + 8
    return p


def params_digest(p):
    return hashlib.sha1(("v%d|" % VERSION + json.dumps(p, sort_keys=True)).encode()).hexdigest()[:12]


# ---------------------------------------------------------------------------------------- the rules as functions

def curve(h, p):
    """Real metres above sea -> game metres: top * (h / ref) ^ power (0 for h <= 0)."""
    return p["top"] * (np.clip(np.asarray(h, np.float32), 0.0, None) / p["ref"]) ** p["power"]


def shelf(h, p):
    """Real sea-floor height (m, <= 0) -> game metres, piecewise linear (the shelf keeps the calm-beach wave maps working)."""
    return np.interp(np.asarray(h, np.float32), p["shelf_real"], p["shelf_game"]).astype(np.float32)


def shore(h, step, width, offset, taper=(3.0, 8.0)):
    """terrain_sites.shore, verbatim (tools/re/terrain_sites.py; a test compares them): the vanilla-like waterline step."""
    s = offset + step * np.tanh((h + offset) / width)
    return h + s * (1 - ev.smoothstep(taper[0], taper[1], np.abs(h)))


def detail(x, z, rough, p):
    """Noise in about [-1, 1] (std ~0.25) from world coordinates (float64), float32: fBm of terrain_shape's value noise over p["detail_wavelengths"] (octave k
    weighs (wavelength / the first) ** p["detail_hurst"] and is sampled on a lattice turned by 0.7 rad per octave: value noise is axis-aligned, stacked octaves
    would knit a visible grid), plus a ridged share where `rough` (float32, 0..1) is above 0: crests where the noise of the third to fifth octave crosses 0.5,
    less 0.242, their mean over 400k random points (so the detail stays zero-mean)."""
    return native_raster.detail(x, z, rough, p)


def peak_rss_mb():
    """Peak working set of this process (MB), 0 when unavailable."""
    try:
        class PMC(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong), ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t), ("a", ctypes.c_size_t), ("b", ctypes.c_size_t), ("c", ctypes.c_size_t),
                        ("d", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        pmc = PMC()
        pmc.cb = ctypes.sizeof(pmc)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        ctypes.windll.psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(PMC), ctypes.c_ulong]
        ctypes.windll.psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        return pmc.PeakWorkingSetSize / 1048576.0
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------------------- the plan (global prepass)

class Plan:
    """Everything the cell workers share: land polygons, tiny islands, lakes with their class, box rectangles, river channel segments."""

    def __init__(self, win, p):
        self.win, self.p = win, p
        self.land = None              # PolySet
        self.blobs = np.zeros((0, 3))     # i, j, radius (nodes)
        self.lakes = None             # PolySet, attr = dict(name, kind, level, ...)
        self.lake_kind = np.zeros(0, np.uint8)
        self.lake_level = np.zeros(0, np.float32)
        self.rects = np.zeros((0, 5))     # i0, j0, i1, j1, level (node coords, inclusive-exclusive); with `lakes2`: 10 columns, inclusive, + lake index, water core box (earth_lakes)
        self.segs = np.zeros((0, 7))      # xa, ya, xb, yb, half, ramp, bed
        self.info = {}

    def save(self, d):
        os.makedirs(d, exist_ok=True)
        np.savez(os.path.join(d, "plan.npz"), blobs=self.blobs, lake_kind=self.lake_kind, lake_level=self.lake_level, rects=self.rects,
                 segs=self.segs, land_verts=self.land.verts, land_ring_off=self.land.ring_off, land_poly_ring=self.land.poly_ring,
                 land_bbox=self.land.bbox, lake_verts=self.lakes.verts, lake_ring_off=self.lakes.ring_off,
                 lake_poly_ring=self.lakes.poly_ring, lake_bbox=self.lakes.bbox)
        with open(os.path.join(d, "plan.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": VERSION, "window": self.win.to_dict(), "params": self.p, "digest": params_digest(self.p),
                       "lakes": self.lakes.attr, "info": self.info}, fh, indent=1)

    @staticmethod
    def load(d):
        meta = json.load(open(os.path.join(d, "plan.json"), encoding="utf-8"))
        win = earth_proj.Window.from_dict(meta["window"])
        pl = Plan(win, meta["params"])
        z = np.load(os.path.join(d, "plan.npz"))
        pl.blobs, pl.lake_kind, pl.lake_level, pl.rects, pl.segs = z["blobs"], z["lake_kind"], z["lake_level"], z["rects"], z["segs"]
        pl.land = ev.PolySet([], [])
        pl.land.verts, pl.land.ring_off, pl.land.poly_ring, pl.land.bbox, pl.land.attr = (
            z["land_verts"], z["land_ring_off"], z["land_poly_ring"], z["land_bbox"], [])
        pl.lakes = ev.PolySet([], [])
        pl.lakes.verts, pl.lakes.ring_off, pl.lakes.poly_ring, pl.lakes.bbox, pl.lakes.attr = (
            z["lake_verts"], z["lake_ring_off"], z["lake_poly_ring"], z["lake_bbox"], meta["lakes"])
        pl.info = meta["info"]
        return pl


def _inside_window(bb, n, margin=64.0):
    return not (bb[2] < -margin or bb[3] < -margin or bb[0] > n + margin or bb[1] > n + margin)


def _centroid(ring):
    return ring[:-1].mean(0)


def plan_land(win, p, plan):
    """Land polygons (mainland, islands) in node coordinates; polygons under `island_min_node2` become blobs."""
    polys, tiny = [], []
    n = win.size / win.px_m
    for layer in ("land", "minor_islands"):
        for f in earth_data.load_geojson(layer):
            for rings in earth_data.polygons_of(f):
                nodes = [ev.project_ring(win, r) for r in rings]
                o = nodes[0]
                bb = (o[:, 0].min(), o[:, 1].min(), o[:, 0].max(), o[:, 1].max())
                if not _inside_window(bb, n):
                    continue
                ps = ev.PolySet([nodes], [{}])
                a = ps.area(0)
                if a < p["island_min_node2"]:
                    c = _centroid(o)
                    if -1 <= c[0] <= n + 1 and -1 <= c[1] <= n + 1:
                        tiny.append((float(c[0]), float(c[1]), a, layer))
                else:
                    polys.append(nodes)
    plan.land = ev.PolySet(polys, [{} for _ in polys])
    tiny.sort(key=lambda t: -t[2])
    keep, drop = tiny[:p["island_max"]], tiny[p["island_max"]:]
    r = p["island_radius_m"] / win.px_m
    plan.blobs = np.array([(t[0], t[1], r) for t in keep]).reshape(-1, 3)
    plan.info["islands"] = {"polygons": len(polys), "tiny": len(tiny), "blobs": len(keep), "dropped": len(drop),
                            "kept_list": [(t[0], t[1], t[2], t[3]) for t in keep], "dropped_list": [(t[0], t[1], t[2], t[3]) for t in drop]}


def _points_inside(rings, max_pts=2500):
    """Sample lattice points inside a polygon (node coords) on a stride so that about max_pts can fit; returns (i, j) arrays."""
    o = rings[0]
    a0, b0 = math.floor(o[:, 0].min()), math.floor(o[:, 1].min())
    a1, b1 = math.ceil(o[:, 0].max()), math.ceil(o[:, 1].max())
    s = max(1, int(math.ceil(math.sqrt((a1 - a0 + 1) * (b1 - b0 + 1) / max_pts))))
    sc = [(r - [a0, b0]) / s for r in rings]
    w, h = int((a1 - a0) / s) + 2, int((b1 - b0) / s) + 2
    m = ev._parity(sc, 0, 0, w, h)
    jj, ii = np.nonzero(m)
    return ii * s + a0, jj * s + b0


def _largest_rect(mask):
    """Largest all-True axis-aligned rectangle of a bool matrix (histogram stack): (area, r0, c0, r1, c1) inclusive, or None."""
    R, C = mask.shape
    h = np.zeros(C, np.int64)
    best = (0, 0, 0, 0, 0)
    for r in range(R):
        h = np.where(mask[r], h + 1, 0)
        stack = []
        for c in range(C + 1):
            cur = h[c] if c < C else 0
            start = c
            while stack and stack[-1][1] >= cur:
                s0, hh = stack.pop()
                area = hh * (c - s0)
                if area > best[0]:
                    best = (int(area), r - hh + 1, s0, r, c - 1)
                start = s0
            stack.append((start, cur))
    return best if best[0] > 0 else None


def box_rects(rings, p, win, max_rects):
    """Axis-aligned rectangles inside a lake polygon (node coords, [i0, i1) x [j0, j1)), greedy largest-first until 85 % of the lake or
    `max_rects`; a margin of one stride keeps them inside the shore."""
    o = rings[0]
    a0, b0 = math.floor(o[:, 0].min()), math.floor(o[:, 1].min())
    a1, b1 = math.ceil(o[:, 0].max()), math.ceil(o[:, 1].max())
    s = max(1, int(math.ceil(max(a1 - a0, b1 - b0) / 160.0)))
    sc = [(r - [a0, b0]) / s for r in rings]
    w, h = int((a1 - a0) / s) + 2, int((b1 - b0) / s) + 2
    m = ev._parity(sc, 0, 0, w, h)
    total = int(m.sum())
    if total < 4:
        return []
    out, left = [], total
    mn = max(2, int(math.ceil(p["box_min_side_nodes"] / s)) + 2)
    for _ in range(max_rects):
        b = _largest_rect(m)
        if b is None:
            break
        area, r0, c0, r1, c1 = b
        if r1 - r0 + 1 < mn or c1 - c0 + 1 < mn:
            break
        m[r0:r1 + 1, c0:c1 + 1] = False
        left -= area
        out.append((a0 + (c0 + 1) * s, b0 + (r0 + 1) * s, a0 + c1 * s, b0 + r1 * s))        # shrink by one stride on every side
        if left <= 0.15 * total:
            break
    return [(i0, j0, i1, j1) for i0, j0, i1, j1 in out if i1 - i0 >= p["box_min_side_nodes"] and j1 - j0 >= p["box_min_side_nodes"]]


def plan_lakes(win, p, plan, tiles):
    """Lake polygons with their class: 1 basin (game surface <= 3 m: sea-level hollow), 2 box (<= 128 rectangles), 3 high (marked)."""
    n = win.size / win.px_m
    eu = earth_data.load_geojson("lakes_europe")
    world = earth_data.load_geojson("lakes")
    cand = []                                           # (nodes rings, name, source, props)
    for src, fs in (("europe", eu), ("world", world)):
        for f in fs:
            pr = f["properties"]
            if pr.get("featurecla") not in ("Lake", "Reservoir", "Alkaline Lake"):
                continue
            for rings in earth_data.polygons_of(f):
                nodes = [ev.project_ring(win, r) for r in rings]
                o = nodes[0]
                bb = (o[:, 0].min(), o[:, 1].min(), o[:, 0].max(), o[:, 1].max())
                if not _inside_window(bb, n, 8.0):
                    continue
                cand.append((nodes, pr.get("name") or pr.get("name_en"), src, pr))
    # the world layer repeats the big European lakes in generalised form: drop world polygons whose centre lies in a European polygon
    eu_ps = ev.PolySet([c[0] for c in cand if c[2] == "europe"], [{}] * sum(1 for c in cand if c[2] == "europe"))
    keep = []
    dup = 0
    for c in cand:
        if c[2] == "world":
            ctr = _centroid(c[0][0])
            near = eu_ps.select(ctr[0], ctr[1], ctr[0], ctr[1])
            hit = False
            for q in near:
                i0, j0 = int(round(ctr[0])), int(round(ctr[1]))
                if ev._parity(eu_ps.rings(q), i0, j0, 1, 1)[0, 0]:
                    hit = True
                    break
            if hit:
                dup += 1
                continue
        keep.append(c)
    ps = ev.PolySet([c[0] for c in keep], [{} for _ in keep])
    attrs, kinds, levels, small = [], [], [], 0
    for k, c in enumerate(keep):
        area = ps.area(k)
        ii, jj = _points_inside(c[0])
        if area < p["lake_min_node2"] or ii.size == 0:
            small += 1
            attrs.append({"name": c[1], "src": c[2], "area_node2": area, "kind": 0})
            kinds.append(0)
            levels.append(0.0)
            continue
        dem = tiles.sample(ii, jj)
        dem = dem[np.isfinite(dem)]
        real = float(np.median(dem)) if dem.size else 0.0
        alt = c[3].get("altitude")
        if alt and abs(alt - real) < 150:
            real = float(alt)
        gl = float(curve(real, p))
        kind = 1 if (real <= 0.0 or gl <= p["basin_max_surface"] + p["basin_tol"]) else 3
        kinds.append(kind)
        levels.append(gl)
        lat = float(win.tile_to_lonlat(0, win.y0 + _centroid(c[0][0])[1] / 256.0)[1])
        attrs.append({"name": c[1], "src": c[2], "area_node2": area, "kind": kind, "surface_real": real, "surface_game": gl,
                      "centroid_node": [float(v) for v in _centroid(c[0][0])], "lat": lat, "bbox": [float(v) for v in ps.bbox[k]]})
    plan.lakes = ps
    plan.lake_kind = np.array(kinds, np.uint8)
    plan.lake_level = np.array(levels, np.float32)
    plan.lakes.attr = attrs
    if p.get("lakes2"):
        # one box per lake, the ground shaped to hide it (earth_lakes): the preferred names first, then the core square, then by area
        earth_lakes.plan_boxes(win, p, plan, tiles, keep, attrs, lambda a: curve(a, p))
        rects = plan.rects
    else:
        # boxes: the largest high lakes first, up to the budget
        def in_core(k):                                       # the old 32 km square is fully featured first (europe-map.md E9): its lakes get boxes first
            x, z = win.node_to_world(*attrs[k]["centroid_node"])
            return abs(float(x)) <= p["core_half_m"] and abs(float(z)) <= p["core_half_m"]

        prefer = {n.lower() for n in p["box_prefer"]}            # the lakes europe-map.md §2 names get their boxes first, then the core square by area, then the ring
        order = sorted([k for k in range(len(keep)) if plan.lake_kind[k] == 3],
                       key=lambda k: (0 if (attrs[k].get("name") or "").lower() in prefer else 1, 0 if in_core(k) else 1, -attrs[k]["area_node2"]))
        budget = p["box_budget"]
        rects = []
        for k in order:
            if budget <= 0:
                break
            per_lake = next(n for lo, n in p["box_tiers"] if attrs[k]["area_node2"] >= lo)
            rr = box_rects(keep[k][0], p, win, min(per_lake, budget))
            if not rr:
                continue
            plan.lake_kind[k] = 2
            attrs[k]["kind"] = 2
            attrs[k]["rects"] = [list(map(float, r)) for r in rr]
            for r in rr:
                rects.append((r[0], r[1], r[2], r[3], float(plan.lake_level[k])))
            budget -= len(rr)
        plan.rects = np.array(rects, np.float64).reshape(-1, 5)
    plan.info["lakes"] = {"polygons": len(keep), "world_duplicates_dropped": dup, "too_small": small,
                          "basin": int((plan.lake_kind == 1).sum()), "box": int((plan.lake_kind == 2).sum()),
                          "high_marked": int((plan.lake_kind == 3).sum()), "boxes": len(rects)}


def _simplify(pts, tol):
    """Douglas-Peucker on an (N, 2) polyline (iterative)."""
    if len(pts) < 3:
        return pts
    keep = np.zeros(len(pts), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        d = pts[b] - pts[a]
        L = math.hypot(*d)
        q = pts[a + 1:b] - pts[a]
        dist = np.hypot(q[:, 0], q[:, 1]) if L < 1e-9 else np.abs(q[:, 0] * d[1] - q[:, 1] * d[0]) / L
        k = int(np.argmax(dist))
        if dist[k] > tol:
            keep[a + 1 + k] = True
            stack.append((a, a + 1 + k))
            stack.append((a + 1 + k, b))
    return pts[keep]


def plan_rivers(win, p, plan, tiles):
    """River lines -> sea-level channel segments where the banks are <= 3 m game, `river_upland` runs elsewhere."""
    n = win.size / win.px_m
    feats = [("europe", f) for f in earth_data.load_geojson("rivers_europe")]
    names = {(f["properties"].get("name") or "").lower() for _, f in feats if f["properties"].get("name")}
    for f in earth_data.load_geojson("rivers_lake_centerlines"):
        if f["properties"].get("featurecla") == "Lake Centerline":
            continue
        if (f["properties"].get("name") or "").lower() in names:
            continue
        feats.append(("world", f))
    segs, chans, upland = [], [], []
    step = p["river_step_nodes"]
    for src, f in feats:
        pr = f["properties"]
        if pr.get("featurecla") == "Lake Centerline":
            continue
        rank = int(pr.get("scalerank") if pr.get("scalerank") is not None else 10)
        width = float(p["river_width"].get(str(min(max(rank, 0), 12)), 8))
        dk, dlo, dhi = p.get("river_depth") or (0.12, 1.5, 3.0)         # bed depth below sea level (m) = clip(k x width, min, max); deeper = the dark river colour
        depth = float(np.clip(dk * width, dlo, dhi))
        rlo, rhi = p.get("river_ramp") or (6.0, 14.0)
        for ll in earth_data.lines_of(f):
            pts = ev.project_ring(win, ll)
            if pts[:, 0].max() < 0 or pts[:, 1].max() < 0 or pts[:, 0].min() > n or pts[:, 1].min() > n:
                continue
            seg = np.hypot(*(pts[1:] - pts[:-1]).T)
            cnt = np.maximum(1, np.ceil(seg / step).astype(int))
            dense = [pts[0:1]]
            for k in range(len(pts) - 1):
                t = (np.arange(1, cnt[k] + 1) / cnt[k])[:, None]
                dense.append(pts[k] + t * (pts[k + 1] - pts[k]))
            d = np.concatenate(dense)
            inwin = (d[:, 0] >= 0) & (d[:, 0] <= n) & (d[:, 1] >= 0) & (d[:, 1] <= n)
            if not inwin.any():
                continue
            tang = np.gradient(d, axis=0)
            nrm = np.stack([-tang[:, 1], tang[:, 0]], 1)
            nrm /= np.maximum(np.hypot(nrm[:, 0], nrm[:, 1]), 1e-9)[:, None]
            off = p["river_bank_px"]
            left = tiles.sample(d[:, 0] + off * nrm[:, 0], d[:, 1] + off * nrm[:, 1])
            right = tiles.sample(d[:, 0] - off * nrm[:, 0], d[:, 1] - off * nrm[:, 1])
            ctr = tiles.sample(d[:, 0], d[:, 1])
            bank = np.fmax(np.fmax(left, right), ctr)
            bank_g = curve(np.nan_to_num(bank, nan=1e4), p)
            if len(bank_g) >= 5:                                          # moving median of 5 against single-pixel noise
                pad = np.pad(bank_g, 2, mode="edge")
                bank_g = np.median(np.stack([pad[k:k + len(bank_g)] for k in range(5)]), 0)
            low = bank_g <= p["river_max_bank"]
            on = np.zeros(len(d), bool)                                   # hysteresis: stay on until 20 % above the threshold
            state = False
            for k in range(len(d)):
                state = bank_g[k] <= (p["river_max_bank"] * (1.2 if state else 1.0))
                on[k] = state and inwin[k]
            on &= inwin
            k = 0
            while k < len(d):
                j = k
                while j < len(d) and on[j] == on[k]:
                    j += 1
                run = d[k:j] if k == 0 else d[k - 1:j]
                length = float(np.hypot(*(run[1:] - run[:-1]).T).sum()) if len(run) > 1 else 0.0
                if on[k] and length >= p["river_min_nodes"]:
                    ramp = float(np.clip(2.5 * (depth + 3.0), rlo, rhi)) / win.px_m
                    for a, b in zip(run[:-1], run[1:]):
                        segs.append((a[0], a[1], b[0], b[1], width / 2.0 / win.px_m, ramp, -depth))
                    chans.append({"name": pr.get("name"), "rank": rank, "width_m": width, "depth_m": depth, "src": src,
                                  "points": [[float(v) for v in win.node_to_world(a, b)] for a, b in _simplify(run, 3.0)], "length_m": length * win.px_m})
                elif (not on[k]) and inwin[k:j].any() and length * win.px_m >= 16.0:
                    upland.append({"name": pr.get("name"), "rank": rank, "src": src, "length_m": length * win.px_m,
                                   "points": [[float(v) for v in win.node_to_world(a, b)] for a, b in _simplify(run, 6.0)],
                                   "bank_game_m": float(np.nanmedian(bank_g[k:j]))})
                k = j
    plan.segs = np.array(segs, np.float64).reshape(-1, 7)
    plan.info["channels"] = chans
    plan.info["upland"] = upland
    plan.info["rivers"] = {"features": len(feats), "channel_runs": len(chans), "upland_runs": len(upland), "segments": len(segs),
                           "channel_km_real_equiv": None}


def build_plan(win, out_dir, p=None):
    t0 = time.time()
    p = p or default_params(win)
    tiles = earth_data.TerrariumTiles(win)
    plan = Plan(win, p)
    plan.info["timings"] = {}
    for name, fn in (("land", plan_land), ("lakes", lambda *a: plan_lakes(*a, tiles)), ("rivers", lambda *a: plan_rivers(*a, tiles))):
        t1 = time.time()
        fn(win, p, plan)
        plan.info["timings"][name] = round(time.time() - t1, 1)
        print("plan %-7s %.1f s" % (name, time.time() - t1), flush=True)
    plan.info["missing_tiles"] = len(tiles.missing_tiles())
    plan.save(out_dir)
    brief = {k: {a: b for a, b in v.items() if not isinstance(b, list)} for k, v in plan.info.items() if k in ("islands", "lakes", "rivers")}
    print("plan done, %.1f s: %s" % (time.time() - t0, brief))
    return plan


# ---------------------------------------------------------------------------------------- one cell

def northern_shelf(g, p, win, row0, nj):
    """The shelf part of the sea floor (game m, g <= 0) deeper in the north, so the shallow seas read as sea blue and not as sand seen through 0-3 m of water
    (docs/water-colour.md): depth d -> d + gain x ls x scale x tanh(d / scale), ls = smoothstep(lat0, lat1, lat) of the node's row. Near the coast that is
    1 + gain x ls times the depth (2.2 x from 51 N, 1 x south of 43 N), the extra saturates at gain x scale (3.6 m), so it is monotone and the deep sea is only a few
    metres off. A row's latitude depends on the row alone (Web Mercator): every cell computes the same value for a shared row. The extra fades out between
    fade_m[0] and fade_m[1] metres of depth (6 .. 14 m game = 60 .. 140 m real; the water colour does not change below ~6 m), so the open ocean is not touched:
    d_new = d + extra x (1 - smoothstep(fade)) stays monotone (the fade is wider than the extra's own slope)."""
    q = p.get("shelf_north")
    if not q:
        return g
    z = win.oz + (row0 + np.arange(nj, dtype=np.float64)) * win.px_m
    lat = win.world_to_lonlat(np.zeros_like(z), z)[1]
    ls = ev.smoothstep(q["lat0"], q["lat1"], lat).astype(np.float32)[:, None]
    d = -np.asarray(g, np.float32)
    f0, f1 = q.get("fade_m", (1.0e9, 2.0e9))
    extra = q["gain"] * ls * q["scale_m"] * np.tanh(d / q["scale_m"]) * (1.0 - ev.smoothstep(f0, f1, d))
    return (-(d + extra)).astype(np.float32)


def sea_floor(hr, sea, p, win, col0=0, info=None, row0=0):
    """Game heights of the sea floor over the whole block (land nodes are 1e7, they constrain nothing). Terrarium sea tiles without bathymetry
    are exactly 0 m: more than `sea_fill_start_m` offshore such nodes (hr > -1 m) get a depth that grows with the distance from land (-20 m real
    at 48 m, -200 m at 138 m), else the shore step would lift them to dry land in open water. Then the shelf curve, the thin coastal dip, and the
    same slope cap as the land, applied to the depth (pits fill, tile steps become 35 degree ramps, nothing falls away from the shore faster than the cap)."""
    dl = ev.distance_to(~sea, win.px_m, limit=p["sea_fill_start_m"] + p["sea_fill_max"] / p["sea_fill_real_per_m"] + 8.0, col0=col0)
    hs = np.minimum(hr, 0.0)
    if p.get("depthfix"):                       # no-data plateaus (exact 0 / lake surface / integer terraces) and straight staircase edges: smooth fill
        q = earth_depthfix.params(p["depthfix"])
        q["levels"], q["seed_reach_px"] = earth_depthfix.reach(p["apron"], q)        # a node may depend on nothing farther than the apron, or neighbouring cells would differ
        hs, fixinfo = earth_depthfix.fix(hr, sea, dl, p, q, col0)
        if info is not None:
            info.update(fixinfo)
    ramp = p.get("sea_fill_ramp")                  # the fill starts at the coast and deepens linearly to its 48 m value (the 30-48 m band stays 0 m otherwise: the shore step lifts it to dry land)
    unknown = sea & (hs > -1.0) & (dl > (0.0 if ramp else p["sea_fill_start_m"]))
    depth_real = 20.0 + p["sea_fill_real_per_m"] * (dl - p["sea_fill_start_m"])
    if ramp:
        depth_real = np.where(dl < p["sea_fill_start_m"], 20.0 * dl / p["sea_fill_start_m"], depth_real)
    fill = -np.minimum(depth_real, p["sea_fill_max"])
    hs = np.where(unknown, np.minimum(hs, fill), hs).astype(np.float32)
    S = northern_shelf(shelf(hs, p), p, win, row0, hs.shape[0]) - p["coast_dip"] * (1.0 - ev.smoothstep(0.0, p["coast_dip_m"], dl - win.px_m))
    del dl, hs, fill
    if p["sea_cap"]:
        # the smallest slope-limited depth map above the data: depth(p) <= depth(q) + tan(cap) * |p - q| for every sea node q and for the shore
        # (land nodes = depth 0). Fills isolated pits (a lower envelope would dig a crater round each), turns the 1,000 m steps between
        # Terrarium tiles into 35 degree ramps and never lets the sea floor fall away from the coast faster than the cap (no underwater cliff).
        T = np.where(sea, -S, np.float32(0.0)).astype(np.float32)
        ev.lower_envelope(T, math.tan(math.radians(p["cap_deg"])), win.px_m, inplace=True, col0=col0)
        S = np.where(sea, -T, ev.BIG).astype(np.float32)
    else:
        S = np.where(sea, S, ev.BIG).astype(np.float32)
    return S


def _crop(a, m, n):
    return a[m:m + n, m:m + n]


def smoothed_relief(G, Hcur, fixed, p, win, col0):
    """The smoothed-ground variant of the slope cap (params `smooth` = {W_km or W_m, k, wall_deg, blur}; None = the plain cap).

    The plain cap (Hcur = lower envelope of the curve heights G) lets every valley floor pull the ridges beside it down to floor + 0.7 x distance, and
    in game scale a valley is a few dozen metres from its ridge. Here the valleys are filled first:
      S      = max(G, box blur of the closing of G over W_m x W_m)          the ground with its valleys narrower than W_m filled
      S_cap  = lower envelope of S at the cap angle                        ridges now stand on the filled ground (sea level stays 0 m at the coast)
      T      = k x (S - G), its growth limited to tan(wall_deg) per metre    the valleys come back at a fraction k of their depth, walls <= wall_deg
      F      = max(S_cap - T, Hcur)                                         never lower than the plain cap, never above S_cap
    `fixed` nodes (sea, box lake levels) keep Hcur. Wall slopes add to the ground slope, so the steepest places reach about cap + wall_deg."""
    sm = p["smooth"]
    W_m = sm["W_m"] if "W_m" in sm else sm["W_km"] * float(win.game_m_per_real_km(50.0))      # variants may give game metres directly
    k = 2 * int(round(W_m / win.px_m / 2.0)) + 1                              # closing window in nodes (odd)
    kb = max(3, int(k * sm.get("blur", 0.5))) | 1
    S = ev.closing(G, k)
    S = np.maximum(ev.box_mean(S, kb).astype(np.float32), G)
    S[fixed] = G[fixed]
    Scap = ev.lower_envelope(S, math.tan(math.radians(p["cap_deg"])), win.px_m, col0=col0)
    T = sm["k"] * (S - G)
    T[fixed] = 0.0
    del S
    ev.lower_envelope(T, math.tan(math.radians(sm["wall_deg"])), win.px_m, inplace=True, col0=col0)   # sources: every node with no valley (T = 0)
    F = np.maximum(Scap - T, Hcur)
    F[fixed] = Hcur[fixed]
    return F.astype(np.float32)


def build_cell(win, plan, tiles, cx, cz, out_dir, force=False):
    """Compute and write LOD 12 cell (cx, cz). Returns the sidecar dict."""
    p = plan.p
    fn = os.path.join(out_dir, "cells", "%d_%d.npy" % (cx, cz))
    if not force and os.path.exists(fn) and os.path.exists(fn[:-4] + ".json"):
        side = json.load(open(fn[:-4] + ".json", encoding="utf-8"))
        if side.get("digest") == params_digest(p):
            return side
    t0 = time.time()
    tm = {}
    N = NODES_PER_CELL
    n1 = N + 1
    A = p["apron"]
    M = p["block_margin"]
    I0, J0 = cx * N, cz * N                                   # global node index of the cell's node (0, 0)
    EI, EJ = I0 - A, J0 - A                                   # cap block origin (size n1 + 2A)
    nE = n1 + 2 * A
    CI, CJ = I0 - M, J0 - M                                   # local block origin (size n1 + 2M)
    nC = n1 + 2 * M
    off = A - M                                               # C inside E

    def lap(name, t):
        tm[name] = round(time.time() - t, 2)

    t = time.time()
    hr_e = tiles.nodes(EI, EJ, nE, nE)
    lap("dem", t)

    t = time.time()
    land_e = ev.fill_polys(plan.land, plan.land.select(EI, EJ, EI + nE, EJ + nE), EI, EJ, nE, nE)
    # tiny islands become discs with a cone (radius r nodes), over the whole E block (the cap sees them)
    disc_e = np.zeros((nE, nE), bool)
    cone_e = None
    if len(plan.blobs):
        b = plan.blobs
        for i, j, r in b[(b[:, 0] >= EI - 8) & (b[:, 0] <= EI + nE + 8) & (b[:, 1] >= EJ - 8) & (b[:, 1] <= EJ + nE + 8)]:
            a0, a1 = max(int(math.floor(i - r)) - EI, 0), min(int(math.ceil(i + r)) - EI + 1, nE)
            b0, b1 = max(int(math.floor(j - r)) - EJ, 0), min(int(math.ceil(j + r)) - EJ + 1, nE)
            if a1 <= a0 or b1 <= b0:
                continue
            if cone_e is None:
                cone_e = np.zeros((nE, nE), np.float32)
            dd = np.hypot(np.arange(a0, a1)[None, :] + EI - i, np.arange(b0, b1)[:, None] + EJ - j)
            m = dd <= r
            disc_e[b0:b1, a0:a1] |= m
            cone_e[b0:b1, a0:a1] = np.maximum(cone_e[b0:b1, a0:a1], np.where(m, p["island_peak_m"] * (1.0 - dd / (r + 0.5)), 0.0).astype(np.float32))
    kind_e = np.zeros((nE, nE), np.uint8)
    lsel = plan.lakes.select(EI, EJ, EI + nE, EJ + nE)
    level_e = None
    for k in (3, 1, 2):
        idx = [q for q in lsel if plan.lake_kind[q] == k]
        if not idx:
            continue
        if k == 2:
            level_e = np.zeros((nE, nE), np.float32)
            for q in idx:
                m = ev.fill_polys(plan.lakes, [q], EI, EJ, nE, nE)
                kind_e[m] = 2
                level_e[m] = plan.lake_level[q]
        else:
            kind_e[ev.fill_polys(plan.lakes, idx, EI, EJ, nE, nE)] = k
    if p.get("lakes2") and level_e is not None:
        # boxed lakes: the outline is water only where the DEM is at the lake level; steep banks the generalised outline reaches over stay land
        hi = (kind_e == 2) & (curve(hr_e, p) > level_e + np.float32(p["lakes2"]["fit_tol_m"]))
        kind_e[hi] = 0
        del hi
    lap("raster", t)

    land_e |= disc_e
    lake_e = kind_e > 0
    land_e &= ~lake_e | disc_e
    sea_e = ~(land_e | lake_e)
    nz_land = bool(land_e.any() or lake_e.any())

    t = time.time()
    # --- base field: curve on land / lake, 0 at sea; dry land below sea level -> +0.6 (marked); discs get their cone
    hg = curve(hr_e, p)
    dep_e = land_e & ~disc_e & (hr_e < 0.0)
    hg[dep_e] = p["dry_clamp"]
    hg[sea_e] = 0.0
    if cone_e is not None:
        hg[disc_e] = cone_e[disc_e]
    if level_e is not None:
        hg[kind_e == 2] = level_e[kind_e == 2]
    curve_e = hg.copy() if nz_land else hg
    if nz_land and float(hg.max()) > 0.0:
        ev.lower_envelope(hg, math.tan(math.radians(p["cap_deg"])), win.px_m, inplace=True, col0=EI)
        if level_e is not None:
            hg[kind_e == 2] = level_e[kind_e == 2]
        np.minimum(hg, curve_e, out=hg)
        if p.get("smooth"):
            fixed = sea_e.copy()
            if level_e is not None:
                fixed |= kind_e == 2
            hg = smoothed_relief(curve_e, hg, fixed, p, win, EI)
            del fixed
    lap("cap", t)

    t = time.time()
    sl = (slice(off, off + nC), slice(off, off + nC))
    dfinfo = {}
    S_c = np.ascontiguousarray(sea_floor(hr_e, sea_e, p, win, EI, dfinfo, EJ)[sl]) if sea_e.any() else None
    Hc = np.ascontiguousarray(hg[sl])
    hr = np.ascontiguousarray(hr_e[sl])
    land = np.ascontiguousarray(land_e[sl])
    lake = np.ascontiguousarray(lake_e[sl])
    kind = np.ascontiguousarray(kind_e[sl])
    sea = ~(land | lake)
    dep = np.ascontiguousarray(dep_e[sl])
    capped_loss = None
    if nz_land:
        c0 = np.ascontiguousarray(curve_e[sl])
        capped_loss = np.where(c0 > 50.0, (c0 - Hc) / np.maximum(c0, 1e-6), 0.0).astype(np.float32)
        del c0
    del hg, hr_e, curve_e, land_e, kind_e, sea_e, dep_e, disc_e, lake_e, level_e, cone_e
    # --- sea side (sea_floor: shelf, coastal dip, no-bathymetry fill, slope cap)
    h = Hc.copy()
    if S_c is not None:
        h[sea] = S_c[sea]
        del S_c
    # --- detail on land (not on basin / box lakes), scaled by the local relief of the capped ground
    gx = win.ox + (CI + np.arange(nC, dtype=np.float64)) * win.px_m
    gz = win.oz + (CJ + np.arange(nC, dtype=np.float64)) * win.px_m
    if nz_land:
        rel = ev.local_std(Hc, 4)
        rough = ev.smoothstep(p["detail_r0"], p["detail_r1"], rel)
        amp = p["detail_flat"] + (p["detail_rough"] - p["detail_flat"]) * rough
        solid = land | (kind == 3)
        eff = np.where(solid, np.minimum(amp, 0.8 * np.maximum(h - p["dry_clamp"], 0.0)), 0.0).astype(np.float32)
        act = eff > 0.0
        if act.any():
            X, Z = np.meshgrid(gx, gz)
            nz = detail(X[act], Z[act], rough[act], p)
            h[act] += eff[act] * nz
            del X, Z, nz
        del rel, rough, amp, eff, act
    lap("sea+detail", t)

    t = time.time()
    stats = {}
    if dfinfo:
        stats["depthfix"] = dfinfo
    # --- the profile must be continuous through 0 m (the hm_v1 lesson): no underwater cliff at the coast, counted before the shore step
    hc = h[M:M + n1, M:M + n1]
    stats["waterline_steps_preshore"] = int(terrain_shape.waterline_steps(hc, win.px_m, 3.0))
    cliff = 0                                              # the hm_v1 defect proper: a sea node deeper than 1.5 m right beside a land node
    for a, b in ((hc[:, :-1], hc[:, 1:]), (hc[:-1, :], hc[1:, :])):
        cliff += int((((a > 0) != (b > 0)) & (np.minimum(a, b) <= -1.5)).sum())
    stats["underwater_cliff_preshore"] = cliff
    # --- shore step (terrain_sites.shore; the project layer must not apply it again)
    if p["shore"]:
        if p.get("shore_adaptive"):
            # the remap scaled by the local slope (g0, g1 m per m): a steep coast keeps its own step instead of getting 2 m on top (the stepped beach terraces)
            h = terrain_coast.shore_adaptive(h, *p["shore"], px_m=win.px_m, g0=p["shore_adaptive"][0], g1=p["shore_adaptive"][1]).astype(np.float32)
        else:
            h = shore(h, *p["shore"]).astype(np.float32)
        if p.get("shore_limit"):
            # the step between neighbours at the waterline <= shore_limit (local: `shore_limit_sweeps` < the 48-node block margin); before the channels and the lake bowls are carved
            h = terrain_coast.waterline_limit(h, p["shore_limit"], 4.0, p.get("shore_limit_sweeps", 24)).astype(np.float32)
    # --- lakes: basins at sea level, bowls under the box rectangles
    carve = np.zeros(h.shape, bool)
    if (kind == 1).any():
        lk = kind == 1
        din = ev.distance_to(~lk, win.px_m, limit=40.0, col0=CI)
        dout = ev.distance_to(lk, win.px_m, limit=12.0, col0=CI)
        bed = -np.minimum(0.4 + 0.25 * din, 8.0)
        h = np.where(lk, bed, h)
        w = 1.0 - ev.smoothstep(0.0, 6.0, dout)
        h = np.where(~lk & (w > 0), np.minimum(h, h * (1 - w) - 0.4 * w), h).astype(np.float32)
        carve |= lk | (w > 0)
        del din, dout, bed, w, lk
    if len(plan.rects) and not p.get("lakes2"):
        r = plan.rects
        rs = r[(r[:, 2] >= CI) & (r[:, 0] <= CI + nC) & (r[:, 3] >= CJ) & (r[:, 1] <= CJ + nC)]
        if len(rs):
            rm = np.zeros(h.shape, bool)
            lv = np.zeros(h.shape, np.float32)
            for i0, j0, i1, j1, level in rs:
                a0, a1 = max(int(i0) - CI, 0), min(int(i1) - CI, nC)
                b0, b1 = max(int(j0) - CJ, 0), min(int(j1) - CJ, nC)
                if a1 > a0 and b1 > b0:
                    rm[b0:b1, a0:a1] = True
                    lv[b0:b1, a0:a1] = level
            din = ev.distance_to(~rm, win.px_m, limit=40.0, col0=CI)
            bed = lv - np.minimum(0.4 + 0.25 * din, p["box_depth_max"])
            h = np.where(rm, bed, h)
            # levee outside each rectangle: its rim never sits below the surface (3 nodes wide, ground only)
            for i0, j0, i1, j1, level in rs:
                a0, a1 = max(int(i0) - CI - 3, 0), min(int(i1) - CI + 3, nC)
                b0, b1 = max(int(j0) - CJ - 3, 0), min(int(j1) - CJ + 3, nC)
                if a1 > a0 and b1 > b0:
                    ring = ~rm[b0:b1, a0:a1]
                    sub = h[b0:b1, a0:a1]
                    sub[ring] = np.maximum(sub[ring], np.float32(level + 0.3))
            carve |= rm
            del rm, lv, din, bed
    # --- river channels
    if len(plan.segs):
        sg = plan.segs
        lo = sg[:, 4] + sg[:, 5]
        sel = sg[(np.maximum(sg[:, 0], sg[:, 2]) + lo >= CI) & (np.minimum(sg[:, 0], sg[:, 2]) - lo <= CI + nC)
                 & (np.maximum(sg[:, 1], sg[:, 3]) + lo >= CJ) & (np.minimum(sg[:, 1], sg[:, 3]) - lo <= CJ + nC)]
        if len(sel):
            W, B = ev.stamp_segments(sel, CI, CJ, nC, nC)
            ground = ~sea
            wl = np.where(ground, W, 0.0).astype(np.float32)
            h = (h * (1.0 - wl) + np.minimum(B, h) * wl).astype(np.float32)
            carve |= wl > 0.0
            stats["channel_px"] = int((wl >= 0.5).sum())
            del W, B, wl
    if p.get("lakes2") and len(plan.rects):
        # lake boxes: basin below the surface inside the outline, ground above it everywhere else in the rectangle (after the rivers: they never cut under a box)
        lk_mask = earth_lakes.carve(h, sea, plan, CI, CJ, win.px_m, p["lakes2"], hr, lambda a: curve(a, p))
        carve |= lk_mask
        stats["lake_box_px"] = int(lk_mask[M:M + n1, M:M + n1].sum())
    lap("carve", t)

    # --- crop to the cell, checks, outputs
    core = (slice(M, M + n1), slice(M, M + n1))
    out = np.ascontiguousarray(h[core], np.float32)
    dry = (land | (kind == 3))[core] & ~carve[core]
    stats["land_px"] = int(land[core].sum())
    stats["dry_below_0.5"] = int((dry & (out < 0.5)).sum())
    stats["dry_clamped_px"] = int(dep[core].sum())
    dep_mark = dep
    if dep.any():
        dep_mark = dep & (ev.distance_to(sea, win.px_m, limit=p["depression_inland_m"] + 20.0, col0=CI) > p["depression_inland_m"])
    stats["depression_px"] = int(dep_mark[core].sum())
    stats["lake_px"] = {"basin": int((kind[core] == 1).sum()), "box": int((kind[core] == 2).sum()), "high": int((kind[core] == 3).sum())}
    stats["carved_px"] = int(carve[core].sum())
    stats["waterline_steps"] = int(terrain_shape.waterline_steps(out, win.px_m, 3.0))
    # coarse mark blocks (32 m): dry land below sea level, ground that lost > 50 % of its curve height to the cap
    cm = (slice(M, M + N), slice(M, M + N))
    nb = N // BLOCK
    dep_n = dep_mark[cm].reshape(nb, BLOCK, nb, BLOCK).sum((1, 3)).astype(np.uint16)
    hr_c = np.where(dep_mark[cm], hr[cm], np.float32(1e4)).reshape(nb, BLOCK, nb, BLOCK).min((1, 3)).astype(np.float32)
    if capped_loss is not None:
        cap_n = (capped_loss[cm] > 0.5).reshape(nb, BLOCK, nb, BLOCK).sum((1, 3)).astype(np.uint16)
    else:
        cap_n = np.zeros((nb, nb), np.uint16)
    land_n = land[cm].reshape(nb, BLOCK, nb, BLOCK).sum((1, 3)).astype(np.uint16)
    os.makedirs(os.path.join(out_dir, "cells"), exist_ok=True)
    np.save(fn, out)
    np.savez_compressed(fn[:-4] + ".coarse.npz", dep_n=dep_n, dep_min=hr_c, cap_n=cap_n, land_n=land_n)
    tm["total"] = round(time.time() - t0, 2)
    side = {"cx": cx, "cz": cz, "rect": list(win.cell_rect(cx, cz)), "digest": params_digest(p), "min": float(out.min()), "max": float(out.max()),
            "land_share": float(stats["land_px"]) / (n1 * n1), "stats": stats, "timings": tm, "peak_rss_mb": round(peak_rss_mb()),
            "shore_applied": bool(p["shore"])}
    with open(fn[:-4] + ".json", "w", encoding="utf-8") as fh:
        json.dump(side, fh, indent=1)
    return side


_W = {}


def _init_worker(out_dir):
    plan = Plan.load(out_dir)
    _W["plan"], _W["tiles"], _W["out"] = plan, earth_data.TerrariumTiles(plan.win), out_dir


def _cell_job(a):
    cx, cz, force = a
    try:
        return cx, cz, build_cell(_W["plan"].win, _W["plan"], _W["tiles"], cx, cz, _W["out"], force), None
    except Exception as e:                                               # noqa: BLE001  (reported, the other cells go on)
        import traceback
        return cx, cz, None, traceback.format_exc()


def build_cells(out_dir, cells, jobs, force=False):
    t0 = time.time()
    done, fails = [], []
    todo = [(cx, cz, force) for cx, cz in cells]
    if jobs <= 1:
        _init_worker(out_dir)
        it = map(_cell_job, todo)
        pool = None
    else:
        pool = multiprocessing.get_context("spawn").Pool(jobs, initializer=_init_worker, initargs=(out_dir,))
        it = pool.imap_unordered(_cell_job, todo, chunksize=1)
    for k, (cx, cz, side, err) in enumerate(it):
        if err:
            fails.append((cx, cz, err))
            print("cell %d_%d FAILED\n%s" % (cx, cz, err), flush=True)
        else:
            done.append(side)
            print("cell %2d_%-2d %5.1f s  land %5.1f %%  max %7.1f  rss %d MB   [%d/%d, %.0f s]" % (
                cx, cz, side["timings"]["total"], 100 * side["land_share"], side["max"], side["peak_rss_mb"], k + 1, len(todo), time.time() - t0), flush=True)
    if pool:
        pool.close()
        pool.join()
    return done, fails


# ---------------------------------------------------------------------------------------- finish: water.json, marks.json, manifest

def _label_blocks(arr, win, out_dir):
    pass


def stitch(out_dir, win=None):
    """Make the seams bit-identical: the last row / column of every cell takes the value of the neighbour that owns the node (its first row /
    column, never touched here). Independently computed cells agree to one float32 ulp (3e-5 m at 256..512 m: the chamfer sweeps add the same
    lengths in a different order from a different block origin); this removes that. Only cell files that exist are touched."""
    if win is None:
        win = Plan.load(out_dir).win
    n = NODES_PER_CELL
    f = lambda cx, cz: os.path.join(out_dir, "cells", "%d_%d.npy" % (cx, cz))      # noqa: E731
    changed = 0
    for cz in range(win.cells):
        for cx in range(win.cells):
            if not os.path.exists(f(cx, cz)):
                continue
            a = np.load(f(cx, cz), mmap_mode="r+")
            if cx + 1 < win.cells and os.path.exists(f(cx + 1, cz)):
                b = np.load(f(cx + 1, cz), mmap_mode="r")
                changed += int((a[0:n, n] != b[0:n, 0]).sum())
                a[0:n, n] = b[0:n, 0]
            if cz + 1 < win.cells and os.path.exists(f(cx, cz + 1)):
                b = np.load(f(cx, cz + 1), mmap_mode="r")
                changed += int((a[n, 0:n] != b[0, 0:n]).sum())
                a[n, 0:n] = b[0, 0:n]
            # the corner node (x = 2048, y = 2048) belongs to the cell that has it as its own node 0, 0; on the window's far edge to the neighbour
            # that has no cell beyond it (its value is never rewritten here, so the order of the loops does not matter)
            if cx + 1 < win.cells and cz + 1 < win.cells and os.path.exists(f(cx + 1, cz + 1)):
                a[n, n] = np.load(f(cx + 1, cz + 1), mmap_mode="r")[0, 0]
            elif cx + 1 < win.cells and cz + 1 == win.cells and os.path.exists(f(cx + 1, cz)):
                a[n, n] = np.load(f(cx + 1, cz), mmap_mode="r")[n, 0]
            elif cz + 1 < win.cells and cx + 1 == win.cells and os.path.exists(f(cx, cz + 1)):
                a[n, n] = np.load(f(cx, cz + 1), mmap_mode="r")[0, n]
            a.flush()
            del a
    return changed


def water_boxes(plan, win, p):
    """The T3 water_box fields of every boxed lake of the plan (water.json "boxes")."""
    boxes = []
    for k, a in enumerate(plan.lakes.attr):
        if a.get("kind") == 2:
            for q, (i0, j0, i1, j1) in enumerate(a["rects"]):
                x0, z0 = win.node_to_world(i0, j0)
                x1, z1 = win.node_to_world(i1, j1)
                nm = (a.get("name") or "lake_%d" % k) + ("" if len(a["rects"]) == 1 else "_%d" % (q + 1))
                if p.get("lakes2"):
                    q2 = p["lakes2"]
                    depth = float(q2["depth_max"] + q2["box_extra_depth"])
                    if any(b["name"] == nm for b in boxes):
                        nm = "%s_%d" % (nm, k)                  # three lakes are called Imandra: box names must be unique
                else:
                    depth = float(min(p["box_depth_max"] + 0.4, 12.0))
                boxes.append({"name": nm, "lake": a.get("name"), "surface_m": a["surface_game"], "surface_real_m": a["surface_real"],
                              "centre": [float((x0 + x1) / 2), float((z0 + z1) / 2)], "size": [float(x1 - x0), float(z1 - z0)],
                              "depth": depth, "yaw": 0})
    return boxes


def finish(out_dir):
    """Merge the per-cell coarse rasters into marks, write water.json / marks.json / manifest.json."""
    plan = Plan.load(out_dir)
    win, p = plan.win, plan.p
    t0 = time.time()
    stitched = stitch(out_dir, win)
    print("stitch: %d border nodes changed (float32 ulp noise)" % stitched, flush=True)
    nbk = win.cells * (NODES_PER_CELL // BLOCK)
    dep_n = np.zeros((nbk, nbk), np.uint16)
    dep_min = np.full((nbk, nbk), 1e4, np.float32)
    cap_n = np.zeros((nbk, nbk), np.uint16)
    land_n = np.zeros((nbk, nbk), np.uint16)
    cells, per = [], 128
    for cz in range(win.cells):
        for cx in range(win.cells):
            f = os.path.join(out_dir, "cells", "%d_%d.coarse.npz" % (cx, cz))
            if not os.path.exists(f):
                continue
            z = np.load(f)
            sl = (slice(cz * per, (cz + 1) * per), slice(cx * per, (cx + 1) * per))
            dep_n[sl], dep_min[sl], cap_n[sl], land_n[sl] = z["dep_n"], z["dep_min"], z["cap_n"], z["land_n"]
            cells.append(json.load(open(f[:-11] + ".json", encoding="utf-8")))
    marks = []
    bm = BLOCK * win.px_m

    def block_world(rows, cols):
        return [float(win.ox + cols.min() * bm), float(win.oz + rows.min() * bm), float(win.ox + (cols.max() + 1) * bm), float(win.oz + (rows.max() + 1) * bm)]

    # depression: components of blocks with >= 2 % of their nodes dry and below sea level (a thin coastal misfit strip stays unmarked)
    thick = dep_n >= 4
    lab, cnt = ev.label_components(thick, 8)
    dep_marks = 0
    if cnt:
        rows, cols = np.nonzero(lab)
        order = np.argsort(lab[rows, cols], kind="stable")
        rows, cols, ids = rows[order], cols[order], lab[rows, cols][order]
        cuts = np.flatnonzero(np.diff(ids)) + 1
        for r, c in zip(np.split(rows, cuts), np.split(cols, cuts)):
            area_px = int(dep_n[r, c].sum())
            if area_px < 16:
                continue
            marks.append({"kind": "depression", "bbox": block_world(r, c), "area_m2": area_px * win.px_m ** 2,
                          "min_real_m": float(dep_min[r, c].min()), "centre": [float(win.ox + (c.mean() + 0.5) * bm), float(win.oz + (r.mean() + 0.5) * bm)],
                          "shown_as": "land at +%.1f m" % p["dry_clamp"]})
            dep_marks += 1
    capped = cap_n >= 32
    lab, cnt = ev.label_components(capped, 8)
    cap_marks = 0
    if cnt:
        rows, cols = np.nonzero(lab)
        order = np.argsort(lab[rows, cols], kind="stable")
        rows, cols, ids = rows[order], cols[order], lab[rows, cols][order]
        cuts = np.flatnonzero(np.diff(ids)) + 1
        for r, c in zip(np.split(rows, cuts), np.split(cols, cuts)):
            area_px = int(cap_n[r, c].sum())
            if area_px < 20000:
                continue
            marks.append({"kind": "relief_capped", "bbox": block_world(r, c), "area_m2": area_px * win.px_m ** 2,
                          "shown_as": "slope-capped ridge (> 50 %% of the curve height lost at %.0f deg)" % p["cap_deg"]})
            cap_marks += 1
    for u in plan.info.get("upland", []):
        marks.append({"kind": "river_upland", "name": u["name"], "rank": u["rank"], "length_m": u["length_m"], "bank_game_m": u["bank_game_m"],
                      "points": u["points"]})
    for k, a in enumerate(plan.lakes.attr):
        if a.get("kind") == 3:
            marks.append({"kind": "lake_high", "name": a.get("name"), "surface_real_m": a["surface_real"], "surface_game_m": a["surface_game"],
                          "area_m2": a["area_node2"] * win.px_m ** 2, "centre": [float(v) for v in win.node_to_world(*a["centroid_node"])],
                          "shown_as": "flat ground at the lake level (no box: %s)" % (a.get("box_reject") or "outside the %d-box budget" % p["box_budget"])})
    for key, kind in (("kept_list", "island_min"), ("dropped_list", "island_dropped")):
        for i, j, area, layer in plan.info["islands"][key]:
            x, z = win.node_to_world(i, j)
            marks.append({"kind": kind, "centre": [float(x), float(z)], "area_node2": area,
                          "shown_as": ("%.0f m blob" % p["island_radius_m"]) if kind == "island_min" else "gone"})
    # edge_cut: land touching the window edge (runs of land nodes in the outer row / column of the border cells)
    edge = []
    n1 = NODES_PER_CELL + 1
    for name, cxs, cz_s, getter in (("north", range(win.cells), [0], lambda a: a[0, :]), ("south", range(win.cells), [win.cells - 1], lambda a: a[-1, :]),
                                    ("west", [0], range(win.cells), lambda a: a[:, 0]), ("east", [win.cells - 1], range(win.cells), lambda a: a[:, -1])):
        vals = []
        for cz in cz_s:
            for cx in cxs:
                f = os.path.join(out_dir, "cells", "%d_%d.npy" % (cx, cz))
                if os.path.exists(f):
                    v = getter(np.load(f, mmap_mode="r"))
                    vals.append(np.asarray(v)[:-1] if (name in ("north", "south") and cx != win.cells - 1) or (name in ("west", "east") and cz != win.cells - 1) else np.asarray(v))
        if not vals:
            continue
        line = np.concatenate(vals) >= 0.5
        d = np.diff(np.r_[False, line, False].astype(np.int8))
        for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
            if (b - a) * win.px_m < 16.0:
                continue
            if name in ("north", "south"):
                x0, x1 = win.ox + a * win.px_m, win.ox + b * win.px_m
                zz = win.oz + (0 if name == "north" else win.size)
                seg = [[float(x0), float(zz)], [float(x1), float(zz)]]
            else:
                z0, z1 = win.oz + a * win.px_m, win.oz + b * win.px_m
                xx = win.ox + (0 if name == "west" else win.size)
                seg = [[float(xx), float(z0)], [float(xx), float(z1)]]
            edge.append({"kind": "edge_cut", "side": name, "length_m": (b - a) * win.px_m, "points": seg,
                         "shown_as": "land stops at the map edge (terrain.edge_fade)"})
    marks += edge
    # water.json
    boxes = water_boxes(plan, win, p)
    basins =[{"name": a.get("name"), "surface_real_m": a["surface_real"], "surface_game_m": a["surface_game"],
               "area_m2": a["area_node2"] * win.px_m ** 2, "centre": [float(v) for v in win.node_to_world(*a["centroid_node"])]}
              for a in plan.lakes.attr if a.get("kind") == 1]
    water = {"window": win.to_dict(), "budget": p["box_budget"], "boxes": boxes, "basins": basins, "channels": plan.info.get("channels", []),
             "counts": {"boxes": len(boxes), "basins": len(basins), "channels": len(plan.info.get("channels", [])),
                        "channel_km_game": sum(c["length_m"] for c in plan.info.get("channels", [])) / 1000.0}}
    with open(os.path.join(out_dir, "water.json"), "w", encoding="utf-8") as fh:
        json.dump(water, fh, indent=1)
    kinds = {}
    for m in marks:
        kinds[m["kind"]] = kinds.get(m["kind"], 0) + 1
    with open(os.path.join(out_dir, "marks.json"), "w", encoding="utf-8") as fh:
        json.dump({"window": win.to_dict(), "kinds": kinds, "marks": marks}, fh, indent=1)
    size = sum(os.path.getsize(os.path.join(out_dir, "cells", f)) for f in os.listdir(os.path.join(out_dir, "cells")))
    man = {"version": VERSION, "window": win.to_dict(), "params": p, "digest": params_digest(p), "cells_done": len(cells),
           "cells_total": win.cells ** 2, "mark_kinds": kinds, "water_counts": water["counts"], "disk_bytes": size,
           "cell_seconds_sum": sum(c["timings"]["total"] for c in cells), "peak_rss_mb_max": max([c["peak_rss_mb"] for c in cells] or [0]),
           "land_share": sum(c["land_share"] for c in cells) / max(len(cells), 1),
           "dry_below_0.5": sum(c["stats"]["dry_below_0.5"] for c in cells), "plan_timings": plan.info.get("timings"),
           "finish_seconds": round(time.time() - t0, 1), "stitched_nodes_changed": stitched}
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(man, fh, indent=1)
    print("finish: marks %s, boxes %d, basins %d, channels %d, disk %.2f GB" % (kinds, len(boxes), len(basins), len(water["channels"]), size / 1e9))
    return man


# ---------------------------------------------------------------------------------------- command line

def parse_cells(spec, win):
    if spec in (None, "all"):
        return [(cx, cz) for cz in range(win.cells) for cx in range(win.cells)]
    out = []
    for part in spec.split(";"):
        xs, zs = part.split(",")
        def rng(s):
            if ":" in s:
                a, b = s.split(":")
                return range(int(a), int(b) + 1)
            return [int(s)]
        out += [(cx, cz) for cz in rng(zs) for cx in rng(xs)]
    return out


def main(argv):
    opts = {"--profile": "europe65", "--cells": "all", "--jobs": str(max(1, (os.cpu_count() or 2) - 4)), "--out": None, "--force": False}
    pos, it = [], iter(argv)
    for a in it:
        if a == "--force":
            opts[a] = True
        elif a in opts:
            opts[a] = next(it)
        else:
            pos.append(a)
    if not pos:
        sys.exit(__doc__)
    win = earth_proj.PROFILES[opts["--profile"]]
    out = os.path.abspath(opts["--out"] or os.path.join(OUT_ROOT, win.name))
    os.makedirs(out, exist_ok=True)
    cmd = pos[0]
    if cmd in ("plan", "all"):
        build_plan(win, out)
    if cmd in ("cells", "all"):
        done, fails = build_cells(out, parse_cells(opts["--cells"], win), int(opts["--jobs"]), opts["--force"])
        print("cells: %d done, %d failed" % (len(done), len(fails)))
    if cmd in ("finish", "all"):
        finish(out)
    if cmd == "stitch":
        print("stitch: %d nodes changed" % stitch(out, win))


if __name__ == "__main__":
    main(sys.argv[1:])
