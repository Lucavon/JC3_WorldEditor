"""Step regions: every region + its provinces (revolution records, names, one global location with the objects), the
restart points and (G3) the `traffic_rule` entities as CAmbientTrafficRule objects of the same location (region_place.py,
traffic_rule.py; any number of regions, borders must not overlap). A region's provinces are its `province`
child entities (G2: each a polygon inside the region, no overlaps); a region without any gets one province with its own border
from its own province / province_label / province_* props. Restart points are checked against the heightmap: one under water,
on a slope > 35 deg or < 32 m inside its province border is moved to the nearest good spot in that province (warning), or
refused when there is none / its height is absolute (region_place.ground_problems, docs/revolution.md §6 "Restart points").
G4: `settlement` entities (polygon border, type, counted) become SettlementInfo + CSettlement + task (settlement_place.py); the chaos
objects are the props with a `chaos` dict (objects_place writes their rewards and the sidecar <props>_chaos.json read here)."""
import math
import os

from .context import StepError, issue, jp, wj
from . import heightmap

NAME = "regions"


def border(b, f):
    """World border loop [[x, z]...] of a region / province entity: its points, or (regions) the island's LOD 12 cells (terrain.cells) inset
    (a point every <= 256 m)."""
    num = jp.num
    p = f["props"]
    if p.get("points"):
        return [[x, z] for x, _, z in ([num(v) for v in f["world"].point(q)] for q in p["points"])]
    if f["kind"] == "province":
        raise StepError("regions: province %s needs props.points (its border loop)" % f["name"])
    ins = p.get("inset", 64)
    nx, nz = heightmap.extent(b).get("cells", [1, 1])          # T2: every LOD 12 cell of the layer's extent
    x0, z0 = b.origin[0] + ins, b.origin[1] + ins
    x1, z1 = b.origin[0] + nx * jp.CELL12 - ins, b.origin[1] + nz * jp.CELL12 - ins
    out = []
    for (ax, az), (bx, bz) in (((x0, z0), (x1, z0)), ((x1, z0), (x1, z1)), ((x1, z1), (x0, z1)), ((x0, z1), (x0, z0))):
        n = max(1, int(math.ceil(max(abs(bx - ax), abs(bz - az)) / 256.0 - 1e-9)))     # <= 256 m apart (round() broke it on long sides)
        out += [[num(ax + (bx - ax) * i / n), num(az + (bz - az) * i / n)] for i in range(n)]
    return out


def owner(f, regs, borders, byid):
    """Index of the region a restart point belongs to: its nearest region ancestor, else the region whose border holds it."""
    cur = f["entity"]
    while cur.get("parent") in byid:
        cur = byid[cur["parent"]]
        for k, r in enumerate(regs):
            if r["id"] == cur["id"]:
                return k
    import region_place
    x, z = f["world"].pos[0], f["world"].pos[2]
    for k, loop in enumerate(borders):
        if region_place.inside([tuple(p) for p in loop], x, z):
            return k
    raise StepError("regions: restart point %s is in no region" % f["name"])


REGION_EVENTS = ("on_enter_event", "on_exit_event", "do_complete_event", "do_battle_mode_event", "do_peace_mode_event",
                 "do_dlc2_mode_event", "leave_dlc2_mode_event")
PROVINCE_EVENTS = ("on_enter_event", "on_exit_event")


def events(f, keys, prefix=""):
    """{event: ["AAAAAAAA:b", ...]} of the non-empty event lists of an entity (props prefix + event)."""
    out = {}
    for k in keys:
        v = f["props"].get(prefix + k) or []
        if isinstance(v, str):
            v = [x.strip() for x in v.split(",") if x.strip()]
        for t in v:
            a, _, c = str(t).partition(":")
            try:
                int(a, 16), int(c)
            except ValueError:
                raise StepError("regions: %s: %s%s entry %r is not an object id 'AAAAAAAA:b' (hex:decimal)" % (f["name"], prefix, k, t))
        if v:
            out[k] = list(v)
    return out


def names_of(f):
    """props.names of a region / province / settlement entity: {lang: text} (region_place.LANGS; "en" is the text of a missing language)
    or one text per language in file order. None when absent (the one `label` is then every language's text: specs stay as before)."""
    v = f["props"].get("names")
    if not v:
        return None
    import region_place
    langs = region_place.LANGS
    if isinstance(v, dict):
        bad = sorted(set(v) - set(langs))
        if bad or not v.get("en") or not all(isinstance(t, str) and t for t in v.values()):
            raise StepError("regions: %s %s: props.names needs the languages %s (unknown: %s), non-empty texts and an \"en\" text"
                            % (f["kind"], f["name"], "/".join(langs), ", ".join(bad) or "none"))
        return dict(v)
    if not (isinstance(v, list) and len(v) == len(langs) and all(isinstance(t, str) and t for t in v)):
        raise StepError("regions: %s %s: props.names is {language: text} or %d texts in file order (%s)"
                        % (f["kind"], f["name"], len(langs), "/".join(langs)))
    return list(v)


def center_of(f):
    """props.center [x, z] (the label point; given in the entity's frame like props.points) as a world [x, z], None when absent. It becomes the
    record's Center and the origin of RadiusSq (region_place: fast travel and the map label use it)."""
    c = f["props"].get("center")
    if not c:
        return None
    if not (isinstance(c, (list, tuple)) and len(c) == 2):
        raise StepError("regions: %s %s: props.center is [x, z]" % (f["kind"], f["name"]))
    w = f["world"].point([jp.num(c[0]), 0, jp.num(c[1])])
    return [jp.num(w[0]), jp.num(w[2])]


def province_spec(f, names, bd):
    """Province spec of a region's own (legacy) province or of a `province` entity f (props prefix "province_" only for the
    former: the region entity carries them). A `province` entity may also carry props.names / props.center."""
    p = f["props"]
    own = f["kind"] == "region"
    pre = "province_" if own else ""
    prov = {"name": names.qualify(p["province"] if own else f["name"]),
            "label": p["province_label"] if own else p["label"],
            "id_tag": names.tag(f, "province", legacy="jc3mod_" + names.qualify(p["province"]).lower() if own else None),
            "north_of_the_wall": int(bool(p.get("north_of_the_wall", False))),
            "events": events(f, PROVINCE_EVENTS, pre)}
    for k in ("combat_music_track", "heat_music_track"):
        prov[k] = p.get(pre + k, "none")
    if p.get("fow_warning_text", "none") != "none":
        prov["fow_warning_text"] = p["fow_warning_text"]
    if not own:
        if names_of(f):
            prov["names"] = names_of(f)
        if center_of(f):
            prov["center"] = center_of(f)
    return prov


def rule_spec(f, names):
    """traffic_rule entity -> rule spec of region_place (traffic_rule.py): its props are the rule's fields by name; absent
    optional props keep the template rule's value, except province_location (default south: see the kind's tooltip)."""
    import traffic_rule
    p = f["props"]
    num = jp.num
    fields = {}
    for k in traffic_rule.FIELDS:
        if p.get(k) is not None:
            fields[k] = p[k]
    fields.setdefault("province_location", 1)
    sp = {"name": names.qualify(f["name"]), "id_tag": names.tag(f, "rule"), "pos": [num(v) for v in f["world"].pos],
          "tags": p["vehicle_tags"], "fields": fields, "own_provinces_only": bool(p.get("own_provinces_only", True))}
    if p.get("template", "auto") != "auto":
        sp["template"] = p["template"]
    return sp


def rule_scope_warnings(rules, items):
    """Warnings for rules whose conditions cannot hold in this project (see the traffic_rule kind's tooltip)."""
    out = []
    for sp in rules:
        pl, own = sp["fields"].get("province_location"), sp["own_provinces_only"]
        if own and not items:
            out.append("rule %s: own_provinces_only but the project has no region: the rule then runs wherever the player is in "
                       "no region (open sea), not on the island" % sp["name"])
        elif own and pl == 2:
            out.append("rule %s: province_location north never holds in this project: our provinces are completed at runtime and "
                       "a completed north province counts as south" % sp["name"])
        elif not own:
            out.append("rule %s: own_provinces_only is off: the rule also runs in the vanilla provinces of its pool" % sp["name"])
    return out


def settlement_specs(b, names):
    """(settlement specs, chaos rows) of the settlement entities and of objects_place's chaos sidecar. Errors become @issue lines."""
    sets, rows = [], []
    for f in b.of("settlement"):
        p = f["props"]
        if p.get("vanilla"):                            # SL: an edit of a vanilla settlement / outpost record (vanilla_settlement_edits)
            continue
        if f["world"].tilted:
            raise StepError("regions: settlement %s has a tilted frame (tilt/roll)" % f["name"])
        if not p.get("points"):
            raise StepError("regions: settlement %s needs props.points (its border loop)" % f["name"])
        sp = {"name": names.qualify(f["name"]), "label": p["label"], "id_tag": names.tag(f, "settlement"),
              "type": int(p.get("type", 13)), "invisible": bool(p.get("invisible", False)), "counted": bool(p.get("counted", True)),
              "border": border(b, f), "despawn_military_on_liberation": int(bool(p.get("despawn_military_on_liberation", True))),
              "on_complete_reset_heat": int(bool(p.get("on_complete_reset_heat", False)))}
        for k in ("music_track", "combat_music_track", "heat_music_track"):
            sp[k] = p.get(k, "none")
        if names_of(f):
            sp["names"] = names_of(f)
        sets.append(sp)
    for kind in ("static", "building"):
        for f in b.of(kind):
            if f["props"].get("chaos"):
                issue("error", "regions", "%s %s has a chaos dict: only props can be destroyed (a static is a map instance, a building "
                      "a location copy); make it a prop" % (kind, f["name"]), entity=f["name"], pos=[f["world"].pos[0], f["world"].pos[2]])
                raise StepError("regions: %s %s: chaos is for props only" % (kind, f["name"]))
    if sets or any(f["props"].get("chaos") for f in b.of("prop")):
        import settlement_place
        rows = settlement_place.read_sidecar(sidecar(b))
    return sets, rows


def sidecar(b):
    """objects_place's chaos sidecar of the props step (None without props)."""
    return b.d("props", b.loc.get("props", "island_props") + "_chaos.json") if b.of("prop") else None


def vanilla_settlement_edits(b):
    """SL: `settlement` entities with props.vanilla = a vanilla record's Name: its border (props.points), type, invisible flag, or
    `remove` (the record leaves the revolution file; its CSettlement object then has no record and is never entered)."""
    out = []
    for f in b.of("settlement"):
        p = f["props"]
        if not p.get("vanilla"):
            continue
        if f["world"].tilted:
            raise StepError("regions: settlement %s has a tilted frame (tilt/roll)" % f["name"])
        e = {"vanilla": str(p["vanilla"]), "entity": f["name"]}
        if p.get("remove"):
            e["remove"] = True
        else:
            if p.get("points"):
                e["border"] = border(b, f)
            for k in ("type", "invisible"):
                if k in p and p[k] is not None:
                    e[k] = int(p[k])
        out.append(e)
    return out


def settlement_issues(sets, rows, items):
    """Run settlement_place's checks on a copy; returns (errors, warnings) as plain strings."""
    import copy
    import region_place
    import settlement_place
    regs = copy.deepcopy(items)
    for g in regs:
        region_place.prepare(g)
    return settlement_place.prepare(copy.deepcopy(sets), regs, copy.deepcopy(rows))


def region_items(b, regs, provs, borders, names):
    """The region_place specs of the region entities (each with its provinces), shared by plan() and check()."""
    items = []
    for f, bd in zip(regs, borders):
        p = f["props"]
        rn = names.qualify(f["name"])
        reg = {"name": rn, "label": p["label"], "id_tag": names.tag(f, "region", legacy="jc3mod_" + rn.lower()),
               "events": events(f, REGION_EVENTS)}
        for k in ("music_track", "combat_music_track", "heat_music_track"):
            reg[k] = p.get(k, "none")
        if names_of(f):
            reg["names"] = names_of(f)
        kids = [q for q in provs if q["parent"] == f["id"]]
        if kids:
            items.append({"region": reg, "provinces": [dict(province_spec(q, names, border(b, q)), border=border(b, q))
                                                       for q in kids], "border": bd, "restart_points": []})
        else:
            items.append({"region": reg, "province": province_spec(f, names, bd), "border": bd, "restart_points": []})
        if center_of(f):
            items[-1]["center"] = center_of(f)
    return items


def check(b):
    """R3-e: the pre-checkable rules of this step (project data only: no heightmap, no other step's output), as (errors, warnings)
    message lists in the builder's own words (tools/editor/precheck.py maps them to the editor's rule ids). Build-time-only here:
    a restart point's ground (water / slope / edge snap: needs the generated ground) and the chaos sidecar of the props step (the
    check reads the chaos props straight from the project instead)."""
    import copy
    import region_place
    err, warn = [], []
    regs, provs = b.of("region"), b.of("province")
    if not regs:
        for f in b.of("settlement"):
            if not f["props"].get("vanilla"):
                err.append("regions: settlement %s needs a region with a province to live in" % f["name"])
        return err, warn
    ids = {f["id"] for f in regs}
    provs = [f for f in provs if f["parent"] in ids]      # (a province without one: the schema rule province.needs_region)
    borders = [border(b, f) for f in regs]
    try:
        items = region_items(b, regs, provs, borders, b.names)
    except StepError as e:
        return [str(e)], warn
    byid = {e["id"]: e for e in b.layer["_entities"]}
    for r in b.of("restart_point"):                     # as plan() adds them (unsnapped): check_region asks for a save point
        try:                                            # in every province
            k = owner(r, regs, borders, byid)
        except StepError as e:
            err.append(str(e))
            continue
        rp = r["props"]
        items[k]["restart_points"].append({"name": r["name"], "pos": list(r["world"].pos), "type": int(rp.get("type", 6)),
                                           "game_completed": int(bool(rp.get("game_completed", False)))})
    prepared = []
    for it in items:
        g = copy.deepcopy(it)
        region_place.prepare(g)
        e, w = region_place.check_region(g)
        err += e
        warn += w
        prepared.append(g)
    for i, g in enumerate(prepared):                    # UF-6: was only an assert in the middle of a build
        for h in prepared[:i]:
            if region_place.overlap(g["_loop"], h["_loop"]):
                err.append("regions %s and %s overlap" % (h["region"]["name"], g["region"]["name"]))
    loops = [[tuple(q) for q in p["border"]] for it in items for p in region_place.provinces_of(it)]
    for r in b.of("restart_point"):
        x, z = r["world"].pos[0], r["world"].pos[2]
        if not any(region_place.inside(lp, x, z) for lp in loops):
            err.append("restart point %s at (%.0f, %.0f) is in no province" % (r["name"], x, z))
    sets = []
    for f in b.of("settlement"):
        p = f["props"]
        if p.get("vanilla") or not p.get("points") or len(p["points"]) < 4:
            continue
        sets.append({"name": b.names.qualify(f["name"]), "label": p.get("label", ""), "type": int(p.get("type", 13)),
                     "counted": bool(p.get("counted", True)), "border": border(b, f)})
    rows = [{"asset": str(f["props"].get("asset", "prop")), "pos": [f["world"].pos[0], f["world"].pos[1], f["world"].pos[2]],
             "required": bool(f["props"]["chaos"].get("required", True))} for f in b.of("prop") if f["props"].get("chaos")]
    if sets or rows:
        e, w = settlement_issues(sets, rows, items)
        err += e
        warn += w
    return err, warn


def plan(b):
    num = jp.num
    cx, cz = b.cell
    H = heightmap.H(b)
    regs = b.of("region")
    rule_ents = b.of("traffic_rule")
    vedits = vanilla_settlement_edits(b)
    if not regs and not rule_ents and not vedits:
        if b.of("settlement"):
            raise StepError("regions: settlement %s needs a region with a province to live in" % b.of("settlement")[0]["name"])
        return
    provs = b.of("province")
    ids = {f["id"] for f in regs}
    for f in provs:
        if f["parent"] not in ids:
            raise StepError("regions: province %s must be a child of a region entity" % f["name"])
    for f in regs + provs + b.of("restart_point") + rule_ents:
        if f["world"].tilted:
            raise StepError("regions: %s %s has a tilted frame (tilt/roll)" % (f["kind"], f["name"]))
    names = b.names
    locs = {f["props"].get("location") or names.global_location("global/jc3mod_regions") for f in regs} or         {names.global_location("global/jc3mod_regions")}
    if len(locs) > 1:
        raise StepError("regions: all regions of a project share one global location (found %s)" % sorted(locs))
    borders = [border(b, f) for f in regs]
    byid = {e["id"]: e for e in b.layer["_entities"]}
    items = region_items(b, regs, provs, borders, names)
    import copy
    import region_place
    for it in items:                                    # G2 checks now (the tool repeats them): inside, no overlap
        g = copy.deepcopy(it)
        region_place.prepare(g)
        err, _ = region_place.check_region(g)
        if err:
            raise StepError("regions: %s: %s" % (it["region"]["name"], "; ".join(err)))
    height = None
    for r in b.of("restart_point"):
        w, rp = r["world"], r["props"]
        if height is None:
            import terrain_gen
            height = terrain_gen.HeightmapIsland(H, cx, cz)
        k = owner(r, regs, borders, byid)
        x, z = w.pos[0], w.pos[2]
        loop = next((lp for lp in ([tuple(q) for q in p["border"]] for p in region_place.provinces_of(items[k]))
                     if region_place.inside(lp, x, z)), None)
        if loop is None:
            raise StepError("regions: restart point %s at (%.0f, %.0f) is in no province of region %s"
                            % (r["name"], x, z, items[k]["region"]["name"]))
        bad = region_place.ground_problems(height, loop, x, z)     # water / steep / near the border: move it if it rides
        if bad and not rp.get("ground", True):                       # the ground, refuse an absolute height
            raise StepError("regions: restart point %s (ground off): %s" % (r["name"], "; ".join(bad)))
        if bad:
            to = region_place.snap_restart_point(height, loop, x, z)
            if to is None:
                raise StepError("regions: restart point %s: %s, and no dry, flat spot >= %g m inside its province within "
                                "768 m" % (r["name"], "; ".join(bad), region_place.RP_EDGE))
            print("  regions: WARNING: restart point %s moved %.0f m from (%.0f, %.0f) to (%.0f, %.0f): %s"
                  % (r["name"], math.dist((x, z), to), x, z, to[0], to[1], "; ".join(bad)), flush=True)
            issue("warning", "regions", "restart point %s moved %.0f m to (%.0f, %.0f): %s" % (r["name"], math.dist((x, z), to), to[0], to[1], "; ".join(bad)),
                  entity=r["name"], pos=to)
            x, z = to
        y = w.pos[1] + (float(height(x, z)) if rp.get("ground", True) else 0.0)
        loc_name = next(iter(locs))
        items[k]["restart_points"].append(
            {"name": r["name"], "pos": [num(x), num(y), num(z)], "yaw": num(-w.yaw),   # compass
             "type": int(rp.get("type", 6)), "game_completed": int(bool(rp.get("game_completed", False))),
             "time_of_day": num(rp.get("time_of_day", 13.48)),
             "id_tag": names.tag(r, "restart", legacy="%s:%s" % (loc_name, r["name"]))})
        if rp.get("start", "stand") != "stand":
            items[k]["restart_points"][-1]["start"] = rp["start"]
    for it in items:
        g = copy.deepcopy(it)
        region_place.prepare(g)
        err, warn = region_place.check_restart_points(g)
        if err:
            raise StepError("regions: %s: %s" % (it["region"]["name"], "; ".join(err)))
        for w_ in warn:
            print("  regions: WARNING: %s" % w_, flush=True)
            issue("warning", "regions", str(w_))
    sets, rows = settlement_specs(b, names)
    if sets or rows:
        err, warn = settlement_issues(sets, rows, items)
        for w_ in warn:
            print("  regions: WARNING: %s" % w_, flush=True)
            issue("warning", "regions", str(w_))
        if err:
            for e_ in err:
                issue("error", "regions", e_)
            raise StepError("regions: " + "; ".join(err))
    if not regs and any(not f["props"].get("vanilla") for f in b.of("settlement")):
        raise StepError("regions: settlement %s needs a region with a province to live in"
                        % next(f for f in b.of("settlement") if not f["props"].get("vanilla"))["name"])
    rspec = {"regions": items, "location": locs.pop(), "index": b.index}
    if vedits:                                          # absent without them: a project without any builds as before
        rspec["settlement_edits"] = vedits
    if sets:                                            # absent without settlements: a project without any builds as before
        rspec["settlements"] = sets
        rspec["chaos"] = rows
        for r in b.of("restart_point"):
            if r["props"].get("settlement"):
                tgt = next((q for q in b.of("settlement") if q["id"] == r["props"]["settlement"] or q["name"] == r["props"]["settlement"]), None)
                if tgt is None:
                    raise StepError("regions: restart point %s: settlement %r not found" % (r["name"], r["props"]["settlement"]))
                for it in items:
                    for rp_ in it["restart_points"]:
                        if rp_["name"] == r["name"]:
                            rp_["settlement"] = names.qualify(tgt["name"])
    if rule_ents:                                       # absent without rules: a project without any builds as before
        rules = [rule_spec(f, names) for f in rule_ents]
        for w_ in rule_scope_warnings(rules, items):
            print("  regions: WARNING: %s" % w_, flush=True)
            issue("warning", "regions", str(w_))
        rspec["traffic_rules"] = rules
    prev = b.index_base

    def do_regions():
        wj(b.d("regions", "region.json"), rspec)
        b.run("regions", ["region_place.py", "build", b.d("regions", "region.json"), b.stage("regions")] +
              (["--index-from", prev] if prev else []))
    b.step("regions", rspec, ([os.path.join(prev, b.index)] if prev else []), ["region_place.py"], do_regions)
