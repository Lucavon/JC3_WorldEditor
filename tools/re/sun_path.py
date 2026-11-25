"""JC3 sun/moon light direction as a function of time of day (fit to in-game samples, docs/world-data.md).

light(t) = direction the light travels (world axes, Y up, so Y < 0 = from above):
  day   (sun):  Rot(AXIS, 15 deg * (t - 12)) applied to LIGHT_NOON   (fit residual <= 0.03 deg over 7 samples)
  night (moon): -sun(t)                                              (<= 0.4 deg over 5 samples)
The sun crosses the horizon at ~5.47 h and ~18.53 h, i.e. the horizon-map day window 5.5..18.5 is sunrise..sunset.

Usage: python sun_path.py [hours ...]   (no args: the 32 day-slice start times 5.5 + 13 k / 31 and night 18.5 + 11 k / 31)
"""
import math
import sys

AXIS = (0.0, -0.7809, 0.6246)  # rotation axis, unit (fit)
LIGHT_NOON = (0.0, -math.sqrt(0.5), -math.sqrt(0.5))  # 45 deg elevation, light travels -Z at 12:00


def _norm(v):
    s = math.sqrt(sum(x * x for x in v))
    return tuple(x / s for x in v)


def sun(t):
    """Light direction of the sun at time t (hours); below the horizon when Y > 0."""
    k, v, a = _norm(AXIS), LIGHT_NOON, math.radians(15.0 * (t - 12.0))
    kxv = (k[1] * v[2] - k[2] * v[1], k[2] * v[0] - k[0] * v[2], k[0] * v[1] - k[1] * v[0])
    kv = sum(x * y for x, y in zip(k, v))
    return tuple(v[i] * math.cos(a) + kxv[i] * math.sin(a) + k[i] * kv * (1 - math.cos(a)) for i in range(3))


def light(t):
    """What the game uses: the sun while it is up, otherwise the moon (= -sun)."""
    s = sun(t)
    return s if s[1] <= 0 else tuple(-x for x in s)


def elev_az(v):
    """Elevation of the light source above the horizon and azimuth atan2(z, x) of the travel direction, degrees."""
    return math.degrees(math.asin(-v[1])), math.degrees(math.atan2(v[2], v[0]))


def _row(label, t):
    v = light(t)
    e, a = elev_az(v)
    print(f"{label:>8} t {t:7.3f}  elev {e:6.2f}  az {a:8.2f}  light {v[0]:8.4f} {v[1]:8.4f} {v[2]:8.4f}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        for arg in sys.argv[1:]:
            _row("", float(arg))
    else:
        for k in range(32):
            _row(f"day {k}", 5.5 + 13 * k / 31)
        for k in range(32):
            _row(f"night {k}", (18.5 + 11 * k / 31) % 24)
