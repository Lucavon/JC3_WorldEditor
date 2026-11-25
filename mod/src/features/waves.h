#pragma once

namespace jc3mod::features::waves {

// Ocean wave shape ([waves] in jc3mod.ini). Redirects JustCause3.exe's WaveWorks imports so every
// simulation create/update goes through the parameter transform. Must run before the game creates
// its WaveWorks simulation (i.e. from DllMain).
void Install();

}  // namespace jc3mod::features::waves
