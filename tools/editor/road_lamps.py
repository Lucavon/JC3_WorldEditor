"""Street lights along roads (S3D-L): the road entity's `lamps` options -> `objects_place` rows of whole vanilla street-light
prefabs, one every `lamp_spacing` m on the chosen side(s), the arm over the road.

Pure: dense centre lines, junction nodes and a ground function in, spec rows and a report out (no step state, no files). One function
(`generate`) serves the build (steps/road_lamps.py) and the editor's live path / map dots (the worker op `lamps`), docs/roads.md §5c.

Conventions: arc length runs along the road's point order; `left` = left of the travel direction seen from above with north (-Z) up
(travelling +X, left is -Z); a lamp's yaw is `objects_place.yaw_matrix`'s (row-vector matrix, +90 turns +X to -Z), so the style's `arm`
(the model-frame direction of the lantern's arm) ends up pointing at the centre line.
"""
import math
import re
import zlib

import numpy as np

SEA = 1024.0                       # r6_track.SEA: sea level, a lamp below it + SEA_MARGIN stands in water
SEA_MARGIN = 0.3
SLOPE_MAX_DEG = 35.0               # across 3 m: steeper ground gets no lamp (the pole's base would hang or sink)
MAX_LAMPS_WARN = 600               # the build warns above this many (each lamp = 11-13 nodes of the location)
SPACING_SOFT_MIN, SPACING_HARD_MIN = 10.0, 5.0
STEP = 1.0                         # m: spacing of the dense centre line the lamps are placed on
CELL = 32.0                        # m: cell of the point grid the distance tests use (bigger than every test radius)
BRIDGE_CAP = 16.0 + 6.0            # m: r6_track.STRUCT_CAP + 6: no lamp this close (along the road) to a bridge deck
JUNCTION_AUTO = 8.0                # m beyond the incident roads' half width
JUNCTION_MODEL = 26.0              # m: a junction with a vanilla junction model (it reaches 24 m, docs/roads.md 3a)
BASE_RADIUS = 1.5                  # m: a user prop / static this close to a lamp's origin: the lamp is dropped
LOCATION_SUFFIX = "_roaddecoration"        # the engine gives such a location vanilla's lamp streaming distances (docs/locations.md 2b)

# style -> model (the template's .lod; whole vanilla prefab with "with": "prefab") and the lantern arm's direction in the model frame
# at yaw 0, measured against vanilla's baked lamps (build/s3d/l/plan.md 1): civilian_light_set_b reaches along -X, the rural one along +Z
STYLES = {
    "rural": {"asset": "models/jc_environments/structures/infrastructure/streetlight/streetlight_rural_a.lod", "arm": (0.0, 1.0),
              "label": "Rural (village lamp)"},
    "modern": {"asset": "models/jc_environments/lights/civilian/civilian_light_set_b_medium_single_002.lod", "arm": (-1.0, 0.0),
               "label": "Modern (single)"},
    "modern_solar": {"asset": "models/jc_environments/lights/civilian/civilian_light_set_b_tall_double.lod", "arm": (-1.0, 0.0),
                     "label": "Highway (tall, solar panel)"},
}
SIDES = ("both", "left", "right", "alternate")

DEFAULTS = {"lamps": "off", "lamp_spacing": 40.0, "lamp_side": "both", "lamp_offset": 2.5, "lamp_yaw_jitter": 10.0,
            "lamp_seed": 0, "lamp_junction_clear": None, "lamp_on_bridges": False}
OPTION_KEYS = tuple(DEFAULTS)


class LampError(ValueError):
    pass


def options(props):
    """The normalised lamp options of a road entity's props, or None when it has none (`lamps` absent or "off")."""
    style = props.get("lamps", "off")
    if style in (None, False, "off"):
        return None
    if style not in STYLES:
        raise LampError("lamps %r: one of %s" % (style, ", ".join(("off",) + tuple(STYLES))))
    o = {k: props.get(k, v) for k, v in DEFAULTS.items()}
    o["lamps"] = style
    for k in ("lamp_spacing", "lamp_offset", "lamp_yaw_jitter"):
        try:
            o[k] = float(o[k])
        except (TypeError, ValueError):
            raise LampError("%s %r: a number" % (k, o[k]))
    if o["lamp_junction_clear"] is not None:
        o["lamp_junction_clear"] = float(o["lamp_junction_clear"])
    if not o["lamp_spacing"] >= SPACING_HARD_MIN:
        raise LampError("lamp_spacing %g m: at least %g m (lamps are 0.6 m wide, a prefab has 11-13 nodes)" % (
            o["lamp_spacing"], SPACING_HARD_MIN))
    if o["lamp_side"] not in SIDES:
        raise LampError("lamp_side %r: one of %s" % (o["lamp_side"], ", ".join(SIDES)))
    o["lamp_seed"] = int(o["lamp_seed"])
    o["lamp_on_bridges"] = bool(o["lamp_on_bridges"])
    return o


def warnings_of(name, o):
    """Messages for values typed past the comfortable range (editor limits can be typed past with a warning)."""
    out = []
    if o["lamp_spacing"] < SPACING_SOFT_MIN:
        out.append("road %s: lamps every %g m: that is %d lamps per km (each one a prefab of 11-13 objects): the build gets slow and "
                   "the lights cost frame time" % (name, o["lamp_spacing"], round(1000 / o["lamp_spacing"]
                                                                                * (2 if o["lamp_side"] == "both" else 1))))
    return out


def yaw_toward(arm, d):
    """Yaw (deg, objects_place convention) that turns the model-frame direction `arm` (x, z) onto the world direction `d` (x, z):
    world = (c*ax + s*az, -s*ax + c*az) for yaw a, i.e. the angle of the result is the arm's angle minus a."""
    return math.degrees(math.atan2(arm[1], arm[0]) - math.atan2(d[1], d[0]))


def wrap_deg(a):
    a = (a + 180.0) % 360.0 - 180.0
    return 180.0 if a == -180.0 else a


def location_name(roads_name, cell=None):
    """Name of the lamps' location: <layer>_lamps[_c<cx>_<cz>]_roaddecoration (no `_roads` / `_bridge` / `_tunnel` word: the engine
    would stream it by another rule). `cell` = the LOD 12 cell of a bigger world's split (r6_build.cell_location's numbers)."""
    base = re.sub(r"_roads$", "", roads_name)
    return "%s_lamps%s%s" % (base, "" if cell is None else "_c%02d_%02d" % (cell[0], cell[1]), LOCATION_SUFFIX)


# ---------------------------------------------------------------- dense lines
def line_of(cv, net, step=STEP):
    """{"xz": (N, 2) dense centre line, "s": arc length per sample, "L": total length, "closed", "half": (N,) mesh half width per
    sample, "bridge": (N,) bool} of one resolved road curve. Half width = the preset's size width / 2 x the control point's width scale,
    interpolated along the arc (r6_track.rendered_half_width per point)."""
    import r6_track
    D = r6_track.curve_dense(cv, step, net)
    xz = np.asarray(D, float)[:, [0, 2]]
    closed = r6_track.curve_closed(cv)
    seg = np.hypot(*np.diff(np.vstack([xz, xz[:1]] if closed else [xz]), axis=0).T)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    L = float(s[-1])
    s = s[:len(xz)]
    _, size = r6_track.road_class(cv.get("preset"))
    P = np.asarray(net["points"] if net is not None else cv["points"], float)[:, [0, 2]]
    ws = cv.get("width_scales")
    sc = np.array([float(v) for v in ws], float) if ws else np.full(len(P), float(cv.get("width_scale", 1.0)))
    if len(sc) != len(P):
        sc = np.full(len(P), float(sc.max() if len(sc) else 1.0))
    sp = np.array([s[int(np.argmin(np.hypot(*(xz - p).T)))] for p in P])         # arc position of each control point
    order = np.argsort(sp, kind="stable")
    half = size["width"] * 0.5 * np.interp(s, sp[order], sc[order], period=L if closed and L > 0 else None)
    bridge = r6_track.on_structure(cv, D)
    if bridge.any():                                           # grown by the end cap + 6 m along the road
        keep = np.zeros(len(bridge), bool)
        for i in np.nonzero(bridge)[0]:
            keep |= np.abs(_arc_dist(s, s[i], L, closed)) <= BRIDGE_CAP
        bridge = keep
    return {"xz": xz, "s": s, "L": L, "closed": closed, "half": half, "bridge": bridge}


def _arc_dist(s, s0, L, closed):
    d = s - s0
    return (d + L / 2) % L - L / 2 if closed and L > 0 else d


def _at(line, arcs):
    """(positions (n, 2), tangents (n, 2) unit, half widths (n,), bridge (n,) bool) at the arc lengths `arcs`."""
    xz, s, L, closed = line["xz"], line["s"], line["L"], line["closed"]
    if closed:
        s_ = np.concatenate([s, [L]])
        xz_ = np.vstack([xz, xz[:1]])
        h_ = np.concatenate([line["half"], line["half"][:1]])
        b_ = np.concatenate([line["bridge"], line["bridge"][:1]])
    else:
        s_, xz_, h_, b_ = s, xz, line["half"], line["bridge"]
    pos = np.stack([np.interp(arcs, s_, xz_[:, 0]), np.interp(arcs, s_, xz_[:, 1])], axis=1)
    k = np.clip(np.searchsorted(s_, arcs, side="right") - 1, 0, len(s_) - 2)
    t = xz_[k + 1] - xz_[k]
    n = np.hypot(t[:, 0], t[:, 1])
    t = t / np.where(n > 1e-9, n, 1.0)[:, None]
    half = np.interp(arcs, s_, h_)
    bridge = b_[k] | b_[np.minimum(k + 1, len(b_) - 1)]
    return pos, t, half, bridge


def arcs_of(L, closed, spacing, alternate=False):
    """Arc lengths of one lane of lamps: `spacing` apart from spacing / 2 after the start (open road), or evenly round a loop
    (step L / round(L / spacing), an even count for `alternate`)."""
    if L <= 0:
        return np.zeros(0)
    if closed:
        n = max(1, int(round(L / spacing)))
        if alternate and n % 2:
            n += 1
        step = L / n
        return step * (np.arange(n) + 0.5)
    n = int(L // spacing)                          # the last lamp keeps spacing / 2 from the road's end too
    return spacing / 2 + spacing * np.arange(n)


# ---------------------------------------------------------------- tests against the world
class Grid:
    """Points (x, z, value) in buckets: `near(x, z)` returns the points of the 3 x 3 cells round (x, z), so a test radius up to the cell
    size is complete. The cell is CELL m, or the largest value + 2 m when that is more (a road wider than 60 m)."""

    def __init__(self, xz, val, grow=False, at_least=0.0):
        self.xz = np.asarray(xz, float).reshape(-1, 2)
        self.val = np.asarray(val, float).reshape(-1)
        self.cell = max(CELL, at_least + 2.0, float(self.val.max()) + 2.0 if grow and len(self.val) else 0.0)
        key = np.floor(self.xz / self.cell).astype(np.int64)
        self.b = {}
        for i, k in enumerate(map(tuple, key)):
            self.b.setdefault(k, []).append(i)
        self.b = {k: np.array(v) for k, v in self.b.items()}

    def near(self, x, z):
        cx, cz = int(math.floor(x / self.cell)), int(math.floor(z / self.cell))
        ids = [self.b[k] for k in ((cx + i, cz + j) for i in (-1, 0, 1) for j in (-1, 0, 1)) if k in self.b]
        if not ids:
            return np.zeros((0, 2)), np.zeros(0)
        ids = np.concatenate(ids)
        return self.xz[ids], self.val[ids]


def _min_margin(grid, x, z):
    """Smallest (distance to a point - its half width) over the grid's points near (x, z) (inf when none)."""
    pts, hw = grid.near(x, z)
    if not len(pts):
        return math.inf
    return float((np.hypot(pts[:, 0] - x, pts[:, 1] - z) - hw).min())


def slope_deg(ground, x, z, h=1.5):
    gx = (ground(x + h, z) - ground(x - h, z)) / (2 * h)
    gz = (ground(x, z + h) - ground(x, z - h)) / (2 * h)
    return math.degrees(math.atan(math.hypot(gx, gz)))


def generate(roads, nodes=(), others=(), ground=None, avoid=(), location=None, sea=SEA, positions=False):
    """Lamp rows for every road with lamp options.

    roads    [{"name", "line": line_of(...), "props": the road entity's props (options())}], every road of the build (a road without
             lamps still counts as a carriageway the lamps of the others keep off)
    nodes    [{"x", "z", "clear"}]: junction nodes (degree >= 3), `clear` m = no lamp closer (a road's `lamp_junction_clear` replaces it)
    others   [{"xz": (N, 2), "half": (N,) or float}]: carriageways that are not roads of the build (vanilla roads near the lamps)
    ground   ground(x, z) -> height: the water / slope tests (None = no relief tests)
    avoid    [(x, z)] origins of user props: a lamp within BASE_RADIUS of one is dropped
    location name of the lamps' location, or a function (x, z) -> name (a bigger world splits by LOD 12 cell)
    positions report["roads"][name]["at"] = [[x, z], ...] of the kept lamps too (the editor's map dots)
    -> (rows, report): rows are objects_place spec objects ordered by road name, side, arc; report = {"lamps", "dropped": {reason: n},
    "roads": {name: {...}}, "warnings": [...]}."""
    rows, rep = [], {"lamps": 0, "dropped": {}, "roads": {}, "warnings": []}
    carriage = []
    for r in roads:
        carriage.append((r["line"]["xz"], r["line"]["half"]))
    for o in others:
        h = np.broadcast_to(np.asarray(o["half"], float), (len(o["xz"]),))
        carriage.append((np.asarray(o["xz"], float), h))
    grid = Grid(np.vstack([c[0] for c in carriage]) if carriage else np.zeros((0, 2)),
                np.concatenate([c[1] for c in carriage]) if carriage else np.zeros(0), grow=True)
    explicit = max([float(r["props"]["lamp_junction_clear"]) for r in roads
                    if r.get("props") is not None and r["props"].get("lamp_junction_clear") is not None], default=0.0)
    ngrid = (Grid(np.array([[n["x"], n["z"]] for n in nodes]), np.array([n["clear"] for n in nodes]), grow=True, at_least=explicit)
             if nodes else None)
    agrid = Grid(np.array(list(avoid)), np.zeros(len(avoid))) if len(avoid) else None
    kgrid = {}                                          # CELL-m buckets of the lamps kept so far, for the spacing test

    def drop(name, why):
        rep["dropped"][why] = rep["dropped"].get(why, 0) + 1
        rep["roads"][name]["dropped"][why] = rep["roads"][name]["dropped"].get(why, 0) + 1

    for r in sorted((r for r in roads if r.get("props") is not None), key=lambda r: r["name"]):
        name, line, o = r["name"], r["line"], r["props"]
        st = STYLES[o["lamps"]]
        rep["warnings"] += warnings_of(name, o)
        rr = rep["roads"][name] = {"candidates": 0, "lamps": 0, "dropped": {}, "style": o["lamps"]}
        sides = {"both": (1, -1), "left": (1,), "right": (-1,), "alternate": (0,)}[o["lamp_side"]]
        rng = np.random.default_rng((zlib.crc32(name.encode()) ^ (o["lamp_seed"] & 0xFFFFFFFF)) & 0xFFFFFFFF)
        alt_first = 1 if rng.random() < 0.5 else -1
        for side in sides:
            alt = side == 0
            arcs = arcs_of(line["L"], line["closed"], o["lamp_spacing"], alternate=alt)
            if not len(arcs):
                continue
            pos, tan, half, bridge = _at(line, arcs)
            jit = rng.uniform(-o["lamp_yaw_jitter"], o["lamp_yaw_jitter"], len(arcs)) if o["lamp_yaw_jitter"] else np.zeros(len(arcs))
            for k in range(len(arcs)):
                sd = (alt_first if k % 2 == 0 else -alt_first) if alt else side
                nrm = np.array([tan[k, 1], -tan[k, 0]]) * sd              # left normal x side (left = (tz, -tx): travelling +X, left is -Z)
                p = pos[k] + nrm * (half[k] + o["lamp_offset"])
                x, z = float(p[0]), float(p[1])
                rr["candidates"] += 1
                if bridge[k] and not o["lamp_on_bridges"]:
                    drop(name, "bridge")
                    continue
                if _min_margin(grid, x, z) < min(1.5, 0.5 * max(o["lamp_offset"], 0.0)):
                    drop(name, "carriageway")
                    continue
                if ngrid is not None:
                    pts, cl = ngrid.near(x, z)
                    if len(pts):
                        clear = o["lamp_junction_clear"] if o["lamp_junction_clear"] is not None else cl
                        if (np.hypot(pts[:, 0] - x, pts[:, 1] - z) < clear).any():
                            drop(name, "junction")
                            continue
                if ground is not None:
                    if ground(x, z) < sea + SEA_MARGIN:
                        drop(name, "water")
                        continue
                    if slope_deg(ground, x, z) > SLOPE_MAX_DEG:
                        drop(name, "slope")
                        continue
                if agrid is not None:
                    pts, _ = agrid.near(x, z)
                    if len(pts) and (np.hypot(pts[:, 0] - x, pts[:, 1] - z) < BASE_RADIUS).any():
                        drop(name, "prop")
                        continue
                cx_, cz_ = int(math.floor(x / CELL)), int(math.floor(z / CELL))
                close = False
                for i in (-1, 0, 1):
                    for j in (-1, 0, 1):
                        for qx, qz in kgrid.get((cx_ + i, cz_ + j), ()):
                            if math.hypot(qx - x, qz - z) < o["lamp_spacing"] / 3.0:
                                close = True
                if close:
                    drop(name, "spacing")
                    continue
                kgrid.setdefault((cx_, cz_), []).append((x, z))
                yaw = wrap_deg(yaw_toward(st["arm"], (-nrm[0], -nrm[1])) + float(jit[k]))
                row = {"asset": st["asset"], "pos": [round(x, 3), 0, round(z, 3)], "y": "ground", "yaw": round(yaw, 2),
                       "with": "prefab", "cut": False}
                loc = location(x, z) if callable(location) else location
                if loc:
                    row["location"] = loc
                rows.append(row)
                rr["lamps"] += 1
                if positions:
                    rr.setdefault("at", []).append([round(x, 2), round(z, 2)])
    rep["lamps"] = len(rows)
    if len(rows) > MAX_LAMPS_WARN:
        rep["warnings"].append("%d street lights: each is a prefab of 11-13 objects (build time, memory) and has a light; a bigger "
                               "spacing or one side only builds faster" % len(rows))
    return rows, rep
