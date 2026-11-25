#pragma once

#include "features/camera_math.h"

namespace jc3mod::features::camera {

// Camera override for the harness (no ini section; nothing changes until a harness command sets a mode). See
// docs/harness.md "Camera".
void Install();

// Fixed camera at (x, y, z) looking along yaw (degrees, 0 = north = -Z, 90 = east) and pitch (degrees, + = up).
// fov_deg <= 0 keeps the game's field of view.
void SetFixed(float x, float y, float z, float yaw, float pitch, float fov_deg);
// Camera that follows the player: looks along yaw/pitch at a point `height` m above the player's origin, from
// `distance` m away.
void SetOrbit(float yaw, float pitch, float distance, float height, float fov_deg);
void Off();

// L1b, smoothed per frame and quiet (one log line when the mode starts, none per call; for a 30 Hz editor stream).
// Target: look at the focus point (x, y, z) from `dist` m away along yaw/pitch (degrees). Lookat: camera at (x, y, z),
// aimed at (tx, ty, tz). tau = smoothing time constant in seconds (0 = jump); a target over 2 km away is jumped to.
// Any NaN argument = keep the previous target's value (first call: dist 40, pitch -25, yaw of the game camera, FOV of the
// game, tau 0.12). FOV is clamped to 8..120 degrees.
void SetTarget(float x, float y, float z, float dist, float yaw, float pitch, float fov_deg, float tau);
void SetLookAt(float x, float y, float z, float tx, float ty, float tz, float fov_deg, float tau);

// LD-a: instant move for `cam goto` outside level design's fly camera: a fixed camera at (x, y, z), quiet (one log line when
// the mode starts, none per call). A NaN yaw / pitch keeps the previous fixed pose's (first call: the game camera's); FOV stays the
// game's.
void GotoFixed(float x, float y, float z, float yaw, float pitch);

// LD-a: the fly camera of level design. While no `cam` override is set and `fn` returns true, its pose (position, yaw, pitch; fov
// <= 0 keeps the game's) is written as T0 = T1, no smoothing, once per rendered frame from the UpdateRender hook. nullptr removes it.
// fn is called on EVERY rendered frame: with out = nullptr while it may not supply the camera (a `cam` override or the matrix provider
// has it); it returns false then and drops that frame's input (queued key edges), so nothing pressed meanwhile acts later.
using FlyProvider = bool (*)(float dt, camera_math::Pose* out);
void SetFlyProvider(FlyProvider fn);

// FPV-2: a full camera matrix (row major: right, up, Z, translation; the camera looks along -Z; roll allowed), written as T0 = T1
// once per rendered frame while no `cam` override is set and `fn` returns true; checked before the fly provider (fpv.cpp refuses to
// start while level design's fly camera runs). *fov_deg <= 0 keeps the game's FOV. nullptr removes it. Current() reports mode 6.
using MatrixProvider = bool (*)(float dt, float m[16], float* fov_deg);
void SetMatrixProvider(MatrixProvider fn);

// Active camera as the game last rendered it (any thread, SEH-guarded): position, yaw, pitch, vertical FOV in
// degrees, and the override mode (0 off, 1 fixed, 2 orbit, 3 target, 4 lookat, 5 = level design's fly camera, 6 = FPV drone).
bool Current(float pos[3], float* yaw, float* pitch, float* fov_deg, int* mode);

// D1 `pick`: what the active camera rendered last frame (any thread, SEH-guarded): CCamera m_TransformF (+0x54, the T0->T1
// lerp UpdateRender draws with), m_FOV (+0x588, radians, the lerped FOV the projection uses), m_AspectRatio (+0x5a4),
// m_FactorR / m_FactorU (+0x59c / +0x5a0, reported for checking) and m_Width / m_Height (+0x5a8 / +0x5ac).
struct RenderView {
    float xf[16];
    float fov_rad, aspect, factor_r, factor_u;
    int width, height;
};
bool LastRenderView(RenderView* out);

}  // namespace jc3mod::features::camera
