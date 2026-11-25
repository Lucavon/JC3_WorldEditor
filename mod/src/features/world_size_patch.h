// Missing patch files (`[world_size] missing_patches`, docs/research/WS_world_scale.md §5c), shared with tests/ws_test.cpp.
//
// Vanilla ships a file for every patch, so its streamer never fails many requests at once. A bigger world with gaps does, and that
// corrupts the streamer. SStreamerInstance keeps failed requests in m_FailedQueue[128] (+0x18000, 0x100 each) followed directly by
// m_CpuFragmentRequestQueue (+0x20000). StoreFailedRequest 0x141185950 and RequestFail 0x1411859c0 append to the array with no
// bounds check, and only StreamerUpdate empties it, once per update. More than 128 failures in one update (a load-mode teleport into
// an area without patch files: all windows of all LODs at once) overwrite the request queue's header; its m_MaxNumRequests (+0x20014)
// becomes 0 and UpdateCpuFragmentRequestQueue 0x141189fe0 divides by it.
//
// StreamPatch 0x141eba560 already has a way to fail a patch without the streamer: when StreamPatchLoadResource returns anything but
// 0 (queued) or 3 (try later) it calls PatchFailed 0x141eb9f00 at once (every type gets its null-data setup, the header is marked done,
// no retry), the same end as a failed read. So StreamPatch's one call to StreamPatchLoadResource goes through LoadOrMissing: the name the
// game would request, StreamerFileSize (the synchronous check BeginQueueLoad uses for navmesh tiles, on the AI and IO threads), and
// for a file that does not exist the "failed" return, with no request made. The check runs on every request, nothing is cached: a file
// that appears later (live terrain, a build) is found the next time its patch enters a window.
#pragma once

#include <cstddef>
#include <cstdint>
#include <cstdio>

namespace jc3mod::world_size_patch {

// SStreamPatchHeader (x, z: int16; lod: u8) and SStreamPatchSystem (path of the patch directory), as StreamPatchLoadResource reads them.
constexpr size_t kHeaderX = 0x10, kHeaderZ = 0x12, kHeaderLod = 0x1a, kSystemPath = 8;
constexpr int kFailed = 2;          // StreamerFileSize's "not found"; to StreamPatch: neither 0 nor 3
constexpr size_t kNameBytes = 512;  // StreamPatchLoadResource's own buffer

struct Game {
    int (*load)(void* header, void* system) = nullptr;                // StreamPatchLoadResource
    int (*file_size)(const char* name, uint64_t* size) = nullptr;    // StreamerFileSize
    const char* format = nullptr;                                     // "%s/patch_%02d_%02d_%02d.streampatch"
};

// The name StreamPatchLoadResource builds. False when it does not fit.
inline bool FileName(const Game& g, const void* header, const void* system, char* out, size_t n) {
    const auto h = static_cast<const uint8_t*>(header);
    const int x = *reinterpret_cast<const int16_t*>(h + kHeaderX), z = *reinterpret_cast<const int16_t*>(h + kHeaderZ);
    const int lod = h[kHeaderLod];
    const char* path = *reinterpret_cast<const char* const*>(static_cast<const uint8_t*>(system) + kSystemPath);
    const int len = snprintf(out, n, g.format, path, lod, x, z);
    return len > 0 && static_cast<size_t>(len) < n;
}

// StreamPatchLoadResource for a file that may not exist. A zero-size file counts as missing, as in BeginQueueLoad. `missing_name`
// (kNameBytes) receives the name when the patch is answered here.
inline int LoadOrMissing(const Game& g, void* header, void* system, char* missing_name, bool* missing) {
    char name[kNameBytes];
    *missing = false;
    if (!FileName(g, header, system, name, sizeof name)) return g.load(header, system);
    uint64_t size = 0;
    if (g.file_size(name, &size) != 0 || size == 0) {
        *missing = true;
        if (missing_name) snprintf(missing_name, kNameBytes, "%s", name);
        return kFailed;
    }
    return g.load(header, system);
}

}  // namespace jc3mod::world_size_patch
