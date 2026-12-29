"""Step terrain: terrain patches of all LODs (terrain_gen.py) + check (terrain_gen_check.py). Runs concurrently (leaf).

Detail (detail.py): the grid of every patch and the LOD 9 fine split are dials; a patch takes the finest value of the zones that
touch it. When all patches of a pass resolve to one value the pass runs exactly as it always did (one terrain_gen call, no
--only), so `standard` is byte-identical; otherwise the pass is split per LOD and per distinct value, each with --only <patches>.

Vegetation (T4): `vegetation.tree_density` (LOD 10-12 patches) and `vegetation.small_plants` (LOD 9 patches) are detail dials like the
grids: a patch takes the finest value of what touches it, runs split per distinct value, and the layer properties are their layer
level. `vegetation.near_range` / `near_density` / `near_layers` write climate/vegetation.vegetationinfo (terrain_gen_vegetation.py).

Style (T1): the layer's `vegetation` {tree_density, treeline, species, far_forest} and `terrain` {palette, lod10_materials} become one
JSON file for terrain_gen.py / terrain_gen_check.py (`--style`; their defaults = today's constants, so a layer without them builds the
same bytes). Guards are checked here, with the reason.

Audio (T5, audio()): `terrain.audio` "auto" adds a WorldAudioPatchData block (ambient sound zones sampled from the ground materials)
to every LOD 9 patch, `audio_zone` entities override the zone inside their outline ("none" = silence); "off" (default) = today's
patches without the block. Both travel in the style file, so the patch cache and the check see them.

Extent (T2, heightmap.extent): a layer over several cells generates the patches of all of them (one terrain_gen run, the extent
comes from the baked heightmap's sidecar). A vanilla-base layer (terrain.base "vanilla") does not generate terrain: it rewrites the
game's own patches the edit reaches (terrain_gen_vanilla.py edit: heights + terrain.paint, keeping vanilla's mesh, materials and
vegetation) and checks them against their originals; style, palette and vegetation dials do not apply there. A world-base layer
(terrain.base "world", B1d) is the same edit on the patches of the installed world without this project (heightmap.extent's
merge view: other projects' islands included), read with `--view`.

Mesh (T6a): terrain.mesh "adaptive" (or the detail dial terrain.mesh) builds the LOD 9 patches with the quadtree mesher
(terrain_gen.py --mesh adaptive, tools/re/terrain_mesh_adaptive.py: small quads where the ground bends, at most terrain.mesh_budget
per patch); LOD 10-12 keep their grids, the fine split is off. Absent / "uniform" = the grid, today's bytes.

Directions (T6b): terrain.directions "slope" displaces the LOD 9 texels along the smoothed ground normal on slopes (no smeared texels
on cliffs; terrain_gen.py --directions slope); on a uniform layer the grid is then written by the adaptive writer (no fine split).
Absent / "vertical" = today's bytes.

Cliffs (T6c, kind cliff): each cliff entity folds the LOD 9 surface into an overhang (tools/re/terrain_carve.py, terrain_gen.py
--cliffs); the layer's LOD 9 mesh becomes adaptive (an explicit terrain.mesh uniform is refused), the far LODs, plants and trees see
the overhang's top. The fold is built and checked (turn radius, overlap, self-intersection) before the generator runs, so a bad
cliff fails with its name and position. The AI navmesh, horizon and PDA bakes follow the baked heightmap (a warning says so)."""
import ast
import hashlib
import json
import os
import re

from .context import RE, WS, StepError, issue, srckey, sha1, tail, wj
from . import heightmap
from . import sculpt3d
import cachekeys
import detail
import veg_preset

NAME = "terrain"
DEFAULT_PASSES = [{"lods": [9], "grid": 24}, {"lods": [10, 11, 12], "grid": 16}]
# vanilla/today values: a property equal to its default is left out of the style (same stamp, same bytes)
TREELINE = [480, 620]
SPECIES = ("oak", "evergreen", "snow", "dead")
MATERIALS_JSON = os.path.join(RE, "terrain_gen_materials.json")
PLANTS_JSON = os.path.join(RE, "terrain_gen_plants.json")
VEG_DIALS = ("vegetation.tree_density", "vegetation.small_plants")
NEAR_SCALE = {"vegetation.near_range": (0.25, 1.5), "vegetation.near_density": (0.1, 1.5)}


def patch_values(b, lod):
    """{"XX_ZZ": (grid, fine, tree_density, small_plants)} for the LOD's patches in the cell: the detail dials, quantised to the patch.
    tree_density is only meaningful for LOD 10-12 (baked trees) and small_plants for LOD 9; the other is None so that a pass spanning
    both still merges into one run when the geometry dials agree."""
    cx, cz = b.cell
    n = 1 << (12 - lod)
    size = 4096 / n
    nx, nz = heightmap.extent(b).get("cells", [1, 1])
    gd, fd = "terrain.grid_lod%d" % lod, "terrain.fine"
    out = {}
    for i in range(n * nx):
        for j in range(n * nz):
            x0, z0 = b.origin[0] + i * size, b.origin[1] + j * size
            name = "%02d_%02d" % (cx * n + i, cz * n + j)
            g = b.detail.patch(gd, x0, z0, size)
            f = b.detail.patch(fd, x0, z0, size) if lod == 9 else "off"
            b.detail.record(gd, name, g)
            if lod == 9:
                b.detail.record(fd, name, f)
            td = sp = None
            if lod == 9:
                sp = b.detail.patch(VEG_DIALS[1], x0, z0, size)
                b.detail.record(VEG_DIALS[1], name, sp)
            else:
                td = b.detail.patch(VEG_DIALS[0], x0, z0, size)
                if lod == 10:
                    b.detail.record(VEG_DIALS[0], name, td)
            out[name] = (g, f, td, sp)
    return out


def _veg(vals):
    """(tree_density, small_plants) of a set of patch values (the dials that apply; defaults for the rest)."""
    td = {v[2] for v in vals if v[2] is not None}
    sp = {v[3] for v in vals if v[3] is not None}
    return (td.pop() if td else 1.0), (sp.pop() if sp else 0.0), len(td) <= 1 and len(sp) <= 1


def runs(b, passes):
    """[(lods, grid, fine near or None, only patch names or None, fine options, (tree_density, small_plants))] for terrain_gen.py."""
    out = []
    for ps in passes:
        per = {lod: patch_values(b, lod) for lod in ps["lods"]}
        vals = {v for pv in per.values() for v in pv.values()}
        extra = ps.get("fine") or {}
        geo = {v[:2] for v in vals}
        td, sp, one = _veg(vals)
        if len(geo) == 1 and one:
            (g, f), = geo
            out.append((list(ps["lods"]), g, f if f != "off" else None, None, extra, (td, sp)))
            continue
        for lod, pv in per.items():
            for v in sorted(set(pv.values()), key=lambda v: (v[0], str(v[1]), v[2] or 0, v[3] or 0)):
                (g, f, _td, _sp) = v
                out.append(([lod], g, f if f != "off" else None, sorted(n for n, x in pv.items() if x == v), extra,
                            (1.0 if _td is None else _td, 0.0 if _sp is None else _sp)))
    return out


MESH_BUDGET = (256, 8192, 2048)                                 # quads per LOD 9 patch: min, max (GPU upload slot), default
DIRECTIONS = ("vertical", "slope")
CLIFF_DEFAULTS = {"overhang": 10.0, "band": [0.0, 30.0], "roughness": 0.3, "side": "auto"}


def directions(b):
    """T6b: terrain.directions of the layer ("vertical" = today)."""
    d = b.t.get("directions", "vertical")
    if d not in DIRECTIONS:
        raise StepError("terrain.directions = %r: vertical (today) or slope (texels displaced along the ground's normal on slopes)"
                        % (d,))
    return d


def cliffs(b):
    """T6c: the layer's cliff entities as terrain_carve specs (world X / Z line, props with their defaults), [] = none. StepError
    (and an @issue on the entity) for values the fold cannot take."""
    import terrain_carve
    out = []
    for f in b.of("cliff"):
        if f.get("layer") is not b.layer:
            continue
        p = f["props"]
        pts = [f["world"].point(q) for q in p.get("points") or []]
        spec = {"name": f["name"], "points": [[round(x, 3), round(z, 3)] for x, _, z in pts]}
        for k, v in CLIFF_DEFAULTS.items():
            spec[k] = list(p[k]) if isinstance(p.get(k), (list, tuple)) else p.get(k, v)
        if p.get("thickness") is not None:
            spec["thickness"] = p["thickness"]
        try:
            terrain_carve.validate(spec)
        except terrain_carve.CliffError as e:
            issue(severity="error", step="terrain", entity=f["name"], pos=spec["points"][0] if spec["points"] else None, msg=str(e))
            raise StepError(str(e))
        out.append(spec)
    return out


def check_cliffs(H, specs, cell):
    """Build the folds on the baked heightmap before the generator runs: CliffError -> @issue on the cliff + StepError."""
    import terrain_carve
    import terrain_gen
    try:
        terrain_carve.CliffField(terrain_gen.heightfield(*cell, heightmap=H), specs)
    except terrain_carve.CliffError as e:
        name = next((c["name"] for c in specs if ("cliff %s:" % c["name"]) in str(e) or (" %s " % c["name"]) in str(e)), None)
        pos = next((c["points"][0] for c in specs if c["name"] == name), None)
        issue(severity="error", step="terrain", entity=name, pos=pos, msg=str(e))
        raise StepError(str(e))


def mesh(b):
    """T6a: {"mode": "adaptive", "budget": N} for terrain_gen's LOD 9 run, or None (uniform grid, today's bytes). terrain.mesh on the
    layer wins; else the detail dial terrain.mesh, and one adaptive LOD 9 patch makes the whole layer adaptive (a uniform and an
    adaptive patch side by side would not share their border texels: 1.33 vs 2 m lattice)."""
    mode = b.t.get("mesh")
    if mode is None:
        cx, cz = b.cell
        nx, nz = heightmap.extent(b).get("cells", [1, 1])
        vals = []
        for i in range(8 * nx):
            for j in range(8 * nz):
                v = b.detail.patch("terrain.mesh", b.origin[0] + i * 512, b.origin[1] + j * 512, 512)
                b.detail.record("terrain.mesh", "%02d_%02d" % (cx * 8 + i, cz * 8 + j), v)
                vals.append(v)
        mode = "adaptive" if "adaptive" in vals else "uniform"
    if mode not in ("uniform", "adaptive"):
        raise StepError("terrain.mesh = %r: uniform or adaptive" % (mode,))
    budget = b.t.get("mesh_budget", MESH_BUDGET[2])
    if isinstance(budget, bool) or not isinstance(budget, int) or not MESH_BUDGET[0] <= budget <= MESH_BUDGET[1]:
        raise StepError("terrain.mesh_budget = %r: a whole number of quads per LOD 9 patch, %d..%d (8,192 = the engine's GPU slot)"
                        % ((budget,) + MESH_BUDGET[:2]))
    return {"mode": "adaptive", "budget": budget} if mode == "adaptive" else None


def style(b):
    """The generator's style dict of the layer (tools/re/terrain_gen.py apply_style); {} = today's constants."""
    v, t = b.layer.get("vegetation") or {}, b.t
    st = {}
    d = v.get("tree_density", 1.0)
    if isinstance(d, bool) or not isinstance(d, (int, float)) or not 0 <= d:
        raise StepError("vegetation.tree_density = %r: a factor 0..3 (1 = today's baked trees; a dense tile stops at the proven 2,000 per tile)" % (d,))
    if d != 1:
        st["tree_density"] = float(d)
    tl = v.get("treeline", TREELINE)
    if (not isinstance(tl, (list, tuple)) or len(tl) != 2 or not all(isinstance(x, (int, float)) for x in tl)
            or not 0 <= tl[0] < tl[1]):
        raise StepError("vegetation.treeline = %r: [lo, hi] metres above sea, 0 <= lo < hi" % (tl,))
    if list(tl) != TREELINE:
        st["treeline"] = [float(x) for x in tl]
    sp = v.get("species", "oak")
    if sp not in SPECIES:
        raise StepError("vegetation.species = %r: one of %s" % (sp, ", ".join(SPECIES)))
    if sp != "oak":
        st["species"] = sp
    if t.get("palette"):
        st["palette"] = t["palette"]
    bare = [c for c in b.layer.get("_bare", ()) if c in veg_preset.PAINTED_CLASSES]
    if bare and not t.get("climate"):                                    # nothing grows by itself: what is painted has its own ground
        import terrain_gen
        st["paint_ground"] = {c: terrain_gen.standard_ground(c, sp) for c in bare}
    if t.get("lod10_materials"):
        st["lod10_materials"] = True
    st.update(beach(b))
    st.update(climate(b))
    st.update(audio(b))
    sp = v.get("small_plants", 0.0)
    if isinstance(sp, bool) or not isinstance(sp, (int, float)) or not 0 <= sp:
        raise StepError("vegetation.small_plants = %r: a factor 0..3 (0 = none = today's files, 1 = vanilla's density; each instance "
                        "adds 64 B of dynamic memory and a 128 m tile stops at 1,500)" % (sp,))
    if sp != 0:
        st["small_plants"] = float(sp)
    if st:
        import terrain_gen          # validates palette classes / material ids / weights with the generator's own rules
        try:
            terrain_gen.apply_style(st)
        except (ValueError, KeyError, TypeError) as e:
            raise StepError("terrain style: %s" % (e.args[0] if e.args else e))
        finally:
            terrain_gen.apply_style(None)
    return st


def climate(b):
    """CZ2, terrain.climate: {"climate": spec} (zone table over an earth_climate raster, tools/re/terrain_climate.py) or {} (absent:
    every file stays as it was). The generator's own parse validates it; StepError says what is wrong and what is allowed."""
    spec = b.t.get("climate")
    if not spec:
        return {}
    if b.t.get("base", "seabed") != "seabed":
        raise StepError("terrain.climate: only on a seabed-base layer (a vanilla-base layer keeps the game's own materials)")
    import terrain_climate
    import terrain_gen
    try:
        parsed = terrain_climate.parse(spec, terrain_gen)
    except terrain_climate.ClimateError as e:
        raise StepError("terrain.climate: %s" % (e.args[0],))
    for f in CLIMATE_FILES:
        if not os.path.exists(os.path.join(parsed["raster"], f)):
            raise StepError("terrain.climate.raster = %r has no %s: build it with python -E -P tools/re/earth_climate.py build TIF OUT"
                            % (spec["raster"], f))
    return {"climate": spec}


def climate_inputs(st):
    """The raster files a climate style reads (inputs of the step: a new raster re-runs it) and the tool files it adds."""
    if not st.get("climate"):
        return [], []
    import terrain_climate
    import terrain_gen
    folder = terrain_climate.parse(st["climate"], terrain_gen)["raster"]
    return [os.path.join(folder, f) for f in CLIMATE_FILES], ["terrain_climate.py", "earth_climate.py"]


CLIMATE_FILES = ("zones.npy", "meta.json")
BEACH_MODES = ("height", "coast")
BEACH_REACH = (4.0, 200.0, 24.0)                                # m: min, max, default


def beach(b):
    """EF, terrain.beach "coast": {"beach": {"mode": "coast", "reach": m}} (terrain_coast.py: sand only within `reach` m of the water
    and on beach slopes, land classes everywhere else), or {} for "height" (today: everything below 4 m above sea is beach)."""
    mode = b.t.get("beach", "height")
    if mode not in BEACH_MODES:
        raise StepError("terrain.beach = %r: height (today: every texel below 4 m above sea is sand) or coast (sand only within "
                        "terrain.beach_reach of the water, on beach slopes; low land elsewhere is grass / rock like higher land)" % (mode,))
    reach = b.t.get("beach_reach", BEACH_REACH[2])
    if isinstance(reach, bool) or not isinstance(reach, (int, float)) or not reach > 0:   # UF-1: the usual range is the editor's warning
        raise StepError("terrain.beach_reach = %r: metres from the water, above 0 (the sand fades out between 0.7 and 1.3 times this)" % (reach,))
    if mode == "height":
        return {}
    if b.t.get("base", "seabed") != "seabed":
        raise StepError("terrain.beach coast: only on a seabed-base layer (a vanilla-base layer keeps the game's own materials)")
    return {"beach": {"mode": "coast", "reach": float(reach)}}


AUDIO_MODES = ("off", "auto")


def audio(b):
    """{"audio": True, "audio_zones": [...]} of the layer's `terrain.audio` and its audio_zone entities (T5), or {} (off: today's
    patches, no WorldAudioPatchData). StepError with the reason for anything the generator cannot take."""
    mode = b.t.get("audio", "off")
    if mode not in AUDIO_MODES:
        raise StepError("terrain.audio = %r: off (no ambient sound bed, today's patches) or auto (sample zones from the ground "
                        "materials into every LOD 9 patch)" % (mode,))
    zones = b.of("audio_zone") if hasattr(b, "of") else []
    if zones and mode != "auto":
        raise StepError("audio_zone %s: set the layer's terrain.audio to auto (the zones override the material-derived ones)"
                        % zones[0]["name"])
    if mode == "off":
        return {}
    import terrain_gen
    out = []
    for f in zones:
        z = f["props"].get("zone")
        if z != "none" and z not in terrain_gen.AUDIO_ZONES:
            raise StepError("audio_zone %s: zone %r: none or one of %s" % (f["name"], z, ", ".join(terrain_gen.AUDIO_ZONES)))
        try:
            poly = detail.zone_polygon(f)
        except detail.DetailError as e:
            raise StepError(str(e).replace("detail_zone", "audio_zone"))
        out.append({"zone": z, "poly": [[round(x, 3), round(zz, 3)] for x, zz in poly]})
    return {"audio": True, **({"audio_zones": out} if out else {})}


def near(b):
    """(layers, notes) for climate/vegetation.vegetationinfo from the layer's vegetation.near_range / near_density / near_layers, or
    None when they are all at vanilla (no file). StepError with the reason for anything the engine cannot take."""
    v = b.layer.get("vegetation") or {}
    spec = {}
    for key, short in (("near_range", "range_scale"), ("near_density", "density_scale")):
        x = v.get(key, 1.0)
        lo, hi = NEAR_SCALE["vegetation." + key]
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not lo <= x <= hi:
            raise StepError("vegetation.%s = %r: a factor %g..%g of vanilla's (1 = vanilla, no file is written)" % (key, x, lo, hi))
        if x != 1:
            spec[short] = float(x)
    per = v.get("near_layers")
    if per:
        if not isinstance(per, dict) or not all(isinstance(c, dict) for c in per.values()):
            raise StepError("vegetation.near_layers = %r: {\"<channel 0-11>\": {\"range\": m, \"density\": x, \"offset_radius\": m}}" % (per,))
        for ch, c in per.items():
            unknown = sorted(set(c) - {"range", "density", "offset_radius"})
            if unknown or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in c.values()):
                raise StepError("vegetation.near_layers[%s] = %r: numbers named range, density, offset_radius (unknown: %s)" % (ch, c, ", ".join(unknown) or "-"))
        spec["layers"] = {str(k): c for k, c in per.items()}
    if not spec:
        return None
    import terrain_gen_vegetation as tv
    try:
        return tv.resolve_near(spec)
    except tv.NearError as e:
        raise StepError("vegetation near layers: %s" % (e.args[0],))


def apply_dials(b):
    """The layer's explicit vegetation.tree_density / small_plants as the layer level of their detail dials (an explicit value wins
    over the layer's/project's preset and is still overridden by a detail zone), as steps/navmesh.py does for its dials."""
    v = b.layer.get("vegetation") or {}
    for key in ("tree_density", "small_plants"):
        if key in v:
            dial = "vegetation." + key
            try:
                x = detail.guard(dial, v[key], "layer vegetation: ")
            except detail.DetailError as e:
                raise StepError(str(e))
            b.detail.layer[dial] = b.detail.base[dial] = x


def plan_vanilla(b, ex, s3spec=None):
    """terrain.base "vanilla": edit the game's own patches (terrain_gen_vanilla.py edit + check). Their own audio zones stay
    (the points move with the ground); terrain.audio / audio_zone do not apply here."""
    cx, cz = b.cell
    if b.t.get("audio", "off") != "off" or b.of("audio_zone"):
        raise StepError("terrain.audio / audio_zone: a vanilla-base layer keeps the game's own audio zones (they move with the "
                        "edited ground); re-zoning vanilla land is not supported yet")
    H, S = heightmap.H(b), heightmap.S(b)
    paint = ex.get("paint") or []
    pf = b.d("terrain", "paint.json")

    def do_edit():
        P = os.path.join(b.stage("terrain"), "terrain", "jc3", "patches")
        if paint:
            wj(pf, paint)
        args = ["--heightmap", H, "--cache", b.d("heightmap", "vanilla_patches"), "--jobs", b.jobs] + (["--paint", pf] if paint else [])
        if ex.get("world"):                   # B1d: terrain.base "world": the patches as the merge view holds them (other projects')
            args += ["--view", ex["world"]["view"]]
        args += ["--sites", S]                # round 4: absolute ground, clearing and paint under the layer's pads / road beds
        if s3spec:                            # S3D: the 3D sculpt baked into the vanilla LOD 9 patches it reaches (sculpt_fill)
            args += ["--sculpt3d", sculpt3d.stage(b)]
        text = b.run("terrain", ["terrain_gen_vanilla.py", "edit", P, cx, cz] + args, log="vanilla_edit")
        if s3spec:                            # a patch the bake could not take keeps the game's ground: said at the patch, never silently
            for m in re.finditer(r"patch_09_(\d+)_(\d+)\.streampatch: [^\n]*WARNING 3D sculpt not baked here, the game's ground stays: ([^\n]*)", text or ""):
                px, pz = int(m.group(1)), int(m.group(2))
                why = re.sub(r"^patch 9_\d+_\d+: ", "", m.group(3).strip())
                x0, z0 = -16384 + 512 * px, -16384 + 512 * pz
                issue(severity="warning", step="terrain", pos=[x0 + 256, z0 + 256],
                      msg="3D sculpt NOT built in the ground patch x %d..%d, z %d..%d (%s): the game keeps its own ground there. Move the "
                          "sculpt at least 60 m away from that patch's edges, or make it smaller, then build again." % (x0, x0 + 512, z0, z0 + 512, why))
            # baked, but the sculpt's steep faces there stretch their textures (a warning at the place, the bake stays)
            for m in re.finditer(r"patch_09_\d+_\d+\.streampatch: [^\n]*WARNING 3D sculpt texels stretch on steep faces at \((-?\d+), (-?\d+)\): ([^;\n]*)", text or ""):
                x, z = int(m.group(1)), int(m.group(2))
                issue(severity="warning", step="terrain", pos=[x, z],
                      msg="3D sculpt textures stretch on the steep faces here (%s). Make the faces less steep, the sculpt smaller, or move it off "
                          "this ground patch." % m.group(3).strip())
        if os.path.isdir(P) and os.listdir(P):
            b.run("terrain", ["terrain_gen_vanilla.py", "check", P] + args,
                  check=lambda t, rc: None if rc == 0 and "edited patches with errors: 0 of" in t else tail(t, 4), log="check")
    spec = {"cell": [cx, cz], "vanilla_edit": {k: v for k, v in ex.items() if k != "paint"},
            "paint": [dict(p, mask=sha1(p["mask"])) for p in paint]}
    if s3spec:
        spec["sculpt3d"] = s3spec
    b.later("terrain", spec, [H, S], ["terrain_gen_vanilla.py"], do_edit)


def paint_spec(b):
    """M1: the layer's paint_layer entities with painted tiles as terrain_paint's spec (None = nothing painted: the generator
    runs as before, byte for byte)."""
    ents = [(f["id"], f["props"]) for f in b.of("paint_layer") if f["layer"] is b.layer]
    srecs = [r for r in (sculpt3d.inspect(b)[0] or []) if r.get("tool") == "stamp" and r.get("fm") and r.get("mats")]      # S3D-X: a stamped mesh's materials paint
    if not ents and not srecs:
        return None
    import terrain_paint
    cells = tuple(heightmap.extent(b).get("cells", [1, 1]))
    for eid, _ in ents:
        err, warn = terrain_paint.check_tiles(os.path.join(b.layer["_dir"], "paint", eid), cells)
        for w in warn:
            print("  terrain: paint %s: warning: %s" % (eid, w), flush=True)
        if err:
            raise StepError("paint layer %s: %s" % (eid, "; ".join(err)))
    try:
        spec = terrain_paint.spec_for(b.layer["_dir"], b.origin, cells, ents) if ents else None
        if srecs:                                                  # the stamped meshes' per-face materials as ordinary paint layers (tools/re/stamp_paint.py)
            import shutil
            import stamp_paint
            sd = b.d("terrain", "stamp_paint")
            shutil.rmtree(os.path.join(sd, "paint"), ignore_errors=True)
            sents = stamp_paint.write_layers(srecs, b.origin, cells, sd)
            sspec = terrain_paint.spec_for(sd, b.origin, cells, sents) if sents else None
            if sspec:
                print("  terrain: %d stamp material layer(s) (%s)" % (len(sspec["layers"]), ", ".join(L["look"] for L in sspec["layers"])), flush=True)
                if spec is None:
                    spec = sspec
                else:
                    spec["layers"] += sspec["layers"]
                    spec["warnings"] = spec.get("warnings", []) + sspec.get("warnings", [])
    except ValueError as e:
        raise StepError("paint layer: %s" % e)
    for w in (spec or {}).get("warnings", []):
        print("  terrain: paint %s" % w, flush=True)
        issue("warning", "terrain", "paint %s" % w)
    return spec


def waters_spec(b):
    """WVEG: the project's lakes and river steps as terrain_waters boxes ([[x0, z0, x1, z1, surface y]]; vegetation under them
    is cleared), or None without water. Bad water entities are the maps step's to report (it fails with the reason)."""
    from . import maps
    import terrain_gen_water
    import terrain_waters
    try:
        w = maps.water(b)
        return terrain_waters.spec_boxes(w) if w else None
    except (StepError, terrain_gen_water.WaterError):
        return None


STEEP_CELLS_MAX = 16          # a layer of more LOD 12 cells (W0a: up to 256) pre-checks only the cells with sculpt tiles
STEEP_CACHE = os.path.join(WS, "build", "builder_check", "steep")
STEEP_GUARD = re.compile(r"patch \d+_\d+_\d+: a quad at \((-?\d+), (-?\d+)\) needs sphere code \d+[^\n]*")


def steep_grids(b):
    """{lod: {(px, pz): grid}} of the uniform grids the layer's passes and detail dials give each patch."""
    out = {}
    for ps in b.t.get("passes", DEFAULT_PASSES):
        for lod in ps["lods"]:
            out[lod] = {tuple(int(v) for v in n.split("_")): v[0] for n, v in patch_values(b, lod).items()}
    return out


def check(b):
    """R3-e pre-check: the 3D sculpt's findings (steps/sculpt3d.py, before anything else: they hold on vanilla land too), then steep ground (_steep_check)."""
    try:
        src = sculpt3d.log_path(b)
        recs = sculpt3d.records(src) if src else []
        s3e, s3w = sculpt3d.findings(b, recs) if recs else ([], [])
    except StepError as e:
        s3e, s3w = [str(e)], []
    errs, warns = _steep_check(b)
    return s3e + errs, s3w + warns


def _steep_check(b):
    """R3-e pre-check (tools/editor/precheck.py OWN, docs/terrain.md "Steep ground"): ground that no terrain mesh can hold, a wall
    too steep for even the split quads of its patch (terrain_steep.scan on the layer's source ground with its sculpt, before the
    pads: the ground the editor shows). Returns ([{"text", "pos"}], []): one error per place, at its world position. The result
    of a cell is cached by its inputs (build/builder_check/steep). A vanilla / world-base layer keeps the game's own mesh: its edit
    is checked by the build (terrain_gen_vanilla refuses a quad it would have to cap)."""
    ex = heightmap.extent(b)
    if ex.get("base") == "vanilla":
        return [], []
    try:
        # the same choice as plan(): a terrain.mesh, a cliff or a 3D sculpt makes LOD 9 adaptive
        adaptive9 = mesh(b) is not None or bool(cliffs(b)) or sculpt3d.inspect(b)[1] is not None
        split9 = not adaptive9 and directions(b) == "vertical"
    except StepError:
        return [], []                                          # (reported by the PURE functions)
    from . import bridges
    import terrain_sculpt
    import terrain_steep
    H = bridges.ground_fn(b)
    grids = steep_grids(b)
    if adaptive9:
        # The adaptive mesher splits every quad whose sphere code would pass 15 itself (its forced splits, jc3_mesher adaptive.rs), so the
        # uniform grid's 21 m quads say nothing about LOD 9 there; the writer's guard (gen_check) stays the backstop. Counting them flagged
        # isla_nicla's 500 m shelf walls as soon as its first 3D sculpt stroke made LOD 9 adaptive, though its build holds them
        # (2026-11-21: 255 adaptive patches written, no sphere refusal). LOD 10-12 stay uniform with their split: checked as before.
        grids.pop(9, None)
    cx, cz = b.cell
    nx, nz = ex.get("cells", [1, 1])
    sdir, _ = heightmap.sculpt(b)
    tiles = terrain_sculpt.tile_files(sdir)
    cells = [(i, j) for j in range(nz) for i in range(nx)]
    if nx * nz > STEEP_CELLS_MAX:
        cells = sorted({(i // 8, j // 8) for i, j in tiles})
    tool = srckey.ast_digest(terrain_steep.__file__) + srckey.ast_digest(os.path.join(RE, "terrain_gen.py")) + srckey.ast_digest(os.path.join(RE, "terrain_sculpt.py"))     # (OP-3: a comment does not redo the scan)
    base = [tool, sha1(b.png), b.hm_range, {k: v for k, v in ex.items() if k != "paint"}, split9]
    spots = []
    for i, j in cells:
        near = sorted("%d_%d:%s" % (ti, tj, sha1(p)) for (ti, tj), p in tiles.items() if 8 * i - 1 <= ti <= 8 * i + 8 and 8 * j - 1 <= tj <= 8 * j + 8)
        g = {lod: {"%d_%d" % k: v for k, v in pg.items() if k[0] >> (12 - lod) == cx + i and k[1] >> (12 - lod) == cz + j} for lod, pg in grids.items()}
        key = hashlib.sha1(json.dumps(base + [i, j, near, g], sort_keys=True).encode()).hexdigest()
        cf = os.path.join(STEEP_CACHE, key + ".json")
        try:
            with open(cf, encoding="utf-8") as f:
                spots += json.load(f)
            continue
        except (OSError, ValueError):
            pass
        found = terrain_steep.scan_cell(H, cx + i, cz + j, grids, split9)
        os.makedirs(STEEP_CACHE, exist_ok=True)
        tmp = "%s.%d.tmp" % (cf, os.getpid())
        wj(tmp, found)
        os.replace(tmp, cf)
        spots += found
    return [{"text": terrain_steep.describe(s), "pos": s["pos"]} for s in terrain_steep.cluster(spots)], []


def gen_check(text, rc, b=None, patch_dir=None):
    """b.run check of a terrain_gen run: a quad the writer refused for its sphere (the ground under the pads / roads, which the
    pre-check does not see) becomes an @issue at its spot; any failure fails the step with the log's tail. A sculpt the writer refuses (quad budget,
    surface guards) is an @issue error at its newest stroke there and fails the step too (sculpt3d.refusal_errors; no old file is kept, 2026-11-22)."""
    if rc == 0:
        return None
    if b is not None and (sculpt3d.other_failures(text) or sculpt3d.surface_refusals(text)):   # RD-11: a patch a road tunnel runs through that the writer refused: a problem at that road
        try:
            sculpt3d.tunnel_issues(text, sculpt3d.inspect(b)[0])
        except (StepError, OSError, ValueError, ImportError):
            pass
    if b is not None and (sculpt3d.refusals(text) or sculpt3d.surface_refusals(text)):
        recs, _spec = sculpt3d.inspect(b)
        said = sculpt3d.refusal_errors(text, recs)   # an error at the strokes of each refused patch; the step fails (nothing is kept)
        if said and not sculpt3d.other_failures(text):
            return said
    for m in STEEP_GUARD.finditer(text):
        issue(severity="error", step="terrain", pos=(float(m.group(1)), float(m.group(2))),
              msg="Wall too steep here for the terrain mesh (%s). Smooth it or lower it with the height brush." % m.group(0))
    return tail(text, 4)


GROWN = re.compile(r"^(patch_(\d+)_(\d+)_(\d+)\.streampatch): .*  ERRORS (\[.*\])  ONLY ITS TREES AND PLANTS$", re.M)      # terrain_gen_check.ONLY_GROWN


def grown_refused(text):
    """{patch file: (lod, px, pz, its errors)} when every patch the checker refused is fine without its baked trees and small plants, else {}."""
    out = {m.group(1): (*(int(v) for v in m.groups()[1:4]), ast.literal_eval(m.group(5))) for m in GROWN.finditer(text)}
    n = re.search(r"^files with errors: (\d+) of", text, re.M)
    return out if n and int(n.group(1)) == len(out) else {}


def without_grown(gargs, lod, only, report):
    """The arguments of a terrain_gen run `gargs` again for the patches `only` ("XX_ZZ") of one LOD, without their baked trees and small plants."""
    a = list(gargs)
    a[a.index("--lods") + 1], a[a.index("--report") + 1] = str(lod), report
    if "--only" in a:
        a[a.index("--only") + 1] = ",".join(only)
    else:
        a += ["--only", ",".join(only)]
    return a + ["--no-trees"]


def left_out(lod, px, pz, errors):
    """The warning for a patch that goes without its trees and small plants: at the place the checker names, else in the patch's middle."""
    import worldlayout
    size = 128 << (lod - 7)
    ox, oz = worldlayout.patch_origin(px, pz, size)
    at = re.search(r" at \((-?\d+), (-?\d+)\)", " ".join(errors))
    issue(severity="warning", step="terrain", pos=(float(at.group(1)), float(at.group(2))) if at else (ox + size / 2, oz + size / 2),
          msg="The %s in this %d x %d m square were left out, because one of them cannot stand here (%s). The painted ground and everything else are in "
              "the game. Paint something without trees at this spot to get the others back." % ("small plants" if lod == 9 else "distant trees", size, size, "; ".join(errors)))


def plan(b):
    cx, cz = b.cell
    ex = heightmap.extent(b)
    dirs, cl = directions(b), cliffs(b)
    s3recs, s3spec = sculpt3d.inspect(b)                                  # S3D: a 3D sculpt (none on a vanilla-base layer: not baked yet, a warning)
    if ex.get("base") == "vanilla":
        if cl:
            raise StepError("cliff %s: cliffs fold generated terrain; a vanilla / world-base layer keeps the game's own mesh" % cl[0]["name"])
        if dirs != "vertical":
            print("  terrain: terrain.directions applies to generated terrain; vanilla land keeps its own directions", flush=True)
        return plan_vanilla(b, ex, s3spec)
    st, far_forest = style(b), (b.layer.get("vegetation") or {}).get("far_forest", True)      # validates the layer's values first
    apply_dials(b)
    H, S = heightmap.H(b), heightmap.S(b)
    passes = b.t.get("passes", DEFAULT_PASSES)
    todo_runs = runs(b, passes)
    me = mesh(b)
    if cl and not me:                                                    # T6c: folds are meshed with the adaptive mesher
        if b.t.get("mesh") == "uniform":
            raise StepError("cliff %s: needs terrain.mesh adaptive (folds are meshed with 4 m quads); the layer says uniform"
                            % cl[0]["name"])
        me = {"mode": "adaptive", "budget": b.t.get("mesh_budget", MESH_BUDGET[2])}
        print("  terrain: %d cliff(s): LOD 9 uses the adaptive mesh" % len(cl), flush=True)
    if s3spec and not me:                                                # S3D: the sculpt is meshed next to the adaptive mesher's 4 m quads
        if b.t.get("mesh") == "uniform":
            raise StepError("3D sculpt: the near terrain needs the adaptive mesh (terrain.mesh adaptive) to hold a sculpt; this layer asks for uniform. "
                            "Set Mesh to adaptive, or clear the 3D sculpt.")
        me = {"mode": "adaptive", "budget": b.t.get("mesh_budget", MESH_BUDGET[2])}
        print("  terrain: 3D sculpt (%d strokes): LOD 9 uses the adaptive mesh" % s3spec["strokes"], flush=True)
    if cl:
        msg = ("%d cliff(s): the AI navmesh, horizon shadows and PDA map follow the baked heightmap, not the overhang (NPCs do not "
               "walk on the overhang's top; its shade on the ground under it is missing)" % len(cl))
        print("  terrain: " + msg, flush=True)
        issue(severity="warning", step="terrain", entity=cl[0]["name"], pos=cl[0]["points"][0], msg=msg)
    if (me or dirs != "vertical") and any(near_ and 9 in lods for lods, _, near_, _, _, _ in todo_runs):
        msg = "adaptive mesh: the fine split near roads is off (the adaptive mesh makes its own small quads)"
        print("  terrain: " + msg, flush=True)
        if any(ps.get("fine") for ps in b.t.get("passes") or []):          # the layer asked for it itself: say so on the map
            issue(severity="warning", step="terrain", msg="terrain.passes fine is ignored: " + msg)
    st = {k: x for k, x in st.items() if k not in ("tree_density", "small_plants")}      # per run below: the dials decide
    nr = near(b)
    if nr:
        for n in nr[1]:
            print("  terrain: " + n, flush=True)
    ps = paint_spec(b)
    if ps and not far_forest:                                            # no far forest by the rule; a painted one still shows
        import terrain_paint
        if terrain_paint.has_canopy(ps["layers"]):
            st["canopy"], far_forest = "painted", True
    pf = b.d("terrain", "paint_layers.json")
    wb = waters_spec(b)
    wf = b.d("terrain", "waters.json")
    cf = b.d("terrain", "cliffs.json")
    s3f = b.d("terrain", "sculpt3d.jsonl")

    def do_terrain():
        # Per-patch cache (work/terrain/cache, survives the step's stage wipe): a patch is regenerated only when the heightmap
        # pixels / sites near it, its options or the generator's code changed (terrain_gen.patch_key). Checked patches get a ".ok" marker
        # holding the checker's code digest (cachekeys.checker_digest), so the check re-runs only on new patches; and bytes the checker has
        # passed on the same inputs are not checked again under another key (cachekeys.Checked): a generator edit that gives the same
        # bytes costs no check (docs/sync-speed.md "Cache keys"). A long list is checked with --sample and its markers say so (cachekeys.SAMPLED): JC3_CHECK=full checks those again.
        P = os.path.join(b.stage("terrain"), "terrain", "jc3", "patches")
        cache = b.d("terrain", "cache")
        chk = cachekeys.checker_digest()
        trust_sampled = not cachekeys.full_check()
        todo, made = [], {}                                      # made: patch file -> the arguments of the run that made it
        sf = b.d("terrain", "style.json")
        wj(sf, st)
        if ps:
            wj(pf, ps)
        if wb:
            wj(wf, {"boxes": wb})
        if cl:
            check_cliffs(H, cl, (cx, cz))
            wj(cf, {"cliffs": cl})
        if s3spec:
            sculpt3d.stage(b)
        ck = cachekeys.Checked(cache)
        for i, (lods, grid, near_, only, extra, veg) in enumerate(todo_runs):
            rp = b.d("terrain", "gen_%d.json" % i)
            rst = dict(st)                                       # this run's style: the layer's + its dial values (defaults = absent)
            if veg[0] != 1.0:
                rst["tree_density"] = float(veg[0])
            if veg[1] > 0:
                rst["small_plants"] = float(veg[1])
            rf = sf
            if rst != st:
                rf = b.d("terrain", "style_%d.json" % i)
                wj(rf, rst)
            # fine: LOD 9 cells near material edges split 2 x 2 (smaller quads, same texel spacing: docs/terrain.md "Finer quads
            # under roads"): grid 2 x the pass grid, near roads | corridors, reach m, 9-texel tiles
            fine = ["--fine-grid", 2 * grid, "--fine-near", near_, "--fine-reach", extra.get("reach", 8),
                    "--fine-tile", extra.get("tile", 9)] if near_ and 9 in lods and not me and dirs == "vertical" else []
            if me and 9 in lods:                                 # T6a: LOD 9 from the quadtree mesher (terrain_mesh_adaptive.py)
                fine = ["--mesh", "adaptive", "--mesh-budget", me["budget"]]
            if dirs != "vertical" and 9 in lods:                 # T6b: sloped displacement directions
                fine += ["--directions", dirs]
            if cl:                                               # T6c: folds (every LOD: the far ones see the column top)
                fine += ["--cliffs", cf]
            if s3spec:                                           # S3D: the 3D sculpt (every LOD: the far ones see the column top)
                fine += ["--sculpt3d", s3f]
            gargs = ["terrain_gen.py", P, cx, cz, "--lods", ",".join(str(l) for l in lods), "--grid", grid,
                     "--heightmap", H, "--sites", S, "--jobs", b.jobs, "--cache", cache, "--report", rp] + fine +                 (["--style", rf] if rst else []) + ([] if far_forest else ["--no-forest"]) + (["--paint", pf] if ps else []) +                 (["--waters", wf] if wb else []) + (["--only", ",".join(only)] if only else [])
            wj(b.d("terrain", "gen_%d.args.json" % i), [str(v) for v in gargs[1:]])     # LT-5: the live ground worker re-runs a pass's math
            b.run("terrain", gargs, check=lambda t, rc: gen_check(t, rc, b, P), log="gen_%d" % i)
            for name, r in json.load(open(rp)).items():
                made[name] = gargs
                if not (r["hit"] and r["cache"] and ck.marked(r["cache"], chk, sampled=trust_sampled)):
                    todo.append((os.path.join(P, name), r["cache"]))
        if nr:
            import terrain_gen_vegetation as tv
            vd = os.path.join(b.stage("terrain"), "climate")
            os.makedirs(vd, exist_ok=True)
            with open(tv.VEG_INFO, "rb") as f, open(os.path.join(vd, "vegetation.vegetationinfo"), "wb") as g:
                g.write(tv.patch(f.read(), nr[0]))
        text = "files with errors: 0 of 0 (all patches checked before)"
        if todo:                                                  # not marked: but the same bytes may have passed the same checker on the same inputs under another key
            known = ck.passed([e for _, e in todo if e], chk, sampled=trust_sampled)
            if any(known.values()):
                print("  terrain: %d of %d patches to check were checked before under another key (same bytes, same inputs, same checker)" % (sum(known.values()), len(todo)), flush=True)
            todo = [(p, e) for p, e in todo if not (e and known.get(e))]
        sampled = cachekeys.check_sampled(len(todo))

        def check(paths, log, spare=False):
            """Runs the checker on `paths`. spare: patches refused for their trees and small plants alone do not stop the build (grown_refused)."""
            lst = b.d("terrain", log + "_list.txt")         # the patch list in a file: a 2 x 2-cell island's paths overflow the command line
            with open(lst, "w", encoding="utf-8", newline="\n") as f:
                f.write("".join(p + "\n" for p in paths))
            return b.run("terrain", ["terrain_gen_check.py", "--list", lst, "--cell", cx, cz, "--heightmap", H,
                         "--jobs", b.jobs, "--sites", S] + (["--style", sf] if st else []) + (["--paint", pf] if ps else []) +
                         (["--waters", wf] if wb else []) + (["--cliffs", cf] if cl else []) + (["--sculpt3d", s3f] if s3spec else []) + (["--sample"] if sampled else []),
                         check=lambda t, rc: None if rc == 0 and "files with errors: 0 of" in t or spare and grown_refused(t) else tail(t, 3),
                         log=log)

        if todo:
            bare = grown_refused(check([p for p, _ in todo], "check", spare=True))
            if bare:                                             # paint never stops a build (user, 2026-12-29): these patches go without what grows, with a warning there
                for k, gargs in enumerate({id(made[n]): made[n] for n in bare}.values()):
                    for lod in sorted({v[0] for n, v in bare.items() if made[n] is gargs}):
                        again = without_grown(gargs, lod, ["%02d_%02d" % v[1:3] for n, v in bare.items() if made[n] is gargs and v[0] == lod], b.d("terrain", "bare.json"))
                        b.run("terrain", again, check=lambda t, rc: gen_check(t, rc, b, P), log="gen_bare_%d_%d" % (k, lod))
                check([os.path.join(P, n) for n in bare], "check_bare")
                for n, v in sorted(bare.items()):
                    left_out(*v)
                todo = [(p, e) for p, e in todo if os.path.basename(p) not in bare]      # (their entries with trees stay unchecked)
        ck.add([e for _, e in todo if e], chk + cachekeys.SAMPLED if sampled else chk)
        ck.save()
    spec = {"cell": [cx, cz], "runs": [[lods, grid, near_, only, extra] + ([list(veg)] if veg != (1.0, 0.0) else [])
                                       for lods, grid, near_, only, extra, veg in todo_runs]}
    if ex:
        spec["extent"] = ex
    if me:                       # T6a (absent = the uniform grid, today's spec)
        spec["mesh"] = me
    if dirs != "vertical":       # T6b (absent = vertical, today's spec)
        spec["directions"] = dirs
    if cl:                       # T6c cliffs (absent = none)
        spec["cliffs"] = cl
    if s3spec:                   # S3D: the 3D sculpt's log (absent = none, today's spec)
        spec["sculpt3d"] = s3spec
    if st:
        spec["style"] = st
    if cachekeys.full_check():   # absent = the check as usual, today's spec
        spec["check"] = "full"
    if nr:
        spec["near"] = nr[0]
    if not far_forest:
        spec["far_forest"] = False
    if ps:                       # M1: painted looks + their tile hashes (absent = today's spec)
        spec["paint"] = [{k: v for k, v in L.items() if k != "tiles"} for L in ps["layers"]]
    if wb:                       # WVEG: water boxes clear the vegetation under them (absent = today's spec)
        spec["waters"] = wb
    cin, ctools = climate_inputs(st)
    import terrain_gen as _tg
    import terrain_physics as _tp
    vanilla = [os.path.join(_tg.TEMPLATE_DIR, t + ".streampatch") for t in _tg.TEMPLATES.values()] + [_tg.HEIGHTFIELD, _tg.VEG_INFO, _tp.PACK_TEMPLATE] + ([_tg._PROJ_JSON] if os.path.exists(_tg._PROJ_JSON) else [])
    b.later("terrain", spec, [H, S, MATERIALS_JSON, PLANTS_JSON] + vanilla + cin, ["terrain_gen.py", "terrain_gen_check.py"] + (["terrain_gen_vegetation.py"] if nr else []) + ctools, do_terrain,
            cut=cachekeys.cuts())
