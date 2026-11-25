// Offline test of the level design (LD-a) pieces that need no game: features/level_design_math.h.
//   - the `ld` / `flycam` / `cam goto` / `marker` command grammar (the editor sends exactly these lines)
//   - the fly camera step (mouse look, WASD along the view, Space / Ctrl, Shift boost, Alt x0.25, diagonals not faster)
//   - Rico's follow target (4 m behind / 2 m below) and the marker's world -> screen projection
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "features/level_design_math.h"

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

bool Near(float a, float b, float eps = 1e-3f) { return std::fabs(a - b) <= eps; }

std::vector<std::string> Words(const std::string& line) {
    std::vector<std::string> w;
    for (size_t i = 0; i < line.size();) {
        while (i < line.size() && line[i] == ' ') ++i;
        size_t j = i;
        while (j < line.size() && line[j] != ' ') ++j;
        if (j > i) w.push_back(line.substr(i, j - i));
        i = j;
    }
    return w;
}

bool P(const std::string& line, jc3mod::ld::Cmd* c, std::string* err = nullptr) {
    std::string e;
    const bool ok = jc3mod::ld::Parse(Words(line), c, err ? err : &e);
    return ok;
}

}  // namespace

int main() {
    using namespace jc3mod;
    using jc3mod::ld::Cmd;
    Cmd c;
    std::string err;

    // --- grammar: exactly what the editor sends ---
    Check(P("ld on hud=0 spawns=0 trains=0 time=0 weather=0 flycam=1", &c) && c.kind == Cmd::kOn && c.named[ld::kHud] &&
              c.named[ld::kFlycam] && !c.val[ld::kHud] && c.val[ld::kFlycam] && !c.val[ld::kWeather],
          "ld on with all six caps");
    Check(P("ld on", &c) && c.kind == Cmd::kOn && !c.named[ld::kHud], "ld on without caps");
    Check(P("ld on hud=1", &c) && c.named[ld::kHud] && c.val[ld::kHud] && !c.named[ld::kSpawns], "ld on names one cap");
    Check(!P("ld on hud=2", &c, &err) && !err.empty() && !P("ld on bogus=1", &c) && !P("ld on hud", &c), "ld on rejects bad caps");
    Check(P("ld off", &c) && c.kind == Cmd::kOff, "ld off");
    Check(P("ld status", &c) && c.kind == Cmd::kStatus, "ld status");
    Check(P("ld set spawns 1", &c) && c.kind == Cmd::kSet && c.cap == ld::kSpawns && c.bit, "ld set spawns 1");
    Check(P("ld set flycam 0", &c) && c.cap == ld::kFlycam && !c.bit, "ld set flycam 0");
    Check(!P("ld set nope 1", &c) && !P("ld set hud 5", &c) && !P("ld set hud", &c) && !P("ld", &c) && !P("ld bogus", &c),
          "ld set / bare ld rejected");
    Check(P("flycam speed 40.0", &c) && c.kind == Cmd::kFlycamSpeed && Near(c.speed, 40.0f), "flycam speed 40.0");
    Check(!P("flycam speed 0", &c) && !P("flycam speed x", &c) && !P("flycam speed 99999", &c), "flycam speed range");
    Check(P("flycam 0", &c) && c.kind == Cmd::kSet && c.cap == ld::kFlycam && !c.bit, "flycam 0");
    Check(P("cam goto 1.5 1100 -20", &c) && c.kind == Cmd::kGoto && c.nv == 3 && Near(c.v[1], 1100.0f), "cam goto X Y Z");
    Check(P("cam goto 1 2 3 90 -30", &c) && c.nv == 5 && Near(c.v[3], 90.0f) && Near(c.v[4], -30.0f), "cam goto X Y Z YAW PITCH");
    Check(!P("cam goto 1 2", &c) && !P("cam goto 1 2 3 4", &c) && !P("cam goto 1 2 x", &c), "cam goto arity / numbers");
    Check(!P("cam fixed 1 2 3 4 5", &c) && !P("cam off", &c), "other cam commands are not ours");
    Check(P("marker 10 20 30", &c) && c.kind == Cmd::kMarker && Near(c.radius, ld::kDefaultMarkerRadius) && Near(c.v[2], 30.0f),
          "marker X Y Z (radius 3)");
    Check(P("marker 10 20 30 5.5", &c) && Near(c.radius, 5.5f), "marker X Y Z R");
    Check(P("marker off", &c) && c.kind == Cmd::kMarkerOff, "marker off");
    Check(!P("marker 1 2", &c) && !P("marker 1 2 3 0", &c) && !P("marker 1 2 3 9999", &c), "marker arity / radius range");
    Check(!P("status", &c) && !P("tp 1 2 3", &c), "unrelated commands are not ours");

    bool caps[ld::kCapCount];
    ld::DefaultCaps(caps);
    Check(!caps[ld::kHud] && !caps[ld::kSpawns] && !caps[ld::kTrains] && !caps[ld::kTime] && !caps[ld::kWeather] && caps[ld::kFlycam] &&
          !caps[ld::kPhysics],
          "default caps: everything restricted (physics held), flycam on");
    Check(ld::CapFromName("physics") == ld::kPhysics && std::string(ld::CapName(ld::kPhysics)) == "physics", "physics cap name");
    Check(ld::CapFromName("trains") == ld::kTrains && ld::CapFromName("x") < 0 && std::string(ld::CapName(ld::kWeather)) == "weather",
          "cap names");

    // --- fly camera ---
    camera_math::Pose p;  // at the origin, yaw 0 (north = -Z), pitch 0
    ld::FlyInput in;
    in.fwd = true;
    ld::FlyStep(&p, in, 40.0f, 0.05f, 0.1f);
    Check(Near(p.pos[2], -2.0f) && Near(p.pos[0], 0.0f) && Near(p.pos[1], 0.0f), "W for 50 ms at 40 m/s = 2 m north");
    in = {};
    in.right = true;
    ld::FlyStep(&p, in, 40.0f, 0.05f, 0.1f);
    Check(Near(p.pos[0], 2.0f), "D strafes east");
    in = {};
    in.up = true;
    in.fast = true;
    ld::FlyStep(&p, in, 40.0f, 0.05f, 0.1f, 4.0f);
    Check(Near(p.pos[1], 8.0f), "Space + Shift = boost (4 here) x up");
    in = {};
    in.down = true;
    in.slow = true;
    ld::FlyStep(&p, in, 40.0f, 0.05f, 0.1f);
    Check(Near(p.pos[1], 7.5f), "Ctrl + Alt = 0.25x down");
    camera_math::Pose q;
    in = {};
    in.fwd = in.right = true;
    ld::FlyStep(&q, in, 40.0f, 0.05f, 0.1f);
    Check(Near(std::sqrt(q.pos[0] * q.pos[0] + q.pos[2] * q.pos[2]), 2.0f), "diagonal is not faster");
    camera_math::Pose m;
    in = {};
    in.dx = 100.0f;
    in.dy = -50.0f;
    ld::FlyStep(&m, in, 40.0f, 0.016f, 0.1f);
    Check(Near(m.yaw, 10.0f) && Near(m.pitch, 5.0f), "mouse right = turn right, mouse up = look up");
    in.dx = 0, in.dy = -5000.0f;
    ld::FlyStep(&m, in, 40.0f, 0.016f, 0.1f);
    Check(Near(m.pitch, 89.0f), "pitch clamps at 89");
    camera_math::Pose w;
    w.yaw = 5.0f;
    in = {};
    in.dx = -100.0f;
    ld::FlyStep(&w, in, 40.0f, 0.016f, 0.1f);
    Check(Near(w.yaw, 355.0f), "yaw wraps");
    camera_math::Pose big;
    in = {};
    in.fwd = true;
    ld::FlyStep(&big, in, 40.0f, 5.0f, 0.1f);
    Check(Near(big.pos[2], -4.0f), "a stalled frame moves at most 0.1 s");
    camera_math::Pose east;  // looking east and up 45 deg: forward has +X and +Y
    east.yaw = 90.0f;
    east.pitch = 45.0f;
    in = {};
    in.fwd = true;
    ld::FlyStep(&east, in, 40.0f, 0.05f, 0.1f);
    Check(east.pos[0] > 1.0f && east.pos[1] > 1.0f && Near(east.pos[0], east.pos[1]), "W follows the full view direction");

    // --- the rendered camera is always upright: LookMatrix's up row points up for every yaw / pitch a fly pose can have ---
    {
        bool upright = true, finite = true;
        camera_math::Pose qp;
        for (int yaw = 0; yaw < 720; yaw += 7) {
            for (int pitch = -89; pitch <= 89; pitch += 11) {
                qp.yaw = static_cast<float>(yaw);
                qp.pitch = static_cast<float>(pitch);
                float lm[16];
                camera_math::LookMatrix(qp.pos, qp.yaw, qp.pitch, lm);
                upright &= lm[5] > 0.0f;                                     // up.y
                upright &= std::fabs(lm[0] * lm[0] + lm[1] * lm[1] + lm[2] * lm[2] - 1.0f) < 1e-3f;
                // right x up = +Z (a right-handed basis, no mirroring)
                const float cx = lm[1] * lm[6] - lm[2] * lm[5], cy = lm[2] * lm[4] - lm[0] * lm[6], cz = lm[0] * lm[5] - lm[1] * lm[4];
                upright &= std::fabs(cx - lm[8]) < 1e-3f && std::fabs(cy - lm[9]) < 1e-3f && std::fabs(cz - lm[10]) < 1e-3f;
                camera_math::Pose back;
                camera_math::PoseFromMatrix(lm, &back);
                finite &= std::isfinite(back.yaw) && std::fabs(back.pitch - static_cast<float>(pitch)) < 0.05f;
            }
        }
        Check(upright, "LookMatrix: up.y > 0, right-handed, unit rows for every yaw 0..720 and pitch -89..89");
        Check(finite, "PoseFromMatrix returns the pitch that was written");
        camera_math::Pose nanp;
        in = {};
        in.dx = NAN;
        in.dy = INFINITY;
        in.fwd = true;
        ld::FlyStep(&nanp, in, 40.0f, 0.05f, 0.1f);
        Check(std::isfinite(nanp.yaw) && std::isfinite(nanp.pitch) && std::isfinite(nanp.pos[2]) && nanp.pitch == 0.0f, "non-finite mouse deltas are ignored");
        camera_math::Pose big2;
        in = {};
        in.dx = 1e9f;
        in.dy = -1e9f;
        ld::FlyStep(&big2, in, 40.0f, 0.05f, 0.1f);
        Check(big2.pitch == 89.0f && big2.yaw >= 0.0f && big2.yaw < 360.0f, "a huge mouse delta (after a mode switch) clamps the pitch and wraps the yaw");
        nanp.pitch = NAN;
        in = {};
        ld::FlyStep(&nanp, in, 40.0f, 0.05f, 0.1f);
        Check(std::isfinite(nanp.pitch), "a non-finite pitch is reset");
    }

    // --- boost, zoom, water ---
    camera_math::Pose bp;
    in = {};
    in.fwd = in.fast = true;
    ld::FlyStep(&bp, in, 40.0f, 0.05f, 0.1f, 10.0f);
    Check(Near(bp.pos[2], -20.0f), "Shift = boost x10 (no Shift x4 on top)");
    camera_math::Pose bq;
    in.fast = false;
    ld::FlyStep(&bq, in, 40.0f, 0.05f, 0.1f, 10.0f);
    Check(Near(bq.pos[2], -2.0f), "no Shift = no boost");
    camera_math::Pose bs;
    in.fast = in.slow = true;
    ld::FlyStep(&bs, in, 40.0f, 0.05f, 0.1f, 10.0f);
    Check(Near(bs.pos[2], -5.0f), "Shift + Alt = x10 x0.25");
    float zt = ld::ZoomTarget(60.0f, 1.0f);
    Check(zt < 60.0f && zt > 40.0f, "wheel up = narrower FOV");
    Check(ld::ZoomTarget(60.0f, -1.0f) > 60.0f, "wheel down = wider FOV");
    Check(Near(ld::ZoomTarget(60.0f, 50.0f), 10.0f) && Near(ld::ZoomTarget(60.0f, -50.0f), 90.0f), "zoom clamps at 10..90");
    float zc = 60.0f;
    for (int i = 0; i < 100; ++i) zc = ld::ZoomSmooth(zc, 30.0f, 0.016f);
    Check(Near(zc, 30.0f, 0.05f) && ld::ZoomSmooth(60.0f, 30.0f, 0.016f) > 30.0f, "zoom glides to its target");
    Check(Near(ld::LookScale(60.0f, 60.0f), 1.0f) && ld::LookScale(20.0f, 60.0f) < 0.5f && ld::LookScale(0.0f, 60.0f) == 1.0f,
          "look sensitivity scales with FOV");
    Check(Near(ld::MinCameraY(1024.0f), 1024.5f), "a `cam goto` lands 0.5 m above the water");
    Check(Near(ld::ParkedY(1000.0f, 0.0f, 1024.0f), 1025.0f), "landing from a camera under water: Rico waits 1 m above the water");
    Check(Near(ld::ParkedY(1025.0f, 2.0f, 1024.0f), 1025.0f) && Near(ld::ParkedY(1020.0f, 2.0f, 1024.0f), 1025.0f) &&
              Near(ld::ParkedY(1200.0f, 2.0f, 1024.0f), 1198.0f),
          "Rico parks >= water + 1 m, else 2 m below the camera");

    // --- Rico follow target ---
    camera_math::Pose cam;
    cam.pos[0] = 100, cam.pos[1] = 1200, cam.pos[2] = 50;
    cam.yaw = 90.0f;  // east: behind = west
    float t[3];
    ld::FollowTarget(cam, 4.0f, 2.0f, t);
    Check(Near(t[0], 96.0f) && Near(t[1], 1198.0f) && Near(t[2], 50.0f), "follow target: 4 m behind (west of an east-looking camera), 2 m below");
    cam.yaw = 0.0f;  // north: behind = south (+Z)
    ld::FollowTarget(cam, 4.0f, 2.0f, t);
    Check(Near(t[0], 100.0f) && Near(t[2], 54.0f), "follow target when looking north");

    // --- marker projection ---
    float xf[16];
    camera_math::Pose at;
    at.pos[0] = 0, at.pos[1] = 10, at.pos[2] = 0;
    camera_math::LookMatrix(at.pos, 0.0f, 0.0f, xf);  // north
    float u, v, d;
    const float fov = 60.0f * camera_math::kDeg;
    const float ahead[3] = {0, 10, -100}, left[3] = {-20, 10, -100}, up[3] = {0, 30, -100}, behind[3] = {0, 10, 50};
    Check(ld::Project(xf, fov, 16.0f / 9.0f, ahead, &u, &v, &d) && Near(u, 0.5f) && Near(v, 0.5f) && Near(d, 100.0f), "straight ahead = screen centre");
    Check(ld::Project(xf, fov, 16.0f / 9.0f, left, &u, &v, &d) && u < 0.5f && Near(v, 0.5f), "left of the view = left half");
    Check(ld::Project(xf, fov, 16.0f / 9.0f, up, &u, &v, &d) && v < 0.5f && Near(u, 0.5f), "above the view = top half (y down)");
    Check(!ld::Project(xf, fov, 16.0f / 9.0f, behind, &u, &v, &d), "a point behind the camera is hidden");
    // 60 deg vertical FOV at 100 m: the top edge is 100 * tan(30 deg) = 57.7 m above the axis
    const float edge[3] = {0, 10 + 57.735f, -100};
    Check(ld::Project(xf, fov, 16.0f / 9.0f, edge, &u, &v, &d) && Near(v, 0.0f, 0.01f), "vertical FOV edge maps to v = 0");
    float r0[3], r1[3];
    const float ctr[3] = {5, 7, 9};
    ld::RingPoint(ctr, 3.0f, 0, 48, r0);
    ld::RingPoint(ctr, 3.0f, 12, 48, r1);
    Check(Near(r0[0], 8.0f) && Near(r0[2], 9.0f) && Near(r1[0], 5.0f) && Near(r1[2], 12.0f) && Near(r1[1], 7.0f), "ring points lie on the ground circle");

    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASS", g_failed);
    return g_failed ? 1 : 0;
}
