// `obj damage` (see obj_damage.h). Traces 2026-10-24 (ghidra-projects/out/od_a.c .. od_c.c, retail exe):
//
// Pointers: the object map hands out the CGameObject sub-object (`go`); CRigidObject and CDamageController both keep it at
// +8 of the full object (CPhysicsGameObject = IPfxGameObject +0, CGameObject +8; CRigidObject::OnDamage uses this+8 as the
// CGameObject and reads motion bits at +0x4f4 = live_objects' go+0x4ec). The full object's primary vtable (the CDamageable one):
//   +0xa0 OnDamage(CDamageMsg&) -> short   (CRigidObject 0x140cdd8f0, CDamageController 0x140bfb550)
//   +0xd0 SetHealth(short, CDamageMsg*)    (CDamageable 0x14089a150)   +0xd8 GetHealth (0x1407ee340: short +0x232)
//   +0xe0 IsDestroyed                       +0x108 OnDestroyed
// CDamageable (retail offsets from SetHealth / OnDamage, full object): max health short +0x1b0, min +0x1b2, m_Destroyed +0x22e,
// m_Invulnerable +0x22f, current short +0x232, last +0x234; CDamageController m_WasDestroyed = bit 1 of +0x259 (the May PDB has
// all of these 0x2c-0x30 higher).
// CRigidObject linked controllers: 3 weak_ptr<CDamageController> at full+0x460 (px = the controller's full object, pn +8; use
// count at pn+8), as InflictDamageOnDamageController / GetHealth(int) / SetHealth(short,int,msg) read them.
// CDamageController::OnDamage: not destroyed and not invulnerable -> CDamageable damage (CalculateDamage +0xc8 = armor per
// DMG_TYPE, then SetHealth(cur - dmg) -> OnDestroyed when <= 0: on_destroy events, BurstQueues, the next stage); the hit that
// destroys it re-sends the overflow to itself, and a destroyed controller passes every hit to its first child CDamageController
// (children vector go+0x80, 16-byte entries, CGameObject* first).
// CDamageMsg (0xc8 bytes, May layout = retail Clear): +0x38 position, +0x44 direction, +0x50 damager position, +0x5c impulse,
// +0x60 short damage, +0x64 flags (Clear: 1), +0x68 faction (-1), +0x74 local damage (1). Destructor 0x1404edf50.
#include "features/obj_damage.h"

#include <Windows.h>

#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>

#include "code_patch.h"
#include "features/game_jobs.h"
#include "features/live_objects.h"
#include "features/obj_damage_math.h"
#include "features/pick_math.h"
#include "log.h"

namespace jc3mod::features::obj_damage {
namespace {

namespace om = jc3mod::obj_damage_math;
namespace pm = jc3mod::pick_math;

constexpr uintptr_t kDamageMsgCtor = 0x1404f1fc0, kDamageMsgDtor = 0x1404edf50;
constexpr uintptr_t kControllerOnDamage = 0x140bfb550;
constexpr uintptr_t kRigidSetTransform = 0x140c26bf0;  // go vtable +0x98 of the CRigidObject family (live_objects)
constexpr size_t kFullToGo = 8;
constexpr size_t kVtOnDamage = 0xa0, kVtGoSetTransform = 0x98, kVtGoGetTransform = 0xa8;
constexpr size_t kMaxHealth = 0x1b0, kMinHealth = 0x1b2, kDestroyed = 0x22e, kInvulnerable = 0x22f, kCurHealth = 0x232;
constexpr size_t kCtrlFlags = 0x259;
constexpr size_t kRigidControllers = 0x460;
constexpr size_t kGoChildren = 0x80;
constexpr size_t kMsgSize = 0xc8, kMsgPos = 0x38, kMsgDir = 0x44, kMsgDamagerPos = 0x50, kMsgImpulse = 0x5c, kMsgDamage = 0x60,
                 kMsgFlags = 0x64;
constexpr int kMaxChain = 16, kMaxChildren = 256;

std::string Error(const std::string& msg) { return "{\"ok\":false,\"error\":" + game_jobs::Quote(msg) + "}"; }

bool SafeRead(const void* p, void* out, size_t n) {
    __try {
        memcpy(out, p, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

template <typename T>
bool Rd(const uint8_t* p, size_t off, T* v) { return p && SafeRead(p + off, v, sizeof(T)); }

bool InExe(uintptr_t a) {
    const uintptr_t lo = ExeAddress(0x140000000);
    return a >= lo && a < lo + 0x4000000;
}

// Slot `off` of the vtable at `obj`, 0 when it does not point into the exe.
uintptr_t Slot(const uint8_t* obj, size_t off) {
    uintptr_t vt = 0, f = 0;
    if (!Rd(obj, 0, &vt) || !InExe(vt) || !SafeRead(reinterpret_cast<void*>(vt + off), &f, 8) || !InExe(f)) return 0;
    return f;
}

// RTTI name of the most derived class (any of its vtables names it), "" when not polymorphic.
std::string ClassOf(const uint8_t* obj) {
    const uintptr_t lo = ExeAddress(0x140000000);
    uintptr_t vt = 0, col = 0;
    uint32_t td = 0;
    char name[128] = {};
    if (!Rd(obj, 0, &vt) || !InExe(vt) || !SafeRead(reinterpret_cast<void*>(vt - 8), &col, 8) || !InExe(col)) return "";
    if (!SafeRead(reinterpret_cast<void*>(col + 12), &td, 4) || !SafeRead(reinterpret_cast<void*>(lo + td + 0x10), name, sizeof name - 1)) return "";
    std::string s = name;
    if (s.rfind(".?AV", 0) != 0) return "";
    s = s.substr(4);
    const size_t at = s.find("@@");
    return at == std::string::npos ? s : s.substr(0, at);
}

bool IsRigid(const uint8_t* go) { return Slot(go, kVtGoSetTransform) == ExeAddress(kRigidSetTransform); }

// A full object is a CDamageController the engine's way: its go names the class and its OnDamage is the traced one.
bool IsController(const uint8_t* full) {
    return full && ClassOf(full + kFullToGo) == "CDamageController" && Slot(full, kVtOnDamage) == ExeAddress(kControllerOnDamage);
}

std::string OidOf(const uint8_t* go) {
    uint64_t key = 0;
    if (!live_objects::KeyOfLoaded(go, &key, nullptr)) return "";
    char b[24];
    const uint64_t o = pm::UserDataOfKey(key) ? key : pm::Oid48FromKey(key);
    snprintf(b, sizeof b, o >> 48 ? "%016llx" : "%012llx", static_cast<unsigned long long>(o));
    return b;
}

// Live linked controllers of a CRigidObject (full object), up to 3.
int LinkedControllers(const uint8_t* rigid_full, uint8_t* out[3]) {
    int n = 0;
    for (int i = 0; i < 3; ++i) {
        uint8_t* px = nullptr;
        uint8_t* pn = nullptr;
        int uses = 0;
        if (!Rd(rigid_full, kRigidControllers + 16 * i, &px) || !Rd(rigid_full, kRigidControllers + 16 * i + 8, &pn)) continue;
        if (!px || !pn || !Rd(pn, 8, &uses) || uses <= 0 || !IsController(px)) continue;
        out[n++] = px;
    }
    return n;
}

// Child CDamageControllers of a game object (go), in vector order; the engine forwards to the first one.
int ChildControllers(const uint8_t* go, uint8_t** out, int cap) {
    uint8_t* begin = nullptr;
    uint8_t* end = nullptr;
    if (!Rd(go, kGoChildren, &begin) || !Rd(go, kGoChildren + 8, &end) || !begin || end < begin) return 0;
    const int kids = static_cast<int>((end - begin) / 16);
    int n = 0;
    for (int i = 0; i < kids && i < kMaxChildren && n < cap; ++i) {
        uint8_t* child = nullptr;
        if (!Rd(begin, 16 * i, &child) || !child) continue;
        uint8_t* full = child - kFullToGo;
        if (IsController(full)) out[n++] = full;
    }
    return n;
}

bool Destroyed(const uint8_t* full) {
    uint8_t d = 0;
    int16_t cur = 0;
    return Rd(full, kDestroyed, &d) && Rd(full, kCurHealth, &cur) && (d || cur < 1);
}

std::string ControllerJson(const uint8_t* full) {
    int16_t mx = 0, mn = 0, cur = 0;
    uint8_t d = 0, inv = 0, fl = 0;
    Rd(full, kMaxHealth, &mx), Rd(full, kMinHealth, &mn), Rd(full, kCurHealth, &cur);
    Rd(full, kDestroyed, &d), Rd(full, kInvulnerable, &inv), Rd(full, kCtrlFlags, &fl);
    char b[200];
    snprintf(b, sizeof b, ",\"health\":%d,\"max\":%d,\"min\":%d,\"destroyed\":%s,\"was_destroyed\":%s,\"invulnerable\":%s}", cur, mx, mn,
             d || cur < 1 ? "true" : "false", (fl & 2) ? "true" : "false", inv ? "true" : "false");
    return "{\"oid\":" + game_jobs::Quote(OidOf(full + kFullToGo)) + ",\"cls\":" + game_jobs::Quote(ClassOf(full + kFullToGo)) + b;
}

// The controllers a hit on `roots` can reach: each root, then its first-child chain (where a destroyed stage sends its hits).
int Chain(uint8_t* const* roots, int nroots, uint8_t** out, int cap) {
    int n = 0;
    auto seen = [&](const uint8_t* p) {
        for (int i = 0; i < n; ++i)
            if (out[i] == p) return true;
        return false;
    };
    for (int r = 0; r < nroots; ++r) {
        uint8_t* c = roots[r];
        for (int depth = 0; c && depth < kMaxChain && n < cap && !seen(c); ++depth) {
            out[n++] = c;
            uint8_t* next[1] = {};
            c = ChildControllers(c + kFullToGo, next, 1) ? next[0] : nullptr;
        }
    }
    return n;
}

struct Target {
    uint8_t* go = nullptr;    // what the oid named
    uint8_t* hit = nullptr;   // full object whose OnDamage gets the message
    const char* via = "";
    uint8_t* roots[8] = {};   // controllers the hit reaches first
    int nroots = 0;
};

std::string StateJson(const Target& t) {
    std::string o = "{";
    if (IsRigid(t.go)) {
        uint8_t* full = t.go - kFullToGo;
        const uintptr_t is_destroyed = Slot(full, 0xe0);
        bool d = false;
        if (is_destroyed) d = reinterpret_cast<bool (*)(uint8_t*)>(is_destroyed)(full);
        o += "\"rigid\":{\"oid\":" + game_jobs::Quote(OidOf(t.go)) + ",\"cls\":" + game_jobs::Quote(ClassOf(t.go)) +
             ",\"destroyed\":" + (d ? "true" : "false") + "},";
    }
    uint8_t* chain[48] = {};
    const int n = Chain(t.roots, t.nroots, chain, 48);
    o += "\"controllers\":[";
    for (int i = 0; i < n; ++i) o += (i ? "," : "") + ControllerJson(chain[i]);
    return o + "]}";
}

bool ChainAlive(const Target& t) {
    uint8_t* chain[48] = {};
    const int n = Chain(t.roots, t.nroots, chain, 48);
    for (int i = 0; i < n; ++i)
        if (!Destroyed(chain[i])) return true;
    return false;
}

// Picks what gets the hit (see obj_damage.h). False + *why when the object cannot take damage.
bool Resolve(uint8_t* go, Target* t, std::string* why) {
    t->go = go;
    uint8_t* full = go - kFullToGo;
    if (IsController(full)) {
        t->hit = full, t->via = "controller", t->roots[0] = full, t->nroots = 1;
        return true;
    }
    if (!IsRigid(go)) return *why = "not a damageable object (" + ClassOf(go) + "): give a CRigidObject or a CDamageController", false;
    if (!Slot(full, kVtOnDamage)) return *why = "CRigidObject without an OnDamage slot", false;
    t->nroots = LinkedControllers(full, t->roots);
    if (t->nroots) {
        t->hit = full, t->via = "rigid";
        return true;
    }
    uint8_t* kids[8] = {};
    const int nk = ChildControllers(go, kids, 8);
    for (int i = 0; i < nk; ++i) t->roots[t->nroots++] = kids[i];
    for (int i = 0; i < nk; ++i) {
        if (!Destroyed(kids[i])) {
            t->hit = kids[i], t->via = "child_controller";
            return true;
        }
    }
    if (nk) {  // every child stage is down: a hit still goes to the first one, which passes it on (or does nothing)
        t->hit = kids[0], t->via = "child_controller";
        return true;
    }
    return *why = "this CRigidObject has no damage controller (linked or child): it can never be destroyed", false;
}

bool WorldPos(uint8_t* go, float pos[3]) {
    const uintptr_t get = Slot(go, kVtGoGetTransform);
    float xf[16] = {};
    if (!get || !reinterpret_cast<bool (*)(uint8_t*, float*)>(get)(go, xf)) return false;
    memcpy(pos, xf + 12, sizeof(float) * 3);
    return std::isfinite(pos[0]) && std::isfinite(pos[1]) && std::isfinite(pos[2]);
}

// One hit through the engine: a CDamageMsg like DoReactToHit's (no damager, no impulse), the target's OnDamage, the destructor.
int Hit(uint8_t* full, const float pos[3], int amount, uint32_t flags) {
    alignas(16) uint8_t msg[0x100] = {};
    reinterpret_cast<void* (*)(void*)>(ExeAddress(kDamageMsgCtor))(msg);
    static_assert(kMsgSize <= sizeof msg);
    const float dir[3] = {0, -1, 0}, from[3] = {pos[0], pos[1] + 5.0f, pos[2]};
    memcpy(msg + kMsgPos, pos, 12);
    memcpy(msg + kMsgDir, dir, 12);
    memcpy(msg + kMsgDamagerPos, from, 12);
    *reinterpret_cast<float*>(msg + kMsgImpulse) = 0;
    *reinterpret_cast<int16_t*>(msg + kMsgDamage) = static_cast<int16_t>(amount);
    *reinterpret_cast<uint32_t*>(msg + kMsgFlags) = flags;
    const int16_t dealt = reinterpret_cast<int16_t (*)(uint8_t*, void*)>(Slot(full, kVtOnDamage))(full, msg);
    reinterpret_cast<void (*)(void*)>(ExeAddress(kDamageMsgDtor))(msg);
    return dealt;
}

std::string DamageJob(const om::Request& r, uint64_t oid) {
    std::string cls;
    uint8_t* go = live_objects::FindLoaded(oid, &cls);
    if (!go) return Error("object " + r.oid + " not loaded (location out of streaming range, or not in this build)");
    Target t;
    std::string why;
    if (!Resolve(go, &t, &why)) return Error("obj damage " + r.oid + ": " + why);
    const std::string before = StateJson(t);
    int hits = 0, dealt = 0;
    if (!r.state_only) {
        float pos[3] = {};
        if (!WorldPos(go, pos)) return Error("obj damage " + r.oid + ": no world transform");
        do {
            dealt += Hit(t.hit, pos, r.amount, r.flags);
            ++hits;
            if (!r.kill || !ChainAlive(t)) break;
            std::string again;
            if (!Resolve(go, &t, &again)) break;  // a rigid whose linked stages are gone keeps its roots; children re-picked
        } while (hits < om::kMaxKillHits);
        LOG("obj_damage: %s %s via %s: %s %d x%d -> dealt %d", r.oid.c_str(), cls.c_str(), t.via, r.type.c_str(), r.amount, hits, dealt);
    }
    char b[200];
    snprintf(b, sizeof b, ",\"via\":\"%s\",\"type\":\"%s\",\"flags\":%u,\"amount\":%d,\"hits\":%d,\"dealt\":%d,\"chain_alive\":%s", t.via,
             r.type.c_str(), r.flags, r.state_only ? 0 : r.amount, hits, dealt, ChainAlive(t) ? "true" : "false");
    std::string o = "{\"ok\":true,\"oid\":" + game_jobs::Quote(r.oid) + ",\"cls\":" + game_jobs::Quote(cls) + b + ",\"before\":" + before;
    return r.state_only ? o + "}" : o + ",\"after\":" + StateJson(t) + "}";
}

}  // namespace

std::string Handle(const std::vector<std::string>& args) {
    om::Request r;
    std::string err;
    if (!om::Parse(args, &r, &err)) return Error(err);
    uint64_t oid = 0;
    if (!pm::ParseOid(r.oid.c_str(), &oid)) return Error("obj damage: bad oid '" + r.oid + "' (12 or 16 hex digits, or <loc>:<oid48>)");
    return game_jobs::Run(game_jobs::kPostSim, "obj damage", [r, oid] { return DamageJob(r, oid); }, 2000);
}

}  // namespace jc3mod::features::obj_damage
