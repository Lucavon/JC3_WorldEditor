#pragma once
// ui_hd (S3D-P, docs/ui-hd.md): sharp, high-resolution in-game UI for the DLL's tools, made with the OS's own frameworks (no download):
// DirectWrite for text (Segoe UI), Direct2D for rectangles / lines / shadows, WIC for images (the editor's PNG thumbnails at full
// resolution). A tool makes a Layer, gives it a paint callback and a place on the screen; ui_hd paints the layer into its own BGRA texture
// whenever it is invalid (never per frame), and draws every visible layer as a screen-space textured quad in the present hook, under the
// engine's context mutex, restoring every state it touches.
//
//   static Layer* panel = ui_hd::CreateLayer("my_panel");
//   panel->SetSize(360, 600);                              // logical pixels = 1080p pixels (scaled with the window's height)
//   panel->SetAnchor(Anchor::TopLeft, 24, 120);            // device pixels from the anchor
//   panel->SetPaint([](Canvas& c) {                        // render thread; hold your own lock inside if you need it
//       c.Fill(Box{0, 0, 360, 600}, tok::panel, 6);
//       c.Text(Box{12, 8, 336, 24}, "Hello", TextStyle{16, 600}, tok::text);
//       c.Hit(1, Box{12, 8, 336, 24});                     // a hit rectangle, answered later by panel->HitAt(screen x, y)
//   });
//   panel->SetVisible(true);  ...  panel->Invalidate();    // when the content changed
//
// If ui_hd cannot start (no D3D11 device, a missing system DLL ...), Ready() stays false and Status() says why: tools then fall back to their
// old 5x7 canvas path. Everything here is for the render thread (OnPresent, paint callbacks) except the Layer setters, which any thread may call.
#include <functional>
#include <string>
#include <vector>

#include "features/ui_hd_math.h"

namespace jc3mod::features::ui_hd {

namespace um = jc3mod::ui_hd;
using um::Anchor;
using um::Box;
using um::Color;
using um::WithAlpha;
using um::Rgb;
using um::Inset;
using um::CutTop;
using um::CutBottom;
using um::CutLeft;
using um::CutRight;
using um::Row;
using um::Column;
using um::Centered;
namespace tok = um::tok;

struct TextStyle {
    float size = 14;     // logical px (the editor's body text is 14)
    int weight = 400;    // 400 regular, 600 semibold, 700 bold
    bool italic = false;
    bool mono = false;   // a monospaced face (Cascadia Mono / Consolas)
};
enum class Align { Left, Center, Right };

struct CanvasImpl;
// What a paint callback draws with. Coordinates are logical pixels of the layer (top-left origin); sizes scale with the window.
class Canvas {
public:
    explicit Canvas(CanvasImpl* p) : p_(p) {}
    float Scale() const;  // device pixels per logical pixel
    void Clear();         // transparent
    void Fill(const Box& b, Color c, float radius = 0);
    void Stroke(const Box& b, Color c, float width = 1, float radius = 0);
    void Line(float x0, float y0, float x1, float y1, Color c, float width = 1);
    void Disc(float cx, float cy, float r, Color c);
    void Ring(float cx, float cy, float r, Color c, float width = 1);
    // S3D-G: a filled polygon and a polyline (n points as x0, y0, x1, y1, ...; logical px), antialiased (vector icons, arrow heads).
    void Polygon(const float* xy, int n, Color c);
    void Polyline(const float* xy, int n, Color c, float width = 1, bool closed = false);
    // A soft drop shadow under a rounded box (layered translucent rounds; paint it before the box).
    void Shadow(const Box& b, float radius, float spread, Color c);
    // One line of text clipped to the box, vertically centred, ellipsis when it does not fit.
    void Text(const Box& b, const std::string& utf8, const TextStyle& s, Color c, Align a = Align::Left);
    float TextWidth(const std::string& utf8, const TextStyle& s);  // logical px
    // A PNG / JPEG file (WIC), fitted into the box keeping its aspect ratio, resampled with a high-quality filter to the exact device size,
    // optionally with rounded corners. A file that is still loading draws nothing and repaints the layer on the next frame; a missing one is skipped.
    void Image(const std::string& path, const Box& b, float opacity = 1, float radius = 0);
    void Hit(int id, const Box& b);  // a hit rectangle: later ones are on top

private:
    CanvasImpl* p_;
};

struct LayerImpl;
class Layer {
public:
    explicit Layer(LayerImpl* p) : p_(p) {}
    void SetSize(float w, float h);                          // logical px; changing it repaints
    void SetAnchor(Anchor a, float dx = 0, float dy = 0);    // where the layer sits on the screen (device pixels from the anchor)
    void SetZ(int z);                                        // drawing order, higher on top (default 0; equal = creation order)
    void SetVisible(bool v);
    bool Visible() const;
    void SetOpacity(float a);                                // 0..1 at draw time (no repaint)
    void SetPaint(std::function<void(Canvas&)> fn);
    void Invalidate();                                       // repaint on the next frame
    // Hit testing on the layer's last painted content: the id of the topmost hit rectangle under a screen point (device pixels), -1 for none.
    int HitAt(float screen_x, float screen_y) const;
    bool Contains(float screen_x, float screen_y) const;     // is the point on the layer's box (any pixel, visible layers only)
    Box ScreenBox() const;                                   // device pixels, as of the last frame
    bool FindHit(int id, Box* screen_box) const;             // the screen box (device pixels) of a hit rectangle painted last, false when none (tests)
    int PaintCount() const;                                  // how often it was painted (tests, status)

private:
    LayerImpl* p_;
};

// A layer for the life of the process (layers are never destroyed; a hidden one costs nothing).
Layer* CreateLayer(const char* name);

bool Ready();              // the frameworks started and a frame was drawn
const char* Status();      // "ok" or why not
float Scale();             // the UI scale of the last frame (1 = 1080p)
bool Enabled();            // [ui_hd] enabled

// The engine's present hook (coords.cpp) calls this every frame with the HDevice: paints invalid layers, draws the visible ones.
void OnPresent(void* hdevice);

// `uihd status | demo on|off [IMAGE_PNG] | repaint | fallback on|off` (fallback: Ready() reports false, the tools draw their old 5x7 UI)
bool Handles(const std::vector<std::string>& a);
std::string Handle(const std::vector<std::string>& a);

}  // namespace jc3mod::features::ui_hd
