#pragma once
// The game-independent parts of `world water` (live reload of the ocean's wave maps, docs/hot-reload.md), header-only so mod/tests/water_test.cpp
// checks them without the game: where CNvWaterHighEndRenderBlock keeps its CPU maps, and the check of the files before anything is replaced.
// Layout: the final PDB (CNvWaterHighEndRenderBlock, 0x20bfd0 bytes) and its Create (0x1403878d0), which streams the three .rawc files straight
// into these arrays at start-up. What the block derives from the cull mask (m_CullTree, the WaveWorks quadtree) follows it by itself every frame
// (UpdateCulling 0x140367230 compares).
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace jc3mod::water_reload {

constexpr size_t kCullReady = 0x3f24, kCull = 0x3f26, kCullBytes = 0x8000;      // 512 x 512 bits, 64 m cells, north-up, MSB first, 1 = water
constexpr size_t kWavesReady = 0xbf96, kWaves = 0xbf97;                         // 1024 x 1024 u8: the WaveWorks scale (the texture's red)
constexpr size_t kSwellReady = 0x10bf97, kSwell = 0x10bf98, kMapBytes = 0x100000;  // the Gerstner shore swell (green)

inline bool Ready(const uint8_t* block) { return block[kCullReady] && block[kWavesReady] && block[kSwellReady]; }

inline void SetMaps(uint8_t* block, const uint8_t* waves, const uint8_t* swell, const uint8_t* cull) {
    memcpy(block + kWaves, waves, kMapBytes);
    memcpy(block + kSwell, swell, kMapBytes);
    memcpy(block + kCull, cull, kCullBytes);
}

// textures/water/water_mod.ddsc (BC1) and textures/landscape/horizon_N.ddsc (BC4): AVTX files with every mip inline after their 0x80 byte header
// (tools/re/avtx.py).
constexpr size_t kAvtxHeader = 0x80;
constexpr uint32_t kBc1 = 71, kBc4 = 80;  // DXGI_FORMAT_BC1_UNORM, DXGI_FORMAT_BC4_UNORM: 8 bytes a 4 x 4 block, both
constexpr int kMaxMips = 14;

struct Texture {
    uint32_t size = 0;  // texels per side
    uint32_t mips = 0;
    size_t offset[kMaxMips] = {};
    uint32_t pitch[kMaxMips] = {};
};

// The texture's mips, or false with the reason: nothing is replaced by a file the GPU would read past its end.
inline bool ReadTexture(const uint8_t* d, size_t n, uint32_t want, Texture* t, const char** why) {
    if (n < kAvtxHeader || memcmp(d, "AVTX", 4) != 0) return *why = "not an AVTX texture", false;
    uint32_t fmt, at;
    uint16_t w, h;
    memcpy(&fmt, d + 8, 4);
    memcpy(&w, d + 12, 2);
    memcpy(&h, d + 14, 2);
    memcpy(&at, d + 32, 4);
    t->mips = d[20];
    t->size = w;
    if (fmt != want) return *why = "not in the game's texture format", false;
    if (w != h || w < 4 || (w & (w - 1))) return *why = "not a square texture with a power of two of texels", false;
    if (t->mips < 1 || t->mips > kMaxMips || (w >> (t->mips - 1)) == 0) return *why = "wrong number of mips", false;
    if (d[21] != t->mips || at != kAvtxHeader) return *why = "its mips are not all in the file", false;
    size_t off = kAvtxHeader;
    for (uint32_t m = 0; m < t->mips; ++m) {
        const uint32_t blocks = ((w >> m) + 3) / 4;
        t->offset[m] = off;
        t->pitch[m] = blocks * 8;
        off += static_cast<size_t>(blocks) * blocks * 8;
    }
    if (off > n) return *why = "the file is too short for its mips", false;
    return true;
}

}  // namespace jc3mod::water_reload
