// Feature "location_reload": reload placed-object locations (.blo inside .nl/.bl archives) with a hotkey.
//
// The location system (docs/hot-reload.md, "Locations") keeps SLocationInfo records; byte +0x9e holds
// m_QueuedForLoad (0x04), m_QueuedForUnload (0x08), m_Enabled (0x10) and m_MarkedForReload (0x80). The
// engine's own reload event (SLocationInfo::HandleEvent) sets QueuedForUnload, plus MarkedForReload for
// global/event locations. Distance-streamed locations come back by themselves on the next
// CheckLocationsToLoad because they're still in range, so this is the location twin of hot_reload.
//
// The flags are consumed by CheckLocationsToUnload, called once per frame from the location update
// (0x1404bc110). We redirect that call and set the flags right before it, on the same thread. The
// hotkey thread only sets a request flag.
#include "features/location_reload.h"
#include "features/live_locations.h"

#include <Windows.h>

#include <atomic>
#include <cmath>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include "code_patch.h"
#include "config.h"
#include "features/game_jobs.h"
#include "log.h"

namespace jc3mod::features::location_reload {
namespace {

// Retail addresses (docs/hot-reload.md).
constexpr uintptr_t kCallCheckUnload = 0x1404bc218;   // in the location system update (0x1404bc110)
constexpr uintptr_t kCheckLocationsToUnload = 0x1404bbd60;  // bool (void)
constexpr uintptr_t kLocationSystem = 0x142f17130;     // SGameLocationSystemContext*
constexpr size_t kLoadedBegin = 0x1068;                // std::vector<SLocationInfo*> m_LoadedLocations
// SLocationInfo
constexpr size_t kLocation = 0x18;     // CLocation* (non-null while loaded)
constexpr size_t kTitle = 0x20;        // char* file path without extension
constexpr size_t kType = 0x9d;         // EGameLocationType bits; 0x01 global, 0x10 event
constexpr size_t kFlags = 0x9e;
constexpr size_t kFlags2 = 0x9f;       // bit 3: m_DistanceUnload (GameLocationSystemUnload clears it)

// Global / event locations (type & 0x11) are not streamed back: the global load cursor ctx+0x1190 only moves forward
// (CheckLocationsToLoad 0x1404b76f0), and the MarkedForReload bit 0x80 that the unload (0x1404b8250) would re-queue on is
// cleared first by the location event poster it calls (0x1404802f0, which posts "<name>.load" instead; gdll_c.c, gdll_d.c).
// So a flagged global stayed unloaded until `world locreset` (GameLocationSystemReset rewinds the cursor), and a waited
// `reload locations global/...` never came back. TrackPending re-queues it itself with the engine's queue call 0x1404b74f0
// (what the global cursor calls) once the old CLocation is released (+0x9f & 0x10 clear, cleared by the time-sliced release
// 0x1404ade90: the same wait the distance streamer 0x1404a8a20 does, so the new copy is read from disk, not the old one).
constexpr uintptr_t kQueueLoad = 0x1404b74f0;  // void (SLocationInfo*)
constexpr size_t kFlags2Releasing = 0x10;

using PFN_CheckLocationsToUnload = bool (*)();

PFN_CheckLocationsToUnload g_origCheck = nullptr;
std::atomic<bool> g_requested{false};
std::atomic<bool> g_ipcRequested{false};  // harness: ignores [location_reload] enabled
std::wstring g_dropzone;  // <game dir>\dropzone\
// Flagged locations, watched until they are loaded again (location-update thread only).
constexpr size_t kMaxPending = 512;
uint8_t* g_pending[kMaxPending];
bool g_requeued[kMaxPending];  // global / event entry already re-queued by TrackPending
size_t g_pendingCount = 0;
ULONGLONG g_flaggedAt = 0;

bool InDropzone(const char* title) {
    std::wstring rel;
    for (const char* p = title; *p; ++p) rel += static_cast<wchar_t>(*p == '/' ? '\\' : *p);
    for (const wchar_t* ext : {L".nl", L".bl", L".blo"}) {
        if (GetFileAttributesW((g_dropzone + rel + ext).c_str()) != INVALID_FILE_ATTRIBUTES) return true;
    }
    return false;
}

// filter: "dropzone" (default), "*" (every distance-streamed location), or comma-separated substrings of the
// path. Global/event locations (type & 0x11) only match an explicit substring: CheckLocationsToLoad loads globals
// once per session (its cursor ctx+0x1190 only moves forward), so unloading one without the engine's reload
// bit would lose it until the next game load.
bool Matches(const char* title, uint8_t type, const wchar_t* filter) {
    const bool global = (type & 0x11) != 0;
    if (_wcsicmp(filter, L"dropzone") == 0) return !global && InDropzone(title);
    if (wcscmp(filter, L"*") == 0) return !global;
    std::string t(title);
    std::wstring f(filter);
    size_t start = 0;
    while (start <= f.size()) {
        size_t end = f.find(L',', start);
        if (end == std::wstring::npos) end = f.size();
        std::string token;
        for (size_t i = start; i < end; ++i) {
            if (f[i] != L' ') token += static_cast<char>(f[i]);
        }
        if (!token.empty() && t.find(token) != std::string::npos) return true;
        start = end + 1;
    }
    return false;
}

// What the last reload calls did, for `reload status` (any thread reads, location-update thread writes).
struct Recent {
    std::string title;
    int state = 0;  // 0 pending, 1 loaded again, 2 not back after 30 s
    ULONGLONG at = 0, ms = 0;
};
constexpr size_t kMaxRecent = 512;
std::mutex g_recentLock;
std::vector<Recent> g_recent;

struct FlagResult {
    int total = 0;
    std::vector<std::string> flagged, skipped;
};

// Marks the loaded locations that match `filter` for unload; the streamer then loads them again. `res` (optional)
// collects the titles for a link reply.
void FlagMatching(const wchar_t* filter, FlagResult* res = nullptr) {
    auto ctx = *reinterpret_cast<uint8_t**>(ExeAddress(kLocationSystem));
    if (!ctx) return;
    auto begin = *reinterpret_cast<uint8_t***>(ctx + kLoadedBegin);
    auto end = *reinterpret_cast<uint8_t***>(ctx + kLoadedBegin + 8);
    int flagged = 0, total = 0;
    for (auto it = begin; it != end; ++it) {
        uint8_t* info = *it;
        ++total;
        const char* title = *reinterpret_cast<const char**>(info + kTitle);
        if (!title || !Matches(title, info[kType], filter)) continue;
        uint8_t& flags = info[kFlags];
        const bool loaded = *reinterpret_cast<void**>(info + kLocation) != nullptr;
        if ((flags & 0x08) || !((flags & 0x04) || loaded)) {
            LOG("location_reload: skip %s (flags %02x, already unloading or not loaded)", title, flags);
            if (res) res->skipped.push_back(title);
            continue;
        }
        // Global/event: 0x80 as the engine's reload event sets it (the unload's event poster clears it again, see
        // kQueueLoad: TrackPending re-queues these). Distance locations come back through the streamer, which waits
        // until the old copy is released (+0x9f & 0x10), so they are read from disk again.
        if (info[kType] & 0x11) flags |= 0x80;
        flags |= 0x08;
        info[kFlags2] &= ~0x08;
        ++flagged;
        if (g_pendingCount < kMaxPending) {
            g_requeued[g_pendingCount] = false;
            g_pending[g_pendingCount++] = info;
        }
        if (res) res->flagged.push_back(title);
        live_locations::OnReloadFlagged(title);  // LO-4: its live adds are not re-added over the reloaded files
        {
            std::lock_guard<std::mutex> lock(g_recentLock);
            if (g_recent.size() >= kMaxRecent) g_recent.erase(g_recent.begin(), g_recent.begin() + kMaxRecent / 2);
            g_recent.push_back(Recent{title, 0, GetTickCount64(), 0});
        }
        LOG("location_reload: reloading %s (type %02x)", title, info[kType]);
    }
    g_flaggedAt = GetTickCount64();
    if (res) res->total = total;
    LOG("location_reload: flagged %d of %d loaded locations (filter=%ls)", flagged, total, filter);
    if (!flagged) {  // show what the titles look like, to fix the filter
        int n = 0;
        for (auto it = begin; it != end && n < 8; ++it, ++n) {
            const char* title = *reinterpret_cast<const char**>(*it + kTitle);
            LOG("location_reload:   loaded: %s", title ? title : "(null)");
        }
    }
}

// Logs when each flagged location is loaded again (CLocation set and not queued for load), or gives up after 30 s. A global /
// event one is re-queued here once it is unloaded, not queued, still enabled (+0x9e & 0x10) and its old copy is released.
void TrackPending() {
    if (!g_pendingCount) return;
    const ULONGLONG ms = GetTickCount64() - g_flaggedAt;
    for (size_t i = 0; i < g_pendingCount;) {
        uint8_t* info = g_pending[i];
        if ((info[kType] & 0x11) && !g_requeued[i] && !*reinterpret_cast<void**>(info + kLocation) && !(info[kFlags] & 0x0c) &&
            (info[kFlags] & 0x10) && !(info[kFlags2] & kFlags2Releasing)) {
            g_requeued[i] = true;
            reinterpret_cast<void (*)(uint8_t*)>(ExeAddress(kQueueLoad))(info);
            LOG("location_reload: %s (global, type %02x) released after %llu ms, re-queued for load (flags %02x)",
                *reinterpret_cast<const char**>(info + kTitle), info[kType], ms, info[kFlags]);
        }
        const bool back = *reinterpret_cast<void**>(info + kLocation) != nullptr && !(info[kFlags] & 0x0c);
        if (back || ms > 30000) {
            LOG("location_reload: %s %s after %llu ms (flags %02x %02x, type %02x, location %p, far %p)",
                *reinterpret_cast<const char**>(info + kTitle), back ? "loaded again" : "NOT back", ms, info[kFlags],
                info[kFlags2], info[kType], *reinterpret_cast<void**>(info + kLocation),
                *reinterpret_cast<void**>(info + 0x38));
            {
                std::lock_guard<std::mutex> lock(g_recentLock);
                const char* t = *reinterpret_cast<const char**>(info + kTitle);
                for (auto it = g_recent.rbegin(); it != g_recent.rend(); ++it) {
                    if (it->state == 0 && t && it->title == t) {
                        it->state = back ? 1 : 2;
                        it->ms = ms;
                        break;
                    }
                }
            }
            --g_pendingCount;
            g_pending[i] = g_pending[g_pendingCount];
            g_requeued[i] = g_requeued[g_pendingCount];
        } else {
            ++i;
        }
    }
}

// Diagnostic (probe_key): why does a location not stream in? Logs every SLocationInfo whose path contains `probe`
// with the fields CheckLocationsToLoad's candidate scan (0x1404a8a20) tests, and whether it sits in the X strips
// (context +0x48 + i*0x20, 128 strips of 256 m from x = -16384, filled by 0x1404b1f20 over world_pos.x +- (near + far)).
// docs/asset-pipeline.md 6a.
constexpr size_t kInfosBegin = 0x08;     // std::vector<SLocationInfo*> every info (CreateInfo appends)
constexpr size_t kStrips = 0x48;         // 128 x std::vector<SLocationInfo*> (begin, end, cap, pad = 0x20)
constexpr size_t kTypeMask = 0x10ec;     // u32: location types the scan accepts (info type & mask != 0)
constexpr size_t kPlayerPos = 0x10f0;    // float[3]: position CheckLocationsToLoad is called with
constexpr size_t kFarScale = 0x11cc;     // float: radius = scale * far + near
std::atomic<bool> g_probe{false};

bool InStrip(uint8_t* ctx, int strip, uint8_t* info) {
    auto b = *reinterpret_cast<uint8_t***>(ctx + kStrips + strip * 0x20);
    auto e = *reinterpret_cast<uint8_t***>(ctx + kStrips + strip * 0x20 + 8);
    for (auto it = b; it != e; ++it) {
        if (*it == info) return true;
    }
    return false;
}

// Global CGameObjectMap (boost::unordered_map<SObjectID, weak_ptr<CGameObject>>, CGameObject::SetObjectIDAndAlias
// 0x140503570): lock pointer, bucket count (power of two), size, bucket array. Node: next +0, hash +8, SObjectID +0x10,
// weak_ptr px +0x18 / pn +0x20 (use count at pn+8).
constexpr uintptr_t kObjMapLock = 0x142d587d0;
constexpr uintptr_t kObjMapBucketCount = 0x142d587e0;
constexpr uintptr_t kObjMapSize = 0x142d587e8;
constexpr uintptr_t kObjMapBuckets = 0x142d58800;
// CGameObject (May PDB): m_OwnerLocationInfo +0x50, m_ObjectID +0xa6, m_EntityObjectID +0xae, flags +0xc4 (bit 4 m_Inited).
// CRigidObject (complete object; its CGameObject base is at +8). Retail = May PDB - 0x30 in this region (CacheModel
// 0x140c71d60 stores m_Model at +0x420, May +0x450; GetRenderTransform lerps +0x390/+0x3d0 = T0/T1, May +0x3c0/+0x400):
// m_LocalTransform +0x320, m_PfxInstance +0x360, m_WorldMatrixT0 +0x390, T1 +0x3d0, m_ModelInstance +0x418, m_Model +0x420.
constexpr size_t kRigidLocal = 0x320, kRigidPfx = 0x360, kRigidT1 = 0x3d0, kRigidModelInst = 0x418, kRigidModel = 0x420;

const char* RttiName(const uint8_t* obj, uint32_t* offset);

void LogRigid(const char* tag, uint8_t* full) {
    const float* t1 = reinterpret_cast<const float*>(full + kRigidT1);
    const float* lt = reinterpret_cast<const float*>(full + kRigidLocal);
    LOG("location_reload: probe     %s T1 (%.2f %.2f %.2f) local (%.2f %.2f %.2f) model instance %p model %p pfx %p", tag,
        t1[12], t1[13], t1[14], lt[12], lt[13], lt[14], *reinterpret_cast<void**>(full + kRigidModelInst),
        *reinterpret_cast<void**>(full + kRigidModel), *reinterpret_cast<void**>(full + kRigidPfx));
    // NModelSystem::CModelInstance (May PDB; m_spModel must equal the rigid's m_Model as a layout check): m_LodFactor +0x08,
    // m_Flags +0x14, LOD bits +0x18, m_spModel +0x20, m_BFBC +0x30, m_BFBC_id +0x38, m_WorldAlignedBBox +0x120.
    auto mi = *reinterpret_cast<uint8_t**>(full + kRigidModelInst);
    if (mi) {
        const float* bb = reinterpret_cast<const float*>(mi + 0x120);
        auto model = *reinterpret_cast<uint8_t**>(mi + 0x20);
        uint32_t off = 0;
        const char* mcls = model ? RttiName(model, &off) : "(null)";
        LOG("location_reload: probe       instance lod %.3f flags %08x lodbits %04x model %p %s (%s) bfbc %p id %u "
            "bbox (%.1f %.1f %.1f)-(%.1f %.1f %.1f)",
            *reinterpret_cast<float*>(mi + 0x08), *reinterpret_cast<uint32_t*>(mi + 0x14),
            *reinterpret_cast<uint16_t*>(mi + 0x18), model, mcls,
            model == *reinterpret_cast<uint8_t**>(full + kRigidModel) ? "= m_Model" : "!= m_Model",
            *reinterpret_cast<void**>(mi + 0x30), *reinterpret_cast<uint16_t*>(mi + 0x38), bb[0], bb[1], bb[2], bb[3], bb[4],
            bb[5]);
    }
}

const char* RttiName(const uint8_t* obj, uint32_t* offset) {
    auto vtable = *reinterpret_cast<const uint8_t* const*>(obj);
    auto col = *reinterpret_cast<const uint8_t* const*>(vtable - 8);
    *offset = *reinterpret_cast<const uint32_t*>(col + 4);
    const uint32_t td = *reinterpret_cast<const uint32_t*>(col + 12);
    return reinterpret_cast<const char*>(ExeAddress(0x140000000) + td + 0x10);
}

int g_refLogged = 0;              // vanilla reference objects logged in this probe
const float* g_refPos = nullptr;  // player position for the reference search

// Logs every live game object whose m_OwnerLocationInfo is `info` (and up to 3 vanilla CRigidObjects near the player).
// Diagnostic memory dump: `qwords` 8-byte slots of `p`; a slot that points at an object whose vtable lies in the exe gets
// its RTTI class name. All reads are SEH-guarded (layouts are unknown, pointers may be stale).
bool SafeRead(const void* p, void* out, size_t n) {
    __try {
        memcpy(out, p, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

const char* SafeRtti(uint64_t p) {
    static char name[160];
    const uint64_t lo = ExeAddress(0x140000000), hi = lo + 0x4000000;
    uint64_t vt = 0, col = 0;
    uint32_t td = 0;
    if (p < 0x10000 || p > 0x7fffffffffffull || !SafeRead(reinterpret_cast<void*>(p), &vt, 8)) return nullptr;
    if (vt < lo || vt >= hi || !SafeRead(reinterpret_cast<void*>(vt - 8), &col, 8)) return nullptr;
    if (col < lo || col >= hi || !SafeRead(reinterpret_cast<void*>(col + 12), &td, 4)) return nullptr;
    if (!SafeRead(reinterpret_cast<void*>(lo + td + 0x10), name, sizeof name - 1)) return nullptr;
    name[sizeof name - 1] = 0;
    return strncmp(name, ".?A", 3) == 0 ? name : nullptr;
}

void DumpObj(const char* tag, const void* p, int qwords) {
    uint64_t v[64];
    if (qwords > 64) qwords = 64;
    if (!p || !SafeRead(p, v, qwords * 8)) {
        LOG("location_reload: dump %s %p unreadable", tag, p);
        return;
    }
    const char* self = SafeRtti(reinterpret_cast<uint64_t>(p));
    LOG("location_reload: dump %s %p %s", tag, p, self ? self : "(no vtable)");
    for (int i = 0; i < qwords; ++i) {
        const char* r = SafeRtti(v[i]);
        float f[2];
        memcpy(f, &v[i], 8);
        LOG("location_reload: dump   +%03x %016llx  f(%g %g)%s%s", i * 8, static_cast<unsigned long long>(v[i]), f[0], f[1],
            r ? "  -> " : "", r ? r : "");
    }
}

int g_dumpedOurs = 0, g_dumpedVanilla = 0;

void ProbeObjects(uint8_t* info, const char* title) {
    auto lock = *reinterpret_cast<CRITICAL_SECTION**>(ExeAddress(kObjMapLock));
    const uint64_t bc = *reinterpret_cast<uint64_t*>(ExeAddress(kObjMapBucketCount));
    const uint64_t size = *reinterpret_cast<uint64_t*>(ExeAddress(kObjMapSize));
    auto buckets = *reinterpret_cast<uint8_t***>(ExeAddress(kObjMapBuckets));
    if (!lock || !buckets || !bc || (bc & (bc - 1))) {
        LOG("location_reload: probe   object map not usable (bc %llu, buckets %p)", bc, buckets);
        return;
    }
    int found = 0, rigid = 0, walked = 0;
    EnterCriticalSection(lock);
    for (uint64_t b = 0; b < bc && walked <= static_cast<int>(size) + 16; ++b) {
        uint8_t* prev = buckets[b];
        if (!prev) continue;
        for (uint8_t* node = *reinterpret_cast<uint8_t**>(prev); node; node = *reinterpret_cast<uint8_t**>(node)) {
            if ((*reinterpret_cast<uint64_t*>(node + 8) & (bc - 1)) != b) break;  // next bucket's chain
            ++walked;
            auto px = *reinterpret_cast<uint8_t**>(node + 0x18);
            auto pn = *reinterpret_cast<uint8_t**>(node + 0x20);
            if (!px || !pn || *reinterpret_cast<int*>(pn + 8) <= 0) continue;
            if (*reinterpret_cast<uint8_t**>(px + 0x50) != info) {
                if (g_refLogged < 3 && g_refPos) {
                    uint32_t off = 0;
                    const char* cls = RttiName(px, &off);
                    if (strcmp(cls, ".?AVCRigidObject@@") == 0) {
                        const float* t1 = reinterpret_cast<const float*>(px - off + kRigidT1);
                        const float dx = t1[12] - g_refPos[0], dz = t1[14] - g_refPos[2];
                        auto owner = *reinterpret_cast<uint8_t**>(px + 0x50);
                        const char* ot = owner ? *reinterpret_cast<const char**>(owner + kTitle) : nullptr;
                        if (dx * dx + dz * dz < 600.0f * 600.0f && (!ot || !strstr(ot, "asset_tests"))) {
                            ++g_refLogged;
                            LOG("location_reload: probe   reference vanilla CRigidObject of %s", ot ? ot : "(no location)");
                            LogRigid("vanilla", px - off);
                            auto vm = *reinterpret_cast<void**>(px - off + kRigidModel);
                            if (vm && !g_dumpedVanilla++) DumpObj("vanilla model", vm, 24);
                        }
                    }
                }
                continue;
            }
            ++found;
            uint32_t off = 0;
            const char* cls = RttiName(px, &off);
            uint8_t* full = px - off;
            const bool is_rigid = strstr(cls, "CRigidObject") != nullptr;
            rigid += is_rigid;
            if (found <= 24) {
                const uint8_t* id = px + 0xa6;
                LOG("location_reload: probe   obj %s at %p (+%u) id %02x%02x%02x%02x%02x%02x%02x%02x inited %d",
                    cls, full, off, id[0], id[1], id[2], id[3], id[4], id[5], id[6], id[7], (px[0xc4] >> 4) & 1);
                if (is_rigid) {
                    LogRigid("ours", full);
                    if (!g_dumpedOurs++) {
                        DumpObj("ours TLodModel", *reinterpret_cast<void**>(full + kRigidModel), 24);
                        DumpObj("ours model instance", *reinterpret_cast<void**>(full + kRigidModelInst), 24);
                    }
                }
            }
        }
    }
    LeaveCriticalSection(lock);
    LOG("location_reload: probe   %s owns %d live game object(s), %d CRigidObject (walked %d of %llu map entries)", title,
        found, rigid, walked, size);
}

void Probe() {
    auto ctx = *reinterpret_cast<uint8_t**>(ExeAddress(kLocationSystem));
    if (!ctx) {
        LOG("location_reload: probe: no location system");
        return;
    }
    const Config::LocationReload c = config::Get().location_reload;
    const float* pp = reinterpret_cast<const float*>(ctx + kPlayerPos);
    const float scale = *reinterpret_cast<const float*>(ctx + kFarScale);
    const uint32_t mask = *reinterpret_cast<const uint32_t*>(ctx + kTypeMask);
    const int pstrip = static_cast<int>((pp[0] + 16384.0f) * (1.0f / 256.0f));
    g_refLogged = 0;
    g_dumpedOurs = g_dumpedVanilla = 0;
    g_refPos = pp;
    auto begin = *reinterpret_cast<uint8_t***>(ctx + kInfosBegin);
    auto end = *reinterpret_cast<uint8_t***>(ctx + kInfosBegin + 8);
    auto sb = *reinterpret_cast<uint8_t***>(ctx + kStrips + (pstrip < 0 ? 0 : pstrip > 127 ? 127 : pstrip) * 0x20);
    auto se = *reinterpret_cast<uint8_t***>(ctx + kStrips + (pstrip < 0 ? 0 : pstrip > 127 ? 127 : pstrip) * 0x20 + 8);
    LOG("location_reload: probe '%s': %lld infos, player (%.1f %.1f %.1f) strip %d holds %lld, type mask %02x, far scale %.3f",
        c.probe, static_cast<long long>(end - begin), pp[0], pp[1], pp[2], pstrip, static_cast<long long>(se - sb), mask,
        scale);
    int matched = 0;
    for (auto it = begin; it != end; ++it) {
        uint8_t* info = *it;
        const char* title = *reinterpret_cast<const char**>(info + kTitle);
        if (!title || !strstr(title, c.probe)) continue;
        ++matched;
        const float* f = reinterpret_cast<const float*>(info);
        const float* wp = f + 0x58 / 4;
        const float near_d = f[0x7c / 4], far_d = f[0x80 / 4];
        const float dx = pp[0] - wp[0], dy = pp[1] - wp[1], dz = pp[2] - wp[2];
        const float r = near_d + far_d;
        int lo = static_cast<int>((wp[0] + 16384.0f - r) * (1.0f / 256.0f));
        int hi = static_cast<int>((wp[0] + 16384.0f + r) * (1.0f / 256.0f));
        if (lo < 0) lo = 0;
        if (hi > 127) hi = 127;
        int in = 0;
        for (int sidx = lo; sidx <= hi; ++sidx) in += InStrip(ctx, sidx, info);
        LOG("location_reload: probe %s +0x9c=%u type %02x flags %02x %02x loc %p dep-hash %08x fl %p +40 %p dep %p",
            title, info[0x9c], info[kType], info[kFlags], info[kFlags2], *reinterpret_cast<void**>(info + kLocation),
            *reinterpret_cast<uint32_t*>(info + 0x30), *reinterpret_cast<void**>(info + 0x38),
            *reinterpret_cast<void**>(info + 0x40), *reinterpret_cast<void**>(info + 0x50));
        LOG("location_reload: probe   pos (%.1f %.1f %.1f) aabb (%.1f %.1f %.1f)-(%.1f %.1f %.1f) near %.1f far %.1f prio %.1f "
            "| player dist %.1f, radius %.1f | strips %d..%d, in %d of them, in player strip %d: %s",
            wp[0], wp[1], wp[2], f[0x64 / 4], f[0x68 / 4], f[0x6c / 4], f[0x70 / 4], f[0x74 / 4], f[0x78 / 4], near_d, far_d,
            f[0x90 / 4], sqrtf(dx * dx + dy * dy + dz * dz), scale * far_d + near_d, lo, hi, in, hi - lo + 1,
            (pstrip >= 0 && pstrip <= 127 && InStrip(ctx, pstrip, info)) ? "yes" : "NO");
        if (*reinterpret_cast<void**>(info + kLocation)) ProbeObjects(info, title);
    }
    LOG("location_reload: probe '%s' matched %d info(s)", c.probe, matched);
}

bool CheckHook() {
    if (g_probe.exchange(false)) Probe();
    game_jobs::Drain(game_jobs::kLocationUnload);  // `reload locations <filters>` over the link (flags set here, same frame)
    const bool ipc = g_ipcRequested.exchange(false);
    if ((g_requested.exchange(false) && config::Get().location_reload.enabled) || ipc) {
        g_pendingCount = 0;
        FlagMatching(config::Get().location_reload.filter);
    } else {
        TrackPending();  // not in the flagging frame: the location is still "loaded" until the unload runs
    }
    return g_origCheck();
}

bool GameHasFocus() {
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
    return pid == GetCurrentProcessId();
}

DWORD WINAPI HotkeyThread(void*) {
    bool was_down = false, probe_was_down = false;
    for (;;) {
        Sleep(30);
        const Config::LocationReload c = config::Get().location_reload;
        const bool focus = c.enabled && GameHasFocus();
        const bool down = focus && (GetAsyncKeyState(c.key) & 0x8000);
        if (down && !was_down) {
            g_requested = true;
            LOG("location_reload: key pressed, reload requested");
        }
        was_down = down;
        const bool pdown = focus && c.probe_key && (GetAsyncKeyState(c.probe_key) & 0x8000);
        if (pdown && !probe_was_down) {
            g_probe = true;
            LOG("location_reload: probe key pressed (runs on the next location update)");
        }
        probe_was_down = pdown;
    }
}

}  // namespace

void RequestReload() { g_ipcRequested = true; }
void RequestProbe() { g_probe = true; }

std::string ReloadLocations(const std::string& filter, unsigned timeout_ms) {
    if (filter.empty()) return "{\"ok\":false,\"error\":\"empty filter\"}";
    std::wstring wf;
    for (unsigned char c : filter) wf += static_cast<wchar_t>(c);
    return game_jobs::Run(
        game_jobs::kLocationUnload, "reload locations",
        [wf, filter]() -> std::string {
            if (!*reinterpret_cast<void**>(ExeAddress(kLocationSystem))) return "{\"ok\":false,\"error\":\"no location system (world not loaded)\"}";
            FlagResult res;
            FlagMatching(wf.c_str(), &res);
            std::string j = "{\"ok\":true,\"filter\":" + game_jobs::Quote(filter) + ",\"loaded\":" + std::to_string(res.total) +
                            ",\"flagged\":[";
            for (size_t i = 0; i < res.flagged.size(); ++i) j += (i ? "," : "") + game_jobs::Quote(res.flagged[i]);
            j += "],\"skipped\":[";
            for (size_t i = 0; i < res.skipped.size(); ++i) j += (i ? "," : "") + game_jobs::Quote(res.skipped[i]);
            j += "]";
            if (res.flagged.empty() && res.skipped.empty()) {
                // Nothing matched among the loaded locations: say which indexed ones match but aren't loaded (out of range).
                auto ctx = *reinterpret_cast<uint8_t**>(ExeAddress(kLocationSystem));
                auto b = *reinterpret_cast<uint8_t***>(ctx + 0x08), e = *reinterpret_cast<uint8_t***>(ctx + 0x10);
                int n = 0;
                j += ",\"known_not_loaded\":[";
                for (auto it = b; it != e && n < 20; ++it) {
                    const char* t = *reinterpret_cast<const char**>(*it + kTitle);
                    if (t && Matches(t, (*it)[kType], wf.c_str())) j += (n++ ? "," : "") + game_jobs::Quote(t);
                }
                j += "]";
            }
            return j + "}";
        },
        timeout_ms);
}

std::string ReloadStatus() {
    std::lock_guard<std::mutex> lock(g_recentLock);
    static const char* const kState[] = {"pending", "back", "timeout"};
    int pending = 0;
    std::string items;
    for (const Recent& r : g_recent) {
        pending += r.state == 0;
        items += std::string(items.empty() ? "" : ",") + "{\"title\":" + game_jobs::Quote(r.title) + ",\"state\":\"" +
                 kState[r.state] + "\",\"ms\":" + std::to_string(r.ms) + "}";
    }
    return "{\"ok\":true,\"pending\":" + std::to_string(pending) + ",\"locations\":[" + items + "]}";
}

void Install() {
    wchar_t exe[MAX_PATH];
    GetModuleFileNameW(nullptr, exe, MAX_PATH);
    g_dropzone = exe;
    g_dropzone = g_dropzone.substr(0, g_dropzone.find_last_of(L'\\') + 1) + L"dropzone\\";
    if (!RedirectCall(kCallCheckUnload, kCheckLocationsToUnload, reinterpret_cast<void*>(&CheckHook),
                      reinterpret_cast<void**>(&g_origCheck))) {
        LOG("location_reload: not installed");
        return;
    }
    if (HANDLE t = CreateThread(nullptr, 0, HotkeyThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("location_reload: installed");
}

}  // namespace jc3mod::features::location_reload
