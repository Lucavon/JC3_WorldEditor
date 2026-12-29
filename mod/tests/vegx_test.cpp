// F3 (build/reports/rl-r2a-dll.md §9): `world vegx 4 [X0 Z0 X1 Z1 ...]`, the grammar and the flag-list filter of
// features/vegx_scope_math.h (world_reload.cpp VegX). Pure; no game.
#include <cstdio>
#include <string>
#include <vector>

#include "features/vegx_scope_math.h"

namespace {

namespace vs = jc3mod::vegx_scope_math;
int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s %s\n", ok ? "ok  " : "FAIL", what);
    if (!ok) ++g_failed;
}

// The engine's SPatchPosition: {const SPatchMap*, x, z}, 16 bytes.
struct Map {
    int lod;
};
struct Pos {
    const Map* map;
    int x, z;
};
static_assert(sizeof(Pos) == 16, "SPatchPosition is 16 bytes");

void TestGrammar() {
    vs::Args a;
    std::string err;
    Check(vs::Parse("4", &a, &err) && a.mode == 4 && a.rects.empty(), "vegx 4: whole landscape (no rect), as before");
    Check(vs::Parse("2", &a, &err) && a.mode == 2 && a.rects.empty(), "vegx 2: the other modes parse as before");
    Check(vs::Parse("4 10 20 30 40", &a, &err) && a.rects.size() == 1 && a.rects[0].x0 == 10 && a.rects[0].z0 == 20 && a.rects[0].x1 == 30 &&
              a.rects[0].z1 == 40, "vegx 4 X0 Z0 X1 Z1: one rect");
    Check(vs::Parse("4 30 40 10 20 -5.5 1e3 -7 2000", &a, &err) && a.rects.size() == 2 && a.rects[0].x0 == 10 && a.rects[0].z1 == 40 &&
              a.rects[1].x0 == -7 && a.rects[1].x1 == -5.5 && a.rects[1].z0 == 1000 && a.rects[1].z1 == 2000,
          "vegx 4: corners in any order are sorted; two rects; decimals and exponents");
    Check(!vs::Parse("4 1 2 3", &a, &err) && err.find("4 numbers") != std::string::npos, "vegx 4 with 3 numbers: refused");
    Check(!vs::Parse("2 0 0 1 1", &a, &err) && err.find("mode 4") != std::string::npos, "rects with mode 2: refused (it rebuilds everything)");
    Check(!vs::Parse("4 0 0 x 1", &a, &err), "a bad number: refused");
    Check(!vs::Parse("", &a, &err) && !vs::Parse("9", &a, &err) && !vs::Parse("0", &a, &err), "no / unknown mode: refused");
    Check(!vs::Parse("4 nan 0 1 1", &a, &err) && !vs::Parse("4 inf 0 1 1", &a, &err), "nan / inf: refused");
    std::string many = "4";
    for (size_t i = 0; i <= vs::kMaxRects; ++i) many += " 0 0 1 1";
    Check(!vs::Parse(many, &a, &err), "more than kMaxRects rects: refused");
    // what changed along a long road: every rect arrives, in as many commands as it takes
    std::vector<std::array<double, 4>> boxes;
    for (int i = 0; i < 600; ++i) boxes.push_back({-6656.0 + i, 6144.0, -6600.5 + i, 6200.0});
    const auto cmds = vs::Commands(boxes);
    size_t n = 0;
    bool same = true;
    for (const std::string& c : cmds) {
        same &= c.rfind("vegx ", 0) == 0 && vs::Parse(c.substr(5), &a, &err);
        for (const vs::Rect& r : a.rects) same &= r.x0 == boxes[n][0] && r.z0 == boxes[n][1] && r.x1 == boxes[n][2] && r.z1 == boxes[n][3], ++n;
    }
    Check(cmds.size() == 3 && n == 600 && same, "Commands: 600 rects in 3 commands, each as given");
    Check(vs::Commands({}).empty(), "Commands: no rect, no command (a bare vegx 4 is the whole landscape)");
}

void TestKeep() {
    // isla_nicla's incident, vanilla origin -16384: LOD 9 cell 33_53 = x 512..1024, z 10752..11264; the edit point (777.8, 11041.4)
    const double ox = -16384, oz = -16384;
    const Map l9{9}, l7{7}, l5{5}, unknown{-1};
    std::vector<vs::Rect> rs = {{770, 11030, 790, 11050}};
    Check(vs::Meets(rs, 33, 53, 9, ox, oz), "LOD 9 33_53 meets the edit rect");
    Check(!vs::Meets(rs, 33, 52, 9, ox, oz) && !vs::Meets(rs, 32, 53, 9, ox, oz) && !vs::Meets(rs, 34, 53, 9, ox, oz),
          "its LOD 9 neighbours do not");
    // LOD 7 (128 m): x 768..896 = 134, z 11008..11136 = 214 holds the whole rect
    Check(vs::Meets(rs, 134, 214, 7, ox, oz) && !vs::Meets(rs, 134, 213, 7, ox, oz) && !vs::Meets(rs, 133, 214, 7, ox, oz) &&
              !vs::Meets(rs, 134, 215, 7, ox, oz), "LOD 7: only 134_214");
    // a rect on a patch edge: half-open like PatchMeetsBox (the rect's max on the next patch's min meets it, live_veg's rule)
    std::vector<vs::Rect> edge = {{1000, 11000, 1024, 11010}};
    Check(vs::Meets(edge, 33, 53, 9, ox, oz) && vs::Meets(edge, 34, 53, 9, ox, oz), "a rect ending on a patch edge meets both sides");

    // the filter: entries already in the list before the call stay; of the new ones, only those meeting a rect
    std::vector<Pos> list = {{&l9, 1, 1}, {&l9, 33, 53}, {&l9, 33, 52}, {&l7, 134, 214}, {&l7, 0, 0}, {&unknown, 5, 5}, {&l5, 536, 857}, {&l9, 34, 53}};
    // LOD 5 (32 m): x 768..800 = 536, z 11040..11072 = 857: meets
    const size_t before = 1;
    Pos* end = vs::KeepMeeting(list.data() + before, list.data() + list.size(), rs, ox, oz, [](const Map* m) { return m->lod; });
    const size_t n = static_cast<size_t>(end - list.data());
    Check(n == 5 && list[0].x == 1 && list[1].x == 33 && list[1].z == 53 && list[2].x == 134 && list[3].map == &unknown && list[4].x == 536,
          "KeepMeeting: the old entry stays; 33_53, 134_214, the LOD 5 cell and the unknown-LOD entry kept in order; the rest dropped");
    std::vector<Pos> none = {{&l9, 0, 0}};
    Check(vs::KeepMeeting(none.data(), none.data() + 1, rs, ox, oz, [](const Map* m) { return m->lod; }) == none.data(),
          "nothing meets: the list's new part is empty");
    // trees come from the patch files, not from the ground: a vegx with rects leaves their maps alone
    std::vector<Pos> trees = {{&l7, 134, 214}, {&l5, 536, 857}};
    Pos* te = vs::KeepMeeting(trees.data(), trees.data() + 2, rs, ox, oz, [&](const Map* m) { return m == &l7 ? vs::kNotSampled : m->lod; });
    Check(te == trees.data() + 1 && trees[0].map == &l5, "KeepMeeting: a map of stored plants is dropped though it meets, the sampled one stays");
    // a 65 km world (origin -32768): the same cell index means another place
    Check(!vs::Meets(rs, 33, 53, 9, -32768, -32768) && vs::Meets(rs, 65, 85, 9, -32768, -32768), "the origin decides the place (Europe)");
}

}  // namespace

int main() {
    TestGrammar();
    TestKeep();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "all passed", g_failed);
    return g_failed ? 1 : 0;
}
