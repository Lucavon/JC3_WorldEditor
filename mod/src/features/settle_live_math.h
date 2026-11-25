#pragma once

// SL (docs/research/SL_settlements_live.md): the pure pieces of `settle` (settle_live.cpp), header-only for tests/sl_test.cpp.
// Border fields as the vanilla exporter wrote them (tools/re/region_place.py border_fields, checked on every vanilla region /
// province): the closed loop + its first 3 points repeated, (x, y, z, tension) per point; Center = mean of all listed points
// (repeats included), RadiusSq = max XZ distance^2 from Center, Clockwise = shoelace area in (x, z) > 0.

#include <cmath>
#include <cstdlib>
#include <string>
#include <vector>

namespace jc3mod::settle_live_math {

constexpr size_t kMinPoints = 4;     // the engine's containment test (0x140d278d0) needs >= 4 spline points
constexpr size_t kMaxPoints = 1024;  // our own bound (vanilla regions have < 200)

struct Fields {
    std::vector<float> floats;  // x, y, z, tension per point, loop + first 3 again
    bool clockwise = false;
    float center[3] = {};
    float radius_sq = 0;
};

// xz = x0, z0, x1, z1, ... (the open loop, no repeat). False + err when it is too short or not finite.
inline bool BorderFields(const std::vector<double>& xz, double y, double tension, Fields* f, std::string* err) {
    if (xz.size() % 2 != 0) return *err = "border needs x z pairs", false;
    const size_t n = xz.size() / 2;
    if (n < kMinPoints) return *err = "border needs >= 4 points", false;
    if (n > kMaxPoints) return *err = "border has more than 1024 points", false;
    for (double v : xz) {
        if (!std::isfinite(v) || std::fabs(v) > 1e6) return *err = "border point not finite", false;
    }
    if (!std::isfinite(y) || !std::isfinite(tension)) return *err = "border y / tension not finite", false;
    f->floats.clear();
    double cx = 0, cz = 0;
    const size_t m = n + 3;
    for (size_t k = 0; k < m; ++k) {
        const size_t i = k % n;
        f->floats.insert(f->floats.end(), {float(xz[2 * i]), float(y), float(xz[2 * i + 1]), float(tension)});
        cx += xz[2 * i], cz += xz[2 * i + 1];
    }
    cx /= double(m), cz /= double(m);
    double r2 = 0, area = 0;
    for (size_t k = 0; k < m; ++k) {
        const size_t i = k % n;
        const double dx = xz[2 * i] - cx, dz = xz[2 * i + 1] - cz;
        r2 = std::fmax(r2, dx * dx + dz * dz);
    }
    for (size_t i = 0; i < n; ++i) {
        const size_t j = (i + 1) % n;
        area += xz[2 * i] * xz[2 * j + 1] - xz[2 * j] * xz[2 * i + 1];
    }
    f->clockwise = area / 2 > 0;
    f->center[0] = float(cx), f->center[1] = float(y), f->center[2] = float(cz);
    f->radius_sq = float(r2);
    return true;
}

// The open loop (x, z pairs) of record Border floats: drops the 3 repeated points when they are there.
inline std::vector<double> LoopOf(const std::vector<float>& floats) {
    std::vector<double> xz;
    const size_t n = floats.size() / 4;
    size_t keep = n;
    if (n >= 7) {
        bool rep = true;
        for (size_t k = 0; k < 3 && rep; ++k) {
            rep = floats[4 * (n - 3 + k)] == floats[4 * k] && floats[4 * (n - 3 + k) + 2] == floats[4 * k + 2];
        }
        if (rep) keep = n - 3;
    }
    for (size_t i = 0; i < keep; ++i) xz.push_back(floats[4 * i]), xz.push_back(floats[4 * i + 2]);
    return xz;
}

// Every point and the centre moved by (dx, dz).
inline void Translate(Fields* f, double dx, double dz) {
    for (size_t i = 0; i + 3 < f->floats.size(); i += 4) f->floats[i] = float(f->floats[i] + dx), f->floats[i + 2] = float(f->floats[i + 2] + dz);
    f->center[0] = float(f->center[0] + dx), f->center[2] = float(f->center[2] + dz);
}

// Parses args[from..] as numbers. False when one is not a number.
inline bool Numbers(const std::vector<std::string>& a, size_t from, std::vector<double>* out) {
    out->clear();
    for (size_t i = from; i < a.size(); ++i) {
        char* end = nullptr;
        const double v = strtod(a[i].c_str(), &end);
        if (a[i].empty() || *end) return false;
        out->push_back(v);
    }
    return true;
}

// Record ID text: 16 hex digits (optionally 0x) -> u64.
inline bool ParseId(const std::string& s, unsigned long long* id) {
    const char* p = s.c_str();
    if (s.size() > 2 && (s[1] == 'x' || s[1] == 'X')) p += 2;
    char* end = nullptr;
    *id = strtoull(p, &end, 16);
    return *p && !*end;
}

// A NAME argument: the link splits on spaces, so a record name like "Vico Gamba" comes as "Vico%20Gamba" (%XX = that byte).
inline std::string Unescape(const std::string& s) {
    std::string o;
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '%' && i + 2 < s.size()) {
            const std::string hx = s.substr(i + 1, 2);
            char* end = nullptr;
            const long v = strtol(hx.c_str(), &end, 16);
            if (!*end) {
                o += char(v);
                i += 2;
                continue;
            }
        }
        o += s[i];
    }
    return o;
}

// SObjectID in memory = 4 u16 (id >> 48, id >> 32, id >> 16, id) of the file's packed u64 record ID (FUN_140032b80); read as one
// little-endian u64 the halves come out reversed.
inline unsigned long long MemId(unsigned long long file_id) {
    const unsigned long long s0 = (file_id >> 48) & 0xffff, s1 = (file_id >> 32) & 0xffff, s2 = (file_id >> 16) & 0xffff, s3 = file_id & 0xffff;
    return s0 | (s1 << 16) | (s2 << 32) | (s3 << 48);
}
inline unsigned long long FileId(unsigned long long mem) { return MemId(mem); }  // the same swap both ways

// The XZ containment test of the engine (0x140d278d0) on the polyline of the points (the spline itself is close to it): within
// 1.5 x RadiusSq of the centre, then the sign of the cross product at the nearest segment. Used for the reply's province check.
inline bool Inside(const Fields& f, double x, double z) {
    const size_t n = f.floats.size() / 4;
    if (n < kMinPoints) return false;
    const double ddx = x - f.center[0], ddz = z - f.center[2];
    if (ddx * ddx + ddz * ddz > 1.5 * f.radius_sq) return false;
    double best = 1e300, c = 0;
    for (size_t i = 0; i + 1 < n; ++i) {
        const double ax = f.floats[4 * i], az = f.floats[4 * i + 2], bx = f.floats[4 * i + 4], bz = f.floats[4 * i + 6];
        const double dx = bx - ax, dz = bz - az, l2 = dx * dx + dz * dz;
        double t = l2 > 0 ? ((x - ax) * dx + (z - az) * dz) / l2 : 0;
        t = t < 0 ? 0 : t > 1 ? 1 : t;
        const double px = ax + t * dx - x, pz = az + t * dz - z, d = px * px + pz * pz;
        if (d < best) best = d, c = dx * (z - az) - dz * (x - ax);
    }
    return f.clockwise ? c > 0 : c < 0;
}

}  // namespace jc3mod::settle_live_math
