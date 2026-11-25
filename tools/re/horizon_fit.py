r"""Offline check of the terrain sun-shadow ("horizon") maps against a ray-marched prediction from the global heightfield.

Prediction for a sun direction (light travels d, sun elevation e, horizontal unit u toward the sun):
    H(p) = max over s >= 0 of  h(p + s*u) - s*tan(e)        (s = 0 term = the ground itself)
i.e. the height below which a point at p sees terrain between it and the sun (docs/world-data.md, hypothesis 3).

Usage (run from workspace/):
  python tools\re\horizon_fit.py compare [slice ...]      stored vs predicted with the sun_path.py direction at the slice
                                                         start 5.5 + 13 k / 31 (default: all 32)
  python tools\re\horizon_fit.py search <slice> [--res 128] [--span 20] [--step 2]
                                                         grid search of azimuth/elevation (degrees around the sun_path
                                                         prediction) for the direction that best reproduces the slice
  python tools\re\horizon_fit.py times <slice>           which time of day's sun direction fits the slice best
Options: --maps DIR (default extracted/horizon_dlc, the set the game streams), --hf FILE (default
extracted/terrain/terrain/global_heightfield.rawc).

Data layouts: horizon_N.ddsc = AVTX, BC4, 2048², one mip at 0x80, row 0 = Z -16384, 16 m/px, value * 4096 = height.
global_heightfield.rawc = 512² f32 world Y, row = Z (row 0 = Z -16384), col = X, sample i at world i*64 + 32 (fit:
median |H - h| at noon is smallest for an offset of 16..32 m). Needs numpy.
"""
import math
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sun_path  # noqa: E402

WORLD = 32768.0
LAND = 1030.0  # heightfield above this = land (sea level 1024)


def read_bc4(path, rect=None):
    """Decode the BC4 map. rect = (block row 0, 1, block column 0, 1) decodes only those 4x4 blocks (same values as the
    matching window of the full decode)."""
    d = open(path, "rb").read()
    w, h = struct.unpack_from("<HH", d, 0xC)
    b = np.frombuffer(d, np.uint8, offset=0x80, count=w * h // 2).reshape(h // 4, w // 4, 8)
    if rect is not None:
        b = b[rect[0]:rect[1], rect[2]:rect[3]]
        h, w = b.shape[0] * 4, b.shape[1] * 4
    r0, r1 = b[..., 0].astype(np.float32), b[..., 1].astype(np.float32)
    bits = np.zeros(b.shape[:2], np.uint64)
    for i in range(6):
        bits |= b[..., 2 + i].astype(np.uint64) << np.uint64(8 * i)
    idx = np.stack([(bits >> np.uint64(3 * k)) & np.uint64(7) for k in range(16)], -1).astype(np.int64)
    big = (r0 > r1)[..., None]
    k = np.arange(8, dtype=np.float32)
    pal8 = ((8 - k) * r0[..., None] + (k - 1) * r1[..., None]) / 7  # r0 > r1: 6 interpolated
    pal6 = ((6 - k) * r0[..., None] + (k - 1) * r1[..., None]) / 5  # else: 4 interpolated, then 0 and 255
    pal6[..., 6], pal6[..., 7] = 0, 255
    pal = np.where(big, pal8, pal6)
    pal[..., 0], pal[..., 1] = r0, r1
    v = np.take_along_axis(pal, idx, -1) / 255.0
    return v.reshape(h // 4, w // 4, 4, 4).transpose(0, 2, 1, 3).reshape(h, w) * 4096.0


class Grid:
    """Heightfield and one stored slice resampled to the same res-metre grid (cell centres)."""

    def __init__(self, hf_path, res):
        self.res = res
        self.n = int(WORLD // res)
        self.hf = np.fromfile(hf_path, np.float32).reshape(512, 512)
        c = (np.arange(self.n) + 0.5) * res  # cell centre, metres from -16384
        self.cx = c
        self.h = self.sample(np.broadcast_to(c[None, :], (self.n, self.n)), np.broadcast_to(c[:, None], (self.n, self.n)))
        self.land = self.h > LAND

    def sample(self, x, z):
        """Bilinear heightfield at world offsets x, z (metres from -16384); outside the map = lowest value."""
        fx, fz = x / 64.0 - 0.5, z / 64.0 - 0.5
        out = (fx < -0.5) | (fx > 511.5) | (fz < -0.5) | (fz > 511.5)
        fx, fz = np.clip(fx, 0, 511), np.clip(fz, 0, 511)
        x0, z0 = np.minimum(fx.astype(np.int32), 510), np.minimum(fz.astype(np.int32), 510)
        ax, az = fx - x0, fz - z0
        hf = self.hf
        v = ((hf[z0, x0] * (1 - ax) + hf[z0, x0 + 1] * ax) * (1 - az)
             + (hf[z0 + 1, x0] * (1 - ax) + hf[z0 + 1, x0 + 1] * ax) * az)
        return np.where(out, hf.min(), v)

    def stored(self, path):
        H = read_bc4(path)
        k = 2048 // self.n
        return H.reshape(self.n, k, self.n, k).mean(axis=(1, 3))

    def predict(self, light, step=None):
        """Ray-marched shadow height for a light direction (travel direction, Y up)."""
        lx, ly, lz = light
        horiz = math.hypot(lx, lz)
        if ly >= 0 or horiz < 1e-9:
            return self.h.copy()
        ux, uz = -lx / horiz, -lz / horiz  # toward the sun
        tan_e = -ly / horiz
        step = step or self.res / 2
        reach = min((self.hf.max() - self.hf.min()) / tan_e, WORLD * 1.5)
        X = np.broadcast_to(self.cx[None, :], (self.n, self.n))
        Z = np.broadcast_to(self.cx[:, None], (self.n, self.n))
        best = self.h.copy()
        s = step
        while s <= reach:
            np.maximum(best, self.sample(X + s * ux, Z + s * uz) - s * tan_e, out=best)
            s += step
        return best


def stats(stored, pred, mask):
    d = (stored - pred)[mask]
    off = float(np.median(d))
    r = np.abs(d - off)
    return off, float(np.median(r)), float(np.percentile(r, 95))


def light_from(elev, az):
    """Light travel direction from source elevation and travel azimuth atan2(z, x), degrees."""
    e, a = math.radians(elev), math.radians(az)
    return (math.cos(e) * math.cos(a), -math.sin(e), math.cos(e) * math.sin(a))


def slice_time(k):
    return 5.5 + 13.0 * k / 31.0


def main():
    args = sys.argv[1:]

    def opt(name, default):
        if name in args:
            i = args.index(name)
            v = args[i + 1]
            del args[i:i + 2]
            return v
        return default

    maps = opt("--maps", "extracted/horizon_dlc")
    hf = opt("--hf", "extracted/terrain/terrain/global_heightfield.rawc")
    res = int(opt("--res", "64" if args[:1] == ["compare"] else "128"))
    span = float(opt("--span", "20"))
    stepd = float(opt("--step", "2"))
    if not args:
        raise SystemExit(__doc__)
    cmd, rest = args[0], [int(a) for a in args[1:]]
    g = Grid(hf, res)
    mpath = lambda k: os.path.join(maps, "textures", "landscape", "horizon_%d.ddsc" % k)
    # Only land pixels are compared, and only where the slice actually shadows something or the model says it should,
    # plus all land (both columns): flat lit ground fits any direction, so "shadow" is the discriminating subset.
    if cmd == "compare":
        print("slice  time   elev     az | all land: offset  med|r|  p95|r| | ground-only p95 | shadowed land: n  med|r|  p95|r|")
        for k in rest or range(32):
            light = sun_path.light(slice_time(k))
            e, a = sun_path.elev_az(light)
            S, P = g.stored(mpath(k)), g.predict(light)
            off, med, p95 = stats(S, P, g.land)
            _, _, gp95 = stats(S, g.h, g.land)
            sh = g.land & ((S - g.h > 20) | (P - g.h > 20))
            _, smed, sp95 = stats(S - off, P, sh) if sh.any() else (0, 0, 0)
            print(f"{k:5d} {slice_time(k):6.3f} {e:6.2f} {a:7.2f} | {off:8.1f} {med:7.1f} {p95:7.1f} | {gp95:15.1f} |"
                  f" {int(sh.sum()):7d} {smed:7.1f} {sp95:7.1f}")
    elif cmd == "search":
        k = rest[0]
        e0, a0 = sun_path.elev_az(sun_path.light(slice_time(k)))
        S = g.stored(mpath(k))
        results = []
        for de in np.arange(-span, span + 1e-6, stepd):
            e = e0 + de
            if not 0.05 < e < 89:
                continue
            for da in np.arange(-span, span + 1e-6, stepd):
                P = g.predict(light_from(e, a0 + da))
                sh = g.land & ((S - g.h > 20) | (P - g.h > 20))
                off, med, _ = stats(S, P, g.land)
                _, smed, _ = stats(S - off, P, sh)
                results.append((smed, med, e, a0 + da, off))
        results.sort()
        print(f"slice {k}: sun_path predicts elev {e0:.2f} az {a0:.2f}; best by shadowed-land median |r|:")
        for smed, med, e, a, off in results[:8]:
            print(f"  elev {e:6.2f} az {a:7.2f}  shadowed med {smed:6.1f}  all-land med {med:5.1f}  offset {off:6.1f}")
    elif cmd == "times":
        k = rest[0]
        S = g.stored(mpath(k))
        rows = []
        for t in np.arange(slice_time(k) - 1.0, slice_time(k) + 1.0 + 1e-6, 0.1):
            light = sun_path.light(t)
            if light[1] >= 0:
                continue
            P = g.predict(light)
            sh = g.land & ((S - g.h > 20) | (P - g.h > 20))
            off, med, _ = stats(S, P, g.land)
            _, smed, _ = stats(S - off, P, sh)
            rows.append((t, smed, med, off))
        best = min(rows, key=lambda r: r[1])
        for t, smed, med, off in rows:
            print(f"  t {t:6.3f}  shadowed med {smed:6.1f}  all-land med {med:5.1f}  offset {off:6.1f}"
                  + ("   <- best" if (t, smed) == best[:2] else ""))
        print(f"slice {k} start {slice_time(k):.3f}, next start {slice_time(k + 1):.3f}")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
