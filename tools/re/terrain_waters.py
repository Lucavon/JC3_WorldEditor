"""WVEG (docs/work-plans/editor-push-2026-10-22.md §2.5g #23): inland water clears the vegetation under it. The project's water boxes (lakes, ponds
and the stepped boxes of rivers: terrain_gen_water.all_boxes) reach the terrain generator as a list of surface rectangles;
where the ground lies below a box's surface (inside its rectangle) the generator removes the far canopy, the baked trees and
small plants, and paints the bed as the "sea" class (seabed materials, nothing grows up close), as the sea does below sea level.

Spec file (the terrain step writes work/terrain/waters.json): {"boxes": [[x0, z0, x1, z1, surface world y], ...]}.
"""
import hashlib
import json

import numpy as np

EDGE = 0.5        # m: the mask fades in over the last EDGE m below the surface (the shore line stays soft)


class Waters:
    def __init__(self, path_or_boxes):
        if isinstance(path_or_boxes, str):
            with open(path_or_boxes, encoding="utf-8") as f:
                path_or_boxes = json.load(f)["boxes"]
        self.boxes = [tuple(float(v) for v in b) for b in path_or_boxes]

    def reach(self, box):
        """The boxes whose rectangle meets box = (x0, z0, x1, z1)."""
        x0, z0, x1, z1 = box
        return [b for b in self.boxes if b[0] <= x1 and b[2] >= x0 and b[1] <= z1 and b[3] >= z0]

    def mask(self, x, z, ground):
        """0..1: under water (1 = more than EDGE m below a box's surface) at world (x, z) with world ground height `ground`."""
        x, z, g = np.asarray(x, float), np.asarray(z, float), np.asarray(ground, float)
        out = np.zeros(np.broadcast(x, z, g).shape)
        if not self.boxes or not out.size:
            return out
        for x0, z0, x1, z1, y in self.reach((float(x.min()), float(z.min()), float(x.max()), float(z.max()))):
            inside = (x >= x0) & (x <= x1) & (z >= z0) & (z <= z1)
            out = np.maximum(out, inside * np.clip((y - g) / EDGE, 0.0, 1.0))
        return out

    def digest(self, box):
        """Text that changes iff a box reaching `box` changes (per-patch cache keys); "" when none reaches it."""
        hit = self.reach(box)
        return hashlib.sha1(repr(hit).encode()).hexdigest() if hit else ""


def spec_boxes(water_spec):
    """[[x0, z0, x1, z1, y]] of a maps-step water spec (steps/maps.py water(b)): the lakes and the rivers' stepped boxes."""
    import terrain_gen_water
    out = []
    for _nm, _tag, cx, y, cz, sx, sz, _d in terrain_gen_water.all_boxes(water_spec):
        out.append([cx - sx / 2, cz - sz / 2, cx + sx / 2, cz + sz / 2, y])
    return out
