// Static buildings (MDIC instances), see ld_static.h.
#include "features/ld_static.h"

#include <Windows.h>

#include <cmath>
#include <cstring>

#include "code_patch.h"
#include "features/sel_state.h"
#include "log.h"

namespace jc3mod::features::ld_static {
namespace {

constexpr uintptr_t kLocationSystem = 0x142f17130;  // SGameLocationSystemContext*
constexpr size_t kLoadedBegin = 0x1068;             // std::vector<SLocationInfo*> loaded
constexpr size_t kInfoLocation = 0x18, kInfoTitle = 0x20, kInfoFar = 0x38, kInfoNear = 0x40;
constexpr size_t kLocCollection = 0x68;             // CLocation::m_ModelCollection
constexpr size_t kMcCount = 0x8, kMcInstances = 0x10;
constexpr size_t kMiModel = 0x20, kMiBBox = 0x30, kMiFlags = 0xc, kMiOpacity = 0x7f, kMiDirty = 0x70, kMiMatrix = 0xc0;
constexpr uintptr_t kModelInstanceManager = 0x142f16f18;  // CModelInstanceManager*
constexpr uintptr_t kCreateStaticInstance = 0x1404db450;  // CModelInstance* (const shared_ptr<CModel>*, const CMatrix4f*, bool, bool)
constexpr uintptr_t kShowModelInstance = 0x1404db4e0;     // void (mgr, mi)
constexpr uintptr_t kHideModelInstance = 0x1404db510;     // void (mgr, mi)
constexpr uintptr_t kAddToDeleteQueue = 0x140505f40;      // void (mgr, mi, bool)
constexpr uintptr_t kMiSetMatrix = 0x14031fd10;           // void (mi, const float[16])
constexpr uint32_t kTranslucent = 0x200;
constexpr uint8_t kGhostOpacity = 0x80;
constexpr int kMaxCollections = 256;
constexpr float kSlack = 0.35f;

struct CollRaw {
    const char* title;
    bool near_set;
    uint8_t* mc;
};

bool Plausible(const void* p) { return reinterpret_cast<uintptr_t>(p) > 0x10000 && reinterpret_cast<uintptr_t>(p) < 0x7fffffffffffull; }

// SEH-only, no C++ objects: every model collection reachable from the loaded locations (the info itself = far, +0x40 = near).
int EnumCollections(CollRaw* out, int cap) {
    int n = 0;
    __try {
        uint8_t* ctx = *reinterpret_cast<uint8_t**>(ExeAddress(kLocationSystem));
        if (!ctx) return 0;
        uint8_t** b = *reinterpret_cast<uint8_t***>(ctx + kLoadedBegin);
        uint8_t** e = *reinterpret_cast<uint8_t***>(ctx + kLoadedBegin + 8);
        if (!b || e < b || e - b > 4096) return 0;
        for (uint8_t** p = b; p < e && n < cap; ++p) {
            uint8_t* info = *p;
            if (!Plausible(info)) continue;
            const char* title = *reinterpret_cast<const char**>(info + kInfoTitle);
            if (!Plausible(title)) continue;
            uint8_t* slot[3] = {info, *reinterpret_cast<uint8_t**>(info + kInfoFar), *reinterpret_cast<uint8_t**>(info + kInfoNear)};
            for (int k = 0; k < 3; ++k) {
                if (!Plausible(slot[k])) continue;
                uint8_t* loc = *reinterpret_cast<uint8_t**>(slot[k] + kInfoLocation);
                if (!Plausible(loc)) continue;
                uint8_t* mc = *reinterpret_cast<uint8_t**>(loc + kLocCollection);
                if (!Plausible(mc)) continue;
                bool dup = false;
                for (int i = 0; i < n; ++i) dup |= out[i].mc == mc;
                if (dup || n >= cap) continue;
                out[n++] = CollRaw{title, k == 2, mc};
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return n;
}

// SEH-only. Instance count and array of a collection; false when implausible.
bool CollInstances(uint8_t* mc, uint32_t* count, uint8_t*** arr) {
    __try {
        *count = *reinterpret_cast<uint32_t*>(mc + kMcCount);
        *arr = *reinterpret_cast<uint8_t***>(mc + kMcInstances);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return *count > 0 && *count < 400000 && Plausible(*arr);
}

// SEH-only. Index of the smallest instance box containing p within a collection (-1 none), *hits = how many contain it.
int FindInCollection(uint8_t* mc, const float p[3], int* hits) {
    uint32_t count;
    uint8_t** arr;
    if (!CollInstances(mc, &count, &arr)) return -1;
    int best = -1;
    float best_vol = 3.4e38f;
    __try {
        for (uint32_t i = 0; i < count; ++i) {
            uint8_t* mi = arr[i];
            if (!Plausible(mi)) continue;
            const float* bb = reinterpret_cast<const float*>(mi + kMiBBox);
            if (!(bb[0] <= bb[3] && bb[1] <= bb[4] && bb[2] <= bb[5])) continue;
            if (p[0] < bb[0] - kSlack || p[0] > bb[3] + kSlack || p[1] < bb[1] - kSlack || p[1] > bb[4] + kSlack || p[2] < bb[2] - kSlack ||
                p[2] > bb[5] + kSlack) {
                continue;
            }
            ++*hits;
            const float vol = (bb[3] - bb[0] + 0.01f) * (bb[4] - bb[1] + 0.01f) * (bb[5] - bb[2] + 0.01f);
            if (vol < best_vol) best_vol = vol, best = static_cast<int>(i);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return -1;
    }
    return best;
}

uint8_t* InstanceAt(uint8_t* mc, int index) {
    uint32_t count;
    uint8_t** arr;
    if (index < 0 || !CollInstances(mc, &count, &arr) || static_cast<uint32_t>(index) >= count) return nullptr;
    __try {
        return Plausible(arr[index]) ? arr[index] : nullptr;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

uint8_t* Manager() {
    __try {
        return *reinterpret_cast<uint8_t**>(ExeAddress(kModelInstanceManager));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

}  // namespace

bool Resolve(const float pos[3], Hit* out) {
    CollRaw cols[kMaxCollections];
    const int n = EnumCollections(cols, kMaxCollections);
    float best_vol = 3.4e38f;
    int best_c = -1, best_i = -1, total = 0;
    for (int c = 0; c < n; ++c) {
        int hits = 0;
        const int i = FindInCollection(cols[c].mc, pos, &hits);
        total += hits;
        if (i < 0) continue;
        uint8_t* mi = InstanceAt(cols[c].mc, i);
        if (!mi) continue;
        const float* bb = reinterpret_cast<const float*>(mi + kMiBBox);
        const float vol = (bb[3] - bb[0]) * (bb[4] - bb[1]) * (bb[5] - bb[2]);
        if (vol < best_vol) best_vol = vol, best_c = c, best_i = i;
    }
    if (best_c < 0) return false;
    out->loc = cols[best_c].title;
    out->set = cols[best_c].near_set ? "nl" : "fl";
    out->index = best_i;
    out->candidates = total;
    return true;
}

uint8_t* Instance(const std::string& id) {
    std::string loc;
    bool nr;
    int idx;
    if (!sel::ParseStaticId(id, &loc, &nr, &idx)) return nullptr;
    CollRaw cols[kMaxCollections];
    const int n = EnumCollections(cols, kMaxCollections);
    for (int c = 0; c < n; ++c) {
        if (cols[c].near_set == nr && loc == cols[c].title) return InstanceAt(cols[c].mc, idx);
    }
    return nullptr;
}

bool ReadMatrix(uint8_t* mi, float xf[16], bool* from_matrix) {
    float bb[6] = {};
    float t[3] = {}, r[9] = {};
    bool ok = false;
    __try {
        memcpy(bb, mi + kMiBBox, sizeof bb);
        memcpy(t, mi + kMiMatrix, sizeof t);          // render slot: translation, then the 3x3 (rows = axes)
        memcpy(r, mi + kMiMatrix + 12, sizeof r);
        ok = true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    memset(xf, 0, 16 * sizeof(float));
    xf[0] = xf[5] = xf[10] = xf[15] = 1.0f;
    *from_matrix = false;
    if (!ok) return false;
    const float c[3] = {(bb[0] + bb[3]) * 0.5f, (bb[1] + bb[4]) * 0.5f, (bb[2] + bb[5]) * 0.5f};
    xf[12] = c[0], xf[13] = c[1], xf[14] = c[2];
    // sanity: finite, translation inside the box (+ half its size slack: a pivot at the foot of a building), rows ~ unit length
    bool good = std::isfinite(t[0] + t[1] + t[2]);
    for (int i = 0; i < 9; ++i) good &= std::isfinite(r[i]);
    for (int i = 0; i < 3 && good; ++i) {
        const float half = (bb[3 + i] - bb[i]) * 0.5f + 1.0f;
        good &= std::fabs(t[i] - c[i]) <= half * 1.5f;
        const float len = std::sqrt(r[i * 3] * r[i * 3] + r[i * 3 + 1] * r[i * 3 + 1] + r[i * 3 + 2] * r[i * 3 + 2]);
        good &= len > 0.01f && len < 100.0f;
    }
    if (!good) {
        static int logged = 0;
        if (logged++ < 4) {
            LOG("ld_static: instance %p: matrix read failed the check; box (%.1f %.1f %.1f)-(%.1f %.1f %.1f), slot t (%.2f %.2f %.2f), rows (%.2f %.2f %.2f | "
                "%.2f %.2f %.2f | %.2f %.2f %.2f)", mi, bb[0], bb[1], bb[2], bb[3], bb[4], bb[5], t[0], t[1], t[2], r[0], r[1], r[2], r[3], r[4], r[5], r[6],
                r[7], r[8]);
        }
        return false;
    }
    for (int row = 0; row < 3; ++row) {
        for (int col = 0; col < 3; ++col) xf[row * 4 + col] = r[row * 3 + col];
    }
    xf[12] = t[0], xf[13] = t[1], xf[14] = t[2];
    *from_matrix = true;
    return true;
}

bool SetShown(uint8_t* mi, bool shown) {
    uint8_t* mgr = Manager();
    if (!mgr || !mi) return false;
    __try {
        reinterpret_cast<void (*)(void*, void*)>(ExeAddress(shown ? kShowModelInstance : kHideModelInstance))(mgr, mi);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

uint8_t* CreateGhost(uint8_t* mi, const float xf[16]) {
    uint8_t* mgr = Manager();
    if (!mgr || !mi) return nullptr;
    alignas(16) float m[16];
    memcpy(m, xf, sizeof m);
    uint8_t* g = nullptr;
    __try {
        g = reinterpret_cast<uint8_t* (*)(const void*, const float*, bool, bool)>(ExeAddress(kCreateStaticInstance))(mi + kMiModel, m, false, false);
        if (!g) return nullptr;
        reinterpret_cast<void (*)(void*, void*)>(ExeAddress(kShowModelInstance))(mgr, g);
        g[kMiOpacity] = kGhostOpacity;
        _InterlockedOr(reinterpret_cast<volatile long*>(g + kMiDirty), 1);
        *reinterpret_cast<uint32_t*>(g + kMiFlags) |= kTranslucent;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        LOG("ld_static: ghost creation faulted");
        return nullptr;
    }
    return g;
}

void MoveGhost(uint8_t* ghost, const float xf[16]) {
    alignas(16) float m[16];
    memcpy(m, xf, sizeof m);
    __try {
        reinterpret_cast<void (*)(void*, const float*)>(ExeAddress(kMiSetMatrix))(ghost, m);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    ReassertGhost(ghost);
}

void ReassertGhost(uint8_t* ghost) {
    __try {
        if (ghost[kMiOpacity] != kGhostOpacity) {
            ghost[kMiOpacity] = kGhostOpacity;
            _InterlockedOr(reinterpret_cast<volatile long*>(ghost + kMiDirty), 1);
        }
        *reinterpret_cast<uint32_t*>(ghost + kMiFlags) |= kTranslucent;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

void FreeGhost(uint8_t* ghost) {
    uint8_t* mgr = Manager();
    if (!mgr || !ghost) return;
    __try {
        reinterpret_cast<void (*)(void*, void*, bool)>(ExeAddress(kAddToDeleteQueue))(mgr, ghost, false);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

}  // namespace jc3mod::features::ld_static
