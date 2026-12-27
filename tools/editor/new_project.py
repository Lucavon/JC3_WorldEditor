"""Small project helpers for the Godot editor (ui/build_runner.gd, ui/main.gd).

  python tools/editor/new_project.py new <dir.jc3proj> <name> [--cell X,Z] [--cells NX,NZ] [--veg none|sparse|normal|dense]
                                       [--shape PRESET|key=value,...|JSON | --png]
      a minimal valid project: project.json + one island layer + empty entities.json. The island's ground is `terrain.shape`
      (tools/re/terrain_shape.py; no image): --shape = a preset name or a JSON spec, default {"preset": "hill"} (a hill island
      on the seabed filling its extent). --png: the old way, a hill heightmap image (1024 px per cell + 1) instead (tests,
      importing a heightmap later). --cell = LOD 12 cell index of the south-west corner cell (default 1,6; origin =
      -16384 + 4096 * k); --cells = how many 4096 m cells east and north it covers (U1: terrain.cells, default 1,1; written only
      when not 1,1); --veg = the layer's vegetation.preset (default: none written = the defaults).
  python tools/editor/new_project.py copy <src.jc3proj> <dst.jc3proj> <name>
      "Save as copy": the whole project folder under a new name: project.json name + build.out (build/<name>), every layer's name
      and a fresh layer id; the copy is validated. Layer content (heightmaps, entities, location folders) is copied as it is.
  python tools/editor/new_project.py overlap X Z NX NZ
      the vanilla land inside the NX x NZ cells whose south-west corner is world X, Z (a cell corner): prints
      "OVERLAP <land km2> <percent of the area>" from the vanilla global heightfield (64 m nodes above sea), or "OVERLAP unknown".
  python tools/editor/new_project.py ground <project.jc3proj> X Z [--build DIR] [--json]
      prints "GROUND <m above sea, 0 at sea> <src>" for world X, Z: src "baked" = the last build's heightmap of the enabled
      seabed-base island layer there (pads, road beds; DIR = the build dir, default the project's), "source" = that layer's
      source heightfield when it has no build (heightmap or shape, sculpt tiles, seabed clamp, edge fade); outside the
      project's islands (PG-py) "lod9" = the vanilla LOD 9 terrain patch there (decoded through build/assets.db, < 0.5 m),
      "ghf" = the vanilla global heightfield of the live archives when that fails (64 m nodes: a few m off on flat ground,
      tens of m in hilly towns); "GROUND none" when nothing is known. --json: {"ground": m | null, "src": ...}. Used by Play to place the player.
"""
import json
import os
import re
import sys

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import jc3proj as jp  # noqa: E402
import project_paths  # noqa: E402
import veg_preset  # noqa: E402

N = 1025
HM_RANGE = [-200, 800]
CELL = 4096
WORLD_MIN = -16384


HILL = {"preset": "hill"}


def new(path, name, cell, cells=(1, 1), veg=None, shape=HILL):
    """shape: the island's terrain.shape (default the hill); None = the old hill heightmap image instead (--png)."""
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        sys.exit("project name must be a lower-case identifier (a-z, 0-9, _): %r" % name)
    if os.path.exists(os.path.join(path, "project.json")):
        sys.exit("a project already exists in %s" % path)
    cells = (int(cells[0]), int(cells[1]))
    if min(cells) < 1 or cell[0] < 0 or cell[1] < 0 or cell[0] + cells[0] > 8 or cell[1] + cells[1] > 8:
        sys.exit("the island (cells %d,%d + %d x %d) must lie inside the 8 x 8 cell world" % (cell[0], cell[1], cells[0], cells[1]))
    if veg is not None and veg not in veg_preset.NAMES:
        sys.exit("vegetation preset %r: one of %s" % (veg, ", ".join(veg_preset.NAMES)))
    if shape is not None:
        import terrain_shape
        err = terrain_shape.check(shape)
        if err:
            sys.exit("shape: " + "; ".join(err))
    ldir = os.path.join(path, "layers", "island")
    os.makedirs(ldir, exist_ok=True)
    if shape is None:
        cols, rows = cells[0] * (N - 1) + 1, cells[1] * (N - 1) + 1
        y, x = np.mgrid[0:rows, 0:cols]
        x = x / (cols - 1.0) - 0.5                         # the hill fills its extent (a single cell: as always)
        y = y / (rows - 1.0) - 0.5
        r2 = (x * x + y * y) / 0.045                       # radius ~ 0.21 of the extent (~860 m for one cell)
        h = -60.0 + 130.0 * np.exp(-r2 * r2 * 0.5 - r2)    # -60 m seabed rising to ~+70 m
        px = np.clip((h - HM_RANGE[0]) / (HM_RANGE[1] - HM_RANGE[0]) * 65535.0, 0, 65535).astype(np.uint16)
        Image.fromarray(px).save(os.path.join(ldir, "heightmap.png"))
    proj = {"format": "jc3proj", "schema": 1, "name": name, "layers": ["island"],
            "build": {"out": "build/" + name, "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin"}}
    layer = {"id": jp.new_id("lyr"), "kind": "island", "name": name,
             "origin": [WORLD_MIN + CELL * cell[0], WORLD_MIN + CELL * cell[1]], "enabled": True, "entities": "entities.json",
             "terrain": {**({"shape": shape} if shape is not None else {"heightmap": "heightmap.png", "hm_range": HM_RANGE}),
                         "bake_res": 2049,
                         "shore": {"step": 1.0, "width": 0.35, "offset": 0.15},
                         "passes": [{"lods": [9], "grid": 24}, {"lods": [10, 11, 12], "grid": 16}]},
            "locations": {"folder": "locations/world_locations/jc3mod_%s/" % name, "props": "island_props",
                          "statics": "island_statics", "roads": "island_roads"},
            "landmarks": {"tag": "v1", "mode": "toc"}, "pda": {"curves": True},
            "lights": {"distant": "auto"}}
    if list(cells) != [1, 1]:
        layer["terrain"]["cells"] = list(cells)
    if veg:
        layer["vegetation"] = {"preset": veg}
    for fn, obj in (("project.json", proj), (os.path.join("layers", "island", "layer.json"), layer),
                    (os.path.join("layers", "island", "entities.json"), {"entities": []})):
        with open(os.path.join(path, fn), "w", encoding="utf-8", newline="\n") as f:
            f.write(jp.dumps(obj) + "\n")
    err = jp.validate(jp.Project(path))
    if err:
        sys.exit("created project is invalid:\n  " + "\n  ".join(err))
    print("created %s (layer origin %s, %d x %d cells)" % (path, layer["origin"], cells[0], cells[1]))


HEIGHTFIELD = os.path.join(HERE, "..", "..", "extracted", "terrain", "terrain", "global_heightfield.rawc")
SEA_Y = 1024.0


def overlap(x, z, nx, nz, path=None):
    """(land m2, area m2) of the vanilla land inside the rectangle, or None without the heightfield. Land = a 64 m node of the
    global heightfield (512 x 512, node i at -16384 + 64 i, row = Z) more than 1 m above sea."""
    path = path or HEIGHTFIELD
    if not os.path.exists(path):
        return None
    hf = np.fromfile(path, "<f4")
    if hf.size != 512 * 512:
        return None
    hf = hf.reshape(512, 512)
    i0, i1 = int(round((x - WORLD_MIN) / 64.0)), int(round((x + nx * CELL - WORLD_MIN) / 64.0))
    j0, j1 = int(round((z - WORLD_MIN) / 64.0)), int(round((z + nz * CELL - WORLD_MIN) / 64.0))
    blk = hf[max(j0, 0):min(j1, 512), max(i0, 0):min(i1, 512)]
    return float((blk > SEA_Y + 1.0).sum()) * 64.0 * 64.0, float(nx * nz) * CELL * CELL


def copy(src, dst, name):
    import shutil
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        sys.exit("project name must be a lower-case identifier (a-z, 0-9, _): %r" % name)
    if not os.path.exists(os.path.join(src, "project.json")):
        sys.exit("not a project: %s" % src)
    if os.path.exists(dst):
        sys.exit("%s already exists" % dst)
    shutil.copytree(src, dst)
    pj_path = os.path.join(dst, "project.json")
    with open(pj_path, encoding="utf-8") as f:
        pj = json.load(f)
    pj["name"] = name
    pj.setdefault("build", {})["out"] = "build/" + name
    for k in ("id", "namespace", "frozen"):          # these name the game files: a copy is its own mod
        pj.pop(k, None)
    with open(pj_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(jp.dumps(pj) + "\n")
    try:
        err = jp.validate(jp.Project(dst))
    except project_paths.ProjectRefused as e:
        err = [str(e)]
    if err:
        shutil.rmtree(dst, ignore_errors=True)
        sys.exit("the copy is invalid:\n  " + "\n  ".join(err))
    print("copied %s -> %s" % (src, dst))


def build_dir(proj):
    """The project's build directory: project.json build.out (relative to workspace/), default build/<name>."""
    return os.path.normpath(os.path.join(HERE, "..", "..", proj.meta.get("build", {}).get("out") or "build/" + proj.name))


def baked(bdir, layer):
    """The last build's baked heightmap of an island layer (pads and road beds in it), or None."""
    for p in (os.path.join(bdir, "layers", os.path.basename(layer["_dir"]), "work", "heightmap", "heightmap.npy"),
              os.path.join(bdir, "work", "heightmap", "heightmap.npy")):
        if os.path.exists(p):
            return p
    return None


_GHF = {}


def vanilla_ghf():
    """The game's global heightfield (512 x 512 floats, world Y, 64 m nodes, row = Z from the south, node centres at
    -16384 + 32 + 64 i): the live archives through the backdrop's Store (lowest mount priority wins), else extracted/."""
    if "a" not in _GHF:
        a = None
        try:
            import backdrop
            d = backdrop.Source().read("terrain/global_heightfield.rawc")
            if d is not None and len(d) == 512 * 512 * 4:
                a = np.frombuffer(d, "<f4").reshape(512, 512).astype(np.float64)
        except Exception as e:                           # no asset DB, no game: the extracted copy below
            print("ground: archives unavailable (%s)" % e, file=sys.stderr)
        if a is None and os.path.exists(HEIGHTFIELD):
            a = np.fromfile(HEIGHTFIELD, "<f4").reshape(512, 512).astype(np.float64)
        _GHF["a"] = a
    return _GHF["a"]


def ghf_height(wx, wz):
    """Vanilla ground (m above sea) at world X, Z from the global heightfield (bilinear; a few m off on slopes), or None."""
    h = vanilla_ghf()
    if h is None:
        return None
    u = min(max((wx + 16384) / 64 - 0.5, 0), 511)
    v = min(max((wz + 16384) / 64 - 0.5, 0), 511)
    i0, j0 = min(int(u), 510), min(int(v), 510)
    fu, fv = u - i0, v - j0
    y = (h[j0, i0] * (1 - fu) + h[j0, i0 + 1] * fu) * (1 - fv) + (h[j0 + 1, i0] * (1 - fu) + h[j0 + 1, i0 + 1] * fu) * fv
    return float(y) - SEA_Y


def lod9_height(wx, wz):
    """Vanilla ground (m above sea) at world X, Z from the game's own LOD 9 terrain patch there (terrain_gen_vanilla.ground_y),
    or None (no asset DB / no patch)."""
    import terrain_gen_vanilla as tv
    g = tv.ground_y(wx, wz)
    return None if g is None else g - SEA_Y


def ground_at(path, wx, wz, bdir=None):
    """(metres above sea, 0 at sea; source) at world X, Z: "baked" = the last build's heightmap of the island layer there,
    "source" = its source heightfield (heightmap or shape, sculpt, clamp, fade; no pads / roads) when it has no build,
    outside the project's islands (PG-py) "lod9" = the vanilla LOD 9 terrain patch there, "ghf" = the vanilla global heightfield
    when the patch cannot be read (64 m nodes: tens of m off in hilly towns); (None, "none") when nothing is known."""
    import terrain_gen
    import terrain_shape
    import terrain_sites
    proj = jp.Project(path)
    bdir = bdir or build_dir(proj)
    for layer in proj.layers:
        t = layer.get("terrain") or {}
        if layer.get("kind") != "island" or not layer.get("enabled", True) or t.get("base", "seabed") != "seabed":
            continue
        cells = t.get("cells", [1, 1])
        ox, oz = layer["origin"]
        if not (ox <= wx <= ox + CELL * cells[0] and oz <= wz <= oz + CELL * cells[1]):
            continue
        cx, cz = int((ox - WORLD_MIN) // CELL), int((oz - WORLD_MIN) // CELL)
        bk = baked(bdir, layer)
        if bk:
            H, src = terrain_gen.HeightmapIsland(bk, cx, cz), "baked"
        else:
            try:
                f = terrain_shape.layer_source(t, layer["_dir"])
            except ValueError:
                continue
            if f is None or not os.path.exists(f):
                continue
            H = terrain_sites.source(f, cx, cz, "%g,%g" % tuple(t.get("hm_range", HM_RANGE)), cells,
                                     float(t.get("edge_fade", 250.0)), bool(t.get("lower", False)), None,
                                     proj.layer_file(layer, "sculpt"))
            src = "source"
        return max(float(H(np.array([wx]), np.array([wz]))[0]) - SEA_Y, 0.0), src
    g = lod9_height(wx, wz)
    if g is not None:
        return max(g, 0.0), "lod9"
    g = ghf_height(wx, wz)
    return (None, "none") if g is None else (max(g, 0.0), "ghf")


def ground(path, wx, wz, bdir=None, as_json=False):
    m, src = ground_at(path, wx, wz, bdir)
    if as_json:
        print(json.dumps({"ground": None if m is None else round(m, 2), "src": src}))
    else:
        print("GROUND none" if m is None else "GROUND %.2f %s" % (m, src))


def main(argv):
    if len(argv) >= 3 and argv[0] == "new":
        cell = [1, 6]
        if "--cell" in argv:
            cell = [int(v) for v in argv[argv.index("--cell") + 1].split(",")]
        cells = [int(v) for v in argv[argv.index("--cells") + 1].split(",")] if "--cells" in argv else [1, 1]
        veg = argv[argv.index("--veg") + 1] if "--veg" in argv else None
        shape = None if "--png" in argv else HILL                     # SH1b: no new project carries an image
        if "--shape" in argv:
            import terrain_shape
            try:
                shape = terrain_shape.parse_spec(argv[argv.index("--shape") + 1])
            except ValueError as e:
                sys.exit("shape: %s" % e)
        new(argv[1], argv[2], cell, cells, veg, shape)
    elif len(argv) == 4 and argv[0] == "copy":
        copy(argv[1], argv[2], argv[3])
    elif len(argv) == 5 and argv[0] == "overlap":
        r = overlap(float(argv[1]), float(argv[2]), int(argv[3]), int(argv[4]))
        print("OVERLAP unknown" if r is None else "OVERLAP %.2f %.1f" % (r[0] / 1e6, 100.0 * r[0] / r[1]))
    elif len(argv) >= 4 and argv[0] == "ground":
        bdir = argv[argv.index("--build") + 1] if "--build" in argv else None
        ground(argv[1], float(argv[2]), float(argv[3]), bdir, "--json" in argv)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
