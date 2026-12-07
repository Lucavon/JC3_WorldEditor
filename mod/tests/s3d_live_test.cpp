// Offline checks of sculpt3d_live's pure pieces (features/sculpt3d_live_math.h). Run: ctest --test-dir build/mod -R s3d_live_test
#include <cmath>
#include <cstdio>
#include <cstdlib>

#include "features/sculpt3d_live_math.h"

namespace sm = jc3mod::sculpt3d_live_math;

static int g_fail = 0;
#define CHECK(c)                                                         \
    do {                                                                 \
        if (!(c)) {                                                      \
            std::printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c);     \
            ++g_fail;                                                    \
        }                                                                \
    } while (0)

static void TestS3mRoundTrip() {
    sm::MeshRec a;
    a.lod = 9, a.px = 27, a.pz = 47;
    a.pos = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11};
    a.nrm = {0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0};
    a.quads = {0, 1, 2, 3};
    a.tris = {0, 1, 2};
    sm::MeshRec b;
    b.lod = 10, b.px = 13, b.pz = 23;
    b.pos = {1, 2, 3, 4, 5, 6, 7, 8, 9};
    b.mat = {5, 6, 7};
    b.tris = {2, 1, 0};
    const auto bytes = sm::WriteS3m({a, b});
    std::vector<sm::MeshRec> out;
    std::string err;
    CHECK(sm::ParseS3m(bytes.data(), bytes.size(), &out, &err));
    CHECK(out.size() == 2);
    CHECK(out[0].lod == 9 && out[0].px == 27 && out[0].pz == 47);
    CHECK(out[0].pos == a.pos && out[0].nrm == a.nrm && out[0].quads == a.quads && out[0].tris == a.tris && out[0].mat.empty());
    CHECK(out[1].mat == b.mat && out[1].nrm.empty() && out[1].quads.empty() && out[1].tris == b.tris);
    // truncation, trailing bytes, bad index
    std::vector<sm::MeshRec> o2;
    CHECK(!sm::ParseS3m(bytes.data(), bytes.size() - 1, &o2, &err));
    auto more = bytes;
    more.push_back(0);
    o2.clear();
    CHECK(!sm::ParseS3m(more.data(), more.size(), &o2, &err));
    sm::MeshRec bad = b;
    bad.tris = {0, 1, 9};
    const auto bb = sm::WriteS3m({bad});
    o2.clear();
    CHECK(!sm::ParseS3m(bb.data(), bb.size(), &o2, &err));
}

static void TestConstructArgs() {
    const auto c = sm::MakeConstructArgs(0x1000, 0x2000, 3, 0x10000, 0x5000, 0x20000, 0x70, 0x6000, 0x30000, 0x40, 0x7000);
    CHECK(c.a[0] == 0x1000 && c.a[1] == 0x2000 && c.a[2] == 3);
    CHECK(c.a[3] == 0x10000 + 3 * 0x30);       // header = headers + handle * 0x30
    CHECK(c.a[4] == 0x5000);                   // map
    CHECK(c.a[5] == 0x20000 + 3 * 0x70);       // constants of the slot
    CHECK(c.a[6] == 0x6000);                   // type context
    CHECK(c.a[7] == 0x30000 + 3 * 0x40);       // static
    CHECK(c.a[8] == 0x7000);
    // Destruct / Construct offsets: the 8 constant buffers of the render map's constants (0x28 .. 0x60, every 8 bytes)
    for (int i = 0; i < 8; ++i) CHECK(sm::kConstCbs[i] == 0x28 + 8u * static_cast<unsigned>(i));
}

static void TestOrigin() {
    // vanilla grid: origin -16384, scale 1 -> patch 32 at LOD 9 = -16384 + 32 * 512 = 0
    const float p[4] = {-16384.0f, -16384.0f, 1.0f, 1.0f};
    float ox = 0, oz = 0;
    sm::PatchOrigin(p, 32, 33, 9, &ox, &oz);
    CHECK(ox == 0.0f && oz == 512.0f);
    sm::PatchOrigin(p, 16, 0, 10, &ox, &oz);
    CHECK(ox == 0.0f && oz == -16384.0f);
}

static void TestBodiesAndRetire() {
    const uint32_t old_ids[5] = {10, 11, 50, 51, 52};  // 2 terrain bodies, 3 road bodies
    const auto ids = sm::MergeBodies({100}, old_ids, 5, 2);
    CHECK(ids.size() == 4 && ids[0] == 100 && ids[1] == 50 && ids[3] == 52);
    const auto none = sm::MergeBodies({7, 8}, old_ids, 2, 2);
    CHECK(none.size() == 2 && none[1] == 8);
    CHECK(!sm::RetireDue(10, 5, 1000, 0));     // 5 frames
    CHECK(!sm::RetireDue(20, 5, 100, 0));      // 100 ms
    CHECK(sm::RetireDue(20, 5, 1000, 0));
}

static void TestSsdfAndMaterial() {
    float o[6];
    sm::SsdfInfo(512, 192, 35, 13, -1.0f / 30.0f, 1.0f / 15.0f, o);
    CHECK(std::fabs(o[0] - 512.0f / (35 * 15)) < 1e-6f && std::fabs(o[1] - 192.0f / (13 * 15)) < 1e-6f);
    CHECK(std::fabs(o[2] + 1.0f / (30.0f * 35)) < 1e-7f && std::fabs(o[4] - 512.0f / 15.0f) < 1e-4f);
    const uint32_t d[5] = {0xd | 276u << 4, 0xd | 12u << 4, 0xd | 276u << 4, 0xd | 3u << 4, 0xd | 276u << 4};
    CHECK(sm::DominantMaterial(d, 5) == 276);
    CHECK(sm::DominantMaterial(nullptr, 0) == 0);
}

// A 16 m ground square at y 100 with a bore: a floor at 90 and a ceiling at 96 over x 4..12 (both cut into the same columns), plus a quad.
static void TestColumnsAndPlants() {
    // ground: two triangles over [0,16]^2 at y 100, wound so the face looks up (cross(b - a, c - a).y > 0)
    std::vector<float> pos = {0, 100, 0, 0, 100, 16, 16, 100, 16, 16, 100, 0,
                              // bore floor (up) and ceiling (down) over x 4..12, z 0..16
                              4, 90, 0, 4, 90, 16, 12, 90, 16, 12, 90, 0, 4, 96, 0, 12, 96, 0, 12, 96, 16, 4, 96, 16};
    const std::vector<uint32_t> quads = {0, 1, 2, 3};                               // (a, b, c) + (a, c, d)
    const std::vector<uint32_t> tris = {4, 5, 6, 4, 6, 7, 8, 9, 10, 8, 10, 11};      // floor up, ceiling down
    sm::ColumnMesh m;
    m.Build(pos.data(), static_cast<uint32_t>(pos.size() / 3), quads.data(), 1, tris.data(), 4, 0.0, 0.0, 16.0);
    std::vector<sm::ColumnMesh::Hit> h;
    m.Hits(8.0, 8.0, &h);
    int ups = 0, downs = 0;
    for (const auto& x : h) ups += x.up, downs += !x.up;
    CHECK(h.size() == 3 && ups == 2 && downs == 1);
    m.Hits(2.0, 3.0, &h);
    CHECK(h.size() == 1 && h[0].up && std::fabs(h[0].y - 100.0) < 1e-6);
    m.Hits(-1.0, 3.0, &h);
    CHECK(h.empty());
    // on the max rim (x = 16, z = 16: the patch edge) the line still finds its faces (rim vertices of a patch's far side)
    m.Hits(16.0, 16.0, &h);
    CHECK(h.size() == 1 && h[0].up);
    m.Hits(8.0, 16.0, &h);
    CHECK(h.size() == 3);
    // a plant on the ground outside the bore: kept; 0.6 m off: moved; 2 m off: removed (move_max 1.5); none: removed
    m.Hits(2.0, 3.0, &h);
    CHECK(sm::PlantVerdict(h, 100.1, 1.5) == sm::kPlantKeep);
    CHECK(sm::PlantVerdict(h, 100.6, 1.5) == static_cast<int>(100.0 * 4096));
    CHECK(sm::PlantVerdict(h, 102.0, 1.5) == sm::kPlantRemove);
    CHECK(sm::PlantVerdict({}, 100.0, 1.5) == sm::kPlantRemove);
    // over the bore: on the hill top (nearest floor 100, the ceiling is below it): kept; on the bore floor: rock overhead -> removed
    m.Hits(8.0, 8.0, &h);
    CHECK(sm::PlantVerdict(h, 100.0, 1.5) == sm::kPlantKeep);
    CHECK(sm::PlantVerdict(h, 90.2, 1.5) == sm::kPlantRemove);
    // a plant that stood at 93 (the old ground, now dug to the bore floor 90): ground moved 3 m -> removed
    CHECK(sm::PlantVerdict(h, 93.0, 1.5) == sm::kPlantRemove);
}

static void TestLift() {
    using H = sm::ColumnMesh::Hit;
    // ground raised to 110 over feet at 100: the lowest surface above is a floor -> lifted to 110.2
    CHECK(std::fabs(sm::LiftOnMesh({H{110.0, true}}, 100.0) - 110.2) < 1e-9);
    // in a bore: a ceiling at 106 under the hill top at 140 -> not buried
    CHECK(std::isnan(sm::LiftOnMesh({H{99.9, true}, H{106.0, false}, H{140.0, true}}, 100.0)));
    // standing on the ground (the floor at his feet), nothing above / too deep (> 60 m)
    CHECK(std::isnan(sm::LiftOnMesh({H{100.05, true}}, 100.0)));
    CHECK(std::isnan(sm::LiftOnMesh({}, 100.0)));
    CHECK(std::isnan(sm::LiftOnMesh({H{170.0, true}}, 100.0)));
    // buried under a cave: rock to 108, a cave 108..112 (its floor at 108 looks up) -> the first floor above: 108.2
    CHECK(std::fabs(sm::LiftOnMesh({H{108.0, true}, H{112.0, false}, H{130.0, true}}, 100.0) - 108.2) < 1e-9);
}

static void TestRock() {
    using H = sm::ColumnMesh::Hit;
    CHECK(sm::UnderRock({H{90.0, true}, H{96.0, false}, H{120.0, true}}, 90.0));   // bore floor: the ceiling 6 m up
    CHECK(!sm::UnderRock({H{120.0, true}}, 120.0));                                // hill top
    CHECK(!sm::UnderRock({H{90.0, true}, H{96.0, false}}, 96.0));                  // the ceiling itself
    // a flat field of material 5 with a 30 m cliff of material 9 at x >= 20 (vertices every 4 m)
    std::vector<float> x, y, z;
    std::vector<uint32_t> m;
    for (int i = 0; i < 10; ++i)
        for (int k = 0; k < 4; ++k) {
            const bool cliff = i >= 5;
            x.push_back(4.0f * i), z.push_back(4.0f * k), y.push_back(cliff ? 100.0f + 10.0f * (i - 5) : 100.0f), m.push_back(cliff ? 9u : 5u);
        }
    CHECK(sm::SteepMaterial(x, y, z, m) == 9);
    CHECK(sm::SteepMaterial({}, {}, {}, {}) == 0);
}

// The file's material texels for the live converter (2026-12-07 squares): one 17-texel tile over a 64 m quad in a 32 x 32 atlas gives the 9 x 9
// MaterialDuplex texels it covers, each at its world X / Z (4 m per atlas texel) with its own word; the gap texels are not taken.
static void TestTexelWords() {
    const std::vector<float> vx = {100, 164, 100, 164}, vz = {200, 200, 264, 264};  // 00, 10, 01, 11
    const uint32_t aw = 32, ah = 32, mw = 16, mh = 16;
    std::vector<uint8_t> rec(8 * 4);
    const int st[4][2] = {{0, 0}, {16, 0}, {0, 16}, {16, 16}};
    for (uint32_t r = 0; r < 4; ++r) {
        const uint16_t u = static_cast<uint16_t>((st[r][0] + 0.5) * 65536.0 / aw), v = static_cast<uint16_t>((st[r][1] + 0.5) * 65536.0 / ah);
        memcpy(&rec[8 * r], &r, 4);
        memcpy(&rec[8 * r + 4], &u, 2);
        memcpy(&rec[8 * r + 6], &v, 2);
    }
    const uint16_t idx[6] = {0, 2, 3, 0, 3, 1};
    std::vector<uint32_t> dup(mw * mh);
    for (uint32_t t = 0; t < mh; ++t)
        for (uint32_t s = 0; s < mw; ++s) dup[t * mw + s] = s + 100 * t;
    std::vector<double> txz;
    std::vector<uint32_t> tw;
    sm::TexelWords(reinterpret_cast<const uint8_t*>(idx), 2, 6, rec.data(), 4, vx, vz, aw, ah, dup, mw, mh, &txz, &tw);
    CHECK(tw.size() == 81 && txz.size() == 162);
    bool all = true;
    for (size_t i = 0; i < tw.size(); ++i) {
        const uint32_t ms = tw[i] % 100, mt = tw[i] / 100;
        all &= ms <= 8 && mt <= 8 && std::fabs(txz[2 * i] - (100 + 8.0 * ms)) < 0.01 && std::fabs(txz[2 * i + 1] - (200 + 8.0 * mt)) < 0.01;
    }
    CHECK(all);
}

int main() {
    TestRock();
    TestLift();
    TestColumnsAndPlants();
    TestS3mRoundTrip();
    TestConstructArgs();
    TestOrigin();
    TestBodiesAndRetire();
    TestSsdfAndMaterial();
    TestTexelWords();
    if (g_fail) {
        std::printf("s3d_live_test: %d failure(s)\n", g_fail);
        return 1;
    }
    std::printf("s3d_live_test: ok\n");
    return 0;
}
