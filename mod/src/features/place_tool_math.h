#pragma once
// In-game click-to-place (S3D-P, docs/live-spawn.md "In-game placer"): the game-independent maths and text formats, so
// mod/tests/place_test.cpp checks them offline. No game code in here.
//
// Conventions follow the editor (godot/editor/core/transforms.gd): yaw / tilt / roll in degrees, rotation rows R = Rx(roll) * Rz(tilt) * Ry(yaw)
// (row vectors; row 0 = the model's +X in the world, row 1 = its up, row 2 = +Z), yaw 90 turns +X towards -Z (north). A world matrix is 16
// floats, row-major, rows = axes, row 3 = position (pick_math.h).
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

namespace jc3mod::place {

constexpr float kDeg = 0.017453292519943295f;
constexpr float kRad = 57.29577951308232f;

// --- the search box -----------------------------------------------------------------------------------------------------

constexpr int kVkBack = 0x08, kVkReturn = 0x0D, kVkSpace = 0x20, kVkPrior = 0x21, kVkNext = 0x22, kVkEscape = 0x1B;

// The character a key puts into the search box (lower case), 0 = not a text key. Letters, digits, space, '-' and '_' (shift + '-').
inline char CharOfVk(int vk, bool shift) {
    if (vk >= 'A' && vk <= 'Z') return static_cast<char>(vk - 'A' + 'a');
    if (vk >= '0' && vk <= '9') return static_cast<char>(vk);
    if (vk >= 0x60 && vk <= 0x69) return static_cast<char>('0' + (vk - 0x60));  // numpad digits
    if (vk == kVkSpace) return ' ';
    if (vk == 0xBD) return shift ? '_' : '-';  // VK_OEM_MINUS
    return 0;
}

struct TextField {
    std::string s;
    static constexpr size_t kMax = 40;
    // True when the text changed. Backspace removes one character, Ctrl+Backspace everything.
    bool Key(int vk, bool shift, bool ctrl) {
        if (vk == kVkBack) {
            if (s.empty()) return false;
            if (ctrl) s.clear();
            else s.pop_back();
            return true;
        }
        const char c = CharOfVk(vk, shift);
        if (!c || s.size() >= kMax) return false;
        if (c == ' ' && (s.empty() || s.back() == ' ')) return false;  // no leading / doubled blanks
        s.push_back(c);
        return true;
    }
};

// --- text on the link (one whitespace-free token per field) -----------------------------------------------------------

inline bool Safe(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '.' || c == '-' || c == '/' || c == ':' || c == ',';
}
inline std::string Enc(const std::string& s) {
    std::string o;
    for (unsigned char c : s) {
        if (Safe(c)) {
            o.push_back(static_cast<char>(c));
        } else {
            char b[4];
            snprintf(b, sizeof b, "%%%02X", c);
            o += b;
        }
    }
    return o;
}
inline int Hex1(char c) { return c >= '0' && c <= '9' ? c - '0' : (c >= 'a' && c <= 'f' ? c - 'a' + 10 : (c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1)); }
inline std::string Dec(const std::string& s) {
    std::string o;
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '%' && i + 2 < s.size() && Hex1(s[i + 1]) >= 0 && Hex1(s[i + 2]) >= 0) {
            o.push_back(static_cast<char>(Hex1(s[i + 1]) * 16 + Hex1(s[i + 2])));
            i += 2;
        } else {
            o.push_back(s[i]);
        }
    }
    return o;
}

// One catalogue entry as the editor sends it: key|label|category|uses|minx,miny,minz,maxx,maxy,maxz|WxH:RRGGBBAA... (each field Enc'd; the box and
// the thumbnail may be "-"). The thumbnail is a tiny mosaic (the editor downsamples its preview PNG), drawn as filled cells.
struct Entry {
    std::string key, label, cat;
    int n = 0;
    bool has_box = false;
    float box[6] = {};
    int tw = 0, th = 0;
    std::vector<uint8_t> rgba;  // tw * th * 4
    std::string kind = "prop";  // prop | prefab (a user prefab: key = "prefab:<id>") | cat (a category row: key = "cat:<category>") | road (a road
                                // type: key = "road:<preset>"; every click is a point of a new road)
    std::string png;            // the editor's full-size preview PNG (same PC): the high-resolution panel decodes it itself; empty = none
};

inline std::vector<std::string> Split(const std::string& s, char sep) {
    std::vector<std::string> out;
    size_t a = 0;
    for (;;) {
        const size_t b = s.find(sep, a);
        out.push_back(s.substr(a, b == std::string::npos ? std::string::npos : b - a));
        if (b == std::string::npos) break;
        a = b + 1;
    }
    return out;
}

inline bool ParseEntry(const std::string& tok, Entry* e) {
    const std::vector<std::string> f = Split(tok, '|');
    if (f.size() < 4 || f[0].empty()) return false;
    *e = Entry();
    e->key = Dec(f[0]);
    e->label = Dec(f[1]);
    e->cat = Dec(f[2]);
    e->n = atoi(f[3].c_str());
    if (f.size() > 4 && f[4] != "-" && !f[4].empty()) {
        const std::vector<std::string> v = Split(f[4], ',');
        if (v.size() == 6) {
            for (int i = 0; i < 6; ++i) e->box[i] = static_cast<float>(atof(v[static_cast<size_t>(i)].c_str()));
            e->has_box = e->box[3] >= e->box[0] && e->box[4] >= e->box[1] && e->box[5] >= e->box[2];
            for (float x : e->box) e->has_box = e->has_box && std::isfinite(x);
        }
    }
    if (f.size() > 5 && f[5] != "-" && !f[5].empty()) {
        const size_t x = f[5].find('x'), c = f[5].find(':');
        if (x != std::string::npos && c != std::string::npos && x < c) {
            const int w = atoi(f[5].substr(0, x).c_str()), h = atoi(f[5].substr(x + 1, c - x - 1).c_str());
            const std::string hex = f[5].substr(c + 1);
            if (w > 0 && h > 0 && w <= 32 && h <= 32 && hex.size() == static_cast<size_t>(w * h * 8)) {
                e->tw = w, e->th = h;
                e->rgba.resize(static_cast<size_t>(w * h * 4));
                for (size_t i = 0; i < e->rgba.size(); ++i) {
                    const int hi = Hex1(hex[i * 2]), lo = Hex1(hex[i * 2 + 1]);
                    if (hi < 0 || lo < 0) {
                        e->tw = e->th = 0;
                        e->rgba.clear();
                        break;
                    }
                    e->rgba[i] = static_cast<uint8_t>(hi * 16 + lo);
                }
            }
        }
    }
    if (f.size() > 6 && f[6] != "-" && !f[6].empty()) e->png = Dec(f[6]);
    if (f.size() > 7 && !f[7].empty() && f[7] != "-") e->kind = Dec(f[7]);
    return true;
}

// --- orientation ----------------------------------------------------------------------------------------------------------

struct Euler {
    float yaw = 0, tilt = 0, roll = 0;  // degrees
};

// R = Rx(roll) * Rz(tilt) * Ry(yaw), rows as in transforms.gd rot3: r[0..2] = the model's X axis in the world, r[3..5] = Y (up), r[6..8] = Z.
inline void Rot3Rows(const Euler& e, float r[9]) {
    const float y = e.yaw * kDeg, p = e.tilt * kDeg, q = e.roll * kDeg;
    const float cy = cosf(y), sy = sinf(y), cp = cosf(p), sp = sinf(p), cr = cosf(q), sr = sinf(q);
    const float ry[9] = {cy, 0, -sy, 0, 1, 0, sy, 0, cy};
    const float rz[9] = {cp, sp, 0, -sp, cp, 0, 0, 0, 1};
    const float rx[9] = {1, 0, 0, 0, cr, sr, 0, -sr, cr};
    float t[9];
    for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 3; ++j) {
            t[i * 3 + j] = rx[i * 3] * rz[j] + rx[i * 3 + 1] * rz[3 + j] + rx[i * 3 + 2] * rz[6 + j];
        }
    }
    for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 3; ++j) r[i * 3 + j] = t[i * 3] * ry[j] + t[i * 3 + 1] * ry[3 + j] + t[i * 3 + 2] * ry[6 + j];
    }
}

// The tilt and roll that put the model's up axis onto surface normal n (unit, n.y > 0) when it faces `yaw`; the angle between up and the
// result is limited to max_deg (a wall is not laid flat). False when n is unusable (not finite, pointing down): *e keeps tilt = roll = 0.
inline bool AlignToNormal(const float n_in[3], float yaw, float max_deg, Euler* e) {
    e->yaw = yaw;
    e->tilt = e->roll = 0;
    float n[3] = {n_in[0], n_in[1], n_in[2]};
    const float l = sqrtf(n[0] * n[0] + n[1] * n[1] + n[2] * n[2]);
    if (!std::isfinite(l) || l < 1e-4f) return false;
    for (float& v : n) v /= l;
    if (n[1] <= 0.02f) return false;
    const float ang = acosf(std::min(1.0f, n[1]));
    const float lim = std::max(0.0f, max_deg) * kDeg;
    if (ang > lim) {
        const float h = sqrtf(n[0] * n[0] + n[2] * n[2]);
        const float s = sinf(lim);
        n[0] = n[0] / h * s, n[2] = n[2] / h * s, n[1] = cosf(lim);
    }
    const float cy = cosf(yaw * kDeg), sy = sinf(yaw * kDeg);
    const float a = n[0] * cy - n[2] * sy;  // along the model's heading
    const float c = n[0] * sy + n[2] * cy;  // across it
    e->roll = asinf(std::max(-1.0f, std::min(1.0f, c))) * kRad;
    e->tilt = atan2f(-a, n[1]) * kRad;
    return true;
}

// World matrix of a model standing at `pos` (its origin) with orientation e.
inline void PoseMatrix(const Euler& e, const float pos[3], float m[16]) {
    float r[9];
    Rot3Rows(e, r);
    for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 3; ++j) m[i * 4 + j] = r[i * 3 + j];
        m[i * 4 + 3] = 0;
        m[12 + i] = pos[i];
    }
    m[15] = 1;
}

// Where the model's origin goes so its bottom (box min y, in the model's own up direction) rests on the surface point `hit`.
inline void OriginForHit(const Entry& e, const Euler& o, const float hit[3], float out[3]) {
    float r[9];
    Rot3Rows(o, r);
    const float lift = e.has_box ? std::max(-50.0f, std::min(50.0f, -e.box[1])) : 0.0f;
    for (int i = 0; i < 3; ++i) out[i] = hit[i] + r[3 + i] * lift;
}

// --- the line of a road being drawn (the editor owns it: `place line X Y Z X Y Z ...`) ------------------------------------------------
constexpr float kLineClose = 4.0f;  // m, as the editor's GameRoadDraw: a click this close to the first point closes the loop (LiveRoads.GAME_SNAP_M),
constexpr float kLineEnd = 1.0f;    // one this close to the last point ends the line (SAME_POINT_M)
struct LinePoint {
    float p[3];
};

// The numbers of `words` from index `from` on as points. False (out untouched) when one is no finite number or they are no whole points.
inline bool ParseLine(const std::vector<std::string>& words, size_t from, std::vector<LinePoint>* out) {
    if (words.size() < from || (words.size() - from) % 3 != 0) return false;
    std::vector<LinePoint> v((words.size() - from) / 3);
    for (size_t i = from; i < words.size(); ++i) {
        char* e;
        const float f = strtof(words[i].c_str(), &e);
        if (e == words[i].c_str() || *e || !std::isfinite(f)) return false;
        v[(i - from) / 3].p[(i - from) % 3] = f;
    }
    *out = std::move(v);
    return true;
}

inline float FlatDist(const float a[3], const float b[3]) { return std::hypot(a[0] - b[0], a[2] - b[2]); }

// What a click at `at` does to the line (the ghost's label): the first point, the next one, the loop closed, or the end.
inline const char* LineClick(const std::vector<LinePoint>& line, const float at[3]) {
    if (line.empty()) return "click the first point";
    if (line.size() >= 2 && FlatDist(line.back().p, at) <= kLineEnd) return "click to finish";
    if (line.size() >= 3 && FlatDist(line.front().p, at) <= kLineClose) return "click to close the loop";
    return "click the next point";
}

// Length seen from above, on to `at`.
inline float LineLength(const std::vector<LinePoint>& line, const float at[3]) {
    float s = 0;
    for (size_t i = 1; i < line.size(); ++i) s += FlatDist(line[i - 1].p, line[i].p);
    return line.empty() ? 0.0f : s + FlatDist(line.back().p, at);
}

inline float Wrap360(float a) {
    a = fmodf(a, 360.0f);
    return a < 0 ? a + 360.0f : a;
}
inline float SnapTo(float v, float step) { return step > 0 ? roundf(v / step) * step : v; }

// The yaw (editor convention) that makes a model face the horizontal direction (dx, dz): +X along it.
inline float YawFacing(float dx, float dz) { return Wrap360(atan2f(-dz, dx) * kRad); }

// Eight corners of the model's box (min xyz, max xyz in the model's space) in the world, and the 12 edges as corner index pairs.
inline void BoxCorners(const float box[6], const float m[16], float out[8][3]) {
    for (int c = 0; c < 8; ++c) {
        const float p[3] = {box[(c & 1) ? 3 : 0], box[(c & 2) ? 4 : 1], box[(c & 4) ? 5 : 2]};
        for (int i = 0; i < 3; ++i) out[c][i] = p[0] * m[i] + p[1] * m[4 + i] + p[2] * m[8 + i] + m[12 + i];
    }
}
constexpr int kBoxEdges[12][2] = {{0, 1}, {2, 3}, {4, 5}, {6, 7}, {0, 2}, {1, 3}, {4, 6}, {5, 7}, {0, 4}, {1, 5}, {2, 6}, {3, 7}};

// The box drawn when a model has no preview dimensions: 1 m cube standing on its origin.
inline void DefaultBox(float box[6]) {
    const float b[6] = {-0.5f, 0.0f, -0.5f, 0.5f, 1.0f, 0.5f};
    memcpy(box, b, sizeof b);
}

// --- scatter ------------------------------------------------------------------------------------------------------------

struct Rng {
    uint32_t s = 2463534242u;
    explicit Rng(uint32_t seed = 2463534242u) : s(seed ? seed : 1u) {}
    uint32_t Next() {
        s ^= s << 13;
        s ^= s >> 17;
        s ^= s << 5;
        return s;
    }
    float Unit() { return static_cast<float>(Next() >> 8) / 16777216.0f; }  // [0, 1)
};
// A uniformly distributed point of the disc of radius r.
inline void DiscPoint(Rng& g, float r, float* dx, float* dz) {
    const float a = g.Unit() * 6.283185307f, d = r * sqrtf(g.Unit());
    *dx = cosf(a) * d, *dz = sinf(a) * d;
}

// --- panel layout (device pixels, top-left origin; u = pixels per font pixel) -----------------------------------------------

constexpr int kMaxRows = 14;
struct PanelLayout {
    float x0 = 0, y0 = 0, x1 = 0, y1 = 0;
    float title[4] = {}, close[4] = {}, search[4] = {};
    float tab_all[4] = {}, tab_recent[4] = {}, cat_prev[4] = {}, cat_name[4] = {}, cat_next[4] = {};
    float prev[4] = {}, next[4] = {}, page[4] = {};
    int rows = 0;
    float row[kMaxRows][4] = {};
    float thumb = 0, cell = 0, u = 1;
};
enum PanelHit { kHitNone = -1, kHitPanel = -2, kHitClose = -3, kHitSearch = -4, kHitAll = -5, kHitRecent = -6, kHitCatPrev = -7, kHitCatNext = -8, kHitPrev = -9, kHitNext = -10 };

inline void Set4(float r[4], float a, float b, float c, float d) { r[0] = a, r[1] = b, r[2] = c, r[3] = d; }
inline bool In4(const float r[4], float x, float y) { return x >= r[0] && x < r[2] && y >= r[1] && y < r[3]; }

inline PanelLayout MakePanelLayout(float w, float h, float u) {
    PanelLayout L;
    L.u = u;
    const float cw = 6 * u, ch = 7 * u, pad = 3 * u;
    L.thumb = 18 * u;
    L.cell = L.thumb / 8.0f;
    const float row_h = L.thumb + 2 * pad;
    const float pw = 2 * pad + 36 * cw;
    L.x0 = 2 * pad, L.y0 = 14 * u + 12 * pad;  // under the icon bar
    L.x1 = std::min(L.x0 + pw, w - 2 * pad);
    float y = L.y0 + pad;
    Set4(L.title, L.x0 + pad, y, L.x1 - 4 * cw - 2 * pad, y + ch + pad);
    Set4(L.close, L.x1 - 3 * cw - pad, y, L.x1 - pad, y + ch + pad);
    y += ch + 2 * pad;
    Set4(L.search, L.x0 + pad, y, L.x1 - pad, y + ch + 2 * pad);
    y += ch + 3 * pad;
    Set4(L.tab_all, L.x0 + pad, y, L.x0 + pad + 5 * cw, y + ch + 2 * pad);
    Set4(L.tab_recent, L.tab_all[2] + pad, y, L.tab_all[2] + pad + 8 * cw, y + ch + 2 * pad);
    Set4(L.cat_prev, L.tab_recent[2] + pad, y, L.tab_recent[2] + pad + 3 * cw, y + ch + 2 * pad);
    Set4(L.cat_next, L.x1 - pad - 3 * cw, y, L.x1 - pad, y + ch + 2 * pad);
    Set4(L.cat_name, L.cat_prev[2] + pad, y, L.cat_next[0] - pad, y + ch + 2 * pad);
    y += ch + 3 * pad;
    const float foot = ch + 3 * pad;
    int rows = static_cast<int>((h * 0.92f - y - foot) / row_h);
    rows = std::max(3, std::min(kMaxRows, rows));
    L.rows = rows;
    for (int i = 0; i < rows; ++i) {
        Set4(L.row[i], L.x0 + pad, y, L.x1 - pad, y + row_h - 1);
        y += row_h;
    }
    Set4(L.prev, L.x0 + pad, y, L.x0 + pad + 6 * cw, y + ch + 2 * pad);
    Set4(L.next, L.x1 - pad - 6 * cw, y, L.x1 - pad, y + ch + 2 * pad);
    Set4(L.page, L.prev[2] + pad, y, L.next[0] - pad, y + ch + 2 * pad);
    L.y1 = y + ch + 3 * pad;
    return L;
}

// What is under (x, y): a row index >= 0, one of PanelHit, or kHitNone outside the panel.
inline int PanelHitTest(const PanelLayout& L, float x, float y) {
    if (x < L.x0 || x >= L.x1 || y < L.y0 || y >= L.y1) return kHitNone;
    if (In4(L.close, x, y)) return kHitClose;
    if (In4(L.search, x, y)) return kHitSearch;
    if (In4(L.tab_all, x, y)) return kHitAll;
    if (In4(L.tab_recent, x, y)) return kHitRecent;
    if (In4(L.cat_prev, x, y)) return kHitCatPrev;
    if (In4(L.cat_next, x, y)) return kHitCatNext;
    if (In4(L.prev, x, y)) return kHitPrev;
    if (In4(L.next, x, y)) return kHitNext;
    for (int i = 0; i < L.rows; ++i) {
        if (In4(L.row[i], x, y)) return i;
    }
    return kHitPanel;
}

}  // namespace jc3mod::place
