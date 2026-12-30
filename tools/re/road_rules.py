"""Road rules: build-time checks that every road (terrain-following or graded, one lane or two) is something a car can drive
and nothing grows on (docs/roads.md 6b). Run by the editor's heightmap step after the corridors are baked:

    python tools/re/r6_track.py rules <heightmap.npy> <sites.json> <curve.json> [...] --cell CX,CZ [--hm-range LO,HI]
    python tools/re/road_rules.py <heightmap.npy> <sites.json> <curve.json> [...] --cell CX,CZ [--hm-range LO,HI] [--style FILE]
                                  [--json OUT] [--from PREV --changes FILE]
      --json: every road's answers ({"roads": {name: [errors, warnings]}}); --from / --changes (RL-8, the heightmap step's settle): the
      last run's --json and r6_track.py bake --changes since then: only the roads a change can reach are checked again, the output is
      that of a check of every road (check_all settle)

The rules, per road (rails are not roads):
  FLAT     the terrain under the mesh (+-rendered half width = preset width / 2 x width_scale) lies within FLAT_ERR of the
           spline, across the whole width: no sheet floating above the ground, no side slope, no pinch (a thin spot is a place
           where the ground leaves the spline inside the mesh). Slopes along the road are fine. A banked road (banking
           properties) keeps the terrain flat under its tilted mesh, so it is only reported.
  WIDTH    the drivable strip is at least MIN_DRIVE wide and the strip of the terrain corridor (sites) covers the mesh.
           Around a junction (shared node, JUNCTION_R + 2 x half width) the meshes overlap and the rules are not applied.
  VEG      nothing grows on the mesh: the corridor's clearing (trees, baked plants) reaches CLEAR_MARGIN past the mesh edge, no
           grass "yard" is painted under it, and the terrain material under every point of the mesh is bare / asphalt (the
           generator's own memberships, vegetation of the near layers is decided by the material).
Errors fail the build, warnings are listed. Returns (errors, warnings) of text lines.
"""
import json
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import r6_track as T  # noqa: E402
import worldlayout  # noqa: E402

FLAT_ERR = 0.25          # m: ground this far from the spline inside the mesh = error (a car falls off / the sheet floats)
FLAT_WARN = 0.12         # m: warning
MIN_DRIVE = 3.0          # m: narrowest drivable flat strip
CLEAR_MARGIN = 1.0       # m: trees / baked plants are cleared at least this far past the mesh edge
MAT_VEG_MAX = 0.25       # share of vegetation-spawning material weight tolerated under the mesh (not at its edge band)
EDGE_BAND = 1.0          # m: the mesh's outer band is not tested for material (the material edge ramp and the sheet's soft edge)
UNDER_ROCK = 3.0         # m before sculpted rock over a road where VEG stops looking (an LOD 9 texel is 2.67 m)
JUNCTION_R = 4.0         # m (+ twice the half width): round a junction the meshes overlap and the corridors are one union
QUIET_VEG = {"asphalt_01"}   # vegetation sets of asphalt materials (vanilla roads carry them)


def road_curves(cvs, nets):
    return [(i, cv, nets[i]) for i, cv in enumerate(cvs) if cv.get("kind") == "road"]


def dense(cv, net, step):
    if T.curve_closed(cv) and not cv.get("junctions"):
        return T.closed_dense(np.asarray(cv["points"], float), step)
    return T.curve_dense(cv, step, net)


def sections(D, rh, step=0.5):
    """Perpendicular unit vectors (nx, nz) at the samples of D and the offsets across +-rh."""
    tg = np.gradient(D[:, [0, 2]], axis=0)
    tg = tg / (np.linalg.norm(tg, axis=1)[:, None] + 1e-9)
    offs = np.arange(-rh, rh + 1e-6, step)
    return -tg[:, 1], tg[:, 0], offs


class JunctionIndex:
    """The junctions (shared graph nodes) of a build as an array: a road is only tested against those that can reach its bounding
    box (RD-3: the loop over all junctions per road grew with roads x junctions)."""

    def __init__(self, classes):
        self.pos = np.array([cl["pos"][[0, 2]] for cl in classes.values() if len(cl["members"]) + (cl["ext"] is not None) >= 2],
                            float).reshape(-1, 2)

    def mask(self, D, rh):
        keep = np.ones(len(D), bool)
        R = JUNCTION_R + 2 * rh
        p = self.pos
        near = (p[:, 0] >= D[:, 0].min() - R) & (p[:, 0] <= D[:, 0].max() + R) & (p[:, 1] >= D[:, 2].min() - R) & (p[:, 1] <= D[:, 2].max() + R)
        for x, z in p[near]:
            keep &= np.hypot(D[:, 0] - x, D[:, 2] - z) > R
        return keep


def junction_mask(D, classes, rh):
    """True where a dense sample is not near a junction (shared graph node) of the build: there two roads' meshes overlap and
    the corridors are one union (height from the nearest centre line of either), so the rules are not applied."""
    return JunctionIndex(classes).mask(D, rh)


class Others:
    """`lines` without entry `skip`: the build's other roads and rails for fix_hint, without a copy of the list per road."""

    def __init__(self, lines, skip):
        self.lines, self.skip = lines, skip

    def __iter__(self):
        return (self.lines[k] for k in range(len(self.lines)) if k != self.skip)


class Lines:
    """(name, dense 4 m line, half width) per curve of the network, for fix_hint, made when first asked for: only a failing road asks (RL:
    the live worker checks one road of 509 and must not densify them all)."""

    def __init__(self, cvs, nets):
        self.cvs, self.nets, self.done, self.boxes = cvs, nets, {}, {}

    def __len__(self):
        return len(self.cvs)

    def box(self, k):
        """(lo, hi): the x, z box of curve k's 1 m dense line (what `affected` tests a road by), made once."""
        if k not in self.boxes:
            D = dense(self.cvs[k], self.nets[k], 1.0)[:, [0, 2]]
            self.boxes[k] = (D.min(0), D.max(0))
        return self.boxes[k]

    def follow(self, cvs, nets, changed):
        """The Lines of the edited network (cvs, nets): what is made of the curves of this one that did not change (names not in `changed`) is kept,
        whatever their place in the list."""
        out, was = Lines(cvs, nets), {cv.get("name"): k for k, cv in enumerate(self.cvs)}
        for k, cv in enumerate(cvs):
            o = was.get(cv.get("name"))
            if o is not None and cv.get("name") not in changed:
                for a, b in ((self.done, out.done), (self.boxes, out.boxes)):
                    if o in a:
                        b[k] = a[o]
        return out

    def __getitem__(self, k):
        if k not in self.done:
            cv = self.cvs[k]
            self.done[k] = (cv.get("name", "%s %d" % (cv.get("kind"), k)), dense(cv, self.nets[k], 4.0),
                            T.rendered_half_width(cv) if cv.get("kind") == "road" else T.curve_half_width(cv))
        return self.done[k]


def fix_hint(cv, x, z, others):
    """What the designer changes when a road is not flat at (x, z): a crossing without a junction, else the road's terrain
    kind (BUGFIX-A: the messages say which property or tool fixes it)."""
    rh = T.rendered_half_width(cv)
    for oname, OD, orh in others:
        if len(OD) and np.hypot(OD[:, 0] - x, OD[:, 2] - z).min() <= rh + orh + 4.0:
            return ("it crosses %s there without a junction: draw one of them again so that its end snaps onto a point of the "
                    "other (a junction), or move it so they do not cross" % oname)
    if T.curve_follows(cv):
        return ("the ground is too steep across the road there: set Terrain to graded in the road's properties (a raised "
                "flat bed), or smooth the ground there (Brush > Smooth)")
    return ("the flat bed cannot follow the ground there: move the road's points (or their height), or smooth the ground "
            "there (Brush > Smooth)")


def runs(D, bad):
    """[[x, z], ...] per run of consecutive True samples of `bad` along the dense line D (the editor's red stretches)."""
    out, cur = [], []
    for j in range(len(D)):
        if bad[j]:
            cur.append([round(float(D[j, 0]), 1), round(float(D[j, 2]), 1)])
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def check_terrain(hm, cv, D, name, keep=None, others=(), spans=None):
    """FLAT + WIDTH on the baked heightmap. others = [(name, dense points, rendered half width)] of the build's other roads
    and rails (for the crossing hint). spans (a list, optional): gets {"road", "rule", "runs": [[[x, z], ...], ...]} per failed
    rule, the samples that failed (the editor draws them; the messages and the verdict are unchanged)."""
    err, warn = [], []
    rh = T.rendered_half_width(cv)
    nx, nz, offs = sections(D, rh)
    H = np.array([hm(D[:, 0] + o * nx, D[:, 2] + o * nz) for o in offs])
    dev = H - D[:, 1][None]
    if keep is not None:
        dev = np.where(keep[None], dev, 0.0)
    worst = np.abs(dev).max(axis=0)
    banked = any(abs(float(b)) > 1e-6 for b in list(cv.get("bankings") or []) + [cv.get("banking", 0.0)])
    arc = T.arclen(D)
    if banked:
        warn.append("road %s: banked (terrain stays flat under the tilted mesh: ground deviates up to %.2f m): rule FLAT not "
                    "applied" % (name, worst.max()))
        return err, warn
    # drivable flat strip: the contiguous run round the centre within FLAT_ERR
    c = int(np.argmin(np.abs(offs)))
    ok = np.abs(dev) <= FLAT_ERR
    a = c - np.cumprod(ok[:c][::-1], axis=0, dtype=np.int32).sum(axis=0)       # per sample: the run of ok offsets down from the centre
    b = c + np.cumprod(ok[c + 1:], axis=0, dtype=np.int32).sum(axis=0)         # and up from it
    width = offs[b] - offs[a]
    for what, bad, lim in (("FLAT", worst > FLAT_ERR, FLAT_ERR), ("WIDTH", width < min(2 * rh, MIN_DRIVE) - 1e-6, MIN_DRIVE)):
        if bad.any():
            j = int(np.argmax(worst if what == "FLAT" else -width))
            s = np.flatnonzero(bad)
            msg = ("road %s is not flat across at (%.0f, %.0f): %s. Details: rule %s: %d of %d samples (%.0f m of %.0f m) %s; "
                   "worst at (%.0f, %.0f) arc %.0f m: ground %+.2f m from the spline, flat strip %.1f m of the mesh's %.1f m" % (
                       name, D[j, 0], D[j, 2], fix_hint(cv, D[j, 0], D[j, 2], others), what, len(s), len(D),
                       len(s) * (arc[-1] / max(len(D) - 1, 1)), arc[-1],
                       "have ground more than %.2f m off the spline inside the mesh" % lim if what == "FLAT"
                       else "are narrower than %.1f m" % min(2 * rh, MIN_DRIVE),
                       D[j, 0], D[j, 2], arc[j], dev[np.argmax(np.abs(dev[:, j])), j], width[j], 2 * rh))
            err.append(msg)
            if spans is not None:
                spans.append({"road": name, "rule": what, "runs": runs(D, bad)})
    soft = (worst > FLAT_WARN) & (worst <= FLAT_ERR)
    if soft.any():
        warn.append("road %s: %.0f %% of the samples have ground %.2f..%.2f m off the spline inside the mesh (sheet / car "
                    "clearance)" % (name, 100 * soft.mean(), FLAT_WARN, FLAT_ERR))
    return err, warn


def check_beds(cv, name):
    """GROUND: warnings where a road on sculpted ground (its `beds`) has less of it under its strip than it needs."""
    out = []
    for bed in cv.get("beds") or []:
        for x, z, have in bed["narrow"]:
            what = ("the sculpted rock is %.0f m wide, the road needs %.0f m: extrude it wider there or move the road (the build adds a ledge at its edge)"
                    % (have, bed["need"]) if have > 0 else
                    "the road hangs in the air over the sculpted rock: the rock under it is too steep or has a gap; fill it or move the road")
            out.append("road %s at (%.0f, %.0f): %s. Details: rule GROUND" % (name, x, z, what))
    return out


def corridor_index(sites):
    """{name: corridor} of a sites file (the first of a repeated name, as corridor_of finds it): one pass, not one per road."""
    out = {}
    for k in sites.get("corridors", []):
        out.setdefault(k["name"], k)
    return out


def corridor_of(sites, name, index=None):
    if index is not None:
        return index.get(name)
    return next((k for k in sites.get("corridors", []) if k["name"] == name), None)


def ground_radius(k):
    """Distance from the centre line up to which the corridor's bare / asphalt ground material holds (its 50 % line)."""
    r = 0.0
    if k.get("pad", True):
        r = k["half"] + 0.5
    if "road_half" in k:
        r = max(r, k["road_half"] + 0.25)
    return r


def check_corridor(sites, cv, name, index=None):
    """WIDTH (strip) and VEG (clearing, yard) on the corridor entry of the sites file (index: corridor_index(sites))."""
    err = []
    k = corridor_of(sites, name, index)
    rh = T.rendered_half_width(cv)
    if k is None:
        return ["road %s: no terrain corridor in the sites (rules WIDTH / VEG)" % name]
    if k["clear"] < rh + CLEAR_MARGIN - 1e-6:
        err.append("road %s: rule VEG: trees and plants are cleared %.1f m from the centre line, the mesh reaches %.1f m "
                   "(need %.1f m)" % (name, k["clear"], rh, rh + CLEAR_MARGIN))
    g = ground_radius(k)
    if g < rh - 1e-6:
        err.append("road %s: rule VEG: bare / asphalt ground holds to %.1f m from the centre line, the mesh reaches %.1f m "
                   "(grass and near plants grow on the rest)" % (name, g, rh))
    return err


class Material:
    """VEG on the generator's material weights, set up once per run (RD-3: it used to parse the sites and rebuild the heightfield for
    every road, 1.5 s per road at 278 roads). The heightfield is the generator's own (terrain_gen.make_heightfield) with the project's
    style, so climate zones (their palettes, treeline, canopy), the coast beach and the palette decide the materials as they do in the
    patches. A road's points are only tested against the corridors that can reach them."""

    NEAR = 64.0                     # m past a corridor's clearing (+ 1 m, the reach of Sites.corridor_dist) that still counts as near it
    CHUNK = 160                     # centre-line samples (3 m apart) evaluated together

    def __init__(self, sites_path, hm_path, cell, hm_range, style=None):
        import terrain_gen
        self.tg = terrain_gen
        terrain_gen.apply_style(style or {})
        self.H = terrain_gen.make_heightfield({"cx": cell[0], "cz": cell[1], "seed": 1, "spike": 0.0, "heightmap": hm_path,
                                               "hm_range": hm_range, "sites": sites_path, "style": style or {}})
        self.sites = self.H.sites
        self.all = self.sites.corridors
        self.lo = np.array([k["P"].min(0) for k in self.all], float).reshape(-1, 2)
        self.hi = np.array([k["P"].max(0) for k in self.all], float).reshape(-1, 2)
        self.reach = np.array([k["clear"] for k in self.all], float) + 1.0 + self.NEAR
        self.tab = terrain_gen.material_table()

    def close(self):
        self.sites.corridors = self.all
        self.tg.apply_style(None)

    def ground_reach(self):
        """m round a tested point within which the heightmap can change its answer (RL-8, affected): the slope and canopy probes
        (terrain_gen.forest_cover: 4 m) and, with the coast rule, the water the coast distances look for (terrain_coast pads)."""
        pads = [max(c.pad, c.kpad) for c in (getattr(self.H, "coast", None), getattr(self.H, "coast_boxes", None)) if c is not None]
        return 4.0 + max(pads or [0.0])

    def near(self, X, Z):
        """The corridors whose bounding box, grown by their reach, meets the box of the points: all others are `inf` away (they add
        nothing to clear / floor / road), so the answers are the same as with every corridor."""
        m = ((self.hi[:, 0] + self.reach >= X.min()) & (self.lo[:, 0] - self.reach <= X.max())
             & (self.hi[:, 1] + self.reach >= Z.min()) & (self.lo[:, 1] - self.reach <= Z.max()))
        return [self.all[i] for i in np.flatnonzero(m)]

    def check(self, cv, D, name, keep=None):
        tg, H = self.tg, self.H
        rh = T.rendered_half_width(cv)
        idx = np.arange(0, len(D), 3)
        if keep is not None:
            idx = idx[keep[idx]]
        nx, nz, _ = sections(D, rh)
        inner = max(rh - EDGE_BAND, 0.5 * rh)
        offs = [o for o in np.linspace(-inner, inner, 7)]
        X = np.concatenate([D[idx, 0] + o * nx[idx] for o in offs])
        Z = np.concatenate([D[idx, 2] + o * nz[idx] for o in offs])
        if not len(X):
            return []
        cl = getattr(H, "climate", None)
        saved = list(tg.MATS)
        try:
            if cl is not None:
                # the zones a patch here would load, and MATS = the layer's materials plus theirs: terrain_gen.climate_scope does the same per patch
                cl.begin((X.min() - 100.0, Z.min() - 100.0, X.max() + 100.0, Z.max() + 100.0))
                if tg._FIXED is None:
                    tg._FIXED = list(tg.MATS)
                tg.MATS[:] = cl.materials(tg._FIXED)
            mats = list(tg.MATS)
            h, W = np.empty(len(X)), np.empty((len(X), len(mats)))
            pos = np.arange(len(X)).reshape(len(offs), len(idx))
            for a in range(0, len(idx), self.CHUNK):           # every point's answer is its own; short stretches see few corridor segments
                p = pos[:, a:a + self.CHUNK].ravel()
                x, z = X[p], Z[p]
                self.sites.corridors = self.near(x, z)
                hc = H(x, z) - tg.SEA
                e = 1.0
                ny = 2 * e / np.sqrt((H(x + e, z) - H(x - e, z)) ** 2 + (H(x, z + e) - H(x, z - e)) ** 2 + 4 * e * e)
                cover = tg.forest_cover(H, x, z, H.seed)
                mem = tg.memberships(hc, ny, cover, x, z, H.seed, H.sites, getattr(H, "waters", None), getattr(H, "coast", None))
                h[p], W[p] = hc, tg.painted_weights(H, mem, x, z, hc, ny)
        finally:
            if cl is not None:
                tg.MATS[:] = saved
                cl.end()
            self.sites.corridors = self.all
        veg = np.array([bool(set(self.tab[m].get("veg") or []) - QUIET_VEG) for m in mats])
        share = (W * veg[None, :]).sum(-1) / np.maximum(W.sum(-1), 1e-9)
        bad = (share > MAT_VEG_MAX) & (h > 0.5)
        if bad.any():
            j = int(np.argmax(share))
            top = [mats[i] for i in np.argsort(-W[j])[:2]]
            return ["road %s: rule VEG: %d of %d points under the mesh have more than %.0f %% vegetation-spawning ground material "
                    "(worst at (%.0f, %.0f): %.0f %%, top materials %s)" % (name, bad.sum(), len(X), 100 * MAT_VEG_MAX, X[j], Z[j],
                                                                          100 * share[j], top)]
        return []


def check_material(sites_path, hm_path, cell, hm_range, cv, D, name, keep=None, material=None, style=None):
    """VEG on the generator's material weights under the mesh. material: a Material built once for the run (check_all); without it
    one is built for this road."""
    if material is not None:
        return material.check(cv, D, name, keep)
    m = Material(sites_path, hm_path, cell, hm_range, style)
    try:
        return m.check(cv, D, name, keep)
    finally:
        m.close()


BRIDGE_CAP = 16.0         # m: a bridge's end cap (CBridgeEnd) carries the road this far past each end origin (bridge_place.CAP)
BRIDGE_APPROACH = 40.0    # m beyond the cap: the approach the bridge's bank pad (and its blend) shapes, not the road's own bed


def bridge_stretch(cv, D):
    """Samples of a curve laid on a bridge (C4 structures) the road rules skip: the deck, both end caps and BRIDGE_APPROACH m beyond
    each cap (wave 3 B1 round 2, tester F3: the bank pad meets the road's bed there, and on a sloping bank the two disagree by more
    than the FLAT tolerance; the bridges step warns when an approach is too steep to drive)."""
    m = np.zeros(len(D), bool)
    for s in cv.get("structures") or []:
        t, d = T.struct_tl(s, D[:, 0], D[:, 2])
        L = max(math.dist((s["a"][0], s["a"][2]), (s["b"][0], s["b"][2])), 1.0)
        on = (t > 0.0) & (t < 1.0)
        e = (BRIDGE_CAP + BRIDGE_APPROACH) / L
        m |= (on & (d < float(s.get("half", 12.0)) + 2.0)) | (~on & (t > -e) & (t < 1.0 + e) & (d < float(s.get("half", 12.0)) + 20.0))
    return m


def check_all(hm_path, sites_path, curve_paths, cell, hm_range="-200,800", material=True, spans=None, style=None, record=None, settle=None):
    """Every road's rules on the baked heightmap and the sites. style: the layer's generator style (terrain.style(b), a dict) for the
    material check: climate zones and the beach change the ground materials (default: the generator's own constants). The map is read
    through T.HM, memory-mapped when big; its origin is the build's layout (worldlayout, JC3_WORLD).
    record: a dict that gets {road name: [errors, warnings]} of every road (main --json). settle (RL-8): {"prev": such a record of the last
    run, "changes": r6_track.CurveDiff.record of the curves since then, with the heightmap's changed "nodes"}: only the roads `affected` says
    can answer otherwise are checked, the others keep their answers from "prev" (the lists are those of a check of every road); it gets
    "checked": the names checked. The roads' names must be unique (a build's are)."""
    cvs, nets, classes = T.resolve_files(curve_paths)
    org = tuple(float(v) for v in worldlayout.cell_origin(cell[0], cell[1]))
    hm = T.HM(hm_path, org)
    sites = json.load(open(sites_path))
    mat = Material(sites_path, hm_path, cell, hm_range, style) if material and road_curves(cvs, nets) else None
    if settle is None:
        return check_network(hm, sites, cvs, nets, classes, spans, mat, record=record)
    only = affected(cvs, nets, settle["changes"], hm.px, mat.ground_reach() if mat is not None else 0.0, prev=settle["prev"])
    settle["checked"] = sorted(only)
    got = {}
    check_network(hm, sites, cvs, nets, classes, spans, mat, only, record=got)
    errors, warnings = [], []
    roads = road_curves(cvs, nets)
    for i, cv, _ in roads:
        name = cv.get("name", "road%d" % i)
        e, w = got[name] if name in only else settle["prev"][name]
        errors += e
        warnings += w
        if record is not None:
            record[name] = [e, w]
    return errors, warnings, len(roads)


def affected(cvs, nets, changes, px, reach=0.0, prev=None, lines=None):
    """The names of the roads whose rule answers can differ after `changes` (r6_track.CurveDiff.record(nodes=...): its "nodes" = the boxes of
    the heightmap nodes that changed, measured by the re-bake or CurveDiff.node_boxes): the one answer the settle (check_all) and the live
    worker take. A road keeps its answers when its own curve and line are the same and nothing it reads changed: the heightmap within its
    mesh half width + `reach` (Material.ground_reach with the material check, else 0) + 2 nodes (px m) of its line, a corridor stretch within
    that corridor's clearing + 1 m + Material.NEAR of its mesh (Material.near's rule), a junction node within JUNCTION_R + 2 half widths (the
    junction mask), a line within the crossing hint's distance (+ 4 m: that line's 4 m samples).
    prev: {name: [errors, warnings]} of the last answers (the settle): a road without them is checked, and when the curves' order changed the
    roads with an error are (the hint names the first line in that order). None (the live worker: every road has answers there, and the order
    does not change live): an order change checks every road. lines: a Lines of this network the caller keeps (its road boxes stay made;
    the live worker's Lines.follow drops a changed curve's), None = made here."""
    changed = set(changes["curves"])
    nodes = np.array(changes.get("nodes") or [], float).reshape(-1, 4)
    joints = np.array(changes.get("junctions") or [], float).reshape(-1, 2)
    joints = np.hstack([joints, joints])
    stretches = [(np.array(l["boxes"], float).reshape(-1, 4), l) for l in changes.get("lines") or []]
    lines = Lines(cvs, nets) if lines is None else lines
    out = set()
    for i, cv, net in road_curves(cvs, nets):
        name = cv.get("name", "road%d" % i)
        if name in changed or (prev is not None and name not in prev) or (changes.get("order") and (prev is None or prev[name][0])):
            out.add(name)
            continue
        rh = T.rendered_half_width(cv)
        lo, hi = lines.box(i)

        def hit(B, r):
            return bool(((B[:, 0] - r <= hi[0]) & (B[:, 2] + r >= lo[0]) & (B[:, 1] - r <= hi[1]) & (B[:, 3] + r >= lo[1])).any())
        if (hit(nodes, rh + reach + 2 * px) or hit(joints, JUNCTION_R + 2 * rh)
                or any(hit(B, max(rh + l["clear"] + 1.0 + Material.NEAR, rh + l["rh"] + 4.0 + 4.0)) for B, l in stretches)):
            out.add(name)
    return out


def check_network(hm, sites, cvs, nets, classes, spans=None, material=None, only=None, lines=None, record=None):
    """check_all on what it reads, in memory: hm (r6_track.HM: a file, a window of baked blocks over a map, the live ground), the sites
    dict, the resolved curves. material: a Material (VEG on the generator's weights; it reads files, so check_all makes it) or None;
    only: the names of the roads to check (None = every road); the others still count for the crossing hint; lines: a Lines of this
    network the caller keeps (the live worker: the dense lines of the curves an edit did not change stay made); record: a dict that gets
    {road name: [errors, warnings]} per road checked. Returns (errors, warnings, number of roads checked)."""
    cindex, jindex = corridor_index(sites), JunctionIndex(classes)
    errors, warnings = [], []
    lines = Lines(cvs, nets) if lines is None else lines
    roads = [r for r in road_curves(cvs, nets) if only is None or r[1].get("name", "road%d" % r[0]) in only]
    mat = material
    try:
        for i, cv, net in roads:
            name = cv.get("name", "road%d" % i)
            D = dense(cv, net, 1.0)
            keep = jindex.mask(D, T.rendered_half_width(cv))
            if cv.get("structures"):
                keep &= ~bridge_stretch(cv, D)     # C4: the deck, its end caps and their approaches (no road rules there)
            if T.has_bores(cv):
                keep &= ~T.in_bore(cv, D)          # RD-11: a bore's floor is the 3D sculpt's (the ground over it stays), not the heightmap's (also a follow road's caves)
            if cv.get("beds"):
                keep &= ~T.on_sculpt(cv, D)        # (nor is the bed planed into sculpted ground)
            e, w = check_terrain(hm, cv, D, name, keep, Others(lines, i), spans)
            w += check_beds(cv, name)
            own = list(e)
            errors += e
            warnings += w
            e = check_corridor(sites, cv, name, cindex)
            own += e
            errors += e
            if e and spans is not None:     # the strip / clearing is the road's own: the whole line
                spans.append({"road": name, "rule": "VEG", "runs": runs(D, np.ones(len(D), bool))})
            if mat is not None:
                if cv.get("caves") or cv.get("arches"):
                    keep = keep & ~T.under_rock(cv, D, UNDER_ROCK)      # (the strip ends flat at the mouth, one texel; nothing grows under the rock)
                e = mat.check(cv, D, name, keep)
                own += e
                errors += e
                if e and spans is not None:
                    spans.append({"road": name, "rule": "VEG", "runs": runs(D, np.ones(len(D), bool))})
            if record is not None:
                record[name] = [own, list(w)]
    finally:
        if mat is not None:
            mat.close()
    return errors, warnings, len(roads)


def main(argv):
    opts, args = {}, []
    i = 0
    while i < len(argv):
        if argv[i].startswith("--"):
            opts[argv[i]] = argv[i + 1]
            i += 2
        else:
            args.append(argv[i])
            i += 1
    cell = tuple(int(t) for t in opts["--cell"].split(","))
    style = json.load(open(opts["--style"], encoding="utf-8")) if "--style" in opts else None
    args = T.expand_lists(args)                                  # `@list.txt` = the curve paths in that file
    settle = None
    if "--from" in opts and "--changes" in opts:                 # RL-8: only the roads a change can reach (check_all settle)
        settle = {"prev": json.load(open(opts["--from"], encoding="utf-8"))["roads"],
                  "changes": json.load(open(opts["--changes"], encoding="utf-8"))}
    record = {} if "--json" in opts else None
    errors, warnings, n = check_all(args[0], args[1], args[2:], cell, opts.get("--hm-range", "-200,800"), style=style, record=record,
                                    settle=settle)
    if record is not None:                                       # {"roads": {name: [errors, warnings]}}: the next run's --from
        tmp = opts["--json"] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"roads": record}, fh)
        os.replace(tmp, opts["--json"])
    if settle is not None:
        print("road rules: checked again %d of %d roads (the others as in %s)" % (len(settle["checked"]), n, opts["--from"]))
    for w in warnings:
        print("  warning: " + w)
    for e in errors:
        print("  ERROR: " + e)
    print("road rules: %d roads, %d errors, %d warnings" % (n, len(errors), len(warnings)))
    print("ROAD RULES", "FAILED" if errors else "OK")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
