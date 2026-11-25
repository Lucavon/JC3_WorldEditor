"""Earth import: the generated Earth entities (regions, provinces, restart points, capitals) into a project's island layer.

    python -E -P tools/editor/earth_import.py <project.jc3proj> [--profile europe65] [--layer NAME|ID] [--cities all|none|london,paris,..]
        [--no-regions] [--regions FILE] [--capitals FILE] [--roads FILE | --no-roads] [--no-prune] [--keep-placeholders] [--dry-run] [--entities-out FILE] [--json]

Sources (`build/earth/<profile>/`, written by tools/re/earth_provinces.py and earth_capitals.py): `regions.json` (5 regions, 57 provinces, 55 restart
points, every entity tagged "gen": "earth") and `capitals.json` (one group per city with its settlement, buildings, chaos props and restart point; authored,
untagged); `roads.json` (RD-6, tools/re/earth_roads.py: one `road` entity per road, tagged "gen": "earth_roads", points [x, y, z] with y the world road height).
All keep WORLD coordinates and the placeholder parent "$layer". The import turns them into the layer's frame:
  - top-level parent "$layer" -> the layer id;
  - a top-level group (a city): pos x / z minus the layer origin (its children are relative to it and stay);
  - region / province `points`, `props.center` and the restart points' pos x / z (parent = a province at the layer origin): minus the layer origin;
    y stays (a restart point's y is absolute: sea level + ground + 0.3);
  - a road's points: x / z minus the layer origin, y (the world road height) stays; the road keeps its name (junctions refer to roads by name);
  - the capitals get the tag "gen": "earth_capitals" (the authored file has none; the entities are importer-owned once they are in a project).

Re-import (idempotent: ids are stable, the second run changes nothing):
  - only tagged entities are touched: those carrying the tag of a source that is imported in this run. Hand-made entities and entities of other tags stay;
  - a tagged entity that is in the source is replaced in place; one that is new is appended; one that is gone from the source (a city left out of
    `cities`, a province the generator dropped) is removed (`prune`, default on);
  - an entity with the source's id but WITHOUT the tag is hand-owned (the user took the tag off to keep their edits): it is left as it is and listed;
  - the placeholder region and restart point of the Europe look (`PLACEHOLDERS`, untagged) are removed when regions are imported;
  - restart points and roads (2026-11-03): the regions' restart points have a fixed height (`ground` off, y absolute). The build bakes a road's bank and cuts
    into the ground, so a fixed height is buried (Switzerland 87 m, Italy 26 m 169 m from the road, Luxembourg 34 m with no error at all) or refused
    on a steep bank. While the layer has any road, every restart point this importer owns (tag "earth") follows the ground instead: `ground` on, y 0.3
    (steps/regions.py puts it on the baked ground and moves it off a steep spot with a warning), in this run's own points and in ones already in the
    layer. A restart point of the user is never touched; one with a fixed height within FIXED_NEAR_M of a road is listed as a warning;
  - the result is validated (jc3proj.validate): errors the import adds refuse the write, nothing is changed on disk.

The Earth dialog (world-map.md W5) calls `plan_import()` for the preview (a diff summary, nothing written) and `write_import()` for the click on Import; both are
pure functions of files, no UI state. `import_earth()` does both. The summary is a plain dict (`format_summary()` prints it).
"""
import copy
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jc3proj as jp  # noqa: E402

WORKSPACE = os.path.dirname(os.path.dirname(HERE))
TAG_REGIONS = "earth"                      # as earth_provinces.py writes it
TAG_CAPITALS = "earth_capitals"
TAG_ROADS = "earth_roads"                  # as earth_roads.py writes it (RD-6): the road network, re-imported by this tag
PLACEHOLDERS = ("region_europelook", "europe_look_london")      # build/w0a/make_project.py europe65: the one-province look, replaced by the real regions
RESTART_LIFT = 0.3                         # m above the ground where a restart point that follows it sits (steps/regions.py: y = the entity's y + the BAKED ground)
FIXED_NEAR_M = 400.0                       # a restart point of the user with a fixed height this close to a road is reported
CELL12 = 4096.0
KINDS_SHOWN =("region", "province", "restart_point", "group", "settlement", "building", "prop", "road")


class EarthImportError(Exception):
    """The import can't be planned (unreadable source, wrong world, unknown city or layer)."""


def source_paths(profile="europe65", workspace=WORKSPACE):
    d = os.path.join(workspace, "build", "earth", profile)
    return os.path.join(d, "regions.json"), os.path.join(d, "capitals.json")


def roads_path(profile="europe65", workspace=WORKSPACE):
    """build/earth/<profile>/roads.json (earth_roads.py build), or None while the network has not been made."""
    p = os.path.join(workspace, "build", "earth", profile, "roads.json")
    return p if os.path.isfile(p) else None


def _load_source(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        raise EarthImportError("%s: %s" % (path, e))
    if doc.get("format") != "jc3proj-entities" or not isinstance(doc.get("entities"), list):
        raise EarthImportError("%s: not a jc3proj-entities file" % path)
    return doc


def _n(v):
    """A computed coordinate: 1e-6 rounding, integral values as int (jc3proj.num), so the file reads like a hand-written one and a re-import is byte-stable."""
    return jp.num(v)


def _pick_layer(proj, layer):
    isl = [l for l in proj.layers if l.get("kind") == "island"]
    if layer is not None:
        for l in proj.layers:
            if layer in (l["id"], os.path.basename(l["_dir"]), l.get("name")):
                return l
        raise EarthImportError("no layer %r in %s (layers: %s)" % (layer, proj.name, ", ".join(os.path.basename(l["_dir"]) for l in proj.layers)))
    if len(isl) != 1:
        raise EarthImportError("%s has %d island layers: name one with layer=" % (proj.name, len(isl)))
    return isl[0]


def _check_window(doc, path, proj):
    """The sources were generated for one world window; the project must be that world (else every coordinate is wrong)."""
    w = doc.get("window") or {}
    pw = proj.world
    if "origin" in w and "size" in w:
        if [float(v) for v in w["origin"]] != [float(v) for v in pw["origin"]] or float(w["size"]) != float(pw["size"]):
            raise EarthImportError("%s: made for the world window size %g origin %s, the project's world is size %g origin %s" % (
                os.path.basename(path), w["size"], w["origin"], pw["size"], pw["origin"]))


def convert_regions(doc, layer_id, origin):
    """Entities of regions.json in the layer's frame, tagged. Pure: the source is copied."""
    ox, oz = origin
    out = []
    for e in doc["entities"]:
        e = copy.deepcopy(e)
        e.setdefault("gen", TAG_REGIONS)
        if e.get("parent") == "$layer":
            e["parent"] = layer_id
        p = e.setdefault("props", {})
        if e["kind"] in ("region", "province"):
            if p.get("points"):
                p["points"] = [[_n(q[0] - ox), q[1], _n(q[2] - oz)] for q in p["points"]]
            if p.get("center"):
                p["center"] = [_n(p["center"][0] - ox), _n(p["center"][1] - oz)]
        elif e["kind"] == "restart_point":
            e["pos"] = [_n(e["pos"][0] - ox), e["pos"][1], _n(e["pos"][2] - oz)]
        out.append(e)
    return out


def convert_roads(doc, layer_id, origin):
    """Entities of roads.json in the layer's frame, tagged. Points are [x, y, z] in world metres with y the world road height: x / z minus the layer origin, y stays.
    Pure: the source is copied. Names are the source's (junctions refer to roads by name)."""
    ox, oz = origin
    out = []
    for e in doc["entities"]:
        e = copy.deepcopy(e)
        e.setdefault("gen", TAG_ROADS)
        if e.get("parent") == "$layer":
            e["parent"] = layer_id
        p = e.setdefault("props", {})
        if p.get("points"):
            p["points"] = [[_n(q[0] - ox), q[1], _n(q[2] - oz)] for q in p["points"]]
        out.append(e)
    return out


def _fixed(e):
    """A restart point with a fixed height (`ground` off): its y is metres in the world, whatever the ground under it becomes."""
    return e["kind"] == "restart_point" and not e.get("props", {}).get("ground", True)


def _earth_point(e):
    return e["kind"] == "restart_point" and e.get("gen") == TAG_REGIONS


def follow_ground(e):
    """The restart point on the ground instead of at a fixed height: `ground` on, y = RESTART_LIFT. steps/regions.py then puts it on the BAKED ground (the
    roads' banks and cuts in it) and moves it off a bank that got steep (a warning) instead of burying it or refusing the build. A copy."""
    f = copy.deepcopy(e)
    f.setdefault("props", {})["ground"] = True
    f["pos"] = [e["pos"][0], RESTART_LIFT, e["pos"][2]]
    return f


def nearest_road_m(entities, layer_id, ids):
    """{id: metres from the entity's place to the nearest road centre line (straight segments between the control points)} for the entities `ids`, layer frame
    (parents and yaw are followed); inf when the layer has no road."""
    import numpy as np
    byid = {e["id"]: e for e in entities}
    base, memo = jp.Frame((0.0, 0.0, 0.0), 0.0), {}

    def frame(eid):
        if eid not in memo:
            e = byid[eid]
            par = frame(e["parent"]) if e.get("parent") in byid else base
            memo[eid] = par.child(e.get("pos", [0, 0, 0]), e.get("yaw", 0.0), e.get("tilt", 0.0), e.get("roll", 0.0))
        return memo[eid]
    roads = []
    for e in entities:
        pts = e.get("props", {}).get("points") or []
        if e["kind"] == "road" and len(pts) >= 2:
            f = frame(e["id"])
            xz = np.array([[q[0], q[2]] for q in (f.point(p) for p in pts)], float)
            roads.append((xz, xz.min(0), xz.max(0)))
    out = {}
    for i in ids:
        p = np.array([frame(i).pos[0], frame(i).pos[2]], float)
        best = math.inf
        for xz, lo, hi in roads:
            if np.any(p < lo - best) or np.any(p > hi + best):
                continue
            a, ab = xz[:-1], xz[1:] - xz[:-1]
            t = np.clip(((p - a) * ab).sum(1) / ((ab ** 2).sum(1) + 1e-12), 0.0, 1.0)
            q = a + ab * t[:, None]
            best = min(best, float(np.hypot(q[:, 0] - p[0], q[:, 1] - p[1]).min()))
        out[i] = best
    return out


def city_keys(doc):
    """The cities of capitals.json: {key: group entity id} (a top-level group named after the city)."""
    return {e["name"]: e["id"] for e in doc["entities"] if e["kind"] == "group" and e.get("parent") == "$layer"}


def select_cities(doc, cities):
    """The city keys to import: None / "all" = every city of the file, "none" = no city, else the given keys (unknown ones are an error)."""
    keys = city_keys(doc)
    if cities is None or cities == "all":
        return list(keys)
    want = [] if cities == "none" else list(cities)
    bad = [c for c in want if c not in keys]
    if bad:
        raise EarthImportError("unknown city %s (capitals.json has %s)" % (", ".join(bad), ", ".join(keys)))
    return want


def convert_capitals(doc, layer_id, origin, cities=None):
    """Entities of capitals.json (the chosen cities, default all) in the layer's frame, tagged; file order. Returns (entities, province isos by settlement id)."""
    ox, oz = origin
    keys = city_keys(doc)
    gids = {keys[c] for c in select_cities(doc, cities)}
    byid = {e["id"]: e for e in doc["entities"]}

    def city_of(e):
        while e is not None and e["id"] not in gids:
            e = byid.get(e.get("parent"))
        return e
    out, isos = [], {}
    for e in doc["entities"]:
        if city_of(e) is None:
            continue
        e = copy.deepcopy(e)
        e["gen"] = TAG_CAPITALS
        if e.get("parent") == "$layer":
            e["parent"] = layer_id
            e["pos"] = [_n(e["pos"][0] - ox), e["pos"][1], _n(e["pos"][2] - oz)]
        if e["kind"] == "settlement":
            iso = e.get("props", {}).pop("province", None)
            if iso:
                isos[e["id"]] = iso
        out.append(e)
    return out, isos


def outside_extent(new, cells):
    """How many converted entities with a position in the LAYER frame (a group, a region / province border, a restart point of a province) lie
    outside the layer's cells x 4096 m. Children of a group are in the group's frame and are not counted."""
    w, h = cells[0] * CELL12, cells[1] * CELL12
    kind = {e["id"]: e["kind"] for e in new}
    n = 0
    for e in new:
        if e["kind"] == "group":
            pts = [e["pos"]]
        elif e["kind"] in ("region", "province"):
            pts = e.get("props", {}).get("points") or []
        elif e["kind"] == "restart_point" and kind.get(e.get("parent")) in ("province", "region"):
            pts = [e["pos"]]
        elif e["kind"] == "road":
            pts = e.get("props", {}).get("points") or []
        else:
            continue
        if any(not (0 <= q[0] <= w and 0 <= q[2] <= h) for q in pts):
            n += 1
    return n


def _descendants(entities, ids):
    kids = {}
    for e in entities:
        kids.setdefault(e.get("parent"), []).append(e["id"])
    out, todo = set(), list(ids)
    while todo:
        for k in kids.get(todo.pop(), []):
            if k not in out:
                out.add(k)
                todo.append(k)
    return out


def merge(existing, new, tags, prune=True, placeholders=PLACEHOLDERS):
    """The layer's entity list after the import, and the diff: (entities, info). `tags` = the tags this run owns; `new` = converted source entities.

    info: added / changed / unchanged / removed (counts per kind and ids), hand_owned (ids of source entities present without the tag),
    placeholders (names removed), orphans (hand-made entities left under a removed parent)."""
    nbyid = {e["id"]: e for e in new}
    ebyid = {e["id"]: e for e in existing}
    info = {"added": {}, "changed": {}, "unchanged": {}, "removed": {}, "hand_owned": [], "placeholders": [], "orphans": []}

    def count(kind, what):
        info[what][kind] = info[what].get(kind, 0) + 1

    drop = set()
    result = []
    for e in existing:
        if e.get("gen") in tags:
            n = nbyid.get(e["id"])
            if n is None:
                if prune:
                    drop.add(e["id"])
                    count(e["kind"], "removed")
                    continue
                result.append(e)
            elif n == e:
                count(e["kind"], "unchanged")
                result.append(e)
            else:
                count(e["kind"], "changed")
                result.append(copy.deepcopy(n))
        else:
            if e["id"] in nbyid:
                info["hand_owned"].append(e["id"])
            result.append(e)
    for n in new:
        if n["id"] not in ebyid:
            count(n["kind"], "added")
            result.append(copy.deepcopy(n))
    if any(n["kind"] == "region" for n in new) and placeholders:
        ph = [e["id"] for e in result if e["name"] in placeholders and e.get("gen") not in tags]
        info["placeholders"] = [e["name"] for e in result if e["id"] in ph]
        drop |= set(ph)
    result = [e for e in result if e["id"] not in drop]
    left = {e["id"] for e in result}
    info["orphans"] = [e["id"] for e in result if e.get("parent") in drop and e["id"] in left]
    return result, info


def plan_import(project, regions=None, capitals=None, cities=None, profile="europe65", layer=None, prune=True, replace_placeholders=True,
                entities_in=None, source_origin=None, roads=None):
    """Plan an import without writing anything. `regions` / `capitals`: paths of the sources (None = skip that source; the strings "default" take the
    profile's file); `cities`: None / "all" / "none" / list of city keys. Returns a dict `plan`: {"summary", "entities", "path", "ok"}; `entities` is the
    layer's whole new entity list (what write_import writes). `entities_in`: read the layer's entities from this file instead of the project's.
    `source_origin` [x, z]: the SOURCE (world) position of the layer's origin, for a layer that shows only a window of the Earth (a one-cell test project:
    `earth_capitals.py project` puts the layer origin in a free cell of the old map, the window's corner is the source position); default = the layer's own
    origin, which is right when the project's world is the sources' world (checked against the sources' window, size and origin)."""
    dr, dc = source_paths(profile)
    regions = dr if regions == "default" else regions
    capitals = dc if capitals == "default" else capitals
    roads = roads_path(profile) if roads == "default" else roads
    proj = jp.Project(project)
    lay = _pick_layer(proj, layer)
    if entities_in:
        with open(entities_in, encoding="utf-8") as fh:
            lay["_entities"] = json.load(fh)["entities"]
    ox, oz = jp.layer_origin(lay)
    if source_origin is not None:
        ox, oz = float(source_origin[0]), float(source_origin[1])
    new, tags, isos, srcs, warns, chosen = [], set(), {}, {}, [], None
    if regions:
        doc = _load_source(regions)
        if source_origin is None:
            _check_window(doc, regions, proj)
        new += convert_regions(doc, lay["id"], (ox, oz))
        tags.add(TAG_REGIONS)
        srcs["regions"] = regions
    if capitals:
        doc = _load_source(capitals)
        if source_origin is None:
            _check_window(doc, capitals, proj)
        chosen = select_cities(doc, cities)
        ents, isos = convert_capitals(doc, lay["id"], (ox, oz), cities)
        new += ents
        tags.add(TAG_CAPITALS)
        srcs["capitals"] = capitals
    if roads:
        doc = _load_source(roads)
        if source_origin is None:
            _check_window(doc, roads, proj)
        new += convert_roads(doc, lay["id"], (ox, oz))
        tags.add(TAG_ROADS)
        srcs["roads"] = roads
    if not tags:
        raise EarthImportError("nothing to import: give regions, capitals and / or roads")
    before = lay["_entities"]
    entities, info = merge(before, new, tags, prune, PLACEHOLDERS if replace_placeholders else ())
    # Roads in the layer: the build bakes their banks and cuts into the ground, a fixed restart height is then buried (or refused on a steep bank). The
    # importer cannot know which points are hit (the baked ground exists at build time; a bank moved a point 169 m from the road by 26 m), so every
    # restart point it owns follows the ground as soon as the layer has a road, whether this run brings the roads, the points or only one of them.
    follow = any(e["kind"] == "road" for e in entities)
    if follow and any(_earth_point(e) and _fixed(e) for e in new):
        new = [follow_ground(e) if _earth_point(e) and _fixed(e) else e for e in new]
        entities, info = merge(before, new, tags, prune, PLACEHOLDERS if replace_placeholders else ())
    n_follow = n_switched = 0
    if follow:
        was = {e["id"]: e for e in before}
        for i, e in enumerate(entities):
            if not _earth_point(e):
                continue
            if _fixed(e):                                   # in the layer already and not brought by this run (regions left out): switch it in place
                entities[i] = e = follow_ground(e)
                info["changed"]["restart_point"] = info["changed"].get("restart_point", 0) + 1
            n_follow += 1
            n_switched += e["id"] not in was or _fixed(was[e["id"]])
    errors = []
    if info["orphans"]:
        errors.append("hand-made entities hang under removed ones: %s" % ", ".join(info["orphans"][:8]))
    old_err = set(jp.validate(proj))
    lay["_entities"] = entities
    errors += sorted(set(jp.validate(proj)) - old_err)
    lay["_entities"] = before
    # where things land: inside the layer's extent, settlements in a province that exists
    if lay.get("kind") == "island":
        n_out = outside_extent(new, (lay.get("terrain") or {}).get("cells", [1, 1]))
        if n_out:
            warns.append("%d imported entities lie outside the layer's extent" % n_out)
    prov_isos = {e.get("props", {}).get("iso") for e in entities if e["kind"] == "province"}
    miss = sorted({iso for iso in isos.values() if iso not in prov_isos})
    if miss and not prov_isos:
        warns.append("no province entities in the layer: the settlements' provinces (%s) are not checked" % ", ".join(miss))
    elif miss:
        warns.append("settlements name provinces the layer does not have: %s" % ", ".join(miss))
    if follow and any(info[w].get(k) for w in ("added", "changed") for k in ("road", "restart_point")):
        fixed = [e for e in entities if _fixed(e)]                   # the user's own points (and hand-owned ones): never touched, but said
        if fixed:
            dist = nearest_road_m(entities, lay["id"], [e["id"] for e in fixed])
            near = [e["name"] for e in fixed if dist[e["id"]] <= FIXED_NEAR_M]
            if near:
                warns.append("Restart points of yours keep a fixed height with a road within %g m (%s%s): the road's bank can bury them, and the build refuses one on "
                             "a steep bank. Turn their Ground property on." % (FIXED_NEAR_M, ", ".join(near[:4]), " and %d more" % (len(near) - 4) if len(near) > 4 else ""))
    kinds = sorted(set(info["added"]) | set(info["changed"]) | set(info["unchanged"]) | set(info["removed"]), key=lambda k: (k not in KINDS_SHOWN, k))
    per_kind = {k: {w: info[w].get(k, 0) for w in ("added", "changed", "unchanged", "removed")} for k in kinds}
    tot = {w: sum(info[w].values()) for w in ("added", "changed", "unchanged", "removed")}
    path = os.path.join(lay["_dir"], lay.get("entities", "entities.json"))
    summary = {"project": proj.name, "layer": lay["id"], "layer_dir": os.path.basename(lay["_dir"]), "origin": [ox, oz], "layer_origin": list(jp.layer_origin(lay)), "tags": sorted(tags),
               "sources": srcs, "cities": chosen,
               "kinds": per_kind, "total": tot, "hand_made_kept": sum(1 for e in entities if e.get("gen") not in tags),
               "hand_owned": info["hand_owned"], "placeholders_removed": info["placeholders"], "restart_follow": {"points": n_follow, "switched": n_switched},
               "entities_before": len(before), "entities_after": len(entities), "errors": errors, "warnings": warns,
               "changed_anything": bool(tot["added"] or tot["changed"] or tot["removed"] or info["placeholders"])}
    return {"summary": summary, "entities": entities, "path": path, "ok": not errors}


def write_import(plan, entities_out=None, backup=True):
    """Write a plan's entity list to the layer's entities.json (or `entities_out`). Refuses a plan with errors; writes nothing when nothing changed.
    The file as it was goes to `entities.json.before_import` first (backup). Returns the path written or None."""
    s = plan["summary"]
    if not plan["ok"]:
        raise EarthImportError("the import has errors, nothing written: " + "; ".join(s["errors"][:3]))
    path = entities_out or plan["path"]
    if entities_out is None and not s["changed_anything"]:
        return None
    if backup and entities_out is None and os.path.exists(path):
        bak = path + ".before_import"
        with open(path, "rb") as fh, open(bak, "wb") as out:
            out.write(fh.read())
    tmp = path + ".tmp"
    jp.dump(tmp, {"entities": plan["entities"]})
    os.replace(tmp, path)
    return path


def import_earth(project, dry_run=False, entities_out=None, **kw):
    """plan_import + write_import. Returns the summary (with "written": the path or None)."""
    plan = plan_import(project, **kw)
    plan["summary"]["written"] = None if dry_run or not plan["ok"] else write_import(plan, entities_out)
    return plan["summary"]


# --- what the Earth dialog needs besides the plan: the sources that fit a world, and the place index -------------------------------

EARTH_ROOT = os.environ.get("JC3_EARTH_ROOT") or os.path.join(WORKSPACE, "build", "earth")      # the env var is for the editor's suites (synthetic sources)
PLACES_FILE = "places.json"
PLACES_VERSION = 2                        # the editor (core/earth_places.gd VERSION) rebuilds an index of another version
CITY_VIEW_M = 600.0                       # half the width of the view a city is shown in (its radius is 400 m)


def _window_ok(w, world):
    """True when the source's window is the world window (size and origin) the project has."""
    try:
        return bool(w) and float(w["size"]) == float(world["size"]) and [float(v) for v in w["origin"]] == [float(v) for v in world["origin"]]
    except (KeyError, TypeError, ValueError):
        return False


def _city_rows(doc):
    """The cities of capitals.json: [{key, name, iso, names, buildings, chaos, x, z}] in file order (x / z = the city group's world position)."""
    groups = [e for e in doc["entities"] if e["kind"] == "group" and e.get("parent") == "$layer"]
    meta = {c.get("key"): c for c in doc.get("cities", [])}
    rows = []
    for g in groups:
        kids = [e for e in doc["entities"] if e.get("parent") == g["id"]]
        st = next((e for e in kids if e["kind"] == "settlement"), None)
        sp = (st or {}).get("props", {})
        m = meta.get(g["name"], {})
        rows.append({"key": g["name"], "name": sp.get("label") or m.get("name") or g["name"], "iso": sp.get("province") or m.get("iso", ""),
                     "names": dict(sp.get("names") or {}), "buildings": sum(1 for e in kids if e["kind"] == "building"),
                     "chaos": sum(1 for e in kids if e["kind"] == "prop"), "x": g["pos"][0], "z": g["pos"][2], "group": g["id"]})
    return rows


def sources_for_world(world, root=None):
    """The generated Earth sources (`<root>/<profile>/regions.json` and `capitals.json`, default build/earth) made for this world window, as
    [{profile, dir, regions: None | {path, regions, provinces, restart_points}, capitals: None | {path, cities: [city rows]}}]. A source of another
    window (other size or origin) is not listed: its coordinates would land in the wrong place (plan_import refuses it as well)."""
    root = root or EARTH_ROOT
    out = []
    if not os.path.isdir(root):
        return out
    for prof in sorted(os.listdir(root)):
        d = os.path.join(root, prof)
        row = {"profile": prof, "dir": d, "regions": None, "capitals": None, "roads": None}
        for key in ("regions", "capitals", "roads"):
            p = os.path.join(d, key + ".json")
            if not os.path.isfile(p):
                continue
            try:
                doc = _load_source(p)
            except EarthImportError:
                continue
            if not _window_ok(doc.get("window"), world):
                continue
            if key == "regions":
                n = {k: sum(1 for e in doc["entities"] if e["kind"] == k) for k in ("region", "province", "restart_point")}
                row[key] = {"path": p, "regions": n["region"], "provinces": n["province"], "restart_points": n["restart_point"]}
            elif key == "roads":
                roads = [e for e in doc["entities"] if e["kind"] == "road"]
                km = sum(math.hypot(b[0] - a[0], b[2] - a[2]) for e in roads for a, b in zip(e["props"]["points"], e["props"]["points"][1:])) / 1000.0
                row[key] = {"path": p, "roads": len(roads), "km": round(km, 1)}
            else:
                row[key] = {"path": p, "cities": _city_rows(doc)}
        if row["regions"] or row["capitals"] or row["roads"]:
            out.append(row)
    return out


def roads_info(path, world):
    """What the dialog needs to take a road file the user picked: {ok, path, roads, km} or {ok: False, error}. The file must be a jc3proj-entities file of roads made for this world."""
    try:
        doc = _load_source(path)
    except EarthImportError as e:
        return {"ok": False, "error": str(e)}
    roads = [e for e in doc["entities"] if e.get("kind") == "road"]
    if not roads:
        return {"ok": False, "error": "%s has no roads" % os.path.basename(path)}
    if not _window_ok(doc.get("window"), world):
        return {"ok": False, "error": "%s was made for another world window than this project's" % os.path.basename(path)}
    km = sum(math.hypot(b[0] - a[0], b[2] - a[2]) for e in roads for a, b in zip(e["props"]["points"], e["props"]["points"][1:])) / 1000.0
    return {"ok": True, "path": path, "roads": len(roads), "km": round(km, 1)}


def places_from(regions_doc=None, capitals_doc=None):
    """The place index of one Earth window, in WORLD coordinates: regions, provinces (countries) and cities with their names in every language the
    sources carry. [{kind, id, name, names, x, z, bbox [x0, z0, x1, z1], iso, parent}]; `parent` = the label of the region a province lies in."""
    rows = []
    if regions_doc:
        regs = {e["id"]: e for e in regions_doc["entities"] if e["kind"] == "region"}
        for e in regions_doc["entities"]:
            if e["kind"] not in ("region", "province"):
                continue
            p = e.get("props", {})
            c = p.get("center")
            if not c:
                continue
            up = regs.get(e.get("parent"))
            pts = p.get("points") or []
            bbox = [min(q[0] for q in pts), min(q[2] for q in pts), max(q[0] for q in pts), max(q[2] for q in pts)] if pts else [c[0] - 2000, c[1] - 2000, c[0] + 2000, c[1] + 2000]
            rows.append({"kind": e["kind"], "id": e["id"], "name": p.get("label") or e["name"], "names": dict(p.get("names") or {}), "x": c[0], "z": c[1],
                         "bbox": bbox, "iso": p.get("iso", ""), "parent": (up or {}).get("props", {}).get("label", "") if e["kind"] == "province" else ""})
    if capitals_doc:
        for c in _city_rows(capitals_doc):
            rows.append({"kind": "city", "id": c["group"], "name": c["name"], "names": c["names"], "x": c["x"], "z": c["z"],
                         "bbox": [c["x"] - CITY_VIEW_M, c["z"] - CITY_VIEW_M, c["x"] + CITY_VIEW_M, c["z"] + CITY_VIEW_M], "iso": c["iso"], "parent": ""})
    return rows


def write_places(profile="europe65", root=None):
    """Writes `<root>/<profile>/places.json` (the editor's place index) from the profile's sources. Returns the path, or None when there is no source."""
    d = os.path.join(root or EARTH_ROOT, profile)
    docs, stamps, window = {}, {}, None
    for key in ("regions", "capitals"):
        p = os.path.join(d, key + ".json")
        if os.path.isfile(p):
            docs[key] = _load_source(p)
            stamps[key] = [os.path.getsize(p), int(os.path.getmtime(p))]
            window = window or docs[key].get("window")
    if not docs:
        return None
    out = {"format": "earth-places", "version": PLACES_VERSION, "profile": profile, "window": window, "stamps": stamps,
           "places": places_from(docs.get("regions"), docs.get("capitals"))}
    path = os.path.join(d, PLACES_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=0)
    os.replace(tmp, path)
    return path


def format_summary(s):
    lines = ["Earth import into %s, layer %s (%s), source origin %s" % (s["project"], s["layer_dir"], s["layer"], s["origin"]),
             "  tags %s; sources: %s" % (", ".join(s["tags"]), ", ".join("%s=%s" % kv for kv in s["sources"].items()))]
    if s["cities"] is not None:
        lines.append("  cities: %s" % (", ".join(s["cities"]) or "none"))
    lines.append("  %-14s %7s %8s %10s %8s" % ("kind", "added", "changed", "unchanged", "removed"))
    for k, c in s["kinds"].items():
        lines.append("  %-14s %7d %8d %10d %8d" % (k, c["added"], c["changed"], c["unchanged"], c["removed"]))
    t = s["total"]
    lines.append("  %-14s %7d %8d %10d %8d" % ("total", t["added"], t["changed"], t["unchanged"], t["removed"]))
    lines.append("  entities %d -> %d; %d not imported (hand-made or other tags) kept" % (s["entities_before"], s["entities_after"], s["hand_made_kept"]))
    if s["placeholders_removed"]:
        lines.append("  placeholders removed: %s" % ", ".join(s["placeholders_removed"]))
    if s["hand_owned"]:
        lines.append("  hand-owned (source id, tag removed), left as they are: %d" % len(s["hand_owned"]))
    if s.get("restart_follow", {}).get("points"):
        lines.append("  restart points following the ground (the layer has roads): %d, switched by this import: %d" % (s["restart_follow"]["points"], s["restart_follow"]["switched"]))
    for w in s["warnings"]:
        lines.append("  WARNING " + w)
    for e in s["errors"]:
        lines.append("  ERROR " + e)
    lines.append("  " + ("no change" if not s["changed_anything"] else "written to %s" % s["written"] if s.get("written") else "would change (dry run)" if not s["errors"] else "REFUSED"))
    return "\n".join(lines)


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("project", nargs="?")
    ap.add_argument("--profile", default="europe65")
    ap.add_argument("--info", action="store_true", help="print (JSON) the generated sources that fit the project's world, nothing else")
    ap.add_argument("--places", action="store_true", help="write the profile's place index (build/earth/<profile>/places.json) and print its path; no project needed")
    ap.add_argument("--plan-out", help="also write {summary, entities} here: the layer's whole new entity list, which the editor applies in memory")
    ap.add_argument("--layer")
    ap.add_argument("--cities", default="all", help="all, none or a comma list of city keys")
    ap.add_argument("--no-regions", action="store_true", help="leave the regions / provinces / restart points alone")
    ap.add_argument("--no-capitals", action="store_true", help="leave the cities alone (--cities none removes the imported ones)")
    ap.add_argument("--roads", help="roads.json (default: the profile's, when it exists)")
    ap.add_argument("--no-roads", action="store_true", help="leave the roads alone")
    ap.add_argument("--roads-info", help="print (JSON) what a roads file holds for the project's world, nothing else")
    ap.add_argument("--regions", help="regions.json (default: the profile's)")
    ap.add_argument("--capitals", help="capitals.json (default: the profile's)")
    ap.add_argument("--no-prune", action="store_true")
    ap.add_argument("--keep-placeholders", action="store_true")
    ap.add_argument("--source-origin", help="X,Z: the source (world) position of the layer's origin, for a layer that is a window of the Earth")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--entities-in", help="read the layer's entities from this file instead of the project's")
    ap.add_argument("--entities-out", help="write the result here instead of into the project")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")        # the names are in 11 languages; a Windows console is cp1252
    except (AttributeError, ValueError):
        pass
    if a.places:
        path = write_places(a.profile)
        if path is None:
            sys.exit("earth_import: no regions.json / capitals.json in build/earth/%s" % a.profile)
        print(path)
        return
    if not a.project:
        ap.error("the project is required")
    if a.roads_info:
        print(json.dumps(roads_info(a.roads_info, jp.Project(a.project).world)))
        return
    if a.info:
        print(json.dumps({"project": os.path.basename(a.project.rstrip("/\\")), "world": jp.Project(a.project).world,
                          "sources": sources_for_world(jp.Project(a.project).world)}, ensure_ascii=False))
        return
    cities = a.cities if a.cities in ("all", "none") else [c for c in a.cities.split(",") if c]
    try:
        plan = plan_import(a.project, regions=None if a.no_regions else (a.regions or "default"), capitals=None if a.no_capitals else (a.capitals or "default"),
                           roads=None if a.no_roads else (a.roads or "default"),
                           cities=cities, profile=a.profile, layer=a.layer, prune=not a.no_prune, replace_placeholders=not a.keep_placeholders, entities_in=a.entities_in,
                           source_origin=[float(v) for v in a.source_origin.split(",")] if a.source_origin else None)
    except EarthImportError as e:
        sys.exit("earth_import: %s" % e)
    s = plan["summary"]
    s["written"] = None
    if not a.dry_run and plan["ok"]:
        s["written"] = write_import(plan, a.entities_out)
    if a.plan_out:
        with open(a.plan_out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"summary": s, "entities": plan["entities"]}, fh, ensure_ascii=False)
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=1))
    else:
        print(format_summary(s))
    sys.exit(0 if plan["ok"] else 1)


if __name__ == "__main__":
    main(sys.argv[1:])
