#pragma once

namespace jc3mod::features::fast_start {

// [fast_start] in jc3mod.ini: skip the intro video and title screen (the game's own developer "quick start"
// path), the startup logo screens, and log in offline. Read once at startup. See docs/startup.md.
void Install();

}  // namespace jc3mod::features::fast_start
