#pragma once
// Z1 (build/reports/rl-r2a-dll.md §2): the road mesh manager's terrain caches at a road's two ends, and when the DLL resets one.
// Retail facts (final PDB; retail code in Ghidra: build/rl01/r2a/r2a_a.c, r2a_b.c, build/rl/generate_road.c):
//  - CRoadMeshManager +0xf0 / +0x120: boost::unordered_map<SObjectID, SRayCastCacheNode>, start / end, keyed by CRoad::m_ID (+0x74, the
//    object id). SRayCastCacheNode (0xf0) = array<CDynamicSampleInterpolator, 6>: one per cross vertex (CRoad::m_Tessellation +0x30).
//  - CDynamicSampleInterpolator (0x28): m_Samples vector<float> +0, m_CurrentResolution +0x20, m_NextInsertIndex +0x24. Its ctor
//    (0x140540090): one sample 0, resolution 2.0, next 0. AddSamplePoint (0x140551db0) refines IN PLACE: at next == 1 it doubles the grid
//    (create_interpolated_gaps: the old samples stay, new ones go between them), writes samples[next], next += 2, and at the end of a
//    pass halves the resolution and sets next = 1. IsCacheComplete (0x1405202f0): resolution <= what the segment needs.
//  - UpdateTerrainHeightCacheQueue (0x140566920, game thread, CRoadMeshManager::Update): the first segment (control points 1-2) / the last
//    (n-3 .. n-2) of a road, per cross vertex, while resolution > 1 / segment length: a GetVolumetricTerrainInfo ray at the sample's point,
//    sample = terrain height - curve height (4 rays a frame); a complete node puts its road back on m_RoadsToGenerate. GatherRoadsToGenerate's
//    lambda13 (0x1405441f0) schedules both ends of every road it regenerates.
//  - GenerateRoad (0x140567360): the first and last segment's vertices take the cached height (sample + curve height) over 90 % of the
//    segment (blend t 0.9 .. 1.0 at the inner end); the rest of the road lies on its curve (+0.025 m).
//  - Nothing resets or erases a node: only CRoadMeshManager::Clear (0x140565c30) from the two ReleaseSystem's. The engine assumes that an
//    object id keeps its road (vanilla files never change while the game runs).
// A live re-curve (`rl set`) or a location reload that installs a new file (a settle) keeps the id and moves an end: its segment is then
// draped on heights sampled along the OLD end; when the new segment is longer, the refinement puts new samples between the old ones and
// the drape alternates between the two paths: the zigzag strip of Z1. The DLL keeps per id what each end was sampled along (EndPrint)
// and puts a node whose end changed back to the ctor's state; the engine samples it again along the new end and regenerates the road,
// as it does for a road it meets for the first time.
// The same samples go stale when the ground under an end that did NOT move changes: a road set live on sculpted rock is sampled on the rock as it is, up to
// 1.5 m over or under the curve; a moment later the finished patch with the road's planed bed takes the rock's place, and the asphalt keeps its old bumps.
// EndGround watches the ground under the ends of the roads edited live and has such a node sampled again as well.
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>

#include "features/live_terrain_math.h"

namespace jc3mod::live_roads_cache_math {

constexpr int kInterpolators = 6;
constexpr size_t kInterpBytes = 0x28, kInterpResolution = 0x20, kInterpNext = 0x24;
constexpr float kFreshResolution = 2.0f;  // the ctor's m_CurrentResolution (0x40000000)
constexpr int32_t kFreshNext = 0;         // the ctor's m_NextInsertIndex
constexpr float kFreshSample = 0.0f;      // the ctor's one sample

constexpr uint32_t kEndPoints = 4;  // the control points a cardinal segment depends on
constexpr uint32_t kEndArray = 3;   // per-point array entries at an end (n - 2 entries: the segment's two points and one more)

// What one end's samples depend on, as the CRoad holds it.
struct RoadView {
    const float* points = nullptr;  // m_Curve (+0x8): n x (x, y, z, a), the world curve
    uint32_t n = 0;
    float radius = 0;               // m_Radius (+0x0)
    int32_t tess = 0;               // m_Tessellation (+0x30): the cross vertices
    const float* banking = nullptr; // m_ControlPointBanking (+0xa0): n - 2 or 0 entries
    uint32_t banking_n = 0;
    const float* width = nullptr;   // m_ControlPointWidth (+0x1c0): n - 2 or 0 entries
    uint32_t width_n = 0;
};

// A CRC-32 of what an end's samples were taken along: its four control points, radius, cross vertices, banking and width there.
// end = false: the first segment, true: the last. Only meaningful for n >= 4 (Prints::valid).
inline uint32_t EndPrint(const RoadView& r, bool end) {
    namespace lm = jc3mod::live_terrain_math;
    const uint32_t p0 = end ? r.n - kEndPoints : 0;
    uint32_t c = lm::Crc32(0, r.points + static_cast<size_t>(p0) * 4, kEndPoints * 4 * sizeof(float));
    c = lm::Crc32(c, &r.radius, sizeof r.radius);
    c = lm::Crc32(c, &r.tess, sizeof r.tess);
    for (int a = 0; a < 2; ++a) {
        const float* v = a ? r.width : r.banking;
        const uint32_t vn = v ? (a ? r.width_n : r.banking_n) : 0;
        const uint32_t k = vn < kEndArray ? vn : kEndArray;  // (an empty array = the engine's default: the same for both ends)
        const uint8_t has = k ? 1 : 0;
        c = lm::Crc32(c, &has, 1);
        if (k) c = lm::Crc32(c, v + (end ? vn - k : 0), k * sizeof(float));
    }
    return c;
}

struct Prints {
    bool valid = false;  // n >= 4: the road has segments (the engine samples nothing otherwise)
    uint32_t start = 0, end = 0;
};

inline Prints PrintsOf(const RoadView& r) {
    Prints p;
    if (!r.points || r.n < kEndPoints) return p;
    p.valid = true;
    p.start = EndPrint(r, false);
    p.end = EndPrint(r, true);
    return p;
}

constexpr int kStart = 1, kEnd = 2;

// The ends whose cache node must go back to the ctor's state when a road last seen with `old` (nullptr: never seen) is now `now`.
// First sight: none (the DLL is installed before the world loads, so it sees every road before the engine samples its ends).
inline int ChangedEnds(const Prints* old, const Prints& now) {
    if (!old || !old->valid || !now.valid) return 0;
    return (old->start != now.start ? kStart : 0) | (old->end != now.end ? kEnd : 0);
}

// --- the ground under an end ---
constexpr int kAlong = 5, kAcross = 3, kGroundRays = kAlong * kAcross;
constexpr float kRayUp = 1.5f, kRayLength = 3.0f;  // the engine's own ray per sample: from this far over the curve, this far down (0x14238893c, 0x1422fe1d4)
constexpr float kGroundEps = 0.02f;                // m: ground that moved less does not show

// Where the rays under one end start: along its segment, on the middle and at both edges. Only for PrintsOf(r).valid.
inline void GroundPoints(const RoadView& r, bool end, float out[kGroundRays][3]) {
    const float* a = r.points + static_cast<size_t>(end ? r.n - 3 : 1) * 4;
    const float* b = a + 4;
    const float dx = b[0] - a[0], dz = b[2] - a[2], len = std::sqrt(dx * dx + dz * dz), k = len > 0 ? r.radius / len : 0;
    for (int i = 0; i < kAlong; ++i)
        for (int j = 0; j < kAcross; ++j) {
            const float t = static_cast<float>(i) / (kAlong - 1), side = static_cast<float>(j - kAcross / 2) * k;
            float* o = out[i * kAcross + j];
            o[0] = a[0] + dx * t - dz * side, o[1] = a[1] + (b[1] - a[1]) * t + kRayUp, o[2] = a[2] + dz * t + dx * side;
        }
}

struct EndGround {
    uint32_t bodies = 0;  // the collision under the end when last seen (live_terrain::CollisionPrint; 0: not loaded)
    bool fresh = false;   // it changed; the rays wait for the physics step that takes the new bodies in
    bool has = false;
    float y[kGroundRays] = {};  // the heights found last, NaN = no ground within the ray

    // Once per physics step: is the ground to be looked at now?
    bool Look(uint32_t now) {
        if (now != bodies) {
            bodies = now, fresh = now != 0;
            return false;
        }
        const bool look = fresh;
        fresh = false;
        return look;
    }
    // The heights there now; true = other ones than the end's samples were taken on.
    bool Take(const float now[kGroundRays]) {
        bool moved = false;
        for (int i = 0; i < kGroundRays; ++i) {
            const bool was = y[i] == y[i], is = now[i] == now[i];
            moved |= was != is || (was && std::fabs(y[i] - now[i]) > kGroundEps);
        }
        moved = moved && has;
        has = true;
        memcpy(y, now, sizeof y);
        return moved;
    }
};

}  // namespace jc3mod::live_roads_cache_math
