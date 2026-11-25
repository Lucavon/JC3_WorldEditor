// Feature "craters" (CR, docs/research/CR_craters.md): explosions leave temporary craters in the LOD 9 terrain.
//
// Every explosion of the game resolves in CForcePulse::Explode(weak_ptr<CGameObject> owner, float, bool) 0x140bfc0a0 (retail, decompiled:
// ghidra-projects/out/cr_a.c, cr_b.c). Its four direct call sites: CBullet::ExplodeBullet (explosive rounds, vehicle cannons) 0x14091cd9b,
// CExplosive::Detonate (grenades, rockets, C4 through CPlantedExplosive::Detonate) 0x14091e718, CMissile::Detonate 0x140922312, and
// CForcePulse::UpdatePostSim 0x140c00c11 (pulses another system started with the deferred Explode(weak_ptr) 0x140b97340: vehicles
// blowing up, chaos objects). Each is redirected here: the pulse's transform (GetTransform: 4x4 at +0x18c, row 3 = position) and
// GetLargestRadius 0x1408d4ce0 are read, the original runs, and with `[craters] enabled=1` (read per explosion) a crater is queued
// (live_terrain::QueueCrater: made only when the explosion went off on loaded ground). Game thread (the callers run in UpdatePostSim).
// Tuning in [craters] (radius_scale, min_radius, max_radius, depth_ratio, max_depth, life_s, max_craters, ground_tolerance) is read by
// live_terrain (RefreshCraterTuning), for explosions and `crater` commands alike.
#include "features/craters.h"

#include <Windows.h>

#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <string>

#include "code_patch.h"
#include "features/live_terrain.h"
#include "log.h"

namespace jc3mod::features::craters {
namespace {

constexpr uintptr_t kExplode = 0x140bfc0a0;            // CForcePulse::Explode(weak_ptr, float, bool)
constexpr uintptr_t kGetLargestRadius = 0x1408d4ce0;   // float CForcePulse::GetLargestRadius() const
constexpr uintptr_t kSites[] = {0x14091cd9b, 0x14091e718, 0x140922312, 0x140c00c11};
constexpr size_t kPulseTransform = 0x18c;

using ExplodeFn = void (*)(void* pulse, void* owner, float f, char b);
using RadiusFn = float (*)(const void* pulse);
ExplodeFn g_orig[4] = {};
std::atomic<long long> g_seen{0}, g_queued{0};

std::wstring IniPath() {
    wchar_t path[MAX_PATH];
    const DWORD n = GetModuleFileNameW(nullptr, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return L"";
    std::wstring ini(path, n);
    return ini.substr(0, ini.find_last_of(L"\\/") + 1) + L"jc3mod.ini";
}

// The ini, read at most once a second (explosions come in bursts).
bool Enabled() {
    static std::atomic<ULONGLONG> next{0};
    static std::atomic<bool> on{false};
    const ULONGLONG now = GetTickCount64();
    if (now < next.load()) return on.load();
    next = now + 1000;
    const std::wstring ini = IniPath();
    on = !ini.empty() && GetPrivateProfileIntW(L"craters", L"enabled", 0, ini.c_str()) != 0;
    return on.load();
}

bool ReadPulse(const void* pulse, float pos[3], float* radius) {
    __try {
        memcpy(pos, static_cast<const uint8_t*>(pulse) + kPulseTransform + 0x30, 12);
        *radius = reinterpret_cast<RadiusFn>(ExeAddress(kGetLargestRadius))(pulse);
        return std::isfinite(pos[0]) && std::isfinite(pos[1]) && std::isfinite(pos[2]) && std::isfinite(*radius);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void OnExplode(void* pulse) {
    ++g_seen;
    if (!Enabled()) return;
    float pos[3], radius = 0;
    if (!ReadPulse(pulse, pos, &radius) || radius <= 0.5f) return;
    if (live_terrain::QueueCrater(pos[0], pos[1], pos[2], radius)) ++g_queued;
}

template <int I>
void Hook(void* pulse, void* owner, float f, char b) {
    OnExplode(pulse);  // before the original: the pulse may be released by it
    g_orig[I](pulse, owner, f, b);
}

}  // namespace

std::string Status() {
    return "{\"ok\":true,\"explosions\":" + std::to_string(g_seen.load()) + ",\"queued\":" + std::to_string(g_queued.load()) + "}";
}

void Install() {
    void* hooks[4] = {reinterpret_cast<void*>(&Hook<0>), reinterpret_cast<void*>(&Hook<1>), reinterpret_cast<void*>(&Hook<2>),
                      reinterpret_cast<void*>(&Hook<3>)};
    int n = 0;
    for (int i = 0; i < 4; ++i)
        if (RedirectCall(kSites[i], kExplode, hooks[i], reinterpret_cast<void**>(&g_orig[i]))) ++n;
    LOG("craters: %d of 4 CForcePulse::Explode call sites hooked ([craters] enabled is read per explosion)", n);
}

}  // namespace jc3mod::features::craters
