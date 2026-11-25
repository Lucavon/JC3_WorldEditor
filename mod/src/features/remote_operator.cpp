// Feature "remote_operator" (see remote_operator.h; research docs/research/FPV_drones.md §8.5 / §9, decompiles ghidra-projects/out/
// gun_*.c, rc_*.c, ro_*.c). Driven by fpv.cpp; installed from fpv::Install at startup.
#include "features/remote_operator.h"

#include <Windows.h>

#include <atomic>
#include <cstdio>

#include "code_patch.h"
#include "log.h"

namespace jc3mod::features::remote_operator {
namespace {

// The two "vehicle of this character" getters (CCharacter::GetVehicle -> shared_ptr<CVehicle> out; FUN_1407d5e30 = its raw pointer).
constexpr uintptr_t kGetVehicle = 0x1407d5d90, kGetVehicleRaw = 0x1407d5e30;
// §8.5: the weapon fire path's questions. R1 FUN_140991ff0 (Fire_Projectile's bookkeeping: no null check, faulted in round gun-1),
// R5 CCharacter::HasFiredVehicleWeaponRecently (settlement "liberate without firing" achievement): raw getter.
// R2 FUN_140991ff0 heat branch, R3 CCharacter::GetCurrentDamageSourceStateInfo (x3, the bullet's shooter state), R4
// CWeaponBase::Fire_Projectile_Log_Statistics: shared getter.
constexpr uintptr_t kRawSites[] = {0x140992431, 0x1407d6461};
constexpr uintptr_t kSharedSites[] = {0x140992691, 0x1407f58bf, 0x1407f5944, 0x1407f59bc, 0x140976897};
// §9.2: AI attack attribution, FUN_14075e060(character) = its AI entity handle ([character +0x2600 CAiObjectEntity] +8):
// gunfire heard (FUN_1409932c0, the weapon's user), bullet impact (CBullet::BroadcastAIImpactEvent), damaged
// (CBehaviorTreeAvatar::OnDamage x2: awareness + last attacker +0x3848), vehicle hit (CVehicle::OnVehicleHitByDamage x2).
constexpr uintptr_t kEntityOf = 0x14075e060;
constexpr uintptr_t kEntitySites[] = {0x1409936f7, 0x14091caa4, 0x14061d89d, 0x14061d969, 0x14105b84a, 0x14105b914};

// The avatar side (CVehicle, retail): AI entity CAiObjectEntity +0x4d50 (handle +0x4d58, CVehicle::UpdateAiEntityInstance_Parallel),
// driver weak_ptr +0xb08 / +0xb10 (OnEnter_DriverSeat), faction getter / setter vt+0x398 / vt+0x3a0, the game object's weak self
// reference +0x68 / +0x70 (CCharacter::GetSharedRef locks +0x68). Operator: faction FUN_14075fbf0, GetSharedRef 0x1405ef6f0.
constexpr size_t kAvatarHandle = 0x4d58, kDriverPtr = 0xb08, kDriverCtrl = 0xb10, kSelfCtrl = 0x70;
constexpr size_t kVtGetFaction = 0x398, kVtSetFaction = 0x3a0;
constexpr uintptr_t kCharFaction = 0x14075fbf0, kGetSharedRef = 0x1405ef6f0;
// boost::detail::sp_counted_base: vtable, use_count +8, weak_count +0xc; vt+8 dispose, vt+0x10 destroy.
constexpr size_t kUse = 8, kWeak = 0xc;

using PFN_Raw = uint8_t* (*)(uint8_t*);
using PFN_Shared = void* (*)(uint8_t*, void*);
using PFN_Entity = uint32_t (*)(uint8_t*);
PFN_Raw g_raw = nullptr;
PFN_Shared g_shared = nullptr;
PFN_Entity g_entity = nullptr;
int g_sites = 0, g_sitesWanted = 0;

std::atomic<uint8_t*> g_op{nullptr};
std::atomic<uint8_t*> g_avatar{nullptr};
std::atomic<uint8_t*> g_ctrl{nullptr};  // the avatar's control block, on which we hold one weak reference
std::atomic<unsigned> g_hitsRaw{0}, g_hitsShared{0}, g_hitsEntity{0};

struct Saved {
    int faction = 0, faction_set = 0;
    uint8_t* driver_ptr = nullptr;
    uint8_t* driver_ctrl = nullptr;  // the avatar's own driver (we hold its weak count while ours is in place)
    bool driver_set = false;
} g_saved;  // game thread

uintptr_t Slot(uint8_t* obj, size_t off) { return (*reinterpret_cast<uintptr_t**>(obj))[off / 8]; }
volatile long* Count(uint8_t* ctrl, size_t off) { return reinterpret_cast<volatile long*>(ctrl + off); }

void WeakRelease(uint8_t* ctrl) {
    if (ctrl && InterlockedDecrement(Count(ctrl, kWeak)) == 0) reinterpret_cast<void (*)(uint8_t*)>(Slot(ctrl, 0x10))(ctrl);
}
void UseRelease(uint8_t* ctrl) {
    if (ctrl && InterlockedDecrement(Count(ctrl, kUse)) == 0) {
        reinterpret_cast<void (*)(uint8_t*)>(Slot(ctrl, 8))(ctrl);
        WeakRelease(ctrl);
    }
}
// shared_ptr lock from a weak reference: one more use while it is above 0 (boost's add_ref_lock).
bool UseLock(uint8_t* ctrl) {
    for (;;) {
        const long n = *Count(ctrl, kUse);
        if (n <= 0) return false;
        if (InterlockedCompareExchange(Count(ctrl, kUse), n + 1, n) == n) return true;
    }
}

// The avatar when `ch` is the operator and the avatar still lives (any thread).
uint8_t* AvatarFor(uint8_t* ch) {
    if (!ch || ch != g_op.load(std::memory_order_acquire)) return nullptr;
    uint8_t* ctrl = g_ctrl.load(std::memory_order_acquire);
    if (!ctrl || *Count(ctrl, kUse) <= 0) return nullptr;
    return g_avatar.load(std::memory_order_acquire);
}

uint8_t* VehicleRawHook(uint8_t* ch) {
    if (uint8_t* a = AvatarFor(ch)) return ++g_hitsRaw, a;
    return g_raw(ch);
}
void* VehicleSharedHook(uint8_t* ch, void* out) {
    if (AvatarFor(ch)) {
        uint8_t* ctrl = g_ctrl.load(std::memory_order_acquire);
        if (UseLock(ctrl)) {
            auto* sp = static_cast<uint8_t**>(out);
            sp[0] = g_avatar.load(std::memory_order_acquire), sp[1] = ctrl;
            ++g_hitsShared;
            return out;
        }
    }
    return g_shared(ch, out);
}
uint32_t EntityOfHook(uint8_t* ch) {
    if (uint8_t* a = AvatarFor(ch)) {
        const uint32_t h = *reinterpret_cast<uint32_t*>(a + kAvatarHandle);
        if (h) return ++g_hitsEntity, h;
    }
    return g_entity(ch);
}

template <size_t N>
void Redirect(const uintptr_t (&sites)[N], uintptr_t target, void* hook, void** orig) {
    for (uintptr_t s : sites) {
        ++g_sitesWanted;
        void* o = nullptr;
        if (RedirectCall(s, target, hook, &o)) {
            ++g_sites;
            if (!*orig) *orig = o;
        } else {
            LOG("remote_operator: call site %llx not redirected (instruction differs)", static_cast<unsigned long long>(s));
        }
    }
}

// avatar->driver = operator, exactly as CVehicle::OnEnter_DriverSeat assigns it (0x141059e92..): GetSharedRef, weak count up on the
// new block, the old block's weak count handed to g_saved, the temporary shared_ptr released.
bool SetDriver(uint8_t* avatar, uint8_t* op) {
    __try {
        uint8_t* sp[2] = {};
        reinterpret_cast<void* (*)(uint8_t*, void*)>(ExeAddress(kGetSharedRef))(op, sp);
        g_saved.driver_ptr = *reinterpret_cast<uint8_t**>(avatar + kDriverPtr);
        g_saved.driver_ctrl = *reinterpret_cast<uint8_t**>(avatar + kDriverCtrl);
        if (sp[1]) InterlockedIncrement(Count(sp[1], kWeak));
        *reinterpret_cast<uint8_t**>(avatar + kDriverPtr) = sp[0];
        *reinterpret_cast<uint8_t**>(avatar + kDriverCtrl) = sp[1];
        UseRelease(sp[1]);
        g_saved.driver_set = true;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
void RestoreDriver(uint8_t* avatar) {
    if (!g_saved.driver_set) return;
    __try {
        uint8_t* ours = *reinterpret_cast<uint8_t**>(avatar + kDriverCtrl);
        *reinterpret_cast<uint8_t**>(avatar + kDriverPtr) = g_saved.driver_ptr;
        *reinterpret_cast<uint8_t**>(avatar + kDriverCtrl) = g_saved.driver_ctrl;  // its weak count was kept for it
        WeakRelease(ours);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    g_saved.driver_set = false;
}
bool SetFaction(uint8_t* avatar, uint8_t* op) {
    __try {
        g_saved.faction = reinterpret_cast<int (*)(uint8_t*)>(Slot(avatar, kVtGetFaction))(avatar);
        g_saved.faction_set = reinterpret_cast<int (*)(uint8_t*)>(ExeAddress(kCharFaction))(op);
        reinterpret_cast<void (*)(uint8_t*, int)>(Slot(avatar, kVtSetFaction))(avatar, g_saved.faction_set);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
void RestoreFaction(uint8_t* avatar) {
    __try {
        reinterpret_cast<void (*)(uint8_t*, int)>(Slot(avatar, kVtSetFaction))(avatar, g_saved.faction);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

}  // namespace

void Install() {
    Redirect(kRawSites, kGetVehicleRaw, reinterpret_cast<void*>(&VehicleRawHook), reinterpret_cast<void**>(&g_raw));
    Redirect(kSharedSites, kGetVehicle, reinterpret_cast<void*>(&VehicleSharedHook), reinterpret_cast<void**>(&g_shared));
    Redirect(kEntitySites, kEntityOf, reinterpret_cast<void*>(&EntityOfHook), reinterpret_cast<void**>(&g_entity));
    LOG("remote_operator: %d of %d call sites redirected (vehicle of the user x7, AI attack attribution x6)", g_sites, g_sitesWanted);
}

bool Installed() { return g_sites == g_sitesWanted && g_sites > 0; }
bool Active() { return g_op.load() != nullptr; }

bool Set(uint8_t* op, uint8_t* avatar, std::string* why) {
    if (!Installed()) return *why = "call redirects not installed ([fpv] enabled=1 must be set when the game starts)", false;
    if (!op || !avatar) return *why = "no operator / avatar", false;
    if (g_op.load() == op && g_avatar.load() == avatar) return true;
    Clear();
    uint8_t* ctrl = nullptr;
    __try {
        ctrl = *reinterpret_cast<uint8_t**>(avatar + kSelfCtrl);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        ctrl = nullptr;
    }
    if (!ctrl || *Count(ctrl, kUse) <= 0) return *why = "avatar has no live self reference", false;
    InterlockedIncrement(Count(ctrl, kWeak));
    g_ctrl.store(ctrl, std::memory_order_release);
    g_avatar.store(avatar, std::memory_order_release);
    const bool fac = SetFaction(avatar, op), drv = SetDriver(avatar, op);
    g_op.store(op, std::memory_order_release);  // last: the redirects answer from here on
    LOG("remote_operator: %p acts through %p (avatar AI entity %08x; faction %d -> %d %s, driver %s)", op, avatar,
        *reinterpret_cast<uint32_t*>(avatar + kAvatarHandle), g_saved.faction, g_saved.faction_set, fac ? "set" : "FAULTED",
        drv ? "set" : "FAULTED");
    return true;
}

void Clear() {
    uint8_t* op = g_op.exchange(nullptr);
    uint8_t* avatar = g_avatar.load();
    uint8_t* ctrl = g_ctrl.load();
    if (!op && !ctrl) return;
    if (avatar && ctrl && *Count(ctrl, kUse) > 0) {
        RestoreDriver(avatar);
        RestoreFaction(avatar);
    } else if (g_saved.driver_set) {  // the avatar is gone: its destructor released the operator's weak count with its driver slot;
        WeakRelease(g_saved.driver_ctrl);  // the count we kept for its own old driver is ours to give back
        g_saved.driver_set = false;
    }
    g_avatar.store(nullptr);
    g_ctrl.store(nullptr);
    WeakRelease(ctrl);
    LOG("remote_operator: cleared (redirect answers: vehicle raw %u, shared %u, AI entity %u)", g_hitsRaw.load(), g_hitsShared.load(),
        g_hitsEntity.load());
}

std::string StatusJson() {
    uint8_t* a = g_avatar.load();
    char b[320];
    snprintf(b, sizeof b,
             ",\"operator\":{\"installed\":%s,\"sites\":%d,\"active\":%s,\"avatar_entity\":\"%08x\",\"faction\":[%d,%d],"
             "\"hits\":{\"vehicle_raw\":%u,\"vehicle_shared\":%u,\"ai_entity\":%u}}",
             Installed() ? "true" : "false", g_sites, g_op.load() ? "true" : "false",
             a && AvatarFor(g_op.load()) ? *reinterpret_cast<uint32_t*>(a + kAvatarHandle) : 0u, g_saved.faction, g_saved.faction_set,
             g_hitsRaw.load(), g_hitsShared.load(), g_hitsEntity.load());
    return b;
}

}  // namespace jc3mod::features::remote_operator
