#pragma once

#include <string>
#include <vector>

namespace jc3mod::features::level_design {

// Level design mode (LD-a; docs/work-plans/level-design-mode.md, recipes docs/research/LD_level_design.md): one switch that turns
// the world quiet for map editing and gives the user a fly camera. Commands (pipe and editor_link, one grammar): `ld on [CAP=0|1
// ...]`, `ld off`, `ld set CAP 0|1`, `ld status`, `flycam speed M_S`, `cam goto X Y Z [YAW PITCH]`, `marker X Y Z [R]` /
// `marker off`. Gate [level_design] enabled for `ld on` (on unless 0, config::Gate). Install() only registers the fly camera provider; every effect is
// applied from hooks that already exist (see the On* functions).
void Install();

// Handles one of our commands (a = the command's words; a[0] is `ld`, `flycam`, `marker` or `cam` with a[1] == "goto"). Any channel
// thread. Returns one JSON line. Other commands: not ours (see Handles).
bool Handles(const std::vector<std::string>& a);
std::string Handle(const std::vector<std::string>& a);

// `"ld":{...}` object for status and the pose watch: {"on","caps":{hud,spawns,trains,time,weather,flycam},"flycam":{"speed",...}}.
std::string Report();

// True while the HUD is hidden by level design (fkeys' HUD option hook ORs this in).
bool HudHidden();

// Game thread hooks (each called from a hook that already exists):
void OnPreSim();                      // CWorldTime::Update call (world_time.cpp): events, time, weather, fly state machine
void OnSpawnUpdate(void* spawn_system);  // CSpawnSystem::StartUpdate call (npc_spawn.cpp): pool m_Active bytes + Despawn
void OnPostSim();                     // CGameWorld::UpdateTeleport call (teleport.cpp): Rico layer / follow / landing

// Teleports while the fly camera runs (LD-fix, 2026-10-23). A fast travel / TeleportPlayer while Rico is paused and pulled back to
// the camera every frame never finishes (black screen), so every teleport is turned into a fly-camera jump instead. Game thread
// (teleport.cpp's Issue and its CMissionManager::Update fast-travel hooks). True = handled: flying = the camera jumps to (x, y + lift,
// z) and Rico follows; landing = the landing moves to (x, z). False = not ours (idle, or leaving a vehicle: the game teleports).
bool RedirectTeleport(float x, float y, float z, float lift, const char* who);
// Any thread: true while the fly camera is flying or landing (harness `tp` replies say so).
bool FlycamBusy();
// Any thread: level design mode is on.
bool IsOn();

// Render thread (coords' present hook): the marker to draw, false when none.
bool Marker(float pos[3], float* radius);

// The owning link session went away (editor_link): same as `ld off` plus the marker removed.
void OwnerLost();

}  // namespace jc3mod::features::level_design
