#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace jc3mod::features::live_roads {

// RL-0 / RL-1: live road editing (docs/research/RL_roads_live.md §3.2, contract §3.5a "Contract RLP1"; trace and evidence in
// build/reports/rl01-dll.md). Every command runs as a game job at the location-update point (game_jobs::kLocationUnload, inside
// GameLocationSystemUpdate on the main thread: where the engine itself adds and removes roads). Gates are read per command
// (on unless 0, config::Gate): `[live_roads] enabled` for probe / list / status / forget / persist, plus `set` for `rl set`.
//
//   rl probe OID       read-only: the CRoadObject the object map holds for OID (exact class check against CRoadObject's vtable),
//                      its world matrix, local spline (SControlPoints), live piece CRC (contract: CRC-32 of world + spline), flags;
//                      its CRoad: curve, box, edge id, type, visual, tessellation, fade cut, length and end-T caches, the sizes of
//                      the ten per-point arrays, the world curve recomputed from spline x world (max error); whether the road
//                      manager's type list and id map hold it; the mesh manager's m_Roads entry (+0x1c), its regeneration state
//                      and queue; the start / end terrain ray-cast caches' entries; the decoration manager's entry; the kept edit.
//   rl list [RADIUS]   read-only: the road manager's loaded CRoads (all twelve type lists) whose box is within RADIUS m of the
//                      active camera (default 500), nearest first, at most 200: oid, type, points, length, edge, distance, box.
//   rl set PATH        RLP1 piece file (contract §3.5a), all pieces in one job: per piece the ten arrays (engine vector operator=),
//                      the fade cut, SetTransform when the matrix differs, SetSpline with a CCardinalSpline made by the engine's own
//                      ctor from a vector<float> and released by its dtor, the CRoad's length / end-T caches reset to the "not
//                      computed" state of a fresh CRoad, forced regeneration for a road whose mesh was made beyond 300 m. Before a
//                      road is written, a road-decoration background task still reading its curve is joined with the engine's
//                      CpuFragmentWaitUntilSignalIsNonZero. Reply {"ok","stroke","applied":[{"oid","n","regen"}],"refused":
//                      [{"oid","reason"}],"ms"}; reasons not_loaded (kept, applied on its stream-in), not_road, bad_points (< 4),
//                      fault:<step>. Every applied or not-loaded piece is kept (persistence).
//   rl status [OID...] {"ok", OID: {"live": crc|null, "kept": crc|null, "state": "live"|"synced"|"unloaded"}} (no OID: every kept one).
//   rl forget OID|all  stop persisting (the live road keeps its shape until it streams in again).
//   rl gone OID...     these roads are not in the installed files any more (sent after their location was loaded again): their asphalt goes, once
//                      the meshes of the roads that took their place are made. {"ok","roads"}. See RoadsGone.
//   rl persist list    the kept edits with their state, file / kept / live CRCs, counters ("edges_followed": roads whose graph edge id was put
//                      right after a road graph load: the engine looks it up only when a road loads; "meshes_taken": meshes of roads that are gone).
// Persistence (LT-2 pattern): a watcher at the same point checks up to 64 kept roads per frame: a road that streamed in again with
// the file CRC the edit was made on is re-applied; one that holds the edit is synced; one with neither (a new file) is dropped.
//
// RL-6 (build/reports/rl6-handles.md), same gate `[live_roads] enabled`:
//   rl pick X Y Z [MAXDIST]  the road at world X Y Z (a click's terrain hit): CRoadManager::GetClosestRoad (0x140533030) over the road
//                      types normal / pedestrian / railway / railway spline within MAXDIST (default 40 m), the nearest relative to its
//                      half width there (CRoad::GetRadiusAt 0x140482520); "hit" = within that half width + 1.5 m (what a click selects).
//                      {"ok","found","hit","oid","key","loc","type","dist","radius","t","point","n","road_object"}.
//   rl pick U V        the LD click path at screen U V (0..1): `pick U V`, then RoadOfClick: on a terrain hit the road there, on an
//                      object / static hit the road under it, as a mouse-mode click puts them into its sel_click (`items` / `under`,
//                      kind "road", oid = the road piece's objectid48). {"ok","pick","pos","road","under"[,"note"]}.
//   rl handles ...     the in-game road handles (live_roads_handles.h).
std::string Handle(const std::vector<std::string>& args);

// Z1 (live_roads_cache_math.h, build/reports/rl-r2a-dll.md §2): redirects CRoadObject::SetPropertiesDeferred's SetRoadPtr call (the road
// load) so that a road whose end moved under the same object id (a location reload with a new file) gets that end's terrain cache reset,
// as `rl set` does after its own re-curve. Always on, not gated by [live_roads]: the editor's settles reload road locations with live
// roads off too; vanilla files never change while the game runs, so for them the hook only records the ends. `rl persist list` shows the
// counters ("end_caches"), `rl probe` a road's two caches with their values.
void Install();

// RL-6: the road a click at world `pos` (the pick's terrain hit) is on. found = a road of the pickable types within 40 m; hit = within
// its half width + 1.5 m. Any thread except the game threads (a job at the location-update point, where the road lists change). False
// when [live_roads] enabled=0, no road manager, or the job did not run.
struct RoadHit {
    bool found = false, hit = false;
    std::string oid, loc;  // oid: objectid48 (12 hex) as objects.json, or the full key when it has a user-data word
    int type = -1;
    unsigned points = 0;
    float dist = 0, radius = 0, t = 0;
    float point[3] = {0, 0, 0};
};
bool PickRoad(const float pos[3], RoadHit* out);

// The road a mouse-mode click names, from its `pick` reply: one rule for ld_select's click path and `rl pick U V`. A terrain hit: the road
// there is what was clicked (`on`). An object or static hit (N3): the road under it, where the same camera ray meets the ground behind
// it (`under`); the editor selects it on a second click at the selected object. `pos` = that ground point; `why` = why there is none
// (empty when the pick simply found no road). Same threads as PickRoad (it waits for a physics-point job and a location-update job).
struct ClickRoad {
    bool on = false, under = false;
    RoadHit road;
    float pos[3] = {0, 0, 0};
    std::string why;
};
ClickRoad RoadOfClick(const std::string& pick_reply);

// RL-9 junction models (build/reports/rl9-junction.md, contract build/rl9/contract.md). A piece file's "junctions" are applied by `rl set`
// after its pieces in the same job (gate `[live_roads] junctions=1`): world through CJunctionObject::InitTransform, bones into the
// palette buffer of the frame's parity and the other buffer in the next drawn frame (a kPatchSystem tick), hide / show; kept in the same
// registry (kind "junction", re-applied on stream-in after the object's Init). `rl status`, `rl persist list`, `rl forget` and `rl probe`
// take junction oids. Main thread only (game jobs / ticks):
//   IsJunction: `go` is a CJunctionObject (its vtable);
//   PlaceJunction: its world through its own InitTransform (`obj move`'s junction route; the apply uses the same call). False when
//   `go` is not a junction or the call faulted.
bool IsJunction(const uint8_t* go);
// The kept edit of the object with map key `key` goes: `lo add ... replace` made the object anew with other values, `lo rm` took it (live_locations;
// game thread, a job at the location-update point).
void ForgetKept(uint64_t key);
// The objects with these map keys are gone for good (`lo rm`, `lo clear`): the roads among them lose their asphalt, which the engine would leave
// drawn (live_roads_math.h "the asphalt of a road that is gone"); keys of other objects are nothing here. Right after the objects were taken
// away, in the same job. A road made again under its id (`lo add`) keeps its mesh until the engine replaces it. later: see `rl gone`.
void RoadsGone(const std::vector<uint64_t>& keys, bool later = false);
bool PlaceJunction(uint8_t* go, const float xf[16]);

}  // namespace jc3mod::features::live_roads
