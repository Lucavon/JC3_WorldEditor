// Feature "nav_probe": reads the navmesh streamer's loaded tiles and their streaming sets (docs/navmesh.md).
//
// CNavMeshStreamer (ctor 0x1406873f0): +0x10 CHavokAiWorld*, +0x20 25 slots of 0x40 bytes (SNavMesh: +0 hkaiNavMesh*,
// +8 instance, +0x10 graph, +0x18 graph instance, +0x20 mediator, +0x28 buffer, +0x30 size, +0x34 in-world flag,
// +0x38 tile index z*n+x, n = world_size::NavTilesPerSide()), +0x660 loaded slot count. CreateResource (0x140671280) fills slot [count] and stitches it
// to the loaded ones (hkaiStreamingUtils::findEdgeOverlaps), which writes the connections into the streaming sets of
// both meshes: hkaiNavMesh +0x40 hkArray<hkaiStreamingSet> (56 B: u32 thisUid, u32 oppositeUid, hkArray meshConnections
// (16 B each), hkArray graphConnections, hkArray volumeConnections). Its only caller, NavMeshReadHandler, calls it at
// 0x140671657; that call is redirected for `navtrace`. `navreload` works on AI thread 2 before CAiPathfinder2::DoWork (the call
// from RunAIThread2_Proxy is redirected; nav_probe_math.h says why).
#include "features/nav_probe.h"

#include <Windows.h>

#include <atomic>
#include <mutex>
#include <cstdint>
#include <cstdio>

#include "code_patch.h"
#include "features/nav_probe_math.h"
#include "features/world_size.h"
#include "features/world_size_math.h"
#include "features/world_size_sites.h"
#include "log.h"

namespace jc3mod::features::nav_probe {
namespace {

namespace npm = jc3mod::nav_probe_math;
namespace wn = jc3mod::world_size_nav;
namespace wsites = jc3mod::world_size_sites;

// Tile names: X_Z of the streamer's tile index (64 wide in vanilla, wider with [world_size] navmesh).
int TileX(int tile) { return jc3mod::world_size_math::TileX(tile, world_size::NavTilesPerSide()); }
int TileZ(int tile) { return jc3mod::world_size_math::TileZ(tile, world_size::NavTilesPerSide()); }

constexpr uintptr_t kCallCreateResource = 0x140671657;  // in CNavMeshStreamer::NavMeshReadHandler
constexpr uintptr_t kCreateResource = 0x140671280;
constexpr uintptr_t kCallUnload = wsites::kNavDestroyCallVa;  // UpdateTileSelection -> CHavokAiWorld::DestroyMesh(world, STile*)
constexpr uintptr_t kUnload = wsites::kNavDestroyMeshVa;

using PFN_CreateResource = int (*)(void* streamer, void* buffer, uint32_t a, uint32_t b);
PFN_CreateResource g_orig = nullptr;
std::atomic<uintptr_t> g_streamer{0};
std::atomic<bool> g_trace{false};

void LogSlot(const char* what, uintptr_t slot);

int CreateResourceHook(void* streamer, void* buffer, uint32_t a, uint32_t b) {
    if (g_streamer.exchange(reinterpret_cast<uintptr_t>(streamer)) != reinterpret_cast<uintptr_t>(streamer)) {
        LOG("nav_probe: CNavMeshStreamer at %p", streamer);
    }
    const bool trace = g_trace.load();
    if (trace) LOG("nav_probe: trace: CreateResource begin (thread %lu)", GetCurrentThreadId());
    const int r = g_orig(streamer, buffer, a, b);
    if (trace) {
        const uintptr_t st = reinterpret_cast<uintptr_t>(streamer);
        __try {
            const int n = *reinterpret_cast<const int*>(st + 0x660);
            if (n > 0) LogSlot("CreateResource end, newest slot", st + 0x20 + 0x40 * static_cast<uintptr_t>(n - 1));
        } __except (EXCEPTION_EXECUTE_HANDLER) {
        }
    }
    return r;
}

using PFN_Unload = void (*)(void* world, void* slot);
PFN_Unload g_orig_unload = nullptr;

void UnloadHook(void* world, void* slot) {
    if (g_trace.load()) {
        LOG("nav_probe: trace: unload begin (thread %lu)", GetCurrentThreadId());
        LogSlot("unload", reinterpret_cast<uintptr_t>(slot));
    }
    g_orig_unload(world, slot);
    if (g_trace.load()) LOG("nav_probe: trace: unload end");
}

struct Slot {
    int tile;
    uint32_t uid;
    int faces, edges, boundary, sets;
    uint32_t opp[16];
    int mesh_conn[16], graph_conn[16];
    uint8_t in_world;
};

bool ReadSlot(uintptr_t s, Slot* out) {
    __try {
        const uintptr_t mesh = *reinterpret_cast<const uintptr_t*>(s);
        out->tile = *reinterpret_cast<const int*>(s + 0x38);
        out->in_world = *reinterpret_cast<const uint8_t*>(s + 0x34);
        if (!mesh) return false;
        out->uid = *reinterpret_cast<const uint32_t*>(mesh + 0xa8);
        out->faces = *reinterpret_cast<const int*>(mesh + 0x18);
        out->edges = *reinterpret_cast<const int*>(mesh + 0x28);
        const uintptr_t edges = *reinterpret_cast<const uintptr_t*>(mesh + 0x20);
        int boundary = 0;
        for (int i = 0; i < out->edges; ++i) {
            if (*reinterpret_cast<const uint32_t*>(edges + 20 * i + 8) == 0xFFFFFFFFu) ++boundary;   // Edge.oppositeEdge
        }
        out->boundary = boundary;
        const uintptr_t sets = *reinterpret_cast<const uintptr_t*>(mesh + 0x40);
        out->sets = *reinterpret_cast<const int*>(mesh + 0x48);
        for (int k = 0; k < out->sets && k < 16; ++k) {
            const uintptr_t ss = sets + 56 * k;
            out->opp[k] = *reinterpret_cast<const uint32_t*>(ss + 4);
            out->mesh_conn[k] = *reinterpret_cast<const int*>(ss + 0x10);
            out->graph_conn[k] = *reinterpret_cast<const int*>(ss + 0x20);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

int ReadCount(uintptr_t st) {
    __try {
        return *reinterpret_cast<const int*>(st + 0x660);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return 0;
    }
}

}  // namespace

std::string Report() {
    const uintptr_t st = g_streamer.load();
    if (!st) return "[]";
    const int count = ReadCount(st);
    std::string out = "[";
    for (int i = 0; i < count && i < 25; ++i) {
        Slot s = {};
        char b[2048];
        if (!ReadSlot(st + 0x20 + 0x40 * i, &s)) {
            snprintf(b, sizeof b, "%s{\"slot\":%d,\"error\":\"unreadable\"}", i ? "," : "", i);
            out += b;
            continue;
        }
        int n = snprintf(b, sizeof b, "%s{\"slot\":%d,\"tile\":\"%d_%d\",\"uid\":\"%08X\",\"in_world\":%d,\"faces\":%d,"
                         "\"edges\":%d,\"boundary\":%d,\"sets\":[", i ? "," : "", i, TileX(s.tile), TileZ(s.tile), s.uid,
                         s.in_world, s.faces, s.edges, s.boundary);
        for (int k = 0; k < s.sets && k < 16; ++k) {
            n += snprintf(b + n, sizeof b - n, "%s{\"opp\":\"%08X\",\"mesh\":%d,\"graph\":%d}", k ? "," : "", s.opp[k],
                          s.mesh_conn[k], s.graph_conn[k]);
        }
        snprintf(b + n, sizeof b - n, "]}");
        out += b;
    }
    return out + "]";
}



namespace {
// One trace line for a slot: its tile, instance, section, original / owned face counts and the cutter table's view of it. `bad` counts
// table entries that name an owned face the instance does not have (what crashed removeOwnedFaces: owned array null, face index >= 1).
void LogSlot(const char* what, uintptr_t slot) {
    char line[400];
    line[0] = 0;
    __try {
        const uintptr_t st = g_streamer.load();
        const uintptr_t hw = st ? *reinterpret_cast<const uintptr_t*>(st + 0x10) : 0;
        const uintptr_t world = hw ? *reinterpret_cast<const uintptr_t*>(hw + 0x10) : 0;
        const uintptr_t cutter = world ? *reinterpret_cast<const uintptr_t*>(world + 0x28) : 0;
        const int tile = *reinterpret_cast<const int*>(slot + 0x38);
        const uintptr_t inst = *reinterpret_cast<const uintptr_t*>(slot + 8);
        if (!inst) {
            snprintf(line, sizeof line, "nav_probe: trace: %s: tile %d_%d, no instance, in_world %d", what, TileX(tile), TileZ(tile),
                     *reinterpret_cast<const uint8_t*>(slot + 0x34));
        } else {
            const int orig = *reinterpret_cast<const int*>(inst + 0x18);
            const int owned = *reinterpret_cast<const int*>(inst + 0x118);
            const uintptr_t optr = *reinterpret_cast<const uintptr_t*>(inst + 0x110);
            const int sec = *reinterpret_cast<const int*>(inst + 0x1d8);
            int t_orig = -1, t_size = -1, bad = 0, mapped = 0;
            uintptr_t coll_inst = 0;
            if (cutter && sec >= 0 && sec < 64) {
                const uintptr_t coll = *reinterpret_cast<const uintptr_t*>(cutter + 0x38);
                coll_inst = *reinterpret_cast<const uintptr_t*>(*reinterpret_cast<const uintptr_t*>(coll + 0x20) + 0x30 * static_cast<uintptr_t>(sec));
                const uintptr_t ent = *reinterpret_cast<const uintptr_t*>(cutter + 0x10) + 0x20 * static_cast<uintptr_t>(sec);
                t_orig = *reinterpret_cast<const int*>(ent);
                t_size = *reinterpret_cast<const int*>(ent + 0x18);
                const uintptr_t map = *reinterpret_cast<const uintptr_t*>(ent + 0x10);
                if (map && t_size > 0 && t_size < 1000000) {
                    for (int f = 0; f < t_size; ++f) {
                        const int v = *reinterpret_cast<const int*>(map + 4 * static_cast<uintptr_t>(f));
                        if (v < 0) continue;
                        ++mapped;
                        const int idx = f < t_orig ? v : f;
                        if (idx - orig >= owned || idx < 0) ++bad;
                    }
                }
            }
            snprintf(line, sizeof line,
                     "nav_probe: trace: %s: tile %d_%d slot-inst %p section %d in_world %d orig %d owned %d owned_ptr %p | table orig %d size %d "
                     "mapped %d bad %d | collection instance %p | thread %lu",
                     what, TileX(tile), TileZ(tile), reinterpret_cast<void*>(inst), sec, *reinterpret_cast<const uint8_t*>(slot + 0x34), orig,
                     owned, reinterpret_cast<void*>(optr), t_orig, t_size, mapped, bad, reinterpret_cast<void*>(coll_inst), GetCurrentThreadId());
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        snprintf(line, sizeof line, "nav_probe: trace: %s: unreadable", what);
    }
    LOG("%s", line);
}
}  // namespace

// Cutter state per loaded slot (2026-10-28 crash research, docs/navmesh.md "navreload crash"). hkaiNavMeshInstance: +0x18 original
// face count, +0x118 owned (cut) face count, +0x1d8 section id. hkaiNavMeshCutter (hkaiWorld +0x28): +0x10 per-section table of
// 0x20-byte entries {+0 int original faces, +0x10 int* map, +0x18 int size, +0x1c int capacity}; map[f < original] = first owned face
// derived from f (or -1), map[f >= original] = the original face that owned face came from (or -1). +0x38 streaming collection
// (+0x20 = sections of 0x30 bytes, instance pointer first), +0x48 / +0x58 = counts of two int arrays (dirty faces).
namespace {
struct CutSlot {
    int slot, tile, sec, orig, owned, t_orig, t_size, cut_faces, owned_live;
    uintptr_t inst;
};
struct CutAll {
    uintptr_t world, cutter;
    int d48, d58, n;
    CutSlot s[25];
};

bool ReadCut(uintptr_t st, CutAll* o) {
    __try {
        const int count = *reinterpret_cast<const int*>(st + 0x660);
        const uintptr_t hw = *reinterpret_cast<const uintptr_t*>(st + 0x10);
        o->world = hw ? *reinterpret_cast<const uintptr_t*>(hw + 0x10) : 0;
        o->cutter = o->world ? *reinterpret_cast<const uintptr_t*>(o->world + 0x28) : 0;
        o->d48 = o->cutter ? *reinterpret_cast<const int*>(o->cutter + 0x48) : -1;
        o->d58 = o->cutter ? *reinterpret_cast<const int*>(o->cutter + 0x58) : -1;
        o->n = 0;
        for (int i = 0; i < count && i < 25; ++i) {
            CutSlot& r = o->s[o->n++];
            const uintptr_t s = st + 0x20 + 0x40 * i;
            r = CutSlot{i, *reinterpret_cast<const int*>(s + 0x38), -1, -1, -1, -1, -1, 0, 0, *reinterpret_cast<const uintptr_t*>(s + 8)};
            if (!r.inst) continue;
            r.orig = *reinterpret_cast<const int*>(r.inst + 0x18);
            r.owned = *reinterpret_cast<const int*>(r.inst + 0x118);
            r.sec = *reinterpret_cast<const int*>(r.inst + 0x1d8);
            if (o->cutter && r.sec >= 0 && r.sec < 64) {
                const uintptr_t ent = *reinterpret_cast<const uintptr_t*>(o->cutter + 0x10) + 0x20 * static_cast<uintptr_t>(r.sec);
                r.t_orig = *reinterpret_cast<const int*>(ent);
                r.t_size = *reinterpret_cast<const int*>(ent + 0x18);
                const uintptr_t map = *reinterpret_cast<const uintptr_t*>(ent + 0x10);
                if (map && r.t_size > 0 && r.t_size < 1000000) {
                    for (int f = 0; f < r.t_size; ++f) {
                        if (*reinterpret_cast<const int*>(map + 4 * static_cast<uintptr_t>(f)) < 0) continue;
                        if (f < r.t_orig) ++r.cut_faces; else ++r.owned_live;
                    }
                }
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}
}  // namespace

std::string CutReport() {
    const uintptr_t st = g_streamer.load();
    if (!st) return "[]";
    CutAll a = {};
    const bool ok = ReadCut(st, &a);
    char b[640];
    snprintf(b, sizeof b, "[{\"ok\":%s,\"world\":\"%p\",\"cutter\":\"%p\",\"dirty48\":%d,\"dirty58\":%d,\"slots\":[", ok ? "true" : "false",
             reinterpret_cast<void*>(a.world), reinterpret_cast<void*>(a.cutter), a.d48, a.d58);
    std::string out = b;
    for (int i = 0; i < a.n; ++i) {
        const CutSlot& r = a.s[i];
        snprintf(b, sizeof b, "%s{\"slot\":%d,\"tile\":\"%d_%d\",\"instance\":\"%p\",\"section\":%d,\"orig\":%d,\"owned\":%d,"
                 "\"t_orig\":%d,\"t_size\":%d,\"cut_faces\":%d,\"owned_mapped\":%d}", i ? "," : "", r.slot, TileX(r.tile), TileZ(r.tile),
                 reinterpret_cast<void*>(r.inst), r.sec, r.orig, r.owned, r.t_orig, r.t_size, r.cut_faces, r.owned_live);
        out += b;
    }
    return out + "]}]";
}

namespace {
// Slot index of a loaded tile, -1 if none (or unreadable): for the harness thread, which reads the streamer while AI thread 2 runs.
int FindSlot(uintptr_t st, int tile) {
    __try {
        return npm::FindTile(reinterpret_cast<void*>(st), tile);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return -1;
}

// navreload's state (nav_probe_math.h): filled by the harness thread, worked off by AI thread 2 in DoWorkHook, one step per tick.
std::mutex g_q_mtx;
npm::Reload g_reload;
std::atomic<int> g_pending{0};  // npm::Pending(g_reload), so the per-tick hook costs one load while there is nothing to do
wn::Game g_unload;              // DestroyMesh (through UnloadHook when it is installed, so `navtrace` logs it) and std::swap<STile>

void ReloadStep(void* st) {
    npm::Result r;
    {
        std::lock_guard<std::mutex> lock(g_q_mtx);
        r = npm::Step(st, g_unload, &g_reload);
        g_pending.store(npm::Pending(g_reload));
    }
    const int x = TileX(r.tile), z = TileZ(r.tile);
    switch (r.event) {
        case npm::Event::kNone: break;
        case npm::Event::kUnloaded:
            LOG("nav_probe: navreload: tile %d_%d unloaded (slot %d) on the AI thread with the streamer quiet; it loads again from its file", x, z,
                r.slot);
            break;
        case npm::Event::kSkipped: LOG("nav_probe: navreload: tile %d_%d is not loaded any more, skipped", x, z); break;
        case npm::Event::kBack: LOG("nav_probe: navreload: tile %d_%d back (slot %d)", x, z, r.slot); break;
        case npm::Event::kNotBack:
            LOG("nav_probe: navreload: tile %d_%d not loaded again: the camera window left it (it loads from the new file when the camera comes near)",
                x, z);
            break;
    }
}

// RunAIThread2_Proxy -> CAiPathfinder2::DoWork(this, dt) (the only call): DoWork's first job is the tile selection (UpdateTileSelection,
// or world_size's Select through its redirect of DoWork's own call), so this runs at the selection's point on its thread.
using PFN_DoWork = void (*)(void* pathfinder, float dt);
PFN_DoWork g_orig_dowork = nullptr;
constexpr uintptr_t kCallDoWork = 0x1409f0c10, kDoWork = 0x140683460;
constexpr size_t kPathfinderStreamer = 0x20;  // CAiPathfinder2::m_Streamer (final PDB)

void DoWorkHook(void* pathfinder, float dt) {
    if (void* st = *reinterpret_cast<void* const*>(static_cast<uint8_t*>(pathfinder) + kPathfinderStreamer)) {
        const uintptr_t v = reinterpret_cast<uintptr_t>(st);
        if (g_streamer.load() != v && g_streamer.exchange(v) != v) LOG("nav_probe: CNavMeshStreamer at %p", st);
        if (g_pending.load()) ReloadStep(st);
    }
    g_orig_dowork(pathfinder, dt);
}
}  // namespace

std::string Reload(const std::vector<std::pair<int, int>>& tiles) {
    const uintptr_t st = g_streamer.load();
    if (!st) return "{\"ok\":false,\"error\":\"navmesh streamer not seen yet (the AI thread has not run since the DLL started)\"}";
    if (!g_orig_dowork) return "{\"ok\":false,\"error\":\"navreload is off: the AI thread hook is not installed (jc3mod.log)\"}";
    std::string out = "{\"ok\":true,\"tiles\":[";
    int n = 0;
    for (size_t k = 0; k < tiles.size(); ++k) {
        const int x = tiles[k].first, z = tiles[k].second;
        const int id = jc3mod::world_size_math::TileId(x, z, world_size::NavTilesPerSide());
        const int slot = id >= 0 ? FindSlot(st, id) : -1;
        const bool ok = slot >= 0;
        if (ok) {
            std::lock_guard<std::mutex> lock(g_q_mtx);
            npm::Push(&g_reload, id);
            g_pending.store(npm::Pending(g_reload));
            ++n;
        }
        char b[200];
        snprintf(b, sizeof b, "%s{\"x\":%d,\"z\":%d,\"slot\":%d,%s}", k ? "," : "", x, z, slot,
                 ok ? "\"queued\":true" : "\"queued\":false,\"why\":\"not loaded (the streamer holds the 3x3 tiles round the camera)\"");
        out += b;
    }
    if (n) LOG("nav_probe: navreload: %d tile(s) queued; the AI thread reloads them one at a time", n);
    return out + "],\"queued\":" + std::to_string(n) + ",\"sequential\":true}";
}

int Pending() {
    std::lock_guard<std::mutex> lock(g_q_mtx);
    return npm::Pending(g_reload);
}

namespace {
constexpr uintptr_t kRemoveOwnedFaces = 0x1416433c0, kRemoveOwnedFacesSize = 0xf22;  // hkaiNavMeshUtils::removeOwnedFaces (final PDB)

// Crash logger for the navreload crashes (2026-10-28: 0x1416434bf, the owned-face lookup; N1 2026-11-07: 0x1416435da, the edge write):
// at any access violation inside removeOwnedFaces r13 = the hkaiNavMeshInstance being cleaned. Logs it and the cutter's view, then lets the
// exception go on (the game still crashes and writes its dump).
void LogFault(const CONTEXT* c) {
    __try {
        const uintptr_t inst = c->R13;
        const uintptr_t st = g_streamer.load();
        const uintptr_t hw = st ? *reinterpret_cast<const uintptr_t*>(st + 0x10) : 0;
        const uintptr_t world = hw ? *reinterpret_cast<const uintptr_t*>(hw + 0x10) : 0;
        const uintptr_t cutter = world ? *reinterpret_cast<const uintptr_t*>(world + 0x28) : 0;
        LOG("nav_probe: FAULT in removeOwnedFaces+0x%llx (thread %lu): instance %p orig %d owned %d owned_ptr %p section %d rax %llx rdx %llx",
            static_cast<unsigned long long>(c->Rip - ExeAddress(kRemoveOwnedFaces)), GetCurrentThreadId(), reinterpret_cast<void*>(inst),
            *reinterpret_cast<const int*>(inst + 0x18), *reinterpret_cast<const int*>(inst + 0x118),
            reinterpret_cast<void*>(*reinterpret_cast<const uintptr_t*>(inst + 0x110)), *reinterpret_cast<const int*>(inst + 0x1d8),
            static_cast<unsigned long long>(c->Rax), static_cast<unsigned long long>(c->Rdx));
        if (cutter) {
            const uintptr_t coll = *reinterpret_cast<const uintptr_t*>(cutter + 0x38);
            const uintptr_t secs = *reinterpret_cast<const uintptr_t*>(coll + 0x20);
            for (int k = 0; k < 8; ++k) {
                const uintptr_t ci = *reinterpret_cast<const uintptr_t*>(secs + 0x30 * static_cast<uintptr_t>(k));
                const uintptr_t ent = *reinterpret_cast<const uintptr_t*>(cutter + 0x10) + 0x20 * static_cast<uintptr_t>(k);
                LOG("nav_probe: FAULT section %d: collection instance %p%s, owned %d owned_ptr %p, table orig %d size %d", k, reinterpret_cast<void*>(ci),
                    ci == inst ? " (= faulting)" : "", ci ? *reinterpret_cast<const int*>(ci + 0x118) : -1,
                    ci ? reinterpret_cast<void*>(*reinterpret_cast<const uintptr_t*>(ci + 0x110)) : nullptr, *reinterpret_cast<const int*>(ent),
                    *reinterpret_cast<const int*>(ent + 0x18));
            }
        }
        if (st) {
            const int count = *reinterpret_cast<const int*>(st + 0x660);
            for (int i = 0; i < count && i < 25; ++i) LogSlot("fault, slot", st + 0x20 + 0x40 * static_cast<uintptr_t>(i));
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        LOG("nav_probe: FAULT: state unreadable");
    }
}

LONG CALLBACK FaultHandler(EXCEPTION_POINTERS* ep) {
    const uintptr_t at = reinterpret_cast<uintptr_t>(ep->ExceptionRecord->ExceptionAddress) - ExeAddress(kRemoveOwnedFaces);
    if (ep->ExceptionRecord->ExceptionCode == EXCEPTION_ACCESS_VIOLATION && at < kRemoveOwnedFacesSize) LogFault(ep->ContextRecord);
    return EXCEPTION_CONTINUE_SEARCH;
}
}  // namespace

void SetTrace(bool on) {
    g_trace.store(on);
    LOG("nav_probe: trace %s", on ? "on" : "off");
}

void Install() {
    if (!RedirectCall(kCallCreateResource, kCreateResource, reinterpret_cast<void*>(&CreateResourceHook),
                      reinterpret_cast<void**>(&g_orig))) {
        LOG("nav_probe: not installed");
        return;
    }
    if (!RedirectCall(kCallUnload, kUnload, reinterpret_cast<void*>(&UnloadHook), reinterpret_cast<void**>(&g_orig_unload))) {
        LOG("nav_probe: unload hook not installed (trace of unloads off)");
    }
    g_unload.destroy_mesh = g_orig_unload ? &UnloadHook : reinterpret_cast<decltype(g_unload.destroy_mesh)>(ExeAddress(kUnload));
    g_unload.swap_tiles = reinterpret_cast<decltype(g_unload.swap_tiles)>(ExeAddress(wsites::kNavSwapTileVa));
    if (!RedirectCall(kCallDoWork, kDoWork, reinterpret_cast<void*>(&DoWorkHook), reinterpret_cast<void**>(&g_orig_dowork))) {
        LOG("nav_probe: AI thread hook not installed (navreload refuses)");
    }
    AddVectoredExceptionHandler(1, FaultHandler);
    LOG("nav_probe: installed");
}

}  // namespace jc3mod::features::nav_probe
