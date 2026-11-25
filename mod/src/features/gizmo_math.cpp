#include "features/gizmo_math.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>

namespace jc3mod::gizmo {

namespace {

constexpr float kPi = 3.14159265358979f;

float Dot(const float* a, const float* b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
void Cross(const float* a, const float* b, float* o) {
    o[0] = a[1] * b[2] - a[2] * b[1];
    o[1] = a[2] * b[0] - a[0] * b[2];
    o[2] = a[0] * b[1] - a[1] * b[0];
}
float Len(const float* a) { return std::sqrt(Dot(a, a)); }
bool Normalize(float* a) {
    const float l = Len(a);
    if (!(l > 1e-9f)) return false;
    a[0] /= l, a[1] /= l, a[2] /= l;
    return true;
}
void Copy3(const float* a, float* o) { o[0] = a[0], o[1] = a[1], o[2] = a[2]; }
void AddScaled(const float* a, const float* b, float s, float* o) {
    o[0] = a[0] + b[0] * s, o[1] = a[1] + b[1] * s, o[2] = a[2] + b[2] * s;
}
float Clamp(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }
float Smooth(float v, float lo, float hi) { return Clamp((v - lo) / (hi - lo), 0.0f, 1.0f); }

// Camera basis: right, up and "back" (toward the viewer) = the matrix rows.
const float* CamRight(const View& v) { return v.xf; }
const float* CamUp(const View& v) { return v.xf + 4; }
const float* CamBack(const View& v) { return v.xf + 8; }

float SnapTo(float v, float step) { return step > 1e-6f ? std::round(v / step) * step : v; }

// Closest point between the line P + t*a (unit a) and the ray O + s*d (unit d): the line parameter t. False when parallel.
bool ClosestOnLine(const float P[3], const float a[3], const float O[3], const float d[3], float min_sin2, float* t) {
    const float w0[3] = {P[0] - O[0], P[1] - O[1], P[2] - O[2]};
    const float b = Dot(a, d), d1 = Dot(a, w0), e = Dot(d, w0);
    const float den = 1.0f - b * b;
    if (!(den > min_sin2)) return false;
    *t = (b * e - d1) / den;
    return std::isfinite(*t);
}

// Ray / plane (through P, normal n): the hit point. False when (nearly) parallel or behind.
bool HitPlane(const float O[3], const float d[3], const float P[3], const float n[3], float min_cos, float hit[3]) {
    const float dn = Dot(d, n);
    if (!(std::fabs(dn) > min_cos)) return false;
    const float w[3] = {P[0] - O[0], P[1] - O[1], P[2] - O[2]};
    const float s = Dot(w, n) / dn;
    if (!std::isfinite(s)) return false;
    AddScaled(O, d, s, hit);
    return true;
}

float DistSeg(float px, float py, const float a[2], const float b[2]) {
    const float vx = b[0] - a[0], vy = b[1] - a[1], wx = px - a[0], wy = py - a[1];
    const float l2 = vx * vx + vy * vy;
    const float t = l2 > 1e-9f ? Clamp((vx * wx + vy * wy) / l2, 0.0f, 1.0f) : 0.0f;
    const float dx = wx - t * vx, dy = wy - t * vy;
    return std::sqrt(dx * dx + dy * dy);
}

bool InsideQuad(float px, float py, const float q[][2]) {
    bool pos = false, neg = false;
    for (int i = 0; i < 4; ++i) {
        const float* a = q[i];
        const float* b = q[(i + 1) & 3];
        const float c = (b[0] - a[0]) * (py - a[1]) - (b[1] - a[1]) * (px - a[0]);
        if (c > 0) pos = true;
        if (c < 0) neg = true;
    }
    return !(pos && neg);
}

void SetAxisDir(const Frame& f, int i, float out[3]) { Copy3(f.axes[i], out); }

}  // namespace

bool ProjectPx(const View& v, const float p[3], float* x, float* y, float* depth) {
    if (!(v.fov_v > 0.0f && v.fov_v < 3.1f) || !(v.aspect > 0.1f && v.aspect < 10.0f) || !(v.w > 1 && v.h > 1)) return false;
    const float d[3] = {p[0] - v.xf[12], p[1] - v.xf[13], p[2] - v.xf[14]};
    const float xc = Dot(d, CamRight(v)), yc = Dot(d, CamUp(v)), z = -Dot(d, CamBack(v));
    if (!(z > 0.1f)) return false;
    const float t = std::tan(v.fov_v * 0.5f);
    *x = (0.5f + 0.5f * xc / (z * t * v.aspect)) * v.w;
    *y = (0.5f - 0.5f * yc / (z * t)) * v.h;
    *depth = z;
    return true;
}

bool RayPx(const View& v, float x, float y, float origin[3], float dir[3]) {
    if (!(v.fov_v > 0.0f && v.fov_v < 3.1f) || !(v.aspect > 0.1f && v.aspect < 10.0f) || !(v.w > 1 && v.h > 1)) return false;
    const float t = std::tan(v.fov_v * 0.5f);
    const float xn = (2.0f * x / v.w - 1.0f) * t * v.aspect, yn = (1.0f - 2.0f * y / v.h) * t;
    const float* r = CamRight(v);
    const float* u = CamUp(v);
    const float* b = CamBack(v);
    for (int i = 0; i < 3; ++i) dir[i] = r[i] * xn + u[i] * yn - b[i];
    if (!Normalize(dir)) return false;
    Copy3(v.xf + 12, origin);
    return true;
}

void RotationAbout(const float k[3], float angle, float out[16]) {
    const float c = std::cos(angle), s = std::sin(angle), t = 1.0f - c;
    // column-vector Rodrigues matrix Rc; the row-vector form is its transpose
    const float rc[3][3] = {{c + k[0] * k[0] * t, k[0] * k[1] * t - k[2] * s, k[0] * k[2] * t + k[1] * s},
                            {k[1] * k[0] * t + k[2] * s, c + k[1] * k[1] * t, k[1] * k[2] * t - k[0] * s},
                            {k[2] * k[0] * t - k[1] * s, k[2] * k[1] * t + k[0] * s, c + k[2] * k[2] * t}};
    memset(out, 0, 16 * sizeof(float));
    for (int r = 0; r < 3; ++r) {
        for (int col = 0; col < 3; ++col) out[r * 4 + col] = rc[col][r];
    }
    out[15] = 1;
}

Frame ComputeFrame(const Item* items, int n, int primary, Space space) {
    Frame f;
    if (!items || n <= 0) return f;
    if (primary < 0 || primary >= n) primary = 0;
    if (n == 1) {
        Copy3(items[0].xf + 12, f.pivot);
    } else {
        double s[3] = {0, 0, 0};
        for (int i = 0; i < n; ++i) {
            for (int k = 0; k < 3; ++k) s[k] += items[i].xf[12 + k];
        }
        for (int k = 0; k < 3; ++k) f.pivot[k] = static_cast<float>(s[k] / n);
    }
    if (space == Space::Local) {
        const float* m = items[primary].xf;
        float x[3] = {m[0], m[1], m[2]}, y[3] = {m[4], m[5], m[6]}, z[3];
        if (Normalize(x)) {
            const float d = Dot(x, y);
            AddScaled(y, x, -d, y);
            if (Normalize(y)) {
                Cross(x, y, z);
                Copy3(x, f.axes[0]), Copy3(y, f.axes[1]), Copy3(z, f.axes[2]);
            }
        }
    }
    return f;
}

Layout BuildLayout(Mode mode, const Frame& frame, const View& view) {
    Layout L;
    L.mode = mode;
    float depth;
    if (!ProjectPx(view, frame.pivot, &L.pivot_px[0], &L.pivot_px[1], &depth) || depth < 0.3f) return L;
    L.valid = true;
    L.depth = depth;
    L.px_scale = Clamp(view.h / 1080.0f, 0.7f, 3.0f);
    L.size_px = 110.0f * L.px_scale;
    L.tol_px = 8.0f * L.px_scale;
    const float k = depth * 2.0f * std::tan(view.fov_v * 0.5f) / view.h;  // metres per pixel at the pivot depth
    L.world_arm = L.size_px * k;
    const float arm = L.world_arm;
    float to_piv[3] = {frame.pivot[0] - view.xf[12], frame.pivot[1] - view.xf[13], frame.pivot[2] - view.xf[14]};
    Normalize(to_piv);

    auto add = [&](Kind kind, int index, Shape shape) -> Geom& {
        Geom& g = L.g[L.count++];
        g = Geom{};
        g.id = HandleId{kind, index};
        g.shape = shape;
        g.alpha = 1.0f;
        return g;
    };
    auto proj = [&](const float w[3], float* p) {
        float dd;
        return ProjectPx(view, w, &p[0], &p[1], &dd);
    };
    auto axis_geom = [&](int i, float start_frac, float tipr) {
        Geom& g = add(Kind::Axis, i, Shape::Segment);
        float a[3], b[3];
        AddScaled(frame.pivot, frame.axes[i], arm * start_frac, a);
        AddScaled(frame.pivot, frame.axes[i], arm, b);
        if (!proj(a, g.p[0]) || !proj(b, g.p[1])) {
            g.alpha = 0;
            return;
        }
        g.tipr = tipr;
        const float dx = g.p[1][0] - L.pivot_px[0], dy = g.p[1][1] - L.pivot_px[1];
        const float rho = std::sqrt(dx * dx + dy * dy) / L.size_px;  // 1 = perpendicular to the view
        g.alpha = Smooth(rho, 0.12f, 0.32f);  // an axis pointing at the camera fades out and cannot be grabbed
    };
    auto disc = [&](Kind kind, float radius) {
        Geom& g = add(kind, -1, Shape::Disc);
        g.p[0][0] = L.pivot_px[0], g.p[0][1] = L.pivot_px[1];
        g.r = radius * L.px_scale;
    };

    switch (mode) {
        case Mode::Move:
            for (int i = 0; i < 3; ++i) axis_geom(i, 0.25f, 9.0f * L.px_scale);
            for (int i = 0; i < 3; ++i) {  // plane with normal axis i, spanned by the other two axes
                Geom& g = add(Kind::Plane, i, Shape::Quad);
                const int u = (i + 1) % 3, v = (i + 2) % 3;
                const float c0 = 0.3f * arm, c1 = 0.65f * arm;
                const float cu[4] = {c0, c1, c1, c0}, cv[4] = {c0, c0, c1, c1};
                bool ok = true;
                for (int q = 0; q < 4; ++q) {
                    float w[3];
                    AddScaled(frame.pivot, frame.axes[u], cu[q], w);
                    AddScaled(w, frame.axes[v], cv[q], w);
                    ok = proj(w, g.p[q]) && ok;
                }
                g.alpha = ok ? Smooth(std::fabs(Dot(frame.axes[i], to_piv)), 0.12f, 0.32f) : 0.0f;
            }
            disc(Kind::Screen, 9.0f);
            break;
        case Mode::Scale:
            for (int i = 0; i < 3; ++i) axis_geom(i, 0.0f, 8.0f * L.px_scale);
            disc(Kind::Uniform, 12.0f);
            break;
        case Mode::Rotate: {
            const float R = arm * 0.9f;
            for (int i = 0; i < 3; ++i) {
                Geom& g = add(Kind::Ring, i, Shape::Ring);
                const int u = (i + 1) % 3, v = (i + 2) % 3;
                bool ok = true;
                for (int q = 0; q < kRingPoints; ++q) {
                    const float a = 2.0f * kPi * static_cast<float>(q) / kRingPoints;
                    float w[3];
                    AddScaled(frame.pivot, frame.axes[u], R * std::cos(a), w);
                    AddScaled(w, frame.axes[v], R * std::sin(a), w);
                    float dd;
                    ok = ProjectPx(view, w, &g.p[q][0], &g.p[q][1], &dd) && ok;
                    g.back[q] = dd > depth;
                }
                // a ring seen exactly edge-on is a line through the pivot that would steal every grab: fade it out
                g.alpha = ok ? Smooth(std::fabs(Dot(frame.axes[i], to_piv)), 0.03f, 0.12f) : 0.0f;
            }
            Geom& g = add(Kind::ViewRing, -1, Shape::Ring);
            const float rr = L.size_px * 1.05f;
            for (int q = 0; q < kRingPoints; ++q) {
                const float a = 2.0f * kPi * static_cast<float>(q) / kRingPoints;
                g.p[q][0] = L.pivot_px[0] + rr * std::cos(a), g.p[q][1] = L.pivot_px[1] + rr * std::sin(a);
                g.back[q] = false;
            }
            break;
        }
    }
    return L;
}

HandleId HitTest(const Layout& L, float x, float y) {
    HandleId best;
    float best_score = 1e30f;
    if (!L.valid) return best;
    for (int i = 0; i < L.count; ++i) {
        const Geom& g = L.g[i];
        if (g.alpha < 0.5f) continue;  // faded handles cannot be grabbed
        float score = 1e30f;
        switch (g.shape) {
            case Shape::Segment: {
                score = DistSeg(x, y, g.p[0], g.p[1]);
                if (g.tipr > 0) {
                    const float dx = x - g.p[1][0], dy = y - g.p[1][1];
                    score = std::min(score, std::max(0.0f, std::sqrt(dx * dx + dy * dy) - g.tipr));
                }
                break;
            }
            case Shape::Quad:
                if (InsideQuad(x, y, g.p)) score = L.tol_px * 0.9f;  // below the tolerance, but any axis/ring hit nearer than that wins
                break;
            case Shape::Ring: {
                float m = 1e30f;
                for (int q = 0; q < kRingPoints; ++q) {
                    const float d = DistSeg(x, y, g.p[q], g.p[(q + 1) % kRingPoints]) + (g.back[q] ? 3.0f * L.px_scale : 0.0f);
                    m = std::min(m, d);
                }
                score = m + (g.id.kind == Kind::ViewRing ? 2.0f : 0.0f);
                break;
            }
            case Shape::Disc: {
                const float dx = x - g.p[0][0], dy = y - g.p[0][1];
                score = std::max(0.0f, std::sqrt(dx * dx + dy * dy) - g.r) - 0.5f;  // centre wins ties
                break;
            }
        }
        if (score <= L.tol_px && score < best_score) best_score = score, best = g.id;
    }
    return best;
}

// --- drag ------------------------------------------------------------------------------------------------------------------

bool BeginDrag(DragState* d, HandleId h, Mode mode, const Frame& frame, const View& view, float mx, float my, const Snap& snap) {
    *d = DragState{};
    if (!h.Valid()) return false;
    const Layout L = BuildLayout(mode, frame, view);
    if (!L.valid) return false;
    float O[3], dir[3];
    if (!RayPx(view, mx, my, O, dir)) return false;
    d->mode = mode;
    d->handle = h;
    d->frame = frame;
    d->snap = snap;
    d->m0[0] = mx, d->m0[1] = my;
    d->pivot_px0[0] = L.pivot_px[0], d->pivot_px0[1] = L.pivot_px[1];
    d->size_px = L.size_px;
    const int idx = h.index;
    switch (h.kind) {
        case Kind::Axis: {
            if (idx < 0 || idx > 2) return false;
            SetAxisDir(frame, idx, d->axis);
            if (mode == Mode::Move) {
                if (!ClosestOnLine(frame.pivot, d->axis, O, dir, 1e-4f, &d->t0)) return false;
            } else {
                const Geom* g = nullptr;
                for (int i = 0; i < L.count; ++i) {
                    if (L.g[i].id == h) g = &L.g[i];
                }
                if (!g) return false;
                float vx = g->p[1][0] - L.pivot_px[0], vy = g->p[1][1] - L.pivot_px[1];
                const float l = std::sqrt(vx * vx + vy * vy);
                if (!(l > 1e-3f)) return false;
                d->dir_px[0] = vx / l, d->dir_px[1] = vy / l;
                d->s0 = std::max((mx - L.pivot_px[0]) * d->dir_px[0] + (my - L.pivot_px[1]) * d->dir_px[1], 0.25f * L.size_px);
            }
            break;
        }
        case Kind::Plane: {
            if (idx < 0 || idx > 2) return false;
            SetAxisDir(frame, idx, d->axis);
            Copy3(frame.axes[(idx + 1) % 3], d->basis_u);
            Copy3(frame.axes[(idx + 2) % 3], d->basis_v);
            if (!HitPlane(O, dir, frame.pivot, d->axis, 0.02f, d->hit0)) return false;
            break;
        }
        case Kind::Screen: {
            Copy3(CamBack(view), d->axis);
            Copy3(CamRight(view), d->basis_u);
            Copy3(CamUp(view), d->basis_v);
            if (!HitPlane(O, dir, frame.pivot, d->axis, 0.02f, d->hit0)) return false;
            break;
        }
        case Kind::Ring:
        case Kind::ViewRing: {
            if (h.kind == Kind::Ring) {
                if (idx < 0 || idx > 2) return false;
                SetAxisDir(frame, idx, d->axis);
                Copy3(frame.axes[(idx + 1) % 3], d->basis_u);
            } else {
                Copy3(CamBack(view), d->axis);
                Copy3(CamRight(view), d->basis_u);
            }
            Cross(d->axis, d->basis_u, d->basis_v);
            float to_piv[3] = {frame.pivot[0] - O[0], frame.pivot[1] - O[1], frame.pivot[2] - O[2]};
            Normalize(to_piv);
            d->screen_angle = std::fabs(Dot(d->axis, to_piv)) < 0.35f;
            if (d->screen_angle) {
                // visual direction of +angle: counter-clockwise on screen iff axis . (right x up) > 0
                float ru[3];
                Cross(CamRight(view), CamUp(view), ru);
                d->rot_sign = Dot(d->axis, ru) > 0 ? -1.0f : 1.0f;  // screen atan2 (y down) falls when the motion is counter-clockwise
                d->ang_prev = std::atan2(static_cast<double>(my - L.pivot_px[1]), static_cast<double>(mx - L.pivot_px[0]));
            } else {
                float hit[3];
                if (!HitPlane(O, dir, frame.pivot, d->axis, 0.02f, hit)) return false;
                const float w[3] = {hit[0] - frame.pivot[0], hit[1] - frame.pivot[1], hit[2] - frame.pivot[2]};
                d->ang_prev = std::atan2(static_cast<double>(Dot(w, d->basis_v)), static_cast<double>(Dot(w, d->basis_u)));
            }
            break;
        }
        case Kind::Uniform:
            break;
        case Kind::None:
            return false;
    }
    d->active = true;
    return true;
}

bool UpdateDrag(DragState* d, const View& view, float mx, float my) {
    if (!d->active) return false;
    float O[3], dir[3];
    if (!RayPx(view, mx, my, O, dir)) return false;
    const Frame& f = d->frame;
    switch (d->handle.kind) {
        case Kind::Axis:
            if (d->mode == Mode::Move) {
                float t;
                if (!ClosestOnLine(f.pivot, d->axis, O, dir, 1e-3f, &t)) return false;
                const float s = SnapTo(t - d->t0, d->snap.move);
                for (int i = 0; i < 3; ++i) d->delta[i] = d->axis[i] * s;
            } else {
                const float s = (mx - d->pivot_px0[0]) * d->dir_px[0] + (my - d->pivot_px0[1]) * d->dir_px[1];
                float fac = Clamp(s / d->s0, 0.01f, 100.0f);
                if (d->snap.scale > 1e-6f) fac = std::max(d->snap.scale, SnapTo(fac, d->snap.scale));
                d->factor[0] = d->factor[1] = d->factor[2] = 1.0f;
                d->factor[d->handle.index] = fac;
            }
            return true;
        case Kind::Plane:
        case Kind::Screen: {
            float hit[3];
            // the screen plane follows the current camera for the ray test but keeps the start normal for the constraint
            if (!HitPlane(O, dir, f.pivot, d->axis, 0.02f, hit)) return false;
            const float w[3] = {hit[0] - d->hit0[0], hit[1] - d->hit0[1], hit[2] - d->hit0[2]};
            const float cu = SnapTo(Dot(w, d->basis_u), d->snap.move), cv = SnapTo(Dot(w, d->basis_v), d->snap.move);
            for (int i = 0; i < 3; ++i) d->delta[i] = d->basis_u[i] * cu + d->basis_v[i] * cv;
            return true;
        }
        case Kind::Ring:
        case Kind::ViewRing: {
            double a;
            if (d->screen_angle) {
                float px, py, dd;
                if (!ProjectPx(view, f.pivot, &px, &py, &dd)) return false;
                a = std::atan2(static_cast<double>(my - py), static_cast<double>(mx - px));
            } else {
                float hit[3];
                if (!HitPlane(O, dir, f.pivot, d->axis, 0.02f, hit)) return false;
                const float w[3] = {hit[0] - f.pivot[0], hit[1] - f.pivot[1], hit[2] - f.pivot[2]};
                a = std::atan2(static_cast<double>(Dot(w, d->basis_v)), static_cast<double>(Dot(w, d->basis_u)));
            }
            double step = a - d->ang_prev;
            while (step > kPi) step -= 2.0 * kPi;
            while (step < -kPi) step += 2.0 * kPi;
            d->ang_prev = a;
            d->ang_total += step * (d->screen_angle ? d->rot_sign : 1.0f);
            double t = d->ang_total;
            if (d->snap.rot_deg > 1e-6f) {
                const double st = d->snap.rot_deg * kPi / 180.0;
                t = std::round(t / st) * st;
            }
            d->angle = static_cast<float>(t);
            return true;
        }
        case Kind::Uniform: {
            const float dd = (mx - d->m0[0]) - (my - d->m0[1]);
            float fac = Clamp(std::exp(dd / d->size_px), 0.01f, 100.0f);
            if (d->snap.scale > 1e-6f) fac = std::max(d->snap.scale, SnapTo(fac, d->snap.scale));
            d->factor[0] = d->factor[1] = d->factor[2] = fac;
            return true;
        }
        case Kind::None:
            break;
    }
    return false;
}

void Apply(const DragState& d, const Item* start, int n, Item* out) {
    const float* pv = d.frame.pivot;
    float R[16];
    if (d.handle.kind == Kind::Ring || d.handle.kind == Kind::ViewRing) RotationAbout(d.axis, d.angle, R);
    for (int i = 0; i < n; ++i) {
        Item& o = out[i];
        o = start[i];
        float* m = o.xf;
        const float rel[3] = {m[12] - pv[0], m[13] - pv[1], m[14] - pv[2]};
        switch (d.handle.kind) {
            case Kind::Axis:
                if (d.mode == Mode::Move) {
                    for (int k = 0; k < 3; ++k) m[12 + k] += d.delta[k];
                } else {
                    const int ai = d.handle.index;
                    const float f = d.factor[ai];
                    const float along = Dot(rel, d.frame.axes[ai]);
                    for (int k = 0; k < 3; ++k) m[12 + k] += (f - 1.0f) * along * d.frame.axes[ai][k];
                    int best = 0;
                    float bd = -1;
                    for (int r = 0; r < 3; ++r) {
                        float row[3] = {m[r * 4], m[r * 4 + 1], m[r * 4 + 2]};
                        Normalize(row);
                        const float dd = std::fabs(Dot(row, d.frame.axes[ai]));
                        if (dd > bd) bd = dd, best = r;
                    }
                    o.scale[best] *= f;
                }
                break;
            case Kind::Plane:
            case Kind::Screen:
                for (int k = 0; k < 3; ++k) m[12 + k] += d.delta[k];
                break;
            case Kind::Ring:
            case Kind::ViewRing: {
                // p' = (p - pv) * R + pv ; each rotation row r' = r * R
                for (int c = 0; c < 3; ++c) {
                    m[12 + c] = pv[c] + rel[0] * R[c] + rel[1] * R[4 + c] + rel[2] * R[8 + c];
                }
                for (int r = 0; r < 3; ++r) {
                    const float row[3] = {start[i].xf[r * 4], start[i].xf[r * 4 + 1], start[i].xf[r * 4 + 2]};
                    for (int c = 0; c < 3; ++c) m[r * 4 + c] = row[0] * R[c] + row[1] * R[4 + c] + row[2] * R[8 + c];
                }
                break;
            }
            case Kind::Uniform: {
                const float f = d.factor[0];
                for (int k = 0; k < 3; ++k) m[12 + k] = pv[k] + rel[k] * f, o.scale[k] *= f;
                break;
            }
            case Kind::None:
                break;
        }
    }
}

void Readout(const DragState& d, char* buf, int cap) {
    if (cap <= 0) return;
    buf[0] = 0;
    if (!d.active) return;
    switch (d.handle.kind) {
        case Kind::Axis:
            if (d.mode == Mode::Move) {
                snprintf(buf, cap, "%+.2f M", Dot(d.delta, d.axis));
            } else {
                snprintf(buf, cap, "X%.2f", d.factor[d.handle.index]);
            }
            break;
        case Kind::Plane:
        case Kind::Screen:
            snprintf(buf, cap, "%+.2f %+.2f %+.2f M", d.delta[0], d.delta[1], d.delta[2]);
            break;
        case Kind::Ring:
        case Kind::ViewRing:
            snprintf(buf, cap, "%+.1f DEG", d.angle * 180.0f / kPi);
            break;
        case Kind::Uniform:
            snprintf(buf, cap, "X%.2f", d.factor[0]);
            break;
        case Kind::None:
            break;
    }
}

}  // namespace jc3mod::gizmo
