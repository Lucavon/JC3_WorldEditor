"""backdrop: the map editor's background images (E2): vanilla PDA map, vanilla roads / places, hillshade of the project's islands.

Usage (from workspace/):
  python tools/editor/backdrop.py ensure <project.jc3proj> [--json] [--layers=FILE]
                                                                      vanilla cache (once) + the project's island hillshades;
                                                                      FILE = {layer id: layer.json fields} (the editor's live doc);
                                                                      + heightsrc.py export of the saved project (the editor's
                                                                      float heights: brush, ground before the first build)
  python tools/editor/backdrop.py vanilla [--force | --check]         only the vanilla cache (--check: re-hash the inputs)
  python tools/editor/backdrop.py project <project.jc3proj> [--force] only the island hillshades
  python tools/editor/backdrop.py align                               alignment proof (docs/editor-architecture.md "Map backdrop")

Everything goes to build/backdrop/ (not in git, safe to delete). One orientation for every image written here: **row 0 = world
Z min (north, −Z, the top of the editor map), column 0 = X min**, so the editor draws each image unflipped into its world rect.

build/backdrop/vanilla/manifest.json   key (sha1 of every input file + VERSION), the PDA levels, roads.json, places.json
  pda/<level>/<row>_<col>.png          the game's PDA map: world_map (1 tile, 1024², 32 m/px) and zoom1/2/3 (4×4 / 8×8 / 16×16
                                       tiles of 512² = 16 / 8 / 4 m/px); tile row = (z + 16384) / tile size, i = row·n + col in the
                                       game's zoomN/<i>.ddsc. Alpha (land/shallows) composited onto a dark sea, RGB.
  roads.json                           road + rail graph edges (RoadInfos spline, Catmull-Rom) as [x, z, ...] polylines, "fine"
                                       (1.5 m Douglas-Peucker) and "coarse" (16 m) per class road / major (>= 4 lanes) / rail
  places.json                          revolution records (base + 3 DLC): settlements (name, type, centre), province and region borders
build/backdrop/islands/<key>.png       one hillshade per island layer heightmap; key = sha1(VERSION, heightmap bytes, hm_range, cells
                                       [, the sculpt tiles' names + hashes (H1)]) (the origin is not in the key: the editor places
                                       the image at the layer's live origin; sculpt tiles count from the origin too)
build/backdrop/projects/<name>.json    the project's island layers: {id: {png, key, size [w, d] m, origin}}

Sources: the live game archives through tools/re/asset_closure.Store (lowest mount priority wins, as in the game; our dropzone
is never read), falling back to extracted/ when the asset DB is missing.
"""
import hashlib
import json
import math
import os
import sys
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
RE = os.path.join(WS, "tools", "re")
sys.path.insert(0, RE)
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, HERE)

OUT = os.path.join(WS, "build", "backdrop")
PLACES_VERSION = 2              # places.json alone (rewritten without the images): 2 = settlements carry border + id (SL)
VERSION = 4                     # bump when an image's look or a file layout changes: every cache key changes with it
                                # (4: contours and hillshade adapt to the island's height, BUGFIX-A R2-1)
WORLD_MIN, WORLD = -16384.0, 32768.0
CELL12 = 4096.0
SEA_Y = 1024.0                  # sea level (world y, docs/waveworks.md); project heightmaps are metres above it
LEVELS = [("world", 1, 1024), ("zoom1", 4, 512), ("zoom2", 8, 512), ("zoom3", 16, 512)]   # name, tiles per side, px per tile
SEA_DARK = np.array([16.0, 44.0, 58.0])     # deep sea under the PDA's alpha (the game shows its own animated sea there)
SHALLOW_MUTE = 0.45                         # how far the shallows' teal is pulled towards SEA_DARK
REVOLUTION = ["global/revolution.revolutionc", "dlc/bavarium_sea_heist/global/revolution.revolutionc",
              "dlc/mech_land_assault/global/revolution.revolutionc", "dlc/sky_fortress/global/revolution.revolutionc"]
GRAPHS = [("road", "global/roadgraph.roadgraphc"), ("rail", "global/railroadgraph.roadgraphc")]
EXTRACTED = {"textures/ui/world_map.ddsc": "extracted/map/textures/ui/world_map.ddsc",
             "global/roadgraph.roadgraphc": "extracted/roads/global/roadgraph.roadgraphc",
             "global/railroadgraph.roadgraphc": "extracted/roads/global/railroadgraph.roadgraphc",
             "terrain/global_heightfield.rawc": "extracted/terrain/terrain/global_heightfield.rawc"}


def tile_path(level, i):
    return "textures/ui/world_map.ddsc" if level == "world" else f"textures/ui/{level}/{i}.ddsc"


# ---------------------------------------------------------------- sources

class Source:
    """File bytes by game path: live archives (asset DB) first, extracted/ second."""

    def __init__(self):
        self.store = None
        try:
            from asset_closure import Store
            from location_clone import DB
            if os.path.exists(DB):
                self.store = Store(DB)
        except Exception as e:          # no DB / no game: the extracted copies still work
            print(f"backdrop: asset DB unavailable ({e}), using extracted/", file=sys.stderr)

    def read(self, path):
        if self.store is not None:
            where, _, data = self.store.read(path)
            if data is not None:
                return data
        rel = EXTRACTED.get(path)
        if rel is None and path.startswith("textures/ui/zoom"):
            rel = "extracted/map_all/" + path
        if rel and os.path.exists(os.path.join(WS, rel)):
            return open(os.path.join(WS, rel), "rb").read()
        return None


def bc3_decode(d):
    from terrain_gen_pda import bc3_decode as dec
    return dec(d)


def adf_values(data):
    import avadf
    from avadf import decode_instance
    adf = avadf.load(data)
    lib = adf.type_library()
    return [decode_instance(adf, i, lib) for i in adf.instances]


def sha1(b):
    return hashlib.sha1(b).hexdigest()


# ---------------------------------------------------------------- geometry helpers

def catmull(pts, step=4.0):
    """Vanilla road spline (rows x, y, z, tension; first and last row are handles) -> [N, 2] x/z polyline (docs/roads.md §2)."""
    out = []
    for i in range(1, len(pts) - 2):
        p0, p1, p2, p3 = pts[i - 1, :3], pts[i, :3], pts[i + 1, :3], pts[i + 2, :3]
        t = pts[i, 3] if pts.shape[1] > 3 else 0.5
        n = max(2, int(np.linalg.norm(p2 - p1) / step))
        u = (np.arange(n) / n)[:, None]
        m1, m2 = t * (p2 - p0), t * (p3 - p1)
        h00, h10, h01, h11 = 2 * u**3 - 3 * u**2 + 1, u**3 - 2 * u**2 + u, -2 * u**3 + 3 * u**2, u**3 - u**2
        out.append(h00 * p1 + h10 * m1 + h01 * p2 + h11 * m2)
    out.append(pts[-2:-1, :3])
    return np.concatenate(out)[:, [0, 2]]


def simplify(p, tol):
    """Douglas-Peucker on an [N, 2] polyline."""
    if len(p) <= 2:
        return p
    keep = np.zeros(len(p), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(p) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        d = p[b] - p[a]
        ln = math.hypot(d[0], d[1])
        seg = p[a + 1:b] - p[a]
        dist = np.abs(seg[:, 0] * d[1] - seg[:, 1] * d[0]) / ln if ln > 1e-9 else np.hypot(seg[:, 0], seg[:, 1])
        k = int(np.argmax(dist))
        if dist[k] > tol:
            keep[a + 1 + k] = True
            stack += [(a, a + 1 + k), (a + 1 + k, b)]
    return p[keep]


def flat(p):
    return [round(float(v), 1) for v in p.reshape(-1)]


def border_xz(b):
    a = np.asarray(list(b), float).reshape(-1, 4)
    return [round(float(v), 1) for v in a[:, [0, 2]].reshape(-1)]


def bilinear(a, u, v):
    """Sample a 2D array at fractional (column u, row v) indices, clamped."""
    h, w = a.shape
    u = np.clip(u, 0, w - 1)
    v = np.clip(v, 0, h - 1)
    u0 = np.minimum(np.floor(u).astype(int), w - 2)
    v0 = np.minimum(np.floor(v).astype(int), h - 2)
    fu, fv = u - u0, v - v0
    return (a[v0, u0] * (1 - fu) * (1 - fv) + a[v0, u0 + 1] * fu * (1 - fv)
            + a[v0 + 1, u0] * (1 - fu) * fv + a[v0 + 1, u0 + 1] * fu * fv)


# ---------------------------------------------------------------- vanilla cache

def vanilla_inputs():
    paths = [tile_path(lev, i) for lev, n, _ in LEVELS for i in range(n * n)]
    return paths + [p for _, p in GRAPHS] + REVOLUTION


def vanilla_key(src):
    h = hashlib.sha1(f"backdrop v{VERSION}".encode())
    inputs = {}
    for p in vanilla_inputs():
        d = src.read(p)
        inputs[p] = sha1(d) if d is not None else None
        h.update(f"{p}={inputs[p]};".encode())
    return h.hexdigest()[:16], inputs


def pda_rgb(rgba):
    """The tile's alpha (land 255, shallows ramping to 0 at ~150 m deep) composited onto a dark sea; the game's bright teal
    shallows are muted (SHALLOW_MUTE) so the editor's own lines stay readable on them."""
    a = rgba[..., 3:4] / 255.0
    rgb = rgba[..., :3].astype(float)
    sea = np.clip((rgb[..., 1:2] - 70.0) / 60.0, 0, 1) * SHALLOW_MUTE      # by colour: teal (G ~190) vs land (G ~40)
    rgb = rgb * (1 - sea) + SEA_DARK * sea
    return np.clip(rgb * a + SEA_DARK * (1 - a), 0, 255).astype(np.uint8)


def build_pda(src, vdir):
    levels = []
    for lev, n, px in LEVELS:
        d = os.path.join(vdir, "pda", lev)
        os.makedirs(d, exist_ok=True)
        missing = 0
        for i in range(n * n):
            data = src.read(tile_path(lev, i))
            r, c = divmod(i, n)
            if data is None:
                missing += 1
                continue
            Image.fromarray(pda_rgb(bc3_decode(data))).save(os.path.join(d, f"{r}_{c}.png"), compress_level=6)
        levels.append({"name": lev, "tiles": n, "px": px, "mpp": WORLD / (n * px), "dir": f"pda/{lev}", "missing": missing})
        print(f"pda {lev}: {n * n - missing} tiles ({WORLD / (n * px):g} m/px)")
    return levels


def build_roads(src):
    out = {"classes": {"road": {"fine": [], "coarse": []}, "major": {"fine": [], "coarse": []}, "rail": {"fine": [], "coarse": []}}}
    n_pts = 0
    for kind, path in GRAPHS:
        data = src.read(path)
        if data is None:
            print(f"roads: {path} missing", file=sys.stderr)
            continue
        vals = adf_values(data)
        ex = vals[1] if len(vals) > 1 else None
        if ex is None or "RoadInfos" not in ex:
            continue
        for ri in ex["RoadInfos"]:
            pts = np.asarray(list(ri["SplinePoints"]), float).reshape(-1, 4)
            if len(pts) < 4:
                continue
            line = catmull(pts)
            cls = kind if kind == "rail" else ("major" if int(ri.get("LaneCount", 2)) >= 4 else "road")
            fine, coarse = simplify(line, 1.5), simplify(line, 16.0)
            out["classes"][cls]["fine"].append(flat(fine))
            out["classes"][cls]["coarse"].append(flat(coarse))
            n_pts += len(fine)
    print("roads: " + ", ".join(f"{k} {len(v['fine'])}" for k, v in out["classes"].items()) + f" ({n_pts} points)")
    return out


def build_places(src):
    out = {"settlements": [], "provinces": [], "regions": []}
    for path in REVOLUTION:
        data = src.read(path)
        if data is None:
            print(f"places: {path} missing", file=sys.stderr)
            continue
        rev = adf_values(data)[0]
        dlc = path.split("/")[1] if path.startswith("dlc/") else ""
        for s in rev["Settlements"]:
            c = list(s["Center"])
            b = border_xz(s["Border"])
            b = b[:-6] if len(b) >= 14 and b[-6:] == b[:6] else b      # the exporter's 3 repeated points
            out["settlements"].append({"name": str(s["Name"]), "type": int(s["Type"]), "invisible": int(s["Invisible"]),
                                       "x": round(c[0], 1), "z": round(c[2], 1), "dlc": dlc, "id": "%016x" % int(s["ID"]),
                                       "border": b})
        for k, key in (("provinces", "Provinces"), ("regions", "Regions")):
            for p in rev[key]:
                out[k].append({"name": str(p["Name"]), "border": border_xz(p["Border"]), "dlc": dlc})
    print(f"places: {len(out['settlements'])} settlements, {len(out['provinces'])} provinces, {len(out['regions'])} regions")
    return out


def upgrade_places(vdir, m, mpath):
    """places.json of an older layout rewritten alone (the PDA images stay): SL needs the settlements' borders."""
    json.dump(build_places(Source()), open(os.path.join(vdir, "places.json"), "w", encoding="utf-8"), separators=(",", ":"),
              ensure_ascii=False)
    m["places_version"] = PLACES_VERSION
    json.dump(m, open(mpath, "w", encoding="utf-8"), indent=1)
    return m


def vanilla(force=False, check=False):
    vdir = os.path.join(OUT, "vanilla")
    mpath = os.path.join(vdir, "manifest.json")
    if os.path.exists(mpath) and not force:
        m = json.load(open(mpath, encoding="utf-8"))
        if m.get("version") == VERSION and not check:
            return m if m.get("places_version", 1) >= PLACES_VERSION else upgrade_places(vdir, m, mpath)
        src = Source()
        if m.get("version") == VERSION:
            key, _ = vanilla_key(src)
            if key == m.get("key"):
                print(f"vanilla backdrop up to date ({key})")
                return m
    else:
        src = Source()
    t = time.time()
    key, inputs = vanilla_key(src)
    os.makedirs(vdir, exist_ok=True)
    levels = build_pda(src, vdir)
    json.dump(build_roads(src), open(os.path.join(vdir, "roads.json"), "w", encoding="utf-8"), separators=(",", ":"))
    json.dump(build_places(src), open(os.path.join(vdir, "places.json"), "w", encoding="utf-8"), separators=(",", ":"),
              ensure_ascii=False)
    m = {"version": VERSION, "key": key, "world_min": WORLD_MIN, "world_size": WORLD, "orientation": "row 0 = Z min (north)",
         "pda": levels, "roads": "roads.json", "places": "places.json", "inputs": inputs, "places_version": PLACES_VERSION}
    json.dump(m, open(mpath, "w", encoding="utf-8"), indent=1)
    print(f"vanilla backdrop {key} written in {time.time() - t:.1f} s")
    return m


# ---------------------------------------------------------------- island hillshade

TINT = ([0, 3, 40, 150, 350, 600, 900],                                # metres above sea
        [(196, 182, 130), (128, 152, 88), (92, 130, 72), (104, 118, 74), (132, 114, 92), (164, 158, 152), (236, 236, 236)])
LIGHT = np.array([-math.cos(math.radians(45)) * math.sqrt(0.5), math.sin(math.radians(45)),
                  -math.cos(math.radians(45)) * math.sqrt(0.5)])    # from the north-west (−X, −Z), 45° up; (x, y, z)


def read_heightmap(path, lo, hi):
    """Metres above sea, image as stored (row 0 = Z max, the HeightmapIsland convention), like terrain_gen.HeightmapIsland."""
    if path.lower().endswith(".npy"):
        return np.load(path, mmap_mode="r")                   # heights_on_grid reads only what it needs: a 65 km map is 4 GB
    if path.lower().endswith((".r16", ".raw")):
        raw = np.fromfile(path, "<u2")
        n = int(round(math.sqrt(raw.size)))
        return lo + raw.reshape(n, n).astype(np.float64) / 65535.0 * (hi - lo)
    im = Image.open(path)
    v = np.asarray(im).astype(np.float64)
    if v.ndim == 3:
        v = v[..., 0]
    vmax = 255.0 if im.mode in ("L", "P", "RGB", "RGBA", "LA") else 65535.0
    return lo + v / vmax * (hi - lo)


def island_res(cells):
    """Output pixels (w, h): 2 m per pixel, at most 4096 per side."""
    nx, nz = cells
    s = min(2048.0, 4096.0 / max(nx, nz))
    return int(nx * s), int(nz * s)


def heights_on_grid(hm, cells, res):
    """Heights at the output pixel centres, row 0 = Z min. hm: as stored (row 0 = Z max, first/last row/column on the borders)."""
    a = hm[::-1]                                             # row 0 = Z min
    rows, cols = a.shape
    w, h = res
    step = max(1, min((cols - 1) // w, (rows - 1) // h))     # pixels further apart than the nodes: every step-th node is enough
    u = (np.arange(w) + 0.5) / w * (cols - 1) / step
    v = (np.arange(h) + 0.5) / h * (rows - 1) / step
    U, V = np.meshgrid(u, v)
    return bilinear(np.array(a[::step, ::step], np.float32), U, V)


def relief_params(peak):
    """(contour interval m, hillshade exaggeration) for an island whose highest point is `peak` m: low islands get closer
    contours and steeper-looking shading, so a 70 m hill is not a flat disc (BUGFIX-A R2-1). The editor's live sculpt relief
    (core/channels/height_relief.gd) uses the same rule."""
    contour = 10.0 if peak < 120 else 25.0 if peak < 500 else 50.0
    return contour, float(np.clip(300.0 / max(peak, 1.0), 1.0, 6.0))


def hillshade_rgba(H, mpp):
    """RGBA uint8: height tint + hillshade on land (exaggerated on low islands), teal fading out to ~150 m deep, a coastline at
    sea level, contours every relief_params() m (every 5th darker)."""
    contour, zf = relief_params(float(H.max()))
    f32 = np.float32
    H = np.asarray(H, dtype=f32)                             # float32 throughout: 16 Mpx islands, ~2.5x faster than float64
    gz, gx = np.gradient(H, f32(mpp))
    slope_px = np.hypot(gx, gz) * f32(mpp) + f32(1e-6)       # metres of height per pixel (true slope)
    gz, gx = gz * f32(zf), gx * f32(zf)                      # shading only; the contours use the true slope
    shade = np.clip((f32(LIGHT[1]) - gx * f32(LIGHT[0]) - gz * f32(LIGHT[2])) / np.sqrt(gx * gx + gz * gz + f32(1)), 0, 1)
    del gx, gz
    sh3 = (f32(0.45) + f32(0.75) * shade)[..., None]
    tint = np.stack([np.interp(H, TINT[0], [c[k] for c in TINT[1]]).astype(f32) for k in range(3)], -1)
    land = tint * sh3
    del tint
    depth = np.clip(-H, 0, None)
    sea = np.array([60.0, 170.0, 175.0], dtype=f32) * (f32(0.75) + f32(0.35) * shade[..., None])
    rgb = np.where((H >= 0)[..., None], land, sea)
    del land, sea
    alpha = np.where(H >= 0, f32(255), np.interp(depth, [0, 10, 40, 150], [230, 170, 90, 0]).astype(f32))
    # contours on land (every 5th darker), then the coastline (bright), both ~1 px wide and anti-aliased
    cm = np.abs((H + contour / 2) % contour - contour / 2)
    major = np.abs((H + 2.5 * contour) % (5 * contour) - 2.5 * contour) < contour / 2
    cov = np.where(H > contour / 2, np.clip(1.0 - cm / slope_px, 0, 1) * np.where(major, f32(0.55), f32(0.3)), f32(0)).astype(f32)
    rgb = rgb * (1 - cov[..., None]) + np.array([30.0, 30.0, 30.0], dtype=f32) * cov[..., None]
    coast = np.clip(1.5 - np.abs(H) / slope_px, 0, 1).astype(f32)
    rgb = rgb * (1 - coast[..., None]) + np.array([255.0, 244.0, 205.0], dtype=f32) * coast[..., None]
    alpha = np.maximum(alpha, f32(255) * coast)
    out = np.empty(H.shape + (4,), np.uint8)
    out[..., :3] = np.clip(rgb, 0, 255)
    out[..., 3] = np.clip(alpha, 0, 255)
    return out


def island_layers(proj):
    for layer in proj.layers:
        t = layer.get("terrain") or {}
        if layer.get("kind") != "island" or not (t.get("heightmap") or t.get("shape") is not None):
            continue
        t = layer["terrain"]
        if t.get("base", "seabed") == "vanilla":
            continue                                          # a diff on vanilla ground: nothing to shade on its own (yet)
        yield layer, t


def island_key(hm, lo, hi, cells, sculpt=()):
    """hm: the heightmap's bytes, or its path (read in pieces). sculpt: the layer's sculpt tile paths (terrain_sculpt.inputs); none = the key of every build before H1."""
    tiles = b"".join(os.path.basename(p).encode() + bytes.fromhex(sha1(open(p, "rb").read())) for p in sculpt)
    h = hashlib.sha1(f"backdrop v{VERSION}|{float(lo)!r}|{float(hi)!r}|{cells[0]}x{cells[1]}|".encode())
    if isinstance(hm, bytes):
        h.update(hm)
    else:
        with open(hm, "rb") as f:
            while b := f.read(1 << 24):
                h.update(b)
    if tiles:
        h.update(b"|sculpt|" + tiles)
    return h.hexdigest()[:16]


def sculpted(H, cells, res, sdir):
    """Heights at the output pixel centres (heights_on_grid) plus the layer's sculpt deltas (H1, terrain_sculpt.py), in
    coordinates from the layer origin. The bake also clamps to the seabed and fades the edge; the relief shows neither (as
    for the heightmap itself)."""
    import terrain_sculpt
    d = terrain_sculpt.Deltas(sdir, 0.0, 0.0, cells)
    if not d:
        return H
    w, h = res
    X, Z = np.meshgrid((np.arange(w) + 0.5) * cells[0] * CELL12 / w, (np.arange(h) + 0.5) * cells[1] * CELL12 / h)
    return np.clip(H + d(X, Z), *terrain_sculpt.LIMITS)


def island_source(proj, layer, t):
    """What an island layer's ground is made of, as it is on disk: {hm (file), range (lo, hi), cells, sculpt (folder), tiles (the sculpt tiles inside
    the extent)}; ValueError when there is nothing usable. Shared by the map's relief below and the project previews (project_previews.py)."""
    import terrain_sculpt
    import terrain_shape
    hm = terrain_shape.layer_source(t, layer["_dir"])     # terrain.heightmap, else the rendered terrain.shape (SH1a; cached by its spec)
    if not os.path.exists(hm):
        raise ValueError("heightmap %s missing" % hm)
    lo, hi = (t.get("hm_range") or [-200, 800])[:2]
    cells = tuple(int(c) for c in (t.get("cells") or [1, 1]))
    sdir = proj.layer_file(layer, "sculpt")
    tiles = terrain_sculpt.inputs(sdir, cells)
    bad = terrain_sculpt.check(sdir, cells)[0]
    if bad:
        print(f"{layer['id']}: sculpt tiles ignored: {'; '.join(bad)}", file=sys.stderr)
        tiles = []
    return {"hm": hm, "range": (float(lo), float(hi)), "cells": cells, "sculpt": sdir, "tiles": tiles}


def island_heights(src, res):
    """float32 metres above sea at the centres of res = (w, h) pixels over the layer's extent, row 0 = Z min: an island_source's ground with its sculpt."""
    H = heights_on_grid(read_heightmap(src["hm"], *src["range"]), src["cells"], res).astype(np.float32)
    return sculpted(H, src["cells"], res, src["sculpt"]) if src["tiles"] else H


def project(path, force=False, overrides=None):
    """Hillshades of the project's island layers. overrides: {layer id: layer.json fields} from the editor's live (maybe unsaved)
    document, replacing those of the layer on disk (a relative heightmap still resolves in the layer's folder)."""
    import jc3proj
    proj = jc3proj.Project(path)
    for layer in proj.layers:
        for k, v in (overrides or {}).get(layer.get("id"), {}).items():
            if not k.startswith("_") and k != "id":
                layer[k] = v
    idir = os.path.join(OUT, "islands")
    os.makedirs(idir, exist_ok=True)
    layers = {}
    for layer, t in island_layers(proj):
        try:
            src = island_source(proj, layer, t)
        except ValueError as e:
            print(f"{layer['id']}: {e}", file=sys.stderr)
            continue
        cells = src["cells"]
        key = island_key(src["hm"], *src["range"], cells, src["tiles"])
        png = os.path.join(idir, key + ".png")
        if force or not os.path.exists(png):
            t0 = time.time()
            res = island_res(cells)
            H = island_heights(src, res)
            Image.fromarray(hillshade_rgba(H, cells[0] * CELL12 / res[0]), "RGBA").save(png)
            print(f"{layer['id']}: hillshade {res[0]}x{res[1]} -> islands/{key}.png ({time.time() - t0:.1f} s)")
        layers[layer["id"]] = {"name": layer.get("name", ""), "png": f"islands/{key}.png", "key": key,
                               "size": [cells[0] * CELL12, cells[1] * CELL12], "origin": layer.get("origin", [0, 0]),
                               "heightmap": t.get("heightmap") or "shape:%s" % t["shape"].get("preset")}
    m = {"version": VERSION, "project": os.path.abspath(path), "layers": layers}
    os.makedirs(os.path.join(OUT, "projects"), exist_ok=True)
    mpath = os.path.join(OUT, "projects", proj.name + ".json")
    json.dump(m, open(mpath, "w", encoding="utf-8"), indent=1)
    return mpath, m


# ---------------------------------------------------------------- alignment proof

def _mosaic(vdir, lev, n, px, step=1):
    rows = []
    for r in range(n):
        rows.append(np.concatenate([np.asarray(Image.open(os.path.join(vdir, "pda", lev, f"{r}_{c}.png")))[::step, ::step]
                                    for c in range(n)], 1))
    return np.concatenate(rows, 0)


def _alpha_mosaic(src, lev, n):
    """The PDA level's alpha (land / shallows, docs/world-data.md) as one image, row 0 = Z min."""
    return np.concatenate([np.concatenate([bc3_decode(src.read(tile_path(lev, r * n + c)))[..., 3] for c in range(n)], 1)
                           for r in range(n)], 0)


def _iou(a, b):
    return float((a & b).sum() / max(1, (a | b).sum()))


def _shift_scores(a, b, k):
    """IoU of a against b shifted by (dz, dx) in -k..k pixels (b moved), and of the Z-flipped / transposed b."""
    s = {}
    for dz in range(-k, k + 1):
        for dx in range(-k, k + 1):
            s[(dz, dx)] = _iou(a[k:-k, k:-k], np.roll(b, (dz, dx), (0, 1))[k:-k, k:-k])
    best = max(s, key=s.get)
    return {"best_shift_px": list(best), "iou_best": round(s[best], 4), "iou_0": round(s[(0, 0)], 4),
            "iou_flipped_z": round(_iou(a, b[::-1]), 4), "iou_transposed": round(_iou(a, b.T), 4)}


def align():
    src = Source()
    m = vanilla()
    vdir = os.path.join(OUT, "vanilla")
    rep = {}
    # 1. PDA land vs the global heightfield (512², node i at i·64 − 16384, row = Z; docs/world-data.md) at the PDA pixel centres
    hf = np.frombuffer(src.read("terrain/global_heightfield.rawc"), "<f4").reshape(512, 512).astype(float)
    for lev, n in (("world", 1), ("zoom1", 4)):
        alpha = _alpha_mosaic(src, lev, n)
        N = alpha.shape[0]
        c = (np.arange(N) + 0.5) * WORLD / N + WORLD_MIN
        X, Z = np.meshgrid(c, c)
        h = bilinear(hf, (X - WORLD_MIN) / 64.0, (Z - WORLD_MIN) / 64.0)
        rep[f"pda_{lev}_vs_heightfield"] = _shift_scores(h > SEA_Y, alpha >= 128, 3)
    # 2. vanilla roads on the zoom3 map: road pixels are pale blue lines (terrain_gen_pda line style)
    roads = json.load(open(os.path.join(vdir, "roads.json"), encoding="utf-8"))
    pts = np.concatenate([np.asarray(p).reshape(-1, 2) for cls in ("road", "major") for p in roads["classes"][cls]["fine"]])
    z3 = _mosaic(vdir, "zoom3", 16, 512).astype(float)
    mpp = WORLD / z3.shape[0]
    lum = z3.mean(-1)
    bright = (lum > 95) & (z3[..., 2] > z3[..., 0] + 15)
    col = ((pts[:, 0] - WORLD_MIN) / mpp).astype(int)
    row = ((pts[:, 1] - WORLD_MIN) / mpp).astype(int)
    R, C = z3.shape[:2]
    hit = lambda dz, dx: float(bright[np.clip(row + dz, 0, R - 1), np.clip(col + dx, 0, C - 1)].mean())
    grid = {(dz, dx): hit(dz, dx) for dz in range(-4, 5) for dx in range(-4, 5)}
    best = max(grid, key=grid.get)
    flipped = float(bright[np.clip(R - 1 - row, 0, R - 1), np.clip(col, 0, C - 1)].mean())
    hits = {"best_shift_px": list(best), "best": round(grid[best], 4), "at_0": round(grid[(0, 0)], 4),
            "at_dz_pm4": [round(grid[(-4, 0)], 4), round(grid[(4, 0)], 4)], "at_dx_pm4": [round(grid[(0, -4)], 4), round(grid[(0, 4)], 4)]}
    rep["roads_on_pda_zoom3"] = {"points": int(len(pts)), **hits, "flipped_z": round(flipped, 4)}
    # 3. settlement centres on PDA land (world map)
    places = json.load(open(os.path.join(vdir, "places.json"), encoding="utf-8"))
    wl = _alpha_mosaic(src, "world", 1) >= 128
    base = [s for s in places["settlements"] if not s["dlc"]]       # the DLC ones sit on DLC islands / rigs / in the air
    sx = np.array([s["x"] for s in base])
    sz = np.array([s["z"] for s in base])
    on = lambda zz: float(wl[np.clip(((zz - WORLD_MIN) / 32).astype(int), 0, 1023), np.clip(((sx - WORLD_MIN) / 32).astype(int), 0, 1023)].mean())
    rep["base_settlements_on_pda_land"] = {"n": int(len(sx)), "rate": round(on(sz), 4), "rate_flipped_z": round(on(-sz), 4)}
    # 4. the island: our hillshade's land vs the island's own generated PDA zoom3 tiles of the last build (cell 12_01_05)
    import jc3proj
    proj_path = os.path.join(WS, "projects", "hm_island.jc3proj")
    built = os.path.join(WS, "build", "hm_island", "out", "textures", "ui", "zoom3")
    if os.path.isdir(built):
        _, pm = project(proj_path)
        layer = next(iter(pm["layers"].values()))
        ox, oz = layer["origin"]
        img = np.asarray(Image.open(os.path.join(OUT, layer["png"])))
        ours = img[1::2, 1::2, 3] == 255                    # land (+ the 1 px coastline); 2 m -> 4 m pixels
        c0, r0 = int((ox - WORLD_MIN) / mpp), int((oz - WORLD_MIN) / mpp)
        theirs = np.zeros_like(ours)
        for i in os.listdir(built):
            k = int(i.split(".")[0])
            tr, tc = divmod(k, 16)
            px = bc3_decode(open(os.path.join(built, i), "rb").read())
            y0, x0 = tr * 512 - r0, tc * 512 - c0
            ys, xs = max(0, y0), max(0, x0)
            ye, xe = min(ours.shape[0], y0 + 512), min(ours.shape[1], x0 + 512)
            if ye > ys and xe > xs:
                theirs[ys:ye, xs:xe] = px[ys - y0:ye - y0, xs - x0:xe - x0, 3] >= 250
        rep["island_hillshade_vs_built_pda"] = {"origin": [ox, oz], "tiles": sorted(os.listdir(built)),
                                                **_shift_scores(ours, theirs, 4)}
    print(json.dumps(rep, indent=1))
    json.dump(rep, open(os.path.join(OUT, "align.json"), "w"), indent=1)
    return rep


# ---------------------------------------------------------------- CLI

def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    force = "--force" in rest
    args = [a for a in rest if not a.startswith("--")]
    opts = dict(a[2:].split("=", 1) for a in rest if a.startswith("--") and "=" in a)
    if cmd == "vanilla":
        vanilla(force=force, check="--check" in rest)
    elif cmd in ("project", "ensure"):
        if not args:
            print("need a project path", file=sys.stderr)
            return 2
        if cmd == "ensure":
            vanilla()
        overrides = json.load(open(opts["layers"], encoding="utf-8")) if opts.get("layers") else None
        mpath, m = project(args[0], force=force, overrides=overrides)
        heights = None
        if cmd == "ensure":            # the islands' float heights for the editor (brush, placement before the first build)
            try:
                import heightsrc
                heights = heightsrc.export(args[0])
                for e in heights["errors"]:
                    print("backdrop: heights: " + e, file=sys.stderr)
            except Exception as e:     # the backdrop itself is done; heights are a convenience
                print("backdrop: heights failed: %s" % e, file=sys.stderr)
        if "--json" in rest:
            print(json.dumps({"vanilla": os.path.join(OUT, "vanilla", "manifest.json"), "project": mpath,
                              "heights": bool(heights and heights["ok"])}))
        else:
            print(f"{mpath}: {len(m['layers'])} island layer(s)")
    elif cmd == "align":
        align()
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
