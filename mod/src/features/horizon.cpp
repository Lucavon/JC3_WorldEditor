// Feature "horizon" (diagnostic): terrain sun-shadow ("horizon map") state.
//
// The deferred lighting shader (ps_deferred_clusteredlighting) darkens the sun on every pixel below the height stored
// in two blended horizon maps (textures/landscape/horizon_N.ddsc, N picked from the time of day):
//   sun *= saturate(Globals[30].w * (y + max(dist - 1500, 0) / 32 - 4096 * lerp(H0, H1, Globals[29].w)) + 1)
// Globals[29].w = m_HorizonTime[i] (blend between the two loaded slices), Globals[30].w = m_HorizonScale (0.3 from the
// constructor, 0 when m_EnableHorizonMapping is off). Both are copied into the constants every frame
// (FUN_140185740), so writing m_HorizonScale takes effect on the next frame.
//
// CShadowManager::UpdateHorizon (0x140189fa0): slice = clamp(int(f * 31), 0, 30), f = (t - 5.5) / 13 by day
// (5.5 <= t <= 18.5) and the night formula otherwise; it streams slices `slice` and `slice + 1` into two slots.
#include "features/horizon.h"

#include <Windows.h>

#include "code_patch.h"
#include "config.h"
#include "log.h"

namespace jc3mod::features::horizon {
namespace {

// Retail addresses (docs/world-data.md).
constexpr uintptr_t kGraphicsEnginePtr = 0x142e2b6f0;  // [ptr] + 0x158 = NGraphicsEngine::CShadowManager*
constexpr uintptr_t kTimeOfDayPtr = 0x142ed0e18;       // [ptr] + 0x1470 = time of day in hours (UpdateHorizon)
constexpr uintptr_t kSunSourcePtr = 0x142ed0e70;       // [ptr] + 0x24 = sun/light direction read by FetchSun

// CShadowManager fields (May PDB, offsets confirmed in the retail code above).
constexpr size_t kCurrentLightVector = 0x3240;  // CVector3f, written by FetchSun
constexpr size_t kHorizonSlots = 0x61a0;   // SHorizonSlot[2] {HTexture_t*, int32 m_LoadedSlice}
constexpr size_t kRequestPending = 0x61c0;  // SHorizonmapRequest: pending flag, slice, slot
constexpr size_t kHorizonMaps = 0x61d0;     // HTexture_t*[2][2] (per frame parity: map0, map1)
constexpr size_t kHorizonTime = 0x61f0;     // float[2]
constexpr size_t kHorizonScale = 0x61f8;    // float
constexpr size_t kEnableHorizon = 0x61fc;   // bool
constexpr size_t kBlackTexture = 0x6200;    // CTextureHolder (first member = texture)

uint8_t* ShadowManager() {
    auto engine = *reinterpret_cast<uint8_t**>(ExeAddress(kGraphicsEnginePtr));
    return engine ? *reinterpret_cast<uint8_t**>(engine + 0x158) : nullptr;
}

float TimeOfDay() {
    auto p = *reinterpret_cast<uint8_t**>(ExeAddress(kTimeOfDayPtr));
    return p ? *reinterpret_cast<float*>(p + 0x1470) : -1.0f;
}

void LogState(const char* why) {
    uint8_t* sm = ShadowManager();
    if (!sm) {
        LOG("horizon: %s: no shadow manager yet", why);
        return;
    }
    auto slot_tex = [&](int i) { return *reinterpret_cast<void**>(sm + kHorizonSlots + i * 0x10); };
    auto slot_slice = [&](int i) { return *reinterpret_cast<int32_t*>(sm + kHorizonSlots + i * 0x10 + 8); };
    auto maps = reinterpret_cast<void**>(sm + kHorizonMaps);
    auto time = reinterpret_cast<float*>(sm + kHorizonTime);
    void* black = *reinterpret_cast<void**>(sm + kBlackTexture);
    auto name = [&](void* t) {
        return t == nullptr ? "null" : t == black ? "BLACK" : t == slot_tex(0) ? "slot0" : t == slot_tex(1) ? "slot1" : "?";
    };
    LOG("horizon: %s: time_of_day %.3f enable %d scale %.3f | slot0 slice %d (%p) slot1 slice %d (%p) | request "
        "pending %d slice %d slot %d",
        why, TimeOfDay(), sm[kEnableHorizon], *reinterpret_cast<float*>(sm + kHorizonScale), slot_slice(0), slot_tex(0),
        slot_slice(1), slot_tex(1), *reinterpret_cast<int32_t*>(sm + kRequestPending),
        *reinterpret_cast<int32_t*>(sm + kRequestPending + 4), *reinterpret_cast<int32_t*>(sm + kRequestPending + 8));
    LOG("horizon: %s: bound per parity: [0] map0 %s map1 %s blend %.3f | [1] map0 %s map1 %s blend %.3f", why,
        name(maps[0]), name(maps[2]), time[0], name(maps[1]), name(maps[3]), time[1]);
    // Sun direction (open research: which direction each slice was baked for). FetchSun (0x140189d70) copies the
    // light vector from [[0x142ed0e70]+0x24..0x2c] into m_CurrentLightVector (+0x3240), Y clamped by m_CapAngle.
    const auto light = reinterpret_cast<const float*>(sm + kCurrentLightVector);
    auto sky = *reinterpret_cast<uint8_t**>(ExeAddress(kSunSourcePtr));
    const float* src = sky ? reinterpret_cast<const float*>(sky + 0x24) : nullptr;
    LOG("horizon: %s: sun source %.4f %.4f %.4f | shadow light vector %.4f %.4f %.4f", why, src ? src[0] : 0.0f,
        src ? src[1] : 0.0f, src ? src[2] : 0.0f, light[0], light[1], light[2]);
}

bool GameHasFocus() {
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
    return pid == GetCurrentProcessId();
}

DWORD WINAPI HotkeyThread(void*) {
    // Scale cycle: game value -> 0 (horizon shadows off) -> strong -> game value.
    float game_scale = -1.0f;
    int step = 0;
    bool log_was_down = false, cycle_was_down = false;
    for (;;) {
        Sleep(30);
        const Config::Horizon c = config::Get().horizon;
        const bool focus = c.enabled && GameHasFocus();
        const bool log_down = focus && c.log_key && (GetAsyncKeyState(c.log_key) & 0x8000);
        const bool cycle_down = focus && c.cycle_key && (GetAsyncKeyState(c.cycle_key) & 0x8000);
        if (log_down && !log_was_down) LogState("log key");
        if (cycle_down && !cycle_was_down) {
            if (uint8_t* sm = ShadowManager()) {
                auto scale = reinterpret_cast<float*>(sm + kHorizonScale);
                if (game_scale < 0) game_scale = *scale;
                step = (step + 1) % 3;
                *scale = step == 0 ? game_scale : step == 1 ? 0.0f : c.strong_scale;
                LOG("horizon: scale set to %.3f (%s)", *scale,
                    step == 0 ? "game value" : step == 1 ? "OFF: no horizon shadows" : "strong");
            }
            LogState("after cycle");
        }
        log_was_down = log_down;
        cycle_was_down = cycle_down;
    }
}

}  // namespace

void Install() {
    if (!ExeIsKnownBuild()) {
        LOG("horizon: unknown exe build, not installed");
        return;
    }
    // Creating (not waiting on) a thread is fine under the loader lock.
    if (HANDLE t = CreateThread(nullptr, 0, HotkeyThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("horizon: installed");
}

}  // namespace jc3mod::features::horizon
