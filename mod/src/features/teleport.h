#pragma once

namespace jc3mod::features::teleport {

// Teleport hotkeys ([teleport] in jc3mod.ini): each slot has a key and a fixed world position. Uses the
// engine's own CGameWorld::TeleportPlayer (fade, load screen while the destination streams in).
// See docs/teleport.md.
void Install();

// Harness requests (any thread): teleport to (x, y, z) facing `heading` (degrees, 0 = north) on the next game update.
// mode = Config::Teleport::Mode, or -1 = [teleport] mode. Works with [teleport] disabled.
void RequestTo(float x, float y, float z, float heading, int mode);
// Instant mode (TeleportPlayerInstant: no fade, no streaming wait) only within this horizontal distance of the player;
// farther hops, or any while there is no player, run as load mode.
constexpr float kInstantRangeM = 300.0f;
// Whether an instant hop to (x, z) stays instant; dist = horizontal distance from the player (INFINITY without one).
bool InstantInRange(float x, float z, float* dist);
// Snapshot for the harness (any thread, SEH-guarded): fast-travel request still pending, teleport in progress.
bool State(bool* fast_travel_pending, bool* teleporting);
// Player gravity: hold default * scale every frame (0 = float in place, 1 = normal); NaN = the game's own again.
void SetGravityScale(float scale);
float GravityScale();  // NaN when not held
bool PlayerGravity(float out[3]);  // the player's current gravity vector (any thread, SEH-guarded)

}  // namespace jc3mod::features::teleport
