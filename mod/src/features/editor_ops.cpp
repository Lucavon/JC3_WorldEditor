// L1b editor operations (see editor_ops.h, docs/research/L1_live_link.md §5c).
//
// ground: CPhysicsSystem::CastRayTerrain (0x140286ce0, jc3vr physics.rs; terrain-only collector, layer 0x1c) on the physics
// system [0x142edc120]. The game's own GetHeight (0x14087ece0) reads the result the same way: CCastRayInfoBase m_HitDistance
// (+0x14) is the hit *fraction* of the ray length (1.0 = no hit), so y = start.y + dir.y * length * fraction; with no hit it
// falls back to CTerrainMapBase::GetTerrainInfo on the global terrain map [0x142f156b0], which we mirror with the same
// bilinear sampler world_reload uses for `ghf` (0x14034bf90, 512 x 512 cells, coarse).
//
// editor mode: gravity 0 (teleport::SetGravityScale), player invisible and invulnerable (toggles); `off` restores what was
// set before `on`. All three are request setters, so this runs on the channel thread.
#include "features/editor_ops.h"

#include <Windows.h>

#include <cmath>
#include <cstdio>
#include <mutex>

#include "code_patch.h"
#include "features/game_jobs.h"
#include "features/teleport.h"
#include "features/toggles.h"
#include "log.h"

namespace jc3mod::features::editor_ops {
namespace {

constexpr uintptr_t kPhysicsSystem = 0x142edc120;     // CPhysicsSystem*
constexpr uintptr_t kCastRayTerrain = 0x140286ce0;    // bool (CPhysicsSystem*, const CRay3*, float min, float max, CCastRayInfoBase*)
constexpr uintptr_t kRayInfoCtor = 0x1401d95a0;       // CCastRayInfo::CCastRayInfo(void), 0x48 bytes: what GetHeight uses (the base class vtable has pure virtuals CastRay calls on a hit)
constexpr uintptr_t kGlobalHeightfield = 0x142f156b0; // CTerrainMapBase*
constexpr uintptr_t kGhfSample = 0x14034bf90;         // float (char* map, float* xyz)
constexpr size_t kInfoHitFraction = 0x14;
constexpr float kRayTop = 4600.0f, kRayLength = 5000.0f;  // sea level is 1024; JC3's highest peaks stay below ~4000 m
constexpr size_t kMaxPoints = 64;

struct Ray3 {
    float origin[3];
    float direction[3];
};

float GhfAt(float x, float z) {
    uint8_t* m = *reinterpret_cast<uint8_t**>(ExeAddress(kGlobalHeightfield));
    if (!m) return NAN;
    float p[3] = {x, 0.0f, z};
    return reinterpret_cast<float (*)(uint8_t*, float*)>(ExeAddress(kGhfSample))(m, p);
}

// Game thread (post-sim).
std::string GroundJob(const std::vector<float>& xz) {
    uint8_t* physics = *reinterpret_cast<uint8_t**>(ExeAddress(kPhysicsSystem));
    if (!physics) return "{\"ok\":false,\"error\":\"no physics system (world not loaded)\"}";
    alignas(16) uint8_t info[0x80] = {};  // CCastRayInfoBase is 0x38 bytes; room to spare
    reinterpret_cast<void* (*)(void*)>(ExeAddress(kRayInfoCtor))(info);
    auto cast = reinterpret_cast<bool (*)(void*, const Ray3*, float, float, void*)>(ExeAddress(kCastRayTerrain));
    std::string pts;
    for (size_t i = 0; i + 1 < xz.size(); i += 2) {
        const float x = xz[i], z = xz[i + 1];
        const Ray3 ray = {{x, kRayTop, z}, {0.0f, -1.0f, 0.0f}};
        const bool hit = cast(physics, &ray, 0.0f, kRayLength, info);
        const float frac = *reinterpret_cast<float*>(info + kInfoHitFraction);
        // CastRay stores a reference to the hit object in the info (vtable +8, SetHitGameObject); release it as the game does.
        reinterpret_cast<void (*)(void*, void*)>((*reinterpret_cast<void***>(info))[1])(info, nullptr);
        const float ghf = GhfAt(x, z);
        char b[200];
        if (hit) {
            snprintf(b, sizeof b, "{\"x\":%.2f,\"z\":%.2f,\"y\":%.3f,\"src\":\"ray\",\"frac\":%.6f,\"ghf\":%s}", x, z,
                     kRayTop - frac * kRayLength, frac, std::isfinite(ghf) ? std::to_string(ghf).c_str() : "null");
        } else if (std::isfinite(ghf)) {
            snprintf(b, sizeof b, "{\"x\":%.2f,\"z\":%.2f,\"y\":%.3f,\"src\":\"ghf\",\"ghf\":%.3f}", x, z, ghf, ghf);
        } else {
            snprintf(b, sizeof b, "{\"x\":%.2f,\"z\":%.2f,\"y\":null,\"src\":\"none\"}", x, z);
        }
        pts += (pts.empty() ? "" : ",") + std::string(b);
    }
    return "{\"ok\":true,\"points\":[" + pts + "]}";
}

struct EditorState {
    bool on = false;
    float gravity = NAN;  // before `on`: NaN = the game's own
    bool invisible = false, invulnerable = false;
};
std::mutex g_editorLock;
EditorState g_editor;

}  // namespace

bool TerrainRayNow(const float origin[3], const float dir[3], float max_len, float* dist) {
    __try {
        uint8_t* physics = *reinterpret_cast<uint8_t**>(ExeAddress(kPhysicsSystem));
        if (!physics) return false;
        alignas(16) uint8_t info[0x80] = {};
        reinterpret_cast<void* (*)(void*)>(ExeAddress(kRayInfoCtor))(info);
        const Ray3 ray = {{origin[0], origin[1], origin[2]}, {dir[0], dir[1], dir[2]}};
        const bool hit = reinterpret_cast<bool (*)(void*, const Ray3*, float, float, void*)>(ExeAddress(kCastRayTerrain))(
            physics, &ray, 0.0f, max_len, info);
        const float frac = *reinterpret_cast<float*>(info + kInfoHitFraction);
        reinterpret_cast<void (*)(void*, void*)>((*reinterpret_cast<void***>(info))[1])(info, nullptr);
        if (!hit) return false;
        *dist = frac * max_len;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool GroundNow(float x, float z, float* y, bool* from_ray) {
    *from_ray = false;
    __try {
        const float origin[3] = {x, kRayTop, z}, down[3] = {0.0f, -1.0f, 0.0f};
        float dist = 0;
        if (TerrainRayNow(origin, down, kRayLength, &dist)) {
            *y = kRayTop - dist;
            *from_ray = true;
            return true;
        }
        const float ghf = GhfAt(x, z);
        if (std::isfinite(ghf)) {
            *y = ghf;
            return true;
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return false;
}

std::string Ground(const std::vector<float>& xz) {
    if (xz.size() < 2 || xz.size() % 2) return "{\"ok\":false,\"error\":\"usage: ground X Z [X Z ...]\"}";
    if (xz.size() / 2 > kMaxPoints) return "{\"ok\":false,\"error\":\"at most 64 points per call\"}";
    return game_jobs::Run(game_jobs::kPostSim, "ground", [xz] { return GroundJob(xz); }, 2000);
}

bool EditorModeOn() {
    std::lock_guard<std::mutex> lock(g_editorLock);
    return g_editor.on;
}

std::string EditorMode(const std::string& arg) {
    std::lock_guard<std::mutex> lock(g_editorLock);
    if (arg == "on" && !g_editor.on) {
        g_editor.gravity = teleport::GravityScale();
        g_editor.invisible = toggles::Invisible();
        g_editor.invulnerable = toggles::Invulnerable();
        g_editor.on = true;
        teleport::SetGravityScale(0.0f);
        toggles::SetInvisible(true);
        toggles::SetInvulnerable(true);
        LOG("editor_ops: editor mode on (gravity off, invisible, god; before: gravity %s, invisible %d, god %d)",
            std::isnan(g_editor.gravity) ? "game" : std::to_string(g_editor.gravity).c_str(), g_editor.invisible,
            g_editor.invulnerable);
    } else if (arg == "off" && g_editor.on) {
        g_editor.on = false;
        teleport::SetGravityScale(g_editor.gravity);
        toggles::SetInvisible(g_editor.invisible);
        toggles::SetInvulnerable(g_editor.invulnerable);
        LOG("editor_ops: editor mode off (restored)");
    } else if (arg != "on" && arg != "off" && arg != "status") {
        return "{\"ok\":false,\"error\":\"usage: editor on|off|status\"}";
    }
    return std::string("{\"ok\":true,\"editor\":") + (g_editor.on ? "true" : "false") + "}";
}

}  // namespace jc3mod::features::editor_ops
