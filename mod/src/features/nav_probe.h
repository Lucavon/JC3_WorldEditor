#pragma once

#include <string>
#include <utility>
#include <vector>

namespace jc3mod::features::nav_probe {

// Navmesh streaming diagnostic for the harness (no ini section). Install redirects NavMeshReadHandler -> CreateResource and
// UpdateTileSelection -> DestroyMesh (`navtrace`), RunAIThread2_Proxy -> CAiPathfinder2::DoWork (learns the streamer; `navreload`
// works there) and adds a fault logger for removeOwnedFaces. Nothing changes until `navreload` is used.
// See docs/navmesh.md "Tile-line crossing".
void Install();

// JSON array: one entry per loaded tile slot (tile index -> "x_z", uid, face/edge counts, boundary edges, and per
// streaming set: opposite uid, mesh/graph connection counts). "[]" before the first tile was loaded.
std::string Report();

// Navmesh cutter state per loaded slot (`navcut`): see the comment at the definition.
std::string CutReport();

// `navtrace on|off`: log every tile unload / load (thread, section, face counts, cutter table vs instance) to jc3mod.log.
void SetTrace(bool on);

// LT-6R: reload loaded tiles from their files (`navreload X Z [X Z ...]`). JSON: per tile {x, z, slot, queued | why}. The tiles are
// queued; AI thread 2, right before the tile selection (CAiPathfinder2::DoWork), unloads one of them while the streamer is quiet (no
// read requested, running or queued) with the engine's own steps (DestroyMesh, swap the slot with the last, one fewer, force the
// selection pass), and the pass loads it again from its file (a new ai/tiles file is read); the next tile once the streamer is quiet
// again. The old instance is out of the world before any read of the tile exists, which the earlier retag of the slot's tile index
// did not guarantee (crashes 2026-10-28 and N1 2026-11-07: nav_probe_math.h, build/reports/rl-n1-navcrash.md).
std::string Reload(const std::vector<std::pair<int, int>>& tiles);

// Tiles of `navreload` not finished yet (queued + the one whose reload has not settled); `navreload status` answers it.
int Pending();

}  // namespace jc3mod::features::nav_probe
