// Offline test of the pure parts of ui_hd (features/ui_hd_math.h): palette, boxes and layout helpers, scale, anchors, NDC, hit map, UTF-8.
#include <cmath>
#include <cstdio>

#include "features/ui_hd_math.h"

namespace ui = jc3mod::ui_hd;

namespace {
int g_failed = 0;
void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}
bool Near(float a, float b, float e = 1e-4f) { return std::fabs(a - b) <= e; }
}  // namespace

int main() {
    {
        const ui::Color c = ui::Rgb(0x4fa3ff, 0.5f);
        Check(Near(c.r, 0x4f / 255.0f) && Near(c.g, 0xa3 / 255.0f) && Near(c.b, 1.0f) && Near(c.a, 0.5f), "Rgb: 0x4fa3ff = the editor's accent");
        Check(Near(ui::tok::bg.r, 0x1e / 255.0f) && Near(ui::tok::live.b, 1.0f), "tokens");
        Check(ui::WithAlpha(ui::tok::text, 0.25f).a == 0.25f, "WithAlpha");
    }
    {
        ui::Box b{10, 20, 100, 50};
        Check(b.Contains(10, 20) && b.Contains(109.9f, 69.9f) && !b.Contains(110, 30) && !b.Contains(50, 70), "Contains is half open");
        const ui::Box in = ui::Inset(b, 4);
        Check(Near(in.x, 14) && Near(in.w, 92) && Near(in.h, 42), "Inset");
        ui::Box r = b;
        const ui::Box top = ui::CutTop(&r, 12, 2);
        Check(Near(top.h, 12) && Near(r.y, 34) && Near(r.h, 36), "CutTop shrinks the rest (with a gap)");
        const ui::Box bot = ui::CutBottom(&r, 10);
        Check(Near(bot.y, 60) && Near(r.h, 26), "CutBottom");
        const ui::Box left = ui::CutLeft(&r, 30, 5), right = ui::CutRight(&r, 20);
        Check(Near(left.w, 30) && Near(right.x, 90) && Near(r.x, 45) && Near(r.w, 45), "CutLeft / CutRight");
        const ui::Box big = ui::CutTop(&r, 1000);
        Check(Near(big.h, 26) && Near(r.h, 0), "a cut larger than the box takes it all, never negative");
        const ui::Box row = ui::Row(b, 1, 3, 5);
        Check(Near(row.h, 40.0f / 3.0f) && Near(row.y, 20 + 40.0f / 3.0f + 5), "Row 1 of 3");
        const ui::Box col = ui::Column(b, 2, 4, 0);
        Check(Near(col.x, 60) && Near(col.w, 25), "Column 2 of 4");
        const ui::Box c = ui::Centered(b, 20, 10);
        Check(Near(c.x, 50) && Near(c.y, 40), "Centered");
    }
    {
        Check(Near(ui::UiScale(1080), 1) && Near(ui::UiScale(2160), 2) && Near(ui::UiScale(540), 0.5f) && Near(ui::UiScale(100), 0.5f) && Near(ui::UiScale(9000), 4), "UiScale: 1080p = 1, clamped");
        Check(Near(ui::UiScale(1080, 1.25f), 1.25f) && Near(ui::UiScale(1080, 0), 1), "user factor; 0 = default");
        Check(ui::TexSize(100.2f, 1.5f) == 151 && ui::TexSize(0, 1) == 1 && ui::TexSize(1e6f, 1) == 8192, "TexSize: rounded up, at least 1, capped");
    }
    {
        float x, y;
        ui::Place(ui::Anchor::BottomCenter, 1920, 1080, 400, 60, 0, -10, &x, &y);
        Check(Near(x, 760) && Near(y, 1010), "BottomCenter with an offset");
        ui::Place(ui::Anchor::TopLeft, 1920, 1080, 400, 60, 24, 100, &x, &y);
        Check(Near(x, 24) && Near(y, 100), "TopLeft");
        ui::Place(ui::Anchor::Center, 1921, 1081, 400, 60, 0, 0, &x, &y);
        Check(x == std::floor(x) && y == std::floor(y), "whole pixels");
        ui::Place(ui::Anchor::BottomRight, 1920, 1080, 100, 50, -5, -5, &x, &y);
        Check(Near(x, 1815) && Near(y, 1025), "BottomRight");
    }
    {
        float n[4];
        ui::Ndc(0, 0, 1920, 1080, 1920, 1080, n);
        Check(Near(n[0], -1) && Near(n[1], 1) && Near(n[2], 1) && Near(n[3], -1), "the whole screen = the whole NDC square");
        ui::Ndc(960, 540, 960, 540, 1920, 1080, n);
        Check(Near(n[0], 0) && Near(n[1], 0) && Near(n[2], 1) && Near(n[3], -1), "the bottom-right quarter");
    }
    {
        ui::HitMap h;
        h.Add(1, ui::Box{0, 0, 100, 100});
        h.Add(2, ui::Box{20, 20, 30, 30});
        Check(h.At(30, 30) == 2 && h.At(5, 5) == 1 && h.At(200, 5) == -1, "the later box (on top) wins; outside = -1");
        ui::Box f;
        Check(h.Find(2, &f) && Near(f.x, 20) && !h.Find(9, &f), "Find");
        h.Clear();
        Check(h.At(30, 30) == -1 && h.Size() == 0, "Clear");
    }
    {
        const std::u16string a = ui::Utf16("Aä€😀");
        Check(a.size() == 5 && a[0] == u'A' && a[1] == 0xE4 && a[2] == 0x20AC && a[3] == 0xD83D && a[4] == 0xDE00, "UTF-8 -> UTF-16: 1, 2, 3 and 4 byte sequences");
        const std::u16string bad = ui::Utf16(std::string("a\xFF") + "b");
        Check(bad.size() == 3 && bad[1] == 0xFFFD, "an invalid byte becomes U+FFFD");
        Check(ui::Utf16("").empty(), "empty");
    }
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASS", g_failed);
    return g_failed ? 1 : 0;
}
