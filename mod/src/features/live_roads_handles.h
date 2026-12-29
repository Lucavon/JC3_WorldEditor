#pragma once

#include <string>
#include <vector>

#include "features/gizmo_math.h"
#include "features/ld_draw.h"
#include "features/ld_select.h"

namespace jc3mod::features::live_roads_handles {

// RL-6: in-game road handles in level design mode (docs/research/RL_roads_live.md §3.4 "In the game"; the rules and the wire format
// are live_roads_handles_math.h, the report build/reports/rl6-handles.md). The editor sends `rl handles ROAD <world points> [flags=]`
// for the selected road; the game draws a square on each control point (bigger at the ends, junction points as diamonds), the
// control polygon and a "+" ghost beyond each open end, always on top. In mouse mode: drag a point = move it on the terrain under the
// cursor (a road that follows the ground: at the ground's height; another: its height kept, Alt = vertical), Shift+click on the line =
// insert, drag the ghost = extend, Shift+click on a point = remove, Esc / right click = cancel. Each gesture is an event
// {"ev":"rl_edit","phase":"drag|end|cancel",...} at <= 20 Hz; the game changes no road itself (the editor is the source of truth and answers
// with its commands + a new `rl handles`). Until that answer the handles show the gesture's result: a point stays where it was let go.
//
// Threads: mouse frames come from level design's input (ld_select::OnMouseFrame), drawing from the present hook (ld_select::Draw), the
// commands from the harness / editor link; one mutex. The terrain ray under the cursor runs on a worker thread as a post-sim game job
// (editor_ops::TerrainRayNow), so no game hook waits for it.

// A mouse-mode frame. view = the camera the frame was hit-tested in (null: none yet). True = the press of this frame was a handle's
// (the gizmo and the pick must not see it).
bool OnMouseFrame(const ld_select::MouseFrame& f, const gizmo::View* view);
// Esc: cancels a running handle drag. True = it did (the key is used up).
bool OnEscape();
// Delete with the cursor on a road point (mouse mode): removes that point, as Shift+click does. True = it did (the key is used up: not the road).
bool OnDelete();
// Mouse mode left / level design off: a running drag is cancelled.
void CancelDrag();
// A handle drag runs (Shift / Ctrl / Alt are modifiers of it then, not the fly camera's boost / slow).
bool Dragging();
// Present hook (render thread), level design on: the handles of every road the editor sent, in `view`.
void Draw(gizmo::Canvas& canvas, const gizmo::View& view);
// `rl handles ...` (args[0] = "rl", args[1] = "handles"); any thread except the game threads (a scripted drag waits for frames).
std::string Command(const std::vector<std::string>& args);

}  // namespace jc3mod::features::live_roads_handles
