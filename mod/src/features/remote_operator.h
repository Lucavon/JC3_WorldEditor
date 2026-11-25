#pragma once

#include <cstdint>
#include <string>

namespace jc3mod::features::remote_operator {

// Remote operator (docs/research/FPV_drones.md §9): a character (the operator, e.g. the parked Rico) acts through an avatar vehicle
// (the flown drone). Credit keeps naming the operator (the weapons' user, the game's own player paths); the places that ask "which
// vehicle does this character sit in" on the weapon fire path (§8.5 R1-R5) answer the avatar, and the places where AI learns who
// attacked it (§9.2) name the avatar's AI entity. The avatar takes the operator's side the way CVehicle::OnEnter_DriverSeat does
// (faction through its vt+0x3a0, driver weak_ptr +0xb08), so the game's own AI target selection treats it as an enemy.
// Generic on purpose: a multiplayer layer could map a remote player's puppet the same way.

// Startup (feature table time: the call redirects need trampolines within 2 GB of the exe). Called by fpv::Install.
void Install();
// True when every redirect is in place; without them an operator must not be set (the fire path faults, §8.1).
bool Installed();

// Game thread. From now on `op` (full CCharacter) acts through `avatar` (full CVehicle). Takes a weak reference on the avatar (the
// redirects, partly on AI worker threads, answer only while it lives) and sets the avatar's faction and driver to the operator's.
// False + *why when not installed or a pointer is not readable.
bool Set(uint8_t* op, uint8_t* avatar, std::string* why);
// Game thread. Ends it: the avatar's own faction and driver back (when it still lives), the weak reference released.
void Clear();
bool Active();

// `,"operator":{...}` for fpv status: set, avatar handle, factions, redirect hit counters.
std::string StatusJson();

}  // namespace jc3mod::features::remote_operator
