#pragma once
// Sharp level design UI (S3D-G; the user wants no pixel fonts, docs/memories/jc3-ingame-ui-sharp.md): the level design icon bar and
// the tools that draw with gizmo::Canvas (ld_draw.h) on S3D-P's ui_hd layers (Direct2D / DirectWrite, docs/ui-hd.md). The drawing code
// stays the one in ld_draw.cpp / the tools: a gizmo::Canvas whose vector pens (line, poly, text) go to a ui_hd::Canvas.
//
// Frame-scoped layers: a tool shows a layer by calling Touch(layer) in the frame it wants it; AfterFrame (coords' present hook, every
// frame) hides every layer that was not touched since the last call, so a layer never outlives its mode (LD off, sculpt off, a menu).
#include "features/ld_draw.h"
#include "features/ui_hd.h"

namespace jc3mod::features::ld_hd {

// A gizmo::Canvas drawing onto `hc` (inside a ui_hd paint callback). Coordinates given to it are device pixels of the screen; the
// layer's top-left sits at device (ox, oy). font_px = device pixels per 5x7 font pixel (text sizes follow it).
struct Adapter {
    ui_hd::Canvas* hc = nullptr;
    float ox = 0, oy = 0;
};
gizmo::Canvas MakeCanvas(Adapter* a, float screen_w, float screen_h, float font_px);

void Touch(ui_hd::Layer* layer);
void AfterFrame();

// Sets ld_draw's bar hook (the LD icon bar on a ui_hd layer while ui_hd is ready). DllMain-safe.
void Install();

}  // namespace jc3mod::features::ld_hd
