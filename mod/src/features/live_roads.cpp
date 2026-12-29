// RL-0 / RL-1 live roads (see live_roads.h). Every retail fact below was read from the final PDB (tools/re/pdb_types.py
// JustCause3_final.pdb) or the retail code (Ghidra, final-PDB names: ghidra-projects/out/rl0_a.c .. rl0_f.c, rl_a.c .. rl_d.c,
// road1.c, r5_road.c); the trace with its evidence is build/reports/rl01-dll.md.
//
// Thread: every engine touch is a game job at the location-update point (kLocationUnload, inside GameLocationSystemUpdate
// 0x1404bc110 <- CGameStateRun::Update <- CGame::UpdateGame, main thread). The road mesh manager runs later in the same frame on the
// same thread (CGame::Update -> CGame::UpdateRender -> CGameStateRun::UpdateRender -> CRoadManager::RenderUpdate 0x14056a230). At
// that point the AI threads are joined (RunAIThread1 starts after it, RunAIThread2's previous run is waited for at the frame start),
// so are the on-road service, the ambient spawner and the parallel game-object passes (CUpdateQueue::Execute). The one curve reader
// that may still run is a road-decoration background task (CRoadDecorationManager::SManagedRoad::InitSpawnPositions starts
// `<lambda0>` 0x140accec0 through call_proxy; it reads CRoad::m_Curve, is checked again only the next frame): such a task is joined
// with the engine's own CpuFragmentWaitUntilSignalIsNonZero before its road is written.
#include "features/live_roads.h"

#include <Windows.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "code_patch.h"
#include "config.h"
#include "features/editor_ops.h"
#include "features/game_jobs.h"
#include "features/live_junctions_math.h"
#include "features/live_locations.h"
#include "features/live_objects.h"
#include "features/live_roads_cache_math.h"
#include "features/live_roads_handles.h"
#include "features/live_roads_handles_math.h"
#include "features/live_roads_math.h"
#include "features/live_roads_sha1.h"
#include "features/live_terrain.h"
#include "features/sel_state.h"
#include "features/world_reload.h"
#include "log.h"

namespace jc3mod::features::live_roads {
namespace {

namespace rm = jc3mod::live_roads_math;
namespace rc = jc3mod::live_roads_cache_math;
namespace rh = jc3mod::live_roads_handles_math;
namespace lm = jc3mod::live_terrain_math;
namespace pm = jc3mod::pick_math;

// --- retail addresses ---------------------------------------------------------------------------------------------------------
constexpr uintptr_t kRoadObjectVtable = 0x14237d148;   // CRoadObject::`vftable' (COL 0x142882db0, .?AVCRoadObject@@)
constexpr uintptr_t kRoadSetTransform = 0x140482650;   // CRoadObject::SetTransform (vtable +0x98): memcpy of m_WorldMatrix only
constexpr uintptr_t kSetSpline = 0x1404bc9c0;          // CRoadObject::SetSpline(const CCardinalSpline&): m_Spline =, SetRoadPtr
// Z1: CRoadObject::SetRoadPtr (the re-curve) has two callers: SetSpline (a tail jmp; only `rl set` calls SetSpline) and
// SetPropertiesDeferred (the load path: every stream-in and location reload), which calls it before and after it reads the spline.
constexpr uintptr_t kSetRoadPtr = 0x1404b9530;
constexpr uintptr_t kCallSetRoadPtrLoaded = 0x1404bcae8;  // SetPropertiesDeferred's second call: the road has its spline
constexpr uintptr_t kSplineFromFloats = 0x14004ce10;   // CCardinalSpline::CCardinalSpline(const vector<float>&) (SetPropertiesDeferred's)
constexpr uintptr_t kSplineDtor = 0x14004c5e0;         // CCardinalSpline::~CCardinalSpline: last = first, operator delete(first)
constexpr uintptr_t kVecFloatAssign = 0x1400111f0;     // std::vector<float>::operator=
constexpr uintptr_t kVecU8Assign = 0x140011330;        // std::vector<unsigned char>::operator=
constexpr uintptr_t kSRoadsReserve = 0x140554c90;      // std::vector<CRoadMeshManager::SRoad>::reserve(size_t)
constexpr uintptr_t kWaitSignal = 0x141dfa730;         // CpuFragmentWaitUntilSignalIsNonZero(const volatile uint*)
constexpr uintptr_t kRoadManager = 0x142f17248;        // CRoadManager*
constexpr uintptr_t kDecorationManager = 0x142f342a0;  // CRoadDecorationManager* (CGameStateRun::Update calls its Update)
constexpr uintptr_t kCameraManager = 0x142ed0e20;      // CCameraManager*: +0x5c0 the camera GatherRoadsToGenerate reads, +0x104 position
// RL-6 road pick (build/rl6/rl6_a.c): const shared_ptr<CRoad>& CRoadManager::GetClosestRoad(ERoadType, const CVector3f& pos, float
// max_dist, CVector3f& point, float& t): over m_Roads[type], roads whose box meets pos +- max_dist, CCardinalSpline::GetNearestT +
// Sample on CRoad::m_Curve, the nearest within max_dist (3-D, squared compare); else the static empty shared_ptr 0x142f182c0 (px 0).
// float CRoad::GetRadiusAt(float t) const = GetWidthScale(t) * m_Radius (+0x0).
constexpr uintptr_t kGetClosestRoad = 0x140533030;
constexpr uintptr_t kRoadRadiusAt = 0x140482520;
// CRoad::ERoadType (final PDB): ROADTYPE_NORMAL 0, ROADTYPE_WATER 1, RAILWAY 6, SPLINE 8, RAILWAY_SPLINE 9, ROADTYPE_PEDESTRIAN 10,
// DECAL_SPLINE 11. A click picks what the editor makes as roads and rails (water lanes, plain and decal splines are not clickable).
constexpr int kPickTypes[] = {0, 10, 6, 9};
// RL-7b one road graph file (build/rl6/rl7b_a.c, rl7b_b.c; build/rl47/ghidra/rl7r.c; build/reports/rl47-lag.md §4):
// int CRoadGraphManager::CreateResource(const uchar* data, uint size, uint): its third argument (r9d) is never read (the prologue keeps
// rcx / rdx / r8d only, and the first call, MemoryScopePush, clobbers r9). It reads each ADF instance with AdfContextReadInstance, which
// allocates the instance's size through the context's allocator and reads it there (InternalReadInstance 0x141dfb810): a copy, so the
// streamer may free its read buffer after ReadHandler (0x1406623f0). The DLL still checks every load (no word of the new instance
// points into its buffer) and keeps the buffer when one does.
constexpr uintptr_t kRoadGraphManager = 0x142f186c8;    // CRoadGraphManager*
constexpr uintptr_t kGraphCreateResource = 0x14065a220; // int (CRoadGraphManager*, const uchar*, uint size, uint unused)
// A road's edge in the loaded graph: ushort GetRoadGraphEdgeIDForRoad(ERoadType, const CRoad&): its id's place in the graph's EdgeMap, 0xffff =
// none. SetPropertiesDeferred asks it once per road load and keeps the answer in CRoad +0x4c (kRdEdge), and nothing asks again (its only caller).
constexpr uintptr_t kEdgeOfRoad = 0x14065a540;
constexpr uintptr_t kAdfInstanceCount = 0x141dfbb10;    // void AdfContextGetInstanceCount(SAdfContext*, const uchar*, uint64 size, uint32*)
constexpr uintptr_t kAdfInstanceInfo = 0x141dfe230;     // EAdfError AdfContextGetInstanceInfo(SAdfContext*, const uchar*, uint64, uint32, info*)
// CRoadGraphManager (final PDB, 0x98): m_Graphs TArray<SRoadGraph*> (first, last, end) +0, m_RoadGraphExtraInfo +0x28,
// m_StreamerRequestID +0x38 (!= 0 while LoadGraphs' streamer requests are out: ReadHandler clears it), m_AdfContext +0x40.
constexpr size_t kGmExtraInfo = 0x28, kGmRequest = 0x38, kGmAdf = 0x40;
// The info AdfContextGetInstanceInfo fills: name hash +0, type hash +4, name +8, data +0x10 (inside the caller's buffer; set when the
// context knows the type, error 0), size +0x18.
constexpr size_t kAiType = 0x4, kAiData = 0x10, kAiSize = 0x18, kAiBytes = 0x40;
constexpr size_t kMaxGraphFile = 256u << 20;

constexpr size_t kVtSetTransform = 0x98;
// CGameObject (final PDB, 0xc8)
constexpr size_t kGoOwner = 0x50, kGoId = 0xa6, kGoFlags = 0xc4, kGoFlags2 = 0xc5;  // +0xc4 bit 4 m_Inited, 7 m_IsBeingDeleted; +0xc5 bit 1 m_Destructed
constexpr size_t kLocTitle = 0x20;                                                  // SLocationInfo title char*
// CRoadObject (final PDB, 0x150)
constexpr size_t kRoFlags = 0xc8, kRoTraverse = 0xc9, kRoType = 0xca, kRoSortBias = 0xcc, kRoWorld = 0xd0, kRoVisual = 0x110,
                 kRoMaterial = 0x114, kRoDecoSet = 0x118, kRoDecoSeed = 0x11c, kRoSpline = 0x120, kRoRoad = 0x140;
// CRoad (final PDB, 0x208)
constexpr size_t kRdRadius = 0x0, kRdRunoff = 0x4, kRdCurve = 0x8, kRdMaterial = 0x28, kRdVisual = 0x2c, kRdTess = 0x30, kRdLanes = 0x44,
                 kRdLaneWidth = 0x48, kRdEdge = 0x4c, kRdCutLow = 0x50, kRdValid = 0x58, kRdBox = 0x5c, kRdId = 0x74, kRdFwdEnd = 0x7c,
                 kRdBits = 0x84, kRdType = 0x85, kRdTraverse = 0x86, kRdSpeed = 0x88, kRdTraffic = 0x8c, kRdLength = 0x90,
                 kRdInterval = 0x94, kRdSortBias = 0x98, kRdBanking = 0xa0, kRdWidth = 0x1c0, kRdTexCoord = 0x1e0, kRdPhysics = 0x200;
// CRoad +0x84: bit 0 m_Visible, bit 1 m_FwdEndCached, bit 2 m_BwdEndCached. The CRoad ctor (0x14054ce00) leaves bits 1-2 clear and
// m_Length (+0x90) = -1.0: CRoad::GetEndT (0x1405206d0) / GetLength (0x140511e30) compute them lazily from m_Curve when so.
// CRoadObject::SetRoadPtr (the re-curve, 0x1404b9530) does not reset them, so a live re-curve does (back to a fresh CRoad's state).
constexpr uint8_t kRdEndCachedBits = 0x06;
constexpr float kRdLengthUnknown = -1.0f;
// CRoadManager (final PDB, 0x228): m_Roads[12] vector<shared_ptr<CRoad>> +0x38 (indexed by CRoad::m_Type, as AddRoad / RemoveRoad
// do), m_RoadMeshManager +0x1b8, m_IdRoadMap vector<SRoadIdMapEntry {SObjectID, CRoad*}> +0x1c8.
constexpr size_t kRmLists = 0x38, kRmMesh = 0x1b8, kRmIdMap = 0x1c8;
constexpr int kRoadTypes = 12;
// CRoadMeshManager (final PDB, 0x1b0): m_RoadsToGenerate vector<SVisibleRoadInfo 0x18> +0x48, m_Roads vector<SRoad 0x20> +0x88
// (SRoad: render block +0, shared_ptr<CRoad> +8, m_SortWeight +0x18, m_SqDistanceToClosestJunctionWhenGenerated +0x1c),
// m_RoadsToSort vector<SRoadSortInfo 0x28> +0x68 (shared_ptr<CRoad> +8), m_RoadsToDelete[2] +0xa8 with m_DeleteVectorSwitch +0xe8, start / end terrain ray-cast caches (boost::unordered_map<SObjectID, SRayCastCacheNode>) +0xf0 / +0x120,
// m_LastUpdatePos +0x184, m_HasHandledNewRoadGeneration +0x190, m_RoadRegenerationRequested +0x191, m_RoadMaxDistance +0x19c.
constexpr size_t kMmToGenerate = 0x48, kMmToSort = 0x68, kMmRoads = 0x88, kMmToDelete = 0xa8, kMmSwitch = 0xe8, kMmStartCache = 0xf0, kMmEndCache = 0x120,
                 kMmLastPos = 0x184, kMmHandled = 0x190, kMmRequested = 0x191, kMmMaxDistance = 0x19c;
constexpr size_t kSRoad = 0x20, kSRoadRoad = 0x8, kSRoadWeight = 0x18, kSRoadSq = 0x1c, kVisibleInfo = 0x18, kSortInfo = 0x28, kSortInfoRoad = 0x8;
// boost::unordered table (final PDB): bucket_count_ +8, size_ +0x10, buckets_ +0x28; ptr_node: next +0, hash_ +8, value +0x10
// (SObjectID key, then SRayCastCacheNode = 6 x CDynamicSampleInterpolator 0x28: m_Samples vector +0, m_CurrentResolution +0x20,
// m_NextInsertIndex +0x24).
constexpr size_t kHtBuckets = 0x8, kHtSize = 0x10, kHtArray = 0x28, kNodeKey = 0x10, kNodeValue = 0x18, kInterp = 0x28;
// CRoadDecorationManager (final PDB, 0x60): m_Roads vector<SManagedRoad 0x48> +0x40; SManagedRoad: weak_ptr<CRoadObject> m_Road +0
// (px), shared_ptr<SDecorationSpawner> +0x10, shared_ptr<SCallProxyKeepAlive> m_BackgroundTask +0x20 (px; SCallProxyKeepAlive::
// m_Signal +0: 0 while the task runs).
constexpr size_t kDmRoads = 0x40, kManaged = 0x48, kManagedSpawner = 0x10, kManagedTask = 0x20;

constexpr size_t kMaxListRoads = 200, kMaxProbePoints = 256;

// --- reads and writes (every engine pointer through these: a bad one is a false / zero, never a crash) ---------------------------
bool Plausible(uintptr_t p) { return p >= 0x10000 && p <= 0x7fffffffffffull; }

bool Rd(uintptr_t p, void* out, size_t n) {
    if (!Plausible(p)) return false;
    __try {
        memcpy(out, reinterpret_cast<const void*>(p), n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool Wr(uintptr_t p, const void* in, size_t n) {
    if (!Plausible(p)) return false;
    __try {
        memcpy(reinterpret_cast<void*>(p), in, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

template <class T>
T R(uintptr_t p, T fallback = T{}) {
    T v{};
    return Rd(p, &v, sizeof v) ? v : fallback;
}

// vector at `at` (engine layout: first, last, end): element count of `elem`-byte elements, -1 when it does not look like one.
long long VecCount(uintptr_t at, size_t elem, long long* cap = nullptr) {
    const uintptr_t b = R<uintptr_t>(at), e = R<uintptr_t>(at + 8), c = R<uintptr_t>(at + 16);
    if (cap) *cap = -1;
    if (!b && !e) {
        if (cap) *cap = 0;
        return 0;
    }
    if (!Plausible(b) || e < b || (e - b) % elem || (e - b) / elem > 10000000) return -1;
    if (cap && c >= e && (c - b) % elem == 0) *cap = static_cast<long long>((c - b) / elem);
    return static_cast<long long>((e - b) / elem);
}

std::string Str(uintptr_t p, size_t max = 200) {
    char b[260] = {};
    if (!p || max >= sizeof b) return "";
    if (!Rd(p, b, max)) {
        size_t i = 0;
        while (i < max && Rd(p + i, b + i, 1) && b[i]) ++i;
        b[i] = 0;
    }
    b[max] = 0;
    return b;
}

double NowMs() {
    static LARGE_INTEGER f = [] {
        LARGE_INTEGER v;
        QueryPerformanceFrequency(&v);
        return v;
    }();
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    return 1000.0 * static_cast<double>(t.QuadPart) / static_cast<double>(f.QuadPart);
}

// --- JSON bits -----------------------------------------------------------------------------------------------------------------
std::string Q(const std::string& s) { return game_jobs::Quote(s); }
std::string Error(const std::string& msg) { return "{\"ok\":false,\"error\":" + Q(msg) + "}"; }
std::string B(bool v) { return v ? "true" : "false"; }
std::string I(long long v) { return std::to_string(v); }
std::string F(double v, const char* fmt = "%.4f") {
    if (!std::isfinite(v)) return "null";
    char b[48];
    snprintf(b, sizeof b, fmt, v);
    return b;
}
std::string Fs(const float* v, int n, const char* fmt = "%.4f") {
    std::string o = "[";
    for (int i = 0; i < n; ++i) o += (i ? "," : "") + F(v[i], fmt);
    return o + "]";
}
std::string Hex(uint64_t v, int digits) {
    char b[24];
    snprintf(b, sizeof b, "%0*llx", digits, static_cast<unsigned long long>(v));
    return b;
}
std::string Ptr(uintptr_t p) { return p ? "\"" + Hex(p, 1) + "\"" : "null"; }
std::string Crc(uint32_t c) { return "\"" + rm::CrcHex(c) + "\""; }
// An object-map key as the editor names it: objectid48 (12 hex) when the user-data word is 0, else the full key (16 hex).
std::string OidText(uint64_t key) { return pm::UserDataOfKey(key) ? Hex(key, 16) : Hex(pm::Oid48FromKey(key), 12); }
// The object-map key an OID addresses: a full key as given, else objectid48 with user data 0 (location objects).
uint64_t KeyOf(uint64_t oid) { return oid >> 48 ? oid : pm::KeyFromOid48(oid); }

bool Enabled() { return config::GateOn(config::Gate::kLiveRoads); }
bool SetOn() { return config::GateOn(config::Gate::kLiveRoadsSet); }

// --- engine calls: plain C frames (no C++ objects), each SEH-guarded -------------------------------------------------------------
bool CallAssign(uintptr_t fn, uintptr_t dst, const rm::EngineVec* src) {
    __try {
        reinterpret_cast<void* (*)(uintptr_t, const rm::EngineVec*)>(ExeAddress(fn))(dst, src);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallSplineCtor(void* spline, const rm::EngineVec* floats) {
    __try {
        reinterpret_cast<void* (*)(void*, const rm::EngineVec*)>(ExeAddress(kSplineFromFloats))(spline, floats);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallSplineDtor(void* spline) {
    __try {
        reinterpret_cast<void (*)(void*)>(ExeAddress(kSplineDtor))(spline);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallSetSpline(uintptr_t go, const void* spline) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, const void*)>(ExeAddress(kSetSpline))(go, spline);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallSetTransform(uintptr_t fn, uintptr_t go, const float* m) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, const float*)>(fn)(go, m);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallClosestRoad(uintptr_t mgr, int type, const float* pos, float max_dist, float* point, float* t, uintptr_t* road) {
    __try {
        const auto fn = reinterpret_cast<const uintptr_t* (*)(uintptr_t, int, const float*, float, float*, float*)>(ExeAddress(kGetClosestRoad));
        const uintptr_t* sp = fn(mgr, type, pos, max_dist, point, t);
        *road = sp ? *sp : 0;  // shared_ptr<CRoad>: px at +0
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallRadiusAt(uintptr_t road, float t, float* radius) {
    __try {
        *radius = reinterpret_cast<float (*)(uintptr_t, float)>(ExeAddress(kRoadRadiusAt))(road, t);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallAdfCount(uintptr_t ctx, const uint8_t* data, uint64_t size, uint32_t* count) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, const uint8_t*, uint64_t, uint32_t*)>(ExeAddress(kAdfInstanceCount))(ctx, data, size, count);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallAdfInfo(uintptr_t ctx, const uint8_t* data, uint64_t size, uint32_t index, uint8_t* info, int* err) {
    __try {
        *err = reinterpret_cast<int (*)(uintptr_t, const uint8_t*, uint64_t, uint64_t, uint8_t*)>(ExeAddress(kAdfInstanceInfo))(ctx, data, size,
                                                                                                                             index, info);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallCreateResource(uintptr_t mgr, const uint8_t* data, uint32_t size, int* ret) {
    __try {
        *ret = reinterpret_cast<int (*)(uintptr_t, const uint8_t*, uint32_t, uint32_t)>(ExeAddress(kGraphCreateResource))(mgr, data, size, 0);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallReserveSRoads(uintptr_t vec, size_t n) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, size_t)>(ExeAddress(kSRoadsReserve))(vec, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallWait(uintptr_t signal) {
    __try {
        reinterpret_cast<void (*)(const volatile uint32_t*)>(ExeAddress(kWaitSignal))(reinterpret_cast<const volatile uint32_t*>(signal));
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// --- the road object --------------------------------------------------------------------------------------------------------------
enum class Ready { kReady, kNotRoad, kPending, kGone };

// kPending: created but CRoadObject::SetPropertiesDeferred (0x1404bca10, time-sliced after the location load) has not given it its
// spline yet (m_Spline empty; the ctor makes it empty and only SetPropertiesDeferred / SetSpline fill it).
Ready Check(uintptr_t go) {
    if (R<uintptr_t>(go) != ExeAddress(kRoadObjectVtable)) return Ready::kNotRoad;
    if ((R<uint8_t>(go + kGoFlags) & 0x80) || (R<uint8_t>(go + kGoFlags2) & 0x02)) return Ready::kGone;
    if (!Plausible(R<uintptr_t>(go + kRoRoad)) || VecCount(go + kRoSpline, rm::kPointBytes) <= 0) return Ready::kPending;
    return Ready::kReady;
}

// The contract's piece CRC of the live object: m_WorldMatrix (+0xd0) then m_Spline's control points (+0x120).
bool LiveCrc(uintptr_t go, uint32_t* crc, uint32_t* points) {
    static std::vector<uint8_t> buf;  // game thread only
    float world[16];
    const long long n = VecCount(go + kRoSpline, rm::kPointBytes);
    if (n < 0 || n > static_cast<long long>(rm::kMaxPoints) || !Rd(go + kRoWorld, world, sizeof world)) return false;
    buf.resize(static_cast<size_t>(n) * rm::kPointBytes);
    if (n && !Rd(R<uintptr_t>(go + kRoSpline), buf.data(), buf.size())) return false;
    *crc = rm::PieceCrc(world, buf.data(), static_cast<size_t>(n));
    *points = static_cast<uint32_t>(n);
    return true;
}

uintptr_t MeshManager() {
    const uintptr_t mgr = R<uintptr_t>(ExeAddress(kRoadManager));
    return mgr ? R<uintptr_t>(mgr + kRmMesh) : 0;
}

bool CameraPos(float out[3]) {
    const uintptr_t cm = R<uintptr_t>(ExeAddress(kCameraManager));
    const uintptr_t cam = cm ? R<uintptr_t>(cm + 0x5c0) : 0;
    return cam && Rd(cam + 0x104, out, 12) && std::isfinite(out[0]) && std::isfinite(out[1]) && std::isfinite(out[2]);
}

double BoxDistance(const float box[6], const float p[3]) {
    double s = 0;
    for (int i = 0; i < 3; ++i) {
        const double d = p[i] < box[i] ? box[i] - p[i] : (p[i] > box[3 + i] ? p[i] - box[3 + i] : 0.0);
        s += d * d;
    }
    return std::sqrt(s);
}

// The decoration manager's entry for `go` and its background task (0 none). SManagedRoad::m_Road.px == the CRoadObject.
uintptr_t ManagedEntry(uintptr_t go) {
    const uintptr_t dm = R<uintptr_t>(ExeAddress(kDecorationManager));
    if (!dm || VecCount(dm + kDmRoads, kManaged) <= 0) return 0;
    const uintptr_t b = R<uintptr_t>(dm + kDmRoads), e = R<uintptr_t>(dm + kDmRoads + 8);
    for (uintptr_t m = b; m < e; m += kManaged)
        if (R<uintptr_t>(m) == go) return m;
    return 0;
}

// Joins a road-decoration background task that may still read this road's curve (see the file header). *waited = there was one.
bool JoinDecorationTask(uintptr_t go, bool* waited) {
    *waited = false;
    const uintptr_t m = ManagedEntry(go);
    const uintptr_t task = m ? R<uintptr_t>(m + kManagedTask) : 0;
    if (!task || R<uint32_t>(task, 1) != 0) return true;
    *waited = true;
    return CallWait(task);
}

// The mesh manager's SRoad of `road` (0 none).
uintptr_t MeshEntry(uintptr_t road, long long* index = nullptr) {
    const uintptr_t mm = MeshManager();
    if (!mm || VecCount(mm + kMmRoads, kSRoad) <= 0) return 0;
    const uintptr_t b = R<uintptr_t>(mm + kMmRoads), e = R<uintptr_t>(mm + kMmRoads + 8);
    for (uintptr_t s = b; s < e; s += kSRoad) {
        if (R<uintptr_t>(s + kSRoadRoad) == road) {
            if (index) *index = static_cast<long long>((s - b) / kSRoad);
            return s;
        }
    }
    return 0;
}

// --- Z1: the mesh manager's end caches (live_roads_cache_math.h) --------------------------------------------------------------------
// A terrain cache's node for `id` (boost::unordered_map<SObjectID, SRayCastCacheNode>: buckets_ +0x28, a bucket holds the node before
// its first node; node: next +0, hash_ +8, key +0x10, value +0x18), 0 = none. A walk with checked reads: never inserts (operator[] would).
uintptr_t FindCacheNode(uintptr_t table, uint64_t id) {
    const uint64_t bc = R<uint64_t>(table + kHtBuckets), size = R<uint64_t>(table + kHtSize);
    const uintptr_t buckets = R<uintptr_t>(table + kHtArray);
    if (!buckets || !bc || bc > (1ull << 24)) return 0;
    uint64_t walked = 0;
    for (uint64_t i = 0; i < bc && walked <= size + 16; ++i) {
        const uintptr_t prev = R<uintptr_t>(buckets + i * 8);
        if (!prev) continue;
        for (uintptr_t node = R<uintptr_t>(prev); node && walked <= size + 16; node = R<uintptr_t>(node)) {
            if ((R<uint64_t>(node + 8) & (bc - 1)) != i) break;
            ++walked;
            if (R<uint64_t>(node + kNodeKey) == id) return node;
        }
    }
    return 0;
}

// Puts a node's six interpolators back to the state of the engine's ctor (0x140540090): one sample 0, resolution 2.0, next index 0.
// In place (the vector keeps its block: the ctor reserves 4, so one sample always fits), so the update queue's SCachedTerrainHeightUpdateNode
// pointers stay valid. Game thread only: the mesh manager reads the caches in CRoadMeshManager::Update / GenerateRoad on this thread.
bool ResetCacheNode(uintptr_t node) {
    for (int k = 0; k < rc::kInterpolators; ++k) {
        const uintptr_t ip = node + kNodeValue + static_cast<uintptr_t>(k) * rc::kInterpBytes;
        const uintptr_t first = R<uintptr_t>(ip), cap = R<uintptr_t>(ip + 16);
        if (!Plausible(first) || cap < first + sizeof(float)) return false;
    }
    for (int k = 0; k < rc::kInterpolators; ++k) {
        const uintptr_t ip = node + kNodeValue + static_cast<uintptr_t>(k) * rc::kInterpBytes;
        const uintptr_t first = R<uintptr_t>(ip), last = first + sizeof(float);
        if (!Wr(first, &rc::kFreshSample, sizeof(float)) || !Wr(ip + 8, &last, sizeof last) ||
            !Wr(ip + rc::kInterpResolution, &rc::kFreshResolution, sizeof(float)) || !Wr(ip + rc::kInterpNext, &rc::kFreshNext, sizeof(int32_t)))
            return false;
    }
    return true;
}

// What each end of `road` was last seen with, per road id (game thread only: SetPropertiesDeferred and the `rl` jobs).
std::unordered_map<uint64_t, rc::Prints> g_end_prints;
struct CacheTotals {
    unsigned long long seen = 0, changed = 0, ground = 0, reset = 0, no_node = 0, failed = 0;
} g_cache;

// The CRoad as the cache math reads it (n = 0: no segments); valid until the next call. Game thread only.
rc::RoadView ViewOfRoad(uintptr_t road) {
    static std::vector<float> curve, banking, width;
    rc::RoadView v;
    const long long n = VecCount(road + kRdCurve, rm::kPointBytes);
    if (n < static_cast<long long>(rc::kEndPoints) || n > static_cast<long long>(rm::kMaxPoints)) return {};
    curve.resize(static_cast<size_t>(n) * 4);
    if (!Rd(R<uintptr_t>(road + kRdCurve), curve.data(), curve.size() * sizeof(float))) return {};
    v.points = curve.data();
    v.n = static_cast<uint32_t>(n);
    v.radius = R<float>(road + kRdRadius);
    v.tess = R<int32_t>(road + kRdTess);
    auto arr = [&](size_t off, std::vector<float>& buf, const float** p, uint32_t* pn) {
        const long long an = VecCount(road + off, sizeof(float));
        buf.resize(an > 0 && an <= n ? static_cast<size_t>(an) : 0);
        if (!buf.empty() && !Rd(R<uintptr_t>(road + off), buf.data(), buf.size() * sizeof(float))) buf.clear();
        *p = buf.empty() ? nullptr : buf.data();
        *pn = static_cast<uint32_t>(buf.size());
    };
    arr(kRdBanking, banking, &v.banking, &v.banking_n);
    arr(kRdWidth, width, &v.width, &v.width_n);
    return v;
}

// One end's node back to the ctor's state (`why`: for the log). True = the engine will sample it again.
bool ResetEnd(uint64_t id, int e, const char* why) {
    const uintptr_t mm = MeshManager();
    const uintptr_t node = mm ? FindCacheNode(mm + (e == rc::kStart ? kMmStartCache : kMmEndCache), id) : 0;
    if (!node) {
        ++g_cache.no_node;  // never sampled (not near the camera since it loaded): the engine samples the end when it meets it
        return false;
    }
    const bool ok = ResetCacheNode(node);
    ++(ok ? g_cache.reset : g_cache.failed);
    LOG("live_roads: end cache: the %s of road %s %s: %s", e == rc::kStart ? "start" : "end", OidText(id).c_str(), why,
        ok ? "its terrain samples are reset, the engine takes them again" : "NOT reset (the node does not look like one)");
    return ok;
}

// The mesh manager looks at both ends of `road` again and makes its mesh anew, also far away ("forced": from more than 300 m it would keep the old one).
bool WantMesh(uintptr_t road, std::string* how) {
    const uint8_t bits = static_cast<uint8_t>(R<uint8_t>(road + kRdBits) & ~kRdEndCachedBits);
    if (!Wr(road + kRdBits, &bits, 1)) return *how = "caches", false;
    *how = "near";
    if (const uintptr_t s = MeshEntry(road)) {
        if (rm::NeedsForcedRegen(true, R<float>(s + kSRoadSq))) {
            const float zero = 0.0f;
            if (!Wr(s + kSRoadSq, &zero, sizeof zero)) return *how = "regen", false;
            *how = "forced";
        }
    }
    return true;
}

// After every re-curve of `road` (SetRoadPtr: the load path's hook, and ApplyPiece): when an end moved since the road was last seen under
// its id, that end's node goes back to the ctor's state, so the engine samples it again along the new end (Z1). `why` names the path.
void SyncEndCaches(uintptr_t road, const char* why) {
    if (!Plausible(road)) return;
    const rc::Prints now = rc::PrintsOf(ViewOfRoad(road));
    if (!now.valid) return;
    ++g_cache.seen;
    const uint64_t id = R<uint64_t>(road + kRdId);
    const auto it = g_end_prints.find(id);
    const int ends = rc::ChangedEnds(it == g_end_prints.end() ? nullptr : &it->second, now);
    g_end_prints[id] = now;
    if (!ends) return;
    ++g_cache.changed;
    for (const int e : {rc::kStart, rc::kEnd})
        if (ends & e) ResetEnd(id, e, why);
}

// SetPropertiesDeferred's `call SetRoadPtr` once the road has its spline (kCallSetRoadPtrLoaded), redirected: the engine's re-curve, then
// the end caches. SetPropertiesDeferred runs in the location update on the game thread (the thread is logged once to show it).
using SetRoadPtrFn = void (*)(uintptr_t go);
SetRoadPtrFn g_orig_set_road_ptr = nullptr;
DWORD g_load_thread = 0;
unsigned long long g_other_thread = 0;

void SetRoadPtrLoadedHook(uintptr_t go) {
    g_orig_set_road_ptr(go);
    const DWORD t = GetCurrentThreadId();
    if (!g_load_thread) {
        g_load_thread = t;
        LOG("live_roads: end caches: the first road load (SetPropertiesDeferred) runs on thread %lu", t);
    } else if (t != g_load_thread) {
        ++g_other_thread;  // not seen so far: the registry is the game thread's; leave it alone
        return;
    }
    SyncEndCaches(R<uintptr_t>(go + kRoRoad), "moved (load)");
}

std::string EndCachesJson() {
    const CacheTotals& c = g_cache;
    return "\"end_caches\":{\"load_hook\":" + B(g_orig_set_road_ptr != nullptr) + ",\"roads\":" + I(static_cast<long long>(g_end_prints.size())) +
           ",\"seen\":" + I(c.seen) + ",\"ends_moved\":" + I(c.changed) + ",\"ground_moved\":" + I(c.ground) + ",\"reset\":" + I(c.reset) + ",\"not_sampled_yet\":" + I(c.no_node) +
           ",\"failed\":" + I(c.failed) + ",\"other_thread\":" + I(g_other_thread) + "}";
}

// --- one piece into one loaded road object ------------------------------------------------------------------------------------------
struct ApplyOut {
    std::string regen;  // near | forced
    std::string fault;  // the step that failed
    bool waited = false;
};

// Order as the load path has it: the arrays (SetRoadPtr's tessellation and CalculateTexCoords read width_scale), the fade cut,
// the matrix (SetRoadPtr's world curve = spline x m_WorldMatrix), then SetSpline (re-curve: RemoveRoad, world curve, box, tex
// coords, tessellation, AddRoad, GenerateRoadMeshes), the CRoad's derived caches, the mesh manager's end caches (Z1), the far-road
// regeneration.
bool ApplyPiece(uintptr_t go, const rm::Piece& p, ApplyOut* o) {
    const uintptr_t road = R<uintptr_t>(go + kRoRoad);
    if (!Plausible(road)) return o->fault = "road", false;
    if (!JoinDecorationTask(go, &o->waited)) return o->fault = "decoration", false;
    for (int i = 0; i < rm::kArrayCount; ++i) {
        const rm::ArrayDef& d = rm::kArrays[i];
        const rm::EngineVec v = rm::VecOver(p.arrays[i].data(), p.arrays[i].size());
        if (!CallAssign(d.elem == 4 ? kVecFloatAssign : kVecU8Assign, road + d.road_offset, &v) ||
            VecCount(road + d.road_offset, d.elem) != static_cast<long long>(p.ArrayN(i)))
            return o->fault = std::string("arrays.") + d.name, false;
    }
    if (!Wr(road + kRdCutLow, p.fade, sizeof p.fade)) return o->fault = "fade", false;
    float cur[16];
    if (!Rd(go + kRoWorld, cur, sizeof cur)) return o->fault = "transform", false;
    if (memcmp(cur, p.world, sizeof cur)) {
        const uintptr_t fn = R<uintptr_t>(R<uintptr_t>(go) + kVtSetTransform);
        alignas(16) float m[16];
        memcpy(m, p.world, sizeof m);
        if (fn != ExeAddress(kRoadSetTransform) || !CallSetTransform(fn, go, m)) return o->fault = "transform", false;
    }
    alignas(16) uint8_t spline[0x20] = {};  // CCardinalSpline (vector<SControlPoint>, 0x20)
    const rm::EngineVec floats = rm::VecOver(p.spline.data(), p.spline.size() * sizeof(float));
    if (!CallSplineCtor(spline, &floats)) return o->fault = "spline.ctor", false;
    uintptr_t first = 0, last = 0;
    memcpy(&first, spline, 8);
    memcpy(&last, spline + 8, 8);
    if (last < first || (last - first) / rm::kPointBytes != p.Points()) {
        CallSplineDtor(spline);
        return o->fault = "spline.ctor", false;
    }
    const bool set = CallSetSpline(go, spline);
    const bool freed = CallSplineDtor(spline);
    if (!set) return o->fault = "spline", false;
    if (!freed) return o->fault = "spline.free", false;
    if (!Wr(road + kRdLength, &kRdLengthUnknown, sizeof kRdLengthUnknown)) return o->fault = "caches", false;
    SyncEndCaches(road, "moved (live edit)");  // Z1: an end that moved is sampled again along its new place
    if (!WantMesh(road, &o->regen)) return o->fault = o->regen, false;
    uint32_t crc = 0, n = 0;
    if (!LiveCrc(go, &crc, &n) || n != p.Points() || crc != rm::PieceCrc(p)) return o->fault = "verify", false;
    return true;
}

// --- RL-9 junction models (build/reports/rl9-junction.md §1-§8, contract build/rl9/contract.md) ----------------------------------
// A CJunctionObject of a loaded roads location is re-posed in place by a piece file's "junctions": its world through its own
// InitTransform (vtable +0x90, what the location loader calls), its bones written into the palette buffer the engine's frame protocol
// gives the game thread (buffer frame & 1 in game frame `frame`, as CLightweightAnimatedObject::UpdateSkinning / CRBIInfo::
// SetNextMatrixPalette write it) and into the other buffer in the next drawn frame (SecondWrites, a kPatchSystem tick: once per drawn
// frame inside CGameStateRun::UpdateRender, where the engine's own skinning writers run; UpdateGame and with it the location update run
// from a fixed-step accumulator, 0..N times per drawn frame). A junction the build would drop is hidden with HideModelInstance (the pair
// of the ShowModelInstance its Init calls). Nothing is created or freed. The engine's SetSkinningPalette is not used: it frees the old
// palette while the draw thread may read it (rl9-junction.md §1.5). Main thread only: the jobs, the watcher and the frame tick.
namespace jm = jc3mod::live_junctions_math;

bool JunctionsOn() { return config::GateOn(config::Gate::kLiveRoadsJunctions); }

bool CallJunctionInitTransform(uintptr_t go, const float* m) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, const float*)>(ExeAddress(jm::kJunctionInitTransform))(go, m);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallModelVisibility(uintptr_t fn_va, uintptr_t mi) {
    const uintptr_t mgr = R<uintptr_t>(ExeAddress(jm::kModelInstanceManager));
    if (!mgr || !mi) return false;
    __try {
        reinterpret_cast<void (*)(uintptr_t, uintptr_t)>(ExeAddress(fn_va))(mgr, mi);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

uint32_t GameFrame() { return R<uint32_t>(ExeAddress(jm::kGameFrame)); }

bool IsJunctionObject(uintptr_t go) { return go && R<uintptr_t>(go) == ExeAddress(jm::kJunctionVtable); }

// The junction's world through its own placement call (the apply and `obj move`'s junction route): CJunctionObject::InitTransform =
// m_WorldTransform + CModelInstance::InitMatrix (all three RBI matrix slots, the world box, the culling entry).
bool PlaceJunctionWorld(uintptr_t go, const float* world) {
    alignas(16) float m[16];
    memcpy(m, world, sizeof m);
    return CallJunctionInitTransform(go, m);
}

// What a CJunctionObject holds, read through guarded copies.
struct JLive {
    bool junction = false;  // primary vtable == CJunctionObject's
    bool read = false;      // every field below read
    uintptr_t vt = 0, mi = 0, pd = 0, buf[2] = {0, 0}, imp = 0, slot[2] = {0, 0}, pfx = 0;
    uint32_t joints = 0, mi_flags = 0;
    uint8_t go_flags = 0;  // CGameObject +0xc4: bit 4 m_Inited, bit 7 m_IsBeingDeleted
    long pd_uses = -1;
    float world[16] = {};
    float aabb[6] = {};
    std::vector<float> pal[2];

    bool Hidden() const { return (mi_flags & jm::kMiShownBits) == 0; }
    // Inited and not being deleted: a streamed-in object is in the object map from SetProperties on, the loader's InitTransform and
    // Init (ShowModelInstance) come later (RL-9b: a hide applied before Init was undone by it).
    bool Ready() const { return (go_flags & 0x10) && !(go_flags & 0x80); }
    // the palette data as CSkinningPaletteData::Create lays it out, and the render path's two slots naming it (what a write assumes)
    bool LayoutOk() const {
        return read && buf[0] == pd + jm::kPdHeader && buf[1] == buf[0] + jm::kBoneBytes * joints && slot[0] == pd && slot[1] == pd;
    }
    bool BuffersEqual() const { return read && pal[0] == pal[1]; }
    uint32_t LiveCrc() const { return jm::JunctionCrc(world, pal[0].data(), joints); }
};

bool ReadJunction(uintptr_t go, JLive* o) {
    *o = JLive{};
    o->vt = R<uintptr_t>(go);
    o->junction = IsJunctionObject(go);
    if (!o->junction || !Rd(go + jm::kJoWorld, o->world, sizeof o->world)) return false;
    o->go_flags = R<uint8_t>(go + kGoFlags);
    o->mi = R<uintptr_t>(go + jm::kJoModel);
    o->pd = R<uintptr_t>(go + jm::kJoPalette);
    o->pfx = R<uintptr_t>(go + jm::kJoPfx);
    const uintptr_t cnt = R<uintptr_t>(go + jm::kJoPaletteCount);
    if (cnt) o->pd_uses = R<long>(cnt + 8);
    if (!o->mi || !o->pd) return false;
    o->mi_flags = R<uint32_t>(o->mi + jm::kMiFlags);
    Rd(o->mi + jm::kMiAabb, o->aabb, sizeof o->aabb);
    const uintptr_t rbi = R<uintptr_t>(o->mi + jm::kMiRbi);
    if (rbi & 1) {
        o->imp = rbi & ~static_cast<uintptr_t>(3);
        o->slot[0] = R<uintptr_t>(o->imp + jm::kImpSlot0);
        o->slot[1] = R<uintptr_t>(o->imp + jm::kImpSlot1);
    }
    o->joints = R<uint16_t>(o->pd + jm::kPdJoints);
    o->buf[0] = R<uintptr_t>(o->pd + jm::kPdPalette0);
    o->buf[1] = R<uintptr_t>(o->pd + jm::kPdPalette1);
    if (o->joints == 0 || o->joints > jm::kMaxBones || !o->buf[0] || !o->buf[1]) return false;
    for (int k = 0; k < 2; ++k) {
        o->pal[k].resize(jm::kBoneFloats * o->joints);
        if (!Rd(o->buf[k], o->pal[k].data(), jm::kBoneBytes * o->joints)) return false;
    }
    return o->read = true;
}

// Second-buffer writes still to do, and the junction counters.
struct JPending {
    uint64_t key = 0;
    uintptr_t obj = 0;
    uint32_t frame = 0;
    std::vector<float> palette;
};
std::vector<JPending> g_jpending;
struct JTotals {
    unsigned long long applied = 0, refused = 0, moved = 0, hidden = 0, shown = 0, second_writes = 0, second_lost = 0, second_superseded = 0,
                       reapplies = 0;
} g_jt;
bool g_jframe_tick = false;

// A newer edit of the same junction replaces a second write still to do (it writes its own two buffers).
void DropPending(uint64_t key) {
    const auto end = std::remove_if(g_jpending.begin(), g_jpending.end(), [key](const JPending& p) { return p.key == key; });
    g_jt.second_superseded += static_cast<unsigned long long>(g_jpending.end() - end);
    g_jpending.erase(end, g_jpending.end());
}

bool PendingFor(uint64_t key) {
    for (const auto& p : g_jpending)
        if (p.key == key) return true;
    return false;
}

// The second-buffer writes due this frame (the frame tick at kPatchSystem, and the watcher's tick at kLocationUnload).
void SecondWrites() {
    const uint32_t now = GameFrame();
    for (size_t i = 0; i < g_jpending.size();) {
        JPending& p = g_jpending[i];
        if (!jm::SecondDue(p.frame, now)) {
            ++i;
            continue;
        }
        const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindByKey(p.key));
        JLive live;
        if (go == p.obj && ReadJunction(go, &live) && live.LayoutOk() && live.joints * jm::kBoneFloats == p.palette.size() &&
            Wr(live.buf[jm::WriteBuffer(now)], p.palette.data(), jm::kBoneBytes * live.joints))
            ++g_jt.second_writes;
        else
            ++g_jt.second_lost;  // streamed out (or replaced) in between: the stream-in rule takes over
        g_jpending.erase(g_jpending.begin() + static_cast<long long>(i));
    }
}

// One junction entry onto a live, ready object with the right layout and bone count. `we_hid`: the kept edit before this one hid it
// (a show puts it back). `key` = the object's map key. *did = what changed (reply / log).
bool ApplyJunction(uintptr_t go, const JLive& live, const jm::Junction& q, uint64_t key, bool we_hid, std::string* fault, std::string* did) {
    if (!q.show) {
        DropPending(key);
        if (live.Hidden()) return *did = "already_hidden", true;
        if (!CallModelVisibility(jm::kHideModelInstance, live.mi)) return *fault = "hide", false;
        ++g_jt.hidden;
        return *did = "hidden", true;
    }
    if (memcmp(live.world, q.world, sizeof live.world) != 0) {
        if (!PlaceJunctionWorld(go, q.world)) return *fault = "init_transform", false;
        ++g_jt.moved;
        *did = "moved";
    } else {
        *did = "posed";
    }
    const uint32_t frame = GameFrame();
    DropPending(key);  // an older edit's second write would put its bones back into this frame's buffer
    if (!Wr(live.buf[jm::WriteBuffer(frame)], q.palette.data(), jm::kBoneBytes * q.Bones())) return *fault = "palette", false;
    JPending p;
    p.key = key, p.obj = go, p.frame = frame, p.palette = q.palette;
    g_jpending.push_back(std::move(p));
    if (live.Hidden() && we_hid) {
        if (!CallModelVisibility(jm::kShowModelInstance, live.mi)) return *fault = "show", false;
        ++g_jt.shown;
        *did += "+shown";
    }
    return true;
}

// `rl probe` fields of a junction (after the common object fields).
std::string JunctionProbeJson(uintptr_t go) {
    JLive l;
    const bool ok = ReadJunction(go, &l);
    std::string o = ",\"kind\":\"junction\",\"read\":" + B(ok) + ",\"ready\":" + B(l.Ready()) + ",\"world\":" + Fs(l.world, 16, "%.5g") +
                    ",\"model\":" + Ptr(l.mi) + ",\"mi_flags\":\"" + Hex(l.mi_flags, 8) + "\",\"hidden\":" + B(l.Hidden()) + ",\"aabb\":" +
                    Fs(l.aabb, 6, "%.5g") + ",\"pfx\":" + Ptr(l.pfx) + ",\"palette\":{\"px\":" + Ptr(l.pd) + ",\"uses\":" + I(l.pd_uses) +
                    ",\"joints\":" + I(l.joints) + ",\"buf0\":" + Ptr(l.buf[0]) + ",\"buf1\":" + Ptr(l.buf[1]) + ",\"equal\":" +
                    B(l.BuffersEqual()) + ",\"layout_ok\":" + B(l.LayoutOk()) + "},\"rbi\":{\"imp\":" + Ptr(l.imp) + ",\"slot0\":" +
                    Ptr(l.slot[0]) + ",\"slot1\":" + Ptr(l.slot[1]) + "},\"frame\":" + I(GameFrame()) + ",\"draw_frame\":" +
                    I(R<uint32_t>(ExeAddress(jm::kDrawFrame))) + ",\"pending\":" + B(PendingFor(R<uint64_t>(go + kGoId)));
    if (ok)
        o += ",\"live_crc\":" + Crc(l.LiveCrc()) + ",\"buf1_crc\":" + Crc(jm::JunctionCrc(l.world, l.pal[1].data(), l.joints)) + ",\"bone1\":" +
             Fs(l.pal[0].data() + jm::kBoneFloats, static_cast<int>(jm::kBoneFloats), "%.5g");
    return o;
}

// --- persistence registry (game thread only: the jobs and the watcher run at kLocationUnload) -----------------------------------------
// One registry, two kinds: a road piece (`piece`, the piece CRC) or a junction model (`junction`, the junction CRC; RL-9). The stream-in
// rule of both is kept_rule::Decide (rm::Watch for roads, jm::Classify for junctions).
struct Kept {
    uint64_t oid = 0;  // as the file names it
    uint64_t key = 0;  // object-map key the watcher looks up (the object's own m_ObjectID once seen)
    bool is_junction = false;
    rm::Piece piece;     // a road piece
    jm::Junction junction;  // a junction model (is_junction)
    long long stroke = 0;
    uint32_t crc = 0;  // PieceCrc(piece) / the junction CRC the object holds with the edit (a hide: the pose it had)
    bool has_file = false;
    uint32_t file = 0;
    bool base_checked = false, base_match = false;  // first apply on a loaded object: did it hold the file CRC the editor named?
    uintptr_t obj = 0, road = 0;                    // the instance the edit is applied to (0: none since it streamed out)
    std::string state = "pending";
    std::string last_event;
    unsigned applies = 0, reapplies = 0, fails = 0, waits = 0;
    unsigned long long last_use = 0;
    rc::EndGround ground[2];  // under its start and its end, for the curve `ground_crc` (WatchEnds)
    uint32_t ground_crc = 0;

    size_t Bytes() const {
        size_t n = sizeof(Kept) + piece.spline.size() * sizeof(float) + piece.oid_text.size() + piece.name.size() + piece.loc.size();
        for (const auto& a : piece.arrays) n += a.size();
        n += junction.palette.size() * sizeof(float) + junction.oid_text.size() + junction.name.size() + junction.loc.size() + junction.model.size();
        return n;
    }
    const std::string& Text() const { return is_junction ? junction.oid_text : piece.oid_text; }
};

std::vector<Kept> g_kept;
size_t g_cursor = 0;
unsigned long long g_use = 0;
struct Totals {
    unsigned long long sets = 0, applied = 0, refused = 0, reapplies = 0, dropped_file = 0, dropped_synced = 0, dropped_fails = 0,
                       dropped_class = 0, evicted = 0, decoration_waits = 0, forced = 0;
} g_totals;
bool g_tick_ok = false;
bool g_logged_first = false;

Kept* FindKept(uint64_t oid) {
    for (auto& k : g_kept)
        if (k.oid == oid) return &k;
    return nullptr;
}

size_t KeptBytes() {
    size_t n = 0;
    for (const auto& k : g_kept) n += k.Bytes();
    return n;
}

void Evict(size_t incoming) {
    for (;;) {
        std::vector<unsigned long long> use;
        for (const auto& k : g_kept) use.push_back(k.last_use);
        const int i = live_terrain_apply_math::EvictIndex(use, g_kept.size() + 1, rm::kMaxKept, KeptBytes() + incoming, rm::kMaxKeptBytes);
        if (i < 0) return;
        LOG("live_roads: persist: %s evicted (store full)", g_kept[static_cast<size_t>(i)].Text().c_str());
        g_kept.erase(g_kept.begin() + i);
        ++g_totals.evicted;
    }
}

// Keeps (or updates) the edit of `p`. go = the loaded object it was applied to (0: not loaded, kept for its stream-in).
void Keep(const rm::Piece& p, long long stroke, uintptr_t go, uint32_t pre_live, const ApplyOut* o) {
    Kept* k = FindKept(p.oid);
    if (k && k->is_junction) {  // an id kept as a junction, now sent as a road piece: the piece wins (one kind per entry)
        g_kept.erase(g_kept.begin() + (k - g_kept.data()));
        k = nullptr;
    }
    if (!k) {
        Kept fresh;
        fresh.oid = p.oid;
        Evict(fresh.Bytes() + p.spline.size() * sizeof(float));
        g_kept.push_back(std::move(fresh));
        k = &g_kept.back();
    }
    const bool had_file = k->has_file;
    const uint32_t old_file = k->file;
    k->has_file = rm::FileBase(p.has_file_crc, p.file_crc, k->has_file, k->file, go != 0, pre_live, &k->file);
    if (had_file && k->has_file && old_file != k->file)
        LOG("live_roads: persist: %s file CRC %08x -> %08x (the editor names another installed file)", p.oid_text.c_str(), old_file, k->file);
    if (go && !k->base_checked && p.has_file_crc) {
        k->base_checked = true;
        k->base_match = pre_live == p.file_crc;
        if (!k->base_match)
            LOG("live_roads: %s: the loaded object's CRC %08x is not the file CRC %08x the piece names (first apply)", p.oid_text.c_str(),
                pre_live, p.file_crc);
    }
    k->piece = p;
    k->stroke = stroke;
    k->crc = rm::PieceCrc(p);
    k->last_use = ++g_use;
    if (go) {
        k->key = R<uint64_t>(go + kGoId, KeyOf(p.oid));
        k->obj = go, k->road = R<uintptr_t>(go + kRoRoad);
        k->state = rm::StatusState(true, true, k->crc, k->crc, k->has_file, k->file);
        ++k->applies;
        k->fails = 0;
        if (o && o->waited) ++k->waits;
        k->last_event = "applied (stroke " + std::to_string(stroke) + ", regen " + (o ? o->regen : std::string("?")) + ")";
    } else {
        if (!k->key) k->key = KeyOf(p.oid);
        k->obj = k->road = 0;
        k->state = "unloaded";
        k->last_event = "kept for its stream-in (stroke " + std::to_string(stroke) + ")";
    }
}

// Keeps (or updates) a junction edit (RL-9). go = the loaded object it was applied to (0: not loaded / not inited yet, kept for later);
// crc = what the object holds with the edit (a pose: its CRC; a hide: the pose it had). The newest non-null file CRC wins.
void KeepJunction(const jm::Junction& q, long long stroke, uintptr_t go, uint32_t crc, const std::string& event) {
    Kept* k = FindKept(q.oid);
    if (k && !k->is_junction) {  // an id kept as a road piece, now sent as a junction: the junction wins
        g_kept.erase(g_kept.begin() + (k - g_kept.data()));
        k = nullptr;
    }
    if (!k) {
        Kept fresh;
        fresh.oid = q.oid;
        fresh.is_junction = true;
        Evict(fresh.Bytes() + q.palette.size() * sizeof(float));
        g_kept.push_back(std::move(fresh));
        k = &g_kept.back();
    }
    const bool had_file = k->has_file;
    const uint32_t old_file = k->file;
    k->junction = q;
    k->has_file = q.has_file_crc || had_file;
    k->file = q.has_file_crc ? q.file_crc : old_file;
    k->crc = crc;
    k->stroke = stroke;
    k->last_use = ++g_use;
    k->last_event = event;
    if (go) {
        k->key = R<uint64_t>(go + kGoId, KeyOf(q.oid));
        k->obj = go, k->road = 0;
        k->state = "live";
        ++k->applies;
        k->fails = 0;
    } else {
        if (!k->key) k->key = KeyOf(q.oid);
        k->obj = k->road = 0;
        k->state = "unloaded";
    }
}

// One kept junction on the watcher's turn (the kept rule through jm::Classify). False = drop it.
bool WatchJunction(Kept& k) {
    const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindByKey(k.key));
    if (!go) {
        if (k.state != "unloaded") k.state = "unloaded", k.obj = 0, k.last_event = "streamed out";
        return true;
    }
    if (PendingFor(k.key)) return true;  // the second buffer is still to be written: buffer 0 may hold either edit
    JLive live;
    if (!ReadJunction(go, &live)) {
        if (live.vt && !live.junction) {
            LOG("live_roads: persist: junction %s dropped: its key names a %s now", k.Text().c_str(), "non-junction object");
            ++g_totals.dropped_class;
            return false;
        }
        k.state = "pending";
        return true;
    }
    if (!live.Ready()) {
        k.state = "loading";
        return true;
    }
    if (!live.BuffersEqual()) return true;
    const bool fresh = go != k.obj;
    const uint32_t now = live.LiveCrc();
    switch (jm::Classify(k.junction.show, k.crc, k.has_file, k.file, now, live.Hidden(), fresh)) {
        case kept_rule::Keep::kNone:
            k.obj = go, k.state = "live";
            return true;
        case kept_rule::Keep::kSynced:
            LOG("live_roads: persist: junction %s done: it streamed in holding the kept edit (%08x); the entry is dropped", k.Text().c_str(), k.crc);
            ++g_totals.dropped_synced;
            return false;
        case kept_rule::Keep::kDrop:
            LOG("live_roads: persist: junction %s dropped: it holds neither the kept edit (%08x) nor its file (%08x) but %08x", k.Text().c_str(),
                k.crc, k.file, now);
            ++g_totals.dropped_file;
            return false;
        case kept_rule::Keep::kReapply:
            break;
    }
    std::string fault, did;
    if (!live.LayoutOk() || (k.junction.show && k.junction.Bones() != live.joints) ||
        !ApplyJunction(go, live, k.junction, k.key, false, &fault, &did)) {
        k.state = "pending", k.obj = 0;
        k.last_event = "re-apply failed at " + (fault.empty() ? std::string("layout") : fault);
        if (++k.fails >= rm::kMaxReapplyFails) {
            LOG("live_roads: persist: junction %s dropped after %d failed re-applies (%s)", k.Text().c_str(), rm::kMaxReapplyFails, k.last_event.c_str());
            ++g_totals.dropped_fails;
            return false;
        }
        return true;
    }
    k.obj = go, k.fails = 0, ++k.reapplies, ++g_totals.reapplies, ++g_jt.reapplies;
    k.state = "live";
    k.last_event = std::string(fresh ? "re-applied after stream-in (" : "re-applied (") + did + ")";
    LOG("live_roads: persist: junction %s %s", k.Text().c_str(), k.last_event.c_str());
    return true;
}

// One kept road on the watcher's turn. False = drop it.
bool WatchOne(Kept& k) {
    if (k.is_junction) return WatchJunction(k);
    const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindByKey(k.key));
    const Ready ready = go ? Check(go) : Ready::kGone;
    if (ready == Ready::kGone) {
        if (k.state != "unloaded") k.state = "unloaded", k.obj = k.road = 0, k.last_event = "streamed out";
        return true;
    }
    if (ready == Ready::kNotRoad) {
        LOG("live_roads: persist: %s dropped: its key names a non-road object now", k.piece.oid_text.c_str());
        ++g_totals.dropped_class;
        return false;
    }
    if (ready == Ready::kPending) {
        k.state = "pending";
        return true;
    }
    uint32_t live = 0, n = 0;
    if (!LiveCrc(go, &live, &n)) {
        k.state = "pending";
        return true;
    }
    const uintptr_t road = R<uintptr_t>(go + kRoRoad);
    const bool fresh = go != k.obj || road != k.road;
    const uint32_t made_on = k.file;
    const rm::Act act = rm::Watch(live, &k.has_file, &k.file, k.crc, fresh);
    if (act == rm::Act::kSynced) {
        LOG("live_roads: persist: %s done: it streamed in holding the kept edit (%08x), so its new file has it (made on %08x); the "
            "entry is dropped (the files hold it now)", k.piece.oid_text.c_str(), k.crc, made_on);
        ++g_totals.dropped_synced;
        return false;
    }
    if (act == rm::Act::kDrop) {
        LOG("live_roads: persist: %s dropped: it holds neither the kept edit (%08x) nor the file it was made on (%08x) but %08x "
            "(a new file was installed; the file wins)", k.piece.oid_text.c_str(), k.crc, k.file, live);
        ++g_totals.dropped_file;
        return false;
    }
    if (act == rm::Act::kNone) {  // the instance it was applied to, still holding the edit
        k.state = rm::StatusState(true, true, live, k.crc, k.has_file, k.file);
        return true;
    }
    ApplyOut o;
    const double t0 = NowMs();
    if (!ApplyPiece(go, k.piece, &o)) {
        k.state = "pending", k.obj = k.road = 0;
        k.last_event = "re-apply failed at " + o.fault;
        if (++k.fails >= rm::kMaxReapplyFails) {
            LOG("live_roads: persist: %s dropped after %d failed re-applies (%s)", k.piece.oid_text.c_str(), rm::kMaxReapplyFails, o.fault.c_str());
            ++g_totals.dropped_fails;
            return false;
        }
        return true;
    }
    // the instance as it is after the apply (SetSpline re-curves the same CRoad, rl01 §3; read again so a fresh instance is only
    // ever one the engine loaded, never this apply's own result)
    k.obj = go, k.road = R<uintptr_t>(go + kRoRoad), k.fails = 0, ++k.reapplies, ++g_totals.reapplies;
    if (o.waited) ++k.waits, ++g_totals.decoration_waits;
    if (o.regen == "forced") ++g_totals.forced;
    k.state = rm::StatusState(true, true, k.crc, k.crc, k.has_file, k.file);
    k.last_event = "re-applied after stream-in (regen " + o.regen + ")";
    LOG("live_roads: persist: re-applied %s after stream-in (stroke %lld, %u points, regen %s, %.2f ms)", k.piece.oid_text.c_str(), k.stroke,
        k.piece.Points(), o.regen.c_str(), NowMs() - t0);
    return true;
}

// f(type, CRoad) for every road the road manager holds (the roads of the loaded locations).
template <class F>
void ForEachRoad(uintptr_t rmgr, F f) {
    for (int t = 0; t < kRoadTypes; ++t) {
        const uintptr_t v = rmgr + kRmLists + static_cast<uintptr_t>(t) * 0x20;
        if (VecCount(v, 16) <= 0) continue;
        for (uintptr_t e = R<uintptr_t>(v), end = R<uintptr_t>(v + 8); e < end; e += 16) {
            const uintptr_t road = R<uintptr_t>(e);
            if (Plausible(road)) f(t, road);
        }
    }
}

// --- the asphalt of roads that are gone (live_roads_math.h) -----------------------------------------------------------------------
// Game thread, the location update: CGameStateRun::UpdateRender runs CRoadMeshManager::Update (which generates and sorts the meshes) and
// RenderUpdate later in the same frame on the same thread, so the lists are at rest here, and a mesh put into m_RoadsToDelete lives as long as
// one that SortRoads puts there: until the frames that may still draw it are done.
std::unordered_map<uint64_t, rm::GoneRoad> g_gone;  // by road id (= object map key)
unsigned long long g_meshesTaken = 0;

// Is a road of `ids` in the vector at `v` (elements of `elem` bytes, their CRoad* at `at`)?
template <class Set>
bool AnyRoadOf(uintptr_t v, size_t elem, size_t at, const Set& ids) {
    const long long n = VecCount(v, elem);
    const uintptr_t b = R<uintptr_t>(v);
    for (long long i = 0; i < n; ++i)
        if (ids.count(R<uint64_t>(R<uintptr_t>(b + static_cast<uintptr_t>(i) * elem + at) + kRdId))) return true;
    return false;
}

bool TakeSRoads(uintptr_t mm, uintptr_t to, size_t n, const char* take, size_t* gone) {
    __try {
        uint8_t* const first = *reinterpret_cast<uint8_t**>(mm + kMmRoads);
        uint8_t* const out = *reinterpret_cast<uint8_t**>(to + 8);
        *gone = rm::TakeElements(first, n, kSRoad, take, out);
        *reinterpret_cast<uint8_t**>(to + 8) = out + *gone * kSRoad;
        *reinterpret_cast<uint8_t**>(mm + kMmRoads + 8) = first + (n - *gone) * kSRoad;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// Takes the meshes of the roads `ids` out of the drawn ones. False = a list is not as expected, or a call faulted (`gone` then says how far it came).
bool TakeMeshes(uintptr_t mm, const std::unordered_set<uint64_t>& ids, size_t* gone) {
    *gone = 0;
    const long long n = VecCount(mm + kMmRoads, kSRoad);
    const uint32_t sw = R<uint32_t>(mm + kMmSwitch, 2);
    if (n < 0 || sw > 1) return false;
    const uintptr_t b = R<uintptr_t>(mm + kMmRoads), to = mm + kMmToDelete + sw * 0x20u;
    std::vector<char> take(static_cast<size_t>(n));
    size_t want = 0;
    for (size_t i = 0; i < take.size(); ++i) want += take[i] = ids.count(R<uint64_t>(R<uintptr_t>(b + i * kSRoad + kSRoadRoad) + kRdId)) != 0;
    if (!want) return true;
    long long cap = 0;
    const long long have = VecCount(to, kSRoad);
    if (have < 0 || !CallReserveSRoads(to, static_cast<size_t>(have) + want)) return false;
    if (VecCount(to, kSRoad, &cap) != have || cap < have + static_cast<long long>(want)) return false;
    return TakeSRoads(mm, to, take.size(), take.data(), gone);
}

void TakeGoneRoads() {
    if (g_gone.empty()) return;
    const uintptr_t rmgr = R<uintptr_t>(ExeAddress(kRoadManager)), mm = MeshManager();
    if (!rmgr || !mm) return g_gone.clear();  // (no world: its meshes went with it)
    std::unordered_map<uint64_t, std::pair<bool, bool>> held;  // id -> the CRoad that was to go is registered, another one is
    ForEachRoad(rmgr, [&held](int, uintptr_t road) {
        const auto g = g_gone.find(R<uint64_t>(road + kRdId));
        if (g != g_gone.end()) (road == g->second.road ? held[g->first].first : held[g->first].second) = true;
    });
    const bool quiet = VecCount(mm + kMmToGenerate, kVisibleInfo) == 0 && VecCount(mm + kMmToSort, kSortInfo) == 0 && !R<uint8_t>(mm + kMmRequested, 1) &&
                       R<uint8_t>(mm + kMmHandled) && !live_locations::Streaming();
    std::unordered_set<uint64_t> take;
    for (auto it = g_gone.begin(); it != g_gone.end();) {
        const auto h = held.find(it->first);
        const rm::GoneStep s = rm::StepGone(it->second, h != held.end() && h->second.first, h != held.end() && h->second.second, quiet);
        if (s == rm::GoneStep::kTake) take.insert(it->first);
        it = s == rm::GoneStep::kBack ? g_gone.erase(it) : std::next(it);
    }
    if (take.empty()) return;
    size_t gone = 0;
    const bool ok = TakeMeshes(mm, take, &gone);
    g_meshesTaken += gone;
    if (!ok) {
        LOG("live_roads: the meshes of %zu road(s) that are gone stay drawn: the mesh manager's lists are not as expected", take.size());
        return g_gone.clear();  // (not tried every frame)
    }
    if (gone) LOG("live_roads: %zu road mesh(es) of roads that are gone taken out", gone);
    // a mesh on its way (queued before the road went) comes into the list in a later frame: such a road is looked at again
    if (!AnyRoadOf(mm + kMmToGenerate, kVisibleInfo, 0, take) && !AnyRoadOf(mm + kMmToSort, kSortInfo, kSortInfoRoad, take))
        for (const uint64_t id : take) g_gone.erase(id);
}

// The m_Graphs entry of road type `hash` (0 = none).
uintptr_t GraphOf(uintptr_t mgr, uint32_t hash) {
    const long long n = VecCount(mgr, 8);
    if (n <= 0 || n > 64) return 0;
    const uintptr_t b = R<uintptr_t>(mgr);
    for (long long i = 0; i < n; ++i) {
        const uintptr_t g = R<uintptr_t>(b + static_cast<uintptr_t>(i) * 8);
        if (Plausible(g) && R<uint32_t>(g + rm::kGraphTypeHash) == hash) return g;
    }
    return 0;
}

// The loaded roads' edge ids follow the road graph: the engine looks a road's edge up when the road loads, so a graph loaded after it (`rl graph`,
// `world roads`, a settle's) leaves the old index in every loaded road: none (0xffff) in a road drawn live, another road's when edges moved. Done
// once per change of a graph instance (the manager keeps a new instance per load), at the point where the engine itself loads roads.
uintptr_t g_edgeGraphs[3] = {1, 1, 1};  // the graphs the edge ids were taken from (road, water, rail; 1 = not looked at yet)
unsigned long long g_edgesMoved = 0;

bool CallEdgeOfRoad(int type, uintptr_t road, uint16_t* out) {
    __try {
        *out = reinterpret_cast<uint16_t (*)(int, uintptr_t)>(ExeAddress(kEdgeOfRoad))(type, road);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool WriteEdge(uintptr_t road, uint16_t edge) {
    __try {
        *reinterpret_cast<volatile uint16_t*>(road + kRdEdge) = edge;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void FollowGraph() {
    const uintptr_t gm = R<uintptr_t>(ExeAddress(kRoadGraphManager)), rmgr = R<uintptr_t>(ExeAddress(kRoadManager));
    if (!gm || !rmgr) return;
    const uintptr_t now[3] = {GraphOf(gm, rm::kRoadTypeRoad), GraphOf(gm, rm::kRoadTypeWater), GraphOf(gm, rm::kRoadTypeRail)};
    if (!memcmp(now, g_edgeGraphs, sizeof now)) return;
    memcpy(g_edgeGraphs, now, sizeof now);
    const double t0 = NowMs();
    long long roads = 0, moved = 0;
    ForEachRoad(rmgr, [&roads, &moved](int t, uintptr_t road) {
        uint16_t edge = 0;
        if (!CallEdgeOfRoad(t, road, &edge)) return;
        ++roads;
        if (edge != R<uint16_t>(road + kRdEdge) && WriteEdge(road, edge)) ++moved;
    });
    g_edgesMoved += static_cast<unsigned long long>(moved);
    LOG("live_roads: a road graph was loaded: %lld of %lld loaded road(s) got another edge of it, %.2f ms", moved, roads, NowMs() - t0);
}

// kLocationUnload tick (game_jobs::AddTick): the edge ids after a graph load, the meshes of roads that are gone, the junctions' due second buffers, then up to 64 kept entries per
// frame, round robin.
void Tick() {
    FollowGraph();
    TakeGoneRoads();
    SecondWrites();
    const size_t n = std::min(g_kept.size(), rm::kChecksPerFrame);
    for (size_t i = 0; i < n && !g_kept.empty(); ++i) {
        if (g_cursor >= g_kept.size()) g_cursor = 0;
        const size_t at = g_cursor++;
        if (!WatchOne(g_kept[at])) {
            g_kept.erase(g_kept.begin() + static_cast<long long>(at));
            if (g_cursor > at) --g_cursor;
        }
    }
}

// kPostSim tick: the ground under the ends of the roads edited live. Where it is another one than the end's samples were taken on, the engine takes them
// again (live_roads_cache_math.h EndGround). Two reads per road and frame; rays only after the collision there changed.
void WatchEnds() {
    for (Kept& k : g_kept) {
        if (k.is_junction || !k.obj) continue;
        const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindByKey(k.key));
        const uintptr_t road = go && go == k.obj ? R<uintptr_t>(go + kRoRoad) : 0;
        if (!road || road != k.road) continue;  // (streamed out, or a new load WatchOne has not looked at yet)
        if (k.ground_crc != k.crc) k.ground[0] = k.ground[1] = {}, k.ground_crc = k.crc;
        rc::RoadView v;
        int moved = 0;
        for (const int e : {rc::kStart, rc::kEnd}) {
            const uint32_t n = k.piece.Points();
            if (n < rc::kEndPoints) break;
            float at[3] = {};  // the end segment's outer point: control point 1 / n - 2 of the world curve
            if (!Rd(R<uintptr_t>(road + kRdCurve) + static_cast<uintptr_t>(e == rc::kStart ? 1 : n - 2) * rm::kPointBytes, at, sizeof at)) break;
            rc::EndGround& g = k.ground[e == rc::kStart ? 0 : 1];
            if (!g.Look(live_terrain::CollisionPrint(at[0], at[2]))) continue;
            if (!v.n) v = ViewOfRoad(road);
            if (v.n < rc::kEndPoints) break;
            float from[rc::kGroundRays][3], y[rc::kGroundRays];
            rc::GroundPoints(v, e == rc::kEnd, from);
            for (int i = 0; i < rc::kGroundRays; ++i) {
                const float down[3] = {0.0f, -1.0f, 0.0f};
                float dist = 0;
                y[i] = editor_ops::TerrainRayNow(from[i], down, rc::kRayLength, &dist) ? from[i][1] - dist : NAN;
            }
            if (!g.Take(y)) continue;
            ++g_cache.ground;
            if (ResetEnd(R<uint64_t>(road + kRdId), e, "lies on other ground now")) moved |= e;
        }
        std::string how;
        const uintptr_t mm = moved ? MeshManager() : 0;
        const uint8_t yes = 1;
        if (mm && WantMesh(road, &how)) Wr(mm + kMmRequested, &yes, 1);  // (RequestRoadRegeneration 0x140511560)
    }
}

void EnsureTick() {
    static std::once_flag once;  // the watcher (persistence, the edge ids after a graph load, the meshes of roads that are gone), from the first use on
    std::call_once(once, [] {
        g_tick_ok = game_jobs::AddTick(game_jobs::kLocationUnload, &Tick);
        if (!g_tick_ok) LOG("live_roads: no free tick slot at the location-update point: edits are not re-applied on stream-in");
        if (!game_jobs::AddTick(game_jobs::kPostSim, &WatchEnds)) LOG("live_roads: no free tick slot after the physics step: road ends keep the ground they first lay on");
    });
}

std::string KeptJson(const Kept& k) {
    if (k.is_junction) {
        const jm::Junction& q = k.junction;
        return "{\"oid\":" + Q(q.oid_text) + ",\"kind\":\"junction\",\"name\":" + Q(q.name) + ",\"loc\":" + Q(q.loc) + ",\"model\":" + Q(q.model) +
               ",\"key\":\"" + Hex(k.key, 16) + "\",\"stroke\":" + I(k.stroke) + ",\"show\":" + B(q.show) + ",\"bones\":" + I(q.Bones()) +
               ",\"state\":" + Q(k.state) + ",\"kept\":" + Crc(k.crc) + ",\"file\":" + (k.has_file ? Crc(k.file) : "null") + ",\"applies\":" +
               I(k.applies) + ",\"reapplies\":" + I(k.reapplies) + ",\"fails\":" + I(k.fails) + ",\"obj\":" + Ptr(k.obj) + ",\"last_event\":" +
               Q(k.last_event) + "}";
    }
    std::string o = "{\"oid\":" + Q(k.piece.oid_text) + ",\"kind\":\"road\",\"name\":" + Q(k.piece.name) + ",\"loc\":" + Q(k.piece.loc) + ",\"key\":\"" +
                    Hex(k.key, 16) + "\",\"stroke\":" + I(k.stroke) + ",\"n\":" + I(k.piece.Points()) + ",\"state\":" + Q(k.state) +
                    ",\"kept\":" + Crc(k.crc) + ",\"file\":" + (k.has_file ? Crc(k.file) : "null") + ",\"base_match\":" +
                    (k.base_checked ? B(k.base_match) : "null") + ",\"applies\":" + I(k.applies) + ",\"reapplies\":" + I(k.reapplies) +
                    ",\"fails\":" + I(k.fails) + ",\"decoration_waits\":" + I(k.waits) + ",\"obj\":" + Ptr(k.obj) + ",\"last_event\":" +
                    Q(k.last_event) + "}";
    return o;
}

std::string TotalsJson() {
    const Totals& t = g_totals;
    return "\"totals\":{\"sets\":" + I(t.sets) + ",\"applied\":" + I(t.applied) + ",\"refused\":" + I(t.refused) + ",\"reapplies\":" +
           I(t.reapplies) + ",\"dropped_file\":" + I(t.dropped_file) + ",\"dropped_synced\":" + I(t.dropped_synced) + ",\"dropped_fails\":" + I(t.dropped_fails) + ",\"dropped_class\":" +
           I(t.dropped_class) + ",\"evicted\":" + I(t.evicted) + ",\"decoration_waits\":" + I(t.decoration_waits) + ",\"forced\":" +
           I(t.forced) + ",\"junction_applied\":" + I(g_jt.applied) + ",\"junction_refused\":" + I(g_jt.refused) + ",\"junction_moved\":" +
           I(g_jt.moved) + ",\"junction_hidden\":" + I(g_jt.hidden) + ",\"junction_shown\":" + I(g_jt.shown) + ",\"junction_reapplies\":" +
           I(g_jt.reapplies) + ",\"junction_second_writes\":" + I(g_jt.second_writes) + ",\"junction_second_superseded\":" +
           I(g_jt.second_superseded) + ",\"junction_second_lost\":" + I(g_jt.second_lost) + "},\"watcher\":" + B(g_tick_ok) +
           ",\"edges_followed\":" + I(static_cast<long long>(g_edgesMoved)) + ",\"meshes_taken\":" + I(static_cast<long long>(g_meshesTaken)) +
           ",\"junction_frame_tick\":" + B(g_jframe_tick) + ",\"junction_pending\":" + I(static_cast<long long>(g_jpending.size())) +
           ",\"bytes\":" + I(static_cast<long long>(KeptBytes())) + "," + EndCachesJson();
}

// --- jobs (game thread, kLocationUnload) ------------------------------------------------------------------------------------------
// The junction entries of a piece file (after its pieces, in the same job): rows appended to `applied` / `refused`.
void SetJunctions(const jm::Junctions& js, long long stroke, bool on, std::string* applied, std::string* refused) {
    for (const jm::Junction& q : js.items) {
        auto refuse = [&](const std::string& reason) {
            *refused += (refused->empty() ? "" : ",") + std::string("{\"oid\":") + Q(q.oid_text) + ",\"kind\":\"junction\",\"reason\":" + Q(reason) + "}";
            ++g_totals.refused, ++g_jt.refused;
        };
        if (!on) {
            refuse("off");
            continue;
        }
        const uint32_t kept_if_unloaded = q.show ? q.Crc() : (q.has_file_crc ? q.file_crc : 0);  // a hide keeps the pose it had
        std::string cls;
        const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindLoaded(q.oid, &cls));
        if (!go) {
            KeepJunction(q, stroke, 0, kept_if_unloaded, "kept for its stream-in (stroke " + std::to_string(stroke) + ")");
            refuse("not_loaded");
            continue;
        }
        JLive live;
        const bool read = ReadJunction(go, &live);
        if (!live.junction) {
            refuse("not_junction:" + cls);
            continue;
        }
        if (read && !live.Ready()) {
            KeepJunction(q, stroke, 0, kept_if_unloaded, "kept until it is inited (stroke " + std::to_string(stroke) + ")");
            refuse("not_ready");
            continue;
        }
        if (!read || !live.LayoutOk()) {
            refuse(read ? "palette_layout" : "not_ready");
            continue;
        }
        if (q.show && q.Bones() != live.joints) {
            refuse("bone_count:" + std::to_string(q.Bones()) + "!=" + std::to_string(live.joints));
            continue;
        }
        const Kept* prev = FindKept(q.oid);
        const bool we_hid = prev && prev->is_junction && !prev->junction.show;
        const uint64_t key = R<uint64_t>(go + kGoId, KeyOf(q.oid));
        std::string fault, did;
        if (!ApplyJunction(go, live, q, key, we_hid, &fault, &did)) {
            LOG("live_roads: rl set junction %s: fault at %s", q.oid_text.c_str(), fault.c_str());
            refuse("fault:" + fault);
            continue;
        }
        KeepJunction(q, stroke, go, q.show ? q.Crc() : live.LiveCrc(), did + " (stroke " + std::to_string(stroke) + ")");
        ++g_jt.applied;
        *applied += (applied->empty() ? "" : ",") + std::string("{\"oid\":") + Q(q.oid_text) + ",\"kind\":\"junction\",\"bones\":" +
                    I(q.show ? q.Bones() : live.joints) + ",\"show\":" + B(q.show) + ",\"did\":" + Q(did) + "}";
    }
}

std::string SetJob(const rm::Pieces& ps, const jm::Junctions& js, bool junctions_on) {
    const double t0 = NowMs();
    std::string applied, refused;
    ++g_totals.sets;
    for (const rm::Piece& p : ps.pieces) {
        auto refuse = [&](const std::string& reason) {
            refused += (refused.empty() ? "" : ",") + std::string("{\"oid\":") + Q(p.oid_text) + ",\"reason\":" + Q(reason) + "}";
            ++g_totals.refused;
        };
        if (p.Points() < rm::kMinPoints) {
            refuse("bad_points");
            continue;
        }
        std::string cls;
        const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindLoaded(p.oid, &cls));
        const Ready ready = go ? Check(go) : Ready::kGone;
        if (ready == Ready::kNotRoad) {
            LOG("live_roads: rl set %s refused: class %s is not CRoadObject", p.oid_text.c_str(), cls.c_str());
            refuse("not_road");
            continue;
        }
        if (ready != Ready::kReady) {
            Keep(p, ps.stroke, 0, 0, nullptr);
            refuse("not_loaded");
            continue;
        }
        uint32_t pre = 0, n0 = 0;
        LiveCrc(go, &pre, &n0);
        ApplyOut o;
        if (!ApplyPiece(go, p, &o)) {
            LOG("live_roads: rl set %s: fault at %s (%u points)", p.oid_text.c_str(), o.fault.c_str(), p.Points());
            refuse("fault:" + o.fault);
            continue;
        }
        Keep(p, ps.stroke, go, pre, &o);
        ++g_totals.applied;
        if (o.waited) ++g_totals.decoration_waits;
        if (o.regen == "forced") ++g_totals.forced;
        if (!g_logged_first) {
            g_logged_first = true;
            LOG("live_roads: first live road edit: %s (%u points, regen %s)", p.oid_text.c_str(), p.Points(), o.regen.c_str());
        }
        applied += (applied.empty() ? "" : ",") + std::string("{\"oid\":") + Q(p.oid_text) + ",\"n\":" + I(p.Points()) + ",\"regen\":" +
                   Q(o.regen) + "}";
    }
    SetJunctions(js, ps.stroke, junctions_on, &applied, &refused);  // RL-9: the arms' fades above, their junction models now
    return "{\"ok\":true,\"stroke\":" + I(ps.stroke) + ",\"applied\":[" + applied + "],\"refused\":[" + refused + "],\"ms\":" +
           F(NowMs() - t0, "%.3f") + "}";
}

std::string StatusJob(const std::vector<std::pair<std::string, uint64_t>>& want) {
    std::vector<std::pair<std::string, uint64_t>> list = want;
    if (list.empty())
        for (const auto& k : g_kept) list.emplace_back(k.Text(), k.oid);
    std::string o = "{\"ok\":true";
    for (const auto& w : list) {
        const Kept* k = FindKept(w.second);
        const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindByKey(k ? k->key : KeyOf(w.second)));
        if ((k && k->is_junction) || (!k && IsJunctionObject(go))) {  // RL-9
            JLive l;
            const bool loaded = go && ReadJunction(go, &l) && l.Ready();
            const uint32_t live = loaded ? l.LiveCrc() : 0;
            o += "," + Q(w.first) + ":{\"kind\":\"junction\",\"live\":" + (loaded ? Crc(live) : "null") + ",\"equal\":" +
                 (loaded ? B(l.BuffersEqual()) : "null") + ",\"hidden\":" + (loaded ? B(l.Hidden()) : "null") + ",\"kept\":" +
                 (k ? Crc(k->crc) : "null") + ",\"state\":\"" +
                 (go && !loaded && IsJunctionObject(go) ? "loading" : rm::StatusState(loaded, k != nullptr, live, k ? k->crc : 0, k && k->has_file, k ? k->file : 0)) +
                 "\"}";
            continue;
        }
        uint32_t live = 0, n = 0;
        const bool loaded = go && Check(go) == Ready::kReady && LiveCrc(go, &live, &n);
        o += "," + Q(w.first) + ":{\"kind\":\"road\",\"live\":" + (loaded ? Crc(live) : "null") + ",\"kept\":" + (k ? Crc(k->crc) : "null") + ",\"state\":\"" +
             rm::StatusState(loaded, k != nullptr, live, k ? k->crc : 0, k && k->has_file, k ? k->file : 0) + "\"}";
    }
    return o + "}";
}

std::string ForgetJob(uint64_t oid, bool all) {
    size_t n = 0;
    if (all) {
        n = g_kept.size();
        g_kept.clear();
    } else {
        for (size_t i = 0; i < g_kept.size(); ++i) {
            if (g_kept[i].oid == oid) {
                g_kept.erase(g_kept.begin() + static_cast<long long>(i));
                n = 1;
                break;
            }
        }
    }
    g_cursor = 0;
    return "{\"ok\":true,\"forgot\":" + I(static_cast<long long>(n)) + ",\"kept\":" + I(static_cast<long long>(g_kept.size())) + "}";
}

std::string PersistListJob() {
    std::string o = "{\"ok\":true,\"n\":" + I(static_cast<long long>(g_kept.size())) + ",\"kept\":[";
    for (size_t i = 0; i < g_kept.size(); ++i) o += (i ? "," : "") + KeptJson(g_kept[i]);
    return o + "]," + TotalsJson() + "}";
}

// A terrain ray-cast cache's entry for `id` (FindCacheNode): the six interpolators' resolution, sample count and values (terrain height
// - curve height along the end segment, t 0..1; at most 65 each), or null.
std::string CacheJson(uintptr_t table, uint64_t id) {
    const uintptr_t node = FindCacheNode(table, id);
    if (!node) return "null";
    std::string res = "[", samples = "[", values = "[";
    for (int k = 0; k < rc::kInterpolators; ++k) {
        const uintptr_t ip = node + kNodeValue + static_cast<uintptr_t>(k) * kInterp;
        const long long n = VecCount(ip, sizeof(float));
        res += (k ? "," : "") + F(R<float>(ip + rc::kInterpResolution), "%.3g");
        samples += (k ? "," : "") + I(n);
        std::vector<float> v(n > 0 ? static_cast<size_t>(std::min<long long>(n, 65)) : 0);
        if (!v.empty() && !Rd(R<uintptr_t>(ip), v.data(), v.size() * sizeof(float))) v.clear();
        values += (k ? "," : "") + Fs(v.data(), static_cast<int>(v.size()), "%.3f");
    }
    return "{\"resolution\":" + res + "],\"samples\":" + samples + "],\"values\":" + values + "]}";
}

std::string ProbeJob(uint64_t oid, const std::string& oid_text) {
    std::string cls;
    const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindLoaded(oid, &cls));
    if (!go) return "{\"ok\":true,\"found\":false,\"oid\":" + Q(oid_text) + "}";
    const uint64_t key = R<uint64_t>(go + kGoId);
    const uintptr_t info = R<uintptr_t>(go + kGoOwner);
    const uint8_t gf = R<uint8_t>(go + kGoFlags), gf2 = R<uint8_t>(go + kGoFlags2);
    std::string o = "{\"ok\":true,\"found\":true,\"oid\":" + Q(oid_text) + ",\"oid_raw\":\"" + Hex(key, 16) + "\",\"ud\":" +
                    I(pm::UserDataOfKey(key)) + ",\"cls\":" + Q(cls) + ",\"is_road_object\":" +
                    B(R<uintptr_t>(go) == ExeAddress(kRoadObjectVtable)) + ",\"loc\":" + Q(info ? Str(R<uintptr_t>(info + kLocTitle)) : "") +
                    ",\"inited\":" + B(gf & 0x10) + ",\"being_deleted\":" + B(gf & 0x80) + ",\"destructed\":" + B(gf2 & 0x02);
    if (IsJunctionObject(go)) {  // RL-9: the junction model's live state
        const Kept* k = FindKept(oid);
        return o + JunctionProbeJson(go) + ",\"kept\":" + (k ? KeptJson(*k) : std::string("null")) + "}";
    }
    if (R<uintptr_t>(go) != ExeAddress(kRoadObjectVtable)) return o + "}";
    // CRoadObject
    const uint8_t rf = R<uint8_t>(go + kRoFlags);
    float world[16] = {};
    Rd(go + kRoWorld, world, sizeof world);
    long long cap = 0;
    const long long n = VecCount(go + kRoSpline, rm::kPointBytes, &cap);
    std::vector<float> pts(n > 0 ? static_cast<size_t>(n) * 4 : 0);
    if (n > 0) Rd(R<uintptr_t>(go + kRoSpline), pts.data(), pts.size() * 4);
    uint32_t crc = 0, cn = 0;
    const bool has_crc = LiveCrc(go, &crc, &cn);
    const uintptr_t road = R<uintptr_t>(go + kRoRoad), pn = R<uintptr_t>(go + kRoRoad + 8);
    std::string sp = "[";
    for (long long i = 0; i < n && i < static_cast<long long>(kMaxProbePoints); ++i) sp += (i ? "," : "") + Fs(&pts[static_cast<size_t>(i) * 4], 4);
    sp += "]";
    o += ",\"object\":{\"valid_spline\":" + B(rf & 1) + ",\"added\":" + B(rf & 2) + ",\"start_active\":" + B(rf & 4) + ",\"end_active\":" +
         B(rf & 8) + ",\"traverse\":" + I(R<uint8_t>(go + kRoTraverse)) + ",\"road_type\":" + I(R<uint8_t>(go + kRoType)) + ",\"sort_bias\":" +
         I(R<int32_t>(go + kRoSortBias)) + ",\"visual\":" + I(R<int32_t>(go + kRoVisual)) + ",\"material\":" + I(R<int32_t>(go + kRoMaterial)) +
         ",\"decoration_set\":" + I(R<int32_t>(go + kRoDecoSet)) + ",\"decoration_seed\":" + I(R<int32_t>(go + kRoDecoSeed)) +
         ",\"world\":" + Fs(world, 16) + ",\"spline_n\":" + I(n) + ",\"spline_cap\":" + I(cap) + ",\"spline\":" + sp + ",\"crc\":" +
         (has_crc ? Crc(crc) : "null") + ",\"road\":" + Ptr(road) + ",\"road_uses\":" + (pn ? I(R<int32_t>(pn + 8)) : "null") + "}";
    if (!Plausible(road)) return o + "}";
    // CRoad
    float box[6] = {}, fade[2] = {}, ends[2] = {};
    Rd(road + kRdBox, box, sizeof box);
    Rd(road + kRdCutLow, fade, sizeof fade);
    Rd(road + kRdFwdEnd, ends, sizeof ends);
    const uint8_t bits = R<uint8_t>(road + kRdBits);
    const uint64_t rid = R<uint64_t>(road + kRdId);
    const long long cnum = VecCount(road + kRdCurve, rm::kPointBytes);
    std::vector<float> curve(cnum > 0 ? static_cast<size_t>(cnum) * 4 : 0);
    if (cnum > 0) Rd(R<uintptr_t>(road + kRdCurve), curve.data(), curve.size() * 4);
    // the world curve recomputed as CRoadObject::GetSplineInWorldCoordinates (0x140494db0) does: p' = y row1 + x row0 + z row2 + row3, a kept
    double err = cnum == n ? 0.0 : -1.0;
    bool bitwise = cnum == n;
    for (long long i = 0; cnum == n && i < n; ++i) {
        const float* l = &pts[static_cast<size_t>(i) * 4];
        const float* w = &curve[static_cast<size_t>(i) * 4];
        for (int c = 0; c < 3; ++c) {
            const float v = world[4 + c] * l[1] + world[c] * l[0] + world[8 + c] * l[2] + world[12 + c];
            err = std::max(err, static_cast<double>(std::fabs(v - w[c])));
            bitwise &= memcmp(&v, &w[c], 4) == 0;
        }
        bitwise &= memcmp(&l[3], &w[3], 4) == 0;
    }
    std::string arrays = "{";
    for (int i = 0; i < rm::kArrayCount; ++i)
        arrays += (i ? "," : "") + std::string("\"") + rm::kArrays[i].name + "\":" + I(VecCount(road + rm::kArrays[i].road_offset, rm::kArrays[i].elem));
    arrays += "}";
    o += ",\"road\":{\"radius\":" + F(R<float>(road + kRdRadius)) + ",\"runoff\":" + F(R<float>(road + kRdRunoff)) + ",\"curve_n\":" + I(cnum) +
         ",\"curve_first\":" + (cnum > 0 ? Fs(&curve[0], 4) : "null") + ",\"curve_last\":" +
         (cnum > 0 ? Fs(&curve[static_cast<size_t>(cnum - 1) * 4], 4) : "null") + ",\"world_curve_err\":" + F(err, "%.6g") +
         ",\"world_curve_bitwise\":" + B(bitwise) + ",\"material\":" + I(R<int32_t>(road + kRdMaterial)) + ",\"visual\":" +
         I(R<int32_t>(road + kRdVisual)) + ",\"tessellation\":" + I(R<int32_t>(road + kRdTess)) + ",\"lanes\":" + I(R<uint32_t>(road + kRdLanes)) +
         ",\"lane_width\":" + F(R<float>(road + kRdLaneWidth)) + ",\"edge\":" + I(R<uint16_t>(road + kRdEdge)) + ",\"fade\":" + Fs(fade, 2) +
         ",\"valid_status\":" + I(R<int32_t>(road + kRdValid)) + ",\"box\":" + Fs(box, 6, "%.2f") + ",\"id\":\"" + Hex(rid, 16) +
         "\",\"id_is_key\":" + B(rid == key) + ",\"visible\":" + B(bits & 1) + ",\"fwd_end_cached\":" + B(bits & 2) +
         ",\"bwd_end_cached\":" + B(bits & 4) + ",\"ends\":" + Fs(ends, 2) + ",\"type\":" + I(R<uint8_t>(road + kRdType)) + ",\"traverse\":" +
         I(R<uint8_t>(road + kRdTraverse)) + ",\"speed_limit\":" + I(R<int32_t>(road + kRdSpeed)) + ",\"traffic_flags\":" +
         I(R<uint16_t>(road + kRdTraffic)) + ",\"length\":" + F(R<float>(road + kRdLength), "%.3f") + ",\"traffic_interval\":" +
         F(R<float>(road + kRdInterval)) + ",\"sort_bias\":" + I(R<int32_t>(road + kRdSortBias)) + ",\"arrays\":" + arrays + ",\"tex_coord\":" +
         I(VecCount(road + kRdTexCoord, 4)) + ",\"physics\":" + Ptr(R<uintptr_t>(road + kRdPhysics)) + "}";
    // road manager lists
    const uintptr_t mgr = R<uintptr_t>(ExeAddress(kRoadManager));
    bool in_type = false, in_ids = false;
    const uint8_t type = R<uint8_t>(road + kRdType);
    if (mgr && type < kRoadTypes) {
        const uintptr_t v = mgr + kRmLists + type * 0x20u;
        if (VecCount(v, 16) > 0)
            for (uintptr_t e = R<uintptr_t>(v), end = R<uintptr_t>(v + 8); e < end && !in_type; e += 16) in_type = R<uintptr_t>(e) == road;
        if (VecCount(mgr + kRmIdMap, 16) > 0)
            for (uintptr_t e = R<uintptr_t>(mgr + kRmIdMap), end = R<uintptr_t>(mgr + kRmIdMap + 8); e < end && !in_ids; e += 16)
                in_ids = R<uintptr_t>(e + 8) == road && R<uint64_t>(e) == rid;
    }
    o += ",\"manager\":{\"type_list\":" + B(in_type) + ",\"id_map\":" + B(in_ids) + "}";
    // mesh manager
    if (const uintptr_t mm = MeshManager()) {
        long long idx = -1;
        const uintptr_t s = MeshEntry(road, &idx);
        bool queued = false;
        if (VecCount(mm + kMmToGenerate, kVisibleInfo) > 0)
            for (uintptr_t e = R<uintptr_t>(mm + kMmToGenerate), end = R<uintptr_t>(mm + kMmToGenerate + 8); e < end && !queued; e += kVisibleInfo)
                queued = R<uintptr_t>(e) == road;
        float last[3] = {};
        Rd(mm + kMmLastPos, last, sizeof last);
        std::string entry = "null";
        if (s) {
            const float sq = R<float>(s + kSRoadSq);
            entry = "{\"index\":" + I(idx) + ",\"render_block\":" + Ptr(R<uintptr_t>(s)) + ",\"sort_weight\":" + I(R<uint32_t>(s + kSRoadWeight)) +
                    ",\"sq_when_generated\":" + F(sq, "%.1f") + ",\"would_force\":" + B(rm::NeedsForcedRegen(true, sq)) + "}";
        }
        o += ",\"mesh\":{\"roads\":" + I(VecCount(mm + kMmRoads, kSRoad)) + ",\"to_generate\":" + I(VecCount(mm + kMmToGenerate, kVisibleInfo)) +
             ",\"to_delete\":[" + I(VecCount(mm + kMmToDelete, kSRoad)) + "," + I(VecCount(mm + kMmToDelete + 0x20, kSRoad)) + "],\"queued\":" +
             B(queued) + ",\"regen_requested\":" + B(R<uint8_t>(mm + kMmRequested)) + ",\"handled\":" + B(R<uint8_t>(mm + kMmHandled)) +
             ",\"max_distance\":" + F(R<float>(mm + kMmMaxDistance), "%.1f") + ",\"last_update_pos\":" + Fs(last, 3, "%.1f") + ",\"entry\":" +
             entry + ",\"start_cache\":" + CacheJson(mm + kMmStartCache, rid) + ",\"end_cache\":" + CacheJson(mm + kMmEndCache, rid) + "}";
    }
    // decoration manager
    const uintptr_t m = ManagedEntry(go);
    const uintptr_t task = m ? R<uintptr_t>(m + kManagedTask) : 0;
    o += ",\"decoration\":{\"managed\":" + B(m != 0) + ",\"spawner\":" + B(m && R<uintptr_t>(m + kManagedSpawner)) + ",\"task\":\"" +
         (!task ? "none" : R<uint32_t>(task, 1) ? "done" : "running") + "\"}";
    float cam[3];
    if (CameraPos(cam)) o += ",\"cam\":" + Fs(cam, 3, "%.1f") + ",\"dist\":" + F(BoxDistance(box, cam), "%.1f");
    const Kept* k = FindKept(oid);
    return o + ",\"kept\":" + (k ? KeptJson(*k) : "null") + "}";
}

std::string ListJob(double radius) {
    float cam[3];
    if (!CameraPos(cam)) return Error("no active camera");
    const uintptr_t mgr = R<uintptr_t>(ExeAddress(kRoadManager));
    if (!mgr) return Error("no road manager (world not loaded)");
    struct Row {
        double dist;
        uintptr_t road;
    };
    std::vector<Row> rows;
    long long total = 0;
    ForEachRoad(mgr, [&](int, uintptr_t road) {
        ++total;
        float box[6];
        if (!Rd(road + kRdBox, box, sizeof box)) return;
        const double d = BoxDistance(box, cam);
        if (d <= radius) rows.push_back({d, road});
    });
    std::sort(rows.begin(), rows.end(), [](const Row& a, const Row& b) { return a.dist < b.dist; });
    std::string o = "{\"ok\":true,\"cam\":" + Fs(cam, 3, "%.1f") + ",\"radius\":" + F(radius, "%.0f") + ",\"total\":" + I(total) + ",\"n\":" +
                    I(static_cast<long long>(rows.size())) + ",\"roads\":[";
    for (size_t i = 0; i < rows.size() && i < kMaxListRoads; ++i) {
        const uintptr_t road = rows[i].road;
        const uint64_t id = R<uint64_t>(road + kRdId);
        float box[6] = {};
        Rd(road + kRdBox, box, sizeof box);
        o += (i ? "," : "") + std::string("{\"oid\":") + Q(OidText(id)) + ",\"type\":" + I(R<uint8_t>(road + kRdType)) + ",\"n\":" +
             I(VecCount(road + kRdCurve, rm::kPointBytes)) + ",\"length\":" + F(R<float>(road + kRdLength), "%.1f") + ",\"edge\":" +
             I(R<uint16_t>(road + kRdEdge)) + ",\"dist\":" + F(rows[i].dist, "%.1f") + ",\"box\":" + Fs(box, 6, "%.1f") + "}";
    }
    return o + "],\"truncated\":" + B(rows.size() > kMaxListRoads) + "}";
}

std::string RunJob(const char* what, game_jobs::Job job) { return game_jobs::Run(game_jobs::kLocationUnload, what, std::move(job), 3000); }

// --- RL-6 road pick (game thread, location-update point: the road lists only change there) ----------------------------------------
// The engine's nearest road per pickable type; across the types the one nearest relative to its half width there wins.
bool PickRoadNow(const float pos[3], float max_dist, RoadHit* out, uintptr_t* road_out) {
    *out = RoadHit{};
    *road_out = 0;
    const uintptr_t mgr = R<uintptr_t>(ExeAddress(kRoadManager));
    if (!mgr) return false;
    alignas(16) const float at[4] = {pos[0], pos[1], pos[2], 0.0f};
    float best = 1e30f;
    for (const int type : kPickTypes) {
        alignas(16) float pt[4] = {};
        float t = 0, radius = 0;
        uintptr_t road = 0;
        if (!CallClosestRoad(mgr, type, at, max_dist, pt, &t, &road) || !Plausible(road)) continue;
        if (!CallRadiusAt(road, t, &radius) || !std::isfinite(radius)) radius = R<float>(road + kRdRadius);
        const float d = std::sqrt((pt[0] - at[0]) * (pt[0] - at[0]) + (pt[1] - at[1]) * (pt[1] - at[1]) + (pt[2] - at[2]) * (pt[2] - at[2]));
        const float score = rh::PickScore(d, radius);
        if (!std::isfinite(d) || score >= best) continue;
        best = score;
        out->found = true, out->type = type, out->dist = d, out->radius = radius, out->t = t;
        memcpy(out->point, pt, sizeof out->point);
        *road_out = road;
    }
    if (!out->found) return true;
    const uint64_t key = R<uint64_t>(*road_out + kRdId);
    out->oid = OidText(key);
    out->points = static_cast<unsigned>(std::max(0ll, VecCount(*road_out + kRdCurve, rm::kPointBytes)));
    out->hit = rh::PickAccept(out->dist, out->radius);
    const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindByKey(key));
    const uintptr_t info = go ? R<uintptr_t>(go + kGoOwner) : 0;
    if (info) out->loc = Str(R<uintptr_t>(info + kLocTitle));
    return true;
}

std::string PickJson(const RoadHit& h, uintptr_t road) {
    if (!h.found) return "\"found\":false,\"hit\":false";
    const uint64_t key = R<uint64_t>(road + kRdId);
    const uintptr_t go = reinterpret_cast<uintptr_t>(live_objects::FindByKey(key));
    return "\"found\":true,\"hit\":" + B(h.hit) + ",\"oid\":" + Q(h.oid) + ",\"key\":\"" + Hex(key, 16) + "\",\"loc\":" + Q(h.loc) + ",\"type\":" +
           I(h.type) + ",\"dist\":" + F(h.dist, "%.3f") + ",\"radius\":" + F(h.radius, "%.3f") + ",\"t\":" + F(h.t, "%.4f") + ",\"point\":" +
           Fs(h.point, 3, "%.3f") + ",\"n\":" + I(h.points) + ",\"road_object\":" + B(go && R<uintptr_t>(go) == ExeAddress(kRoadObjectVtable));
}

std::string PickCommand(const std::vector<std::string>& a) {
    const char* usage = "usage: rl pick X Y Z [MAXDIST] (world; MAXDIST 1..200 m, default 40) | rl pick U V (screen 0..1, the LD click path)";
    std::vector<double> v;
    for (size_t i = 2; i < a.size(); ++i) {
        double d = 0;
        if (!lm::ParseNum(a[i], &d)) return Error(usage);
        v.push_back(d);
    }
    if (v.size() == 2) {  // the click path: what a mouse-mode click at U V selects
        if (v[0] < 0 || v[0] > 1 || v[1] < 0 || v[1] > 1) return Error(usage);
        const std::string pick = live_objects::Handle({"pick", a[2], a[3]});
        std::string kind;
        float pos[3] = {};
        bool ok = false, hit = false;
        if (!sel::JsonBool(pick, "ok", &ok) || !ok) return pick;
        if (!sel::JsonBool(pick, "hit", &hit) || !hit) return "{\"ok\":true,\"pick\":\"none\",\"road\":null,\"under\":null}";
        sel::JsonString(pick, "kind", &kind);
        sel::JsonFloats(pick, "pos", 3, pos);
        const ClickRoad c = RoadOfClick(pick);
        auto road = [&c](bool on) {
            return on ? "{\"hit\":true,\"oid\":" + Q(c.road.oid) + ",\"loc\":" + Q(c.road.loc) + ",\"dist\":" + F(c.road.dist, "%.3f") +
                            ",\"radius\":" + F(c.road.radius, "%.3f") + ",\"type\":" + I(c.road.type) + ",\"ground\":" + Fs(c.pos, 3, "%.3f") + "}"
                      : std::string("null");
        };
        return "{\"ok\":true,\"pick\":" + Q(kind) + ",\"pos\":" + Fs(pos, 3, "%.3f") + ",\"road\":" + road(c.on) + ",\"under\":" +
               road(c.under) + (c.why.empty() ? "" : ",\"note\":" + Q(c.why)) + "}";
    }
    if (v.size() != 3 && v.size() != 4) return Error(usage);
    const float pos[3] = {static_cast<float>(v[0]), static_cast<float>(v[1]), static_cast<float>(v[2])};
    const float reach = v.size() == 4 ? static_cast<float>(v[3]) : rh::kPickReach;
    if (!(reach >= 1 && reach <= 200)) return Error(usage);
    return RunJob("rl pick", [pos, reach] {
        RoadHit h;
        uintptr_t road = 0;
        if (!PickRoadNow(pos, reach, &h, &road)) return Error("no road manager (world not loaded)");
        return "{\"ok\":true,\"pos\":" + Fs(pos, 3, "%.3f") + "," + PickJson(h, road) + "}";
    });
}

// --- RL-7b: one road graph file (game thread, location-update point) -----------------------------------------------------------------
// Safe point (build/reports/rl47-lag.md §4, rl01-dll.md §2): the only user of the pathfind states CreateResource frees and re-allocates is
// CRoadGraphManager::Update in RunAIThread1, started after the location update; RunAIThread2 is joined at the frame start; the on-road
// service and the ambient spawner are joined before physics. Readers holding the old SRoadGraph* (CTrainRoute, traffic) keep valid
// memory: world_reload's release hooks keep every replaced instance ([world_reload] roads_keep_old=1, checked first).
struct GraphLoad {
    std::shared_ptr<std::vector<uint8_t>> bytes;
    std::string sha1, path;
};
std::vector<std::shared_ptr<std::vector<uint8_t>>> g_graphBuffers;  // game thread: a loaded instance still points into these
unsigned g_graphLoads = 0;

const char* const kGraphPending = "{\"ok\":false,\"pending\":true,\"error\":\"a road graph load of the streamer is pending\"}";

bool GraphOn() { return config::GateOn(config::Gate::kLiveRoadsGraph); }

std::string GraphJob(const GraphLoad& L, int waited) {
    const double t0 = NowMs();
    const uintptr_t mgr = R<uintptr_t>(ExeAddress(kRoadGraphManager));
    if (!mgr) return Error("no road graph manager (world not loaded)");
    if (R<int32_t>(mgr + kGmRequest, 1) != 0) return kGraphPending;
    std::string why;
    if (!world_reload::RoadGraphKeepsOld(&why)) return Error(why);
    const uint8_t* data = L.bytes->data();
    const size_t size = L.bytes->size();
    const uintptr_t lo = reinterpret_cast<uintptr_t>(data);
    const uintptr_t ctx = R<uintptr_t>(mgr + kGmAdf);
    uint32_t count = 0;
    if (!Plausible(ctx) || !CallAdfCount(ctx, data, size, &count)) return Error("fault reading the file's ADF header");
    std::vector<rm::AdfInstance> inst;
    for (uint32_t i = 0; i < count && i < 64; ++i) {
        alignas(16) uint8_t info[kAiBytes] = {};
        int err = 0;
        if (!CallAdfInfo(ctx, data, size, i, info, &err)) return Error("fault reading the file's ADF instance table");
        rm::AdfInstance a;
        memcpy(&a.type, info + kAiType, 4);
        a.known = err == 0;
        uintptr_t at = 0;
        uint32_t isize = 0;
        memcpy(&at, info + kAiData, 8);
        memcpy(&isize, info + kAiSize, 4);
        if (a.type == rm::kAdfRoadGraph && a.known && at >= lo && at + rm::kGraphTypeHash + 4 <= lo + size && isize >= rm::kGraphBytes)
            memcpy(&a.road_type, reinterpret_cast<const void*>(at + rm::kGraphTypeHash), 4);
        inst.push_back(a);
    }
    const std::string problem = count > 64 ? std::string("more than 64 ADF instances") : rm::RoadGraphFileProblem(inst);
    if (!problem.empty()) return Error("not a road graph file: " + problem);
    const uintptr_t old_graph = GraphOf(mgr, rm::kRoadTypeRoad), old_extra = R<uintptr_t>(mgr + kGmExtraInfo);
    int ret = 0;
    if (!CallCreateResource(mgr, data, static_cast<uint32_t>(size), &ret)) {
        LOG("live_roads: rl graph %s: FAULT in CRoadGraphManager::CreateResource", L.path.c_str());
        g_graphBuffers.push_back(L.bytes);  // (whatever it read may point anywhere: the bytes stay)
        return Error("fault in CRoadGraphManager::CreateResource (see jc3mod.log)");
    }
    const uintptr_t graph = GraphOf(mgr, rm::kRoadTypeRoad), extra = R<uintptr_t>(mgr + kGmExtraInfo);
    uint8_t words[rm::kGraphBytes] = {};
    const bool read = Plausible(graph) && Rd(graph, words, sizeof words);
    const bool outside = (graph < lo || graph >= lo + size) && (extra < lo || extra >= lo + size);
    const bool copied = read && outside && rm::NoPointerInto(words, sizeof words, lo, size);
    if (!copied) {
        g_graphBuffers.push_back(L.bytes);
        LOG("live_roads: rl graph: the loaded road graph points into the file buffer: the buffer is kept (%zu B)", size);
    }
    if (!Plausible(graph) || graph == old_graph) return Error("CreateResource did not replace the road graph (returned " + I(ret) + ")");
    const uint32_t nodes = R<uint32_t>(graph + rm::kGraphNodeCount), edges = R<uint32_t>(graph + rm::kGraphEdgeCount);
    ++g_graphLoads;
    LOG("live_roads: rl graph: loaded %s (%zu B, sha1 %s): %u nodes, %u edges; road graph %p -> %p, extra info %p -> %p (old ones kept), "
        "%.2f ms%s", L.path.c_str(), size, L.sha1.c_str(), nodes, edges, reinterpret_cast<void*>(old_graph), reinterpret_cast<void*>(graph),
        reinterpret_cast<void*>(old_extra), reinterpret_cast<void*>(extra), NowMs() - t0, waited ? " (after a pending streamer load)" : "");
    return "{\"ok\":true,\"sha1\":\"" + L.sha1 + "\",\"edges\":" + I(edges) + ",\"nodes\":" + I(nodes) + ",\"ms\":" + F(NowMs() - t0, "%.3f") +
           ",\"bytes\":" + I(static_cast<long long>(size)) + ",\"graph\":{\"old\":" + Ptr(old_graph) + ",\"new\":" + Ptr(graph) +
           "},\"extra_info\":{\"old\":" + Ptr(old_extra) + ",\"new\":" + Ptr(extra) + "},\"copied\":" + B(copied) + ",\"waited_frames\":" +
           I(waited) + ",\"loads\":" + I(g_graphLoads) + "}";
}

std::string GraphCommand(const std::string& path) {
    if (!GraphOn()) return Error("live road graph loads are off: " + config::GateOff(config::Gate::kLiveRoadsGraph));
    auto L = std::make_shared<GraphLoad>();
    L->bytes = std::make_shared<std::vector<uint8_t>>();
    L->path = path;
    std::string err;
    if (!live_terrain::ReadPayloadFile(path, L->bytes.get(), &err)) return Error(err);
    if (L->bytes->empty() || L->bytes->size() > kMaxGraphFile) return Error("rl graph: the file is empty or larger than 256 MB");
    L->sha1 = live_roads_sha1::Sha1Hex(L->bytes->data(), L->bytes->size());
    if (L->sha1.empty()) return Error("rl graph: SHA-1 failed (Windows CNG)");
    // While LoadGraphs' streamer requests are out (+0x38), wait for the next location update (one job per frame), not a timer.
    for (int k = 0;; ++k) {
        const std::string r = RunJob("rl graph", [L, k] { return GraphJob(*L, k); });
        if (r.find("\"pending\":true") == std::string::npos || k + 1 >= rm::kGraphWaitFrames) return r;
    }
}

}  // namespace

bool PickRoad(const float pos[3], RoadHit* out) {
    *out = RoadHit{};
    if (!Enabled()) return false;
    const float at[3] = {pos[0], pos[1], pos[2]};
    auto res = std::make_shared<RoadHit>();
    auto ran = std::make_shared<bool>(false);
    RunJob("rl pick", [at, res, ran] {
        uintptr_t road = 0;
        *ran = PickRoadNow(at, rh::kPickReach, res.get(), &road);
        return std::string("{\"ok\":true}");
    });
    if (!*ran) return false;  // the job either ran completely or never (game_jobs), so res is final here
    *out = *res;
    return true;
}

ClickRoad RoadOfClick(const std::string& pick) {
    ClickRoad c;
    bool ok = false, hit = false;
    std::string kind;
    if (!Enabled()) return c.why = "live roads are off", c;
    if (!sel::JsonBool(pick, "ok", &ok) || !ok || !sel::JsonBool(pick, "hit", &hit) || !hit || !sel::JsonString(pick, "kind", &kind))
        return c.why = "the pick hit nothing", c;
    if (kind == "terrain") {  // our roads have no collision of their own: the terrain under a road is a click on that road
        if (!sel::JsonFloats(pick, "pos", 3, c.pos)) return c.why = "the pick has no position", c;
        if (!PickRoad(c.pos, &c.road)) return c.why = "the road pick did not run", c;
        c.on = c.road.hit;
        return c;
    }
    // an object or a static in front: the ground the same camera ray meets behind it, and the road there (N3)
    struct Ray {
        float o[3], d[3];
    } ray{};
    if (!sel::JsonFloats(pick, "origin", 3, ray.o) || !sel::JsonFloats(pick, "dir", 3, ray.d)) return c.why = "the pick has no ray", c;
    auto res = std::make_shared<std::pair<bool, float>>(false, 0.0f);
    const std::string r = game_jobs::Run(game_jobs::kPostSim, "rl pick under", [ray, res] {
        float dist = 0;
        res->first = editor_ops::TerrainRayNow(ray.o, ray.d, rh::kRayMax, &dist);
        res->second = dist;
        return std::string("{\"ok\":true}");
    }, 1000);
    if (r.rfind("{\"ok\":true", 0) != 0) return c.why = "the ground ray did not run", c;  // ran completely or never: res is final
    if (!res->first) return c.why = "no ground behind the hit", c;
    for (int i = 0; i < 3; ++i) c.pos[i] = ray.o[i] + ray.d[i] * res->second;
    if (!PickRoad(c.pos, &c.road)) return c.why = "the road pick did not run", c;
    c.under = c.road.hit;
    return c;
}

std::string Handle(const std::vector<std::string>& args) {
    if (args.size() >= 2 && (args[1] == "handles" || args[1] == "pick")) {  // RL-6
        if (!Enabled()) return Error("live roads are off: " + config::GateOff(config::Gate::kLiveRoads));
        return args[1] == "handles" ? live_roads_handles::Command(args) : PickCommand(args);
    }
    rm::Request r;
    std::string err;
    if (!rm::ParseCommand(args, &r, &err)) return Error(err);
    if (!Enabled()) return Error("live roads are off: " + config::GateOff(config::Gate::kLiveRoads));
    EnsureTick();
    switch (r.cmd) {
        case rm::Cmd::kProbe: {
            const auto w = r.oids[0];
            return RunJob("rl probe", [w] { return ProbeJob(w.second, w.first); });
        }
        case rm::Cmd::kList: return RunJob("rl list", [r] { return ListJob(r.radius); });
        case rm::Cmd::kStatus: return RunJob("rl status", [r] { return StatusJob(r.oids); });
        case rm::Cmd::kForget: return RunJob("rl forget", [r] { return ForgetJob(r.all ? 0 : r.oids[0].second, r.all); });
        case rm::Cmd::kGone:
            return RunJob("rl gone", [r] {
                std::vector<uint64_t> keys;
                for (const auto& o : r.oids) keys.push_back(KeyOf(o.second));
                RoadsGone(keys, true);
                return "{\"ok\":true,\"roads\":" + I(static_cast<long long>(keys.size())) + "}";
            });
        case rm::Cmd::kPersistList: return RunJob("rl persist list", [] { return PersistListJob(); });
        case rm::Cmd::kGraph: return GraphCommand(r.path);  // RL-7b
        case rm::Cmd::kSet: break;
    }
    auto refused = [](const std::string& why) { return "{\"ok\":false,\"error\":" + Q(why) + ",\"applied\":[],\"refused\":[],\"ms\":0}"; };
    if (!SetOn()) return refused("live road writes are off: " + config::GateOff(config::Gate::kLiveRoadsSet));
    std::vector<uint8_t> file;
    if (!live_terrain::ReadPayloadFile(r.path, &file, &err)) return refused(err);
    auto ps = std::make_shared<rm::Pieces>();
    if (!rm::ParsePieces(file, ps.get(), &err)) return refused(err);
    auto js = std::make_shared<jm::Junctions>();  // RL-9: the same file's junction entries (none without the key)
    if (!jm::ParseJunctions(file, js.get(), &err)) return refused(err);
    if (!js->items.empty()) {
        static std::once_flag frame_once;  // the junctions' second palette buffer, once per drawn frame
        std::call_once(frame_once, [] {
            g_jframe_tick = game_jobs::AddTick(game_jobs::kPatchSystem, &SecondWrites);
            if (!g_jframe_tick) LOG("live_roads: no free tick slot at the patch-system update: second palette buffers wait for a location update");
        });
    }
    const bool junctions_on = JunctionsOn();
    return RunJob("rl set", [ps, js, junctions_on] { return SetJob(*ps, *js, junctions_on); });
}

void ForgetKept(uint64_t key) {
    for (size_t i = g_kept.size(); i-- > 0;) {
        if (g_kept[i].key == key || KeyOf(g_kept[i].oid) == key) g_kept.erase(g_kept.begin() + static_cast<long long>(i));
    }
}

void RoadsGone(const std::vector<uint64_t>& keys, bool later) {
    const uintptr_t rmgr = R<uintptr_t>(ExeAddress(kRoadManager));
    if (keys.empty() || !rmgr || !Enabled()) return;
    std::unordered_map<uint64_t, uintptr_t> now;  // the CRoads still registered under these ids
    for (const uint64_t k : keys) now[k] = 0;
    ForEachRoad(rmgr, [&now](int, uintptr_t road) {
        const auto at = now.find(R<uint64_t>(road + kRdId));
        if (at != now.end()) at->second = road;
    });
    for (const auto& kv : now) {
        rm::GoneRoad g;
        g.road = kv.second, g.later = later;
        g_gone[kv.first] = g;
    }
    EnsureTick();
}

bool IsJunction(const uint8_t* go) { return IsJunctionObject(reinterpret_cast<uintptr_t>(go)); }

bool PlaceJunction(uint8_t* go, const float xf[16]) {
    const uintptr_t p = reinterpret_cast<uintptr_t>(go);
    return IsJunctionObject(p) && PlaceJunctionWorld(p, xf);
}

void Install() {
    if (RedirectCall(kCallSetRoadPtrLoaded, kSetRoadPtr, reinterpret_cast<void*>(&SetRoadPtrLoadedHook),
                     reinterpret_cast<void**>(&g_orig_set_road_ptr)))
        LOG("live_roads: installed (the end caches follow every road load)");
    else
        LOG("live_roads: the road-load hook is not installed: a road end moved by a location reload keeps its old terrain samples (Z1)");
}

}  // namespace jc3mod::features::live_roads
