// RL-10 live vegetation probe (see live_veg.h; build/reports/rl10-trees.md). Every layout below is the final PDB's
// (tools/re/pdb_types.py JustCause3_final.pdb), checked against the retail code named (ghidra-projects/out/rl10_a.c, rl10_b.c,
// bt_e.c, bt_f.c, bt_h.c, lt_c.c):
//
// CLandscapeManager, SPatchSystem, SPatchMap, SPatchHeader, the stream patch system / map / context / type: patch_system_layout.h
//   (one definition, shared with hot_reload, world_reload and live_terrain).
// InstanceDataPatch block (the type 0xfd88832a's data pointer, SInstanceDataPatch 0x30): +0 PatchX, +4 PatchZ, +8 PatchLod, +0x10 layers
//   (SInstanceDataLayer 0x80: +0 name, +4 / +0x10 bounds, +0x20 instances, +0x28 count, +0x30 used types, +0x38 count), count +0x18.
//   Read by GenerateInstances 0x1410c7b20 -> CollectVegetationObjects 0x1410c75b0 (model patches) and BillboardPatch 0x1410cf110 ->
//   AddBillboards 0x1410ceb00, both when a patch is constructed; physics patches copy from the model patch (CopyInstances 0x1410c2330).
// SVegetationSystem: +0 SVegetationWorld* (layer arrays: +0x00 forest 0x48, +0x10 billboard 0x34, +0x20 model 0x38, +0x30 physics 0x18;
//   count at +8 of each), +0x122088 patch system, maps: +0x122090 forest[4], +0x1220b0 billboard[16], +0x122130 model[16], +0x1221b0
//   physics[16] (VegetationSystemReloadAllPatches 0x140335480 walks the same four groups).
// Patch constants: model SVegetationModelPatchConstants (0xe0: +8 instance count, +0xc capacity, +0x28 output count, +0x90 creation
//   stage, +0xb5 data available, +0xb6 GPU sampled); billboard SBillboardPatchConstants (0x118: +0xec tree count, +0xf0 visible);
//   physics SVegetationPhysicsPatchConstants (0x20: +8 CBreakableTreePatch id, +0x10 state, +0x14 instances, +0x18 capacity).
// Type contexts: model SVegetationModelPatchContext (+0x330028 instance block LOD, -1 none; +0x33002c its stream LOD, +0x330038 range,
//   +0x330044 channel, +0x330050 layer index); billboard SBillboardPatchContext (+0x30 source layer).

#include "features/live_veg.h"

#include <Windows.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <memory>
#include <cstdio>
#include <cstring>
#include <functional>
#include <map>
#include <string>
#include <tuple>
#include <vector>

#include "code_patch.h"
#include "config.h"
#include "features/game_jobs.h"
#include "features/live_terrain.h"  // ReadPayloadFile (one payload-path rule for lt / rl / veg)
#include "features/live_veg_math.h"
#include "features/patch_system.h"  // the landscape's patch system and its flagged-for-delete list (one reader for F9 / vegx / veg)
#include "features/world_size.h"
#include "log.h"

namespace jc3mod::features::live_veg {
namespace {

namespace vm = jc3mod::live_veg_math;
namespace lm = jc3mod::live_terrain_math;

// CLandscapeManager / SPatchSystem / SPatchMap / SPatchHeader / stream patch layouts: patch_system_layout.h (one definition)
using namespace jc3mod::patch_system;
constexpr size_t kIdpX = 0x0, kIdpZ = 0x4, kIdpLod = 0x8, kIdpLayers = 0x10, kIdpLayerCount = 0x18;
constexpr size_t kLayName = 0x0, kLayMin = 0x4, kLayMax = 0x10, kLayInst = 0x20, kLayCount = 0x28, kLayUsedCount = 0x38;
constexpr size_t kVsWorld = 0x0, kVsPatchSystem = 0x122088, kVsNumLayers = 0x122230;
constexpr size_t kModelCtxBlockLod = 0x330028, kModelCtxBlockStreamLod = 0x33002c, kModelCtxRange = 0x330038, kModelCtxChannel = 0x330044,
                 kModelCtxLayerIndex = 0x330050;
constexpr size_t kBillboardCtxSource = 0x30;

enum GroupKind { kForest = 0, kBillboard = 1, kModel = 2, kPhysics = 3 };
struct Group {
    const char* name;
    size_t world_off, stride, maps, const_size;
    uint32_t max;
};
constexpr Group kGroups[4] = {{"forest", 0x00, 0x48, 0x122090, 0, 4},
                              {"billboard", 0x10, 0x34, 0x1220b0, 0x118, 16},
                              {"model", 0x20, 0x38, 0x122130, 0xe0, 16},
                              {"physics", 0x30, 0x18, 0x1221b0, 0x20, 16}};

// --- guarded reads ------------------------------------------------------------------------------------------------------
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

// CRC-32 (zlib) of [p, p + n) read in guarded 64 KB pieces; false when a byte faulted.
bool CrcOf(const uint8_t* p, size_t n, uint32_t* crc) {
    static thread_local uint8_t buf[0x10000];
    uint32_t c = 0;
    for (size_t off = 0; off < n;) {
        const size_t k = n - off < sizeof buf ? n - off : sizeof buf;
        if (!SafeRead(p + off, buf, k)) return false;
        c = lm::Crc32(c, buf, k);
        off += k;
    }
    *crc = c;
    return true;
}

// --- JSON bits ----------------------------------------------------------------------------------------------------------
std::string Q(const std::string& s) { return game_jobs::Quote(s); }
std::string Num(long long v) { return std::to_string(v); }
std::string F(double v) {
    char b[48];
    snprintf(b, sizeof b, "%.3f", v == v ? v : 0.0);
    return b;
}
std::string HexP(const void* p) {
    char b[32];
    snprintf(b, sizeof b, "\"0x%llx\"", static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(p)));
    return b;
}
std::string Hex8(uint32_t v) {
    char b[16];
    snprintf(b, sizeof b, "\"%08x\"", v);
    return b;
}
std::string Bool(bool b) { return b ? "true" : "false"; }
std::string Error(const std::string& m) { return "{\"ok\":false,\"error\":" + Q(m) + "}"; }
std::string Floats(const uint8_t* p, size_t off, int n) {
    std::string o = "[";
    for (int i = 0; i < n; ++i) o += (i ? "," : "") + F(Rd<float>(p, off + 4 * i));
    return o + "]";
}

double OriginX() { return world_size::WorldSquare().origin_x; }
double OriginZ() { return world_size::WorldSquare().origin_z; }

// --- engine objects -----------------------------------------------------------------------------------------------------
struct Ctx {
    uint8_t* lm = nullptr;  // CLandscapeManager
    uint8_t* ps = nullptr;  // SPatchSystem
    uint8_t* vs = nullptr;  // SVegetationSystem
    uint8_t* ss = nullptr;  // SStreamPatchSystem
    std::string err;
};

int MapIndex(const Ctx& c, const uint8_t* map) {
    const uint8_t* first = c.ps + kPsMaps;
    if (!map || map < first || map >= first + kMapCount * kMapSize || (map - first) % kMapSize) return -1;
    return static_cast<int>((map - first) / kMapSize);
}

uint8_t* HeaderAt(const uint8_t* map, int slot) {
    uint8_t* h = Ptr(map, kMapHeaders);
    return h ? h + static_cast<size_t>(slot) * kHdrSize : nullptr;
}

// Header slot of patch (x, z) of the map's own LOD through its entry grid (PatchSystemUpdate's flag lookup); -1 = none.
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
    char b[320];
    snprintf(b, sizeof b,
             "{\"slot\":%d,\"x\":%d,\"z\":%d,\"lod\":%u,\"status\":\"%04x\",\"user\":%u,\"dep_refs\":%u,\"dyn\":\"0x%llx\",\"dyn_size\":%u}", slot,
             Rd<int16_t>(h, kHdrX), Rd<int16_t>(h, kHdrZ), Rd<uint8_t>(h, kHdrLod), Rd<uint16_t>(h, kHdrStatus), Rd<uint8_t>(h, kHdrUser),
             Rd<uint16_t>(h, kHdrDepRef), static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(Ptr(h, kHdrDyn))),
             Rd<uint32_t>(h, kHdrDynSize));
    return b;
}

// Offset of p from the stream header's m_DynamicMemory (RL-10a: blocks, their layers and instances sit at 0 .. 0x51000 past it, one
// contiguous ADF instance; +0xc m_DynamicSize is not that buffer's length, so no upper bound is checked here).
std::string DynOff(const uint8_t* h, const uint8_t* p) {
    const uint8_t* d = Ptr(h, kHdrDyn);
    return d && p ? Num(static_cast<long long>(p - d)) : std::string("null");
}

std::string MapBrief(const Ctx& c, const uint8_t* map) {
    int32_t win[4] = {0, 0, 0, 0};
    SafeRead(map + kMapMinX, win, sizeof win);
    const uint16_t pool = Rd<uint16_t>(map, kMapPool);
    int loaded = 0, constructed = 0;
    for (int s = 0; s < pool && s < 4096; ++s) {
        const uint16_t st = Rd<uint16_t>(HeaderAt(map, s), kHdrStatus);
        if (st & 0xfff) ++loaded;
        if (st & 1) ++constructed;
    }
    std::string deps = "[";
    const int nd = Rd<int>(map, kMapDepCount);
    for (int j = 0; j < nd && j < 8; ++j) deps += (j ? "," : "") + Num(MapIndex(c, Ptr(map, kMapDeps + 8 * j)));
    deps += "]";
    return "{\"index\":" + Num(MapIndex(c, map)) + ",\"name\":" + Hex8(Rd<uint32_t>(map, kMapName)) + ",\"lod\":" +
           Num(Rd<uint32_t>(map, kMapLod)) + ",\"pool\":" + Num(pool) + ",\"window\":[" + Num(win[0]) + "," + Num(win[1]) + "," +
           Num(win[2]) + "," + Num(win[3]) + "],\"loaded\":" + Num(loaded) + ",\"constructed\":" + Num(constructed) +
           ",\"const_size\":" + Num(Rd<uint32_t>(map, kMapConstSize)) + ",\"deps\":" + deps + "}";
}

std::string LayerRecordJson(int g, const uint8_t* r) {
    std::string o = "{\"name\":" + Hex8(Rd<uint32_t>(r, 0));
    switch (g) {
        case kForest:
            o += ",\"stream_lod\":" + Num(Rd<int>(r, 0x8)) + ",\"patch_lod\":" + Num(Rd<int>(r, 0xc)) + ",\"width\":" + Num(Rd<int>(r, 0x10)) +
                 ",\"range\":" + F(Rd<float>(r, 0x14));
            break;
        case kBillboard:
            o += ",\"channel\":" + Num(Rd<int>(r, 0x4)) + ",\"stream_lod\":" + Num(Rd<int>(r, 0xc)) + ",\"patch_lod\":" + Num(Rd<int>(r, 0x10)) +
                 ",\"width\":" + Num(Rd<int>(r, 0x14)) + ",\"range\":" + F(Rd<float>(r, 0x18)) + ",\"fade_in\":" + F(Rd<float>(r, 0x20)) +
                 ",\"fade_out\":" + F(Rd<float>(r, 0x28)) + ",\"source\":" + Hex8(Rd<uint32_t>(r, 0x30));
            break;
        case kModel:
            o += ",\"channel\":" + Num(Rd<int>(r, 0x4)) + ",\"stream_lod\":" + Num(Rd<int>(r, 0xc)) + ",\"patch_lod\":" + Num(Rd<int>(r, 0x10)) +
                 ",\"width\":" + Num(Rd<int>(r, 0x14)) + ",\"range\":" + F(Rd<float>(r, 0x18)) + ",\"density\":" + F(Rd<float>(r, 0x1c));
            break;
        default:
            o += ",\"patch_lod\":" + Num(Rd<int>(r, 0x8)) + ",\"width\":" + Num(Rd<int>(r, 0xc)) + ",\"range\":" + F(Rd<float>(r, 0x10)) +
                 ",\"source\":" + Hex8(Rd<uint32_t>(r, 0x14));
    }
    return o + "}";
}

// The group's map i and its layer record (nullptr when out of range).
uint8_t* GroupMap(const Ctx& c, int g, uint32_t i) { return i < kGroups[g].max ? Ptr(c.vs, kGroups[g].maps + 8 * i) : nullptr; }
uint32_t GroupCount(const Ctx& c, int g) { return Rd<uint32_t>(Ptr(c.vs, kVsWorld), kGroups[g].world_off + 8); }
uint8_t* GroupRecord(const Ctx& c, int g, uint32_t i) {
    uint8_t* arr = Ptr(Ptr(c.vs, kVsWorld), kGroups[g].world_off);
    return arr ? arr + i * kGroups[g].stride : nullptr;
}

std::string TypeContextJson(int g, const uint8_t* ctx) {
    if (!ctx) return "null";
    if (g == kModel)
        return "{\"block_lod\":" + Num(Rd<int>(ctx, kModelCtxBlockLod, -99)) + ",\"block_stream_lod\":" + Num(Rd<int>(ctx, kModelCtxBlockStreamLod, -99)) +
               ",\"range\":" + F(Rd<float>(ctx, kModelCtxRange)) + ",\"channel\":" + Num(Rd<int>(ctx, kModelCtxChannel, -99)) +
               ",\"layer_index\":" + Num(Rd<int>(ctx, kModelCtxLayerIndex, -99)) + "}";
    if (g == kBillboard) return "{\"source\":" + Hex8(Rd<uint32_t>(ctx, kBillboardCtxSource)) + "}";
    return "{}";
}

std::string ConstantsJson(int g, const uint8_t* k) {
    if (!k) return "null";
    switch (g) {
        case kModel:
            return "{\"instances\":" + Num(Rd<int>(k, 0x8)) + ",\"capacity\":" + Num(Rd<int>(k, 0xc)) + ",\"outputs\":" + Num(Rd<int>(k, 0x28)) +
                   ",\"stage\":" + Num(Rd<int>(k, 0x90)) + ",\"data_available\":" + Bool(Rd<uint8_t>(k, 0xb5) != 0) +
                   ",\"gpu_sampled\":" + Bool(Rd<uint8_t>(k, 0xb6) != 0) + ",\"desc\":" + HexP(Ptr(k, 0x0)) + ",\"aabb\":" + Floats(k, 0xc0, 6) + "}";
        case kBillboard:
            return "{\"trees\":" + Num(Rd<int>(k, 0xec)) + ",\"visible\":" + Bool(Rd<uint8_t>(k, 0xf0) != 0) + "}";
        case kPhysics: {
            char b[48];
            snprintf(b, sizeof b, "\"%012llx\"", static_cast<unsigned long long>(Rd<uint64_t>(k, 0x8)));
            return "{\"state\":" + Num(Rd<int>(k, 0x10)) + ",\"instances\":" + Num(Rd<int>(k, 0x14)) + ",\"capacity\":" + Num(Rd<int>(k, 0x18)) +
                   ",\"breakable_patch\":" + b + ",\"models\":" + HexP(Ptr(k, 0x0)) + "}";
        }
        default:
            return "{}";
    }
}

// --- stream maps and their InstanceDataPatch type ---------------------------------------------------------------------------
struct StreamType {
    uint8_t* sm = nullptr;   // SStreamPatchMap
    uint8_t* map = nullptr;  // its SPatchMap
    uint8_t* t = nullptr;    // SStreamPatchType
    int stream_lod = 0, lod = 0, sub = 0;
};

// Every stream map's InstanceDataPatch type (CLandscapeManager +0x70[LOD]).
std::vector<StreamType> InstanceTypes(const Ctx& c) {
    std::vector<StreamType> out;
    for (size_t L = 0; L < kLmStreamMapCount; ++L) {
        uint8_t* sm = Ptr(c.lm, kLmStreamMaps + 8 * L);
        if (!sm) continue;
        uint8_t* ctx = sm + kSmContext;
        const int n = Rd<int>(ctx, kCtxTypeCount);
        for (int i = 0; i < n && i < static_cast<int>(kMaxTypes); ++i) {
            uint8_t* t = ctx + kCtxTypes + i * kTypeSize;
            if (Rd<uint32_t>(t, kTypeHash) != vm::kInstanceDataType || Ptr(t, kTypeMap) != sm) continue;
            StreamType s;
            s.sm = sm, s.map = Ptr(sm, kSmPatchMap), s.t = t, s.stream_lod = static_cast<int>(L), s.lod = Rd<int>(t, kTypeLod),
            s.sub = Rd<int>(t, kTypeSub);
            out.push_back(s);
        }
    }
    return out;
}

// The block of tile (tx, tz) at the type's LOD: its stream header (slot, or -1) and the block pointer.
uint8_t* BlockOf(const StreamType& s, int tx, int tz, int* slot, uint8_t** header) {
    *slot = -1, *header = nullptr;
    const int ml = static_cast<int>(Rd<uint32_t>(s.map, kMapLod));
    const int hx = vm::Coarser(tx, s.lod, ml), hz = vm::Coarser(tz, s.lod, ml);
    *slot = FindSlot(s.map, hx, hz);
    if (*slot < 0) return nullptr;
    *header = HeaderAt(s.map, *slot);
    const long long ix = lm::UserIndex(tx, tz, hx, hz, Rd<uint8_t>(*header, kHdrLod), s.lod, s.sub, *slot);
    uint8_t* user = Ptr(s.t, kTypeUser);
    return ix >= 0 && user ? Ptr(user, 8 * static_cast<size_t>(ix)) : nullptr;
}

std::string InstanceLayersJson(const uint8_t* idp, const uint8_t* header, int tx, int tz, int lod) {
    const uint32_t n = Rd<uint32_t>(idp, kIdpLayerCount);
    uint8_t* layers = Ptr(idp, kIdpLayers);
    std::string o = "[";
    for (uint32_t i = 0; i < n && i < vm::kMaxLayers; ++i) {
        const uint8_t* L = layers ? layers + i * vm::kLayerSize : nullptr;
        const uint32_t count = Rd<uint32_t>(L, kLayCount);
        uint8_t* inst = Ptr(L, kLayInst);
        const size_t bytes = static_cast<size_t>(count) * vm::kInstanceSize;
        uint32_t crc = 0;
        const bool crc_ok = count <= vm::kMaxInstances && (!count || CrcOf(inst, bytes, &crc));
        o += (i ? "," : "") + std::string("{\"name\":") + Hex8(Rd<uint32_t>(L, kLayName)) + ",\"min\":" + Floats(L, kLayMin, 3) +
             ",\"max\":" + Floats(L, kLayMax, 3) + ",\"count\":" + Num(count) + ",\"instances\":" + HexP(inst) + ",\"dyn_off\":" +
             DynOff(header, inst) + ",\"crc\":" + (crc_ok ? Hex8(crc) : "null") + ",\"used_types\":" + Num(Rd<uint32_t>(L, kLayUsedCount));
        uint8_t rec[vm::kInstanceSize];
        if (count && SafeRead(inst, rec, sizeof rec)) {
            const vm::Instance in = vm::Decode(rec);
            double x, y, z;
            vm::WorldOf(in, tx, tz, lod, OriginX(), OriginZ(), &x, &y, &z);
            o += ",\"first\":{\"x\":" + F(x) + ",\"y\":" + F(y) + ",\"z\":" + F(z) + ",\"hash\":" + Hex8(in.hash) + ",\"flags\":" + Num(in.flags) + "}";
        }
        o += "}";
    }
    return o + "]";
}

std::string BlockJson(const Ctx& c, const StreamType& s, int tx, int tz) {
    int slot;
    uint8_t* h;
    uint8_t* idp = BlockOf(s, tx, tz, &slot, &h);
    const double sz = vm::TileSize(s.lod), x0 = OriginX() + tx * sz, z0 = OriginZ() + tz * sz;
    std::string o = "{\"stream_lod\":" + Num(s.stream_lod) + ",\"map\":" + Num(MapIndex(c, s.map)) + ",\"type_lod\":" + Num(s.lod) + ",\"sub\":" + Num(s.sub) +
                    ",\"tile\":[" + Num(tx) + "," + Num(tz) + "],\"box\":[" + F(x0) + "," + F(z0) + "," + F(x0 + sz) + "," + F(z0 + sz) + "]";
    o += ",\"header\":" + (h ? HeaderJson(h, slot) : std::string("null")) + ",\"block\":" + HexP(idp);
    if (idp) {
        o += ",\"dyn_off\":" + DynOff(h, idp) + ",\"patch\":[" + Num(Rd<int>(idp, kIdpX)) + "," + Num(Rd<int>(idp, kIdpZ)) + "," +
             Num(Rd<int>(idp, kIdpLod)) + "],\"layers\":" + InstanceLayersJson(idp, h, tx, tz, s.lod);
    }
    return o + "}";
}

// One vegetation map's patch at world (wx, wz): header, constants, its dependency headers.
std::string VegPatchJson(const Ctx& c, int g, uint32_t i, double wx, double wz) {
    uint8_t* map = GroupMap(c, g, i);
    const int ml = static_cast<int>(Rd<uint32_t>(map, kMapLod));
    const int px = lm::PatchOf(wx, ml, OriginX()), pz = lm::PatchOf(wz, ml, OriginZ());
    const int slot = FindSlot(map, px, pz);
    std::string o = "{\"group\":" + Q(kGroups[g].name) + ",\"i\":" + Num(i) + ",\"map\":" + Num(MapIndex(c, map)) + ",\"lod\":" + Num(ml) +
                    ",\"patch\":[" + Num(px) + "," + Num(pz) + "],\"layer\":" + LayerRecordJson(g, GroupRecord(c, g, i)) +
                    ",\"ctx\":" + TypeContextJson(g, Ptr(map, kMapTypeCtx));
    if (slot < 0) return o + ",\"header\":null}";
    uint8_t* h = HeaderAt(map, slot);
    const uint32_t cs = Rd<uint32_t>(map, kMapConstSize);
    uint8_t* mem = Ptr(map, kMapConstMem);
    uint8_t* k = mem ? mem + static_cast<size_t>(slot) * cs : nullptr;
    o += ",\"header\":" + HeaderJson(h, slot) + ",\"const_ok\":" + Bool(!kGroups[g].const_size || cs == kGroups[g].const_size) +
         ",\"constants\":" + (cs == kGroups[g].const_size ? ConstantsJson(g, k) : std::string("null")) + ",\"deps\":[";
    const int nd = Rd<int>(map, kMapDepCount);
    for (int j = 0; j < nd && j < 8; ++j) {
        uint8_t* d = Ptr(map, kMapDeps + 8 * j);
        const int dl = static_cast<int>(Rd<uint32_t>(d, kMapLod));
        const int dx = vm::Coarser(px, ml, dl), dz = vm::Coarser(pz, ml, dl);
        const int ds = FindSlot(d, dx, dz);
        o += (j ? "," : "") + std::string("{\"map\":") + Num(MapIndex(c, d)) + ",\"lod\":" + Num(dl) + ",\"patch\":[" + Num(dx) + "," + Num(dz) +
             "],\"header\":" + (ds >= 0 ? HeaderJson(HeaderAt(d, ds), ds) : std::string("null")) + "}";
    }
    return o + "]}";
}

std::string Probe(const Ctx& c, double wx, double wz, int only_lod) {
    std::string o = "{\"ok\":true,\"x\":" + F(wx) + ",\"z\":" + F(wz) + ",\"origin\":[" + F(OriginX()) + "," + F(OriginZ()) + "],\"blocks\":[";
    bool first = true;
    for (const StreamType& s : InstanceTypes(c)) {
        if (only_lod >= 0 && s.lod != only_lod) continue;
        const int tx = lm::PatchOf(wx, s.lod, OriginX()), tz = lm::PatchOf(wz, s.lod, OriginZ());
        o += (first ? "" : ",") + BlockJson(c, s, tx, tz);
        first = false;
    }
    o += "],\"veg_maps\":[";
    first = true;
    for (int g = 0; g < 4; ++g) {
        const uint32_t n = GroupCount(c, g);
        for (uint32_t i = 0; i < n && i < kGroups[g].max; ++i) {
            if (!GroupMap(c, g, i)) continue;
            o += (first ? "" : ",") + VegPatchJson(c, g, i, wx, wz);
            first = false;
        }
    }
    return o + "]}";
}

std::string List(const Ctx& c) {
    uint8_t* world = Ptr(c.vs, kVsWorld);
    std::string o = "{\"ok\":true,\"veg_system\":" + HexP(c.vs) + ",\"world\":" + HexP(world) + ",\"patch_system_ok\":" +
                    Bool(Ptr(c.vs, kVsPatchSystem) == c.ps) + ",\"layers\":" + Num(Rd<uint32_t>(c.vs, kVsNumLayers)) +
                    ",\"stream_sys_ok\":" + Bool(c.ss && Ptr(c.ss, kSsSystem) == c.ps) + ",\"groups\":{";
    for (int g = 0; g < 4; ++g) {
        const uint32_t n = GroupCount(c, g);
        o += (g ? "," : "") + Q(kGroups[g].name) + ":[";
        for (uint32_t i = 0; i < n && i < kGroups[g].max; ++i) {
            uint8_t* map = GroupMap(c, g, i);
            o += (i ? "," : "") + std::string("{\"i\":") + Num(i) + ",\"layer\":" + LayerRecordJson(g, GroupRecord(c, g, i)) + ",\"map\":" +
                 (map ? MapBrief(c, map) : std::string("null")) + ",\"ctx\":" + TypeContextJson(g, Ptr(map, kMapTypeCtx)) + "}";
        }
        o += "]";
    }
    o += "},\"stream_maps\":[";
    bool first = true;
    for (size_t L = 0; L < kLmStreamMapCount; ++L) {
        uint8_t* sm = Ptr(c.lm, kLmStreamMaps + 8 * L);
        if (!sm) continue;
        uint8_t* map = Ptr(sm, kSmPatchMap);
        uint8_t* ctx = sm + kSmContext;
        const int n = Rd<int>(ctx, kCtxTypeCount);
        o += (first ? "" : ",") + std::string("{\"stream_lod\":") + Num(static_cast<long long>(L)) + ",\"stream_map\":" + HexP(sm) + ",\"map\":" +
             (map ? MapBrief(c, map) : std::string("null")) + ",\"types\":[";
        first = false;
        for (int i = 0; i < n && i < static_cast<int>(kMaxTypes); ++i) {
            uint8_t* t = ctx + kCtxTypes + i * kTypeSize;
            const uint32_t hash = Rd<uint32_t>(t, kTypeHash);
            const int sub = Rd<int>(t, kTypeSub);
            o += (i ? "," : "") + std::string("{\"hash\":") + Hex8(hash) + ",\"name\":" + Q(lm::NameOf(hash)) + ",\"lod\":" + Num(Rd<int>(t, kTypeLod)) +
                 ",\"sub\":" + Num(sub) + ",\"flags\":" + Num(Rd<uint32_t>(t, kTypeFlags)) + ",\"ok\":" + Bool(Ptr(t, kTypeMap) == sm);
            if (hash == vm::kInstanceDataType && map) {  // how much is loaded: blocks, layers, instances over every header's sub-patches
                uint8_t* user = Ptr(t, kTypeUser);
                const uint16_t pool = Rd<uint16_t>(map, kMapPool);
                long long blocks = 0, layers = 0, instances = 0;
                for (int s = 0; s < pool && sub > 0 && sub <= 256; ++s) {
                    if (!(Rd<uint16_t>(HeaderAt(map, s), kHdrStatus) & 1)) continue;
                    for (int k = 0; k < sub; ++k) {
                        uint8_t* idp = Ptr(user, 8 * (static_cast<size_t>(s) * sub + k));
                        if (!idp) continue;
                        ++blocks;
                        const uint32_t nl = Rd<uint32_t>(idp, kIdpLayerCount);
                        uint8_t* ls = Ptr(idp, kIdpLayers);
                        for (uint32_t l = 0; l < nl && l < vm::kMaxLayers && ls; ++l) ++layers, instances += Rd<uint32_t>(ls + l * vm::kLayerSize, kLayCount);
                    }
                }
                o += ",\"loaded\":{\"blocks\":" + Num(blocks) + ",\"layers\":" + Num(layers) + ",\"instances\":" + Num(instances) + "}";
            }
            o += "}";
        }
        o += "]}";
    }
    return o + "]}";
}

// The engine objects of this frame; false + c->err when the landscape is not there (loading).
bool MakeCtx(Ctx* c) {
    c->lm = patch_system::LandscapeManager();
    c->ps = Ptr(c->lm, patch_system::kLmPatchSystem);
    c->vs = Ptr(c->lm, kLmVegSystem);
    c->ss = Ptr(c->lm, kLmStreamSystem);
    if (!c->lm || !c->ps) return c->err = "no CLandscapeManager / patch system (loading?)", false;
    if (!c->vs) return c->err = "no vegetation system (the CLandscapeManager's SVegetationSystem* is null)", false;
    return true;
}

bool JobIdle(const Ctx& c) { return Rd<int>(c.ps, kPsJobDone) != 0; }

// Runs `fn` on the patch-system thread (game_jobs::kPatchSystem) once the previous patch job is done (the engine's own spin), with
// the engine objects found and checked.
std::string RunOnPatchSystem(const char* what, std::function<std::string(const Ctx&)> fn) {
    return game_jobs::Run(
        game_jobs::kPatchSystem, what,
        [fn]() {
            Ctx c;
            if (!MakeCtx(&c)) return Error(c.err);
            const ULONGLONG until = GetTickCount64() + 500;
            while (!JobIdle(c) && GetTickCount64() < until) SwitchToThread();
            if (!JobIdle(c)) return Error("patch system busy (its job did not finish within 500 ms)");
            return fn(c);
        },
        3000);
}

// === RL-10 phase 2: the write path (gate `[live_veg] apply`) ===========================================================
//
// `veg set PATH` (VEG1, live_veg_math.h): per block the removal set (and Y values) relative to the FILE's records. On the patch-system
// thread with the patch job idle (no vegetation patch is being constructed, the only time anything reads a block: rl10-trees.md §1.2):
//   1. find the block as the probe does; its stream header must be plainly constructed (0x1 without 0x2 / 0x4 / 0x80);
//   2. PlanSet: the game holds the file's records (copy them: the kept original) or our last result of the same file (use the kept
//      original), else refused "stale base" (nothing written);
//   3. Result = the original with Y set and the removed records taken out (order kept: terrain_gen_vanilla.edit_patch's operation);
//      written over the layer's own array, then its count. Shrink only: never past the file's count, in the buffer the block names;
//   4. the readers are rebuilt with the engine's own flag (PatchSystemFlagPatchForDelete 0x1410d3d30): the model patches of the layer
//      that reads this block (context block LOD / stream LOD, layer name) meeting the changed records' box, and the billboard patch of
//      the tile (dependency = this stream map, source = the layer). Physics (tree collision) depends on the model patch: the engine's
//      destroy pass flags it too (ProcessPatchDestroy 0x1410d5fd0) and rebuilds it from the new model patch.
// A block whose stream patch is not loaded, or still being constructed / destroyed, is kept as a pending set (review2 #3, as `rl set`
// keeps a not_loaded piece): the watcher applies it when the block streams in holding the payload's file.
// The watcher (a kPatchSystem tick) judges every kept block with kept_rule::Decide, the stream-in rule of live roads, terrain and
// junctions (review2 #1): a new instance holding the file -> (re-)apply; holding our result -> the installed file has it, the entry goes;
// anything else -> the file wins, the entry goes. The same instance: our result -> nothing; the file -> re-apply; else -> drop.

constexpr uintptr_t kFlagPatchForDelete = 0x1410d3d30;  // void PatchSystemFlagPatchForDelete(const SPatchMap*, int x, int z)
constexpr uint16_t kStConstructed = 0x1, kStDestroying = 0x2, kStConstructing = 0x4, kStFlagged = 0x80;
constexpr size_t kMaxKept = vm::kMaxBlocks;  // (a LOD 9 file has up to 32 block layers)
constexpr int kWatchPerFrame = 64, kCrcEveryFrames = 30;

bool SafeWrite(void* dst, const void* src, size_t n) {
    if (!dst) return false;
    __try {
        memcpy(dst, src, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}


// One block layer as the game holds it now.
struct Live {
    StreamType s;
    uint8_t* header = nullptr;
    uint8_t* idp = nullptr;
    uint8_t* layer = nullptr;
    uint8_t* inst = nullptr;
    uint32_t count = 0, crc = 0;
    bool loaded = false;  // the stream header exists
    bool waits = false;   // not there yet: no stream header, or one being constructed / destroyed (a set is kept for the stream-in)
    bool ok = false;      // settled, block and layer found, readable
    std::string why;
};

Live FindLive(const Ctx& c, int L, int tl, int tx, int tz, uint32_t layer_name, bool want_crc) {
    Live lv;
    bool type = false;
    for (const StreamType& s : InstanceTypes(c)) {
        if (s.stream_lod != L || s.lod != tl) continue;
        type = true;
        lv.s = s;
        int slot;
        lv.idp = BlockOf(s, tx, tz, &slot, &lv.header);
        lv.loaded = lv.header != nullptr;
        if (!lv.header) return lv.waits = true, lv.why = "stream patch not loaded", lv;
        const uint16_t st = Rd<uint16_t>(lv.header, kHdrStatus);
        if (!(st & kStConstructed) || (st & (kStDestroying | kStConstructing | kStFlagged)))
            return lv.waits = true, lv.why = "stream patch busy (status " + Hex8(st) + ")", lv;
        if (!lv.idp) return lv.why = "no instance block for this tile", lv;
        if (Rd<int>(lv.idp, kIdpX, -999) != tx || Rd<int>(lv.idp, kIdpZ, -999) != tz || Rd<int>(lv.idp, kIdpLod, -999) != tl)
            return lv.why = "the block names another tile", lv;
        const uint32_t n = Rd<uint32_t>(lv.idp, kIdpLayerCount);
        uint8_t* layers = Ptr(lv.idp, kIdpLayers);
        for (uint32_t i = 0; i < n && i < vm::kMaxLayers && layers; ++i)
            if (Rd<uint32_t>(layers + i * vm::kLayerSize, kLayName) == layer_name) lv.layer = layers + i * vm::kLayerSize;
        if (!lv.layer) return lv.why = "the block has no layer " + Hex8(layer_name), lv;
        lv.count = Rd<uint32_t>(lv.layer, kLayCount);
        lv.inst = Ptr(lv.layer, kLayInst);
        if (lv.count > vm::kMaxInstances) return lv.why = "layer count out of range", lv;
        if (lv.count && !lv.inst) return lv.why = "layer without an instance array", lv;
        if (want_crc && lv.count && !CrcOf(lv.inst, static_cast<size_t>(lv.count) * vm::kInstanceSize, &lv.crc))
            return lv.why = "instances unreadable", lv;
        lv.ok = true;
        return lv;
    }
    if (!type) lv.why = "no InstanceDataPatch stream type at stream LOD " + Num(L) + " / tile LOD " + Num(tl);
    return lv;
}

struct Flagged {
    int model = 0, billboard = 0;
    size_t queued = 0;  // growth of the engine's flag list (its function deduplicates)
};

bool Loaded(uint16_t st) { return (st & 0xfff) && !(st & kStDestroying); }

// The engine's flag on every reader of this block layer: model patches meeting `box` (world [x0, z0, x1, z1]), the tile's billboard.
std::vector<const uint8_t*> StoredMaps(const Ctx& c) {
    std::vector<const uint8_t*> out;
    for (uint32_t i = 0; i < GroupCount(c, kModel) && i < kGroups[kModel].max; ++i) {
        const uint8_t* map = GroupMap(c, kModel, i);
        if (map && Rd<int>(Ptr(map, kMapTypeCtx), kModelCtxBlockLod, -1) >= 0) out.push_back(map);  // (-1: the layer samples the ground)
    }
    const size_t models = out.size();
    for (uint32_t i = 0; i < GroupCount(c, kPhysics) && i < kGroups[kPhysics].max; ++i) {
        const uint8_t* map = GroupMap(c, kPhysics, i);
        if (map && std::find(out.begin(), out.begin() + models, Ptr(map, kMapDeps)) != out.begin() + models) out.push_back(map);  // (made from that model map)
    }
    for (uint32_t i = 0; i < GroupCount(c, kBillboard) && i < kGroups[kBillboard].max; ++i)
        if (const uint8_t* map = GroupMap(c, kBillboard, i)) out.push_back(map);
    return out;
}

Flagged FlagReaders(const Ctx& c, const Live& lv, uint32_t layer, int tl, int tx, int tz, const double* box) {
    Flagged f;
    auto flag = reinterpret_cast<void (*)(const uint8_t*, int, int)>(ExeAddress(kFlagPatchForDelete));
    const size_t before = patch_system::FlaggedCount(c.ps);
    const double ox = OriginX(), oz = OriginZ();
    const uint32_t nm = GroupCount(c, kModel);
    for (uint32_t i = 0; i < nm && i < kGroups[kModel].max; ++i) {
        uint8_t* map = GroupMap(c, kModel, i);
        uint8_t* ctx = Ptr(map, kMapTypeCtx);
        if (!map || !ctx || Rd<int>(ctx, kModelCtxBlockLod, -99) != tl || Rd<int>(ctx, kModelCtxBlockStreamLod, -99) != lv.s.stream_lod ||
            Rd<uint32_t>(GroupRecord(c, kModel, i), 0) != layer)
            continue;
        const int ml = static_cast<int>(Rd<uint32_t>(map, kMapLod));
        const uint16_t pool = Rd<uint16_t>(map, kMapPool);
        for (int s = 0; s < pool && s < 4096; ++s) {
            const uint8_t* h = HeaderAt(map, s);
            if (!Loaded(Rd<uint16_t>(h, kHdrStatus))) continue;
            const int x = Rd<int16_t>(h, kHdrX), z = Rd<int16_t>(h, kHdrZ);
            const bool hit = box ? vm::PatchMeetsBox(x, z, ml, box[0], box[1], box[2], box[3], ox, oz) : vm::Overlaps(x, z, ml, tx, tz, tl);
            if (!hit) continue;
            flag(map, x, z);
            ++f.model;
        }
    }
    const uint32_t nb = GroupCount(c, kBillboard);
    for (uint32_t i = 0; i < nb && i < kGroups[kBillboard].max; ++i) {
        uint8_t* map = GroupMap(c, kBillboard, i);
        if (!map || Rd<uint32_t>(map, kMapLod) != static_cast<uint32_t>(tl) || Rd<uint32_t>(Ptr(map, kMapTypeCtx), kBillboardCtxSource) != layer)
            continue;
        bool reads = false;
        const int nd = Rd<int>(map, kMapDepCount);
        for (int j = 0; j < nd && j < 8; ++j) reads |= Ptr(map, kMapDeps + 8 * j) == lv.s.map;
        if (!reads) continue;
        const int slot = FindSlot(map, tx, tz);
        if (slot < 0 || !Loaded(Rd<uint16_t>(HeaderAt(map, slot), kHdrStatus))) continue;
        flag(map, tx, tz);
        ++f.billboard;
    }
    f.queued = patch_system::FlaggedCount(c.ps) - before;
    return f;
}

std::string FlaggedJson(const Flagged& f) {
    return "{\"model\":" + Num(f.model) + ",\"billboard\":" + Num(f.billboard) + ",\"queued\":" + Num(static_cast<long long>(f.queued)) + "}";
}

// What the DLL keeps per block layer it changed (patch-system thread only: jobs and the tick).
struct Kept {
    int L = 0, tl = 0, tx = 0, tz = 0;
    uint32_t layer = 0;
    vm::KeptState k;             // the file's count / CRC and our result's (has_result = false: a pending set, nothing written yet)
    std::vector<uint8_t> orig;   // the file's records (empty while pending: the stream-in brings them)
    std::array<float, 6> orig_bounds{};  // and its layer's bounds
    std::vector<uint32_t> remove;
    std::vector<vm::YEdit> y;
    std::vector<vm::Added> add;
    bool has_bounds = false;     // the edit's own bounds
    std::array<float, 6> bounds{};
    uint8_t* idp = nullptr;      // signature of the block we wrote (only compared, never dereferenced; null = whatever streams in is new)
    uint8_t* inst = nullptr;
    const char* state = "live";  // live | unloaded (a pending set: waits for its tile) | busy | reapplied | applied (a pending set, on stream-in)
    int reapplied = 0;
    long long stroke = 0;
    unsigned seen = 0;
};

bool Pending(const Kept& k) { return !k.k.has_result; }

std::vector<Kept> g_kept;
std::atomic<size_t> g_kept_n{0};
std::atomic<long long> g_total_reapplied{0}, g_total_dropped{0}, g_total_synced{0}, g_total_applied{0};

Kept* FindKept(int L, int tl, int tx, int tz, uint32_t layer) {
    for (Kept& k : g_kept)
        if (k.L == L && k.tl == tl && k.tx == tx && k.tz == tz && k.layer == layer) return &k;
    return nullptr;
}

void EraseKept(const Kept* k) {
    g_kept.erase(g_kept.begin() + (k - g_kept.data()));
    g_kept_n = g_kept.size();
}

std::string TileJson(int L, int tl, int tx, int tz, uint32_t layer) {
    return "\"stream_lod\":" + Num(L) + ",\"tile\":[" + Num(tx) + "," + Num(tz) + "," + Num(tl) + "],\"layer\":" + Hex8(layer);
}

// The arrays of block layers that got more records than their file has: the block's own array ends where the file's list does. The engine only
// follows the layer's pointer and count (CollectVegetationObjects 0x1410c75b0, the billboard and tree collision readers) and frees the block as one
// piece, never the array. One per block layer, used again for its next edits; one that got too small is kept (a reader may hold it), and the next has
// at least twice its size, so all of them together stay under twice the last. Patch-system thread only.
struct OwnArray {
    std::unique_ptr<uint8_t[]> data;
    size_t cap = 0;  // records
};
std::map<std::tuple<int, int, int, int, uint32_t>, std::vector<OwnArray>> g_own;

// Where `n` records of the layer go: the array it has when they fit (`file_n` = the records of the file's), else one of ours.
uint8_t* ArrayFor(const Live& lv, const std::tuple<int, int, int, int, uint32_t>& key, size_t n, size_t file_n) {
    auto it = g_own.find(key);
    const bool ours = it != g_own.end() && it->second.back().data.get() == lv.inst;
    if (n <= (ours ? it->second.back().cap : file_n)) return lv.inst;
    std::vector<OwnArray>& all = g_own[key];
    if (all.empty() || all.back().cap < n) {
        const size_t cap = std::max(n + n / 4, all.empty() ? 0 : 2 * all.back().cap);
        all.push_back({std::make_unique<uint8_t[]>(cap * vm::kInstanceSize), cap});
    }
    return all.back().data.get();
}

// Writes `res` (records) and the bounds into the layer. lv.inst is the array it has from then on.
bool WriteRecords(Live& lv, const std::tuple<int, int, int, int, uint32_t>& key, const std::vector<uint8_t>& res, size_t file_n,
                  const std::array<float, 6>& bounds) {
    const uint32_t n = static_cast<uint32_t>(res.size() / vm::kInstanceSize);
    uint8_t* to = ArrayFor(lv, key, n, file_n);
    if (!res.empty() && !SafeWrite(to, res.data(), res.size())) return false;
    if (to != lv.inst && !SafeWrite(lv.layer + kLayInst, &to, sizeof to)) return false;
    lv.inst = to;
    return SafeWrite(lv.layer + kLayCount, &n, sizeof n) && SafeWrite(lv.layer + kLayMin, bounds.data(), sizeof bounds);
}

uint32_t CrcOfBytes(const std::vector<uint8_t>& v) { return v.empty() ? 0 : lm::Crc32(0, v.data(), v.size()); }

// Writes `res` and `bounds` over the live layer and flags the readers of the records `changed` (file indices into `orig`, the file's records) and
// `added` (records only one of the two lists has): the one write of `veg set`, `veg revert`, the watcher's re-apply and a pending set's stream-in.
// false = the write faulted.
bool Commit(const Ctx& c, Live& lv, uint32_t layer, int tl, int tx, int tz, const std::vector<uint8_t>& orig, const std::vector<uint8_t>& res,
            const std::array<float, 6>& bounds, const std::vector<uint32_t>& changed, const std::vector<vm::Added>& added, Flagged* f) {
    if (!WriteRecords(lv, {lv.s.stream_lod, tl, tx, tz, layer}, res, orig.size() / vm::kInstanceSize, bounds)) return false;
    double box[4];
    *f = FlagReaders(c, lv, layer, tl, tx, tz, vm::BoxOf(orig.data(), changed, tx, tz, tl, OriginX(), OriginZ(), box, added) ? box : nullptr);
    return true;
}

std::array<float, 6> BoundsOf(const Live& lv) {
    std::array<float, 6> b{};
    SafeRead(lv.layer + kLayMin, b.data(), sizeof b);
    return b;
}

void EnsureTick();

// `veg set` on a block that is not there yet (no stream header, or one being constructed / destroyed): the set replaces any entry of the
// block (a set, not a delta) and waits for the stream-in, where the watcher applies it if the block holds the payload's file. An empty
// set keeps nothing: the file is what streams in.
std::string KeepPending(const vm::BlockEdit& e, long long stroke, const std::string& tag, const std::string& why) {
    if (Kept* old = FindKept(e.stream_lod, e.tl, e.tx, e.tz, e.layer)) EraseKept(old);
    if (e.Empty())
        return "{" + tag + ",\"file\":" + Num(e.count) + ",\"removed\":0,\"unloaded\":" + Q(why) + ",\"unchanged\":true}";
    if (g_kept.size() >= kMaxKept)
        return "{" + tag + ",\"refused\":" + Q("store full (" + Num(kMaxKept) + " blocks): veg forget / veg persist clear") + "}";
    g_kept.emplace_back();
    Kept& k = g_kept.back();
    g_kept_n = g_kept.size();
    k.L = e.stream_lod, k.tl = e.tl, k.tx = e.tx, k.tz = e.tz, k.layer = e.layer;
    k.k = vm::KeptState{true, e.count, e.base, 0, 0, false};
    k.remove = e.remove, k.y = e.y, k.add = e.add, k.has_bounds = e.has_bounds, k.bounds = e.bounds, k.state = "unloaded", k.stroke = stroke;
    EnsureTick();
    return "{" + tag + ",\"file\":" + Num(e.count) + ",\"removed\":" + Num(static_cast<long long>(e.remove.size())) + ",\"y\":" +
           Num(static_cast<long long>(e.y.size())) + ",\"added\":" + Num(static_cast<long long>(e.add.size())) +
           ",\"kept\":true,\"state\":\"unloaded\",\"why\":" +
           Q(why + ": kept, applied when the tile streams in") + "}";
}

std::string ApplyBlock(const Ctx& c, const vm::BlockEdit& e, long long stroke) {
    const std::string tag = TileJson(e.stream_lod, e.tl, e.tx, e.tz, e.layer);
    auto refused = [&](const std::string& why) { return "{" + tag + ",\"refused\":" + Q(why) + "}"; };
    Live lv = FindLive(c, e.stream_lod, e.tl, e.tx, e.tz, e.layer, true);
    if (!lv.ok) return lv.waits ? KeepPending(e, stroke, tag, lv.why) : refused(lv.why);
    Kept* k = FindKept(e.stream_lod, e.tl, e.tx, e.tz, e.layer);
    const bool same_buffer = k && k->inst == lv.inst && k->idp == lv.idp;
    const vm::SetPlan plan = vm::PlanSet(lv.count, lv.crc, e.count, e.base, same_buffer ? k->k : vm::KeptState{});
    if (plan == vm::SetPlan::kStale) {
        char b[200];
        snprintf(b, sizeof b, "stale base: the game holds %u records, CRC %08x; the payload's file %u, CRC %08x", lv.count, lv.crc, e.count, e.base);
        return refused(b);
    }
    std::vector<uint8_t> orig;
    std::array<float, 6> orig_bounds;
    std::vector<uint32_t> prev_remove;
    std::vector<vm::YEdit> prev_y;
    std::vector<vm::Added> prev_add;
    if (plan == vm::SetPlan::kFromKept) {
        orig = k->orig, orig_bounds = k->orig_bounds, prev_remove = k->remove, prev_y = k->y, prev_add = k->add;
    } else {
        orig_bounds = BoundsOf(lv);
        orig.resize(static_cast<size_t>(lv.count) * vm::kInstanceSize);
        if (lv.count && !SafeRead(lv.inst, orig.data(), orig.size())) return refused("instances unreadable");
        if (k) EraseKept(k), k = nullptr;  // a kept copy of another load / file
        if (g_kept.size() >= kMaxKept && !e.Empty())
            return refused("store full (" + Num(kMaxKept) + " blocks): veg forget / veg persist clear");
    }
    const std::vector<uint8_t> res = vm::Result(orig.data(), e.count, e.remove, e.y, e.add);
    const uint32_t res_n = static_cast<uint32_t>(res.size() / vm::kInstanceSize), res_crc = CrcOfBytes(res);
    const std::vector<uint32_t> changed = vm::Changed(prev_remove, prev_y, e.remove, e.y);
    const std::vector<vm::Added> added = vm::ChangedAdded(prev_add, e.add);
    std::string o = "{" + tag + ",\"plan\":" + (plan == vm::SetPlan::kFirst ? "\"first\"" : "\"kept\"") + ",\"file\":" + Num(e.count) +
                    ",\"before\":" + Num(lv.count) + ",\"after\":" + Num(res_n) + ",\"removed\":" + Num(static_cast<long long>(e.remove.size())) +
                    ",\"y\":" + Num(static_cast<long long>(e.y.size())) + ",\"added\":" + Num(static_cast<long long>(e.add.size())) +
                    ",\"changed\":" + Num(static_cast<long long>(changed.size() + added.size()));
    const bool unchanged = res_n == lv.count && res_crc == lv.crc;
    if (!unchanged) {
        Flagged f;
        if (!Commit(c, lv, e.layer, e.tl, e.tx, e.tz, orig, res, e.has_bounds ? e.bounds : orig_bounds, changed, added, &f))
            return refused("write faulted (nothing usable written: the block is re-read from its file on the next stream-in)");
        o += ",\"written\":true,\"flagged\":" + FlaggedJson(f);
        LOG("live_veg: set stream %d tile %d (%d, %d) layer %08x: %u -> %u records (%zu changed), flagged model %d billboard %d", e.stream_lod,
            e.tl, e.tx, e.tz, e.layer, lv.count, res_n, changed.size() + added.size(), f.model, f.billboard);
    } else {
        o += ",\"unchanged\":true";
    }
    if (e.Empty()) {  // the file's list again: nothing to keep
        if (k) EraseKept(k);
    } else {
        if (!k) {
            g_kept.emplace_back();
            k = &g_kept.back();
            g_kept_n = g_kept.size();
        }
        k->L = e.stream_lod, k->tl = e.tl, k->tx = e.tx, k->tz = e.tz, k->layer = e.layer;
        k->k = vm::KeptState{true, e.count, e.base, res_n, res_crc, true};
        k->orig = std::move(orig), k->orig_bounds = orig_bounds, k->remove = e.remove, k->y = e.y, k->add = e.add;
        k->has_bounds = e.has_bounds, k->bounds = e.bounds, k->idp = lv.idp, k->inst = lv.inst, k->state = "live", k->stroke = stroke;
        EnsureTick();
    }
    return o + "}";
}

// Puts the file's records back on a kept block (when the game still holds our result) and forgets it.
std::string RevertKept(const Ctx& c, Kept* k) {
    std::string o = "{" + TileJson(k->L, k->tl, k->tx, k->tz, k->layer);
    Live lv = FindLive(c, k->L, k->tl, k->tx, k->tz, k->layer, true);
    Flagged f;
    if (Pending(*k)) {
        o += ",\"restored\":null,\"why\":\"a pending set: its tile has not streamed in, nothing was written\"";
    } else if (lv.ok && lv.inst == k->inst && lv.idp == k->idp && lv.count == k->k.res_count && lv.crc == k->k.res_crc) {
        if (!Commit(c, lv, k->layer, k->tl, k->tx, k->tz, k->orig, k->orig, k->orig_bounds, vm::Changed(k->remove, k->y, {}, {}), k->add, &f))
            o += ",\"error\":\"write faulted\"";
        else
            o += ",\"restored\":" + Num(static_cast<long long>(k->k.base_count)) + ",\"flagged\":" + FlaggedJson(f);
    } else {
        o += ",\"restored\":null,\"why\":" + Q(lv.ok ? "the game does not hold our result (the file or another one is live)" : lv.why);
    }
    EraseKept(k);
    return o + "}";
}

// (a pending set has no result yet: now / crc null)
std::string KeptJson(const Kept& k) {
    const bool p = Pending(k);
    return "{" + TileJson(k.L, k.tl, k.tx, k.tz, k.layer) + ",\"state\":" + Q(k.state) + ",\"pending\":" + (p ? "true" : "false") + ",\"file\":" +
           Num(k.k.base_count) + ",\"base\":" + Hex8(k.k.base_crc) + ",\"now\":" + (p ? "null" : Num(k.k.res_count)) + ",\"crc\":" +
           (p ? "null" : Hex8(k.k.res_crc)) + ",\"removed\":" + Num(static_cast<long long>(k.remove.size())) + ",\"y\":" +
           Num(static_cast<long long>(k.y.size())) + ",\"added\":" + Num(static_cast<long long>(k.add.size())) + ",\"reapplied\":" + Num(k.reapplied) + ",\"stroke\":" + Num(k.stroke) + "}";
}

// "reapplied" / "applied" stay visible until the entry changes again (persist list shows what the watcher did)
void MarkLive(Kept& k) {
    if (strcmp(k.state, "reapplied") && strcmp(k.state, "applied")) k.state = "live";
}

// The watcher: a kept block whose signature changed (re-streamed), a pending set whose block arrived, or every kCrcEveryFrames visits
// (a full check). The rule is kept_rule::Decide (vm::Classify).
void Tick() {
    if (!g_kept_n.load(std::memory_order_relaxed)) return;
    Ctx c;
    if (!MakeCtx(&c) || !JobIdle(c)) return;  // never waits: the frame is skipped
    static size_t rr = 0;
    const size_t n = g_kept.size() < static_cast<size_t>(kWatchPerFrame) ? g_kept.size() : kWatchPerFrame;
    std::vector<size_t> drop;
    for (size_t j = 0; j < n; ++j) {
        const size_t idx = (rr + j) % g_kept.size();
        Kept& k = g_kept[idx];
        Live lv = FindLive(c, k.L, k.tl, k.tx, k.tz, k.layer, false);
        if (!lv.ok) {
            // streamed out: whatever streams in is a new instance, even in the same buffer (as live_terrain's watcher resets its signature)
            if (!lv.loaded) k.idp = k.inst = nullptr;
            k.state = Pending(k) || !lv.loaded ? "unloaded" : "busy";
            continue;
        }
        const bool fresh = Pending(k) || lv.inst != k.inst || lv.idp != k.idp;
        if (!fresh && lv.count == k.k.res_count && (++k.seen + static_cast<unsigned>(idx)) % kCrcEveryFrames) {
            MarkLive(k);
            continue;
        }
        if (lv.count && !CrcOf(lv.inst, static_cast<size_t>(lv.count) * vm::kInstanceSize, &lv.crc)) continue;
        switch (vm::Classify(lv.count, lv.crc, k.k, fresh)) {
            case kept_rule::Keep::kNone:
                MarkLive(k);
                break;
            case kept_rule::Keep::kSynced:
                LOG("live_veg: stream %d tile %d (%d, %d) layer %08x streamed in holding the kept result (%u records, CRC %08x): the installed "
                    "file has it, the entry is dropped", k.L, k.tl, k.tx, k.tz, k.layer, lv.count, lv.crc);
                ++g_total_synced;
                drop.push_back(idx);
                break;
            case kept_rule::Keep::kReapply: {
                const bool first = Pending(k);  // a pending set: the stream-in brings the file's records (is_file: count = base_count)
                std::vector<uint8_t> orig;
                if (first) {
                    orig.resize(static_cast<size_t>(lv.count) * vm::kInstanceSize);
                    if (lv.count && !SafeRead(lv.inst, orig.data(), orig.size())) continue;
                }
                const std::vector<uint8_t>& src = first ? orig : k.orig;
                const std::vector<uint8_t> res = vm::Result(src.data(), k.k.base_count, k.remove, k.y, k.add);
                if (first) k.orig_bounds = BoundsOf(lv);
                Flagged f;
                if (!Commit(c, lv, k.layer, k.tl, k.tx, k.tz, src, res, k.has_bounds ? k.bounds : k.orig_bounds, vm::Changed({}, {}, k.remove, k.y),
                            k.add, &f)) {
                    LOG("live_veg: %s of stream %d tile %d (%d, %d) faulted; dropped", first ? "stream-in apply" : "re-apply", k.L, k.tl, k.tx, k.tz);
                    drop.push_back(idx);
                    break;
                }
                k.idp = lv.idp, k.inst = lv.inst;
                if (first) {
                    k.orig = std::move(orig);
                    k.k.res_count = static_cast<uint32_t>(res.size() / vm::kInstanceSize), k.k.res_crc = CrcOfBytes(res), k.k.has_result = true;
                    k.state = "applied";
                    ++g_total_applied;
                } else {
                    k.state = "reapplied";
                    ++k.reapplied, ++g_total_reapplied;
                }
                LOG("live_veg: stream %d tile %d (%d, %d) layer %08x streamed in: %s (%u -> %u records), flagged model %d billboard %d", k.L, k.tl,
                    k.tx, k.tz, k.layer, first ? "the kept set applied" : "re-applied", lv.count, k.k.res_count, f.model, f.billboard);
                break;
            }
            case kept_rule::Keep::kDrop:
                LOG("live_veg: stream %d tile %d (%d, %d) layer %08x holds another file now (%u records, CRC %08x; the %s was made on %u, %08x): the "
                    "file wins, dropped", k.L, k.tl, k.tx, k.tz, k.layer, lv.count, lv.crc, Pending(k) ? "pending set" : "edit", k.k.base_count,
                    k.k.base_crc);
                ++g_total_dropped;
                drop.push_back(idx);
                break;
        }
    }
    rr += n;
    std::sort(drop.begin(), drop.end());
    for (size_t i = drop.size(); i-- > 0;) g_kept.erase(g_kept.begin() + drop[i]);
    g_kept_n = g_kept.size();
}

void EnsureTick() {
    static bool added = false;
    if (added) return;
    added = game_jobs::AddTick(game_jobs::kPatchSystem, &Tick);
    if (!added) LOG("live_veg: no free kPatchSystem tick slot: kept blocks are not re-applied after a stream-in");
}

std::string PersistList() {
    long long pending = 0;
    for (const Kept& k : g_kept) pending += Pending(k);
    std::string o = "{\"ok\":true,\"kept\":" + Num(static_cast<long long>(g_kept.size())) + ",\"pending\":" + Num(pending) + ",\"reapplied\":" +
                    Num(g_total_reapplied.load()) + ",\"applied\":" + Num(g_total_applied.load()) + ",\"synced\":" + Num(g_total_synced.load()) +
                    ",\"dropped\":" + Num(g_total_dropped.load()) + ",\"blocks\":[";
    for (size_t i = 0; i < g_kept.size(); ++i) o += (i ? "," : "") + KeptJson(g_kept[i]);
    return o + "]}";
}

double NowMs() {
    LARGE_INTEGER f, now;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&now);
    return 1000.0 * static_cast<double>(now.QuadPart) / static_cast<double>(f.QuadPart);
}

std::string Set(const Ctx& c, const vm::VegPayload& p) {
    const double t0 = NowMs();
    std::string o = "{\"ok\":true,\"stroke\":" + Num(p.stroke) + ",\"blocks\":[";
    int applied = 0, unchanged = 0, refused = 0, pending = 0;
    for (size_t i = 0; i < p.blocks.size(); ++i) {
        const std::string r = ApplyBlock(c, p.blocks[i], p.stroke);
        applied += r.find("\"written\":true") != std::string::npos;
        unchanged += r.find("\"unchanged\":true") != std::string::npos;
        refused += r.find("\"refused\"") != std::string::npos;
        pending += r.find("\"kept\":true") != std::string::npos;
        o += (i ? "," : "") + r;
    }
    return o + "],\"applied\":" + Num(applied) + ",\"unchanged\":" + Num(unchanged) + ",\"refused\":" + Num(refused) + ",\"pending\":" +
           Num(pending) + ",\"kept\":" + Num(static_cast<long long>(g_kept.size())) + ",\"ms\":" + F(NowMs() - t0) + "}";
}

std::atomic<bool> g_warned{false};

}  // namespace

std::string Handle(const std::vector<std::string>& args) {
    vm::Request r;
    std::string err;
    if (!vm::Parse(args, &r, &err)) return Error(err);
    // a write is gated first, so a client can tell "writes off" from "probe off" (as `lt apply` / `lt restream`)
    if (vm::Writes(r.kind) && !config::GateOn(config::Gate::kLiveVegApply))
        return Error("live vegetation writes are off: " + config::GateOff(config::Gate::kLiveVegApply));
    if (!config::GateOn(config::Gate::kLiveVeg)) return Error("live vegetation probe is off: " + config::GateOff(config::Gate::kLiveVeg));
    if (!g_warned.exchange(true)) LOG("live_veg: first command (runs on the patch-system thread)");
    switch (r.kind) {
        case vm::Request::kList:
            return RunOnPatchSystem("veg list", [](const Ctx& c) { return List(c); });
        case vm::Request::kProbe:
            return RunOnPatchSystem("veg probe", [r](const Ctx& c) { return Probe(c, r.wx, r.wz, -1); });
        case vm::Request::kTile: {
            const double s = vm::TileSize(r.lod);
            return RunOnPatchSystem("veg tile", [r, s](const Ctx& c) {
                return Probe(c, OriginX() + (r.tx + 0.5) * s, OriginZ() + (r.tz + 0.5) * s, -1);
            });
        }
        case vm::Request::kSet: {
            std::vector<uint8_t> file;
            vm::VegPayload p;
            if (!live_terrain::ReadPayloadFile(r.path, &file, &err)) return Error(err);
            if (!vm::ParseVeg(file, &p, &err)) return Error(r.path + ": " + err);
            return RunOnPatchSystem("veg set", [p = std::move(p)](const Ctx& c) { return Set(c, p); });
        }
        case vm::Request::kRevert:
            return RunOnPatchSystem("veg revert", [r](const Ctx& c) {
                std::string o = "{\"ok\":true,\"blocks\":[";
                bool first = true;
                for (size_t i = g_kept.size(); i-- > 0;) {
                    Kept& k = g_kept[i];
                    if (k.tl != r.lod || k.tx != r.tx || k.tz != r.tz) continue;
                    o += (first ? "" : ",") + RevertKept(c, &k);
                    first = false;
                }
                return o + "],\"kept\":" + Num(static_cast<long long>(g_kept.size())) + "}";
            });
        case vm::Request::kForget:
            return RunOnPatchSystem("veg forget", [r](const Ctx&) {
                size_t n = 0;
                for (size_t i = g_kept.size(); i-- > 0;)
                    if (g_kept[i].tl == r.lod && g_kept[i].tx == r.tx && g_kept[i].tz == r.tz) EraseKept(&g_kept[i]), ++n;
                return "{\"ok\":true,\"forgotten\":" + Num(static_cast<long long>(n)) + ",\"kept\":" + Num(static_cast<long long>(g_kept.size())) + "}";
            });
        case vm::Request::kPersistClear:
            return RunOnPatchSystem("veg persist clear", [](const Ctx&) {
                const size_t n = g_kept.size();
                g_kept.clear();
                g_kept_n = 0;
                return "{\"ok\":true,\"forgotten\":" + Num(static_cast<long long>(n)) + "}";
            });
        default:
            return RunOnPatchSystem("veg persist list", [](const Ctx&) { return PersistList(); });
    }
}

// --- S3D-ENG: sculpt3d_live's plant edits (live_veg.h) ------------------------------------------------------------------------
std::string FileLayersIn(const std::vector<std::array<double, 4>>& boxes, std::vector<FileLayer>* out) {
    if (!config::GateOn(config::Gate::kLiveVeg)) return "live vegetation probe is off: " + config::GateOff(config::Gate::kLiveVeg);
    auto res = std::make_shared<std::vector<FileLayer>>();
    const std::string r = RunOnPatchSystem("veg s3d layers", [boxes, res](const Ctx& c) {
        for (const StreamType& s : InstanceTypes(c)) {
            const double sz = vm::TileSize(s.lod);
            for (const auto& b : boxes) {
                const int tx0 = static_cast<int>(floor((b[0] - OriginX()) / sz)), tx1 = static_cast<int>(ceil((b[2] - OriginX()) / sz)) - 1;
                const int tz0 = static_cast<int>(floor((b[1] - OriginZ()) / sz)), tz1 = static_cast<int>(ceil((b[3] - OriginZ()) / sz)) - 1;
                for (int tz = tz0; tz <= tz1; ++tz)
                    for (int tx = tx0; tx <= tx1; ++tx) {
                        bool dup = false;
                        for (const FileLayer& f : *res) dup |= f.stream_lod == s.stream_lod && f.tile_lod == s.lod && f.tx == tx && f.tz == tz;
                        if (dup) continue;
                        int slot;
                        uint8_t* h;
                        uint8_t* idp = BlockOf(s, tx, tz, &slot, &h);
                        if (!idp) continue;
                        const uint32_t n = Rd<uint32_t>(idp, kIdpLayerCount);
                        uint8_t* layers = Ptr(idp, kIdpLayers);
                        for (uint32_t i = 0; i < n && i < vm::kMaxLayers && layers; ++i) {
                            const uint32_t name = Rd<uint32_t>(layers + i * vm::kLayerSize, kLayName);
                            Live lv = FindLive(c, s.stream_lod, s.lod, tx, tz, name, true);
                            if (!lv.ok) continue;
                            FileLayer f;
                            f.stream_lod = s.stream_lod, f.tile_lod = s.lod, f.tx = tx, f.tz = tz, f.layer = name;
                            const Kept* k = FindKept(s.stream_lod, s.lod, tx, tz, name);
                            const bool ours = k && k->k.has_result && k->inst == lv.inst && k->idp == lv.idp && lv.count == k->k.res_count &&
                                              lv.crc == k->k.res_crc;
                            if (ours) {
                                f.records = k->orig, f.count = k->k.base_count, f.base = k->k.base_crc;
                            } else {
                                f.count = lv.count, f.base = lv.crc;
                                f.records.resize(static_cast<size_t>(lv.count) * vm::kInstanceSize);
                                if (lv.count && !SafeRead(lv.inst, f.records.data(), f.records.size())) continue;
                            }
                            if (k && (ours || !k->k.has_result))
                                f.kept = true, f.kept_remove = k->remove, f.kept_y = k->y, f.kept_add = k->add, f.kept_has_bounds = k->has_bounds,
                                f.kept_bounds = k->bounds, f.kept_stroke = k->stroke;
                            res->push_back(std::move(f));
                        }
                    }
            }
        }
        return std::string("{\"ok\":true}");
    });
    if (r.find("\"ok\":true") == std::string::npos) return r;
    *out = std::move(*res);
    return "";
}

std::vector<const uint8_t*> StoredPlantMaps() {
    Ctx c;
    return MakeCtx(&c) ? StoredMaps(c) : std::vector<const uint8_t*>{};
}

std::string SetPayload(vm::VegPayload p) {
    if (!config::GateOn(config::Gate::kLiveVegApply))
        return Error("live vegetation writes are off: " + config::GateOff(config::Gate::kLiveVegApply));
    if (!config::GateOn(config::Gate::kLiveVeg)) return Error("live vegetation probe is off: " + config::GateOff(config::Gate::kLiveVeg));
    if (p.blocks.size() > vm::kMaxBlocks) return Error("too many blocks");
    return RunOnPatchSystem("veg s3d set", [p = std::move(p)](const Ctx& c) { return Set(c, p); });
}

}  // namespace jc3mod::features::live_veg
