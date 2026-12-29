#pragma once

// `world vegx 4 [X0 Z0 X1 Z1 ...]` (world_reload.cpp VegX; F3, build/reports/rl-r2a-dll.md §9): the grammar, and which of the engine's
// new flagged-for-delete entries a rect list keeps. VegX calls the engine's own VegetationSystemReloadAllPatches (0x140335480: it walks
// the four vegetation groups and appends {map, x, z} of every loaded, unflagged patch to the patch system's list), then keeps only the
// entries it just appended whose patch meets a rect. So one walk (the engine's) and one overlap rule (live_veg_math::PatchMeetsBox, the
// rule live_veg's FlagReaders uses). No rect = the whole landscape, as before. Pure: no game, no Windows; tested by mod/tests/rl_test.cpp.

#include <array>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "features/live_veg_math.h"

namespace jc3mod::vegx_scope_math {

struct Rect {
    double x0 = 0, z0 = 0, x1 = 0, z1 = 0;  // world metres, x0 <= x1, z0 <= z1
};

struct Args {
    int mode = 0;
    std::vector<Rect> rects;  // empty = every loaded vegetation patch
};

constexpr size_t kMaxRects = 256;     // of one command
constexpr int kNotSampled = -1000;    // lod_of's answer for a patch map whose plants do not come from the ground: left alone

// The `vegx 4` commands that cover `boxes` {x0, z0, x1, z1}, at most kMaxRects each (none for none: a vegx without a rect is the whole landscape).
inline std::vector<std::string> Commands(const std::vector<std::array<double, 4>>& boxes) {
    std::vector<std::string> out;
    for (size_t i = 0; i < boxes.size(); ++i) {
        if (i % kMaxRects == 0) out.push_back("vegx 4");
        char b[96];
        snprintf(b, sizeof b, " %.1f %.1f %.1f %.1f", boxes[i][0], boxes[i][1], boxes[i][2], boxes[i][3]);
        out.back() += b;
    }
    return out;
}

inline const char* Usage() { return "usage: vegx MODE (1-5) | vegx 4 X0 Z0 X1 Z1 [X0 Z0 X1 Z1 ...] (world metres: only the patches meeting them)"; }

// "MODE" or "4 X0 Z0 X1 Z1 [...]". Each rect's corners may come in any order. Rects only with mode 4 (the other modes rebuild the
// whole vegetation system). False + *err on anything else.
inline bool Parse(const std::string& arg, Args* a, std::string* err) {
    std::vector<double> v;
    const char* p = arg.c_str();
    char* end = nullptr;
    *a = Args{};
    const long mode = std::strtol(p, &end, 10);
    if (end == p || mode < 1 || mode > 5) return *err = Usage(), false;
    a->mode = static_cast<int>(mode);
    for (p = end;;) {
        while (*p == ' ' || *p == '\t') ++p;
        if (!*p) break;
        const double d = std::strtod(p, &end);
        if (end == p || !std::isfinite(d)) return *err = std::string("vegx: bad number at '") + p + "'", false;
        v.push_back(d);
        p = end;
    }
    if (v.empty()) return true;
    if (a->mode != 4) return *err = "vegx: rects only with mode 4", false;
    if (v.size() % 4) return *err = "vegx: rects take 4 numbers each (X0 Z0 X1 Z1)", false;
    if (v.size() / 4 > kMaxRects) return *err = "vegx: at most " + std::to_string(kMaxRects) + " rects", false;
    for (size_t i = 0; i < v.size(); i += 4)
        a->rects.push_back({std::fmin(v[i], v[i + 2]), std::fmin(v[i + 1], v[i + 3]), std::fmax(v[i], v[i + 2]), std::fmax(v[i + 1], v[i + 3])});
    return true;
}

// Does patch (x, z) of LOD `lod` meet a rect? (ox, oz: the patch system's world origin, world_size::WorldSquare)
inline bool Meets(const std::vector<Rect>& rs, int x, int z, int lod, double ox, double oz) {
    for (const Rect& r : rs)
        if (live_veg_math::PatchMeetsBox(x, z, lod, r.x0, r.z0, r.x1, r.z1, ox, oz)) return true;
    return false;
}

// E = the engine's SPatchPosition {const SPatchMap* map; int x; int z;}. Keeps, in order, the entries of [first, last) whose patch meets
// a rect and returns the new end. lod_of(map) gives the map's LOD; an entry whose LOD is unknown (< 0) is kept (the engine meant it), one of a
// kNotSampled map never.
template <class E, class LodOf>
E* KeepMeeting(E* first, E* last, const std::vector<Rect>& rs, double ox, double oz, LodOf lod_of) {
    E* out = first;
    for (E* e = first; e != last; ++e) {
        const int lod = lod_of(e->map);
        if (lod == kNotSampled) continue;
        if (lod < 0 || Meets(rs, e->x, e->z, lod, ox, oz)) *out++ = *e;
    }
    return out;
}

}  // namespace jc3mod::vegx_scope_math
