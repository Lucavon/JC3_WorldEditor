// Feature "world_reload": research prototype for docs/research/R4.md. Re-runs the loaders of data the game reads once at
// startup. A poller thread reads command lines from build\r4_reload\cmd.txt; the commands run on the thread that calls
// CheckLocationsToLoad (0x1404bc228, in the location update 0x1404bc110, game update thread), by redirecting that call.
//
// Commands (one per line):
//   locadd <file>      feed a small world.bin-format file to ReadLocationInfos (0x1404cb020), then GameLocationSystemReset
//   locinfo <substr>   log the SLocationInfo records whose title contains <substr>
//   horizon            invalidate both CShadowManager horizon slices, UpdateHorizon streams them again
//   ghf [x z]          re-read terrain/global_heightfield.rawc through the VFS into the live buffer; log heights
//   ghfq x z           log the global heightfield height at x z
//   roads              CRoadGraphManager::LoadGraphs again; roadinfo logs the graph pointers. The old graphs / routes / extra info are
//                      NOT released ([world_reload] roads_keep_old, default 1): CTrainRoute (+0x1d8 graph, +0x1e0 route), traffic and
//                      the rail switch manager keep raw pointers into them, and the release made a train spawned afterwards read freed
//                      memory (crash 2026-10-28, CTrainRoute::GetRoadGraphIterator). A few MB leak per reload.
//   roadinfo
//   veg                CLandscapeManager::ReloadVegetation
//   terrmat            CLandscapeManager::ReloadTerrainMaterials
// R4b additions:
//   vegx <mode>        vegetation reload; modes 1-3 and 5 after the render thread went idle (harness::FrameCount stalls), mode 4 at once
//                      (it only flags patches for the patch streamer: VegX): 1 ReloadVegetation,
//                      2 VegetationSystemReload only, 3 FUN_1403819c0(sys,0) (re-setup of object resources), 4 ReloadAllPatches,
//                      5 = 2 + VegetationSystemSetupStreamPatches + ReloadAllPatches.
//   vegx 4 X0 Z0 X1 Z1 [...]  F3 (build/reports/rl-r2a-dll.md §9): only the vegetation patches meeting the rects (world metres) are
//                      flagged, not the whole landscape (vegx_scope_math.h). After `lt restream` no vegx is needed at all: the
//                      engine flags and rebuilds the restreamed cells' vegetation itself (ProcessPatchDestroy's dependency cascade).
//   vegq               log the vegetation system pointer and key fields
//   locmove <sub> dx dy dz   add a delta to m_WorldPos + m_AABB of every info whose title contains <sub>, then GameLocationSystemReset
//   locpos <title> x y z     SL-B6: absolute: m_WorldPos = (x, y, z), m_AABB shifted by the same, for the infos whose title is <title>
//                            or ends in /<title>; then reset. Idempotent, so a live far drag and Sync's index plan never add up.
//                            `locpos status` answers ok (sync_plan's probe)
//   locbox <title> minx miny minz maxx maxy maxz load moving   LO: the whole row (box, centre, both distances), title as locpos; reset
//   locdist <sub> load moving  set m_LoadDistance / m_LoadDistanceMoving, then reset
//   locenable <sub> 0|1      clear / set m_Enabled (+0x9e bit 0x10), then reset
//   locloaded                log the titles of the loaded locations (ctx+0x1068)
// O6d (docs/research/O6_distant_lod.md §6), gated by [world_reload] lights=1 (default 0, D4):
//   lights             re-read global/all_lightobjects.light_infoc (distant light dots) after the render thread went idle
//   lights status      log the dot list state; fails while the gate is off (sync_plan asks this before planning `world lights`)
#include "features/world_reload.h"

#include <Windows.h>

#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include "code_patch.h"
#include "features/game_jobs.h"
#include "features/harness.h"
#include "features/light_reload_math.h"
#include "features/patch_system.h"
#include "features/vegx_scope_math.h"
#include "features/world_size.h"
#include "log.h"

namespace jc3mod::features::world_reload {
namespace {

constexpr uintptr_t kCallCheckLoad = 0x1404bc228;
constexpr uintptr_t kCheckLocationsToLoad = 0x1404b76f0;  // void(uint64 ctx+0x10f0)
constexpr uintptr_t kLocationSystem = 0x142f17130;        // SGameLocationSystemContext*
constexpr uintptr_t kReadLocationInfos = 0x1404cb020;     // void(SStreamerRequestPartInfo const&)
constexpr uintptr_t kLocationReset = 0x1404bc0e0;         // void()
constexpr uintptr_t kGraphicsEngine = 0x142e2b6f0;        // [ptr]+0x158 = CShadowManager*
constexpr uintptr_t kGlobalHeightfield = 0x142f156b0;     // CTerrainMapBase*: byte loaded, f32[512*512] at +4
constexpr uintptr_t kGhfSample = 0x14034bf90;             // float(char* map, float* xyz)
constexpr uintptr_t kVfsGet = 0x140060310;                // SVfs*()
constexpr uintptr_t kVfsFileSize = 0x14118b460;           // int(SVfs*, const char*, uint64*)
constexpr uintptr_t kVfsReadFile = 0x14118b390;           // int(SVfs*, const char*, uint64 off, void*, uint64 size, uint64* read)
constexpr uintptr_t kRoadGraphManager = 0x142f186c8;      // CRoadGraphManager*
constexpr uintptr_t kLoadGraphs = 0x140662760;            // thiscall void()
using jc3mod::patch_system::kLandscapeManager;           // CLandscapeManager* and its fields (patch_system_layout.h: one definition)
using jc3mod::patch_system::kLmStreamMapCount;
using jc3mod::patch_system::kLmStreamMaps;
using jc3mod::patch_system::kLmVegSystem;
constexpr uintptr_t kReloadVegetation = 0x140399b40;
constexpr uintptr_t kReloadTerrainMaterials = 0x140380900;
constexpr uintptr_t kVegetationSystemReload = 0x140399910;    // thiscall(CLandscapeManager*)
constexpr uintptr_t kVegReloadAllPatches = 0x140335480;       // void(SVegetationSystem*)
constexpr uintptr_t kVegReSetup = 0x1403819c0;                // void(SVegetationSystem*, byte)
constexpr uintptr_t kVegSetupStreamPatches = 0x140394a20;     // void(SVegetationSystem*, SStreamPatchMap**, uint)
// O6d: distant light dots (light_reload_math.h has the layout)
constexpr uintptr_t kLightManager = 0x142ed0e70;        // CLightManager* (CDynamicLightObject::HandleEvent passes it)
constexpr uintptr_t kCreateStaticLights = 0x1400dbf50;  // CLightManager::CreateStaticLightRepresentation, thiscall void()
constexpr uintptr_t kCallCreatePass = 0x1400dc14f;      // its `call CRenderEngine::CreateRenderPass` (0x71, true, 8)
constexpr uintptr_t kCreateRenderPass = 0x14019ed90;    // CRenderPass*(CRenderEngine*, int, bool, int)
constexpr uintptr_t kCallRegisterType = 0x1400dc19d;    // its `call CRenderBlockLights::RegisterType`
constexpr uintptr_t kRegisterLightsType = 0x14009f7c0;  // void(): new CRenderBlockTypeLights -> [kLightsBlockType]
constexpr uintptr_t kLightsBlockType = 0x142ed7578;
constexpr uintptr_t kLightMapClear = 0x1400d70d0;       // std::_Tree<u64, SLightInfo>::clear, thiscall
constexpr uintptr_t kEngineFree = 0x140002380;          // void(void*), null-safe; pairs with the 0x140002360 alloc
constexpr const char* kLightList = "global/all_lightobjects.light_infoc";

using PFN_CheckLoad = void (*)(uint64_t);
PFN_CheckLoad g_origCheck = nullptr;

struct Cmd {
    std::string line;
    std::vector<uint8_t> data;  // locadd: file contents (kept alive forever: the engine may keep pointers into it)
};
std::mutex g_mutex;
std::vector<Cmd> g_queue;
std::wstring g_dir;      // game root + workspace/build/r4_reload/
std::wstring g_ini;
bool g_loggedThread = false;

// Log + (while a link command runs) collect the line for the command's reply. Game thread only.
bool g_capturing = false;
std::vector<std::string> g_captured;
std::string g_fail;  // a known command that could not do its work says why here (the link reply is then ok:false + error)

void Say(const char* fmt, ...) {
    char b[600];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    LOG("%s", b);
    if (g_capturing && g_captured.size() < 60) {
        const char* p = b;
        if (strncmp(p, "world_reload: ", 14) == 0) p += 14;
        g_captured.push_back(p);
    }
}

template <class T>
T Fn(uintptr_t va) {
    return reinterpret_cast<T>(ExeAddress(va));
}

uint8_t* Deref(uintptr_t va) { return *reinterpret_cast<uint8_t**>(ExeAddress(va)); }

void LocAdd(const Cmd& c) {
    uint8_t* ctx = Deref(kLocationSystem);
    if (!ctx || c.data.empty()) {
        Say("world_reload: locadd: no location system or empty file");
        return;
    }
    auto before = (*reinterpret_cast<uint8_t***>(ctx + 0x10) - *reinterpret_cast<uint8_t***>(ctx + 0x08));
    // SStreamerRequestPartInfo fields ReadLocationInfos reads: +0 data, +8 size, +0x18 result int*, +0x40 context.
    static int result;
    uint8_t req[0x80] = {};
    // The engine may keep pointers into the buffer: leak a copy.
    auto* keep = new std::vector<uint8_t>(c.data);
    *reinterpret_cast<const void**>(req + 0x00) = keep->data();
    *reinterpret_cast<uint32_t*>(req + 0x08) = static_cast<uint32_t>(c.data.size());
    *reinterpret_cast<int**>(req + 0x18) = &result;
    *reinterpret_cast<void**>(req + 0x40) = ctx;
    Fn<void (*)(void*)>(kReadLocationInfos)(req);
    Fn<void (*)()>(kLocationReset)();
    auto after = (*reinterpret_cast<uint8_t***>(ctx + 0x10) - *reinterpret_cast<uint8_t***>(ctx + 0x08));
    Say("world_reload: locadd: %zu bytes, infos %lld -> %lld, result %d", c.data.size(), static_cast<long long>(before),
        static_cast<long long>(after), result);
}

void LocInfo(const std::string& sub) {
    uint8_t* ctx = Deref(kLocationSystem);
    if (!ctx) return;
    auto b = *reinterpret_cast<uint8_t***>(ctx + 0x08);
    auto e = *reinterpret_cast<uint8_t***>(ctx + 0x10);
    int n = 0;
    for (auto it = b; it != e; ++it) {
        uint8_t* info = *it;
        const char* title = *reinterpret_cast<const char**>(info + 0x20);
        if (!title || !strstr(title, sub.c_str())) continue;
        ++n;
        const float* wp = reinterpret_cast<const float*>(info + 0x58);
        const float* bb = reinterpret_cast<const float*>(info + 0x64);
        Say("world_reload: info %p %s type %02x flags %02x %02x loc %p pos (%.1f %.1f %.1f) aabb (%.1f %.1f %.1f)-(%.1f %.1f %.1f) "
            "near %.0f far %.0f", info, title, info[0x9d], info[0x9e], info[0x9f], *reinterpret_cast<void**>(info + 0x18), wp[0],
            wp[1], wp[2], bb[0], bb[1], bb[2], bb[3], bb[4], bb[5], *reinterpret_cast<float*>(info + 0x7c),
            *reinterpret_cast<float*>(info + 0x80));
    }
    Say("world_reload: locinfo '%s': %d match(es) of %lld", sub.c_str(), n, static_cast<long long>(e - b));
}

uint8_t* ShadowManager() {
    uint8_t* eng = Deref(kGraphicsEngine);
    return eng ? *reinterpret_cast<uint8_t**>(eng + 0x158) : nullptr;
}

void Horizon() {
    uint8_t* cm = ShadowManager();
    if (!cm) return;
    int* a = reinterpret_cast<int*>(cm + 0x61a8);
    int* b = reinterpret_cast<int*>(cm + 0x61b8);
    int busy = *reinterpret_cast<int*>(cm + 0x61c0);
    Say("world_reload: horizon: slices %d %d, request pending %d -> invalidating", *a, *b, busy);
    if (busy) {
        Say("world_reload: horizon: a load is in flight, try again");
        return;
    }
    *a = -1;
    *b = -1;
}

float GhfAt(float x, float z) {
    uint8_t* m = Deref(kGlobalHeightfield);
    if (!m) return -9999.0f;
    float p[3] = {x, 0.0f, z};
    return Fn<float (*)(uint8_t*, float*)>(kGhfSample)(m, p);
}

void Ghf(float x, float z, bool reload) {
    uint8_t* m = Deref(kGlobalHeightfield);
    if (!m) {
        Say("world_reload: ghf: no heightfield object");
        return;
    }
    const float before = GhfAt(x, z);
    if (reload) {
        const char* path = "terrain/global_heightfield.rawc";
        void* vfs = Fn<void* (*)()>(kVfsGet)();
        uint64_t size = 0;
        int err = Fn<int (*)(void*, const char*, uint64_t*)>(kVfsFileSize)(vfs, path, &size);
        if (err != 0 || size != 0x100000) {
            Say("world_reload: ghf: VfsFileSize err %d size %llu (want 1048576)", err, static_cast<unsigned long long>(size));
            return;
        }
        std::vector<uint8_t> buf(size);
        uint64_t got = 0;
        err = Fn<int (*)(void*, const char*, uint64_t, void*, uint64_t, uint64_t*)>(kVfsReadFile)(vfs, path, 0, buf.data(),
                                                                                                   size, &got);
        if (err != 0 || got != size) {
            Say("world_reload: ghf: VfsReadFile err %d read %llu", err, static_cast<unsigned long long>(got));
            return;
        }
        memcpy(m + 4, buf.data(), size);
    }
    Say("world_reload: ghf (%.0f, %.0f): %.3f -> %.3f (%s)", x, z, before, GhfAt(x, z), reload ? "reloaded" : "query");
}

void RoadInfo() {
    uint8_t* mgr = Deref(kRoadGraphManager);
    if (!mgr) return;
    auto b = *reinterpret_cast<uint8_t***>(mgr);
    auto e = *reinterpret_cast<uint8_t***>(mgr + 8);
    Say("world_reload: roadinfo: manager %p, pending/result +0x38 = %d, %lld graphs", mgr, *reinterpret_cast<int*>(mgr + 0x38),
        static_cast<long long>(e - b));
    for (auto it = b; it != e; ++it) {
        uint8_t* g = *it;
        if (!g) continue;
        // ADF instance pointer: +8 = type hash; the RoadGraph arrays are the first members (count fields follow the pointers).
        const uint64_t* q = reinterpret_cast<const uint64_t*>(g);
        Say("world_reload:   graph %p type %08x: %016llx %016llx %016llx %016llx %016llx", g, *reinterpret_cast<uint32_t*>(g + 8),
            static_cast<unsigned long long>(q[0]), static_cast<unsigned long long>(q[1]),
            static_cast<unsigned long long>(q[2]), static_cast<unsigned long long>(q[3]),
            static_cast<unsigned long long>(q[4]));
    }
}

// CRoadGraphManager::CreateResource releases the instance it replaces (AdfContextReleaseInstance 0x141dfba90) at three call sites:
// graph (0x14065a338), routes.routec (0x14065a4a3), road extra info (0x14065a4fb). Redirected so a reload can keep the old one alive.
constexpr uintptr_t kReleaseInstance = 0x141dfba90;
constexpr uintptr_t kReleaseSites[3] = {0x14065a338, 0x14065a4a3, 0x14065a4fb};
using PFN_Release = void (*)(void* ctx, void* instance);
PFN_Release g_origRelease = nullptr;
int g_kept = 0;
int g_releaseHooks = 0;
bool KeepOld() { return GetPrivateProfileIntW(L"world_reload", L"roads_keep_old", 1, g_ini.c_str()) != 0; }

void ReleaseHook(void* ctx, void* instance) {
    if (KeepOld()) {
        Say("world_reload: roads: kept the replaced instance %p alive (%d so far; [world_reload] roads_keep_old=1)", instance, ++g_kept);
        return;
    }
    g_origRelease(ctx, instance);
}

void Roads() {
    uint8_t* mgr = Deref(kRoadGraphManager);
    if (!mgr) return;
    RoadInfo();
    if (*reinterpret_cast<int*>(mgr + 0x38) != 0) {
        Say("world_reload: roads: a load is pending, not calling LoadGraphs");
        return;
    }
    Fn<void (*)(void*)>(kLoadGraphs)(mgr);
    Say("world_reload: roads: LoadGraphs called (graphs arrive asynchronously; run roadinfo later)");
}


// --- R4b: change / remove location index entries -----------------------------------------------------------------------
template <class F>
int ForInfos(const std::string& sub, F f) {
    uint8_t* ctx = Deref(kLocationSystem);
    if (!ctx) return 0;
    auto b = *reinterpret_cast<uint8_t***>(ctx + 0x08);
    auto e = *reinterpret_cast<uint8_t***>(ctx + 0x10);
    int n = 0;
    for (auto it = b; it != e; ++it) {
        uint8_t* info = *it;
        const char* title = *reinterpret_cast<const char**>(info + 0x20);
        if (!title || !strstr(title, sub.c_str())) continue;
        f(info);
        ++n;
    }
    return n;
}

void LocMove(const std::string& sub, float dx, float dy, float dz) {
    int n = ForInfos(sub, [&](uint8_t* info) {
        float* wp = reinterpret_cast<float*>(info + 0x58);
        float* bb = reinterpret_cast<float*>(info + 0x64);
        wp[0] += dx; wp[1] += dy; wp[2] += dz;
        bb[0] += dx; bb[1] += dy; bb[2] += dz;
        bb[3] += dx; bb[4] += dy; bb[5] += dz;
    });
    Fn<void (*)()>(kLocationReset)();
    Say("world_reload: locmove '%s' by (%.1f %.1f %.1f): %d info(s) changed, GameLocationSystemReset called", sub.c_str(), dx, dy,
        dz, n);
}

// The infos whose title is `title` or ends in /<title> (locpos, locbox): f(info) each; -1 = no location system.
template <class F>
int ForTitle(const std::string& title, F f) {
    uint8_t* ctx = Deref(kLocationSystem);
    if (!ctx) return -1;
    auto b = *reinterpret_cast<uint8_t***>(ctx + 0x08);
    auto e = *reinterpret_cast<uint8_t***>(ctx + 0x10);
    int n = 0;
    for (auto it = b; it != e; ++it) {
        uint8_t* info = *it;
        const char* t = *reinterpret_cast<const char**>(info + 0x20);
        if (!t) continue;
        const size_t lt = strlen(t), ls = title.size();
        if (!(lt == ls && title == t) && !(lt > ls && t[lt - ls - 1] == '/' && title == t + (lt - ls))) continue;
        f(info);
        ++n;
    }
    return n;
}

void LocPos(const std::string& title, float x, float y, float z) {
    const int n = ForTitle(title, [&](uint8_t* info) {
        float* wp = reinterpret_cast<float*>(info + 0x58);
        float* bb = reinterpret_cast<float*>(info + 0x64);
        const float d[3] = {x - wp[0], y - wp[1], z - wp[2]};
        for (int k = 0; k < 3; ++k) wp[k] += d[k], bb[k] += d[k], bb[3 + k] += d[k];
    });
    if (n < 0) return void(g_fail = "no location system");
    if (!n) return void(g_fail = "no index row titled " + title);
    Fn<void (*)()>(kLocationReset)();
    Say("world_reload: locpos '%s' at (%.1f %.1f %.1f): %d info(s) set, GameLocationSystemReset called", title.c_str(), x, y, z, n);
}

// LO: a whole index row as the next build writes it (tools/editor/live_ee.py --where: objects_place.world_entry over the location's
// objects incl. the ones placed live): m_AABB = box, m_WorldPos = its centre, m_LoadDistance / m_LoadDistanceMoving; then reset (the
// strip grid is rebuilt from the boxes). A location then streams where its live objects are, before the build.
void LocBox(const std::string& title, const float lo[3], const float hi[3], float load, float moving) {
    const int n = ForTitle(title, [&](uint8_t* info) {
        float* wp = reinterpret_cast<float*>(info + 0x58);
        float* bb = reinterpret_cast<float*>(info + 0x64);
        for (int k = 0; k < 3; ++k) bb[k] = lo[k], bb[3 + k] = hi[k], wp[k] = 0.5f * (lo[k] + hi[k]);
        *reinterpret_cast<float*>(info + 0x7c) = load;
        *reinterpret_cast<float*>(info + 0x80) = moving;
    });
    if (n < 0) return void(g_fail = "no location system");
    if (!n) return void(g_fail = "no index row titled " + title);
    Fn<void (*)()>(kLocationReset)();
    Say("world_reload: locbox '%s' (%.1f %.1f %.1f)-(%.1f %.1f %.1f) load %.0f moving %.0f: %d info(s), reset called", title.c_str(), lo[0],
        lo[1], lo[2], hi[0], hi[1], hi[2], load, moving, n);
}

void LocDist(const std::string& sub, float load, float moving) {
    int n = ForInfos(sub, [&](uint8_t* info) {
        *reinterpret_cast<float*>(info + 0x7c) = load;
        *reinterpret_cast<float*>(info + 0x80) = moving;
    });
    Fn<void (*)()>(kLocationReset)();
    Say("world_reload: locdist '%s' load %.0f moving %.0f: %d info(s), reset called", sub.c_str(), load, moving, n);
}

void LocEnable(const std::string& sub, bool on) {
    int n = ForInfos(sub, [&](uint8_t* info) {
        if (on) info[0x9e] |= 0x10; else info[0x9e] &= static_cast<uint8_t>(~0x10);
    });
    Fn<void (*)()>(kLocationReset)();
    Say("world_reload: locenable '%s' %d: %d info(s), reset called", sub.c_str(), on ? 1 : 0, n);
}

void LocLoaded() {
    uint8_t* ctx = Deref(kLocationSystem);
    if (!ctx) return;
    auto b = *reinterpret_cast<uint8_t***>(ctx + 0x1068);
    auto e = *reinterpret_cast<uint8_t***>(ctx + 0x1070);
    Say("world_reload: loaded locations: %lld", static_cast<long long>(e - b));
    for (auto it = b; it != e; ++it) {
        const char* t = *reinterpret_cast<const char**>(*it + 0x20);
        Say("world_reload:   loaded %p %s flags %02x %02x loc %p", *it, t ? t : "?", (*it)[0x9e], (*it)[0x9f],
            *reinterpret_cast<void**>(*it + 0x18));
    }
}

// --- R4b: vegetation ---------------------------------------------------------------------------------------------------
uint8_t* VegSystem() {
    uint8_t* lm = Deref(kLandscapeManager);
    return lm ? *reinterpret_cast<uint8_t**>(lm + kLmVegSystem) : nullptr;
}

void VegQuery() {
    uint8_t* lm = Deref(kLandscapeManager);
    uint8_t* sys = VegSystem();
    Say("world_reload: vegq: CLandscapeManager %p, veg system %p, world %p, device(+0x121a68) %p, +0x121a70 %d, +0x1218a4 %d, "
        "RB type [0x142ef5268]+0x250 = %p", lm, sys, sys ? *reinterpret_cast<void**>(sys) : nullptr,
        sys ? *reinterpret_cast<void**>(sys + 0x121a68) : nullptr, sys ? *reinterpret_cast<int*>(sys + 0x121a70) : -1,
        sys ? sys[0x1218a4] : -1, *reinterpret_cast<void**>(Deref(0x142ef5268) + 0x250));
}

// The game thread is parked here, so no new frame is built: wait until the render thread has drained what it has and the
// swap-chain Present counter stops moving.
bool WaitRenderIdle() {
    const ULONGLONG t0 = GetTickCount64();
    unsigned long long last = features::harness::FrameCount();
    int still = 0;
    while (GetTickCount64() - t0 < 4000) {
        Sleep(100);
        const unsigned long long now = features::harness::FrameCount();
        still = (now == last) ? still + 1 : 0;
        last = now;
        if (still >= 3) {
            Say("world_reload: render idle after %llu ms (frame counter %llu)", GetTickCount64() - t0, now);
            return true;
        }
    }
    Say("world_reload: render thread never went idle in 4 s (frame counter still moving: %llu)", last);
    return false;
}

// vegx 4 = VegetationSystemReloadAllPatches: PatchSystemFlagPatchesForDelete (0x1410d3e10) on every vegetation patch map, which only appends
// {map, x, z} of each loaded patch to its patch system's flagged-for-delete list (patch_system::kFlaggedBegin): the list that F9 (PatchSystemReloadAllPatches)
// and `lt restream` fill for terrain patches, with no wait. PatchSystemUpdate (0x1410d4170, game thread, from
// CLandscapeManager::UpdatePatchSystem) consumes it after waiting for its own fragment of the previous frame, and the patch streamer evicts
// and loads those patches again like any patch that left its range. The render thread reads none of that, so mode 4 runs at once (R2a,
// build/reports/rl-r2a-dll.md §3: its render-idle wait parked the game thread ~300 ms after every live edit). Modes 1, 2, 3 and 5 destroy
// and create the SVegetationSystem or its per-object GPU resources, which the render thread reads every frame (VegetationSystemSetQueries
// in the vegetation pass setup, R4b): they keep the wait.
bool VegXParks(int mode) { return mode != 4; }

// The engine's flag-list entry (SPatchPosition, patch_system::kPatchPositionSize).
struct PatchPosition {
    const uint8_t* map;
    int x, z;
};
static_assert(sizeof(PatchPosition) == jc3mod::patch_system::kPatchPositionSize, "SPatchPosition");

// F3 (rl-r2a-dll.md §9): with rects, keep only the entries VegetationSystemReloadAllPatches just appended (from `before` on) whose patch
// meets a rect; the vector only shrinks (its end moves back, the capacity stays the engine's). Game thread, like every writer of the list.
size_t KeepVegInRects(uint8_t* ps, size_t before, const std::vector<jc3mod::vegx_scope_math::Rect>& rects) {
    namespace ps_ = jc3mod::patch_system;
    auto* begin = *reinterpret_cast<PatchPosition**>(ps + ps_::kFlaggedBegin);
    auto** end = reinterpret_cast<PatchPosition**>(ps + ps_::kFlaggedEnd);
    const auto sq = world_size::WorldSquare();
    PatchPosition* first = begin + before;
    *end = jc3mod::vegx_scope_math::KeepMeeting(first, *end, rects, sq.origin_x, sq.origin_z, [](const uint8_t* map) {
        return map ? static_cast<int>(*reinterpret_cast<const uint32_t*>(map + ps_::kMapLod)) : -1;
    });
    return static_cast<size_t>(*end - first);
}

void VegX(const char* arg) {
    jc3mod::vegx_scope_math::Args va;
    std::string err;
    if (!jc3mod::vegx_scope_math::Parse(arg ? arg : "", &va, &err)) return void(g_fail = err);
    const int mode = va.mode;
    uint8_t* lm = Deref(kLandscapeManager);
    if (!lm) return;
    VegQuery();
    if (!VegXParks(mode)) {
        uint8_t* sys = VegSystem();
        if (!sys) return void(g_fail = "no vegetation system");
        // (every vegetation patch map lives in the landscape's one patch system: its flag list is the one to count)
        uint8_t* ps = jc3mod::patch_system::PatchSystem();
        if (!ps) return void(g_fail = "no patch system");
        const size_t before = jc3mod::patch_system::FlaggedCount(ps);
        LARGE_INTEGER f, a, b;
        QueryPerformanceFrequency(&f);
        QueryPerformanceCounter(&a);
        Fn<void (*)(void*)>(kVegReloadAllPatches)(sys);
        const size_t all = jc3mod::patch_system::FlaggedCount(ps) - before;
        const size_t kept = va.rects.empty() ? all : KeepVegInRects(ps, before, va.rects);
        QueryPerformanceCounter(&b);
        const double ms = 1000.0 * static_cast<double>(b.QuadPart - a.QuadPart) / static_cast<double>(f.QuadPart);
        if (va.rects.empty())
            Say("world_reload: vegx mode 4: %zu vegetation patch(es) flagged for reload in %.3f ms (no wait: the patch streamer reloads them)",
                all, ms);
        else
            Say("world_reload: vegx mode 4: %zu of %zu loaded vegetation patch(es) flagged for reload (%zu rect(s)) in %.3f ms (no wait: "
                "the patch streamer reloads them)", kept, all, va.rects.size(), ms);
        return;
    }
    const bool idle = WaitRenderIdle();
    Say("world_reload: vegx mode %d (render idle: %d)", mode, idle ? 1 : 0);
    if (mode == 1) {
        Fn<void (*)(void*)>(kReloadVegetation)(lm);
    } else if (mode == 2 || mode == 5) {
        Fn<void (*)(void*)>(kVegetationSystemReload)(lm);
        if (mode == 5) {
            Fn<void (*)(void*, void*, unsigned)>(kVegSetupStreamPatches)(*reinterpret_cast<void**>(lm + kLmVegSystem), lm + kLmStreamMaps,
                                                                         static_cast<unsigned>(kLmStreamMapCount));
            Fn<void (*)(void*)>(kVegReloadAllPatches)(*reinterpret_cast<void**>(lm + kLmVegSystem));
        }
    } else if (mode == 3) {
        Fn<void (*)(void*, uint8_t)>(kVegReSetup)(VegSystem(), 0);
    }
    VegQuery();
}

// R4b: terrain materials / water texture, run while the render thread is idle (same trick as vegx).
void TerrX() {
    WaitRenderIdle();
    Say("world_reload: terrx: ReloadTerrainMaterials");
    Fn<void (*)(void*)>(kReloadTerrainMaterials)(Deref(kLandscapeManager));
    Say("world_reload: terrx: done");
}

// CWaterPatchManager::Init loads each water texture with FUN_1419694f0(*([0x142ed0e18]+0x18d8), manager+slot, path, 1).
void WaterX(const char* path, size_t slot) {
    uint8_t* eng = Deref(0x142ed0e18);
    uint8_t* wpm = Deref(0x142f15638);
    if (!eng || !wpm) return;
    WaitRenderIdle();
    void* before = *reinterpret_cast<void**>(wpm + slot);
    Fn<void (*)(void*, void*, const char*, int)>(0x1419694f0)(*reinterpret_cast<void**>(eng + 0x18d8), wpm + slot, path, 1);
    Say("world_reload: waterx: %s into slot +0x%zx: %p -> %p", path, slot, before, *reinterpret_cast<void**>(wpm + slot));
}

// --- O6d: distant light dots (docs/research/O6_distant_lod.md §6) ------------------------------------------------------
// CreateStaticLightRepresentation runs once at engine start. Run again it would make a second render pass and a second block
// type, so while `g_reloadingLights` is set its two call sites hand back the existing ones. The hooks are put in at the first
// `lights` command (the loader is not running then: it is only called from CGraphicsEngine::PostInitializeSystem).
namespace lr = light_reload;
using PFN_CreatePass = void* (*)(void*, int, bool, int);
using PFN_RegisterType = void (*)();
PFN_CreatePass g_origCreatePass = nullptr;
PFN_RegisterType g_origRegisterType = nullptr;
bool g_lightHooks = false;
bool g_reloadingLights = false;

void* CreatePassHook(void* engine, int id, bool add, int n) {
    if (g_reloadingLights) {
        if (void* pass = *reinterpret_cast<void**>(Deref(kLightManager) + lr::kPass)) return pass;
    }
    return g_origCreatePass(engine, id, add, n);
}

void RegisterTypeHook() {
    if (g_reloadingLights && Deref(kLightsBlockType)) return;
    g_origRegisterType();
}

bool LightGate() { return GetPrivateProfileIntW(L"world_reload", L"lights", 0, g_ini.c_str()) != 0; }

bool LightHooks() {
    if (g_lightHooks) return true;
    if (!g_origCreatePass && !RedirectCall(kCallCreatePass, kCreateRenderPass, reinterpret_cast<void*>(&CreatePassHook),
                                           reinterpret_cast<void**>(&g_origCreatePass)))
        return false;
    if (!RedirectCall(kCallRegisterType, kRegisterLightsType, reinterpret_cast<void*>(&RegisterTypeHook),
                      reinterpret_cast<void**>(&g_origRegisterType)))
        return false;
    return g_lightHooks = true;
}

uint64_t LightCount(uint8_t* lm) { return *reinterpret_cast<uint64_t*>(lm + lr::kMapSize); }

void LightStatus(uint8_t* lm) {
    int blocks = 0, cells = 0;
    for (int c = 0; c < lr::kCells; ++c) {
        if (*reinterpret_cast<void**>(lm + lr::kBlocks + 8 * c)) ++blocks;
        if (*reinterpret_cast<uint32_t*>(lm + lr::kCounts + 4 * c)) ++cells;
    }
    Say("world_reload: lights: %llu dots in %d cells, %d blocks, pass %p, block type %p, gate lights=%d, hooks %d",
        static_cast<unsigned long long>(LightCount(lm)), cells, blocks, *reinterpret_cast<void**>(lm + lr::kPass),
        Deref(kLightsBlockType), LightGate() ? 1 : 0, g_lightHooks ? 1 : 0);
}

// Reads the list's ADF header and instance entry through the VFS (the loader's own path, so dropzone wins as in the game).
bool LightListOk(std::string* why) {
    void* vfs = Fn<void* (*)()>(kVfsGet)();
    uint64_t size = 0;
    const int err = Fn<int (*)(void*, const char*, uint64_t*)>(kVfsFileSize)(vfs, kLightList, &size);
    if (err != 0 || size == 0) return *why = "VfsFileSize error " + std::to_string(err), false;
    auto read = [&](uint64_t off, uint8_t* to, uint64_t n) {
        uint64_t got = 0;
        return Fn<int (*)(void*, const char*, uint64_t, void*, uint64_t, uint64_t*)>(kVfsReadFile)(vfs, kLightList, off, to, n,
                                                                                                    &got) == 0 && got == n;
    };
    uint8_t head[lr::kHeadBytes], entry[lr::kInstanceBytes];
    const char* bad = nullptr;
    if (!read(0, head, sizeof head)) return *why = "cannot read the header", false;
    const uint32_t table = lr::CheckHead(head, size, &bad);
    if (!table) return *why = bad, false;
    if (!read(table, entry, sizeof entry)) return *why = "cannot read the instance table", false;
    if (!lr::CheckInstance(entry, size, &bad)) return *why = bad, false;
    Say("world_reload: lights: %s is %llu bytes, AllLights", kLightList, static_cast<unsigned long long>(size));
    return true;
}

void Lights(const std::string& arg) {
    g_reloadingLights = false;
    uint8_t* lm = Deref(kLightManager);
    if (!lm) return void(g_fail = "no light manager");
    if (arg == "status") {
        LightStatus(lm);
        if (!LightGate()) g_fail = "world lights is off: set [world_reload] lights=1 in jc3mod.ini";
        return;
    }
    if (!arg.empty()) return void(g_fail = "usage: world lights | world lights status");
    if (!LightGate()) return void(g_fail = "world lights is off: set [world_reload] lights=1 in jc3mod.ini");
    if (!*reinterpret_cast<void**>(lm + lr::kPass)) return void(g_fail = "the game made no dot pass at start (empty list): restart");
    if (!LightHooks()) return void(g_fail = "cannot hook the loader's call sites (see jc3mod.log)");
    std::string why;
    if (!LightListOk(&why)) return void(g_fail = "light list not usable, nothing changed: " + why);
    LightStatus(lm);
    // the game thread is parked here; the render thread only reads the blocks' vertex buffers and draw counts
    if (!WaitRenderIdle()) return void(g_fail = "render thread did not go idle, nothing changed");
    const uint64_t before = LightCount(lm);
    Fn<void (*)(void*)>(kLightMapClear)(lm + lr::kMap);
    const lr::BlockReset r = lr::ResetBlocks(lm, [](void* p) { Fn<void (*)(void*)>(kEngineFree)(p); });
    g_reloadingLights = true;
    Fn<void (*)(void*)>(kCreateStaticLights)(lm);
    g_reloadingLights = false;
    const uint64_t after = LightCount(lm);
    Say("world_reload: lights: reloaded, %llu -> %llu dots (%d blocks reset, %d arrays freed)", static_cast<unsigned long long>(before),
        static_cast<unsigned long long>(after), r.blocks, r.arrays);
    LightStatus(lm);
    if (after == 0) g_fail = "the list loaded no dots (all dots gone until a good list is reloaded or the game restarts)";
}

// False for a command we don't know.
bool Run(const Cmd& c) {
    bool known = true;
    char op[32] = {};
    char arg[400] = {};
    sscanf_s(c.line.c_str(), "%31s %399[^\n]", op, static_cast<unsigned>(sizeof op), arg, static_cast<unsigned>(sizeof arg));
    float x = -10116.0f, z = 1892.0f;
    g_fail.clear();
    if (!strcmp(op, "locadd")) LocAdd(c);
    else if (!strcmp(op, "lights")) Lights(arg);
    else if (!strcmp(op, "locinfo")) LocInfo(arg);
    else if (!strcmp(op, "locreset")) {
        // Re-sorts the infos, rebuilds the strip grid and rewinds the global load cursor (ctx+0x1190), so a global
        // location that location_reload unloaded is loaded again.
        Fn<void (*)()>(kLocationReset)();
        Say("world_reload: locreset: GameLocationSystemReset called");
    }
    else if (!strcmp(op, "horizon")) Horizon();
    else if (!strcmp(op, "terrx")) TerrX();
    else if (!strcmp(op, "waterx")) WaterX("textures/water/water_mod.ddsc", 0x1b8);
    else if (!strcmp(op, "vegq")) VegQuery();
    else if (!strcmp(op, "vegx")) VegX(arg);
    else if (!strcmp(op, "locloaded")) LocLoaded();
    else if (!strcmp(op, "locmove")) {
        char sub[200] = {};
        float dx = 0, dy = 0, dz = 0;
        sscanf_s(arg, "%199s %f %f %f", sub, static_cast<unsigned>(sizeof sub), &dx, &dy, &dz);
        LocMove(sub, dx, dy, dz);
    } else if (!strcmp(op, "locpos")) {
        char t[300] = {};
        float px = 0, py = 0, pz = 0;
        if (!strcmp(arg, "status")) {
            Say("world_reload: locpos available");
        } else if (sscanf_s(arg, "%299s %f %f %f", t, static_cast<unsigned>(sizeof t), &px, &py, &pz) != 4) {
            g_fail = "usage: world locpos <title> x y z | world locpos status";
        } else {
            LocPos(t, px, py, pz);
        }
    } else if (!strcmp(op, "locbox")) {
        char t[300] = {};
        float lo[3] = {}, hi[3] = {}, a = 0, b = 0;
        if (sscanf_s(arg, "%299s %f %f %f %f %f %f %f %f", t, static_cast<unsigned>(sizeof t), &lo[0], &lo[1], &lo[2], &hi[0], &hi[1],
                     &hi[2], &a, &b) != 9 || !(a > 0) || b < a)
            g_fail = "usage: world locbox <title> minx miny minz maxx maxy maxz load moving (load > 0, moving >= load)";
        else
            LocBox(t, lo, hi, a, b);
    } else if (!strcmp(op, "locdist")) {
        char sub[200] = {};
        float a = 0, b = 0;
        sscanf_s(arg, "%199s %f %f", sub, static_cast<unsigned>(sizeof sub), &a, &b);
        LocDist(sub, a, b);
    } else if (!strcmp(op, "locenable")) {
        char sub[200] = {};
        int on = 1;
        sscanf_s(arg, "%199s %d", sub, static_cast<unsigned>(sizeof sub), &on);
        LocEnable(sub, on != 0);
    }
    else if (!strcmp(op, "ghf") || !strcmp(op, "ghfq")) {
        sscanf_s(arg, "%f %f", &x, &z);
        Ghf(x, z, op[3] == 0);
    } else if (!strcmp(op, "roads")) {
        if (!strcmp(arg, "status")) {  // sync_plan asks this before it plans `world roads` (a DLL without it keeps the old behaviour: restart)
            if (RoadGraphKeepsOld(&g_fail)) Say("world_reload: roads: old graphs are kept alive on reload");
        } else Roads();
    }
    else if (!strcmp(op, "roadinfo")) RoadInfo();
    else if (!strcmp(op, "veg")) {
        Say("world_reload: veg: ReloadVegetation");
        Fn<void (*)(void*)>(kReloadVegetation)(Deref(kLandscapeManager));
    } else if (!strcmp(op, "terrmat")) {
        Say("world_reload: terrmat: ReloadTerrainMaterials");
        Fn<void (*)(void*)>(kReloadTerrainMaterials)(Deref(kLandscapeManager));
    } else {
        Say("world_reload: unknown command '%s'", c.line.c_str());
        known = false;
    }
    if (!g_fail.empty()) Say("world_reload: %s failed: %s", op, g_fail.c_str());
    return known;
}

bool SafeRun(const Cmd& c, bool* crashed) {
    __try {
        return Run(c);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        Say("world_reload: EXCEPTION %08lx", GetExceptionCode());
        *crashed = true;
        return false;
    }
}

void CheckLoadHook(uint64_t arg) {
    std::vector<Cmd> todo;
    {
        std::lock_guard<std::mutex> lock(g_mutex);
        todo.swap(g_queue);
    }
    for (const Cmd& c : todo) {
        if (!g_loggedThread) {
            g_loggedThread = true;
            Say("world_reload: commands run on thread %lu", GetCurrentThreadId());
        }
        Say("world_reload: > %s", c.line.c_str());
        bool crashed = false;
        SafeRun(c, &crashed);
    }
    game_jobs::Drain(game_jobs::kLocationLoad);  // `world <cmd>` over the link
    g_origCheck(arg);
}

DWORD WINAPI PollThread(void*) {
    const std::wstring cmd = g_dir + L"cmd.txt";
    for (;;) {
        Sleep(200);
        if (!GetPrivateProfileIntW(L"world_reload", L"enabled", 0, g_ini.c_str())) continue;
        FILE* f = nullptr;
        if (_wfopen_s(&f, cmd.c_str(), L"rb") != 0 || !f) continue;
        std::string text;
        char buf[1024];
        size_t n;
        while ((n = fread(buf, 1, sizeof buf, f)) > 0) text.append(buf, n);
        fclose(f);
        DeleteFileW(cmd.c_str());
        size_t pos = 0;
        while (pos < text.size()) {
            size_t end = text.find('\n', pos);
            if (end == std::string::npos) end = text.size();
            std::string line = text.substr(pos, end - pos);
            pos = end + 1;
            while (!line.empty() && (line.back() == '\r' || line.back() == ' ')) line.pop_back();
            if (line.empty() || line[0] == '#') continue;
            Cmd c;
            c.line = line;
            if (line.rfind("locadd ", 0) == 0) {
                std::string path = line.substr(7);
                FILE* d = nullptr;
                if (fopen_s(&d, path.c_str(), "rb") == 0 && d) {
                    fseek(d, 0, SEEK_END);
                    long sz = ftell(d);
                    fseek(d, 0, SEEK_SET);
                    c.data.resize(sz);
                    fread(c.data.data(), 1, sz, d);
                    fclose(d);
                } else {
                    Say("world_reload: cannot open '%s'", path.c_str());
                    continue;
                }
            }
            std::lock_guard<std::mutex> lock(g_mutex);
            g_queue.push_back(std::move(c));
        }
    }
}

}  // namespace

std::string Exec(const std::string& line) {
    if (line.empty() || line.find_first_of("\r\n") != std::string::npos) return "{\"ok\":false,\"error\":\"one command per call\"}";
    if (!g_origCheck) return "{\"ok\":false,\"error\":\"world_reload hook not installed\"}";
    Cmd c;
    c.line = line;
    if (line.rfind("locadd ", 0) == 0) {  // read the file here, on the channel thread
        FILE* d = nullptr;
        const std::string path = line.substr(7);
        if (fopen_s(&d, path.c_str(), "rb") != 0 || !d) return "{\"ok\":false,\"error\":\"cannot open '" + path + "'\"}";
        fseek(d, 0, SEEK_END);
        const long sz = ftell(d);
        fseek(d, 0, SEEK_SET);
        c.data.resize(sz > 0 ? sz : 0);
        if (sz > 0) fread(c.data.data(), 1, sz, d);
        fclose(d);
    }
    // vegx (except mode 4: VegXParks) / terrx / waterx / lights park the game thread until the render thread is idle (up to 4 s).
    const bool vegx = line.rfind("vegx", 0) == 0;
    const unsigned timeout = ((vegx && VegXParks(atoi(line.c_str() + 4))) || line.rfind("terrx", 0) == 0 || line.rfind("waterx", 0) == 0 ||
                              line == "lights") ? 15000 : 4000;
    return game_jobs::Run(
        game_jobs::kLocationLoad, "world",
        [c]() -> std::string {
            g_capturing = true;
            g_captured.clear();
            Say("world_reload: > %s (link)", c.line.c_str());
            bool crashed = false;
            const bool known = SafeRun(c, &crashed);
            g_capturing = false;
            const bool ok = known && g_fail.empty();
            std::string j = std::string("{\"ok\":") + (ok ? "true" : "false") + ",\"cmd\":" + game_jobs::Quote(c.line) +
                            (ok ? "" : crashed ? ",\"error\":\"exception in the engine call (see jc3mod.log)\""
                                       : known ? ",\"error\":" + game_jobs::Quote(g_fail) : ",\"error\":\"unknown command\"") +
                            ",\"log\":[";
            for (size_t i = 0; i < g_captured.size(); ++i) j += (i ? "," : "") + game_jobs::Quote(g_captured[i]);
            return j + "]}";
        },
        timeout);
}

void Install() {
    wchar_t exe[MAX_PATH];
    GetModuleFileNameW(nullptr, exe, MAX_PATH);
    std::wstring root = exe;
    root = root.substr(0, root.find_last_of(L'\\') + 1);
    g_ini = root + L"jc3mod.ini";
    g_dir = root + L"workspace\\build\\r4_reload\\";
    if (!RedirectCall(kCallCheckLoad, kCheckLocationsToLoad, reinterpret_cast<void*>(&CheckLoadHook),
                      reinterpret_cast<void**>(&g_origCheck))) {
        Say("world_reload: not installed");
        return;
    }
    int hooked = 0;
    for (uintptr_t site : kReleaseSites) {
        hooked += RedirectCall(site, kReleaseInstance, reinterpret_cast<void*>(&ReleaseHook), reinterpret_cast<void**>(&g_origRelease));
    }
    g_releaseHooks = hooked;
    Say("world_reload: road graph release hooks: %d of 3", hooked);
    if (HANDLE t = CreateThread(nullptr, 0, PollThread, nullptr, 0, nullptr)) CloseHandle(t);
    Say("world_reload: installed");
}

bool RoadGraphKeepsOld(std::string* why) {
    if (g_releaseHooks != 3) return *why = "the road graph release hooks are not installed (see jc3mod.log)", false;
    if (!KeepOld()) return *why = "[world_reload] roads_keep_old=0: a road graph reload frees the graphs trains still use", false;
    return true;
}

}  // namespace jc3mod::features::world_reload
