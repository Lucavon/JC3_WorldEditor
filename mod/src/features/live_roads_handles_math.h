#pragma once

// Pure parts of RL-6, the in-game road handles (docs/research/RL_roads_live.md §3.4 "In the game"; report build/reports/rl6-handles.md):
// the `rl handles` grammar, the handles' screen layout (a square on every control point, bigger at the ends, junction points as
// diamonds, a "+" ghost beyond each open end, a smaller "+" between two points, the control polygon), the hit test, the drag state machine (move / insert / extend /
// remove) and its `rl_edit` events, the road-pick acceptance rule and the drawing. No game, no Windows, no threads: tested by
// mod/tests/rl_test.cpp. The glue (mouse frames, the terrain ray under the cursor, events to the editor) is live_roads_handles.cpp.
//
// The game never edits a road here (ingame-gizmos.md §2.1: the editor is the source of truth): every gesture becomes an `rl_edit`
// event; the editor turns it into its own commands (ShapeHandles: move_vertex / insert_vertex / extend_end / remove_vertex, one undo
// step per release), drives the live road (RL-5 feed -> `rl set`) and answers with a new `rl handles` line. Until that answer the handles
// show the gesture's own result (AfterGesture), and a line the editor wrote before it saw the gesture (`seen=`, Stale) changes nothing: a
// point stays where the user let go of it, however long the editor or the link takes.
//
// Conventions as gizmo_math.h: world matrices row-major with row vectors (rows = right, up, Z, translation), the camera looks along -Z;
// screen positions in pixels from the top-left, y down. Points are world positions (the editor converts from / to its layer frame).

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "features/gizmo_math.h"
#include "features/ld_draw.h"
#include "features/live_terrain_math.h"

namespace jc3mod::live_roads_handles_math {

namespace gz = jc3mod::gizmo;

constexpr size_t kMaxRoads = 32;            // roads with handles at once: the selected road and the other roads shown around it (`passive=1`)
constexpr size_t kMaxPoints = 4096;         // per road (an `rl handles` line stays far below the 64 KB link line)
constexpr size_t kMaxTotalPoints = 16384;
constexpr size_t kMaxVia = 8192;            // per road, the points between its points (`via=`)
constexpr size_t kMaxId = 96, kMaxLabel = 64, kMaxWarn = 240;
// Sizes in pixels at 1080p (times PxScale). The editor map draws 4 px squares, 5 px at a line's ends (ShapeHandles.draw) and picks
// within 9 px of a point / 8 px of a line (VERTEX_PICK_PX, CURVE_PICK_PX); the game's are a bit bigger.
constexpr float kPointHalfPx = 5.0f, kEndHalfPx = 7.0f, kGhostPx = 38.0f, kGhostR = 9.0f;
constexpr float kPointPickPx = 9.0f, kEndPickPx = 11.0f, kLinePickPx = 8.0f, kGhostPickPx = 13.0f;
// The "+" in the middle of a segment: a press there inserts a point (no Shift). None when it would sit closer than kMidClearPx to one of the
// segment's points on screen (short segments, far away: the squares take the press there).
constexpr float kMidR = 6.0f, kMidPickPx = 10.0f, kMidClearPx = 26.0f;
constexpr uint64_t kDoubleMs = 400;  // a second press this soon and this close is a double click (unjoin)
constexpr float kDoublePx = 6.0f;
constexpr float kDragPx = 3.0f;      // a press must move this far before a point move starts (a click on a point is no edit)
constexpr uint64_t kEventMs = 50;    // drag events at <= 20 Hz, as the gizmo's `xf` events
constexpr float kNearDepth = 0.25f;  // segments are clipped to this view depth before they are projected
constexpr float kRayMax = 3000.0f;   // the terrain ray under the cursor, metres
// A ray that meets no terrain moves the point on the plane of its kept height only near the cursor: the plane point may lie at most
// kPlaneSlack times as far from the point as the new cursor ray passes from it, plus kPlaneNearM (a plane seen at more than ~14 degrees).
constexpr float kPlaneSlack = 4.0f, kPlaneNearM = 0.5f;
constexpr float kPickReach = 40.0f;  // CRoadManager::GetClosestRoad's search radius around a click, metres
constexpr float kOtherRange = 1500.0f;  // another road (`passive=1`) is drawn this far along the view (metres)
constexpr float kPickMargin = 1.5f;  // a click this far beyond the road's half width (CRoad::GetRadiusAt) still picks it

// Point flags (one character per point in `flags=`): plain, junction (a joined point: drawn as a diamond, still draggable; the editor
// decides what dragging a joined point does), locked (not draggable, not removable: e.g. on a bridge deck), problem (red: an invalid
// stretch is attached, as the editor map's road check colours it).
enum : char { kPlain = '-', kJunction = 'j', kLocked = 'l', kProblem = 'x' };

struct Point {
    float p[3] = {0, 0, 0};
    char flag = kPlain;
};

// `rl handles warn`: what the editor says is wrong with the road (the build refuses its shape, a road rule fails): an icon at p, the text beside it.
struct Warn {
    bool on = false;
    bool error = true;  // false: a warning (amber)
    float p[3] = {0, 0, 0};
    std::string text;
};

struct P3 {
    float p[3] = {0, 0, 0};
};

struct Road {
    std::string id;     // the editor's entity id, echoed in every event
    std::string label;  // optional, shown in the hover hint
    std::vector<Point> pts;
    // `via=`: the road between two of its points, where it is not the straight line (a road that follows the ground, over a sculpted rock): per
    // segment the points on the way, for the line, the "+" and the hit tests. Empty, or one entry per segment.
    std::vector<std::vector<P3>> via;
    bool closed = false;
    // `ground=1`: the road follows the ground (the editor's Terrain "follow"): the build and the live worker put its points on the terrain,
    // so a point has no height of its own and no height drag is offered (Alt does nothing; incident F1, rl6-handles.md §13).
    bool ground = false;
    // `passive=1`: another road, shown so that its points can be seen and joined: drawn dim, no hover, no press.
    bool passive = false;
    // `snap=M` (the editor's GAME_SNAP_M): an end of this road dragged within M metres of a point of a passive road lands on it and joins it.
    float snap_m = 0.0f;
    Warn warn;  // kept when the road's points are sent again (`rl handles warn` replaces or clears it)
};

inline bool Locked(const Point& p) { return p.flag == kLocked; }

// An end the "+" ghost extends: a line that is not closed, has two points or more, and whose end point is neither joined nor locked.
inline bool OpenEnd(const Road& r, bool at_start) {
    if (r.closed || r.pts.size() < 2) return false;
    const char f = (at_start ? r.pts.front() : r.pts.back()).flag;
    return f != kJunction && f != kLocked;
}

// --- grammar -----------------------------------------------------------------------------------------------------------------
enum class HCmd { kSet, kClear, kGet, kHit, kDrag, kCancel, kWarn };
enum class Target { kPixel, kPoint, kGhost, kInsert, kRemove };

struct HRequest {
    HCmd cmd = HCmd::kGet;
    Road road;            // set
    bool has_seen = false;
    unsigned seen = 0;    // set: the last gesture (an event's "drag") whose result is in this line (Stale)
    std::string id;       // clear: one road (empty = all); drag: road=ID (empty = the first road)
    bool has_xy = false;  // hit X Y / drag X Y
    float x = 0, y = 0;
    Target target = Target::kPixel;
    int index = -1;  // point / insert (segment index) / remove
    bool at_start = false;
    float dx = 0, dy = 0;
    int steps = 8;
    bool shift = false, alt = false;
    bool hold = false;  // drag: no release at the end (the drag keeps running: `rl handles cancel` / Esc, or the mouse, ends it)
    Warn warn;          // warn: off = clear it
};

inline const char* HandlesUsage() {
    return "usage: rl handles ROAD X Y Z X Y Z [...] [flags=F] [closed=0|1] [ground=0|1] [passive=0|1] [snap=M] [via=SEG:X,Y,Z,...;...] [seen=N] [label=TEXT] | "
           "rl handles clear [ROAD] | "
           "rl handles warn ROAD [error|warning X Y Z TEXT] | rl handles get | "
           "rl handles hit [X Y [shift]] | rl handles drag point I DX DY | drag ghost start|end [DX DY] | drag insert SEG [DX DY] | "
           "drag remove I | drag X Y DX DY   (drag options: steps=N alt shift hold road=ID) | rl handles cancel   (ROAD = the editor's "
           "entity id; X Y Z world; F = one character per point: - plain, j junction, l locked, x problem; ground=1 = the road follows the "
           "ground (no height drag); passive=1 = another road, shown only; snap=M = an end joins a passive road's point within M metres; via = the road's own points between point SEG "
           "and the next; seen = the last gesture whose result is in this line; drag / hit in client pixels)";
}

namespace detail {

inline bool Num(const std::string& s, float* v) {
    double d = 0;
    if (!jc3mod::live_terrain_math::ParseNum(s, &d)) return false;
    *v = static_cast<float>(d);
    return true;
}

inline bool GoodId(const std::string& s) {
    if (s.empty() || s.size() > kMaxId) return false;
    for (unsigned char c : s)
        if (c < 0x21 || c > 0x7e || c == '"' || c == '\\') return false;
    return s != "clear" && s != "get" && s != "hit" && s != "drag" && s != "cancel" && s != "warn";
}

// Printable ASCII only (the 5x7 font; the event never carries it back).
inline std::string CleanLabel(const std::string& s) {
    std::string o;
    for (unsigned char c : s) {
        if (o.size() >= kMaxLabel) break;
        o += (c >= 0x20 && c <= 0x7e && c != '"' && c != '\\') ? static_cast<char>(c) : '?';
    }
    return o;
}

// SEG:X,Y,Z,X,Y,Z;SEG:... for a road of `segments` segments.
inline bool ParseVia(const std::string& s, size_t segments, std::vector<std::vector<P3>>* via) {
    via->assign(segments, {});
    size_t total = 0;
    for (size_t i = 0; i < s.size();) {
        const size_t e = std::min(s.find(';', i), s.size()), c = s.find(':', i);
        float seg = 0;
        if (c == std::string::npos || c > e || !Num(s.substr(i, c - i), &seg) || !(seg >= 0) || seg >= static_cast<float>(segments)) return false;
        std::vector<P3>& out = (*via)[static_cast<size_t>(seg)];
        size_t k = 0;
        P3 q;
        for (size_t j = c + 1; j < e;) {
            const size_t m = std::min(s.find(',', j), e);
            if (!Num(s.substr(j, m - j), &q.p[k])) return false;
            if (++k == 3) out.push_back(q), k = 0, ++total;
            j = m + 1;
        }
        if (k || total > kMaxVia) return false;
        i = e + 1;
    }
    return true;
}

// The warning's text in the handles' capitals, printable ASCII only.
inline std::string CleanWarn(const std::string& s) {
    std::string o;
    for (unsigned char c : s) {
        if (o.size() >= kMaxWarn) break;
        o += (c >= 0x20 && c <= 0x7e && c != '"' && c != '\\') ? static_cast<char>(std::toupper(c)) : '?';
    }
    return o;
}

}  // namespace detail

// a[0] = "rl", a[1] = "handles".
inline bool ParseHandles(const std::vector<std::string>& a, HRequest* r, std::string* err) {
    *r = HRequest{};
    if (a.size() < 3 || a[0] != "rl" || a[1] != "handles") return *err = HandlesUsage(), false;
    const std::string& c = a[2];
    if (c == "get" || c == "cancel") {
        if (a.size() != 3) return *err = HandlesUsage(), false;
        r->cmd = c == "get" ? HCmd::kGet : HCmd::kCancel;
        return true;
    }
    if (c == "clear") {
        if (a.size() > 4) return *err = HandlesUsage(), false;
        r->cmd = HCmd::kClear;
        if (a.size() == 4) r->id = a[3];
        return true;
    }
    if (c == "warn") {
        r->cmd = HCmd::kWarn;
        if (a.size() < 4 || !detail::GoodId(a[3])) return *err = HandlesUsage(), false;
        r->id = a[3];
        if (a.size() == 4) return true;
        if (a.size() < 9 || (a[4] != "error" && a[4] != "warning") || !detail::Num(a[5], &r->warn.p[0]) || !detail::Num(a[6], &r->warn.p[1]) ||
            !detail::Num(a[7], &r->warn.p[2]))
            return *err = "rl handles warn ROAD [error|warning X Y Z TEXT]", false;
        std::string t = a[8];
        for (size_t m = 9; m < a.size(); ++m) t += " " + a[m];
        r->warn.on = true, r->warn.error = a[4] == "error", r->warn.text = detail::CleanWarn(t);
        return true;
    }
    if (c == "hit") {
        r->cmd = HCmd::kHit;
        if (a.size() == 3) return true;
        if ((a.size() != 5 && !(a.size() == 6 && a[5] == "shift")) || !detail::Num(a[3], &r->x) || !detail::Num(a[4], &r->y))
            return *err = "rl handles hit [X Y [shift]]  (client pixels)", false;
        r->has_xy = true;
        r->shift = a.size() == 6;
        return true;
    }
    if (c == "drag") {
        r->cmd = HCmd::kDrag;
        size_t k = 3;
        std::vector<float> nums;
        auto need = [&](size_t n) { return a.size() > k + n - 1; };
        if (need(1) && a[k] == "point") {
            r->target = Target::kPoint;
        } else if (need(1) && a[k] == "ghost") {
            r->target = Target::kGhost;
        } else if (need(1) && a[k] == "insert") {
            r->target = Target::kInsert;
        } else if (need(1) && a[k] == "remove") {
            r->target = Target::kRemove;
        }
        if (r->target != Target::kPixel) {
            if (!need(2)) return *err = HandlesUsage(), false;
            if (r->target == Target::kGhost) {
                if (a[k + 1] != "start" && a[k + 1] != "end") return *err = "rl handles drag ghost start|end [DX DY]", false;
                r->at_start = a[k + 1] == "start";
            } else {
                char* e = nullptr;
                const long v = strtol(a[k + 1].c_str(), &e, 10);
                if (!*a[k + 1].c_str() || *e || v < 0 || v >= static_cast<long>(kMaxPoints)) return *err = "rl handles drag: bad point / segment index", false;
                r->index = static_cast<int>(v);
            }
            k += 2;
        }
        for (; k < a.size(); ++k) {
            float v = 0;
            if (a[k] == "alt") {
                r->alt = true;
            } else if (a[k] == "hold") {
                r->hold = true;
            } else if (a[k] == "shift") {
                r->shift = true;
            } else if (a[k].rfind("steps=", 0) == 0) {
                char* e = nullptr;
                const long s = strtol(a[k].c_str() + 6, &e, 10);
                if (*e || s < 1 || s > 200) return *err = "rl handles drag: steps=1..200", false;
                r->steps = static_cast<int>(s);
            } else if (a[k].rfind("road=", 0) == 0) {
                r->id = a[k].substr(5);
                if (!detail::GoodId(r->id)) return *err = "rl handles drag: bad road=ID", false;
            } else if (detail::Num(a[k], &v)) {
                nums.push_back(v);
            } else {
                return *err = "rl handles drag: unknown word '" + a[k] + "'", false;
            }
        }
        if (r->target == Target::kPixel) {
            if (nums.size() != 4) return *err = "rl handles drag X Y DX DY [steps=N] [shift] [alt] [road=ID]", false;
            r->has_xy = true, r->x = nums[0], r->y = nums[1], r->dx = nums[2], r->dy = nums[3];
        } else if (r->target == Target::kRemove) {
            if (!nums.empty()) return *err = "rl handles drag remove I  (a Shift+click: no motion)", false;
            r->shift = true;
        } else {
            if (nums.size() != 0 && nums.size() != 2) return *err = "rl handles drag: DX DY (two numbers) or none", false;
            if (nums.size() == 2) r->dx = nums[0], r->dy = nums[1];
            if (r->target == Target::kPoint && nums.empty()) return *err = "rl handles drag point I DX DY  (a point needs a motion)", false;
            if (r->target == Target::kInsert) r->shift = true;
        }
        return true;
    }
    // set: ROAD X Y Z ... [flags=F] [closed=0|1] [ground=0|1] [via=...] [seen=N] [label=TEXT...]
    r->cmd = HCmd::kSet;
    if (!detail::GoodId(c)) return *err = "rl handles: bad road id '" + c + "' (1.." + std::to_string(kMaxId) + " printable characters, no quotes)", false;
    r->road.id = c;
    size_t k = 3;
    std::vector<float> v;
    for (; k < a.size() && a[k].find('=') == std::string::npos; ++k) {
        float f = 0;
        if (!detail::Num(a[k], &f)) return *err = "rl handles " + c + ": '" + a[k] + "' is not a number", false;
        v.push_back(f);
    }
    if (v.size() % 3) return *err = "rl handles " + c + ": " + std::to_string(v.size()) + " numbers (X Y Z per point)", false;
    const size_t n = v.size() / 3;
    if (n < 2 || n > kMaxPoints) return *err = "rl handles " + c + ": 2.." + std::to_string(kMaxPoints) + " points, got " + std::to_string(n), false;
    r->road.pts.resize(n);
    for (size_t i = 0; i < n; ++i)
        for (int j = 0; j < 3; ++j) r->road.pts[i].p[j] = v[3 * i + j];
    std::string via;
    for (; k < a.size(); ++k) {
        const std::string& w = a[k];
        if (w.rfind("via=", 0) == 0) {
            via = w.substr(4);  // (read below: the number of segments needs closed=)
        } else if (w.rfind("seen=", 0) == 0) {
            float f = 0;
            if (!detail::Num(w.substr(5), &f) || f < 0) return *err = "rl handles " + c + ": seen=N (the number of a gesture)", false;
            r->has_seen = true, r->seen = static_cast<unsigned>(strtoul(w.c_str() + 5, nullptr, 10));
        } else if (w.rfind("flags=", 0) == 0) {
            const std::string f = w.substr(6);
            if (f.size() != n) return *err = "rl handles " + c + ": flags= has " + std::to_string(f.size()) + " characters for " + std::to_string(n) + " points", false;
            for (size_t i = 0; i < n; ++i) {
                if (f[i] != kPlain && f[i] != kJunction && f[i] != kLocked && f[i] != kProblem)
                    return *err = "rl handles " + c + ": flag '" + std::string(1, f[i]) + "' (one of - j l x)", false;
                r->road.pts[i].flag = f[i];
            }
        } else if (w == "closed=1" || w == "closed=0") {
            r->road.closed = w == "closed=1";
        } else if (w == "ground=1" || w == "ground=0") {
            r->road.ground = w == "ground=1";
        } else if (w == "passive=1" || w == "passive=0") {
            r->road.passive = w == "passive=1";
        } else if (w.rfind("snap=", 0) == 0) {
            if (!detail::Num(w.substr(5), &r->road.snap_m) || r->road.snap_m < 0) return *err = "rl handles " + c + ": snap=M (metres, not negative)", false;
        } else if (w.rfind("label=", 0) == 0) {
            std::string l = w.substr(6);
            for (size_t m = k + 1; m < a.size(); ++m) l += " " + a[m];  // the rest of the line
            r->road.label = detail::CleanLabel(l);
            break;
        } else {
            return *err = "rl handles " + c + ": unknown option '" + w + "' (flags= closed= ground= passive= snap= via= seen= label=)", false;
        }
    }
    if (r->road.closed && n < 3) return *err = "rl handles " + c + ": a closed line has 3 points or more", false;
    if (!via.empty() && !detail::ParseVia(via, r->road.closed ? n : n - 1, &r->road.via))
        return *err = "rl handles " + c + ": via=SEG:X,Y,Z,X,Y,Z;SEG:... (SEG = the point before; at most " + std::to_string(kMaxVia) + " points)", false;
    return true;
}

// --- screen layout -------------------------------------------------------------------------------------------------------------
inline float PxScale(const gz::View& v) { return std::clamp(v.h / 1080.0f, 0.7f, 3.0f); }  // gizmo_math's Layout::px_scale

struct Px {
    float x = 0, y = 0, depth = 0;
    bool vis = false;
};

inline Px ProjectPoint(const gz::View& v, const float p[3]) {
    Px o;
    o.vis = gz::ProjectPx(v, p, &o.x, &o.y, &o.depth) && std::fabs(o.x) < 1e5f && std::fabs(o.y) < 1e5f;
    return o;
}

// View depth of p (metres along the view direction; the camera looks along -Z = minus row 2).
inline float DepthOf(const gz::View& v, const float p[3]) {
    return -((p[0] - v.xf[12]) * v.xf[8] + (p[1] - v.xf[13]) * v.xf[9] + (p[2] - v.xf[14]) * v.xf[10]);
}

inline void Lerp3(const float a[3], const float b[3], float t, float out[3]) {
    for (int i = 0; i < 3; ++i) out[i] = a[i] + (b[i] - a[i]) * t;
}

// The world segment a-b clipped to view depth >= kNearDepth, projected. False when it lies wholly behind (or the view is bad).
// px = x0, y0, x1, y1; t0 / t1 = the world parameters (0..1 along a-b) of the clipped ends; d0 / d1 their depths.
struct SegPx {
    float px[4] = {0, 0, 0, 0};
    float t0 = 0, t1 = 1, d0 = 0, d1 = 0;
};
inline bool SegmentPx(const gz::View& v, const float a[3], const float b[3], SegPx* s) {
    const float da = DepthOf(v, a), db = DepthOf(v, b);
    if (!std::isfinite(da) || !std::isfinite(db) || (da < kNearDepth && db < kNearDepth)) return false;
    s->t0 = 0, s->t1 = 1;
    if (da < kNearDepth) s->t0 = (kNearDepth - da) / (db - da);
    if (db < kNearDepth) s->t1 = (kNearDepth - da) / (db - da);
    float pa[3], pb[3];
    Lerp3(a, b, s->t0, pa);
    Lerp3(a, b, s->t1, pb);
    if (!gz::ProjectPx(v, pa, &s->px[0], &s->px[1], &s->d0) || !gz::ProjectPx(v, pb, &s->px[2], &s->px[3], &s->d1)) return false;
    for (float f : s->px)
        if (!(std::fabs(f) < 1e5f)) return false;
    return true;
}

// Distance from (x, y) to the 2-D segment; *s = the segment parameter 0..1 of the nearest point.
inline float DistSeg(float x, float y, const float p[4], float* s) {
    const float ux = p[2] - p[0], uy = p[3] - p[1], l2 = ux * ux + uy * uy;
    float t = l2 > 1e-9f ? ((x - p[0]) * ux + (y - p[1]) * uy) / l2 : 0.0f;
    t = std::clamp(t, 0.0f, 1.0f);
    if (s) *s = t;
    const float qx = p[0] + ux * t - x, qy = p[1] + uy * t - y;
    return std::sqrt(qx * qx + qy * qy);
}

// Screen parameter s of a projected segment -> its world parameter (perspective: 1/depth is linear on screen).
inline float WorldParam(const SegPx& g, float s) {
    const float den = s * g.d0 + (1.0f - s) * g.d1;
    const float w = den > 1e-6f ? s * g.d0 / den : s;
    return g.t0 + (g.t1 - g.t0) * w;
}

// Segment i of a road: points i -> i + 1 (a closed line also has n - 1 -> 0).
inline size_t SegmentCount(const Road& r) { return r.pts.size() < 2 ? 0 : (r.closed ? r.pts.size() : r.pts.size() - 1); }

inline float Dist3(const float a[3], const float b[3]) { return std::sqrt((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1]) + (a[2] - b[2]) * (a[2] - b[2])); }

// Segment i as the road runs: its first point, the points on the way (`via`), its second point.
struct SegPath {
    const Road& r;
    const float* a;
    const float* b;
    const std::vector<P3>* via;
    SegPath(const Road& road, size_t i) : r(road), a(road.pts[i].p), b(road.pts[(i + 1) % road.pts.size()].p), via(i < road.via.size() ? &road.via[i] : nullptr) {}
    size_t Lines() const { return via ? via->size() + 1 : 1; }
    const float* At(size_t k) const { return k == 0 ? a : (k >= Lines() ? b : (*via)[k - 1].p); }
    float Length() const {
        float l = 0;
        for (size_t k = 0; k < Lines(); ++k) l += Dist3(At(k), At(k + 1));
        return l;
    }
    // The point at the fraction t of the way (0..1); of a straight segment: between its points.
    void Point(float t, float out[3]) const {
        if (Lines() == 1) return Lerp3(a, b, t, out);
        float left = Length() * t;
        for (size_t k = 0; k < Lines(); ++k) {
            const float l = Dist3(At(k), At(k + 1));
            if (left <= l || k + 1 == Lines()) return Lerp3(At(k), At(k + 1), l > 1e-6f ? std::min(left / l, 1.0f) : 0.0f, out);
            left -= l;
        }
    }
    // Line k and its own fraction u -> the fraction of the whole way (Point's t).
    float Fraction(size_t k, float u) const {
        if (Lines() == 1) return u;
        float before = 0;
        for (size_t j = 0; j < k; ++j) before += Dist3(At(j), At(j + 1));
        const float all = Length();
        return all > 1e-6f ? (before + u * Dist3(At(k), At(k + 1))) / all : 0.0f;
    }
};

// The place on segment i nearest to the pixel (x, y): *d = its distance in pixels, *t = Point's fraction, px = its pixel. False: not in view.
inline bool NearestOnSegment(const Road& r, size_t i, const gz::View& v, float x, float y, float* d, float* t, float px[2]) {
    const SegPath path(r, i);
    bool any = false;
    for (size_t k = 0; k < path.Lines(); ++k) {
        SegPx g;
        float s = 0;
        if (!SegmentPx(v, path.At(k), path.At(k + 1), &g)) continue;
        const float q = DistSeg(x, y, g.px, &s);
        if (any && !(q < *d)) continue;
        any = true, *d = q, *t = path.Fraction(k, WorldParam(g, s));
        px[0] = g.px[0] + (g.px[2] - g.px[0]) * s, px[1] = g.px[1] + (g.px[3] - g.px[1]) * s;
    }
    return any;
}

struct MidPx {
    float x = 0, y = 0;
    bool on = false;
};

struct RoadLayout {
    std::vector<Px> pts;
    bool ghost[2] = {false, false};  // [0] = beyond the start, [1] = beyond the end
    float ghost_px[2][2] = {{0, 0}, {0, 0}};
    std::vector<MidPx> mids;         // per segment: the "+" at its world middle (kMidClearPx; on screen; none next to a locked point)
    float ps = 1;
};

// The "+" ghost: kGhostPx beyond the end, along the line's direction there as seen on screen (from its neighbour to the end), as the
// editor map's ShapeHandles.ghost_at does; the world direction when the neighbour is off screen.
inline RoadLayout BuildLayout(const Road& r, const gz::View& v) {
    RoadLayout L;
    L.ps = PxScale(v);
    L.pts.reserve(r.pts.size());
    for (const Point& p : r.pts) L.pts.push_back(ProjectPoint(v, p.p));
    if (r.passive) return L;                 // another road: its points are only shown
    for (int e = 0; e < 2; ++e) {
        const bool at_start = e == 0;
        if (!OpenEnd(r, at_start)) continue;
        const size_t n = r.pts.size(), i = at_start ? 0 : n - 1, j = at_start ? 1 : n - 2;
        const Px& end = L.pts[i];
        if (!end.vis) continue;
        float dx = 0, dy = 0;
        if (L.pts[j].vis) dx = end.x - L.pts[j].x, dy = end.y - L.pts[j].y;
        if (dx * dx + dy * dy < 1.0f) {  // the neighbour is behind the camera (or on top of the end): one metre beyond, in the world
            float d[3], q[3];
            for (int k = 0; k < 3; ++k) d[k] = r.pts[i].p[k] - r.pts[j].p[k];
            const float l = std::sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]);
            if (!(l > 1e-4f)) continue;
            for (int k = 0; k < 3; ++k) q[k] = r.pts[i].p[k] + d[k] / l;
            const Px b = ProjectPoint(v, q);
            if (!b.vis) continue;
            dx = b.x - end.x, dy = b.y - end.y;
            if (dx * dx + dy * dy < 1e-4f) continue;
        }
        const float l = std::sqrt(dx * dx + dy * dy);
        L.ghost[e] = true;
        L.ghost_px[e][0] = end.x + dx / l * kGhostPx * L.ps;
        L.ghost_px[e][1] = end.y + dy / l * kGhostPx * L.ps;
    }
    L.mids.resize(SegmentCount(r));
    for (size_t i = 0; i < L.mids.size(); ++i) {
        const size_t j = (i + 1) % r.pts.size();
        if (Locked(r.pts[i]) || Locked(r.pts[j])) continue;
        float m[3];
        SegPath(r, i).Point(0.5f, m);
        const Px c = ProjectPoint(v, m);
        if (!c.vis || c.x < 0 || c.y < 0 || c.x > v.w || c.y > v.h) continue;
        const auto close_to = [&](const Px& p) { return p.vis && std::hypot(c.x - p.x, c.y - p.y) < kMidClearPx * L.ps; };
        if (close_to(L.pts[i]) || close_to(L.pts[j])) continue;
        L.mids[i].x = c.x, L.mids[i].y = c.y, L.mids[i].on = true;
    }
    return L;
}

// --- hit test ----------------------------------------------------------------------------------------------------------------
enum class HitKind { kNone, kPoint, kGhost, kSegment };

struct Hit {
    HitKind kind = HitKind::kNone;
    int road = -1;          // index into the road list
    int index = -1;         // point: its index; segment: its first point
    bool at_start = false;  // ghost
    float t = 0;            // segment: the fraction of the way from index to index + 1 (SegPath::Point)
    float px[2] = {0, 0};   // the handle's pixel (point, ghost, nearest pixel on the segment)
    float d = 1e30f;
    bool Valid() const { return kind != HitKind::kNone; }
};

// Points first (locked ones are not grabbable), then the end ghosts, then the "+" between the points (a segment hit at its middle: what
// Shift on the line gives there). HitTestView adds the line itself.
inline Hit HitTest(const std::vector<Road>& roads, const std::vector<RoadLayout>& lay, float x, float y) {
    Hit best;
    for (size_t r = 0; r < roads.size() && r < lay.size(); ++r) {
        const Road& road = roads[r];
        const RoadLayout& L = lay[r];
        for (size_t i = 0; !road.passive && i < road.pts.size() && i < L.pts.size(); ++i) {
            if (!L.pts[i].vis || Locked(road.pts[i])) continue;
            const bool end = !road.closed && (i == 0 || i + 1 == road.pts.size());
            const float d = std::hypot(x - L.pts[i].x, y - L.pts[i].y);
            if (d <= (end ? kEndPickPx : kPointPickPx) * L.ps && d < best.d) {
                best = Hit{};
                best.kind = HitKind::kPoint, best.road = static_cast<int>(r), best.index = static_cast<int>(i), best.d = d;
                best.px[0] = L.pts[i].x, best.px[1] = L.pts[i].y;
            }
        }
    }
    if (best.Valid()) return best;
    for (size_t r = 0; r < roads.size() && r < lay.size(); ++r) {
        for (int e = 0; e < 2; ++e) {
            if (!lay[r].ghost[e]) continue;
            const float d = std::hypot(x - lay[r].ghost_px[e][0], y - lay[r].ghost_px[e][1]);
            if (d <= kGhostPickPx * lay[r].ps && d < best.d) {
                best = Hit{};
                best.kind = HitKind::kGhost, best.road = static_cast<int>(r), best.at_start = e == 0, best.d = d;
                best.index = e == 0 ? 0 : static_cast<int>(roads[r].pts.size()) - 1;
                best.px[0] = lay[r].ghost_px[e][0], best.px[1] = lay[r].ghost_px[e][1];
            }
        }
    }
    if (best.Valid()) return best;
    for (size_t r = 0; r < roads.size() && r < lay.size(); ++r) {
        for (size_t i = 0; i < lay[r].mids.size(); ++i) {
            const MidPx& m = lay[r].mids[i];
            if (!m.on) continue;
            const float d = std::hypot(x - m.x, y - m.y);
            if (d <= kMidPickPx * lay[r].ps && d < best.d) {
                best = Hit{};
                best.kind = HitKind::kSegment, best.road = static_cast<int>(r), best.index = static_cast<int>(i), best.d = d, best.t = 0.5f;
                best.px[0] = m.x, best.px[1] = m.y;
            }
        }
    }
    return best;
}

// The full hit test: points, ghosts, the "+" between points, then (only with Shift: insert) the control polygon's segments (clipped / projected in view v).
inline Hit HitTestView(const std::vector<Road>& roads, const std::vector<RoadLayout>& lay, const gz::View& v, float x, float y, bool shift) {
    Hit best = HitTest(roads, lay, x, y);
    if (best.Valid() || !shift) return best;
    for (size_t r = 0; r < roads.size() && r < lay.size(); ++r) {
        const Road& road = roads[r];
        for (size_t i = 0; !road.passive && i < SegmentCount(road); ++i) {
            float d = 0, t = 0, px[2] = {0, 0};
            if (NearestOnSegment(road, i, v, x, y, &d, &t, px) && d <= kLinePickPx * lay[r].ps && d < best.d) {
                best = Hit{};
                best.kind = HitKind::kSegment, best.road = static_cast<int>(r), best.index = static_cast<int>(i), best.d = d, best.t = t;
                best.px[0] = px[0], best.px[1] = px[1];
            }
        }
    }
    return best;
}

// A double click on a joined point, or on the line next to one: that point (the selected road only; of a line joined at both ends, the nearer end). road < 0: none.
struct JoinHit {
    int road = -1, point = -1;
};
inline JoinHit JoinAt(const std::vector<Road>& roads, const std::vector<RoadLayout>& lay, const gz::View& v, float x, float y) {
    JoinHit out;
    float best = 1e30f;
    for (size_t r = 0; r < roads.size() && r < lay.size(); ++r) {
        const Road& road = roads[r];
        const int n = static_cast<int>(road.pts.size());
        for (int i = 0; !road.passive && i < n; ++i) {
            const Px& p = lay[r].pts[static_cast<size_t>(i)];
            if (!p.vis || road.pts[static_cast<size_t>(i)].flag != kJunction) continue;
            const bool end = !road.closed && (i == 0 || i == n - 1);
            const float d = std::hypot(x - p.x, y - p.y);
            if (d <= (end ? kEndPickPx : kPointPickPx) * lay[r].ps && d < best) best = d, out.road = static_cast<int>(r), out.point = i;
        }
    }
    if (out.road >= 0) return out;
    for (size_t r = 0; r < roads.size() && r < lay.size(); ++r) {
        const Road& road = roads[r];
        for (size_t i = 0; !road.passive && i < SegmentCount(road); ++i) {
            const size_t j = (i + 1) % road.pts.size();
            const bool ji = road.pts[i].flag == kJunction, jj = road.pts[j].flag == kJunction;
            float d = 0, t = 0, px[2] = {0, 0};
            if ((!ji && !jj) || !NearestOnSegment(road, i, v, x, y, &d, &t, px)) continue;
            if (d <= kLinePickPx * lay[r].ps && d < best) {
                best = d, out.road = static_cast<int>(r);
                out.point = static_cast<int>(ji && jj ? (t < 0.5f ? i : j) : (ji ? i : j));
            }
        }
    }
    return out;
}

// The press at (x, y) at `now` is the second of a double click after one at (px, py) at `then`.
inline bool IsDouble(uint64_t then, float px, float py, uint64_t now, float x, float y) {
    return then != 0 && now - then <= kDoubleMs && std::hypot(x - px, y - py) <= kDoublePx;
}

// --- the drag ------------------------------------------------------------------------------------------------------------------
enum class Op { kMove, kInsert, kExtend, kRemove, kUnjoin };
inline const char* OpName(Op o) {
    switch (o) {
        case Op::kMove: return "move";
        case Op::kInsert: return "insert";
        case Op::kExtend: return "extend";
        case Op::kUnjoin: return "unjoin";
        default: return "remove";
    }
}

struct Drag {
    bool active = false;
    Op op = Op::kMove;
    std::string road;
    int index = -1;         // move / remove: the point; insert: the new point's index (between index - 1 and index); extend: 0 or n
    bool at_start = false;  // extend
    unsigned seq = 0;       // the drag's number ("drag" in its events)
    float start[3] = {0, 0, 0}, pos[3] = {0, 0, 0};
    float kept_y = 0;        // the height a terrain drag keeps (a road that follows the ground: the ground's, from every terrain hit)
    float ground = NAN;      // terrain height under pos (the last terrain ray hit), NaN = unknown
    bool vertical = false;   // pos.y was set by a vertical (Alt) drag: the editor takes the height
    bool started = false;    // the cursor went past kDragPx (move), or the drag makes a point (insert / extend: from the press)
    bool sent = false;       // an event of this drag went out (a cancel must follow then)
    bool pending = false;    // pos changed since the last event
    uint64_t last_ev = 0;
    float press[2] = {0, 0}, cur[2] = {0, 0};
    bool vmode = false;  // Alt held: vertical drag through gizmo_math's move along the world Y axis
    gz::DragState vd;
    float vbase_y = 0;
    bool xz_hold = false;         // Alt was let go: X / Z stay until the cursor leaves hold_px (the last pixel of the vertical drag)
    float hold_px[2] = {0, 0};
    unsigned ray_req = 0, ray_done = 0;  // terrain rays asked for / answered (the glue counts them)
    bool releasing = false;              // released: the end waits for the ray of the last cursor position
    Road snap;                           // the road as it was at the press (the indices refer to it)
};

// The cursor ray against the horizontal plane at height y (the fallback when the terrain ray misses).
inline bool PlaneAt(const float o[3], const float dir[3], float y, float out[3]) {
    if (!(std::fabs(dir[1]) > 1e-5f)) return false;
    const float t = (y - o[1]) / dir[1];
    if (!(t > 0.0f && t <= kRayMax)) return false;
    for (int i = 0; i < 3; ++i) out[i] = o[i] + dir[i] * t;
    return true;
}

// A press on `h` of road `r` at (x, y). Point: move (Shift: remove); segment: insert a point there (index + 1); ghost: extend. False =
// not a drag (no hit, bad index). Remove is finished at once by the caller (it sends EvEdit("end") and drops the drag). Insert / extend start at the
// press pixel on the plane of the height they keep (their own: the segment's interpolated height / the end's), until a terrain ray says.
inline bool Begin(Drag* d, const Road& r, const Hit& h, const gz::View& v, float x, float y, bool shift, unsigned seq) {
    const int n = static_cast<int>(r.pts.size());
    if (!h.Valid() || n < 2 || h.index < 0 || h.index >= n) return false;
    *d = Drag{};
    d->road = r.id, d->snap = r, d->seq = seq;
    d->press[0] = d->cur[0] = x, d->press[1] = d->cur[1] = y;
    switch (h.kind) {
        case HitKind::kPoint:
            if (Locked(r.pts[h.index])) return false;
            d->op = shift ? Op::kRemove : Op::kMove;
            d->index = h.index;
            memcpy(d->start, r.pts[h.index].p, sizeof d->start);
            break;
        case HitKind::kSegment:
            if (h.index >= static_cast<int>(SegmentCount(r))) return false;
            d->op = Op::kInsert;
            d->index = h.index + 1;
            SegPath(r, static_cast<size_t>(h.index)).Point(std::clamp(h.t, 0.0f, 1.0f), d->start);
            d->started = d->pending = true;
            break;
        case HitKind::kGhost:
            if (!OpenEnd(r, h.at_start)) return false;
            d->op = Op::kExtend;
            d->at_start = h.at_start;
            d->index = h.at_start ? 0 : n;
            memcpy(d->start, r.pts[h.at_start ? 0 : n - 1].p, sizeof d->start);
            d->started = d->pending = true;
            break;
        default: return false;
    }
    memcpy(d->pos, d->start, sizeof d->pos);
    d->kept_y = d->start[1];
    float o[3], dir[3], q[3];
    if (d->op != Op::kMove && d->op != Op::kRemove && gz::RayPx(v, x, y, o, dir) && PlaneAt(o, dir, d->kept_y, q)) d->pos[0] = q[0], d->pos[2] = q[2];
    d->active = true;
    return true;
}

// The cursor moved to (x, y) with Alt `alt`. True = the glue casts a terrain ray through (x, y) and calls OnRay (a terrain drag);
// a vertical drag (Alt) is updated here and needs no ray (X / Z stay, Y follows the cursor along the world Y axis). A road that follows
// the ground has no vertical drag: Alt is ignored (its points' heights are the terrain's).
inline bool Motion(Drag* d, const gz::View& v, float x, float y, bool alt) {
    if (!d->active || d->releasing || d->op == Op::kRemove) return false;
    alt = alt && !d->snap.ground;
    const float px = d->cur[0], py = d->cur[1];
    d->cur[0] = x, d->cur[1] = y;
    if (!d->started) {
        if (std::hypot(x - d->press[0], y - d->press[1]) < kDragPx) return false;
        d->started = true;
    }
    if (alt && !d->vmode) {
        gz::Frame f;
        memcpy(f.pivot, d->pos, sizeof f.pivot);
        gz::HandleId h;
        h.kind = gz::Kind::Axis, h.index = 1;
        if (gz::BeginDrag(&d->vd, h, gz::Mode::Move, f, v, x, y, gz::Snap{})) d->vmode = true, d->vbase_y = d->pos[1];
    } else if (!alt && d->vmode) {
        // back on the terrain, at the new height. Letting Alt go moves nothing by itself: X / Z follow the terrain under the cursor
        // again once the cursor leaves the vertical drag's last pixel. A hand lifts Alt and the button together, and a frame that sees
        // both up released with a terrain ray at the raised point's pixel: the ground behind it, metres away (role-play D1).
        d->vmode = false, d->xz_hold = true, d->hold_px[0] = px, d->hold_px[1] = py;
    }
    if (d->vmode) {
        if (gz::UpdateDrag(&d->vd, v, x, y) && std::isfinite(d->vd.delta[1])) {
            const float y_new = d->vbase_y + d->vd.delta[1];
            if (y_new != d->pos[1]) d->pos[1] = d->kept_y = y_new, d->vertical = d->pending = true;  // a still cursor sends nothing
        }
        return false;
    }
    if (d->xz_hold) {
        if (x == d->hold_px[0] && y == d->hold_px[1]) return false;
        d->xz_hold = false;
    }
    return true;
}

// How far the ray (o, dir: any length > 0) passes from p.
inline float RayGap(const float p[3], const float o[3], const float dir[3]) {
    const float dd = dir[0] * dir[0] + dir[1] * dir[1] + dir[2] * dir[2];
    if (!(dd > 0.0f)) return INFINITY;
    const float t = ((p[0] - o[0]) * dir[0] + (p[1] - o[1]) * dir[1] + (p[2] - o[2]) * dir[2]) / dd;
    const float c[3] = {o[0] + dir[0] * t, o[1] + dir[1] * t, o[2] + dir[2] * t};
    return Dist3(p, c);
}

// The plane point q of a ray that met no terrain is near the cursor: it lies at most kPlaneSlack times as far from the point `at` as the
// cursor ray passes from it (kPlaneNearM more). A plane seen at a grazing angle, or one far below / above the ground the cursor shows,
// meets the ray hundreds of metres away: that is no place the user points at (rl-roleplay §15.2 finding 1).
inline bool PlaneNear(const float at[3], const float o[3], const float dir[3], const float q[3]) {
    return Dist3(at, q) <= kPlaneSlack * RayGap(at, o, dir) + kPlaneNearM;
}

// What a terrain ray did to the drag: ignored (no terrain drag running), hit (the point is on the terrain under the cursor), plane (no
// terrain hit: the plane of the kept height, near the cursor), refused (no terrain hit and the plane point is not near the cursor: the
// point stays, no event), none (no terrain hit, and the ray never meets the plane in front of the camera: the point stays).
enum class RayUse { kIgnored, kHit, kPlane, kRefused, kNone };
inline const char* RayUseName(RayUse u) {
    switch (u) {
        case RayUse::kHit: return "hit";
        case RayUse::kPlane: return "plane";
        case RayUse::kRefused: return "refused";
        case RayUse::kNone: return "none";
        default: return "ignored";
    }
}

// A terrain ray through the cursor came back: hit = the terrain point hp; else the plane of the kept height (o, dir = the ray), when that
// is near the cursor (PlaneNear). The point of a road that follows the ground takes the ground's height with it: it stays under the cursor,
// on a sculpted rock too (it kept the height it had before, and stood metres beside the cursor, under the rock).
inline RayUse OnRay(Drag* d, bool hit, const float hp[3], const float o[3], const float dir[3]) {
    if (!d->active || d->vmode || d->op == Op::kRemove || !d->started) return RayUse::kIgnored;
    float q[3];
    const float before[3] = {d->pos[0], d->pos[1], d->pos[2]};
    RayUse use = RayUse::kHit;
    if (hit && std::isfinite(hp[0]) && std::isfinite(hp[1]) && std::isfinite(hp[2])) {
        d->pos[0] = hp[0], d->pos[2] = hp[2], d->ground = hp[1];
        if (d->snap.ground) d->kept_y = hp[1];
    } else if (!PlaneAt(o, dir, d->kept_y, q)) {
        return RayUse::kNone;
    } else if (!PlaneNear(before, o, dir, q)) {
        return RayUse::kRefused;
    } else {
        d->pos[0] = q[0], d->pos[2] = q[2], d->ground = NAN;
        use = RayUse::kPlane;
    }
    d->pos[1] = d->kept_y;
    if (d->pos[0] != before[0] || d->pos[1] != before[1] || d->pos[2] != before[2] || !d->sent) d->pending = true;
    return use;
}

// The next drag event is due (<= 20 Hz; the first one at once).
inline bool Due(const Drag& d, uint64_t now) {
    return d.active && !d.releasing && d.op != Op::kRemove && d.started && d.pending && (!d.sent || now - d.last_ev >= kEventMs);
}
inline void MarkSent(Drag* d, uint64_t now) { d->sent = true, d->pending = false, d->last_ev = now; }

// The phase a release sends: "end" (the point moved, or a point was made / removed), "" (a click on a point: no edit).
inline const char* ReleasePhase(const Drag& d) { return d.op == Op::kMove && !d.started ? "" : "end"; }
// The phase a cancel (Esc, right click, mouse mode left, the road's handles cleared) sends: "cancel" once the editor saw this drag.
inline const char* CancelPhase(const Drag& d) { return d.sent ? "cancel" : ""; }

inline std::string F3(const float* v) {
    char b[96];
    snprintf(b, sizeof b, "[%.3f,%.3f,%.3f]", v[0], v[1], v[2]);
    return b;
}

// {"ev":"rl_edit","phase":"drag|end|cancel","op":"move|insert|extend|remove","road":ID,"index":I,"pos":[x,y,z],"ground":y|null,
//  "vertical":bool,"drag":N[,"at":"start|end"]}. Cancel carries the start position for a move (where the point goes back).
inline std::string EvEdit(const char* phase, const Drag& d) {
    const bool cancel = strcmp(phase, "cancel") == 0;
    const float* p = cancel && d.op == Op::kMove ? d.start : d.pos;
    char g[32];
    if (std::isfinite(d.ground) && !cancel) {
        snprintf(g, sizeof g, "%.3f", d.ground);
    } else {
        snprintf(g, sizeof g, "null");
    }
    std::string o = std::string("{\"ev\":\"rl_edit\",\"phase\":\"") + phase + "\",\"op\":\"" + OpName(d.op) + "\",\"road\":\"" + d.road +
                    "\",\"index\":" + std::to_string(d.index) + ",\"pos\":" + F3(p) + ",\"ground\":" + g + ",\"vertical\":" +
                    (d.vertical ? "true" : "false") + ",\"drag\":" + std::to_string(d.seq);
    if (d.op == Op::kExtend) o += std::string(",\"at\":\"") + (d.at_start ? "start" : "end") + "\"";
    return o + "}";
}

// --- road pick -----------------------------------------------------------------------------------------------------------------
// A click's terrain hit picks the road nearest to it (CRoadManager::GetClosestRoad, 3-D distance) when it is within the road's half
// width there (CRoad::GetRadiusAt(t)) plus kPickMargin; among the road types, the smallest distance beyond the half width wins.
inline float PickScore(float dist, float radius) { return dist - std::max(radius, 0.5f); }
inline bool PickAccept(float dist, float radius) { return std::isfinite(dist) && dist >= 0 && PickScore(dist, radius) <= kPickMargin; }

// --- drawing -------------------------------------------------------------------------------------------------------------------
// The points as drawn: the press-time road with the drag applied (the moved point at the cursor's position, the inserted / added
// point in its place, the removed one gone unless the road would be none). The segments at that point are straight until the editor says how the
// road runs there now.
inline Road WithDrag(const Drag& d) {
    Road r = d.snap;
    Point np;
    memcpy(np.p, d.pos, sizeof np.p);
    const int n = static_cast<int>(r.pts.size()), segs = static_cast<int>(SegmentCount(r));
    const bool via = !r.via.empty();
    const auto straight = [&](int seg) {
        if (via && segs) r.via[static_cast<size_t>((seg + segs) % segs)].clear();
    };
    if (d.op == Op::kMove && d.index >= 0 && d.index < n) {
        memcpy(r.pts[d.index].p, d.pos, sizeof d.pos);
        if (r.closed || d.index > 0) straight(d.index - 1);
        if (r.closed || d.index < n - 1) straight(d.index);
    } else if ((d.op == Op::kInsert || d.op == Op::kExtend) && d.index >= 0 && d.index <= n) {
        if (d.op == Op::kInsert) straight(d.index - 1);
        r.pts.insert(r.pts.begin() + d.index, np);
        if (via) r.via.insert(r.via.begin() + std::min(d.index, segs), std::vector<P3>());
    } else if (d.op == Op::kRemove && d.index >= 0 && d.index < n && n > (r.closed ? 3 : 2)) {
        straight(d.index - (r.closed || d.index > 0 ? 1 : 0));
        r.pts.erase(r.pts.begin() + d.index);
        if (via) r.via.erase(r.via.begin() + std::min(d.index, segs - 1));
    }
    return r;
}

// The point an end of the dragged road will join: the nearest point of another road (`passive`) within the road's snap= radius, on the map's plane (the editor's
// Junctions.candidate with GAME_SNAP_M: X / Z only). road < 0: none. Only for the end of an open road, moved or added.
struct SnapHit {
    int road = -1, point = -1;
};
inline SnapHit SnapTarget(const std::vector<Road>& roads, const Drag& d) {
    SnapHit out;
    const int n = static_cast<int>(d.snap.pts.size());
    const bool end = d.op == Op::kExtend || (d.op == Op::kMove && (d.index == 0 || d.index == n - 1));
    if (!d.active || !end || d.snap.closed || !(d.snap.snap_m > 0.0f)) return out;
    float best = d.snap.snap_m;
    for (size_t r = 0; r < roads.size(); ++r) {
        for (size_t i = 0; roads[r].passive && i < roads[r].pts.size(); ++i) {
            const float q = std::hypot(d.pos[0] - roads[r].pts[i].p[0], d.pos[2] - roads[r].pts[i].p[2]);
            if (q <= best) best = q, out.road = static_cast<int>(r), out.point = static_cast<int>(i);
        }
    }
    return out;
}

// The road when the gesture is done, until the editor's own line comes (a joined end lies on the point it joins).
inline Road AfterGesture(const std::vector<Road>& roads, const Drag& d) {
    Road r = WithDrag(d);
    const SnapHit s = SnapTarget(roads, d);
    if (s.road >= 0) {
        Point& p = r.pts[static_cast<size_t>(d.index)];
        memcpy(p.p, roads[static_cast<size_t>(s.road)].pts[static_cast<size_t>(s.point)].p, sizeof p.p);
        p.flag = kJunction;
    }
    return r;
}

// A line the editor wrote before it saw the road's last gesture: `last` = that gesture's number (0: none is unanswered). A line without `seen=` (an older
// editor) is always taken.
inline bool Stale(bool has_seen, unsigned seen, unsigned last) { return last != 0 && has_seen && seen < last; }

struct DrawStats {
    int roads = 0, points = 0, segments = 0, ghosts = 0, mids = 0, others = 0, other_points = 0, warns = 0;
};

namespace detail {
constexpr float kLine[4] = {1.00f, 0.72f, 0.28f, 0.80f};
constexpr float kLineHot[4] = {1.00f, 0.88f, 0.15f, 0.95f};
constexpr float kFill[4] = {0.95f, 0.95f, 0.95f, 0.95f};
constexpr float kEdge[4] = {0.10f, 0.08f, 0.04f, 0.90f};
constexpr float kHot[4] = {1.00f, 0.88f, 0.15f, 1.00f};
constexpr float kJunctionFill[4] = {0.35f, 0.85f, 1.00f, 0.95f};
constexpr float kLockedFill[4] = {0.55f, 0.55f, 0.58f, 0.80f};
constexpr float kProblemFill[4] = {0.95f, 0.30f, 0.30f, 0.95f};
constexpr float kGhostCol[4] = {0.95f, 0.95f, 0.95f, 0.70f};
constexpr float kOtherLine[4] = {0.62f, 0.80f, 1.00f, 0.55f};
constexpr float kOtherFill[4] = {0.72f, 0.86f, 1.00f, 0.85f};
constexpr float kWarnRed[4] = {0.95f, 0.22f, 0.20f, 1.00f};
constexpr float kWarnAmber[4] = {1.00f, 0.72f, 0.12f, 1.00f};
constexpr float kBack[4] = {0.04f, 0.04f, 0.05f, 0.82f};
constexpr float kText[4] = {0.92f, 0.92f, 0.92f, 0.95f};

inline void Square(gz::Canvas& c, float x, float y, float h, const float fill[4], float edge_px) {
    PenRect(c, x - h - edge_px, y - h - edge_px, x + h + edge_px, y + h + edge_px, kEdge);
    PenRect(c, x - h, y - h, x + h, y + h, fill);
}

inline void Diamond(gz::Canvas& c, float x, float y, float h, const float fill[4], float edge_px) {
    const float e = h + edge_px * 1.4f;
    const float a[2] = {x, y - e}, b[2] = {x + e, y}, cc[2] = {x, y + e}, dd[2] = {x - e, y};
    gz::FillTri(c, a, b, cc, kEdge);
    gz::FillTri(c, a, cc, dd, kEdge);
    const float A[2] = {x, y - h}, B[2] = {x + h, y}, C[2] = {x, y + h}, D[2] = {x - h, y};
    gz::FillTri(c, A, B, C, fill);
    gz::FillTri(c, A, C, D, fill);
}

inline void Plus(gz::Canvas& c, float x, float y, float r, float t, const float col[4]) {
    PenLine(c, x - r, y, x + r, y, t, col);
    PenLine(c, x, y - r, x, y + r, t, col);
}

inline void Hint(gz::Canvas& c, float x, float y, const char* s, const float col[4]) { PenLabel(c, x, y, s, col); }

// Another road (`passive`): its control polygon and points, dim, on the screen and within kOtherRange.
inline void DrawOther(gz::Canvas& c, const Road& r, const RoadLayout& L, const gz::View& v, float ps, float edge, DrawStats* st) {
    const auto off = [&](float a, float b, float hi) { return (a < 0 && b < 0) || (a > hi && b > hi); };
    for (size_t i = 0; i < SegmentCount(r); ++i) {
        const SegPath path(r, i);
        for (size_t k = 0; k < path.Lines(); ++k) {
            SegPx g;
            if (!SegmentPx(v, path.At(k), path.At(k + 1), &g)) continue;
            if ((g.d0 > kOtherRange && g.d1 > kOtherRange) || off(g.px[0], g.px[2], v.w) || off(g.px[1], g.px[3], v.h)) continue;
            PenLine(c, g.px[0], g.px[1], g.px[2], g.px[3], 1.5f * ps, kOtherLine);
        }
    }
    for (size_t i = 0; i < L.pts.size(); ++i) {
        const Px& p = L.pts[i];
        if (!p.vis || p.depth > kOtherRange || p.x < 0 || p.y < 0 || p.x > v.w || p.y > v.h) continue;
        if (r.pts[i].flag == kJunction) {
            Diamond(c, p.x, p.y, kPointHalfPx * ps, kJunctionFill, edge);
        } else {
            Square(c, p.x, p.y, kPointHalfPx * 0.75f * ps, kOtherFill, edge);
        }
        ++st->other_points;
    }
    ++st->others;
}

// The text cut into lines of at most `chars` characters, at spaces.
inline std::vector<std::string> WrapText(const std::string& s, size_t chars) {
    std::vector<std::string> out;
    std::string line;
    size_t i = 0;
    while (i < s.size()) {
        size_t e = s.find(' ', i);
        if (e == std::string::npos) e = s.size();
        const std::string word = s.substr(i, e - i);
        if (!line.empty() && line.size() + 1 + word.size() > chars) out.push_back(line), line.clear();
        if (!line.empty()) line += ' ';
        line += word;
        i = e + 1;
    }
    if (!line.empty()) out.push_back(line);
    return out;
}

// The warning of a road: a triangle with an exclamation mark at the point it is about, the text beside it. A point off the screen: at the top of the screen, so it
// is seen wherever the camera looks.
inline void DrawWarn(gz::Canvas& c, const Warn& w, const gz::View& v, float ps) {
    const Px p = ProjectPoint(v, w.p);
    const bool here = p.vis && p.x > 0 && p.y > 0 && p.x < v.w && p.y < v.h;
    const float h = 12.0f * ps, x = here ? p.x : v.w * 0.5f, y = here ? std::max(p.y - 30.0f * ps, h + 2.0f) : 92.0f * ps;
    const float* col = w.error ? kWarnRed : kWarnAmber;
    const float a[2] = {x, y - h}, b[2] = {x + h * 1.1f, y + h * 0.8f}, cc[2] = {x - h * 1.1f, y + h * 0.8f};
    gz::FillTri(c, a, b, cc, col);
    PenRect(c, x - 1.2f * ps, y - h * 0.45f, x + 1.2f * ps, y + h * 0.25f, kEdge);
    PenRect(c, x - 1.2f * ps, y + h * 0.38f, x + 1.2f * ps, y + h * 0.62f, kEdge);
    const std::vector<std::string> lines = WrapText(w.text, 58);
    const float lh = c.font_px * 9.0f;
    float wide = 0;
    for (const std::string& l : lines) wide = std::max(wide, gz::LabelWidth(c, l.c_str()));
    const float tx = std::clamp(x + h * 1.5f, 4.0f, std::max(4.0f, v.w - wide - 8.0f)), ty = y - h;
    PenRect(c, tx - 5.0f, ty - 4.0f, tx + wide + 5.0f, ty + lh * static_cast<float>(lines.size()) + 2.0f, kBack);
    for (size_t i = 0; i < lines.size(); ++i) PenLabel(c, tx, ty + lh * static_cast<float>(i), lines[i].c_str(), col);
}
}  // namespace detail

// Always on top. interactive = mouse mode (hover + hints at the cursor mx, my; the "+" between the points; Shift shows the insert spot on the line). drag = the
// running drag (its road is drawn as WithDrag, with the readout), or null.
inline DrawStats DrawHandles(gz::Canvas& c, const std::vector<Road>& roads, const gz::View& v, const Drag* drag, bool interactive, float mx,
                             float my, bool shift) {
    using namespace detail;
    DrawStats st;
    const bool dragging = drag && drag->active && drag->op != Op::kRemove;
    std::vector<Road> shown;
    shown.reserve(roads.size());
    for (const Road& r : roads) shown.push_back(dragging && r.id == drag->road ? WithDrag(*drag) : r);
    std::vector<RoadLayout> lay;
    lay.reserve(shown.size());
    for (const Road& r : shown) lay.push_back(BuildLayout(r, v));
    const Hit hover = interactive && !dragging ? HitTestView(shown, lay, v, mx, my, shift) : Hit{};
    const float ps = PxScale(v), edge = std::max(1.0f, 1.5f * ps);
    for (size_t ri = 0; ri < shown.size(); ++ri)  // the other roads under the selected one
        if (shown[ri].passive) DrawOther(c, shown[ri], lay[ri], v, ps, edge, &st);
    for (size_t ri = 0; ri < shown.size(); ++ri) {
        const Road& r = shown[ri];
        if (r.passive) continue;
        const RoadLayout& L = lay[ri];
        const bool this_drag = dragging && r.id == drag->road;
        const int n = static_cast<int>(r.pts.size());
        ++st.roads;
        // control polygon
        for (size_t i = 0; i < SegmentCount(r); ++i) {
            const int j = static_cast<int>((i + 1) % r.pts.size());
            const bool hot = this_drag && (static_cast<int>(i) == drag->index || j == drag->index);
            const SegPath path(r, i);
            bool any = false;
            for (size_t k = 0; k < path.Lines(); ++k) {
                SegPx g;
                if (!SegmentPx(v, path.At(k), path.At(k + 1), &g)) continue;
                PenLine(c, g.px[0], g.px[1], g.px[2], g.px[3], (hot ? 2.5f : 2.0f) * ps, hot ? kLineHot : kLine);
                any = true;
            }
            st.segments += any;
        }
        // end ghosts (not while this road is dragged)
        for (int e = 0; e < 2 && !this_drag; ++e) {
            if (!L.ghost[e]) continue;
            const Px& end = L.pts[e == 0 ? 0 : n - 1];
            const bool hot = hover.kind == HitKind::kGhost && hover.road == static_cast<int>(ri) && hover.at_start == (e == 0);
            const float* col = hot ? kHot : kGhostCol;
            const float gx = L.ghost_px[e][0], gy = L.ghost_px[e][1];
            for (int k = 0; k < 3; ++k) {  // dashes from the end square to the ghost
                const float a = (0.22f + 0.22f * k), b = a + 0.12f;
                PenLine(c, end.x + (gx - end.x) * a, end.y + (gy - end.y) * a, end.x + (gx - end.x) * b, end.y + (gy - end.y) * b, 1.5f * ps, col);
            }
            PenRing(c, gx, gy, kGhostR * ps, 2.0f * ps, col, 20);
            Plus(c, gx, gy, kGhostR * ps * 0.55f, 2.0f * ps, col);
            ++st.ghosts;
        }
        // the "+" between the points: in mouse mode, the only time it can be pressed (not while this road is dragged)
        for (size_t i = 0; interactive && !this_drag && i < L.mids.size(); ++i) {
            if (!L.mids[i].on) continue;
            PenRing(c, L.mids[i].x, L.mids[i].y, kMidR * ps, 1.5f * ps, kGhostCol, 14);
            Plus(c, L.mids[i].x, L.mids[i].y, kMidR * ps * 0.55f, 1.5f * ps, kGhostCol);
            ++st.mids;
        }
        // squares
        for (int i = 0; i < n; ++i) {
            const Px& p = L.pts[i];
            if (!p.vis) continue;
            const bool end = !r.closed && (i == 0 || i == n - 1);
            const float h = (end ? kEndHalfPx : kPointHalfPx) * ps;
            const bool hot = (this_drag && i == drag->index) ||
                             (hover.kind == HitKind::kPoint && hover.road == static_cast<int>(ri) && hover.index == i);
            const char f = r.pts[i].flag;
            const float* fill = hot ? kHot : (f == kLocked ? kLockedFill : (f == kProblem ? kProblemFill : (f == kJunction ? kJunctionFill : kFill)));
            if (f == kJunction) {
                Diamond(c, p.x, p.y, h * 1.15f, fill, edge);
            } else {
                Square(c, p.x, p.y, h, fill, edge);
            }
            ++st.points;
        }
        if (hover.kind == HitKind::kSegment && hover.road == static_cast<int>(ri)) {  // the insert spot
            Square(c, hover.px[0], hover.px[1], kPointHalfPx * ps, kHot, edge);
            Plus(c, hover.px[0], hover.px[1], kPointHalfPx * ps * 0.7f, 1.5f * ps, kEdge);
        }
    }
    for (const Road& r : shown) {
        if (r.warn.on && !r.passive && !(dragging && r.id == drag->road)) {
            DrawWarn(c, r.warn, v, ps);
            ++st.warns;
        }
    }
    // texts
    char b[96];
    SnapHit snap;
    if (dragging) {
        const Px p = ProjectPoint(v, drag->pos);
        snap = SnapTarget(shown, *drag);
        if (snap.road >= 0) {  // the point this end will join
            const Px& t = lay[static_cast<size_t>(snap.road)].pts[static_cast<size_t>(snap.point)];
            if (t.vis) PenRing(c, t.x, t.y, 13.0f * ps, 2.5f * ps, kHot, 24);
        }
        if (p.vis) {
            if (drag->vmode || drag->vertical) {
                snprintf(b, sizeof b, "HEIGHT %+.2f M", drag->pos[1] - drag->start[1]);
            } else if (snap.road >= 0) {
                snprintf(b, sizeof b, "JOINS %s", shown[static_cast<size_t>(snap.road)].label.empty() ? "THAT ROAD" : shown[static_cast<size_t>(snap.road)].label.c_str());
            } else if (drag->op == Op::kMove) {
                snprintf(b, sizeof b, "POINT %d  %.1f M", drag->index, std::hypot(drag->pos[0] - drag->start[0], drag->pos[2] - drag->start[2]));
            } else {
                snprintf(b, sizeof b, "NEW POINT %d", drag->index);
            }
            Hint(c, p.x + 16.0f * ps, p.y + 12.0f * ps, b, kHot);
        }
    } else if (hover.Valid() && hover.road >= 0) {
        const Road& r = shown[static_cast<size_t>(hover.road)];
        const char* lbl = r.label.empty() ? "" : r.label.c_str();
        if (hover.kind == HitKind::kPoint) {
            const bool j = r.pts[static_cast<size_t>(hover.index)].flag == kJunction;
            const char* height = r.ground ? "ON THE GROUND" : "ALT: HEIGHT";  // (a road that follows the ground: no height drag)
            snprintf(b, sizeof b, shift ? "REMOVE POINT %d" : (j ? "JUNCTION POINT %d (%s, DOUBLE CLICK: UNJOIN)" : "POINT %d (%s, DEL: REMOVE)"), hover.index, height);
        } else if (hover.kind == HitKind::kGhost) {
            snprintf(b, sizeof b, "ADD POINT AT THE %s", hover.at_start ? "START" : "END");
        } else {
            snprintf(b, sizeof b, "INSERT POINT");
        }
        std::string s = b;
        if (*lbl) s += std::string("  ") + lbl;
        Hint(c, mx + 18.0f * ps, my + 14.0f * ps, s.c_str(), kText);
    }
    return st;
}

}  // namespace jc3mod::live_roads_handles_math
