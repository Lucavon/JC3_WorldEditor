"""E3: the four European G7 capitals of the Europe map (docs/work-plans/europe-map.md §2, §5, decision E11; world-map.md §5 "Capitals").
London, Paris, Berlin and Rome as liberatable cities in their country's province: a settlement (type CITY, counted) with a border of
r = 400 m, 50-80 buildings of the house library in four districts, about ten chaos objects, a restart point. Liberating a capital completes
its country; Western Europe completes with Paris + Berlin (the province / region tasks come from G4's settlement_place).

    python -E -P tools/re/earth_capitals.py build   [--profile europe65] [--force]     # capitals.json + capital_marks.json
    python -E -P tools/re/earth_capitals.py check   [--profile europe65]               # offline checks of capitals.json
    python -E -P tools/re/earth_capitals.py preview [--profile europe65]               # capitals_<city>.png (plans)
    python -E -P tools/re/earth_capitals.py offline [--profile europe65]               # the 4 settlements inside E2's regions through region_place into
                                                                                       #   capitals_build/ (records, chaos, tasks; not installed)
    python -E -P tools/re/earth_capitals.py project <city|all> [--out DIR]             # single-cell test projects (a 4 km window of the Earth cells
                                                                                       #   round the capital, in a free cell of the old map) for the editor
    bash build/e3/build_all.sh paris london berlin rome                                # builds them (logs build/e3/cap_<city>.log)

Output (`build/earth/<profile>/`): `capitals.json` = authored entities (NOT tagged "gen": the user may edit them; `build` refuses to overwrite an
existing file without --force), `capital_marks.json` (`capital_moved`, `capital_site`), `capitals_<city>.png`. Per city one `group` entity at the
site (world x / z, parent the placeholder `$layer`) with children in group-relative coordinates: the `settlement`, the `building`s (library
units), the chaos `prop`s and a `restart_point`. Moving the group moves the whole city (the test projects do exactly that).

Rules (all measured on the generated cells; one game metre is ~100 real metres, so the 400 m border is a 40 km metro area):
  site:   from the real coordinate (earth_proj, 65 km layout) the nearest centre that is itself dry (>= +1 m above sea, outside the water boxes
          and the flat lake beds) and flat, whose 250 m disc is >= 70 % dry and >= 35 % flat (steepest 8 m step <= 8 deg), that lies >= r + 32 m
          inside the country's province (exact, on the E2 polygon) AND where the layout below fits >= 50 buildings. The move is a `capital_moved` mark.
  city:   the record's Center (the mean of the 48 border points + the first 3 repeated: fast travel lands there) is kept free; landmarks (church,
          fountain, chapels, police) round the plaza, then rows of buildings along street lines at a per-city angle, long side to the street, in
          four districts (plaza, old town, modern, residential: palettes of library units per city), filled from the district centres outwards
          until the count; every footprint (+ 1.5 m pad margin) dry, within 1.8 m (landmarks 3.2 m) of height range, clear of the others
          (+ 1.5 m), of the water and inside the border.
  chaos:  ten destructible props (vanilla chaos prefabs: 3 speakers, 3 transformers, a fuel tank, a satellite dish, a generator, a circuit breaker) on flat
          dry ground >= 10 m from any building and >= 40 m from each other; all required.
  restart: a type 6 point on the nearest free flat spot to the Center with ground >= 3.4 m (region_place's 3 m check).
"""
import hashlib
import json
import math
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import earth_data as ed  # noqa: E402
import earth_provinces as ep  # noqa: E402
import earth_vec as ev  # noqa: E402
from earth_proj import PROFILES, PLACES  # noqa: E402

WORKSPACE = ep.WORKSPACE
SEA_Y = 1024.0
LIB = os.path.join(WORKSPACE, "build", "house_lib")
R_BORDER = 400.0                            # settlement border radius (E11)
R_CITY = 335.0                              # buildings' centres lie within this
N_BORDER = 48                               # settlement border points (a point every 52 m: the record's Center is the mean of the points + the first 3 repeated)
SETTLEMENT_TYPE = 2                         # NRevolution::ESettlementType CITY (chaos_types.SETTLEMENT[2]); the PDA icon of a city

names11 = ep.names11


def N(en, fr, de, it, es, ru, pl, ja, pt, ar):
    return names11(en, fr, de, it, es, ru, pl, ja, pt, ar)


CITIES = [
    dict(key="london", iso="GBR", real="London", lonlat=PLACES["London"], seed=11, axis=18.0, count=72, province_region="north",
         names=N("London", "Londres", "London", "Londra", "Londres", "Лондон", "Londyn", "ロンドン", "Londres", "لندن"),
         flavor={"old": ("rural_old", 0.55), "modern": ("modern", 0.25), "res": ("rural_small", 0.2)}),
    dict(key="paris", iso="FRA", real="Paris", lonlat=PLACES["Paris"], seed=23, axis=-12.0, count=76, province_region="west",
         names=N("Paris", "Paris", "Paris", "Parigi", "París", "Париж", "Paryż", "パリ", "Paris", "باريس"),
         flavor={"old": ("rural_tall", 0.6), "modern": ("modern", 0.15), "res": ("rural_small", 0.25)}),
    dict(key="berlin", iso="DEU", real="Berlin", lonlat=PLACES["Berlin"], seed=37, axis=0.0, count=66, province_region="west",
         names=N("Berlin", "Berlin", "Berlin", "Berlino", "Berlín", "Берлин", "Berlin", "ベルリン", "Berlim", "برلين"),
         flavor={"old": ("rural_old", 0.35), "modern": ("modern", 0.45), "res": ("rural_small", 0.2)}),
    dict(key="rome", iso="ITA", real="Rome", lonlat=PLACES["Rome"], seed=41, axis=34.0, count=70, province_region="south",
         names=N("Rome", "Rome", "Rom", "Roma", "Roma", "Рим", "Rzym", "ローマ", "Roma", "روما"),
         flavor={"old": ("rural_tuscan", 0.6), "modern": ("modern", 0.15), "res": ("rural_small", 0.25)}),
]
CITY = {c["key"]: c for c in CITIES}

# house-library units by role (ids of build/house_lib/index.json; a missing id is dropped with a note, so a smaller library still works)
UNITS = {
    "church": ["religious_romanesque_front_a_01_81ff33"],
    "chapel": ["religious_romanesque_sidebuilding_a_01_5c74b2"],
    "fountain": ["urban_tuscan_fountain_a_base_79f917"],
    "police": ["police_police_building_b_65c57e"],
    "rural_small": ["rural_rural_building_c_01_edcfb6", "rural_building_side_f_5e4092", "rural_building_side_a_roof_01_80744e",
                    "rural_building_side_b_3deeb8", "rural_rural_jump_01_a_30_82b4b1"],
    "rural_old": ["rural_rural_core_building_a_05_6130ae", "rural_rural_core_building_d_01_7677f7", "rural_rural_core_building_e_01_8cb308",
                  "rural_rural_core_building_b_01_8c5009", "rural_rural_core_building_a_03_afb322", "rural_building_side_balcony_02_7c8c6f",
                  "rural_building_side_a_roof_01_714b35", "rural_storefront_a_8m_01_3a2ade", "rural_storefront_a_6m_05_8d922a",
                  "rural_storefront_a_8m_02_4bca99"],
    "rural_tall": ["rural_building_side_a_roof_02_fd886c", "rural_building_side_a_roof_02_8154fc", "rural_building_side_a_roof_02_92cd3f",
                   "rural_building_side_a_roof_02_85f5cb", "rural_building_side_a_roof_01_714b35", "rural_building_side_balcony_02_7c8c6f",
                   "rural_rural_core_building_e_01_8cb308"],
    "rural_tuscan": ["rural_chimney_small_03_03a636", "rural_rural_core_building_a_05_6130ae", "rural_rural_core_building_d_01_7677f7",
                     "rural_building_side_balcony_02_7c8c6f", "rural_rural_core_building_b_01_8c5009", "rural_building_side_a_roof_01_714b35",
                     "rural_storefront_a_8m_01_3a2ade", "rural_storefront_a_6m_08_9866b8"],
    "modern": ["modern_modern_residential_a_02_935d6c", "modern_modern_residential_a_03_f32f50", "modern_modern_residential_a_01_c83587",
               "modern_restaurant_a_awning_01_e7e036", "modern_kiosk_b_01_main_9ec174", "modern_kiosk_a_01_main_1034e4"],
    "fuel": ["commercial_gas_station_a_basemain01_338756"],
}
# the vanilla chaos prefabs (each has a vanilla template in a *_chaos location; objects_place accepted every one of these in a trial build with its
# damage controller and reward): type, model, count per city, `with`. NOT the billboards and the statue: their prefabs carry CHavokDestructionObjects
# whose .destc file objects_place does not bundle yet; the first boot of such a city crashed in CConstraint::ConnectConstraint ->
# CHavokDestructionObject::getOriginalRigidBodyId (2026-10-30; the other prefabs have none).
CHAOS_PROPS = [
    ("SPEAKER", "models/jc_environments/structures/military/propaganda/loud_speaker_frame.lod", 3, "prefab"),
    ("TRANSFORMER", "models/jc_environments/structures/military/distribution_transformer_vertical_med/transfomer_vertical_housing.lod", 2, "prefab"),
    ("TRANSFORMER", "models/jc_environments/structures/military/distribution_transformer_horizontal_med/distribution_transformer_horizontal_med_housing.lod", 1, "prefab"),
    ("FUEL_TANK", "models/jc_environments/structures/military/elements/fuel_tank_v_01/fuel_tank_shell.lod", 1, "prefab"),
    ("SATELLITE_DISH", "models/jc_environments/structures/rural/elements/satellite_dish/rural_satellite_dish_medium_01.lod", 1, "prefab"),
    ("GENERATOR", "models/jc_environments/props/military/generator_lg_01/generator_lg_01_frame.lod", 1, "prefab"),
    ("CIRCUIT_BREAKER", "models/jc_environments/structures/military/circuit_breaker/circuit_breaker_main.lod", 1, "prefab"),
]


def default_params():
    return {
        "dry_m": 1.0,                 # footprints and the disc: ground at least this far above sea
        "site_disc_m": 250.0,         # site pre-filter: a disc of this radius round the centre ...
        "levels": ((0.70, 0.35),),    # ... must be dry / steepest-step <= flat_deg on at least this share; the layout decides the rest (>= 50 buildings). 0.35, not 0.40: on the
                                  # v5 terrain Rome's old site has 0.36 and 0.40 would move it 2.1 km (the other three sites are the same at 0.30 .. 0.40)
        "flat_deg": 8.0,
        "search_m": 4500.0,           # candidate centres within this of the real coordinate
        "province_margin_m": 32.0,    # >= r + this inside the province
        "footprint_range_m": 1.8,     # height range under a footprint (+ margin)
        "pad_margin_m": 1.5, "pad_blend_m": 3.0, "pad_clear_m": 6.0,        # the building entities' pad props (dense city: small pads)
        "gap_m": 1.5,                 # between two footprints
        "street_half_m": 6.5,
        "chaos_clear_m": 10.0, "chaos_spacing_m": 40.0,
        "restart_clear_m": 14.0,
    }


# ================================================================================================ context

class Ctx:
    """The inputs: window, cells, water, province loops (E2 regions.json), the house library."""

    def __init__(self, profile="europe65"):
        self.win = PROFILES[profile]
        self.out = ep.out_dir(self.win)
        self.dst = ep.dst_dir(self.win)
        self.cs = ed.CellStore(self.win, self.out)
        with open(os.path.join(self.out, "water.json"), encoding="utf-8") as fh:
            self.boxes = json.load(fh)["boxes"]
        with open(os.path.join(self.out, "marks.json"), encoding="utf-8") as fh:
            self.discs = [(m["centre"][0], m["centre"][1], math.sqrt(m["area_m2"] / math.pi)) for m in json.load(fh)["marks"] if m["kind"] == "lake_high"]
        with open(os.path.join(self.dst, "regions.json"), encoding="utf-8") as fh:
            self.regions = json.load(fh)
        self.provinces = {e["props"]["gen_key"]: e for e in self.regions["entities"] if e["kind"] == "province"}
        with open(os.path.join(LIB, "index.json"), encoding="utf-8") as fh:
            self.lib = {u["id"]: u for u in json.load(fh)["units"]}

    def grid(self, x0, z0, nx, nz, step_m):
        """Heights (m above sea) at x0 + k * step_m, z0 + m * step_m (multiples of 2 m from the window corner)."""
        w = self.win
        i0, j0 = int(round((x0 - w.ox) / w.px_m)), int(round((z0 - w.oz) / w.px_m))
        return self.cs.block(i0, j0, nx, nz, int(round(step_m / w.px_m)))

    def province_loop(self, iso):
        e = self.provinces[iso]
        return np.array([(p[0], p[2]) for p in e["props"]["points"]], np.float64)


def slope_deg(h, step):
    """Steepest 4-neighbour step of a height grid, degrees (NaN heights count as 90)."""
    hh = np.where(np.isnan(h), 1e6, h)
    s = np.zeros_like(hh)
    d = np.abs(hh[:, 1:] - hh[:, :-1])
    s[:, 1:] = np.maximum(s[:, 1:], d)
    s[:, :-1] = np.maximum(s[:, :-1], d)
    d = np.abs(hh[1:, :] - hh[:-1, :])
    s[1:, :] = np.maximum(s[1:, :], d)
    s[:-1, :] = np.maximum(s[:-1, :], d)
    return np.degrees(np.arctan(s / step))


def water_mask(ctx, x0, z0, nx, nz, step_m, margin):
    """Grid cells within `margin` of a water box or on a flat lake bed (`ep.box_mask`, on a grid of any step)."""
    gx = x0 + np.arange(nx) * step_m
    gz = z0 + np.arange(nz) * step_m
    m = np.zeros((nz, nx), bool)
    for b in ctx.boxes:
        cx, cz = b["centre"]
        sx, sz = b["size"]
        if int(round(b.get("yaw", 0))) % 180 == 90:
            sx, sz = sz, sx
        if cx + sx / 2 + margin < gx[0] or cx - sx / 2 - margin > gx[-1] or cz + sz / 2 + margin < gz[0] or cz - sz / 2 - margin > gz[-1]:
            continue
        i0, i1 = np.searchsorted(gx, cx - sx / 2 - margin), np.searchsorted(gx, cx + sx / 2 + margin)
        j0, j1 = np.searchsorted(gz, cz - sz / 2 - margin), np.searchsorted(gz, cz + sz / 2 + margin)
        m[j0:j1, i0:i1] = True
    for x, z, r in ctx.discs:
        r += margin
        if x + r < gx[0] or x - r > gx[-1] or z + r < gz[0] or z - r > gz[-1]:
            continue
        i0, i1 = np.searchsorted(gx, x - r), np.searchsorted(gx, x + r)
        j0, j1 = np.searchsorted(gz, z - r), np.searchsorted(gz, z + r)
        yy, xx = np.meshgrid(gz[j0:j1], gx[i0:i1], indexing="ij")
        m[j0:j1, i0:i1] |= (xx - x) ** 2 + (yy - z) ** 2 <= r * r
    return m


# ================================================================================================ site search

def disc_kernel(r_px):
    n = int(math.ceil(r_px))
    yy, xx = np.mgrid[-n:n + 1, -n:n + 1]
    return ((xx * xx + yy * yy) <= r_px * r_px).astype(np.float64)


def correlate(a, k):
    """Sum of `a` over the (symmetric) disc kernel `k` centred on every pixel (FFT convolution cropped to a's shape; zero outside)."""
    sh = (a.shape[0] + k.shape[0] - 1, a.shape[1] + k.shape[1] - 1)
    f = np.fft.irfft2(np.fft.rfft2(a, sh) * np.fft.rfft2(k, sh), sh)
    r0, c0 = k.shape[0] // 2, k.shape[1] // 2
    return f[r0:r0 + a.shape[0], c0:c0 + a.shape[1]]


def site_candidates(ctx, city, prm):
    """Candidate centres in order of distance from the real coordinate, level by level (strict first, then relaxed): (x, z, level, disc dry share,
    disc flat share, distance m). The pre-filter looks at a 250 m disc (dry and flat), the exact tests (province depth, layout) follow."""
    w = ctx.win
    px = 8.0
    x_real, z_real = (float(v) for v in w.lonlat_to_world(*city["lonlat"]))
    half = prm["search_m"] + R_BORDER + 80.0
    n = int(2 * half / px)
    x0, z0 = round((x_real - half) / px) * px, round((z_real - half) / px) * px
    h = ctx.grid(x0, z0, n, n, px)
    wet = water_mask(ctx, x0, z0, n, n, px, 12.0)
    dry = (h >= prm["dry_m"]) & ~wet
    flat = dry & (slope_deg(h, px) <= prm["flat_deg"])
    k = disc_kernel(prm["site_disc_m"] / px)
    area = k.sum()
    fd, ff = correlate(dry.astype(np.float64), k) / area, correlate(flat.astype(np.float64), k) / area
    xs = x0 + np.arange(n) * px
    zs = z0 + np.arange(n) * px
    gx, gz = np.meshgrid(xs, zs)
    dist = np.hypot(gx - x_real, gz - z_real)
    for level, (dd, ff_min) in enumerate(prm["levels"]):
        ok = (fd >= dd) & (ff >= ff_min) & (dist <= prm["search_m"]) & flat
        idx = np.argwhere(ok)
        order = np.argsort(dist[ok])
        for t in order:
            r, c = idx[t]
            yield float(xs[c]), float(zs[r]), level, float(fd[r, c]), float(ff[r, c]), float(dist[r, c])


def find_site(ctx, city, prm, log=print):
    """The nearest site where the disc is inside the province by r + margin AND the layout fits at least 50 buildings. Returns (site, layout)."""
    w = ctx.win
    x_real, z_real = (float(v) for v in w.lonlat_to_world(*city["lonlat"]))
    loop = ctx.province_loop(city["iso"])
    tried = 0
    last = None
    seen = []
    for x, z, level, fd, ff, d in site_candidates(ctx, city, prm):
        if any(math.hypot(x - sx, z - sz) < 40 for sx, sz in seen[-400:]):        # one try per 40 m
            continue
        seen.append((x, z))
        if not ep.points_in_poly(loop, [x], [z])[0] or float(ep.dist_to_loop_many(loop, [x], [z])[0]) < R_BORDER + prm["province_margin_m"]:
            continue
        tried += 1
        site = {"x": x, "z": z, "level": level, "dry": round(fd, 3), "flat": round(ff, 3), "moved_m": round(d, 1), "real": [x_real, z_real], "tried": tried}
        lay = make_layout(ctx, city, site, prm)
        if lay is not None and "buildings" in lay:
            log("   %-7s real (%8.0f, %8.0f) -> site (%8.0f, %8.0f), moved %5.0f m (level %d, %d candidates tried): %d buildings, %d chaos props" % (
                city["key"], x_real, z_real, x, z, d, level, tried, len(lay["buildings"]), len(lay["chaos"])))
            return site, lay
        last = lay
        if tried > 600:
            break
    raise RuntimeError("no site for %s within %g m (%d tried, last layout %s)" % (city["key"], prm["search_m"], tried, last))



# ================================================================================================ geometry of footprints

def rect_corners(cx, cz, L, W, yaw_deg):
    """Corners (4, 2) of the L x W rectangle (long axis +X of the unit) centred at (cx, cz), turned by the entity yaw (+90 turns +X to -Z)."""
    a = math.radians(yaw_deg)
    d = np.array([math.cos(a), -math.sin(a)])
    n = np.array([math.sin(a), math.cos(a)])
    c = np.array([cx, cz])
    return np.array([c + d * sx * L / 2 + n * sz * W / 2 for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))])


def rects_overlap(a, b):
    """Separating-axis test of two convex quadrilaterals given by their corners (touching counts as overlap)."""
    for poly in (a, b):
        for i in range(4):
            e = poly[(i + 1) % 4] - poly[i]
            ax = np.array([-e[1], e[0]])
            pa, pb = a @ ax, b @ ax
            if pa.max() < pb.min() or pb.max() < pa.min():
                return False
    return True


def rect_samples(cx, cz, L, W, yaw_deg, margin, step=4.0):
    """World sample points (n, 2) over the rectangle grown by `margin` on every side (a grid of about `step` m, edges included)."""
    a = math.radians(yaw_deg)
    d = np.array([math.cos(a), -math.sin(a)])
    n = np.array([math.sin(a), math.cos(a)])
    nu, nv = max(2, int(math.ceil((L + 2 * margin) / step)) + 1), max(2, int(math.ceil((W + 2 * margin) / step)) + 1)
    us = np.linspace(-(L / 2 + margin), L / 2 + margin, nu)
    vs = np.linspace(-(W / 2 + margin), W / 2 + margin, nv)
    uu, vv = np.meshgrid(us, vs)
    return np.stack([cx + uu * d[0] + vv * n[0], cz + uu * d[1] + vv * n[1]], -1).reshape(-1, 2)


class Terrain:
    """A 4 m height grid round the site with the dry / water masks; bilinear sampling and the footprint test."""

    STEP = 4.0

    def __init__(self, ctx, cx, cz, half, prm):
        self.prm = prm
        self.cx, self.cz = cx, cz
        self.x0, self.z0 = round((cx - half) / 8.0) * 8.0, round((cz - half) / 8.0) * 8.0
        self.n = int(2 * half / self.STEP) + 1
        self.h = ctx.grid(self.x0, self.z0, self.n, self.n, self.STEP).astype(np.float64)
        self.wet = water_mask(ctx, self.x0, self.z0, self.n, self.n, self.STEP, 6.0)
        self.slope = slope_deg(self.h, self.STEP)

    def at(self, pts):
        """Heights at world points (n, 2), bilinear (NaN outside the grid)."""
        fx, fz = (pts[:, 0] - self.x0) / self.STEP, (pts[:, 1] - self.z0) / self.STEP
        i0, j0 = np.floor(fx).astype(int), np.floor(fz).astype(int)
        ok = (i0 >= 0) & (j0 >= 0) & (i0 < self.n - 1) & (j0 < self.n - 1)
        i0, j0 = np.clip(i0, 0, self.n - 2), np.clip(j0, 0, self.n - 2)
        tx, tz = fx - i0, fz - j0
        h = self.h
        v = h[j0, i0] * (1 - tx) * (1 - tz) + h[j0, i0 + 1] * tx * (1 - tz) + h[j0 + 1, i0] * (1 - tx) * tz + h[j0 + 1, i0 + 1] * tx * tz
        return np.where(ok, v, np.nan)

    def wet_at(self, pts):
        i = np.clip(np.round((pts[:, 0] - self.x0) / self.STEP).astype(int), 0, self.n - 1)
        j = np.clip(np.round((pts[:, 1] - self.z0) / self.STEP).astype(int), 0, self.n - 1)
        return self.wet[j, i]

    def footprint_ok(self, cx, cz, L, W, yaw, margin, max_range=None):
        pts = rect_samples(cx, cz, L, W, yaw, margin, self.STEP)
        h = self.at(pts)
        if np.isnan(h).any() or (h < self.prm["dry_m"]).any() or self.wet_at(pts).any():
            return False
        return float(h.max() - h.min()) <= (max_range if max_range is not None else self.prm["footprint_range_m"])


# ================================================================================================ the city layout

def unit_dims(ctx, uid):
    u = ctx.lib.get(uid)
    if u is None:
        return None
    x0, z0, x1, z1 = u["footprint"]
    return float(x1 - x0), float(z1 - z0)


def role_units(ctx, role):
    return [(u, unit_dims(ctx, u)) for u in UNITS[role] if unit_dims(ctx, u) is not None]


def district_centres(terr, rng, prm):
    """Plaza at the site centre and three districts at 110-190 m, each at the flattest of 12 bearings (flat dry share of the 55 m disc)."""
    out = [(0.0, 0.0)]
    taken = []
    for dmin, dmax in ((120, 170), (130, 190), (110, 180)):
        best = None
        base = rng.uniform(0, 360)
        for t in range(12):
            ang = math.radians(base + t * 30 + rng.uniform(-8, 8))
            d = rng.uniform(dmin, dmax)
            p = np.array([terr.cx + d * math.cos(ang), terr.cz - d * math.sin(ang)])
            if any(math.hypot(*(p - q)) < 150 for q in taken):
                continue
            ix, iz = int(round((p[0] - terr.x0) / terr.STEP)), int(round((p[1] - terr.z0) / terr.STEP))
            r = int(55 / terr.STEP)
            sub_h = terr.h[iz - r:iz + r + 1, ix - r:ix + r + 1]
            if sub_h.size == 0 or np.isnan(sub_h).any():
                continue
            sub_s = terr.slope[iz - r:iz + r + 1, ix - r:ix + r + 1]
            sub_w = terr.wet[iz - r:iz + r + 1, ix - r:ix + r + 1]
            score = float(((sub_s <= prm["flat_deg"]) & (sub_h >= prm["dry_m"]) & ~sub_w).mean())
            if best is None or score > best[0]:
                best = (score, p)
        if best is None:
            return None
        taken.append(best[1])
        out.append((float(best[1][0] - terr.cx), float(best[1][1] - terr.cz)))
    return out


def make_layout(ctx, city, site, prm):
    """Buildings, chaos props and the restart point of one city, in group-relative metres (x east, z south). Deterministic per city seed.
    Returns None when the terrain gives fewer than 50 buildings."""
    rng = np.random.default_rng(city["seed"])
    cx, cz = site["x"], site["z"]
    terr = Terrain(ctx, cx, cz, R_BORDER + 60.0, prm)
    dcs = district_centres(terr, rng, prm)
    if dcs is None:
        return None
    dabs = [(cx + u, cz + v) for u, v in dcs]
    fl = city["flavor"]
    roles = [fl["old"][0], fl["old"][0], fl["modern"][0], fl["res"][0]]
    rects, notes = [], []

    def place(uid, dims, x, z, yaw, max_range=None):
        L, W = dims
        if math.hypot(x - cx, z - cz) > R_CITY or any(math.hypot(px - cx, pz - cz) > R_BORDER - 12 for px, pz in rect_corners(x, z, L, W, yaw)):
            return False
        if not terr.footprint_ok(x, z, L, W, yaw, prm["pad_margin_m"], max_range):
            return False
        cor = rect_corners(x, z, L + 2 * prm["gap_m"], W + 2 * prm["gap_m"], yaw)
        for r in rects:
            if math.hypot(x - r["x"], z - r["z"]) < (math.hypot(L, W) + math.hypot(r["L"], r["W"])) / 2 + 6 and rects_overlap(cor, r["_c"]):
                return False
        rects.append({"unit": uid, "x": x, "z": z, "yaw": yaw, "L": L, "W": W, "_c": cor})
        return True

    bx, bz = border_bias()
    pc = (cx + bx, cz + bz)                                                  # the settlement record's Center: keep it free (fast travel lands there)
    rects.append({"unit": None, "x": pc[0], "z": pc[1], "yaw": 0.0, "L": 22.0, "W": 22.0, "_c": rect_corners(pc[0], pc[1], 22.0, 22.0, 0.0)})
    a0 = city["axis"]
    ad = math.radians(a0)
    dax, daz = math.cos(ad), -math.sin(ad)
    nax, naz = math.sin(ad), math.cos(ad)
    # landmarks round the plaza: church, fountain, chapel, police, chapel (several offsets, 2.6 m of height range allowed)
    for role, du, dv in (("church", 0, -38), ("fountain", 0, 8), ("chapel", 30, -52), ("police", 62, 28), ("chapel", -34, 38)):
        us = role_units(ctx, role)
        if not us:
            notes.append("no unit for " + role)
            continue
        uid, dims = us[0]
        done = False
        offs = [(0, 0)] + [(r * math.cos(math.radians(a)), r * math.sin(math.radians(a))) for r in (14, 28, 42, 56, 72, 90, 110) for a in range(0, 360, 30)]
        for off in offs:                                                     # the spot itself, then rings round it (flat ground is scarce near a river)
            for turn in (0, 90):
                px, pz = cx + dax * (du + off[0]) + nax * (dv + off[1]), cz + daz * (du + off[0]) + naz * (dv + off[1])
                if place(uid, dims, px, pz, a0 + turn, max_range=3.2):
                    done = True
                    break
            if done:
                break
        if not done:
            notes.append("landmark %s not placed" % role)
    # rows along the streets: slots in the palette of the nearest district, filled from the district centres outwards
    slots = []
    for kind, spacing in (("par", 44.0), ("cross", 92.0)):
        ang = a0 + (0 if kind == "par" else 90)
        a = math.radians(ang)
        dx, dz = math.cos(a), -math.sin(a)
        nx_, nz_ = math.sin(a), math.cos(a)
        for k in range(-9, 10):
            if abs(k * spacing) > R_CITY:
                continue
            for side in (1, -1):
                bx, bz = cx + nx_ * k * spacing, cz + nz_ * k * spacing
                t = -R_CITY + rng.uniform(0, 12)
                while t < R_CITY:
                    px, pz = bx + dx * t, bz + dz * t
                    dists = [math.hypot(px - ddx, pz - ddz) for ddx, ddz in dabs]
                    di = int(np.argmin(dists))
                    pool = role_units(ctx, roles[di])
                    if not pool:
                        t += 12
                        continue
                    uid, (L, W) = pool[int(rng.integers(len(pool)))]
                    off = prm["street_half_m"] + W / 2 + 1.0
                    slots.append({"score": dists[di] + rng.uniform(0, 28), "uid": uid, "dims": (L, W),
                                  "x": px + dx * L / 2 + nx_ * side * off, "z": pz + dz * L / 2 + nz_ * side * off,
                                  "yaw": ang + (180 if side > 0 else 0)})
                    t += L + rng.uniform(1.0, 3.5)
    slots.sort(key=lambda s: s["score"])
    for s in slots:
        if len(rects) >= city["count"]:
            break
        place(s["uid"], s["dims"], s["x"], s["z"], s["yaw"])
    fuel = role_units(ctx, "fuel")
    if fuel and len(rects) >= 50:
        for ang in range(0, 360, 40):
            a = math.radians(ang)
            if place(fuel[0][0], fuel[0][1], dabs[2][0] + 45 * math.cos(a), dabs[2][1] - 45 * math.sin(a), a0, max_range=2.2):
                break
    if len(rects) < 50:
        return {"failed": len(rects), "slots": len(slots), "notes": notes}
    rects[:] = [r for r in rects if r["unit"] is not None]
    for r in rects:
        r["_wx"], r["_wz"] = r["x"], r["z"]
    chaos = place_chaos(terr, rects, cx, cz, dcs, rng, prm)
    rp = restart_spot(terr, rects, pc[0], pc[1], prm)
    for r in rects:
        r["x"], r["z"] = round(r["x"] - cx, 2), round(r["z"] - cz, 2)
        r.pop("_c", None)
        r.pop("_wx", None)
        r.pop("_wz", None)
        r["yaw"] = round(((r["yaw"] + 180) % 360) - 180, 1)
    return {"buildings": rects, "chaos": chaos, "restart": rp, "center": [round(pc[0] - cx, 2), round(pc[1] - cz, 2)], "districts": [[round(u, 1), round(v, 1)] for u, v in dcs], "notes": notes,
            "slots": len(slots)}


def _dist_to_quad(p, c):
    inside = True
    best = 1e9
    for i in range(4):
        a, b = c[i], c[(i + 1) % 4]
        e = b - a
        t = max(0.0, min(1.0, float((p - a) @ e / (e @ e))))
        best = min(best, float(np.hypot(*(p - a - t * e))))
        if (e[0] * (p[1] - a[1]) - e[1] * (p[0] - a[0])) < 0:
            inside = False
    return 0.0 if inside else best


def clear_of_rects(rects, x, z, dist):
    """True when the world point (x, z) is at least `dist` m from every footprint rectangle (rects carry _wx / _wz / _c)."""
    for r in rects:
        if math.hypot(x - r["_wx"], z - r["_wz"]) > math.hypot(r["L"], r["W"]) / 2 + dist + 4:
            continue
        if _dist_to_quad(np.array([x, z]), r["_c"]) < dist:
            return False
    return True


def flat_spot(terr, x, z, half, rng_limit, min_ground=None):
    pts = np.array([[x + dx, z + dz] for dx in (-half, 0, half) for dz in (-half, 0, half)])
    h = terr.at(pts)
    lo = terr.prm["dry_m"] if min_ground is None else min_ground
    return not (np.isnan(h).any() or (h < lo).any() or terr.wet_at(pts).any() or float(h.max() - h.min()) > rng_limit)


# Horizontal reach (m) of the whole vanilla chaos object objects_place builds for a chaos prop ("with": "chaos", ui-r3 R3-k survey in
# build/reports/ui-r3.md: "across" / 2, rounded up) for the types with a wide object: it needs flat dry ground and free room over its whole disc.
CHAOS_REACH = {"FUEL_TANK": 6.5, "GENERATOR": 12.0, "CIRCUIT_BREAKER": 16.0}
CHAOS_REACH_MARGIN_M = 2.0          # clear of every building: reach + this (at least chaos_clear_m)
CHAOS_DISC_RANGE_M = 3.0            # height range allowed over the disc


def flat_disc(terr, x, z, reach, range_limit):
    """True when the ground over the disc of radius `reach` round (x, z) is dry and within `range_limit` m of height."""
    pts = np.array([[x + r * math.cos(a), z + r * math.sin(a)] for r in np.linspace(0, reach, 4) for a in np.linspace(0, 2 * math.pi, 12, endpoint=False)])
    h = terr.at(pts)
    return not (np.isnan(h).any() or (h < terr.prm["dry_m"]).any() or terr.wet_at(pts).any() or float(h.max() - h.min()) > range_limit)


def place_chaos(terr, rects, cx, cz, dcs, rng, prm):
    """Ten chaos props on flat dry ground >= chaos_clear_m from every building: two by the plaza, two at each district, two on the outskirts."""
    targets = [(cx + 60 * math.cos(math.radians(a)), cz - 60 * math.sin(math.radians(a))) for a in (150, 330)]
    for u, v in dcs[1:]:
        for a in (rng.uniform(0, 180), rng.uniform(180, 360)):
            targets.append((cx + u + 38 * math.cos(math.radians(a)), cz + v - 38 * math.sin(math.radians(a))))
    a = rng.uniform(0, 360)
    targets += [(cx + 270 * math.cos(math.radians(a + k)), cz - 270 * math.sin(math.radians(a + k))) for k in (0, 180)]
    kinds = []
    for typ, model, k, wth in CHAOS_PROPS:
        kinds += [(typ, model, wth)] * k
    chosen, got = [], []
    for (tx, tz), kind in zip(targets, kinds):
        reach = CHAOS_REACH.get(kind[0], 0.0)
        best = None
        for rad in range(0, 330 if reach else 170, 6):                   # a wide object may have to look further for its flat disc
            for ang in range(0, 360, 20 if rad else 360):
                x, z = tx + rad * math.cos(math.radians(ang)), tz - rad * math.sin(math.radians(ang))
                if math.hypot(x - cx, z - cz) > R_CITY - 15:
                    continue
                if any(math.hypot(x - c[0], z - c[1]) < prm["chaos_spacing_m"] for c in chosen):
                    continue
                if (flat_spot(terr, x, z, 4.0, 0.9) and clear_of_rects(rects, x, z, max(prm["chaos_clear_m"], reach + CHAOS_REACH_MARGIN_M))
                        and (not reach or flat_disc(terr, x, z, reach, CHAOS_DISC_RANGE_M))):
                    best = (x, z)
                    break
            if best:
                break
        if best is not None:
            chosen.append(best)
            got.append(kind)
    return [{"type": typ, "asset": model, "with": wth, "x": round(x - cx, 1), "z": round(z - cz, 1), "yaw": round(float(rng.uniform(-180, 180)), 1)}
            for (x, z), (typ, model, wth) in zip(chosen, got)]


def restart_spot(terr, rects, px, pz, prm):
    """The free flat dry spot nearest (px, pz) (>= restart_clear_m from every footprint, ground >= 3.4 m for region_place's 3 m check), as
    group-relative metres and the compass yaw towards the point (px, pz)."""
    for rad in range(10, 330, 6):
        for ang in range(0, 360, 20):
            x, z = px + rad * math.cos(math.radians(ang)), pz - rad * math.sin(math.radians(ang))
            if flat_spot(terr, x, z, 3.0, 0.6, min_ground=3.4) and clear_of_rects(rects, x, z, prm["restart_clear_m"]):
                return {"x": round(x - terr.cx, 1), "z": round(z - terr.cz, 1), "yaw": round(math.degrees(math.atan2(px - x, -(pz - z))) % 360, 1)}
    return None


# ================================================================================================ entities, marks, build

def sid(*parts):
    return "ent_" + hashlib.sha1(("capitals/" + "/".join(str(p) for p in parts)).encode("utf-8")).hexdigest()[:12]


def circle_points(radius, n=N_BORDER):
    return [[round(radius * math.cos(2 * math.pi * k / n), 2), 0.0, round(radius * math.sin(2 * math.pi * k / n), 2)] for k in range(n)]


def border_bias(radius=R_BORDER, n=N_BORDER):
    """Where the record's Center (the mean of the listed border points, the first three repeated at the end) lies relative to the polygon's own
    centre: fast travel and the PDA label use it, so the layout keeps that spot free."""
    pts = circle_points(radius, n)
    pts = pts + pts[:3]
    return (round(sum(p[0] for p in pts) / len(pts), 2), round(sum(p[2] for p in pts) / len(pts), 2))


def city_entities(city, site, lay, ctx):
    """The authored entities of one city: group at the site, children in group-relative metres."""
    key = city["key"]
    gid = sid(key, "group")
    ents = [{"id": gid, "kind": "group", "name": key, "parent": "$layer", "pos": [round(site["x"], 2), 0, round(site["z"], 2)], "yaw": 0, "props": {}}]
    ents.append({"id": sid(key, "settlement"), "kind": "settlement", "name": "City_" + city["names"]["en"].replace(" ", ""), "parent": gid,
                 "pos": [0, 0, 0], "yaw": 0,
                 "props": {"label": city["names"]["en"], "names": city["names"], "type": SETTLEMENT_TYPE, "counted": True,
                           "points": circle_points(R_BORDER), "province": city["iso"]}})
    for i, b in enumerate(lay["buildings"], 1):
        ents.append({"id": sid(key, "building", i), "kind": "building", "name": "%s_b%02d" % (key, i), "parent": gid, "pos": [b["x"], 0, b["z"]], "yaw": b["yaw"],
                     "props": {"unit": b["unit"], "margin": 1.5, "blend": 3, "clear": 6}})
    for i, c in enumerate(lay["chaos"], 1):
        ents.append({"id": sid(key, "chaos", i), "kind": "prop", "name": "%s_chaos_%s_%d" % (key, c["type"].lower(), i), "parent": gid, "pos": [c["x"], 0, c["z"]],
                     "yaw": c["yaw"], "props": {"asset": c["asset"], "ground": True, "with": c["with"], "chaos": {"type": c["type"], "required": True}}})
    rp = lay.get("restart")
    if rp:
        yaw = -rp["yaw"] if rp["yaw"] <= 180 else 360.0 - rp["yaw"]              # entity yaw = -compass
        ents.append({"id": sid(key, "restart"), "kind": "restart_point", "name": "rp_" + key, "parent": gid, "pos": [rp["x"], 0.3, rp["z"]], "yaw": round(yaw, 1),
                     "props": {"ground": True, "type": 6}})
    return ents


def build(profile="europe65", force=False, log=print):
    ctx = Ctx(profile)
    prm = default_params()
    path = os.path.join(ctx.dst, "capitals.json")
    if os.path.exists(path) and not force:
        raise SystemExit("%s exists: it is authored (the user may have edited it). Use --force to regenerate it." % path)
    t0 = time.time()
    ents, cities, marks = [], [], []
    for city in CITIES:
        site, lay = find_site(ctx, city, prm, log)
        ents += city_entities(city, site, lay, ctx)
        prov = ctx.provinces[city["iso"]]
        lon, lat = ctx.win.world_to_lonlat(site["x"], site["z"])
        cities.append({"key": city["key"], "name": city["names"]["en"], "iso": city["iso"], "province": prov["name"], "province_id": prov["id"],
                       "real": [round(site["real"][0], 1), round(site["real"][1], 1)], "site": [site["x"], site["z"]], "lonlat": [round(float(lon), 4), round(float(lat), 4)],
                       "moved_m": site["moved_m"], "radius_m": R_BORDER, "buildings": len(lay["buildings"]), "chaos": len(lay["chaos"]),
                       "districts": lay["districts"], "restart": lay.get("restart"), "notes": lay["notes"], "disc_dry": site["dry"], "disc_flat": site["flat"],
                       "candidates_tried": site["tried"]})
        marks.append({"kind": "capital_moved", "name": city["names"]["en"], "from": [round(site["real"][0], 1), round(site["real"][1], 1)], "to": [site["x"], site["z"]],
                      "distance_m": site["moved_m"], "real_km": round(site["moved_m"] / float(ctx.win.game_m_per_real_km(lat)), 1),
                      "why": "the nearest spot with a dry, flat 250 m disc and room for >= 50 buildings (the real coordinate is on the river bank / channel)"})
        for n in lay["notes"]:
            marks.append({"kind": "capital_site", "name": city["names"]["en"], "note": n})
    head = {"format": "jc3proj-entities", "schema": 1, "authored": True, "profile": ctx.win.name, "window": ctx.win.to_dict(), "frame": "world", "layer_parent": "$layer",
            "note": "E3: the four European G7 capitals. One group per city at the site (world x / z, parent the placeholder $layer); children in group-relative metres: the "
                    "counted settlement (type CITY, r = 400 m), building entities (house-library units), chaos props (vanilla chaos prefabs, all required) and a type 6 restart "
                    "point. Authored, not generated: edit freely; `earth_capitals.py build --force` regenerates and overwrites. `props.names` (11 languages) and "
                    "`props.province` are for the importer.",
            "params": {k: (list(v) if isinstance(v, tuple) else v) for k, v in prm.items()}, "cities": cities,
            "counts": {"cities": len(cities), "buildings": sum(c["buildings"] for c in cities), "chaos": sum(c["chaos"] for c in cities)}}
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("{" + ",\n".join('"%s":%s' % (k, json.dumps(v, ensure_ascii=False, separators=(",", ":"))) for k, v in head.items()) + ',\n"entities":[\n')
        fh.write(",\n".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in ents))
        fh.write("\n]}\n")
    with open(os.path.join(ctx.dst, "capital_marks.json"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"window": ctx.win.to_dict(), "kinds": {"capital_moved": len(cities), "capital_site": len(marks) - len(cities)}, "marks": marks},
                            ensure_ascii=False, indent=1) + "\n")
    log("capitals.json: %d cities, %d buildings, %d chaos props, %d entities (%.1f s)" % (len(cities), head["counts"]["buildings"], head["counts"]["chaos"], len(ents),
                                                                                       time.time() - t0))
    return head


def load(profile="europe65"):
    win = PROFILES[profile]
    with open(os.path.join(ep.dst_dir(win), "capitals.json"), encoding="utf-8") as fh:
        return json.load(fh)


# ================================================================================================ checks

def check(profile="europe65", log=print):
    """Offline checks of capitals.json (what the editor build and settlement_place re-check, plus the layout's own rules)."""
    ctx = Ctx(profile)
    doc = load(profile)
    prm = default_params()
    ents = doc["entities"]
    errs, warns = [], []
    ids = [e["id"] for e in ents]
    names = [e["name"] for e in ents]
    if len(set(ids)) != len(ids):
        errs.append("duplicate entity ids")
    if len(set(names)) != len(names):
        errs.append("duplicate entity names")
    if any("gen" in e for e in ents):
        errs.append("an authored entity carries a gen tag")
    import settlement_place as sp
    import region_place as rp0
    res = {"cities": {}}
    for city in doc["cities"]:
        key = city["key"]
        kids = [e for e in ents if e.get("parent") == sid(key, "group")]
        grp = next(e for e in ents if e["id"] == sid(key, "group"))
        gx, gz = grp["pos"][0], grp["pos"][2]
        st = next(e for e in kids if e["kind"] == "settlement")
        bl = [e for e in kids if e["kind"] == "building"]
        ch = [e for e in kids if e["kind"] == "prop"]
        rps = [e for e in kids if e["kind"] == "restart_point"]
        loop = [(gx + p[0], gz + p[2]) for p in st["props"]["points"]]
        r = {"buildings": len(bl), "chaos": len(ch), "restart_points": len(rps)}
        if not 50 <= len(bl) <= 80:
            errs.append("%s: %d buildings (50-80)" % (key, len(bl)))
        if not 1 <= len(ch) <= 60:
            errs.append("%s: %d chaos props (1-60)" % (key, len(ch)))
        if len(ch) < 10:
            warns.append("%s: only %d of 10 chaos props found a spot" % (key, len(ch)))
        if max(math.dist(loop[i], loop[i - 1]) for i in range(len(loop))) > 256:
            errs.append("%s: settlement border step > 256 m" % key)
        # settlement centre in the right province by the engine's test, and in no other
        pe = ctx.provinces[city["iso"]]
        ploop = [(p[0], p[2]) for p in pe["props"]["points"]]
        pts = ploop + ploop[:3]
        c = pe["props"]["center"]
        r2 = max((x - c[0]) ** 2 + (z - c[1]) ** 2 for x, z in pts)
        cw = int(ep.poly_area(np.asarray(ploop)) > 0)
        lp3 = loop + loop[:3]
        mc = (sum(p[0] for p in lp3) / len(lp3), sum(p[1] for p in lp3) / len(lp3))          # the record's Center (the exporter's rule)
        if not sp.engine_inside(ploop, cw, (c[0], 1024.0, c[1]), r2, mc[0], mc[1]):
            errs.append("%s: the settlement centre is not inside %s by the engine model" % (key, city["province"]))
        depth = float(ep.dist_to_loop_many(np.asarray(ploop), [mc[0]], [mc[1]])[0])
        r["province_depth_m"] = round(depth, 0)
        if depth < R_BORDER + prm["province_margin_m"]:
            errs.append("%s: the disc is only %.0f m inside the province (need %.0f)" % (key, depth, R_BORDER + prm["province_margin_m"]))
        # buildings: unit exists, corners inside the border, no overlaps, dry and in range
        terr = Terrain(ctx, mc[0], mc[1], R_BORDER + 60.0, prm)
        quads = []
        for b in bl:
            d = ctx.lib.get(b["props"]["unit"])
            if d is None:
                errs.append("%s: unit %s is not in the house library" % (b["name"], b["props"]["unit"]))
                continue
            L, W = unit_dims(ctx, b["props"]["unit"])
            x, z = gx + b["pos"][0], gz + b["pos"][2]
            q = rect_corners(x, z, L, W, b["yaw"])
            quads.append((b["name"], q))
            if not all(ep.points_in_poly(np.asarray(loop), [px], [pz])[0] for px, pz in q):
                errs.append("%s: a corner is outside the settlement border" % b["name"])
            if not terr.footprint_ok(x, z, L, W, b["yaw"], prm["pad_margin_m"], 3.3):
                errs.append("%s: its pad is wet, below %.1f m or %.1f m of height range" % (b["name"], prm["dry_m"], 3.3))
        for i in range(len(quads)):
            for j in range(i):
                if rects_overlap(quads[i][1], quads[j][1]):
                    errs.append("buildings %s and %s overlap" % (quads[i][0], quads[j][0]))
        for c_ in ch:
            x, z = gx + c_["pos"][0], gz + c_["pos"][2]
            if not ep.points_in_poly(np.asarray(loop), [x], [z])[0]:
                errs.append("%s: outside the settlement border" % c_["name"])
            if any(_dist_to_quad(np.array([x, z]), q) < prm["chaos_clear_m"] - 0.1 for _, q in quads):
                errs.append("%s: closer than %g m to a building" % (c_["name"], prm["chaos_clear_m"]))
            hh = float(terr.at(np.array([[x, z]]))[0])
            if not hh >= prm["dry_m"]:
                errs.append("%s: ground %.1f m is not dry" % (c_["name"], hh))
            reach = CHAOS_REACH.get(c_["props"]["chaos"]["type"], 0.0)
            if reach and not flat_disc(terr, x, z, reach, CHAOS_DISC_RANGE_M):
                errs.append("%s: its %g m disc is not dry and within %g m of height" % (c_["name"], reach, CHAOS_DISC_RANGE_M))
            if reach and any(_dist_to_quad(np.array([x, z]), q) < reach + 1.0 for _, q in quads):
                errs.append("%s: closer than its %g m reach to a building" % (c_["name"], reach))
        for e in rps:
            x, z = gx + e["pos"][0], gz + e["pos"][2]
            hh = float(terr.at(np.array([[x, z]]))[0])
            r["restart_ground_m"] = round(hh, 1)
            if hh < 3.0 + 0.2:
                errs.append("%s: ground %.1f m is under the 3 m the restart point check needs" % (e["name"], hh))
            if not ep.points_in_poly(np.asarray(ploop), [x], [z])[0] or float(ep.dist_to_loop_many(np.asarray(ploop), [x], [z])[0]) < 32:
                errs.append("%s: not 32 m inside its province" % e["name"])
        if not rps:
            warns.append("%s: no restart point (no flat dry ground >= 3.4 m)" % key)
        res["cities"][key] = r
        log("   %-7s %d buildings, %d chaos props, restart %s, province depth %.0f m" % (key, len(bl), len(ch), "yes" if rps else "no", depth))
    res["errors"], res["warnings"], res["ok"] = errs, warns, not errs
    os.makedirs(os.path.join(ctx.dst, "capitals_work"), exist_ok=True)
    with open(os.path.join(ctx.dst, "capitals_work", "checks.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(res, fh, indent=1)
    for w_ in warns:
        log("WARNING:", w_)
    for e_ in errs:
        log("ERROR:", e_)
    log("CHECK %s: %d errors, %d warnings" % ("OK" if not errs else "FAILED", len(errs), len(warns)))
    return res


# ================================================================================================ preview

PALETTE = {"church": (200, 150, 60), "fountain": (90, 170, 220), "police": (70, 90, 200), "chapel": (200, 150, 60), "fuel": (210, 90, 60)}


def preview(profile="europe65", log=print):
    from PIL import Image, ImageDraw
    ctx = Ctx(profile)
    doc = load(profile)
    prm = default_params()
    ents = doc["entities"]
    out = []
    for city in doc["cities"]:
        key = city["key"]
        gid = sid(key, "group")
        grp = next(e for e in ents if e["id"] == gid)
        gx, gz = grp["pos"][0], grp["pos"][2]
        half = 470.0
        terr = Terrain(ctx, gx, gz, half, prm)
        S = 2
        n = int(2 * half / terr.STEP) * S
        h = np.kron(terr.h, np.ones((S, S)))[:n, :n]
        gy, gx_ = np.gradient(np.where(np.isnan(h), 0, h), terr.STEP / S)
        shade = np.clip(0.5 + 0.9 * (gx_ * 0.6 + gy * 0.8), 0.0, 1.0)
        img = np.stack([shade * 150 + 40] * 3, -1).astype(np.uint8)
        wet = np.kron(terr.wet, np.ones((S, S), bool))[:n, :n] | (h < prm["dry_m"])
        img[wet] = (40, 80, 140)
        im = Image.fromarray(img, "RGB")
        dr = ImageDraw.Draw(im)
        sc = n / (2 * half)

        def px(x, z):
            return ((x - (gx - half)) * sc, (z - (gz - half)) * sc)
        rc = [px(gx + R_BORDER * math.cos(a / 40 * 2 * math.pi), gz + R_BORDER * math.sin(a / 40 * 2 * math.pi)) for a in range(41)]
        dr.line(rc, fill=(255, 255, 255), width=2)
        for e in (e for e in ents if e.get("parent") == gid):
            x, z = gx + e["pos"][0], gz + e["pos"][2]
            if e["kind"] == "building":
                L, W = unit_dims(ctx, e["props"]["unit"])
                role = next((r for r, us in UNITS.items() if e["props"]["unit"] in us and r in PALETTE), None)
                col = PALETTE.get(role, (120, 190, 110))
                dr.polygon([px(*c) for c in rect_corners(x, z, L, W, e["yaw"])], fill=col, outline=(20, 20, 20))
            elif e["kind"] == "prop":
                p = px(x, z)
                dr.ellipse((p[0] - 6, p[1] - 6, p[0] + 6, p[1] + 6), fill=(230, 40, 40), outline=(255, 255, 255))
            elif e["kind"] == "restart_point":
                p = px(x, z)
                dr.rectangle((p[0] - 5, p[1] - 5, p[0] + 5, p[1] + 5), fill=(255, 240, 0), outline=(0, 0, 0))
        dr.rectangle((0, 0, 900, 20), fill=(0, 0, 0))
        dr.text((6, 4), "%s: %d buildings, %d chaos props (red), restart (yellow), border r = %g m; site %.0f m from the real coordinate; %.1f m/px" % (
            city["name"], city["buildings"], city["chaos"], R_BORDER, city["moved_m"], 1 / sc), fill=(255, 255, 255))
        p = os.path.join(ctx.dst, "capitals_%s.png" % key)
        im.save(p)
        out.append(p)
    log("   previews: " + ", ".join(os.path.basename(p) for p in out))
    return out




# ================================================================================================ single-cell test projects

CAP_ORIGINS = {"london": (-16384, -8192), "paris": (-16384, -4096), "berlin": (-12288, -8192), "rome": (-12288, -4096)}
# cells of the old 32 km map outside every vanilla region and province (checked with the engine model), next to each other, away from hm_island (12_01_05)
TERRAIN_DIALS = {"mesh": "adaptive", "directions": "slope", "lod10_materials": True, "beach": "coast", "beach_reach": 24.0, "edge_fade": 500}


def project(key, out_root=None, profile="europe65", log=print):
    """A one-layer test project (build/e3/projects/cap_<key>.jc3proj): a 4,096 m window of the Earth cells centred on the capital as the layer's
    heightmap (through earth_layer: builder orientation), a region + province round it, and the city's entities moved into the layer frame."""
    sys.path.insert(0, os.path.join(WORKSPACE, "tools", "editor"))
    import jc3proj as jp
    import earth_layer as el
    ctx = Ctx(profile)
    doc = load(profile)
    city = next(c for c in doc["cities"] if c["key"] == key)
    ents = doc["entities"]
    out_root = out_root or os.path.join(WORKSPACE, "build", "e3", "projects")
    name = "cap_" + key
    pdir = os.path.join(out_root, name + ".jc3proj")
    if os.path.isdir(pdir):
        import shutil
        shutil.rmtree(pdir)
    ldir = os.path.join(pdir, "layers", "island")
    os.makedirs(ldir)
    w = ctx.win
    sx, sz = city["site"]
    i0, j0 = int(round((sx - 2048 - w.ox) / w.px_m)), int(round((sz - 2048 - w.oz) / w.px_m))
    h = ctx.cs.block(i0, j0, 2049, 2049, 1)
    if np.isnan(h).any():
        raise RuntimeError("the cells do not cover the window round %s" % key)
    np.save(os.path.join(ldir, "heightmap.npy"), el.to_builder(h.astype(np.float32)))
    wx0, wz0 = w.ox + i0 * w.px_m, w.oz + j0 * w.px_m                       # world position of the window's north-west corner
    ox, oz = CAP_ORIGINS[key]
    lid = sid(key, "layer").replace("ent_", "lyr_")
    regid = sid(key, "region")
    layer = {"id": lid, "kind": "island", "name": "E3 %s: %s and its 4 km" % (key, city["name"]), "origin": [ox, oz], "enabled": True, "entities": "entities.json",
             "terrain": dict({"heightmap": "heightmap.npy", "bake_res": 2049, "passes": [{"lods": [9], "grid": 24}, {"lods": [10, 11, 12], "grid": 16}]}, **TERRAIN_DIALS),
             "locations": {"folder": "locations/world_locations/jc3mod_%s/" % name, "props": "island_props", "statics": "island_statics", "roads": "island_roads"},
             "landmarks": {"tag": "v1", "mode": "toc"}, "pda": {"curves": True}}
    proj = {"format": "jc3proj", "schema": 1, "name": name, "layers": ["island"],
            "build": {"out": "build/e3/" + name, "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"}}
    out_ents = [{"id": regid, "kind": "region", "name": "Region_Cap_" + key.capitalize(), "parent": lid, "pos": [0, 0, 0], "yaw": 0,
                 "props": {"label": city["name"] + " test region", "province": "Province_Cap_" + key.capitalize(), "province_label": city["name"] + " test province"}}]
    gid = sid(key, "group")
    for e in ents:
        if e["id"] != gid and e.get("parent") != gid:
            continue
        e = json.loads(json.dumps(e))
        if e["id"] == gid:
            e["parent"] = lid
            e["pos"] = [round(sx - wx0, 2), 0, round(sz - wz0, 2)]               # the city's place in the layer frame (layer origin = the window's north-west corner)
        elif e["kind"] == "settlement":
            e["props"].pop("province", None)
        out_ents.append(e)
    for fn, obj in (("project.json", proj), (os.path.join("layers", "island", "layer.json"), layer),
                    (os.path.join("layers", "island", "entities.json"), {"entities": out_ents})):
        with open(os.path.join(pdir, fn), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(jp.dumps(obj) + "\n")
    log("%s: window NW corner world (%.0f, %.0f) -> layer origin (%d, %d), city at layer (%.0f, %.0f), %d entities" % (
        name, wx0, wz0, ox, oz, sx - wx0, sz - wz0, len(out_ents)))
    return pdir


def project_main(argv, prof):
    keys = [c["key"] for c in CITIES] if not argv or argv[0] == "all" else [argv[0]]
    out = argv[argv.index("--out") + 1] if "--out" in argv else None
    for k in keys:
        project(k, out, prof)


# ================================================================================================ the Europe records offline

def offline(profile="europe65", log=print):
    """The four settlements inside the real Europe regions (E2's regions.json), through region_place + settlement_place into capitals_build/ (not
    installed): the settlement record, its 10 ChaosInfo, the CSettlement object, the profile tasks (settlement / province / region), per-language
    names. Chaos rows are synthesised from the entities (the editor takes them from objects_place's sidecar). The vanilla-clash check is switched
    off here: the old map's regions still lie over core Europe until the blank world (W0c) removes them."""
    import copy
    import io
    import contextlib
    import chaos_types
    import region_place as rp
    import settlement_place as sp
    from asset_catalog import hashlittle as H
    ctx = Ctx(profile)
    doc = load(profile)
    ns = ep.NS[profile]
    spec, _ = ep.to_specs(ctx.regions, ns)
    ents = doc["entities"]
    sets, chaos, cities_xz = [], [], []
    for city in doc["cities"]:
        grp = next(e for e in ents if e["id"] == sid(city["key"], "group"))
        cities_xz.append((grp["pos"][0], grp["pos"][2]))
        gx, gz = grp["pos"][0], grp["pos"][2]
        st = next(e for e in ents if e["kind"] == "settlement" and e["parent"] == grp["id"])
        sets.append({"name": "%s_%s" % (ns, st["name"]), "label": st["props"]["label"], "names": [st["props"]["names"][l] for l in ep.LANGS],
                     "id_tag": "%s/%s/settlement" % (ns, st["id"]), "type": st["props"]["type"], "counted": st["props"]["counted"],
                     "border": [[gx + p[0], gz + p[2]] for p in st["props"]["points"]]})
        for i, e in enumerate(x for x in ents if x["kind"] == "prop" and x["parent"] == grp["id"]):
            x_, z_ = gx + e["pos"][0], gz + e["pos"][2]
            idx, text, sid_, pts = chaos_types.chaos_entry(e["props"]["chaos"]["type"])
            chaos.append({"id": "%08X:%d" % (H(e["name"].encode()), i), "record_id": (H(e["name"].encode()) << 16) & 0xFFFFFFFFFFFF0000, "pos": [x_, SEA_Y + float(ctx.cs.sample(x_, z_)), z_],
                          "type": idx, "type_name": e["props"]["chaos"]["type"], "name": text, "string_id": sid_, "amount": pts, "required": True, "lights": [],
                          "location": "capitals", "index": i, "asset": e["props"]["asset"]})
    spec["settlements"], spec["chaos"] = sets, chaos
    out = os.path.join(ctx.dst, "capitals_build")
    if os.path.isdir(out):
        import shutil
        shutil.rmtree(out)
    work = os.path.join(ctx.dst, "capitals_work")
    os.makedirs(work, exist_ok=True)
    spec_path = os.path.join(work, "region_place_spec.json")
    with open(spec_path, "w", encoding="utf-8", newline=chr(10)) as fh:
        json.dump(spec, fh, ensure_ascii=False, separators=(",", ":"))
    t0 = time.time()
    saved = sp.vanilla_clash
    sp.vanilla_clash = lambda rev, sets_: [e for e in saved(rev, sets_) if "exists in the vanilla" in e]
    buf = io.StringIO()
    try:
        with ep.Patched(ctx.regions, ns) as rp_:
            with contextlib.redirect_stdout(buf):
                rp_.build(spec_path, out, None)
    finally:
        sp.vanilla_clash = saved
    text = buf.getvalue()
    with open(os.path.join(work, "offline.log"), "w", encoding="utf-8", newline=chr(10)) as fh:
        fh.write(text)
    log("   region_place.build with %d settlements, %d chaos: %.0f s" % (len(sets), len(chaos), time.time() - t0))
    for l in text.splitlines():
        if l.startswith("WARNING") or "tasks" in l or "settlements:" in l:
            log("   " + l[:200])
    # read back
    import avadf
    from avadf import decode_instance
    a = avadf.load(os.path.join(out, "global", "revolution.revolutionc"))
    rev = decode_instance(a, a.instances[0], a.type_library())
    mine = [s_ for s_ in rev["Settlements"] if str(s_["Name"]).startswith(ns + "_")]
    t = avadf.load(os.path.join(out, "profile", "task.onlinec"))
    tr = decode_instance(t, t.instances[0], t.type_library())
    added = list(tr["Tasks"])[-(4 + 4 + 3):]
    near = lambda c: any(math.hypot(c["Position"][0] - x, c["Position"][2] - z) < 500 for x, z in cities_xz)         # noqa: E731
    res = {"settlements": len(mine), "chaos_records": sum(1 for c in rev["Chaos"] if near(c)),
           "tasks_added": len(added), "task_types": sorted(int(x["Type"]) for x in added), "seconds": round(time.time() - t0, 1)}
    expect = {2: [H(s_["name"].encode()) for s_ in sets], 4: [H(("%s_Province_%s" % (ns, k)).encode()) for k in ("FRA", "DEU", "GBR", "ITA")],
              5: [H(("%s_%s" % (ns, r)).encode()) for r in ("Region_EurWest", "Region_EurNorth", "Region_EurSouth")]}
    got = {ty: sorted(int(x["Name"]) for x in added if int(x["Type"]) == ty) for ty in (2, 4, 5)}
    res["tasks_ok"] = all(sorted(expect[ty]) == got[ty] for ty in (2, 4, 5))
    res["settlement_centres"] = {str(s_["Name"]): [round(float(v), 1) for v in s_["Center"]] for s_ in mine}
    res["files"] = {os.path.relpath(os.path.join(dp, f), out).replace(os.sep, "/"): os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(out) for f in fs}
    with open(os.path.join(work, "offline.json"), "w", encoding="utf-8", newline=chr(10)) as fh:
        json.dump(res, fh, indent=1)
    log("   read back: %d settlement records, %d ChaosInfo (of %d), tasks +%d of types %s; the task names are the 4 settlements, the provinces FRA / DEU / GBR / ITA and "
        "the regions West / North / South: %s" % (res["settlements"], res["chaos_records"], len(chaos), res["tasks_added"], res["task_types"], res["tasks_ok"]))
    return res


def main(argv):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:                                                        # noqa: BLE001
            pass
    prof = argv[argv.index("--profile") + 1] if "--profile" in argv else "europe65"
    if "--dst" in argv:
        ep.DST[prof] = os.path.abspath(argv[argv.index("--dst") + 1])
    cmd = argv[0] if argv else ""
    if cmd == "build":
        build(prof, force="--force" in argv)
    elif cmd == "check":
        sys.exit(0 if check(prof)["ok"] else 1)
    elif cmd == "preview":
        preview(prof)
    elif cmd == "offline":
        r = offline(prof)
        sys.exit(0 if r["tasks_ok"] and r["settlements"] == 4 else 1)
    elif cmd == "project":
        project_main(argv[1:], prof)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
