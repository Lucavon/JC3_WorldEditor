"""Base shapes of an island layer from a few numbers (docs/brush-design.md §3a, SH1a): `terrain.shape` in layer.json instead of
a heightmap image. Deterministic per (preset, parameters, seed, extent): the project stores no image; the builder renders the
shape into a cached float heightmap (`materialize`) that every tool reads like a `terrain.heightmap` .npy. Sculpt deltas
(terrain_sculpt.py) ride on top, so re-shaping later keeps the sculpt. `terrain.heightmap` wins when both are set.

Usage (from workspace/):
  python tools/re/terrain_shape.py presets                                    every preset with its parameters (JSON)
  python tools/re/terrain_shape.py render <spec> <out.npy|out.png> [--cells NX,NZ] [--res N]
      <spec> = a preset name, a JSON object or a .json file. .npy: float32 metres above sea; .png: 16-bit over -200..800 m.
      N = nodes per cell side (default 2049 = 2 m). Row 0 = north (Z max), as terrain_gen.HeightmapIsland reads heightmaps.

Spec: {"preset": name, "seed": int, <parameters>}; absent parameters take the preset's defaults (presets()). Every preset
keeps the safety rules: the profile is continuous through 0 m (land rises from 0 m at the coast, the sea floor drops from 0 m
to a shelf and then to `depth`), the shape sits in the middle of the extent and is deep sea at its border (the builder's
edge fade then meets the vanilla seabed), heights stay inside -1,152 .. +3,200 m.
Coordinates: unit = the extent's shorter side (4096 m per cell), origin = the extent centre; `size` = the coast's diameter in
those units (before the coast noise).
"""
import hashlib
import json
import math
import os
import sys

import numpy as np

try:
    import native_raster
except ImportError:                                             # run as a script with -P: this folder is not on sys.path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import native_raster

VERSION = 1                    # bump when a preset's output changes: every cache key changes with it
CELL = 4096.0
LIMITS = (-1152.0, 3200.0)
WS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
CACHE = os.path.join(WS, "build", "cache", "shapes")

# parameter: (default, min, max, meaning)
COMMON = {
    "seed": (7, 0, 2 ** 31 - 1, "random seed: the same seed gives the same shape"),
    "size": (0.74, 0.1, 0.95, "coast diameter as a share of the extent's shorter side"),
    "peak": (600.0, 0.0, 3000.0, "highest point, m above sea"),
    "coast_noise": (1.0, 0.0, 2.0, "how ragged the coastline is (bays, headlands)"),
    "ruggedness": (1.0, 0.0, 2.0, "ridges and small relief on land"),
    "elongation": (1.0, 1.0, 5.0, "length / width of the island"),
    "angle": (0.0, -180.0, 180.0, "direction of the long axis, degrees from +X towards +Z"),
    "shelf": (30.0, 0.0, 200.0, "depth of the shallow shelf round the coast, m"),
    "depth": (500.0, 10.0, 1100.0, "depth of the open sea towards the extent border, m"),
}
PRESETS = {
    "island": ({}, "one mountain island with ridges and a ragged coast"),
    "ridge": ({"elongation": 3.0, "peak": 500.0, "angle": 30.0}, "a long mountain range"),
    "volcano": ({"peak": 700.0, "coast_noise": 0.5, "ruggedness": 0.6, "crater": 0.12, "crater_depth": 100.0},
                "a cone with a crater"),
    "plateau": ({"peak": 250.0, "ruggedness": 0.5, "cliff": 0.08}, "a flat top behind steep cliffs and a narrow beach"),
    "atoll": ({"peak": 6.0, "size": 0.7, "ring": 0.14, "lagoon": 10.0, "ruggedness": 0.3}, "a low ring reef round a lagoon"),
    "archipelago": ({"peak": 350.0, "count": 5, "spread": 0.7}, "several islands"),
    "flat_sea": ({"depth": 30.0, "peak": 0.0}, "sea floor only: start from nothing and sculpt"),
    "flat_land": ({"peak": 20.0, "ruggedness": 0.3}, "a level plain with a beach"),
    "hill": ({"peak": 70.0, "size": 0.42, "depth": 60.0}, "a smooth round hill"),
}
EXTRA = {
    "crater": (0.12, 0.0, 0.5, "crater radius as a share of the island's"),
    "crater_depth": (100.0, 0.0, 1000.0, "crater depth below the rim, m"),
    "cliff": (0.08, 0.01, 0.5, "cliff width as a share of the island's radius (smaller = steeper)"),
    "ring": (0.14, 0.04, 0.5, "reef width as a share of the atoll's radius"),
    "lagoon": (10.0, 1.0, 100.0, "lagoon depth, m"),
    "count": (5, 2, 12, "number of islands"),
    "spread": (0.7, 0.2, 1.0, "how far apart the islands lie, share of the extent"),
}


# What cannot exist, parameter: (lowest, highest, why); None = no such end. Everything else may lie outside the min / max above: those are
# the range a preset was made for, past them the shape is built as asked and the editor says so (the editor's rule for every number).
_NEG = "it cannot be negative"
_DEEP = "the game's terrain ends 1,152 m below the sea"
HARD = {
    "size": (0.001, None, "an island needs a size above 0"),
    "peak": (0.0, LIMITS[1], "the game's terrain goes from the sea up to 3,200 m"),
    "coast_noise": (0.0, None, _NEG),
    "ruggedness": (0.0, None, _NEG),
    "elongation": (0.0, None, _NEG),
    "shelf": (0.0, -LIMITS[0], _DEEP),
    "depth": (0.0, -LIMITS[0], _DEEP),
    "seed": (0, 2 ** 31 - 1, "a seed is a whole number from 0 to 2,147,483,647"),
    "crater": (0.0, 1.0, "a crater cannot be wider than its island"),
    "crater_depth": (0.0, None, _NEG),
    "cliff": (0.001, None, "a cliff needs a width above 0"),
    "ring": (0.001, None, "a reef needs a width above 0"),
    "lagoon": (0.0, -LIMITS[0], _DEEP),
    "count": (1, None, "there has to be at least one island"),
    "spread": (0.0, None, _NEG),
}
WHOLE = ("seed", "count")


# ---------------------------------------------------------------- spec

def rules(k):
    """What the editor needs to know about parameter k besides its range: {whole, hard_min?, hard_max?, limit?} (limit: why nothing lies past them)."""
    lo, hi, why = HARD.get(k, (None, None, None))
    out = {"whole": k in WHOLE}
    out.update({n: v for n, v in (("hard_min", lo), ("hard_max", hi), ("limit", why)) if v is not None})
    return out


def params(preset):
    """{name: (default, min, max, meaning)} of a preset (common + its own)."""
    over, _ = PRESETS[preset]
    out = {k: (over.get(k, v[0]),) + v[1:] for k, v in COMMON.items()}
    for k in over:
        if k in EXTRA:
            out[k] = (over[k],) + EXTRA[k][1:]
    return out


def check(spec):
    """Errors (strings) of a shape spec; [] = it can be built. A number outside its parameter's min / max is no error (HARD says what is)."""
    if not isinstance(spec, dict):
        return ["terrain.shape must be an object {preset, seed, ...}"]
    p = spec.get("preset")
    if p not in PRESETS:
        return ["terrain.shape.preset %r: one of %s" % (p, ", ".join(PRESETS))]
    err, ps = [], params(p)
    for k, v in spec.items():
        if k == "preset":
            continue
        if k not in ps:
            err.append("terrain.shape.%s: not a parameter of %s (%s)" % (k, p, ", ".join(ps)))
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            err.append("terrain.shape.%s = %r: not a number (usually %g .. %g: %s)" % (k, v, ps[k][1], ps[k][2], ps[k][3]))
        elif k in WHOLE and v != int(v):
            err.append("terrain.shape.%s = %r: a whole number (%s)" % (k, v, ps[k][3]))
        else:
            lo, hi, why = HARD.get(k, (None, None, None))
            if (lo is not None and v < lo) or (hi is not None and v > hi):
                err.append("terrain.shape.%s = %r: %s (%s)" % (k, v, why, ps[k][3]))
    return err


def full(spec):
    """The spec with every parameter filled in (defaults of its preset)."""
    e = check(spec)
    if e:
        raise ValueError("; ".join(e))
    out = {"preset": spec["preset"]}
    out.update({k: spec.get(k, v[0]) for k, v in params(spec["preset"]).items()})
    out.update({k: int(out[k]) for k in WHOLE if k in out})          # JSON written by the editor may say 5.0
    return out


def parse_spec(text):
    """A spec from the command line: a preset name, a JSON object, a .json file, or `preset=volcano,peak=900,seed=3` (no quotes:
    what the editor passes, Windows command lines eat the quotes of JSON). Numbers become int when whole and written without
    a dot, else float."""
    text = text.strip()
    if text in PRESETS:
        return {"preset": text}
    if text.endswith(".json") and os.path.exists(text):
        with open(text, encoding="utf-8") as f:
            return json.load(f)
    if text.startswith("{"):
        return json.loads(text)
    out = {}
    for part in text.split(","):
        if "=" not in part:
            raise ValueError("shape spec %r: preset name, JSON or key=value,... (part %r)" % (text, part))
        k, v = (s.strip() for s in part.split("=", 1))
        try:
            out[k] = int(v)
        except ValueError:
            try:
                out[k] = float(v)
            except ValueError:
                out[k] = v
    return out


def key(spec, cells=(1, 1), res=2049):
    s = json.dumps(full(spec), sort_keys=True)
    return hashlib.sha1(("shape v%d|%s|%dx%d|%d" % (VERSION, s, cells[0], cells[1], res)).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- noise (resolution independent)

def noise(x, z, seed):
    """Value noise in 0..1 on the integer lattice (a 32-bit hash of the lattice point and the seed at each corner), quintic interpolation: the same at any
    sampling resolution. float64 x, z (arrays or numbers)."""
    return native_raster.noise(x, z, seed)


def fbm(x, z, seed, freq, octaves, gain=0.5):
    """Fractal sum in 0..1: `octaves` of value noise, the first with `freq` lattice cells per unit, doubling."""
    total, amp, norm = 0.0, 1.0, 0.0
    for o in range(octaves):
        f = freq * 2 ** o
        total = total + amp * noise(x * f + 17.3 * o, z * f - 9.1 * o, seed + 7919 * o)
        norm += amp
        amp *= gain
    return total / norm


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------- presets

def _sea(s, p):
    """Sea floor for s < 0 (offshore distance in island radii): 0 at the coast, the shelf, then the open sea."""
    off = np.clip(-s, 0.0, None)
    return -p["shelf"] * smoothstep(0.0, 0.06, off) - (p["depth"] - p["shelf"]) * smoothstep(0.06, 0.6, off)


def _frame(u, v, p, cx=0.0, cz=0.0):
    """Distance from (cx, cz) in the island's elongated, turned frame (units of the extent's shorter side)."""
    a = np.radians(p["angle"])
    du, dv = u - cx, v - cz
    q1 = du * np.cos(a) + dv * np.sin(a)
    q2 = -du * np.sin(a) + dv * np.cos(a)
    return np.hypot(q1, q2 * p["elongation"])          # the long axis keeps the island's radius, the short one shrinks


class Fields:
    """The noise fields of one rendering, computed on first use and shared by every island of the shape."""

    def __init__(self, u, v, p):
        self.u, self.v, self.sd, self._f = u, v, p["seed"], {}

    def get(self, name):
        if name not in self._f:
            u, v, sd = self.u, self.v, self.sd
            self._f[name] = {"coast": lambda: fbm(u, v, sd, 4.0, 4),
                             "ridge": lambda: (1.0 - np.abs(fbm(u, v, sd + 1, 8.0, 5) * 2 - 1)) ** 2.5,
                             "mid": lambda: fbm(u, v, sd + 2, 16.0, 3) - 0.5,
                             "fine": lambda: fbm(u, v, sd + 3, 64.0, 2) - 0.5}[name]()
        return self._f[name]


def _coast(F, p):
    """Coast noise factor (multiplies the radius distance). One field by world position: islands in different places get
    different coasts from it."""
    return 1.0 + p["coast_noise"] * 0.35 * (F.get("coast") - 0.5) * 2


def _mountain(F, s, p, peak):
    """heightmap_synth's island profile on land (s >= 0): body, sharp ridges, mid and fine relief; 0 at the coast."""
    land = np.clip(s, 0.0, 1.0)
    inland = smoothstep(0.0, 0.06, s)
    rg = p["ruggedness"]
    return (peak * land ** 1.5 + 200.0 * rg * F.get("ridge") * land ** 0.7 * inland
            + 60.0 * rg * F.get("mid") * land * inland + 18.0 * rg * F.get("fine") * inland)


def _relief(F, s, p, amp, lo=0.03, hi=0.2):
    """Small relief (amp m x ruggedness), faded in between s = lo and hi."""
    return amp * p["ruggedness"] * F.get("mid") * smoothstep(lo, hi, s)


def heights(p, u, v):
    """Metres above sea at normalised coordinates (u, v) for a full spec p."""
    pre, R = p["preset"], p["size"] / 2
    if pre == "flat_sea":
        return np.full(np.shape(u), -p["depth"])
    if pre == "hill":
        r2 = (_frame(u, v, p) / R) ** 2
        return -p["depth"] + (p["peak"] + p["depth"]) * np.exp(-r2 * r2 * 0.5 - r2)
    F = Fields(u, v, p)
    if pre == "archipelago":
        return _archipelago(p, u, v, F)
    t = _frame(u, v, p) * _coast(F, p) / R            # 0 at the centre, 1 at the coast
    s = 1.0 - t
    if pre in ("island", "ridge"):
        land = _mountain(F, s, p, p["peak"])
    elif pre == "volcano":
        cr = p["crater"]
        cone = p["peak"] * np.clip(1.0 - t, 0.0, 1.0) ** 1.2
        rim = p["peak"] * (1.0 - cr) ** 1.2
        crater = rim - p["crater_depth"] * (1.0 - (t / cr) ** 2) if cr > 0 else cone
        land = np.where(t < cr, crater, cone) + _relief(F, s, p, 40.0)
    elif pre == "plateau":
        c = p["cliff"]
        land = 3.0 * smoothstep(0.0, 0.03, s) + (p["peak"] - 3.0) * smoothstep(0.03, 0.03 + c, s) + _relief(F, s, p, 20.0, 0.03 + c, 0.3)
    elif pre == "flat_land":
        land = p["peak"] * smoothstep(0.0, 0.12, s) + _relief(F, s, p, 6.0, 0.12, 0.3)
    elif pre == "atoll":
        half = p["ring"] / 2
        tc = 1.0 - half                                  # ring centre line; its outer edge is the coast (t = 1)
        sr = half - np.abs(t - tc)                       # > 0 on the reef
        reef = p["peak"] * smoothstep(0.0, half, sr) + _relief(F, sr, p, 2.0, 0.0, half)
        lagoon = -p["lagoon"] * smoothstep(0.0, 0.15, -sr)
        return np.where(sr >= 0, reef, np.where(t < tc, lagoon, _sea(sr, p)))
    else:
        raise ValueError("preset %r" % pre)
    return np.where(s >= 0, land, _sea(s, p))


def _archipelago(p, u, v, F):
    """`count` islands at seeded places within `spread`; the height is the highest of the islands' profiles (continuous)."""
    rng = np.random.default_rng(p["seed"])
    h = None
    for i in range(int(p["count"])):
        ang, rad = rng.uniform(0, 2 * np.pi), np.sqrt(rng.uniform(0.0, 1.0)) * p["spread"] * 0.32
        cx, cz = rad * np.cos(ang), rad * np.sin(ang)
        Ri = p["size"] / 2 * rng.uniform(0.22, 0.4)
        pk = p["peak"] * rng.uniform(0.35, 1.0)
        s = 1.0 - _frame(u, v, p, cx, cz) * _coast(F, p) / Ri
        hi = np.where(s >= 0, _mountain(F, s, p, pk), _sea(s * Ri / (p["size"] / 2), p))
        h = hi if h is None else np.maximum(h, hi)
    return h


# ---------------------------------------------------------------- rendering

def grid(cells, n_per_cell=2049, n=None):
    """Normalised (u, v) of the nodes, row 0 = north (Z max). n_per_cell: nodes per cell side; n: total nodes per side
    of the shorter extent side (previews)."""
    nx, nz = cells
    if n is not None:
        cols, rows = (max(2, int(round(n * c / min(cells)))) for c in (nx, nz))
    else:
        cols, rows = nx * (n_per_cell - 1) + 1, nz * (n_per_cell - 1) + 1
    L = min(nx, nz)
    u = (np.linspace(0, nx, cols) - nx / 2) / L
    v = (np.linspace(nz, 0, rows) - nz / 2) / L          # row 0 = Z max
    return np.meshgrid(u, v)


def render(spec, cells=(1, 1), n_per_cell=2049, n=None):
    """float64 metres above sea, row 0 = north (Z max), column 0 = west, first/last row/column on the extent border."""
    p = full(spec)
    U, V = grid(tuple(int(c) for c in cells), n_per_cell, n)
    return np.clip(heights(p, U, V), *LIMITS)


def materialize(spec, cells=(1, 1), cache=None):
    """The rendered shape as a float32 .npy (2 m nodes) in the cache (build/cache/shapes/<key>.npy, made once per spec):
    a heightmap file every tool takes like `terrain.heightmap`."""
    cache = cache or CACHE
    cells = tuple(int(c) for c in cells)
    path = os.path.join(cache, key(spec, cells) + ".npy")
    if not os.path.exists(path):
        os.makedirs(cache, exist_ok=True)
        tmp = "%s.%d.tmp.npy" % (path[:-4], os.getpid())
        np.save(tmp, render(spec, cells).astype(np.float32))
        os.replace(tmp, path)
    return path


def layer_source(terrain, layer_dir, cache=None):
    """The source heightmap file of an island layer: `terrain.heightmap` (layer folder) when set, else the materialised
    `terrain.shape`; None when neither is set."""
    if terrain.get("heightmap"):
        return os.path.join(layer_dir, terrain["heightmap"])
    if terrain.get("shape") is not None:
        return materialize(terrain["shape"], tuple(terrain.get("cells") or (1, 1)), cache)
    return None


def waterline_steps(h, spacing=2.0, limit=3.0):
    """Count of neighbouring node pairs (spacing m apart) on opposite sides of 0 m whose heights differ by more than `limit`
    m (an underwater cliff at the coast: the hm_v1 lesson)."""
    bad = 0
    for a, b in ((h[:, :-1], h[:, 1:]), (h[:-1, :], h[1:, :])):
        cross = (a > 0) != (b > 0)
        bad += int((cross & (np.abs(a - b) > limit * spacing / 4.0)).sum())
    return bad


def main(argv):
    if argv[:1] == ["presets"]:
        print(json.dumps({p: {"about": PRESETS[p][1], "params": {k: list(v) for k, v in params(p).items()}} for p in PRESETS},
                         indent=1))
    elif len(argv) >= 3 and argv[0] == "render":
        spec = parse_spec(argv[1])
        cells = tuple(int(v) for v in argv[argv.index("--cells") + 1].split(",")) if "--cells" in argv else (1, 1)
        res = int(argv[argv.index("--res") + 1]) if "--res" in argv else 2049
        h = render(spec, cells, res)
        out = argv[2]
        if out.lower().endswith(".png"):
            from PIL import Image
            Image.fromarray(np.round(np.clip((h + 200.0) / 1000.0, 0, 1) * 65535.0).astype(np.uint16)).save(out)
        else:
            np.save(out, h.astype(np.float32))
        print(f"{out}: {h.shape[1]}x{h.shape[0]}, peak {h.max():.1f} m, deepest {h.min():.1f} m, land {np.mean(h > 0):.1%}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
