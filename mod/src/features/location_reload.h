#pragma once
#include <string>

namespace jc3mod::features::location_reload {

// Location hot reload ([location_reload] in jc3mod.ini): a hotkey unloads the matching loaded locations
// (.blo object sets: roads, AO volumes, props) so the location streamer loads them again from disk
// (dropzone included), using the same flags as the engine's own reload event. See docs/hot-reload.md.
void Install();

// Harness requests (any thread), run on the next location update even with [location_reload] disabled.
void RequestReload();
void RequestProbe();

// L1b (docs/research/L1_live_link.md §5c), channel threads: `reload locations <filters>` for this one call, run in the
// location update right before CheckLocationsToUnload (game_jobs). `filter` = "dropzone" | "*" | comma-separated path
// substrings, as [location_reload] filter. Returns the JSON reply {"ok","filter","loaded","flagged":[titles],"skipped":[...]}
// once the flags are set (the streamer then loads them again: poll ReloadStatus).
std::string ReloadLocations(const std::string& filter, unsigned timeout_ms = 3000);
// {"ok":true,"pending":N,"locations":[{"title","state":"pending|back|timeout","ms"}]} for the recent reloads (any call path).
std::string ReloadStatus();

}  // namespace jc3mod::features::location_reload
