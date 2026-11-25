#pragma once

#include <string>

namespace jc3mod::features::world_size {

// WS probes P0-P4 (docs/research/WS_world_scale.md §5): a terrain world bigger than vanilla's 32,768 m. Boot-time: `[world_size]`
// is read once at start (default enabled=0, nothing installed); changes need a restart.
void Install();
std::string Status();

// The LOD 9 terrain collision table in use (SPhysicsStreamPatch*[n][n], row = z): the DLL's table while the feature is active with
// a table, otherwise the game's 64 x 64 table at 0x142eed260 (runtime address).
void** PhysicsTable(int* n);

// The terrain world in use: the square `size` metres from (origin_x, origin_z). Vanilla's while the feature is off.
struct Square {
    float origin_x = -16384.0f, origin_z = -16384.0f;
    int size = 32768;
};
Square WorldSquare();

// P2: navmesh tiles per side (64 = vanilla: id = z * 64 + x from -16384; with [world_size] navmesh the grid starts at the origin).
int NavTilesPerSide();

// P4: the PDA's world -> map-unit factor (vanilla 1/32 = 0x142308748; with pda_size the re-pointed operands' value).
float PdaWorldToMap();

}  // namespace jc3mod::features::world_size
