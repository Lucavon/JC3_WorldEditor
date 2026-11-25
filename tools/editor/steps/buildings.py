"""Step buildings: footprints, pads (sites.json) and the clone spec (buildings_spec.py)."""
import json
import os

from .context import StepError, jp, wj, WS
from . import heightmap

NAME = "buildings"
HOUSE_LIB = os.path.join(WS, "build", "house_lib")  # HL-3 library (tools/re/house_lib.py export)


def unit_source(uid, lib=HOUSE_LIB):
    """HL-4: a `unit` building's clone fields from the library unit (its location at the unit origin, ground point (0, 0, 0),
    vanilla orientation), so the building is a copy of the whole unit: no box / regex selection."""
    p = os.path.join(lib, "units", uid + ".json")
    if not os.path.isfile(p):
        raise StepError("buildings: house unit %r is not in the library %s (python tools/re/house_lib.py export)" % (uid, lib))
    u = json.load(open(p))
    return {"source": u["location"], "boxes": [[-1000.0, -1000.0, 1000.0, 1000.0]], "match": "", "src_axis": [[0, 0], [1, 0]],
            "ground_y": 0.0, "unit": True, "row_source": u["source"]}, p


def plan(b):
    num = jp.num
    cx, cz = b.cell
    bl, units = [], []
    for f in b.of("building"):
        p = f["props"]
        w = f["world"]
        if w.tilted:
            raise StepError("buildings: %s has a tilted frame (tilt/roll); a building stands on a level pad" % f["name"])
        if p.get("unit"):
            src, up = unit_source(p["unit"])
            units.append(up)
        else:
            if not p.get("source"):
                raise StepError("buildings: %s needs a house type (unit) or a vanilla source (Copy of + Boxes + Match)" % f["name"])
            src = {"source": p["source"], "boxes": p["boxes"], "match": p["match"], "src_axis": p["src_axis"], "ground_y": p["ground_y"]}
        e = dict(src, **{"name": f["name"], "at": [num(w.pos[0]), num(w.pos[2])], "axis": num(-w.yaw),
                         "margin": p.get("margin", 3), "blend": p.get("blend", 14), "clear": p.get("clear", 16)})
        if p.get("pad_y") is not None:
            e["pad_y"] = p["pad_y"]
        for k in ("contents", "content_margin", "content_exclude", "content_keep"):          # O2: only when set, so shell buildings keep today's spec bytes
            if p.get(k) is not None and not (k == "contents" and p[k] == "shell"):
                e[k] = p[k]
        for k in ("near_distance", "far_distance"):                                           # O4: likewise
            if p.get(k) is not None:
                e[k] = p[k]
        if p.get("distances", "source") != "source":
            e["distances"] = p["distances"]
        bl.append(e)
    bspec = {"cell": [cx, cz], "hm_range": b.hm_range, "folder": b.folder, "index": b.index, "buildings": bl}
    if units:                                # HL-4: library units (absent = today's spec bytes)
        bspec["library"] = HOUSE_LIB
    # T2 extent (multi-cell island, vanilla base): pads are measured on the same ground the heightmap bake uses; on a vanilla
    # base that is the decoded vanilla ground (terrain_gen_vanilla.py grid) + the layer's diff. Only when not the default, so
    # single-cell projects keep today's spec bytes
    ex = {k: v for k, v in heightmap.extent(b).items() if k != "paint"} if bl else {}
    vanilla = b.d("buildings", "vanilla.npy")
    if ex:
        bspec["extent"] = dict(ex, **({"vanilla": vanilla} if ex.get("base") == "vanilla" else {}))
    sdir, tiles = heightmap.sculpt(b) if bl else (None, [])
    if sdir:                                 # H1: pads are measured on the sculpted ground (absent = today's spec bytes)
        bspec["sculpt"] = sdir

    def do_buildings():
        wj(b.d("buildings", "buildings_in.json"), bspec)
        if bl and ex.get("base") == "vanilla":
            b.run("buildings", ["terrain_gen_vanilla.py", "grid", vanilla, cx, cz, "--cells", "%d,%d" % tuple(ex.get("cells", [1, 1])),
                                "--res", b.t.get("bake_res", 2049), "--cache", b.d("buildings", "vanilla_patches"),
                                "--jobs", b.jobs] + (["--view", ex["world"]["view"]] if ex.get("world") else []),   # B1d world base
                  log="vanilla_grid")
        if bl:
            b.run("buildings", ["buildings_spec.py", b.d("buildings", "buildings_in.json"), b.png, b.d("buildings")])
        else:
            wj(b.d("buildings", "sites.json"), {"cell": [cx, cz], "sites": []})
            wj(b.d("buildings", "buildings.json"), {"folder": b.folder, "index": b.index, "items": []})
    b.step("buildings", bspec, [b.png] + tiles + units, ["buildings_spec.py"] + (["terrain_gen_vanilla.py"] if ex.get("base") == "vanilla" else []),
           do_buildings)
