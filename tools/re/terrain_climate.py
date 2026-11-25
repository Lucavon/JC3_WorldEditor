"""Climate zones in the terrain generator (CZ2, docs/terrain.md "Climate zones", plan docs/work-plans/europe-biomes.md).

The layer setting `terrain.climate` gives each climate zone of an `earth_climate` raster its own ground materials, trees and limits:

    "climate": {
      "raster": "build/earth/europe65/climate",              # folder of tools/re/earth_climate.py (zones.npy + meta.json), workspace-relative or absolute
      "zones": {                                             # any subset of the raster's zones; an absent zone / key = the layer's own value
        "temperate": {
          "palette": {"flat": [[74, .5], [163, .3], [73, .2]],   # per surface class: id | [id, ...] | [[id, weight], ...] | [[id, weight, [r, g, b]], ...]
                      "mid": [...], "rock": [...], "forest": [...],  # (a third item is the far-field colour of that material, LOD 11 / 12)
                      "beach": [...], "shore": [...], "shore2": [...], "gravel": [...],
                      "bank": [...]},                        # beach + shore bands along LAKES AND RIVERS (not the sea) when terrain.beach is "coast"
          "trees": {"species": "oak"}                        # a SPECIES preset of terrain_gen, or {"mix": [[hash, weight], ...]}, or "none"
                                                             # (absent: derived from this zone's forest materials, else the layer's mix)
          "ridge_trees": [[hash, weight], ...] | "none",     # LOD 12 ridge trees (absent = vanilla's mix)
          "treeline": [lo, hi],                              # m above sea where the far canopy and the open-land trees fade out
          "lowland": {"forest": [a, b], "open": [a, b]},     # m above sea where canopy / open-land trees fade IN (today 8..30 and 4..12)
          "canopy": 1.0,                                     # 0..1: how much of the land under the treeline is forest (0 = none)
          "tree_density": 1.0,                               # factor on the baked trees' acceptance (like vegetation.tree_density)
          "open_trees": 1.0,                                 # factor on the trees OUTSIDE the forest (hillside groups, singles)
          "canopy_rgb": [19, 21, 8]                          # colour of the far canopy (LOD 12), what the shader shows at index 3
        }}}

Everything is a function of world position through `shares(x, z)`: the zone shares of the raster, blurred at the borders. Parameters are
blended with those shares (treeline, lowland edges, canopy, density, canopy colour), materials are blended by share per class (the same noise
fields as the layer's own classes, so a material that two zones share runs on across the border), trees pick a zone by share and its mix.

A patch only loads the zones it touches (`begin(box)`): its material list is the fixed classes plus the materials of those zones. Without
`terrain.climate` none of this is imported and every file stays byte-identical.
"""
import hashlib
import json
import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))

ZONE_CLASSES = ("flat", "mid", "rock", "forest", "beach", "shore", "shore2", "gravel")       # surface classes a zone may repaint
BANK_CLASSES = ("beach", "shore", "shore2", "gravel")                                      # the classes `bank` replaces on lake / river banks
PALETTE_KEYS = ZONE_CLASSES + ("bank", "bed")
ZONE_KEYS = ("palette", "trees", "ridge_trees", "treeline", "lowland", "canopy", "tree_density", "open_trees", "canopy_rgb")
DITHER_SCALE = 70.0       # m: a border between zones breaks into patches of about this size (ground materials and baked trees take ONE zone per point)
DITHER_SEED = 4242
PRESENT = 0.02            # a zone is loaded for a patch when its share reaches this anywhere in the patch's box
BANK_EDGES = (2.0, 14.0)  # m: the nearest water is a lake / river (not the sea) when it is no more than this far beyond the nearest water of any kind


class ClimateError(ValueError):
    """A terrain.climate value the generator cannot take (the message names it and says what is allowed)."""


# ---------------------------------------------------------------- parsing (no raster, no heightfield: the editor's guards run this)

def _num(v, lo, hi, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ClimateError("%s = %r: a number %g..%g" % (what, v, lo, hi))
    return float(v)


def _pair(v, lo, hi, what):
    if (not isinstance(v, (list, tuple)) or len(v) != 2 or any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in v)
            or not lo <= v[0] < v[1] <= hi):
        raise ClimateError("%s = %r: [low, high] metres above sea, %g <= low < high <= %g" % (what, v, lo, hi))
    return (float(v[0]), float(v[1]))


def _entries(tg, cls, spec, where):
    """([(material id, weight)], {id: (r, g, b)}) of one palette value; ClimateError names the zone and class."""
    items = [spec] if isinstance(spec, (int, float)) and not isinstance(spec, bool) else spec
    if not isinstance(items, (list, tuple)) or not items:
        raise ClimateError("%s palette %s = %r: a material id, a list of ids, or [[id, weight], ...]" % (where, cls, spec))
    plain, alb = [], {}
    for it in items:
        if isinstance(it, (int, float)) and not isinstance(it, bool):
            it = [it]
        if not isinstance(it, (list, tuple)) or not 1 <= len(it) <= 3:
            raise ClimateError("%s palette %s: %r is not an id, [id, weight] or [id, weight, [r, g, b]]" % (where, cls, it))
        plain.append(list(it[:2]))
        if len(it) == 3:
            c = it[2]
            if not (isinstance(c, (list, tuple)) and len(c) == 3 and all(isinstance(x, (int, float)) and 0 <= x <= 255 for x in c)):
                raise ClimateError("%s palette %s: the far colour %r of material %r is [r, g, b] 0..255" % (where, cls, c, it[0]))
            alb[int(it[0])] = tuple(int(round(x)) for x in c)
    try:
        ent = tg._palette_entries(cls, plain)
    except ValueError as e:
        raise ClimateError("%s %s" % (where, e.args[0]))
    return ent, alb


def parse(spec, tg):
    """Validate `terrain.climate` and normalise it: {"raster": absolute path, "zones": {name: {...}}} with palettes as [(id, weight)]
    lists, tree mixes as {hash: weight} (species presets resolved), numbers as floats. `tg` = terrain_gen (its palette / species rules)."""
    if not isinstance(spec, dict):
        raise ClimateError("terrain.climate = %r: an object {\"raster\": folder, \"zones\": {zone: {...}}}" % (spec,))
    unknown = sorted(set(spec) - {"raster", "zones"})
    if unknown:
        raise ClimateError("terrain.climate: unknown keys %s (raster, zones)" % ", ".join(unknown))
    raster = spec.get("raster")
    if not isinstance(raster, str) or not raster:
        raise ClimateError("terrain.climate.raster = %r: the folder of the climate raster (tools/re/earth_climate.py build)" % (raster,))
    folder = raster if os.path.isabs(raster) else os.path.normpath(os.path.join(WS, raster))
    zones = spec.get("zones") or {}
    if not isinstance(zones, dict):
        raise ClimateError("terrain.climate.zones = %r: {zone name: {...}}" % (zones,))
    known = None
    try:
        import earth_climate
        known = tuple(earth_climate.ZONES)
    except ImportError:
        pass
    out = {}
    for name, z in zones.items():
        where = "climate zone %s:" % name
        if known is not None and name not in known:
            raise ClimateError("climate zone %r: one of %s" % (name, ", ".join(known)))
        if not isinstance(z, dict):
            raise ClimateError("%s %r: an object with %s" % (where, z, ", ".join(ZONE_KEYS)))
        bad = sorted(set(z) - set(ZONE_KEYS))
        if bad:
            raise ClimateError("%s unknown keys %s (allowed: %s)" % (where, ", ".join(bad), ", ".join(ZONE_KEYS)))
        zs = {"palette": {}, "albedo": {}}
        for cls, v in (z.get("palette") or {}).items():
            if cls not in PALETTE_KEYS:
                raise ClimateError("%s palette class %r: one of %s" % (where, cls, ", ".join(PALETTE_KEYS)))
            zs["palette"][cls], alb = _entries(tg, cls, v, where)
            zs["albedo"].update(alb)
        tr = z.get("trees")
        if tr is not None:
            if tr == "none":
                zs["mix"] = {}
            elif isinstance(tr, dict) and set(tr) == {"species"}:
                if tr["species"] not in tg.SPECIES:
                    raise ClimateError("%s trees.species = %r: one of %s" % (where, tr["species"], ", ".join(tg.SPECIES)))
                if "forest" not in zs["palette"] and tg.SPECIES[tr["species"]]:
                    zs["palette"]["forest"] = tg._palette_entries("forest", tg.SPECIES[tr["species"]])
                zs["species"] = tr["species"]
            elif isinstance(tr, dict) and set(tr) == {"mix"}:
                zs["mix"] = _mix(tr["mix"], where + " trees.mix")
            else:
                raise ClimateError("%s trees = %r: \"none\", {\"species\": %s} or {\"mix\": [[hash, weight], ...]}" % (where, tr, "|".join(tg.SPECIES)))
        rt = z.get("ridge_trees")
        if rt is not None:
            zs["ridge"] = {} if rt == "none" else _mix(rt, where + " ridge_trees")
        if "treeline" in z:
            zs["treeline"] = _pair(z["treeline"], 0, 3200, where + " treeline")
        lo = z.get("lowland")
        if lo is not None:
            if not isinstance(lo, dict) or set(lo) - {"forest", "open"}:
                raise ClimateError("%s lowland = %r: {\"forest\": [a, b], \"open\": [a, b]}" % (where, lo))
            for k, v in lo.items():
                zs["lowland_" + k] = _pair(v, -50, 3200, where + " lowland." + k)
        for k, hi in (("canopy", 1.0), ("tree_density", 3.0), ("open_trees", 3.0)):
            if k in z:
                zs[k] = _num(z[k], 0.0, hi, where + " " + k)
        if "canopy_rgb" in z:
            c = z["canopy_rgb"]
            if not (isinstance(c, (list, tuple)) and len(c) == 3 and all(isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 255 for x in c)):
                raise ClimateError("%s canopy_rgb = %r: [r, g, b] 0..255 (the colour the far canopy shows; vanilla 19, 21, 8)" % (where, c))
            zs["canopy_rgb"] = tuple(float(x) for x in c)
        out[name] = zs
    return {"raster": folder, "zones": out}


def _mix(v, where):
    if not isinstance(v, (list, tuple)) or not v:
        raise ClimateError("%s = %r: [[object hash, weight], ...]" % (where, v))
    mix = {}
    for it in v:
        if not (isinstance(it, (list, tuple)) and len(it) == 2 and isinstance(it[0], int) and not isinstance(it[0], bool)
                and isinstance(it[1], (int, float)) and it[1] > 0):
            raise ClimateError("%s: %r is not [object hash (a whole number), weight > 0]" % (where, it))
        mix[int(it[0])] = mix.get(int(it[0]), 0.0) + float(it[1])
    return mix


# ---------------------------------------------------------------- the object the generator holds (H.climate)

class Zone:
    """The effective settings of one zone: the zone's own values over the layer's (terrain_gen's module state after apply_style)."""

    def __init__(self, name, zs, tg):
        zs = zs or {"palette": {}, "albedo": {}}
        self.name = name
        self.variants = {}                                   # class -> [(material, prior, albedo)]
        for cls in ZONE_CLASSES:
            ent = zs["palette"].get(cls)
            if ent is None:
                self.variants[cls] = list(tg.VARIANTS.get(cls) or [(tg.MAT[cls], 1.0, tg.ALBEDO[cls])])
            else:
                self.variants[cls] = [(m, w, zs["albedo"].get(m) or tg.MAT_ALBEDO.get(m) or tg._albedo(m)) for m, w in ent]
        self.bank = None
        if zs["palette"].get("bank"):
            self.bank = [(m, w, zs["albedo"].get(m) or tg.MAT_ALBEDO.get(m) or tg._albedo(m)) for m, w in zs["palette"]["bank"]]
        self.bed = None
        if zs["palette"].get("bed"):
            self.bed = [(m, w, zs["albedo"].get(m) or tg.MAT_ALBEDO.get(m) or tg._albedo(m)) for m, w in zs["palette"]["bed"]]
        if "mix" in zs:
            self.mix = dict(zs["mix"])
        elif "forest" in zs["palette"]:
            self.mix = tg.tree_mix(zs["palette"]["forest"])
        else:
            self.mix = dict(tg.TREES_FOREST)
        self.ridge = dict(zs["ridge"]) if "ridge" in zs else dict(tg.TREES_RIDGE)
        self.treeline = zs.get("treeline", tuple(tg.TREELINE))
        self.forest_edges = zs.get("lowland_forest", (8.0, 30.0))
        self.open_edges = zs.get("lowland_open", (4.0, 12.0))
        self.canopy = zs.get("canopy", 1.0)
        self.tree_density = zs.get("tree_density", 1.0)
        self.open_trees = zs.get("open_trees", 1.0)
        self.canopy_rgb = zs.get("canopy_rgb", None)         # None = the file's constant (vanilla's)
        self.albedo = dict(zs["albedo"])

    def materials(self):
        """Every material the zone can paint, in class order."""
        out = []
        for cls in ZONE_CLASSES:
            out += [m for m, _, _ in self.variants[cls]]
        if self.bank:
            out += [m for m, _, _ in self.bank]
        if self.bed:
            out += [m for m, _, _ in self.bed]
        return out


class Climate:
    """H.climate: the raster's zone shares and the per-zone settings. `begin(box)` / `end()` bracket one patch."""

    def __init__(self, parsed, tg):
        import earth_climate
        self.folder = parsed["raster"]
        self.raster = earth_climate.load(self.folder)
        self.names = tuple(self.raster.zones)
        bad = sorted(set(parsed["zones"]) - set(self.names))
        if bad:
            raise ClimateError("climate zones %s are not in the raster %s (it has %s)" % (", ".join(bad), self.folder, ", ".join(self.names)))
        self.zones = [Zone(n, parsed["zones"].get(n), tg) for n in self.names]
        nz = len(self.zones)
        self.nz = nz
        self.active = np.ones(nz, bool)
        self._memo = None
        f = lambda get: np.array([get(z) for z in self.zones], np.float64)
        self.tl_lo, self.tl_hi = f(lambda z: z.treeline[0]), f(lambda z: z.treeline[1])
        self.fo_lo, self.fo_hi = f(lambda z: z.forest_edges[0]), f(lambda z: z.forest_edges[1])
        self.op_lo, self.op_hi = f(lambda z: z.open_edges[0]), f(lambda z: z.open_edges[1])
        self.canopy, self.density, self.open_trees = f(lambda z: z.canopy), f(lambda z: z.tree_density), f(lambda z: z.open_trees)
        self.has_rgb = any(z.canopy_rgb is not None for z in self.zones)
        self.rgb = np.array([z.canopy_rgb or (0.0, 0.0, 0.0) for z in self.zones], np.float64)
        self.has_bank = any(z.bank for z in self.zones)
        self.has_bed = any(z.bed for z in self.zones)
        self._noise = tg.Noise(DITHER_SEED)
        rng = np.random.default_rng(1)
        sample = self._noise.fbm(rng.uniform(-30000, 30000, 60000) / DITHER_SCALE, rng.uniform(-30000, 30000, 60000) / DITHER_SCALE, 3)
        self._q = np.percentile(sample, np.linspace(0, 100, 129))          # noise value -> uniform 0..1 (the fbm is bell-shaped)
        for m, alb in self.new_albedo().items():             # the far colour of every zone material (LOD 11 / 12 and untinted LOD 10)
            tg.MAT_ALBEDO.setdefault(m, alb)
        tg.MAT_ALBEDO.update(self.overrides)

    # ---- one patch
    def begin(self, box, thr=PRESENT):
        """Load the zones that reach `thr` anywhere in the box (world x0, z0, x1, z1); at least the strongest one."""
        r0, r1, c0, c1 = self.raster._window(*box)
        block = np.asarray(self.raster.raster[r0:r1, c0:c1])
        top = block.max(axis=(0, 1)) / 255.0
        act = top >= thr
        if not act.any():
            act[int(np.argmax(top))] = True
        self.active, self._memo = act, None
        return [self.names[i] for i in np.flatnonzero(act)]

    def end(self):
        self.active, self._memo = np.ones(self.nz, bool), None

    def active_zones(self):
        return [i for i in range(self.nz) if self.active[i]]

    def digest(self, box):
        """The raster values a patch's box reads (earth_climate.digest): part of the patch cache key."""
        return self.raster.digest(*box)

    # ---- fields
    def shares(self, x, z):
        """Zone shares (..., nz) float32 at world x, z, restricted to the loaded zones and renormalised (the last call is remembered:
        forest_cover, material_weights and the trees ask for the same texel block in a row)."""
        x, z = np.broadcast_arrays(np.asarray(x, np.float64), np.asarray(z, np.float64))
        key = (x.shape, x.tobytes(), z.tobytes(), self.active.tobytes())
        if self._memo is not None and self._memo[0] == key:
            return self._memo[1]
        s = self.raster.weights(x, z)
        if not self.active.all():
            s = s * self.active
            tot = s.sum(-1, keepdims=True)
            lone = np.zeros(self.nz, np.float32)
            lone[int(np.argmax(self.active))] = 1.0
            s = np.where(tot > 1e-6, s / np.maximum(tot, 1e-6), lone)
        self._memo = (key, s)
        return s

    def uniform(self, x, z):
        """A smooth field of uniform values in (0, 1) over the world (the zone dither): about DITHER_SCALE m between its hills and hollows."""
        v = self._noise.fbm(np.asarray(x, np.float64) / DITHER_SCALE + 17.3, np.asarray(z, np.float64) / DITHER_SCALE - 4.1, 3)
        return np.clip(np.interp(v, self._q, np.linspace(0.0, 1.0, len(self._q))), 1e-6, 1 - 1e-6)

    def pick(self, x, z):
        """One-hot zone (..., nz) per point: the interval of the cumulative shares that the dither field falls into. A border between two zones is
        then a mosaic of one zone's materials and trees per point (the shares set the mix), not a cross-fade of both zones' variants (which would
        put 15 materials into one texel's neighbourhood and drop most of them: the 4-candidate limit)."""
        s = self.shares(x, z)
        if int(self.active.sum()) == 1:
            return s
        u = self.uniform(x, z)
        k = np.minimum((u[..., None] > np.cumsum(s, axis=-1)).sum(-1), self.nz - 1)
        out = np.zeros(s.shape, np.float32)
        np.put_along_axis(out, k[..., None], 1.0, -1)
        return out

    def blend(self, s, arr):
        """Share-weighted value of a per-zone parameter array (nz,) at the texels of `s` (..., nz), float64, zone by zone
        (`s @ arr` would go through BLAS, whose rounding depends on the CPU: terrain_gen.dot3)."""
        out = s[..., 0] * arr[0]
        for k in range(1, len(arr)):
            out = out + s[..., k] * arr[k]
        return out

    def canopy_colour(self, x, z):
        """Far-canopy colour (..., 3) 0..255 at world points, or None when no zone sets one."""
        if not self.has_rgb:
            return None
        s = self.shares(x, z)
        return np.stack([self.blend(s, self.rgb[:, c]) for c in range(3)], -1)

    def bank_share(self, H, x, z):
        """0..1: where the beach strip lies along a RIVER or a water-box lake, not along the sea: the larger of (a) the nearest water of any kind
        is a water box (a second Coast with level -1e9, the distance to the boxes only, within 2..14 m of the all-water distance) and (b)
        terrain_coast.Coast.bank, which tells the carved sea-level river channels from the sea and lake basins (the water-colour session,
        2026-11-02). Needs the layer's coast rule and a climate with a bank palette; None otherwise."""
        coast, boxes = getattr(H, "coast", None), getattr(H, "coast_boxes", None)
        if coast is None or not self.has_bank:
            return None
        out = None
        if boxes is not None:
            d = boxes.dist(x, z) - coast.dist(x, z)
            t = np.clip((d - BANK_EDGES[0]) / (BANK_EDGES[1] - BANK_EDGES[0]), 0, 1)
            out = 1 - t * t * (3 - 2 * t)
        if hasattr(coast, "bank"):
            rb = coast.bank(x, z)
            out = rb if out is None else np.maximum(out, rb)
        return out

    def bed_share(self, H, x, z, ground):
        """0..1: the ground under a RIVER or a water-box lake, not under the sea: the larger of terrain_coast.Coast.river_bed (the carved sea-level channels) and the
        water boxes' mask at world height `ground`. Over 0-5 m of water the picture is the bed (docs/water-colour.md) and the sea class (material 8) renders pale, so a
        river over it is turquoise; a darker `bed` palette makes it river-coloured. None without a bed palette."""
        if not self.has_bed:
            return None
        out = None
        coast, waters = getattr(H, "coast", None), getattr(H, "waters", None)
        if coast is not None and hasattr(coast, "river_bed"):
            out = coast.river_bed(x, z)
        if waters is not None:
            wm = waters.mask(x, z, ground)
            out = wm if out is None else np.maximum(out, wm)
        return out

    # ---- materials of a patch
    def materials(self, fixed):
        """The patch's material list: `fixed` (the layer's materials) + the materials of the loaded zones, no repeats."""
        out = list(fixed)
        seen = set(out)
        for i in self.active_zones():
            for m in self.zones[i].materials():
                if m not in seen:
                    seen.add(m)
                    out.append(m)
        return out

    def all_materials(self):
        out, seen = [], set()
        for z in self.zones:
            for m in z.materials():
                if m not in seen:
                    seen.add(m)
                    out.append(m)
        return out

    @property
    def overrides(self):
        """Far colours the style states for a material ([id, weight, [r, g, b]]): they win over the generator's estimate."""
        d = {}
        for z in self.zones:
            d.update(z.albedo)
        return d

    def new_albedo(self):
        """{material: far colour} of every zone material (the colour its entry carries: an override or the generator's estimate)."""
        d = {}
        for z in self.zones:
            for cls in ZONE_CLASSES:
                for m, _, a in z.variants[cls]:
                    d.setdefault(m, a)
            for m, _, a in z.bank or []:
                d.setdefault(m, a)
            for m, _, a in z.bed or []:
                d.setdefault(m, a)
        return d

    def tree_hashes(self):
        """Every baked-tree object any zone can place (the checker's known set)."""
        out = set()
        for z in self.zones:
            out |= set(z.mix) | set(z.ridge)
        return out

    def pick_trees(self, s, u, ridge):
        """Object hash per tree (0 = none here): zone by the share `s` (n, nz) and the uniform u (n,), then the zone's mix (the same u
        scaled inside the zone's share interval, so one draw stays deterministic)."""
        n = len(u)
        out = np.zeros(n, np.uint32)
        if not n:
            return out
        cum = np.cumsum(s, axis=-1)
        zi = np.minimum((u[:, None] > cum).sum(-1), self.nz - 1)
        prev = np.where(zi > 0, np.take_along_axis(cum, np.maximum(zi - 1, 0)[:, None], -1)[:, 0], 0.0)
        width = np.take_along_axis(s, zi[:, None], -1)[:, 0]
        v = np.clip((u - prev) / np.maximum(width, 1e-9), 0.0, 1.0 - 1e-9)
        for k in np.unique(zi):
            mix = self.zones[k].ridge if ridge else self.zones[k].mix
            sel = np.flatnonzero(zi == k)
            if not mix or not len(sel):
                continue
            hs = np.array(list(mix), np.uint32)
            w = np.array(list(mix.values()), float)
            c = np.cumsum(w / w.sum())
            out[sel] = hs[np.minimum(np.searchsorted(c, v[sel], side="right"), len(hs) - 1)]
        return out
