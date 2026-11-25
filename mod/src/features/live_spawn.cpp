// Feature "live_spawn" (LS, docs/live-spawn.md): the editor's instant placement through the engine's own spawn system.
//
// Path (docs/spawn-system.md §4.1-§4.2): the queued CSpawnSystem::Spawn(tags, matrix, flags, callback, user) `0x140e97da0` creates a
// factory for the tag jc3mod_live_NNNN (one definition of the jc3mod_live pool), which raises the definition's request count; the
// spawn worker streams its .ee in (the definition only loads when asked) and then builds it like any spawned entity
// (CSpawnFactoryImpl::Spawn: CreateObject + SetProperties + CreateHierarchy + InitTransform per top-level object) and calls back with
// the new objects. Flags: npc_spawn's debug set 0x2013c (no budget / distance / visibility / physics / spot checks) + 0x40 (no
// per-frame time budget) + 0x1000 (mission-critical: object flag +0xc0 bit 12, so the rank cull never removes it, §5.2).
// A slot is one model (the editor writes its .ee once per game process); each `lspawn at` is one instance of it, a request. All
// instances of a slot share the objectid48s of its .epe; each spawn gets its own user-data word, so the full map key (oid_raw)
// names one instance (live_objects / ld_select take 16-hex-digit ids as exact keys).
// The callback can come on the spawn worker: it only records the objects (weak references, as npc_spawn); their map keys are read on
// the next game-thread update (live_objects::KeyOfLoaded) and then reported to the editor as one event.
#include "features/live_spawn.h"

#include <Windows.h>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <string>
#include <vector>

#include "code_patch.h"
#include "features/editor_link_server.h"
#include "features/live_objects.h"
#include "features/pick_math.h"
#include "log.h"

namespace jc3mod::features::live_spawn {
namespace {

constexpr uintptr_t kSpawn = 0x140e97da0;          // void (CSpawnSystem*, const char* tags, const CMatrix4f*, uint flags, cb, user)
constexpr uintptr_t kDespawnObject = 0x140effd40;  // int (CSpawnSystem*, CGameObject*, bool force)
constexpr uint32_t kFlags = 0x2013c | 0x40 | 0x1000;
constexpr int kSlots = 1024;                       // = tools/editor/live_spawn_data.py SLOTS
constexpr ULONGLONG kLoadTimeoutMs = 20000;        // a definition that has not built by then never will (no data / no file)
constexpr ULONGLONG kKeyTimeoutMs = 3000;          // objects not in the object map by then are reported without ids
constexpr size_t kMaxObjects = 64;
constexpr size_t kMaxReqs = 4096;                  // instances alive at once (the pool allows 999; removed ones are forgotten)

using PFN_SpawnCallback = void (*)(const void* objects, void* user);
using PFN_Spawn = void (*)(void*, const char*, const float*, uint32_t, PFN_SpawnCallback, void*);
using PFN_DespawnObject = int (*)(void*, void*, bool);

enum State { kQueued, kIssued, kSpawned, kReported, kFailed };
const char* StateName(State s) {
    static const char* n[] = {"queued", "loading", "spawned", "spawned", "failed"};
    return n[s];
}

struct Obj {
    uintptr_t px = 0, pn = 0;  // CGameObject*, sp_counted_base* (weak reference held)
    uint64_t key = 0;
    std::string cls;
};
struct Req {  // one spawned instance of a slot
    int slot = 0;
    State state = kQueued;
    float m[16] = {};
    ULONGLONG t = 0;  // issued / spawned at
    std::vector<Obj> objs;
    bool rm = false;
};

std::mutex g_m;
std::map<int, Req> g_reqs;
int g_next = 0;  // next unused slot
int g_nextReq = 1;

std::string Hex(uint64_t v, int digits) {
    char b[24];
    snprintf(b, sizeof b, "%0*llx", digits, static_cast<unsigned long long>(v));
    return b;
}

// SEH-only helpers (no C++ objects with destructors).
size_t ReadSpawned(const void* objects, uintptr_t* px, uintptr_t* pn, size_t cap) {
    size_t n = 0;
    __try {
        auto v = static_cast<const uintptr_t*>(objects);
        const size_t count = (v[1] - v[0]) / 16;  // vector<shared_ptr<CGameObject>>: {px, pn} per element
        for (size_t i = 0; i < count && n < cap; ++i) {
            auto e = reinterpret_cast<const uintptr_t*>(v[0] + 16 * i);
            if (!e[0] || !e[1]) continue;
            InterlockedIncrement(reinterpret_cast<volatile LONG*>(e[1] + 0xc));  // weak_count_: the count block stays readable
            px[n] = e[0];
            pn[n] = e[1];
            ++n;
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return n;
}

bool IsAlive(uintptr_t pn) {
    __try {
        return *reinterpret_cast<const volatile LONG*>(pn + 8) > 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallSpawn(void* system, const char* tags, const float* m, void* user, PFN_SpawnCallback cb) {
    __try {
        reinterpret_cast<PFN_Spawn>(ExeAddress(kSpawn))(system, tags, m, kFlags, cb, user);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

bool CallDespawn(void* system, uintptr_t px) {
    __try {
        reinterpret_cast<PFN_DespawnObject>(ExeAddress(kDespawnObject))(system, reinterpret_cast<void*>(px), true);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

std::string EvHead(int req, int slot) {
    return "{\"ev\":\"lspawn\",\"req\":" + std::to_string(req) + ",\"slot\":" + std::to_string(slot);
}

void SpawnDone(const void* objects, void* user) {
    const int req = static_cast<int>(reinterpret_cast<intptr_t>(user));
    uintptr_t px[kMaxObjects], pn[kMaxObjects];
    const size_t n = ReadSpawned(objects, px, pn, kMaxObjects);
    int slot = -1;
    {
        std::lock_guard<std::mutex> l(g_m);
        auto it = g_reqs.find(req);
        if (it == g_reqs.end()) return;
        Req& r = it->second;
        slot = r.slot;
        r.objs.clear();
        for (size_t i = 0; i < n; ++i) {
            Obj o;
            o.px = px[i];
            o.pn = pn[i];
            r.objs.push_back(o);
        }
        r.state = n ? kSpawned : kFailed;
        r.t = GetTickCount64();
    }
    LOG("live_spawn: request %d (slot %d) spawned %zu object(s)", req, slot, n);
    if (!n) editor_link::PushEvent(EvHead(req, slot) + ",\"ok\":false,\"error\":\"the spawn built no object\"}");
}

std::string ObjectsJson(const Req& r, bool alive) {
    std::string o = "[";
    for (size_t i = 0; i < r.objs.size(); ++i) {
        const Obj& b = r.objs[i];
        if (i) o += ",";
        o += "{\"oid\":\"" + (b.key ? Hex(pick_math::Oid48FromKey(b.key), 12) : std::string()) + "\",\"oid_raw\":\"" +
             (b.key ? Hex(b.key, 16) : std::string()) + "\",\"ud\":" + std::to_string(pick_math::UserDataOfKey(b.key)) +
             ",\"cls\":\"" + b.cls + "\"";
        if (alive) o += std::string(",\"alive\":") + (IsAlive(b.pn) ? "true" : "false");
        o += "}";
    }
    return o + "]";
}

std::string Error(const std::string& e) { return "{\"ok\":false,\"error\":\"" + e + "\"}"; }

}  // namespace

std::string Handle(const std::vector<std::string>& a) {
    const std::string sub = a.size() > 1 ? a[1] : "";
    if (sub == "alloc") {
        std::lock_guard<std::mutex> l(g_m);
        if (g_next >= kSlots) return Error("all " + std::to_string(kSlots) + " live spawn slots (models) of this game session are used: restart the game");
        const int slot = g_next++;
        return "{\"ok\":true,\"slot\":" + std::to_string(slot) + ",\"slots\":" + std::to_string(kSlots) + "}";
    }
    if (sub == "at") {
        if (a.size() != 19) return Error("usage: lspawn at SLOT M0..M15");
        Req r;
        r.slot = atoi(a[2].c_str());
        if (r.slot < 0 || r.slot >= kSlots) return Error("slot out of range");
        for (int i = 0; i < 16; ++i) {
            char* end = nullptr;
            r.m[i] = strtof(a[3 + i].c_str(), &end);
            if (!end || *end || !std::isfinite(r.m[i])) return Error("bad matrix value " + a[3 + i]);
        }
        std::lock_guard<std::mutex> l(g_m);
        if (g_reqs.size() >= kMaxReqs) return Error("too many live spawns at once");
        const int id = g_nextReq++;
        g_reqs[id] = r;
        if (r.slot >= g_next) g_next = r.slot + 1;
        return "{\"ok\":true,\"req\":" + std::to_string(id) + ",\"slot\":" + std::to_string(r.slot) + ",\"state\":\"queued\"}";
    }
    if (sub == "rm") {
        int n = 0;
        std::lock_guard<std::mutex> l(g_m);
        for (size_t i = 2; i < a.size(); ++i) {
            auto it = g_reqs.find(atoi(a[i].c_str()));
            if (it == g_reqs.end()) continue;
            if (it->second.state == kQueued || it->second.state == kFailed) {
                g_reqs.erase(it);  // never issued / nothing to remove
            } else {
                it->second.rm = true;  // despawned on the next update (also when its objects only arrive later)
            }
            ++n;
        }
        return "{\"ok\":true,\"removing\":" + std::to_string(n) + "}";
    }
    if (sub == "list") {
        std::lock_guard<std::mutex> l(g_m);
        std::string o = "{\"ok\":true,\"next_slot\":" + std::to_string(g_next) + ",\"spawns\":[";
        bool first = true;
        for (const auto& kv : g_reqs) {
            if (!first) o += ",";
            first = false;
            o += "{\"req\":" + std::to_string(kv.first) + ",\"slot\":" + std::to_string(kv.second.slot) + ",\"state\":\"" +
                 StateName(kv.second.state) + "\",\"objects\":" + ObjectsJson(kv.second, true) + "}";
        }
        return o + "]}";
    }
    return Error("usage: lspawn alloc | at SLOT M0..M15 | rm REQ... | list");
}

void OnSpawnUpdate(void* system) {
    if (!system) return;
    struct Issue {
        int req, slot;
        float m[16];
    };
    std::vector<Issue> issue;
    std::vector<uintptr_t> despawn;
    std::vector<std::string> events;
    const ULONGLONG now = GetTickCount64();
    {
        std::lock_guard<std::mutex> l(g_m);
        for (auto it = g_reqs.begin(); it != g_reqs.end();) {
            Req& r = it->second;
            if (r.state == kQueued) {
                Issue q{it->first, r.slot, {}};
                memcpy(q.m, r.m, sizeof q.m);
                issue.push_back(q);
                r.state = kIssued;
                r.t = now;
            } else if (r.state == kIssued && now - r.t > kLoadTimeoutMs) {
                r.state = kFailed;
                events.push_back(EvHead(it->first, r.slot) +
                                 ",\"ok\":false,\"error\":\"not spawned after 20 s: is the jc3mod_live data installed (one game restart) and the slot file written?\"}");
            } else if (r.state == kSpawned) {
                bool all = true;
                for (Obj& o : r.objs)
                    if (!o.key && !live_objects::KeyOfLoaded(reinterpret_cast<const uint8_t*>(o.px), &o.key, &o.cls)) all = false;
                if (all || now - r.t > kKeyTimeoutMs) {
                    r.state = kReported;
                    if (!r.rm) events.push_back(EvHead(it->first, r.slot) + ",\"ok\":true,\"objects\":" + ObjectsJson(r, false) + "}");
                }
            }
            if (r.rm && (r.state == kSpawned || r.state == kReported)) {
                for (const Obj& o : r.objs)
                    if (IsAlive(o.pn)) despawn.push_back(o.px);
                it = g_reqs.erase(it);
                continue;
            }
            ++it;
        }
    }
    for (const Issue& q : issue) {
        char tags[32];
        snprintf(tags, sizeof tags, "jc3mod_live_%04d", q.slot);
        LOG("live_spawn: request %d '%s' at X %.1f Y %.1f Z %.1f", q.req, tags, q.m[12], q.m[13], q.m[14]);
        if (!CallSpawn(system, tags, q.m, reinterpret_cast<void*>(static_cast<intptr_t>(q.req)), SpawnDone)) {
            LOG("live_spawn: CSpawnSystem::Spawn faulted (request %d)", q.req);
            std::lock_guard<std::mutex> l(g_m);
            auto it = g_reqs.find(q.req);
            if (it != g_reqs.end()) it->second.state = kFailed;
            events.push_back(EvHead(q.req, q.slot) + ",\"ok\":false,\"error\":\"CSpawnSystem::Spawn faulted\"}");
        }
    }
    for (uintptr_t px : despawn)
        if (!CallDespawn(system, px)) LOG("live_spawn: Despawn faulted");
    for (const std::string& e : events) editor_link::PushEvent(e);
}

}  // namespace jc3mod::features::live_spawn
