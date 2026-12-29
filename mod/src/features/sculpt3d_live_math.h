#pragma once
// S3D-ENG: the pure parts of sculpt3d_live (no game, no Windows): the S3M1 mesh file, the PmIn / PmOut ABI of jc3_patchmesh.dll, the
// retail layouts the swap writes, the Construct argument block, the body-id merge and the retire rule. Tested by mod/tests/s3d_test.cpp.
#include <cstddef>
#include <cstdint>
#include <algorithm>
#include <cmath>
#include <cstring>
#include <map>
#include <string>
#include <vector>

namespace jc3mod::sculpt3d_live_math {

// --- jc3_patchmesh.dll C ABI (tools/native/crates/patchmesh/src/capi.rs; keep in step, PM_ABI) ----------------------------------------
constexpr uint32_t kPmAbi = 9;
struct PmIn {
    uint32_t abi;
    int32_t lod, px, pz;
    double ox, oz;
    double bbox_xz[4];
    const float* pos;
    const float* nrm;
    const uint32_t* mat;
    uint32_t nverts;
    const uint32_t* quads;
    uint32_t nquads;
    const uint32_t* tris;
    uint32_t ntris;
    uint32_t default_mat;
    const uint8_t* template_;
    uint32_t template_len;
    double margin;
    uint32_t skirt_sides, skirt_pad;  // seam skirts: bits 1 / 2 / 4 / 8 = X min / X max / Z min / Z max (the sides that meet a file patch)
    double skirt_depth, skirt_lip;
    // ABI 3: the bake's tiles and sculpt flags per quad (or null), the texel solve (null: displacement 0)
    const uint8_t* quad_tiles;
    const uint8_t* quad_solid;
    // (ABI 7: n texels of nquads quads, off = nquads + 1 offsets into them)
    int32_t (*solve_fn)(void* user, uint64_t n, uint64_t nquads, const uint64_t* off, const double* b, const double* dv, double* d, double* nrm, double* res);
    void* solve_user;
    // ABI 4: the ground quads' texels (null: displacement 0 there), user = solve_user
    int32_t (*ground_fn)(void* user, uint32_t op, uint64_t n, uint64_t ntiles, const uint64_t* tile_off, double ox, double oz, const double* a,
                         const double* b, double* out);
    // ABI 6: the file's material texels (2 x n_old world x, z and n_old duplex words; null = none: one material per corner, squares) and
    // per vertex whether its material is meant (kRoofed, kSteep), or null
    const double* old_xz;
    const uint32_t* old_word;
    uint64_t n_old;
    const uint8_t* bare;
    const double* old_yn;  // ABI 8: 2 x n_old world y and normal y
};
constexpr uint8_t kRoofed = 1, kSteep = 2;  // PmIn::bare: `mat` is the rock wanted under a ceiling / on a steep face
struct PmOut {
    uint32_t abi, index_size, nindices, nrecords, npositions, nquads, ntris, nbuckets;
    const uint8_t* indices;
    const uint8_t* vertices;
    const uint8_t* positions;
    const uint8_t* quad_infos;
    const uint32_t* triangle_indices;
    const uint8_t* group_tri_indices;
    const float* prims;
    const uint8_t* buckets;
    const uint16_t* quad_buffer;
    float bbox[6];
    uint32_t aw, ah;
    const uint8_t* tmap;
    const uint16_t* disp;
    const uint32_t* normal;
    uint32_t mw, mh;
    const uint32_t* material;
    const uint32_t* color;
    const uint16_t* baked;
    uint32_t iw, ih;
    const float* indirection;
    const uint8_t* ssdf;
    const uint8_t* collision;
    uint32_t collision_len;
    uint32_t paired, singles, fine, code_max, collision_tris;
    double min_edge;
    void* owner;
    uint32_t skirt_quads, skirt_dropped;
    uint32_t solved_quads, solved_texels, solve_far, solve_miss;  // ABI 3
    double solve_ms;
    uint32_t ground_quads, ground_texels;  // ABI 4
    double ground_ms;
    uint32_t colour_only, colour_texels;  // ABI 5: LOD 10+ coloured from the kernel's colour grid: build it without a material
};
static_assert(sizeof(PmIn) == 0x100, "PmIn layout");
static_assert(offsetof(PmOut, bbox) == 0x68 && offsetof(PmOut, owner) == 0x100 && sizeof(PmOut) == 0x140, "PmOut layout");

// --- STerrainStreamPatchDataInternal (0x560; final PDB, TerrainPatchDataInside 0x1410f8190) ---------------------------------------------
namespace pd {
constexpr size_t kSize = 0x560;
constexpr size_t kBbox = 0x0, kX = 0x18, kZ = 0x1c, kLod = 0x20;
constexpr size_t kNumIndices = 0x28, kNumVertices = 0x2c, kNumPositions = 0x30, kNumQuads = 0x34, kIndexTypeSize = 0x38;
constexpr size_t kCullBuckets = 0x40, kCullBucketCount = 0x48, kQuadBuffer = 0x50, kQuadBufferCount = 0x58;
// SUnpackedDataBuffer {void* data, u32 total, u32 element, bool own} (0x18)
constexpr size_t kVertices = 0x60, kPositions = 0x78, kIndices = 0x90, kQuadInfos = 0xe8, kTriangleIndices = 0x100, kGroupTriIndices = 0x118;
// STerrainSystemBuffer2D: buffer + w +0x18, h +0x1c, slices +0x20, derived constants +0x24 (0x18)
constexpr size_t kTriangleMap = 0xa8, kDisplacement = 0x130, kBaked = 0x180, kMaterial = 0x1c0, kNormal = 0x200, kColor = 0x240, kSsdf = 0x280,
                 kIndirection = 0x2c0, kQuality = 0x328;
constexpr size_t kSsdfInfo = 0x300;  // f32 scale x, y; offset x, y; ssdf scale x, y; i32 indirection w, h
constexpr size_t kPrimitives = 0x320;
constexpr size_t kSystem = 0x368, kState = 0x550, kRef = 0x558, kTransient = 0x55c;
constexpr size_t kBufData = 0x0, kBufTotal = 0x8, kBufElem = 0xc, kBufOwn = 0x10, kBufW = 0x18, kBufH = 0x1c, kBufSlices = 0x20;
}  // namespace pd

// STerrainStreamPatch (render type user data, 0xe0) and STerrainPatchMesh (0xb0) at +8.
namespace u {
constexpr size_t kData = 0x0, kMesh = 0x8, kVertexConstants = 0xb8, kState = 0xc0, kQuadInfo = 0xc8, kQuadInfoTb = 0xd0, kNumQuads = 0xd8;
constexpr size_t kMeshSize = 0xb0;
// inside the mesh
constexpr size_t kVerticesTb = 0x0, kVerticesVb = 0x8, kIndicesTb = 0x10, kPositionsTb = 0x18, kTriIndicesTb = 0x20, kNumIndicesField = 0x28;
constexpr size_t kTexDisp = 0x30, kTexBaked = 0x40, kTexNormal = 0x50, kTexMaterial = 0x60, kTexColor = 0x70, kTexIndirection = 0x80,
                 kTexSsdf = 0x90, kTexTriMap = 0xa0;
constexpr int kCreated = 3;
}  // namespace u

// SPhysicsStreamPatch (0x70).
namespace ph {
constexpr size_t kData = 0x0, kX = 0x8, kZ = 0xc, kLod = 0x10, kBodyCount = 0x14, kBodies = 0x18, kHk = 0x58, kHkSize = 0x60, kState = 0x68;
constexpr int kMaxBodies = 16;
}  // namespace ph

// The 8 constant buffers Construct makes in the render map's per-slot constants (Destruct 0x1410ca160 destroys exactly these).
constexpr size_t kConstCbs[8] = {0x28, 0x30, 0x38, 0x40, 0x48, 0x50, 0x58, 0x60};

// Construct's argument block (PatchUpdater 0x1410d5920 builds it per patch): world params, frustum info, handle, header, map, constants,
// type context, static, dynamic.
struct ConstructArgs {
    uint64_t a[9];
};
inline ConstructArgs MakeConstructArgs(uint64_t world_params, uint64_t frustum, uint16_t handle, uint64_t headers, uint64_t map, uint64_t const_mem,
                                       uint32_t const_size, uint64_t type_ctx, uint64_t static_mem, uint32_t static_size, uint64_t dyn) {
    ConstructArgs c{};
    c.a[0] = world_params;
    c.a[1] = frustum;
    c.a[2] = handle;
    c.a[3] = headers + 0x30ull * handle;
    c.a[4] = map;
    c.a[5] = const_mem + static_cast<uint64_t>(const_size) * handle;
    c.a[6] = type_ctx;
    c.a[7] = static_mem + static_cast<uint64_t>(static_size) * handle;
    c.a[8] = dyn;
    return c;
}

// The patch origin TerrainPatchSetup / Construct compute: ((x << lod) + p[0]) * p[3] (and p[1] for z).
inline void PatchOrigin(const float p[4], int x, int z, int lod, float* ox, float* oz) {
    *ox = (static_cast<float>(x << lod) + p[0]) * p[3];
    *oz = (static_cast<float>(z << lod) + p[1]) * p[3];
}

// The body ids after a swap: the new terrain bodies, then the road bodies of the old patch (kept alive with the old packfile).
inline std::vector<uint32_t> MergeBodies(const std::vector<uint32_t>& new_terrain, const uint32_t* old_ids, int old_count, int old_terrain) {
    std::vector<uint32_t> out(new_terrain);
    for (int i = old_terrain; i < old_count; ++i) out.push_back(old_ids[i]);
    return out;
}

// A retired object may go once both the frame count and the time have passed (the engine's own 5-frame unload grace, plus margin).
inline bool RetireDue(uint64_t frame_now, uint64_t frame_then, uint64_t ms_now, uint64_t ms_then, uint64_t frames = 8, uint64_t ms = 250) {
    return frame_now - frame_then >= frames && ms_now - ms_then >= ms;
}

// SSDF info (TerrainPatchDataInside): scale = disp / (ind * 15), offset = k / ind, ssdf scale = disp / 15.
inline void SsdfInfo(uint32_t dw, uint32_t dh, uint32_t iw, uint32_t ih, float k_offset, float k_inv15, float out[6]) {
    out[0] = static_cast<float>(dw) / static_cast<float>(iw * 15u);
    out[1] = static_cast<float>(dh) / static_cast<float>(ih * 15u);
    out[2] = k_offset / static_cast<float>(iw);
    out[3] = k_offset / static_cast<float>(ih);
    out[4] = static_cast<float>(dw) * k_inv15;
    out[5] = static_cast<float>(dh) * k_inv15;
}

// --- S3M1: one or more patch meshes in a file (tools/re/s3d_mesh.py writes and reads it) --------------------------------------------------
// "S3M1", u32 count, then per patch: i32 lod, px, pz; u32 nverts, nquads, ntris, flags (1 normals, 2 materials); f32 pos[3n];
// [f32 nrm[3n]]; [u32 mat[n]]; u32 quads[4q]; u32 tris[3t].
struct MeshRec {
    int lod = 9, px = 0, pz = 0;
    std::vector<float> pos, nrm;
    std::vector<uint32_t> mat, quads, tris;
};

inline bool ParseS3m(const uint8_t* p, size_t n, std::vector<MeshRec>* out, std::string* err) {
    size_t at = 0;
    auto take = [&](void* dst, size_t k) {
        if (n - at < k) return false;
        memcpy(dst, p + at, k);
        at += k;
        return true;
    };
    char magic[4];
    uint32_t count = 0;
    if (!take(magic, 4) || memcmp(magic, "S3M1", 4) || !take(&count, 4)) return *err = "not an S3M1 file", false;
    if (count == 0 || count > 64) return *err = "S3M1: 1..64 patches", false;
    for (uint32_t i = 0; i < count; ++i) {
        MeshRec r;
        uint32_t h[4];
        int32_t id[3];
        if (!take(id, 12) || !take(h, 16)) return *err = "S3M1: truncated header", false;
        r.lod = id[0], r.px = id[1], r.pz = id[2];
        const uint32_t nv = h[0], nq = h[1], nt = h[2], fl = h[3];
        if (nv > 4000000 || nq > 4000000 || nt > 8000000) return *err = "S3M1: counts too large", false;
        r.pos.resize(3ull * nv);
        if (!take(r.pos.data(), 12ull * nv)) return *err = "S3M1: truncated positions", false;
        if (fl & 1) {
            r.nrm.resize(3ull * nv);
            if (!take(r.nrm.data(), 12ull * nv)) return *err = "S3M1: truncated normals", false;
        }
        if (fl & 2) {
            r.mat.resize(nv);
            if (!take(r.mat.data(), 4ull * nv)) return *err = "S3M1: truncated materials", false;
        }
        r.quads.resize(4ull * nq);
        r.tris.resize(3ull * nt);
        if (!take(r.quads.data(), 16ull * nq) || !take(r.tris.data(), 12ull * nt)) return *err = "S3M1: truncated faces", false;
        for (uint32_t v : r.quads)
            if (v >= nv) return *err = "S3M1: quad index out of range", false;
        for (uint32_t v : r.tris)
            if (v >= nv) return *err = "S3M1: triangle index out of range", false;
        out->push_back(std::move(r));
    }
    if (at != n) return *err = "S3M1: trailing bytes", false;
    return true;
}

inline std::vector<uint8_t> WriteS3m(const std::vector<MeshRec>& recs) {
    std::vector<uint8_t> o;
    auto put = [&](const void* s, size_t k) {
        const auto* b = static_cast<const uint8_t*>(s);
        o.insert(o.end(), b, b + k);
    };
    put("S3M1", 4);
    const uint32_t count = static_cast<uint32_t>(recs.size());
    put(&count, 4);
    for (const auto& r : recs) {
        const int32_t id[3] = {r.lod, r.px, r.pz};
        const uint32_t nv = static_cast<uint32_t>(r.pos.size() / 3);
        const uint32_t h[4] = {nv, static_cast<uint32_t>(r.quads.size() / 4), static_cast<uint32_t>(r.tris.size() / 3),
                               (r.nrm.empty() ? 0u : 1u) | (r.mat.empty() ? 0u : 2u)};
        put(id, 12);
        put(h, 16);
        put(r.pos.data(), 4 * r.pos.size());
        if (!r.nrm.empty()) put(r.nrm.data(), 4 * r.nrm.size());
        if (!r.mat.empty()) put(r.mat.data(), 4 * r.mat.size());
        put(r.quads.data(), 4 * r.quads.size());
        put(r.tris.data(), 4 * r.tris.size());
    }
    return o;
}

// The dominant material A of a MaterialDuplex map (bits 4..13), for meshes without materials.
inline uint32_t DominantMaterial(const uint32_t* duplex, size_t n) {
    if (!duplex || !n) return 0;
    std::vector<uint32_t> count(1024, 0);
    for (size_t i = 0; i < n; ++i) ++count[(duplex[i] >> 4) & 1023];
    uint32_t best = 0;
    for (uint32_t m = 1; m < 1024; ++m)
        if (count[m] > count[best]) best = m;
    return best;
}

// --- the player buried by a swap (sculpt3d_live.cpp LiftCheck) -----------------------------------------------------------------------
// --- plants follow a swapped patch (sculpt3d_live.cpp VegFollow) ------------------------------------------------------------------
// The swapped mesh in world metres (quads split as the engine draws them: (a, b, c) + (a, c, d)), its triangles binned into 8 m X / Z
// cells for vertical lines.
struct ColumnMesh {
    std::vector<float> pos;      // xyz
    std::vector<uint32_t> tris;  // 3 per triangle
    double x0 = 0, z0 = 0, cell = 8;
    int n = 0;                   // cells per side
    std::vector<std::vector<uint32_t>> cells;

    void Build(const float* p, uint32_t nv, const uint32_t* quads, uint32_t nq, const uint32_t* t, uint32_t nt, double px0, double pz0,
               double size) {
        pos.assign(p, p + 3ull * nv);
        tris.clear();
        for (uint32_t i = 0; i < nq; ++i) {
            const uint32_t* q = quads + 4ull * i;
            tris.insert(tris.end(), {q[0], q[1], q[2], q[0], q[2], q[3]});
        }
        tris.insert(tris.end(), t, t + 3ull * nt);
        x0 = px0, z0 = pz0;
        n = std::max(1, static_cast<int>(std::ceil(size / cell)));
        cells.assign(static_cast<size_t>(n) * n, {});
        for (uint32_t k = 0; 3ull * k + 2 < tris.size(); ++k) {
            double lo[2] = {1e30, 1e30}, hi[2] = {-1e30, -1e30};
            for (int c = 0; c < 3; ++c) {
                const uint32_t v = tris[3ull * k + c];
                if (v >= nv) goto next;
                lo[0] = std::min(lo[0], static_cast<double>(pos[3ull * v])), hi[0] = std::max(hi[0], static_cast<double>(pos[3ull * v]));
                lo[1] = std::min(lo[1], static_cast<double>(pos[3ull * v + 2])), hi[1] = std::max(hi[1], static_cast<double>(pos[3ull * v + 2]));
            }
            {
                const int i0 = std::clamp(static_cast<int>(std::floor((lo[0] - x0) / cell)), 0, n - 1), i1 = std::clamp(static_cast<int>(std::floor((hi[0] - x0) / cell)), 0, n - 1);
                const int j0 = std::clamp(static_cast<int>(std::floor((lo[1] - z0) / cell)), 0, n - 1), j1 = std::clamp(static_cast<int>(std::floor((hi[1] - z0) / cell)), 0, n - 1);
                for (int j = j0; j <= j1; ++j)
                    for (int i = i0; i <= i1; ++i) cells[static_cast<size_t>(j) * n + i].push_back(k);
            }
        next:;
        }
    }

    // Heights where the vertical line at (x, z) crosses a triangle; up = the face looks up (air above it: a floor), else a ceiling.
    struct Hit {
        double y;
        bool up;
    };
    void Hits(double x, double z, std::vector<Hit>* out) const {
        out->clear();
        int i = static_cast<int>(std::floor((x - x0) / cell)), j = static_cast<int>(std::floor((z - z0) / cell));
        // a point ON the patch's max edge (its rim at local 512) belongs to the last cell: rim vertices there are tested like the rest
        if (i == n && x <= x0 + n * cell + 1e-3) i = n - 1;
        if (j == n && z <= z0 + n * cell + 1e-3) j = n - 1;
        if (i < 0 || j < 0 || i >= n || j >= n) return;
        for (uint32_t k : cells[static_cast<size_t>(j) * n + i]) {
            const float* a = &pos[3ull * tris[3ull * k]];
            const float* b = &pos[3ull * tris[3ull * k + 1]];
            const float* c = &pos[3ull * tris[3ull * k + 2]];
            const double e1x = b[0] - a[0], e1z = b[2] - a[2], e2x = c[0] - a[0], e2z = c[2] - a[2];
            const double det = e1x * e2z - e1z * e2x;  // = -(normal y) of cross(b - a, c - a)
            if (std::fabs(det) < 1e-9) continue;     // vertical face: a vertical line does not cross it
            const double px = x - a[0], pz = z - a[2];
            const double u = (px * e2z - pz * e2x) / det, v = (e1x * pz - e1z * px) / det;
            if (u < -1e-9 || v < -1e-9 || u + v > 1 + 1e-9) continue;
            const double y = a[1] + u * (b[1] - a[1]) + v * (c[1] - a[1]);
            bool dup = false;
            for (const Hit& h : *out) dup |= std::fabs(h.y - y) < 1e-3 && h.up == (det < 0);
            if (!dup) out->push_back({y, det < 0});
        }
    }
};

// --- a patch's arrays as the engine holds them -> a mesh in world metres ---------------------------------------------------------------
// positions: 12 bytes each (u16 x, y, z over the patch, u16 0, i8 normal direction x 3, 0); records: 8 bytes each (u32 position, ...); indices: `isz` bytes
// each, into the records. (ox, oz) = the patch's min corner. nrm may be null. "" = done, else what is wrong with the arrays.
inline std::string DecodeMesh(int lod, double ox, double oz, const uint8_t* positions, size_t np, const uint8_t* records, size_t nr, const uint8_t* indices,
                              int isz, size_t ni, std::vector<float>* pos, std::vector<float>* nrm, std::vector<uint32_t>* tris) {
    static const double kOff[4][3] = {{-128, 1024, 65536}, {-256, 1536, 65535}, {-512, 3072, 65535}, {-1024, 6144, 65535}};
    if (lod < 9 || lod > 12 || (isz != 2 && isz != 4)) return "lod or index size";
    const double* xz = kOff[lod - 9];
    pos->resize(3 * np);
    if (nrm) nrm->resize(3 * np);
    for (size_t i = 0; i < np; ++i) {
        uint16_t r[4];
        int8_t dd[4];
        memcpy(r, positions + 12 * i, 8);
        memcpy(dd, positions + 12 * i + 8, 4);
        (*pos)[3 * i] = static_cast<float>(r[0] * xz[1] / xz[2] + xz[0] + ox);
        (*pos)[3 * i + 1] = static_cast<float>(r[1] * 4352.0 / 65535.0 - 128.0);
        (*pos)[3 * i + 2] = static_cast<float>(r[2] * xz[1] / xz[2] + xz[0] + oz);
        if (!nrm) continue;
        const double n[3] = {dd[0] / 127.0, dd[1] / 127.0, dd[2] / 127.0};
        const double l = std::sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2]);
        for (int a = 0; a < 3; ++a) (*nrm)[3 * i + a] = static_cast<float>(l > 1e-6 ? n[a] / l : (a == 1 ? 1.0 : 0.0));
    }
    tris->resize(ni);
    for (size_t k = 0; k < ni; ++k) {
        uint32_t ri = 0, pi;
        memcpy(&ri, indices + isz * k, isz);
        if (ri >= nr) return "index out of range";
        memcpy(&pi, records + 8ull * ri, 4);
        if (pi >= np) return "record out of range";
        (*tris)[k] = pi;
    }
    return "";
}

// --- the player buried by a swap (sculpt3d_live.cpp LiftCheck) -----------------------------------------------------------------------
// A swap that raises the ground over a standing player puts him behind the new faces, outside every collision leaf box, and he falls
// through or sticks in the rock (in-game 2026-11-16). The swapped mesh says it exactly: of the surfaces crossing the vertical line over his
// feet (py), the lowest one more than 0.3 m above them is a FLOOR (it looks up: rock between it and him) when he is buried, a ceiling when he
// stands in a bore, a cave or under an overhang. (Physics rays from inside the new rock do not tell it: in-game the up ray hit 2.6 m into
// 5 m of new rock.) Returns the height to lift him to (that floor + 0.2 m), else NaN; nothing deeper than max_depth.
inline double LiftOnMesh(const std::vector<ColumnMesh::Hit>& hits, double py, double max_depth = 60.0) {
    const ColumnMesh::Hit* low = nullptr;
    for (const auto& h : hits)
        if (h.y > py + 0.3 && h.y <= py + max_depth && (!low || h.y < low->y)) low = &h;
    return low && low->up ? low->y + 0.2 : NAN;
}

// --- materials of sculpted rock (no grass in a bore) ------------------------------------------------------------------------------
// Grass and small plants grow from the ground's material wherever a vegetation patch samples it, also on a bore's floor if the floor
// carries the grassy material of the surface above it. A vertex under rock (a ceiling over it within `ceiling` m) or on a face steeper
// than ~45 degrees (normal y < 0.7, the builder's rock class) takes the rock material instead (`[sculpt3d_live] rock_mat`, default the
// builder's rock 1009; the automatic pick below chose this island's forest floor in-game: grass grew on).
inline bool UnderRock(const std::vector<ColumnMesh::Hit>& hits, double y, double ceiling = 40.0) {
    for (const auto& h : hits)
        if (!h.up && h.y > y + 0.5 && h.y <= y + ceiling) return true;
    return false;
}

// The patch's rock material: the most common material of its old vertices that stand on ground steeper than 45 degrees (a neighbour
// 2..16 m away in X / Z at least as far up or down as it is away). 0 = none found.
inline uint32_t SteepMaterial(const std::vector<float>& x, const std::vector<float>& y, const std::vector<float>& z, const std::vector<uint32_t>& mat) {
    const size_t n = std::min({x.size(), y.size(), z.size(), mat.size()});
    std::map<std::pair<int, int>, std::vector<uint32_t>> grid;
    for (size_t i = 0; i < n; ++i) grid[{static_cast<int>(std::floor(x[i] / 16.0f)), static_cast<int>(std::floor(z[i] / 16.0f))}].push_back(static_cast<uint32_t>(i));
    std::map<uint32_t, int> count;
    for (size_t i = 0; i < n; ++i) {
        const int cx = static_cast<int>(std::floor(x[i] / 16.0f)), cz = static_cast<int>(std::floor(z[i] / 16.0f));
        bool steep = false;
        for (int dz = -1; dz <= 1 && !steep; ++dz)
            for (int dx = -1; dx <= 1 && !steep; ++dx) {
                auto it = grid.find({cx + dx, cz + dz});
                if (it == grid.end()) continue;
                for (uint32_t j : it->second) {
                    const double d = std::hypot(x[j] - x[i], z[j] - z[i]);
                    if (d >= 2.0 && d <= 16.0 && std::fabs(y[j] - y[i]) >= d) {
                        steep = true;
                        break;
                    }
                }
            }
        if (steep) ++count[mat[i]];
    }
    uint32_t best = 0;
    int bc = 0;
    for (const auto& [m, c] : count)
        if (c > bc) best = m, bc = c;
    return best;
}

// A plant at y_old over a swapped column: kPlantKeep (its ground moved by at most keep_tol), kPlantRemove (no floor; the nearest
// floor moved more than move_max; or rock overhead within `ceiling` m: under an overhang or in a bore), else the new Y as the instance's
// u24 (y * 4096).
constexpr int kPlantKeep = -1, kPlantRemove = -2;
inline int PlantVerdict(const std::vector<ColumnMesh::Hit>& hits, double y_old, double move_max, double keep_tol = 0.25, double ceiling = 40.0) {
    const ColumnMesh::Hit* best = nullptr;
    for (const auto& h : hits)
        if (h.up && (!best || std::fabs(h.y - y_old) < std::fabs(best->y - y_old))) best = &h;
    if (!best) return kPlantRemove;
    const double d = std::fabs(best->y - y_old);
    if (d > move_max) return kPlantRemove;
    for (const auto& h : hits)
        if (!h.up && h.y > best->y && h.y <= best->y + ceiling) return kPlantRemove;
    if (d <= keep_tol) return kPlantKeep;
    const double y24 = std::round(best->y * 4096.0);
    return y24 < 0 || y24 >= 16777216.0 ? kPlantRemove : static_cast<int>(y24);
}

// Every MaterialDuplex texel the patch's triangles cover: its world X / Z and Y (barycentric over the triangle's control vertices in atlas texel
// space; the texel displacement is left out), its normal's Y and its word. Records: u32 position index, u16 u, u16 v with u = (s + 0.5) / aw.
// normal: the patch's normal atlas (aw x ah RGBA8; a material texel lies on the even ones); empty = every texel level.
inline void TexelWords(const uint8_t* idx, uint32_t isz, int ni, const uint8_t* rec, int nr, const std::vector<float>& vx, const std::vector<float>& vy,
                       const std::vector<float>& vz, uint32_t aw, uint32_t ah, const std::vector<uint32_t>& normal,
                       const std::vector<uint32_t>& dup, uint32_t mw, uint32_t mh, std::vector<double>* txz, std::vector<double>* tyn,
                       std::vector<uint32_t>* tword) {
    std::vector<uint8_t> seen(dup.size(), 0);
    const size_t np = std::min({vx.size(), vy.size(), vz.size()});
    auto index = [&](int k) -> uint32_t {
        if (isz == 4) {
            uint32_t v;
            memcpy(&v, idx + 4ull * k, 4);
            return v;
        }
        uint16_t v;
        memcpy(&v, idx + 2ull * k, 2);
        return v;
    };
    for (int k = 0; k + 2 < ni; k += 3) {
        double s[3], t[3], x[3], y[3], z[3];
        bool ok = true;
        for (int j = 0; j < 3 && ok; ++j) {
            const uint32_t r = index(k + j);
            if (r >= static_cast<uint32_t>(nr)) {
                ok = false;
                break;
            }
            uint32_t pi;
            uint16_t uv[2];
            memcpy(&pi, rec + 8ull * r, 4);
            memcpy(uv, rec + 8ull * r + 4, 4);
            if (pi >= np) {
                ok = false;
                break;
            }
            s[j] = uv[0] * static_cast<double>(aw) / 65536.0 - 0.5, t[j] = uv[1] * static_cast<double>(ah) / 65536.0 - 0.5;
            x[j] = vx[pi], y[j] = vy[pi], z[j] = vz[pi];
        }
        if (!ok) continue;
        const double area = (s[1] - s[0]) * (t[2] - t[0]) - (s[2] - s[0]) * (t[1] - t[0]);
        if (std::fabs(area) < 1e-9) continue;  // a sliver's zero-area half in atlas space
        const double lo_s = std::min({s[0], s[1], s[2]}), hi_s = std::max({s[0], s[1], s[2]});
        const double lo_t = std::min({t[0], t[1], t[2]}), hi_t = std::max({t[0], t[1], t[2]});
        const int ms0 = std::max(0, static_cast<int>(std::ceil((lo_s - 0.01) / 2))), ms1 = std::min<int>(mw - 1, static_cast<int>(std::floor((hi_s + 0.01) / 2)));
        const int mt0 = std::max(0, static_cast<int>(std::ceil((lo_t - 0.01) / 2))), mt1 = std::min<int>(mh - 1, static_cast<int>(std::floor((hi_t + 0.01) / 2)));
        for (int mt = mt0; mt <= mt1; ++mt)
            for (int ms = ms0; ms <= ms1; ++ms) {
                const size_t at = static_cast<size_t>(mt) * mw + ms;
                if (seen[at]) continue;
                const double ps = 2.0 * ms, pt = 2.0 * mt;
                const double w1 = ((ps - s[0]) * (t[2] - t[0]) - (s[2] - s[0]) * (pt - t[0])) / area;
                const double w2 = ((s[1] - s[0]) * (pt - t[0]) - (ps - s[0]) * (t[1] - t[0])) / area;
                const double w0 = 1.0 - w1 - w2;
                constexpr double e = -1e-3;
                if (w0 < e || w1 < e || w2 < e) continue;
                seen[at] = 1;
                txz->push_back(w0 * x[0] + w1 * x[1] + w2 * x[2]);
                txz->push_back(w0 * z[0] + w1 * z[1] + w2 * z[2]);
                tyn->push_back(w0 * y[0] + w1 * y[1] + w2 * y[2]);
                const size_t na = 2 * static_cast<size_t>(mt) * aw + 2 * static_cast<size_t>(ms);
                tyn->push_back(na < normal.size() ? ((normal[na] >> 8 & 255) - 127.5) / 127.5 : 1.0);
                tword->push_back(dup[at]);
            }
    }
}

}  // namespace jc3mod::sculpt3d_live_math
