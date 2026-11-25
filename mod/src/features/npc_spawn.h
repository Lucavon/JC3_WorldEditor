#pragma once

#include <cstdint>
#include <string>

namespace jc3mod::features::npc_spawn {

// NPC spawn hotkeys ([npc_spawn] in jc3mod.ini): each slot has a key and a spawn-tag expression; the NPC is
// created in front of the player by the engine's own CSpawnSystem::Spawn. See docs/npc-spawn.md.
void Install();

// Harness request (any thread): spawn slot 0..3 on the next spawn-system update. False if the slot has no tags.
bool RequestSpawn(int slot);

// DV (harness / editor `spawn at X Y Z HEADING TAGS`, any thread): spawn a tag expression at a world matrix (row major,
// translation 12..14; spawn_math::HeadingMatrix) on the next spawn-system update, with the debug-spawn flags (no player
// distance / visibility / physics checks). Returns the request id (> 0; `npcs` reports its objects as "req": id), 0 = queue full.
int RequestSpawnAt(const char* tags, const float* matrix16);

// Harness "npcs": JSON array of the objects spawned so far ({id, slot, alive, class, pos} for characters; weak
// references, so despawned NPCs show alive false). ForgetAll empties the list.
std::string Report();
void ForgetAll();

// FPV: tracked object `id` (the `npcs` id): its CGameObject* (as the spawn callback handed it out) and its boost count block (use count
// at +8; our weak reference keeps the block alive). False for an unknown id. TrackedCount() = how many are tracked. Any thread; whether the
// object is alive is only stable on the game thread.
bool Tracked(int id, uintptr_t* go, uintptr_t* count_block);
int TrackedCount();

}  // namespace jc3mod::features::npc_spawn
