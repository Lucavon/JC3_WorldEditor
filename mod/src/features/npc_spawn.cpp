// Feature "npc_spawn": hotkeys that spawn an NPC next to the player (docs/npc-spawn.md).
//
// Calls the engine's own spawn system: CSpawnSystem::Spawn(tags, matrix, flags, callback, userdata). `tags` is a
// tag expression ("character,rebel": every tag must match, '-'/'!' negates) that selects one of the spawn
// definitions loaded from settings/spawn_*_defs.bin; the system loads the character entity (.ee), builds it and
// calls `callback` with the new game objects. The call is made on the game thread: the single call to
// CSpawnSystem::StartUpdate in CGameStateRun::Update is redirected to StartUpdateHook, and the hotkey thread only
// records which slot was pressed.
#include "features/npc_spawn.h"

#include <Windows.h>

#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <string>

#include "code_patch.h"
#include "config.h"
#include "features/level_design.h"
#include "features/live_spawn.h"
#include "log.h"

namespace jc3mod::features::npc_spawn {
namespace {

constexpr uintptr_t kCallStartUpdate = 0x1409f1640;   // in CGameStateRun::Update
constexpr uintptr_t kStartUpdate = 0x140effa60;       // void (CSpawnSystem*)
constexpr uintptr_t kSpawnSystemPtr = 0x142f18998;    // CSpawnSystem* (Base::CSingle<CSpawnSystem>)
constexpr uintptr_t kSpawn = 0x140e97da0;             // void (CSpawnSystem*, const char* tags, const CMatrix4f*, uint flags, cb, user)
constexpr uintptr_t kGetLocalPlayerCharacter = 0x1407d5b00;
constexpr size_t kCharacterWorldMatrixT1 = 0x2830;    // CMatrix4f (row major), translation in elements 12..14
constexpr uint32_t kFlagsDebugSpawn = 0x2013c;        // CSpawnSystem::FF_DEBUG_SPAWN_CHECKS

using PFN_StartUpdate = void (*)(void*);
using PFN_SpawnCallback = void (*)(const void* objects, void* user);  // objects = std::vector<boost::shared_ptr<CGameObject>>*
using PFN_Spawn = void (*)(void* spawn_system, const char* tags, const float* matrix, uint32_t flags, PFN_SpawnCallback cb,
                           void* user);
using PFN_GetLocalPlayerCharacter = void* (*)();

PFN_StartUpdate g_origStartUpdate = nullptr;
std::atomic<int> g_requested{-1};  // slot index, -1 = none
std::atomic<int> g_ipcRequested{-1};  // harness: ignores [npc_spawn] enabled

// DV: positioned spawns of any tag expression (`spawn at X Y Z HEADING TAGS`), queued by any thread, issued on the game thread
// by StartUpdateHook. Request ids count up from 1; a tracked object of one reports "req": id instead of "slot".
struct AtRequest {
    int id;
    float m[16];
    char tags[96];
};
constexpr int kMaxAt = 8;
AtRequest g_at[kMaxAt];
int g_atCount = 0;
SRWLOCK g_atLock = SRWLOCK_INIT;
std::atomic<int> g_nextAt{1};

struct Request {
    int slot;  // 0..3 = an ini slot; < 0 = -(id) of a positioned request (DV)
    char tags[96];
};
static_assert(sizeof(Config::NpcSpawn::Slot::tags) <= 96, "slot tags fit a request");

// Spawned objects for the harness "npcs" report. Each keeps a weak reference: boost::detail::sp_counted_base is
// {vtable; int use_count_; int weak_count_} (+8 / +0xc), so incrementing weak_count_ keeps the count block alive and
// use_count_ == 0 then means the object is gone. The weak references are never released (a few bytes per spawned NPC).
struct Tracked {
    uintptr_t px;   // CGameObject*
    uintptr_t pn;   // sp_counted_base*
    int slot;
};
constexpr int kMaxTracked = 128;
Tracked g_tracked[kMaxTracked];
std::atomic<int> g_trackedCount{0};

// boost::shared_ptr is {T* px; sp_counted_base* pn}: 16 bytes per element.
void SpawnDone(const void* objects, void* user) {
    auto r = static_cast<Request*>(user);
    size_t count = 0;
    __try {
        auto v = static_cast<const uintptr_t*>(objects);
        count = (v[1] - v[0]) / 16;
        for (size_t i = 0; i < count; ++i) {
            auto e = reinterpret_cast<const uintptr_t*>(v[0] + 16 * i);
            const int k = g_trackedCount.load();
            if (k >= kMaxTracked || !e[0] || !e[1]) continue;
            InterlockedIncrement(reinterpret_cast<volatile LONG*>(e[1] + 0xc));
            g_tracked[k] = {e[0], e[1], r->slot};
            g_trackedCount = k + 1;
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    if (r->slot < 0) {
        LOG("npc_spawn: request %d '%s' spawned %zu object(s)", -r->slot, r->tags, count);
    } else {
        LOG("npc_spawn: slot %d '%s' spawned %zu object(s)", r->slot + 1, r->tags, count);
    }
    delete r;
}

// One tracked object: alive (use count > 0), RTTI class of the complete object, world position for characters.
bool ReadTracked(const Tracked& t, bool* alive, const char** cls, float* pos) {
    __try {
        *alive = *reinterpret_cast<const volatile LONG*>(t.pn + 8) > 0;
        *cls = "";
        if (!*alive) return true;
        auto obj = reinterpret_cast<const uint8_t*>(t.px);
        auto vtable = *reinterpret_cast<const uint8_t* const*>(obj);
        auto col = *reinterpret_cast<const uint8_t* const*>(vtable - 8);
        auto full = obj - *reinterpret_cast<const uint32_t*>(col + 4);
        *cls = reinterpret_cast<const char*>(ExeAddress(0x140000000) + *reinterpret_cast<const uint32_t*>(col + 12) + 0x10);
        if (strstr(*cls, "CCharacter")) {
            memcpy(pos, full + kCharacterWorldMatrixT1 + 12 * sizeof(float), 3 * sizeof(float));
        } else {
            pos[0] = pos[1] = pos[2] = NAN;
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

// SEH-only helpers: no C++ objects with destructors in these functions.
bool ReadPlayerMatrix(float* out16) {
    __try {
        auto get = reinterpret_cast<PFN_GetLocalPlayerCharacter>(ExeAddress(kGetLocalPlayerCharacter));
        auto ch = static_cast<const uint8_t*>(get());
        if (!ch) return false;
        memcpy(out16, ch + kCharacterWorldMatrixT1, 16 * sizeof(float));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return std::isfinite(out16[12]) && std::isfinite(out16[13]) && std::isfinite(out16[14]) && std::fabs(out16[12]) < 100000.0f &&
           std::fabs(out16[14]) < 100000.0f;
}

bool CallSpawn(void* system, const char* tags, const float* matrix, Request* r) {
    __try {
        reinterpret_cast<PFN_Spawn>(ExeAddress(kSpawn))(system, tags, matrix, kFlagsDebugSpawn, SpawnDone, r);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

void Issue(const Config::NpcSpawn& c, int slot) {
    const auto& s = c.slots[slot];
    void* system = *reinterpret_cast<void**>(ExeAddress(kSpawnSystemPtr));
    if (!system) {
        LOG("npc_spawn: no spawn system yet");
        return;
    }
    alignas(16) float player[16];
    if (!ReadPlayerMatrix(player)) {
        LOG("npc_spawn: no local player character");
        return;
    }
    // Yaw-only frame: forward = the player's facing (row 2) flattened onto the ground plane. The NPC stands
    // `distance` metres ahead of the player and looks back at them (identity rotation faces +Z, right = up x forward).
    float fx = player[8], fz = player[10];
    const float len = std::sqrt(fx * fx + fz * fz);
    if (len > 1e-3f) {
        fx /= len;
        fz /= len;
    } else {
        fx = 0.0f;
        fz = 1.0f;
    }
    alignas(16) float m[16] = {};
    m[0] = -fz;  // right of an NPC facing (-fx, -fz)
    m[2] = fx;
    m[5] = 1.0f;
    m[8] = -fx;  // forward
    m[10] = -fz;
    m[12] = player[12] + fx * c.distance;
    m[13] = player[13] + c.height;
    m[14] = player[14] + fz * c.distance;
    m[15] = 1.0f;

    auto r = new Request{slot, {}};
    strncpy_s(r->tags, s.tags, _TRUNCATE);
    LOG("npc_spawn: slot %d tags '%s' at X %.1f Y %.1f Z %.1f", slot + 1, r->tags, m[12], m[13], m[14]);
    if (!CallSpawn(system, r->tags, m, r)) {
        LOG("npc_spawn: CSpawnSystem::Spawn faulted");
        delete r;
    }
}

// DV: the queued positioned requests (game thread).
void IssueQueued() {
    AtRequest q[kMaxAt];
    int n = 0;
    AcquireSRWLockExclusive(&g_atLock);
    n = g_atCount;
    for (int i = 0; i < n; ++i) q[i] = g_at[i];
    g_atCount = 0;
    ReleaseSRWLockExclusive(&g_atLock);
    if (!n) return;
    void* system = *reinterpret_cast<void**>(ExeAddress(kSpawnSystemPtr));
    for (int i = 0; i < n; ++i) {
        if (!system) {
            LOG("npc_spawn: request %d dropped: no spawn system yet", q[i].id);
            continue;
        }
        auto r = new Request{-q[i].id, {}};
        strncpy_s(r->tags, q[i].tags, _TRUNCATE);
        LOG("npc_spawn: request %d tags '%s' at X %.1f Y %.1f Z %.1f", q[i].id, r->tags, q[i].m[12], q[i].m[13], q[i].m[14]);
        if (!CallSpawn(system, r->tags, q[i].m, r)) {
            LOG("npc_spawn: CSpawnSystem::Spawn faulted");
            delete r;
        }
    }
}

void StartUpdateHook(void* spawn_system) {
    level_design::OnSpawnUpdate(spawn_system);  // LD-a: pool m_Active bytes + Despawn while level design restricts spawns
    IssueQueued();
    live_spawn::OnSpawnUpdate(spawn_system);  // LS: the editor's instant placement (same game-thread point)
    const int slot = g_requested.exchange(-1);
    const int ipc = g_ipcRequested.exchange(-1);
    if (slot >= 0 || ipc >= 0) {
        const Config::NpcSpawn c = config::Get().npc_spawn;
        if (slot >= 0 && c.enabled && c.slots[slot].tags[0]) Issue(c, slot);
        if (ipc >= 0 && c.slots[ipc].tags[0]) Issue(c, ipc);
    }
    g_origStartUpdate(spawn_system);
}

bool GameHasFocus() {
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
    return pid == GetCurrentProcessId();
}

DWORD WINAPI HotkeyThread(void*) {
    bool was_down[Config::NpcSpawn::kSlots] = {};
    for (;;) {
        Sleep(30);
        const Config::NpcSpawn c = config::Get().npc_spawn;
        const bool focus = c.enabled && GameHasFocus();
        for (int i = 0; i < Config::NpcSpawn::kSlots; ++i) {
            const auto& s = c.slots[i];
            const bool down = focus && s.key && s.tags[0] && (GetAsyncKeyState(s.key) & 0x8000);
            if (down && !was_down[i]) {
                g_requested = i;
                LOG("npc_spawn: key for slot %d pressed", i + 1);
            }
            was_down[i] = down;
        }
    }
}

}  // namespace

std::string Report() {
    std::string out = "[";
    const int n = g_trackedCount.load();
    for (int i = 0; i < n; ++i) {
        bool alive = false;
        const char* cls = "";
        float p[3] = {NAN, NAN, NAN};
        char b[256];
        if (!ReadTracked(g_tracked[i], &alive, &cls, p)) {
            snprintf(b, sizeof b, "{\"id\":%d,\"slot\":%d,\"error\":\"fault\"}", i, g_tracked[i].slot + 1);
        } else {
            const bool req = g_tracked[i].slot < 0;  // DV: a positioned request
            int k = snprintf(b, sizeof b, "{\"id\":%d,\"%s\":%d,\"alive\":%s,\"class\":\"%s\"", i, req ? "req" : "slot",
                             req ? -g_tracked[i].slot : g_tracked[i].slot + 1, alive ? "true" : "false", cls);
            if (std::isfinite(p[0]) && k > 0 && k < static_cast<int>(sizeof b))
                k += snprintf(b + k, sizeof b - k, ",\"pos\":[%.2f,%.2f,%.2f]", p[0], p[1], p[2]);
            if (k > 0 && k < static_cast<int>(sizeof b) - 1) snprintf(b + k, sizeof b - k, "}");
        }
        if (i) out += ",";
        out += b;
    }
    return out + "]";
}

void ForgetAll() { g_trackedCount = 0; }

bool Tracked(int id, uintptr_t* go, uintptr_t* count_block) {
    if (id < 0 || id >= g_trackedCount.load()) return false;
    *go = g_tracked[id].px;
    *count_block = g_tracked[id].pn;
    return true;
}

int TrackedCount() { return g_trackedCount.load(); }

bool RequestSpawn(int slot) {
    if (slot < 0 || slot >= Config::NpcSpawn::kSlots || !config::Get().npc_spawn.slots[slot].tags[0]) return false;
    g_ipcRequested = slot;
    return true;
}

int RequestSpawnAt(const char* tags, const float* matrix16) {
    AcquireSRWLockExclusive(&g_atLock);
    int id = 0;
    if (g_atCount < kMaxAt) {
        id = g_nextAt.fetch_add(1);
        AtRequest& r = g_at[g_atCount++];
        r.id = id;
        memcpy(r.m, matrix16, sizeof r.m);
        strncpy_s(r.tags, tags, _TRUNCATE);
    }
    ReleaseSRWLockExclusive(&g_atLock);
    return id;
}

void Install() {
    if (!RedirectCall(kCallStartUpdate, kStartUpdate, reinterpret_cast<void*>(&StartUpdateHook),
                      reinterpret_cast<void**>(&g_origStartUpdate))) {
        LOG("npc_spawn: not installed");
        return;
    }
    // Creating (not waiting on) a thread is fine under the loader lock.
    if (HANDLE t = CreateThread(nullptr, 0, HotkeyThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("npc_spawn: installed");
}

}  // namespace jc3mod::features::npc_spawn
