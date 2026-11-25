#pragma once

namespace jc3mod::features::horizon {

// Diagnostic ([horizon] in jc3mod.ini): logs the terrain sun-shadow ("horizon map") state of CShadowManager and
// cycles its strength (m_HorizonScale) with a hotkey, to check in-game whether terrain shadows come from the
// baked horizon maps. See docs/world-data.md "Terrain sun shadow".
void Install();

}  // namespace jc3mod::features::horizon
