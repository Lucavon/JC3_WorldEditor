// Offline test of the in-game sculpt tool's game-independent pieces (features/sculpt3d_tool_math.h, S3D-G): tool names and inverses,
// falloff symmetry / range, wheel steps, the stroke sampler (no gaps on a fast drag, dwell rate, lazy cursor), the extrude's path, grab and tunnel steps,
// the brush wireframe, the local history, the op-log JSON round trip, the LOD 9 patch range of a box, the tool column. Exit 0 = pass.
#include <cmath>
#include <cstdio>
#include <random>
#include <set>
#include <string>
#include <vector>

#include "features/sculpt3d_paint_math.h"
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
    Check(s3d::ToolFromName("extrude", &t, &inv) && t == s3d::Tool::kAdd && !inv, "extrude = the add button");
    Check(!s3d::ToolFromName("bogus", &t, &inv), "unknown tool refused");
    Check(s3d::OpOf(s3d::Tool::kAdd, false) == s3d::Op::kExtrude && s3d::OpOf(s3d::Tool::kAdd, true) == s3d::Op::kDig &&
              s3d::OpOf(s3d::Tool::kDig, true) == s3d::Op::kExtrude, "Ctrl swaps extrude / dig");
    Check(s3d::OpOf(s3d::Tool::kInflate, true) == s3d::Op::kDeflate, "Ctrl inflate = deflate");
    Check(s3d::OpOf(s3d::Tool::kTunnel, true) == s3d::Op::kFill, "Ctrl tunnel = fill");
    Check(s3d::OpOf(s3d::Tool::kPinch, true) == s3d::Op::kCrease && !s3d::HasInverse(s3d::Tool::kSmooth), "pinch -> crease, smooth has none");
    Check(s3d::OpOf(s3d::Tool::kFlatten, true) == s3d::Op::kWall && s3d::HasInverse(s3d::Tool::kFlatten) && s3d::KernelTool(s3d::Op::kWall) == s3d::Op::kFlatten &&
              s3d::KernelTool(s3d::Op::kDig) == s3d::Op::kDig && s3d::ToolFromName("wall", &t, &inv) && t == s3d::Tool::kFlatten && inv, "Ctrl flatten = wall, the kernel's flatten");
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
    Check(static_cast<int>(s3d::Op::kTunnel) == 12 && static_cast<int>(s3d::Op::kOptimize) == 13 && static_cast<int>(s3d::Op::kGrab) == 8 &&
              static_cast<int>(s3d::Op::kExtrude) == 14 && std::string(s3d::OpName(s3d::Op::kExtrude)) == "extrude",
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

// The extrude's path over a small world: a plateau at y = 0 west of x = 0, a drop of 60 m east of it (`drop` = how far x runs while it falls).
struct World {
    float drop = 0.5f;
    float ridge = -1e9f;  // where a wall 12 m high and 2 m wide stands on the plateau (x)
    float Height(float x) const { return std::fabs(x - ridge) < 1 ? 12.0f : x <= 0 ? 0.0f : x >= drop ? -60.0f : -60.0f * x / drop; }
    s3d::RockHit operator()(V3 o, V3 d) const {
        s3d::RockHit h;
        float t0 = 0;
        for (float t = 0; t < 2000; t += 0.25f) {
            const V3 p = s3d::Add(o, s3d::Mul(d, t));
            if (p.y >= Height(p.x)) {
                t0 = t;
                continue;
            }
            float a = t0, b = t;
            for (int i = 0; i < 24; ++i) {
                const float m = 0.5f * (a + b);
                const V3 q = s3d::Add(o, s3d::Mul(d, m));
                (q.y < Height(q.x) ? b : a) = m;
            }
            h.ok = true, h.p = s3d::Add(o, s3d::Mul(d, b));
            h.n = h.p.x <= 0 || h.p.x >= drop ? V3{0, 1, 0} : s3d::Norm({60, drop, 0});
            return h;
        }
        return h;
    }
};
// A stroke drawn by a cursor that goes from `a` to `b` (points it looks at) in `secs`, after a rest of `hold` s at `a`; `hz` steps a second.
std::vector<V3> Extrude(const World& w, V3 cam, V3 a, V3 b, float hold, float secs, float hz, float r, float strength, s3d::ExtrudeState* st,
                        bool dig = false, float notches = 0) {
    std::vector<s3d::Dab> dabs;
    auto look = [&](V3 p) { return s3d::Norm(s3d::Sub(p, cam)); };
    s3d::ExtrudeBegin(st, w, cam, look(a), w(cam, look(a)), r, strength, dig, &dabs);
    st->depth.Add(notches, r, s3d::Len(s3d::Sub(st->head, cam)));
    const int n = std::max(1, static_cast<int>(std::lround((hold + secs) * hz)));
    for (int i = 1; i <= n; ++i) {
        const float t = static_cast<float>(i) / hz;
        const float k = secs > 0 ? std::min(1.0f, std::max(0.0f, (t - hold) / secs)) : 0.0f;
        s3d::ExtrudeStep(st, w, cam, look(s3d::Lerp(a, b, k)), 1.0f / hz, i == n, &dabs);
    }
    std::vector<V3> out;
    for (const auto& d : dabs) out.push_back(d.p);
    return out;
}
float LongestStep(const std::vector<V3>& p) {
    float m = 0;
    for (size_t i = 1; i < p.size(); ++i) m = std::max(m, s3d::Len(s3d::Sub(p[i], p[i - 1])));
    return m;
}
// The farthest a point of `a` lies from the line through `b`'s points.
float Apart(const std::vector<V3>& a, const std::vector<V3>& b) {
    float worst = 0;
    for (const V3& p : a) {
        float best = 1e9f;
        for (size_t i = 0; i + 1 < b.size(); ++i) {
            const V3 ab = s3d::Sub(b[i + 1], b[i]);
            const float l2 = s3d::Dot(ab, ab), t = l2 > 0 ? std::min(1.0f, std::max(0.0f, s3d::Dot(s3d::Sub(p, b[i]), ab) / l2)) : 0.0f;
            best = std::min(best, s3d::Len(s3d::Sub(p, s3d::Add(b[i], s3d::Mul(ab, t)))));
        }
        worst = std::max(worst, best);
    }
    return worst;
}
void Extrusion() {
    const World w;
    const V3 cam{-60, 40, -50};
    s3d::ExtrudeState st;
    auto p = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 0.1f, 0, 30, 4, 1.0f, &st);
    Check(p.size() == 1 && Near(p[0].x, -20, 0.01f) && Near(p[0].y, 2, 0.01f), "extrude: a click = one ball, half a radius out at full strength");
    p = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 0.1f, 0, 30, 4, 0.02f, &st);
    Check(p.size() == 1 && p[0].y < -3.8f && p[0].y > -4.0f, "extrude: the least strength barely shows");
    p = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 2.0f + s3d::kExtrudeHold, 0, 30, 4, 0.5f, &st);
    Check(Near(p.back().y, -1 + 2 * 1.44f * 4 * 0.5f, 0.1f) && Near(p.back().x, -20, 0.01f) && !st.air, "extrude: held still it grows out along the normal");
    // along the ground: the same path whatever the tick rate, on the ground
    const auto slow = Extrude(w, cam, {-60, 0, 0}, {-10, 0, 20}, 0, 1.0f, 120, 4, 0.5f, &st), fast = Extrude(w, cam, {-60, 0, 0}, {-10, 0, 20}, 0, 1.0f, 8, 4, 0.5f, &st);
    bool flat = !st.air;
    for (const V3& q : fast) flat &= Near(q.y, -1, 0.01f);
    Check(flat && LongestStep(fast) < 4.5f && Apart(slow, fast) < 0.1f && Apart(fast, slow) < 0.1f, "extrude: a drag follows the ground, the same at 8 and 120 ticks a second");
    const auto crawl = Extrude(w, cam, {-20, 0, 0}, {-15, 0, 0}, 0, 8.0f, 30, 4, 0.5f, &st);
    Check(Near(crawl.back().y, -1, 0.01f), "extrude: a slow hand (0.6 m/s) does not grow it");
    const auto brief = Extrude(w, cam, {-60, 0, 0}, {-20, 0, 10}, 0.6f, 1.0f, 30, 4, 0.5f, &st);
    Check(!st.air && brief.back().y > -0.5f && brief.back().y < 0.5f, "extrude: a short rest before the drag leaves it on the ground");
    // held until it has grown out, then moved: through the air at the camera's distance
    const auto arm = Extrude(w, cam, {-20, 0, 0}, {-10, 25, 10}, 2.0f + s3d::kExtrudeHold, 1.0f, 30, 4, 0.5f, &st);
    V3 tip = arm.back();
    Check(st.air && tip.y > 20 && LongestStep(arm) < 4 && Near(s3d::Len(s3d::Sub(tip, cam)), s3d::Len(s3d::Sub(V3{-20, 4.76f, 0}, cam)), 3.0f),
          "extrude: grown out and moved = an arm in the air that keeps its distance");
    const size_t laid = arm.size();
    std::vector<s3d::Dab> more;
    for (int i = 0; i < 60; ++i) s3d::ExtrudeStep(&st, w, cam, st.ray_d, 1.0f / 30, false, &more);
    Check(laid > 10 && more.empty(), "extrude: held still in the air it stays");
    // past the cliff's edge: the valley lies 60 m lower; the arm goes on level instead of jumping down
    for (float hz : {5.0f, 30.0f, 120.0f}) {
        const auto over = Extrude(w, {0, 20, -60}, {-15, 0, 0}, {20, 0, 0}, 0, 1.0f, hz, 4, 0.5f, &st);
        bool high = st.air;
        for (const V3& q : over) high &= q.y > -8 && q.y < 8;
        Check(high && over.back().x > 5 && Apart(over, {{-15, -1, 0}, {0, -1, 0}, over.back()}) < 3, "extrude: past an edge the arm goes on through the air");
    }
    // a steep slope that is one surface: followed all the way down, however far apart the ticks are
    World slope;
    slope.drop = 40;
    Extrude(slope, {120, 40, 0}, {-10, 0, 0}, {60, -60, 0}, 0, 1.0f, 6, 4, 0.5f, &st);
    Check(!st.air && Near(st.p.y, -60, 0.5f), "extrude: a slope is followed down");
    // towards the horizon and into the sky: it leaves the ground instead of running away
    const auto sky = Extrude(w, {-60, 5, 0}, {-90, 0, 0}, {-90, 40, 0}, 0, 0.5f, 30, 4, 0.5f, &st);
    Check(st.air && LongestStep(sky) < 60 && s3d::Len(s3d::Sub(sky.back(), {-60, 5, 0})) < 130, "extrude: a flick into the sky takes off within a few lengths");
    Check(Near(s3d::OpRadius(s3d::Op::kExtrude, 1), 4) && Near(s3d::OpRadius(s3d::Op::kDig, 1), 1) && Near(s3d::OpRadius(s3d::Op::kExtrude, 1000), 256),
          "extrude: at least 4 m in radius");
}

// Towards the viewer: pulled down on the screen an arm lands on the near ground and comes closer along it; the wheel brings it nearer through the air.
void TowardsTheViewer() {
    const World w;
    const V3 cam{-60, 40, -50};
    s3d::ExtrudeState st;
    auto from_cam = [&](V3 p) { return s3d::Len(s3d::Sub(p, cam)); };
    for (float hz : {6.0f, 30.0f, 120.0f}) {
        const auto p = Extrude(w, cam, {-20, 0, 0}, {-50, 0, -40}, 2.0f + s3d::kExtrudeHold, 1.0f, hz, 4, 0.5f, &st);
        float top = -99, low = 99;
        for (const V3& q : p) top = std::max(top, q.y), low = std::min(low, q.y);
        Check(!st.air && from_cam(p.front()) > 70 && from_cam(p.back()) < 50 && Near(p.back().y, -1, 0.1f), "towards the viewer: pulled down it lands and comes closer");
        Check(top > 4 && low > -1.1f && LongestStep(p) < 6, "towards the viewer: up in the air, down on the near ground, never under it");
    }
    // the wheel, straight from the press: off the ground towards the viewer, half a radius (or 4 %) a notch, in small steps
    const auto pull = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 1.5f, 0, 30, 4, 0.5f, &st, false, -10);
    const float went = from_cam(pull.front()) - from_cam(pull.back());
    Check(st.air && went > 22 && went < 45 && LongestStep(pull) < 12, "towards the viewer: ten notches of the wheel");
    const auto face = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 3, 0, 30, 4, 0.5f, &st, false, -500);
    Check(from_cam(face.back()) > 7.9f && from_cam(face.back()) < 9, "towards the viewer: it stops in front of the face");
    const auto away = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 0.3f, 0, 30, 4, 0.5f, &st, false, 10);
    Check(!st.air && away.back().y < -3.8f && away.back().y > -4.0f, "the wheel the other way: down until it barely shows");
    // an arm that passes behind a wall goes on behind it, instead of jumping to the wall in front
    World wall;
    wall.ridge = -45;
    const V3 low{-80, 10, 0};
    std::vector<s3d::Dab> out;
    auto look = [&](V3 q) { return s3d::Norm(s3d::Sub(q, low)); };
    s3d::ExtrudeBegin(&st, w, low, look({-20, 0, 0}), w(low, look({-20, 0, 0})), 4, 0.5f, false, &out);
    st.air = true, st.clear = true, st.head = {-20, 14, 0}, st.ray_o = low, st.ray_d = look(st.head);  // over the wall's top as seen from here
    for (int i = 1; i <= 30; ++i) s3d::ExtrudeStep(&st, wall, low, look({-20, 14.0f - 10.0f * i / 30, 0}), 1.0f / 30, i == 30, &out);
    Check(st.air && Near(st.head.x, -20, 1) && Near(st.head.y, 4, 1), "extrude: behind a wall it goes on behind the wall");
}

// Dig: the same path the other way round, into the ground.
void DigPath() {
    const World w;
    const V3 cam{-60, 40, -50};
    s3d::ExtrudeState st;
    auto p = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 0.1f, 0, 30, 4, 1.0f, &st, true);
    Check(p.size() == 1 && Near(p[0].y, -2, 0.01f), "dig: a click = a pit one and a half radii deep at full strength");
    p = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 0.1f, 0, 30, 4, 0.02f, &st, true);
    Check(p.size() == 1 && p[0].y > 3.8f && p[0].y < 4.0f, "dig: the least strength barely scratches");
    p = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 2.0f + s3d::kExtrudeHold, 0, 30, 4, 0.5f, &st, true);
    Check(Near(p.back().y, 1 - 2 * 1.44f * 4 * 0.5f, 0.1f) && Near(p.back().x, -20, 0.01f), "dig: held still it goes deeper");
    for (float hz : {6.0f, 30.0f, 120.0f}) {
        p = Extrude(w, cam, {-20, 0, 0}, {-50, 0, 20}, 3.0f + s3d::kExtrudeHold, 1.0f, hz, 4, 0.5f, &st, true);
        Check(!st.air && Near(p.back().y, 1 - 3 * 1.44f * 4 * 0.5f, 0.5f) && Near(p.back().x, -50, 0.5f), "dig: dragged on, the trench keeps its depth");
    }
    p = Extrude(w, cam, {-20, 0, 0}, {-20, 0, 0}, 1.0f, 0, 30, 4, 0.5f, &st, true, 5);
    Check(p.back().y < -11, "dig: the wheel goes deeper");
    // over a cliff's edge the cut goes on level through it, and back on the plateau it is on the ground again
    std::vector<s3d::Dab> out;
    const V3 high{0, 20, -60};
    auto look = [&](V3 q) { return s3d::Norm(s3d::Sub(q, high)); };
    s3d::ExtrudeBegin(&st, w, high, look({-15, 0, 0}), w(high, look({-15, 0, 0})), 4, 0.5f, true, &out);
    bool off = false;
    for (int i = 1; i <= 60; ++i) {
        const float x = i <= 30 ? -15 + 30 * i / 30.0f : 15 - 40 * (i - 30) / 30.0f;
        s3d::ExtrudeStep(&st, w, high, look({x, 0, 0}), 1.0f / 30, i == 60, &out);
        off |= st.air && st.head.x > 5;
    }
    float lo = 99, hi = -99;
    for (const auto& d : out) lo = std::min(lo, d.p.y), hi = std::max(hi, d.p.y);
    Check(off && !st.air && lo > -6 && hi < 8 && Near(st.head.x, -25, 3), "dig: out over an edge and back on the ground");
}

// Random strokes of the extrude's and the dig's path over hills: no point far from the one before it (rock or a cut where nobody drew), none of an extrude
// deep in the ground behind what the viewer sees.
struct Hills {
    float a, b, c;
    float Height(float x, float z) const {
        return a * std::sin(x * 0.03f) * std::cos(z * 0.025f) + b * std::sin(x * 0.11f + 1) * std::sin(z * 0.09f) + c * std::fabs(std::sin(x * 0.02f + z * 0.015f));
    }
    s3d::RockHit operator()(V3 o, V3 d) const {
        s3d::RockHit h;
        float t0 = 0;
        for (float t = 0.5f; t < 600; t += std::max(0.4f, 0.004f * t)) {
            const V3 p = s3d::Add(o, s3d::Mul(d, t));
            if (p.y > Height(p.x, p.z)) {
                t0 = t;
                continue;
            }
            float lo = t0, hi = t;
            for (int i = 0; i < 20; ++i) {
                const float m = 0.5f * (lo + hi);
                const V3 q = s3d::Add(o, s3d::Mul(d, m));
                (q.y < Height(q.x, q.z) ? hi : lo) = m;
            }
            const V3 q = s3d::Add(o, s3d::Mul(d, hi));
            h.ok = true, h.p = q;
            h.n = s3d::Norm({Height(q.x - 0.5f, q.z) - Height(q.x + 0.5f, q.z), 1, Height(q.x, q.z - 0.5f) - Height(q.x, q.z + 0.5f)});
            return h;
        }
        return h;
    }
};
void RandomPaths() {
    int strokes = 0, landed = 0, jumps = 0, hidden = 0;
    for (unsigned seed = 0; seed < 600; ++seed) {
        std::mt19937 g(seed);
        auto rnd = [&](float lo, float hi) { return lo + (hi - lo) * static_cast<float>(g() % 100000) / 100000.0f; };
        const Hills w{rnd(2, 25), rnd(0, 4), rnd(0, 15)};
        V3 cam{rnd(-50, 50), 0, rnd(-50, 50)};
        cam.y = w.Height(cam.x, cam.z) + rnd(3, 60);
        float yaw = rnd(0, 6.28f), pitch = rnd(-0.9f, 0.1f), vy = 0, vp = 0;
        auto look = [&] { return V3{std::cos(pitch) * std::cos(yaw), std::sin(pitch), std::cos(pitch) * std::sin(yaw)}; };
        auto dist = [&](V3 p) { return s3d::Len(s3d::Sub(p, cam)); };
        const s3d::RockHit h = w(cam, look());
        if (!h.ok || dist(h.p) < 12) continue;
        ++strokes;
        const bool dig = seed & 1;
        const float r = rnd(4, 14), hz = rnd(8, 60);
        s3d::ExtrudeState s;
        std::vector<s3d::Dab> out;
        s3d::ExtrudeBegin(&s, w, cam, look(), h, r, rnd(0.05f, 1), dig, &out);
        bool land = false;
        const int steps = static_cast<int>(hz * rnd(1, 6));
        for (int i = 1, hold = 0; i <= steps; ++i) {
            if (hold > 0) {
                --hold, vy = vp = 0;
            } else if (rnd(0, 1) < 2 / hz) {
                if (rnd(0, 1) < 0.4f) hold = static_cast<int>(hz * rnd(0.3f, 1.5f));
                else vy = rnd(-0.5f, 0.5f), vp = rnd(-0.35f, 0.25f);
            }
            yaw += vy / hz, pitch = std::min(1.2f, std::max(-1.4f, pitch + vp / hz));
            if (rnd(0, 1) < 0.5f / hz) s.depth.Add(std::round(rnd(-4, 4)), r, dist(s.head));
            const bool air = s.air;
            const size_t from = out.size();
            s3d::ExtrudeStep(&s, w, cam, look(), 1 / hz, i == steps, &out);
            land |= air && !s.air;
            for (size_t j = std::max<size_t>(from, 1); j < out.size(); ++j) {
                const V3 p = out[j].p;
                jumps += !(s3d::Len(s3d::Sub(p, out[j - 1].p)) < 4 * r + 0.1f * dist(p));
                const s3d::RockHit seen = w(cam, s3d::Norm(s3d::Sub(p, cam)));
                hidden += !dig && w.Height(p.x, p.z) - p.y > 1.5f * r && seen.ok && dist(seen.p) < dist(p);
            }
        }
        landed += land;
    }
    printf("%d random paths, %d landed again: %d jumps, %d hidden points\n", strokes, landed, jumps, hidden);
    Check(strokes > 400 && landed > 20 && !jumps && !hidden, "random paths over hills: no jumps, nothing out of sight in the ground");
}

// The plane of a flatten and of a wall.
void Walls() {
    // a slope that falls to +x at 45 degrees, with bumps the point's own normal follows
    const auto cast = [](s3d::V3 o, s3d::V3 d) {
        const auto f = [](s3d::V3 p) { return (p.y + p.x) * 0.7071f + 0.3f * std::sin(3.0f * p.x) * std::sin(3.0f * p.z); };
        s3d::RockHit h;
        for (float t = 0; t < 60 && !h.ok; t += 0.05f) {
            const s3d::V3 p = s3d::Add(o, s3d::Mul(d, t));
            if (f(p) > 0.0f) continue;
            const float e = 0.01f;
            h.ok = true, h.p = p;
            h.n = s3d::Norm({f({p.x + e, p.y, p.z}) - f({p.x - e, p.y, p.z}), f({p.x, p.y + e, p.z}) - f({p.x, p.y - e, p.z}), f({p.x, p.y, p.z + e}) - f({p.x, p.y, p.z - e})});
        }
        return h;
    };
    const s3d::V3 way = s3d::Norm({1, 1, 0});
    const s3d::RockHit at = cast({0.2f, 20, 0.3f}, {0, -1, 0});
    const s3d::V3 mean = s3d::AreaNormal(cast, at.p, at.n, 6.0f);
    Check(at.ok && s3d::Dot(at.n, way) < 0.95f && s3d::Dot(mean, way) > 0.995f, "flatten: the plane faces the way the surface does around the press, not the bump under it");
    const s3d::V3 w = s3d::WallNormal(mean, {0, 0, -1});
    Check(Near(w.y, 0) && w.x > 0.98f, "wall: upright, away from the rock");
    const s3d::V3 flat = s3d::WallNormal({0.05f, 1, 0}, s3d::Norm({0, -1, -1}));
    Check(Near(flat.z, 1) && Near(flat.y, 0), "wall on flat ground: towards the viewer");
    s3d::V3 q;
    Check(s3d::WallStep({20, 5, 0}, s3d::Norm({-1, 0, 0.2f}), {0, 0, 0}, {1, 0, 0}, 4, &q) && Near(q.x, 0) && Near(q.z, 4) && Near(q.y, 5), "wall: the brush is where the cursor meets the plane");
    Check(!s3d::WallStep({20, 5, 0}, s3d::Norm({-0.05f, 0, 1}), {0, 0, 0}, {1, 0, 0}, 4, &q) && !s3d::WallStep({20, 5, 0}, {1, 0, 0}, {0, 0, 0}, {1, 0, 0}, 4, &q),
          "wall: a ray along the plane or away from it moves nothing");
    Check(Near(s3d::OpRadius(s3d::Op::kGrab, 3), 7) && s3d::GrabCore(7) >= s3d::kExtrudeRadiusMin && Near(s3d::GrabCore(20), 10) && Near(s3d::OpRadius(s3d::Op::kWall, 3), 3),
          "grab: at least 7 m in radius, a core as thick as an arm");
}

void GrabTunnel() {
    s3d::GrabState g;
    s3d::GrabBegin(&g, {0, 0, 0}, {0, 0, -1});
    s3d::Dab d;
    Check(s3d::GrabStep(&g, {2, 1, 10}, {0, 0, -1}, 0.03f, &d) && Near(d.b.x, 2) && Near(d.b.y, 1) && Near(d.b.z, 0), "grab follows the cursor on the camera plane");
    const s3d::V3 half = s3d::GrabSurface(g, d.b, 0.5f), past = s3d::GrabSurface(g, d.b, 3.0f);
    Check(Near(half.x, 1) && Near(half.y, 0.5f) && Near(past.x, 2) && Near(past.y, 1), "grab: the surface moves the strength's share of the cursor's move (at most all of it)");
    Check(Near(d.a.x, 0) && Near(d.a.y, 0), "grab delta starts at the anchor");
    Check(!s3d::GrabStep(&g, {2, 1, 10}, {0, 0, -1}, 0.03f, &d), "no move, no dab");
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
    s3d::BoxXZ changed;
    const double none[6] = {1, 1, 1, 0, 0, 0}, a[6] = {-8, 1000, 4, 12, 1010, 20}, b[6] = {0, 990, -16, 4, 1000, 8};
    changed.Add(none);
    Check(!changed.Get(box) && Near(box[0], -2) && Near(box[3], 2), "a stroke that changed no rock keeps the box of its dabs");
    changed.Add(a), changed.Add(none), changed.Add(b);
    Check(changed.Get(box) && Near(box[0], -8) && Near(box[1], -16) && Near(box[2], 12) && Near(box[3], 20), "stroke bbox = all the kernel changed, step by step");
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
    Check(240 + 24 * (t.size() + k.size() + 3) <= 1080 - 24, "help: the panel fits 1080p");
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
    Check(s3d::NoChangeWarning(s3d::Op::kWall, 0.95).find("START ON A SLOPE") != std::string::npos, "no change: the wall says where to start");
    Check(s3d::NoChangeWarning(s3d::Op::kWall, 0.05).find("UPRIGHT HERE ALREADY") != std::string::npos, "no change: the wall stands already");
    Check(s3d::NoChangeWarning(s3d::Op::kFlatten, 1.0).find("FLAT HERE ALREADY") != std::string::npos, "no change: flatten on flat ground");
    for (int i = 0; i < static_cast<int>(s3d::Op::kCount); ++i) {
        Check(!s3d::NoChangeWarning(static_cast<s3d::Op>(i), 1.0).empty(), "no change: every tool says something");
        Check(s3d::NoChangeWarning(static_cast<s3d::Op>(i), 1.0, true).find("THE ROAD KEEPS ITS GROUND") == 0, "no change: a road's bed over it is named");
    }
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

// The Paint tool: the list and its layout, the ring, the dots, the texts for the editor.
void Paint() {
    Check(s3d::OpOf(s3d::Tool::kPaint, false) == s3d::Op::kPaint && s3d::OpOf(s3d::Tool::kPaint, true) == s3d::Op::kErase && s3d::HasInverse(s3d::Tool::kPaint),
          "Ctrl paint = erase");
    s3d::Tool t;
    bool inv;
    Check(s3d::ToolFromName("erase", &t, &inv) && t == s3d::Tool::kPaint && inv && s3d::ToolHotkey(s3d::Tool::kPaint) == 'P', "erase = paint inverted, key P");
    Check(s3d::LimitsOf(s3d::Tool::kPaint).r_max == 128 && s3d::LimitsOf(s3d::Tool::kAdd).r_max == s3d::Limits().r_max, "paint has a wheel range of its own");

    s3d::PaintRow r;
    Check(s3d::ParsePaintRow("ent%7C1|Old%20wood|336699", &r) && r.id == "ent|1" && r.name == "Old wood" && Near(r.rgb[0], 0.2f) && Near(r.rgb[2], 0.6f) && !r.New(),
          "paint row: id, name, colour");
    Check(s3d::ParsePaintRow("+forest|Forest|00ff00", &r) && r.New(), "paint row: a look without a layer");
    Check(!s3d::ParsePaintRow("a|b", &r) && !s3d::ParsePaintRow("a|b|12345", &r) && !s3d::ParsePaintRow("|b|123456", &r) && !s3d::ParsePaintRow("a|b|12345g", &r),
          "paint row: broken ones refused");

    std::vector<s3d::PaintRow> rows;
    for (int i = 0; i < 40; ++i) rows.push_back({(i < 25 ? "" : "+") + std::to_string(i), "layer", {1, 1, 1}});
    const auto lines = s3d::PaintLines(rows);
    Check(lines.size() == 42 && lines[0].row == -1 && lines[1].row == 0 && lines[26].row == -1 && lines[27].row == 25, "paint list: two headings, rows in order");
    Check(s3d::PaintLines({}).empty() && s3d::PaintLines({rows[30]}).size() == 2, "paint list: no rows, no heading");
    Check(s3d::NextPaintRow(40, 39, false) == 0 && s3d::NextPaintRow(40, 0, true) == 39 && s3d::NextPaintRow(40, -1, false) == 0 && s3d::NextPaintRow(0, -1, false) == -1,
          "Q goes round");
    for (const float h : {720.0f, 1080.0f, 2160.0f}) {
        const s3d::Column c = s3d::MakeColumn(h * 16 / 9, h, h, h * 0.02f, h * 0.035f);
        bool seen = true, hits = true;
        for (int a = 0; a < 40; ++a) {
            const s3d::PaintBox b = s3d::MakePaintBox(c, lines, a);
            bool shown = false;
            for (int i = 0; i < b.count; ++i) {
                const int row = lines[static_cast<size_t>(b.first + i)].row;
                shown |= row == a;
                hits &= s3d::PaintHit(b, lines, b.x0 + 5, s3d::PaintLineY(b, i) + b.line * 0.5f) == row;
            }
            seen &= shown && b.first >= 0 && b.first + b.count <= 42 && b.y1 <= c.y1 + 1 && b.x0 > c.x1;
        }
        Check(seen, "paint list: the active row is always shown, inside the column's height");
        Check(hits, "paint list: a click hits the row it shows");
    }
    const s3d::Column c = s3d::MakeColumn(1920, 1080, 1100, 20, 36);
    const s3d::PaintBox none = s3d::MakePaintBox(c, {}, -1);
    Check(!s3d::PaintBoxContains(none, none.x0 + 1, none.y0 + 1) && s3d::PaintHit(none, {}, none.x0 + 1, none.y0 + 1) == -1, "paint list: nothing there without rows");

    const V3 n = s3d::Norm({1, 1, 0});  // a slope that falls towards +x
    std::vector<s3d::Seg> ring;
    s3d::PaintRing({0, 100, 0}, n, 10, 64, &ring);
    bool on = ring.size() == 64;
    for (const auto& s : ring) on &= Near(std::hypot(s.a.x, s.a.z), 10, 0.01f) && Near(s.a.x + s.a.y - 100, 0, 0.01f);
    Check(on, "paint ring: upright cylinder on the slope's plane");
    Check(std::abs(s3d::OnGroundPlane({0, 0, 0}, {1, 0, 0}, 10, 0).y) < 23 && Near(s3d::OnGroundPlane({0, 0, 0}, {0.99f, 0.1f, 0}, 10, 0).y, s3d::OnGroundPlane({0, 0, 0}, {0.99f, -0.1f, 0}, 10, 0).y) &&
              Near(s3d::OnGroundPlane({0, 0, 0}, {0, -1, 0}, 10, 0).y, 0), "paint ring: a cliff keeps it near, a little overhang does not flip it");

    std::set<s3d::DotCell> cells;
    const size_t first = s3d::FreshCells({3, 0, 5}, 12, &cells).size();
    Check(first > 40 && first < 60 && s3d::FreshCells({3, 0, 5}, 12, &cells).empty(), "paint dots: one per cell, once");
    Check(s3d::FreshCells({6, 0, 5}, 12, &cells).size() < first / 2 && s3d::DotStep(2) == 1 && s3d::DotStep(64) == 16, "paint dots: overlapping dabs add the new cells only");

    Check(s3d::PaintPoints({}) == "[]" && s3d::PaintPoints({{{1, 2, 3}, 0.5f, true}, {{-1.004f, 0, 0}, 1, false}}) == "[[1.00,2.00,3.00,0.500,1],[-1.00,0.00,0.00,1.000,0]]",
          "paint event: points");
    Check(s3d::PaintEvent("allow", "") == R"({"ev":"s3d","what":"paint","phase":"allow"})" &&
              s3d::PaintEvent("pick", "\"layer\":" + s3d::Q("a\"b")) == R"({"ev":"s3d","what":"paint","phase":"pick","layer":"a\"b"})", "paint event: phases");
    const s3d::PaintBlocked steep{"steep", "Allow steep ground", "Too steep"}, no{"no", "", "No island"};
    Check(s3d::BlockedText({}, false).empty() && s3d::BlockedText(steep, true).empty() && s3d::BlockedText(steep, false) == "Too steep   (L: Allow steep ground)" &&
              s3d::BlockedText(no, true) == "No island", "paint: the red line says why and what L does");
}

int main() {
    Help();
    Paint();
    Rest();
    Ground();
    Tools();
    Falloffs();
    Wheel();
    Sampler();
    Extrusion();
    TowardsTheViewer();
    DigPath();
    RandomPaths();
    Walls();
    GrabTunnel();
    Wire();
    Strength();
    Meta();
    Patches();
    Layout();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASSED", g_failed);
    return g_failed ? 1 : 0;
}
