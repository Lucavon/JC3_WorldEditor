// Feature "fkeys": macro-pad keys (F13..F24) that trigger the harness actions, with an on-screen note of the result.
//
// Every action only calls a setter that already exists for the harness (toggles, world_time, hot_reload, location_reload,
// teleport); those record the wish and apply it on the right game thread, so a key press needs nothing but a poll thread.
//
// HUD: CHUDUI::UpdateState (0x140f066b0), the HUD's per-frame state machine, starts with the player's HUD option
// (settings getter 0x140d3b3c0, index 0x17) as the "setting state" (+0x188). EHUDState 7 = HUD_ALL_DISABLED: for that
// setting the machine picks 7 (except the cinematic / hide-all states) and the HUD update skips every element. The option
// is read at exactly one call site (0x140f066ea); we return 7 there while the HUD is hidden. See docs/fkeys.md.
#include "features/fkeys.h"

#include <Windows.h>

#include <atomic>
#include <cmath>
#include <cstdio>

#include "code_patch.h"
#include "config.h"
#include "features/coords.h"
#include "features/fpv_hud.h"
#include "features/hot_reload.h"
#include "features/level_design.h"
#include "features/location_reload.h"
#include "features/teleport.h"
#include "features/toggles.h"
#include "features/world_time.h"
#include "log.h"

namespace jc3mod::features::fkeys {
namespace {

constexpr uintptr_t kCallGetHudSetting = 0x140f066ea;  // in CHUDUI::UpdateState
constexpr uintptr_t kGetSetting = 0x140d3b3c0;         // int (settings*, int index)
constexpr int kSettingHud = 0x17;
constexpr int kHudAllDisabled = 7;                     // CHUDUI::EHUDState
constexpr float kMessageSeconds = 2.5f;

using PFN_GetSetting = int (*)(void*, int);
PFN_GetSetting g_origGetSetting = nullptr;
std::atomic<bool> g_hudHidden{false};

int GetSettingHook(void* settings, int index) {
    const int v = g_origGetSetting(settings, index);
    if (index != kSettingHud) return v;
    // the F13 toggle (needs [fkeys] enabled) or level design's `hud 0` capability
    return (g_hudHidden.load(std::memory_order_relaxed) && config::Get().fkeys.enabled) || level_design::HudHidden() || fpv_hud::HudHidden()
               ? kHudAllDisabled
               : v;
}

void Note(const char* text) {
    LOG("fkeys: %s", text);
    coords::ShowMessage(text, kMessageSeconds);
}

void ToggleHud() {
    const bool hide = !g_hudHidden.load();
    g_hudHidden = hide;
    Note(hide ? "HUD: off" : "HUD: on");
}

void ToggleGod() {
    const bool on = !toggles::Invulnerable();
    toggles::SetInvulnerable(on);
    Note(on ? "GOD MODE: on" : "GOD MODE: off");
}

void StepTime(float hours) {
    float now, speed, held_hours;
    bool held;
    if (!world_time::Current(&now, &speed, &held, &held_hours)) {
        Note("TIME: no world yet");
        return;
    }
    float h = std::fmod(now + hours, 24.0f);
    if (h < 0) h += 24.0f;
    world_time::Set(h, held);  // keeps a held clock held and a running one running
    char b[64];
    snprintf(b, sizeof b, "TIME: %02d:%02d%s", static_cast<int>(h), static_cast<int>((h - std::floor(h)) * 60.0f),
             held ? " (held)" : "");
    Note(b);
}

void CycleWeather() {
    static const char* const kNames[] = {"game", "clear", "rain", "snow"};
    const int next = (static_cast<int>(toggles::CurrentWeather()) + 1) % 4;
    toggles::SetWeather(static_cast<toggles::Weather>(next));
    char b[64];
    snprintf(b, sizeof b, "WEATHER: %s", kNames[next]);
    Note(b);
}

void Teleport(int slot) {
    const Config::Teleport t = config::Get().teleport;
    char b[64];
    if (slot < 1 || slot > Config::Teleport::kSlots || !t.slots[slot - 1].set) {
        snprintf(b, sizeof b, "TELEPORT: slot %d is not set", slot);
        Note(b);
        return;
    }
    const auto& s = t.slots[slot - 1];
    teleport::RequestTo(s.x, s.y, s.z, s.heading, -1);  // [teleport] mode; works with [teleport] enabled=0
    snprintf(b, sizeof b, "TELEPORT: slot %d", slot);
    Note(b);
}

bool GameHasFocus() {
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
    return pid == GetCurrentProcessId();
}

DWORD WINAPI HotkeyThread(void*) {
    bool was_down[256] = {};
    for (;;) {
        Sleep(30);
        const Config::Fkeys c = config::Get().fkeys;
        const bool active = c.enabled && GameHasFocus();
        const int step_ms = static_cast<int>(c.time_step * 1000.0f);

        // One entry per binding, rebuilt from the config every poll so ini edits apply live.
        struct Binding {
            int key;
            void (*run)(int arg);
            int arg;
        } b[7 + Config::Fkeys::kTeleports] = {
            {c.hud, [](int) { ToggleHud(); }, 0},
            {c.god, [](int) { ToggleGod(); }, 0},
            {c.time_back, [](int ms) { StepTime(-static_cast<float>(ms) / 1000.0f); }, step_ms},
            {c.time_forward, [](int ms) { StepTime(static_cast<float>(ms) / 1000.0f); }, step_ms},
            {c.weather, [](int) { CycleWeather(); }, 0},
            {c.reload_terrain, [](int) { hot_reload::RequestReload(); Note("RELOAD: terrain"); }, 0},
            {c.reload_locations, [](int) { location_reload::RequestReload(); Note("RELOAD: locations"); }, 0},
        };
        for (int i = 0; i < Config::Fkeys::kTeleports; ++i) b[7 + i] = {c.tp[i].key, [](int slot) { Teleport(slot); }, c.tp[i].slot};

        bool down_now[256] = {};
        for (const Binding& x : b) {
            if (x.key <= 0 || x.key > 255) continue;
            const bool down = active && (GetAsyncKeyState(x.key) & 0x8000);
            if (down && !was_down[x.key] && !down_now[x.key]) x.run(x.arg);  // edge-triggered; first binding wins on a shared key
            down_now[x.key] = down_now[x.key] || down;
        }
        memcpy(was_down, down_now, sizeof was_down);
    }
}

}  // namespace

void Install() {
    if (!RedirectCall(kCallGetHudSetting, kGetSetting, reinterpret_cast<void*>(&GetSettingHook),
                      reinterpret_cast<void**>(&g_origGetSetting))) {
        LOG("fkeys: HUD hook not installed (the other keys still work)");
    }
    // Creating (not waiting on) a thread is fine under the loader lock.
    if (HANDLE t = CreateThread(nullptr, 0, HotkeyThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("fkeys: installed");
}

}  // namespace jc3mod::features::fkeys
