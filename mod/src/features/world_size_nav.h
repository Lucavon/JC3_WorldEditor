// WS probe P2 (docs/research/WS_world_scale.md §5b): the navmesh tile selection of CNavMeshStreamer for an n x n tile grid, shared
// with tests/ws_test.cpp (which runs it next to the game's own UpdateTileSelection on the same streamer: identical at n = 64).
//
// Vanilla packs a tile as id = z * 64 + x from MapMinF -16384 (this module's static, 0x142d5f3b8 / MapMaxF 0x142d5f3bc). The id
// is made in one place, CNavMeshStreamer::UpdateTileSelection 0x14067d6a0 (only caller: CAiPathfinder2::DoWork 0x1406834bb), which
// also fills the load queue; GetMinTileDistSq 0x140646090 (only caller: UpdateTileSelection) and BeginQueueLoad 0x140671670 (the
// file name) take it apart; CreateResource copies it into STile::m_TileIndex. GetTileExtents / IndexToPatch / GetTileIndexForPos /
// GetTileAabb have no callers in the exe (no call, no pointer, no .pdata). So world_size redirects the DoWork call to Select() below
// (vanilla's logic with n and a per-axis origin) and BeginQueueLoad's FormatString call to NavFileIndices() (BeginQueueLoad itself
// stays vanilla: it still decodes id & 63, id >> 6, which together are id again).
#pragma once

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <limits>

#include "features/world_size_math.h"

namespace jc3mod::world_size_nav {

namespace wm = jc3mod::world_size_math;

// CNavMeshStreamer (final PDB, 0x718)
constexpr size_t kWorld = 0x10, kPrevCenter = 0x18, kTiles = 0x20, kTileSize = 0x40, kTileIndex = 0x38, kLoadedCount = 0x660,
                 kQueued = 0x664, kQueuedCount = 0x6c8, kForce = 0x6cc, kRequest = 0x6d0, kCanceling = 0x6e0, kLoading = 0x6e4;
constexpr int kMaxQueued = 25;

struct Vec3 {
    float x, y, z;
};
struct AaBox {  // CAABox
    Vec3 min, max;
};

// The game functions Select() calls (game addresses in-game, stubs or the mapped exe in the test).
struct Game {
    float (*box_dist_sq)(const AaBox* box, const Vec3* p) = nullptr;  // CAABox::GetSquaredDistance 0x140029bb0
    void (*destroy_mesh)(void* world, void* tile) = nullptr;           // CHavokAiWorld::DestroyMesh 0x140661c20
    void (*swap_tiles)(void* a, void* b) = nullptr;                    // std::swap<CNavMeshStreamer::STile> 0x14066c5a0
    void (*cancel)(int request) = nullptr;                             // 0x141187500
    void (*begin_queue_load)(void* streamer) = nullptr;                // CNavMeshStreamer::BeginQueueLoad 0x140671670
    const uint8_t* const* camera_root = nullptr;                       // 0x142ed0e20: [..] + 0x5c0 -> camera, position at +0x104
    float hysteresis = 16.0f;                                          // 0x142d606cc
};

template <class T>
T& At(void* s, size_t off) {
    return *reinterpret_cast<T*>(static_cast<uint8_t*>(s) + off);
}

// The tile under a point: (p - origin) / 512 truncated, clamped to [0, n - 1] per axis (vanilla: (p + MapMaxF) * (1/512)).
inline int TileForPos(const wm::NavGrid& g, float x, float z) {
    int tx = static_cast<int>((-g.origin_x + x) * 0.001953125f), tz = static_cast<int>((-g.origin_z + z) * 0.001953125f);
    if (tx < 0) tx = 0;
    if (tz < 0) tz = 0;
    return (tz < g.n - 1 ? tz : g.n - 1) * g.n + (tx < g.n - 1 ? tx : g.n - 1);
}

// GetMinTileDistSq: squared distance from p to the tile's column (Y unbounded).
inline float TileDistSq(const Game& game, const wm::NavGrid& g, int id, const Vec3& p) {
    const float x0 = static_cast<float>(static_cast<unsigned>(id) % static_cast<unsigned>(g.n)) * 512.0f + g.origin_x;
    const float z0 = static_cast<float>(static_cast<unsigned>(id) / static_cast<unsigned>(g.n)) * 512.0f + g.origin_z;
    constexpr float kMax = (std::numeric_limits<float>::max)();  // 0x1423a5630 / -: 0x142307e68
    const AaBox box{{x0, -kMax, z0}, {x0 + 512.0f, kMax, z0 + 512.0f}};
    return game.box_dist_sq(&box, &p);
}

// Unloads loaded tile j as UpdateTileSelection does (0x14067d90d..0x14067d933): CHavokAiWorld::DestroyMesh, the last slot moves into
// its place (std::swap<STile>), one fewer loaded, and the next selection pass is forced. Also nav_probe's `navreload` (nav_probe_math.h).
inline void UnloadTile(void* s, const Game& game, int j) {
    auto tile = [&](int i) { return static_cast<uint8_t*>(s) + kTiles + static_cast<size_t>(i) * kTileSize; };
    game.destroy_mesh(At<void*>(s, kWorld), tile(j));
    game.swap_tiles(tile(j), tile(At<int>(s, kLoadedCount) - 1));
    --At<int>(s, kLoadedCount);
    At<bool>(s, kForce) = true;
}

// CNavMeshStreamer::UpdateTileSelection for grid g, step for step: the 3 x 3 tiles around the camera's tile (vanilla's id
// arithmetic, so a tile beyond a west / east edge wraps into the next row as in vanilla; ids outside [0, n * n) are dropped),
// queue the missing ones, unload at most one loaded tile that is no longer wanted, cancel a load that is no longer wanted, then
// BeginQueueLoad.
inline void Select(void* s, const Game& game, const wm::NavGrid& g) {
    const uint8_t* cam = *reinterpret_cast<const uint8_t* const*>(*game.camera_root + 0x5c0);
    Vec3 pos;
    std::memcpy(&pos, cam + 0x104, sizeof pos);
    const int center = TileForPos(g, pos.x, pos.z);
    if (!At<bool>(s, kForce)) {
        const int prev = At<int>(s, kPrevCenter);
        if (center == prev) return;
        if (prev != -1 && TileDistSq(game, g, prev, pos) < game.hysteresis * game.hysteresis) return;
    }
    At<bool>(s, kForce) = false;
    At<int>(s, kPrevCenter) = center;
    int wanted[9];
    int n = 0;
    const unsigned limit = static_cast<unsigned>(g.n) * static_cast<unsigned>(g.n);
    for (int dx = -1; dx < 2; ++dx) {
        int id = center - g.n + dx;
        for (int k = 0; k < 3; ++k, id += g.n)
            if (static_cast<unsigned>(id) < limit) wanted[n++] = id;
    }
    std::sort(wanted, wanted + n);
    auto tile = [&](int i) { return static_cast<uint8_t*>(s) + kTiles + static_cast<size_t>(i) * kTileSize; };
    auto tile_index = [&](int i) { return *reinterpret_cast<int*>(tile(i) + kTileIndex); };
    bool loading_wanted = false;
    At<int>(s, kQueuedCount) = 0;
    for (int i = 0; i < n; ++i) {
        const int w = wanted[i];
        if (w == At<int>(s, kLoading)) {
            loading_wanted = true;
            continue;
        }
        bool loaded = false;
        for (int j = 0; j < At<int>(s, kLoadedCount) && !loaded; ++j) loaded = tile_index(j) == w;
        if (!loaded && At<int>(s, kQueuedCount) < kMaxQueued)
            reinterpret_cast<int*>(static_cast<uint8_t*>(s) + kQueued)[At<int>(s, kQueuedCount)++] = w;
    }
    for (int j = 0; j < At<int>(s, kLoadedCount); ++j) {
        if (std::binary_search(wanted, wanted + n, tile_index(j))) continue;
        UnloadTile(s, game, j);
        break;
    }
    if (At<int>(s, kLoading) != -1 && !loading_wanted && At<int>(s, kRequest) != 0 && !At<bool>(s, kCanceling)) {
        game.cancel(At<int>(s, kRequest));
        At<bool>(s, kCanceling) = true;
    }
    game.begin_queue_load(s);
}

// BeginQueueLoad formats the file name from (id & 63, id >> 6) (with a sign fix that is a no-op for the ids Select() queues). Those
// two together are id again: the grid's X, Z for the file name `ai/tiles/X_Z.navmeshc`.
inline void NavFileIndices(const wm::NavGrid& g, unsigned x_lo6, unsigned z_hi, unsigned* x, unsigned* z) {
    const unsigned id = (z_hi << 6) + x_lo6;
    *x = id % static_cast<unsigned>(g.n), *z = id / static_cast<unsigned>(g.n);
}

}  // namespace jc3mod::world_size_nav
