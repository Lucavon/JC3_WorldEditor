#pragma once
// Read-only FPV drone state shared between the drone control (fpv-core: FPV-1..5) and the FPV HUD (fpv_hud: FPV-6;
// docs/research/FPV_drones.md §5). Plain data only: the control side fills a State once per frame, the HUD only reads it.
// The HUD pulls it through a provider callback (fpv_hud::SetProvider), so this header has no link-time dependency.
//
// Angles are degrees of the view the player sees (the FPV camera, i.e. drone attitude + gimbal), world axes as everywhere else in
// the mod: X east, Y up, Z south; yaw 0 = north (-Z), 90 = east (+X); pitch + = looking up; roll + = right wing down (the
// horizon turns counter-clockwise on screen). Metres and seconds; speeds in m/s.
#include <cstdint>

namespace jc3mod::features::fpv {

enum class FlyMode : int { Fly = 0, Hold, Kamikaze };
enum class WeaponState : int { None = 0, Safe, Ready, Firing };

struct State {
    bool active = false;          // true while the player looks through the drone (HUD draws only then)
    float pos[3] = {0, 0, 0};     // drone world position
    float yaw_deg = 0, pitch_deg = 0, roll_deg = 0;
    float fov_deg = 100.0f;       // vertical field of view of the FPV camera (pitch ladder / flight path scale)
    float vel[3] = {0, 0, 0};     // world velocity
    float alt_agl = -1.0f;        // height above the ground below; < 0 = unknown (HUD shows height above sea level instead)
    float aim_range = -1.0f;      // metres to the aim point (weapon aim ray); < 0 = no hit
    float home_dist = -1.0f;      // metres to the operator (Rico); < 0 = unknown
    FlyMode mode = FlyMode::Fly;
    WeaponState weapon = WeaponState::Ready;
    float health = 1.0f;          // 0..1
    float signal = 1.0f;          // 0..1 link quality (0 = lost)
    float battery = 1.0f;         // 0..1
    float rec_s = 0.0f;           // seconds since the flight started (REC timer)
};

}  // namespace jc3mod::features::fpv
