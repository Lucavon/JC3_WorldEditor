#pragma once

#include <string>

namespace jc3mod::features::harness {

// Remote control for tools/game.py ([harness] in jc3mod.ini): a local named pipe that takes one text command per
// line (teleport, reloads, probe, spawn, screenshot, status, quit) and answers with one JSON line. See docs/harness.md.
void Install();

// Called by coords' engine-present hook (render thread) with the engine's Graphics::HDevice_t*, every frame.
void OnEnginePresent(void* device);

// The last commands received (oldest first, at most kHistory, each cut to kHistoryChars - 1 characters), for coords'
// overlay. Returns the count; 0 while the history display is off (`history off`). Any thread.
constexpr int kHistory = 10, kHistoryChars = 56;
int RecentCommands(char out[kHistory][kHistoryChars]);

// Swap-chain Presents seen so far (render thread counter, 0 until the hook is in). R4b: world_reload waits for it to stall
// (render thread idle while the game thread is parked) before it rebuilds the vegetation system. Any thread.
unsigned long long FrameCount();

// The pipe's command handler for other channels (editor_link): one command line -> one JSON line, same vocabulary and
// replies as the pipe. Works while [harness] enabled=0 (the caller has its own switch); quiet = not added to the overlay
// history. Any thread except the game threads (`shot` waits for a frame).
std::string Dispatch(const std::string& line, bool quiet);

}  // namespace jc3mod::features::harness
