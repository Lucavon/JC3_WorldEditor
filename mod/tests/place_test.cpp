// Offline test of the in-game placer's pure pieces (features/place_tool_math.h): the search box, the link text format, the orientation
// maths against the editor's (transforms.gd rot3), align-to-normal, snapping, the box ghost, scatter and the panel layout.
// Exit 0 = all checks passed.
#include <cmath>
#include <cstdio>
#include <string>

#include "features/place_tool_math.h"

namespace pl = jc3mod::place;

namespace {
int g_failed = 0;
void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}
bool Near(float a, float b, float eps = 1e-4f) { return std::fabs(a - b) <= eps; }
}  // namespace

int main() {
    // --- search box ---------------------------------------------------------------------------------------------------------
    {
        pl::TextField t;
        Check(t.Key('S', false, false) && t.Key('A', false, false) && t.Key('N', false, false) && t.s == "san", "letters append, lower case");
        Check(t.Key(pl::kVkSpace, false, false) && !t.Key(pl::kVkSpace, false, false) && t.s == "san ", "one blank, never two");
        Check(t.Key('2', false, false) && t.s == "san 2", "digits");
        Check(t.Key(0xBD, true, false) && t.s == "san 2_", "shift + minus = underscore");
        Check(t.Key(pl::kVkBack, false, false) && t.s == "san 2", "backspace");
        Check(t.Key(pl::kVkBack, false, true) && t.s.empty() && !t.Key(pl::kVkBack, false, false), "ctrl+backspace clears; empty: no change");
        Check(!t.Key(pl::kVkSpace, false, false), "no leading blank");
        Check(!t.Key(0x70, false, false) && !t.Key(0x25, false, false), "F1 / arrows are no text");
        for (int i = 0; i < 60; ++i) t.Key('X', false, false);
        Check(t.s.size() == pl::TextField::kMax, "length capped");
    }
    // --- percent text ---------------------------------------------------------------------------------------------------------
    {
        const std::string s = "Sand bags | 50% 'x'";
        const std::string e = pl::Enc(s);
        Check(e.find(' ') == std::string::npos && e.find('|') == std::string::npos, "Enc leaves no blank and no bar");
        Check(pl::Dec(e) == s, "Dec(Enc(s)) = s");
        Check(pl::Dec("%zz%4") == "%zz%4" && pl::Dec("a%") == "a%", "a bad escape stays as it is");
        Check(pl::Enc("models/a_b-c.lod") == "models/a_b-c.lod", "path characters stay");
    }
    // --- the line of a road being drawn ------------------------------------------------------------------------------------------
    {
        std::vector<pl::LinePoint> v;
        Check(pl::ParseLine({"place", "line"}, 2, &v) && v.empty(), "no points = no line");
        Check(pl::ParseLine({"place", "line", "10", "1024.5", "-20", "110", "1030", "-20"}, 2, &v) && v.size() == 2 && Near(v[1].p[0], 110) && Near(v[0].p[2], -20), "two points");
        Check(!pl::ParseLine({"place", "line", "10", "20"}, 2, &v) && !pl::ParseLine({"place", "line", "10", "x", "20"}, 2, &v) && v.size() == 2, "half a point or no number: refused, the line stays");
        const float next[3] = {110, 1050, 80}, last[3] = {110.5f, 1000, -20}, first[3] = {12, 1024, -18};
        Check(Near(pl::LineLength(v, next), 200.0f) && Near(pl::LineLength({}, next), 0.0f), "its length on to the cursor, seen from above");
        Check(std::string(pl::LineClick({}, next)) == "click the first point" && std::string(pl::LineClick(v, next)) == "click the next point", "what a click does");
        Check(std::string(pl::LineClick(v, last)) == "click to finish" && std::string(pl::LineClick(v, first)) == "click the next point", "on the last point: the end; two points make no loop");
        v.push_back({{60, 1024, 60}});
        Check(std::string(pl::LineClick(v, first)) == "click to close the loop", "on the first of three: the loop");
        pl::Entry e;
        Check(pl::ParseEntry("road:Asphalt%202%20Lanes|Asphalt|roads|0|-|-|-|road", &e) && e.kind == "road" && e.key == "road:Asphalt 2 Lanes", "an entry of kind road");
    }
    // --- entries --------------------------------------------------------------------------------------------------------------
    {
        std::string thumb = "2x2:";
        for (int i = 0; i < 4; ++i) thumb += i == 3 ? "00000000" : "FF8000FF";
        pl::Entry e;
        const std::string tok = "models/x/a.lod|Sand%20bags|x/y|47949|-1,0,-2,1,2,2|" + thumb;
        Check(pl::ParseEntry(tok, &e), "entry parses");
        Check(e.key == "models/x/a.lod" && e.label == "Sand bags" && e.cat == "x/y" && e.n == 47949, "entry fields");
        Check(e.has_box && Near(e.box[1], 0) && Near(e.box[5], 2), "entry box");
        Check(e.tw == 2 && e.th == 2 && e.rgba.size() == 16 && e.rgba[0] == 0xFF && e.rgba[1] == 0x80 && e.rgba[15] == 0, "entry thumbnail cells");
        Check(pl::ParseEntry("k|l|c|3|-|-", &e) && !e.has_box && e.tw == 0, "box and thumbnail may be absent");
        Check(pl::ParseEntry("k|l|c|3", &e), "four fields are enough");
        Check(pl::ParseEntry("k|l|c|3|-|-|C:/a%20b/p.png", &e) && e.png == "C:/a b/p.png" && e.tw == 0, "the png path (percent-decoded)");
        Check(pl::ParseEntry("k|l|c|3|-|-|-", &e) && e.png.empty() && e.kind == "prop", "png '-' = none; kind defaults to prop");
        Check(pl::ParseEntry("prefab:h|House|prefabs|0|-|-|-|prefab", &e) && e.kind == "prefab" && e.key == "prefab:h", "an entry of kind prefab");
        Check(pl::ParseEntry("cat:a%2Fb|Military|1%2C557%20models|0|-|-|-|cat", &e) && e.kind == "cat" && e.cat == "1,557 models", "a category row");
        Check(!pl::ParseEntry("k|l", &e) && !pl::ParseEntry("|l|c|3", &e), "too short / no key: refused");
        Check(pl::ParseEntry("k|l|c|3|-|2x2:ff", &e) && e.tw == 0, "a wrong thumbnail length is dropped, the entry stays");
        Check(pl::ParseEntry("k|l|c|3|1,1,1,0,0,0|-", &e) && !e.has_box, "an inverted box is dropped");
    }
    // --- orientation against transforms.gd rot3 ---------------------------------------------------------------------------------
    {
        float r[9];
        pl::Rot3Rows({90, 0, 0}, r);
        Check(Near(r[0], 0) && Near(r[2], -1) && Near(r[4], 1), "yaw 90: +X points to -Z (north)");
        pl::Rot3Rows({0, 30, 0}, r);  // tilt raises the +X end
        Check(Near(r[1], 0.5f) && Near(r[0], std::cos(30 * pl::kDeg)), "tilt 30 raises local +X");
        pl::Rot3Rows({0, 0, 30}, r);  // roll turns +Y towards +Z
        Check(Near(r[5], 0.5f) && Near(r[4], std::cos(30 * pl::kDeg)), "roll 30 turns up towards +Z");
        pl::Rot3Rows({33, 12, -7}, r);
        bool ortho = true;
        for (int i = 0; i < 3; ++i) {
            for (int j = 0; j < 3; ++j) {
                const float d = r[i * 3] * r[j * 3] + r[i * 3 + 1] * r[j * 3 + 1] + r[i * 3 + 2] * r[j * 3 + 2];
                ortho = ortho && Near(d, i == j ? 1.0f : 0.0f, 1e-4f);
            }
        }
        Check(ortho, "rows stay orthonormal");
        // a reference value computed from the editor's formula by hand: yaw 90, tilt 0, roll 90 -> up = rotate +Z... roll 90 sends +Y to +Z, yaw 90 sends +Z to +X
        pl::Rot3Rows({90, 0, 90}, r);
        Check(Near(r[3], 1) && Near(r[4], 0) && Near(r[5], 0), "yaw 90 + roll 90: up = +X");
    }
    // --- align to normal ------------------------------------------------------------------------------------------------------
    {
        pl::Euler e;
        const float flat[3] = {0, 1, 0};
        Check(pl::AlignToNormal(flat, 40, 60, &e) && Near(e.tilt, 0) && Near(e.roll, 0) && Near(e.yaw, 40), "flat ground: no tilt, yaw kept");
        bool all = true;
        const float yaws[] = {0, 33, 90, 200, 355};
        const float ns[][3] = {{0.3f, 0.9f, 0.1f}, {-0.4f, 0.8f, 0.3f}, {0.0f, 0.95f, -0.3f}, {0.5f, 0.7f, 0.5f}};
        for (float y : yaws) {
            for (const auto& nn : ns) {
                float n[3] = {nn[0], nn[1], nn[2]};
                const float l = std::sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2]);
                for (float& v : n) v /= l;
                all = all && pl::AlignToNormal(n, y, 90, &e);
                float r[9];
                pl::Rot3Rows(e, r);
                all = all && Near(r[3], n[0], 2e-4f) && Near(r[4], n[1], 2e-4f) && Near(r[5], n[2], 2e-4f);
            }
        }
        Check(all, "the model's up axis lands on the normal for every yaw (exact)");
        const float steep[3] = {0.9f, 0.3f, 0.0f};  // a 72 degree slope
        float n2[3] = {steep[0], steep[1], steep[2]};
        const float l2 = std::sqrt(n2[0] * n2[0] + n2[1] * n2[1]);
        n2[0] /= l2, n2[1] /= l2;
        pl::AlignToNormal(n2, 0, 45, &e);
        float r[9];
        pl::Rot3Rows(e, r);
        Check(Near(std::acos(r[4]) * pl::kRad, 45.0f, 0.1f), "a steep face is limited to max tilt (45)");
        const float wall[3] = {1, 0, 0}, down[3] = {0, -1, 0}, nan[3] = {NAN, 1, 0};
        Check(!pl::AlignToNormal(wall, 10, 60, &e) && e.tilt == 0 && e.roll == 0, "a vertical wall: stays upright");
        Check(!pl::AlignToNormal(down, 10, 60, &e) && !pl::AlignToNormal(nan, 10, 60, &e), "downward / NaN normal refused");
    }
    // --- pose, origin lift, box -----------------------------------------------------------------------------------------------
    {
        pl::Entry en;
        pl::ParseEntry("k|l|c|1|-1,-0.5,-2,1,2.5,2|-", &en);
        const float hit[3] = {10, 20, 30};
        float o[3];
        pl::OriginForHit(en, {0, 0, 0}, hit, o);
        Check(Near(o[0], 10) && Near(o[1], 20.5f) && Near(o[2], 30), "origin lifted so the box bottom rests on the surface");
        pl::OriginForHit(en, {0, 90, 0}, hit, o);  // tilted 90: up is -X? tilt 90 raises +X, so up points to -X... the lift follows the model's up
        float r[9];
        pl::Rot3Rows({0, 90, 0}, r);
        Check(Near(o[0], 10 + r[3] * 0.5f) && Near(o[1], 20 + r[4] * 0.5f), "the lift follows the tilted up axis");
        pl::Entry nb;
        pl::ParseEntry("k|l|c|1", &nb);
        pl::OriginForHit(nb, {0, 0, 0}, hit, o);
        Check(Near(o[1], 20), "no box: no lift");
        float m[16];
        pl::PoseMatrix({90, 0, 0}, hit, m);
        Check(Near(m[12], 10) && Near(m[15], 1) && Near(m[2], -1), "pose matrix: rows = axes, row 3 = position");
        float c[8][3];
        pl::BoxCorners(en.box, m, c);
        float lo = 1e9f, hi = -1e9f;
        for (auto& p : c) lo = std::min(lo, p[1]), hi = std::max(hi, p[1]);
        Check(Near(lo, 19.5f) && Near(hi, 22.5f), "corners: y range of the box");
        bool edges_ok = true;
        for (auto& e : pl::kBoxEdges) {
            int diff = e[0] ^ e[1];
            edges_ok = edges_ok && (diff == 1 || diff == 2 || diff == 4);
        }
        Check(edges_ok, "the 12 edges join corners that differ in one axis");
        float b[6];
        pl::DefaultBox(b);
        Check(b[1] == 0 && b[4] == 1, "default box stands on its origin");
    }
    // --- snapping, facing -------------------------------------------------------------------------------------------------------
    {
        Check(Near(pl::SnapTo(2.4f, 1.0f), 2.0f) && Near(pl::SnapTo(2.6f, 1.0f), 3.0f) && Near(pl::SnapTo(7.0f, 0), 7.0f), "SnapTo");
        Check(Near(pl::SnapTo(100.0f, 15.0f), 105.0f) || Near(pl::SnapTo(100.0f, 15.0f), 90.0f), "angle snap");
        Check(Near(pl::Wrap360(-30), 330) && Near(pl::Wrap360(725), 5), "Wrap360");
        Check(Near(pl::YawFacing(1, 0), 0) && Near(pl::YawFacing(0, -1), 90) && Near(pl::YawFacing(-1, 0), 180), "YawFacing: +X 0, north 90, west 180");
        float r[9];
        pl::Rot3Rows({pl::YawFacing(0.6f, 0.8f), 0, 0}, r);
        Check(Near(r[0], 0.6f) && Near(r[2], 0.8f), "a model turned by YawFacing looks the way asked");
    }
    // --- scatter ----------------------------------------------------------------------------------------------------------------
    {
        pl::Rng g(7);
        pl::Rng g2(7);
        bool in = true, same = true;
        float sx = 0, sz = 0;
        for (int i = 0; i < 2000; ++i) {
            float dx, dz, ex, ez;
            pl::DiscPoint(g, 5.0f, &dx, &dz);
            pl::DiscPoint(g2, 5.0f, &ex, &ez);
            in = in && dx * dx + dz * dz <= 25.001f;
            same = same && dx == ex && dz == ez;
            sx += dx, sz += dz;
        }
        Check(in, "scatter points stay in the disc");
        Check(same, "same seed, same scatter (deterministic)");
        Check(std::fabs(sx / 2000) < 0.3f && std::fabs(sz / 2000) < 0.3f, "scatter is centred");
        pl::Rng z(0);
        Check(z.Next() != 0, "a zero seed still runs");
    }
    // --- panel layout ----------------------------------------------------------------------------------------------------------------
    {
        const pl::PanelLayout L = pl::MakePanelLayout(1920, 1080, 2.0f);
        Check(L.rows >= 3 && L.rows <= pl::kMaxRows, "row count in range");
        Check(L.y1 < 1080 && L.x1 < 1920 && L.x1 > L.x0 && L.y1 > L.y0, "panel is on screen");
        bool inside = true;
        for (int i = 0; i < L.rows; ++i) inside = inside && L.row[i][0] >= L.x0 && L.row[i][2] <= L.x1 && L.row[i][3] <= L.y1;
        Check(inside, "rows inside the panel");
        auto mid = [](const float r[4], float* x, float* y) { *x = (r[0] + r[2]) / 2, *y = (r[1] + r[3]) / 2; };
        float x, y;
        mid(L.close, &x, &y);
        Check(pl::PanelHitTest(L, x, y) == pl::kHitClose, "hit: close");
        mid(L.search, &x, &y);
        Check(pl::PanelHitTest(L, x, y) == pl::kHitSearch, "hit: search");
        mid(L.next, &x, &y);
        Check(pl::PanelHitTest(L, x, y) == pl::kHitNext, "hit: next page");
        mid(L.tab_recent, &x, &y);
        Check(pl::PanelHitTest(L, x, y) == pl::kHitRecent, "hit: recent tab");
        mid(L.row[2], &x, &y);
        Check(pl::PanelHitTest(L, x, y) == 2, "hit: row 2");
        Check(pl::PanelHitTest(L, L.x1 + 5, L.y0 + 5) == pl::kHitNone, "outside the panel: none");
        Check(pl::PanelHitTest(L, L.x0 + 1, L.y0 + 1) == pl::kHitPanel, "panel background: panel (the click is not a scene click)");
        const pl::PanelLayout S = pl::MakePanelLayout(800, 450, 1.0f);
        Check(S.y1 < 450 && S.rows >= 3, "small window: still fits");
    }
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASS", g_failed);
    return g_failed ? 1 : 0;
}
