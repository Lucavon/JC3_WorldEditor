#pragma once
// FPV-6: the FPV drone HUD (docs/research/FPV_drones.md §5). A present-hook overlay (coords.cpp calls DrawOverlay) drawn from the
// read-only drone state of features/fpv_state.h, with the game HUD hidden while it is active. Gate: `[fpv] hud=1` in jc3mod.ini
// (default 0). `fpv hud demo on` animates a fake flight so the HUD can be checked without a drone.
#include <string>
#include <vector>

#include "features/fpv_hud_draw.h"
#include "features/fpv_state.h"

namespace jc3mod::features::fpv_hud {

// The drone side (fpv-core) registers a callback that fills the current State (false / !active = no FPV). It is called from the
// render thread (every frame, while [fpv] hud=1) and from the game thread (HudHidden), so it must be cheap and thread-safe, e.g.
// copy a snapshot published once per game frame. nullptr removes it.
using Provider = bool (*)(fpv::State* out);
void SetProvider(Provider fn);

// True while the HUD is shown (hud=1 and a demo or an active drone state): fkeys' HUD option hook ORs this in so the game HUD is off.
bool HudHidden();

// Present hook (render thread): draws through `canvas` (w / h / tri / text filled in by the caller) when there is something to show.
// Returns false when nothing was drawn.
bool DrawOverlay(const ::jc3mod::fpv_hud::Canvas& canvas);

// Harness: `fpv hud ...` (a[0] == "fpv", a[1] == "hud"). One JSON line. Any channel thread.
bool Handles(const std::vector<std::string>& a);
std::string Handle(const std::vector<std::string>& a);

}  // namespace jc3mod::features::fpv_hud
