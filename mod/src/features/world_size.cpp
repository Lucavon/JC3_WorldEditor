// Feature "world_size" (WS probes P0 / P1, docs/research/WS_world_scale.md §5): the terrain streams, renders and collides beyond
// vanilla's 32,768 m square. Traced on the retail exe with JustCause3_final.pdb (decompiles ghidra-projects/out/ws_a.c, ws_b.c,
// ws_p1a.c, ws_p1b.c); the game's own code paths stay in place, only their inputs and the collision table change.
//
// 1. World size. CLandscapeManager::InitializeSystem loads terrain/jc3/jc3.world (SWorldSettings, pointer at CLandscapeManager+0xf78)
//    and calls LandscapeManagerCreate 0x14039acd0 (call 0x14039c1b3). LandscapeManagerCreate and, later, GetTerrainPatchSystem
//    0x140380490 (render layer extents m_PatchMaxX/Z, full 32 bits) are the only readers of m_WorldSize. The redirected call writes
//    m_WorldSize X / Z = `size` first, as a jc3.world with that size would (no dropzone file, no DLC-priority issue).
// 2. Origin. LandscapeManagerCreate passes SPatchSystemDesc{origin = -size / 2} to PatchSystemCreate 0x1410d36d0 (call 0x14039ae1d);
//    the redirect passes a copy with origin_x / origin_z instead. Every patch index (PatchSystemFromWorld 0x1410d3050) and patch
//    position (PatchSystemToWorld, the physics setup's body origin) derives from it.
// 3. Stream extent. It also passes SStreamPatchSystemDesc{m_MaxX/Z = m_WorldSize & 0xffff} to StreamPatchSystemCreate 0x141e65530
//    (call 0x14039ae9b): 65,536 wraps to 0. StreamPatchSystemAddMap (the only reader of SStreamPatchSystem+0xcc10/+0xcc14) turns it
//    into each stream map's SPatchMapDesc{MinX 0, MaxX}. The redirect passes the unmasked size. ProcessPatch 0x1410d61a0 flags a patch
//    "inside" (0x20) only if MinX <= x << lod < MaxX; outside patches never load. Inside patches whose file is missing go through
//    PatchFailed 0x141eb9f00 (empty patch, no retry), as vanilla never needs.
// 4. Collision table (`table` > 0). PhysicsPatchMessageHandler 0x14037a1c0 (polled by CLandscapeManager::UpdatePhysics) stores each
//    LOD 9 SPhysicsStreamPatch at static 0x142eed260[z * 64 + x] on load and clears it on unload, without a bounds check. Both stores
//    are `shl rcx, 6; ...; lea rax, [rip + table]`: re-pointed at a DLL table of `table` x `table` (allocated within rel32 reach) with
//    shift log2(table). The two readers (TerrainPhysicsGetPatch 0x140330b40: CLandscapeManager::IsPhysicsLoaded -> spawn checks;
//    GetPhysicsStreamPatches 0x140330be0: CTerrainMapBase::GetTerrainInfo / GetVolumetricTerrainInfo -> heights for vehicles, AI,
//    decals, creatures...) bound-check 0x40, clamp to 0x3f and use the static table; their entries jump to world_size_math's copies
//    for the DLL table. The Havok bodies themselves are created at the patch's world position regardless of the table.
// 5. Terrain LOD culling mask (`mask_shaders`, default 1; found in P0, ws_mask.c / ws_mask2.c). The CPU's per-LOD visibility mask
//    (SGlobalRBTerrainContext) already sizes itself from the world and indexes from the patch origin, but the 7 terrain hull shaders read
//    it with a centred 32 km uv, so coarser LODs stop being culled under the camera. Every hull shader is created through the one call
//    ShaderCacheCreateHullProgramResource -> Graphics::CreateHullProgram 0x141953690 (call 0x14196a821; SCreateHullProgramParams
//    {code, size, name}); the redirect hands it a copy with the immediates re-mapped and the DXBC checksum recomputed
//    (world_size_shader.h). Other shaders pass through untouched.
//
// table=0 keeps the game's 64 x 64 table (probe P0: collision lookups outside the old square find nothing). It is only safe while no
// loaded patch has z * 64 + x >= 4096 (the handler would write past the table): test content near the old square only.
//
// Probes P2-P4 (WS §5b, build/reports/ws-p2p4.md; sites in world_size_sites.h), each behind its own key, all off by default and
// no-ops at vanilla's size and origin. Where vanilla reads a shared .rdata constant, the operand is re-pointed at a DLL constant
// (on a page within rel32 reach) instead of changing the constant.
// 6. navmesh: the tile id is made only by CNavMeshStreamer::UpdateTileSelection (queue fill, called from CAiPathfinder2::DoWork);
//    that call runs world_size_nav::Select (vanilla's logic on a size / 512 grid from the origin), and BeginQueueLoad's file name
//    call gets the grid's X, Z (world_size_nav.h).
// 7. ocean: GetWaterWorksScaler / GetGerstnerScaler map the whole world onto their 1,024² CPU maps (8 operands); the cull mask keeps
//    its 64 m cells (UpdateCulling's ranges are cell offsets) and is placed at ocean_mask_x / _z (2 operands; outside it the ocean is
//    never culled, as vanilla outside its square); the reflection plane is scaled to the world's extent; the water DS / VS
//    (g_WaterDepthTexture = water_mod.ddsc) re-mapped at creation (world_size_shader.h RemapWorldUv).
// 5b. Terrain compute shaders (`compute_shaders`, default 1, only hooked at an origin other than -16384 / -16384): the 5 that build LOD 9's
//    triangle lists rebuild the patch corner with vanilla's origin (world_size_shader.h), so LOD 9 vanishes at any other origin. One
//    call again: ShaderCacheCreateComputeProgramResource -> Graphics::CreateComputeProgram.
// 5c. tess_edge (default 0 = as shipped): m_TessellationFactorEdge's initial value. A stop-gap: an adaptive mesh's T-junction edges crack while the hull leaves a big
//    quad's edge coarser than its small neighbours' corners (build/reports/ws-dll-followups.md §8). The root fix is fan quads in the mesher, as vanilla has.
// 8. global_height: CTerrainMapBase::GetBilinearGlobalHeight's origin and scale operands (512² cells over the whole world).
// 9. horizon: the horizon-map shaders (terrain sun shadows; ~120 PS, 12 VS) re-mapped at creation; tile_mask_shaders: the 16
//    terrain LOD-blend VS (TileMask) likewise.
// 10. pda_size: CCommMapUI's 45 world-scale operands (1/32, 16384, 1/16384) + the max zoom (3 operands) re-pointed, the snap table
//    (.data) re-spread; the image covers pda_size centred on world 0. pda_free_pan: the pan clamp's branch always skips it.
// 11. edge: ShouldDieAtEdgeOrWorld / CalculateTrumanFactor thresholds (32268 / 30268) moved out by the world's extent beyond 16384.
// 12. missing_patches: StreamPatch's call to StreamPatchLoadResource answers a patch file that does not exist without a streamer request
//    (world_size_patch.h: more than 128 failed requests in one streamer update corrupt the streamer).
// Everything is installed from DllMain, before game code runs, and only with `[world_size] enabled=1`.
#include "features/world_size.h"

#include <Windows.h>

#include <atomic>
#include <cstdio>
#include <cstring>
#include <initializer_list>
#include <string>
#include <vector>

#include "code_patch.h"
#include "features/world_size_math.h"
#include "features/world_size_nav.h"
#include "features/world_size_patch.h"
#include "features/world_size_shader.h"
#include "features/world_size_sites.h"
#include "log.h"

namespace jc3mod::features::world_size {
namespace {

namespace wm = jc3mod::world_size_math;
namespace wn = jc3mod::world_size_nav;
namespace wp = jc3mod::world_size_patch;
namespace wsites = jc3mod::world_size_sites;
namespace wsh = jc3mod::world_size_shader;

constexpr size_t kLmWorldSettings = 0xf78;  // CLandscapeManager: SWorldSettings* (terrain/jc3/jc3.world)

struct SWorldSettings {  // ADF type, 0x1c
    uint32_t world_size[3];
    int32_t patch_base_lod;
    int32_t patch_lod_range[2];
    int32_t static_patch_memory;
};
struct SPatchSystemDesc {  // 0x20
    void* allocator;
    float origin_x, origin_z, scale_xz;
    uint32_t threads, max_frustums, max_bfbc;
};
struct SStreamPatchSystemDesc {  // 0x30
    const char* path;
    void* allocator;
    void* adf_ctx;
    void* patch_system;
    int32_t compiler_revision, max_x, max_z;
};
struct SCreateHullProgramParams {  // Graphics::, 0x18
    const void* code;
    uint64_t size;
    const char* name;
};
static_assert(sizeof(SWorldSettings) == 0x1c && sizeof(SPatchSystemDesc) == 0x20 && sizeof(SStreamPatchSystemDesc) == 0x30 &&
              sizeof(SCreateHullProgramParams) == 0x18);

// A site of world_size_math (kStoreSites, kEntrySites) and what replaces its bytes.
struct BytePatch {
    const wm::Site* site;
    uint8_t replacement[14];
};
BytePatch g_patches[6] = {{&wm::kStoreSites[0], {}}, {&wm::kStoreSites[1], {}}, {&wm::kStoreSites[2], {}},
                          {&wm::kStoreSites[3], {}}, {&wm::kEntrySites[0], {}}, {&wm::kEntrySites[1], {}}};

wm::Layout g_layout;
bool g_active = false;
void** g_table = nullptr;  // DLL table (null: the game's)
int g_n = wm::kVanillaTable;
wm::Reader g_reader;
std::atomic<int> g_creates{0};
uint32_t g_data_size[2] = {};      // what jc3.world said
float g_vanilla_origin[2] = {};    // what LandscapeManagerCreate computed

using LandscapeCreateFn = void (*)(void* self);
using PatchSystemCreateFn = void* (*)(const SPatchSystemDesc* desc);
using StreamSystemCreateFn = void* (*)(SStreamPatchSystemDesc* desc);
using CreateHullFn = void* (*)(void* device, const SCreateHullProgramParams* params);
LandscapeCreateFn g_landscape_create = nullptr;
PatchSystemCreateFn g_patch_system_create = nullptr;
StreamSystemCreateFn g_stream_system_create = nullptr;
CreateHullFn g_create_hull = nullptr;
std::atomic<int> g_hulls{0}, g_hulls_patched{0};

std::wstring IniPath() {
    wchar_t path[MAX_PATH];
    const DWORD n = GetModuleFileNameW(nullptr, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return L"";
    std::wstring ini(path, n);
    return ini.substr(0, ini.find_last_of(L"\\/") + 1) + L"jc3mod.ini";
}

float IniFloat(const std::wstring& ini, const wchar_t* key, float def) {
    wchar_t buf[64];
    GetPrivateProfileStringW(L"world_size", key, L"", buf, 64, ini.c_str());
    if (!buf[0]) return def;
    wchar_t* end = nullptr;
    const float v = wcstof(buf, &end);
    return end && end != buf ? v : def;
}

// SWorldSettings lives in the ADF instance jc3.world was loaded into (heap); guard the write anyway.
bool WriteWorldSize(SWorldSettings* ws, uint32_t size, uint32_t old[2]) {
    __try {
        old[0] = ws->world_size[0], old[1] = ws->world_size[2];
        ws->world_size[0] = ws->world_size[2] = size;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void LandscapeCreateHook(void* self) {
    auto ws = *reinterpret_cast<SWorldSettings**>(static_cast<uint8_t*>(self) + kLmWorldSettings);
    if (!ws || !WriteWorldSize(ws, static_cast<uint32_t>(g_layout.size), g_data_size))
        LOG("world_size: no writable SWorldSettings at CLandscapeManager+0xf78 (%p), world size left as loaded", ws);
    else
        LOG("world_size: SWorldSettings.m_WorldSize %u x %u (jc3.world) -> %d x %d", g_data_size[0], g_data_size[1], g_layout.size,
            g_layout.size);
    ++g_creates;
    g_landscape_create(self);
}

void* PatchSystemCreateHook(const SPatchSystemDesc* desc) {
    SPatchSystemDesc d = *desc;
    g_vanilla_origin[0] = d.origin_x, g_vanilla_origin[1] = d.origin_z;
    d.origin_x = g_layout.origin_x;
    d.origin_z = g_layout.origin_z;
    LOG("world_size: patch system origin %.1f, %.1f (from the size) -> %.1f, %.1f, scale %.3f", desc->origin_x, desc->origin_z,
        d.origin_x, d.origin_z, d.scale_xz);
    return g_patch_system_create(&d);
}

void* StreamSystemCreateHook(SStreamPatchSystemDesc* desc) {
    SStreamPatchSystemDesc d = *desc;
    d.max_x = d.max_z = g_layout.size;
    LOG("world_size: stream system extent %d x %d (16-bit masked) -> %d x %d", desc->max_x, desc->max_z, d.max_x, d.max_z);
    return g_stream_system_create(&d);
}

void* CreateHullHook(void* device, const SCreateHullProgramParams* p) {
    ++g_hulls;
    if (p && p->code && p->size >= 32 && p->size < (64u << 20)) {
        const auto code = static_cast<const uint8_t*>(p->code);
        std::vector<uint8_t> blob(code, code + p->size);
        const auto r = jc3mod::world_size_shader::PatchVisibilityMask(blob.data(), blob.size(), g_layout.size, g_layout.origin_x,
                                                                       g_layout.origin_z);
        if (r.uv || r.margin) {
            ++g_hulls_patched;
            LOG("world_size: hull shader %s (%llu bytes): visibility mask uv re-mapped x%d, margin x%d, checksum %s",
                p->name ? p->name : "(unnamed)", static_cast<unsigned long long>(p->size), r.uv, r.margin,
                jc3mod::world_size_shader::ChecksumOk(blob.data(), blob.size()) ? "ok" : "BAD");
            SCreateHullProgramParams q = *p;
            q.code = blob.data();  // the D3D runtime copies the bytecode during creation
            return g_create_hull(device, &q);
        }
    }
    return g_create_hull(device, p);
}

void* GetPatchHook(float x, float z) { return wm::GetPatch(g_reader, x, z); }
int GetPatchesHook(float x, float z, void** out) { return wm::GetPatches(g_reader, x, z, out); }

// N x N pointers within rel32 reach of the handler's lea sites (the DLL itself is usually farther away).
void** AllocTableNear(uintptr_t near_addr, size_t bytes) {
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    const uintptr_t gran = si.dwAllocationGranularity;
    const uintptr_t range = 0x7FF00000 - bytes;
    for (uintptr_t step = gran; step < range; step += gran) {
        const uintptr_t cands[2] = {(near_addr - step) & ~(gran - 1), (near_addr + step) & ~(gran - 1)};
        for (uintptr_t cand : cands) {
            if (cand < gran || (cand > near_addr ? cand - near_addr : near_addr - cand) > range) continue;
            if (void* p = VirtualAlloc(reinterpret_cast<void*>(cand), bytes, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE))
                return static_cast<void**>(p);  // zeroed
        }
    }
    return nullptr;
}

bool BytesMatch(const wm::Site& s) {
    return std::memcmp(reinterpret_cast<const void*>(ExeAddress(s.va)), s.expected, s.size) == 0;
}

bool CallTargets(const wm::Call& c) {
    auto site = reinterpret_cast<const uint8_t*>(ExeAddress(c.site));
    const bool ok = site[0] == 0xE8 && wm::RipTarget(reinterpret_cast<uintptr_t>(site), site, 5) == ExeAddress(c.target);
    if (!ok) LOG("world_size: 0x%llx is not the call %s", static_cast<unsigned long long>(c.site), c.what);
    return ok;
}

template <class Fn>
bool Redirect(const wm::Call& c, Fn hook, Fn* original) {
    return RedirectCall(c.site, c.target, reinterpret_cast<void*>(hook), reinterpret_cast<void**>(original));
}

bool IniBool(const std::wstring& ini, const wchar_t* key, bool def) {
    return GetPrivateProfileIntW(L"world_size", key, def ? 1 : 0, ini.c_str()) != 0;
}

void ReadLayout(const std::wstring& ini) {
    g_layout.size = static_cast<int>(GetPrivateProfileIntW(L"world_size", L"size", g_layout.size, ini.c_str()));
    g_layout.origin_x = IniFloat(ini, L"origin_x", g_layout.origin_x);
    g_layout.origin_z = IniFloat(ini, L"origin_z", g_layout.origin_z);
    g_layout.table = static_cast<int>(GetPrivateProfileIntW(L"world_size", L"table", g_layout.table, ini.c_str()));
    g_layout.mask_shaders = IniBool(ini, L"mask_shaders", true);
    g_layout.tile_mask_shaders = IniBool(ini, L"tile_mask_shaders", false);
    g_layout.compute_shaders = IniBool(ini, L"compute_shaders", true);
    g_layout.tess_edge = IniFloat(ini, L"tess_edge", 0.0f);
    g_layout.navmesh = IniBool(ini, L"navmesh", false);
    g_layout.ocean = IniBool(ini, L"ocean", false);
    g_layout.ocean_mask_x = IniFloat(ini, L"ocean_mask_x", g_layout.ocean_mask_x);
    g_layout.ocean_mask_z = IniFloat(ini, L"ocean_mask_z", g_layout.ocean_mask_z);
    g_layout.global_height = IniBool(ini, L"global_height", false);
    g_layout.horizon = IniBool(ini, L"horizon", false);
    g_layout.pda_size = static_cast<int>(GetPrivateProfileIntW(L"world_size", L"pda_size", 0, ini.c_str()));
    g_layout.pda_free_pan = IniBool(ini, L"pda_free_pan", false);
    g_layout.edge = IniBool(ini, L"edge", false);
    g_layout.missing_patches = IniBool(ini, L"missing_patches", false);
}

// --- P2-P4 ---------------------------------------------------------------------------------------------------------------

// The DLL constants re-pointed operands read (one page within rel32 reach of every site).
struct Constants {
    float ocean_scale_x, ocean_offset_x, ocean_scale_z, ocean_offset_z;
    float cull_offset_x, cull_offset_z, reflection;
    float global_origin_x, global_origin_z, global_scale;
    float pda_world_to_map, pda_half_world, pda_inv_half_world, pda_max_zoom;
    float edge_kill, edge_warn;
};
Constants* g_c = nullptr;

// One operand to re-point: the site and the DLL constant it reads from then.
struct Repoint {
    const wsites::Operand* op;
    const float* value;
};
std::vector<Repoint> g_repoints;
int g_repointed = 0;

uint8_t* Code(uintptr_t va) { return reinterpret_cast<uint8_t*>(ExeAddress(va)); }

bool OperandReads(const wsites::Operand& op) {
    const uint8_t* p = Code(op.va);
    return wm::RipTarget(reinterpret_cast<uintptr_t>(p), p, op.len) == ExeAddress(op.target);
}

template <size_t N>
void Add(const wsites::Operand (&ops)[N], const float* value) {
    for (const wsites::Operand& op : ops) g_repoints.push_back({&op, value});
}

bool WriteCode(uint8_t* p, const void* bytes, size_t n) {
    DWORD old;
    if (!VirtualProtect(p, n, PAGE_EXECUTE_READWRITE, &old)) return false;
    std::memcpy(p, bytes, n);
    VirtualProtect(p, n, old, &old);
    FlushInstructionCache(GetCurrentProcess(), p, n);
    return true;
}

bool ApplyRepoint(const Repoint& r) {
    uint8_t* p = Code(r.op->va);
    const long long d = static_cast<long long>(reinterpret_cast<uintptr_t>(r.value)) -
                        static_cast<long long>(reinterpret_cast<uintptr_t>(p) + r.op->len);
    if (d < INT32_MIN || d > INT32_MAX) return false;
    const int32_t d32 = static_cast<int32_t>(d);
    return WriteCode(p + r.op->len - 4, &d32, 4);
}

// navmesh
wm::NavGrid g_nav;
wn::Game g_nav_game;
using NavSelectFn = void (*)(void* streamer);
using NavFormatFn = void* (*)(void* self, const char* fmt, ...);
NavSelectFn g_nav_select = nullptr;
NavFormatFn g_nav_format = nullptr;
std::atomic<int> g_nav_selects{0}, g_nav_names{0};
std::atomic<int> g_nav_last{-1};

void NavSelectHook(void* streamer) {
    ++g_nav_selects;
    wn::Select(streamer, g_nav_game, g_nav);
}

void* NavFormatHook(void* self, const char* fmt, unsigned x_lo6, unsigned z_hi) {
    unsigned x = 0, z = 0;
    wn::NavFileIndices(g_nav, x_lo6, z_hi, &x, &z);
    const int id = static_cast<int>(z * static_cast<unsigned>(g_nav.n) + x);
    g_nav_last = id;
    if (++g_nav_names <= 64) LOG("world_size: navmesh tile %u_%u (id %d) requested", x, z, id);
    return g_nav_format(self, fmt, x, z);
}

// shaders (vertex / pixel / domain): the world-texture mappings of the enabled families
unsigned g_families = 0;
using CreateProgramFn = void* (*)(void* device, const SCreateHullProgramParams* params);  // {code, size, name} for every stage
CreateProgramFn g_create_vs = nullptr, g_create_ps = nullptr, g_create_ds = nullptr;
std::atomic<int> g_uv_shaders[3] = {}, g_uv_instr{0}, g_uv_skipped{0};

void* CreateRemapped(CreateProgramFn create, void* device, const SCreateHullProgramParams* p) {
    if (p && p->code && p->size >= 32 && p->size < (64u << 20)) {
        const auto code = static_cast<const uint8_t*>(p->code);
        const unsigned family = wsh::FamilyOf(code, p->size);
        if (family & g_families) {
            std::vector<uint8_t> blob(code, code + p->size);
            const auto r = wsh::RemapWorldUv(blob.data(), blob.size(), g_layout.size, g_layout.origin_x, g_layout.origin_z);
            g_uv_skipped += r.skipped;
            if (r.mad || r.add_mul) {
                const int n = ++g_uv_shaders[family == wsh::kTileMask ? 0 : family == wsh::kWater ? 1 : 2];
                if (family == wsh::kHorizon && n % 25 == 0) LOG("world_size: %d horizon-map shaders re-mapped so far", n);
                g_uv_instr += r.mad + r.add_mul;
                if (family != wsh::kHorizon || r.skipped)  // the ~130 horizon shaders are counted in Status() only
                    LOG("world_size: shader %s: world uv re-mapped x%d (%s)%s", p->name ? p->name : "(unnamed)", r.mad + r.add_mul,
                        family == wsh::kTileMask ? "tile mask" : family == wsh::kWater ? "water_mod" : "horizon map",
                        r.skipped ? ", some left as shipped (lane layout)" : "");
                SCreateHullProgramParams q = *p;
                q.code = blob.data();  // the D3D runtime (and CreateVertexProgram's own copy) take the bytes during creation
                return create(device, &q);
            }
        }
    }
    return create(device, p);
}
void* CreateVsHook(void* device, const SCreateHullProgramParams* p) { return CreateRemapped(g_create_vs, device, p); }
void* CreatePsHook(void* device, const SCreateHullProgramParams* p) { return CreateRemapped(g_create_ps, device, p); }
void* CreateDsHook(void* device, const SCreateHullProgramParams* p) { return CreateRemapped(g_create_ds, device, p); }

// compute shaders: the terrain's patch origin
CreateProgramFn g_create_cs = nullptr;
std::atomic<int> g_cs_patched{0};

void* CreateCsHook(void* device, const SCreateHullProgramParams* p) {
    if (p && p->code && p->size >= 32 && p->size < (64u << 20)) {
        const auto code = static_cast<const uint8_t*>(p->code);
        std::vector<uint8_t> blob(code, code + p->size);
        if (const int n = wsh::PatchComputeOrigin(blob.data(), blob.size(), g_layout.origin_x, g_layout.origin_z)) {
            ++g_cs_patched;
            LOG("world_size: compute shader %s: patch origin re-mapped x%d, checksum %s", p->name ? p->name : "(unnamed)", n,
                wsh::ChecksumOk(blob.data(), blob.size()) ? "ok" : "BAD");
            SCreateHullProgramParams q = *p;
            q.code = blob.data();  // the D3D runtime copies the bytecode during creation
            return g_create_cs(device, &q);
        }
    }
    return g_create_cs(device, p);
}

bool ComputeOriginNeeded() { return g_layout.compute_shaders && (g_layout.origin_x != -16384.0f || g_layout.origin_z != -16384.0f); }

// missing_patches
wp::Game g_patch_game;
std::atomic<int> g_patch_requests{0}, g_patch_missing{0};

int PatchLoadHook(void* header, void* system) {
    ++g_patch_requests;
    char name[wp::kNameBytes];
    bool missing = false;
    const int r = wp::LoadOrMissing(g_patch_game, header, system, name, &missing);
    if (missing) {
        const int n = ++g_patch_missing;
        if (n <= 8 || n % 1000 == 0) LOG("world_size: missing patch file %s (%d so far): empty patch, no streamer request", name, n);
    }
    return r;
}

bool CallIs(uintptr_t site, uintptr_t target, const char* what) { return CallTargets({site, target, what}); }

// Checks every P2-P4 site of the enabled keys (nothing written); fills g_repoints.
bool CheckProbes() {
    bool ok = true;
    g_repoints.clear();
    if (g_layout.ocean) {
        Add(wsites::kOceanScaleX, &g_c->ocean_scale_x), Add(wsites::kOceanOffsetX, &g_c->ocean_offset_x);
        Add(wsites::kOceanScaleZ, &g_c->ocean_scale_z), Add(wsites::kOceanOffsetZ, &g_c->ocean_offset_z);
        g_repoints.push_back({&wsites::kCullOffset[0], &g_c->cull_offset_x});
        g_repoints.push_back({&wsites::kCullOffset[1], &g_c->cull_offset_z});
        Add(wsites::kReflectionScale, &g_c->reflection);
    }
    if (g_layout.global_height) {
        g_repoints.push_back({&wsites::kGlobalOrigin[0], &g_c->global_origin_x});
        g_repoints.push_back({&wsites::kGlobalOrigin[1], &g_c->global_origin_z});
        Add(wsites::kGlobalScale, &g_c->global_scale);
    }
    if (g_layout.pda_size) {
        Add(wsites::kPdaWorldToMap, &g_c->pda_world_to_map), Add(wsites::kPdaHalfWorld, &g_c->pda_half_world);
        Add(wsites::kPdaInvHalfWorld, &g_c->pda_inv_half_world), Add(wsites::kPdaMaxZoom, &g_c->pda_max_zoom);
        const auto snaps = reinterpret_cast<const float*>(ExeAddress(wsites::kPdaSnapTableVa));
        if (std::memcmp(snaps, wm::kVanillaSnaps, sizeof wm::kVanillaSnaps) != 0) {
            LOG("world_size: the PDA zoom snap table at 0x%llx is not vanilla's",
                static_cast<unsigned long long>(wsites::kPdaSnapTableVa));
            ok = false;
        }
    }
    if (g_layout.edge) Add(wsites::kEdgeKill, &g_c->edge_kill), Add(wsites::kEdgeWarn, &g_c->edge_warn);
    for (const Repoint& r : g_repoints)
        if (!OperandReads(*r.op)) {
            LOG("world_size: 0x%llx does not read 0x%llx", static_cast<unsigned long long>(r.op->va),
                static_cast<unsigned long long>(r.op->target));
            ok = false;
        }
    if (g_layout.tess_edge > 0.0f && std::memcmp(Code(wsites::kTessEdgeInitVa), wsites::kTessEdgeInit, sizeof wsites::kTessEdgeInit) != 0) {
        LOG("world_size: 0x%llx does not set the terrain's edge tessellation factor to 20", static_cast<unsigned long long>(wsites::kTessEdgeInitVa));
        ok = false;
    }
    if (g_layout.pda_free_pan && std::memcmp(Code(wsites::kPdaClampJumpVa), "\x75\x7e", 2) != 0) {
        LOG("world_size: the PDA pan clamp branch at 0x%llx is not `jne +0x7e`",
            static_cast<unsigned long long>(wsites::kPdaClampJumpVa));
        ok = false;
    }
    if (g_layout.navmesh)
        ok &= CallIs(wsites::kNavSelectCallVa, wsites::kNavSelectVa, "CAiPathfinder2::DoWork -> UpdateTileSelection") &
              CallIs(wsites::kNavFormatCallVa, wsites::kNavFormatVa, "BeginQueueLoad -> FormatString");
    if (g_layout.missing_patches) {
        ok &= CallIs(wsites::kPatchLoadCallVa, wsites::kPatchLoadVa, "StreamPatch -> StreamPatchLoadResource");
        if (std::strcmp(reinterpret_cast<const char*>(ExeAddress(wsites::kPatchNameFormatVa)), "%s/patch_%02d_%02d_%02d.streampatch") != 0) {
            LOG("world_size: the patch name format at 0x%llx is not the traced one",
                static_cast<unsigned long long>(wsites::kPatchNameFormatVa));
            ok = false;
        }
    }
    if (g_families)
        ok &= CallIs(wsites::kCreateVertexCallVa, wsites::kCreateVertexVa, "ShaderCache -> CreateVertexProgram") &
              CallIs(wsites::kCreatePixelCallVa, wsites::kCreatePixelVa, "ShaderCache -> CreateFragmentProgram") &
              CallIs(wsites::kCreateDomainCallVa, wsites::kCreateDomainVa, "ShaderCache -> CreateDomainProgram");
    return ok;
}

void SetConstants() {
    const wm::OceanMap o = wm::Ocean(g_layout);
    g_c->ocean_scale_x = o.scale_x, g_c->ocean_offset_x = o.offset_x, g_c->ocean_scale_z = o.scale_z, g_c->ocean_offset_z = o.offset_z;
    wm::CullOffsets(g_layout, &g_c->cull_offset_x, &g_c->cull_offset_z);
    g_c->reflection = wm::ReflectionScale(g_layout);
    g_c->global_origin_x = g_layout.origin_x, g_c->global_origin_z = g_layout.origin_z, g_c->global_scale = wm::GlobalScale(g_layout);
    const wm::Pda p = wm::PdaScale(g_layout.pda_size);
    g_c->pda_world_to_map = p.world_to_map, g_c->pda_half_world = p.half_world, g_c->pda_inv_half_world = p.inv_half_world;
    g_c->pda_max_zoom = p.max_zoom;
    g_c->edge_kill = wm::EdgeKill(g_layout), g_c->edge_warn = wm::EdgeWarn(g_layout);
}

// Applies what CheckProbes accepted; false = part-way.
bool ApplyProbes() {
    bool ok = true;
    for (const Repoint& r : g_repoints) {
        const bool done = ApplyRepoint(r);
        g_repointed += done;
        ok &= done;
    }
    if (g_layout.pda_size) {
        const wm::Pda p = wm::PdaScale(g_layout.pda_size);
        ok &= WriteCode(Code(wsites::kPdaSnapTableVa), p.snaps, sizeof p.snaps);  // .data
    }
    if (g_layout.pda_free_pan) ok &= WriteCode(Code(wsites::kPdaClampJumpVa), "\xeb", 1);
    if (g_layout.navmesh) {
        g_nav = wm::Nav(g_layout);
        g_nav_game.box_dist_sq = reinterpret_cast<decltype(g_nav_game.box_dist_sq)>(ExeAddress(wsites::kAaBoxDistSqVa));
        // through whatever UpdateTileSelection's own call reaches now: nav_probe's trace hook sits there (installed before this feature)
        const uint8_t* destroy_call = Code(wsites::kNavDestroyCallVa);
        g_nav_game.destroy_mesh = reinterpret_cast<decltype(g_nav_game.destroy_mesh)>(
            destroy_call[0] == 0xE8 ? wm::RipTarget(reinterpret_cast<uintptr_t>(destroy_call), destroy_call, 5)
                                    : ExeAddress(wsites::kNavDestroyMeshVa));
        g_nav_game.swap_tiles = reinterpret_cast<decltype(g_nav_game.swap_tiles)>(ExeAddress(wsites::kNavSwapTileVa));
        g_nav_game.cancel = reinterpret_cast<decltype(g_nav_game.cancel)>(ExeAddress(wsites::kNavCancelVa));
        g_nav_game.begin_queue_load = reinterpret_cast<decltype(g_nav_game.begin_queue_load)>(ExeAddress(wsites::kNavBeginQueueVa));
        g_nav_game.camera_root = reinterpret_cast<const uint8_t* const*>(ExeAddress(wsites::kNavCameraVa));
        g_nav_game.hysteresis = *reinterpret_cast<const float*>(ExeAddress(wsites::kNavHysteresisVa));
        ok &= RedirectCall(wsites::kNavSelectCallVa, wsites::kNavSelectVa, reinterpret_cast<void*>(&NavSelectHook),
                           reinterpret_cast<void**>(&g_nav_select)) &&
              RedirectCall(wsites::kNavFormatCallVa, wsites::kNavFormatVa, reinterpret_cast<void*>(&NavFormatHook),
                           reinterpret_cast<void**>(&g_nav_format));
    }
    if (g_layout.tess_edge > 0.0f) {
        const float shipped = 20.0f;
        ok &= PatchBytes(wsites::kTessEdgeImmediateVa, &shipped, &g_layout.tess_edge, sizeof shipped);
        LOG("world_size: terrain edge tessellation factor 20 -> %g", g_layout.tess_edge);
    }
    if (g_layout.missing_patches) {
        g_patch_game.file_size = reinterpret_cast<decltype(g_patch_game.file_size)>(ExeAddress(wsites::kStreamerFileSizeVa));
        g_patch_game.format = reinterpret_cast<const char*>(ExeAddress(wsites::kPatchNameFormatVa));
        ok &= RedirectCall(wsites::kPatchLoadCallVa, wsites::kPatchLoadVa, reinterpret_cast<void*>(&PatchLoadHook),
                           reinterpret_cast<void**>(&g_patch_game.load));
    }
    if (g_families)
        ok &= RedirectCall(wsites::kCreateVertexCallVa, wsites::kCreateVertexVa, reinterpret_cast<void*>(&CreateVsHook),
                           reinterpret_cast<void**>(&g_create_vs)) &&
              RedirectCall(wsites::kCreatePixelCallVa, wsites::kCreatePixelVa, reinterpret_cast<void*>(&CreatePsHook),
                           reinterpret_cast<void**>(&g_create_ps)) &&
              RedirectCall(wsites::kCreateDomainCallVa, wsites::kCreateDomainVa, reinterpret_cast<void*>(&CreateDsHook),
                           reinterpret_cast<void**>(&g_create_ds));
    return ok;
}

}  // namespace

void Install() {
    const std::wstring ini = IniPath();
    if (ini.empty() || !GetPrivateProfileIntW(L"world_size", L"enabled", 0, ini.c_str())) {
        LOG("world_size: off (boot-time: [world_size] enabled=1 + restart)");
        return;
    }
    ReadLayout(ini);
    LOG("world_size: size %d, origin %.1f, %.1f, table %d, mask_shaders %d; P2-P4: navmesh %d, ocean %d (mask window %.0f, %.0f), "
        "global_height %d, horizon %d, tile_mask_shaders %d, pda_size %d, pda_free_pan %d, edge %d, missing_patches %d",
        g_layout.size, g_layout.origin_x, g_layout.origin_z, g_layout.table, g_layout.mask_shaders ? 1 : 0, g_layout.navmesh,
        g_layout.ocean, g_layout.ocean_mask_x, g_layout.ocean_mask_z, g_layout.global_height, g_layout.horizon,
        g_layout.tile_mask_shaders, g_layout.pda_size, g_layout.pda_free_pan, g_layout.edge, g_layout.missing_patches);
    if (const std::string err = wm::Check(g_layout); !err.empty()) {
        LOG("world_size: NOT installed: %s", err.c_str());
        return;
    }
    if (!ExeIsKnownBuild()) {
        LOG("world_size: NOT installed: unknown JustCause3.exe build");
        return;
    }
    // Check every site before changing any, so the feature is all or nothing.
    bool sites = CallTargets(wm::kLandscapeCreateCall) & CallTargets(wm::kPatchSystemCreateCall) &
                 CallTargets(wm::kStreamSystemCreateCall) & (!g_layout.mask_shaders || CallTargets(wm::kCreateHullCall)) &
                 (!ComputeOriginNeeded() || CallTargets(wm::kCreateComputeCall));
    if (g_layout.table)
        for (const BytePatch& p : g_patches)
            if (!BytesMatch(*p.site)) {
                LOG("world_size: unexpected bytes at 0x%llx (%s)", static_cast<unsigned long long>(p.site->va), p.site->what);
                sites = false;
            }
    g_families = (g_layout.tile_mask_shaders ? wsh::kTileMask : 0) | (g_layout.ocean ? wsh::kWater : 0) |
                 (g_layout.horizon ? wsh::kHorizon : 0);
    g_c = static_cast<Constants*>(static_cast<void*>(AllocTableNear(ExeAddress(0x140e00000), 4096)));
    if (!g_c) {
        LOG("world_size: NOT installed: no memory within rel32 reach of the exe for the P2-P4 constants");
        return;
    }
    SetConstants();
    sites = CheckProbes() && sites;
    if (!sites) {
        LOG("world_size: NOT installed: the call sites or code bytes differ from the traced build");
        return;
    }

    if (g_layout.table) {
        const size_t n = static_cast<size_t>(g_layout.table);
        g_table = AllocTableNear(ExeAddress(wm::kStoreSites[1].va), n * n * sizeof(void*));
        if (!g_table) {
            LOG("world_size: NOT installed: no memory within rel32 reach of the exe for a %zu x %zu table", n, n);
            return;
        }
        g_n = g_layout.table;
        for (int i = 0; i < 4; i += 2) {
            wm::ShlRcx(wm::Log2(g_n), g_patches[i].replacement);
            wm::LeaRaxRip(ExeAddress(g_patches[i + 1].site->va), reinterpret_cast<uintptr_t>(g_table), g_patches[i + 1].replacement);
        }
        wm::JmpAbs(reinterpret_cast<uintptr_t>(&GetPatchHook), g_patches[4].replacement);
        wm::JmpAbs(reinterpret_cast<uintptr_t>(&GetPatchesHook), g_patches[5].replacement);
        g_reader.landscape = reinterpret_cast<void* const*>(ExeAddress(wm::kLandscapeManager));
        g_reader.world_ctx = reinterpret_cast<wm::WorldCtxFn>(ExeAddress(wm::kWorldCtxVa));
        g_reader.from_world = reinterpret_cast<wm::FromWorldFn>(ExeAddress(wm::kFromWorldVa));
        g_reader.margin = *reinterpret_cast<const float*>(ExeAddress(wm::kMarginVa));
        g_reader.table = g_table;
        g_reader.n = g_n;
    }

    bool ok = Redirect(wm::kLandscapeCreateCall, &LandscapeCreateHook, &g_landscape_create) &&
              Redirect(wm::kPatchSystemCreateCall, &PatchSystemCreateHook, &g_patch_system_create) &&
              Redirect(wm::kStreamSystemCreateCall, &StreamSystemCreateHook, &g_stream_system_create) &&
              (!g_layout.mask_shaders || Redirect(wm::kCreateHullCall, &CreateHullHook, &g_create_hull)) &&
              (!ComputeOriginNeeded() || Redirect(wm::kCreateComputeCall, &CreateCsHook, &g_create_cs));
    if (ok && g_layout.table)
        for (const BytePatch& p : g_patches) ok = PatchBytes(p.site->va, p.site->expected, p.replacement, p.site->size) && ok;
    if (ok) ok = ApplyProbes();
    g_active = ok;
    if (!ok) {
        LOG("world_size: INSTALL FAILED part-way (see code_patch lines above); the game will misbehave, disable [world_size]");
        return;
    }
    if (g_layout.table)
        LOG("world_size: active; LOD 9 collision table %d x %d at %p (game's 64 x 64 at 0x%llx unused), query margin %.1f", g_n, g_n,
            static_cast<void*>(g_table), static_cast<unsigned long long>(ExeAddress(wm::kGameTable)), g_reader.margin);
    else
        LOG("world_size: active with the game's 64 x 64 collision table (table=0, probe P0: no collision lookups outside the old "
            "square; unsafe for patches with z * 64 + x >= 4096)");
    if (g_layout.navmesh)
        LOG("world_size: navmesh tiles %d x %d of 512 m from %.0f, %.0f (id = Z * %d + X, files ai/tiles/X_Z.navmeshc)", g_nav.n,
            g_nav.n, g_nav.origin_x, g_nav.origin_z, g_nav.n);
    if (g_layout.ocean)
        LOG("world_size: ocean maps over the world (scalers x %g + %g, z %g + %g), cull mask window from %.0f, %.0f (64 m cells), "
            "reflection plane %.0f", g_c->ocean_scale_x, g_c->ocean_offset_x, g_c->ocean_scale_z, g_c->ocean_offset_z,
            g_layout.ocean_mask_x, g_layout.ocean_mask_z, g_c->reflection);
    if (g_layout.global_height)
        LOG("world_size: global heightfield 512 x 512 from %.0f, %.0f, %.1f m per cell", g_c->global_origin_x, g_c->global_origin_z,
            1.0f / g_c->global_scale);
    if (g_layout.pda_size) {
        const float* z = wm::PdaScale(g_layout.pda_size).snaps;
        LOG("world_size: PDA image %d m centred on 0: world -> map x %g, max zoom %.1f, snaps %.2f %.2f %.2f %.2f %.2f %.2f %.2f",
            g_layout.pda_size, g_c->pda_world_to_map, g_c->pda_max_zoom, z[0], z[1], z[2], z[3], z[4], z[5], z[6]);
    }
    if (g_layout.pda_free_pan) LOG("world_size: PDA pan clamp off");
    if (g_layout.edge) LOG("world_size: world edge: death past %.0f, warning from %.0f", g_c->edge_kill, g_c->edge_warn);
    if (g_layout.missing_patches) LOG("world_size: missing patch files are answered without a streamer request");
    if (!g_repoints.empty()) LOG("world_size: %d operands re-pointed to DLL constants at %p", g_repointed, static_cast<void*>(g_c));
}

std::string Status() {
    if (!g_active) return "world_size: off";
    char buf[720];
    snprintf(buf, sizeof buf,
             "world_size: size %d, origin %.1f %.1f (vanilla would be %.1f %.1f), jc3.world %u x %u, landscape creates %d, "
             "table %d x %d %s, hull shaders %d (mask re-mapped %d), compute shaders origin re-mapped %d",
             g_layout.size, g_layout.origin_x, g_layout.origin_z, g_vanilla_origin[0], g_vanilla_origin[1], g_data_size[0],
             g_data_size[1], g_creates.load(), g_n, g_n, g_table ? "(DLL)" : "(game)", g_hulls.load(), g_hulls_patched.load(),
             g_cs_patched.load());
    const size_t used = strlen(buf);
    snprintf(buf + used, sizeof buf - used,
             "; navmesh %s (selections %d, files %d, last tile %d), shaders re-mapped tile mask %d / water %d / horizon %d (%d "
             "instructions, %d skipped), %d operands re-pointed%s, patch requests %d (missing, answered here: %d)",
             g_layout.navmesh ? "on" : "off", g_nav_selects.load(), g_nav_names.load(), g_nav_last.load(), g_uv_shaders[0].load(),
             g_uv_shaders[1].load(), g_uv_shaders[2].load(), g_uv_instr.load(), g_uv_skipped.load(), g_repointed,
             g_layout.pda_free_pan ? ", PDA pan clamp off" : "", g_patch_requests.load(), g_patch_missing.load());
    return buf;
}

int NavTilesPerSide() { return g_active && g_layout.navmesh ? g_nav.n : 64; }

Square WorldSquare() {
    return g_active ? Square{g_layout.origin_x, g_layout.origin_z, g_layout.size} : Square{};
}

float PdaWorldToMap() { return g_active && g_layout.pda_size ? g_c->pda_world_to_map : 1.0f / 32.0f; }

void** PhysicsTable(int* n) {
    if (g_table) {
        *n = g_n;
        return g_table;
    }
    *n = wm::kVanillaTable;
    return reinterpret_cast<void**>(ExeAddress(wm::kGameTable));
}

}  // namespace jc3mod::features::world_size
