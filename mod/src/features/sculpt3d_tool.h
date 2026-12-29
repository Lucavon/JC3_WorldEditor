#pragma once
// In-game 3D sculpt tool (S3D-G; docs/work-plans/sculpt3d.md, docs/sculpt3d.md "In the game"): a sculpt mode on top of level design
// mode. A tool column (add, dig, smooth, flatten, inflate, pinch, grab, noise, tunnel, optimize, paint + falloff) at the left edge, a toggle
// next to the LD icon bar, a brush wireframe under the cursor (fly mode: the crosshair), wheel = radius, Shift+wheel = strength, Ctrl =
// the tool's inverse, Ctrl+Z / Ctrl+Y = undo / redo. While the left button is held a worker thread samples the hit at ~30 Hz, runs the
// S3D-K kernel (s3d_* C ABI, loaded at first use) on the dabs, extracts the touched LOD 9 patches and hands them to S3D-ENG's
// sculpt3d_live::SubmitBatch. Each finished stroke goes to the editor as {"ev":"s3d","what":"stroke","rec":{...}} (contract with S3D-E)
// or, without an editor, to <game>\jc3mod_s3d_strokes.jsonl.
//
// Commands (pipe and editor link; `s3d swap|status|read|revert|stats` are sculpt3d_live's):
//   s3d mode on|off            s3d set tool=NAME radius=R strength=S falloff=NAME inv=0|1 (any subset)
//   s3d load PATH              replace the volume by the replay of a strokes.jsonl (the editor's handshake: it owns history from then)
//   s3d apply PATH             append the records of a jsonl (redo, clear records)
//   s3d undo [N] / s3d redo    N = the editor names the newest stroke; without N = the local history
//   s3d state                  status JSON (tool, brush, hover hit, stroke, history, kernel, last swap, frame times)
//   s3d stroke U0 V0 U1 V1 [SECONDS] [inv] [hold=S] [to=U,V ...] [wheel=N]   scripted stroke: press at (U0,V0), drag to (U1,V1) and on, release (tests)
//   s3d export PATH            write the local log to PATH
//   s3d paint ...              the Paint tool's side of the editor link (sculpt3d_paint.h); s3d paint other R S FALLOFF = the brush of the
//                              tools not chosen now (Paint and the sculpt tools have one each)
// Gate: [sculpt3d] enabled (ships 0).
#include <string>
#include <vector>

#include "features/ld_draw.h"

namespace jc3mod::features::sculpt3d_tool {

void Install();

bool Handles(const std::vector<std::string>& a);
std::string Handle(const std::vector<std::string>& a);

// Sculpt mode is on (and level design is on): the fly loop gives the wheel and the left button to this tool.
bool Active();

// One rendered frame of the fly camera loop (level_design.cpp FlyProvider, camera thread), both input modes. Returns what the tool took:
// the frame loop then drops the wheel (no zoom) and clears the mouse buttons it hands to ld_select.
struct Frame {
    bool mouse_mode = false;
    bool focus = false;
    float x = 0, y = 0;        // cursor, client pixels (mouse mode); fly mode: the screen centre
    int w = 0, h = 0;          // client size
    bool inside = false;
    bool lmb = false, lmb_pressed = false, lmb_released = false, rmb_pressed = false;
    bool ctrl = false, shift = false, alt = false;
    float wheel = 0;           // notches this frame
    float dt = 0;              // seconds
};
struct Took {
    bool wheel = false;
    bool mouse = false;
};
Took OnFrame(const Frame& f);

// A key's down edge in level design (the game window's key messages). True = the tool used it (the LD action decoder skips it).
bool OnKeyEdge(int vk, bool ctrl, bool shift, bool alt, bool mouse_mode);

// Render thread (coords' present hook, after the LD bar): toggle button, column, brush wireframe, HUD.
void Draw(gizmo::Canvas& canvas);

// Level design went off or its owning link session went away.
void OnLdOff();
void OnOwnerLost();

}  // namespace jc3mod::features::sculpt3d_tool
