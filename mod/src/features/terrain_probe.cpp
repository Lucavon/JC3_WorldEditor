// Harness command `terrainprobe` (terrain_probe.h, docs/harness.md): is a terrain LOD drawn at all?
//
// A hole under the camera can't be read from a screenshot alone. The hull shaders' VisibilityMask only culls LOD > 9, so where LOD 9 is
// missing, a correct mask leaves a hole and a wrong one leaves LOD 10 in place, which looks fine. The counters show what the renderer is
// asked to draw; `hide 10 11 12` leaves only LOD 9 on screen.
#include "features/terrain_probe.h"

#include <windows.h>

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <mutex>

#include "code_patch.h"
#include "log.h"

namespace jc3mod::features::terrain_probe {
namespace {

using PFN_Draw = void (*)(void* self, void* context);

// CRenderBlockTerrainPatch (final PDB)
constexpr size_t kVertices = 0x20, kIndices = 0x28, kIndexCount = 0x40, kTexture = 0x48, kTextureAlt = 0x58;  // m_Mesh's, as Draw reads them
constexpr size_t kPosition = 0xc8, kPatchLod = 0xd8, kIndicesToTessellate = 0xdc, kAlphaFade = 0x138, kAlphaDirection = 0x13c;
constexpr size_t kContextPass = 0x438;  // RenderContext
constexpr uintptr_t kRenderBlockType = 0x142eed238;
constexpr size_t kTypeUseAltTexture = 0x448, kTypeDrawOff = 0x44b;

// CRenderBlockTypeTerrainPatch's settings (final PDB), for `terrainprobe get / set`
struct Setting {
    const char* name;
    size_t offset;
    bool is_float;
};
constexpr Setting kSettings[] = {
    {"edge", 0x458, true},          // m_TessellationFactorEdge
    {"inner", 0x454, true},         // m_TessellationFactorInner
    {"minspacing", 0x45c, true},    // m_TessellationFactorMinSpacing
    {"sphere", 0x460, true},        // m_TessellationFactorSphere
    {"normaldiff", 0x464, true},    // m_TessellationFactorNormalDiff
    {"backthreshold", 0x478, true},  // m_BackPatchCullThreshold
    {"backcull", 0x44d, false},     // m_EnableBackPatchCulling
    {"frustumcull", 0x44e, false},  // m_EnableFrustumPatchCulling
    {"culldetail", 0x450, false},   // m_EnableCullByDetail
    {"allornothing", 0x491, false},  // m_ForceAllOrNothingTesselation
    {"lodblend", 0x492, false},     // m_EnableLodBlending
    {"grid", 0x44a, false},         // m_ShowGrid
    {"debugcull", 0x44f, false},    // m_ShowDebugCulling
};

constexpr int kFirstLod = 9, kLods = 4, kPasses = 128;

struct Bucket {
    uint64_t calls = 0, not_drawn = 0, indices = 0, tessellated = 0;
};

struct LodExtent {
    bool seen = false;
    float x0 = 0, x1 = 0, z0 = 0, z1 = 0, alpha0 = 0, alpha1 = 0, dir0 = 0, dir1 = 0;
};

std::mutex g_mutex;
Bucket g_buckets[kLods][kPasses];
LodExtent g_extent[kLods];
std::atomic<uint32_t> g_hide{0};  // bit = LOD
PFN_Draw g_draw = nullptr;
bool g_installed = false;
ULONGLONG g_last_read = 0;

template <typename T>
T Field(const void* p, size_t offset) {
    return *reinterpret_cast<const T*>(static_cast<const uint8_t*>(p) + offset);
}

void DrawHook(void* self, void* context) {
    const int lod = Field<uint16_t>(self, kPatchLod), pass = Field<int>(context, kContextPass);
    const int l = lod - kFirstLod;
    if (l >= 0 && l < kLods && pass >= 0 && pass < kPasses) {
        const void* type = *reinterpret_cast<void**>(ExeAddress(kRenderBlockType));
        const void* texture = Field<void*>(self, Field<uint8_t>(type, kTypeUseAltTexture) ? kTextureAlt : kTexture);
        const bool drawable = texture && Field<void*>(self, kVertices) && Field<void*>(self, kIndices) && !Field<uint8_t>(type, kTypeDrawOff);
        const auto pos = reinterpret_cast<const float*>(static_cast<const uint8_t*>(self) + kPosition);
        const float alpha = Field<float>(self, kAlphaFade), dir = Field<float>(self, kAlphaDirection);
        std::lock_guard<std::mutex> lock(g_mutex);
        Bucket& b = g_buckets[l][pass];
        ++b.calls;
        b.not_drawn += !drawable;
        b.indices += Field<uint32_t>(self, kIndexCount);
        b.tessellated += Field<uint32_t>(self, kIndicesToTessellate);
        LodExtent& e = g_extent[l];
        if (!e.seen) e = {true, pos[0], pos[0], pos[2], pos[2], alpha, alpha, dir, dir};
        e.x0 = std::min(e.x0, pos[0]), e.x1 = std::max(e.x1, pos[0]);
        e.z0 = std::min(e.z0, pos[2]), e.z1 = std::max(e.z1, pos[2]);
        e.alpha0 = std::min(e.alpha0, alpha), e.alpha1 = std::max(e.alpha1, alpha);
        e.dir0 = std::min(e.dir0, dir), e.dir1 = std::max(e.dir1, dir);
    }
    if (lod >= 0 && lod < 32 && (g_hide.load(std::memory_order_relaxed) >> lod & 1)) return;
    g_draw(self, context);
}

bool Install() {
    if (g_installed) return true;
    const uintptr_t expected = ExeAddress(kDrawVa);
    const uintptr_t replacement = reinterpret_cast<uintptr_t>(&DrawHook);
    g_draw = reinterpret_cast<PFN_Draw>(expected);
    if (!PatchBytes(kDrawSlotVa, &expected, &replacement, sizeof expected)) return false;
    g_installed = true;
    g_last_read = GetTickCount64();
    LOG("terrain_probe: CRenderBlockTerrainPatch::Draw hooked");
    return true;
}

std::string Report() {
    std::lock_guard<std::mutex> lock(g_mutex);
    char line[256];
    std::string draws, lods;
    for (int l = 0; l < kLods; ++l) {
        for (int p = 0; p < kPasses; ++p) {
            Bucket& b = g_buckets[l][p];
            if (b.calls) {
                snprintf(line, sizeof line, "%s{\"lod\":%d,\"pass\":%d,\"calls\":%llu,\"not_drawn\":%llu,\"indices\":%llu,\"tessellated\":%llu}",
                         draws.empty() ? "" : ",", l + kFirstLod, p, b.calls, b.not_drawn, b.indices, b.tessellated);
                draws += line;
            }
            b = {};
        }
        LodExtent& e = g_extent[l];
        if (e.seen) {
            snprintf(line, sizeof line, "%s{\"lod\":%d,\"x\":[%.0f,%.0f],\"z\":[%.0f,%.0f],\"alpha\":[%.3f,%.3f],\"direction\":[%.3f,%.3f]}",
                     lods.empty() ? "" : ",", l + kFirstLod, e.x0, e.x1, e.z0, e.z1, e.alpha0, e.alpha1, e.dir0, e.dir1);
            lods += line;
        }
        e = {};
    }
    const ULONGLONG now = GetTickCount64();
    std::string hide;
    const uint32_t mask = g_hide.load(std::memory_order_relaxed);
    for (int lod = 0; lod < 32; ++lod)
        if (mask >> lod & 1) hide += (hide.empty() ? "" : ",") + std::to_string(lod);
    const std::string r = "{\"ok\":true,\"ms\":" + std::to_string(now - g_last_read) + ",\"hide\":[" + hide + "],\"draws\":[" + draws +
                          "],\"lods\":[" + lods + "]}";
    g_last_read = now;
    return r;
}

std::string Settings() {
    auto type = *reinterpret_cast<uint8_t**>(ExeAddress(kRenderBlockType));
    if (!type) return "{\"ok\":false,\"error\":\"terrainprobe: no terrain render block type yet\"}";
    std::string r = "{\"ok\":true,\"settings\":{";
    char line[64];
    bool first = true;
    for (const Setting& s : kSettings) {
        if (s.is_float) snprintf(line, sizeof line, "%s\"%s\":%g", first ? "" : ",", s.name, *reinterpret_cast<float*>(type + s.offset));
        else snprintf(line, sizeof line, "%s\"%s\":%d", first ? "" : ",", s.name, *(type + s.offset) ? 1 : 0);
        r += line;
        first = false;
    }
    return r + "}}";
}

std::string Set(const std::string& name, const std::string& value) {
    auto type = *reinterpret_cast<uint8_t**>(ExeAddress(kRenderBlockType));
    if (!type) return "{\"ok\":false,\"error\":\"terrainprobe: no terrain render block type yet\"}";
    for (const Setting& s : kSettings) {
        if (name != s.name) continue;
        if (s.is_float) *reinterpret_cast<float*>(type + s.offset) = static_cast<float>(atof(value.c_str()));
        else *(type + s.offset) = atoi(value.c_str()) != 0;
        LOG("terrain_probe: %s = %s", name.c_str(), value.c_str());
        return Settings();
    }
    return "{\"ok\":false,\"error\":\"terrainprobe: unknown setting (see terrainprobe get)\"}";
}

}  // namespace

std::string Handle(const std::vector<std::string>& args) {
    if (args.size() == 2 && args[1] == "get") return Settings();
    if (args.size() == 4 && args[1] == "set") return Set(args[2], args[3]);
    if (!Install()) return "{\"ok\":false,\"error\":\"terrainprobe: the Draw vtable slot is not what this build expects\"}";
    if (args.size() >= 2 && args[1] == "hide") {
        uint32_t mask = 0;
        for (size_t i = 2; i < args.size(); ++i) {
            const int lod = atoi(args[i].c_str());
            if (lod < 0 || lod > 31) return "{\"ok\":false,\"error\":\"usage: terrainprobe [hide LOD ...]\"}";
            mask |= 1u << lod;
        }
        g_hide.store(mask, std::memory_order_relaxed);
    } else if (args.size() != 1) {
        return "{\"ok\":false,\"error\":\"usage: terrainprobe [hide LOD ...]\"}";
    }
    return Report();
}

}  // namespace jc3mod::features::terrain_probe
