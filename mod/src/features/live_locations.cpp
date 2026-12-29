// LO-0 read-only location probe (see live_locations.h; traces in docs/research/LO_live_objects.md §2).
//
// SGameLocationSystemContext [0x142f17130]: loaded infos vector<SLocationInfo*> +0x1068 (begin, end), release list
// vector<CLocation*> +0x10a8. SLocationInfo (retail, docs/locations.md §2): m_NumObjectsAsyncDeleting +0x10, CLocation* +0x18,
// title +0x20, type +0x9d, flags +0x9e / +0x9f. CLocation (0xe0) = CResourceContainer (0x88) + location fields, verified on the
// retail code (lo_a.c, lo_e.c): load state +0x0c, CResourceLoader* +0x10, m_ObjectContainer vector<shared_ptr<CGameObject>>
// +0x18 (begin, end, cap), m_PostLoadIter +0x38, m_ModelCollection +0x68, m_OccluderHandler +0x70, m_ResourceCache +0x80,
// m_AABB +0x88, m_LocationType +0xa0, m_LocationInfo +0xc0, m_LocationFilename +0xc8, hash +0xd0. CResourceLoader: instance set
// +0x08 (PfxInstances, Resources, sound list, Handles: May layout, unverified), m_Filename char[256] +0x110 (LoadResources
// writes it), the runtime-container handler +0x5328, owner container +0x5380, resource cache +0x5388.
// CGameObject (the shared_ptr's px, as in the object map): m_OwnerLocationInfo +0x50, m_Children +0x80/+0x88 (16-byte
// shared_ptrs), m_ObjectID +0xa6, m_EntityObjectID +0xae, flags +0xc4 (bit 4 m_Inited, bit 7 m_IsBeingDeleted).
#include "features/live_locations.h"

#include <Windows.h>
#include <Psapi.h>

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "code_patch.h"
#include "config.h"
#include "features/game_jobs.h"
#include "features/editor_link_server.h"
#include "features/live_locations_math.h"
#include "features/live_roads.h"
#include "features/live_terrain_math.h"
#include "features/pick_math.h"
#include "log.h"

namespace jc3mod::features::live_locations {
namespace {

namespace pm = jc3mod::pick_math;

constexpr uintptr_t kLocationSystem = 0x142f17130;  // SGameLocationSystemContext*
constexpr uintptr_t kGlobalCache = 0x142f17138;     // SResourceCache* every distance location loads into (FUN_1404b77b0)
constexpr uintptr_t kLocationVtable = 0x142381fe8;  // CLocation::vftable
constexpr uintptr_t kRigidSetTransform = 0x140c26bf0;  // CRigidObject family test, as live_objects
constexpr uintptr_t kObjMapLock = 0x142d587d0;
constexpr uintptr_t kObjMapBucketCount = 0x142d587e0;
constexpr uintptr_t kObjMapSize = 0x142d587e8;
constexpr uintptr_t kObjMapBuckets = 0x142d58800;

constexpr size_t kCtxLoaded = 0x1068, kCtxReleasing = 0x10a8;
constexpr size_t kInfoAsyncDel = 0x10, kInfoLocation = 0x18, kInfoTitle = 0x20, kInfoType = 0x9d, kInfoFlags = 0x9e,
                 kInfoFlags2 = 0x9f;
constexpr size_t kLocState = 0x0c, kLocLoader = 0x10, kLocObjects = 0x18, kLocModels = 0x68, kLocOccluders = 0x70,
                 kLocCache = 0x80, kLocAabb = 0x88, kLocType = 0xa0, kLocInfo = 0xc0, kLocFile = 0xc8;
constexpr size_t kLdrInstanceSet = 0x08, kLdrFilename = 0x110, kLdrHandler = 0x5328, kLdrCache = 0x5388;
constexpr size_t kGoOwner = 0x50, kGoChildren = 0x80, kGoId = 0xa6, kGoEntityId = 0xae, kGoFlags = 0xc4;
constexpr size_t kRigidPfx = 0x358, kRigidT1 = 0x3c8, kRigidModelInst = 0x410, kRigidModel = 0x418, kRigidMotion = 0x4ec;
constexpr size_t kMaxTree = 20000;  // objects walked per location (children included)

bool Enabled() { return config::GateOn(config::Gate::kLiveLocations); }

std::string Error(const std::string& msg) { return "{\"ok\":false,\"error\":" + game_jobs::Quote(msg) + "}"; }

// Every engine read goes through here: a bad pointer gives false, never a crash.
bool Rd(uintptr_t p, void* out, size_t n) {
    if (p < 0x10000 || p > 0x7fffffffffffull) return false;
    __try {
        memcpy(out, reinterpret_cast<const void*>(p), n);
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

std::string Str(uintptr_t p, size_t max = 200) {
    char b[260] = {};
    if (!p || max >= sizeof b) return "";
    // a string may end before `max` at the end of a page: read byte-wise once the block read fails
    if (!Rd(p, b, max)) {
        size_t i = 0;
        while (i < max && Rd(p + i, b + i, 1) && b[i]) ++i;
        b[i] = 0;
    }
    b[max] = 0;
    return b;
}

// RTTI name of the complete object behind `obj` (".?AVCRigidObject@@" -> "CRigidObject"), "" when not polymorphic.
std::string ClassOf(uintptr_t obj) {
    const uintptr_t lo = ExeAddress(0x140000000), hi = lo + 0x4000000;
    const uintptr_t vt = R<uintptr_t>(obj);
    if (vt < lo || vt >= hi) return "";
    const uintptr_t col = R<uintptr_t>(vt - 8);
    if (col < lo || col >= hi) return "";
    const uint32_t td = R<uint32_t>(col + 12);
    std::string s = Str(lo + td + 0x10, 120);
    if (s.rfind(".?AV", 0) != 0) return "";
    s = s.substr(4);
    const size_t at = s.find("@@");
    return at == std::string::npos ? s : s.substr(0, at);
}

std::string Hex(uint64_t v, int digits) {
    char b[24];
    snprintf(b, sizeof b, "%0*llx", digits, static_cast<unsigned long long>(v));
    return b;
}

std::string Ptr(uintptr_t p) { return p ? "\"" + Hex(p, 1) + "\"" : "null"; }

// vector<T> at `at` (begin, end, cap): element count for `elem`-byte elements, -1 when it does not look like one.
long long VecCount(uintptr_t at, size_t elem, long long* cap = nullptr) {
    const uintptr_t b = R<uintptr_t>(at), e = R<uintptr_t>(at + 8), c = R<uintptr_t>(at + 16);
    if (cap) *cap = -1;
    if (!b && !e) {
        if (cap) *cap = 0;
        return 0;
    }
    if (e < b || (e - b) % elem || (e - b) / elem > 10000000) return -1;
    if (cap && c >= e && (c - b) % elem == 0) *cap = static_cast<long long>((c - b) / elem);
    return static_cast<long long>((e - b) / elem);
}

std::vector<uintptr_t> LoadedInfos(uintptr_t ctx) {
    std::vector<uintptr_t> out;
    const uintptr_t b = R<uintptr_t>(ctx + kCtxLoaded), e = R<uintptr_t>(ctx + kCtxLoaded + 8);
    if (!b || e < b || (e - b) / 8 > 20000) return out;
    for (uintptr_t it = b; it < e; it += 8) {
        if (const uintptr_t info = R<uintptr_t>(it)) out.push_back(info);
    }
    return out;
}

const char* StateName(int s) {
    static const char* names[] = {"unloaded", "loading", "post_loading", "post_loaded", "loaded", "unloading", "failed"};
    return s >= 0 && s <= 6 ? names[s] : "?";
}

// --- loc list ------------------------------------------------------------------------------------------------------------

std::string LocationFields(uintptr_t info, uintptr_t loc) {
    char b[512];
    const uintptr_t vt = R<uintptr_t>(loc);
    const bool is_loc = vt == ExeAddress(kLocationVtable);
    const int state = R<int>(loc + kLocState, -1);
    long long cap = -1;
    const long long n = VecCount(loc + kLocObjects, 16, &cap);
    const uintptr_t ldr = R<uintptr_t>(loc + kLocLoader), cache = R<uintptr_t>(loc + kLocCache);
    float bb[6] = {};
    Rd(loc + kLocAabb, bb, sizeof bb);
    snprintf(b, sizeof b,
             ",\"loc\":{\"ptr\":%s,\"vtable_ok\":%s,\"back_ok\":%s,\"state\":%d,\"state_name\":\"%s\",\"type\":%d,\"objects\":%lld,"
             "\"capacity\":%lld,\"models\":%s,\"occluders\":%s,\"cache\":%s,\"global_cache\":%s,"
             "\"aabb\":[%.1f,%.1f,%.1f,%.1f,%.1f,%.1f]",
             Ptr(loc).c_str(), is_loc ? "true" : "false", R<uintptr_t>(loc + kLocInfo) == info ? "true" : "false", state,
             StateName(state), R<int>(loc + kLocType, -1), n, cap, Ptr(R<uintptr_t>(loc + kLocModels)).c_str(),
             Ptr(R<uintptr_t>(loc + kLocOccluders)).c_str(), Ptr(cache).c_str(),
             cache && cache == R<uintptr_t>(ExeAddress(kGlobalCache)) ? "true" : "false", bb[0], bb[1], bb[2], bb[3], bb[4],
             bb[5]);
    std::string o = b;
    o += ",\"file\":" + game_jobs::Quote(Str(R<uintptr_t>(loc + kLocFile)));
    if (ldr) {
        const uintptr_t set = ldr + kLdrInstanceSet;
        snprintf(b, sizeof b,
                 ",\"loader\":{\"ptr\":%s,\"handler\":%s,\"cache\":%s,\"pfx\":%lld,\"resources\":%lld,\"handles\":%lld,\"file\":",
                 Ptr(ldr).c_str(), Ptr(R<uintptr_t>(ldr + kLdrHandler)).c_str(), Ptr(R<uintptr_t>(ldr + kLdrCache)).c_str(),
                 VecCount(set, 16), VecCount(set + 0x20, 16), VecCount(set + 0xa8, 8));
        o += b + game_jobs::Quote(Str(ldr + kLdrFilename)) + "}";
    } else {
        o += ",\"loader\":null";
    }
    return o + "}";
}

std::string ListJob(const std::string& filter) {
    const uintptr_t ctx = R<uintptr_t>(ExeAddress(kLocationSystem));
    if (!ctx) return Error("no location system (world not loaded)");
    const std::vector<uintptr_t> infos = LoadedInfos(ctx);
    const uintptr_t cache = R<uintptr_t>(ExeAddress(kGlobalCache));
    char b[256];
    snprintf(b, sizeof b, "{\"ok\":true,\"loaded\":%zu,\"releasing\":%lld,\"global_cache\":%s,\"locations\":[", infos.size(),
             VecCount(ctx + kCtxReleasing, 8), Ptr(cache).c_str());
    std::string o = b;
    int shown = 0;
    for (const uintptr_t info : infos) {
        const std::string title = Str(R<uintptr_t>(info + kInfoTitle));
        if (!filter.empty() && title.find(filter) == std::string::npos) continue;
        if (shown >= 300) break;  // keeps the reply under the line cap
        const uintptr_t loc = R<uintptr_t>(info + kInfoLocation);
        snprintf(b, sizeof b, "%s{\"info\":%s,\"type\":%d,\"flags\":\"%02x %02x\",\"async_deleting\":%u,\"title\":", shown ? "," : "",
                 Ptr(info).c_str(), R<uint8_t>(info + kInfoType), R<uint8_t>(info + kInfoFlags), R<uint8_t>(info + kInfoFlags2),
                 R<uint32_t>(info + kInfoAsyncDel));
        o += b + game_jobs::Quote(title) + (loc ? LocationFields(info, loc) : std::string(",\"loc\":null")) + "}";
        ++shown;
    }
    snprintf(b, sizeof b, "],\"shown\":%d}", shown);
    return o + b;
}

// --- loc objects ---------------------------------------------------------------------------------------------------------

struct MapView {
    uintptr_t lock = 0, buckets = 0;
    uint64_t count = 0, size = 0;
    bool ok() const { return lock && buckets && count && !(count & (count - 1)); }
};

MapView Map() {
    MapView m;
    m.lock = R<uintptr_t>(ExeAddress(kObjMapLock));
    m.count = R<uint64_t>(ExeAddress(kObjMapBucketCount));
    m.size = R<uint64_t>(ExeAddress(kObjMapSize));
    m.buckets = R<uintptr_t>(ExeAddress(kObjMapBuckets));
    return m;
}

// Live px of a map node, 0 when expired.
uintptr_t NodeAlive(uintptr_t node) {
    const uintptr_t px = R<uintptr_t>(node + 0x18), pn = R<uintptr_t>(node + 0x20);
    return px && pn && R<int>(pn + 8) > 0 ? px : 0;
}

// The map's object for `key` (exact key, its own bucket), 0 = no entry, 1 = an expired entry. Lock held by the caller.
uintptr_t MapLookup(const MapView& m, uint64_t key) {
    const uint64_t h = pm::ObjMapHash(key), b = h & (m.count - 1);
    const uintptr_t prev = R<uintptr_t>(m.buckets + b * 8);
    if (!prev) return 0;
    int guard = 0;
    for (uintptr_t node = R<uintptr_t>(prev); node && guard < 100000; node = R<uintptr_t>(node), ++guard) {
        const uint64_t nh = R<uint64_t>(node + 8);
        if ((nh & (m.count - 1)) != b) break;
        if (nh == h && R<uint64_t>(node + 0x10) == key) {
            const uintptr_t px = NodeAlive(node);
            return px ? px : 1;
        }
    }
    return 0;
}

// px of every object in the container tree (top-level + children, depth-first, at most kMaxTree).
void Tree(uintptr_t px, int depth, std::vector<uintptr_t>* out) {
    if (!px || out->size() >= kMaxTree || depth > 12) return;
    out->push_back(px);
    const uintptr_t b = R<uintptr_t>(px + kGoChildren), e = R<uintptr_t>(px + kGoChildren + 8);
    if (!b || e < b || (e - b) % 16 || (e - b) / 16 > 4096) return;
    for (uintptr_t it = b; it < e && out->size() < kMaxTree; it += 16) Tree(R<uintptr_t>(it), depth + 1, out);
}

std::string ObjectFields(const MapView& m, uintptr_t info, uintptr_t elem, int index, int* tree_size) {
    const uintptr_t px = R<uintptr_t>(elem), pn = R<uintptr_t>(elem + 8);
    char b[512];
    if (!px) {
        snprintf(b, sizeof b, "{\"i\":%d,\"px\":null}", index);
        return b;
    }
    const uint64_t key = R<uint64_t>(px + kGoId), ekey = R<uint64_t>(px + kGoEntityId);
    const uintptr_t owner = R<uintptr_t>(px + kGoOwner);
    uintptr_t hit = 0;
    if (m.ok()) {
        EnterCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
        hit = MapLookup(m, key);
        LeaveCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
    }
    std::vector<uintptr_t> tree;
    Tree(px, 0, &tree);
    *tree_size = static_cast<int>(tree.size());
    const uint8_t flags = R<uint8_t>(px + kGoFlags);
    const char* in_map = hit == px ? "self" : hit == 1 ? "expired" : hit ? "other" : "none";
    snprintf(b, sizeof b,
             "{\"i\":%d,\"px\":%s,\"oid\":\"%s\",\"ud\":%u,\"entity\":\"%s\",\"owner_ok\":%s,\"owner\":%s,\"in_map\":\"%s\","
             "\"uses\":%d,\"weak\":%d,\"tree\":%d,\"inited\":%s,\"deleting\":%s,\"cls\":",
             index, Ptr(px).c_str(), Hex(pm::Oid48FromKey(key), 12).c_str(), pm::UserDataOfKey(key),
             Hex(pm::Oid48FromKey(ekey), 12).c_str(), owner == info ? "true" : "false", Ptr(owner).c_str(), in_map,
             R<int>(pn + 8, -1), R<int>(pn + 0xc, -1), *tree_size, (flags & 0x10) ? "true" : "false",
             (flags & 0x80) ? "true" : "false");
    std::string o = b + game_jobs::Quote(ClassOf(px));
    const uintptr_t vt = R<uintptr_t>(px);
    if (vt && R<uintptr_t>(vt + 0x98) == ExeAddress(kRigidSetTransform)) {
        float t1[16] = {};
        Rd(px + kRigidT1, t1, sizeof t1);
        snprintf(b, sizeof b,
                 ",\"rigid\":{\"pos\":[%.2f,%.2f,%.2f],\"motion\":%d,\"model\":%s,\"model_instance\":%s,\"pfx\":%s,\"model_cls\":",
                 t1[12], t1[13], t1[14], R<uint16_t>(px + kRigidMotion) & 3, Ptr(R<uintptr_t>(px + kRigidModel)).c_str(),
                 Ptr(R<uintptr_t>(px + kRigidModelInst)).c_str(), Ptr(R<uintptr_t>(px + kRigidPfx)).c_str());
        o += b + game_jobs::Quote(ClassOf(R<uintptr_t>(px + kRigidModel))) + "}";
    }
    return o + "}";
}

// One walk over the object map: live objects whose owner is `info`, and how many of them `reached` does not hold.
void OwnedCounts(const MapView& m, uintptr_t info, std::vector<uintptr_t> reached, long long* owned, long long* unreached,
                 std::string* sample) {
    *owned = *unreached = 0;
    if (!m.ok()) {
        *owned = *unreached = -1;
        return;
    }
    std::sort(reached.begin(), reached.end());
    std::vector<uintptr_t> owned_px;
    EnterCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
    uint64_t walked = 0;
    for (uint64_t i = 0; i < m.count && walked <= m.size + 16; ++i) {
        const uintptr_t prev = R<uintptr_t>(m.buckets + i * 8);
        if (!prev) continue;
        for (uintptr_t node = R<uintptr_t>(prev); node; node = R<uintptr_t>(node)) {
            if ((R<uint64_t>(node + 8) & (m.count - 1)) != i) break;
            if (++walked > m.size + 16) break;
            const uintptr_t px = NodeAlive(node);
            if (px && R<uintptr_t>(px + kGoOwner) == info) owned_px.push_back(px);
        }
    }
    LeaveCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
    *owned = static_cast<long long>(owned_px.size());
    int listed = 0;
    for (const uintptr_t px : owned_px) {
        if (std::binary_search(reached.begin(), reached.end(), px)) continue;
        ++*unreached;
        if (listed++ < 8) {
            const uint64_t key = R<uint64_t>(px + kGoId);
            *sample += std::string(sample->empty() ? "" : ",") + "{\"oid\":\"" + Hex(pm::Oid48FromKey(key), 12) + "\",\"cls\":" +
                       game_jobs::Quote(ClassOf(px)) + "}";
        }
    }
}

std::string ObjectsJob(const std::string& name, int max) {
    const uintptr_t ctx = R<uintptr_t>(ExeAddress(kLocationSystem));
    if (!ctx) return Error("no location system (world not loaded)");
    const MapView m = Map();
    std::string o = "{\"ok\":true,\"locations\":[";
    int matched = 0;
    for (const uintptr_t info : LoadedInfos(ctx)) {
        const std::string title = Str(R<uintptr_t>(info + kInfoTitle));
        if (title.find(name) == std::string::npos) continue;
        if (matched >= 4) break;
        const uintptr_t loc = R<uintptr_t>(info + kInfoLocation);
        o += std::string(matched++ ? "," : "") + "{\"title\":" + game_jobs::Quote(title) + ",\"info\":" + Ptr(info) +
             ",\"type\":" + std::to_string(R<uint8_t>(info + kInfoType));
        if (!loc || R<uintptr_t>(loc) != ExeAddress(kLocationVtable)) {
            o += ",\"loc\":" + Ptr(loc) + ",\"error\":\"no CLocation (vtable check failed)\"}";
            continue;
        }
        const int state = R<int>(loc + kLocState, -1);
        const uintptr_t b = R<uintptr_t>(loc + kLocObjects), e = R<uintptr_t>(loc + kLocObjects + 8);
        const long long n = VecCount(loc + kLocObjects, 16);
        o += ",\"state\":" + std::to_string(state) + ",\"state_name\":\"" + StateName(state) + "\",\"objects\":" + std::to_string(n);
        if (state != 4 || n < 0) {  // only a loaded location's container is stable (loading writes it from a worker thread)
            o += ",\"note\":\"not in state 4 (loaded): container not walked\"}";
            continue;
        }
        std::vector<uintptr_t> reached;
        std::string list;
        int i = 0, total_tree = 0;
        for (uintptr_t it = b; it < e; it += 16, ++i) {
            if (i < max) {
                int ts = 0;
                list += std::string(i ? "," : "") + ObjectFields(m, info, it, i, &ts);
            }
            Tree(R<uintptr_t>(it), 0, &reached);
        }
        total_tree = static_cast<int>(reached.size());
        long long owned = 0, unreached = 0;
        std::string sample;
        OwnedCounts(m, info, reached, &owned, &unreached, &sample);
        o += ",\"tree_total\":" + std::to_string(total_tree) + ",\"owned_in_map\":" + std::to_string(owned) +
             ",\"owned_not_in_tree\":" + std::to_string(unreached) + ",\"not_in_tree_sample\":[" + sample + "],\"list\":[" +
             list + "]}";
    }
    return o + "],\"matched\":" + std::to_string(matched) + "}";
}

// --- LO-1 / LO-2: lo load / delete / add / rm ---------------------------------------------------------------------------------
//
// Loader (traced: CEntityProvider<CPlayerSpawnManager>::Update 0x140b15380, lo12_a.c): engine operator new (0x140002350, 0x53a0
// bytes) + CEntityResourceLoader ctor FUN_14047f390 (CResourceLoader(container 0) + entity 0 + vtable 0x142378ec8);
// SetResourceCache FUN_1405108c0 (+0x5388), load flags +0x5318 = 2, SetPrio FUN_140510960 (+0x5378) with the default prio
// FUN_140510890; CResourceLoader::LoadResources 0x140563460 (ldr, CSharedString* path, 0x537): the streamer request for the
// SARC (+ a patched TOC), filename into +0x110. The loader then runs by itself (streamer callbacks; the provider's per-frame
// "UpdateLoading" FUN_140510a30 is an empty profiler scope in retail), so a poll only reads its flags (live_locations_math.h
// LoaderFlags). Done -> vtable +0x08 StopLoading (as the provider); delete = vtable +0x00 (scalar deleting dtor, flag 1) once
// no streamer request is in flight (FUN_140510840), as CEntityProvider::_StopLoading 0x140af7f10.
//
// Create (LO doc §3.3; CPlayerSpawnManager::EntityLoaded 0x140b14980 and CSpawnFactoryImpl::Spawn 0x140f09a90 run the same
// calls): per root node of the entity: IGameObjectFactory::CreateObject 0x14053ed50 ([0x142f17ed8], out, &_class_hash) (it
// also sets the weak this) -> SetProperties vtable +0x30 (container, ctx: owner = ctx +0x18, CGameObject::SetProperties
// 0x1405042f0 writes it to +0x50; the object map entry is written here) -> deferred: +0x40 ? +0x38 + FUN_1404ccbe0 ->
// CGameObject::CreateHierarchy 0x140507300 -> InitTransform +0x90 (world) -> CreateHierarchyTransforms 0x1404e6260; then per
// root InitHierarchy FUN_1404ed7a0 (update ctx), PostInitHierarchy FUN_1404d6040, +0x150 unless flags +0xc4 bit 5; then
// CGameObjectContainer::AddObject 0x140555290 (push_back into CLocation +0x18; it grows the engine's own vector).
// Context SGameObjectSetPropertiesContext (FUN_1404ccf90 + FUN_1404cd020): +0 cache, +8 0, +0x10 0 (static BFBC: our props
// locations have no MDIC), +0x18 owner SLocationInfo*, +0x20 byte DoNotCopyContainer = 1, +0x28.. batches 0. Update context
// (FUN_1404ccf70 + FUN_1404ccff0): ints 0, +0x10 cache, +0x18 0.

namespace lm = jc3mod::live_locations_math;

constexpr uintptr_t kEngineNew = 0x140002350, kLoaderCtor = 0x14047f390, kSetCache = 0x1405108c0, kDefaultPrio = 0x140510890,
                    kSetPrio = 0x140510960, kLoadResources = 0x140563460;
constexpr uintptr_t kFactory = 0x142f17ed8, kCreateObject = 0x14053ed50, kClearDeferred = 0x1404ccbe0,
                    kCreateHierarchy = 0x140507300, kCreateHierarchyTransforms = 0x1404e6260, kInitHierarchy = 0x1404ed7a0,
                    kPostInitHierarchy = 0x1404d6040, kAddObject = 0x140555290;
constexpr size_t kLdrSize = 0x53a0, kLdrLoadFlags = 0x5318, kLdrFailed = 0x529d, kLdrTotal = 0x52f0, kLdrProcessed = 0x5308,
                 kLdrReqSarc = 0x52a0, kLdrReqToc = 0x52c8, kLdrEntity = 0x5398, kEntLoaded = 0x18;
constexpr size_t kGoParent = 0x70;
// LO-3 instances (final PDB): GetNextUniqueObjectUserData 0x140555910 (ScopedUserData through a hidden pointer),
// ~ScopedUserData 0x140555900 (FreeUniqueObjectUserData of its word), FixProperties 0x14047f410 (container {base, node}, word):
// what CExportedEntity::LoadExportedEntity and the spawn factory run so every load / spawn has its own keys.
constexpr uintptr_t kNextUserData = 0x140555910, kScopedUserDataDtor = 0x140555900, kFixProperties = 0x14047f410;
constexpr uintptr_t kMapInsert = 0x1405034b0, kMapErase = 0x140500670;  // CGameObjectMap::insert / erase (final PDB): lo rekey
constexpr int kMaxLoaders = 512;  // one per model the editor placed this session (the tick deletes unused ones)
constexpr ULONGLONG kDeleteGraceMs = 500;  // objects expired this long before their loader goes (deferred deletes, render frames)

// MSVC std::string in its heap form (capacity > 15): what LoadResources reads through the CSharedString (a pointer to it).
struct EngineString {
    const char* ptr;
    uint64_t pad;
    uint64_t size, cap;
};

struct Added {  // one root object created by `lo add` (weak reference held: pn +0x0c raised)
    uintptr_t px = 0, pn = 0, info = 0;
    uint64_t key = 0;
    std::string cls, title;
    bool removed = false;
};

enum class LState { kLoading, kLoaded, kFailed };
const char* LStateName(LState s) { return s == LState::kLoading ? "loading" : s == LState::kLoaded ? "loaded" : "failed"; }

struct Loader {
    int req = 0;
    std::string path;
    std::unique_ptr<char[]> chars;
    EngineString es{};
    const EngineString* shared = nullptr;  // the "CSharedString" LoadResources takes a pointer to
    uintptr_t ldr = 0;
    LState state = LState::kLoading;
    bool stopped = false;
    ULONGLONG t0 = 0, ms = 0, expired_at = 0;
    int roots = -1;
    long long pfx = -1, resources = -1, handles = -1;
    std::vector<std::vector<float>> worlds;  // root worlds as the bundle has them (the first add patches them in place)
    std::vector<Added> added;
    bool gc = false;    // created by `lo add PATH`: deleted by the tick once nothing uses it (no registry entry, no object alive)
    bool used = false;  // an add used it (a fresh `lo load` is never collected before its first add)
};

std::mutex g_lo;  // all of it is touched by game jobs (one game thread); the lock only orders them with nothing else
std::map<int, Loader> g_loaders;
int g_next_req = 1;
struct LoStats {
    unsigned long long created = 0, deleted = 0, failed = 0, added = 0, removed = 0, create_faults = 0, readds = 0;
} g_stats;
std::vector<uintptr_t> g_kept;  // pn of half-built objects whose creation faulted: never released (a deleter could fault too)

bool AddEnabled() { return config::GateOn(config::Gate::kLiveLocationsAdd); }

// --- SEH-guarded engine calls (no C++ objects in here) ---

bool CallNewLoader(uintptr_t* out) {
    __try {
        void* m = reinterpret_cast<void* (*)(size_t)>(ExeAddress(kEngineNew))(kLdrSize);
        if (!m) return false;
        reinterpret_cast<void* (*)(void*)>(ExeAddress(kLoaderCtor))(m);
        *out = reinterpret_cast<uintptr_t>(m);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// 1 = request issued, 0 = LoadResources refused, -1 = fault.
int CallStartLoad(uintptr_t ldr, uintptr_t cache, const EngineString* const* shared) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, uintptr_t)>(ExeAddress(kSetCache))(ldr, cache);
        *reinterpret_cast<uint32_t*>(ldr + kLdrLoadFlags) = 2;
        const uint32_t prio = reinterpret_cast<uint32_t (*)()>(ExeAddress(kDefaultPrio))();
        reinterpret_cast<void (*)(uintptr_t, uint32_t)>(ExeAddress(kSetPrio))(ldr, prio);
        const uint64_t r = reinterpret_cast<uint64_t (*)(uintptr_t, const void*, uint32_t)>(ExeAddress(kLoadResources))(ldr, shared, 0x537);
        return (r & 0xff) ? 1 : 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return -1;
    }
}

bool CallVirtual0(uintptr_t obj, size_t slot) {
    __try {
        const uintptr_t vt = *reinterpret_cast<const uintptr_t*>(obj);
        reinterpret_cast<void (*)(uintptr_t)>(*reinterpret_cast<const uintptr_t*>(vt + slot))(obj);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallDeleteLoader(uintptr_t ldr) {
    __try {
        const uintptr_t vt = *reinterpret_cast<const uintptr_t*>(ldr);
        reinterpret_cast<void* (*)(uintptr_t, uint32_t)>(*reinterpret_cast<const uintptr_t*>(vt))(ldr, 1);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

lm::LoaderFlags ReadFlags(uintptr_t ldr) {
    lm::LoaderFlags f;
    f.failed = R<uint8_t>(ldr + kLdrFailed) != 0;
    f.creating = R<uint64_t>(ldr + kLdrProcessed) < R<uint64_t>(ldr + kLdrTotal);
    f.requests = R<int>(ldr + kLdrReqSarc) != 0 || R<int>(ldr + kLdrReqToc) != 0;
    const uintptr_t ent = R<uintptr_t>(ldr + kLdrEntity);
    f.entity = ent != 0;
    f.entity_loaded = ent && R<uint8_t>(ent + kEntLoaded) != 0;
    return f;
}

// The entity's root container {base, node} (CExportedEntity +0 -> CCopiedRuntimeContainer {base, node}).
bool EntityRoot(uintptr_t ldr, uintptr_t* base, uintptr_t* node) {
    const uintptr_t ent = R<uintptr_t>(ldr + kLdrEntity), rc = R<uintptr_t>(ent);
    *base = R<uintptr_t>(rc);
    *node = R<uintptr_t>(rc + 8);
    return *base && *node;
}

// Strong reference dropped (boost sp_counted_base: use +8, weak +0xc; dispose vtable +8, destroy +0x10, as the engine's inlined
// shared_ptr destructors).
bool ReleaseStrong(uintptr_t pn) {
    __try {
        if (InterlockedDecrement(reinterpret_cast<volatile LONG*>(pn + 8)) == 0) {
            const uintptr_t vt = *reinterpret_cast<const uintptr_t*>(pn);
            reinterpret_cast<void (*)(uintptr_t)>(*reinterpret_cast<const uintptr_t*>(vt + 8))(pn);
            if (InterlockedDecrement(reinterpret_cast<volatile LONG*>(pn + 0xc)) == 0)
                reinterpret_cast<void (*)(uintptr_t)>(*reinterpret_cast<const uintptr_t*>(vt + 0x10))(pn);
        }
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool ReleaseWeak(uintptr_t pn) {
    __try {
        if (InterlockedDecrement(reinterpret_cast<volatile LONG*>(pn + 0xc)) == 0) {
            const uintptr_t vt = *reinterpret_cast<const uintptr_t*>(pn);
            reinterpret_cast<void (*)(uintptr_t)>(*reinterpret_cast<const uintptr_t*>(vt + 0x10))(pn);
        }
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool Alive(uintptr_t pn) { return pn && R<int>(pn + 8) > 0; }

// Steps of one root up to the transforms; returns 0 = done, -1 = the factory knows no such class, else the step that faulted.
int CreateRoot(uintptr_t factory, uint32_t cls, const uintptr_t rc[2], void* ctx, const float world[16], uintptr_t sp[2]) {
    volatile int step = 1;
    __try {
        reinterpret_cast<void* (*)(uintptr_t, uintptr_t*, const uint32_t*, const char*)>(ExeAddress(kCreateObject))(factory, sp, &cls, nullptr);
        const uintptr_t px = sp[0];
        if (!px) return -1;
        const uintptr_t vt = *reinterpret_cast<const uintptr_t*>(px);
        auto slot = [vt](size_t s) { return *reinterpret_cast<const uintptr_t*>(vt + s); };
        step = 2;
        reinterpret_cast<void (*)(uintptr_t, const uintptr_t*, void*)>(slot(0x30))(px, rc, ctx);
        step = 3;
        if (reinterpret_cast<bool (*)(uintptr_t)>(slot(0x40))(px)) {
            reinterpret_cast<void (*)(uintptr_t)>(slot(0x38))(px);
            reinterpret_cast<void (*)(uintptr_t)>(ExeAddress(kClearDeferred))(px);
        }
        step = 4;
        reinterpret_cast<void (*)(uintptr_t, const uintptr_t*, void*)>(ExeAddress(kCreateHierarchy))(px, rc, ctx);
        step = 5;
        reinterpret_cast<void (*)(uintptr_t, const float*)>(slot(0x90))(px, world);
        step = 6;
        reinterpret_cast<void (*)(uintptr_t)>(ExeAddress(kCreateHierarchyTransforms))(px);
        return 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return step;
    }
}

// InitHierarchy / PostInitHierarchy / updates; 0 = done, else the faulting step (10 + n).
int InitRoot(uintptr_t px, void* uctx) {
    volatile int step = 11;
    __try {
        reinterpret_cast<void (*)(uintptr_t, void*)>(ExeAddress(kInitHierarchy))(px, uctx);
        step = 12;
        reinterpret_cast<void (*)(uintptr_t)>(ExeAddress(kPostInitHierarchy))(px);
        step = 13;
        if (!(*reinterpret_cast<const uint8_t*>(px + kGoFlags) & 0x20)) {
            const uintptr_t vt = *reinterpret_cast<const uintptr_t*>(px);
            reinterpret_cast<void (*)(uintptr_t)>(*reinterpret_cast<const uintptr_t*>(vt + 0x150))(px);
        }
        return 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return step;
    }
}

bool CallAddObject(uintptr_t vec, const uintptr_t sp[2]) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, const uintptr_t*)>(ExeAddress(kAddObject))(vec, sp);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool RaiseWeak(uintptr_t pn) {
    __try {
        InterlockedIncrement(reinterpret_cast<volatile LONG*>(pn + 0xc));
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// Removes element `i` of the container at `vec` (begin, end, cap) like vector::erase; out = the removed {px, pn}.
bool EraseFromContainer(uintptr_t vec, size_t i, uintptr_t out[2]) {
    __try {
        uintptr_t* v = reinterpret_cast<uintptr_t*>(vec);
        const size_t n = (v[1] - v[0]) / 16;
        if (!lm::EraseAt(reinterpret_cast<uintptr_t*>(v[0]), n, i, out)) return false;
        v[1] -= 16;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// --- helpers on the game thread ---

std::string Key16(uint64_t k) { return Hex(k, 16); }

std::string PrivateBytesJson() {
    PROCESS_MEMORY_COUNTERS_EX pm{};
    pm.cb = sizeof pm;
    if (!K32GetProcessMemoryInfo(GetCurrentProcess(), reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&pm), sizeof pm))
        return "\"private_bytes\":null,\"working_set\":null";
    return "\"private_bytes\":" + std::to_string(pm.PrivateUsage) + ",\"working_set\":" + std::to_string(pm.WorkingSetSize);
}

int AliveCount(const Loader& l) {
    int n = 0;
    for (const Added& a : l.added) n += Alive(a.pn) ? 1 : 0;
    return n;
}

std::string LoaderJson(const Loader& l) {
    char b[512];
    snprintf(b, sizeof b,
             "{\"req\":%d,\"state\":\"%s\",\"ldr\":%s,\"ms\":%llu,\"roots\":%d,\"set\":{\"pfx\":%lld,\"resources\":%lld,\"handles\":%lld},"
             "\"objects\":%zu,\"alive\":%d,\"path\":",
             l.req, LStateName(l.state), Ptr(l.ldr).c_str(), l.ms, l.roots, l.pfx, l.resources, l.handles, l.added.size(), AliveCount(l));
    std::string o = b + game_jobs::Quote(l.path);
    if (l.ldr && l.state != LState::kLoaded) {  // the raw flags while it is not loaded: what a stuck / failed load looked like
        const lm::LoaderFlags f = ReadFlags(l.ldr);
        snprintf(b, sizeof b,
                 ",\"flags\":{\"failed\":%d,\"creating\":%d,\"requests\":%d,\"entity\":%d,\"entity_loaded\":%d,\"total\":%llu,\"processed\":%llu,"
                 "\"req_sarc\":%d,\"req_toc\":%d}",
                 f.failed, f.creating, f.requests, f.entity, f.entity_loaded, R<uint64_t>(l.ldr + kLdrTotal), R<uint64_t>(l.ldr + kLdrProcessed),
                 R<int>(l.ldr + kLdrReqSarc), R<int>(l.ldr + kLdrReqToc));
        o += b;
    }
    return o + "}";
}

// Job: a new loader on `path` (into the global cache). Reply {"ok","req"} or an error.
std::string StartJob(const std::string& path, int* req_out) {
    std::lock_guard<std::mutex> lk(g_lo);
    if (static_cast<int>(g_loaders.size()) >= kMaxLoaders) return Error("too many loaders alive (" + std::to_string(kMaxLoaders) + "): lo delete some");
    const uintptr_t cache = R<uintptr_t>(ExeAddress(kGlobalCache));
    if (!cache || !R<uintptr_t>(ExeAddress(kLocationSystem))) return Error("no world loaded (no global resource cache)");
    const int req = g_next_req++;
    Loader& l = g_loaders[req];
    l.req = req;
    l.path = path;
    l.chars.reset(new char[path.size() + 1]);
    memcpy(l.chars.get(), path.c_str(), path.size() + 1);
    l.es.ptr = l.chars.get();
    l.es.size = path.size();
    l.es.cap = path.size() < 16 ? 16 : path.size();
    l.shared = &l.es;
    l.t0 = GetTickCount64();
    if (!CallNewLoader(&l.ldr)) {
        g_loaders.erase(req);
        return Error("CEntityResourceLoader allocation / ctor faulted");
    }
    ++g_stats.created;
    const int r = CallStartLoad(l.ldr, cache, &l.shared);
    if (r != 1) {
        l.state = LState::kFailed;
        ++g_stats.failed;
        if (CallVirtual0(l.ldr, 8)) l.stopped = true;
        *req_out = req;
        return Error(r < 0 ? "LoadResources faulted" : "LoadResources refused the path");
    }
    LOG("live_locations: lo load %d '%s' (loader %p)", req, path.c_str(), reinterpret_cast<void*>(l.ldr));
    *req_out = req;
    return "{\"ok\":true,\"req\":" + std::to_string(req) + "}";
}

// Job: poll a loader; on the transition to loaded / failed it stops the loader's streaming (as the provider).
std::string PollJob(int req) {
    std::lock_guard<std::mutex> lk(g_lo);
    auto it = g_loaders.find(req);
    if (it == g_loaders.end()) return Error("no loader " + std::to_string(req));
    Loader& l = it->second;
    if (l.state == LState::kLoading) {
        const lm::LoaderFlags f = ReadFlags(l.ldr);
        const lm::LoadState s = lm::StateOf(f);
        if (s != lm::LoadState::kLoading) {
            l.ms = GetTickCount64() - l.t0;
            if (s == lm::LoadState::kFailed) {
                l.state = LState::kFailed;
                ++g_stats.failed;
            } else {
                l.state = LState::kLoaded;
                uintptr_t base = 0, node = 0;
                if (EntityRoot(l.ldr, &base, &node)) {
                    lm::Node n{};
                    if (Rd(node, &n, sizeof n)) l.roots = n.children;
                }
                const uintptr_t set = l.ldr + kLdrInstanceSet;
                l.pfx = VecCount(set, 16);
                l.resources = VecCount(set + 0x20, 16);
                l.handles = VecCount(set + 0xa8, 8);
                LOG("live_locations: lo load %d done in %llu ms, %d roots", req, l.ms, l.roots);
            }
            // a failed load stops streaming now; a loaded one keeps its loader untouched until `lo delete` (StopLoading there)
            if (s == lm::LoadState::kFailed && !l.stopped && CallVirtual0(l.ldr, 8)) l.stopped = true;
        }
    }
    return "{\"ok\":true,\"loader\":" + LoaderJson(l) + "}";
}

// The near CLocation of a loaded own location whose title matches `want`, in state 4. Empty error = found.
std::string FindTarget(const std::string& want, uintptr_t* info_out, uintptr_t* loc_out, std::string* title_out) {
    const uintptr_t ctx = R<uintptr_t>(ExeAddress(kLocationSystem));
    if (!ctx) return "no location system (world not loaded)";
    std::vector<std::string> hits;
    for (const uintptr_t info : LoadedInfos(ctx)) {
        const std::string title = Str(R<uintptr_t>(info + kInfoTitle));
        if (!lm::TitleMatches(title, want)) continue;
        const uintptr_t loc = R<uintptr_t>(info + kInfoLocation);
        if (!loc || R<uintptr_t>(loc) != ExeAddress(kLocationVtable) || R<uintptr_t>(loc + kLocInfo) != info) continue;
        if (R<int>(loc + kLocType, -1) != 1) continue;  // near (.nl): the far info of the same title has no objects
        hits.push_back(title);
        *info_out = info;
        *loc_out = loc;
        *title_out = title;
    }
    if (hits.empty()) return "location '" + want + "' has no loaded near location here (stand next to it; LO-4 adds the stream-in registry)";
    if (hits.size() > 1) {
        std::string l;
        for (const std::string& h : hits) l += (l.empty() ? "" : ", ") + h;
        return "location '" + want + "' is ambiguous: " + l;
    }
    if (!lm::IsOwnTitle(*title_out)) return "'" + *title_out + "' is a vanilla location: refused for now (LO-6)";
    const int state = R<int>(*loc_out + kLocState, -1);
    if (state != 4) return "'" + *title_out + "' is " + StateName(state) + ", not loaded: try again in a moment";
    return "";
}

// One step of deleting a loader (game thread): "deleted" / "waiting" (streamer request in flight, objects just expired) or an
// error (objects of it alive). `why` gets the waiting reason.
enum class DelStep { kDeleted, kWaiting, kRefused, kFault };
DelStep DeleteStep(Loader& l, std::string* why) {
    const int alive = AliveCount(l);
    if (alive) return *why = std::to_string(alive) + " object(s) of loader " + std::to_string(l.req) + " alive: lo rm them first (or unload their location)", DelStep::kRefused;
    const ULONGLONG now = GetTickCount64();
    if (!l.added.empty()) {
        if (!l.expired_at) l.expired_at = now;
        for (const Added& a : l.added) {  // the owners' deferred deletes must be done (SLocationInfo +0x10)
            if (R<uint32_t>(a.info + kInfoAsyncDel)) return *why = "async deletes", DelStep::kWaiting;
        }
        if (now - l.expired_at < kDeleteGraceMs) return *why = "grace", DelStep::kWaiting;
    }
    if (!l.stopped) {
        if (!CallVirtual0(l.ldr, 8)) return *why = "StopLoading faulted", DelStep::kFault;
        l.stopped = true;
    }
    if (ReadFlags(l.ldr).requests) return *why = "streamer", DelStep::kWaiting;
    if (!CallDeleteLoader(l.ldr)) return *why = "loader destructor faulted (loader dropped)", DelStep::kFault;
    for (const Added& a : l.added) ReleaseWeak(a.pn);
    LOG("live_locations: lo delete %d", l.req);
    ++g_stats.deleted;
    return DelStep::kDeleted;
}

// --- LO-4 registry ------------------------------------------------------------------------------------------------------------
//
// An add with `keep` is registered: the DLL re-creates it (same ids, same pose, same user-data word) each time its location is
// loaded again (a new CLocation for the info in state 4), until `lo rm` / `lo forget` / `lo clear`, or a `reload locations` of
// that location (the files are the truth then: the editor's sync installed them; location_reload.cpp calls OnReloadFlagged). An
// object destroyed in the game (an exploded barrel) stays gone until its location reloads, as a file object does. The entry
// holds its loader (no `lo delete` while referenced) and, for `inst` adds, its ScopedUserData word (the word stays reserved
// while the objects are away, so no other spawn takes it).

enum class RState { kLive, kAway, kDead, kFailed };
const char* RStateName(RState s) { return s == RState::kLive ? "live" : s == RState::kAway ? "away" : s == RState::kDead ? "dead" : "failed"; }

struct Reg {
    int id = 0, req = 0;
    int root = -1;  // `each`: the one root of the bundle this entry is (-1 = all of them)
    std::string title, tag, error;
    uintptr_t info = 0, loc = 0;  // the CLocation the current objects were pushed into
    bool has_pose = false, inst = false, scoped = false;
    float pose[16] = {};
    uint16_t ud = 0;
    std::vector<uint64_t> keys;   // root keys (after FixProperties)
    std::vector<uintptr_t> pns;   // the current objects' count blocks (weak refs held through Loader::added)
    RState state = RState::kAway;
    int readds = 0;
};
std::map<int, Reg> g_regs;
int g_next_reg = 1;
bool g_tick_added = false;

bool CallNextUserData(uint16_t* out) {
    __try {
        alignas(8) uint16_t s[4] = {};
        reinterpret_cast<void (*)(uint16_t*)>(ExeAddress(kNextUserData))(s);  // ScopedUserData returned through a hidden pointer
        *out = s[0];
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallFreeUserData(uint16_t ud) {
    __try {
        alignas(8) uint16_t s[4] = {ud, 0, 0, 0};
        reinterpret_cast<void (*)(uint16_t*)>(ExeAddress(kScopedUserDataDtor))(s);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallFixProperties(uintptr_t base, uintptr_t node, uint16_t ud) {
    __try {
        uintptr_t rc[2] = {base, node};
        reinterpret_cast<void (*)(uintptr_t*, uint16_t)>(ExeAddress(kFixProperties))(rc, ud);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void DropReg(std::map<int, Reg>::iterator it, const char* why) {
    if (it->second.scoped) CallFreeUserData(it->second.ud);
    LOG("live_locations: registry %d (%s, %s) dropped: %s", it->first, it->second.tag.c_str(), it->second.title.c_str(), why);
    g_regs.erase(it);
}

// The root keys a registered add will have (FixProperties with `ud` when inst), read from the loaded entity, in the bundle's order.
std::vector<uint64_t> RootKeys(uintptr_t ldr, bool inst, uint16_t ud) {
    std::vector<uint64_t> keys;
    uintptr_t ubase = 0, unode = 0;
    if (!EntityRoot(ldr, &ubase, &unode)) return keys;
    const uint8_t* base = reinterpret_cast<const uint8_t*>(ubase);
    const lm::Node* root = reinterpret_cast<const lm::Node*>(unode);
    for (unsigned i = 0; i < root->children && i < 256; ++i) {
        const uint64_t k = lm::ObjectIdProp(base, lm::Child(base, root, i));
        keys.push_back(inst ? lm::RekeyUd(k, ud) : k);
    }
    return keys;
}

// --- create / erase (game thread, g_lo held) -------------------------------------------------------------------------------------

// The top-level object holding `px` (itself when it has no parent).
uintptr_t TopOf(uintptr_t px) {
    for (int i = 0; i < 16; ++i) {
        const uintptr_t parent = R<uintptr_t>(px + kGoParent);
        if (!parent) return px;
        px = parent;
    }
    return px;
}

// Erases a top-level object of a loaded own location from its container and releases the container's reference (the
// per-object step of UpdateUnloading). Empty = done; else why not. *title_out = its location.
std::string EraseTop(uintptr_t px, std::string* title_out, std::string* cls_out, bool* ours_out, uintptr_t* pn_out, long long* left) {
    const uintptr_t info = R<uintptr_t>(px + kGoOwner);
    if (!info) return "has no owner location (a spawned object: lspawn rm)";
    const std::string title = Str(R<uintptr_t>(info + kInfoTitle));
    *title_out = title;
    if (!lm::IsOwnTitle(title)) return "belongs to vanilla '" + title + "': refused for now (LO-6)";
    const uintptr_t loc = R<uintptr_t>(info + kInfoLocation);
    if (!loc || R<uintptr_t>(loc) != ExeAddress(kLocationVtable) || R<uintptr_t>(loc + kLocInfo) != info) return "'" + title + "' has no CLocation";
    if (R<int>(loc + kLocState, -1) != 4) return "'" + title + "' is not in state loaded";
    const uintptr_t b = R<uintptr_t>(loc + kLocObjects);
    const long long n = VecCount(loc + kLocObjects, 16);
    if (n < 0) return "container not readable";
    long long at = -1;
    for (long long i = 0; i < n; ++i) {
        if (R<uintptr_t>(b + 16 * i) == px) {
            at = i;
            break;
        }
    }
    if (at < 0) {
        const uintptr_t parent = R<uintptr_t>(px + kGoParent);
        return "is not a top-level object of '" + title + "'" + (parent ? " (a child: remove its root " + Key16(R<uint64_t>(parent + kGoId)) + ")" : "");
    }
    uintptr_t gone[2] = {};
    if (!EraseFromContainer(loc + kLocObjects, static_cast<size_t>(at), gone)) return "container erase faulted";
    *cls_out = ClassOf(px);
    bool ours = false;  // then our weak reference keeps the count block readable after the release
    for (auto& kv : g_loaders) {
        for (Added& a : kv.second.added) {
            if (a.pn == gone[1] && !a.removed) a.removed = ours = true;
        }
    }
    if (!ReleaseStrong(gone[1])) return "release faulted";
    ++g_stats.removed;
    *ours_out = ours;
    *pn_out = gone[1];
    *left = VecCount(loc + kLocObjects, 16);
    return "";
}

struct Created {
    int pushed = 0;
    unsigned roots = 0;           // in the bundle
    std::vector<unsigned> index;  // the root of each of keys / pns
    std::string list, problems, dup;
    std::vector<uint64_t> keys;
    std::vector<uintptr_t> pns;
};

// The §3.3 sequence for every root of loader `l` into `loc` (info `info`, title `title`): FixProperties(ud) first when `fix`,
// the duplicate-key check (or, with `replace`, removal of the live objects holding the bundle's ids), create, init, push. only >= 0: that
// root alone (a registry entry of `each`).
Created CreateInto(Loader& l, uintptr_t info, uintptr_t loc, const std::string& title, const float* pose, bool fix, uint16_t ud, bool replace,
                   int only = -1) {
    Created out;
    auto problem = [&out](const std::string& s) { out.problems += std::string(out.problems.empty() ? "" : ",") + game_jobs::Quote(s); };
    uintptr_t ubase = 0, unode = 0;
    if (!EntityRoot(l.ldr, &ubase, &unode)) return problem("the loaded entity has no property container"), out;
    const uint8_t* base = reinterpret_cast<const uint8_t*>(ubase);
    const lm::Node* root = reinterpret_cast<const lm::Node*>(unode);
    out.roots = root->children;
    if (!root->children) return problem("the bundle's .epe has no objects"), out;
    if (root->children > 256) return problem("the bundle's .epe has more than 256 roots"), out;
    if (only >= static_cast<int>(root->children)) return problem("the bundle has no root " + std::to_string(only)), out;
    const auto wanted = [only](unsigned i) { return only < 0 || i == static_cast<unsigned>(only); };
    if (fix && !CallFixProperties(ubase, unode, ud)) return problem("FixProperties faulted"), out;
    // duplicate keys: SetProperties would silently take the map entry of a live object (LO doc §5)
    std::vector<uint64_t> ids;
    for (unsigned i = 0; i < root->children; ++i) {
        if (wanted(i)) lm::CollectIds(base, lm::Child(base, root, i), &ids);
    }
    const MapView m = Map();
    if (!m.ok()) return problem("object map not readable"), out;
    std::vector<uintptr_t> hits;
    EnterCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
    for (const uint64_t k : ids) {
        const uintptr_t hit = MapLookup(m, k);
        if (hit > 1) {
            hits.push_back(hit);
            if (hits.size() <= 8) out.dup += std::string(out.dup.empty() ? "" : ",") + "\"" + Key16(k) + "\"";
        }
    }
    LeaveCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
    if (!hits.empty() && replace) {  // LO-3 replace: the objects holding these ids go first (their roots, whole)
        std::vector<uintptr_t> tops;
        for (const uintptr_t h : hits) {
            const uintptr_t t = TopOf(h);
            if (std::find(tops.begin(), tops.end(), t) == tops.end()) tops.push_back(t);
        }
        for (const uintptr_t t : tops) {
            std::string tt, cls;
            bool ours = false;
            uintptr_t pn = 0;
            long long left = 0;
            const std::string why = EraseTop(t, &tt, &cls, &ours, &pn, &left);
            if (!why.empty()) return problem("replace: " + Key16(R<uint64_t>(t + kGoId)) + " " + why), out;
        }
        hits.clear();
        out.dup.clear();
    }
    if (!hits.empty()) {
        problem(std::to_string(hits.size()) + " object id(s) of the bundle are in use by live objects (already added? lo rm it first, or add with replace / inst)");
        return out;
    }
    if (l.worlds.empty()) {  // the bundle's own root worlds, kept before the first add writes the placed ones into the data
        for (unsigned i = 0; i < root->children; ++i) {
            std::vector<float> w(16, 0.0f);
            w[0] = w[5] = w[10] = w[15] = 1.0f;
            if (const float* p = lm::MatrixProp(base, lm::Child(base, root, i))) memcpy(w.data(), p, 64);
            l.worlds.push_back(w);
        }
    }
    const uintptr_t cache = R<uintptr_t>(ExeAddress(kGlobalCache)), factory = R<uintptr_t>(ExeAddress(kFactory));
    if (!factory) return problem("no game object factory"), out;
    alignas(16) uint8_t ctx[0x50] = {};
    memcpy(ctx + 0x00, &cache, 8);
    memcpy(ctx + 0x18, &info, 8);
    ctx[0x20] = 1;
    alignas(16) uint8_t uctx[0x20] = {};
    memcpy(uctx + 0x10, &cache, 8);
    struct Made {
        uintptr_t sp[2];
        unsigned index;
    };
    std::vector<Made> made;
    for (unsigned i = 0; i < root->children; ++i) {
        if (!wanted(i)) continue;
        const lm::Node* n = lm::Child(base, root, i);
        uint32_t cls = 0;
        if (const uint8_t* v = lm::FindProp(base, n, lm::kClassHashProp)) {
            cls = lm::PropValue(v);
        } else if (const char* s = lm::StringProp(base, n, lm::kClassProp)) {
            cls = live_terrain_math::HashLittle(s, strlen(s));
        } else {
            problem("root " + std::to_string(i) + ": no _class_hash / _class");
            continue;
        }
        float world[16];
        lm::RootWorld(l.worlds[i].data(), pose, world);
        if (float* p = lm::MatrixProp(base, n)) memcpy(p, world, sizeof world);  // classes that read `world` in SetProperties
        const uintptr_t rc[2] = {ubase, reinterpret_cast<uintptr_t>(n)};
        Made mk{{0, 0}, i};
        const int r = CreateRoot(factory, cls, rc, ctx, world, mk.sp);
        if (r == -1) {
            problem("root " + std::to_string(i) + ": the factory has no class " + Hex(cls, 8));
            continue;
        }
        if (r != 0) {
            ++g_stats.create_faults;
            if (mk.sp[1]) g_kept.push_back(mk.sp[1]);  // half built: never released
            problem("root " + std::to_string(i) + ": create faulted at step " + std::to_string(r) + " (object kept unreleased)");
            continue;
        }
        made.push_back(mk);
    }
    for (Made& mk : made) {
        const int r = InitRoot(mk.sp[0], uctx);
        if (r != 0) {
            ++g_stats.create_faults;
            g_kept.push_back(mk.sp[1]);
            problem("root " + std::to_string(mk.index) + ": init faulted at step " + std::to_string(r) + " (object kept unreleased)");
        }
    }
    for (Made& mk : made) {
        if (std::find(g_kept.begin(), g_kept.end(), mk.sp[1]) != g_kept.end()) continue;
        if (!CallAddObject(loc + kLocObjects, mk.sp)) {
            g_kept.push_back(mk.sp[1]);
            problem("root " + std::to_string(mk.index) + ": AddObject faulted (object kept unreleased)");
            continue;
        }
        Added a;
        a.px = mk.sp[0];
        a.pn = mk.sp[1];
        a.info = info;
        a.title = title;
        a.key = R<uint64_t>(a.px + kGoId);
        a.cls = ClassOf(a.px);
        RaiseWeak(a.pn);         // our weak reference ...
        ReleaseStrong(a.pn);     // ... instead of the factory's strong one: the container owns it now (use count >= 1 left)
        l.added.push_back(a);
        l.used = true;
        ++g_stats.added;
        ++out.pushed;
        out.keys.push_back(a.key);
        out.pns.push_back(a.pn);
        out.index.push_back(mk.index);
        std::vector<uintptr_t> tree;
        Tree(a.px, 0, &tree);
        EnterCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
        const uintptr_t hit = MapLookup(m, a.key);
        LeaveCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
        char b[384];
        snprintf(b, sizeof b,
                 "%s{\"root\":%u,\"oid\":\"%s\",\"oid_raw\":\"%s\",\"ud\":%u,\"px\":%s,\"tree\":%zu,\"owner_ok\":%s,\"in_map\":\"%s\",\"uses\":%d,\"cls\":",
                 out.list.empty() ? "" : ",", mk.index, Hex(pm::Oid48FromKey(a.key), 12).c_str(), Key16(a.key).c_str(),
                 pm::UserDataOfKey(a.key), Ptr(a.px).c_str(), tree.size(), R<uintptr_t>(a.px + kGoOwner) == info ? "true" : "false",
                 hit == a.px ? "self" : hit == 1 ? "expired" : hit ? "other" : "none", R<int>(a.pn + 8, -1));
        out.list += b + game_jobs::Quote(a.cls) + "}";
    }
    return out;
}

std::string KeysJson(const std::vector<uint64_t>& keys) {
    std::string o = "[";
    for (size_t i = 0; i < keys.size(); ++i) o += std::string(i ? "," : "") + "\"" + Key16(keys[i]) + "\"";
    return o + "]";
}

std::string RegJson(const Reg& r) {
    char b[256];
    snprintf(b, sizeof b, "{\"reg\":%d,\"req\":%d,\"state\":\"%s\",\"ud\":%u,\"inst\":%s,\"readds\":%d,\"keys\":", r.id, r.req, RStateName(r.state), r.ud,
             r.inst ? "true" : "false", r.readds);
    std::string o = b + KeysJson(r.keys) + ",\"tag\":" + game_jobs::Quote(r.tag) + ",\"loc\":" + game_jobs::Quote(r.title);
    if (r.has_pose) {
        char p[96];
        snprintf(p, sizeof p, ",\"pos\":[%.2f,%.2f,%.2f]", r.pose[12], r.pose[13], r.pose[14]);
        o += p;
    }
    if (!r.error.empty()) o += ",\"error\":" + game_jobs::Quote(r.error);
    return o + "}";
}

// Registry entries `pred` selects: their live objects erased (rm) or only forgotten. Returns the count. `gone`: gets the keys of the erased ones.
template <class Pred>
int DropRegs(Pred pred, bool erase_objects, const char* why, std::string* detail, std::vector<uint64_t>* gone = nullptr) {
    int n = 0;
    for (auto it = g_regs.begin(); it != g_regs.end();) {
        if (!pred(it->second)) {
            ++it;
            continue;
        }
        if (erase_objects) {
            for (const uint64_t k : it->second.keys) live_roads::ForgetKept(k);
            if (gone) gone->insert(gone->end(), it->second.keys.begin(), it->second.keys.end());
            for (const uintptr_t pn : it->second.pns) {
                if (!Alive(pn)) continue;
                for (auto& kv : g_loaders) {
                    for (const Added& a : kv.second.added) {
                        if (a.pn != pn || a.removed) continue;
                        std::string t, cls;
                        bool ours = false;
                        uintptr_t pn_gone = 0;
                        long long left = 0;
                        const std::string e = EraseTop(a.px, &t, &cls, &ours, &pn_gone, &left);
                        if (!e.empty() && detail) *detail += std::string(detail->empty() ? "" : "; ") + Key16(a.key) + " " + e;
                        break;
                    }
                }
            }
        }
        DropReg(it++, why);
        ++n;
    }
    return n;
}

// Job: `lo add`. With `keep` a location that is not loaded (or still loading) only registers the add (created when it is loaded;
// the reply says "pending" and gives the keys the objects will have).
std::string AddJob(int req, const std::string& want, bool has_pose, const std::vector<float>& pose, bool inst, bool keep, bool replace, bool each,
                   const std::string& tag, bool gc) {
    std::lock_guard<std::mutex> lk(g_lo);
    auto it = g_loaders.find(req);
    if (it == g_loaders.end()) return Error("no loader " + std::to_string(req));
    Loader& l = it->second;
    if (l.state != LState::kLoaded) return Error(std::string("loader ") + std::to_string(req) + " is " + LStateName(l.state));
    if (l.stopped) return Error("no loader " + std::to_string(req) + " (being deleted)");  // HandleLo loads the bundle again
    if (gc) l.gc = true;
    uintptr_t info = 0, loc = 0;
    std::string title;
    const std::string err = FindTarget(want, &info, &loc, &title);
    const bool pend = !err.empty() && keep && want.find('/') != std::string::npos && lm::IsOwnTitle(want) &&
                      (err.find("no loaded near location") != std::string::npos || err.find("not loaded") != std::string::npos);
    if (!err.empty() && !pend) return Error(err);
    uint16_t ud = 0;
    if (inst && !CallNextUserData(&ud)) return Error("GetNextUniqueObjectUserData faulted");
    if (replace) {  // the older entries of these ids go: only the new objects come back with their location; so do their kept road edits
        const std::vector<uint64_t> ids = RootKeys(l.ldr, false, 0);
        DropRegs([&ids](const Reg& r) { return std::any_of(r.keys.begin(), r.keys.end(), [&ids](uint64_t k) { return std::find(ids.begin(), ids.end(), k) != ids.end(); }); },
                 false, "lo add replace", nullptr);
        for (const uint64_t k : ids) live_roads::ForgetKept(k);
        if (pend) {  // (into a location that is not loaded: CreateInto does not run now, the live objects of these ids go here)
            const MapView m = Map();
            for (const uint64_t k : ids) {
                if (!m.ok()) break;
                EnterCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
                const uintptr_t px = MapLookup(m, k);
                LeaveCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
                std::string t, cls;
                bool ours = false;
                uintptr_t pn = 0;
                long long left = 0;
                const std::string why = px > 1 ? EraseTop(TopOf(px), &t, &cls, &ours, &pn, &left) : "";
                if (!why.empty()) return Error("lo add replace: " + Key16(k) + " " + why);
            }
        }
    }
    // One entry for the bundle, or (`each`) one per root: keys / pns / roots run in the same order. Returns their JSON.
    const auto keep_entries = [&](const std::string& in, const std::vector<uint64_t>& keys, const std::vector<uintptr_t>& pns, const std::vector<unsigned>& roots) {
        std::string js;
        for (size_t i = 0; i < (each ? keys.size() : 1); ++i) {
            Reg r;
            r.id = g_next_reg++;
            r.req = req;
            r.title = in;
            r.tag = tag;
            r.has_pose = has_pose;
            if (has_pose) memcpy(r.pose, pose.data(), sizeof r.pose);
            r.inst = inst;
            r.ud = ud;
            r.scoped = inst;
            r.keys = each ? std::vector<uint64_t>{keys[i]} : keys;
            if (each) r.root = static_cast<int>(roots[i]);
            if (!pend) {
                r.info = info;
                r.loc = loc;
                r.pns = each ? std::vector<uintptr_t>{pns[i]} : pns;
                r.state = RState::kLive;
            }
            js += std::string(js.empty() ? "" : ",") + RegJson(r);
            g_regs[r.id] = r;
        }
        return each ? "\"regs\":[" + js + "]" : "\"reg\":" + js;
    };
    if (pend) {
        const std::vector<uint64_t> keys = RootKeys(l.ldr, inst, ud);
        std::vector<unsigned> roots(keys.size());
        for (size_t i = 0; i < roots.size(); ++i) roots[i] = static_cast<unsigned>(i);
        l.used = true;
        const std::string j = keep_entries(want, keys, {}, roots);
        LOG("live_locations: lo add %d -> '%s' registered (%s): created when it is loaded", req, want.c_str(), err.c_str());
        return "{\"ok\":true,\"pending\":true,\"req\":" + std::to_string(req) + ",\"ud\":" + std::to_string(ud) + ",\"keys\":" + KeysJson(keys) +
               ",\"why\":" + game_jobs::Quote(err) + "," + j + "}";
    }
    const Created c = CreateInto(l, info, loc, title, has_pose ? pose.data() : nullptr, inst, ud, replace);
    LOG("live_locations: lo add %d -> '%s': %d of %u root(s)%s", req, title.c_str(), c.pushed, c.roots, inst ? " (instance)" : "");
    std::string regj;
    if (c.pushed && keep) {
        regj = keep_entries(title, c.keys, c.pns, c.index);
    } else if (inst) {
        CallFreeUserData(ud);  // not kept: the objects hold the word themselves (SetObjectIDAndAlias)
    }
    char b[256];
    snprintf(b, sizeof b, "{\"ok\":%s,\"req\":%d,\"roots\":%u,\"added\":%d,\"ud\":%u,\"container\":%lld,\"loc\":", c.pushed && c.problems.empty() ? "true" : "false",
             req, c.roots, c.pushed, ud, VecCount(loc + kLocObjects, 16));
    std::string o = b + game_jobs::Quote(title) + ",\"objects\":[" + c.list + "]";
    if (!regj.empty()) o += "," + regj;
    if (!c.dup.empty()) o += ",\"in_use\":[" + c.dup + "]";
    if (!c.problems.empty()) o += ",\"error\":" + game_jobs::Quote(c.pushed ? "partly added" : "nothing added") + ",\"problems\":[" + c.problems + "]";
    return o + "}";
}

// `gone`: gets the keys of what was taken away (or is only registered: its location is not loaded).
std::string RmJob(uint64_t key, const std::string& tag, std::vector<uint64_t>* gone) {
    std::lock_guard<std::mutex> lk(g_lo);
    if (!tag.empty()) {
        std::string detail;
        const int n = DropRegs([&tag](const Reg& r) { return r.tag == tag; }, true, "lo rm tag", &detail, gone);
        if (!n) return Error("no registry entry with tag " + tag);
        return "{\"ok\":" + std::string(detail.empty() ? "true" : "false") + ",\"tag\":" + game_jobs::Quote(tag) + ",\"dropped\":" + std::to_string(n) +
               (detail.empty() ? "" : ",\"error\":" + game_jobs::Quote(detail)) + "}";
    }
    const std::string ks = Key16(key);
    live_roads::ForgetKept(key);  // (a road piece: its kept curve goes with it)
    const int forgotten = DropRegs([key](const Reg& r) { return std::find(r.keys.begin(), r.keys.end(), key) != r.keys.end(); }, false, "lo rm", nullptr);
    const MapView m = Map();
    if (!m.ok()) return Error("object map not readable");
    EnterCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
    const uintptr_t px = MapLookup(m, key);
    LeaveCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
    if (px <= 1) {
        if (forgotten) gone->push_back(key);
        if (forgotten) return "{\"ok\":true,\"oid_raw\":\"" + ks + "\",\"alive\":false,\"forgotten\":" + std::to_string(forgotten) + "}";
        return Error("no live object with key " + ks);
    }
    std::string title, cls;
    bool ours = false;
    uintptr_t pn = 0;
    long long left = 0;
    const std::string why = EraseTop(px, &title, &cls, &ours, &pn, &left);
    if (!why.empty()) return Error(ks + " " + why);
    gone->push_back(key);
    LOG("live_locations: lo rm %s ('%s', %s)", ks.c_str(), title.c_str(), cls.c_str());
    const uintptr_t info = R<uintptr_t>(px + kGoOwner);
    char o[360];
    snprintf(o, sizeof o, "{\"ok\":true,\"oid\":\"%s\",\"oid_raw\":\"%s\",\"container\":%lld,\"ours\":%s,\"alive\":%s,\"forgotten\":%d,\"async_deleting\":%u,\"cls\":",
             Hex(pm::Oid48FromKey(key), 12).c_str(), ks.c_str(), left, ours ? "true" : "false", ours ? (Alive(pn) ? "true" : "false") : "null", forgotten,
             R<uint32_t>(info + kInfoAsyncDel));
    return o + game_jobs::Quote(cls) + ",\"loc\":" + game_jobs::Quote(title) + "}";
}

// `lo rm KEY KEY ...`: all of them in one job (the pieces of a road go in one frame); {"ok" (every one), "removed", "results": one reply per KEY}.
std::string RmKeysJob(const std::vector<uint64_t>& keys, const std::string& tag, bool handover) {
    std::vector<uint64_t> gone;
    if (keys.size() <= 1) {
        const std::string r = RmJob(keys.empty() ? 0 : keys[0], tag, &gone);
        if (!handover) live_roads::RoadsGone(gone);
        return r;
    }
    std::string list;
    size_t done = 0;
    for (const uint64_t k : keys) {
        const std::string r = RmJob(k, "", &gone);
        done += r.rfind("{\"ok\":true", 0) == 0;
        list += (list.empty() ? "" : ",") + r;
    }
    live_roads::RoadsGone(gone);
    return "{\"ok\":" + std::string(done == keys.size() ? "true" : "false") + ",\"removed\":" + std::to_string(done) + ",\"results\":[" + list + "]}";
}

// `lo forget all | KEY | LOCATION | tag=TEXT`: registry entries dropped, their objects stay (until their location unloads).
std::string ForgetJob(const std::string& what) {
    std::lock_guard<std::mutex> lk(g_lo);
    int n = 0;
    if (what == "all") {
        n = DropRegs([](const Reg&) { return true; }, false, "lo forget all", nullptr);
    } else if (what.rfind("tag=", 0) == 0) {
        const std::string tag = what.substr(4);
        n = DropRegs([&tag](const Reg& r) { return r.tag == tag; }, false, "lo forget tag", nullptr);
    } else {
        uint64_t key = 0;
        const bool is_key = what.find('/') == std::string::npos && what.find('_') == std::string::npos && lm::ParseKey(what, &key);
        n = DropRegs([&](const Reg& r) {
            return is_key ? std::find(r.keys.begin(), r.keys.end(), key) != r.keys.end() : lm::TitleMatches(r.title, what);
        }, false, "lo forget", nullptr);
    }
    return "{\"ok\":true,\"forgotten\":" + std::to_string(n) + ",\"left\":" + std::to_string(g_regs.size()) + "}";
}

// `lo clear`: every registered add removed from the game and forgotten (an editor that starts over).
std::string ClearJob() {
    std::lock_guard<std::mutex> lk(g_lo);
    std::string detail;
    std::vector<uint64_t> gone;
    const int n = DropRegs([](const Reg&) { return true; }, true, "lo clear", &detail, &gone);
    live_roads::RoadsGone(gone);
    return "{\"ok\":true,\"dropped\":" + std::to_string(n) + (detail.empty() ? "" : ",\"warning\":" + game_jobs::Quote(detail)) + "}";
}

std::string ListLoJob() {
    std::lock_guard<std::mutex> lk(g_lo);
    std::string o = "{\"ok\":true,\"loaders\":[";
    bool first = true;
    for (const auto& kv : g_loaders) {
        const Loader& l = kv.second;
        std::string j = LoaderJson(l);
        j.pop_back();
        j += std::string(",\"gc\":") + (l.gc ? "true" : "false") + ",\"added\":[";
        int shown = 0;
        for (size_t i = 0; i < l.added.size(); ++i) {
            const Added& a = l.added[i];
            if (!Alive(a.pn) && l.added.size() > 32) continue;  // re-adds pile up dead records: list the live ones then
            j += std::string(shown++ ? "," : "") + "{\"oid\":\"" + Hex(pm::Oid48FromKey(a.key), 12) + "\",\"oid_raw\":\"" + Key16(a.key) +
                 "\",\"alive\":" + (Alive(a.pn) ? "true" : "false") + ",\"removed\":" + (a.removed ? "true" : "false") +
                 ",\"cls\":" + game_jobs::Quote(a.cls) + ",\"loc\":" + game_jobs::Quote(a.title) + "}";
        }
        o += std::string(first ? "" : ",") + j + "]}";
        first = false;
    }
    o += "],\"registry\":[";
    first = true;
    for (const auto& kv : g_regs) {
        o += std::string(first ? "" : ",") + RegJson(kv.second);
        first = false;
    }
    return o + "]}";
}

std::string StatsJob() {
    std::lock_guard<std::mutex> lk(g_lo);
    int alive = 0, loading = 0;
    for (const auto& kv : g_loaders) {
        alive += AliveCount(kv.second);
        loading += kv.second.state == LState::kLoading ? 1 : 0;
    }
    int live = 0, away = 0;
    for (const auto& kv : g_regs) {
        live += kv.second.state == RState::kLive ? 1 : 0;
        away += kv.second.state == RState::kAway ? 1 : 0;
    }
    char b[512];
    snprintf(b, sizeof b,
             "{\"ok\":true,\"loaders_live\":%zu,\"loading\":%d,\"loaders_created\":%llu,\"loaders_deleted\":%llu,\"loads_failed\":%llu,"
             "\"objects_added\":%llu,\"objects_removed\":%llu,\"objects_alive\":%d,\"create_faults\":%llu,\"kept_unreleased\":%zu,"
             "\"registry\":%zu,\"registry_live\":%d,\"registry_away\":%d,\"readds\":%llu,",
             g_loaders.size(), loading, g_stats.created, g_stats.deleted, g_stats.failed, g_stats.added, g_stats.removed, alive,
             g_stats.create_faults, g_kept.size(), g_regs.size(), live, away, g_stats.readds);
    return b + PrivateBytesJson() + "}";
}

// Job: delete a loader (one step; DriveDelete repeats it).
std::string DeleteJob(int req) {
    std::lock_guard<std::mutex> lk(g_lo);
    auto it = g_loaders.find(req);
    if (it == g_loaders.end()) return Error("no loader " + std::to_string(req));
    for (const auto& kv : g_regs) {
        if (kv.second.req == req) return Error("loader " + std::to_string(req) + " is held by registry entry " + std::to_string(kv.first) + " (lo rm / lo forget it first)");
    }
    std::string why;
    switch (DeleteStep(it->second, &why)) {
    case DelStep::kDeleted:
        g_loaders.erase(it);
        return "{\"ok\":true,\"state\":\"deleted\"}";
    case DelStep::kWaiting:
        return "{\"ok\":true,\"state\":\"waiting\",\"why\":" + game_jobs::Quote(why) + "}";
    case DelStep::kFault:
        if (why.find("dropped") != std::string::npos) g_loaders.erase(it);
        return Error(why);
    default:
        return Error(why);
    }
}

// --- blink fix: lo rekey ------------------------------------------------------------------------------------------------------------
//
// A live copy takes the keys the build gave its entity, in place: CGameObjectMap::erase (0x140500670: this, SObjectID, CGameObject*;
// removes the entry only if it is that object, FreeUniqueObjectUserData of its word) -> m_ObjectID (+0xa6) = NEW ->
// CGameObjectMap::insert (0x1405034b0: this, SObjectID, weak_ptr* swapped in; IncreaseObjectUserDataUseCount of the new word), the
// same two calls SetObjectIDAndAlias / ~CGameObject make. `this` = the map object at 0x142d587d0 (its critical section first, the
// unordered_map at +8). With the copies under the build's keys the settle needs no `reload locations` of their location: the game's
// objects already are what the file holds (the editor pairs the keys: its live record and objects.json, same node order).

bool CallRekey(uintptr_t map, uintptr_t px, uint64_t old_key, uint64_t new_key, uintptr_t pn) {
    __try {
        reinterpret_cast<bool (*)(uintptr_t, uint64_t, uintptr_t)>(ExeAddress(kMapErase))(map, old_key, px);
        *reinterpret_cast<uint64_t*>(px + kGoId) = new_key;
        InterlockedIncrement(reinterpret_cast<volatile LONG*>(pn + 0xc));  // the weak reference insert takes over
        uintptr_t wp[2] = {px, pn};
        reinterpret_cast<void (*)(uintptr_t, uint64_t, uintptr_t*)>(ExeAddress(kMapInsert))(map, new_key, wp);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

std::string RekeyJob(const std::vector<uint64_t>& pairs) {
    std::lock_guard<std::mutex> lk(g_lo);
    const MapView m = Map();
    if (!m.ok()) return Error("object map not readable");
    const uintptr_t map = ExeAddress(kObjMapLock);
    std::string list;
    int done = 0, skipped = 0;
    for (size_t i = 0; i + 1 < pairs.size(); i += 2) {
        const uint64_t ok_ = pairs[i], nk = pairs[i + 1];
        EnterCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
        const uintptr_t px = MapLookup(m, ok_), other = MapLookup(m, nk);
        LeaveCriticalSection(reinterpret_cast<CRITICAL_SECTION*>(m.lock));
        std::string why;
        const uintptr_t pn = px > 1 ? R<uintptr_t>(px + 0x68) : 0;
        if (px <= 1 && other <= 1) {  // an id of the bundle that is no game object (a sub-node the factory does not create): nothing to move
            ++skipped;
            continue;
        }
        if (px <= 1) why = "no live object (the new key is held: already moved?)";
        else if (other > 1 && other != px) why = "the new key is held by another live object";
        else if (R<uint64_t>(px + kGoId) != ok_) why = "object id differs from the key";
        else if (R<uintptr_t>(px + 0x60) != px || !pn) why = "no weak this";
        else if (!lm::IsOwnTitle(Str(R<uintptr_t>(R<uintptr_t>(px + kGoOwner) + kInfoTitle)))) why = "not an object of an own location";
        else if (!CallRekey(map, px, ok_, nk, pn)) why = "map call faulted";
        if (why.empty()) {
            ++done;
            for (auto& kv : g_regs) {
                for (uint64_t& k : kv.second.keys) k = k == ok_ ? nk : k;
            }
            for (auto& kv : g_loaders) {
                for (Added& a : kv.second.added) a.key = a.key == ok_ ? nk : a.key;
            }
        }
        list += std::string(list.empty() ? "" : ",") + "{\"old\":\"" + Key16(ok_) + "\",\"new\":\"" + Key16(nk) + "\",\"ok\":" + (why.empty() ? "true" : "false") +
                (why.empty() ? "" : ",\"error\":" + game_jobs::Quote(why)) + "}";
    }
    LOG("live_locations: lo rekey %d of %zu (%d not game objects)", done, pairs.size() / 2, skipped);
    return "{\"ok\":" + std::string(done + skipped == static_cast<int>(pairs.size() / 2) ? "true" : "false") + ",\"rekeyed\":" + std::to_string(done) +
           ",\"skipped\":" + std::to_string(skipped) + ",\"pairs\":[" + list + "]}";
}

// --- LO-4 per-frame tick (kLocationUnload, game thread) --------------------------------------------------------------------------

// Every loaded own near location by exact title: {info, CLocation in state 4 (0 when not yet)}.
void LoadedOwnNear(std::map<std::string, std::pair<uintptr_t, uintptr_t>>* out) {
    const uintptr_t ctx = R<uintptr_t>(ExeAddress(kLocationSystem));
    if (!ctx) return;
    for (const uintptr_t info : LoadedInfos(ctx)) {
        const uintptr_t loc = R<uintptr_t>(info + kInfoLocation);
        if (!loc || R<uintptr_t>(loc) != ExeAddress(kLocationVtable) || R<uintptr_t>(loc + kLocInfo) != info) continue;
        if (R<int>(loc + kLocType, -1) != 1) continue;
        const std::string title = Str(R<uintptr_t>(info + kInfoTitle));
        if (!lm::IsOwnTitle(title)) continue;
        (*out)[title] = {info, R<int>(loc + kLocState, -1) == 4 ? loc : 0};
    }
}

void Tick() {
    std::lock_guard<std::mutex> lk(g_lo);
    if (g_regs.empty() && g_loaders.empty()) return;
    // loaders the editor's adds created, no longer referenced and with no object alive: deleted (one step per frame)
    for (auto it = g_loaders.begin(); it != g_loaders.end();) {
        Loader& l = it->second;
        bool held = !l.gc || !l.used || l.state != LState::kLoaded;
        for (const auto& kv : g_regs) held = held || kv.second.req == l.req;
        if (held || AliveCount(l)) {
            ++it;
            continue;
        }
        std::string why;
        const DelStep s = DeleteStep(l, &why);
        if (s == DelStep::kDeleted || (s == DelStep::kFault && why.find("dropped") != std::string::npos)) {
            LOG("live_locations: loader %d (%s) deleted: nothing uses it any more", l.req, l.path.c_str());
            it = g_loaders.erase(it);
            continue;
        }
        if (s == DelStep::kFault) l.gc = false;  // never retried
        ++it;
    }
    if (g_regs.empty() || !AddEnabled()) return;
    std::map<std::string, std::pair<uintptr_t, uintptr_t>> loaded;
    bool have_loaded = false;
    for (auto& kv : g_regs) {
        Reg& r = kv.second;
        if (r.state == RState::kLive || r.state == RState::kDead) {
            const bool same = r.loc && R<uintptr_t>(r.info + kInfoLocation) == r.loc && R<uintptr_t>(r.loc) == ExeAddress(kLocationVtable) &&
                              R<int>(r.loc + kLocState, -1) == 4;
            if (!same) {
                r.state = RState::kAway;  // its location unloaded (the objects went with it): back when it is loaded again
                LOG("live_locations: registry %d (%s): location '%s' unloaded, the add waits for it", r.id, r.tag.c_str(), r.title.c_str());
            } else if (r.state == RState::kLive) {
                bool any = false;
                for (const uintptr_t pn : r.pns) any = any || Alive(pn);
                if (!any) {
                    r.state = RState::kDead;  // destroyed / removed in the game: back with the next load of its location, as a file object
                    LOG("live_locations: registry %d (%s): its objects are gone (destroyed?): back when '%s' loads again", r.id, r.tag.c_str(), r.title.c_str());
                }
            }
        }
        if (r.state != RState::kAway) continue;
        if (!have_loaded) {
            LoadedOwnNear(&loaded);
            have_loaded = true;
        }
        auto at = loaded.find(r.title);
        if (at == loaded.end() || !at->second.second) continue;  // not loaded / still loading
        auto lit = g_loaders.find(r.req);
        if (lit == g_loaders.end() || lit->second.state != LState::kLoaded) {
            r.state = RState::kFailed;
            r.error = "its loader is gone";
            continue;
        }
        const Created c = CreateInto(lit->second, at->second.first, at->second.second, r.title, r.has_pose ? r.pose : nullptr, r.inst, r.ud, false, r.root);
        if (!c.pushed) {
            r.state = RState::kFailed;  // not retried every frame: `lo list` shows why
            r.error = c.problems.empty() ? "nothing added" : c.problems;
            LOG("live_locations: registry %d (%s): re-add into '%s' failed: %s", r.id, r.tag.c_str(), r.title.c_str(), r.error.c_str());
            editor_link::PushEvent("{\"ev\":\"lo\",\"what\":\"readd\",\"ok\":false,\"reg\":" + std::to_string(r.id) + ",\"tag\":" + game_jobs::Quote(r.tag) +
                                   ",\"error\":" + game_jobs::Quote(r.error) + "}");
            continue;
        }
        r.info = at->second.first;
        r.loc = at->second.second;
        r.pns = c.pns;
        r.keys = c.keys;
        r.state = RState::kLive;
        ++r.readds;
        ++g_stats.readds;
        LOG("live_locations: registry %d (%s): re-added %d object(s) into '%s' (re-add %d)", r.id, r.tag.c_str(), c.pushed, r.title.c_str(), r.readds);
        editor_link::PushEvent("{\"ev\":\"lo\",\"what\":\"readd\",\"ok\":true,\"reg\":" + std::to_string(r.id) + ",\"tag\":" + game_jobs::Quote(r.tag) +
                               ",\"keys\":" + KeysJson(r.keys) + ",\"loc\":" + game_jobs::Quote(r.title) + "}");
    }
}

void EnsureTick() {
    std::lock_guard<std::mutex> lk(g_lo);
    if (!g_tick_added) g_tick_added = game_jobs::AddTick(game_jobs::kLocationUnload, &Tick);
}

// --- command-thread drivers (they wait; every engine touch is a game job at the location-update point) ---

bool JsonOk(const std::string& r) { return r.find("\"ok\":true") != std::string::npos; }
bool Has(const std::string& r, const char* s) { return r.find(s) != std::string::npos; }

// Deletes a loader, waiting for its streamer requests / grace (at most `ms`). The last reply.
std::string DriveDelete(int req, unsigned ms) {
    const ULONGLONG t0 = GetTickCount64();
    std::string r;
    for (;;) {
        r = game_jobs::Run(game_jobs::kLocationUnload, "lo delete", [req] { return DeleteJob(req); }, 3000);
        if (!JsonOk(r) || Has(r, "\"deleted\"")) return r;
        if (GetTickCount64() - t0 > ms) return Error("loader " + std::to_string(req) + " not deleted after " + std::to_string(ms) + " ms: " + r);
        Sleep(16);
    }
}

// Starts a load and waits for loaded / failed. Failure and timeout delete the loader. *req_out = the request (0 = none left).
std::string DriveLoad(const std::string& path, unsigned timeout_ms, int* req_out) {
    int req = 0;
    std::string r = game_jobs::Run(game_jobs::kLocationUnload, "lo load", [path, &req] { return StartJob(path, &req); }, 3000);
    *req_out = 0;
    if (!JsonOk(r)) {
        if (req) DriveDelete(req, 3000);
        return r;
    }
    const ULONGLONG t0 = GetTickCount64();
    for (;;) {
        r = game_jobs::Run(game_jobs::kLocationUnload, "lo poll", [req] { return PollJob(req); }, 3000);
        if (!JsonOk(r)) return r;
        if (Has(r, "\"state\":\"loaded\"")) {
            *req_out = req;
            return r;
        }
        const bool failed = Has(r, "\"state\":\"failed\""), late = GetTickCount64() - t0 > timeout_ms;
        if (failed || late) {
            const size_t at = r.find("\"loader\":");
            const std::string last = at == std::string::npos ? "null" : r.substr(at + 9, r.size() - at - 10);  // its flags
            const std::string d = DriveDelete(req, 3000);
            return "{\"ok\":false,\"error\":\"" +
                   (failed ? std::string("the bundle did not load (missing file or not an entity bundle?)")
                           : "not loaded after " + std::to_string(timeout_ms) + " ms (missing file?)") +
                   "\",\"req\":" + std::to_string(req) + ",\"deleted\":" + (Has(d, "\"deleted\"") ? "true" : "false") + ",\"loader\":" + last + "}";
        }
        Sleep(16);
    }
}

// A loaded loader of `path` (a later `lo add` of the same bundle reuses it), 0 = none.
int LoadedLoaderOf(const std::string& path) {
    const std::string r = game_jobs::Run(game_jobs::kLocationUnload, "lo find", [path] {
        std::lock_guard<std::mutex> lk(g_lo);
        for (const auto& kv : g_loaders) {
            if (kv.second.path == path && kv.second.state == LState::kLoaded && !kv.second.stopped) return "{\"ok\":true,\"req\":" + std::to_string(kv.first) + "}";
        }
        return std::string("{\"ok\":true,\"req\":0}");
    }, 3000);
    const size_t at = r.find("\"req\":");
    return at == std::string::npos ? 0 : atoi(r.c_str() + at + 6);
}

}  // namespace

std::string Handle(const std::vector<std::string>& a) {
    if (!Enabled()) return Error("location probe is off: " + config::GateOff(config::Gate::kLiveLocations));
    const char* usage = "usage: loc list [FILTER] | loc objects NAME [MAX]  (read-only)";
    if (a.size() < 2) return Error(usage);
    if (a[1] == "list" && a.size() <= 3) {
        const std::string filter = a.size() == 3 ? a[2] : "";
        return game_jobs::Run(game_jobs::kLocationUnload, "loc list", [filter] { return ListJob(filter); }, 3000);
    }
    if (a[1] == "objects" && (a.size() == 3 || a.size() == 4)) {
        int max = a.size() == 4 ? atoi(a[3].c_str()) : 100;
        max = max < 0 ? 0 : max > 400 ? 400 : max;
        const std::string name = a[2];
        return game_jobs::Run(game_jobs::kLocationUnload, "loc objects", [name, max] { return ObjectsJob(name, max); }, 3000);
    }
    return Error(usage);
}

std::string HandleLo(const std::vector<std::string>& a) {
    if (!Enabled()) return Error("live locations are off: " + config::GateOff(config::Gate::kLiveLocations));
    lm::Command c;
    std::string err;
    if (!lm::Parse(a, &c, &err)) return Error(err);
    if (c.kind == lm::Command::kList)
        return game_jobs::Run(game_jobs::kLocationUnload, "lo list", [] { return ListLoJob(); }, 3000);
    if (c.kind == lm::Command::kStats)
        return game_jobs::Run(game_jobs::kLocationUnload, "lo stats", [] { return StatsJob(); }, 3000);
    if (!AddEnabled()) return Error("lo load / add / rm / delete are off: " + config::GateOff(config::Gate::kLiveLocationsAdd));
    EnsureTick();
    switch (c.kind) {
    case lm::Command::kLoad: {
        int req = 0;
        return DriveLoad(c.path, c.timeout_ms, &req);
    }
    case lm::Command::kDelete:
        return DriveDelete(c.req, 5000);
    case lm::Command::kAdd: {
        const std::string loc = c.location, tag = c.tag;
        const bool has_pose = c.has_pose, inst = c.inst, keep = c.keep, replace = c.replace, each = c.each;
        const std::vector<float> pose(c.pose, c.pose + 16);
        auto add = [&](int req, bool gc) {
            return game_jobs::Run(game_jobs::kLocationUnload, "lo add",
                                  [=] { return AddJob(req, loc, has_pose, pose, inst, keep, replace, each, tag, gc); }, 3000);
        };
        if (c.req) return add(c.req, false);
        // a loaded loader of the path is reused; one that the tick deleted meanwhile ("no loader") is loaded again
        if (const int req = LoadedLoaderOf(c.path)) {
            const std::string r = add(req, true);
            if (!Has(r, "\"error\":\"no loader ")) return r;
        }
        int req = 0;
        const std::string load = DriveLoad(c.path, c.timeout_ms, &req);
        if (!req) return load;
        return add(req, true);
    }
    case lm::Command::kRm: {
        const std::vector<uint64_t> keys = c.keys;
        const std::string tag = c.tag;
        const bool handover = c.handover;
        return game_jobs::Run(game_jobs::kLocationUnload, "lo rm", [keys, tag, handover] { return RmKeysJob(keys, tag, handover); }, 3000);
    }
    case lm::Command::kForget: {
        const std::string what = c.what;
        return game_jobs::Run(game_jobs::kLocationUnload, "lo forget", [what] { return ForgetJob(what); }, 3000);
    }
    case lm::Command::kRekey: {
        const std::vector<uint64_t> pairs = c.rekey;
        return game_jobs::Run(game_jobs::kLocationUnload, "lo rekey", [pairs] { return RekeyJob(pairs); }, 3000);
    }
    case lm::Command::kClear:
        return game_jobs::Run(game_jobs::kLocationUnload, "lo clear", [] { return ClearJob(); }, 3000);
    default:
        return Error(lm::Usage());
    }
}

bool Streaming() {
    const uintptr_t ctx = R<uintptr_t>(ExeAddress(kLocationSystem));
    if (!ctx) return false;
    for (const uintptr_t info : LoadedInfos(ctx)) {
        const uintptr_t loc = R<uintptr_t>(info + kInfoLocation);
        if ((R<uint8_t>(info + kInfoFlags) & 0x0c) || (loc && R<int>(loc + kLocState, 4) != 4)) return true;  // (queued for load 0x04 / unload 0x08)
    }
    return false;
}

void OnReloadFlagged(const char* title) {
    if (!title) return;
    std::lock_guard<std::mutex> lk(g_lo);
    const std::string t = title;
    DropRegs([&t](const Reg& r) { return r.title == t; }, false, "reload locations: its files are the truth now", nullptr);
}

void NoteMoved(uint64_t key, const float m[16]) {
    std::lock_guard<std::mutex> lk(g_lo);
    for (auto& kv : g_regs) {
        Reg& r = kv.second;
        if (r.keys.empty() || r.keys[0] != key) continue;
        auto lit = g_loaders.find(r.req);
        if (lit == g_loaders.end() || lit->second.worlds.empty()) continue;
        lm::PoseFromMoved(lit->second.worlds[0].data(), m, r.pose);
        r.has_pose = true;
    }
}

bool RigidObjectsInBox(float x0, float z0, float x1, float z1, std::vector<RigidPos>* out, unsigned timeout_ms) {
    out->clear();
    std::vector<RigidPos> found;
    const std::string r = game_jobs::Run(game_jobs::kLocationUnload, "rigid objects in box", [&]() -> std::string {
        const uintptr_t ctx = R<uintptr_t>(ExeAddress(kLocationSystem));
        if (!ctx) return Error("no location system");
        for (const uintptr_t info : LoadedInfos(ctx)) {
            if (Str(R<uintptr_t>(info + kInfoTitle)).find("jc3mod") == std::string::npos) continue;
            const uintptr_t loc = R<uintptr_t>(info + kInfoLocation);
            if (!loc || R<uintptr_t>(loc) != ExeAddress(kLocationVtable) || R<int>(loc + kLocState, -1) != 4) continue;  // loaded only
            const uintptr_t b = R<uintptr_t>(loc + kLocObjects), e = R<uintptr_t>(loc + kLocObjects + 8);
            if (!b || e < b || (e - b) % 16 || (e - b) / 16 > 200000) continue;
            for (uintptr_t it = b; it < e && found.size() < 4096; it += 16) {
                const uintptr_t px = R<uintptr_t>(it);
                const uintptr_t vt = px ? R<uintptr_t>(px) : 0;
                if (!vt || R<uintptr_t>(vt + 0x98) != ExeAddress(kRigidSetTransform)) continue;  // CRigidObject family (as `loc objects`)
                float t1[16] = {};
                Rd(px + kRigidT1, t1, sizeof t1);
                if (t1[12] < x0 || t1[12] > x1 || t1[14] < z0 || t1[14] > z1) continue;
                RigidPos rp;
                const uint64_t key = R<uint64_t>(px + kGoId);
                rp.oid48 = pm::Oid48FromKey(key), rp.ud = pm::UserDataOfKey(key);
                rp.pos[0] = t1[12], rp.pos[1] = t1[13], rp.pos[2] = t1[14];
                found.push_back(rp);
            }
        }
        return "{\"ok\":true}";
    }, timeout_ms);
    if (r.find("\"ok\":true") == std::string::npos) return false;
    *out = std::move(found);
    return true;
}

}  // namespace jc3mod::features::live_locations
