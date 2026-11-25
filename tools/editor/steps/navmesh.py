"""Step navmesh: navmesh tiles (pads, building footprints, prop cutouts; navmesh_gen.py) + check. Runs concurrently (leaf).

Detail (detail.py): navmesh.step and navmesh.max_slope are dials per 512 m tile (the finest value touching the tile). When every
tile resolves to the same pair the step runs exactly as it always did (one navmesh_gen call); otherwise one call per distinct
pair into work/navmesh/group_<k>/ and each tile is taken from the call that owns it.

Layer `navmesh` {step, max_slope, floor} (T1, R9_terrain F1): step and max_slope are the layer level of the same two dials (an explicit
value wins over the layer's/project's preset and is still overridden by a detail zone); `floor` is the lowest walkable height in metres
above the sea (default -0.5 = vanilla's 1023.5), a global setting of the layer.

Extent (T2): tiles over every cell of the layer. A vanilla-land edit (terrain.base "vanilla") keeps the game's own tiles and
moves their vertices by the diff (navmesh_gen.py shift), so the navmesh still follows vanilla's buildings and objects."""
import os
import re
import shutil

import cachekeys
import detail

from .context import StepError, tail, wj, worldlayout
from . import heightmap, props

NAME = "navmesh"
DEFAULTS = {"navmesh.step": 8, "navmesh.max_slope": 45.0}          # navmesh_gen.py's own defaults (--step 8, --max-slope 45)
TILE = 512
FLOOR = -0.5                  # m above sea; vanilla navmeshes are clipped at Y 1023.5 (408 of 1,366 tiles have that minimum)
FLOOR_RANGE = (-5.0, 5.0)


def layer_dials(b):
    """Apply the layer's explicit navmesh.step / navmesh.max_slope as the layer level of the detail resolver (detail.py)."""
    nm = b.layer.get("navmesh") or {}
    for key in ("step", "max_slope"):
        if key in nm:
            dial = "navmesh." + key
            try:
                v = detail.guard(dial, nm[key], "layer navmesh: ")
            except detail.DetailError as e:
                raise StepError("navmesh: %s" % e)
            b.detail.layer[dial] = b.detail.base[dial] = v


def floor(b):
    f = (b.layer.get("navmesh") or {}).get("floor", FLOOR)
    if isinstance(f, bool) or not isinstance(f, (int, float)):
        raise StepError("navmesh.floor = %r: metres above sea, a number (vanilla -0.5: tiles are clipped at Y 1023.5, so NPCs wade up to "
                        "0.5 m; a higher floor keeps them out of the water)" % (f,))
    return float(f)


def tile_values(b):
    """{"X_Z": (step, max_slope)} of the cell's 8 x 8 tiles (tile index = (world - maps origin) / 512, as the .navmeshc names: vanilla's
    64 x 64 square from -16,384; with the DLL's `navmesh` key the Europe grid is 128 x 128 from -27,648 / -39,936, worldlayout.maps_box).
    Only the tiles inside the engine's tile square (W0a); a bigger world than the grid has no ids beyond it."""
    out = {}
    nx, nz = heightmap.extent(b).get("cells", [1, 1])
    nt = worldlayout.NAV_TILES
    for i in range(8 * nx):
        for j in range(8 * nz):
            x0, z0 = b.origin[0] + i * TILE, b.origin[1] + j * TILE
            tx, tz = round((x0 - worldlayout.MAPS_OX) / TILE), round((z0 - worldlayout.MAPS_OZ) / TILE)
            if not (0 <= tx < nt and 0 <= tz < nt):
                continue
            name = "%d_%d" % (tx, tz)
            v = tuple(b.detail.patch(d, x0, z0, TILE) for d in ("navmesh.step", "navmesh.max_slope"))
            for d, x in zip(("navmesh.step", "navmesh.max_slope"), v):
                b.detail.record(d, name, x)
            out[name] = v
    return out


def plan(b):
    cx, cz = b.cell
    H, S = heightmap.H(b), heightmap.S(b)
    ex = {k: v for k, v in heightmap.extent(b).items() if k != "paint"}
    if ex.get("base") == "vanilla":
        def do_shift():
            b.run("navmesh", ["navmesh_gen.py", "shift", b.stage("navmesh"), cx, cz, "--heightmap", H] +
                  (["--view", ex["world"]["view"]] if ex.get("world") else []), log="navmesh_shift")     # B1d: world base
            tiles = os.path.join(b.stage("navmesh"), "ai", "tiles")
            if os.path.isdir(tiles) and os.listdir(tiles):
                b.run("navmesh", ["navmesh_gen.py", "check", tiles],
                      check=lambda t, rc: None if rc == 0 and re.search(r"tiles \(.*\), 0 with errors", t) else tail(t, 3),
                      log="navcheck")
        b.later("navmesh", {"cell": [cx, cz], "extent": ex}, [H], ["navmesh_gen.py"], do_shift)
        return
    cut = props.cutouts(b)
    layer_dials(b)
    fl = floor(b)
    tv = tile_values(b)
    if not tv:                                   # B2c: a layer wholly outside the engine's tile square has no tiles: no step, no old output
        shutil.rmtree(b.stage("navmesh"), ignore_errors=True)
        if os.path.exists(b.d("navmesh", "stamp.json")):
            os.remove(b.d("navmesh", "stamp.json"))
        print("navmesh: no tile of this layer lies inside the %d x %d tile square: nothing to build" % (worldlayout.NAV_TILES, worldlayout.NAV_TILES),
              flush=True)
        return
    groups = sorted(set(tv.values()))
    from . import terrain
    cl = terrain.cliffs(b)                       # T6c: drop the triangles a cliff's fold buries (navmesh_gen --cliffs)
    cf = b.d("navmesh", "cliffs.json")
    from . import sculpt3d
    s3spec = sculpt3d.inspect(b)[1]              # S3D: drop the triangles a 3D sculpt buries (navmesh_gen --sculpt3d)
    s3f = b.d("navmesh", "sculpt3d.jsonl")

    def gen_args(out, step, slope):
        args = ["navmesh_gen.py", "build", out, cx, cz, "--heightmap", H, "--sites", S, "--jobs", b.jobs]
        if (step, slope) != (DEFAULTS["navmesh.step"], DEFAULTS["navmesh.max_slope"]):
            args += ["--step", step, "--max-slope", slope]
        return args + (["--cutouts", cut] if cut else []) + (["--floor", 1024 + fl] if fl != FLOOR else []) + (
            ["--cliffs", cf] if cl else []) + (["--sculpt3d", s3f] if s3spec else [])

    def do_navmesh():
        if cl:
            wj(cf, {"cliffs": cl})
        if s3spec:
            sculpt3d.stage(b, "navmesh")
        if len(groups) == 1:
            b.run("navmesh", gen_args(b.stage("navmesh"), *groups[0]))
        else:
            tiles = os.path.join(b.stage("navmesh"), "ai", "tiles")
            os.makedirs(tiles, exist_ok=True)
            for k, g in enumerate(groups):
                gd = b.d("navmesh", "group_%d" % k)
                shutil.rmtree(gd, ignore_errors=True)
                b.run("navmesh", gen_args(gd, *g), log="navmesh_gen_%d" % k)
                for name, v in tv.items():
                    src = os.path.join(gd, "ai", "tiles", name + ".navmeshc")
                    if v == g and os.path.exists(src):
                        shutil.copyfile(src, os.path.join(tiles, name + ".navmeshc"))
        b.run("navmesh", ["navmesh_gen.py", "check", os.path.join(b.stage("navmesh"), "ai", "tiles"), "--jobs", b.jobs] +   # B2c: a pool, one tile at a time
              (["--sample"] if cachekeys.check_sampled(len(tv)) else []),
              check=lambda t, rc: None if rc == 0 and re.search(r"tiles \(.*\), 0 with errors", t) else tail(t, 3),
              log="navcheck")
    b.later("navmesh", dict({"cell": [cx, cz], "tiles": sorted((n, list(v)) for n, v in tv.items()) if len(groups) > 1 else list(groups[0])},
                            **({"floor": fl} if fl != FLOOR else {}), **({"extent": ex} if ex else {}), **({"cliffs": cl} if cl else {}), **({"sculpt3d": s3spec} if s3spec else {}),
                            **({"check": "full"} if cachekeys.full_check() else {})),
            [H, S] + ([cut] if cut else []), ["navmesh_gen.py"], do_navmesh)
