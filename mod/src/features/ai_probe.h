#pragma once

#include <string>

namespace jc3mod::features::ai_probe {

// Read-only AI traffic diagnostic for the harness command `aiprobe` (no ini section, no hook): the traffic manager's zones,
// pending / road-assigned obstacle occupants and air splines, and the ambient spawner's water roads / points and active
// vehicles. Offsets and the reading rules: docs/research/R4c.md §5. Every read is SEH-guarded; the lists are read without the
// game's locks (a diagnostic), so a value caught mid-update can be off for one call.
// Returns the JSON object body (without the "ok").
std::string Report();

}  // namespace jc3mod::features::ai_probe
