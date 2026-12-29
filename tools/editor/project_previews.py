"""Pictures of whole projects for the editor's project list (docs/editor-architecture.md "Project list"): the islands of a project as a block cut out
of the world, seen from the south at a slant, with its sea, sun shadows, painted ground, roads, buildings and lakes. Drawn on the CPU (numpy):
no GPU, no game, no build needed.

Usage (from workspace/):
  python tools/editor/project_previews.py ensure --list FILE [--out DIR] [--force]
      a picture for every project folder named in FILE (one per line). A project whose picture is still right is not drawn again. One line per
      project on stdout, tab separated, as soon as it is known:
        ready <project> <png>          failed <project> <why, in words>
  python tools/editor/project_previews.py one <project.jc3proj> [--out DIR] [--force]
      the same for one project

DIR (default build/cache/project_previews): <key>.png (WIDTH x HEIGHT, transparent round the block) and index.json {"projects": {<folder, lower case,
/ separators>: {"key", "png" | "error"}}}, which the list reads to show the last picture at once while this runs. The key covers what is drawn
(input_key), not where the project lies or when it was saved: a moved or copied project keeps its picture, an edited one gets a new one.
"""
import hashlib
import json
import math
import os
import sys
import time

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
import backdrop  # noqa: E402  (the islands' heights and the height colours of the editor's map)
import jc3proj  # noqa: E402
import project_paths  # noqa: E402

VERSION = 1                      # bump when the look changes: every key changes with it
OUT = os.path.join(WS, "build", "cache", "project_previews")
WIDTH, HEIGHT, SS = 640, 400, 2  # px of the picture, supersampling
GRID = 1024                      # ground samples along the block's longer side (never finer than FINEST m)
FINEST = 2.0                     # m: the ground's own grid
MARGIN = 0.16                    # sea left round the land, share of the land's longer side
PITCH, YAW = 34.0, 24.0          # the camera: degrees down, degrees turned from due north
SUN = np.array([-0.74, 0.55, 0.2]) / np.linalg.norm([-0.74, 0.55, 0.2])       # to the sun (x east, y up, z south): from the left of the viewer
SEA_FLOOR = -120.0               # m: open sea between the islands of a project, and under a ground nobody knows
BIG = 32 << 20                   # bytes: a larger file goes into the key by size and time, not by content
CELL = 4096.0

ROCK, SNOW = np.array([124.0, 116.0, 106.0]), np.array([240.0, 242.0, 246.0])
SHALLOW, DEEP = np.array([74.0, 186.0, 186.0]), np.array([16.0, 62.0, 96.0])
EARTH = np.array([92.0, 74.0, 58.0])                                      # the cut through the ground
ROAD, RAIL, HOUSE = (206, 198, 180), (92, 84, 80), (238, 226, 206)


class NoPreview(ValueError):
    """There is nothing to draw; the text says why, for the user."""


# ---------------------------------------------------------------- what the picture is made of

def file_key(path):
    st = os.stat(path)
    if st.st_size > BIG:
        return "%d %d" % (st.st_size, st.st_mtime_ns)
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def paint_layers(proj, layer):
    """[(look, colour, {(i, j): tile file})] of a layer's painted ground, bottom to top."""
    import terrain_paint
    looks, out = terrain_paint.looks(), []
    for e in layer["_entities"]:
        if e.get("kind") != "paint_layer":
            continue
        look = (e.get("props") or {}).get("look", "forest")
        tiles = terrain_paint.tile_files(proj.layer_file(layer, os.path.join("paint", e["id"])))
        if tiles and look in looks and look != "custom":            # a custom mix has no colour of its own (its swatch is a marker)
            out.append((look, looks[look]["color"], tiles))
    return out


def collect(path):
    """The project's enabled islands with everything that is drawn, and the key of it all."""
    proj = jc3proj.Project(path)
    islands = [(la, t) for la, t in backdrop.island_layers(proj) if la.get("enabled", True)]
    if not islands:
        if any(la.get("kind") == "island" for la in proj.layers):
            raise NoPreview("Its islands change the original map: there is no island of its own to draw")
        raise NoPreview("There is no island in this project yet")
    h = hashlib.sha1(("project preview v%d" % VERSION).encode())
    out = []
    for layer, t in islands:
        try:
            src = backdrop.island_source(proj, layer, t)
        except ValueError as e:
            raise NoPreview("The ground of %s cannot be read: %s" % (layer.get("name") or layer["id"], e))
        paint = paint_layers(proj, layer)
        out.append({"layer": layer, "src": src, "origin": jc3proj.layer_origin(layer), "paint": paint})
        h.update(json.dumps([layer["origin"], src["range"], src["cells"], [p[0] for p in paint]]).encode())
        files = [src["hm"]] + src["tiles"] + [f for _, _, tiles in paint for _, f in sorted(tiles.items())]
        h.update("|".join(os.path.basename(f) + file_key(f) for f in files).encode())
    drawn = [f for f in jc3proj.flatten(proj) if f["kind"] in ("road", "rail", "building", "landmark", "water_box")]
    for f in drawn:
        w = f["world"]
        h.update(json.dumps([f["kind"], w.pos, w.yaw, f["props"].get("points"), f["props"].get("size"), f["props"].get("closed")]).encode())
    return out, drawn, h.hexdigest()[:16]


# ---------------------------------------------------------------- the ground, seen from above

class Ground:
    """Heights (m above sea) and colours of the block round the islands, on a grid of n x m samples; row 0 = north (Z min)."""

    def __init__(self, islands, drawn):
        self.boxes = [(ox, oz, ox + i["src"]["cells"][0] * CELL, oz + i["src"]["cells"][1] * CELL) for i in islands for ox, oz in [i["origin"]]]
        self._heights(islands, 256)
        row, col = np.nonzero(self.h > 0.5)                       # the block: the land and some sea round it, inside the islands' extent
        if len(row):
            x, z = self.x0 + (col + 0.5) * self.mpp, self.z0 + (row + 0.5) * self.mpp
            pad = MARGIN * max(x.max() - x.min(), z.max() - z.min()) + 2 * self.mpp
            block = (x.min() - pad, z.min() - pad, x.max() + pad, z.max() + pad)
        else:
            block = None
        self._heights(islands, GRID, block)
        peak = float(self.h.max())
        self.exag = float(np.clip(0.15 * max(self.w, self.d) / max(peak, 1.0), 1.0, 5.0))   # a flat island still shows its hills
        self.level = np.zeros_like(self.h)                        # the water surface over each sample
        self._lakes(drawn)
        self._colour(islands, drawn)

    def _heights(self, islands, n, block=None):
        """Fills h, x0, z0, w, d, mpp, cols, rows and part_of (each island's pixels: (c0, r0, c1, r1), partly outside the block) at n samples along the
        longer side of block = (x0, z0, x1, z1), cut to the islands' extent (None: all of it)."""
        x0, z0, x1, z1 = (f(b[k] for b in self.boxes) for k, f in enumerate((min, min, max, max)))
        if block:
            x0, z0, x1, z1 = max(x0, block[0]), max(z0, block[1]), min(x1, block[2]), min(z1, block[3])
        self.mpp = max(FINEST, max(x1 - x0, z1 - z0) / n)
        self.x0, self.z0 = x0, z0
        self.cols, self.rows = max(2, int((x1 - x0) / self.mpp)), max(2, int((z1 - z0) / self.mpp))
        self.w, self.d = self.cols * self.mpp, self.rows * self.mpp
        self.h = np.full((self.rows, self.cols), SEA_FLOOR, np.float32)
        self.part_of = []
        for i, b in zip(islands, self.boxes):
            c0, r0 = round((b[0] - x0) / self.mpp), round((b[1] - z0) / self.mpp)
            c1, r1 = round((b[2] - x0) / self.mpp), round((b[3] - z0) / self.mpp)
            self.part_of.append((c0, r0, c1, r1))
            into, of = self._cut((c0, r0, c1, r1))
            part = backdrop.island_heights(i["src"], (c1 - c0, r1 - r0))[of]
            self.h[into] = np.maximum(self.h[into], part) if len(islands) > 1 else part

    def _cut(self, box):
        """(where in the block, which part of itself) of an island's pixel box."""
        c0, r0, c1, r1 = box
        a, b, c, d = max(0, r0), min(self.rows, r1), max(0, c0), min(self.cols, c1)
        return (slice(a, b), slice(c, d)), (slice(a - r0, b - r0), slice(c - c0, d - c0))

    def px(self, x, z):
        return (np.asarray(x) - self.x0) / self.mpp, (np.asarray(z) - self.z0) / self.mpp

    def _lakes(self, drawn):
        for f in drawn:
            if f["kind"] != "water_box":
                continue
            x, y, z = f["world"].pos
            sx, sz = (float(v) for v in f["props"].get("size", [100, 100]))
            if round(f["world"].yaw % 360) % 180 == 90:
                sx, sz = sz, sx
            (c0, c1), (r0, r1) = self.px([x - sx / 2, x + sx / 2], [z - sz / 2, z + sz / 2])
            part = (slice(max(0, int(r0)), max(0, math.ceil(r1))), slice(max(0, int(c0)), max(0, math.ceil(c1))))
            s = y - backdrop.SEA_Y
            lower = self.h[part] < s
            self.level[part][lower] = np.maximum(self.level[part][lower], s)

    def _colour(self, islands, drawn):
        H, f32 = self.h, np.float32
        gz, gx = np.gradient(H, f32(self.mpp))
        steep = np.hypot(gx, gz)
        rgb = np.stack([np.interp(H, backdrop.TINT[0], [c[k] for c in backdrop.TINT[1]]) for k in range(3)], -1).astype(f32)
        rock = np.clip((steep - 0.7) / 0.6, 0, 1)[..., None] * (H > 2)[..., None]
        rgb = rgb * (1 - rock) + ROCK.astype(f32) * rock
        for i, box in zip(islands, self.part_of):
            into, of = self._cut(box)
            for _, colour, tiles in i["paint"]:
                a = self._mask(tiles, i["src"]["cells"], (box[2] - box[0], box[3] - box[1]))[of][..., None]
                rgb[into] = rgb[into] * (1 - 0.8 * a) + np.array(colour, f32) * 255 * 0.8 * a
        rgb = self._lines(rgb, drawn)
        # light: the sun on the (exaggerated) slopes, its shadows, a blue sky from above
        e = f32(self.exag)
        n = np.stack([-gx * e, np.ones_like(gx), -gz * e], -1)
        n /= np.linalg.norm(n, axis=-1, keepdims=True)
        lit = np.clip(n @ SUN.astype(f32), 0, 1) * (1 - 0.65 * self._shadow())
        self.rgb = rgb * (lit[..., None] * np.array([1.12, 1.06, 0.94], f32) + n[..., 1:2] * np.array([0.34, 0.38, 0.45], f32))
        # the water over it
        depth = np.clip(self.level - H, 0, None)
        clear = np.exp(-depth / 9.0)[..., None]
        t = np.clip(depth / 90.0, 0, 1)[..., None] ** 0.6
        sea = (SHALLOW * (1 - t) + DEEP * t).astype(f32)
        wet = depth > 0
        water = self.rgb * clear * 0.75 + sea * (1 - clear * 0.75)
        foam = (np.exp(-depth / 1.2) * 0.35)[..., None]
        self.rgb = np.where(wet[..., None], water * (1 - foam) + 245 * foam, self.rgb).clip(0, 255).astype(f32)
        self.sea = sea

    def _mask(self, tiles, cells, res):
        """The painted share (0..1) of the layer's pixels from its 512 m tiles (terrain_paint: 256 px, row 0 = Z min)."""
        import terrain_paint
        step = max(1, int(min(cells) * CELL / 2.0 / max(res)))     # tile pixels per output pixel (rounded down), 2 m each
        n = max(1, terrain_paint.TILE // step)
        full = Image.new("L", (cells[0] * terrain_paint.TILES_PER_CELL * n, cells[1] * terrain_paint.TILES_PER_CELL * n))
        for (i, j), f in tiles.items():
            with Image.open(f) as im:
                full.paste(im.convert("L").resize((n, n), Image.BOX), (i * n, j * n))
        return np.asarray(full.resize(res, Image.BILINEAR), np.float32) / 255.0

    def _lines(self, rgb, drawn):
        """Roads, rail and buildings painted onto the ground colours (twice the grid's resolution, so thin lines stay thin)."""
        im = Image.new("RGBA", (self.cols * 2, self.rows * 2), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        for f in sorted(drawn, key=lambda f: f["kind"] != "rail"):
            if f["kind"] in ("road", "rail"):
                pts = np.array([f["world"].point(p[:3]) for p in f["props"].get("points") or []], float).reshape(-1, 3)
                if len(pts) < 2:
                    continue
                if f["props"].get("closed"):
                    pts = np.vstack([pts[-1:], pts, pts[:2]])
                else:
                    pts = np.vstack([2 * pts[:1] - pts[1:2], pts, 2 * pts[-1:] - pts[-2:-1]])
                u, v = self.px(*backdrop.catmull(pts, max(8.0, self.mpp * 2)).T)
                width = max(2, round((9.0 if f["kind"] == "road" else 6.0) * 2 / self.mpp))
                d.line([(a * 2, b * 2) for a, b in zip(u, v)], fill=(ROAD if f["kind"] == "road" else RAIL) + (235,), width=width, joint="curve")
            elif f["kind"] in ("building", "landmark"):
                x, _, z = f["world"].pos
                (u, v), r = self.px(x, z), max(1.6, 14.0 / self.mpp)
                d.rectangle([u * 2 - r, v * 2 - r, u * 2 + r, v * 2 + r], fill=HOUSE + (255,))
        a = np.asarray(im.resize((self.cols, self.rows), Image.BOX).convert("RGBa"), np.float32)      # premultiplied: no dark rims
        return rgb * (1 - a[..., 3:] / 255) + a[..., :3]

    def _shadow(self):
        """1 where the ground (or its water) lies in the shadow of ground nearer to the sun: a march towards it over the grid."""
        top = np.maximum(self.h, self.level)
        flat = math.hypot(SUN[0], SUN[2])
        rise = SUN[1] / flat / self.exag * self.mpp                 # m the ray climbs per sample
        dx, dz = SUN[0] / flat, SUN[2] / flat
        reach = int(min(GRID / 2, (float(top.max()) - float(top.min())) / rise)) + 1
        over = np.full(top.shape, -1e9, np.float32)
        k = 1.0
        while k < reach:
            sx, sz = round(dx * k), round(dz * k)
            r = slice(max(0, -sz), self.rows - max(0, sz)), slice(max(0, -sx), self.cols - max(0, sx))
            q = slice(max(0, sz), self.rows - max(0, -sz)), slice(max(0, sx), self.cols - max(0, -sx))
            np.maximum(over[r], top[q] - np.float32(rise * k), out=over[r])
            k += max(1.0, k * 0.04)
        soft = np.clip((over - top) / (4.0 * rise), 0, 1)
        p = np.pad(soft, 1, mode="edge")
        return (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:] + 2 * soft) / 6


# ---------------------------------------------------------------- the view

def render(g):
    """The block as an RGBA picture. For every screen column a line of ground samples from near to far; the first one that reaches a pixel's height is
    the one it shows (a parallel projection, so nothing needs sorting)."""
    W, H = WIDTH * SS, HEIGHT * SS
    p, y = math.radians(PITCH), math.radians(YAW)
    right, away = np.array([math.cos(y), math.sin(y)]), np.array([math.sin(y), -math.cos(y)])      # on the ground (x, z); north = -z
    corners = np.array([[sx * g.w / 2, sz * g.d / 2] for sx in (-1, 1) for sz in (-1, 1)])
    U, V = np.abs(corners @ right).max(), np.abs(corners @ away).max()
    top = np.maximum(g.h, g.level)
    up = g.exag * math.cos(p)                                           # screen height of a metre of ground
    thick = 0.055 * max(g.w, g.d)                                       # the block's side, screen metres before the slant
    lo, hi = -V * math.sin(p) - thick, max(V * math.sin(p), float(_silhouette(g, top, away, up, p)))
    scale = min(W * 0.94 / (2 * U), H * 0.93 / (hi - lo))               # px per screen metre
    cx, cz = g.x0 + g.w / 2, g.z0 + g.d / 2
    n = int(2 * V * math.sin(p) * scale * 1.6) + 2
    s = (np.arange(W) + 0.5 - W / 2) / scale
    v = np.linspace(-V, V, n)
    S, D = np.meshgrid(s, v)                                            # rows near -> far
    u, w = g.px(cx + S * right[0] + D * away[0], cz + S * right[1] + D * away[1])
    inside = (u >= 0) & (u <= g.cols - 1) & (w >= 0) & (w <= g.rows - 1)
    t = backdrop.bilinear(top, u, w)
    Y = np.where(inside, D * math.sin(p) + t * up, -np.inf)
    reach = np.maximum.accumulate(Y, axis=0)
    rows = lo + (hi - lo) / 2 + (H / 2 - np.arange(H) - 0.5) / scale        # screen height of each pixel row, top first
    first = np.argmax(inside, axis=0)
    hit = np.stack([np.searchsorted(reach[:, c], rows) for c in range(W)], 1)
    cols = np.broadcast_to(np.arange(W), hit.shape)
    seen = np.minimum(hit, n - 1)
    out = np.zeros((H, W, 4), np.float32)
    ui, wi = np.clip(np.rint(u).astype(int), 0, g.cols - 1), np.clip(np.rint(w).astype(int), 0, g.rows - 1)
    out[..., :3] = g.rgb[wi[seen, cols], ui[seen, cols]]
    out[..., 3] = np.where((hit < n) & inside.any(0), 255.0, 0.0)
    # the cut: pixels below the near edge of the block
    near = (first, np.arange(W))
    edge = np.where(inside.any(0), Y[near], -np.inf)
    under = (hit == first[None]) & (rows[:, None] < edge[None]) & inside.any(0)[None]
    below = np.broadcast_to((edge[None] - rows[:, None]), hit.shape)       # screen metres under the edge
    ground = backdrop.bilinear(g.h, u[near], w[near])
    water = np.clip(t[near] - ground, 0, None) * up                         # how much of the cut is water
    is_water = under & (below < np.broadcast_to(water[None], hit.shape))
    bottom = v[first] * math.sin(p) - thick                                  # flat: `thick` under the sea all round
    fade = np.clip(below / np.maximum(edge - bottom, 1e-6)[None], 0, 1)[..., None]
    shade = 0.92 if YAW == 0 else np.where(v[first] <= _corner(g, right, away, s), 0.92, 0.74)[None, :, None]
    side = np.where(is_water[..., None], SHALLOW * 0.45 * (1 - fade) + DEEP * (0.55 + 0.45 * (1 - fade)), EARTH * (1.15 - 0.45 * fade))
    out[..., :3] = np.where(under[..., None], side * shade, out[..., :3])
    out[..., 3] = np.where(rows[:, None] < bottom[None], 0.0, out[..., 3])
    rgba = out.clip(0, 255)
    rgba[..., :3] *= rgba[..., 3:] / 255                                     # premultiplied for the scaling: no dark rims
    im = Image.fromarray(rgba.astype(np.uint8), "RGBa").resize((WIDTH, HEIGHT), Image.BOX)
    return im.convert("RGBA")


def _silhouette(g, top, away, up, p):
    """The highest screen height any ground sample reaches."""
    x, z = (np.arange(g.cols) * g.mpp - g.w / 2), (np.arange(g.rows) * g.mpp - g.d / 2)
    return (top * up + (x[None] * away[0] + z[:, None] * away[1]) * math.sin(p)).max()


def _corner(g, right, away, s):
    """For each screen column the depth up to which the near edge belongs to the block's south side (else to its east / west side)."""
    z = g.d / 2                                                             # the south side: all of it at this z
    x = (s - z * right[1]) / right[0]
    return x * away[0] + z * away[1] + g.mpp


# ---------------------------------------------------------------- the cache

def norm(path):
    return os.path.abspath(path).replace("\\", "/").rstrip("/").lower()


def read_index(out):
    try:
        with open(os.path.join(out, "index.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d["projects"] if isinstance(d.get("projects"), dict) else {}
    except (OSError, ValueError, AttributeError, KeyError):
        return {}


def write_index(out, projects):
    """Written after every project: two editors may run this at once, so only this run's entries are put into what is there now."""
    now = read_index(out)
    now.update(projects)
    now = {k: v for k, v in now.items() if os.path.exists(os.path.join(k, "project.json"))}
    tmp = os.path.join(out, "index.%d.tmp" % os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": VERSION, "projects": now}, f, indent=1)
    os.replace(tmp, os.path.join(out, "index.json"))
    return now


def prune(out, index):
    """Deletes the pictures no project of the index uses any more."""
    keep = {e.get("key") for e in index.values()}
    for f in os.listdir(out):
        if f.endswith(".png") and f[:-4] not in keep:
            try:
                os.remove(os.path.join(out, f))
            except OSError:
                pass                                                        # another editor shows it right now


def ensure(path, out=OUT, force=False):
    """(png, "") of a project, drawn when its key has no picture yet; (None, why) when there is nothing to draw."""
    os.makedirs(out, exist_ok=True)
    try:
        islands, drawn, key = collect(path)
        png = os.path.join(out, key + ".png")
        if force or not os.path.exists(png):
            tmp = "%s.%d.tmp" % (png, os.getpid())
            render(Ground(islands, drawn)).save(tmp, "PNG")
            os.replace(tmp, png)
        entry, res = {"key": key, "png": key + ".png"}, (png.replace("\\", "/"), "")
    except (NoPreview, project_paths.ProjectRefused) as e:
        entry, res = {"key": "", "error": str(e)}, (None, str(e))
    except (OSError, ValueError, KeyError, TypeError, IndexError) as e:      # a damaged project: its card says so, the others go on
        why = "The project cannot be read (%s: %s)" % (type(e).__name__, e)
        entry, res = {"key": "", "error": why}, (None, why)
    return res + (write_index(out, {norm(path): entry}),)


def main(argv):
    opts, args, it = {}, [], iter(argv)
    for a in it:
        if a in ("--list", "--out"):
            opts[a] = next(it, "")
        elif a == "--force":
            opts[a] = True
        else:
            args.append(a)
    out = opts.get("--out") or OUT
    if args[:1] == ["one"] and len(args) == 2:
        paths = args[1:]
    elif args == ["ensure"] and opts.get("--list"):
        with open(opts["--list"], encoding="utf-8") as f:
            paths = [ln.strip() for ln in f if ln.strip()]
    else:
        print(__doc__)
        return 2
    import priority
    priority.lower("below")                                                 # the editor and a running game go first
    index = None
    for p in paths:
        t0 = time.time()
        png, why, index = ensure(p, out, bool(opts.get("--force")))
        print("\t".join(["ready", p, png] if png else ["failed", p, " ".join(why.split())]), flush=True)
        if args[0] == "one":
            print("%.1f s" % (time.time() - t0), file=sys.stderr)
    if index is not None:
        prune(out, index)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
