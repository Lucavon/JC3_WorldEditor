"""Step heightmap: pads baked into the raw heightmap (terrain_sites.py), then rail/road corridors (r6_track.py bake);
corridors into the sites. H(b), S(b) and curves(b) are what the later steps read.

Extent (T2, extent(b)): `terrain.cells` [nx, nz] (an island over several LOD 12 cells; the heightmap covers them edge to edge),
`terrain.edge_fade` (m before the outer border that fade to the old ground; 0 = none), `terrain.lower` (keep heights below the
vanilla seabed), `terrain.base` "vanilla" (the heightmap is a signed diff in metres on the game's own ground, decoded by
terrain_gen_vanilla.py grid; the terrain step then edits the vanilla patches in place), or "world" (B1d: the same diff on the
installed world without this project, i.e. the merge view of `terrain.world_profile`, so a bridge project can shape the banks of
other projects' islands; world_base()). Anything but the defaults makes the bake write an extent sidecar next to heightmap.npy
that every tool reading it picks up (terrain_gen.extent_spec).

Sculpt (H1, docs/brush-design.md §3.3): the layer's `sculpt/<i>_<j>.npy` delta tiles (sculpt(b)) are added to the source in
the bake (and in the buildings step's pad ground); after the bake, terrain_locked.py writes `locked.png` (pads, corridor
beds, edge fade band) for the editor's height brush.

Roads / rails only (RL-8, docs/research/RL_roads_live.md §4 "Settle"): `settle.json` records what the outputs were last made from (the
step's inputs and its stamp parts: tool and input-file digests), written once every output is that of those inputs. When only the curves
differ from it, the step keeps pads.npy (and the vanilla grid), re-bakes only the blocks whose corridor work changed (r6_track.py bake
--from), draws locked.png again only round the changed corridors (terrain_locked.py --from) and checks the road rules only on the roads a
change can reach (road_rules.py --from, every road's answers in `road_rules.json`); the corridors (0.2 s for Europe's 509) are made as
always. Every output has the bytes of the whole step, and the rule messages are the same."""
import json
import os
import re
import shutil

from . import context
from .context import WS, StepError, jp, wj, worldlayout
import sharedfile  # noqa: E402  (tools/re: on the path through context)

FADE = 250.0
BAKE_JOBS = 2                               # processes the corridor bake shares its blocks among at most (r6_track bake --jobs); the bytes do not depend on it
STYLE_KEYS = ("palette", "species", "treeline", "beach", "climate")      # the generator style keys that decide the ground material under a road
LOCKED_NODES = 1 << 26                      # locked.png keeps the bake's resolution up to this many nodes (8,192^2), then halves it (W0a)
PROFILE_DIP, PROFILE_KINK = 0.05, 0.06      # m, m per m: r6_track.struct_profile limits past a bridge's end caps (round 5)

NAME = "heightmap"


def failed(msg, entity, pos=None):
    """A StepError for an entity's problem, with its C1 `@issue` line (map pin) printed first."""
    context.issue("error", NAME, msg, entity=entity, pos=pos)
    return StepError(msg)


def H(b):
    """The baked heightmap every terrain tool reads."""
    return b.d("heightmap", "heightmap.npy")


def S(b):
    """The sites (pads + corridors)."""
    return b.d("heightmap", "sites.json")


def curves(b):
    """[(flat entity, curve spec, curve json path)] of the rail and road entities (pda and tracks read them too)."""
    if "curves" not in b.shared:
        num = jp.num
        cs = []
        rr = b.of("rail", "road")
        for f in rr:
            p = f["props"]
            if f["world"].tilted:
                raise failed("%s %s: tilted frame (tilt/roll); curve points carry world heights" % (f["kind"], f["name"]), f["name"])
            cv = {"kind": f["kind"], "name": f["name"], "points": [[num(v) for v in f["world"].point(q)] for q in p["points"]],
                  "segments": p["segments"], "shoulder": p["shoulder"]}
            if "half_width" in p:                         # roads: absent = the preset's mesh half width (r6_track.curve_half_width)
                cv["half_width"] = p["half_width"]
            cv.update({k: p[k] for k in ("bed", "corridor", "closed", "junctions", "terrain") if k in p})
            if f["kind"] == "road" and p.get("tunnels", "auto") != "auto":     # RD-11: absent = auto (r6_track.curve_tunnels)
                cv["tunnels"] = p["tunnels"]
            if f["kind"] == "road":                       # the strip is derived from the preset's width (road rules)
                cv.update({k: p[k] for k in ("preset", "width_scale", "width_scales", "banking", "bankings") if k in p})
                if p.get("pins") and cv.get("terrain") == "follow":       # points held on a level (r6_track.pinned)
                    cv["pins"] = [[num(v) for v in f["world"].point(q)] for q in p["pins"]]
            if f["kind"] == "rail":
                # track-bed material (docs/roads.md §6): absent = the schema default (asphalt), except in legacy projects
                # (hm_island's installed build keeps the bare-rock bed until the rail says otherwise)
                gm = p.get("ground_material", "rock" if b.names.legacy else "asphalt")
                if gm != "rock":
                    cv["ground_material"] = gm
            cs.append((f, cv, b.d("heightmap", "%s.curve.json" % f["name"])))
        text = sculpt3d_text(b)
        if text:                                          # a road the layer's 3D sculpt reaches follows its floors (a bore floor, not the
            import sculpt3d_surface                       # hill over it) and gets its bed there: the log's digest in its spec, so a stroke
            sculpt3d_surface.mark([cv for _, cv, _ in cs], text)     # there makes the settle follow it again (curves-only, RL-8)
        from . import bridges                             # B1 / C4: curves that cross a bridge deck are laid on it
        sts = bridges.structures(b)
        if sts:
            import r6_track
            by = {}
            for s in sts:
                by.setdefault(s["road"], []).append(s)
            maps = {}
            for k, (f, cv, cp) in enumerate(cs):
                if f["name"] in by:
                    try:
                        cv = r6_track.lay_on_structures(cv, by[f["name"]])
                    except ValueError as e:
                        raise failed("heightmap: %s" % e, f["name"])
                    maps[f["name"]] = cv.pop("_point_map")
                    cs[k] = (f, cv, cp)
                    for br, side, dip, kink in r6_track.struct_profile(cv):     # round 5: smooth past each cap
                        if dip > PROFILE_DIP or kink > PROFILE_KINK:
                            context.issue("warning", NAME, "road %s past end %s of bridge %s: the surface dips %.2f m / bends %.3f m per m "
                                          "(the bank does not meet the bridge's end cap smoothly)" % (f["name"], side.upper(), br, dip, kink),
                                          entity=f["name"])
            for f, cv, cp in cs:                          # other roads' junctions onto a laid road: its new point indices
                for jn in cv.get("junctions") or []:
                    to = jn.get("to") or {}
                    m = maps.get(to.get("road"))
                    if m and isinstance(to.get("point"), int) and not isinstance(to.get("point"), bool):
                        new = m["map"][to["point"] % m["n0"]]
                        if new is None:
                            raise failed("heightmap: %s %s: its junction joins %s at a point on a bridge deck" % (
                                f["kind"], f["name"], to["road"]), f["name"])
                        to["point"] = new
        b.shared["curves"] = cs
    return b.shared["curves"]


def sculpt3d_text(b):
    """The layer's own 3D sculpt log as text ("" when it has none or it is off: steps/sculpt3d.log_path), read once per build."""
    if "sculpt3d_text" not in b.shared:
        from . import sculpt3d
        p = sculpt3d.log_path(b)
        text = ""
        if p:
            with open(p, encoding="utf-8") as fh:
                text = fh.read()
        b.shared["sculpt3d_text"] = text
    return b.shared["sculpt3d_text"]


def tunnels(b):
    """RD-11: the road tunnels' 3D-sculpt strokes this step derives (r6_track.py bores; empty or absent = none)."""
    return b.d("heightmap", "tunnels.jsonl")


def beds(b):
    """The strokes that plane the roads' strips into sculpted ground (r6_track.py bores --beds; empty or absent = none)."""
    return b.d("heightmap", "beds.jsonl")


def road_style(b):
    """The part of the layer's generator style (steps/terrain.py style()) that decides the ground material under a road, for the road
    rules' VEG check (RD-3): {} when the layer has no roads, a vanilla / world base, or none of it (the rules then run on the generator's own constants and the
    stamp has no style key). Dials that do not change a material (tree density, small plants, audio) stay out, so editing them does not
    re-run the step."""
    if not any(f["kind"] == "road" for f, _, _ in curves(b)):
        return {}
    if extent(b).get("base") == "vanilla":                   # a vanilla / world-base layer keeps the game's own materials: terrain.plan never calls style() for it, and beach() / climate() refuse it
        return {}
    from . import terrain
    st = terrain.style(b)
    return {k: st[k] for k in STYLE_KEYS if k in st}


def pad_sites(b):
    """PAD: the `pad` entities as terrain_sites sites (flat rectangle + yaw, no building): [] without pads (the builds stay
    byte-identical). yaw is the building convention (the long axis from +X towards +Z = -entity yaw)."""
    num = jp.num
    out = []
    for f in b.of("pad"):
        p, w = f["props"], f["world"]
        if w.tilted:
            raise failed("heightmap: pad %s has a tilted frame (tilt/roll); a pad is level" % f["name"], f["name"],
                         (w.pos[0], w.pos[2]))
        size = p.get("size", [30, 20])
        s = {"name": f["name"], "x": num(w.pos[0]), "z": num(w.pos[2]), "yaw": num(-w.yaw), "length": size[0], "width": size[1],
             "y": p.get("pad_y"), "blend": p.get("blend", 10), "clear": p.get("clear", 8)}
        if p.get("surface", "asphalt") != "dirt":
            s["surface"] = p.get("surface", "asphalt")
        shape = p.get("shape", "rect")
        if shape != "rect":                                            # ST-6: no shape key = the rectangle, bytes as before
            if shape not in ("rounded", "ellipse", "hexagon"):
                raise failed("heightmap: pad %s has shape %r (rect, rounded, ellipse or hexagon)" % (f["name"], shape), f["name"],
                             (w.pos[0], w.pos[2]))
            s["shape"] = shape
            if shape == "rounded":
                s["corner"] = p.get("corner", 0.25)
        out.append(s)
    return out


def extent(b):
    """The layer's non-default extent rules {cells, edge_fade, lower, base, paint}, guarded ({} = one cell as always)."""
    if "extent" in b.shared:
        return b.shared["extent"]
    t, out = b.t, {}
    cells = t.get("cells", [1, 1])
    cx, cz = b.cell
    n = worldlayout.cells()                                    # LOD 12 cells per world side: 8 in vanilla (W0a: up to 16 at 65 km)
    if (not isinstance(cells, (list, tuple)) or len(cells) != 2 or not all(isinstance(v, int) and not isinstance(v, bool) for v in cells)
            or min(cells) < 1 or cx + cells[0] > n or cz + cells[1] > n):
        raise StepError("terrain.cells = %r: [nx, nz] whole LOD 12 cells from the origin, inside the %d x %d world (origin cell %d,%d)"
                        % (cells, n, n, cx, cz))
    if list(cells) != [1, 1]:
        out["cells"] = [int(v) for v in cells]
    fade = t.get("edge_fade", FADE)
    if isinstance(fade, bool) or not isinstance(fade, (int, float)) or not 0 <= fade:
        raise StepError("terrain.edge_fade = %r: metres 0..1024 before the outer border over which the heightmap fades to the old "
                        "ground (0 = none: the heightmap must meet the neighbouring vanilla ground itself)" % (fade,))
    if float(fade) != FADE:
        out["edge_fade"] = float(fade)
    low = t.get("lower", False)
    if not isinstance(low, bool):
        raise StepError("terrain.lower = %r: true or false" % (low,))
    base = t.get("base", "seabed")
    if base not in ("seabed", "vanilla", "world"):
        raise StepError("terrain.base = %r: seabed (new terrain over the sea floor), vanilla (a diff on the game's own land) or "
                        "world (a diff on the installed world, other projects' islands included)" % (base,))
    if low:
        if base != "seabed":
            raise StepError("terrain.lower: a %s-base layer already raises and lowers (its heightmap is a signed diff)" % base)
        out["lower"] = True
    if base != "seabed":
        out["base"] = "vanilla"           # world (B1d) = the vanilla-base edit on the merge view's patches / tiles
    if base == "world":
        out["world"] = world_base(b, out.get("cells", [1, 1]))
    paint = t.get("paint") or []
    if paint:
        if base == "seabed":
            raise StepError("terrain.paint: only on a vanilla-base layer (an island paints by terrain.palette)")
        import terrain_gen
        ok_ids = set(int(k) for k in terrain_gen.material_table())
        for p in paint if isinstance(paint, list) else [None]:
            if (not isinstance(p, dict) or not isinstance(p.get("material"), int) or p["material"] not in ok_ids
                    or not isinstance(p.get("mask"), str) or not os.path.exists(b.proj.layer_file(b.layer, p["mask"]))
                    or not 1 <= p.get("weight", 6) <= 7):
                raise StepError("terrain.paint entry %r: {material: a vanilla material id (terrain_gen_materials.json), mask: a "
                                "greyscale PNG in the layer folder over the extent (>= 50 %% = painted), weight: 1..7 (default 6)}" % (p,))
        out["paint"] = [{"material": p["material"], "mask": b.proj.layer_file(b.layer, p["mask"]), "weight": p.get("weight", 6)}
                        for p in paint]
    # buildings and their landmarks work on any extent (O3b): buildings_spec measures the pads on the same ground as the bake
    b.shared["extent"] = out
    return out


WORLD_FILE = "world_base.json"        # out/: the merge-view files a world-base layer was built on (B1d; publish -> mod.json base)
_WORLD_RX = re.compile(r"^(?:terrain/jc3/patches/patch_(\d\d)_(\d\d)_(\d\d)\.streampatch|ai/tiles/(\d+)_(\d+)\.navmeshc)$")


def world_base(b, cells):
    """B1d, terrain.base "world" (D2 a): the installed world without this project = the merge view of terrain.world_profile
    (mergeinstall.view: merge(vanilla, profile minus this project), cached), refreshed here. Returns {profile, root, view,
    files}: files = {path: "<mod>@<sha1>"} of every terrain patch (LOD 9-12) and navmesh tile of the extent that another
    project ships in that view (absent = vanilla's copy is the base). The terrain / navmesh steps read the patches and tiles
    through the view; the record goes into the step stamps (another project's change rebuilds this one) and, as
    out/world_base.json, into mod.json `base` at publish, so the merger can tell when it went stale."""
    import mergeinstall
    t = b.t
    prof, root = t.get("world_profile", mergeinstall.DEFAULT_PROFILE), t.get("world_root")
    if not isinstance(prof, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", prof):
        raise StepError("terrain.world_profile = %r: the name of a merger profile (special-mods/profiles/<name>.json)" % (prof,))
    if root is not None:
        if not isinstance(root, str) or not root:
            raise StepError("terrain.world_root = %r: a game folder (or stand-in) holding special-mods/" % (root,))
        root = os.path.normpath(os.path.join(WS, root))
        if not os.path.isdir(os.path.join(root, "special-mods")):
            raise StepError("terrain.world_root %s: no special-mods folder there" % root)
    lines = []
    try:
        st = mergeinstall.view(b.proj.name, prof, root=root, log=lines.append)
    except (SystemExit, Exception) as e:          # MergeError (missing profile, failed merge) or a refused view
        raise StepError("terrain.base world: the merge view of profile %s failed: %s" % (prof, e))
    rep = json.load(open(os.path.join(os.path.dirname(st), "_reports", prof + ".json"), encoding="utf-8"))
    cx, cz = b.cell
    files = {}
    for e in rep["paths"]:
        m = _WORLD_RX.match(e["path"].lower())
        if not m:
            continue
        if m.group(1):
            n = 1 << (int(m.group(1)) - 9)             # LOD 9 = 8 patches per cell side, LOD 12 = 1
            x, z, per = int(m.group(2)) * n, int(m.group(3)) * n, 8
        else:
            x, z, per = int(m.group(4)), int(m.group(5)), 8
        if cx * per <= x < (cx + cells[0]) * per and cz * per <= z < (cz + cells[1]) * per:
            files[e["path"].lower()] = "%s@%s" % (e["winner"], e["sha1"])
    print("  heightmap: world base = profile %s without %s: %d patch / tile file(s) of other projects in the extent" % (
        prof, mergeinstall.mod_name(b.proj.name), len(files)), flush=True)
    return {"profile": prof, "root": root, "view": st, "files": dict(sorted(files.items()))}


def sculpt(b):
    """(sculpt dir, [tile paths inside the extent]) of the layer (H1); (None, []) when it has no tiles. Bad tiles fail the
    build; tiles outside the extent are reported and ignored."""
    if "sculpt" in b.shared:
        return b.shared["sculpt"]
    import terrain_sculpt
    d = b.proj.layer_file(b.layer, "sculpt")
    cells = extent(b).get("cells", [1, 1])
    err, warn = terrain_sculpt.check(d, cells)
    for w in warn:
        print("  heightmap: warning: " + w, flush=True)
    if err:
        raise StepError("sculpt tiles: " + "; ".join(err))
    tiles = terrain_sculpt.inputs(d, cells)
    b.shared["sculpt"] = (d, tiles) if tiles else (None, [])
    return b.shared["sculpt"]


BAKE = "bake.json"          # what terrain_sites.py bake was called with (do_heightmap)


def stage_sculpt(b, tiles):
    """The layer's sculpt tiles copied to work/heightmap/sculpt (None without tiles): the bake reads the copy, so a stroke saved during the build
    cannot mix two sculpts, and the live worker knows the sculpt the game's files were made with after the editor has saved newer strokes."""
    d = b.d("heightmap", "sculpt")
    shutil.rmtree(d, ignore_errors=True)
    if not tiles:
        return None
    os.makedirs(d, exist_ok=True)
    for p in tiles:
        shutil.copyfile(p, os.path.join(d, os.path.basename(p)))
    return d


_RULE_LINE = re.compile(r"^\s*(warning|ERROR): (.*)$")
_RULE_WHO = re.compile(r"^(?:road|rail) ([^\s:]+)")
_RULE_AT = re.compile(r"\((-?\d+(?:\.\d+)?), (-?\d+(?:\.\d+)?)\)")


def rule_issues(text, step="heightmap"):
    """C1 `@issue` lines for road_rules.py's warning / ERROR lines ("road <name>: rule ...: ... at (x, z) ..."): entity = the
    road's name, pos = the first (x, z) the message names (None when it names none)."""
    for l in text.splitlines():
        m = _RULE_LINE.match(l)
        if not m:
            continue
        msg = m.group(2).strip()
        who, at = _RULE_WHO.match(msg), _RULE_AT.search(msg)
        context.issue("error" if m.group(1) == "ERROR" else "warning", step, msg, entity=who.group(1) if who else None,
                      pos=(float(at.group(1)), float(at.group(2))) if at else None)


def road_rules_check(text, rc):
    """Step check of tools/re/road_rules.py: its error lines are the message; warnings stay in the log. Both become C1
    `@issue` lines (map pins)."""
    rule_issues(text)
    for l in text.splitlines():
        if "warning:" in l:
            print("  heightmap:" + l, flush=True)
    if rc == 0 and "ROAD RULES OK" in text:
        return None
    return "\n".join(l.strip() for l in text.splitlines() if "ERROR" in l or "ROAD RULES" in l) or "road_rules.py exit %d" % rc


SETTLE = "settle.json"          # {"parts": stamp parts, "inputs": the step's inputs} the outputs were last made from (RL-8)
RULES = "road_rules.json"       # every road's rule answers of that run (road_rules.py --json)
CHANGES = "changes.json"        # what a curves-only run changed (r6_track.py bake --changes), read by the rules and locked.png
WAS = "was"                     # the last run's curve files during a curves-only run


def take_state(path):
    """The SETTLE record of the last run, removed from disk: a run that stops half way leaves none (the next one redoes everything)."""
    try:
        with open(path, encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        st = None
    if os.path.exists(path):
        os.remove(path)
    return st


def curves_only(last, hspec, parts, need):
    """None when the outputs can be redone for the changed curves only (RL-8), else why not: `last` = the SETTLE record, parts = this run's
    stamp parts (Build.parts), need = files the curves-only run starts from."""
    if not last or not parts:
        return "no record of the last run"
    if last["parts"].get("tools") != parts["tools"]:
        return "code changed"
    if last["parts"].get("files") != parts["files"]:
        return "input files changed"
    was, now = dict(last["inputs"]), dict(hspec)
    old, new = was.pop("curves", None) or [], now.pop("curves", None) or []
    if json.dumps(was, sort_keys=True) != json.dumps(now, sort_keys=True):
        return "settings other than roads / rails changed"
    if not old or not new:
        return "no roads / rails before or now"
    for cs in (old, new):
        names = [c.get("name") for c in cs]
        if None in names or len(set(names)) != len(names):
            return "unnamed or repeated road / rail names"
    missing = [p for p in need if not os.path.exists(p)]
    if missing:
        return "missing " + ", ".join(os.path.basename(p) for p in missing[:3])
    return None


def plan(b):
    cx, cz = b.cell
    cell_arg = "%d,%d" % (cx, cz)
    h, s, cvs = H(b), S(b), curves(b)
    shore = b.t.get("shore")                                    # {"step", "width", "offset"}: waterline remap (terrain_sites.shore)
    hspec = {"res": b.t.get("bake_res", 2049), "hm_range": b.hm_range, "cell": [cx, cz], "curves": [c for _, c, _ in cvs]}
    rstyle = road_style(b)
    if rstyle:                                                  # the road rules' material check reads it: a change must re-run them
        hspec["style"] = rstyle
    from . import bridges
    pds = pad_sites(b) + bridges.sites(b)         # B1: abutment pads and pillar-foot clamps of `banks: auto` bridges
    if pds:
        hspec["pads"] = pds
    if shore:
        hspec["shore"] = [shore["step"], shore["width"], shore["offset"]]
    ex = extent(b)
    if ex:
        hspec["extent"] = {k: v for k, v in ex.items() if k != "paint"}     # paint is the terrain step's input
    vanilla = b.d("heightmap", "vanilla.npy")
    ext_args = ((["--cells", "%d,%d" % tuple(ex["cells"])] if "cells" in ex else []) +
                (["--fade", "%g" % ex["edge_fade"]] if "edge_fade" in ex else []) + (["--lower"] if ex.get("lower") else []) +
                (["--vanilla", vanilla] if ex.get("base") == "vanilla" else []))
    sdir, tiles = sculpt(b)
    pads = b.d("heightmap", "pads.npy")
    resolved = b.d("heightmap", "pads_sites.json")      # the bake's sites with every pad height filled in
    lres = hspec["res"]                                 # locked.png (the editor's hatching) at 16 m/px on a layer too big for a 2 m mask
    lcells = ex.get("cells", [1, 1])
    while (lcells[0] * (lres - 1) + 1) * (lcells[1] * (lres - 1) + 1) > LOCKED_NODES and lres > 33:
        lres = (lres - 1) // 2 + 1
    curve_list = b.d("heightmap", "curves.txt")                  # the curve paths, one per line: a network does not fit on a command line (WinError 206 at 313 roads)
    curve_args = ["@" + curve_list] if cvs else []
    lock_args = ["terrain_locked.py", b.d("heightmap", "locked.png"), s] + curve_args + [
        "--cell", cell_arg, "--cells", "%d,%d" % tuple(lcells), "--res", lres,
        "--fade", "%g" % ex.get("edge_fade", FADE)]

    def sidecar():
        """The extent sidecar travels with the baked heightmap (r6_track writes h from pads)."""
        if os.path.exists(pads + ".json"):
            shutil.copyfile(pads + ".json", h + ".json")
        elif os.path.exists(h + ".json"):
            os.remove(h + ".json")

    state, rules_rec, changes = b.d("heightmap", SETTLE), b.d("heightmap", RULES), b.d("heightmap", CHANGES)
    was = b.d("heightmap", WAS)

    def save_state():
        """Every output is now that of these inputs: the next run may redo only the curves that changed (RL-8)."""
        if b.parts.get("heightmap"):
            with open(state + ".tmp", "w", encoding="utf-8") as fh:
                json.dump({"parts": b.parts["heightmap"], "inputs": hspec}, fh)
            os.replace(state + ".tmp", state)

    def rules_done(text, rc):
        if re.search(r"^ROAD RULES (OK|FAILED)$", text, re.M):     # the rules ran to the end (a rule error is a finished run)
            save_state()
        return road_rules_check(text, rc)

    def do_heightmap():
        last = take_state(state)
        shutil.rmtree(was, ignore_errors=True)
        if os.path.exists(changes):
            os.remove(changes)
        old = []
        if os.path.exists(curve_list):
            with open(curve_list, encoding="utf-8") as fh:
                old = [l.strip() for l in fh if l.strip()]
        need = [pads, h, s, b.d("heightmap", "locked.png"), curve_list] + old + ([resolved] if pds else []) + (
            [vanilla] if ex.get("base") == "vanilla" else []) + ([pads + ".json", h + ".json"] if os.path.exists(pads + ".json") else [])
        why = curves_only(last, hspec, b.parts.get("heightmap"), need)
        here = os.path.normcase(os.path.abspath(b.d("heightmap")))
        if why is None and any(os.path.normcase(os.path.dirname(os.path.abspath(p))) != here for p in old):
            why = "the curve list names files of another folder"     # (a copied build): never move those
        fast = why is None
        if fast:      # RL-8: the last run's curve files (and its rule answers) move aside; the new ones are new files
            os.makedirs(was)
            moved = []
            for p in old:
                moved.append(os.path.join(was, os.path.basename(p)))
                os.replace(p, moved[-1])
            with open(os.path.join(was, "curves.txt"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("".join(p + "\n" for p in moved))
            os.remove(curve_list)
            if os.path.exists(rules_rec):
                os.replace(rules_rec, os.path.join(was, RULES))
            print("  heightmap: roads / rails changed, the rest as built: the ground under the changed corridors only", flush=True)
        else:
            for p in (rules_rec, os.path.splitext(rules_rec)[0] + ".log"):      # (without a road the rules do not run: no old answers left)
                if os.path.exists(p):
                    os.remove(p)
            if last:
                print("  heightmap: everything again (%s)" % why, flush=True)
            for p in (pads, h):          # decision #4: the live worker may map the installed ground; its view stays, the names are free
                sharedfile.make_room(p)
            for p in old + [curve_list]:     # the last build's curves (a deleted road's file must not pass for a built one: lt_live reads the list)
                if os.path.normcase(os.path.dirname(os.path.abspath(p))) == here and os.path.exists(p):
                    os.remove(p)
        for _, cv, cp in cvs:
            wj(cp, cv)
        if cvs:
            with open(curve_list, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("".join(cp + "\n" for _, _, cp in cvs))
        if ex.get("base") == "vanilla" and not fast:       # the game's own ground of the extent, decoded from its LOD 9 patches
            b.run("heightmap", ["terrain_gen_vanilla.py", "grid", vanilla, cx, cz, "--cells", "%d,%d" % tuple(ex.get("cells", [1, 1])),
                                "--res", hspec["res"], "--cache", b.d("heightmap", "vanilla_patches"), "--jobs", b.jobs] +
                  (["--view", ex["world"]["view"]] if ex.get("world") else []), log="vanilla_grid")
        if ex.get("world"):                   # B1d: what the edit was built on (publish folds it into mod.json `base`)
            wj(os.path.join(b.stage("heightmap"), WORLD_FILE), {"format": "jc3-world-base", "version": 1,
                                                                 "profile": ex["world"]["profile"], "files": ex["world"]["files"]})
        if not fast:
            base_sites = b.d("buildings", "sites.json")
            if pds:      # PAD: the buildings' sites + the pads; the bake writes the pads' heights filled in (pads_sites.json)
                base_sites = b.d("heightmap", "sites_in.json")
                wj(base_sites, {"cell": [cx, cz], "sites": json.load(open(b.d("buildings", "sites.json"), encoding="utf-8"))["sites"] + pds})
            sin = stage_sculpt(b, tiles)
            b.run("heightmap", ["terrain_sites.py", "bake", base_sites, b.png, pads, "--res", hspec["res"],
                                "--hm-range", b.hm_range] + (["--shore", ",".join("%g" % v for v in hspec["shore"])] if shore else []) +
                  ext_args + (["--sculpt", sin] if sin else []))
            # the same bake as data: the live worker repeats it on the tiles the editor changes (lt_live.LiveShape)
            wj(b.d("heightmap", BAKE), {"sites": base_sites, "src": b.png, "hm_range": b.hm_range, "shore": hspec.get("shore"),
                                        "cells": ex.get("cells", [1, 1]), "fade": float("%g" % ex.get("edge_fade", FADE)), "lower": bool(ex.get("lower")),
                                        "vanilla": vanilla if ex.get("base") == "vanilla" else None, "sculpt": sin})
        if any(cv.get("terrain") == "follow" or cv.get("sculpt3d") for _, cv, _ in cvs):
            # terrain-following roads (vanilla beach roads / tracks): their points onto the ground before the bake; through the layer's
            # 3D sculpt where it reaches them (`sculpt3d` in their spec: a tunnel's floor, sculpt3d_surface); any road's beds on it
            from . import sculpt3d
            s3 = ["--sculpt3d", sculpt3d.log_path(b)] if any(cv.get("sculpt3d") for _, cv, _ in cvs) else []
            b.run("heightmap", ["r6_track.py", "follow", pads] + curve_args +
                  ["--cell", cell_arg] + s3, log="r6_follow")
        for p in (tunnels(b), beds(b)):
            if os.path.exists(p):
                os.remove(p)
        if any(cv["kind"] == "road" for _, cv, _ in cvs):
            # RD-11 road tunnels: the stretches that run deep under the pads become bores (written into their curves: the bake, the sites and
            # the rules leave them alone) and 3D-sculpt tunnel strokes (tunnels.jsonl: the terrain and navmesh steps bake them, steps/sculpt3d.py)
            b.run("heightmap", ["r6_track.py", "bores", pads] + curve_args + ["--cell", cell_arg, "--strokes", tunnels(b), "--beds", beds(b)],
                  log="r6_bores")
        if cvs:
            since = ["--from", h, "--was", "@" + os.path.join(was, "curves.txt"), "--changes", changes] if fast else []
            b.run("heightmap", ["r6_track.py", "bake", pads, h] + curve_args + ["--cell", cell_arg, "--jobs", min(b.jobs, BAKE_JOBS)] + since,
                  log="r6_bake")
            if not fast:
                sidecar()       # before road_rules: it reads h, and a multi-cell h without its sidecar reads as one cell (BUGFIX-A)
            b.run("heightmap", ["r6_track.py", "sites", resolved if pds else b.d("buildings", "sites.json"), s] + curve_args,
                  log="r6_sites")
            b.run("heightmap", lock_args + (["--from", b.d("heightmap", "locked.png"), "--changes", changes] if fast else []),
                  log="locked")      # the editor's locked areas (H1)
            if any(cv["kind"] == "road" for _, cv, _ in cvs):
                # road rules (docs/roads.md 6b): flat across the mesh, wide enough, nothing grows on it; errors fail the build
                sty = []
                if rstyle:
                    wj(b.d("heightmap", "style.json"), rstyle)
                    sty = ["--style", b.d("heightmap", "style.json")]
                prev = os.path.join(was, RULES)
                b.run("heightmap", ["road_rules.py", h, s] + curve_args + ["--cell", cell_arg,
                      "--hm-range", b.hm_range] + sty + ["--json", rules_rec] +
                      (["--from", prev, "--changes", changes] if fast and os.path.exists(prev) else []), log="road_rules",
                      check=rules_done)
            else:
                save_state()
        else:
            shutil.copyfile(pads, h)
            shutil.copyfile(resolved if pds else b.d("buildings", "sites.json"), s)
            sidecar()
            b.run("heightmap", lock_args, log="locked")      # the editor's locked areas (H1)
            save_state()
        shutil.rmtree(was, ignore_errors=True)
    b.step("heightmap", hspec, [b.png, b.d("buildings", "sites.json")] + tiles,
           ["terrain_sites.py", "r6_track.py", "road_rules.py", "terrain_locked.py"] +
           (["terrain_gen_vanilla.py"] if ex.get("base") == "vanilla" else []), do_heightmap)
