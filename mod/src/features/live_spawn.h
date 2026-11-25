#pragma once

#include <string>
#include <vector>

namespace jc3mod::features::live_spawn {

// LS (docs/live-spawn.md): the editor's instant placement. A placed prop's model is written as a spawnable entity (.ee,
// tools/editor/live_ee.py) into one of the slots that the data mod jc3mod_live registers (pool jc3mod_live, definitions
// jc3mod_live_NNNN -> editor/entities/jc3mod_live/slot_NNNN.ee; tools/editor/live_spawn_data.py) and spawned here through the
// engine's own queued CSpawnSystem::Spawn (docs/spawn-system.md §4). A slot = one model per game process (the spawn system keeps the
// first loaded copy of a definition); every placement of that model is one more instance of it. Instances share objectid48s and
// differ in the user-data word of the full map key (oid_raw), which `obj move` / `obj get` / `sel set` take as a 16-digit id.
//
//   lspawn alloc               {"ok","slot","slots"}: the next unused slot of this process (error when all are used: restart)
//   lspawn at SLOT M0..M15     {"ok","req"}: queue one instance of SLOT at the world matrix (row major, row 3 = position); its
//                              objects come as the event {"ev":"lspawn","req","slot","ok","objects":[{"oid","oid_raw","ud","cls"}]}
//                              (or "error", e.g. the definition never loaded: no jc3mod_live data installed, or no slot file)
//   lspawn rm REQ [REQ ...]    despawn those instances (CSpawnSystem::Despawn, forced)
//   lspawn list                {"ok","next_slot","spawns":[{"req","slot","state","objects":[{"oid","oid_raw","ud","cls","alive"}]}]}
// Any thread (the channel's); the spawn-system work runs in OnSpawnUpdate.
std::string Handle(const std::vector<std::string>& args);

// Game thread: npc_spawn's CSpawnSystem::StartUpdate hook calls this once a frame (queued spawns / despawns, ids of new objects).
void OnSpawnUpdate(void* spawn_system);

}  // namespace jc3mod::features::live_spawn
