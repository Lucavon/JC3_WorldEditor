// Pure pieces of feature "world_size" (WS probes P0 / P1, docs/research/WS_world_scale.md §5), shared with tests/ws_test.cpp:
// the [world_size] layout check, the instruction bytes the feature writes, and the two LOD 9 collision table readers re-implemented
// for an n x n table (TerrainPhysicsGetPatch 0x140330b40, GetPhysicsStreamPatches 0x140330be0; decompiles ghidra-projects/out/ws_a.c,
// ws_b.c). The readers call the game's own PatchSystemFromWorld, so only the table size differs from vanilla.
#pragma once

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <string>

#include "features/patch_system_layout.h"  // constants only: this header stays free of game code (ws_test / nav_test)

namespace jc3mod::world_size_math {

constexpr int kLod9 = 512, kLod12 = 4096;
constexpr int kPhysicsLod = 9;          // literal in both readers and in LandscapeManagerCreate's physics stream type
constexpr int kVanillaTable = 64;       // 0x142eed260: SPhysicsStreamPatch*[64][64], row = z
constexpr int kMaxSize = 131072;        // option A3; patch indices stay far below the int16 file-name limit

// [world_size] keys. Defaults = layout A1: 65,536 m, vanilla's origin kept, so vanilla data stays valid in the old square.
// The P2-P4 keys (navmesh ... edge) default off; each is a no-op at vanilla's size and origin (32768, -16384).
struct Layout {
    int size = 65536;                                  // SWorldSettings.m_WorldSize X and Z (metres)
    float origin_x = -16384.0f, origin_z = -16384.0f;  // SPatchSystemDesc.m_OriginX / m_OriginZ
    int table = 128;                                   // side of the LOD 9 collision table; 0 = keep the game's 64 x 64 (P0 probe)
    bool mask_shaders = true;                          // re-map the terrain hull shaders' visibility mask (world_size_shader.h)
    bool tile_mask_shaders = false;                    // ... and the 16 terrain LOD-blend vertex shaders' TileMask (same mapping)
    bool compute_shaders = true;                       // the 5 terrain compute shaders' patch origin (world_size_shader.h)
    float tess_edge = 0.0f;                            // m_TessellationFactorEdge; 0 = as shipped (20). Stop-gap for adaptive meshes' T-junction cracks
    bool navmesh = false;          // P2: navmesh tiles over the whole world (id = Z * size / 512 + X, from the origin)
    bool ocean = false;            // P3: ocean maps (CPU scalers, water shaders, reflection plane) over the whole world
    float ocean_mask_x = -16384.0f, ocean_mask_z = -16384.0f;  // ... and the cull mask's 32,768 m window (64 m cells) from here
    bool global_height = false;    // P3: the 512 x 512 global heightfield over the whole world
    bool horizon = false;          // P3: the horizon maps (terrain sun shadows) over the whole world, in ~140 shaders
    int pda_size = 0;              // P4: side (m) of the PDA map image, centred on world 0 (0 = vanilla 32768)
    bool pda_free_pan = false;     // P4 cheap route: no pan clamp (the view may leave the map image)
    bool edge = false;             // P4: world edge at the world's own extent + vanilla's margin (instead of |x|, |z| > 32268)
    bool missing_patches = false;  // a patch file that does not exist is answered without a streamer request (world_size_patch.h)
};

inline bool PowerOfTwo(int n) { return n > 0 && !(n & (n - 1)); }

inline int Log2(int n) {
    int s = 0;
    while ((1 << s) < n) ++s;
    return s;
}

// Empty = usable. A table must cover every LOD 9 patch of the world: the stream maps' extent [0, size) keeps loaded patch indices
// in [0, size / 512), and the handler stores without a bounds check.
inline std::string Check(const Layout& l) {
    if (l.size <= 0 || l.size % kLod12) return "size must be a positive multiple of 4096";
    if (l.size > kMaxSize) return "size above 131072 is not supported";
    if (!std::isfinite(l.origin_x) || !std::isfinite(l.origin_z) || std::fabs(l.origin_x) > kMaxSize ||
        std::fabs(l.origin_z) > kMaxSize)
        return "origin_x / origin_z out of range";
    if (l.navmesh && (std::fmod(l.origin_x, 512.0f) != 0.0f || std::fmod(l.origin_z, 512.0f) != 0.0f))
        return "navmesh needs origin_x / origin_z on the 512 m tile grid";
    if (!std::isfinite(l.ocean_mask_x) || !std::isfinite(l.ocean_mask_z) || std::fabs(l.ocean_mask_x) > kMaxSize ||
        std::fabs(l.ocean_mask_z) > kMaxSize)
        return "ocean_mask_x / ocean_mask_z out of range";
    if (!std::isfinite(l.tess_edge) || l.tess_edge < 0.0f || l.tess_edge > 1000.0f) return "tess_edge must be 0 ... 1000";
    if (l.pda_size && (l.pda_size < 32768 || l.pda_size > 2 * kMaxSize || l.pda_size % kLod12))
        return "pda_size must be 0 or a multiple of 4096 in 32768 ... 262144";
    if (l.table == 0) return {};
    if (!PowerOfTwo(l.table) || l.table < kVanillaTable) return "table must be 0 or a power of two >= 64";
    if (static_cast<long long>(l.table) * kLod9 < l.size) return "table too small: table * 512 must be >= size";
    return {};
}

// --- P2-P4: the values world_size puts where vanilla has its 32 km constants (all equal vanilla's at 32768 / -16384) --------

constexpr float kVanillaHalf = 16384.0f;

// Largest |coordinate| of the world square: the half-side of the smallest square centred on world 0 that holds it (vanilla 16384).
inline float Extent(const Layout& l) {
    const float s = static_cast<float>(l.size);
    return std::fmax(std::fmax(std::fabs(l.origin_x), std::fabs(l.origin_x + s)),
                     std::fmax(std::fabs(l.origin_z), std::fabs(l.origin_z + s)));
}

// Ocean scalers: texel = (x * scale_x + offset_x) * 1023, (z * scale_z + offset_z) * 1023 (z north-up), the whole world on the
// 1,024² maps. Vanilla: 1/32768, 0.5, -1/32768, 0.5.
struct OceanMap {
    float scale_x, offset_x, scale_z, offset_z;
};
inline OceanMap Ocean(const Layout& l) {
    const double s = l.size;
    return {static_cast<float>(1.0 / s), static_cast<float>(-l.origin_x / s), static_cast<float>(-1.0 / s),
            static_cast<float>(1.0 + l.origin_z / s)};
}

// Cull mask: cell = (x / 16384 + offset_x) * 256, row = 511 - (z / 16384 + offset_z) * 256 (64 m cells kept; vanilla 1.0, 1.0).
inline void CullOffsets(const Layout& l, float* ox, float* oz) {
    *ox = static_cast<float>(-l.ocean_mask_x / 16384.0), *oz = static_cast<float>(-l.ocean_mask_z / 16384.0);
}

// Reflection plane scale: vanilla 32768 for a world reaching 16384 from 0; scaled to the world's extent (centred on 0, as vanilla).
inline float ReflectionScale(const Layout& l) { return 32768.0f * (Extent(l) / kVanillaHalf); }

// Global heightfield: cell = (p - origin) * scale on 512 x 512 cells (vanilla -16384, 1/64).
inline float GlobalScale(const Layout& l) { return static_cast<float>(512.0 / l.size); }

// PDA: k = pda_size / 32768. world -> map x 1/(32k), UI -> world x 16384k, radius -> zoom x 1/(16384k); max zoom 12k; snap points
// v^(ln 12k / ln 12) (1 stays 1, 12 becomes 12k, the steps in between keep their ratio on a log scale).
struct Pda {
    float world_to_map, half_world, inv_half_world, max_zoom;
    float snaps[7];
};
constexpr float kVanillaSnaps[7] = {1.0f, 1.65f, 2.2f, 4.0f, 6.5f, 9.5f, 12.0f};
inline Pda PdaScale(int pda_size) {
    const double k = (pda_size ? pda_size : 32768) / 32768.0;
    Pda p{static_cast<float>(1.0 / (32.0 * k)), static_cast<float>(16384.0 * k), static_cast<float>(1.0 / (16384.0 * k)),
          static_cast<float>(12.0 * k), {}};
    const double e = std::log(12.0 * k) / std::log(12.0);
    for (int i = 0; i < 7; ++i) p.snaps[i] = k == 1.0 ? kVanillaSnaps[i] : static_cast<float>(std::pow(kVanillaSnaps[i], e));
    return p;
}

// World edge: vanilla kills past max(|x|, |z|) > 32268 and warns from 30268 for a world reaching 16384: the same margins past the
// world's extent (symmetric about world 0 like vanilla's test).
inline float EdgeKill(const Layout& l) { return 32268.0f + (Extent(l) - kVanillaHalf); }
inline float EdgeWarn(const Layout& l) { return 30268.0f + (Extent(l) - kVanillaHalf); }

// Navmesh tile grid (P2): tile X_Z covers [origin_x + 512 X, + 512) x [origin_z + 512 Z, + 512), X, Z in [0, n); id = Z * n + X.
// Vanilla: n = 64, origin -16384 (MapMinF), file "ai/tiles/%d_%d.navmeshc" with X, Z.
struct NavGrid {
    int n = 64;
    float origin_x = -16384.0f, origin_z = -16384.0f;
};
inline NavGrid Nav(const Layout& l) { return {l.size / kLod9, l.origin_x, l.origin_z}; }

// The same packing for the DLL's own tile names (nav_probe, navreload); n = tiles per side. TileId: -1 outside the grid.
inline int TileX(int id, int n) { return id % n; }
inline int TileZ(int id, int n) { return id / n; }
inline int TileId(int x, int z, int n) { return x >= 0 && z >= 0 && x < n && z < n ? z * n + x : -1; }

// The terrain patch under a coordinate on one axis, as the coords overlay names it: clamped to the world square (size metres from
// origin). Vanilla: origin -16384, size 32768.
inline int PatchIndex(float world, int lod, float origin, int size) {
    const int n = (size / kLod9) >> (lod - kPhysicsLod);
    const int i = static_cast<int>(std::floor((world - origin) / (512.0f * static_cast<float>(1 << (lod - kPhysicsLod)))));
    return i < 0 ? 0 : (i >= n ? n - 1 : i);
}

// PDA pan <-> world on one axis (map_ui): UI = pan + zoom * world * k, so the screen centre c shows `world` at pan = c - world * k * zoom.
inline float PdaPan(float centre, float world, float k, float scale) { return centre - world * k * scale; }
inline float PdaWorldAt(float centre, float pan, float k, float scale) { return (centre - pan) / (k * scale); }

// --- code sites (retail VAs) --------------------------------------------------------------------------------------------

using patch_system::kLandscapeManager;          // CLandscapeManager* (patch_system_layout.h: one definition)
constexpr uintptr_t kGameTable = 0x142eed260;  // SPhysicsStreamPatch*[64][64]
constexpr uintptr_t kWorldCtxVa = 0x1410d2390;  // SPatchSystem -> SPatchSystemWorldCtx (lea rax, [rcx + 0xba20])
constexpr uintptr_t kFromWorldVa = 0x1410d3050;  // PatchSystemFromWorld
constexpr uintptr_t kMarginVa = 0x14233b80c;     // 128.0f, GetPhysicsStreamPatches
constexpr uintptr_t kGetPatchVa = 0x140330b40, kGetPatchesVa = 0x140330be0;
constexpr uintptr_t kIsPhysicsLoadedVa = 0x14034b860;  // CLandscapeManager::IsPhysicsLoaded -> TerrainPhysicsGetPatch

// Direct calls the feature redirects: {site, callee}.
struct Call {
    uintptr_t site, target;
    const char* what;
};
constexpr Call kLandscapeCreateCall = {0x14039c1b3, 0x14039acd0, "InitializeSystem -> LandscapeManagerCreate"};
constexpr Call kPatchSystemCreateCall = {0x14039ae1d, 0x1410d36d0, "LandscapeManagerCreate -> PatchSystemCreate"};
constexpr Call kStreamSystemCreateCall = {0x14039ae9b, 0x141e65530, "LandscapeManagerCreate -> StreamPatchSystemCreate"};
// The only caller of Graphics::CreateHullProgram (-> ID3D11Device::CreateHullShader, vtable +0x80): every hull shader passes here.
constexpr Call kCreateHullCall = {0x14196a821, 0x141953690, "ShaderCacheCreateHullProgramResource -> Graphics::CreateHullProgram"};
constexpr Call kCreateComputeCall = {0x14196a781, 0x141953580, "ShaderCacheCreateComputeProgramResource -> Graphics::CreateComputeProgram"};

// Bytes the feature replaces, as found in the retail exe.
struct Site {
    uintptr_t va;
    uint8_t expected[14];
    size_t size;
    const char* what;
};
// PhysicsPatchMessageHandler 0x14037a1c0: the unload store (= 0) and the load store (= patch), each
// `shl rcx, 6` (row = z * 64) ... `lea rax, [rip + 0x142eed260]`.
constexpr Site kStoreSites[4] = {
    {0x14037a219, {0x48, 0xC1, 0xE1, 0x06}, 4, "unload store: row shift"},
    {0x14037a224, {0x48, 0x8D, 0x05, 0x35, 0x30, 0xB7, 0x02}, 7, "unload store: table"},
    {0x14037a3ba, {0x48, 0xC1, 0xE1, 0x06}, 4, "load store: row shift"},
    {0x14037a3c5, {0x48, 0x8D, 0x05, 0x94, 0x2E, 0xB7, 0x02}, 7, "load store: table"},
};
// The readers' first 14 bytes (the instructions they cut into are never branch targets).
constexpr Site kEntrySites[2] = {
    {kGetPatchVa, {0x48, 0x83, 0xEC, 0x58, 0x48, 0x8B, 0x0D, 0xFD, 0x4A, 0xBE, 0x02, 0x0F, 0x29, 0x74}, 14,
     "TerrainPhysicsGetPatch entry"},
    {kGetPatchesVa, {0x40, 0x56, 0x48, 0x83, 0xEC, 0x60, 0x48, 0x8B, 0x0D, 0x5B, 0x4A, 0xBE, 0x02, 0x0F}, 14,
     "GetPhysicsStreamPatches entry"},
};

// --- instruction bytes ------------------------------------------------------------------------------------------------

// `lea rax, [rip + disp32]` (48 8D 05 disp32) at `site`, aimed at `target`. False when target is out of rel32 reach.
inline bool LeaRaxRip(uint64_t site, uint64_t target, uint8_t out[7]) {
    const long long d = static_cast<long long>(target) - static_cast<long long>(site + 7);
    if (d < INT32_MIN || d > INT32_MAX) return false;
    const int32_t d32 = static_cast<int32_t>(d);
    out[0] = 0x48, out[1] = 0x8D, out[2] = 0x05;
    std::memcpy(out + 3, &d32, 4);
    return true;
}

// Target of a `lea r64, [rip + disp32]` / `call rel32`-style instruction of `len` bytes whose last 4 bytes are the displacement.
inline uint64_t RipTarget(uint64_t site, const uint8_t* bytes, int len) {
    int32_t d;
    std::memcpy(&d, bytes + len - 4, 4);
    return site + len + d;
}

// `shl rcx, imm8` (48 C1 E1 ib): the handler's row stride.
inline void ShlRcx(int shift, uint8_t out[4]) {
    out[0] = 0x48, out[1] = 0xC1, out[2] = 0xE1, out[3] = static_cast<uint8_t>(shift);
}

// `jmp qword ptr [rip + 0]; dq target` (14 bytes): replaces a whole function from its entry.
inline void JmpAbs(uint64_t target, uint8_t out[14]) {
    out[0] = 0xFF, out[1] = 0x25, out[2] = out[3] = out[4] = out[5] = 0;
    std::memcpy(out + 6, &target, 8);
}

// --- the collision table readers ----------------------------------------------------------------------------------------

// SPatchSystemWorldCtx (SPatchSystem + 0xba20, copied from SPatchSystemDesc by PatchSystemCreate).
struct WorldCtx {
    float origin_x, origin_z, scale, inv_scale;
};
using WorldCtxFn = const WorldCtx* (*)(const void* patch_system);                          // 0x1410d2390
using FromWorldFn = void (*)(const WorldCtx* ctx, float x, float z, int lod, int* px, int* pz);  // PatchSystemFromWorld 0x1410d3050

using patch_system::kLmPatchSystem;  // the CLandscapeManager's SPatchSystem* (patch_system_layout.h)

// What the readers use: game addresses in-game, a mapped JustCause3.exe in the test.
struct Reader {
    void* const* landscape = nullptr;  // &CLandscapeManager* (kLandscapeManager)
    WorldCtxFn world_ctx = nullptr;
    FromWorldFn from_world = nullptr;
    float margin = 128.0f;             // GetPhysicsStreamPatches' query half-size (0x14233b80c)
    void* const* table = nullptr;      // SPhysicsStreamPatch*[n][n], row = z
    int n = kVanillaTable;
};

inline const WorldCtx* CtxOf(const Reader& r) {
    const auto lm = static_cast<const uint8_t*>(*r.landscape);
    if (!lm) return nullptr;
    return r.world_ctx(*reinterpret_cast<void* const*>(lm + kLmPatchSystem));
}

// TerrainPhysicsGetPatch(x, z): the LOD 9 physics patch under a point, or null.
inline void* GetPatch(const Reader& r, float x, float z) {
    const WorldCtx* ctx = CtxOf(r);
    if (!ctx) return nullptr;
    int px = 0, pz = 0;
    r.from_world(ctx, x, z, kPhysicsLod, &px, &pz);
    if (static_cast<unsigned>(px) >= static_cast<unsigned>(r.n) || static_cast<unsigned>(pz) >= static_cast<unsigned>(r.n))
        return nullptr;
    return r.table[static_cast<size_t>(pz) * r.n + px];
}

// GetPhysicsStreamPatches(x, z, out[4]): the loaded physics patches touching the square x, z +- margin, row by row; 4 when a fifth
// one exists (the caller's array holds 4).
inline int GetPatches(const Reader& r, float x, float z, void* out[4]) {
    const WorldCtx* ctx = CtxOf(r);
    if (!ctx) return 0;
    int x0 = 0, z0 = 0, x1 = 0, z1 = 0;
    r.from_world(ctx, x - r.margin, z - r.margin, kPhysicsLod, &x0, &z0);
    r.from_world(ctx, x + r.margin, z + r.margin, kPhysicsLod, &x1, &z1);
    int xlo = x0 < x1 ? x0 : x1, zlo = z0 < z1 ? z0 : z1;
    int xhi = x0 < x1 ? x1 : x0, zhi = z0 < z1 ? z1 : z0;
    if (xlo < 0) xlo = 0;
    if (zlo < 0) zlo = 0;
    if (xhi > r.n - 1) xhi = r.n - 1;
    if (zhi > r.n - 1) zhi = r.n - 1;
    int count = 0;
    for (int pz = zlo; pz <= zhi; ++pz)
        for (int px = xlo; px <= xhi; ++px)
            if (void* p = r.table[static_cast<size_t>(pz) * r.n + px]) {
                if (count >= 4) return 4;
                out[count++] = p;
            }
    return count;
}

}  // namespace jc3mod::world_size_math
