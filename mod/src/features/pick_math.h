#pragma once
// D1 maths shared by live_objects.cpp and the offline tests (mod/tests/d1_test.cpp): no game code in here.
// Conventions: matrices are 16 floats, row-major with row vectors (rows = right, up, Z, translation), as the game's
// CMatrix4f, the `.blo` `world` property and base_edit `world` (docs/modmerge.md). The camera looks along -Z (row 2
// negated, camera_math.h). Screen U, V in 0..1 from the top-left corner; (0.5, 0.5) = the centre (crosshair).
#include <cmath>
#include <cstdint>
#include <cstring>
#include <map>
#include <mutex>

namespace jc3mod::pick_math {

// Unit ray from a camera world matrix through screen point (u, v). fov_v = vertical field of view in radians, aspect =
// width / height. origin = the camera position.
inline bool RayFromCamera(const float m[16], float fov_v, float aspect, float u, float v, float origin[3], float dir[3]) {
    if (!(fov_v > 0.0f && fov_v < 3.1f) || !(aspect > 0.1f && aspect < 10.0f)) return false;
    const float t = tanf(fov_v * 0.5f);
    const float x = (2.0f * u - 1.0f) * t * aspect, y = (1.0f - 2.0f * v) * t;
    float d[3];
    for (int i = 0; i < 3; ++i) d[i] = m[i] * x + m[4 + i] * y - m[8 + i];
    const float l = sqrtf(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]);
    if (!(l > 1e-6f)) return false;
    for (int i = 0; i < 3; ++i) dir[i] = d[i] / l, origin[i] = m[12 + i];
    return true;
}

// SObjectID as the game keeps it (CGameObject +0xa6, the 8 bytes of the `_object_id` property: u32 a, then u32 b whose
// low half completes the 48-bit name hash and whose high half is the user data, 0 for 99.96 % of vanilla objects).
// objectid48 (the merger's and objects.json's form) = (a << 16) | (b & 0xFFFF).
inline uint64_t Oid48FromKey(uint64_t key) {
    const uint64_t a = key & 0xffffffffull, b = key >> 32;
    return (a << 16) | (b & 0xffff);
}
inline uint16_t UserDataOfKey(uint64_t key) { return static_cast<uint16_t>(key >> 48); }
inline uint64_t KeyFromOid48(uint64_t oid48, uint16_t user_data = 0) {
    const uint64_t a = (oid48 >> 16) & 0xffffffffull, lo = oid48 & 0xffff;
    return a | (lo << 32) | (static_cast<uint64_t>(user_data) << 48);
}

// CGameObjectMap::SObjectIDHasher (traced in CGameObject::SetObjectIDAndAlias 0x140503570): the four u16 words of the key
// in reverse order (word 0 most significant), then Thomas Wang's 64-bit mix. bucket = hash & (bucket_count - 1).
inline uint64_t ObjMapHash(uint64_t key) {
    const uint64_t w0 = key & 0xffff, w1 = (key >> 16) & 0xffff, w2 = (key >> 32) & 0xffff, w3 = key >> 48;
    uint64_t k = (w0 << 48) | (w1 << 32) | (w2 << 16) | w3;
    k = k * 0x200000ull + ~k;
    k = (k >> 24 ^ k) * 0x109ull;
    k = (k >> 14 ^ k) * 0x15ull;
    return (k >> 28 ^ k) * 0x80000001ull;
}

// out = a * b (row vectors: a point is transformed by a first, then b). out may not alias a or b.
inline void Mul(const float a[16], const float b[16], float out[16]) {
    for (int r = 0; r < 4; ++r) {
        for (int c = 0; c < 4; ++c) {
            float s = 0;
            for (int k = 0; k < 4; ++k) s += a[r * 4 + k] * b[k * 4 + c];
            out[r * 4 + c] = s;
        }
    }
}

// Inverse of a rigid matrix (orthonormal rotation rows + translation).
inline void InverseRigid(const float m[16], float out[16]) {
    for (int r = 0; r < 3; ++r) {
        for (int c = 0; c < 3; ++c) out[r * 4 + c] = m[c * 4 + r];
        out[r * 4 + 3] = 0;
    }
    for (int c = 0; c < 3; ++c) out[12 + c] = -(m[12] * out[c] + m[13] * out[4 + c] + m[14] * out[8 + c]);
    out[15] = 1;
}

// Gram-Schmidt on the rotation rows (X kept, Y made orthogonal, Z = X x Y), column 3 = (0,0,0,1). False when degenerate or
// not finite. *max_err = the largest deviation of the input rows from orthonormal (unit length, perpendicular).
inline bool OrthoNormalize(const float in[16], float out[16], float* max_err) {
    for (int i = 0; i < 16; ++i) {
        if (!std::isfinite(in[i])) return false;
    }
    const float* x = in;
    const float* y = in + 4;
    const float* z = in + 8;
    auto dot = [](const float* a, const float* b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; };
    float err = 0;
    for (const float* r : {x, y, z}) err = fmaxf(err, fabsf(sqrtf(dot(r, r)) - 1.0f));
    err = fmaxf(err, fmaxf(fabsf(dot(x, y)), fmaxf(fabsf(dot(x, z)), fabsf(dot(y, z)))));
    if (max_err) *max_err = err;
    float X[3] = {x[0], x[1], x[2]};
    float lx = sqrtf(dot(X, X));
    if (lx < 1e-6f) return false;
    for (float& v : X) v /= lx;
    float Y[3] = {y[0], y[1], y[2]};
    const float d = dot(X, Y);
    for (int i = 0; i < 3; ++i) Y[i] -= d * X[i];
    const float ly = sqrtf(dot(Y, Y));
    if (ly < 1e-6f) return false;
    for (float& v : Y) v /= ly;
    float Z[3] = {X[1] * Y[2] - X[2] * Y[1], X[2] * Y[0] - X[0] * Y[2], X[0] * Y[1] - X[1] * Y[0]};
    if (dot(Z, z) < 0) return false;  // mirrored input
    const float r[16] = {X[0], X[1], X[2], 0, Y[0], Y[1], Y[2], 0, Z[0], Z[1], Z[2], 0, in[12], in[13], in[14], 1};
    memcpy(out, r, sizeof r);
    return true;
}

// `<oid48 hex>` or `<loc>:<oid48 hex>` (1..12 hex digits) -> oid48 (+ the loc part); 13..16 digits = a full object-map key (with
// a user-data word: >= 2^48, live_objects finds exactly that object). Statics (`<loc>:mdicnl:<i>`) and anything else -> false.
inline bool ParseOid(const char* s, uint64_t* oid, const char** loc_end = nullptr) {
    const char* colon = nullptr;
    for (const char* p = s; *p; ++p) {
        if (*p == ':') colon = p;
    }
    const char* h = colon ? colon + 1 : s;
    if (loc_end) *loc_end = colon;
    int n = 0;
    uint64_t v = 0;
    for (const char* p = h; *p; ++p, ++n) {
        const char c = *p;
        const int d = c >= '0' && c <= '9' ? c - '0' : (c >= 'a' && c <= 'f' ? c - 'a' + 10 : (c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1));
        if (d < 0 || n >= 16) return false;
        v = v << 4 | static_cast<uint64_t>(d);
    }
    if (n == 0) return false;
    if (colon) {  // reject "<loc>:mdicnl:<i>": the part before the last colon must not end in a static marker
        const char* prev = colon;
        while (prev > s && prev[-1] != ':') --prev;
        if (colon - prev == 6 && (strncmp(prev, "mdicnl", 6) == 0 || strncmp(prev, "mdicfl", 6) == 0)) return false;
    }
    *oid = v;
    return true;
}

// "Latest wins" per object for `obj move` streams: each call Puts its matrix and gets a ticket; when its game-thread job
// runs, Take hands it the newest matrix only if no later Put for that object came in (that later job will apply it), so a
// burst of moves within one frame costs one engine write. Thread-safe.
class MoveTable {
public:
    unsigned long long Put(uint64_t oid, const float xf[16]) {
        std::lock_guard<std::mutex> l(m_);
        Slot& s = slots_[oid];
        s.seq = ++seq_;
        memcpy(s.xf, xf, sizeof s.xf);
        return s.seq;
    }
    // True + *xf when `ticket` is the newest for `oid` (the entry is consumed); false when a later Put superseded it.
    bool Take(uint64_t oid, unsigned long long ticket, float xf[16]) {
        std::lock_guard<std::mutex> l(m_);
        auto it = slots_.find(oid);
        if (it == slots_.end() || it->second.seq != ticket) return false;
        memcpy(xf, it->second.xf, sizeof it->second.xf);
        slots_.erase(it);
        return true;
    }
    // A job that was cancelled (timeout) drops its entry so a stale matrix is never applied later.
    void Drop(uint64_t oid, unsigned long long ticket) {
        std::lock_guard<std::mutex> l(m_);
        auto it = slots_.find(oid);
        if (it != slots_.end() && it->second.seq == ticket) slots_.erase(it);
    }
    size_t Pending() {
        std::lock_guard<std::mutex> l(m_);
        return slots_.size();
    }

private:
    struct Slot {
        unsigned long long seq = 0;
        float xf[16];
    };
    std::mutex m_;
    std::map<uint64_t, Slot> slots_;
    unsigned long long seq_ = 0;
};

}  // namespace jc3mod::pick_math
