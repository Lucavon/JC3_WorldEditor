"""Step tracks: every rail, road and sea lane (r6_track.py build / r6_build.py: lists, any number of each) + CHECK OK. Also writes
work/avoid.json (every placed thing's world x, z) for path design (r6_track.py path/show --avoid)."""
import json
import os

import numpy as np

import r6_track
from . import context
from .context import StepError, jp, propfile, tail, wj
from . import heightmap

CLASSES = os.path.normpath(r6_track.CLASSES_JSON)           # preset / size table: an input of the step

NAME = "tracks"

# road props the writer reads as they are (r6_build.build_roads); absent = the writer's default
ROAD_PROPS = ("preset", "authority_only", "no_traffic", "no_spawn", "no_large_vehicles", "traffic_scalar", "speed_limit",
              "sort_bias", "width_scale", "width_scales", "banking", "bankings", "wear_seed", "decoration_set",
              "decoration_seed")


def road_note(name, cv, p):
    """Say when the terrain strip (half_width) and the mesh the preset renders (size width / 2 x width_scale) disagree: a
    narrower strip leaves the mesh hanging over unlevelled ground, a wider one is a wide bed under a thin road."""
    rendered = r6_track.rendered_half_width(dict(cv, **{k: p[k] for k in ("preset", "width_scale", "width_scales") if k in p}))
    if "half_width" in p and abs(rendered - p["half_width"]) > 0.5:
        msg = "road %s: half_width %g m, but preset %r renders a half width of %g m" % (
            name, p["half_width"], p.get("preset", "Asphalt 2 Lanes"), rendered)
        print("  tracks: note: " + msg)
        context.issue("warning", NAME, msg, entity=name)


def failed(msg, entity, pos=None):
    """A StepError for an entity's problem, with its C1 `@issue` line (map pin) printed first."""
    context.issue("error", NAME, msg, entity=entity, pos=pos)
    return StepError(msg)


# sea-lane props the writer reads as they are (r6_build.build_sea_lanes); absent = the writer's default
SEA_PROPS = ("size", "traffic", "authority_only", "no_traffic", "no_spawn", "no_large_vehicles", "traffic_scalar", "speed_limit")
SEA_SAMPLE = 20.0              # m between the water-depth samples along a lane


def sea_curves(b):
    """[(entity, curve spec)] of the sea_lane entities (world points; no terrain corridor, so not in heightmap.curves)."""
    num = jp.num
    out = []
    for f in b.of("sea_lane"):
        p = f["props"]
        if f["world"].tilted:
            raise failed("sea_lane %s: tilted frame (tilt/roll); curve points carry world heights" % f["name"], f["name"])
        cv = {"kind": "sea_lane", "name": f["name"], "points": [[num(v) for v in f["world"].point(q)] for q in p["points"]],
              "segments": p["segments"]}
        cv.update({k: p[k] for k in ("closed", "junctions") if k in p})
        out.append((f, cv))
    return out


def sea_depth_check(b, f, cv):
    """Where the island's heightmap covers the lane, its sea floor must be `min_depth` m under sea level (the lane crosses no
    land or shallows). Points outside the cell are not checked (vanilla / other projects' water)."""
    nets, _ = r6_track.resolve([dict(cv, junctions=[])], "sea_lane")       # the lane's own centre line (junction snaps move 10 m)
    D = r6_track.curve_dense(cv, SEA_SAMPLE, nets[0])
    hm = r6_track.HM(heightmap.H(b), r6_track.cell_origin({"--cell": "%d,%d" % b.cell}))
    inside = hm.contains(D[:, 0], D[:, 2])
    if not inside.any():
        return
    floor = hm(D[inside, 0], D[inside, 2]) - r6_track.SEA            # metres above sea level (negative = under water)
    need = float(f["props"].get("min_depth", 3.0))
    bad = floor > -need
    if bad.any():
        i = int(np.nonzero(bad)[0][0])
        x, z = D[inside][i, 0], D[inside][i, 2]
        raise failed("sea_lane %s: %d of %d samples inside the island cell have less than %g m of water (first at x %.0f z "
                     "%.0f: terrain %.1f m above sea level): move the lane out to sea (min_depth)" % (
                         f["name"], int(bad.sum()), len(floor), need, x, z, float(floor[i])), f["name"], (x, z))


def ai_spec(b):
    """R4: the traffic zone / road obstacle / patrol path / air spline entities as the writer's spec lists (ai_objects.py);
    {} without any. Positions are world coordinates (zones and obstacles at the entity, paths and splines by their points)."""
    num = jp.num
    spec = {}

    def pos(f):
        return [num(v) for v in f["world"].pos]
    for kind, key, fields in (
            ("traffic_zone", "zones", ("type", "radius", "height", "no_traffic", "no_spawn", "traffic_scalar", "enabled_from_start")),
            ("road_obstacle", "obstacles", ("type", "radius", "faction", "enabled_from_start")),
            ("patrol_path", "patrols", ("width", "max_occupants", "civilian", "stop_at_points")),
            ("air_spline", "air", ("altitude_type", "authority_only"))):
        for f in b.of(kind):
            p = f["props"]
            r = {"name": b.names.qualify(f["name"]), "tag": b.names.tag(f, kind), "entity": f["name"]}
            if kind in ("traffic_zone", "road_obstacle"):
                r["pos"] = pos(f)
            else:
                if f["world"].tilted:
                    raise failed("%s %s: tilted frame (tilt/roll); points carry world heights" % (kind, f["name"]), f["name"])
                r["points"] = [[num(v) for v in f["world"].point(q)] for q in p["points"]]
            r.update({k: p[k] for k in fields if k in p})
            spec.setdefault(key, []).append(r)
    if any(k in spec for k in ("zones", "obstacles", "patrols")):
        spec["ai_location"] = {"location": b.folder + b.loc.get("ai", "island_ai"), "index": b.index, "index_from": b.index_base}
    if "air" in spec:
        spec["air_location"] = {"location": b.names.global_location("global/jc3mod_air_traffic"), "index": b.index,
                                "index_from": b.index_base}
    return spec


def rail_problem(name, props):
    """The message of a rail the build refuses (also run by tools/editor/road_check.py for the editor), or None."""
    if props.get("junctions") or props.get("closed", True) is False:
        return ("rail %s: rails are closed loops without junctions (trains run looping routes; open "
                "rails / branches are not traced, docs/roads.md §3a)" % name)
    return None


def junction_issues(report):
    """R5a: an `@issue` line per junction that got no model although it could have one (or asked for one): from the network
    report r6_build writes next to the spec (the writer runs as a child process). Returns the number of issues."""
    n = 0
    for j in report.get("junction_objects") or []:
        if j.get("issue"):
            sev, msg = j["issue"]
            print("  tracks: %s: %s" % (sev, msg), flush=True)
            context.issue(sev, NAME, msg, entity=(j.get("roads") or [None])[0], pos=(j["pos"][0], j["pos"][2]))
            n += 1
    return n


NODE_CLEAR = 3.0               # m: an obstacle this close to a graph node of a road is never taken up by the road (R4b)


def obstacle_warnings(spec, roads):
    """Warn about road obstacles on or next to a graph node (a road's end / junction / piece boundary): the traffic manager
    puts an obstacle on the road only where its spline parameter T is inside (0, 1) of ONE edge (CAITrafficManager::
    SRoadData::Update, 0x14067e5c0), and a point at a node is T = 0 / 1 of its edges, so it stays 'pending' for ever and
    cars ignore it (seen in-game 2026-10-21: the stop obstacle on the islet road's piece boundary). Returns the messages."""
    return [m for m, _, _ in obstacle_issues(spec, roads)]


def obstacle_issues(spec, roads):
    """obstacle_warnings with the obstacle entity and its (x, z): [(message, entity, pos)]."""
    obs = spec.get("obstacles") or []
    if not obs or not roads:
        return []
    nets, _ = r6_track.resolve([cv for _, cv, _ in roads])
    nodes = []
    for (f, cv, _), net in zip(roads, nets):
        for spl, _idx, ca, cb in r6_track.net_segments(cv, net):
            nodes += [(np.asarray(spl[1], float), f["name"]), (np.asarray(spl[-2], float), f["name"])]
    out = []
    for o in obs:
        p = np.asarray(o["pos"], float)
        d, name = min(((float(np.hypot(*(p - q)[[0, 2]])), n) for q, n in nodes), default=(1e9, ""))
        if d < NODE_CLEAR:
            out.append(("road obstacle %s is %.1f m from a graph node of road %s: the road ignores it there (T = 0 / 1); "
                        "move it at least %g m along the road" % (o["entity"], d, name, NODE_CLEAR), o["entity"], (p[0], p[2])))
    return out


def road_cfg(b, f, cv, cp):
    """The builder's spec of one road (r6_build.build_roads "roads"): flat entity f, its curve cv in the file cp. The live road worker makes a new
    road's objects from the same spec (tools/re/lt_live.py)."""
    p = f["props"]
    r = {"curve": cp, "name": b.names.qualify(f["name"]), "tag": b.names.tag(f, "road", legacy=f["name"] + " road"),
         "traffic": p.get("traffic", "all"), "direction": p.get("direction", "both")}
    r.update({k: p[k] for k in ROAD_PROPS if k in p})
    if cv.get("structures"):                 # B1 / C4: laid on a bridge deck (heightmap.curves): its per-point scales
        r.pop("width_scale", None)
        if cv.get("width_scales"):
            r["width_scales"] = cv["width_scales"]
        if cv.get("opacities"):          # B1 round 4: the deck stretch is not drawn
            r["opacities"] = cv["opacities"]
    # network (R2): open polyline and junctions; junction targets name entities ("road") of this build
    r["entity"] = f["name"]
    # `closed` from the entity; `junctions` come with the curve file (heightmap.curves), where `r6_track follow`
    # remapped their point indices to the densified points of terrain-following roads (BUGFIX-A: passing the
    # entity's control-point indices here made the editor's snapped junctions fail on follow roads)
    if "closed" in p:
        r["closed"] = p["closed"]
    if b.names.legacy:                       # hm_island's installed build keeps the template's per-point arrays
        r["legacy_arrays"] = True
    return r


def road_location(b, index_from=None):
    """The spec's "road_location": the location of the layer's roads."""
    loc = {"location": b.folder + b.loc.get("roads", "island_roads"), "index": b.index, "index_from": index_from}
    if not context.worldlayout.is_vanilla():           # a bigger world: one road location per LOD 12 cell (r6_build.cell_location)
        loc["split"] = "cell"
    return loc


def plan(b):
    num = jp.num
    wj(os.path.join(b.work, "avoid.json"), [{"name": f["name"], "x": num(f["world"].pos[0]), "z": num(f["world"].pos[2])}
                                            for f in b.of("building", "prop", "static")])
    curves = heightmap.curves(b)
    rails = [c for c in curves if c[0]["kind"] == "rail"]
    roads = [c for c in curves if c[0]["kind"] == "road"]
    lanes = sea_curves(b)
    for f, cv in lanes:
        sea_depth_check(b, f, cv)
    ai = bool(b.of("traffic_zone", "road_obstacle", "patrol_path", "air_spline"))
    if curves or lanes or ai:
        tspec = {}
        if rails:
            tspec["rails"] = []
            for f, _, cp in rails:
                bad = rail_problem(f["name"], f["props"])
                if bad:
                    raise failed(bad, f["name"])
                r = {"curve": cp, "name": b.names.qualify(f["name"]), "tag": b.names.tag(f, "track", legacy=f["name"] + " track"),
                     "trains": f["props"].get("trains", 3),
                     "no_events": bool(f["props"].get("no_events"))}
                if f["props"].get("spawn_tags"):
                    r["spawn_tags"] = f["props"]["spawn_tags"]
                if f["props"].get("routes"):
                    r["routes"] = f["props"]["routes"]
                tspec["rails"].append(r)
        if roads or lanes or ai:
            if not b.index_base:                                   # no clones: the road appends to an empty index
                b.index_base = b.d("index_base")
                os.makedirs(os.path.join(b.index_base, os.path.dirname(b.index)), exist_ok=True)
                with open(os.path.join(b.index_base, b.index), "wb") as fh:
                    fh.write(propfile.write_node({"values": {}, "children": {}}))
        if roads:
            tspec["roads"] = []
            for f, cv, cp in roads:
                tspec["roads"].append(road_cfg(b, f, cv, cp))
                road_note(f["name"], cv, f["props"])
            tspec["road_location"] = road_location(b, b.index_base)
        if lanes:
            tspec["sea_lanes"] = []
            for f, cv in lanes:
                p = f["props"]
                r = {"curve": b.d("tracks", "%s.sea.json" % f["name"]), "name": b.names.qualify(f["name"]),
                     "tag": b.names.tag(f, "lane"), "entity": f["name"]}
                r.update({k: p[k] for k in SEA_PROPS if k in p})
                r.update({k: p[k] for k in ("closed", "junctions") if k in p})
                tspec["sea_lanes"].append(r)
            tspec["sea_location"] = {"location": b.folder + b.loc.get("sea_lanes", "island_sea_lanes"), "index": b.index,
                                     "index_from": b.index_base}
        if ai:
            tspec.update(ai_spec(b))
            for w, ent, at in obstacle_issues(tspec, roads):
                print("  tracks: WARNING: " + w, flush=True)
                context.issue("warning", NAME, w, entity=ent, pos=at)
        prev = b.index_base

        def do_tracks():
            for f, cv in lanes:
                wj(b.d("tracks", "%s.sea.json" % f["name"]), cv)
            wj(b.d("tracks", "spec.json"), tspec)
            b.run("tracks", ["r6_track.py", "build", b.d("tracks", "spec.json"), b.stage("tracks")],
                  check=lambda t, rc: None if rc == 0 and "CHECK OK" in t else tail(t, 4))
        # roads of other projects a junction joins: their built graph is an input (vanilla's is fixed)
        mods = sorted({j["to"]["mod"] for f, _, _ in roads for j in f["props"].get("junctions") or []
                       if "mod" in (j.get("to") or {})})
        graphs = [os.path.normpath(os.path.join(r6_track.HERE, "..", "..", m, "global", "roadgraph.roadgraphc")) for m in mods]
        b.step("tracks", tspec, [cp for _, _, cp in curves] + ([os.path.join(prev, b.index)] if roads or lanes or ai else [])
               + [CLASSES] + graphs,
               ["r6_track.py", "r6_build.py", "junction_place.py"], do_tracks)
        if roads and os.path.exists(b.d("tracks", "network.json")):
            junction_issues(json.load(open(b.d("tracks", "network.json"))))
