#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace jc3mod::features::terrain_probe {

// Terrain draw diagnostic for the harness (no ini section): what CRenderBlockTerrainPatch::Draw is asked to draw, per LOD and pass, and
// a switch that skips LODs. Nothing changes until the first `terrainprobe` command, which swaps the class's Draw vtable slot.
constexpr uintptr_t kDrawVa = 0x14032e540;      // NGraphicsEngine::CRenderBlockTerrainPatch::Draw(this, RenderContext*)
constexpr uintptr_t kDrawSlotVa = 0x14235a758;  // its slot in the class's vftable (0x14235a668 + 0xf0)

// `terrainprobe`: JSON counters since the last read. `terrainprobe hide [LOD ...]`: skip these LODs' draws (no LOD = draw all again).
// `terrainprobe get`: the render block type's tessellation and culling settings. `terrainprobe set NAME VALUE`: change one, live.
std::string Handle(const std::vector<std::string>& args);

}  // namespace jc3mod::features::terrain_probe
