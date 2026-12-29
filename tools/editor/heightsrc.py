"""heightsrc: float copies of the island layers' source heights for the editor's height brush (docs/brush-design.md §3.6, F1a).
Godot loads 16-bit PNGs as 8 bit, so the editor reads these instead of the heightmap image.

Usage (from workspace/):
  python tools/editor/heightsrc.py export <project.jc3proj> [--out BUILD_DIR] [--layer ID] [--force] [--json]
  python tools/editor/heightsrc.py preview <shape spec> --out FILE.npy [--cells NX,NZ] [--n 256]
      a quick height preview of a base shape (SH1a, tools/re/terrain_shape.py; the new-project dialog's live preview):
      <spec> = a preset name, `preset=volcano,peak=900` (what the editor passes), a JSON object or a .json file; float32 metres above sea, n nodes along the extent's shorter
      side, **row 0 = Z min**; prints one JSON line {ok, out, cols, rows, min, max, land, ms} (or {ok: false, error}).
  python tools/editor/heightsrc.py presets --out DIR [--n 64]
      every base-shape preset's parameters (terrain_shape.presets) and a thumbnail per preset (DIR/<preset>.npy, n², row 0 =
      Z min, default parameters), one JSON line {ok, presets: {name: {about, params: {k: [default, min, max, meaning, rules]},
      thumb}}}: the Shape page / section load this once.

Per enabled island layer, into <BUILD_DIR>/editor/ (default: the project's build dir, project.json build.out or build/<name>):
  <layer id>_source.npy   float32, metres above sea: the layer's source height **before** sculpt, seabed clamp and edge
                          fade (HeightmapIsland's bilinear read of terrain.heightmap; vanilla base: vanilla ground + the
                          layer's diff), on the 2 m node grid of the sculpt tiles: nx 2048 + 1 columns, nz 2048 + 1 rows,
                          **row 0 = Z min**, column 0 = X min (tools/re/terrain_sculpt.py)
  <layer id>_floor.npy    the same grid: the old ground the bake clamps to and fades to (vanilla seabed, or vanilla ground)
  <layer id>_ground.npy   the bake's ground before shore remap, pads and roads (source + sculpt tiles, clamp, fade), **row 0 =
                          Z max** like the baked heightmap: core/height_field.gd reads it before the island's first build
                          (curve and placement heights on a fresh shape island, BUGFIX-A); re-made when the sculpt changes
  <layer id>.json         {key, layer, origin, cells, step, rows, cols, row0, base, lower, fade, sea, limits, peak (m: the
                          source's highest point; the relief's contour spacing follows it, backdrop.relief_params)}
What the bake makes of source s + sculpt delta d at a node (seabed layers): y = max(s + d, floor) unless lower, then
floor + (y - floor) * smoothstep(0, fade, distance to the extent border); vanilla base: floor + (s - floor + d) * that weight.
The arrays are cached by a key over the heightmap bytes, hm_range, cells and base (--force re-makes them); the json is
rewritten every time (fade / lower may change without the arrays changing).
--json: one line {"ok", "layers": {id: {source, floor, meta, cached, seconds}}, "errors": [...]}.
"""
import hashlib
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import jc3proj  # noqa: E402
import worldlayout  # noqa: E402

VERSION = 2             # bump when the arrays' meaning changes: every cache key changes with it (2: the layer's cell is counted from the project's world corner)
STEP = 2.0              # m between nodes (the sculpt tiles' grid)
CELL12 = 4096.0
SEA = 1024.0
LIMITS = (-1152.0, 3200.0)
MAX_CELLS = 8           # per side: larger layers get no copy (16 cells = 4 GB per array, 50 GB to make): the editor places on the baked heightmap, the brush stays off


def build_dir(proj):
    """The project's build directory (absolute): project.json build.out relative to workspace/, default build/<name>."""
    out = proj.meta.get("build", {}).get("out") or ("build/" + proj.name)
    return os.path.normpath(os.path.join(WS, out))


def layer_terrain(layer):
    """(terrain dict, cells, base, lower, fade) of an island layer, with the builder's defaults."""
    t = layer.get("terrain") or {}
    cells = t.get("cells") or [1, 1]
    if not (isinstance(cells, list) and len(cells) == 2 and all(isinstance(v, int) and v >= 1 for v in cells)):
        raise ValueError("terrain.cells = %r: [nx, nz] whole LOD 12 cells" % (cells,))
    return t, tuple(cells), t.get("base", "seabed"), bool(t.get("lower", False)), float(t.get("edge_fade", 250.0))


def vanilla_grid(proj, layer, bdir):
    """The decoded vanilla ground of a vanilla-base layer from the project's last build (heightmap step), or None."""
    for p in (os.path.join(bdir, "layers", os.path.basename(layer["_dir"]), "work", "heightmap", "vanilla.npy"),
              os.path.join(bdir, "work", "heightmap", "vanilla.npy")):
        if os.path.exists(p):
            return p
    return None


def grids(proj, layer, bdir):
    """(source, floor) float32 arrays, row 0 = Z min."""
    import terrain_gen
    import terrain_sites
    t, cells, base, _, _ = layer_terrain(layer)
    hm = source_file(layer)
    hr = "%g,%g" % tuple(t.get("hm_range", [-200, 800]))
    ox, oz = jc3proj.layer_origin(layer)
    w = proj.world      # W0a: a HeightmapIsland takes its corner from the cell counted from the project's world corner, so this process needs the project's layout (as steps/context.py)
    worldlayout.configure(w["size"], w["origin"], tuple(w["maps"]), w["pda_size"])
    cx, cz = int((ox - worldlayout.OX) // CELL12), int((oz - worldlayout.OZ) // CELL12)
    cols, rows = cells[0] * 2048 + 1, cells[1] * 2048 + 1
    X, Z = np.meshgrid(ox + np.arange(cols) * STEP, oz + np.arange(rows) * STEP)
    if base == "vanilla":
        van = vanilla_grid(proj, layer, bdir)
        if van is None:
            raise ValueError("a vanilla-base layer needs one build first (its decoded vanilla ground, work/heightmap/vanilla.npy)")
        H = terrain_sites.EditedVanilla(hm, van, cx, cz, cells, 0.0, hr)
        src, floor = H(X, Z), H.base(X, Z)
    else:
        lo, hi = (float(v) for v in hr.split(","))
        H = terrain_gen.HeightmapIsland(hm, cx, cz, lo=lo, hi=hi, cells=cells, fade=0.0, lower=True)
        src, floor = H(X, Z), H.seabed(X, Z)
    return (src - SEA).astype(np.float32), (floor - SEA).astype(np.float32)


def ground_grid(src, floor, layer, base, lower, fade):
    """The bake's ground before shore remap, pads and roads (source + sculpt, the floor clamp, the edge fade), float32 m above
    sea, **row 0 = Z max** (the baked heightmap's orientation, core/height_field.gd): what the editor places things on before
    the island's first build."""
    import terrain_sculpt
    rows, cols = src.shape
    d = terrain_sculpt.Deltas(os.path.join(layer["_dir"], "sculpt"), 0.0, 0.0, layer_terrain(layer)[1])
    y = src.astype(np.float64)
    if d:
        X, Z = np.meshgrid(np.arange(cols) * STEP, np.arange(rows) * STEP)
        y = y + d(X, Z)
    y = np.clip(y, *LIMITS)
    b = floor.astype(np.float64)
    if base != "vanilla" and not lower:
        y = np.maximum(y, b)
    if fade > 0:
        c, r = np.arange(cols) * STEP, np.arange(rows) * STEP
        edge = np.minimum(np.minimum(c, c[-1] - c)[None, :], np.minimum(r, r[-1] - r)[:, None])
        t = np.clip(edge / fade, 0.0, 1.0)
        y = b + (y - b) * t * t * (3 - 2 * t)
    return y[::-1].astype(np.float32)


def ground_key(key, layer, lower, fade):
    import terrain_sculpt
    h = hashlib.sha1(("%s|%r|%r" % (key, lower, fade)).encode())
    for p in terrain_sculpt.inputs(os.path.join(layer["_dir"], "sculpt"), layer_terrain(layer)[1]):
        with open(p, "rb") as f:
            h.update(os.path.basename(p).encode() + f.read())
    return h.hexdigest()[:16]


def source_file(layer):
    """terrain.heightmap in the layer folder, else the rendered terrain.shape (terrain_shape.layer_source)."""
    import terrain_shape
    p = terrain_shape.layer_source(layer.get("terrain") or {}, layer["_dir"])
    if p is None:
        raise ValueError("the island layer has neither terrain.heightmap nor terrain.shape")
    return p


def preview(spec_arg, out, cells=(1, 1), n=256):
    """{ok, out, cols, rows, min, max, land, ms}: the shape rendered at n nodes along the shorter side, row 0 = Z min."""
    import terrain_shape
    t0 = time.time()
    try:
        spec = terrain_shape.parse_spec(spec_arg)
        h = terrain_shape.render(spec, cells, n=n)[::-1].astype(np.float32)
    except (ValueError, OSError) as e:
        return {"ok": False, "error": str(e)}
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    np.save(out, h)
    return {"ok": True, "out": os.path.abspath(out).replace("\\", "/"), "cols": int(h.shape[1]), "rows": int(h.shape[0]),
            "min": round(float(h.min()), 2), "max": round(float(h.max()), 2), "land": round(float(np.mean(h > 0)), 4),
            "ms": round((time.time() - t0) * 1000.0, 1)}


def presets(out, n=64):
    """{ok, presets: {name: {about, params, thumb}}} with a thumbnail .npy per preset in `out` (cached by VERSION / shape key)."""
    import terrain_shape as tsh
    os.makedirs(out, exist_ok=True)
    res = {}
    for name, (_, about) in tsh.PRESETS.items():
        p = os.path.join(out, "%s_%s.npy" % (name, tsh.key({"preset": name}, (1, 1), n)))
        if not os.path.exists(p):
            np.save(p, tsh.render({"preset": name}, (1, 1), n=n)[::-1].astype(np.float32))
        res[name] = {"about": about, "params": {k: list(v) + [tsh.rules(k)] for k, v in tsh.params(name).items()}, "thumb": p.replace("\\", "/")}
    return {"ok": True, "presets": res}


def key_of(proj, layer, bdir):
    t, cells, base, _, _ = layer_terrain(layer)
    h = hashlib.sha1(("heightsrc v%d|%r|%s|%s|%r" % (VERSION, t.get("hm_range", [-200, 800]), cells, base,
                                                     list(jc3proj.layer_origin(layer)))).encode())
    with open(source_file(layer), "rb") as f:
        h.update(f.read())
    if base == "vanilla":
        van = vanilla_grid(proj, layer, bdir)
        h.update(open(van, "rb").read() if van else b"-")
    return h.hexdigest()[:16]


def export(project, out=None, only=None, force=False):
    """{"ok", "layers": {id: {...}}, "errors": [...]} for the project's enabled island layers."""
    proj = jc3proj.Project(project)
    bdir = os.path.abspath(out) if out else build_dir(proj)
    edir = os.path.join(bdir, "editor")
    os.makedirs(edir, exist_ok=True)
    res = {"ok": True, "layers": {}, "errors": []}
    for layer in proj.layers:
        if layer.get("kind") != "island" or not layer.get("enabled", True) or (only and layer.get("id") != only):
            continue
        lid = layer["id"]
        try:
            t0 = time.time()
            t, cells, base, lower, fade = layer_terrain(layer)
            if max(cells) > MAX_CELLS:
                res["errors"].append("%s: %dx%d cells is too big for the height brush, which stays off on this layer" % (lid, cells[0], cells[1]))
                continue
            key = key_of(proj, layer, bdir)
            sp, fp, mp = (os.path.join(edir, lid + s) for s in ("_source.npy", "_floor.npy", ".json"))
            old = json.load(open(mp)) if os.path.exists(mp) else {}
            cached = not force and old.get("key") == key and os.path.exists(sp) and os.path.exists(fp)
            if not cached:
                src, floor = grids(proj, layer, bdir)
                np.save(sp, src)
                np.save(fp, floor)
            peak = old.get("peak") if cached and "peak" in old else round(float(np.load(sp, mmap_mode="r").max()), 2)
            gp = os.path.join(edir, lid + "_ground.npy")
            gk = ground_key(key, layer, lower, fade)
            if not (cached and old.get("ground_key") == gk and os.path.exists(gp)):
                np.save(gp, ground_grid(np.load(sp), np.load(fp), layer, base, lower, fade))
            meta = {"key": key, "layer": lid, "origin": list(jc3proj.layer_origin(layer)), "cells": list(cells), "step": STEP,
                    "rows": cells[1] * 2048 + 1, "cols": cells[0] * 2048 + 1, "row0": "zmin", "base": base, "lower": lower,
                    "fade": fade, "sea": SEA, "limits": list(LIMITS), "peak": peak, "ground_key": gk}
            with open(mp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(meta, f, indent=1)
            res["layers"][lid] = {"source": sp.replace("\\", "/"), "floor": fp.replace("\\", "/"), "meta": mp.replace("\\", "/"),
                                  "ground": gp.replace("\\", "/"),
                                  "cached": cached, "seconds": round(time.time() - t0, 2)}
        except (ValueError, OSError, KeyError) as e:
            res["ok"] = False
            res["errors"].append("%s: %s" % (lid, e))
    return res


def main(argv):
    if len(argv) >= 2 and argv[0] == "export":
        opts = {a: argv[i + 1] for i, a in enumerate(argv) if a in ("--out", "--layer") and i + 1 < len(argv)}
        r = export(argv[1], opts.get("--out"), opts.get("--layer"), "--force" in argv)
        if "--json" in argv:
            print(json.dumps(r))
        else:
            for lid, v in r["layers"].items():
                print("%s: %s%s (%.2f s)" % (lid, v["source"], " (cached)" if v["cached"] else "", v["seconds"]))
            for e in r["errors"]:
                print("ERROR: " + e)
        sys.exit(0 if r["ok"] else 1)
    if argv[:1] == ["presets"] and "--out" in argv:
        n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 64
        print(json.dumps(presets(argv[argv.index("--out") + 1], n)))
        sys.exit(0)
    if len(argv) >= 2 and argv[0] == "preview" and "--out" in argv:
        cells = tuple(int(v) for v in argv[argv.index("--cells") + 1].split(",")) if "--cells" in argv else (1, 1)
        n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 256
        r = preview(argv[1], argv[argv.index("--out") + 1], cells, n)
        print(json.dumps(r))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
