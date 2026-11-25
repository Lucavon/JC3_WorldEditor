// D1 pick / obj get / obj move (see live_objects.h; traces in docs/research/L1_live_link.md §3b, §4, §5e).
//
// Object lookup: the global CGameObjectMap (boost::unordered_map<SObjectID, weak_ptr<CGameObject>>), lock pointer
// [0x142d587d0], bucket count 0x142d587e0, size 0x142d587e8, buckets [0x142d58800]; node: next +0, hash +8, key +0x10,
// weak_ptr px +0x18 (the CGameObject sub-object), pn +0x20 (use count at pn+8). The bucket of a key is
// pick_math::ObjMapHash(key) & (count - 1) (the hasher of CGameObject::SetObjectIDAndAlias 0x140503570). A key with a
// non-zero user-data word is found by a full walk comparing the 48-bit part.
//
// CGameObject (the map's pointer; vtable calls take it as `this`): vtable +0x98 SetTransform, +0xa8 GetTransform(CMatrix4f*)
// (CRigidObject: copies T1), +0xc0 local transform pointer (CRigidObject: +0x318); m_OwnerLocationInfo +0x50 (SLocationInfo,
// title char* +0x20); children vector +0x80/+0x88 (16-byte entries, CGameObject* first). CRigidObject family = vtable +0x98
// is CRigidObject's 0x140c26bf0 (l1_b.c: writes only without a body or when keyframed): physics instance +0x358, motion bits
// (u16 +0x4ec & 3: 0/1 static, 2 keyframed, 3 dynamic; bit 7 = follows its parent), T0 +0x388, T1 +0x3c8. Physics instance
// vtable +0x78 = CPfxRigidBody::SetTransform 0x14024eb80 (subtracts the world origin, renormalizes, sets the Havok body).
#include "features/live_objects.h"
#include "features/live_locations.h"

#include <Windows.h>

#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <map>
#include <mutex>
#include <set>
#include <string>

#include "code_patch.h"
#include "features/camera.h"
#include "features/game_jobs.h"
#include "features/ld_select.h"
#include "features/ld_static.h"
#include "features/live_frame.h"
#include "features/live_roads.h"
#include "features/pick_math.h"
#include "log.h"

namespace jc3mod::features::live_objects {
namespace {

namespace pm = jc3mod::pick_math;

constexpr uintptr_t kObjMapLock = 0x142d587d0;
constexpr uintptr_t kObjMapBucketCount = 0x142d587e0;
constexpr uintptr_t kObjMapSize = 0x142d587e8;
constexpr uintptr_t kObjMapBuckets = 0x142d58800;
constexpr uintptr_t kPhysicsSystem = 0x142edc120;   // CPhysicsSystem*
constexpr uintptr_t kCastRay = 0x140286740;          // bool (this, CRay3*, float min, float max, info*, filter*, uint flags, int layer)
constexpr uintptr_t kCastRayTerrain = 0x140286ce0;   // bool (this, CRay3*, float min, float max, info*)
constexpr uintptr_t kRayInfoCtor = 0x1401d95a0;      // CCastRayInfo::CCastRayInfo (0x48 bytes; the derived one, see editor_ops)
constexpr uintptr_t kRigidSetTransform = 0x140c26bf0;
constexpr uintptr_t kPfxRigidBodySetTransform = 0x14024eb80;
constexpr int kQueryLayer = 21;                      // jc3vr PhysicsSystem::QUERY_LAYER (the player's aim query)

// CCastRayInfoBase (May PDB, decompiled CastRay l1_a.c): normal +0x8, hit fraction +0x14, hit SObjectID +0x18, shape user
// data +0x20, shape key +0x28, body id +0x30.
constexpr size_t kInfoNormal = 0x8, kInfoFraction = 0x14, kInfoObjectId = 0x18, kInfoShapeKey = 0x28, kInfoBodyId = 0x30;

constexpr size_t kGoOwner = 0x50, kGoChildren = 0x80, kGoId = 0xa6;
constexpr size_t kLocTitle = 0x20;
constexpr size_t kVtInitTransform = 0x90, kVtSetTransform = 0x98, kVtGetTransform = 0xa8, kVtLocal = 0xc0;
constexpr uintptr_t kRigidInitTransform = 0x140c26b70;  // CRigidObject::InitTransform (d1b_a.c)
// CPfxRigidBody::SetVelocity / SetAngularVelocity (not virtual; d1c_a.c): hknp body velocity (FUN_1414cc710 / cc7d0) when the
// body is not static. D1c: InitTransform keeps a dynamic body's velocity, so a 30 Hz stream of moves let gravity build up
// speed between moves (in-game the barrel ended 9 m off); every move of a dynamic prop zeroes both.
constexpr uintptr_t kPfxSetVelocity = 0x14024e5d0, kPfxSetAngularVelocity = 0x14024e6c0;
constexpr size_t kRigidPfx = 0x358, kRigidT0 = 0x388, kRigidT1 = 0x3c8, kRigidMotion = 0x4ec;
constexpr size_t kPfxVtSetTransform = 0x78;
// LM2c scenery routes (lm2c_a.c, lm2c_e.c): SetTransform (+0x98) of these classes only stores the matrix, nothing redraws it.
// Light: InitTransform `0x140483120` (T0 +0x108 = T1 +0x148 = xf, writes position + axes into the render light +0x188), then
// UpdateLight `0x140496d10` (its UpdateRender +0x70 body: the per-type axes). Decal: InitTransform `0x1404e06c0` (+0x108 = xf,
// `0x1404d5440` rebuilds the descriptor and re-allocates the static decal in place, CSSDecalSystem::AllocStaticDecal with
// the old id +0x148). Emitter: SetTransform `0x140953840` writes +0x1b8; attached effects with a FIRST_FRAME rotation or
// translation mode took their transform at spawn, so such an emitter is restarted the way Enable does (Stop `0x1409539b0`,
// start `0x140953880` = the Play event's path); fully attached ones follow by themselves (LM2c-5 below).
constexpr uintptr_t kLightSetTransform = 0x1404830f0, kLightInitTransform = 0x140483120, kLightUpdate = 0x140496d10;
constexpr uintptr_t kDecalSetTransform = 0x1404cc3a0, kDecalInitTransform = 0x1404e06c0;
constexpr uintptr_t kEmitterSetTransform = 0x140953840, kEmitterStop = 0x1409539b0, kEmitterStart = 0x140953880;
// LM2c-4 (lm2c_m..o.c): an emitter's attached effects take their transform at spawn through slot +0x160 GetPerceptionPoint
// `0x140961580`, which first rebuilds +0x1b8 = local (+0x158, setter slot +0xc8 `0x140953780`) x parent; so a parented
// emitter restarted after a world-only write respawns at its OLD place. Its local is set like a light's.
constexpr uintptr_t kEmitterSetLocal = 0x140953780;
constexpr size_t kEmitterFlags = 0x198, kEmitterCount = 0x19c;  // flags: bit 0 enabled, bit 1 auto-start; count: spawns left (-1 endless)
// LM2c-5 (gdll_a.c, gdll_b.c): the emitter's CAttachedEffectContainer is at +0xc8, its playing SAttachedInstance list
// (m_PlayingInstances) at +0xf8 (container +0x30; next +0x98), guarded by the emitter's effect lock (CRITICAL_SECTION* +0x220,
// as Stop / start take it). SAttachedInstance: m_RotationMode +0x4c, m_TranslationMode +0x50 (0 ATTACHED, 1 FIRST_FRAME),
// m_EffectInstance +0x68 (SEffectInstanceData*: m_State +0x198, m_WorldMatrixT1 +0x1dc = where the particles spawn),
// m_IsEffectActive +0x1e9. Every post-sim, SAttachedInstance::UpdateTransform (0x140453d00) re-reads the emitter transform
// (GetEffectTransform -> slot +0x160 GetPerceptionPoint -> +0x1b8) when the rotation mode is ATTACHED(_RANDOM_ROLL) (0 / 2) or
// the translation mode ATTACHED (0); FIRST_FRAME keeps the spawn rotation (+0xa0) / position (+0xe0) (FUN_14044c2f0). So an
// emitter whose instances are all fully attached follows a SetTransform by itself (no restart: no particle pop during a
// drag); any FIRST_FRAME instance (town_01 chimney_smoke: rotation 1, translation 1) needs the Stop + start respawn.
constexpr size_t kEmitterLock = 0x220, kEmitterInstances = 0xf8;
constexpr size_t kInstNext = 0x98, kInstRot = 0x4c, kInstTrans = 0x50, kInstFx = 0x68, kInstActive = 0x1e9;
constexpr size_t kFxState = 0x198, kFxWorldT1 = 0x1dc;
constexpr int kMaxInstances = 8;
// LM2c-2 (lm2c_h..k.c): the render light (+0x188, NGraphicsEngine::CLight from the light manager 0x142ed0e70, point list +0xb8
// / spot list +0x80c0, capped at 0xfc0 / 0x1000) is culled and sorted from CLight +0x14 (position) and +0x40 (radius) every
// frame by CLightManager::Update `0x1400e9e80`, so writing it is enough. But a light or decal with a parent (lamp, building)
// is re-placed every post-sim as local (+0xc8) x parent (UpdatePostSim `0x1404a20a0` / `0x1404ed730`), which undoes a world
// write; so the local is set too (slot +0xc8, light `0x140496480`), as the engine's own attach does. Slot +0x150
// (`0x1404edd10`) re-adds the object to the update lists GetRequiredUpdates asks for (vanilla SetTransform calls it).
constexpr uintptr_t kGetParentTransform = 0x1404e6760;  // CGameObject::GetParentTransform(CMatrix4f*) (parent's +0xa0)
constexpr size_t kVtSetLocal = 0xc8, kVtRefreshUpdates = 0x150;
constexpr size_t kLightRender = 0x188, kLightEnabled = 0x1e8;
constexpr size_t kCLightOn = 0x0, kCLightPos = 0x14, kCLightRadius = 0x40, kCLightType = 0x61;  // type & 3: 0 point, 1 spot
constexpr int kMaxChildren = 64, kMaxDepth = 4;
constexpr size_t kMaxBatch = 64;  // objects per `obj move` line (~10 KB, under the 64 KB line cap)

struct Ray3 {
    float origin[3];
    float direction[3];
};

pm::MoveTable g_moves;
std::mutex g_logLock;
std::set<std::string> g_logged;  // "route:class" messages already logged once

void LogOnce(const std::string& key, const char* fmt, const char* a, const char* b) {
    std::lock_guard<std::mutex> l(g_logLock);
    if (!g_logged.insert(key).second) return;
    LOG(fmt, a, b);
}

std::string Error(const std::string& msg) { return "{\"ok\":false,\"error\":" + game_jobs::Quote(msg) + "}"; }

// An object id as the editor sends it: 12 hex digits for an objectid48, 16 for a full map key (>= 2^48: a user-data word is set, e.g.
// one of several live-spawned instances of the same slot, docs/live-spawn.md), so a reply echoes exactly what was asked.
std::string Hex48(uint64_t v) {
    char b[24];
    snprintf(b, sizeof b, v >> 48 ? "%016llx" : "%012llx", static_cast<unsigned long long>(v));
    return b;
}

std::string Hex64(uint64_t v) {
    char b[24];
    snprintf(b, sizeof b, "%016llx", static_cast<unsigned long long>(v));
    return b;
}

std::string Floats(const float* v, int n, const char* fmt = "%.4f") {
    std::string o = "[";
    char b[32];
    for (int i = 0; i < n; ++i) {
        snprintf(b, sizeof b, fmt, std::isfinite(v[i]) ? v[i] : 0.0f);
        o += (i ? "," : "") + std::string(b);
    }
    return o + "]";
}

bool SafeRead(const void* p, void* out, size_t n) {
    __try {
        memcpy(out, p, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// RTTI class name of a polymorphic object (".?AVCRigidObject@@" -> "CRigidObject"), "" when not one.
std::string ClassOf(const uint8_t* obj) {
    const uint64_t lo = ExeAddress(0x140000000), hi = lo + 0x4000000;
    uint64_t vt = 0, col = 0;
    uint32_t td = 0;
    char name[128] = {};
    if (!obj || !SafeRead(obj, &vt, 8) || vt < lo || vt >= hi || !SafeRead(reinterpret_cast<void*>(vt - 8), &col, 8)) return "";
    if (col < lo || col >= hi || !SafeRead(reinterpret_cast<void*>(col + 12), &td, 4)) return "";
    if (!SafeRead(reinterpret_cast<void*>(lo + td + 0x10), name, sizeof name - 1)) return "";
    std::string s = name;
    if (s.rfind(".?AV", 0) != 0) return "";
    s = s.substr(4);
    const size_t at = s.find("@@");
    return at == std::string::npos ? s : s.substr(0, at);
}

uintptr_t VSlot(const uint8_t* obj, size_t slot) {
    return (*reinterpret_cast<uintptr_t* const*>(obj))[slot / 8];
}

// --- object map (game thread) ------------------------------------------------------------------------------------

uint8_t* Alive(uint8_t* node) {
    auto px = *reinterpret_cast<uint8_t**>(node + 0x18);
    auto pn = *reinterpret_cast<uint8_t**>(node + 0x20);
    return px && pn && *reinterpret_cast<int*>(pn + 8) > 0 ? px : nullptr;
}

// Walks the map (its lock held by the caller). Exact key first (its own bucket); then, with `walk`, any key with the same
// 48-bit id (another user-data word). Plain C (SEH-safe): a fault returns null and the caller still unlocks.
uint8_t* WalkMap(uint64_t key, bool walk, uint64_t bc, uint64_t size, uint8_t** buckets, uint64_t* found_key) {
    __try {
        const uint64_t h = pm::ObjMapHash(key), b = h & (bc - 1);
        if (uint8_t* prev = buckets[b]) {
            for (uint8_t* node = *reinterpret_cast<uint8_t**>(prev); node; node = *reinterpret_cast<uint8_t**>(node)) {
                const uint64_t nh = *reinterpret_cast<uint64_t*>(node + 8);
                if ((nh & (bc - 1)) != b) break;
                if (nh == h && *reinterpret_cast<uint64_t*>(node + 0x10) == key) {
                    *found_key = key;
                    return Alive(node);
                }
            }
        }
        if (!walk) return nullptr;
        const uint64_t want = key & 0x0000ffffffffffffull;
        uint64_t walked = 0;
        for (uint64_t i = 0; i < bc && walked <= size + 16; ++i) {
            uint8_t* prev = buckets[i];
            if (!prev) continue;
            for (uint8_t* node = *reinterpret_cast<uint8_t**>(prev); node; node = *reinterpret_cast<uint8_t**>(node)) {
                if ((*reinterpret_cast<uint64_t*>(node + 8) & (bc - 1)) != i) break;
                ++walked;
                const uint64_t k = *reinterpret_cast<uint64_t*>(node + 0x10);
                if ((k & 0x0000ffffffffffffull) != want) continue;
                if (uint8_t* px = Alive(node)) {
                    *found_key = k;
                    return px;
                }
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return nullptr;
}

// The live CGameObject* for a key, or null (walk: also any key with the same 48-bit id).
uint8_t* FindObject(uint64_t key, uint64_t* found_key, bool walk = true) {
    auto lock = *reinterpret_cast<CRITICAL_SECTION**>(ExeAddress(kObjMapLock));
    const uint64_t bc = *reinterpret_cast<uint64_t*>(ExeAddress(kObjMapBucketCount));
    const uint64_t size = *reinterpret_cast<uint64_t*>(ExeAddress(kObjMapSize));
    auto buckets = *reinterpret_cast<uint8_t***>(ExeAddress(kObjMapBuckets));
    if (!lock || !buckets || !bc || (bc & (bc - 1))) return nullptr;
    EnterCriticalSection(lock);
    uint8_t* hit = WalkMap(key, walk, bc, size, buckets, found_key);
    LeaveCriticalSection(lock);
    return hit;
}

// Game thread only (all jobs run on post-sim). oid48 -> the full key a full walk found (user-data word != 0), so later
// lookups take the bucket path; oid48 -> tick of the last full-walk miss, so an object that is not loaded costs at most one
// walk a second however fast the editor streams moves for it.
std::map<uint64_t, uint64_t> g_keyOf;
std::map<uint64_t, ULONGLONG> g_missAt;
constexpr ULONGLONG kMissRetryMs = 1000;
constexpr size_t kCacheMax = 4096;

uint8_t* FindByOid(uint64_t oid48, uint64_t* found_key) {
    if (oid48 >> 48) return FindObject(oid48, found_key, false);  // a full key (16 hex digits): exactly that object
    const uint64_t plain = pm::KeyFromOid48(oid48);
    auto it = g_keyOf.find(oid48);
    if (uint8_t* go = FindObject(it != g_keyOf.end() ? it->second : plain, found_key, false)) return go;
    if (it != g_keyOf.end()) g_keyOf.erase(it);
    const ULONGLONG now = GetTickCount64();
    auto miss = g_missAt.find(oid48);
    if (miss != g_missAt.end() && now - miss->second < kMissRetryMs) return nullptr;
    uint8_t* go = FindObject(plain, found_key, true);
    if (!go) {
        if (g_missAt.size() >= kCacheMax) g_missAt.clear();
        g_missAt[oid48] = now;
        return nullptr;
    }
    g_missAt.erase(oid48);
    if (*found_key != plain) {
        if (g_keyOf.size() >= kCacheMax) g_keyOf.clear();
        g_keyOf[oid48] = *found_key;
    }
    return go;
}

std::string LocationOf(const uint8_t* go) {
    const uint8_t* info = nullptr;
    const char* title = nullptr;
    char buf[200] = {};
    if (!SafeRead(go + kGoOwner, &info, 8) || !info || !SafeRead(info + kLocTitle, &title, 8) || !title) return "";
    if (!SafeRead(title, buf, sizeof buf - 1)) return "";
    return buf;
}

bool IsRigid(const uint8_t* go) { return VSlot(go, kVtSetTransform) == ExeAddress(kRigidSetTransform); }

bool GetWorld(uint8_t* go, float xf[16]) {
    return reinterpret_cast<bool (*)(uint8_t*, float*)>(VSlot(go, kVtGetTransform))(go, xf);
}

// How MoveOne would move it ("" + *why when it can't).
std::string RouteOf(const uint8_t* go, bool any, std::string* why) {
    if (IsRigid(go)) {
        const auto pfx = *reinterpret_cast<uint8_t* const*>(go + kRigidPfx);
        const uint16_t bits = *reinterpret_cast<const uint16_t*>(go + kRigidMotion);
        const int motion = bits & 3;
        if (motion == 2 && (bits & 0x80)) {
            *why = "attached to its parent (keyframed, follows the parent's transform): move the parent";
            return "";
        }
        if (!pfx || motion == 2) return pfx ? "rigid_keyframed" : "rigid_nobody";
        if (VSlot(pfx, kPfxVtSetTransform) != ExeAddress(kPfxRigidBodySetTransform)) {
            *why = "physics instance " + ClassOf(pfx) + " is not a CPfxRigidBody";
            return "";
        }
        return motion == 3 ? "rigid_dynamic" : "rigid_static";
    }
    if (any) {
        const uintptr_t set = VSlot(go, kVtSetTransform), init = VSlot(go, kVtInitTransform);
        if (set == ExeAddress(kLightSetTransform) && init == ExeAddress(kLightInitTransform)) return "light";
        if (set == ExeAddress(kDecalSetTransform) && init == ExeAddress(kDecalInitTransform)) return "decal";
        if (set == ExeAddress(kEmitterSetTransform)) return "effect";
        // RL-9: a CJunctionObject's SetTransform is CGameObject's (a no-op); it is placed by its own InitTransform (live_roads)
        if (live_roads::IsJunction(go)) return "junction";
        return "generic";
    }
    *why = "class " + ClassOf(go) + " is not cleared for live moves (CRigidObject family only; `any` tries SetTransform)";
    return "";
}

void WriteT(uint8_t* go, const float xf[16]) {
    memcpy(go + kRigidT0, xf, 64);
    memcpy(go + kRigidT1, xf, 64);
}

// One playing attached-effect instance of an emitter (EffectFields, MoveOne).
struct EffectInst {
    int rot, trans, state;  // state -1: no effect instance (culled or not spawned yet)
    bool active;
    float at[3];            // the effect instance's spawn matrix position (m_WorldMatrixT1), else the instance transform's
};

// Plain C (SEH-safe): walks the playing list; returns how many instances were read (<= max), *total = the list length.
int ReadInstancesRaw(uint8_t* go, EffectInst* out, int max, int* total) {
    *total = 0;
    int n = 0;
    __try {
        for (uint8_t* in = *reinterpret_cast<uint8_t**>(go + kEmitterInstances); in && *total < 64;
             in = *reinterpret_cast<uint8_t**>(in + kInstNext)) {
            ++*total;
            if (n >= max) continue;
            EffectInst& e = out[n++];
            e.rot = *reinterpret_cast<int*>(in + kInstRot);
            e.trans = *reinterpret_cast<int*>(in + kInstTrans);
            e.active = in[kInstActive] != 0;
            const uint8_t* fx = *reinterpret_cast<uint8_t**>(in + kInstFx);
            e.state = fx ? *reinterpret_cast<const int*>(fx + kFxState) : -1;
            memcpy(e.at, fx ? fx + kFxWorldT1 + 48 : in + 0xf0 + 48, sizeof e.at);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return n;
}

int ReadInstances(uint8_t* go, EffectInst* out, int max, int* total) {
    auto lock = *reinterpret_cast<CRITICAL_SECTION**>(go + kEmitterLock);
    if (lock) EnterCriticalSection(lock);
    const int n = ReadInstancesRaw(go, out, max, total);
    if (lock) LeaveCriticalSection(lock);
    return n;
}

// True when every playing instance re-reads the emitter transform each post-sim (rotation 0 / 2, translation 0).
bool EffectFollows(uint8_t* go) {
    EffectInst in[kMaxInstances];
    int total = 0;
    const int n = ReadInstances(go, in, kMaxInstances, &total);
    if (!total || n < total) return false;
    for (int i = 0; i < n; ++i) {
        if (in[i].trans != 0 || (in[i].rot != 0 && in[i].rot != 2)) return false;
    }
    return true;
}

bool HasParent(uint8_t* go, float parent[16]) {
    return reinterpret_cast<bool (*)(uint8_t*, float*)>(ExeAddress(kGetParentTransform))(go, parent);
}

// A parented object is re-placed from local (slot +0xc8) x parent every update, so a world move sets the local too.
void SetLocalFromWorld(uint8_t* go, const float xf[16]) {
    float parent[16], inv[16], local[16];
    if (!HasParent(go, parent)) return;
    pm::InverseRigid(parent, inv);
    pm::Mul(xf, inv, local);
    reinterpret_cast<void (*)(uint8_t*, const float*)>(VSlot(go, kVtSetLocal))(go, local);
}

// Moves one object (no children). Returns the route or "" + *why.
// CRigidObject family: the engine's own placement call, InitTransform (vtable +0x90, `0x140c26b70`): T0 = T1 = xf, the
// physics instance's SetTransform, and the model instance (+0x410) re-placed by `0x14031fd10` (render matrix, world AABB,
// BFBC culling entry). In-game 2026-10-22 the first D1 build wrote T0/T1 + the body only: `obj get` read the new matrix but
// the prop was still drawn at its old place, because static props never run UpdateRender (the only other writer of the
// model instance, `0x140c26ac0`, gated by motion bit 4 and the update list).
std::string MoveOne(uint8_t* go, const float xf[16], bool any, std::string* why) {
    const std::string route = RouteOf(go, any, why);
    if (route.empty()) return route;
    if (route.rfind("rigid_", 0) == 0 && VSlot(go, kVtInitTransform) == ExeAddress(kRigidInitTransform)) {
        reinterpret_cast<void (*)(uint8_t*, const float*)>(VSlot(go, kVtInitTransform))(go, xf);
        if (route == "rigid_dynamic") {
            auto pfx = *reinterpret_cast<uint8_t**>(go + kRigidPfx);
            alignas(16) const float zero[4] = {0, 0, 0, 0};
            reinterpret_cast<void (*)(uint8_t*, const float*)>(ExeAddress(kPfxSetVelocity))(pfx, zero);
            reinterpret_cast<void (*)(uint8_t*, const float*)>(ExeAddress(kPfxSetAngularVelocity))(pfx, zero);
        }
    } else if (route == "rigid_static" || route == "rigid_dynamic") {
        LogOnce("noinit:" + ClassOf(go), "live_objects: %s overrides InitTransform; body + T0/T1 only (%s)", ClassOf(go).c_str(),
                "the drawn model may not follow");
        auto pfx = *reinterpret_cast<uint8_t**>(go + kRigidPfx);
        reinterpret_cast<void (*)(uint8_t*, const float*)>(VSlot(pfx, kPfxVtSetTransform))(pfx, xf);
        WriteT(go, xf);  // motion 0/1: post-sim never copies the body back; motion 3: drawn at once, the body takes over
    } else if (route == "junction") {
        if (!live_roads::PlaceJunction(go, xf)) {
            *why = "the junction's InitTransform faulted";
            return "";
        }
    } else if (route == "light" || route == "decal") {
        SetLocalFromWorld(go, xf);
        reinterpret_cast<void (*)(uint8_t*, const float*)>(VSlot(go, kVtInitTransform))(go, xf);
        if (route == "light") reinterpret_cast<void (*)(uint8_t*, float, float)>(ExeAddress(kLightUpdate))(go, 0.0f, 1.0f);
        reinterpret_cast<void (*)(uint8_t*)>(VSlot(go, kVtRefreshUpdates))(go);
    } else if (route == "effect" && EffectFollows(go)) {
        // every instance follows the emitter transform on the next post-sim (see kEmitterInstances); slot +0x150 keeps the
        // emitter in the post-sim list (it is while anything plays)
        if (VSlot(go, kVtSetLocal) == ExeAddress(kEmitterSetLocal)) SetLocalFromWorld(go, xf);
        reinterpret_cast<void (*)(uint8_t*, const float*)>(VSlot(go, kVtSetTransform))(go, xf);
        reinterpret_cast<void (*)(uint8_t*)>(VSlot(go, kVtRefreshUpdates))(go);
    } else {
        if (route == "effect" && VSlot(go, kVtSetLocal) == ExeAddress(kEmitterSetLocal)) SetLocalFromWorld(go, xf);
        reinterpret_cast<void (*)(uint8_t*, const float*)>(VSlot(go, kVtSetTransform))(go, xf);
        int& count = *reinterpret_cast<int*>(go + kEmitterCount);
        if (route == "effect" && (go[kEmitterFlags] & 3) == 3 && count != 0) {
            reinterpret_cast<void (*)(uint8_t*)>(ExeAddress(kEmitterStop))(go);
            if (count > 0) ++count;  // the restart must not use up one of the emitter's spawns
            reinterpret_cast<void (*)(uint8_t*)>(ExeAddress(kEmitterStart))(go);
        }
    }
    return route;
}

// The object, then its game-object children (world = child local x parent world), depth-first. Returns the children moved.
int MoveChildren(uint8_t* go, const float world[16], int depth, int* budget) {
    if (depth >= kMaxDepth) return 0;
    auto begin = *reinterpret_cast<uint8_t**>(go + kGoChildren), end = *reinterpret_cast<uint8_t**>(go + kGoChildren + 8);
    int n = 0;
    for (uint8_t* e = begin; e && e < end && *budget > 0; e += 16) {
        auto child = *reinterpret_cast<uint8_t**>(e);
        if (!child) continue;
        const float* local = reinterpret_cast<const float* (*)(uint8_t*)>(VSlot(child, kVtLocal))(child);
        if (!local) continue;
        float w[16];
        pm::Mul(local, world, w);
        std::string why;
        --*budget;
        if (!MoveOne(child, w, true, &why).empty()) ++n;
        n += MoveChildren(child, w, depth + 1, budget);
    }
    return n;
}

int CountChildren(const uint8_t* go) {
    auto begin = *reinterpret_cast<uint8_t* const*>(go + kGoChildren), end = *reinterpret_cast<uint8_t* const*>(go + kGoChildren + 8);
    return begin && end > begin ? static_cast<int>((end - begin) / 16) : 0;
}

std::string IdFields(uint64_t key) {
    char b[48];
    snprintf(b, sizeof b, ",\"ud\":%u", pm::UserDataOfKey(key));
    return ",\"oid\":\"" + Hex48(pm::Oid48FromKey(key)) + "\",\"oid_raw\":\"" + Hex64(key) + "\"" + b;
}

// A light's render side: ,"light":{"render":bool,"on","enabled","type","pos","radius","parent"} ("" for other classes).
std::string LightFields(uint8_t* go) {
    if (VSlot(go, kVtSetTransform) != ExeAddress(kLightSetTransform)) return "";
    const uint8_t* cl = *reinterpret_cast<uint8_t* const*>(go + kLightRender);
    float parent[16];
    const bool has_parent = HasParent(go, parent);
    std::string o = ",\"light\":{\"render\":" + std::string(cl ? "true" : "false") + ",\"enabled\":" +
                    (go[kLightEnabled] ? "true" : "false") + ",\"parent\":" + (has_parent ? "true" : "false");
    if (cl) {
        char b[96];
        snprintf(b, sizeof b, ",\"on\":%s,\"type\":%d,\"radius\":%.2f", cl[kCLightOn] ? "true" : "false", cl[kCLightType] & 3,
                 *reinterpret_cast<const float*>(cl + kCLightRadius));
        o += b + std::string(",\"pos\":") + Floats(reinterpret_cast<const float*>(cl + kCLightPos), 3, "%.3f");
    }
    return o + "}";
}

// An emitter's state: ,"effect":{"playing","flags","count","parent","follow","n","instances":[...]}; playing = an attached
// effect instance (+0xf8) or the playing bit 0x10 (its NeedsUpdate +0x88, `0x140953990`); a stopping instance still counts.
// instances (first 8): {rot, trans, state (SEffectInstanceData::EState: 1 playing, 3/4 stopping, -1 none), active, at = the
// position its particles spawn from}. follow = a move needs no restart (EffectFollows).
std::string EffectFields(uint8_t* go) {
    if (VSlot(go, kVtSetTransform) != ExeAddress(kEmitterSetTransform)) return "";
    const bool playing = *reinterpret_cast<const uint64_t*>(go + kEmitterInstances) || (go[kEmitterFlags] & 0x10);
    float parent[16];
    EffectInst in[kMaxInstances];
    int total = 0;
    const int n = ReadInstances(go, in, kMaxInstances, &total);
    char b[160];
    snprintf(b, sizeof b, ",\"effect\":{\"playing\":%s,\"flags\":%d,\"count\":%d,\"parent\":%s,\"follow\":%s,\"n\":%d,\"instances\":[",
             playing ? "true" : "false", go[kEmitterFlags], *reinterpret_cast<const int*>(go + kEmitterCount),
             HasParent(go, parent) ? "true" : "false", EffectFollows(go) ? "true" : "false", total);
    std::string o = b;
    for (int i = 0; i < n; ++i) {
        snprintf(b, sizeof b, "%s{\"rot\":%d,\"trans\":%d,\"state\":%d,\"active\":%s,\"at\":", i ? "," : "", in[i].rot, in[i].trans,
                 in[i].state, in[i].active ? "true" : "false");
        o += b + Floats(in[i].at, 3, "%.2f") + "}";
    }
    return o + "]}";
}

// A decal's render side: ,"decal":{"shown","id"}; CStaticDecalObject::Show bit 4 of +0x1d0, the SSDecalSystem static decal id
// +0x148 (-1 = none: AllocStaticDecal failed, which also clears the Show bit, `0x1404d5440`).
std::string DecalFields(const uint8_t* go) {
    if (VSlot(go, kVtSetTransform) != ExeAddress(kDecalSetTransform)) return "";
    char b[64];
    snprintf(b, sizeof b, ",\"decal\":{\"shown\":%s,\"id\":%d}", (go[0x1d0] & 4) ? "true" : "false",
             *reinterpret_cast<const int*>(go + 0x148));
    return b;
}

// A constraint's engine state (PDB layout of our exact exe): ,"constraint":{"enabled","hk" (hknp constraint id, -1 = none),
// "data" (class of m_ConstraintData), "broken" (CBreakableDecoratorData::m_IsBroken, bit 0 of +0x44)}. Read-only; for the street lamps.
std::string ConstraintFields(const uint8_t* go) {
    if (ClassOf(go) != "CConstraint") return "";
    uint8_t flags = 0;
    uint32_t hk = 0;
    uint64_t data = 0;
    if (!SafeRead(go + 0x188, &flags, 1) || !SafeRead(go + 0x18c, &hk, 4) || !SafeRead(go + 0x180, &data, 8)) return "";
    const uint8_t* d = reinterpret_cast<const uint8_t*>(data);
    const std::string dc = data ? ClassOf(d) : "";
    uint8_t dflags = 0;
    const bool breakable = dc == "CBreakableDecoratorData" && SafeRead(d + 0x44, &dflags, 1);
    char b[200];
    snprintf(b, sizeof b, ",\"constraint\":{\"enabled\":%s,\"hk\":%d,\"data\":%s", (flags & 1) ? "true" : "false",
             hk == 0x7fffffffu ? -1 : static_cast<int>(hk), game_jobs::Quote(dc).c_str());
    std::string o = b;
    if (breakable) {
        snprintf(b, sizeof b, ",\"broken\":%s,\"indestructible\":%s", (dflags & 1) ? "true" : "false", (dflags & 8) ? "true" : "false");
        o += b;
    }
    return o + "}";
}

// --- jobs (game thread, post-sim) --------------------------------------------------------------------------------

std::string GetJob(uint64_t oid48) {
    uint64_t key = 0;
    uint8_t* go = FindByOid(oid48, &key);
    if (!go) return "{\"ok\":true,\"found\":false,\"oid\":\"" + Hex48(oid48) + "\"}";
    float xf[16];
    const bool has_xf = GetWorld(go, xf);
    std::string why;
    const std::string route = RouteOf(go, false, &why);
    const bool rigid = IsRigid(go);
    std::string o = std::string("{\"ok\":true,\"found\":true,\"hidden\":") + (ld_select::IsHidden(oid48) ? "true" : "false") + IdFields(key) + ",\"cls\":" + game_jobs::Quote(ClassOf(go)) +
                    ",\"loc\":" + game_jobs::Quote(LocationOf(go)) + ",\"xf\":" + (has_xf ? Floats(xf, 16) : "null");
    char b[160];
    if (rigid) {
        const uint16_t bits = *reinterpret_cast<const uint16_t*>(go + kRigidMotion);
        snprintf(b, sizeof b, ",\"rigid\":true,\"motion\":%d,\"has_body\":%s,\"attached\":%s", bits & 3,
                 *reinterpret_cast<uint8_t* const*>(go + kRigidPfx) ? "true" : "false", (bits & 0x80) && (bits & 3) == 2 ? "true" : "false");
    } else {
        snprintf(b, sizeof b, ",\"rigid\":false");
    }
    o += b;
    snprintf(b, sizeof b, ",\"children\":%d", CountChildren(go));
    o += b;
    o += LightFields(go) + EffectFields(go) + DecalFields(go) + ConstraintFields(go) + ",\"route\":" + game_jobs::Quote(route.empty() ? "refused: " + why : route) + "}";
    return o;
}

// One object's move; the reply object always names the oid. *applied = the engine was written.
std::string MoveJob(uint64_t oid48, unsigned long long ticket, bool any, bool* applied = nullptr) {
    if (applied) *applied = false;
    const std::string id = "\"oid\":\"" + Hex48(oid48) + "\"";
    auto fail = [&](const std::string& msg) { return "{\"ok\":false," + id + ",\"error\":" + game_jobs::Quote(msg) + "}"; };
    float xf[16];
    if (!g_moves.Take(oid48, ticket, xf)) return "{\"ok\":true," + id + ",\"coalesced\":true}";
    float on[16], err = 0;
    if (!pm::OrthoNormalize(xf, on, &err)) return fail("matrix not finite, degenerate or mirrored");
    uint64_t key = 0;
    uint8_t* go = FindByOid(oid48, &key);
    if (!go) return fail("object " + Hex48(oid48) + " not loaded (location out of streaming range, or not in this build)");
    std::string why;
    const std::string route = MoveOne(go, on, any, &why);
    if (route.empty()) {
        const std::string cls = ClassOf(go);
        LogOnce("refused:" + cls, "live_objects: obj move refused for %s: %s", cls.c_str(), why.c_str());
        return fail(why);
    }
    if (applied) *applied = true;
    live_locations::NoteMoved(key, on);  // LO-4: a registered live add keeps its moved pose for the next re-add
    int budget = kMaxChildren;
    const int kids = MoveChildren(go, on, 0, &budget);
    const std::string cls = ClassOf(go);
    LogOnce(route + ":" + cls, "live_objects: first live move of a %s (route %s)", cls.c_str(), route.c_str());
    char b[96];
    snprintf(b, sizeof b, ",\"children\":%d,\"orthonormalized\":%s}", kids, err > 1e-3f ? "true" : "false");
    return "{\"ok\":true" + IdFields(key) + ",\"cls\":" + game_jobs::Quote(cls) + ",\"route\":\"" + route + "\"" + LightFields(go) +
           EffectFields(go) + b;
}

// S3D-P: objects the pick sees through (SetPickIgnore): objectid48s and exact keys, under a lock (set by another thread than the game thread).
std::mutex g_ignoreM;
std::set<uint64_t> g_ignore48, g_ignoreKeys;
bool PickIgnored(uint64_t key) {
    std::lock_guard<std::mutex> l(g_ignoreM);
    return g_ignoreKeys.count(key) != 0 || g_ignore48.count(pm::Oid48FromKey(key)) != 0;
}
std::atomic<bool> g_skipTrees{false};
bool AnyPickIgnore() {
    std::lock_guard<std::mutex> l(g_ignoreM);
    return g_skipTrees.load() || !g_ignore48.empty() || !g_ignoreKeys.empty();
}

// True when `go` is the local player's character (the fly camera parks him next to / inside the camera: a pick must see through him).
// SEH-only, no C++ objects.
bool IsLocalPlayer(const uint8_t* go) {
    __try {
        const uint8_t* ch = reinterpret_cast<const uint8_t* (*)()>(ExeAddress(0x1407d5b00))();
        return ch && (go == ch || go == ch + 8);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// seq > 0: cast from the camera of live view frame `seq` (the picture the user clicked), else from the last rendered frame.
std::string PickJob(float u, float v, float max_dist, int seq) {
    uint8_t* physics = *reinterpret_cast<uint8_t**>(ExeAddress(kPhysicsSystem));
    if (!physics) return Error("no physics system (world not loaded)");
    camera::RenderView cv{};
    if (seq > 0) {
        if (!live_frame::ViewOfFrame(seq, &cv)) return Error("frame " + std::to_string(seq) + " is too old (the last 8 frames are kept)");
    } else if (!camera::LastRenderView(&cv)) {
        return Error("no active camera");
    }
    Ray3 ray{};
    if (!pm::RayFromCamera(cv.xf, cv.fov_rad, cv.aspect, u, v, ray.origin, ray.direction)) {
        return Error("camera FOV / aspect out of range");
    }
    char cam[256];
    snprintf(cam, sizeof cam,
             ",\"ray\":{\"origin\":%s,\"dir\":%s},\"cam\":{\"fov_deg\":%.3f,\"aspect\":%.4f,\"factor_r\":%.4f,\"factor_u\":%.4f,"
             "\"w\":%d,\"h\":%d,\"seq\":%d}",
             Floats(ray.origin, 3, "%.2f").c_str(), Floats(ray.direction, 3, "%.5f").c_str(), cv.fov_rad * 57.29578f, cv.aspect,
             cv.factor_r, cv.factor_u, cv.width, cv.height, seq);
    // The ray starts at the camera; the local player (parked behind / around the camera by the fly mode) is skipped: when he is the
    // first hit the ray restarts 0.3 m behind him (up to 3 times).
    bool hit = false;
    float normal[3] = {};
    float frac = 0, skipped = 0, range = max_dist;
    uint64_t key = 0;
    uint32_t shape_key = 0, body = 0;
    Ray3 cast = ray;
    const int attempts = AnyPickIgnore() ? 10 : 3;
    for (int attempt = 0; attempt < attempts; ++attempt) {
        alignas(16) uint8_t info[0x80] = {};
        reinterpret_cast<void* (*)(void*)>(ExeAddress(kRayInfoCtor))(info);
        hit = reinterpret_cast<bool (*)(void*, const Ray3*, float, float, void*, void*, unsigned, int)>(ExeAddress(kCastRay))(
            physics, &cast, 0.0f, range, info, nullptr, 0, kQueryLayer);
        memcpy(normal, info + kInfoNormal, sizeof normal);
        frac = *reinterpret_cast<float*>(info + kInfoFraction);
        key = *reinterpret_cast<uint64_t*>(info + kInfoObjectId);
        shape_key = *reinterpret_cast<uint32_t*>(info + kInfoShapeKey);
        body = *reinterpret_cast<uint32_t*>(info + kInfoBodyId);
        reinterpret_cast<void (*)(void*, void*)>((*reinterpret_cast<void***>(info))[1])(info, nullptr);
        if (!hit || !key) break;
        uint64_t k = 0;
        uint8_t* go = FindObject(key, &k);
        if (!go || !(IsLocalPlayer(go) || PickIgnored(key) || (g_skipTrees.load() && ClassOf(go).find("TreePatch") != std::string::npos))) break;
        const float step = frac * range + 0.3f;
        if (step >= range) {
            hit = false;
            break;
        }
        for (int i = 0; i < 3; ++i) cast.origin[i] += cast.direction[i] * step;
        skipped += step;
        range -= step;
    }
    if (!hit) return "{\"ok\":true,\"hit\":false" + std::string(cam) + "}";
    const float dist = skipped + frac * range;
    float pos[3];
    for (int i = 0; i < 3; ++i) pos[i] = ray.origin[i] + ray.direction[i] * dist;
    std::string kind = "static", obj;
    if (key) {
        uint64_t k = 0;
        uint8_t* go = FindObject(key, &k);
        kind = "object";
        obj = IdFields(key) + ",\"cls\":" + game_jobs::Quote(go ? ClassOf(go) : "") + ",\"loc\":" +
              game_jobs::Quote(go ? LocationOf(go) : "") + (go ? "" : ",\"live\":false");
    } else {
        // Terrain or collision without a game object: the terrain-only ray tells them apart.
        alignas(16) uint8_t tinfo[0x80] = {};
        reinterpret_cast<void* (*)(void*)>(ExeAddress(kRayInfoCtor))(tinfo);
        const bool thit = reinterpret_cast<bool (*)(void*, const Ray3*, float, float, void*)>(ExeAddress(kCastRayTerrain))(
            physics, &ray, 0.0f, max_dist, tinfo);
        const uint32_t tbody = *reinterpret_cast<uint32_t*>(tinfo + kInfoBodyId);
        reinterpret_cast<void (*)(void*, void*)>((*reinterpret_cast<void***>(tinfo))[1])(tinfo, nullptr);
        // the same Havok body as the terrain-only ray = terrain (a distance test also called a static's foot "terrain")
        if (thit && tbody == body) kind = "terrain";
    }
    if (kind == "static") {  // the MDIC instance whose box holds the hit (ld_static): scriptable, and what sel_click carries
        ld_static::Hit sh;
        if (ld_static::Resolve(pos, &sh)) {
            char ib[48];
            snprintf(ib, sizeof ib, ",\"mdic_index\":%d,\"candidates\":%d", sh.index, sh.candidates);
            // "static_id", never "id": the editor link prefixes every reply with its request "id" (a second "id" hid it: the pick timed out)
            obj = ",\"loc\":" + game_jobs::Quote(sh.loc) + ",\"static_id\":" + game_jobs::Quote(sh.loc + "#" + sh.set + std::to_string(sh.index)) + ib +
                  ",\"set\":\"" + sh.set + "\"";
        }
    }
    char b[160];
    snprintf(b, sizeof b, ",\"dist\":%.3f,\"body\":%u,\"shape_key\":%u", dist, body, shape_key);
    return "{\"ok\":true,\"hit\":true,\"kind\":\"" + kind + "\",\"pos\":" + Floats(pos, 3, "%.3f") + ",\"normal\":" +
           Floats(normal, 3) + b + obj + cam + "}";
}

bool ParseF(const std::string& s, float* out) {
    char* end;
    *out = strtof(s.c_str(), &end);
    return end != s.c_str() && !*end && std::isfinite(*out);
}

}  // namespace

std::string MoveTree(uint8_t* go, const float xf[16], std::string* why) {
    const std::string route = MoveOne(go, xf, true, why);
    if (route.empty()) return route;
    int budget = kMaxChildren;
    MoveChildren(go, xf, 0, &budget);
    return route;
}

bool WorldOf(uint8_t* go, float xf[16]) { return GetWorld(go, xf); }

uint8_t* FindByKey(uint64_t key) {
    uint64_t found = 0;
    return FindObject(key, &found, false);
}

uint8_t* FindLoaded(uint64_t oid48, std::string* cls) {
    uint64_t key = 0;
    uint8_t* go = FindByOid(oid48, &key);
    if (go && cls) *cls = ClassOf(go);
    return go;
}

namespace {
// Plain C (SEH): one walk over the whole map for the node whose live object is `px` (the map's lock held by the caller).
bool WalkForObject(const uint8_t* px, uint64_t bc, uint64_t size, uint8_t** buckets, uint64_t* key) {
    __try {
        uint64_t walked = 0;
        for (uint64_t i = 0; i < bc && walked <= size + 16; ++i) {
            uint8_t* prev = buckets[i];
            if (!prev) continue;
            for (uint8_t* node = *reinterpret_cast<uint8_t**>(prev); node; node = *reinterpret_cast<uint8_t**>(node)) {
                if ((*reinterpret_cast<uint64_t*>(node + 8) & (bc - 1)) != i) break;
                ++walked;
                if (Alive(node) == px) {
                    *key = *reinterpret_cast<uint64_t*>(node + 0x10);
                    return true;
                }
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return false;
}
}  // namespace

bool KeyOfLoaded(const uint8_t* px, uint64_t* key, std::string* cls) {
    auto lock = *reinterpret_cast<CRITICAL_SECTION**>(ExeAddress(kObjMapLock));
    const uint64_t bc = *reinterpret_cast<uint64_t*>(ExeAddress(kObjMapBucketCount));
    const uint64_t size = *reinterpret_cast<uint64_t*>(ExeAddress(kObjMapSize));
    auto buckets = *reinterpret_cast<uint8_t***>(ExeAddress(kObjMapBuckets));
    if (!px || !lock || !buckets || !bc || (bc & (bc - 1))) return false;
    EnterCriticalSection(lock);
    const bool hit = WalkForObject(px, bc, size, buckets, key);
    LeaveCriticalSection(lock);
    if (hit && cls) *cls = ClassOf(px);
    return hit;
}

void SetPickSkipTrees(bool skip) { g_skipTrees = skip; }

void SetPickIgnore(const std::vector<std::string>& oids) {
    std::lock_guard<std::mutex> l(g_ignoreM);
    g_ignore48.clear();
    g_ignoreKeys.clear();
    for (const std::string& s : oids) {
        uint64_t v = 0;
        if (!pm::ParseOid(s.c_str(), &v)) continue;
        (v >> 48 ? g_ignoreKeys : g_ignore48).insert(v);
    }
}

std::vector<std::string> GetMany(const std::vector<std::string>& oids) {
    std::vector<uint64_t> ids;
    for (const std::string& o : oids) {
        uint64_t id = 0;
        ids.push_back(pm::ParseOid(o.c_str(), &id) ? id : 0);
    }
    std::vector<std::string> out(oids.size());
    if (oids.empty()) return out;
    // one game-thread job for all of them: a prefab with 47 parts is one frame, not 47 (the gizmo's read of a selection)
    const std::string r = game_jobs::Run(game_jobs::kPostSim, "obj get many", [ids, &out] {
        for (size_t i = 0; i < ids.size(); ++i) out[i] = ids[i] ? GetJob(ids[i]) : "{\"ok\":false,\"found\":false}";
        return std::string("{\"ok\":true}");
    }, 4000);
    if (r.find("\"ok\":true") == std::string::npos) out.assign(oids.size(), r);
    return out;
}

std::string Handle(const std::vector<std::string>& a) {
    if (a.empty()) return Error("empty");
    if (a[0] == "pick") {
        float u = 0.5f, v = 0.5f, d = 2000.0f;
        int seq = 0;
        std::vector<std::string> w(a);
        if (w.size() > 1 && w.back().size() > 1 && w.back()[0] == '@') {
            seq = atoi(w.back().c_str() + 1);
            w.pop_back();
            if (seq <= 0) return Error("pick: @SEQ must be a frame seq from `frame`");
        }
        if (!(w.size() == 1 || ((w.size() == 3 || w.size() == 4) && ParseF(w[1], &u) && ParseF(w[2], &v) &&
                                (w.size() == 3 || ParseF(w[3], &d)))) ||
            u < 0 || u > 1 || v < 0 || v > 1 || d <= 0 || d > 10000) {
            return Error("usage: pick [U V [MAXDIST]] [@SEQ]  (U, V 0..1 from the top-left; default 0.5 0.5; MAXDIST m, default "
                         "2000; @SEQ = cast from the camera of live view frame SEQ)");
        }
        return game_jobs::Run(game_jobs::kPostSim, "pick", [u, v, d, seq] { return PickJob(u, v, d, seq); }, 2000);
    }
    if (a[0] != "obj") return Error("unknown live_objects command");
    const char* usage = "usage: obj get <oid> | obj move <oid> <16 floats> [any]  (<oid> = 12 hex or <loc>:<oid48>)";
    uint64_t oid = 0;
    if (a.size() < 3 || !pm::ParseOid(a[2].c_str(), &oid)) {
        if (a.size() >= 3 && a[2].find(":mdic") != std::string::npos) {
            return Error("statics (MDIC instances) have no game object: Sync (location reload) moves them");
        }
        return Error(usage);
    }
    if (a[1] == "get" && a.size() == 3) {
        return game_jobs::Run(game_jobs::kPostSim, "obj get", [oid] { return GetJob(oid); }, 2000);
    }
    if (a[1] != "move") return Error(usage);
    // obj move <oid> <16 floats> [<oid> <16 floats> ...] [any]: up to kMaxBatch objects, one game-thread job for all of them
    const bool any = a.back() == "any";
    const size_t words = a.size() - 2 - (any ? 1 : 0);
    if (words == 0 || words % 17 != 0 || words / 17 > kMaxBatch) {
        return Error("usage: obj move <oid> <16 floats> [<oid> <16 floats> ...] [any]  (1..64 objects per line)");
    }
    struct Item {
        uint64_t oid;
        unsigned long long ticket;
    };
    std::vector<Item> items;
    std::vector<float> xfs(words / 17 * 16);
    for (size_t k = 0; k < words / 17; ++k) {
        const size_t at = 2 + k * 17;
        uint64_t o = 0;
        if (!pm::ParseOid(a[at].c_str(), &o)) return Error("obj move: bad oid '" + a[at] + "'");
        for (int i = 0; i < 16; ++i) {
            if (!ParseF(a[at + 1 + i], &xfs[k * 16 + i])) return Error("obj move: bad number '" + a[at + 1 + i] + "'");
        }
        items.push_back({o, 0});
    }
    for (size_t k = 0; k < items.size(); ++k) items[k].ticket = g_moves.Put(items[k].oid, &xfs[k * 16]);
    if (items.size() == 1) {
        const Item it = items[0];
        std::string r = game_jobs::Run(game_jobs::kPostSim, "obj move", [it, any] { return MoveJob(it.oid, it.ticket, any); }, 2000);
        if (r.rfind("{\"ok\":false,\"error\":\"timeout", 0) == 0) g_moves.Drop(it.oid, it.ticket);
        return r;
    }
    std::string r = game_jobs::Run(game_jobs::kPostSim, "obj move", [items, any] {
        std::string list;
        int moved = 0;
        for (const Item& it : items) {
            bool applied = false;
            list += (list.empty() ? "" : ",") + MoveJob(it.oid, it.ticket, any, &applied);
            moved += applied;
        }
        char b[64];
        snprintf(b, sizeof b, "{\"ok\":true,\"n\":%zu,\"moved\":%d,\"results\":[", items.size(), moved);
        return b + list + "]}";
    }, 2000);
    if (r.rfind("{\"ok\":false,\"error\":\"timeout", 0) == 0) {
        for (const Item& it : items) g_moves.Drop(it.oid, it.ticket);
    }
    return r;
}

}  // namespace jc3mod::features::live_objects
