"""W0a: targeted edits of ..\\jc3mod.ini's [world_size] section (nothing else is touched).

  python -E -P tools/editor/ini_world.py europe     the proven key set (DLL 1ea09451, build/reports/ws-dll-followups.md section 7): enabled=1, size=65536,
                                                 origin -27648 / -39936, table=128, mask_shaders / compute_shaders / tile_mask_shaders=1, ocean=1 with
                                                 ocean_mask_x=5120 / ocean_mask_z=-26624, global_height=1, horizon=1, edge=1, navmesh=1, pda_size=81920, pda_free_pan=1
  python -E -P tools/editor/ini_world.py off        every key of the europe set back to the value the section had before (enabled=0, origins -16384, ...)
  python -E -P tools/editor/ini_world.py show

Prints the section before and after and the sha1 of the whole file. The DLL reads [world_size] once at start: stop the game first.
"""
import hashlib
import os
import sys

INI = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "jc3mod.ini"))
VANILLA_SIZE, VANILLA_ORIGIN = 32768, (-16384, -16384)


def is_vanilla_world(world):
    """True for a project.json `world` (or None) that is vanilla's 32,768 m square: no [world_size] keys needed."""
    w = world or {}
    return int(w.get("size", VANILLA_SIZE)) == VANILLA_SIZE and tuple(int(v) for v in w.get("origin", VANILLA_ORIGIN)) == VANILLA_ORIGIN


def world_keys(world, ocean_mask):
    """The [world_size] keys a bigger world needs, from the project's `world` ({size, origin, pda_size, maps}) and the cull window its
    maps step chose (`ocean_mask` = (x, z), the build's work/maps/state/world_maps.json). The rule behind the europe set proven in-game:
    every probe on (navmesh, ocean, global height, horizon read the whole-world maps), tile and mask shaders on, the collision table the
    smallest power of two covering the world, the PDA the project's size with free panning, death at the world's own edge."""
    size, (ox, oz) = int(world["size"]), (int(v) for v in world["origin"])
    maps = world.get("maps")
    if maps and [int(v) for v in maps] != [ox, oz, size]:
        raise ValueError("the maps box %s is not the world (%d, %d, %d): the DLL keys cannot say that" % (maps, ox, oz, size))
    if size % 4096 or size > 131072 or ox % 512 or oz % 512:
        raise ValueError("world size %d / origin (%d, %d) is not one the DLL takes (size a multiple of 4096 up to 131072, "
                         "origin on the 512 m grid)" % (size, ox, oz))
    table = 64
    while table * 512 < size:
        table *= 2
    pda = int(world.get("pda_size") or size)
    return {"enabled": "1", "size": str(size), "origin_x": str(ox), "origin_z": str(oz), "table": str(table), "mask_shaders": "1",
            "compute_shaders": "1", "tile_mask_shaders": "1", "navmesh": "1", "ocean": "1", "ocean_mask_x": "%d" % ocean_mask[0],
            "ocean_mask_z": "%d" % ocean_mask[1], "global_height": "1", "horizon": "1", "pda_size": str(pda), "pda_free_pan": "1",
            "edge": "1", "missing_patches": "0"}


SETS = {
    # The set proven in-game by ws-p2p4 (build/reports/ws-dll-followups.md section 7, DLL 1ea09451): compute_shaders=1 (the 5 compute shaders
    # with the vanilla origin; default 1) and tile_mask_shaders=1 (0 flooded low land), ocean / global_height / horizon read the WHOLE-world maps
    # of the profile (ocean mask window 5120 / -26624 = worldlayout's cull window); the old-square maps must not be used with this set.
    # navmesh=1 (the world-size navmesh bake) and pda_size=81920 (the PDA limiter, WS_world_scale.md 2b) passed their own checks on 2026-11-01 (b2c-navmesh.md, b2b-pda.md).
    # edge=1: no death past |x| / |z| 32,268; pda_free_pan=1: the PDA pans past the old square. test_pkg checks it against the literal set.
    "europe": world_keys({"size": 65536, "origin": [-27648, -39936], "pda_size": 81920}, (5120, -26624)),
    # off: every key of "europe" back to what the section held before (compute_shaders had no line: its default is 1)
    "off": {"enabled": "0", "size": "65536", "origin_x": "-16384", "origin_z": "-16384", "table": "128", "mask_shaders": "1",
            "compute_shaders": "1", "tile_mask_shaders": "0", "navmesh": "0", "ocean": "0", "ocean_mask_x": "-16384", "ocean_mask_z": "-16384",
            "global_height": "0", "horizon": "0", "pda_size": "0", "pda_free_pan": "0", "edge": "0", "missing_patches": "0"},
}


sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "setup")))
import inifile  # noqa: E402  (the one jc3mod.ini editor of the Python tools)


def keys(text):
    """The [world_size] keys as one line."""
    return " ".join(l for l in inifile.section_block(text, "world_size")[1:] if "=" in l and not l.startswith(";"))


def main(argv):
    mode = argv[0] if argv else "show"
    with open(INI, "rb") as f:
        text, codec = inifile.decode(f.read())
    if not inifile.has_section(text, "world_size"):
        sys.exit("no [world_size] section in %s" % INI)
    print("before:", keys(text))
    if mode in SETS:
        for k, v in SETS[mode].items():
            text = inifile.set_value(text, "world_size", k, v, where="end")
        with open(INI, "wb") as f:
            f.write(text.encode(codec))
        print("after: ", keys(text))
    with open(INI, "rb") as f:
        print("jc3mod.ini sha1", hashlib.sha1(f.read()).hexdigest())


if __name__ == "__main__":
    main(sys.argv[1:])
