"""Step maps: global maps (horizon, water, heightfield) from the live vanilla bases + this cell (terrain_gen_maps.py).
Runs concurrently (leaf).

Layer `shadows` {terrain, bias} (T1, R9_terrain E1): `terrain` false leaves the 32 horizon maps out (the island casts no terrain sun
shadow; the game keeps its own maps), `bias` is the metres subtracted from the shadow height (default 8, vanilla's).

Extent (T2): the maps of a layer over several cells are baked in one run over all of them (so two cells of one island never
overwrite each other's horizon border, the bug of two single-cell islands side by side); a vanilla-land edit rewrites only the
blocks, pixels and heightfield nodes its changed ground reaches (terrain_gen_maps.py).

Occluders (T7a): layer `terrain.occluders` off (default; no file) / auto (boxes under the island's mountains, terrain_occluders.py)
and the `terrain_occluder` entities' boxes become `terrain/jc3/terrain.occludersc` (vanilla's list + ours; a game restart reads it).

World maps (B2a): on a layout whose maps square is not vanilla's (Europe: worldlayout.maps_box = the whole world) terrain_gen_maps.py hands the
bake to terrain_gen_maps_world.py: no vanilla base, every map over the whole world in the formats the DLL's world_size keys read (water_mod
2048^2, the two 1,024^2 ocean maps, a 32 km cull mask window, a 512^2 global heightfield, 32 horizon maps of 4096^2). It writes
<state>/world_maps.json; the step prints the cull window (the DLL keys ocean_mask_x / ocean_mask_z that go with it).

Water (T3): `water_area` entities set the ocean's wave strength / shore swell in their outline (terrain_gen_maps.py --areas, anywhere
on the map); `water_box` and `river` entities become CWaterBox objects in the project's global water location
(terrain_gen_water.py: <location>.bl + .toc + one index row), checked against the baked ground. Both live in this step because
they are global water data like the maps (a separate `water` step would need a registry entry in steps/__init__.py)."""

import json
import os

import detail

from .context import StepError, issue, jp, wj
from . import heightmap

NAME = "maps"
BIAS = 8.0
BIAS_RANGE = (0.0, 32.0)


def shadows(b):
    """(terrain shadows on, bias m) of the layer, guarded."""
    s = b.layer.get("shadows") or {}
    on, bias = s.get("terrain", True), s.get("bias", BIAS)
    if not isinstance(on, bool):
        raise StepError("shadows.terrain = %r: true or false" % (on,))
    if isinstance(bias, bool) or not isinstance(bias, (int, float)) or not BIAS_RANGE[0] <= bias:
        raise StepError("shadows.bias = %r: metres %g..%g (vanilla stores the shadow height minus 8 m; 0 darkens the island's own "
                        "pixels at noon through BC4 quantisation)" % (bias, *BIAS_RANGE))
    return on, float(bias)


def areas(b):
    """[{name, poly, waves, swell, blend}] of the water_area entities (world X/Z), guarded."""
    out = []
    for f in b.of("water_area"):
        p = f["props"]
        try:
            poly = detail.zone_polygon(f)
        except detail.DetailError as e:
            raise StepError(str(e).replace("detail_zone", "water_area"))
        a = {"name": f["name"], "poly": [[jp.num(x), jp.num(z)] for x, z in poly], "blend": float(p.get("blend", 0))}
        for k in ("waves", "swell"):
            if k in p:
                v = p[k]
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                    raise StepError("water_area %s: %s = %r: a share 0..1 of the ocean map's maximum (1 = open ocean)" % (f["name"], k, v))
                a[k] = float(v)
        if "waves" not in a and "swell" not in a:
            raise StepError("water_area %s: set waves and / or swell (0..1)" % f["name"])
        if not 0 <= a["blend"]:
            raise StepError("water_area %s: blend %r: 0..4096 m" % (f["name"], p.get("blend")))
        out.append(a)
    return out


def water(b):
    """Spec for terrain_gen_water.py (lakes, ponds, rivers) or None without water_box / river entities."""
    boxes, rivers = [], []
    for f in b.of("water_box", "river"):
        w, p = f["world"], f["props"]
        if w.tilted:
            raise StepError("%s %s: tilt / roll: water is level (the engine's water boxes are axis-aligned)" % (f["kind"], f["name"]))
        yaw = w.yaw % 360
        if f["kind"] == "water_box":
            if min(abs(yaw - k) for k in (0, 90, 180, 270, 360)) > 1e-6:
                raise StepError("water_box %s: yaw %g: the engine keeps water boxes axis-aligned (CWaterBox::SetTransform uses "
                                "only the row lengths), so only 0 / 90 / 180 / 270 are possible" % (f["name"], w.yaw))
            sx, sz = (float(v) for v in p.get("size", [100, 100]))
            if round(yaw) % 180 == 90:
                sx, sz = sz, sx
            boxes.append({"name": b.names.qualify(f["name"]), "id_tag": b.names.tag(f["entity"], "water"),
                          "center": [jp.num(v) for v in w.pos], "size": [sx, sz], "depth": float(p.get("depth", 20))})
        else:
            pts = p.get("points") or []
            rivers.append({"name": b.names.qualify(f["name"]), "id_tag": b.names.tag(f["entity"], "water"),
                           "points": [[jp.num(v) for v in w.point(q)] for q in pts], "width": float(p.get("width", 20)),
                           "depth": float(p.get("depth", 8))})
    if not boxes and not rivers:
        return None
    return {"location": b.names.global_location("global/jc3mod_water"), "index": b.index, "boxes": boxes, "rivers": rivers}


def occluders(b):
    """(mode, margin, [hand box {name, centre, half, id}]) of the layer's terrain occluders, guarded; mode off and no
    terrain_occluder entity = no file. Hand boxes are written whatever the mode (placing one is the request)."""
    mode = b.t.get("occluders", "off")
    margin = b.t.get("occluders_margin", 16.0)
    if mode not in ("off", "auto"):
        raise StepError("terrain.occluders = %r: off or auto" % (mode,))
    import terrain_occluders as to
    try:
        margin = to.check_margin(margin)
    except to.OccluderError as e:
        raise StepError(str(e))
    hand = []
    for f in b.of("terrain_occluder"):
        w, p = f["world"], f["props"]
        if w.tilted:
            raise StepError("terrain_occluder %s: tilt / roll: the engine's landscape occluders are axis-aligned here" % f["name"])
        yaw = w.yaw % 360
        if min(abs(yaw - k) for k in (0, 90, 180, 270, 360)) > 1e-6:
            raise StepError("terrain_occluder %s: yaw %g: only 0 / 90 / 180 / 270 (the boxes of terrain.occludersc are "
                            "axis-aligned in vanilla)" % (f["name"], w.yaw))
        hx, hy, hz = (float(v) for v in p.get("half_extents", [128, 256, 128]))
        if round(yaw) % 180 == 90:
            hx, hz = hz, hx
        hand.append({"name": f["name"], "id": f["id"], "centre": [jp.num(v) for v in w.pos], "half": [hx, hy, hz]})
    if mode == "auto" and b.t.get("base", "seabed") != "seabed":
        raise StepError("terrain.occluders auto: only on a seabed-base layer (vanilla land already has the game's own boxes; "
                        "place terrain_occluder entities by hand there)")
    return mode, margin, hand


def plan(b):
    cx, cz = b.cell
    H = heightmap.H(b)
    on, bias = shadows(b)
    spec = {"cell": [cx, cz]}
    ex = {k: v for k, v in heightmap.extent(b).items() if k != "paint"}
    if ex:
        spec["extent"] = ex
    if not on:
        spec["horizon"] = False
    elif bias != BIAS:
        spec["bias"] = bias
    extra = (["--bias", bias] if on and bias != BIAS else []) + ([] if on else ["--no-horizon"])
    ar, wa = areas(b), water(b)
    om, omargin, ohand = occluders(b)
    oc = om == "auto" or bool(ohand)
    if ar:
        spec["areas"] = ar
        extra += ["--areas", b.d("maps", "areas.json")]
    if wa:
        spec["water"] = wa
        import terrain_gen_water
        try:
            terrain_gen_water.all_boxes(wa)                  # guards now, with the reason, before anything runs
        except terrain_gen_water.WaterError as e:
            raise StepError(e.args[0])

    if oc:
        spec["occluders"] = {"mode": om, "margin": omargin, "hand": [{k: v for k, v in o.items() if k != "id"} for o in ohand]}

    def do_maps():
        if ar:
            wj(b.d("maps", "areas.json"), ar)
        elif os.path.exists(b.d("maps", "areas.json")):
            os.remove(b.d("maps", "areas.json"))                 # (the live wave maps read it: lt_maps.py)
        wm = os.path.join(b.d("maps", "state"), "world_maps.json")
        if os.path.exists(wm):
            os.remove(wm)                                          # (only what this run writes is reported)
        b.run("maps", ["terrain_gen_maps.py", b.stage("maps"), cx, cz, "--heightmap", H, "--jobs", b.jobs,
                       "--state", b.d("maps", "state")] + extra)     # state = last bake: only changed horizon blocks redone
        if os.path.exists(wm):                                     # B2a: a generated world's maps (terrain_gen_maps_world.py)
            side = json.load(open(wm, encoding="utf-8"))
            print("  maps: world maps over %d m from (%d, %d): cull mask window ocean_mask_x=%g ocean_mask_z=%g (jc3mod.ini [world_size]); "
                  "%d heightfield edge nodes forced to sea" % (side["plan"]["size"], side["plan"]["origin"][0], side["plan"]["origin"][1],
                                                              side.get("ocean_mask_x", 0), side.get("ocean_mask_z", 0),
                                                              side.get("heightfield_edge_land_nodes", 0)), flush=True)
        if wa:
            wj(b.d("maps", "water.json"), wa)
            text = b.run("maps", ["terrain_gen_water.py", "boxes", b.d("maps", "water.json"), b.stage("maps"), "--heightmap", H,
                                  "--cell", "%d,%d" % (cx, cz)], log="water_boxes",
                         check=lambda t, rc: None if rc == 0 and "WATER OK" in t else "\n".join(
                             l for l in t.splitlines() if "ERROR" in l) or "terrain_gen_water.py exit %d" % rc)
            for l in text.splitlines():
                if l.startswith("warning:"):
                    print("  maps: " + l, flush=True)
        if oc:
            wj(b.d("maps", "occluders.json"), [{k: v for k, v in o.items() if k != "id"} for o in ohand])
            b.run("maps", ["terrain_occluders.py", "build", b.stage("maps"), "--heightmap", H, "--cell", "%d,%d" % (cx, cz), "--mode", om,
                           "--margin", omargin, "--boxes", b.d("maps", "occluders.json"), "--report", b.d("maps", "occluders_report.json")],
                  log="occluders")
            rep = json.load(open(b.d("maps", "occluders_report.json"), encoding="utf-8"))
            by = {o["name"]: o["id"] for o in ohand}
            for p in rep["problems"]:
                print("  maps: warning: " + p["msg"], flush=True)
                issue(severity=p["severity"], step=NAME, msg=p["msg"], entity=by.get(p["name"]), pos=p["pos"])
            print("  maps: terrain occluders (%s): %d auto + %d hand box(es) added to vanilla's %d" % (om, rep["auto"], rep["hand"],
                                                                                                         rep["vanilla"]), flush=True)
    b.later("maps", spec, [H], ["terrain_gen_maps.py", "terrain_gen_maps_world.py"] + (["terrain_gen_water.py"] if wa else [])
            + (["terrain_occluders.py"] if oc else []), do_maps)
