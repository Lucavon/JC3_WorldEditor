// HL-1: a placed building's location moved live as one rigid delta, see house_live.h and docs/research/HL_houses_live.md.
#include "features/house_live.h"

#include <Windows.h>

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "code_patch.h"
#include "config.h"
#include "features/game_jobs.h"
#include "features/ld_static.h"
#include "features/live_objects.h"
#include "features/pick_math.h"
#include "features/world_reload.h"
#include "log.h"

namespace jc3mod::features::house_live {
namespace {

namespace pm = jc3mod::pick_math;

// Retail addresses (HL_houses_live.md §2; decompiles build/hl/hl_a.c .. hl_d.c, ghidra-projects/out/mdic.c, gz_o.c, gz_f.c).
constexpr uintptr_t kLocationSystem = 0x142f17130;  // SGameLocationSystemContext*: +0x1068 loaded vector<SLocationInfo*>
constexpr uintptr_t kLocationVtable = 0x142381fe8;
constexpr uintptr_t kGlobalBfbc = 0x142f17df8;      // SBFBCContext*: one box per CModelCollection (CModelCollection::AddToWorld)
constexpr uintptr_t kOccluderMgr = 0x142ed0f28;     // COccluderCollectionManager*; its +0 = the SBFBCOccluderCollection*
constexpr uintptr_t kOccRenderBase = 0x142e5b750;   // render block instances of the drawn occluder boxes, 0xd0 per slot
constexpr uintptr_t kPhysicsSystem = 0x142edc120;   // CPhysicsSystem*: +0x30 hknpWorld*, +0x1381c4 world origin
constexpr uintptr_t kMiSetMatrix = 0x14031fd10;     // (mi, const CMatrix4f*): 3 render slots, world box +0x30/+0x3c, BFBC entry
constexpr uintptr_t kBfbcSetBox = 0x141e3b340;      // (SBFBCContext*, u16 id, const float min[3], const float max[3])
constexpr uintptr_t kBfbcSetOccluder = 0x141e3b3a0; // BFBCSetOccluderTransform(SBFBCOccluderCollection*, u16 id, const float[16])
constexpr uintptr_t kRbiSetMatrix = 0x1400e06e0;    // (render block instance, const CMatrix4f*, char, char): what the loader calls
constexpr uintptr_t kPfxSetTransform = 0x14024eb80; // CPfxRigidBody::SetTransform(this, const CMatrix4f&)
constexpr size_t kLoaded = 0x1068, kInfoLocation = 0x18, kInfoTitle = 0x20;
constexpr size_t kLocObjects = 0x18, kLocState = 0x0c, kLocCollection = 0x68, kLocOccluders = 0x70, kLocAabb = 0x88, kLocType = 0xa0,
                 kLocBody = 0xa8;
constexpr size_t kMcCount = 0x8, kMcInstances = 0x10, kMcBfbcId = 0x18, kMcAabb = 0x28;
constexpr size_t kMiBoxMin = 0x30, kMiT = 0xc0, kMiR = 0xcc;
constexpr size_t kOhIds = 0x0, kOhCount = 0x28;  // COccluderHandler: vector<u16> ids (+0x20 data pointer is stale after load), count
constexpr size_t kRbiT = 0x70, kRbiR = 0x7c;                      // current slot of a render block instance (0x1400e06e0)
constexpr size_t kBodyId = 0x40, kHkBodyStride = 0x90;
constexpr int kTickEvery = 6;  // post-sim frames between registry checks
constexpr float kParkDepth = 1500.0f;  // m: SL-B7, a hidden location's static body goes this far down: under the terrain, inside the physics world

using M16 = std::array<float, 16>;

bool Enabled() { return config::GateOn(config::Gate::kHouseLive); }

bool Plausible(uintptr_t p) { return p > 0x10000 && p < 0x7fffffffffffull; }

template <class T>
T R(uintptr_t a) {
    T v{};
    __try {
        v = *reinterpret_cast<const T*>(a);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return v;
}

bool Copy(void* dst, uintptr_t src, size_t n) {
    __try {
        memcpy(dst, reinterpret_cast<const void*>(src), n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

M16 Identity() {
    M16 m{};
    m[0] = m[5] = m[10] = m[15] = 1;
    return m;
}
M16 Mul(const M16& a, const M16& b) {
    M16 o;
    pm::Mul(a.data(), b.data(), o.data());
    return o;
}
M16 InvRigid(const M16& a) {
    M16 o;
    pm::InverseRigid(a.data(), o.data());
    return o;
}
bool IsIdentity(const M16& m) {
    const M16 i = Identity();
    for (int k = 0; k < 16; ++k) {
        if (std::fabs(m[k] - i[k]) > 1e-6f) return false;
    }
    return true;
}

// --- engine calls, each SEH-guarded (no C++ objects in these frames) ---------------------------------------------------------

bool CallMat(uintptr_t fn, uintptr_t obj, const float* m) {
    alignas(16) float a[16];
    memcpy(a, m, sizeof a);
    __try {
        reinterpret_cast<void (*)(uintptr_t, const float*)>(ExeAddress(fn))(obj, a);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool CallBox(uintptr_t ctx, uint16_t id, const float* lo, const float* hi) {
    alignas(16) float l[4] = {lo[0], lo[1], lo[2], 0}, h[4] = {hi[0], hi[1], hi[2], 0};
    __try {
        reinterpret_cast<void (*)(uintptr_t, uint16_t, const float*, const float*)>(ExeAddress(kBfbcSetBox))(ctx, id, l, h);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool CallOcc(uintptr_t coll, uint16_t id, const float* m) {
    alignas(16) float a[16];
    memcpy(a, m, sizeof a);
    __try {
        reinterpret_cast<void (*)(uintptr_t, uint16_t, const float*)>(ExeAddress(kBfbcSetOccluder))(coll, id, a);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool CallRbi(uintptr_t rbi, const float* m) {
    alignas(16) float a[16];
    memcpy(a, m, sizeof a);
    __try {
        reinterpret_cast<void (*)(uintptr_t, const float*, char, char)>(ExeAddress(kRbiSetMatrix))(rbi, a, 0, 0);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool WriteFloats(uintptr_t dst, const float* v, int n) {
    __try {
        memcpy(reinterpret_cast<void*>(dst), v, n * sizeof(float));
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void MoveTreeInner(uint8_t* go, const float* xf, int* out) {
    std::string why;
    *out = live_objects::MoveTree(go, xf, &why).empty() ? 0 : 1;
}
int GuardedMoveTree(uint8_t* go, const float* xf) {  // 1 moved, 0 refused, -1 fault
    int r = 0;
    __try {
        MoveTreeInner(go, xf, &r);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return -1;
    }
    return r;
}
void WorldInner(uint8_t* go, float* xf, bool* ok) { *ok = live_objects::WorldOf(go, xf); }
bool GuardedWorld(uint8_t* go, float* xf) {
    bool ok = false;
    __try {
        WorldInner(go, xf, &ok);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return ok;
}

// Occluders (HL-1 round 1, 2026-10-25: the handler's own data pointer (+0x20) is stale after load, garbage floats): the matrix is
// read from the BFBC occluder collection itself, entry = *(coll) + idx[id] * 0x50 with idx = *(coll + 0x20) (u16 per id), as
// BFBCSetOccluderTransform (0x141e3b3a0) addresses it. The drawn copy (FUN_1400ea950: a render block instance at
// [0x142e5b750] + slot * 0xd0, matrix scale(extents) x M, so the same translation) is found by that translation.
bool OccluderMatrix(uintptr_t coll, uint16_t id, float* m) {
    __try {
        const uintptr_t entries = *reinterpret_cast<uintptr_t*>(coll), idx = *reinterpret_cast<uintptr_t*>(coll + 0x20);
        if (!Plausible(entries) || !Plausible(idx)) return false;
        const uint16_t k = *reinterpret_cast<uint16_t*>(idx + 2ull * id);
        if (k == 0xffff) return false;
        memcpy(m, reinterpret_cast<const void*>(entries + uintptr_t(k) * 0x50), 64);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    for (int i = 0; i < 16; ++i) {
        if (!std::isfinite(m[i]) || std::fabs(m[i]) > 1e6f) return false;
    }
    return true;
}

int DrawnSlotAt(uintptr_t base, const float* t) {  // -1 = none within 5 cm (slots scanned until a read faults)
    __try {
        for (int slot = 0; slot < 8192; ++slot) {
            const float* r = reinterpret_cast<const float*>(base + uintptr_t(slot) * 0xd0 + kRbiT);
            if (std::fabs(r[0] - t[0]) < 0.05f && std::fabs(r[1] - t[1]) < 0.05f && std::fabs(r[2] - t[2]) < 0.05f) return slot;
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return -1;
}

// --- loaded locations ----------------------------------------------------------------------------------------------------

std::string LastPart(const std::string& s) {
    const size_t at = s.find_last_of('/');
    return at == std::string::npos ? s : s.substr(at + 1);
}

// Registry key of a location title, its last path part, or a selection id "<title>#house".
std::string Key(const std::string& s) {
    const std::string t = s.size() > 6 && s.compare(s.size() - 6, 6, "#house") == 0 ? s.substr(0, s.size() - 6) : s;
    return LastPart(t);
}

struct Loc {
    uintptr_t loc;
    std::string title;
};

// Every loaded CLocation (vtable-checked), with its info's title.
std::vector<Loc> AllLoaded() {
    std::vector<Loc> out;
    const uintptr_t ctx = R<uintptr_t>(ExeAddress(kLocationSystem));
    if (!Plausible(ctx)) return out;
    const uintptr_t b = R<uintptr_t>(ctx + kLoaded), e = R<uintptr_t>(ctx + kLoaded + 8);
    if (!Plausible(b) || e < b || (e - b) / 8 > 8192) return out;
    for (uintptr_t p = b; p < e; p += 8) {
        const uintptr_t info = R<uintptr_t>(p);
        if (!Plausible(info)) continue;
        const uintptr_t loc = R<uintptr_t>(info + kInfoLocation), tp = R<uintptr_t>(info + kInfoTitle);
        if (!Plausible(loc) || !Plausible(tp) || R<uintptr_t>(loc) != ExeAddress(kLocationVtable)) continue;
        char t[200] = {};
        Copy(t, tp, sizeof t - 1);
        t[sizeof t - 1] = 0;
        bool dup = false;
        for (auto& l : out) dup |= l.loc == loc;
        if (!dup) out.push_back({loc, t});
    }
    return out;
}

uintptr_t BodyOf(uintptr_t loc) {
    const uintptr_t px = R<uintptr_t>(loc + kLocBody);  // boost::shared_ptr<CPfxRigidBody>: px first
    return Plausible(px) ? px : 0;
}

// hknp body transform (rotation columns + translation, minus the physics origin) -> CMatrix4f (rows = axes, row 3 = world pos).
bool BodyMatrix(uintptr_t px, M16* m) {
    const uintptr_t phys = R<uintptr_t>(ExeAddress(kPhysicsSystem));
    const uintptr_t world = R<uintptr_t>(phys + 0x30);
    const uint32_t id = R<uint32_t>(px + kBodyId);
    if (!Plausible(world) || id == 0x7fffffff) return false;
    const uintptr_t bodies = R<uintptr_t>(world + 0x20);
    float hk[16], org[3];
    if (!Plausible(bodies) || !Copy(hk, bodies + uintptr_t(id) * kHkBodyStride, sizeof hk) || !Copy(org, phys + 0x1381c4, sizeof org)) return false;
    M16& o = *m;
    for (int i = 0; i < 3; ++i) o[i * 4] = hk[i * 4], o[i * 4 + 1] = hk[i * 4 + 1], o[i * 4 + 2] = hk[i * 4 + 2], o[i * 4 + 3] = 0;
    o[12] = hk[12] + org[0], o[13] = hk[13] + org[1], o[14] = hk[14] + org[2], o[15] = 1;
    return std::isfinite(o[12] + o[13] + o[14]);
}

M16 ReadSlot(uintptr_t t_at, uintptr_t r_at, bool* ok) {  // translation then 3 rows (render slot layout)
    M16 m = Identity();
    float t[3], r[9];
    *ok = Copy(t, t_at, sizeof t) && Copy(r, r_at, sizeof r);
    if (!*ok) return m;
    for (int k = 0; k < 3; ++k) m[k * 4] = r[k * 3], m[k * 4 + 1] = r[k * 3 + 1], m[k * 4 + 2] = r[k * 3 + 2];
    m[12] = t[0], m[13] = t[1], m[14] = t[2];
    for (float v : m) *ok &= std::isfinite(v);
    return m;
}

// A loaded CLocation's file pose, taken the first time we touch it (before any write).
struct LocState {
    uintptr_t mc = 0, first = 0, body_px = 0;
    uint32_t count = 0;
    std::string title;
    int type = -1;
    std::vector<uintptr_t> mi;
    std::vector<M16> mi_xf;
    bool has_body = false;
    M16 body_xf{};
    std::vector<uint16_t> occ_id;
    std::vector<M16> occ_xf;
    std::vector<int> occ_slot;  // render slot of the drawn copy, -1 none
    std::vector<M16> occ_rbi;
    float loc_box[6] = {};
    std::map<uint8_t*, M16> objs;  // top-level objects of the container -> file world
    unsigned applied = 0;          // registry version applied (0 = none)
    bool hidden = false;
};
std::map<uintptr_t, LocState> g_locs;

LocState& Snap(uintptr_t loc, const std::string& title) {
    const uintptr_t mc = R<uintptr_t>(loc + kLocCollection);
    const uint32_t count = Plausible(mc) ? R<uint32_t>(mc + kMcCount) : 0;
    const uintptr_t first = count ? R<uintptr_t>(R<uintptr_t>(mc + kMcInstances)) : 0;
    auto it = g_locs.find(loc);
    if (it != g_locs.end()) {
        const LocState& o = it->second;
        if (o.mc == mc && o.count == count && o.first == first && o.body_px == BodyOf(loc) && o.title == title) return it->second;
        g_locs.erase(it);  // another location (or a reload) at the same address: its own file pose
    }
    LocState s;
    s.mc = mc, s.count = count, s.first = first, s.body_px = BodyOf(loc), s.title = title, s.type = R<int>(loc + kLocType);
    if (Plausible(mc)) {
        const uintptr_t arr = R<uintptr_t>(mc + kMcInstances);
        for (uint32_t i = 0; Plausible(arr) && i < count && i < 100000; ++i) {
            const uintptr_t mi = R<uintptr_t>(arr + 8ull * i);
            bool ok = false;
            const M16 xf = Plausible(mi) ? ReadSlot(mi + kMiT, mi + kMiR, &ok) : M16{};
            if (!ok) continue;
            s.mi.push_back(mi);
            s.mi_xf.push_back(xf);
        }
    }
    Copy(s.loc_box, loc + kLocAabb, sizeof s.loc_box);
    s.has_body = s.body_px && BodyMatrix(s.body_px, &s.body_xf);
    const uintptr_t oh = R<uintptr_t>(loc + kLocOccluders);
    if (Plausible(oh)) {
        const uintptr_t ib = R<uintptr_t>(oh + kOhIds), ie = R<uintptr_t>(oh + kOhIds + 8);
        const uint32_t cnt = R<uint32_t>(oh + kOhCount);
        const uintptr_t coll = R<uintptr_t>(R<uintptr_t>(ExeAddress(kOccluderMgr)));
        const uintptr_t base = R<uintptr_t>(ExeAddress(kOccRenderBase));
        if (Plausible(ib) && Plausible(coll) && ie >= ib && (ie - ib) / 2 == cnt) {
            for (uint32_t k = 0; k < cnt && k < 4096; ++k) {
                const uint16_t id = R<uint16_t>(ib + 2ull * k);
                M16 xf;
                if (!OccluderMatrix(coll, id, xf.data())) continue;
                const int slot = Plausible(base) ? DrawnSlotAt(base, xf.data() + 12) : -1;
                M16 rbi = Identity();
                if (slot >= 0) {
                    bool ok = false;
                    const uintptr_t at = base + uintptr_t(slot) * 0xd0;
                    rbi = ReadSlot(at + kRbiT, at + kRbiR, &ok);
                }
                s.occ_id.push_back(id);
                s.occ_xf.push_back(xf);
                s.occ_slot.push_back(slot);
                s.occ_rbi.push_back(rbi);
            }
        }
    }
    return g_locs[loc] = s;
}

// The container's top-level objects now (CLocation+0x18: vector of 16-byte shared_ptr, px first).
std::vector<uint8_t*> Objects(uintptr_t loc) {
    std::vector<uint8_t*> out;
    const uintptr_t b = R<uintptr_t>(loc + kLocObjects), e = R<uintptr_t>(loc + kLocObjects + 8);
    if (!Plausible(b) || e < b || (e - b) / 16 > 20000) return out;
    for (uintptr_t p = b; p < e; p += 16) {
        const uintptr_t px = R<uintptr_t>(p);
        if (Plausible(px)) out.push_back(reinterpret_cast<uint8_t*>(px));
    }
    return out;
}

struct Applied {
    int mi = 0, mi_fail = 0, body = 0, occ = 0, occ_drawn = 0, objs = 0, objs_refused = 0, objs_fault = 0;
};

Applied Apply(uintptr_t loc, LocState& s, const M16& D) {
    Applied r;
    float lo[3] = {3.4e38f, 3.4e38f, 3.4e38f}, hi[3] = {-3.4e38f, -3.4e38f, -3.4e38f};
    for (size_t i = 0; i < s.mi.size(); ++i) {
        const M16 m = Mul(s.mi_xf[i], D);
        if (!CallMat(kMiSetMatrix, s.mi[i], m.data())) {
            ++r.mi_fail;
            continue;
        }
        ++r.mi;
        float b[6];
        if (Copy(b, s.mi[i] + kMiBoxMin, 24) && b[0] <= b[3])
            for (int k = 0; k < 3; ++k) lo[k] = (std::min)(lo[k], b[k]), hi[k] = (std::max)(hi[k], b[3 + k]);
    }
    if (Plausible(s.mc) && r.mi && lo[0] <= hi[0]) {
        // the collection's box = the union of its instances (what the reader built), in place + its entry in the global BFBC
        const float box[6] = {lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]};
        WriteFloats(s.mc + kMcAabb, box, 6);
        const uint16_t id = R<uint16_t>(s.mc + kMcBfbcId);
        const uintptr_t g = R<uintptr_t>(ExeAddress(kGlobalBfbc));
        if (id != 0xffff && Plausible(g)) CallBox(g, id, lo, hi);
    }
    if (s.has_body) r.body = CallMat(kPfxSetTransform, s.body_px, Mul(s.body_xf, D).data()) ? 1 : -1;
    if (!s.occ_id.empty()) {
        const uintptr_t coll = R<uintptr_t>(R<uintptr_t>(ExeAddress(kOccluderMgr)));
        const uintptr_t base = R<uintptr_t>(ExeAddress(kOccRenderBase));
        for (size_t k = 0; k < s.occ_id.size(); ++k) {
            if (Plausible(coll) && CallOcc(coll, s.occ_id[k], Mul(s.occ_xf[k], D).data())) ++r.occ;
            if (s.occ_slot[k] >= 0 && Plausible(base) && CallRbi(base + uintptr_t(s.occ_slot[k]) * 0xd0, Mul(s.occ_rbi[k], D).data())) ++r.occ_drawn;
        }
    }
    if (s.loc_box[0] <= s.loc_box[3]) {  // location AABB (+0x88): CLocation::Unload's body query reads it for near types
        float nlo[3] = {3.4e38f, 3.4e38f, 3.4e38f}, nhi[3] = {-3.4e38f, -3.4e38f, -3.4e38f};
        for (int k = 0; k < 8; ++k) {
            const float p[3] = {s.loc_box[(k & 1) ? 3 : 0], s.loc_box[(k & 2) ? 4 : 1], s.loc_box[(k & 4) ? 5 : 2]};
            for (int j = 0; j < 3; ++j) {
                const float c = p[0] * D[j] + p[1] * D[4 + j] + p[2] * D[8 + j] + D[12 + j];
                nlo[j] = (std::min)(nlo[j], c), nhi[j] = (std::max)(nhi[j], c);
            }
        }
        const float box[6] = {nlo[0], nlo[1], nlo[2], nhi[0], nhi[1], nhi[2]};
        WriteFloats(loc + kLocAabb, box, 6);
    }
    for (uint8_t* go : Objects(loc)) {
        auto it = s.objs.find(go);
        if (it == s.objs.end()) {
            M16 w;
            if (!GuardedWorld(go, w.data())) continue;
            it = s.objs.emplace(go, w).first;  // first sight: the file pose (we never moved it before)
        }
        const int m = GuardedMoveTree(go, Mul(it->second, D).data());
        if (m > 0) ++r.objs;
        else if (m == 0) ++r.objs_refused;
        else ++r.objs_fault;
    }
    return r;
}

// --- registry ------------------------------------------------------------------------------------------------------------

struct Reg {
    M16 D = Identity();
    bool has_f = false;
    M16 F{};
    unsigned version = 0;
    bool hidden = false;
    bool hide_collision = true;  // SL-B7: `house hide LOC` parks the collision too; `house hide LOC render` keeps it (HL-1 behaviour)
    bool dragging = false;
    M16 D0{}, M0{};
    bool ab_built = false;  // `house ab`: the built pose is shown, D is kept in ab_d
    M16 ab_d{};
    // file-pose fingerprint per location type: the first instance's file position when D was first applied. A stream-in whose
    // files put it elsewhere means a build installed the move: the entry is dropped instead of moving the house twice.
    std::map<int, std::array<float, 3>> fp;
};
std::map<std::string, Reg> g_reg;  // key = the location's last path part
unsigned g_version = 0;

// SL-B5: the far stand-in of a moved building follows. CLandmarkManager = [0x142f16f18] + 0x238 (vector<CLandmarkModelInfo>, 0x20
// each, CLandmark* at +8; CRevolutionManager::OnLoginCompleted passes it to UpdateVisibility); CLandmark::m_Id (+0x118) =
// GetFastHash(the location's file name) (CLandmarkManager::GetLandmarkIDFromLocationTitle 0x1404cf460); the pose goes through
// CLandmark::InitTransform (0x1404cd260: m_WorldMatrix +0xcc, then its model instance through 0x14031fd10, the MDIC call above).
// The landmark is global (landmarks_gen), so it is moved when D changes, not on stream-in; a reload of landmarks_gen (Sync) makes
// new CLandmark objects with the built pose.
constexpr uintptr_t kLandmarkMgr = 0x142f16f18, kGetFastHash = 0x14111a120, kLandmarkInit = 0x1404cd260;
constexpr size_t kLmMgrOff = 0x238, kLmInfo = 0x20, kLmPtr = 0x8, kLmMatrix = 0xcc, kLmId = 0x118;
std::map<uintptr_t, M16> g_lm_file;  // CLandmark* -> its matrix the first time we moved it

uint32_t CallFastHash(const char* s) {
    __try {
        return reinterpret_cast<uint32_t (*)(const char*)>(ExeAddress(kGetFastHash))(s);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return 0;
    }
}

// The CLandmark objects of a location key ("island_house_b").
std::vector<uintptr_t> LandmarksOf(const std::string& key) {
    std::vector<uintptr_t> out;
    const uintptr_t m = R<uintptr_t>(ExeAddress(kLandmarkMgr));
    const uint32_t id = CallFastHash(key.c_str());
    if (!Plausible(m) || !id) return out;
    const uintptr_t b = R<uintptr_t>(m + kLmMgrOff), e = R<uintptr_t>(m + kLmMgrOff + 8);
    if (!Plausible(b) || e < b || (e - b) / kLmInfo > 20000) return out;
    for (uintptr_t p = b; p < e; p += kLmInfo) {
        const uintptr_t lm = R<uintptr_t>(p + kLmPtr);
        if (Plausible(lm) && R<uint32_t>(lm + kLmId) == id) out.push_back(lm);
    }
    return out;
}

// Every landmark of `key` at its first-touch matrix x D. Returns how many moved.
// SL-B6: the index rows (streaming centre) of a key: info -> its m_WorldPos the first time `house locsync` read it.
std::map<uintptr_t, std::array<float, 3>> g_row_file;

// The rows' new centres for `house locsync`: [title, file centre x D] per index info of the key (game thread).
std::vector<std::pair<std::string, std::array<float, 3>>> RowTargets(const std::string& key, const M16& D) {
    std::vector<std::pair<std::string, std::array<float, 3>>> out;
    const uintptr_t ctx = R<uintptr_t>(ExeAddress(kLocationSystem));
    if (!Plausible(ctx)) return out;
    const uintptr_t b = R<uintptr_t>(ctx + 0x08), e = R<uintptr_t>(ctx + 0x10);
    if (!Plausible(b) || e < b || (e - b) / 8 > 200000) return out;
    for (uintptr_t p = b; p < e; p += 8) {
        const uintptr_t info = R<uintptr_t>(p), tp = Plausible(info) ? R<uintptr_t>(info + kInfoTitle) : 0;
        if (!Plausible(tp)) continue;
        char t[200] = {};
        Copy(t, tp, sizeof t - 1);
        if (LastPart(t) != key) continue;
        auto it = g_row_file.find(info);
        if (it == g_row_file.end()) {
            std::array<float, 3> c{};
            if (!Copy(c.data(), info + 0x58, sizeof c)) continue;
            it = g_row_file.emplace(info, c).first;
        }
        const float* c = it->second.data();
        std::array<float, 3> w{};
        for (int k = 0; k < 3; ++k) w[k] = c[0] * D[0 * 4 + k] + c[1] * D[1 * 4 + k] + c[2] * D[2 * 4 + k] + D[12 + k];
        out.push_back({t, w});
    }
    return out;
}

int ApplyLandmarks(const std::string& key, const M16& D) {
    int n = 0;
    for (uintptr_t lm : LandmarksOf(key)) {
        auto it = g_lm_file.find(lm);
        if (it == g_lm_file.end()) {
            M16 f;
            if (!Copy(f.data(), lm + kLmMatrix, sizeof(float) * 16)) continue;
            it = g_lm_file.emplace(lm, f).first;
        }
        if (CallMat(kLandmarkInit, lm, Mul(it->second, D).data())) ++n;
    }
    return n;
}

void SetShownLoc(LocState& s, bool shown) {
    for (uintptr_t mi : s.mi) ld_static::SetShown(reinterpret_cast<uint8_t*>(mi), shown);
    s.hidden = !shown;
}

// Applies the entry to every loaded CLocation of `key` that does not have it yet (force: all). Returns per-part JSON.
std::string ApplyKey(const std::string& key, Reg& reg, bool force, int* parts, bool* stale = nullptr) {
    std::string o;
    *parts = 0;
    for (const Loc& l : AllLoaded()) {
        if (LastPart(l.title) != key || R<int>(l.loc + kLocState) != 4) continue;
        LocState& s = Snap(l.loc, l.title);
        if (!force && s.applied == reg.version && s.hidden == reg.hidden) continue;
        if (!s.mi_xf.empty()) {
            const std::array<float, 3> p = {s.mi_xf[0][12], s.mi_xf[0][13], s.mi_xf[0][14]};
            auto f = reg.fp.find(s.type);
            if (f == reg.fp.end()) {
                reg.fp[s.type] = p;
            } else if (std::fabs(f->second[0] - p[0]) + std::fabs(f->second[1] - p[1]) + std::fabs(f->second[2] - p[2]) > 0.02f) {
                if (stale) *stale = true;
                return o;
            }
        }
        const Applied a = Apply(l.loc, s, reg.D);
        if (s.hidden != reg.hidden) SetShownLoc(s, !reg.hidden);
        if (reg.hidden && reg.hide_collision && s.has_body) {  // SL-B7: hidden = no collision either: the static body parked below the world
            M16 park = Identity();
            park[13] = -kParkDepth;
            CallMat(kPfxSetTransform, s.body_px, Mul(Mul(s.body_xf, reg.D), park).data());
        }
        s.applied = reg.version;
        char b[360];
        snprintf(b, sizeof b,
                 "%s{\"title\":%s,\"type\":%d,\"mi\":%d,\"mi_fail\":%d,\"body\":%d,\"occ\":%d,\"occ_drawn\":%d,\"objs\":%d,\"objs_refused\":%d,"
                 "\"objs_fault\":%d}",
                 (*parts)++ ? "," : "", game_jobs::Quote(l.title).c_str(), s.type, a.mi, a.mi_fail, a.body, a.occ, a.occ_drawn, a.objs,
                 a.objs_refused, a.objs_fault);
        o += b;
    }
    return o;
}

void Tick() {
    static int n = 0;
    if (++n % kTickEvery) return;
    if (g_reg.empty()) {
        g_locs.clear();
        return;
    }
    std::set<uintptr_t> live;
    for (const Loc& l : AllLoaded()) live.insert(l.loc);
    for (auto it = g_locs.begin(); it != g_locs.end();) it = live.count(it->first) ? std::next(it) : g_locs.erase(it);
    for (auto it = g_reg.begin(); it != g_reg.end();) {
        int parts = 0;
        bool stale = false;
        const std::string applied = ApplyKey(it->first, it->second, false, &parts, &stale);
        if (parts) LOG("house_live: %s re-applied on stream-in: %s", it->first.c_str(), applied.c_str());
        if (stale) {
            LOG("house_live: %s streamed in from files with another pose (a build installed the move): entry dropped", it->first.c_str());
            it = g_reg.erase(it);
        } else {
            ++it;
        }
    }
}

void EnsureTick() {
    static bool added = false;
    if (!added) added = game_jobs::AddTick(game_jobs::kPostSim, &Tick);
}

std::string Err(const std::string& e) { return "{\"ok\":false,\"error\":" + game_jobs::Quote(e) + "}"; }

std::string Floats(const M16& m) {
    std::string o = "[";
    char b[32];
    for (int i = 0; i < 16; ++i) {
        snprintf(b, sizeof b, "%s%.5g", i ? "," : "", m[i]);
        o += b;
    }
    return o + "]";
}

bool ParseM(const std::vector<std::string>& a, size_t at, M16* m) {
    if (a.size() < at + 16) return false;
    for (int i = 0; i < 16; ++i) {
        char* end = nullptr;
        (*m)[i] = strtof(a[at + i].c_str(), &end);
        if (end == a[at + i].c_str() || !std::isfinite((*m)[i])) return false;
    }
    return true;
}

std::string Report(const std::string& key, const Reg& reg, const std::string& parts, int n, double us) {
    char b[96];
    snprintf(b, sizeof b, ",\"version\":%u,\"hidden\":%s,\"loaded\":%d,\"us\":%d", reg.version, reg.hidden ? "true" : "false", n, int(us));
    return "{\"ok\":true,\"loc\":" + game_jobs::Quote(key) + ",\"d\":" + Floats(reg.D) + (reg.has_f ? ",\"f\":" + Floats(reg.F) : "") + b +
           ",\"parts\":[" + parts + "]}";
}

// Sets D for `key` and applies it now. Game thread.
std::string SetD(const std::string& key, const M16& D) {
    const auto t0 = std::chrono::steady_clock::now();
    EnsureTick();
    Reg& reg = g_reg[key];
    reg.D = D;
    reg.version = ++g_version;
    reg.fp.clear();  // an explicit pose refers to the files loaded now (the editor's F is the current build's frame)
    int n = 0;
    const std::string parts = ApplyKey(key, reg, false, &n);
    const int lms = ApplyLandmarks(key, reg.D);
    std::string r = Report(key, reg, parts, n, std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - t0).count());
    return r.substr(0, r.size() - 1) + ",\"landmarks\":" + std::to_string(lms) + "}";
}

std::string Job(std::vector<std::string> a) {
    const std::string& sub = a[1];
    if (sub == "list") {
        std::string o = "{\"ok\":true,\"houses\":[";
        int i = 0;
        for (auto& [key, reg] : g_reg) {
            o += (i++ ? "," : "") + std::string("{\"loc\":") + game_jobs::Quote(key) + ",\"d\":" + Floats(reg.D) + ",\"hidden\":" +
                 (reg.hidden ? "true" : "false") + "}";
        }
        return o + "]}";
    }
    if (a.size() < 3) return Err("usage: house move|delta|frame|get|reset|forget|hide|show LOC ... | house list");
    const std::string key = Key(a[2]);
    if (sub == "forget") {
        if (a[2] == "*") g_reg.clear(), g_locs.clear(), g_row_file.clear(), g_lm_file.clear();
        else g_reg.erase(key);
        return "{\"ok\":true,\"houses\":" + std::to_string(g_reg.size()) + "}";
    }
    if (sub == "get") {
        auto it = g_reg.find(key);
        Reg reg = it != g_reg.end() ? it->second : Reg{};
        std::string parts;
        int n = 0;
        for (const Loc& l : AllLoaded()) {
            if (LastPart(l.title) != key) continue;
            const uintptr_t mc = R<uintptr_t>(l.loc + kLocCollection), oh = R<uintptr_t>(l.loc + kLocOccluders);
            char b[400];
            snprintf(b, sizeof b, "%s{\"title\":%s,\"type\":%d,\"state\":%d,\"mdic\":%u,\"occluders\":%u,\"body\":%s,\"objects\":%zu,\"applied\":%u}",
                     n++ ? "," : "", game_jobs::Quote(l.title).c_str(), R<int>(l.loc + kLocType), R<int>(l.loc + kLocState),
                     Plausible(mc) ? R<uint32_t>(mc + kMcCount) : 0u, Plausible(oh) ? R<uint32_t>(oh + kOhCount) : 0u,
                     BodyOf(l.loc) ? "true" : "false", Objects(l.loc).size(), g_locs.count(l.loc) ? g_locs[l.loc].applied : 0u);
            parts += b;
            // occluder debug: per box its id, its matrix position in the occluder collection and the drawn copy's slot
            if (Plausible(oh)) {
                const uintptr_t ib = R<uintptr_t>(oh + kOhIds), base = R<uintptr_t>(ExeAddress(kOccRenderBase));
                const uintptr_t coll = R<uintptr_t>(R<uintptr_t>(ExeAddress(kOccluderMgr)));
                const uint32_t cnt = R<uint32_t>(oh + kOhCount);
                std::string occ;
                for (uint32_t k = 0; k < cnt && k < 16; ++k) {
                    const uint16_t id = R<uint16_t>(ib + 2ull * k);
                    float m[16] = {};
                    const bool ok = Plausible(coll) && OccluderMatrix(coll, id, m);
                    const int slot = ok && Plausible(base) ? DrawnSlotAt(base, m + 12) : -1;
                    char ob[160];
                    snprintf(ob, sizeof ob, "%s{\"id\":%u,\"ok\":%s,\"pos\":[%.2f,%.2f,%.2f],\"slot\":%d}", k ? "," : "", id, ok ? "true" : "false",
                             m[12], m[13], m[14], slot);
                    occ += ob;
                }
                parts.pop_back();
                parts += ",\"occ\":[" + occ + "]}";
            }
        }
        return Report(key, reg, parts, n, 0) + "";
    }
    if (sub == "reset") {
        auto it = g_reg.find(key);
        if (it == g_reg.end()) return "{\"ok\":true,\"loc\":" + game_jobs::Quote(key) + ",\"was\":false}";
        it->second.D = Identity();
        it->second.hidden = false;
        it->second.fp.clear();
        it->second.version = ++g_version;
        int n = 0;
        const std::string parts = ApplyKey(key, it->second, true, &n);
        const int lms = ApplyLandmarks(key, Identity());
        g_reg.erase(it);
        return "{\"ok\":true,\"loc\":" + game_jobs::Quote(key) + ",\"was\":true,\"landmarks\":" + std::to_string(lms) + ",\"parts\":[" + parts + "]}";
    }
    if (sub == "locsync") {  // SL-B6: where the rows should be (the channel thread then sends `world locpos` for each)
        auto it = g_reg.find(key);
        const M16 D = it != g_reg.end() ? it->second.D : Identity();
        std::string o = "{\"ok\":true,\"loc\":" + game_jobs::Quote(key) + ",\"rows\":[";
        int n = 0;
        for (const auto& [title, w] : RowTargets(key, D)) {
            char b[96];
            snprintf(b, sizeof b, ",\"pos\":[%.3f,%.3f,%.3f]}", w[0], w[1], w[2]);
            o += std::string(n++ ? "," : "") + "{\"title\":" + game_jobs::Quote(title) + b;
        }
        return o + "]}";
    }
    if (sub == "hide" || sub == "show") {
        EnsureTick();
        Reg& reg = g_reg[key];
        reg.hidden = sub == "hide";
        reg.hide_collision = !(a.size() > 3 && a[3] == "render");
        reg.version = ++g_version;  // re-apply (the body pose depends on hidden)
        int n = 0;
        const std::string parts = ApplyKey(key, reg, false, &n);
        return Report(key, reg, parts, n, 0);
    }
    if (sub == "ab") {  // A/B: swap between the live pose and the built (file) pose, one frame each way
        auto it = g_reg.find(key);
        if (it == g_reg.end()) return Err("house ab: " + key + " has no live pose");
        Reg& reg = it->second;
        M16 next = reg.ab_built ? reg.ab_d : Identity();
        if (!reg.ab_built) reg.ab_d = reg.D;
        reg.ab_built = !reg.ab_built;
        const bool built = reg.ab_built;
        std::string r = SetD(key, next);
        return r.substr(0, r.size() - 1) + ",\"showing\":\"" + (built ? "built" : "live") + "\"}";
    }
    if (sub == "frame") {
        M16 f;
        if (!ParseM(a, 3, &f)) return Err("house frame LOC <16 floats>");
        Reg& reg = g_reg[key];
        reg.F = f, reg.has_f = true;
        return Report(key, reg, "", 0, 0);
    }
    if (sub == "delta") {
        M16 d;
        if (!ParseM(a, 3, &d)) return Err("house delta LOC <16 floats>");
        g_reg[key].ab_built = false;  // a new pose ends an A/B comparison
        return SetD(key, d);
    }
    if (sub == "move") {
        M16 f, m;
        Reg& reg = g_reg[key];
        if (a.size() >= 3 + 32) {
            if (!ParseM(a, 3, &f) || !ParseM(a, 19, &m)) return Err("house move LOC [F 16 floats] M 16 floats");
            reg.F = f, reg.has_f = true;
        } else {
            if (!ParseM(a, 3, &m)) return Err("house move LOC [F 16 floats] M 16 floats");
            if (!reg.has_f) return Err("house move: no frame F for " + key + " yet (house frame LOC F, or house move LOC F M)");
        }
        float err = 0;
        M16 mo;
        if (!pm::OrthoNormalize(m.data(), mo.data(), &err)) return Err("matrix not finite, degenerate or mirrored");
        reg.ab_built = false;
        return SetD(key, Mul(InvRigid(reg.F), mo));
    }
    return Err("unknown house command " + sub);
}

}  // namespace

std::string Handle(const std::vector<std::string>& a) {
    if (!Enabled()) return Err("house_live disabled: " + config::GateOff(config::Gate::kHouseLive));
    if (a.size() < 2) return Err("usage: house move|delta|frame|get|reset|forget|hide|show|locsync LOC ... | house list");
    std::vector<std::string> args = a;
    std::string r = game_jobs::Run(game_jobs::kPostSim, "house", [args] { return Job(args); }, 4000);
    if (a[1] != "locsync" || r.rfind("{\"ok\":true", 0) != 0) return r;
    // SL-B6: each row to its moved centre at the location-load point (world_reload resets the streamer there); absolute, so a
    // later Sync (`world locpos` with the built centre) never adds to it
    std::string log;
    size_t at = 0;
    int n = 0;
    while ((at = r.find("{\"title\":", at)) != std::string::npos) {
        const size_t t0 = at + 10, t1 = r.find('"', t0 + 1);
        const size_t p0 = r.find("\"pos\":[", t1) + 7, p1 = r.find(']', p0);
        if (t1 == std::string::npos || p1 == std::string::npos) break;
        std::string pos = r.substr(p0, p1 - p0);
        for (char& c : pos) c = c == ',' ? ' ' : c;
        const std::string w = world_reload::Exec("locpos " + r.substr(t0 + 1, t1 - t0 - 1) + " " + pos);
        log += std::string(n++ ? "," : "") + w;
        at = p1;
    }
    return r.substr(0, r.size() - 1) + ",\"locpos\":[" + log + "]}";
}

bool IsHouseId(const std::string& id, std::string* loc) {
    static const std::string kSuffix = "#house";
    if (id.size() <= kSuffix.size() || id.compare(id.size() - kSuffix.size(), kSuffix.size(), kSuffix) != 0) return false;
    if (loc) *loc = LastPart(id.substr(0, id.size() - kSuffix.size()));
    return true;
}

bool Loaded(const std::string& loc) {
    const std::string key = Key(loc);
    for (const Loc& l : AllLoaded()) {
        if (LastPart(l.title) == key && R<int>(l.loc + kLocState) == 4) return true;
    }
    return false;
}

void DragBegin(const std::string& loc, const float m0[16]) {
    EnsureTick();
    Reg& reg = g_reg[Key(loc)];
    reg.dragging = true;
    reg.D0 = reg.D;
    memcpy(reg.M0.data(), m0, sizeof(float) * 16);
}

void DragTo(const std::string& loc, const float m[16]) {
    Reg& reg = g_reg[Key(loc)];
    if (!reg.dragging) DragBegin(loc, m);
    M16 mm, mo;
    memcpy(mm.data(), m, sizeof(float) * 16);
    float err = 0;
    if (!pm::OrthoNormalize(mm.data(), mo.data(), &err)) return;
    reg.ab_built = false;
    // with the build frame F (the editor sends it with the selection): absolute, D = F^-1 x M; else relative to the press
    SetD(Key(loc), reg.has_f ? Mul(InvRigid(reg.F), mo) : Mul(Mul(reg.D0, InvRigid(reg.M0)), mo));
}

void DragEnd(const std::string& loc) {
    auto it = g_reg.find(Key(loc));
    if (it != g_reg.end()) it->second.dragging = false;
}

bool SetShown(const std::string& loc, bool shown) {
    EnsureTick();
    const std::string key = Key(loc);
    Reg& reg = g_reg[key];
    reg.hidden = !shown;
    int n = 0;
    ApplyKey(key, reg, false, &n);
    return n > 0;
}

}  // namespace jc3mod::features::house_live
