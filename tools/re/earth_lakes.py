"""Lakes whose water box hides in the ground (Europe lake pass, 2026-11-01).

A water box is a flat, axis-aligned plane (docs/terrain.md "Water areas"); it only looks like a lake where the ground is below it. The first Europe
build put the boxes *inside* the Natural Earth lake outlines (the largest inner rectangles), so the rest of every lake stayed flat ground with forest
on it, and the box rims lay on the bowl edge (the build's 128 "rim below the water surface" warnings): from the air Lake Geneva read as four blue bars.

Here every lake gets ONE box, the lake's bounding box grown by `margin_nodes`, and the relief is shaped to fit it (vanilla's lakes work the same way):
  water      the lake polygon: ground below the surface, a bed that deepens from the shoreline (`depth`: shallow at the shore, smooth, `depth_max` m)
  land       everything else in the rectangle: at least `bank_m` above the surface at the shoreline, rising to `bank_m + bank_rise_m` over
             `bank_reach` (smoothstep); the rim of the rectangle is on this full-height bank, so the rim rule of the build passes
  skirt      outside the rectangle the raised ground falls away at `skirt_deg` until it meets the natural ground (no wall at the rectangle edge)
Natural ground is only ever raised, never lowered, outside the polygon. Lakes whose rectangle would need a big raise (a lake perched far above its
surroundings), touch the sea, a sea-level basin or another box's water, or are too small to read are NOT boxed: they stay flat ground at the lake
level (a `lake_high` mark), never a dry pit.

`carve` is a pure function of the block origin (global node coordinates; the distance transforms reach < the cell margin), so neighbouring cells agree.
"""
import math

import numpy as np

import earth_vec as ev

DEFAULTS = {
    "margin_nodes": 12,             # the box rectangle = the lake's bounding box grown by this many nodes (24 m: two texels of LOD 12): its rim lies on dry ground
    "bank_m": 0.5, "bank_rise_m": 1.0,   # land beside the water: >= bank_m above the surface at the shoreline, bank_m + bank_rise_m from `bank_reach_frac` x margin on
    "bank_reach_frac": 0.75,
    "skirt_deg": 30.0, "skirt_reach_nodes": 40,   # outside the rectangle the raised ground falls away at this slope, for at most this many nodes
    "bed_floor_m": 0.15,             # the bed of a lake that stands a few metres above the sea never goes below this (the ocean plane would show)
    "depth_max": 6.0, "depth0": 0.3, "depth_slope": 0.25,   # bed: depth_max * tanh((depth0 + slope * metres from the shoreline) / depth_max)
    "box_extra_depth": 0.4,          # the box bottom lies this far under the deepest bed
    "min_area_node2": 1500.0,        # smaller lakes (about 75 m across in the game) get no box
    "core_min_area_node2": 4000.0,   # lakes of the old 32 km core square (europe-map.md E9) at least this big go before the rest of the window
    "budget": 128,                   # water boxes per project
    "raise_p95_max_m": 10.0, "raise_share_over_3m_max": 0.12,   # a rectangle whose ground would need more than this raise is not boxed
    "fit_tol_m": 3.0,                # outline nodes whose DEM stands more than this (game m) above the lake level are land, not water
    "fit_share_min": 0.6,            # a lake whose outline has less water than this (the outline does not match the DEM) is not boxed
    "max_side_m": 8000.0,
    "split_min_coverage": 0.85,       # a lake cut into pieces keeps its boxes only when they hold at least this share of its water
    "split_min_area_node2": 20000.0, "split_depth": 3,   # a lake this big that gets no box whole is cut in two by a land bridge and each half tried again
    "prefer": ["lake geneva", "bodensee", "lago di garda", "lago maggiore", "lago di como", "lake balaton", "lake ohrid", "lake prespa", "lake sevan", "lake van"],
}


def params(over=None):
    q = dict(DEFAULTS)
    if over:
        q.update(over)
    return q


def depth(sd, q):
    """Depth below the surface (m) at `sd` metres inside the shoreline: smooth, shallow at the shore, saturating at depth_max."""
    sd = np.maximum(np.asarray(sd, np.float64), 0.0)
    return q["depth_max"] * np.tanh((q["depth0"] + q["depth_slope"] * sd) / q["depth_max"])


def bank(sd, q, px):
    """Minimum height above the surface (m) of the ground `sd` metres outside the shoreline."""
    reach = q["bank_reach_frac"] * q["margin_nodes"] * px
    return q["bank_m"] + q["bank_rise_m"] * ev.smoothstep(0.0, reach, np.maximum(np.asarray(sd, np.float64), 0.0))


def rect_for(bbox, q):
    """The box rectangle in global node coordinates, inclusive on all sides: the polygon's bounding box + margin."""
    m = int(q["margin_nodes"])
    return (int(math.floor(bbox[0])) - m, int(math.floor(bbox[1])) - m, int(math.ceil(bbox[2])) + m, int(math.ceil(bbox[3])) + m)


# ---------------------------------------------------------------------------------------- the per-cell pass

def _clip(wm, core, CI, CJ):
    """Keep only the nodes of a block mask inside `core` = (i0, j0, i1, j1), inclusive global nodes (None = all)."""
    if core is None:
        return wm
    nj, ni = wm.shape
    a0, a1, b0, b1 = int(core[0]) - CI, int(core[2]) - CI, int(core[1]) - CJ, int(core[3]) - CJ
    keep = np.zeros(wm.shape, bool)
    keep[max(b0, 0):max(min(b1 + 1, nj), 0), max(a0, 0):max(min(a1 + 1, ni), 0)] = True
    return wm & keep


def water_mask(plan, k, CI, CJ, ni, nj, level, q, hr=None, curve_fn=None, core=None):
    """The water of lake k on a node block: its outline (the part inside `core` for a lake split into several boxes), where the DEM is not far
    above the lake level (`fit_tol_m` game m). The generalised Natural Earth outline can reach over steep banks; ground that stands well above
    the surface there is land, not a pit to dig."""
    wm = _clip(ev.fill_polys(plan.lakes, [int(k)], CI, CJ, ni, nj), core, CI, CJ)
    if hr is not None and curve_fn is not None and wm.any():
        wm &= curve_fn(hr) <= np.float32(level) + np.float32(q["fit_tol_m"])
    return wm


def carve(h, sea, plan, CI, CJ, px, q, hr=None, curve_fn=None):
    """Shape the ground of block `h` (global node origin CI, CJ; float32, modified in place) for every box rectangle that reaches it.
    `sea`: sea nodes of the block (never raised). `hr`, `curve_fn`: the block's real DEM and the real -> game curve (the water mask test,
    water_mask); without them the whole outline is water. Returns the bool mask of nodes inside a rectangle."""
    nj, ni = h.shape
    carved = np.zeros(h.shape, bool)
    rects = plan.rects
    if not len(rects):
        return carved
    sk = int(q["skirt_reach_nodes"])
    sel = rects[(rects[:, 2] + sk >= CI) & (rects[:, 0] - sk <= CI + ni - 1) & (rects[:, 3] + sk >= CJ) & (rects[:, 1] - sk <= CJ + nj - 1)]
    gi = (CI + np.arange(ni, dtype=np.float64))[None, :]
    gj = (CJ + np.arange(nj, dtype=np.float64))[:, None]
    reach = q["bank_reach_frac"] * q["margin_nodes"] * px
    tan_s = math.tan(math.radians(q["skirt_deg"]))
    for row in sel:
        i0, j0, i1, j1, level, lk = row[:6]
        core = tuple(row[6:10]) if len(row) >= 10 else None
        L = np.float32(level)
        full = L + np.float32(q["bank_m"] + q["bank_rise_m"])
        dx = np.maximum(np.maximum(i0 - gi, gi - i1), 0.0)
        dz = np.maximum(np.maximum(j0 - gj, gj - j1), 0.0)
        dR = np.hypot(dx, dz) * px                                         # metres to the rectangle (0 inside), analytic: the same in every block
        inR = dR == 0.0
        wm = water_mask(plan, lk, CI, CJ, ni, nj, level, q, hr, curve_fn, core)
        if wm.any():
            din = ev.distance_to(~wm, px, limit=60.0, col0=CI)
            sd_w = np.maximum(din - 0.5 * px, 0.0)
            # never below sea level: the ocean plane would show under a lake that sits a few metres above it
            bed = np.maximum(L - depth(sd_w, q), np.float32(min(q["bed_floor_m"], float(L) - q["depth0"]))).astype(np.float32)
        else:
            bed = None
        dout = ev.distance_to(wm, px, limit=reach + 2.0 * px, col0=CI) if wm.any() else np.full(h.shape, reach + 2.0 * px, np.float32)
        top = (L + bank(np.maximum(dout - 0.5 * px, 0.0), q, px)).astype(np.float32)
        skirt = (full - np.float32(tan_s) * dR.astype(np.float32)).astype(np.float32)
        bound = np.where(inR, top, skirt)
        reach_ok = dR <= sk * px
        act = ~wm & ~sea & reach_ok
        h[act] = np.maximum(h[act], bound[act])
        if bed is not None:
            h[wm] = bed[wm]
        carved |= inR
    # outline nodes of a boxed lake that lie in none of its rectangles (a piece that got no box, the strip between two pieces beyond their
    # rectangles): flat at the surface would be a mud flat, so they become bank
    for lk in sorted({int(r[5]) for r in rects}):
        bb = plan.lakes.bbox[lk]
        if bb[2] < CI - 1 or bb[0] > CI + ni or bb[3] < CJ - 1 or bb[1] > CJ + nj:
            continue
        own = plan.rects[plan.rects[:, 5] == lk]
        level = float(own[0][4])
        poly = ev.fill_polys(plan.lakes, [lk], CI, CJ, ni, nj)
        if not poly.any():
            continue
        cov = np.zeros(h.shape, bool)
        for r in own:
            a0, a1, b0, b1 = int(r[0]) - CI, int(r[2]) - CI, int(r[1]) - CJ, int(r[3]) - CJ
            cov[max(b0, 0):max(min(b1 + 1, nj), 0), max(a0, 0):max(min(a1 + 1, ni), 0)] = True
        rest = poly & ~cov & ~sea
        if rest.any():
            h[rest] = np.maximum(h[rest], np.float32(level + q["bank_m"]))
            carved |= rest
    return carved


# ---------------------------------------------------------------------------------------- the plan: which lakes get a box

def _in_core(win, attrs_k, p):
    x, z = win.node_to_world(*attrs_k["centroid_node"])
    return abs(float(x)) <= p.get("core_half_m", 16384.0) and abs(float(z)) <= p.get("core_half_m", 16384.0)


def _water_in(plan, k, core, box):
    """Bool raster of lake k's water (outline inside `core`) on box = (i0, j0, i1, j1) inclusive."""
    i0, j0, i1, j1 = box
    return _clip(ev.fill_polys(plan.lakes, [k], i0, j0, i1 - i0 + 1, j1 - j0 + 1), core, i0, j0)


def _split_core(plan, k, core, a, q):
    """Cut a lake that cannot get one box in two along its longer side, where the outline is narrowest in the middle band; a land bridge of
    2 * margin nodes replaces the water there: neither rectangle reaches the other water and the two rectangles just touch (no uncovered strip). Returns two cores or None."""
    m = int(q["margin_nodes"])
    if core is None:
        core = (int(math.floor(a["bbox"][0])), int(math.floor(a["bbox"][1])), int(math.ceil(a["bbox"][2])), int(math.ceil(a["bbox"][3])))
    c0, d0, c1, d1 = core
    sub = _water_in(plan, k, core, core)
    if sub.sum() < 2 * q["min_area_node2"]:
        return None
    jj, ii = np.nonzero(sub)
    x0, x1, y0, y1 = c0 + ii.min(), c0 + ii.max(), d0 + jj.min(), d0 + jj.max()
    horizontal = (x1 - x0) >= (y1 - y0)                       # cut across the longer side
    lo, hi = (x0, x1) if horizontal else (y0, y1)
    if hi - lo < 8 * m:
        return None
    prof = sub.sum(0) if horizontal else sub.sum(1)             # water nodes per column / row
    base = c0 if horizontal else d0
    best = None
    for c in range(int(lo + 0.3 * (hi - lo)), int(lo + 0.7 * (hi - lo)) + 1):
        # the first core ends at c - m, the second starts at c + m + 1: 2 * m nodes of water become land, the rectangles (core + m) just touch
        cost = int(prof[max(c - m + 1 - base, 0):c + m + 1 - base].sum())
        if best is None or cost < best[0] or (cost == best[0] and abs(c - (lo + hi) / 2) < abs(best[1] - (lo + hi) / 2)):
            best = (cost, c)
    c = best[1]
    if horizontal:
        return (c0, d0, c - m, d1), (c + m + 1, d0, c1, d1)
    return (c0, d0, c1, c - m), (c0, c + m + 1, c1, d1)


def plan_boxes(win, p, plan, tiles, keep, attrs, curve_fn):
    """Choose the lakes that get a box and their rectangles. Candidates are the lakes of class 3 (inland, above the sea-level basins), taken
    in order: the preferred names, the big lakes of the old 32 km core square, then by area; each must pass: size, window, no sea / sea-level
    basin inside the rectangle, no other box water touching the rectangle (and the other way round), an outline that matches the DEM, and a
    bounded raise of the ground in the rectangle. A big lake that fails on its neighbours or the raise is cut in two by a land bridge and each
    half tried again (up to `split_depth` times). Mutates plan.lake_kind / plan.rects and attrs[k]["kind", "rects", "box_reject"]; returns the counts.
    plan.rects rows: i0, j0, i1, j1, level, lake index, then the water core box (i0, j0, i1, j1) the box outline is clipped to."""
    q = p["lakes2"]
    n = win.size / win.px_m
    px = win.px_m
    full = q["bank_m"] + q["bank_rise_m"]
    prefer = {s.lower() for s in q["prefer"]}
    cand = [k for k in range(len(attrs)) if plan.lake_kind[k] == 3]
    order = sorted(cand, key=lambda k: (0 if (attrs[k].get("name") or "").lower() in prefer else 1,
                                        0 if (_in_core(win, attrs[k], p) and attrs[k]["area_node2"] >= q["core_min_area_node2"]) else 1, -attrs[k]["area_node2"]))
    rej = {"area": 0, "window": 0, "size": 0, "sea": 0, "basin": 0, "overlap": 0, "fit": 0, "raise": 0, "budget": 0, "split_fail": 0}
    acc = []                                               # (rect, polygon index, core)
    rects = []
    edge = 24
    split_pieces = 0

    def evaluate(k, core):
        """-> (rect, reason): the rectangle of a box for lake k (or its piece inside `core`), or why not."""
        a = attrs[k]
        if core is None:
            rect = rect_for(a["bbox"], q)
        else:
            sub = _water_in(plan, k, core, core)
            if not sub.any():
                return None, "area"
            jj, ii = np.nonzero(sub)
            m = int(q["margin_nodes"])
            rect = (core[0] + int(ii.min()) - m, core[1] + int(jj.min()) - m, core[0] + int(ii.max()) + m, core[1] + int(jj.max()) + m)
        i0, j0, i1, j1 = rect
        if i0 < edge or j0 < edge or i1 > n - edge or j1 > n - edge:
            return None, "window"
        if (i1 - i0) * px > q["max_side_m"] or (j1 - j0) * px > q["max_side_m"]:
            return None, "size"
        w, hgt = i1 - i0 + 1, j1 - j0 + 1
        wm = _water_in(plan, k, core, rect)
        if float(wm.sum()) < q["min_area_node2"] and (a.get("name") or "").lower() not in prefer:
            return None, "area"
        sel = plan.lakes.select(i0, j0, i1 + 1, j1 + 1)
        bs = [o for o in sel if o != k and plan.lake_kind[o] == 1]
        if bs and ev.fill_polys(plan.lakes, bs, i0, j0, w, hgt).any():
            return None, "basin"
        land = ev.fill_polys(plan.land, plan.land.select(i0, j0, i1 + 1, j1 + 1), i0, j0, w, hgt)
        if (~(land | ev.fill_polys(plan.lakes, sel, i0, j0, w, hgt))).any():
            return None, "sea"
        for (r0, r1, r2, r3), kb, cb in acc:
            o0, o1, o2, o3 = max(i0, r0), max(j0, r1), min(i1, r2), min(j1, r3)
            if o2 < o0 or o3 < o1:
                continue
            ob = (o0, o1, o2, o3)
            if _water_in(plan, k, core, ob).any() or _water_in(plan, kb, cb, ob).any():
                return None, "overlap"
        natural = curve_fn(tiles.nodes(i0, j0, w, hgt))
        lv = float(plan.lake_level[k])
        low = natural <= lv + q["fit_tol_m"]
        if wm.any() and float((wm & low).sum()) / float(wm.sum()) < q["fit_share_min"]:
            return None, "fit"
        wm &= low
        need = (lv + full) - natural[~wm]
        if need.size and (float(np.percentile(need, 95)) > q["raise_p95_max_m"] or float((need > 3.0).mean()) > q["raise_share_over_3m_max"]):
            return None, "raise"
        return rect, None

    def take(k, core, rect):
        a = attrs[k]
        acc.append((rect, k, core))
        plan.lake_kind[k] = 2
        a["kind"] = 2
        a.setdefault("rects", []).append([float(v) for v in rect])
        c = core if core is not None else (int(math.floor(a["bbox"][0])), int(math.floor(a["bbox"][1])), int(math.ceil(a["bbox"][2])), int(math.ceil(a["bbox"][3])))
        rects.append((*[float(v) for v in rect], float(plan.lake_level[k]), float(k), *[float(v) for v in c]))

    def attempt(k, core, depth):
        nonlocal split_pieces
        a = attrs[k]
        if len(acc) >= q["budget"]:
            rej["budget"] += 1
            a.setdefault("box_reject", "budget")
            return
        rect, why = evaluate(k, core)
        if rect is not None:
            take(k, core, rect)
            if core is not None:
                split_pieces += 1
            return
        if why in ("basin", "overlap", "raise", "fit") and depth < q["split_depth"] and a["area_node2"] >= q["split_min_area_node2"]:
            cut = _split_core(plan, k, core, a, q)
            if cut is not None:
                before = len(acc)
                for sc in cut:
                    attempt(k, sc, depth + 1)
                if len(acc) > before:
                    return
        rej[why if core is None else "split_fail"] += 1
        if core is None:
            a["box_reject"] = why
        else:
            a.setdefault("box_reject", "no box for the whole lake (%s); no piece fits" % why)

    for k in order:
        n_acc, n_rects = len(acc), len(rects)
        attempt(k, None, 0)
        if len(acc) > n_acc and acc[n_acc][2] is not None:
            # a lake that only got some of its pieces would end half water, half flat bank with a straight edge: keep it only when the boxes hold most of it
            held = sum(float(_water_in(plan, kb, cb, rb).sum()) for rb, kb, cb in acc[n_acc:])
            total = float(max(attrs[k]["area_node2"], 1.0))
            if held / total < q["split_min_coverage"]:
                del acc[n_acc:]
                del rects[n_rects:]
                plan.lake_kind[k] = 3
                attrs[k]["kind"] = 3
                attrs[k]["rects"] = []
                attrs[k]["box_reject"] = "the boxes that fit hold only %.0f %% of the lake" % (100.0 * held / total)
                rej["split_fail"] += 1
                split_pieces = max(split_pieces - (len(acc) - n_acc), 0)
    plan.rects = np.array(rects, np.float64).reshape(-1, 10)
    info = {"candidates": len(cand), "accepted": len(set(r[1] for r in acc)), "boxes": len(rects), "split_pieces": split_pieces, "rejected": rej}
    plan.info["lakes2"] = info
    return info
