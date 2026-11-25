"""Step bridges (B1, wave 3): `bridge` entities -> vanilla bridge locations placed whole (tools/re/bridge_place.py build) and
their hand-overs. Runs after `buildings`, before `heightmap`:
  sites(b)       abutment pads at deck height and pillar-foot windows (`banks: auto`) -> heightmap bakes them with the pads
  structures(b)  the deck stretches roads / rails are laid on (contract C4 of docs/work-plans/wave3.md): heightmap.curves puts
                 the curve's points on the deck and r6_track keeps the corridor bake, the corridor sites and the road rules off it
  landmarks(b)   one generated far stand-in per bridge location (landmarks step)
No bridge entities = no stage, the island byte-identical. Checks print C1 `@issue` lines (pillar windows, abutments, extent).
"""
import re

from . import context
from .context import StepError, jp, wj
from . import heightmap

import bridge_place as bp

NAME = "bridges"

APPROACH = 8.0          # m of level bank past the end cap (the road meets the cap on flat ground)
BANK_BLEND = 24.0       # m: the bank pads blend into the bank / slope over this (round 4: within the abutment's ~28.7 m, so no
                        #    fill reaches past its front face into the gap: vanilla's ground drops away at the front face)
PAD_INSET = 4.0         # m: a bank pad is level from this far inside the end origin (vanilla: bank-level ground starts there)
PAD_MARGIN = 1.5        # m each side beyond the abutment's half width
CLAMP_MARGIN = 1.0      # m inside the foundation's reach (the ground under a leg is clamped into [lo + 1, hi - 1])
CLAMP_BLEND = 10.0      # m: the clamped ground blends back over this
FOOT_PAD = 4.0          # m round the legs of one pillar (foundations are 6 x 6 m)
SHIFT_WARN = 40.0       # m: a pillar foot raised / lowered more than this by banks auto is reported (= the editor's red pin,
                        #    core/bridges.gd MAX_SHAPE_M; both say the same: auto shapes it anyway, a pit / mound)
STEEP = 0.15            # an approach steeper than this (rise / run from the end cap to the road's next point) is reported
SEA = 1024.0            # world Y of the sea level: a default deck stays at least 2 m above it


def issue(severity, entity, pos, msg):
    """C1 `@issue` line (context.issue, B2) + the older text line (Full log, BuildPlay.entity_of)."""
    context.issue(severity, NAME, msg, entity=entity, pos=pos)
    print("  bridges: %s: %s: %s" % (severity, entity, msg), flush=True)


def ground_fn(b):
    """H(x, z) of the layer's source ground before pads (the ground the bridge's defaults and checks are measured on)."""
    if "bridge_ground" not in b.shared:
        import terrain_sites
        ex = heightmap.extent(b)
        if ex.get("base") == "vanilla":
            b.shared["bridge_ground"] = None          # the decoded vanilla ground is built later (heightmap step)
        else:
            sdir, _ = heightmap.sculpt(b)
            cx, cz = b.cell
            b.shared["bridge_ground"] = terrain_sites.source(b.png, cx, cz, b.hm_range, ex.get("cells", (1, 1)),
                                                             ex.get("edge_fade", heightmap.FADE), bool(ex.get("lower")),
                                                             None, sdir)
    return b.shared["bridge_ground"]


def extent_box(b):
    cells = heightmap.extent(b).get("cells", [1, 1])
    x0, z0 = b.origin
    return x0, z0, x0 + cells[0] * jp.CELL12, z0 + cells[1] * jp.CELL12


def entries(b):
    """One resolved record per bridge entity: entity, offered record, pos, yaw, deck_y, location, tag."""
    if "bridges" in b.shared:
        return b.shared["bridges"]
    out = []
    table = bp.spans() if b.of("bridge") else []
    for f in b.of("bridge"):
        p, w = f["props"], f["world"]
        if w.tilted:
            raise StepError("bridges: %s has a tilted frame (tilt/roll); bridge decks are level" % f["name"])
        try:
            rec = bp.resolve_from(p.get("from", ""), table)
        except KeyError as e:
            raise StepError("bridges: %s: %s" % (f["name"], e.args[0]))
        if rec["dlc"] and not bp.dlc_available(rec["dlc"]):
            raise StepError("bridges: %s: %s needs the %s DLC, which is not installed" % (f["name"], rec["from"], rec["dlc"]))
        pos, yaw = (w.pos[0], w.pos[2]), w.yaw
        ends = [bp.local_to_world(rec, pos, yaw, 0.0, e) for e in rec["ends"]]
        deck_y = p.get("deck_y")
        if deck_y is None:
            H = ground_fn(b)
            if H is None:
                raise StepError("bridges: %s: set Deck height (deck_y): on a vanilla- or world-base layer the bank ground is not "
                                "known before the heightmap step" % f["name"])
            deck_y = max(float(H(e[0], e[2])) for e in ends)
            deck_y = round(max(deck_y, SEA + 2.0), 2)
        base = p.get("location") or b.names.qualify(f["name"] + "_bridge")
        if not re.fullmatch(r"[a-z0-9_]+", base):
            raise StepError("bridges: %s: location %r must be a lower-case identifier (it names the location files)" % (f["name"], base))
        out.append({"f": f, "rec": rec, "pos": pos, "yaw": yaw, "deck_y": float(deck_y), "location": b.folder + base,
                    "tag": b.names.tag(f, "bridge"), "banks": p.get("banks", "auto"), "road": p.get("road"),
                    "persist": bool(p.get("persist", True)), "landmark": p.get("landmark", "copy")})
    b.shared["bridges"] = out
    return out


def world(e, p):
    """Deck-local (x, [y,] z) of the bridge -> world (x, y, z)."""
    return bp.local_to_world(e["rec"], e["pos"], e["yaw"], e["deck_y"], p)


def sites(b):
    """terrain_sites sites of the bridges with `banks: auto`: two abutment pads (level at the road height under the deck ends,
    from the abutment's front face to APPROACH m past the end cap, blended) and per pillar one clamp site round its legs (the
    ground there is brought into the foundations' reach). [] without bridges (byte-identical builds)."""
    out = []
    for e in entries(b):
        if e["banks"] != "auto":
            continue
        rec, nm = e["rec"], e["f"]["name"]
        front, end = rec["abutment"]["x"]
        far = end + rec["abutment"]["cap"] + APPROACH
        start = max(front, end - PAD_INSET)
        width = 2 * (rec["half_width"] + PAD_MARGIN)
        for side, sgn in (("a", -1), ("b", 1)):
            c = world(e, (sgn * (start + far) / 2, 0.0))
            out.append({"name": "%s_bank_%s" % (nm, side), "x": jp.num(c[0]), "z": jp.num(c[2]), "yaw": jp.num(-e["yaw"]),
                        "length": jp.num(far - start), "width": jp.num(width), "y": jp.num(bank_y(e, side)),
                        "blend": BANK_BLEND, "clear": 6})
        if start - front > 1.0:             # the abutment (75 m deep): its foot reaches the ground, the bank above stays open
            for side, sgn in (("a", -1), ("b", 1)):
                c = world(e, (sgn * (front + start) / 2, 0.0))
                out.append({"name": "%s_abutment_%s" % (nm, side), "x": jp.num(c[0]), "z": jp.num(c[2]), "yaw": jp.num(-e["yaw"]),
                            "length": jp.num(start - front), "width": jp.num(width),
                            "clamp": [jp.num(e["deck_y"] - rec["abutment"]["depth"] + CLAMP_MARGIN), jp.num(e["deck_y"] - bp.ROAD_DROP)],
                            "blend": CLAMP_BLEND, "clear": 3})
        for k, pl in enumerate(rec["pillars"]):
            zs = [q[1] for q in pl["legs"]] or [0.0]
            c = world(e, (pl["pos"][0], (min(zs) + max(zs)) / 2))
            lo, hi = (e["deck_y"] + v for v in pl["window"])
            out.append({"name": "%s_pillar_%d" % (nm, k + 1), "x": jp.num(c[0]), "z": jp.num(c[2]), "yaw": jp.num(-e["yaw"]),
                        "length": FOOT_PAD * 2, "width": jp.num(max(zs) - min(zs) + 2 * FOOT_PAD),
                        "clamp": [jp.num(lo + CLAMP_MARGIN), jp.num(hi - CLAMP_MARGIN)], "blend": CLAMP_BLEND, "clear": 3})
    return out


ROAD_SEAT = 0.03        # m: the road's cap point under the cap's outer-edge top (the ribbon stays hidden under the cap's edge)
BED = 0.05              # m: the ground (bank pad) under the road there (the corridor bed's depth under its spline)
JOINT_TOL = 0.05        # m: road / ground vs the cap's outer-edge top at the joint (check)


def cap_top(e, side):
    """World height of the cap's outer-edge top at end `side` (bridge_place end_caps through the spans' cap_tops); records without
    it: the road height under the end origin (deck - ROAD_DROP), as before round 5."""
    tops = e["rec"].get("cap_tops") or []
    return e["deck_y"] + (tops[0 if side == "a" else 1] if len(tops) == 2 else -bp.ROAD_DROP + ROAD_SEAT)


def road_cap_y(e, side):
    """The road's height at end `side`'s cap point (the joint): just under the cap's outer-edge top."""
    return cap_top(e, side) - ROAD_SEAT


def bank_y(e, side):
    """Height of the bank pad at end `side`: the ground under the road at the joint (round 6: from the cap model's outer edge)."""
    return road_cap_y(e, side) - BED


def joint_gap(e, side, road_y):
    """How far the cap's outer-edge top lies above the road surface y at end `side`'s joint (m): + = the cap stands proud (a step
    up onto the cap: round 5 at end A, 0.43 m), - = the road stands above the cap's edge (round 4's dip at end A, 0.13 m)."""
    return cap_top(e, side) - road_y


def structures(b):
    """C4: [{road, a: [x, y, z], b: [x, y, z], deck_y, width_scale}] = the deck stretch (end origin A -> B at the road height)
    of every bridge that names a road / rail entity."""
    out = []
    names = {f["name"]: f["kind"] for f in b.of("road", "rail")}
    for e in entries(b):
        if not e["road"]:
            continue
        if e["road"] not in names:
            raise StepError("bridges: %s: road %r is not a road or rail entity of this layer" % (e["f"]["name"], e["road"]))
        y = e["deck_y"] - bp.ROAD_DROP
        a, c = (world(e, (p[0], p[2])) for p in e["rec"]["ends"])
        out.append({"road": e["road"], "a": [jp.num(a[0]), jp.num(y), jp.num(a[2])], "b": [jp.num(c[0]), jp.num(y), jp.num(c[2])],
                    "cap_y": [jp.num(road_cap_y(e, "a")), jp.num(road_cap_y(e, "b"))],  # round 6: under each cap's model top
                    "cap_len": [jp.num(v) for v in (e["rec"].get("cap_lens") or [bp.CAP, bp.CAP])],
                    "deck_y": jp.num(e["deck_y"]), "width_scale": bp.WIDTH_SCALE if names[e["road"]] == "road" else 1.0,
                    "half": jp.num(e["rec"]["half_width"]), "bridge": e["f"]["name"]})
    return out


def landmarks(b):
    """landmark.py `add` entries: one far stand-in per bridge location (named <location>_landmark). `landmark: copy` (default,
    B1 follow-up): the vanilla bridge's own landmark model, placed with the bridge (landmark.py `copy`: a new CLandmark, world =
    vanilla world @ M, no new files); a bridge cut out of a village (its vanilla landmark is the whole village's) and one
    whose landmark is not in the base game's list (DLC2) are generated from the placed location instead (~3 min)."""
    out = []
    for e in entries(b):
        a = {"location": e["location"], "name": bp.short(e["location"]) + "_landmark"}
        rec = e["rec"]
        if e["landmark"] == "copy" and not rec.get("embedded"):
            M = bp.placement(rec["source"]["centre"], rec["source"]["yaw"], e["pos"], e["yaw"], e["deck_y"])
            a["copy"] = {"landmark": bp.short(rec["location"]) + "_landmark", "M": [round(float(v), 6) for v in M.reshape(16)]}
        out.append(a)
    return out


def check(b):
    """Pillar windows, abutments and the extent, as C1 issues (warnings: the build goes on; errors: what cannot be built)."""
    H = ground_fn(b)
    x0, z0, x1, z1 = extent_box(b)
    inside = lambda q: x0 <= q[0] <= x1 and z0 <= q[2] <= z1
    for e in entries(b):
        rec, nm = e["rec"], e["f"]["name"]
        auto = e["banks"] == "auto"
        for k, pl in enumerate(rec["pillars"]):
            lo, hi = (e["deck_y"] + v for v in pl["window"])
            for q in pl["legs"]:
                w = world(e, (q[0], q[1]))
                if not inside(w):
                    if auto:
                        issue("error", nm, (w[0], w[2]), "pillar %d stands outside the island's terrain (its ground cannot be "
                              "shaped there): move the bridge or enlarge the island (terrain cells)" % (k + 1))
                    break
                if H is None:
                    break
                g = float(H(w[0], w[2]))
                if lo <= g <= hi:
                    continue
                d = g - hi if g > hi else lo - g
                where = "above" if g > hi else "below"
                if not auto:
                    issue("warning", nm, (w[0], w[2]), "pillar %d: the ground is %.1f m %s its foundation's reach (%.0f..%.0f m): "
                          "the foot %s; set Banks to auto or move / raise the bridge" % (
                              k + 1, d, where, lo, hi, "is buried" if g > hi else "hangs in the air"))
                elif d > SHIFT_WARN:
                    issue("warning", nm, (w[0], w[2]), "pillar %d: banks auto %s the ground %.0f m here to reach its foundation "
                          "(%.0f..%.0f m): more than %.0f m, a %s; another bridge or deck height fits better" % (
                              k + 1, "raises" if g < lo else "digs", d, lo, hi, SHIFT_WARN, "mound" if g < lo else "pit"))
                break
        for k, pr in enumerate(rec.get("piers") or []):       # B1e static decks: the piers are part of the deck model
            w = world(e, (pr["pos"][0], pr["pos"][1]))
            if H is None or not inside(w):
                continue
            g, bottom = float(H(w[0], w[2])), e["deck_y"] + pr["bottom"]
            if g < bottom - 2.0:
                issue("warning", nm, (w[0], w[2]), "deck piece %d of this static bridge reaches down to %.0f m, the ground under it "
                      "lies %.1f m lower: its pier hangs in the air (raise the ground there, lower the deck, or pick a destructible "
                      "bridge, whose pillars have foundations)" % (k + 1, bottom, bottom - g))
        for sgn, side in ((-1, "A"), (1, "B")):
            front, end = rec["abutment"]["x"]
            cap = world(e, (sgn * (end + rec["abutment"]["cap"]), 0.0))
            face = world(e, (sgn * front, 0.0))
            if not (inside(cap) and inside(face)):
                issue("error" if auto else "warning", nm, (cap[0], cap[2]), "end %s lies outside the island's terrain: the bank "
                      "cannot be shaped there" % side)
                continue
            if H is None or auto:
                continue
            gc, gf = float(H(cap[0], cap[2])), float(H(face[0], face[2]))
            if abs(gc - (e["deck_y"] - bp.ROAD_DROP)) > 2.0:
                issue("warning", nm, (cap[0], cap[2]), "end %s: the end cap meets ground %.1f m %s the deck (Banks off)" % (
                      side, abs(gc - e["deck_y"]), "above" if gc > e["deck_y"] else "below"))
            if gf < e["deck_y"] - rec["abutment"]["depth"]:
                issue("warning", nm, (face[0], face[2]), "end %s: the abutment (75 m deep) hangs %.0f m above the ground in front "
                      "of it (Banks off)" % (side, e["deck_y"] - rec["abutment"]["depth"] - gf))
        approach_check(b, e)
        if auto:
            for side in ("a", "b"):
                g = joint_gap(e, side, road_cap_y(e, side))
                if abs(g) > JOINT_TOL:
                    issue("warning", nm, (e["pos"][0], e["pos"][1]), "end %s: the road meets the end cap %.2f m %s its top edge" % (
                        side.upper(), abs(g), "below" if g > 0 else "above"))
        if e["road"] is None:
            issue("warning", nm, (e["pos"][0], e["pos"][1]), "no road crosses the deck (Road over the deck): traffic and the "
                  "broken-bridge obstacle need one")


def approach_check(b, e):
    """Warn when the road over the deck climbs or drops steeply from an end cap to its next point on the bank (tester F3: bank roads
    that end high above a low deck make a ramp no car drives; the road rules skip the approach, so this is the only hint)."""
    road = next((f for f in b.of("road", "rail") if f["name"] == e["road"]), None)
    if road is None:
        return
    rec, y = e["rec"], e["deck_y"] - bp.ROAD_DROP
    a = jp_rad(e["yaw"])
    for sgn, side in ((-1, "A"), (1, "B")):
        best = None
        for q in road["props"]["points"]:
            p = road["world"].point(q)
            x = (p[0] - e["pos"][0]) * a[0] + (p[2] - e["pos"][1]) * a[1]       # along the deck, from its centre
            run = sgn * x - rec["span"] / 2 - bp.CAP
            if run > 1.0 and (best is None or run < best[0]):
                best = (run, p)
        if best is None:
            continue
        run, p = best
        g = abs(p[1] - y) / run
        if g > STEEP:
            issue("warning", e["f"]["name"], (p[0], p[2]), "the road over the deck %s %.0f m within %.0f m past end cap %s (%.0f %%): too "
                  "steep to drive; set Deck height nearer %.0f m or move that road point farther from the bridge" % (
                      "climbs" if p[1] > y else "drops", abs(p[1] - y), run, side, 100 * g, p[1] + bp.ROAD_DROP))


def jp_rad(yaw):
    """Unit vector (x, z) of the deck axis for a bridge yaw (jc3proj.rot: +90 turns +X to -Z)."""
    import math
    r = math.radians(yaw)
    return math.cos(r), -math.sin(r)


def plan(b):
    es = entries(b)
    if not es:
        return
    names = [e["location"] for e in es]
    if len(set(names)) != len(names):
        raise StepError("bridges: two bridges write the same location %s" % sorted(n for n in names if names.count(n) > 1)[0])
    check(b)
    spec = {"index": b.index, "folder": b.folder,
            "bridges": [{"name": e["f"]["name"], "location": e["location"], "from": e["rec"]["from"],
                         "pos": [jp.num(e["pos"][0]), jp.num(e["pos"][1])], "yaw": jp.num(e["yaw"]),
                         "deck_y": jp.num(e["deck_y"]), "tag": e["tag"], "persist": e["persist"]} for e in es]}

    def do_bridges():
        wj(b.d("bridges", "bridges.json"), spec)
        b.run("bridges", ["bridge_place.py", "build", b.d("bridges", "bridges.json"), b.stage("bridges")],
              check=lambda t, rc: None if rc == 0 and "CHECK OK" in t else "\n".join(
                  l for l in t.splitlines() if "CHECK FAILED" in l or "Error" in l)[-2000:] or "exit %d" % rc)
    b.step("bridges", spec, [], ["bridge_place.py"], do_bridges)
