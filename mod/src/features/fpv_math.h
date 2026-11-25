#pragma once
// Pure pieces of the FPV drone feature (fpv.cpp; docs/research/FPV_drones.md): the `fpv` command grammar, the target syntax and the
// body-matrix attitude. No game code; checked offline by mod/tests/fpv_test.cpp.
//
// Vehicle matrices are row major, translation in 12..14: rows = right, up, -nose (the camera / character convention: the body looks
// along -Z). Verified in-game (FPV-2 chase shot: a camera at -6 m along row 2 saw the drone's gun). So: forward f = -row 2, up u = row 1,
// right r = f x u = row 0. NB a `spawn at ... HEADING` vehicle therefore points its nose at HEADING + 180 (spawn_math builds +row 2 = HEADING).
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <string>
#include <vector>

namespace jc3mod::fpv_math {

constexpr float kDeg = 3.14159265358979f / 180.0f;

// --- attitude ----------------------------------------------------------------------------------------------------

struct Attitude {
    float yaw = 0;    // degrees 0..360, 0 = north (-Z), 90 = east (+X)
    float pitch = 0;  // degrees, + = nose up
    float roll = 0;   // degrees (-180, 180], + = right side down
};

inline void Cross(const float a[3], const float b[3], float o[3]) {
    o[0] = a[1] * b[2] - a[2] * b[1], o[1] = a[2] * b[0] - a[0] * b[2], o[2] = a[0] * b[1] - a[1] * b[0];
}

inline Attitude AttitudeOf(const float m[16]) {
    const float f[3] = {-m[8], -m[9], -m[10]}, u[3] = {m[4], m[5], m[6]};
    float r[3];
    Cross(f, u, r);
    Attitude a;
    a.yaw = std::atan2(f[0], -f[2]) / kDeg;
    if (a.yaw < 0) a.yaw += 360.0f;
    const float fy = f[1] < -1 ? -1 : (f[1] > 1 ? 1 : f[1]);
    a.pitch = std::asin(fy) / kDeg;
    // yaw, then pitch, then roll about the nose: right.y = -cos(pitch) sin(roll), up.y = cos(pitch) cos(roll), and cos(pitch) >= 0
    a.roll = std::atan2(-r[1], u[1]) / kDeg;
    return a;
}

// Body-frame components of a world vector (forward, right, up), for the hold controller and the probe.
inline void ToBody(const float m[16], const float w[3], float* fwd, float* right, float* up) {
    const float f[3] = {-m[8], -m[9], -m[10]}, u[3] = {m[4], m[5], m[6]};
    float r[3];
    Cross(f, u, r);
    *fwd = f[0] * w[0] + f[1] * w[1] + f[2] * w[2];
    *right = r[0] * w[0] + r[1] * w[1] + r[2] * w[2];
    *up = u[0] * w[0] + u[1] * w[1] + u[2] * w[2];
}

// --- targets -----------------------------------------------------------------------------------------------------

// Which drone a command means: the newest tracked drone spawned by `spawn at` (none given), an `npcs` id (`npc:N` or a short decimal
// number), or a placed object id (12 / 16 hex digits or `<loc>:<oid48>`, resolved by fpv.cpp through the object map).
struct Target {
    enum Kind { kLatest = 0, kNpc, kOid } kind = kLatest;
    int npc = -1;
    std::string oid;
};

inline bool ParseTarget(const std::string& s, Target* t) {
    if (s.empty() || s == "-" || s == "latest") {
        t->kind = Target::kLatest;
        return true;
    }
    const std::string d = s.rfind("npc:", 0) == 0 ? s.substr(4) : s;
    const bool digits = !d.empty() && d.size() <= 6 && d.find_first_not_of("0123456789") == std::string::npos;
    if (digits) {  // oids are 12 or 16 hex digits, npcs ids short
        t->kind = Target::kNpc;
        t->npc = std::atoi(d.c_str());
        return true;
    }
    if (s.rfind("npc:", 0) == 0) return false;
    t->kind = Target::kOid;
    t->oid = s;
    return true;
}

// --- camera (FPV-2) ------------------------------------------------------------------------------------------------

// Camera mount on the drone: `fwd` / `up` metres along the body's nose / up axes (negative fwd = a chase view behind it), `tilt`
// degrees about the body's right axis (+ = up), field of view (<= 0 = the game's), `roll` 1 = the picture rolls with the drone (FPV),
// 0 = level horizon (yaw and pitch only), `stab` = gimbal-stabilized (only the drone's heading is followed; the airframe's own pitch /
// roll, e.g. its braking flares, do not move the picture): 1 on, 0 off, -1 auto (on in Hold, off in Fly / Kamikaze).
struct Mount {
    float fwd = 1.2f, up = -0.2f, tilt = -10.0f, fov = 0.0f;
    bool roll = true;
    int stab = -1;
};

inline bool Stabilized(const Mount& m, bool hold) { return m.stab > 0 || (m.stab < 0 && hold); }

// The camera matrix for a drone matrix (row major: right, up, Z, translation; the camera looks along -Z), as camera.cpp writes it.
// `seat` (optional): the matrix whose axes place the mount (the real drone body); the view direction comes from `body`.
inline void CameraMatrix(const float body[16], const Mount& mt, float extra_tilt, float out[16], bool stab = false,
                         const float* seat = nullptr) {
    float f[3] = {-body[8], -body[9], -body[10]}, u[3] = {body[4], body[5], body[6]};
    if (stab) {  // a level body with the drone's heading (nose, else -up when it points straight up / down)
        float hx = f[0], hz = f[2];
        if (hx * hx + hz * hz < 1e-4f) hx = -u[0] * (f[1] > 0 ? 1.0f : -1.0f), hz = -u[2] * (f[1] > 0 ? 1.0f : -1.0f);
        const float hl = std::sqrt(hx * hx + hz * hz);
        if (hl > 1e-6f) f[0] = hx / hl, f[1] = 0, f[2] = hz / hl, u[0] = 0, u[1] = 1, u[2] = 0;
    }
    float r[3];
    Cross(f, u, r);
    const float t = (mt.tilt + extra_tilt) * kDeg;
    float fc[3], uc[3];
    for (int i = 0; i < 3; ++i) fc[i] = f[i] * std::cos(t) + u[i] * std::sin(t), uc[i] = u[i] * std::cos(t) - f[i] * std::sin(t);
    float rc[3] = {r[0], r[1], r[2]};
    if (!mt.roll) {  // level horizon: right = forward x world up (horizontal), up = right x forward
        const float hl = std::sqrt(fc[0] * fc[0] + fc[2] * fc[2]);
        if (hl > 1e-4f) rc[0] = -fc[2] / hl, rc[1] = 0, rc[2] = fc[0] / hl;
        Cross(rc, fc, uc);
    }
    const float* sb = seat ? seat : body;  // the mount sits on the real body
    const float bf[3] = {-sb[8], -sb[9], -sb[10]}, bu[3] = {sb[4], sb[5], sb[6]};
    const float p[3] = {body[12] + bf[0] * mt.fwd + bu[0] * mt.up, body[13] + bf[1] * mt.fwd + bu[1] * mt.up,
                        body[14] + bf[2] * mt.fwd + bu[2] * mt.up};
    const float m[16] = {rc[0], rc[1], rc[2], 0, uc[0], uc[1], uc[2], 0, -fc[0], -fc[1], -fc[2], 0, p[0], p[1], p[2], 1};
    for (int i = 0; i < 16; ++i) out[i] = m[i];
}

// --- control (FPV-3) -----------------------------------------------------------------------------------------------

// CSteering::EAction numbers the helicopter reader asks for (jc3vr input_action_map.rs; fpv_a.c).
constexpr int kActFirePrimary = 9, kActFireSecondary = 12;
constexpr int kActHeliForward = 46, kActHeliBackward = 47, kActHeliTurnLeft = 48, kActHeliTurnRight = 49;
constexpr int kActHeliRollLeft = 50, kActHeliRollRight = 51, kActHeliIncAlt = 52, kActHeliDecAlt = 53, kActHeliAiTargetAlt = 54;
constexpr int kActions = 256;

// Stick channels, -1..1: pitch + = nose down / fly forward, roll + = right, yaw + = turn right, collective + = up.
struct Channels {
    float pitch = 0, roll = 0, yaw = 0, collective = 0;
};

inline float Clamp(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }
inline float Clamp1(float v) { return std::isfinite(v) ? Clamp(v, -1.0f, 1.0f) : 0.0f; }

// Our action map's values for one frame (IsPressed = value != 0). The collective goes through action 54 (HELI_AI_TARGET_ALTITUDE):
// the reader takes GetValue(54) into +0x44c whenever 54 is pressed, whatever the seat; 52 / 53 are only read for a seat-0 driver.
inline void ActionValues(const Channels& c, bool fire1, bool fire2, float v[kActions]) {
    for (int i = 0; i < kActions; ++i) v[i] = 0;
    const float p = Clamp1(c.pitch), r = Clamp1(c.roll), y = Clamp1(c.yaw), k = Clamp1(c.collective);
    v[kActHeliForward] = p > 0 ? p : 0, v[kActHeliBackward] = p < 0 ? -p : 0;
    v[kActHeliRollRight] = r > 0 ? r : 0, v[kActHeliRollLeft] = r < 0 ? -r : 0;
    v[kActHeliTurnRight] = y > 0 ? y : 0, v[kActHeliTurnLeft] = y < 0 ? -y : 0;
    v[kActHeliIncAlt] = k > 0 ? k : 0, v[kActHeliDecAlt] = k < 0 ? -k : 0;
    v[kActHeliAiTargetAlt] = k;  // IsPressed(54) is answered true by the shim itself, so 0 means 0
    v[kActFirePrimary] = fire1 ? 1.0f : 0.0f, v[kActFireSecondary] = fire2 ? 1.0f : 0.0f;
}

// What the helicopter reader writes from those values (+0x44c collective, +0x454 yaw, +0x460 roll, +0x464 pitch).
struct Steering {
    float collective = 0, yaw = 0, roll = 0, pitch = 0;
};
inline Steering SteeringOf(const float v[kActions]) {
    Steering s;
    s.roll = v[kActHeliRollRight] - v[kActHeliRollLeft];
    s.yaw = Clamp1(v[kActHeliTurnRight] - v[kActHeliTurnLeft]);
    s.pitch = -(v[kActHeliForward] - v[kActHeliBackward]);
    s.collective = v[kActHeliAiTargetAlt];
    return s;
}

// Keys -> a channel that ramps toward the held direction at `rate` per second (and back to 0 when released).
inline float Ramp(float cur, float want, float rate, float dt) {
    const float step = rate * Clamp(dt, 0.0f, 0.25f);
    if (want > cur) return cur + step > want ? want : cur + step;
    return cur - step < want ? want : cur - step;
}

// Hold (station keeping): a PD controller on the position error in the level heading frame. Sticks move the target (m/s), so Hold
// flies like a camera drone's position mode. Gains and signs are [fpv] ini values (calibration = FPV-3 in-game).
struct HoldGains {
    float kp_xy = 0.12f, kd_xy = 0.30f, max_xy = 0.6f;   // stick per m, per m/s, limit
    float kp_z = 0.20f, kd_z = 0.35f, max_z = 0.8f;
    float sign_pitch = 1, sign_roll = 1, sign_coll = 1;  // flip a channel if the airframe answers the other way
    float speed_xy = 6.0f, speed_z = 3.0f;               // target speed at full stick
};

struct HoldState {
    bool valid = false;
    float target[3] = {};
};

// Heading frame of a yaw angle (degrees): forward and right on the ground plane.
inline void HeadingAxes(float yaw_deg, float fwd[3], float right[3]) {
    const float y = yaw_deg * kDeg;
    fwd[0] = std::sin(y), fwd[1] = 0, fwd[2] = -std::cos(y);
    right[0] = std::cos(y), right[1] = 0, right[2] = std::sin(y);
}

// One controller step: moves the target by the sticks (in.pitch / roll / collective), returns the channels to send. Yaw passes through.
inline Channels HoldStep(HoldState* h, const float pos[3], const float vel[3], float yaw_deg, const Channels& in, const HoldGains& g,
                         float dt) {
    if (!h->valid) {
        for (int i = 0; i < 3; ++i) h->target[i] = pos[i];
        h->valid = true;
    }
    float fw[3], rt[3];
    HeadingAxes(yaw_deg, fw, rt);
    dt = Clamp(dt, 0.0f, 0.25f);
    for (int i = 0; i < 3; i += 2) h->target[i] += (fw[i] * Clamp1(in.pitch) + rt[i] * Clamp1(in.roll)) * g.speed_xy * dt;
    h->target[1] += Clamp1(in.collective) * g.speed_z * dt;
    // never lead the drone by more than 10 m (a held stick into a wall)
    float e[3] = {h->target[0] - pos[0], h->target[1] - pos[1], h->target[2] - pos[2]};
    const float el = std::sqrt(e[0] * e[0] + e[1] * e[1] + e[2] * e[2]);
    if (el > 10.0f) {
        for (int i = 0; i < 3; ++i) e[i] *= 10.0f / el, h->target[i] = pos[i] + e[i];
    }
    const float ef = e[0] * fw[0] + e[2] * fw[2], er = e[0] * rt[0] + e[2] * rt[2];
    const float vf = vel[0] * fw[0] + vel[2] * fw[2], vr = vel[0] * rt[0] + vel[2] * rt[2];
    Channels out;
    out.pitch = g.sign_pitch * Clamp(g.kp_xy * ef - g.kd_xy * vf, -g.max_xy, g.max_xy);
    out.roll = g.sign_roll * Clamp(g.kp_xy * er - g.kd_xy * vr, -g.max_xy, g.max_xy);
    out.collective = g.sign_coll * Clamp(g.kp_z * e[1] - g.kd_z * vel[1], -g.max_z, g.max_z);
    out.yaw = Clamp1(in.yaw);
    return out;
}

// Fly altitude assist (FPV-3 in-game: the airframe sinks 5-8 m/s in its braking flare after a pitch / yaw input): while the collective
// stick is centred the height at release is held with the Hold z gains; a moved stick passes through. In-game: collective 0.5 =
// about 14 m/s climb (a vertical speed command more than a thrust).
struct AltAssist {
    bool valid = false;
    float y = 0;
};

inline float AltAssistStep(AltAssist* a, float stick, float y, float vy, const HoldGains& g) {
    if (std::fabs(stick) > 0.05f || !std::isfinite(y)) {
        a->valid = false;
        return Clamp1(stick);
    }
    if (!a->valid) a->valid = true, a->y = y;
    return g.sign_coll * Clamp(g.kp_z * (a->y - y) - g.kd_z * vy, -g.max_z, g.max_z);
}

// Heading hold (FPV-3 round 4: Hold kept position but the heading crept 180 -> 164 deg in 40 s). The yaw channel is a turn-rate
// command (0.5 = about 11 deg/s in-game), so a P term on the heading error is enough: latch the heading when the yaw stick centres.
struct YawHold {
    bool valid = false;
    float yaw = 0;
};

inline float ArcDeg(float a, float b) {  // shortest signed arc a -> b, (-180, 180]
    float d = std::fmod(b - a, 360.0f);
    if (d > 180.0f) d -= 360.0f;
    if (d <= -180.0f) d += 360.0f;
    return d;
}

inline float YawHoldStep(YawHold* h, float stick, float yaw_deg, float kp, float max = 0.5f) {
    if (std::fabs(stick) > 0.05f || !std::isfinite(yaw_deg)) {
        h->valid = false;
        return Clamp1(stick);
    }
    if (!h->valid) h->valid = true, h->yaw = yaw_deg;
    return Clamp(kp * ArcDeg(yaw_deg, h->yaw), -max, max);
}

// Kamikaze contact (FPV-5): the drone was fast and lost most of its speed within one tick (it hit something), or the nose ray finds
// something closer than `ray_m` while flying toward it fast. Speeds in m/s; nose_hit < 0 = nothing ahead.
// Round 4: it fired ~1 s after `fpv kamikaze` over a forest (nose ray into the canopy while the drone tipped forward), so the
// trigger arms only after `arm_s` in the mode and once the drone has been at speed, and the nose ray needs a higher closing speed.
struct ImpactRule {
    float min_speed = 8.0f;     // speed-drop rule: only above this speed
    float drop = 6.0f;          // speed lost in one tick
    float ray_m = 1.5f;         // nose ray distance
    float ray_speed = 12.0f;    // nose ray rule: closing speed at least this
    float arm_s = 1.5f;         // nothing triggers before this long in the mode
    float stuck_cmd = 0.5f;     // stuck rule: forward stick at least this ...
    float stuck_speed = 2.0f;   // ... while slower than this ...
    float stuck_s = 1.0f;       // ... for this long (round 6: wedged in a tree canopy, never fast enough for the other rules)
    float bump_speed = 4.0f;    // bump rule (Fly model): the model flies at least this fast ...
    float bump_dv = 1.2f;       // ... and the body's velocity left the model's by this much in one tick (round 7: a car at 7.7 m/s
                                // took 1-2 m/s per tick off and the drone slid over it) ...
    float bump_dv_speed = 0.05f;  // ... plus this per m/s of model speed (round 10: free flight 1.3 at 36 m/s, 2.4 at 50 m/s)
};

enum ImpactCause { kNoImpact = 0, kImpactDrop = 1, kImpactRay = 2, kImpactStuck = 3, kImpactBump = 4 };

// Bump rule: the model's velocity was written to the body last tick, so a per-tick difference to the real velocity is a collision
// (dv = horizontal difference, or the upward push while descending; fpv.cpp).
inline bool Bump(float model_speed, float dv, float armed_s, const ImpactRule& r) {
    return armed_s >= r.arm_s && model_speed >= r.bump_speed && dv >= r.bump_dv + r.bump_dv_speed * model_speed;
}

// Stuck rule timer: true once the drone was pushed forward without getting anywhere for stuck_s (only after arming).
inline bool Stuck(float* timer, float fwd_cmd, float speed, float armed_s, float dt, const ImpactRule& r) {
    if (armed_s >= r.arm_s && fwd_cmd >= r.stuck_cmd && speed < r.stuck_speed) {
        *timer += Clamp(dt, 0.0f, 0.25f);
    } else {
        *timer = 0;
    }
    return *timer >= r.stuck_s;
}

inline int Impact(float prev_speed, float speed, float closing_speed, float nose_hit, float armed_s, const ImpactRule& r) {
    if (armed_s < r.arm_s) return kNoImpact;
    if (prev_speed >= r.min_speed && prev_speed - speed >= r.drop) return kImpactDrop;
    if (nose_hit >= 0 && nose_hit <= r.ray_m && closing_speed >= r.ray_speed) return kImpactRay;
    return kNoImpact;
}

// --- Fly feel: our own drone model (FPV controls, user spec 2026-10-25) ----------------------------------------------
// The airframe's own Fly answer is arcade (stick -> speed, a cosmetic lean, a braking flare on release), so Fly runs this model and
// drives the Havok body with it: W / S / A / D set a target tilt (both at once = a diagonal); the tilt follows at `tilt_rate` toward a
// larger tilt (time constant `tilt_tau`) and relaxes back with `return_tau` (smooth, no overshoot); the tilt accelerates the drone
// along it (g tan(tilt) in the heading frame) against a linear `drag` (top speed = g tan(max_tilt) / drag); the collective is a climb
// speed, the height is held while it is centred; mouse X / Q E turn the heading. Every tick the body gets the model's velocity
// (re-synced from the real one after a collision) and an angular velocity that turns it onto the model's attitude.

struct FlyFeel {
    float max_tilt = 50.0f;     // deg at full stick (user 2026-10-25: 25, then 40 flew too slowly)
    float tilt_rate = 250.0f;   // deg/s, at most, toward a larger tilt
    float tilt_tau = 0.10f;     // s, toward a larger tilt
    float return_tau = 0.18f;   // s, back toward level (released keys; round 7: 0.22 took 0.55-0.66 s to < 2 deg)
    float drag = 0.28f;         // 1/s (top speed at 50 deg: 9.81 tan 50 / 0.28 = 42 m/s, 150 km/h; boost 58 deg: 56 m/s)
    float climb = 14.0f;        // m/s at full collective (round 11, user: "flying up and down is very slow")
    float climb_tau = 0.2f;     // s
    float alt_kp = 1.5f;        // height hold: m/s per m of error
    float key_yaw_rate = 90.0f; // deg/s (Q / E, pad)
    float mouse_yaw = 0.15f;    // deg per mouse count
    float att_tau = 0.06f;      // s: body attitude follows the model (round 11: 0.1 let fast turns swing the rotors past the camera)
    float resync = 3.0f;        // m/s: a bigger velocity change than ours = a collision; the model takes the real velocity
};

struct FlyModel {
    bool valid = false;
    float yaw = 0;              // deg (heading of the nose)
    float tilt_p = 0;           // deg, + = nose down (accelerates forward)
    float tilt_r = 0;           // deg, + = right side down (accelerates right)
    float v[3] = {};            // world velocity, m/s
    float hold_y = 0;           // height held while the collective is centred
    bool hold_valid = false;
};

inline float TiltStep(float cur, float target, float dt, const FlyFeel& f) {
    const bool growing = std::fabs(target) > std::fabs(cur) + 1e-4f && (target * cur >= 0);
    const float tau = growing ? f.tilt_tau : f.return_tau;
    float next = cur + (target - cur) * (tau > 0 ? 1.0f - std::exp(-dt / tau) : 1.0f);
    if (growing && f.tilt_rate > 0) {
        const float lim = f.tilt_rate * dt;
        next = Clamp(next, cur - lim, cur + lim);
    }
    return next;
}

// One model step. stick = pitch (+ forward), roll (+ right), collective; yaw_deg = heading change this step (mouse + keys); y / v_real =
// the body's height and velocity now. Returns true when the model re-synced to v_real (collision).
inline bool FlyModelStep(FlyModel* m, const Channels& stick, float yaw_deg, float y, const float v_real[3], float dt, const FlyFeel& f) {
    dt = Clamp(dt, 0.0f, 0.1f);
    bool resynced = false;
    if (!m->valid) {
        for (int i = 0; i < 3; ++i) m->v[i] = v_real[i];
        m->valid = true;
    } else {
        const float d[3] = {v_real[0] - m->v[0], v_real[1] - m->v[1], v_real[2] - m->v[2]};
        if (std::sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]) > f.resync) {
            for (int i = 0; i < 3; ++i) m->v[i] = v_real[i];
            resynced = true;
        }
    }
    m->yaw = std::fmod(m->yaw + yaw_deg, 360.0f);
    if (m->yaw < 0) m->yaw += 360.0f;
    m->tilt_p = TiltStep(m->tilt_p, Clamp1(stick.pitch) * f.max_tilt, dt, f);
    m->tilt_r = TiltStep(m->tilt_r, Clamp1(stick.roll) * f.max_tilt, dt, f);
    float fw[3], rt[3];
    HeadingAxes(m->yaw, fw, rt);
    const float g = 9.81f;
    const float af = g * std::tan(m->tilt_p * kDeg), ar = g * std::tan(m->tilt_r * kDeg);
    for (int i = 0; i < 3; i += 2) m->v[i] += (fw[i] * af + rt[i] * ar - f.drag * m->v[i]) * dt;
    float want_vy;
    if (std::fabs(stick.collective) > 0.05f) {
        want_vy = Clamp1(stick.collective) * f.climb;
        m->hold_valid = false;
    } else {
        if (!m->hold_valid) m->hold_y = y, m->hold_valid = true;
        want_vy = Clamp(f.alt_kp * (m->hold_y - y), -f.climb, f.climb);
    }
    m->v[1] += (want_vy - m->v[1]) * (f.climb_tau > 0 ? 1.0f - std::exp(-dt / f.climb_tau) : 1.0f);
    return resynced;
}

// Camera gimbal (user 2026-10-25: "fine if the camera moves a bit for visual effect, but not much; it can visibly self correct"):
// the picture keeps `keep` of the frame's tilt for good, plus `kick` of how far the tilt has just moved away from its own slow
// average (time constant `ret`): a W press tips the view a few degrees at once, then it eases back to the small kept share.
struct Gimbal {
    bool valid = false;
    float avg = 0;  // the tilt's slow average (deg)
};
inline float GimbalStep(Gimbal* g, float tilt, float keep, float kick, float ret, float dt) {
    if (!g->valid) g->avg = tilt, g->valid = true;
    g->avg += (tilt - g->avg) * (ret > 0 ? 1.0f - std::exp(-Clamp(dt, 0.0f, 0.25f) / ret) : 1.0f);
    return tilt * keep + (tilt - g->avg) * kick;
}

// A body matrix (rows = right, up, -nose) for a heading, pitch (+ nose up) and roll (+ right side down), translation pos.
inline void BodyMatrix(float yaw_deg, float pitch_deg, float roll_deg, const float pos[3], float m[16]) {
    const float h = yaw_deg * kDeg, p = pitch_deg * kDeg, q = roll_deg * kDeg;
    const float f[3] = {std::sin(h), 0, -std::cos(h)}, u[3] = {0, 1, 0};
    float f2[3], u2[3], r2[3], u3[3], r3[3];
    for (int i = 0; i < 3; ++i) f2[i] = f[i] * std::cos(p) + u[i] * std::sin(p), u2[i] = u[i] * std::cos(p) - f[i] * std::sin(p);
    Cross(f2, u2, r2);
    for (int i = 0; i < 3; ++i) u3[i] = u2[i] * std::cos(q) + r2[i] * std::sin(q);
    Cross(f2, u3, r3);
    const float o[16] = {r3[0], r3[1], r3[2], 0, u3[0], u3[1], u3[2], 0, -f2[0], -f2[1], -f2[2], 0, pos[0], pos[1], pos[2], 1};
    for (int i = 0; i < 16; ++i) m[i] = o[i];
}

inline void ModelMatrix(const FlyModel& fm_, const float pos[3], float m[16]) { BodyMatrix(fm_.yaw, -fm_.tilt_p, fm_.tilt_r, pos, m); }

// World angular velocity (rad/s, right-handed) that turns the body `cur` onto `want` in about `tau` seconds, at most `max` rad/s.
// Rows of a body matrix are its axes in world space, so R = M^T and the error rotation is E = Mw^T Mc (world frame).
inline void AttitudeRate(const float cur[16], const float want[16], float tau, float max, float w[3]) {
    float e[3][3];
    for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 3; ++j) {
            float s = 0;
            for (int k = 0; k < 3; ++k) s += want[4 * k + i] * cur[4 * k + j];
            e[i][j] = s;
        }
    }
    const float tr = e[0][0] + e[1][1] + e[2][2];
    const float c = Clamp((tr - 1) * 0.5f, -1.0f, 1.0f);
    const float angle = std::acos(c);
    float ax[3] = {e[2][1] - e[1][2], e[0][2] - e[2][0], e[1][0] - e[0][1]};
    const float sl = std::sqrt(ax[0] * ax[0] + ax[1] * ax[1] + ax[2] * ax[2]);
    if (sl < 1e-6f || angle < 1e-5f) {
        w[0] = w[1] = w[2] = 0;
        return;
    }
    float rate = angle / (tau > 1e-3f ? tau : 1e-3f);
    if (rate > max) rate = max;
    for (int i = 0; i < 3; ++i) w[i] = ax[i] / sl * rate;
}

// Rotates a body matrix by world angular velocity w for dt (Rodrigues on each axis row; tests and the HUD's prediction).
inline void Rotate(float m[16], const float w[3], float dt) {
    const float wl = std::sqrt(w[0] * w[0] + w[1] * w[1] + w[2] * w[2]);
    if (wl < 1e-9f) return;
    const float k[3] = {w[0] / wl, w[1] / wl, w[2] / wl}, a = wl * dt, c = std::cos(a), s = std::sin(a);
    for (int r = 0; r < 3; ++r) {
        float* v = m + 4 * r;
        float kxv[3];
        Cross(k, v, kxv);
        const float kd = k[0] * v[0] + k[1] * v[1] + k[2] * v[2];
        float o[3];
        for (int i = 0; i < 3; ++i) o[i] = v[i] * c + kxv[i] * s + k[i] * kd * (1 - c);
        for (int i = 0; i < 3; ++i) v[i] = o[i];
    }
}

// --- grammar -------------------------------------------------------------------------------------------------------

struct Cmd {
    enum Kind {
        kNone = 0, kHelp, kStatus, kProbe, kCam, kFly, kHold, kKamikaze, kOff, kSet, kInput, kInputClear, kGun, kFire, kBoom, kAim, kLaunch
    } kind = kNone;
    Target target;
    bool has_target = false;
    // mount options (kCam / kFly / kHold / kSet): which were given
    bool set_fwd = false, set_up = false, set_tilt = false, set_fov = false, set_roll = false, set_stab = false;
    Mount mount;
    // kInput: scripted channels (not given = 0), duration in ms (0 = until `fpv input clear`)
    Channels in;
    int ms = 0;
    bool on = false;  // kGun on / off, kFire on / off (kFire with ms: on for ms), kAim on = a point / off = the camera ray
    float point[3] = {};  // kAim
    std::string tags;     // kLaunch: spawn tag expression
};

// `fpv launch` presets (spawn defs of the Sky Fortress / Mech Land Assault DLCs; FPV-R GAME REQUEST: all four spawn).
inline const char* LaunchTags(const std::string& w) {
    if (w.empty() || w == "grunt") return "v2900_drone_eden_gruntdrone";
    if (w == "elite") return "v2901_drone_eden_elitedrone";
    if (w == "transport") return "v2903_drone_eden_transportdrone";
    if (w == "bh") return "dlc2_drone_grunt_bh";
    return nullptr;
}

// Where `fpv launch` puts the drone: `ahead` m in front of Rico (his facing = -row 2 of his matrix), `up` m above; the spawn heading
// that points the drone's nose the way Rico looks (a spawned vehicle noses HEADING + 180).
inline void LaunchPlace(const float rico[16], float ahead, float up, float pos[3], float* heading) {
    float fx = -rico[8], fz = -rico[10];
    const float l = std::sqrt(fx * fx + fz * fz);
    if (l > 1e-4f) {
        fx /= l, fz /= l;
    } else {
        fx = 0, fz = -1;
    }
    pos[0] = rico[12] + fx * ahead, pos[1] = rico[13] + up, pos[2] = rico[14] + fz * ahead;
    float yaw = std::atan2(fx, -fz) / kDeg;
    *heading = std::fmod(yaw + 180.0f + 360.0f, 360.0f);
}

inline const char* Usage() {
    return "usage: fpv status | fpv probe [TARGET] | fpv cam|fly|hold|kamikaze [TARGET] [fwd=M] [up=M] [tilt=DEG] [fov=DEG] [roll=0|1] "
           "[stab=0|1|-1] | fpv set OPTS | fpv off | fpv input [pitch V] [roll V] [yaw V] [coll V] [ms N] | fpv input clear | "
           "fpv gun on|off | fpv fire [on|off|ms N] | fpv aim X Y Z|off | fpv boom | fpv launch [grunt|elite|transport|bh|TAGS]   (TARGET = npc:N | N (npcs id) | OID; none = newest spawned drone)";
}

inline bool ParseFloat(const std::string& s, float* v) {
    char* end = nullptr;
    *v = std::strtof(s.c_str(), &end);
    return !s.empty() && end && *end == 0 && std::isfinite(*v);
}

// key=value mount options; false + *err on a bad one.
inline bool ParseOption(const std::string& w, Cmd* c, std::string* err) {
    const size_t eq = w.find('=');
    const std::string k = w.substr(0, eq), v = w.substr(eq + 1);
    float f = 0;
    if (!ParseFloat(v, &f)) return *err = "fpv: bad value in '" + w + "'", false;
    if (k == "fwd") {
        c->mount.fwd = Clamp(f, -50.0f, 50.0f), c->set_fwd = true;
    } else if (k == "up") {
        c->mount.up = Clamp(f, -50.0f, 50.0f), c->set_up = true;
    } else if (k == "tilt") {
        c->mount.tilt = Clamp(f, -90.0f, 90.0f), c->set_tilt = true;
    } else if (k == "fov") {
        c->mount.fov = f <= 0 ? 0.0f : Clamp(f, 8.0f, 120.0f), c->set_fov = true;
    } else if (k == "roll") {
        c->mount.roll = f != 0, c->set_roll = true;
    } else if (k == "stab") {
        c->mount.stab = f > 0 ? 1 : (f < 0 ? -1 : 0), c->set_stab = true;
    } else {
        return *err = "fpv: unknown option '" + k + "' (fwd up tilt fov roll stab)", false;
    }
    return true;
}

// Applies the options a command gave onto `m`.
inline void MergeMount(const Cmd& c, Mount* m) {
    if (c.set_fwd) m->fwd = c.mount.fwd;
    if (c.set_up) m->up = c.mount.up;
    if (c.set_tilt) m->tilt = c.mount.tilt;
    if (c.set_fov) m->fov = c.mount.fov;
    if (c.set_roll) m->roll = c.mount.roll;
    if (c.set_stab) m->stab = c.mount.stab;
}

inline bool Parse(const std::vector<std::string>& a, Cmd* c, std::string* err) {
    *c = Cmd{};
    if (a.empty() || a[0] != "fpv") return *err = "not an fpv command", false;
    if (a.size() < 2 || a[1] == "help") {
        c->kind = Cmd::kHelp;
        return true;
    }
    const std::string& v = a[1];
    if (v == "status" || v == "off" || v == "boom") {
        if (a.size() > 2) return *err = Usage(), false;
        c->kind = v == "status" ? Cmd::kStatus : (v == "off" ? Cmd::kOff : Cmd::kBoom);
        return true;
    }
    if (v == "gun") {
        if (a.size() != 3 || (a[2] != "on" && a[2] != "off")) return *err = "usage: fpv gun on|off", false;
        c->kind = Cmd::kGun, c->on = a[2] == "on";
        return true;
    }
    if (v == "launch") {  // spawn a drone in front of Rico and fly it (plain `fpv launch` takes a drone left near him first)
        size_t i = 2;
        const bool fresh = a.size() > i && a[i] == "new";
        if (fresh) ++i;
        if (a.size() > i + 1) return *err = "usage: fpv launch [new] [grunt|elite|transport|bh|TAGS]", false;
        c->kind = Cmd::kLaunch;
        const std::string w = a.size() > i ? a[i] : "";
        c->on = !fresh && w.empty();  // reuse allowed
        const char* t = LaunchTags(w);
        c->tags = t ? t : w;
        if (c->tags.size() > 90 || c->tags.find(' ') != std::string::npos) return *err = "fpv launch: bad tags", false;
        return true;
    }
    if (v == "aim") {  // tests: the gun aims at a world point instead of the camera centre
        c->kind = Cmd::kAim;
        if (a.size() == 3 && a[2] == "off") return true;
        if (a.size() == 5 && ParseFloat(a[2], &c->point[0]) && ParseFloat(a[3], &c->point[1]) && ParseFloat(a[4], &c->point[2]))
            return c->on = true, true;
        return *err = "usage: fpv aim X Y Z | fpv aim off", false;
    }
    if (v == "fire") {  // fire = on until `fire off`; fire ms N = a burst
        c->kind = Cmd::kFire, c->on = true;
        if (a.size() == 2 || (a.size() == 3 && a[2] == "on")) return true;
        if (a.size() == 3 && a[2] == "off") return c->on = false, true;
        float f = 0;
        if (a.size() == 4 && a[2] == "ms" && ParseFloat(a[3], &f) && f > 0 && f <= 60000) return c->ms = static_cast<int>(f), true;
        return *err = "usage: fpv fire [on|off|ms N]  (N 1..60000)", false;
    }
    if (v == "probe") {
        if (a.size() > 3) return *err = Usage(), false;
        c->kind = Cmd::kProbe;
        if (a.size() == 3 && !ParseTarget(a[2], &c->target)) return *err = "fpv probe: bad target '" + a[2] + "'", false;
        c->has_target = a.size() == 3;
        return true;
    }
    if (v == "cam" || v == "fly" || v == "hold" || v == "kamikaze" || v == "set") {
        c->kind = v == "cam" ? Cmd::kCam : v == "fly" ? Cmd::kFly : v == "hold" ? Cmd::kHold : v == "kamikaze" ? Cmd::kKamikaze : Cmd::kSet;
        for (size_t i = 2; i < a.size(); ++i) {
            if (a[i].find('=') != std::string::npos) {
                if (!ParseOption(a[i], c, err)) return false;
            } else if (c->kind != Cmd::kSet && !c->has_target) {
                if (!ParseTarget(a[i], &c->target)) return *err = "fpv " + v + ": bad target '" + a[i] + "'", false;
                c->has_target = true;
            } else {
                return *err = "fpv " + v + ": unexpected '" + a[i] + "'; " + Usage(), false;
            }
        }
        if (c->kind == Cmd::kSet && !(c->set_fwd || c->set_up || c->set_tilt || c->set_fov || c->set_roll || c->set_stab))
            return *err = "fpv set: give at least one of fwd= up= tilt= fov= roll= stab=", false;
        return true;
    }
    if (v == "input") {
        if (a.size() == 3 && a[2] == "clear") {
            c->kind = Cmd::kInputClear;
            return true;
        }
        c->kind = Cmd::kInput;
        if (a.size() < 4 || a.size() % 2) return *err = "fpv input: pairs of CHANNEL VALUE (pitch roll yaw coll ms) or 'clear'", false;
        for (size_t i = 2; i + 1 < a.size(); i += 2) {
            float f = 0;
            if (!ParseFloat(a[i + 1], &f)) return *err = "fpv input: bad number '" + a[i + 1] + "'", false;
            const std::string& k = a[i];
            if (k == "ms") {
                if (f < 0 || f > 600000) return *err = "fpv input: ms 0..600000", false;
                c->ms = static_cast<int>(f);
                continue;
            }
            if (f < -1 || f > 1) return *err = "fpv input: " + k + " must be -1..1", false;
            if (k == "pitch") {
                c->in.pitch = f;
            } else if (k == "roll") {
                c->in.roll = f;
            } else if (k == "yaw") {
                c->in.yaw = f;
            } else if (k == "coll" || k == "collective") {
                c->in.collective = f;
            } else {
                return *err = "fpv input: unknown channel '" + k + "' (pitch roll yaw coll ms)", false;
            }
        }
        return true;
    }
    return *err = "fpv: unknown subcommand '" + v + "'; " + Usage(), false;
}

}  // namespace jc3mod::fpv_math
