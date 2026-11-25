#pragma once
#include <string>

namespace jc3mod::features::toggles {

// Harness switches for test runs (no ini section; nothing changes until a harness command). See docs/harness.md
// "Toggles": run in the background, game sound, fog, haze, foliage, weather, player invisibility and invulnerability.
void Install();

// Every one of these only records the wish; hooks and OnGameUpdate apply it.
void SetBackground(bool on);  // keep simulating and rendering when the window loses focus
void SetSound(bool on);       // mutes/unmutes the game's Windows audio sessions
void SetFog(bool on);         // off: distance and height fog zeroed in CRenderEngine::SetFogParams
void SetHaze(bool on);        // off: no atmospheric scattering pass (distance haze gone, sky black)
void SetFoliage(bool on);     // off: CRenderBlockFoliage / CRenderBlockBark draw nothing
enum Weather { kWeatherGame = 0, kWeatherClear, kWeatherRain, kWeatherSnow };
void SetWeather(Weather w);   // game = the weather system's own again
void SetInvisible(bool on);   // player model hidden (CCharacter Visible bit)
void SetInvulnerable(bool on);  // also: no heat, hostile AI stops targeting the player
void RequestHeat(int level);    // test helper: CHeatManager::SetHeat_ThreadSafe(level, player) on the next update
Weather CurrentWeather();  // what was last requested
bool Invisible();      // what was last requested
bool Invulnerable();

// JSON object with the current switches and what they last saw, for the harness `status` reply.
std::string Report();

// Game thread, once per CGameStateRun update (called from world_time's CWorldTime::Update hook).
void OnGameUpdate();

}  // namespace jc3mod::features::toggles
