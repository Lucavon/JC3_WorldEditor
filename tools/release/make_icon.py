"""Draws the map editor's own icon: an island seen from above in elevation bands (a topographic map) on a sea-coloured rounded square.
Original artwork, drawn here; no game art.

  python tools/release/make_icon.py            writes godot/editor/icon.ico (16-256 px) and godot/editor/icon.png (256 px)
  python tools/release/make_icon.py --preview  also writes build/icon_preview.png (every size side by side, on light and dark)

Used by: the installer's "JC3 Map Editor" shortcuts (tools/setup/install.py editor_shortcut) and the editor's window and taskbar
(project.godot application/config/icon and windows_native_icon). Rerun after changing the drawing; both files are committed.
"""
import math
import os
import sys

from PIL import Image, ImageDraw, ImageFilter

WS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
OUT = os.path.join(WS, "godot", "editor")
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
S = 1024                      # drawn at this size, then scaled down per icon size

SEA_TOP, SEA_BOTTOM = (24, 168, 196), (10, 84, 128)
# (scale of the coast outline, fill, centre offset in units of the radius): beach, lowland, hills, peak
BANDS = ((1.00, (242, 214, 150), (0.00, 0.00)),
         (0.80, (104, 186, 92), (-0.03, -0.02)),
         (0.55, (52, 132, 70), (-0.07, -0.05)),
         (0.27, (246, 248, 244), (-0.10, -0.08)))
CONTOUR = (20, 60, 40)


def radius(theta, r):
    """The coast: a circle bent by a few low harmonics, so the island looks drawn by hand, not like a target."""
    return r * (1 + 0.10 * math.sin(2 * theta + 0.6) + 0.07 * math.sin(3 * theta + 2.1) + 0.04 * math.sin(5 * theta + 0.3))


def outline(cx, cy, r, n=360):
    return [(cx + radius(t, r) * math.cos(t), cy + radius(t, r) * math.sin(t)) for t in (2 * math.pi * i / n for i in range(n))]


def rounded_mask(size, corner):
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size - 1, size - 1), corner, fill=255)
    return m


def draw(px):
    """The icon at `px` pixels. Small sizes drop the contour lines (they would only muddy the bands)."""
    sea = Image.new("RGB", (S, S))
    d = ImageDraw.Draw(sea)
    for y in range(S):
        t = y / (S - 1)
        d.line((0, y, S, y), fill=tuple(round(a + (b - a) * t) for a, b in zip(SEA_TOP, SEA_BOTTOM)))
    # a soft shallow-water halo around the island
    halo = Image.new("L", (S, S), 0)
    cx, cy, r = S * 0.5, S * 0.52, S * 0.33
    ImageDraw.Draw(halo).polygon(outline(cx, cy, r * 1.16), fill=110)
    halo = halo.filter(ImageFilter.GaussianBlur(S * 0.03))
    sea = Image.composite(Image.new("RGB", (S, S), (150, 226, 230)), sea, halo)
    d = ImageDraw.Draw(sea)
    line = 0 if px < 32 else max(1, round(S * (0.012 if px >= 64 else 0.02)))
    for scale, fill, (ox, oy) in BANDS:
        pts = outline(cx + ox * r, cy + oy * r, r * scale)
        d.polygon(pts, fill=fill)
        if line:
            d.line(pts + pts[:1], fill=CONTOUR, width=line, joint="curve")
    img = sea.convert("RGBA")
    img.putalpha(rounded_mask(S, round(S * 0.2)))
    return img.resize((px, px), Image.LANCZOS)


def main(argv):
    images = {px: draw(px) for px in SIZES}
    ico = os.path.join(OUT, "icon.ico")
    images[256].save(ico, format="ICO", sizes=[(p, p) for p in SIZES], append_images=[images[p] for p in SIZES if p != 256])
    images[256].save(os.path.join(OUT, "icon.png"))
    print("wrote", ico, "and icon.png")
    if "--preview" in argv:
        w = sum(SIZES) + 12 * (len(SIZES) + 1)
        prev = Image.new("RGBA", (w, 2 * (256 + 24)), (255, 255, 255, 255))
        ImageDraw.Draw(prev).rectangle((0, 256 + 24, w, 2 * (256 + 24)), fill=(32, 32, 32, 255))
        for row in (0, 1):
            x = 12
            for p in SIZES:
                prev.alpha_composite(images[p], (x, row * (256 + 24) + 12))
                x += p + 12
        path = os.path.join(WS, "build", "icon_preview.png")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        prev.save(path)
        print("preview", path)


if __name__ == "__main__":
    main(sys.argv[1:])
