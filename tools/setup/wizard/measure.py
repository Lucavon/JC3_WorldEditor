"""How far each mark sits from the centre of its disc, measured on a specimen sheet of the wizard
(`JC3MapEditor-Setup.exe --render-sheet FILE` writes FILE and FILE.json; docs/work-plans/installer-style.md section 1.1).

  python tools/setup/wizard/measure.py SHEET.png [SHEET2.png ...]

measure(png) returns [(kind, disc_dx, disc_dy, mark_dx, mark_dy)] in device pixels: the disc's own box against where it was asked
to be, and the mark's ink box against the disc's box (+ = right of / below the centre). The step numbers, check marks and crosses
were visibly off-centre once (font glyphs centred by their line boxes); tools/setup/test_wizard.py keeps them within half a pixel
at every scale and theme with this.
"""
import json
import sys

import numpy as np
from PIL import Image


def _edges(profile, thresh):
    """Sub-pixel first and last crossing of `thresh` along a 0..1 coverage profile."""
    idx = np.where(profile >= thresh)[0]
    if len(idx) == 0:
        return None
    a, b = idx[0], idx[-1]
    lo = a - (profile[a] - thresh) / (profile[a] - profile[a - 1]) if a > 0 and profile[a] != profile[a - 1] else float(a)
    hi = b + (profile[b] - thresh) / (profile[b] - profile[b + 1]) if b + 1 < len(profile) and profile[b] != profile[b + 1] else float(b)
    return lo + 0.5, hi + 0.5


def _one(lum, item):
    cx, cy, d = item["cx"], item["cy"], item["d"]
    pad = 3
    x0, y0 = cx - d // 2 - pad, cy - d // 2 - pad
    crop = lum[y0: y0 + d + 2 * pad, x0: x0 + d + 2 * pad]
    cov = np.abs(crop - crop[0, 0])                      # the disc: whatever differs from the background at the crop's corner
    cov = cov / cov.max()
    dx, dy = _edges(cov.max(axis=0), 0.5), _edges(cov.max(axis=1), 0.5)
    disc_x, disc_y = (dx[0] + dx[1]) / 2, (dy[0] + dy[1]) / 2
    h, w = crop.shape                                    # the mark: whatever differs from the disc's fill, inside the ring
    yy, xx = np.mgrid[0:h, 0:w]
    r = d / 2 - 2.5
    inner = (xx + 0.5 - (d / 2 + pad)) ** 2 + (yy + 0.5 - (d / 2 + pad)) ** 2 <= r * r
    cov = np.abs(crop - np.median(crop[inner])) * inner
    if cov.max() == 0:
        return disc_x - (d / 2 + pad), disc_y - (d / 2 + pad), 0.0, 0.0          # a disc without a mark
    cov = cov / cov.max()
    mx, my = _edges(cov.max(axis=0), 0.5), _edges(cov.max(axis=1), 0.5)
    return disc_x - (d / 2 + pad), disc_y - (d / 2 + pad), (mx[0] + mx[1]) / 2 - disc_x, (my[0] + my[1]) / 2 - disc_y


def measure(png):
    with open(png + ".json", encoding="utf-8") as f:
        items = json.load(f)
    lum = np.asarray(Image.open(png).convert("L"), dtype=float)
    return [(it["kind"],) + _one(lum, it) for it in items]


def main(argv):
    for png in argv:
        res = measure(png)
        wx = max(res, key=lambda r: abs(r[3]))
        wy = max(res, key=lambda r: abs(r[4]))
        print("%s: %d marks, disc off by at most %.2f px, worst mark dx %+.2f (%s), dy %+.2f (%s)"
              % (png, len(res), max(max(abs(r[1]), abs(r[2])) for r in res), wx[3], wx[0], wy[4], wy[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
