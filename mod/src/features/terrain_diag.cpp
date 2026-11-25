// Feature "terrain_diag": switches for testing what the terrain material shader (ps_volumetricterrain4) does.
//
// fixed_projection: the shader keys its blend candidates by (material, projection slot) and projects the material
// textures with ProjectionMatricesPacked[slot]. The slot comes from the ProjectionSlots table, which CalcProjections
// (0x1410fb860) fills once, in TerrainSystemCreate: per quantised normal direction and projection type, list offset +
// FindBestProjection (0x1410fb6a0, the nearest direction of that type's list). FindBestProjection has no other caller.
// Patching it to `return 0` gives every material one projection (the first direction of its type's list), whatever
// the normal: no slot changes between texels, so anything slot-dependent disappears (and steep ground stretches).
#include "features/terrain_diag.h"

#include <cstdint>

#include "code_patch.h"
#include "config.h"
#include "log.h"

namespace jc3mod::features::terrain_diag {
namespace {

constexpr uintptr_t kFindBestProjection = 0x1410fb6a0;  // int FindBestProjection(const SProjections*, const float*)
constexpr uint8_t kPrologue[3] = {0x40, 0x53, 0x48};     // push rbx; sub rsp, 0x10
constexpr uint8_t kReturnZero[3] = {0x31, 0xC0, 0xC3};   // xor eax, eax; ret

}  // namespace

void Install() {
    const auto& c = config::Get().terrain_diag;
    if (!c.fixed_projection) {
        LOG("terrain_diag: off");
        return;
    }
    if (!ExeIsKnownBuild()) {
        LOG("terrain_diag: unknown exe build, not installed");
        return;
    }
    if (PatchBytes(kFindBestProjection, kPrologue, kReturnZero, sizeof kReturnZero))
        LOG("terrain_diag: fixed_projection on (FindBestProjection returns 0: one projection per material)");
}

}  // namespace jc3mod::features::terrain_diag
