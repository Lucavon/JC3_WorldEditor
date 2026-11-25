#pragma once

#include <string>
#include <vector>

namespace jc3mod::features::spawn_probe {

// SP (docs/research/SP_spawns.md): `spawned [POOL] [near X Z R] [max N]` = read-only list of the objects the spawn system holds
// right now (every CSpawnSystem::SResourceDef's m_SpawnedObjects: parked cars of placement rules, people of context-action /
// character rules, traffic, animals ...), per object pool, RTTI class, def index, world position (vtable GetTransform) and the
// pool counters. Game thread (kPostSim), under the spawn system's despawn lock; no writes, no ini gate.
std::string Handle(const std::vector<std::string>& args);

}  // namespace jc3mod::features::spawn_probe
