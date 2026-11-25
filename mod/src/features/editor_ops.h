#pragma once

#include <string>
#include <vector>

namespace jc3mod::features::editor_ops {

// L1b editor-side game operations (docs/research/L1_live_link.md §5c), called by harness::Dispatch.

// `ground X Z [X Z ...]`: terrain height at each point. Runs on the game thread right after the physics step: a
// CPhysicsSystem::CastRayTerrain ray straight down from 4600 m (the terrain collision streams in around the player, so
// far from him there may be no hit: then the coarse global heightfield value is returned, "src":"ghf"). Reply
// {"ok":true,"points":[{"x","z","y","src":"ray"|"ghf","ghf"}]}. Any channel thread.
std::string Ground(const std::vector<float>& xz);

// LD-a: the same ray for one point, called ON the game thread inside a game hook (post-sim); no job queue. True with *y set; *from_ray
// false = no terrain collision there yet, *y is the coarse global heightfield value. False when neither is available.
bool GroundNow(float x, float z, float* y, bool* from_ray);

// The terrain-only ray GroundNow casts, along any direction: from `origin` along the unit vector `dir`, up to `max_len` m. Game thread
// (post-sim), no job queue, SEH-guarded. True + *dist (metres along the ray to the terrain hit) on a hit; false on no hit / no physics
// system / a fault. RL-6 uses it for the terrain under the LD cursor while a road point is dragged.
bool TerrainRayNow(const float origin[3], const float dir[3], float max_len, float* dist);

// `editor on|off|status`: editor mode = gravity off + player invisible + god mode; `off` restores the values from before
// `on`. Idempotent. Any thread. Reply {"ok":true,"editor":bool}.
std::string EditorMode(const std::string& arg);
bool EditorModeOn();

}  // namespace jc3mod::features::editor_ops
