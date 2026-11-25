#pragma once

#include <string>
#include <vector>

#include "features/fpv_state.h"

namespace jc3mod::features::fpv {

// FPV drones (docs/research/FPV_drones.md §6, stages FPV-1..5): fly a Sky Fortress drone (CUnmanedQuadcopterDrone) spawned with
// `spawn at ... v2900_drone_eden_gruntdrone`. Harness / editor_link command `fpv ...` (grammar: fpv_math.h, rows in docs/harness.md).
// Gate: [fpv] enabled=1 in jc3mod.ini, read per command (default 0: every subcommand but `fpv status` / `fpv help` refuses).
//   FPV-1: `fpv probe [TARGET]` = read-only dump of the drone (class, matrix, velocity, avatar, seat, AI stamp, steering block, weapons,
//          health, the pre-sim gate bytes), post-sim game-thread job.
// Any thread except the game threads (jobs wait for the game thread).
std::string Handle(const std::vector<std::string>& a);

// Startup (feature table, DllMain time): with [fpv] enabled=1, the AI fire-pattern call redirect (its trampoline needs memory within
// 2 GB of the exe, gone later in the session). Everything else installs on the first `fpv` command.
void Install();

// HUD feed (FPV-6, fpv_hud): the current State; false while no drone is flown (out->active false). Any thread, plain copy.
bool HudState(State* out);

}  // namespace jc3mod::features::fpv
