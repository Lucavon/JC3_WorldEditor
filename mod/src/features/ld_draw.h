#pragma once
// In-game gizmo drawing (docs/work-plans/ingame-gizmos.md §2.4): always on top (the 2-D primitive pass has no depth test), vector
// icons for the top bar, hit testing of the icons. Game-independent: it draws through a `Canvas` of two callbacks that
// coords.cpp's present hook fills in from its Painter.
#include "features/gizmo_math.h"

namespace jc3mod::gizmo {

// Where the pixels go. All coordinates are device pixels from the top-left. `tri` fills one triangle (rgba 0..1); the callback
// may draw it as given (the draw code already puts every triangle in the winding that coords.cpp's Rect() uses). `text` draws the
// 5x7 font with its top-left at (x, y) (may be null); `font_px` = device pixels per font pixel (a glyph cell is 6 x 7 font pixels).
struct Canvas {
    void* user = nullptr;
    void (*tri)(void* user, const float p[6], const float rgba[4]) = nullptr;
    void (*text)(void* user, float x, float y, const char* s, const float rgba[4]) = nullptr;
    float w = 1920, h = 1080;
    float font_px = 2;
    // Optional vector pens (S3D-G, the ui_hd path): when set, lines / polygons go here as such instead of as triangles (antialiased,
    // sharp); null = the triangle path above. Same device-pixel coordinates.
    void (*line)(void* user, float x0, float y0, float x1, float y1, float thick, const float rgba[4]) = nullptr;
    void (*poly)(void* user, const float* xy, int n, const float rgba[4]) = nullptr;
    // Optional: the width `text` really draws `s` with (device px), so label boxes fit a proportional font; null = 6 font px per character.
    float (*measure)(void* user, const char* s) = nullptr;
};

enum Button { kBtnInput = 0, kBtnMove, kBtnRotate, kBtnScale, kBtnSpace, kBtnSnap, kBtnCount, kBtnNone = -1 };

struct BarLayout {
    float x0, y0, x1, y1;       // the whole bar (background)
    float btn[kBtnCount][4];    // x0, y0, x1, y1 per button
    float size;                 // button edge
};
BarLayout MakeBarLayout(float w, float h);
// kBtnNone when the point is not on a button; BarContains is true over the whole bar (so a click on a gap is not a pick either).
int BarHit(const BarLayout& b, float x, float y);
bool BarContains(const BarLayout& b, float x, float y);
const char* ButtonHint(int button, bool mouse_mode, Space space, bool snap_on);

struct BarState {
    bool mouse_mode = false;   // false = fly (crosshair), true = mouse (arrow)
    Mode mode = Mode::Move;
    Space space = Space::World;
    bool snap_on = false;
    int hover = kBtnNone;
    bool mode_allowed[3] = {true, true, true};      // move / rotate / scale; false = icon greyed, reason on hover
    const char* mode_reason[3] = {nullptr, nullptr, nullptr};
    const char* label = nullptr;  // short name of the selection, drawn to the right of the bar
    const char* notice = nullptr; // a short message under the bar (under the hover hint when there is one); null / "" = none
};
void DrawBar(Canvas& c, const BarState& s);
// The sharp bar (S3D-G): a hook the DLL sets (ld_hd.cpp) that shows the bar on a ui_hd layer instead; true = it did, DrawBar then draws
// nothing. DrawBarPen draws the bar itself through any canvas (the hook's paint callback uses it with a vector canvas).
using BarHdHook = bool (*)(const BarState& s, float w, float h, float font_px);
void SetBarHdHook(BarHdHook hook);
void DrawBarPen(Canvas& c, const BarState& s);

// Draws the handles of `layout` (always on top). `hover` = the handle under the cursor, `active` = the one being dragged (then the
// others are hidden and an extended axis line is drawn); `readout` = the text next to the pivot while dragging (may be empty).
void DrawGizmo(Canvas& c, const Layout& layout, const HandleId& hover, const HandleId& active, const char* readout);

// Low level, exposed for the tests: a triangle in the winding the painter accepts (skips degenerate / non-finite ones).
void FillTri(Canvas& c, const float a[2], const float b[2], const float d[2], const float rgba[4]);

// The pen the bar and the gizmos draw with, for other always-on-top overlays (RL-6 road handles, live_roads_handles_math.h).
// Device pixels from the top-left, rgba 0..1. Label = text on the bar's dark background (top-left at x, y; nothing without a text
// callback); LabelWidth = its text width in pixels.
void PenLine(Canvas& c, float x0, float y0, float x1, float y1, float thick, const float rgba[4]);
// The same line with soft edges on the triangle path (a core and two fainter bands each side, ~1.2 px): no stair steps on a thin line
// that moves every frame (the 3D sculpt brush). With a vector pen (`line`) it is PenLine.
void PenLineSoft(Canvas& c, float x0, float y0, float x1, float y1, float thick, const float rgba[4]);
void PenRect(Canvas& c, float x0, float y0, float x1, float y1, const float rgba[4]);
void PenDisc(Canvas& c, float cx, float cy, float r, const float rgba[4], int segs = 20);
void PenRing(Canvas& c, float cx, float cy, float r, float thick, const float rgba[4], int segs = 24);
void PenLabel(Canvas& c, float x, float y, const char* s, const float rgba[4]);
float LabelWidth(const Canvas& c, const char* s);

}  // namespace jc3mod::gizmo
