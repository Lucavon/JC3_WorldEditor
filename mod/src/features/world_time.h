#pragma once

namespace jc3mod::features::world_time {

// Time-of-day control for the harness (no ini section; nothing changes until a harness `time` command). See
// docs/harness.md "Time of day".
void Install();

// Sets the clock to `hours` (0..24) on the next game update. hold = keep it there every frame (the clock stops);
// otherwise the clock runs on from it.
void Set(float hours, bool hold);
// Stops holding: the game's clock runs again from wherever it is.
void Release();

// Current time of day (hours), the clock speed multiplier and whether we hold it. False before the world exists.
bool Current(float* hours, float* speed, bool* held, float* held_hours);

}  // namespace jc3mod::features::world_time
