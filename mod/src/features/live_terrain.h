#pragma once

#include <cstdint>
#include <string>

#include "features/crater_math.h"
#include <vector>

namespace jc3mod::features::live_terrain {

// LT-0: read-only live terrain probe (docs/research/LT_live_terrain.md §7). Gated by `[live_terrain] enabled` in jc3mod.ini
// (on unless 0, config::Gate; read per command, so it is live). Strictly read-only: every engine pointer is read through an SEH-guarded copy, a
// wrong offset becomes an error / null field in the reply, never a crash.
//
//   lt list                 every SPatchMap (map index, name hash, LOD, pool, window, loaded patches [x, z, status, user state]),
//                           every SStreamPatchMap (its patch map, its stream types: hash, name, LOD, flags, sub-patches, kind),
//                           the LOD 9 physics table (x, z, lod, state, body ids, CPU data handle, packfile size)
//   lt probe X Z [LOD]      one patch at world X Z (LOD 9..12, default 9): per stream type that holds it the header and its
//   lt patch PX PZ [LOD]    user data U (terrain: state, GPU mesh handles, quad infos; physics: state, bodies, packfile), the CPU
//                           patch data (bbox, counts, every array: pointer, size, element size, own flag, CRC-32 = zlib.crc32),
//                           the dependent maps' headers (render: status, visibility, BFBC occludee) and the physics table entry.
//                           tools/re/lt_probe_check.py decodes the same patch from its file and compares sizes / CRCs / bounds.
//
// LT-2 (gate `[live_terrain] apply`, on unless 0, separate from `enabled`; read per command):
//   lt apply PATH           read an LTP1 payload (LT §6.1a), find the LOD 9 patch (stream header constructed, user state 3), check
//                           every array's size and base CRC against the game's copy (refused with a reason otherwise, nothing
//                           written), then on the patch-system thread: memcpy the CPU arrays (positions, displacement, quad infos,
//                           primitives, cull buckets keeping their live occludee handles, bbox), UpdateSubresource of the
//                           displacement rows that changed, the positions buffer replaced by a DEFAULT one (old one destroyed 8
//                           frames / 250 ms later; later applies update ours in place), the patch's SQuadMetaData range, the BFBC
//                           box. Collision tree bytes are LT-3 (ignored). Reply {ok, applied, unchanged, ignored, refused, gpu, ms}.
//                           A patch that is not loaded or not plainly constructed (a settle's restream rebuilding it) is not refused:
//                           the payload is kept pending ({ok: true, pending: true, applied: [], why}) and applied when the patch is
//                           constructed, judged like a kept edit (kept_rule: its base file -> apply, the payload -> synced, another file
//                           -> the file wins); its collision tree follows the ground. `persist list` shows it (pending: true).
//   lt revert PX PZ         re-apply the arrays saved before the first apply on that patch (up to 32 patches; testing aid).
//   lt persist list|clear   persistence: each apply keeps the patch's resulting arrays and its base file CRCs; a watcher in the
//   lt forget PX PZ         same hook re-applies them when the patch streams in again (live == base), drops them when the patch
//                           holds neither (a new file: the file wins). forget / clear / revert stop persisting a patch.
//
// The reads run on the patch-system thread inside the `UpdatePatchSystem` redirect (hot_reload's UpdateHook calls
// OnPatchSystemUpdate before PatchSystemUpdate), once the patch job is idle ([sys + patch_system::kPsJobDone] != 0, the same spin PatchSystemUpdate
// does), so no patch create / destroy / update handler runs meanwhile (LT §2.2). The physics table is written on the game thread
// (UpdatePhysics); its entries are read without a lock.
std::string Handle(const std::vector<std::string>& args);

// Called by hot_reload's UpdatePatchSystem hook with the SPatchSystem*, before the original. Cheap when nothing is queued.
void OnPatchSystemUpdate(void* patch_system);

// Reads the payload file of a live command (LTP1 here, RLP1 for live_roads): PATH as given (absolute, or relative to the game's
// working directory), else relative to workspace\ (where the tools write); 1 B .. 64 MB. False + *err naming what was tried.
bool ReadPayloadFile(const std::string& path, std::vector<uint8_t>* out, std::string* err);

// CR (docs/research/CR_craters.md): temporary craters. QueueCrater: an explosion at world x, y, z with that radius (any thread; the
// crater size comes from the tuning; it is made only when the explosion went off on loaded LOD 9 ground); false when the queue is full.
// HandleCrater: `crater X Z R D` | `crater status` | `crater clear` (harness / editor link). Nothing is kept or written to files: a
// patch that streams out and in again shows its file; a crater goes back after the tuning's life or when there are too many.
bool QueueCrater(float x, float y, float z, float explosion_radius);
std::string HandleCrater(const std::vector<std::string>& args);
void SetCraterTuning(const crater_math::Tuning& t);

// S3D-ENG (sculpt3d_live): the engine objects of one loaded LOD 9..12 terrain patch, found with the walks `lt probe` uses. Patch-system
// thread, patch job idle. Null fields = not found (`why` says the first missing one).
constexpr uint32_t kPhysicsTypeHash = 0xc49009ee;  // the LOD 9 PhysicsStreamPatchType (LandscapeManagerCreate 0x14039acd0)
struct PatchObjects {
    uint8_t* user = nullptr;             // STerrainStreamPatch (the stream TerrainPatch type's user data: +0 CPU data, +8 mesh)
    uint8_t* data = nullptr;             // its STerrainStreamPatchDataInternal
    uint8_t* stream_hdr = nullptr;       // the stream map's SPatchHeader
    uint8_t* render_type_ctx = nullptr;  // that type's m_UserCtx (TerrainPatchSetup's context: +8 HDevice, +0x10 allocator)
    uint8_t* phys = nullptr;             // LOD 9: SPhysicsStreamPatch from the physics table
    uint8_t* phys_type_ctx = nullptr;    // SPhysicsStreamPatchCtx (message port, allocator)
    uint8_t* render_map = nullptr;       // STerrainPatchSystem.m_TerrainPatchMap[lod - 9]
    int render_slot = -1;
    uint8_t* render_hdr = nullptr;
    uint8_t* terrain_ctx = nullptr;      // STerrainPatchSystemCtx (+0xf0 HContext, +0xf8 HDevice, +0x130 SQuadMetaData TB)
    std::string why;
};
PatchObjects FindPatchObjects(void* patch_system, int lod, int x, int z);
// sculpt3d_live put a finished patch (`s3d bake`) in place of LOD 9 patch (x, z): the arrays kept of its height edits and the revert copy belong to
// the data that went. Patch-system thread, patch job idle.
void PatchReplaced(int x, int z);
// The CRC-32 of the positions the file of LOD 9 patch (x, z) has, when its loaded data (`data`) holds a height edit; false = it does not. Patch-system
// thread, patch job idle.
bool FilePositions(int x, int z, const uint8_t* data, uint32_t* crc);
// The terrain collision the LOD 9 patch under world (x, z) has now, as a number: another one after every change of it (a finished patch, a sculpt, a height
// edit, a crater, a new load), 0 = none is loaded. New bodies are in the physics world from its next step on. Game thread.
uint32_t CollisionPrint(float x, float z);
// The order of live edits per patch (`lt apply`, the sculpt tool's meshes): a finished patch made from the state at EditSeq() N must not go over an
// edit stamped later. Any thread.
uint64_t EditSeq();
void StampEdit(int lod, int x, int z);
bool EditedSince(int lod, int x, int z, uint64_t seq);

}  // namespace jc3mod::features::live_terrain
