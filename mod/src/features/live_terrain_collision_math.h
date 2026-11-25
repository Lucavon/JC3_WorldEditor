#pragma once
// Pure pieces of LT-3 (live terrain collision, docs/research/LT_live_terrain.md §3, §7): the LTP1 array `collision_tree`, its plan
// against the tree the game holds, the root-growth test and the persistence classification. Game-independent; mod/tests/lt3_test.cpp.
//
// `collision_tree` = terrain_physics.tree_bytes: the tree domain min / max xyzw (hknpStaticCompoundShapeData +0x20, 32 B), the
// shape's root AABB copy (hknpStaticCompoundShape +0x80, 32 B), then the hkcdStaticTree nodes (Codec3Axis6, 6 B each: 3 box bytes,
// then hi u8 / lo u16: hi bit 7 = internal node with the right child at i + 2 * (lo | (hi & 0x7f) << 16), else a leaf with key
// lo | hi << 16). The edit path (terrain_physics.refit) grows box bytes only, never the structure bytes, and the root in 8 m steps.
#include <cmath>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

namespace jc3mod::live_terrain_collision_math {

constexpr size_t kTreeHeader = 64, kNodeSize = 6;
constexpr uint32_t kMaxNodes = 1u << 22;
constexpr const char* kTreeArray = "collision_tree";

// Checks a blob's shape: header + whole nodes, an odd node count (2 N - 1), finite boxes with min <= max.
inline bool ParseTree(const uint8_t* p, size_t n, uint32_t* nodes, std::string* why) {
    if (!p || n < kTreeHeader + kNodeSize || (n - kTreeHeader) % kNodeSize) return *why = "collision_tree: size " + std::to_string(n) + " is not 64 + 6 * nodes", false;
    const size_t k = (n - kTreeHeader) / kNodeSize;
    if (k > kMaxNodes || !(k & 1)) return *why = "collision_tree: " + std::to_string(k) + " nodes (must be odd, 2 N - 1)", false;
    float f[16];
    memcpy(f, p, sizeof f);
    for (int b = 0; b < 2; ++b)
        for (int a = 0; a < 3; ++a) {
            const float lo = f[8 * b + a], hi = f[8 * b + 4 + a];
            if (!std::isfinite(lo) || !std::isfinite(hi) || lo > hi || std::fabs(lo) > 1e6f || std::fabs(hi) > 1e6f)
                return *why = std::string("collision_tree: ") + (b ? "root AABB" : "domain") + " is not a finite box", false;
        }
    *nodes = static_cast<uint32_t>(k);
    return true;
}

inline void NodeFields(const uint8_t* nodes, uint32_t i, bool* internal, uint32_t* value) {
    const uint8_t* q = nodes + kNodeSize * static_cast<size_t>(i);
    const uint32_t hi = q[3], lo = static_cast<uint32_t>(q[4]) | static_cast<uint32_t>(q[5]) << 8;
    *internal = (hi & 0x80) != 0;
    *value = *internal ? lo | (hi & 0x7f) << 16 : lo | hi << 16;
}

// The tree is well formed: a depth-first walk from the root visits every node exactly once, children in range. leaves = leaf count.
inline bool WalkOk(const uint8_t* nodes, uint32_t count, uint32_t* leaves) {
    if (!count) return false;
    std::vector<uint8_t> seen(count, 0);
    std::vector<uint32_t> stack = {0};
    uint32_t visited = 0, nl = 0;
    while (!stack.empty()) {
        const uint32_t i = stack.back();
        stack.pop_back();
        if (i >= count || seen[i]) return false;
        seen[i] = 1;
        ++visited;
        bool in;
        uint32_t v;
        NodeFields(nodes, i, &in, &v);
        if (in) {
            const uint64_t right = static_cast<uint64_t>(i) + 2ull * v;
            if (v == 0 || right >= count || right <= i + 1ull) return false;
            stack.push_back(static_cast<uint32_t>(right));
            stack.push_back(i + 1);
        } else {
            ++nl;
        }
    }
    if (leaves) *leaves = nl;
    return visited == count;
}

struct Diff {
    uint32_t changed = 0, changed_leaves = 0;  // node records whose box bytes differ (= the refit), of them leaves
    bool structure_same = true;                // every hi / lo pair equal (child offsets, leaf keys)
};

inline Diff Compare(const uint8_t* live_nodes, const uint8_t* new_nodes, uint32_t count) {
    Diff d;
    for (uint32_t i = 0; i < count; ++i) {
        const uint8_t* a = live_nodes + kNodeSize * static_cast<size_t>(i);
        const uint8_t* b = new_nodes + kNodeSize * static_cast<size_t>(i);
        if (memcmp(a + 3, b + 3, 3)) d.structure_same = false;
        if (memcmp(a, b, 3)) {
            ++d.changed;
            if (!(b[3] & 0x80)) ++d.changed_leaves;
        }
    }
    return d;
}

// The box a body made from this tree covers: domain U root AABB (xyz min, xyz max).
inline void BoxOf(const uint8_t* blob, float out[6]) {
    float f[16];
    memcpy(f, blob, sizeof f);
    for (int a = 0; a < 3; ++a) {
        out[a] = f[a] < f[8 + a] ? f[a] : f[8 + a];
        out[3 + a] = f[4 + a] > f[12 + a] ? f[4 + a] : f[12 + a];
    }
}

// `now` reaches outside `body` (the box the body was created with): its broadphase AABB is too small, recreate it.
inline bool Grew(const float body[6], const float now[6], float eps = 1e-4f) {
    for (int a = 0; a < 3; ++a)
        if (now[a] < body[a] - eps || now[3 + a] > body[3 + a] + eps) return true;
    return false;
}

enum class Act { kApply, kUnchanged, kRefused };

struct Plan {
    Act act = Act::kRefused;
    bool base_match = false;  // the game held the payload's base (informational: the render apply already checked the patch)
    bool root_grew = false;
    Diff diff;
    std::string why;
};

// The tree in the payload against the one in the game. Written when it has the game's node count and structure: the refit changes
// box bytes only, so the payload's tree belongs to this mesh, and the render apply just made the CPU surface the payload's. The base
// CRC is reported, not required (a refused collision would otherwise never heal: the tree is only ever grown, never sent back).
// body = the box the patch body was created with (BoxOf of the tree it was made from).
inline Plan MakePlan(const uint8_t* live, size_t live_size, uint32_t live_crc, const uint8_t* tree, size_t size, uint32_t crc, bool has_base,
                     uint32_t base, const float body[6]) {
    Plan p;
    uint32_t n = 0, ln = 0, leaves = 0;
    if (!ParseTree(tree, size, &n, &p.why)) return p;
    if (!ParseTree(live, live_size, &ln, &p.why)) return p.why = "the game's tree: " + p.why, p;
    if (n != ln) return p.why = "collision_tree: " + std::to_string(n) + " nodes, the game's tree has " + std::to_string(ln) + " (other mesh)", p;
    if (!WalkOk(tree + kTreeHeader, n, &leaves)) return p.why = "collision_tree: malformed tree (a child index out of range or a node twice)", p;
    p.diff = Compare(live + kTreeHeader, tree + kTreeHeader, n);
    if (!p.diff.structure_same) return p.why = "collision_tree: structure bytes differ from the game's tree (other mesh)", p;
    p.base_match = has_base && live_crc == base;
    float now[6];
    BoxOf(tree, now);
    p.root_grew = Grew(body, now);
    p.act = live_crc == crc ? Act::kUnchanged : Act::kApply;
    return p;
}

// Persistence (the patch streamed in again): live == kept -> synced; == the file it was made on -> re-apply; else a new file.
enum class Stream { kSynced, kReapply, kFileChanged };
inline Stream Classify(uint32_t live, uint32_t file, uint32_t kept) {
    return live == kept ? Stream::kSynced : live == file ? Stream::kReapply : Stream::kFileChanged;
}

// The hkPackfileHeader fields the DLL reads to find the contents object (hkRootLevelContainer) of a packfile loaded in place:
// +0x14 numSections, +0x18 contentsSectionIndex, +0x1c contentsSectionOffset; section headers (0x40 each) from +0x40, +0x14
// absoluteDataStart. head = the first head_n bytes of a packfile of file_n bytes. Returns the contents' offset from the start, or -1.
inline long long ContentsOffset(const uint8_t* head, size_t head_n, uint64_t file_n) {
    if (head_n < 0x40) return -1;
    uint32_t ns, idx, off, start;
    memcpy(&ns, head + 0x14, 4), memcpy(&idx, head + 0x18, 4), memcpy(&off, head + 0x1c, 4);
    if (ns == 0 || ns > 8 || idx >= ns || 0x40ull + 0x40ull * (idx + 1) > head_n) return -1;
    memcpy(&start, head + 0x40 + 0x40 * static_cast<size_t>(idx) + 0x14, 4);
    const uint64_t at = static_cast<uint64_t>(start) + off;
    return at + 0x10 <= file_n ? static_cast<long long>(at) : -1;
}

}  // namespace jc3mod::live_terrain_collision_math
