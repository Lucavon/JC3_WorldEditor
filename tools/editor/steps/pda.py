"""Step pda: PDA map tiles from the live vanilla bases + this cell, with the rail/road curves (terrain_gen_pda.py).
Runs concurrently (leaf).

Layer `pda` (T1, R9_terrain E6): `curves` (draw road / rail), `levels` (which map levels are painted, the others stay vanilla) and the
look: `land` / `sea_shallow` / `sea_deep` / `road` / `rail` colours, `hillshade` (relief strength), `light_elevation`. Absent = the
fitted vanilla style (terrain_gen_pda.py docstring).

Extent (T2): all cells of the layer are painted. A vanilla-land edit (terrain.base "vanilla") paints nothing: the game's own map art
(roads, towns, labels) stays (DECISION, default taken: the map is not redrawn for small edits of vanilla land).

A bigger PDA square (B2b: project.json world.pda_size, worldlayout.PDA_SIZE, the DLL's [world_size] pda_size): the whole pyramid is baked for it,
centred on world 0, from the layer's height, with its roads, rails and water boxes (terrain_gen_pda.py docstring). A layer covering at least half
the world writes every tile; a smaller one only its own blocks, so it merges over the big layer."""
from .context import StepError, jp, wj, worldlayout
from . import heightmap

NAME = "pda"
LEVELS = ("world", "1", "2", "3")
COLOURS = ("land", "sea_shallow", "sea_deep", "road", "rail")


def style(b):
    """(levels list or None, style dict) of the layer's pda block, guarded."""
    p, st = b.layer.get("pda") or {}, {}
    lv = p.get("levels")
    if lv is not None:
        lv = [str(x) for x in lv]
        if not lv or any(x not in LEVELS for x in lv):
            raise StepError("pda.levels = %r: a non-empty list of %s (world = the 1024 px map, 1 / 2 / 3 = zoom tiles of 16 / 8 / 4 m "
                            "per pixel)" % (p["levels"], ", ".join(LEVELS)))
        lv = [x for x in LEVELS if x in lv]
        if lv == list(LEVELS):
            lv = None
    for k in COLOURS:
        if k in p:
            c = p[k]
            if not isinstance(c, (list, tuple)) or len(c) != 3 or not all(isinstance(x, (int, float)) and 0 <= x <= 255 for x in c):
                raise StepError("pda.%s = %r: [r, g, b], each 0..255" % (k, c))
            st[k] = [float(x) for x in c]
    for k, lo, hi in (("hillshade", 0.0, float("inf")), ("light_elevation", 1.0, 89.0)):
        if k in p:
            if isinstance(p[k], bool) or not isinstance(p[k], (int, float)) or not lo <= p[k] <= hi:
                raise StepError("pda.%s = %r: a number %g..%g" % (k, p[k], lo, hi))
            st[k] = float(p[k])
    return lv, st


def water_boxes(b):
    """The water box rectangles for the map of a bigger PDA square (rivers are channels in the height, or boxes the step writes later)."""
    out = []
    for f in b.of("water_box"):
        sx, sz = (float(v) for v in f["props"].get("size", [100, 100]))
        if round(f["world"].yaw % 360) % 180 == 90:
            sx, sz = sz, sx
        out.append({"center": [jp.num(v) for v in f["world"].pos], "size": [sx, sz]})
    return out


def plan(b):
    cx, cz = b.cell
    ex = heightmap.extent(b)
    if ex.get("base") == "vanilla":
        return
    H, curves = heightmap.H(b), heightmap.curves(b)
    pda_curves = ["%s:%s" % (f["kind"], cp) for f, _, cp in curves] if b.layer.get("pda", {}).get("curves", True) else []
    levels, st = style(b)
    big = worldlayout.PDA_SIZE != worldlayout.VANILLA_PDA
    boxes = water_boxes(b) if big else []

    def do_pda():
        args = ["terrain_gen_pda.py", b.stage("pda"), cx, cz, "--heightmap", H]
        if levels:
            args += ["--levels", ",".join(levels)]
        if st:
            sf = b.d("pda", "style.json")
            wj(sf, st)
            args += ["--style", sf]
        if big:
            args += ["--jobs", b.jobs]
            if boxes:
                wf = b.d("pda", "water.json")
                wj(wf, {"boxes": boxes})
                args += ["--water", wf]
        if pda_curves:                       # kind:path per line, as @FILE: a network does not fit on a command line (WinError 206 at 509 roads)
            cf = b.d("pda", "curves.txt")
            with open(cf, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("".join(c + "\n" for c in pda_curves))
            args += ["--curves", "@" + cf]
        b.run("pda", args)
    spec = {"cell": [cx, cz], "curves": bool(pda_curves)}
    if ex:
        spec["extent"] = ex
    if levels:
        spec["levels"] = levels
    if st:
        spec["style"] = st
    if big:
        spec["pda_size"] = worldlayout.PDA_SIZE
        spec["water_boxes"] = boxes
    b.later("pda", spec, [H] + [cp for _, _, cp in curves], ["terrain_gen_pda.py"], do_pda)
