#pragma once

namespace jc3mod::features::terrain_diag {

// [terrain_diag] in jc3mod.ini: diagnostics for the terrain material shader. Read once at startup (the patched code
// runs once, when the terrain system is created). See docs/terrain.md "Soft borders: squares".
void Install();

}  // namespace jc3mod::features::terrain_diag
