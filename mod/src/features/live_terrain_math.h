#pragma once

// Pure pieces of the LT-0 live terrain probe (features/live_terrain.cpp, docs/research/LT_live_terrain.md §7): CRC-32 (zlib's, so
// tools/re/lt_probe_check.py compares with zlib.crc32), Jenkins lookup3 hashlittle (stream type / map names), world -> patch
// coordinates, the patch map's entry grid and the stream type's user-data index. No game, no Windows; tested by
// mod/tests/lt0_test.cpp.

#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

namespace jc3mod::live_terrain_math {

// --- CRC-32 (IEEE, reflected, = zlib.crc32) -------------------------------------------------------------------------
inline const uint32_t* CrcTable() {
    static uint32_t t[256];
    static bool init = false;
    if (!init) {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int k = 0; k < 8; ++k) c = c & 1 ? 0xedb88320u ^ (c >> 1) : c >> 1;
            t[i] = c;
        }
        init = true;
    }
    return t;
}

// Continue a CRC: crc = Crc32(crc, p, n), starting from 0.
inline uint32_t Crc32(uint32_t crc, const void* data, size_t n) {
    const uint32_t* t = CrcTable();
    const uint8_t* p = static_cast<const uint8_t*>(data);
    crc = ~crc;
    for (size_t i = 0; i < n; ++i) crc = t[(crc ^ p[i]) & 0xff] ^ (crc >> 8);
    return ~crc;
}

// --- Jenkins lookup3 hashlittle (tools/re/hash_names.py hashlittle; property / type / map name hashes) ----------------
inline uint32_t Rot(uint32_t x, int k) { return (x << k) | (x >> (32 - k)); }

inline uint32_t HashLittle(const void* key, size_t length, uint32_t initval = 0) {
    const uint8_t* k = static_cast<const uint8_t*>(key);
    uint32_t a, b, c;
    a = b = c = 0xdeadbeef + static_cast<uint32_t>(length) + initval;
    auto u32 = [](const uint8_t* p, size_t n) {
        uint32_t v = 0;
        for (size_t i = 0; i < n && i < 4; ++i) v |= static_cast<uint32_t>(p[i]) << (8 * i);
        return v;
    };
    while (length > 12) {
        a += u32(k, 4), b += u32(k + 4, 4), c += u32(k + 8, 4);
        a -= c; a ^= Rot(c, 4); c += b;
        b -= a; b ^= Rot(a, 6); a += c;
        c -= b; c ^= Rot(b, 8); b += a;
        a -= c; a ^= Rot(c, 16); c += b;
        b -= a; b ^= Rot(a, 19); a += c;
        c -= b; c ^= Rot(b, 4); b += a;
        length -= 12, k += 12;
    }
    if (length == 0) return c;
    a += u32(k, length >= 4 ? 4 : length);
    if (length > 4) b += u32(k + 4, length >= 8 ? 4 : length - 4);
    if (length > 8) c += u32(k + 8, length - 8);
    c ^= b; c -= Rot(b, 14);
    a ^= c; a -= Rot(c, 11);
    b ^= a; b -= Rot(a, 25);
    c ^= b; c -= Rot(b, 16);
    a ^= c; a -= Rot(c, 4);
    b ^= a; b -= Rot(a, 14);
    c ^= b; c -= Rot(b, 24);
    return c;
}

inline uint32_t HashName(const char* s) { return HashLittle(s, strlen(s)); }

// Names of stream patch types and patch maps we know (hashes verified against the in-game dump, LT §8.1, where marked there).
inline const char* NameOf(uint32_t h) {
    static const char* const kNames[] = {"TerrainPatch", "PhysicsStreamPatchType", "InstanceDataPatch", "WorldAudioPatch",
                                         "TerrainPatchType", "tree", "close", "grass"};
    for (const char* n : kNames)
        if (HashName(n) == h) return n;
    switch (h) {  // in-game readings (not resolved by name); LT-0 round 1: the stream maps themselves have name hash 0
        case 0xa18554df: return "terrain stream type";
        case 0xc49009ee: return "physics stream type";
        case 0xd5a24c3d: return "render LOD 9";
        case 0x7695fdfe: return "render LOD 10";
        case 0x117d152c: return "render LOD 11";
        case 0x53d87c81: return "render LOD 12";
        default: return "";
    }
}

// --- coordinates ----------------------------------------------------------------------------------------------------
// Vanilla's terrain grid starts at world -16384 (LOD 9 patch (54, 61) holds La Galera (11724, 15088): LT §8.1); a patch of LOD L is
// 2^L m wide (the render update's ((x << lod) + origin) * scale, scale 1). A bigger world has its own origin per axis
// ([world_size], world_size::WorldSquare()), so the callers pass the axis' origin.
constexpr double kWorldOrigin = -16384.0;

inline int PatchOf(double world, int lod, double origin = kWorldOrigin) {
    const double size = static_cast<double>(1u << lod);
    const double v = (world - origin) / size;
    const int i = static_cast<int>(v);
    return v < i ? i - 1 : i;  // floor
}

inline double PatchMin(int patch, int lod, double origin = kWorldOrigin) {
    return origin + static_cast<double>(patch) * static_cast<double>(1u << lod);
}

// SPatchMap entry grid (PatchSystemUpdate's flag lookup): u16 header index per cell, pitch a power of two, 0xffff = none.
inline size_t EntryIndex(int x, int z, uint32_t pitch) {
    const uint32_t m = pitch - 1;
    return static_cast<size_t>((static_cast<uint32_t>(z) & m) * pitch + (static_cast<uint32_t>(x) & m));
}

inline bool PitchOk(uint32_t pitch) { return pitch && pitch <= 4096 && !(pitch & (pitch - 1)); }

// StreamPatchGetType 0x141e65390: the user data of type T (lod tl, n sub-patches per header) for the patch (x, z) at lod tl,
// held by the header in slot `handle` whose own coordinates are (hx, hz) at lod hl: m_PatchDataHeader[index] with
//   d = hl - tl, index = n * handle + (z - (hz << d)) * (1 << d) + (x - (hx << d)).
// -1 when (x, z) is not inside that header or d < 0.
inline long long UserIndex(int x, int z, int hx, int hz, int hl, int tl, int n, int handle) {
    const int d = hl - tl;
    if (d < 0 || d > 8) return -1;
    const int sx = x - (hx << d), sz = z - (hz << d);
    if (sx < 0 || sz < 0 || sx >= (1 << d) || sz >= (1 << d)) return -1;
    return static_cast<long long>(n) * handle + (static_cast<long long>(sz) << d) + sx;
}

// The LOD 9 physics table, row = z (TerrainPhysicsGetPatch): the game's 0x142eed260 = SPhysicsStreamPatch*[64][64], or the DLL's
// wider one with [world_size] table (world_size::PhysicsTable()).
constexpr int kPhysTableSide = 64;
inline int PhysIndex(int x, int z, int side = kPhysTableSide) { return x >= 0 && z >= 0 && x < side && z < side ? z * side + x : -1; }

// The LOD 9 patches on one axis that a circle (centre c, radius r) reaches, clamped to the table: [*lo, *hi], empty when *lo > *hi.
inline void PatchRange(double c, double r, double origin, int side, int* lo, int* hi) {
    const int a = PatchOf(c - r, 9, origin), b = PatchOf(c + r, 9, origin);
    *lo = a < 0 ? 0 : a;
    *hi = b > side - 1 ? side - 1 : b;
}

// --- probe grammar --------------------------------------------------------------------------------------------------
struct ProbeRequest {
    bool list = false;
    int lod = 9;
    bool by_patch = false;  // `lt patch PX PZ [LOD]`
    double wx = 0, wz = 0;
    int px = 0, pz = 0;
};

inline const char* Usage() {
    return "usage: lt list | lt probe X Z [LOD] (world metres) | lt patch PX PZ [LOD] (patch coordinates)   LOD 9..12, default 9 | "
           "lt apply PATH | lt revert PX PZ | lt loaded | lt restream [deps] LOD X Z [LOD X Z ...]";
}

inline bool ParseNum(const std::string& s, double* v) {
    if (s.empty()) return false;
    char* end = nullptr;
    *v = strtod(s.c_str(), &end);
    return end && !*end && *v == *v && *v > -1e7 && *v < 1e7;
}

inline bool ParseProbe(const std::vector<std::string>& a, ProbeRequest* r, std::string* err, double origin_x = kWorldOrigin,
                       double origin_z = kWorldOrigin) {
    *r = ProbeRequest{};
    if (a.size() == 2 && a[0] == "lt" && a[1] == "list") return r->list = true, true;
    if (a.size() < 4 || a.size() > 5 || a[0] != "lt" || (a[1] != "probe" && a[1] != "patch")) return *err = Usage(), false;
    double x, z, l = 9;
    if (!ParseNum(a[2], &x) || !ParseNum(a[3], &z) || (a.size() == 5 && !ParseNum(a[4], &l))) return *err = Usage(), false;
    if (l != static_cast<int>(l) || l < 9 || l > 12) return *err = "lt: LOD must be 9..12", false;
    r->lod = static_cast<int>(l);
    if (a[1] == "patch") {
        if (x != static_cast<int>(x) || z != static_cast<int>(z)) return *err = "lt patch: PX PZ are integers", false;
        r->by_patch = true, r->px = static_cast<int>(x), r->pz = static_cast<int>(z);
        r->wx = PatchMin(r->px, r->lod, origin_x), r->wz = PatchMin(r->pz, r->lod, origin_z);
    } else {
        r->wx = x, r->wz = z;
        r->px = PatchOf(x, r->lod, origin_x), r->pz = PatchOf(z, r->lod, origin_z);
    }
    return true;
}

}  // namespace jc3mod::live_terrain_math
