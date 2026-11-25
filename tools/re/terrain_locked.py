"""Where the build overrides the sculpt: `work/heightmap/locked.png` for the editor's height brush (docs/brush-design.md
§3.3, H1). Written by the heightmap step after the bake; the editor hatches these areas and names them in the cursor readout.

Usage (from workspace/):
  python tools/re/terrain_locked.py <out.png> <sites.json> [<curve.json> ...] --cell CX,CZ [--cells NX,NZ] [--res 2049]
                                    [--fade M] [--from PREV.png --changes FILE]

<out.png>: 8-bit greyscale on the bake grid (`res` nodes per cell side, nx (res - 1) + 1 columns, 2 m at 2049), **row 0 =
world Z min** (the top of the editor map), column 0 = X min (the sculpt tiles' and the backdrop's convention). Bit flags:
  1  PAD     building pad (terrain_sites.py site): flat at the median ground under it; marked where the pad weight >= 0.5
             (the rectangle + half its blend)
  2  ROAD    rail / road corridor bed (r6_track.py): flat across, at the curve's height (terrain-following roads: at the ground,
             flat across); the strip of half width + 1 m round the centre line
  4  FADE    the edge fade band (the last `fade` m before the extent border): edits fade to the old ground there
<out.json> next to it: {"origin": [x, z], "cells", "res", "m_per_px", "flags": {name: bit}}.
--from / --changes (RL-8, the heightmap step after a change of roads / rails only): the last run's locked.png and r6_track.py bake --changes
since then; only the ROAD flag round the changed corridor stretches is drawn again (the pads and the fade band are the caller's promise to
be unchanged), the bytes are those of a whole run.
"""
import json
import math
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import terrain_gen  # noqa: E402
import terrain_sites  # noqa: E402
import worldlayout  # noqa: E402

PAD, ROAD, FADE = 1, 2, 4
FLAGS = {"pad": PAD, "road": ROAD, "fade": FADE}


def _window(x0, z0, px, shape, box):
    """Row / column slices of the grid nodes inside the world box (bx0, bz0, bx1, bz1). A box off the grid gives empty slices: the stops are
    never negative (a negative stop would count from the far end of the array)."""
    rows, cols = shape
    bx0, bz0, bx1, bz1 = box
    c0, c1 = max(0, int(math.floor((bx0 - x0) / px))), max(0, min(cols, int(math.ceil((bx1 - x0) / px)) + 1))
    r0, r1 = max(0, int(math.floor((bz0 - z0) / px))), max(0, min(rows, int(math.ceil((bz1 - z0) / px)) + 1))
    return slice(r0, r1), slice(c0, c1)


def strips(curve_paths):
    """[(name, dense centre line [[x, z], ...] as a closed loop, strip half width)] of the curves: r6_track.py's corridor
    geometry (cmd_sites' dense line, corridor_fields' flat strip of curve_half_width + 1 m)."""
    if not curve_paths:
        return []
    import r6_track
    cvs, nets, _ = r6_track.resolve_files(curve_paths)
    return [(cv.get("name", cp), r6_track.corridor_line(cv, net)[:, [0, 2]], r6_track.curve_half_width(cv) + 1.0)
            for cp, cv, net in zip(curve_paths, cvs, nets)]


def mask(sites_path, curve_paths, cell, cells=(1, 1), res=2049, fade=terrain_gen.FADE):
    """uint8 flags (rows, cols), row 0 = Z min."""
    st = terrain_sites.Sites(sites_path)
    nx, nz = cells
    x0, z0 = (float(v) for v in worldlayout.cell_origin(cell[0], cell[1]))
    px = terrain_gen.CELL12 / (res - 1)
    shape = (nz * (res - 1) + 1, nx * (res - 1) + 1)
    out = np.zeros(shape, np.uint8)
    for s in st.sites:
        r = math.hypot(s["length"], s["width"]) / 2 + s.get("blend", 15.0) / 2 + px
        rs, cs = _window(x0, z0, px, shape, (s["x"] - r, s["z"] - r, s["x"] + r, s["z"] + r))
        X, Z = np.meshgrid(x0 + np.arange(cs.start, cs.stop) * px, z0 + np.arange(rs.start, rs.stop) * px)
        out[rs, cs] |= np.where(st.outside(s, X, Z) <= s.get("blend", 15.0) / 2, PAD, 0).astype(np.uint8)
    draw_roads(out, st, strips(curve_paths), x0, z0, px)
    if fade:
        X, Z = np.meshgrid(np.arange(shape[1]) * px, np.arange(shape[0]) * px)
        edge = np.minimum.reduce([X, nx * terrain_gen.CELL12 - X, Z, nz * terrain_gen.CELL12 - Z])
        out |= np.where(edge < fade, FADE, 0).astype(np.uint8)
    return out


def draw_roads(out, st, lines, x0, z0, px, box=None):
    """The ROAD flag of the strips `lines` ([(name, closed centre line, strip half width)]) into `out`, inside the world box (x0, z0, x1, z1)
    only when one is given. A node is flagged when its distance to the line is at most the half width; terrain_sites.corridor_dist decides
    that exactly whatever window it is asked on (it leaves out only segments farther than half + 1 m), so a box gives the flags of the whole map."""
    for _, P, half in lines:
        k = {"P": P, "clear": half}
        lo, hi = P.min(0) - half - px, P.max(0) + half + px
        if box is not None:
            if lo[0] > box[2] or hi[0] < box[0] or lo[1] > box[3] or hi[1] < box[1]:
                continue
            lo, hi = np.maximum(lo, box[:2]), np.minimum(hi, box[2:])
        rs, cs = _window(x0, z0, px, out.shape, (lo[0], lo[1], hi[0], hi[1]))
        X, Z = np.meshgrid(x0 + np.arange(cs.start, cs.stop) * px, z0 + np.arange(rs.start, rs.stop) * px)
        out[rs, cs] |= np.where(st.corridor_dist(k, X, Z) <= half, ROAD, 0).astype(np.uint8)


def write(out_png, sites_path, curve_paths, cell, cells=(1, 1), res=2049, fade=terrain_gen.FADE, prev=None, changes=None):
    """locked.png (+ its sidecar) of mask(); with `prev` (the last run's locked.png on the same grid) and `changes` only the changed corridors'
    area is drawn again (RL-8, the same bytes). Written as a new file (build files may be hard links)."""
    m = None
    if prev is not None and changes is not None and os.path.exists(prev):
        with Image.open(prev) as im:                  # closed before the new file replaces it
            m = np.array(im)
        nx, nz = cells
        if m.dtype != np.uint8 or m.shape != (nz * (res - 1) + 1, nx * (res - 1) + 1):
            m = None
        else:
            st = terrain_sites.Sites(sites_path)
            x0, z0 = (float(v) for v in worldlayout.cell_origin(cell[0], cell[1]))
            px = terrain_gen.CELL12 / (res - 1)
            boxes = [[b[0] - r, b[1] - r, b[2] + r, b[3] + r] for l in changes["lines"] for b in l["boxes"]
                     for r in [l["half"] + 1.0 + 2 * px]]
            if boxes:
                lines = strips(curve_paths)
                for b in boxes:
                    rs, cs = _window(x0, z0, px, m.shape, b)
                    m[rs, cs] &= np.uint8(~ROAD & 0xFF)
                for b in boxes:
                    draw_roads(m, st, lines, x0, z0, px, np.array(b, float))
    if m is None:
        m = mask(sites_path, curve_paths, cell, cells, res, fade)
    tmp = out_png + ".tmp"
    Image.fromarray(m, "L").save(tmp, format="PNG")
    os.replace(tmp, out_png)
    x0, z0 = (float(v) for v in worldlayout.cell_origin(cell[0], cell[1]))
    side = {"origin": [x0, z0], "cells": list(cells), "res": res, "m_per_px": terrain_gen.CELL12 / (res - 1), "flags": FLAGS}
    sp = os.path.splitext(out_png)[0] + ".json"
    with open(sp + ".tmp", "w") as fh:
        json.dump(side, fh, indent=1)
    os.replace(sp + ".tmp", sp)
    print(f"{out_png}: {m.shape[1]}x{m.shape[0]}, pad {int(np.count_nonzero(m & PAD))} / road {int(np.count_nonzero(m & ROAD))}"
          f" / fade {int(np.count_nonzero(m & FADE))} nodes")


def main(argv):
    opts, pos = {}, []
    it = iter(argv)
    for a in it:
        if a.startswith("--"):
            opts[a] = next(it)
        else:
            pos.append(a)
    import r6_track
    pos = r6_track.expand_lists(pos)                             # `@list.txt` = the curve paths in that file (a network does not fit on a command line)
    if len(pos) < 2 or "--cell" not in opts:
        sys.exit(__doc__)
    cell = tuple(int(v) for v in opts["--cell"].split(","))
    cells = tuple(int(v) for v in opts.get("--cells", "1,1").split(","))
    changes = json.load(open(opts["--changes"], encoding="utf-8")) if "--changes" in opts else None
    write(pos[0], pos[1], pos[2:], cell, cells, int(opts.get("--res", 2049)), float(opts.get("--fade", terrain_gen.FADE)), opts.get("--from"),
          changes)


if __name__ == "__main__":
    main(sys.argv[1:])
