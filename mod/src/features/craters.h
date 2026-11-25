#pragma once

#include <string>

namespace jc3mod::features::craters {

// CR (docs/research/CR_craters.md): every CForcePulse::Explode call site is redirected; with `[craters] enabled=1` (read per explosion,
// default off) an explosion on loaded LOD 9 ground leaves a temporary crater (live_terrain::QueueCrater). Status: explosions seen / queued.
void Install();
std::string Status();

}  // namespace jc3mod::features::craters
