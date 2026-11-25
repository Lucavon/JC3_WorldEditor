#pragma once

// Pure pieces of RL-9 live junction models (build/reports/rl9-junction.md §1-§3, §5-§8; contract build/rl9/contract.md).
// A junction model (CJunctionObject: a flat skinned road model with one 6-bone chain per arm, docs/research/R5_junctions.md) is
// re-posed in place when the roads at its node move: its world matrix through its own placement call (CJunctionObject::InitTransform,
// vtable +0x90, what the location loader calls) and its bone matrices written into the palette buffer the engine's frame protocol
// gives the game thread (the one CLightweightAnimatedObject::UpdateSkinning and CRBIInfo::SetNextMatrixPalette write): buffer
// (frame & 1) in game frame `frame`, the other buffer in the first frame of the other parity. No object is created or destroyed.
// Here: the retail layout (final PDB + the exe), the junction CRC, the two-buffer schedule, the RLP1 "junctions" reader (the header
// through live_roads_math::Rlp1Body), the stream-in rule (kept_rule, shared with live roads and live terrain). The engine part is in
// features/live_roads.cpp (`rl set` applies a piece file's junctions, RL-1's registry keeps them). No game, no Windows; tested by
// mod/tests/rl_test.cpp.

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#include "features/kept_rule.h"
#include "features/live_roads_math.h"
#include "features/live_terrain_apply_math.h"
#include "features/live_terrain_math.h"
#include "features/pick_math.h"

namespace jc3mod::live_junctions_math {

namespace am = jc3mod::live_terrain_apply_math;
namespace lm = jc3mod::live_terrain_math;
namespace rm = jc3mod::live_roads_math;

// --- retail layout (V: final PDB `pdb_types.py JustCause3_final.pdb`, decompiles ghidra-projects/out/rl9_a.c .. rl9_e.c) ---------
constexpr uintptr_t kJunctionVtable = 0x14249b0d8;   // CJunctionObject::`vftable' (slot +0x20 Init 0x140d4bda0, +0x30 SetProperties ...)
constexpr size_t kVtInitTransform = 0x90;
constexpr uintptr_t kJunctionInitTransform = 0x140d4be50;  // memcpy(this + 0x110, m, 64); CModelInstance::InitMatrix(+0x150, +0x110)
// CJunctionObject (0x1a0): CGameObject 0xc8, m_LocalTransform +0xc8, m_SkinnedPhysics (SSkinnedPhysicsObject 0x90) +0x108 =
// m_PhysicsResource +0x108, m_WorldTransform +0x110, m_Model (CModelInstance*, unique_ptr with deleter) +0x150, m_SkinningPalette
// (boost::shared_ptr<CSkinningPaletteData>: px +0x160, count +0x168), m_PfxInstance +0x170; m_NeedToReactivate +0x198.
constexpr size_t kJoWorld = 0x110, kJoModel = 0x150, kJoPalette = 0x160, kJoPaletteCount = 0x168, kJoPfx = 0x170;
// NGraphicsEngine::CSkinningPaletteData (0x50 + data, CSkinningPaletteData::Create 0x140100ef0): Palette[2] (CMatrix3x4f*) +0 / +8,
// m_JointCount (u16) +0x48; Palette[0] = this + 0x50, Palette[1] = this + 0x50 + 0x30 n. A CMatrix3x4f = 12 floats row-major [R | t],
// the `_baked_skinning` layout (SSkinnedPhysicsObject::SetProperties memcpy's 0x30 bytes per bone into both buffers).
constexpr size_t kPdPalette0 = 0x00, kPdPalette1 = 0x08, kPdJoints = 0x48, kPdHeader = 0x50;
// NModelSystem::CModelInstance: flags +0x0c (CModelInstanceManager::ShowModelInstance sets 0x11, HideModelInstance clears it), world
// AABB min +0x30 / max +0x3c, CRBIInfo +0x50 (its first qword: CSkinningPaletteImp* | 1, two shared_ptr slots +0x00 / +0x10 that
// CRenderBlockRoadJunction::Draw reads as slot[RenderFrameNo & 1]->Palette[RenderFrameNo & 1]).
constexpr size_t kMiFlags = 0x0c, kMiAabb = 0x30, kMiRbi = 0x50, kImpSlot0 = 0x00, kImpSlot1 = 0x10;
constexpr uint32_t kMiShownBits = 0x11;
// Frame counters (CGraphicsEngine::Draw 0x1400f4170, the only writer: after waiting for the draw thread, draw frame = game frame,
// game frame += 1; CRenderPass::SetupRenderContext stores the draw frame as RenderContext::m_RenderFrameNo +0x448).
constexpr uintptr_t kGameFrame = 0x142d3a6ac, kDrawFrame = 0x142d3a6b0;
constexpr uintptr_t kModelInstanceManager = 0x142f16f18;  // CModelInstanceManager*
constexpr uintptr_t kShowModelInstance = 0x1404db4e0, kHideModelInstance = 0x1404db510;

constexpr uint32_t kMaxBones = 64;           // vanilla junctions: 19 (T), 25 (X)
constexpr size_t kBoneFloats = 12, kBoneBytes = 48;
constexpr size_t kMaxJunctions = 1024;

// --- the junction CRC (contract addition, both sides) -------------------------------------------------------------------------
// zlib CRC-32 over `world` (16 x f32, CJunctionObject +0x110) followed by the palette (12 x f32 per bone, `_baked_skinning`).
inline uint32_t JunctionCrc(const float world[16], const float* palette, uint32_t bones) {
    return lm::Crc32(lm::Crc32(0, world, 64), palette, static_cast<size_t>(bones) * kBoneBytes);
}

// --- the two-buffer schedule ----------------------------------------------------------------------------------------------------
// In game frame F the draw thread draws frame F - 1 from buffer (F - 1) & 1: the game thread may write buffer F & 1 (the engine's own
// skinning writers do). The other buffer is free in the first later frame of the other parity (F + 1 when every frame runs the tick).
inline int WriteBuffer(uint32_t game_frame) { return static_cast<int>(game_frame & 1u); }
inline bool SecondDue(uint32_t first_frame, uint32_t now) { return ((first_frame ^ now) & 1u) != 0; }

// --- the RLP1 "junctions" array (rl9-junction.md §3.1) -------------------------------------------------------------------------
struct Junction {
    std::string oid_text;
    uint64_t oid = 0;  // pick_math::ParseOid: objectid48 (the installed object's id)
    std::string name, loc, model;
    bool show = true;              // false: the build would have no model at this node any more: hide it
    float world[16] = {};          // with show: the .blo `world` (rows = basis, row 3 = origin)
    std::vector<float> palette;    // with show: 12 floats per bone
    bool has_file_crc = false;
    uint32_t file_crc = 0;         // the installed node's CRC (null when the file has no such object)

    uint32_t Bones() const { return static_cast<uint32_t>(palette.size() / kBoneFloats); }
    uint32_t Crc() const { return JunctionCrc(world, palette.data(), Bones()); }
};

struct Junctions {
    long long stroke = 0;
    std::vector<Junction> items;
};

// The file's junction entries (none when it has no "junctions" key). Any fault refuses the whole file; per-junction game refusals
// (not_loaded, not_junction, bone_count, fault) are the apply's.
inline bool ParseJunctions(const std::vector<uint8_t>& file, Junctions* out, std::string* err) {
    *out = Junctions{};
    am::Json j;
    const uint8_t* data = nullptr;
    uint64_t blob = 0;
    if (!rm::Rlp1Body(file, &j, &data, &blob, err)) return false;
    long long v = 0;
    if (const am::Json* s = j.Get("stroke")) {
        if (!am::Int(s, -(1ll << 52), 1ll << 52, &v)) return *err = "RLP1: stroke is not an integer", false;
        out->stroke = v;
    }
    const am::Json* js = j.Get("junctions");
    if (!js || js->kind == am::Json::kNull) return true;
    if (js->kind != am::Json::kArr) return *err = "RLP1: junctions is not an array", false;
    if (js->arr.size() > kMaxJunctions) return *err = "RLP1: more than " + std::to_string(kMaxJunctions) + " junctions", false;
    for (size_t k = 0; k < js->arr.size(); ++k) {
        const am::Json& e = js->arr[k];
        std::string at = "RLP1: junction " + std::to_string(k);
        if (e.kind != am::Json::kObj) return *err = at + " is not an object", false;
        Junction q;
        const am::Json* oid = e.Get("oid");
        if (!oid || oid->kind != am::Json::kStr || !pick_math::ParseOid(oid->str.c_str(), &q.oid) || oid->str.find(':') != std::string::npos)
            return *err = at + ": oid is not a hex object id", false;
        q.oid_text = oid->str;
        at += " (oid " + q.oid_text + ")";
        for (const Junction& o : out->items)
            if (o.oid == q.oid) return *err = at + ": oid twice in one file", false;
        if (!rm::detail::Text(e.Get("name"), &q.name) || !rm::detail::Text(e.Get("loc"), &q.loc) || !rm::detail::Text(e.Get("model"), &q.model))
            return *err = at + ": name / loc / model are not strings", false;
        if (const am::Json* sh = e.Get("show")) {
            if (sh->kind != am::Json::kBool) return *err = at + ": show is not true / false", false;
            q.show = sh->b;
        }
        if (q.show) {
            if (!rm::detail::Floats(e.Get("world"), 16, q.world)) return *err = at + ": world is not 16 finite numbers", false;
            uint64_t off = 0;
            uint32_t n = 0;
            std::string why;
            if (!rm::detail::Span(e.Get("palette"), kBoneBytes, blob, &off, &n, &why)) return *err = at + ": palette: " + why, false;
            if (n == 0 || n > kMaxBones) return *err = at + ": palette has " + std::to_string(n) + " bones (1.." + std::to_string(kMaxBones) + ")", false;
            if (!rm::detail::Finite(data + off, kBoneFloats * n)) return *err = at + ": palette has a value that is not finite", false;
            q.palette.resize(kBoneFloats * n);
            memcpy(q.palette.data(), data + off, kBoneBytes * n);
        }
        const am::Json* fc = e.Get("file_crc");
        if (!fc) return *err = at + ": file_crc missing (null when the file has no such object)", false;
        if (fc->kind != am::Json::kNull) {
            if (!am::Crc(*fc, &q.file_crc)) return *err = at + ": file_crc is not a CRC-32", false;
            q.has_file_crc = true;
        }
        out->items.push_back(std::move(q));
    }
    return true;
}

// --- the stream-in rule (kept_rule::Decide, the one live roads and live terrain use) ----------------------------------------------
// A kept junction edit is a pose (world + palette: its CRC) or a hide (the pose stays the file's, the model hidden). `live` = the CRC
// of what the object holds, `hidden` = its model is hidden, `fresh` = another instance than the one the edit was applied to.
inline kept_rule::Keep Classify(bool show, uint32_t kept, bool file_known, uint32_t file, uint32_t live, bool hidden, bool fresh) {
    const bool is_kept = show ? (!hidden && live == kept) : (hidden && live == kept);
    const bool is_file = !hidden && live == file;
    return kept_rule::Decide(is_kept, file_known, is_file, fresh);
}

}  // namespace jc3mod::live_junctions_math
