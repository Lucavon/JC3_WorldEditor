// Sharp level design UI: see ld_hd.h.
#include "features/ld_hd.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

namespace jc3mod::features::ld_hd {
namespace {

ui_hd::Color C(const float rgba[4]) { return ui_hd::Color{rgba[0], rgba[1], rgba[2], rgba[3]}; }

void ALine(void* u, float x0, float y0, float x1, float y1, float thick, const float rgba[4]) {
    auto* a = static_cast<Adapter*>(u);
    const float s = a->hc->Scale();
    a->hc->Line((x0 - a->ox) / s, (y0 - a->oy) / s, (x1 - a->ox) / s, (y1 - a->oy) / s, C(rgba), thick / s);
}
void APoly(void* u, const float* xy, int n, const float rgba[4]) {
    auto* a = static_cast<Adapter*>(u);
    const float s = a->hc->Scale();
    float buf[2 * 64];
    n = std::min(n, 64);
    for (int i = 0; i < n; ++i) buf[2 * i] = (xy[2 * i] - a->ox) / s, buf[2 * i + 1] = (xy[2 * i + 1] - a->oy) / s;
    a->hc->Polygon(buf, n, C(rgba));
}
void ATri(void* u, const float p[6], const float rgba[4]) { APoly(u, p, 3, rgba); }
// The 5x7 label box (x, y = its top-left, 7 font pixels tall, 6 per character) gets the same text in Segoe UI, a little taller.
struct TextCtx {
    Adapter* a;
    float font_px;
};
TextCtx g_text;  // the canvas being painted (paint callbacks run one at a time on the render thread)
ui_hd::TextStyle LabelStyle(float h) {
    ui_hd::TextStyle st;
    st.size = h * 1.2f;  // Segoe's cap height ~0.7 em: capitals about as tall as the 5x7 glyphs, the line inside the label's box
    st.weight = 600;
    return st;
}
void AText(void* u, float x, float y, const char* str, const float rgba[4]) {
    auto* a = static_cast<Adapter*>(u);
    const float s = a->hc->Scale(), fp = g_text.font_px;
    const float h = 7.0f * fp / s, pad = 3.0f * fp / s;
    const ui_hd::TextStyle st = LabelStyle(h);
    const float w = a->hc->TextWidth(str, st);
    a->hc->Text(ui_hd::Box{(x - a->ox) / s, (y - a->oy) / s - pad, w + h * 2.0f, h + 2.0f * pad}, str, st, C(rgba));
}
// The label box's width (device px): what AText draws.
float AMeasure(void* u, const char* str) {
    auto* a = static_cast<Adapter*>(u);
    const float s = a->hc->Scale(), fp = g_text.font_px;
    return a->hc->TextWidth(str, LabelStyle(7.0f * fp / s)) * s;
}

// --- frame-scoped layers ------------------------------------------------------------------------------------------------------
std::mutex g_m;
std::vector<ui_hd::Layer*> g_layers;  // every layer ever touched
std::vector<ui_hd::Layer*> g_touched; // this frame

// --- the bar --------------------------------------------------------------------------------------------------------------
struct BarCopy {
    gizmo::BarState st;
    std::string label, notice, reason[3];
    float w = 0, h = 0, font_px = 2;
};
std::mutex g_barM;
BarCopy g_bar;     // g_barM: what the layer shows
uint64_t g_barSig = 0;
ui_hd::Layer* g_barLayer = nullptr;

uint64_t Mix(uint64_t h, uint64_t v) { return (h ^ v) * 1099511628211ull; }
uint64_t MixS(uint64_t h, const char* s) {
    for (; s && *s; ++s) h = Mix(h, static_cast<unsigned char>(*s));
    return Mix(h, 0xff);
}

void PaintBar(ui_hd::Canvas& hc) {
    BarCopy b;
    {
        std::lock_guard<std::mutex> l(g_barM);
        b = g_bar;
    }
    b.st.label = b.label.c_str(), b.st.notice = b.notice.c_str();
    for (int i = 0; i < 3; ++i) b.st.mode_reason[i] = b.reason[i].empty() ? nullptr : b.reason[i].c_str();
    hc.Clear();
    Adapter a{&hc, 0, 0};
    gizmo::Canvas c = MakeCanvas(&a, b.w, b.h, b.font_px);
    gizmo::DrawBarPen(c, b.st);
}

bool BarHook(const gizmo::BarState& st, float w, float h, float font_px) {
    if (!ui_hd::Ready()) return false;
    if (!g_barLayer) {
        g_barLayer = ui_hd::CreateLayer("ld_bar");
        g_barLayer->SetPaint(&PaintBar);
        g_barLayer->SetZ(5);
    }
    // the strip at the top of the screen: the bar, its label on the right, the hint / notice lines under it
    const gizmo::BarLayout bl = gizmo::MakeBarLayout(w, h);
    const float s = ui_hd::Scale() > 0 ? ui_hd::Scale() : h / 1080.0f;
    const float strip_h = bl.y1 + 24.0f * font_px;
    uint64_t sig = 1469598103934665603ull;
    sig = Mix(sig, static_cast<uint64_t>(w)), sig = Mix(sig, static_cast<uint64_t>(h)), sig = Mix(sig, static_cast<uint64_t>(font_px * 16));
    sig = Mix(sig, st.mouse_mode), sig = Mix(sig, static_cast<uint64_t>(st.mode)), sig = Mix(sig, static_cast<uint64_t>(st.space)), sig = Mix(sig, st.snap_on);
    sig = Mix(sig, static_cast<uint64_t>(st.hover + 2));
    for (int i = 0; i < 3; ++i) sig = Mix(sig, st.mode_allowed[i]), sig = MixS(sig, st.mode_reason[i]);
    sig = MixS(sig, st.label), sig = MixS(sig, st.notice);
    {
        std::lock_guard<std::mutex> l(g_barM);
        if (sig != g_barSig) {
            g_barSig = sig;
            g_bar.st = st;
            g_bar.label = st.label ? st.label : "", g_bar.notice = st.notice ? st.notice : "";
            for (int i = 0; i < 3; ++i) g_bar.reason[i] = st.mode_reason[i] ? st.mode_reason[i] : "";
            g_bar.w = w, g_bar.h = h, g_bar.font_px = font_px;
            g_barLayer->SetSize(w / s, strip_h / s);
            g_barLayer->SetAnchor(ui_hd::Anchor::TopLeft, 0, 0);
            g_barLayer->Invalidate();
        }
    }
    Touch(g_barLayer);
    return true;
}

}  // namespace

gizmo::Canvas MakeCanvas(Adapter* a, float screen_w, float screen_h, float font_px) {
    gizmo::Canvas c;
    c.user = a;
    c.tri = &ATri;
    c.text = &AText;
    c.line = &ALine;
    c.poly = &APoly;
    c.measure = &AMeasure;
    c.w = screen_w, c.h = screen_h, c.font_px = font_px;
    g_text = TextCtx{a, font_px};
    return c;
}

void Touch(ui_hd::Layer* layer) {
    if (!layer) return;
    std::lock_guard<std::mutex> l(g_m);
    if (std::find(g_layers.begin(), g_layers.end(), layer) == g_layers.end()) g_layers.push_back(layer);
    if (std::find(g_touched.begin(), g_touched.end(), layer) == g_touched.end()) g_touched.push_back(layer);
    layer->SetVisible(true);
}

void AfterFrame() {
    std::lock_guard<std::mutex> l(g_m);
    for (ui_hd::Layer* L : g_layers) {
        if (std::find(g_touched.begin(), g_touched.end(), L) == g_touched.end() && L->Visible()) L->SetVisible(false);
    }
    g_touched.clear();
}

void Install() { gizmo::SetBarHdHook(&BarHook); }

}  // namespace jc3mod::features::ld_hd
