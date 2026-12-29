"""Painted ground materials (M1, docs/brush-design.md §4.2-§4.5): `paint_layer` entities + their 8-bit weight tiles mixed into
the generator's material rule.

Tiles: `layers/<dir>/paint/<paint layer id>/<i>_<j>.png`, L8 256 x 256, the sculpt tiles' grid (sample (r, c) of tile (i, j) at
layer origin + (512 i + 2 c, 512 j + 2 r), row 0 = Z min); value = the layer's share 0..255.

Per world point (terrain_gen calls Paint.apply after material_weights):
  s_i = share_i (bilinear) * fade(slope in [lo, hi], 5 deg) * fade(height in [lo, hi], 5 m) * (1 - sea membership)
  clumps: a share is turned into ground clumps against a ~10 m noise (a 50 % share = half the area, as vanilla mixes look;
          a 100 % share = all of it), so the top-2 duplex never sits on a tie
  S = min(1, sum s_i);  weights = (1 - S) * rule + sum s_i * look_i
look_i: a biome look = the weights the rule gives its surface class (one-hot class through material_weights: the island's
palette); a fixed look = its [[material, weight]] mix (materials not in the rule's MATS are appended to it). Where the island's
own class is bare (vegetation.preset none: nothing grows by itself) a biome look is the standard ground of its class instead
(style "paint_ground", terrain_gen.PAINT_GROUND): what is painted grows on every island.
Building pads / yards and road corridors still overwrite (memberships puts them in classes pad / yard / road; the paint does
not touch texels whose pad + yard + road membership is set).

Spec file (the terrain step writes work/terrain/paint.json): {"origin": [x0, z0], "cells": [nx, nz], "layers": [{"id", "look",
"class" | null, "ground": [[id, w]] | null, "slope": [lo, hi], "height": [lo, hi], "tiles": {"i_j": png path}, "sha": {...}}]}.
"""
import hashlib
import json
import math
import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import terrain_gen as tg  # noqa: E402
import terrain_sculpt  # noqa: E402

TILE, STEP, TILE_M, TILES_PER_CELL = 256, 2.0, 512.0, 8
LOOKS_JSON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "editor", "schema", "constants", "ground_looks.json")
NAME = re.compile(r"^(\d+)_(\d+)\.png$")
LOCKED = ("pad", "yard", "road")       # classes the paint leaves alone (buildings, roads: they overwrite everything)


def looks():
    with open(LOOKS_JSON, encoding="utf-8") as f:
        return json.load(f)["looks"]


def tile_files(d):
    out = {}
    if d and os.path.isdir(d):
        for n in sorted(os.listdir(d)):
            m = NAME.match(n)
            if m:
                out[(int(m.group(1)), int(m.group(2)))] = os.path.join(d, n)
    return out


def check_tiles(d, cells=(1, 1)):
    """(errors, warnings) of a paint layer's tile folder (names, size, mode; outside the extent = warning)."""
    from PIL import Image
    err, warn = [], []
    if not d or not os.path.isdir(d):
        return err, warn
    nx, nz = cells
    for n in sorted(os.listdir(d)):
        m = NAME.match(n)
        if not m:
            err.append("%s: tile names are <i>_<j>.png" % n)
            continue
        i, j = int(m.group(1)), int(m.group(2))
        if i >= nx * TILES_PER_CELL or j >= nz * TILES_PER_CELL:
            warn.append("%s: outside the extent, ignored" % n)
            continue
        try:
            with Image.open(os.path.join(d, n)) as im:
                if im.size != (TILE, TILE) or im.mode not in ("L", "P", "RGB", "RGBA", "LA"):
                    err.append("%s: need a %d x %d greyscale PNG (got %s %s)" % (n, TILE, TILE, im.size, im.mode))
        except OSError as e:
            err.append("%s: unreadable (%s)" % (n, e))
    return err, warn


def resolve(entity_props, cells):
    """The builder's view of one paint_layer entity: look -> class or ground mix, limits; errors as ValueError."""
    L = looks()
    look = entity_props.get("look", "forest")
    if look not in L:
        raise ValueError("look %r: one of %s" % (look, ", ".join(L)))
    d = L[look]
    out = {"look": look, "class": d.get("class"), "ground": None,
           "slope": list(entity_props.get("slope", d.get("slope", [0, 90]))),
           "height": list(entity_props.get("height", d.get("height", [-1152, 3200])))}
    if not d.get("class"):
        g = entity_props.get("ground") if look == "custom" or entity_props.get("ground") else d.get("ground")
        table = tg.material_table()
        if not isinstance(g, list) or not g:
            raise ValueError("look %s: ground = [[material id, weight], ...] (vanilla ids, terrain_gen_materials.json)" % look)
        for e in g:
            if not (isinstance(e, list) and len(e) == 2 and isinstance(e[0], int) and e[0] in table and float(e[1]) > 0):
                raise ValueError("ground entry %r: [material id, weight > 0], a vanilla material id" % (e,))
        out["ground"] = [[int(m), float(w)] for m, w in g]
    for k in ("slope", "height"):
        v = out[k]
        if not (len(v) == 2 and all(isinstance(x, (int, float)) for x in v) and v[0] < v[1]):
            raise ValueError("%s = %r: [low, high]" % (k, v))
    # V1 vegetation: trees None = auto (the look's "trees"; custom: 1 when its ground grows trees), canopy auto / on / off, plants
    t = entity_props.get("trees")
    if t in (None, "", "auto"):
        t = d.get("trees")
    elif isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 <= t <= 3:
        raise ValueError("trees = %r: 0..3 (a factor of vanilla forest density) or empty for auto" % (t,))
    c = entity_props.get("canopy") or "auto"
    if c not in ("auto", "on", "off"):
        raise ValueError("canopy = %r: auto, on or off" % (c,))
    pl = entity_props.get("plants", 1.0)
    if isinstance(pl, bool) or not isinstance(pl, (int, float)) or not 0 <= pl <= 3:
        raise ValueError("plants = %r: 0..3 (a factor of vanilla density)" % (pl,))
    out.update(trees=None if t is None else float(t), canopy=c, plants=float(pl))
    return out


def warnings(r):
    """Build warnings of a resolved layer (V1): baked trees over a fixed ground that grows none up close pop out of sight."""
    out = []
    if r.get("ground") and (r.get("trees") or 0) > 0:
        table = tg.material_table()
        if not any(table[m].get("tree_hashes") for m, _ in r["ground"]):
            out.append("trees %.2g over a ground without trees (%s): it has no tree objects, so it gets none (pick a forest look)"
                       % (r["trees"], r["look"]))
    return out


def has_canopy(layers):
    """Can one of these resolved layers show a far canopy (Paint.veg: on, or auto with trees over 0.3)? Trees None = the ground's own: may."""
    return any(L["canopy"] == "on" or (L["canopy"] == "auto" and (L["trees"] is None or L["trees"] > 0.3)) for L in layers)


class Paint:
    """The paint layers of a build: shares from their tiles and the material mix of their looks."""

    def __init__(self, spec_path):
        with open(spec_path, encoding="utf-8") as f:
            spec = json.load(f)
        self.x0, self.z0 = (float(v) for v in spec["origin"])
        self.layers = [dict(L, **{"class": None, "ground": tg.PAINT_GROUND[L["class"]]}) if L.get("class") in tg.PAINT_GROUND else L
                       for L in spec["layers"]]
        self.seed = int(spec.get("seed", 1))
        self._stacks = []
        for L in self.layers:
            tiles = {tuple(int(v) for v in k.split("_")): p for k, p in L["tiles"].items()}
            self._stacks.append(self._load(tiles))
            for m, _ in L.get("ground") or []:
                if m not in tg.MAT_ALBEDO:                 # a fixed look's material joins the generator's material space
                    tg.MATS.append(m)
                    tg.MAT_ALBEDO[m] = tg._albedo(m)

    @staticmethod
    def _load(tiles):
        from PIL import Image
        if not tiles:
            return None
        ks = sorted(tiles)
        i0, i1 = min(k[0] for k in ks), max(k[0] for k in ks)
        j0, j1 = min(k[1] for k in ks), max(k[1] for k in ks)
        index = np.full((j1 - j0 + 1, i1 - i0 + 1), -1, np.int32)
        stack = np.zeros((len(ks), TILE, TILE), np.uint8)
        for n, k in enumerate(ks):
            with Image.open(tiles[k]) as im:
                stack[n] = np.asarray(im.convert("L"), np.uint8)
            index[k[1] - j0, k[0] - i0] = n
        return {"i0": i0, "j0": j0, "index": index, "stack": stack}

    def _nodes(self, st, gi, gj):
        ti, tj = np.floor_divide(gi, TILE) - st["i0"], np.floor_divide(gj, TILE) - st["j0"]
        rows, cols = st["index"].shape
        ok = (ti >= 0) & (tj >= 0) & (ti < cols) & (tj < rows)
        n = np.where(ok, st["index"][np.clip(tj, 0, rows - 1), np.clip(ti, 0, cols - 1)], -1)
        out = np.zeros(np.shape(gi))
        has = n >= 0
        out[has] = st["stack"][n[has], (gj - (tj + st["j0"]) * TILE)[has], (gi - (ti + st["i0"]) * TILE)[has]]
        return out

    def share(self, k, x, z):
        """Layer k's bilinear share 0..1 at world (x, z)."""
        st = self._stacks[k]
        if st is None:
            return np.zeros(np.broadcast(np.asarray(x), np.asarray(z)).shape)
        u, v = (np.asarray(x, float) - self.x0) / STEP, (np.asarray(z, float) - self.z0) / STEP
        i0, j0 = np.floor(u).astype(np.int64), np.floor(v).astype(np.int64)
        fu, fv = u - i0, v - j0
        s = ((self._nodes(st, i0, j0) * (1 - fu) + self._nodes(st, i0 + 1, j0) * fu) * (1 - fv) +
             (self._nodes(st, i0, j0 + 1) * (1 - fu) + self._nodes(st, i0 + 1, j0 + 1) * fu) * fv)
        return s / 255.0

    def _window(self, k, box):
        """sha1 of layer k's samples in the node window round box (bilinear reach), "" when none of them is painted (LT-5: keys and
        reach follow the painted samples, not whole 512 m tiles, so a stroke rebuilds only the patches it can change)."""
        st = self._stacks[k]
        if st is None:
            return ""
        if "gindex" not in st:                                 # the tile index in global tile coordinates (window_digest's)
            rows, cols = st["index"].shape
            g = np.full((st["j0"] + rows, st["i0"] + cols), -1, np.int32)
            g[st["j0"]:, st["i0"]:] = st["index"]
            st["gindex"] = g
        return terrain_sculpt.window_digest(lambda gi, gj: self._nodes(st, gi, gj), st["gindex"], self.x0, self.z0, *box)

    def digest(self, box):
        """Text that changes iff a paint layer that can reach box = (x0, z0, x1, z1) changes (per-patch cache keys)."""
        out = []
        for k, L in enumerate(self.layers):
            w = self._window(k, box)
            if w:
                out.append(json.dumps({a: v for a, v in L.items() if a not in ("tiles", "sha")}, sort_keys=True) + w)
        return "\n".join(out)

    def _clumped(self, k, x, z, h, slope, u):
        """Layer k's share at (x, z) after its slope / height limits, turned into clumps against the noise u (0 where unpainted)."""
        s = self.share(k, x, z)
        if not s.any():
            return s
        L = self.layers[k]
        lo, hi = L["slope"]
        s = s * tg.smoothstep(lo - 5, lo, slope) * (1 - tg.smoothstep(hi, hi + 5, slope)) if lo > 0 else s * (
            1 - tg.smoothstep(hi, hi + 5, slope))
        lo, hi = L["height"]
        s = s * tg.smoothstep(lo - 5, lo, h) * (1 - tg.smoothstep(hi, hi + 5, h))
        return tg.smoothstep(-0.1, 0.1, s - u) * (s > 0)   # share -> clumps

    @staticmethod
    def _clump_noise(x, z, seed):
        u = 0.5 + 0.5 * np.clip(tg._noise(seed + 909).fbm(x / 10.0, z / 10.0, 3) * 1.6, -1, 1)
        return np.clip(u, 0.1, 0.9)                            # (V1) a full share = all of it (the feather is +-0.1), 0 = none

    def apply(self, w, mc, x, z, h, ny, seed=1):
        """Material weights w (..., len(MATS)) with the paint mixed in. mc: class memberships (CLASSES); h: m above sea; ny:
        the normal's y (slope)."""
        x, z = np.asarray(x, float), np.asarray(z, float)
        if w.shape[-1] < len(tg.MATS):                       # appended fixed-look materials
            w = np.concatenate([w, np.zeros(w.shape[:-1] + (len(tg.MATS) - w.shape[-1],))], -1)
        free = 1 - mc[..., tg.CLASSES.index("sea")] - sum(mc[..., tg.CLASSES.index(c)] for c in LOCKED)
        free = np.clip(free, 0, 1)
        slope = np.degrees(np.arccos(np.clip(ny, -1, 1)))
        u = self._clump_noise(x, z, seed)
        shares, looks_w = [], []
        for k, L in enumerate(self.layers):
            s = self._clumped(k, x, z, h, slope, u)
            if not s.any():
                continue
            s = s * free
            if not s.any():
                continue
            shares.append(s)
            if L.get("class"):
                one = np.zeros_like(mc)
                one[..., tg.CLASSES.index(L["class"])] = 1.0
                lw = tg.material_weights(one, x, z, seed)
                if lw.shape[-1] < len(tg.MATS):
                    lw = np.concatenate([lw, np.zeros(lw.shape[:-1] + (len(tg.MATS) - lw.shape[-1],))], -1)
            else:
                lw = np.zeros(w.shape)
                tot = sum(wt for _, wt in L["ground"])
                for m, wt in L["ground"]:
                    lw[..., tg.MATS.index(m)] = wt / tot
            looks_w.append(lw)
        if not shares:
            return w
        S = np.stack(shares, 0)
        tot = S.sum(0)
        scale = np.where(tot > 1, 1 / np.maximum(tot, 1e-9), 1.0)
        S = S * scale
        out = w * (1 - np.minimum(tot, 1))[..., None]
        for s, lw in zip(S, looks_w):
            out = out + s[..., None] * lw
        return out

    # ------------------------------------------------------------ V1 vegetation (docs/brush-design.md §4.3)
    # The same clumped shares as the ground (so baked trees and plants stand where the painted ground is, matching the trees and
    # bushes the game grows up close from it), normalised to a sum <= 1; S = their sum, 1 - S stays the rule's.

    def veg(self, k):
        """Layer k's effective vegetation: {"trees": factor, "canopy": 0/1, "plants": factor, "mix": {NameHash: weight}}."""
        if not hasattr(self, "_veg"):
            self._veg = {}
        if k not in self._veg:
            L = self.layers[k]
            if L.get("class") == "forest":
                mix = dict(tg.TREES_FOREST)                    # the island's forest (species / palette), as the rule's forest
            elif L.get("class"):
                c = L["class"]
                mix = tg.tree_mix([(m, w) for m, w, _a in tg.VARIANTS.get(c, [(tg.MAT[c], 1.0, None)])])
            else:
                mix = tg.tree_mix([(m, w / sum(v for _, v in L["ground"])) for m, w in L["ground"]])
            t = L.get("trees")
            t = (1.0 if mix else 0.0) if t is None else float(t)
            t = t if mix else 0.0                              # no tree objects on this ground: no baked trees
            cv = L.get("canopy", "auto")
            cv = 1.0 if cv == "on" or (cv == "auto" and t > 0.3) else 0.0
            self._veg[k] = {"trees": t, "canopy": cv, "plants": float(L.get("plants", 1.0)), "mix": mix}
        return self._veg[k]

    def reach(self, box):
        """Indices of the layers painted (a non-zero sample) within box = (x0, z0, x1, z1) (+ one node)."""
        if not hasattr(self, "_reach"):
            self._reach = {}
        key = tuple(float(v) for v in box)
        if key not in self._reach:
            self._reach[key] = [k for k in range(len(self.layers)) if self._window(k, box)]
        return self._reach[key]

    def max_of(self, what, box):
        """The largest effective `what` ("trees" / "plants") of the layers painted within box; 0 when none reaches it."""
        return max([self.veg(k)[what] for k in self.reach(box)], default=0.0)

    def veg_shares(self, x, z, h, slope, seed, box=None):
        """[(layer index, share)] of the layers painted at (x, z) (clumped, limits applied, sum <= 1); [] when none."""
        x, z = np.asarray(x, float), np.asarray(z, float)
        ks = self.reach(box) if box is not None else range(len(self.layers))
        if not ks:
            return []
        u = self._clump_noise(x, z, seed)
        out = [(k, s) for k in ks for s in [self._clumped(k, x, z, h, slope, u)] if s.any()]
        if out:
            tot = sum(s for _, s in out)
            scale = np.where(tot > 1, 1 / np.maximum(tot, 1e-9), 1.0)
            out = [(k, s * scale) for k, s in out]
        return out

    def cover(self, c, x, z, h, slope, seed):
        """Far-forest coverage c with the painted canopy: (1 - S) c + sum s_i canopy_i (on land)."""
        sh = self.veg_shares(x, z, h, slope, seed, _box(x, z))
        if not sh:
            return c
        S = sum(s for _, s in sh)
        land = tg.smoothstep(0.0, 2.0, h)
        return (1 - S) * c + sum(s * self.veg(k)["canopy"] for k, s in sh) * land


def _box(x, z):
    x, z = np.asarray(x, float), np.asarray(z, float)
    return (float(x.min()), float(z.min()), float(x.max()), float(z.max())) if x.size else (0.0, 0.0, -1.0, -1.0)


def spec_for(layer_dir, origin, cells, entities, seed=1):
    """The spec dict of a layer's paint_layer entities (list of (id, props)) and their tiles; None when nothing is painted."""
    layers, warn = [], []
    for eid, props in entities:
        r = resolve(props, cells)
        d = os.path.join(layer_dir, "paint", eid)
        tiles = {k: p for k, p in tile_files(d).items() if k[0] < cells[0] * TILES_PER_CELL and k[1] < cells[1] * TILES_PER_CELL}
        if not tiles:
            continue
        sha = {}
        for k, p in tiles.items():
            with open(p, "rb") as f:
                sha["%d_%d" % k] = hashlib.sha1(f.read()).hexdigest()
        layers.append(dict(r, id=eid, tiles={"%d_%d" % k: p for k, p in sorted(tiles.items())}, sha=sha))
        warn += ["%s: %s" % (eid, w) for w in warnings(r)]
    if not layers:
        return None
    return {"origin": list(origin), "cells": list(cells), "layers": layers, "seed": seed, "warnings": warn}
