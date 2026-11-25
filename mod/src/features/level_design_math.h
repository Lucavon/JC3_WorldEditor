#pragma once
// LD-a: the game-independent parts of level design mode (command grammar, fly camera step, Rico follow target, world point ->
// screen projection for the marker), header-only so mod/tests/ld_test.cpp checks them without the game. Contract:
// docs/work-plans/level-design-mode.md §3, recipes: docs/research/LD_level_design.md.
#include <cmath>
#include <cstdlib>
#include <string>
#include <vector>

#include "features/camera_math.h"

namespace jc3mod::ld {

// kPhysics (#8, 2026-11-05): 0 = the physics step held (the engine's pause, CPhysicsSystem::m_Pause), so nothing collides, no constraint breaks and
// no chaos object is destroyed while level design moves things. Appended so the older indices stay.
enum Cap { kHud = 0, kSpawns, kTrains, kTime, kWeather, kFlycam, kPhysics, kCapCount };

inline const char* CapName(int c) {
    static const char* const k[kCapCount] = {"hud", "spawns", "trains", "time", "weather", "flycam", "physics"};
    return c >= 0 && c < kCapCount ? k[c] : "?";
}
inline int CapFromName(const std::string& s) {
    for (int i = 0; i < kCapCount; ++i) {
        if (s == CapName(i)) return i;
    }
    return -1;
}
// Defaults of `ld on` for caps it does not name (1 = the game's own behaviour allowed): everything restricted, flycam on.
inline void DefaultCaps(bool v[kCapCount]) {
    for (int i = 0; i < kCapCount; ++i) v[i] = false;
    v[kFlycam] = true;
}

inline bool ParseNum(const std::string& s, float* v) {
    char* end = nullptr;
    *v = std::strtof(s.c_str(), &end);
    return end && *end == 0 && !s.empty() && std::isfinite(*v);
}
inline bool ParseBit(const std::string& s, bool* v) {
    if (s == "1" || s == "on" || s == "true") return *v = true, true;
    if (s == "0" || s == "off" || s == "false") return *v = false, true;
    return false;
}

struct Cmd {
    enum Kind { kNone, kOn, kOff, kSet, kStatus, kFlycamSpeed, kGoto, kMarker, kMarkerOff } kind = kNone;
    bool named[kCapCount] = {};  // kOn: caps named as CAP=V
    bool val[kCapCount] = {};    // kOn: their values
    int cap = -1;                // kSet
    bool bit = false;            // kSet
    float speed = 0;             // kFlycamSpeed
    float v[5] = {};             // kGoto: x y z [yaw pitch]; kMarker: x y z
    int nv = 0;
    float radius = 3.0f;         // kMarker
};

constexpr float kMinSpeed = 0.1f, kMaxSpeed = 5000.0f, kDefaultMarkerRadius = 3.0f, kMaxMarkerRadius = 500.0f;

// One command's words (a[0] = the command word) -> Cmd. False + *err for a malformed line. Handles `ld ...`, `flycam ...`,
// `cam goto ...` and `marker ...`; anything else is not ours (false, empty err).
inline bool Parse(const std::vector<std::string>& a, Cmd* out, std::string* err) {
    *out = Cmd{};
    err->clear();
    if (a.empty()) return false;
    if (a[0] == "ld") {
        const char* usage = "usage: ld on [hud|spawns|trains|time|weather|flycam|physics=0|1 ...] | ld off | ld set CAP 0|1 | ld status";
        if (a.size() >= 2 && a[1] == "on") {
            out->kind = Cmd::kOn;
            for (size_t i = 2; i < a.size(); ++i) {
                const size_t eq = a[i].find('=');
                const int c = eq == std::string::npos ? -1 : CapFromName(a[i].substr(0, eq));
                bool b = false;
                if (c < 0 || !ParseBit(a[i].substr(eq + 1), &b)) {
                    *err = "ld on: bad argument '" + a[i] + "' (" + usage + ")";
                    return false;
                }
                out->named[c] = true;
                out->val[c] = b;
            }
            return true;
        }
        if (a.size() == 2 && a[1] == "off") return out->kind = Cmd::kOff, true;
        if (a.size() == 2 && a[1] == "status") return out->kind = Cmd::kStatus, true;
        if (a.size() == 4 && a[1] == "set") {
            out->cap = CapFromName(a[2]);
            if (out->cap < 0 || !ParseBit(a[3], &out->bit)) {
                *err = std::string("ld set: bad CAP or value (") + usage + ")";
                return false;
            }
            return out->kind = Cmd::kSet, true;
        }
        *err = usage;
        return false;
    }
    if (a[0] == "flycam") {
        const char* usage = "usage: flycam speed M_S | flycam on|off|0|1";
        if (a.size() == 3 && a[1] == "speed") {
            if (!ParseNum(a[2], &out->speed) || out->speed < kMinSpeed || out->speed > kMaxSpeed) {
                *err = "flycam speed: M_S must be 0.1 .. 5000";
                return false;
            }
            return out->kind = Cmd::kFlycamSpeed, true;
        }
        if (a.size() == 2 && ParseBit(a[1], &out->bit)) {
            out->kind = Cmd::kSet;
            out->cap = kFlycam;
            return true;
        }
        *err = usage;
        return false;
    }
    if (a[0] == "cam" && a.size() >= 2 && a[1] == "goto") {
        if (a.size() != 5 && a.size() != 7) {
            *err = "usage: cam goto X Y Z [YAW PITCH]";
            return false;
        }
        for (size_t i = 2; i < a.size(); ++i) {
            if (!ParseNum(a[i], &out->v[out->nv++])) {
                *err = "cam goto: bad number '" + a[i] + "'";
                return false;
            }
        }
        return out->kind = Cmd::kGoto, true;
    }
    if (a[0] == "marker") {
        if (a.size() == 2 && a[1] == "off") return out->kind = Cmd::kMarkerOff, true;
        if (a.size() != 4 && a.size() != 5) {
            *err = "usage: marker X Y Z [RADIUS] | marker off";
            return false;
        }
        for (size_t i = 1; i < 4; ++i) {
            if (!ParseNum(a[i], &out->v[out->nv++])) {
                *err = "marker: bad number '" + a[i] + "'";
                return false;
            }
        }
        if (a.size() == 5 && (!ParseNum(a[4], &out->radius) || out->radius < 0.1f || out->radius > kMaxMarkerRadius)) {
            *err = "marker: RADIUS must be 0.1 .. 500";
            return false;
        }
        return out->kind = Cmd::kMarker, true;
    }
    return false;
}

// --- fly camera --------------------------------------------------------------------------------------------------

struct FlyInput {
    bool fwd = false, back = false, left = false, right = false, up = false, down = false;
    bool fast = false, slow = false;  // Shift: x boost_factor ([level_design] boost), Alt: x0.25
    float wheel = 0;                  // mouse wheel notches since the last step (+ = away from the user = zoom in)
    float dx = 0, dy = 0;             // mouse counts since the last step (+x right, +y down)
};

constexpr float kAltFactor = 0.25f, kMaxStepDt = 0.1f;

// Advances the camera pose by one frame: mouse look (yaw += dx k, pitch -= dy k, pitch clamped to +-89) then WASD along the
// view direction (full pitch), Space / C along world up / down; speed in m/s.
inline void FlyStep(camera_math::Pose* p, const FlyInput& in, float speed, float dt, float deg_per_count,
                    float boost_factor = 1.0f) {
    if (!(dt > 0.0f)) dt = 0.0f;
    if (dt > kMaxStepDt) dt = kMaxStepDt;
    const float dx = std::isfinite(in.dx) ? in.dx : 0.0f, dy = std::isfinite(in.dy) ? in.dy : 0.0f;
    if (!std::isfinite(p->yaw)) p->yaw = 0.0f;
    if (!std::isfinite(p->pitch)) p->pitch = 0.0f;
    p->yaw += dx * deg_per_count;
    p->yaw = std::fmod(p->yaw, 360.0f);
    if (p->yaw < 0) p->yaw += 360.0f;
    p->pitch = camera_math::Clamp(p->pitch - dy * deg_per_count, -89.0f, 89.0f);
    float f[3];
    camera_math::Forward(p->yaw, p->pitch, f);
    const float y = p->yaw * camera_math::kDeg;
    const float r[3] = {std::cos(y), 0.0f, std::sin(y)};
    const float fw = (in.fwd ? 1.0f : 0.0f) - (in.back ? 1.0f : 0.0f);
    const float st = (in.right ? 1.0f : 0.0f) - (in.left ? 1.0f : 0.0f);
    const float ud = (in.up ? 1.0f : 0.0f) - (in.down ? 1.0f : 0.0f);
    float d[3];
    for (int i = 0; i < 3; ++i) d[i] = f[i] * fw + r[i] * st + (i == 1 ? ud : 0.0f);
    const float l = std::sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]);
    if (l < 1e-6f) return;
    const float mult = (in.fast ? boost_factor : 1.0f) * (in.slow ? kAltFactor : 1.0f);
    const float step = speed * mult * dt / l;  // normalised: diagonals are not faster
    for (int i = 0; i < 3; ++i) p->pos[i] += d[i] * step;
}

// --- zoom, water clamps ----------------------------------------------------------------------------------------

constexpr float kZoomMinFov = 10.0f, kZoomMaxFov = 90.0f, kZoomPerNotch = 0.85f, kZoomTau = 0.08f;
constexpr float kCameraAboveWater = 0.5f, kRicoAboveWater = 1.0f;

// New target FOV (degrees) after `notches` of wheel (+ = zoom in = narrower), clamped.
inline float ZoomTarget(float target_fov, float notches, float lo = kZoomMinFov, float hi = kZoomMaxFov) {
    return camera_math::Clamp(target_fov * std::pow(kZoomPerNotch, notches), lo, hi);
}
// Exponential approach of the shown FOV to the target (time constant kZoomTau).
inline float ZoomSmooth(float cur, float target, float dt) {
    if (!(dt > 0.0f)) return cur;
    return cur + (target - cur) * (1.0f - std::exp(-dt / kZoomTau));
}
// Mouse-look scale at `fov` relative to the game's `base_fov` (degrees): a zoomed view turns proportionally slower.
inline float LookScale(float fov, float base_fov) {
    if (!(fov > 0.0f && base_fov > 0.0f && fov < 179.0f && base_fov < 179.0f)) return 1.0f;
    return std::tan(fov * 0.5f * camera_math::kDeg) / std::tan(base_fov * 0.5f * camera_math::kDeg);
}
// Lowest camera Y for a water surface at `water`.
inline float MinCameraY(float water) { return water + kCameraAboveWater; }
// Rico's parked Y: below the camera but never under the water surface (+1 m).
inline float ParkedY(float cam_y, float below, float water) { return std::fmax(cam_y - below, water + kRicoAboveWater); }

// Where Rico is kept: `behind` m back along the camera's horizontal view direction, `below` m under the camera.
inline void FollowTarget(const camera_math::Pose& cam, float behind, float below, float out[3]) {
    const float y = cam.yaw * camera_math::kDeg;
    out[0] = cam.pos[0] - std::sin(y) * behind;
    out[1] = cam.pos[1] - below;
    out[2] = cam.pos[2] + std::cos(y) * behind;
}

// --- marker ------------------------------------------------------------------------------------------------------

// World point -> screen (u, v in 0..1 from the top-left, y down) through the camera that rendered the frame. xf = its world
// matrix (row-major; rows right, up, Z; the camera looks along -Z), fov_v vertical radians. False when the point is behind the
// camera (depth <= 0.1 m). *depth = distance along the view direction.
inline bool Project(const float xf[16], float fov_v, float aspect, const float p[3], float* u, float* v, float* depth) {
    if (!(fov_v > 0.0f && fov_v < 3.1f) || !(aspect > 0.1f && aspect < 10.0f)) return false;
    const float d[3] = {p[0] - xf[12], p[1] - xf[13], p[2] - xf[14]};
    const float x = d[0] * xf[0] + d[1] * xf[1] + d[2] * xf[2];
    const float y = d[0] * xf[4] + d[1] * xf[5] + d[2] * xf[6];
    const float z = -(d[0] * xf[8] + d[1] * xf[9] + d[2] * xf[10]);
    if (!(z > 0.1f)) return false;
    const float t = std::tan(fov_v * 0.5f);
    *u = 0.5f + 0.5f * x / (z * t * aspect);
    *v = 0.5f - 0.5f * y / (z * t);
    *depth = z;
    return true;
}

// Point i of n on the ground circle of radius r around (cx, cy, cz).
inline void RingPoint(const float c[3], float r, int i, int n, float out[3]) {
    const float a = 6.28318530718f * static_cast<float>(i) / static_cast<float>(n);
    out[0] = c[0] + r * std::cos(a), out[1] = c[1], out[2] = c[2] + r * std::sin(a);
}

}  // namespace jc3mod::ld
