#pragma once
// The Paint tool of the in-game sculpt mode (key P; docs/sculpt3d.md "Paint in the game"). It moves no rock: the game measures (the point under the
// brush, its slope, a roof over it) and draws (the list of layers, the ring, the dots of a fresh stroke); the editor paints the project's paint layers
// with the brush of its map (godot/editor/core/game_paint.gd, which has the messages of both sides) and the ground follows like after any paint.
// sculpt3d_tool owns the mode, the brush size, the cursor and the canvas, and calls this.
//
// Commands (from the editor): s3d paint layers ACTIVE ID|NAME|RRGGBB ... , blocked KIND LABEL TEXT | blocked - , refused N TEXT, shown N, say TEXT
// (LABEL, TEXT of `blocked`, ACTIVE, ID and NAME percent-encoded).
#include <functional>
#include <string>
#include <vector>

#include "features/sculpt3d_paint_math.h"

namespace jc3mod::features::sculpt3d_paint {

using Cast = std::function<s3d::RockHit(s3d::V3 o, s3d::V3 d)>;  // the kernel's rock along a ray

struct Tick {  // one tick of the sculpt worker with the Paint tool
    bool valid = false;  // the cursor is on something
    s3d::V3 p, n{0, 1, 0};
    bool lmb = false, pressed = false;  // held, went down with this tick
    bool erase = false;
    float radius = 12, strength = 1;
    s3d::Falloff falloff = s3d::Falloff::kSmooth;
    double now = 0;  // s
};
// Worker: starts, draws on and ends the stroke, or tells the editor where the brush is. Returns what the user has to know ("" = nothing).
std::string OnTick(const Tick& t, const Cast& cast);
bool Drawing();  // a stroke is drawn (any thread)
void EndNow();   // worker: sculpt mode ended meanwhile

// Any thread. A key of the Paint tool (Q, Shift+Q, I, L): true = used, *note = what to say. `at` = the point under the brush (null: none).
bool OnKey(int vk, bool shift, const s3d::V3* at, std::string* note);
void Pick(int row);  // a click on a row of the list
void OnOwnerLost();  // the editor went away

struct Dots {
    float rgb[3];
    std::vector<s3d::V3> at;
};
struct View {  // for the drawing
    bool linked = false;  // the editor sent its layers
    std::vector<s3d::PaintRow> rows;
    int active = -1;
    s3d::PaintBlocked blocked;
    std::vector<Dots> dots;
};
View Look(bool with_dots);
std::string StateJson();

// `s3d paint ...`: *say / *warn = a text for the HUD.
std::string Handle(const std::vector<std::string>& a, std::string* say, std::string* warn);

}  // namespace jc3mod::features::sculpt3d_paint
