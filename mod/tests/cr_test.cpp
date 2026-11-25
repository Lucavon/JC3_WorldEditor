// CR: offline checks of features/crater_math.h (no game). Run: build/mod/cr_test.exe
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>

#include "features/crater_math.h"

namespace crm = jc3mod::crater_math;

static int g_fail = 0, g_n = 0;
static void Check(bool ok, const char* what) {
    ++g_n;
    if (!ok) ++g_fail;
    std::printf("%s %s\n", ok ? "PASS" : "FAIL", what);
}

// node: 3 box bytes (hi nibble = squared step off the parent's min, lo nibble = off its max), then hi u8 / lo u16
static void Node(std::vector<uint8_t>& b, uint8_t x, uint8_t y, uint8_t z, bool internal, uint32_t value) {
    b.push_back(x), b.push_back(y), b.push_back(z);
    b.push_back(static_cast<uint8_t>((internal ? 0x80 : 0) | ((value >> 16) & 0x7f)));
    b.push_back(static_cast<uint8_t>(value & 0xff)), b.push_back(static_cast<uint8_t>((value >> 8) & 0xff));
}

// A 5-node tree over the patch-local box (0..512, 1000..1100, 0..512): root -> {left half -> {two leaves}, right half leaf}.
static std::vector<uint8_t> Tree() {
    std::vector<uint8_t> b(64, 0);
    const float lo[4] = {0, 1000, 0, 0}, hi[4] = {512, 1100, 512, 0};
    memcpy(b.data(), lo, 16), memcpy(b.data() + 16, hi, 16), memcpy(b.data() + 32, lo, 16), memcpy(b.data() + 48, hi, 16);
    Node(b, 0x00, 0x00, 0x00, true, 2);   // 0 root, right child at 0 + 2 * 2 = 4
    Node(b, 0x0a, 0x00, 0x00, true, 1);   // 1 left half (x hi off by 10^2/226), right child at 1 + 2 = 3
    Node(b, 0x00, 0x00, 0x0a, false, 7);  // 2 leaf
    Node(b, 0x00, 0x00, 0xa0, false, 8);  // 3 leaf
    Node(b, 0xa0, 0x00, 0x00, false, 9);  // 4 right half leaf
    return b;
}

int main() {
    Check(std::fabs(crm::DispValue(crm::DispQuant(-3.25f)) + 3.25f) < 0.002f, "displacement quantisation round trip (64 m half range)");
    Check(crm::DispQuant(1000.0f) == 65535 && crm::DispQuant(-1000.0f) == 0, "quantisation clamps");
    Check(std::fabs(crm::Bowl(0, 4, 1.5f) - 1.5f) < 1e-6f && crm::Bowl(4, 4, 1.5f) == 0 && crm::Bowl(2, 4, 1.5f) > 0, "bowl: full depth at the centre, 0 at the rim");
    Check(std::fabs(crm::SlideFor({0, 1, 0}, 1.0f) + 1.0f) < 1e-6f, "vertical direction: slide = -drop");
    Check(std::fabs(crm::SlideFor({0.5f, 0.5f, 0}, 1.0f) + 2.0f) < 1e-6f, "tilted direction: slide = -drop / n.y");

    std::vector<uint8_t> t = Tree();
    const std::vector<crm::Box> before = crm::LeafBoxes(t.data(), 5);
    Check(before.size() == 3, "synthetic tree: 3 leaves");
    std::vector<uint8_t> t0 = t;
    const crm::GrowResult g = crm::GrowUnder(t.data(), 5, 100, 100, 10, 3.0f);  // a crater in the left half, near z 100
    const std::vector<crm::Box> after = crm::LeafBoxes(t.data(), 5);
    Check(g.ok && g.leaves >= 1, "grow: the leaves under the crater are found");
    bool lowered = false;
    for (size_t i = 0; i < after.size(); ++i)
        if (after[i].lo[0] <= 100 && after[i].hi[0] >= 100 && after[i].lo[2] <= 100 && after[i].hi[2] >= 100)
            lowered = after[i].lo[1] <= before[i].lo[1] - 3.0f;
    Check(lowered, "the leaf containing the crater reaches 3 m (+ margin) lower");
    Check(memcmp(t.data() + 64 + 4 * 6, t0.data() + 64 + 4 * 6, 6) == 0, "the right half's leaf (untouched) keeps its bytes");
    Check(g.root_grew, "the root grew (the leaf was at the domain's floor)");
    float lo[3];
    memcpy(lo, t.data(), 12);
    Check(lo[1] == 992.0f, "root floor moved to the next 8 m step (1000 -> 992)");
    memcpy(lo, t.data() + 32, 12);
    Check(lo[1] == 992.0f, "and the shape's root copy too");
    bool inside = true;
    for (const auto& b : after) inside = inside && b.lo[1] >= 992.0f - 1e-3f && b.hi[1] <= 1100.0f + 1e-3f;
    Check(inside, "every leaf stays inside the root");
    // untouched children now decode against the grown root (larger boxes: conservative, as terrain_physics.refit); a second crater
    // under one of them lowers it again and the root steps another 8 m
    const crm::GrowResult g2 = crm::GrowUnder(t.data(), 5, 400, 400, 5, 0.5f);
    const std::vector<crm::Box> after2 = crm::LeafBoxes(t.data(), 5);
    memcpy(lo, t.data(), 12);
    bool inside2 = g2.ok && lo[1] == 984.0f;
    for (const auto& b : after2) inside2 = inside2 && b.lo[1] >= lo[1] - 1e-3f;
    Check(inside2, "a second crater elsewhere: root 984, every leaf inside it");
    std::vector<uint8_t> t3 = Tree();
    const crm::GrowResult g3 = crm::GrowUnder(t3.data(), 5, 100, 100, 10, 0.0f);
    Check(!g3.ok && memcmp(t3.data(), Tree().data(), t3.size()) == 0, "depth 0: nothing changes");
    float R, D;
    crm::Tuning tu;
    crm::FromExplosion(tu, 8.0f, &R, &D);
    Check(R > 3.5f && R < 3.7f && D > 1.0f && D < 1.1f, "an 8 m explosion -> a 3.6 m crater, 1.08 m deep (default tuning)");
    crm::FromExplosion(tu, 60.0f, &R, &D);
    Check(R == tu.max_radius && D == tu.max_depth, "a huge explosion is clamped to max_radius / max_depth");
    std::printf("%d checks, %d failed\n", g_n, g_fail);
    return g_fail ? 1 : 0;
}
