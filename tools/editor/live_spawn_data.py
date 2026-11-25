"""Live spawn data (LS, docs/live-spawn.md): the mod `jc3mod_live` that lets the editor spawn a placed prop in the running game at once.

The spawn system's pools and definitions load once at the first world start (docs/spawn-system.md §2-§3), so the slots the editor
spawns through must exist from the start: this writes

  <mods>/jc3mod_live/settings/spawn_budget_pools.bin   vanilla's 13 pools + pool `jc3mod_live` (high limits, no rank cull)
  <mods>/jc3mod_live/settings/spawn_jc3mod_live_defs.bin   SLOTS definitions: entity editor/entities/jc3mod_live/slot_NNNN.ee,
                                                         tag + unique name jc3mod_live_NNNN (the tag `lspawn at` spawns)
  <mods>/jc3mod_live/mod.json

The slot files themselves are written while the editor runs (tools/editor/live_ee.py, one per placed entity) straight into the
dropzone folder editor/entities/jc3mod_live/ (unmanaged by the merger: they are previews, the next build makes the entity real).
A definition whose .ee does not exist yet costs nothing: definitions load only when a spawn asks for them.

Usage (from workspace/):  python tools/editor/live_spawn_data.py [--mods ..\\special-mods] [--slots 1024]
Install: add `jc3mod_live` to the merger profile (editor) and install it with the game closed; it is read at the next game start.
"""
import argparse
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import rtpc  # noqa: E402
from asset_catalog import hashlittle  # noqa: E402

MOD = "jc3mod_live"
POOL = "jc3mod_live"
DEFS = "settings/spawn_jc3mod_live_defs.bin"
POOLS = "settings/spawn_budget_pools.bin"
FOLDER = "editor/entities/jc3mod_live/"
SLOTS = 1024
VANILLA_POOLS = os.path.join(WS, "extracted", "spawn_defs", "settings", "spawn_budget_pools.bin")

# pool record fields (spawn_budget_pools.bin, docs/spawn-system.md §2; names from the record layout where known)
F_DEF_LIMIT = 0x3E1B4BCD       # m_SpawnDefLimit: definitions loaded at once
F_INSTANCE_LIMIT = 0x89D007B0  # m_InstanceLimit (the runtime setter allows 1..999)
F_RANK_DESPAWN = 0x7295DAEE    # rank_despawn: above it the worker culls an object (distance x scales)
F_DEFS_FILE = 0x9A972F56       # the pool's definitions file
F_DESC = 0xF71C2A21
F_ENTITY, F_TAGS, F_DEBUG = 0x399ED0ED, 0x54697E8F, 0x16AFB02F
PROPS_POOL = 0x4C803F66        # hashlittle("props"): our pool copies its other fields


def H(s):
    return hashlittle(s.encode())


def i32(v):
    return struct.pack("<i", v)


def s(v):
    return v.encode()


def slot_name(i):
    return "jc3mod_live_%04d" % i


def slot_path(i):
    return FOLDER + "slot_%04d.ee" % i


def pools_file(vanilla):
    """Vanilla pools + ours (a copy of `props` with high limits); refuses a vanilla file that already has it."""
    root = rtpc.parse(vanilla)
    lst = root.children[0].children[0]
    if any(n.name == H(POOL) for n in lst.children):
        raise SystemExit("%s already has pool %s" % (POOLS, POOL))
    props = next(n for n in lst.children if n.name == PROPS_POOL)
    ours = rtpc.Node(H(POOL), [(h, t, v) for h, t, v in props.props], [])
    ours.set(F_DEF_LIMIT, i32(SLOTS))
    ours.set(F_INSTANCE_LIMIT, i32(999))
    ours.set(F_RANK_DESPAWN, i32(2000000000))
    ours.set(F_DEFS_FILE, s(DEFS))
    ours.set(F_DESC, s("Editor live spawns (jc3mod_live)"))
    lst.children.append(ours)
    lst.children.sort(key=lambda n: n.name)    # vanilla keeps the records sorted by id
    return rtpc.build(root)


def defs_file(n):
    entries = [rtpc.Node(H(slot_name(i)), [(F_DEBUG, 3, s("editor_live")), (F_ENTITY, 3, s(slot_path(i))),
                                            (F_TAGS, 3, s(slot_name(i))), (F_DESC, 3, s(slot_name(i)))], [])
               for i in range(n)]
    entries.sort(key=lambda e: e.name)
    # the vanilla layout: root AA7D522A > 83647B76 > 0B621FB6 > one node per definition
    return rtpc.build(rtpc.Node(0xAA7D522A, [], [rtpc.Node(0x83647B76, [], [rtpc.Node(0x0B621FB6, [], entries)])]))


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mods", default=os.path.normpath(os.path.join(WS, "..", "special-mods")))
    ap.add_argument("--slots", type=int, default=SLOTS)
    ap.add_argument("--vanilla", default=VANILLA_POOLS)
    a = ap.parse_args(argv)
    d = os.path.join(a.mods, MOD)
    os.makedirs(os.path.join(d, "settings"), exist_ok=True)
    with open(a.vanilla, "rb") as f:
        pools = pools_file(f.read())
    with open(os.path.join(d, *POOLS.split("/")), "wb") as f:
        f.write(pools)
    with open(os.path.join(d, *DEFS.split("/")), "wb") as f:
        f.write(defs_file(a.slots))
    with open(os.path.join(d, "mod.json"), "w", encoding="utf-8") as f:
        json.dump({"name": MOD, "version": "1", "author": "JC3 map editor",
                   "description": "Spawn pool + %d slot definitions for the editor's live spawn (tools/editor/live_spawn_data.py)"
                   % a.slots}, f, indent=1)
    print("%s: pool %s (%08X) + %d slots -> %s" % (MOD, POOL, H(POOL), a.slots, d))


if __name__ == "__main__":
    main(sys.argv[1:])
