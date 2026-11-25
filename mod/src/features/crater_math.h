#pragma once
// CR (docs/research/CR_craters.md): the pure pieces of temporary craters, game-independent (mod/tests/cr_test.cpp).
//
// A crater lowers the LOD 9 terrain of the patches it reaches, in memory only (never kept, never written to a file):
//  - the displacement texels inside the bowl slide along their own displacement direction (the build's rule, terrain_gen_vanilla
//    _edit_core: t = res / n.y; vanilla directions are 3-D), quantised like the file (u16, half range 64 m at LOD 9);
//  - the triangle W slabs (TerrainPrimitive MinW / DetailMinW) widen by the depth;
//  - the collision tree (hkcdStaticTree, Codec3Axis6) grows the leaves under the bowl down by the depth: the C++ form of
//    terrain_physics.refit (vanilla trees have no slack below the surface: tools/re measurement, CR_craters.md §3).
// Mesh layouts (tools/re/terrain_gen_vanilla.Mesh): Vertices 8 B {u32 positions index, u16 u, u16 v}; Vertices2 12 B {u32 X | Y << 16,
// u32 Z | w << 16, s8 dir x, y, z, pad}; X / Z patch-local = raw * 1024 / 65536 - 128, Y world = raw * 4352 / 65535 - 128.
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <vector>

namespace jc3mod::crater_math {

constexpr float kDispRange9 = 64.0f;  // LOD 9 displacement half range (m)

struct V3 {
    float x = 0, y = 0, z = 0;
};

inline V3 PositionOf(const uint8_t* p12) {
    uint32_t w0, w1;
    memcpy(&w0, p12, 4), memcpy(&w1, p12 + 4, 4);
    return {static_cast<float>(w0 & 0xffff) * 1024.0f / 65536.0f - 128.0f, static_cast<float>(w0 >> 16) * 4352.0f / 65535.0f - 128.0f,
            static_cast<float>(w1 & 0xffff) * 1024.0f / 65536.0f - 128.0f};
}

inline V3 DirectionOf(const uint8_t* p12) {
    const int8_t* d = reinterpret_cast<const int8_t*>(p12 + 8);
    return {d[0] / 127.0f, d[1] / 127.0f, d[2] / 127.0f};
}

inline float DispValue(uint16_t q) { return (static_cast<float>(q) * 2.0f / 65535.0f - 1.0f) * kDispRange9; }

inline uint16_t DispQuant(float d) {
    const float q = std::round((d / kDispRange9 + 1.0f) * 65535.0f / 2.0f);
    return static_cast<uint16_t>(std::clamp(q, 0.0f, 65535.0f));
}

// The bowl: depth at horizontal distance r from the centre, smooth to zero at the rim (R).
inline float Bowl(float r, float R, float D) {
    if (r >= R || R <= 0) return 0.0f;
    const float u = 1.0f - (r / R) * (r / R);
    return D * u * u;
}

// How far a texel slides along its direction n to land `drop` metres lower (planar: n.y t = -drop; near-tangent directions fall back to
// the projection, as the build does).
inline float SlideFor(const V3& n, float drop) {
    const float nn = n.x * n.x + n.y * n.y + n.z * n.z;
    if (nn < 1e-6f) return 0.0f;
    if (std::fabs(n.y) > 0.2f * std::sqrt(nn)) return -drop / n.y;
    return -drop * n.y / nn;
}

// --- the collision tree (hkcdStaticTree, Codec3Axis6) ---------------------------------------------------------------------------
// Blob = live_terrain_collision_math.h's `collision_tree`: domain min xyzw / max xyzw (32 B), the shape's root AABB copy (32 B), nodes
// (6 B: x, y, z box bytes, hi u8, lo u16; hi bit 7 = internal with the right child at i + 2 * (lo | (hi & 0x7f) << 16)).
struct Box {
    float lo[3], hi[3];
};

inline Box DecodeChild(const Box& parent, const uint8_t xyz[3]) {
    Box b;
    for (int a = 0; a < 3; ++a) {
        const float ext = parent.hi[a] - parent.lo[a];
        b.lo[a] = parent.lo[a] + static_cast<float>((xyz[a] >> 4) * (xyz[a] >> 4)) / 226.0f * ext;
        b.hi[a] = parent.hi[a] - static_cast<float>((xyz[a] & 15) * (xyz[a] & 15)) / 226.0f * ext;
    }
    return b;
}

inline int NibbleLo(float pmin, float ext, float target) {
    int n = 15;
    while (n && pmin + static_cast<float>(n * n) / 226.0f * ext > target) --n;
    return n;
}

inline int NibbleHi(float pmax, float ext, float target) {
    int n = 15;
    while (n && pmax - static_cast<float>(n * n) / 226.0f * ext < target) --n;
    return n;
}

struct GrowResult {
    int leaves = 0;        // leaves grown
    int changed = 0;       // node records rewritten
    bool root_grew = false;
    bool ok = false;
};

// Grows, in `blob` (domain + root copy + `count` nodes), every leaf whose box reaches the vertical cylinder (cx, cz, r) (tree-local:
// patch-local X / Z, world Y) down by `depth` + `margin`, then re-encodes conservatively like terrain_physics.refit: untouched subtrees
// keep their bytes, a root side that must grow moves to the next multiple of `root_step` m (body recreate is the caller's).
inline GrowResult GrowUnder(uint8_t* blob, uint32_t count, float cx, float cz, float r, float depth, float margin = 0.25f,
                            float root_step = 8.0f) {
    GrowResult res;
    if (!count || depth <= 0) return res;
    uint8_t* nodes = blob + 64;
    Box root;
    memcpy(root.lo, blob, 12), memcpy(root.hi, blob + 16, 12);
    std::vector<Box> box(count), need(count);
    std::vector<uint8_t> internal(count, 0);
    std::vector<uint32_t> right(count, 0);
    // decode (iterative DFS from the root)
    struct Item {
        uint32_t i;
        Box parent;
    };
    std::vector<Item> st;
    st.push_back({0, root});
    uint32_t seen = 0;
    while (!st.empty()) {
        Item it = st.back();
        st.pop_back();
        if (it.i >= count || ++seen > count) return res;
        const uint8_t* nd = nodes + 6 * static_cast<size_t>(it.i);
        box[it.i] = DecodeChild(it.parent, nd);
        uint16_t lo;
        memcpy(&lo, nd + 4, 2);
        const uint8_t hi = nd[3];
        if (hi & 0x80) {
            internal[it.i] = 1;
            right[it.i] = it.i + 2 * (lo | static_cast<uint32_t>(hi & 0x7f) << 16);
            st.push_back({right[it.i], box[it.i]});
            st.push_back({it.i + 1, box[it.i]});
        }
    }
    if (seen != count) return res;
    // bottom-up targets (children follow their parent in index order, so a reverse sweep sees children first)
    for (uint32_t k = count; k-- > 0;) {
        Box t = box[k];
        if (!internal[k]) {
            const float dx = std::max({t.lo[0] - cx, 0.0f, cx - t.hi[0]}), dz = std::max({t.lo[2] - cz, 0.0f, cz - t.hi[2]});
            if (dx * dx + dz * dz <= r * r) {
                t.lo[1] -= depth + margin;
                ++res.leaves;
            }
        } else {
            const Box& a = need[k + 1];
            const Box& b = need[right[k]];
            for (int x = 0; x < 3; ++x) {
                const float lo = std::min(a.lo[x], b.lo[x]), hi = std::max(a.hi[x], b.hi[x]);
                if (lo < t.lo[x] - 1e-3f) t.lo[x] = lo;
                if (hi > t.hi[x] + 1e-3f) t.hi[x] = hi;
            }
        }
        need[k] = t;
    }
    // root
    const Box& tr = need[0];
    for (int a = 0; a < 3; ++a) {
        if (tr.lo[a] < root.lo[a]) root.lo[a] = std::floor((tr.lo[a] - 1e-3f) / root_step) * root_step, res.root_grew = true;
        if (tr.hi[a] > root.hi[a]) root.hi[a] = std::ceil((tr.hi[a] + 1e-3f) / root_step) * root_step, res.root_grew = true;
    }
    if (res.root_grew) {
        memcpy(blob, root.lo, 12), memcpy(blob + 16, root.hi, 12);
        memcpy(blob + 32, root.lo, 12), memcpy(blob + 48, root.hi, 12);
    }
    // top-down re-encode against the parents' decoded boxes
    st.clear();
    st.push_back({0, root});
    while (!st.empty()) {
        Item it = st.back();
        st.pop_back();
        uint8_t* nd = nodes + 6 * static_cast<size_t>(it.i);
        const Box& t = need[it.i];
        const Box b0 = DecodeChild(it.parent, nd);
        bool covers = true;
        for (int a = 0; a < 3; ++a) covers = covers && b0.lo[a] <= t.lo[a] + 1e-3f && b0.hi[a] >= t.hi[a] - 1e-3f;
        if (!covers) {
            uint8_t xyz[3];
            for (int a = 0; a < 3; ++a) {
                const float ext = it.parent.hi[a] - it.parent.lo[a];
                xyz[a] = static_cast<uint8_t>(NibbleLo(it.parent.lo[a], ext, t.lo[a]) << 4 | NibbleHi(it.parent.hi[a], ext, t.hi[a]));
            }
            if (memcmp(nd, xyz, 3)) memcpy(nd, xyz, 3), ++res.changed;
        }
        const Box dec = DecodeChild(it.parent, nd);
        if (internal[it.i]) {
            st.push_back({right[it.i], dec});
            st.push_back({it.i + 1, dec});
        }
    }
    res.ok = true;
    return res;
}

// Every leaf box of the blob (tests: the grown leaves must cover the lowered surface).
inline std::vector<Box> LeafBoxes(const uint8_t* blob, uint32_t count) {
    std::vector<Box> out;
    Box root;
    memcpy(root.lo, blob, 12), memcpy(root.hi, blob + 16, 12);
    struct Item {
        uint32_t i;
        Box parent;
    };
    std::vector<Item> st{{0, root}};
    while (!st.empty() && out.size() <= count) {
        Item it = st.back();
        st.pop_back();
        if (it.i >= count) break;
        const uint8_t* nd = blob + 64 + 6 * static_cast<size_t>(it.i);
        const Box b = DecodeChild(it.parent, nd);
        uint16_t lo;
        memcpy(&lo, nd + 4, 2);
        if (nd[3] & 0x80) {
            st.push_back({it.i + 2 * (lo | static_cast<uint32_t>(nd[3] & 0x7f) << 16), b});
            st.push_back({it.i + 1, b});
        } else {
            out.push_back(b);
        }
    }
    return out;
}

// --- ini / tuning --------------------------------------------------------------------------------------------------------------
struct Tuning {
    float radius_scale = 0.45f;  // crater radius = explosion radius x this, clamped
    float min_radius = 1.5f, max_radius = 6.0f;
    float depth_ratio = 0.3f;    // depth = crater radius x this, clamped
    float max_depth = 1.8f;
    float life_s = 90.0f;        // a crater goes back to the file's ground after this (0 = until the patch streams out)
    int max_craters = 48;        // the oldest goes back first
    float ground_tolerance = 2.0f;  // an explosion counts when it is within max(this, radius / 2) of the ground under it
};

inline void FromExplosion(const Tuning& t, float explosion_radius, float* R, float* D) {
    *R = std::clamp(explosion_radius * t.radius_scale, t.min_radius, t.max_radius);
    *D = std::min(*R * t.depth_ratio, t.max_depth);
}

}  // namespace jc3mod::crater_math
