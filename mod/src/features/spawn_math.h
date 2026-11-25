#pragma once
// DV (docs/editor-roadmap.md DV): pure helpers of the positioned spawn (`spawn at X Y Z HEADING TAGS`), header-only so
// mod/tests/d1_test.cpp checks them without the game.

#include <cmath>
#include <cstdlib>
#include <string>
#include <vector>

namespace jc3mod::features::spawn_math {

// The yaw-only world matrix (row major, translation in 12..14) of something facing HEADING degrees (0 = north = -Z,
// 90 = east = +X, the harness `tp` convention). Rows as npc_spawn builds them: right = (F.z, 0, -F.x), up, forward F.
inline void HeadingMatrix(float x, float y, float z, float heading_deg, float out[16]) {
    const float h = heading_deg * 3.14159265358979f / 180.0f;
    const float fx = std::sin(h), fz = -std::cos(h);
    for (int i = 0; i < 16; ++i) out[i] = 0.0f;
    out[0] = fz;
    out[2] = -fx;
    out[5] = 1.0f;
    out[8] = fx;
    out[10] = fz;
    out[12] = x;
    out[13] = y;
    out[14] = z;
    out[15] = 1.0f;
}

inline bool ParseNumber(const std::string& s, float* v) {
    char* end = nullptr;
    *v = std::strtof(s.c_str(), &end);
    return end && *end == 0 && !s.empty() && std::isfinite(*v);
}

// `spawn at X Y Z HEADING TAGS` (a = the command's words). TAGS: a spawn-tag expression without spaces
// ("vehicle,ground,car,civilian"; '-' / '!' negates). False + *err when malformed.
inline bool ParseSpawnAt(const std::vector<std::string>& a, float* x, float* y, float* z, float* heading, std::string* tags,
                         std::string* err) {
    if (a.size() != 7 || a[1] != "at") {
        *err = "usage: spawn at X Y Z HEADING TAGS  (heading 0 = north, 90 = east; tags e.g. vehicle,ground,car,civilian)";
        return false;
    }
    if (!ParseNumber(a[2], x) || !ParseNumber(a[3], y) || !ParseNumber(a[4], z) || !ParseNumber(a[5], heading)) {
        *err = "spawn at: X Y Z HEADING must be numbers";
        return false;
    }
    if (a[6].empty() || a[6].size() > 95 || a[6].find_first_of("\"\\") != std::string::npos) {
        *err = "spawn at: tags must be 1..95 characters, no quotes";
        return false;
    }
    *tags = a[6];
    return true;
}

}  // namespace jc3mod::features::spawn_math
