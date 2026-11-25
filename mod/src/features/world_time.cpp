// Feature "world_time": harness-controlled time of day (docs/harness.md "Time of day").
//
// CGameStateRun::Update calls CWorldTime::Update(dt) (0x140533770) from one site (0x1409f1107) and right after copies
// CWorldTime::CurrentTimeOfDay into [0x142ed0e18]+0x1470, the copy UpdateHorizon, sky and lighting read. We redirect
// that call: a pending request calls CWorldTime::SetTimeOfDay (0x14052cd20; wraps days, fires the hour events, as the
// game's fast travel does), and while held we call it every frame instead of Update, so the clock stays put (also
// against CDayCycle objects that set the time in their post-sim update).
//
// SetTimeOfDay(t) keeps the pause time instead when current <= PauseTimeOfDay < t; we lift the pause for our call.
// Retail layout (from SetTimeOfDay/Update; the May PDB has these 0x60 later): CurrentTimeOfDay +0x80,
// PauseTimeOfDay +0x84, SpeedMultiplicator +0x88, Started +0x9c. Instance pointer 0x142f17250 (jc3-console-thingy).
#include "features/world_time.h"

#include <Windows.h>

#include <atomic>
#include <cmath>

#include "code_patch.h"
#include "features/level_design.h"
#include "features/toggles.h"
#include "log.h"

namespace jc3mod::features::world_time {
namespace {

constexpr uintptr_t kCallWorldTimeUpdate = 0x1409f1107;  // in CGameStateRun::Update
constexpr uintptr_t kWorldTimeUpdate = 0x140533770;      // void CWorldTime::Update(float dt)
constexpr uintptr_t kSetTimeOfDay = 0x14052cd20;         // void CWorldTime::SetTimeOfDay(float hours)
constexpr uintptr_t kWorldTimePtr = 0x142f17250;         // CWorldTime*
constexpr size_t kCurrentTimeOfDay = 0x80, kPauseTimeOfDay = 0x84, kSpeed = 0x88;

using PFN_Update = void (*)(void*, float);
using PFN_SetTimeOfDay = void (*)(void*, float);

PFN_Update g_orig = nullptr;
PFN_SetTimeOfDay g_setTime = nullptr;

std::atomic<bool> g_pending{false};  // set the clock once on the next update
std::atomic<bool> g_hold{false};     // keep it at g_hours every update
std::atomic<float> g_hours{12.0f};

void SetTime(uint8_t* wt, float hours) {
    float& pause = *reinterpret_cast<float*>(wt + kPauseTimeOfDay);
    const float saved = pause;
    pause = -1e9f;  // current > pause: SetTimeOfDay takes our value
    g_setTime(wt, hours);
    pause = saved;
}

void UpdateHook(void* wt, float dt) {
    level_design::OnPreSim();  // LD-a: events, time / weather hold, fly state machine (before the hold below reads g_hold)
    toggles::OnGameUpdate();  // harness switches that need the game thread
    const bool hold = g_hold.load();
    if (g_pending.exchange(false)) {
        SetTime(static_cast<uint8_t*>(wt), g_hours.load());
        LOG("world_time: set to %.3f h%s", *reinterpret_cast<float*>(static_cast<uint8_t*>(wt) + kCurrentTimeOfDay),
            hold ? " (held)" : "");
    }
    if (hold) {
        SetTime(static_cast<uint8_t*>(wt), g_hours.load());
        return;
    }
    g_orig(wt, dt);
}

}  // namespace

void Set(float hours, bool hold) {
    g_hours = hours;
    g_hold = hold;
    g_pending = true;
}

void Release() {
    g_hold = false;
    LOG("world_time: released");
}

bool Current(float* hours, float* speed, bool* held, float* held_hours) {
    *held = g_hold.load();
    *held_hours = g_hours.load();
    __try {
        const uint8_t* wt = *reinterpret_cast<uint8_t* const*>(ExeAddress(kWorldTimePtr));
        if (!wt) return false;
        *hours = *reinterpret_cast<const float*>(wt + kCurrentTimeOfDay);
        *speed = *reinterpret_cast<const float*>(wt + kSpeed);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return std::isfinite(*hours);
}

void Install() {
    if (!ExeIsKnownBuild() || !RedirectCall(kCallWorldTimeUpdate, kWorldTimeUpdate, reinterpret_cast<void*>(&UpdateHook),
                                            reinterpret_cast<void**>(&g_orig))) {
        LOG("world_time: not installed");
        return;
    }
    g_setTime = reinterpret_cast<PFN_SetTimeOfDay>(ExeAddress(kSetTimeOfDay));
    LOG("world_time: installed");
}

}  // namespace jc3mod::features::world_time
