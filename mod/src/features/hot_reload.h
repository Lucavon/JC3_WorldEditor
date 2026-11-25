#pragma once

namespace jc3mod::features::hot_reload {

// Terrain hot reload ([hot_reload] in jc3mod.ini): a hotkey makes every loaded terrain stream patch
// reload from disk (dropzone included), using the engine's own reload path. See docs/hot-reload.md.
void Install();

// Harness requests (any thread), run on the next PatchSystemUpdate even with [hot_reload] disabled.
void RequestReload();
void RequestDump();

}  // namespace jc3mod::features::hot_reload
