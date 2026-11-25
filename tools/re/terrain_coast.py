"""Distance to the water for the Earth beach rule (layer setting `terrain.beach` "coast", docs/terrain.md "Earth layer dials").

The generator paints every texel below 4 m above sea as beach (`terrain_gen.memberships`: `land = smoothstep(3, 5, h)`), which is right
for a Pacific island and wrong for Europe, where the Dutch polders, the Po plain and the Baltic lowland are 0-10 m above sea
(game metres) for hundreds of kilometres. With `Coast` the beach is limited to the strip within `reach` m of the water, and to slopes a
beach can have; everywhere else the land classes (flat / mid / rock / forest by normal and cover) apply from the waterline up.

`Coast(H, reach)` answers `dist(x, z)`: metres to the nearest water node of the heightfield H, capped at `cap`. Water = ground below
`level` m above sea (the sea, sea-level river channels, carved lake basins) or under a water box (`H.waters`). The distance is the
16-neighbour chamfer metric of `earth_vec.distance_to` (at most 2.8 % above Euclid) on a lattice of STEP m at multiples of STEP in world
x / z, computed lazily in block-aligned windows: a node a full `pad` inside a window sees all the water that matters, and the two-sweep
chamfer is exact, so two windows that overlap agree on those nodes. **So a cached window answers a query only if the query's box plus its
pad lies inside it** (2026-11-02, plan OP-2a: it used to answer anything inside the window, which made an answer depend on the queries before
it, up to 72 m off near a window's edge), and the answer at a point depends neither on which patch asked nor on the order of the
queries (patch seams stay seamless). Distances are sampled bilinearly from the lattice, with the fraction taken on the global lattice.

One window per patch: `Coast.begin_patch(box)` (terrain_gen.climate_scope, the patch +- 8 m) makes the first query inside the box build the
window for the whole box, which then serves the patch; a far patch used to rebuild windows up to 1,195 times. Filled on first use, so a
patch that never asks pays nothing. A query outside the box gets a window of its own and never pushes that one out. A caller that skips
begin_patch gets the same answers.

River or sea (2026-11-02, build/reports/earth-layer-fixes.md "Water colour and shores"): the Earth ground has two kinds of water, and the
water shader paints them alike (the colour is the lit ground seen through the water, `build/water_color/`), so the ground under and
beside them has to tell them apart. `Coast.river_bed(x, z)` is 1 on river water (a channel whose widest point within PROBE m is
narrower than RIVER_HALF m on each side: the carved sea-level river channels, 12-30 m wide), 0 on the open sea, a lake basin, and on
land; `Coast.bank(x, z)` is 1 on land whose nearest water is a river (within the beach reach), 0 where it is the sea or a lake;
`Coast.kind_dist(x, z)` gives both distances. Same lattice, same block-aligned windows and same rule as `dist`, with a wider pad
(`kpad`: a node's answer depends on the water 2 x PROBE + cap away), so patches agree on shared nodes.

`shore_adaptive` is the waterline remap of terrain_sites.shore with its step faded out where the ground is already steep (Europe cells:
the step made 2-4 m scarps at the waterline that read as beach terraces on steep coasts).
"""
import math

import numpy as np

import native_raster

SEA = 1024.0
STEP = 4.0                   # lattice spacing (m)
BLOCK = 512.0                # windows start on multiples of this (one LOD 9 patch), so neighbouring queries share a window
LEVEL = 0.25                 # ground below this many metres above sea counts as water
FAR = 3.0                    # `cap` = FAR x reach: the distance is clipped there (the ramp of the rule ends at 1.3 x reach)
PROBE = 64.0                 # m: the widest point of a water body is looked for this far round a node (river or sea)
RIVER_HALF = 48.0            # m: a water node is river when no land is farther than this from the widest point within PROBE (ramp from 0.7 x)


class Coast:
    def __init__(self, H, reach=24.0, level=LEVEL):
        if not reach > 0:
            raise ValueError("beach reach must be > 0 m")
        self.H, self.reach, self.level = H, float(reach), float(level)
        self.cap = max(FAR * self.reach, 4 * STEP)
        self.pad = self.cap + 2 * STEP        # metres round a query that the distance can depend on (cache keys)
        self.kpad = self.cap + 2.0 * PROBE + 6 * STEP       # the same for the river-or-sea answers
        self._patch = None                    # the current patch's box (begin_patch)
        self._win, self._kwin = None, None    # the windows of that box: (box, i0, j0, d), (box, i0, j0, river water 0..1, d_river, d_other)
        self._wins, self._kwins = [], []      # windows of queries outside it, at most two of each, most recent first

    def spec(self):
        return {"reach": self.reach, "level": self.level}

    def begin_patch(self, x0, z0, x1, z1):
        """A new patch with this box (world metres): drop every window. The first query inside the box builds the window of the whole box."""
        self._patch = (float(x0), float(z0), float(x1), float(z1))
        self._win, self._kwin = None, None
        self._wins, self._kwins = [], []

    def _in_patch(self, x0, z0, x1, z1):
        b = self._patch
        return b is not None and b[0] <= x0 and b[1] <= z0 and x1 <= b[2] and z1 <= b[3]

    def _lattice(self, pad, x0, z0, x1, z1):
        """(box, i0, j0, X, Z): the block-aligned window that covers [x0, x1] x [z0, z1] plus `pad`, and its nodes."""
        bx0, bz0 = (math.floor((v - pad) / BLOCK) * BLOCK for v in (x0, z0))
        bx1, bz1 = (math.ceil((v + pad) / BLOCK) * BLOCK for v in (x1, z1))
        i0, j0 = int(round(bx0 / STEP)), int(round(bz0 / STEP))
        ni, nj = int(round((bx1 - bx0) / STEP)) + 1, int(round((bz1 - bz0) / STEP)) + 1
        X, Z = np.meshgrid((i0 + np.arange(ni)) * STEP, (j0 + np.arange(nj)) * STEP)
        return (bx0, bz0, bx1, bz1), i0, j0, X, Z

    def _water(self, X, Z):
        y = self.H(X, Z)
        water = (y - SEA) < self.level
        waters = getattr(self.H, "waters", None)
        if waters is not None:
            water |= waters.mask(X, Z, y) > 0.5
        return water

    def _window(self, x0, z0, x1, z1):
        """(i0, j0, d): the distance lattice (metres) of a window that holds [x0, x1] x [z0, z1] padded by `pad`."""
        w = _holding((self._win, *self._wins), self.pad, x0, z0, x1, z1)
        if w is not None:
            return w[1:]
        whole = self._in_patch(x0, z0, x1, z1)
        box, i0, j0, X, Z = self._lattice(self.pad, *(self._patch if whole else (x0, z0, x1, z1)))
        import earth_vec
        w = (box, i0, j0, earth_vec.distance_to(self._water(X, Z), spacing=STEP, limit=self.cap, col0=i0))
        if whole:
            self._win = w
        else:
            self._wins.insert(0, w)
            del self._wins[2:]
        return w[1:]

    def dist(self, x, z):
        """Metres from (x, z) to the nearest water (the waterline between the water and land nodes), at most `cap` (float64, the shape of x / z)."""
        x, z = np.asarray(x, np.float64), np.asarray(z, np.float64)
        i0, j0, d = self._window(float(x.min()), float(z.min()), float(x.max()), float(z.max()))
        return np.maximum(self._sample(d, i0, j0, x, z) - 0.5 * STEP, 0.0)      # the waterline lies between a water node and a land node: half a node closer

    # ---- river or sea

    def _kind_window(self, x0, z0, x1, z1):
        """(i0, j0, river, d_river, d_other): lattice of a window that holds [x0, x1] x [z0, z1] padded by `kpad`."""
        w = _holding((self._kwin, *self._kwins), self.kpad, x0, z0, x1, z1)
        if w is not None:
            return w[1:]
        whole = self._in_patch(x0, z0, x1, z1)
        box, i0, j0, X, Z = self._lattice(self.kpad, *(self._patch if whole else (x0, z0, x1, z1)))
        import earth_vec
        water = self._water(X, Z)
        dl = earth_vec.distance_to(~water, spacing=STEP, limit=PROBE + STEP, col0=i0)          # water node -> nearest land
        k = 2 * int(round(PROBE / STEP)) + 1
        wide = earth_vec.square_filter(np.where(water, dl, np.float32(0)), k, np.maximum)       # half-width of the widest point round the node
        river = water * (1.0 - _smoothstep(0.7 * RIVER_HALF, RIVER_HALF, wide))
        rv = river > 0.5
        d_river = earth_vec.distance_to(rv, spacing=STEP, limit=self.cap, col0=i0)
        d_other = earth_vec.distance_to(water & ~rv, spacing=STEP, limit=self.cap, col0=i0)
        w = (box, i0, j0, river.astype(np.float32), d_river, d_other)
        if whole:
            self._kwin = w
        else:
            self._kwins.insert(0, w)
            del self._kwins[2:]
        return w[1:]

    @staticmethod
    def _sample(a, i0, j0, x, z):
        fx, fz = x / STEP, z / STEP
        ix, iz = np.floor(fx), np.floor(fz)
        u, v = fx - ix, fz - iz                   # on the global lattice: fx - i0 rounds differently per window where i0 and x differ in sign or size (near the world's axes)
        ix, iz = ix.astype(np.int64) - i0, iz.astype(np.int64) - j0
        return (a[iz, ix] * (1 - u) + a[iz, ix + 1] * u) * (1 - v) + (a[iz + 1, ix] * (1 - u) + a[iz + 1, ix + 1] * u) * v

    def _kinds(self, x, z):
        x, z = np.asarray(x, np.float64), np.asarray(z, np.float64)
        i0, j0, river, d_river, d_other = self._kind_window(float(x.min()), float(z.min()), float(x.max()), float(z.max()))
        return (self._sample(river, i0, j0, x, z), self._sample(d_river, i0, j0, x, z), self._sample(d_other, i0, j0, x, z))

    def river_bed(self, x, z):
        """0..1: 1 on river water (narrow channels), 0 on the open sea, lake basins and land (bilinear on the lattice, so the edge of the
        channel is a ramp of about one lattice step)."""
        return self._kinds(x, z)[0]

    def kind_dist(self, x, z):
        """(d_river, d_other): metres to the nearest river water and to the nearest other water (sea, lake basin, water box), each at most `cap`."""
        _, dr, do = self._kinds(x, z)
        return np.maximum(dr - 0.5 * STEP, 0.0), np.maximum(do - 0.5 * STEP, 0.0)

    def bank(self, x, z):
        """0..1: 1 on land whose nearest water is a river and within the beach reach, 0 where the nearest water is the sea or a lake (or none is
        near). A ramp of +-6 m between "river is nearer" and "other water is nearer"; the reach ramp is beach_factor's (0.7 .. 1.3 x reach)."""
        dr, do = self.kind_dist(x, z)
        near = 1.0 - _smoothstep(0.7 * self.reach, 1.3 * self.reach, np.minimum(dr, do))
        return near * (1.0 - _smoothstep(-6.0, 6.0, dr - do))


def _holding(wins, pad, x0, z0, x1, z1):
    """The first window that holds [x0, x1] x [z0, z1] plus `pad`, or None. Anything less can miss water beyond the window's edge."""
    for w in wins:
        if w is not None:
            b = w[0]
            if b[0] <= x0 - pad and b[1] <= z0 - pad and x1 + pad <= b[2] and z1 + pad <= b[3]:
                return w
    return None


def beach_factor(coast, x, z, ny, nz):
    """1 where the beach rule applies (within `reach` of the water, a beach slope), 0 elsewhere; `nz` = a Noise (terrain_gen) that
    makes the border meander. The ramp runs from 0.7 to 1.3 x reach; a bank steeper than ~35 degrees (normal Y below 0.8) is rock or
    grass down to the water, never sand; the full beach needs less than ~25 degrees (normal Y above 0.92)."""
    sm = _smoothstep
    d = coast.dist(x, z)
    dn = d * (1.0 + 0.30 * nz.fbm(x / 37.0 + 311.7, z / 37.0 - 52.3, 3))
    near = 1.0 - sm(0.7 * coast.reach, 1.3 * coast.reach, dn)
    return near * sm(0.80, 0.92, ny)


def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def shore_adaptive(h, step, width, offset, px_m, taper=(3.0, 8.0), g0=0.12, g1=0.45):
    """terrain_sites.shore (the vanilla-like waterline remap h -> h + offset + step * tanh((h + offset) / width), faded out between taper[0] and
    taper[1] m from sea level) with the remap scaled by f = 1 - smoothstep(g0, g1, g), g = the steepest height step to a 4-neighbour (m per m,
    px_m = node spacing) within 2 nodes. The remap raises the land at the waterline by up to ~1.2 m and lowers the sea by up to ~0.9 m: a gentle
    coast gets the vanilla step (0.5 m per m at the waterline), but a coast that is already steep (a 1.0 m step per 2 m node) used to get the same
    2 m on top: 2-4 m scarps between neighbouring nodes along the whole waterline, which a diagonal coast shows as stairs ("beach terraces").
    f = 1 on slopes below g0 (0.12 m / m, 7 degrees) and 0 above g1 (0.45, 24 degrees). Everything is local (radius 3 nodes), so cells made with
    a margin of 3 nodes or more agree on their shared nodes. For any fixed f in [0, 1] the map is monotone in h."""
    import earth_vec
    h = np.asarray(h, np.float32)
    s = offset + step * np.tanh((h + offset) / width)
    p = np.pad(h, 1, mode="edge")
    c = p[1:-1, 1:-1]
    g = np.maximum(np.maximum(np.abs(c - p[:-2, 1:-1]), np.abs(c - p[2:, 1:-1])),
                   np.maximum(np.abs(c - p[1:-1, :-2]), np.abs(c - p[1:-1, 2:]))) / float(px_m)
    g = earth_vec.square_filter(g, 5, np.maximum)
    f = 1.0 - _smoothstep(g0, g1, g)
    return (h + s * (1.0 - _smoothstep(taper[0], taper[1], np.abs(h))) * f).astype(np.float32)


def waterline_limit(h, step=1.3, band=4.0, sweeps=40):
    """Limit the height step between neighbouring nodes near the waterline to `step` m (default 1.3 m per node: 33 degrees at 2 m spacing, the steepest
    a vanilla beach is). Each sweep moves every node toward each over-steep neighbour by a quarter of the excess (a pair closes half its excess per
    sweep), a node never changes sign (the waterline stays between the same nodes) and keeps at least 2 cm from 0. The band is |h| < `band` m, faded out
    over its last metre. Local: the result at a node depends on nodes within `sweeps` nodes, so cells with a margin of that many nodes agree.
    **Continuous in the input**, so two blocks whose inputs differ by float noise agree to about that noise (1e-6 in, below 1e-4 out): every
    weight is a smoothstep (the band edge, the 2 - 50 cm zone round 0), the divisor is fixed (an averaged divisor jumps when a neighbour's excess crosses
    0) and no hard sign test is used (that gave 4 cm seams, 2026-11-02). After shore_adaptive: what is left is the DEM's own steepness (a 1 m per
    node coast gets a 2.5 m step from the dip and the remap)."""
    return native_raster.waterline_limit(h, step, band, sweeps)
