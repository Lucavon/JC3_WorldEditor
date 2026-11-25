"""World layout of the generated terrain: where patch index (0, 0) lies and how big the world is (W0a, docs/terrain.md "World layout").

Vanilla: a 32,768 m square, the engine's patch system starts at (-16384, -16384), patch (lod, px, pz) lies at `origin + p * 512 * 2^(lod-9)`
and a LOD 12 cell is 4096 m. The DLL feature `world_size` (docs/research/WS_world_scale.md) lets the world be bigger and pins the patch
system's origin anywhere (the Europe layout: 65,536 m, origin -27,648 / -39,936). `PatchSystemFromWorld` computes
`floor(x - origin) >> lod`, so patch file names must count from that origin: every tool that turns a patch index into a world position (or
back) reads OX / OZ here instead of a literal -16384.

The layout comes from the environment (`JC3_WORLD` = "size,origin_x,origin_z", set by the builder for every tool it runs and read at
import, so the spawned pool workers have it too) or from `configure()`. No variable = vanilla, and then every number below equals the
literal it replaces (a project without a `world` setting builds byte for byte as before).

The *global* maps, the navmesh and the PDA map are still vanilla-sized (the engine's 64 x 64 navmesh ids, the 1/32768 uv of the water and
terrain shaders, the PDA's 1/32 scale): they cover `MAPS_*`, the old square world +-16,384, wherever the patches lie, until the DLL work of
session ws-p2p4 (P2-P4) has made them bigger. Those extents are parameters too (`configure(maps=)`, `pda_size=`; env
"size,ox,oz,maps_ox,maps_oz,maps_size,pda_size"), so only this file changes then. Nothing that makes a terrain patch reads MAPS_*
or PDA_SIZE (the old-ground lookup uses VANILLA_MAPS: the vanilla heightfield is the old square's whatever the maps extents), so
changing them rebuilds maps / PDA / navmesh, never the patches.
"""
import math
import os

ENV = "JC3_WORLD"
CELL12 = 4096                    # a LOD 12 cell: 8 x 8 LOD 9 patches
VANILLA_SIZE = 32768
VANILLA_ORIGIN = (-16384, -16384)
VANILLA_MAPS = (-16384, -16384, 32768)
VANILLA_PDA = 32768

SIZE = VANILLA_SIZE
OX, OZ = VANILLA_ORIGIN
MAPS_OX, MAPS_OZ, MAPS_SIZE = VANILLA_MAPS      # the square the global maps / navmesh / PDA cover (world coordinates)
PDA_SIZE = VANILLA_PDA                           # side (m) of the PDA map's square, centred on world 0 (a multiple of 8192): the vanilla map image is
                                                 # 32,768 m; a bigger world's PDA (project.json world.pda_size, default_pda_size()) is baked for this side
NAV_TILE = 512                                   # navmesh tile edge; ids count from the maps origin (vanilla: 64 x 64 tiles)
NAV_TILES = 64


def _num(v):
    f = float(v)
    return int(f) if f == int(f) else f


def default_pda_size(size=None, origin=None):
    """The PDA square (centred on world 0) that holds a world: 2 * 4096 * ceil(max |coordinate| / 4096) (Europe: 81,920). A rule for
    whoever writes a project's `world.pda_size`; an absent key means the vanilla 32,768, not this."""
    size = SIZE if size is None else int(size)
    origin = (OX, OZ) if origin is None else origin
    edge = max(abs(origin[0]), abs(origin[1]), abs(origin[0] + size), abs(origin[1] + size))
    return 2 * 4096 * max(1, math.ceil(edge / 4096))


def configure(size=VANILLA_SIZE, origin=VANILLA_ORIGIN, maps=VANILLA_MAPS, pda_size=VANILLA_PDA):
    """Set the layout of this process (the environment is not touched; `env()` gives the string for child processes)."""
    global SIZE, OX, OZ, MAPS_OX, MAPS_OZ, MAPS_SIZE, NAV_TILES, PDA_SIZE
    size = int(size)
    if size < CELL12 or size % CELL12 or size > 65536:
        raise ValueError("world size %r: a multiple of %d m, at most 65,536 (the stream system's extent is 16-bit)" % (size, CELL12))
    if any(float(v) != int(v) or int(v) % 512 for v in origin):
        raise ValueError("world origin %r: whole multiples of 512 m (a LOD 9 patch)" % (list(origin),))
    pda_size = int(pda_size)
    if pda_size < VANILLA_PDA or pda_size % 8192:
        raise ValueError("PDA size %r: a multiple of 8192 m, at least %d" % (pda_size, VANILLA_PDA))
    SIZE, OX, OZ = size, int(origin[0]), int(origin[1])
    MAPS_OX, MAPS_OZ, MAPS_SIZE = (int(v) for v in maps)
    NAV_TILES = MAPS_SIZE // NAV_TILE
    PDA_SIZE = pda_size


def env(size=None, origin=None, maps=None, pda_size=None):
    """The JC3_WORLD value for the layout (given or current); "" for the vanilla layout (then the variable is better left unset).
    Format: size,origin_x,origin_z[,maps_x,maps_z,maps_size[,pda_size]] (the tail is left out while it is vanilla's)."""
    size = SIZE if size is None else int(size)
    origin = (OX, OZ) if origin is None else origin
    maps = (MAPS_OX, MAPS_OZ, MAPS_SIZE) if maps is None else maps
    pda_size = PDA_SIZE if pda_size is None else int(pda_size)
    maps = tuple(int(v) for v in maps)
    if size == VANILLA_SIZE and tuple(int(v) for v in origin) == VANILLA_ORIGIN and maps == VANILLA_MAPS and pda_size == VANILLA_PDA:
        return ""
    s = "%d,%d,%d" % (size, int(origin[0]), int(origin[1]))
    if maps == VANILLA_MAPS and pda_size == VANILLA_PDA:
        return s
    return s + ",%d,%d,%d" % maps + ("" if pda_size == VANILLA_PDA else ",%d" % pda_size)


def from_env(value=None):
    value = os.environ.get(ENV, "") if value is None else value
    if not value:
        configure()
        return
    p = [int(v) for v in value.split(",")]
    if len(p) not in (3, 6, 7):
        raise ValueError("%s = %r: size,origin_x,origin_z[,maps_x,maps_z,maps_size[,pda_size]]" % (ENV, value))
    configure(p[0], p[1:3], tuple(p[3:6]) if len(p) >= 6 else VANILLA_MAPS, p[6] if len(p) == 7 else VANILLA_PDA)


def is_vanilla():
    return env() == ""


def cells():
    """LOD 12 cells per world side."""
    return SIZE // CELL12


def patches(lod):
    """Patches per world side at a LOD (LOD 9 = 512 m)."""
    return SIZE // (512 << (lod - 9))


def cell_origin(cx, cz):
    """World (x, z) of the north-west corner (minimum X and Z) of LOD 12 cell (cx, cz)."""
    return OX + cx * CELL12, OZ + cz * CELL12


def patch_origin(px, pz, size):
    """World (x, z) of the corner of the patch (px, pz) whose side is `size` m (512 * 2^(lod - 9))."""
    return OX + px * size, OZ + pz * size


def patch_of(x, z, size):
    """The engine's index of the patch of side `size` holding world (x, z): floor((x - origin) / size)."""
    return int((x - OX) // size), int((z - OZ) // size)


def cell_of(x, z):
    return patch_of(x, z, CELL12)


def world_box():
    """(x0, z0, x1, z1) of the whole world."""
    return OX, OZ, OX + SIZE, OZ + SIZE


def maps_box():
    """(x0, z0, x1, z1) of the square the global maps, navmesh and PDA cover."""
    return MAPS_OX, MAPS_OZ, MAPS_OX + MAPS_SIZE, MAPS_OZ + MAPS_SIZE


def maps_index(v, res, axis=0):
    """Index of world coordinate v in a global map of `res` metres per texel (floor((v - maps origin) / res))."""
    return (v - (MAPS_OX if axis == 0 else MAPS_OZ)) / res


def clip_to_maps(x0, z0, w, d):
    """(x0, z0, w, d) of the part of a world box inside the maps square (empty -> w or d <= 0)."""
    bx0, bz0, bx1, bz1 = maps_box()
    nx0, nz0 = max(x0, bx0), max(z0, bz0)
    return nx0, nz0, min(x0 + w, bx1) - nx0, min(z0 + d, bz1) - nz0


from_env()
