#pragma once
// Camera pose maths shared by camera.cpp and the offline tests (mod/tests/l1b_test.cpp): no game code in here.
// Conventions (docs/harness.md "Camera"): yaw in degrees, 0 = north = -Z, 90 = east (+X); pitch + = up; camera matrices
// are row-major (right, up, Z, translation) and the camera looks along -Z.
#include <cmath>
#include <cstring>

namespace jc3mod::camera_math {

constexpr float kDeg = 3.14159265f / 180.0f;

struct Pose {
    float pos[3] = {};
    float yaw = 0, pitch = 0;  // degrees
    float fov = 0;             // degrees, <= 0 = leave the game's field of view alone
};

inline void Forward(float yaw, float pitch, float f[3]) {
    const float y = yaw * kDeg, p = pitch * kDeg;
    f[0] = sinf(y) * cosf(p), f[1] = sinf(p), f[2] = -cosf(y) * cosf(p);
}

// Looking along (yaw, pitch): rows = right, up, -forward, position.
inline void LookMatrix(const float pos[3], float yaw, float pitch, float m[16]) {
    const float y = yaw * kDeg;
    float f[3];
    Forward(yaw, pitch, f);
    const float z[3] = {-f[0], -f[1], -f[2]};
    float x[3] = {z[2], 0, -z[0]};  // world up x z
    const float xl = sqrtf(x[0] * x[0] + x[2] * x[2]);
    if (xl < 1e-5f) {
        x[0] = cosf(y), x[2] = sinf(y);  // straight up/down: right from yaw alone
    } else {
        x[0] /= xl, x[2] /= xl;
    }
    const float u[3] = {z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]};  // z x x
    const float r[16] = {x[0], x[1], x[2], 0, u[0], u[1], u[2], 0, z[0], z[1], z[2], 0, pos[0], pos[1], pos[2], 1};
    memcpy(m, r, sizeof r);
}

// Inverse of LookMatrix for yaw/pitch/position (fov is not in the matrix).
inline void PoseFromMatrix(const float m[16], Pose* p) {
    p->pos[0] = m[12], p->pos[1] = m[13], p->pos[2] = m[14];
    const float f[3] = {-m[8], -m[9], -m[10]};
    p->yaw = atan2f(f[0], -f[2]) / kDeg;
    if (p->yaw < 0) p->yaw += 360.0f;
    p->pitch = asinf(f[1] < -1 ? -1 : (f[1] > 1 ? 1 : f[1])) / kDeg;
}

// Shortest signed arc a -> b in degrees, (-180, 180].
inline float ArcDeg(float a, float b) {
    float d = fmodf(b - a, 360.0f);
    if (d > 180.0f) d -= 360.0f;
    if (d <= -180.0f) d += 360.0f;
    return d;
}

inline float Clamp(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

// Pose of a camera that looks at `focus` from `dist` m away along (yaw, pitch).
inline Pose TargetPose(const float focus[3], float dist, float yaw, float pitch, float fov) {
    Pose p;
    float f[3];
    Forward(yaw, pitch, f);
    for (int i = 0; i < 3; ++i) p.pos[i] = focus[i] - f[i] * dist;
    p.yaw = yaw, p.pitch = pitch, p.fov = fov;
    return p;
}

// Pose of a camera at `from` that looks at `to`.
inline Pose LookAtPose(const float from[3], const float to[3], float fov) {
    Pose p;
    const float dx = to[0] - from[0], dy = to[1] - from[1], dz = to[2] - from[2];
    memcpy(p.pos, from, sizeof p.pos);
    p.yaw = atan2f(dx, -dz) / kDeg;
    if (p.yaw < 0) p.yaw += 360.0f;
    p.pitch = atan2f(dy, sqrtf(dx * dx + dz * dz)) / kDeg;
    p.fov = fov;
    return p;
}

// Fraction of the way to the target after dt seconds of exponential smoothing with time constant tau (tau <= 0: all).
inline float Alpha(float dt, float tau) {
    if (!(tau > 0.0f)) return 1.0f;
    if (!(dt > 0.0f)) return 0.0f;
    return 1.0f - expf(-dt / tau);
}

// Moves `cur` towards `want` (position, yaw along the shortest arc, pitch, fov). A target further than snap_dist metres
// away is jumped to (no flying through unloaded land). Returns true when it snapped.
inline bool Smooth(Pose* cur, const Pose& want, float dt, float tau, float snap_dist) {
    const float dx = want.pos[0] - cur->pos[0], dy = want.pos[1] - cur->pos[1], dz = want.pos[2] - cur->pos[2];
    const bool snap = sqrtf(dx * dx + dy * dy + dz * dz) > snap_dist;
    const float a = snap ? 1.0f : Alpha(dt, tau);
    for (int i = 0; i < 3; ++i) cur->pos[i] += (want.pos[i] - cur->pos[i]) * a;
    cur->yaw += ArcDeg(cur->yaw, want.yaw) * a;
    if (cur->yaw < 0) cur->yaw += 360.0f;
    if (cur->yaw >= 360.0f) cur->yaw -= 360.0f;
    cur->pitch += (want.pitch - cur->pitch) * a;
    if (want.fov > 0) cur->fov = cur->fov > 0 ? cur->fov + (want.fov - cur->fov) * a : want.fov;
    return snap;
}

}  // namespace jc3mod::camera_math
