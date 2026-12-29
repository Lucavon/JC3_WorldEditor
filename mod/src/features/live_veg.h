#pragma once

#include <array>
#include <string>
#include <vector>

#include "features/live_veg_math.h"

namespace jc3mod::features::live_veg {

// RL-10 live vegetation: baked trees and plants (InstanceDataPatch blocks of the LOD 9 / 10 / 12 terrain files) as the game holds
// them, and their removal inside a road corridor without a reload (build/reports/rl10-trees.md).
//
// Reads are gated by `[live_veg] enabled`, writes (set, revert) by `[live_veg] apply` too (on unless 0, config::Gate; read per command).
// Every engine pointer is read / written through an SEH-guarded copy: a wrong offset becomes an error in the reply, never a crash.
//
//   veg list               the vegetation system (CLandscapeManager + patch_system::kLmVegSystem): every forest / billboard / model / physics layer of its
//                          world (name, channel, stream LOD, patch LOD, source layer, range) with its patch map (index, LOD, pool,
//                          loaded / constructed patches, dependency maps), and every stream map (CLandscapeManager +0x70[LOD]) with
//                          its stream types and, for the InstanceDataPatch type, how many blocks / layers / instances are loaded
//   veg probe X Z          at world X Z: per stream map, the InstanceDataPatch block of the tile holding the point (stream header,
//                          block pointer, its PatchX / Z / Lod, inside the header's dynamic memory or not, per layer: name, bounds,
//                          count, CRC-32 of the count x 24 instance bytes = zlib.crc32, the first instance in world metres), and per
//                          vegetation layer map the patch holding the point (header, constants: model instance count and creation
//                          stage, billboard tree count, physics state and instance count, CBreakableTreePatch id; dependency headers)
//   veg tile LOD TX TZ     the same for the instance tile (TX, TZ) of that LOD (a LOD 7 tile = 128 m: the LOD 9 files' plants)
//
// build/rl10/veg_probe_check.py decodes the same blocks from the files the game loads and prints PASS / FAIL per layer.
//
// Writes (`[live_veg] apply`):
//   veg set PATH           a VEG1 payload (JSON, live_veg_math.h ParseVeg): per block layer {stream_lod, tile [tx, tz, tl], layer, count,
//                          base, remove [file indices], y [[index, y24]]}: the removal set against the FILE's records. The DLL checks the
//                          live layer holds the file (count + CRC = base) or its own last result of that file, writes the survivors over
//                          the layer's array (order kept, shrink only) and sets the count, then flags the readers with the engine's
//                          PatchSystemFlagPatchForDelete: the layer's model patches meeting the changed records and the tile's billboard
//                          patch; tree collision (physics patch) follows its model patch. Empty sets give the file's list back.
//                          A block whose stream patch is not loaded (or being constructed / destroyed) is KEPT, not refused (review2 #3,
//                          as `rl set` keeps a not_loaded piece): `kept: true, state: "unloaded"`; the watcher applies the set when the
//                          block streams in holding the payload's file (persist list: state `applied`), or drops it when another file came.
//                          Reply {ok, blocks: [{tile, plan, file, before, after, removed, changed, written | unchanged | kept | refused,
//                          flagged}], applied, unchanged, refused, pending, kept, ms}
//   veg revert LOD TX TZ   the file's records back on every kept layer of that tile (+ flags), then forgets them
// What the DLL keeps (up to 256 block layers: the file's records + the sets, or a pending set) is judged by a watcher on the
// patch-system thread with kept_rule::Decide, the rule of live roads / terrain / junctions (review2 #1): a block that streams in again
// holding the file -> re-applied; holding our result -> the installed file has it, the entry goes (`synced`); another file -> the file
// wins, the entry goes (`dropped`):
//   veg persist list | veg persist clear | veg forget LOD TX TZ   (forget / clear write nothing: the next stream-in shows the file)
//   persist list: {kept, pending, reapplied, applied, synced, dropped, blocks: [{tile, state, pending, file, base, now, crc, ...}]}
//
// The reads run on the patch-system thread: game_jobs point kPatchSystem, drained by hot_reload's UpdatePatchSystem hook before
// PatchSystemUpdate; the job first waits for the previous patch job ([SPatchSystem + patch_system::kPsJobDone] != 0, the engine's own spin), so no patch
// create / destroy / update handler runs while it reads.
std::string Handle(const std::vector<std::string>& args);

// --- S3D-ENG (sculpt3d_live): plants follow a live 3D sculpt (docs/research/S3_sculpt3d_engine.md §2) ---------------------------
// One loaded block layer as its FILE holds it: the records this feature kept when a `veg set` changed the layer, else the live ones
// (the game holds the file), with the file's count / CRC (the VEG1 base) and the set kept on it now (roads' removals, an earlier sculpt).
struct FileLayer {
    int stream_lod = 0, tile_lod = 0, tx = 0, tz = 0;
    uint32_t layer = 0, count = 0, base = 0;
    std::vector<uint8_t> records;  // count x live_veg_math::kInstanceSize
    std::vector<uint32_t> kept_remove;
    std::vector<live_veg_math::YEdit> kept_y;
    std::vector<live_veg_math::Added> kept_add;
    bool kept_has_bounds = false;
    std::array<float, 6> kept_bounds{};
    long long kept_stroke = 0;
    bool kept = false;
};
// Every loaded, settled block layer whose tile meets one of the world boxes {x0, z0, x1, z1}. Any thread but the patch-system thread
// (runs a kPatchSystem job and waits). "" = done, else the reason. Gate: `[live_veg] enabled`.
std::string FileLayersIn(const std::vector<std::array<double, 4>>& boxes, std::vector<FileLayer>* out);
// The patch maps whose plants are records of the terrain files (trees, their far pictures, their collision), not samples of the ground: what a change of
// the ground's material leaves as it is. Empty when the vegetation system is not there. Game thread.
std::vector<const uint8_t*> StoredPlantMaps();
// `veg set` from memory: the same gates and apply path as `veg set PATH`. Any thread but the patch-system thread. The reply JSON.
std::string SetPayload(live_veg_math::VegPayload p);

}  // namespace jc3mod::features::live_veg
