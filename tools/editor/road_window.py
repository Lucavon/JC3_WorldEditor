"""road_window: the editor's road check on a WINDOW of the layer (RD-7, docs/work-plans/europe-roads.md §6), for layers too big to copy,
and window() (RL-2, docs/research/RL_roads_live.md §3.3): the build's corridor work on any window of a layer, the one function both the
editor's checks (road_check.check_layer) and the live road worker (tools/re/lt_live.py op `roads`) run.

    python -E -P tools/editor/road_window.py <project.jc3proj> --changed ID[,ID...] [--entities FILE] [--layer ID] [--json FILE]

`road_check.py` copies the layer's whole ground and bakes every road: right for an island (1 s), 4.3 GB and about 2 minutes for Europe with 500 roads. This script checks
only the roads the editor says changed (the SEEDS) and the lines that touch them:
  1. the seeds, every road / rail whose box is within TOUCH_M of a seed's, and the roads a seed's junctions name or that name a seed in theirs;
     a neighbour's junctions to roads outside this set are dropped (they are the neighbour's business: its own geometry is not checked here);
  2. the whole 4096 m cells that cover those lines + MARGIN_M, read from the layer's heightmap through a memory map (a window of a few cells, never the whole file);
  3. a one-layer project over that window (origin = the window corner, the entities shifted to it) goes to road_check.check_layer, unchanged: the same flattening,
     bake, junction mapping and road_rules as a build;
  4. the issues are those of the seeds, plus those a seed's change causes on a neighbour (a crossing without a junction). Positions are world metres as always.
Same output as road_check.py, plus {"window": {"cells": [cx0, cz0, nx, nz], "seeds": n, "lines": m}}. The ground is the layer's heightmap: buildings' pads and sculpt are not
in it (the note says so). A change that reaches more than MAX_CELLS cells (a re-import of a whole network) is not checked here: the answer is `ok` with a note, the build checks it.
Falls back to road_check.check_project (the old whole-layer check) when a line is not a plain child of the layer, the layer fades its rim or clamps to the vanilla floor
(`edge_fade` not 0 or `lower` off: its ground is not the file; Earth layers have edge_fade 0 and lower on) or there is not exactly one island layer.
"""
import copy
import json
import math
import os
import shutil
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import road_check as rc  # noqa: E402
from steps.context import WS, jp  # noqa: E402

CURVES = ("road", "rail")
TOUCH_M = 60.0          # two lines whose boxes are this close are neighbours (a corridor is 2 x about 30 m wide)
MARGIN_M = 128.0        # ground around the lines: corridor, shoulder, bank and the rules' sample distance
CELL_M = 4096.0
STEP_M = 2.0
MAX_CELLS = 16          # about 270 MB of ground; the bake needs a few times that


def window(hm, cvs, nets, classes, keys=None, block=None, members=None, rest=None, check=None, rules=True, labels=None, sites=None,
           material=None, spans=None, lines=None):
    """The build's corridor work on a window of a layer: the corridor bake of the blocks `keys`, the corridors (terrain_sites entries) and
    the road rules, on the network as resolved (cvs, nets, classes = r6_track.resolve: the whole network the bake sees, in build order).

    hm: the ground the bake starts from (r6_track.HM: the build's pads.npy, the editor's export, a cell window of the layer heightmap, or
    the live ground pads + sculpt as an Overlay); keys: the blocks to bake ((block row, block col) of `block` nodes; None = every block a
    corridor reaches, as r6_track.py bake); members: {curve index: CorridorMember} of the curves to bake (None = all: BakePlan makes them);
    the bake is exact per block (RD-1), so a block's nodes equal those of the whole bake.
    rest: the nodes outside the baked blocks for the rules (default: the ground itself, which is what a whole bake leaves there; the live
    worker passes the live heightmap). check: names of the roads whose rules run and whose corridors are made (None = every curve); rules:
    False = no rules; labels: per curve its path (corridor names of unnamed curves); sites: the sites dict the corridors go into (default
    empty); material: a factory (baked HM, sites dict) -> road_rules.Material for the VEG test on the generator's weights, or None; spans:
    a list that gets the failing stretches (road_rules); lines: road_rules.Lines of the network kept by the caller (the crossing hint's dense
    lines; default made here when a road fails).

    Returns {"plan", "baked": {key: ((r0, r1, c0, c1), the block's nodes after the bake, float64: the file holds them as float32)}, "hm": the
    HM after the bake (baked blocks over rest, float32 as the file), "sites",
    "corridors": {name: entry}, "errors", "warnings", "roads": number checked}. Prints what r6_track and road_rules print."""
    import r6_track
    import road_rules
    block = block or r6_track.BLOCK
    plan = r6_track.BakePlan(hm, cvs, block, nets=nets, members=members)
    keys = sorted(plan.work) if keys is None else [k for k in sorted(set(keys)) if k in plan.work]
    baked = {}
    for k in keys:
        box, a, _ = plan.bake_block(k)
        baked[k] = (box, a)
    base = hm.a if rest is None else rest
    if isinstance(base, np.ndarray) and not isinstance(base, np.memmap):
        nodes = base.astype(np.float32)                         # a map in memory: the baked file as one array (float32 -> float64 is exact)
        for (r0, r1, c0, c1), a in baked.values():
            nodes[r0:r1, c0:c1] = a                             # what the bake writes (r6_track.BakePlan.run): float32
    else:
        nodes = r6_track.Overlay(base)                          # a memory-mapped or live map: the blocks on top of it, nothing copied
        for (r0, r1, c0, c1), a in baked.values():
            nodes.put(r0, c0, a.astype(np.float32))
    out = hm.with_nodes(nodes)
    which = None if check is None else {k for k, cv in enumerate(cvs) if cv.get("name") in check}
    fresh = r6_track.curve_corridors(cvs, nets, labels or [cv.get("name") for cv in cvs], {}, which)
    sites = dict(sites or {"sites": []})
    sites["corridors"] = [c for c in sites.get("corridors", []) if c["name"] not in fresh] + list(fresh.values())
    res = {"plan": plan, "baked": baked, "hm": out, "sites": sites, "corridors": fresh, "errors": [], "warnings": [], "roads": 0}
    if rules and any(cv.get("kind") == "road" and (check is None or cv.get("name") in check) for cv in cvs):
        mat = material(out, sites) if material else None
        res["errors"], res["warnings"], res["roads"] = road_rules.check_network(out, sites, cvs, nets, classes, spans, mat,
                                                                                  None if check is None else set(check), lines)
    return res


def _box(e, origin):
    pts = e["props"].get("points") or []
    xs = [p[0] + origin[0] for p in pts]
    zs = [p[2] + origin[1] for p in pts]
    return (min(xs), min(zs), max(xs), max(zs)) if pts else None


def _near(a, b, m):
    return a is not None and b is not None and a[0] - m <= b[2] and b[0] - m <= a[2] and a[1] - m <= b[3] and b[1] - m <= a[3]


def _refs(e):
    return {str(j["to"]["road"]) for j in e["props"].get("junctions", []) if isinstance(j, dict) and isinstance(j.get("to"), dict) and j["to"].get("road")}


def select(entities, origin, changed):
    """(seeds, lines, plain): the changed lines, every line to check with them (copies, neighbours' foreign junctions dropped), and whether all of them are plain
    children of the layer (False = the caller falls back to the whole-layer check)."""
    curves = [e for e in entities if e["kind"] in CURVES]
    seeds = [e for e in curves if e["id"] in changed]
    boxes = {e["name"]: _box(e, origin) for e in curves}
    seed_names = {e["name"] for e in seeds}
    names = set(seed_names)
    for e in curves:
        if e["name"] in names:
            continue
        if any(_near(boxes[e["name"]], boxes[s], TOUCH_M) for s in seed_names) or (_refs(e) & seed_names):
            names.add(e["name"])
    for s in seeds:                                              # the roads a seed's own junctions name
        names |= {n for n in _refs(s) if n in boxes}
    lines = []
    for e in curves:
        if e["name"] not in names:
            continue
        e = copy.deepcopy(e)
        if e["name"] not in seed_names and e["props"].get("junctions"):
            e["props"]["junctions"] = [j for j in e["props"]["junctions"] if not (isinstance(j, dict) and isinstance(j.get("to"), dict) and j["to"].get("road")
                                                                                  and j["to"]["road"] not in names)]
        lines.append(e)
    return seeds, lines, True


def window_cells(lines, origin, layer_cells):
    """The whole cells of the layer that cover the lines + MARGIN_M: (cx0, cz0, nx, nz) in layer cells, clamped to the layer."""
    bs = [_box(e, origin) for e in lines]
    bs = [b for b in bs if b]
    x0, z0 = min(b[0] for b in bs) - MARGIN_M, min(b[1] for b in bs) - MARGIN_M
    x1, z1 = max(b[2] for b in bs) + MARGIN_M, max(b[3] for b in bs) + MARGIN_M
    cx0 = max(int(math.floor((x0 - origin[0]) / CELL_M)), 0)
    cz0 = max(int(math.floor((z0 - origin[1]) / CELL_M)), 0)
    cx1 = min(int(math.floor((x1 - origin[0]) / CELL_M)), layer_cells[0] - 1)
    cz1 = min(int(math.floor((z1 - origin[1]) / CELL_M)), layer_cells[1] - 1)
    return cx0, cz0, cx1 - cx0 + 1, cz1 - cz0 + 1


def ground_slice(heightmap_path, layer_cells, cells):
    """The ground of a block of whole cells in the shape of the editor's ground export (`<layer>_ground.npy`, metres above sea, the file's orientation: row 0 = Z max; heightsrc.py
    says Z min in its header, the data says otherwise: tests/test_road_window checks the slice against the export itself): a copy of a window of the memory-mapped file."""
    hm = np.load(heightmap_path, mmap_mode="r")
    per = int(CELL_M / STEP_M)
    cx0, cz0, nx, nz = cells
    rows = hm.shape[0]
    if hm.shape != (layer_cells[1] * per + 1, layer_cells[0] * per + 1):
        raise ValueError("heightmap %s is %s, not the %s cells of the layer" % (heightmap_path, hm.shape, layer_cells))
    r1 = rows - 1 - cz0 * per
    r0 = rows - 1 - (cz0 + nz) * per
    out = np.array(hm[r0:r1 + 1, cx0 * per:(cx0 + nx) * per + 1], dtype=np.float32)          # file orientation (row 0 = Z max), which is also the export's (tested against heightsrc)
    del hm
    return out


def seed_issues(issues, seed_names):
    """The rows of the seeds (the changed lines): their own, the copies on them, those that name a crossing of a seed, and the unnamed ones."""
    keep = []
    for i in issues:
        mentions = any(("it crosses %s there" % s) in str(i.get("msg", "")) for s in seed_names)
        if i.get("name") in seed_names or (i.get("also") and i.get("name") in seed_names) or mentions or not i.get("name"):
            keep.append(i)
    return keep


def _shift(e, dx, dz):
    e = copy.deepcopy(e)
    e["props"]["points"] = [[p[0] + dx, p[1], p[2] + dz] for p in e["props"]["points"]]
    return e


def check_window(path, entities, changed, layer=None, material=False):
    """The result dict (as road_check.check_project) for the changed lines of one project, or None when the window method does not apply (use the old check)."""
    t0 = time.time()
    proj = jp.Project(path)
    lays = [l for l in proj.layers if l.get("kind") == "island" and l.get("enabled", True) and (not layer or l["id"] == layer)]
    if len(lays) != 1:
        return None
    lay = lays[0]
    ents = entities if entities is not None else lay["_entities"]
    if isinstance(ents, dict):
        ents = ents["entities"] if "entities" in ents else ents.get(lay["id"], [])
    t = lay.get("terrain", {})
    if float(t.get("edge_fade", 250.0)) != 0.0 or not t.get("lower", False):   # the rim of an island is faded and its ground is clamped to the vanilla floor by the generator:
        return None                                                            # the file alone is the ground only where edge_fade is 0 and `lower` is on (Earth layers)
    origin = jp.layer_origin(lay)
    lcells = [int(v) for v in lay.get("terrain", {}).get("cells", [1, 1])]
    seeds, lines, _ = select(ents, origin, set(changed))
    if not seeds:
        return {"ok": True, "errors": 0, "warnings": 0, "roads": 0, "note": "nothing to check: none of the changed things is a road or a rail", "issues": [],
                "seconds": round(time.time() - t0, 2), "window": {"cells": [], "seeds": 0, "lines": 0}}
    for e in lines:                                             # a line under a group or turned: the whole-layer check handles it
        if (e.get("parent") or lay["id"]) != lay["id"] or any(float(v) for v in (e.get("pos") or [0, 0, 0])) or float(e.get("yaw") or 0):
            return None
    cells = window_cells(lines, origin, lcells)
    res = {"ok": True, "errors": 0, "warnings": 0, "roads": len(seeds), "note": None, "issues": [], "bores": [], "window": {"cells": list(cells), "seeds": len(seeds), "lines": len(lines)}}
    if cells[2] * cells[3] > MAX_CELLS:
        res["note"] = ("%d lines changed over %d x %d cells: too much to check here, the build checks them (Play)" % (len(seeds), cells[2], cells[3]))
        res["seconds"] = round(time.time() - t0, 2)
        return res
    hm_rel = lay.get("terrain", {}).get("heightmap", "heightmap.npy")
    hm_path = hm_rel if os.path.isabs(hm_rel) else os.path.join(lay["_dir"], hm_rel)
    try:
        ground = ground_slice(hm_path, lcells, cells)
    except (OSError, ValueError) as e:
        res["note"] = "no ground to check on: %s" % e
        res["seconds"] = round(time.time() - t0, 2)
        return res
    # a one-layer project over the window
    scratch = os.path.join(WS, "build", "road_check", "window_%d" % os.getpid())
    shutil.rmtree(scratch, ignore_errors=True)
    bdir = os.path.join(scratch, "build")
    wx, wz = origin[0] + cells[0] * CELL_M, origin[1] + cells[1] * CELL_M
    sub = copy.deepcopy(lay)
    sub["origin"] = [wx, wz]
    sub.setdefault("terrain", {})["cells"] = [cells[2], cells[3]]
    sub["_dir"] = scratch
    os.makedirs(os.path.join(bdir, "editor"))
    np.save(os.path.join(bdir, "editor", sub["id"] + "_ground.npy"), ground)
    with open(os.path.join(bdir, "editor", sub["id"] + "_ground.npy.json"), "w") as fh:
        json.dump({"cells": [cells[2], cells[3]]}, fh)
    proj.meta.setdefault("build", {})["out"] = os.path.relpath(bdir, WS).replace("\\", "/")
    proj.layers = [sub]
    dx, dz = origin[0] - wx, origin[1] - wz
    sub_ents = [_shift(e, dx, dz) for e in lines]
    try:
        issues, n, note = rc.check_layer(proj, sub, sub_ents, material, tmp=os.path.join(scratch, "work"))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    keep = seed_issues(issues, {e["name"] for e in seeds})
    own = [i for i in keep if not i["also"]]
    res["issues"] = keep
    seed_names = {e["name"] for e in seeds}
    res["bore_roads"] = sorted(seed_names)
    res["bores"] = [b for b in getattr(issues, "bores", []) if b.get("road") in seed_names]      # RD-11: the changed roads' tunnels (the rest stays as the last answer had it)
    res["errors"] = sum(1 for i in own if i["severity"] == "error")
    res["warnings"] = len(own) - res["errors"]
    res["ok"] = res["errors"] == 0
    res["note"] = ((note + "; ") if note else "") + "checked on the layer's heightmap (no buildings' pads, no sculpt), %d lines in %d cells" % (len(lines), cells[2] * cells[3])
    res["seconds"] = round(time.time() - t0, 2)
    return res


def main(argv):
    opts, pos, it = {}, [], iter(argv)
    for a in it:
        if a in ("--entities", "--layer", "--json", "--changed"):
            opts[a] = next(it)
        elif a == "--material":
            opts[a] = True
        else:
            pos.append(a)
    if len(pos) != 1 or "--changed" not in opts:
        sys.exit(__doc__)
    ents = json.load(open(opts["--entities"], encoding="utf-8")) if "--entities" in opts else None
    changed = [c for c in opts["--changed"].split(",") if c]
    res = check_window(pos[0], ents, changed, opts.get("--layer"), "--material" in opts)
    if res is None:
        res = rc.check_project(pos[0], ents, opts.get("--layer"), "--material" in opts)
        res["window"] = None
    text = json.dumps(res, ensure_ascii=False)
    if "--json" in opts:
        open(opts["--json"], "w", encoding="utf-8").write(text)
        for i in res["issues"]:
            if not i["also"]:
                print("  %s: %s" % (i["severity"].upper(), i["msg"]))
        print("road check (window): %d roads, %d errors, %d warnings (%.1f s)" % (res["roads"], res["errors"], res["warnings"], res["seconds"]))
    else:
        print(text)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
