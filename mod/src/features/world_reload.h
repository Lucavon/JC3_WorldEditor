#pragma once
#include <string>

namespace jc3mod::features::world_reload {

// R4 research feature ([world_reload] in jc3mod.ini, enabled=0 by default): re-runs loaders of data the game reads once at
// startup (location index, road graph, horizon maps, global heightfield, vegetation, terrain materials), driven by a
// command file `workspace\build\r4_reload\cmd.txt` (one command per line, consumed on read). Results go to jc3mod.log
// (`world_reload:` lines). docs/research/R4.md.
void Install();

// L1b (docs/research/L1_live_link.md §5c): `world <cmd>` over the link. Runs one command of the list above (e.g.
// "locreset", "horizon", "ghf -10116 1892", "roads", "vegx 1", "locenable island_props 0") on the game thread at the
// location-load point (game_jobs) and returns {"ok","cmd","log":[the command's world_reload log lines]}. Works with
// [world_reload] enabled=0 (the link has its own switch); the hook must be installed. Any channel thread.
// O6d: "lights" re-reads the distant light dot list and "lights status" reports it; both need [world_reload] lights=1
// (default 0), else ok:false with the reason in "error" (as for any known command that could not do its work).
std::string Exec(const std::string& line);

// True when a road graph load keeps the instances it replaces alive: CreateResource's three release sites are redirected and
// [world_reload] roads_keep_old=1 (what `world roads status` answers); else false + *why. RL-7b's `rl graph` (live_roads) asks it
// before it calls CreateResource itself. Any thread.
bool RoadGraphKeepsOld(std::string* why);

// The two terrain shadow maps (0..31) the game holds, -1 = none / being loaded. Any thread.
void HorizonSlices(int out[2]);

}  // namespace jc3mod::features::world_reload
