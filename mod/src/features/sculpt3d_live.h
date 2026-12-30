#pragma once
// S3D-ENG: live swap of a loaded terrain patch's mesh with a new topology (docs/research/S3_sculpt3d_engine.md, docs/sculpt3d.md).
//
// The in-game sculpt tool (sculpt3d_tool, S3D-G) hands over the COMPLETE new control mesh of one loaded LOD 9 (or LOD 10) patch: any
// orientable triangle mesh (tunnels through hills, overhangs, ceilings, several sheets, floating pieces). This feature turns it into the
// engine's patch arrays (Rust crate patchmesh, the same conversion the build bakes with) and swaps it into the running game: a new
// STerrainStreamPatchDataInternal with its own GPU resources replaces the patch's (render, vegetation sampler and sampling all read the
// patch's data pointer), and the LOD 9 collision bodies are rebuilt from a new packfile on the game thread between physics steps. The
// old data, GPU resources and packfile are released a few frames later (old bodies may still be queried meanwhile).
//
// Mesh rules (S3_sculpt3d_engine.md §1; refused with a reason otherwise):
//   - outward winding (counter-clockwise seen from outside; collision is solid BEHIND each face, render is single-sided);
//   - watertight: an edge shared by two faces uses the same two vertex indices (no T-junctions);
//   - quad-dominant: `quads` (4 vertices, a planar-ish quad) become one atlas tile each; leftover `tris` are paired or made fan quads;
//   - at most 8192 quads per LOD 9 patch after conversion (kept quads included), no zero-area triangle;
//   - world coordinates; patch-local X/Z within -128..896 m (LOD 9) of the patch origin; rim vertices bit-identical with the neighbour's.
//
// Threads: Submit / SubmitBatch / Status / ReadPatch are callable from any thread. The swap runs on the patch-system hook (render + data,
// patch job idle) and at game_jobs::kPostSim (collision bodies). Gate: [sculpt3d_live] enabled (ships 0).
#include <cstdint>
#include <memory>
#include <string>
#include <vector>

namespace jc3mod::features::sculpt3d_live {

// One patch's new mesh. Pointers are read during Submit only (the mesh is copied).
struct PatchMesh {
    int lod = 9, px = 0, pz = 0;           // patch indices as in the file name (LOD 9: 512 m patches)
    const float* pos = nullptr;            // nverts * 3, world X Y Z (m)
    const float* nrm = nullptr;            // nverts * 3, unit outward normal (also the displacement direction); null = from faces
    const uint32_t* mat = nullptr;         // nverts, terrain material index (builder numbering); null = keep the patch's dominant one
    uint32_t nverts = 0;
    const uint32_t* quads = nullptr;       // nquads * 4, CCW seen from outside
    uint32_t nquads = 0;
    const uint32_t* tris = nullptr;        // ntris * 3, CCW seen from outside (leftovers that are not part of a quad)
    uint32_t ntris = 0;
    const uint32_t* keep_quads = nullptr;  // quads of the patch as loaded now to keep verbatim (tile, displacement, material); their
    uint32_t nkeep = 0;                    //   rim vertices must appear in pos[] with identical positions (new faces meet them there)
    // Live == baked texels (optional, all from the kernel's preview: s3d_preview_read_dirs / s3d_preview_read): per quad the bake's atlas tile
    // (3 / 5 / 9 / 17) and 1 = a sculpt quad, nrm = the mesher's directions, and the kernel's texel solve (s3d_solve_texels, user = its volume).
    // The sculpt quads' texels are then solved as the build's writer solves them (jc3_core::solid::solve). The solve runs once, inside Submit
    // on the submitting thread (the volume's owner); later re-conversions of the patch reuse its result.
    using SolveFn = int32_t (*)(void* user, uint64_t n, uint64_t nquads, const uint64_t* off, const double* b, const double* dv, double* d, double* nrm, double* res);
    const uint8_t* quad_tiles = nullptr;   // nquads, or null
    const uint8_t* quad_solid = nullptr;   // nquads, or null
    SolveFn solve = nullptr;
    void* solve_user = nullptr;
    // The ground quads' texels (the kernel's s3d_ground_texels, user = solve_user): every quad that is not a sculpt quad gets the bake's
    // height-field displacement and normals (an adaptive control mesh lies metres off the ground between its vertices). Null: displacement 0.
    using GroundFn = int32_t (*)(void* user, uint32_t op, uint64_t n, uint64_t ntiles, const uint64_t* tile_off, double ox, double oz, const double* a,
                                 const double* b, double* out);
    GroundFn ground = nullptr;
    // The file's material texels (per MaterialDuplex texel world x, z; world y, normal y; its word): each material texel of the new mesh takes the
    // word of the one most like it (near it, at its height, as steep; a cliff only a cliff's), so a swapped patch keeps the ground's look (without
    // them: one material per control vertex, which draws squares). bare: per vertex sm::kRoofed / kSteep = its `mat` is the rock wanted under a
    // ceiling / on a steep face the file has no like of. Null = none.
    const double* old_xz = nullptr;
    const double* old_yn = nullptr;
    const uint32_t* old_word = nullptr;
    uint64_t n_old = 0;
    const uint8_t* bare = nullptr;
};

using SwapTicket = uint64_t;  // 0 = refused at submit

enum class SwapState { kUnknown, kQueued, kRender, kCollision, kDone, kRefused };

struct SwapStatus {
    SwapState state = SwapState::kUnknown;
    std::string why;            // refused: the reason
    double ms_convert = 0;      // mesh -> engine arrays (+ packfile), on the submitting thread
    double ms_render = 0;       // patch-system hook work
    double ms_collision = 0;    // kPostSim work
    uint32_t quads = 0, triangles = 0, vertices = 0;
};

// Takes the material tables of a build's preview.json (`projections`) for every later conversion: a live patch then keeps at most 4 materials per texel
// cell, as the build's patches do. False + *err when the file or the converter cannot be read; a file without them changes nothing.
bool LoadPreview(const std::string& path, std::string* err);

// Converts and queues one patch swap. Returns 0 with *err on a refusal (rules above, patch not loaded, gate off).
SwapTicket Submit(const PatchMesh& mesh, std::string* err);

// Several patches of one brush tick: all of them are swapped in the same frame or none is (seams never show half-edited).
SwapTicket SubmitBatch(const std::vector<PatchMesh>& meshes, std::string* err);

SwapStatus Status(SwapTicket t);

// The current control mesh of a loaded patch, as a stroke's starting point (positions world, normals = vertex directions, quads as
// the engine holds them; fan quads with more than 2 triangles come out as tris). False + *err when it is not loaded.
struct SolveMemo;
struct OwnedPatchMesh {
    int lod = 9, px = 0, pz = 0;
    std::vector<float> pos, nrm;
    std::vector<uint32_t> mat, quads, tris;
    std::vector<uint8_t> quad_tiles, quad_solid;
    std::shared_ptr<SolveMemo> solve;  // the texel solve's result (see PatchMesh::solve), null = none
    std::shared_ptr<const std::vector<double>> old_xz, old_yn;  // PatchMesh::old_xz / old_yn / old_word (shared with the patch's capture), null = none
    std::shared_ptr<const std::vector<uint32_t>> old_word;
    std::vector<uint8_t> bare;
};
bool ReadPatch(int lod, int px, int pz, OwnedPatchMesh* out, std::string* err);

// Does the game show (or keep, for its next stream-in) a mesh from Submit for the patch, and not its file or a finished patch (`s3d bake`)?
bool ShowsLiveMesh(int lod, int px, int pz);

// ... or a mesh from Submit or a finished patch, and not its file?
bool ShowsSwap(int lod, int px, int pz);

// Pipe / editor link: `s3d swap FILE` (an S3M1 mesh file, tools/re/s3d_mesh.py), `s3d status [TICKET]`, `s3d read LOD PX PZ FILE`,
// `s3d revert LOD PX PZ` (re-stream the patch from its file), `s3d stats`.
std::string Handle(const std::vector<std::string>& args);
// True for the `s3d` subcommands above (swap, status, read, revert, stats, origin); the rest of `s3d` is sculpt3d_tool's.
bool Handles(const std::vector<std::string>& args);

// Hooks (called by hot_reload's patch-system hook and game_jobs kPostSim). Cheap when nothing is queued.
void OnPatchSystemUpdate(void* patch_system);
void Install();

}  // namespace jc3mod::features::sculpt3d_live
