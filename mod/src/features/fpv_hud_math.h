#pragma once
// Pure maths and layout of the FPV HUD (features/fpv_hud_draw.cpp draws with it; tests/fpv_hud_test.cpp checks it offline).
// Screen space: device pixels, origin top-left, y down. Conventions of the state: features/fpv_state.h (roll + = right wing down).
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "features/fpv_state.h"

namespace jc3mod::fpv_hud {

constexpr float kPi = 3.14159265358979f;
constexpr float kDeg = kPi / 180.0f;
constexpr float kSeaLevel = 1024.0f;

struct Vec2 {
    float x, y;
};

inline float Wrap360(float d) {
    d = std::fmod(d, 360.0f);
    return d < 0 ? d + 360.0f : d;
}
inline float Wrap180(float d) {
    d = Wrap360(d);
    return d > 180.0f ? d - 360.0f : d;
}
inline float Clamp(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }
inline float Clamp01(float v) { return Clamp(v, 0.0f, 1.0f); }
inline float Fin(float v, float def = 0.0f) { return std::isfinite(v) ? v : def; }

// --- roll frame -------------------------------------------------------------------------------------------------------------
// A world-fixed direction on the view turns with the roll: the horizon's direction on screen and the "down" normal of it.
inline Vec2 HorizonDir(float roll_deg) { return {std::cos(roll_deg * kDeg), -std::sin(roll_deg * kDeg)}; }
inline Vec2 HorizonDown(float roll_deg) { return {std::sin(roll_deg * kDeg), std::cos(roll_deg * kDeg)}; }
// Screen offset of a point (lx right, ly down) given in the un-rolled view, after rolling the view.
inline Vec2 RollVec(float roll_deg, float lx, float ly) {
    const float s = std::sin(roll_deg * kDeg), c = std::cos(roll_deg * kDeg);
    return {c * lx + s * ly, -s * lx + c * ly};
}

// Pinhole focal length in pixels for a vertical field of view.
inline float FocalPx(float h, float fov_deg) { return 0.5f * h / std::tan(Clamp(fov_deg, 20.0f, 150.0f) * 0.5f * kDeg); }

// Vertical offset (px, + = down, before rolling) of the line at elevation `e_deg` when the view pitch is `pitch_deg`. False when
// the line is further than 80 degrees from the view axis.
inline bool PitchOffsetPx(float pitch_deg, float e_deg, float focal, float* off) {
    const float d = pitch_deg - e_deg;
    if (!(std::fabs(d) < 80.0f)) return false;
    *off = std::tan(d * kDeg) * focal;
    return true;
}

// Points c + d * t, t in [-l, l], that lie inside the circle (centre c0, radius r): the clipped parameter range. False if empty.
inline bool ClipLineToCircle(Vec2 p, Vec2 d, float l, Vec2 c0, float r, float* t0, float* t1) {
    const float fx = p.x - c0.x, fy = p.y - c0.y;
    const float a = d.x * d.x + d.y * d.y, b = fx * d.x + fy * d.y, c = fx * fx + fy * fy - r * r;
    if (!(a > 1e-9f)) return false;
    const float disc = b * b - a * c;
    if (disc < 0) return false;
    const float sq = std::sqrt(disc);
    *t0 = std::max(-l, (-b - sq) / a);
    *t1 = std::min(l, (-b + sq) / a);
    return *t1 > *t0;
}

// Pitch ladder: elevations (degrees, multiples of `step`, 0 excluded) of the rungs whose centre is within `radius` px of the
// view centre. Returns the count (<= max).
inline int LadderRungs(float pitch_deg, float focal, float radius, float step, float* out, int max) {
    int n = 0;
    for (int k = -80 / static_cast<int>(step); k <= 80 / static_cast<int>(step) && n < max; ++k) {
        if (k == 0) continue;
        const float e = static_cast<float>(k) * step;
        float off;
        if (PitchOffsetPx(pitch_deg, e, focal, &off) && std::fabs(off) <= radius) out[n++] = e;
    }
    return n;
}

// --- tapes ------------------------------------------------------------------------------------------------------------------
struct Tick {
    float offset;  // px from the tape centre, in the direction of increasing value
    float value;   // not wrapped (heading: caller wraps)
    bool major;
};
// Ticks every `minor` units, every `major_every`-th one is major, within +-half_span units of `value`.
inline int TapeTicks(float value, float minor, int major_every, float half_span, float px_per_unit, Tick* out, int max) {
    int n = 0;
    if (!(minor > 0) || major_every < 1) return 0;
    const int i0 = static_cast<int>(std::ceil((value - half_span) / minor)), i1 = static_cast<int>(std::floor((value + half_span) / minor));
    for (int i = i0; i <= i1 && n < max; ++i) {
        const float v = static_cast<float>(i) * minor;
        out[n++] = {(v - value) * px_per_unit, v, ((i % major_every) + major_every) % major_every == 0};
    }
    return n;
}

// --- text -------------------------------------------------------------------------------------------------------------------
inline void HeadingLabel(float deg, char* buf, size_t n) {
    static const char* const k8[8] = {"N", "NE", "E", "SE", "S", "SW", "W", "NW"};
    const int d = static_cast<int>(std::lround(Wrap360(deg))) % 360;
    if (d % 45 == 0) snprintf(buf, n, "%s", k8[d / 45]);
    else snprintf(buf, n, "%03d", d);
}
inline void FormatRange(float m, char* buf, size_t n) {
    if (!(m >= 0) || !std::isfinite(m)) snprintf(buf, n, "---");
    else if (m < 1000.0f) snprintf(buf, n, "%d M", static_cast<int>(std::lround(m)));
    else snprintf(buf, n, "%.1f KM", std::min(m, 99900.0f) / 1000.0f);
}
inline void FormatTime(float s, char* buf, size_t n) {
    const int t = static_cast<int>(Clamp(Fin(s), 0.0f, 359999.0f));
    if (t >= 3600) snprintf(buf, n, "%d:%02d:%02d", t / 3600, (t / 60) % 60, t % 60);
    else snprintf(buf, n, "%02d:%02d", t / 60, t % 60);
}
inline const char* ModeName(features::fpv::FlyMode m) {
    switch (m) {
        case features::fpv::FlyMode::Hold: return "HOLD";
        case features::fpv::FlyMode::Kamikaze: return "KAMIKAZE";
        default: return "FLY";
    }
}
inline const char* WeaponName(features::fpv::FlyMode m, features::fpv::WeaponState w) {
    if (m == features::fpv::FlyMode::Kamikaze) return w == features::fpv::WeaponState::Safe ? "DET SAFE" : "DET ARMED";
    switch (w) {
        case features::fpv::WeaponState::None: return "NO WEAPON";
        case features::fpv::WeaponState::Safe: return "GUN SAFE";
        case features::fpv::WeaponState::Firing: return "GUN FIRING";
        default: return "GUN READY";
    }
}

// --- small helpers ----------------------------------------------------------------------------------------------------------
inline int SignalBars(float signal, int bars) {
    if (!(signal > 0)) return 0;
    return std::min(bars, std::max(1, static_cast<int>(std::ceil(Clamp01(signal) * static_cast<float>(bars) - 1e-4f))));
}
inline bool BlinkOn(double t, double period, double duty) {
    const double f = std::fmod(t, period) / period;
    return (f < 0 ? f + 1.0 : f) < duty;
}
inline float Hash01(uint32_t x) {
    x ^= x >> 16; x *= 0x7feb352dU; x ^= x >> 15; x *= 0x846ca68bU; x ^= x >> 16;
    return static_cast<float>(x & 0xFFFFFFu) / 16777216.0f;
}
inline float HorizSpeed(const float v[3]) { return std::sqrt(v[0] * v[0] + v[2] * v[2]); }
inline float Speed(const float v[3]) { return std::sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]); }

// Flight path vector: where the velocity points in the view. Offset in px from the view centre (rolled). False when the drone is
// (nearly) still or moves away from the view direction (more than ~80 degrees off axis).
inline bool FlightPathOffset(float yaw_deg, float pitch_deg, float roll_deg, const float vel[3], float focal, Vec2* out) {
    const float sp = Speed(vel);
    if (!(sp > 1.0f)) return false;
    const float y = yaw_deg * kDeg, p = pitch_deg * kDeg;
    const float f[3] = {std::sin(y) * std::cos(p), std::sin(p), -std::cos(y) * std::cos(p)};
    const float r[3] = {std::cos(y), 0.0f, std::sin(y)};
    const float u[3] = {-std::sin(y) * std::sin(p), std::cos(p), std::cos(y) * std::sin(p)};
    auto dot = [&](const float* a) { return a[0] * vel[0] + a[1] * vel[1] + a[2] * vel[2]; };
    const float z = dot(f);
    if (!(z > 0.17f * sp)) return false;
    *out = RollVec(roll_deg, dot(r) / z * focal, -dot(u) / z * focal);
    return true;
}

// --- layout -----------------------------------------------------------------------------------------------------------------
struct Layout {
    float w, h, cx, cy;
    float u;        // device px per font pixel, small text (2 at 1080p)
    float m;        // device px per font pixel, medium text
    float line;     // line thickness
    float safe_w;   // width of the 16:9 safe area (min(w, 16/9 h))
    float ladder_r; // radius of the pitch ladder
    float tape_h;   // height of the speed / altitude tapes
    float tape_in;  // distance of the tape spines from the centre
    float head_w;   // width of the heading tape
    float margin;   // outer margin
};
inline Layout MakeLayout(float w, float h) {
    Layout l{};
    l.w = w, l.h = h, l.cx = w * 0.5f, l.cy = h * 0.5f;
    l.u = std::max(1.0f, std::round(h / 540.0f));
    l.m = l.u + std::max(1.0f, std::round(l.u * 0.5f));
    l.line = std::max(1.5f, h / 540.0f);
    l.safe_w = std::min(w, h * (16.0f / 9.0f));
    l.ladder_r = 0.24f * h;
    l.tape_h = 0.34f * h;
    l.tape_in = 0.30f * l.safe_w;
    l.head_w = 0.30f * l.safe_w;
    l.margin = std::round(0.035f * h);
    return l;
}

// --- harness grammar --------------------------------------------------------------------------------------------------------
// `fpv hud status` | `fpv hud demo on|off|status|run|t SECONDS|mode auto|fly|hold|kamikaze`  (a[0] == "fpv", a[1] == "hud").
struct HudCmd {
    enum Kind { Status, DemoOn, DemoOff, DemoStatus, DemoRun, DemoTime, DemoMode } kind = Status;
    float t = 0;
    int mode = -1;  // DemoMode: -1 = auto (cycle), else a FlyMode value
};
inline bool ParseHudCmd(const std::vector<std::string>& a, HudCmd* out, std::string* err) {
    const char* usage = "usage: fpv hud status | fpv hud demo on|off|status|run | fpv hud demo t SECONDS | fpv hud demo mode auto|fly|hold|kamikaze";
    if (a.size() < 2 || a[0] != "fpv" || a[1] != "hud") return *err = usage, false;
    if (a.size() == 2 || a[2] == "status") return out->kind = HudCmd::Status, true;
    if (a[2] != "demo" || a.size() < 4) return *err = usage, false;
    const std::string& v = a[3];
    if (v == "on") return out->kind = HudCmd::DemoOn, true;
    if (v == "off") return out->kind = HudCmd::DemoOff, true;
    if (v == "status") return out->kind = HudCmd::DemoStatus, true;
    if (v == "run") return out->kind = HudCmd::DemoRun, true;
    if (v == "t") {
        if (a.size() < 5) return *err = usage, false;
        char* end = nullptr;
        const float f = std::strtof(a[4].c_str(), &end);
        if (end == a[4].c_str() || *end || !std::isfinite(f) || f < 0 || f > 1e6f) return *err = "bad time (seconds >= 0)", false;
        out->kind = HudCmd::DemoTime, out->t = f;
        return true;
    }
    if (v == "mode") {
        if (a.size() < 5) return *err = usage, false;
        const std::string& m = a[4];
        out->kind = HudCmd::DemoMode;
        if (m == "auto") out->mode = -1;
        else if (m == "fly") out->mode = static_cast<int>(features::fpv::FlyMode::Fly);
        else if (m == "hold") out->mode = static_cast<int>(features::fpv::FlyMode::Hold);
        else if (m == "kamikaze") out->mode = static_cast<int>(features::fpv::FlyMode::Kamikaze);
        else return *err = "mode: auto|fly|hold|kamikaze", false;
        return true;
    }
    return *err = usage, false;
}

// --- demo -------------------------------------------------------------------------------------------------------------------
// Deterministic fake flight for `fpv hud demo`: attitude, speed, range, link and battery all sweep through their ranges.
// mode_override < 0: the mode cycles FLY / HOLD / KAMIKAZE every 12 s; else a FlyMode value.
inline void DemoState(double t, int mode_override, features::fpv::State* s) {
    using namespace features::fpv;
    const float tf = static_cast<float>(t);
    *s = State{};
    s->active = true;
    s->yaw_deg = Wrap360(tf * 6.0f + 20.0f);
    s->roll_deg = 38.0f * std::sin(tf * 0.7f);
    s->pitch_deg = 14.0f * std::sin(tf * 0.45f) - 4.0f;
    s->fov_deg = 100.0f;
    int mode = mode_override;
    if (mode < 0) mode = static_cast<int>(std::floor(t / 12.0)) % 3;
    s->mode = static_cast<FlyMode>(mode);
    const float sp = (s->mode == FlyMode::Hold) ? 2.0f + 2.0f * std::sin(tf) : 24.0f + 20.0f * std::sin(tf * 0.31f);
    const float drift_yaw = (s->yaw_deg + 8.0f * std::sin(tf * 1.3f)) * kDeg;
    s->vel[0] = sp * std::sin(drift_yaw);
    s->vel[1] = 4.0f * std::sin(tf * 0.5f);
    s->vel[2] = -sp * std::cos(drift_yaw);
    s->pos[0] = 1500.0f + tf * 3.0f;
    s->pos[1] = kSeaLevel + 120.0f + 45.0f * std::sin(tf * 0.2f);
    s->pos[2] = -800.0f;
    s->alt_agl = 40.0f + 34.0f * std::sin(tf * 0.2f);
    s->aim_range = std::fmod(tf, 11.0f) > 9.0f ? -1.0f : 20.0f + 180.0f * (0.5f + 0.5f * std::sin(tf * 0.37f));
    s->home_dist = 300.0f + 250.0f * std::sin(tf * 0.1f);
    s->weapon = (s->mode == FlyMode::Kamikaze) ? WeaponState::None
                : (s->mode == FlyMode::Hold && std::fmod(tf, 6.0f) < 1.5f) ? WeaponState::Firing
                                                                           : WeaponState::Ready;
    s->health = Clamp01(0.7f + 0.3f * std::cos(tf * 0.1f));
    s->signal = Clamp01(0.55f + 0.5f * std::sin(tf * 0.13f));
    s->battery = Clamp01(1.0f - std::fmod(tf, 120.0f) / 120.0f);
    s->rec_s = tf;
}

}  // namespace jc3mod::fpv_hud
