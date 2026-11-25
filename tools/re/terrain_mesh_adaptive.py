"""The adaptive LOD 9 mesh: what it is (crates/mesher, crates/surface, docs/terrain.md "Adaptive mesh") and the constants the rest of the tools read about it. The mesher and the
writer are the kernels'; `terrain_mesh_adaptive` keeps its name because layers, caches and docs call the setting by it."""
import os

LATTICE = 2.0                                  # m: texel lattice of every quad size (vanilla ~2.1 m, heightmap bake 2 m)
TILES = {16: 17, 8: 9, 4: 5, 2: 3}             # quad edge in lattice steps -> tile edge in texels (32 / 16 / 8 / 4 m quads)
ROOT = 16                                      # root quads 32 m (vanilla open-ocean LOD 9 layout)
SPHERE_CODES = {3: (0, 1), 5: (1, 3), 9: (2, 5), 17: (3, 8)}
RELAX = False        # terrain_gen.write_patch_ladder (W0a): write a sphere code above the tile's vanilla range instead of refusing the patch
MAX_QUADS = 8192                               # GPU upload: 0x2000 quads per LOD 9 slot (terrain.md "GPU upload")
DEFAULT_BUDGET = 2048
DEFAULT_TOL = 0.5                              # m: max |heightmap - bilinear control quad| before a quad is split
DIRECTIONS = ("vertical", "slope")                                 # the layer setting terrain.directions
SLOPE_FROM, SLOPE_TO = 20.0, 35.0
TEXEL_MISS = 0.05                              # m: T6b check, texels on the target surface
FANS = os.environ.get("JC3_FANS", "1") != "0"    # a quad with vertices of smaller neighbours inside its edges is written as a centre fan
