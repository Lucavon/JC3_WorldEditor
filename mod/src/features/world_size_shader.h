// Pure pieces of world_size's hull-shader patch (WS P1.5, docs/research/WS_world_scale.md §5a), shared with tests/ws_test.cpp.
//
// The terrain hull shaders (hs_volumetricterrain4, ...hullclip, ...hullclip4, ...pow2hullclip, ...silhouetteclipdetail,
// ...silhouettehullclip, ...waterclip4: the 7 with a `VisibilityMask` texture) read the CPU's per-LOD visibility mask
// (NTerrainPatchRender::SGlobalRBTerrainContext, one byte per 512 m cell from the patch system origin, sized from the world) at
//     uv = (pos.xz + 0.5) * (1/32768) + 0.5             three times per shader (the triangle's corners)
//     uv +- 1/512                                        the four samples of the triangle's box (64 m at 32 km)
// and cull the triangle when all four samples are < 0.05 (a finer LOD covers it). For a world of `size` from `origin` the mask cell of
// pos is (pos - origin) / 512, so the immediates become 1/size, -origin/size and 64/size (vanilla values for 32768 / -16384).
// Two encodings of the `mad`: `.zw` (l(0, 0, s, s), l(0, 0, 0.5, 0.5); z = world x, w = world z) and `.xy` (l(s, s, 0, 0), ...).
#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace jc3mod::world_size_shader {

// --- DXBC checksum: MD5's compression over bytes [20, size) with DXBC's own padding (the state words are the hash) ---------------

namespace md5 {
inline uint32_t Rotl(uint32_t x, int c) { return (x << c) | (x >> (32 - c)); }

inline void Block(uint32_t s[4], const uint8_t* p) {
    static const uint32_t K[64] = {
        0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee, 0xf57c0faf, 0x4787c62a, 0xa8304613, 0xfd469501, 0x698098d8, 0x8b44f7af,
        0xffff5bb1, 0x895cd7be, 0x6b901122, 0xfd987193, 0xa679438e, 0x49b40821, 0xf61e2562, 0xc040b340, 0x265e5a51, 0xe9b6c7aa,
        0xd62f105d, 0x02441453, 0xd8a1e681, 0xe7d3fbc8, 0x21e1cde6, 0xc33707d6, 0xf4d50d87, 0x455a14ed, 0xa9e3e905, 0xfcefa3f8,
        0x676f02d9, 0x8d2a4c8a, 0xfffa3942, 0x8771f681, 0x6d9d6122, 0xfde5380c, 0xa4beea44, 0x4bdecfa9, 0xf6bb4b60, 0xbebfbc70,
        0x289b7ec6, 0xeaa127fa, 0xd4ef3085, 0x04881d05, 0xd9d4d039, 0xe6db99e5, 0x1fa27cf8, 0xc4ac5665, 0xf4292244, 0x432aff97,
        0xab9423a7, 0xfc93a039, 0x655b59c3, 0x8f0ccc92, 0xffeff47d, 0x85845dd1, 0x6fa87e4f, 0xfe2ce6e0, 0xa3014314, 0x4e0811a1,
        0xf7537e82, 0xbd3af235, 0x2ad7d2bb, 0xeb86d391};
    static const int R[64] = {7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 5, 9,  14, 20, 5, 9,  14, 20,
                              5, 9,  14, 20, 5, 9,  14, 20, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
                              6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21};
    uint32_t m[16];
    std::memcpy(m, p, 64);
    uint32_t a = s[0], b = s[1], c = s[2], d = s[3];
    for (int i = 0; i < 64; ++i) {
        uint32_t f;
        int g;
        if (i < 16) f = (b & c) | (~b & d), g = i;
        else if (i < 32) f = (d & b) | (~d & c), g = (5 * i + 1) & 15;
        else if (i < 48) f = b ^ c ^ d, g = (3 * i + 5) & 15;
        else f = c ^ (b | ~d), g = (7 * i) & 15;
        const uint32_t t = d;
        d = c, c = b;
        b = b + Rotl(a + f + K[i] + m[g], R[i]);
        a = t;
    }
    s[0] += a, s[1] += b, s[2] += c, s[3] += d;
}
}  // namespace md5

constexpr size_t kHeader = 20;  // "DXBC" + 16-byte checksum; the rest (version, size, chunks) is hashed

inline void DxbcChecksum(const uint8_t* blob, size_t size, uint32_t out[4]) {
    uint32_t s[4] = {0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476};
    const uint8_t* p = blob + kHeader;
    const uint32_t n = static_cast<uint32_t>(size - kHeader), bits = n * 8, full = n & ~63u, last = n - full;
    for (uint32_t i = 0; i < full; i += 64) md5::Block(s, p + i);
    uint8_t b[64] = {};
    const uint32_t tail = (bits >> 2) | 1;
    if (last >= 56) {
        std::memcpy(b, p + full, last);
        b[last] = 0x80;
        md5::Block(s, b);
        std::memset(b, 0, 64);
        std::memcpy(b, &bits, 4);
        std::memcpy(b + 60, &tail, 4);
    } else {
        std::memcpy(b, &bits, 4);
        std::memcpy(b + 4, p + full, last);
        b[4 + last] = 0x80;
        std::memcpy(b + 60, &tail, 4);
    }
    md5::Block(s, b);
    std::memcpy(out, s, 16);
}

inline bool IsDxbc(const uint8_t* blob, size_t size) {
    uint32_t total = 0;
    if (size < 32 || std::memcmp(blob, "DXBC", 4) != 0) return false;
    std::memcpy(&total, blob + 24, 4);
    return total == size;
}

inline bool ChecksumOk(const uint8_t* blob, size_t size) {
    uint32_t h[4];
    DxbcChecksum(blob, size, h);
    return std::memcmp(h, blob + 4, 16) == 0;
}

inline void FixChecksum(uint8_t* blob, size_t size) {
    uint32_t h[4];
    DxbcChecksum(blob, size, h);
    std::memcpy(blob + 4, h, 16);
}

// --- the patch ------------------------------------------------------------------------------------------------------------------

inline uint32_t Bits(float f) {
    uint32_t u;
    std::memcpy(&u, &f, 4);
    return u;
}

struct Patched {
    int uv = 0;      // `mad`s re-scaled (3 per shader)
    int margin = 0;  // corner offsets re-scaled (1 per shader)
};

inline bool Contains(const uint8_t* blob, size_t size, const char* text) {
    const size_t n = std::strlen(text);
    for (size_t i = 0; i + n <= size; ++i)
        if (std::memcmp(blob + i, text, n) == 0) return true;
    return false;
}

// Rewrites the visibility-mask immediates of one hull shader blob in place for a world of `size` m from (origin_x, origin_z) and
// fixes the checksum. Only blobs with a `VisibilityMask` resource and the vanilla immediates are touched; returns what changed.
inline Patched PatchVisibilityMask(uint8_t* blob, size_t size, double world, double origin_x, double origin_z) {
    Patched r;
    if (!IsDxbc(blob, size) || !Contains(blob, size, "VisibilityMask")) return r;
    const uint32_t S = 0x38000000, H = 0x3F000000;  // 1/32768, 0.5
    const uint32_t m = 0x3B000000, mn = 0xBB000000;  // 1/512, -1/512
    const uint32_t s = Bits(static_cast<float>(1.0 / world)), ox = Bits(static_cast<float>(-origin_x / world)),
                   oz = Bits(static_cast<float>(-origin_z / world));
    const uint32_t g = Bits(static_cast<float>(64.0 / world)), gn = Bits(static_cast<float>(-64.0 / world));
    // [scale vec4][operand token][offset vec4], the token equal to the one before the scale (both immediate vec4s)
    const uint32_t zw[2][4] = {{0, 0, S, S}, {0, 0, H, H}}, xy[2][4] = {{S, S, 0, 0}, {H, H, 0, 0}};
    const uint32_t zw_new[2][4] = {{0, 0, s, s}, {0, 0, ox, oz}}, xy_new[2][4] = {{s, s, 0, 0}, {ox, oz, 0, 0}};
    const uint32_t box[4] = {mn, mn, m, m}, box_new[4] = {gn, gn, g, g};
    for (size_t i = 4; i + 36 <= size; i += 4) {
        uint8_t* p = blob + i;
        if (std::memcmp(p + 16, p - 4, 4) == 0) {
            for (int k = 0; k < 2; ++k) {
                const auto& from = k ? xy : zw;
                const auto& to = k ? xy_new : zw_new;
                if (std::memcmp(p, from[0], 16) == 0 && std::memcmp(p + 20, from[1], 16) == 0) {
                    std::memcpy(p, to[0], 16);
                    std::memcpy(p + 20, to[1], 16);
                    ++r.uv;
                    break;
                }
            }
        }
        if (std::memcmp(p, box, 16) == 0) {
            std::memcpy(p, box_new, 16);
            ++r.margin;
        }
    }
    if (r.uv || r.margin) FixChecksum(blob, size);
    return r;
}

// --- the terrain compute shaders' patch origin -------------------------------------------------------------------------------------
//
// Five compute shaders (volumetricterraincalculatedetail, ...histogram, ...morphtarget, ...triangles, ...enumeratetexels) turn LOD 9's
// quads into the triangle lists the main pass draws indirectly. Each rebuilds its patch's corner from the patch index with vanilla's origin:
//     itof r.ab, patch.xy                                   (the lower lane = m_PatchX, the higher = m_PatchZ)
//     mad r.ab, r.abab, l(512 in a, b), l(-16384 in a, b)
//     add local.xz, -r.ab, cb0[4].xz                        (the camera in patch space)
// With any other origin every patch sees the camera in the wrong place and culls nearly all its triangles: LOD 9 is gone, while the CPU
// (and so the hull shaders' mask, which then correctly culls LOD 10 there) still counts it as drawn. Only the offset vector changes.
// Returns the `mad`s changed (1 per shader, 0 for any other blob); fixes the checksum if there were any.
inline int PatchComputeOrigin(uint8_t* blob, size_t size, double origin_x, double origin_z) {
    if (!IsDxbc(blob, size) || !Contains(blob, size, "m_PatchX")) return 0;
    const uint32_t P = 0x44000000, O = 0xC6800000;  // 512, -16384
    int n = 0;
    for (size_t i = 4; i + 36 <= size; i += 4) {
        uint8_t* p = blob + i;
        if (std::memcmp(p + 16, p - 4, 4) != 0) continue;  // [scale vec4][operand token][offset vec4], as in PatchVisibilityMask
        uint32_t scale[4], offset[4];
        std::memcpy(scale, p, 16);
        std::memcpy(offset, p + 20, 16);
        int lanes[2] = {}, used = 0;
        bool form = true;
        for (int l = 0; l < 4; ++l) {
            if (scale[l] == P && offset[l] == O) {
                if (used < 2) lanes[used] = l;
                ++used;
            } else if (scale[l] != 0 || offset[l] != 0) {
                form = false;
            }
        }
        if (!form || used != 2) continue;
        offset[lanes[0]] = Bits(static_cast<float>(origin_x));
        offset[lanes[1]] = Bits(static_cast<float>(origin_z));
        std::memcpy(p + 20, offset, 16);
        ++n;
    }
    if (n) FixChecksum(blob, size);
    return n;
}

// --- P3: the other world textures (WS §5b) ----------------------------------------------------------------------------------
//
// 162 more shaders of the 169 with l(0.000031) map a world position onto a texture that covers vanilla's 32 km square:
//   horizon maps (terrain sun shadows, textures/landscape/horizon_N.ddsc; HorizonMap0/1): ~120 object pixel shaders (ps_*_blend,
//     ps_deferred_*, characters, cars, buildings...), 5 particle VS, and 7 VS that hand the uv to such a pixel shader (vs_general,
//     vs_generaljc3, vs_generalmaskedjc3, vs_materialtune, vs_meshparticle, vs_terrainscroller, vs_box);
//   water_mod.ddsc (g_WaterDepthTexture): the water DS / VS;
//   the terrain's LOD tile masks (TileMask / TileMaskFadeIn): the 16 terrain LOD-blend VS (the CPU sizes these from the world, as
//     the hull shaders' VisibilityMask above).
// Two instruction forms (all 169 checked against the disassembly, tests/ws_test.cpp):
//   A  mad[_sat] dst.ab, src.pq, l(.. 1/32768 ..), l(.. 0.5 ..)      (the two lanes = world x, z: the lower source component is x)
//   B  add r.ab, src.pq, l(16384, 16384, ..)  then  mul dst, r, l(1/32768, 1/32768, ..)     (vs_box)
// Both become uv = (p - origin) / size per lane. Left alone (same literal, not a world mapping): the tree impostors' and vs_landmark's
// 16-bit dequantisation (mul of one lane, or mad with a constant-buffer offset).

enum Family : unsigned { kTileMask = 1, kWater = 2, kHorizon = 4 };

// Which world texture the shader's mapping feeds, by its resource names (each of the 169 maps one family only; a shader without
// any of these names hands the uv to a horizon-map pixel shader).
inline unsigned FamilyOf(const uint8_t* blob, size_t size) {
    if (Contains(blob, size, "TileMask")) return kTileMask;
    if (Contains(blob, size, "g_WaterDepthTexture")) return kWater;
    return kHorizon;
}

namespace dxbc {

constexpr uint32_t kAdd = 0, kMad = 50, kMul = 56, kCustomData = 53;
constexpr uint32_t kTemp = 0, kImm32 = 4, kImm64 = 5;

struct Operand {
    size_t end = 0;     // token after the operand
    size_t imm = 0;     // first value token (immediate32)
    uint32_t type = 0, ncomp = 0, mode = 0, sel = 0, reg = ~0u;
};

inline bool ParseOperand(const uint32_t* t, size_t i, size_t lim, Operand* o, int depth = 0) {
    if (i >= lim || depth > 2) return false;
    const uint32_t tok = t[i];
    const uint32_t nc = tok & 3;
    o->ncomp = nc == 1 ? 1 : nc == 2 ? 4 : 0;
    o->mode = (tok >> 2) & 3;
    o->sel = (tok >> 4) & 0xff;
    o->type = (tok >> 12) & 0xff;
    o->reg = ~0u;
    size_t j = i + 1;
    if (tok & 0x80000000u) {  // extended operand tokens (modifiers), chained by bit 31
        while (j < lim && (t[j] & 0x80000000u)) ++j;
        ++j;
    }
    if (o->type == kImm32 || o->type == kImm64) {
        o->imm = j;
        j += (o->ncomp == 4 ? 4 : 1) * (o->type == kImm64 ? 2 : 1);
        o->end = j;
        return j <= lim;
    }
    const uint32_t dim = (tok >> 20) & 3;
    for (uint32_t d = 0; d < dim; ++d) {
        const uint32_t rep = (tok >> (22 + 3 * d)) & 7;
        if (rep == 0) {
            if (j >= lim) return false;
            if (d == 0) o->reg = t[j];
            j += 1;
        } else if (rep == 1) {
            j += 2;
        } else if (rep >= 2 && rep <= 4) {
            j += rep == 3 ? 1 : rep == 4 ? 2 : 0;
            Operand sub;
            if (!ParseOperand(t, j, lim, &sub, depth + 1)) return false;
            j = sub.end;
        } else {
            return false;
        }
    }
    o->end = j;
    return j <= lim;
}

// Source component read by lane `lane` (swizzle or select-1; a mask-mode source reads its own lane).
inline uint32_t Component(const Operand& o, int lane) {
    if (o.mode == 1) return (o.sel >> (2 * lane)) & 3;
    if (o.mode == 2) return o.sel & 3;
    return static_cast<uint32_t>(lane);
}

// The program chunk (SHEX / SHDR) as tokens.
inline uint32_t* Program(uint8_t* blob, size_t size, size_t* count) {
    if (!IsDxbc(blob, size)) return nullptr;
    uint32_t chunks = 0;
    std::memcpy(&chunks, blob + 28, 4);
    for (uint32_t c = 0; c < chunks && 32 + 4 * (c + 1) <= size; ++c) {
        uint32_t off = 0, len = 0;
        std::memcpy(&off, blob + 32 + 4 * c, 4);
        if (off + 8 > size) return nullptr;
        std::memcpy(&len, blob + off + 4, 4);
        if ((std::memcmp(blob + off, "SHEX", 4) == 0 || std::memcmp(blob + off, "SHDR", 4) == 0) && off + 8 + len <= size &&
            len >= 8 && (off % 4) == 0) {
            auto t = reinterpret_cast<uint32_t*>(blob + off + 8);
            if (t[1] * 4 > len || t[1] < 2) return nullptr;
            *count = t[1];
            return t;
        }
    }
    return nullptr;
}

}  // namespace dxbc

struct Remapped {
    int mad = 0;      // form A instructions rewritten
    int add_mul = 0;  // form B pairs rewritten
    int skipped = 0;  // form A with an unexpected lane layout (left as shipped)
};

// Rewrites a shader's world -> texture mappings (forms A and B above) for a texture covering [origin, origin + world) and fixes the
// checksum. Vanilla parameters (32768, -16384, -16384) give the shipped bytes back.
inline Remapped RemapWorldUv(uint8_t* blob, size_t size, double world, double origin_x, double origin_z) {
    Remapped r;
    size_t count = 0;
    uint32_t* t = dxbc::Program(blob, size, &count);
    if (!t) return r;
    const uint32_t S = 0x38000000, H = 0x3F000000, K = 0x46800000;  // 1/32768, 0.5, 16384
    const uint32_t s = Bits(static_cast<float>(1.0 / world));
    const uint32_t off[2] = {Bits(static_cast<float>(-origin_x / world)), Bits(static_cast<float>(-origin_z / world))};
    const uint32_t neg[2] = {Bits(static_cast<float>(-origin_x)), Bits(static_cast<float>(-origin_z))};
    struct PendingAdd {
        bool valid = false;
        uint32_t reg = 0, mask = 0;
        size_t imm = 0;
        int axis[4] = {};
    } add;
    bool changed = false;
    for (size_t i = 2; i < count;) {
        const uint32_t op = t[i] & 0x7ff;
        const size_t len = op == dxbc::kCustomData ? (i + 1 < count ? t[i + 1] : 0) : ((t[i] >> 24) & 0x7f);
        if (len == 0 || i + len > count) break;
        size_t j = i + 1;
        if (op != dxbc::kCustomData && (t[i] & 0x80000000u)) {
            while (j < i + len && (t[j] & 0x80000000u)) ++j;
            ++j;
        }
        dxbc::Operand o[4];
        int n = 0;
        if (op == dxbc::kMad || op == dxbc::kAdd || op == dxbc::kMul) {
            const int want = op == dxbc::kMad ? 4 : 3;
            for (; n < want && j < i + len; ++n) {
                if (!dxbc::ParseOperand(t, j, i + len, &o[n])) break;
                j = o[n].end;
            }
            if (n != want || j != i + len) n = 0;
        }
        const uint32_t mask = n && o[0].mode == 0 ? o[0].sel & 0xf : 0;
        int lanes[4], nl = 0;
        for (int k = 0; k < 4; ++k)
            if (mask & (1u << k)) lanes[nl++] = k;
        // lanes ordered by the source component they read: first = world x, second = world z
        auto axes = [&](const dxbc::Operand& src, int* axis) {
            if (nl != 2 || dxbc::Component(src, lanes[0]) == dxbc::Component(src, lanes[1])) return false;
            const bool swap = dxbc::Component(src, lanes[0]) > dxbc::Component(src, lanes[1]);
            axis[lanes[0]] = swap ? 1 : 0, axis[lanes[1]] = swap ? 0 : 1;
            return true;
        };
        auto lanes_are = [&](const dxbc::Operand& imm, uint32_t value) {
            if (imm.type != dxbc::kImm32 || imm.ncomp != 4 || !nl) return false;
            for (int k = 0; k < nl; ++k)
                if (t[imm.imm + lanes[k]] != value) return false;
            return true;
        };
        if (op == dxbc::kMad && n == 4 && lanes_are(o[2], S) && lanes_are(o[3], H)) {
            int axis[4];
            if (axes(o[1], axis)) {
                for (int k = 0; k < nl; ++k) {
                    t[o[2].imm + lanes[k]] = s;
                    t[o[3].imm + lanes[k]] = off[axis[lanes[k]]];
                }
                ++r.mad;
                changed = true;
            } else {
                ++r.skipped;
            }
        } else if (op == dxbc::kAdd && n == 3 && o[0].type == dxbc::kTemp && lanes_are(o[2], K)) {
            PendingAdd a;
            if (axes(o[1], a.axis)) a.valid = true, a.reg = o[0].reg, a.mask = mask, a.imm = o[2].imm;
            add = a;
        } else if (op == dxbc::kMul && n == 3 && add.valid && o[1].type == dxbc::kTemp && o[1].reg == add.reg &&
                   lanes_are(o[2], S) && mask == add.mask) {
            for (int k = 0; k < nl; ++k) {
                t[add.imm + lanes[k]] = neg[add.axis[lanes[k]]];
                t[o[2].imm + lanes[k]] = s;
            }
            ++r.add_mul;
            changed = true;
            add.valid = false;
        } else if (n && o[0].type == dxbc::kTemp && add.valid && o[0].reg == add.reg) {
            add.valid = false;  // the add's register was overwritten before a matching mul
        }
        i += len;
    }
    if (changed) FixChecksum(blob, size);
    return r;
}

}  // namespace jc3mod::world_size_shader
