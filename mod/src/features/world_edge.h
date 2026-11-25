#pragma once

namespace jc3mod::features::world_edge {

// Feature "world_edge": no death at the edge of the world (docs/world-edge.md). Live: [world_edge] enabled, or `key`.
void Install();

// True while the edge checks are patched out.
bool Active();

}  // namespace jc3mod::features::world_edge
