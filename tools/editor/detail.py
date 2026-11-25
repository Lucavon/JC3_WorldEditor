"""Detail presets and zones (editor-gap-plan §2, F7): one setting per area instead of a fork of the pipeline.

A *dial* is one number or choice a step reads (DIALS). A *preset* (draft | standard | high | ultra) is a value for every dial
(PRESETS); `standard` is today's island, byte for byte. Dial values come from, first match wins per dial and per place:

    entity override   entity.props["detail"] = {dial: value}   (entity_value)
    detail_zone       the zone containing the place: highest `priority`, then the smallest zone
    layer             layer.json "terrain.passes" (explicit grids/fine of the island, kept for existing projects), then
                      "detail" {"preset", "dials"}
    project           project.json "detail" {"preset", "dials"}  (a bare string is a preset)
    standard

Quantised to the unit a dial applies at (editor-gap-plan §2 table): `patch(dial, x0, z0, size)` gives a terrain patch / navmesh
tile the *finest* value of everything that touches it (the dial's `merge`: max or min) so a zone never makes a patch coarser than
the area outside it needs; `at(dial, x, z)` is the value at a point; `blended(dial, x, z)` is the linear blend over a zone's
`blend` metres for dials whose unit is a texel or instance (none of today's wired dials is).

Every resolved value passes its guard (engine limits, schema/vanilla/tables/terrain.json `limits`); a value outside is refused
with the reason (DetailError). The steps record what they resolved per unit (record), build.py writes it to the manifest.

Wired today: steps/terrain.py (terrain.grid_lod9..12, terrain.fine, vegetation.tree_density, vegetation.small_plants) and
steps/navmesh.py (navmesh.step, navmesh.max_slope).
A new dial = one entry in DIALS and one value per preset in PRESETS; the zone kind and the schema need no change.
"""
import json
import math
import os

PRESET_ORDER = ("draft", "standard", "high", "ultra")

# ---------------------------------------------------------------- engine limits -> dial ranges
# The limits live in ONE versioned file, schema/vanilla_src/terrain.json ("limits"; its "sources" key says where each number
# comes from, and test_wave0.TerrainLimitsTests compares the terrain_gen ones with tools/re/terrain_gen.py). The dial ranges
# below are DERIVED from them, never typed in, so a changed limit changes the guards.
LIMITS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema", "vanilla_src", "terrain.json")


def load_limits(path=LIMITS_FILE):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["limits"]


def derive(L):
    """Dial ranges from the engine limits. Returns {"lod9_grid_max", "upper_grid_min", "navmesh_steps"}.

    lod9_grid_max: a uniform LOD 9 grid of g x g quads gives texels every 512 / (g * (tile - 1)) m (a quad has tile - 1 = 16
        texel segments); the game renders texels closer than lod9_texel_spacing_min_m (1.33 m) black, so
        g <= 512 / (16 * 1.33) = 24.06 -> 24. The atlas gives a second bound: tiles are tile + 1 = 18 texels apart (1 texel
        gutter), 512 / 18 = 28 per row, 496 / 18 = 27 rows -> 756 quads -> g <= 27. The smaller bound wins. Finer meshes are the
        'fine' split (9-texel tiles, same spacing), not a bigger uniform grid.
    upper_grid_min: LOD 10-12 have no engine limit in the generator; the floor is the MEASURED one in the limits file (the
        checker rejects coarser meshes because the patch bounding sphere then misses the displaced surface).
    navmesh_steps: a land tile of 512 m with grid step s has 2 * (512 / s)^2 triangles; vanilla tiles top out at 20,770 faces and
        the limit is navmesh_faces_per_tile_max (25,000). s = 4 gives 32,768 -> refused; 8 -> 8,192; 16 -> 2,048 are allowed.
    """
    tile = L["lod9_uniform_tile_texels"]
    patch = L["lod9_patch_m"]
    spacing_bound = int(patch / ((tile - 1) * L["lod9_texel_spacing_min_m"]))
    pitch = tile + 1
    atlas_quads = (L["lod9_atlas_rows_max"] // pitch) * (L["lod9_atlas_width"] // pitch)
    nav = L["navmesh_tile_m"]
    return {"lod9_grid_max": min(spacing_bound, int(math.isqrt(atlas_quads))),
            "upper_grid_min": L["upper_grid_min"],
            "navmesh_steps": [s for s in L["navmesh_step_candidates_m"] if 2 * (nav / s) ** 2 <= L["navmesh_faces_per_tile_max"]]}


LIMITS = load_limits()
RANGES = derive(LIMITS)

# unit: what the engine can vary (patch of the dial's LOD / navmesh tile / ...); size: its edge in m (the manifest and the
# Godot detail map use it); merge: which value is the "finest" when a unit is touched by several; kind: int | float | choice.
DIALS = {
    "terrain.grid_lod9": {"unit": "lod9 patch (512 m)", "kind": "int", "merge": "max", "min": 8, "max": RANGES["lod9_grid_max"],
                          "size": 512, "about": "quads per side of a LOD 9 patch (uniform grid). The maximum is the 1.33 m texel-spacing "
                          "floor (derive(): 512 / (16 * 1.33)): a finer uniform grid renders black in-game; finer meshes use terrain.fine."},
    "terrain.grid_lod10": {"unit": "lod10 patch (1024 m)", "kind": "int", "merge": "max", "min": RANGES["upper_grid_min"], "max": 32,
                           "size": 1024, "about": "quads per side of a LOD 10 patch. The minimum is measured (limits file): terrain_gen_check fails below it."},
    "terrain.grid_lod11": {"unit": "lod11 patch (2048 m)", "kind": "int", "merge": "max", "min": RANGES["upper_grid_min"], "max": 32,
                           "size": 2048, "about": "quads per side of a LOD 11 patch (same minimum as LOD 10)"},
    "terrain.grid_lod12": {"unit": "lod12 patch (4096 m)", "kind": "int", "merge": "max", "min": RANGES["upper_grid_min"], "max": 32,
                           "size": 4096, "about": "quads per side of a LOD 12 patch (same minimum as LOD 10)"},
    "terrain.fine": {"unit": "lod9 patch (512 m)", "kind": "choice", "merge": "max", "choices": ["off", "roads", "corridors"],
                     "size": 512, "about": "LOD 9 cells within 8 m of a road's asphalt edge (roads) / of any corridor's bare-ground "
                                           "edge (corridors) split 2 x 2 into 9-texel tiles: smaller quads, same texel spacing"},
    "terrain.mesh": {"unit": "lod9 patch (512 m)", "kind": "choice", "merge": "max", "choices": ["uniform", "adaptive"], "size": 512,
                     "about": "LOD 9 mesh: uniform grid (terrain.grid_lod9) or the adaptive quadtree of T6a (32 / 16 / 8 / 4 m quads, small "
                              "where the ground bends). One adaptive patch makes the whole layer adaptive (their borders must match); "
                              "adaptive turns terrain.fine off."},
    "navmesh.step": {"unit": "navmesh tile (512 m)", "kind": "choice", "merge": "min", "choices": RANGES["navmesh_steps"], "size": 512,
                     "about": "grid step in metres of the navmesh triangles. Allowed steps keep 2 * (512 / step)^2 faces per land tile "
                              "under the 25,000 limit (derive()); 4 m would give 32,768."},
    "navmesh.max_slope": {"unit": "navmesh tile (512 m)", "kind": "float", "merge": "min", "min": 30.0, "max": 60.0, "size": 512,
                          "about": "steepest walkable slope in degrees; steeper triangles are dropped. 30..60 is the range the audit "
                                   "suggests (R9_terrain section 3); vanilla has no such number, the navmesh is baked."},
    "vegetation.tree_density": {"unit": "lod10 patch (1024 m)", "kind": "float", "merge": "max", "min": 0.0, "max": 3.0, "size": 1024,
                                "about": "factor on the baked trees seen from 160 m to 15 km (LOD 10 mid-range and LOD 12 ridge trees); 1 = about "
                                         "vanilla, 0 = none. A tile stops at 2,000 trees (the proven count), so above 1 only open land gets denser."},
    "vegetation.small_plants": {"unit": "lod9 patch (512 m)", "kind": "float", "merge": "max", "min": 0.0, "max": 3.0, "size": 512,
                                "about": "density of the small plants and bushes baked into a LOD 9 patch (billboards 40-450 m): 0 = none, 1 = vanilla "
                                         "(~0.33 per m2 x the ground's share of plant slots). 1,500 per 128 m tile at most (vanilla max 1,135); each "
                                         "instance adds 64 B to the file's dynamic memory."},
    # O6 (wave 3): per-object dials, read per entity by steps/distant_lights.py (light_flag, apply_object_dials) at the entity's
    # position (entity override props["detail"][dial] > zone > layer > project > default). No unit grid: nothing to merge or record.
    "light.distant": {"unit": "light", "kind": "choice", "merge": "max", "choices": ["auto", "on", "off"], "size": 0,
                      "about": "Distant dot of the placed lights that have no setting of their own: auto follows the layer's lights.distant "
                               "(point lights get a dot, spot lights none), on / off force it. Needs lights.distant auto or all on the layer "
                               "for the dots to be written at all."},
    "object.clip": {"unit": "prop / static", "kind": "choice", "merge": "max", "choices": ["default", "on", "off"], "size": 0,
                    "about": "Draw far of the props and statics that have no setting of their own: on = vanishes at its clip distance "
                             "(LOD factor x 10..500 m by LOD count), off = drawn at its last LOD while its location is loaded (costs draw calls "
                             "at long range), default = what the model's template has."},
    "object.lod_factor": {"unit": "prop / static", "kind": "float", "merge": "max", "min": 0.0, "max": 64.0, "size": 0,
                          "about": "LOD distance factor of the props and statics that have none of their own: 0 = the model's own (1-8 in "
                                   "vanilla), else every LOD switch and the clip distance scale with it (a copy of the model's .lod). "
                                   "Values between 0 and 0.05 are refused by the writer."},
}

# Presets: a value for every dial. Origin: R9_terrain section 3 "Detail level" table (draft / standard / high / ultra), cut down to
# what the generator can do and the guards allow:
#   standard = what hm_island has always used: LOD 9 grid 24, LOD 10-12 grid 16, no fine split, navmesh step 8 / slope 45
#              (navmesh_gen.py's defaults). It must stay byte-identical: changing it changes every existing build.
#   draft    = faster builds: LOD 9 grid 16 (texels every 2 m instead of 1.33), upper LODs at the measured minimum 12, navmesh step 16
#              (4x fewer faces), slope 50.
#   high     = standard + the 9-texel fine split near roads, upper grid 24.
#   Vegetation (T4): tree_density draft 0.5 / standard 1 (today) / high 1 / ultra 1.5; small_plants 0 (no LOD 9 plant blocks = today's
#   files) in draft and standard, 1 (vanilla density) in high and ultra.
#   ultra    = high with the split along every corridor and upper grid 32. The audit's LOD 9 grid 32/48 and navmesh step 4 are NOT
#              reachable (texel floor, face limit; see derive()), so LOD 9 and the navmesh stay at standard.
#   Mesh (T6a, wave 3): terrain.mesh uniform in draft and standard (today's bytes), adaptive in high and ultra (wave3.md 2.4 "Detail
#   presets"); with adaptive the fine split of high / ultra is off (the quadtree makes the small quads).
OBJECT_STANDARD = {"light.distant": "auto", "object.clip": "default", "object.lod_factor": 0.0}    # O6: every preset leaves objects as they are
PRESETS = {
    "draft":    {"terrain.grid_lod9": 16, "terrain.grid_lod10": 12, "terrain.grid_lod11": 12, "terrain.grid_lod12": 12,
                 "terrain.fine": "off", "terrain.mesh": "uniform", "navmesh.step": 16, "navmesh.max_slope": 50.0,
                 "vegetation.tree_density": 0.5, "vegetation.small_plants": 0.0, **OBJECT_STANDARD},
    "standard": {"terrain.grid_lod9": 24, "terrain.grid_lod10": 16, "terrain.grid_lod11": 16, "terrain.grid_lod12": 16,
                 "terrain.fine": "off", "terrain.mesh": "uniform", "navmesh.step": 8, "navmesh.max_slope": 45.0,
                 "vegetation.tree_density": 1.0, "vegetation.small_plants": 0.0, **OBJECT_STANDARD},
    "high":     {"terrain.grid_lod9": 24, "terrain.grid_lod10": 24, "terrain.grid_lod11": 24, "terrain.grid_lod12": 24,
                 "terrain.fine": "roads", "terrain.mesh": "adaptive", "navmesh.step": 8, "navmesh.max_slope": 45.0,
                 "vegetation.tree_density": 1.0, "vegetation.small_plants": 1.0, **OBJECT_STANDARD},
    "ultra":    {"terrain.grid_lod9": 24, "terrain.grid_lod10": 32, "terrain.grid_lod11": 32, "terrain.grid_lod12": 32,
                 "terrain.fine": "corridors", "terrain.mesh": "adaptive", "navmesh.step": 8, "navmesh.max_slope": 45.0,
                 "vegetation.tree_density": 1.5, "vegetation.small_plants": 1.0, **OBJECT_STANDARD},
}
STANDARD = PRESETS["standard"]


class DetailError(Exception):
    pass


def guard(dial, value, where=""):
    """The value, validated against the dial's limits; DetailError with the reason otherwise."""
    d = DIALS.get(dial)
    if d is None:
        raise DetailError("%sunknown detail dial %r (known: %s)" % (where, dial, ", ".join(sorted(DIALS))))
    if d["kind"] == "choice":
        if value not in d["choices"]:
            raise DetailError("%s%s = %r: allowed %s. %s" % (where, dial, value, d["choices"], d["about"]))
    else:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DetailError("%s%s = %r: needs a number" % (where, dial, value))
        lo, hi = d["min"], d["max"]
        if d["kind"] == "float":        # UF-1: min..max is the usual range, the editor warns past it; only a negative value cannot exist
            lo, hi = min(lo, 0.0), float("inf")
        if not lo <= value <= hi:
            raise DetailError("%s%s = %r outside %s..%s. %s" % (where, dial, value, lo, hi, d["about"]))
        if d["kind"] == "int":
            if value != int(value):
                raise DetailError("%s%s = %r: needs a whole number" % (where, dial, value))
            value = int(value)
    return value


def expand(spec, where=""):
    """{dial: value} of a detail setting: a preset name, or {"preset": name, "dials": {dial: value}} (single dials win)."""
    if spec is None:
        return {}
    if isinstance(spec, str):
        spec = {"preset": spec}
    out = {}
    p = spec.get("preset")
    if p is not None:
        if p not in PRESETS:
            raise DetailError("%sunknown detail preset %r (%s)" % (where, p, ", ".join(PRESET_ORDER)))
        out.update(PRESETS[p])
    for k, v in (spec.get("dials") or {}).items():
        out[k] = guard(k, v, where)
    return out


# ---------------------------------------------------------------- geometry (world x, z)
def _inside(poly, x, z):
    c = False
    n = len(poly)
    for i in range(n):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % n]
        if (z1 > z) != (z2 > z) and x < (x2 - x1) * (z - z1) / (z2 - z1) + x1:
            c = not c
    return c


def _seg_dist(px, pz, ax, az, bx, bz):
    dx, dz = bx - ax, bz - az
    t = 0.0 if dx == dz == 0 else max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / (dx * dx + dz * dz)))
    return math.hypot(px - (ax + t * dx), pz - (az + t * dz))


def _segments_cross(a, b, c, d):
    def o(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return (o(a, b, c) > 0) != (o(a, b, d) > 0) and (o(c, d, a) > 0) != (o(c, d, b) > 0)


def _area(poly):
    return abs(sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
                   for i in range(len(poly)))) / 2


class Zone:
    """A resolved detail_zone: world polygon + priority + blend + {dial: value}."""
    def __init__(self, name, poly, priority, blend, values):
        self.name, self.poly, self.priority, self.blend, self.values = name, poly, priority, blend, values
        self.area = _area(poly)
        self.bbox = (min(p[0] for p in poly), min(p[1] for p in poly), max(p[0] for p in poly), max(p[1] for p in poly))

    def contains(self, x, z):
        b = self.bbox
        return b[0] <= x <= b[2] and b[1] <= z <= b[3] and _inside(self.poly, x, z)

    def distance_inside(self, x, z):
        """Distance from an inside point to the zone border."""
        n = len(self.poly)
        return min(_seg_dist(x, z, *self.poly[i], *self.poly[(i + 1) % n]) for i in range(n))

    def touches(self, x0, z0, x1, z1):
        b = self.bbox
        if b[2] < x0 or b[0] > x1 or b[3] < z0 or b[1] > z1:
            return False
        rect = [(x0, z0), (x1, z0), (x1, z1), (x0, z1)]
        if any(self.contains(*c) for c in rect) or any(x0 <= px <= x1 and z0 <= pz <= z1 for px, pz in self.poly):
            return True
        n = len(self.poly)
        return any(_segments_cross(self.poly[i], self.poly[(i + 1) % n], rect[j], rect[(j + 1) % 4])
                   for i in range(n) for j in range(4))


def zone_polygon(f):
    """World polygon [(x, z)] of a flattened detail_zone entity (props: shape circle | box | polygon)."""
    p, w = f["props"], f["world"]
    shape = p.get("shape", "circle")
    if shape == "circle":
        r = float(p.get("radius", 0))
        if r <= 0:
            raise DetailError("detail_zone %s: circle needs radius > 0" % f["name"])
        cx, _, cz = w.pos
        return [(cx + r * math.cos(2 * math.pi * i / 64), cz + r * math.sin(2 * math.pi * i / 64)) for i in range(64)]
    if shape == "box":
        sx, sz = (float(v) for v in p.get("size", [0, 0]))
        if sx <= 0 or sz <= 0:
            raise DetailError("detail_zone %s: box needs size [width, depth] > 0" % f["name"])
        pts = [(-sx / 2, 0, -sz / 2), (sx / 2, 0, -sz / 2), (sx / 2, 0, sz / 2), (-sx / 2, 0, sz / 2)]
    elif shape == "polygon":
        pts = p.get("points") or []
        if len(pts) < 3:
            raise DetailError("detail_zone %s: polygon needs at least 3 points" % f["name"])
    else:
        raise DetailError("detail_zone %s: unknown shape %r (circle, box, polygon)" % (f["name"], shape))
    out = []
    for q in pts:
        wp = w.point(q)
        out.append((wp[0], wp[2]))
    return out


# ---------------------------------------------------------------- the resolver
class Detail:
    def __init__(self, project_meta, layer, flat):
        self.project_spec = project_meta.get("detail")
        self.layer_spec = layer.get("detail")
        self.project = expand(self.project_spec, "project.json detail: ")
        self.layer = expand(self.layer_spec, "layer %s detail: " % layer.get("id", "?"))
        self.explicit = self._passes(layer.get("terrain", {}).get("passes"))
        self.zones = []
        for f in flat:
            if f["kind"] != "detail_zone" or f["layer"] is not layer:
                continue
            p = f["props"]
            vals = expand({"preset": p.get("preset"), "dials": p.get("dials")}, "detail_zone %s: " % f["name"])
            self.zones.append(Zone(f["name"], zone_polygon(f), int(p.get("priority", 0)), float(p.get("blend", 0)), vals))
        self.units = {}
        self.base = {}
        for dial in DIALS:                                             # base per dial: layer passes > layer > project > standard
            for src in (self.explicit, self.layer, self.project, STANDARD):
                if dial in src:
                    self.base[dial] = guard(dial, src[dial], "layer terrain.passes: " if src is self.explicit else "")
                    break

    @staticmethod
    def _passes(passes):
        """terrain.passes (explicit, per project) -> dial values: {lods, grid, fine}; the base the zones modify."""
        out = {}
        for ps in passes or []:
            for lod in ps.get("lods", []):
                out["terrain.grid_lod%d" % lod] = ps["grid"]
                if lod == 9:
                    out["terrain.fine"] = (ps.get("fine") or {}).get("near", "roads") if ps.get("fine") else "off"
        return out

    # -- queries
    def at(self, dial, x, z):
        best = None
        for zn in self.zones:
            if dial in zn.values and zn.contains(x, z):
                if best is None or (zn.priority, -zn.area) > (best.priority, -best.area):
                    best = zn
        return best.values[dial] if best else self.base[dial]

    def blended(self, dial, x, z):
        """Linear blend from the base value to the zone's over `blend` m inside its border (numeric dials)."""
        best = None
        for zn in self.zones:
            if dial in zn.values and zn.contains(x, z):
                if best is None or (zn.priority, -zn.area) > (best.priority, -best.area):
                    best = zn
        if best is None:
            return self.base[dial]
        v = best.values[dial]
        if best.blend <= 0 or not isinstance(v, (int, float)):
            return v
        t = min(1.0, best.distance_inside(x, z) / best.blend)
        return self.base[dial] + (v - self.base[dial]) * t

    def patch(self, dial, x0, z0, size):
        """Value of a square unit [x0, x0+size] x [z0, z0+size]: the finest value of everything inside it (the 16 x 16 cell centres
        plus every zone that overlaps it)."""
        fine = max if DIALS[dial]["merge"] == "max" else min
        order = DIALS[dial].get("choices")
        key = (lambda v: order.index(v)) if order and DIALS[dial]["merge"] == "max" else None
        vals = []
        n = 16
        for i in range(n):                                             # cell centres: a border never decides
            for j in range(n):
                vals.append(self.at(dial, x0 + size * (i + 0.5) / n, z0 + size * (j + 0.5) / n))
        e = 1e-3                                                       # a zone that only shares an edge does not touch
        for zn in self.zones:
            if dial in zn.values and zn.touches(x0 + e, z0 + e, x0 + size - e, z0 + size - e):
                px = min(max((zn.bbox[0] + zn.bbox[2]) / 2, x0), x0 + size)
                pz = min(max((zn.bbox[1] + zn.bbox[3]) / 2, z0), z0 + size)
                if not zn.contains(px, pz):                            # a vertex of the zone inside the unit
                    inside = [q for q in zn.poly if x0 <= q[0] <= x0 + size and z0 <= q[1] <= z0 + size]
                    if not inside:
                        continue
                    px, pz = inside[0]
                vals.append(self.at(dial, px, pz))
        return fine(vals, key=key) if key else fine(vals)

    def entity_value(self, dial, f):
        """Value for a flattened entity: its own props["detail"][dial], else the value at its position."""
        own = (f["props"].get("detail") or {})
        if dial in own:
            return guard(dial, own[dial], "%s %s: " % (f["kind"], f["name"]))
        return self.at(dial, f["world"].pos[0], f["world"].pos[2])

    def record(self, dial, unit, value):
        self.units.setdefault(dial, {})[unit] = value

    def manifest(self):
        """What the manifest stores: sources, zones and the value each step resolved per unit (the detail-map overlay)."""
        return {"project": self.project_spec, "layer": self.layer_spec, "base": self.base,
                "sizes": {d: DIALS[d]["size"] for d in self.units},           # unit edge in m; unit key "XX_ZZ" = column / row on
                                                                              # that grid, origin (-16384, -16384)
                "zones": [{"name": z.name, "priority": z.priority, "blend": z.blend, "bbox": [round(v, 3) for v in z.bbox],
                           "values": z.values} for z in self.zones],
                "units": {d: dict(sorted(u.items())) for d, u in sorted(self.units.items())}}


def resolve(build):
    """The Detail of a Build (its layer, its flattened entities)."""
    return Detail(build.proj.meta, build.layer, build.flat)


# ---------------------------------------------------------------- the editor's dial list (R3 leftovers: detail_zone.dials form)
OPTIONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema", "options", "detail_dials.json")
DIAL_LABELS = {"terrain.grid_lod9": "Ground mesh near (LOD 9 grid)", "terrain.grid_lod10": "Ground mesh mid (LOD 10 grid)",
               "terrain.grid_lod11": "Ground mesh far (LOD 11 grid)", "terrain.grid_lod12": "Ground mesh farthest (LOD 12 grid)",
               "terrain.fine": "Fine ground near roads", "terrain.mesh": "Ground mesh kind", "navmesh.step": "AI navmesh step",
               "navmesh.max_slope": "AI walkable slope", "vegetation.tree_density": "Tree density",
               "vegetation.small_plants": "Small plants density", "light.distant": "Distant light dots",
               "object.clip": "Objects vanish far away", "object.lod_factor": "Object LOD distance factor"}
DIAL_UNITS = {"navmesh.step": "m", "navmesh.max_slope": "°"}


def options():
    """schema/options/detail_dials.json: one option per dial (value = its name) with what the editor's dial form needs: label,
    kind, min / max / choices, each preset's value, the unit it applies at and `about` (deterministic: from DIALS)."""
    out = []
    for name, d in DIALS.items():
        o = {"value": name, "label": DIAL_LABELS.get(name, name), "group": name.split(".")[0].capitalize(), "kind": d["kind"],
             "presets": {p: PRESETS[p][name] for p in PRESET_ORDER}, "applies_to": d["unit"], "about": d["about"]}
        if d["kind"] == "choice":
            o["choices"] = list(d["choices"])
        else:
            o.update(min=d["min"], max=d["max"])
        if name in DIAL_UNITS:
            o["unit"] = DIAL_UNITS[name]
        out.append(o)
    return {"about": "The detail dials a detail zone / layer / project may set one by one (tools/editor/detail.py DIALS; written by "
                     "`python tools/editor/detail.py options`, do not edit): label, kind, limits, each preset's value.",
            "options": out}


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["options"]:
        with open(OPTIONS, "w", encoding="utf-8", newline="\n") as f:
            json.dump(options(), f, indent=1, ensure_ascii=False)
            f.write("\n")
        print("->", OPTIONS)
    else:
        print("usage: python tools/editor/detail.py options")
