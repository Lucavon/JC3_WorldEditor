// Feature "camera": harness-controlled camera override (docs/harness.md "Camera").
//
// Frame order (jc3vr's camera notes, checked against our exe): CGameCameraManager::UpdateRender (0x1407f4560) runs
// the camera tree, PushRenderContext copies the next render context into the active camera's m_TransformT0/T1, then
// calls NGraphicsEngine::CCameraManager::UpdateRender (0x1400d4000), which runs CCamera::UpdateRender on every camera:
// lerp T0 -> T1 by dtf into m_TransformF and derive m_View from it. We redirect that one call (0x1407f45e4) and, while
// an override is set, write T0 = T1 = our transform (and the FOV pair) right before it, so the game renders from our
// camera and the next frame's PushRenderContext starts from the game's own state again when the override ends.
//
// Layouts (May PDB, same size 0x5b0 as jc3vr's retail bindings): CCamera m_TransformT0 +0x94, m_TransformT1 +0xd4,
// m_FOVT0 +0x580, m_FOVT1 +0x584 (radians); CCameraManager m_ActiveCamera +0x5c0; manager pointer 0x142ed0e20.
// Camera matrices are row-major (right, up, Z, translation) and the camera looks along -Z (row 2 negated), the
// same convention as character matrices.
//
// L1b: `target` (look at a point from a distance along yaw/pitch) and `lookat` (camera position + aim point) modes are
// smoothed per frame (exponential, time constant tau, from the hook's own dt) and quiet: a stream of them at 30 Hz logs one
// line per mode change, not one per call. The maths is in camera_math.h (tested offline, mod/tests/l1b_test.cpp).
#include "features/camera.h"

#include <Windows.h>

#include <atomic>
#include <cmath>
#include <cstring>

#include "code_patch.h"
#include "features/camera_math.h"
#include "features/coords.h"
#include "log.h"

namespace jc3mod::features::camera {
namespace {

constexpr uintptr_t kCallCameraManagerUpdateRender = 0x1407f45e4;  // in CGameCameraManager::UpdateRender
constexpr uintptr_t kCameraManagerUpdateRender = 0x1400d4000;      // void (CCameraManager*, float dt, float dtf)
constexpr uintptr_t kCameraManagerPtr = 0x142ed0e20;               // NGraphicsEngine::CCameraManager*
constexpr size_t kManagerActiveCamera = 0x5c0;
constexpr size_t kCameraTransformT0 = 0x94, kCameraTransformT1 = 0xd4;
constexpr size_t kCameraFovT0 = 0x580, kCameraFovT1 = 0x584;
// D1: written by CCamera::UpdateRender (0x1400c3020: m_TransformF = lerp(T0, T1), m_FOV = lerp(FOVT0, FOVT1)); jc3vr's
// retail Camera binding (size 0x5b0) has the same offsets.
constexpr size_t kCameraTransformF = 0x54, kCameraFov = 0x588, kCameraFactorR = 0x59c, kCameraFactorU = 0x5a0;
constexpr size_t kCameraAspect = 0x5a4, kCameraWidth = 0x5a8, kCameraHeight = 0x5ac;
constexpr float kDeg = camera_math::kDeg;
constexpr float kDefaultTau = 0.12f;
constexpr float kMinFov = 8.0f, kMaxFov = 120.0f;  // FOV below 8 deg: far terrain isn't drawn (harness.md)
constexpr float kSnapDistance = 2000.0f;           // a target further away is jumped to, not flown to

using PFN_UpdateRender = void (*)(void*, float, float);

PFN_UpdateRender g_orig = nullptr;

struct Override {
    int mode = 0;       // 0 off, 1 fixed, 2 orbit, 3 target, 4 lookat
    float pos[3] = {};  // fixed: the camera; target: the focus point; lookat: the camera
    float aim[3] = {};  // lookat: the point looked at
    float yaw = 0, pitch = 0, distance = 0, height = 0, fov = 0;  // degrees
    float tau = 0;      // target/lookat smoothing time constant in seconds (0 = jump)
};
Override g_ov;
SRWLOCK g_lock = SRWLOCK_INIT;

FlyProvider g_fly = nullptr;
std::atomic<bool> g_flyActive{false};  // the fly provider supplied last frame's camera
MatrixProvider g_matrix = nullptr;
std::atomic<bool> g_matrixActive{false};  // FPV-2: the matrix provider supplied last frame's camera

// Hook thread only: the pose written last frame (the smoothing state); invalid while no override runs.
camera_math::Pose g_cur;
bool g_curValid = false;

uint8_t* ActiveCamera() {
    auto mgr = *reinterpret_cast<uint8_t**>(ExeAddress(kCameraManagerPtr));
    return mgr ? *reinterpret_cast<uint8_t**>(mgr + kManagerActiveCamera) : nullptr;
}

bool ReadGamePose(camera_math::Pose* p) {
    __try {
        const uint8_t* cam = ActiveCamera();
        if (!cam) return false;
        camera_math::PoseFromMatrix(reinterpret_cast<const float*>(cam + kCameraTransformT1), p);
        p->fov = *reinterpret_cast<const float*>(cam + kCameraFovT1) / kDeg;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return std::isfinite(p->pos[0]) && std::isfinite(p->yaw);
}

bool WritePose(const camera_math::Pose& p, bool write_fov) {
    float m[16];
    camera_math::LookMatrix(p.pos, p.yaw, p.pitch, m);
    __try {
        uint8_t* cam = ActiveCamera();
        if (!cam) return false;
        memcpy(cam + kCameraTransformT0, m, sizeof m);
        memcpy(cam + kCameraTransformT1, m, sizeof m);
        if (write_fov) {
            *reinterpret_cast<float*>(cam + kCameraFovT0) = p.fov * kDeg;
            *reinterpret_cast<float*>(cam + kCameraFovT1) = p.fov * kDeg;
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

bool WriteMatrix(const float m[16], float fov_deg) {
    __try {
        uint8_t* cam = ActiveCamera();
        if (!cam) return false;
        memcpy(cam + kCameraTransformT0, m, 16 * sizeof(float));
        memcpy(cam + kCameraTransformT1, m, 16 * sizeof(float));
        if (fov_deg > 0) {
            *reinterpret_cast<float*>(cam + kCameraFovT0) = fov_deg * kDeg;
            *reinterpret_cast<float*>(cam + kCameraFovT1) = fov_deg * kDeg;
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

bool Apply(const Override& o, float dt) {
    camera_math::Pose want;
    if (o.mode == 1 || o.mode == 2) {
        memcpy(want.pos, o.pos, sizeof want.pos);
        if (o.mode == 2) {
            float player[3];
            if (!coords::PlayerPosition(player)) return false;
            float f[3];
            camera_math::Forward(o.yaw, o.pitch, f);
            for (int i = 0; i < 3; ++i) want.pos[i] = player[i] + (i == 1 ? o.height : 0.0f) - f[i] * o.distance;
        }
        want.yaw = o.yaw, want.pitch = o.pitch, want.fov = o.fov;
        g_cur = want;  // not smoothed; remembered so a later target/lookat glides on from here
        g_curValid = WritePose(want, o.fov > 0);
        return g_curValid;
    }
    want = o.mode == 3 ? camera_math::TargetPose(o.pos, o.distance, o.yaw, o.pitch, o.fov)
                       : camera_math::LookAtPose(o.pos, o.aim, o.fov);
    if (want.fov > 0) want.fov = camera_math::Clamp(want.fov, kMinFov, kMaxFov);
    if (!g_curValid) {
        if (!ReadGamePose(&g_cur)) return false;  // start from what the game shows
        g_curValid = true;
    }
    camera_math::Smooth(&g_cur, want, camera_math::Clamp(dt, 0.0f, 0.25f), o.tau, kSnapDistance);
    return WritePose(g_cur, want.fov > 0);
}

void UpdateRenderHook(void* manager, float dt, float dtf) {
    AcquireSRWLockShared(&g_lock);
    const Override o = g_ov;
    ReleaseSRWLockShared(&g_lock);
    bool fly_may = false;  // the fly provider may supply this frame's camera
    if (o.mode) {
        static bool logged = false;
        if (!Apply(o, dt) && !logged) {
            logged = true;
            LOG("camera: override could not be applied (no active camera or player)");
        }
    } else {
        g_curValid = false;
        float mm[16];
        float mfov = 0;
        MatrixProvider mp = g_matrix;
        g_matrixActive = mp && mp(dt, mm, &mfov) && WriteMatrix(mm, mfov);
        fly_may = !g_matrixActive;
    }
    // Called on every rendered frame, with nullptr while it may not supply the camera (a `cam` override or the matrix provider has
    // it): its input is per frame, and a frame it skips drops that input (rl-review2 #6: no key pressed meanwhile acts on its first
    // frame back).
    camera_math::Pose fp;
    FlyProvider fly = g_fly;
    g_flyActive = fly && fly(dt, fly_may ? &fp : nullptr) && WritePose(fp, fp.fov > 0);
    g_orig(manager, dt, dtf);
}

// Returns the previous mode.
int Set(const Override& o) {
    AcquireSRWLockExclusive(&g_lock);
    const int prev = g_ov.mode;
    g_ov = o;
    ReleaseSRWLockExclusive(&g_lock);
    return prev;
}

Override Get() {
    AcquireSRWLockShared(&g_lock);
    const Override o = g_ov;
    ReleaseSRWLockShared(&g_lock);
    return o;
}

}  // namespace

void SetFixed(float x, float y, float z, float yaw, float pitch, float fov_deg) {
    Override o;
    o.mode = 1;
    o.pos[0] = x, o.pos[1] = y, o.pos[2] = z;
    o.yaw = yaw, o.pitch = pitch, o.fov = fov_deg;
    Set(o);
    LOG("camera: fixed at %.1f %.1f %.1f yaw %.0f pitch %.0f fov %.0f", x, y, z, yaw, pitch, fov_deg);
}

void SetOrbit(float yaw, float pitch, float distance, float height, float fov_deg) {
    Override o;
    o.mode = 2;
    o.yaw = yaw, o.pitch = pitch, o.distance = distance, o.height = height, o.fov = fov_deg;
    Set(o);
    LOG("camera: orbit yaw %.0f pitch %.0f distance %.1f height %.1f fov %.0f", yaw, pitch, distance, height, fov_deg);
}

void Off() {
    Set(Override{});
    LOG("camera: override off");
}

void SetTarget(float x, float y, float z, float dist, float yaw, float pitch, float fov_deg, float tau) {
    const Override prev = Get();
    const bool again = prev.mode == 3;  // omitted values keep what the last target had
    Override o;
    o.mode = 3;
    o.pos[0] = x, o.pos[1] = y, o.pos[2] = z;
    o.distance = !std::isnan(dist) ? dist : (again ? prev.distance : 40.0f);
    o.pitch = !std::isnan(pitch) ? pitch : (again ? prev.pitch : -25.0f);
    o.fov = !std::isnan(fov_deg) ? fov_deg : (again ? prev.fov : 0.0f);
    o.tau = !std::isnan(tau) ? tau : (again ? prev.tau : kDefaultTau);
    if (!std::isnan(yaw)) {
        o.yaw = yaw;
    } else if (again) {
        o.yaw = prev.yaw;
    } else {
        camera_math::Pose p;
        o.yaw = ReadGamePose(&p) ? p.yaw : 0.0f;
    }
    if (o.distance < 0) o.distance = 0;
    o.pitch = camera_math::Clamp(o.pitch, -89.0f, 89.0f);
    if (Set(o) != 3) LOG("camera: target mode on (streamed calls aren't logged), first focus %.1f %.1f %.1f", x, y, z);
}

void SetLookAt(float x, float y, float z, float tx, float ty, float tz, float fov_deg, float tau) {
    const Override prev = Get();
    const bool again = prev.mode == 4;
    Override o;
    o.mode = 4;
    o.pos[0] = x, o.pos[1] = y, o.pos[2] = z;
    o.aim[0] = tx, o.aim[1] = ty, o.aim[2] = tz;
    o.fov = !std::isnan(fov_deg) ? fov_deg : (again ? prev.fov : 0.0f);
    o.tau = !std::isnan(tau) ? tau : (again ? prev.tau : kDefaultTau);
    if (Set(o) != 4) LOG("camera: lookat mode on (streamed calls aren't logged), first from %.1f %.1f %.1f", x, y, z);
}

void GotoFixed(float x, float y, float z, float yaw, float pitch) {
    const Override prev = Get();
    Override o;
    o.mode = 1;
    o.pos[0] = x, o.pos[1] = y, o.pos[2] = z;
    camera_math::Pose p;
    const bool have = prev.mode == 1 || ReadGamePose(&p);
    o.yaw = !std::isnan(yaw) ? yaw : (prev.mode == 1 ? prev.yaw : (have ? p.yaw : 0.0f));
    o.pitch = camera_math::Clamp(!std::isnan(pitch) ? pitch : (prev.mode == 1 ? prev.pitch : (have ? p.pitch : 0.0f)), -89.0f, 89.0f);
    o.fov = 0;
    if (Set(o) != 1) LOG("camera: goto (fixed, quiet) first at %.1f %.1f %.1f yaw %.0f pitch %.0f", x, y, z, o.yaw, o.pitch);
}

void SetFlyProvider(FlyProvider fn) { g_fly = fn; }
void SetMatrixProvider(MatrixProvider fn) { g_matrix = fn; }

bool Current(float pos[3], float* yaw, float* pitch, float* fov_deg, int* mode) {
    *mode = Get().mode;
    if (!*mode && g_flyActive) *mode = 5;
    if (!*mode && g_matrixActive) *mode = 6;
    camera_math::Pose p;
    if (!ReadGamePose(&p)) return false;
    memcpy(pos, p.pos, sizeof p.pos);
    *yaw = p.yaw, *pitch = p.pitch, *fov_deg = p.fov;
    return true;
}

bool LastRenderView(RenderView* out) {
    __try {
        const uint8_t* cam = ActiveCamera();
        if (!cam) return false;
        memcpy(out->xf, cam + kCameraTransformF, sizeof out->xf);
        out->fov_rad = *reinterpret_cast<const float*>(cam + kCameraFov);
        out->factor_r = *reinterpret_cast<const float*>(cam + kCameraFactorR);
        out->factor_u = *reinterpret_cast<const float*>(cam + kCameraFactorU);
        out->aspect = *reinterpret_cast<const float*>(cam + kCameraAspect);
        out->width = *reinterpret_cast<const int*>(cam + kCameraWidth);
        out->height = *reinterpret_cast<const int*>(cam + kCameraHeight);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return std::isfinite(out->xf[12]) && std::isfinite(out->fov_rad);
}

void Install() {
    if (!RedirectCall(kCallCameraManagerUpdateRender, kCameraManagerUpdateRender, reinterpret_cast<void*>(&UpdateRenderHook),
                      reinterpret_cast<void**>(&g_orig))) {
        LOG("camera: not installed");
        return;
    }
    LOG("camera: installed");
}

}  // namespace jc3mod::features::camera
