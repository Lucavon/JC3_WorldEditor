// Offline test of the in-game gizmo pieces (features/gizmo_math, ld_draw, ld_gizmo): handle layout at constant pixel size, hit testing,
// move / rotate / scale drag maths for 1 and 3 items around the frame pivot (world and local), snap, degenerate views, the drag
// state machine (events, throttle, cancel) and the drawing (winding, finite, bar hit testing). No game.
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>

#include "features/gizmo_math.h"
#include "features/ld_draw.h"
#include "features/ld_gizmo.h"
#include "features/pick_math.h"

using namespace jc3mod::gizmo;

namespace {

int g_failed = 0;
void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}
bool Near(float a, float b, float eps = 1e-3f) { return std::fabs(a - b) <= eps; }
constexpr float kPi = 3.14159265358979f;

void Cross(const float* a, const float* b, float* o) {
    o[0] = a[1] * b[2] - a[2] * b[1], o[1] = a[2] * b[0] - a[0] * b[2], o[2] = a[0] * b[1] - a[1] * b[0];
}
void Norm(float* a) {
    const float l = std::sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2]);
    a[0] /= l, a[1] /= l, a[2] /= l;
}

View LookAt(const float eye[3], const float target[3], float w = 1920, float h = 1080, float fov_deg = 60) {
    View v{};
    float f[3] = {target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]};
    Norm(f);
    const float up[3] = {0, 1, 0};
    float r[3], u[3];
    Cross(f, up, r);
    Norm(r);
    Cross(r, f, u);
    const float m[16] = {r[0], r[1], r[2], 0, u[0], u[1], u[2], 0, -f[0], -f[1], -f[2], 0, eye[0], eye[1], eye[2], 1};
    memcpy(v.xf, m, sizeof m);
    v.fov_v = fov_deg * kPi / 180.0f;
    v.w = w, v.h = h, v.aspect = w / h;
    return v;
}

void Px(const View& v, float x, float y, float z, float* px, float* py) {
    const float p[3] = {x, y, z};
    float d;
    ProjectPx(v, p, px, py, &d);
}

Item MakeItem(float x, float y, float z, float yaw_deg = 0) {
    Item it;
    const float c = std::cos(yaw_deg * kPi / 180), s = std::sin(yaw_deg * kPi / 180);
    // rotation about +Y (row-vector convention): X row (c, 0, -s), Z row (s, 0, c)
    const float m[16] = {c, 0, -s, 0, 0, 1, 0, 0, s, 0, c, 0, x, y, z, 1};
    memcpy(it.xf, m, sizeof m);
    return it;
}

struct Counter {
    int tris = 0, bad_winding = 0, nonfinite = 0, texts = 0;
    float max_abs = 0;
    char last_text[64] = {0};
};
void CountTri(void* u, const float p[6], const float*) {
    auto* c = static_cast<Counter*>(u);
    ++c->tris;
    const float cross = (p[2] - p[0]) * (p[5] - p[1]) - (p[3] - p[1]) * (p[4] - p[0]);
    if (!(cross < 0)) ++c->bad_winding;
    for (int i = 0; i < 6; ++i) {
        if (!std::isfinite(p[i])) ++c->nonfinite;
        c->max_abs = std::fmax(c->max_abs, std::fabs(p[i]));
    }
}
void CountText(void* u, float, float, const char* s, const float*) {
    auto* c = static_cast<Counter*>(u);
    ++c->texts;
    snprintf(c->last_text, sizeof c->last_text, "%s", s);
}
Canvas MakeCanvas(Counter* c, float w = 1920, float h = 1080) {
    Canvas cv;
    cv.user = c, cv.tri = CountTri, cv.text = CountText, cv.w = w, cv.h = h, cv.font_px = 2;
    return cv;
}

const float kOrigin[3] = {0, 0, 0};

void TestProjection() {
    const float eye[3] = {3, 2, 10};
    const View v = LookAt(eye, kOrigin);
    const float p[3] = {3, 1, -2};
    float x, y, d, o[3], dir[3];
    Check(ProjectPx(v, p, &x, &y, &d), "project: point in front");
    Check(RayPx(v, x, y, o, dir), "ray from pixel");
    const float w[3] = {p[0] - o[0], p[1] - o[1], p[2] - o[2]};
    const float t = w[0] * dir[0] + w[1] * dir[1] + w[2] * dir[2];
    const float dist = std::sqrt((w[0] - t * dir[0]) * (w[0] - t * dir[0]) + (w[1] - t * dir[1]) * (w[1] - t * dir[1]) +
                                 (w[2] - t * dir[2]) * (w[2] - t * dir[2]));
    Check(dist < 1e-3f, "project / ray round trip");
    float o2[3], d2[3];
    jc3mod::pick_math::RayFromCamera(v.xf, v.fov_v, v.aspect, x / v.w, y / v.h, o2, d2);
    Check(Near(d2[0], dir[0], 1e-4f) && Near(d2[1], dir[1], 1e-4f) && Near(d2[2], dir[2], 1e-4f), "ray matches pick_math::RayFromCamera");
    const float behind[3] = {0, 0, 20};
    Check(!ProjectPx(v, behind, &x, &y, &d), "point behind the camera does not project");
}

void TestLayout() {
    Frame f;
    for (float dist : {5.0f, 50.0f, 400.0f}) {
        const float eye[3] = {0, 0, dist};
        const View v = LookAt(eye, kOrigin);
        const Layout L = BuildLayout(Mode::Move, f, v);
        Check(L.valid, "layout valid");
        const Geom& gx = L.g[0];
        const float len = std::hypot(gx.p[1][0] - L.pivot_px[0], gx.p[1][1] - L.pivot_px[1]);
        char msg[96];
        snprintf(msg, sizeof msg, "constant pixel size at %.0f m (arm %.1f px, size %.1f)", dist, len, L.size_px);
        Check(std::fabs(len - L.size_px) < 0.03f * L.size_px, msg);
    }
    const float eye[3] = {0, 0, 10};
    const View v = LookAt(eye, kOrigin);
    const Layout L = BuildLayout(Mode::Move, f, v);
    Check(L.g[2].alpha == 0.0f, "axis pointing at the camera is hidden");
    Check(L.g[0].alpha == 1.0f && L.g[1].alpha == 1.0f, "perpendicular axes fully visible");
    Check(L.g[5].alpha == 1.0f && L.g[3].alpha == 0.0f && L.g[4].alpha == 0.0f, "only the face-on plane is visible");
    const View vh = LookAt(eye, kOrigin, 3840, 2160);
    Check(BuildLayout(Mode::Move, f, vh).size_px > 1.9f * L.size_px, "size scales with the screen height");
    const float far_eye[3] = {0, 0, -10};
    const float tgt[3] = {0, 0, -20};
    const View vb = LookAt(far_eye, tgt);
    Check(!BuildLayout(Mode::Move, f, vb).valid, "pivot behind the camera: no layout");
    Check(!HitTest(BuildLayout(Mode::Move, f, vb), 960, 540).Valid(), "pivot behind the camera: no hit");
}

void TestHit() {
    Frame f;
    const float eye[3] = {0, 0, 10};
    const View v = LookAt(eye, kOrigin);
    const Layout L = BuildLayout(Mode::Move, f, v);
    const float cx = L.pivot_px[0], cy = L.pivot_px[1], S = L.size_px;
    HandleId h = HitTest(L, cx + 0.6f * S, cy);
    Check(h.kind == Kind::Axis && h.index == 0, "move: hit X axis");
    h = HitTest(L, cx + 0.6f * S, cy + 3);
    Check(h.kind == Kind::Axis && h.index == 0, "move: hit X axis a few px off");
    h = HitTest(L, cx, cy - 0.6f * S);
    Check(h.kind == Kind::Axis && h.index == 1, "move: hit Y axis (screen up)");
    h = HitTest(L, cx + 0.5f * S, cy + 0.5f * S * 0.0f + 40);
    Check(h.kind != Kind::Axis, "move: off-axis point is not an axis");
    h = HitTest(L, cx + 2, cy - 1);
    Check(h.kind == Kind::Screen, "move: centre = screen handle");
    // plane with normal Z spans axes x (0.3..0.65) and y: pixel = pivot + (0.475 S, -0.475 S)
    h = HitTest(L, cx + 0.475f * S, cy - 0.475f * S);
    Check(h.kind == Kind::Plane && h.index == 2, "move: hit the XY plane square");
    h = HitTest(L, cx + 3 * S, cy);
    Check(!h.Valid(), "move: far away hits nothing");
    h = HitTest(L, cx - 0.6f * S, cy);
    Check(!h.Valid(), "move: negative side of the axis has no handle");

    const Layout R = BuildLayout(Mode::Rotate, f, v);
    // ring Z (index 2) is face-on: radius 0.9 * arm, centre pivot; its point at angle 0 is on +X ... (u = axis 0)
    h = HitTest(R, cx + 0.9f * S, cy);
    Check(!HitTest(R, cx + 0.9f * S, cy).Valid() || HitTest(R, cx + 0.9f * S, cy).index == 2, "rotate: edge-on rings are faded and cannot steal the grab");
    h = HitTest(R, cx + 0.9f * S * 0.7071f, cy + 0.9f * S * 0.7071f);
    Check(h.kind == Kind::Ring && h.index == 2, "rotate: hit the Z ring");
    h = HitTest(R, cx + 1.05f * S * std::cos(0.7f), cy + 1.05f * S * std::sin(0.7f));
    Check(h.kind == Kind::ViewRing, "rotate: hit the view ring");
    h = HitTest(R, cx, cy);
    Check(!h.Valid() || h.kind == Kind::Ring, "rotate: centre grabs nothing but possibly an edge-on ring");

    const Layout Sc = BuildLayout(Mode::Scale, f, v);
    h = HitTest(Sc, cx + 0.5f * S, cy);
    Check(h.kind == Kind::Axis && h.index == 0, "scale: hit X axis");
    h = HitTest(Sc, cx + 3, cy + 2);
    Check(h.kind == Kind::Uniform, "scale: centre = uniform");
    h = HitTest(Sc, cx + S + 6, cy);
    Check(h.kind == Kind::Axis && h.index == 0, "scale: the tip box is grabbable");
}

Snap NoSnap() { return Snap{}; }

void TestMove() {
    Frame f;
    const float eye[3] = {0, 0, 10};
    const View v = LookAt(eye, kOrigin);
    Item it = MakeItem(0, 0, 0), out;
    DragState d;
    float x0, y0, x1, y1;
    Px(v, 1, 0, 0, &x0, &y0);
    Check(BeginDrag(&d, HandleId{Kind::Axis, 0}, Mode::Move, f, v, x0, y0, NoSnap()), "move axis: begin");
    Px(v, 4, 0, 0, &x1, &y1);
    Check(UpdateDrag(&d, v, x1, y1), "move axis: update");
    Check(Near(d.delta[0], 3.0f, 0.01f) && Near(d.delta[1], 0) && Near(d.delta[2], 0), "move axis: dragged 3 m along X");
    Apply(d, &it, 1, &out);
    Check(Near(out.xf[12], 3.0f, 0.01f) && Near(out.xf[13], 0) && Near(out.xf[14], 0), "move axis: item moved");
    Px(v, 4, 2, 0, &x1, &y1);
    UpdateDrag(&d, v, x1, y1);
    Check(d.delta[1] == 0 && d.delta[2] == 0 && d.delta[0] > 2.6f && d.delta[0] < 3.2f, "move axis: off-axis cursor stays on the axis");
    Snap s;
    s.move = 0.5f;
    Px(v, 1, 0, 0, &x0, &y0);
    BeginDrag(&d, HandleId{Kind::Axis, 0}, Mode::Move, f, v, x0, y0, s);
    Px(v, 3.3f, 0, 0, &x1, &y1);
    UpdateDrag(&d, v, x1, y1);
    Check(Near(d.delta[0], 2.5f, 1e-4f), "move axis: snap 0.5 m (2.3 -> 2.5)");

    // plane
    Px(v, 0.5f, 0.5f, 0, &x0, &y0);
    Check(BeginDrag(&d, HandleId{Kind::Plane, 2}, Mode::Move, f, v, x0, y0, NoSnap()), "move plane: begin");
    Px(v, 1.5f, 2.5f, 0, &x1, &y1);
    UpdateDrag(&d, v, x1, y1);
    Check(Near(d.delta[0], 1.0f, 0.01f) && Near(d.delta[1], 2.0f, 0.01f) && Near(d.delta[2], 0, 1e-4f), "move plane XY: (1, 2, 0)");
    // screen centre with a tilted camera
    const float eye2[3] = {6, 5, 8};
    const View v2 = LookAt(eye2, kOrigin);
    Px(v2, 0, 0, 0, &x0, &y0);
    Check(BeginDrag(&d, HandleId{Kind::Screen, -1}, Mode::Move, f, v2, x0, y0, NoSnap()), "move screen: begin");
    UpdateDrag(&d, v2, x0 + 80, y0 - 40);
    const float* back = v2.xf + 8;
    Check(Near(d.delta[0] * back[0] + d.delta[1] * back[1] + d.delta[2] * back[2], 0, 1e-3f) &&
              (std::fabs(d.delta[0]) + std::fabs(d.delta[1]) + std::fabs(d.delta[2])) > 0.1f,
          "move screen: translation lies in the screen plane");

    // axis along the view: cannot start
    const float eye3[3] = {10, 0, 0};
    const View v3 = LookAt(eye3, kOrigin);
    Check(!BeginDrag(&d, HandleId{Kind::Axis, 0}, Mode::Move, f, v3, 960, 540, NoSnap()), "move axis along the view direction: refused");
}

float Deg(float r) { return r * 180.0f / kPi; }

void TestRotate() {
    Frame f;
    DragState d;
    const float eye[3] = {0, 10, 0.5f};
    const View v = LookAt(eye, kOrigin);
    float x0, y0, x1, y1;
    auto ring_pt = [&](float a_deg, float* px, float* py) {  // Y ring: u = z, v = x
        const float a = a_deg * kPi / 180;
        Px(v, 1.2f * std::sin(a), 0, 1.2f * std::cos(a), px, py);
    };
    ring_pt(0, &x0, &y0);
    Check(BeginDrag(&d, HandleId{Kind::Ring, 1}, Mode::Rotate, f, v, x0, y0, NoSnap()) && !d.screen_angle, "rotate Y ring from above: plane method");
    ring_pt(90, &x1, &y1);
    UpdateDrag(&d, v, x1, y1);
    Check(Near(Deg(d.angle), 90.0f, 0.1f), "rotate: cursor 90 deg round the ring = +90 deg");
    Item it = MakeItem(2, 0, 0), out;
    Apply(d, &it, 1, &out);
    Check(Near(out.xf[12], 0, 1e-3f) && Near(out.xf[14], -2, 1e-3f), "rotate: (2,0,0) about Y by +90 -> (0,0,-2)");
    Check(Near(out.xf[0], 0, 1e-3f) && Near(out.xf[2], -1, 1e-3f), "rotate: orientation rotated too");
    // winding through > 180 degrees
    for (float a : {60.0f, 120.0f, 180.0f, 240.0f, 300.0f, 380.0f}) {
        ring_pt(a, &x1, &y1);
        UpdateDrag(&d, v, x1, y1);
    }
    Check(Near(Deg(d.angle), 380.0f, 0.5f), "rotate: accumulates past 360 degrees");
    Snap s;
    s.rot_deg = 15;
    ring_pt(0, &x0, &y0);
    BeginDrag(&d, HandleId{Kind::Ring, 1}, Mode::Rotate, f, v, x0, y0, s);
    ring_pt(100, &x1, &y1);
    ring_pt(50, &x1, &y1);
    UpdateDrag(&d, v, x1, y1);
    ring_pt(100, &x1, &y1);
    UpdateDrag(&d, v, x1, y1);
    Check(Near(Deg(d.angle), 105.0f, 0.05f), "rotate: snap 15 deg (100 -> 105)");

    // edge-on ring: screen-angle method, both camera sides follow the cursor the same way
    for (float ey : {3.0f, -3.0f}) {
        const float e2[3] = {0, ey, 10};
        const View v2 = LookAt(e2, kOrigin);
        auto pt = [&](float a_deg, float* px, float* py) {
            const float a = a_deg * kPi / 180;
            Px(v2, 1.2f * std::sin(a), 0, 1.2f * std::cos(a), px, py);
        };
        pt(0, &x0, &y0);
        const bool ok = BeginDrag(&d, HandleId{Kind::Ring, 1}, Mode::Rotate, f, v2, x0, y0, NoSnap());
        Check(ok && d.screen_angle, "rotate edge-on ring: screen-angle method");
        // follow the world point round (every 5 degrees up to 60) like a cursor would
        for (float a = 5; a <= 60; a += 5) {
            pt(a, &x1, &y1);
            UpdateDrag(&d, v2, x1, y1);
        }
        const float ang = Deg(d.angle);
        char msg[96];
        snprintf(msg, sizeof msg, "rotate edge-on (camera y %+.0f): +60 deg of world motion gives %.1f deg, same sign", ey, ang);
        Check(ang > 20.0f && ang < 120.0f, msg);
    }
    // view ring: counter-clockwise on screen = +angle about the back vector
    const float e3[3] = {0, 0, 10};
    const View v3 = LookAt(e3, kOrigin);
    Px(v3, 0, 0, 0, &x0, &y0);
    BeginDrag(&d, HandleId{Kind::ViewRing, -1}, Mode::Rotate, f, v3, x0 + 100, y0, NoSnap());
    UpdateDrag(&d, v3, x0, y0 - 100);
    Check(Near(Deg(d.angle), 90.0f, 0.2f), "view ring: right -> up on screen = +90 deg about the view axis");
}

void TestScale() {
    Frame f;
    DragState d;
    const float eye[3] = {0, 0, 10};
    const View v = LookAt(eye, kOrigin);
    float cx, cy;
    Px(v, 0, 0, 0, &cx, &cy);
    const Layout L = BuildLayout(Mode::Scale, f, v);
    const float S = L.size_px;
    Check(BeginDrag(&d, HandleId{Kind::Axis, 0}, Mode::Scale, f, v, cx + 0.5f * S, cy, NoSnap()), "scale axis: begin");
    UpdateDrag(&d, v, cx + 1.0f * S, cy);
    Check(Near(d.factor[0], 2.0f, 1e-3f) && d.factor[1] == 1.0f && d.factor[2] == 1.0f, "scale axis: twice the distance = x2 on that axis");
    UpdateDrag(&d, v, cx - 100, cy);
    Check(d.factor[0] == 0.01f, "scale axis: crossing the pivot clamps at 0.01 (no mirroring)");
    Snap s;
    s.scale = 0.25f;
    BeginDrag(&d, HandleId{Kind::Axis, 0}, Mode::Scale, f, v, cx + S, cy, s);
    UpdateDrag(&d, v, cx + 1.4f * S, cy);
    Check(Near(d.factor[0], 1.5f, 1e-4f), "scale axis: snap 0.25 (1.4 -> 1.5)");
    BeginDrag(&d, HandleId{Kind::Uniform, -1}, Mode::Scale, f, v, cx, cy, NoSnap());
    UpdateDrag(&d, v, cx + S * std::log(2.0f), cy);
    Check(Near(d.factor[0], 2.0f, 1e-3f) && Near(d.factor[1], 2.0f, 1e-3f), "scale uniform: right drag by S*ln2 = x2");
    UpdateDrag(&d, v, cx, cy + S * std::log(2.0f));
    Check(Near(d.factor[0], 0.5f, 1e-3f), "scale uniform: down drag shrinks");

    // apply, N = 1: only the item's scale, position fixed at the pivot
    Item it = MakeItem(0, 0, 0), out;
    BeginDrag(&d, HandleId{Kind::Axis, 0}, Mode::Scale, f, v, cx + S, cy, NoSnap());
    UpdateDrag(&d, v, cx + 2 * S, cy);
    Apply(d, &it, 1, &out);
    Check(Near(out.scale[0], 2.0f, 1e-3f) && out.scale[1] == 1.0f && out.scale[2] == 1.0f && Near(out.xf[12], 0), "scale N=1: item scale x2 on X only");
}

void TestMulti() {
    Item items[3] = {MakeItem(0, 0, 0), MakeItem(2, 0, 0, 90), MakeItem(0, 1, 4)};
    Item out[3];
    // frame: world and local (primary = item 1, yaw 90)
    Frame fw = ComputeFrame(items, 3, 1, Space::World);
    Check(Near(fw.pivot[0], 2.0f / 3) && Near(fw.pivot[1], 1.0f / 3) && Near(fw.pivot[2], 4.0f / 3), "N=3: pivot = mean of positions");
    Check(fw.axes[0][0] == 1 && fw.axes[1][1] == 1 && fw.axes[2][2] == 1, "N=3 world: identity axes");
    Frame fl = ComputeFrame(items, 3, 1, Space::Local);
    Check(Near(fl.axes[0][0], 0, 1e-4f) && Near(fl.axes[0][2], -1, 1e-4f) && Near(fl.axes[2][0], 1, 1e-4f), "N=3 local: axes follow the primary item (yaw 90)");

    const float eye[3] = {0, 8, 10};
    const float tgt[3] = {0.7f, 0, 1.3f};
    const View v = LookAt(eye, tgt);
    DragState d;
    float x0, y0, x1, y1;
    // move along the LOCAL x axis (world -z): all items shift equally
    Px(v, fl.pivot[0], fl.pivot[1], fl.pivot[2] - 1, &x0, &y0);
    Check(BeginDrag(&d, HandleId{Kind::Axis, 0}, Mode::Move, fl, v, x0, y0, NoSnap()), "N=3 local move: begin");
    Px(v, fl.pivot[0], fl.pivot[1], fl.pivot[2] - 3, &x1, &y1);
    UpdateDrag(&d, v, x1, y1);
    Apply(d, items, 3, out);
    bool same = true;
    for (int i = 0; i < 3; ++i) {
        same = same && Near(out[i].xf[12] - items[i].xf[12], d.delta[0], 1e-4f) && Near(out[i].xf[14] - items[i].xf[14], d.delta[2], 1e-4f);
    }
    Check(same && Near(d.delta[2], -2.0f, 0.05f) && Near(d.delta[0], 0, 0.05f), "N=3 local move: every item moved by the same -2 m along local x");
    Check(Near(out[1].xf[0], items[1].xf[0]) && Near(out[1].xf[2], items[1].xf[2]), "N=3 move: orientations untouched");

    // rotate about the world Y axis through the pivot, 90 degrees
    const float e2[3] = {0.7f, 12, 1.4f};
    const View v2 = LookAt(e2, tgt);
    auto ring_pt = [&](float a_deg, float* px, float* py) {
        const float a = a_deg * kPi / 180;
        Px(v2, fw.pivot[0] + 3 * std::sin(a), fw.pivot[1], fw.pivot[2] + 3 * std::cos(a), px, py);
    };
    ring_pt(0, &x0, &y0);
    BeginDrag(&d, HandleId{Kind::Ring, 1}, Mode::Rotate, fw, v2, x0, y0, NoSnap());
    ring_pt(90, &x1, &y1);
    UpdateDrag(&d, v2, x1, y1);
    Apply(d, items, 3, out);
    bool dist_ok = true;
    for (int i = 0; i < 3; ++i) {
        const float a[3] = {items[i].xf[12] - fw.pivot[0], items[i].xf[13] - fw.pivot[1], items[i].xf[14] - fw.pivot[2]};
        const float b[3] = {out[i].xf[12] - fw.pivot[0], out[i].xf[13] - fw.pivot[1], out[i].xf[14] - fw.pivot[2]};
        dist_ok = dist_ok && Near(std::hypot(a[0], a[2]), std::hypot(b[0], b[2]), 1e-3f) && Near(a[1], b[1], 1e-4f);
    }
    Check(dist_ok, "N=3 rotate: distances to the pivot preserved");
    // item 0 offset from pivot (-2/3, -1/3, -4/3) rotated +90 about Y -> (x, z) -> (z... ) : p' = (p.z, y, -p.x)
    Check(Near(out[0].xf[12], fw.pivot[0] + (-4.0f / 3), 1e-3f) && Near(out[0].xf[14], fw.pivot[2] + 2.0f / 3, 1e-3f), "N=3 rotate: item 0 swung round the pivot");
    Check(Near(out[0].xf[0], 0, 1e-3f) && Near(out[0].xf[2], -1, 1e-3f), "N=3 rotate: item 0 orientation rotated");
    // item 1 had yaw 90: rotating by another 90 -> yaw 180: row0 (-1, 0, 0)
    Check(Near(out[1].xf[0], -1, 1e-3f) && Near(out[1].xf[2], 0, 1e-3f), "N=3 rotate: item 1 yaw 90 -> 180");

    // uniform scale x2 about the pivot
    float cx, cy;
    Px(v, fw.pivot[0], fw.pivot[1], fw.pivot[2], &cx, &cy);
    const Layout L = BuildLayout(Mode::Scale, fw, v);
    BeginDrag(&d, HandleId{Kind::Uniform, -1}, Mode::Scale, fw, v, cx, cy, NoSnap());
    UpdateDrag(&d, v, cx + L.size_px * std::log(2.0f), cy);
    Apply(d, items, 3, out);
    bool sc_ok = true;
    for (int i = 0; i < 3; ++i) {
        for (int k = 0; k < 3; ++k) {
            sc_ok = sc_ok && Near(out[i].xf[12 + k] - fw.pivot[k], 2.0f * (items[i].xf[12 + k] - fw.pivot[k]), 1e-3f) && Near(out[i].scale[k], 2.0f, 1e-3f);
        }
    }
    Check(sc_ok, "N=3 uniform scale: offsets from the pivot and item scales doubled");

    // per-axis scale along local x (world -z): positions stretch along it, the best-aligned item axis scales
    Frame f2 = fl;
    const Layout L2 = BuildLayout(Mode::Scale, f2, v);
    const Geom& g = L2.g[0];
    BeginDrag(&d, HandleId{Kind::Axis, 0}, Mode::Scale, f2, v, g.p[1][0], g.p[1][1], NoSnap());
    const float vx = g.p[1][0] - L2.pivot_px[0], vy = g.p[1][1] - L2.pivot_px[1];
    UpdateDrag(&d, v, L2.pivot_px[0] + 2 * vx, L2.pivot_px[1] + 2 * vy);
    Apply(d, items, 3, out);
    const float fct = d.factor[0];
    bool ax_ok = Near(fct, 2.0f, 0.02f);
    for (int i = 0; i < 3; ++i) {
        const float rel[3] = {items[i].xf[12] - f2.pivot[0], items[i].xf[13] - f2.pivot[1], items[i].xf[14] - f2.pivot[2]};
        const float along = rel[0] * f2.axes[0][0] + rel[1] * f2.axes[0][1] + rel[2] * f2.axes[0][2];
        ax_ok = ax_ok && Near(out[i].xf[14], items[i].xf[14] + (fct - 1) * along * f2.axes[0][2], 1e-3f) && Near(out[i].xf[13], items[i].xf[13], 1e-4f);
    }
    Check(ax_ok, "N=3 local per-axis scale: positions stretched along the frame axis only");
    Check(Near(out[1].scale[0], fct, 1e-3f) && out[1].scale[1] == 1.0f, "N=3 local per-axis scale: primary item scale X x factor");
}

struct Events {
    int xf_drag = 0, xf_end = 0, xf_cancel = 0, applies = 0, final_applies = 0, changed = 0, toggles = 0;
    float last_x = 0;
    Mode mode = Mode::Move;
    Space space = Space::World;
    bool snap = false;
};

void Wire(Gizmo& g, Events& e) {
    Callbacks cb;
    cb.on_xf = [&e](const XfEvent& x) {
        if (x.phase == Phase::Drag) ++e.xf_drag;
        if (x.phase == Phase::End) ++e.xf_end;
        if (x.phase == Phase::Cancel) ++e.xf_cancel;
        e.last_x = x.items[0].xf[12];
    };
    cb.on_apply = [&e](const Item* it, int, bool fin) {
        ++e.applies;
        if (fin) ++e.final_applies;
        e.last_x = it[0].xf[12];
    };
    cb.on_changed = [&e](Mode m, Space s, bool sn) {
        ++e.changed;
        e.mode = m, e.space = s, e.snap = sn;
    };
    cb.on_input_toggle = [&e]() { ++e.toggles; };
    g.SetCallbacks(cb);
}

void TestStateMachine() {
    Gizmo g;
    Events e;
    Wire(g, e);
    const float eye[3] = {0, 0, 10};
    const View v = LookAt(eye, kOrigin);
    g.SetView(v);
    Item it = MakeItem(0, 0, 0);
    it.oid = 0xABC;
    g.SetSelection(&it, 1, 0, true);
    g.SetInputMouse(true);
    float cx, cy, tx, ty;
    Px(v, 0, 0, 0, &cx, &cy);
    const Layout L = BuildLayout(Mode::Move, Frame{}, v);
    const float S = L.size_px;
    Check(g.WantsMouseAt(cx + 0.6f * S, cy), "state: handle under the cursor wants the mouse");
    Check(!g.WantsMouseAt(cx + 3 * S, cy + 3 * S), "state: empty space does not");
    Check(!g.OnMouseButton(0, true, cx + 3 * S, cy + 3 * S, 1000), "state: click on empty space is not consumed (host picks)");
    Check(g.OnMouseMove(cx + 0.6f * S, cy, 1000), "state: hover reports a handle");
    Check(g.OnMouseButton(0, true, cx + 0.6f * S, cy, 1000) && g.Dragging(), "state: press on the X axis starts a drag");
    Check(!g.SetSelection(&it, 1, 0, true), "state: SetSelection is refused mid-drag");
    Px(v, 0.6f * L.world_arm, 0, 0, &tx, &ty);
    // 40 mouse moves within 40 ms: 1 m total along X
    const float x_start = cx + 0.6f * S;
    float x1, y1;
    Px(v, 0.6f * L.world_arm + 1.0f, 0, 0, &x1, &y1);
    for (int i = 1; i <= 40; ++i) g.OnMouseMove(x_start + (x1 - x_start) * i / 40, cy, 1000 + i);
    Check(e.applies == 40, "state: live apply on every mouse move");
    Check(e.xf_drag == 1, "state: xf drag events throttled (1 in 40 ms)");
    g.Tick(1100);
    Check(e.xf_drag == 2, "state: Tick sends the trailing drag event");
    Check(Near(e.last_x, 1.0f, 0.02f), "state: last event carries the dragged position (1 m)");
    Check(g.OnMouseButton(0, false, x1, cy, 1200) && !g.Dragging(), "state: release ends the drag");
    Check(e.xf_end == 1 && e.final_applies == 1 && Near(e.last_x, 1.0f, 0.02f), "state: one End event with the final transform");
    Check(g.HasSelection(), "state: selection kept");

    // the handle follows the object: a second drag starts from the new place
    Px(v, 1.0f, 0, 0, &cx, &cy);
    Events e2;
    Wire(g, e2);
    // cancel by right click
    g.OnMouseButton(0, true, cx + 0.6f * S, cy, 2000);
    g.OnMouseMove(cx + 0.6f * S + 50, cy, 2010);
    Check(g.OnMouseButton(1, true, cx, cy, 2020) && !g.Dragging(), "state: right click cancels the drag");
    Check(e2.xf_cancel == 1 && e2.xf_end == 0 && e2.final_applies == 1 && Near(e2.last_x, 1.0f, 1e-3f), "state: cancel restores the start transform");
    // cancel by Esc
    g.OnMouseButton(0, true, cx + 0.6f * S, cy, 3000);
    g.OnMouseMove(cx + 0.6f * S + 30, cy, 3010);
    Check(g.OnKey(Key::Escape, 3020) && !g.Dragging() && e2.xf_cancel == 2, "state: Esc cancels the drag");
    Check(!g.OnKey(Key::Escape, 3030), "state: Esc without a drag is left to the host");
    // a lost release: the next press on empty space ends the stale drag and is the host's click (deselect), not eaten
    g.OnMouseButton(0, true, cx + 0.6f * S, cy, 3100);
    g.OnMouseMove(cx + 0.6f * S + 20, cy, 3110);
    const int ends = e2.xf_end;
    Check(!g.OnMouseButton(0, true, cx + 3 * S, cy + 3 * S, 3200) && !g.Dragging() && e2.xf_end == ends + 1,
          "state: a press during a stale drag ends it and is not consumed");
    Item back = MakeItem(1, 0, 0);  // that drag moved it: back to 1 m for the checks below
    back.oid = 0xABC;
    g.SetSelection(&back, 1, 0, true);
    // click without moving: no edit events
    Events e3;
    Wire(g, e3);
    g.OnMouseButton(0, true, cx + 0.6f * S, cy, 4000);
    g.OnMouseButton(0, false, cx + 0.6f * S, cy, 4010);
    Check(e3.xf_end == 0 && e3.xf_cancel == 0 && e3.applies == 0, "state: a click on a handle without moving sends nothing");

    // bar and keys
    const BarLayout bar = MakeBarLayout(v.w, v.h);
    auto bx = [&](int b) { return (bar.btn[b][0] + bar.btn[b][2]) * 0.5f; };
    auto by = [&](int b) { return (bar.btn[b][1] + bar.btn[b][3]) * 0.5f; };
    Check(g.OnMouseButton(0, true, bx(kBtnRotate), by(kBtnRotate), 5000) && g.GetMode() == Mode::Rotate && e3.mode == Mode::Rotate, "bar: rotate icon switches the mode");
    g.OnMouseButton(0, false, bx(kBtnRotate), by(kBtnRotate), 5010);
    g.OnMouseButton(0, true, bx(kBtnScale), by(kBtnScale), 5020);
    Check(g.GetMode() == Mode::Scale, "bar: scale icon");
    g.OnMouseButton(0, true, bx(kBtnSpace), by(kBtnSpace), 5030);
    Check(g.GetSpace() == Space::Local && e3.space == Space::Local, "bar: space icon toggles local");
    g.OnMouseButton(0, true, bx(kBtnSnap), by(kBtnSnap), 5040);
    Check(g.SnapOn() && e3.snap, "bar: snap icon toggles snap");
    g.OnMouseButton(0, true, bx(kBtnInput), by(kBtnInput), 5050);
    Check(e3.toggles == 1, "bar: input icon asks the host to toggle the input mode");
    Check(g.OnMouseButton(0, true, bar.x0 + 1, bar.y0 + 1, 5060), "bar: a click on the bar background is consumed too");
    Check(g.OnKey(Key::Num1, 5070) && g.GetMode() == Mode::Move, "key 1 = move");
    g.OnKey(Key::Tab, 5080);
    Check(g.GetMode() == Mode::Rotate, "key Tab cycles move -> rotate");
    g.OnKey(Key::Tab, 5090);
    g.OnKey(Key::Tab, 5100);
    Check(g.GetMode() == Mode::Move, "key Tab wraps scale -> move");
    g.OnKey(Key::Q, 5110);
    Check(g.GetSpace() == Space::World, "key Q toggles space");

    // snap through the state machine
    g.SetSnapOn(true);
    g.SetSnap(Snap{0.5f, 15, 0.1f});
    g.SetMode(Mode::Move);
    Events e4;
    Wire(g, e4);
    g.OnMouseButton(0, true, cx + 0.6f * S, cy, 6000);
    Px(v, 1.0f + 0.6f * L.world_arm + 0.8f, 0, 0, &x1, &y1);
    g.OnMouseMove(x1, cy, 6010);
    g.OnMouseButton(0, false, x1, cy, 6020);
    Check(Near(std::fmod(e4.last_x - 1.0f, 0.5f), 0, 1e-3f) || Near(std::fabs(std::fmod(e4.last_x - 1.0f, 0.5f)), 0.5f, 1e-3f), "state: snapped move lands on 0.5 m steps");

    // per-mode availability
    g.SetInputMouse(true);
    g.SetSelection(&it, 1, 0, true);
    g.SetMode(Mode::Move);
    Events e5;
    Wire(g, e5);
    g.SetModeAllowed(Mode::Scale, false, "SCALE APPLIES ON BUILD");
    Check(!g.ModeAllowed(Mode::Scale) && g.ModeAllowed(Mode::Rotate), "allowed: scale disabled");
    g.OnKey(Key::Num3, 9000);
    Check(g.GetMode() == Mode::Move, "allowed: key 3 skips a disallowed mode");
    g.OnKey(Key::Tab, 9010);
    g.OnKey(Key::Tab, 9020);
    Check(g.GetMode() == Mode::Move, "allowed: Tab cycles move -> rotate -> move");
    const int changed_before = e5.changed;
    g.OnMouseButton(0, true, bx(kBtnScale), by(kBtnScale), 9030);
    Check(g.GetMode() == Mode::Move && e5.changed == changed_before, "allowed: clicking the greyed icon is eaten, no change");
    g.SetMode(Mode::Scale);
    g.SetModeAllowed(Mode::Scale, false, "X");
    Check(g.GetMode() == Mode::Move, "allowed: current mode disallowed -> first allowed takes over");
    g.SetMode(Mode::Scale);  // forced by the host: handles must stay off
    Check(!g.WantsMouseAt(cx + 0.6f * S, cy), "allowed: no handles in a disallowed mode");
    Counter ca, cb;
    {
        Canvas c1 = MakeCanvas(&ca);
        g.Draw(c1);
    }
    g.SetModeAllowed(Mode::Scale, true, nullptr);
    {
        Canvas c2 = MakeCanvas(&cb);
        g.Draw(c2);
    }
    Check(cb.tris > ca.tris + 8, "allowed: disallowed mode draws no handles");
    g.SetModeAllowed(Mode::Move, false, "A");
    g.SetModeAllowed(Mode::Rotate, false, "B");
    g.SetModeAllowed(Mode::Scale, false, "C");
    g.OnKey(Key::Tab, 9040);  // all disallowed: must not hang
    g.SetSelection(&it, 1, 0, true);
    Check(g.ModeAllowed(Mode::Move) && g.ModeAllowed(Mode::Scale), "allowed: SetSelection resets availability");

    // fly mode: nothing is interactive
    g.SetInputMouse(false);
    Check(!g.OnMouseButton(0, true, cx + 0.6f * S, cy, 7000) && !g.Dragging(), "fly mode: gizmo ignores the mouse");
    // not editable: no handles
    g.SetInputMouse(true);
    g.SetSelection(&it, 1, 0, false);
    Check(!g.OnMouseButton(0, true, cx + 0.6f * S, cy, 8000), "not editable: no handle grabbed");
}

void TestDraw() {
    Gizmo g;
    const float eye[3] = {2, 3, 9};
    const View v = LookAt(eye, kOrigin);
    g.SetView(v);
    Item items[3] = {MakeItem(0, 0, 0), MakeItem(1, 0, 1), MakeItem(-1, 0, 2)};
    g.SetInputMouse(true);
    Counter bar_only;
    {
        Canvas c = MakeCanvas(&bar_only);
        g.Draw(c);
    }
    Check(bar_only.tris > 100 && bar_only.bad_winding == 0 && bar_only.nonfinite == 0, "draw: bar only (no selection) draws, all triangles in the painter's winding, finite");
    g.SetSelection(items, 3, 0, true);
    for (Mode m : {Mode::Move, Mode::Rotate, Mode::Scale}) {
        g.SetMode(m);
        Counter c1;
        Canvas c = MakeCanvas(&c1);
        g.Draw(c);
        char msg[96];
        snprintf(msg, sizeof msg, "draw: gizmo mode %d adds triangles (%d vs %d bar)", static_cast<int>(m), c1.tris, bar_only.tris);
        Check(c1.tris > bar_only.tris + 8 && c1.bad_winding == 0 && c1.nonfinite == 0 && c1.max_abs < 1e5f, msg);
    }
    // behind the camera: just the bar
    const float e2[3] = {0, 0, -10}, t2[3] = {0, 0, -20};
    g.SetView(LookAt(e2, t2));
    Counter c3;
    Canvas c = MakeCanvas(&c3);
    g.Draw(c);
    Check(c3.tris == bar_only.tris, "draw: pivot behind the camera draws only the bar");

    // dragging shows the readout text and the active handle only
    g.SetView(v);
    g.SetMode(Mode::Move);
    float cx, cy;
    Px(v, 0, 0, 0, &cx, &cy);
    const Layout L = BuildLayout(Mode::Move, ComputeFrame(items, 3, 0, Space::World), v);
    float ax, ay;
    const Frame fr = ComputeFrame(items, 3, 0, Space::World);
    Px(v, fr.pivot[0] + 0.6f * L.world_arm, fr.pivot[1], fr.pivot[2], &ax, &ay);
    g.OnMouseButton(0, true, ax, ay, 100);
    g.OnMouseMove(ax + 30, ay, 110);
    Counter c4;
    Canvas c4c = MakeCanvas(&c4);
    g.Draw(c4c);
    Check(g.Dragging() && c4.texts >= 1 && c4.last_text[0] != 0, "draw: drag readout text is drawn");
    g.Cancel();

    // bar geometry at several resolutions
    for (float w : {1280.0f, 1920.0f, 3840.0f}) {
        const float h = w * 9 / 16;
        const BarLayout b = MakeBarLayout(w, h);
        bool ok = b.x0 >= 0 && b.x1 <= w && b.y1 < h * 0.12f;
        for (int i = 0; i < kBtnCount; ++i) {
            ok = ok && BarHit(b, (b.btn[i][0] + b.btn[i][2]) * 0.5f, (b.btn[i][1] + b.btn[i][3]) * 0.5f) == i;
            if (i) ok = ok && b.btn[i][0] >= b.btn[i - 1][2];
        }
        char msg[64];
        snprintf(msg, sizeof msg, "bar: layout fits and hit-tests at %.0fx%.0f", w, h);
        Check(ok, msg);
    }
    Check(BarHit(MakeBarLayout(1920, 1080), 960, 700) == kBtnNone, "bar: no hit away from the bar");
}

}  // namespace

int main() {
    TestProjection();
    TestLayout();
    TestHit();
    TestMove();
    TestRotate();
    TestScale();
    TestMulti();
    TestStateMachine();
    TestDraw();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASSED", g_failed);
    return g_failed ? 1 : 0;
}
