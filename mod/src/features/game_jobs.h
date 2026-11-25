#pragma once

#include <functional>
#include <string>

namespace jc3mod::features::game_jobs {

// Game-thread job queue with completion (docs/research/L1_live_link.md §1 "Game-thread work queue", §5c). Commands that
// touch game state are queued by a channel thread (pipe, editor_link session) and run by a hook on the right game thread
// point; the channel thread waits for the result and sends it as the command's reply.
//
// Game-independent (the tests drive Drain from a stand-in game thread); the hooks that call Drain live in teleport.cpp
// (kPostSim), location_reload.cpp (kLocationUnload), world_reload.cpp (kLocationLoad) and hot_reload.cpp (kPatchSystem).
enum Point {
    kPostSim = 0,         // CGameWorld::UpdatePostSim, after the physics step: anything touching Havok bodies / ray casts
    kLocationUnload = 1,  // location update, right before CheckLocationsToUnload: flagging locations for reload
    kLocationLoad = 2,    // location update, right before CheckLocationsToLoad: location index / loaders (world_reload)
    kPatchSystem = 3,     // CLandscapeManager::UpdatePatchSystem, right before PatchSystemUpdate (patch maps, stream blocks, the
                          // flag-for-delete list). The previous patch job may still run: a job waits for [SPatchSystem + patch_system::kPsJobDone] != 0
                          // (the engine's own spin, done right after this point anyway) before it touches patch data.
    kPointCount = 4,
};

// A job returns its whole reply as one JSON object line ("{...}"). It runs on the game thread inside an SEH + C++
// exception guard: a crash or throw becomes {"ok":false,"error":...} and the game goes on.
using Job = std::function<std::string()>;

// Queues `job` at `point` and blocks the calling thread until it ran or `timeout_ms` passed. On timeout a job that has not
// started is cancelled (it will never run late) and the reply is an error naming `what`; one that already started is
// waited for. Any thread except the game threads.
std::string Run(Point point, const char* what, Job job, unsigned timeout_ms = 2000);

// Runs and completes the jobs queued for `point`. Called by the hooks on the game thread; cheap when the queue is empty.
void Drain(Point point);

// A function every Drain of `point` calls first (game thread, every frame the hook runs), for per-frame work nobody queues (live
// terrain collision persistence, LT-3). One per point; nullptr removes it. SEH-guarded: a fault is logged and the tick removed.
void SetTick(Point point, void (*tick)());
// One more per-frame function at `point` (up to 4 per point; same guard; the same function twice is one). False when full.
bool AddTick(Point point, void (*tick)());

// Counters for status/tests.
struct Stats {
    unsigned long long queued = 0, ran = 0, timed_out = 0, failed = 0;
};
Stats GetStats();

// JSON string literal for `s` (quotes + escapes).
std::string Quote(const std::string& s);

}  // namespace jc3mod::features::game_jobs
