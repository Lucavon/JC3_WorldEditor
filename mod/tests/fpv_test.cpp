// Offline test of the pure pieces of the FPV drone feature (features/fpv_math.h, docs/research/FPV_drones.md):
//   - `fpv` grammar and refusals, target syntax (newest drone, npcs ids, oids)
//   - body attitude from a vehicle matrix (nose = +row 2): heading matrices, pitch, roll, both combined; body-frame velocity
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "features/fpv_math.h"
#include "features/spawn_math.h"

namespace fm = jc3mod::fpv_math;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

bool Near(float a, float b, float eps = 0.05f) { return std::fabs(a - b) < eps; }

std::vector<std::string> W(std::initializer_list<const char*> l) { return std::vector<std::string>(l.begin(), l.end()); }

void TestGrammar() {
    fm::Cmd c;
    std::string err;
    Check(fm::Parse(W({"fpv"}), &c, &err) && c.kind == fm::Cmd::kHelp, "fpv alone = help");
    Check(fm::Parse(W({"fpv", "status"}), &c, &err) && c.kind == fm::Cmd::kStatus, "fpv status");
    Check(!fm::Parse(W({"fpv", "status", "x"}), &c, &err), "fpv status x refused");
    Check(fm::Parse(W({"fpv", "probe"}), &c, &err) && c.kind == fm::Cmd::kProbe && c.target.kind == fm::Target::kLatest, "probe = newest");
    Check(fm::Parse(W({"fpv", "probe", "3"}), &c, &err) && c.target.kind == fm::Target::kNpc && c.target.npc == 3, "probe 3 = npcs id");
    Check(fm::Parse(W({"fpv", "probe", "npc:12"}), &c, &err) && c.target.kind == fm::Target::kNpc && c.target.npc == 12, "probe npc:12");
    Check(fm::Parse(W({"fpv", "probe", "0a1b2c3d4e5f"}), &c, &err) && c.target.kind == fm::Target::kOid && c.target.oid == "0a1b2c3d4e5f",
          "probe 12-hex oid");
    Check(fm::Parse(W({"fpv", "probe", "123456789012"}), &c, &err) && c.target.kind == fm::Target::kOid, "12 decimal digits = oid");
    Check(fm::Parse(W({"fpv", "probe", "isle:0a1b2c3d4e5f"}), &c, &err) && c.target.kind == fm::Target::kOid, "loc:oid");
    Check(!fm::Parse(W({"fpv", "probe", "npc:x"}), &c, &err), "npc:x refused");
    Check(!fm::Parse(W({"fpv", "probe", "1", "2"}), &c, &err), "probe with two targets refused");
    Check(!fm::Parse(W({"fpv", "warp"}), &c, &err) && err.find("unknown") != std::string::npos, "unknown subcommand refused");
    Check(!fm::Parse(W({"cam", "off"}), &c, &err), "not ours");
}

// A vehicle matrix (rows = right, up, -nose; translation 1 2 3): nose toward `heading`, then pitch about the right axis, then roll about
// the nose (+ = right side down).
void Matrix(float heading, float pitch, float roll, float m[16]) {
    const float h = heading * fm::kDeg, p = pitch * fm::kDeg, q = roll * fm::kDeg;
    const float f[3] = {std::sin(h), 0, -std::cos(h)}, u[3] = {0, 1, 0};
    float f2[3], u2[3], r2[3], u3[3], r3[3];
    for (int i = 0; i < 3; ++i) f2[i] = f[i] * std::cos(p) + u[i] * std::sin(p), u2[i] = u[i] * std::cos(p) - f[i] * std::sin(p);
    fm::Cross(f2, u2, r2);
    for (int i = 0; i < 3; ++i) u3[i] = u2[i] * std::cos(q) + r2[i] * std::sin(q);
    fm::Cross(f2, u3, r3);
    const float o[16] = {r3[0], r3[1], r3[2], 0, u3[0], u3[1], u3[2], 0, -f2[0], -f2[1], -f2[2], 0, 1, 2, 3, 1};
    for (int i = 0; i < 16; ++i) m[i] = o[i];
}

void TestAttitude() {
    float m[16];
    Matrix(0, 0, 0, m);
    fm::Attitude a = fm::AttitudeOf(m);
    Check(Near(a.yaw, 0) && Near(a.pitch, 0) && Near(a.roll, 0), "nose north, level");
    Check(Near(m[0], 1) && Near(m[10], 1), "rows = right (east), up, -nose (south) for a north-facing body");
    Matrix(90, 0, 0, m);
    a = fm::AttitudeOf(m);
    Check(Near(a.yaw, 90) && Near(a.roll, 0), "nose east");
    Matrix(225, 0, 0, m);
    Check(Near(fm::AttitudeOf(m).yaw, 225), "nose 225");
    // the in-game FPV-1 matrix of a `spawn at ... 0` drone: row 0 (-1,0,0), row 2 (0,0,-1) -> nose south (the gun faced a camera south of it)
    const float spawned[16] = {-1, 0, 0, 0, 0, 1, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1};
    Check(Near(fm::AttitudeOf(spawned).yaw, 180), "spawn heading 0 = nose south (yaw 180)");
    Matrix(30, 20, 0, m);
    a = fm::AttitudeOf(m);
    Check(Near(a.yaw, 30) && Near(a.pitch, 20) && Near(a.roll, 0), "nose up 20");
    Matrix(300, 0, 25, m);
    a = fm::AttitudeOf(m);
    Check(Near(a.yaw, 300) && Near(a.pitch, 0) && Near(a.roll, 25), "roll right 25");
    Matrix(120, -35, -40, m);
    a = fm::AttitudeOf(m);
    Check(Near(a.yaw, 120) && Near(a.pitch, -35) && Near(a.roll, -40), "dive 35 + roll left 40");
    Matrix(10, 10, 170, m);
    a = fm::AttitudeOf(m);
    Check(Near(a.pitch, 10) && Near(a.roll, 170), "inverted (roll 170)");
    // body velocity: flying north at 10 m/s with a north-facing drone = 10 forward; east = 10 right
    Matrix(0, 0, 0, m);
    float f, r, u;
    const float north[3] = {0, 0, -10}, east[3] = {10, 0, 0}, up[3] = {0, 3, 0};
    fm::ToBody(m, north, &f, &r, &u);
    Check(Near(f, 10) && Near(r, 0) && Near(u, 0), "body: north = forward");
    fm::ToBody(m, east, &f, &r, &u);
    Check(Near(f, 0) && Near(r, 10), "body: east = right");
    fm::ToBody(m, up, &f, &r, &u);
    Check(Near(u, 3), "body: up");
}

void TestGrammar23() {
    fm::Cmd c;
    std::string err;
    Check(fm::Parse(W({"fpv", "cam"}), &c, &err) && c.kind == fm::Cmd::kCam && !c.has_target, "fpv cam");
    Check(fm::Parse(W({"fpv", "cam", "4", "fwd=-6", "up=2", "tilt=-15", "roll=0"}), &c, &err) && c.has_target && c.target.npc == 4 &&
              c.set_fwd && Near(c.mount.fwd, -6) && Near(c.mount.up, 2) && Near(c.mount.tilt, -15) && c.set_roll && !c.mount.roll && !c.set_fov,
          "fpv cam 4 with options");
    Check(fm::Parse(W({"fpv", "fly", "fov=90"}), &c, &err) && c.kind == fm::Cmd::kFly && Near(c.mount.fov, 90), "fpv fly fov=90");
    Check(fm::Parse(W({"fpv", "hold", "npc:2"}), &c, &err) && c.kind == fm::Cmd::kHold && c.target.npc == 2, "fpv hold npc:2");
    Check(fm::Parse(W({"fpv", "fly", "fov=200"}), &c, &err) && Near(c.mount.fov, 120), "fov clamped to 120");
    Check(!fm::Parse(W({"fpv", "fly", "1", "2"}), &c, &err), "two targets refused");
    Check(!fm::Parse(W({"fpv", "fly", "speed=3"}), &c, &err), "unknown option refused");
    Check(!fm::Parse(W({"fpv", "fly", "fwd=x"}), &c, &err), "bad option value refused");
    Check(fm::Parse(W({"fpv", "set", "tilt=5"}), &c, &err) && c.kind == fm::Cmd::kSet && c.set_tilt, "fpv set tilt=5");
    Check(!fm::Parse(W({"fpv", "set"}), &c, &err), "fpv set without options refused");
    Check(!fm::Parse(W({"fpv", "set", "3"}), &c, &err), "fpv set with a target refused");
    Check(fm::Parse(W({"fpv", "off"}), &c, &err) && c.kind == fm::Cmd::kOff, "fpv off");
    Check(fm::Parse(W({"fpv", "input", "pitch", "0.5", "coll", "-0.25", "ms", "2000"}), &c, &err) && c.kind == fm::Cmd::kInput &&
              Near(c.in.pitch, 0.5f) && Near(c.in.collective, -0.25f) && Near(c.in.roll, 0) && c.ms == 2000,
          "fpv input pitch coll ms");
    Check(fm::Parse(W({"fpv", "input", "clear"}), &c, &err) && c.kind == fm::Cmd::kInputClear, "fpv input clear");
    Check(!fm::Parse(W({"fpv", "input", "pitch", "2"}), &c, &err), "input out of range refused");
    Check(!fm::Parse(W({"fpv", "input", "pitch"}), &c, &err), "input without value refused");
    Check(!fm::Parse(W({"fpv", "input", "warp", "1"}), &c, &err), "unknown channel refused");
    fm::Mount m;
    fm::Parse(W({"fpv", "set", "up=1"}), &c, &err);
    fm::MergeMount(c, &m);
    Check(Near(m.up, 1) && Near(m.fwd, fm::Mount{}.fwd) && Near(m.tilt, fm::Mount{}.tilt), "merge keeps the other mount values");
}

void TestCamera() {
    float b[16], m[16];
    Matrix(0, 0, 0, b);  // level, nose north, at (1, 2, 3)
    fm::Mount mt;
    mt.fwd = 1, mt.up = 0.5f, mt.tilt = 0;
    fm::CameraMatrix(b, mt, 0, m);
    Check(Near(m[0], 1) && Near(m[5], 1) && Near(m[10], 1), "level north: camera rows = right, up, +Z (looks along -Z = north)");
    Check(Near(m[12], 1) && Near(m[13], 2.5f) && Near(m[14], 2), "mount offset: 1 m ahead (north), 0.5 m up");
    mt.tilt = -30;
    fm::CameraMatrix(b, mt, 0, m);
    Check(Near(-m[9], -0.5f) && Near(m[5], std::cos(30 * fm::kDeg)), "tilt -30: looks 30 deg down");
    fm::CameraMatrix(b, mt, 30, m);
    Check(Near(m[9], 0) && Near(m[5], 1), "gimbal +30 cancels the mount tilt");
    float r[16];
    Matrix(90, 0, 30, r);
    mt.tilt = 0;
    fm::CameraMatrix(r, mt, 0, m);
    fm::Attitude a = fm::AttitudeOf(m);  // a camera matrix has the body layout (right, up, -forward)
    Check(Near(a.yaw, 90) && Near(a.roll, 30), "camera rolls with the drone");
    mt.roll = false;
    fm::CameraMatrix(r, mt, 0, m);
    a = fm::AttitudeOf(m);
    Check(Near(a.yaw, 90) && Near(a.roll, 0) && Near(m[1], 0), "roll=0: level horizon");
    float d = 0;
    for (int i = 0; i < 3; ++i) d += m[i] * m[4 + i];
    Check(Near(d, 0, 1e-3f), "level camera basis orthogonal");
}

void TestActions() {
    float v[fm::kActions];
    fm::Channels c;
    c.pitch = 0.5f, c.roll = -0.25f, c.yaw = 1.5f, c.collective = -0.75f;
    fm::ActionValues(c, true, false, v);
    Check(Near(v[46], 0.5f) && Near(v[47], 0) && Near(v[50], 0.25f) && Near(v[51], 0) && Near(v[49], 1) && Near(v[48], 0), "channels -> HELI actions");
    Check(Near(v[54], -0.75f) && Near(v[53], 0.75f) && Near(v[9], 1) && Near(v[12], 0), "collective via 54 (+ 53), fire 9");
    const fm::Steering s = fm::SteeringOf(v);
    Check(Near(s.pitch, -0.5f) && Near(s.roll, -0.25f) && Near(s.yaw, 1) && Near(s.collective, -0.75f), "reader formulas (pitch negated)");
    c = fm::Channels{};
    c.pitch = NAN;
    fm::ActionValues(c, false, false, v);
    Check(Near(v[46], 0) && Near(v[47], 0), "NaN channel = 0");
    Check(Near(fm::Ramp(0, 1, 4, 0.1f), 0.4f) && Near(fm::Ramp(0.9f, 1, 4, 0.1f), 1) && Near(fm::Ramp(0.2f, 0, 4, 0.1f), 0), "key ramp");
}

void TestHold() {
    fm::HoldGains g;
    fm::HoldState h;
    const float pos[3] = {0, 100, 0}, still[3] = {0, 0, 0};
    fm::Channels in;
    fm::Channels o = fm::HoldStep(&h, pos, still, 0, in, g, 0.016f);
    Check(h.valid && Near(h.target[1], 100) && Near(o.pitch, 0) && Near(o.roll, 0) && Near(o.collective, 0), "first step holds here");
    const float drift_n[3] = {0, 0, -2};  // moving north at 2 m/s, facing north
    o = fm::HoldStep(&h, pos, drift_n, 0, in, g, 0.016f);
    Check(o.pitch < 0, "moving forward: pull back");
    const float east[3] = {3, 100, 0};  // 3 m east of the target, facing north
    o = fm::HoldStep(&h, east, still, 0, in, g, 0.016f);
    Check(o.roll < 0 && Near(o.pitch, 0), "east of the target: roll left");
    const float low[3] = {0, 98, 0};
    o = fm::HoldStep(&h, low, still, 0, in, g, 0.016f);
    Check(o.collective > 0, "below the target: climb");
    o = fm::HoldStep(&h, pos, still, 90, in, g, 0.016f);
    Check(Near(o.pitch, 0) && Near(o.roll, 0), "heading change keeps the target");
    const float north[3] = {0, 100, -5};  // drone 5 m north of the target, facing east: target is to its right
    o = fm::HoldStep(&h, north, still, 90, in, g, 0.016f);
    Check(o.roll > 0 && Near(o.pitch, 0), "target to the right in the heading frame");
    in.pitch = 1;  // full stick forward for 1 s while facing north: the target moves speed_xy m north
    fm::HoldState h2;
    fm::HoldStep(&h2, pos, still, 0, fm::Channels{}, g, 0.016f);
    for (int i = 0; i < 10; ++i) fm::HoldStep(&h2, pos, still, 0, in, g, 0.1f);
    Check(Near(h2.target[2], -g.speed_xy, 0.01f), "stick moves the target");
    for (int i = 0; i < 100; ++i) fm::HoldStep(&h2, pos, still, 0, in, g, 0.1f);
    Check(std::fabs(h2.target[2]) <= 10.01f, "target never more than 10 m ahead");
    g.sign_pitch = -1;
    fm::HoldState h3;
    fm::HoldStep(&h3, pos, still, 0, fm::Channels{}, g, 0.016f);
    o = fm::HoldStep(&h3, pos, drift_n, 0, fm::Channels{}, g, 0.016f);
    Check(o.pitch > 0, "sign_pitch flips the channel");
    // closed loop on a toy airframe (stick -> 6 m/s2, drag): a 5 m / 3 m offset settles within 1 m in 15 s
    fm::HoldState h4;
    fm::HoldGains g4;
    float p[3] = {0, 100, 0}, v[3] = {0, 0, 0};
    fm::HoldStep(&h4, p, v, 0, fm::Channels{}, g4, 0.016f);
    p[0] = 5, p[1] = 103;
    for (int i = 0; i < 15 * 60; ++i) {
        const fm::Channels k = fm::HoldStep(&h4, p, v, 0, fm::Channels{}, g4, 1.0f / 60);
        const float ax = 6 * k.roll - 0.3f * v[0], az = -6 * k.pitch - 0.3f * v[2], ay = 4 * k.collective - 0.3f * v[1];
        v[0] += ax / 60, v[1] += ay / 60, v[2] += az / 60;
        for (int j = 0; j < 3; ++j) p[j] += v[j] / 60;
    }
    Check(std::hypot(p[0], p[2]) < 1 && std::fabs(p[1] - 100) < 1, "toy airframe settles back to the hold point");
}

void TestFpv45() {
    fm::Cmd c;
    std::string err;
    Check(fm::Parse(W({"fpv", "kamikaze"}), &c, &err) && c.kind == fm::Cmd::kKamikaze, "fpv kamikaze");
    Check(fm::Parse(W({"fpv", "kamikaze", "3", "fov=100"}), &c, &err) && c.target.npc == 3 && Near(c.mount.fov, 100), "fpv kamikaze 3 fov=100");
    Check(fm::Parse(W({"fpv", "boom"}), &c, &err) && c.kind == fm::Cmd::kBoom, "fpv boom");
    Check(!fm::Parse(W({"fpv", "boom", "now"}), &c, &err), "fpv boom now refused");
    Check(fm::Parse(W({"fpv", "gun", "on"}), &c, &err) && c.kind == fm::Cmd::kGun && c.on, "fpv gun on");
    Check(fm::Parse(W({"fpv", "gun", "off"}), &c, &err) && !c.on, "fpv gun off");
    Check(!fm::Parse(W({"fpv", "gun"}), &c, &err), "fpv gun without on/off refused");
    Check(fm::Parse(W({"fpv", "fire"}), &c, &err) && c.kind == fm::Cmd::kFire && c.on && c.ms == 0, "fpv fire = on");
    Check(fm::Parse(W({"fpv", "fire", "off"}), &c, &err) && !c.on, "fpv fire off");
    Check(fm::Parse(W({"fpv", "fire", "ms", "1500"}), &c, &err) && c.on && c.ms == 1500, "fpv fire ms 1500");
    Check(!fm::Parse(W({"fpv", "fire", "ms", "0"}), &c, &err), "fpv fire ms 0 refused");
    Check(fm::Parse(W({"fpv", "set", "stab=1"}), &c, &err) && c.set_stab && c.mount.stab == 1, "fpv set stab=1");
    Check(fm::Parse(W({"fpv", "hold", "stab=-1"}), &c, &err) && c.mount.stab == -1, "stab=-1 = auto");
    fm::Mount m;
    Check(!fm::Stabilized(m, false) && fm::Stabilized(m, true), "auto: stabilized in hold only");
    m.stab = 0;
    Check(!fm::Stabilized(m, true), "stab=0 never");
    m.stab = 1;
    Check(fm::Stabilized(m, false), "stab=1 always");

    // stabilized camera: a drone pitched 40 deg up and rolled 13 deg (its braking flare) -> the picture keeps only its heading
    float b[16], cam[16];
    Matrix(210, 40, 13, b);
    fm::Mount mt;
    mt.tilt = -10;
    fm::CameraMatrix(b, mt, 0, cam, true);
    fm::Attitude a = fm::AttitudeOf(cam);
    Check(Near(a.yaw, 210) && Near(a.pitch, -10) && Near(a.roll, 0), "stab: heading 210, tilt -10, no roll");
    fm::CameraMatrix(b, mt, 0, cam, false);
    a = fm::AttitudeOf(cam);
    Check(Near(a.pitch, 30, 2.0f) && std::fabs(a.roll) > 5, "unstabilized: follows the flare (tilt axis rolled with the body)");
    float f2[3] = {-b[8], -b[9], -b[10]};
    fm::CameraMatrix(b, mt, 0, cam, true);
    Check(Near(cam[12], 1 + f2[0] * mt.fwd + b[4] * mt.up, 1e-3f) && Near(cam[13], 2 + f2[1] * mt.fwd + b[5] * mt.up, 1e-3f),
          "stab: the camera still sits on the real body's mount point");

    // fly altitude assist
    fm::AltAssist alt;
    fm::HoldGains g;
    Check(Near(fm::AltAssistStep(&alt, 0.5f, 100, 0, g), 0.5f) && !alt.valid, "stick moved: passes through");
    Check(Near(fm::AltAssistStep(&alt, 0, 100, 0, g), 0) && alt.valid && Near(alt.y, 100), "stick centred: latches the height");
    Check(fm::AltAssistStep(&alt, 0, 96, -6, g) > 0, "sinking below it: climbs");
    Check(fm::AltAssistStep(&alt, 0, 104, 0, g) < 0, "above it: descends");
    Check(Near(fm::AltAssistStep(&alt, -1, 104, 0, g), -1) && !alt.valid, "stick again: released");

    // kamikaze contact
    fm::ImpactRule r;
    Check(fm::Impact(20, 5, 5, -1, 3, r) == fm::kImpactDrop, "20 -> 5 m/s in one tick = contact (drop)");
    Check(fm::Impact(20, 5, 5, -1, 1, r) == fm::kNoImpact, "not armed in the first 1.5 s");
    Check(!fm::Impact(20, 17, 17, -1, 3, r), "small slowdown = no contact");
    Check(!fm::Impact(5, 0, 0, -1, 3, r), "slow bump = no contact");
    Check(fm::Impact(15, 15, 15, 1.2f, 3, r) == fm::kImpactRay, "nose ray 1.2 m at 15 m/s = contact (ray)");
    Check(!fm::Impact(10, 10, 10, 1.2f, 3, r), "nose ray at 10 m/s (canopy while tipping) = no contact");
    Check(!fm::Impact(15, 15, -15, 1.2f, 3, r), "backing away from it = no contact");
    Check(!fm::Impact(15, 15, 15, 2.0f, 3, r), "nose ray 2 m = not yet");

    // stuck rule
    float timer = 0;
    bool stuck = false;
    for (int i = 0; i < 19; ++i) stuck = fm::Stuck(&timer, 1, 0.5f, 3, 0.05f, r);
    Check(!stuck, "pushing against something 1 s: not yet (0.95 s)");
    for (int i = 0; i < 3; ++i) stuck = fm::Stuck(&timer, 1, 0.5f, 3, 0.05f, r);
    Check(stuck, "pushing against something > 1 s: stuck");
    Check(!fm::Stuck(&timer, 1, 5, 3, 0.05f, r) && timer == 0, "moving again resets");
    timer = 0;
    for (int i = 0; i < 40; ++i) stuck = fm::Stuck(&timer, 0, 0.5f, 3, 0.05f, r);
    Check(!stuck, "hovering without a forward stick is not stuck");
    timer = 0;
    for (int i = 0; i < 40; ++i) stuck = fm::Stuck(&timer, 1, 0.5f, 1, 0.05f, r);
    Check(!stuck, "not before arming");
    Check(fm::Bump(7.7f, 1.8f, 3, r), "car at 7.7 m/s, 1.8 m/s off the model in one tick = contact (bump)");
    Check(!fm::Bump(7.7f, 0.3f, 3, r), "free flight (gravity per tick) = no bump");
    Check(!fm::Bump(2.0f, 1.8f, 3, r), "slow touch = no bump");
    Check(!fm::Bump(50.0f, 2.4f, 3, r), "free flight at 50 m/s (2.4 off per tick) = no bump");
    Check(fm::Bump(50.0f, 6.0f, 3, r), "a wall at 50 m/s = bump");
    {  // gimbal: W tilts 0 -> 50 deg over 0.2 s, held 2 s (keep 0.1, kick 0.2, return 0.35 s)
        fm::Gimbal gb;
        float peak = 0, now_v = 0;
        for (int i = 0; i < 66; ++i) {
            const float tilt = std::min(50.0f, 250.0f * (i / 30.0f));
            now_v = fm::GimbalStep(&gb, tilt, 0.1f, 0.2f, 0.35f, 1.0f / 30.0f);
            peak = std::max(peak, now_v);
        }
        Check(peak > 9 && peak < 14, "gimbal: the W press tips the view a few degrees at once (peak 9..14)");
        Check(std::fabs(now_v - 5.0f) < 0.3f, "gimbal: then it eases back to the kept share (5 deg of 50)");
        float rel = 0;
        for (int i = 0; i < 3; ++i) rel = fm::GimbalStep(&gb, 0, 0.1f, 0.2f, 0.35f, 1.0f / 30.0f);
        Check(rel < 0, "gimbal: release tips it the other way first");
    }
    Check(!fm::Bump(7.7f, 1.8f, 1, r), "bump not before arming");
    fm::Cmd ac;
    Check(fm::Parse(W({"fpv", "aim", "1", "2.5", "-3"}), &ac, &err) && ac.kind == fm::Cmd::kAim && ac.on && Near(ac.point[1], 2.5f), "fpv aim X Y Z");
    Check(fm::Parse(W({"fpv", "aim", "off"}), &ac, &err) && ac.kind == fm::Cmd::kAim && !ac.on, "fpv aim off");
    Check(!fm::Parse(W({"fpv", "aim", "1", "2"}), &ac, &err), "fpv aim with two numbers refused");

    // heading hold
    fm::YawHold yh;
    Check(Near(fm::YawHoldStep(&yh, 0.3f, 180, 0.05f), 0.3f) && !yh.valid, "yaw stick passes through");
    Check(Near(fm::YawHoldStep(&yh, 0, 180, 0.05f), 0) && yh.valid && Near(yh.yaw, 180), "centred: latches the heading");
    Check(fm::YawHoldStep(&yh, 0, 170, 0.05f) > 0, "turned left of it: turn right");
    Check(fm::YawHoldStep(&yh, 0, 190, 0.05f) < 0, "turned right of it: turn left");
    fm::YawHold wrap;
    fm::YawHoldStep(&wrap, 0, 359, 0.05f);
    Check(fm::YawHoldStep(&wrap, 0, 2, 0.05f) < 0, "wraps through north the short way");
    Check(Near(fm::YawHoldStep(&wrap, 0, 181, 0.05f), 0.5f), "clamped to 0.5");
}

const float* pos0() {
    static const float z[3] = {0, 0, 0};
    return z;
}

void TestFlyModel() {
    fm::FlyFeel f;
    const float still[3] = {0, 0, 0};
    fm::FlyModel m;
    m.yaw = 0;  // nose north
    fm::Channels w;
    w.pitch = 1;
    float tilt_at_02 = 0;
    for (int i = 0; i < 60; ++i) {  // W held 2 s at 30 Hz
        fm::FlyModelStep(&m, w, 0, 100, m.valid ? m.v : still, 1.0f / 30, f);
        if (i == 5) tilt_at_02 = m.tilt_p;
    }
    Check(tilt_at_02 > 10 && tilt_at_02 < f.max_tilt, "W: nose down quickly but not at once (tilt at 0.2 s between 10 deg and max)");
    Check(Near(m.tilt_p, f.max_tilt, 0.5f), "W held: full tilt");
    Check(m.v[2] < -5 && std::fabs(m.v[0]) < 0.01f, "W: flies forward (north)");
    // release: back to level within ~3 return_tau, no overshoot, the drone coasts
    float min_tilt = 1e9f;
    fm::Channels none;
    float tilt_at_rel = 0;
    for (int i = 0; i < 30; ++i) {
        fm::FlyModelStep(&m, none, 0, 100, m.v, 1.0f / 30, f);
        if (i == static_cast<int>(3 * f.return_tau * 30)) tilt_at_rel = m.tilt_p;
        min_tilt = std::fmin(min_tilt, m.tilt_p);
    }
    Check(tilt_at_rel < 0.1f * f.max_tilt && tilt_at_rel > 0, "release: level again after ~3 return_tau, smoothly");
    Check(min_tilt >= 0, "release: no overshoot past level");
    Check(m.v[2] < -3, "release: it coasts (drag, not a stop)");
    // W + A = front-left
    fm::FlyModel d;
    fm::Channels wa;
    wa.pitch = 1, wa.roll = -1;
    for (int i = 0; i < 60; ++i) fm::FlyModelStep(&d, wa, 0, 100, d.valid ? d.v : still, 1.0f / 30, f);
    Check(d.v[2] < -5 && d.v[0] < -5 && Near(d.v[0], d.v[2], 0.1f), "W+A: front-left diagonal");
    // heading: yaw 90 + W = east
    fm::FlyModel e;
    for (int i = 0; i < 60; ++i) fm::FlyModelStep(&e, w, i == 0 ? 90.0f : 0.0f, 100, e.valid ? e.v : still, 1.0f / 30, f);
    Check(Near(e.yaw, 90) && e.v[0] > 5 && std::fabs(e.v[2]) < 0.01f, "turned east + W = east");
    // top speed
    fm::FlyModel t;
    for (int i = 0; i < 30 * 30; ++i) fm::FlyModelStep(&t, w, 0, 100, t.valid ? t.v : still, 1.0f / 30, f);
    Check(Near(-t.v[2], 9.81f * std::tan(f.max_tilt * fm::kDeg) / f.drag, 0.2f), "top speed = g tan(max tilt) / drag");
    // height: held when the collective is centred, climb speed when not
    fm::FlyModel h;
    float hv[3] = {0, 0, 0};
    fm::FlyModelStep(&h, none, 0, 100, hv, 1.0f / 30, f);
    for (int i = 0; i < 30; ++i) fm::FlyModelStep(&h, none, 0, 98, h.v, 1.0f / 30, f);
    Check(h.v[1] > 1, "below the held height: climbs back");
    fm::Channels up;
    up.collective = 1;
    for (int i = 0; i < 60; ++i) fm::FlyModelStep(&h, up, 0, 98, h.v, 1.0f / 30, f);
    Check(Near(h.v[1], f.climb, 0.2f), "full collective = climb speed");
    // collision: the real velocity jumps -> the model takes it
    fm::FlyModel c;
    for (int i = 0; i < 60; ++i) fm::FlyModelStep(&c, w, 0, 100, c.valid ? c.v : still, 1.0f / 30, f);
    const float hit[3] = {0, 0, 0};
    Check(fm::FlyModelStep(&c, w, 0, 100, hit, 1.0f / 30, f) && std::fabs(c.v[2]) < 1, "collision: re-synced to the real velocity");

    // fpv launch
    fm::Cmd lc;
    std::string lerr;
    Check(fm::Parse(W({"fpv", "launch"}), &lc, &lerr) && lc.kind == fm::Cmd::kLaunch && lc.tags == "v2900_drone_eden_gruntdrone", "fpv launch = grunt");
    Check(fm::Parse(W({"fpv", "launch", "elite"}), &lc, &lerr) && lc.tags == "v2901_drone_eden_elitedrone", "fpv launch elite");
    Check(fm::Parse(W({"fpv", "launch", "vehicle,drone"}), &lc, &lerr) && lc.tags == "vehicle,drone", "fpv launch TAGS");
    Check(!fm::Parse(W({"fpv", "launch", "a", "b"}), &lc, &lerr), "fpv launch a b refused");
    Check(fm::Parse(W({"fpv", "launch"}), &lc, &lerr) && lc.on, "fpv launch may take a drone left near Rico");
    Check(fm::Parse(W({"fpv", "launch", "new"}), &lc, &lerr) && !lc.on && lc.tags == "v2900_drone_eden_gruntdrone", "fpv launch new = always spawn");
    Check(fm::Parse(W({"fpv", "launch", "new", "elite"}), &lc, &lerr) && !lc.on && lc.tags == "v2901_drone_eden_elitedrone", "fpv launch new elite");
    Check(fm::Parse(W({"fpv", "launch", "elite"}), &lc, &lerr) && !lc.on, "a named variant always spawns");
    float rico[16], lp[3], lh = 0;
    fm::BodyMatrix(90, 0, 0, pos0(), rico);  // Rico's matrix: he looks along -row 2 (east here)
    fm::LaunchPlace(rico, 6, 3, lp, &lh);
    Check(Near(lp[0], 6) && Near(lp[1], 3) && Near(lp[2], 0) && Near(lh, 270), "launch: 6 m east of Rico looking east, 3 m up, spawn heading 270");
    float sm[16];
    jc3mod::features::spawn_math::HeadingMatrix(0, 0, 0, lh, sm);
    Check(Near(fm::AttitudeOf(sm).yaw, 90), "the spawned drone noses where Rico looks");

    // body attitude follows the model: model matrix + angular velocity onto it
    float bm[16];
    const float pos[3] = {1, 2, 3};
    fm::BodyMatrix(30, -20, 10, pos, bm);
    fm::Attitude a = fm::AttitudeOf(bm);
    Check(Near(a.yaw, 30) && Near(a.pitch, -20) && Near(a.roll, 10), "BodyMatrix round trip");
    fm::FlyModel mm;
    mm.yaw = 30, mm.tilt_p = 20, mm.tilt_r = 10;
    float mmx[16];
    fm::ModelMatrix(mm, pos, mmx);
    a = fm::AttitudeOf(mmx);
    Check(Near(a.pitch, -20) && Near(a.roll, 10), "model tilt_p + = nose down");
    // a +Y world rotation turns a north-facing body toward the west (yaw down): the rate toward yaw 80 from 90 is +Y
    float cur[16], want[16], wv[3];
    fm::BodyMatrix(90, 0, 0, pos, cur);
    fm::BodyMatrix(80, 0, 0, pos, want);
    fm::AttitudeRate(cur, want, 0.1f, 100, wv);
    Check(wv[1] > 0 && Near(wv[1], 10 * fm::kDeg / 0.1f, 0.01f) && Near(wv[0], 0, 1e-4f), "yaw 90 -> 80 = +Y at angle / tau");
    // closed loop: integrate the rate from a messy attitude, it reaches the model attitude
    fm::BodyMatrix(200, 35, -15, pos, cur);
    fm::BodyMatrix(170, -10, 5, pos, want);
    for (int i = 0; i < 60; ++i) {
        fm::AttitudeRate(cur, want, 0.1f, 6, wv);
        fm::Rotate(cur, wv, 1.0f / 30);
    }
    a = fm::AttitudeOf(cur);
    Check(Near(a.yaw, 170, 0.5f) && Near(a.pitch, -10, 0.5f) && Near(a.roll, 5, 0.5f), "attitude loop converges in 2 s");
}

}  // namespace

int main() {
    TestGrammar();
    TestAttitude();
    TestGrammar23();
    TestCamera();
    TestActions();
    TestHold();
    TestFpv45();
    TestFlyModel();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "all passed", g_failed);
    return g_failed ? 1 : 0;
}
