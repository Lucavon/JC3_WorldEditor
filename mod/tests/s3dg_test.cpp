// Offline test of the in-game sculpt tool's game-independent pieces (features/sculpt3d_tool_math.h, S3D-G): tool names and inverses,
// falloff symmetry / range, wheel steps, the stroke sampler (no gaps on a fast drag, dwell rate, lazy cursor), grab and tunnel steps,
// the brush wireframe, the local history, the op-log JSON round trip, the LOD 9 patch range of a box, the tool column. Exit 0 = pass.
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "features/sculpt3d_tool_math.h"

namespace s3d = jc3mod::s3d;
using s3d::V3;

namespace {

int g_failed = 0;
void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}
bool Near(float a, float b, float eps = 1e-4f) { return std::fabs(a - b) <= eps; }

void Tools() {
    for (int i = 0; i < s3d::kToolCount; ++i) {
        s3d::Tool t;
        bool inv;
        Check(s3d::ToolFromName(s3d::ToolName(static_cast<s3d::Tool>(i)), &t, &inv) && static_cast<int>(t) == i && !inv, "tool name round trip");
        s3d::Tool k;
        Check(s3d::ToolOfKey(s3d::ToolHotkey(static_cast<s3d::Tool>(i)), &k) && k == static_cast<s3d::Tool>(i), "tool hotkey round trip");
    }
    s3d::Tool t;
    bool inv;
    Check(s3d::ToolFromName("deflate", &t, &inv) && t == s3d::Tool::kInflate && inv, "deflate = inflate inverted");
    Check(s3d::ToolFromName("extrude", &t, &inv) && t == s3d::Tool::kAdd && !inv, "extrude = add");
    Check(!s3d::ToolFromName("bogus", &t, &inv), "unknown tool refused");
    Check(s3d::OpOf(s3d::Tool::kAdd, true) == s3d::Op::kDig && s3d::OpOf(s3d::Tool::kDig, true) == s3d::Op::kAdd, "Ctrl swaps add / dig");
    Check(s3d::OpOf(s3d::Tool::kInflate, true) == s3d::Op::kDeflate, "Ctrl inflate = deflate");
    Check(s3d::OpOf(s3d::Tool::kTunnel, true) == s3d::Op::kFill, "Ctrl tunnel = fill");
    Check(s3d::OpOf(s3d::Tool::kPinch, true) == s3d::Op::kCrease && !s3d::HasInverse(s3d::Tool::kSmooth), "pinch -> crease, smooth has none");
    Check(s3d::OpOf(s3d::Tool::kGrab, true) == s3d::Op::kGrab && !s3d::HasInverse(s3d::Tool::kGrab), "grab has no inverse");
    Check(s3d::ToolHotkey(s3d::Tool::kOptimize) == '0', "optimize = key 0");
}

void Falloffs() {
    for (int f = 0; f < static_cast<int>(s3d::Falloff::kCount); ++f) {
        const auto ff = static_cast<s3d::Falloff>(f);
        s3d::Falloff back;
        Check(s3d::FalloffFromName(s3d::FalloffName(ff), &back) && back == ff, "falloff name round trip");
    }
    Check(s3d::NextFalloff(s3d::Falloff::kConstant) == s3d::Falloff::kSmooth, "falloff cycle wraps");
    Check(static_cast<int>(s3d::Op::kTunnel) == 12 && static_cast<int>(s3d::Op::kOptimize) == 13 && static_cast<int>(s3d::Op::kGrab) == 8,
          "op numbers = the kernel's Tool enum");
}

void Wheel() {
    s3d::Limits l;
    Check(Near(s3d::WheelRadius(4, 1, l), 4.6f), "wheel up = x1.15");
    Check(Near(s3d::WheelRadius(4, -1, l), 4 / 1.15f), "wheel down = /1.15");
    Check(Near(s3d::WheelRadius(60, 5, l), 64), "wheel clamps at r_max");
    Check(Near(s3d::WheelRadius(100, 1, l), 100), "a typed radius past the max is kept (wheel up does not grow it)");
    Check(Near(s3d::WheelRadius(100, -1, l), 100 / 1.15f), "and the wheel brings it down");
    Check(Near(s3d::WheelStrength(0.5f, 2, l), 0.6f) && Near(s3d::WheelStrength(0.98f, 3, l), 1), "Shift+wheel strength steps + clamp");
}

void Sampler() {
    s3d::StrokeSampler s;
    s3d::SamplerConfig c;
    c.lazy_tau = 0;  // exact path for the gap test
    std::vector<s3d::Dab> dabs;
    s.Begin({0, 0, 0}, {0, 1, 0}, 0);
    s.Feed({0, 0, 0}, {0, 1, 0}, 0.0f, 4, c, &dabs);
    Check(dabs.size() == 1, "press lays one dab");
    dabs.clear();
    s.Feed({10, 0, 0}, {0, 1, 0}, 0.033f, 4, c, &dabs);  // 10 m in one tick, spacing 1 m
    Check(dabs.size() == 10, "fast drag: one dab per spacing (no gaps)");
    bool even = true;
    for (size_t i = 0; i < dabs.size(); ++i) even &= Near(dabs[i].p.x, static_cast<float>(i + 1), 1e-3f);
    Check(even, "dabs evenly spaced along the path");
    dabs.clear();
    for (int i = 1; i <= 30; ++i) s.Feed({10, 0, 0}, {0, 1, 0}, 0.033f + i / 30.0f, 4, c, &dabs);
    Check(dabs.size() >= 11 && dabs.size() <= 13, "resting cursor: dwell rate 12 Hz");
    dabs.clear();
    for (int i = 1; i <= 30; ++i) s.Feed({10 + 0.02f * i, 0, 0}, {0, 1, 0}, 1.033f + i / 30.0f, 4, c, &dabs);  // 0.6 m/s: under a spacing per tick
    Check(dabs.size() >= 11 && dabs.size() <= 13, "slow drag: still 12 dabs a second (it builds up while held, not only at rest)");
    dabs.clear();
    s.Feed({1000, 0, 0}, {0, 1, 0}, 3.0f, 4, c, &dabs);
    Check(static_cast<int>(dabs.size()) == c.max_per_tick, "a teleport-sized jump is capped per tick");
    // lazy cursor: a jump is followed smoothly
    s3d::SamplerConfig lz;
    s.Begin({0, 0, 0}, {0, 1, 0}, 0);
    dabs.clear();
    s.Feed({0, 0, 0}, {0, 1, 0}, 0, 4, lz, &dabs);
    s.Feed({10, 0, 0}, {0, 1, 0}, 0.0333f, 4, lz, &dabs);
    Check(s.Point().x > 5 && s.Point().x < 10, "lazy cursor lags a jump but follows most of it in one 30 Hz tick");
}

void GrabTunnel() {
    s3d::GrabState g;
    s3d::GrabBegin(&g, {0, 0, 0}, {0, 0, -1});
    s3d::Dab d;
    Check(s3d::GrabStep(&g, {2, 1, 10}, {0, 0, -1}, &d) && Near(d.b.x, 2) && Near(d.b.y, 1) && Near(d.b.z, 0), "grab follows the cursor on the camera plane");
    const s3d::V3 half = s3d::GrabSurface(g, d.b, 0.5f), past = s3d::GrabSurface(g, d.b, 3.0f);
    Check(Near(half.x, 1) && Near(half.y, 0.5f) && Near(past.x, 2) && Near(past.y, 1), "grab: the surface moves the strength's share of the cursor's move (at most all of it)");
    Check(Near(d.a.x, 0) && Near(d.a.y, 0), "grab delta starts at the anchor");
    Check(!s3d::GrabStep(&g, {2, 1, 10}, {0, 0, -1}, &d), "no move, no dab");
    s3d::TunnelState t;
    s3d::TunnelBegin(&t, {0, 0, 0}, {1, 0, 0}, 4);
    Check(Near(t.head.x, -2), "tunnel starts half a radius in front of the face");
    Check(s3d::TunnelStep(&t, {1, 0, 0}, 6, 0.5f, 100, &d) && Near(d.b.x, 1) && Near(d.a.x, -2), "tunnel advances speed x dt");
    Check(s3d::TunnelStep(&t, {1, 0, 0}, 1000, 1, 10, &d) && Near(t.length, 10), "tunnel stops at max length");
    Check(!s3d::TunnelStep(&t, {1, 0, 0}, 1000, 1, 10, &d), "no growth past max length");
}

void Wire() {
    std::vector<s3d::Seg> segs;
    const int bold = s3d::SphereWire({10, 20, 30}, {0, 0, 1}, 3, 24, &segs);
    bool on = true;
    for (int i = 0; i < 72; ++i) on &= Near(s3d::Len(s3d::Sub(segs[i].a, {10, 20, 30})), 3, 1e-3f);
    Check(bold == 24 && segs.size() == 73 && on, "sphere wire: 3 rings on the sphere + normal tick");
    bool tangent = true;
    for (int i = 0; i < 24; ++i) tangent &= Near(segs[i].a.z, 30, 1e-3f);
    Check(tangent, "bold ring lies in the tangent plane (normal +Z)");
    segs.clear();
    s3d::CapsuleWire({0, 0, 0}, {10, 0, 0}, 2, 16, &segs);
    Check(segs.size() == 32 + 4 + 1, "capsule wire count");
    segs.clear();
    s3d::SphereWire({0, 0, 0}, {0, 1, 0}, 1, 8, &segs);  // straight-up normal must not degenerate
    bool fin = true;
    for (const auto& s : segs) fin &= s3d::Finite(s.a) && s3d::Finite(s.b);
    Check(fin, "up normal: finite basis");
}

void Strength() {
    Check(Near(s3d::KernelStrength(s3d::Op::kDig, 0.5f, 4), 0.24f), "dig: metres per dab = s x 12 % of r");
    Check(Near(s3d::KernelStrength(s3d::Op::kAdd, 1, 0.2f), 0.05f), "small brush: at least 5 cm at full strength");
    Check(Near(s3d::KernelStrength(s3d::Op::kSmooth, 0.3f, 4), 0.3f), "smooth: the fraction as given");
    Check(Near(s3d::KernelStrength(s3d::Op::kNoise, 0.5f, 16), 0.2f) && Near(s3d::KernelStrength(s3d::Op::kNoise, 1000, 16), 1.6f),
          "roughen: 2.5 % of r per dab at full strength (its pattern repeats every dab), at most 10 % of r");
    Check(Near(s3d::KernelStrength(s3d::Op::kAdd, 1000, 4), 2), "a typed strength of 1000 reaches the kernel as at most half the radius");
    Check(Near(s3d::KernelStrength(s3d::Op::kOptimize, 1, 4), 2.0f) && Near(s3d::KernelStrength(s3d::Op::kOptimize, 0, 4), 0.1f), "optimize: 0.1..2 m");
}

void Meta() {
    const float bb[4] = {-3.5f, -1.5f, 6.5f, 9};
    const std::string j = s3d::WithMeta("{\"dabs\":[[1,2,3]],\"tool\":\"dig\",\"v\":1}", 7, bb);
    Check(j == "{\"n\":7,\"bbox\":[-3.50,-1.50,6.50,9.00],\"dabs\":[[1,2,3]],\"tool\":\"dig\",\"v\":1}", "n + bbox go in front of the kernel's line");
    Check(s3d::WithMeta("", 1, bb).empty(), "empty line stays empty");
    std::vector<s3d::Dab> dabs(2);
    dabs[0].p = {0, 0, 0}, dabs[1].p = {10, 5, -4};
    float box[4];
    Check(s3d::DabsBox(dabs, s3d::Op::kDig, 2, box) && Near(box[0], -2) && Near(box[1], -6) && Near(box[2], 12) && Near(box[3], 2), "stroke bbox from the dabs");
    Check(!s3d::DabsBox({}, s3d::Op::kDig, 2, box), "no dabs, no box");
}

void Patches() {
    s3d::PatchRange pr;
    Check(s3d::PatchesOfBox(-10, -10, 10, 10, -16384, -16384, 32768, &pr) && pr.x0 == 31 && pr.x1 == 32 && pr.Count() == 4, "box over a patch corner = 4 patches");
    Check(s3d::PatchesOfBox(100, 100, 120, 120, -16384, -16384, 32768, &pr) && pr.Count() == 1, "small box = 1 patch");
    Check(!s3d::PatchesOfBox(20000, 0, 20010, 10, -16384, -16384, 32768, &pr), "outside the world square");
    float mn[3], mx[3];
    s3d::Dab d;
    d.a = {0, 0, 0}, d.b = {10, 0, 0}, d.p = d.b;
    s3d::DabBox(d, s3d::Op::kTunnel, 2, 0.5f, mn, mx);
    Check(Near(mn[0], -3) && Near(mx[0], 13), "tunnel dab box covers the capsule");
}

void Layout() {
    const s3d::Column c = s3d::MakeColumn(1920, 1080, 1200, 13, 39);
    Check(s3d::ColumnHit(c, (c.btn[3][0] + c.btn[3][2]) / 2, (c.btn[3][1] + c.btn[3][3]) / 2, true) == 3, "column hit button");
    Check(s3d::ColumnHit(c, (c.btn[3][0] + c.btn[3][2]) / 2, (c.btn[3][1] + c.btn[3][3]) / 2, false) == -1, "hidden column not hit");
    Check(s3d::ColumnHit(c, c.toggle[0] + 2, c.toggle[1] + 2, false) == s3d::kColButtons, "toggle hit");
    Check(c.btn[s3d::kBtnFalloff][1] > c.btn[s3d::kBtnFalloff - 1][3] + 5, "falloff button set apart");
    Check(c.y1 < 1080 && c.toggle[0] > 1200, "column fits 1080p, toggle right of the bar");
    Check(s3d::BudgetText(18200, 65535, "TRIS") == "18K / 66K TRIS (28 %)", "budget text");
}

}  // namespace

// The F1 help: one row per tool from the tool table (key, sentence-case label, Ctrl inverse); the keys' ranges from Limits.
void Help() {
    const auto t = s3d::HelpToolRows();
    Check(static_cast<int>(t.size()) == s3d::kToolCount, "help: one row per tool");
    Check(t[0].key == "1" && t[0].what == "Extrude" && t[0].extra == "Ctrl: Dig", "help: 1 = Extrude, Ctrl: Dig");
    Check(t[8].key == "9" && t[8].what == "Tunnel" && t[8].extra == "Ctrl: Fill", "help: 9 = Tunnel, Ctrl: Fill");
    Check(t[9].key == "0" && t[9].what == "Optimize" && t[9].extra.empty(), "help: 0 = Optimize, no inverse");
    const auto k = s3d::HelpKeyRows(s3d::Limits(), 'B');
    bool f1 = false, wheel = false, fall = false;
    for (const auto& r : k) {
        f1 |= r.key == "F1";
        wheel |= r.key == "Wheel" && r.what.find("0.5 to 64 m") != std::string::npos;
        fall |= r.key == "F" && r.what.find("smooth, linear, sharp, constant") != std::string::npos;
    }
    Check(k[0].key == "B" && f1 && wheel && fall, "help: B first, F1, the wheel's range, the falloff names");
    Check(s3d::HelpKeyRows(s3d::Limits(), 'N')[0].key == "N", "help: the toggle key from the ini");
    bool notes = s3d::HelpNotes().size() == 3;
    for (const auto& n : s3d::HelpNotes()) notes = notes && n.size() <= 85;  // one line each in the 600 px panel (13 px text, ~6.5 px a character)
    Check(notes, "help: three short notes");
}

// Placed objects after a stroke: rock above the foot = buried, air under it = floating; the margin keeps a resting object resting.
void Rest() {
    Check(s3d::ClassifyRest(-1.0f, -1.0f) == s3d::ObjectRest::kBuried, "rest: rock over the foot = buried");
    Check(s3d::ClassifyRest(1.0f, 2.0f) == s3d::ObjectRest::kFloating, "rest: air under it = floating");
    Check(s3d::ClassifyRest(0.3f, -0.5f) == s3d::ObjectRest::kResting, "rest: air at the foot, rock under = resting");
    Check(s3d::ClassifyRest(-0.2f, 0.2f) == s3d::ObjectRest::kResting, "rest: within the margin = resting");
    Check(s3d::RestWarning(0, 0).empty(), "rest: nothing to say");
    Check(s3d::RestWarning(1, 0).find("BURIED 1 OBJECT IN ROCK (IT STAYS WHERE IT IS") != std::string::npos, "rest: one buried");
    Check(s3d::RestWarning(0, 2).find("LEFT 2 OBJECTS FLOATING (THEY STAY WHERE THEY ARE") != std::string::npos, "rest: two floating");
    Check(s3d::RestWarning(2, 1).find("BURIED 2 OBJECTS AND LEFT 1 FLOATING") != std::string::npos, "rest: both");
}

// The ground's extent: strokes start inside the grid the kernel has (one cell on a 65 km world).
void Ground() {
    const s3d::GroundBox b = s3d::GroundBoxOf(-3072, 1024, 2049, 2049, 2.0);
    Check(b.valid && b.x1 == 1024 && b.z1 == 5120, "ground box: 2049 x 2 m = one 4096 m cell");
    Check(s3d::InGround(b, -896, 3320) && !s3d::InGround(b, -3100, 3320) && !s3d::InGround(b, 0, 5200), "ground box: inside / outside");
    Check(s3d::InGround(s3d::GroundBox{}, 1e6, 1e6), "ground box: unknown = no refusal");
    const std::string pv = R"({ "v": 1, "ground": { "path": "x", "cols": 2049, "rows": 2049, "x0": -12288, "z0": 4096, "step": 2.0 }, "mesh": {"budget": 2048}})";
    const s3d::GroundBox p = s3d::GroundBoxOfPreview(pv);
    Check(p.valid && p.x0 == -12288 && p.x1 == -8192 && p.z0 == 4096 && p.z1 == 8192, "ground box from a preview.json");
    Check(s3d::OutsideGroundText(b).find("X -3072 TO 1024, Z 1024 TO 5120") != std::string::npos, "ground box: the refusal names the square");
}

int main() {
    Help();
    Rest();
    Ground();
    Tools();
    Falloffs();
    Wheel();
    Sampler();
    GrabTunnel();
    Wire();
    Strength();
    Meta();
    Patches();
    Layout();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASSED", g_failed);
    return g_failed ? 1 : 0;
}
