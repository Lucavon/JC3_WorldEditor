// Code sites of world_size's probes P2-P4 (docs/research/WS_world_scale.md §5b), shared with tests/ws_test.cpp. Retail VAs, traced
// with JustCause3_final.pdb (build/reports/ws-p2p4.md). The operand tables were generated from the exe: every rip-relative operand
// of the named functions that reads the constant (disp32 = the instruction's last 4 bytes, checked); world_size re-points each one
// to a DLL constant instead of writing the constant itself, because the .rdata constants are shared with unrelated code.
#pragma once

#include <cstddef>
#include <cstdint>

namespace jc3mod::world_size_sites {

// A rip-relative operand: the instruction at `va` (`len` bytes, disp32 at va + len - 4) reads [target].
struct Operand {
    uintptr_t va;
    uint8_t len;
    uintptr_t target;
};

// --- P2 navmesh (CNavMeshStreamer) -------------------------------------------------------------------------------------------

// The only caller of CNavMeshStreamer::UpdateTileSelection 0x14067d6a0 (the queue fill): CAiPathfinder2::DoWork.
constexpr uintptr_t kNavSelectCallVa = 0x1406834bb, kNavSelectVa = 0x14067d6a0;
// BeginQueueLoad 0x140671670 -> FormatString<256>::FormatString<256>(buf, "ai/tiles/%d_%d.navmeshc", id & 63, id >> 6).
constexpr uintptr_t kNavFormatCallVa = 0x140671709, kNavFormatVa = 0x140179d90, kNavFormatStringVa = 0x1423a8e28;
constexpr uintptr_t kNavDestroyCallVa = 0x14067d90d;  // UpdateTileSelection -> DestroyMesh (nav_probe's trace hook sits on this call)
constexpr uintptr_t kNavMinDistVa = 0x140646090;    // GetMinTileDistSq (only caller: UpdateTileSelection)
constexpr uintptr_t kNavBeginQueueVa = 0x140671670;  // BeginQueueLoad
constexpr uintptr_t kNavDestroyMeshVa = 0x140661c20;  // CHavokAiWorld::DestroyMesh(world, STile*)
constexpr uintptr_t kNavSwapTileVa = 0x14066c5a0;     // std::swap<CNavMeshStreamer::STile>
constexpr uintptr_t kNavCancelVa = 0x141187500;       // streamer: cancel request (ecx = id)
constexpr uintptr_t kAaBoxDistSqVa = 0x140029bb0;     // CAABox::GetSquaredDistance(box, point)
constexpr uintptr_t kNavCameraVa = 0x142ed0e20;       // [..] + 0x5c0 -> camera, position at +0x104
constexpr uintptr_t kNavHysteresisVa = 0x142d606cc;   // 16.0f: a new centre tile counts after 16 m (squared)
constexpr uintptr_t kNavMapMinVa = 0x142d5f3b8, kNavMapMaxVa = 0x142d5f3bc;  // MapMinF / MapMaxF (.data, this module's copy)

// --- P3 ocean + global maps --------------------------------------------------------------------------------------------------

// CNvWaterHighEndRenderBlock::GetWaterWorksScaler 0x1403389a0 / GetGerstnerScaler 0x140338850: texel = (x * s + 0.5) * 1023 on the
// 1024² CPU maps (+0xbf97 / +0x10bf98 in the render block, only these two read them).
constexpr Operand kOceanScaleX[] = {
    {0x14033887f, 8, 0x1423087f0},  // GetGerstnerScaler: mulss xmm5 (1/32768)
    {0x1403389d4, 8, 0x1423087f0},  // GetWaterWorksScaler: mulss xmm5
};
constexpr Operand kOceanScaleZ[] = {
    {0x140338887, 8, 0x14235cd48},  // GetGerstnerScaler: mulss xmm6 (-1/32768: north-up)
    {0x1403389dc, 8, 0x14235cd48},  // GetWaterWorksScaler: mulss xmm6
};
constexpr Operand kOceanOffsetX[] = {
    {0x14033888f, 8, 0x1422fe254},  // GetGerstnerScaler: addss xmm5 (0.5)
    {0x1403389e4, 8, 0x1422fe254},  // GetWaterWorksScaler: addss xmm5
};
constexpr Operand kOceanOffsetZ[] = {
    {0x14033889f, 8, 0x1422fe254},  // GetGerstnerScaler: addss xmm6 (0.5)
    {0x1403389f4, 8, 0x1422fe254},  // GetWaterWorksScaler: addss xmm6
};
// CNvWaterHighEndRenderBlock::UpdateCulling 0x140367230: camera cell of the 512² cull mask = (x / 16384 + 1) * 256 and
// 511 - (z / 16384 + 1) * 256 (64 m cells); the window's ranges around that cell are cell offsets, so the cell size stays.
constexpr Operand kCullOffset[] = {
    {0x140367351, 8, 0x1422bc208},  // addss xmm0, 1.0 (x)
    {0x140367376, 8, 0x1422bc208},  // addss xmm0, 1.0 (z)
};
// CTerrainMapBase::GetBilinearGlobalHeight 0x14034bf90: cell = (p - MapMinF) * scale on the 512² global heightfield.
constexpr Operand kGlobalOrigin[] = {
    {0x14034bfd2, 8, 0x142d4be60},  // subss xmm3, MapMinF (x)
    {0x14034bfda, 8, 0x142d4be60},  // subss xmm2, MapMinF (z)
};
constexpr Operand kGlobalScale[] = {
    {0x14034bfe2, 8, 0x142f156a4},  // mulss xmm3, scale (x; .bss, set once from 1/64)
    {0x14034bfea, 8, 0x142f156a4},  // mulss xmm2, scale (z)
};
// CWaterPatchManager::Init 0x14038d1b0: CRenderBlockWaterReflectionPlane transform = Scaling(32768, 1, 32768) + (0, 1024, 0).
constexpr Operand kReflectionScale[] = {
    {0x14038e071, 8, 0x14230a438},  // movss xmm1, 32768
};

// Shader creation: the only callers of Graphics::CreateVertexProgram / CreateFragmentProgram / CreateDomainProgram from the shader
// cache (ShaderCacheCreate*ProgramResource; the hull one is world_size_math's kCreateHullCall). Params {code, size, name}.
constexpr uintptr_t kCreateVertexCallVa = 0x14196a6e1, kCreateVertexVa = 0x141953320;
constexpr uintptr_t kCreatePixelCallVa = 0x14196a721, kCreatePixelVa = 0x141953470;
constexpr uintptr_t kCreateDomainCallVa = 0x14196a871, kCreateDomainVa = 0x1419537a0;

// tess_edge: CRenderBlockTypeTerrainPatch::Init sets m_TessellationFactorEdge (+0x458) once, to 20. The Near hull scales every edge's tessellation factor by
// it, and UpdateTessellatedTriangles2 (LOD 10-12 only) its threshold. The patch changes the instruction's immediate.
constexpr uintptr_t kTessEdgeInitVa = 0x14032cce0, kTessEdgeImmediateVa = 0x14032cce6;
constexpr uint8_t kTessEdgeInit[10] = {0xc7, 0x86, 0x58, 0x04, 0x00, 0x00, 0x00, 0x00, 0xa0, 0x41};  // mov dword ptr [rsi + 0x458], 20.0f

// --- P4 PDA (CCommMapUI) + world edge ----------------------------------------------------------------------------------------

// world -> map units (x 1/32: the 1,024-unit map image = 32,768 m, centred on world 0)
constexpr Operand kPdaWorldToMap[] = {
    {0x140df90d7, 8, 0x142308748},  // WorldToUiMapPosition: mulss xmm0
    {0x140df90e8, 8, 0x142308748},  // WorldToUiMapPosition: mulss xmm0
    {0x140df9301, 8, 0x142308748},  // GetMapCenterUiToCenterWorldPosition: mulss xmm2
    {0x140df9309, 8, 0x142308748},  // GetMapCenterUiToCenterWorldPosition: mulss xmm3
    {0x140df9415, 8, 0x142308748},  // AutoMoveToPlayer: mulss xmm2
    {0x140df941d, 8, 0x142308748},  // AutoMoveToPlayer: mulss xmm3
    {0x140e0fa11, 8, 0x142308748},  // WorldToUiPosition: mulss xmm1
    {0x140e0fa19, 8, 0x142308748},  // WorldToUiPosition: mulss xmm3
    {0x140e0fe04, 8, 0x142308748},  // AutoMoveToMission: mulss xmm1
    {0x140e0fe0c, 8, 0x142308748},  // AutoMoveToMission: mulss xmm2
    {0x140e1009b, 8, 0x142308748},  // AutoMoveToSettlement: mulss xmm1
    {0x140e100a3, 8, 0x142308748},  // AutoMoveToSettlement: mulss xmm2
    {0x140e10219, 8, 0x142308748},  // IsUserWaypointNear: mulss xmm3
    {0x140e10221, 8, 0x142308748},  // IsUserWaypointNear: mulss xmm1
    {0x140e10308, 8, 0x142308748},  // ShowUserWaypoint: mulss xmm5
    {0x140e10315, 8, 0x142308748},  // ShowUserWaypoint: mulss xmm6
    {0x140e25a96, 8, 0x142308748},  // WorldToUiPosition: mulss xmm1
    {0x140e25a9e, 8, 0x142308748},  // WorldToUiPosition: mulss xmm3
    {0x140e265bb, 9, 0x142308748},  // CardinalSplineToPairArray: movss xmm10
    {0x140e267f8, 9, 0x142308748},  // CardinalSplineToInnerStrokePairArray: movss xmm13
    {0x140e46c44, 8, 0x142308748},  // OnManageInput: movss xmm6
    {0x140e49053, 9, 0x142308748},  // InitCurrentSettlementChaos: movss xmm9
    {0x140e49a07, 8, 0x142308748},  // AutoMoveToProvince: mulss xmm1
    {0x140e49a0f, 8, 0x142308748},  // AutoMoveToProvince: mulss xmm2
    {0x140ea9bc4, 9, 0x142308748},  // InitPOIs: movss xmm9
    {0x140ea9e9b, 8, 0x142308748},  // InitUniqueLocations: mulss xmm6
    {0x140ea9ea8, 8, 0x142308748},  // InitUniqueLocations: mulss xmm7
    {0x140eaa562, 8, 0x142308748},  // InitResupplyPoints: movss xmm7
    {0x140ec1e09, 9, 0x142308748},  // InitMissions: movss xmm10
    {0x140edeccb, 9, 0x142308748},  // InitLocaleInfo: movss xmm8
    {0x140ef28a4, 8, 0x142308748},  // Show: movss xmm7
    {0x140ef81a8, 9, 0x142308748},  // DrawNavigatorPath: movss xmm11
};
// UI -> world: world = (UI - pan) / (zoom * 512) * 16384
constexpr Operand kPdaHalfWorld[] = {
    {0x140df913a, 8, 0x1422fe450},  // UiToWorldPosition: mulss xmm2
    {0x140df9145, 8, 0x1422fe450},  // UiToWorldPosition: mulss xmm3
    {0x140df91a7, 8, 0x1422fe450},  // UiToOnGroundWorldPosition: mulss xmm2
    {0x140df91af, 8, 0x1422fe450},  // UiToOnGroundWorldPosition: mulss xmm3
    {0x140e47857, 8, 0x1422fe450},  // OnManageInput: mulss xmm5
    {0x140e4785f, 8, 0x1422fe450},  // OnManageInput: mulss xmm6
    {0x140edecdd, 9, 0x1422fe450},  // InitLocaleInfo: movss xmm11
    {0x140ef25b6, 8, 0x1422fe450},  // UpdateUiElements: mulss xmm4
    {0x140ef25d3, 8, 0x1422fe450},  // UpdateUiElements: mulss xmm3
    {0x140f0e687, 8, 0x1422fe450},  // SetUserWaypoint: mulss xmm3
    {0x140f0e68f, 8, 0x1422fe450},  // SetUserWaypoint: mulss xmm4
};
// world radius -> zoom: 360 / (r * 512 / 16384)
constexpr Operand kPdaInvHalfWorld[] = {
    {0x140df9353, 8, 0x142331cb0},  // MapScaleFromWorldRadius: mulss xmm1
    {0x140ef2f3b, 8, 0x142331cb0},  // Show: mulss xmm0
};
// the zoom clamp 1 ... 12 (0x1424ab438 is also the +12 m height of UiToOnGroundWorldPosition / SetUserWaypoint: not those)
constexpr Operand kPdaMaxZoom[] = {
    {0x140e46e80, 7, 0x1424ab438},  // OnManageInput: comiss xmm0
    {0x140e4734b, 8, 0x1424ab438},  // OnManageInput: movss xmm0
    {0x140e473d4, 8, 0x1424ab438},  // OnManageInput: movss xmm0
};
constexpr uintptr_t kPdaSnapTableVa = 0x142d9a098;  // float[7] zoom snap points (.data): 1, 1.65, 2.2, 4, 6.5, 9.5, 12
constexpr int kPdaSnapCount = 7;
// OnManageInput: `cmp byte [rsi + 0x218], r15b; jne +0x7e` skips the pan clamp while auto-moving; jmp = never clamp.
constexpr uintptr_t kPdaClampJumpVa = 0x140e47614;

// The world edge (docs/world-edge.md): CPhysicsSystem::ShouldDieAtEdgeOrWorld 0x1402556f0 (max(|x|, |z|) > 32268: death, vehicle
// loss) and CPhysicsSystem::CalculateTrumanFactor 0x140255680 ((max(|x|, |z|) - 30268) * 2 * 0.0004, clamped: the edge warning).
// Feature world_edge swaps their first 8 bytes live ("off"); these operands are further in, so both compose.
constexpr Operand kEdgeKill[] = {{0x14025571c, 7, 0x14234e384}};  // ShouldDieAtEdgeOrWorld: comiss xmm1, 32268
constexpr Operand kEdgeWarn[] = {{0x1402556ac, 8, 0x14234e380}};  // CalculateTrumanFactor: subss xmm0, 30268

// --- missing patch files (world_size_patch.h) ------------------------------------------------------------------------------

// StreamPatch 0x141eba560 -> StreamPatchLoadResource (its only caller; return 0 = queued, 3 = try later, else PatchFailed at once).
constexpr uintptr_t kPatchLoadCallVa = 0x141eba809, kPatchLoadVa = 0x141eba380;
constexpr uintptr_t kPatchFailedVa = 0x141eb9f00, kStreamPatchVa = 0x141eba560;
constexpr uintptr_t kPatchLoadStreamerCallVa = 0x141eba40b;  // StreamPatchLoadResource -> StreamerLoadResource 0x141190d90
constexpr uintptr_t kPatchNameFormatVa = 0x1428253b8;        // "%s/patch_%02d_%02d_%02d.streampatch"
constexpr uintptr_t kStreamerFileSizeVa = 0x141186400;       // (name, u64* size): 0 = found, 2 = not found (as BeginQueueLoad uses it)
constexpr uintptr_t kStreamerVa = 0x142f44b98;               // SStreamerInstance*, StreamerFileSize's

template <class T, size_t N>
constexpr size_t Count(const T (&)[N]) {
    return N;
}

}  // namespace jc3mod::world_size_sites
