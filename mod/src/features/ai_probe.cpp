// Feature "ai_probe": reads the AI traffic manager and the ambient spawner (docs/research/R4c.md §5). No hook, no writes.
//
// Retail layouts (offsets verified in the retail decompilation 2026-10-21, ghidra-projects/out/{ob*,tz1,bt2,pr1}.c):
//   CAITrafficManager* at 0x142f186e8: +0x08/+0x10 pending SRoadOccupant* (AddRoadOccupant 0x14067aab0), +0x30/+0x38 SRoadData
//     vector (stride 0x30: u16 road id +0, u8 flags +6, occupant vector +8/+0x10; GetRoadData 0x140688590), +0xf0/+0xf8
//     STrafficZone* (AddNewTrafficZone 0x140675040), +0x130/+0x138 SAirSplineEntry (16 B: spline* +0, user +8, stamp +0xc;
//     GetAirTrafficSpline 0x140648fa0).
//   SRoadOccupant: radius +8, pos +0x10, vel +0x28, type +0x34, faction +0x38, T +0x3c, offset +0x40, road id u16 +0x44.
//   STrafficZone: pos +8, radius +0x20, height +0x24, type +0x28, scalar +0x2c, flags +0x30.
//   SAirTrafficSpline: control points vector +8/+0x10 (16 B: x y z w), authority u8 +0x29, altitude type +0x2c.
//   CAmbientSpawnUtil* at 0x142f187c0: +0x88/+0x90 water points (CAmbientSpawnPoint*: pos +0, flags u16 +0x26), +0xa8/+0xb0
//     water road edge ids (u16; FUN_140d6fb90), +0xc8/+0xd0 air points, +0x174 water point placement radius, +0x178 water point
//     count; active rule vectors land +0x20/+0x28, sea +0x2d0/+0x2d8, air +0x300/+0x308 (rule* each; the rule's vehicle list is
//     +0x2c0/+0x2c8, 16 B per entry: GetNumActiveAmbient*Vehicles 0x140d3bcc0 / 0x140d3bd30 / 0x140d3bdb0).
//   Vehicle positions: SRoadOccupant type 0 (`Cars`): road lists + pending; boats / planes: the dynamic traffic zones (flags & 4).
//   CVehicle::m_AIRoadOccupant +0x4de8, m_AIWorldOccupant (the dynamic zone) +0x4df0 (May PDB). The rule vehicle lists are only counted.
#include "features/ai_probe.h"

#include <Windows.h>

#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>

namespace jc3mod::features::ai_probe {
namespace {

constexpr uintptr_t kTrafficManager = 0x142f186e8;
constexpr uintptr_t kSpawnUtil = 0x142f187c0;
constexpr int kMaxList = 64;

template <typename T>
T Rd(uintptr_t a) {
    return *reinterpret_cast<const T*>(a);
}

struct Vec {
    uintptr_t begin, end;
};

Vec RdVec(uintptr_t a) { return {Rd<uintptr_t>(a), Rd<uintptr_t>(a + 8)}; }

// Number of elements of a std::vector at `a` with element size `sz`; -1 when its pointers are not plausible.
long long Count(uintptr_t a, uintptr_t sz) {
    const Vec v = RdVec(a);
    if (!v.begin) return v.end ? -1 : 0;
    if (v.end < v.begin || (v.end - v.begin) % sz != 0 || (v.end - v.begin) / sz > 1000000) return -1;
    return static_cast<long long>((v.end - v.begin) / sz);
}

struct Out {
    std::string s;
    void f(const char* fmt, ...) {
        char b[1024];
        va_list ap;
        va_start(ap, fmt);
        vsnprintf(b, sizeof b, fmt, ap);
        va_end(ap);
        s += b;
    }
};

bool Plausible(float x, float z) { return std::isfinite(x) && std::isfinite(z) && std::fabs(x) < 20000.f && std::fabs(z) < 20000.f; }

void Zones(uintptr_t mgr, Out& o) {
    o.f("\"zones\":[");
    long long n = 0;
    __try {
        n = Count(mgr + 0xf0, 8);
        const Vec v = RdVec(mgr + 0xf0);
        for (long long i = 0; i < n && i < kMaxList; ++i) {
            const uintptr_t z = Rd<uintptr_t>(v.begin + 8 * i);
            if (!z) continue;
            o.f("%s{\"pos\":[%.1f,%.1f,%.1f],\"radius\":%.1f,\"height\":%.1f,\"type\":%d,\"scalar\":%.2f,\"flags\":%d}", i ? "," : "",
                Rd<float>(z + 8), Rd<float>(z + 0xc), Rd<float>(z + 0x10), Rd<float>(z + 0x20), Rd<float>(z + 0x24), Rd<int>(z + 0x28),
                Rd<float>(z + 0x2c), static_cast<int>(Rd<uint8_t>(z + 0x30)));
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        o.f("{\"error\":\"unreadable\"}");
    }
    o.f("],\"zone_count\":%lld,", n);
}

void Occupant(uintptr_t p, Out& o, bool first) {
    o.f("%s{\"pos\":[%.1f,%.1f,%.1f],\"radius\":%.2f,\"type\":%d,\"faction\":%d,\"road\":%d,\"t\":%.3f,\"offset\":%.2f}", first ? "" : ",",
        Rd<float>(p + 0x10), Rd<float>(p + 0x14), Rd<float>(p + 0x18), Rd<float>(p + 8), Rd<int>(p + 0x34), Rd<int>(p + 0x38),
        static_cast<int>(Rd<uint16_t>(p + 0x44)), Rd<float>(p + 0x3c), Rd<float>(p + 0x40));
}

void Occupants(uintptr_t mgr, Out& o) {
    long long pending = 0, roads = 0, vehicles = 0, obstacles = 0;
    o.f("\"pending\":[");
    __try {
        pending = Count(mgr + 8, 8);
        const Vec v = RdVec(mgr + 8);
        for (long long i = 0; i < pending && i < kMaxList; ++i) {
            const uintptr_t p = Rd<uintptr_t>(v.begin + 8 * i);
            if (p) Occupant(p, o, i == 0);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        o.f("{\"error\":\"unreadable\"}");
    }
    o.f("],\"obstacles\":[");
    __try {
        roads = Count(mgr + 0x30, 0x30);
        const Vec rv = RdVec(mgr + 0x30);
        bool first = true;
        for (long long r = 0; r < roads; ++r) {
            const uintptr_t road = rv.begin + 0x30 * r;
            const long long n = Count(road + 8, 8);
            if (n <= 0) continue;
            const Vec ov = RdVec(road + 8);
            for (long long i = 0; i < n; ++i) {
                const uintptr_t p = Rd<uintptr_t>(ov.begin + 8 * i);
                if (!p) continue;
                const int type = Rd<int>(p + 0x34);
                if (type == 0) {
                    ++vehicles;
                } else if (type >= 10) {
                    ++obstacles;
                    if (obstacles <= kMaxList) {
                        o.f("%s{\"road_id\":%d,\"road_flags\":%d,\"occupant\":", first ? "" : ",", static_cast<int>(Rd<uint16_t>(road)),
                            static_cast<int>(Rd<uint8_t>(road + 6)));
                        Occupant(p, o, true);
                        o.f("}");
                        first = false;
                    }
                }
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        o.f("{\"error\":\"unreadable\"}");
    }
    o.f("],\"pending_count\":%lld,\"active_roads\":%lld,\"road_vehicles\":%lld,\"road_obstacles\":%lld,", pending, roads, vehicles,
        obstacles);
}

// Every vehicle (SRoadOccupant type 0) the traffic manager knows: on a road (its SRoadData list) or still pending. CVehicle keeps its
// SRoadOccupant* at +0x4de8 (m_AIRoadOccupant, May PDB) and the AI refreshes pos/vel every update (SRoadData::Update recomputes T
// from it), so `pos` is the car's live position. Characters are type 1 and not listed. Capped at 128.
void Cars(uintptr_t mgr, Out& o) {
    long long n_road = 0, n_pend = 0, shown = 0;
    o.f("\"cars\":[");
    __try {
        const long long roads = Count(mgr + 0x30, 0x30);
        const Vec rv = RdVec(mgr + 0x30);
        for (long long r = 0; r < roads; ++r) {
            const uintptr_t road = rv.begin + 0x30 * r;
            const long long n = Count(road + 8, 8);
            if (n <= 0) continue;
            const Vec ov = RdVec(road + 8);
            for (long long i = 0; i < n; ++i) {
                const uintptr_t p = Rd<uintptr_t>(ov.begin + 8 * i);
                if (!p || Rd<int>(p + 0x34) != 0) continue;
                ++n_road;
                if (shown++ < 128)
                    o.f("%s{\"pos\":[%.1f,%.1f,%.1f],\"vel\":[%.1f,%.1f,%.1f],\"road\":%d,\"t\":%.3f,\"faction\":%d,\"pending\":false}",
                        shown > 1 ? "," : "", Rd<float>(p + 0x10), Rd<float>(p + 0x14), Rd<float>(p + 0x18), Rd<float>(p + 0x28),
                        Rd<float>(p + 0x2c), Rd<float>(p + 0x30), static_cast<int>(Rd<uint16_t>(p + 0x44)), Rd<float>(p + 0x3c),
                        Rd<int>(p + 0x38));
            }
        }
        const long long np = Count(mgr + 8, 8);
        const Vec pv = RdVec(mgr + 8);
        for (long long i = 0; i < np; ++i) {
            const uintptr_t p = Rd<uintptr_t>(pv.begin + 8 * i);
            if (!p || Rd<int>(p + 0x34) != 0) continue;
            ++n_pend;
            if (shown++ < 128)
                o.f("%s{\"pos\":[%.1f,%.1f,%.1f],\"vel\":[%.1f,%.1f,%.1f],\"road\":%d,\"t\":%.3f,\"faction\":%d,\"pending\":true}",
                    shown > 1 ? "," : "", Rd<float>(p + 0x10), Rd<float>(p + 0x14), Rd<float>(p + 0x18), Rd<float>(p + 0x28),
                    Rd<float>(p + 0x2c), Rd<float>(p + 0x30), static_cast<int>(Rd<uint16_t>(p + 0x44)), Rd<float>(p + 0x3c),
                    Rd<int>(p + 0x38));
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        o.f("{\"error\":\"unreadable\"}");
    }
    o.f("],\"cars_on_roads\":%lld,\"cars_pending\":%lld,", n_road, n_pend);
}

void AirSplines(uintptr_t mgr, Out& o) {
    long long n = 0;
    o.f("\"air_splines\":[");
    __try {
        n = Count(mgr + 0x130, 16);
        const Vec v = RdVec(mgr + 0x130);
        for (long long i = 0; i < n && i < kMaxList; ++i) {
            const uintptr_t e = v.begin + 16 * i;
            const uintptr_t sp = Rd<uintptr_t>(e);
            if (!sp) continue;
            const long long pts = Count(sp + 8, 16);
            const uintptr_t p0 = Rd<uintptr_t>(sp + 8);
            o.f("%s{\"altitude\":%d,\"authority\":%d,\"points\":%lld,\"user\":%d,\"first\":[%.0f,%.0f,%.0f]}", i ? "," : "",
                Rd<int>(sp + 0x2c), static_cast<int>(Rd<uint8_t>(sp + 0x29)), pts, Rd<int>(e + 8),
                pts > 0 ? Rd<float>(p0) : 0.f, pts > 0 ? Rd<float>(p0 + 4) : 0.f, pts > 0 ? Rd<float>(p0 + 8) : 0.f);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        o.f("{\"error\":\"unreadable\"}");
    }
    o.f("],\"air_spline_count\":%lld", n);
}

// Ambient vehicles of one rule set (land / sea / air). The lists are the rules registered in CAmbientSpawnUtil (+0x20 / +0x2d0 /
// +0x300); per rule, retail +0x2c0 is CAmbientTrafficRule::m_SpawnList (PDB +0x2c8: std::vector<boost::weak_ptr<CGameObject>>, 16 B
// {px, pn}). `_count` = all entries, weak references included: an entry stays until the rule's own (timer-throttled) update drops
// it, also after the object was despawned. `_live` = entries whose control block still has a use count (sp_counted_base +8 > 0),
// i.e. objects that still exist. Positions come from `cars` (road vehicles) and the dynamic water / air zones (flags & 4) of `zones`.
void Vehicles(uintptr_t su, uintptr_t off, const char* name, Out& o) {
    long long total = 0, live = 0;
    __try {
        const Vec rules = RdVec(su + off);
        const long long nr = (rules.end - rules.begin) / 8;
        for (long long r = 0; r < nr && r < 64; ++r) {
            const uintptr_t rule = Rd<uintptr_t>(rules.begin + 8 * r);
            if (!rule) continue;
            const Vec lv = RdVec(rule + 0x2c0);
            const long long n = (lv.end - lv.begin) / 16;
            total += n;
            for (long long i = 0; i < n && i < 256; ++i) {
                const uintptr_t px = Rd<uintptr_t>(lv.begin + 16 * i), pn = Rd<uintptr_t>(lv.begin + 16 * i + 8);
                if (px && pn && Rd<int32_t>(pn + 8) > 0) ++live;
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        total = live = -1;
    }
    o.f("\"%s_vehicle_count\":%lld,\"%s_vehicle_live\":%lld,", name, total, name, live);
}

void Spawner(uintptr_t su, Out& o) {
    long long wp = 0, wr = 0, ap = 0;
    o.f("\"water_points\":[");
    __try {
        wp = Count(su + 0x88, 8);
        const Vec v = RdVec(su + 0x88);
        for (long long i = 0; i < wp && i < kMaxList; ++i) {
            const uintptr_t p = Rd<uintptr_t>(v.begin + 8 * i);
            if (!p) continue;
            o.f("%s{\"pos\":[%.1f,%.1f,%.1f],\"flags\":%d}", i ? "," : "", Rd<float>(p), Rd<float>(p + 4), Rd<float>(p + 8),
                static_cast<int>(Rd<uint16_t>(p + 0x26)));
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        o.f("{\"error\":\"unreadable\"}");
    }
    o.f("],\"water_road_ids\":[");
    __try {
        wr = Count(su + 0xa8, 2);
        const Vec v = RdVec(su + 0xa8);
        for (long long i = 0; i < wr && i < 256; ++i) o.f("%s%d", i ? "," : "", static_cast<int>(Rd<uint16_t>(v.begin + 2 * i)));
        ap = Count(su + 0xc8, 8);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        o.f("-1");
    }
    o.f("],\"water_point_count\":%lld,\"water_road_count\":%lld,\"air_point_count\":%lld,", wp, wr, ap);
    __try {
        o.f("\"water_placement_radius\":%.1f,\"water_point_target\":%d,", Rd<float>(su + 0x174), Rd<int>(su + 0x178));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    Vehicles(su, 0x20, "land", o);
    Vehicles(su, 0x2d0, "sea", o);
    Vehicles(su, 0x300, "air", o);
}

}  // namespace

namespace {
void Globals(uintptr_t* mgr, uintptr_t* su) {  // no object with a destructor here: __try needs that
    __try {
        *mgr = Rd<uintptr_t>(kTrafficManager);
        *su = Rd<uintptr_t>(kSpawnUtil);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}
}  // namespace

std::string Report() {
    Out o;
    o.f("\"ai\":{");
    uintptr_t mgr = 0, su = 0;
    Globals(&mgr, &su);
    o.f("\"manager\":%s,\"spawner\":%s", mgr ? "true" : "false", su ? "true" : "false");
    if (mgr) {
        o.f(",");
        Zones(mgr, o);
        Occupants(mgr, o);
        Cars(mgr, o);
        AirSplines(mgr, o);
    }
    if (su) {
        o.f(",");
        Spawner(su, o);
        o.s.pop_back();  // trailing comma of the last vehicle list
    }
    o.f("}");
    return o.s;
}

}  // namespace jc3mod::features::ai_probe
