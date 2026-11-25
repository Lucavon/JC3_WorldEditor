#include "features/ld_draw.h"

#include <algorithm>
#include <cmath>
#include <cstring>

namespace jc3mod::gizmo {

namespace {

constexpr float kPi = 3.14159265358979f;

struct Col {
    float c[4];
    Col With(float a) const { return Col{{c[0], c[1], c[2], c[3] * a}}; }
};
constexpr Col kRed{{0.93f, 0.26f, 0.26f, 0.95f}};
constexpr Col kGreen{{0.35f, 0.85f, 0.30f, 0.95f}};
constexpr Col kBlue{{0.30f, 0.55f, 1.00f, 0.95f}};
constexpr Col kYellow{{1.00f, 0.88f, 0.15f, 1.00f}};
constexpr Col kWhite{{0.92f, 0.92f, 0.92f, 0.95f}};
constexpr Col kBarBg{{0.04f, 0.04f, 0.06f, 0.62f}};
constexpr Col kBtnBg{{0.12f, 0.12f, 0.15f, 0.70f}};
constexpr Col kBtnHover{{0.30f, 0.30f, 0.36f, 0.85f}};
constexpr Col kBtnActive{{0.95f, 0.75f, 0.15f, 0.92f}};
constexpr Col kIconDark{{0.08f, 0.07f, 0.04f, 1.0f}};

Col AxisColor(int i) { return i == 0 ? kRed : (i == 1 ? kGreen : kBlue); }

struct Pen {
    Canvas& c;
    void Tri(float ax, float ay, float bx, float by, float cx, float cy, const Col& col) const {
        if (c.poly) {
            const float xy[6] = {ax, ay, bx, by, cx, cy};
            c.poly(c.user, xy, 3, col.c);
            return;
        }
        const float a[2] = {ax, ay}, b[2] = {bx, by}, d[2] = {cx, cy};
        FillTri(c, a, b, d, col.c);
    }
    void Rect(float x0, float y0, float x1, float y1, const Col& col) const {
        if (c.poly) {
            const float xy[8] = {x0, y0, x1, y0, x1, y1, x0, y1};
            c.poly(c.user, xy, 4, col.c);
            return;
        }
        Tri(x0, y0, x0, y1, x1, y0, col);
        Tri(x1, y0, x0, y1, x1, y1, col);
    }
    void Line(float x0, float y0, float x1, float y1, float t, const Col& col) const {
        if (c.line) {
            c.line(c.user, x0, y0, x1, y1, t, col.c);
            return;
        }
        const float dx = x1 - x0, dy = y1 - y0, l = std::sqrt(dx * dx + dy * dy);
        if (!(l > 1e-4f)) return;
        const float nx = -dy / l * t * 0.5f, ny = dx / l * t * 0.5f;
        Tri(x0 + nx, y0 + ny, x0 - nx, y0 - ny, x1 - nx, y1 - ny, col);
        Tri(x0 + nx, y0 + ny, x1 - nx, y1 - ny, x1 + nx, y1 + ny, col);
    }
    void Disc(float cx, float cy, float r, const Col& col, int segs = 20) const {
        if (c.poly) {
            float xy[2 * 64];
            const int n = std::min(64, std::max(8, segs * 2));
            for (int i = 0; i < n; ++i) xy[2 * i] = cx + r * std::cos(2 * kPi * i / n), xy[2 * i + 1] = cy + r * std::sin(2 * kPi * i / n);
            c.poly(c.user, xy, n, col.c);
            return;
        }
        for (int i = 0; i < segs; ++i) {
            const float a0 = 2 * kPi * i / segs, a1 = 2 * kPi * (i + 1) / segs;
            Tri(cx, cy, cx + r * std::cos(a0), cy + r * std::sin(a0), cx + r * std::cos(a1), cy + r * std::sin(a1), col);
        }
    }
    // Arc from angle a0 to a1 (radians, screen y down); a closed ring is a0 = 0, a1 = 2 pi.
    void Arc(float cx, float cy, float r, float a0, float a1, float t, const Col& col, int segs = 24) const {
        for (int i = 0; i < segs; ++i) {
            const float s0 = a0 + (a1 - a0) * i / segs, s1 = a0 + (a1 - a0) * (i + 1) / segs;
            Line(cx + r * std::cos(s0), cy + r * std::sin(s0), cx + r * std::cos(s1), cy + r * std::sin(s1), t, col);
        }
    }
    // Arrow head at (x, y) pointing along the unit vector (ux, uy).
    void Head(float x, float y, float ux, float uy, float len, float half, const Col& col) const {
        const float bx = x - ux * len, by = y - uy * len, nx = -uy * half, ny = ux * half;
        Tri(x, y, bx + nx, by + ny, bx - nx, by - ny, col);
    }
};

float TextWidth(const Canvas& c, const char* s) { return c.measure ? c.measure(c.user, s) : static_cast<float>(strlen(s)) * 6.0f * c.font_px; }

void Label(Canvas& c, float x, float y, const char* s, const Col& col) {
    if (!c.text || !s || !*s) return;
    const Pen p{c};
    const float w = TextWidth(c, s), h = 7.0f * c.font_px, pad = 3.0f * c.font_px;
    p.Rect(x - pad, y - pad, x + w + pad, y + h + pad, kBarBg);
    c.text(c.user, x, y, s, col.c);
}

}  // namespace

void PenLine(Canvas& c, float x0, float y0, float x1, float y1, float thick, const float rgba[4]) {
    Pen{c}.Line(x0, y0, x1, y1, thick, Col{{rgba[0], rgba[1], rgba[2], rgba[3]}});
}
void PenLineSoft(Canvas& c, float x0, float y0, float x1, float y1, float thick, const float rgba[4]) {
    if (c.line) {
        c.line(c.user, x0, y0, x1, y1, thick, rgba);
        return;
    }
    const float dx = x1 - x0, dy = y1 - y0, l = std::sqrt(dx * dx + dy * dy);
    if (!(l > 1e-4f)) return;
    const float ux = dx / l, uy = dy / l, px = -uy, py = ux;
    const float core = std::max(0.25f, thick * 0.5f - 0.6f);  // half width at full alpha; the bands bring the edge to thick / 2 + 0.6
    const float cap = core;                                   // each end runs on by the core's half width: joins of a polyline close
    const float ax = x0 - ux * cap, ay = y0 - uy * cap, bx = x1 + ux * cap, by = y1 + uy * cap;
    const Pen p{c};
    auto band = [&](float from, float to, float side, float alpha) {  // a strip between `from` and `to` px from the axis on one side
        const Col col{{rgba[0], rgba[1], rgba[2], rgba[3] * alpha}};
        const float f0x = px * from * side, f0y = py * from * side, f1x = px * to * side, f1y = py * to * side;
        p.Tri(ax + f0x, ay + f0y, ax + f1x, ay + f1y, bx + f1x, by + f1y, col);
        p.Tri(ax + f0x, ay + f0y, bx + f1x, by + f1y, bx + f0x, by + f0y, col);
    };
    {
        const Col col{{rgba[0], rgba[1], rgba[2], rgba[3]}};
        p.Tri(ax + px * core, ay + py * core, ax - px * core, ay - py * core, bx - px * core, by - py * core, col);
        p.Tri(ax + px * core, ay + py * core, bx - px * core, by - py * core, bx + px * core, by + py * core, col);
    }
    for (float side : {1.0f, -1.0f}) {
        band(core, core + 0.6f, side, 0.55f);
        band(core + 0.6f, core + 1.2f, side, 0.2f);
    }
}
void PenRect(Canvas& c, float x0, float y0, float x1, float y1, const float rgba[4]) {
    Pen{c}.Rect(x0, y0, x1, y1, Col{{rgba[0], rgba[1], rgba[2], rgba[3]}});
}
void PenDisc(Canvas& c, float cx, float cy, float r, const float rgba[4], int segs) {
    Pen{c}.Disc(cx, cy, r, Col{{rgba[0], rgba[1], rgba[2], rgba[3]}}, segs);
}
void PenRing(Canvas& c, float cx, float cy, float r, float thick, const float rgba[4], int segs) {
    Pen{c}.Arc(cx, cy, r, 0, 2 * kPi, thick, Col{{rgba[0], rgba[1], rgba[2], rgba[3]}}, segs);
}
void PenLabel(Canvas& c, float x, float y, const char* s, const float rgba[4]) { Label(c, x, y, s, Col{{rgba[0], rgba[1], rgba[2], rgba[3]}}); }
float LabelWidth(const Canvas& c, const char* s) { return s ? TextWidth(c, s) : 0.0f; }

void FillTri(Canvas& c, const float a[2], const float b[2], const float d[2], const float rgba[4]) {
    if (!c.tri) return;
    const float p[6] = {a[0], a[1], b[0], b[1], d[0], d[1]};
    for (float v : p) {
        if (!std::isfinite(v) || std::fabs(v) > 1e5f) return;
    }
    const float cross = (b[0] - a[0]) * (d[1] - a[1]) - (b[1] - a[1]) * (d[0] - a[0]);
    if (std::fabs(cross) < 1e-6f) return;
    // coords.cpp's Rect() (tl, bl, tr in y-down pixels) has a negative cross product; draw every triangle that way
    if (cross < 0) {
        c.tri(c.user, p, rgba);
    } else {
        const float q[6] = {a[0], a[1], d[0], d[1], b[0], b[1]};
        c.tri(c.user, q, rgba);
    }
}

// --- bar -------------------------------------------------------------------------------------------------------------------

BarLayout MakeBarLayout(float w, float h) {
    BarLayout b{};
    const float s = std::max(26.0f, std::round(h * 0.036f));
    const float gap = std::round(s * 0.16f), sep = std::round(s * 0.45f), pad = std::round(s * 0.2f);
    // [input] sep [move rotate scale] sep [space snap]
    const float total = 6 * s + 3 * gap + 2 * sep;
    float x = std::round((w - total) * 0.5f);
    b.size = s;
    b.x0 = x - pad;
    b.y0 = std::round(h * 0.012f);
    const float y = b.y0 + pad;
    const float seps[kBtnCount] = {sep, gap, gap, sep, gap, 0};  // space after button i
    for (int i = 0; i < kBtnCount; ++i) {
        b.btn[i][0] = x, b.btn[i][1] = y, b.btn[i][2] = x + s, b.btn[i][3] = y + s;
        x += s + seps[i];
    }
    b.x1 = x - seps[kBtnCount - 1] + pad;
    b.y1 = y + s + pad;
    return b;
}

int BarHit(const BarLayout& b, float x, float y) {
    for (int i = 0; i < kBtnCount; ++i) {
        if (x >= b.btn[i][0] && x <= b.btn[i][2] && y >= b.btn[i][1] && y <= b.btn[i][3]) return i;
    }
    return kBtnNone;
}

bool BarContains(const BarLayout& b, float x, float y) { return x >= b.x0 && x <= b.x1 && y >= b.y0 && y <= b.y1; }

const char* ButtonHint(int button, bool mouse_mode, Space space, bool snap_on) {
    switch (button) {
        case kBtnInput: return mouse_mode ? "MOUSE MODE (CTRL+ALT FOR FLY)" : "FLY MODE (CTRL+ALT FOR MOUSE)";
        case kBtnMove: return "MOVE (1)";
        case kBtnRotate: return "ROTATE (2)";
        case kBtnScale: return "SCALE (3)";
        case kBtnSpace: return space == Space::World ? "WORLD SPACE (Q FOR LOCAL)" : "LOCAL SPACE (Q FOR WORLD)";
        case kBtnSnap: return snap_on ? "SNAP ON" : "SNAP OFF";
        default: return "";
    }
}

namespace {

void DrawIcon(const Pen& p, int which, float cx, float cy, float s, const Col& col, const BarState& st) {
    const float t = std::max(2.0f, s * 0.085f);
    switch (which) {
        case kBtnInput:
            if (!st.mouse_mode) {  // crosshair
                p.Arc(cx, cy, s * 0.22f, 0, 2 * kPi, t, col);
                p.Line(cx - s * 0.40f, cy, cx - s * 0.12f, cy, t, col);
                p.Line(cx + s * 0.12f, cy, cx + s * 0.40f, cy, t, col);
                p.Line(cx, cy - s * 0.40f, cx, cy - s * 0.12f, t, col);
                p.Line(cx, cy + s * 0.12f, cx, cy + s * 0.40f, t, col);
            } else {  // arrow cursor
                const float ox = cx - s * 0.2f, oy = cy - s * 0.34f;
                p.Tri(ox, oy, ox, oy + s * 0.62f, ox + s * 0.44f, oy + s * 0.44f, col);
                p.Line(ox + s * 0.2f, oy + s * 0.5f, ox + s * 0.36f, oy + s * 0.76f, t * 1.3f, col);
            }
            break;
        case kBtnMove: {  // four arrows
            const float r = s * 0.36f, hl = s * 0.16f, hw = s * 0.11f;
            p.Line(cx - r, cy, cx + r, cy, t, col);
            p.Line(cx, cy - r, cx, cy + r, t, col);
            p.Head(cx + r + hl * 0.5f, cy, 1, 0, hl, hw, col);
            p.Head(cx - r - hl * 0.5f, cy, -1, 0, hl, hw, col);
            p.Head(cx, cy - r - hl * 0.5f, 0, -1, hl, hw, col);
            p.Head(cx, cy + r + hl * 0.5f, 0, 1, hl, hw, col);
            break;
        }
        case kBtnRotate: {  // open ring with an arrow head
            const float r = s * 0.28f;
            const float a0 = 0.35f * kPi, a1 = 1.85f * kPi;
            p.Arc(cx, cy, r, a0, a1, t, col, 28);
            const float ex = cx + r * std::cos(a1), ey = cy + r * std::sin(a1);
            const float tx = -std::sin(a1), ty = std::cos(a1);  // direction of increasing angle
            p.Head(ex + tx * s * 0.1f, ey + ty * s * 0.1f, tx, ty, s * 0.2f, s * 0.12f, col);
            break;
        }
        case kBtnScale: {  // box with a growing corner
            const float q = s * 0.3f;
            p.Line(cx - q, cy - q, cx + q, cy - q, t, col);
            p.Line(cx + q, cy - q, cx + q, cy + q, t, col);
            p.Line(cx + q, cy + q, cx - q, cy + q, t, col);
            p.Line(cx - q, cy + q, cx - q, cy - q, t, col);
            p.Rect(cx - q, cy + q * 0.1f, cx - q * 0.1f, cy + q, col);
            p.Line(cx - q * 0.1f, cy + q * 0.1f, cx + q * 1.15f, cy - q * 1.15f, t, col);
            p.Head(cx + q * 1.4f, cy - q * 1.4f, 0.7071f, -0.7071f, s * 0.2f, s * 0.12f, col);
            break;
        }
        case kBtnSpace:
            if (st.space == Space::World) {  // globe
                const float r = s * 0.3f;
                p.Arc(cx, cy, r, 0, 2 * kPi, t, col);
                p.Line(cx - r, cy, cx + r, cy, t * 0.8f, col);
                for (int i = 0; i < 24; ++i) {
                    const float a0 = 2 * kPi * i / 24, a1 = 2 * kPi * (i + 1) / 24;
                    p.Line(cx + r * 0.45f * std::cos(a0), cy + r * std::sin(a0), cx + r * 0.45f * std::cos(a1), cy + r * std::sin(a1),
                           t * 0.8f, col);
                }
            } else {  // cube
                const float r = s * 0.34f;
                float vx[6], vy[6];
                for (int i = 0; i < 6; ++i) {
                    const float a = -kPi / 2 + i * kPi / 3;
                    vx[i] = cx + r * std::cos(a), vy[i] = cy + r * std::sin(a);
                }
                for (int i = 0; i < 6; ++i) p.Line(vx[i], vy[i], vx[(i + 1) % 6], vy[(i + 1) % 6], t, col);
                for (int i = 1; i < 6; i += 2) p.Line(cx, cy, vx[i], vy[i], t * 0.8f, col);
            }
            break;
        case kBtnSnap: {  // magnet
            const float r = s * 0.2f, top = cy - s * 0.12f;
            p.Arc(cx, top, r, 0, kPi, t * 1.4f, col, 14);
            p.Line(cx - r, top, cx - r, top - s * 0.2f, t * 1.4f, col);
            p.Line(cx + r, top, cx + r, top - s * 0.2f, t * 1.4f, col);
            p.Rect(cx - r - t, top - s * 0.34f, cx - r + t, top - s * 0.2f, Col{{0.95f, 0.3f, 0.3f, 1.0f}});
            p.Rect(cx + r - t, top - s * 0.34f, cx + r + t, top - s * 0.2f, Col{{0.85f, 0.85f, 0.95f, 1.0f}});
            break;
        }
    }
}

}  // namespace

namespace {
BarHdHook g_barHd = nullptr;
}
void SetBarHdHook(BarHdHook hook) { g_barHd = hook; }

void DrawBar(Canvas& c, const BarState& st) {
    if (g_barHd && g_barHd(st, c.w, c.h, c.font_px)) return;
    DrawBarPen(c, st);
}

void DrawBarPen(Canvas& c, const BarState& st) {
    const Pen p{c};
    const BarLayout b = MakeBarLayout(c.w, c.h);
    p.Rect(b.x0, b.y0, b.x1, b.y1, kBarBg);
    for (int i = 0; i < kBtnCount; ++i) {
        const bool active = (i == kBtnMove && st.mode == Mode::Move) || (i == kBtnRotate && st.mode == Mode::Rotate) ||
                            (i == kBtnScale && st.mode == Mode::Scale) || (i == kBtnSnap && st.snap_on) ||
                            (i == kBtnInput && st.mouse_mode);
        const bool off = i >= kBtnMove && i <= kBtnScale && !st.mode_allowed[i - kBtnMove];
        const Col bg = off ? kBtnBg.With(0.6f) : (active ? kBtnActive : (st.hover == i ? kBtnHover : kBtnBg));
        p.Rect(b.btn[i][0], b.btn[i][1], b.btn[i][2], b.btn[i][3], bg);
        DrawIcon(p, i, (b.btn[i][0] + b.btn[i][2]) * 0.5f, (b.btn[i][1] + b.btn[i][3]) * 0.5f, b.size,
                 off ? Col{{0.45f, 0.45f, 0.48f, 0.55f}} : (active ? kIconDark : kWhite), st);
    }
    if (st.label && *st.label) Label(c, b.x1 + b.size * 0.3f, (b.y0 + b.y1) * 0.5f - 3.5f * c.font_px, st.label, kWhite);
    if (st.notice && *st.notice) {
        const float y = b.y1 + (st.hover != kBtnNone ? 16.0f : 6.0f) * c.font_px;
        Label(c, (b.x0 + b.x1) * 0.5f - TextWidth(c, st.notice) * 0.5f, y, st.notice, kWhite);
    }
    if (st.hover != kBtnNone) {
        const char* hint = ButtonHint(st.hover, st.mouse_mode, st.space, st.snap_on);
        if (st.hover >= kBtnMove && st.hover <= kBtnScale && !st.mode_allowed[st.hover - kBtnMove]) {
            const char* r = st.mode_reason[st.hover - kBtnMove];
            hint = r && *r ? r : "NOT AVAILABLE FOR THIS SELECTION";
        }
        Label(c, (b.x0 + b.x1) * 0.5f - TextWidth(c, hint) * 0.5f, b.y1 + 6.0f * c.font_px, hint, kYellow);
    }
}

// --- gizmo -----------------------------------------------------------------------------------------------------------------

void DrawGizmo(Canvas& c, const Layout& L, const HandleId& hover, const HandleId& active, const char* readout) {
    if (!L.valid) return;
    const Pen p{c};
    const float ps = L.px_scale, th = 3.0f * ps;
    const bool dragging = active.Valid();
    for (int i = 0; i < L.count; ++i) {
        const Geom& g = L.g[i];
        if (g.alpha <= 0.01f) continue;
        if (dragging && g.id != active) continue;
        const bool hot = g.id == active || (!dragging && g.id == hover);
        Col col = g.id.kind == Kind::ViewRing || g.id.kind == Kind::Screen || g.id.kind == Kind::Uniform ? kWhite : AxisColor(g.id.index);
        if (hot) col = kYellow;
        col = col.With(g.alpha);
        switch (g.shape) {
            case Shape::Segment: {
                float ux = g.p[1][0] - g.p[0][0], uy = g.p[1][1] - g.p[0][1];
                const float l = std::sqrt(ux * ux + uy * uy);
                if (!(l > 1e-3f)) break;
                ux /= l, uy /= l;
                if (dragging) {  // the whole axis through the pivot, so the user sees what the drag is constrained to
                    const float ext = 4000.0f;
                    p.Line(L.pivot_px[0] - ux * ext, L.pivot_px[1] - uy * ext, L.pivot_px[0] + ux * ext, L.pivot_px[1] + uy * ext, 1.5f * ps,
                           col.With(0.45f));
                }
                if (L.mode == Mode::Scale) {
                    // scale axis: line + box at the tip
                    p.Line(g.p[0][0], g.p[0][1], g.p[1][0], g.p[1][1], th, col);
                    const float b = 6.0f * ps;
                    p.Rect(g.p[1][0] - b, g.p[1][1] - b, g.p[1][0] + b, g.p[1][1] + b, col);
                } else {
                    const float hl = 17.0f * ps;
                    p.Line(g.p[0][0], g.p[0][1], g.p[1][0] - ux * hl, g.p[1][1] - uy * hl, th, col);
                    p.Head(g.p[1][0], g.p[1][1], ux, uy, hl, 7.0f * ps, col);
                }
                break;
            }
            case Shape::Quad: {
                const Col fill = col.With(hot ? 0.55f : 0.30f);
                p.Tri(g.p[0][0], g.p[0][1], g.p[1][0], g.p[1][1], g.p[2][0], g.p[2][1], fill);
                p.Tri(g.p[0][0], g.p[0][1], g.p[2][0], g.p[2][1], g.p[3][0], g.p[3][1], fill);
                for (int q = 0; q < 4; ++q) p.Line(g.p[q][0], g.p[q][1], g.p[(q + 1) & 3][0], g.p[(q + 1) & 3][1], 1.5f * ps, col);
                break;
            }
            case Shape::Ring:
                for (int q = 0; q < kRingPoints; ++q) {
                    const int n = (q + 1) % kRingPoints;
                    p.Line(g.p[q][0], g.p[q][1], g.p[n][0], g.p[n][1], g.back[q] ? 2.0f * ps : th, g.back[q] ? col.With(0.35f) : col);
                }
                break;
            case Shape::Disc:
                if (g.id.kind == Kind::Uniform) {
                    p.Rect(g.p[0][0] - g.r, g.p[0][1] - g.r, g.p[0][0] + g.r, g.p[0][1] + g.r, col.With(0.85f));
                } else {
                    p.Disc(g.p[0][0], g.p[0][1], g.r, col.With(0.25f));
                    p.Arc(g.p[0][0], g.p[0][1], g.r, 0, 2 * kPi, 2.0f * ps, col, 16);
                }
                break;
        }
    }
    if (dragging && readout && *readout) {
        Label(c, L.pivot_px[0] + 22.0f * ps, L.pivot_px[1] + L.size_px * 1.2f, readout, kYellow);
    }
}

}  // namespace jc3mod::gizmo
