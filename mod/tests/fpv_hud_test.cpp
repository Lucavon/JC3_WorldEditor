// Offline check of the FPV HUD (FPV-6): features/fpv_hud_math.h (roll / pitch / tape maths, flight path vector, text formats, `fpv hud`
// grammar, demo state) and the renderer features/fpv_hud_draw.cpp on a recording canvas. No game, no config.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "features/fpv_hud_draw.h"
#include "features/fpv_hud_math.h"

using namespace jc3mod::fpv_hud;
using jc3mod::features::fpv::FlyMode;
using jc3mod::features::fpv::State;
using jc3mod::features::fpv::WeaponState;

static int g_fail = 0, g_checks = 0;
#define CHECK(cond)                                                      \
    do {                                                                 \
        ++g_checks;                                                      \
        if (!(cond)) {                                                   \
            ++g_fail;                                                    \
            std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond);  \
        }                                                                \
    } while (0)
static bool Near(float a, float b, float e = 1e-3f) { return std::fabs(a - b) <= e; }

// --- recording canvas -------------------------------------------------------------------------------------------------------
struct Rec {
    int tris = 0, texts = 0, bad_winding = 0, nonfinite = 0, tri_far = 0, text_out = 0;
    float w = 0, h = 0;
    std::vector<std::string> strs;
    bool Has(const char* s) const {
        for (const auto& x : strs) {
            if (x.find(s) != std::string::npos) return true;
        }
        return false;
    }
};
static void RecTri(void* u, const float p[6], const float rgba[4]) {
    auto* r = static_cast<Rec*>(u);
    ++r->tris;
    for (int i = 0; i < 6; ++i) {
        if (!std::isfinite(p[i])) ++r->nonfinite;
    }
    for (int i = 0; i < 4; ++i) {
        if (!(rgba[i] >= 0.0f && rgba[i] <= 1.0f)) ++r->nonfinite;
    }
    const float cross = (p[2] - p[0]) * (p[5] - p[1]) - (p[3] - p[1]) * (p[4] - p[0]);
    if (!(cross < 0)) ++r->bad_winding;
    for (int i = 0; i < 6; i += 2) {  // a bit beyond the screen is fine (the clipped horizon), far away is a bug
        if (p[i] < -0.3f * r->w || p[i] > 1.3f * r->w || p[i + 1] < -0.3f * r->h || p[i + 1] > 1.3f * r->h) ++r->tri_far;
    }
}
static void RecText(void* u, float x, float y, const char* s, const float rgba[4], float px) {
    auto* r = static_cast<Rec*>(u);
    ++r->texts;
    r->strs.push_back(s);
    if (!std::isfinite(x) || !std::isfinite(y) || !(px >= 1.0f) || !std::isfinite(rgba[0])) ++r->nonfinite;
    const float tw = static_cast<float>(std::strlen(s)) * 6.0f * px, th = 7.0f * px;
    if (x < 0 || y < 0 || x + tw > r->w || y + th > r->h) ++r->text_out;
}
static Rec Draw(const State& s, double t, float w, float h) {
    Rec r;
    r.w = w, r.h = h;
    Canvas c;
    c.user = &r, c.tri = RecTri, c.text = RecText, c.w = w, c.h = h;
    const DrawStats st = DrawHud(c, s, t);
    CHECK(st.tris == r.tris);
    CHECK(st.texts == r.texts);
    return r;
}

static void TestMaths() {
    CHECK(Near(Wrap360(-10), 350) && Near(Wrap360(370), 10) && Near(Wrap180(190), -170) && Near(Wrap180(-190), 170));
    // roll + = right wing down: the right end of the horizon goes up (screen y is down, so negative)
    Vec2 d = HorizonDir(90);
    CHECK(Near(d.x, 0) && Near(d.y, -1));
    Vec2 n = HorizonDown(0);
    CHECK(Near(n.x, 0) && Near(n.y, 1));
    n = HorizonDown(90);
    CHECK(Near(n.x, 1) && Near(n.y, 0));  // the ground has turned to the right
    Vec2 r = RollVec(90, 100, 0);
    CHECK(Near(r.x, 0) && Near(r.y, -100));
    Vec2 r2 = RollVec(37, 5, 9);
    CHECK(Near(r2.x * r2.x + r2.y * r2.y, 25 + 81, 1e-2f));

    const float f = FocalPx(1080, 90);
    CHECK(Near(f, 540, 0.01f));
    float off;
    CHECK(PitchOffsetPx(0, 0, f, &off) && Near(off, 0));
    CHECK(PitchOffsetPx(10, 0, f, &off) && off > 0);   // looking up: the horizon is below the centre
    CHECK(PitchOffsetPx(0, 10, f, &off) && off < 0);   // a +10 rung is above the centre when level
    CHECK(PitchOffsetPx(-20, 0, f, &off) && off < 0);  // looking down: the horizon is above
    CHECK(!PitchOffsetPx(0, 85, f, &off));

    float t0, t1;
    CHECK(ClipLineToCircle({0, 0}, {1, 0}, 100, {0, 0}, 40, &t0, &t1) && Near(t0, -40) && Near(t1, 40));
    CHECK(!ClipLineToCircle({0, 100}, {1, 0}, 100, {0, 0}, 40, &t0, &t1));
    CHECK(ClipLineToCircle({0, 0}, {1, 0}, 10, {0, 0}, 40, &t0, &t1) && Near(t0, -10) && Near(t1, 10));

    float rungs[40];
    const int n0 = LadderRungs(0, f, 300, 10, rungs, 40);
    CHECK(n0 > 0);
    for (int i = 0; i < n0; ++i) CHECK(rungs[i] != 0 && std::fmod(rungs[i], 10.0f) == 0);
    CHECK(LadderRungs(0, f, 300, 10, rungs, 3) == 3);

    Tick ticks[64];
    int nt = TapeTicks(103, 10, 5, 60, 2.0f, ticks, 64);
    CHECK(nt >= 12 && nt <= 13);
    for (int i = 0; i < nt; ++i) {
        CHECK(Near(ticks[i].offset, (ticks[i].value - 103) * 2.0f));
        CHECK(ticks[i].major == (static_cast<int>(std::lround(ticks[i].value / 10)) % 5 == 0));
    }
    nt = TapeTicks(-3, 5, 5, 20, 1, ticks, 64);  // negative values: major on multiples of 25
    for (int i = 0; i < nt; ++i) CHECK(ticks[i].major == (std::fmod(ticks[i].value, 25.0f) == 0));
    CHECK(TapeTicks(0, 0, 5, 10, 1, ticks, 64) == 0);

    char b[32];
    HeadingLabel(0, b, sizeof b);
    CHECK(!std::strcmp(b, "N"));
    HeadingLabel(360, b, sizeof b);
    CHECK(!std::strcmp(b, "N"));
    HeadingLabel(-90, b, sizeof b);
    CHECK(!std::strcmp(b, "W"));
    HeadingLabel(135, b, sizeof b);
    CHECK(!std::strcmp(b, "SE"));
    HeadingLabel(30, b, sizeof b);
    CHECK(!std::strcmp(b, "030"));
    FormatRange(-1, b, sizeof b);
    CHECK(!std::strcmp(b, "---"));
    FormatRange(NAN, b, sizeof b);
    CHECK(!std::strcmp(b, "---"));
    FormatRange(123.4f, b, sizeof b);
    CHECK(!std::strcmp(b, "123 M"));
    FormatRange(1530, b, sizeof b);
    CHECK(!std::strcmp(b, "1.5 KM"));
    FormatTime(75.4f, b, sizeof b);
    CHECK(!std::strcmp(b, "01:15"));
    FormatTime(3725, b, sizeof b);
    CHECK(!std::strcmp(b, "1:02:05"));
    FormatTime(-4, b, sizeof b);
    CHECK(!std::strcmp(b, "00:00"));
    CHECK(SignalBars(0, 5) == 0 && SignalBars(0.01f, 5) == 1 && SignalBars(0.5f, 5) == 3 && SignalBars(1, 5) == 5 && SignalBars(2, 5) == 5);
    CHECK(BlinkOn(0.1, 1.0, 0.6) && !BlinkOn(0.8, 1.0, 0.6) && BlinkOn(-0.9, 1.0, 0.6));
    for (uint32_t i = 0; i < 1000; ++i) {
        const float h = Hash01(i);
        CHECK(h >= 0 && h < 1);
    }

    // flight path vector
    Vec2 fp;
    const float fwd[3] = {0, 0, -10};  // yaw 0 = north = -Z
    CHECK(FlightPathOffset(0, 0, 0, fwd, f, &fp) && Near(fp.x, 0) && Near(fp.y, 0));
    const float fwd_up[3] = {0, 3, -10};
    CHECK(FlightPathOffset(0, 0, 0, fwd_up, f, &fp) && fp.y < 0);  // climbing: above the centre
    const float east[3] = {3, 0, -10};
    CHECK(FlightPathOffset(0, 0, 0, east, f, &fp) && fp.x > 0);    // drifting east while facing north: right of the centre
    CHECK(!FlightPathOffset(90, 0, 0, fwd, f, &fp));               // facing east, flying north: 90 degrees off axis
    const float still[3] = {0, 0, 0.5f};
    CHECK(!FlightPathOffset(0, 0, 0, still, f, &fp));
    const float back[3] = {0, 0, 10};
    CHECK(!FlightPathOffset(0, 0, 0, back, f, &fp));
    CHECK(FlightPathOffset(0, 0, 90, east, f, &fp) && Near(fp.x, 0, 1e-2f) && fp.y < 0);  // rolled 90: "right" is up on screen

    // the layout keeps its parts apart and on screen for many aspect ratios
    const float sizes[][2] = {{1920, 1080}, {1280, 720}, {2560, 1080}, {1024, 768}, {3840, 2160}, {800, 600}, {640, 360}};
    for (const auto& sz : sizes) {
        const Layout L = MakeLayout(sz[0], sz[1]);
        CHECK(L.u >= 1 && L.m > L.u && L.line >= 1.5f);
        CHECK(L.cx - L.tape_in - 6 * 5 * L.m > 0);  // speed readout box inside the screen
        CHECK(L.cx + L.tape_in + 6 * 5 * L.m < L.w);
        CHECK(L.cy - L.tape_h * 0.5f - 10 * L.u > 0 && L.cy + L.tape_h * 0.5f + 12 * L.u < L.h);
        CHECK(L.ladder_r < L.tape_in);  // the ladder does not run into the tapes
    }
}

static void TestGrammar() {
    HudCmd c;
    std::string err;
    CHECK(ParseHudCmd({"fpv", "hud"}, &c, &err) && c.kind == HudCmd::Status);
    CHECK(ParseHudCmd({"fpv", "hud", "status"}, &c, &err) && c.kind == HudCmd::Status);
    CHECK(ParseHudCmd({"fpv", "hud", "demo", "on"}, &c, &err) && c.kind == HudCmd::DemoOn);
    CHECK(ParseHudCmd({"fpv", "hud", "demo", "off"}, &c, &err) && c.kind == HudCmd::DemoOff);
    CHECK(ParseHudCmd({"fpv", "hud", "demo", "run"}, &c, &err) && c.kind == HudCmd::DemoRun);
    CHECK(ParseHudCmd({"fpv", "hud", "demo", "t", "12.5"}, &c, &err) && c.kind == HudCmd::DemoTime && Near(c.t, 12.5f));
    CHECK(!ParseHudCmd({"fpv", "hud", "demo", "t", "-1"}, &c, &err) && !err.empty());
    CHECK(!ParseHudCmd({"fpv", "hud", "demo", "t", "x"}, &c, &err));
    CHECK(!ParseHudCmd({"fpv", "hud", "demo", "t"}, &c, &err));
    CHECK(ParseHudCmd({"fpv", "hud", "demo", "mode", "kamikaze"}, &c, &err) && c.mode == static_cast<int>(FlyMode::Kamikaze));
    CHECK(ParseHudCmd({"fpv", "hud", "demo", "mode", "auto"}, &c, &err) && c.mode == -1);
    CHECK(!ParseHudCmd({"fpv", "hud", "demo", "mode", "zzz"}, &c, &err));
    CHECK(!ParseHudCmd({"fpv", "hud", "demo"}, &c, &err));
    CHECK(!ParseHudCmd({"fpv", "probe"}, &c, &err));
}

static void TestDemo() {
    bool saw[3] = {false, false, false}, saw_fire = false, saw_nohit = false, saw_lowsig = false;
    float max_roll = 0;
    for (double t = 0; t < 400; t += 0.37) {
        State s;
        DemoState(t, -1, &s);
        CHECK(s.active);
        for (float v : {s.yaw_deg, s.pitch_deg, s.roll_deg, s.vel[0], s.vel[1], s.vel[2], s.pos[1], s.alt_agl, s.aim_range, s.home_dist}) CHECK(std::isfinite(v));
        CHECK(s.yaw_deg >= 0 && s.yaw_deg < 360);
        CHECK(std::fabs(s.pitch_deg) < 30 && std::fabs(s.roll_deg) <= 38.5f);
        CHECK(s.health >= 0 && s.health <= 1 && s.signal >= 0 && s.signal <= 1 && s.battery >= 0 && s.battery <= 1);
        CHECK(s.alt_agl > 0);
        saw[static_cast<int>(s.mode)] = true;
        saw_fire |= s.weapon == WeaponState::Firing;
        saw_nohit |= s.aim_range < 0;
        saw_lowsig |= s.signal < 0.2f;
        max_roll = std::fmax(max_roll, std::fabs(s.roll_deg));
        if (s.mode == FlyMode::Kamikaze) CHECK(s.weapon == WeaponState::None);
    }
    CHECK(saw[0] && saw[1] && saw[2] && saw_fire && saw_nohit && saw_lowsig && max_roll > 30);
    State a, b;
    DemoState(7.5, 1, &a);
    DemoState(7.5, 1, &b);
    CHECK(std::memcmp(&a, &b, sizeof a) == 0 && a.mode == FlyMode::Hold);
}

static void TestRender() {
    const float sizes[][2] = {{1920, 1080}, {1280, 720}, {2560, 1080}, {1024, 768}, {3840, 2160}, {800, 600}};
    int worst_tris = 0;
    for (const auto& sz : sizes) {
        for (double t = 0; t < 130; t += 1.3) {
            State s;
            DemoState(t, -1, &s);
            Rec r = Draw(s, t, sz[0], sz[1]);
            if (r.nonfinite || r.bad_winding || r.tri_far) std::printf("t=%.1f %gx%g nonfinite %d winding %d far %d\n", t, sz[0], sz[1], r.nonfinite, r.bad_winding, r.tri_far);
            CHECK(r.nonfinite == 0 && r.bad_winding == 0 && r.tri_far == 0);
            CHECK(r.text_out == 0);
            CHECK(r.tris > 300 && r.texts > 8);
            CHECK(r.Has("REC") && r.Has("KMH") && r.Has("RNG") && r.Has("LINK") && r.Has("BAT") && r.Has("HP"));
            CHECK(r.Has(ModeName(s.mode)) && r.Has(WeaponName(s.mode, s.weapon)));
            worst_tris = std::max(worst_tris, r.tris);
        }
    }
    std::printf("worst triangle count per frame: %d\n", worst_tris);
    CHECK(worst_tris < 20000);  // the engine's primitive pass draws this every frame

    State s;
    DemoState(20, 0, &s);
    CHECK(Draw(s, 20, 1920, 1080).tris == Draw(s, 20, 1920, 1080).tris);  // deterministic

    DemoState(30, static_cast<int>(FlyMode::Kamikaze), &s);
    Rec r = Draw(s, 30, 1920, 1080);
    CHECK(r.Has("KAMIKAZE") && r.Has("DET ARMED"));
    DemoState(1, static_cast<int>(FlyMode::Hold), &s);
    s.weapon = WeaponState::Firing;
    CHECK(Draw(s, 1, 1920, 1080).Has("GUN FIRING"));
    s.aim_range = -1;
    CHECK(Draw(s, 1, 1920, 1080).Has("RNG ---"));
    s.signal = 0, s.battery = 0.05f, s.health = 0.1f;
    r = Draw(s, 0.1, 1920, 1080);  // blink phase on
    CHECK(r.Has("SIGNAL LOST") && r.Has("LOW BATTERY") && r.Has("CRITICAL DAMAGE"));
    s.alt_agl = -1;
    CHECK(Draw(s, 0.1, 1920, 1080).Has("MSL M"));
    s.alt_agl = 12;
    CHECK(Draw(s, 0.1, 1920, 1080).Has("AGL M"));

    // hostile states: nothing may produce non-finite output
    State bad;
    bad.pos[0] = NAN, bad.pos[1] = INFINITY, bad.yaw_deg = NAN, bad.pitch_deg = 1e9f, bad.roll_deg = -INFINITY, bad.fov_deg = NAN;
    bad.vel[0] = 1e30f, bad.vel[1] = NAN, bad.alt_agl = NAN, bad.aim_range = INFINITY, bad.health = -3, bad.signal = 7, bad.battery = NAN;
    bad.rec_s = 1e12f;
    r = Draw(bad, 5, 1920, 1080);
    CHECK(r.nonfinite == 0 && r.bad_winding == 0 && r.tris > 100);
    State ext;
    ext.pitch_deg = 90, ext.roll_deg = 180, ext.vel[2] = -300, ext.fov_deg = 150;
    r = Draw(ext, 3, 1920, 1080);
    CHECK(r.nonfinite == 0 && r.bad_winding == 0);
    ext.pitch_deg = -90, ext.roll_deg = -179.9f, ext.fov_deg = 5;
    r = Draw(ext, 3, 1920, 1080);
    CHECK(r.nonfinite == 0 && r.bad_winding == 0);

    Canvas none;
    CHECK(DrawHud(none, State{}, 0).tris == 0);  // no tri callback: no-op
    Canvas tiny;
    Rec rr;
    tiny.user = &rr, tiny.tri = RecTri, tiny.text = RecText, tiny.w = 10, tiny.h = 10;
    CHECK(DrawHud(tiny, State{}, 0).tris == 0);  // absurd size: no-op
    Rec r3;
    r3.w = 1920, r3.h = 1080;
    Canvas nt;
    nt.user = &r3, nt.tri = RecTri, nt.w = 1920, nt.h = 1080;
    CHECK(DrawHud(nt, State{}, 0).texts == 0 && r3.tris > 100);  // text callback is optional
}

// --- software preview: `fpv_hud_test --ppm FILE W H T MODE` rasterises one frame (text as outlined boxes) to a binary PPM ---------
struct Img {
    int w, h;
    std::vector<float> px;  // rgb
    Img(int ww, int hh) : w(ww), h(hh), px(static_cast<size_t>(ww) * hh * 3, 0.0f) {}
    void Blend(int x, int y, const float c[4]) {
        if (x < 0 || y < 0 || x >= w || y >= h) return;
        float* p = &px[(static_cast<size_t>(y) * w + x) * 3];
        for (int i = 0; i < 3; ++i) p[i] = p[i] * (1 - c[3]) + c[i] * c[3];
    }
};
static void RastTri(void* u, const float t[6], const float rgba[4]) {
    auto* im = static_cast<Img*>(u);
    const float minx = std::min({t[0], t[2], t[4]}), maxx = std::max({t[0], t[2], t[4]});
    const float miny = std::min({t[1], t[3], t[5]}), maxy = std::max({t[1], t[3], t[5]});
    for (int y = std::max(0, static_cast<int>(miny)); y <= std::min(im->h - 1, static_cast<int>(maxy)); ++y) {
        for (int x = std::max(0, static_cast<int>(minx)); x <= std::min(im->w - 1, static_cast<int>(maxx)); ++x) {
            const float px = static_cast<float>(x) + 0.5f, py = static_cast<float>(y) + 0.5f;
            auto e = [&](int a, int b) { return (t[b * 2] - t[a * 2]) * (py - t[a * 2 + 1]) - (t[b * 2 + 1] - t[a * 2 + 1]) * (px - t[a * 2]); };
            const float e0 = e(0, 1), e1 = e(1, 2), e2 = e(2, 0);
            if ((e0 <= 0 && e1 <= 0 && e2 <= 0) || (e0 >= 0 && e1 >= 0 && e2 >= 0)) im->Blend(x, y, rgba);
        }
    }
}
static void RastText(void* u, float x, float y, const char* s, const float rgba[4], float px) {
    auto* im = static_cast<Img*>(u);
    float c[4] = {rgba[0], rgba[1], rgba[2], rgba[3] * 0.55f};
    for (const char* q = s; *q; ++q) {
        if (*q == ' ') continue;
        const float gx = x + static_cast<float>(q - s) * 6 * px;
        for (int yy = static_cast<int>(y + px); yy < static_cast<int>(y + 6 * px); ++yy) {
            for (int xx = static_cast<int>(gx + px); xx < static_cast<int>(gx + 4 * px); ++xx) im->Blend(xx, yy, c);
        }
    }
}
static int RenderPpm(const char* file, int w, int h, double t, int mode) {
    Img im(w, h);
    // a dull "ground / sky" backdrop so the horizon reads
    State s;
    DemoState(t, mode, &s);
    for (int y = 0; y < h; ++y) {
        for (int x = 0; x < w; ++x) {
            const float v = static_cast<float>(y) / static_cast<float>(h);
            float* p = &im.px[(static_cast<size_t>(y) * w + x) * 3];
            p[0] = 0.25f + 0.1f * v, p[1] = 0.35f + 0.05f * v, p[2] = 0.45f - 0.2f * v;
        }
    }
    Canvas c;
    c.user = &im, c.tri = RastTri, c.text = RastText, c.w = static_cast<float>(w), c.h = static_cast<float>(h);
    const DrawStats st = DrawHud(c, s, t);
    std::printf("%s: %d tris, %d texts, mode %d roll %.1f pitch %.1f yaw %.1f\n", file, st.tris, st.texts, static_cast<int>(s.mode), s.roll_deg, s.pitch_deg, s.yaw_deg);
    FILE* f = nullptr;
    if (fopen_s(&f, file, "wb") || !f) return 1;
    std::fprintf(f, "P6\n%d %d\n255\n", w, h);
    for (float v : im.px) std::fputc(static_cast<int>(Clamp(v, 0.0f, 1.0f) * 255.0f + 0.5f), f);
    std::fclose(f);
    return 0;
}

int main(int argc, char** argv) {
    if (argc >= 7 && !std::strcmp(argv[1], "--ppm")) return RenderPpm(argv[2], std::atoi(argv[3]), std::atoi(argv[4]), std::atof(argv[5]), std::atoi(argv[6]));
    TestMaths();
    TestGrammar();
    TestDemo();
    TestRender();
    std::printf("fpv_hud_test: %d checks, %d failed\n", g_checks, g_fail);
    return g_fail ? 1 : 0;
}
