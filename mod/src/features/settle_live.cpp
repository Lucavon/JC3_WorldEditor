// SL: settlement / outpost / province / region records edited live, see settle_live.h and docs/research/SL_settlements_live.md.
#include "features/settle_live.h"

#include <Windows.h>

#include <cmath>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <vector>

#include "code_patch.h"
#include "config.h"
#include "features/game_jobs.h"
#include "features/settle_live_math.h"
#include "log.h"

namespace jc3mod::features::settle_live {
namespace {

namespace sm = jc3mod::settle_live_math;

// Retail addresses (SL_settlements_live.md §2; decompiles ghidra-projects/out/sl/sl_b1.c .. sl_b5.c, builder.c).
constexpr uintptr_t kRevMgr = 0x142f189c8;          // CRevolutionManager*
constexpr uintptr_t kBuilder = 0x140df04f0;         // (mgr, const SRevolution*): what CreateRevolution runs per loaded file
constexpr uintptr_t kAssignFromFloats = 0x14004c650;  // CCardinalSpline::AssignFromFloats(this, const float*, u64 n): n >= 16, n % 4 == 0
constexpr uintptr_t kBogusSettlements = 0x142f37eb0;  // the bogus province's settlement vector (a centre in no province)
constexpr uintptr_t kCurrentSettlement = 0x142f37ef0;  // CSettlement::s_CurrentSettlement (weak_ptr: px, counter), read 0x14088f4a0
constexpr uintptr_t kCurrentProvince = 0x142f37208;    // current province (weak_ptr to the CProvince; its record at +0xc8)
constexpr size_t kMgrRegions = 0x38, kMgrChaos = 0x58, kMgrLock = 0x3d0, kMgrCache = 0x3d8, kMgrCacheIdx = 0x438, kMgrCacheNone = 0x440;
constexpr size_t kRgName = 0x20, kRgLoc = 0x4c, kRgBorder = 0x58, kRgProvinces = 0x90;
constexpr size_t kPvName = 0x30, kPvLoc = 0x5c, kPvBorder = 0x68, kPvSettlements = 0xa0, kPvSize = 0xe0;
constexpr size_t kStObj = 0x0, kStStatus = 0x20, kStId = 0x58, kStName = 0x60, kStLoc = 0x8c, kStInvisible = 0x90, kStType = 0x94,
                 kStBorder = 0x98, kStChaos = 0xd0, kStShown = 0xf0, kStIgnore = 0x139, kStSize = 0x140;
constexpr size_t kBdCw = 0x20, kBdCenter = 0x24, kBdRsq = 0x30;
constexpr size_t kChObj = 0x0, kChSettlement = 0x10, kChId = 0x1c, kChPos = 0x54, kChSize = 0x108;
constexpr size_t kObjData = 0xc8, kSoTransformT = 0x100;  // CSettlement / CChaosReward: record pointer; CSettlement m_Transform row 3
constexpr int kTickEvery = 120;                           // post-sim frames between rebuild checks

bool Enabled() { return config::GateOn(config::Gate::kSettleLive); }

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
template <class T>
bool W(uintptr_t a, T v) {
    __try {
        *reinterpret_cast<T*>(a) = v;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool Copy(void* dst, uintptr_t src, size_t n) {
    __try {
        memcpy(dst, reinterpret_cast<const void*>(src), n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool CallAssign(uintptr_t spline, const float* f, size_t n) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, const float*, unsigned long long)>(ExeAddress(kAssignFromFloats))(spline, f, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool CallBuilder(uintptr_t mgr, const void* rev) {
    __try {
        reinterpret_cast<void (*)(uintptr_t, const void*)>(ExeAddress(kBuilder))(mgr, rev);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// MSVC std::string (buf/ptr +0, size +0x10, capacity +0x18).
std::string Str(uintptr_t s) {
    const unsigned long long size = R<unsigned long long>(s + 0x10), cap = R<unsigned long long>(s + 0x18);
    if (size > 512) return "";
    const uintptr_t p = cap > 15 ? R<uintptr_t>(s) : s;
    std::string o(size, '\0');
    if (size && !Copy(o.data(), p, size)) return "";
    return o;
}

std::string Err(const std::string& e) { return "{\"ok\":false,\"error\":" + game_jobs::Quote(e) + "}"; }

std::string F(double v) {
    char b[32];
    snprintf(b, sizeof b, "%.3f", v);
    return b;
}

// --- the records ---------------------------------------------------------------------------------------------------------

struct Rec {
    char kind = 's';         // s settlement, p province, r region
    uintptr_t addr = 0;      // the record
    uintptr_t province = 0;  // s: the province record whose vector holds it; p: itself
    std::string name, province_name, region_name;
};

size_t BorderOff(char k) { return k == 's' ? kStBorder : k == 'p' ? kPvBorder : kRgBorder; }
size_t LocOff(char k) { return k == 's' ? kStLoc : k == 'p' ? kPvLoc : kRgLoc; }

bool Range(uintptr_t vec, size_t stride, uintptr_t* b, uintptr_t* e) {
    *b = R<uintptr_t>(vec), *e = R<uintptr_t>(vec + 8);
    if (*b == 0 && *e == 0) return true;
    return Plausible(*b) && *e >= *b && (*e - *b) % stride == 0 && (*e - *b) / stride < 100000;
}

std::vector<Rec> All(uintptr_t mgr) {
    std::vector<Rec> out;
    uintptr_t rb, re;
    if (!Range(mgr + kMgrRegions, 8, &rb, &re)) return out;
    for (uintptr_t p = rb; p < re; p += 8) {
        const uintptr_t rg = R<uintptr_t>(p);
        if (!Plausible(rg)) continue;
        Rec r;
        r.kind = 'r', r.addr = rg, r.name = Str(rg + kRgName), r.region_name = r.name;
        out.push_back(r);
        uintptr_t pb, pe;
        if (!Range(rg + kRgProvinces, kPvSize, &pb, &pe)) continue;
        for (uintptr_t pv = pb; pv < pe; pv += kPvSize) {
            Rec q;
            q.kind = 'p', q.addr = pv, q.province = pv, q.name = Str(pv + kPvName), q.region_name = r.name, q.province_name = q.name;
            out.push_back(q);
            uintptr_t sb, se;
            if (!Range(pv + kPvSettlements, kStSize, &sb, &se)) continue;
            for (uintptr_t st = sb; st < se; st += kStSize) {
                Rec s;
                s.kind = 's', s.addr = st, s.province = pv, s.name = Str(st + kStName), s.province_name = q.name, s.region_name = r.name;
                out.push_back(s);
            }
        }
    }
    return out;
}

// NAME, "s:NAME", "p:NAME", "r:NAME". Settlements first (a province and a settlement may share a name).
// "id:HEX" = by record ID (the file's packed u64); a name may carry %XX escapes (spaces).
size_t IdOff(char k) { return k == 's' ? kStId : k == 'p' ? 0x24 : 0x14; }
bool Find(const std::vector<Rec>& all, const std::string& arg, Rec* out) {
    std::string name = arg;
    std::string kinds = "spr";
    if (arg.size() > 2 && arg[1] == ':' && (arg[0] == 's' || arg[0] == 'p' || arg[0] == 'r')) kinds = arg.substr(0, 1), name = arg.substr(2);
    unsigned long long id = 0;
    const bool by_id = name.size() > 3 && name.compare(0, 3, "id:") == 0 && sm::ParseId(name.substr(3), &id);
    if (!by_id) name = sm::Unescape(name);
    for (char k : kinds) {
        for (const Rec& r : all) {
            if (r.kind != k) continue;
            if (by_id ? R<unsigned long long>(r.addr + IdOff(k)) == sm::MemId(id) : r.name == name) return *out = r, true;
        }
    }
    return false;
}

sm::Fields ReadBorder(uintptr_t bd) {
    sm::Fields f;
    uintptr_t b, e;
    if (Range(bd, 16, &b, &e) && e > b) {
        f.floats.resize((e - b) / 4);
        if (!Copy(f.floats.data(), b, e - b)) f.floats.clear();
    }
    f.clockwise = R<uint8_t>(bd + kBdCw) != 0;
    Copy(f.center, bd + kBdCenter, sizeof f.center);
    f.radius_sq = R<float>(bd + kBdRsq);
    return f;
}

uintptr_t Lock(uintptr_t mgr) {
    const uintptr_t cs = R<uintptr_t>(mgr + kMgrLock);
    if (!Plausible(cs)) return 0;
    EnterCriticalSection(reinterpret_cast<LPCRITICAL_SECTION>(cs));
    return cs;
}
void Unlock(uintptr_t cs) {
    if (cs) LeaveCriticalSection(reinterpret_cast<LPCRITICAL_SECTION>(cs));
}

// The 4-entry position -> settlement cache (FUN_140d550d0) back to "empty", as the builder does before a build. Under the lock.
void FlushCache(uintptr_t mgr) {
    float none[3];
    Copy(none, mgr + kMgrCacheNone, sizeof none);
    const uintptr_t none_p = R<uintptr_t>(mgr + kMgrCacheNone + 0x10);
    for (int i = 0; i < 4; ++i) {
        const uintptr_t e = mgr + kMgrCache + 0x18ull * i;
        W(e, none[0]), W(e + 4, none[1]), W(e + 8, none[2]), W(e + 0x10, none_p);
    }
    W<unsigned long long>(mgr + kMgrCacheIdx, 0);
}

// Writes a border (empty = dropped: no points, the containment test then needs >= 4 and fails). Under the lock.
bool WriteBorder(uintptr_t bd, const sm::Fields& f) {
    if (f.floats.empty()) {
        if (!W(bd + 8, R<uintptr_t>(bd))) return false;  // end = begin: POD points, capacity kept
    } else if (f.floats.size() < 16 || f.floats.size() % 4 || !CallAssign(bd, f.floats.data(), f.floats.size())) {
        return false;
    }
    if (!f.floats.empty() && (R<uintptr_t>(bd + 8) - R<uintptr_t>(bd)) != f.floats.size() * 4) return false;
    W<uint8_t>(bd + kBdCw, f.clockwise ? 1 : 0);
    W(bd + kBdCenter, f.center[0]), W(bd + kBdCenter + 4, f.center[1]), W(bd + kBdCenter + 8, f.center[2]);
    W(bd + kBdRsq, f.radius_sq);
    return true;
}

// The settlement's CSettlement while it is alive and bound to this record (boost::weak_ptr: px +0, counter +8 with use count +8).
uintptr_t LiveObject(uintptr_t rec, uintptr_t expect_data) {
    const uintptr_t px = R<uintptr_t>(rec + kStObj), ctrl = R<uintptr_t>(rec + kStObj + 8);
    if (!Plausible(px) || !Plausible(ctrl) || R<int>(ctrl + 8) <= 0) return 0;
    return R<uintptr_t>(px + kObjData) == expect_data ? px : 0;
}

// --- registry ------------------------------------------------------------------------------------------------------------

struct Flags {
    uint8_t invisible = 0, shown = 1, ignore = 0;
    int type = 0;
    uint32_t loc = 0;
};
struct Put {  // a record as a build wrote it (settle put)
    unsigned long long id = 0;
    uint32_t loc = 0;
    int type = 0;
    uint8_t invisible = 0;
    sm::Fields f;
};
struct Entry {
    char kind = 's';
    bool snap_ok = false, added = false, dropped = false, has_put = false;
    sm::Fields snap, cur;  // at first touch / now
    Flags snap_flags, cur_flags;
    double moved_dx = 0, moved_dz = 0;  // a settlement's object + chaos positions moved this far (undone by restore)
    double obj_dx = 0, obj_dz = 0;      // the object alone moved this far (put: follows the centre, as the builder places it)
    Put put;
};
std::map<std::string, Entry> g_reg;  // record name (with kind prefix) -> entry. Game thread only.
uintptr_t g_gen = 0;                 // first region record when the registry was last applied: a rebuild changes it
bool g_tick = false;

std::string RegKey(const Rec& r) { return std::string(1, r.kind) + ":" + r.name; }

Flags ReadFlags(const Rec& r) {
    Flags fl;
    fl.loc = R<uint32_t>(r.addr + LocOff(r.kind));
    if (r.kind == 's') {
        fl.invisible = R<uint8_t>(r.addr + kStInvisible), fl.shown = R<uint8_t>(r.addr + kStShown), fl.ignore = R<uint8_t>(r.addr + kStIgnore);
        fl.type = R<int>(r.addr + kStType);
    }
    return fl;
}
void WriteFlags(const Rec& r, const Flags& fl) {
    W(r.addr + LocOff(r.kind), fl.loc);
    if (r.kind != 's') return;
    W(r.addr + kStInvisible, fl.invisible), W(r.addr + kStShown, fl.shown), W(r.addr + kStIgnore, fl.ignore), W(r.addr + kStType, fl.type);
}

Entry& Touch(const Rec& r) {
    Entry& e = g_reg[RegKey(r)];
    if (!e.snap_ok) {
        e.kind = r.kind, e.snap = ReadBorder(r.addr + BorderOff(r.kind)), e.snap_flags = ReadFlags(r), e.snap_ok = true;
        e.cur = e.snap, e.cur_flags = e.snap_flags;
    }
    return e;
}

uintptr_t Mgr() {
    const uintptr_t m = R<uintptr_t>(ExeAddress(kRevMgr));
    return Plausible(m) ? m : 0;
}
uintptr_t Gen(uintptr_t mgr) { return R<uintptr_t>(R<uintptr_t>(mgr + kMgrRegions)); }

// A settlement's object matrix and its chaos records follow a move by (dx, dz).
int MoveAttached(uintptr_t mgr, const Rec& r, double dx, double dz) {
    int n = 0;
    if (r.kind != 's') return 0;
    const uintptr_t obj = LiveObject(r.addr, r.addr);
    if (obj) {
        W(obj + kSoTransformT, float(R<float>(obj + kSoTransformT) + dx));
        W(obj + kSoTransformT + 8, float(R<float>(obj + kSoTransformT + 8) + dz));
    }
    const unsigned long long id = R<unsigned long long>(r.addr + kStId);
    uintptr_t cb, ce;
    if (!Range(mgr + kMgrChaos, kChSize, &cb, &ce)) return 0;
    for (uintptr_t c = cb; c < ce; c += kChSize) {
        if (R<unsigned long long>(c + kChSettlement) != id) continue;
        W(c + kChPos, float(R<float>(c + kChPos) + dx));
        W(c + kChPos + 8, float(R<float>(c + kChPos + 8) + dz));
        ++n;
    }
    return n;
}

// A settlement's object matrix alone by (dx, dz) (the builder stands a CSettlement at its border's centre).
bool MoveObject(const Rec& r, double dx, double dz) {
    const uintptr_t obj = r.kind == 's' ? LiveObject(r.addr, r.addr) : 0;
    if (!obj) return false;
    W(obj + kSoTransformT, float(R<float>(obj + kSoTransformT) + dx));
    W(obj + kSoTransformT + 8, float(R<float>(obj + kSoTransformT + 8) + dz));
    return true;
}

// The province (by the current province borders) holding a point; "" = none.
std::string ProvinceAt(const std::vector<Rec>& all, double x, double z) {
    for (const Rec& q : all) {
        if (q.kind == 'p' && sm::Inside(ReadBorder(q.addr + kPvBorder), x, z)) return q.name;
    }
    return "";
}

std::string Describe(uintptr_t mgr, const Rec& r, const std::vector<Rec>& all, bool loop) {
    const sm::Fields f = ReadBorder(r.addr + BorderOff(r.kind));
    std::string o = "{\"kind\":\"" + std::string(1, r.kind) + "\",\"name\":" + game_jobs::Quote(r.name);
    o += ",\"center\":[" + F(f.center[0]) + "," + F(f.center[1]) + "," + F(f.center[2]) + "],\"radius\":" + F(std::sqrt(std::fmax(0.f, f.radius_sq)));
    o += ",\"points\":" + std::to_string(f.floats.size() / 4) + ",\"clockwise\":" + (f.clockwise ? "true" : "false");
    if (r.kind == 's') {
        char b[256];
        snprintf(b, sizeof b, ",\"id\":\"%016llx\",\"type\":%d,\"status\":%d,\"invisible\":%d,\"shown\":%d,\"ignore\":%d,\"object\":%s,\"chaos\":%llu",
                 sm::FileId(R<unsigned long long>(r.addr + kStId)), R<int>(r.addr + kStType), R<int>(r.addr + kStStatus), R<uint8_t>(r.addr + kStInvisible),
                 R<uint8_t>(r.addr + kStShown), R<uint8_t>(r.addr + kStIgnore), LiveObject(r.addr, r.addr) ? "true" : "false",
                 (unsigned long long)((R<uintptr_t>(r.addr + kStChaos + 8) - R<uintptr_t>(r.addr + kStChaos)) / 2));
        o += b;
        o += ",\"province\":" + game_jobs::Quote(r.province_name) + ",\"region\":" + game_jobs::Quote(r.region_name);
        const std::string at = f.floats.empty() ? "" : ProvinceAt(all, f.center[0], f.center[2]);
        o += ",\"province_at_center\":" + game_jobs::Quote(at);
    } else if (r.kind == 'p') {
        o += ",\"region\":" + game_jobs::Quote(r.region_name);
    }
    const auto it = g_reg.find(RegKey(r));
    if (it != g_reg.end()) o += std::string(",\"edited\":true,\"dropped\":") + (it->second.dropped ? "true" : "false") + ",\"added\":" + (it->second.added ? "true" : "false");
    if (loop) {
        const std::vector<double> xz = sm::LoopOf(f.floats);
        o += ",\"loop\":[";
        for (size_t i = 0; i < xz.size(); ++i) o += (i ? "," : "") + F(xz[i]);
        o += "]";
    }
    (void)mgr;
    return o + "}";
}

// --- add a record through the engine's builder ---------------------------------------------------------------------------

#pragma pack(push, 8)
struct AdfArray {
    const void* data;
    uint32_t count, pad;
};
struct SettlementInfo {  // ADF SettlementInfo 0x40 (revolution.md §1)
    unsigned long long id;
    const char* name;
    uint32_t loc;
    uint8_t type, invisible, pad0[2];
    float center[3];
    uint32_t pad1;
    const float* border;
    uint32_t border_count, pad2;
    uint8_t clockwise, pad3[3];
    float radius_sq;
};
struct Revolution {  // ADF Revolution 0x80: ROMs, Chops, Priests, Chaos, Settlements, Provinces, Regions, ResupplyPoints
    AdfArray roms, chops, priests, chaos, settlements, provinces, regions, resupply;
};
#pragma pack(pop)
static_assert(sizeof(SettlementInfo) == 0x40 && offsetof(SettlementInfo, border) == 0x28 && offsetof(SettlementInfo, radius_sq) == 0x3c);
static_assert(sizeof(Revolution) == 0x80 && offsetof(Revolution, settlements) == 0x40);

struct Span {
    uintptr_t vec, b, e;
};

// Records live by value in vectors: a vector that grew moved them. Objects whose record pointer pointed into the old range
// get the new address (CSettlement +0xc8 / CChaosReward +0xc8).
int Rebase(const std::vector<Span>& before, size_t stride) {
    int n = 0;
    for (const Span& s : before) {
        const uintptr_t nb = R<uintptr_t>(s.vec), ne = R<uintptr_t>(s.vec + 8);
        if (nb == s.b || !Plausible(nb)) continue;
        const size_t count = (s.e - s.b) / stride;
        for (size_t i = 0; i < count && nb + i * stride < ne; ++i) {
            const uintptr_t rec = nb + i * stride;
            const uintptr_t obj = LiveObject(rec, s.b + i * stride);
            if (obj && W(obj + kObjData, rec)) ++n;
        }
    }
    return n;
}

std::string AddRecord(uintptr_t mgr, const std::string& name, const Put& p, int* rebased) {
    std::vector<Span> sets, chaos;
    for (const Rec& q : All(mgr)) {
        if (q.kind == 'p') sets.push_back({q.addr + kPvSettlements, R<uintptr_t>(q.addr + kPvSettlements), R<uintptr_t>(q.addr + kPvSettlements + 8)});
    }
    const uintptr_t bogus = ExeAddress(kBogusSettlements);
    sets.push_back({bogus, R<uintptr_t>(bogus), R<uintptr_t>(bogus + 8)});
    chaos.push_back({mgr + kMgrChaos, R<uintptr_t>(mgr + kMgrChaos), R<uintptr_t>(mgr + kMgrChaos + 8)});

    SettlementInfo si{};
    si.id = p.id, si.name = name.c_str(), si.loc = p.loc, si.type = uint8_t(p.type), si.invisible = p.invisible;
    memcpy(si.center, p.f.center, sizeof si.center);
    si.border = p.f.floats.data(), si.border_count = uint32_t(p.f.floats.size()), si.clockwise = p.f.clockwise ? 1 : 0, si.radius_sq = p.f.radius_sq;
    Revolution rev{};
    rev.settlements = {&si, 1, 0};
    if (!CallBuilder(mgr, &rev)) return "the revolution builder faulted";  // takes the manager's lock itself
    const uintptr_t cs = Lock(mgr);
    *rebased = Rebase(sets, kStSize) + Rebase(chaos, kChSize);
    Unlock(cs);
    return "";
}

// --- apply ---------------------------------------------------------------------------------------------------------------

// Writes an entry's current state into its record (under the lock). Returns "" or why not.
std::string Apply(uintptr_t mgr, const Rec& r, const Entry& e) {
    const uintptr_t cs = Lock(mgr);
    if (!cs) return "no revolution manager lock";
    sm::Fields f = e.cur;
    if (e.dropped) f.floats.clear();
    const bool ok = WriteBorder(r.addr + BorderOff(r.kind), f);
    Flags fl = e.cur_flags;
    if (e.dropped && r.kind == 's') fl.invisible = 1, fl.shown = 0, fl.ignore = 1;
    WriteFlags(r, fl);
    FlushCache(mgr);
    Unlock(cs);
    return ok ? "" : "border write failed";
}

// After a rebuild of the records: every entry again (added records are added again first).
void Reapply(uintptr_t mgr) {
    int done = 0, missing = 0;
    for (auto& [key, e] : g_reg) {
        const std::string name = key.substr(2);
        Rec r;
        if (!Find(All(mgr), key, &r) && e.added && e.has_put) {
            int rb = 0;
            AddRecord(mgr, name, e.put, &rb);
        }
        if (!Find(All(mgr), key, &r)) {
            ++missing;
            continue;
        }
        if (e.added) W<int>(r.addr + kStStatus, 1);
        Apply(mgr, r, e);
        // relative moves (object matrix, chaos positions) are not repeated: what a rebuild reads may already have them
        e.moved_dx = e.moved_dz = e.obj_dx = e.obj_dz = 0;
        ++done;
    }
    log::Write("settle_live: records rebuilt, %d edit(s) applied again, %d not found", done, missing);
}

int g_frames = 0;
void Tick() {
    if (++g_frames < kTickEvery) return;
    g_frames = 0;
    if (g_reg.empty()) return;
    const uintptr_t mgr = Mgr();
    if (!mgr) return;
    const uintptr_t gen = Gen(mgr);
    if (!Plausible(gen) || gen == g_gen) return;
    g_gen = gen;
    Reapply(mgr);
}
void EnsureTick() {
    if (g_tick) return;
    g_tick = game_jobs::AddTick(game_jobs::kPostSim, &Tick);
}

std::string Done(uintptr_t mgr, const Rec& r, const std::string& extra = "") {
    std::vector<Rec> all = All(mgr);
    Rec now = r;
    Find(all, RegKey(r), &now);
    std::string d = Describe(mgr, now, all, false);
    return "{\"ok\":true,\"record\":" + d + extra + "}";
}

std::string Job(const std::vector<std::string>& a) {
    const uintptr_t mgr = Mgr();
    if (!mgr) return Err("no CRevolutionManager (world not loaded?)");
    EnsureTick();
    if (!g_gen) g_gen = Gen(mgr);
    const std::string sub = a[1];
    const std::vector<Rec> all = All(mgr);
    if (sub == "list") {
        const std::string want = a.size() > 2 ? a[2] : "spr";
        std::string o = "{\"ok\":true,\"records\":[";
        int n = 0;
        for (const Rec& r : all) {
            if (want.find(r.kind) == std::string::npos) continue;
            o += (n++ ? "," : "") + Describe(mgr, r, all, false);
        }
        return o + "],\"count\":" + std::to_string(n) + "}";
    }
    if (sub == "current") {  // read-only: the settlement / province the engine has entered (CSettlement update / CProvince::UpdatePreSim)
        auto rec_name = [](uintptr_t px_at, size_t name_off) -> std::string {
            const uintptr_t px = R<uintptr_t>(px_at), ctrl = R<uintptr_t>(px_at + 8);
            if (!Plausible(px) || !Plausible(ctrl) || R<int>(ctrl + 8) <= 0) return "";
            const uintptr_t rec = R<uintptr_t>(px + kObjData);
            return Plausible(rec) ? Str(rec + name_off) : "";
        };
        return "{\"ok\":true,\"settlement\":" + game_jobs::Quote(rec_name(ExeAddress(kCurrentSettlement), kStName)) +
               ",\"province\":" + game_jobs::Quote(rec_name(ExeAddress(kCurrentProvince), kPvName)) + "}";
    }
    if (sub == "reg") {
        std::string o = "{\"ok\":true,\"edits\":[";
        int n = 0;
        for (auto& [key, e] : g_reg) {
            o += std::string(n++ ? "," : "") + "{\"key\":" + game_jobs::Quote(key) + ",\"dropped\":" + (e.dropped ? "true" : "false") +
                 ",\"added\":" + (e.added ? "true" : "false") + ",\"moved\":[" + F(e.moved_dx) + "," + F(e.moved_dz) + "]}";
        }
        return o + "]}";
    }
    if (a.size() < 3) return Err("usage: settle list [s|p|r] | get|border|move|put|drop|restore|forget NAME ... | reg");
    const std::string& name = a[2];
    if ((sub == "restore" || sub == "forget") && name == "*") {
        int n = 0;
        if (sub == "restore") {
            for (auto& [key, e] : g_reg) {
                Rec r;
                if (!Find(All(mgr), key, &r)) continue;
                Entry back = e;
                back.cur = e.snap, back.cur_flags = e.snap_flags, back.dropped = e.added;
                Apply(mgr, r, back);
                if (e.moved_dx != 0 || e.moved_dz != 0) MoveAttached(mgr, r, -e.moved_dx, -e.moved_dz);
                if (e.obj_dx != 0 || e.obj_dz != 0) MoveObject(r, -e.obj_dx, -e.obj_dz);
                ++n;
            }
        }
        g_reg.clear();
        return "{\"ok\":true,\"entries\":" + std::to_string(n) + "}";
    }
    if (sub == "put") {
        // settle put NAME ID LOC TYPE INVIS CW CX CY CZ RSQ F...
        std::vector<double> v;
        unsigned long long id = 0;
        if (a.size() < 11 + 16 || !sm::ParseId(a[3], &id) || !sm::Numbers(a, 4, &v)) return Err("usage: settle put NAME ID LOC TYPE INVIS CW CX CY CZ RSQ F... (>= 16 border floats)");
        Put p;
        p.id = id, p.loc = uint32_t(v[0]), p.type = int(v[1]), p.invisible = uint8_t(v[2] != 0);
        p.f.clockwise = v[3] != 0, p.f.center[0] = float(v[4]), p.f.center[1] = float(v[5]), p.f.center[2] = float(v[6]), p.f.radius_sq = float(v[7]);
        for (size_t i = 8; i < v.size(); ++i) p.f.floats.push_back(float(v[i]));
        if (p.f.floats.size() < 16 || p.f.floats.size() % 4) return Err("settle put: border floats must be x y z t per point, >= 4 points");
        std::string bare = name;
        if (bare.size() > 2 && bare[1] == ':') bare = bare.substr(2);
        bare = sm::Unescape(bare);
        Rec r;
        if (Find(all, name, &r)) {
            Entry& e = Touch(r);
            const double dx = double(p.f.center[0]) - e.cur.center[0], dz = double(p.f.center[2]) - e.cur.center[2];
            if (r.kind == 's' && !e.cur.floats.empty() && MoveObject(r, dx, dz)) e.obj_dx += dx, e.obj_dz += dz;
            e.cur = p.f, e.dropped = false;
            e.cur_flags.loc = p.loc;
            if (r.kind == 's') e.cur_flags.type = p.type, e.cur_flags.invisible = p.invisible, e.cur_flags.shown = 1, e.cur_flags.ignore = 0;
            const std::string why = Apply(mgr, r, e);
            if (!why.empty()) return Err("settle put: " + why);
            return Done(mgr, r, ",\"added\":false");
        }
        int rebased = 0;
        const std::string why = AddRecord(mgr, bare, p, &rebased);
        if (!why.empty()) return Err("settle put: " + why);
        const std::vector<Rec> now = All(mgr);
        if (!Find(now, "s:" + name.substr(name.size() > 2 && name[1] == ':' ? 2 : 0), &r)) {
            return Err("settle put: the builder added no record (its centre lies in no province: the bogus province holds it, nothing finds it)");
        }
        W<int>(r.addr + kStStatus, 1);  // DISCOVERED, so the PDA shows the preview (a restart starts it undiscovered)
        Entry& e = Touch(r);
        e.added = true, e.has_put = true, e.put = p;
        g_gen = Gen(mgr);
        return Done(mgr, r, ",\"added\":true,\"rebased\":" + std::to_string(rebased) +
                                ",\"note\":\"record only: discovery, banner and liberation need its CSettlement object (next world start)\"");
    }
    if (sub == "chaos") {  // settle chaos ID x y z: a chaos record's position (its object moved); membership stays as loaded
        std::vector<double> p;
        unsigned long long id = 0;
        if (!sm::ParseId(name, &id) || !sm::Numbers(a, 3, &p) || p.size() != 3) return Err("usage: settle chaos ID x y z");
        uintptr_t cb, ce;
        if (!Range(mgr + kMgrChaos, kChSize, &cb, &ce)) return Err("settle chaos: no chaos records");
        const unsigned long long mem = sm::MemId(id);
        for (uintptr_t c = cb; c < ce; c += kChSize) {
            if (R<unsigned long long>(c + kChId) != mem) continue;
            const uintptr_t cs = Lock(mgr);
            W(c + kChPos, float(p[0])), W(c + kChPos + 4, float(p[1])), W(c + kChPos + 8, float(p[2]));
            Unlock(cs);
            std::string owner;
            const unsigned long long sid = R<unsigned long long>(c + kChSettlement);
            for (const Rec& q : all) {
                if (q.kind == 's' && R<unsigned long long>(q.addr + kStId) == sid) owner = q.name;
            }
            std::string at;
            for (const Rec& q : all) {
                if (q.kind == 's' && sm::Inside(ReadBorder(q.addr + kStBorder), p[0], p[2])) at = q.name;
            }
            std::string o = "{\"ok\":true,\"chaos\":\"" + std::string(a[2]) + "\",\"settlement\":" + game_jobs::Quote(owner);
            if (at != owner) o += ",\"warning\":" + game_jobs::Quote("now inside '" + at + "' but it still counts for '" + owner + "' until a restart");
            return o + "}";
        }
        return Err("settle chaos: no chaos record " + name);
    }
    Rec r;
    if (!Find(all, name, &r)) return Err("settle: no record named " + name);
    if (sub == "get") return "{\"ok\":true,\"record\":" + Describe(mgr, r, all, true) + "}";
    if (sub == "forget") {
        g_reg.erase(RegKey(r));
        return "{\"ok\":true}";
    }
    if (sub == "restore") {
        auto it = g_reg.find(RegKey(r));
        if (it == g_reg.end()) return "{\"ok\":true,\"was\":false}";
        Entry back = it->second;
        back.cur = back.snap, back.cur_flags = back.snap_flags, back.dropped = back.added;
        const std::string why = Apply(mgr, r, back);
        if (back.moved_dx != 0 || back.moved_dz != 0) MoveAttached(mgr, r, -back.moved_dx, -back.moved_dz);
        if (back.obj_dx != 0 || back.obj_dz != 0) MoveObject(r, -back.obj_dx, -back.obj_dz);
        g_reg.erase(it);
        if (!why.empty()) return Err("settle restore: " + why);
        return Done(mgr, r, ",\"was\":true");
    }
    if (sub == "drop") {
        Entry& e = Touch(r);
        e.dropped = true;
        const std::string why = Apply(mgr, r, e);
        if (!why.empty()) return Err("settle drop: " + why);
        return Done(mgr, r);
    }
    if (sub == "border") {
        std::vector<double> xz;
        if (!sm::Numbers(a, 3, &xz)) return Err("usage: settle border NAME x z x z ... (>= 4 points)");
        Entry& e = Touch(r);
        sm::Fields f;
        std::string err;
        const float y = e.snap.center[1] != 0 ? e.snap.center[1] : 1024.f;
        if (!sm::BorderFields(xz, y, 0.5, &f, &err)) return Err("settle border: " + err);
        e.cur = f, e.dropped = false;
        const std::string why = Apply(mgr, r, e);
        if (!why.empty()) return Err("settle border: " + why);
        std::string extra;
        if (r.kind == 's') {
            const std::string at = ProvinceAt(All(mgr), f.center[0], f.center[2]);
            if (at != r.province_name) {
                extra = ",\"warning\":" + game_jobs::Quote("the centre is now in province '" + at + "' but the record stays in '" + r.province_name +
                                                           "': position lookups (spawn / traffic rules) miss it until a restart; entering it still works");
            }
        }
        return Done(mgr, r, extra);
    }
    if (sub == "move") {
        std::vector<double> d;
        if (!sm::Numbers(a, 3, &d) || d.size() != 2) return Err("usage: settle move NAME dx dz");
        Entry& e = Touch(r);
        if (e.cur.floats.empty()) return Err("settle move: the record has no border");
        sm::Translate(&e.cur, d[0], d[1]);
        const std::string why = Apply(mgr, r, e);
        if (!why.empty()) return Err("settle move: " + why);
        const int chaos = MoveAttached(mgr, r, d[0], d[1]);
        e.moved_dx += d[0], e.moved_dz += d[1];
        return Done(mgr, r, ",\"chaos_moved\":" + std::to_string(chaos));
    }
    return Err("unknown settle command " + sub);
}

}  // namespace

std::string Handle(const std::vector<std::string>& a) {
    if (!Enabled()) return Err("settle_live disabled: " + config::GateOff(config::Gate::kSettleLive));
    if (a.size() < 2) return Err("usage: settle list [s|p|r] | get|border|move|put|drop|restore|forget NAME ... | reg");
    std::vector<std::string> args = a;
    return game_jobs::Run(game_jobs::kPostSim, "settle", [args] { return Job(args); }, 4000);
}

}  // namespace jc3mod::features::settle_live
