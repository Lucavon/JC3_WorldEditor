// S3D sculpt kernel: the s3d_* C ABI of jc3_sculpt3d.dll (and jc3kern.dll). Source: tools/native/crates/sculpt3d/src/capi.rs;
// documentation: docs/sculpt3d.md "Kernel". Bump S3D_ABI with any change of a struct or a signature (s3d_abi() returns it).
//
// The mod does not link the kernel (static vs dynamic CRT): load it with s3d_load() at the first use, never in DllMain.
// Codes: 0 done, 1 a panic (caught), 2 refused, 3 bad input, 4 io; the message: s3d_last_error (per thread).
// A volume and a preview are not thread-safe: one thread at a time per object.
// ABI 2: the old surface-nets mesher (s3d_mesher_*, s3d_mesh_*) is gone; s3d_patch_preview is the one mesher, and
// s3d_changed_chunks says which patches to preview again.
// s3d_ground_region (added within ABI 2; a kernel without it fails s3d_load with 2): part of the grid ground in place (live terrain
// on sculpted patches); `changed` = the box of changed samples, `stale` = a stored brick was made over them (replay the log).
// s3d_mesh_reach (added within ABI 2 in the same way): how far (m, x and z) a change of the field in a world box that reaches down to y0 (or to the
// sculpt's lowest point there now) can alter a sculpted LOD 9 patch's mesh; it grows with the rock's height over the change. Preview every sculpted patch within it
// of a stroke, else the two sides of a patch border differ. For an undo ask before and after it.
// s3d_stroke_moved (added within ABI 3 in the same way): did the stroke ended last move the surface anywhere by that many metres: 0 no, 1 yes, 2 = nothing shows, a road's
// bed (s3d_beds) lies there.
// s3d_patch_same (added within ABI 3 in the same way): 1 = s3d_patch_preview would make the mesh of the LOD 9 patch at (ox, oz) again that it made last, bit for bit (same options):
// nothing to mesh. 0 = another one, or none was made. For a volume that keeps its searches (s3d_keep_searches); costs a tenth of the mesh, nothing where the field near the patch changed.
// s3d_beds (added within ABI 3 in the same way): the roads' beds, tunnel strokes that lie over every stroke, undo and redo until the next s3d_beds / s3d_clear.
// ABI 3: s3d_solve_texels takes the quads' offsets into the texels (nquads + 1, or null); s3d_keep_searches: the mesher's searches are kept between
// two previews, so a stroke's step costs what it changed (same meshes, bit for bit).
// Limits (refused with code 2 or 3, never an abort): s3d_set_threads 0..256 (0 = all cores; it also caps s3d_patch_preview), s3d_raycast
// max_dist <= 200 km with a finite origin and dir; brush values: docs/sculpt3d.md "Limits".
//
// Coordinates: world metres, y up; the lattice is anchored at world 0 with the voxel size (sample (i, j, k) at (i, j, k) * voxel).
// Field values: signed distance in metres, > 0 in air, < 0 in rock. A brick that was never touched is the ground.
#pragma once
#include <stddef.h>
#include <stdint.h>

#define S3D_ABI 3u

#ifdef __cplusplus
extern "C" {
#endif

typedef struct s3d_volume s3d_volume;

// Tools (s3d_brush.tool). Strength: m per dab for add/dig/inflate/deflate/noise/crease(param), a fraction 0..1 for the others.
enum {
    S3D_ADD = 0,       // move the surface out along the dab normal, a step per dab
    S3D_DIG = 1,       // ... in (the opposite)
    S3D_INFLATE = 2,   // out along its own normals
    S3D_DEFLATE = 3,
    S3D_SMOOTH = 4,
    S3D_FLATTEN = 5,   // towards plane[]; flags 1 = only cut, 2 = only fill; zero normal = each dab's own plane. Whole strokes: param = the part of the way
                       // that may be left and counts as done; S3D_FLATTEN_WALL
    S3D_PINCH = 6,     // sideways towards the stroke axis
    S3D_CREASE = 7,    // pinch + a groove (param = depth per dab, 0 = 0.1 * radius * strength)
    S3D_GRAB = 8,      // drag what lay around (p - d) by d (the dab's d = the cursor's move since the last dab)
    S3D_NOISE = 9,     // value noise (param = feature size m, 0 = radius / 4; seed)
    S3D_FILL = 10,     // union with the brush shape (soft by 1 - hardness)
    S3D_CARVE = 11,    // subtract the brush shape
    S3D_TUNNEL = 12,   // subtract a capsule along the stroke; param = flat floor depth below the axis as a fraction of radius (0 = round);
                       // flags 4 = also fill under that floor (a road's bed)
    S3D_OPTIMIZE = 13, // fewer quads within `radius`: the mesh may leave the surface by up to `strength` m there (no field change)
    S3D_EXTRUDE = 14   // rock along the stroke's path: the dabs are a ball's path (p only), the tube along all of it is built whole from the field
                       // before the stroke; param = the blend at its root (m, 0 = radius / 2). s3d_raycast meets that field while it is drawn
};
// s3d_brush.flags for dig, inflate, deflate, smooth, flatten, pinch, crease, grab, noise, fill and tunnel: the stroke is one shape made from the field before
// it and all its points (as extrude always is), instead of a change a dab on top of the last one's. Dig: the points are the ball's centres, param = the
// blend at the rim (m). Grab: a straight move from the first point to the last; param = the core (m)
// that is carried as it is, a ball of rock (0 = none), the first point's n = the way the surface faces there. What the in-game tool draws; logs without the flag replay as they were drawn.
enum { S3D_WHOLE_STROKE = 8 };
// .. for a whole flatten stroke with a plane: a step. The ground a radius behind the plane goes on up to it, the ground a radius before it too, each at its height,
// and between the two stands the plane.
enum { S3D_FLATTEN_WALL = 4 };
enum { S3D_SPHERE = 0, S3D_CAPSULE = 1 };                                      // capsule = from the previous dab to this one
enum { S3D_FALLOFF_SMOOTH = 0, S3D_FALLOFF_LINEAR = 1, S3D_FALLOFF_SHARP = 2, S3D_FALLOFF_CONSTANT = 3 };

typedef struct s3d_brush {
    int32_t tool, shape, falloff;
    uint32_t flags;
    double radius, strength, hardness, param;  // hardness 0..1 = the part of the radius at full weight
    uint32_t seed, pad;
    double plane[4];  // flatten: unit normal xyz, offset w (n . p = w on the plane)
} s3d_brush;

typedef struct s3d_dab {
    double p[3];  // the point (on the surface)
    double n[3];  // its normal (add / dig / pinch direction); zero = up
    double d[3];  // grab: the cursor's move since the last dab
} s3d_dab;

typedef struct s3d_stats {
    uint64_t bricks, bytes, undo, redo, regions;
    uint32_t stroke_active, pad;
    double voxel;
} s3d_stats;

// Live preview (s3d_patch_preview): the build's own LOD 9 mesher over the volume and its ground grid. NULL opts = the build's
// defaults (budget 2048, tol 4 m, directions 0 = vertical, tan 20 / 35 degrees); s3d_preview_load reads a build's preview.json (its
// ground grid into the volume, its exact mesher values into opts).
typedef struct s3d_preview_opts {
    int64_t budget;
    double tol;
    int32_t directions, pad;  // 0 vertical, 1 slope, 2 rim
    double tan_from, tan_to;  // tan of the slope where the slope directions start / end
} s3d_preview_opts;
typedef struct s3d_preview s3d_preview;

// heights(user, xz pairs, out, n): n ground heights; must be pure and thread-safe (meshing calls it from worker threads).
typedef void (*s3d_heights_fn)(void* user, const double* xz, double* out, int64_t n);

#define S3D_FUNCS(X)                                                                                                         \
    X(uint32_t, s3d_abi, (void))                                                                                             \
    X(size_t, s3d_last_error, (char* buf, size_t cap))                                                                      \
    X(int32_t, s3d_create, (double voxel, s3d_volume** out))                                                                \
    X(void, s3d_destroy, (s3d_volume * v))                                                                                   \
    X(int32_t, s3d_set_threads, (s3d_volume * v, int32_t n))                                                                 \
    X(int32_t, s3d_ground_grid, (s3d_volume * v, const float* h, int64_t cols, int64_t rows, double x0, double z0,           \
                                 double step, int32_t north_up, uint64_t key))                                               \
    X(int32_t, s3d_ground_region, (s3d_volume * v, const float* h, int64_t cols, int64_t rows, double x0, double z0,         \
                                   double step, uint64_t key, double* changed, int32_t* stale))                              \
    X(int32_t, s3d_ground_callback, (s3d_volume * v, s3d_heights_fn f, void* user, uint64_t key))                            \
    X(int32_t, s3d_ground_flat, (s3d_volume * v, double h, uint64_t key))                                                    \
    X(int32_t, s3d_stroke_begin, (s3d_volume * v, const s3d_brush* b))                                                       \
    X(int32_t, s3d_stroke_dab, (s3d_volume * v, const s3d_dab* d))                                                           \
    X(int32_t, s3d_stroke_dabs, (s3d_volume * v, uint64_t n, const s3d_dab* d, double* box))                                 \
    X(int32_t, s3d_stroke_end, (s3d_volume * v, char* json, size_t cap, size_t* len))                                       \
    X(int32_t, s3d_last_stroke_json, (char* json, size_t cap, size_t* len))                                                  \
    X(int32_t, s3d_stroke_moved, (s3d_volume * v, double least, int32_t* out))                                               \
    X(int32_t, s3d_apply_json, (s3d_volume * v, const char* line))                                                           \
    X(int32_t, s3d_replay, (s3d_volume * v, const char* text, uint32_t* strokes))                                           \
    X(int32_t, s3d_beds, (s3d_volume * v, const char* text))                                                                \
    X(int32_t, s3d_undo, (s3d_volume * v, int32_t * done))                                                                   \
    X(int32_t, s3d_redo, (s3d_volume * v, int32_t * done))                                                                   \
    X(int32_t, s3d_clear, (s3d_volume * v))                                                                                  \
    X(int32_t, s3d_stats, (s3d_volume * v, s3d_stats * out))                                                                 \
    X(int32_t, s3d_sculpted_chunks, (s3d_volume * v, int32_t * out_xz, int64_t cap, int64_t * n))                            \
    X(int32_t, s3d_changed_chunks, (s3d_volume * v, int32_t * out_xz, int64_t cap, int64_t * n))                             \
    X(int32_t, s3d_mesh_reach, (s3d_volume * v, double x0, double y0, double z0, double x1, double z1, double* out))         \
    X(int32_t, s3d_field, (s3d_volume * v, const double* p, double* d, double* grad))                                        \
    X(int32_t, s3d_raycast, (s3d_volume * v, const double* o, const double* dir, double max_dist, double* pos, double* nrm,  \
                             int32_t* hit))                                                                                  \
    X(int32_t, s3d_snapshot_save, (s3d_volume * v, const char* path_utf8, const char* log_text))                            \
    X(int32_t, s3d_snapshot_load, (s3d_volume * v, const char* path_utf8, const char* log_text))                            \
    X(int32_t, s3d_patch_preview, (s3d_volume * v, int32_t lod, int32_t px, int32_t pz, double ox, double oz,                \
                                   const s3d_preview_opts* o, s3d_preview** out))                                            \
    X(int32_t, s3d_patch_same, (s3d_volume * v, double ox, double oz, int32_t* out))                                         \
    X(int32_t, s3d_preview_counts, (const s3d_preview* p, int64_t* nv, int64_t* nq))                                         \
    X(int32_t, s3d_preview_read, (const s3d_preview* p, const double* origin, float* pos, uint32_t* quads, uint8_t* solid))  \
    X(int32_t, s3d_preview_read_dirs, (const s3d_preview* p, float* dirs, uint8_t* tiles))                                   \
    X(int32_t, s3d_keep_searches, (s3d_volume * v, int32_t on))                                                              \
    X(int32_t, s3d_solve_texels, (s3d_volume * v, uint64_t n, uint64_t nquads, const uint64_t* off, const double* b,         \
                                  const double* dv, double* d, double* nrm, double* res))                                    \
    X(int32_t, s3d_ground_texels, (s3d_volume * v, uint32_t op, uint64_t n, uint64_t ntiles, const uint64_t* tile_off,        \
                                   double ox, double oz, const double* a, const double* b, double* out))                     \
    X(void, s3d_preview_free, (s3d_preview * p))                                                                             \
    X(int32_t, s3d_preview_load, (s3d_volume * v, const char* json_path_utf8, s3d_preview_opts* opts))

#ifdef S3D_PROTOTYPES  // for a caller that links an import library instead of loading the DLL
#define S3D_PROTO(ret, name, args) ret name args;
S3D_FUNCS(S3D_PROTO)
#undef S3D_PROTO
#endif

#ifdef __cplusplus
}  // extern "C"
#endif

#if defined(_WIN32) && defined(S3D_WANT_LOADER)
// Optional run-time loader: #define S3D_WANT_LOADER before including (needs <windows.h> first).
typedef struct s3d_api {
    HMODULE dll;
#define S3D_PTR(ret, name, args) ret(*name) args;
    S3D_FUNCS(S3D_PTR)
#undef S3D_PTR
} s3d_api;

// Fills *a from the DLL at `path`; 0 on success, else 1 (no DLL), 2 (a missing export), 3 (another ABI).
static inline int s3d_load(const wchar_t* path, s3d_api* a) {
    a->dll = LoadLibraryExW(path, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!a->dll) return 1;
#define S3D_GET(ret, name, args)                                                \
    a->name = (ret(*) args)(void*)GetProcAddress(a->dll, #name);                \
    if (!a->name) return 2;
    S3D_FUNCS(S3D_GET)
#undef S3D_GET
    return a->s3d_abi() == S3D_ABI ? 0 : 3;
}
#endif
