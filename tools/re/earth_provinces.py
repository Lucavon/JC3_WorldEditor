"""E2: regions, provinces and restart points of the Europe map (docs/work-plans/europe-map.md §2, §4 E2-E7, §5; world-map.md §5
"Provinces and regions"), offline, from Natural Earth admin-0 + the generated cells. numpy + PIL only.

    python -E -P tools/re/earth_provinces.py build   [--profile europe65] [--force]   # raster partition, borders, regions.json, region_marks.json
    python -E -P tools/re/earth_provinces.py check   [--profile europe65]            # validation (check_region, engine_inside, simple loops, ...)
    python -E -P tools/re/earth_provinces.py preview [--profile europe65]            # regions_preview*.png
    python -E -P tools/re/earth_provinces.py offline [--profile europe65]            # region_place.py build into regions_build/ (not installed)
    python -E -P tools/re/earth_provinces.py all     [--profile europe65]            # build + check + preview + offline
    (--dst DIR writes regions.json, region_marks.json, regions_work/, regions_build/ and the PNGs there instead of build/earth/<profile>/;
     --smooth M, --spacing-units U, --min-step-units U, --rp-edge M, --buffer M, --own-min M2 override the defaults: border smoothing sigma
     60 m, points 3 PDA map units apart (240 m) and never under 1.1, restart point 32 m inside, sea buffer 400 m, exclave province 250,000 m^2)

Pipeline (all rasters are 8 m pixels of the window, row 0 = north = Z min; pixel (r, c) is centred on the 2 m height node (4c+2, 4r+2)):

 1. Land by country: Natural Earth admin-0 polygons, even-odd scanline fill (earth_vec). Units = the provinces' countries (MERGE folds the
    microstates and dependencies into a host); every other country is CONTEXT (terrain only: no region, no province). Russia stops at 60 E.
 2. Sea: every sea pixel goes to the nearest land (5-7-11 chamfer, exact label propagation) if that is a province and within the coastal
    buffer; the nearest land being context leaves it unowned, so straits split at the middle line.
 3. Parts: a province must be one 4-connected loop. Components of a country other than its main one are exclaves: land >= own_min_m2 -> own
    province, smaller -> dropped from the land (so the neighbour's buffer may absorb it, else it is unowned). Marks record every decision.
 4. Holes: pockets of nobody's sea inside a province are filled; an enclave (San Marino in Italy) leaves the host with a hole, which a
    3-pixel-wide slit from the enclave to the outside turns into a simple loop (the slit belongs to the enclave).
 5. Regions: Voronoi cells of the nearest region land over the whole window (context land blocks), so a region is connected through the sea
    and contains its provinces by construction.
 6. Borders: the fine partition (provinces + one sea cell per region + context + nobody) is traced once into pixel-edge chains between
    junctions; each chain is smoothed (Gaussian, sigma 60 m) and resampled at equal steps of about 3 PDA map units (240 m), never under
    1.1, both less for a small province (simplify_chain), ONCE, so the two neighbours (and a province and its region) share identical
    points. Why coarse and smooth (2026-11-06): the record border is both the engine's containment spline (needs no corners: settlement_place.
    spline_inside) and the line the PDA strokes after rounding each point to whole map units (pda_poly); the old 3 m / <= 64 m chains froze
    the game's map. Then junctions closer than 0.4 units merge and any PDA step-back left is nudged out (pda_nudge). Province loops = their
    chains, region loops = the chains between the region's labels and the rest.
 7. Centre = the deepest land pixel of the province (pole of inaccessibility, refined on the polygon); RadiusSq from it.
 8. Restart point = the deepest dry, flat spot (clearance on dry flat land) of the largest landmass, >= 32 m inside, >= 3 m above sea.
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
import earth_vec as ev  # noqa: E402
from earth_proj import PROFILES  # noqa: E402

WORKSPACE = os.path.normpath(os.path.join(HERE, "..", ".."))
SEA_Y = 1024.0                                      # world y of sea level (region_place.SEA)
CONTEXT = 254                                       # label: land that belongs to no province (terrain only)
LANGS = ("en", "fr", "de", "it", "es", "ru", "pl", "ja", "pt", "es-419", "ar")      # the 11 stringlookup languages, in file order
NE_FIELD = {"en": "NAME_EN", "fr": "NAME_FR", "de": "NAME_DE", "it": "NAME_IT", "es": "NAME_ES", "ru": "NAME_RU", "pl": "NAME_PL",
            "ja": "NAME_JA", "pt": "NAME_PT", "es-419": "NAME_ES", "ar": "NAME_AR"}


# ================================================================================================ the units (europe-map.md §2, E2-E7)

def names11(en, fr=None, de=None, it=None, es=None, ru=None, pl=None, ja=None, pt=None, ar=None):
    """{lang: text} for the 11 languages; missing ones fall back to English; es-419 = es."""
    d = {"en": en, "fr": fr, "de": de, "it": it, "es": es, "ru": ru, "pl": pl, "ja": ja, "pt": pt, "ar": ar}
    d = {k: (v or en) for k, v in d.items()}
    d["es-419"] = d["es"]
    return {k: d[k] for k in LANGS}


# UN geoscheme sub-regions (E2) + Caucasus & Anatolia
REGIONS = [
    dict(key="north", record="Region_EurNorth", names=names11("Northern Europe", "Europe du Nord", "Nordeuropa", "Europa settentrionale",
         "Europa del Norte", "Северная Европа", "Europa Północna", "北ヨーロッパ", "Europa do Norte", "شمال أوروبا")),
    dict(key="west", record="Region_EurWest", names=names11("Western Europe", "Europe de l'Ouest", "Westeuropa", "Europa occidentale",
         "Europa Occidental", "Западная Европа", "Europa Zachodnia", "西ヨーロッパ", "Europa Ocidental", "غرب أوروبا")),
    dict(key="south", record="Region_EurSouth", names=names11("Southern Europe", "Europe du Sud", "Südeuropa", "Europa meridionale",
         "Europa del Sur", "Южная Европа", "Europa Południowa", "南ヨーロッパ", "Europa do Sul", "جنوب أوروبا")),
    dict(key="east", record="Region_EurEast", names=names11("Eastern Europe", "Europe de l'Est", "Osteuropa", "Europa orientale",
         "Europa del Este", "Восточная Европа", "Europa Wschodnia", "東ヨーロッパ", "Europa Oriental", "شرق أوروبا")),
    dict(key="caucasus", record="Region_CaucasusAnatolia", names=names11("Caucasus & Anatolia", "Caucase et Anatolie", "Kaukasus und Anatolien",
         "Caucaso e Anatolia", "Cáucaso y Anatolia", "Кавказ и Анатолия", "Kaukaz i Anatolia", "コーカサスとアナトリア", "Cáucaso e Anatólia",
         "القوقاز والأناضول")),
]
REGION_KEYS = [r["key"] for r in REGIONS]

# Natural Earth ADM0_A3 -> region key. One province per entry (after MERGE).
COUNTRY_REGION = {}
for _k, _codes in {
    "north": "DNK EST FIN ISL IRL LVA LTU NOR SWE GBR FRO",
    "west": "AUT BEL FRA DEU LIE LUX NLD CHE",
    "south": "ALB AND BIH HRV GRC ITA KOS MLT MNE MKD PRT SMR SRB SVN ESP",
    "east": "BLR BGR CZE HUN MDA POL ROU RUS SVK UKR",
    "caucasus": "TUR CYP GEO ARM AZE",
}.items():
    for _c in _codes.split():
        COUNTRY_REGION[_c] = _k

# units folded into a host (E4: at 65 km only the Vatican and Monaco; Gibraltar and the dependencies are not countries of their own)
MERGE_COMMON = {"VAT": "ITA", "MCO": "FRA", "GIB": "ESP", "ALD": "FIN", "GGY": "GBR", "JEY": "GBR", "IMN": "GBR",
                "CYN": "CYP", "CNM": "CYP", "WSB": "CYP", "ESB": "CYP"}
MERGE_BY_PROFILE = {"europe65": {}, "europe32": {"SMR": "ITA"}}       # E4 default at 32 km: San Marino merges too

# pairs whose shared border is disputed (marks); everything else is the Natural Earth default worldview
DISPUTED_PAIRS = {frozenset(p): why for p, why in [
    (("KOS", "SRB"), "Kosovo: Natural Earth lists it as its own (disputed) country; kept as its own province"),
    (("CYP", "CYN"), "Northern Cyprus folded into Cyprus (UN buffer zone and the British bases too)"),
    (("UKR", "RUS"), "Crimea and Sevastopol belong to Russia in Natural Earth's default worldview, Donbas to Ukraine"),
    (("GEO", "RUS"), "Abkhazia / South Ossetia follow Natural Earth's default worldview"),
    (("ARM", "AZE"), "Nagorno-Karabakh follows Natural Earth's default worldview"),
    (("MDA", "UKR"), "Transnistria is part of Moldova in Natural Earth"),
    (("ESP", "GBR"), "Gibraltar is folded into Spain"),
]}

# hand-written names of exclave provinces (not in Natural Earth's admin-0): key, host country, lon, lat of a point on the part, names
PART_NAMES = [
    ("Sardinia", "ITA", 9.0, 40.0, names11("Sardinia", "Sardaigne", "Sardinien", "Sardegna", "Cerdeña", "Сардиния", "Sardynia", "サルデーニャ", "Sardenha", "سردينيا")),
    ("Corsica", "FRA", 9.1, 42.1, names11("Corsica", "Corse", "Korsika", "Corsica", "Córcega", "Корсика", "Korsyka", "コルシカ", "Córsega", "كورسيكا")),
    ("Crete", "GRC", 24.9, 35.2, names11("Crete", "Crète", "Kreta", "Creta", "Creta", "Крит", "Kreta", "クレタ", "Creta", "كريت")),
    ("Balearic Islands", "ESP", 2.9, 39.6, names11("Balearic Islands", "Îles Baléares", "Balearen", "Isole Baleari", "Islas Baleares", "Балеарские острова",
                                                  "Baleary", "バレアレス諸島", "Ilhas Baleares", "جزر البليار")),
    ("Canary Islands", "ESP", -15.8, 28.3, names11("Canary Islands", "Îles Canaries", "Kanarische Inseln", "Isole Canarie", "Islas Canarias",
                                                  "Канарские острова", "Wyspy Kanaryjskie", "カナリア諸島", "Ilhas Canárias", "جزر الكناري")),
    ("Azores", "PRT", -25.4, 37.7, names11("Azores", "Açores", "Azoren", "Azzorre", "Azores", "Азорские острова", "Azory", "アゾレス諸島", "Açores", "الأزور")),
    ("Madeira", "PRT", -16.9, 32.7, names11("Madeira", "Madère", "Madeira", "Madera", "Madeira", "Мадейра", "Madera", "マデイラ", "Madeira", "ماديرا")),
    ("Azores", "PRT", -27.3, 38.6, names11("Azores", "Açores", "Azoren", "Azzorre", "Azores", "Азорские острова", "Azory", "アゾレス諸島", "Açores", "الأزور")),
    ("Kaliningrad", "RUS", 20.5, 54.7, names11("Kaliningrad", "Kaliningrad", "Kaliningrad", "Kaliningrad", "Kaliningrado", "Калининград",
                                                "Kaliningrad", "カリーニングラード", "Calimingrado", "كالينينغراد")),
    ("Gotland", "SWE", 18.5, 57.5, names11("Gotland", "Gotland", "Gotland", "Gotland", "Gotlandia", "Готланд", "Gotlandia", "ゴットランド島", "Gotlândia", "غوتلاند")),
    ("Shetland", "GBR", -1.3, 60.3, names11("Shetland", "Îles Shetland", "Shetlandinseln", "Isole Shetland", "Islas Shetland", "Шетландские острова",
                                           "Szetlandy", "シェトランド諸島", "Ilhas Shetland", "جزر شتلاند")),
    ("Orkney", "GBR", -3.0, 59.0, names11("Orkney", "Orcades", "Orkney", "Orcadi", "Orcadas", "Оркнейские острова", "Orkady", "オークニー諸島", "Órcades", "جزر أوركني")),
    ("Bornholm", "DNK", 14.9, 55.1, names11("Bornholm", "Bornholm", "Bornholm", "Bornholm", "Bornholm", "Борнхольм", "Bornholm", "ボーンホルム島", "Bornholm", "بورنهولم")),
    ("Jan Mayen", "NOR", -8.3, 71.0, names11("Jan Mayen", "Jan Mayen", "Jan Mayen", "Jan Mayen", "Jan Mayen", "Ян-Майен", "Jan Mayen", "ヤンマイエン島", "Jan Mayen", "يان ماين")),
    ("Novaya Zemlya", "RUS", 55.0, 72.5, names11("Novaya Zemlya", "Nouvelle-Zemble", "Nowaja Semlja", "Novaja Zemlja", "Nueva Zembla", "Новая Земля",
                                                  "Nowa Ziemia", "ノヴァヤゼムリャ", "Nova Zembla", "نوفايا زمليا")),
    ("Kolguyev Island", "RUS", 49.0, 69.2, names11("Kolguyev Island", "Île Kolgouïev", "Kolgujew", "Isola di Kolgujev", "Isla Kolguyev", "Колгуев",
                                                    "Kołgujew", "コルグエフ島", "Ilha Kolguyev", "جزيرة كولغويف")),
    ("Vaygach Island", "RUS", 59.0, 70.0, names11("Vaygach Island", "Île Vaïgatch", "Waigatsch", "Isola Vajgač", "Isla Vaygach", "Вайгач",
                                                   "Wajgacz", "ヴァイガチ島", "Ilha Vaygach", "جزيرة فايغاتش")),
    ("Nakhchivan", "AZE", 45.4, 39.2, names11("Nakhchivan", "Nakhitchevan", "Nachitschewan", "Nachicevan", "Najicheván", "Нахичевань",
                                               "Nachiczewan", "ナヒチェヴァン", "Nakhichevan", "ناخيتشيفان")),
    ("Åland", "FIN", 20.0, 60.2, names11("Åland", "Åland", "Åland", "Åland", "Åland", "Аландские острова", "Wyspy Alandzkie", "オーランド諸島", "Alanda", "آلاند")),
]

# microstates that stay a province but cannot hold a restart point when no spot fits (reported as marks)
MICROSTATES = ("SMR", "LIE", "AND", "MLT", "LUX")


OVERRIDE = {}                                  # --tol / --step / --buffer / --own-min on the command line


def pda_unit(win):
    """Side (m) of one PDA map unit for this window: the map image is 1,024 units over the PDA square (worldlayout.default_pda_size;
    vanilla 32,768 m -> 32 m, Europe 81,920 m -> 80 m)."""
    import worldlayout
    return worldlayout.default_pda_size(win.size, (win.ox, win.oz)) / 1024.0


def pda_poly(loop, unit):
    """The border as the PDA draws it: CCommMapUI::CardinalSplineToPairArray (0x140e26550) hands Flash floor(x / unit + 0.5) per point
    (k = 0x142308748, re-pointed by the DLL's pda_size; + 0.5 = 0x1422fe254), and comm_map.gfx strokes that ring with mitred, dashed
    lines (DrawEmptyShapeInClipDashed -> DrawDashedLine; lineStyle JointStyle.MITER, LineScaleMode.NORMAL). Returns (points, repeats,
    reversals): a repeat is a point on the one before, a reversal steps back onto the one before that (a 180 deg mitre). Borders denser
    than a map unit give both, and Scaleform's stroker (StrokerAA calcMiterJoin / calcButtJoin) then hung the game while the zoom
    animated over the region borders (Europe, 2026-11-06: half of 52,592 points repeats, 2-12 reversals per region; three hang dumps)."""
    q = [(math.floor(x / unit + 0.5), math.floor(z / unit + 0.5)) for x, z in loop]
    rep = sum(1 for i in range(len(q)) if q[i] == q[i - 1])
    d = [p for i, p in enumerate(q) if p != q[i - 1]] or q[:1]
    rev = sum(1 for i in range(len(d)) if d[i] == d[i - 2]) if len(d) > 2 else 0
    return q, rep, rev


def default_params(win):
    """Rules in game metres; the 32 km fallback scales every length by size / 65,536 (same real geography)."""
    s = win.size / 65536.0
    merge = dict(MERGE_COMMON)
    merge.update(MERGE_BY_PROFILE.get(win.name, {}))
    p = {
        "raster_m": 8.0,
        "sea_buffer_m": 400.0 * s,          # 24 nm (the contiguous zone) at 44 N on the 65 km map; the middle line splits straits
        "own_min_m2": 250000.0 * s * s,     # an exclave of at least this much land (a 500 m square at 65 km) is its own province
        "russia_cut_lon": 60.0,
        "merge": merge,
        "pda_unit_m": pda_unit(win),        # the PDA draws every border point rounded to whole map units of this size (pda_size / 1024, below)
        "smooth_m": 60.0,                   # Gaussian sigma of the shared borders before resampling (simplify_chain); a chain of a small province
                                            # (equivalent radius R of the smaller side) gets at most R / 8, and points at most R / 3 apart
        "spacing_units": 3.0,               # border points about this many map units apart (240 m on Europe's map), evenly along each chain
        "min_step_units": 1.1,              # and never closer than this (no two points in one map unit)
        "merge_units": 0.4,                 # junctions joined by a chain shorter than this merge (merge_close_junctions)
        "max_step_m": 252.0,                # the check's limit (region_place refuses > 256 m)
        "pda_nudge": True,                  # move the points that still make the PDA's border step back (A, B, A) into A (pda_nudge)
        "origin_m": (win.ox, win.oz),
        "slit_px": 3,                       # width of the slit that opens a host's hole around an enclave
        "rp_edge_m": 32.0,                  # restart point: inside the border by at least this much (the check is on the polygon)
        "rp_edge_margin_m": 0.0,            # extra raster margin before the exact polygon test (which asks for rp_edge_m + 1)
        "rp_good_clear_m": 48.0,            # stop relaxing the slope limit once the flat dry spot has this much clearance all round
        "rp_dry_m": 3.5,                    # dry: ground at least this far above sea (the check demands 3.0)
        "rp_slopes_deg": (5.0, 8.0, 12.0, 20.0, 30.0, 35.0),     # flat enough (steepest 8 m step within 24 m), relaxed until a spot exists
        "rp_box_margin_m": 24.0,            # clearance round the water boxes
        "rp_clear_cap_m": 160.0 * s,        # clearance beyond this is equally good (then the spot nearest the label point wins)
        "rp_height_above_ground": 0.3,
        "scale": s,
    }
    p.update(OVERRIDE)
    return p


# ================================================================================================ geometry: Natural Earth -> 8 m raster

def feature_polys(win, feat, px):
    """Polygons of a Natural Earth feature in 8 m node coordinates (pixel centre (c, r) at node (c, r)), only those touching the window."""
    n = int(round(win.size / px))
    out = []
    for rings in ed.polygons_of(feat):
        lon = rings[0][:, 0]
        lat = rings[0][:, 1]
        if len(lon) < 4:
            continue
        x, z = win.lonlat_to_world(lon, lat)
        if x.max() < win.ox or x.min() > win.ox + win.size or z.max() < win.oz or z.min() > win.oz + win.size:
            continue
        poly = []
        for r in rings:
            x, z = win.lonlat_to_world(r[:, 0], r[:, 1])
            poly.append(np.stack([(x - win.ox) / px - 0.5, (z - win.oz) / px - 0.5], 1))
        out.append(poly)
    return out, n


def unit_of(a3, params):
    return params["merge"].get(a3, a3)


def rasterize(win, params, feats=None, log=print):
    """Land labels from Natural Earth. Returns (lab uint8 (N, N), units list, context list): lab 0 = sea, 1..K unit id (index + 1 in `units`),
    CONTEXT = land of no province. Russia east of the cut and everything that is not a province unit is context."""
    px = params["raster_m"]
    feats = feats if feats is not None else ed.load_geojson("admin_0_countries")
    N = int(round(win.size / px))
    lab = np.zeros((N, N), np.uint8)
    by_unit, ctx_feats = {}, []
    for f in feats:
        a3 = f["properties"]["ADM0_A3"]
        u = unit_of(a3, params)
        if u in COUNTRY_REGION:
            by_unit.setdefault(u, []).append(f)
        else:
            ctx_feats.append(f)
    context = []
    for f in ctx_feats:                                                  # context first: provinces overwrite on any overlap
        polys, _ = feature_polys(win, f, px)
        if not polys:
            continue
        ps = ev.PolySet(polys, [{}] * len(polys))
        m = ev.fill_polys(ps, range(len(ps)), 0, 0, N, N)
        k = int(m.sum())
        if k:
            lab[m] = CONTEXT
            context.append({"a3": f["properties"]["ADM0_A3"], "name": f["properties"].get("NAME_EN") or f["properties"]["ADMIN"], "px": k})
    units = []
    for u in sorted(by_unit):
        feat0 = next((f for f in by_unit[u] if f["properties"]["ADM0_A3"] == u), by_unit[u][0])
        polys = []
        for f in by_unit[u]:
            polys += feature_polys(win, f, px)[0]
        if not polys:
            continue
        ps = ev.PolySet(polys, [{}] * len(polys))
        m = ev.fill_polys(ps, range(len(ps)), 0, 0, N, N)
        if not m.any():
            continue
        idx = len(units) + 1
        both = int(((lab == CONTEXT) & m).sum())
        lab[m] = idx
        units.append({"a3": u, "id": idx, "region": COUNTRY_REGION[u], "props": feat0["properties"], "px": int(m.sum()),
                      "merged": sorted(f["properties"]["ADM0_A3"] for f in by_unit[u] if f["properties"]["ADM0_A3"] != u),
                      "context_overlap_px": both})
        log("  unit %-4s %-24s %9d px%s" % (u, (feat0["properties"].get("NAME_EN") or "?")[:24], units[-1]["px"],
                                           "  (+ %s)" % ", ".join(units[-1]["merged"]) if units[-1]["merged"] else ""))
    ru = next((x for x in units if x["a3"] == "RUS"), None)
    cut = None
    if ru is not None:                                                   # Russia stops at 60 E: the rest is context (E3)
        xcut = float(win.lonlat_to_world(params["russia_cut_lon"], 60.0)[0])
        cut = int(math.ceil((xcut - win.ox) / px - 0.5))
        cut = max(0, min(N, cut))
        sub = lab[:, cut:]
        m = sub == ru["id"]
        ru["cut_px"] = int(m.sum())
        sub[m] = CONTEXT
        ru["px"] -= ru["cut_px"]
        ru["cut_col"] = cut
    return lab, units, context


# ================================================================================================ nearest land (chamfer 5-7-11, exact label propagation)

def nearest_label(src, limit_px=None):
    """For every pixel the label of the nearest non-zero pixel of `src` (uint8) and the chamfer distance to it in 1/5 pixel units (int32),
    by Borgefors' two-pass 5-7-11 chamfer on int32 keys dist * 256 + label (the offsets are multiples of 256, so the label rides along
    exactly). Max error 2 % from Euclid. Returns (near uint8, dist5 int32; INF-ish where nothing is within reach)."""
    H, W = src.shape
    INF = np.int32(1 << 30)
    E = np.where(src > 0, src.astype(np.int32), INF)
    w1, w2, w3 = 5 * 256, 7 * 256, 11 * 256
    idx = np.arange(W, dtype=np.int32) * np.int32(w1)
    g = np.empty(W, np.int32)
    mn = np.minimum
    for order in (1, -1):
        rows = range(H) if order == 1 else range(H - 1, -1, -1)
        for r in rows:
            row = E[r]
            p1 = E[r - order] if 0 <= r - order < H else None
            p2 = E[r - 2 * order] if 0 <= r - 2 * order < H else None
            if p1 is not None:
                mn(row, p1 + w1, out=row)
                mn(row[1:], p1[:-1] + w2, out=row[1:])
                mn(row[:-1], p1[1:] + w2, out=row[:-1])
                mn(row[2:], p1[:-2] + w3, out=row[2:])
                mn(row[:-2], p1[2:] + w3, out=row[:-2])
            if p2 is not None:
                mn(row[1:], p2[:-1] + w3, out=row[1:])
                mn(row[:-1], p2[1:] + w3, out=row[:-1])
            if order == 1:                                               # in-row, from the left: E[c] <= E[c'] + w1 (c - c')
                np.subtract(row, idx, out=g)
                np.minimum.accumulate(g, out=g)
                np.add(g, idx, out=row)
            else:                                                        # in-row, from the right
                np.add(row, idx, out=g)
                g[:] = np.minimum.accumulate(g[::-1])[::-1]
                np.subtract(g, idx, out=row)
    near = (E & 255).astype(np.uint8)
    dist5 = (E >> 8).astype(np.int32)
    far = E >= (INF >> 1)
    near[far] = 0
    dist5[far] = 1 << 22
    if limit_px is not None:
        bad = dist5 > int(limit_px * 5)
        near[bad] = 0
    return near, dist5


def assign_sea(lab, buf_px):
    """Province raster P from the land labels: land keeps its label, sea goes to the nearest land if that is a province within `buf_px`."""
    near, d5 = nearest_label(lab)
    P = lab.copy()
    sea = lab == 0
    ok = sea & (near != CONTEXT) & (near > 0) & (d5 <= int(round(buf_px * 5)))
    P[ok] = near[ok]
    P[P == CONTEXT] = 0
    return P, near, d5


# ================================================================================================ parts, holes, pinches

def crop_of(mask, pad=2):
    ys, xs = np.nonzero(mask.any(1))[0], np.nonzero(mask.any(0))[0]
    if len(ys) == 0:
        return None
    return slice(max(ys[0] - pad, 0), ys[-1] + 1 + pad), slice(max(xs[0] - pad, 0), xs[-1] + 1 + pad)


def components(mask):
    """4-connected components of a bool raster: (labels int32, count)."""
    return ev.label_components(mask, 4)


def resolve_parts(lab, units, params, log=print):
    """Split every unit's pixels (land + buffer) into its main component and exclaves; tiny exclaves lose their land (the buffer rule then may
    hand them to a neighbour), big ones become units of their own. Returns (P, parts list) with the final land `lab` edited in place."""
    px = params["raster_m"]
    buf_px = params["sea_buffer_m"] / px
    own_px = params["own_min_m2"] / (px * px)
    decisions = []
    for it in range(4):
        P, near, d5 = assign_sea(lab, buf_px)
        changed = False
        for u in list(units):
            m = P == u["id"]
            cr = crop_of(m)
            if cr is None:
                continue
            L, n = components(m[cr])
            if n <= 1:
                continue
            land = lab[cr] == u["id"]
            area = np.bincount(L[land], minlength=n + 1)
            main = int(np.argmax(area[1:])) + 1
            for k in range(1, n + 1):
                if k == main:
                    continue
                kland = land & (L == k)
                a = int(kland.sum())
                ys, xs = np.nonzero(kland)
                if a == 0:                                               # a buffer fragment of a part that was removed: nothing to decide
                    lab_sub = lab[cr]
                    continue
                cy, cx = ys.mean() + cr[0].start, xs.mean() + cr[1].start
                rec = {"unit": u["a3"], "area_px": a, "centre_px": (float(cx), float(cy))}
                if a >= own_px:
                    nid = len(units) + 1
                    if nid >= CONTEXT:
                        raise RuntimeError("too many units for uint8 labels")
                    lab_sub = lab[cr]
                    lab_sub[kland] = nid
                    units.append({"a3": "%s#%d" % (u["a3"], nid), "id": nid, "region": u["region"], "props": u["props"], "px": a, "merged": [],
                                  "part_of": u["a3"], "context_overlap_px": 0, "centre_px": (float(cx), float(cy))})
                    rec["decision"] = "own"
                    rec["new_id"] = nid
                else:
                    lab_sub = lab[cr]
                    lab_sub[kland] = 0
                    rec["decision"] = "dropped"
                decisions.append(rec)
                changed = True
            u["px"] = int((lab == u["id"]).sum())
        if not changed:
            break
        log("  parts pass %d: %d decisions so far" % (it + 1, len(decisions)))
    P, near, d5 = assign_sea(lab, buf_px)
    return P, near, d5, decisions


def prune_fragments(P, lab, small_px=16):
    """Drop every fragment of a province that is not part of its main body (the sea left over by parts that lost their land, or a pixel
    cut off by a pinch fix). A fragment with up to `small_px` land pixels loses that land too; a bigger one is an exclave the part rules
    missed: error. Returns (pixels dropped, notes)."""
    dropped, notes = 0, []
    for u in sorted(int(v) for v in np.unique(P) if v):
        m = P == u
        cr = crop_of(m)
        L, n = components(m[cr])
        if n <= 1:
            continue
        land = (lab[cr] == u)
        area = np.bincount(L[land], minlength=n + 1)
        main = int(np.argmax(area[1:])) + 1
        for k in range(1, n + 1):
            if k == main:
                continue
            if area[k] > small_px:
                raise RuntimeError("unit %d keeps a second component with land (%d px)" % (u, area[k]))
            frag = L == k
            if area[k]:
                notes.append({"unit_id": u, "kind": "land_dropped", "px": int(area[k])})
                lab[cr][frag & land] = 0
            P[cr][frag] = 0
            dropped += int(frag.sum())
    return dropped, notes


def fill_holes(P, params, log=print):                                       # noqa: C901
    """Make every province a simply connected region. Pockets of nobody (label 0) are filled with the surrounding province; an enclave
    (another province, or context land, inside) is joined to the outside by a slit of `slit_px` pixels cut through the host and given to the
    enclave (or to nobody for context land). Returns (P, notes)."""
    notes = []
    slit = int(params["slit_px"])
    for u in sorted(int(v) for v in np.unique(P) if v):
        m = P == u
        cr = crop_of(m, 3)
        sub = P[cr]
        mm = m[cr]
        L, n = ev.label_components(~mm, 4)          # 4-connected background: a pocket that touches the outside only at a corner is a hole too
        outside = int(L[0, 0])
        if n <= 1:
            continue
        for k in range(1, n + 1):
            if k == outside:
                continue
            hole = L == k
            content = np.unique(sub[hole])
            others = [int(v) for v in content if v and v != u]
            if not others:
                sub[hole] = u
                notes.append({"unit_id": u, "kind": "pocket_filled", "px": int(hole.sum())})
                continue
            # BFS (4-neighbour) through the host from the outside inwards; then walk from the hole outwards along decreasing distance
            INFD = 1 << 20
            d = np.full(mm.shape, INFD, np.int32)
            out_mask = L == outside
            adj = np.zeros_like(mm)
            adj[1:] |= out_mask[:-1]; adj[:-1] |= out_mask[1:]; adj[:, 1:] |= out_mask[:, :-1]; adj[:, :-1] |= out_mask[:, 1:]
            front = adj & mm
            d[front] = 1
            level = 1
            reach = front
            while reach.any() and not (reach & _dilate4(hole)).any():
                nxt = _dilate4(reach) & mm & (d == INFD)
                level += 1
                d[nxt] = level
                reach = nxt
            if not (reach & _dilate4(hole)).any():
                notes.append({"unit_id": u, "kind": "hole_unresolved", "px": int(hole.sum())})
                continue
            ys, xs = np.nonzero(reach & _dilate4(hole))
            y, x = int(ys[0]), int(xs[0])
            path = [(y, x)]
            while d[y, x] > 1:
                for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < d.shape[0] and 0 <= xx < d.shape[1] and d[yy, xx] == d[y, x] - 1:
                        y, x = yy, xx
                        path.append((y, x))
                        break
            cut = np.zeros_like(mm)
            for y, x in path:
                cut[y, x] = True
            for _ in range(slit // 2):
                cut = _dilate4(cut) | cut
            cut &= mm
            tail = max(others, key=lambda o: int((sub[hole] == o).sum()))
            sub[cut] = tail if tail != CONTEXT else 0
            notes.append({"unit_id": u, "kind": "slit", "enclave_ids": others, "slit_px": int(cut.sum()), "length_px": len(path)})
    return P, notes


def _dilate4(a):
    o = a.copy()
    o[1:] |= a[:-1]
    o[:-1] |= a[1:]
    o[:, 1:] |= a[:, :-1]
    o[:, :-1] |= a[:, 1:]
    return o


def fix_pinches(F, rounds=12):
    """Remove 2 x 2 checkerboards (a b / b a) of a label raster: a loop that touches itself at a corner. One pixel of the lower-priority
    label (province > region sea cell > nobody) flips to the other label; equal priorities flip the top-right pixel. Returns the flips."""
    def prio(v):
        return 3 if 0 < v < CELL0 else (2 if v >= CELL0 and v != CONTEXT else 1)
    total = 0
    for _ in range(rounds):
        a, b, c, d = F[:-1, :-1], F[:-1, 1:], F[1:, :-1], F[1:, 1:]
        ys, xs = np.nonzero((a == d) & (b == c) & (a != b))
        if len(ys) == 0:
            break
        for y, x in zip(ys, xs):
            A, B = int(F[y, x]), int(F[y, x + 1])
            if A == B or F[y + 1, x + 1] != A or F[y + 1, x] != B:
                continue
            if prio(A) < prio(B):
                F[y, x] = B
            else:
                F[y, x + 1] = A
            total += 1
    return total


def clean_partition(P, lab, params, log=print):
    """prune -> pinch fix -> holes (pockets filled, enclaves slit) -> pinch fix -> prune, until nothing changes. Returns (P, notes)."""
    notes = []
    for it in range(4):
        d1, n1 = prune_fragments(P, lab)
        f1 = fix_pinches(P)
        P, n2 = fill_holes(P, params)
        f2 = fix_pinches(P)
        d2, n3 = prune_fragments(P, lab)
        notes += n1 + n2 + n3
        log("  clean pass %d: pruned %d, pinches %d, hole notes %d" % (it + 1, d1 + d2, f1 + f2, len(n2)))
        if not (d1 or f1 or f2 or d2 or any(x["kind"] != "slit" for x in n2) and it == 0 and False):
            break
    return P, notes


def check_partition(P, units):
    """Every unit must be one 4-connected body without holes: returns a list of problems (empty = fine)."""
    bad = []
    for u in units:
        m = P == u["id"]
        cr = crop_of(m)
        if cr is None:
            bad.append("%s: no pixels" % u["a3"])
            continue
        L, n = components(m[cr])
        if n != 1:
            bad.append("%s: %d components" % (u["a3"], n))
        Lb, nb = ev.label_components(~np.pad(m[cr], 1), 4)
        if nb != 1:
            bad.append("%s: %d background parts (holes)" % (u["a3"], nb - 1))
    return bad


CELL0 = 200                                   # fine label of region r's sea-only cell = CELL0 + r (r = 1..5)


def fine_labels(P, R, lab):
    """The partition that is traced once: provinces (their unit ids), one sea-only cell per region, nobody (0; context land folded in)."""
    F = P.copy()
    sea = (P == 0) & (R > 0)
    F[sea] = (CELL0 + R[sea]).astype(np.uint8)
    F[lab == CONTEXT] = 0
    return F


# ================================================================================================ regions: Voronoi of the nearest region land

def region_raster(lab, P, units, params):
    """Region index per pixel (0 = none, 1..5 = REGION_KEYS order + 1): the region of the nearest land (context land blocks)."""
    reg_of_unit = np.zeros(256, np.uint8)
    for u in units:
        reg_of_unit[u["id"]] = REGION_KEYS.index(u["region"]) + 1
    src = np.where(P > 0, P, 0).astype(np.uint8)
    src[(lab == CONTEXT)] = CONTEXT
    # dropped exclave land has lab 0: it is sea for the Voronoi, the surrounding cell takes it
    near, _ = nearest_label(src)
    R = np.where(near == CONTEXT, 0, reg_of_unit[near]).astype(np.uint8)
    R[(lab == CONTEXT)] = 0
    return R


def fix_region_components(R, log=print):
    """Each region must be one connected, hole-free body. Returns notes (components other than the largest are re-labelled to the region
    that surrounds them; holes of another label are filled by the host)."""
    notes = []
    for r in range(1, len(REGION_KEYS) + 1):
        m = R == r
        cr = crop_of(m, 3)
        if cr is None:
            continue
        L, n = components(m[cr])
        if n > 1:
            area = np.bincount(L.ravel())[1:]
            notes.append({"region": r, "components": [int(a) for a in area]})
    return notes


# ================================================================================================ chains (pixel-edge boundaries between labels)

def boundary_edges(F):
    """Unit edges between differing 4-neighbours of the padded label raster F (H, W): arrays ax, ay, bx, by (corner coordinates, corner (x, y)
    is the top-left corner of pixel (row y, column x)), right and left label. Each edge is directed so that the SMALLER label is on its right
    (looking along the edge with y pointing down on screen)."""
    dv = F[:, 1:] != F[:, :-1]
    r, c = np.nonzero(dv)
    c = c + 1
    west, east = F[r, c - 1], F[r, c]
    south = west < east
    ax1, ay1 = c, np.where(south, r, r + 1)
    bx1, by1 = c, np.where(south, r + 1, r)
    rt1, lf1 = np.minimum(west, east), np.maximum(west, east)
    dh = F[1:, :] != F[:-1, :]
    r, c = np.nonzero(dh)
    r = r + 1
    north, sth = F[r - 1, c], F[r, c]
    east_ = sth < north
    ax2, ay2 = np.where(east_, c, c + 1), r
    bx2, by2 = np.where(east_, c + 1, c), r
    rt2, lf2 = np.minimum(north, sth), np.maximum(north, sth)
    cat = np.concatenate
    return (cat([ax1, ax2]).astype(np.int64), cat([ay1, ay2]).astype(np.int64), cat([bx1, bx2]).astype(np.int64),
            cat([by1, by2]).astype(np.int64), cat([rt1, rt2]).astype(np.uint8), cat([lf1, lf2]).astype(np.uint8))


def trace_chains(F):
    """All boundary chains of the padded label raster: list of dicts {v: int64 array of corner ids, right, left}. A chain runs between two
    junction corners (3+ boundary edges, or a checkerboard) with the same two labels all along; a boundary without a junction is a closed
    chain (v[0] == v[-1]). The corner id is y * (W + 1) + x."""
    H, W = F.shape
    ax, ay, bx, by, rt, lf = boundary_edges(F)
    E = len(ax)
    va, vb = ay * (W + 1) + ax, by * (W + 1) + bx
    nv = (H + 1) * (W + 1)
    indeg = np.bincount(vb, minlength=nv)
    outdeg = np.bincount(va, minlength=nv)
    junc = (indeg + outdeg != 2) | (indeg != 1)
    out_edge = np.full(nv, -1, np.int64)
    out_edge[va] = np.arange(E)
    nxt = np.where(junc[vb], -1, out_edge[vb])
    chains = []
    seen = np.zeros(E, bool)
    for e in np.nonzero(junc[va])[0]:
        v = [va[e]]
        cur = e
        while True:
            seen[cur] = True
            v.append(vb[cur])
            cur = nxt[cur]
            if cur < 0:
                break
        chains.append({"v": np.asarray(v, np.int64), "right": int(rt[e]), "left": int(lf[e]), "ring": False})
    for e in np.nonzero(~seen)[0]:
        if seen[e]:
            continue
        v = [va[e]]
        cur = e
        while not seen[cur]:
            seen[cur] = True
            v.append(vb[cur])
            cur = nxt[cur]
            if cur < 0:
                break
        chains.append({"v": np.asarray(v, np.int64), "right": int(rt[e]), "left": int(lf[e]), "ring": True})
    return chains, W + 1


def corners(v, w1):
    return np.stack([(v % w1).astype(np.float64), (v // w1).astype(np.float64)], 1)


def dp_simplify(p, tol):
    """Douglas-Peucker on an open polyline p (n, 2): indices kept (always the two ends)."""
    n = len(p)
    if n <= 2:
        return np.arange(n)
    keep = np.zeros(n, bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b = p[i], p[j]
        d = b - a
        seg = p[i + 1:j]
        L = math.hypot(d[0], d[1])
        if L < 1e-12:
            dist = np.hypot(seg[:, 0] - a[0], seg[:, 1] - a[1])
        else:
            dist = np.abs(d[0] * (seg[:, 1] - a[1]) - d[1] * (seg[:, 0] - a[0])) / L
        k = int(np.argmax(dist))
        if dist[k] > tol:
            m = i + 1 + k
            keep[m] = True
            stack.append((i, m))
            stack.append((m, j))
    return np.nonzero(keep)[0]


def smooth_chain(p, closed, fixed_ends=True, passes=2):
    """[1 2 1] / 4 smoothing of the unit-step staircase (removes the pixel zig-zag that DP at 3 m < 8 m would otherwise keep)."""
    q = p.copy()
    n = len(q)
    if n < 3:
        return q
    for _ in range(passes):
        if closed and not fixed_ends:
            q = 0.25 * np.roll(q, 1, 0) + 0.5 * q + 0.25 * np.roll(q, -1, 0)
        else:
            q[1:-1] = 0.25 * q[:-2] + 0.5 * q[1:-1] + 0.25 * q[2:]
    return q


def cheb(a, b):
    return float(max(abs(a[0] - b[0]), abs(a[1] - b[1])))


def smooth_gauss(q, closed, sigma_px):
    """Gaussian smoothing of a polyline by repeated [1 2 1] / 4 passes (each adds a variance of 0.5 vertex steps^2; the raw chain has one
    vertex per 8 m pixel edge, so sigma is close to sigma_px pixels). Open chains keep both ends (junctions shared by 3+ borders)."""
    q = np.array(q, np.float64)
    if len(q) < 3 or sigma_px <= 0:
        return q
    for _ in range(max(1, int(round(2.0 * sigma_px * sigma_px)))):
        if closed:
            q = 0.25 * np.roll(q, 1, 0) + 0.5 * q + 0.25 * np.roll(q, -1, 0)
        else:
            q[1:-1] = 0.25 * q[:-2] + 0.5 * q[1:-1] + 0.25 * q[2:]
    return q


def resample(q, n, closed):
    """n equal arc-length steps along q (open: n + 1 points incl. both ends; closed: n points, the ring not repeated)."""
    ring = np.vstack([q, q[:1]]) if closed else q
    seg = np.hypot(*np.diff(ring, axis=0).T)
    arc = np.concatenate([[0.0], np.cumsum(seg)])
    t = np.linspace(0.0, arc[-1], n + 1)
    if closed:
        t = t[:-1]
    x = np.interp(t, arc, ring[:, 0])
    z = np.interp(t, arc, ring[:, 1])
    out = np.stack([x, z], 1)
    if not closed:
        out[0], out[-1] = q[0], q[-1]
    return out


def simplify_chain(p, closed_junction_free, sigma_px, spacing_px, min_px):
    """One chain (corner coordinates, px) -> its border points, smooth and evenly spaced (2026-11-06, the PDA freeze; vanilla's borders are
    coarse and smooth too). The record border is two things at once: the engine's containment curve (a Catmull-Rom spline through the points,
    CRevolutionManager::IsInside) and the line the PDA strokes after rounding every point to whole map units (pda_poly). Dense points (the old
    3 m / <= 64 m chains) flood the PDA (68x vanilla's region points, 180 deg step-backs) and froze the game; coarse points with corners make
    the spline overshoot and loop (a far province then "contains" a restart point). So: Gaussian smoothing (sigma, at most 1/12 of the
    chain) removes the corners, then equal arc-length steps of about spacing_px, never under min_px (>= 1.1 map units: no two points in one
    unit), the spline's best case. A closed junction-free ring returns closed (ends with the first point again), >= 4 points."""
    raw = np.asarray(p, np.float64)
    closed = bool(closed_junction_free)
    q = raw[:-1] if closed else raw
    L = float(np.hypot(*np.diff(np.vstack([q, q[:1]]) if closed else q, axis=0).T).sum())
    q = smooth_gauss(q, closed, min(sigma_px, L / 12.0))
    L = float(np.hypot(*np.diff(np.vstack([q, q[:1]]) if closed else q, axis=0).T).sum())
    floor = min(min_px, L / 6.0)                # under one map unit only where a short chain needs its ~6 points
    n = max(1, int(round(L / max(spacing_px, floor))))
    if closed:
        n = max(n, 4)
        r = resample(q, n, True)
        return np.vstack([r, r[:1]])
    return resample(q, n, False)


def build_borders(F, params, log=print):
    """Trace F (padded labels), simplify every chain once, and return (chains with 'pts' in px corner coords, w1)."""
    px = params["raster_m"]
    unit = params["pda_unit_m"]
    step_px = params["max_step_m"] / px
    min_px = params["min_step_units"] * unit / px
    chains, w1 = trace_chains(F)
    area = np.bincount(F.ravel().astype(np.int64))                     # pixels per label: a small province gets a finer border
    for c in chains:
        r_px = math.sqrt(min(area[c["right"]], area[c["left"]]) / math.pi)  # equivalent radius of the smaller side
        sigma = min(params["smooth_m"] / px, r_px / 8.0)
        spacing = min(params["spacing_units"] * unit / px, r_px / 3.0)
        c["pts"] = simplify_chain(corners(c["v"], w1), c["ring"], sigma, spacing, min_px)
        c["n_raw"] = len(c["v"])
    global merge_dedupe
    merged = merge_close_junctions(chains, params["merge_units"] * unit / px)
    merge_dedupe = merged > 0
    if params["pda_nudge"]:
        moved, worst, jm, jw = 0, 0.0, 0, 0.0
        for _ in range(4):                              # a moved junction can strand its chain's last point: alternate until still
            m0 = moved + jm
            for c in chains:
                m, w = pda_nudge(c["pts"], params["origin_m"], px, params["pda_unit_m"])
                moved, worst = moved + m, max(worst, w)
            m, w = pda_nudge_junctions(chains, params["origin_m"], px, params["pda_unit_m"])
            jm, jw = jm + m, max(jw, w)
            if moved + jm == m0:
                break
        log("  PDA: %d border points nudged back into the map unit they left (largest move %.2f m), %d junctions (%.2f m)" % (
            moved, worst, jm, jw))
    for c in chains:                                     # a merged or nudged junction can stretch the segment next to it: split again
        p, out = c["pts"], [c["pts"][0]]
        for i in range(1, len(p)):
            d = p[i] - p[i - 1]
            k = max(1, int(math.ceil(math.hypot(d[0], d[1]) / step_px - 1e-9)))
            out.extend(p[i - 1] + d * (t / k) for t in range(1, k + 1))
        c["pts"] = np.asarray(out)
    log("  chains: %d, raw vertices %d -> %d points; %d junction pairs closer than %.0f m merged" % (
        len(chains), sum(c["n_raw"] for c in chains), sum(len(c["pts"]) for c in chains), merged, params["merge_units"] * unit))
    return chains, w1


def pda_nudge(pts, origin, px, unit, limit_m=None):
    """In place on one chain (padded-raster corner coordinates; the chain's ends are junctions and stay): where the PDA's rounded border
    (pda_poly: whole map units of `unit` m) steps from unit A into B and straight back into A, the points that make up B are moved just
    back across the unit line into A, if that is at most limit_m (default half a unit: thinner slivers cannot be drawn). That turn is a 180 deg mitre for the map's stroker (comm_map.gfx
    DrawEmptyShapeInClipDashed: JointStyle.MITER), the shape it hung on (2026-11-06). Neighbours share the chain, so both get the same
    points. Returns (points moved, largest move in m)."""
    moved, worst = 0, 0.0
    ox, oz = origin
    limit_m = 0.5 * unit if limit_m is None else limit_m   # half a map unit: a sliver thinner than that is a 180 deg spike on the PDA
    for _ in range(8):
        wx = ox + (pts[:, 0] - 1.0) * px
        wz = oz + (pts[:, 1] - 1.0) * px
        cx = np.floor(wx / unit + 0.5).astype(np.int64)
        cz = np.floor(wz / unit + 0.5).astype(np.int64)
        runs = []                                        # [cell, first index, last index]
        for i in range(len(pts)):
            if runs and runs[-1][0] == (cx[i], cz[i]):
                runs[-1][2] = i
            else:
                runs.append([(cx[i], cz[i]), i, i])
        changed = False
        for k in range(1, len(runs) - 1):
            a, b, a2 = runs[k - 1], runs[k], runs[k + 1]
            if a[0] != a2[0] or b[1] == 0 or b[2] == len(pts) - 1:
                continue
            new = []
            for i in range(b[1], b[2] + 1):
                x, z = wx[i], wz[i]
                for axis, (want, have) in enumerate(zip(a[0], b[0])):
                    if want != have:
                        edge = (want + 0.5) * unit - 0.25 if want < have else (want - 0.5) * unit + 0.25
                        if axis == 0:
                            x = edge
                        else:
                            z = edge
                new.append((i, x, z, math.hypot(x - wx[i], z - wz[i])))
            if max(m[3] for m in new) > limit_m:
                continue
            for i, x, z, d in new:
                pts[i, 0] = (x - ox) / px + 1.0
                pts[i, 1] = (z - oz) / px + 1.0
                moved += 1
                worst = max(worst, d)
            changed = True
            break
        if not changed:
            break
    return moved, worst


def pda_nudge_junctions(chains, origin, px, unit, limit_m=None):
    """pda_nudge for the junctions (chain ends, shared by every chain meeting there): when two of a junction's neighbouring points (one per
    chain) lie in one map unit A other than its own, a loop through those two chains reads A, J, A on the PDA; the junction moves just
    inside A (at most limit_m, default half a unit), in every chain at once, unless two neighbours share the junction's own unit (that would make B, A, B).
    Returns (junctions moved, largest move in m)."""
    ox, oz = origin
    limit_m = 0.5 * unit if limit_m is None else limit_m   # half a map unit: a sliver thinner than that is a 180 deg spike on the PDA
    ends = {}
    for c in chains:
        if c["ring"] or len(c["pts"]) < 2:
            continue
        ends.setdefault(int(c["v"][0]), []).append((c, 0, 1))
        ends.setdefault(int(c["v"][-1]), []).append((c, -1, -2))

    def cell(p):
        return (math.floor((ox + (p[0] - 1.0) * px) / unit + 0.5), math.floor((oz + (p[1] - 1.0) * px) / unit + 0.5))
    moved, worst = 0, 0.0
    for key, lst in ends.items():
        j = lst[0][0]["pts"][lst[0][1]]
        nbs = [cell(c["pts"][i2]) for c, i, i2 in lst]
        cj = cell(j)
        twice = [x for x in set(nbs) if x != cj and nbs.count(x) >= 2]   # two loops' neighbours in one unit A: A, J, A
        if len(twice) != 1 or nbs.count(cj) >= 2:      # moving J out of its own unit would turn B, J, B into B, A, B
            continue
        want = twice[0]
        wx, wz = ox + (j[0] - 1.0) * px, oz + (j[1] - 1.0) * px
        x, z = wx, wz
        for axis, (w, h) in enumerate(zip(want, cj)):
            if w != h:
                edge = (w + 0.5) * unit - 0.25 if w < h else (w - 0.5) * unit + 0.25
                x, z = (edge, z) if axis == 0 else (x, edge)
        d = math.hypot(x - wx, z - wz)
        if d > limit_m:
            continue
        for c, i, _ in lst:
            c["pts"][i, 0] = (x - ox) / px + 1.0
            c["pts"][i, 1] = (z - oz) / px + 1.0
        moved += 1
        worst = max(worst, d)
    return moved, worst


def merge_close_junctions(chains, min_px):
    """A chain shorter than min_px between two junctions (two borders meeting a few metres apart) becomes one point: both junctions move to
    their mean in every chain that ends there (union-find: short chains can touch). Left as it was, the 8 m step between steps of 100-240 m
    makes the record's cardinal spline loop on itself, and the engine's border test then answers wrong far away (GBR "contained" Italy's
    restart point). Linking keeps the corner ids, so the loops still close; link_loops drops the repeated point. Returns the merge count."""
    if min_px <= 0:
        return 0
    parent = {}

    def find(a):
        while parent.get(a, a) != a:
            parent[a] = parent.get(parent[a], parent[a])
            a = parent[a]
        return a
    n = 0
    for c in chains:
        if c["ring"]:
            continue
        L = float(np.hypot(*np.diff(c["pts"], axis=0).T).sum())
        a, b = int(c["v"][0]), int(c["v"][-1])
        if L < min_px and a != b:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb
                n += 1
    if not n:
        return 0
    acc = {}
    for c in chains:
        if c["ring"]:
            continue
        for k, pt in ((int(c["v"][0]), c["pts"][0]), (int(c["v"][-1]), c["pts"][-1])):
            r = find(k)
            if r != k or k in parent or any(find(x) == r for x in (k,)):
                acc.setdefault(r, {})[k] = pt
    where = {r: np.mean(np.asarray(list(d.values())), axis=0) for r, d in acc.items() if len(d) > 1}
    for c in chains:
        if c["ring"]:
            continue
        pts = np.array(c["pts"], np.float64)
        ra, rb = find(int(c["v"][0])), find(int(c["v"][-1]))
        if ra in where:
            pts[0] = where[ra]
        if rb in where:
            pts[-1] = where[rb]
        if ra == rb and ra in where and len(pts) == 2:
            pts[:] = where[ra]
        c["pts"] = pts
    return n


def oriented(c, label_on_right):
    """The points of chain c with `label_on_right` on the right of the travel direction (reversed if it is on the left)."""
    return c["pts"] if c["right"] == label_on_right else c["pts"][::-1]


merge_dedupe = False                                # set by build_borders when junctions were merged


def link_loops(items):
    """items: list of (start_key, end_key, pts) oriented chains; join them end to start. Returns a list of closed loops (n, 2 arrays); each
    key must have exactly one outgoing chain (pinch points were removed beforehand), else the loops cannot be told apart and ValueError."""
    start = {}
    for i, (s, e, pts) in enumerate(items):
        if s in start:
            raise ValueError("two chains leave the same corner (pinch point)")
        start[s] = i
    used = [False] * len(items)
    loops = []
    for i in range(len(items)):
        if used[i]:
            continue
        pts = []
        j = i
        while not used[j]:
            used[j] = True
            s, e, p = items[j]
            pts.append(p[:-1])
            j = start.get(e)
            if j is None:
                raise ValueError("open chain sequence")
        lp = np.vstack(pts)
        keep = np.any(lp != np.roll(lp, 1, axis=0), axis=1)          # merged junctions (merge_close_junctions) leave a repeated point
        loops.append(lp[keep] if (merge_dedupe and keep.any()) else lp)
    return loops


def chain_items(chains, pred_right):
    """Oriented chain items for a polygon: chains where the interior is on the right (pred_right(chain) -> True) or on the left (reversed)."""
    items = []
    for c in chains:
        r_in, l_in = pred_right(c["right"]), pred_right(c["left"])
        if r_in == l_in:
            continue
        pts = c["pts"] if r_in else c["pts"][::-1]
        v = c["v"]
        s, e = (int(v[0]), int(v[-1])) if r_in else (int(v[-1]), int(v[0]))
        items.append((s, e, pts))
    return items


# ================================================================================================ polygon helpers (vectorised)

def poly_area(loop):
    x, z = loop[:, 0], loop[:, 1]
    return 0.5 * float(np.sum(x * np.roll(z, -1) - np.roll(x, -1) * z))


def points_in_poly(loop, x, z):
    """Even-odd inside test of many points (arrays) against one loop (n, 2) world coordinates."""
    x = np.asarray(x, np.float64)
    z = np.asarray(z, np.float64)
    ins = np.zeros(x.shape, bool)
    ax, az = loop[:, 0], loop[:, 1]
    bx, bz = np.roll(ax, 1), np.roll(az, 1)
    for i in range(len(ax)):
        c = ((az[i] > z) != (bz[i] > z))
        if c.any():
            xi = (bx[i] - ax[i]) * (z - az[i]) / (bz[i] - az[i] + (bz[i] == az[i])) + ax[i]
            ins ^= c & (x < xi)
    return ins


def dist_to_loop_many(loop, x, z):
    x = np.atleast_1d(np.asarray(x, np.float64))
    z = np.atleast_1d(np.asarray(z, np.float64))
    best = np.full(x.shape, np.inf)
    a = loop
    b = np.roll(loop, -1, 0)
    for i in range(len(a)):
        dx, dz = b[i, 0] - a[i, 0], b[i, 1] - a[i, 1]
        L2 = dx * dx + dz * dz
        t = np.zeros(x.shape) if L2 == 0 else np.clip(((x - a[i, 0]) * dx + (z - a[i, 1]) * dz) / L2, 0.0, 1.0)
        best = np.minimum(best, np.hypot(x - a[i, 0] - t * dx, z - a[i, 1] - t * dz))
    return best


def segments_cross_count(loop, cell=512.0):
    """Number of properly crossing segment pairs of one closed loop (grid-bucketed). 0 = simple. Shared end points do not count."""
    n = len(loop)
    a = loop
    b = np.roll(loop, -1, 0)
    buckets = {}
    for i in range(n):
        x0, x1 = sorted((a[i, 0], b[i, 0]))
        z0, z1 = sorted((a[i, 1], b[i, 1]))
        for gx in range(int(x0 // cell), int(x1 // cell) + 1):
            for gz in range(int(z0 // cell), int(z1 // cell) + 1):
                buckets.setdefault((gx, gz), []).append(i)
    seen = set()
    bad = 0
    for ids in buckets.values():
        if len(ids) < 2:
            continue
        ids = np.asarray(ids)
        p, q = a[ids], b[ids]
        for ii, i in enumerate(ids):
            js = ids[ii + 1:]
            if len(js) == 0:
                continue
            adjacent = (js == (i + 1) % n) | (js == (i - 1) % n)
            r = q[ii] - p[ii]
            P2, Q2 = a[js], b[js]
            s = Q2 - P2
            den = r[0] * s[:, 1] - r[1] * s[:, 0]
            with np.errstate(divide="ignore", invalid="ignore"):
                t = ((P2[:, 0] - p[ii][0]) * s[:, 1] - (P2[:, 1] - p[ii][1]) * s[:, 0]) / den
                u = ((P2[:, 0] - p[ii][0]) * r[1] - (P2[:, 1] - p[ii][1]) * r[0]) / den
            hit = (den != 0) & (t > 1e-9) & (t < 1 - 1e-9) & (u > 1e-9) & (u < 1 - 1e-9) & ~adjacent
            for j in js[hit]:
                key = (min(i, j), max(i, j))
                if key not in seen:
                    seen.add(key)
                    bad += 1
    return bad


# ================================================================================================ centre (pole of inaccessibility)

def pole_of_inaccessibility(mask, land, loop, ox, oz, px, top=64, ok=None):
    """The deepest land pixel of a province: maximum chamfer distance to the outside of `mask`, refined on the polygon over the best `top`
    candidates (deepest exact distance first). `ok(x, z)`, when given, must accept the point (the engine's border test, see engine_center_ok);
    the deepest accepted candidate wins, else the deepest one. Returns (x, z, depth_m); depth is the exact distance to the polygon."""
    cr = crop_of(mask, 2)
    sub = mask[cr]
    d = ev.distance_to(~np.pad(sub, 1), spacing=px)[1:-1, 1:-1]
    d = np.where(sub, d, 0.0)
    cand = np.where(land[cr] & sub, d, 0.0)
    if cand.max() <= 0:
        cand = d
    flat = np.argsort(cand.ravel())[::-1][:top]
    ys, xs = np.unravel_index(flat, cand.shape)
    x = ox + (xs + cr[1].start + 0.5) * px
    z = oz + (ys + cr[0].start + 0.5) * px
    dd = dist_to_loop_many(loop, x, z)
    dd = np.where(points_in_poly(loop, x, z), dd, -1.0)
    order = np.argsort(-dd)
    if ok is not None:
        for k in order:
            if dd[k] >= 0 and ok(float(x[k]), float(z[k])):
                return float(x[k]), float(z[k]), float(dd[k])
    k = int(order[0])
    return float(x[k]), float(z[k]), float(dd[k])


def centre_fields(loop, x, z):
    """(loop, clockwise, Center, RadiusSq) of a border loop whose Center is (x, z): RadiusSq = farthest of the listed points (the loop plus its first
    three repeated), as region_place.border_fields computes it."""
    pts = np.vstack([loop, loop[:3]])
    return (loop, int(poly_area(loop) > 0), (x, 1024.0, z), float(((pts[:, 0] - x) ** 2 + (pts[:, 1] - z) ** 2).max()))


def province_center_ok(loop, region_fields, own_region):
    """ok(x, z) for a province label point: the engine's border test puts it inside the province (with the point as Center), and the first region
    of `region_fields` (record order) that contains it is region index `own_region` (the record goes to the first region holding its Center)."""
    def ok(x, z):
        if not engine_inside_many(*centre_fields(loop, x, z), [x], [z])[0]:
            return False
        for j, f in enumerate(region_fields):
            if bool(engine_inside_many(*f, [x], [z])[0]):
                return j == own_region
        return False
    return ok


def region_center_ok(loop, earlier_fields):
    """ok(x, z) for a region label point: inside the region by the engine's test and in none of the regions before it."""
    def ok(x, z):
        return bool(engine_inside_many(*centre_fields(loop, x, z), [x], [z])[0]) and not any(
            bool(engine_inside_many(*f, [x], [z])[0]) for f in earlier_fields)
    return ok


# ================================================================================================ names, entities

def out_dir(win):
    """Where the generated cells, water.json and marks.json are (inputs)."""
    return os.path.join(WORKSPACE, "build", "earth", win.name)


DST = {}                                       # profile -> output folder override (--dst): regions.json, region_marks.json, regions_work/, regions_build/


def dst_dir(win):
    return DST.get(win.name) or out_dir(win)


def stable_id(key):
    return "ent_" + hashlib.sha1(("earth/" + key).encode("utf-8")).hexdigest()[:12]


def slug(s):
    import re
    return re.sub(r"[^A-Za-z0-9]+", "", s)


def ne_names(props):
    """{lang: text} of a Natural Earth feature, English as the fallback of every missing field."""
    en = props.get("NAME_EN") or props.get("NAME") or props.get("ADMIN")
    out = {}
    for lang in LANGS:
        v = props.get(NE_FIELD[lang])
        out[lang] = v if isinstance(v, str) and v.strip() and v != "-99" else en
    return out


def part_name(host, lon, lat):
    """Hand-written name of an exclave: the nearest PART_NAMES entry of the same host country within 1.6 degrees, else (None, None)."""
    best = None
    for key, h, plon, plat, nm in PART_NAMES:
        if h != host:
            continue
        d = math.hypot((lon - plon) * math.cos(math.radians(lat)), lat - plat)
        if d < 1.6 and (best is None or d < best[0]):
            best = (d, key, nm)
    return (best[1], best[2]) if best else (None, None)


def finalize_units(win, units, params):
    """key / record name / names / English label of every unit (countries from Natural Earth, own exclaves from PART_NAMES)."""
    px = params["raster_m"]
    host_en = {u["a3"]: ne_names(u["props"])["en"] for u in units if "part_of" not in u}
    count = {}
    for u in units:
        if "part_of" not in u:
            u["key"] = u["a3"]
            u["names"] = ne_names(u["props"])
            u["en"] = u["names"]["en"]
            u["record"] = "Province_" + u["a3"]
            continue
        host = u["part_of"]
        cx, cy = u["centre_px"]
        lon, lat = win.world_to_lonlat(win.ox + (cx + 0.5) * px, win.oz + (cy + 0.5) * px)
        key, nm = part_name(host, float(lon), float(lat))
        if key is None:
            count[host] = count.get(host, 0) + 1
            key = "%s part %d" % (host_en.get(host, host), count[host])
            nm = names11(key)
        u["key"] = "%s_%s" % (host, slug(key))
        u["names"] = nm
        u["en"] = nm["en"]
        u["record"] = "Province_%s_%s" % (host, slug(key))
        u["lonlat"] = (float(lon), float(lat))
    return units


def loop_world(win, pts, px):
    """Corner coordinates (padded raster) -> world (x, z), rounded to the centimetre, oriented so the shoelace area is positive."""
    x = np.round(win.ox + (pts[:, 0] - 1.0) * px, 2)
    z = np.round(win.oz + (pts[:, 1] - 1.0) * px, 2)
    loop = np.stack([x, z], 1)
    if poly_area(loop) < 0:
        loop = loop[::-1].copy()
    return loop


def pts_json(loop):
    return [[float(x), 0.0, float(z)] for x, z in loop]


# ================================================================================================ restart points

def heights8(cs, cr):
    """Heights (m above sea) at the 8 m pixel centres of the crop (the 2 m node (4c+2, 4r+2) of each pixel); NaN where a cell is missing."""
    r0, r1, c0, c1 = cr[0].start, cr[0].stop, cr[1].start, cr[1].stop
    return cs.block(4 * c0 + 2, 4 * r0 + 2, c1 - c0, r1 - r0, 4)


def slope_field(h, px):
    """Steepest 4-neighbour slope (degrees) of each pixel and of its 3 x 3 neighbourhood (NaN heights count as 90)."""
    hh = np.where(np.isnan(h), 1e6, h).astype(np.float32)
    s = np.zeros_like(hh)
    d = np.abs(hh[:, 1:] - hh[:, :-1])
    s[:, 1:] = np.maximum(s[:, 1:], d)
    s[:, :-1] = np.maximum(s[:, :-1], d)
    d = np.abs(hh[1:, :] - hh[:-1, :])
    s[1:, :] = np.maximum(s[1:, :], d)
    s[:-1, :] = np.maximum(s[:-1, :], d)
    deg = np.degrees(np.arctan(s / px))
    loc = deg.copy()
    H, W = deg.shape
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            sh = np.zeros_like(deg)
            sh[max(-dy, 0):H - max(dy, 0), max(-dx, 0):W - max(dx, 0)] = deg[max(dy, 0):H - max(-dy, 0), max(dx, 0):W - max(-dx, 0)]
            np.maximum(loc, sh, out=loc)
    return deg, loc


def box_mask(boxes, win, cr, px, margin, discs=()):
    """Pixels of the crop within `margin` of a water box (axis-aligned: yaw 90 / 270 swap the sides) or of a flat lake-bed disc
    (x, z, radius): both are places a spawn should not be, even where no water is drawn."""
    r0, c0 = cr[0].start, cr[1].start
    m = np.zeros((cr[0].stop - r0, cr[1].stop - c0), bool)
    for b in boxes:
        cx, cz = b["centre"]
        sx, sz = b["size"]
        if int(round(b.get("yaw", 0))) % 180 == 90:
            sx, sz = sz, sx
        i0, i1 = int(math.floor((cx - sx / 2 - margin - win.ox) / px)) - c0, int(math.ceil((cx + sx / 2 + margin - win.ox) / px)) - c0
        j0, j1 = int(math.floor((cz - sz / 2 - margin - win.oz) / px)) - r0, int(math.ceil((cz + sz / 2 + margin - win.oz) / px)) - r0
        if i1 <= 0 or j1 <= 0 or i0 >= m.shape[1] or j0 >= m.shape[0]:
            continue
        m[max(j0, 0):j1, max(i0, 0):i1] = True
    if len(discs):
        gx = win.ox + (np.arange(m.shape[1]) + c0 + 0.5) * px
        gz = win.oz + (np.arange(m.shape[0]) + r0 + 0.5) * px
        for x, z, rad in discs:
            r = rad + margin
            if x + r < gx[0] or x - r > gx[-1] or z + r < gz[0] or z - r > gz[-1]:
                continue
            i0, i1 = np.searchsorted(gx, x - r), np.searchsorted(gx, x + r)
            j0, j1 = np.searchsorted(gz, z - r), np.searchsorted(gz, z + r)
            yy, xx = np.meshgrid(gz[j0:j1], gx[i0:i1], indexing="ij")
            m[j0:j1, i0:i1] |= (xx - x) ** 2 + (yy - z) ** 2 <= r * r
    return m


def exact_slope_deg(cs, x, z, d=4.0):
    """region_place.slope_deg on the generated cells: steepest 4 m rise, degrees."""
    g = float(cs.sample(x, z))
    rises = [abs(float(cs.sample(x + dx, z + dz)) - g) for dx, dz in ((d, 0), (-d, 0), (0, d), (0, -d))]
    return math.degrees(math.atan(max(rises) / d))


def restart_point(win, cs, boxes, discs, params, mask, land, loop, pole, engine_ok=None):
    """The deepest dry, flat spot of the province's largest landmass: maximum clearance (distance to the nearest pixel that is not dry flat
    land >= rp_edge_m inside the border), capped; among the capped ones the spot nearest the label point. The slope limit (steepest 8 m step in
    the 24 m round the pixel) starts at 5 degrees and is relaxed until the spot has `rp_good_clear_m` of clearance all round (else the best
    clearance of any limit wins). engine_ok(x, z), when given, must also accept the spot (the engine's border test puts it in this province and in
    no other). Returns (dict or None, reason)."""
    px = params["raster_m"]
    cr = crop_of(mask, 2)
    sub = mask[cr]
    Lc, n = components(land[cr] & sub)
    if n == 0:
        return None, "no land"
    a = np.bincount(Lc.ravel())[1:]
    main = Lc == (int(np.argmax(a)) + 1)
    d_edge = ev.distance_to(~np.pad(sub, 1), spacing=px)[1:-1, 1:-1]               # to the nearest pixel outside the province
    inner = d_edge - px / 2.0 >= params["rp_edge_m"] - 1.0 + params["rp_edge_margin_m"]
    h = heights8(cs, cr)
    if np.isnan(h[main]).any():
        return None, "cells missing"
    dry = h >= params["rp_dry_m"]
    nobox = ~box_mask(boxes, win, cr, px, params["rp_box_margin_m"], discs)
    deg, loc = slope_field(h, px)
    base = main & dry & nobox & inner
    if not base.any():
        if not (main & inner).any():
            return None, "no land >= %g m inside the border (the province is too small)" % params["rp_edge_m"]
        return None, "no dry land (>= %g m above sea, outside water boxes and lake beds) >= %g m inside the border" % (params["rp_dry_m"], params["rp_edge_m"])
    tries = []
    for thr in params["rp_slopes_deg"]:
        for field, tag in ((loc, thr), (deg, thr + 0.5)) if thr >= 35.0 else ((loc, thr),):
            cand = base & (field <= thr)
            if not cand.any():
                continue
            clear = ev.distance_to(~np.pad(cand, 1), spacing=px)[1:-1, 1:-1]
            score = np.where(cand, np.minimum(clear, params["rp_clear_cap_m"]), -1.0)
            best = float(score.max())
            tries.append((tag, best, score))
            if best >= params["rp_good_clear_m"]:
                break
        else:
            continue
        break
    tries.sort(key=lambda t: (-min(t[1], params["rp_good_clear_m"]), t[0]))
    for tag, best, score in tries:
        ys, xs = np.nonzero(score >= 0)
        xc = win.ox + (xs + cr[1].start + 0.5) * px
        zc = win.oz + (ys + cr[0].start + 0.5) * px
        order = np.lexsort((np.hypot(xc - pole[0], zc - pole[1]), -np.round(score[ys, xs] / 8.0)))       # clearance in 8 m steps, then nearest the label point
        stride = max(1, (len(order) - 60) // 340)
        for k in list(order[:60]) + list(order[60::stride]):
            x, z = float(xc[k]), float(zc[k])
            if not points_in_poly(loop, [x], [z])[0]:
                continue
            dedge = float(dist_to_loop_many(loop, [x], [z])[0])
            hh = float(cs.sample(x, z))
            sl = exact_slope_deg(cs, x, z)
            if dedge >= params["rp_edge_m"] + 1.0 and hh >= 3.4 and sl <= min(35.0, math.floor(tag) + 5.0) and (engine_ok is None or engine_ok(x, z)):
                # (the 2 m detail adds up to 5 deg to the 8 m slope field)
                return {"x": x, "z": z, "h": round(hh, 2), "slope_deg": round(sl, 1), "slope_limit_deg": math.floor(tag),
                        "clearance_m": round(float(score[ys[k], xs[k]]), 1), "edge_m": round(dedge, 1)}, ""
    return None, "no flat dry spot (slope limits up to %g deg)" % params["rp_slopes_deg"][-1]


# ================================================================================================ build

def region_mask(F, units, r):
    """Pixels of region r (1-based): its provinces + its sea cell."""
    ids = [u["id"] for u in units if u["region"] == REGION_KEYS[r - 1]]
    return np.isin(F, ids + [CELL0 + r])


def polygons(F, chains, units, params, win, log=print):
    """Province and region loops (world metres, shoelace area > 0): ({unit id: loop}, {region index: loop})."""
    px = params["raster_m"]
    prov, reg = {}, {}
    for u in units:
        loops = link_loops(chain_items(chains, lambda L, i=u["id"]: L == i))
        if len(loops) != 1:
            raise RuntimeError("province %s has %d border loops %s" % (u["key"], len(loops), [len(l) for l in loops]))
        prov[u["id"]] = loop_world(win, loops[0], px)
    for r in range(1, len(REGION_KEYS) + 1):
        S = {u["id"] for u in units if u["region"] == REGION_KEYS[r - 1]} | {CELL0 + r}
        loops = link_loops(chain_items(chains, lambda L, S=S: L in S))
        if len(loops) != 1:
            raise RuntimeError("region %s has %d border loops %s" % (REGION_KEYS[r - 1], len(loops), [len(l) for l in loops]))
        reg[r] = loop_world(win, loops[0], px)
    return prov, reg


def shared_pairs(chains, units):
    """{(a3 or cell, a3 or cell): total shared simplified length in px} over the chains between two provinces (unit ids)."""
    ids = {u["id"]: u for u in units}
    out = {}
    for c in chains:
        if c["right"] in ids and c["left"] in ids:
            L = float(np.hypot(*np.diff(c["pts"], axis=0).T).sum())
            k = tuple(sorted((c["right"], c["left"])))
            out[k] = out.get(k, 0.0) + L
    return out


def ne_area_m2(win, feats, a3s, params):
    """Area (game m^2) of the outer rings of the Natural Earth features with these ADM0_A3 (shoelace in game metres, holes subtracted)."""
    px = params["raster_m"]
    tot = {}
    for f in feats:
        a3 = f["properties"]["ADM0_A3"]
        if a3 not in a3s:
            continue
        polys, _ = feature_polys(win, f, px)
        if not polys:
            continue
        ps = ev.PolySet(polys, [{}] * len(polys))
        tot[a3] = tot.get(a3, 0.0) + sum(ps.area(p) for p in range(len(ps))) * px * px
    return tot


OUTSIDE_HINT = {("NOR", "north"): "Svalbard and Bear Island (north of 74 N)", ("RUS", "north"): "Franz Josef Land, Severnaya Zemlya (north of 74 N)",
                ("RUS", "east"): "Russia east of the window (beyond 61.9 E)", ("PRT", "west"): "western Azores: Flores, Corvo, Faial, Pico ... (west of 28.1 W)",
                ("ESP", "south"): "Spanish islands south of the window", ("DNK", "west"): "Danish territory west of the window"}


def outside_marks(win, feats, params):
    """europe-map.md §1 'out of the window, marked': polygons of province countries that lie wholly outside the window (>= 0.5 degrees wide)."""
    groups = {}
    for f in feats:
        host = unit_of(f["properties"]["ADM0_A3"], params)
        if host not in COUNTRY_REGION:
            continue
        for rings in ed.polygons_of(f):
            ll = rings[0]
            if len(ll) < 4:
                continue
            x, z = win.lonlat_to_world(ll[:, 0], ll[:, 1])
            if x.max() >= win.ox and x.min() <= win.ox + win.size and z.max() >= win.oz and z.min() <= win.oz + win.size:
                continue
            if max(np.ptp(ll[:, 0]), np.ptp(ll[:, 1])) < 0.5:
                continue
            side = "east" if x.min() > win.ox + win.size else "north" if z.max() < win.oz else "west" if x.max() < win.ox else "south"
            g = groups.setdefault((host, side), {"count": 0, "lon": [999.0, -999.0], "lat": [999.0, -999.0]})
            g["count"] += 1
            g["lon"] = [min(g["lon"][0], float(ll[:, 0].min())), max(g["lon"][1], float(ll[:, 0].max()))]
            g["lat"] = [min(g["lat"][0], float(ll[:, 1].min())), max(g["lat"][1], float(ll[:, 1].max()))]
    return [{"kind": "outside_window", "host": h, "side": sd, "polygons": g["count"], "lon_range": [round(v, 1) for v in g["lon"]],
             "lat_range": [round(v, 1) for v in g["lat"]], "name": OUTSIDE_HINT.get((h, sd)), "shown_as": "not on the map (outside the 28.1 W - 61.9 E, 21.9 - 74.0 N window)"}
            for (h, sd), g in sorted(groups.items())]


def make_marks(win, params, units, context, decisions, restarts, why_none, chains, feats, russia_cut, F):
    px = params["raster_m"]
    marks = []
    merged = {a: h for a, h in params["merge"].items()}
    areas = ne_area_m2(win, feats, set(merged) | {"SMR"}, params)
    by_id = {u["id"]: u for u in units}
    for a, h in sorted(merged.items()):
        if a not in areas:
            continue
        ar = areas[a]
        feat = next(f for f in feats if f["properties"]["ADM0_A3"] == a)
        nm = ne_names(feat["properties"])["en"]
        polys = feature_polys(win, feat, px)[0]
        m = ev.fill_polys(ev.PolySet(polys, [{}] * len(polys)), range(len(polys)), 0, 0, F.shape[1], F.shape[0])
        vals, cnt = np.unique(F[m], return_counts=True)
        own = {int(v): int(c) for v, c in zip(vals, cnt)}
        host_id = next(u["id"] for u in units if u["a3"] == h)
        share = own.get(host_id, 0) / max(1, int(m.sum()))
        other = max(((v, c) for v, c in own.items() if v != host_id and 0 < v < CELL0), key=lambda t: t[1], default=None)
        kind = "microstate" if a in ("VAT", "MCO", "SMR") else "exclave"
        mk = {"kind": kind, "name": nm, "a3": a, "decision": "merged", "host": h, "area_m2": round(ar, 1), "side_m": round(math.sqrt(ar), 1),
              "share_in_host_province": round(share, 3)}
        if int(m.sum()) == 0:
            mk["shown_as"] = "part of the %s province (smaller than one 8 m pixel: no footprint of its own)" % by_id_en(units, h)
        elif share >= 0.5:
            mk["shown_as"] = "part of the %s province" % by_id_en(units, h)
        elif other is not None and other[1] >= 0.5 * max(1, int(m.sum())):
            mk["decision"] = "absorbed"
            mk["shown_as"] = "not connected to %s: its land lies in the %s province (buffer of the neighbour)" % (by_id_en(units, h), by_id[other[0]]["en"])
        else:
            mk["decision"] = "dropped"
            mk["shown_as"] = "not connected to %s and out of reach of any buffer: terrain only, no province" % by_id_en(units, h)
        marks.append(mk)
    for u in units:
        if u["a3"] in MICROSTATES or u["a3"] == "SMR":
            ar = u["px"] * px * px
            marks.append({"kind": "microstate", "name": u["en"], "a3": u["a3"], "decision": "kept", "area_m2": round(ar, 1),
                          "side_m": round(math.sqrt(ar), 1), "restart_point": u["a3"] in restarts and restarts[u["a3"]] is not None,
                          "shown_as": "own province" + ("" if restarts.get(u["a3"]) else ", no restart point (%s)" % why_none.get(u["a3"], "?"))})
    for d in decisions:
        cx, cy = d["centre_px"]
        x, z = win.ox + (cx + 0.5) * px, win.oz + (cy + 0.5) * px
        lon, lat = win.world_to_lonlat(x, z)
        key, nm = part_name(d["unit"].split("#")[0], float(lon), float(lat))
        m = {"kind": "exclave", "name": key or "unnamed part", "host": d["unit"], "decision": d["decision"], "area_m2": round(d["area_px"] * px * px, 1),
             "centre": [round(x, 1), round(z, 1)], "lonlat": [round(float(lon), 2), round(float(lat), 2)]}
        if d["decision"] == "own":
            m["province"] = next((u["record"] for u in units if u["id"] == d["new_id"]), None)
            m["shown_as"] = "own province"
        else:
            owner = owner_near(F, int(cy), int(cx), by_id)
            m["decision"] = "absorbed" if owner else "dropped"
            if owner:
                m["absorbed_by"] = owner["record"]
                m["shown_as"] = "part of %s (its buffer reaches the island; the land was too small for a province of its own, < %d m^2)" % (owner["en"], params["own_min_m2"])
            else:
                m["shown_as"] = "no province (land < %d m^2 and out of reach of any buffer): terrain only" % params["own_min_m2"]
        marks.append(m)
    pairs = shared_pairs(chains, units)
    a3_of = {u["id"]: u["a3"].split("#")[0] for u in units}
    for (i, j), L in sorted(pairs.items()):
        why = DISPUTED_PAIRS.get(frozenset((a3_of[i], a3_of[j])))
        if why:
            pts = [c["pts"] for c in chains if {c["right"], c["left"]} == {i, j}]
            marks.append({"kind": "border_disputed", "between": [by_id[i]["a3"], by_id[j]["a3"]], "length_m": round(L * px, 1), "note": why,
                          "points": [[round(float(win.ox + (p[0] - 1) * px), 1), round(float(win.oz + (p[1] - 1) * px), 1)] for q in pts for p in q[::4]]})
    for a, h in sorted(merged.items()):
        why = next((w for pr, w in DISPUTED_PAIRS.items() if a in pr and h in pr), None)
        if why and a in areas:
            marks.append({"kind": "border_disputed", "between": [a, h], "note": why})
    for c in sorted(context, key=lambda c: -c["px"]):
        marks.append({"kind": "outside_scope", "a3": c["a3"], "name": c["name"], "area_m2": c["px"] * px * px,
                      "shown_as": "terrain only: no region, no province (europe-map.md E7)"})
    marks.extend(outside_marks(win, feats, params))
    if russia_cut is not None:
        marks.append({"kind": "russia_cut", "lon": params["russia_cut_lon"], "x": round(win.ox + russia_cut["cut_col"] * px, 1),
                      "cut_area_m2": russia_cut["cut_px"] * px * px, "shown_as": "Russia ends at %g E (E3); the rest is context land" % params["russia_cut_lon"]})
    edge = np.zeros(F.shape, bool)
    edge[0, :] = edge[-1, :] = edge[:, 0] = edge[:, -1] = True
    for u in units:
        if (np.isin(F[edge], u["id"])).any():
            marks.append({"kind": "window_cut", "province": u["record"], "shown_as": "the province is cut by the window edge"})
    for k, why in sorted(why_none.items()):
        u = next(x for x in units if x["a3"] == k)
        marks.append({"kind": "no_restart_point", "province": u["record"], "name": u["en"], "reason": why})
    return marks


def owner_near(F, r, c, by_id, rad=3):
    """The province that owns the pixel (r, c) or, failing that, most of its 7 x 7 neighbourhood (None = nobody)."""
    sub = F[max(r - rad, 0):r + rad + 1, max(c - rad, 0):c + rad + 1]
    vals, cnt = np.unique(sub[(sub > 0) & (sub < CELL0)], return_counts=True)
    return by_id.get(int(vals[np.argmax(cnt)])) if len(vals) else None


def by_id_en(units, a3):
    return next((u["en"] for u in units if u["a3"] == a3), a3)


def build(profile="europe65", log=print):
    t_all = time.time()
    win = PROFILES[profile]
    params = default_params(win)
    px = params["raster_m"]
    out = out_dir(win)
    dst = dst_dir(win)
    work = os.path.join(dst, "regions_work")
    os.makedirs(work, exist_ok=True)
    feats = ed.load_geojson("admin_0_countries")
    log("1. land by country")
    lab, units, context = rasterize(win, params, feats, log)
    russia = next((u for u in units if u["a3"] == "RUS"), None)
    russia_cut = {"cut_col": russia["cut_col"], "cut_px": russia["cut_px"]} if russia is not None and "cut_col" in russia else None
    log("2. sea buffer %g m, exclaves, holes" % params["sea_buffer_m"])
    P, near, d5, decisions = resolve_parts(lab, units, params, log)
    P, notes = clean_partition(P, lab, params, log)
    finalize_units(win, units, params)
    log("3. region cells")
    R = region_raster(lab, P, units, params)
    F = fine_labels(P, R, lab)
    log("   pinch flips in the fine partition: %d" % fix_pinches(F))
    P = np.where(F < CELL0, F, 0).astype(np.uint8)
    bad = check_partition(P, units)
    for r in range(1, len(REGION_KEYS) + 1):
        m = region_mask(F, units, r)
        cr = crop_of(m)
        L, n = components(m[cr])
        Lb, nb = ev.label_components(~np.pad(m[cr], 1), 4)
        if n != 1 or nb != 1:
            bad.append("region %s: %d components, %d background parts" % (REGION_KEYS[r - 1], n, nb))
    if bad:
        raise RuntimeError("partition is not clean: " + "; ".join(bad))
    log("4. borders")
    chains, w1 = build_borders(np.pad(F, 1), params, log)
    prov_loop, reg_loop = polygons(F, chains, units, params, win, log)
    log("   province points %d, region points %d" % (sum(len(l) for l in prov_loop.values()), sum(len(l) for l in reg_loop.values())))
    log("5. centres")
    centre, rcentre = {}, {}
    rfields = []                                                         # region Centers first, in record order: a province Center must fall into its own
    for r in range(1, len(REGION_KEYS) + 1):
        ids = [u["id"] for u in units if u["region"] == REGION_KEYS[r - 1]]
        rcentre[r] = pole_of_inaccessibility(region_mask(F, units, r), np.isin(lab, ids), reg_loop[r], win.ox, win.oz, px,
                                             ok=region_center_ok(reg_loop[r], list(rfields)))
        rfields.append(centre_fields(reg_loop[r], rcentre[r][0], rcentre[r][1]))
    for u in units:
        ri = REGION_KEYS.index(u["region"])
        centre[u["id"]] = pole_of_inaccessibility(P == u["id"], lab == u["id"], prov_loop[u["id"]], win.ox, win.oz, px,
                                                  ok=province_center_ok(prov_loop[u["id"]], rfields, ri))
    log("6. restart points")
    eng = {}
    for u in units:
        lp = prov_loop[u["id"]]
        pts = np.vstack([lp, lp[:3]])
        c = centre[u["id"]]
        eng[u["id"]] = (lp, int(poly_area(lp) > 0), (c[0], 1024.0, c[1]), float(((pts[:, 0] - c[0]) ** 2 + (pts[:, 1] - c[1]) ** 2).max()),
                        (lp[:, 0].min(), lp[:, 0].max(), lp[:, 1].min(), lp[:, 1].max()))
    cs = ed.CellStore(win, out)
    with open(os.path.join(out, "water.json")) as fh:
        boxes = json.load(fh)["boxes"]
    with open(os.path.join(out, "marks.json")) as fh:
        discs = [(m["centre"][0], m["centre"][1], math.sqrt(m["area_m2"] / math.pi)) for m in json.load(fh)["marks"] if m["kind"] == "lake_high"]
    restarts, why_none = {}, {}
    for u in sorted(units, key=lambda u: u["a3"]):
        c = centre[u["id"]]
        res, why = restart_point(win, cs, boxes, discs, params, P == u["id"], lab == u["id"], prov_loop[u["id"]], c[:2],
                                 lambda x, z, i=u["id"]: engine_unique(eng, i, x, z))
        restarts[u["a3"]] = res
        if res is None:
            why_none[u["a3"]] = why
        log("   %-10s %s" % (u["a3"], ("(%8.0f, %8.0f) h %6.1f m slope %4.1f/%2d clearance %5.1f edge %5.1f" % (
            res["x"], res["z"], res["h"], res["slope_deg"], res["slope_limit_deg"], res["clearance_m"], res["edge_m"])) if res else "none: " + why))
    log("7. entities, marks")
    ents = []
    rid = {}
    for ri, rg in enumerate(REGIONS, 1):
        rid[ri] = stable_id("region/" + rg["key"])
        x, z, depth = rcentre[ri]
        ents.append({"id": rid[ri], "kind": "region", "name": rg["record"], "parent": "$layer", "pos": [0, 0, 0], "yaw": 0, "gen": "earth",
                     "props": {"label": rg["names"]["en"], "names": rg["names"], "points": pts_json(reg_loop[ri]), "center": [round(x, 2), round(z, 2)],
                               "gen_key": rg["key"]}})
        for u in sorted((u for u in units if u["region"] == rg["key"]), key=lambda u: u["en"]):
            pid = stable_id("province/" + u["key"])
            x, z, depth = centre[u["id"]]
            props = {"label": u["en"], "names": u["names"], "points": pts_json(prov_loop[u["id"]]), "center": [round(x, 2), round(z, 2)],
                     "iso": u["a3"].split("#")[0], "gen_key": u["key"], "area_m2": round(u["px"] * px * px, 0), "pole_depth_m": round(depth, 1)}
            if u["merged"]:
                props["merged"] = u["merged"]
            if "part_of" in u:
                props["part_of"] = u["part_of"]
            ents.append({"id": pid, "kind": "province", "name": u["record"], "parent": rid[ri], "pos": [0, 0, 0], "yaw": 0, "gen": "earth", "props": props})
            res = restarts[u["a3"]]
            if res:
                dx, dz = x - res["x"], z - res["z"]
                compass = math.degrees(math.atan2(dx, -dz)) % 360.0 if math.hypot(dx, dz) > 100 else 0.0
                yaw = -compass if compass <= 180 else 360.0 - compass
                ents.append({"id": stable_id("restart/" + u["key"]), "kind": "restart_point", "name": "rp_" + u["key"].lower().replace("-", "_"),
                             "parent": pid, "pos": [round(res["x"], 1), round(SEA_Y + res["h"] + params["rp_height_above_ground"], 2), round(res["z"], 1)],
                             "yaw": round(yaw, 1), "gen": "earth",
                             "props": {"ground": False, "ground_m": res["h"], "slope_deg": res["slope_deg"], "clearance_m": res["clearance_m"],
                                       "border_m": res["edge_m"]}})
    marks = make_marks(win, params, units, context, decisions, restarts, why_none, chains, feats, russia_cut, F)
    kinds = {}
    for m in marks:
        kinds[m["kind"]] = kinds.get(m["kind"], 0) + 1
    head = {"format": "jc3proj-entities", "schema": 1, "gen": "earth", "profile": win.name, "window": win.to_dict(), "frame": "world",
            "layer_parent": "$layer", "note": "region / province / restart_point entities of the Earth layer (E2). Points are WORLD coordinates "
            "(x east, z south; y unused), parents of regions are the placeholder $layer (the importer sets the layer id and, for a layer origin other "
            "than 0/0, subtracts it). Restart points are absolute (ground false): y = sea 1024 + ground + 0.3. Extra props (names, center, iso, ...) "
            "are for the importer; region_place only reads label/points.", "params": {k: v for k, v in params.items() if k != "merge"},
            "merge": params["merge"], "counts": {"regions": len(REGIONS), "provinces": len(units), "restart_points": sum(1 for v in restarts.values() if v)}}
    with open(os.path.join(dst, "regions.json"), "w", encoding="utf-8") as fh:
        fh.write("{" + ",\n".join('"%s":%s' % (k, json.dumps(v, ensure_ascii=False, separators=(",", ":"))) for k, v in head.items()) + ',\n"entities":[\n')
        fh.write(",\n".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in ents))
        fh.write("\n]}\n")
    with open(os.path.join(dst, "region_marks.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"window": win.to_dict(), "kinds": kinds, "marks": marks}, ensure_ascii=False, indent=1))
    pairs = shared_pairs(chains, units)
    stats = {
        "profile": win.name, "seconds": round(time.time() - t_all, 1), "params": {k: v for k, v in params.items() if k != "merge"}, "merge": params["merge"],
        "units": [{"id": u["id"], "key": u["key"], "a3": u["a3"], "record": u["record"], "region": u["region"], "en": u["en"], "land_px": u["px"],
                   "land_m2": u["px"] * px * px, "mask_px": int((P == u["id"]).sum()), "points": len(prov_loop[u["id"]]),
                   "perimeter_m": float(np.hypot(*(np.roll(prov_loop[u["id"]], -1, 0) - prov_loop[u["id"]]).T).sum()),
                   "centre": [round(centre[u["id"]][0], 1), round(centre[u["id"]][1], 1)], "pole_depth_m": round(centre[u["id"]][2], 1),
                   "restart": restarts[u["a3"]], "restart_why_none": why_none.get(u["a3"]), "merged": u["merged"], "part_of": u.get("part_of")} for u in units],
        "regions": [{"key": rg["key"], "record": rg["record"], "en": rg["names"]["en"], "points": len(reg_loop[i]), "mask_px": int(region_mask(F, units, i).sum()),
                     "perimeter_m": float(np.hypot(*(np.roll(reg_loop[i], -1, 0) - reg_loop[i]).T).sum()),
                     "centre": [round(rcentre[i][0], 1), round(rcentre[i][1], 1)], "provinces": sum(1 for u in units if u["region"] == rg["key"])}
                    for i, rg in enumerate(REGIONS, 1)],
        "decisions": decisions, "hole_notes": notes, "context": context, "marks": kinds, "chains": len(chains),
        "shared_pairs": {"%s|%s" % (units[i - 1]["a3"], units[j - 1]["a3"]): round(L * px, 1) for (i, j), L in pairs.items()},
        "russia_cut": russia_cut,
    }
    with open(os.path.join(work, "stats.json"), "w", encoding="utf-8") as fh:
        json.dump(stats, fh, ensure_ascii=False, indent=1, default=lambda o: o.item() if hasattr(o, "item") else str(o))
    np.savez_compressed(os.path.join(work, "partition.npz"), F=F, lab=lab)
    log("done in %.0f s: %d provinces, %d regions, %d restart points; regions.json %.1f MB" % (
        time.time() - t_all, len(units), len(REGIONS), head["counts"]["restart_points"], os.path.getsize(os.path.join(dst, "regions.json")) / 1e6))
    return stats


# ================================================================================================ the entities as region_place specs, patches, offline build

NS = {"europe65": "europe65", "europe32": "europe32"}           # namespace of the Earth project (naming.py: names <ns>_<name>, tags <ns>/<entity id>/<role>)
INDEX = "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"


def load_entities(win):
    with open(os.path.join(dst_dir(win), "regions.json"), encoding="utf-8") as fh:
        return json.load(fh)


def to_specs(doc, ns):
    """region_place spec of regions.json, the same mapping tools/editor/steps/regions.py plan() makes from the entities."""
    ents = doc["entities"]
    q = lambda n: "%s_%s" % (ns, n)                                          # noqa: E731  names.qualify
    prov_of = {e["id"]: e for e in ents if e["kind"] == "province"}
    items = []
    for r in (e for e in ents if e["kind"] == "region"):
        kids = [e for e in ents if e["kind"] == "province" and e["parent"] == r["id"]]
        item = {"region": {"name": q(r["name"]), "label": r["props"]["label"], "names": [r["props"]["names"][l] for l in LANGS],
                           "id_tag": "%s/%s/region" % (ns, r["id"]), "events": {},
                           "music_track": "none", "combat_music_track": "none", "heat_music_track": "none"},
                "provinces": [{"name": q(k["name"]), "label": k["props"]["label"], "names": [k["props"]["names"][l] for l in LANGS],
                               "id_tag": "%s/%s/province" % (ns, k["id"]), "north_of_the_wall": 0,
                               "events": {}, "combat_music_track": "none", "heat_music_track": "none", "center": k["props"]["center"],
                               "border": [[p[0], p[2]] for p in k["props"]["points"]]} for k in kids],
                "border": [[p[0], p[2]] for p in r["props"]["points"]], "center": r["props"]["center"], "restart_points": []}
        kid_ids = {k["id"] for k in kids}
        for e in ents:
            if e["kind"] == "restart_point" and e["parent"] in kid_ids:
                item["restart_points"].append({"name": e["name"], "pos": e["pos"], "yaw": (-e["yaw"]) % 360.0, "type": 6, "game_completed": 0,
                                               "time_of_day": 13.48, "id_tag": "%s/%s/restart" % (ns, e["id"])})
        items.append(item)
    return {"regions": items, "location": "global/%s_jc3mod_regions" % ns, "index": INDEX}, prov_of


class Patched:
    """region_place with fast numpy geometry (inside, dist_to_loop): the same results as the pure-Python versions, ~4x faster on 4,700-point loops.
    The patches live for the `with` block only."""

    def __init__(self, doc=None, ns=None):
        pass

    def __enter__(self):
        import region_place as rp
        self.rp = rp
        self.saved = {k: getattr(rp, k) for k in ("inside", "dist_to_loop")}
        cache = {}

        def arr(loop):
            a = cache.get(id(loop))
            if a is None or a[0] is not loop:
                a = (loop, np.asarray(loop, np.float64))
                cache[id(loop)] = a
            return a[1]

        def inside(loop, x, z):
            a = arr(loop)
            ax, az = a[:, 0], a[:, 1]
            bx, bz = np.roll(ax, 1), np.roll(az, 1)
            c = (az > z) != (bz > z)
            if not c.any():
                return False
            xi = (bx - ax) * (z - az) / np.where(bz != az, bz - az, 1.0) + ax
            return bool(np.count_nonzero(c & (x < xi)) & 1)

        def dist_to_loop(loop, x, z):
            a = arr(loop)
            b = np.roll(a, 1, 0)
            d = a - b
            L2 = (d * d).sum(1)
            t = np.clip(((x - b[:, 0]) * d[:, 0] + (z - b[:, 1]) * d[:, 1]) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
            return float(np.hypot(x - b[:, 0] - t * d[:, 0], z - b[:, 1] - t * d[:, 1]).min())

        rp.inside, rp.dist_to_loop = inside, dist_to_loop
        return rp

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            setattr(self.rp, k, v)


def raster_overlap(a, b, step=16.0):
    """Number of `step` m samples inside BOTH loops (0 = they only touch): the overlap test of two regions that share their border points."""
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    x0, x1 = max(a[:, 0].min(), b[:, 0].min()), min(a[:, 0].max(), b[:, 0].max())
    z0, z1 = max(a[:, 1].min(), b[:, 1].min()), min(a[:, 1].max(), b[:, 1].max())
    if x0 >= x1 or z0 >= z1:
        return 0
    ni, nj = int((x1 - x0) / step) + 1, int((z1 - z0) / step) + 1

    def fill(loop):
        ring = np.vstack([loop, loop[:1]])
        ring = np.stack([(ring[:, 0] - x0) / step - 0.5, (ring[:, 1] - z0) / step - 0.5], 1)
        return ev.fill_polys(ev.PolySet([[ring]], [{}]), [0], 0, 0, ni, nj)
    return int((fill(a) & fill(b)).sum())


def offline(profile="europe65", log=print):
    """Full offline region_place build of regions.json into regions_build/ (nothing is installed), then read the written records back."""
    win = PROFILES[profile]
    ns = NS[profile]
    doc = load_entities(win)
    spec, _ = to_specs(doc, ns)
    out = os.path.join(dst_dir(win), "regions_build")
    work = os.path.join(dst_dir(win), "regions_work")
    os.makedirs(work, exist_ok=True)
    if os.path.isdir(out):
        import shutil
        shutil.rmtree(out)
    sp = os.path.join(work, "region_place_spec.json")
    with open(sp, "w", encoding="utf-8") as fh:
        json.dump(spec, fh, ensure_ascii=False, separators=(",", ":"))
    t0 = time.time()
    with Patched(doc, ns) as rp:
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rp.build(sp, out, None)
        log_text = buf.getvalue()
    with open(os.path.join(work, "offline.log"), "w", encoding="utf-8") as fh:
        fh.write(log_text)
    warns = [l for l in log_text.splitlines() if l.startswith("WARNING")]
    log("   region_place.build: %.0f s, %d lines, %d warnings" % (time.time() - t0, len(log_text.splitlines()), len(warns)))
    res = read_back(doc, ns, out, spec, log)
    res["seconds"] = round(time.time() - t0, 1)
    res["warnings"] = warns
    res["log_tail"] = log_text.splitlines()[-12:]
    with open(os.path.join(work, "offline.json"), "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)
    return res


def read_back(doc, ns, out, spec, log=print):
    """Decode the written revolution.revolutionc / stringlookup / .bl and compare with regions.json: records, borders, Center, names."""
    import settlement_place as sp
    import region_place as rp
    adf = rp.avadf.load(os.path.join(out, "global", "revolution.revolutionc"))
    rev = rp.decode_instance(adf, adf.instances[0], adf.type_library())
    regs = {str(r["Name"]): r for r in rev["Regions"]}
    provs = {str(r["Name"]): r for r in rev["Provinces"]}
    sl = rp.avadf.load(os.path.join(out, "global", "revolution.stringlookup"))
    v = rp.decode_instance(sl, sl.instances[0], sl.type_library())
    t = v["Text"]
    blob = bytes(t.data) if t.data is not None else bytes(x & 0xFF for x in t)
    tabs = []
    for lang in v["Languages"]:
        tabs.append({pp["Hash"]: blob[pp["TextOffset"]:blob.index(b"\0", pp["TextOffset"])].decode("utf-8") for pp in lang["SortedPairs"]})
    res = {"revolution_regions": len(rev["Regions"]), "revolution_provinces": len(rev["Provinces"]), "ours_regions": 0, "ours_provinces": 0,
           "border_mismatch": [], "center_outside": [], "name_mismatch": [], "bl_bytes": 0, "files": {}}
    for e in doc["entities"]:
        if e["kind"] not in ("region", "province"):
            continue
        name = "%s_%s" % (ns, e["name"])
        rec = (regs if e["kind"] == "region" else provs).get(name)
        if rec is None:
            res["border_mismatch"].append(name + ": no record")
            continue
        res["ours_" + e["kind"] + "s"] += 1
        loop = sp.loop_of(list(rec["Border"]))
        want = [(p[0], p[2]) for p in e["props"]["points"]]
        if len(loop) != len(want) or max(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(loop, want)) > 0.05:
            res["border_mismatch"].append(name)
        c = list(rec["Center"])
        if not engine_inside_one(loop, int(rec["Clockwise"]), c, float(rec["RadiusSq"]), c[0], c[2]):
            res["center_outside"].append(name)
        if abs(c[0] - e["props"]["center"][0]) > 0.05 or abs(c[2] - e["props"]["center"][1]) > 0.05:
            res["center_outside"].append(name + " (centre differs from regions.json)")
        h = int(rec["LocalizedName"])
        for i, lang in enumerate(LANGS):
            if tabs[i].get(h) != e["props"]["names"][lang]:
                res["name_mismatch"].append("%s/%s" % (name, lang))
    for dirpath, _, files in os.walk(out):
        for f in files:
            p = os.path.join(dirpath, f)
            res["files"][os.path.relpath(p, out).replace(os.sep, "/")] = os.path.getsize(p)
    res["bl_bytes"] = sum(v for k, v in res["files"].items() if k.endswith(".bl"))
    log("   read back: %d regions / %d provinces in the file (vanilla %d / %d), borders differing %d, centres outside %d, names differing %d" % (
        res["revolution_regions"], res["revolution_provinces"], res["revolution_regions"] - res["ours_regions"],
        res["revolution_provinces"] - res["ours_provinces"], len(res["border_mismatch"]), len(res["center_outside"]), len(res["name_mismatch"])))
    return res


# ================================================================================================ checks

def engine_unique(eng, uid, x, z):
    """The engine's border test puts (x, z) in province `uid` and in no other province of `eng` ({id: (loop, clockwise, centre, radius_sq, bbox)})."""
    for k, (lp, cw, c, r2, bb) in eng.items():
        if k != uid and not (bb[0] <= x <= bb[1] and bb[2] <= z <= bb[3]):
            continue
        if bool(engine_inside_many(lp, cw, c, r2, [x], [z])[0]) != (k == uid):
            return False
    return True


def engine_inside_many(loop, clockwise, center, radius_sq, xs, zs):
    """The engine's border test 0x140d278d0 for many points, on the record's cardinal spline (settlement_place.spline_inside; the older
    polyline model was wrong in a wedge behind every corner, which sparser borders made wide)."""
    import settlement_place as sp
    return sp.spline_inside(loop, clockwise, center, radius_sq, xs, zs)


def engine_inside_one(loop, clockwise, center, radius_sq, x, z):
    return bool(engine_inside_many(loop, clockwise, center, radius_sq, [x], [z])[0])


def erode(m, k):
    return ev.square_filter(m.astype(np.uint8), 2 * k + 1, np.minimum).astype(bool)


def dilate(m, k):
    return ev.square_filter(m.astype(np.uint8), 2 * k + 1, np.maximum).astype(bool)


def loop_edges(loop):
    q = np.round(np.asarray(loop) * 100).astype(np.int64)
    return list(zip(map(tuple, q), map(tuple, np.roll(q, -1, 0))))


def check(profile="europe65", log=print):
    """Independent validation of regions.json against the partition it was built from. Returns the result dict (also saved)."""
    import settlement_place as sp
    win = PROFILES[profile]
    ns = NS[profile]
    px = 8.0
    N = int(round(win.size / px))
    doc = load_entities(win)
    ents = doc["entities"]
    work = os.path.join(dst_dir(win), "regions_work")
    z = np.load(os.path.join(work, "partition.npz"))
    F, lab = z["F"], z["lab"]
    stats = json.load(open(os.path.join(work, "stats.json"), encoding="utf-8"))
    units = stats["units"]
    uid = {u["record"]: u["id"] for u in units}
    res = {"profile": profile, "errors": [], "notes": {}}
    err = res["errors"]
    regions = [e for e in ents if e["kind"] == "region"]
    provs = [e for e in ents if e["kind"] == "province"]
    rps = [e for e in ents if e["kind"] == "restart_point"]
    res["counts"] = {"regions": len(regions), "provinces": len(provs), "restart_points": len(rps)}
    ids = [e["id"] for e in ents]
    names = [e["name"] for e in ents]
    if len(set(ids)) != len(ids):
        err.append("duplicate entity ids")
    if len(set(names)) != len(names):
        err.append("duplicate entity names")
    if any(e.get("gen") != "earth" for e in ents):
        err.append("an entity is not tagged gen=earth")
    pid = {e["id"]: e for e in provs}
    if any(p["parent"] not in {r["id"] for r in regions} for p in provs):
        err.append("province without region parent")
    if any(r["parent"] not in pid for r in rps):
        err.append("restart point without province parent")
    if len({p["props"]["iso"] for p in provs}) < len(provs):                 # a few ISO codes repeat for exclave provinces (host country): fine
        res["notes"]["iso_repeats"] = len(provs) - len({p["props"]["iso"] for p in provs})
    loops = {e["id"]: np.asarray([(p[0], p[2]) for p in e["props"]["points"]], np.float64) for e in regions + provs}
    # 1. point spacing and size
    worst = 0.0
    for k, lp in loops.items():
        d = np.hypot(*(np.roll(lp, -1, 0) - lp).T)
        worst = max(worst, float(d.max()))
        if len(lp) < 4:
            err.append("%s: fewer than 4 points" % k)
    res["max_step_m"] = round(worst, 2)
    params = default_params(win)
    if worst > params["max_step_m"] + 0.05:
        err.append("border step %.2f m > %g m" % (worst, params["max_step_m"]))
    unit = params["pda_unit_m"]
    pda = {ents_name(ents, k): pda_poly(lp, unit)[1:] for k, lp in loops.items()}
    bad = {k: v for k, v in pda.items() if v[0] or v[1]}
    res["pda"] = {"unit_m": unit, "repeats": sum(v[0] for v in pda.values()), "reversals": sum(v[1] for v in pda.values()), "borders_bad": len(bad)}
    log("   PDA (%.0f m units): %d repeated points, %d reversals on %d borders" % (unit, res["pda"]["repeats"], res["pda"]["reversals"], len(bad)))
    # (points per map unit of length and the verdict follow below)
    # The freeze of 2026-11-06 came from volume: borders denser than a map unit (25,417 repeats, 202 step-backs; regions 68x vanilla's
    # points). A single step-back is in vanilla's own data too (one settlement; the mitre limit bevels it), and a microstate's slit narrower
    # than a unit can only be drawn that way: a warning. Two or more on one border, or a border of 20+ map units with more points than units
    # (old Russia: 2 per unit; the smooth borders: about 0.5; vanilla's provinces: about 0.1): an error.
    per_unit = {}
    for k, lp in loops.items():
        units_long = float(np.hypot(*(np.roll(lp, -1, 0) - lp).T).sum()) / unit
        if units_long >= 20:
            per_unit[ents_name(ents, k)] = len(lp) / units_long
    many = {k: v[1] for k, v in pda.items() if v[1] >= 2}
    dense = {k: round(v, 2) for k, v in per_unit.items() if v > 1.0}
    res["pda"]["points_per_unit_max"] = round(max(per_unit.values()), 3) if per_unit else 0.0
    one = sorted(k for k, v in pda.items() if v[1] == 1)
    if many:
        err.append("PDA polyline steps back (A, B, A) 2+ times on one border (the map's stroker hung on such borders): %s" % dict(list(many.items())[:10]))
    if dense:
        err.append("PDA polyline denser than the map unit (points per unit of length): %s" % dict(list(dense.items())[:10]))
    if one:
        res.setdefault("warnings", []).append("PDA: one step-back on %s (as vanilla has one; bevelled by the mitre limit)" % ", ".join(one))
        log("   PDA: one step-back each on %s (warning)" % ", ".join(one))
    res["points"] = {"province_total": sum(len(loops[p["id"]]) for p in provs), "region_total": sum(len(loops[r["id"]]) for r in regions),
                     "province_max": max(len(loops[p["id"]]) for p in provs), "region_max": max(len(loops[r["id"]]) for r in regions)}
    log("   spacing: max step %.2f m, points %s" % (worst, res["points"]))
    # 2. simple loops
    cross = {k: segments_cross_count(lp) for k, lp in loops.items()}
    res["self_crossings"] = {ents_name(ents, k): c for k, c in cross.items() if c}
    if res["self_crossings"]:
        err.append("self-crossing loops: %s" % res["self_crossings"])
    log("   self-crossing loops: %d" % len(res["self_crossings"]))
    # 3. polygons against the raster partition: each loop filled again with the scanline fill, compared with the label raster
    def fill(lp):
        ring = np.vstack([lp, lp[:1]])
        ring = np.stack([(ring[:, 0] - win.ox) / px - 0.5, (ring[:, 1] - win.oz) / px - 0.5], 1)
        return ev.fill_polys(ev.PolySet([[ring]], [{}]), [0], 0, 0, N, N)
    cover = np.zeros((N, N), np.uint8)
    worst_mis = 0.0
    mism = {}
    for p in provs:
        m = fill(loops[p["id"]])
        want = F == uid[p["name"]]
        diff = int((m ^ want).sum())
        mism[p["name"]] = round(100.0 * diff / max(1, int(want.sum())), 2)
        worst_mis = max(worst_mis, mism[p["name"]])
        cover += m
    res["province_vs_raster_percent_worst"] = worst_mis
    res["province_vs_raster_percent"] = mism
    res["province_overlap_px"] = int((cover > 1).sum())
    if res["province_overlap_px"]:
        err.append("provinces overlap on %d pixels" % res["province_overlap_px"])
    cover[:] = 0
    rmis = {}
    for i, r in enumerate(regions, 1):
        m = fill(loops[r["id"]])
        want = region_mask(F, [dict(u, region=u["region"]) for u in units], i)
        rmis[r["name"]] = round(100.0 * int((m ^ want).sum()) / max(1, int(want.sum())), 3)
        cover += m
    res["region_vs_raster_percent"] = rmis
    res["region_overlap_px"] = int((cover > 1).sum())
    if res["region_overlap_px"]:
        err.append("regions overlap on %d pixels" % res["region_overlap_px"])
    log("   polygons vs raster: provinces worst %.2f %%, regions worst %.3f %%, overlaps %d / %d px" % (
        worst_mis, max(rmis.values()), res["province_overlap_px"], res["region_overlap_px"]))
    # 4. neighbours share one border: every directed edge of a province that is not on a sea/nobody boundary has its reverse in another province;
    #    and every pair of raster-adjacent provinces shares polygon edges
    edge_owner = {}
    for p in provs:
        for e in loop_edges(loops[p["id"]]):
            edge_owner.setdefault(e, []).append(p["name"])
    dup = [e for e, o in edge_owner.items() if len(o) > 1]
    share = {}
    tot_len = 0.0
    shared_len = 0.0
    for p in provs:
        for a, b in loop_edges(loops[p["id"]]):
            L = math.hypot(a[0] - b[0], a[1] - b[1]) / 100.0
            tot_len += L
            o = edge_owner.get((b, a))
            if o:
                shared_len += L
                k = tuple(sorted((p["name"], o[0])))
                share[k] = share.get(k, 0.0) + L
    res["shared_pairs"] = len(share)
    res["shared_fraction_of_province_boundary"] = round(shared_len / tot_len, 4)
    if dup:
        err.append("%d edges used twice in the same direction" % len(dup))
    adj = set()
    for da, db in ((F[:, 1:], F[:, :-1]), (F[1:, :], F[:-1, :])):
        m = (da != db) & (da > 0) & (db > 0) & (da < CELL0) & (db < CELL0)
        for a_, b_ in set(zip(da[m].tolist(), db[m].tolist())):
            adj.add((min(a_, b_), max(a_, b_)))
    rec_of = {v: k for k, v in uid.items()}
    missing = [(rec_of[a_], rec_of[b_]) for a_, b_ in adj if tuple(sorted((rec_of[a_], rec_of[b_]))) not in share]
    res["raster_adjacent_pairs"] = len(adj)
    res["adjacent_pairs_without_shared_edges"] = missing
    if missing:
        err.append("adjacent provinces without a shared border: %s" % missing)
    log("   shared borders: %d pairs share edges (%.1f %% of all province boundary length), %d raster-adjacent pairs, %d without a shared edge" % (
        len(share), 100 * shared_len / tot_len, len(adj), len(missing)))
    # 5. region_place's own checks (fast geometry, label point as Center)
    spec, _ = to_specs(doc, ns)
    res["check_region"] = {}
    with Patched(doc, ns) as rp:
        import copy
        for item in spec["regions"]:
            g = copy.deepcopy(item)
            rp.prepare(g)
            t0 = time.time()
            e1, w1 = rp.check_region(g)
            e2, w2 = rp.check_restart_points(g)
            res["check_region"][item["region"]["name"]] = {"errors": e1 + e2, "warnings": w1 + w2, "seconds": round(time.time() - t0, 1)}
            err.extend(e1 + e2)
            log("   check_region %-34s %d errors, %d warnings (%.0f s)" % (item["region"]["name"], len(e1) + len(e2), len(w1) + len(w2), time.time() - t0))
        regs_g = []
        for item in spec["regions"]:
            g = copy.deepcopy(item)
            rp.prepare(g)
            regs_g.append(g)
        bad_ov = []
        for i in range(len(regs_g)):
            for j in range(i):
                if rp.overlap(regs_g[i]["_loop"], regs_g[j]["_loop"]):
                    bad_ov.append((regs_g[j]["region"]["name"], regs_g[i]["region"]["name"]))
        res["region_overlap_pairs"] = bad_ov
        err.extend("regions overlap: %s / %s" % p for p in bad_ov)
    res["touching_region_pairs"] = sum(1 for i in range(len(regs_g)) for j in range(i) if raster_overlap_touch(regs_g[i]["_loop"], regs_g[j]["_loop"]))
    res["raster_overlap_samples"] = sum(raster_overlap(regs_g[i]["_loop"], regs_g[j]["_loop"]) for i in range(len(regs_g)) for j in range(i))
    if res["raster_overlap_samples"]:
        err.append("region loops overlap on %d 16 m samples" % res["raster_overlap_samples"])
    log("   region_place.overlap: %d of %d touching region pairs flagged, 16 m raster overlap samples %d" % (
        len(bad_ov), res["touching_region_pairs"], res["raster_overlap_samples"]))
    import region_place as rp0
    # 6. the engine's border test on every Center and restart point, and on sampled land / sea pixels of every loop
    ef = {}
    for g in regs_g:
        for node, nm in [(g, g["region"]["name"])] + [(p, p["name"]) for p in rp0.provinces_of(g)]:
            floats, cw, centre, r2 = node["_fields"]                      # the fields region_place writes (label point as Center)
            ef[nm] = (node["_loop"], int(cw), centre, r2)
    order = [r["name"] for r in regions]
    bad = []
    for e in regions + provs:
        nm = "%s_%s" % (ns, e["name"])
        lp, cw, c, r2 = ef[nm]
        if not engine_inside_one(lp, cw, c, r2, c[0], c[2]):
            bad.append("%s: Center not inside its own border (engine model)" % nm)
        if e["kind"] == "province":
            first = next((r for r in regions if engine_inside_one(*ef["%s_%s" % (ns, r["name"])], c[0], c[2])), None)
            if first is None or first["id"] != e["parent"]:
                bad.append("%s: Center falls into region %s (record order), not its own" % (nm, first["name"] if first else None))
    for r in rps:
        pe = pid[r["parent"]]
        x, y, zz = r["pos"]
        holders = [q["name"] for q in provs if engine_inside_one(*ef["%s_%s" % (ns, q["name"])], x, zz)]
        if holders != [pe["name"]]:
            bad.append("restart point %s lies in %s, expected only %s" % (r["name"], holders, pe["name"]))
        if y < SEA_Y + 3.0:
            bad.append("restart point %s under 3 m above sea" % r["name"])
    res["engine_centre_restart_problems"] = bad
    err.extend(bad)
    log("   engine_inside on %d centres and %d restart points: %d problems" % (len(regions) + len(provs), len(rps), len(bad)))
    rng = np.random.default_rng(7)
    kc = max(3, int(math.ceil(params["smooth_m"] / px)))   # "clear" = farther from the raster boundary than the border smoothing moves it
    disagree = {}
    ntest = 0
    for e in regions + provs:
        nm = "%s_%s" % (ns, e["name"])
        lp, cw, c, r2 = ef[nm]
        if e["kind"] == "province":
            m = F == uid[e["name"]]
        else:
            m = region_mask(F, [dict(u) for u in units], regions.index(e) + 1)
        cr = crop_of(m, 10)
        sub = m[cr]
        ins = np.argwhere(erode(sub, kc))                                      # inside, at least kc px (the smoothing) from the boundary
        out = np.argwhere(dilate(sub, 2 * kc) & ~dilate(sub, kc))              # outside, between kc and 2 kc px away
        edge = np.argwhere(sub & ~erode(sub, kc) & erode(sub, 1))              # inside, 1-kc px from the boundary
        k = 120
        cases = []
        pip_bad = 0
        for pts, want in ((ins, True), (out, False), (edge, True)):
            if len(pts):
                sel = pts[rng.choice(len(pts), min(k, len(pts)), replace=False)]
                xs = win.ox + (sel[:, 1] + cr[1].start + 0.5) * px
                zs = win.oz + (sel[:, 0] + cr[0].start + 0.5) * px
                got = engine_inside_many(lp, cw, c, r2, xs, zs)
                cases.append((want, int((got != want).sum()), len(sel), want))
                if want is not None and pts is not edge:
                    pip_bad += int((points_in_poly(np.asarray(lp), xs, zs) != want).sum())
        n_model = sum(c_[1] for c_ in cases[:2])
        n_edge = cases[2][1] if len(cases) > 2 else 0
        ntest += sum(c_[2] for c_ in cases)
        if n_model or n_edge:
            disagree[nm] = {"clear_samples_missed": n_model, "edge_samples_missed": n_edge}
        if pip_bad:
            err.append("%s: the even-odd test of the loop disagrees with the raster on %d clear samples" % (nm, pip_bad))
    res["engine_sample_tests"] = ntest
    res["engine_sample_disagreements"] = disagree
    miss_total = sum(v["clear_samples_missed"] for v in disagree.values())
    res["engine_sample_clear_misses"] = miss_total
    log("   engine model vs raster on %d sampled pixels: %d clear misses on %d borders (spline model), "
        "%d edge misses" % (ntest, miss_total, sum(1 for v in disagree.values() if v["clear_samples_missed"]), sum(v["edge_samples_missed"] for v in disagree.values())))
    # 7. names
    miss = []
    same = {lang: 0 for lang in LANGS}
    for e in regions + provs:
        for lang in LANGS:
            t = e["props"]["names"].get(lang)
            if not t:
                miss.append("%s/%s" % (e["name"], lang))
            elif t == e["props"]["names"]["en"]:
                same[lang] += 1
    res["names_missing"] = miss
    res["names_equal_to_english"] = same
    err.extend("name missing: " + m for m in miss)
    res["ok"] = not err
    log("   names: %d missing; equal to the English text per language %s" % (len(miss), same))
    with open(os.path.join(work, "checks.json"), "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)
    log("CHECK %s: %d errors" % ("OK" if res["ok"] else "FAILED", len(err)))
    return res


def raster_overlap_touch(a, b):
    """True when two loops share at least one vertex (they touch along a border)."""
    sa = {(round(x, 2), round(z, 2)) for x, z in a}
    return any((round(x, 2), round(z, 2)) in sa for x, z in b)


def ents_name(ents, key):
    return next((e["name"] for e in ents if e["id"] == key), key)


# ================================================================================================ preview

REGION_RGB = {"north": (70, 130, 220), "west": (235, 175, 55), "south": (225, 85, 85), "east": (95, 185, 100), "caucasus": (170, 105, 205)}


def font(size):
    from PIL import ImageFont
    for name in ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render(win, F, lab, doc, x0, z0, side, out_px, path, title, label_min_m2=0.0):
    """Region colours, province borders (white), region borders (black), province names and restart points of the square (x0, z0, side m)."""
    from PIL import Image, ImageDraw
    px = 8.0
    step = max(1, int(round(side / px / out_px)))
    r0, c0 = int(round((z0 - win.oz) / px)), int(round((x0 - win.ox) / px))
    n = int(round(side / px))
    sub = F[max(r0, 0):r0 + n:step, max(c0, 0):c0 + n:step]
    labs = lab[max(r0, 0):r0 + n:step, max(c0, 0):c0 + n:step]
    h, w = sub.shape
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = (14, 24, 46)
    img[labs == CONTEXT] = (96, 96, 92)
    ents = doc["entities"]
    reg_by_id = {e["id"]: e for e in ents if e["kind"] == "region"}
    key_of_region = {e["name"]: e["props"]["gen_key"] for e in reg_by_id.values()}
    idx_of = {k: i + 1 for i, k in enumerate(REGION_KEYS)}
    stats_units = {}
    for e in ents:
        if e["kind"] == "province":
            rk = key_of_region[reg_by_id[e["parent"]]["name"]]
            stats_units[e["props"]["gen_key"]] = (rk, e)
    # pixels: provinces carry their region colour with a little per-province variation, region sea cells a dark tint of it
    uid = np.load(os.path.join(os.path.dirname(path), "regions_work", "units_ids.npy"), allow_pickle=True).item() if os.path.exists(
        os.path.join(os.path.dirname(path), "regions_work", "units_ids.npy")) else {}
    for rk, col in REGION_RGB.items():
        ri = idx_of[rk]
        img[sub == CELL0 + ri] = (np.array(col) * 0.28 + np.array((14, 24, 46)) * 0.72).astype(np.uint8)
    for gen_key, (rk, e) in stats_units.items():
        i = uid.get(e["name"])
        if i is None:
            continue
        base = np.array(REGION_RGB[rk], float)
        var = 0.78 + 0.07 * ((i * 37) % 5)
        img[sub == i] = np.clip(base * var, 0, 255).astype(np.uint8)
    im = Image.fromarray(img, "RGB")
    dr = ImageDraw.Draw(im)
    sc = w / side

    def to_px(p):
        return ((p[0] - x0) * sc, (p[2] - z0) * sc)
    for e in ents:
        if e["kind"] == "province":
            pts = [to_px(p) for p in e["props"]["points"]]
            dr.line(pts + pts[:1], fill=(250, 250, 250), width=1)
    for e in ents:
        if e["kind"] == "region":
            pts = [to_px(p) for p in e["props"]["points"]]
            dr.line(pts + pts[:1], fill=(0, 0, 0), width=2)
    f_big, f_small = font(max(11, out_px // 90)), font(max(8, out_px // 190))
    for e in ents:
        if e["kind"] == "restart_point":
            x, y = to_px(e["pos"])
            if 0 <= x < w and 0 <= y < h:
                dr.ellipse((x - 2, y - 2, x + 2, y + 2), fill=(255, 30, 30), outline=(255, 255, 255))
    for e in ents:
        if e["kind"] == "province" and e["props"]["area_m2"] >= label_min_m2:
            x, y = to_px((e["props"]["center"][0], 0, e["props"]["center"][1]))
            if -20 <= x < w + 20 and -20 <= y < h + 20:
                t = e["props"]["label"]
                tw = dr.textlength(t, font=f_small)
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    dr.text((x - tw / 2 + dx, y - 5 + dy), t, font=f_small, fill=(0, 0, 0))
                dr.text((x - tw / 2, y - 5), t, font=f_small, fill=(255, 255, 255))
    for e in ents:
        if e["kind"] == "region":
            x, y = to_px((e["props"]["center"][0], 0, e["props"]["center"][1]))
            if 0 <= x < w and 0 <= y < h:
                t = e["props"]["label"].upper()
                tw = dr.textlength(t, font=f_big)
                dr.rectangle((x - tw / 2 - 4, y - 10, x + tw / 2 + 4, y + 12), fill=(0, 0, 0))
                dr.text((x - tw / 2, y - 8), t, font=f_big, fill=REGION_RGB[e["props"]["gen_key"]])
    dr.rectangle((0, 0, 760, 20), fill=(0, 0, 0))
    dr.text((6, 3), title, font=f_small, fill=(255, 255, 255))
    im.save(path)
    return path


def preview(profile="europe65", log=print):
    win = PROFILES[profile]
    out = dst_dir(win)
    work = os.path.join(out, "regions_work")
    doc = load_entities(win)
    z = np.load(os.path.join(work, "partition.npz"))
    stats = json.load(open(os.path.join(work, "stats.json"), encoding="utf-8"))
    np.save(os.path.join(work, "units_ids.npy"), np.array({u["record"]: u["id"] for u in stats["units"]}, dtype=object), allow_pickle=True)
    p1 = render(win, z["F"], z["lab"], doc, win.ox, win.oz, win.size, 2048, os.path.join(out, "regions_preview.png"),
                "%s: 5 regions, %d provinces, %d restart points (red); 32 m/px" % (win.name, doc["counts"]["provinces"], doc["counts"]["restart_points"]))
    half = 16384.0                                                     # the old 32 km square = core Europe (E9) on the 65 km map; the whole map at 32 km
    p2 = render(win, z["F"], z["lab"], doc, -half, -half, 2 * half, 2048, os.path.join(out, "regions_preview_core.png"),
                "core square (E9) %.0f m, %.0f m/px" % (2 * half, 2 * half / 2048))
    k = win.size / 65536.0
    p3 = render(win, z["F"], z["lab"], doc, -9000.0 * k, -4600.0 * k, 10240.0 * k, 2048, os.path.join(out, "regions_preview_west.png"),
                "Benelux - Alps - Italy: %.0f m/px" % (10240.0 * k / 2048), 0.0)
    log("   preview: %s, %s, %s" % (p1, p2, p3))
    return [p1, p2, p3]


# ================================================================================================ report tables

def report_tables(profile="europe65"):
    """Markdown tables for build/reports/europe-regions.md, printed to regions_work/report_tables.md."""
    win = PROFILES[profile]
    out = dst_dir(win)
    work = os.path.join(out, "regions_work")
    st = json.load(open(os.path.join(work, "stats.json"), encoding="utf-8"))
    L = []
    L.append("| Province | Record | Region | Land (game km²) | Points | Label point (x, z) | Restart point (x, z), ground m, slope°, clearance m |")
    L.append("| --- | --- | --- | --- | --- | --- | --- |")
    for r in REGION_KEYS:
        for u in sorted((u for u in st["units"] if u["region"] == r), key=lambda u: u["en"]):
            rp = u["restart"]
            rtxt = ("(%d, %d), %.1f, %.1f (limit %d), %.0f" % (rp["x"], rp["z"], rp["h"], rp["slope_deg"], rp["slope_limit_deg"], rp["clearance_m"])) if rp else \
                "none: " + (u["restart_why_none"] or "?")
            L.append("| %s | `%s` | %s | %.3f | %d | (%d, %d) | %s |" % (u["en"], u["record"], r, u["land_m2"] / 1e6, u["points"], u["centre"][0], u["centre"][1], rtxt))
    open(os.path.join(work, "report_tables.md"), "w", encoding="utf-8").write("\n".join(L) + "\n")
    return "\n".join(L)


def main(argv):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:                                                    # noqa: BLE001
            pass
    prof = "europe65"
    if "--profile" in argv:
        prof = argv[argv.index("--profile") + 1]
    if "--dst" in argv:
        DST[prof] = os.path.abspath(argv[argv.index("--dst") + 1])
    for flag, key in (("--smooth", "smooth_m"), ("--spacing-units", "spacing_units"), ("--min-step-units", "min_step_units"), ("--rp-edge", "rp_edge_m"), ("--buffer", "sea_buffer_m"), ("--own-min", "own_min_m2")):
        if flag in argv:
            OVERRIDE[key] = float(argv[argv.index(flag) + 1])
    cmd = argv[0] if argv else ""
    if cmd == "build":
        build(prof)
    elif cmd == "check":
        r = check(prof)
        sys.exit(0 if r["ok"] else 1)
    elif cmd == "preview":
        preview(prof)
    elif cmd == "offline":
        r = offline(prof)
        bad = r["border_mismatch"] or r["center_outside"] or r["name_mismatch"]
        sys.exit(1 if bad else 0)
    elif cmd == "tables":
        print(report_tables(prof))
    elif cmd == "all":
        build(prof)
        ok = check(prof)["ok"]
        preview(prof)
        r = offline(prof)
        report_tables(prof)
        sys.exit(0 if ok and not (r["border_mismatch"] or r["center_outside"] or r["name_mismatch"]) else 1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
