#pragma once
#include <string>

namespace jc3mod::features::map_ui {

// PDA map control for the harness (no ini section; nothing changes until a harness `map` command). See docs/harness.md
// "PDA map".
void Install();

// Each only records the wish; the game thread (open) and the map's own update (the rest) apply it.
void Open();                                // comm link on its map screen
void Close();                               // comm link closed
void Goto(float x, float z, int zoom);      // center on world (x, z); zoom = snap point 0 (far) .. 6 (close), -1 = keep
void Zoom(int zoom);                        // zoom to a snap point around the current center
void Select(float x, float z);              // hover world (x, z) once: CCommMapUI::SelectProvinceRegion
void Waypoint(bool set);                    // set the user waypoint under the map centre (a click), or clear it

// JSON object: visible, center (world x/z), scale, snap point. For the harness `status` / `map` reply.
std::string Report();

// Game thread, once per CGameStateRun update (called from toggles::OnGameUpdate).
void OnGameUpdate();

}  // namespace jc3mod::features::map_ui
