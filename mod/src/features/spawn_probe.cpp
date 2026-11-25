// Feature "spawn_probe" (SP, 2026-10-25): what the spawn system has spawned. No hook, no writes, no ini gate.
//
// Retail layouts (docs/spawn-system.md §1-§3; offsets read in ghidra-projects/out/ss_d2.c, the worker update 0x140efee90):
//   CSpawnSystem* at 0x142f18998: +0x30/+0x38 SBudgetRecord array (stride 0x138: id +0, active u8 +4, instance limit +0x48,
//     instances used +0x80), +0x98 def count (u32), +0xa0 SResourceDef array (stride 0x2b8), +0x1b8 CRITICAL_SECTION* (despawn
//     lock: the worker holds it while it walks the defs).
//   SResourceDef: +0x98 SBudgetRecord* (the def's pool), +0x120 status (2 = loaded), +0x130 spawn count, +0x138/+0x140
//     vector<shared_ptr<CGameObject>> m_SpawnedObjects (16 B: object, count block), +0x174 primary name hash.
//   Object position: CGameObject vtable +0xa8 GetTransform(CMatrix4f*) (live_objects::WorldOf). Class: MSVC RTTI (npc_spawn).
#include "features/spawn_probe.h"

#include <Windows.h>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdarg>
#include <memory>

#include "features/game_jobs.h"
#include "features/live_objects.h"

namespace jc3mod::features::spawn_probe {
namespace {

constexpr uintptr_t kSpawnSystem = 0x142f18998;
constexpr size_t kBudgetBegin = 0x30, kBudgetEnd = 0x38, kBudgetStride = 0x138;
constexpr size_t kDefCount = 0x98, kDefs = 0xa0, kDefStride = 0x2b8, kDespawnLock = 0x1b8;
constexpr size_t kDefBudget = 0x98, kDefStatus = 0x120, kDefSpawnCount = 0x130, kDefObjBegin = 0x138, kDefObjEnd = 0x140,
                 kDefNameHash = 0x174;
constexpr size_t kPoolActive = 0x4, kPoolLimit = 0x48, kPoolUsed = 0x80;
constexpr int kMaxDefs = 4096, kMaxPerDef = 512;

struct Pool {
    const char* name;
    uint32_t id;
};
// hashlittle(name) of the 13 pools (docs/spawn-system.md §2, verified there)
constexpr Pool kPools[] = {{"civilians", 0xEFE3D972}, {"combatants", 0x4B4BD045}, {"vehicles", 0xBC7DCD86},
                           {"watercraft", 0x35B5E1F5}, {"aircraft", 0x433DFAB8}, {"animals", 0x29D87713},
                           {"trains", 0x7F869B0B}, {"encounters", 0xEAC7EFFD}, {"props", 0x4C803F66},
                           {"effects", 0x4CBB1CC1}, {"road_decoration", 0x6252BE57}, {"devices", 0xB05AACE5},
                           {"weapons", 0xC04B7961}};

const char* PoolName(uint32_t id) {
    for (const auto& p : kPools)
        if (p.id == id) return p.name;
    return "?";
}

struct Filter {
    uint32_t pool = 0;  // 0 = every pool
    bool area = false;
    float x = 0, z = 0, r = 0;
    int max = 200;
};

// RTTI class name of an object (complete object locator at vtable - 8), "" on a fault.
const char* ClassOf(const uint8_t* obj) {
    __try {
        auto vtable = *reinterpret_cast<const uint8_t* const*>(obj);
        auto col = *reinterpret_cast<const uint8_t* const*>(vtable - 8);
        return reinterpret_cast<const char*>(0x140000000ull + *reinterpret_cast<const uint32_t*>(col + 12) + 0x10);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return "";
    }
}

bool Alive(uintptr_t count_block) {
    __try {
        return count_block && *reinterpret_cast<const volatile LONG*>(count_block + 8) > 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void Append(std::string& out, const char* fmt, ...) {
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    if (n > 0) out.append(b, n < static_cast<int>(sizeof b) ? n : static_cast<int>(sizeof b) - 1);
}

constexpr int kMaxList = 400;
struct Rec {
    uint32_t pid, def, hash;
    const char* cls;
    float pos[3], yaw;
    bool have;
};
struct PoolRec {
    uint32_t id;
    int active, limit, used;
};
struct Snap {
    Rec recs[kMaxList];
    int listed = 0, total = 0, skipped = 0, npools = 0;
    PoolRec pools[32];
};

// SEH-only (no objects with destructors): copies what Report prints. False on a fault.
bool Read(const Filter& f, Snap* s) {
    auto sys = *reinterpret_cast<uint8_t* const*>(kSpawnSystem);
    if (!sys) return false;
    auto lock = *reinterpret_cast<CRITICAL_SECTION* const*>(sys + kDespawnLock);
    if (lock) EnterCriticalSection(lock);
    bool ok = true;
    __try {
        const uint32_t n = *reinterpret_cast<const uint32_t*>(sys + kDefCount);
        auto defs = *reinterpret_cast<uint8_t* const*>(sys + kDefs);
        for (uint32_t i = 0; defs && i < n && i < static_cast<uint32_t>(kMaxDefs); ++i) {
            uint8_t* d = defs + static_cast<size_t>(i) * kDefStride;
            auto budget = *reinterpret_cast<const uint8_t* const*>(d + kDefBudget);
            const uint32_t pid = budget ? *reinterpret_cast<const uint32_t*>(budget) : 0;
            if (f.pool && pid != f.pool) continue;
            auto b = *reinterpret_cast<const uintptr_t*>(d + kDefObjBegin);
            auto e = *reinterpret_cast<const uintptr_t*>(d + kDefObjEnd);
            if (!b || e < b || (e - b) % 16 || (e - b) / 16 > static_cast<uintptr_t>(kMaxPerDef)) continue;
            for (uintptr_t p = b; p < e; p += 16) {
                auto go = *reinterpret_cast<uint8_t* const*>(p);
                auto cb = *reinterpret_cast<const uintptr_t*>(p + 8);
                if (!go || !Alive(cb)) continue;
                float xf[16] = {};
                bool have = live_objects::WorldOf(go, xf) && std::isfinite(xf[12]) && std::isfinite(xf[14]);
                if (f.area && (!have || std::hypot(xf[12] - f.x, xf[14] - f.z) > f.r)) continue;
                ++s->total;
                if (s->listed >= f.max || s->listed >= kMaxList) {
                    ++s->skipped;
                    continue;
                }
                Rec& r = s->recs[s->listed++];
                r.pid = pid;
                r.def = i;
                r.hash = *reinterpret_cast<const uint32_t*>(d + kDefNameHash);
                r.cls = ClassOf(go);
                r.have = have;
                r.pos[0] = xf[12];
                r.pos[1] = xf[13];
                r.pos[2] = xf[14];
                r.yaw = std::atan2(xf[8], xf[10]) * 57.29578f;
            }
        }
        auto pb = *reinterpret_cast<const uint8_t* const*>(sys + kBudgetBegin);
        auto pe = *reinterpret_cast<const uint8_t* const*>(sys + kBudgetEnd);
        for (auto p = pb; pb && p + kBudgetStride <= pe && s->npools < 32; p += kBudgetStride) {
            PoolRec& q = s->pools[s->npools++];
            q.id = *reinterpret_cast<const uint32_t*>(p);
            q.active = p[kPoolActive];
            q.limit = *reinterpret_cast<const int*>(p + kPoolLimit);
            q.used = *reinterpret_cast<const int*>(p + kPoolUsed);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        ok = false;
    }
    if (lock) LeaveCriticalSection(lock);
    return ok;
}

std::string Report(const Filter& f) {
    auto s = std::make_unique<Snap>();
    if (!Read(f, s.get())) return "{\"ok\":false,\"error\":\"no spawn system / fault reading it\"}";
    std::string objs = "[", pools = "[";
    for (int k = 0; k < s->listed; ++k) {
        const Rec& r = s->recs[k];
        if (k) objs += ",";
        Append(objs, "{\"pool\":\"%s\",\"def\":%u,\"def_hash\":\"%08X\",\"class\":\"%s\"", PoolName(r.pid), r.def, r.hash, r.cls);
        if (r.have) Append(objs, ",\"pos\":[%.2f,%.2f,%.2f],\"yaw\":%.1f", r.pos[0], r.pos[1], r.pos[2], r.yaw);
        objs += "}";
    }
    for (int k = 0; k < s->npools; ++k) {
        const PoolRec& q = s->pools[k];
        if (k) pools += ",";
        Append(pools, "{\"pool\":\"%s\",\"active\":%d,\"limit\":%d,\"used\":%d}", PoolName(q.id), q.active, q.limit, q.used);
    }
    return "{\"ok\":true,\"count\":" + std::to_string(s->total) + ",\"listed\":" + std::to_string(s->listed) +
           ",\"skipped\":" + std::to_string(s->skipped) + ",\"objects\":" + objs + "],\"pools\":" + pools + "]}";
}

}  // namespace

std::string Handle(const std::vector<std::string>& a) {
    Filter f;
    for (size_t i = 1; i < a.size(); ++i) {
        if (a[i] == "near" && i + 3 < a.size()) {
            f.area = true;
            f.x = static_cast<float>(atof(a[i + 1].c_str()));
            f.z = static_cast<float>(atof(a[i + 2].c_str()));
            f.r = static_cast<float>(atof(a[i + 3].c_str()));
            i += 3;
        } else if (a[i] == "max" && i + 1 < a.size()) {
            f.max = atoi(a[++i].c_str());
        } else {
            bool found = false;
            for (const auto& p : kPools)
                if (a[i] == p.name) {
                    f.pool = p.id;
                    found = true;
                }
            if (!found)
                return "{\"ok\":false,\"error\":\"usage: spawned [POOL] [near X Z R] [max N]; pools: civilians combatants vehicles "
                       "watercraft aircraft animals trains encounters props effects road_decoration devices weapons\"}";
        }
    }
    return game_jobs::Run(game_jobs::kPostSim, "spawned", [f]() { return Report(f); });
}

}  // namespace jc3mod::features::spawn_probe
