#pragma once

namespace jc3mod::features::editor_link {

// Feature "editor_link" ([editor_link] in jc3mod.ini): the editor's live channel into the game, a localhost TCP server
// speaking the harness command vocabulary (docs/research/L1_live_link.md §1). Starts listening the first time
// `enabled=1` is seen; writes <game>\jc3mod_link.json (port, token, pid) for clients.
void Install();

}  // namespace jc3mod::features::editor_link
