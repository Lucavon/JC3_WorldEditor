// S3D-ENG: live swap of a loaded terrain patch's mesh with a new topology (sculpt3d_live.h; docs/research/S3_sculpt3d_engine.md §3).
//
// Per patch and tick:
//   Submit (any thread)       mesh -> engine arrays + packfile in jc3_patchmesh.dll (Rust, the bake's own conversion), queued.
//   patch-system hook (idle)  a new STerrainStreamPatchDataInternal (TerrainPatchDataCreate, arrays from the terrain system's allocator,
//                             own flag set: the engine frees them like its own), its GPU resources the way TerrainPatchSetup makes them,
//                             swapped into the render type's user data; Construct re-run (constant buffers, SQuadMetaData, SPatchMetaData),
//                             BFBC box; the physics user data's data pointer = the new object (both holders must agree for the next
//                             stream-in). All patches of a batch in the same tick.
//   kPostSim (game thread)    the new packfile loaded in place (the physics type's allocator), its SdfCompounds' shared data = the new
//                             object, terrain bodies created, the old terrain bodies destroyed; road bodies of the file keep their packfile.
//   retire (>= 8 frames)      old GPU resources and constant buffers destroyed, old data released (ref count x users, then its 0x560 object
//                             freed), old packfile unloaded and freed.
#include "features/sculpt3d_live.h"

#include <Windows.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <deque>
#include <functional>
#include <future>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include "code_patch.h"
#include "config.h"
#include "features/game_jobs.h"
#include "features/live_terrain.h"
#include "features/live_terrain_math.h"
#include "features/coords.h"
#include "features/editor_ops.h"
#include "features/level_design.h"
#include "features/live_veg.h"
#include "features/live_veg_math.h"
#include "features/patch_system.h"
#include "features/sculpt3d_bake_math.h"
#include "features/sculpt3d_live_math.h"
#include "features/teleport.h"
#include "features/vegx_scope_math.h"
#include "features/world_reload.h"
#include "features/world_size.h"
#include "log.h"
#include "parallel.h"

namespace jc3mod::features::sculpt3d_live {
namespace {

namespace sm = jc3mod::sculpt3d_live_math;
namespace lm = jc3mod::live_terrain_math;
namespace bm = jc3mod::sculpt3d_bake_math;
using namespace jc3mod::patch_system;
using live_terrain::PatchObjects;

// --- retail functions (final PDB names; S3_sculpt3d_engine.md §4) ---------------------------------------------------------------------
constexpr uintptr_t kTerrainPatchDataCreate = 0x1410f8940, kTerrainPatchDecRef = 0x1410f7ff0, kSetDerivedConstants = 0x141105d90;
constexpr uintptr_t kCreate2DTexture = 0x141958960, kDestroy2DTexture = 0x141954010, kCreateTextureBuffer = 0x141958340,
                    kDestroyTextureBuffer = 0x141952a40, kCreateAliasedVb = 0x141956660, kDestroyAliasedVb = 0x141956780,
                    kCreatePatchVertexCb = 0x1410cb720, kDestroyConstantBuffer = 0x141952ec0, kConstruct = 0x1410ca280, kBfbcSetAabb = 0x141e3b340;
constexpr uintptr_t kLoadInPlace = 0x141229b30, kUnloadInPlace = 0x141229280;
constexpr uintptr_t kTransientCounter = 0x142da8dd8, kSsdfOffsetConst = 0x1424f4310, kInv15Const = 0x142307e70;
// physics (LT-3's sequence, live_terrain.cpp RecreateBodies)
constexpr uintptr_t kPhysicsSystem = 0x142edc120, kBodyCinfoCtor = 0x141500080, kCreateStaticBody = 0x1401f81d0, kLinkBodyToPfx = 0x140286f90,
                    kDestroyBodies = 0x1414ea080, kStringPtrDtor = 0x1411a0340;
constexpr size_t kSysWorld = 0x30, kSysPfx = 0x1381d8, kPfxFilterSlot = 0xf8, kWorldBodies = 0x20, kWorldBodyCount = 0x28, kWorldStage = 0x670;
constexpr size_t kBodySize = 0x90, kBodyPos = 0x30, kBodyShape = 0x48, kBodyIdField = 0x60;
constexpr size_t kCinfoShape = 0x0, kCinfoFilter = 0x14, kCinfoName = 0x20, kCinfoPos = 0x30;
constexpr size_t kCmpShared = 0x30;
constexpr int kStageDone = 1, kAddInNextStep = 2;
constexpr uint32_t kInvalidBody = 0x7fffffff;
// render map / patch system fields (PatchUpdater 0x1410d5920, PatchSystemUpdate's copies)
constexpr size_t kMapStatic = 0x38, kMapConstSize = 0x60, kMapStaticSize = 0x64;
constexpr size_t kPsWorldParams = 0xbad0, kPsFrustum = 0xbae0;
constexpr size_t kTctxDevice = 0xf8;
// SPlatformAllocator {alloc, free}
constexpr size_t kAllocFn = 0x0, kFreeFn = 0x8;
// engine surface formats (TerrainPatchSetup)
constexpr uint32_t kFmtDisp = 0x38, kFmtRgba8 = 0x1c, kFmtR32u = 0x2a, kFmtSsdf = 0x3d, kFmtIndirection = 0x29, kFmtTriMap = 0x3e, kFmtIdx16 = 0x39,
                   kFmtTriIdx = 0x3d;

constexpr uint64_t kRetireFrames = 8;
constexpr uint64_t kRetireMs = 250;
constexpr int kNotReadyFrames = 90;

// --- guarded access --------------------------------------------------------------------------------------------------------------
bool SafeRead(const void* p, void* out, size_t n) {
    if (!p) return false;
    __try {
        memcpy(out, p, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool SafeWrite(void* dst, const void* src, size_t n) {
    if (!dst) return false;
    __try {
        memcpy(dst, src, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
template <typename T>
T Rd(const uint8_t* base, size_t off, T fallback = T{}) {
    T v{};
    return base && SafeRead(base + off, &v, sizeof v) ? v : fallback;
}
template <typename T>
bool Wr(uint8_t* base, size_t off, T v) {
    return base && SafeWrite(base + off, &v, sizeof v);
}
uint8_t* Ptr(const uint8_t* base, size_t off) { return Rd<uint8_t*>(base, off, nullptr); }
template <typename F>
F Fn(uintptr_t va) {
    return reinterpret_cast<F>(ExeAddress(va));
}

std::string Q(const std::string& s) { return game_jobs::Quote(s); }
std::string Num(long long v) { return std::to_string(v); }
std::string Ms(double v) {
    char b[32];
    snprintf(b, sizeof b, "%.3f", v);
    return b;
}
std::string Error(const std::string& m) { return "{\"ok\":false,\"error\":" + Q(m) + "}"; }
double NowMs() {
    LARGE_INTEGER f, t;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&t);
    return 1000.0 * static_cast<double>(t.QuadPart) / static_cast<double>(f.QuadPart);
}

// --- jc3_patchmesh.dll ---------------------------------------------------------------------------------------------------------
using PmConvertFn = int32_t (*)(const sm::PmIn*, sm::PmOut**);
using PmFreeFn = void (*)(sm::PmOut*);
using PmErrFn = uint32_t (*)(uint8_t*, uint32_t);
using PmAbiFn = uint32_t (*)();
using PmPreviewFn = int32_t (*)(const char*);
struct Pm {
    HMODULE h = nullptr;
    PmConvertFn convert = nullptr;
    PmFreeFn free = nullptr;
    PmErrFn err = nullptr;
    PmPreviewFn preview = nullptr;
    std::wstring path;
    std::string why;
};
std::mutex g_pm_lock;
Pm g_pm;

std::wstring GameDir() {
    wchar_t exe[MAX_PATH] = {};
    GetModuleFileNameW(nullptr, exe, MAX_PATH);
    std::wstring d = exe;
    return d.substr(0, d.find_last_of(L'\\') + 1);
}

std::string Narrow(const std::wstring& w) {
    std::string s;
    for (wchar_t c : w) s += c < 128 ? static_cast<char>(c) : '?';
    return s;
}

const Pm& LoadPm() {
    std::lock_guard<std::mutex> l(g_pm_lock);
    if (g_pm.convert || !g_pm.why.empty()) return g_pm;
    std::vector<std::wstring> paths;
    const wchar_t* cfg = config::Get().sculpt3d_live.patchmesh;
    if (cfg && cfg[0]) paths.push_back(cfg);
    const std::wstring g = GameDir();
    paths.push_back(g + L"jc3_patchmesh.dll");
    paths.push_back(g + L"workspace\\build\\native\\target\\release\\jc3_patchmesh.dll");
    paths.push_back(g + L"workspace\\build\\s3d\\eng\\target\\release\\jc3_patchmesh.dll");
    std::string tried;
    for (const auto& p : paths) {
        if (GetFileAttributesW(p.c_str()) == INVALID_FILE_ATTRIBUTES) {
            tried += (tried.empty() ? "" : ", ") + Narrow(p);
            continue;
        }
        HMODULE h = LoadLibraryExW(p.c_str(), nullptr, LOAD_WITH_ALTERED_SEARCH_PATH);
        if (!h) {
            tried += (tried.empty() ? "" : ", ") + Narrow(p) + " (LoadLibrary " + Num(GetLastError()) + ")";
            continue;
        }
        auto abi = reinterpret_cast<PmAbiFn>(GetProcAddress(h, "pm_abi"));
        g_pm.convert = reinterpret_cast<PmConvertFn>(GetProcAddress(h, "pm_convert"));
        g_pm.free = reinterpret_cast<PmFreeFn>(GetProcAddress(h, "pm_free"));
        g_pm.err = reinterpret_cast<PmErrFn>(GetProcAddress(h, "pm_last_error"));
        g_pm.preview = reinterpret_cast<PmPreviewFn>(GetProcAddress(h, "pm_preview"));
        if (!abi || !g_pm.convert || !g_pm.free || !g_pm.err || !g_pm.preview || abi() != sm::kPmAbi) {
            g_pm.convert = nullptr;
            FreeLibrary(h);
            tried += (tried.empty() ? "" : ", ") + Narrow(p) + " (wrong exports / ABI)";
            continue;
        }
        g_pm.h = h, g_pm.path = p;
        LOG("sculpt3d_live: jc3_patchmesh.dll from %s", Narrow(p).c_str());
        return g_pm;
    }
    g_pm.why = "jc3_patchmesh.dll not found (tried " + tried + "; build: cargo build --release -p jc3-patchmesh in tools/native)";
    return g_pm;
}

std::vector<uint8_t> g_template;
std::once_flag g_template_once;
const std::vector<uint8_t>& Template() {
    std::call_once(g_template_once, [] {
        const std::wstring p = GameDir() + L"workspace\\extracted\\ocean\\unpacked\\09_09_41\\physics.bin";
        FILE* f = nullptr;
        if (_wfopen_s(&f, p.c_str(), L"rb") != 0) f = nullptr;
        if (!f) return;
        fseek(f, 0, SEEK_END);
        const long n = ftell(f);
        fseek(f, 0, SEEK_SET);
        if (n > 0 && n < (1 << 20)) {
            g_template.resize(static_cast<size_t>(n));
            if (fread(g_template.data(), 1, g_template.size(), f) != g_template.size()) g_template.clear();
        }
        fclose(f);
    });
    return g_template;
}

// --- the prepared arrays of one patch (copied out of PmOut) -----------------------------------------------------------------------
struct Prepared {
    int lod = 9, px = 0, pz = 0;
    uint8_t index_size = 2;
    uint32_t nindices = 0, nrecords = 0, npositions = 0, nquads = 0, ntris = 0, nbuckets = 0;
    std::vector<uint8_t> indices, vertices, positions, quad_infos, gti, buckets, tmap, ssdf, collision;
    std::vector<uint32_t> tri_idx, normal, material, color;
    std::vector<float> prims, indirection;
    std::vector<uint16_t> quad_buffer, disp, baked;
    float bbox[6] = {};
    uint32_t aw = 0, ah = 0, mw = 0, mh = 0, iw = 0, ih = 0;
    uint32_t paired = 0, singles = 0, fine = 0, code_max = 0, collision_tris = 0;
    double min_edge = 0;
    std::shared_ptr<const OwnedPatchMesh> src;  // the mesh as converted (materials filled in): converted again when its skirt sides change
    uint32_t default_mat = 0, sides = 0, skirt_quads = 0, skirt_dropped = 0;
    uint32_t solved_quads = 0, solved_texels = 0, solve_far = 0, solve_miss = 0;
    double solve_ms = 0;
    bool colour_only = false;  // LOD 10+ coloured from the build's LOD 10 colour grid: no material (as a 0 x 0 MaterialDuplex)
    bool mat_missing = false;  // LOD 9 submitted while its patch was not loaded: no material to carry, one default over the patch; the
                               // swap carries the file's materials when it goes in (WithFileMaterials)
    std::string sha1;          // `s3d bake`: a finished patch, the arrays of the file the build makes of the live edit (that file's sha1); "" = a
                               // converted mesh. Its rims are a file patch's: a live mesh beside it keeps its skirt
};

template <typename T>
std::vector<T> Copy(const T* p, size_t n) {
    return p && n ? std::vector<T>(p, p + n) : std::vector<T>();
}

}  // namespace

// The texel solve of one patch, memoised: the first conversion (inside Submit, on the volume owner's thread) calls the kernel and keeps the
// result; a later conversion of the same mesh (skirt sides changed, from any thread) gets the kept values and never touches the volume. The
// texels are the same then (the skirts are appended after the given quads; the sculpt quads, tiles, corners and directions do not change).
struct SolveMemo {
    PatchMesh::SolveFn fn = nullptr;  // cleared after the first conversion
    PatchMesh::GroundFn gfn = nullptr;  // the ground texels (same user), cleared with fn
    void* user = nullptr;
    bool has_fn = false, has_gfn = false;  // what the submitter gave (stays after fn / gfn are cleared)
    std::mutex m;
    std::vector<double> b, dv, d, nrm, res;
    bool done = false;
    struct Ground {  // one kept call per op (MemoGround): inputs and output
        std::vector<uint64_t> off;
        std::vector<double> a, b, out;
        bool done = false;
    } g[4];
};

namespace {

int32_t MemoSolve(void* u, uint64_t n, uint64_t nquads, const uint64_t* off, const double* b, const double* dv, double* d, double* nrm, double* res) {
    auto* s = static_cast<SolveMemo*>(u);
    std::lock_guard<std::mutex> l(s->m);
    const size_t n3 = 3 * static_cast<size_t>(n);
    if (s->done && s->b.size() == n3 && !memcmp(s->b.data(), b, n3 * sizeof(double)) && !memcmp(s->dv.data(), dv, n3 * sizeof(double))) {
        memcpy(d, s->d.data(), n * sizeof(double)), memcpy(nrm, s->nrm.data(), n3 * sizeof(double)), memcpy(res, s->res.data(), n * sizeof(double));
        return 0;
    }
    if (!s->fn) {  // not the mesh it solved (should not happen): the texels stay on their control quads
        for (size_t i = 0; i < n; ++i) {
            d[i] = 0, res[i] = 0;
            const double len = std::sqrt(dv[3 * i] * dv[3 * i] + dv[3 * i + 1] * dv[3 * i + 1] + dv[3 * i + 2] * dv[3 * i + 2]);
            for (int a = 0; a < 3; ++a) nrm[3 * i + a] = len > 0 ? dv[3 * i + a] / len : (a == 1 ? 1.0 : 0.0);
        }
        return 0;
    }
    const int32_t rc = s->fn(s->user, n, nquads, off, b, dv, d, nrm, res);
    if (rc == 0) {
        s->b.assign(b, b + n3), s->dv.assign(dv, dv + n3), s->d.assign(d, d + n), s->nrm.assign(nrm, nrm + n3), s->res.assign(res, res + n);
        s->done = true;
    }
    return rc;
}

// The ground texel op of one patch, memoised as MemoSolve: inputs equal to the kept call's -> its output, else the kernel (first conversion only).
int32_t MemoGround(void* u, uint32_t op, uint64_t n, uint64_t ntiles, const uint64_t* off, double ox, double oz, const double* a, const double* b,
                   double* out) {
    auto* s = static_cast<SolveMemo*>(u);
    if (op > 3) return 3;  // 0 displace, 1 normals, 2 colours (LOD 10+), 3 the rock of sculpted faces
    std::lock_guard<std::mutex> l(s->m);
    auto& k = s->g[op];
    // a = n points; b: op 0 n directions, op 1 n eps, op 2 n flags, op 3 n normals (3 each); out per point: 1 value, op 1 a normal, op 3 the 11 of the rock
    constexpr size_t kOut[4] = {1, 3, 1, 11};
    const size_t n3 = 3 * static_cast<size_t>(n), nb = op == 1 ? static_cast<size_t>(n) : n3, no = kOut[op] * static_cast<size_t>(n);
    const size_t noff = op == 0 ? static_cast<size_t>(ntiles) + 1 : 0;
    if (k.done && k.a.size() == n3 && k.b.size() == nb && k.off.size() == noff && !memcmp(k.a.data(), a, n3 * sizeof(double)) &&
        !memcmp(k.b.data(), b, nb * sizeof(double)) && (!noff || !memcmp(k.off.data(), off, noff * sizeof(uint64_t)))) {
        memcpy(out, k.out.data(), no * sizeof(double));
        return 0;
    }
    if (!s->gfn && op >= 2) return 3;  // no colours, no rock: the converter keeps its neutral colour and the file's materials
    if (!s->gfn) {  // not the mesh it displaced (should not happen): displacement 0, normals up
        for (size_t i = 0; i < no; ++i) out[i] = op == 1 && i % 3 == 1 ? 1.0 : 0.0;
        return 0;
    }
    const int32_t rc = s->gfn(s->user, op, n, ntiles, off, ox, oz, a, b, out);
    if (rc == 0) {
        k.a.assign(a, a + n3), k.b.assign(b, b + nb), k.out.assign(out, out + no);
        k.off.assign(off, off + noff);
        k.done = true;
    }
    return rc;
}

std::atomic<long long> g_solved_texels{0};  // texels solved (live == baked) over all conversions
std::atomic<long long> g_colour_texels{0};  // LOD 10+ colour texels from the kernel's colour grid (S3D-ENG)
std::atomic<long long> g_ground_texels{0};  // ground texels displaced (live == baked) over all conversions
std::atomic<double> g_last_ground_ms{0};
std::atomic<long long> g_solve_far{0};
std::atomic<double> g_last_solve_ms{0};

constexpr double kSkirtDepth = 3.0, kSkirtLip = 0.03;
std::atomic<long long> g_last_skirt{0};  // skirt quads of the last converted patch

bool Convert(const PatchMesh& m, uint32_t default_mat, uint32_t sides, Prepared* out, std::string* why) {
    const Pm& pm = LoadPm();
    if (!pm.convert) return *why = pm.why, false;
    const auto& tpl = Template();
    if (m.lod == 9 && tpl.empty()) return *why = "collision template workspace\\extracted\\ocean\\unpacked\\09_09_41\\physics.bin not found", false;
    const auto sq = world_size::WorldSquare();
    sm::PmIn in{};
    in.abi = sm::kPmAbi;
    in.lod = m.lod, in.px = m.px, in.pz = m.pz;
    in.ox = lm::PatchMin(m.px, m.lod, sq.origin_x);
    in.oz = lm::PatchMin(m.pz, m.lod, sq.origin_z);
    const double size = static_cast<double>(1u << m.lod);
    in.bbox_xz[0] = in.ox - 64.0, in.bbox_xz[1] = in.oz - 64.0, in.bbox_xz[2] = in.ox + size + 64.0, in.bbox_xz[3] = in.oz + size + 64.0;
    in.pos = m.pos, in.nrm = m.nrm, in.mat = m.mat, in.nverts = m.nverts;
    in.quads = m.quads, in.nquads = m.nquads, in.tris = m.tris, in.ntris = m.ntris;
    in.default_mat = default_mat;
    if (m.lod == 9) in.template_ = tpl.data(), in.template_len = static_cast<uint32_t>(tpl.size());
    in.margin = config::Get().sculpt3d_live.margin;
    in.skirt_sides = sides, in.skirt_depth = kSkirtDepth, in.skirt_lip = kSkirtLip;
    in.quad_tiles = m.quad_tiles, in.quad_solid = m.quad_solid;
    in.solve_fn = m.solve, in.solve_user = m.solve_user;
    in.ground_fn = m.ground;
    if (m.old_xz && m.old_yn && m.old_word && m.n_old) in.old_xz = m.old_xz, in.old_yn = m.old_yn, in.old_word = m.old_word, in.n_old = m.n_old;
    in.bare = m.bare;
    sm::PmOut* o = nullptr;
    const int32_t rc = pm.convert(&in, &o);
    if (rc != 0 || !o) {
        char buf[600] = {};
        pm.err(reinterpret_cast<uint8_t*>(buf), sizeof buf);
        return *why = "patchmesh (" + Num(rc) + "): " + buf, false;
    }
    Prepared& p = *out;
    p.lod = m.lod, p.px = m.px, p.pz = m.pz;
    p.index_size = static_cast<uint8_t>(o->index_size);
    p.nindices = o->nindices, p.nrecords = o->nrecords, p.npositions = o->npositions, p.nquads = o->nquads, p.ntris = o->ntris, p.nbuckets = o->nbuckets;
    p.indices = Copy(o->indices, static_cast<size_t>(o->nindices) * o->index_size);
    p.vertices = Copy(o->vertices, 8ull * o->nrecords);
    p.positions = Copy(o->positions, 12ull * o->npositions);
    p.quad_infos = Copy(o->quad_infos, 24ull * o->nquads);
    p.tri_idx = Copy(o->triangle_indices, o->ntris);
    p.gti = Copy(o->group_tri_indices, o->ntris);
    p.prims = Copy(o->prims, 4ull * o->ntris);
    p.buckets = Copy(o->buckets, 18ull * o->nbuckets);
    p.quad_buffer = Copy(o->quad_buffer, o->nquads);
    memcpy(p.bbox, o->bbox, sizeof p.bbox);
    p.aw = o->aw, p.ah = o->ah, p.mw = o->mw, p.mh = o->mh, p.iw = o->iw, p.ih = o->ih;
    const size_t at = static_cast<size_t>(o->aw) * o->ah, mt = static_cast<size_t>(o->mw) * o->mh;
    p.tmap = Copy(o->tmap, at);
    p.disp = Copy(o->disp, at);
    p.normal = Copy(o->normal, at);
    p.material = Copy(o->material, mt);
    p.color = Copy(o->color, mt);
    p.baked = Copy(o->baked, mt);
    p.indirection = Copy(o->indirection, static_cast<size_t>(o->iw) * o->ih);
    p.ssdf = Copy(o->ssdf, 512);
    p.collision = Copy(o->collision, o->collision_len);
    p.paired = o->paired, p.singles = o->singles, p.fine = o->fine, p.code_max = o->code_max, p.collision_tris = o->collision_tris;
    p.min_edge = o->min_edge;
    p.default_mat = default_mat, p.sides = sides, p.skirt_quads = o->skirt_quads, p.skirt_dropped = o->skirt_dropped;
    p.solved_quads = o->solved_quads, p.solved_texels = o->solved_texels, p.solve_far = o->solve_far, p.solve_miss = o->solve_miss, p.solve_ms = o->solve_ms;
    if (o->solved_texels) g_solved_texels += o->solved_texels, g_solve_far += o->solve_far, g_last_solve_ms = o->solve_ms;
    if (o->ground_texels) g_ground_texels += o->ground_texels, g_last_ground_ms = o->ground_ms;
    p.colour_only = o->colour_only != 0;
    if (o->colour_texels) g_colour_texels += o->colour_texels;
    g_last_skirt = o->skirt_quads;
    pm.free(o);
    return true;
}

PatchMesh View(const OwnedPatchMesh& o) {
    PatchMesh m;
    m.lod = o.lod, m.px = o.px, m.pz = o.pz;
    m.pos = o.pos.data(), m.nverts = static_cast<uint32_t>(o.pos.size() / 3);
    m.nrm = o.nrm.empty() ? nullptr : o.nrm.data();
    m.mat = o.mat.empty() ? nullptr : o.mat.data();
    m.quads = o.quads.empty() ? nullptr : o.quads.data(), m.nquads = static_cast<uint32_t>(o.quads.size() / 4);
    m.tris = o.tris.empty() ? nullptr : o.tris.data(), m.ntris = static_cast<uint32_t>(o.tris.size() / 3);
    m.quad_tiles = o.quad_tiles.empty() ? nullptr : o.quad_tiles.data();
    m.quad_solid = o.quad_solid.empty() ? nullptr : o.quad_solid.data();
    if (o.old_xz && o.old_yn && o.old_word && !o.old_word->empty() && o.old_xz->size() == 2 * o.old_word->size() && o.old_yn->size() == o.old_xz->size())
        m.old_xz = o.old_xz->data(), m.old_yn = o.old_yn->data(), m.old_word = o.old_word->data(), m.n_old = o.old_word->size();
    m.bare = o.bare.size() == m.nverts && m.nverts ? o.bare.data() : nullptr;
    if (o.solve) {
        m.solve_user = o.solve.get();
        if (o.solve->has_fn) m.solve = &MemoSolve;
        if (o.solve->has_gfn) m.ground = &MemoGround;
    }
    return m;
}

// Skirt side bit of the LOD 9 neighbour (nx, nz) of (px, pz): 1 = X min, 2 = X max, 4 = Z min, 8 = Z max; 0 = not a side neighbour.
uint32_t SideBit(int px, int pz, int nx, int nz) {
    if (nz == pz && nx == px - 1) return 1;
    if (nz == pz && nx == px + 1) return 2;
    if (nx == px && nz == pz - 1) return 4;
    if (nx == px && nz == pz + 1) return 8;
    return 0;
}

// --- tickets ---------------------------------------------------------------------------------------------------------------------
struct Ticket {
    SwapStatus st;
    int pending_collision = 0;  // patches whose collision step has not run yet
};
std::mutex g_lock;
std::map<SwapTicket, Ticket> g_tickets;
std::atomic<uint64_t> g_next_ticket{1};

struct Batch {
    SwapTicket t = 0;
    std::vector<std::shared_ptr<Prepared>> patches;
    int waited = 0;
    double ms_convert = 0;
    bool reapply = false;  // a kept swap going back in after the patch streamed out and in (KeptTick)
};

// The newest swap of every patch (patch-system thread; Handle's revert erases under g_lock): a patch that streams out and back in comes
// back from its FILE (the old ground), so KeptTick puts the kept arrays back once the new instance is ready. Dropped by `s3d revert`.
struct KeptSwap {
    std::shared_ptr<Prepared> p;
    uint8_t* data = nullptr;  // the data object we installed and its transient id: another pair = the file streamed in
    uint32_t transient = 0;
    bool queued = false;
    uint32_t base = 0;        // digest of the FILE version the first swap replaced: a stream-in with another file (a settle installed the
    bool has_base = false;    // baked patch) wins and the kept swap goes (kept_rule::Decide, as live terrain / roads / vegetation)
};
std::atomic<long long> g_kept_dropped{0};

// The file version's digest: CRC-32 of the positions and the indices of a patch data object (what changes between two files). file_positions: the
// CRC of the file's positions when the object holds a height edit's instead (live_terrain::FilePositions; an edit leaves the indices alone).
bool FileDigest(const uint8_t* d, uint32_t* crc, const uint32_t* file_positions = nullptr) {
    const int np = Rd<int>(d, sm::pd::kNumPositions), ni = Rd<int>(d, sm::pd::kNumIndices);
    const uint32_t isz = Rd<uint8_t>(d, sm::pd::kIndexTypeSize);
    if (np <= 0 || np > 4000000 || ni < 0 || ni > 16000000 || (isz != 2 && isz != 4)) return false;
    std::vector<uint8_t> a(file_positions ? 0 : 12ull * np), b(static_cast<size_t>(ni) * isz);
    if (!a.empty() && !SafeRead(Ptr(d, sm::pd::kPositions), a.data(), a.size())) return false;
    if (!b.empty() && !SafeRead(Ptr(d, sm::pd::kIndices), b.data(), b.size())) return false;
    *crc = lm::Crc32(file_positions ? *file_positions : lm::Crc32(0, a.data(), a.size()), b.data(), b.size());
    return true;
}
std::map<std::tuple<int, int, int>, KeptSwap> g_kept_swap;  // g_lock
std::atomic<long long> g_reapplied{0};
std::deque<Batch> g_queue;
std::atomic<int> g_queue_n{0};

void SetState(SwapTicket t, SwapState s, const std::string& why = "") {
    std::lock_guard<std::mutex> l(g_lock);
    auto it = g_tickets.find(t);
    if (it == g_tickets.end()) return;
    it->second.st.state = s;
    if (!why.empty()) it->second.st.why = why;
    if (g_tickets.size() > 512) g_tickets.erase(g_tickets.begin());
}

// --- per-patch info (default material), kept from the last tick that saw the patch ----------------------------------------------
std::mutex g_info_lock;
std::map<std::pair<int, int>, std::shared_ptr<const sm::ColumnMesh>> g_live_mesh;  // LOD 9 patches showing a swapped mesh (g_info_lock)
std::map<std::tuple<int, int, int>, uint32_t> g_default_mat;

// --- requests run on the patch-system thread (ReadPatch, probes) --------------------------------------------------------------
struct Req {
    std::function<std::string(uint8_t* ps)> fn;
    std::string out;
    bool done = false;
};
std::deque<std::shared_ptr<Req>> g_reqs;
std::atomic<int> g_reqs_n{0};
std::condition_variable g_cv;

void CallReq(Req* r, uint8_t* ps) { r->out = r->fn(ps); }
bool SehCall(void (*f)(Req*, uint8_t*), Req* r, uint8_t* ps) {
    __try {
        f(r, ps);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

std::string RunOnPatchThread(std::function<std::string(uint8_t*)> fn, int timeout_ms) {
    auto r = std::make_shared<Req>();
    r->fn = std::move(fn);
    std::unique_lock<std::mutex> l(g_lock);
    g_reqs.push_back(r);
    ++g_reqs_n;
    if (!g_cv.wait_for(l, std::chrono::milliseconds(timeout_ms), [&] { return r->done; }))
        return Error("no answer from the patch-system hook within " + Num(timeout_ms) + " ms (loading, paused, or the hook is not installed)");
    return r->out;
}

// --- retire lists ----------------------------------------------------------------------------------------------------------------
std::atomic<uint64_t> g_frame{0};
struct GpuJunk {
    void* device = nullptr;
    std::vector<void*> tex, tb, cb, vb;
    uint64_t frame = 0;
    ULONGLONG ms = 0;
};
struct DataJunk {
    uint8_t* data = nullptr;  // the old STerrainStreamPatchDataInternal
    int refs = 0;             // users that moved off it
    uint8_t* allocator = nullptr;
    bool free_object = true;  // false: never ours to free (we do free the pool's original too: it is no slot's object any more)
    bool collision_resolved = false;
    uint64_t frame = 0;
    ULONGLONG ms = 0;
};
struct PackJunk {
    void* pack = nullptr;
    uint32_t size = 0;
    uint8_t* allocator = nullptr;
    uint8_t* phys = nullptr;   // road keep: freed once the patch's bodies no longer hold `road_ids`
    std::vector<uint32_t> road_ids;
    uint64_t frame = 0;
    ULONGLONG ms = 0;
};
// Only the patch-system tick touches g_gpu_junk (SwapIn pushes, ProcessRetired pops, PatchTick checks it); Stats reads the atomic count.
std::deque<GpuJunk> g_gpu_junk;
std::atomic<long long> g_gpu_junk_n{0};
std::deque<DataJunk> g_data_junk;
std::mutex g_data_junk_lock;  // SwapIn / ProcessRetired run on the patch-system tick, ResolveCollision on kPostSim: not proven one thread
std::mutex g_pack_lock;
std::deque<PackJunk> g_pack_junk;

// --- pending collision steps (kPostSim) -----------------------------------------------------------------------------------------
struct CollJob {
    SwapTicket t = 0;
    int x = 0, z = 0;
    uint8_t* phys = nullptr;
    uint8_t* new_data = nullptr;
    uint8_t* old_data = nullptr;
    void* expect_hk = nullptr;
    std::vector<uint8_t> pack;
    uint8_t* allocator = nullptr;  // SPhysicsStreamPatchCtx.m_Allocator
};
std::mutex g_coll_lock;
std::deque<CollJob> g_coll;
std::atomic<int> g_coll_n{0};

// --- stats -------------------------------------------------------------------------------------------------------------------------
std::atomic<long long> g_swaps{0}, g_refused{0}, g_coll_done{0}, g_coll_dropped{0}, g_gpu_freed{0}, g_data_freed{0}, g_pack_freed{0},
    g_faults{0}, g_kept_roads{0};
std::atomic<double> g_last_render_ms{0}, g_last_coll_ms{0}, g_last_convert_ms{0};

long long DataJunkCount() {
    std::lock_guard<std::mutex> l(g_data_junk_lock);
    return static_cast<long long>(g_data_junk.size());
}

void ResolveCollision(uint8_t* old_data) {
    std::lock_guard<std::mutex> l(g_data_junk_lock);
    for (auto& d : g_data_junk)
        if (d.data == old_data) d.collision_resolved = true;
}

// --- engine calls (SEH-guarded) -------------------------------------------------------------------------------------------------
void* Alloc(uint8_t* allocator, size_t n) {
    using AllocFn = void* (*)(void*, uint64_t, uint32_t);
    __try {
        return Rd<AllocFn>(allocator, kAllocFn, nullptr)(allocator, n, 16);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}
bool Free(uint8_t* allocator, void* p) {
    using FreeFn = void (*)(void*, void*);
    if (!p) return true;
    __try {
        Rd<FreeFn>(allocator, kFreeFn, nullptr)(allocator, p);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

uint8_t* CallDataCreate(uint8_t* sys) {
    __try {
        return Fn<uint8_t* (*)(void*)>(kTerrainPatchDataCreate)(sys);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}
bool CallDecRef(uint8_t* d) {
    __try {
        Fn<void (*)(void*)>(kTerrainPatchDecRef)(d);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool CallSetDerived(uint8_t* buf2d) {
    __try {
        Fn<void (*)(void*)>(kSetDerivedConstants)(buf2d);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

struct Tex2DParams {  // Graphics::SCreate2DTextureParams (0x50)
    uint32_t width, height, slices, mips, esram, format, multisample, usage, pool, pad0;
    const char* name;
    const void* data;
    uint32_t data_size, layout, tile_mode, flags;
    uint8_t tag;
    uint8_t pad1[7];
};
static_assert(sizeof(Tex2DParams) == 0x50, "SCreate2DTextureParams");
struct TbParams {  // Graphics::SCreateTextureBufferParams (0x30)
    uint32_t format;
    int32_t count;
    uint32_t usage, pool, esram, pad0;
    const void* data;
    const char* name;
    uint32_t stride;
    uint8_t flags, tag, pad1[2];
};
static_assert(sizeof(TbParams) == 0x30, "SCreateTextureBufferParams");

void* CallCreateTex(void* dev, const Tex2DParams* p) {
    __try {
        return Fn<void* (*)(void*, const void*)>(kCreate2DTexture)(dev, p);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}
void* CallCreateTb(void* dev, const TbParams* p) {
    __try {
        return Fn<void* (*)(void*, const void*)>(kCreateTextureBuffer)(dev, p);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}
void* CallCreateVb(void* dev, void* tb) {
    __try {
        return Fn<void* (*)(void*, void*)>(kCreateAliasedVb)(dev, tb);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}
void* CallCreateVertexCb(void* dev, uint32_t w, uint32_t h, const float* origin, uint32_t lod) {
    __try {
        return Fn<void* (*)(void*, uint32_t, uint32_t, const float*, uint32_t)>(kCreatePatchVertexCb)(dev, w, h, origin, lod);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}
bool CallDestroy(uintptr_t fn, void* dev, void* obj) {
    if (!obj) return true;
    __try {
        Fn<void (*)(void*, void*)>(fn)(dev, obj);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool CallConstruct(sm::ConstructArgs* args, uint8_t* data) {
    __try {
        Fn<void (*)(void*, void*, void*)>(kConstruct)(nullptr, args->a, data);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool CallBfbc(void* bfbc, uint16_t occludee, const float* bb) {
    __try {
        Fn<void (*)(void*, uint16_t, const float*, const float*)>(kBfbcSetAabb)(bfbc, occludee, bb, bb + 3);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

Tex2DParams TexParams(uint32_t w, uint32_t h, uint32_t slices, uint32_t fmt, const char* name, const void* data, uint32_t size) {
    Tex2DParams p{};
    p.width = w, p.height = h, p.slices = slices, p.mips = 1, p.esram = 0, p.format = fmt, p.multisample = 1, p.usage = 0, p.pool = 0;
    p.name = name, p.data = data, p.data_size = size, p.layout = 1, p.tile_mode = 0xff, p.flags = 0x2028, p.tag = 10;
    return p;
}

// --- building the new data object -------------------------------------------------------------------------------------------------
struct Built {
    uint8_t* data = nullptr;
    uint8_t* allocator = nullptr;        // the terrain system allocator the arrays came from
    std::vector<void*> allocs;           // for a failed build
    uint8_t mesh[sm::u::kMeshSize] = {};  // the new STerrainPatchMesh
    void* vertex_cb = nullptr;
    void* device = nullptr;
    std::vector<void*> tex, tb, vb;      // made here (destroyed if the build fails)
};

bool PutBuf(Built* b, size_t off, const void* src, size_t bytes, uint32_t elem) {
    void* p = bytes ? Alloc(b->allocator, bytes) : nullptr;
    if (bytes && !p) return false;
    if (p) {
        memcpy(p, src, bytes);
        b->allocs.push_back(p);
    }
    Wr<void*>(b->data, off + sm::pd::kBufData, p);
    Wr<uint32_t>(b->data, off + sm::pd::kBufTotal, static_cast<uint32_t>(bytes));
    Wr<uint32_t>(b->data, off + sm::pd::kBufElem, elem);
    Wr<uint8_t>(b->data, off + sm::pd::kBufOwn, p ? 1 : 0);
    return true;
}
bool PutBuf2D(Built* b, size_t off, const void* src, size_t bytes, uint32_t elem, uint32_t w, uint32_t h, uint32_t slices) {
    if (!PutBuf(b, off, src, bytes, elem)) return false;
    Wr<uint32_t>(b->data, off + sm::pd::kBufW, w);
    Wr<uint32_t>(b->data, off + sm::pd::kBufH, h);
    Wr<uint32_t>(b->data, off + sm::pd::kBufSlices, slices);
    return CallSetDerived(b->data + off);
}

void DiscardBuilt(Built* b) {
    for (void* t : b->tex) CallDestroy(kDestroy2DTexture, b->device, t);
    for (void* v : b->vb) CallDestroy(kDestroyAliasedVb, b->device, v);
    for (void* t : b->tb) CallDestroy(kDestroyTextureBuffer, b->device, t);
    CallDestroy(kDestroyConstantBuffer, b->device, b->vertex_cb);
    for (void* p : b->allocs) Free(b->allocator, p);
    if (b->data) Free(b->allocator, b->data);
    *b = Built();
}

// The CPU object (TerrainPatchDataInside's fill) and the GPU resources (TerrainPatchSetup's state-2 branch).
bool Build(const Prepared& p, const PatchObjects& o, uint8_t* ps, Built* b, std::string* why) {
    uint8_t* old = o.data;
    uint8_t* sys = Ptr(old, sm::pd::kSystem);  // STerrainSystemCtx*
    b->allocator = Ptr(sys, 0);
    b->device = Ptr(o.terrain_ctx, kTctxDevice);  // STerrainPatchSystemCtx +0xf8 (Construct's device; LT-2 verified)
    if (!sys || !b->allocator || !b->device) return *why = "terrain system / allocator / device not found", false;
    b->data = CallDataCreate(sys);
    if (!b->data) return *why = "TerrainPatchDataCreate failed", false;
    uint8_t* d = b->data;
    // bounding box: X / Z as the loaded patch has them (world clip), Y from the mesh
    float bb[6];
    SafeRead(old, bb, sizeof bb);
    bb[1] = p.bbox[1], bb[4] = p.bbox[4];
    SafeWrite(d, bb, sizeof bb);
    Wr<int>(d, sm::pd::kX, p.px);
    Wr<int>(d, sm::pd::kZ, p.pz);
    Wr<int>(d, sm::pd::kLod, p.lod);
    Wr<int>(d, sm::pd::kNumIndices, static_cast<int>(p.nindices));
    Wr<int>(d, sm::pd::kNumVertices, static_cast<int>(p.nrecords));
    Wr<int>(d, sm::pd::kNumPositions, static_cast<int>(p.npositions));
    Wr<uint32_t>(d, sm::pd::kNumQuads, p.nquads);
    Wr<uint8_t>(d, sm::pd::kIndexTypeSize, p.index_size);
    bool ok = true;
    // cull info and primitives: plain arrays (TerrainPatchDataInside copies them with the allocator)
    void* cb = Alloc(b->allocator, std::max<size_t>(p.buckets.size(), 18));
    void* qb = Alloc(b->allocator, std::max<size_t>(2 * p.quad_buffer.size(), 2));
    void* pr = Alloc(b->allocator, std::max<size_t>(4 * p.prims.size(), 16));
    if (!cb || !qb || !pr) return *why = "allocation failed", DiscardBuilt(b), false;
    b->allocs.insert(b->allocs.end(), {cb, qb, pr});
    memcpy(cb, p.buckets.data(), p.buckets.size());
    memcpy(qb, p.quad_buffer.data(), 2 * p.quad_buffer.size());
    memcpy(pr, p.prims.data(), 4 * p.prims.size());
    Wr<void*>(d, sm::pd::kCullBuckets, cb);
    Wr<uint32_t>(d, sm::pd::kCullBucketCount, p.nbuckets);
    Wr<void*>(d, sm::pd::kQuadBuffer, qb);
    Wr<uint32_t>(d, sm::pd::kQuadBufferCount, static_cast<uint32_t>(p.quad_buffer.size()));
    Wr<void*>(d, sm::pd::kPrimitives, pr);
    ok &= PutBuf(b, sm::pd::kVertices, p.vertices.data(), p.vertices.size(), 8);
    ok &= PutBuf(b, sm::pd::kPositions, p.positions.data(), p.positions.size(), 12);
    ok &= PutBuf(b, sm::pd::kIndices, p.indices.data(), p.indices.size(), p.index_size);
    ok &= PutBuf(b, sm::pd::kQuadInfos, p.quad_infos.data(), p.quad_infos.size(), 24);
    ok &= PutBuf(b, sm::pd::kTriangleIndices, p.tri_idx.data(), 4 * p.tri_idx.size(), 1);
    ok &= PutBuf(b, sm::pd::kGroupTriIndices, p.gti.data(), p.gti.size(), 1);
    ok &= PutBuf2D(b, sm::pd::kTriangleMap, p.tmap.data(), p.tmap.size(), 1, p.aw, p.ah, 1);
    ok &= PutBuf2D(b, sm::pd::kDisplacement, p.disp.data(), 2 * p.disp.size(), 2, p.aw, p.ah, 1);
    ok &= PutBuf2D(b, sm::pd::kBaked, p.baked.data(), 2 * p.baked.size(), 2, p.mw, p.mh, 1);
    ok &= PutBuf2D(b, sm::pd::kNormal, p.normal.data(), 4 * p.normal.size(), 4, p.aw, p.ah, 1);
    // a colour-only LOD 10+ patch has no MaterialDuplex (W = H = 0 in the fresh data), as the builder's LOD 10 file: TerrainPatchSetup then makes
    // no material texture and the patch is shaded from its colour
    if (!p.colour_only) ok &= PutBuf2D(b, sm::pd::kMaterial, p.material.data(), 4 * p.material.size(), 4, p.mw, p.mh, 1);
    ok &= PutBuf2D(b, sm::pd::kColor, p.color.data(), 4 * p.color.size(), 4, p.mw, p.mh, 1);
    ok &= PutBuf2D(b, sm::pd::kSsdf, p.ssdf.data(), p.ssdf.size(), 1, 16, 16, static_cast<uint32_t>(p.ssdf.size() / 256));
    ok &= PutBuf2D(b, sm::pd::kIndirection, p.indirection.data(), 4 * p.indirection.size(), 4, p.iw, p.ih, 1);
    const uint8_t quality[16] = {};
    ok &= PutBuf2D(b, sm::pd::kQuality, quality, 4, 1, 2, 2, 1);
    if (!ok) return *why = "allocation / SetDerivedConstants failed", DiscardBuilt(b), false;
    float ssdf[6];
    sm::SsdfInfo(p.aw, p.ah, p.iw, p.ih, Rd<float>(reinterpret_cast<uint8_t*>(ExeAddress(kSsdfOffsetConst)), 0),
                 Rd<float>(reinterpret_cast<uint8_t*>(ExeAddress(kInv15Const)), 0), ssdf);
    SafeWrite(d + sm::pd::kSsdfInfo, ssdf, sizeof ssdf);
    Wr<int>(d, sm::pd::kSsdfInfo + 0x18, static_cast<int>(p.iw));
    Wr<int>(d, sm::pd::kSsdfInfo + 0x1c, static_cast<int>(p.ih));
    Wr<uint32_t>(d, sm::pd::kState, 0);
    Wr<uint32_t>(d, sm::pd::kRef, p.lod == 9 && o.phys ? 2u : 1u);
    Wr<uint32_t>(d, sm::pd::kTransient, static_cast<uint32_t>(InterlockedIncrement(reinterpret_cast<volatile LONG*>(ExeAddress(kTransientCounter)))));

    // GPU (TerrainPatchSetup state 2)
    uint8_t* m = b->mesh;
    auto tex = [&](size_t mesh_off, uint32_t w, uint32_t h, uint32_t slices, uint32_t fmt, const char* name, const void* data, uint32_t size,
                   uint32_t flags_xor = 0) {
        Tex2DParams tp = TexParams(w, h, slices, fmt, name, data, size);
        tp.flags ^= flags_xor;
        void* t = CallCreateTex(b->device, &tp);
        if (!t) return false;
        b->tex.push_back(t);
        memcpy(m + mesh_off, &t, 8);
        memcpy(m + mesh_off + 8, &w, 4);
        memcpy(m + mesh_off + 12, &h, 4);
        return true;
    };
    ok &= tex(sm::u::kTexDisp, p.aw, p.ah, 1, kFmtDisp, "terrain_displacement", p.disp.data(), static_cast<uint32_t>(2 * p.disp.size()));
    ok &= tex(sm::u::kTexNormal, p.aw, p.ah, 1, kFmtRgba8, "terrain_normal", p.normal.data(), static_cast<uint32_t>(4 * p.normal.size()));
    if (!p.colour_only) {
        ok &= tex(sm::u::kTexMaterial, p.mw, p.mh, 1, kFmtR32u, "terrain_material_data", p.material.data(), static_cast<uint32_t>(4 * p.material.size()));
    } else {
        memset(m + sm::u::kTexMaterial, 0, 16);  // the material slot null, as TerrainPatchSetup leaves it for a duplex not wider than 1
    }
    // without a material TerrainPatchSetup creates the colour with flag 0x80 (CreateTerrainPatchTexture's 5th argument = duplex width <= 1)
    ok &= tex(sm::u::kTexColor, p.mw, p.mh, 1, kFmtRgba8, "terrain_color_data", p.color.data(), static_cast<uint32_t>(4 * p.color.size()),
              p.colour_only ? 0x80u : 0u);
    ok &= tex(sm::u::kTexSsdf, 16, 16, static_cast<uint32_t>(p.ssdf.size() / 256), kFmtSsdf, "terrain_ssdf_atlas", p.ssdf.data(),
              static_cast<uint32_t>(p.ssdf.size()));
    ok &= tex(sm::u::kTexIndirection, p.iw, p.ih, 1, kFmtIndirection, "terrain_indirection_map", p.indirection.data(),
              static_cast<uint32_t>(4 * p.indirection.size()));
    if (p.lod == 9) ok &= tex(sm::u::kTexTriMap, p.aw, p.ah, 1, kFmtTriMap, "terrain_trianglemap", p.tmap.data(), static_cast<uint32_t>(p.tmap.size()));
    // the colour CPU copy is freed after the upload at every LOD (TerrainPatchSetup); keep that
    auto tb = [&](size_t mesh_off, uint32_t fmt, int count, const void* data, uint32_t stride, uint8_t flags) {
        TbParams t{};
        t.format = fmt, t.count = count, t.usage = 1, t.data = data, t.name = "RenderBlockTerrain", t.stride = stride, t.flags = flags, t.tag = 10;
        void* h = CallCreateTb(b->device, &t);
        if (!h) return static_cast<void*>(nullptr);
        b->tb.push_back(h);
        memcpy(m + mesh_off, &h, 8);
        return h;
    };
    void* vtb = tb(sm::u::kVerticesTb, kFmtR32u, static_cast<int>(2 * p.nrecords), p.vertices.data(), 0, 0x84);
    ok &= vtb != nullptr;
    if (vtb) {
        void* vb = CallCreateVb(b->device, vtb);
        ok &= vb != nullptr;
        if (vb) b->vb.push_back(vb), memcpy(m + sm::u::kVerticesVb, &vb, 8);
    }
    ok &= tb(sm::u::kIndicesTb, p.index_size == 2 ? kFmtIdx16 : kFmtR32u, static_cast<int>(p.nindices), p.indices.data(), 0, 0x40) != nullptr;
    ok &= tb(sm::u::kPositionsTb, kFmtRgba8, static_cast<int>(p.npositions), p.positions.data(), 12, 0x01) != nullptr;
    if (p.lod == 9) ok &= tb(sm::u::kTriIndicesTb, kFmtTriIdx, static_cast<int>(p.tri_idx.size()), p.tri_idx.data(), 4, 0x01) != nullptr;
    memcpy(m + sm::u::kNumIndicesField, &p.nindices, 4);
    // vertex program constants: the patch origin as the engine computes it
    float wp[4] = {};
    SafeRead(ps + kPsWorldParams, wp, sizeof wp);
    float origin[3] = {0, 0, 0};
    sm::PatchOrigin(wp, p.px, p.pz, p.lod, &origin[0], &origin[2]);
    b->vertex_cb = CallCreateVertexCb(b->device, p.aw, p.ah, origin, static_cast<uint32_t>(p.lod));
    ok &= b->vertex_cb != nullptr;
    if (!ok) return *why = "a GPU resource could not be created", DiscardBuilt(b), false;
    // drop the colour CPU copy like the engine
    void* col = Ptr(d, sm::pd::kColor);
    Wr<void*>(d, sm::pd::kColor, nullptr);
    Wr<uint8_t>(d, sm::pd::kColor + sm::pd::kBufOwn, 0);
    for (auto it = b->allocs.begin(); it != b->allocs.end(); ++it)
        if (*it == col) {
            Free(b->allocator, col);
            b->allocs.erase(it);
            break;
        }
    return true;
}

// The patch is plainly constructed: render user data created, render header constructed and not changing, data complete.
bool Ready(const PatchObjects& o, int lod, std::string* why) {
    if (!o.user || !o.data) return *why = o.why.empty() ? "not loaded" : o.why, false;
    if (!o.render_hdr || !o.render_map || !o.terrain_ctx || !o.render_type_ctx) return *why = o.why.empty() ? "render objects not found" : o.why, false;
    if (Rd<int>(o.user, sm::u::kState) != sm::u::kCreated) return *why = "render user data not created (state " + Num(Rd<int>(o.user, sm::u::kState)) + ")", false;
    const uint16_t st = Rd<uint16_t>(o.render_hdr, kHdrStatus);
    if (!(st & 0x1) || (st & (0x2 | 0x4 | 0x80))) return *why = "render patch status " + Num(st) + " (constructed, not changing, needed)", false;
    const uint16_t sst = o.stream_hdr ? Rd<uint16_t>(o.stream_hdr, kHdrStatus) : 0;
    if (!(sst & 0x1) || (sst & (0x2 | 0x80))) return *why = "stream patch status " + Num(sst), false;
    if (Rd<uint32_t>(o.data, sm::pd::kState) != 0) return *why = "patch data still loading", false;
    if (lod == 9) {
        if (!o.phys || !o.phys_type_ctx) return *why = "no physics patch (outside the collision window?)", false;
        const int ps = Rd<int>(o.phys, sm::ph::kState);
        if ((ps != 2 && ps != 3) || Ptr(o.phys, sm::ph::kData) != o.data) return *why = "physics patch state " + Num(ps) + " / other data", false;
    }
    return true;
}

// Swaps one built patch in (patch-system thread, job idle). Returns the collision job for LOD 9.
bool SwapIn(const Prepared& p, const PatchObjects& o, uint8_t* ps, Built* b, SwapTicket t, std::string* why) {
    uint8_t* old = o.data;
    // old GPU objects of the user data, for the deferred destroy
    GpuJunk junk;
    junk.device = b->device;
    uint8_t oldmesh[sm::u::kMeshSize];
    if (!SafeRead(o.user + sm::u::kMesh, oldmesh, sizeof oldmesh)) return *why = "user data unreadable", false;
    auto ptr = [&](size_t off) {
        void* v;
        memcpy(&v, oldmesh + off, 8);
        return v;
    };
    for (size_t off : {sm::u::kTexDisp, sm::u::kTexBaked, sm::u::kTexNormal, sm::u::kTexMaterial, sm::u::kTexColor, sm::u::kTexIndirection,
                       sm::u::kTexSsdf, sm::u::kTexTriMap})
        if (ptr(off)) junk.tex.push_back(ptr(off));
    for (size_t off : {sm::u::kVerticesTb, sm::u::kIndicesTb, sm::u::kPositionsTb, sm::u::kTriIndicesTb})
        if (ptr(off)) junk.tb.push_back(ptr(off));
    if (ptr(sm::u::kVerticesVb)) junk.vb.push_back(ptr(sm::u::kVerticesVb));
    if (void* v = Ptr(o.user, sm::u::kVertexConstants)) junk.cb.push_back(v);
    if (void* v = Ptr(o.user, sm::u::kQuadInfoTb)) junk.tb.push_back(v);
    // the 8 constant buffers Construct made in the render map's slot constants
    const uint32_t const_size = Rd<uint32_t>(o.render_map, kMapConstSize);
    uint8_t* consts = Ptr(o.render_map, kMapConstMem) + static_cast<size_t>(const_size) * o.render_slot;
    for (size_t off : sm::kConstCbs)
        if (void* v = Ptr(consts, off)) junk.cb.push_back(v);

    // user data: data, mesh, vertex constants, quad infos (one block of writes; the render update copies the mesh next frame)
    uint8_t* d = b->data;
    Wr<uint8_t*>(o.user, sm::u::kData, d);
    SafeWrite(o.user + sm::u::kMesh, b->mesh, sm::u::kMeshSize);
    Wr<void*>(o.user, sm::u::kVertexConstants, b->vertex_cb);
    Wr<uint8_t*>(o.user, sm::u::kQuadInfo, Ptr(d, sm::pd::kQuadInfos));
    Wr<void*>(o.user, sm::u::kQuadInfoTb, nullptr);
    Wr<uint32_t>(o.user, sm::u::kNumQuads, p.nquads);
    // Construct: constant buffers, SQuadMetaData, SPatchMetaData (the fragment's argument block)
    uint8_t* map = o.render_map;
    const uint16_t handle = static_cast<uint16_t>(o.render_slot);
    sm::ConstructArgs args = sm::MakeConstructArgs(
        reinterpret_cast<uint64_t>(ps + kPsWorldParams), reinterpret_cast<uint64_t>(ps + kPsFrustum), handle,
        reinterpret_cast<uint64_t>(Ptr(map, kMapHeaders)), reinterpret_cast<uint64_t>(map), reinterpret_cast<uint64_t>(Ptr(map, kMapConstMem)), const_size,
        reinterpret_cast<uint64_t>(Ptr(map, kMapTypeCtx)), reinterpret_cast<uint64_t>(Ptr(map, kMapStatic)), Rd<uint32_t>(map, kMapStaticSize),
        reinterpret_cast<uint64_t>(Ptr(o.render_hdr, kHdrDyn)));
    if (!CallConstruct(&args, d)) ++g_faults, *why = "fault in Construct";
    float bb[6];
    SafeRead(d, bb, sizeof bb);
    CallBfbc(Ptr(map, kMapBfbc), Rd<uint16_t>(o.render_hdr, kHdrOccludee), bb);
    // physics holder
    if (p.lod == 9 && o.phys) Wr<uint8_t*>(o.phys, sm::ph::kData, d);
    // retire
    junk.frame = g_frame.load(), junk.ms = GetTickCount64();
    g_gpu_junk.push_back(std::move(junk));
    g_gpu_junk_n.store(static_cast<long long>(g_gpu_junk.size()));
    DataJunk dj;
    dj.data = old, dj.refs = (p.lod == 9 && o.phys) ? 2 : 1, dj.allocator = b->allocator, dj.collision_resolved = p.lod != 9 || !o.phys;
    dj.frame = g_frame.load(), dj.ms = GetTickCount64();
    {
        std::lock_guard<std::mutex> l(g_data_junk_lock);
        g_data_junk.push_back(dj);
    }
    if (p.lod == 9 && o.phys) {
        CollJob j;
        j.t = t, j.x = p.px, j.z = p.pz, j.phys = o.phys, j.new_data = d, j.old_data = old, j.expect_hk = Ptr(o.phys, sm::ph::kHk);
        j.pack = p.collision;
        j.allocator = Ptr(o.phys_type_ctx, 0x8);
        std::lock_guard<std::mutex> l(g_coll_lock);
        g_coll.push_back(std::move(j));
        g_coll_n = static_cast<int>(g_coll.size());
    }
    return true;
}

void ProcessRetired(uint8_t* ps) {
    if (!Rd<int>(ps, kPsJobDone)) return;
    const uint64_t f = g_frame.load();
    const ULONGLONG now = GetTickCount64();
    while (!g_gpu_junk.empty() && sm::RetireDue(f, g_gpu_junk.front().frame, now, g_gpu_junk.front().ms, kRetireFrames, kRetireMs)) {
        GpuJunk& j = g_gpu_junk.front();
        bool ok = true;
        for (void* t : j.tex) ok &= CallDestroy(kDestroy2DTexture, j.device, t);
        for (void* v : j.vb) ok &= CallDestroy(kDestroyAliasedVb, j.device, v);
        for (void* t : j.tb) ok &= CallDestroy(kDestroyTextureBuffer, j.device, t);
        for (void* c : j.cb) ok &= CallDestroy(kDestroyConstantBuffer, j.device, c);
        if (!ok) ++g_faults;
        ++g_gpu_freed;
        g_gpu_junk.pop_front();
        g_gpu_junk_n.store(static_cast<long long>(g_gpu_junk.size()));
    }
    std::lock_guard<std::mutex> lj(g_data_junk_lock);
    for (auto it = g_data_junk.begin(); it != g_data_junk.end();) {
        if (!it->collision_resolved || !sm::RetireDue(f, it->frame, now, it->ms, kRetireFrames, kRetireMs)) {
            ++it;
            continue;
        }
        const uint32_t ref = Rd<uint32_t>(it->data, sm::pd::kRef);
        if (ref > static_cast<uint32_t>(it->refs)) {  // someone else holds it (a vegetation job, a query): wait
            ++it;
            continue;
        }
        bool ok = true;
        for (int k = 0; k < it->refs && Rd<uint32_t>(it->data, sm::pd::kRef) > 0; ++k) ok &= CallDecRef(it->data);
        if (ok && Rd<uint32_t>(it->data, sm::pd::kRef) == 0 && it->free_object) Free(it->allocator, it->data);
        if (!ok) ++g_faults;
        ++g_data_freed;
        it = g_data_junk.erase(it);
    }
}

// --- kPostSim: the collision step ---------------------------------------------------------------------------------------------
using CinfoCtorFn = void (*)(void* cinfo);
using CreateStaticFn = uint32_t* (*)(void* world, uint32_t* id, const void* cinfo, int mode, uint8_t flags);
using LinkBodyFn = void (*)(void* sys, const uint32_t* id, void* pfx);
using DestroyBodiesFn = void (*)(void* world, const uint32_t* ids, int n, int activation);
using StrDtorFn = void (*)(void* s);
using PfxFilterFn = uint32_t (*)(void* pfx);
using LoadInPlaceFn = void* (*)(void* buf, int size, void* registry, const char** err);
using UnloadInPlaceFn = void (*)(void* buf, int size);

bool CallCinfo(uint8_t* cinfo, void* pfx) {
    __try {
        Fn<CinfoCtorFn>(kBodyCinfoCtor)(cinfo);
        const uint8_t* vt = *reinterpret_cast<uint8_t**>(pfx);
        const uint32_t filter = (*reinterpret_cast<const PfxFilterFn*>(vt + kPfxFilterSlot))(pfx);
        memcpy(cinfo + kCinfoFilter, &filter, 4);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool CallCreateStatic(uint8_t* sys, uint8_t* world, const uint8_t* cinfo, void* pfx, uint32_t* id) {
    __try {
        *id = kInvalidBody;
        Fn<CreateStaticFn>(kCreateStaticBody)(world, id, cinfo, kAddInNextStep, 0);
        if (*id != kInvalidBody) Fn<LinkBodyFn>(kLinkBodyToPfx)(sys, id, pfx);
        return *id != kInvalidBody;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
bool CallDestroyBodies(uint8_t* world, const uint32_t* ids, int n) {
    if (n <= 0) return true;
    __try {
        Fn<DestroyBodiesFn>(kDestroyBodies)(world, ids, n, 0);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
void CallStrDtor(uint8_t* s) {
    __try {
        Fn<StrDtorFn>(kStringPtrDtor)(s);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

void* CallLoadInPlace(void* buf, int size) {
    __try {
        const char* err = nullptr;
        return Fn<LoadInPlaceFn>(kLoadInPlace)(buf, size, nullptr, &err);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}
bool CallUnloadInPlace(void* buf, int size) {
    __try {
        Fn<UnloadInPlaceFn>(kUnloadInPlace)(buf, size);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

// SdfCompound objects of a loaded packfile container (NamedVariant {name, className, object}).
std::vector<uint8_t*> Compounds(uint8_t* container) {
    std::vector<uint8_t*> out;
    uint8_t* vars = Ptr(container, 0);
    const int nv = Rd<int>(container, 8) & 0x3fffffff;
    for (int i = 0; i < nv && i < 64; ++i) {
        uint8_t* v = vars + 0x18 * static_cast<size_t>(i);
        char cls[12] = {};
        if (!SafeRead(Ptr(v, 8), cls, sizeof cls) || memcmp(cls, "SdfCompound", sizeof cls)) continue;
        if (uint8_t* obj = Ptr(v, 0x10)) out.push_back(obj);
    }
    return out;
}

bool BodyOk(uint8_t* world, uint32_t id) {
    uint8_t* bodies = Ptr(world, kWorldBodies);
    const uint32_t n = Rd<uint32_t>(world, kWorldBodyCount);
    return bodies && id < n && Rd<uint32_t>(bodies + kBodySize * static_cast<size_t>(id), kBodyIdField, kInvalidBody) == id;
}

// The number of the old packfile's terrain (SdfCompound) bodies: its compounds that are the shapes of the first bodies.
int OldTerrainBodies(uint8_t* world, const uint32_t* ids, int n, void* old_pack, uint32_t old_size) {
    int k = 0;
    uint8_t* bodies = Ptr(world, kWorldBodies);
    for (; k < n; ++k) {
        if (!BodyOk(world, ids[k])) break;
        // terrain bodies' shapes are the SdfCompound objects inside the old packfile; road bodies come after them (MakeRoadBody makes
        // their shapes outside the packfile)
        uint8_t* shape = Ptr(bodies + kBodySize * static_cast<size_t>(ids[k]), kBodyShape);
        const auto* lo = static_cast<uint8_t*>(old_pack);
        if (!(shape >= lo && shape < lo + old_size)) break;
    }
    return k;
}

// --- the player buried by a swap: checked 2 frames after a collision swap of his patch (the new bodies are added in the next step) ---
struct LiftJob {
    int x = 0, z = 0;
    uint64_t frame = 0;
};
std::vector<LiftJob> g_lift;  // game thread (kPostSim) only
std::atomic<long long> g_lifted{0};
std::string g_last_lift;      // g_info_lock

// The surfaces of LOD 9 patch (px, pz) out of the arrays the last swap put there (a finished patch comes without the mesh of a sculpted one).
std::shared_ptr<const sm::ColumnMesh> ShownColumns(int px, int pz) {
    std::shared_ptr<Prepared> p;
    {
        std::lock_guard<std::mutex> l(g_lock);
        if (auto it = g_kept_swap.find({9, px, pz}); it != g_kept_swap.end()) p = it->second.p;
    }
    if (!p) return nullptr;
    const auto sq = world_size::WorldSquare();
    const double ox = lm::PatchMin(px, 9, sq.origin_x), oz = lm::PatchMin(pz, 9, sq.origin_z);
    std::vector<float> pos;
    std::vector<uint32_t> tris;
    const std::string bad = sm::DecodeMesh(9, ox, oz, p->positions.data(), p->npositions, p->vertices.data(), p->nrecords, p->indices.data(), p->index_size,
                                           p->nindices, &pos, nullptr, &tris);
    if (!bad.empty()) return LOG("sculpt3d_live: 9_%d_%d has no readable surfaces for the lift: %s", px, pz, bad.c_str()), nullptr;
    auto cm = std::make_shared<sm::ColumnMesh>();
    cm->Build(pos.data(), p->npositions, nullptr, 0, tris.data(), static_cast<uint32_t>(tris.size() / 3), ox, oz, 512.0);
    return cm;
}

void LiftCheck() {
    if (g_lift.empty()) return;
    const uint64_t f = g_frame.load();
    std::vector<LiftJob> due, wait;
    for (const auto& j : g_lift) (f >= j.frame ? due : wait).push_back(j);
    g_lift.swap(wait);
    if (due.empty() || level_design::IsOn() || !config::Get().sculpt3d_live.lift) return;  // level design: Rico is parked (noclip)
    float p[3];
    if (!coords::PlayerPosition(p)) return;
    const auto sq = world_size::WorldSquare();
    const int px = static_cast<int>(floor((p[0] - sq.origin_x) / 512.0)), pz = static_cast<int>(floor((p[2] - sq.origin_z) / 512.0));
    bool mine = false;
    for (const auto& j : due) mine |= j.x == px && j.z == pz;
    if (!mine) return;
    std::shared_ptr<const sm::ColumnMesh> cm;
    {
        std::lock_guard<std::mutex> l(g_info_lock);
        auto it = g_live_mesh.find({px, pz});
        if (it != g_live_mesh.end()) cm = it->second;
    }
    if (!cm) cm = ShownColumns(px, pz);
    if (!cm) return;
    std::vector<sm::ColumnMesh::Hit> hits;
    cm->Hits(p[0], p[2], &hits);
    const double y = sm::LiftOnMesh(hits, p[1]);
    char b[200];
    snprintf(b, sizeof b, "{\"player\":[%.2f,%.2f,%.2f],\"surfaces\":%d,\"lift\":%s}", p[0], p[1], p[2], static_cast<int>(hits.size()),
             std::isnan(y) ? "null" : std::to_string(y).c_str());
    {
        std::lock_guard<std::mutex> l(g_info_lock);
        g_last_lift = b;
    }
    if (std::isnan(y)) return;
    teleport::RequestTo(p[0], static_cast<float>(y), p[2], 0.0f, jc3mod::Config::Teleport::kInstant);
    ++g_lifted;
    LOG("sculpt3d_live: player buried by the swap of 9_%d_%d at %.1f: lifted to %.1f", px, pz, p[1], y);
}

void CollTick() {
    LiftCheck();
    if (!g_coll_n.load(std::memory_order_acquire)) {
        std::lock_guard<std::mutex> l(g_pack_lock);
        if (g_pack_junk.empty()) return;
    }
    std::deque<CollJob> jobs;
    {
        std::lock_guard<std::mutex> l(g_coll_lock);
        jobs.swap(g_coll);
        g_coll_n = 0;
    }
    uint8_t* sys = Rd<uint8_t*>(reinterpret_cast<uint8_t*>(ExeAddress(kPhysicsSystem)), 0, nullptr);
    uint8_t* world = Ptr(sys, kSysWorld);
    uint8_t* pfx = Ptr(sys, kSysPfx);
    std::deque<CollJob> later;
    for (auto& j : jobs) {
        const double t0 = NowMs();
        auto drop = [&](const std::string& why) {
            ++g_coll_dropped;
            std::lock_guard<std::mutex> l(g_lock);
            ResolveCollision(j.old_data);
            auto it = g_tickets.find(j.t);
            if (it != g_tickets.end()) {
                if (--it->second.pending_collision <= 0 && it->second.st.state == SwapState::kCollision) it->second.st.state = SwapState::kDone;
                it->second.st.why += (it->second.st.why.empty() ? "" : "; ") + ("collision " + Num(j.x) + "," + Num(j.z) + ": " + why);
            }
        };
        if (!sys || !world || !pfx) {
            drop("CPhysicsSystem not found");
            continue;
        }
        if (Rd<int>(world, kWorldStage, -1) != kStageDone) {
            later.push_back(std::move(j));
            continue;
        }
        const int st = Rd<int>(j.phys, sm::ph::kState);
        if ((st != 2 && st != 3) || Ptr(j.phys, sm::ph::kData) != j.new_data || Ptr(j.phys, sm::ph::kHk) != j.expect_hk ||
            Rd<int>(j.phys, sm::ph::kX, -1) != j.x || Rd<int>(j.phys, sm::ph::kZ, -1) != j.z) {
            drop("the physics patch changed (streamed out?) before its collision step");
            continue;
        }
        if (j.pack.empty()) {
            drop("no collision packfile");
            continue;
        }
        // new packfile, loaded in place in the physics type's own allocation (the engine frees it at unload)
        void* buf = Alloc(j.allocator, j.pack.size());
        if (!buf) {
            drop("allocation failed");
            continue;
        }
        memcpy(buf, j.pack.data(), j.pack.size());
        uint8_t* container = static_cast<uint8_t*>(CallLoadInPlace(buf, static_cast<int>(j.pack.size())));
        auto comps = container ? Compounds(container) : std::vector<uint8_t*>();
        if (comps.empty()) {
            Free(j.allocator, buf);
            ++g_faults;
            drop("loadInPlace failed / no SdfCompound in the new packfile");
            continue;
        }
        for (uint8_t* c : comps) Wr<uint8_t*>(Ptr(c, kCmpShared), 0, j.new_data);
        // bodies: create new terrain bodies at the old body's position, destroy the old terrain bodies, keep road bodies
        const int nb = Rd<int>(j.phys, sm::ph::kBodyCount);
        uint32_t old_ids[sm::ph::kMaxBodies] = {};
        SafeRead(j.phys + sm::ph::kBodies, old_ids, 4 * static_cast<size_t>(std::min(std::max(nb, 0), sm::ph::kMaxBodies)));
        const int nterr = OldTerrainBodies(world, old_ids, std::min(nb, sm::ph::kMaxBodies), j.expect_hk, static_cast<uint32_t>(Rd<uint64_t>(j.phys, sm::ph::kHkSize)));
        float pos[4] = {};
        uint8_t* bodies = Ptr(world, kWorldBodies);
        if (nterr > 0) SafeRead(bodies + kBodySize * static_cast<size_t>(old_ids[0]) + kBodyPos, pos, 12);
        alignas(16) uint8_t cinfo[0x80] = {};
        bool ok = CallCinfo(cinfo, pfx);
        memcpy(cinfo + kCinfoPos, pos, 16);
        std::vector<uint32_t> fresh;
        for (size_t i = 0; ok && i < comps.size() && static_cast<int>(fresh.size()) + (nb - nterr) < sm::ph::kMaxBodies; ++i) {
            memcpy(cinfo + kCinfoShape, &comps[i], 8);
            uint32_t id = kInvalidBody;
            if (CallCreateStatic(sys, world, cinfo, pfx, &id)) fresh.push_back(id);
            else ok = false;
        }
        CallStrDtor(cinfo + kCinfoName);
        if (!ok) {
            CallDestroyBodies(world, fresh.data(), static_cast<int>(fresh.size()));
            CallUnloadInPlace(buf, static_cast<int>(j.pack.size()));
            Free(j.allocator, buf);
            ++g_faults;
            drop("createStaticBody failed (old bodies kept)");
            continue;
        }
        if (!CallDestroyBodies(world, old_ids, nterr)) ++g_faults;
        const std::vector<uint32_t> ids = sm::MergeBodies(fresh, old_ids, std::min(nb, sm::ph::kMaxBodies), nterr);
        SafeWrite(j.phys + sm::ph::kBodies, ids.data(), 4 * ids.size());
        Wr<int>(j.phys, sm::ph::kBodyCount, static_cast<int>(ids.size()));
        void* old_pack = Ptr(j.phys, sm::ph::kHk);
        const uint64_t old_size = Rd<uint64_t>(j.phys, sm::ph::kHkSize);
        Wr<void*>(j.phys, sm::ph::kHk, buf);
        Wr<uint64_t>(j.phys, sm::ph::kHkSize, j.pack.size());
        {
            PackJunk pj;
            pj.pack = old_pack, pj.size = static_cast<uint32_t>(old_size), pj.allocator = j.allocator, pj.frame = g_frame.load(), pj.ms = GetTickCount64();
            if (nb > nterr) {  // road bodies still use shapes of the old packfile: it lives as long as they do
                pj.phys = j.phys;
                pj.road_ids.assign(old_ids + nterr, old_ids + std::min(nb, sm::ph::kMaxBodies));
                ++g_kept_roads;
            }
            std::lock_guard<std::mutex> l(g_pack_lock);
            g_pack_junk.push_back(std::move(pj));
        }
        ++g_coll_done;
        g_lift.push_back({j.x, j.z, g_frame.load() + 2});
        g_last_coll_ms = NowMs() - t0;
        std::lock_guard<std::mutex> l(g_lock);
        ResolveCollision(j.old_data);
        auto it = g_tickets.find(j.t);
        if (it != g_tickets.end()) {
            it->second.st.ms_collision += NowMs() - t0;
            if (--it->second.pending_collision <= 0) it->second.st.state = SwapState::kDone;
        }
    }
    if (!later.empty()) {
        std::lock_guard<std::mutex> l(g_coll_lock);
        for (auto& j : later) g_coll.push_front(std::move(j));
        g_coll_n = static_cast<int>(g_coll.size());
    }
    // old packfiles: unload + free after the grace; road keeps once the patch's bodies no longer hold their road ids
    std::lock_guard<std::mutex> l(g_pack_lock);
    const uint64_t f = g_frame.load();
    const ULONGLONG now = GetTickCount64();
    for (auto it = g_pack_junk.begin(); it != g_pack_junk.end();) {
        bool due = sm::RetireDue(f, it->frame, now, it->ms, kRetireFrames, kRetireMs);
        if (due && it->phys) {
            const int st = Rd<int>(it->phys, sm::ph::kState);
            const int nb = Rd<int>(it->phys, sm::ph::kBodyCount);
            uint32_t ids[sm::ph::kMaxBodies] = {};
            SafeRead(it->phys + sm::ph::kBodies, ids, 4 * static_cast<size_t>(std::min(std::max(nb, 0), sm::ph::kMaxBodies)));
            bool held = (st == 2 || st == 3);
            if (held) {
                bool any = false;
                for (uint32_t r : it->road_ids)
                    for (int k = 0; k < std::min(nb, sm::ph::kMaxBodies); ++k) any |= ids[k] == r;
                held = any;
            }
            due = !held;
        }
        if (!due) {
            ++it;
            continue;
        }
        if (it->pack) {
            CallUnloadInPlace(it->pack, static_cast<int>(it->size));
            Free(it->allocator, it->pack);
        }
        ++g_pack_freed;
        it = g_pack_junk.erase(it);
    }
}

// --- patch-system tick -----------------------------------------------------------------------------------------------------------
// A re-apply batch that was refused: KeptTick may try again later.
void UnqueueKept(const Batch& b) {
    if (!b.reapply) return;
    std::lock_guard<std::mutex> l(g_lock);
    for (const auto& p : b.patches) {
        auto it = g_kept_swap.find({p->lod, p->px, p->pz});
        if (it != g_kept_swap.end() && it->second.p == p) it->second.queued = false;
    }
}

std::shared_ptr<Prepared> WithFileMaterials(const PatchObjects& o, const std::shared_ptr<Prepared>& p);  // below
struct OldMat;  // below (CaptureOldMat)
std::map<std::tuple<int, int, int>, std::shared_ptr<const OldMat>> g_old_mat;  // g_info_lock
std::set<std::pair<int, int>> g_veg_dirty;  // patches whose plants follow the next quiet moment (VegWorker), g_info_lock
std::atomic<long long> g_baked{0};          // finished patches swapped in

// The finished patches of a batch the game does not hold (never loaded here, or not ready in time) leave it: they are kept and go in when their
// patch streams in (KeptTick), as a kept swap does.
void KeepUnloaded(uint8_t* ps, Batch& b) {
    for (size_t i = b.patches.size(); i-- > 0;) {
        const auto p = b.patches[i];
        if (p->sha1.empty() || b.reapply) continue;
        const PatchObjects o = live_terrain::FindPatchObjects(ps, p->lod, p->px, p->pz);
        std::string why;
        if (o.data && (b.waited + 1 < kNotReadyFrames || Ready(o, p->lod, &why))) continue;
        std::lock_guard<std::mutex> l(g_lock);
        KeptSwap& k = g_kept_swap[{p->lod, p->px, p->pz}];
        k.p = p, k.data = nullptr, k.queued = false;
        b.patches.erase(b.patches.begin() + static_cast<long long>(i));
    }
}

void ProcessBatch(uint8_t* ps, Batch& b, bool* keep) {
    *keep = false;
    KeepUnloaded(ps, b);
    if (b.patches.empty()) return SetState(b.t, SwapState::kDone, "kept for the stream-in");
    const double t0 = NowMs();
    if (b.reapply) {
        std::lock_guard<std::mutex> l(g_lock);
        for (const auto& p : b.patches) {
            auto it = g_kept_swap.find({p->lod, p->px, p->pz});
            if (it == g_kept_swap.end() || it->second.p != p) return;  // reverted or replaced since: nothing to put back
        }
    }
    std::vector<PatchObjects> objs;
    for (const auto& p : b.patches) {
        PatchObjects o = live_terrain::FindPatchObjects(ps, p->lod, p->px, p->pz);
        std::string why;
        if (!Ready(o, p->lod, &why)) {
            if (++b.waited < kNotReadyFrames) return void(*keep = true);
            ++g_refused;
            UnqueueKept(b);
            SetState(b.t, SwapState::kRefused, "patch " + Num(p->lod) + "_" + Num(p->px) + "_" + Num(p->pz) + ": " + why);
            return;
        }
        objs.push_back(o);
    }
    for (size_t i = 0; i < b.patches.size(); ++i) {  // a mesh made while its patch was not loaded: the file is here now, carry its materials
        if (!b.patches[i]->mat_missing) continue;
        bool ours = false;  // the loaded data is an earlier swap of ours, not the file: nothing of the file's to carry
        {
            std::lock_guard<std::mutex> l(g_lock);
            auto it = g_kept_swap.find({b.patches[i]->lod, b.patches[i]->px, b.patches[i]->pz});
            ours = it != g_kept_swap.end() && it->second.data == objs[i].data;
        }
        if (ours) continue;
        const auto q = WithFileMaterials(objs[i], b.patches[i]);
        if (q == b.patches[i]) continue;
        if (b.reapply) {  // the kept entry points at the old arrays: the new ones replace them (ProcessBatch's check above compares pointers)
            std::lock_guard<std::mutex> l(g_lock);
            auto it = g_kept_swap.find({q->lod, q->px, q->pz});
            if (it != g_kept_swap.end() && it->second.p == b.patches[i]) it->second.p = q;
        }
        b.patches[i] = q;
    }
    std::vector<Built> built(b.patches.size());
    for (size_t i = 0; i < b.patches.size(); ++i) {
        std::string why;
        if (!Build(*b.patches[i], objs[i], ps, &built[i], &why)) {
            for (size_t k = 0; k < i; ++k) DiscardBuilt(&built[k]);
            ++g_refused;
            UnqueueKept(b);
            SetState(b.t, SwapState::kRefused, "patch " + Num(b.patches[i]->px) + "," + Num(b.patches[i]->pz) + ": " + why);
            return;
        }
    }
    int coll = 0;
    std::string notes;
    std::vector<uint32_t> base(b.patches.size(), 0);
    std::vector<char> has_base(b.patches.size(), 0);
    for (size_t i = 0; i < b.patches.size(); ++i) {
        const Prepared& p = *b.patches[i];
        uint32_t pos;
        const bool edited = p.lod == 9 && live_terrain::FilePositions(p.px, p.pz, objs[i].data, &pos);
        has_base[i] = FileDigest(objs[i].data, &base[i], edited ? &pos : nullptr);
    }
    for (size_t i = 0; i < b.patches.size(); ++i) {
        std::string why;
        SwapIn(*b.patches[i], objs[i], ps, &built[i], b.t, &why);
        if (!why.empty()) notes += (notes.empty() ? "" : "; ") + why;
        {
            const Prepared& pp = *b.patches[i];
            std::lock_guard<std::mutex> l(g_lock);
            KeptSwap& k = g_kept_swap[{pp.lod, pp.px, pp.pz}];
            const bool first = !k.data && !k.has_base;  // (new, or a finished patch that waited for its stream-in)
            k.p = b.patches[i], k.data = built[i].data, k.transient = Rd<uint32_t>(built[i].data, sm::pd::kTransient), k.queued = false;
            if (first) k.base = base[i], k.has_base = has_base[i] != 0;  // what replaced on the first swap was the file
        }
        if (!b.patches[i]->sha1.empty()) {  // finished: nothing of the live mesh, its materials or a height edit's kept arrays is meant any more
            const Prepared& pp = *b.patches[i];
            {
                std::lock_guard<std::mutex> l(g_info_lock);
                g_old_mat.erase({pp.lod, pp.px, pp.pz});
                if (pp.lod == 9) g_live_mesh.erase({pp.px, pp.pz}), g_veg_dirty.erase({pp.px, pp.pz});
            }
            if (pp.lod == 9) live_terrain::PatchReplaced(pp.px, pp.pz);
            ++g_baked;
        }
        if (b.reapply) ++g_reapplied;
        if (b.patches[i]->lod == 9 && objs[i].phys) ++coll;
        ++g_swaps;
    }
    const double ms = NowMs() - t0;
    g_last_render_ms = ms;
    std::lock_guard<std::mutex> l(g_lock);
    auto it = g_tickets.find(b.t);
    if (it != g_tickets.end()) {
        it->second.st.ms_render = ms;
        it->second.pending_collision = coll;
        it->second.st.state = coll ? SwapState::kCollision : SwapState::kDone;
        if (!notes.empty()) it->second.st.why = notes;
    }
}

void KeptTick(uint8_t* ps) {
    std::vector<std::shared_ptr<Prepared>> again;
    std::vector<std::tuple<int, int, int>> gone;
    {
        std::lock_guard<std::mutex> l(g_lock);
        for (auto& [key, k] : g_kept_swap) {
            if (k.queued) continue;
            const PatchObjects o = live_terrain::FindPatchObjects(ps, std::get<0>(key), std::get<1>(key), std::get<2>(key));
            if (!o.data) continue;  // not loaded
            if (k.data && o.data == k.data && Rd<uint32_t>(o.data, sm::pd::kTransient) == k.transient) continue;  // ours
            std::string why;
            if (!Ready(o, std::get<0>(key), &why)) continue;  // streaming in: next time
            uint32_t now = 0;
            if (k.has_base && FileDigest(o.data, &now) && now != k.base) {
                gone.push_back(key);  // another file (a settle / build installed the patch): the file wins
                continue;
            }
            k.queued = true;
            again.push_back(k.p);
        }
        for (const auto& key : gone) g_kept_swap.erase(key), ++g_kept_dropped;
    }
    for (const auto& key : gone) {
        LOG("sculpt3d_live: patch %d_%d_%d streamed in with another file: the file wins, the kept swap is dropped", std::get<0>(key),
            std::get<1>(key), std::get<2>(key));
        if (std::get<0>(key) == 9) {
            std::lock_guard<std::mutex> l(g_info_lock);
            g_live_mesh.erase({std::get<1>(key), std::get<2>(key)});
        }
    }
    if (again.empty()) return;
    Batch b;
    b.reapply = true;
    b.patches = std::move(again);
    for (const auto& p : b.patches)
        LOG("sculpt3d_live: patch %d_%d_%d streamed in from its file: the kept swap goes back in", p->lod, p->px, p->pz);
    std::lock_guard<std::mutex> l(g_lock);
    g_queue.push_back(std::move(b));
    g_queue_n = static_cast<int>(g_queue.size());
}

void PatchTick() {
    g_frame.fetch_add(1, std::memory_order_relaxed);
    uint8_t* ps = PatchSystem();
    if (!ps) return;
    const bool work = g_queue_n.load(std::memory_order_acquire) || g_reqs_n.load(std::memory_order_acquire);
    bool kept_due = false;
    if (g_frame.load() % 10 == 0) {
        std::lock_guard<std::mutex> l(g_lock);
        kept_due = !g_kept_swap.empty();
    }
    if (!work && !kept_due && g_gpu_junk.empty() && !DataJunkCount()) return;
    // the engine's own wait (PatchSystemUpdate spins on it right after us): the previous patch job is done
    const ULONGLONG until = GetTickCount64() + 200;
    while (!Rd<int>(ps, kPsJobDone) && GetTickCount64() < until) SwitchToThread();
    if (!Rd<int>(ps, kPsJobDone)) return;
    ProcessRetired(ps);
    if (kept_due) KeptTick(ps);
    if (g_reqs_n.load(std::memory_order_acquire)) {
        std::deque<std::shared_ptr<Req>> reqs;
        {
            std::lock_guard<std::mutex> l(g_lock);
            reqs.swap(g_reqs);
            g_reqs_n = 0;
        }
        for (auto& r : reqs) {
            if (!SehCall(&CallReq, r.get(), ps)) r->out = Error("fault while reading the patch (SEH)");
            std::lock_guard<std::mutex> l(g_lock);
            r->done = true;
        }
        g_cv.notify_all();
    }
    if (!g_queue_n.load(std::memory_order_acquire)) return;
    std::deque<Batch> batches;
    {
        std::lock_guard<std::mutex> l(g_lock);
        batches.swap(g_queue);
        g_queue_n = 0;
    }
    std::deque<Batch> again;
    for (auto& b : batches) {
        bool keep = false;
        {
            std::lock_guard<std::mutex> l(g_lock);
            auto it = g_tickets.find(b.t);
            if (it != g_tickets.end() && it->second.st.state == SwapState::kQueued) it->second.st.state = SwapState::kRender;
        }
        // a later batch for the same patches supersedes this one only after it ran: swaps are applied in order
        ProcessBatch(ps, b, &keep);
        if (keep) again.push_back(std::move(b));
    }
    if (!again.empty()) {
        std::lock_guard<std::mutex> l(g_lock);
        for (auto& b : again) g_queue.push_front(std::move(b));
        g_queue_n = static_cast<int>(g_queue.size());
    }
}

void EnsureTicks() {
    static std::once_flag once;
    std::call_once(once, [] {
        game_jobs::AddTick(game_jobs::kPatchSystem, &PatchTick);
        game_jobs::AddTick(game_jobs::kPostSim, &CollTick);
    });
}

// The loaded patch's own materials, captured once per patch from the file's version (forgotten by `s3d revert`):
// - per control vertex (the MaterialDuplex texel under each vertex record, material A): a mesh without materials gets, per new vertex, the
//   material of the nearest old vertex in X / Z (the vertex's own material: rock rules, plants, LOD 10 children);
// - per MaterialDuplex texel its world X / Z, its height and steepness, and its whole word (txz / tyn / tword): the converter gives each material
//   texel of the new mesh the word of the file texel most like it (jc3_core::matwords, as the bake's vanilla fill). Per vertex alone, every 2 x 2 material texels of a tile took one corner's
//   material A: the live patch showed the ground in squares until the settle (user report 2026-12-07).
// LOD 10+ free their CPU material: dominant only.
struct OldMat {
    uint32_t dominant = 0;
    uint32_t rock = 0;  // the material of its steep ground (SteepMaterial), 0 = none
    std::vector<float> x, y, z;
    std::vector<uint32_t> mat;
    std::map<std::pair<int, int>, std::vector<uint32_t>> grid;  // 32 m cells -> vertices
    std::shared_ptr<std::vector<double>> txz = std::make_shared<std::vector<double>>();      // 2 per texel, world
    std::shared_ptr<std::vector<double>> tyn = std::make_shared<std::vector<double>>();      // 2 per texel: world Y, normal Y
    std::shared_ptr<std::vector<uint32_t>> tword = std::make_shared<std::vector<uint32_t>>();  // its duplex word
};

constexpr float kMatCell = 32.0f;

// The capture itself, from a loaded patch's data object (patch-system thread): false when it has no usable material / mesh.
bool CaptureOldMat(const PatchObjects& o, int lod, int px, int pz, OldMat* om);

std::shared_ptr<const OldMat> OldMaterials(int lod, int px, int pz) {
    {
        std::lock_guard<std::mutex> l(g_info_lock);
        auto it = g_old_mat.find({lod, px, pz});
        if (it != g_old_mat.end()) return it->second;
    }
    auto om = std::make_shared<OldMat>();
    RunOnPatchThread(
        [=](uint8_t* ps) {
            CaptureOldMat(live_terrain::FindPatchObjects(ps, lod, px, pz), lod, px, pz, om.get());
            return std::string("{}");
        },
        2000);
    std::lock_guard<std::mutex> l(g_info_lock);
    if (!om->mat.empty()) g_old_mat[{lod, px, pz}] = om;  // keep only a real capture (a patch that was not loaded is asked again)
    return om;
}

bool CaptureOldMat(const PatchObjects& o, int lod, int px, int pz, OldMat* om) {
    {
            if (!o.data) return false;
            uint8_t* d = o.data;
            uint8_t* duplex = Ptr(d, sm::pd::kMaterial);
            const uint32_t mw = Rd<uint32_t>(d, sm::pd::kMaterial + sm::pd::kBufW), mh = Rd<uint32_t>(d, sm::pd::kMaterial + sm::pd::kBufH);
            const uint32_t n = Rd<uint32_t>(d, sm::pd::kMaterial + sm::pd::kBufTotal) / 4;
            std::vector<uint32_t> dup;
            if (duplex && n && n < (1u << 22) && n == mw * mh) {
                dup.resize(n);
                if (!SafeRead(duplex, dup.data(), 4ull * n)) dup.clear();
            }
            if (dup.empty()) return false;
            om->dominant = sm::DominantMaterial(dup.data(), dup.size());
            const int np = Rd<int>(d, sm::pd::kNumPositions), nr = Rd<int>(d, sm::pd::kNumVertices);
            const uint32_t aw = Rd<uint32_t>(d, sm::pd::kDisplacement + sm::pd::kBufW), ah = Rd<uint32_t>(d, sm::pd::kDisplacement + sm::pd::kBufH);
            if (np <= 0 || nr <= 0 || np > 4000000 || nr > 4000000 || !aw || !ah) return false;
            std::vector<uint8_t> pos(12ull * np), rec(8ull * nr);
            if (!SafeRead(Ptr(d, sm::pd::kPositions), pos.data(), pos.size()) || !SafeRead(Ptr(d, sm::pd::kVertices), rec.data(), rec.size()))
                return false;
            const auto sq = world_size::WorldSquare();
            const double ox = lm::PatchMin(px, lod, sq.origin_x), oz = lm::PatchMin(pz, lod, sq.origin_z);
            const double off[4][3] = {{-128, 1024, 65536}, {-256, 1536, 65535}, {-512, 3072, 65535}, {-1024, 6144, 65535}};
            const double* xz = off[lod - 9];
            om->x.resize(np), om->y.resize(np), om->z.resize(np);
            om->mat.assign(np, om->dominant);
            std::vector<uint8_t> seen(np, 0);
            for (int i = 0; i < np; ++i) {
                uint16_t r[4];
                memcpy(r, &pos[12ull * i], 8);
                om->x[i] = static_cast<float>(r[0] * xz[1] / xz[2] + xz[0] + ox);
                om->z[i] = static_cast<float>(r[2] * xz[1] / xz[2] + xz[0] + oz);
                om->y[i] = static_cast<float>(r[1] * 4352.0 / 65535.0 - 128.0);
            }
            for (int k = 0; k < nr; ++k) {
                uint32_t pi;
                uint16_t uv[2];
                memcpy(&pi, &rec[8ull * k], 4);
                memcpy(uv, &rec[8ull * k + 4], 4);
                if (pi >= static_cast<uint32_t>(np) || seen[pi]) continue;
                const uint32_t s0 = std::min<uint32_t>(static_cast<uint32_t>(uv[0] * static_cast<uint64_t>(aw) >> 16), aw - 1) >> 1;
                const uint32_t t0 = std::min<uint32_t>(static_cast<uint32_t>(uv[1] * static_cast<uint64_t>(ah) >> 16), ah - 1) >> 1;
                if (s0 < mw && t0 < mh) om->mat[pi] = (dup[t0 * mw + s0] >> 4) & 1023, seen[pi] = 1;
            }
            for (int i = 0; i < np; ++i)
                om->grid[{static_cast<int>(floorf(om->x[i] / kMatCell)), static_cast<int>(floorf(om->z[i] / kMatCell))}].push_back(static_cast<uint32_t>(i));
            om->rock = sm::SteepMaterial(om->x, om->y, om->z, om->mat);
            const int ni = Rd<int>(d, sm::pd::kNumIndices);
            const uint32_t isz = Rd<uint8_t>(d, sm::pd::kIndexTypeSize);
            if (ni > 0 && ni < 12000000 && (isz == 2 || isz == 4)) {
                std::vector<uint8_t> idx(static_cast<size_t>(ni) * isz);
                if (SafeRead(Ptr(d, sm::pd::kIndices), idx.data(), idx.size()))
                {
                    std::vector<uint32_t> normal(static_cast<size_t>(aw) * ah);
                    uint8_t* nt = Ptr(d, sm::pd::kNormal);
                    if (!nt || Rd<uint32_t>(d, sm::pd::kNormal + sm::pd::kBufTotal) != 4 * normal.size() || !SafeRead(nt, normal.data(), 4 * normal.size())) normal.clear();
                    sm::TexelWords(idx.data(), isz, ni, rec.data(), nr, om->x, om->y, om->z, aw, ah, normal, dup, mw, mh, om->txz.get(), om->tyn.get(),
                                   om->tword.get());
                }
            }
            return true;
    }
}

// A LOD 10+ patch frees its own CPU material after the upload (dominant only): its live mesh carries the materials of its resident LOD 9
// children instead (each child's capture, `OldMaterials(9, ..)`, merged; the dominant = the most vertices'), so the live LOD 10 shows the ground's
// materials, not one over 1 km. A child that is not loaded adds nothing; none loaded = the patch's own capture.
std::shared_ptr<const OldMat> ChildMaterials(int lod, int px, int pz) {
    auto om = std::make_shared<OldMat>();
    std::map<uint32_t, size_t> votes;
    const int n = 1 << (lod - 9);
    for (int dz = 0; dz < n; ++dz)
        for (int dx = 0; dx < n; ++dx) {
            const auto c = OldMaterials(9, n * px + dx, n * pz + dz);
            if (c->mat.empty()) continue;
            const uint32_t base = static_cast<uint32_t>(om->x.size());
            om->x.insert(om->x.end(), c->x.begin(), c->x.end());
            om->y.insert(om->y.end(), c->y.begin(), c->y.end());
            om->z.insert(om->z.end(), c->z.begin(), c->z.end());
            om->mat.insert(om->mat.end(), c->mat.begin(), c->mat.end());
            om->txz->insert(om->txz->end(), c->txz->begin(), c->txz->end());
            om->tyn->insert(om->tyn->end(), c->tyn->begin(), c->tyn->end());
            om->tword->insert(om->tword->end(), c->tword->begin(), c->tword->end());
            for (const auto& [cell, vs] : c->grid)
                for (uint32_t i : vs) om->grid[cell].push_back(base + i);
            if (!om->rock) om->rock = c->rock;  // a material index (uint32_t, the child's SteepMaterial), copied by value: nothing points into the child
            votes[c->dominant] += c->mat.size();
        }
    if (om->mat.empty()) return OldMaterials(lod, px, pz);
    om->dominant = std::max_element(votes.begin(), votes.end(), [](const auto& a, const auto& b) { return a.second < b.second; })->first;
    return om;
}

// Per new vertex: the nearest old vertex's material (X / Z), rings of 32 m cells out to 128 m; else the dominant one.
std::vector<uint32_t> CarryMaterials(const OldMat& om, const float* pos, uint32_t nv) {
    std::vector<uint32_t> out(nv, om.dominant);
    if (om.mat.empty()) return out;
    for (uint32_t v = 0; v < nv; ++v) {
        const float x = pos[3ull * v], z = pos[3ull * v + 2];
        const int cx = static_cast<int>(floorf(x / kMatCell)), cz = static_cast<int>(floorf(z / kMatCell));
        float best = 1e30f;
        for (int ring = 0; ring <= 4 && best > 1e29f; ++ring)
            for (int dz = -ring; dz <= ring; ++dz)
                for (int dx = -ring; dx <= ring; ++dx) {
                    if (std::max(std::abs(dx), std::abs(dz)) != ring) continue;
                    auto it = om.grid.find({cx + dx, cz + dz});
                    if (it == om.grid.end()) continue;
                    for (uint32_t i : it->second) {
                        const float d = (om.x[i] - x) * (om.x[i] - x) + (om.z[i] - z) * (om.z[i] - z);
                        if (d < best) best = d, out[v] = om.mat[i];
                    }
                }
    }
    return out;
}

// --- plants follow (wave 2) ------------------------------------------------------------------------------------------------------
// The baked plants of a swapped LOD 9 patch (InstanceDataPatch layers of every stream LOD whose tile meets it) get their Y on the new
// ground, or are removed (no floor near, ground moved > veg_move, rock overhead), through live_veg's VEG1 set (the RL-10 write path:
// records relative to the file, readers flagged for rebuild). It runs ~0.4 s after the last swap of a patch (one rebuild per stroke pause,
// not per tick), on its own thread; reads and writes are patch-system jobs. A set replaces the block's whole kept set, so a set another
// feature kept on a block (roads' removals) is remembered and merged in. `s3d revert` gives a patch's plants back.
constexpr long long kVegStroke = -3003;  // marks the sets this feature made (live_veg's `stroke`)
std::atomic<long long> g_veg_dirty_ms{0};
struct Foreign {
    std::vector<uint32_t> remove;
    std::vector<live_veg_math::YEdit> y;
    std::vector<live_veg_math::Added> add;
    bool has_bounds = false;
    std::array<float, 6> bounds{};
};
std::map<std::tuple<int, int, int, int, uint32_t>, Foreign> g_veg_foreign;  // block layer -> the set another feature kept there
std::condition_variable g_veg_cv;
std::atomic<long long> g_veg_runs{0}, g_veg_moved{0}, g_veg_removed{0}, g_veg_blocks{0};
std::atomic<double> g_veg_last_ms{0};
std::string g_veg_last;  // g_info_lock

// `s3d bake`: the plants of finished patches, set once their swap is over (VegWorker: one writer of plants, so an estimate for the live mesh
// that is still being made never lands on top): the sets against the files' records, and the rects whose ground plants change.
struct BakedPlants {
    live_veg_math::VegPayload pay;
    std::vector<std::array<double, 4>> grass;
};
std::deque<BakedPlants> g_veg_baked;  // g_info_lock

// Grass / small plants come from the ground's materials, sampled when a vegetation patch is generated: rebuild the vegetation patches meeting the
// boxes (world_reload's `vegx 4` rect form: the engine's own reload walk, kept to the rects). "" = done, else the refusal.
std::string RebuildGrass(const std::vector<std::array<double, 4>>& boxes) {
    for (const std::string& vx : vegx_scope_math::Commands(boxes)) {
        const std::string r = world_reload::Exec(vx);
        if (r.find("\"ok\":true") == std::string::npos) return r.substr(0, 300);
    }
    return "";
}

void MarkVegDirty(int px, int pz) {
    {
        std::lock_guard<std::mutex> l(g_info_lock);
        g_veg_dirty.insert({px, pz});
    }
    g_veg_dirty_ms = static_cast<long long>(NowMs());
    g_veg_cv.notify_all();
}

std::string VegFollow(const std::set<std::pair<int, int>>& patches) {
    const double t0 = NowMs();
    const auto sq = world_size::WorldSquare();
    std::vector<std::array<double, 4>> boxes;
    for (const auto& p : patches) {
        const double x0 = lm::PatchMin(p.first, 9, sq.origin_x), z0 = lm::PatchMin(p.second, 9, sq.origin_z);
        boxes.push_back({x0, z0, x0 + 512.0, z0 + 512.0});
    }
    std::vector<live_veg::FileLayer> layers;
    const std::string e = live_veg::FileLayersIn(boxes, &layers);
    if (!e.empty()) return Error("plants: " + e);
    std::map<std::pair<int, int>, std::shared_ptr<const sm::ColumnMesh>> live;
    {
        std::lock_guard<std::mutex> l(g_info_lock);
        live = g_live_mesh;
    }
    const float move = config::Get().sculpt3d_live.veg_move;
    live_veg_math::VegPayload pay;
    pay.stroke = kVegStroke;
    long long moved = 0, removed = 0;
    std::vector<sm::ColumnMesh::Hit> hits;
    for (const auto& L : layers) {
        const auto key = std::make_tuple(L.stream_lod, L.tile_lod, L.tx, L.tz, L.layer);
        Foreign base;
        {
            std::lock_guard<std::mutex> l(g_info_lock);
            if (L.kept && L.kept_stroke != kVegStroke) g_veg_foreign[key] = {L.kept_remove, L.kept_y, L.kept_add, L.kept_has_bounds, L.kept_bounds};
            else if (!L.kept) g_veg_foreign.erase(key);
            auto it = g_veg_foreign.find(key);
            if (it != g_veg_foreign.end()) base = it->second;
        }
        std::set<uint32_t> rem(base.remove.begin(), base.remove.end());
        std::map<uint32_t, uint32_t> ys;
        for (const auto& y : base.y) ys[y.index] = y.y24;
        auto verdict = [&](const uint8_t* rec) {  // (kPlantKeep where no live mesh lies)
            double x, y, z;
            live_veg_math::WorldOf(live_veg_math::Decode(rec), L.tx, L.tz, L.tile_lod, sq.origin_x, sq.origin_z, &x, &y, &z);
            const int px = static_cast<int>(floor((x - sq.origin_x) / 512.0)), pz = static_cast<int>(floor((z - sq.origin_z) / 512.0));
            auto m = live.find({px, pz});
            if (m == live.end()) return sm::kPlantKeep;
            m->second->Hits(x, z, &hits);
            const int v = sm::PlantVerdict(hits, y, move);
            if (v == sm::kPlantRemove) ++removed;
            else if (v >= 0) ++moved;
            return v;
        };
        for (uint32_t i = 0; i < L.count && (i + 1) * live_veg_math::kInstanceSize <= L.records.size(); ++i) {
            const int v = verdict(&L.records[i * live_veg_math::kInstanceSize]);
            if (v == sm::kPlantRemove) rem.insert(i);
            else if (v >= 0) ys[i] = static_cast<uint32_t>(v);
        }
        live_veg_math::BlockEdit b;
        b.stream_lod = L.stream_lod, b.tl = L.tile_lod, b.tx = L.tx, b.tz = L.tz, b.layer = L.layer, b.count = L.count, b.base = L.base;
        b.remove.assign(rem.begin(), rem.end());
        for (const auto& [i, y24] : ys) b.y.push_back({i, y24});
        for (live_veg_math::Added a : base.add) {  // the finished patch's new plants: the same rule; behind the others (only the build knows their places)
            const int v = verdict(a.rec.data());
            if (v == sm::kPlantRemove) continue;
            if (v >= 0) a.rec[4] = v & 0xff, a.rec[5] = v >> 8 & 0xff, a.rec[6] = v >> 16 & 0xff;
            a.at = b.count - static_cast<uint32_t>(b.remove.size()) + static_cast<uint32_t>(b.add.size());
            b.add.push_back(a);
        }
        b.has_bounds = base.has_bounds, b.bounds = base.bounds;
        // unchanged against what the block holds now: no write (no rebuild of its plants)
        bool same = L.kept ? b.remove == L.kept_remove && b.y.size() == L.kept_y.size() && live_veg_math::ChangedAdded(b.add, L.kept_add).empty() : b.Empty();
        for (size_t k = 0; same && k < b.y.size(); ++k) same = b.y[k].index == L.kept_y[k].index && b.y[k].y24 == L.kept_y[k].y24;
        if (!same) pay.blocks.push_back(std::move(b));
    }
    std::string r = "{\"ok\":true,\"blocks\":0}";
    if (!pay.blocks.empty()) r = live_veg::SetPayload(pay);
    const std::string vr = RebuildGrass(boxes);
    g_veg_runs++, g_veg_moved = moved, g_veg_removed = removed, g_veg_blocks = static_cast<long long>(pay.blocks.size());
    g_veg_last_ms = NowMs() - t0;
    std::string out = "{\"ok\":true,\"patches\":" + Num(static_cast<long long>(patches.size())) + ",\"layers\":" +
                      Num(static_cast<long long>(layers.size())) + ",\"moved\":" + Num(moved) + ",\"removed\":" + Num(removed) + ",\"blocks\":" +
                      Num(static_cast<long long>(pay.blocks.size())) + ",\"ms\":" + Ms(NowMs() - t0) + ",\"vegx\":" + (vr.empty() ? std::string("true") : Q(vr)) + ",\"set\":" + r + "}";
    {
        std::lock_guard<std::mutex> l(g_info_lock);
        g_veg_last = out;
    }
    return out;
}

// The plants of the finished patches, all slices since the last run: the newest set of a block layer wins.
void SetBakedPlants(std::deque<BakedPlants> todo) {
    BakedPlants all;
    std::map<std::tuple<int, int, int, int, uint32_t>, live_veg_math::BlockEdit> sets;
    for (auto& t : todo) {
        for (auto& e : t.pay.blocks) sets[{e.stream_lod, e.tl, e.tx, e.tz, e.layer}] = std::move(e);
        all.grass.insert(all.grass.end(), t.grass.begin(), t.grass.end());
        all.pay.stroke = t.pay.stroke;
    }
    for (auto& [k, e] : sets) all.pay.blocks.push_back(std::move(e));
    std::string r;
    if (!all.pay.blocks.empty() && (r = live_veg::SetPayload(all.pay)).find("\"refused\"") != std::string::npos)
        LOG("sculpt3d_live: plants of finished patches: %s", r.substr(0, 400).c_str());
    if (!all.grass.empty() && !(r = RebuildGrass(all.grass)).empty()) LOG("sculpt3d_live: grass of finished patches: %s", r.c_str());
}

void VegWorker() {
    for (;;) {
        std::set<std::pair<int, int>> todo;
        std::deque<BakedPlants> baked;
        {
            std::unique_lock<std::mutex> l(g_info_lock);
            g_veg_cv.wait_for(l, std::chrono::milliseconds(150));
            const bool swapping = g_queue_n.load() || g_coll_n.load();
            const bool quiet = NowMs() - static_cast<double>(g_veg_dirty_ms.load()) >= 400.0 && !swapping;
            if (!swapping) baked.swap(g_veg_baked);
            if (quiet) todo.swap(g_veg_dirty);
        }
        if (!baked.empty()) SetBakedPlants(std::move(baked));
        if (todo.empty()) continue;
        if (!config::Get().sculpt3d_live.veg) continue;
        const std::string r = VegFollow(todo);
        if (r.find("\"ok\":true") == std::string::npos) LOG("sculpt3d_live: plants: %s", r.c_str());
    }
}

// One worker for the process lifetime: the mod DLL is never unloaded while the game runs (no FreeLibrary path), and it holds no resource
// that needs an orderly end (it waits on g_veg_cv, then runs VegFollow), so it is detached and ends with the process.
void EnsureVegWorker() {
    static std::once_flag once;
    std::call_once(once, [] { std::thread(VegWorker).detach(); });
}

// Per vertex: under a ceiling of this mesh (kRoofed), or with a normal y < 0.7 (kSteep, the builder's rock class; vertex normal from the mesh's own
// normals, else the area-weighted faces) -> the rock material. The converter takes it only where the build's rock rule says nothing (MemoGround op 3).
void RockMaterials(const PatchMesh& m, uint32_t rock, std::vector<uint32_t>* mat, std::vector<uint8_t>* bare) {
    bare->assign(m.nverts, 0);
    const auto sq = world_size::WorldSquare();
    sm::ColumnMesh cm;
    cm.Build(m.pos, m.nverts, m.quads, m.nquads, m.tris, m.ntris, lm::PatchMin(m.px, 9, sq.origin_x), lm::PatchMin(m.pz, 9, sq.origin_z), 512.0);
    std::vector<float> ny(m.nverts, 1.0f);
    if (m.nrm) {
        for (uint32_t v = 0; v < m.nverts; ++v) ny[v] = m.nrm[3ull * v + 1];
    } else {
        std::vector<double> acc(3ull * m.nverts, 0.0);
        for (size_t k = 0; 3 * k + 2 < cm.tris.size(); ++k) {
            const float* a = &m.pos[3ull * cm.tris[3 * k]];
            const float* b = &m.pos[3ull * cm.tris[3 * k + 1]];
            const float* c = &m.pos[3ull * cm.tris[3 * k + 2]];
            const double e1[3] = {b[0] - a[0], b[1] - a[1], b[2] - a[2]}, e2[3] = {c[0] - a[0], c[1] - a[1], c[2] - a[2]};
            const double n[3] = {e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0]};
            for (int j = 0; j < 3; ++j)
                for (int ax = 0; ax < 3; ++ax) acc[3ull * cm.tris[3 * k + j] + ax] += n[ax];
        }
        for (uint32_t v = 0; v < m.nverts; ++v) {
            const double l = std::sqrt(acc[3ull * v] * acc[3ull * v] + acc[3ull * v + 1] * acc[3ull * v + 1] + acc[3ull * v + 2] * acc[3ull * v + 2]);
            ny[v] = l > 0 ? static_cast<float>(acc[3ull * v + 1] / l) : 1.0f;
        }
    }
    std::vector<sm::ColumnMesh::Hit> hits;
    for (uint32_t v = 0; v < m.nverts; ++v) {
        cm.Hits(m.pos[3ull * v], m.pos[3ull * v + 2], &hits);
        const uint8_t r = sm::UnderRock(hits, m.pos[3ull * v + 1]) ? sm::kRoofed : ny[v] < 0.7f ? sm::kSteep : 0;  // (terrain_gen.py: ny < 0.7)
        if (r) (*mat)[v] = rock, (*bare)[v] = r;
    }
}

// A LOD 9 mesh submitted while its patch was not loaded (mat_missing: OldMaterials found nothing, so Convert gave every vertex one default
// material) gets the materials of its FILE now that the file is loaded (`o`, the patch-system thread, ProcessBatch), the same way Submit
// carries them (nearest old vertex, then rock), and is converted again (the texel solve is the memo's: the volume is not touched).
// 2026-11-21: after Play, the editor's `s3d load` swapped isla_nicla's sculpted patches before they had streamed in, and the three
// patches showed one sand material over 512 m each. The capture is cached as Submit's would be. Returns p itself when nothing can be done.
std::shared_ptr<Prepared> WithFileMaterials(const PatchObjects& o, const std::shared_ptr<Prepared>& p) {
    if (!p->mat_missing || p->lod != 9 || !p->src) return p;
    auto om = std::make_shared<OldMat>();
    if (!CaptureOldMat(o, p->lod, p->px, p->pz, om.get()) || om->mat.empty()) return p;
    {
        std::lock_guard<std::mutex> l(g_info_lock);
        g_old_mat[{p->lod, p->px, p->pz}] = om;
    }
    auto own = std::make_shared<OwnedPatchMesh>(*p->src);
    own->mat = CarryMaterials(*om, own->pos.data(), static_cast<uint32_t>(own->pos.size() / 3));
    const int rc = config::Get().sculpt3d_live.rock_mat;
    const uint32_t rock = rc > 0 ? static_cast<uint32_t>(rc) : rc == 0 ? om->rock : 0;
    own->old_xz = om->txz, own->old_yn = om->tyn, own->old_word = om->tword;
    own->bare.clear();
    if (rock) RockMaterials(View(*own), rock, &own->mat, &own->bare);
    auto q = std::make_shared<Prepared>();
    q->src = own;
    std::string why;
    const double t0 = NowMs();
    if (!Convert(View(*own), om->dominant, p->sides, q.get(), &why)) {
        LOG("sculpt3d_live: patch 9_%d_%d: its file's materials could not be carried (%s); it keeps one material", p->px, p->pz, why.c_str());
        return p;
    }
    LOG("sculpt3d_live: patch 9_%d_%d was not loaded when it was sculpted: its file's materials carried at the swap (%.0f ms)", p->px, p->pz,
        NowMs() - t0);
    return q;
}

SwapTicket Enqueue(Batch b);

SwapTicket SubmitImpl(const std::vector<PatchMesh>& meshes, std::string* err) {
    if (!config::Get().sculpt3d_live.enabled) return *err = "[sculpt3d_live] enabled=0 in jc3mod.ini", 0;
    if (meshes.empty() || meshes.size() > 64) return *err = "1..64 patches per batch", 0;
    EnsureTicks();
    const double t0 = NowMs();
    Batch b;
    // what shows a swapped mesh (kept swaps + queued batches) and this batch: a side toward anything else meets a file patch (skirt)
    const bool skirt_on = config::Get().sculpt3d_live.skirt;
    std::set<std::tuple<int, int, int>> live, in_batch;
    std::map<std::tuple<int, int, int>, std::shared_ptr<Prepared>> kept;
    for (const auto& m : meshes) in_batch.insert({m.lod, m.px, m.pz});
    {
        std::lock_guard<std::mutex> l(g_lock);
        for (const auto& [k, v] : g_kept_swap)
            if (v.p->sha1.empty()) live.insert(k), kept[k] = v.p;
        for (const auto& q : g_queue)
            for (const auto& p : q.patches)
                if (p->sha1.empty()) live.insert({p->lod, p->px, p->pz});
    }
    live.insert(in_batch.begin(), in_batch.end());
    // one patch of the batch ready for the engine, or null with the reason
    const auto prepare = [&live, skirt_on](const PatchMesh& m, std::string* err) -> std::shared_ptr<Prepared> {
        if (m.lod != 9 && m.lod != 10) return *err = "LOD 9 or 10 only", nullptr;
        if (m.nkeep) return *err = "keep_quads is not supported yet (send the whole patch mesh)", nullptr;
        PatchMesh mm = m;
        std::vector<uint32_t> carried;
        std::vector<uint8_t> bare;
        std::shared_ptr<const std::vector<double>> old_xz, old_yn;
        std::shared_ptr<const std::vector<uint32_t>> old_word;
        uint32_t dm = 0;
        if (!m.mat) {
            const auto om = m.lod >= 10 ? ChildMaterials(m.lod, m.px, m.pz) : OldMaterials(m.lod, m.px, m.pz);
            dm = om->dominant;
            if (!om->mat.empty() && m.pos) carried = CarryMaterials(*om, m.pos, m.nverts), mm.mat = carried.data();
            // sculpted rock (under a ceiling, steep) takes the rock material: no grass grows in a bore or on a cut wall
            const int rc = config::Get().sculpt3d_live.rock_mat;
            const uint32_t rock = rc > 0 ? static_cast<uint32_t>(rc) : rc == 0 ? om->rock : 0;
            if (rock && !carried.empty() && m.lod == 9) RockMaterials(m, rock, &carried, &bare);
            if (!carried.empty() && !om->tword->empty()) {  // texel by texel from the file (no squares)
                old_xz = om->txz, old_yn = om->tyn, old_word = om->tword;
                mm.old_xz = old_xz->data(), mm.old_yn = old_yn->data(), mm.old_word = old_word->data(), mm.n_old = old_word->size();
                mm.bare = bare.size() == m.nverts ? bare.data() : nullptr;
            }
        }
        auto own = std::make_shared<OwnedPatchMesh>();
        own->lod = mm.lod, own->px = mm.px, own->pz = mm.pz;
        own->pos.assign(mm.pos, mm.pos + 3ull * mm.nverts);
        if (mm.nrm) own->nrm.assign(mm.nrm, mm.nrm + 3ull * mm.nverts);
        if (mm.mat) own->mat.assign(mm.mat, mm.mat + mm.nverts);
        if (mm.quads) own->quads.assign(mm.quads, mm.quads + 4ull * mm.nquads);
        if (mm.tris) own->tris.assign(mm.tris, mm.tris + 3ull * mm.ntris);
        if (mm.quad_tiles) own->quad_tiles.assign(mm.quad_tiles, mm.quad_tiles + mm.nquads);
        if (mm.quad_solid) own->quad_solid.assign(mm.quad_solid, mm.quad_solid + mm.nquads);
        own->old_xz = old_xz, own->old_yn = old_yn, own->old_word = old_word;
        if (mm.bare) own->bare.assign(mm.bare, mm.bare + mm.nverts);
        if (mm.solve || mm.ground) {
            own->solve = std::make_shared<SolveMemo>();
            own->solve->fn = mm.solve, own->solve->gfn = mm.ground, own->solve->user = mm.solve_user;
            own->solve->has_fn = mm.solve != nullptr, own->solve->has_gfn = mm.ground != nullptr;
        }
        uint32_t sides = 0;
        if (m.lod == 9 && skirt_on)
            for (const auto& [dx, dz] : {std::pair{-1, 0}, std::pair{1, 0}, std::pair{0, -1}, std::pair{0, 1}})
                if (!live.count({9, m.px + dx, m.pz + dz})) sides |= SideBit(m.px, m.pz, m.px + dx, m.pz + dz);
        auto p = std::make_shared<Prepared>();
        p->src = own;
        const bool converted = Convert(View(*own), dm, sides, p.get(), err);
        if (own->solve) {  // the volume is the caller's: never called again from here (re-conversions reuse the memo)
            std::lock_guard<std::mutex> ml(own->solve->m);
            own->solve->fn = nullptr, own->solve->gfn = nullptr, own->solve->user = nullptr;
        }
        if (!converted) {
            ++g_refused;
            *err = "patch " + Num(m.lod) + "_" + Num(m.px) + "_" + Num(m.pz) + ": " + *err;
            return nullptr;
        }
        p->mat_missing = m.lod == 9 && !m.mat && carried.empty();
        return p;
    };
    std::vector<std::string> refused(meshes.size());
    b.patches.resize(meshes.size());
    const bool ran = ParallelFor(meshes.size(), [&](size_t i) { b.patches[i] = prepare(meshes[i], &refused[i]); });
    for (size_t i = 0; i < meshes.size(); ++i)
        if (!b.patches[i]) return *err = !ran && refused[i].empty() ? "exception in the converter (caught)" : refused[i], 0;
    // a swapped neighbour that has a skirt toward a patch of this batch: converted again without it, in the same batch (both rims are the
    // kernel's then: identical, no gap). Only when its sides change, so once per neighbour.
    for (const auto& [key, kp] : kept)
        if (!in_batch.count(key) && std::get<0>(key) == 9) {
            uint32_t drop = 0;
            for (const auto& m : meshes)
                if (m.lod == 9) drop |= SideBit(std::get<1>(key), std::get<2>(key), m.px, m.pz);
            if (!(kp->sides & drop) || !kp->src) continue;
            auto p = std::make_shared<Prepared>();
            p->src = kp->src;
            p->mat_missing = kp->mat_missing;
            std::string why;
            if (Convert(View(*kp->src), kp->default_mat, kp->sides & ~drop, p.get(), &why)) b.patches.push_back(std::move(p));
            else LOG("sculpt3d_live: neighbour %d_%d_%d not converted again: %s", std::get<0>(key), std::get<1>(key), std::get<2>(key), why.c_str());
        }
    {
        if (config::Get().sculpt3d_live.veg) EnsureVegWorker();
        const auto sq = world_size::WorldSquare();
        for (const auto& m : meshes) {
            if (m.lod != 9) continue;
            auto cm = std::make_shared<sm::ColumnMesh>();
            cm->Build(m.pos, m.nverts, m.quads, m.nquads, m.tris, m.ntris, lm::PatchMin(m.px, 9, sq.origin_x), lm::PatchMin(m.pz, 9, sq.origin_z), 512.0);
            {
                std::lock_guard<std::mutex> l(g_info_lock);
                g_live_mesh[{m.px, m.pz}] = cm;
            }
            MarkVegDirty(m.px, m.pz);
        }
    }
    b.ms_convert = NowMs() - t0;
    g_last_convert_ms = b.ms_convert;
    return Enqueue(std::move(b));
}

// Hands a batch to the patch-system tick; its ticket.
SwapTicket Enqueue(Batch b) {
    for (const auto& p : b.patches)
        if (p->sha1.empty()) live_terrain::StampEdit(p->lod, p->px, p->pz);
    b.t = g_next_ticket.fetch_add(1);
    Ticket tk;
    tk.st.state = SwapState::kQueued;
    tk.st.ms_convert = b.ms_convert;
    for (const auto& p : b.patches) tk.st.quads += p->nquads, tk.st.triangles += p->ntris, tk.st.vertices += p->npositions;
    std::lock_guard<std::mutex> l(g_lock);
    g_tickets[b.t] = tk;
    const SwapTicket t = b.t;
    g_queue.push_back(std::move(b));
    g_queue_n = static_cast<int>(g_queue.size());
    return t;
}

// After `s3d revert` of (px, pz): its swapped neighbours meet a file patch there again: converted again with the skirt on that side.
void SkirtNeighbours(int px, int pz) {
    std::vector<std::shared_ptr<Prepared>> again;
    {
        std::lock_guard<std::mutex> l(g_lock);
        for (const auto& [key, k] : g_kept_swap) {
            if (std::get<0>(key) != 9 || !k.p || !k.p->src) continue;
            const uint32_t bit = SideBit(std::get<1>(key), std::get<2>(key), px, pz);
            if (bit && !(k.p->sides & bit)) again.push_back(k.p);
        }
    }
    if (again.empty()) return;
    Batch b;
    for (const auto& kp : again) {
        auto p = std::make_shared<Prepared>();
        p->src = kp->src;
        p->mat_missing = kp->mat_missing;
        std::string why;
        if (Convert(View(*kp->src), kp->default_mat, kp->sides | SideBit(kp->px, kp->pz, px, pz), p.get(), &why)) b.patches.push_back(std::move(p));
    }
    if (b.patches.empty()) return;
    b.t = g_next_ticket.fetch_add(1);
    std::lock_guard<std::mutex> l(g_lock);
    g_queue.push_back(std::move(b));
    g_queue_n = static_cast<int>(g_queue.size());
}

bool ReadFile(const std::string& path, std::vector<uint8_t>* out, std::string* err) { return live_terrain::ReadPayloadFile(path, out, err); }

template <typename T>
std::vector<T> Typed(const bm::Span& s) {
    std::vector<T> v(s.size / sizeof(T));
    if (!v.empty()) memcpy(v.data(), s.p, v.size() * sizeof(T));
    return v;
}

std::shared_ptr<Prepared> PrepareBaked(const bm::BakedPatch& b) {
    auto q = std::make_shared<Prepared>();
    Prepared& p = *q;
    p.lod = b.lod, p.px = b.x, p.pz = b.z, p.sha1 = b.sha1;
    p.index_size = static_cast<uint8_t>(b.index_size);
    p.ntris = static_cast<uint32_t>(b.group_tri_indices.size), p.nindices = 3 * p.ntris;
    p.nrecords = static_cast<uint32_t>(b.vertices.size / 8), p.npositions = static_cast<uint32_t>(b.positions.size / 12);
    p.nquads = b.nquads, p.nbuckets = b.nbuckets;
    p.indices = Typed<uint8_t>(b.indices), p.vertices = Typed<uint8_t>(b.vertices), p.positions = Typed<uint8_t>(b.positions);
    p.quad_infos = Typed<uint8_t>(b.quad_infos), p.gti = Typed<uint8_t>(b.group_tri_indices), p.buckets = Typed<uint8_t>(b.cull_buckets);
    p.tmap = Typed<uint8_t>(b.triangle_map), p.ssdf = Typed<uint8_t>(b.ssdf), p.collision = Typed<uint8_t>(b.collision);
    p.tri_idx = Typed<uint32_t>(b.triangle_indices), p.normal = Typed<uint32_t>(b.normal), p.material = Typed<uint32_t>(b.material);
    p.color = Typed<uint32_t>(b.color), p.prims = Typed<float>(b.primitives), p.indirection = Typed<float>(b.indirection);
    p.quad_buffer = Typed<uint16_t>(b.quad_buffer), p.disp = Typed<uint16_t>(b.displacement), p.baked = Typed<uint16_t>(b.baked_displacement);
    memcpy(p.bbox, b.bbox, sizeof p.bbox);
    p.aw = b.aw, p.ah = b.ah, p.mw = b.mw, p.mh = b.mh, p.iw = b.iw, p.ih = b.ih;
    p.colour_only = !b.material.size;
    return q;
}

std::string StatusJson(SwapTicket t, const SwapStatus& s);

// Waits for the render step (and the collision step) of a ticket up to 3 s, so the caller sees the result.
std::string WaitFor(SwapTicket t) {
    const ULONGLONG until = GetTickCount64() + 3000;
    SwapStatus s;
    do {
        s = Status(t);
        if (s.state == SwapState::kDone || s.state == SwapState::kRefused) break;
        Sleep(5);
    } while (GetTickCount64() < until);
    return StatusJson(t, s);
}

// `s3d bake [seq=N] FILE [veg=FILE]`: finished patches (LTB1) in place of whatever the game shows there, all in one frame; veg (VEG1): their plants.
// SEQ: the edit number (`s3d bake list`) they were made at: a patch edited since is left out ("skipped") with its plants, never set back.
std::string Bake(const std::string& path, const std::string& veg, uint64_t seq) {
    if (!config::GateOn(config::Gate::kLiveTerrainApply)) return Error(config::GateOff(config::Gate::kLiveTerrainApply));
    EnsureTicks();
    std::vector<uint8_t> bytes, vbytes;
    std::string err;
    std::vector<bm::BakedPatch> in;
    BakedPlants plants;
    if (!ReadFile(path, &bytes, &err) || !bm::ParseBake(bytes, &in, &err)) return Error(err);
    if (!veg.empty() && (!ReadFile(veg, &vbytes, &err) || !live_veg_math::ParseVeg(vbytes, &plants.pay, &err))) return Error(err);
    Batch b;
    std::vector<std::pair<int, int>> beside;
    std::string skipped;
    for (const auto& q : in) {
        if (live_terrain::EditedSince(q.lod, q.x, q.z, seq)) {
            skipped += (skipped.empty() ? "[" : ",[") + Num(q.lod) + "," + Num(q.x) + "," + Num(q.z) + "]";
            std::erase_if(plants.pay.blocks, [&](const auto& e) {  // the blocks of that patch's file
                const int up = e.stream_lod - e.tl;
                return e.stream_lod == q.lod && (e.tx >> up) == q.x && (e.tz >> up) == q.z;
            });
            continue;
        }
        b.patches.push_back(PrepareBaked(q));
        plants.grass.insert(plants.grass.end(), q.grass.begin(), q.grass.end());
        if (q.lod == 9) beside.push_back({q.x, q.z});
    }
    auto reply = [&](std::string r) { return r.insert(r.size() - 1, ",\"skipped\":[" + skipped + "]"); };
    if (b.patches.empty()) return reply("{\"ok\":true,\"state\":\"done\"}");
    const SwapTicket t = Enqueue(std::move(b));
    if (config::Get().sculpt3d_live.veg && (!plants.pay.blocks.empty() || !plants.grass.empty())) {
        EnsureVegWorker();
        std::lock_guard<std::mutex> l(g_info_lock);
        g_veg_baked.push_back(std::move(plants));
    }
    const std::string r = WaitFor(t);
    if (config::Get().sculpt3d_live.skirt)  // a live mesh beside a finished patch meets a file's rim again
        for (const auto& [x, z] : beside) SkirtNeighbours(x, z);
    return reply(r);
}

// `s3d bake list`: what the game shows (or keeps for the stream-in): the finished patches with their files' sha1, and the live meshes; seq: the
// number of the last edit; horizon: the terrain shadow maps it holds now (for `world horizon DIR`).
std::string BakeList() {
    std::string baked, live;
    const uint64_t seq = live_terrain::EditSeq();
    int slice[2];
    world_reload::HorizonSlices(slice);
    std::string horizon;
    for (int k : slice)
        if (k >= 0) horizon += (horizon.empty() ? "" : ",") + Num(k);
    std::lock_guard<std::mutex> l(g_lock);
    for (const auto& [k, v] : g_kept_swap) {
        const std::string at = "[" + Num(std::get<0>(k)) + "," + Num(std::get<1>(k)) + "," + Num(std::get<2>(k));
        if (v.p->sha1.empty()) live += (live.empty() ? "" : ",") + at + "]";
        else baked += (baked.empty() ? "" : ",") + at + ",\"" + v.p->sha1 + "\"]";
    }
    return "{\"ok\":true,\"baked\":[" + baked + "],\"live\":[" + live + "],\"seq\":" + Num(static_cast<long long>(seq)) + ",\"horizon\":[" + horizon + "]}";
}

// `s3d bake clear`: the files hold the finished patches now (an install): what is shown stays, nothing is put back over a file any more.
std::string BakeClear() {
    std::lock_guard<std::mutex> l(g_lock);
    const size_t n = std::erase_if(g_kept_swap, [](const auto& e) { return !e.second.p->sha1.empty(); });
    return "{\"ok\":true,\"cleared\":" + Num(static_cast<long long>(n)) + "}";
}

const char* StateName(SwapState s) {
    switch (s) {
        case SwapState::kQueued: return "queued";
        case SwapState::kRender: return "render";
        case SwapState::kCollision: return "collision";
        case SwapState::kDone: return "done";
        case SwapState::kRefused: return "refused";
        default: return "unknown";
    }
}

std::string StatusJson(SwapTicket t, const SwapStatus& s) {
    return "{\"ok\":" + std::string(s.state == SwapState::kRefused ? "false" : "true") + ",\"ticket\":" + Num(static_cast<long long>(t)) +
           ",\"state\":\"" + StateName(s.state) + "\",\"why\":" + Q(s.why) + ",\"ms_convert\":" + Ms(s.ms_convert) + ",\"ms_render\":" +
           Ms(s.ms_render) + ",\"ms_collision\":" + Ms(s.ms_collision) + ",\"quads\":" + Num(s.quads) + ",\"triangles\":" + Num(s.triangles) +
           ",\"vertices\":" + Num(s.vertices) + "}";
}

std::string ReadPatchImpl(int lod, int px, int pz, OwnedPatchMesh* result) {
    auto shared = std::make_shared<OwnedPatchMesh>();
    std::string rep = RunOnPatchThread(
        [=](uint8_t* ps) {
            OwnedPatchMesh* out = shared.get();
            PatchObjects o = live_terrain::FindPatchObjects(ps, lod, px, pz);
            if (!o.data) return Error(o.why.empty() ? "not loaded" : o.why);
            uint8_t* d = o.data;
            const int ni = Rd<int>(d, sm::pd::kNumIndices), np = Rd<int>(d, sm::pd::kNumPositions), nr = Rd<int>(d, sm::pd::kNumVertices);
            const uint8_t isz = Rd<uint8_t>(d, sm::pd::kIndexTypeSize);
            if (ni <= 0 || np <= 0 || nr <= 0 || ni > 4000000 || np > 4000000 || nr > 4000000 || (isz != 2 && isz != 4)) return Error("counts");
            std::vector<uint8_t> pos(12ull * np), rec(8ull * nr), idx(static_cast<size_t>(isz) * ni);
            if (!SafeRead(Ptr(d, sm::pd::kPositions), pos.data(), pos.size()) || !SafeRead(Ptr(d, sm::pd::kVertices), rec.data(), rec.size()) ||
                !SafeRead(Ptr(d, sm::pd::kIndices), idx.data(), idx.size()))
                return Error("arrays unreadable");
            const auto sq = world_size::WorldSquare();
            const double ox = lm::PatchMin(px, lod, sq.origin_x), oz = lm::PatchMin(pz, lod, sq.origin_z);
            out->lod = lod, out->px = px, out->pz = pz;
            const std::string bad = sm::DecodeMesh(lod, ox, oz, pos.data(), np, rec.data(), nr, idx.data(), isz, ni, &out->pos, &out->nrm, &out->tris);
            if (!bad.empty()) return Error(bad);
            uint8_t* duplex = Ptr(d, sm::pd::kMaterial);
            const uint32_t n = Rd<uint32_t>(d, sm::pd::kMaterial + sm::pd::kBufTotal) / 4;
            uint32_t mat = 0;
            if (duplex && n && n < (1u << 22)) {
                std::vector<uint32_t> v(n);
                if (SafeRead(duplex, v.data(), 4ull * n)) mat = sm::DominantMaterial(v.data(), n);
            }
            out->mat.assign(static_cast<size_t>(np), mat);  // replaced by the per-vertex capture after the call (ReadPatchImpl)
            {
                std::lock_guard<std::mutex> l(g_info_lock);
                g_default_mat[{lod, px, pz}] = mat;
            }
            return std::string("{\"ok\":true,\"positions\":" + Num(np) + ",\"triangles\":" + Num(ni / 3) + ",\"material\":" + Num(mat) + "}");
        },
        3000);
    if (rep.rfind("{\"ok\":true", 0) == 0) {
        *result = *shared;
        const auto om = OldMaterials(lod, px, pz);
        if (!om->mat.empty() && !result->pos.empty()) result->mat = CarryMaterials(*om, result->pos.data(), static_cast<uint32_t>(result->pos.size() / 3));
    }
    return rep;
}

std::string Stats() {
    std::lock_guard<std::mutex> l(g_lock);
    const Pm& pm = g_pm;
    return "{\"ok\":true,\"enabled\":" + std::string(config::Get().sculpt3d_live.enabled ? "true" : "false") + ",\"patchmesh\":" +
           Q(pm.convert ? Narrow(pm.path) : pm.why) + ",\"swaps\":" + Num(g_swaps) + ",\"refused\":" + Num(g_refused) + ",\"collision_done\":" +
           Num(g_coll_done) + ",\"collision_dropped\":" + Num(g_coll_dropped) + ",\"queued\":" + Num(g_queue_n) + ",\"collision_pending\":" +
           Num(g_coll_n) + ",\"retire\":{\"gpu\":" + Num(g_gpu_junk_n.load()) + ",\"data\":" +
           Num(DataJunkCount()) + ",\"gpu_freed\":" + Num(g_gpu_freed) + ",\"data_freed\":" + Num(g_data_freed) +
           ",\"pack_freed\":" + Num(g_pack_freed) + ",\"road_keeps\":" + Num(g_kept_roads) + "},\"faults\":" + Num(g_faults) +
           ",\"last_ms\":{\"convert\":" + Ms(g_last_convert_ms) + ",\"render\":" + Ms(g_last_render_ms) + ",\"collision\":" + Ms(g_last_coll_ms) +
           "},\"veg\":{\"runs\":" + Num(g_veg_runs) + ",\"moved\":" + Num(g_veg_moved) + ",\"removed\":" + Num(g_veg_removed) + ",\"blocks\":" +
           Num(g_veg_blocks) + ",\"ms\":" + Ms(g_veg_last_ms) + "},\"kept_swaps\":" + Num(static_cast<long long>(g_kept_swap.size())) + ",\"baked\":" + Num(g_baked) + ",\"reapplied\":" + Num(g_reapplied) + ",\"kept_dropped\":" + Num(g_kept_dropped) + ",\"skirt_quads\":" + Num(g_last_skirt) + ",\"solved_texels\":" + Num(g_solved_texels.load()) + ",\"solve_far\":" + Num(g_solve_far.load()) +
           ",\"last_solve_ms\":" + Ms(g_last_solve_ms.load()) + ",\"ground_texels\":" + Num(g_ground_texels.load()) + ",\"colour_texels\":" + Num(g_colour_texels.load()) +
           ",\"last_ground_ms\":" + Ms(g_last_ground_ms.load()) +
           ",\"lifted\":" + Num(g_lifted) + ",\"last_lift\":" +
           (g_last_lift.empty() ? std::string("null") : g_last_lift) + ",\"frame\":" + Num(static_cast<long long>(g_frame.load())) + "}";
}

}  // namespace

bool LoadPreview(const std::string& path, std::string* err) {
    const Pm& pm = LoadPm();
    if (!pm.convert) return *err = pm.why, false;
    if (pm.preview(path.c_str()) == 0) return true;
    uint8_t b[400] = {};
    pm.err(b, sizeof b);
    return *err = std::string("jc3_patchmesh: ") + reinterpret_cast<const char*>(b), false;
}

SwapTicket Submit(const PatchMesh& mesh, std::string* err) { return SubmitBatch({mesh}, err); }

SwapTicket SubmitBatch(const std::vector<PatchMesh>& meshes, std::string* err) {
    std::string e;
    const SwapTicket t = SubmitImpl(meshes, &e);
    if (!t && err) *err = e;
    return t;
}

bool ShowsLiveMesh(int lod, int px, int pz) {
    std::lock_guard<std::mutex> l(g_lock);
    const auto it = g_kept_swap.find({lod, px, pz});
    return it != g_kept_swap.end() && it->second.p->sha1.empty();
}

bool ShowsSwap(int lod, int px, int pz) {
    std::lock_guard<std::mutex> l(g_lock);
    return g_kept_swap.count({lod, px, pz}) != 0;
}

SwapStatus Status(SwapTicket t) {
    std::lock_guard<std::mutex> l(g_lock);
    auto it = g_tickets.find(t);
    return it == g_tickets.end() ? SwapStatus{} : it->second.st;
}

bool ReadPatch(int lod, int px, int pz, OwnedPatchMesh* out, std::string* err) {
    if (lod < 9 || lod > 12) return *err = "LOD 9..12", false;
    EnsureTicks();
    const std::string r = ReadPatchImpl(lod, px, pz, out);
    if (r.rfind("{\"ok\":true", 0) == 0) return true;
    if (err) *err = r;
    return false;
}

std::string Handle(const std::vector<std::string>& a) {
    const char* usage = "usage: s3d swap FILE | s3d bake [seq=N] FILE [veg=FILE] | s3d bake list | s3d bake clear | s3d status [TICKET] | s3d read LOD PX PZ FILE | s3d revert LOD PX PZ | s3d stats";
    if (a.size() < 2) return Error(usage);
    const std::string& c = a[1];
    if (c == "stats") return Stats();
    if (c == "veg") {  // `s3d veg` = the last plant run; `s3d veg now` = run it now for every swapped LOD 9 patch
        if (a.size() >= 3 && a[2] == "now") {
            std::set<std::pair<int, int>> all;
            {
                std::lock_guard<std::mutex> l(g_info_lock);
                for (const auto& [k, v] : g_live_mesh) all.insert(k);
                g_veg_dirty.clear();
            }
            if (all.empty()) return Error("no swapped LOD 9 patch");
            return VegFollow(all);
        }
        std::lock_guard<std::mutex> l(g_info_lock);
        return g_veg_last.empty() ? std::string("{\"ok\":true,\"runs\":0}") : g_veg_last;
    }
    if (c == "swap" && a.size() >= 3) {
        std::vector<uint8_t> bytes;
        std::string err;
        if (!ReadFile(a[2], &bytes, &err)) return Error(err);
        std::vector<sm::MeshRec> recs;
        if (!sm::ParseS3m(bytes.data(), bytes.size(), &recs, &err)) return Error(err);
        std::vector<PatchMesh> ms;
        for (const auto& r : recs) {
            PatchMesh m;
            m.lod = r.lod, m.px = r.px, m.pz = r.pz;
            m.pos = r.pos.data(), m.nverts = static_cast<uint32_t>(r.pos.size() / 3);
            m.nrm = r.nrm.empty() ? nullptr : r.nrm.data();
            m.mat = r.mat.empty() ? nullptr : r.mat.data();
            m.quads = r.quads.empty() ? nullptr : r.quads.data(), m.nquads = static_cast<uint32_t>(r.quads.size() / 4);
            m.tris = r.tris.empty() ? nullptr : r.tris.data(), m.ntris = static_cast<uint32_t>(r.tris.size() / 3);
            ms.push_back(m);
        }
        const SwapTicket t = SubmitBatch(ms, &err);
        if (!t) return Error(err);
        return WaitFor(t);
    }
    if (c == "bake" && a.size() == 3 && a[2] == "list") return BakeList();
    if (c == "bake" && a.size() == 3 && a[2] == "clear") return BakeClear();
    if (bm::BakeCommand q; c == "bake" && bm::ParseBakeCommand(a, 2, &q)) return Bake(q.path, q.veg, q.seq);
    if (c == "status") {
        if (a.size() >= 3) {
            const SwapTicket t = static_cast<SwapTicket>(_strtoui64(a[2].c_str(), nullptr, 10));
            return StatusJson(t, Status(t));
        }
        return Stats();
    }
    if (c == "read" && a.size() == 6) {
        OwnedPatchMesh m;
        std::string err;
        if (!ReadPatch(atoi(a[2].c_str()), atoi(a[3].c_str()), atoi(a[4].c_str()), &m, &err)) return err.empty() ? Error("read failed") : err;
        sm::MeshRec r;
        r.lod = m.lod, r.px = m.px, r.pz = m.pz, r.pos = m.pos, r.nrm = m.nrm, r.mat = m.mat, r.quads = m.quads, r.tris = m.tris;
        const auto bytes = sm::WriteS3m({r});
        FILE* f = nullptr;
        if (fopen_s(&f, a[5].c_str(), "wb") != 0) f = nullptr;
        if (!f) return Error("cannot write " + a[5]);
        fwrite(bytes.data(), 1, bytes.size(), f);
        fclose(f);
        return "{\"ok\":true,\"file\":" + Q(a[5]) + ",\"positions\":" + Num(static_cast<long long>(m.pos.size() / 3)) + ",\"triangles\":" +
               Num(static_cast<long long>(m.tris.size() / 3)) + ",\"material\":" + Num(m.mat.empty() ? 0 : m.mat[0]) + "}";
    }
    if (c == "revert" && a.size() == 5) {
        live_terrain::StampEdit(atoi(a[2].c_str()), atoi(a[3].c_str()), atoi(a[4].c_str()));
        {
            std::lock_guard<std::mutex> l(g_lock);
            g_kept_swap.erase({atoi(a[2].c_str()), atoi(a[3].c_str()), atoi(a[4].c_str())});
        }
        {  // the file comes back: its materials are captured again on the next swap
            std::lock_guard<std::mutex> l(g_info_lock);
            g_old_mat.erase({atoi(a[2].c_str()), atoi(a[3].c_str()), atoi(a[4].c_str())});
            if (a[2] == "9" && g_live_mesh.erase({atoi(a[3].c_str()), atoi(a[4].c_str())})) g_veg_dirty.insert({atoi(a[3].c_str()), atoi(a[4].c_str())});
        }
        g_veg_dirty_ms = static_cast<long long>(NowMs());
        g_veg_cv.notify_all();  // the patch's plants come back from the file's records (its blocks' sets lose this patch's edits)
        const std::string r = live_terrain::Handle({"lt", "restream", a[2], a[3], a[4]});
        if (a[2] == "9" && config::Get().sculpt3d_live.skirt) SkirtNeighbours(atoi(a[3].c_str()), atoi(a[4].c_str()));
        return r;
    }
    if (c == "probe" && a.size() == 5) {  // diagnostics: the engine objects the swap would touch, read only
        const int lod = atoi(a[2].c_str()), x = atoi(a[3].c_str()), z = atoi(a[4].c_str());
        EnsureTicks();
        return RunOnPatchThread(
            [=](uint8_t* ps) {
                const PatchObjects o = live_terrain::FindPatchObjects(ps, lod, x, z);
                std::string why;
                const bool ready = Ready(o, lod, &why);
                auto hp = [](const void* v) {
                    char b[32];
                    snprintf(b, sizeof b, "\"0x%llx\"", static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(v)));
                    return std::string(b);
                };
                const uint32_t cs = o.render_map ? Rd<uint32_t>(o.render_map, kMapConstSize) : 0;
                uint8_t* consts = o.render_map ? Ptr(o.render_map, kMapConstMem) + static_cast<size_t>(cs) * std::max(o.render_slot, 0) : nullptr;
                std::string r = "{\"ok\":true,\"ready\":" + std::string(ready ? "true" : "false") + ",\"why\":" + Q(why) + ",\"user\":" + hp(o.user) +
                                ",\"data\":" + hp(o.data) + ",\"user_state\":" + Num(Rd<int>(o.user, sm::u::kState)) + ",\"quads\":" +
                                Num(Rd<uint32_t>(o.user, sm::u::kNumQuads)) + ",\"ref\":" + Num(Rd<uint32_t>(o.data, sm::pd::kRef)) + ",\"transient\":" +
                                Num(Rd<uint32_t>(o.data, sm::pd::kTransient)) + ",\"index_size\":" + Num(Rd<uint8_t>(o.data, sm::pd::kIndexTypeSize)) +
                                ",\"render_map\":" + hp(o.render_map) + ",\"render_slot\":" + Num(o.render_slot) + ",\"render_status\":" +
                                Num(o.render_hdr ? Rd<uint16_t>(o.render_hdr, kHdrStatus) : -1) + ",\"const_size\":" + Num(cs) + ",\"cbs\":[";
                for (size_t k = 0; k < 8; ++k) r += (k ? "," : "") + hp(Ptr(consts, sm::kConstCbs[k]));
                r += "],\"device_tctx\":" + hp(Ptr(o.terrain_ctx, kTctxDevice)) + ",\"device_type_ctx\":" + hp(Ptr(o.render_type_ctx, 0x8)) +
                     ",\"type_ctx_map\":" + hp(o.render_map ? Ptr(o.render_map, kMapTypeCtx) : nullptr) + ",\"terrain_ctx\":" + hp(o.terrain_ctx) +
                     ",\"phys\":" + hp(o.phys) + ",\"phys_state\":" + Num(o.phys ? Rd<int>(o.phys, sm::ph::kState) : -1) + ",\"phys_bodies\":" +
                     Num(o.phys ? Rd<int>(o.phys, sm::ph::kBodyCount) : -1) + ",\"phys_alloc\":" + hp(Ptr(o.phys_type_ctx, 0x8)) +
                     ",\"sys_alloc\":" + hp(Ptr(Ptr(o.data, sm::pd::kSystem), 0)) + "}";
                return r;
            },
            2000);
    }
    if (c == "ray" && a.size() >= 9 && (a.size() - 2) % 7 == 0 && (a.size() - 2) / 7 <= 64) {
        // diagnostics: `s3d ray X Y Z DX DY DZ LEN [...]` = terrain collision rays (CastRayTerrain) from anywhere, e.g. inside a bore;
        // replies the hit distance per ray (null = no hit). The `ground` command only casts down from 4600 m.
        std::vector<float> v;
        for (size_t i = 2; i < a.size(); ++i) v.push_back(static_cast<float>(atof(a[i].c_str())));
        return game_jobs::Run(
            game_jobs::kPostSim, "s3d ray",
            [v] {
                std::string r = "{\"ok\":true,\"d\":[";
                for (size_t k = 0; k + 6 < v.size(); k += 7) {
                    float dir[3] = {v[k + 3], v[k + 4], v[k + 5]};
                    const float l = std::sqrt(dir[0] * dir[0] + dir[1] * dir[1] + dir[2] * dir[2]);
                    if (l > 0) dir[0] /= l, dir[1] /= l, dir[2] /= l;
                    float dist = 0;
                    char b[32];
                    if (l > 0 && editor_ops::TerrainRayNow(&v[k], dir, v[k + 6], &dist)) snprintf(b, sizeof b, "%.4f", dist);
                    else snprintf(b, sizeof b, "null");
                    r += (k ? "," : "") + std::string(b);
                }
                return r + "]}";
            },
            2000);
    }
    if (c == "origin" && a.size() == 5) {  // diagnostics: the engine's patch origin (world params) vs the DLL's grid
        const int lod = atoi(a[2].c_str()), x = atoi(a[3].c_str()), z = atoi(a[4].c_str());
        EnsureTicks();
        return RunOnPatchThread(
            [=](uint8_t* ps) {
                float wp[4] = {};
                SafeRead(ps + kPsWorldParams, wp, sizeof wp);
                float ox = 0, oz = 0;
                sm::PatchOrigin(wp, x, z, lod, &ox, &oz);
                const auto sq = world_size::WorldSquare();
                char b[256];
                snprintf(b, sizeof b, "{\"ok\":true,\"params\":[%g,%g,%g,%g],\"engine\":[%.3f,%.3f],\"grid\":[%.3f,%.3f]}", wp[0], wp[1], wp[2], wp[3], ox,
                         oz, lm::PatchMin(x, lod, sq.origin_x), lm::PatchMin(z, lod, sq.origin_z));
                return std::string(b);
            },
            2000);
    }
    return Error(usage);
}

bool Handles(const std::vector<std::string>& a) {
    if (a.size() < 2 || a[0] != "s3d") return false;
    for (const char* c : {"swap", "bake", "status", "read", "revert", "stats", "origin", "probe", "veg", "ray"})
        if (a[1] == c) return true;
    return false;
}

void OnPatchSystemUpdate(void*) {}

void Install() { EnsureTicks(); }

}  // namespace jc3mod::features::sculpt3d_live
