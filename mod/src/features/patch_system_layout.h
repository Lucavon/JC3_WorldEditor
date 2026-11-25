#pragma once
// The landscape's patch-system layouts as constants only, the one definition (review2 #5 + final DLL, build/reports/rl10-trees.md §8):
// CLandscapeManager, SPatchSystem, SPatchMap, SPatchHeader and the stream patch system / map / type, as hot_reload, world_reload,
// live_terrain, live_veg and world_size read them. Pure headers (world_size_math.h, built into ws_test / nav_test without the game)
// include this; game code includes patch_system.h, which adds the accessors.
// Final PDB layouts (tools/re/pdb_types.py JustCause3_final.pdb), checked against the retail code named. Each offset is written once,
// here; the comments name the field.
#include <cstddef>
#include <cstdint>

namespace jc3mod::patch_system {

// CLandscapeManager (one, behind a static pointer in .data: always readable; null while the landscape is not set up).
constexpr uintptr_t kLandscapeManager = 0x142f15648;  // CLandscapeManager*
constexpr size_t kLmStreamSystem = 0x58;    // SStreamPatchSystem, inline or a pointer there (found by its kSsSystem pointing at the patch system)
constexpr size_t kLmStreamMaps = 0x70,      // SStreamPatchMap*[kLmStreamMapCount] indexed by stream LOD
                 kLmStreamMapCount = 16;    //   (VegetationSystemSetupStreamPatches takes it as `maps[layer.m_StreamPatchLod]`)
constexpr size_t kLmPatchSystem = 0xf50;    // SPatchSystem* (TerrainPhysicsGetPatch). Every terrain, stream and vegetation patch map
                                            //   lives in that one system (every map's kMapSystem and the SVegetationSystem's patch system point at it)
constexpr size_t kLmVegSystem = 0xf58;      // SVegetationSystem*

// SPatchSystem.
constexpr size_t kPsMaps = 0x58, kMapSize = 0x150, kMapCount = 128;  // SPatchMap[128]
constexpr size_t kPsJobDone = 0xb950;       // job-done flag: PatchSystemUpdate 0x1410d4170 spins until it is != 0
constexpr size_t kFlaggedBegin = 0xbab0,    // std::vector<SPatchPosition> begin / end: the patches flagged for delete. Filled by
                 kFlaggedEnd = 0xbab8,      //   PatchSystemFlagPatchForDelete 0x1410d3d30, PatchSystemFlagPatchesForDelete 0x1410d3e10
                 kPatchPositionSize = 0x10; //   (VegetationSystemReloadAllPatches), PatchSystemReloadAllPatches 0x1410d3fa0; consumed by
                                            //   PatchSystemUpdate. All on the game thread.

// SPatchMap (kMapSize bytes).
constexpr size_t kMapSystem = 0x8,          // the patch system
                 kMapName = 0x10,           // name hash
                 kMapLod = 0x14,
                 kMapMinX = 0x18,           // min x / z, max x / z (floats)
                 kMapEntries = 0x28,        // entry grid: u16 header index per cell (0xffff none; PatchSystemUpdate's flag lookup)
                 kMapHeaders = 0x30,        // SPatchHeader[pool]
                 kMapTypeCtx = 0x48,        // type context
                 kMapConstMem = 0x58,       // constant memory; constants of slot i = mem + i * kMapConstSize (PatchUpdater 0x1410d5920)
                 kMapConstSize = 0x60,
                 kMapPool = 0x7a,           // u16 header count
                 kMapWidth = 0x7c, kMapPitch = 0x80,  // entry grid width / pitch
                 kMapDeps = 0x88,           // m_Dependency[8]
                 kMapDepCount = 0xc8,
                 kMapBfbc = 0x148;          // m_BFBC

// SPatchHeader (kHdrSize bytes).
constexpr size_t kHdrSize = 0x30,
                 kHdrDyn = 0x0,             // dynamic memory
                 kHdrDynSize = 0xc,
                 kHdrX = 0x10, kHdrZ = 0x12,  // i16
                 kHdrStatus = 0x14,         // 0x1 constructed, 0x2 destroying, 0x4 constructing, 0x20 inside world, 0x80 flagged for delete
                 kHdrDepRef = 0x16,         // dependency ref count
                 kHdrUser = 0x19,           // user state
                 kHdrLod = 0x1a,
                 kHdrVis = 0x1c,            // visibility bits
                 kHdrOccludee = 0x28;       // BFBC occludee

// SStreamPatchSystem: kSsMapCount SStreamPatchMap of kSsMapSize bytes (StreamPatchGetType 0x141e65390 reads exactly these).
constexpr size_t kSsSystem = 0x8, kSsMaps = 0x10, kSsMapSize = 0x660, kSsMapCount = 32;
// SStreamPatchMap: +0 system, the SPatchMap*, the SStreamPatchContext (inline).
constexpr size_t kSmPatchMap = 0x8, kSmContext = 0x10;
// SStreamPatchContext: SStreamPatchType[kMaxTypes] of kTypeSize bytes and their count.
constexpr size_t kCtxTypes = 0x28, kTypeSize = 0x60, kCtxTypeCount = 0x628, kMaxTypes = 16;
// SStreamPatchType: back pointer to its SStreamPatchMap, type hash, lod, flags, user-data array (m_PatchDataHeader, one pointer per
// sub-patch), sub-patches per header.
constexpr size_t kTypeMap = 0x0, kTypeHash = 0x10, kTypeLod = 0x38, kTypeFlags = 0x3c, kTypeUser = 0x50, kTypeSub = 0x58;

}  // namespace jc3mod::patch_system
