#pragma once
// The Paint tool of the in-game sculpt mode (docs/sculpt3d.md "Paint in the game"): the game-independent pieces, checked by mod/tests/s3dg_test.cpp.
// The game measures and draws, the editor paints (godot/editor/core/game_paint.gd has the two sides' messages): the list of layers and its
// layout, the brush ring on the ground, the dots of a fresh stroke, the event texts. Nothing here touches Windows or the game.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "features/place_tool_math.h"
#include "features/sculpt3d_tool_math.h"

namespace jc3mod::s3d {

// --- the list of layers ----------------------------------------------------------------------------------------------------

// A row: a paint layer of the project, or a look that has none yet (id "+look": the first stroke makes the layer).
struct PaintRow {
    std::string id, name;
    float rgb[3] = {0.8f, 0.8f, 0.8f};
    bool New() const { return !id.empty() && id[0] == '+'; }
};
// "ID|NAME|RRGGBB", id and name percent-encoded (GamePaint.list_line).
inline bool ParsePaintRow(const std::string& tok, PaintRow* r) {
    const size_t a = tok.find('|'), b = a == std::string::npos ? a : tok.find('|', a + 1);
    if (b == std::string::npos || tok.size() - b - 1 != 6) return false;
    unsigned v = 0;
    for (size_t i = b + 1; i < tok.size(); ++i) {
        const int h = place::Hex1(tok[i]);
        if (h < 0) return false;
        v = v * 16 + static_cast<unsigned>(h);
    }
    r->id = place::Dec(tok.substr(0, a)), r->name = place::Dec(tok.substr(a + 1, b - a - 1));
    r->rgb[0] = ((v >> 16) & 255) / 255.0f, r->rgb[1] = ((v >> 8) & 255) / 255.0f, r->rgb[2] = (v & 255) / 255.0f;
    return !r->id.empty();
}
inline int PaintRowOf(const std::vector<PaintRow>& rows, const std::string& id) {
    for (size_t i = 0; i < rows.size(); ++i) {
        if (rows[i].id == id) return static_cast<int>(i);
    }
    return -1;
}
// Q / Shift+Q: the row after / before `active`, round and round. -1 = no rows.
inline int NextPaintRow(int count, int active, bool back) {
    if (count <= 0) return -1;
    if (active < 0) return back ? count - 1 : 0;
    return (active + (back ? count - 1 : 1)) % count;
}

// The list's lines on screen: the rows under their headings (row -1).
struct PaintLine {
    int row = -1;
    const char* head = "";
};
inline std::vector<PaintLine> PaintLines(const std::vector<PaintRow>& rows) {
    std::vector<PaintLine> out;
    for (int fresh = 0; fresh < 2; ++fresh) {
        bool any = false;
        for (size_t i = 0; i < rows.size(); ++i) {
            if (rows[i].New() != (fresh != 0)) continue;
            if (!any) out.push_back({-1, fresh ? "NEW LAYER" : "PAINT LAYERS (Q)"});
            any = true;
            out.push_back({static_cast<int>(i), ""});
        }
    }
    return out;
}
// The list right of the tool column, as high as that at most: longer lists show the part around the active row.
struct PaintBox {
    float x0 = 0, y0 = 0, x1 = 0, y1 = 0, line = 0;
    int first = 0, count = 0;  // of PaintLines
};
inline PaintBox MakePaintBox(const Column& c, const std::vector<PaintLine>& lines, int active) {
    PaintBox b;
    const float pad = std::round(c.size * 0.2f);
    b.line = std::max(20.0f, std::round(c.size * 0.72f));
    const int n = static_cast<int>(lines.size()), room = std::max(4, static_cast<int>((c.y1 - c.y0 - 2 * pad) / b.line));
    b.count = std::min(n, room);
    if (n > room) {
        int at = 0;
        for (int i = 0; i < n; ++i) {
            if (lines[static_cast<size_t>(i)].row == active && active >= 0) at = i;
        }
        b.first = std::min(std::max(at - room / 2, 0), n - room);
    }
    b.x0 = c.x1 + pad, b.y0 = c.y0, b.x1 = b.x0 + std::round(c.size * 7.5f), b.y1 = b.y0 + 2 * pad + static_cast<float>(b.count) * b.line;
    return b;
}
inline bool PaintBoxContains(const PaintBox& b, float x, float y) { return b.count > 0 && x >= b.x0 && x <= b.x1 && y >= b.y0 && y <= b.y1; }
// The top of the i-th shown line.
inline float PaintLineY(const PaintBox& b, int i) { return b.y0 + (b.y1 - b.y0 - static_cast<float>(b.count) * b.line) * 0.5f + static_cast<float>(i) * b.line; }
// The row under the cursor, -1 = none (a heading, outside).
inline int PaintHit(const PaintBox& b, const std::vector<PaintLine>& lines, float x, float y) {
    if (!PaintBoxContains(b, x, y)) return -1;
    const int i = static_cast<int>(std::floor((y - PaintLineY(b, 0)) / b.line));
    return i >= 0 && i < b.count ? lines[static_cast<size_t>(b.first + i)].row : -1;
}

// --- the brush on the ground -------------------------------------------------------------------------------------------------

// Paint works in columns (x, z): the brush is an upright cylinder, its ring lies where that meets the ground's plane at p. On a cliff that plane is
// taken less steep (63 degrees at most), so the ring stays an ellipse of some two radii up and down.
inline V3 OnGroundPlane(V3 p, V3 n, float dx, float dz) {
    constexpr float kLeast = 0.45f;
    const float up = n.y <= -kLeast ? n.y : std::max(n.y, kLeast);
    return {p.x + dx, p.y - (n.x * dx + n.z * dz) / up, p.z + dz};
}
inline void PaintRing(V3 p, V3 n, float r, int segs, std::vector<Seg>* out) {
    V3 last{};
    for (int i = 0; i <= segs; ++i) {
        const float a = 6.2831853f * static_cast<float>(i) / static_cast<float>(segs);
        const V3 q = OnGroundPlane(p, n, r * std::cos(a), r * std::sin(a));
        if (i) out->push_back({last, q});
        last = q;
    }
}

// --- what is sent ------------------------------------------------------------------------------------------------------------

struct PaintPoint {
    V3 p;
    float ny = 1;       // the surface's normal, y
    bool roof = false;  // rock over it: the build keeps that ground bare
};
// How far over the ground rock must begin to be a roof (m): the build's own number (tools/native/crates/core/src/solid.rs ROOF_GAP).
constexpr float kRoofGap = 1.5f;
inline std::string PaintPoints(const std::vector<PaintPoint>& pts) {
    std::string o = "[";
    char b[112];
    for (size_t i = 0; i < pts.size(); ++i) {
        snprintf(b, sizeof b, "%s[%.2f,%.2f,%.2f,%.3f,%d]", i ? "," : "", pts[i].p.x, pts[i].p.y, pts[i].p.z, pts[i].ny, pts[i].roof ? 1 : 0);
        o += b;
    }
    return o + "]";
}
inline std::string PaintEvent(const char* phase, const std::string& members) {
    return std::string("{\"ev\":\"s3d\",\"what\":\"paint\",\"phase\":\"") + phase + "\"" + (members.empty() ? "" : "," + members) + "}";
}

// --- the dots of a fresh stroke ------------------------------------------------------------------------------------------------
// The ground takes a moment to follow (sculpted rock a few seconds): until then the painted area shows as dots in the layer's colour, one per
// cell of a grid laid over the world, so dabs that overlap do not pile them up.
constexpr size_t kPaintDotsMax = 3000;
inline float DotStep(float radius) { return std::max(1.0f, radius * 0.25f); }
using DotCell = std::pair<int, int>;
// The cells of the brush circle at p that `seen` does not have yet (they go in).
inline std::vector<DotCell> FreshCells(V3 p, float radius, std::set<DotCell>* seen) {
    std::vector<DotCell> out;
    const float s = DotStep(radius), r2 = radius * radius;
    for (int x = static_cast<int>(std::ceil((p.x - radius) / s)); static_cast<float>(x) * s <= p.x + radius; ++x) {
        for (int z = static_cast<int>(std::ceil((p.z - radius) / s)); static_cast<float>(z) * s <= p.z + radius; ++z) {
            const float dx = static_cast<float>(x) * s - p.x, dz = static_cast<float>(z) * s - p.z;
            if (dx * dx + dz * dz <= r2 && seen->insert({x, z}).second) out.push_back({x, z});
        }
    }
    return out;
}

// --- the HUD -----------------------------------------------------------------------------------------------------------------

struct PaintBlocked {  // why a stroke here would not show (the editor's words); kind "" = it would
    std::string kind, label, text;  // label: what L does about it, "" = nothing
};
// The red line under the tool's name, "" = none.
inline std::string BlockedText(const PaintBlocked& b, bool erase) {
    if (b.kind.empty() || (erase && b.kind != "no")) return "";  // ("no": nothing can be painted at all)
    return b.text + (b.label.empty() ? "" : "   (L: " + b.label + ")");
}

}  // namespace jc3mod::s3d
