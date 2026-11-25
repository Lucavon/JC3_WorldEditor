// Feature "fpv": player-flown FPV drones (see fpv.h; research docs/research/FPV_drones.md, evidence ghidra-projects/out/fpv_*.c).
//
// The body is the Sky Fortress drone CUnmanedQuadcopterDrone : CHelicopter (primary vtable 0x1424e4e18, build/fpv/vt_drone.txt).
// Retail full-object offsets used here (FPV_drones.md §1.1 / §1.4 / §3.2, fpv_a.c / fpv_b.c / fpv_d.c / fpv_g.c):
//   +0x4b8 world matrix (row major: right, up, -nose, translation +0x4e8; UpdateAiEntityInstance_Serial copies it)
//   primary vtable: 186 slots (0x5d0 bytes); e.g. +0x5a0 (0x140fc88fb) and +0x5c0 (heli pre-sim) are called every frame
//   +0x4dd0 CPfxVehicle* (a CPfxRigidBody: vt+0x48 = in world; CPfxRigidBody::GetVelocity 0x140239c40 returns through RDX,
//           GetAngularVelocity(CVector3f&) 0x140239c80)
//   +0x44c..+0x468 steering block (CHelicopter::UpdateVehicleInputsFromActionMap: +0x44c collective, +0x454 yaw, +0x460 roll, +0x464 pitch)
//   +0x15dc m_LocalPlayerSeat, +0x4bcf / +0x4d74 reader early-outs, +0x4d6c AI input stamp (game ms, FUN_140091d40([0x142ed0e78]))
//   +0x4c04 weapon inputs (8 B per weapon), +0x4c34 aim position, +0x4c40 aim object weak_ptr, +0x4c50/+0x4c58 weapons vector
//           (16 B shared_ptr<CWeaponBase>; weapon m_User +0x4f8 (count block +0x500), m_LieAboutUser +0x518, user flags +0x519 / +0x51a)
//   +0x5dd0 mood, +0x5e08 BT avatar; CDamageable: max +0x1b0, destroyed +0x22e, invulnerable +0x22f, health +0x232 (short)
//   pre-sim gate (FUN_141064920, which calls slot +0x170): +0x40b != 0, +0xcc bits 0x20 / 0x80 clear, +0x5098 == 0
#define DIRECTINPUT_VERSION 0x0800
#include "features/fpv.h"

#include <Windows.h>
#include <Xinput.h>
#include <dinput.h>

#include <cmath>
#include <cstdio>
#include <cstring>
#include <algorithm>
#include <atomic>
#include <mutex>
#include <string>

#include "code_patch.h"
#include "features/camera.h"
#include "features/coords.h"
#include "features/editor_ops.h"
#include "features/fpv_hud.h"
#include "features/fpv_math.h"
#include "features/game_jobs.h"
#include "features/level_design.h"
#include "features/live_objects.h"
#include "features/npc_spawn.h"
#include "features/pick_math.h"
#include "features/remote_operator.h"
#include "features/spawn_math.h"
#include "features/toggles.h"
#include "iat_hook.h"
#include "log.h"

extern "C" HRESULT WINAPI Proxy_DirectInput8Create(HINSTANCE inst, DWORD version, const GUID& riid, void** out, void* outer);

namespace jc3mod::features::fpv {
namespace {

namespace fm = jc3mod::fpv_math;

constexpr uintptr_t kDroneVtable = 0x1424e4e18;
constexpr uintptr_t kGetVelocity = 0x140239c40, kGetAngularVelocity = 0x140239c80;
constexpr uintptr_t kGameTimeMs = 0x140091d40, kGameClockPtr = 0x142ed0e78;
constexpr size_t kMatrix = 0x4b8, kPfx = 0x4dd0, kSteer = 0x44c, kSteerCount = 8;
constexpr size_t kSeat = 0x15dc, kReaderSkipByte = 0x4bcf, kReaderSkip = 0x4d74, kAiStamp = 0x4d6c;
constexpr size_t kWeaponInputs = 0x4c04, kAimPos = 0x4c34, kAimObject = 0x4c40, kWeaponsBegin = 0x4c50, kWeaponsEnd = 0x4c58;
constexpr size_t kWeaponEnabledOwn = 0x500, kWeaponEnabled = 0x518;
constexpr size_t kMood = 0x5dd0, kAvatar = 0x5e08;
constexpr size_t kMaxHealth = 0x1b0, kDestroyed = 0x22e, kInvulnerable = 0x22f, kHealth = 0x232;
constexpr size_t kPreSimActive = 0x40b, kUpdateFlags = 0xcc, kPreSimSkip = 0x5098, kPreSimPtr = 0x128;
constexpr size_t kVtIsDestroyed = 0xe0, kVtAiInSeat = 0x220, kVtHasController = 0x228, kVtLivingDriver = 0x230, kVtDeadDriver = 0x238;
// CVehicle::AreOutOfControlConditionsMet (0x140f6bb60): FUN_140f4f290 sets CPfxVehicle::m_IsOutOfControl (+0x114a) from it every frame,
// and the readers skip fire (action 9) and the heli inputs while it is set. A drone spawned near Rico (fpv launch) meets it (round 7).
constexpr size_t kVtOutOfControl = 0x318;
constexpr size_t kPfxVtInWorld = 0x48;
constexpr int kMaxWeapons = 8;
// Our per-instance copy (FPV-3): [0] = RTTI locator (vt[-1]), then the slots. The drone's table has 186 slots (0x5d0 bytes, then a 0;
// build/fpv/vt_drone.txt stopped at 120 and the first copy of 160 crashed on slot +0x5a0, called from 0x140fc88fb). InstallControl
// counts the live table's code pointers (up to kVtMax) and copies exactly those.
constexpr int kVtMax = 512;
constexpr int kVtMinSlots = 0x240 / 8;  // must reach the slots we override (+0x238)
uintptr_t g_vt[1 + kVtMax];
int g_vtSlots = 0;

uintptr_t OurVt() { return reinterpret_cast<uintptr_t>(&g_vt[1]); }

std::string Error(const std::string& m) { return "{\"ok\":false,\"error\":" + game_jobs::Quote(m) + "}"; }

bool IniOn() {
    wchar_t path[MAX_PATH];
    const DWORD n = GetModuleFileNameW(nullptr, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return false;
    std::wstring ini(path, n);
    ini = ini.substr(0, ini.find_last_of(L"\\/") + 1) + L"jc3mod.ini";
    return GetPrivateProfileIntW(L"fpv", L"enabled", 0, ini.c_str()) != 0;
}

bool InExe(uintptr_t a) {
    const uintptr_t lo = ExeAddress(0x140000000);
    return a >= lo && a < lo + 0x4000000;
}

// The exe's code section (the first executable section of the loaded image), for telling vtable slots from the data after a table.
bool InExeCode(uintptr_t a) {
    static uintptr_t lo = 0, hi = 0;
    if (!hi) {
        __try {
            const auto base = reinterpret_cast<const uint8_t*>(ExeAddress(0x140000000));
            const auto dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
            const auto nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
            const IMAGE_SECTION_HEADER* sec = IMAGE_FIRST_SECTION(nt);
            for (int i = 0; i < nt->FileHeader.NumberOfSections; ++i) {
                if (sec[i].Characteristics & IMAGE_SCN_MEM_EXECUTE) {
                    lo = reinterpret_cast<uintptr_t>(base) + sec[i].VirtualAddress;
                    hi = lo + sec[i].Misc.VirtualSize;
                    break;
                }
            }
        } __except (EXCEPTION_EXECUTE_HANDLER) {
            return false;
        }
    }
    return a >= lo && a < hi;
}

// --- reads (SEH-only helpers: no C++ objects with destructors) -----------------------------------------------------

bool SafeRead(const void* p, void* out, size_t n) {
    __try {
        memcpy(out, p, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

template <typename T>
T Rd(const uint8_t* p, size_t off, T def = T{}) {
    T v = def;
    return p && SafeRead(p + off, &v, sizeof v) ? v : def;
}

// Complete object of a polymorphic sub-object (RTTI complete-object locator: offset at +4), and its class name ("" if none).
bool FullObject(const uint8_t* sub, uint8_t** full, char* cls, size_t cls_size) {
    cls[0] = 0;
    uintptr_t vt = 0, col = 0;
    uint32_t off = 0, td = 0;
    if (!SafeRead(sub, &vt, 8) || !(InExe(vt) || vt == OurVt()) || !SafeRead(reinterpret_cast<void*>(vt - 8), &col, 8) || !InExe(col))
        return false;
    if (!SafeRead(reinterpret_cast<void*>(col + 4), &off, 4) || !SafeRead(reinterpret_cast<void*>(col + 12), &td, 4)) return false;
    *full = const_cast<uint8_t*>(sub) - off;
    char raw[128] = {};
    if (!SafeRead(reinterpret_cast<void*>(ExeAddress(0x140000000) + td + 0x10), raw, sizeof raw - 1)) return true;
    const char* s = strncmp(raw, ".?AV", 4) == 0 ? raw + 4 : raw;
    size_t i = 0;
    for (; s[i] && i + 1 < cls_size && !(s[i] == '@' && s[i + 1] == '@'); ++i) cls[i] = s[i];
    cls[i] = 0;
    return true;
}

bool Alive(uintptr_t count_block) { return count_block && Rd<LONG>(reinterpret_cast<uint8_t*>(count_block), 8) > 0; }

// Slot `off` of the primary vtable, 0 when it does not point into the exe.
uintptr_t Slot(const uint8_t* full, size_t off) {
    const uintptr_t vt = Rd<uintptr_t>(full, 0);
    if (!InExe(vt) && vt != OurVt()) return 0;
    const uintptr_t f = Rd<uintptr_t>(reinterpret_cast<uint8_t*>(vt), off);
    return InExe(f) || (vt == OurVt() && f) ? f : 0;  // our copy also holds our own slot functions
}

int CallBool(uint8_t* full, size_t off) {  // -1 = no slot / fault
    const uintptr_t f = Slot(full, off);
    if (!f) return -1;
    __try {
        return reinterpret_cast<bool (*)(uint8_t*)>(f)(full) ? 1 : 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return -1;
    }
}

uint64_t GameMs() {
    __try {
        void* clock = *reinterpret_cast<void**>(ExeAddress(kGameClockPtr));
        return clock ? reinterpret_cast<uint64_t (*)(void*)>(ExeAddress(kGameTimeMs))(clock) : 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return 0;
    }
}

// World velocity / angular velocity of the drone's Havok body (game thread). False when the body is not in the world.
bool BodyVelocity(uint8_t* full, float v[3], float w[3]) {
    __try {
        uint8_t* pfx = *reinterpret_cast<uint8_t**>(full + kPfx);
        if (!pfx) return false;
        void** vt = *reinterpret_cast<void***>(pfx);
        if (!InExe(reinterpret_cast<uintptr_t>(vt)) || !reinterpret_cast<bool (*)(void*)>(vt[kPfxVtInWorld / 8])(pfx)) return false;
        alignas(16) float out[4] = {};
        reinterpret_cast<float* (*)(void*, float*)>(ExeAddress(kGetVelocity))(pfx, out);
        alignas(16) float ang[4] = {};
        reinterpret_cast<void (*)(void*, float*)>(ExeAddress(kGetAngularVelocity))(pfx, ang);
        memcpy(v, out, 12);
        memcpy(w, ang, 12);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return std::isfinite(v[0]) && std::isfinite(w[0]);
}

// --- target -------------------------------------------------------------------------------------------------------

struct Drone {
    uint8_t* go = nullptr;    // CGameObject sub-object (object map / spawn callback pointer)
    uint8_t* full = nullptr;
    uintptr_t count = 0;      // boost count block when it came from npcs (0 = from the object map)
    int npc = -1;
    char cls[96] = {};
    bool is_drone = false;    // primary vtable == CUnmanedQuadcopterDrone's
};

bool IsDroneFull(const uint8_t* full) {
    const uintptr_t vt = Rd<uintptr_t>(full, 0);
    return vt == ExeAddress(kDroneVtable) || vt == OurVt();  // ours while it is flown
}

bool FromGo(uint8_t* go, Drone* d) {
    d->go = go;
    if (!FullObject(go, &d->full, d->cls, sizeof d->cls)) return false;
    d->is_drone = IsDroneFull(d->full);
    return true;
}

// Game thread.
bool Resolve(const fm::Target& t, Drone* d, std::string* err) {
    if (t.kind == fm::Target::kOid) {
        uint64_t oid = 0;
        if (!pick_math::ParseOid(t.oid.c_str(), &oid)) return *err = "bad target '" + t.oid + "' (npc:N, an npcs id, or an oid)", false;
        std::string cls;
        uint8_t* go = live_objects::FindLoaded(oid, &cls);
        if (!go) return *err = "object " + t.oid + " not loaded", false;
        if (!FromGo(go, d)) return *err = "object " + t.oid + " has no RTTI", false;
        return true;
    }
    const int n = npc_spawn::TrackedCount();
    if (t.kind == fm::Target::kNpc) {
        uintptr_t go = 0, pn = 0;
        if (!npc_spawn::Tracked(t.npc, &go, &pn)) return *err = "no npcs id " + std::to_string(t.npc) + " (" + std::to_string(n) + " tracked)", false;
        if (!Alive(pn)) return *err = "npcs id " + std::to_string(t.npc) + " is gone (despawned / destroyed)", false;
        d->count = pn, d->npc = t.npc;
        if (!FromGo(reinterpret_cast<uint8_t*>(go), d)) return *err = "npcs id " + std::to_string(t.npc) + ": no RTTI", false;
        return true;
    }
    for (int i = n - 1; i >= 0; --i) {  // newest alive drone
        uintptr_t go = 0, pn = 0;
        Drone c;
        if (!npc_spawn::Tracked(i, &go, &pn) || !Alive(pn) || !FromGo(reinterpret_cast<uint8_t*>(go), &c) || !c.is_drone) continue;
        c.count = pn, c.npc = i;
        *d = c;
        return true;
    }
    return *err = "no live drone among the " + std::to_string(n) + " spawned objects (spawn at X Y Z H v2900_drone_eden_gruntdrone, then npcs)", false;
}

// --- probe --------------------------------------------------------------------------------------------------------

constexpr size_t kWeaponRawFrom = 0x140, kWeaponRawSize = 0x120;
constexpr size_t kWeaponSinceFire = 0x18c;  // CWeaponBase::m_TimeSinceLastFire (May +0x198 - 0xc; reset by every shot, round 5)

// Weapon tuning (FPV_drones.md §8): [weapon +0x490] = SWeaponTuning (+0x40 magazine, +0x44 max range, +0x4c velocity, +0x50 fire rate,
// +0x60 fully automatic); its +0x20 = the bullet tuning, whose SWeaponTuningBase halves are picked by
// CBulletWeaponBase::GetTuningBase(user) 0x1408cf020: +0 when the user is a player, +0xfc otherwise (+0x4 vehicle damage factor,
// +0xc object damage factor, +0x14 damage = what Fire_Projectile writes into each CBullet), followed by that half's
// SBulletWeaponTuningBase at +0xa0 (player) / +0x1e0 (AI) (+0x21 m_gravity_on: off + a player bullet = the whole range in one step).
constexpr size_t kWeaponTuning = 0x490, kTuningBullet = 0x20, kTuningAiHalf = 0xfc;
struct WeaponDamage {
    bool ok = false;
    uintptr_t tuning = 0, bullet = 0;
    float rate = 0, velocity = 0, range = 0;
    int magazine = 0, automatic = 0;
    float player[3] = {}, ai[3] = {};  // damage, vehicle factor, object factor
    int gravity[2] = {-1, -1};          // m_gravity_on of the player / AI bullet tuning
};
bool ReadWeaponDamage(uintptr_t w, WeaponDamage* d) {
    __try {
        uint8_t* t = *reinterpret_cast<uint8_t**>(reinterpret_cast<uint8_t*>(w) + kWeaponTuning);
        d->tuning = reinterpret_cast<uintptr_t>(t);
        if (!t) return false;
        d->magazine = *reinterpret_cast<int*>(t + 0x40), d->range = *reinterpret_cast<float*>(t + 0x44);
        d->velocity = *reinterpret_cast<float*>(t + 0x4c), d->rate = *reinterpret_cast<float*>(t + 0x50), d->automatic = t[0x60];
        uint8_t* b = *reinterpret_cast<uint8_t**>(t + kTuningBullet);
        d->bullet = reinterpret_cast<uintptr_t>(b);
        if (b) {
            const size_t half[2] = {0, kTuningAiHalf};
            float* out[2] = {d->player, d->ai};
            for (int h = 0; h < 2; ++h) {
                out[h][0] = *reinterpret_cast<float*>(b + half[h] + 0x14);
                out[h][1] = *reinterpret_cast<float*>(b + half[h] + 0x4);
                out[h][2] = *reinterpret_cast<float*>(b + half[h] + 0xc);
            }
            d->gravity[0] = b[0xa0 + 0x21], d->gravity[1] = b[0x1e0 + 0x21];
        }
        d->ok = true;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

struct WeaponSnap {
    WeaponDamage dmg;
    uint8_t raw[kWeaponRawSize] = {};
    bool raw_ok = false;
    uintptr_t px = 0;
    char cls[64] = {};
    int en_own = -1, en = -1;
    uintptr_t user = 0;  // m_User (+0x4f8) and the flags StartUsing sets (+0x519 local player, +0x51a player), m_State (+0x424)
    int local_player = -1, player = -1, state = -1;
    float in[2] = {};
};

struct Snapshot {
    float m[16] = {};
    bool vel_ok = false;
    float vel[3] = {}, ang[3] = {};
    uintptr_t avatar = 0, pfx = 0, aim_obj = 0, wbegin = 0, wend = 0, pre_ptr = 0;
    int seat = 0, mood = 0;
    uint8_t pfx_114a = 0;      // the base reader's fire gates: [+0x4dd0]+0x114a == 0 and [+0x4dd0]+0x1480 == 0 -> action 9
    uintptr_t pfx_1480 = 0;
    int32_t act_type[2] = {};  // +0x4cf0 / +0x4cf4: 1 = the action feeds +0x4c04, 2 = +0x4c0c
    uint32_t stamp = 0;
    uint64_t now_ms = 0;
    uint8_t skip_byte = 0, pre_active = 0, flags = 0, pre_skip = 0;
    float skip_f = 0;
    int32_t skip_i = 0;
    float steer[kSteerCount] = {};
    float aim[3] = {};
    int nweapons = 0;
    WeaponSnap w[kMaxWeapons];
    int16_t health = 0, health_max = 0;
    uint8_t destroyed = 0, invulnerable = 0;
    int is_destroyed = -1, ai_seat = -1, has_ctrl = -1, living = -1, dead = -1;
};

void TakeSnapshot(uint8_t* f, Snapshot* s) {
    SafeRead(f + kMatrix, s->m, sizeof s->m);
    s->vel_ok = BodyVelocity(f, s->vel, s->ang);
    s->avatar = Rd<uintptr_t>(f, kAvatar), s->pfx = Rd<uintptr_t>(f, kPfx), s->aim_obj = Rd<uintptr_t>(f, kAimObject);
    s->wbegin = Rd<uintptr_t>(f, kWeaponsBegin), s->wend = Rd<uintptr_t>(f, kWeaponsEnd), s->pre_ptr = Rd<uintptr_t>(f, kPreSimPtr);
    if (s->pfx) s->pfx_114a = Rd<uint8_t>(reinterpret_cast<uint8_t*>(s->pfx), 0x114a), s->pfx_1480 = Rd<uintptr_t>(reinterpret_cast<uint8_t*>(s->pfx), 0x1480);
    s->act_type[0] = Rd<int32_t>(f, 0x4cf0), s->act_type[1] = Rd<int32_t>(f, 0x4cf4);
    s->seat = Rd<int>(f, kSeat), s->mood = Rd<int>(f, kMood), s->stamp = Rd<uint32_t>(f, kAiStamp), s->now_ms = GameMs();
    s->skip_byte = Rd<uint8_t>(f, kReaderSkipByte), s->skip_f = Rd<float>(f, kReaderSkip), s->skip_i = Rd<int32_t>(f, kReaderSkip);
    s->pre_active = Rd<uint8_t>(f, kPreSimActive), s->flags = Rd<uint8_t>(f, kUpdateFlags), s->pre_skip = Rd<uint8_t>(f, kPreSimSkip);
    SafeRead(f + kSteer, s->steer, sizeof s->steer);
    SafeRead(f + kAimPos, s->aim, sizeof s->aim);
    if (s->wbegin && s->wend >= s->wbegin && (s->wend - s->wbegin) % 16 == 0) {
        s->nweapons = static_cast<int>((s->wend - s->wbegin) / 16);
        for (int i = 0; i < s->nweapons && i < kMaxWeapons; ++i) {
            WeaponSnap& w = s->w[i];
            w.px = Rd<uintptr_t>(reinterpret_cast<uint8_t*>(s->wbegin), 16 * i);
            SafeRead(f + kWeaponInputs + 8 * i, w.in, sizeof w.in);
            if (!w.px) continue;
            uint8_t* wf = nullptr;
            FullObject(reinterpret_cast<uint8_t*>(w.px), &wf, w.cls, sizeof w.cls);
            // +0x500 is a pointer: the weapons tail (FUN_140f92a60) runs a weapon when +0x518 != 0 or (+0x500 && [+0x500]+8 != 0)
            const uintptr_t own = Rd<uintptr_t>(reinterpret_cast<uint8_t*>(w.px), kWeaponEnabledOwn);
            w.en_own = own ? Rd<int>(reinterpret_cast<uint8_t*>(own), 8, -1) : 0;
            w.en = Rd<uint8_t>(reinterpret_cast<uint8_t*>(w.px), kWeaponEnabled, 0xff);
            w.user = Rd<uintptr_t>(reinterpret_cast<uint8_t*>(w.px), 0x4f8);
            w.local_player = Rd<uint8_t>(reinterpret_cast<uint8_t*>(w.px), 0x519, 0xff), w.player = Rd<uint8_t>(reinterpret_cast<uint8_t*>(w.px), 0x51a, 0xff);
            w.state = Rd<int>(reinterpret_cast<uint8_t*>(w.px), 0x424, -1);
            w.raw_ok = SafeRead(reinterpret_cast<uint8_t*>(w.px) + kWeaponRawFrom, w.raw, sizeof w.raw);
            ReadWeaponDamage(w.px, &w.dmg);
        }
    }
    s->health = Rd<int16_t>(f, kHealth), s->health_max = Rd<int16_t>(f, kMaxHealth);
    s->destroyed = Rd<uint8_t>(f, kDestroyed), s->invulnerable = Rd<uint8_t>(f, kInvulnerable);
    s->is_destroyed = CallBool(f, kVtIsDestroyed);
    s->ai_seat = CallBool(f, kVtAiInSeat), s->has_ctrl = CallBool(f, kVtHasController);
    s->living = CallBool(f, kVtLivingDriver), s->dead = CallBool(f, kVtDeadDriver);
}

std::string Hex(uintptr_t v) {
    char b[24];
    snprintf(b, sizeof b, "\"0x%llx\"", static_cast<unsigned long long>(v));
    return b;
}
std::string Num(double v) {
    if (!std::isfinite(v)) return "null";
    char b[32];
    snprintf(b, sizeof b, "%.4g", v);
    return b;
}
std::string Vec(const float* v, int n) {
    std::string o = "[";
    for (int i = 0; i < n; ++i) o += (i ? "," : "") + Num(v[i]);
    return o + "]";
}
std::string Pos(const float* v) {  // world positions: centimetres (Num's 4 digits round 11724 to 1.172e+04)
    char b[96];
    snprintf(b, sizeof b, "[%.2f,%.2f,%.2f]", v[0], v[1], v[2]);
    return b;
}
std::string Tri(int v) { return v < 0 ? "null" : (v ? "true" : "false"); }

std::string ProbeJob(const fm::Target& t) {
    Drone d;
    std::string err;
    if (!Resolve(t, &d, &err)) return Error("fpv probe: " + err);
    Snapshot s;
    TakeSnapshot(d.full, &s);
    const fm::Attitude at = fm::AttitudeOf(s.m);
    float bf = 0, br = 0, bu = 0;
    fm::ToBody(s.m, s.vel, &bf, &br, &bu);
    float rico[3] = {};
    const bool have_rico = coords::PlayerPosition(rico);
    const float dx = s.m[12] - rico[0], dy = s.m[13] - rico[1], dz = s.m[14] - rico[2];
    uint64_t key = 0;
    std::string oid;
    if (live_objects::KeyOfLoaded(d.go, &key, nullptr)) {
        char b[24];
        const uint64_t o = pick_math::UserDataOfKey(key) ? key : pick_math::Oid48FromKey(key);
        snprintf(b, sizeof b, o >> 48 ? "%016llx" : "%012llx", static_cast<unsigned long long>(o));
        oid = b;
    }
    std::string o = "{\"ok\":true,\"npc\":" + std::to_string(d.npc) + ",\"oid\":" + (oid.empty() ? "null" : game_jobs::Quote(oid)) +
                    ",\"class\":" + game_jobs::Quote(d.cls) + ",\"drone\":" + (d.is_drone ? "true" : "false") + ",\"full\":" +
                    Hex(reinterpret_cast<uintptr_t>(d.full)) + ",\"go_off\":" + std::to_string(d.go - d.full);
    o += ",\"pos\":" + Vec(s.m + 12, 3) + ",\"matrix\":" + Vec(s.m, 16) + ",\"att\":{\"yaw\":" + Num(at.yaw) + ",\"pitch\":" + Num(at.pitch) +
         ",\"roll\":" + Num(at.roll) + "}";
    if (s.vel_ok) {
        o += ",\"vel\":" + Vec(s.vel, 3) + ",\"speed\":" + Num(std::sqrt(s.vel[0] * s.vel[0] + s.vel[1] * s.vel[1] + s.vel[2] * s.vel[2])) +
             ",\"vel_body\":{\"fwd\":" + Num(bf) + ",\"right\":" + Num(br) + ",\"up\":" + Num(bu) + "},\"ang_vel\":" + Vec(s.ang, 3);
    } else {
        o += ",\"vel\":null";
    }
    o += ",\"rico_dist\":" + (have_rico ? Num(std::sqrt(dx * dx + dy * dy + dz * dz)) : std::string("null"));
    o += ",\"avatar\":" + Hex(s.avatar) + ",\"pfx\":" + Hex(s.pfx) + ",\"pfx_114a\":" + std::to_string(s.pfx_114a) + ",\"pfx_1480\":" + Hex(s.pfx_1480) + ",\"act_type\":[" + std::to_string(s.act_type[0]) + "," + std::to_string(s.act_type[1]) + "]" + ",\"seat\":" + std::to_string(s.seat) + ",\"mood\":" + std::to_string(s.mood);
    o += ",\"ai_stamp\":" + std::to_string(s.stamp) + ",\"game_ms\":" + std::to_string(s.now_ms) + ",\"stamp_age_ms\":" +
         std::to_string(static_cast<int32_t>(static_cast<uint32_t>(s.now_ms) - s.stamp));
    o += ",\"reader\":{\"skip_4bcf\":" + std::to_string(s.skip_byte) + ",\"4d74_f\":" + Num(s.skip_f) + ",\"4d74_i\":" + std::to_string(s.skip_i) + "}";
    o += ",\"presim\":{\"40b\":" + std::to_string(s.pre_active) + ",\"flags_cc\":" + std::to_string(s.flags) + ",\"5098\":" +
         std::to_string(s.pre_skip) + ",\"p128\":" + Hex(s.pre_ptr) + "}";
    o += ",\"steer\":{\"raw_44c\":" + Vec(s.steer, kSteerCount) + ",\"collective\":" + Num(s.steer[0]) + ",\"yaw\":" + Num(s.steer[2]) +
         ",\"roll\":" + Num(s.steer[5]) + ",\"pitch\":" + Num(s.steer[6]) + "}";
    o += ",\"slots\":{\"is_destroyed\":" + Tri(s.is_destroyed) + ",\"ai_in_seat\":" + Tri(s.ai_seat) + ",\"has_controller\":" + Tri(s.has_ctrl) +
         ",\"living_driver\":" + Tri(s.living) + ",\"dead_driver\":" + Tri(s.dead) + "}";
    o += ",\"health\":" + std::to_string(s.health) + ",\"health_max\":" + std::to_string(s.health_max) + ",\"destroyed\":" +
         std::to_string(s.destroyed) + ",\"invulnerable\":" + std::to_string(s.invulnerable);
    o += ",\"aim\":" + Vec(s.aim, 3) + ",\"aim_obj\":" + Hex(s.aim_obj) + ",\"weapons_n\":" + std::to_string(s.nweapons) + ",\"weapons\":[";
    for (int i = 0; i < s.nweapons && i < kMaxWeapons; ++i) {
        const WeaponSnap& w = s.w[i];
        o += std::string(i ? "," : "") + "{\"px\":" + Hex(w.px) + ",\"class\":" + game_jobs::Quote(w.cls) + ",\"en_500\":" +
             std::to_string(w.en_own) + ",\"en_518\":" + std::to_string(w.en) + ",\"input\":" + Vec(w.in, 2) + ",\"user\":" + Hex(w.user) +
             ",\"local_player\":" + std::to_string(w.local_player) + ",\"player\":" + std::to_string(w.player) + ",\"state\":" + std::to_string(w.state);
        if (w.dmg.ok)
            o += ",\"tuning\":{\"at\":" + Hex(w.dmg.tuning) + ",\"bullet\":" + Hex(w.dmg.bullet) + ",\"fire_rate\":" + Num(w.dmg.rate) +
                 ",\"automatic\":" + std::to_string(w.dmg.automatic) + ",\"velocity\":" + Num(w.dmg.velocity) + ",\"range\":" +
                 Num(w.dmg.range) + ",\"magazine\":" + std::to_string(w.dmg.magazine) + ",\"player_dmg_veh_obj\":" + Vec(w.dmg.player, 3) +
                 ",\"ai_dmg_veh_obj\":" + Vec(w.dmg.ai, 3) + ",\"gravity_player_ai\":[" +
                 std::to_string(w.dmg.gravity[0]) + "," + std::to_string(w.dmg.gravity[1]) + "]}";
        if (w.raw_ok) {  // u32 words from +0x140 (diff two probes around `fpv fire` to find the shot counters / ammo)
            o += ",\"raw_from\":\"0x140\",\"raw\":[";
            for (size_t k = 0; k < kWeaponRawSize / 4; ++k) {
                uint32_t u = 0;
                memcpy(&u, w.raw + 4 * k, 4);
                char b[16];
                snprintf(b, sizeof b, "%s%u", k ? "," : "", u);
                o += b;
            }
            o += "]";
        }
        o += "}";
    }
    return o + "]}";
}

std::mutex g_stateLock;
State g_state;

void Publish(const State& s) {
    std::lock_guard<std::mutex> lock(g_stateLock);
    g_state = s;
}

// --- ini ----------------------------------------------------------------------------------------------------------

float IniFloat(const wchar_t* key, float def) {
    wchar_t path[MAX_PATH];
    const DWORD n = GetModuleFileNameW(nullptr, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return def;
    std::wstring ini(path, n);
    ini = ini.substr(0, ini.find_last_of(L"\\/") + 1) + L"jc3mod.ini";
    wchar_t buf[64] = {};
    GetPrivateProfileStringW(L"fpv", key, L"", buf, 64, ini.c_str());
    if (!buf[0]) return def;
    wchar_t* end = nullptr;
    const float v = std::wcstof(buf, &end);
    return end && end != buf && std::isfinite(v) ? v : def;
}

struct Tuning {
    fm::HoldGains hold;
    float range = 1500.0f;        // m from Rico: beyond it the link is lost and FPV ends
    float key_rate = 4.0f;        // key channels ramp per second
    float mouse_yaw = 800.0f;     // mouse counts per second for full yaw
    float mouse_tilt = 0.08f;     // gimbal degrees per mouse count
    float yaw_scale = 1.0f, pitch_scale = 1.0f, roll_scale = 1.0f, coll_scale = 1.0f;  // Fly mode stick scales
    bool fly_alt_hold = true;     // Fly: hold the height while the collective stick is centred (the airframe sinks in its flares)
    float yaw_kp = 0.05f;         // heading hold (Hold; Fly with the assist): yaw channel per degree of heading error
    bool fly_model = true;        // Fly = our drone model driving the body (fpv_math FlyModel); 0 = the airframe's own (stick channels)
    bool att_follow = true;       // the body is turned onto the model's attitude (angular velocity)
    fm::FlyFeel feel;
    float mouse_pitch_range = 60.0f;  // camera tilt range of the mouse (deg up / down from the mount tilt)
    float cam_tilt = 5.0f;        // Fly model: camera uptilt on the frame (deg; with the gimbal below it stays near level)
    float cam_stab = 0.9f;        // gimbal: share of the frame's pitch (W / S tilt) the camera cancels for good (0 = fixed to the frame)
    float cam_stab_roll = 0.8f;   // gimbal: share of the frame's roll (A / D) the camera cancels for good
    float cam_kick = 0.2f;        // gimbal: share of a tilt change that reaches the picture at once before it self-corrects
    float cam_return = 0.35f;     // s, how quickly the gimbal eases back after a kick
    float cam_smooth = 0.08f;     // s, how softly the camera follows the frame's tilt (gimbal lag)
    float boost_tilt = 58.0f;     // deg of tilt at full stick while Shift (pad LB) is held
};

Tuning ReadTuning() {
    Tuning t;
    fm::HoldGains& g = t.hold;
    g.kp_xy = IniFloat(L"hold_kp", g.kp_xy), g.kd_xy = IniFloat(L"hold_kd", g.kd_xy), g.max_xy = IniFloat(L"hold_max", g.max_xy);
    g.kp_z = IniFloat(L"hold_kp_z", g.kp_z), g.kd_z = IniFloat(L"hold_kd_z", g.kd_z), g.max_z = IniFloat(L"hold_max_z", g.max_z);
    g.sign_pitch = IniFloat(L"sign_pitch", g.sign_pitch), g.sign_roll = IniFloat(L"sign_roll", g.sign_roll);
    g.sign_coll = IniFloat(L"sign_coll", g.sign_coll);
    g.speed_xy = IniFloat(L"hold_speed", g.speed_xy), g.speed_z = IniFloat(L"hold_speed_z", g.speed_z);
    t.range = IniFloat(L"range", t.range), t.key_rate = IniFloat(L"key_rate", t.key_rate);
    t.mouse_yaw = IniFloat(L"mouse_yaw", t.mouse_yaw), t.mouse_tilt = IniFloat(L"mouse_tilt", t.mouse_tilt);
    t.yaw_scale = IniFloat(L"yaw_scale", t.yaw_scale), t.pitch_scale = IniFloat(L"pitch_scale", t.pitch_scale);
    t.roll_scale = IniFloat(L"roll_scale", t.roll_scale), t.coll_scale = IniFloat(L"coll_scale", t.coll_scale);
    t.fly_alt_hold = IniFloat(L"fly_alt_hold", 1.0f) != 0;
    t.yaw_kp = IniFloat(L"yaw_kp", t.yaw_kp);
    t.fly_model = IniFloat(L"fly_model", 1.0f) != 0;
    t.att_follow = IniFloat(L"att_follow", 1.0f) != 0;
    fm::FlyFeel& f = t.feel;
    f.max_tilt = fm::Clamp(IniFloat(L"max_tilt", f.max_tilt), 1.0f, 60.0f);
    f.tilt_rate = IniFloat(L"tilt_rate", f.tilt_rate), f.tilt_tau = IniFloat(L"tilt_tau", f.tilt_tau);
    f.return_tau = IniFloat(L"return_tau", f.return_tau), f.drag = IniFloat(L"drag", f.drag);
    f.climb = IniFloat(L"climb", f.climb), f.climb_tau = IniFloat(L"climb_tau", f.climb_tau), f.alt_kp = IniFloat(L"alt_kp", f.alt_kp);
    f.key_yaw_rate = IniFloat(L"key_yaw_rate", f.key_yaw_rate), f.mouse_yaw = IniFloat(L"mouse_yaw_deg", f.mouse_yaw);
    f.att_tau = IniFloat(L"att_tau", f.att_tau), f.resync = IniFloat(L"resync", f.resync);
    t.mouse_pitch_range = fm::Clamp(IniFloat(L"mouse_pitch_range", t.mouse_pitch_range), 0.0f, 89.0f);
    t.cam_tilt = fm::Clamp(IniFloat(L"cam_tilt", t.cam_tilt), -60.0f, 60.0f);
    t.cam_stab = fm::Clamp(IniFloat(L"cam_stab", t.cam_stab), 0.0f, 1.0f);
    t.cam_stab_roll = fm::Clamp(IniFloat(L"cam_stab_roll", t.cam_stab_roll), 0.0f, 1.0f);
    t.cam_smooth = fm::Clamp(IniFloat(L"cam_smooth", t.cam_smooth), 0.0f, 2.0f);
    t.cam_kick = fm::Clamp(IniFloat(L"cam_kick", t.cam_kick), 0.0f, 1.0f);
    t.cam_return = fm::Clamp(IniFloat(L"cam_return", t.cam_return), 0.02f, 5.0f);
    t.boost_tilt = fm::Clamp(IniFloat(L"boost_tilt", t.boost_tilt), 1.0f, 75.0f);
    return t;
}

// --- Rico (the LD fly camera's recipe, level_design.cpp: input off, abilities off, paused, god) ------------------------

constexpr uintptr_t kFireEvent = 0x1400719d0;                // void (const char* name, void* payload); game thread only
constexpr uintptr_t kGetLocalPlayerCharacter = 0x1407d5b00;  // CCharacter* ()
constexpr uintptr_t kGetAbilitiesHandler = 0x140cdf9e0;      // CAbilitiesHandler* () = CPlayer + 0x178
constexpr uintptr_t kAbilityEntry = 0x140c74c00;             // char* (handler + 0x18, u32* hash): {char unlocked; int force @ +4}
constexpr uintptr_t kGetVehicle = 0x1407d5d90;               // boost::shared_ptr<CVehicle> CCharacter::GetVehicle() const
constexpr uintptr_t kInputDeviceManager = 0x142e2b6f8;       // CInputDeviceManager*; HWND at +0x68
constexpr uintptr_t kUIManager = 0x142e2b700, kAnyActiveUITakesInput = 0x140f1ba10;
constexpr size_t kPlayerFromHandler = 0x178, kPlayerEnabledInput = 0x139d, kCharPaused = 0x2788, kCharVtInitTransform = 0x90;

bool Fire(const char* name, const char* payload = nullptr) {
    __try {
        reinterpret_cast<void (*)(const char*, void*)>(ExeAddress(kFireEvent))(name, const_cast<char*>(payload));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        LOG("fpv: event %s faulted", name);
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
        uintptr_t sp[2] = {0, 0};  // boost::shared_ptr<CVehicle> {px, pn}, returned through the second argument
        reinterpret_cast<void* (*)(const void*, void*)>(ExeAddress(kGetVehicle))(ch, sp);
        in = sp[0] != 0;
        if (sp[1]) {  // release GetVehicle's reference (sp_counted_base: use +8, weak +0xc, dispose vt+8, destroy vt+0x10)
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

bool PlaceRico(uint8_t* ch, float x, float y, float z, float heading) {
    alignas(16) float m[16];
    spawn_math::HeadingMatrix(x, y, z, heading + 180.0f, m);  // the character faces -Z of his matrix (teleport.cpp)
    __try {
        void** vt = *reinterpret_cast<void***>(ch + 8);
        reinterpret_cast<void (*)(void*, const float*)>(vt[kCharVtInitTransform / 8])(ch + 8, m);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

bool UiTakesInput() {
    __try {
        return reinterpret_cast<bool (*)(void*)>(ExeAddress(kAnyActiveUITakesInput))(*reinterpret_cast<void**>(ExeAddress(kUIManager)));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

HWND GameWindow() {
    __try {
        const uint8_t* m = *reinterpret_cast<const uint8_t* const*>(ExeAddress(kInputDeviceManager));
        return m ? *reinterpret_cast<HWND const*>(m + 0x68) : nullptr;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

bool GameHasFocus(HWND game) {
    HWND fg = GetForegroundWindow();
    if (!fg) return false;
    if (game && IsWindow(game)) return fg == game;
    DWORD pid = 0;
    GetWindowThreadProcessId(fg, &pid);
    return pid == GetCurrentProcessId();
}

struct Park {
    bool active = false, invulnerable = false, vulnerable = false;
    float pos[3] = {};
    // unpark: wait for the ground under Rico (his area streams back in once the camera is home)
    bool restoring = false;
    int hits = 0;
    float last_y = -1e9f;
    ULONGLONG since = 0;
} g_park;  // game thread only

void ParkRico() {
    g_park = Park{};
    coords::PlayerPosition(g_park.pos);
    g_park.invulnerable = toggles::Invulnerable();
    // [fpv] rico_vulnerable=1 (remote operator P5, FPV_drones.md §9): Rico stays a normal target while parked (god mode would also
    // stop heat and AI targeting); his death ends the flight
    g_park.vulnerable = IniFloat(L"rico_vulnerable", 0.0f) != 0;
    if (!g_park.vulnerable) toggles::SetInvulnerable(true);
    Fire("ply.input.disable");
    int n = 0;
    for (Ability& a : g_abilities) {
        a.ours = AbilityForce(a.hash) != 2;
        if (a.ours) Fire("ability.force.disable", a.name), ++n;
    }
    Fire("ply.pause");
    g_park.active = true;
    LOG("fpv: Rico parked at %.1f %.1f %.1f (input off, %d abilities off, paused, %s)", g_park.pos[0], g_park.pos[1], g_park.pos[2],
        n, g_park.vulnerable ? "vulnerable" : "invulnerable");
}

void ReassertPark(uint32_t frame) {
    bool input = false, paused = false;
    if (ReadPlayerFlags(&input, &paused)) {
        if (input) Fire("ply.input.disable");
        if (!paused) Fire("ply.pause");
    }
    if (frame % 120 == 0) {
        for (const Ability& a : g_abilities) {
            if (a.ours && AbilityForce(a.hash) != 2) Fire("ability.force.disable", a.name);
        }
    }
}

void ReleaseRico(const char* how) {
    for (Ability& a : g_abilities) {
        if (a.ours) Fire("ability.force.disable.clear", a.name);
        a.ours = false;
    }
    Fire("ply.input.enable");
    Fire("ply.unpause");
    toggles::SetInvulnerable(g_park.invulnerable);
    g_park.active = g_park.restoring = false;
    LOG("fpv: Rico released (%s): unpaused, input and abilities back", how);
}

// Unpark step (game thread): true when Rico is released. Waits for the terrain ray under him (twice, same height) or 20 s.
bool UnparkStep() {
    float gy = 0;
    bool ray = false;
    const bool ground = editor_ops::GroundNow(g_park.pos[0], g_park.pos[2], &gy, &ray);
    if (ground && ray) {
        g_park.hits = std::fabs(gy - g_park.last_y) < 0.5f ? g_park.hits + 1 : 1;
        g_park.last_y = gy;
    } else {
        g_park.hits = 0;
    }
    float cur[3];
    if (g_park.hits >= 2) {
        if (coords::PlayerPosition(cur) && gy > cur[1] - 0.2f) {  // the ground came back above his feet: stand him on it
            if (uint8_t* ch = LocalCharacter()) PlaceRico(ch, cur[0], gy + 0.5f, cur[2], 0.0f);
        }
        ReleaseRico("ground under him");
        return true;
    }
    if (GetTickCount64() - g_park.since > 20000) {
        ReleaseRico("ground wait timed out after 20 s");
        return true;
    }
    return false;
}

// --- user input (camera provider thread, once per rendered frame) ------------------------------------------------------

const GUID kIidDirectInput8W = {0xBF798031, 0x483A, 0x4DA2, {0xAA, 0x99, 0x5D, 0x64, 0xED, 0x36, 0x97, 0x00}};
const GUID kGuidSysMouse = {0x6F1D2B60, 0xD5A0, 0x11CF, {0xBF, 0xC7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00}};
const GUID kGuidXAxis = {0xA36D02E0, 0xC9F3, 0x11CF, {0xBF, 0xC7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00}};
const GUID kGuidYAxis = {0xA36D02E1, 0xC9F3, 0x11CF, {0xBF, 0xC7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00}};
const GUID kGuidZAxis = {0xA36D02E2, 0xC9F3, 0x11CF, {0xBF, 0xC7, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00}};
constexpr DWORD kOptional = 0x80000000;  // DIDFT_OPTIONAL

// Our own non-exclusive foreground DirectInput mouse (as level design's; the game's is non-exclusive background). Created lazily.
struct Mouse {
    IDirectInput8W* di = nullptr;
    IDirectInputDevice8W* dev = nullptr;
    bool tried = false, acquired = false, skip_next = false;
} g_mouse;

bool CreateMouse(HWND hwnd) {
    g_mouse.tried = true;
    HRESULT hr = Proxy_DirectInput8Create(GetModuleHandleW(nullptr), DIRECTINPUT_VERSION, kIidDirectInput8W,
                                          reinterpret_cast<void**>(&g_mouse.di), nullptr);
    if (FAILED(hr) || !g_mouse.di) return LOG("fpv: DirectInput8Create failed (0x%08lx); no mouse", static_cast<unsigned long>(hr)), false;
    hr = g_mouse.di->CreateDevice(kGuidSysMouse, &g_mouse.dev, nullptr);
    if (FAILED(hr)) return LOG("fpv: CreateDevice(SysMouse) failed (0x%08lx)", static_cast<unsigned long>(hr)), false;
    static DIOBJECTDATAFORMAT objs[7] = {
        {&kGuidXAxis, 0, DIDFT_ANYINSTANCE | DIDFT_AXIS | kOptional, 0},  {&kGuidYAxis, 4, DIDFT_ANYINSTANCE | DIDFT_AXIS | kOptional, 0},
        {&kGuidZAxis, 8, DIDFT_ANYINSTANCE | DIDFT_AXIS | kOptional, 0},  {nullptr, 12, DIDFT_ANYINSTANCE | DIDFT_BUTTON | kOptional, 0},
        {nullptr, 13, DIDFT_ANYINSTANCE | DIDFT_BUTTON | kOptional, 0},   {nullptr, 14, DIDFT_ANYINSTANCE | DIDFT_BUTTON | kOptional, 0},
        {nullptr, 15, DIDFT_ANYINSTANCE | DIDFT_BUTTON | kOptional, 0},
    };
    static DIDATAFORMAT fmt = {sizeof(DIDATAFORMAT), sizeof(DIOBJECTDATAFORMAT), DIDF_RELAXIS, sizeof(DIMOUSESTATE), 7, objs};
    hr = g_mouse.dev->SetDataFormat(&fmt);
    if (SUCCEEDED(hr)) hr = g_mouse.dev->SetCooperativeLevel(hwnd, DISCL_NONEXCLUSIVE | DISCL_FOREGROUND);
    if (FAILED(hr)) {
        LOG("fpv: mouse SetDataFormat / SetCooperativeLevel failed (0x%08lx)", static_cast<unsigned long>(hr));
        g_mouse.dev->Release();
        g_mouse.dev = nullptr;
        return false;
    }
    LOG("fpv: own DirectInput mouse created (non-exclusive, foreground)");
    return true;
}

void ReadMouse(HWND game, bool focus, float* dx, float* dy, float* wheel, bool btn[2]) {
    *dx = *dy = *wheel = 0;
    btn[0] = btn[1] = false;
    if (!focus) {
        g_mouse.acquired = false, g_mouse.skip_next = true;
        return;
    }
    if (!g_mouse.tried && !CreateMouse(game ? game : GetForegroundWindow())) return;
    if (!g_mouse.dev) return;
    if (!g_mouse.acquired) {
        if (SUCCEEDED(g_mouse.dev->Acquire())) g_mouse.acquired = true, g_mouse.skip_next = true;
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
    *dx = static_cast<float>(s.lX), *dy = static_cast<float>(s.lY), *wheel = static_cast<float>(s.lZ) / 120.0f;
    btn[0] = (s.rgbButtons[0] & 0x80) != 0, btn[1] = (s.rgbButtons[1] & 0x80) != 0;
}

// XInput pad, loaded on first use (never in DllMain). Pad 0 only.
struct PadState {
    bool ok = false;
    float lx = 0, ly = 0, rx = 0, ry = 0, lt = 0, rt = 0;
    WORD buttons = 0;
};
using PFN_XInputGetState = DWORD(WINAPI*)(DWORD, XINPUT_STATE*);
PFN_XInputGetState g_xinput = nullptr;
bool g_xinputTried = false;

float Stick(SHORT v, SHORT dead) {
    const float f = v < 0 ? v / 32768.0f : v / 32767.0f;
    const float d = dead / 32767.0f;
    if (std::fabs(f) < d) return 0;
    return (f - (f > 0 ? d : -d)) / (1 - d);
}

PadState ReadPad() {
    PadState p;
    if (!g_xinputTried) {
        g_xinputTried = true;
        HMODULE m = LoadLibraryW(L"xinput1_4.dll");
        if (!m) m = LoadLibraryW(L"xinput9_1_0.dll");
        if (m) g_xinput = reinterpret_cast<PFN_XInputGetState>(GetProcAddress(m, "XInputGetState"));
        LOG("fpv: XInput %s", g_xinput ? "loaded (pad 0)" : "not available (keys + mouse only)");
    }
    XINPUT_STATE s{};
    if (!g_xinput || g_xinput(0, &s) != ERROR_SUCCESS) return p;
    p.ok = true;
    p.lx = Stick(s.Gamepad.sThumbLX, XINPUT_GAMEPAD_LEFT_THUMB_DEADZONE), p.ly = Stick(s.Gamepad.sThumbLY, XINPUT_GAMEPAD_LEFT_THUMB_DEADZONE);
    p.rx = Stick(s.Gamepad.sThumbRX, XINPUT_GAMEPAD_RIGHT_THUMB_DEADZONE), p.ry = Stick(s.Gamepad.sThumbRY, XINPUT_GAMEPAD_RIGHT_THUMB_DEADZONE);
    p.lt = s.Gamepad.bLeftTrigger > XINPUT_GAMEPAD_TRIGGER_THRESHOLD ? s.Gamepad.bLeftTrigger / 255.0f : 0;
    p.rt = s.Gamepad.bRightTrigger > XINPUT_GAMEPAD_TRIGGER_THRESHOLD ? s.Gamepad.bRightTrigger / 255.0f : 0;
    p.buttons = s.Gamepad.wButtons;
    return p;
}

bool Key(int vk) { return (GetAsyncKeyState(vk) & 0x8000) != 0; }

// --- session ------------------------------------------------------------------------------------------------------

enum Phase { kIdle = 0, kActive, kRestoring };
const char* const kPhaseNames[] = {"idle", "active", "restoring"};

struct Session {
    uint8_t* full = nullptr;
    uint8_t* go = nullptr;
    uintptr_t count = 0;
    int npc = -1;
    fm::Mount mount;
    FlyMode mode = FlyMode::Fly;
    bool control = false;
    ULONGLONG start = 0;
    Tuning tune;
};

SRWLOCK g_sesLock = SRWLOCK_INIT;
Session g_ses;                           // under g_sesLock
std::atomic<int> g_phase{kIdle};
std::atomic<bool> g_camOn{false}, g_ctlOn{false};
std::atomic<uint8_t*> g_drone{nullptr};  // the controlled drone (slot +0x170 compares against it)
std::atomic<bool> g_exitReq{false}, g_modeToggle{false}, g_boomReq{false};  // keys -> tick (boom = F / pad B, Kamikaze mode)
std::atomic<unsigned long long> g_slotCalls{0}, g_ticks{0};
std::atomic<unsigned long long> g_fireFrames{0};  // FPV-4 evidence: frames in which +0x4c04 (primary fire input) was set before the weapons tail
std::atomic<bool> g_slotFault{false};
std::atomic<bool> g_lingering{false};    // after a detonation: the camera holds on the blast (FPV-5)
char g_lastEnd[96] = "";                 // why the last session ended (game thread writes, status reads)

Session Ses() {
    AcquireSRWLockShared(&g_sesLock);
    const Session s = g_ses;
    ReleaseSRWLockShared(&g_sesLock);
    return s;
}

// Inputs: the user's (camera provider, per rendered frame), scripted (`fpv input`), and the channels sent (tick -> slot +0x170).
struct Inputs {
    fm::Channels user;
    fm::Channels stick;        // Fly model: raw keys / pad (pitch, roll, collective), not ramped (the model smooths)
    float yaw_accum = 0;       // Fly model: heading change from the mouse since the last tick, degrees (tick consumes)
    float yaw_key = 0;         // Fly model: Q / E / pad right X, -1..1 (x key_yaw_rate)
    float model_yaw = 0, model_tilt_p = 0, model_tilt_r = 0;  // Fly model attitude for the camera (tick writes)
    bool model_on = false;
    float gimbal = 0;          // extra camera tilt from the mouse / right stick, degrees
    bool fire = false;
    bool boost = false;        // Shift / pad LB: Fly model max tilt = boost_tilt
    bool script = false;
    fm::Channels scripted;
    ULONGLONG script_until = 0;  // 0 = until cleared
    bool fire_script = false;  // `fpv fire` (FPV-4)
    ULONGLONG fire_until = 0;  // 0 = until `fpv fire off`
    fm::Channels cmd;          // what the drone gets this frame
    bool cmd_fire = false;
    float aim[3] = {};         // aim point written to +0x4c34 (tick)
    bool aim_fixed = false;    // `fpv aim X Y Z`: the gun aims at aim_point instead of the camera centre
    float aim_point[3] = {};
    float aim_dist = -1;       // m from the camera, -1 = no hit within range
    float cam[16] = {};        // camera matrix written last frame
    bool cam_valid = false;
};
SRWLOCK g_inLock = SRWLOCK_INIT;
Inputs g_in;

// --- CActionMap shim -----------------------------------------------------------------------------------------------
// The helicopter reader calls the map through its vtable: +0x30 IsClicked, +0x38 IsPressed, +0x40 IsReleased, +0x48 GetValue,
// +0x50 GetTimePressed, +0x70 ForceSetPressed (FPV_drones.md §2.3, May CActionMap order). Values come from g_vals (one drone, written
// in our slot +0x170 right before the reader runs).
float g_vals[fm::kActions], g_prev[fm::kActions];
bool Valid(int a) { return a >= 0 && a < fm::kActions; }
void* ShimDtor(void* self, unsigned) { return self; }
void ShimNop(void*) {}
bool ShimTrue(void*) { return true; }
bool ShimIsClicked(void*, int a) { return Valid(a) && g_vals[a] != 0 && g_prev[a] == 0; }
bool ShimIsPressed(void*, int a) { return a == fm::kActHeliAiTargetAlt || (Valid(a) && g_vals[a] != 0); }
bool ShimIsReleased(void*, int a) { return Valid(a) && g_vals[a] == 0 && g_prev[a] != 0; }
float ShimGetValue(void*, int a) { return Valid(a) ? g_vals[a] : 0.0f; }
float ShimZeroF(void*, int) { return 0.0f; }
void ShimForce(void*, int, float) {}
uint64_t ShimZero() { return 0; }

struct ShimMap {
    const void* const* vt;
};
const void* g_mapVt[32] = {
    reinterpret_cast<const void*>(&ShimDtor),       reinterpret_cast<const void*>(&ShimNop),        // dtor, Update
    reinterpret_cast<const void*>(&ShimNop),        reinterpret_cast<const void*>(&ShimNop),        // Reset, ResetAll
    reinterpret_cast<const void*>(&ShimNop),        reinterpret_cast<const void*>(&ShimTrue),       // SetEnabled, IsEnabled
    reinterpret_cast<const void*>(&ShimIsClicked),  reinterpret_cast<const void*>(&ShimIsPressed),  // +0x30, +0x38
    reinterpret_cast<const void*>(&ShimIsReleased), reinterpret_cast<const void*>(&ShimGetValue),   // +0x40, +0x48
    reinterpret_cast<const void*>(&ShimZeroF),      reinterpret_cast<const void*>(&ShimZeroF),      // +0x50, +0x58
    reinterpret_cast<const void*>(&ShimZeroF),      reinterpret_cast<const void*>(&ShimForce),      // +0x60, +0x68
    reinterpret_cast<const void*>(&ShimForce),      reinterpret_cast<const void*>(&ShimForce),      // +0x70, +0x78
};
ShimMap g_map = {g_mapVt};

// --- per-instance vtable (FPV_drones.md §2.3) ------------------------------------------------------------------------

constexpr uintptr_t kReader = 0x141060e90;        // CHelicopter::UpdateVehicleInputsFromActionMap (vt +0x178)
constexpr uintptr_t kWeaponsTail = 0x140f92a60;   // weapons update (aim +0x4c34, inputs +0x4c04; runs when vt+0x228 is true)
constexpr uintptr_t kHeliPreSim = 0x140f8bc30;    // the helicopter's own slot +0x170 (engine power / damage pre-sim)
constexpr size_t kVtSlot170 = 0x170;
uintptr_t g_origVt = 0;                           // the drone's own primary vtable while ours is installed
using PFN_Slot170 = void (*)(uint8_t*, void*);

bool OurTrue(uint8_t*) { return true; }
bool OurFalse(uint8_t*) { return false; }

// Where our slot faulted (logged by the tick): code, rip, the accessed address, exe return addresses found on the stack.
struct SlotFault {
    uint32_t code = 0;
    uintptr_t rip = 0, access = 0, stack[8] = {};
    int nstack = 0;
} g_slotFaultInfo;

int CaptureSlotFault(EXCEPTION_POINTERS* ep) {
    SlotFault f;
    f.code = ep->ExceptionRecord->ExceptionCode;
    f.rip = reinterpret_cast<uintptr_t>(ep->ExceptionRecord->ExceptionAddress);
    if (ep->ExceptionRecord->NumberParameters >= 2) f.access = ep->ExceptionRecord->ExceptionInformation[1];
    const uintptr_t lo = ExeAddress(0x140001000), hi = ExeAddress(0x142200000);
    const uintptr_t* sp = reinterpret_cast<const uintptr_t*>(ep->ContextRecord->Rsp);
    for (int i = 0; i < 256 && f.nstack < 8; ++i)
        if (sp[i] >= lo && sp[i] < hi) f.stack[f.nstack++] = sp[i] - lo + 0x140001000;
    g_slotFaultInfo = f;
    return EXCEPTION_EXECUTE_HANDLER;
}

// Our slot +0x170, one call per drone pre-sim (FUN_141064920; maybe a worker thread): only touches the drone and our own data.
bool ControlFrame(uint8_t* d, void* ctx) {
    __try {
        if (reinterpret_cast<bool (*)(uint8_t*)>(Slot(d, kVtIsDestroyed))(d)) {
            reinterpret_cast<PFN_Slot170>(ExeAddress(kHeliPreSim))(d, ctx);
            return true;
        }
        AcquireSRWLockShared(&g_inLock);
        const fm::Channels c = g_in.cmd;
        const bool fire = g_in.cmd_fire;
        ReleaseSRWLockShared(&g_inLock);
        memcpy(g_prev, g_vals, sizeof g_vals);
        fm::ActionValues(c, fire, false, g_vals);
        *reinterpret_cast<uint32_t*>(d + kAiStamp) = static_cast<uint32_t>(GameMs());  // the reader's "AI input is fresh" guard
        reinterpret_cast<void (*)(uint8_t*, void*)>(ExeAddress(kReader))(d, &g_map);
        const fm::Steering st = fm::SteeringOf(g_vals);  // the same values directly (the reader has early-outs)
        *reinterpret_cast<float*>(d + kSteer) = st.collective;
        *reinterpret_cast<float*>(d + kSteer + 0x08) = st.yaw;
        *reinterpret_cast<float*>(d + kSteer + 0x14) = st.roll;
        *reinterpret_cast<float*>(d + kSteer + 0x18) = st.pitch;
        if (*reinterpret_cast<float*>(d + kWeaponInputs) != 0.0f) ++g_fireFrames;
        reinterpret_cast<PFN_Slot170>(ExeAddress(kWeaponsTail))(d, ctx);
        reinterpret_cast<PFN_Slot170>(ExeAddress(kHeliPreSim))(d, ctx);
        ++g_slotCalls;
        return true;
    } __except (CaptureSlotFault(GetExceptionInformation())) {
        return false;
    }
}

void FpvSlot170(uint8_t* d, void* ctx) {
    if (d == g_drone.load() && g_ctlOn.load() && ControlFrame(d, ctx)) return;
    if (d == g_drone.load() && g_ctlOn.load()) {  // faulted: hand the drone back to its own update
        g_ctlOn = false;
        g_slotFault = true;
    }
    if (g_origVt) reinterpret_cast<PFN_Slot170>(reinterpret_cast<uintptr_t*>(g_origVt)[kVtSlot170 / 8])(d, ctx);
}

// Game thread (post-sim job): our table copy on this drone. False + *why when it is not the drone class / not readable.
bool InstallControl(uint8_t* full, std::string* why) {
    const uintptr_t vt = Rd<uintptr_t>(full, 0);
    if (vt == OurVt()) return true;
    if (vt != ExeAddress(kDroneVtable)) return *why = "not a CUnmanedQuadcopterDrone (primary vtable differs)", false;
    int n = 0;
    for (uintptr_t f = 0; n < kVtMax && SafeRead(reinterpret_cast<void*>(vt + 8 * n), &f, 8) && InExeCode(f); ++n) {
    }
    if (n < kVtMinSlots || n >= kVtMax) return *why = "vtable length " + std::to_string(n) + " out of range", false;
    memset(g_vt, 0, sizeof g_vt);
    if (!SafeRead(reinterpret_cast<void*>(vt - 8), g_vt, 8 * (1 + static_cast<size_t>(n)))) return *why = "vtable not readable", false;
    g_vtSlots = n;
    g_origVt = vt;
    g_vt[1 + kVtSlot170 / 8] = reinterpret_cast<uintptr_t>(&FpvSlot170);
    g_vt[1 + kVtHasController / 8] = reinterpret_cast<uintptr_t>(&OurTrue);  // weapons + "has a controller"
    g_vt[1 + kVtLivingDriver / 8] = reinterpret_cast<uintptr_t>(&OurTrue);   // engine power (heli pre-sim), nitro
    g_vt[1 + kVtDeadDriver / 8] = reinterpret_cast<uintptr_t>(&OurFalse);    // the reader's dead-driver early-out
    if (n > static_cast<int>(kVtOutOfControl / 8))
        g_vt[1 + kVtOutOfControl / 8] = reinterpret_cast<uintptr_t>(&OurFalse);  // never "out of control" while flown (gun + inputs)
    memset(g_vals, 0, sizeof g_vals);
    memset(g_prev, 0, sizeof g_prev);
    g_drone = full;
    for (auto& e : g_mapVt) {
        if (!e) e = reinterpret_cast<const void*>(&ShimZero);  // slots past ForceSetReleased: answer 0
    }
    uintptr_t ours = OurVt();
    if (!SafeRead(&ours, full, 8)) return *why = "vtable pointer not writable", false;  // SafeRead = guarded memcpy (dst = object)
    g_ctlOn = true;
    LOG("fpv: control on: drone %p vtable %p (%d slots) -> our copy (slots +0x170 +0x228 +0x230 +0x238 +0x318)", full, reinterpret_cast<void*>(vt), n);
    return true;
}

// Game thread: the drone's own vtable back (only if ours is installed and the object is still alive).
void RemoveControl(uint8_t* full, bool alive) {
    g_ctlOn = false;
    if (alive && full && g_origVt && Rd<uintptr_t>(full, 0) == OurVt()) {
        uintptr_t orig = g_origVt;
        SafeRead(&orig, full, 8);
        LOG("fpv: control off: drone %p vtable restored", full);
    }
    g_drone = nullptr;
}

// --- camera provider (camera.cpp's UpdateRender hook, once per rendered frame) ----------------------------------------

LARGE_INTEGER g_qpf = {};
double Now() {
    LARGE_INTEGER t;
    if (!g_qpf.QuadPart) QueryPerformanceFrequency(&g_qpf);
    QueryPerformanceCounter(&t);
    return static_cast<double>(t.QuadPart) / static_cast<double>(g_qpf.QuadPart);
}

// Camera provider only (render thread): per-frame smoothing of the 30 Hz sim samples.
struct RenderSmooth {
    bool valid = false;
    float raw[3] = {}, vel[3] = {};  // last body position the sim wrote, velocity between the last two samples
    double t_raw = 0;
    float tp = 0, tr = 0;            // tilt shown (eases toward the model's)
    fm::Gimbal gp, gr;               // the camera gimbal's kick / self-correction (pitch, roll)
};
RenderSmooth g_render;
float g_camTilt = 0;  // the gimbal's pitch share shown last frame (deg, status)
std::atomic<bool> g_renderReset{false};  // session start / end -> the provider drops its state

struct Edge {
    bool prev = false;
    bool Rise(bool now) {
        const bool r = now && !prev;
        prev = now;
        return r;
    }
};
Edge g_keyH, g_keyEnd, g_keyF, g_padY, g_padBack, g_padB;
fm::Channels g_keys;  // ramped key channels (provider thread)

void SampleInput(float dt, const Session& s) {
    const HWND game = GameWindow();
    const bool focus = GameHasFocus(game);
    fm::Channels want;
    float dx = 0, dy = 0, wheel = 0;
    bool btn[2] = {false, false};
    if (focus) {
        want.pitch = (Key('W') ? 1.0f : 0.0f) - (Key('S') ? 1.0f : 0.0f);
        want.roll = (Key('D') ? 1.0f : 0.0f) - (Key('A') ? 1.0f : 0.0f);
        want.yaw = (Key('E') ? 1.0f : 0.0f) - (Key('Q') ? 1.0f : 0.0f);
        want.collective = (Key(VK_SPACE) ? 1.0f : 0.0f) - (Key(VK_LCONTROL) || Key(VK_CONTROL) ? 1.0f : 0.0f);
        if (g_keyH.Rise(Key('H'))) g_modeToggle = true;
        if (g_keyEnd.Rise(Key(VK_END) || Key(VK_BACK))) g_exitReq = true;
        if (g_keyF.Rise(Key('F'))) g_boomReq = true;
    }
    ReadMouse(game, focus, &dx, &dy, &wheel, btn);
    const float rate = s.tune.key_rate;
    g_keys.pitch = fm::Ramp(g_keys.pitch, want.pitch, rate, dt), g_keys.roll = fm::Ramp(g_keys.roll, want.roll, rate, dt);
    g_keys.yaw = fm::Ramp(g_keys.yaw, want.yaw, rate, dt), g_keys.collective = fm::Ramp(g_keys.collective, want.collective, rate, dt);
    fm::Channels u = g_keys;
    if (dt > 1e-4f && s.tune.mouse_yaw > 0) u.yaw += dx / (dt * s.tune.mouse_yaw);
    fm::Channels raw = want;  // Fly model: keys as they are (W+A = both)
    float yaw_key = want.yaw;
    float tilt = -dy * s.tune.mouse_tilt;
    bool fire = btn[0];
    bool boost = focus && (Key(VK_SHIFT) || Key(VK_LSHIFT));
    const PadState p = focus ? ReadPad() : PadState{};
    if (p.ok) {
        u.pitch += p.ly, u.roll += p.lx, u.yaw += p.rx, u.collective += p.rt - p.lt;
        raw.pitch += p.ly, raw.roll += p.lx, raw.collective += p.rt - p.lt, yaw_key += p.rx;
        tilt += p.ry * 60.0f * dt;
        fire = fire || (p.buttons & XINPUT_GAMEPAD_RIGHT_SHOULDER);
        boost = boost || (p.buttons & XINPUT_GAMEPAD_LEFT_SHOULDER);
        if (g_padY.Rise((p.buttons & XINPUT_GAMEPAD_Y) != 0)) g_modeToggle = true;
        if (g_padBack.Rise((p.buttons & XINPUT_GAMEPAD_BACK) != 0)) g_exitReq = true;
        if (g_padB.Rise((p.buttons & XINPUT_GAMEPAD_B) != 0)) g_boomReq = true;
    }
    u.pitch = fm::Clamp1(u.pitch), u.roll = fm::Clamp1(u.roll), u.yaw = fm::Clamp1(u.yaw), u.collective = fm::Clamp1(u.collective);
    raw.pitch = fm::Clamp1(raw.pitch), raw.roll = fm::Clamp1(raw.roll), raw.collective = fm::Clamp1(raw.collective);
    AcquireSRWLockExclusive(&g_inLock);
    g_in.user = u;
    g_in.stick = raw;
    g_in.yaw_key = fm::Clamp1(yaw_key);
    g_in.yaw_accum += dx * s.tune.feel.mouse_yaw + fm::Clamp1(yaw_key) * s.tune.feel.key_yaw_rate * dt;  // per frame (smooth turns)
    g_in.gimbal = fm::Clamp(g_in.gimbal + tilt, -s.tune.mouse_pitch_range, s.tune.mouse_pitch_range);
    g_in.fire = fire;
    g_in.boost = boost;
    ReleaseSRWLockExclusive(&g_inLock);
}

bool ReadMatrix(const uint8_t* full, float m[16]) { return SafeRead(full + kMatrix, m, 16 * sizeof(float)); }

bool CameraProvider(float dt, float m[16], float* fov) {
    if (!g_camOn.load()) return false;
    if (UiTakesInput()) {  // a menu / the PDA owns the screen (level design's rule): no camera write, no input
        g_mouse.skip_next = true;
        return false;
    }
    const Session s = Ses();
    float body[16];
    if (!s.full || !Alive(s.count) || !ReadMatrix(s.full, body) || !std::isfinite(body[12]) || !std::isfinite(body[5])) {
        if (!g_lingering.load()) return false;
        AcquireSRWLockShared(&g_inLock);  // the drone is gone mid-blast: hold the last picture
        const bool ok = g_in.cam_valid;
        memcpy(m, g_in.cam, 16 * sizeof(float));
        ReleaseSRWLockShared(&g_inLock);
        *fov = s.mount.fov;
        return ok;
    }
    if (g_ctlOn.load()) SampleInput(dt, s);
    AcquireSRWLockShared(&g_inLock);
    const float gimbal = g_in.gimbal;
    const bool model_on = g_in.model_on;
    const float my = g_in.model_yaw + g_in.yaw_accum, mp = g_in.model_tilt_p, mr = g_in.model_tilt_r;  // + turn not yet ticked
    ReleaseSRWLockShared(&g_inLock);
    // The sim (and so the body matrix and the model) steps at 30 Hz while frames come at up to 165 / s (round 7 user flight: "choppy"):
    // the position is extrapolated from the last sim sample with the sampled velocity, the tilt eases toward the model's.
    const double now = Now();
    RenderSmooth& r = g_render;
    if (g_renderReset.exchange(false)) r = RenderSmooth{};
    if (!r.valid || body[12] != r.raw[0] || body[13] != r.raw[1] || body[14] != r.raw[2]) {
        const double span = now - r.t_raw;
        for (int i = 0; i < 3; ++i) {
            r.vel[i] = r.valid && span > 1e-3 && span < 0.2 ? static_cast<float>((body[12 + i] - r.raw[i]) / span) : 0.0f;
            r.raw[i] = body[12 + i];
        }
        r.t_raw = now;
        if (!r.valid) r.tp = mp, r.tr = mr;
        r.valid = true;
    }
    const float age = static_cast<float>(std::min(now - r.t_raw, 0.05));
    for (int i = 0; i < 3; ++i) body[12 + i] = r.raw[i] + r.vel[i] * age;
    float seat[16];  // the real body (extrapolated position): the camera sits on it, so fast turns cannot swing rotors past it
    memcpy(seat, body, sizeof seat);
    const float tau = std::max(s.tune.cam_smooth, 0.035f);  // gimbal lag (never below the 30 Hz step smoothing)
    const float k = dt > 0 ? 1.0f - std::exp(-dt / tau) : 1.0f;
    r.tp += (mp - r.tp) * k, r.tr += (mr - r.tr) * k;
    if (model_on && !fm::Stabilized(s.mount, false)) {  // Fly model: the camera sits on the model's attitude at the body's position
        float mb[16];
        // gimbal (user 2026-10-25: "the camera should act as if on a gimbal"): only (1 - cam_stab) of the frame's pitch and
        // (1 - cam_stab_roll) of its roll reach the picture; mouse Y still tilts the camera on top (CameraMatrix gimbal)
        const float cp = fm::GimbalStep(&r.gp, r.tp, 1.0f - s.tune.cam_stab, s.tune.cam_kick, s.tune.cam_return, dt);
        const float cr = fm::GimbalStep(&r.gr, r.tr, 1.0f - s.tune.cam_stab_roll, s.tune.cam_kick, s.tune.cam_return, dt);
        g_camTilt = cp;
        fm::BodyMatrix(my, -cp, cr, body + 12, mb);
        memcpy(body, mb, 12 * sizeof(float));
        body[3] = body[7] = body[11] = 0;
    }
    fm::CameraMatrix(body, s.mount, gimbal, m, fm::Stabilized(s.mount, s.mode == FlyMode::Hold), seat);
    *fov = s.mount.fov;
    AcquireSRWLockExclusive(&g_inLock);
    memcpy(g_in.cam, m, sizeof g_in.cam);
    g_in.cam_valid = true;
    ReleaseSRWLockExclusive(&g_inLock);
    return true;
}

// --- session end / tick (game thread) --------------------------------------------------------------------------------

void GunsOn(uint8_t* full);
void GunsOff(bool alive);

void EndSession(const char* why) {
    const Session s = Ses();
    const bool alive = s.full && Alive(s.count);
    GunsOff(alive);
    remote_operator::Clear();  // after a detonation only now: the blast's kills go to the drone's driver (Rico) as in a vanilla vehicle
    RemoveControl(s.full, alive);
    g_camOn = false;
    g_lingering = false;
    strncpy_s(g_lastEnd, why, _TRUNCATE);
    AcquireSRWLockExclusive(&g_sesLock);
    g_ses.full = g_ses.go = nullptr;
    g_ses.count = 0;
    g_ses.control = false;
    ReleaseSRWLockExclusive(&g_sesLock);
    AcquireSRWLockExclusive(&g_inLock);
    g_in.script = false;
    g_in.fire_script = false;
    g_in.cmd = fm::Channels{};
    g_in.cmd_fire = false;
    g_in.gimbal = 0;
    g_in.cam_valid = false;
    ReleaseSRWLockExclusive(&g_inLock);
    g_park.restoring = true;
    g_park.since = GetTickCount64();
    g_phase = kRestoring;
    Publish(State{});
    LOG("fpv: session ended (%s); camera back on Rico, waiting for his ground", why);
}

fm::HoldState g_hold;      // game thread
fm::AltAssist g_alt;       // game thread (Fly altitude assist)
float g_groundY = NAN;     // game thread: terrain height under the drone (every few frames)
float g_prevSpeed = 0;     // game thread: last tick's speed (kamikaze contact)
ULONGLONG g_lingerUntil = 0;  // after a detonation: the camera stays on the blast until then (game thread writes)
ULONGLONG g_modeSince = 0;    // game thread: when the current mode started (kamikaze arming)
FlyMode g_lastMode = FlyMode::Fly;
fm::YawHold g_yawHold;        // game thread
fm::FlyModel g_fly;           // game thread (Fly model)
unsigned g_flyResyncs = 0;
float g_flyDv = 0, g_flyDvMax = 0;  // m/s: body velocity vs the model's last write, this tick / max this session (bump rule evidence)
uint8_t* g_boomDrone = nullptr;  // the drone just killed (destroyed check while lingering)
bool g_boomChecked = false;
char g_lastTrigger[200] = "";    // what fired the last detonation (status)
float g_stuckTimer = 0;          // kamikaze stuck rule (game thread)

// --- gun (FPV-4) --------------------------------------------------------------------------------------------------

constexpr uintptr_t kPhysicsSystem = 0x142edc120;  // CPhysicsSystem*
constexpr uintptr_t kCastRay = 0x140286740;        // bool (this, CRay3*, float min, float max, info*, filter*, uint flags, int layer)
constexpr uintptr_t kRayInfoCtor = 0x1401d95a0;    // CCastRayInfo::CCastRayInfo (0x48 bytes; live_objects' pick uses the same)
constexpr size_t kInfoFraction = 0x14, kInfoObjectId = 0x18, kInfoBodyId = 0x30, kPfxBodyId = 0x40;
constexpr int kQueryLayer = 21;                    // the player's aim query layer (jc3vr PhysicsSystem::QUERY_LAYER)
constexpr float kAimRange = 600.0f, kAimStart = 0.5f;

// One engine ray (game thread, post-sim) from `o` along unit `d`; the drone's own body is skipped (up to 3 restarts). Distance from
// `o` of the first hit, -1 = none; *key = the hit's SObjectID (0 = terrain / static collision).
float CastAim(const float o[3], const float d[3], float max_dist, uint32_t own_body, uint64_t* key = nullptr) {
    float skipped = 0, range = max_dist;
    float org[3] = {o[0], o[1], o[2]};
    for (int attempt = 0; attempt < 3; ++attempt) {
        alignas(16) float ray[8] = {org[0], org[1], org[2], d[0], d[1], d[2], 0, 0};
        alignas(16) uint8_t info[0x80] = {};
        bool hit = false;
        float frac = 0;
        uint32_t body = 0;
        uint64_t id = 0;
        __try {
            void* physics = *reinterpret_cast<void**>(ExeAddress(kPhysicsSystem));
            if (!physics) return -1;
            reinterpret_cast<void* (*)(void*)>(ExeAddress(kRayInfoCtor))(info);
            hit = reinterpret_cast<bool (*)(void*, const float*, float, float, void*, void*, unsigned, int)>(ExeAddress(kCastRay))(
                physics, ray, 0.0f, range, info, nullptr, 0, kQueryLayer);
            frac = *reinterpret_cast<float*>(info + kInfoFraction);
            body = *reinterpret_cast<uint32_t*>(info + kInfoBodyId);
            id = *reinterpret_cast<uint64_t*>(info + kInfoObjectId);
            reinterpret_cast<void (*)(void*, void*)>((*reinterpret_cast<void***>(info))[1])(info, nullptr);
        } __except (EXCEPTION_EXECUTE_HANDLER) {
            return -1;
        }
        if (!hit) return -1;
        const float at = frac * range;
        if (body != own_body || !own_body) {
            if (key) *key = id;
            return skipped + at;
        }
        const float step = at + 0.3f;
        if (step >= range) return -1;
        for (int i = 0; i < 3; ++i) org[i] += d[i] * step;
        skipped += step, range -= step;
    }
    return -1;
}

constexpr uintptr_t kPfxSetVelocity = 0x14024e5d0, kPfxSetAngularVelocity = 0x14024e6c0;  // (pfx, const CVector3f*) (live_objects D1c)

bool SetBodyMotion(uint8_t* full, const float v[3], const float* w) {
    __try {
        uint8_t* pfx = *reinterpret_cast<uint8_t**>(full + kPfx);
        if (!pfx) return false;
        alignas(16) float a[4] = {v[0], v[1], v[2], 0};
        reinterpret_cast<void (*)(uint8_t*, const float*)>(ExeAddress(kPfxSetVelocity))(pfx, a);
        if (w) {
            alignas(16) float b[4] = {w[0], w[1], w[2], 0};
            reinterpret_cast<void (*)(uint8_t*, const float*)>(ExeAddress(kPfxSetAngularVelocity))(pfx, b);
        }
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

uint32_t OwnBody(const uint8_t* full) {
    const uint8_t* pfx = Rd<uint8_t*>(full, kPfx);
    return pfx ? Rd<uint32_t>(pfx, kPfxBodyId) : 0;
}

// The drone's built-in weapons are used by Rico, exactly as when he takes a vehicle's driver seat: CVehicle::OnEnter_DriverSeat
// 0x141059e40 calls CWeaponBase::StartUsing(weapon, driver) 0x140982600 for each weapon of +0x4c50 (gun_a.c / gun_b.c), and
// CVehicle::OnExit_DriverSeat 0x14105a420 calls each weapon's StopUsing (vt+0x120, CWeaponBase::StopUsing 0x140982d80). StartUsing
// sets m_User (+0x4f8) = the driver, m_IsUserLocalPlayer (+0x519) and m_IsUserPlayer (+0x51a) from the driver; everything else follows
// from those in the game's own code (docs/research/FPV_drones.md §8): the weapons step runs a weapon with a live user, the player half
// of the weapon tuning (CBulletWeaponBase::GetTuningBase(user) 0x1408cf020: +0 player, +0xfc AI) sets rate / spread / bullet damage,
// no AI fire pattern (UpdateFirePatternAndAIMissVector returns for m_IsUserPlayer), bullets are owned by Rico with the player flag
// (Fire_Projectile 0x140927550: owner = m_User else m_Holder), so their hits use the player damage profile and send Rico as the damager
// (OnBulletHitGameObject 0x140935470: heat, chaos, kills); the drone stays m_Holder, so its own body is still the bullets' ignore list
// (GetHolderInformation 0x1409855f0 -> CFastIgnoreFilter) and the barrel / aim (+0x4c34) are the drone's.
constexpr uintptr_t kWeaponStartUsing = 0x140982600;  // void CWeaponBase::StartUsing(CCharacter*)
constexpr size_t kWeaponVtStopUsing = 0x120;          // void CWeaponBase::StopUsing()
constexpr size_t kWeaponUser = 0x4f8, kWeaponLocalPlayer = 0x519, kWeaponUserPlayer = 0x51a, kWeaponState = 0x424;

struct Guns {
    int n = 0;
    uintptr_t px[kMaxWeapons] = {};
    bool on = false;
} g_guns;  // game thread

bool StartUsing(uintptr_t w, uint8_t* user) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, uint8_t*)>(ExeAddress(kWeaponStartUsing))(w, user);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool StopUsing(uintptr_t w) {
    __try {
        reinterpret_cast<void (*)(uintptr_t)>(Slot(reinterpret_cast<uint8_t*>(w), kWeaponVtStopUsing))(w);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void GunsOn(uint8_t* full) {
    if (g_guns.on) return;
    g_guns.n = 0;
    uint8_t* rico = LocalCharacter();
    const uintptr_t b = Rd<uintptr_t>(full, kWeaponsBegin), e = Rd<uintptr_t>(full, kWeaponsEnd);
    if (!rico || !b || e <= b || (e - b) % 16) return;
    // Rico stays parked, so first the remote operator (remote_operator.h): the weapon fire path's "vehicle of the user" and AI attack
    // attribution answer the drone, which takes Rico's side like a vehicle he drives. Without it StartUsing(Rico) faults (§8.1).
    std::string why;
    if (!remote_operator::Set(rico, full, &why)) {
        LOG("fpv: gun not handed to Rico: remote operator refused (%s)", why.c_str());
        return;
    }
    for (uintptr_t p = b; p < e && g_guns.n < kMaxWeapons; p += 16) {
        const uintptr_t w = Rd<uintptr_t>(reinterpret_cast<uint8_t*>(p), 0);
        if (!w) continue;
        const int state = Rd<int>(reinterpret_cast<uint8_t*>(w), kWeaponState, -1);
        if (!StartUsing(w, rico)) {
            LOG("fpv: StartUsing faulted on weapon %d (state %d); gun not handed to Rico", g_guns.n, state);
            continue;
        }
        g_guns.px[g_guns.n++] = w;
        LOG("fpv: weapon %d (state %d) used by Rico: user %s, local player %d, player %d", g_guns.n - 1, state,
            Rd<uintptr_t>(reinterpret_cast<uint8_t*>(w), kWeaponUser) ? "set" : "NOT set",
            Rd<uint8_t>(reinterpret_cast<uint8_t*>(w), kWeaponLocalPlayer, 0xff), Rd<uint8_t>(reinterpret_cast<uint8_t*>(w), kWeaponUserPlayer, 0xff));
    }
    g_guns.on = g_guns.n > 0;
    if (g_guns.on) LOG("fpv: gun on (%d weapon(s), StartUsing(Rico) as in OnEnter_DriverSeat)", g_guns.n);
}

// alive = the drone (which owns its weapons) still exists; a gone drone took its weapons with it
void GunsOff(bool alive) {
    if (!g_guns.on) return;
    for (int i = 0; i < g_guns.n && alive; ++i)
        if (!StopUsing(g_guns.px[i])) LOG("fpv: StopUsing faulted on weapon %d", i);
    g_guns.on = false;
    LOG("fpv: gun off (%s)", alive ? "StopUsing, as in OnExit_DriverSeat" : "drone gone");
}

// status: per used weapon, whether Rico is its user and the two player flags StartUsing set
std::string GunJson() {
    std::string o = ",\"gun_users\":[";
    for (int i = 0; i < g_guns.n && g_guns.on; ++i) {
        uint8_t* w = reinterpret_cast<uint8_t*>(g_guns.px[i]);
        const uintptr_t user = Rd<uintptr_t>(w, kWeaponUser);
        o += std::string(i ? "," : "") + "{\"user_is_rico\":" + (user && user == reinterpret_cast<uintptr_t>(LocalCharacter()) ? "true" : "false") +
             ",\"local_player\":" + std::to_string(Rd<uint8_t>(w, kWeaponLocalPlayer, 0xff)) + ",\"player\":" +
             std::to_string(Rd<uint8_t>(w, kWeaponUserPlayer, 0xff)) + ",\"state\":" + std::to_string(Rd<int>(w, kWeaponState, -1)) + "}";
    }
    return o + "]";
}
// Rico's weapon / grenade widget (round 11, user: "the player's gun ammo HUD is visible now"; the game HUD stays on since round 10).
// CHUDUI::UpdateShowWeaponsAndGrenadesUiTimer 0x140e12730 (one direct call, 0x140f11e3d in FUN_140f11d40) shows the widgets while
// their timers (+0x18c weapons, +0x194 grenades) run and hides them through the UI call vt+0x70("HideWeaponsUi" / "HideGrenadesUi")
// with the shown flags +0x190 / +0x198. While a drone is flown the timers are zeroed and shown widgets hidden the game's own way.
constexpr uintptr_t kCallWeaponsUiTimer = 0x140f11e3d, kWeaponsUiTimer = 0x140e12730;
using PFN_WeaponsUi = void (*)(uint8_t*, void*, void*, float);
PFN_WeaponsUi g_weaponsUi = nullptr;

void WeaponsUiHook(uint8_t* hud, void* player, void* character, float dt) {
    // while flown the game's own update does not run at all: LMB is also Rico's fire button, and its "is firing" check re-armed the
    // timer every frame (the widget flickered half-visible while shooting, round 11)
    if (!g_camOn.load() || IniFloat(L"hide_rico_hud", 1.0f) == 0) return g_weaponsUi(hud, player, character, dt);
    __try {
        *reinterpret_cast<float*>(hud + 0x18c) = 0, *reinterpret_cast<float*>(hud + 0x194) = 0;
        using PFN_Ui = void (*)(uint8_t*, const char*, void*, int, void*, void*);
        const PFN_Ui call = reinterpret_cast<PFN_Ui>(Slot(hud, 0x70));
        if (hud[0x190]) call(hud, "HideWeaponsUi", nullptr, 0, nullptr, nullptr), hud[0x190] = 0;
        if (hud[0x198]) call(hud, "HideGrenadesUi", nullptr, 0, nullptr, nullptr), hud[0x198] = 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

void InstallWeaponsUiHook() {
    void* orig = nullptr;
    const bool ok = RedirectCall(kCallWeaponsUiTimer, kWeaponsUiTimer, reinterpret_cast<void*>(&WeaponsUiHook), &orig);
    if (ok) g_weaponsUi = reinterpret_cast<PFN_WeaponsUi>(orig);
    LOG("fpv: weapons-UI hook %s", ok ? "installed (Rico's weapon / grenade widget hides while flying)" : "NOT installed");
}
// --- kamikaze (FPV-5) ---------------------------------------------------------------------------------------------

constexpr uintptr_t kKillVehicle = 0x14100ad60;  // the vanilla vehicle kill (EMP / edge of world / impact): vt+0xd0 SetHealth(0, null)

bool KillVehicle(uint8_t* full) {
    __try {
        full[kInvulnerable] = 0;  // HandleVulnerableImpact / damage skip invulnerable vehicles
        reinterpret_cast<void (*)(uint8_t*)>(ExeAddress(kKillVehicle))(full);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// Game thread: the drone's own vtable back first (its death path runs its own code), then the vanilla kill; the camera lingers on
// the blast for 1.5 s, then the session ends.
std::string Detonate(const char* why) {
    const Session s = Ses();
    if (g_phase.load() != kActive || !s.full) return "no drone";
    if (g_lingering.load()) return "already detonated";
    const bool alive = Alive(s.count);
    GunsOff(alive);
    RemoveControl(s.full, alive);
    if (!alive) return "drone already gone";
    const bool ok = KillVehicle(s.full);
    g_boomDrone = s.full;
    g_boomChecked = false;
    g_lingerUntil = GetTickCount64() + 1500;
    g_lingering = true;
    strncpy_s(g_lastEnd, why, _TRUNCATE);
    LOG("fpv: detonate (%s): vanilla vehicle kill %s", why, ok ? "called" : "FAULTED");
    return ok ? "" : "vehicle kill faulted";
}

// --- tick ---------------------------------------------------------------------------------------------------------

void Tick() {
    static uint32_t frame = 0;
    static double last = 0;
    ++frame;
    ++g_ticks;
    const double now = Now();
    const float dt = last > 0 ? static_cast<float>(now - last) : 1.0f / 60.0f;
    last = now;
    const int phase = g_phase.load();
    if (phase == kRestoring) {
        if (!g_park.active || UnparkStep()) g_phase = kIdle;
        return;
    }
    if (phase != kActive) return;
    const Session s = Ses();
    if (g_lingering.load()) {  // after a detonation: keep the picture on the blast, then end
        if (!g_boomChecked && GetTickCount64() + 1000 >= g_lingerUntil) {  // 0.5 s after the kill: did it go down?
            g_boomChecked = true;
            const bool alive = Alive(s.count);
            const int destroyed = alive ? CallBool(g_boomDrone, kVtIsDestroyed) : 1;
            LOG("fpv: 0.5 s after the kill: drone %s, destroyed %d, health %d", alive ? "alive" : "gone", destroyed,
                alive ? Rd<int16_t>(g_boomDrone, kHealth) : 0);
        }
        if (GetTickCount64() >= g_lingerUntil) {
            char why[96];
            strncpy_s(why, g_lastEnd, _TRUNCATE);
            g_lingering = false;
            EndSession(why);
        }
        return;
    }
    if (!Alive(s.count)) return EndSession("drone gone (despawned)");
    if (CallBool(s.full, kVtIsDestroyed) == 1) {
        GunsOff(true);
        return EndSession("drone destroyed");
    }
    if (g_park.vulnerable) {  // P5: a vulnerable parked Rico can be killed; the flight ends with him (character vt+0xe0 = dead)
        uint8_t* rico = LocalCharacter();
        if (rico && CallBool(rico, kVtIsDestroyed) == 1) return EndSession("Rico died");
    }
    if (g_slotFault.exchange(false)) {
        const SlotFault& f = g_slotFaultInfo;
        char st[200] = "";
        for (int i = 0; i < f.nstack; ++i) snprintf(st + strlen(st), sizeof st - strlen(st), " %llx", static_cast<unsigned long long>(f.stack[i]));
        LOG("fpv: our slot +0x170 faulted (code %08x at %llx, access %llx; stack%s); control handed back to the drone", f.code,
            static_cast<unsigned long long>(f.rip - ExeAddress(0x140000000) + 0x140000000), static_cast<unsigned long long>(f.access), st);
    }
    if (g_exitReq.exchange(false)) return EndSession("exit key");
    ReassertPark(frame);
    float m[16], v[3] = {}, w[3] = {};
    if (!ReadMatrix(s.full, m)) return EndSession("drone matrix not readable");
    const bool have_vel = BodyVelocity(s.full, v, w);
    const fm::Attitude at = fm::AttitudeOf(m);
    const float dx = m[12] - g_park.pos[0], dy = m[13] - g_park.pos[1], dz = m[14] - g_park.pos[2];
    const float home = std::sqrt(dx * dx + dy * dy + dz * dz);
    if (s.tune.range > 0 && home > s.tune.range) return EndSession("signal lost (range)");
    if (frame % 6 == 0) {
        float gy = 0;
        bool ray = false;
        g_groundY = editor_ops::GroundNow(m[12], m[14], &gy, &ray) ? gy : NAN;
    }
    FlyMode mode = s.mode;
    if (mode != g_lastMode || !g_modeSince) g_modeSince = GetTickCount64(), g_lastMode = mode;
    if (g_modeToggle.exchange(false) && s.control && mode != FlyMode::Kamikaze) {
        mode = mode == FlyMode::Hold ? FlyMode::Fly : FlyMode::Hold;
        AcquireSRWLockExclusive(&g_sesLock);
        g_ses.mode = mode;
        ReleaseSRWLockExclusive(&g_sesLock);
        g_hold.valid = false;
        LOG("fpv: mode %s (key)", mode == FlyMode::Hold ? "hold" : "fly");
    }
    const float speed = std::sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]);
    // Fly model: how far the body's velocity left the one we wrote last tick = a collision. Horizontal, plus half the upward push while
    // descending (the ground in a dive). Round 7 free flight: the airframe holds its own height target, so the vertical speed falls
    // short by a steady ~2 m/s climbing and ~1.4 m/s descending at 8 m/s; horizontal stays < 0.1 (1.4 skimming grass at 1.6 m).
    float model_speed = 0;
    g_flyDv = 0;
    if (g_fly.valid && have_vel) {
        const float dh = std::sqrt((v[0] - g_fly.v[0]) * (v[0] - g_fly.v[0]) + (v[2] - g_fly.v[2]) * (v[2] - g_fly.v[2]));
        const float up = g_fly.v[1] < -1.0f ? v[1] - g_fly.v[1] : 0.0f;
        g_flyDv = std::max(dh, 0.5f * up);
        g_flyDvMax = std::max(g_flyDvMax, g_flyDv);
        model_speed = std::sqrt(g_fly.v[0] * g_fly.v[0] + g_fly.v[1] * g_fly.v[1] + g_fly.v[2] * g_fly.v[2]);
    }
    // aim (FPV-4): the camera's centre ray, from a little ahead of the camera, skipping the drone's own body
    AcquireSRWLockShared(&g_inLock);
    float cam[16];
    const bool cam_ok = g_in.cam_valid;
    memcpy(cam, g_in.cam, sizeof cam);
    ReleaseSRWLockShared(&g_inLock);
    float aim_dist = -1, aim[3] = {};
    const uint32_t own = OwnBody(s.full);
    AcquireSRWLockShared(&g_inLock);
    const bool aim_fixed = g_in.aim_fixed;
    float aim_point[3];
    memcpy(aim_point, g_in.aim_point, sizeof aim_point);
    ReleaseSRWLockShared(&g_inLock);
    if (aim_fixed) {  // test aim: a world point (the distance is from the camera, for the HUD)
        memcpy(aim, aim_point, sizeof aim);
        if (cam_ok) aim_dist = std::sqrt((aim[0] - cam[12]) * (aim[0] - cam[12]) + (aim[1] - cam[13]) * (aim[1] - cam[13]) +
                                         (aim[2] - cam[14]) * (aim[2] - cam[14]));
        if (s.control && g_guns.on) SafeRead(aim, s.full + kAimPos, sizeof aim);
    } else if (cam_ok) {
        const float d[3] = {-cam[8], -cam[9], -cam[10]};
        const float o[3] = {cam[12] + d[0] * kAimStart, cam[13] + d[1] * kAimStart, cam[14] + d[2] * kAimStart};
        aim_dist = CastAim(o, d, kAimRange, own);
        const float t = aim_dist >= 0 ? aim_dist : kAimRange;
        for (int i = 0; i < 3; ++i) aim[i] = o[i] + d[i] * t;
        if (aim_dist >= 0) aim_dist += kAimStart;
        if (s.control && g_guns.on) SafeRead(aim, s.full + kAimPos, sizeof aim);  // m_AimingTargetPosition (the weapons tail aims here)
    }
    // kamikaze contact (FPV-5): speed lost in one tick, or the nose ray close ahead while flying into it
    if (mode == FlyMode::Kamikaze && s.control) {
        float bf = 0, br = 0, bu = 0;
        fm::ToBody(m, v, &bf, &br, &bu);
        const float nose[3] = {-m[8], -m[9], -m[10]};
        const float o[3] = {m[12] + nose[0] * 0.8f, m[13] + nose[1] * 0.8f, m[14] + nose[2] * 0.8f};
        const float nose_hit = CastAim(o, nose, 3.0f, own);
        const bool key = g_boomReq.exchange(false);
        const float armed_s = static_cast<float>(GetTickCount64() - g_modeSince) / 1000.0f;
        AcquireSRWLockShared(&g_inLock);
        const float fwd_cmd = !g_in.model_on ? g_in.cmd.pitch : g_in.script ? g_in.scripted.pitch : g_in.stick.pitch;  // forward stick
        ReleaseSRWLockShared(&g_inLock);
        int cause = have_vel ? fm::Impact(g_prevSpeed, speed, bf, nose_hit, armed_s, fm::ImpactRule{}) : fm::kNoImpact;
        if (!cause && g_fly.valid && fm::Bump(model_speed, g_flyDv, armed_s, fm::ImpactRule{})) cause = fm::kImpactBump;
        if (!cause && have_vel && fm::Stuck(&g_stuckTimer, fwd_cmd, speed, armed_s, dt, fm::ImpactRule{})) cause = fm::kImpactStuck;
        if (key || cause) {
            snprintf(g_lastTrigger, sizeof g_lastTrigger,
                     "%s: speed %.1f -> %.1f m/s, closing %.1f, nose ray %.2f m, model %.1f m/s dv %.2f, armed %.1f s, at %.1f %.1f %.1f",
                     key                         ? "key"
                     : cause == fm::kImpactDrop  ? "speed drop"
                     : cause == fm::kImpactRay   ? "nose ray"
                     : cause == fm::kImpactBump  ? "bump"
                                                 : "stuck",
                     g_prevSpeed, speed, bf, nose_hit, model_speed, g_flyDv, armed_s,
                     m[12], m[13], m[14]);
            LOG("fpv: kamikaze trigger: %s", g_lastTrigger);
            g_prevSpeed = 0;
            g_stuckTimer = 0;
            const std::string err = Detonate(key                         ? "kamikaze: detonate key"
                                             : cause == fm::kImpactDrop ? "kamikaze: contact (speed drop)"
                                             : cause == fm::kImpactRay  ? "kamikaze: contact (nose ray)"
                                             : cause == fm::kImpactBump ? "kamikaze: contact (bump)"
                                                                        : "kamikaze: stuck (pushing, not moving)");
            if (!err.empty()) LOG("fpv: detonate: %s", err.c_str());
            return;
        }
    } else {
        g_boomReq = false;
        g_stuckTimer = 0;
    }
    g_prevSpeed = speed;
    AcquireSRWLockExclusive(&g_inLock);
    if (g_in.script && g_in.script_until && GetTickCount64() >= g_in.script_until) g_in.script = false;
    if (g_in.fire_script && g_in.fire_until && GetTickCount64() >= g_in.fire_until) g_in.fire_script = false;
    const fm::Channels src = g_in.script ? g_in.scripted : g_in.user;
    fm::Channels out;
    if (mode == FlyMode::Hold && have_vel) {
        out = fm::HoldStep(&g_hold, m + 12, v, at.yaw, src, s.tune.hold, dt);
        out.yaw = fm::YawHoldStep(&g_yawHold, src.yaw, at.yaw, s.tune.yaw_kp);
        g_alt.valid = false;
    } else {
        g_hold.valid = false;
        out.pitch = fm::Clamp1(src.pitch * s.tune.pitch_scale), out.roll = fm::Clamp1(src.roll * s.tune.roll_scale);
        out.yaw = fm::Clamp1(src.yaw * s.tune.yaw_scale);
        out.collective = fm::Clamp1(src.collective * s.tune.coll_scale);
        if ((mode == FlyMode::Fly || mode == FlyMode::Kamikaze) && s.tune.fly_alt_hold && have_vel) {  // a dive = collective down
            out.collective = fm::AltAssistStep(&g_alt, out.collective, m[13], v[1], s.tune.hold);
            out.yaw = fm::YawHoldStep(&g_yawHold, out.yaw, at.yaw, s.tune.yaw_kp);
        } else {
            g_alt.valid = false;
            g_yawHold.valid = false;
        }
    }
    const bool firing = s.control && g_guns.on && (g_in.fire || g_in.fire_script);
    // Fly model (user spec): our drone model drives the body in every mode (Hold: the hold PD's tilt, the model's own height hold;
    // round 7: the airframe flies back to its own stored height, which the model never updates); the airframe gets neutral channels
    const bool use_model = s.control && s.tune.fly_model && have_vel;
    if (use_model) {
        fm::Channels stick = g_in.script ? g_in.scripted : g_in.stick;
        if (mode == FlyMode::Hold) {
            stick.pitch = out.pitch, stick.roll = out.roll;
            g_hold.target[1] = m[13];  // height = the model's; the hold point only leads horizontally
        }
        // mouse + Q / E (+ pad) are accumulated per rendered frame (SampleInput); a scripted yaw turns at the key rate
        const float yaw_deg = g_in.script ? fm::Clamp1(g_in.scripted.yaw) * s.tune.feel.key_yaw_rate * dt : g_in.yaw_accum;
        g_in.yaw_accum = 0;
        if (!g_fly.valid) g_fly.yaw = at.yaw, g_fly.tilt_p = -at.pitch, g_fly.tilt_r = at.roll;  // start from the body as it is
        fm::FlyFeel feel = s.tune.feel;
        if (g_in.boost) feel.max_tilt = std::max(feel.max_tilt, s.tune.boost_tilt);
        if (fm::FlyModelStep(&g_fly, stick, yaw_deg, m[13], v, dt, feel)) ++g_flyResyncs;
        float want[16], wv[3] = {};
        fm::ModelMatrix(g_fly, m + 12, want);
        if (s.tune.att_follow) fm::AttitudeRate(m, want, s.tune.feel.att_tau, 6.0f, wv);
        SetBodyMotion(s.full, g_fly.v, s.tune.att_follow ? wv : nullptr);
        out = fm::Channels{};
        g_in.model_yaw = g_fly.yaw, g_in.model_tilt_p = g_fly.tilt_p, g_in.model_tilt_r = g_fly.tilt_r;
    } else {
        g_fly = fm::FlyModel{};  // re-init from the body next time (incl. the held height)
        g_in.yaw_accum = 0;
    }
    g_in.model_on = use_model;
    g_in.cmd = s.control ? out : fm::Channels{};
    g_in.cmd_fire = firing;
    ReleaseSRWLockExclusive(&g_inLock);
    // HUD feed
    State st;
    st.active = g_camOn.load();
    memcpy(st.pos, m + 12, sizeof st.pos);
    if (cam_ok) {  // the view: a camera matrix has the body layout (right, up, -forward)
        const fm::Attitude ca = fm::AttitudeOf(cam);
        st.yaw_deg = ca.yaw, st.pitch_deg = ca.pitch, st.roll_deg = ca.roll;
    } else {
        st.yaw_deg = at.yaw, st.pitch_deg = at.pitch, st.roll_deg = at.roll;
    }
    camera::RenderView rv;
    st.fov_deg = s.mount.fov > 0 ? s.mount.fov : (camera::LastRenderView(&rv) ? rv.fov_rad / fm::kDeg : st.fov_deg);
    if (have_vel) memcpy(st.vel, v, sizeof st.vel);
    st.alt_agl = std::isfinite(g_groundY) ? m[13] - g_groundY : -1.0f;
    st.aim_range = aim_dist;
    st.home_dist = home;
    st.mode = mode;
    st.weapon = !g_guns.n && !Rd<uintptr_t>(s.full, kWeaponsBegin) ? WeaponState::None
                : firing                                             ? WeaponState::Firing
                : g_guns.on                                          ? WeaponState::Ready
                                                                     : WeaponState::Safe;
    const int16_t hp = Rd<int16_t>(s.full, kHealth), hmax = Rd<int16_t>(s.full, kMaxHealth);
    st.health = hmax > 0 ? fm::Clamp(static_cast<float>(hp) / hmax, 0.0f, 1.0f) : 1.0f;
    st.signal = s.tune.range > 0 ? fm::Clamp(1.0f - home / s.tune.range, 0.0f, 1.0f) : 1.0f;
    st.rec_s = static_cast<float>(GetTickCount64() - s.start) / 1000.0f;
    Publish(st);
    AcquireSRWLockExclusive(&g_inLock);
    memcpy(g_in.aim, aim, sizeof aim);
    g_in.aim_dist = aim_dist;
    ReleaseSRWLockExclusive(&g_inLock);
}

HANDLE g_wake = nullptr;
bool g_pumpStarted = false;  // under g_sesLock (exclusive)

DWORD WINAPI Pump(void*) {
    for (;;) {
        if (g_phase.load() == kIdle) {
            WaitForSingleObject(g_wake, 500);
            continue;
        }
        game_jobs::Run(game_jobs::kPostSim, "fpv tick", [] {
            Tick();
            return std::string("{}");
        }, 1000);
    }
}

void EnsurePump() {
    AcquireSRWLockExclusive(&g_sesLock);
    if (!g_pumpStarted) {
        g_pumpStarted = true;
        g_wake = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        if (HANDLE t = CreateThread(nullptr, 0, Pump, nullptr, 0, nullptr)) CloseHandle(t);
    }
    ReleaseSRWLockExclusive(&g_sesLock);
    if (g_wake) SetEvent(g_wake);
}

// --- commands ---------------------------------------------------------------------------------------------------------

const char* ModeName(FlyMode m) { return m == FlyMode::Hold ? "hold" : (m == FlyMode::Kamikaze ? "kamikaze" : "fly"); }

std::string ListenerJson();  // audio listener hook (end of file)

std::string StatusJson() {
    const Session s = Ses();
    AcquireSRWLockShared(&g_inLock);
    const Inputs in = g_in;
    ReleaseSRWLockShared(&g_inLock);
    State st;
    HudState(&st);
    auto ch = [](const fm::Channels& c) {
        return "{\"pitch\":" + Num(c.pitch) + ",\"roll\":" + Num(c.roll) + ",\"yaw\":" + Num(c.yaw) + ",\"coll\":" + Num(c.collective) + "}";
    };
    std::string o = std::string("{\"ok\":true,\"enabled\":") + (IniOn() ? "true" : "false") + ",\"phase\":\"" + kPhaseNames[g_phase.load()] +
                    "\",\"active\":" + (st.active ? "true" : "false") + ",\"camera\":" + (g_camOn ? "true" : "false") +
                    ",\"control\":" + (g_ctlOn ? "true" : "false") + ",\"mode\":\"" + ModeName(s.mode) + "\",\"npc\":" +
                    std::to_string(s.npc) + ",\"tracked\":" + std::to_string(npc_spawn::TrackedCount()) + ",\"slot_calls\":" +
                    std::to_string(g_slotCalls.load()) + ",\"ticks\":" + std::to_string(g_ticks.load());
    o += ",\"mount\":{\"fwd\":" + Num(s.mount.fwd) + ",\"up\":" + Num(s.mount.up) + ",\"tilt\":" + Num(s.mount.tilt) + ",\"fov\":" +
         Num(s.mount.fov) + ",\"roll\":" + (s.mount.roll ? "1" : "0") + ",\"stab\":" + std::to_string(s.mount.stab) + ",\"gimbal\":" +
         Num(in.gimbal) + ",\"cam_tilt_shown\":" + Num(g_camTilt) + "}";
    o += ",\"user\":" + ch(in.user) + ",\"script\":" + (in.script ? ch(in.scripted) : std::string("null")) + ",\"cmd\":" + ch(in.cmd);
    o += std::string(",\"gun\":") + (g_guns.on ? "true" : "false") + ",\"guns\":" + std::to_string(g_guns.n) + ",\"firing\":" +
         (in.cmd_fire ? "true" : "false") + ",\"aim\":" + Pos(in.aim) + ",\"aim_dist\":" + Num(in.aim_dist) + ",\"aim_fixed\":" + (in.aim_fixed ? "true" : "false") + ",\"stab\":" +
         (fm::Stabilized(s.mount, s.mode == FlyMode::Hold) ? "true" : "false") + ",\"lingering\":" + (g_lingering ? "true" : "false") +
         ",\"fire_frames\":" + std::to_string(g_fireFrames.load()) + GunJson() + remote_operator::StatusJson() + ",\"last_trigger\":" + game_jobs::Quote(g_lastTrigger);
    if (g_guns.n) {  // seconds since each weapon last fired (small while a burst runs)
        o += ",\"since_fire\":[";
        for (int i = 0; i < g_guns.n; ++i) o += (i ? "," : "") + Num(Rd<float>(reinterpret_cast<uint8_t*>(g_guns.px[i]), kWeaponSinceFire, NAN));
        o += "]";
    }
    if (g_yawHold.valid) o += ",\"yaw_hold\":" + Num(g_yawHold.yaw);
    const fm::FlyFeel& f = s.tune.feel;
    o += std::string(",\"feel\":{\"fly_model\":") + (s.tune.fly_model ? "1" : "0") + ",\"att_follow\":" + (s.tune.att_follow ? "1" : "0") +
         ",\"max_tilt\":" + Num(f.max_tilt) + ",\"tilt_rate\":" + Num(f.tilt_rate) + ",\"tilt_tau\":" + Num(f.tilt_tau) + ",\"return_tau\":" +
         Num(f.return_tau) + ",\"drag\":" + Num(f.drag) + ",\"climb\":" + Num(f.climb) + ",\"alt_kp\":" + Num(f.alt_kp) +
         ",\"key_yaw_rate\":" + Num(f.key_yaw_rate) + ",\"mouse_yaw_deg\":" + Num(f.mouse_yaw) + ",\"mouse_pitch_range\":" +
         Num(s.tune.mouse_pitch_range) + ",\"att_tau\":" + Num(f.att_tau) + ",\"resync\":" + Num(f.resync) + "}";
    if (in.model_on) {
        o += ",\"model\":{\"yaw\":" + Num(g_fly.yaw) + ",\"tilt_p\":" + Num(g_fly.tilt_p) + ",\"tilt_r\":" + Num(g_fly.tilt_r) + ",\"v\":" +
             Vec(g_fly.v, 3) + ",\"hold_y\":" + Num(g_fly.hold_y) + ",\"resyncs\":" + std::to_string(g_flyResyncs) + ",\"dv\":" + Num(g_flyDv) + ",\"dv_max\":" + Num(g_flyDvMax) + "}";
    }
    if (g_phase.load() == kActive) {
        o += ",\"pos\":" + Pos(st.pos) + ",\"vel\":" + Vec(st.vel, 3) + ",\"view\":{\"yaw\":" + Num(st.yaw_deg) + ",\"pitch\":" +
             Num(st.pitch_deg) + ",\"roll\":" + Num(st.roll_deg) + "},\"agl\":" + Num(st.alt_agl) + ",\"home_dist\":" + Num(st.home_dist) +
             ",\"health\":" + Num(st.health);
        if (s.mode == FlyMode::Hold && g_hold.valid) o += ",\"hold_target\":" + Pos(g_hold.target);
    }
    o += ",\"tune\":{\"hold_kp\":" + Num(s.tune.hold.kp_xy) + ",\"hold_kd\":" + Num(s.tune.hold.kd_xy) + ",\"hold_kp_z\":" + Num(s.tune.hold.kp_z) +
         ",\"hold_kd_z\":" + Num(s.tune.hold.kd_z) + ",\"sign_pitch\":" + Num(s.tune.hold.sign_pitch) + ",\"sign_roll\":" +
         Num(s.tune.hold.sign_roll) + ",\"sign_coll\":" + Num(s.tune.hold.sign_coll) + ",\"range\":" + Num(s.tune.range) + "}";
    return o + ",\"listener\":" + ListenerJson() + ",\"last_end\":" + game_jobs::Quote(g_lastEnd) + "}";
}

// The npcs entry whose object is `go` (for an oid target: control needs the spawn's weak reference for lifetime checks).
bool TrackedByGo(const uint8_t* go, Drone* d) {
    for (int i = npc_spawn::TrackedCount() - 1; i >= 0; --i) {
        uintptr_t g = 0, pn = 0;
        if (npc_spawn::Tracked(i, &g, &pn) && reinterpret_cast<uint8_t*>(g) == go && Alive(pn)) {
            d->count = pn, d->npc = i;
            return true;
        }
    }
    return false;
}

// Game thread job: fpv cam / fly / hold.
std::string StartJob(const fm::Cmd& c) {
    const bool want_control = c.kind != fm::Cmd::kCam;
    const FlyMode want_mode = c.kind == fm::Cmd::kHold ? FlyMode::Hold : (c.kind == fm::Cmd::kKamikaze ? FlyMode::Kamikaze : FlyMode::Fly);
    const int phase = g_phase.load();
    if (phase == kRestoring) return Error("fpv: still releasing Rico from the last flight; try again in a moment");
    if (phase == kActive) {  // switch camera-only / fly / hold on the running session
        Session s = Ses();
        if (c.has_target) {
            Drone d;
            std::string err;
            if (!Resolve(c.target, &d, &err)) return Error("fpv: " + err);
            if (d.full != s.full) return Error("fpv: already on npcs id " + std::to_string(s.npc) + "; fpv off first");
        }
        std::string why;
        if (g_lingering.load()) return Error("fpv: the drone just blew up");
        if (want_control && !s.control && !InstallControl(s.full, &why)) return Error("fpv: " + why);
        if (want_control) GunsOn(s.full);
        if (!want_control && s.control) GunsOff(Alive(s.count)), remote_operator::Clear(), RemoveControl(s.full, Alive(s.count));
        AcquireSRWLockExclusive(&g_sesLock);
        fm::MergeMount(c, &g_ses.mount);
        g_ses.control = want_control;
        if (want_control) g_ses.mode = want_mode;
        ReleaseSRWLockExclusive(&g_sesLock);
        g_hold.valid = false;
        LOG("fpv: %s", want_control ? ModeName(want_mode) : "camera only");
        return StatusJson();
    }
    if (level_design::FlycamBusy()) return Error("fpv: level design's fly camera is on (flycam 0 / ld off first)");
    uint8_t* ch = LocalCharacter();
    if (!ch) return Error("fpv: no player character");
    if (InVehicle(ch)) return Error("fpv: Rico is in a vehicle; leave it first");
    Drone d;
    std::string err;
    if (!Resolve(c.target, &d, &err)) return Error("fpv: " + err);
    if (!d.count && !TrackedByGo(d.go, &d)) return Error("fpv: that object was not spawned through spawn at (no lifetime reference)");
    if (!d.is_drone) return Error(std::string("fpv: npcs id ") + std::to_string(d.npc) + " is a " + d.cls + ", not a CUnmanedQuadcopterDrone");
    float cp[3], yaw, pitch, fov;
    int mode = 0;
    if (camera::Current(cp, &yaw, &pitch, &fov, &mode) && mode != 0 && mode != 5 && mode != 6) camera::Off();
    Session s;
    s.full = d.full, s.go = d.go, s.count = d.count, s.npc = d.npc;
    s.tune = ReadTuning();
    if (want_control && s.tune.fly_model) {  // FPV mount: uptilt and the seat on the nose ([fpv] cam_fwd / cam_up)
        s.mount.tilt = s.tune.cam_tilt;
        s.mount.fwd = IniFloat(L"cam_fwd", s.mount.fwd), s.mount.up = IniFloat(L"cam_up", s.mount.up);
    }
    fm::MergeMount(c, &s.mount);
    s.mode = want_mode;
    s.control = false;
    s.start = GetTickCount64();
    AcquireSRWLockExclusive(&g_sesLock);
    g_ses = s;
    ReleaseSRWLockExclusive(&g_sesLock);
    AcquireSRWLockExclusive(&g_inLock);
    g_in = Inputs{};
    ReleaseSRWLockExclusive(&g_inLock);
    g_keys = fm::Channels{};
    g_hold.valid = false;
    g_alt.valid = false;
    g_yawHold.valid = false;
    g_fly = fm::FlyModel{};
    g_flyResyncs = 0;
    g_flyDv = g_flyDvMax = 0;
    g_renderReset = true;
    g_modeSince = 0;
    g_stuckTimer = 0;
    g_lastTrigger[0] = 0;
    g_groundY = NAN;
    g_prevSpeed = 0;
    g_lingering = false;
    g_exitReq = g_modeToggle = g_boomReq = false;
    ParkRico();
    g_camOn = true;
    g_phase = kActive;
    if (want_control) {
        if (!InstallControl(d.full, &err)) {
            LOG("fpv: control refused: %s (camera only)", err.c_str());
        } else {
            AcquireSRWLockExclusive(&g_sesLock);
            g_ses.control = true;
            ReleaseSRWLockExclusive(&g_sesLock);
            GunsOn(d.full);
        }
    }
    LOG("fpv: session on npcs id %d (%s), %s; mount fwd %.2f up %.2f tilt %.1f fov %.1f roll %d", d.npc, d.cls,
        want_control ? ModeName(want_mode) : "camera only", s.mount.fwd, s.mount.up, s.mount.tilt, s.mount.fov, s.mount.roll ? 1 : 0);
    EnsurePump();
    return StatusJson();
}

// `fpv launch`: the drone in front of Rico (game thread job), then wait (channel thread) for its object, then `fpv fly` on it.
constexpr size_t kCharWorldMatrix = 0x2830;  // CCharacter m_WorldMatrixT1 (npc_spawn)

std::string LaunchSpawnJob(const std::string& tags, int* req, int* before) {
    if (g_phase.load() != kIdle) return Error("fpv launch: a drone is already flown (fpv off first)");
    if (level_design::FlycamBusy()) return Error("fpv launch: level design's fly camera is on");
    uint8_t* ch = LocalCharacter();
    float rico[16];
    if (!ch || !SafeRead(ch + kCharWorldMatrix, rico, sizeof rico) || !std::isfinite(rico[12])) return Error("fpv launch: no player");
    if (InVehicle(ch)) return Error("fpv launch: Rico is in a vehicle; leave it first");
    float pos[3], heading = 0;
    fm::LaunchPlace(rico, 6.0f, 3.0f, pos, &heading);
    alignas(16) float m[16];
    spawn_math::HeadingMatrix(pos[0], pos[1], pos[2], heading, m);
    *before = npc_spawn::TrackedCount();
    *req = npc_spawn::RequestSpawnAt(tags.c_str(), m);
    if (!*req) return Error("fpv launch: spawn queue full");
    LOG("fpv: launch '%s' at %.1f %.1f %.1f heading %.0f (request %d)", tags.c_str(), pos[0], pos[1], pos[2], heading, *req);
    return "";
}

// The newest live drone tracked after index `before` (game thread), its npcs id or -1.
int NewDroneJob(int before) {
    for (int i = npc_spawn::TrackedCount() - 1; i >= before; --i) {
        uintptr_t go = 0, pn = 0;
        Drone d;
        if (npc_spawn::Tracked(i, &go, &pn) && Alive(pn) && FromGo(reinterpret_cast<uint8_t*>(go), &d) && d.is_drone) return i;
    }
    return -1;
}

// A live, not destroyed, at least half-healthy drone within `max_m` of Rico (game thread), its npcs id or -1. Plain `fpv launch` flies
// it instead of spawning a new one into it (round 7: `fpv off` leaves the drone hovering at the launch spot; the next launch spawned
// into it and both took collision damage).
int NearDroneJob(float max_m) {
    uint8_t* ch = LocalCharacter();
    float rico[16];
    if (!ch || !SafeRead(ch + kCharWorldMatrix, rico, sizeof rico)) return -1;
    for (int i = npc_spawn::TrackedCount() - 1; i >= 0; --i) {
        uintptr_t go = 0, pn = 0;
        Drone d;
        float m[16];
        if (!npc_spawn::Tracked(i, &go, &pn) || !Alive(pn) || !FromGo(reinterpret_cast<uint8_t*>(go), &d) || !d.is_drone) continue;
        if (CallBool(d.full, kVtIsDestroyed) != 0 || !ReadMatrix(d.full, m)) continue;
        const int16_t hp = Rd<int16_t>(d.full, kHealth), hmax = Rd<int16_t>(d.full, kMaxHealth);
        if (hmax <= 0 || hp * 2 < hmax) continue;
        const float dx = m[12] - rico[12], dy = m[13] - rico[13], dz = m[14] - rico[14];
        if (dx * dx + dy * dy + dz * dz <= max_m * max_m) return i;
    }
    return -1;
}

std::string OffJob() {
    const int phase = g_phase.load();
    if (phase == kActive) EndSession("fpv off");
    return StatusJson();
}

}  // namespace

bool HudState(State* out) {
    std::lock_guard<std::mutex> lock(g_stateLock);
    *out = g_state;
    return g_state.active;
}

namespace {

// --- audio listener (user 2026-10-25: "audio processing is still centred on Rico, not the drone") -------------------------
// The game hands FMOD its listener through FMOD::Studio::System::setListenerAttributes (fmod_studio_F.dll import); the position comes
// from the camera context (CListenerPositionModifier::ProcessCameraContext 0x1406cbad0), which our render-matrix provider never
// touches. While the FPV camera is on, the listener = our camera. The axis convention is learned from the game's own calls while not
// flying (its listener forward against the rendered camera's: z mirrored or not).
struct FmodAttrs {
    float pos[3], vel[3], fwd[3], up[3];
};
using PFN_SetListener = int (*)(void*, const FmodAttrs*);
PFN_SetListener g_setListener = nullptr;
std::atomic<int> g_listenerFlipZ{-1};  // -1 unknown, 0 same axes as the world, 1 z mirrored
std::atomic<unsigned long long> g_listenerCalls{0}, g_listenerOurs{0};
FmodAttrs g_listenerLast{};            // the game's last own attributes (status; benign race)

std::atomic<void*> g_studio{nullptr};  // FMOD::Studio::System* (from the game's own listener calls)

int ListenerHook(void* sys, const FmodAttrs* a) {
    ++g_listenerCalls;
    g_studio.store(sys, std::memory_order_relaxed);
    if (!a) return g_setListener(sys, a);
    g_listenerLast = *a;
    if (!g_camOn.load()) return g_setListener(sys, a);
    if (g_listenerFlipZ.load() < 0) {  // the game's listener sits near Rico (parked): which reading of its z puts it there?
        const float* r = g_park.pos;
        auto d2 = [&](float zs) {
            const float dx = a->pos[0] - r[0], dy = a->pos[1] - r[1], dz = a->pos[2] * zs - r[2];
            return dx * dx + dy * dy + dz * dz;
        };
        const float same = d2(1.0f), flip = d2(-1.0f);
        if (std::min(same, flip) < 100.0f * 100.0f) g_listenerFlipZ = flip < same ? 1 : 0;
        LOG("fpv: FMOD listener convention: game listener %.1f %.1f %.1f, Rico %.1f %.1f %.1f -> %s", a->pos[0], a->pos[1], a->pos[2], r[0],
            r[1], r[2], g_listenerFlipZ.load() == 1 ? "z mirrored" : g_listenerFlipZ.load() == 0 ? "world axes" : "not world space: left alone");
        if (g_listenerFlipZ.load() < 0) g_listenerFlipZ = 2;  // never override
    }
    if (g_listenerFlipZ.load() == 2) return g_setListener(sys, a);
    float cam[16];
    bool ok;
    AcquireSRWLockShared(&g_inLock);
    ok = g_in.cam_valid;
    memcpy(cam, g_in.cam, sizeof cam);
    ReleaseSRWLockShared(&g_inLock);
    if (!ok) return g_setListener(sys, a);
    FmodAttrs b;
    const float z = g_listenerFlipZ.load() == 1 ? -1.0f : 1.0f;
    for (int i = 0; i < 3; ++i) {
        const float s = i == 2 ? z : 1.0f;
        b.pos[i] = cam[12 + i] * s, b.fwd[i] = -cam[8 + i] * s, b.up[i] = cam[4 + i] * s, b.vel[i] = g_render.vel[i] * s;
    }
    ++g_listenerOurs;
    return g_setListener(sys, &b);
}

void InstallListenerHook() {
    static const char kName[] = "?setListenerAttributes@System@Studio@FMOD@@QEAA?AW4FMOD_RESULT@@PEBUFMOD_3D_ATTRIBUTES@@@Z";
    const HMODULE fmod = GetModuleHandleW(L"fmod_studio_F.dll");
    g_setListener = fmod ? reinterpret_cast<PFN_SetListener>(GetProcAddress(fmod, kName)) : nullptr;  // before the IAT points at us
    const bool ok = g_setListener && HookIat(GetModuleHandleW(nullptr), "fmod_studio_F.dll", kName, reinterpret_cast<void*>(&ListenerHook));
    LOG("fpv: FMOD listener hook %s", ok ? "installed (the listener follows the FPV camera)" : "NOT installed (import not found)");
}

// --- FMOD Studio events (round 10, user: "the gun sounds weak"): list event paths in-game and play a one-shot per shot ---------
// fmod_studio_F.dll exports (C++ members: this first); the strings bank (master_strings.bank) is loaded, so paths resolve.
struct FmodApi {
    bool ok = false;
    int (*getBankCount)(void*, int*) = nullptr;
    int (*getBankList)(void*, void**, int, int*) = nullptr;
    int (*getEventCount)(void*, int*) = nullptr;
    int (*getEventList)(void*, void**, int, int*) = nullptr;
    int (*getPath)(void*, char*, int, int*) = nullptr;
    int (*getEvent)(void*, const char*, void**) = nullptr;
    int (*isOneshot)(void*, bool*) = nullptr;
    int (*createInstance)(void*, void**) = nullptr;
    int (*set3D)(void*, const FmodAttrs*) = nullptr;
    int (*setVolume)(void*, float) = nullptr;
    int (*start)(void*) = nullptr;
    int (*release)(void*) = nullptr;
    int (*stop)(void*, int) = nullptr;               // FMOD_STUDIO_STOP_MODE: 0 allow fade-out, 1 immediate
    int (*playState)(void*, int*) = nullptr;         // FMOD_STUDIO_PLAYBACK_STATE: 0 playing, 1 sustaining, 2 stopped, 3 starting, 4 stopping
    int (*timeline)(void*, int*) = nullptr;
    int (*setParam)(void*, const char*, float) = nullptr;
    int (*descParamCount)(void*, int*) = nullptr;
    int (*descParamByIndex)(void*, int, void*) = nullptr;
    int (*descLength)(void*, int*) = nullptr;
} g_fmod;

bool FmodLoad() {
    if (g_fmod.ok) return true;
    const HMODULE m = GetModuleHandleW(L"fmod_studio_F.dll");
    if (!m) return false;
    auto get = [m](const char* n) { return reinterpret_cast<void*>(GetProcAddress(m, n)); };
    FmodApi f;
    f.getBankCount = reinterpret_cast<decltype(f.getBankCount)>(get("?getBankCount@System@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEAH@Z"));
    f.getBankList = reinterpret_cast<decltype(f.getBankList)>(get("?getBankList@System@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEAPEAVBank@23@HPEAH@Z"));
    f.getEventCount = reinterpret_cast<decltype(f.getEventCount)>(get("?getEventCount@Bank@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEAH@Z"));
    f.getEventList = reinterpret_cast<decltype(f.getEventList)>(get("?getEventList@Bank@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEAPEAVEventDescription@23@HPEAH@Z"));
    f.getPath = reinterpret_cast<decltype(f.getPath)>(get("?getPath@EventDescription@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEADHPEAH@Z"));
    f.getEvent = reinterpret_cast<decltype(f.getEvent)>(get("?getEvent@System@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEBDPEAPEAVEventDescription@23@@Z"));
    f.isOneshot = reinterpret_cast<decltype(f.isOneshot)>(get("?isOneshot@EventDescription@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEA_N@Z"));
    f.createInstance = reinterpret_cast<decltype(f.createInstance)>(get("?createInstance@EventDescription@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEAPEAVEventInstance@23@@Z"));
    f.set3D = reinterpret_cast<decltype(f.set3D)>(get("?set3DAttributes@EventInstance@Studio@FMOD@@QEAA?AW4FMOD_RESULT@@PEBUFMOD_3D_ATTRIBUTES@@@Z"));
    f.setVolume = reinterpret_cast<decltype(f.setVolume)>(get("?setVolume@EventInstance@Studio@FMOD@@QEAA?AW4FMOD_RESULT@@M@Z"));
    f.start = reinterpret_cast<decltype(f.start)>(get("?start@EventInstance@Studio@FMOD@@QEAA?AW4FMOD_RESULT@@XZ"));
    f.release = reinterpret_cast<decltype(f.release)>(get("?release@EventInstance@Studio@FMOD@@QEAA?AW4FMOD_RESULT@@XZ"));
    f.stop = reinterpret_cast<decltype(f.stop)>(get("?stop@EventInstance@Studio@FMOD@@QEAA?AW4FMOD_RESULT@@W4FMOD_STUDIO_STOP_MODE@@@Z"));
    f.playState = reinterpret_cast<decltype(f.playState)>(get("?getPlaybackState@EventInstance@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEAW4FMOD_STUDIO_PLAYBACK_STATE@@@Z"));
    f.timeline = reinterpret_cast<decltype(f.timeline)>(get("?getTimelinePosition@EventInstance@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEAH@Z"));
    f.setParam = reinterpret_cast<decltype(f.setParam)>(get("?setParameterValue@EventInstance@Studio@FMOD@@QEAA?AW4FMOD_RESULT@@PEBDM@Z"));
    f.descParamCount = reinterpret_cast<decltype(f.descParamCount)>(get("?getParameterCount@EventDescription@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEAH@Z"));
    f.descParamByIndex = reinterpret_cast<decltype(f.descParamByIndex)>(get("?getParameterByIndex@EventDescription@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@HPEAUFMOD_STUDIO_PARAMETER_DESCRIPTION@@@Z"));
    f.descLength = reinterpret_cast<decltype(f.descLength)>(get("?getLength@EventDescription@Studio@FMOD@@QEBA?AW4FMOD_RESULT@@PEAH@Z"));
    f.ok = f.stop && f.playState && f.timeline && f.setParam && f.descParamCount && f.descParamByIndex && f.descLength && f.getBankCount && f.getBankList && f.getEventCount && f.getEventList && f.getPath && f.getEvent && f.isOneshot &&
           f.createInstance && f.set3D && f.setVolume && f.start && f.release;
    if (f.ok) g_fmod = f;
    return f.ok;
}

// Event paths containing `filter` (lowercase compare), at most `cap`; each with its one-shot flag. Any thread (Studio API is safe).
std::string FmodList(const std::string& filter, int cap) {
    void* sys = g_studio.load();
    if (!sys || !FmodLoad()) return "{\"ok\":false,\"error\":\"FMOD Studio not reachable yet (no listener call seen)\"}";
    std::string f = filter;
    for (char& c : f) c = static_cast<char>(tolower(static_cast<unsigned char>(c)));
    int nb = 0;
    g_fmod.getBankCount(sys, &nb);
    std::vector<void*> banks(static_cast<size_t>(std::max(nb, 0)));
    int got = 0;
    if (nb > 0) g_fmod.getBankList(sys, banks.data(), nb, &got);
    std::string o = "{\"ok\":true,\"banks\":" + std::to_string(got) + ",\"events\":[";
    int n = 0, total = 0;
    for (int b = 0; b < got && n < cap; ++b) {
        int ne = 0;
        if (g_fmod.getEventCount(banks[b], &ne) != 0 || ne <= 0) continue;
        std::vector<void*> ev(static_cast<size_t>(ne));
        int ge = 0;
        g_fmod.getEventList(banks[b], ev.data(), ne, &ge);
        for (int i = 0; i < ge && n < cap; ++i) {
            char path[512] = {};
            int len = 0;
            if (g_fmod.getPath(ev[i], path, sizeof path, &len) != 0) continue;
            ++total;
            std::string lp = path;
            for (char& c : lp) c = static_cast<char>(tolower(static_cast<unsigned char>(c)));
            if (!f.empty() && lp.find(f) == std::string::npos) continue;
            bool one = false;
            g_fmod.isOneshot(ev[i], &one);
            o += std::string(n ? "," : "") + "{\"path\":" + game_jobs::Quote(path) + ",\"oneshot\":" + (one ? "true" : "false") + "}";
            ++n;
        }
    }
    return o + "],\"matched\":" + std::to_string(n) + "}";
}

// One instance of event `path` at `pos` (released at once: a one-shot frees itself when done). Refuses looping events.
std::string g_soundPath;  // cached description for the per-shot sound
void* g_soundDesc = nullptr;
bool g_soundOneshot = false;
int FmodPlay(const std::string& path, const float pos[3], float volume, std::string* why) {
    void* sys = g_studio.load();
    if (!sys || !FmodLoad()) return *why = "FMOD Studio not reachable", -1;
    if (path != g_soundPath) {
        g_soundPath = path, g_soundDesc = nullptr, g_soundOneshot = false;
        if (g_fmod.getEvent(sys, path.c_str(), &g_soundDesc) != 0) g_soundDesc = nullptr;
        if (g_soundDesc) g_fmod.isOneshot(g_soundDesc, &g_soundOneshot);
    }
    if (!g_soundDesc) return *why = "no such event", -1;
    if (!g_soundOneshot) return *why = "not a one-shot event (would loop)", -1;
    void* inst = nullptr;
    if (g_fmod.createInstance(g_soundDesc, &inst) != 0 || !inst) return *why = "createInstance failed", -1;
    FmodAttrs a{};
    memcpy(a.pos, pos, sizeof a.pos);
    a.fwd[2] = 1, a.up[1] = 1;
    g_fmod.set3D(inst, &a);
    g_fmod.setVolume(inst, volume);
    const int r = g_fmod.start(inst);
    g_fmod.release(inst);
    return r;
}
// `fpv sound info PATH`: one-shot flag, length and the parameters (FMOD_STUDIO_PARAMETER_DESCRIPTION: name, index, min, max, ...).
std::string FmodInfo(const std::string& path) {
    void* sys = g_studio.load();
    if (!sys || !FmodLoad()) return "{\"ok\":false,\"error\":\"FMOD Studio not reachable\"}";
    void* desc = nullptr;
    if (g_fmod.getEvent(sys, path.c_str(), &desc) != 0 || !desc) return "{\"ok\":false,\"error\":\"no such event\"}";
    bool one = false;
    int len = 0, np = 0;
    g_fmod.isOneshot(desc, &one);
    g_fmod.descLength(desc, &len);
    g_fmod.descParamCount(desc, &np);
    std::string o = std::string("{\"ok\":true,\"oneshot\":") + (one ? "true" : "false") + ",\"length_ms\":" + std::to_string(len) + ",\"params\":[";
    for (int i = 0; i < np && i < 16; ++i) {
        alignas(8) uint8_t pd[64] = {};
        if (g_fmod.descParamByIndex(desc, i, pd) != 0) continue;
        const char* name = *reinterpret_cast<const char**>(pd);
        float v[4];
        memcpy(v, pd + 12, sizeof v);
        o += std::string(i ? "," : "") + "{\"name\":" + game_jobs::Quote(name ? name : "") + ",\"min\":" + Num(v[0]) + ",\"max\":" + Num(v[1]) +
             ",\"f3\":" + Num(v[2]) + ",\"f4\":" + Num(v[3]) + "}";
    }
    return o + "]}";
}

std::string ListenerJson() {
    const FmodAttrs a = g_listenerLast;
    char b[320];
    snprintf(b, sizeof b,
             "{\"hooked\":%s,\"calls\":%llu,\"ours\":%llu,\"flip_z\":%d,\"game_pos\":[%.2f,%.2f,%.2f],\"game_fwd\":[%.3f,%.3f,%.3f]}",
             g_setListener ? "true" : "false", g_listenerCalls.load(), g_listenerOurs.load(), g_listenerFlipZ.load(), a.pos[0], a.pos[1],
             a.pos[2], a.fwd[0], a.fwd[1], a.fwd[2]);
    return b;
}

}  // namespace

void Install() {
    if (IniOn()) InstallWeaponsUiHook(), remote_operator::Install();
    else LOG("fpv: [fpv] enabled=0 at startup: no weapons-UI hook (Rico's ammo widget can show while flying)");
}

std::string Handle(const std::vector<std::string>& a) {
    static const bool provider =
        (fpv_hud::SetProvider(&HudState), camera::SetMatrixProvider(&CameraProvider), InstallListenerHook(), true);
    (void)provider;
    if (a.size() >= 3 && a[1] == "sound") {  // fpv sound list [FILTER] | fpv sound play PATH (round 10: pick a heavier shot sound)
        if (!IniOn()) return Error("FPV is disabled ([fpv] enabled=0 in jc3mod.ini)");
        if (a[2] == "list") return FmodList(a.size() > 3 ? a[3] : "", 300);
        if (a[2] == "info" && a.size() > 3) return FmodInfo(a[3]);
        if (a[2] == "play" && a.size() > 3) {
            AcquireSRWLockShared(&g_inLock);
            float pos[3] = {g_in.cam[12], g_in.cam[13], g_in.cam[14]};
            const bool cam = g_in.cam_valid;
            ReleaseSRWLockShared(&g_inLock);
            if (!cam) return Error("fpv sound play: no FPV camera (fly a drone first)");
            std::string why;
            const int r = FmodPlay(a[3], pos, 1.0f, &why);
            return r == 0 ? std::string("{\"ok\":true}") : Error("fpv sound play: " + (why.empty() ? "FMOD error " + std::to_string(r) : why));
        }
        return Error("usage: fpv sound list [FILTER] | fpv sound play PATH");
    }
    fm::Cmd c;
    std::string err;
    if (!fm::Parse(a, &c, &err)) return Error(err);
    if (c.kind == fm::Cmd::kHelp) return "{\"ok\":true,\"usage\":" + game_jobs::Quote(fm::Usage()) + "}";
    if (c.kind == fm::Cmd::kStatus) return StatusJson();
    if (c.kind == fm::Cmd::kOff) {  // always allowed (also with the gate off): ending a flight must never be refused
        if (g_phase.load() != kActive) return StatusJson();
        return game_jobs::Run(game_jobs::kPostSim, "fpv off", [] { return OffJob(); }, 2000);
    }
    if (!IniOn()) return Error("fpv is off: set [fpv] enabled=1 in jc3mod.ini");
    switch (c.kind) {
        case fm::Cmd::kProbe: {
            const fm::Target t = c.target;
            return game_jobs::Run(game_jobs::kPostSim, "fpv probe", [t] { return ProbeJob(t); }, 2000);
        }
        case fm::Cmd::kCam:
        case fm::Cmd::kFly:
        case fm::Cmd::kHold:
        case fm::Cmd::kKamikaze:
            return game_jobs::Run(game_jobs::kPostSim, "fpv start", [c] { return StartJob(c); }, 3000);
        case fm::Cmd::kSet:
            AcquireSRWLockExclusive(&g_sesLock);
            fm::MergeMount(c, &g_ses.mount);
            ReleaseSRWLockExclusive(&g_sesLock);
            return StatusJson();
        case fm::Cmd::kInput:
            AcquireSRWLockExclusive(&g_inLock);
            g_in.script = true;
            g_in.scripted = c.in;
            g_in.script_until = c.ms ? GetTickCount64() + static_cast<ULONGLONG>(c.ms) : 0;
            ReleaseSRWLockExclusive(&g_inLock);
            return StatusJson();
        case fm::Cmd::kGun: {
            const bool on = c.on;
            return game_jobs::Run(game_jobs::kPostSim, "fpv gun", [on] {
                const Session s = Ses();
                if (g_phase.load() != kActive || !s.control) return Error("fpv gun: no drone under control (fpv fly / hold first)");
                on ? GunsOn(s.full) : GunsOff(Alive(s.count));
                if (on && !g_guns.on) return Error("fpv gun: this drone has no weapon");
                return StatusJson();
            }, 2000);
        }
        case fm::Cmd::kFire:
            AcquireSRWLockExclusive(&g_inLock);
            g_in.fire_script = c.on;
            g_in.fire_until = c.on && c.ms ? GetTickCount64() + static_cast<ULONGLONG>(c.ms) : 0;
            ReleaseSRWLockExclusive(&g_inLock);
            return StatusJson();
        case fm::Cmd::kLaunch: {
            int req = 0, before = 0;
            const std::string tags = c.tags;
            int near_id = -1;
            if (c.on) game_jobs::Run(game_jobs::kPostSim, "fpv launch near", [&] { near_id = NearDroneJob(30.0f); return std::string("{}"); }, 1000);
            if (near_id >= 0) {
                LOG("fpv: launch: drone npcs id %d is near Rico; flying it (fpv launch new = a fresh one)", near_id);
                fm::Cmd fly;
                fly.kind = fm::Cmd::kFly;
                fly.has_target = true;
                fly.target.kind = fm::Target::kNpc;
                fly.target.npc = near_id;
                return game_jobs::Run(game_jobs::kPostSim, "fpv start", [fly] { return StartJob(fly); }, 3000);
            }
            const std::string serr = game_jobs::Run(game_jobs::kPostSim, "fpv launch", [&] { return LaunchSpawnJob(tags, &req, &before); }, 2000);
            if (!serr.empty()) return serr;
            int id = -1;  // the spawn system builds it on a later update (its entity may stream in first: up to 10 s)
            for (int t = 0; t < 50 && id < 0; ++t) {
                Sleep(200);
                const std::string r = game_jobs::Run(game_jobs::kPostSim, "fpv launch wait", [&] { id = NewDroneJob(before); return std::string("{}"); }, 1000);
                (void)r;
            }
            if (id < 0) return Error("fpv launch: no drone appeared within 10 s (request " + std::to_string(req) + "; npcs shows what spawned)");
            fm::Cmd fly;
            fly.kind = fm::Cmd::kFly;
            fly.has_target = true;
            fly.target.kind = fm::Target::kNpc;
            fly.target.npc = id;
            return game_jobs::Run(game_jobs::kPostSim, "fpv start", [fly] { return StartJob(fly); }, 3000);
        }
        case fm::Cmd::kAim:
            AcquireSRWLockExclusive(&g_inLock);
            g_in.aim_fixed = c.on;
            memcpy(g_in.aim_point, c.point, sizeof g_in.aim_point);
            ReleaseSRWLockExclusive(&g_inLock);
            return StatusJson();
        case fm::Cmd::kBoom:
            return game_jobs::Run(game_jobs::kPostSim, "fpv boom", [] {
                const std::string err = Detonate("fpv boom");
                return err.empty() ? StatusJson() : Error("fpv boom: " + err);
            }, 2000);
        case fm::Cmd::kInputClear:
            AcquireSRWLockExclusive(&g_inLock);
            g_in.script = false;
            ReleaseSRWLockExclusive(&g_inLock);
            return StatusJson();
        default:
            return Error(fm::Usage());
    }
}

}  // namespace jc3mod::features::fpv
