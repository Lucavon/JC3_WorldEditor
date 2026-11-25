// Offline test of the pure pieces of `settle` (features/settle_live_math.h, docs/research/SL_settlements_live.md):
//   - border fields = tools/re/region_place.py border_fields (values below printed by it for the same loop)
//   - the open loop of record floats (3 repeats dropped), a move, the containment model, id / number parsing
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "features/settle_live_math.h"

namespace sm = jc3mod::settle_live_math;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}
bool Near(double a, double b, double eps) { return std::fabs(a - b) <= eps; }

const std::vector<double> kLoop = {-12000, 4100, -11900, 4110, -11880, 4200, -12010, 4190};

void TestFields() {
    sm::Fields f;
    std::string err;
    Check(sm::BorderFields(kLoop, 1030, 0.5, &f, &err), "4-point loop accepted");
    Check(f.floats.size() == 28, "loop + 3 repeats = 7 points x 4 floats");
    Check(f.floats[16] == -12000.f && f.floats[18] == 4100.f && f.floats[24] == -11880.f && f.floats[27] == 0.5f, "repeats = first 3 points");
    Check(f.clockwise, "shoelace area > 0 -> Clockwise 1 (region_place: 1)");
    Check(Near(f.center[0], -11938.5714, 0.01) && Near(f.center[2], 4144.2857, 0.01) && f.center[1] == 1030.f, "Center = mean incl. repeats");
    Check(Near(f.radius_sq, 7191.8367, 0.05), "RadiusSq = max XZ distance^2");
    std::vector<double> rev;
    for (size_t i = kLoop.size(); i >= 2; i -= 2) rev.push_back(kLoop[i - 2]), rev.push_back(kLoop[i - 1]);
    sm::Fields g;
    Check(sm::BorderFields(rev, 1030, 0.5, &g, &err) && !g.clockwise, "reversed loop -> Clockwise 0");
    Check(!sm::BorderFields({1, 2, 3, 4, 5, 6}, 0, 0.5, &g, &err), "3 points refused");
    Check(!sm::BorderFields({1, 2, 3}, 0, 0.5, &g, &err), "odd count refused");
    Check(!sm::BorderFields({1, 2, 3, 4, 5, 6, NAN, 8}, 0, 0.5, &g, &err), "NaN refused");
}

void TestLoopMoveInside() {
    sm::Fields f;
    std::string err;
    sm::BorderFields(kLoop, 1030, 0.5, &f, &err);
    const std::vector<double> back = sm::LoopOf(f.floats);
    Check(back == kLoop, "LoopOf drops the 3 repeats");
    std::vector<float> raw(f.floats.begin(), f.floats.begin() + 16);
    Check(sm::LoopOf(raw).size() == 8, "LoopOf keeps a loop without repeats");
    Check(sm::Inside(f, -11950, 4150), "centre inside");
    Check(!sm::Inside(f, -11700, 4150), "far point outside");
    Check(!sm::Inside(f, -11870, 4150), "point just past the east edge outside");
    sm::Fields r;
    std::vector<double> rev = {-12010, 4190, -11880, 4200, -11900, 4110, -12000, 4100};
    sm::BorderFields(rev, 1030, 0.5, &r, &err);
    Check(sm::Inside(r, -11950, 4150) && !sm::Inside(r, -11700, 4150), "inside either winding");
    sm::Translate(&f, 100, -50);
    Check(f.floats[0] == -11900.f && f.floats[2] == 4050.f && f.floats[1] == 1030.f && Near(f.center[0], -11838.5714, 0.01), "Translate moves points + centre, not y");
    Check(sm::Inside(f, -11850, 4100), "moved border holds the moved centre");
}

void TestGrammar() {
    unsigned long long id = 0;
    Check(sm::ParseId("dfd03ebf850e0000", &id) && id == 0xDFD03EBF850E0000ull, "id hex");
    Check(sm::ParseId("0xDFD03EBF850E0000", &id) && id == 0xDFD03EBF850E0000ull, "id 0x hex");
    Check(!sm::ParseId("zz", &id), "bad id refused");
    Check(sm::MemId(0xDFD03EBF850E0000ull) == 0x0000850E3EBFDFD0ull && sm::FileId(sm::MemId(0x123456789ABCDEF0ull)) == 0x123456789ABCDEF0ull,
          "SObjectID memory form = u16 halves reversed (FUN_140032b80)");
    Check(sm::Unescape("Vico%20Gamba") == "Vico Gamba" && sm::Unescape("a%zzb") == "a%zzb" && sm::Unescape("x%2") == "x%2" &&
              sm::Unescape("%25") == "%", "name escapes");
    std::vector<double> v;
    Check(sm::Numbers({"settle", "move", "A", "12.5", "-3"}, 3, &v) && v.size() == 2 && v[0] == 12.5 && v[1] == -3, "numbers");
    Check(!sm::Numbers({"settle", "move", "A", "12x"}, 3, &v), "bad number refused");
}

}  // namespace

int main() {
    TestFields();
    TestLoopMoveInside();
    TestGrammar();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "OK", g_failed);
    return g_failed ? 1 : 0;
}
