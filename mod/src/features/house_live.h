#pragma once

#include <string>
#include <vector>

namespace jc3mod::features::house_live {

// HL-1 (docs/research/HL_houses_live.md §2, §7): a placed building = its location pair (`.fl` + `.nl`), moved live as ONE rigid
// delta D from its file pose (row-vector: world = file world x D). Everything a loaded building location owns follows: MDIC
// instances (0x14031fd10: render matrix, world box, BFBC entry), each collection's box in the global BFBC, the static body
// (CPfxRigidBody::SetTransform), the occluders (culling copy BFBCSetOccluderTransform + the drawn copy's render block), the
// location AABB, and the `.nl` container's top-level `.blo` objects with their children (live_objects::MoveTree routes).
//
// Registry (game thread only): location name -> D. A post-sim tick (every few frames) re-applies D to every loaded CLocation of
// that name that has not got it yet, so a stream-in (or `reload locations`) keeps the moved pose until a build has it (`house
// forget`). A location's file pose is snapshot the first time we touch it in state 4 (identity checked: a CLocation* can be reused).
//
// Gate: [house_live] enabled (read per command; on unless 0, config::Gate). Commands (harness pipe + editor link), all game jobs at post-sim:
//   house move LOC [F16] M16    D = F^-1 x M: F = the building's frame at the build (the editor's entity pose then; stored per LOC,
//                               given once), M = its frame now. Without F the stored one is used (error if none).
//   house delta LOC D16         set D directly
//   house frame LOC F16         store F only
//   house get LOC               registry entry + the loaded parts
//   house list                  all registry entries
//   house reset LOC             back to the file pose now, entry dropped
//   house forget LOC|*          entry dropped, nothing moved (the installed build has the pose; a reload brings it)
//   house hide|show LOC [render]  instances + occluder drawing off / on; SL-B7: hide also parks the static body 1.5 km below the
//                               world (no collision) unless "render" is given (render only, the HL-1 behaviour)
//   house ab LOC                A/B: swap between the live pose and the built pose (a new move ends the comparison)
// LOC = a location title or its last path part ("island_house_b"). Replies are one JSON line; "us" = the job's time.
// SL-B6: `house locsync LOC` puts the location's index rows (streaming centre) where D takes them (`world locpos`, absolute, at the
// location-load point; a GameLocationSystemReset): after a far drag the house streams in where it stands now. The editor sends it
// when a drag ends >= 25 m from the last synced place.
// SL-B5: move / delta / reset also re-pose the location's landmark (far stand-in, CLandmark with m_Id = GetFastHash(LOC)): reply
// "landmarks" = how many moved.
std::string Handle(const std::vector<std::string>& args);

// In-game gizmo (ld_select): static item id "<loc>#house". Game thread only.
bool IsHouseId(const std::string& id, std::string* loc);
bool Loaded(const std::string& loc);                       // a CLocation of it is loaded (state 4)
void DragBegin(const std::string& loc, const float m0[16]);  // the gizmo frame at the press
void DragTo(const std::string& loc, const float m[16]);      // D = D_press x M0^-1 x M, applied now
void DragEnd(const std::string& loc);
bool SetShown(const std::string& loc, bool shown);

}  // namespace jc3mod::features::house_live
