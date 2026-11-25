"""Step population (X1, wave 3): parked vehicles, people spots, cover points and POIs -> spawn rules / cover objects in the layer's
streamed population location (population_place.py), one .nl + index row per location. Runs after `statics`, before `tracks`. No
population entities = no stage, island byte-identical. `with: population` prefab sets are written by objects_place.
"""
import os

from . import context, heightmap
from .context import StepError, jp, strip, wj
from .props import STREAM, bucket

NAME = "population"
KINDS = ("parked_vehicle", "parking_lot", "people_spot", "cover_point", "poi")
SEA = 1024.0                                   # sea level (world y)
SHALLOW = 0.3                                  # m above sea a spot's ground must be


def failed(msg, entity, pos=None):
    """A StepError for an entity's problem, with its C1 `@issue` line (map pin) printed first."""
    context.issue("error", NAME, msg, entity=entity, pos=pos)
    return StepError(msg)


def location_name(b):
    return b.loc.get("population", "island_population")


def objects(b):
    """population_place spec objects of the four kinds. Positions are world coordinates; patrol people spots carry the world
    points of the patrol_path entity they name (`path`), cover lines / rings their world points."""
    num = jp.num
    paths = {f["name"]: f for f in b.of("patrol_path")}
    objs = []
    for f in b.of(*KINDS):
        w, p = f["world"], f["props"]
        if w.tilted:
            raise failed("%s %s: tilted frame (tilt/roll): population objects stand upright" % (f["kind"], f["name"]), f["name"])
        o = {"kind": f["kind"], "name": b.names.qualify(f["name"]), "tag": b.names.tag(f, f["kind"]), "entity": f["name"],
             "pos": [num(v) for v in w.pos], "yaw": num(w.yaw)}
        if p.get("ground", True):
            o["y"] = "ground"
        o.update(strip(p, "ground", "path", "points", *STREAM))
        if f["kind"] == "people_spot" and p.get("behaviour", "stand") == "patrol":
            pf = paths.get(p.get("path"))
            if pf is None:
                raise failed("people_spot %s: behaviour patrol needs props.path = the name of a patrol_path entity (%s)" % (
                    f["name"], ", ".join(sorted(paths)) or "none in the project"), f["name"], (w.pos[0], w.pos[2]))
            if pf["world"].tilted:
                raise failed("patrol_path %s: tilted frame" % pf["name"], pf["name"])
            o["path_points"] = [[num(v) for v in pf["world"].point(q)] for q in pf["props"]["points"]]
        if f["kind"] == "cover_point" and p.get("shape", "point") != "point":
            o["points"] = [[num(v) for v in w.point(q)] for q in p.get("points", [])]
        loc = bucket(f, location_name(b))
        if loc != location_name(b):
            o["location"] = loc
        objs.append(o)
    return objs


def inside(poly, x, z):
    c = False
    j = len(poly) - 1
    for i in range(len(poly)):
        (xi, zi), (xj, zj) = poly[i], poly[j]
        if (zi > z) != (zj > z) and x < (xj - xi) * (z - zi) / (zj - zi) + xi:
            c = not c
        j = i
    return c


def checks(b, objs):
    """C1 issues: the spot stands on land (not under / at the water line) and inside one of the project's provinces (else the
    vanilla south rules apply, D9). Warnings; tags / activities are refused by the writer."""
    import r6_track
    hm = r6_track.HM(heightmap.H(b), r6_track.cell_origin({"--cell": "%d,%d" % b.cell}))
    from . import regions
    loops = []
    for f in b.of("region", "province"):
        try:
            loops.append(regions.border(b, f))
        except StepError:
            pass
    for o in objs:
        x, z = o["pos"][0], o["pos"][2]
        if o.get("points"):                                   # cover line / ring: its own points, not the entity's frame origin
            x, z = o["points"][0][0], o["points"][0][2]
        if hm.contains(x, z):
            h = float(hm(x, z)) - r6_track.SEA
            if h < SHALLOW:
                msg = "%s %s stands %.1f m %s sea level: nothing spawns there" % (
                    o["kind"], o["entity"], abs(h), "below" if h < 0 else "above, in the surf at")
                print("  population: WARNING: " + msg, flush=True)
                context.issue("warning", NAME, msg, entity=o["entity"], pos=(x, z))
        if loops and not any(inside(lp, x, z) for lp in loops):
            msg = ("%s %s is outside every region / province of the project: the vanilla rules of the surrounding province decide "
                   "who is there (decision D9)" % (o["kind"], o["entity"]))
            print("  population: note: " + msg, flush=True)
            context.issue("warning", NAME, msg, entity=o["entity"], pos=(x, z))


def check_locations(b):
    """The population location is its own: refuse a name another step writes (props / statics / roads / ai / buildings)."""
    names = {location_name(b)} | {o_loc for o_loc in (f["props"].get("location") for f in b.of(*KINDS)) if o_loc}
    taken = {b.loc.get("props", "island_props"), b.loc.get("statics", "island_statics"), b.loc.get("roads", "island_roads"),
             b.loc.get("ai", "island_ai"), b.loc.get("sea_lanes", "island_sea_lanes")} | {f["name"] for f in b.of("building")}
    for n in sorted(names & taken):
        raise StepError("location %r is used by population entities and by another step: give the population its own "
                        "locations.population / location" % n)


def plan(b):
    objs = objects(b)
    if not objs:
        return
    check_locations(b)
    cx, cz = b.cell
    H = heightmap.H(b)
    checks(b, objs)
    spec = {"name": location_name(b), "folder": b.folder, "index": b.index, "heightmap": H, "cell": [cx, cz], "objects": objs}
    prev = b.index_base

    def do_population():
        wj(b.d("population", "population.json"), spec)
        b.run("population", ["population_place.py", "build", b.d("population", "population.json"), b.stage("population")] +
              (["--index-from", prev] if prev else []))
    b.step("population", dict(spec, ground=context.ground_sig(H, (cx, cz), objs)),
           ([os.path.join(prev, b.index)] if prev else []), ["population_place.py"], do_population)
