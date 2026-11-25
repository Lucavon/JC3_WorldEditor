// `navreload` (LT-6R; crash N1 2026-11-07, build/reports/rl-n1-navcrash.md): reload loaded navmesh tiles from their files in the
// running game. Pure steps over the CNavMeshStreamer (final PDB layout, world_size_nav.h), shared with tests/nav_test.cpp.
//
// The tile's old instance must be out of the world before its file is read again: a second instance of the same tile gets the same
// streaming section (same uid), initSection resets that section's cutter table, and the old instance's later unload uncuts the
// new instance's data (hkaiNavMeshUtils::removeOwnedFaces faults: crashes 2026-10-28 and N1). The selection pass
// (CNavMeshStreamer::UpdateTileSelection, or world_size_nav::Select on a bigger grid) unloads at most ONE slot per call, the first
// one in slot order whose tile is outside the 3 x 3 window, and then BeginQueueLoad requests the highest missing window tile. So the
// old way (retag the slot's tile index so the pass unloads it, plus m_ForceTileUpdate) only worked while the retagged slot was the
// first out-of-window slot. A forced pass re-centres the window on the camera's tile with no hysteresis (the engine waits for 16 m
// past the old centre tile otherwise): with the camera near a tile border, other slots leave the window, come first in slot order,
// and the retagged tile's file is read in before its old slot is unloaded (N1: camera 1.4 m from the 9 / 10 line, centre 10_41 ->
// 9_41, three 11_x tiles out, 10_40 loaded twice).
//
// Now AI thread 2 (the selection pass's own thread, right before CAiPathfinder2::DoWork) unloads the tile itself with the engine's
// own steps (world_size_nav::UnloadTile), and only while the streamer is quiet, then forces the pass, which finds the tile missing
// and loads it from its file. The old instance is gone before any request exists, whatever the pass does with the window.
#pragma once

#include <algorithm>
#include <cstdint>
#include <deque>

#include "features/world_size_nav.h"

namespace jc3mod::nav_probe_math {

namespace wn = jc3mod::world_size_nav;

// Nothing between the streamer and its IO thread: no read requested or running (m_StreamerRequestID 0, m_CurrentlyLoadingTile -1)
// and nothing queued (m_QueuedTileCount 0). CreateResource (IO thread: appends a slot, then clears both read fields) and the read
// event callback clear the read fields last; only the selection pass on AI thread 2 fills the queue and only BeginQueueLoad with a
// non-empty queue starts a read. So, seen on AI thread 2 before its pass, a quiet streamer stays quiet until that pass: no slot can
// be appended while the step unloads one.
inline bool Quiet(void* s) {
    return wn::At<int>(s, wn::kRequest) == 0 && wn::At<int>(s, wn::kLoading) == -1 && wn::At<int>(s, wn::kQueuedCount) == 0;
}

// Slot of a loaded tile, -1 if none.
inline int FindTile(void* s, int tile) {
    const int count = wn::At<int>(s, wn::kLoadedCount);
    for (int j = 0; j < count && j < 25; ++j)
        if (*reinterpret_cast<const int*>(static_cast<uint8_t*>(s) + wn::kTiles + static_cast<size_t>(j) * wn::kTileSize + wn::kTileIndex) ==
            tile)
            return j;
    return -1;
}

// What `navreload` still has to do: tiles to unload, in order, and the one unloaded last until the streamer is quiet again.
struct Reload {
    std::deque<int> queue;
    int back = -1;
};

inline void Push(Reload* r, int tile) {
    if (std::find(r->queue.begin(), r->queue.end(), tile) == r->queue.end()) r->queue.push_back(tile);
}

// `navreload status`: tiles not unloaded yet + the one whose reload has not settled.
inline int Pending(const Reload& r) { return static_cast<int>(r.queue.size()) + (r.back != -1 ? 1 : 0); }

enum class Event { kNone, kUnloaded, kSkipped, kBack, kNotBack };
struct Result {
    Event event = Event::kNone;
    int tile = -1, slot = -1;
};

// One step, on AI thread 2 before the selection pass, at most one event. While the streamer is busy: nothing. Quiet after an unload:
// the tile is back (kBack, its slot) or the window no longer holds it (kNotBack: it loads from the new file when the camera comes
// near). Quiet otherwise: unload the next queued tile (kUnloaded, its old slot) or skip it if it is not loaded any more (kSkipped).
inline Result Step(void* s, const wn::Game& game, Reload* r) {
    Result out;
    if (!Quiet(s)) return out;
    if (r->back != -1) {
        out.tile = r->back, r->back = -1;
        out.slot = FindTile(s, out.tile);
        out.event = out.slot >= 0 ? Event::kBack : Event::kNotBack;
        return out;
    }
    if (r->queue.empty()) return out;
    out.tile = r->queue.front();
    r->queue.pop_front();
    out.slot = FindTile(s, out.tile);
    if (out.slot < 0) {
        out.event = Event::kSkipped;
        return out;
    }
    wn::UnloadTile(s, game, out.slot);
    r->back = out.tile;
    out.event = Event::kUnloaded;
    return out;
}

}  // namespace jc3mod::nav_probe_math
