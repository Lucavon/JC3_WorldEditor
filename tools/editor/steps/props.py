"""Step props: prop and light entities in their locations (objects_place.py) -> rows of the location index + navmesh cutouts."""
import json
import math
import os
import re

from .context import WS, StepError, ground_sig, issue, jp, strip, vanilla_collision, wj, worldlayout
from . import distant_lights, heightmap, models

NAME = "props"
STREAM = ("location", "location_grid")          # O4 entity props resolved here (bucket()), not passed through
SCENERY = ("decal", "ao_volume", "effect", "speaker")     # O3 kinds written by objects_place next to the props


def bucket(f, default):
    """The location (file name in locations.folder) an entity goes to (O4): its "location" (absent = the layer's
    locations.props / .statics), plus with "location_grid" (m) the suffix _<ix>x<iz> of the grid cell its position is in
    (cells counted from the world corner -16384 (the project's world origin), like vanilla's 512 m NNxMM grid)."""
    p = f["props"]
    name = p.get("location") or default
    g = p.get("location_grid")
    if g:
        if not g > 0:   # UF-1: under 64 m is many small locations, not an error
            raise StepError("%s: location_grid %r m: above 0" % (f["name"], g))
        x, z = f["world"].pos[0], f["world"].pos[2]
        ox, oz = worldlayout.OX, worldlayout.OZ          # W0a: the world corner of the project's layout (vanilla: -16384, -16384)
        name += "_%dx%d" % (math.floor((x - ox) / g), math.floor((z - oz) / g))
    if not re.fullmatch(r"[a-z0-9_]+", name):
        raise StepError("%s: location %r must be a lower-case identifier (it names the location files)" % (f["name"], name))
    return name


def check_locations(b):
    """Each location file belongs to one step: refuse a props location name that is also a statics location, a building
    or the roads location."""
    owner = {}
    from . import road_lamps            # S3D-L: the street lights' locations (<layer>_lamps[_cNN_NN]_roaddecoration) belong to that step
    lamp_clash = [n for n in {bucket(f, b.loc.get("props", "island_props")) for f in b.of("prop", "light", *SCENERY)} |
                  {bucket(f, b.loc.get("statics", "island_statics")) for f in b.of("static", "plant", "occluder")}
                  if road_lamps.is_lamp_location(b, n)]
    if lamp_clash and road_lamps.lamp_roads(b):
        raise StepError("location %r is used by both props / statics and the street lights of the roads: give the objects another "
                        "location" % lamp_clash[0])
    for kind, names in (("building", {f["name"] for f in b.of("building")}),
                        ("roads", {b.loc.get("roads", "island_roads")} if b.of("road") else set()),
                        ("props", {bucket(f, b.loc.get("props", "island_props")) for f in b.of("prop", "light", *SCENERY)}),
                        ("statics", {bucket(f, b.loc.get("statics", "island_statics"))
                                     for f in b.of("static", "plant", "occluder")})):
        for n in names:
            if n in owner:
                raise StepError("location %r is used by both %s and %s entities: give one of them another location" %
                                (n, owner[n], kind))
            owner[n] = kind


CATALOGUE = os.path.join(WS, "build", "cache", "model_catalog.json")
_CAPABLE = {}


def chaos_capable(model, catalogue=CATALOGUE):
    """R3-f: can a prop of this model be a chaos object? True: a vanilla copy can be destroyed (model_catalog `dmg` > 0) or it is
    the model of a whole vanilla chaos object (schema options chaos_types.json `model`: objects_place builds that object with its
    damage controllers); False: never (objects_place.NotChaos: a plain prop); None: not known (no catalogue, one without `dmg`, a
    model it does not list). Same rule as the editor's ModelCatalog.chaos_capable."""
    if catalogue not in _CAPABLE:
        dmg = {}
        if os.path.exists(catalogue):
            dmg = {e["v"]: e["dmg"] for e in json.load(open(catalogue, encoding="utf-8"))["kinds"]["models"] if "dmg" in e}
        opts = json.load(open(os.path.join(jp.SCHEMA_DIR, "options", "chaos_types.json"), encoding="utf-8"))["options"]             if dmg else []
        _CAPABLE[catalogue] = (dmg, {o["model"] for o in opts if o.get("model")})
    dmg, whole = _CAPABLE[catalogue]
    if model in whole:
        return True
    return None if model not in dmg else dmg[model] > 0


def check(b):
    """R3-e / R3-f pre-check: a chaos prop whose model can never be destroyed is a plain prop in the game (objects_place.NotChaos)."""
    warn = []
    for f in b.of("prop"):
        if f["props"].get("chaos") and chaos_capable(str(f["props"].get("asset", ""))) is False:
            x, z = f["world"].pos[0], f["world"].pos[2]
            warn.append("chaos object %s at (%.0f, %.0f) can never be destroyed: the build places it as a plain prop that counts for no "
                        "settlement. Place a Chaos object instead (Assets > Chaos object)" % (f["props"]["asset"].rsplit("/", 1)[-1], x, z))
    return [], warn


def not_chaos(b, path):
    """The props the build made plain though they have a `chaos` (objects_place's sidecar `path`) and check() did not name."""
    with open(path, encoding="utf-8") as fh:
        rows = json.load(fh).get("plain", [])
    ents = [f for f in b.of("prop") if f["props"].get("chaos")]
    for r in rows:
        x, _, z = r["pos"]
        f = min(ents, key=lambda f: math.dist((f["world"].pos[0], f["world"].pos[2]), (x, z)))
        if chaos_capable(str(f["props"].get("asset", ""))) is not False:
            issue("warning", "props", "chaos object %s at (%.0f, %.0f) can never be destroyed (%s): it is a plain prop in the game and counts for no "
                  "settlement. Place a Chaos object instead (Assets > Chaos object)" % (r["asset"].rsplit("/", 1)[-1], x, z, r["why"]), entity=f["id"], pos=[x, z])


def objects(b):
    """objects_place spec objects of the prop and light entities."""
    num = jp.num
    default = b.loc.get("props", "island_props")
    objs = []
    for f in b.of("prop", "light", *SCENERY):
        w, p = f["world"], f["props"]
        o = {"pos": [num(v) for v in w.pos]}
        if p.get("ground", True):
            o["y"] = "ground"
        if f["kind"] in SCENERY:                               # O3: decal, AO volume, effect emitter, speaker
            o.update(kind=f["kind"], **w.spec(num), **strip(p, "ground", *STREAM))
        elif f["kind"] == "light":
            o.update(kind="light", yaw=num(-w.yaw), **strip(p, "ground", "distant", *STREAM))      # light yaw = compass (0 north, 90 east)
            if distant_lights.light_flag(b, f):                # O6a: has_distant_lod (only when set: default specs keep today's bytes)
                o["distant"] = True
            if w.tilted:                                       # the frame's tilt; props.pitch stays the beam's own
                o.update(frame_pitch=num(w.pitch), frame_roll=num(w.roll))
        else:
            o.update(w.spec(num), **strip(p, "ground", *STREAM))
            models.resolve(b, f, o)                            # S3D-X: asset "project:<name>" -> the imported model's path
            vanilla_collision("props", f, o)
            distant_lights.apply_object_dials(b, f, o)         # O6c: clip / lod_factor of the detail zone (only when not default)
        loc = bucket(f, default)
        if loc != default:                                     # O4; only when set, so default projects keep today's spec bytes
            o["location"] = loc
        objs.append(o)
    return objs


def cutouts(b):
    """The navmesh cutouts file this step writes, or None without props/lights."""
    return b.d("props", b.loc.get("props", "island_props") + "_cutouts.json") if b.of("prop", "light", *SCENERY) else None


def plan(b):
    cx, cz = b.cell
    H = heightmap.H(b)
    check_locations(b)
    objs = objects(b)
    if objs:
        name = b.loc.get("props", "island_props")
        ospec = {"name": name, "folder": b.folder, "index": b.index, "heightmap": H, "cell": [cx, cz], "objects": objs}
        imp = models.entries(b, objs)
        if imp:                                              # S3D-X: models imported from Blender meshes
            ospec["new_imports"] = imp
        prev = b.index_base

        def do_props():
            wj(b.d("props", "objects.json"), ospec)
            b.run("props", ["objects_place.py", "build", b.d("props", "objects.json"), b.stage("props")] +
                  (["--index-from", prev] if prev else []))
            not_chaos(b, b.d("props", name + "_chaos.json"))
        b.step("props", dict(ospec, ground=ground_sig(H, (cx, cz), objs)), ([os.path.join(prev, b.index)] if prev else []) + models.files(imp),
               ["objects_place.py", "population_place.py", "terrain_gen_vanilla.py"], do_props)  # SP: seat_npc lives there
