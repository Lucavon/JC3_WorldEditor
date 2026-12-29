// LT-0 live terrain probe (see live_terrain.h). Layouts (May PDB, retail offsets checked in the code named; LT_live_terrain.md §1, §9):
//
// CLandscapeManager, SPatchSystem, SPatchMap, SPatchHeader, the stream patch system / map / context / type: patch_system_layout.h
//   (one definition, shared with hot_reload, world_reload and live_veg).
// User data U: TerrainPatch type = STerrainStreamPatch (0xe0: +0 CPU data, +8 STerrainPatchMesh 0xb0, +0xb8 vertex constants,
//   +0xc0 state, +0xc8 quad infos, +0xd0 quad info TB, +0xd8 quads; render handler 0x1410cb800). PhysicsStreamPatchType =
//   SPhysicsStreamPatch (0x70: +0 CPU data, +8 x, +0xc z, +0x10 lod, +0x14 body count, +0x18 body ids[16], +0x58 packfile,
//   +0x60 its size, +0x68 state). Physics table = world_size::PhysicsTable(): SPhysicsStreamPatch*[n][n], row = z (the game's
//   0x142eed260 is 64 x 64).
// CPU data STerrainStreamPatchDataInternal: +0 bbox[6], +0x18 x, +0x1c z, +0x20 lod, +0x28 counts (indices, vertices, positions,
//   quads, index size byte +0x38), +0x40 cull info (buckets array +0x40, quad buffer +0x50), SUnpackedDataBuffer (data, u32 size,
//   u32 element size, own byte) at +0x60 vertices, +0x78 positions, +0x90 indices, +0xe8 quad infos, +0x100 triangle indices,
//   +0x118 group triangle indices; STerrainSystemBuffer2D (buffer + width +0x18, height +0x1c, slices +0x20) at +0xa8 triangle map,
//   +0x130 displacement (+ tile w/h/border +0x170), +0x180 baked detail, +0x1c0 material duplex, +0x200 normal, +0x240 colour,
//   +0x280 SSDF atlas, +0x2c0 indirection; +0x320 primitives (16 B per triangle), +0x550 state (0 = ready), +0x558 ref count,
//   +0x55c transient id.
//
// LT-2 (`lt apply` / `lt revert`) adds (retail-read in the functions named; LT §1.3, §2.2):
// STerrainPatchSystem = `*(CLandscapeManager + 0xf60)` (UpdateRender passes it to TerrainPatchSystemUpdate): +0x18 STerrainPatchSystemCtx*
//   (its +0x108 is the camera TerrainPatchSystemUpdate writes and the render update reads as param[6] + 0x108), +0x30 m_TerrainPatchMap[4]
//   (render maps, LOD 9..12). STerrainPatchSystemCtx: +0xf0 HContext (Construct's Lock/UnlockTextureBufferRegion), +0xf8 HDevice
//   (Construct's CreateConstantBuffer), +0x130 m_QuadMetaData (shared SQuadMetaData TB, slot ((x&7)+(z&7)*8) * 0x2000 quads).
// HContext: +0x8020 ID3D11DeviceContext* (immediate), +0x8028 CRITICAL_SECTION* (every Graphics::Lock*/Unlock* takes it;
//   UnlockTextureBufferRegion = UpdateSubresource, vtable +0x180, under it). HTexture_t +0 = ID3D11Resource*.
// HTextureBuffer_t (0x58): +0 ID3D11Buffer*, +0x10 SRV, +0x38 element count, +0x3c element stride, +0x44 usage (= D3D11_USAGE:
//   0 DEFAULT, 1 IMMUTABLE), +0x54 tag (CreateTextureBuffer 0x141958340 / DestroyTextureBuffer 0x141952a40).
// STerrainStreamPatch.m_Mesh (U + 8) = STerrainPatchMesh: +0x18 m_Positions (IMMUTABLE structured TB, stride 12, format 0x1c,
//   made by the render handler 0x1410cb800), +0x30 m_Displacement {HTexture_t*, w, h} (DEFAULT R16). The render update 0x1410cac50
//   copies the mesh into the render block every frame, so a swapped handle is drawn from the next frame on.
// BFBC box: 0x141e3b340(render map + 0x148, render header occludee (+0x28), min, max), as the render update does after Construct.
#include "features/live_terrain.h"
#include "features/crater_math.h"

#include <Windows.h>
#include <d3d11.h>

#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <deque>
#include <future>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <tuple>
#include <vector>

#include "code_patch.h"
#include "config.h"
#include "features/game_jobs.h"
#include "features/live_terrain_apply_math.h"
#include "features/live_terrain_collision_math.h"
#include "features/live_terrain_math.h"
#include "features/patch_system_layout.h"
#include "features/world_size.h"
#include "log.h"

namespace jc3mod::features::live_terrain {
namespace {

namespace lm = jc3mod::live_terrain_math;
namespace am = jc3mod::live_terrain_apply_math;
namespace cm = jc3mod::live_terrain_collision_math;

// CLandscapeManager / SPatchSystem / SPatchMap / SPatchHeader / stream patch layouts: patch_system_layout.h (one definition)
using namespace jc3mod::patch_system;
constexpr size_t kPhysX = 0x8, kPhysZ = 0xc, kPhysLod = 0x10, kPhysBodyCount = 0x14, kPhysBodies = 0x18, kPhysHk = 0x58,
                 kPhysHkSize = 0x60, kPhysState = 0x68;
constexpr size_t kUMesh = 0x8, kUVertexConsts = 0xb8, kUState = 0xc0, kUQuadInfo = 0xc8, kUQuadInfoTb = 0xd0, kUNumQuads = 0xd8;
constexpr size_t kDataX = 0x18, kDataCounts = 0x28, kDataIndexSize = 0x38, kDataCull = 0x40, kDataPrims = 0x320, kDataState = 0x550,
                 kDataRef = 0x558, kDataTransient = 0x55c;
constexpr uint32_t kMaxCrcBytes = 64u << 20;
constexpr int kMaxListPatches = 400;

// --- guarded reads ------------------------------------------------------------------------------------------------

bool SafeRead(const void* p, void* out, size_t n) {
    if (!p) return false;
    __try {
        memcpy(out, p, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

template <typename T>
T Rd(const uint8_t* base, size_t off, T fallback = T{}) {
    T v{};
    return base && SafeRead(base + off, &v, sizeof v) ? v : fallback;
}

uint8_t* Ptr(const uint8_t* base, size_t off) { return Rd<uint8_t*>(base, off, nullptr); }

// CRC-32 of [p, p+n) in guarded 64 KB chunks; false when any byte faulted.
bool CrcOf(const uint8_t* p, uint32_t n, uint32_t* crc) {
    static thread_local uint8_t buf[0x10000];
    uint32_t c = 0;
    for (uint32_t off = 0; off < n;) {
        const uint32_t k = n - off < sizeof buf ? n - off : static_cast<uint32_t>(sizeof buf);
        if (!SafeRead(p + off, buf, k)) return false;
        c = lm::Crc32(c, buf, k);
        off += k;
    }
    *crc = c;
    return true;
}

std::string Hex(uint64_t v, int digits = 0) {
    char b[24];
    if (digits) snprintf(b, sizeof b, "%0*llx", digits, static_cast<unsigned long long>(v));
    else snprintf(b, sizeof b, "%llx", static_cast<unsigned long long>(v));
    return b;
}
std::string HexP(const void* p) { return "\"0x" + Hex(reinterpret_cast<uintptr_t>(p)) + "\""; }

// The terrain grid of this run: vanilla's, or the bigger world's ([world_size]: its own origin per axis and physics table).
double OriginX() { return world_size::WorldSquare().origin_x; }
double OriginZ() { return world_size::WorldSquare().origin_z; }

int PhysSide() {
    int n = lm::kPhysTableSide;
    world_size::PhysicsTable(&n);
    return n;
}

uint8_t* PhysTableEntry(int x, int z) {
    int n = lm::kPhysTableSide;
    void** table = world_size::PhysicsTable(&n);
    const int i = lm::PhysIndex(x, z, n);
    return i >= 0 ? Rd<uint8_t*>(reinterpret_cast<uint8_t*>(table), 8 * static_cast<size_t>(i), nullptr) : nullptr;
}
std::string Q(const std::string& s) { return game_jobs::Quote(s); }
std::string Num(long long v) { return std::to_string(v); }
std::string F(float v) {
    char b[32];
    snprintf(b, sizeof b, "%.3f", v == v ? v : 0.0f);
    return b;
}
std::string Error(const std::string& m) { return "{\"ok\":false,\"error\":" + Q(m) + "}"; }

// --- engine objects -----------------------------------------------------------------------------------------------

struct Ctx {
    uint8_t* lm = nullptr;      // CLandscapeManager
    uint8_t* ps = nullptr;      // SPatchSystem (hook argument)
    uint8_t* ss = nullptr;      // SStreamPatchSystem
    const char* ss_how = "none";
};

uint8_t* MapAt(const Ctx& c, size_t i) { return c.ps + kPsMaps + i * kMapSize; }

int MapIndex(const Ctx& c, const uint8_t* map) {
    const uint8_t* first = c.ps + kPsMaps;
    if (map < first || map >= first + kMapCount * kMapSize || (map - first) % kMapSize) return -1;
    return static_cast<int>((map - first) / kMapSize);
}

bool FindStreamSystem(Ctx* c) {
    uint8_t* inl = c->lm + kLmStreamSystem;
    if (Ptr(inl, kSsSystem) == c->ps) return c->ss = inl, c->ss_how = "inline", true;
    uint8_t* p = Ptr(c->lm, kLmStreamSystem);
    if (p && Ptr(p, kSsSystem) == c->ps) return c->ss = p, c->ss_how = "pointer", true;
    return false;
}

uint8_t* HeaderAt(const uint8_t* map, int slot) {
    uint8_t* h = Ptr(map, kMapHeaders);
    return h ? h + static_cast<size_t>(slot) * kHdrSize : nullptr;
}

// Header slot of (x, z) (the map's own lod) through the entry grid, -1 when none / mismatch.
int FindSlot(const uint8_t* map, int x, int z) {
    const uint32_t pitch = Rd<uint32_t>(map, kMapPitch);
    const uint16_t pool = Rd<uint16_t>(map, kMapPool);
    uint8_t* entries = Ptr(map, kMapEntries);
    if (!lm::PitchOk(pitch) || !entries || !pool) return -1;
    const uint16_t slot = Rd<uint16_t>(entries, 2 * lm::EntryIndex(x, z, pitch), 0xffff);
    if (slot == 0xffff || slot >= pool) return -1;
    uint8_t* h = HeaderAt(map, slot);
    if (!h || Rd<int16_t>(h, kHdrX) != x || Rd<int16_t>(h, kHdrZ) != z || !(Rd<uint16_t>(h, kHdrStatus) & 0xfff)) return -1;
    return slot;
}

std::string HeaderJson(const uint8_t* h, int slot) {
    char b[256];
    snprintf(b, sizeof b,
             "{\"slot\":%d,\"x\":%d,\"z\":%d,\"lod\":%u,\"status\":\"%04x\",\"user\":%u,\"vis\":\"%04x\",\"occludee\":%u,\"dyn_size\":%u,"
             "\"dyn\":\"0x%llx\"}",
             slot, Rd<int16_t>(h, kHdrX), Rd<int16_t>(h, kHdrZ), Rd<uint8_t>(h, kHdrLod), Rd<uint16_t>(h, kHdrStatus), Rd<uint8_t>(h, kHdrUser),
             Rd<uint16_t>(h, kHdrVis), Rd<uint16_t>(h, kHdrOccludee), Rd<uint32_t>(h, kHdrDynSize),
             static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(Ptr(h, kHdrDyn))));
    return b;
}

// A stream type's fields (inside the SStreamPatchMap at `sm`).
struct Type {
    uint8_t* p = nullptr;
    uint32_t hash = 0;
    int lod = 0, sub = 0;
    uint32_t flags = 0;
    uint8_t* user = nullptr;
    bool ok = false;  // back pointer == its stream map
};

int Types(uint8_t* sm, Type* out) {
    uint8_t* ctx = sm + kSmContext;
    const int n = Rd<int>(ctx, kCtxTypeCount);
    int k = 0;
    for (int i = 0; i < n && i < static_cast<int>(kMaxTypes); ++i) {
        Type t;
        t.p = ctx + kCtxTypes + i * kTypeSize;
        t.hash = Rd<uint32_t>(t.p, kTypeHash);
        t.lod = Rd<int>(t.p, kTypeLod);
        t.flags = Rd<uint32_t>(t.p, kTypeFlags);
        t.user = Ptr(t.p, kTypeUser);
        t.sub = Rd<int>(t.p, kTypeSub);
        t.ok = Ptr(t.p, kTypeMap) == sm;
        out[k++] = t;
    }
    return k;
}

// What a user-data pointer is, by its own fields: terrain (STerrainStreamPatch: its CPU data names the patch), physics
// (SPhysicsStreamPatch: x / z / lod at +8), or "other".
const char* KindOf(const uint8_t* u, int x, int z, int lod) {
    if (!u) return "none";
    const uint8_t* data = Ptr(u, 0);
    if (Rd<int>(u, kPhysX, -999) == x && Rd<int>(u, kPhysZ, -999) == z && Rd<int>(u, kPhysLod, -999) == lod) return "physics";
    if (data && Rd<int>(data, kDataX, -999) == x && Rd<int>(data, kDataX + 4, -999) == z && Rd<int>(data, kDataX + 8, -999) == lod)
        return "terrain";
    return "other";
}

std::string BufJson(const uint8_t* b, bool two_d) {
    uint8_t* p = Ptr(b, 0);
    const uint32_t size = Rd<uint32_t>(b, 8), elem = Rd<uint32_t>(b, 0xc);
    std::string o = "{\"ptr\":" + HexP(p) + ",\"size\":" + Num(size) + ",\"elem\":" + Num(elem) + ",\"own\":" +
                    (Rd<uint8_t>(b, 0x10) ? "true" : "false");
    if (two_d) o += ",\"w\":" + Num(Rd<uint32_t>(b, 0x18)) + ",\"h\":" + Num(Rd<uint32_t>(b, 0x1c)) + ",\"slices\":" + Num(Rd<uint32_t>(b, 0x20));
    uint32_t crc = 0;
    if (p && size && size <= kMaxCrcBytes) {
        if (CrcOf(p, size, &crc)) o += ",\"crc\":\"" + Hex(crc, 8) + "\"";
        else o += ",\"crc\":null,\"crc_error\":\"unreadable\"";
    }
    return o + "}";
}

// The CPU data's SUnpackedDataBuffers by `lt probe` name (data, u32 size at +8; 2-D ones: width +0x18, height +0x1c, slices +0x20).
const struct {
    const char* name;
    size_t off;
    bool two_d;
} kArrays[] = {{"vertices", 0x60, false},       {"positions", 0x78, false},        {"indices", 0x90, false},
               {"triangle_map", 0xa8, true},     {"quad_infos", 0xe8, false},       {"triangle_indices", 0x100, false},
               {"group_tri_indices", 0x118, false}, {"displacement", 0x130, true},  {"baked_detail", 0x180, true},
               {"material_duplex", 0x1c0, true}, {"normal", 0x200, true},           {"color", 0x240, true},
               {"ssdf_atlas", 0x280, true},      {"indirection", 0x2c0, true}};

std::string DataJson(const uint8_t* d) {
    float bb[6] = {};
    SafeRead(d, bb, sizeof bb);
    const int ni = Rd<int>(d, kDataCounts), nv = Rd<int>(d, kDataCounts + 4), np = Rd<int>(d, kDataCounts + 8);
    const uint32_t nq = Rd<uint32_t>(d, kDataCounts + 12);
    std::string o = "{\"ptr\":" + HexP(d) + ",\"x\":" + Num(Rd<int>(d, kDataX)) + ",\"z\":" + Num(Rd<int>(d, kDataX + 4)) + ",\"lod\":" +
                    Num(Rd<int>(d, kDataX + 8)) + ",\"bbox\":[";
    for (int i = 0; i < 6; ++i) o += (i ? "," : "") + F(bb[i]);
    o += "],\"counts\":{\"indices\":" + Num(ni) + ",\"vertices\":" + Num(nv) + ",\"positions\":" + Num(np) + ",\"quads\":" + Num(nq) +
         ",\"index_size\":" + Num(Rd<uint8_t>(d, kDataIndexSize)) + "}";
    o += ",\"state\":" + Num(Rd<uint32_t>(d, kDataState)) + ",\"ref\":" + Num(Rd<uint32_t>(d, kDataRef)) + ",\"transient\":" +
         Num(Rd<uint32_t>(d, kDataTransient));
    // cull info: buckets (18 B) and quad buffer (u16) arrays: pointer + the two u32 after it, raw (count / capacity, unverified)
    auto arr = [&](size_t off) {
        return "{\"ptr\":" + HexP(Ptr(d, off)) + ",\"a\":" + Num(Rd<uint32_t>(d, off + 8)) + ",\"b\":" + Num(Rd<uint32_t>(d, off + 12)) + "}";
    };
    o += ",\"cull\":{\"buckets\":" + arr(kDataCull) + ",\"quad_buffer\":" + arr(kDataCull + 0x10);
    {  // CRC of the buckets for count = a (18 B each), the check script compares it with the file's cull buckets
        uint8_t* cp = Ptr(d, kDataCull);
        const uint32_t cn = Rd<uint32_t>(d, kDataCull + 8);
        uint32_t crc = 0;
        if (cp && cn && cn < 100000 && CrcOf(cp, cn * 18, &crc)) o += ",\"buckets_crc\":\"" + Hex(crc, 8) + "\"";
    }
    o += "}";
    o += ",\"arrays\":{";
    bool first = true;
    for (const auto& a : kArrays) {
        o += (first ? "\"" : ",\"") + std::string(a.name) + "\":" + BufJson(d + a.off, a.two_d);
        first = false;
    }
    o += "},\"displacement_tiles\":[" + Num(Rd<uint32_t>(d, 0x170)) + "," + Num(Rd<uint32_t>(d, 0x174)) + "," + Num(Rd<uint32_t>(d, 0x178)) + "]";
    // primitives: 16 B per triangle; the count is not stored next to the pointer, so the CRC covers indices / 3 entries (the check
    // script says whether that matches the file's TerrainPrimitive count)
    uint8_t* prims = Ptr(d, kDataPrims);
    const uint32_t pn = ni > 0 ? static_cast<uint32_t>(ni) / 3 : 0;
    o += ",\"primitives\":{\"ptr\":" + HexP(prims) + ",\"count_guess\":" + Num(pn);
    uint32_t crc = 0;
    if (prims && pn && pn * 16ull <= kMaxCrcBytes && CrcOf(prims, pn * 16, &crc)) o += ",\"crc\":\"" + Hex(crc, 8) + "\"";
    return o + "}}";
}

std::string TerrainUJson(const uint8_t* u) {
    static const char* const kTex[] = {"displacement", "baked_detail", "normal", "material", "color", "indirection", "ssdf_atlas", "triangle_map"};
    const uint8_t* m = u + kUMesh;
    std::string o = "{\"state\":" + Num(Rd<int>(u, kUState)) + ",\"data\":" + HexP(Ptr(u, 0)) + ",\"vertex_constants\":" + HexP(Ptr(u, kUVertexConsts)) +
                    ",\"quad_info\":" + HexP(Ptr(u, kUQuadInfo)) + ",\"quad_info_tb\":" + HexP(Ptr(u, kUQuadInfoTb)) +
                    ",\"num_quads\":" + Num(Rd<uint32_t>(u, kUNumQuads)) + ",\"mesh\":{\"vertices_as_tb\":" + HexP(Ptr(m, 0)) +
                    ",\"vertices\":" + HexP(Ptr(m, 8)) + ",\"indices\":" + HexP(Ptr(m, 0x10)) + ",\"positions\":" + HexP(Ptr(m, 0x18)) +
                    ",\"triangle_indices\":" + HexP(Ptr(m, 0x20)) + ",\"num_indices\":" + Num(Rd<uint32_t>(m, 0x28));
    for (int i = 0; i < 8; ++i) {
        const size_t off = 0x30 + 0x10 * i;
        o += ",\"" + std::string(kTex[i]) + "\":{\"tex\":" + HexP(Ptr(m, off)) + ",\"w\":" + Num(Rd<uint32_t>(m, off + 8)) + ",\"h\":" +
             Num(Rd<uint32_t>(m, off + 12)) + "}";
    }
    return o + "}}";
}

std::string PhysJson(const uint8_t* p) {
    if (!p) return "null";
    const int nb = Rd<int>(p, kPhysBodyCount);
    std::string o = "{\"ptr\":" + HexP(p) + ",\"data\":" + HexP(Ptr(p, 0)) + ",\"x\":" + Num(Rd<int>(p, kPhysX)) + ",\"z\":" + Num(Rd<int>(p, kPhysZ)) +
                    ",\"lod\":" + Num(Rd<int>(p, kPhysLod)) + ",\"state\":" + Num(Rd<int>(p, kPhysState)) + ",\"body_count\":" + Num(nb) +
                    ",\"bodies\":[";
    for (int i = 0; i < nb && i < 16; ++i) o += (i ? "," : "") + Num(Rd<uint32_t>(p, kPhysBodies + 4 * i));
    return o + "],\"hk\":" + HexP(Ptr(p, kPhysHk)) + ",\"hk_size\":" + Num(static_cast<long long>(Rd<uint64_t>(p, kPhysHkSize))) + "}";
}

std::string Base(const Ctx& c) {
    return "\"lm\":" + HexP(c.lm) + ",\"ps\":" + HexP(c.ps) + ",\"ss\":" + HexP(c.ss) + ",\"stream_sys\":\"" + c.ss_how + "\",\"job_done\":" +
           Num(Rd<int>(c.ps, kPsJobDone));
}

std::string NameJson(uint32_t h) {
    const char* n = lm::NameOf(h);
    return "\"" + Hex(h, 8) + "\"" + (*n ? ",\"name_text\":" + Q(n) : std::string());
}

// --- commands -----------------------------------------------------------------------------------------------------

std::string List(const Ctx& c) {
    std::string o = "{\"ok\":true," + Base(c) + ",\"maps\":[";
    bool first = true;
    for (size_t i = 0; i < kMapCount; ++i) {
        uint8_t* map = MapAt(c, i);
        const uint32_t name = Rd<uint32_t>(map, kMapName);
        const uint16_t pool = Rd<uint16_t>(map, kMapPool);
        uint8_t* hdrs = Ptr(map, kMapHeaders);
        if (!pool || !hdrs) continue;  // the stream patch maps (0..3 in round 1) have name hash 0: keep them
        int32_t win[4] = {};
        SafeRead(map + kMapMinX, win, sizeof win);
        std::string pts;
        int n = 0;
        for (int s = 0; s < pool; ++s) {
            uint8_t* h = hdrs + s * kHdrSize;
            const uint16_t st = Rd<uint16_t>(h, kHdrStatus);
            if (!(st & 0xfff)) continue;
            if (n < kMaxListPatches) {
                char b[64];
                snprintf(b, sizeof b, "%s[%d,%d,\"%04x\",%u]", n ? "," : "", Rd<int16_t>(h, kHdrX), Rd<int16_t>(h, kHdrZ), st, Rd<uint8_t>(h, kHdrUser));
                pts += b;
            }
            ++n;
        }
        std::string deps;
        const int nd = Rd<int>(map, kMapDepCount);
        for (int k = 0; k < nd && k < 8; ++k) deps += (k ? "," : "") + Num(MapIndex(c, Ptr(map, kMapDeps + 8 * k)));
        o += std::string(first ? "" : ",") + "{\"map\":" + Num(static_cast<long long>(i)) + ",\"name\":" + NameJson(name) + ",\"lod\":" +
             Num(Rd<uint32_t>(map, kMapLod)) + ",\"pool\":" + Num(pool) + ",\"width\":" + Num(Rd<uint8_t>(map, kMapWidth)) + ",\"pitch\":" +
             Num(Rd<uint32_t>(map, kMapPitch)) + ",\"window\":[" + Num(win[0]) + "," + Num(win[1]) + "," + Num(win[2]) + "," + Num(win[3]) +
             "],\"system_ok\":" + (Ptr(map, kMapSystem) == c.ps ? "true" : "false") + ",\"deps\":[" + deps + "],\"bfbc\":" + HexP(Ptr(map, kMapBfbc)) +
             ",\"n\":" + Num(n) + ",\"patches\":[" + pts + "]}";
        first = false;
    }
    o += "],\"stream_maps\":[";
    first = true;
    for (size_t i = 0; c.ss && i < kSsMapCount; ++i) {
        uint8_t* sm = c.ss + kSsMaps + i * kSsMapSize;
        uint8_t* pm = Ptr(sm, kSmPatchMap);
        if (!pm) continue;
        Type t[kMaxTypes];
        const int nt = Types(sm, t);
        std::string ts;
        for (int k = 0; k < nt; ++k) {
            // kind from the first live user pointer of the type
            const char* kind = "unknown";
            const uint16_t pool = Rd<uint16_t>(pm, kMapPool);
            for (int s = 0; s < pool && t[k].user; ++s) {
                uint8_t* h = HeaderAt(pm, s);
                if (!(Rd<uint16_t>(h, kHdrStatus) & 1)) continue;
                const int hl = Rd<uint8_t>(h, kHdrLod), hx = Rd<int16_t>(h, kHdrX), hz = Rd<int16_t>(h, kHdrZ), d = hl - t[k].lod;
                if (d < 0 || d > 8) break;
                const long long ix = lm::UserIndex(hx << d, hz << d, hx, hz, hl, t[k].lod, t[k].sub, s);
                uint8_t* u = ix >= 0 ? Ptr(t[k].user, 8 * static_cast<size_t>(ix)) : nullptr;
                if (!u) continue;
                kind = KindOf(u, hx << d, hz << d, t[k].lod);
                break;
            }
            ts += std::string(k ? "," : "") + "{\"hash\":" + NameJson(t[k].hash) + ",\"lod\":" + Num(t[k].lod) + ",\"flags\":" + Num(t[k].flags) +
                  ",\"sub\":" + Num(t[k].sub) + ",\"user\":" + HexP(t[k].user) + ",\"back_ok\":" + (t[k].ok ? "true" : "false") + ",\"kind\":\"" + kind +
                  "\"}";
        }
        o += std::string(first ? "" : ",") + "{\"smap\":" + Num(static_cast<long long>(i)) + ",\"map\":" + Num(MapIndex(c, pm)) +
             ",\"system_ok\":" + (Ptr(sm, 0) == c.ss ? "true" : "false") + ",\"types\":[" + ts + "]}";
        first = false;
    }
    o += "],\"physics\":[";
    first = true;
    int nphys = 0;
    const int side = PhysSide();
    for (int z = 0; z < side; ++z) {
        for (int x = 0; x < side; ++x) {
            uint8_t* p = PhysTableEntry(x, z);
            if (!p) continue;
            ++nphys;
            const bool match = Rd<int>(p, kPhysX, -1) == x && Rd<int>(p, kPhysZ, -1) == z && Rd<int>(p, kPhysLod, -1) == 9;
            o += std::string(first ? "" : ",") + "{\"tx\":" + Num(x) + ",\"tz\":" + Num(z) + ",\"match\":" + (match ? "true" : "false") + ",\"p\":" + PhysJson(p) + "}";
            first = false;
        }
    }
    return o + "],\"physics_n\":" + Num(nphys) + "}";
}

std::string CollTreeJson(int x, int z);  // LT-3, below

std::string Probe(const Ctx& c, const lm::ProbeRequest& r) {
    const int L = r.lod, x = r.px, z = r.pz;
    std::string o = "{\"ok\":true," + Base(c) + ",\"lod\":" + Num(L) + ",\"x\":" + Num(x) + ",\"z\":" + Num(z) + ",\"world\":[" + F(static_cast<float>(r.wx)) + "," +
                    F(static_cast<float>(r.wz)) + "],\"patch_min\":[" + F(static_cast<float>(lm::PatchMin(x, L, OriginX()))) + "," + F(static_cast<float>(lm::PatchMin(z, L, OriginZ()))) +
                    "],\"size\":" + Num(1ll << L) + ",\"stream\":[";
    const uint8_t* data = nullptr;       // CPU data of the TerrainPatch user data
    const uint8_t* stream_map = nullptr; // the SPatchMap holding it
    bool first = true;
    for (size_t i = 0; c.ss && i < kSsMapCount; ++i) {
        uint8_t* sm = c.ss + kSsMaps + i * kSsMapSize;
        uint8_t* pm = Ptr(sm, kSmPatchMap);
        if (!pm) continue;
        const int hl = static_cast<int>(Rd<uint32_t>(pm, kMapLod));
        if (hl < L) continue;
        const int hx = x >> (hl - L), hz = z >> (hl - L);
        Type t[kMaxTypes];
        const int nt = Types(sm, t);
        bool any = false;
        for (int k = 0; k < nt; ++k) any |= t[k].lod == L;
        if (!any) continue;
        const int slot = FindSlot(pm, hx, hz);
        std::string e = std::string(first ? "" : ",") + "{\"smap\":" + Num(static_cast<long long>(i)) + ",\"map\":" + Num(MapIndex(c, pm)) +
                        ",\"name\":" + NameJson(Rd<uint32_t>(pm, kMapName)) + ",\"map_lod\":" + Num(hl);
        first = false;
        if (slot < 0) {
            o += e + ",\"header\":null,\"why\":\"no constructed header at " + Num(hx) + "," + Num(hz) + " (outside the window or not loaded)\"}";
            continue;
        }
        uint8_t* h = HeaderAt(pm, slot);
        e += ",\"header\":" + HeaderJson(h, slot) + ",\"types\":[";
        bool tf = true;
        for (int k = 0; k < nt; ++k) {
            if (t[k].lod != L) continue;
            const long long ix = lm::UserIndex(x, z, hx, hz, hl, L, t[k].sub, slot);
            uint8_t* u = ix >= 0 && t[k].user ? Ptr(t[k].user, 8 * static_cast<size_t>(ix)) : nullptr;
            const char* kind = KindOf(u, x, z, L);
            e += std::string(tf ? "" : ",") + "{\"hash\":" + NameJson(t[k].hash) + ",\"flags\":" + Num(t[k].flags) + ",\"sub\":" + Num(t[k].sub) +
                 ",\"index\":" + Num(ix) + ",\"u\":" + HexP(u) + ",\"kind\":\"" + kind + "\"";
            tf = false;
            if (!strcmp(kind, "terrain")) {
                e += ",\"terrain\":" + TerrainUJson(u);
                if (!data) data = Ptr(u, 0), stream_map = pm;
            } else if (!strcmp(kind, "physics")) {
                e += ",\"physics\":" + PhysJson(u);
            }
            e += "}";
        }
        o += e + "]}";
    }
    o += "]";
    o += ",\"data\":" + (data ? DataJson(data) : std::string("null"));
    // maps that depend on the stream map (render, vegetation...): their header for this patch
    o += ",\"dependents\":[";
    first = true;
    for (size_t i = 0; stream_map && i < kMapCount; ++i) {
        uint8_t* map = MapAt(c, i);
        const int nd = Rd<int>(map, kMapDepCount);
        bool dep = false;
        for (int k = 0; k < nd && k < 8; ++k) dep |= Ptr(map, kMapDeps + 8 * k) == stream_map;
        if (!dep) continue;
        const int ml = static_cast<int>(Rd<uint32_t>(map, kMapLod));
        o += std::string(first ? "" : ",") + "{\"map\":" + Num(static_cast<long long>(i)) + ",\"name\":" + NameJson(Rd<uint32_t>(map, kMapName)) +
             ",\"lod\":" + Num(ml) + ",\"bfbc\":" + HexP(Ptr(map, kMapBfbc));
        first = false;
        const int slot = ml >= L && ml - L <= 8 ? FindSlot(map, x >> (ml - L), z >> (ml - L)) : -1;
        o += ",\"header\":" + (slot >= 0 ? HeaderJson(HeaderAt(map, slot), slot) : std::string("null")) + "}";
    }
    o += "]";
    if (L == 9) {
        uint8_t* p = PhysTableEntry(x, z);
        o += ",\"physics_table\":" + PhysJson(p);
        if (p && data) o += std::string(",\"physics_shares_data\":") + (Ptr(p, 0) == data ? "true" : "false");
        o += ",\"collision_tree\":" + CollTreeJson(x, z);
    }
    return o + "}";
}

// --- the patch-system queue ---------------------------------------------------------------------------------------

struct Req {
    std::function<std::string(const Ctx&)> fn;
    std::string out;
    bool started = false, done = false;
};

std::mutex g_lock;
std::condition_variable g_cv;
std::deque<std::shared_ptr<Req>> g_queue;
std::atomic<int> g_pending{0};
std::atomic<bool> g_warned{false};

void CallReq(Req* r, const Ctx* c) { r->out = r->fn(*c); }

bool Guarded(Req* r, const Ctx* c) {
    __try {
        CallReq(r, c);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

std::string Run(std::function<std::string(const Ctx&)> fn, unsigned timeout_ms) {
    auto r = std::make_shared<Req>();
    r->fn = std::move(fn);
    std::unique_lock<std::mutex> l(g_lock);
    g_queue.push_back(r);
    ++g_pending;
    if (!g_cv.wait_for(l, std::chrono::milliseconds(timeout_ms), [&] { return r->done; })) {
        if (!r->started) {
            for (auto it = g_queue.begin(); it != g_queue.end(); ++it)
                if (*it == r) {
                    g_queue.erase(it);
                    --g_pending;
                    break;
                }
            return Error("timeout: the patch system did not update within " + Num(timeout_ms) +
                         " ms (loading screen, game paused in the background, or hot_reload's UpdatePatchSystem hook not installed)");
        }
        g_cv.wait(l, [&] { return r->done; });
    }
    return r->out;
}

std::wstring GameDir() {
    static std::wstring dir;
    if (dir.empty()) {
        wchar_t exe[MAX_PATH];
        GetModuleFileNameW(nullptr, exe, MAX_PATH);
        dir = exe;
        dir = dir.substr(0, dir.find_last_of(L'\\') + 1);
    }
    return dir;
}

// `[live_terrain] KEY` from jc3mod.ini, read per command (live): enabled (LT-0 probe), apply (LT-2 writes).

// --- LT-2: apply an LTP1 payload to the LOD 9 render data (LT §2, §6.1a) -----------------------------------------------------

constexpr uintptr_t kCreateTextureBuffer = 0x141958340, kDestroyTextureBuffer = 0x141952a40, kLockTbRegion = 0x141962690,
                    kUnlockTbRegion = 0x141962750, kBfbcSetBox = 0x141e3b340;
constexpr size_t kLmTerrainPs = 0xf60, kTpsCtx = 0x18, kTpsMaps = 0x30;
constexpr size_t kTctxContext = 0xf0, kTctxDevice = 0xf8, kTctxQuadMeta = 0x130;
constexpr size_t kHctxImmediate = 0x8020, kHctxMutex = 0x8028;
constexpr size_t kTbBuffer = 0x0, kTbSrv = 0x10, kTbCount = 0x38, kTbStride = 0x3c, kTbUsage = 0x44, kTbTag = 0x54;
constexpr size_t kMeshPositionsTb = 0x18, kMeshDisp = 0x30;  // in STerrainPatchMesh (U + 8)
// LT-5: m_MaterialData {HTexture_t*, w, h} (render handler 0x1410cb800: Create2DTexture "terrain_material_data", format 0x2a R32_UINT,
// from the CPU duplex map +0x1c0; stored at puVar5[0xd] = U + 0x68), DEFAULT like the displacement texture.
constexpr size_t kMeshMaterial = 0x60, kDataMaterial = 0x1c0;
constexpr size_t kDataPositionCount = 0x30, kDataQuadCount = 0x34, kDataDisp = 0x130;
constexpr uint32_t kPositionsFormat = 0x1c;  // the render handler's m_Format for the positions TB
constexpr uint32_t kPositionStride = 12;
constexpr uint64_t kDestroyFrames = 8;       // > the engine's own 5-frame unload grace (render update, header user state)
constexpr ULONGLONG kDestroyMinMs = 250;
constexpr size_t kMaxSaved = 32;             // patches whose pre-edit arrays `lt revert` keeps (~0.45 MB each)

struct TbParams {  // Graphics::SCreateTextureBufferParams (0x30, PDB; CreateTextureBuffer reads exactly these fields)
    uint32_t format;
    int32_t count;
    uint32_t usage;  // D3D11_USAGE
    uint32_t pool;   // 1 = staging
    uint32_t esram;
    uint32_t pad0;
    const void* data;
    const char* name;
    uint32_t stride;
    uint8_t flags;  // bit 0 structured
    uint8_t tag;
    uint8_t pad1[2];
};
static_assert(sizeof(TbParams) == 0x30, "SCreateTextureBufferParams");

using CreateTbFn = void* (*)(void* device, const TbParams* params);
using DestroyTbFn = void (*)(void* device, void* tb);
using LockRegionFn = void* (*)(void* hctx, void* tb, int lock_type, const uint32_t* region);
using UnlockRegionFn = void (*)(void* hctx, void* tb, const uint32_t* region);
using BfbcSetFn = void (*)(void* bfbc, uint16_t occludee, const float* mn, const float* mx);

bool SafeWrite(void* dst, const void* src, size_t n) {
    if (!dst) return false;
    __try {
        memcpy(dst, src, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void* CallCreateTb(void* dev, const TbParams* p) {
    __try {
        return reinterpret_cast<CreateTbFn>(ExeAddress(kCreateTextureBuffer))(dev, p);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

bool CallDestroyTb(void* dev, void* tb) {
    __try {
        reinterpret_cast<DestroyTbFn>(ExeAddress(kDestroyTextureBuffer))(dev, tb);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallBfbc(void* bfbc, uint16_t occludee, const float* bb) {
    __try {
        reinterpret_cast<BfbcSetFn>(ExeAddress(kBfbcSetBox))(bfbc, occludee, bb, bb + 3);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// UpdateSubresource on the engine's immediate context inside its lock (what UnlockTextureBufferRegion does).
bool UpdateGpu(const uint8_t* hctx, void* resource, const D3D11_BOX* box, const void* src, UINT row_pitch) {
    auto* dc = Rd<ID3D11DeviceContext*>(hctx, kHctxImmediate, nullptr);
    auto* cs = Rd<CRITICAL_SECTION*>(hctx, kHctxMutex, nullptr);
    if (!dc || !resource) return false;
    bool ok = true, entered = false;
    __try {
        if (cs) EnterCriticalSection(cs), entered = true;
        dc->UpdateSubresource(static_cast<ID3D11Resource*>(resource), 0, box, src, row_pitch, 0);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        ok = false;
    }
    if (entered) LeaveCriticalSection(cs);
    return ok;
}

// The patch's SQuadMetaData range, as Construct writes it: LockTextureBufferRegion (CPU shadow), fill, UnlockTextureBufferRegion
// (= UpdateSubresource of the range under the context lock).
bool UploadQuadMeta(void* hctx, void* tb, uint32_t first, const uint8_t* qinfos, uint32_t n) {
    const uint32_t region[2] = {first, n};
    uint8_t* dst = nullptr;
    __try {
        dst = static_cast<uint8_t*>(reinterpret_cast<LockRegionFn>(ExeAddress(kLockTbRegion))(hctx, tb, 5, region));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    bool ok = dst != nullptr;
    __try {
        for (uint32_t i = 0; ok && i < n; ++i) am::QuadMeta(qinfos + 24 * static_cast<size_t>(i), dst + 24 * static_cast<size_t>(i));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        ok = false;
    }
    __try {
        reinterpret_cast<UnlockRegionFn>(ExeAddress(kUnlockTbRegion))(hctx, tb, region);  // balances the lock count either way
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return ok;
}

// State below is touched only on the patch-system thread (OnPatchSystemUpdate).
struct OwnTb {  // a positions TB we made (DEFAULT usage): later applies update it in place
    const uint8_t* u;
    const uint8_t* data;
    void* tb;
};
struct Doomed {  // a swapped-out positions TB, destroyed once the render thread can no longer hold it
    void* tb;
    void* device;
    uint64_t frame;
    ULONGLONG t;
};
struct Saved {  // the arrays as they were before the first apply (for `lt revert`), and the CRCs of what we wrote last
    int x = 0, z = 0;
    const uint8_t* data = nullptr;
    std::vector<std::pair<std::string, std::vector<uint8_t>>> arrays;
    float bbox[6] = {};
    std::vector<std::pair<std::string, uint32_t>> applied;
};
std::vector<OwnTb> g_own;
std::deque<Doomed> g_doomed;
std::atomic<int> g_doomed_n{0};
std::atomic<uint64_t> g_frame{0};
std::vector<Saved> g_saved;
long long g_applies = 0, g_new_tbs = 0, g_destroyed = 0, g_destroy_faults = 0;

double NowMs() {
    LARGE_INTEGER f, t;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&t);
    return 1000.0 * static_cast<double>(t.QuadPart) / static_cast<double>(f.QuadPart);
}

std::string Ms(double v) {
    char b[32];
    snprintf(b, sizeof b, "%.3f", v);
    return b;
}

void ProcessDoomed(const uint8_t* ps) {
    if (g_doomed.empty() || !Rd<int>(ps, kPsJobDone)) return;  // destroy only while the patch job is idle, like the probe reads
    const uint64_t frame = g_frame.load();
    const ULONGLONG now = GetTickCount64();
    while (!g_doomed.empty() && frame - g_doomed.front().frame >= kDestroyFrames && now - g_doomed.front().t >= kDestroyMinMs) {
        const Doomed d = g_doomed.front();
        g_doomed.pop_front();
        if (CallDestroyTb(d.device, d.tb)) ++g_destroyed;
        else ++g_destroy_faults;
    }
    g_doomed_n = static_cast<int>(g_doomed.size());
}

struct Found {
    uint8_t* u = nullptr;     // STerrainStreamPatch
    uint8_t* data = nullptr;  // its CPU data
    uint8_t* hdr = nullptr;   // the stream map's header
    std::string why;
};

// The TerrainPatch user data of LOD L patch (x, z) (the same walk as `lt probe`).
Found FindTerrain(const Ctx& c, int L, int x, int z) {
    Found f;
    f.why = "no stream map holds a constructed LOD " + Num(L) + " TerrainPatch at " + Num(x) + "," + Num(z) +
            " (outside the camera's 8x8 CPU window, or not loaded)";
    for (size_t i = 0; c.ss && i < kSsMapCount; ++i) {
        uint8_t* sm = c.ss + kSsMaps + i * kSsMapSize;
        uint8_t* pm = Ptr(sm, kSmPatchMap);
        if (!pm) continue;
        const int hl = static_cast<int>(Rd<uint32_t>(pm, kMapLod));
        if (hl < L || hl - L > 8) continue;
        const int hx = x >> (hl - L), hz = z >> (hl - L);
        Type t[kMaxTypes];
        const int nt = Types(sm, t);
        int slot = -2;
        for (int k = 0; k < nt; ++k) {
            if (t[k].lod != L || !t[k].user) continue;
            if (slot == -2) slot = FindSlot(pm, hx, hz);
            if (slot < 0) break;
            const long long ix = lm::UserIndex(x, z, hx, hz, hl, L, t[k].sub, slot);
            uint8_t* u = ix >= 0 ? Ptr(t[k].user, 8 * static_cast<size_t>(ix)) : nullptr;
            if (strcmp(KindOf(u, x, z, L), "terrain")) continue;
            f.u = u, f.data = Ptr(u, 0), f.hdr = HeaderAt(pm, slot);
            return f;
        }
    }
    return f;
}

struct Arr {
    uint8_t* p = nullptr;
    uint32_t size = 0;
};

Arr LiveArr(const uint8_t* d, const std::string& n) {
    if (n == "primitives") {
        const int ni = Rd<int>(d, kDataCounts);
        return {Ptr(d, kDataPrims), ni > 0 ? static_cast<uint32_t>(ni / 3) * 16u : 0u};
    }
    if (n == "cull_buckets") {
        const uint32_t cn = Rd<uint32_t>(d, kDataCull + 8);
        return {Ptr(d, kDataCull), cn < 100000 ? cn * static_cast<uint32_t>(am::kCullBucketSize) : 0u};
    }
    for (const auto& a : kArrays)
        if (n == a.name) return {Ptr(d, a.off), Rd<uint32_t>(d, a.off + 8)};
    return {};
}

am::Live LiveOf(const uint8_t* d, const std::string& n) {
    am::Live l;
    const Arr a = LiveArr(d, n);
    if (a.p && a.size && a.size <= kMaxCrcBytes && CrcOf(a.p, a.size, &l.crc)) l.present = true, l.size = a.size;
    return l;
}

const char* const kLiveNames[] = {"positions", "displacement", "quad_infos", "primitives", "cull_buckets", "material_duplex"};

Saved* FindSaved(int x, int z) {
    for (auto& s : g_saved)
        if (s.x == x && s.z == z) return &s;
    return nullptr;
}

void DropSaved(int x, int z) {
    for (auto it = g_saved.begin(); it != g_saved.end(); ++it)
        if (it->x == x && it->z == z) return void(g_saved.erase(it));
}

// --- persistence: the last applied state per patch, re-applied when the patch streams in again ----------------------------------
// A patch that streams out and back in is rebuilt from its file. Kept = the five arrays + bbox as the last apply left them, and the
// CRCs of the file they were made on. The watcher (OnPatchSystemUpdate, patch job idle) finds each kept patch every frame; when it
// is (re)constructed (signature changed: CPU data pointer, transient id, positions TB) it classifies the live CRCs: == kept ->
// synced, == file -> re-apply through ApplyNow, else the file changed under the edit -> dropped (the file wins). Stored pointers are
// only compared, never dereferenced: every dereference uses what FindTerrain returned this frame.
constexpr size_t kMaxKept = 256;
constexpr size_t kMaxKeptBytes = 160u << 20;
constexpr int kMaxReapplyFails = 20;
constexpr size_t kWatchPerFrame = 64;
constexpr uint64_t kVerifyEvery = 30;  // hook calls between full-CRC checks of one live kept patch (catches a re-stream at equal pointers)

void CollForget(int x, int z);  // LT-3 (below): a patch that stops persisting stops re-applying its collision tree too
void CollClear();
std::string CollListJson();
void CollKeepPending(int x, int z, const am::PayloadArray& tree, long long stroke);  // F2 (below): a pending apply's tree waits for the ground
void CollArm(int x, int z, const uint8_t* d);                                       // F2: the ground is in (d = the CPU data it wrote)

struct Sig {
    const uint8_t* u = nullptr;
    const uint8_t* data = nullptr;
    uint32_t transient = 0;
    const void* pos_tb = nullptr;
    uint32_t pos_usage = 0;  // ours = 0 (DEFAULT); a re-streamed patch gets the engine's IMMUTABLE (1) one, even at a reused address
    bool operator==(const Sig& o) const {
        return u == o.u && data == o.data && transient == o.transient && pos_tb == o.pos_tb && pos_usage == o.pos_usage;
    }
};

struct Kept {
    int x = 0, z = 0;
    long long stroke = 0;
    am::Crcs file, latest;
    std::vector<std::pair<std::string, std::vector<uint8_t>>> arrays;
    float bbox[6] = {};
    Sig sig;
    const char* state = "live";  // live | unloaded | pending
    long long applies = 0, reapplies = 0, fails = 0;
    unsigned long long last_use = 0;
    std::string last_event;
    size_t bytes = 0;
    // F2: an `lt apply` that arrived while the patch was not loaded or not plainly constructed, not applied yet (file / latest = its base and
    // own CRCs, am::PendingCrcs; arrays empty). WatchOne applies it when the patch is constructed; any applied state clears it.
    std::shared_ptr<const am::Payload> pending;
};

std::vector<Kept> g_kept;
std::atomic<int> g_kept_n{0};
size_t g_kept_cursor = 0;
unsigned long long g_kept_clock = 0;
bool g_reapplying = false;
long long g_kept_dropped_file = 0, g_kept_dropped_synced = 0, g_kept_evicted = 0, g_kept_dropped_fails = 0, g_reapplies = 0;
long long g_pending_kept = 0, g_pending_applied = 0;  // F2: `lt apply`s kept pending; of them applied when their patch was constructed

Sig SigOf(const uint8_t* u, const uint8_t* d) {
    Sig s;
    s.u = u, s.data = d, s.transient = Rd<uint32_t>(d, kDataTransient), s.pos_tb = Ptr(u + kUMesh, kMeshPositionsTb);
    s.pos_usage = Rd<uint32_t>(static_cast<const uint8_t*>(s.pos_tb), kTbUsage, ~0u);  // pos_tb was just read from the live U
    return s;
}

am::Crcs LiveCrcs(const uint8_t* d) {
    am::Crcs v;
    for (const char* name : kLiveNames) {
        const am::Live l = LiveOf(d, name);
        if (l.present) v.emplace_back(name, l.crc);
    }
    return v;
}

Kept* FindKept(int x, int z) {
    for (auto& k : g_kept)
        if (k.x == x && k.z == z) return &k;
    return nullptr;
}

bool DropKept(int x, int z) {
    for (auto it = g_kept.begin(); it != g_kept.end(); ++it)
        if (it->x == x && it->z == z) {
            g_kept.erase(it);
            g_kept_n = static_cast<int>(g_kept.size());
            CollForget(x, z);
            return true;
        }
    return false;
}

size_t KeptBytes() {
    size_t n = 0;
    for (const auto& k : g_kept) n += k.bytes;
    return n;
}

void KeepWithinCaps(int x, int z);

// After a successful apply (not a revert): the patch's state as now live becomes its kept state. `pre` = the live CRCs before the
// apply: the file's when this is the first apply on this load of the patch.
void KeepAfterApply(int x, int z, const uint8_t* u, const uint8_t* d, const am::Crcs& pre, long long stroke) {
    Kept* k = FindKept(x, z);
    if (!k) {
        Kept n;
        n.x = x, n.z = z;
        g_kept.push_back(std::move(n));
        k = &g_kept.back();
        k->file = pre;
    } else if (k->sig.data != d && !g_reapplying) {
        k->file = pre;  // applied on a load the watcher had not seen yet: its live state is the base
    }
    k->stroke = stroke;
    k->arrays.clear();
    k->bytes = 0;
    for (const char* name : kLiveNames) {
        const Arr a = LiveArr(d, name);
        if (!a.p || !a.size || a.size > kMaxCrcBytes) continue;
        std::vector<uint8_t> v(a.size);
        if (!SafeRead(a.p, v.data(), v.size())) continue;
        k->bytes += v.size();
        k->arrays.emplace_back(name, std::move(v));
    }
    k->latest.clear();
    for (const auto& a : k->arrays) k->latest.emplace_back(a.first, lm::Crc32(0, a.second.data(), a.second.size()));
    SafeRead(d, k->bbox, sizeof k->bbox);
    k->sig = SigOf(u, d);
    k->state = "live";
    k->fails = 0;
    k->pending.reset();  // (a pending payload of this patch is applied, or a newer apply replaced it)
    k->last_use = ++g_kept_clock;
    if (g_reapplying) ++k->reapplies, k->last_event = "re-applied after stream-in";
    else ++k->applies, k->last_event = "applied";
    KeepWithinCaps(x, z);
}

// caps: evict the least recently applied (never the entry of patch x, z, the one just written or kept)
void KeepWithinCaps(int x, int z) {
    for (;;) {
        std::vector<unsigned long long> use;
        for (const auto& e : g_kept) use.push_back(e.x == x && e.z == z ? ~0ull : e.last_use);
        const int i = am::EvictIndex(use, g_kept.size(), kMaxKept, KeptBytes(), kMaxKeptBytes);
        if (i < 0 || (g_kept[i].x == x && g_kept[i].z == z)) break;
        LOG("live_terrain: persist: evicted (%d,%d) (store full: %zu patches, %zu MB)", g_kept[i].x, g_kept[i].z, g_kept.size(), KeptBytes() >> 20);
        CollForget(g_kept[i].x, g_kept[i].z);
        g_kept.erase(g_kept.begin() + i);
        ++g_kept_evicted;
    }
    g_kept_n = static_cast<int>(g_kept.size());
}

long long PendingCount() {
    long long n = 0;
    for (const auto& k : g_kept) n += k.pending ? 1 : 0;
    return n;
}

std::string CrcsJson(const am::Crcs& v) {
    std::string o = "{";
    for (size_t i = 0; i < v.size(); ++i) o += (i ? ",\"" : "\"") + v[i].first + "\":\"" + Hex(v[i].second, 8) + "\"";
    return o + "}";
}

std::string PersistTotals() {
    return "\"kept\":" + Num(static_cast<long long>(g_kept.size())) + ",\"bytes\":" + Num(static_cast<long long>(KeptBytes())) +
           ",\"cap\":{\"patches\":" + Num(static_cast<long long>(kMaxKept)) + ",\"bytes\":" + Num(static_cast<long long>(kMaxKeptBytes)) +
           "},\"reapplies\":" + Num(g_reapplies) + ",\"dropped_file_changed\":" + Num(g_kept_dropped_file) + ",\"dropped_synced\":" + Num(g_kept_dropped_synced) + ",\"dropped_fails\":" +
           Num(g_kept_dropped_fails) + ",\"evicted\":" + Num(g_kept_evicted) + ",\"pending\":" + Num(PendingCount()) + ",\"pending_kept\":" +
           Num(g_pending_kept) + ",\"pending_applied\":" + Num(g_pending_applied);
}

std::string PersistList() {
    std::string o = "{\"ok\":true," + PersistTotals() + ",\"collision\":" + CollListJson() + ",\"patches\":[";
    for (size_t i = 0; i < g_kept.size(); ++i) {
        const Kept& k = g_kept[i];
        o += std::string(i ? "," : "") + "{\"lod\":9,\"x\":" + Num(k.x) + ",\"z\":" + Num(k.z) + ",\"stroke\":" + Num(k.stroke) + ",\"state\":\"" +
             k.state + "\",\"applies\":" + Num(k.applies) + ",\"reapplies\":" + Num(k.reapplies) + ",\"fails\":" + Num(k.fails) +
             ",\"bytes\":" + Num(static_cast<long long>(k.bytes)) + ",\"base\":" + CrcsJson(k.file) + ",\"kept\":" + CrcsJson(k.latest) +
             ",\"data\":" + HexP(k.sig.data) + ",\"pending\":" + (k.pending ? "true" : "false") + ",\"last_event\":" + Q(k.last_event) + "}";
    }
    return o + "]}";
}

std::string NameList(const std::vector<std::string>& v) {
    std::string o = "[";
    for (size_t i = 0; i < v.size(); ++i) o += (i ? "," : "") + Q(v[i]);
    return o + "]";
}

std::string Refused(const am::Payload& p, bool revert, double t0, const std::string& why) {
    LOG("live_terrain: %s (%d,%d) refused: %s", revert ? "revert" : "apply", p.x, p.z, why.c_str());
    return "{\"ok\":false,\"lod\":" + Num(p.lod) + ",\"x\":" + Num(p.x) + ",\"z\":" + Num(p.z) + ",\"stroke\":" + Num(p.stroke) +
           ",\"revert\":" + (revert ? "true" : "false") + ",\"applied\":[],\"refused\":" + Q(why) + ",\"error\":" + Q(why) + ",\"ms\":" +
           Ms(NowMs() - t0) + "}";
}

// One payload, on the patch-system thread with the patch job idle. Validates everything first (nothing is written on a refusal),
// then the CPU arrays, then the GPU copies. revert = the payload is a saved base (the store is not touched then). applied_data = the
// patch's CPU data pointer when everything was written (LT-3 checks the physics patch shares it). waits (F2): given, a patch that is not
// loaded or not plainly constructed is not refused (nor logged as one): *waits = true and the reason is returned, for the caller to keep
// the payload pending.
std::string ApplyNow(const Ctx& c, const am::Payload& p, bool revert, const uint8_t** applied_data = nullptr, bool* waits = nullptr) {
    const double t0 = NowMs();
    auto refuse = [&](const std::string& why) { return Refused(p, revert, t0, why); };
    auto wait = [&](const std::string& why) {
        if (!waits) return refuse(why);
        *waits = true;
        return why;
    };
    if (p.lod != 9) return refuse("LOD " + Num(p.lod) + ": LT-2 applies LOD 9 only (LOD 10-12 = the settle step, LT-5)");
    const Found f = FindTerrain(c, 9, p.x, p.z);
    if (!f.u || !f.data) return wait(f.why);
    const uint16_t st = Rd<uint16_t>(f.hdr, kHdrStatus);
    if (!(st & 1) || (st & 0x86))
        return wait("stream header status " + Hex(st, 4) + ": not plainly constructed (being built, destroyed or flagged for delete)");
    if (Rd<int>(f.u, kUState) != 3) return wait("terrain user data state " + Num(Rd<int>(f.u, kUState)) + " (3 = GPU data created)");
    const uint8_t* d = f.data;
    if (Rd<uint32_t>(d, kDataState) != 0) return wait("CPU data state " + Num(Rd<uint32_t>(d, kDataState)) + " (0 = ready)");
    uint8_t* tps = Ptr(c.lm, kLmTerrainPs);
    uint8_t* tctx = Ptr(tps, kTpsCtx);
    uint8_t* hctx = Ptr(tctx, kTctxContext);
    uint8_t* dev = Ptr(tctx, kTctxDevice);
    if (!tps || !tctx || !hctx || !dev || !Ptr(hctx, kHctxImmediate))
        return refuse("graphics handles not found (STerrainPatchSystem " + HexP(tps) + ", ctx " + HexP(tctx) + ", HContext " + HexP(hctx) +
                      ", HDevice " + HexP(dev) + ")");

    std::vector<am::PlanItem> plan;
    std::string why;
    if (!am::MakePlan(p, [&](const std::string& n) { return LiveOf(d, n); }, &plan, &why)) return refuse(why);
    const am::Crcs pre = LiveCrcs(d);  // the base of the kept state when this is the first apply on this load
    auto to_apply = [&](const char* name) -> const am::PayloadArray* {
        for (const auto& it : plan)
            if (it.act == am::Act::kApply && p.arrays[it.index].name == name) return &p.arrays[it.index];
        return nullptr;
    };
    const am::PayloadArray* disp = to_apply("displacement");
    const am::PayloadArray* pos = to_apply("positions");
    const am::PayloadArray* qi = to_apply("quad_infos");
    const am::PayloadArray* cull = to_apply("cull_buckets");
    float live_bb[6] = {};
    SafeRead(d, live_bb, sizeof live_bb);
    const bool bbox_write = p.has_bbox && memcmp(live_bb, p.bbox, sizeof live_bb) != 0;

    // GPU-side checks (still nothing written)
    uint8_t* mesh = f.u + kUMesh;
    const uint32_t dw = Rd<uint32_t>(d, kDataDisp + 0x18), dh = Rd<uint32_t>(d, kDataDisp + 0x1c), dsl = Rd<uint32_t>(d, kDataDisp + 0x20);
    uint8_t* disp_res = Ptr(Ptr(mesh, kMeshDisp), 0);
    if (disp && (!disp_res || Rd<uint32_t>(mesh, kMeshDisp + 8) != dw || Rd<uint32_t>(mesh, kMeshDisp + 12) != dh || dsl > 1 ||
                 static_cast<uint64_t>(dw) * dh * 2 != disp->size))
        return refuse("displacement: GPU texture " + HexP(disp_res) + " " + Num(Rd<uint32_t>(mesh, kMeshDisp + 8)) + "x" +
                      Num(Rd<uint32_t>(mesh, kMeshDisp + 12)) + " does not match the CPU map " + Num(dw) + "x" + Num(dh) + " (" + Num(dsl) + " slices)");
    const am::PayloadArray* mat = to_apply("material_duplex");
    const uint32_t mw = Rd<uint32_t>(d, kDataMaterial + 0x18), mh = Rd<uint32_t>(d, kDataMaterial + 0x1c);
    uint8_t* mat_res = Ptr(Ptr(mesh, kMeshMaterial), 0);
    if (mat && (!mat_res || Rd<uint32_t>(mesh, kMeshMaterial + 8) != mw || Rd<uint32_t>(mesh, kMeshMaterial + 12) != mh ||
                static_cast<uint64_t>(mw) * mh * 4 != mat->size))
        return refuse("material_duplex: GPU texture " + HexP(mat_res) + " " + Num(Rd<uint32_t>(mesh, kMeshMaterial + 8)) + "x" +
                      Num(Rd<uint32_t>(mesh, kMeshMaterial + 12)) + " does not match the CPU map " + Num(mw) + "x" + Num(mh));
    uint8_t* pos_tb = Ptr(mesh, kMeshPositionsTb);
    const uint32_t np = Rd<uint32_t>(d, kDataPositionCount);
    if (pos && (!pos_tb || Rd<uint32_t>(pos_tb, kTbCount) != np || Rd<uint32_t>(pos_tb, kTbStride) != kPositionStride ||
                static_cast<uint64_t>(np) * kPositionStride != pos->size))
        return refuse("positions: GPU buffer " + HexP(pos_tb) + " (count " + Num(Rd<uint32_t>(pos_tb, kTbCount)) + ", stride " +
                      Num(Rd<uint32_t>(pos_tb, kTbStride)) + ") does not match " + Num(np) + " positions");
    const uint32_t nq = Rd<uint32_t>(f.u, kUNumQuads);
    uint8_t* qm_tb = Ptr(tctx, kTctxQuadMeta);
    if (qi && (nq != Rd<uint32_t>(d, kDataQuadCount) || static_cast<uint64_t>(nq) * 24 != qi->size || nq > am::kQuadMetaPerPatch || !qm_tb))
        return refuse("quad_infos: " + Num(nq) + " quads in the user data, " + Num(Rd<uint32_t>(d, kDataQuadCount)) + " in the CPU data, payload " +
                      Num(static_cast<long long>(qi->size / 24)) + ", SQuadMetaData TB " + HexP(qm_tb));
    if (cull && cull->size % am::kCullBucketSize) return refuse("cull_buckets: size is not a multiple of 18");
    uint8_t* rmap = Ptr(tps, kTpsMaps);  // m_TerrainPatchMap[0] = render map LOD 9
    uint8_t* rhdr = nullptr;
    if (rmap && MapIndex(c, rmap) >= 0 && Rd<uint32_t>(rmap, kMapLod) == 9) {
        const int rs = FindSlot(rmap, p.x, p.z);
        if (rs >= 0) rhdr = HeaderAt(rmap, rs);
    }

    // pre-edit copy for `lt revert` (first apply on this patch, or the patch changed under the last one)
    std::string saved = "-";
    if (!revert) {
        Saved* s = FindSaved(p.x, p.z);
        bool keep = s && s->data == d;
        for (size_t k = 0; keep && k < s->applied.size(); ++k) keep = LiveOf(d, s->applied[k].first).crc == s->applied[k].second;
        if (keep) saved = "kept";
        else {
            if (s) DropSaved(p.x, p.z);
            if (g_saved.size() >= kMaxSaved) saved = "full (no revert for this patch)";
            else {
                Saved n;
                n.x = p.x, n.z = p.z, n.data = d;
                memcpy(n.bbox, live_bb, sizeof n.bbox);
                bool ok = true;
                for (const char* name : kLiveNames) {
                    const Arr a = LiveArr(d, name);
                    if (!a.p || !a.size || a.size > kMaxCrcBytes) continue;
                    std::vector<uint8_t> v(a.size);
                    ok &= SafeRead(a.p, v.data(), v.size());
                    n.arrays.emplace_back(name, std::move(v));
                }
                if (!ok) return refuse("could not read the live arrays (SEH); nothing was written");
                g_saved.push_back(std::move(n));
                saved = "new";
            }
        }
    }

    // CPU writes (the arrays collision and the render update read)
    std::vector<std::string> applied, unchanged;
    std::string ignored = "[";
    for (const auto& it : plan) {
        const std::string& n = p.arrays[it.index].name;
        if (it.act == am::Act::kUnchanged) unchanged.push_back(n);
        if (it.act == am::Act::kIgnored) ignored += std::string(ignored.size() > 1 ? "," : "") + "{\"name\":" + Q(n) + ",\"why\":" + Q(it.note) + "}";
    }
    ignored += "]";
    size_t r0 = 0, r1 = 0, m0 = 0, m1 = 0;
    bool rows = false, mrows = false;
    std::string fault;
    for (const auto& it : plan) {
        if (it.act != am::Act::kApply) continue;
        const am::PayloadArray& a = p.arrays[it.index];
        const Arr live = LiveArr(d, a.name);
        bool ok;
        if (&a == mat) {
            std::vector<uint8_t> cur(live.size);
            ok = SafeRead(live.p, cur.data(), cur.size());
            if (ok) mrows = am::ChangedRows(cur.data(), a.bytes, static_cast<size_t>(mw) * 4, mh, &m0, &m1);
            ok = ok && SafeWrite(live.p, a.bytes, a.size);
        } else if (&a == disp || &a == cull) {
            std::vector<uint8_t> cur(live.size);
            ok = SafeRead(live.p, cur.data(), cur.size());
            if (ok && &a == disp) {  // the GPU box covers the rows that differ from the game's copy
                rows = am::ChangedRows(cur.data(), a.bytes, static_cast<size_t>(dw) * 2, dh, &r0, &r1);
                ok = SafeWrite(live.p, a.bytes, a.size);
            }
            if (ok && &a == cull) {
                const auto merged = am::MergedCullBuckets(cur.data(), a.bytes, a.size / am::kCullBucketSize);
                ok = SafeWrite(live.p, merged.data(), merged.size());
            }
        } else {
            ok = SafeWrite(live.p, a.bytes, a.size);
        }
        if (!ok) {
            fault = "fault while writing " + a.name + " (SEH)";
            break;
        }
        applied.push_back(a.name);
    }
    if (fault.empty() && bbox_write) {
        if (SafeWrite(const_cast<uint8_t*>(d), p.bbox, sizeof p.bbox)) applied.push_back("bbox");
        else fault = "fault while writing bbox (SEH)";
    }
    const bool cpu_written = fault.empty();  // the surface contacts sample is the payload's now (LT-3 follows even if a GPU step faults)

    // GPU copies
    std::string gpu_disp = "null", gpu_pos = "\"none\"", gpu_bfbc = "null";
    long long gpu_qm = 0;
    if (fault.empty() && disp && rows) {
        const D3D11_BOX box = {0, static_cast<UINT>(r0), 0, dw, static_cast<UINT>(r1 + 1), 1};
        if (UpdateGpu(hctx, disp_res, &box, disp->bytes + r0 * dw * 2, dw * 2)) gpu_disp = "[" + Num(static_cast<long long>(r0)) + "," + Num(static_cast<long long>(r1)) + "]";
        else fault = "fault in UpdateSubresource (displacement)";
    }
    std::string gpu_mat = "null";
    if (fault.empty() && mat && mrows) {
        const D3D11_BOX box = {0, static_cast<UINT>(m0), 0, mw, static_cast<UINT>(m1 + 1), 1};
        if (UpdateGpu(hctx, mat_res, &box, mat->bytes + m0 * mw * 4, mw * 4)) gpu_mat = "[" + Num(static_cast<long long>(m0)) + "," + Num(static_cast<long long>(m1)) + "]";
        else fault = "fault in UpdateSubresource (material)";
    }
    if (fault.empty() && pos) {
        OwnTb* own = nullptr;
        for (auto& o : g_own)
            if (o.u == f.u) own = &o;
        if (own && own->tb == pos_tb && own->data == d && Rd<uint32_t>(pos_tb, kTbUsage, 1) == 0) {
            if (UpdateGpu(hctx, Ptr(pos_tb, kTbBuffer), nullptr, pos->bytes, 0)) gpu_pos = "\"in_place\"";
            else fault = "fault in UpdateSubresource (positions)";
        } else {
            // the engine's buffer is IMMUTABLE: a DEFAULT one with the new data replaces it (later applies update that in place);
            // the old one is destroyed after kDestroyFrames, past the engine's own grace for the render thread
            TbParams prm = {};
            prm.format = kPositionsFormat, prm.count = static_cast<int32_t>(np), prm.usage = 0, prm.data = pos->bytes;
            prm.name = "RenderBlockTerrain", prm.stride = kPositionStride, prm.flags = 1, prm.tag = Rd<uint8_t>(pos_tb, kTbTag);
            void* ntb = CallCreateTb(dev, &prm);
            if (!ntb || !Ptr(static_cast<uint8_t*>(ntb), kTbBuffer) || !Ptr(static_cast<uint8_t*>(ntb), kTbSrv)) {
                if (ntb) CallDestroyTb(dev, ntb);
                fault = "positions: CreateTextureBuffer failed (the GPU keeps the old positions; CPU arrays are written)";
            } else if (!SafeWrite(mesh + kMeshPositionsTb, &ntb, sizeof ntb)) {
                CallDestroyTb(dev, ntb);
                fault = "fault while swapping the positions buffer (SEH)";
            } else {
                g_doomed.push_back({pos_tb, dev, g_frame.load(), GetTickCount64()});
                g_doomed_n = static_cast<int>(g_doomed.size());
                if (own) *own = {f.u, d, ntb};
                else g_own.push_back({f.u, d, ntb});
                ++g_new_tbs;
                gpu_pos = "\"new_tb\"";
            }
        }
    }
    if (fault.empty() && qi) {
        if (UploadQuadMeta(hctx, qm_tb, am::QuadMetaSlot(p.x, p.z) * am::kQuadMetaPerPatch, qi->bytes, nq)) gpu_qm = nq;
        else fault = "fault while uploading SQuadMetaData";
    }
    if (fault.empty() && bbox_write) {
        if (rhdr && CallBfbc(Ptr(rmap, kMapBfbc), Rd<uint16_t>(rhdr, kHdrOccludee), p.bbox)) gpu_bfbc = Num(Rd<uint16_t>(rhdr, kHdrOccludee));
        else if (rhdr) fault = "fault in the BFBC box setter";
    }

    // what is live now, for the next apply / revert
    if (!revert)
        if (Saved* s = FindSaved(p.x, p.z)) {
            s->applied.clear();
            for (const char* name : kLiveNames)
                if (LiveArr(d, name).p) s->applied.emplace_back(name, LiveOf(d, name).crc);
        }
    std::string persist = "null";
    if (cpu_written && !g_reapplying) StampEdit(p.lod, p.x, p.z);
    if (!revert && fault.empty()) {
        KeepAfterApply(p.x, p.z, f.u, d, pre, p.stroke);
        if (const Kept* k = FindKept(p.x, p.z))
            persist = "{\"kept\":true,\"applies\":" + Num(k->applies) + ",\"reapplies\":" + Num(k->reapplies) + ",\"base\":" + CrcsJson(k->file) + "}";
    }
    ++g_applies;
    if (applied_data && cpu_written) *applied_data = d;
    static bool logged = false;
    if (!logged) logged = true, LOG("live_terrain: first apply (%d,%d): %zu arrays", p.x, p.z, applied.size());
    if (!fault.empty()) LOG("live_terrain: apply (%d,%d): %s", p.x, p.z, fault.c_str());
    return std::string("{\"ok\":") + (fault.empty() ? "true" : "false") + ",\"lod\":9,\"x\":" + Num(p.x) + ",\"z\":" + Num(p.z) +
           ",\"stroke\":" + Num(p.stroke) + ",\"revert\":" + (revert ? "true" : "false") + ",\"applied\":" + NameList(applied) +
           ",\"unchanged\":" + NameList(unchanged) + ",\"ignored\":" + ignored + ",\"refused\":null" +
           (fault.empty() ? std::string() : ",\"error\":" + Q(fault + "; applied lists what was written before it")) +
           ",\"gpu\":{\"displacement_rows\":" + gpu_disp + ",\"material_rows\":" + gpu_mat + ",\"positions\":" + gpu_pos + ",\"quad_meta\":" + Num(gpu_qm) + ",\"bfbc\":" +
           gpu_bfbc + ",\"render_header\":" + (rhdr ? "true" : "false") + "},\"saved\":" + Q(saved) + ",\"persist\":" + persist + ",\"pending_destroy\":" +
           Num(static_cast<long long>(g_doomed.size())) + ",\"totals\":{\"applies\":" + Num(g_applies) + ",\"new_tbs\":" + Num(g_new_tbs) +
           ",\"destroyed\":" + Num(g_destroyed) + ",\"destroy_faults\":" + Num(g_destroy_faults) + "},\"u\":" + HexP(f.u) + ",\"data\":" +
           HexP(d) + ",\"ms\":" + Ms(NowMs() - t0) + "}";
}

// `lt revert PX PZ`: the saved pre-edit arrays, applied with base = what the last apply wrote.
std::string RevertNow(const Ctx& c, int x, int z) {
    am::Payload p;
    p.lod = 9, p.x = x, p.z = z, p.stroke = -1;
    const double t0 = NowMs();
    Saved* s = FindSaved(x, z);
    if (!s) return Refused(p, true, t0, "nothing saved for this patch (no apply since it streamed in, or the store was full)");
    const Found f = FindTerrain(c, 9, x, z);
    if (f.data && f.data != s->data) {
        DropSaved(x, z);
        return Refused(p, true, t0, "the patch was re-streamed since the apply: it shows its file again (nothing to revert)");
    }
    for (const auto& a : s->arrays) {
        am::PayloadArray pa;
        pa.name = a.first, pa.size = a.second.size(), pa.bytes = a.second.data();
        pa.crc = lm::Crc32(0, pa.bytes, a.second.size());
        for (const auto& b : s->applied)
            if (b.first == a.first) pa.has_base = true, pa.base = b.second;
        if (!pa.has_base) pa.has_base = true, pa.base = pa.crc;  // never written: must still be the saved one
        p.arrays.push_back(pa);
    }
    p.has_bbox = true;
    memcpy(p.bbox, s->bbox, sizeof p.bbox);
    std::string r = ApplyNow(c, p, true);
    if (!r.compare(0, 10, "{\"ok\":true") && DropKept(x, z))  // reverted: the edit no longer persists
        r.insert(r.size() - 1, ",\"persist_dropped\":true");
    return r;
}

// F2 (rl8-settle.md §10): `lt apply` on a patch that is not loaded or not plainly constructed (a settle's restream rebuilding it). The
// payload is kept as a pending entry instead of refused, as `rl set` keeps a not_loaded piece and `veg set` a pending block (review2 #3):
// WatchOne applies it when the patch is constructed, judged by kept_rule::Decide like any kept edit on a fresh instance. Its collision
// tree waits in the collision store until that ground apply is in. Replaces any entry of the patch. Patch-system thread.
std::string KeepPending(const std::shared_ptr<const am::Payload>& p, const std::string& why) {
    const double t0 = NowMs();
    Kept* k = FindKept(p->x, p->z);
    if (!k) {
        g_kept.push_back(Kept{});
        k = &g_kept.back();
        k->x = p->x, k->z = p->z;
    }
    am::PendingCrcs(*p, kLiveNames, sizeof kLiveNames / sizeof kLiveNames[0], &k->file, &k->latest);
    k->stroke = p->stroke;
    k->arrays.clear();
    k->bytes = p->raw.size();
    k->sig = Sig{};
    k->state = "pending";
    k->fails = 0;
    k->pending = p;
    k->last_use = ++g_kept_clock;
    k->last_event = "pending: " + why;
    ++g_pending_kept;
    for (const auto& a : p->arrays)
        if (a.name == cm::kTreeArray) CollKeepPending(p->x, p->z, a, p->stroke);
    KeepWithinCaps(p->x, p->z);
    LOG("live_terrain: apply (%d,%d) kept pending (stroke %lld): %s", p->x, p->z, p->stroke, why.c_str());
    return "{\"ok\":true,\"pending\":true,\"lod\":9,\"x\":" + Num(p->x) + ",\"z\":" + Num(p->z) + ",\"stroke\":" + Num(p->stroke) +
           ",\"revert\":false,\"applied\":[],\"refused\":null,\"why\":" + Q("kept: applied when the patch is constructed (" + why + ")") +
           ",\"persist\":{\"kept\":true,\"state\":\"pending\",\"totals\":{" + PersistTotals() + "}},\"ms\":" + Ms(NowMs() - t0) + "}";  // (totals
           // nested: their "pending" count must not shadow the reply's "pending": true)
}

// One kept patch, on the watcher's turn (patch job idle). `verify` = compare CRCs even when the signature is unchanged.
void WatchOne(const Ctx& c, size_t i, bool verify) {
    Kept& k = g_kept[i];
    const Found f = FindTerrain(c, 9, k.x, k.z);
    if (!f.u || !f.data) {
        if (strcmp(k.state, "unloaded")) {
            k.state = "unloaded", k.sig = Sig{};
            if (!k.pending) k.last_event = "streamed out";  // (a pending entry keeps its reason: it waits for the stream-in)
            DropSaved(k.x, k.z);  // the revert copy belonged to that load; the file is what streams in
        }
        return;
    }
    const uint16_t st = Rd<uint16_t>(f.hdr, kHdrStatus);
    if (!(st & 1) || (st & 0x86) || Rd<int>(f.u, kUState) != 3 || Rd<uint32_t>(f.data, kDataState) != 0) {
        k.state = "pending";  // constructing (GPU data not made yet) or being destroyed: next frame
        return;
    }
    const Sig sig = SigOf(f.u, f.data);
    if (sig == k.sig && !verify) return;
    const am::Crcs live = LiveCrcs(f.data);
    // fresh = a new instance: our own applies re-record the signature (KeepAfterApply), so only a stream-in changes it (a pending entry
    // has none: it never saw this load)
    const bool was_pending = static_cast<bool>(k.pending);
    switch (am::Classify(live, k.file, k.latest, !(sig == k.sig))) {
        case am::Stream::kNone:
            k.sig = sig, k.state = "live";
            return;
        case am::Stream::kSynced: {  // review #4's rule (rl6 §11): the registry holds only what the files lack
            if (was_pending)
                LOG("live_terrain: pending apply (%d,%d) dropped: the patch was constructed holding the payload already (the installed "
                    "file has it)", k.x, k.z);
            else
                LOG("live_terrain: persist: (%d,%d) done: it streamed in holding the kept edit (the installed file has it): entry dropped",
                    k.x, k.z);
            ++g_kept_dropped_synced;
            const int x = k.x, z = k.z;
            DropKept(x, z);  // (its collision tree too: the file's tree came with the file)
            return;
        }
        case am::Stream::kDrop: {
            if (was_pending)
                LOG("live_terrain: pending apply (%d,%d) dropped: the patch was constructed from another file than the payload's base (the "
                    "file wins; the next edit's payload is read from it)", k.x, k.z);
            else
                LOG("live_terrain: persist: (%d,%d) dropped: the patch holds neither the kept edit nor its base file (a new file was "
                    "installed; the file wins)", k.x, k.z);
            ++g_kept_dropped_file;
            const int x = k.x, z = k.z;
            DropKept(x, z);
            return;
        }
        case am::Stream::kReapply: break;
    }
    const int x = k.x, z = k.z;
    const double t0 = NowMs();
    const uint8_t* data = nullptr;  // the CPU data written: a waiting collision tree of this patch goes in after it (CollArm)
    std::string r;
    long long stroke = k.stroke;
    if (was_pending) {  // F2: the payload as it came (its base CRCs decide in MakePlan, as for a command); not a re-apply: its base is this load
        const std::shared_ptr<const am::Payload> pp = k.pending;
        r = ApplyNow(c, *pp, false, &data);
    } else {
        // re-apply: a self-contained payload (ApplyNow rewrites the kept copy at its end)
        auto p = std::make_shared<am::Payload>();
        p->lod = 9, p->x = k.x, p->z = k.z, p->stroke = k.stroke;
        size_t total = 0;
        for (const auto& a : k.arrays) total += a.second.size();
        p->raw.reserve(total);
        for (const auto& a : k.arrays) {
            am::PayloadArray pa;
            pa.name = a.first, pa.offset = p->raw.size(), pa.size = a.second.size();
            p->raw.insert(p->raw.end(), a.second.begin(), a.second.end());
            uint32_t b = 0;
            pa.has_base = am::Find(k.file, a.first, &b), pa.base = b;
            p->arrays.push_back(pa);
        }
        for (auto& pa : p->arrays) pa.bytes = p->raw.data() + pa.offset, pa.crc = lm::Crc32(0, pa.bytes, static_cast<size_t>(pa.size));
        p->has_bbox = true;
        memcpy(p->bbox, k.bbox, sizeof p->bbox);
        g_reapplying = true;
        r = ApplyNow(c, *p, false, &data);
        g_reapplying = false;
    }
    if (!r.compare(0, 10, "{\"ok\":true")) {
        if (was_pending) {
            ++g_pending_applied;
            if (Kept* kk = FindKept(x, z)) kk->last_event = "applied when the patch was constructed (a pending lt apply)";
            LOG("live_terrain: pending apply (%d,%d) applied on construction (stroke %lld, %.2f ms)", x, z, stroke, NowMs() - t0);
        } else {
            ++g_reapplies;
            LOG("live_terrain: persist: re-applied (%d,%d) after stream-in (stroke %lld, %.2f ms)", x, z, stroke, NowMs() - t0);
        }
        if (data) CollArm(x, z, data);
        return;
    }
    Kept* kk = FindKept(x, z);  // ApplyNow may have evicted / moved entries
    if (!kk) return;
    kk->state = "pending", kk->last_event = "re-apply failed: " + r.substr(0, 300);
    if (++kk->fails >= kMaxReapplyFails) {
        LOG("live_terrain: persist: (%d,%d) dropped after %d failed re-applies: %s", x, z, kMaxReapplyFails, r.substr(0, 200).c_str());
        ++g_kept_dropped_fails;
        DropKept(x, z);
    }
}

void WatchKept(const Ctx& c) {
    if (g_kept.empty()) return;
    const uint64_t frame = g_frame.load();
    const size_t n = g_kept.size() < kWatchPerFrame ? g_kept.size() : kWatchPerFrame;
    // one entry per kVerifyEvery frames gets a full CRC check (a re-stream at equal pointers), the rest a signature check
    const size_t verify = frame % kVerifyEvery == 0 ? static_cast<size_t>(frame / kVerifyEvery) % g_kept.size() : SIZE_MAX;
    for (size_t step = 0; step < n && !g_kept.empty(); ++step) {
        const size_t i = (g_kept_cursor + step) % g_kept.size();
        const size_t before = g_kept.size();
        WatchOne(c, i, i == verify);
        if (g_kept.size() < before) break;  // an entry was dropped: indexes moved, go on next frame
    }
    if (!g_kept.empty()) g_kept_cursor = (g_kept_cursor + n) % g_kept.size();
}

bool WatchGuarded(const Ctx* c) {
    __try {
        WatchKept(*c);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// The persistence watcher's frame: only while the patch job is idle (never waits for it), with the probe's checks.
void Watch(uint8_t* ps) {
    if (!ps || !Rd<int>(ps, kPsJobDone)) return;
    Ctx c;
    c.ps = ps;
    c.lm = Rd<uint8_t*>(reinterpret_cast<uint8_t*>(ExeAddress(kLandscapeManager)), 0, nullptr);
    if (!c.lm || Ptr(c.lm, kLmPatchSystem) != c.ps || !FindStreamSystem(&c)) return;
    static bool faulted = false;
    if (!WatchGuarded(&c) && !faulted) faulted = true, LOG("live_terrain: persist: fault in the stream-in watcher (SEH); kept payloads stay");
}

// --- LT-3: collision follows the edit (the Havok tree of the LOD 9 physics patch; LT §3) --------------------------------------------
// Contacts and rays sample the CPU arrays LT-2 writes; what does not follow by itself is the midphase tree (leaf boxes) and the body's
// broadphase box. The payload's `collision_tree` (terrain_physics.tree_bytes of the build's refit: grows only, structure untouched, root
// in 8 m steps) is written over the loaded packfile in place at kPostSim (game thread, after the step, where the engine itself makes
// and destroys patch bodies); the terrain bodies are recreated only when the tree's box leaves the one the body was made with.
// Retail-read: PhysicsPatchMessageHandler 0x14037a1c0 (create: hknpBodyCinfo ctor 0x141500080, cinfo.shape = each SdfCompound object of
// the packfile, collision filter = IPfxInstance vtable +0xf8, position = patch origin x / z - CPhysicsSystem +0x1381c4 (x), +0x1381cc
// (z), y = -[+0x1381c8], hknpWorld::createStaticBody 0x1401f81d0(world, &id, &cinfo, ADD_BODY_IN_NEXT_STEP = 2, flags 0),
// CPhysicsSystem::LinkBodyToPfxInstance 0x140286f90(sys, &id, pfx), ids at SPhysicsStreamPatch +0x18 (terrain bodies first, then roads);
// destroy: hknpWorld::destroyBodies 0x1414ea080(world, ids, n, KEEP_DEACTIVATED = 0)); the physics type handler 0x1410cc560 (packfile
// copy +0x58 / +0x60 loaded in place, SdfPrimitiveSharedData slot = the CPU data; state 1 loaded -> 2 bodies made -> 3; 4 / 5 destroy).
// CPhysicsSystem* [0x142edc120]: +0x30 hknpWorld*, +0x1381d8 IPfxInstance*. Havok 2014.1 (May PDB): hknpWorld +0x20 m_bodies data /
// +0x28 size, +0x670 m_simulationStage (1 = SIMULATION_DONE); hknpBody 0x90: +0x30 translation, +0x48 m_shape, +0x60 m_id;
// hknpBodyCinfo 0x60: +0 shape, +0x14 filter, +0x20 name (hkStringPtr, dtor 0x1411a0340), +0x30 position, +0x58 local frame.
// Packfile objects (vanilla files, tools/re/terrain_physics.py): contents = hkRootLevelContainer {NamedVariant*, count}, NamedVariant
// 0x18 = {name, className, object}; SdfCompound +0x30 SdfPrimitiveSharedData* (+0 = CPU data), +0x38 hknpStaticCompoundShape*: +0x80
// root AABB, +0xc0 hknpStaticCompoundShapeData*: +0x10 nodes, +0x18 count | flags, +0x20 domain.
constexpr uintptr_t kPhysicsSystem = 0x142edc120;
constexpr uintptr_t kBodyCinfoCtor = 0x141500080, kCreateStaticBody = 0x1401f81d0, kLinkBodyToPfx = 0x140286f90, kDestroyBodies = 0x1414ea080,
                    kStringPtrDtor = 0x1411a0340;
constexpr size_t kSysWorld = 0x30, kSysOffset = 0x1381c4, kSysPfx = 0x1381d8, kPfxFilterSlot = 0xf8;
constexpr size_t kWorldBodies = 0x20, kWorldBodyCount = 0x28, kWorldStage = 0x670;
constexpr size_t kBodySize = 0x90, kBodyPos = 0x30, kBodyShape = 0x48, kBodyIdField = 0x60;
constexpr size_t kCinfoShape = 0x0, kCinfoFilter = 0x14, kCinfoName = 0x20, kCinfoPos = 0x30;
constexpr size_t kCmpShared = 0x30, kCmpShape = 0x38, kShapeAabb = 0x80, kShapeData = 0xc0, kScsdNodes = 0x10, kScsdCount = 0x18,
                 kScsdDomain = 0x20;
constexpr int kStageDone = 1, kAddInNextStep = 2, kMaxCompounds = 4, kMaxPatchBodies = 16;
constexpr uint32_t kInvalidBody = 0x7fffffff;
constexpr uint64_t kMaxPackfile = 64u << 20;
constexpr size_t kCollPerFrame = 16;

using CinfoCtorFn = void (*)(void* cinfo);
using CreateStaticFn = uint32_t* (*)(void* world, uint32_t* id, const void* cinfo, int mode, uint8_t flags);
using LinkBodyFn = void (*)(void* sys, const uint32_t* id, void* pfx);
using DestroyBodiesFn = void (*)(void* world, const uint32_t* ids, int n, int activation);
using StrDtorFn = void (*)(void* s);
using PfxFilterFn = uint32_t (*)(void* pfx);

bool CallCinfoCtor(void* cinfo) {
    __try {
        reinterpret_cast<CinfoCtorFn>(ExeAddress(kBodyCinfoCtor))(cinfo);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallPfxFilter(void* pfx, uint32_t* out) {
    __try {
        const uint8_t* vt = *static_cast<uint8_t**>(pfx);
        *out = (*reinterpret_cast<const PfxFilterFn*>(vt + kPfxFilterSlot))(pfx);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallCreateStatic(void* world, const void* cinfo, uint32_t* id) {
    __try {
        *id = kInvalidBody;
        reinterpret_cast<CreateStaticFn>(ExeAddress(kCreateStaticBody))(world, id, cinfo, kAddInNextStep, 0);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallLinkBody(void* sys, const uint32_t* id, void* pfx) {
    __try {
        reinterpret_cast<LinkBodyFn>(ExeAddress(kLinkBodyToPfx))(sys, id, pfx);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallDestroyBodies(void* world, const uint32_t* ids, int n) {
    __try {
        reinterpret_cast<DestroyBodiesFn>(ExeAddress(kDestroyBodies))(world, ids, n, 0);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallStrDtor(void* s) {
    __try {
        reinterpret_cast<StrDtorFn>(ExeAddress(kStringPtrDtor))(s);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// One LOD 9 physics patch with bodies, and the tree inside its packfile. Only reads (any thread; the writes are the game thread's).
struct PhysPatch {
    uint8_t *p = nullptr, *hk = nullptr, *container = nullptr, *shape = nullptr, *scsd = nullptr, *nodes = nullptr;
    uint8_t* comp[kMaxCompounds] = {};
    int ncomp = 0, state = -1;
    uint64_t hk_size = 0;
    uint32_t count = 0;
    bool shares_data = false;
    std::string why;  // empty = found
};

bool InHk(const PhysPatch& f, const uint8_t* q, size_t n) { return q && q >= f.hk && static_cast<uint64_t>(q - f.hk) + n <= f.hk_size; }

PhysPatch FindPhys(int x, int z) {
    PhysPatch f;
    auto fail = [&](const std::string& why) { return f.why = why, f; };
    f.p = PhysTableEntry(x, z);
    if (!f.p) return fail("no physics patch at " + Num(x) + "," + Num(z) + " (outside the 8x8 collision window, or not loaded)");
    if (Rd<int>(f.p, kPhysX, -1) != x || Rd<int>(f.p, kPhysZ, -1) != z || Rd<int>(f.p, kPhysLod, -1) != 9)
        return fail("the physics table entry does not name this patch");
    f.state = Rd<int>(f.p, kPhysState, -1);
    if (f.state != 2 && f.state != 3) return fail("physics patch state " + Num(f.state) + " (2 / 3 = bodies made)");
    f.hk = Ptr(f.p, kPhysHk);
    f.hk_size = Rd<uint64_t>(f.p, kPhysHkSize);
    if (!f.hk || f.hk_size < 0x100 || f.hk_size > kMaxPackfile) return fail("no collision packfile (" + HexP(f.hk) + ", " + Num(static_cast<long long>(f.hk_size)) + " B)");
    uint8_t head[0x100];
    if (!SafeRead(f.hk, head, sizeof head)) return fail("collision packfile unreadable");
    const long long co = cm::ContentsOffset(head, sizeof head, f.hk_size);
    if (co < 0) return fail("collision packfile header: no contents section");
    f.container = f.hk + co;
    uint8_t* vars = Ptr(f.container, 0);
    const int nv = Rd<int>(f.container, 8) & 0x3fffffff;
    for (int i = 0; i < nv && i < 16; ++i) {
        uint8_t* v = vars + 0x18 * static_cast<size_t>(i);
        uint8_t* cls = InHk(f, v, 0x18) ? Ptr(v, 8) : nullptr;
        char name[12] = {};
        if (!InHk(f, cls, sizeof name) || !SafeRead(cls, name, sizeof name) || memcmp(name, "SdfCompound", sizeof name)) continue;
        uint8_t* obj = Ptr(v, 0x10);
        if (InHk(f, obj, 0x40) && f.ncomp < kMaxCompounds) f.comp[f.ncomp++] = obj;
    }
    if (!f.ncomp) return fail("no SdfCompound in the collision packfile");
    f.shares_data = Ptr(Ptr(f.comp[0], kCmpShared), 0) == Ptr(f.p, 0);
    f.shape = Ptr(f.comp[0], kCmpShape);
    f.scsd = InHk(f, f.shape, 0xd0) ? Ptr(f.shape, kShapeData) : nullptr;
    if (!InHk(f, f.scsd, 0x40)) return fail("SdfCompound -> hknpStaticCompoundShape -> data: not inside the packfile");
    f.nodes = Ptr(f.scsd, kScsdNodes);
    f.count = Rd<uint32_t>(f.scsd, kScsdCount) & 0x3fffffff;
    if (!f.count || f.count > cm::kMaxNodes || !InHk(f, f.nodes, cm::kNodeSize * static_cast<size_t>(f.count)))
        return fail("tree nodes " + HexP(f.nodes) + " x " + Num(f.count) + ": not inside the packfile");
    return f;
}

// The game's tree as a `collision_tree` blob (domain, root AABB copy, nodes).
bool LiveTree(const PhysPatch& f, std::vector<uint8_t>* out) {
    out->resize(cm::kTreeHeader + cm::kNodeSize * static_cast<size_t>(f.count));
    return SafeRead(f.scsd + kScsdDomain, out->data(), 32) && SafeRead(f.shape + kShapeAabb, out->data() + 32, 32) &&
           SafeRead(f.nodes, out->data() + cm::kTreeHeader, out->size() - cm::kTreeHeader);
}

// Root boxes first, then the nodes. Readers on worker threads may see a mix for one query: a node box that is slightly off, never a
// wrong child (structure bytes are equal).
bool WriteTree(const PhysPatch& f, const uint8_t* blob) {
    return SafeWrite(f.scsd + kScsdDomain, blob, 32) && SafeWrite(f.shape + kShapeAabb, blob + 32, 32) &&
           SafeWrite(f.nodes, blob + cm::kTreeHeader, cm::kNodeSize * static_cast<size_t>(f.count));
}

struct Recreated {
    bool ok = false;
    int n = 0;
    uint32_t old_ids[kMaxCompounds] = {}, new_ids[kMaxCompounds] = {};
    float pos[4] = {}, formula[4] = {};
    const char* pos_from = "none";
    int stage = -1;
    std::string why;
};

// The handler's create sequence for the patch's terrain bodies (one per SdfCompound; road bodies untouched), then destroyBodies on
// the old ids, then the new ids into the SPhysicsStreamPatch. New first: a create that fails leaves the old bodies as they were. The
// new bodies enter the world at the next step (ADD_BODY_IN_NEXT_STEP, as the engine adds them), the old ones leave now: we are between
// steps, so no step runs without terrain.
Recreated RecreateBodies(const PhysPatch& f, int x, int z) {
    Recreated r;
    uint8_t* sys = Rd<uint8_t*>(reinterpret_cast<uint8_t*>(ExeAddress(kPhysicsSystem)), 0, nullptr);
    uint8_t* world = Ptr(sys, kSysWorld);
    uint8_t* pfx = Ptr(sys, kSysPfx);
    if (!sys || !world || !pfx) return r.why = "CPhysicsSystem / hknpWorld / IPfxInstance not found", r;
    r.stage = Rd<int>(world, kWorldStage, -1);
    if (r.stage != kStageDone) return r.why = "hknpWorld simulation stage " + Num(r.stage) + " (1 = done): not between steps", r;
    const int nb = Rd<int>(f.p, kPhysBodyCount, -1);
    if (nb < f.ncomp || nb > kMaxPatchBodies) return r.why = "body count " + Num(nb) + " for " + Num(f.ncomp) + " SdfCompound(s)", r;
    for (int i = 0; i < f.ncomp; ++i) r.old_ids[i] = Rd<uint32_t>(f.p, kPhysBodies + 4 * static_cast<size_t>(i), kInvalidBody);
    // position: the old body's translation (where the engine put it, after any origin shift), else the handler's own formula
    float off[3] = {};
    SafeRead(sys + kSysOffset, off, sizeof off);
    r.formula[0] = static_cast<float>(lm::PatchMin(x, 9, OriginX())) - off[0], r.formula[1] = -off[1];
    r.formula[2] = static_cast<float>(lm::PatchMin(z, 9, OriginZ())) - off[2], r.formula[3] = 0.0f;
    uint8_t* bodies = Ptr(world, kWorldBodies);
    const uint32_t nbod = Rd<uint32_t>(world, kWorldBodyCount);
    uint8_t* b = bodies && r.old_ids[0] < nbod ? bodies + kBodySize * static_cast<size_t>(r.old_ids[0]) : nullptr;
    if (b && Ptr(b, kBodyShape) == f.comp[0] && Rd<uint32_t>(b, kBodyIdField, kInvalidBody) == r.old_ids[0] && SafeRead(b + kBodyPos, r.pos, 12))
        r.pos[3] = 0.0f, r.pos_from = "body";
    else
        memcpy(r.pos, r.formula, sizeof r.pos), r.pos_from = "formula";
    alignas(16) uint8_t cinfo[0x80] = {};
    if (!CallCinfoCtor(cinfo)) return r.why = "fault in the hknpBodyCinfo constructor", r;
    uint32_t filter = 0;
    if (!CallPfxFilter(pfx, &filter)) return CallStrDtor(cinfo + kCinfoName), r.why = "fault in IPfxInstance's filter call", r;
    memcpy(cinfo + kCinfoFilter, &filter, 4);
    memcpy(cinfo + kCinfoPos, r.pos, 16);
    int made = 0;
    for (; made < f.ncomp; ++made) {
        memcpy(cinfo + kCinfoShape, &f.comp[made], 8);
        uint32_t id = kInvalidBody;
        if (!CallCreateStatic(world, cinfo, &id) || id == kInvalidBody) break;
        r.new_ids[made] = id;
        CallLinkBody(sys, &r.new_ids[made], pfx);
    }
    CallStrDtor(cinfo + kCinfoName);
    if (made < f.ncomp) {
        if (made) CallDestroyBodies(world, r.new_ids, made);
        return r.why = "createStaticBody failed (old bodies kept)", r;
    }
    if (!CallDestroyBodies(world, r.old_ids, f.ncomp)) {
        CallDestroyBodies(world, r.new_ids, f.ncomp);
        return r.why = "fault in destroyBodies (old bodies kept, new ones removed)", r;
    }
    SafeWrite(f.p + kPhysBodies, r.new_ids, 4 * static_cast<size_t>(f.ncomp));
    r.ok = true, r.n = f.ncomp;
    return r;
}

// The collision tree a kept patch must hold (persistence) and the box its body was made with on the load we last saw. Touched under
// g_coll_lock: the game thread (applies, the kPostSim tick) and the patch-system thread (CollForget / CollClear from the render store).
struct CollKept {
    int x = 0, z = 0;
    long long stroke = 0;
    std::vector<uint8_t> tree;
    uint32_t crc = 0, file = 0;                                // the tree's CRC; the CRC of the tree of the file it was made on
    const uint8_t *phys = nullptr, *hk = nullptr;              // the load it was written to (compared only)
    float body[6] = {};                                        // the box the terrain bodies were (re)created with on that load
    const char* state = "live";                                // live | unloaded | pending
    long long applies = 0, reapplies = 0, recreates = 0, fails = 0;
    std::string last_event;
    // F2: the tree of a pending `lt apply`, never written: it goes in (as a first apply, `file` = its base) once the ground apply wrote the
    // CPU data the physics patch shares (`want`, set by CollArm); until then the tick only waits (the instance it sees may be the old one)
    bool fresh = false, has_file = true;
    const uint8_t* want = nullptr;
};
struct CollSaved {  // the tree before the first write on one load (`lt revert`)
    int x = 0, z = 0;
    const uint8_t* hk = nullptr;
    std::vector<uint8_t> tree;
};
std::mutex g_coll_lock;
std::vector<CollKept> g_coll;
std::vector<CollSaved> g_coll_saved;
std::atomic<int> g_coll_n{0};
long long g_coll_applies = 0, g_coll_recreates = 0, g_coll_reapplies = 0, g_coll_dropped = 0, g_coll_faults = 0;
uint64_t g_coll_frame = 0;
size_t g_coll_cursor = 0;

CollKept* FindColl(int x, int z) {
    for (auto& k : g_coll)
        if (k.x == x && k.z == z) return &k;
    return nullptr;
}

void CollForgetLocked(int x, int z) {
    for (auto it = g_coll.begin(); it != g_coll.end(); ++it)
        if (it->x == x && it->z == z) {
            g_coll.erase(it);
            break;
        }
    g_coll_n = static_cast<int>(g_coll.size());
}

void CollForget(int x, int z) {
    std::lock_guard<std::mutex> l(g_coll_lock);
    CollForgetLocked(x, z);
}

void CollClear() {
    std::lock_guard<std::mutex> l(g_coll_lock);
    g_coll.clear();
    g_coll_n = 0;
}

// F2: a pending `lt apply` carries a collision tree: it replaces the patch's kept tree and waits for the ground (CollArm).
void CollKeepPending(int x, int z, const am::PayloadArray& tree, long long stroke) {
    std::lock_guard<std::mutex> l(g_coll_lock);
    CollKept* k = FindColl(x, z);
    if (!k) {
        g_coll.push_back(CollKept{});
        k = &g_coll.back();
        k->x = x, k->z = z;
    }
    k->stroke = stroke, k->tree.assign(tree.bytes, tree.bytes + tree.size), k->crc = tree.crc;
    k->file = tree.has_base ? tree.base : 0, k->has_file = tree.has_base;
    k->phys = k->hk = nullptr, k->want = nullptr, k->fresh = true, k->fails = 0;
    k->state = "pending", k->last_event = "pending: waits for the ground apply";
    g_coll_n = static_cast<int>(g_coll.size());
}

// F2: the ground of patch x, z was applied (d = the CPU data written): a waiting tree of it may go in now.
void CollArm(int x, int z, const uint8_t* d) {
    std::lock_guard<std::mutex> l(g_coll_lock);
    if (CollKept* k = FindColl(x, z))
        if (k->fresh) k->want = d;
}

std::string IdList(const uint32_t* v, int n) {
    std::string o = "[";
    for (int i = 0; i < n; ++i) o += (i ? "," : "") + Num(v[i]);
    return o + "]";
}

std::string Box6(const float* b) {
    std::string o = "[";
    for (int i = 0; i < 6; ++i) o += (i ? "," : "") + F(b[i]);
    return o + "]";
}

enum class CollMode { kApply, kReapply, kRevert };

// Writes `tree` into the patch's packfile and recreates its terrain bodies when the tree's box left theirs. want_data = the CPU data
// the render apply just wrote (the physics patch must share it). Caller holds g_coll_lock; game thread, kPostSim.
// Reply: {ok, applied, unchanged, base_match, refit (node records re-encoded), leaves (of them leaves), root_grew, bodies (recreated),
// recreate{...}, nodes, phys, ms} or {ok:false, why}.
std::string CollApplyLocked(int x, int z, const uint8_t* tree, size_t size, uint32_t crc, bool has_base, uint32_t base, long long stroke,
                            const uint8_t* want_data, CollMode mode) {
    const double t0 = NowMs();
    auto fail = [&](const std::string& why) {
        if (mode != CollMode::kReapply) LOG("live_terrain: collision (%d,%d) not written: %s", x, z, why.c_str());
        return "{\"ok\":false,\"applied\":false,\"why\":" + Q(why) + ",\"ms\":" + Ms(NowMs() - t0) + "}";
    };
    const PhysPatch f = FindPhys(x, z);
    if (!f.why.empty()) return fail(f.why);
    if (f.ncomp != 1) return fail(Num(f.ncomp) + " SdfCompound objects in the packfile (1 expected)");
    if (!f.shares_data) return fail("the SdfCompound's shared data does not point at the patch's CPU data");
    if (want_data && Ptr(f.p, 0) != want_data) return fail("the physics patch holds other CPU data than the render apply wrote (re-streamed meanwhile)");
    std::vector<uint8_t> live;
    if (!LiveTree(f, &live)) return fail("could not read the game's tree (SEH)");
    const uint32_t live_crc = lm::Crc32(0, live.data(), live.size());
    CollKept* k = FindColl(x, z);
    const bool same_load = k && k->phys == f.p && k->hk == f.hk;
    float body[6];
    if (same_load) memcpy(body, k->body, sizeof body);
    else cm::BoxOf(live.data(), body);  // a body made from the tree as it is now (the engine's, or ours before a forget / revert)
    cm::Plan plan = cm::MakePlan(live.data(), live.size(), live_crc, tree, size, crc, has_base, base, body);
    if (plan.act == cm::Act::kRefused) return fail(plan.why);
    if (mode == CollMode::kRevert) plan.root_grew = false;  // a smaller box: the body's stays valid
    if (mode != CollMode::kRevert) {  // pre-edit tree of this load, for `lt revert`
        CollSaved* s = nullptr;
        for (auto& e : g_coll_saved)
            if (e.x == x && e.z == z) s = &e;
        if (!s) {
            if (g_coll_saved.size() >= kMaxSaved) g_coll_saved.erase(g_coll_saved.begin());
            g_coll_saved.push_back({x, z, nullptr, {}});
            s = &g_coll_saved.back();
        }
        if (s->hk != f.hk) s->hk = f.hk, s->tree = live;
    }
    std::string err;
    bool wrote = false;
    if (plan.act == cm::Act::kApply) {
        if (WriteTree(f, tree)) wrote = true, ++g_coll_applies;
        else err = "fault while writing the tree (SEH)";
    }
    Recreated rc;
    std::string rec = "null";
    if (err.empty() && plan.root_grew) {
        rc = RecreateBodies(f, x, z);
        rec = "{\"ok\":" + std::string(rc.ok ? "true" : "false") + ",\"old\":" + IdList(rc.old_ids, f.ncomp) + ",\"new\":" + IdList(rc.new_ids, rc.n) +
              ",\"pos\":[" + F(rc.pos[0]) + "," + F(rc.pos[1]) + "," + F(rc.pos[2]) + "],\"pos_from\":\"" + rc.pos_from + "\",\"formula\":[" +
              F(rc.formula[0]) + "," + F(rc.formula[1]) + "," + F(rc.formula[2]) + "],\"stage\":" + Num(rc.stage) +
              (rc.ok ? std::string() : ",\"why\":" + Q(rc.why)) + "}";
        if (rc.ok) {
            cm::BoxOf(tree, body);
            ++g_coll_recreates;
            LOG("live_terrain: collision (%d,%d): root grew -> terrain bodies recreated (%u -> %u, position from %s; %lld recreates so far)", x, z,
                rc.old_ids[0], rc.new_ids[0], rc.pos_from, g_coll_recreates);
        } else {
            err = "body recreate: " + rc.why;  // the body box stays the old one, so the next apply tries again
        }
    }
    if (mode == CollMode::kRevert) {
        CollForgetLocked(x, z);
    } else {
        if (!k) {
            g_coll.push_back(CollKept{});
            k = &g_coll.back();
            k->x = x, k->z = z, k->file = live_crc;
        } else if (!same_load && mode == CollMode::kApply) {
            k->file = live_crc;  // first write on a load the tick had not seen yet: its tree is the base
        }
        k->stroke = stroke, k->tree.assign(tree, tree + size), k->crc = crc, k->phys = f.p, k->hk = f.hk;
        memcpy(k->body, body, sizeof body);
        k->state = "live", k->fails = 0;
        if (rc.ok) ++k->recreates;
        if (mode == CollMode::kReapply) ++k->reapplies, k->last_event = "re-applied after stream-in";
        else ++k->applies, k->last_event = wrote ? "applied" : "unchanged";
        g_coll_n = static_cast<int>(g_coll.size());
    }
    static bool logged = false;
    if (wrote && !logged) logged = true, LOG("live_terrain: first collision tree write (%d,%d): %u nodes re-encoded", x, z, plan.diff.changed);
    return "{\"ok\":" + std::string(err.empty() ? "true" : "false") + ",\"applied\":" + (wrote ? "true" : "false") + ",\"unchanged\":" +
           (plan.act == cm::Act::kUnchanged ? "true" : "false") + ",\"base_match\":" + (plan.base_match ? "true" : "false") + ",\"refit\":" +
           Num(plan.diff.changed) + ",\"leaves\":" + Num(plan.diff.changed_leaves) + ",\"root_grew\":" + (plan.root_grew ? "true" : "false") +
           ",\"bodies\":" + Num(rc.ok ? rc.n : 0) + ",\"recreate\":" + rec + ",\"body_box\":" + Box6(body) + ",\"nodes\":" + Num(f.count) +
           ",\"phys\":" + HexP(f.p) + ",\"state\":" + Num(f.state) + (err.empty() ? std::string() : ",\"error\":" + Q(err)) + ",\"ms\":" +
           Ms(NowMs() - t0) + "}";
}

// `lt revert`: the tree as it was before the first write on this load (no body recreate: the body's box only gets too big).
std::string CollRevertLocked(int x, int z) {
    CollSaved* s = nullptr;
    for (auto& e : g_coll_saved)
        if (e.x == x && e.z == z) s = &e;
    const PhysPatch f = FindPhys(x, z);
    if (!s || !f.why.empty() || s->hk != f.hk) {
        CollForgetLocked(x, z);
        return "{\"ok\":true,\"applied\":false,\"why\":\"no pre-edit tree kept for this load (never written, or re-streamed: it holds its file's)\"}";
    }
    const std::vector<uint8_t> tree = s->tree;
    return CollApplyLocked(x, z, tree.data(), tree.size(), lm::Crc32(0, tree.data(), tree.size()), false, 0, -1, nullptr, CollMode::kRevert);
}

// kPostSim, every frame while trees are kept: a kept patch that streamed in again gets its tree back (and its bodies when the box grew).
void CollTickLocked() {
    ++g_coll_frame;
    if (g_coll.empty()) return;
    const size_t n = g_coll.size() < kCollPerFrame ? g_coll.size() : kCollPerFrame;
    const size_t verify = g_coll_frame % kVerifyEvery == 0 ? static_cast<size_t>(g_coll_frame / kVerifyEvery) % g_coll.size() : SIZE_MAX;
    for (size_t step = 0; step < n && !g_coll.empty(); ++step) {
        const size_t i = (g_coll_cursor + step) % g_coll.size();
        CollKept& k = g_coll[i];
        uint8_t* p = PhysTableEntry(k.x, k.z);
        if (!p || Rd<int>(p, kPhysX, -1) != k.x || Rd<int>(p, kPhysZ, -1) != k.z) {
            if (strcmp(k.state, "unloaded")) k.state = "unloaded", k.phys = k.hk = nullptr, k.last_event = "streamed out";
            continue;
        }
        const int st = Rd<int>(p, kPhysState, -1);
        if (st != 2 && st != 3) {
            k.state = "pending";
            continue;
        }
        if (k.fresh) {  // F2: a pending apply's tree: in once the physics patch shares the CPU data the ground apply wrote
            const PhysPatch f = FindPhys(k.x, k.z);
            if (!k.want || !f.why.empty() || Ptr(f.p, 0) != k.want) {
                k.state = "pending";
                continue;
            }
            const std::vector<uint8_t> tree = k.tree;
            const uint32_t file = k.file, crc = k.crc;
            const bool has_file = k.has_file;
            const long long stroke = k.stroke;
            const uint8_t* data = k.want;
            const int x = k.x, z = k.z;
            const std::string r = CollApplyLocked(x, z, tree.data(), tree.size(), crc, has_file, file, stroke, data, CollMode::kApply);
            CollKept* kk = FindColl(x, z);
            if (!r.compare(0, 10, "{\"ok\":true")) {
                if (kk) kk->fresh = false, kk->want = nullptr, kk->last_event = "applied when the patch was constructed (a pending lt apply)";
                LOG("live_terrain: collision (%d,%d) applied on construction (a pending lt apply): %s", x, z, r.substr(0, 160).c_str());
            } else if (kk) {
                kk->state = "pending", kk->last_event = "apply on construction failed: " + r.substr(0, 300);
                if (++kk->fails >= kMaxReapplyFails) {
                    LOG("live_terrain: collision (%d,%d) dropped after %d failed applies on construction: %s", x, z, kMaxReapplyFails,
                        r.substr(0, 200).c_str());
                    ++g_coll_dropped;
                    CollForgetLocked(x, z);
                    return;  // indexes moved: go on next frame
                }
            }
            continue;
        }
        float want[6];
        cm::BoxOf(k.tree.data(), want);
        const bool body_small = cm::Grew(k.body, want);  // a recreate that failed earlier (e.g. not between steps): try again
        if (p == k.phys && Ptr(p, kPhysHk) == k.hk && i != verify && !body_small) continue;
        const PhysPatch f = FindPhys(k.x, k.z);
        std::vector<uint8_t> live;
        if (!f.why.empty() || !LiveTree(f, &live)) {
            k.state = "pending";
            continue;
        }
        const uint32_t live_crc = lm::Crc32(0, live.data(), live.size());
        const int x = k.x, z = k.z;
        switch (cm::Classify(live_crc, k.file, k.crc)) {
            case cm::Stream::kSynced:
                if (f.p != k.phys || f.hk != k.hk) cm::BoxOf(live.data(), k.body);  // a new load made from this very tree
                k.phys = f.p, k.hk = f.hk, k.state = "live";
                if (!cm::Grew(k.body, want)) continue;
                break;  // tree in place, body too small: CollApplyLocked = unchanged + recreate
            case cm::Stream::kFileChanged:
                LOG("live_terrain: collision (%d,%d) dropped: the tree is neither the kept one nor its base file's (a new file; the file wins)", x, z);
                ++g_coll_dropped;
                CollForgetLocked(x, z);
                return;  // indexes moved: go on next frame
            case cm::Stream::kReapply: break;
        }
        const std::vector<uint8_t> tree = k.tree;
        const uint32_t file = k.file, crc = k.crc;
        const long long stroke = k.stroke;
        const std::string r = CollApplyLocked(x, z, tree.data(), tree.size(), crc, true, file, stroke, nullptr, CollMode::kReapply);
        CollKept* kk = FindColl(x, z);
        if (!r.compare(0, 10, "{\"ok\":true")) {
            ++g_coll_reapplies;
            LOG("live_terrain: collision (%d,%d) re-applied after stream-in: %s", x, z, r.substr(0, 200).c_str());
        } else if (kk) {
            kk->state = "pending", kk->last_event = "re-apply failed: " + r.substr(0, 300);
            if (++kk->fails >= kMaxReapplyFails) {
                LOG("live_terrain: collision (%d,%d) dropped after %d failed re-applies: %s", x, z, kMaxReapplyFails, r.substr(0, 200).c_str());
                ++g_coll_dropped;
                CollForgetLocked(x, z);
                return;
            }
        }
    }
    if (!g_coll.empty()) g_coll_cursor = (g_coll_cursor + n) % g_coll.size();
}

bool CollTickGuarded() {
    __try {
        CollTickLocked();
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void CollTick() {
    if (!g_coll_n.load(std::memory_order_relaxed)) return;
    std::lock_guard<std::mutex> l(g_coll_lock);
    if (!CollTickGuarded()) {
        ++g_coll_faults;
        static bool logged = false;
        if (!logged) logged = true, LOG("live_terrain: collision: fault in the kPostSim tick (SEH)");
    }
}

// A collision job body under g_coll_lock, SEH-guarded so the lock is always released.
void CallCollFn(const std::function<std::string()>* fn, std::string* out) { *out = (*fn)(); }
bool CollGuarded(const std::function<std::string()>* fn, std::string* out) {
    __try {
        CallCollFn(fn, out);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
std::string CollJob(const std::function<std::string()>& fn) {
    std::lock_guard<std::mutex> l(g_coll_lock);
    std::string out;
    if (!CollGuarded(&fn, &out)) {
        ++g_coll_faults;
        out = "{\"ok\":false,\"applied\":false,\"why\":\"fault in the collision job (SEH)\"}";
    }
    return out;
}

std::string CollListJson() {
    std::lock_guard<std::mutex> l(g_coll_lock);
    std::string o = "{\"kept\":" + Num(static_cast<long long>(g_coll.size())) + ",\"applies\":" + Num(g_coll_applies) + ",\"recreates\":" +
                    Num(g_coll_recreates) + ",\"reapplies\":" + Num(g_coll_reapplies) + ",\"dropped\":" + Num(g_coll_dropped) + ",\"faults\":" +
                    Num(g_coll_faults) + ",\"patches\":[";
    for (size_t i = 0; i < g_coll.size(); ++i) {
        const CollKept& k = g_coll[i];
        o += std::string(i ? "," : "") + "{\"x\":" + Num(k.x) + ",\"z\":" + Num(k.z) + ",\"stroke\":" + Num(k.stroke) + ",\"state\":\"" + k.state +
             "\",\"crc\":\"" + Hex(k.crc, 8) + "\",\"file\":\"" + Hex(k.file, 8) + "\",\"applies\":" + Num(k.applies) + ",\"reapplies\":" +
             Num(k.reapplies) + ",\"recreates\":" + Num(k.recreates) + ",\"body_box\":" + Box6(k.body) + ",\"pending\":" + (k.fresh ? "true" : "false") +
             ",\"last_event\":" + Q(k.last_event) + "}";
    }
    return o + "]}";
}

// `lt probe`'s view of the tree (read-only, any thread): CRC (= terrain_physics.tree_bytes of the file before any edit), boxes.
std::string CollTreeJson(int x, int z) {
    const PhysPatch f = FindPhys(x, z);
    if (!f.why.empty()) return "{\"why\":" + Q(f.why) + "}";
    std::vector<uint8_t> t;
    if (!LiveTree(f, &t)) return "{\"why\":\"unreadable\"}";
    float b[16];
    memcpy(b, t.data(), sizeof b);
    const float dom[6] = {b[0], b[1], b[2], b[4], b[5], b[6]}, box[6] = {b[8], b[9], b[10], b[12], b[13], b[14]};
    uint32_t leaves = 0;
    const bool ok = cm::WalkOk(t.data() + cm::kTreeHeader, f.count, &leaves);
    return "{\"crc\":\"" + Hex(lm::Crc32(0, t.data(), t.size()), 8) + "\",\"size\":" + Num(static_cast<long long>(t.size())) + ",\"nodes\":" + Num(f.count) +
           ",\"leaves\":" + Num(leaves) + ",\"walk_ok\":" + (ok ? "true" : "false") + ",\"domain\":" + Box6(dom) + ",\"aabb\":" + Box6(box) +
           ",\"compounds\":" + Num(f.ncomp) + ",\"shares_data\":" + (f.shares_data ? "true" : "false") + ",\"hk\":" + HexP(f.hk) + "}";
}

}  // namespace

namespace {

// --- CR: temporary craters (docs/research/CR_craters.md) ----------------------------------------------------------------------------
// An explosion (craters.cpp: the CForcePulse::Explode call sites) or `crater X Z R D` queues a request. Game thread, kPostSim (CraterTick):
// the collision tree of every LOD 9 patch the bowl reaches grows its leaves under it (crater_math::GrowUnder; vanilla trees have no slack
// below the surface) and the bodies are recreated only when the root grew. Then the patch-system thread (a fire-and-forget Req in the
// same queue `lt apply` uses): the displacement texels slide down (the build's slide rule), the W slabs widen, the cull buckets / patch
// box reach lower, the GPU displacement rows are updated. Nothing is kept: no persistence entry, no file, so a patch that streams out
// and in again shows its file. A record of the old values restores the ground after `life_s` or when more than `max_craters` exist.
// Patches the editor holds a live edit of (the persistence store) are left alone (a crater there would make the watcher drop the edit).
namespace crm = jc3mod::crater_math;

struct CraterReq {
    float x = 0, y = 0, z = 0, R = 0, D = 0;
    bool ground_check = false;  // an explosion: only when it went off on the ground
    float expl_radius = 0;
    std::shared_ptr<std::promise<std::string>> done;  // a command waits for the reply; explosions do not
};

struct CraterPatch {  // one patch's share of a crater: the old values, for the restore
    int x = 0, z = 0;
    Sig sig;
    std::vector<std::pair<uint32_t, uint16_t>> texels;     // displacement index, old value
    std::vector<std::pair<uint32_t, float>> prims;          // float index into the primitives (MinW / DetailMinW), old value
    std::vector<std::pair<uint32_t, int16_t>> buckets;      // bucket index, old AABBMin.y
    float bbox_lo = 0;
    uint32_t r0 = 0, r1 = 0;                                // displacement rows written
};

struct Crater {
    int id = 0;
    double made_ms = 0;
    float x = 0, z = 0, R = 0, D = 0;
    std::vector<CraterPatch> patches;
};

std::mutex g_cr_lock;
std::deque<CraterReq> g_cr_in;  // queued by any thread, taken at kPostSim
std::atomic<int> g_cr_in_n{0};
std::deque<Crater> g_craters;   // patch-system thread only
std::atomic<int> g_craters_n{0};
std::atomic<long long> g_cr_made{0}, g_cr_refused{0}, g_cr_restored{0}, g_cr_tree_writes{0}, g_cr_recreates{0};
int g_cr_next_id = 1;
crm::Tuning g_cr_tuning;

void CraterReply(const CraterReq& q, const std::string& s) {
    if (q.done) q.done->set_value(s);
}

// Patches (x, z) the circle (world x, z, r) reaches.
std::vector<std::pair<int, int>> CraterPatches(float x, float z, float r) {
    std::vector<std::pair<int, int>> out;
    int x0, x1, z0, z1;
    lm::PatchRange(x, r, OriginX(), PhysSide(), &x0, &x1);
    lm::PatchRange(z, r, OriginZ(), PhysSide(), &z0, &z1);
    for (int pz = z0; pz <= z1; ++pz)
        for (int px = x0; px <= x1; ++px) out.emplace_back(px, pz);
    return out;
}

std::string CraterRender(const Ctx& c, const CraterReq& q, const std::string& coll);

// kPostSim (game thread): collision first, so the ground the render part lowers already has leaf boxes under it.
void CraterTick() {
    if (!g_cr_in_n.load(std::memory_order_acquire)) return;
    std::deque<CraterReq> todo;
    {
        std::lock_guard<std::mutex> l(g_cr_lock);
        todo.swap(g_cr_in);
        g_cr_in_n = 0;
    }
    for (auto& q : todo) {
        std::string coll = "[";
        for (auto [px, pz] : CraterPatches(q.x, q.z, q.R + 2.0f)) {
            PhysPatch f = FindPhys(px, pz);
            std::string e = "{\"x\":" + Num(px) + ",\"z\":" + Num(pz);
            if (!f.why.empty()) {
                coll += (coll.size() > 1 ? "," : "") + e + ",\"skipped\":" + Q(f.why) + "}";
                continue;
            }
            std::vector<uint8_t> blob;
            if (!LiveTree(f, &blob)) {
                coll += (coll.size() > 1 ? "," : "") + e + ",\"skipped\":\"tree unreadable\"}";
                continue;
            }
            float before[6];
            cm::BoxOf(blob.data(), before);
            const float lx = q.x - static_cast<float>(lm::PatchMin(px, 9, OriginX())), lz = q.z - static_cast<float>(lm::PatchMin(pz, 9, OriginZ()));
            const crm::GrowResult g = crm::GrowUnder(blob.data(), f.count, lx, lz, q.R + 1.0f, q.D + 0.5f);
            std::string rec = "false";
            if (g.ok && (g.changed || g.root_grew)) {
                if (WriteTree(f, blob.data())) ++g_cr_tree_writes;
                if (g.root_grew) {
                    const Recreated r = RecreateBodies(f, px, pz);
                    rec = r.ok ? "true" : Q(r.why);
                    if (r.ok) ++g_cr_recreates;
                }
            }
            coll += (coll.size() > 1 ? "," : "") + e + ",\"ok\":" + (g.ok ? "true" : "false") + ",\"leaves\":" + Num(g.leaves) + ",\"nodes\":" +
                    Num(g.changed) + ",\"root_grew\":" + (g.root_grew ? "true" : "false") + ",\"recreated\":" + rec + "}";
        }
        coll += "]";
        // the render part: fire and forget into the patch-system queue (never wait on the game thread)
        auto r = std::make_shared<Req>();
        CraterReq qq = q;
        r->fn = [qq, coll](const Ctx& c) {
            const std::string s = CraterRender(c, qq, coll);
            CraterReply(qq, s);
            return s;
        };
        std::lock_guard<std::mutex> l(g_lock);
        g_queue.push_back(r);
        ++g_pending;
    }
}

struct PatchView {  // one patch's CPU arrays, copied
    std::vector<uint8_t> verts, pos, idx;
    std::vector<uint16_t> disp;
    uint32_t dw = 0, dh = 0, isz = 2;
    int ntri = 0;
};

bool ReadView(const uint8_t* d, PatchView* v) {
    auto rd = [&](size_t off, std::vector<uint8_t>* out) {
        const Arr a = {Ptr(d, off), Rd<uint32_t>(d, off + 8)};
        if (!a.p || !a.size || a.size > (64u << 20)) return false;
        out->resize(a.size);
        return SafeRead(a.p, out->data(), a.size);
    };
    if (!rd(0x60, &v->verts) || !rd(0x78, &v->pos) || !rd(0x90, &v->idx)) return false;
    v->isz = Rd<uint8_t>(d, kDataIndexSize) == 4 ? 4u : 2u;
    v->ntri = Rd<int>(d, kDataCounts) / 3;
    v->dw = Rd<uint32_t>(d, kDataDisp + 0x18), v->dh = Rd<uint32_t>(d, kDataDisp + 0x1c);
    const uint8_t* dp = Ptr(d, kDataDisp);
    if (!dp || !v->dw || !v->dh || v->dw > 4096 || v->dh > 4096) return false;
    v->disp.resize(static_cast<size_t>(v->dw) * v->dh);
    return SafeRead(dp, v->disp.data(), v->disp.size() * 2) && v->ntri > 0 &&
           v->idx.size() >= static_cast<size_t>(v->ntri) * 3 * v->isz;
}

struct Dent {
    uint32_t idx;
    uint16_t q;
};

// The texels of one patch inside the bowl: new values (each texel once: the lowest triangle index decides, as the build), the triangles
// touched, the lowest new surface Y, and (ground check) the nearest surface height under the centre.
struct PatchDents {
    std::vector<Dent> dents;
    std::vector<int> tris;
    float min_y = 1e9f;
    float near_dy = 1e9f;  // |surface y - explosion y| of the texels within the centre radius
};

PatchDents ComputeDents(const PatchView& v, int px, int pz, const CraterReq& q) {
    PatchDents out;
    const float ox = static_cast<float>(lm::PatchMin(px, 9, OriginX())), oz = static_cast<float>(lm::PatchMin(pz, 9, OriginZ()));
    const float cx = q.x - ox, cz = q.z - oz, reach = q.R + 3.0f, centre = std::max(1.0f, q.R * 0.5f);
    std::vector<uint8_t> seen(v.disp.size(), 0);
    const size_t nverts = v.verts.size() / 8, npos = v.pos.size() / 12;
    for (int t = 0; t < v.ntri; ++t) {
        uint32_t vi[3];
        for (int k = 0; k < 3; ++k) {
            const size_t o = (static_cast<size_t>(t) * 3 + k) * v.isz;
            vi[k] = v.isz == 2 ? static_cast<uint32_t>(v.idx[o] | v.idx[o + 1] << 8) : *reinterpret_cast<const uint32_t*>(&v.idx[o]);
            if (vi[k] >= nverts) return out;
        }
        crm::V3 p[3], n[3];
        int tc[3][2];
        bool close_by = true;
        float minx = 1e9f, maxx = -1e9f, minz = 1e9f, maxz = -1e9f;
        for (int k = 0; k < 3; ++k) {
            uint32_t pi, uv;
            memcpy(&pi, &v.verts[vi[k] * 8], 4), memcpy(&uv, &v.verts[vi[k] * 8 + 4], 4);
            if (pi >= npos) return out;
            p[k] = crm::PositionOf(&v.pos[pi * 12]), n[k] = crm::DirectionOf(&v.pos[pi * 12]);
            tc[k][0] = static_cast<int>((uv & 0xffff) * v.dw / 65536), tc[k][1] = static_cast<int>((uv >> 16) * v.dh / 65536);
            minx = std::min(minx, p[k].x), maxx = std::max(maxx, p[k].x), minz = std::min(minz, p[k].z), maxz = std::max(maxz, p[k].z);
        }
        close_by = cx + reach >= minx && cx - reach <= maxx && cz + reach >= minz && cz - reach <= maxz;
        if (!close_by) continue;
        const int i0 = std::min({tc[0][0], tc[1][0], tc[2][0]}), i1 = std::max({tc[0][0], tc[1][0], tc[2][0]});
        const int j0 = std::min({tc[0][1], tc[1][1], tc[2][1]}), j1 = std::max({tc[0][1], tc[1][1], tc[2][1]});
        const float den = static_cast<float>((tc[1][1] - tc[2][1]) * (tc[0][0] - tc[2][0]) + (tc[2][0] - tc[1][0]) * (tc[0][1] - tc[2][1]));
        if (den == 0) continue;
        bool touched = false;
        for (int j = j0; j <= j1; ++j)
            for (int i = i0; i <= i1; ++i) {
                if (i < 0 || j < 0 || static_cast<uint32_t>(i) >= v.dw || static_cast<uint32_t>(j) >= v.dh) continue;
                const float wa = ((tc[1][1] - tc[2][1]) * (i - tc[2][0]) + (tc[2][0] - tc[1][0]) * (j - tc[2][1])) / den;
                const float wb = ((tc[2][1] - tc[0][1]) * (i - tc[2][0]) + (tc[0][0] - tc[2][0]) * (j - tc[2][1])) / den;
                const float wc = 1.0f - wa - wb;
                if (std::min({wa, wb, wc}) < -1e-6f) continue;
                const uint32_t li = static_cast<uint32_t>(j) * v.dw + static_cast<uint32_t>(i);
                if (seen[li]) continue;
                seen[li] = 1;
                const crm::V3 pp{wa * p[0].x + wb * p[1].x + wc * p[2].x, wa * p[0].y + wb * p[1].y + wc * p[2].y, wa * p[0].z + wb * p[1].z + wc * p[2].z};
                const crm::V3 nn{wa * n[0].x + wb * n[1].x + wc * n[2].x, wa * n[0].y + wb * n[1].y + wc * n[2].y, wa * n[0].z + wb * n[1].z + wc * n[2].z};
                const float d = crm::DispValue(v.disp[li]);
                const float sx = pp.x + nn.x * d, sy = pp.y + nn.y * d, sz = pp.z + nn.z * d;
                const float r = std::sqrt((sx - cx) * (sx - cx) + (sz - cz) * (sz - cz));
                if (r < centre) out.near_dy = std::min(out.near_dy, std::fabs(sy - q.y));
                const float drop = crm::Bowl(r, q.R, q.D);
                if (drop <= 0.005f) continue;
                const float t2 = crm::SlideFor(nn, drop);
                const uint16_t nq = crm::DispQuant(d + t2);
                if (nq == v.disp[li]) continue;
                out.dents.push_back({li, nq});
                out.min_y = std::min(out.min_y, sy - drop);
                touched = true;
            }
        if (touched) out.tris.push_back(t);
    }
    return out;
}

// Writes `vals` (index -> u16) into the patch's CPU displacement and its GPU texture (one box over the rows touched).
bool WriteDisp(const Ctx& c, const Found& f, const std::vector<std::pair<uint32_t, uint16_t>>& vals, uint32_t* r0, uint32_t* r1, std::string* why) {
    const uint8_t* d = f.data;
    uint8_t* dp = Ptr(d, kDataDisp);
    const uint32_t dw = Rd<uint32_t>(d, kDataDisp + 0x18), dh = Rd<uint32_t>(d, kDataDisp + 0x1c);
    uint8_t* mesh = f.u + kUMesh;
    uint8_t* res = Ptr(Ptr(mesh, kMeshDisp), 0);
    if (!dp || !res || Rd<uint32_t>(mesh, kMeshDisp + 8) != dw || Rd<uint32_t>(mesh, kMeshDisp + 12) != dh) return *why = "displacement texture does not match the CPU map", false;
    uint8_t* hctx = Ptr(Ptr(Ptr(c.lm, kLmTerrainPs), kTpsCtx), kTctxContext);
    if (!hctx || !Ptr(hctx, kHctxImmediate)) return *why = "graphics context not found", false;
    uint32_t lo = UINT32_MAX, hi = 0;
    for (const auto& [li, val] : vals) {
        if (!SafeWrite(dp + 2 * static_cast<size_t>(li), &val, 2)) return *why = "fault while writing displacement", false;
        lo = std::min(lo, li / dw), hi = std::max(hi, li / dw);
    }
    if (lo == UINT32_MAX) return true;
    const D3D11_BOX box = {0, lo, 0, dw, hi + 1, 1};
    if (!UpdateGpu(hctx, res, &box, dp + 2 * static_cast<size_t>(lo) * dw, dw * 2)) return *why = "fault in UpdateSubresource (displacement)", false;
    *r0 = lo, *r1 = hi;
    return true;
}

void SetPatchBox(const Ctx& c, const Found& f, int px, int pz, float lo_y) {
    float bb[6];
    if (!SafeRead(f.data, bb, sizeof bb)) return;
    bb[1] = lo_y;
    SafeWrite(const_cast<uint8_t*>(f.data), bb, sizeof bb);
    uint8_t* rmap = Ptr(Ptr(c.lm, kLmTerrainPs), kTpsMaps);
    if (rmap && MapIndex(c, rmap) >= 0 && Rd<uint32_t>(rmap, kMapLod) == 9) {
        const int rs = FindSlot(rmap, px, pz);
        if (rs >= 0) CallBfbc(Ptr(rmap, kMapBfbc), Rd<uint16_t>(HeaderAt(rmap, rs), kHdrOccludee), bb);
    }
}

void RestoreCrater(const Ctx& c, Crater& cr) {
    for (auto& cp : cr.patches) {
        const Found f = FindTerrain(c, 9, cp.x, cp.z);
        if (!f.u || !f.data || !(SigOf(f.u, f.data) == cp.sig)) continue;  // streamed out and in again: the file is back already
        std::string why;
        uint32_t r0 = 0, r1 = 0;
        WriteDisp(c, f, cp.texels, &r0, &r1, &why);
        uint8_t* prims = Ptr(f.data, kDataPrims);
        for (const auto& [fi, val] : cp.prims) SafeWrite(prims + 4 * static_cast<size_t>(fi), &val, 4);
        uint8_t* cull = Ptr(f.data, kDataCull);
        for (const auto& [bi, val] : cp.buckets) SafeWrite(cull + am::kCullBucketSize * static_cast<size_t>(bi) + 6, &val, 2);
        SetPatchBox(c, f, cp.x, cp.z, cp.bbox_lo);
    }
    ++g_cr_restored;
}

std::string CraterRender(const Ctx& c, const CraterReq& q, const std::string& coll) {
    const double t0 = NowMs();
    auto refuse = [&](const std::string& why) {
        ++g_cr_refused;
        return "{\"ok\":false,\"error\":" + Q(why) + ",\"collision\":" + coll + "}";
    };
    struct Work {
        int x, z;
        Found f;
        PatchDents dents;
    };
    std::vector<Work> work;
    float near_dy = 1e9f;
    std::string skipped = "[";
    for (auto [px, pz] : CraterPatches(q.x, q.z, q.R + 3.0f)) {
        Work w{px, pz, FindTerrain(c, 9, px, pz), {}};
        std::string why;
        if (!w.f.u || !w.f.data) why = "not loaded";
        else if (FindKept(px, pz)) why = "the editor holds a live edit of this patch";
        else if (Rd<int>(w.f.u, kUState) != 3 || Rd<uint32_t>(w.f.data, kDataState) != 0 || (Rd<uint16_t>(w.f.hdr, kHdrStatus) & 0x86) || !(Rd<uint16_t>(w.f.hdr, kHdrStatus) & 1))
            why = "not plainly constructed";
        PatchView v;
        if (why.empty() && !ReadView(w.f.data, &v)) why = "arrays unreadable";
        if (!why.empty()) {
            skipped += std::string(skipped.size() > 1 ? "," : "") + "{\"x\":" + Num(px) + ",\"z\":" + Num(pz) + ",\"why\":" + Q(why) + "}";
            continue;
        }
        w.dents = ComputeDents(v, px, pz, q);
        near_dy = std::min(near_dy, w.dents.near_dy);
        if (!w.dents.dents.empty()) work.push_back(std::move(w));
    }
    skipped += "]";
    if (q.ground_check && near_dy > std::max(g_cr_tuning.ground_tolerance, q.expl_radius * 0.5f))
        return refuse(near_dy > 1e8f ? "no loaded terrain under the explosion" : "the explosion went off " + F(near_dy) + " m from the ground");
    if (work.empty()) return refuse("no texel to lower (not loaded, or the editor holds these patches)");
    Crater cr;
    cr.id = g_cr_next_id++, cr.made_ms = t0, cr.x = q.x, cr.z = q.z, cr.R = q.R, cr.D = q.D;
    std::string done = "[";
    for (auto& w : work) {
        CraterPatch cp;
        cp.x = w.x, cp.z = w.z, cp.sig = SigOf(w.f.u, w.f.data);
        std::vector<std::pair<uint32_t, uint16_t>> vals;
        const uint8_t* dp = Ptr(w.f.data, kDataDisp);
        for (const auto& dn : w.dents.dents) {
            uint16_t old = 0;
            SafeRead(dp + 2 * static_cast<size_t>(dn.idx), &old, 2);
            cp.texels.emplace_back(dn.idx, old);
            vals.emplace_back(dn.idx, dn.q);
        }
        // W slabs: MinW (float 0) and DetailMinW (float 2) of every touched triangle grow by the depth (lower points -> larger MinW)
        uint8_t* prims = Ptr(w.f.data, kDataPrims);
        for (int t : w.dents.tris)
            for (int k : {0, 2}) {
                const uint32_t fi = static_cast<uint32_t>(t) * 4 + k;
                float old = 0;
                if (!SafeRead(prims + 4 * static_cast<size_t>(fi), &old, 4)) continue;
                cp.prims.emplace_back(fi, old);
                const float nv = old + q.D + 0.25f;
                SafeWrite(prims + 4 * static_cast<size_t>(fi), &nv, 4);
            }
        // cull buckets whose box reaches the bowl: AABBMin.y down below the new floor
        uint8_t* cull = Ptr(w.f.data, kDataCull);
        const uint32_t cn = Rd<uint32_t>(w.f.data, kDataCull + 8);
        const float lx = q.x - static_cast<float>(lm::PatchMin(w.x, 9, OriginX())), lz = q.z - static_cast<float>(lm::PatchMin(w.z, 9, OriginZ()));
        for (uint32_t b = 0; cull && b < cn && b < 100000; ++b) {
            int16_t bb[6];
            if (!SafeRead(cull + am::kCullBucketSize * b + 4, bb, 12)) break;
            if (lx + q.R < bb[0] || lx - q.R > bb[3] || lz + q.R < bb[2] || lz - q.R > bb[5]) continue;
            const int16_t ny = static_cast<int16_t>(std::floor(w.dents.min_y - 1.0f));
            if (ny < bb[1]) {
                cp.buckets.emplace_back(b, bb[1]);
                SafeWrite(cull + am::kCullBucketSize * b + 6, &ny, 2);
            }
        }
        float bb6[6] = {};
        SafeRead(w.f.data, bb6, sizeof bb6);
        cp.bbox_lo = bb6[1];
        if (w.dents.min_y - 1.0f < bb6[1]) SetPatchBox(c, w.f, w.x, w.z, std::floor(w.dents.min_y - 1.0f));
        std::string why;
        const bool ok = WriteDisp(c, w.f, vals, &cp.r0, &cp.r1, &why);
        done += std::string(done.size() > 1 ? "," : "") + "{\"x\":" + Num(w.x) + ",\"z\":" + Num(w.z) + ",\"texels\":" + Num(static_cast<long long>(vals.size())) +
                ",\"triangles\":" + Num(static_cast<long long>(w.dents.tris.size())) + ",\"rows\":[" + Num(cp.r0) + "," + Num(cp.r1) + "]" +
                (ok ? std::string() : ",\"error\":" + Q(why)) + "}";
        cr.patches.push_back(std::move(cp));
    }
    done += "]";
    g_craters.push_back(std::move(cr));
    ++g_cr_made;
    while (static_cast<int>(g_craters.size()) > std::max(1, g_cr_tuning.max_craters)) {
        RestoreCrater(c, g_craters.front());
        g_craters.pop_front();
    }
    g_craters_n = static_cast<int>(g_craters.size());
    return "{\"ok\":true,\"id\":" + Num(g_craters.back().id) + ",\"x\":" + F(q.x) + ",\"z\":" + F(q.z) + ",\"R\":" + F(q.R) + ",\"D\":" + F(q.D) +
           ",\"patches\":" + done + ",\"skipped\":" + skipped + ",\"collision\":" + coll + ",\"near_dy\":" + F(near_dy > 1e8f ? -1.0f : near_dy) +
           ",\"ms\":" + Ms(NowMs() - t0) + ",\"craters\":" + Num(static_cast<long long>(g_craters.size())) + "}";
}

// Patch-system thread: craters past their life go back to the file's ground.
void CraterExpire(const Ctx& c) {
    if (g_cr_tuning.life_s <= 0) return;
    const double now = NowMs();
    while (!g_craters.empty() && now - g_craters.front().made_ms > g_cr_tuning.life_s * 1000.0) {
        RestoreCrater(c, g_craters.front());
        g_craters.pop_front();
    }
    g_craters_n = static_cast<int>(g_craters.size());
}

std::string CraterStatus() {
    return "{\"ok\":true,\"craters\":" + Num(static_cast<long long>(g_craters_n.load())) + ",\"made\":" + Num(g_cr_made.load()) + ",\"refused\":" +
           Num(g_cr_refused.load()) + ",\"restored\":" + Num(g_cr_restored.load()) + ",\"tree_writes\":" + Num(g_cr_tree_writes.load()) +
           ",\"recreates\":" + Num(g_cr_recreates.load()) + ",\"life_s\":" + F(g_cr_tuning.life_s) + ",\"max_craters\":" + Num(g_cr_tuning.max_craters) + "}";
}

void EnsureCraterTick() {
    static std::once_flag once;
    std::call_once(once, [] { game_jobs::AddTick(game_jobs::kPostSim, &CraterTick); });
}

}  // namespace

void OnPatchSystemUpdate(void* patch_system) {
    g_frame.fetch_add(1, std::memory_order_relaxed);
    if (g_doomed_n.load(std::memory_order_relaxed)) ProcessDoomed(static_cast<uint8_t*>(patch_system));
    if (g_craters_n.load(std::memory_order_relaxed)) {  // CR: craters past their life go back (checked twice a second)
        static double next = 0;
        const double now = NowMs();
        if (now >= next) {
            next = now + 500.0;
            auto r = std::make_shared<Req>();
            r->fn = [](const Ctx& c) {
                CraterExpire(c);
                return std::string("{}");
            };
            std::lock_guard<std::mutex> l(g_lock);
            g_queue.push_back(r);
            ++g_pending;
        }
    }
    if (!g_pending.load(std::memory_order_acquire)) {
        if (g_kept_n.load(std::memory_order_relaxed)) Watch(static_cast<uint8_t*>(patch_system));
        return;
    }
    Ctx c;
    c.ps = static_cast<uint8_t*>(patch_system);
    c.lm = Rd<uint8_t*>(reinterpret_cast<uint8_t*>(ExeAddress(kLandscapeManager)), 0, nullptr);
    // the engine's own wait (PatchSystemUpdate spins on it right after us): the previous patch job is done
    const ULONGLONG until = GetTickCount64() + 500;
    while (c.ps && !Rd<int>(c.ps, kPsJobDone) && GetTickCount64() < until) SwitchToThread();
    const bool idle = c.ps && Rd<int>(c.ps, kPsJobDone);
    const bool ps_ok = c.lm && Ptr(c.lm, kLmPatchSystem) == c.ps;
    if (c.lm && ps_ok) FindStreamSystem(&c);
    std::deque<std::shared_ptr<Req>> jobs;
    {
        std::lock_guard<std::mutex> l(g_lock);
        jobs.swap(g_queue);
        g_pending = 0;
        for (auto& r : jobs) r->started = true;
    }
    for (auto& r : jobs) {
        if (!c.ps || !idle) r->out = Error("patch system busy (job did not finish within 500 ms)");
        else if (!ps_ok) r->out = Error("the CLandscapeManager's SPatchSystem* is not the hooked patch system (lm " + HexP(c.lm) + ", ps " + HexP(c.ps) + ")");
        else if (!c.ss) r->out = Error("SStreamPatchSystem not found at CLandscapeManager+0x58 (neither inline nor a pointer whose +8 is the patch system)");
        else if (!Guarded(r.get(), &c)) r->out = Error("fault while reading (SEH): a layout offset is wrong; nothing was written");
    }
    {
        std::lock_guard<std::mutex> l(g_lock);
        for (auto& r : jobs) r->done = true;
    }
    g_cv.notify_all();
    if (g_kept_n.load(std::memory_order_relaxed)) Watch(c.ps);
}

namespace {

bool ReadWhole(const std::wstring& path, std::vector<uint8_t>* out) {
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING,
                           FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER size{};
    bool ok = GetFileSizeEx(h, &size) && size.QuadPart > 0 && size.QuadPart <= static_cast<LONGLONG>(am::kMaxPayload);
    if (ok) {
        out->resize(static_cast<size_t>(size.QuadPart));
        DWORD got = 0;
        ok = ReadFile(h, out->data(), static_cast<DWORD>(out->size()), &got, nullptr) && got == out->size();
    }
    CloseHandle(h);
    return ok;
}

std::wstring Wide(const std::string& s) {
    std::wstring w(s.size() + 1, L'\0');
    const int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, w.data(), static_cast<int>(w.size()));
    w.resize(n > 0 ? static_cast<size_t>(n - 1) : 0);
    return w;
}

std::string RefusedEarly(const std::string& why) {
    return "{\"ok\":false,\"applied\":[],\"refused\":" + Q(why) + ",\"error\":" + Q(why) + ",\"ms\":0}";
}

}  // namespace

bool ReadPayloadFile(const std::string& path, std::vector<uint8_t>* out, std::string* err) {
    // PATH as given (absolute, or relative to the game's working directory), else relative to workspace/ (where tools write)
    const std::wstring w = Wide(path);
    const bool rel = !(w.size() > 1 && (w[1] == L':' || w[0] == L'\\' || w[0] == L'/'));
    if (ReadWhole(w, out) || (rel && ReadWhole(GameDir() + L"workspace\\" + w, out))) return true;
    *err = "cannot read the payload file " + path + (rel ? " (also tried workspace\\" + path + ")" : std::string());
    return false;
}

namespace {

// Adds `"name":value` to a reply object.
std::string WithField(std::string reply, const char* name, const std::string& value) {
    if (!reply.empty() && reply.back() == '}') reply.insert(reply.size() - 1, std::string(",\"") + name + "\":" + value);
    return reply;
}

// --- LT-5: re-stream single patches (`lt restream [deps] LOD X Z [LOD X Z ...]`) ---------------------------------------------
// The per-patch form of PatchSystemReloadAllPatches (F9): PatchSystemFlagPatchForDelete(stream map of LOD L, x, z) pushes {map, x, z}
// onto the system's flag vector (patch_system::kFlaggedBegin, deduplicated); the PatchSystemUpdate that follows this hook sets FLAG_FOR_DELETE on the
// header, and the streamer loads the patch again through the VFS (a new dropzone file is picked up) because it is still in range.
// StreamPatchSystemReload 0x141e65360 is exactly this two-line wrapper (no retail caller). `deps` also flags the header covering the
// patch in every map that depends on that stream map (render / vegetation), in case the stream delete does not cascade.
constexpr uintptr_t kFlagPatchForDelete = 0x1410d3d30;  // void PatchSystemFlagPatchForDelete(const SPatchMap*, int x, int z)

bool CallFlag(uint8_t* map, int x, int z) {
    __try {
        reinterpret_cast<void (*)(uint8_t*, int, int)>(ExeAddress(kFlagPatchForDelete))(map, x, z);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

std::string Restream(const Ctx& c, const std::vector<std::array<int, 3>>& want, bool deps) {
    std::string o = "{\"ok\":true,\"patches\":[";
    int flagged = 0;
    for (size_t w = 0; w < want.size(); ++w) {
        const int L = want[w][0], x = want[w][1], z = want[w][2];
        uint8_t* stream = nullptr;
        int slot = -1;
        for (size_t i = 0; c.ss && i < kSsMapCount && !stream; ++i) {
            uint8_t* pm = Ptr(c.ss + kSsMaps + i * kSsMapSize, kSmPatchMap);
            if (!pm || static_cast<int>(Rd<uint32_t>(pm, kMapLod)) != L) continue;
            const int s = FindSlot(pm, x, z);
            if (s >= 0) stream = pm, slot = s;
        }
        std::string r = "{\"lod\":" + Num(L) + ",\"x\":" + Num(x) + ",\"z\":" + Num(z);
        if (!stream) {
            o += std::string(w ? "," : "") + r + ",\"flagged\":false,\"why\":\"not loaded (no stream header)\"}";
            continue;
        }
        const uint16_t st = Rd<uint16_t>(HeaderAt(stream, slot), kHdrStatus);
        const bool ok = CallFlag(stream, x, z);
        flagged += ok;
        std::string dl;
        if (ok && deps) {
            for (size_t m = 0; m < kMapCount; ++m) {
                uint8_t* map = MapAt(c, m);
                const int nd = Rd<int>(map, kMapDepCount);
                bool dep = false;
                for (int k = 0; k < nd && k < 8; ++k) dep |= Ptr(map, kMapDeps + 8 * k) == stream;
                if (!dep) continue;
                const int ml = static_cast<int>(Rd<uint32_t>(map, kMapLod));
                const int d = ml - L;
                int n = 0;
                if (d >= 0) {
                    if (FindSlot(map, x >> d, z >> d) >= 0 && CallFlag(map, x >> d, z >> d)) ++n;
                } else if (-d <= 4) {
                    for (int b = 0; b < (1 << -d); ++b)
                        for (int a = 0; a < (1 << -d); ++a) {
                            const int sx = (x << -d) + a, sz = (z << -d) + b;
                            if (FindSlot(map, sx, sz) >= 0 && CallFlag(map, sx, sz)) ++n;
                        }
                }
                dl += std::string(dl.empty() ? "" : ",") + "{\"map\":" + Num(static_cast<long long>(m)) + ",\"lod\":" + Num(ml) + ",\"flagged\":" + Num(n) + "}";
            }
        }
        o += std::string(w ? "," : "") + r + ",\"map\":" + Num(MapIndex(c, stream)) + ",\"status\":\"" + Hex(st, 4) + "\",\"flagged\":" +
             (ok ? "true" : "false") + (deps ? ",\"deps\":[" + dl + "]" : std::string()) + "}";
    }
    if (flagged) LOG("live_terrain: restream: %d patch(es) flagged for reload%s", flagged, deps ? " (+ dependants)" : "");
    return o + "],\"flagged\":" + Num(flagged) + "}";
}

// `lt loaded`: the terrain patches the streamer holds now, [lod, x, z] (what a new build's files must reach, LiveBake.ask_held).
std::string Loaded(const Ctx& c) {
    std::string o;
    for (size_t i = 0; c.ss && i < kSsMapCount; ++i) {
        uint8_t* pm = Ptr(c.ss + kSsMaps + i * kSsMapSize, kSmPatchMap);
        const int L = pm ? static_cast<int>(Rd<uint32_t>(pm, kMapLod)) : 0;
        if (L < 9 || L > 12) continue;
        const uint16_t pool = Rd<uint16_t>(pm, kMapPool);
        for (int s = 0; s < pool; ++s) {
            const uint8_t* h = HeaderAt(pm, s);
            const uint16_t st = Rd<uint16_t>(h, kHdrStatus);
            if (!(st & 0x1) || (st & 0x2)) continue;  // constructed, not being destroyed
            o += std::string(o.empty() ? "" : ",") + "[" + Num(L) + "," + Num(static_cast<int>(Rd<int16_t>(h, kHdrX))) + "," +
                 Num(static_cast<int>(Rd<int16_t>(h, kHdrZ))) + "]";
        }
    }
    return "{\"ok\":true,\"patches\":[" + o + "]}";
}

std::string HandleRestream(const std::vector<std::string>& args) {
    if (!config::GateOn(config::Gate::kLiveTerrainApply))  // first: sync_plan's probe
        return Error("live terrain writes are off: " + config::GateOff(config::Gate::kLiveTerrainApply));
    size_t i = 2;
    const bool deps = args.size() > 2 && args[2] == "deps";
    if (deps) ++i;
    std::vector<std::array<int, 3>> want;
    for (; i + 2 < args.size(); i += 3) {
        double v[3];
        for (int k = 0; k < 3; ++k)
            if (!lm::ParseNum(args[i + k], &v[k]) || v[k] != static_cast<int>(v[k])) return Error("usage: lt restream [deps] LOD X Z [LOD X Z ...]");
        if (v[0] < 9 || v[0] > 12) return Error("lt restream: LOD 9..12 (the terrain stream maps)");
        want.push_back({static_cast<int>(v[0]), static_cast<int>(v[1]), static_cast<int>(v[2])});
    }
    if (want.empty() || i != args.size() || want.size() > 256) return Error("usage: lt restream [deps] LOD X Z [LOD X Z ...] (at most 256)");
    return Run([want, deps](const Ctx& c) { return Restream(c, want, deps); }, 3000);
}

std::string HandleApply(const std::vector<std::string>& args) {
    am::ApplyRequest r;
    std::string err;
    if (!am::ParseApply(args, &r, &err)) return RefusedEarly(err);
    if (!config::GateOn(config::Gate::kLiveTerrainApply))
        return RefusedEarly("live terrain apply is off: " + config::GateOff(config::Gate::kLiveTerrainApply));
    static std::once_flag tick;  // LT-3 persistence: kept collision trees come back when a patch streams in again (kPostSim)
    std::call_once(tick, [] { game_jobs::SetTick(game_jobs::kPostSim, &CollTick); });
    if (r.cmd == am::Cmd::kRevert) {
        auto dropped = std::make_shared<bool>(false);
        std::string rep = Run(
            [r, dropped](const Ctx& c) {
                const Kept* k = FindKept(r.px, r.pz);
                if (k && k->pending) {  // F2: a pending apply wrote nothing: forget it (its waiting tree too)
                    DropKept(r.px, r.pz);
                    *dropped = true;
                    return "{\"ok\":true,\"lod\":9,\"x\":" + Num(r.px) + ",\"z\":" + Num(r.pz) +
                           ",\"revert\":true,\"applied\":[],\"pending_dropped\":true,\"why\":\"a pending apply: nothing was written, it is forgotten\"," +
                           PersistTotals() + "}";
                }
                return RevertNow(c, r.px, r.pz);
            },
            3000);
        if (*dropped) return WithField(rep, "collision", "null");
        if (rep.compare(0, 10, "{\"ok\":true")) return rep;
        return WithField(rep, "collision",
                         game_jobs::Run(game_jobs::kPostSim, "lt collision revert", [r] { return CollJob([r] { return CollRevertLocked(r.px, r.pz); }); }, 2000));
    }
    if (r.cmd == am::Cmd::kForget)
        return Run(
            [r](const Ctx&) {
                const bool had = DropKept(r.px, r.pz);
                return "{\"ok\":true,\"x\":" + Num(r.px) + ",\"z\":" + Num(r.pz) + ",\"forgot\":" + (had ? "true" : "false") + "," +
                       PersistTotals() + "}";
            },
            3000);
    if (r.cmd == am::Cmd::kPersistList) return Run([](const Ctx&) { return PersistList(); }, 3000);
    if (r.cmd == am::Cmd::kPersistClear)
        return Run(
            [](const Ctx&) {
                const size_t n = g_kept.size();
                g_kept.clear();
                g_kept_n = 0;
                CollClear();
                return "{\"ok\":true,\"cleared\":" + Num(static_cast<long long>(n)) + "," + PersistTotals() + "}";
            },
            3000);
    std::vector<uint8_t> file;
    if (!ReadPayloadFile(r.path, &file, &err)) return RefusedEarly(err);
    auto p = std::make_shared<am::Payload>();
    if (!am::ParsePayload(std::move(file), p.get(), &err)) return RefusedEarly(err);
    auto data = std::make_shared<const uint8_t*>(nullptr);  // the CPU data the render apply wrote (set on the patch-system thread)
    auto waited = std::make_shared<bool>(false);            // F2: the patch was not ready: the payload is kept pending (KeepPending)
    const std::string rep = Run(
        [p, data, waited](const Ctx& c) {
            const std::string r = ApplyNow(c, *p, false, data.get(), waited.get());
            return *waited ? KeepPending(p, r) : r;
        },
        3000);
    // LT-3: the collision tree, at kPostSim (game thread, after the step), once the render arrays (the surface contacts sample) are in
    const am::PayloadArray* tree = nullptr;
    for (const auto& a : p->arrays)
        if (a.name == cm::kTreeArray) tree = &a;
    if (!tree) return WithField(rep, "collision", "null");
    if (*waited)
        return WithField(rep, "collision", "{\"ok\":true,\"applied\":false,\"pending\":true,\"why\":\"kept: written after the ground, when the patch is constructed\"}");
    if (!*data) return WithField(rep, "collision", "{\"ok\":false,\"applied\":false,\"why\":\"the render arrays were not applied\"}");
    const uint8_t* want = *data;
    return WithField(rep, "collision", game_jobs::Run(game_jobs::kPostSim, "lt collision", [p, tree, want] {
        return CollJob([&] {
            return CollApplyLocked(p->x, p->z, tree->bytes, static_cast<size_t>(tree->size), tree->crc, tree->has_base, tree->base, p->stroke, want,
                                   CollMode::kApply);
        });
    }, 2000));
}

}  // namespace

void SetCraterTuning(const crater_math::Tuning& t) { g_cr_tuning = t; }

namespace {
float CraterIni(const std::wstring& ini, const wchar_t* key, float def) {
    wchar_t buf[64] = {};
    GetPrivateProfileStringW(L"craters", key, L"", buf, 64, ini.c_str());
    if (!buf[0]) return def;
    wchar_t* end = nullptr;
    const float v = std::wcstof(buf, &end);
    return end && end != buf && std::isfinite(v) ? v : def;
}

// [craters] tuning, re-read at most once a second (explosions come in bursts; commands and explosions both see ini edits).
void RefreshCraterTuning() {
    static std::atomic<ULONGLONG> next{0};
    const ULONGLONG now = GetTickCount64();
    if (now < next.load()) return;
    next = now + 1000;
    const std::wstring ini = GameDir() + L"jc3mod.ini";
    crater_math::Tuning t;
    t.radius_scale = CraterIni(ini, L"radius_scale", t.radius_scale);
    t.min_radius = CraterIni(ini, L"min_radius", t.min_radius);
    t.max_radius = CraterIni(ini, L"max_radius", t.max_radius);
    t.depth_ratio = CraterIni(ini, L"depth_ratio", t.depth_ratio);
    t.max_depth = CraterIni(ini, L"max_depth", t.max_depth);
    t.life_s = CraterIni(ini, L"life_s", t.life_s);
    t.max_craters = static_cast<int>(CraterIni(ini, L"max_craters", static_cast<float>(t.max_craters)));
    t.ground_tolerance = CraterIni(ini, L"ground_tolerance", t.ground_tolerance);
    g_cr_tuning = t;
}
}  // namespace

bool QueueCrater(float x, float y, float z, float explosion_radius) {
    CraterReq q;
    RefreshCraterTuning();
    q.x = x, q.y = y, q.z = z, q.expl_radius = explosion_radius, q.ground_check = true;
    crater_math::FromExplosion(g_cr_tuning, explosion_radius, &q.R, &q.D);
    EnsureCraterTick();
    std::lock_guard<std::mutex> l(g_cr_lock);
    if (g_cr_in.size() >= 64) return false;  // a burst (airstrike): the rest go without craters
    g_cr_in.push_back(q);
    ++g_cr_in_n;
    return true;
}

// `crater X Z R D` (R crater radius, D depth, metres; no ground check), `crater status`, `crater clear` (every crater back now).
std::string HandleCrater(const std::vector<std::string>& a) {
    RefreshCraterTuning();
    if (a.size() >= 2 && a[1] == "status") return CraterStatus();
    if (!GetPrivateProfileIntW(L"craters", L"enabled", 0, (GameDir() + L"jc3mod.ini").c_str()))
        return Error("craters are off: set [craters] enabled=1 in jc3mod.ini");
    if (a.size() >= 2 && a[1] == "clear")
        return Run([](const Ctx& c) {
            const size_t n = g_craters.size();
            while (!g_craters.empty()) RestoreCrater(c, g_craters.front()), g_craters.pop_front();
            g_craters_n = 0;
            return "{\"ok\":true,\"restored\":" + Num(static_cast<long long>(n)) + "}";
        }, 3000);
    double v[4];
    if (a.size() != 5) return Error("usage: crater X Z R D | crater status | crater clear");
    for (int k = 0; k < 4; ++k)
        if (!lm::ParseNum(a[1 + k], &v[k])) return Error("usage: crater X Z R D (world metres)");
    if (v[2] < 0.5 || v[2] > 25 || v[3] <= 0 || v[3] > 12) return Error("crater: R 0.5..25 m, D 0..12 m");
    CraterReq q;
    q.x = static_cast<float>(v[0]), q.z = static_cast<float>(v[1]), q.R = static_cast<float>(v[2]), q.D = static_cast<float>(v[3]);
    q.done = std::make_shared<std::promise<std::string>>();
    auto fut = q.done->get_future();
    EnsureCraterTick();
    {
        std::lock_guard<std::mutex> l(g_cr_lock);
        g_cr_in.push_back(q);
        ++g_cr_in_n;
    }
    if (fut.wait_for(std::chrono::milliseconds(5000)) != std::future_status::ready)
        return Error("crater: no answer within 5 s (game paused, loading, or the kPostSim / patch-system hooks are not running)");
    return fut.get();
}

std::string Handle(const std::vector<std::string>& args) {
    if (am::IsApplyCommand(args)) return HandleApply(args);
    if (args.size() >= 2 && args[0] == "lt" && args[1] == "restream") return HandleRestream(args);
    if (args.size() == 2 && args[0] == "lt" && args[1] == "loaded") return Run([](const Ctx& c) { return Loaded(c); }, 3000);
    lm::ProbeRequest r;
    std::string err;
    if (!lm::ParseProbe(args, &r, &err, OriginX(), OriginZ())) return Error(err);
    if (!config::GateOn(config::Gate::kLiveTerrain)) return Error("live terrain probe is off: " + config::GateOff(config::Gate::kLiveTerrain));
    if (!g_warned.exchange(true)) LOG("live_terrain: first probe (read-only; runs in the UpdatePatchSystem hook)");
    if (r.list) return Run([](const Ctx& c) { return List(c); }, 3000);
    return Run([r](const Ctx& c) { return Probe(c, r); }, 3000);
}

}  // namespace jc3mod::features::live_terrain

// --- S3D-ENG (sculpt3d_live): the engine objects of one loaded patch, through the walks above (additive; one definition) ---------
namespace jc3mod::features::live_terrain {

namespace {
std::mutex g_edit_lock;
uint64_t g_edit_seq = 0;
std::map<std::tuple<int, int, int>, uint64_t> g_edited;  // (lod, x, z) -> the number of its last edit
}  // namespace

uint64_t EditSeq() {
    std::lock_guard<std::mutex> l(g_edit_lock);
    return g_edit_seq;
}

void StampEdit(int lod, int x, int z) {
    std::lock_guard<std::mutex> l(g_edit_lock);
    g_edited[{lod, x, z}] = ++g_edit_seq;
}

bool EditedSince(int lod, int x, int z, uint64_t seq) {
    std::lock_guard<std::mutex> l(g_edit_lock);
    const auto it = g_edited.find({lod, x, z});
    return it != g_edited.end() && it->second > seq;
}

bool FilePositions(int x, int z, const uint8_t* data, uint32_t* crc) {
    const Kept* k = FindKept(x, z);
    if (!k || k->pending || k->sig.data != data) return false;
    for (const auto& [name, c] : k->file)
        if (name == "positions") return *crc = c, true;
    return false;
}

void PatchReplaced(int x, int z) {
    DropKept(x, z);
    DropSaved(x, z);
}

uint32_t CollisionPrint(float x, float z) {
    const uint8_t* p = PhysTableEntry(lm::PatchOf(x, 9, OriginX()), lm::PatchOf(z, 9, OriginZ()));
    uint8_t bodies[kPhysHk - kPhysBodyCount] = {};  // m_BodyCount, m_BodyId[16]
    if (!p || !SafeRead(p + kPhysBodyCount, bodies, sizeof bodies)) return 0;
    int n = 0;
    memcpy(&n, bodies, sizeof n);
    n = std::min(std::max(n, 0), static_cast<int>((sizeof bodies - sizeof n) / sizeof(uint32_t)));
    return n ? std::max(1u, lm::Crc32(0, bodies + sizeof n, static_cast<size_t>(n) * sizeof(uint32_t))) : 0;
}

PatchObjects FindPatchObjects(void* patch_system, int lod, int x, int z) {
    PatchObjects o;
    Ctx c;
    c.ps = static_cast<uint8_t*>(patch_system);
    c.lm = Rd<uint8_t*>(reinterpret_cast<uint8_t*>(ExeAddress(kLandscapeManager)), 0, nullptr);
    if (!c.ps || !c.lm || Ptr(c.lm, kLmPatchSystem) != c.ps) return o.why = "no landscape / patch system", o;
    if (!FindStreamSystem(&c)) return o.why = "SStreamPatchSystem not found", o;
    const Found f = FindTerrain(c, lod, x, z);
    if (!f.u) return o.why = f.why, o;
    o.user = f.u, o.data = f.data, o.stream_hdr = f.hdr;
    // the stream map holding it, and the physics type's user context (SPhysicsStreamPatchCtx: message port, allocator) by type hash
    for (size_t i = 0; i < kSsMapCount; ++i) {
        uint8_t* sm = c.ss + kSsMaps + i * kSsMapSize;
        uint8_t* pm = Ptr(sm, kSmPatchMap);
        if (!pm || !f.hdr) continue;
        uint8_t* hdrs = Ptr(pm, kMapHeaders);
        const uint16_t pool = Rd<uint16_t>(pm, kMapPool);
        if (!hdrs || f.hdr < hdrs || f.hdr >= hdrs + static_cast<size_t>(pool) * kHdrSize) continue;
        Type t[kMaxTypes];
        const int nt = Types(sm, t);
        const int hl = static_cast<int>(Rd<uint32_t>(pm, kMapLod));
        const int slot = static_cast<int>((f.hdr - hdrs) / kHdrSize);
        for (int k = 0; k < nt; ++k) {
            if (t[k].hash == kPhysicsTypeHash) o.phys_type_ctx = Ptr(t[k].p, 0x8);  // SStreamPatchType.m_UserCtx
            if (t[k].lod != lod || !t[k].user || o.render_type_ctx) continue;
            const long long ix = lm::UserIndex(x, z, x >> (hl - lod), z >> (hl - lod), hl, lod, t[k].sub, slot);
            if (ix >= 0 && Ptr(t[k].user, 8 * static_cast<size_t>(ix)) == o.user) o.render_type_ctx = Ptr(t[k].p, 0x8);
        }
        break;
    }
    if (lod == 9) o.phys = PhysTableEntry(x, z);
    // the render map (STerrainPatchSystem.m_TerrainPatchMap[lod - 9]) and its header slot
    uint8_t* tps = Ptr(c.lm, kLmTerrainPs);
    uint8_t* rmap = (lod >= 9 && lod <= 12) ? Ptr(tps, kTpsMaps + 8 * static_cast<size_t>(lod - 9)) : nullptr;
    if (rmap && MapIndex(c, rmap) >= 0 && static_cast<int>(Rd<uint32_t>(rmap, kMapLod)) == lod) {
        const int rs = FindSlot(rmap, x, z);
        if (rs >= 0) o.render_map = rmap, o.render_slot = rs, o.render_hdr = HeaderAt(rmap, rs);
    }
    o.terrain_ctx = Ptr(tps, kTpsCtx);
    if (!o.render_hdr) o.why = "LOD " + Num(lod) + " render map holds no header for " + Num(x) + "," + Num(z);
    return o;
}

}  // namespace jc3mod::features::live_terrain
