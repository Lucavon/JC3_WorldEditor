#pragma once
// Rigid transforms of selection groups (docs/work-plans/ingame-gizmos.md §8.2 B-5): a prefab's parts are separate game objects; the gizmo
// works on the primary's frame, and every part follows by the primary's transform delta. Game-independent (mod/tests/sel_test.cpp).
// Matrices are 16 floats, row-major, rows 0..2 = the axes, row 3 = the position (a point p becomes p * M).
#include <cmath>
#include <cstring>

namespace jc3mod::group {

// out = a * b (a applied first). `out` may not alias a or b.
inline void Mul(const float a[16], const float b[16], float out[16]) {
    for (int r = 0; r < 4; ++r) {
        for (int c = 0; c < 4; ++c) {
            float s = 0;
            for (int k = 0; k < 4; ++k) s += a[r * 4 + k] * b[k * 4 + c];
            out[r * 4 + c] = s;
        }
    }
}

// Inverse of a rigid matrix (orthonormal rotation rows + translation): R^T, -t R^T. A uniformly scaled rotation is handled too
// (rows divided by their squared length), a degenerate row gives false.
inline bool RigidInverse(const float m[16], float out[16]) {
    float inv_sq[3];
    for (int r = 0; r < 3; ++r) {
        const float l2 = m[r * 4] * m[r * 4] + m[r * 4 + 1] * m[r * 4 + 1] + m[r * 4 + 2] * m[r * 4 + 2];
        if (!(l2 > 1e-12f)) return false;
        inv_sq[r] = 1.0f / l2;
    }
    memset(out, 0, 16 * sizeof(float));
    for (int r = 0; r < 3; ++r) {
        for (int c = 0; c < 3; ++c) out[c * 4 + r] = m[r * 4 + c] * inv_sq[r];  // transpose, row scale undone
    }
    for (int c = 0; c < 3; ++c) {
        out[12 + c] = -(m[12] * out[c] + m[13] * out[4 + c] + m[14] * out[8 + c]);
    }
    out[15] = 1.0f;
    return true;
}

// The matrix of a part after its primary went from `prim_start` to `prim_new`: the part keeps its place relative to the primary.
inline bool FollowPrimary(const float prim_start[16], const float prim_new[16], const float part_start[16], float part_new[16]) {
    float inv[16], rel[16];
    if (!RigidInverse(prim_start, inv)) return false;
    Mul(part_start, inv, rel);   // part in the primary's frame
    Mul(rel, prim_new, part_new);
    return true;
}

}  // namespace jc3mod::group
