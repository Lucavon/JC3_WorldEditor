"""Sea-floor repair for the Terrarium bathymetry (2026-11-01): no-data plateaus and straight staircase edges become a smooth sea floor.

What is wrong in the source (scan of the whole Europe window, `python -E -P tools/re/earth_depthscan.py`; report build/reports/europe-data.md):
  - NO-DATA PLATEAUS: whole tiles are one exact integer: 0 m in the Adriatic / Ionian / Levant (next to tiles of -750 ... -1,070 m), the lake
    surface -29 / -28 m in the Caspian, and terraces of exact -5 / -20 / -50 / -100 m in the Arctic seas. Real bathymetry is float (1/256 m): a
    window of exactly constant integer pixels is a fill value, not a measurement.
  - STRAIGHT STEPS: the Caspian's measured blocks are one degree wide, with jumps of up to a few hundred metres on the lattice lines. A step
    that is far larger than the gradient on both sides and straight over >= 64 nodes is not a seabed.
Repair (sea nodes only; land and the Natural Earth coast never change):
  1. FIND: plateau nodes (density of flat integer pixels >= 0.5 in 8 x 8 blocks, grown by two blocks), a band of `step_band_px` round each straight
     step line, and plateau-to-measurement cliffs of >= `cliff_m`. Only plateaus and bands within `seed_reach_px` of a straight step line or a cliff are repaired:
     gentle terraces (the Pechora, Dutch and Baltic shelves, the Sea of Azov) are real data at a coarse resolution and stay as they are.
  2. PROTECT: sea within `protect_m` (48 m = 24 nodes) of land keeps its value (the shallows the beach and the shore shading use), and the repair
     fades in over the next `rim_ramp_m`. A node the repair touches is at least `min_depth_m` deep, so the shore step never lifts it above water.
  3. FILL: push-pull interpolation from the measured sea floor (a pyramid with saturating weights, bilinear up-sampling), smoothed and feathered
     into its surroundings; the old distance-from-land fill is data near the coast and the fallback at the top of the pyramid. A no-data plateau
     holds the water surface, so the fill only deepens it (0 m for seas, -29 m for the Caspian), never raises it.
The pyramid is 256 nodes deep at the top and blocks are 2,048 nodes apart, so every cell computes the same values on the shared nodes (a test).
Library only; earth_depthfix_run.py runs it on the window into build/earth_depthfix/. Nothing here edits earth_vec (terrain_coast loads it).
"""
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

DEFAULTS = {
    "protect_m": 48.0,                 # sea within this distance of land keeps its value (the shallows)
    "block": 8,                        # plateau density is measured on 8 x 8 blocks (aligned to the cell grid: cells are 2,048 nodes apart)
    "plateau_density": 0.5,            # share of flat integer pixels in a block that makes it a plateau
    "plateau_grow": 2,                 # blocks the plateau mask is grown by (tile edges next to a no-data tile carry a ring of half-values)
    "surface_floor_m": -35.0,          # a plateau shallower than this is a water-surface fill (0 m, the Caspian's -29 m): the fill may deepen it, never raise it
    "step_jump": 3.0,                  # m (real): a step is a jump above this ...
    "step_ratio": 4.0,                 # ... and above this many times the jumps 1-2 pixels either side ...
    "step_run": 64,                    # ... along at least this many pixels in a straight line
    "step_band_px": 48,                # the band round a step line that is re-grown (px = nodes = 197 m real)
    "w_near": 0.5, "w_far": 0.02,      # weight of the distance-from-land prior at the protected rim / far away
    "levels": 8,                       # pyramid depth: 256-node cells
    "seed_reach_px": 400,              # a plateau is repaired within this many nodes of a step line or cliff (a node's fate depends on nothing farther; limited by the apron)
    "cliff_m": 25.0,                   # a plateau next to measured data this much different (m real) is missing data, not a terrace
    "rim_ramp_m": 48.0,                # m over which the repair fades in beyond protect_m (24 nodes)
    "min_depth_m": 2.0,                # m (real): nodes the repair touches stay at least this deep, so the shore step never lifts them above water
    "smooth_px": 9,                    # box width the fill is smoothed with
    "feather_px": 17,                  # box width of the blend between the original and the fill at the edge of the mask
}


def reach(apron, q):
    """(pyramid levels, seed reach in nodes) such that a node depends on nothing farther than the apron: seed reach + pyramid reach (2 x 2^levels)
    + the step-run margin (24) <= apron. The pyramid keeps at least 6 levels (128 nodes) where the apron allows and the seed reach takes what is
    left, up to `seed_reach_px`: 65 km (apron 937) 8 levels and 400; 32 km (apron 473) 6 and 321; a tiny test world what fits."""
    lv = int(q["levels"])
    while lv > 3 and apron - 2 ** (lv + 1) - 24 < 160:
        lv -= 1
    return lv, max(0, min(int(q["seed_reach_px"]), apron - 2 ** (lv + 1) - 24))


def params(p):
    d = dict(DEFAULTS)
    d.update(p or {})
    return d


# ---------------------------------------------------------------------------------------- detection

def flat_integer(hr):
    """Pixels whose four neighbours equal them exactly and whose value is a whole number of metres (fill values, not measurements)."""
    c = hr[1:-1, 1:-1]
    f = (c == hr[:-2, 1:-1]) & (c == hr[2:, 1:-1]) & (c == hr[1:-1, :-2]) & (c == hr[1:-1, 2:]) & (c == np.round(c))
    out = np.zeros(hr.shape, bool)
    out[1:-1, 1:-1] = f
    return out


def _coarse_any_grow(mask, b, grow):
    """Mask -> b x b blocks that hold any True -> grown by `grow` blocks (square) -> back at full size."""
    R, C = mask.shape
    pr, pc = (-R) % b, (-C) % b
    m = np.pad(mask, ((0, pr), (0, pc)))
    cm = m.reshape(m.shape[0] // b, b, m.shape[1] // b, b).any((1, 3))
    return _grow_up(cm, b, grow, R, C)


def _grow_up(cm, b, grow, R, C):
    for _ in range(grow):
        p = np.pad(cm, 1)
        cm = p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:] | p[:-2, :-2] | p[:-2, 2:] | p[2:, :-2] | p[2:, 2:] | cm
    return np.repeat(np.repeat(cm, b, 0), b, 1)[:R, :C]


def plateau_mask(hr, sea, q):
    """Nodes in or next to a plateau of flat integer pixels (blocks of `block` px with >= `plateau_density` flat pixels, grown by one block)."""
    b = q["block"]
    fi = flat_integer(hr) & sea
    R, C = fi.shape
    pr, pc = (-R) % b, (-C) % b
    f = np.pad(fi, ((0, pr), (0, pc)))
    dens = f.reshape(f.shape[0] // b, b, f.shape[1] // b, b).mean((1, 3))
    return _grow_up(dens >= q["plateau_density"], b, q["plateau_grow"], R, C) & sea


def _longest_run_through(e, axis):
    """For every True element of the bool array e: the length of the run of True along `axis` that contains it (0 elsewhere)."""
    if axis == 1:
        return _longest_run_through(e.T, 0).T
    R = e.shape[0]
    fwd = np.zeros(e.shape, np.int32)
    cur = np.zeros(e.shape[1], np.int32)
    for r in range(R):
        cur = np.where(e[r], cur + 1, 0)
        fwd[r] = cur
    bwd = np.zeros(e.shape, np.int32)
    cur = np.zeros(e.shape[1], np.int32)
    for r in range(R - 1, -1, -1):
        cur = np.where(e[r], cur + 1, 0)
        bwd[r] = cur
    return np.where(e, fwd + bwd - 1, 0)


def _shift(d, k):
    """d shifted by k along axis 0 with edge replication: out[m] = d[m - k]."""
    if k == 0:
        return d
    if k > 0:
        return np.concatenate([np.repeat(d[:1], k, 0), d[:-k]], 0)
    return np.concatenate([d[-k:], np.repeat(d[-1:], -k, 0)], 0)


def step_lines(hr, sea, q):
    """Nodes on a straight staircase edge. The nodes are 2 x 2 pixel means, so a step of J between two pixels is two jumps of J / 2 at the node
    between them: a step is a node whose two adjacent jumps sum to > step_jump m and to > step_ratio x the largest of the two jumps on each side
    of that pair, in sea, along >= step_run nodes in a line (both directions). Returns the bool mask of those nodes."""
    out = np.zeros(hr.shape, bool)
    for axis in (1, 0):                                   # axis 1: steps between columns, lines run along the rows
        a = hr if axis == 0 else hr.T
        s = sea if axis == 0 else sea.T
        d = np.abs(np.diff(a, axis=0))                    # d[m] between rows m and m+1
        z = np.zeros((1,) + d.shape[1:], d.dtype)
        dd = np.concatenate([z, d], 0)                    # dd[m]: the jump above node m (rows m-1, m)
        du = np.concatenate([d, z], 0)                    # du[m]: the jump below node m (rows m, m+1)
        P = dd + du                                       # the two jumps round node m
        nb = np.maximum(np.maximum(_shift(dd, 1), _shift(dd, 2)), np.maximum(_shift(du, -1), _shift(du, -2)))     # the jumps one and two pairs out
        e = (P > q["step_jump"]) & (P > q["step_ratio"] * nb) & s
        e[1:-1] &= s[:-2] & s[2:]
        if not e.any():
            continue
        line = _longest_run_through(e, 1) >= q["step_run"]
        out |= line if axis == 0 else line.T
    return out


def unreliable(hr, sea, q, col0=0):
    """Nodes that are not a measurement, whatever the distance from land: (the repair set, the plateaus found, the step bands found).
    Plateau (flat integer fill) nodes and nodes in a band round a straight staircase edge are only repaired where they are tied to missing data:
    a straight step line (>= step_run nodes) or a cliff of >= cliff_m between the plateau and measured float data. A shallow terrace that rises
    and falls gently (the Pechora and Dutch shelves) is real data at a coarse resolution and is left alone."""
    pl = plateau_mask(hr, sea, q)                                  # flat integer test on the raw heights
    hc = np.minimum(hr, 0.0)                                       # steps and cliffs on sea heights: where the DEM says land inside the coast it is not a seabed
    st = step_lines(hc, sea, q)
    band = _coarse_any_grow(st, 8, int(math.ceil(q["step_band_px"] / 8.0))) & sea if st.any() else np.zeros(hr.shape, bool)
    # plateau-to-measurement cliffs: a plateau node next to a non-plateau sea node that is >= cliff_m different
    meas = sea & ~pl
    cliff = np.zeros(hr.shape, bool)
    for axis in (0, 1):
        a, mm, pp = (hc, meas, pl) if axis == 0 else (hc.T, meas.T, pl.T)
        d = np.abs(a[1:] - a[:-1])
        e = (d >= q["cliff_m"]) & ((pp[1:] & mm[:-1]) | (pp[:-1] & mm[1:]))
        c = np.zeros(a.shape, bool)
        c[1:] |= e
        c[:-1] |= e
        cliff |= c if axis == 0 else c.T
    seeds = st | cliff
    cand = pl | band
    if not seeds.any():
        return np.zeros(hr.shape, bool), np.zeros(hr.shape, bool), np.zeros(hr.shape, bool)
    import earth_vec as ev
    near = ev.distance_to(seeds, 1.0, limit=float(q["seed_reach_px"]) + 1.0, col0=col0) <= q["seed_reach_px"]     # local, so cells agree: no flood fill through a whole plateau
    keep = near & cand
    return keep, pl & keep, band & keep


# ---------------------------------------------------------------------------------------- push-pull

def _sep_up(a, shape):
    """Separable bilinear x2 up-sampling."""
    def up_axis(x, axis):
        x = np.moveaxis(x, axis, 0)
        p = np.concatenate([x[:1], x, x[-1:]], 0)
        o = np.empty((2 * x.shape[0],) + x.shape[1:], x.dtype)
        o[0::2] = 0.75 * x + 0.25 * p[:-2]
        o[1::2] = 0.75 * x + 0.25 * p[2:]
        return np.moveaxis(o, 0, axis)
    return up_axis(up_axis(a, 0), 1)[:shape[0], :shape[1]]


def _mean2(a):
    pr, pc = a.shape[0] % 2, a.shape[1] % 2
    if pr or pc:
        a = np.pad(a, ((0, pr), (0, pc)), mode="edge")
    return a.reshape(a.shape[0] // 2, 2, a.shape[1] // 2, 2).mean((1, 3))


def pull_push(v, w, levels, fallback=None):
    """Fill by a pyramid with saturating weights (Gortler push-pull). Pull: a coarse cell holds the weighted mean of its 2 x 2 children and the
    weight min(1, sum of their weights), so ONE reliable pixel makes its whole cell trusted (a mean weight would dilute it into the hole). Push:
    a cell keeps w x its value and takes (1 - w) x the bilinear up-sampling of the coarser result. At the coarsest level cells without data
    take `fallback` (the mean of the prior there). v float32, w in [0, 1] (0 = no data)."""
    V, W = [v.astype(np.float32)], [np.clip(w, 0.0, 1.0).astype(np.float32)]
    fb = [None if fallback is None else fallback.astype(np.float32)]
    for _ in range(levels):
        a, b = V[-1], W[-1]
        pr, pc = a.shape[0] % 2, a.shape[1] % 2
        if pr or pc:
            a = np.pad(a, ((0, pr), (0, pc)), mode="edge")
            b = np.pad(b, ((0, pr), (0, pc)))                      # padding carries no weight
        wa = (a * b).reshape(a.shape[0] // 2, 2, a.shape[1] // 2, 2).sum((1, 3))
        ws = b.reshape(b.shape[0] // 2, 2, b.shape[1] // 2, 2).sum((1, 3))
        V.append(np.where(ws > 0, wa / np.maximum(ws, 1e-12), 0.0).astype(np.float32))
        W.append(np.minimum(ws, 1.0).astype(np.float32))
        fb.append(None if fb[-1] is None else _mean2(fb[-1]).astype(np.float32))
    top = fb[-1]
    if top is None:                                                # no prior given: empty top cells take the weighted mean of all the data
        tw = float(W[-1].sum())
        top = np.full(V[-1].shape, float((W[-1] * V[-1]).sum()) / tw if tw > 0 else 0.0, np.float32)
    F = (W[-1] * V[-1] + (1.0 - W[-1]) * top).astype(np.float32)
    for k in range(levels - 1, -1, -1):
        U = _sep_up(F, V[k].shape)
        F = (W[k] * V[k] + (1.0 - W[k]) * U).astype(np.float32)
    return F


# ---------------------------------------------------------------------------------------- the repair

def prior_depth(dl, q, sea_fill_start, sea_fill_per_m, sea_fill_max):
    """The old no-data fill (earth_relief.sea_floor): real depth growing with the distance from land."""
    return -np.minimum(20.0 + sea_fill_per_m * (dl - sea_fill_start), sea_fill_max).astype(np.float32)


def fix(hr, sea, dl, p, q=None, col0=0):
    """Repaired real sea heights (m, <= 0) of the block: hr (real heights, any sign), sea (bool), dl (m from land, clipped at the sea_fill limit).
    Reliable sea nodes and the protected rim are data; unreliable nodes beyond the rim are filled (push-pull), smoothed and feathered into their
    surroundings; the old distance-from-land fill is data near the coast (weight 1 at the rim, 0 at the fill limit) and the fallback at the top
    of the pyramid. Only nodes beyond the rim can change. Returns (hs, info)."""
    q = params(q if q is not None else p.get("depthfix"))
    hs = np.minimum(hr, 0.0).astype(np.float32)
    allun, pl, band = unreliable(hr, sea, q, col0)
    beyond = dl > q["protect_m"]
    un = allun & beyond
    info = {"unreliable": int(un.sum()), "plateau": int((pl & beyond).sum()), "band": int((band & beyond).sum())}
    if not un.any():
        return hs, info
    import earth_vec as ev
    prior = prior_depth(dl, q, p["sea_fill_start_m"], p["sea_fill_real_per_m"], p["sea_fill_max"])
    reach = max(p["sea_fill_start_m"] + p["sea_fill_max"] / p["sea_fill_real_per_m"] + 8.0 - q["protect_m"], 1.0)
    wprior = np.clip(1.0 - (dl - q["protect_m"]) / reach, 0.0, 1.0) ** 2        # the prior counts near the coast, not far from it
    prior_rel = np.where(pl, hs + prior, prior)                   # a plateau is the water surface (0 m, the Caspian's -29 m): the prior deepens it from there
    v = np.where(un, np.where(pl, prior_rel, hs), hs)             # plateau nodes carry the prior near the coast; band nodes carry nothing: re-gridded from measurements
    w = np.where(un, np.where(pl, wprior, 0.0), 1.0)
    w = np.where(sea, w, 0.0).astype(np.float32)
    F = pull_push(np.where(sea, v, 0.0).astype(np.float32), w, q["levels"], np.where(sea, prior_rel, 0.0))
    F = np.minimum(F, 0.0)
    k = int(q["smooth_px"]) | 1
    Fs = ev.box_mean(np.where(sea, F, 0.0), k).astype(np.float32)               # the fill is smooth; the box also averages the reliable rim values in
    Fs = np.where(un, Fs, F)
    shallow_plateau = pl & (hs >= q["surface_floor_m"])                           # no-data plateaus hold the water surface: the real floor is at or below it
    Fs = np.where(shallow_plateau, np.minimum(Fs, hs), Fs)
    ramp = np.clip((dl - q["protect_m"]) / q["rim_ramp_m"], 0.0, 1.0)
    ramp = ramp * ramp * (3.0 - 2.0 * ramp)                       # the repair fades in over rim_ramp_m beyond the protected rim: no ring where it meets the shallows
    alpha = np.where(beyond & sea, ev.box_mean(un.astype(np.float32), int(q["feather_px"]) | 1) * ramp, 0.0).astype(np.float32)
    out = (hs + alpha * (np.minimum(Fs, 0.0) - hs)).astype(np.float32)
    out = np.where(alpha > 0, np.minimum(out, -q["min_depth_m"]), out)    # a node the repair touches is at least min_depth_m deep: the shore step lifts anything shallower than ~1.5 m above water
    out = np.where(beyond & sea, out, hs).astype(np.float32)
    info["max_change_m"] = float(np.abs(out - hs).max())
    return out, info
