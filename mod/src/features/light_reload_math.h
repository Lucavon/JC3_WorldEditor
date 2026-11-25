#pragma once
// O6d: the game-independent parts of `world lights` (live reload of the distant light dots, docs/research/O6_distant_lod.md §6),
// header-only so mod/tests/o6d_test.cpp checks them without the game: the CLightManager / CRenderBlockLights layout the reload
// touches, the block reset before the loader runs again, and the check of a light list before the old one is thrown away.
// Layouts read in the retail exe: CreateStaticLightRepresentation 0x1400dbf50 (build/o6/lights2.c), AppendVertex 0x140167540
// and ReBuildVertices 0x140167600 (lights3.c), AllocateVertices 0x140167500 / Destroy 0x140167830 (reload1.c).
#include <cstdint>
#include <cstring>

namespace jc3mod::light_reload {

// CLightManager (the object at [0x142ed0e70])
constexpr size_t kMap = 0x1be910;      // std::map<u64 ObjectID, SLightInfo>; +0x08 head node, +0x10 size
constexpr size_t kMapSize = 0x1be920;  // = kMap + 0x10
constexpr size_t kBlocks = 0x1be6f0;   // CRenderBlockLights* [64], one per 4 km cell (null = the cell never had a light)
constexpr size_t kPass = 0x1be8f0;     // CRenderPass* "0x71", made once by the loader
constexpr size_t kCounts = 0x1be930;   // u32 [64], lights per cell (the loader recomputes them)
constexpr int kCells = 64;

// CRenderBlockLights
constexpr size_t kBlockVb = 0x08;      // GPU vertex buffer ("DistantLightVertices"), Draw reads it
constexpr size_t kBlockCount = 0x48;   // CPU vertices appended (AppendVertex index, AllocateVertices sets 0)
constexpr size_t kBlockDirty = 0x4c;   // > 0: ReBuildVertices uploads (AppendVertex / UpdateStaticLight raise it)
constexpr size_t kBlockCpu = 0x50;     // CPU vertex array (12 B each; engine alloc 0x140002360, free 0x140002380)
constexpr size_t kBlockDrawn = 0x58;   // vertices in the GPU buffer: Draw draws this many x 2 triangles; ReBuildVertices
                                       // re-creates the buffer when kBlockCount exceeds it, else locks and copies

struct BlockReset {
    int blocks = 0;  // cells with a block
    int arrays = 0;  // CPU arrays freed
};

// Before the loader runs again: free every block's CPU array and zero its counts. The loader only allocates arrays for
// cells that get lights; a cell that ends up empty must not keep its old vertices (Draw count 0, nothing to rebuild), and
// a non-empty one gets a fresh GPU buffer from ReBuildVertices (drawn 0 < count), which releases the old one.
template <class FreeFn>
BlockReset ResetBlocks(uint8_t* lm, FreeFn free_fn) {
    BlockReset r;
    for (int c = 0; c < kCells; ++c) {
        uint8_t* b = *reinterpret_cast<uint8_t**>(lm + kBlocks + 8 * c);
        if (!b) continue;
        ++r.blocks;
        void** cpu = reinterpret_cast<void**>(b + kBlockCpu);
        if (*cpu) {
            free_fn(*cpu);
            ++r.arrays;
        }
        *cpu = nullptr;
        *reinterpret_cast<uint32_t*>(b + kBlockCount) = 0;
        *reinterpret_cast<uint32_t*>(b + kBlockDirty) = 0;
        *reinterpret_cast<uint32_t*>(b + kBlockDrawn) = 0;
    }
    return r;
}

// The list file (global/all_lightobjects.light_infoc): ADF, the loader takes instance 0 and wants type AllLights.
constexpr uint32_t kAdfMagic = 0x41444620;      // " FDA"
constexpr uint32_t kAllLightsType = 0x94625F53;
constexpr size_t kHeadBytes = 0x10;             // magic, version, instance count, offset of the instance table
constexpr size_t kInstanceBytes = 0x10;         // name hash, type hash, data offset, data size

inline uint32_t U32(const uint8_t* p) {
    uint32_t v;
    memcpy(&v, p, 4);
    return v;
}

// First check (the file's first kHeadBytes): an ADF v4 with at least one instance whose table entry lies inside the file.
// Returns the entry's offset in *table, else 0 and the reason in *why.
inline uint32_t CheckHead(const uint8_t* head, uint64_t size, const char** why) {
    if (size < kHeadBytes + kInstanceBytes) return *why = "file too small", 0;
    if (U32(head) != kAdfMagic) return *why = "not an ADF file", 0;
    if (U32(head + 4) != 4) return *why = "ADF version is not 4", 0;
    if (U32(head + 8) < 1) return *why = "no instance", 0;
    const uint32_t table = U32(head + 12);
    if (table < kHeadBytes || table + kInstanceBytes > size) return *why = "instance table outside the file", 0;
    return table;
}

// Second check (kInstanceBytes at that offset): instance 0 is an AllLights whose data lies inside the file.
inline bool CheckInstance(const uint8_t* e, uint64_t size, const char** why) {
    if (U32(e + 4) != kAllLightsType) return *why = "instance 0 is not AllLights (type 0x94625F53)", false;
    const uint64_t off = U32(e + 8), len = U32(e + 12);
    if (off + len > size) return *why = "instance data outside the file", false;
    return true;
}

}  // namespace jc3mod::light_reload
