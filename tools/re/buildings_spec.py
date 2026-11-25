"""Buildings for an island: picks vanilla buildings, works out their footprints and writes the pad/clearing sites
(terrain_sites.py) and the clone spec (location_clone.py build) so the two always agree.

Usage (from workspace/): python tools/re/buildings_spec.py <buildings_in.json> <heightmap> <out_dir>
  -> <out_dir>/sites.json, <out_dir>/buildings.json
The editor build (tools/editor/build.py) writes buildings_in.json from a project's `building` entities (world coordinates).

buildings_in.json: {"cell": [cx, cz] (LOD 12 cell of the heightmap: the origin cell), "hm_range": "-200,800" (optional),
  "extent": {"cells": [nx, nz], "edge_fade": m, "lower": bool, "base": "vanilla", "vanilla": grid.npy} (optional, T2: the
  layer's extent; base vanilla = the heightmap is a diff on that decoded vanilla ground),
  "folder": "locations/world_locations/jc3mod_island/", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
  "buildings": [building, ...]}
Each building: a vanilla location, a selection (source xz box + file-name regex), where it goes (`at`: world x, z) and
which way it faces (`axis`: the building's long axis on the island, degrees from +X towards +Z). The pad is the footprint
(union of the selected instances' AABBs, measured along the axis) plus `margin`; its height is the median ground under it
(or `pad_y`, world Y, when given); the building's ground point (`ground_y`: the source's ground level) lands on the pad.
Example (the hm_v4 church): {"name": "island_church", "source": "locations/region_02/civilian/town_01/town_01",
  "boxes": [[-425, 2325, -378, 2378]], "match": "^romanesque_", "src_axis": [[-410.3, 2343.9], [-391.9, 2362.6]],
  "ground_y": 1133.1, "at": [-10116, 1892], "axis": 60, "margin": 4, "blend": 18, "clear": 22}
"""
import json
import math
import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import location_clone as lc  # noqa: E402
import rbm  # noqa: E402
import terrain_gen  # noqa: E402
import terrain_sites  # noqa: E402

def mesh_box(store, loc, lod):
    """Local bounding box of a model's first LOD mesh (RBM header), from the location's bundles or, for models a patch moved
    to top-level files (e.g. rural_core_building_a_01 in patch_win64/game4, in neither bundle), from the archives."""
    by = {n: d for ext in (".nl", ".fl") for n, d, _ in loc.b[ext] if d is not None}
    get = lambda p: by[p] if p in by else store.read(p)[2]
    for line in get(lod).decode("latin-1").splitlines():
        line = line.strip()
        if line.endswith(".rbm"):
            return rbm.header(get(line))["bbox"]
    raise KeyError(lod)


def footprint(store, b):
    """Selected instances' oriented boxes (mesh bbox x instance matrix) in the source's axis frame -> (centre xz in the source,
    length, width, axis angle)."""
    loc = lc.Location(store, b["source"])
    mn, mf, _, _ = loc.statics()
    rx = re.compile(b["match"])
    (ax, az), (bx, bz) = b["src_axis"]
    a = math.atan2(bz - az, bx - ax)
    u, v = np.array([math.cos(a), math.sin(a)]), np.array([-math.sin(a), math.cos(a)])
    pts = []
    for m in (mn, mf):
        for i in range(len(m["idx"])):
            p = m["mats"][i][3]
            if lc.in_boxes(p, b["boxes"]) and rx.search(m["names"][m["idx"][i]].rsplit("/", 1)[1]):
                bb = mesh_box(store, loc, m["names"][m["idx"][i]])
                c = np.array([[x, y, z, 1] for x in (bb[0], bb[3]) for y in (bb[1], bb[4]) for z in (bb[2], bb[5])])
                w = c @ m["mats"][i].astype(np.float64)
                pts += [(p[0], p[2]) for p in w]
    pts = np.array(pts, float)
    pu, pv = pts @ u, pts @ v
    cu, cv = (pu.min() + pu.max()) / 2, (pv.min() + pv.max()) / 2
    centre = cu * u + cv * v
    return centre, pu.max() - pu.min(), pv.max() - pv.min(), math.degrees(a)


def ground(spec, hm):
    """H(x, z) the pads are measured on: the layer's heightmap over its extent (T2: "extent" {cells, edge_fade, lower, base,
    vanilla}; the same heightfield terrain_sites.bake builds, so a pad's median ground is the bake's): a vanilla-base layer =
    the decoded vanilla ground + the layer's diff (terrain_sites.EditedVanilla). No extent = one cell, today's call."""
    if spec.get("sculpt"): return terrain_sites.spec_source(spec, hm)     # H1: + sculpt delta tiles, the bake's own constructor
    cell, hr, ex = spec["cell"], spec.get("hm_range", "-200,800"), spec.get("extent") or {}
    if not ex:
        return terrain_gen.heightfield(cell[0], cell[1], heightmap=hm, hm_range=hr)
    cells, fade = tuple(ex.get("cells", (1, 1))), ex.get("edge_fade", terrain_gen.FADE)
    if ex.get("base") == "vanilla":
        return terrain_sites.EditedVanilla(hm, ex["vanilla"], cell[0], cell[1], cells, fade, hr)
    return terrain_gen.heightfield(cell[0], cell[1], heightmap=hm, hm_range=hr, cells=cells, fade=fade,
                                   lower=bool(ex.get("lower")))


def main(argv):
    if len(argv) != 3:
        sys.exit(__doc__)
    spec_path, hm, out = argv
    spec = json.load(open(spec_path))
    cell = spec["cell"]
    os.makedirs(out, exist_ok=True)
    store = lc.store_for(spec)       # HL-4: + the house library when a building is a library unit
    sites, items = [], []
    for b in spec["buildings"]:
        c, L, W, src_deg = footprint(store, b)
        sites.append({"name": b["name"], "x": b["at"][0], "z": b["at"][1], "yaw": b["axis"], "length": round(L + 2 * b["margin"], 1),
                      "width": round(W + 2 * b["margin"], 1), "y": b.get("pad_y"), "blend": b["blend"], "clear": b["clear"],
                      "building": [round(L, 2), round(W, 2)]})
        # location_clone yaw turns +X towards -Z: an axis at src_deg (from +X towards +Z) ends at src_deg - yaw
        items.append({"name": b["name"], "source": b["source"], "boxes": b["boxes"], "match": b["match"],
                      "pivot": [round(float(c[0]), 2), b["ground_y"], round(float(c[1]), 2)], "yaw": round(src_deg - b["axis"], 2),
                      **{k: b[k] for k in ("contents", "content_margin", "content_exclude", "content_keep", "distances",
                                                "near_distance", "far_distance", "unit", "row_source") if k in b}})
        print(f"{b['name']}: footprint {L:.1f} x {W:.1f} m, source axis {src_deg:.1f} deg, centre {np.round(c, 1).tolist()}")
    st = terrain_sites.Sites.__new__(terrain_sites.Sites)
    st.cell, st.sites = list(cell), sites
    st.resolve(ground(spec, hm))
    for s, it in zip(sites, items):
        it["target"] = [s["x"], s["y"], s["z"]]
        print(f"  {s['name']}: pad {s['length']} x {s['width']} m at Y {s['y']}, yaw {it['yaw']}")
    json.dump({"cell": list(cell), "sites": sites}, open(os.path.join(out, "sites.json"), "w"), indent=1)
    json.dump({"folder": spec["folder"], "index": spec["index"], "items": items,
               **({"library": spec["library"]} if spec.get("library") else {})}, open(os.path.join(out, "buildings.json"), "w"), indent=1)
    print(f"wrote {out}/sites.json, {out}/buildings.json")


if __name__ == "__main__":
    main(sys.argv[1:])
