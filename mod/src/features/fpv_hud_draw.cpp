// FPV HUD renderer: artificial horizon with pitch ladder and roll scale, heading / speed / altitude tapes, reticle with range, flight path
// vector, REC / mode / link / battery / health / weapon readouts, warnings, and a tint + vignette + scanline + noise layer.
// Maths and layout: features/fpv_hud_math.h. Nothing here touches the game; see features/fpv_hud_draw.h.
#include "features/fpv_hud_draw.h"

#include <cmath>
#include <cstdio>
#include <cstring>

#include "features/fpv_hud_math.h"

namespace jc3mod::fpv_hud {
namespace {

using features::fpv::FlyMode;
using features::fpv::State;
using features::fpv::WeaponState;

struct Col {
    float c[4];
    Col A(float a) const { return {{c[0], c[1], c[2], c[3] * a}}; }
};
constexpr Col kMain{{0.55f, 1.0f, 0.78f, 0.95f}};
constexpr Col kDim{{0.55f, 1.0f, 0.78f, 0.45f}};
constexpr Col kWarn{{1.0f, 0.78f, 0.2f, 0.95f}};
constexpr Col kAlert{{1.0f, 0.25f, 0.2f, 0.95f}};
constexpr Col kPanel{{0.0f, 0.05f, 0.04f, 0.5f}};
constexpr Col kBlack{{0.0f, 0.0f, 0.0f, 1.0f}};
constexpr Col kWhite{{1.0f, 1.0f, 1.0f, 1.0f}};
constexpr Col kTint{{0.1f, 0.9f, 0.5f, 0.035f}};

class Ctx {
public:
    Ctx(const Canvas& c, const Layout& l) : cv(c), L(l) {}
    const Canvas& cv;
    const Layout& L;
    DrawStats st;

    void Tri(float ax, float ay, float bx, float by, float cx, float cy, const Col& col) {
        if (!cv.tri) return;
        const float p[6] = {ax, ay, bx, by, cx, cy};
        for (float v : p) {
            if (!std::isfinite(v) || std::fabs(v) > 1e5f) return;
        }
        const float cross = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        if (std::fabs(cross) < 1e-6f) return;
        if (cross < 0) {  // coords.cpp's Rect() winding (tl, bl, tr in y-down pixels) has a negative cross product
            cv.tri(cv.user, p, col.c);
        } else {
            const float q[6] = {ax, ay, cx, cy, bx, by};
            cv.tri(cv.user, q, col.c);
        }
        ++st.tris;
    }
    void Rect(float x0, float y0, float x1, float y1, const Col& col) {
        Tri(x0, y0, x0, y1, x1, y0, col);
        Tri(x1, y0, x0, y1, x1, y1, col);
    }
    void Line(float x0, float y0, float x1, float y1, float t, const Col& col) {
        const float dx = x1 - x0, dy = y1 - y0, l = std::sqrt(dx * dx + dy * dy);
        if (!(l > 1e-4f)) return;
        const float nx = -dy / l * t * 0.5f, ny = dx / l * t * 0.5f;
        Tri(x0 + nx, y0 + ny, x0 - nx, y0 - ny, x1 - nx, y1 - ny, col);
        Tri(x0 + nx, y0 + ny, x1 - nx, y1 - ny, x1 + nx, y1 + ny, col);
    }
    void Frame(float x0, float y0, float x1, float y1, float t, const Col& col) {
        Rect(x0, y0, x1, y0 + t, col);
        Rect(x0, y1 - t, x1, y1, col);
        Rect(x0, y0 + t, x0 + t, y1 - t, col);
        Rect(x1 - t, y0 + t, x1, y1 - t, col);
    }
    void Disc(float cx, float cy, float r, const Col& col, int segs = 16) {
        for (int i = 0; i < segs; ++i) {
            const float a0 = 2 * kPi * static_cast<float>(i) / static_cast<float>(segs);
            const float a1 = 2 * kPi * static_cast<float>(i + 1) / static_cast<float>(segs);
            Tri(cx, cy, cx + r * std::cos(a0), cy + r * std::sin(a0), cx + r * std::cos(a1), cy + r * std::sin(a1), col);
        }
    }
    // Arc of the circle (cx, cy, r) from angle a0 to a1 (radians, 0 = up, clockwise), as a polyline.
    void Arc(float cx, float cy, float r, float a0, float a1, float t, const Col& col, int segs = 24) {
        for (int i = 0; i < segs; ++i) {
            const float s0 = a0 + (a1 - a0) * static_cast<float>(i) / static_cast<float>(segs);
            const float s1 = a0 + (a1 - a0) * static_cast<float>(i + 1) / static_cast<float>(segs);
            Line(cx + r * std::sin(s0), cy - r * std::cos(s0), cx + r * std::sin(s1), cy - r * std::cos(s1), t, col);
        }
    }
    static float TextW(const char* s, float px) { return std::max(0.0f, static_cast<float>(std::strlen(s)) * 6.0f * px - px); }
    void Text(float x, float y, const char* s, const Col& col, float px) {
        if (!cv.text || !*s) return;
        cv.text(cv.user, std::round(x), std::round(y), s, col.c, px);
        ++st.texts;
    }
    void TextC(float cx, float y, const char* s, const Col& col, float px) { Text(cx - TextW(s, px) * 0.5f, y, s, col, px); }
    void TextR(float xr, float y, const char* s, const Col& col, float px) { Text(xr - TextW(s, px), y, s, col, px); }
};

// Horizontal-ish line from parameter ta to tb along (p, d), drawn in short pieces so the alpha can fade with |t| / fade_r.
void FadeLine(Ctx& g, Vec2 p, Vec2 d, float ta, float tb, float thick, const Col& col, float fade_r) {
    if (!(tb > ta)) return;
    const int n = std::max(1, static_cast<int>(std::ceil((tb - ta) / (0.05f * g.L.h))));
    for (int i = 0; i < n; ++i) {
        const float a = ta + (tb - ta) * static_cast<float>(i) / static_cast<float>(n);
        const float b = ta + (tb - ta) * static_cast<float>(i + 1) / static_cast<float>(n);
        const float mid = std::fabs(0.5f * (a + b)) / fade_r;
        const float al = Clamp01(1.0f - mid * mid);
        if (al < 0.03f) continue;
        g.Line(p.x + d.x * a, p.y + d.y * a, p.x + d.x * b, p.y + d.y * b, thick, col.A(al));
    }
}

void Backdrop(Ctx& g, double t) {
    const Layout& L = g.L;
    g.Rect(0, 0, L.w, L.h, kTint);
    // vignette: stacked edge bands (corners get darker where they overlap)
    const float step = 0.012f * L.h;
    for (int i = 0; i < 10; ++i) {
        const float b = step * static_cast<float>(i + 1);
        const Col v = kBlack.A(0.05f);
        g.Rect(0, 0, L.w, b, v);
        g.Rect(0, L.h - b, L.w, L.h, v);
        g.Rect(0, 0, b, L.h, v);
        g.Rect(L.w - b, 0, L.w, L.h, v);
    }
    // scanlines, slowly crawling, and one faint rolling band
    const float sp = 3.0f * L.u;
    const float off = std::fmod(static_cast<float>(t) * 18.0f, sp);
    for (float y = off; y < L.h; y += sp) g.Rect(0, y, L.w, y + L.u, kBlack.A(0.10f));
    const float band_h = 0.09f * L.h;
    const float by = std::fmod(static_cast<float>(t) * 0.14f * L.h, L.h + band_h) - band_h;
    g.Rect(0, by, L.w, by + band_h, kWhite.A(0.018f));
}

void Brackets(Ctx& g) {
    const Layout& L = g.L;
    const float m = L.margin * 0.55f, a = 0.045f * L.h, t = L.line * 1.5f;
    const float xl = m, xr = L.w - m, yt = m, yb = L.h - m;
    g.Rect(xl, yt, xl + a, yt + t, kDim);
    g.Rect(xl, yt, xl + t, yt + a, kDim);
    g.Rect(xr - a, yt, xr, yt + t, kDim);
    g.Rect(xr - t, yt, xr, yt + a, kDim);
    g.Rect(xl, yb - t, xl + a, yb, kDim);
    g.Rect(xl, yb - a, xl + t, yb, kDim);
    g.Rect(xr - a, yb - t, xr, yb, kDim);
    g.Rect(xr - t, yb - a, xr, yb, kDim);
}

void Horizon(Ctx& g, const State& s) {
    const Layout& L = g.L;
    const Vec2 c{L.cx, L.cy};
    const float focal = FocalPx(L.h, s.fov_deg);
    const Vec2 D = HorizonDir(s.roll_deg), N = HorizonDown(s.roll_deg);
    const float th = L.line;

    float off;
    if (PitchOffsetPx(s.pitch_deg, 0.0f, focal, &off)) {
        const Vec2 P{c.x + N.x * off, c.y + N.y * off};
        const float R = 0.70f * L.h, gap = 0.075f * L.h;
        float t0, t1;
        if (ClipLineToCircle(P, D, R, c, R, &t0, &t1)) {
            FadeLine(g, P, D, t0, std::min(t1, -gap), th * 1.25f, kMain, R);
            FadeLine(g, P, D, std::max(t0, gap), t1, th * 1.25f, kMain, R);
            // hatching on the ground side
            const float hs = 0.03f * L.h, hl = 0.012f * L.h;
            for (float tt = std::ceil(t0 / hs) * hs; tt <= t1; tt += hs) {
                if (std::fabs(tt) < gap || std::fabs(tt) > 0.45f * L.h) continue;
                g.Line(P.x + D.x * tt, P.y + D.y * tt, P.x + D.x * tt + N.x * hl, P.y + D.y * tt + N.y * hl, th, kMain.A(0.55f));
            }
        }
    }

    // pitch ladder
    float rungs[40];
    const float rr = L.ladder_r * 1.05f;
    const int n = LadderRungs(s.pitch_deg, focal, rr, 10.0f, rungs, 40);
    for (int i = 0; i < n; ++i) {
        const float e = rungs[i];
        PitchOffsetPx(s.pitch_deg, e, focal, &off);
        const float fade = Clamp01(1.0f - std::pow(std::fabs(off) / rr, 3.0f));
        if (fade < 0.05f) continue;
        const Vec2 P{c.x + N.x * off, c.y + N.y * off};
        const float in = 0.03f * L.h, len = 0.075f * L.h, tick = 0.014f * L.h * (e > 0 ? 1.0f : -1.0f);
        const Col col = kMain.A(fade);
        char lab[8];
        snprintf(lab, sizeof lab, "%d", static_cast<int>(std::fabs(e)));
        for (int side = -1; side <= 1; side += 2) {
            const float sf = static_cast<float>(side);
            const float a = sf * in, b = sf * (in + len);
            if (e > 0) {
                g.Line(P.x + D.x * a, P.y + D.y * a, P.x + D.x * b, P.y + D.y * b, th, col);
            } else {  // negative rungs dashed
                const float m1 = a + (b - a) * 0.45f, m2 = a + (b - a) * 0.55f;
                g.Line(P.x + D.x * a, P.y + D.y * a, P.x + D.x * m1, P.y + D.y * m1, th, col);
                g.Line(P.x + D.x * m2, P.y + D.y * m2, P.x + D.x * b, P.y + D.y * b, th, col);
            }
            g.Line(P.x + D.x * b, P.y + D.y * b, P.x + D.x * b + N.x * tick, P.y + D.y * b + N.y * tick, th, col);
            const float lx = P.x + D.x * (b + sf * (3.0f * L.u + Ctx::TextW(lab, L.u) * 0.5f));
            const float ly = P.y + D.y * (b + sf * (3.0f * L.u + Ctx::TextW(lab, L.u) * 0.5f));
            g.TextC(lx, ly - 3.5f * L.u, lab, col, L.u);
        }
    }

    // roll scale: fixed ticks, a sky pointer that follows the horizon
    const float R = L.ladder_r * 1.12f;
    g.Arc(c.x, c.y, R, -60.0f * kDeg, 60.0f * kDeg, th, kDim);
    static const int kTicks[] = {-60, -45, -30, -20, -10, 0, 10, 20, 30, 45, 60};
    for (int a : kTicks) {
        const float ar = static_cast<float>(a) * kDeg;
        const float l = (a % 30 == 0) ? 0.022f * L.h : 0.012f * L.h;
        g.Line(c.x + R * std::sin(ar), c.y - R * std::cos(ar), c.x + (R + l) * std::sin(ar), c.y - (R + l) * std::cos(ar), th, kDim);
    }
    {
        const float a = -Clamp(s.roll_deg, -75.0f, 75.0f) * kDeg;
        const Vec2 dir{std::sin(a), -std::cos(a)}, perp{std::cos(a), std::sin(a)};
        const float r0 = R - 3.0f * L.u, r1 = r0 - 0.022f * L.h, hw = 0.011f * L.h;
        g.Tri(c.x + dir.x * r0, c.y + dir.y * r0, c.x + dir.x * r1 + perp.x * hw, c.y + dir.y * r1 + perp.y * hw,
              c.x + dir.x * r1 - perp.x * hw, c.y + dir.y * r1 - perp.y * hw, kMain);
        const float z0 = R + 0.026f * L.h, z1 = R + 3.0f * L.u;  // fixed zero mark above the arc, pointing in
        g.Tri(c.x, c.y - z1, c.x - hw, c.y - z0, c.x + hw, c.y - z0, kWhite.A(0.9f));
    }

    // flight path vector
    Vec2 fp;
    if (FlightPathOffset(s.yaw_deg, s.pitch_deg, s.roll_deg, s.vel, focal, &fp) && std::hypot(fp.x, fp.y) < 0.42f * L.h) {
        const float x = c.x + fp.x, y = c.y + fp.y, r = 0.009f * L.h, w = 0.016f * L.h;
        // ring as a polygon of lines
        for (int i = 0; i < 14; ++i) {
            const float a0 = 2 * kPi * static_cast<float>(i) / 14.0f, a1 = 2 * kPi * static_cast<float>(i + 1) / 14.0f;
            g.Line(x + r * std::cos(a0), y + r * std::sin(a0), x + r * std::cos(a1), y + r * std::sin(a1), th, kMain);
        }
        g.Line(x + D.x * r, y + D.y * r, x + D.x * (r + w), y + D.y * (r + w), th, kMain);
        g.Line(x - D.x * r, y - D.y * r, x - D.x * (r + w), y - D.y * (r + w), th, kMain);
        g.Line(x - N.x * r, y - N.y * r, x - N.x * (r + w * 0.7f), y - N.y * (r + w * 0.7f), th, kMain);
    }
}

void Reticle(Ctx& g, const State& s, double t) {
    const Layout& L = g.L;
    const float cx = L.cx, cy = L.cy, th = L.line;
    const bool kami = s.mode == FlyMode::Kamikaze;
    const bool firing = s.weapon == WeaponState::Firing;
    const Col col = (kami || firing) ? kAlert : kMain;
    const float r0 = 0.010f * L.h, r1 = 0.026f * L.h;
    g.Disc(cx, cy, std::max(1.5f, L.u * 0.9f), col, 10);
    g.Line(cx - r1, cy, cx - r0, cy, th * 1.2f, col);
    g.Line(cx + r0, cy, cx + r1, cy, th * 1.2f, col);
    g.Line(cx, cy + r0, cx, cy + r1, th * 1.2f, col);
    if (kami) {  // diamond + blinking
        const float d = 0.040f * L.h;
        if (BlinkOn(t, 0.5, 0.7)) {
            g.Line(cx, cy - d, cx + d, cy, th, col);
            g.Line(cx + d, cy, cx, cy + d, th, col);
            g.Line(cx, cy + d, cx - d, cy, th, col);
            g.Line(cx - d, cy, cx, cy - d, th, col);
        }
    } else if (firing) {  // muzzle flicker ring
        const float rr = (0.034f + 0.006f * Hash01(static_cast<uint32_t>(t * 30.0))) * L.h;
        g.Arc(cx, cy, rr, 0.0f, 2 * kPi, th, col.A(0.8f), 20);
    } else {
        const float b = 0.036f * L.h, a = 0.012f * L.h;  // aiming brackets
        const Col bc = kMain.A(0.55f);
        for (int sx = -1; sx <= 1; sx += 2) {
            for (int sy = -1; sy <= 1; sy += 2) {
                const float x = cx + static_cast<float>(sx) * b, y = cy + static_cast<float>(sy) * b;
                g.Line(x, y, x - static_cast<float>(sx) * a, y, th, bc);
                g.Line(x, y, x, y - static_cast<float>(sy) * a, th, bc);
            }
        }
    }
    char rb[24], line[40];
    FormatRange(s.aim_range, rb, sizeof rb);
    snprintf(line, sizeof line, "RNG %s", rb);
    g.TextC(cx, cy + 0.052f * L.h, line, s.aim_range >= 0 ? col : kDim, L.u + 0.0f);
}

// Vertical tape (speed / altitude): spine at x, ticks and labels on the side `dir` (-1 left, +1 right); the readout box sits on the spine.
void VTape(Ctx& g, float x, int dir, float value, float minor, int major_every, float half_span, const char* title,
           const char* sub, const char* readout, const Col& col) {
    const Layout& L = g.L;
    const float H = L.tape_h, cy = L.cy, ppu = (H * 0.5f) / half_span, th = L.line, d = static_cast<float>(dir);
    g.Line(x, cy - H * 0.5f, x, cy + H * 0.5f, th, kDim);
    Tick ticks[64];
    const int n = TapeTicks(value, minor, major_every, half_span, ppu, ticks, 64);
    for (int i = 0; i < n; ++i) {
        const float y = cy - ticks[i].offset;
        const float e = std::fabs(ticks[i].offset) / (H * 0.5f);
        const float al = Clamp01(1.0f - std::pow(e, 2.5f));
        if (al < 0.05f) continue;
        const float len = (ticks[i].major ? 0.016f : 0.008f) * L.h;
        g.Line(x, y, x + d * len, y, th, col.A(al));
        if (ticks[i].major) {
            char lab[16];
            snprintf(lab, sizeof lab, "%d", static_cast<int>(std::lround(ticks[i].value)));
            const float tx = x + d * (len + 3.0f * L.u);
            if (dir < 0) g.TextR(tx, y - 3.5f * L.u, lab, col.A(al), L.u);
            else g.Text(tx, y - 3.5f * L.u, lab, col.A(al), L.u);
        }
    }
    // readout box + pointer
    const float bh = 7.0f * L.m + 6.0f * L.u, bw = 6.0f * 5.0f * L.m;
    const float x0 = dir < 0 ? x - bw : x, x1 = dir < 0 ? x : x + bw;
    g.Rect(x0, cy - bh * 0.5f, x1, cy + bh * 0.5f, kPanel.A(1.4f));
    g.Frame(x0, cy - bh * 0.5f, x1, cy + bh * 0.5f, th, col);
    g.Tri(x, cy, x - d * 0.012f * L.h, cy - 0.007f * L.h, x - d * 0.012f * L.h, cy + 0.007f * L.h, col);
    g.TextC((x0 + x1) * 0.5f, cy - 3.5f * L.m, readout, col, L.m);
    g.TextC((x0 + x1) * 0.5f, cy - H * 0.5f - 10.0f * L.u, title, kDim, L.u);
    g.TextC((x0 + x1) * 0.5f, cy + H * 0.5f + 4.0f * L.u, sub, col, L.u);
}

void HeadingTape(Ctx& g, const State& s) {
    const Layout& L = g.L;
    const float y0 = L.margin + 0.015f * L.h, th = L.line;
    const float major = 0.016f * L.h, yb = y0 + 10.0f * L.u + major;
    const float half = 32.0f, ppu = (L.head_w * 0.5f) / half;
    g.Line(L.cx - L.head_w * 0.5f, yb, L.cx + L.head_w * 0.5f, yb, th, kDim);
    Tick ticks[40];
    const int n = TapeTicks(s.yaw_deg, 5.0f, 3, half, ppu, ticks, 40);
    for (int i = 0; i < n; ++i) {
        const float x = L.cx + ticks[i].offset;
        const float e = std::fabs(ticks[i].offset) / (L.head_w * 0.5f);
        const float al = Clamp01(1.0f - std::pow(e, 2.5f));
        if (al < 0.05f) continue;
        const float len = ticks[i].major ? major : 0.008f * L.h;
        g.Line(x, yb, x, yb - len, th, kMain.A(al));
        if (ticks[i].major) {
            char lab[8];
            HeadingLabel(ticks[i].value, lab, sizeof lab);
            const bool card = std::fmod(Wrap360(ticks[i].value), 45.0f) < 0.5f;
            g.TextC(x, y0, lab, card ? kWhite.A(al) : kMain.A(al), L.u);
        }
    }
    const float py = yb + 2.0f * L.u, ph = 0.014f * L.h;
    g.Tri(L.cx, py, L.cx - ph * 0.6f, py + ph, L.cx + ph * 0.6f, py + ph, kMain);
    char hb[8];
    snprintf(hb, sizeof hb, "%03d", static_cast<int>(std::lround(Wrap360(s.yaw_deg))) % 360);
    const float bw = 6.0f * 3.0f * L.m + 4.0f * L.u, bh = 7.0f * L.m + 4.0f * L.u, by = py + ph + 2.0f * L.u;
    g.Rect(L.cx - bw * 0.5f, by, L.cx + bw * 0.5f, by + bh, kPanel.A(1.4f));
    g.Frame(L.cx - bw * 0.5f, by, L.cx + bw * 0.5f, by + bh, th, kMain);
    g.TextC(L.cx, by + 2.0f * L.u, hb, kMain, L.m);
}

void Segments(Ctx& g, float x, float y, int n, int lit, const Col& col) {
    const float sw = 4.0f * g.L.u, sh = 5.0f * g.L.u, gap = g.L.u;
    for (int i = 0; i < n; ++i) {
        const float x0 = x + static_cast<float>(i) * (sw + gap);
        if (i < lit) g.Rect(x0, y, x0 + sw, y + sh, col);
        else g.Frame(x0, y, x0 + sw, y + sh, std::max(1.0f, g.L.u * 0.6f), kDim.A(0.6f));
    }
}

void Corners(Ctx& g, const State& s, double t) {
    const Layout& L = g.L;
    char b[64];
    // top-left: REC + mode
    // (below the game's own region / settlement banner: round 10 keeps the game HUD on while flying)
    const float lx = L.margin, ty = L.margin, tl = L.margin + 0.11f * L.h;
    if (BlinkOn(t, 1.0, 0.6)) g.Disc(lx + 0.009f * L.h, tl + 3.5f * L.m, 0.009f * L.h, kAlert);
    FormatTime(s.rec_s, b, sizeof b);
    char rec[80];
    snprintf(rec, sizeof rec, "REC %s", b);
    g.Text(lx + 0.026f * L.h, tl, rec, kMain, L.m);
    {
        const char* mn = ModeName(s.mode);
        const bool kami = s.mode == FlyMode::Kamikaze;
        const Col mc = kami ? (BlinkOn(t, 0.5, 0.6) ? kAlert : kAlert.A(0.4f)) : kMain;
        const float bw = Ctx::TextW(mn, L.m) + 8.0f * L.u, bh = 7.0f * L.m + 4.0f * L.u, y = tl + 7.0f * L.m + 8.0f * L.u;
        g.Rect(lx, y, lx + bw, y + bh, kPanel.A(1.4f));
        g.Frame(lx, y, lx + bw, y + bh, L.line, mc);
        g.Text(lx + 4.0f * L.u, y + 2.0f * L.u, mn, mc, L.m);
    }
    // top-right: link bars + home distance
    {
        const float rx = L.w - L.margin, bw = 3.0f * L.u, gap = L.u * 1.5f;
        const int bars = SignalBars(s.signal, 5), pct = static_cast<int>(std::lround(Clamp01(s.signal) * 100.0f));
        const Col lc = s.signal < 0.15f ? kAlert : (s.signal < 0.35f ? kWarn : kMain);
        const float baseline = ty + 7.0f * L.m;
        for (int i = 0; i < 5; ++i) {
            const float x1 = rx - static_cast<float>(4 - i) * (bw + gap), h = (3.0f + 2.5f * static_cast<float>(i)) * L.u;
            if (i < bars) g.Rect(x1 - bw, baseline - h, x1, baseline, lc);
            else g.Rect(x1 - bw, baseline - h, x1, baseline, kDim.A(0.5f));
        }
        const float barsw = 5.0f * bw + 4.0f * gap;
        snprintf(b, sizeof b, "LINK %d%%", pct);
        g.TextR(rx - barsw - 4.0f * L.u, ty, b, lc, L.m);
        if (s.home_dist >= 0) {
            char rb[24];
            FormatRange(s.home_dist, rb, sizeof rb);
            snprintf(b, sizeof b, "HOME %s", rb);
            g.TextR(rx, ty + 7.0f * L.m + 8.0f * L.u, b, kMain, L.m);
        }
    }
    // bottom-left battery, bottom-right health
    const float by = L.h - L.margin - 5.0f * L.u, ty2 = by - 7.0f * L.m - 3.0f * L.u;
    {
        const int lit = static_cast<int>(std::ceil(Clamp01(s.battery) * 10.0f - 1e-4f));
        const Col bc = s.battery < 0.15f ? (BlinkOn(t, 0.5, 0.6) ? kAlert : kAlert.A(0.35f)) : (s.battery < 0.3f ? kWarn : kMain);
        snprintf(b, sizeof b, "BAT %d%%", static_cast<int>(std::lround(Clamp01(s.battery) * 100.0f)));
        g.Text(lx, ty2, b, bc, L.m);
        Segments(g, lx, by, 10, lit, bc);
    }
    {
        const int lit = static_cast<int>(std::ceil(Clamp01(s.health) * 10.0f - 1e-4f));
        const Col hc = s.health < 0.25f ? (BlinkOn(t, 0.5, 0.6) ? kAlert : kAlert.A(0.35f)) : (s.health < 0.5f ? kWarn : kMain);
        const float rx = L.w - L.margin, sw = 10.0f * (4.0f * L.u + L.u) - L.u;
        snprintf(b, sizeof b, "HP %d%%", static_cast<int>(std::lround(Clamp01(s.health) * 100.0f)));
        g.TextR(rx, ty2, b, hc, L.m);
        Segments(g, rx - sw, by, 10, lit, hc);
    }
    // bottom centre: weapon
    {
        const char* wn = WeaponName(s.mode, s.weapon);
        const bool hot = s.weapon == WeaponState::Firing || (s.mode == FlyMode::Kamikaze && s.weapon != WeaponState::Safe);
        g.TextC(L.cx, L.h - L.margin - 7.0f * L.m, wn, hot ? kAlert : (s.weapon == WeaponState::None ? kDim : kMain), L.m);
    }
}

void Warnings(Ctx& g, const State& s, double t) {
    const Layout& L = g.L;
    const char* lines[3];
    int n = 0;
    if (s.signal < 0.03f) lines[n++] = "SIGNAL LOST";
    else if (s.signal < 0.2f) lines[n++] = "LOW SIGNAL";
    if (s.battery < 0.15f) lines[n++] = "LOW BATTERY";
    if (s.health < 0.25f) lines[n++] = "CRITICAL DAMAGE";
    if (!n || !BlinkOn(t, 0.6, 0.65)) return;
    const float sz = L.m + L.u;
    for (int i = 0; i < n; ++i) {
        const float y = L.h * 0.74f + static_cast<float>(i) * (7.0f * sz + 4.0f * L.u);
        const float bw = Ctx::TextW(lines[i], sz) + 10.0f * L.u;
        g.Rect(L.cx - bw * 0.5f, y - 2.0f * L.u, L.cx + bw * 0.5f, y + 7.0f * sz + 2.0f * L.u, kBlack.A(0.45f));
        g.TextC(L.cx, y, lines[i], kAlert, sz);
    }
}

// Analogue-video look: noise specks and static bands that grow as the link gets worse; always a little.
void Noise(Ctx& g, const State& s, double t) {
    const Layout& L = g.L;
    const float bad = 1.0f - Clamp01(s.signal);
    const uint32_t frame = static_cast<uint32_t>(t * 30.0);
    const int specks = 24 + static_cast<int>(bad * bad * 360.0f);
    for (int i = 0; i < specks; ++i) {
        const uint32_t k = frame * 7919u + static_cast<uint32_t>(i) * 104729u;
        const float x = Hash01(k) * L.w, y = Hash01(k ^ 0x9e3779b9u) * L.h, sz = (1.0f + std::floor(Hash01(k ^ 0x85ebca6bu) * 2.0f)) * L.u;
        g.Rect(x, y, x + sz * (1.0f + Hash01(k + 5) * 3.0f), y + sz, kWhite.A(0.10f + 0.18f * bad));
    }
    const int bands = static_cast<int>(bad * bad * 26.0f) + (Hash01(frame / 4u) > 0.93f ? 1 : 0);
    for (int i = 0; i < bands; ++i) {
        const uint32_t k = frame * 31u + static_cast<uint32_t>(i) * 7717u;
        const float y = Hash01(k) * L.h, hh = (1.0f + Hash01(k + 3) * 3.0f) * L.u;
        const float x0 = Hash01(k + 9) * L.w * 0.5f;
        g.Rect(x0, y, std::min(L.w, x0 + L.w * (0.3f + 0.7f * Hash01(k + 11))), y + hh, kWhite.A(0.05f + 0.15f * bad));
    }
}

}  // namespace

DrawStats DrawHud(const Canvas& c, const State& in, double t) {
    DrawStats none;
    if (!c.tri || !(c.w >= 64.0f) || !(c.h >= 64.0f)) return none;
    State s = in;
    s.yaw_deg = Fin(s.yaw_deg), s.pitch_deg = Clamp(Fin(s.pitch_deg), -90.0f, 90.0f), s.roll_deg = Wrap180(Fin(s.roll_deg));
    s.fov_deg = Fin(s.fov_deg, 100.0f);
    for (float& v : s.vel) v = Fin(v);
    for (float& v : s.pos) v = Fin(v);
    s.alt_agl = Fin(s.alt_agl, -1.0f), s.aim_range = Fin(s.aim_range, -1.0f), s.home_dist = Fin(s.home_dist, -1.0f);
    s.health = Clamp01(Fin(s.health)), s.signal = Clamp01(Fin(s.signal)), s.battery = Clamp01(Fin(s.battery)), s.rec_s = Fin(s.rec_s);
    t = std::isfinite(t) ? t : 0.0;

    const Layout L = MakeLayout(c.w, c.h);
    Ctx g(c, L);
    Backdrop(g, t);
    Brackets(g);
    Horizon(g, s);
    Reticle(g, s, t);

    char rd[24], sub[40];
    const float kmh = Speed(s.vel) * 3.6f;
    snprintf(rd, sizeof rd, "%d", static_cast<int>(std::lround(kmh)));
    snprintf(sub, sizeof sub, "VS %+.1f", s.vel[1]);
    VTape(g, L.cx - L.tape_in, -1, kmh, 10.0f, 5, 60.0f, "KMH", sub, rd, kMain);

    const bool agl = s.alt_agl >= 0;
    const float alt = agl ? s.alt_agl : s.pos[1] - kSeaLevel;
    snprintf(rd, sizeof rd, "%d", static_cast<int>(std::lround(alt)));
    snprintf(sub, sizeof sub, agl ? "MSL %d" : "AGL ---", static_cast<int>(std::lround(s.pos[1] - kSeaLevel)));
    VTape(g, L.cx + L.tape_in, +1, alt, 5.0f, 5, 40.0f, agl ? "AGL M" : "MSL M", sub, rd, kMain);

    HeadingTape(g, s);
    Corners(g, s, t);
    Warnings(g, s, t);
    Noise(g, s, t);
    return g.st;
}

}  // namespace jc3mod::fpv_hud
