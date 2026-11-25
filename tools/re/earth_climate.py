"""Climate zones of the Earth layer (docs/work-plans/europe-biomes.md CZ0 + CZ1): one coarse share raster per zone, read by the generator.

Source: the Koeppen-Geiger 1 km map, 1991-2020 (Beck et al. 2023, Scientific Data 10:724, CC BY 4.0, figshare 21789074, koppen_geiger_tif.zip,
file 1991_2020/koppen_geiger_0p00833333.tif; 1/120 degree, row 0 = 90 N, column 0 = 180 W, 0 = sea). Not in git: build/earth/climate_src/.

    import earth_climate
    c = earth_climate.load("build/earth/europe65/climate")
    w = c.weights(x, z)                     # world x, z arrays of any shape -> float32 (..., len(c.zones)), shares that sum to 1
    c.zones                                 # ('mediterranean', 'temperate', 'continental', 'boreal', 'arctic', 'tundra', 'steppe', 'desert')
    c.zones_in(x0, z0, x1, z1)              # the zone indices with a share in that box: a patch loads only those
    c.digest(x0, z0, x1, z1)                # sha1 of the raster values that box reads: for the patch cache key

The raster: zones.npy, uint8 shares of shape (rows, cols, zones), row 0 = z min (north), column 0 = x min, `texel` metres per texel (32: about 3 real km
at 50 N). A texel's centre is at ox + (col + 0.5) * texel; beyond the outer texel centres the value holds. 8 zones x 2048^2 = 33 MB, memory-mapped. meta.json
holds the layout and the settings.

How a texel gets its shares: `ss` x `ss` samples of the 1 km map, each Koeppen class to its zone (KOPPEN). Sea samples don't count, and a texel with no land
sample takes the shares of the land around it (pull-push), because our coast is not exactly the map's. Then box blurs (three passes) so borders blend: `blur_m`
for the climate zones, the much smaller `tundra_blur_m` for the tundra, which is often a narrow band along a ridge. Then the arctic overlay: land north of about 70 N (`arctic_lat`) is winter whatever its Koeppen class, a latitude line blended over `arctic_band_m`.

Run (from workspace/, python -E -P, numpy + PIL only; the source is downloaded data, so never run Python from inside its folder):
  python -E -P tools/re/earth_climate.py extract ZIP DIR        the 1 km map + legend out of the zip (by name, nothing else)
  python -E -P tools/re/earth_climate.py build TIF OUT [--profile europe65] [--texel 32] [--ss 4] [--blur-m 384] [--tundra-blur-m 64] [--arctic-lat 70] [--arctic-band-m 1024]
  python -E -P tools/re/earth_climate.py check OUT              the known points of the plan, printed; exit 1 when one is wrong
  python -E -P tools/re/earth_climate.py preview OUT PNG [--heightmap NPY]
  python -E -P tools/re/earth_climate.py overlay OUT --heightmap NPY    the editor's overlay again, clear over the sea
  python -E -P tools/re/earth_climate.py material-options       the zone table's material list: tools/editor/schema/options/terrain_materials.json
"""
import argparse
import hashlib
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earth_proj  # noqa: E402

ZONES = ("mediterranean", "temperate", "continental", "boreal", "arctic", "tundra", "steppe", "desert")
ZI = {n: i for i, n in enumerate(ZONES)}

# Koeppen class number (the archive's legend.txt) -> zone. The tropical classes hardly occur in the window (southern Egypt, Arabia): their nearest look.
# Arctic takes no class: it is the latitude overlay.
KOPPEN = {1: "temperate", 2: "temperate", 3: "steppe",                                    # Af Am Aw
          4: "desert", 5: "desert", 6: "steppe", 7: "steppe",                             # BWh BWk BSh BSk
          8: "mediterranean", 9: "mediterranean", 10: "mediterranean",                    # Csa Csb Csc
          11: "temperate", 12: "temperate", 13: "temperate",                              # Cwa Cwb Cwc
          14: "temperate", 15: "temperate", 16: "temperate",                              # Cfa Cfb Cfc
          17: "continental", 18: "continental", 19: "boreal", 20: "boreal",               # Dsa Dsb Dsc Dsd
          21: "continental", 22: "continental", 23: "boreal", 24: "boreal",               # Dwa Dwb Dwc Dwd
          25: "continental", 26: "continental", 27: "boreal", 28: "boreal",               # Dfa Dfb Dfc Dfd
          29: "tundra", 30: "tundra"}                                                     # ET EF

SEA = 255
KG_PER_DEGREE = 120

# (name, lon, lat, zones that are right). Nordkapp and the high Alps from the plan's CZ0 check, the others to catch a swapped axis.
KNOWN = (("London", -0.13, 51.51, ("temperate",)), ("Paris", 2.35, 48.86, ("temperate",)), ("Rome", 12.50, 41.90, ("mediterranean",)),
         ("Moscow", 37.62, 55.76, ("continental",)), ("Cairo", 31.24, 30.04, ("desert",)), ("Nordkapp", 25.78, 71.17, ("arctic",)),
         ("Mont Blanc", 6.87, 45.83, ("tundra",)), ("Madrid", -3.70, 40.42, ("mediterranean", "steppe")), ("Helsinki", 24.94, 60.17, ("continental", "boreal")),
         ("Northern Sweden", 19.0, 66.0, ("boreal",)), ("Reykjavik interior", -19.0, 64.8, ("tundra",)), ("Ankara", 32.86, 39.93, ("steppe", "continental", "mediterranean")))


def zone_table():
    """256 entries: Koeppen class -> zone index, anything else (0 = sea) -> SEA."""
    t = np.full(256, SEA, dtype=np.uint8)
    for k, name in KOPPEN.items():
        t[k] = ZI[name]
    return t


def box_blur(a, r):
    """Three passes of a (2 r + 1)^2 box over the first two axes, edges held: close to a Gaussian, plain numpy."""
    if r <= 0:
        return a
    n = 2 * r + 1
    for _ in range(3):
        for axis in (0, 1):
            pad = [(r + 1, r) if i == axis else (0, 0) for i in range(a.ndim)]
            c = np.cumsum(np.pad(a, pad, mode="edge"), axis=axis, dtype=np.float64)
            hi = [slice(None)] * a.ndim
            lo = [slice(None)] * a.ndim
            hi[axis] = slice(n, None)
            lo[axis] = slice(None, -n)
            a = (c[tuple(hi)] - c[tuple(lo)]) / n
    return a


def pull_push(shares, valid):
    """Fill the texels where `valid` is False from the valid ones around them: averaged down a pyramid, then back up. shares (rows, cols, zones)."""
    if valid.all() or not valid.any():
        return shares
    pyr = [(shares * valid[..., None], valid.astype(np.float64))]
    while min(pyr[-1][1].shape) > 1:
        s, w = pyr[-1]
        rows, cols = (w.shape[0] + 1) // 2, (w.shape[1] + 1) // 2
        s2 = np.zeros((rows, cols, s.shape[2]))
        w2 = np.zeros((rows, cols))
        ri, ci = np.arange(w.shape[0]) // 2, np.arange(w.shape[1]) // 2
        np.add.at(w2, (ri[:, None], ci[None, :]), w)
        for k in range(s.shape[2]):
            np.add.at(s2[..., k], (ri[:, None], ci[None, :]), s[..., k])
        pyr.append((s2, w2))
    s, w = pyr[-1]
    filled = s / np.maximum(w, 1e-9)[..., None]
    for s, w in reversed(pyr[:-1]):
        ri, ci = np.arange(w.shape[0]) // 2, np.arange(w.shape[1]) // 2
        up = filled[ri[:, None], ci[None, :]]
        own = w > 0
        filled = up.copy()
        filled[own] = s[own] / w[own][..., None]
    out = shares.copy()
    out[~valid] = filled[~valid]
    return out


def shares_from_classes(lookup, xs, zs, texel_count, ss, window):
    """Zone shares per texel, sea not counted. lookup(rows, cols) gives the classes of a grid; xs, zs = the sample positions along each axis
    (texel_count x ss of them). Returns (shares (n, n, sea-free zones ...), land share per texel)."""
    lon, _ = window.world_to_lonlat(xs, np.zeros_like(xs))
    _, lat = window.world_to_lonlat(np.zeros_like(zs), zs)
    cols = np.clip(np.floor((np.asarray(lon) + 180.0) * KG_PER_DEGREE).astype(np.int64), 0, 360 * KG_PER_DEGREE - 1)
    rows = np.clip(np.floor((90.0 - np.asarray(lat)) * KG_PER_DEGREE).astype(np.int64), 0, 180 * KG_PER_DEGREE - 1)
    zone = zone_table()[lookup(rows, cols)]
    n = texel_count
    counts = np.zeros((n, n, len(ZONES)), dtype=np.float64)
    for i in range(len(ZONES)):
        counts[..., i] = (zone == i).reshape(n, ss, n, ss).sum(axis=(1, 3))
    land = counts.sum(axis=2)
    shares = counts / np.maximum(land, 1.0)[..., None]
    return shares, land / float(ss * ss)


def add_arctic(shares, zc, z_line, band_m):
    """The arctic overlay: north = -z, so a texel at z_line - band_m / 2 and further north is all arctic. Smoothstep, the other shares scaled down."""
    t = np.clip((z_line + band_m / 2.0 - zc) / float(band_m), 0.0, 1.0)
    a = t * t * (3.0 - 2.0 * t)
    out = shares * (1.0 - a)[:, None, None]
    out[..., ZI["arctic"]] += np.broadcast_to(a[:, None], out.shape[:2])
    return out


def blend(shares, r, r_tundra):
    """Blur the climate zones widely, and the tundra (bare high ground, often a narrow band along a ridge) only a little: blurred with the rest, Mont Blanc
    was 36 % tundra. The other zones are first filled in under the tundra, so its band leaves no trace in them."""
    t_i = ZI["tundra"]
    t = box_blur(shares[..., t_i], r_tundra)
    rest = shares.copy()
    rest[..., t_i] = 0.0
    rest_sum = rest.sum(axis=2)
    valid = rest_sum > 0.5
    if valid.any():
        rest = pull_push(rest / np.maximum(rest_sum, 1e-9)[..., None], valid)
    rest = box_blur(rest, r)
    rest = rest / np.maximum(rest.sum(axis=2, keepdims=True), 1e-9)
    out = rest * (1.0 - t)[..., None]
    out[..., t_i] = t
    return out


def compute(lookup, window, texel=32, ss=4, blur_m=384, arctic_lat=70.0, arctic_band_m=1024, tundra_blur_m=64):
    """The share raster: float64 (rows, cols, zones), each texel summing to 1, row 0 = z min."""
    size = int(window.size)
    n = size // texel
    step = texel / float(ss)
    xs = window.ox + (np.arange(n * ss) + 0.5) * step
    zs = window.oz + (np.arange(n * ss) + 0.5) * step
    shares, land = shares_from_classes(lookup, xs, zs, n, ss, window)
    shares = pull_push(shares, land > 0)
    shares = blend(shares, int(round(blur_m / float(texel) / 2.0)), int(round(tundra_blur_m / float(texel) / 2.0)))
    zc = window.oz + (np.arange(n) + 0.5) * texel
    _, z_line = window.lonlat_to_world(0.0, float(arctic_lat))
    shares = add_arctic(shares, zc, float(z_line), arctic_band_m)
    return shares / np.maximum(shares.sum(axis=2, keepdims=True), 1e-9)


def to_bytes(shares):
    return np.clip(np.rint(shares * 255.0), 0, 255).astype(np.uint8)


def write(out, shares8, meta):
    os.makedirs(out, exist_ok=True)
    np.save(os.path.join(out, "zones.npy"), shares8)
    meta = dict(meta, zones=list(ZONES), shape=list(shares8.shape), digest=hashlib.sha1(shares8.tobytes()).hexdigest())
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1)
    return meta


class Climate:
    def __init__(self, folder):
        with open(os.path.join(folder, "meta.json"), encoding="utf-8") as f:
            self.meta = json.load(f)
        self.zones = tuple(self.meta["zones"])
        self.texel = float(self.meta["texel"])
        self.ox, self.oz = float(self.meta["ox"]), float(self.meta["oz"])
        self.raster = np.load(os.path.join(folder, "zones.npy"), mmap_mode="r")
        self.rows, self.cols = self.raster.shape[:2]

    def _window(self, x0, z0, x1, z1):
        """The texel rows and columns (end exclusive) that weights() reads for a box."""
        c0 = int(np.clip(np.floor((min(x0, x1) - self.ox) / self.texel - 0.5), 0, self.cols - 1))
        c1 = int(np.clip(np.floor((max(x0, x1) - self.ox) / self.texel - 0.5) + 1, 0, self.cols - 1)) + 1
        r0 = int(np.clip(np.floor((min(z0, z1) - self.oz) / self.texel - 0.5), 0, self.rows - 1))
        r1 = int(np.clip(np.floor((max(z0, z1) - self.oz) / self.texel - 0.5) + 1, 0, self.rows - 1)) + 1
        return r0, r1, c0, c1

    def weights(self, x, z):
        """Bilinear shares at world x, z (arrays of one shape): float32 (..., zones), summing to 1."""
        x, z = np.broadcast_arrays(np.asarray(x, dtype=np.float64), np.asarray(z, dtype=np.float64))
        if x.size == 0:
            return np.zeros(x.shape + (len(self.zones),), dtype=np.float32)
        r0, r1, c0, c1 = self._window(float(x.min()), float(z.min()), float(x.max()), float(z.max()))
        block = np.asarray(self.raster[r0:r1, c0:c1], dtype=np.float32)
        u = np.clip((x - self.ox) / self.texel - 0.5, 0, self.cols - 1) - c0
        v = np.clip((z - self.oz) / self.texel - 0.5, 0, self.rows - 1) - r0
        iu = np.clip(np.floor(u).astype(np.int64), 0, max(block.shape[1] - 2, 0))
        iv = np.clip(np.floor(v).astype(np.int64), 0, max(block.shape[0] - 2, 0))
        fu = np.clip(u - iu, 0, 1).astype(np.float32)[..., None]
        fv = np.clip(v - iv, 0, 1).astype(np.float32)[..., None]
        iu1 = np.minimum(iu + 1, block.shape[1] - 1)
        iv1 = np.minimum(iv + 1, block.shape[0] - 1)
        w = (block[iv, iu] * (1 - fu) + block[iv, iu1] * fu) * (1 - fv) + (block[iv1, iu] * (1 - fu) + block[iv1, iu1] * fu) * fv
        return w / np.maximum(w.sum(axis=-1, keepdims=True), 1e-6)

    def zones_in(self, x0, z0, x1, z1):
        """Indices of the zones that have a share anywhere in the box, in zone order."""
        r0, r1, c0, c1 = self._window(x0, z0, x1, z1)
        return [int(i) for i in np.nonzero(np.asarray(self.raster[r0:r1, c0:c1]).max(axis=(0, 1)))[0]]

    def digest(self, x0, z0, x1, z1):
        """sha1 of the raster values a box reads and of the layout: equal digest = equal weights() anywhere in the box."""
        r0, r1, c0, c1 = self._window(x0, z0, x1, z1)
        h = hashlib.sha1(repr((self.texel, self.ox, self.oz, r0, c0, self.zones)).encode())
        h.update(np.asarray(self.raster[r0:r1, c0:c1]).tobytes())
        return h.hexdigest()


def load(folder):
    return Climate(folder)


def _read_tif(path):
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    im = Image.open(path)
    if im.size != (360 * KG_PER_DEGREE, 180 * KG_PER_DEGREE):
        raise SystemExit("%s: size %s, expected the 1/120 degree global grid" % (path, im.size))
    return np.asarray(im, dtype=np.uint8)


def cmd_extract(a):
    import zipfile
    os.makedirs(a.dir, exist_ok=True)
    with zipfile.ZipFile(a.zip) as z:
        for name, to in (("1991_2020/koppen_geiger_0p00833333.tif", "koppen_geiger_1991_2020_0p00833333.tif"), ("legend.txt", "legend.txt")):
            with open(os.path.join(a.dir, to), "wb") as f:
                f.write(z.read(name))
            print("extracted", to)


def cmd_build(a):
    kg = _read_tif(a.tif)
    window = earth_proj.PROFILES[a.profile]

    def lookup(rows, cols):
        return kg[np.ix_(rows, cols)]
    shares = compute(lookup, window, a.texel, a.ss, a.blur_m, a.arctic_lat, a.arctic_band_m, a.tundra_blur_m)
    meta = write(a.out, to_bytes(shares), {
        "profile": a.profile, "texel": a.texel, "ox": float(window.ox), "oz": float(window.oz), "size": int(window.size), "ss": a.ss, "blur_m": a.blur_m, "tundra_blur_m": a.tundra_blur_m,
        "arctic_lat": a.arctic_lat, "arctic_band_m": a.arctic_band_m,
        "source": "Koeppen-Geiger 1991-2020, 1/120 degree: Beck et al. 2023, Scientific Data 10:724, CC BY 4.0, figshare 21789074"})
    write_overlay(load(a.out), os.path.join(a.out, "overlay.png"))
    print("wrote", a.out, "shape", meta["shape"], "digest", meta["digest"][:12])
    mean = shares.reshape(-1, len(ZONES)).mean(axis=0)
    print("  ".join("%s %.1f%%" % (n, 100 * m) for n, m in zip(ZONES, mean)))


def cmd_check(a):
    c = load(a.out)
    window = earth_proj.PROFILES[c.meta["profile"]]
    bad = 0
    for name, lon, lat, right in KNOWN:
        x, z = window.lonlat_to_world(lon, lat)
        w = c.weights(np.array([x]), np.array([z]))[0]
        top = [(c.zones[i], float(w[i])) for i in np.argsort(-w)[:3] if w[i] > 0.01]
        ok = top[0][0] in right
        bad += 0 if ok else 1
        print("%-4s %-20s (%8.0f, %8.0f)  %s" % ("ok" if ok else "BAD", name, float(x), float(z), "  ".join("%s %.2f" % t for t in top)))
    print("%d of %d known points right" % (len(KNOWN) - bad, len(KNOWN)))
    return 1 if bad else 0


COLOURS = {"mediterranean": (214, 160, 60), "temperate": (70, 165, 70), "continental": (150, 195, 90), "boreal": (30, 95, 75), "arctic": (225, 240, 255),
           "tundra": (150, 135, 150), "steppe": (210, 200, 110), "desert": (240, 215, 150)}


def cmd_preview(a):
    from PIL import Image, ImageDraw
    c = load(a.out)
    window = earth_proj.PROFILES[c.meta["profile"]]
    pal = np.array([COLOURS[n] for n in c.zones], dtype=np.float32)
    rgb = np.asarray(c.raster, dtype=np.float32) @ pal / 255.0
    if a.heightmap:
        h = np.load(a.heightmap, mmap_mode="r")
        step = (h.shape[0] - 1) // c.rows
        grid = np.asarray(h[::step, ::step], dtype=np.float32)[::-1][:c.rows, :c.cols]    # builder files: row 0 = z max
        gx = np.gradient(grid, axis=1)
        gz = np.gradient(grid, axis=0)
        shade = np.clip(0.75 + (gx + gz) * 0.02, 0.35, 1.25)
        sea = (grid <= 0.0)
        rgb = rgb * shade[..., None]
        rgb[sea] = (20, 45, 80)
    im = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(im)
    scale = c.cols / float(c.meta["size"])
    for name, lon, lat, _ in KNOWN:
        x, z = window.lonlat_to_world(lon, lat)
        px, py = (float(x) - c.ox) * scale, (float(z) - c.oz) * scale
        d.ellipse((px - 4, py - 4, px + 4, py + 4), outline=(255, 0, 0), width=2)
        d.text((px + 6, py - 6), name, fill=(255, 255, 255))
    for i, n in enumerate(c.zones):
        d.rectangle((10, 10 + i * 22, 28, 28 + i * 22), fill=COLOURS[n], outline=(0, 0, 0))
        d.text((34, 13 + i * 22), n, fill=(255, 255, 255))
    os.makedirs(os.path.dirname(os.path.abspath(a.png)), exist_ok=True)
    im.save(a.png)
    print("wrote", a.png, im.size)


def write_overlay(c, png, side=1024, heightmap=None):
    """The editor's map overlay: zone colours, no shading (godot/editor/ui/map/layers/climate_layer.gd; its status line maps a colour back to a zone).
    heightmap (a builder file, row 0 = z max): the picture is clear over the sea."""
    from PIL import Image
    pal = np.array([COLOURS[n] for n in c.zones], dtype=np.float32)
    step = max(1, c.cols // side)
    rgb = np.clip(np.asarray(c.raster[::step, ::step], dtype=np.float32) @ pal / 255.0, 0, 255).astype(np.uint8)
    if heightmap:
        h = np.load(heightmap, mmap_mode="r")
        n = rgb.shape[0]
        hs = (h.shape[0] - 1) // n
        land = np.asarray(h[::hs, ::hs], dtype=np.float32)[::-1][:n, :rgb.shape[1]] > 0.0
        rgb = np.dstack([rgb, np.where(land, 255, 0).astype(np.uint8)])
    Image.fromarray(rgb).save(png)


def material_options(table, out):
    """The editor's ground material list (schema/options/terrain_materials.json, the zone table's picker): one option per terrain material that can be painted,
    grouped by the game's surface type, under its name in the game's tools. Asphalt and water stay out: roads and the sea set those themselves."""
    with open(table, encoding="utf-8") as f:
        mats = json.load(f)["materials"]
    options = []
    for mid, m in sorted(mats.items(), key=lambda kv: int(kv[0])):
        if m.get("game") in ("asphalt", "water") or m.get("template") == "_Default_":      # _Default_: the game's unnamed base rules, no look of their own
            continue
        name = str(m.get("user") or m.get("template") or mid).split("/")[0].strip("_").replace("_", " ")
        options.append({"value": int(mid), "label": "%s (%s)" % (name, mid), "group": str(m.get("game", "other")).capitalize(),
                        "detail": str(m.get("template", "")).replace("_", " ").strip(), "keywords": [str(m.get("group", "")), str(m.get("audio", ""))]})
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"about": "CZ2e: the terrain materials the zone table offers. Written by tools/re/earth_climate.py material-options from tools/re/terrain_gen_materials.json.", "options": options},
                  f, indent=0, ensure_ascii=False)
        f.write("\n")
    return len(options)


def main(argv):
    ap = argparse.ArgumentParser(description="Climate zones of the Earth layer")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("extract")
    p.add_argument("zip")
    p.add_argument("dir")
    p.set_defaults(fn=cmd_extract)
    p = sub.add_parser("build")
    p.add_argument("tif")
    p.add_argument("out")
    p.add_argument("--profile", default="europe65")
    p.add_argument("--texel", type=int, default=32)
    p.add_argument("--ss", type=int, default=4)
    p.add_argument("--blur-m", type=int, default=384)
    p.add_argument("--tundra-blur-m", type=int, default=64)
    p.add_argument("--arctic-lat", type=float, default=70.0)
    p.add_argument("--arctic-band-m", type=int, default=1024)
    p.set_defaults(fn=cmd_build)
    p = sub.add_parser("check")
    p.add_argument("out")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("preview")
    p.add_argument("out")
    p.add_argument("png")
    p.add_argument("--heightmap")
    p.set_defaults(fn=cmd_preview)
    p = sub.add_parser("overlay")
    p.add_argument("out")
    p.add_argument("--heightmap")
    p.set_defaults(fn=lambda a: write_overlay(load(a.out), os.path.join(a.out, "overlay.png"), heightmap=a.heightmap))
    p = sub.add_parser("material-options")
    p.add_argument("table", nargs="?", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "terrain_gen_materials.json"))
    p.add_argument("out", nargs="?", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "editor", "schema", "options", "terrain_materials.json"))
    p.set_defaults(fn=lambda a: print("wrote %d materials to %s" % (material_options(a.table, a.out), a.out)))
    a = ap.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
