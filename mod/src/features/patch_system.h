#pragma once
// The landscape's one SPatchSystem and its flagged-for-delete list: what hot_reload (F9), world_reload (`vegx 4`), live_veg (`veg set`)
// and live_terrain read, in one place (review2 #5, build/reports/rl-review2.md). The layout (addresses, offsets, the retail functions)
// is patch_system_layout.h; this header adds the in-game accessors (code_patch.h ExeAddress).
#include <cstddef>
#include <cstdint>

#include "code_patch.h"
#include "features/patch_system_layout.h"

namespace jc3mod::patch_system {

// The CLandscapeManager, null while the landscape is not set up (front end, loading).
inline uint8_t* LandscapeManager() { return *reinterpret_cast<uint8_t* const*>(ExeAddress(kLandscapeManager)); }

// The landscape's patch system, null without a landscape.
inline uint8_t* PatchSystem() {
    uint8_t* lm = LandscapeManager();
    return lm ? *reinterpret_cast<uint8_t* const*>(lm + kLmPatchSystem) : nullptr;
}

// Entries in the flagged-for-delete list of `patch_system` now (0 for null). Game thread (the list's only writers and reader run there).
inline size_t FlaggedCount(const void* patch_system) {
    if (!patch_system) return 0;
    auto base = static_cast<const uint8_t*>(patch_system);
    const uint8_t* begin = *reinterpret_cast<const uint8_t* const*>(base + kFlaggedBegin);
    const uint8_t* end = *reinterpret_cast<const uint8_t* const*>(base + kFlaggedEnd);
    return begin && end >= begin ? static_cast<size_t>(end - begin) / kPatchPositionSize : 0;
}

}  // namespace jc3mod::patch_system
