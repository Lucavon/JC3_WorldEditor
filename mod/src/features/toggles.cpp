// Feature "toggles": harness switches for test runs (docs/harness.md "Toggles"). Idle until a command; the one ini
// switch it reads is [no_water_fog] (see "Water fog" below).
//
// Background running: AVAMainLoop (0x14000b1a0) polls GetForegroundWindow every frame. When the window lost focus
// (LoseFocus set [0x142e22a11]) and the game state is 4 (in game) it sets dil = 1 (`mov dil, 1` at 0x14000b25c) and
// skips the whole game tick, simulation and rendering alike. We patch that immediate to 0. LoseFocus (0x140001b70)
// also fires the "pause_game_checked" event (pause menu; call at 0x140001b99) and tells the sound library the window
// is unfocused (NGameSoundLibrary::SetWindowFocused(false), call at 0x140001b8b): both are redirected and skipped /
// passed `true` while on. LoseFocus still clears CInputDeviceManager::m_hasFocus (+0x70), so keys typed into other
// windows don't reach the game, and it still releases the mouse cursor.
//
// Sound: the game's Windows audio sessions (every active render endpoint, sessions whose process id is ours) are
// muted through ISimpleAudioVolume by a COM thread that re-checks every 2 s (sessions appear only once FMOD starts).
// Windows persists that mute per app, so a marker file (jc3mod_sound_muted.flag next to the exe) undoes it in the
// next game that starts without a harness "sound off".
//
// Fog: CFogManager::Update calls CRenderEngine::SetFogParams (0x1401732b0; writes the double-buffered fog fields at
// CRenderEngine +0x14d8..+0x1534, same layout as the May PDB) twice; both calls are redirected and, while fog is
// off, get no distance fog (start/end far away) and zero height-fog density. In clear weather the game's own values
// are already none (start 0, end 32000, density 0 seen at several times of day), so this changes nothing there.
//
// Water fog ([no_water_fog] enabled=1, live): the blue fog under water is the engine's own water fog. CFogManager
// (official PDB layout) holds m_FogParams (+0x30) and m_WaterFogParams (+0x4c, SFogParams: DistanceFogStart/End,
// HeightFogDensity/Start/Range, GradientHeight, Pollution) from the environment presets, and its Update hands the
// second set to SetFogParams with index 1 (the second call site), colour m_WaterFogBelowColor (+0xcc) while the camera
// is under water, else m_WaterFogAboveColor (+0xc0). CRenderEngine::SetFog (0x140184f40) turns index 1 into the
// shaders' fog constants (CRenderEngine +0x19fc.., +0x1cfc..); RenderContext::m_CameraUnderwater
// (CPostEffectsManager::IsUnderWater: eye y below the water level) picks it per pass. With the switch on, the index-1
// call gets the same no-fog values as `fog off` (start/end far away, height density 0); the air fog (index 0), the
// water surface, god rays and the underwater gradient band of the sky (CRenderBlockUnderwaterFogGradient) stay as
// they are. Nothing is patched beyond the call redirect the harness fog toggle already uses.
//
// Haze: the blue distance haze is aerial perspective drawn by NGraphicsEngine::CRenderBlockAtmosphericScattering
// (vtable 0x142364158, Draw = slot 30, one draw per frame), which also draws the sky; haze off skips it, so the sky
// renders black (clouds remain). CRenderBlockFogGradient (fog_gradient.ddsc) is not drawn at all with this sky model.
//
// Foliage: the vtables of NGraphicsEngine::CRenderBlockFoliage (0x1423355f8, leaves, grass, far billboards) and
// CRenderBlockBark (0x142335918, trunks) get their Draw / DrawZ slots (30 / 31; DrawZ also draws the shadow maps)
// replaced by functions that return at once while foliage is off.
//
// Weather: CWeatherController (CWeather + 0x250) listens to the events weather_sunny / weather_rain / weather_snow
// (set m_DominatedByEvent and forced severity / intensity / snow ratio), weather_restore (clears
// m_DominatedByEvent) and weather_instant (m_InstantMode: no blending). Handler 0x1403a2740. We fire them through
// the global event function (0x1400719d0, name + null payload) on the game thread.
//
// Player: CCharacter retail +0x20e9 bit 0 = Visible (read by CCharacter::UpdateModelVisibility, 0x14075ebe0, which
// hides the model and weapons), bit 1 = m_GodMode (written by CCharacter::SetGodMode, 0x1407fd7c0). CDamageable
// (base at 0) +0x22f = m_Invulnerable (CDamageable::HandleEvent's make-(in)vulnerable events), +0x22e dead,
// +0x232 current health, +0x1b0 max health (CDamageable::SetHealth clamps to it). Applied every game update to
// whatever character is the local player (respawns), and undone once when switched off.
//
// God also means no heat and no hostile targeting. CHeatManager singleton [0x142f186c0] (retail layout; the May PDB
// has these fields 0x168 later from m_Level on): +0x360 m_Level, +0x430 m_PlayerHeatImmuneTimer. Its update
// (0x140a630d0, from CGameStateRun::Update) counts that timer down in game state 4 and sets it to 3 s otherwise;
// CCharacter::AddHeatPoints (0x1407c3340) drops all points for the player (+0x29d0 IsPlayer) while it is > 0, which
// covers every source (shots, kills, vehicles, restricted areas, the heat seed of SetHeat 0x140a4fc70). While god is
// on we keep the timer at 5 s and, if a level is already up, call ClearHeat(silent) (0x140a4fa30, what the manager's
// deactivate / reset events and its own update call): level 0, heat target dropped, the player's heat points
// (+0x2720 int, +0x2728/+0x2730/+0x2738) zeroed, pursuer and spawn lists cleared. Below level 1 ClearHeat does
// nothing, so stray points are zeroed the same way by hand. Targeting: CAISenseTargetSelect::FindTarget (0x14068c6a0)
// takes the player as a candidate only while the heat level and the player's heat points are both non-zero, and its
// no-candidate fallback is the heat target, so with heat gone hostile AI no longer picks the player. The status reply
// shows m_NumChrTargetingMe (SAiEntityInstance +0x88, via CAiObjectEntity::GetInstance 0x1405c9200 on CCharacter
// +0x2600, as CCharacter::IsTargetedByHostileAI reads it). god off: the timer goes to 0 at once; heat works again.
#include "features/toggles.h"

#include <Windows.h>
#include <audiopolicy.h>
#include <mmdeviceapi.h>

#include <atomic>
#include <cstdio>

#include "code_patch.h"
#include "config.h"
#include "features/map_ui.h"
#include "log.h"

namespace jc3mod::features::toggles {
namespace {

// Background running
constexpr uintptr_t kMainLoopSkipImm = 0x14000b25e;  // imm8 of `mov dil, 1` (40 B7 01) at 0x14000b25c in AVAMainLoop
constexpr uintptr_t kCallPauseEvent = 0x140001b99;   // LoseFocus: event("pause_game_checked", null)
constexpr uintptr_t kCallSoundFocus = 0x140001b8b;   // LoseFocus: NGameSoundLibrary::SetWindowFocused(false)
constexpr uintptr_t kFireEvent = 0x1400719d0;        // void (const char* names, void* payload)
constexpr uintptr_t kSetWindowFocused = 0x140de6880;

// Fog
constexpr uintptr_t kCallSetFogParams[2] = {0x14033e484, 0x14033e516};  // in CFogManager::Update
constexpr uintptr_t kSetFogParams = 0x1401732b0;

// Foliage: vtables and their Draw / DrawZ slots
constexpr uintptr_t kVtblFoliage = 0x1423355f8, kFoliageDraw = 0x14012dda0, kFoliageDrawZ = 0x14012d9b0;
constexpr uintptr_t kVtblBark = 0x142335918, kBarkDraw = 0x140136f90, kBarkDrawZ = 0x140136a90;
constexpr uintptr_t kVtblScatter = 0x142364158, kScatterDraw = 0x14036a820;  // CRenderBlockAtmosphericScattering
constexpr int kSlotDraw = 30, kSlotDrawZ = 31;

// Player
constexpr uintptr_t kGetLocalPlayerCharacter = 0x1407d5b00;
constexpr size_t kCharFlags = 0x20e9;  // bit 0 Visible, bit 1 m_GodMode
constexpr size_t kMaxHealth = 0x1b0, kDead = 0x22e, kInvulnerable = 0x22f, kCurHealth = 0x232;
constexpr size_t kCharHeatPoints = 0x2720, kCharAiEntity = 0x2600;
constexpr uintptr_t kAiEntityGetInstance = 0x1405c9200;  // SAiEntityInstance* CAiObjectEntity::GetInstance() const
constexpr size_t kAiNumChrTargetingMe = 0x88;

// Heat
constexpr uintptr_t kHeatManagerPtr = 0x142f186c0;  // CHeatManager*
constexpr uintptr_t kClearHeat = 0x140a4fa30;       // void CHeatManager::ClearHeat(bool silent)
constexpr uintptr_t kSetHeatThreadSafe = 0x140a36880;  // (level, CCharacter*, ignore cap, force lock); AISetHeatLevel
constexpr size_t kHeatLevel = 0x360, kHeatImmuneTimer = 0x430;
constexpr float kHeatImmuneHold = 5.0f;

using PFN_FireEvent = void (*)(const char*, void*);
using PFN_SetWindowFocused = void (*)(bool);
using PFN_SetFogParams = void (*)(void*, const float*, const float*, float, float, float, float, float, float, int);
using PFN_Draw = void (*)(const void*, void*, const void*);
using PFN_GetLocalPlayerCharacter = uint8_t* (*)();
using PFN_ClearHeat = void (*)(void*, bool);
using PFN_SetHeatThreadSafe = void (*)(void*, int, void*, bool, bool);
using PFN_GetInstance = uint8_t* (*)(void*);

PFN_FireEvent g_fireEvent = nullptr, g_origPauseEvent = nullptr;
PFN_SetWindowFocused g_origSoundFocus = nullptr;
PFN_SetFogParams g_origFog[2] = {};
PFN_Draw g_origScatterDraw = nullptr;
std::atomic<bool> g_hazeOff{false};
PFN_Draw g_origFoliageDraw = nullptr, g_origFoliageDrawZ = nullptr, g_origBarkDraw = nullptr, g_origBarkDrawZ = nullptr;

std::atomic<bool> g_background{false}, g_backgroundPatched{false};
std::atomic<int> g_sound{-1};  // -1 = never touched, 0 = muted, 1 = on
std::atomic<int> g_soundSessions{-1};
std::atomic<bool> g_fogOff{false}, g_foliageOff{false}, g_invisible{false}, g_invulnerable{false};
std::atomic<int> g_weather{kWeatherGame}, g_weatherRequest{-1};
std::atomic<int> g_heatRequest{-1};
std::atomic<uint64_t> g_foliageSkipped{0};
// game's distStart, distEnd, heightDensity, heightStart, heightRange, pollution per SetFogParams index (0 air, 1 water)
float g_lastFog[2][6] = {};
std::atomic<int> g_waterFogOffSeen{-1};  // [no_water_fog] state the water-fog hook last applied (-1 = not called yet)

// Game-thread state (OnGameUpdate only)
bool g_hidApplied = false, g_godApplied = false;
uint32_t g_updates = 0;
struct PlayerSeen {
    bool valid = false;
    int health = 0, max_health = 0;
    bool visible = false, invulnerable = false, god = false;
    int heat_level = -1, heat_points = 0, targeted_by = -1;
    float heat_immune = 0.0f;
    uint32_t heat_clears = 0;
};
PlayerSeen g_seen;  // written on the game thread, read racily by Report (diagnostic only)

// --- background --------------------------------------------------------------------------------------------------

void PauseEventHook(const char* names, void* payload) {
    if (g_background) {
        LOG("toggles: window lost focus; running on (pause event skipped)");
        return;
    }
    g_origPauseEvent(names, payload);
}

void SoundFocusHook(bool focused) { g_origSoundFocus(focused || g_background); }

// --- fog ---------------------------------------------------------------------------------------------------------

template <int I>
void FogHook(void* re, const float* towards, const float* away, float dist_start, float dist_end, float height_density,
             float height_start, float height_range, float pollution, int index) {
    const float v[6] = {dist_start, dist_end, height_density, height_start, height_range, pollution};
    memcpy(g_lastFog[I], v, sizeof v);
    bool off = g_fogOff;
    if (I == 1) {  // index 1 = CFogManager::m_WaterFogParams (see "Water fog")
        const bool water_off = config::Get().no_water_fog.enabled;
        if (g_waterFogOffSeen.exchange(water_off ? 1 : 0) != (water_off ? 1 : 0))
            LOG("toggles: water fog %s ([no_water_fog] enabled=%d)", water_off ? "off" : "as the game sets it", water_off);
        off = off || water_off;
    }
    if (off) {
        dist_start = 1.0e6f;
        dist_end = 2.0e6f;
        height_density = 0.0f;
    }
    g_origFog[I](re, towards, away, dist_start, dist_end, height_density, height_start, height_range, pollution, index);
}

void ScatterDraw(const void* self, void* ctx, const void* info) {
    if (!g_hazeOff) g_origScatterDraw(self, ctx, info);
}

// --- foliage -----------------------------------------------------------------------------------------------------

void FoliageDraw(const void* self, void* ctx, const void* info) {
    if (g_foliageOff) return (void)g_foliageSkipped.fetch_add(1, std::memory_order_relaxed);
    g_origFoliageDraw(self, ctx, info);
}
void FoliageDrawZ(const void* self, void* ctx, const void* info) {
    if (g_foliageOff) return (void)g_foliageSkipped.fetch_add(1, std::memory_order_relaxed);
    g_origFoliageDrawZ(self, ctx, info);
}
void BarkDraw(const void* self, void* ctx, const void* info) {
    if (g_foliageOff) return (void)g_foliageSkipped.fetch_add(1, std::memory_order_relaxed);
    g_origBarkDraw(self, ctx, info);
}
void BarkDrawZ(const void* self, void* ctx, const void* info) {
    if (g_foliageOff) return (void)g_foliageSkipped.fetch_add(1, std::memory_order_relaxed);
    g_origBarkDrawZ(self, ctx, info);
}

// Replaces one vtable slot (in .rdata) if it still points at expected_va.
bool PatchSlot(uintptr_t vtable_va, int slot, uintptr_t expected_va, void* replacement, PFN_Draw* original) {
    auto p = reinterpret_cast<void**>(ExeAddress(vtable_va)) + slot;
    if (reinterpret_cast<uintptr_t>(*p) != ExeAddress(expected_va)) {
        LOG("toggles: vtable 0x%llx slot %d is %p, not 0x%llx; not patching", static_cast<unsigned long long>(vtable_va),
            slot, *p, static_cast<unsigned long long>(expected_va));
        return false;
    }
    DWORD old;
    if (!VirtualProtect(p, sizeof(void*), PAGE_READWRITE, &old)) return false;
    *original = reinterpret_cast<PFN_Draw>(*p);
    *p = replacement;
    VirtualProtect(p, sizeof(void*), old, &old);
    return true;
}

// --- sound -------------------------------------------------------------------------------------------------------

template <class T>
void Release(T*& p) {
    if (p) p->Release();
    p = nullptr;
}

// Sets the mute state of every audio session of this process on every active render endpoint; returns their count.
int ApplyMute(bool mute) {
    IMMDeviceEnumerator* en = nullptr;
    IMMDeviceCollection* devs = nullptr;
    int sessions = 0;
    UINT ndev = 0;
    if (FAILED(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, IID_PPV_ARGS(&en))) ||
        FAILED(en->EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE, &devs)) || FAILED(devs->GetCount(&ndev))) {
        ndev = 0;
    }
    const DWORD self = GetCurrentProcessId();
    for (UINT i = 0; i < ndev; ++i) {
        IMMDevice* dev = nullptr;
        IAudioSessionManager2* mgr = nullptr;
        IAudioSessionEnumerator* se = nullptr;
        int n = 0;
        if (SUCCEEDED(devs->Item(i, &dev)) &&
            SUCCEEDED(dev->Activate(__uuidof(IAudioSessionManager2), CLSCTX_ALL, nullptr, reinterpret_cast<void**>(&mgr))) &&
            SUCCEEDED(mgr->GetSessionEnumerator(&se)) && SUCCEEDED(se->GetCount(&n))) {
            for (int j = 0; j < n; ++j) {
                IAudioSessionControl* sc = nullptr;
                IAudioSessionControl2* sc2 = nullptr;
                ISimpleAudioVolume* vol = nullptr;
                DWORD pid = 0;
                if (SUCCEEDED(se->GetSession(j, &sc)) && SUCCEEDED(sc->QueryInterface(IID_PPV_ARGS(&sc2))) &&
                    SUCCEEDED(sc2->GetProcessId(&pid)) && pid == self && SUCCEEDED(sc->QueryInterface(IID_PPV_ARGS(&vol)))) {
                    BOOL cur = FALSE;
                    if (SUCCEEDED(vol->GetMute(&cur)) && !cur != !mute) vol->SetMute(mute, nullptr);
                    ++sessions;
                }
                Release(vol);
                Release(sc2);
                Release(sc);
            }
        }
        Release(se);
        Release(mgr);
        Release(dev);
    }
    Release(devs);
    Release(en);
    return sessions;
}

// Windows keeps an app's session mute across launches (volume mixer persistence), so a harness mute would carry over
// into a game the user starts by hand. While we hold a mute, a marker file next to the exe says so; a game that starts
// with the marker present unmutes once (unless a harness "sound off" arrives first) and then leaves the mixer alone.
wchar_t g_muteMarker[MAX_PATH];
bool g_restoring = false;

void InitMuteMarker() {
    DWORD n = GetModuleFileNameW(nullptr, g_muteMarker, MAX_PATH);
    while (n && g_muteMarker[n - 1] != L'\\') --n;
    g_muteMarker[n] = 0;
    wcscat_s(g_muteMarker, L"jc3mod_sound_muted.flag");
    if (GetFileAttributesW(g_muteMarker) != INVALID_FILE_ATTRIBUTES) {
        int untouched = -1;
        if (g_sound.compare_exchange_strong(untouched, 1)) {
            g_restoring = true;
            LOG("toggles: mute marker from a harness run found, unmuting this game");
        }
    }
}

void SetMuteMarker(bool muted) {
    static int last = -1;
    if (last == static_cast<int>(muted)) return;
    last = muted;
    if (muted) {
        HANDLE h = CreateFileW(g_muteMarker, GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
    } else {
        DeleteFileW(g_muteMarker);
    }
}

DWORD WINAPI SoundThread(void*) {
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    int logged = -2;  // want * 1000 + sessions last logged
    for (;;) {
        const int want = g_sound;
        if (want >= 0) {
            const int n = ApplyMute(want == 0);
            g_soundSessions = n;
            if (n > 0) SetMuteMarker(want == 0);
            if (want * 1000 + n != logged) LOG("toggles: sound %s, %d audio session(s)", want ? "on" : "muted", n);
            logged = want * 1000 + n;
            if (g_restoring && want == 1 && n > 0) {  // restored: hand the mixer back to the user
                int on = 1;
                g_sound.compare_exchange_strong(on, -1);
                g_restoring = false;
            }
        }
        Sleep(2000);
    }
}

// --- game thread -------------------------------------------------------------------------------------------------

void FireWeather(int w, bool first) {
    static const char* const kEvents[] = {"weather_restore", "weather_sunny", "weather_rain", "weather_snow"};
    g_fireEvent(kEvents[w], nullptr);
    if (first && w != kWeatherGame) g_fireEvent("weather_instant", nullptr);
}

// SEH-only: heat manager and player character reads and writes.
void ApplyPlayer(bool hide, bool god) {
    static uint32_t heat_clears = 0;
    static bool heat_applied = false;
    PlayerSeen seen;
    __try {
        uint8_t* ch = reinterpret_cast<PFN_GetLocalPlayerCharacter>(ExeAddress(kGetLocalPlayerCharacter))();
        uint8_t* hm = *reinterpret_cast<uint8_t**>(ExeAddress(kHeatManagerPtr));
        if (hm) {
            float& immune = *reinterpret_cast<float*>(hm + kHeatImmuneTimer);
            const int level = *reinterpret_cast<int*>(hm + kHeatLevel);
            const int points = ch ? *reinterpret_cast<int*>(ch + kCharHeatPoints) : 0;
            if (god) {
                if (!heat_applied) LOG("toggles: god on: heat level %d, player heat points %d", level, points);
                heat_applied = true;
                if (immune < kHeatImmuneHold) immune = kHeatImmuneHold;
                if (level > 0) {
                    reinterpret_cast<PFN_ClearHeat>(ExeAddress(kClearHeat))(hm, true);
                    ++heat_clears;
                    LOG("toggles: god: heat level %d (points %d) cleared -> level %d", level, points,
                        *reinterpret_cast<int*>(hm + kHeatLevel));
                } else if (ch && points != 0) {  // ClearHeat skips the character below level 1; same fields
                    memset(ch + kCharHeatPoints, 0, 0xc);  // +0x2720 .. +0x272b
                    memset(ch + kCharHeatPoints + 0x10, 0, 0xc);  // +0x2730 .. +0x273b
                    LOG("toggles: god: player heat points %d zeroed (level 0)", points);
                }
            } else if (heat_applied) {
                immune = 0.0f;
                heat_applied = false;
                LOG("toggles: god off: heat back on (level %d)", level);
            }
            const int req = g_heatRequest.exchange(-1);
            if (req >= 0 && ch) {  // applied by the manager's next update, like AISetHeatLevel's
                reinterpret_cast<PFN_SetHeatThreadSafe>(ExeAddress(kSetHeatThreadSafe))(hm, req, ch, false, false);
                LOG("toggles: heat %d requested (level now %d, god %s)", req, level, god ? "on" : "off");
            }
            seen.heat_level = *reinterpret_cast<int*>(hm + kHeatLevel);
            seen.heat_immune = immune;
        }
        seen.heat_clears = heat_clears;
        if (ch) {
            seen.heat_points = *reinterpret_cast<int*>(ch + kCharHeatPoints);
            const uint8_t* ai = reinterpret_cast<PFN_GetInstance>(ExeAddress(kAiEntityGetInstance))(ch + kCharAiEntity);
            seen.targeted_by = ai ? *reinterpret_cast<const int*>(ai + kAiNumChrTargetingMe) : -1;
            uint8_t& flags = ch[kCharFlags];
            if (hide) {
                flags &= ~1;
                g_hidApplied = true;
            } else if (g_hidApplied) {
                flags |= 1;
                g_hidApplied = false;
            }
            if (god) {
                flags |= 2;
                ch[kInvulnerable] = 1;
                auto& cur = *reinterpret_cast<int16_t*>(ch + kCurHealth);
                const int16_t max = *reinterpret_cast<int16_t*>(ch + kMaxHealth);
                if (!ch[kDead] && max > 0 && cur < max) cur = max;
                g_godApplied = true;
            } else if (g_godApplied) {
                flags &= ~2;
                ch[kInvulnerable] = 0;
                g_godApplied = false;
            }
            seen.valid = true;
            seen.health = *reinterpret_cast<int16_t*>(ch + kCurHealth);
            seen.max_health = *reinterpret_cast<int16_t*>(ch + kMaxHealth);
            seen.visible = flags & 1;
            seen.god = (flags & 2) != 0;
            seen.invulnerable = ch[kInvulnerable] != 0;
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        seen.valid = false;
    }
    g_seen = seen;
}

}  // namespace

void SetBackground(bool on) {
    g_background = on;
    const uint8_t skip = 1, run = 0;
    if (on != g_backgroundPatched.load() &&
        PatchBytes(kMainLoopSkipImm, on ? &skip : &run, on ? &run : &skip, 1)) {
        g_backgroundPatched = on;
    }
    LOG("toggles: background running %s", on ? "on" : "off");
}

void SetSound(bool on) {
    g_sound = on ? 1 : 0;
    LOG("toggles: sound %s requested", on ? "on" : "off");
}

void SetFog(bool on) {
    g_fogOff = !on;
    LOG("toggles: fog %s", on ? "on" : "off");
}

void SetHaze(bool on) {
    g_hazeOff = !on;
    LOG("toggles: haze (and sky) %s", on ? "on" : "off");
}

void SetFoliage(bool on) {
    g_foliageOff = !on;
    LOG("toggles: foliage %s", on ? "on" : "off");
}

void SetWeather(Weather w) {
    g_weather = w;
    g_weatherRequest = w;
    LOG("toggles: weather %d requested", static_cast<int>(w));
}

void SetInvisible(bool on) {
    g_invisible = on;
    LOG("toggles: player invisible %s", on ? "on" : "off");
}

void SetInvulnerable(bool on) {
    g_invulnerable = on;
    LOG("toggles: player invulnerable %s", on ? "on" : "off");
}

void RequestHeat(int level) {
    g_heatRequest = level;
    LOG("toggles: heat %d requested", level);
}

Weather CurrentWeather() { return static_cast<Weather>(g_weather.load()); }
bool Invisible() { return g_invisible; }
bool Invulnerable() { return g_invulnerable; }

void OnGameUpdate() {
    ++g_updates;
    map_ui::OnGameUpdate();
    const int req = g_weatherRequest.exchange(-1);
    const int w = g_weather;
    if (req >= 0) {
        FireWeather(req, true);
    } else if (w != kWeatherGame && g_updates % 600 == 0) {
        FireWeather(w, false);  // keep it dominated (e.g. after a load) without re-forcing instant blends
    }
    ApplyPlayer(g_invisible, g_invulnerable);
}

std::string Report() {
    static const char* const kWeather[] = {"game", "clear", "rain", "snow"};
    const PlayerSeen p = g_seen;
    char b[1024];
    int n = snprintf(b, sizeof b,
                     "{\"background\":%s,\"sound\":\"%s\",\"sound_sessions\":%d,\"fog\":%s,\"foliage\":%s,\"weather\":\"%s\","
                     "\"invisible\":%s,\"invulnerable\":%s,\"foliage_draws_skipped\":%llu,"
                     "\"game_fog\":[%.1f,%.1f,%.5f,%.1f,%.1f,%.3f],\"game_water_fog\":[%.1f,%.1f,%.5f,%.1f,%.1f,%.3f],"
                     "\"no_water_fog\":%d,\"haze\":%s",
                     g_background ? "true" : "false", g_sound < 0 ? "untouched" : (g_sound ? "on" : "muted"),
                     g_soundSessions.load(), g_fogOff ? "false" : "true", g_foliageOff ? "false" : "true",
                     kWeather[g_weather], g_invisible ? "true" : "false", g_invulnerable ? "true" : "false",
                     static_cast<unsigned long long>(g_foliageSkipped.load()), g_lastFog[0][0], g_lastFog[0][1],
                     g_lastFog[0][2], g_lastFog[0][3], g_lastFog[0][4], g_lastFog[0][5], g_lastFog[1][0], g_lastFog[1][1],
                     g_lastFog[1][2], g_lastFog[1][3], g_lastFog[1][4], g_lastFog[1][5], g_waterFogOffSeen.load(),
                     g_hazeOff ? "false" : "true");
    if (p.valid) {
        n += snprintf(b + n, sizeof b - n,
                      ",\"player\":{\"health\":%d,\"max_health\":%d,\"visible\":%s,\"god_mode\":%s,\"invulnerable\":%s,"
                      "\"heat_level\":%d,\"heat_points\":%d,\"heat_immune\":%.2f,\"heat_clears\":%u,\"targeted_by\":%d}",
                      p.health, p.max_health, p.visible ? "true" : "false", p.god ? "true" : "false",
                      p.invulnerable ? "true" : "false", p.heat_level, p.heat_points, p.heat_immune, p.heat_clears,
                      p.targeted_by);
    }
    snprintf(b + n, sizeof b - n, "}");
    return b;
}

void Install() {
    if (!ExeIsKnownBuild()) {
        LOG("toggles: unknown exe build, not installed");
        return;
    }
    g_fireEvent = reinterpret_cast<PFN_FireEvent>(ExeAddress(kFireEvent));
    bool ok = RedirectCall(kCallPauseEvent, kFireEvent, reinterpret_cast<void*>(&PauseEventHook),
                           reinterpret_cast<void**>(&g_origPauseEvent));
    ok &= RedirectCall(kCallSoundFocus, kSetWindowFocused, reinterpret_cast<void*>(&SoundFocusHook),
                       reinterpret_cast<void**>(&g_origSoundFocus));
    ok &= RedirectCall(kCallSetFogParams[0], kSetFogParams, reinterpret_cast<void*>(&FogHook<0>),
                       reinterpret_cast<void**>(&g_origFog[0]));
    ok &= RedirectCall(kCallSetFogParams[1], kSetFogParams, reinterpret_cast<void*>(&FogHook<1>),
                       reinterpret_cast<void**>(&g_origFog[1]));
    ok &= PatchSlot(kVtblScatter, kSlotDraw, kScatterDraw, reinterpret_cast<void*>(&ScatterDraw), &g_origScatterDraw);
    ok &= PatchSlot(kVtblFoliage, kSlotDraw, kFoliageDraw, reinterpret_cast<void*>(&FoliageDraw), &g_origFoliageDraw);
    ok &= PatchSlot(kVtblFoliage, kSlotDrawZ, kFoliageDrawZ, reinterpret_cast<void*>(&FoliageDrawZ), &g_origFoliageDrawZ);
    ok &= PatchSlot(kVtblBark, kSlotDraw, kBarkDraw, reinterpret_cast<void*>(&BarkDraw), &g_origBarkDraw);
    ok &= PatchSlot(kVtblBark, kSlotDrawZ, kBarkDrawZ, reinterpret_cast<void*>(&BarkDrawZ), &g_origBarkDrawZ);
    InitMuteMarker();
    // Creating (not waiting on) a thread is fine under the loader lock.
    if (HANDLE t = CreateThread(nullptr, 0, SoundThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("toggles: installed%s", ok ? "" : " (some hooks missing, see above)");
}

}  // namespace jc3mod::features::toggles
