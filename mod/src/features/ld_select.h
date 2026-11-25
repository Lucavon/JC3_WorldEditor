#pragma once
// In-game selection for level design mode (docs/work-plans/ingame-gizmos.md §2): the mirror of the editor's selection
// (sel_state.h), picking at the cursor in mouse mode (-> `sel_click` event), the `sel` / `gizmo` / `obj hide|show|scale` commands, the
// key actions (Del / Ctrl+Z / Ctrl+Y / 1 2 3 Tab Q / Esc), the events to the editor, the selection outline (through walls) and the
// in-game gizmo (ld_gizmo.h: one gizmo::Gizmo owned here). Driven by level_design.cpp (input, post-sim) and coords.cpp (draw).
#include <string>
#include <vector>

#include "features/ld_draw.h"
#include "features/ld_input_math.h"
#include "features/sel_state.h"

namespace jc3mod::features::ld_select {

// One frame of mouse state in mouse mode (camera thread, before the camera step).
struct MouseFrame {
    int w = 0, h = 0;               // client size in pixels
    float x = 0, y = 0;             // cursor in client pixels (valid when inside)
    float u = 0, v = 0;             // the same, 0..1 from the top-left
    bool inside = false;            // the cursor is over the client area
    bool lmb = false, lmb_pressed = false, lmb_released = false, rmb_pressed = false;  // pressed / released = this frame's edge
    bool ctrl = false, shift = false, alt = false;
    float dt = 0;                   // seconds since the last frame
};

// --- input side (level_design.cpp) -------------------------------------------------------------------------------------

// Mode state. Setting it pushes {"ev":"input"} on a change and cancels a running drag when leaving mouse mode.
void SetMouseMode(bool mouse);
bool MouseMode();  // any thread
// The input-mode icon of the bar was clicked: true once, then false (level_design.cpp toggles the mode).
bool TakeInputToggle();
void OnMouseFrame(const MouseFrame& f);
// (u, v) = where Ctrl+V pastes: the cursor in mouse mode, the screen centre (crosshair) in fly mode; 0..1 from the top-left.
void OnAction(ld::Act a, float u = 0.5f, float v = 0.5f);
// A short message under the icon bar for `ms` milliseconds (any thread).
void Notice(const char* text, int ms = 2500);
// Level design went off (or the fly camera ended): back to fly mode, drag cancelled. The selection stays (the editor owns it).
void OnLdOff();

// Arrow-key nudge of the selection by a world-space delta (metres), merged per frame; the `xf` event has phase nudge.
void Nudge(float dx, float dy, float dz);
// A nudge key is held / a gizmo drag runs: Shift, Ctrl and Alt are step modifiers then, not boost / slow.
void SetNudgeHeld(bool held);
bool ModifiersBusy();
// Shift / Ctrl / Ctrl+Shift during mouse mode set the gizmo's snap (ini levels); none = the bar's / the editor's snap again.
void SetSnapModifiers(bool ctrl, bool shift);

// Game thread, every post-sim frame: the selection outline (white = editable, grey = not), re-asserted; removed when deselected / LD off.
void OnPostSim();

// --- commands ----------------------------------------------------------------------------------------------------------

// `sel ...`, `gizmo ...`, `obj hide|show|scale ...` (the rest of `obj` is live_objects'). Any thread.
bool Handles(const std::vector<std::string>& a);
std::string Handle(const std::vector<std::string>& a);

// The `sel` object of status / watch pose.
std::string ReportJson();
// Copy of the state (any thread).
sel::State Snapshot();

// Render thread (coords' present hook): the icon bar + gizmos. Only while level design is on (and `gizmo draw on`).
void Draw(gizmo::Canvas& canvas);
// --- S3D-P: the in-game placer (place_tool.cpp) reuses the selection / gizmo machinery ---------------------------------------------
// The camera of the last frame as a gizmo::View for a w x h client (false without an active camera).
bool ViewFor(int w, int h, gizmo::View* out);
// The one selected, editable, loaded game object (not a static building, not a multi-selection): its oids (the primary first, prefab
// parts after) and its pivot. False otherwise (*why says what is wrong).
bool CarryTarget(std::vector<std::string>* oids, float pivot[3], std::string* why);
bool CarryReady();  // the gizmo has read the selection (CarryTarget no longer says "nothing selected")
// Moves the selected object (and its prefab parts) by d metres in the world, like an arrow-key nudge, but with the event phase
// "drag" / "end" / "cancel": the editor shows a drag preview and writes ONE undoable move on "end" (core/game_drag.gd).
bool MoveSelectionBy(const float d[3], const char* phase);
// Selects the object under the cursor (the click path without a gizmo: `sel_click` to the editor, which answers with `sel set`).
void PickSelect(float u, float v);
// Wants mouse mode (the cursor shown) from the next frame on, when it is not on already.
void RequestMouseMode();

// Game thread: the object was hidden by `obj hide` (and not shown since). `obj get` reports it.
bool IsHidden(uint64_t oid48);
// coords.cpp reports what the last Draw emitted (`gizmo stats`).
void SetDrawStats(int triangles, int texts);

}  // namespace jc3mod::features::ld_select
