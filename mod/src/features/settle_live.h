#pragma once

#include <string>
#include <vector>

namespace jc3mod::features::settle_live {

// SL (docs/research/SL_settlements_live.md): settlement / outpost / province / region records edited in the running game.
// The revolution records (CRevolutionManager [0x142f189c8] +0x38: SRegionRecord* -> provinces by value -> settlements by value)
// are what the engine reads every frame for borders (CSettlement update 0x140debc50, CProvince::UpdatePreSim, the region update),
// on every position lookup (spawn / traffic / AI rules: 0x140d5b280 / 0x140d5b530 through a 4-entry cache at mgr+0x3d8) and at
// each PDA map initialisation (0x140edec40). So a border written into the record (CCardinalSpline::AssignFromFloats 0x14004c650,
// the exporter's Center / RadiusSq / Clockwise) is live at once; the cache is flushed under the manager's lock (mgr+0x3d0).
// A new settlement record is made by the engine's own builder (0x140df04f0, the path a DLC revolution file takes) from an
// in-memory SRevolution holding just that SettlementInfo; the CSettlement / CChaosReward pointers into a vector that grew are
// rebased afterwards. Its CSettlement object (discovery, banner, liberation) comes with the next world start.
//
// Gate: [settle_live] enabled (read per command; on unless 0, config::Gate). Commands (harness pipe + editor link), post-sim game jobs:
//   settle list [s|p|r]          every record: kind, name, id, type, status, center, radius, points, province, object, chaos
//   settle get NAME              one record + its border loop (x z pairs)
//   settle border NAME x z ...   new border loop (>= 4 points, no repeat; y = the record's centre y), exporter fields
//   settle move NAME dx dz       border + centre moved; a settlement's object matrix and its chaos records' positions too
//   settle put NAME ID LOC TYPE INVIS CW CX CY CZ RSQ F...   the record as a build wrote it (F = Border floats, x y z t per
//                                point incl. the 3 repeats): fields of an existing record replaced, else a new record added
//   settle chaos ID x y z        a chaos record's position (ID = the ChaosInfo ID, hex); it keeps counting for its settlement
//   settle drop NAME             disabled: no border (never entered, no lookup finds it), hidden on the PDA, ignored in counts
//   settle restore NAME|*        back to the state at first touch (an added record: dropped)
//   settle forget NAME|*         entry dropped, nothing changed (a restart after a build has it)
//   settle reg                   the registry
//   settle current               the settlement and province the engine has entered now (read-only; checks)
// NAME = the record's Name ("Vico%20Gamba": %XX escapes, the link splits on spaces; "Province_A", "Region_1", ...) or "id:HEX" (the
// record ID as in the file), optionally "s:" / "p:" / "r:" first. A registry keeps
// every edit and writes it again when the records are rebuilt (a world start that re-ran CRevolutionManager::LoadResources).
std::string Handle(const std::vector<std::string>& args);

}  // namespace jc3mod::features::settle_live
