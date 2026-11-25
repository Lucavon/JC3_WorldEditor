"""Earth projection: Web Mercator window <-> game world x/z, both ways (docs/work-plans/world-map.md I1: the ONLY place the formula lives).

A window is a block of n x n XYZ web-map tiles at one zoom (x0, y0 = its north-west tile) laid on a square game map of `size` m whose
north-west corner is the world point (ox, oz). North = -Z, east = +X. Tile identity (docs/work-plans/europe-map.md §5): with
size / n = 512 m a tile is exactly one LOD 9 terrain patch (256 px at 2 m/px), so LOD 9 patch (x, z) = tile (x0 + x, y0 + z).

    from earth_proj import PROFILES
    w = PROFILES["europe65"]                     # zoom 9, x0 216, y0 96, n 128, 65,536 m, origin (-27,648, -39,936)
    x, z = w.lonlat_to_world(2.3522, 48.8566)    # Paris, any numpy shape
    lon, lat = w.world_to_lonlat(x, z)

Profiles: `europe65` (the §5 target) and `europe32` (the §1-4 fallback, zoom 8, 64 tiles, 32,768 m, origin -16,384 / -16,384).
Command line: `python tools/re/earth_proj.py [profile]` prints the check positions.
"""
import math
import sys

import numpy as np

R_EARTH = 6378137.0                    # Web Mercator sphere radius (m)
MAX_LAT = 85.0511287798066
TILE_PX = 256                          # Terrarium / web-map tile edge in pixels
LOD_CELL_PATCHES = 8                   # a LOD 12 cell = 8 x 8 LOD 9 patches (4,096 m)


class Window:
    def __init__(self, zoom, x0, y0, n, size, ox, oz, name=""):
        self.zoom, self.x0, self.y0, self.n = int(zoom), int(x0), int(y0), int(n)
        self.size, self.ox, self.oz = float(size), float(ox), float(oz)
        self.name = name
        self.scale = float(1 << self.zoom)            # tiles per world circumference at this zoom

    # ------------------------------------------------------------------ derived sizes
    @property
    def tile_m(self):
        """Game metres per tile edge (512 for both profiles: one tile = one LOD 9 patch)."""
        return self.size / self.n

    @property
    def px_m(self):
        """Game metres per source pixel (2.0: the terrain's bake_res)."""
        return self.tile_m / TILE_PX

    @property
    def cells(self):
        """LOD 12 cells per side (16 for europe65, 8 for europe32)."""
        return self.n // LOD_CELL_PATCHES

    @property
    def cell_m(self):
        return self.tile_m * LOD_CELL_PATCHES

    def __repr__(self):
        return "Window(%s zoom %d tiles x %d..%d y %d..%d, %g m, origin %g/%g)" % (
            self.name or "?", self.zoom, self.x0, self.x0 + self.n - 1, self.y0, self.y0 + self.n - 1, self.size, self.ox, self.oz)

    # ------------------------------------------------------------------ lon/lat <-> fractional global tile
    def lonlat_to_tile(self, lon, lat):
        """(lon, lat) degrees -> fractional global tile coordinates (tx, ty) at this zoom (ty grows southwards)."""
        lon = np.asarray(lon, np.float64)
        lat = np.clip(np.asarray(lat, np.float64), -MAX_LAT, MAX_LAT)
        tx = (lon + 180.0) / 360.0 * self.scale
        s = np.sin(np.radians(lat))
        ty = (0.5 - np.log((1.0 + s) / (1.0 - s)) / (4.0 * math.pi)) * self.scale
        return tx, ty

    def tile_to_lonlat(self, tx, ty):
        tx = np.asarray(tx, np.float64)
        ty = np.asarray(ty, np.float64)
        lon = tx / self.scale * 360.0 - 180.0
        lat = np.degrees(np.arctan(np.sinh(math.pi * (1.0 - 2.0 * ty / self.scale))))
        return lon, lat

    # ------------------------------------------------------------------ tile <-> world
    def tile_to_world(self, tx, ty):
        tx = np.asarray(tx, np.float64)
        ty = np.asarray(ty, np.float64)
        return self.ox + (tx - self.x0) * self.tile_m, self.oz + (ty - self.y0) * self.tile_m

    def world_to_tile(self, x, z):
        x = np.asarray(x, np.float64)
        z = np.asarray(z, np.float64)
        return self.x0 + (x - self.ox) / self.tile_m, self.y0 + (z - self.oz) / self.tile_m

    def lonlat_to_world(self, lon, lat):
        """(lon, lat) -> world (x, z) in metres: x east, z south (north = -Z)."""
        return self.tile_to_world(*self.lonlat_to_tile(lon, lat))

    def world_to_lonlat(self, x, z):
        return self.tile_to_lonlat(*self.world_to_tile(x, z))

    # ------------------------------------------------------------------ global node grid (2 m lattice from the window's NW corner)
    def lonlat_to_node(self, lon, lat):
        """Fractional global node coordinates (i east, j south) of the 2 m lattice whose node (0, 0) is the window's NW corner. Node (i, j)
        is at world (ox + i * node_m, oz + j * node_m). Used by the rasterisers so every cell computes the same arithmetic."""
        tx, ty = self.lonlat_to_tile(lon, lat)
        k = TILE_PX * self.tile_m / (TILE_PX * self.px_m)       # nodes per tile = tile_m / px_m = 256
        return (tx - self.x0) * k, (ty - self.y0) * k

    def node_to_world(self, i, j):
        return self.ox + np.asarray(i, np.float64) * self.px_m, self.oz + np.asarray(j, np.float64) * self.px_m

    @property
    def nodes(self):
        """Nodes per side of the whole window at 2 m (32,769 for europe65)."""
        return int(round(self.size / self.px_m)) + 1

    # ------------------------------------------------------------------ tiles <-> LOD 9 patches / LOD 12 cells
    def tile_to_patch(self, tx, ty):
        """Global tile (integers) -> LOD 9 patch (px, pz) relative to the window (the terrain's patch index)."""
        return np.asarray(tx) - self.x0, np.asarray(ty) - self.y0

    def patch_to_tile(self, px, pz):
        return np.asarray(px) + self.x0, np.asarray(pz) + self.y0

    def patch_rect(self, px, pz):
        """World rectangle (x0, z0, x1, z1) of LOD 9 patch (px, pz)."""
        return (self.ox + px * self.tile_m, self.oz + pz * self.tile_m, self.ox + (px + 1) * self.tile_m, self.oz + (pz + 1) * self.tile_m)

    def cell_rect(self, cx, cz):
        """World rectangle of LOD 12 cell (cx, cz), counted from the window's north-west corner (cells are 8 x 8 patches)."""
        return (self.ox + cx * self.cell_m, self.oz + cz * self.cell_m, self.ox + (cx + 1) * self.cell_m, self.oz + (cz + 1) * self.cell_m)

    def cell_tiles(self, cx, cz):
        """Global tile ranges (tx0, ty0, tx1, ty1) inclusive of cell (cx, cz)."""
        return (self.x0 + cx * LOD_CELL_PATCHES, self.y0 + cz * LOD_CELL_PATCHES,
                self.x0 + (cx + 1) * LOD_CELL_PATCHES - 1, self.y0 + (cz + 1) * LOD_CELL_PATCHES - 1)

    def cell_of_world(self, x, z):
        """LOD 12 cell index (cx, cz) containing the world point (clamped into the window)."""
        cx = np.clip(np.floor((np.asarray(x, np.float64) - self.ox) / self.cell_m), 0, self.cells - 1).astype(int)
        cz = np.clip(np.floor((np.asarray(z, np.float64) - self.oz) / self.cell_m), 0, self.cells - 1).astype(int)
        return cx, cz

    # ------------------------------------------------------------------ window extent
    def contains_world(self, x, z):
        x = np.asarray(x, np.float64)
        z = np.asarray(z, np.float64)
        return (x >= self.ox) & (x <= self.ox + self.size) & (z >= self.oz) & (z <= self.oz + self.size)

    def bounds_lonlat(self):
        """(west, south, east, north) of the window in degrees."""
        w, n = self.tile_to_lonlat(self.x0, self.y0)
        e, s = self.tile_to_lonlat(self.x0 + self.n, self.y0 + self.n)
        return float(w), float(s), float(e), float(n)

    def game_m_per_real_km(self, lat):
        """Game metres per real kilometre at a latitude (10.2 at 50 N for europe65)."""
        ground_px_m = 2.0 * math.pi * R_EARTH * np.cos(np.radians(lat)) / (TILE_PX * self.scale)     # real m per source pixel
        return self.px_m / (np.asarray(ground_px_m) / 1000.0)

    def to_dict(self):
        return {"name": self.name, "zoom": self.zoom, "x0": self.x0, "y0": self.y0, "n": self.n, "size": self.size, "origin": [self.ox, self.oz]}

    @staticmethod
    def from_dict(d):
        return Window(d["zoom"], d["x0"], d["y0"], d["n"], d["size"], d["origin"][0], d["origin"][1], d.get("name", ""))


PROFILES = {
    # docs/work-plans/europe-map.md §5: 28.1 W - 61.9 E, 21.9 - 74.0 N on 65,536 m; the old 32 km square (+-16,384) is tiles x 238-301, y 142-205
    "europe65": Window(9, 216, 96, 128, 65536.0, -27648.0, -39936.0, "europe65"),
    # §1-4, the fallback: the same window on the old 32,768 m map (tile identity: LOD 9 patch (x, z) = zoom-8 tile (108 + x, 48 + z))
    "europe32": Window(8, 108, 48, 64, 32768.0, -16384.0, -16384.0, "europe32"),
}

# docs/work-plans/europe-map.md §5 / §1 check places (lon, lat) and the plan's x / z for each profile. The plan's x / z were computed from
# these (rounded) coordinates; any other spelling of a city (e.g. Moscow 37.6173 / 55.7558) is 2-7 m away, which is the plan's rounding.
PLACES = {
    "London": (-0.1277, 51.5070), "Paris": (2.3524, 48.8566), "Berlin": (13.4047, 52.5204), "Rome": (12.4969, 41.9033),
    "Moscow": (37.6199, 55.7603), "Nordkapp": (25.7794, 71.1700), "Reykjavik": (-21.9397, 64.1501),
}
# europe-map.md §1 (the 32 km table) with the usual coordinates of each city
PLACES32 = {
    "Reykjavik": (-21.9426, 64.1466), "Lisbon": (-9.1393, 38.7223), "Madrid": (-3.7038, 40.4168), "London": (-0.1278, 51.5074), "Paris": (2.3522, 48.8566),
    "Berlin": (13.4050, 52.5200), "Rome": (12.4964, 41.9028), "Vienna": (16.3738, 48.2082), "Moscow": (37.6173, 55.7558), "Istanbul": (28.9784, 41.0082),
    "Nordkapp": (25.7794, 71.1700),
}
EXPECTED32 = {"Reykjavik": (-14133, -6126), "Lisbon": (-9472, 9264), "Madrid": (-7493, 8462), "London": (-6191, 2625), "Paris": (-5288, 4132),
              "Berlin": (-1263, 2026), "Rome": (-1594, 7744), "Vienna": (-182, 4489), "Moscow": (7552, 13), "Istanbul": (4407, 8178), "Nordkapp": (3242, -12908)}
EXPECTED = {
    "europe65": {"London": (-7261, -1918), "Paris": (-5455, 1097), "Berlin": (2593, -3117), "Rome": (1932, 8319),
                 "Moscow": (20226, -7147), "Nordkapp": (11604, -32984), "Reykjavik": (-23144, -19426)},
    "europe32": {"London": (-6191, 2625)},
}


def main(argv):
    name = argv[0] if argv else "europe65"
    w = PROFILES[name]
    print(w)
    print("bounds W/S/E/N: %.2f %.2f %.2f %.2f" % w.bounds_lonlat())
    for city, (lon, lat) in PLACES.items():
        x, z = w.lonlat_to_world(lon, lat)
        exp = EXPECTED.get(name, {}).get(city)
        print("  %-10s %9.1f %9.1f   %s" % (city, x, z, "plan %d / %d" % exp if exp else ""))


if __name__ == "__main__":
    main(sys.argv[1:])
