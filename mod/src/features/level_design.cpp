// Feature "level_design" (LD-a): level design mode for the map editor. Contract docs/work-plans/level-design-mode.md §3, engine
// switches and addresses docs/research/LD_level_design.md (LD-R; offline research, in-game checks are its GAME REQUESTs).
//
// One owner-controlled mode (`ld on` ... `ld off`) with seven capabilities, 1 = the game's own behaviour allowed, 0 = restricted:
//   physics  0: the engine's own physics pause, CPhysicsSystem::m_Pause = 1 every frame (the Havok step held: no collisions, constraint
//               breaks or collision damage, so a gizmo move cannot destroy a chaos object, #8; streaming, body adds and removes go on);
//               undo = nothing (the game writes its own pause state every frame). Also holds vehicles, debris and Rico's body.
//   hud      0: fkeys' HUD option hook returns HUD_ALL_DISABLED (HudHidden()); undo = the getter returns false.
//   spawns   0: SBudgetRecord::m_Active = 0 for 7 pools + CSpawnSystem::Despawn(pool) (npc_spawn's StartUpdate hook); undo = the saved bytes.
//   trains   0: the same for the `trains` pool.
//   time     0: world_time holds the current hour; undo = `time run` (or the hold the user had before).
//   weather  0: `weather clear` (held); undo = `weather game` (or the forced weather the user had before).
//   flycam   1: the editor camera. ply.input.disable (the game's keys/buttons do nothing), ability.force.disable per ability,
//               ply.pause (state machines off, ghost, invisible), collision layer 1 (EPFX_LAYER_NO_COLLISION) and gravity 0 each
//               frame, Rico moved with CCharacter::InitTransform to ~4 m behind / 2 m below the camera whenever he is over 1 m
//               away. The camera is written through camera.cpp's provider hook (T0 = T1, no smoothing); input = GetAsyncKeyState
//               + our own non-exclusive DirectInput mouse, only while the game window has the focus.
//               Undo (flycam 0 / ld off): Rico is held paused above the camera's X/Z until the terrain ray reports the ground
//               (twice), placed 1 m above it, then ability.force.disable.clear (only ours), ply.input.enable, ply.unpause, gravity
//               back to the game's, invisible / god back to what they were.
// Input scheme (docs/work-plans/ingame-gizmos.md §2.3): Shift = boost ([level_design] boost), Alt = slow, Ctrl+Alt (together) toggles
// fly / mouse mode. C flies down; Ctrl never moves the camera, it is for the shortcuts (Ctrl+Z / Y / D / C / V) and as a step modifier.
// Mouse mode shows the cursor (the engine's own cursor switch), freezes the look, and
// hands the mouse and the keys 1 2 3 Tab Q Del Ctrl+Z Ctrl+Y Esc to ld_select.cpp (selection, picking, events). Back to fly mode on
// LD off / a menu / losing the focus.
// Game-thread work runs from existing hooks (OnPreSim in world_time's CWorldTime::Update call, OnSpawnUpdate in npc_spawn's
// StartUpdate call, OnPostSim in teleport's UpdateTeleport call) because a call site can only be redirected once.
// Ownership: editor_link tells us when the session that sent `ld on` goes away (OwnerLost = ld off).
#define DIRECTINPUT_VERSION 0x0800
#include "features/level_design.h"

#include <Windows.h>
#include <dinput.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <mutex>

#include "code_patch.h"
#include "config.h"
#include "features/camera.h"
#include "features/coords.h"
#include "features/editor_ops.h"
#include "features/ld_input_math.h"
#include "features/ld_select.h"
#include "features/place_tool.h"
#include "features/sculpt3d_tool.h"
#include "features/level_design_math.h"
#include "features/spawn_math.h"
#include "features/teleport.h"
#include "features/toggles.h"
#include "features/world_time.h"
#include "log.h"

extern "C" HRESULT WINAPI Proxy_DirectInput8Create(HINSTANCE inst, DWORD version, const GUID& riid, void** out, void* outer);

namespace jc3mod::features::level_design {
namespace {

constexpr uintptr_t kFireEvent = 0x1400719d0;                // void (const char* name, void* payload); game thread only
constexpr uintptr_t kGetLocalPlayerCharacter = 0x1407d5b00;  // CCharacter* ()
constexpr uintptr_t kGetAbilitiesHandler = 0x140cdf9e0;      // CAbilitiesHandler* () = CPlayer + 0x178 (local player)
constexpr uintptr_t kAbilityEntry = 0x140c74c00;             // char* (handler + 0x18, u32* hash): {char unlocked; int force @ +4}
constexpr uintptr_t kSpawnSystemPtr = 0x142f18998;           // CSpawnSystem*
constexpr uintptr_t kDespawnPool = 0x140f004b0;              // int (CSpawnSystem*, const char* pool, bool force)
constexpr uintptr_t kGetVehicle = 0x1407d5d90;               // boost::shared_ptr<CVehicle> CCharacter::GetVehicle() const
// bool CCharacter::IsUsingParachute / IsUsingWingsuit / IsInAttachedToParachute() const (final PDB; state bits SB_IS_PARACHUTING,
// SB_IS_WINGSUIT, SB_IN_ATTACHED_TO_PARACHUTE). The flycam pauses Rico where he is: a deployed parachute or wingsuit would stay
// open in the air (its model is an attachment, not hidden by `invisible`), so he is reset to neutral first, like in a vehicle.
constexpr uintptr_t kIsUsingParachute = 0x14075f550, kIsUsingWingsuit = 0x14075f630, kIsInAttachedToParachute = 0x14075f7c0;
constexpr uintptr_t kInputDeviceManager = 0x142e2b6f8;       // CInputDeviceManager*; HWND at +0x68
constexpr uintptr_t kUIManager = 0x142e2b700;                // CUIManager*
// bool CUIManager::AnyActiveUITakesInput(): an active UI (state 2) of input priority >= 100 in the static UI list (0x140f1b900):
// the PDA / comm link, the pause menu, ... (LD-fix: the fly camera stands down while one is up).
constexpr uintptr_t kAnyActiveUITakesInput = 0x140f1ba10;
constexpr uintptr_t kGetWaterLevel = 0x140368c40;  // float NWater::GetWaterLevel(const CVector3f&): water box level, else 1024
constexpr float kSeaLevel = 1024.0f;
// physics 0 = the engine's own physics pause (final PDB; Ghidra build/rl6/dj/upd.c, run.c, commit.c). CPhysicsSystem::Update
// (0x1402d1b40, from CGameState::UpdatePhysics once per frame) first fires m_PreUpdateSignal (CLandscapeManager::UpdatePhysics: the
// terrain and tree physics-patch messages that create / destroy their static bodies), then steps the Havok world only while
// CPhysicsSystem::m_Pause (+0x1381fb) is 0. With m_Pause 1 it runs UpdateWithoutSimulation (0x1402865e0) instead: freeDestroyedObjects,
// hknpWorld::commitAddBodies (the bodies created ADD_BODY_IN_NEXT_STEP enter the world now), ValidateConstraints (disables the
// constraints of removed bodies, applies no force), the destruction world's body arrays; nothing moves, collides or breaks (#8).
// CGameStateRun::Update (0x1409f0ee0) writes m_Pause from SGameObjectUpdateContext::m_Paused (the game's own pause) at its top, before
// CWorldTime::Update (our OnPreSim) and CGameState::UpdatePhysics, so LD sets it in OnPreSim every frame; undo = nothing.
// Until 2026-11-08 LD zeroed CGameState::m_UpdatePhysics (0x142d6f8a0, a developer switch), which skips CPhysicsSystem::Update whole:
// a restreamed cell's physics patches never finished (F3, rl-r2a-dll.md §9.7-9.8), and once LD polled the landscape's messages itself the
// cell's old terrain bodies were destroyed at once while the new ones (PhysicsPatchMessageHandler 0x14037a1c0: createStaticBody mode 2,
// ADD_BODY_IN_NEXT_STEP; live_terrain's collision recreate too) waited for a step that never came: no terrain collision there, and a
// road handle's terrain ray went through the cell to the sea floor beyond (drag jump, rl6-handles.md §14).
constexpr uintptr_t kPhysicsSystem = 0x142edc120;  // CPhysicsSystem*
constexpr size_t kPhysPause = 0x1381fb;           // bool CPhysicsSystem::m_Pause
// CRenderBlockVegUpdate (vtable 0x14235afa8) slot 30 = 0x14037a900: the per-frame draw of render pass 0x13 that copies every queued
// vegetation patch's instance list into the type's staging buffer (type 0x142ef5268 +0x270, capacity +0x278 entries of 8 B,
// 0xF000 in-game) with no bound check. LD-fix crash 2026-10-23 (dump 13500): 103 queued patches, > 61440 instances -> write AV.
constexpr uintptr_t kVegUpdateDrawSlot = 0x14235b098, kVegUpdateDraw = 0x14037a900, kVegUpdateType = 0x142ef5268;
constexpr size_t kCtxPassId = 0x438, kCtxBufferIndex = 0x448, kVegTypeSystem = 0x250, kVegTypeCapacity = 0x278;
constexpr int kPassVegUpdate = 0x13;
constexpr size_t kPlayerFromHandler = 0x178;                 // CAbilitiesHandler = CPlayer + 0x178
constexpr size_t kPlayerEnabledInput = 0x139d;               // CPlayer::m_EnabledInput
constexpr size_t kCharPaused = 0x2788;                       // CCharacter::m_Paused (bit 0)
constexpr size_t kCharPfx = 0x2050;                          // CPfxCharacterInstance*
constexpr size_t kBudgetBegin = 0x30, kBudgetEnd = 0x38, kBudgetStride = 0x138;  // CSpawnSystem::m_Budget (SBudgetRecord)
constexpr size_t kBudgetId = 0x0, kBudgetActive = 0x4;
constexpr size_t kPfxSlotInWorld = 0x48, kPfxSlotGetFilter = 0xf8, kPfxSlotSetLayer = 0x108;
constexpr size_t kCharVtSlotInitTransform = 0x90;            // vtable of the object at ch + 8
constexpr uint32_t kLayerNoCollision = 1;

constexpr float kFollowBehind = 4.0f, kFollowBelow = 2.0f, kFollowSlack = 1.0f;
constexpr float kLandAbove = 1.0f, kLandHoldAboveGround = 3.0f;
constexpr ULONGLONG kLandTimeoutMs = 40000, kVehicleExitMs = 2000;

// kExitVehicle: Rico is reset to neutral (an instant teleport where he is) before the fly camera takes him: out of a vehicle, a
// parachute or the wingsuit.
enum Phase { kIdle = 0, kExitVehicle, kFlying, kLanding };
const char* const kPhaseNames[] = {"idle", "exit_vehicle", "flying", "landing"};

// --- requested state (any thread, under g_m) ---------------------------------------------------------------------

std::mutex g_m;
bool g_caps[ld::kCapCount];  // stored values (also while off)
float g_speed = 40.0f;
struct Marker3 {
    bool valid = false;
    float pos[3] = {};
    float radius = ld::kDefaultMarkerRadius;
} g_marker;
SRWLOCK g_markerLock = SRWLOCK_INIT;

// Mirrors for the game / render threads.
std::atomic<bool> g_on{false}, g_hudHidden{false};
std::atomic<bool> g_capAtomic[ld::kCapCount];
std::atomic<float> g_speedAtomic{40.0f};
std::atomic<int> g_phase{kIdle};

// The fly camera pose. Written by the fly provider (camera hook) and `cam goto`; read by post-sim.
SRWLOCK g_poseLock = SRWLOCK_INIT;
camera_math::Pose g_pose;
bool g_poseValid = false, g_poseFromGoto = false;

void Recompute() {  // g_m held
    const bool on = g_on;
    for (int i = 0; i < ld::kCapCount; ++i) g_capAtomic[i] = g_caps[i];
    g_hudHidden = on && !g_caps[ld::kHud];
    g_speedAtomic = g_speed;
}

bool Wants(int cap_restricted_when_zero) {  // on && cap == 0
    return g_on.load() && !g_capAtomic[cap_restricted_when_zero].load();
}
bool WantFly() { return g_on.load() && g_capAtomic[ld::kFlycam].load(); }

std::string Esc(const std::string& s) {
    std::string o;
    for (char c : s) {
        if (c == '"' || c == '\\') o += '\\';
        if (static_cast<unsigned char>(c) >= 0x20) o += c;
    }
    return o;
}
std::string Error(const std::string& m) { return "{\"ok\":false,\"error\":\"" + Esc(m) + "\"}"; }

// --- game helpers (game thread; SEH-only functions have no C++ objects with destructors) ----------------------------

using PFN_FireEvent = void (*)(const char*, void*);

bool Fire(const char* name, const char* payload = nullptr) {
    __try {
        reinterpret_cast<PFN_FireEvent>(ExeAddress(kFireEvent))(name, const_cast<char*>(payload));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        LOG("level_design: event %s faulted", name);
        return false;
    }
    return true;
}

uint8_t* LocalCharacter() {
    __try {
        return reinterpret_cast<uint8_t* (*)()>(ExeAddress(kGetLocalPlayerCharacter))();
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

uint8_t* AbilitiesHandler() {
    __try {
        return reinterpret_cast<uint8_t* (*)()>(ExeAddress(kGetAbilitiesHandler))();
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

// m_EnabledInput of the local CPlayer and the character's m_Paused bit.
bool ReadPlayerFlags(bool* input_enabled, bool* paused) {
    __try {
        uint8_t* h = AbilitiesHandler();
        uint8_t* ch = LocalCharacter();
        if (!h || !ch) return false;
        *input_enabled = (h - kPlayerFromHandler)[kPlayerEnabledInput] != 0;
        *paused = (*reinterpret_cast<uint32_t*>(ch + kCharPaused) & 1) != 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

struct Ability {
    const char* name;
    uint32_t hash;
    bool ours;
};
Ability g_abilities[] = {
    {"ability_grappling_hook", 0xCB836D80, false}, {"ability_parachute", 0xCEEFA27A, false},
    {"ability_wingsuit", 0xE060F641, false},       {"ability_planted_explosives", 0x4E08E5B4, false},
    {"ability_grenades", 0x9DA7AB4C, false},       {"ability_retract_tether", 0x9AB0514E, false},
    {"ability_dual_tether", 0xD19F40E8, false},    {"ability_parachute_slingshot", 0x4B01336E, false},
};

// The force state of an ability (0 none, 1 force enable, 2 force disable), -1 when it cannot be read.
int AbilityForce(uint32_t hash) {
    __try {
        uint8_t* h = AbilitiesHandler();
        if (!h) return -1;
        uint32_t key = hash;
        const uint8_t* e = reinterpret_cast<const uint8_t* (*)(void*, uint32_t*)>(ExeAddress(kAbilityEntry))(h + 0x18, &key);
        return e ? *reinterpret_cast<const int*>(e + 4) : -1;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return -1;
    }
}

bool InVehicle(const uint8_t* ch) {
    bool in = false;
    __try {
        uintptr_t sp[2] = {0, 0};  // boost::shared_ptr<CVehicle> {px, pn}; the hidden return pointer is the second argument
        reinterpret_cast<void* (*)(const void*, void*)>(ExeAddress(kGetVehicle))(ch, sp);
        in = sp[0] != 0;
        if (sp[1]) {  // release the reference GetVehicle took (boost sp_counted_base: use +8, weak +0xc, dispose vt+8, destroy vt+0x10)
            auto pn = reinterpret_cast<uint8_t*>(sp[1]);
            auto vt = *reinterpret_cast<void (***)(void*)>(pn);
            if (InterlockedDecrement(reinterpret_cast<volatile LONG*>(pn + 8)) == 0) {
                vt[1](pn);
                if (InterlockedDecrement(reinterpret_cast<volatile LONG*>(pn + 0xc)) == 0) vt[2](pn);
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return in;
}

// Rico's vehicle / air gear (bits): what the flycam resets him out of before it pauses him.
enum Gear : int { kGearVehicle = 1, kGearParachute = 2, kGearWingsuit = 4, kGearHungParachute = 8 };

int AirGear(const uint8_t* ch) {
    int g = 0;
    __try {
        using Pred = bool (*)(const void*);
        if (reinterpret_cast<Pred>(ExeAddress(kIsUsingParachute))(ch)) g |= kGearParachute;
        if (reinterpret_cast<Pred>(ExeAddress(kIsUsingWingsuit))(ch)) g |= kGearWingsuit;
        if (reinterpret_cast<Pred>(ExeAddress(kIsInAttachedToParachute))(ch)) g |= kGearHungParachute;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return 0;
    }
    return g;
}

int Gear(const uint8_t* ch) { return (InVehicle(ch) ? kGearVehicle : 0) | AirGear(ch); }

std::string GearNames(int g) {
    std::string s;
    const char* const names[] = {"vehicle", "parachute", "wingsuit", "hung_parachute"};
    for (int i = 0; i < 4; ++i) {
        if (g & (1 << i)) s += std::string(s.empty() ? "" : "+") + names[i];
    }
    return s;
}

// Collision layer 1 for the player's physics body. False when it could not be read (no body in the world).
bool EnsureNoCollision(uint8_t* ch) {
    __try {
        void* pfx = *reinterpret_cast<void**>(ch + kCharPfx);
        if (!pfx) return false;
        void** vt = *reinterpret_cast<void***>(pfx);
        if (!reinterpret_cast<bool (*)(void*)>(vt[kPfxSlotInWorld / 8])(pfx)) return false;
        const uint32_t f = reinterpret_cast<uint32_t (*)(void*)>(vt[kPfxSlotGetFilter / 8])(pfx);
        if ((f & 0x1f) != kLayerNoCollision) {
            reinterpret_cast<void (*)(void*, uint32_t, uint32_t)>(vt[kPfxSlotSetLayer / 8])(pfx, kLayerNoCollision, f >> 16);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

// CCharacter::InitTransform (vtable +0x90 of the object at ch + 8): the transform setter TeleportPlayerInstant uses.
bool PlaceRico(uint8_t* ch, float x, float y, float z, float heading) {
    alignas(16) float m[16];
    spawn_math::HeadingMatrix(x, y, z, heading + 180.0f, m);  // the character faces -Z of his matrix (teleport.cpp Matrix)
    __try {
        void** vt = *reinterpret_cast<void***>(ch + 8);
        reinterpret_cast<void (*)(void*, const float*)>(vt[kCharVtSlotInitTransform / 8])(ch + 8, m);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

// --- fly camera input --------------------------------------------------------------------------------------------

const GUID kIidDirectInput8W = {0xBF798031, 0x483A, 0x4DA2, {0xAA, 0x99, 0x5D, 0x64, 0xED, 0x36, 0x97, 0x00}};
const GUID kGuidSysMouse = {0x6F1D2B60, 0xD5A0, 0x11CF, {0xBF, 0xC7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00}};
const GUID kGuidXAxis = {0xA36D02E0, 0xC9F3, 0x11CF, {0xBF, 0xC7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00}};
const GUID kGuidYAxis = {0xA36D02E1, 0xC9F3, 0x11CF, {0xBF, 0xC7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00}};
const GUID kGuidZAxis = {0xA36D02E2, 0xC9F3, 0x11CF, {0xBF, 0xC7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00}};

constexpr DWORD kOptional = 0x80000000;  // DIDFT_OPTIONAL (only in the dinput8.lib-era headers)

// Our own non-exclusive, foreground DirectInput mouse (the game's is non-exclusive background, so both coexist). Created lazily on
// the first fly frame, never in DllMain. Raw relative deltas: independent of the game's cursor clip.
struct Mouse {
    IDirectInput8W* di = nullptr;
    IDirectInputDevice8W* dev = nullptr;
    bool tried = false, acquired = false, skip_next = false;
};
Mouse g_mouse;

// S3D-P: the game reads its keyboard through DirectInput (Input::CKeyboard::KeyBuffer), so an Esc the placer uses (closing its panel, ending placing or
// a carry) would open the game's pause menu as well. All IDirectInputDevice8 objects of dinput8.dll share one vtable: GetDeviceState (slot 9) is wrapped
// once; a 256-byte state (a keyboard) loses its Esc while the placer wants it, and until the key is let go (the key is still down on the frame after it ended placing).
using PfnGetDeviceState = HRESULT(STDMETHODCALLTYPE*)(void*, DWORD, LPVOID);
PfnGetDeviceState g_realGetState = nullptr;
std::atomic<int> g_keyStates{0}, g_escHidden{0};

HRESULT STDMETHODCALLTYPE HookGetDeviceState(void* self, DWORD cb, LPVOID data) {
    const HRESULT hr = g_realGetState(self, cb, data);
    if (SUCCEEDED(hr) && cb == 256 && data) {
        static bool latch = false;
        uint8_t* k = static_cast<uint8_t*>(data);
        if (g_keyStates.fetch_add(1) == 0) LOG("level_design: first 256-byte DirectInput state (a keyboard) seen by the Esc filter");
        if (place_tool::WantsEscape() && (k[0x01] & 0x80)) latch = true;
        if (latch) {
            if (k[0x01] & 0x80) {
                k[0x01] = 0;
                g_escHidden.fetch_add(1);
            } else {
                latch = false;
            }
        }
    }
    return hr;
}

void InstallKeyFilter() {
    static bool done = false;
    if (done) return;
    done = true;
    // the game uses the ANSI interface (Input::CInputDevice::Device is an IDirectInputDevice8A*): its vtable is the one to wrap
    static const GUID kIidDirectInput8A = {0xBF798030, 0x483A, 0x4DA2, {0xAA, 0x99, 0x5D, 0x64, 0xED, 0x36, 0x97, 0x00}};
    static const GUID kGuidSysKeyboard = {0x6F1D2B61, 0xD5A0, 0x11CF, {0xBF, 0xC7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00}};
    IDirectInput8A* di = nullptr;
    IDirectInputDevice8A* dev = nullptr;
    if (FAILED(Proxy_DirectInput8Create(GetModuleHandleW(nullptr), DIRECTINPUT_VERSION, kIidDirectInput8A, reinterpret_cast<void**>(&di), nullptr)) || !di ||
        FAILED(di->CreateDevice(kGuidSysKeyboard, &dev, nullptr)) || !dev) {
        LOG("level_design: keyboard Esc filter NOT installed (no ANSI DirectInput device): Esc also opens the pause menu");
        if (di) di->Release();
        return;
    }
    void** vt = *reinterpret_cast<void***>(dev);
    DWORD old = 0;
    if (!VirtualProtect(&vt[9], sizeof(void*), PAGE_READWRITE, &old)) {
        LOG("level_design: keyboard Esc filter NOT installed (VirtualProtect %lu): Esc also opens the pause menu", GetLastError());
        return;
    }
    g_realGetState = reinterpret_cast<PfnGetDeviceState>(vt[9]);
    vt[9] = reinterpret_cast<void*>(&HookGetDeviceState);
    VirtualProtect(&vt[9], sizeof(void*), old, &old);
    dev->Release();
    di->Release();
    LOG("level_design: DirectInput GetDeviceState wrapped (the placer's Esc is hidden from the game's keyboard state)");
}

bool CreateMouse(HWND hwnd) {
    g_mouse.tried = true;
    HRESULT hr = Proxy_DirectInput8Create(GetModuleHandleW(nullptr), DIRECTINPUT_VERSION, kIidDirectInput8W,
                                          reinterpret_cast<void**>(&g_mouse.di), nullptr);
    if (FAILED(hr) || !g_mouse.di) {
        LOG("level_design: DirectInput8Create failed (0x%08lx); no mouse look", static_cast<unsigned long>(hr));
        return false;
    }
    hr = g_mouse.di->CreateDevice(kGuidSysMouse, &g_mouse.dev, nullptr);
    if (FAILED(hr)) {
        LOG("level_design: CreateDevice(SysMouse) failed (0x%08lx)", static_cast<unsigned long>(hr));
        return false;
    }
    // c_dfDIMouse by hand (dinput8.lib would import from the very DLL we are): axes X, Y, Z (optional) + 4 buttons, DIMOUSESTATE.
    static DIOBJECTDATAFORMAT objs[7] = {
        {&kGuidXAxis, 0, DIDFT_ANYINSTANCE | DIDFT_AXIS | kOptional, 0},
        {&kGuidYAxis, 4, DIDFT_ANYINSTANCE | DIDFT_AXIS | kOptional, 0},
        {&kGuidZAxis, 8, DIDFT_ANYINSTANCE | DIDFT_AXIS | kOptional, 0},
        {nullptr, 12, DIDFT_ANYINSTANCE | DIDFT_BUTTON | kOptional, 0},
        {nullptr, 13, DIDFT_ANYINSTANCE | DIDFT_BUTTON | kOptional, 0},
        {nullptr, 14, DIDFT_ANYINSTANCE | DIDFT_BUTTON | kOptional, 0},
        {nullptr, 15, DIDFT_ANYINSTANCE | DIDFT_BUTTON | kOptional, 0},
    };
    static DIDATAFORMAT fmt = {sizeof(DIDATAFORMAT), sizeof(DIOBJECTDATAFORMAT), DIDF_RELAXIS, sizeof(DIMOUSESTATE), 7, objs};
    hr = g_mouse.dev->SetDataFormat(&fmt);
    if (SUCCEEDED(hr)) hr = g_mouse.dev->SetCooperativeLevel(hwnd, DISCL_NONEXCLUSIVE | DISCL_FOREGROUND);
    if (FAILED(hr)) {
        LOG("level_design: mouse SetDataFormat / SetCooperativeLevel failed (0x%08lx)", static_cast<unsigned long>(hr));
        g_mouse.dev->Release();
        g_mouse.dev = nullptr;
        return false;
    }
    LOG("level_design: own DirectInput mouse created (non-exclusive, foreground)");
    InstallKeyFilter();
    return true;
}

HWND GameWindow() {
    HWND w = nullptr;
    __try {
        const uint8_t* m = *reinterpret_cast<const uint8_t* const*>(ExeAddress(kInputDeviceManager));
        if (m) w = *reinterpret_cast<HWND const*>(m + 0x68);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        w = nullptr;
    }
    return w;
}

bool GameHasFocus(HWND game) {
    HWND fg = GetForegroundWindow();
    if (!fg) return false;
    if (game && IsWindow(game)) return fg == game;
    DWORD pid = 0;
    GetWindowThreadProcessId(fg, &pid);
    return pid == GetCurrentProcessId();
}

// Mouse counts since the last call; zeros while the game is not in the foreground (and one discarded sample after regaining it).
void ReadMouse(HWND game, bool focus, float* dx, float* dy, float* wheel, bool btn[2]) {
    *dx = *dy = *wheel = 0;
    btn[0] = btn[1] = false;
    if (!focus) {
        g_mouse.acquired = false;
        g_mouse.skip_next = true;
        return;
    }
    if (!g_mouse.tried && !CreateMouse(game ? game : GetForegroundWindow())) return;
    if (!g_mouse.dev) return;
    if (!g_mouse.acquired) {
        if (SUCCEEDED(g_mouse.dev->Acquire())) {
            g_mouse.acquired = true;
            g_mouse.skip_next = true;
        }
        return;
    }
    DIMOUSESTATE s{};
    const HRESULT hr = g_mouse.dev->GetDeviceState(sizeof s, &s);
    if (hr == DIERR_INPUTLOST || hr == DIERR_NOTACQUIRED) {
        g_mouse.acquired = false;
        return;
    }
    if (FAILED(hr)) return;
    if (g_mouse.skip_next) {
        g_mouse.skip_next = false;
        return;
    }
    *dx = static_cast<float>(s.lX);
    *dy = static_cast<float>(s.lY);
    *wheel = static_cast<float>(s.lZ) / 120.0f;  // WHEEL_DELTA per notch
    btn[0] = (s.rgbButtons[0] & 0x80) != 0;
    btn[1] = (s.rgbButtons[1] & 0x80) != 0;
}

bool Key(int vk) { return (GetAsyncKeyState(vk) & 0x8000) != 0; }
// Modifiers: the generic VK or either side (injected input may set only one of them).
bool CtrlDown() { return Key(VK_CONTROL) || Key(VK_LCONTROL) || Key(VK_RCONTROL); }
bool ShiftDown() { return Key(VK_SHIFT) || Key(VK_LSHIFT) || Key(VK_RSHIFT); }

bool UiTakesInput() {
    __try {
        return reinterpret_cast<bool (*)(void*)>(ExeAddress(kAnyActiveUITakesInput))(
            *reinterpret_cast<void**>(ExeAddress(kUIManager)));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

std::atomic<bool> g_uiSuspended{false};

ld::Chord g_chord;    // FlyProvider only
bool g_prevL = false, g_prevR = false;

// D2: the action keys' down edges come from the game window's key messages (ld_input_math.h, EdgeQueue). A WH_GETMESSAGE hook on the
// window's thread, set by FlyProvider (the window is known there) and removed by `ld off`. The DLL is never unloaded before the process
// ends (DllMain handles attach only), and the system removes a thread hook with its thread.
std::mutex g_edgeM;
ld::EdgeQueue g_edges;       // g_edgeM
HHOOK g_keyHook = nullptr;   // g_edgeM
DWORD g_keyHookThread = 0;   // g_edgeM: the thread the hook was asked for (also after a failure: no retry every frame)

LRESULT CALLBACK KeyMsgHook(int code, WPARAM wp, LPARAM lp) {
    if (code == HC_ACTION && wp == PM_REMOVE) {  // (PM_NOREMOVE peeks see the same message again later)
        const MSG* m = reinterpret_cast<const MSG*>(lp);
        if (m && ld::DownEdge(m->message, static_cast<uint64_t>(m->lParam))) {
            // GetKeyState: the modifiers as of this message (the thread's key state follows the messages it has read)
            const ld::KeyEdge e{static_cast<int>(m->wParam), GetKeyState(VK_CONTROL) < 0, GetKeyState(VK_SHIFT) < 0, GetKeyState(VK_MENU) < 0};
            std::lock_guard<std::mutex> l(g_edgeM);
            g_edges.Push(e);
        }
    }
    return CallNextHookEx(nullptr, code, wp, lp);
}

void KeyHookOn(HWND game) {
    const DWORD t = game ? GetWindowThreadProcessId(game, nullptr) : 0;
    std::lock_guard<std::mutex> l(g_edgeM);
    if (!t || !g_on.load() || g_keyHookThread == t) return;  // (g_on under the lock: `ld off` clears it before KeyHookOff)
    if (g_keyHook) UnhookWindowsHookEx(g_keyHook);
    g_keyHook = SetWindowsHookExW(WH_GETMESSAGE, &KeyMsgHook, nullptr, t);
    g_keyHookThread = t;
    if (g_keyHook) {
        LOG("level_design: shortcut keys from the game window's messages (thread %lu)", t);
    } else {
        LOG("level_design: shortcut key hook FAILED on thread %lu (error %lu): Del / Ctrl shortcuts do nothing", t, GetLastError());
    }
}

void KeyHookOff() {
    std::lock_guard<std::mutex> l(g_edgeM);
    if (g_keyHook) UnhookWindowsHookEx(g_keyHook);
    g_keyHook = nullptr, g_keyHookThread = 0;
    ld::KeyEdge drop[ld::EdgeQueue::kMax];
    g_edges.Take(drop);
}

int TakeEdges(bool flying, ld::KeyEdge out[ld::EdgeQueue::kMax]) {
    std::lock_guard<std::mutex> l(g_edgeM);
    return ld::FrameEdges(g_edges, flying, out);
}
bool g_prevArrow[4] = {};          // Up, Down, Left, Right
ULONGLONG g_arrowNext[4] = {};     // key repeat: when the held arrow fires next

// One arrow-key nudge (ingame-gizmos.md §8.1): Up / Down along the world axis closest to the camera's forward, Left / Right along the
// other one (the sign follows the camera's right); Alt makes Up / Down move along Y. Step: 0.1 m, Shift 1, Ctrl 0.01, Ctrl+Shift 10.
void FireNudge(int arrow, float yaw_deg, bool ctrl, bool shift, bool alt) {
    const auto& c = config::Get().level_design;
    const float step = ld::NudgeStep(c.nudge, ctrl, shift);
    float d[3];
    ld::NudgeDelta(arrow, yaw_deg, step, alt, d);
    static int logged = 0;
    if (logged++ < 40) {
        LOG("level_design: nudge arrow %d: step %.3f m (ctrl %d shift %d alt %d; ini steps %.2f %.2f %.2f %.2f) -> (%.2f %.2f %.2f)", arrow, step, ctrl, shift, alt,
            c.nudge[0], c.nudge[1], c.nudge[2], c.nudge[3], d[0], d[1], d[2]);
    }
    ld_select::Nudge(d[0], d[1], d[2]);
}
int g_discardMouse = 0;      // frames of mouse deltas / wheel to throw away after a mode change
std::atomic<float> g_renderUpY{1.0f};  // up.y of the camera matrix that was last RENDERED (< 0 = the picture is upside down)

// Cursor (GZ research item 2): the game's own switch, CGraphicsEngine::SetCursor(engine, index) 0x1400a1ab0 (engine = [0x142e2b6f0],
// current index at +0x128; -1 = hidden + clipped, 0 = IDC_ARROW, free). It only posts WM_SETCURSOR, so any thread works. No
// ShowCursor / ClipCursor of ours: the game's UpdateCursor would undo them. Mouse mode keeps index 0 while no game UI is up; leaving
// restores the saved index (nothing when a menu took over: the overlay owns the cursor then and hides it on close).
constexpr uintptr_t kGraphicsEnginePtr = 0x142e2b6f0, kEngineSetCursor = 0x1400a1ab0;
constexpr size_t kEngineCursorIndex = 0x128;

bool EngineCursor(int* index, uint8_t** engine) {
    __try {
        *engine = *reinterpret_cast<uint8_t**>(ExeAddress(kGraphicsEnginePtr));
        if (!*engine) return false;
        *index = *reinterpret_cast<int*>(*engine + kEngineCursorIndex);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

void SetEngineCursor(uint8_t* engine, int index) {
    __try {
        reinterpret_cast<void (*)(void*, int)>(ExeAddress(kEngineSetCursor))(engine, index);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

void UpdateCursor() {
    static bool applied = false;
    static int saved = -1;
    uint8_t* engine;
    int index;
    if (!EngineCursor(&index, &engine)) return;
    const bool ui = UiTakesInput();
    if (ld_select::MouseMode() && !ui) {
        if (!applied) {
            applied = true;
            saved = index;
            LOG("level_design: mouse mode: engine cursor index %d -> 0 (arrow, unclipped); thread %lu", index, GetCurrentThreadId());
        }
        if (index != 0) SetEngineCursor(engine, 0);
    } else if (applied) {
        applied = false;
        if (!ui) {
            SetEngineCursor(engine, saved);
            LOG("level_design: mouse mode off: engine cursor index back to %d", saved);
        } else {
            LOG("level_design: mouse mode off while a game menu is up: cursor left to the menu");
        }
    }
}

// Zoom (FlyProvider, under g_poseLock): the target / shown vertical FOV in degrees; 0 = untouched (the game's FOV). g_baseFov =
// the game's FOV read while no zoom is active (look sensitivity reference). Reset by BeginFly / BeginLanding.
float g_zoomTarget = 0, g_zoomCur = 0, g_baseFov = 0;
std::atomic<float> g_fovShown{0};     // status: the FOV in use (zoomed, else the game's last read), degrees
std::atomic<float> g_waterCache{0};   // water level under the camera, refreshed by post-sim on the game thread (0 = unknown)
std::atomic<bool> g_gotoFloor{false};  // after a `cam goto` the camera keeps above the water at its X/Z, until the user flies it by hand (free flight may dive).
                                       // Not once only: after a far jump the lake's water box streams in a moment later.

// camera.cpp calls this once per rendered frame (UpdateRender hook), out = nullptr while a `cam` override or the matrix provider has
// the camera.
bool FlyProvider(float dt, camera_math::Pose* out) {
    ld::KeyEdge edges[ld::EdgeQueue::kMax];
    const bool flying = out && g_phase.load() == kFlying;
    const int n_edges = TakeEdges(flying, edges);  // every frame: an edge this frame does not use is dropped (no key acts later)
    if (!flying) return false;
    // A UI that takes input (PDA map, pause menu) owns the screen and the keys: no fly input and no camera write until it closes
    // (WASD / mouse would fly the camera under the map, and the PDA crash of 2026-10-23 happened with the fly camera writing).
    if (UiTakesInput()) {
        if (!g_uiSuspended.exchange(true)) LOG("level_design: a menu / the PDA is up: fly camera paused");
        g_mouse.skip_next = true;  // drop the mouse movement made in the menu
        ld_select::SetMouseMode(false);
        g_chord.Reset();
        return false;
    }
    if (g_uiSuspended.exchange(false)) LOG("level_design: menu closed: fly camera back");
    AcquireSRWLockExclusive(&g_poseLock);
    if (!g_poseValid) {
        ReleaseSRWLockExclusive(&g_poseLock);
        return false;
    }
    const HWND game = GameWindow();
    KeyHookOn(game);
    const bool focus = GameHasFocus(game);
    ld::FlyInput in;
    bool mouse_mode = ld_select::MouseMode();
    if (!focus) {
        if (mouse_mode) ld_select::SetMouseMode(false);  // focus lost: fly mode, cursor released
        mouse_mode = false;
        g_chord.Reset();
    }
    ld::Keys keys;
    if (focus) {
        const bool ctrl = CtrlDown();
        if (ld_select::TakeInputToggle()) {  // the bar's input icon was clicked
            mouse_mode = !mouse_mode;
            ld_select::SetMouseMode(mouse_mode);
            g_discardMouse = 4;
        }
        // Chord on the LEFT Alt: AltGr (German layouts) is Ctrl + right Alt and must not toggle.
        if (g_chord.Update(ctrl, Key(VK_LMENU), GetTickCount64())) {
            mouse_mode = !mouse_mode;
            ld_select::SetMouseMode(mouse_mode);
            g_mouse.skip_next = true;
            g_discardMouse = 4;
            g_prevL = g_prevR = true;  // a click in progress is not a pick
        }
        // states only (flying, modifiers); the action keys are the message edges below
        keys.c = Key('C');
        keys.ctrl = ctrl, keys.shift = ShiftDown(), keys.alt = Key(VK_MENU);
        in.fwd = Key('W'), in.back = Key('S'), in.left = Key('A'), in.right = Key('D') && !ctrl;  // Ctrl+D duplicates the selection
        in.up = Key(VK_SPACE);
        in.down = keys.c && !ctrl;  // C flies down; Ctrl is for the shortcuts only (Ctrl+C copies)
        in.fast = keys.shift;
        in.slow = keys.alt && !g_chord.Held();
        if (place_tool::TextCaptured()) in.fwd = in.back = in.left = in.right = in.up = in.down = false;  // S3D-P: typing in the selector's search box
        {   // arrow keys: nudge the selection, with key repeat; Shift / Ctrl / Alt are step modifiers meanwhile, the camera does not move
            const bool ar[4] = {Key(VK_UP), Key(VK_DOWN), Key(VK_LEFT), Key(VK_RIGHT)};
            const ULONGLONG now = GetTickCount64();
            bool any = false;
            for (int i = 0; i < 4; ++i) {
                any |= ar[i];
                if (ar[i] && !g_prevArrow[i]) {
                    FireNudge(i, g_pose.yaw, ctrl, keys.shift, keys.alt);
                    g_arrowNext[i] = now + 350;
                } else if (ar[i] && now >= g_arrowNext[i]) {
                    FireNudge(i, g_pose.yaw, ctrl, keys.shift, keys.alt);
                    g_arrowNext[i] = now + 70;
                }
                g_prevArrow[i] = ar[i];
            }
            ld_select::SetNudgeHeld(any);
        }
        if (ld_select::ModifiersBusy()) in.fast = in.slow = false;  // Shift / Alt are step modifiers then (C is a movement key, like WASD)
        for (int i = 0; i < n_edges; ++i) {  // each key press once, also one pressed and released while no frame ran (D2)
            if (place_tool::OnKeyEdge(edges[i].vk, edges[i].ctrl, edges[i].shift, edges[i].alt)) continue;  // S3D-P: the placer's keys / search box
            if (sculpt3d_tool::OnKeyEdge(edges[i].vk, edges[i].ctrl, edges[i].shift, edges[i].alt, mouse_mode)) continue;  // S3D-G: sculpt keys (B, 1..0, F, [ ], Ctrl+Z/Y)
            const ld::Act act = ld::DecodeEdge(edges[i], mouse_mode);
            if (act == ld::Act::kNone) continue;
            float u = 0.5f, v = 0.5f;  // Ctrl+V pastes at the crosshair (fly mode) / under the cursor (mouse mode)
            POINT pt;
            RECT rc;
            if (act == ld::Act::kPaste && mouse_mode && game && GetCursorPos(&pt) && ScreenToClient(game, &pt) && GetClientRect(game, &rc) &&
                !ld::CursorUV(pt.x, pt.y, rc.right - rc.left, rc.bottom - rc.top, &u, &v)) {
                u = v = 0.5f;
            }
            ld_select::OnAction(act, u, v);
        }
    }
    float wheel = 0;
    bool btn[2] = {false, false};
    ReadMouse(game, focus, &in.dx, &in.dy, &wheel, btn);
    if (g_discardMouse > 0) {  // the frames around a mode change: no look, no zoom from whatever the mouse did meanwhile
        --g_discardMouse;
        in.dx = in.dy = wheel = 0;
    }
    sculpt3d_tool::Took s3d_took;  // S3D-G: in sculpt mode the brush takes the wheel (radius / Shift: strength) and the left button
    {
        sculpt3d_tool::Frame sf;
        POINT spt;
        RECT src;
        if (game && GetClientRect(game, &src)) sf.w = src.right - src.left, sf.h = src.bottom - src.top;
        if (mouse_mode && game && GetCursorPos(&spt) && ScreenToClient(game, &spt)) {
            float su, sv;
            sf.x = static_cast<float>(spt.x), sf.y = static_cast<float>(spt.y);
            sf.inside = ld::CursorUV(spt.x, spt.y, sf.w, sf.h, &su, &sv);
        }
        sf.mouse_mode = mouse_mode, sf.focus = focus;
        sf.lmb = btn[0], sf.lmb_pressed = btn[0] && !g_prevL, sf.lmb_released = !btn[0] && g_prevL, sf.rmb_pressed = btn[1] && !g_prevR;
        sf.ctrl = keys.ctrl, sf.shift = keys.shift, sf.alt = keys.alt, sf.wheel = wheel, sf.dt = dt;
        s3d_took = sculpt3d_tool::OnFrame(sf);
        if (s3d_took.wheel) wheel = 0;
    }
    if (mouse_mode && place_tool::OnWheel(wheel, keys.alt)) wheel = 0;  // S3D-P: turns the ghost / pages the selector instead of zooming
    if (mouse_mode) {  // look frozen; the mouse moves the cursor, the buttons pick / drag
        in.dx = in.dy = 0;
        ld_select::MouseFrame f;
        POINT pt;
        RECT rc;
        if (game && GetCursorPos(&pt) && ScreenToClient(game, &pt) && GetClientRect(game, &rc)) {
            f.w = rc.right - rc.left, f.h = rc.bottom - rc.top;
            f.x = static_cast<float>(pt.x), f.y = static_cast<float>(pt.y);
            f.inside = ld::CursorUV(pt.x, pt.y, f.w, f.h, &f.u, &f.v);
        }
        f.lmb = btn[0];
        f.lmb_pressed = btn[0] && !g_prevL, f.lmb_released = !btn[0] && g_prevL, f.rmb_pressed = btn[1] && !g_prevR;
        f.ctrl = keys.ctrl, f.shift = keys.shift, f.alt = keys.alt;
        f.dt = dt;
        if (s3d_took.mouse) f.lmb = f.lmb_pressed = f.lmb_released = f.rmb_pressed = false;  // S3D-G: the brush has the buttons
        ld_select::OnMouseFrame(f);
    }
    g_prevL = btn[0], g_prevR = btn[1];
    const auto& cfg = config::Get().level_design;
    // zoom: the game's FOV is read while no zoom is active (the camera hook runs after the game pushed its own state)
    if (g_zoomCur <= 0.0f) {
        camera_math::Pose gp;
        int mode;
        if (camera::Current(gp.pos, &gp.yaw, &gp.pitch, &gp.fov, &mode) && gp.fov > 1.0f && gp.fov < 170.0f) g_baseFov = gp.fov;
    }
    if (wheel != 0.0f && g_baseFov > 0.0f) {
        if (g_zoomCur <= 0.0f) g_zoomCur = g_zoomTarget = g_baseFov;
        g_zoomTarget = ld::ZoomTarget(g_zoomTarget, wheel);
    }
    if (g_zoomCur > 0.0f) g_zoomCur = ld::ZoomSmooth(g_zoomCur, g_zoomTarget, dt);
    const float look = g_zoomCur > 0.0f ? ld::LookScale(g_zoomCur, g_baseFov) : 1.0f;
    if (in.fwd || in.back || in.left || in.right || in.up || in.down) g_gotoFloor = false;  // flown by hand from here on: it may dive
    ld::FlyStep(&g_pose, in, g_speedAtomic.load(), dt, cfg.mouse_sensitivity * look, cfg.boost > 0.0f ? cfg.boost : 1.0f);
    g_pose.fov = g_zoomCur > 0.0f ? g_zoomCur : 0.0f;  // 0 = the game's field of view
    g_fovShown = g_zoomCur > 0.0f ? g_zoomCur : g_baseFov;
    g_poseFromGoto = false;
    // the pose the camera uses is always sane: finite, pitch within +-89, yaw in 0..360
    if (!std::isfinite(g_pose.yaw)) g_pose.yaw = 0.0f;
    g_pose.yaw = std::fmod(g_pose.yaw, 360.0f);
    if (g_pose.yaw < 0) g_pose.yaw += 360.0f;
    g_pose.pitch = std::isfinite(g_pose.pitch) ? camera_math::Clamp(g_pose.pitch, -89.0f, 89.0f) : 0.0f;
    {   // diagnostic: is the matrix that was rendered upright? (our pose always is; something else would be rolling the camera)
        camera::RenderView rv;
        if (camera::LastRenderView(&rv)) {
            g_renderUpY = rv.xf[5];
            static ULONGLONG last_log = 0;
            const ULONGLONG t = GetTickCount64();
            if (rv.xf[5] < -0.05f && t - last_log > 1000) {
                last_log = t;
                LOG("level_design: RENDERED CAMERA UPSIDE DOWN: up.y %.2f (our pose yaw %.1f pitch %.1f, mouse mode %d, zoom fov %.1f, base %.1f)",
                    rv.xf[5], g_pose.yaw, g_pose.pitch, ld_select::MouseMode() ? 1 : 0, g_zoomCur, g_baseFov);
            }
        }
    }
    *out = g_pose;
    ReleaseSRWLockExclusive(&g_poseLock);
    return true;
}

// --- pools -------------------------------------------------------------------------------------------------------

struct Pool {
    const char* name;  // Despawn(char const*) hashes it with HashString; the id is hashlittle(name)
    uint32_t id;
    int cap;           // the capability that keeps it on (spawns / trains)
};
constexpr Pool kPools[] = {
    {"civilians", 0xEFE3D972, ld::kSpawns},  {"combatants", 0x4B4BD045, ld::kSpawns}, {"vehicles", 0xBC7DCD86, ld::kSpawns},
    {"watercraft", 0x35B5E1F5, ld::kSpawns}, {"aircraft", 0x433DFAB8, ld::kSpawns},   {"animals", 0x29D87713, ld::kSpawns},
    {"encounters", 0xEAC7EFFD, ld::kSpawns}, {"trains", 0x7F869B0B, ld::kTrains},
};
constexpr int kPoolCount = sizeof kPools / sizeof kPools[0];

struct PoolState {
    bool have = false;       // saved holds the pool's m_Active from before we switched it off
    uint8_t saved = 1;
    int passes = 0;          // Despawn calls made since it went off
    uint32_t next_pass = 0;  // frame counter
};
PoolState g_pools[kPoolCount];

// SEH-only: writes m_Active per pool (off[i]: save + 0, else the saved byte back). Returns how many records it touched.
int ApplyPoolBytes(void* sys, const bool off[kPoolCount]) {
    int touched = 0;
    __try {
        auto base = static_cast<uint8_t*>(sys);
        uint8_t* b = *reinterpret_cast<uint8_t**>(base + kBudgetBegin);
        uint8_t* e = *reinterpret_cast<uint8_t**>(base + kBudgetEnd);
        if (!b || e < b || (e - b) / kBudgetStride > 64) return 0;
        for (uint8_t* r = b; r < e; r += kBudgetStride) {
            const uint32_t id = *reinterpret_cast<uint32_t*>(r + kBudgetId);
            for (int i = 0; i < kPoolCount; ++i) {
                if (kPools[i].id != id) continue;
                uint8_t& active = r[kBudgetActive];
                if (off[i]) {
                    if (!g_pools[i].have) {
                        g_pools[i].saved = active;
                        g_pools[i].have = true;
                    }
                    if (active != 0) active = 0;
                } else if (g_pools[i].have) {
                    active = g_pools[i].saved;
                    g_pools[i].have = false;
                }
                ++touched;
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return -1;
    }
    return touched;
}

int DespawnPool(void* sys, const char* name) {
    __try {
        return reinterpret_cast<int (*)(void*, const char*, bool)>(ExeAddress(kDespawnPool))(sys, name, false);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return -1;
    }
}

// --- fly state machine (game thread) -----------------------------------------------------------------------------

struct Saved {
    bool invisible = false, invulnerable = false;
};
Saved g_saved;

struct Landing {
    float x = 0, z = 0, heading = 0, hold_y = 0, last_y = 0;
    int hits = 0;
    ULONGLONG start = 0;
    bool done = false;
} g_land;

ULONGLONG g_exitStart = 0;
std::atomic<int> g_gear{0};  // Rico's gear at the last game-thread look (status)
bool g_exitRequested = false;

// A teleport redirected while landing (RedirectTeleport, game thread): the landing restarts at this X/Z. Under g_poseLock.
bool g_landRetarget = false;
float g_landRetargetXZ[2] = {};

// The water surface below (x, y, z): a water box's level (lakes) or the sea level 1024 (NWater::GetWaterLevel, game thread).
float WaterLevel(float x, float y, float z) {
    alignas(16) float p[4] = {x, y, z, 0};
    float w = kSeaLevel;
    __try {
        w = reinterpret_cast<float (*)(const float*)>(ExeAddress(kGetWaterLevel))(p);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        w = kSeaLevel;
    }
    return std::isfinite(w) && w > 0.0f && w < 6000.0f ? w : kSeaLevel;
}

void BeginFly() {
    // The fly camera is the camera: drop any `cam` override a link session left (the editor must not hold one while flycam runs).
    float cp[3], yaw, pitch, fov;
    int mode;
    if (camera::Current(cp, &yaw, &pitch, &fov, &mode) && mode != 0 && mode != 5) camera::Off();
    AcquireSRWLockExclusive(&g_poseLock);
    if (!g_poseFromGoto || !g_poseValid) {
        camera_math::Pose p;
        if (camera::Current(p.pos, &p.yaw, &p.pitch, &p.fov, &mode)) {
            g_pose = p;
        } else {
            float pl[3] = {0, 1100, 0};
            coords::PlayerPosition(pl);
            g_pose = camera_math::Pose{};
            g_pose.pos[0] = pl[0], g_pose.pos[1] = pl[1] + 3.0f, g_pose.pos[2] = pl[2];
        }
        g_poseValid = true;
    }
    g_pose.fov = 0;
    g_poseFromGoto = false;
    g_zoomCur = g_zoomTarget = 0;
    ReleaseSRWLockExclusive(&g_poseLock);

    g_saved.invisible = toggles::Invisible();
    g_saved.invulnerable = toggles::Invulnerable();
    toggles::SetInvisible(true);
    toggles::SetInvulnerable(true);
    teleport::SetGravityScale(0.0f);
    Fire("ply.input.disable");
    int n = 0;
    for (Ability& a : g_abilities) {
        a.ours = AbilityForce(a.hash) != 2;
        if (a.ours) {
            Fire("ability.force.disable", a.name);
            ++n;
        }
    }
    Fire("ply.pause");
    g_phase = kFlying;
    LOG("level_design: flycam on (input disabled, %d abilities disabled, player paused, gravity 0)", n);
}

void Reassert(uint32_t frame) {
    bool input = false, paused = false;
    if (ReadPlayerFlags(&input, &paused)) {
        if (input) Fire("ply.input.disable");  // a cutscene / mission handed the controls back
        if (!paused) Fire("ply.pause");
    }
    if (frame % 120 == 0) {
        for (const Ability& a : g_abilities) {
            if (a.ours && AbilityForce(a.hash) != 2) Fire("ability.force.disable", a.name);
        }
    }
}

void BeginLanding() {
    ld_select::OnLdOff();
    sculpt3d_tool::OnLdOff();  // S3D-G
    AcquireSRWLockExclusive(&g_poseLock);
    const camera_math::Pose p = g_pose;
    g_landRetarget = false;  // a stale one from an earlier landing
    g_zoomCur = g_zoomTarget = 0;  // the game's FOV is back (the provider stops writing it)
    ReleaseSRWLockExclusive(&g_poseLock);
    g_land = Landing{};
    g_land.x = p.pos[0], g_land.z = p.pos[2], g_land.heading = p.yaw, g_land.last_y = -1e9f;
    g_land.hold_y = ld::ParkedY(p.pos[1], 0.0f, g_waterCache.load());  // the camera may be under water: Rico waits above it
    g_land.start = GetTickCount64();
    g_phase = kLanding;
    LOG("level_design: flycam off: landing Rico below the camera (%.1f %.1f %.1f)", p.pos[0], p.pos[1], p.pos[2]);
}

void FinishLanding() {
    for (Ability& a : g_abilities) {
        if (a.ours) Fire("ability.force.disable.clear", a.name);
        a.ours = false;
    }
    Fire("ply.input.enable");
    Fire("ply.unpause");
    toggles::SetInvisible(g_saved.invisible);
    toggles::SetInvulnerable(g_saved.invulnerable);
    if (!editor_ops::EditorModeOn()) teleport::SetGravityScale(NAN);  // gravity game (editor mode keeps its own 0)
    g_phase = kIdle;
    LOG("level_design: flycam off: Rico released (unpaused, input and abilities back)");
}

void PreSimFly(uint32_t frame) {
    const bool want = WantFly();
    switch (g_phase.load()) {
        case kIdle:
            if (!want) break;
            if (uint8_t* ch = LocalCharacter()) {
                // GR-10: leave the vehicle first; also close a parachute / wingsuit (TeleportPlayerInstant resets the character to neutral)
                const int gear = Gear(ch);
                g_gear = gear;
                if (gear) {
                    float p[3];
                    if (coords::PlayerPosition(p)) {
                        teleport::RequestTo(p[0], p[1], p[2], 0.0f, 1);
                        g_exitStart = GetTickCount64();
                        g_phase = kExitVehicle;
                        LOG("level_design: flycam waits for Rico to leave his %s", GearNames(gear).c_str());
                        break;
                    }
                }
                BeginFly();
            }
            break;
        case kExitVehicle: {
            uint8_t* ch = LocalCharacter();
            const int gear = ch ? Gear(ch) : 0;
            g_gear = gear;
            if (!want) {
                g_phase = kIdle;
            } else if (!gear || GetTickCount64() - g_exitStart > kVehicleExitMs) {
                if (gear) LOG("level_design: Rico still has his %s after %llu ms; flycam on anyway", GearNames(gear).c_str(), kVehicleExitMs);
                BeginFly();
            }
            break;
        }
        case kFlying:
            if (!want) {
                BeginLanding();
            } else {
                Reassert(frame);
                if (frame % 30 == 0) {
                    if (const uint8_t* ch = LocalCharacter()) g_gear = Gear(ch);
                }
            }
            break;
        case kLanding:
            if (want) {  // switched back on while landing: Rico is still paused, just fly again
                AcquireSRWLockExclusive(&g_poseLock);
                g_poseValid = true;
                ReleaseSRWLockExclusive(&g_poseLock);
                g_phase = kFlying;
                LOG("level_design: flycam on again (landing cancelled)");
            } else if (g_land.done) {
                FinishLanding();
            }
            break;
    }
}

}  // namespace

// --- hooks -------------------------------------------------------------------------------------------------------

void OnPreSim() {
    static uint32_t frame = 0;
    ++frame;
    // time: hold the current hour (unless the user already holds one)
    static bool time_applied = false, time_ours = false;
    const bool want_time = Wants(ld::kTime);
    if (want_time && !time_applied) {
        float h, speed, held_h;
        bool held;
        if (world_time::Current(&h, &speed, &held, &held_h)) {
            time_applied = true;
            time_ours = !held;
            if (!held) world_time::Set(h, true);
            LOG("level_design: time held at %.2f h%s", h, held ? " (already held by a time command)" : "");
        }
    } else if (!want_time && time_applied) {
        if (time_ours) world_time::Release();
        time_applied = time_ours = false;
    }
    // weather: held clear (unless the user already forces one)
    static bool weather_applied = false, weather_ours = false;
    const bool want_weather = Wants(ld::kWeather);
    if (want_weather && !weather_applied) {
        weather_applied = true;
        weather_ours = toggles::CurrentWeather() == toggles::kWeatherGame;
        if (weather_ours) toggles::SetWeather(toggles::kWeatherClear);
    } else if (!want_weather && weather_applied) {
        if (weather_ours && toggles::CurrentWeather() == toggles::kWeatherClear) toggles::SetWeather(toggles::kWeatherGame);
        weather_applied = weather_ours = false;
    }
    // physics: the engine's own pause (kPhysPause), set every frame after the game wrote its own value and before UpdatePhysics
    static bool physics_held = false;
    if (Wants(ld::kPhysics) && ExeIsKnownBuild()) {
        uint8_t* ps = *reinterpret_cast<uint8_t**>(ExeAddress(kPhysicsSystem));
        if (ps && ps[kPhysPause] <= 1) {
            ps[kPhysPause] = 1;
            if (!physics_held) LOG("level_design: physics held (CPhysicsSystem::m_Pause = 1 every frame: the engine's paused update, no step)");
            physics_held = true;
        } else if (!physics_held) {
            static bool logged = false;
            if (!logged) LOG("level_design: physics NOT held yet (%s)", ps ? "m_Pause is not a bool" : "no physics system");
            logged = true;
        }
    } else if (physics_held) {
        physics_held = false;
        LOG("level_design: physics runs again (m_Pause is the game's own pause state again)");
    }
    PreSimFly(frame);
    if (g_phase.load() != kFlying && ld_select::MouseMode()) ld_select::SetMouseMode(false);  // no fly camera, no mouse mode
    UpdateCursor();
}

void OnSpawnUpdate(void* sys) {
    static uint32_t frame = 0;
    ++frame;
    if (!sys) return;
    bool off[kPoolCount];
    bool any = false;
    for (int i = 0; i < kPoolCount; ++i) {
        off[i] = Wants(kPools[i].cap);
        any |= off[i] || g_pools[i].have;
    }
    if (!any) return;
    const int touched = ApplyPoolBytes(sys, off);
    if (touched < 0) {
        static bool logged = false;
        if (!logged) LOG("level_design: spawn pool table not readable (faulted)");
        logged = true;
        return;
    }
    for (int i = 0; i < kPoolCount; ++i) {
        if (!off[i]) {
            g_pools[i].passes = 0;
            continue;
        }
        if (frame < g_pools[i].next_pass) continue;
        const int n = DespawnPool(sys, kPools[i].name);
        if (g_pools[i].passes == 0 || n > 0) LOG("level_design: pool %s off, despawned %d (pass %d)", kPools[i].name, n, g_pools[i].passes + 1);
        ++g_pools[i].passes;
        g_pools[i].next_pass = frame + (g_pools[i].passes < 4 ? 30 : 300);  // in-flight requests can still complete a spawn
    }
}

void OnPostSim() {
    ld_select::OnPostSim();  // selection outline, every frame (game thread)
    const int ph = g_phase.load();
    if (ph != kFlying && ph != kLanding) return;
    uint8_t* ch = LocalCharacter();
    if (!ch) return;
    float cur[3];
    const bool have = coords::PlayerPosition(cur);
    if (ph == kFlying) {
        AcquireSRWLockExclusive(&g_poseLock);
        // water under the camera (game thread): a `cam goto` lands above it (map drags over a lake the editor does not know); Rico stays above it
        // always; the camera flown by hand may dive
        const float water = WaterLevel(g_pose.pos[0], g_pose.pos[1], g_pose.pos[2]);
        g_waterCache = water;
        if (g_gotoFloor.load()) g_pose.pos[1] = std::fmax(g_pose.pos[1], ld::MinCameraY(water));
        const camera_math::Pose p = g_pose;
        ReleaseSRWLockExclusive(&g_poseLock);
        float t[3];
        ld::FollowTarget(p, kFollowBehind, kFollowBelow, t);
        t[1] = ld::ParkedY(p.pos[1], kFollowBelow, water);
        const float d = have ? std::sqrt((t[0] - cur[0]) * (t[0] - cur[0]) + (t[1] - cur[1]) * (t[1] - cur[1]) + (t[2] - cur[2]) * (t[2] - cur[2]))
                             : INFINITY;
        if (d > kFollowSlack && PlaceRico(ch, t[0], t[1], t[2], p.yaw)) {
            static bool logged = false;
            if (!logged) {
                logged = true;
                LOG("level_design: Rico follows the camera (InitTransform)");
            }
        }
        EnsureNoCollision(ch);
        if (teleport::GravityScale() != 0.0f) teleport::SetGravityScale(0.0f);
        return;
    }
    // landing: hold Rico above the camera's X/Z until the terrain collision reports the ground twice, then put him 1 m above it
    // (or 1 m above the water surface when that is higher: over the sea the ray reports the sea floor)
    Landing& L = g_land;
    AcquireSRWLockExclusive(&g_poseLock);
    if (g_landRetarget) {  // a teleport while landing: land there instead
        g_landRetarget = false;
        L.x = g_landRetargetXZ[0], L.z = g_landRetargetXZ[1];
        L.hits = 0, L.last_y = -1e9f, L.start = GetTickCount64(), L.done = false;
    }
    ReleaseSRWLockExclusive(&g_poseLock);
    if (L.done) return;
    float gy = 0;
    bool ray = false;
    bool ground = false;
    {   // S3D-G: the first ground BELOW the camera (a bore's floor, the ground under an overhang), not the first from the sky; a camera
        // inside rock or over nothing falls back to the ray from above
        const float from[3] = {L.x, L.hold_y + 0.5f, L.z}, down[3] = {0.0f, -1.0f, 0.0f};
        float dist = 0;
        if (editor_ops::TerrainRayNow(from, down, 2000.0f, &dist)) gy = from[1] - dist, ray = ground = true;
    }
    if (!ground) ground = editor_ops::GroundNow(L.x, L.z, &gy, &ray);
    const ULONGLONG age = GetTickCount64() - L.start;
    if (ground && ray) {
        L.hits = std::fabs(gy - L.last_y) < 0.5f ? L.hits + 1 : 1;
        L.last_y = gy;
    } else {
        L.hits = 0;
    }
    float hold = L.hold_y;
    if (ground && gy + kLandHoldAboveGround > hold) hold = gy + kLandHoldAboveGround;
    if (L.hits >= 2) {
        const float water = WaterLevel(L.x, L.hold_y, L.z);
        const float top = std::max(gy, water);
        PlaceRico(ch, L.x, top + kLandAbove, L.z, L.heading);
        L.done = true;
        LOG("level_design: Rico landed at %.1f %.1f %.1f (%s; ground %.1f, water %.1f)", L.x, top + kLandAbove, L.z,
            water > gy ? "water surface" : "terrain ray", gy, water);
        return;
    }
    if (age > kLandTimeoutMs) {
        const float y = ground ? std::max(gy, WaterLevel(L.x, L.hold_y, L.z)) + 2.0f : hold;
        PlaceRico(ch, L.x, y, L.z, L.heading);
        L.done = true;
        LOG("level_design: landing timed out after %.0f s: Rico placed at %.1f (%s)", age / 1000.0, y,
            ground ? "coarse heightfield" : "no ground known; held height");
        return;
    }
    if (!have || std::fabs(cur[1] - hold) > 0.5f || std::hypot(cur[0] - L.x, cur[2] - L.z) > 0.5f) PlaceRico(ch, L.x, hold, L.z, L.heading);
    EnsureNoCollision(ch);
}

bool HudHidden() { return g_hudHidden.load(std::memory_order_relaxed); }

bool IsOn() { return g_on.load(); }

bool FlycamBusy() {
    const int ph = g_phase.load();
    return ph == kFlying || ph == kLanding;
}

bool RedirectTeleport(float x, float y, float z, float lift, const char* who) {
    const int ph = g_phase.load();
    if (ph != kFlying && ph != kLanding) return false;
    if (!std::isfinite(x) || !std::isfinite(y) || !std::isfinite(z)) {
        LOG("level_design: %s teleport to a non-finite position dropped (flycam on)", who);
        return true;
    }
    AcquireSRWLockExclusive(&g_poseLock);
    if (ph == kFlying) {
        g_pose.pos[0] = x, g_pose.pos[1] = y + lift, g_pose.pos[2] = z;
        g_poseValid = true;
    } else {
        g_landRetarget = true;
        g_landRetargetXZ[0] = x, g_landRetargetXZ[1] = z;
    }
    ReleaseSRWLockExclusive(&g_poseLock);
    LOG("level_design: %s teleport to %.1f %.1f %.1f while the fly camera is %s: %s", who, x, y, z, kPhaseNames[ph],
        ph == kFlying ? "the camera jumps there (no fast travel / load screen)" : "Rico lands there instead");
    return true;
}

// --- vegetation upload guard (render worker thread) ----------------------------------------------------------------

namespace {

using PFN_VegUpdateDraw = void (*)(void* self, void* ctx, uint64_t* list, void* a4);
PFN_VegUpdateDraw g_origVegDraw = nullptr;
std::atomic<int> g_vegTrims{0};

// SEH-only. Trims this frame's CRenderBlockVegUpdate list (pass 0x13) to the patches whose instances fit the staging buffer.
// Returns the count field it changed (to restore after the draw) or nullptr when nothing was trimmed.
uint32_t* TrimVegList(void* ctx, uint64_t* list, uint32_t* saved, uint64_t* total, uint32_t* kept, uint32_t* cap_out) {
    __try {
        auto c = static_cast<uint8_t*>(ctx);
        if (!c || !list || *reinterpret_cast<int*>(c + kCtxPassId) != kPassVegUpdate) return nullptr;
        uint8_t* type = *reinterpret_cast<uint8_t**>(ExeAddress(kVegUpdateType));
        if (!type || !*reinterpret_cast<void**>(type + kVegTypeSystem)) return nullptr;
        const uint32_t cap = *reinterpret_cast<uint32_t*>(type + kVegTypeCapacity);
        if (!cap) return nullptr;
        const uint64_t t = *list;
        uint8_t* hdr = (t & 1) ? *reinterpret_cast<uint8_t**>((t & ~3ull) + 0x28) : reinterpret_cast<uint8_t*>(t & ~3ull);
        if (!hdr) return nullptr;
        const uint32_t idx = *reinterpret_cast<uint32_t*>(c + kCtxBufferIndex) & 1;
        auto count = reinterpret_cast<uint32_t*>(hdr + 0x20 + idx * 4);
        auto items = *reinterpret_cast<uint8_t***>(hdr + 8 + idx * 8);
        const uint32_t n = *count;
        if (!n || !items) return nullptr;
        uint64_t sum = 0;
        uint32_t keep = n;
        for (uint32_t i = 0; i < n; ++i) {
            const uint32_t k = *reinterpret_cast<uint32_t*>(items[i] + 0xc);  // the patch's instance count
            if (keep == n && sum + k > cap) keep = i;
            sum += k;
        }
        if (keep == n) return nullptr;
        *saved = n, *total = sum, *kept = keep, *cap_out = cap;
        *count = keep;
        return count;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

void RestoreCount(uint32_t* count, uint32_t v) {
    __try {
        *count = v;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

void VegUpdateDrawHook(void* self, void* ctx, uint64_t* list, void* a4) {
    uint32_t saved = 0, kept = 0, cap = 0;
    uint64_t total = 0;
    uint32_t* count = TrimVegList(ctx, list, &saved, &total, &kept, &cap);
    if (count) {
        const int n = ++g_vegTrims;
        if (n <= 20 || n % 100 == 0) {
            LOG("level_design: vegetation update of %u patches / %llu instances exceeds the %u-entry buffer: %u patches this frame "
                "(the game would write past the buffer and crash; trim #%d)", saved, static_cast<unsigned long long>(total), cap,
                kept, n);
        }
    }
    g_origVegDraw(self, ctx, list, a4);
    if (count) RestoreCount(count, saved);
}

}  // namespace

bool Marker(float pos[3], float* radius) {
    AcquireSRWLockShared(&g_markerLock);
    const bool v = g_marker.valid;
    if (v) {
        memcpy(pos, g_marker.pos, sizeof g_marker.pos);
        *radius = g_marker.radius;
    }
    ReleaseSRWLockShared(&g_markerLock);
    return v;
}

// --- commands ----------------------------------------------------------------------------------------------------

namespace {

std::string ReportLocked() {  // g_m held
    char b[1000];
    int n = snprintf(b, sizeof b, "{\"on\":%s,\"enabled\":%s,\"caps\":{", g_on ? "true" : "false",
                     config::GateOn(config::Gate::kLevelDesign) ? "true" : "false");
    for (int i = 0; i < ld::kCapCount; ++i) {
        n += snprintf(b + n, sizeof b - n, "%s\"%s\":%d", i ? "," : "", ld::CapName(i), g_caps[i] ? 1 : 0);
    }
    n += snprintf(b + n, sizeof b - n, "},\"input\":\"%s\",\"render_up_y\":%.2f,\"flycam\":{\"speed\":%.1f,\"phase\":\"%s\",\"gear\":\"%s\"",
                  ld_select::MouseMode() ? "mouse" : "fly", g_renderUpY.load(), g_speed, kPhaseNames[g_phase.load()],
                  GearNames(g_gear.load()).c_str());
    AcquireSRWLockShared(&g_poseLock);
    if (g_poseValid && g_phase.load() == kFlying) {
        n += snprintf(b + n, sizeof b - n, ",\"pos\":[%.2f,%.2f,%.2f],\"yaw\":%.1f,\"pitch\":%.1f,\"fov\":%.1f", g_pose.pos[0], g_pose.pos[1],
                      g_pose.pos[2], g_pose.yaw, g_pose.pitch, g_fovShown.load());
    }
    ReleaseSRWLockShared(&g_poseLock);
    n += snprintf(b + n, sizeof b - n, "}");
    AcquireSRWLockShared(&g_markerLock);
    if (g_marker.valid) {
        n += snprintf(b + n, sizeof b - n, ",\"marker\":{\"pos\":[%.2f,%.2f,%.2f],\"radius\":%.1f}", g_marker.pos[0], g_marker.pos[1],
                      g_marker.pos[2], g_marker.radius);
    }
    ReleaseSRWLockShared(&g_markerLock);
    snprintf(b + n, sizeof b - n, "}");
    return b;
}

std::string Ok() {  // g_m held
    return "{\"ok\":true,\"ld\":" + ReportLocked() + "}";
}

void ClearMarker() {
    AcquireSRWLockExclusive(&g_markerLock);
    g_marker.valid = false;
    ReleaseSRWLockExclusive(&g_markerLock);
}

std::string CamGoto(const ld::Cmd& c) {
    const float x = c.v[0], y = c.v[1], z = c.v[2];
    const float yaw = c.nv >= 5 ? c.v[3] : NAN, pitch = c.nv >= 5 ? c.v[4] : NAN;
    const bool fly = WantFly();
    if (fly) {  // the fly camera jumps; Rico follows from the post-sim hook
        AcquireSRWLockExclusive(&g_poseLock);
        if (!g_poseValid) {
            camera_math::Pose p;
            int mode;
            if (camera::Current(p.pos, &p.yaw, &p.pitch, &p.fov, &mode)) g_pose = p;
        }
        g_pose.pos[0] = x, g_pose.pos[1] = y, g_pose.pos[2] = z;
        g_gotoFloor = true;  // post-sim keeps the water floor at the new X/Z
        if (!std::isnan(yaw)) {
            g_pose.yaw = std::fmod(yaw, 360.0f);
            if (g_pose.yaw < 0) g_pose.yaw += 360.0f;
        }
        if (!std::isnan(pitch)) g_pose.pitch = camera_math::Clamp(pitch, -89.0f, 89.0f);
        g_pose.fov = 0;
        g_poseValid = true;
        g_poseFromGoto = true;
        ReleaseSRWLockExclusive(&g_poseLock);
    } else if (g_on) {  // level design without flycam: the game camera follows Rico, so he jumps (instant within 300 m, else load)
        teleport::RequestTo(x, y, z, std::isnan(yaw) ? 0.0f : yaw, 1);
    } else {
        camera::GotoFixed(x, y, z, yaw, pitch);
    }
    return "{\"ok\":true}";
}

}  // namespace

bool Handles(const std::vector<std::string>& a) {
    return ld_select::Handles(a) || (!a.empty() && (a[0] == "ld" || a[0] == "flycam" || a[0] == "marker" || (a[0] == "cam" && a.size() >= 2 && a[1] == "goto")));
}

std::string Handle(const std::vector<std::string>& a) {
    if (ld_select::Handles(a)) return ld_select::Handle(a);
    if (a.size() >= 3 && a[0] == "ld" && a[1] == "key") {  // tests: `ld key ACTION [U V]` = that key pressed in the game (the same path)
        static const struct { const char* name; ld::Act act; } kKeys[] = {
            {"delete", ld::Act::kDelete}, {"undo", ld::Act::kUndo}, {"redo", ld::Act::kRedo}, {"duplicate", ld::Act::kDuplicate},
            {"copy", ld::Act::kCopy}, {"paste", ld::Act::kPaste}, {"drop", ld::Act::kDrop}, {"physics", ld::Act::kPhysics}};
        for (const auto& k : kKeys) {
            if (a[2] != k.name) continue;
            if (!g_on) return Error("level design is off");
            const float u = a.size() >= 5 ? static_cast<float>(atof(a[3].c_str())) : 0.5f, v = a.size() >= 5 ? static_cast<float>(atof(a[4].c_str())) : 0.5f;
            ld_select::OnAction(k.act, u, v);
            return "{\"ok\":true}";
        }
        return Error("usage: ld key delete|undo|redo|duplicate|copy|paste|drop|physics [U V]");
    }
    ld::Cmd c;
    std::string err;
    if (!ld::Parse(a, &c, &err)) return Error(err.empty() ? "bad command" : err);
    if (c.kind == ld::Cmd::kGoto) return CamGoto(c);
    if (c.kind == ld::Cmd::kMarker) {
        AcquireSRWLockExclusive(&g_markerLock);
        g_marker.valid = true;
        memcpy(g_marker.pos, c.v, sizeof g_marker.pos);
        g_marker.radius = c.radius;
        ReleaseSRWLockExclusive(&g_markerLock);
        return "{\"ok\":true}";
    }
    if (c.kind == ld::Cmd::kMarkerOff) {
        ClearMarker();
        return "{\"ok\":true}";
    }
    std::lock_guard<std::mutex> lock(g_m);
    switch (c.kind) {
        case ld::Cmd::kOn:
            if (!config::GateOn(config::Gate::kLevelDesign))
                return Error("level design is disabled: " + config::GateOff(config::Gate::kLevelDesign));
            for (int i = 0; i < ld::kCapCount; ++i) {
                if (c.named[i]) g_caps[i] = c.val[i];
            }
            if (!g_on) LOG("level_design: ld on (hud %d spawns %d trains %d time %d weather %d flycam %d physics %d)", g_caps[0],
                           g_caps[1], g_caps[2], g_caps[3], g_caps[4], g_caps[5], g_caps[ld::kPhysics]);
            g_on = true;
            Recompute();
            return Ok();
        case ld::Cmd::kOff:
            if (g_on) LOG("level_design: ld off");
            g_on = false;
            KeyHookOff();
            ld_select::OnLdOff();
            Recompute();
            ClearMarker();
            return Ok();
        case ld::Cmd::kSet:
            g_caps[c.cap] = c.bit;
            LOG("level_design: ld set %s %d%s", ld::CapName(c.cap), c.bit ? 1 : 0, g_on ? "" : " (stored; applied on ld on)");
            Recompute();
            return Ok();
        case ld::Cmd::kFlycamSpeed:
            g_speed = c.speed;
            Recompute();
            return Ok();
        case ld::Cmd::kStatus:
        default:
            return Ok();
    }
}

std::string Report() {
    std::lock_guard<std::mutex> lock(g_m);
    return ReportLocked();
}

void OwnerLost() {
    sculpt3d_tool::OnOwnerLost();  // S3D-G: the editor's sculpt history ends with its session
    Handle({"ld", "off"});
}

void Install() {
    ld::DefaultCaps(g_caps);
    g_speed = config::Get().level_design.speed;
    Recompute();
    camera::SetFlyProvider(&FlyProvider);
    {  // vegetation upload guard: active always (the overflow is the engine's; the fly camera only made it reachable)
        const uintptr_t expected = ExeAddress(kVegUpdateDraw);
        const uintptr_t replacement = reinterpret_cast<uintptr_t>(&VegUpdateDrawHook);
        g_origVegDraw = reinterpret_cast<PFN_VegUpdateDraw>(expected);
        if (ExeIsKnownBuild() && PatchBytes(kVegUpdateDrawSlot, &expected, &replacement, sizeof expected)) {
            LOG("level_design: vegetation upload guard installed (CRenderBlockVegUpdate slot 30)");
        } else {
            LOG("level_design: vegetation upload guard NOT installed (vtable slot not as expected)");
        }
    }
    LOG("level_design: installed (%s)", config::GateOn(config::Gate::kLevelDesign) ? "enabled" : "disabled: [level_design] enabled=0");
}

}  // namespace jc3mod::features::level_design
