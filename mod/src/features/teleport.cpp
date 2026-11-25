// Feature "teleport": hotkeys that send the player to fixed world positions from jc3mod.ini (docs/teleport.md).
//
// Three engine paths, chosen by `mode`:
//  - fast_travel (default): the game's own fast travel. CMissionManager::FastTravelToSettlement/ToBoomIsland
//    only write the destination to the mission manager (+0x420, float3) and set its pending flag (+0x41f)
//    under the manager's lock (+0x430); the mission manager then runs the whole fast travel (load screen,
//    streaming, placement). We do the same with our own position.
//  - instant: CGameWorld::TeleportPlayerInstant (IGameWorld vtable slot 0xa0, 0x140a126c0): moves the player, camera
//    and HUD synchronously in this frame, no fade, no wait for streaming. (TeleportPlayer with CTeleport's arguments
//    fades to black and UpdateTeleport only fades back once CLandscapeManager::IsDoneLoading, which a 250 m hop in the
//    air can keep false for seconds or for good: the black "loading" screen.) Hops over kInstantRangeM (horizontal,
//    from the player) or without a known player position fall back to load: the destination isn't streamed in.
//  - load: TeleportPlayer exactly as fast travel's placement step calls it (FUN_140a87ce0: null state, load state,
//    no fade, no load screen), but at the given position instead of fast travel's (x + 15, y + 500, z + 335), with
//    flags = keep mission instead of 4 (player left disabled for the heli sequence), and without the
//    msy_fasttravel_loaded event (heli drop) or the 3 h time skip. Streams the destination in; works anywhere.
// instant and load face `heading` (degrees, 0 = north = -Z, 90 = east = +X).
// Player gravity (harness `gravity`): CCharacter::m_CurrentGravity (CVector3f, May PDB +0x2800, retail +0x2770 like
// every field around it) is what the air movement integrates, but NAirMovement::UpdateAirPhysics (0x1407e1680, the
// jump/fall/free-fall states) first sets it to (0, settings->m_Gravity, 0) from its SCharacterAirMovementSettings
// argument every frame (in-game 2026-10-17: writing m_CurrentGravity alone left the fall unchanged). So its three
// call sites are redirected: for the local player, it gets a copy of the settings with m_Gravity scaled. On the
// ground gravity plays no part. We also write default * scale into m_CurrentGravity every frame (status reports it,
// and other readers such as CalculateFallDistance see the same value). Parachute and wingsuit use their own physics.
// All of this is issued on the main thread: the one call to CGameWorld::UpdateTeleport (in UpdatePostSim) is
// redirected to UpdateTeleportHook. The hotkey thread only records which slot was pressed.
#include "features/teleport.h"

#include <Windows.h>

#include <atomic>
#include <cmath>
#include <cstring>
#include <cstdio>

#include "code_patch.h"
#include "config.h"
#include "features/coords.h"
#include "features/game_jobs.h"
#include "features/level_design.h"
#include "log.h"

namespace jc3mod::features::teleport {
namespace {

constexpr uintptr_t kCallUpdateTeleport = 0x140a14b74;  // in CGameWorld::UpdatePostSim
constexpr uintptr_t kUpdateTeleport = 0x140a128a0;      // void (CGameWorld*, float dt)
constexpr uintptr_t kGameWorldPtr = 0x142f17cd0;        // IGameWorld* (Base::CSingle<IGameWorld>)
constexpr size_t kSlotTeleportPlayer = 0x98;
constexpr size_t kSlotTeleportPlayerInstant = 0xa0;
constexpr size_t kSlotIsTeleporting = 0xa8;
constexpr uint32_t kFlagKeepMission = 1;
constexpr float kPi = 3.14159265f;
constexpr uintptr_t kMissionManagerPtr = 0x142f188d0;          // NMissionSystem::CMissionManager*
constexpr uintptr_t kIsFastTravelCurrentlyAllowed = 0x140aa1d30;  // bool (CMissionManager*)
constexpr size_t kMgrFastTravelPending = 0x41f;               // u8
constexpr size_t kMgrFastTravelTarget = 0x420;                // float x, y, z
constexpr size_t kMgrLock = 0x430;                            // CRITICAL_SECTION*
constexpr uintptr_t kGetLocalPlayerCharacter = 0x1407d5b00;    // CCharacter* ()
constexpr size_t kCharacterCurrentGravity = 0x2770;            // CVector3f
constexpr uintptr_t kDefaultGravity = 0x142d62480;            // CCharacter::s_DefaultGravity
constexpr uintptr_t kUpdateAirPhysics = 0x1407e1680;          // void (CCharacter*, float dt, CVector2f*, settings*)
constexpr uintptr_t kCallsUpdateAirPhysics[] = {0x140828efa, 0x1408292ce, 0x14082df50};
constexpr size_t kAirSettingsCopy = 0x240;                    // SCharacterAirMovementSettings: 0x1c4 (May) + margin

using PFN_UpdateTeleport = void (*)(void*, float);
using PFN_TeleportPlayer = void (*)(void* world_iface, const float* matrix, const void* state, bool use_load_state,
                                    bool use_fade, float fade_in, float fade_out, uint32_t flags, void* done_event,
                                    bool use_load_screen);
using PFN_TeleportPlayerInstant = void (*)(void* world_iface, const float* matrix, const void* state, uint32_t flags);
using PFN_IsTeleporting = bool (*)(void* world_iface);
using PFN_IsFastTravelAllowed = bool (*)(void* mission_manager);

PFN_UpdateTeleport g_origUpdate = nullptr;
std::atomic<int> g_requested{-1};  // slot index, -1 = none

// Harness destination: written before g_ipcMode is set, read on the game thread after it is taken.
Config::Teleport::Slot g_ipcDest;
std::atomic<int> g_ipcMode{-2};  // -2 = none, -1 = [teleport] mode, else Config::Teleport::Mode
SRWLOCK g_ipcLock = SRWLOCK_INIT;
std::atomic<float> g_gravityScale{NAN};  // NaN = leave the game's gravity alone

void* Slot(void* obj, size_t offset) { return *reinterpret_cast<void**>(*reinterpret_cast<uint8_t**>(obj) + offset); }

void FastTravel(const Config::Teleport::Slot& s) {
    auto mgr = *reinterpret_cast<uint8_t**>(ExeAddress(kMissionManagerPtr));
    if (!mgr) {
        LOG("teleport: no mission manager yet");
        return;
    }
    const bool allowed = reinterpret_cast<PFN_IsFastTravelAllowed>(ExeAddress(kIsFastTravelCurrentlyAllowed))(mgr);
    auto lock = *reinterpret_cast<CRITICAL_SECTION**>(mgr + kMgrLock);
    EnterCriticalSection(lock);
    auto target = reinterpret_cast<float*>(mgr + kMgrFastTravelTarget);
    target[0] = s.x;
    target[1] = s.y;
    target[2] = s.z;
    mgr[kMgrFastTravelPending] = 1;
    LeaveCriticalSection(lock);
    LOG("teleport: fast travel requested (game says fast travel %s right now)", allowed ? "allowed" : "NOT allowed; forced");
}

// Row-major, rows = right, up, Z, translation. The character faces -Z of its matrix (in-game 2026-10-17: rows built
// for "+Z = heading 180" left the player looking north), so for heading h (0 = north = -Z) the Z row is the
// opposite of the facing: rows for h + 180, i.e. Z row (sin h', 0, -cos h'), right = up x Z row.
void Matrix(const Config::Teleport::Slot& s, float m[16]) {
    const float h = (s.heading + 180.0f) * kPi / 180.0f, fx = sinf(h), fz = -cosf(h);
    const float r[16] = {fz, 0, -fx, 0, 0, 1, 0, 0, fx, 0, fz, 0, s.x, s.y, s.z, 1};
    memcpy(m, r, sizeof r);
}

void* WorldIfIdle() {
    void* world = *reinterpret_cast<void**>(ExeAddress(kGameWorldPtr));
    if (!world) {
        LOG("teleport: no game world yet");
        return nullptr;
    }
    if (reinterpret_cast<PFN_IsTeleporting>(Slot(world, kSlotIsTeleporting))(world)) {
        LOG("teleport: a teleport is already in progress, ignored");
        return nullptr;
    }
    return world;
}

void Load(const Config::Teleport::Slot& s) {
    void* world = WorldIfIdle();
    if (!world) return;
    float m[16];
    Matrix(s, m);
    reinterpret_cast<PFN_TeleportPlayer>(Slot(world, kSlotTeleportPlayer))(world, m, nullptr, true, false, 0.0f, 0.0f,
                                                                            kFlagKeepMission, nullptr, false);
}

// TeleportPlayerInstant: state null (a non-null one is applied to the character), flags 1 = keep the active mission.
void Instant(const Config::Teleport::Slot& s) {
    float dist = 0;
    if (!InstantInRange(s.x, s.z, &dist)) {
        LOG("teleport: instant hop of %.0f m is beyond %.0f m (or no player): load mode instead", dist, kInstantRangeM);
        Load(s);
        return;
    }
    void* world = WorldIfIdle();
    if (!world) return;
    float m[16];
    Matrix(s, m);
    reinterpret_cast<PFN_TeleportPlayerInstant>(Slot(world, kSlotTeleportPlayerInstant))(world, m, nullptr,
                                                                                          kFlagKeepMission);
}

void Issue(const Config::Teleport& c, const Config::Teleport::Slot& s, const char* who) {
    static const char* const kNames[] = {"fast travel", "instant", "load"};
    LOG("teleport: %s -> X %.1f Y %.1f Z %.1f heading %.0f (%s)", who, s.x, s.y, s.z, s.heading, kNames[c.mode]);
    // LD flycam: Rico is paused and pulled to the camera every frame, so a fast travel / load never completes (black screen for
    // good); the fly camera jumps instead (camera 2 m above Y = Rico's follow height, so he ends up about at Y).
    if (level_design::RedirectTeleport(s.x, s.y, s.z, 2.0f, who)) return;
    if (c.mode == Config::Teleport::kFastTravel) {
        FastTravel(s);
    } else if (c.mode == Config::Teleport::kInstant) {
        Instant(s);
    } else {
        Load(s);
    }
}

// CMissionManager::Update (0x140ad3300) consumes the fast-travel request (+0x41f) every frame: with a restart point id (+0x42c)
// it calls 0x140a87c00 (ROM / restart point), else 0x140a87ce0(mgr, &target) = the whole fast travel (time +3 h,
// msy_fasttravel_loaded heli drop, TeleportPlayer at target + (15, 500, 335) with load state and flags 4). Both calls are
// redirected so that a fast travel while the LD fly camera runs (the game's PDA map, `tp --mode fast`, hotkeys) never starts.
constexpr uintptr_t kCallFastTravelStart = 0x140ad33f1, kFastTravelStart = 0x140a87ce0;
constexpr uintptr_t kCallFastTravelRom = 0x140ad33cb, kFastTravelRom = 0x140a87c00;
using PFN_FastTravelStart = void (*)(void* mgr, const float* target);
using PFN_FastTravelRom = void (*)(void* mgr, int restart_point);
PFN_FastTravelStart g_origFastTravel = nullptr;
PFN_FastTravelRom g_origFastTravelRom = nullptr;

void FastTravelStartHook(void* mgr, const float* target) {
    // Settlements: the target is the settlement's point; the fly camera goes 30 m above it.
    if (target && level_design::RedirectTeleport(target[0], target[1], target[2], 30.0f, "fast travel")) return;
    g_origFastTravel(mgr, target);
}

void FastTravelRomHook(void* mgr, int restart_point) {
    if (level_design::FlycamBusy()) {
        LOG("teleport: fast travel to restart point %d ignored while the level design fly camera is on", restart_point);
        return;
    }
    g_origFastTravelRom(mgr, restart_point);
}

using PFN_GetLocalPlayerCharacter = uint8_t* (*)();

bool WriteGravity(float scale) {
    __try {
        uint8_t* ch = reinterpret_cast<PFN_GetLocalPlayerCharacter>(ExeAddress(kGetLocalPlayerCharacter))();
        if (!ch) return false;
        auto def = reinterpret_cast<const float*>(ExeAddress(kDefaultGravity));
        auto g = reinterpret_cast<float*>(ch + kCharacterCurrentGravity);
        for (int i = 0; i < 3; ++i) g[i] = def[i] * scale;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

using PFN_UpdateAirPhysics = void (*)(void*, float, void*, const void*);
PFN_UpdateAirPhysics g_origAir = nullptr;

bool CopySettings(const void* settings, uint8_t* out) {
    __try {
        memcpy(out, settings, kAirSettingsCopy);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

void UpdateAirPhysicsHook(void* character, float dt, void* input, const void* settings) {
    const float g = g_gravityScale.load(std::memory_order_relaxed);
    alignas(16) uint8_t copy[kAirSettingsCopy];
    if (!std::isnan(g) && settings &&
        character == reinterpret_cast<PFN_GetLocalPlayerCharacter>(ExeAddress(kGetLocalPlayerCharacter))() &&
        CopySettings(settings, copy)) {
        *reinterpret_cast<float*>(copy) *= g;  // m_Gravity
        g_origAir(character, dt, input, copy);
        return;
    }
    g_origAir(character, dt, input, settings);
}

void UpdateTeleportHook(void* game_world, float dt) {
    const int slot = g_requested.exchange(-1);
    if (slot >= 0) {
        const Config::Teleport c = config::Get().teleport;
        char who[16];
        snprintf(who, sizeof who, "slot %d", slot + 1);
        if (c.enabled) Issue(c, c.slots[slot], who);
    }
    if (g_ipcMode.load(std::memory_order_relaxed) != -2) {
        AcquireSRWLockExclusive(&g_ipcLock);
        const int mode = g_ipcMode.exchange(-2);
        const Config::Teleport::Slot dest = g_ipcDest;
        ReleaseSRWLockExclusive(&g_ipcLock);
        Config::Teleport c = config::Get().teleport;
        if (mode >= 0) c.mode = mode;
        Issue(c, dest, "harness");
    }
    const float g = g_gravityScale.load(std::memory_order_relaxed);
    if (!std::isnan(g)) WriteGravity(g);
    level_design::OnPostSim();  // LD-a: Rico's layer / follow / landing (after the physics step)
    game_jobs::Drain(game_jobs::kPostSim);  // L1b link jobs that touch physics (ground, ...): after the step, before the camera
    g_origUpdate(game_world, dt);
}

bool GameHasFocus() {
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
    return pid == GetCurrentProcessId();
}

DWORD WINAPI HotkeyThread(void*) {
    bool was_down[Config::Teleport::kSlots] = {};
    for (;;) {
        Sleep(30);
        const Config::Teleport c = config::Get().teleport;
        const bool focus = c.enabled && GameHasFocus();
        for (int i = 0; i < Config::Teleport::kSlots; ++i) {
            const auto& s = c.slots[i];
            const bool down = focus && s.set && s.key && (GetAsyncKeyState(s.key) & 0x8000);
            if (down && !was_down[i]) {
                g_requested = i;
                LOG("teleport: key for slot %d pressed", i + 1);
            }
            was_down[i] = down;
        }
    }
}

bool ReadState(bool* pending, bool* teleporting) {
    __try {
        auto mgr = *reinterpret_cast<uint8_t**>(ExeAddress(kMissionManagerPtr));
        void* world = *reinterpret_cast<void**>(ExeAddress(kGameWorldPtr));
        if (!mgr || !world) return false;
        *pending = mgr[kMgrFastTravelPending] != 0;
        *teleporting = reinterpret_cast<PFN_IsTeleporting>(Slot(world, kSlotIsTeleporting))(world);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

}  // namespace

bool InstantInRange(float x, float z, float* dist) {
    float p[3];
    *dist = INFINITY;
    if (!coords::PlayerPosition(p)) return false;
    *dist = hypotf(x - p[0], z - p[2]);
    return *dist <= kInstantRangeM;
}

void RequestTo(float x, float y, float z, float heading, int mode) {
    AcquireSRWLockExclusive(&g_ipcLock);
    g_ipcDest.x = x;
    g_ipcDest.y = y;
    g_ipcDest.z = z;
    g_ipcDest.heading = heading;
    g_ipcDest.set = true;
    g_ipcMode = mode < -1 || mode > Config::Teleport::kLoad ? -1 : mode;
    ReleaseSRWLockExclusive(&g_ipcLock);
}

void SetGravityScale(float scale) {
    g_gravityScale = scale;
    if (std::isnan(scale)) {
        WriteGravity(1.0f);  // hand back the default once; the game's own states take over again
        LOG("teleport: player gravity back to the game's");
    } else {
        LOG("teleport: player gravity held at %.2f x default", scale);
    }
}

float GravityScale() { return g_gravityScale; }

bool PlayerGravity(float out[3]) {
    __try {
        uint8_t* ch = reinterpret_cast<PFN_GetLocalPlayerCharacter>(ExeAddress(kGetLocalPlayerCharacter))();
        if (!ch) return false;
        memcpy(out, ch + kCharacterCurrentGravity, 12);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

bool State(bool* fast_travel_pending, bool* teleporting) {
    *fast_travel_pending = *teleporting = false;
    return ReadState(fast_travel_pending, teleporting);
}

void Install() {
    if (!RedirectCall(kCallUpdateTeleport, kUpdateTeleport, reinterpret_cast<void*>(&UpdateTeleportHook),
                      reinterpret_cast<void**>(&g_origUpdate))) {
        LOG("teleport: not installed");
        return;
    }
    int air = 0;
    for (uintptr_t site : kCallsUpdateAirPhysics) {
        void* orig = nullptr;
        if (RedirectCall(site, kUpdateAirPhysics, reinterpret_cast<void*>(&UpdateAirPhysicsHook), &orig)) {
            g_origAir = reinterpret_cast<PFN_UpdateAirPhysics>(orig);
            ++air;
        }
    }
    void* orig = nullptr;
    const bool ft = RedirectCall(kCallFastTravelStart, kFastTravelStart, reinterpret_cast<void*>(&FastTravelStartHook), &orig);
    if (ft) g_origFastTravel = reinterpret_cast<PFN_FastTravelStart>(orig);
    const bool rom = RedirectCall(kCallFastTravelRom, kFastTravelRom, reinterpret_cast<void*>(&FastTravelRomHook), &orig);
    if (rom) g_origFastTravelRom = reinterpret_cast<PFN_FastTravelRom>(orig);
    if (!ft || !rom) LOG("teleport: fast-travel hooks not installed (settlement %d, restart point %d)", ft, rom);
    // Creating (not waiting on) a thread is fine under the loader lock.
    if (HANDLE t = CreateThread(nullptr, 0, HotkeyThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("teleport: installed (%d of 3 air-physics calls hooked for gravity)", air);
}

}  // namespace jc3mod::features::teleport
