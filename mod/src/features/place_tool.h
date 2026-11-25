#pragma once
// In-game click-to-place (S3D-P; docs/live-spawn.md "In-game placer", docs/handbook/ "Placing in the game"): a selector panel listing the
// editor's own model catalogue (the editor sends pages over the link; nothing is catalogued here), a ghost box that follows the cursor's
// ray hit (terrain, objects, sculpted ground), wheel = turn, N = align to the surface normal, X = scatter several, Shift / Ctrl = snap; a left
// click sends `{"ev":"place","act":"add",...}` and the editor adds the prop entity (one undo step, Ctrl+Z in the game too) which LiveSpawn
// stands in the world; G picks an object up and drops it with the next click (the editor writes one undoable move, as after a gizmo drag).
// Built on level design mode (mouse mode), the in-game gizmo / selection machinery (ld_select) and `pick`.
//
// Wire (editor -> game, harness vocabulary / editor link lines, any thread):
//   place list SEQ TOTAL OFFSET TOKEN...    one page of the catalogue: TOKEN = place_tool_math.h ParseEntry (key|label|cat|uses|box|thumb)
//   place cats TOKEN...                     category names (percent-encoded), most entries first
//   place notice TEXT...                    a message under the icon bar (the editor refused something)
// (game -> editor: events "place": query / pick / add / state, see docs/live-spawn.md)
// Tests / scripts: place open|close|pick KEY|yaw DEG|align on|off|scatter on|off [N R]|cursor U V|cursor off|click|at X Y Z [YAW]|
//   grab|drop|cancel|end|status
// Gate: [place_tool] enabled (ships 0).
#include <string>
#include <vector>

#include "features/ld_draw.h"
#include "features/ld_select.h"

namespace jc3mod::features::place_tool {

bool Enabled();
// The DLL is being freed (DllMain DLL_PROCESS_DETACH by FreeLibrary): the worker thread leaves its loop (bounded wait, never blocks for good). The DLL is not freed in normal use.
void Shutdown();

bool Handles(const std::vector<std::string>& a);
std::string Handle(const std::vector<std::string>& a);

// A key's down edge in level design (the game window's key messages, ld_input_math.h EdgeQueue). True = the placer used it.
bool OnKeyEdge(int vk, bool ctrl, bool shift, bool alt);
// Esc would end something of the placer's (the panel, placing, a carry): the key message must not reach the game too (its pause menu opens on Esc).
// Any thread (the game window's message hook).
bool WantsEscape();
// The search box has the keyboard: the fly keys (WASD / Space / C) must not move the camera meanwhile.
bool TextCaptured();
// The mouse wheel in mouse mode: turns the ghost / pages the panel. True = used (no zoom).
bool OnWheel(float wheel, bool alt);
// One frame of mouse state (ld_select::OnMouseFrame, after the gizmo saw the move). True = the click was the placer's.
bool OnMouseFrame(const ld_select::MouseFrame& f, const gizmo::View* view);
// Render thread (ld_select::Draw): the panel, the ghost, the toolbox strip.
void Draw(gizmo::Canvas& canvas, const gizmo::View& view);
// The right edge (device pixels) of the selector panel while it is open and drawn by ui_hd, else 0: other overlays keep clear of it.
float PanelRightEdge();
// Level design went off: everything ends.
void OnLdOff();
// Another tool (the 3D sculpt mode) owns the mouse and the letter keys: the placer ends what it does and ignores input meanwhile.
void SetSuppressed(bool suppressed);

}  // namespace jc3mod::features::place_tool
