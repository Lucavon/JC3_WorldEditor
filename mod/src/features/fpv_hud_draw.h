#pragma once
// FPV HUD renderer (docs/research/FPV_drones.md §5): everything is drawn through a `Canvas` of two callbacks, so it is game-independent
// (coords.cpp's present hook fills the canvas in from its Painter; tests/fpv_hud_test.cpp from a recorder).
#include "features/fpv_state.h"

namespace jc3mod::fpv_hud {

// All coordinates are device pixels from the top-left. `tri` fills one triangle (already in the winding coords.cpp's Rect() uses).
// `text` draws the 5x7 font with its top-left at (x, y); `px` = device pixels per font pixel (a glyph cell is 6 x 7 font pixels).
struct Canvas {
    void* user = nullptr;
    void (*tri)(void* user, const float p[6], const float rgba[4]) = nullptr;
    void (*text)(void* user, float x, float y, const char* s, const float rgba[4], float px) = nullptr;
    float w = 1920, h = 1080;
};

struct DrawStats {
    int tris = 0, texts = 0;
};

// Draws the whole HUD for `s` at time `t` seconds (blink, scanlines and noise animate with it). Non-finite state fields are
// treated as 0 / unknown. No-op without `c.tri`.
DrawStats DrawHud(const Canvas& c, const features::fpv::State& s, double t);

}  // namespace jc3mod::fpv_hud
