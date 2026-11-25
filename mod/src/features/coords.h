#pragma once

namespace jc3mod::features::coords {

// On-screen player coordinates ([coords] in jc3mod.ini): world X/Y/Z, height above sea level and the
// terrain patch names under the player, drawn with the engine's debug primitive renderer. A hotkey
// toggles it. See docs/debug-overlay.md.
void Install();

// Player world position (any thread, SEH-guarded); false while there is no player.
bool PlayerPosition(float out[3]);
void SetVisible(bool visible);
// One line of text centred near the top for `seconds`, drawn even while the overlay is hidden (any thread; used by fkeys).
void ShowMessage(const char* text, float seconds);

}  // namespace jc3mod::features::coords
