// In-game 3D sculpt tool (S3D-G). Overview and commands: sculpt3d_tool.h; maths: sculpt3d_tool_math.h; user docs: docs/sculpt3d.md
// "In the game"; plan: docs/work-plans/sculpt3d.md.
//
// Threads:
//   camera thread (level_design FlyProvider): OnFrame / OnKeyEdge store the input of the frame (cursor, buttons, wheel, modifiers);
//     the wheel and the tool keys act here at once (settings only, no engine calls).
//   worker thread (ours, created at the first use, never in DllMain): every 1 / rate_hz s while sculpt mode is on: the cursor ray, the
//     hit (kernel volume first, else the engine's pick), the stroke's points, stroke end (op-log record -> editor event / local log),
//     undo / redo / load / apply. It never waits for a mesh while a stroke is drawn: the brush follows the hand on a slow PC, too.
//   mesher thread (with the worker): the points so far -> kernel -> touched LOD 9 patches -> sculpt3d_live, again and again while there is
//     something new (each round shows the newest shape); between strokes the LOD 10 parents, and the searches of the patch under the cursor.
//   The kernel's volume is guarded by VolLock: read by several (rays, meshes), changed by one.
//   render thread (coords' present hook): Draw reads a snapshot under g_m.
// The game thread is never blocked by us: the engine swap is S3D-ENG's (patch-system hook + post-sim job).
#include "features/sculpt3d_tool.h"

#include <Windows.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <climits>
#include <array>
#include <cmath>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <deque>
#include <fstream>
#include <map>
#include <mutex>
#include <optional>
#include <set>
#include <shared_mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "config.h"
#include "features/camera.h"
#include "features/editor_link_server.h"
#include "features/gizmo_math.h"
#include "features/level_design.h"
#include "features/ld_hd.h"
#include "features/live_locations.h"
#include "features/live_objects.h"
#include "features/place_tool.h"
#include "features/sculpt3d_live.h"
#include "features/sculpt3d_paint.h"
#include "features/sculpt3d_tool_math.h"
#include "features/sel_state.h"
#include "features/toggles.h"
#include "features/ui_hd.h"
#include "features/world_size.h"
#include "log.h"
#include "parallel.h"
#define S3D_WANT_LOADER
#include "sdk/sculpt3d_api.h"

namespace jc3mod::features::sculpt3d_tool {
namespace {

using s3d::Dab;
using s3d::Falloff;
using s3d::Op;
using s3d::Tool;
using s3d::V3;

double NowS() {
    static LARGE_INTEGER f = [] {
        LARGE_INTEGER q;
        QueryPerformanceFrequency(&q);
        return q;
    }();
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return static_cast<double>(c.QuadPart) / static_cast<double>(f.QuadPart);
}

std::string Err(const std::string& m) {
    std::string e;
    for (char c : m) e += c == '"' ? '\'' : (c == '\\' ? '/' : c);
    return "{\"ok\":false,\"error\":\"" + e + "\"}";
}
using s3d::Q;
std::string F3(V3 v) {
    char b[96];
    snprintf(b, sizeof b, "[%.3f,%.3f,%.3f]", v.x, v.y, v.z);
    return b;
}
std::wstring GameDir() {
    wchar_t exe[MAX_PATH];
    GetModuleFileNameW(nullptr, exe, MAX_PATH);
    std::wstring r = exe;
    return r.substr(0, r.find_last_of(L'\\') + 1);
}
std::wstring Widen(const std::string& s) {
    std::wstring w(s.size() + 1, 0);
    const int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), &w[0], static_cast<int>(w.size()));
    w.resize(n > 0 ? n : 0);
    return w;
}
// A path from a command: absolute, else relative to the game folder.
std::wstring ResolvePath(const std::string& p) {
    std::wstring w = Widen(p);
    if (w.size() > 1 && (w[1] == L':' || (w[0] == L'\\' && w[1] == L'\\'))) return w;
    return GameDir() + w;
}

// --- kernel adapter (S3D-K C ABI) -------------------------------------------------------------------------------------------
//
// tools/native/crates/sculpt3d/src/capi.rs (header mod/src/sdk/sculpt3d_api.h once published), exported by jc3_sculpt3d.dll. The DLL
// is loaded at the first use (never in DllMain); the structs mirror capi.rs's #[repr(C)] ones and the ABI version is checked. The op
// log is the kernel's (s3d_stroke_end gives the line; the tool only puts "n" and "bbox" in front, which the kernel ignores).
// Codes: 0 done, 1 panic, 2 refused, 3 bad input, 4 io. The worker and the mesher call it, under VolLock.

struct Kernel {
    bool tried = false;
    ULONGLONG tried_at = 0;
    bool loaded_dll = false;
    s3d_api a{};              // the kernel's functions (s3d_load)
    std::string why;          // not usable: the reason
    s3d_volume* vol = nullptr;
    double voxel = 0.5;
    bool voxel_set = false;  // the project's voxel size came with `s3d ground` (else the ini's)
    bool ground = false;  // a ground grid was given (`s3d ground`); without it no stroke starts (the flat default is at y 0)
    uint64_t ground_key = 0;
    // live meshing = the build's own LOD 9 mesher (s3d_patch_preview): `s3d preview PATH` (S3D-B's preview.json) gives its ground and
    // the build's mesher values; without it the kernel's defaults over the `s3d ground` grid
    bool popts_set = false;
    s3d_preview_opts popts{};
};
Kernel g_k;  // worker and mesher, under VolLock (status and HUD read g_ks, a copy)

// The volume (g_k.vol), held to read (rays, field values, previews, texels: any number at once) or to change it (dabs, stroke begin / end, undo, load,
// ground: one, alone). A thread that holds it may take it again. Never held while waiting for the game.
class VolLock {
public:
    enum Mode { kRead = 1, kChange = 2 };
    explicit VolLock(Mode m) : outer_(held_) {
        if (outer_ >= m) return;
        if (outer_) LOG("sculpt3d_tool: the volume is held to read and wanted to change (a bug)");
        if (outer_) held_ = 0, m_.unlock_shared();
        m == kChange ? m_.lock() : m_.lock_shared();
        held_ = m;
    }
    ~VolLock() {
        if (held_ != outer_) Abandon();
    }
    VolLock(const VolLock&) = delete;
    VolLock& operator=(const VolLock&) = delete;
    // After a fault caught by SehCall: what this thread still holds goes (its objects were not unwound).
    static void Abandon() {
        const int h = held_;
        held_ = 0;
        if (h == kChange) m_.unlock();
        else if (h == kRead) m_.unlock_shared();
    }

private:
    int outer_;
    inline static std::shared_mutex m_;
    inline static thread_local int held_ = 0;
};

std::vector<std::wstring> KernelPaths() {
    std::vector<std::wstring> p;
    const auto& c = config::Get().sculpt3d;
    if (c.kernel[0]) p.push_back(c.kernel[1] == L':' ? std::wstring(c.kernel) : GameDir() + c.kernel);
    p.push_back(GameDir() + L"jc3_sculpt3d.dll");
    p.push_back(GameDir() + L"workspace\\tools\\native\\bin\\jc3_sculpt3d.dll");
    return p;
}

using PatchKey = std::pair<int, int>;
std::set<PatchKey> g_meshed;  // VolLock: the LOD 9 patches whose searches the volume holds (meshed since its ground came): their next mesh is quick

std::string KernelError() {
    char b[512] = {};
    const size_t n = g_k.a.s3d_last_error ? g_k.a.s3d_last_error(b, sizeof b - 1) : 0;
    b[std::min(n, sizeof b - 1)] = 0;
    return b[0] ? b : "kernel error";
}

bool KernelLoad() {
    if (g_k.vol) return true;  // (made and dropped by the worker alone)
    VolLock vl(VolLock::kChange);
    if (g_k.tried && GetTickCount64() - g_k.tried_at < 10000) return false;  // retried every 10 s (the DLL may come later)
    g_k.tried = true;
    g_k.tried_at = GetTickCount64();
    g_k.why.clear();
    if (!g_k.loaded_dll) {
        int rc = 1;
        for (const auto& p : KernelPaths()) {
            s3d_api a{};
            rc = s3d_load(p.c_str(), &a);
            if (rc == 0) {
                g_k.a = a;
                g_k.loaded_dll = true;
                LOG("sculpt3d_tool: kernel %ls loaded (ABI %u)", p.c_str(), a.s3d_abi());
                break;
            }
            if (a.dll) FreeLibrary(a.dll);
            if (rc != 1) {
                g_k.why = rc == 2 ? "the kernel DLL lacks an s3d_* export (older than this mod)" : "kernel ABI differs from this mod's (install the matching DLL)";
                break;
            }
        }
        if (!g_k.loaded_dll) {
            if (g_k.why.empty()) g_k.why = "kernel DLL not found (jc3_sculpt3d.dll next to the game, or [sculpt3d] kernel=)";
            LOG("sculpt3d_tool: %s", g_k.why.c_str());
            return false;
        }
    }
    if (!(g_k.voxel > 0.05)) g_k.voxel = 0.5;
    const float ini_vs = config::Get().sculpt3d.voxel;
    if (ini_vs > 0.05f && !g_k.voxel_set) g_k.voxel = ini_vs;
    if (g_k.a.s3d_create(g_k.voxel, &g_k.vol) != 0 || !g_k.vol) {
        g_k.why = "s3d_create: " + KernelError();
        g_k.vol = nullptr;
        return false;
    }
    g_k.a.s3d_keep_searches(g_k.vol, 1);  // a stroke's step meshes what it changed, not the whole patch again
    g_meshed.clear();
    return true;
}

// The ground the kernel's untouched bricks stand for (the editor sends it: the project's baked heights, the same grid the bake uses).
struct GroundGrid {
    std::vector<float> h;
    int64_t cols = 0, rows = 0;
    double x0 = 0, z0 = 0, step = 1;
    int north_up = 0;
    uint64_t key = 0;
    double voxel = 0;  // 0 = keep
};
GroundGrid g_ground;  // worker: kept so a new volume (voxel change) gets it again
std::mutex g_gboxM;
s3d::GroundBox g_gbox;  // g_gboxM: the extent of the ground the kernel has (`s3d ground` / `s3d preview`); strokes start inside it

std::string SetGround(GroundGrid&& g) {
    if (g.voxel > 0.05 && std::fabs(g.voxel - g_k.voxel) > 1e-9) {  // another voxel size: a fresh volume (the log must be replayed)
        if (g_k.vol) g_k.a.s3d_destroy(g_k.vol), g_k.vol = nullptr;
        g_k.voxel = g.voxel;
        g_k.voxel_set = true;
        g_k.ground = false;
        g_k.tried = false;
        if (!KernelLoad()) return g_k.why;
    }
    if (g_k.a.s3d_ground_grid(g_k.vol, g.h.data(), g.cols, g.rows, g.x0, g.z0, g.step, g.north_up, g.key) != 0) return "s3d_ground_grid: " + KernelError();
    g_k.ground = true, g_k.ground_key = g.key;
    {
        std::lock_guard<std::mutex> l(g_gboxM);
        g_gbox = s3d::GroundBoxOf(g.x0, g.z0, g.cols, g.rows, g.step);
    }
    g_ground = std::move(g);
    return "";
}

// --- state --------------------------------------------------------------------------------------------------------------

struct Settings {
    Tool tool = Tool::kDig;
    bool inv = false;  // sticky inverse (`s3d set inv=1`, the editor's tool row); Ctrl XORs it
    float radius = 4, strength = 0.5f;
    Falloff falloff = Falloff::kSmooth;
};

struct Input {  // the newest frame (camera thread -> worker)
    bool mouse_mode = false, focus = false, inside = false;
    float x = 0, y = 0;
    int w = 0, h = 0;
    bool lmb = false, ctrl = false, shift = false;
    bool over_ui = false;  // the cursor is on the LD bar / our column (no stroke starts there)
};

struct Hover {
    bool valid = false;
    V3 p, n{0, 1, 0};
    V3 ray_o, ray_d;
    const char* src = "none";  // "volume" | "engine" | "none"
};

struct Swap {  // the last hand-over to sculpt3d_live
    uint64_t ticket = 0;
    int patches = 0;
    int same = 0;       // patches the last call left alone: their mesh stays what it is
    uint32_t tris = 0;  // of the fullest patch
    uint32_t quads = 0; // the engine's quads after conversion (sculpt3d_live Status; the batch's), against its 8192 per patch
    int px = -1, pz = -1;
    std::string refused;
    double ms_mesh = 0, ms_submit = 0;
    double ms_update = 0;  // the kernel's sculpted chunk list (which patches keep a mesh), before ms_mesh (s3d_patch_preview)
};

struct Script {  // `s3d stroke`: synthetic cursor for tests
    bool on = false;
    std::vector<std::array<float, 2>> at;  // the screen points (0..1) it goes along
    float secs = 0, hold = 0;              // rests `hold` s at the first, then moves for `secs`, as long between two points as between any others
    float wheel = 0;                       // notches turned evenly on the way (- = down)
    bool inv = false;
    double t0 = 0;
    float turned = 0;  // of `wheel`
};

struct LogRec {  // one record of the op log: the kernel's line with "n" and "bbox" in front
    uint64_t n = 0;
    float bbox[4] = {0, 0, 0, 0};
    std::string json;
};

struct KState {  // the kernel as the status / HUD see it (copied under g_m by the worker)
    bool loaded = false, ground = false;
    std::string why;
    double voxel = 0.5;
    size_t roads = 0;  // strokes of the roads under and over the log (`s3d roads`)
};

std::mutex g_m;  // everything below
std::condition_variable g_cv;
bool g_on = false;           // sculpt mode
bool g_help = false;         // the F1 help panel (sculpt mode only)
Settings g_set;
s3d::BrushSize g_other;      // the brush of the tools not chosen now: Paint and the sculpt tools have one each
Input g_in;
Hover g_hover;
Swap g_swap;
Script g_script;
KState g_ks;
std::string g_warn;          // HUD warning (red) ...
ULONGLONG g_warnUntil = 0;   // ... until
std::string g_note;          // HUD note (white) ...
ULONGLONG g_noteUntil = 0;
bool g_editorOwned = false;  // the editor's history (after `s3d load`)
uint64_t g_nextN = 1;
std::vector<LogRec> g_log;   // done strokes, in order (= the kernel's undo stack)
std::vector<LogRec> g_redo;  // undone ones (= the kernel's redo stack)
std::deque<std::pair<uint64_t, std::string>> g_cmds;  // worker commands (id 0 = nobody waits): undo, redo, undo N, load / apply PATH, ground ...
std::map<uint64_t, std::string> g_replies;            // replies by id
uint64_t g_cmdNext = 1;
// stroke (worker writes, Draw reads)
bool g_stroking = false;
Op g_strokeOp = Op::kDig;
V3 g_tunA, g_tunB;  // the bore's newest segment while tunnelling (preview)
V3 g_grabA, g_grabB;
float g_strokeWheel = 0;  // wheel notches since the last tick while a stroke is drawn that takes them (WheelMoves)
V3 g_ball, g_ballN;  // the extrude's or the dig's ball (its centre) and the normal it stands on; the wall's brush
int g_strokeDabs = 0;
// timings
double g_tickMs = 0, g_tickMax = 0, g_kernelMs = 0;
double g_stepMs = 0, g_stepMax = 0;  // the mesher's rounds: the dabs in, the patches meshed and handed over
int g_steps = 0;
double g_frameMs[120] = {};
int g_frameI = 0;
double g_frameMaxStroke = 0;  // the longest frame while a stroke ran (since the last `s3d state reset`)
int g_ticks = 0, g_strokes = 0;
std::atomic<bool> g_worker{false};

void Warn(const std::string& w, int ms = 5000) {  // g_m held
    g_warn = w;
    g_warnUntil = GetTickCount64() + ms;
    LOG("sculpt3d_tool: %s", w.c_str());
}
void Note(const std::string& w, int ms = 2500) {  // g_m held
    g_note = w;
    g_noteUntil = GetTickCount64() + ms;
}
void WarnLocked(const std::string& w) {
    std::lock_guard<std::mutex> l(g_m);
    Warn(w);
}

void SetTool(Tool t) {  // g_m held
    if ((t == Tool::kPaint) != (g_set.tool == Tool::kPaint)) {
        std::swap(g_set.radius, g_other.radius), std::swap(g_set.strength, g_other.strength), std::swap(g_set.falloff, g_other.falloff);
    }
    g_set.tool = t;
}

Op CurrentOp(const Settings& s, bool ctrl) { return s3d::OpOf(s.tool, s.inv != ctrl); }

std::string StateEvent() {  // g_m held
    char b[256];
    snprintf(b, sizeof b, "{\"ev\":\"s3d\",\"what\":\"state\",\"on\":%s,\"tool\":\"%s\",\"inv\":%s,\"radius\":%.3f,\"strength\":%.3f,\"falloff\":\"%s\"}",
             g_on ? "true" : "false", s3d::ToolName(g_set.tool), g_set.inv ? "true" : "false", g_set.radius, g_set.strength,
             s3d::FalloffName(g_set.falloff));
    return b;
}
void PushState() {  // g_m held
    editor_link::PushEvent(StateEvent());
}

// The strokes the build makes for the roads (`s3d roads`), each a line with the road's name: their tunnels are replayed before the log, their beds (tunnel strokes with the
// kernel's flag 4) lie over it. They are no strokes of the log: no undo, no number, not exported. Worker.
struct RoadStrokes {
    std::string bores, beds;
    std::vector<LogRec> recs;
};
RoadStrokes g_roads;

void PublishKernel() {
    std::lock_guard<std::mutex> l(g_m);
    g_ks.roads = g_roads.recs.size();
    g_ks.loaded = g_k.vol != nullptr, g_ks.ground = g_k.ground, g_ks.why = g_k.why, g_ks.voxel = g_k.voxel;
}

// --- log records -----------------------------------------------------------------------------------------------------------

bool RawNum(const std::string& j, const char* key, double* out) {
    const std::string k = std::string("\"") + key + "\":";
    const size_t p = j.find(k);
    if (p == std::string::npos) return false;
    char* end;
    *out = strtod(j.c_str() + p + k.size(), &end);
    return end != j.c_str() + p + k.size();
}
bool RawBox(const std::string& j, const char* key, float out[4]) {
    const std::string k = std::string("\"") + key + "\":[";
    const size_t p = j.find(k);
    if (p == std::string::npos) return false;
    const char* c = j.c_str() + p + k.size();
    for (int i = 0; i < 4; ++i) {
        char* end;
        out[i] = strtof(c, &end);
        if (end == c) return false;
        c = end + (*end == ',' ? 1 : 0);
    }
    return true;
}
// A line of a strokes.jsonl: needs "n"; "bbox" (or a clear record's "rect") says where it acts.
bool ParseLogLine(const std::string& line, LogRec* r) {
    double n;
    if (line.empty() || line[0] != '{' || !RawNum(line, "n", &n)) return false;
    r->n = static_cast<uint64_t>(n);
    if (!RawBox(line, "bbox", r->bbox) && !RawBox(line, "rect", r->bbox)) r->bbox[0] = r->bbox[1] = r->bbox[2] = r->bbox[3] = 0;
    r->json = line;
    return true;
}

std::wstring LocalLogPath() { return GameDir() + L"jc3mod_s3d_strokes.jsonl"; }

void WriteLocalLog() {  // g_m held; only without an editor
    const std::wstring path = LocalLogPath(), tmp = path + L".tmp";
    {
        std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
        for (const auto& r : g_log) f << r.json << "\n";
    }
    MoveFileExW(tmp.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING);
}

// --- patches ------------------------------------------------------------------------------------------------------------

std::set<PatchKey> g_touched;  // VolLock (as g_touched10): LOD 9 patches this session swapped (the ones whose sculpt goes away are reverted to their file)
std::map<PatchKey, uint32_t> g_patchQuads;  // g_m: per swapped patch, the quads of its last mesh (the HUD's patch against its own 8192)

void PatchesOfBox(float x0, float z0, float x1, float z1, std::set<PatchKey>* out) {
    const auto sq = world_size::WorldSquare();
    s3d::PatchRange r;
    if (!s3d::PatchesOfBox(x0, z0, x1, z1, sq.origin_x, sq.origin_z, sq.size, &r)) return;
    for (int x = r.x0; x <= r.x1; ++x) {
        for (int z = r.z0; z <= r.z1; ++z) out->insert({x, z});
    }
}

// The LOD 9 patches whose mesh a change of the field in the box can alter: the mesher reads a sculpt up to its reach away, and both sides of a patch border
// have to read the same one. `y0` = how deep a change still to come goes; one that is made already shows in the volume. (SubmitPatches skips the ones without
// sculpt.) Worker.
void MeshedPatches(float x0, float z0, float x1, float z1, std::set<PatchKey>* out, float y0 = FLT_MAX) {
    double r = 0;
    if (g_k.a.s3d_mesh_reach(g_k.vol, x0, y0, z0, x1, z1, &r) != 0) LOG("sculpt3d_tool: s3d_mesh_reach: %s", KernelError().c_str());
    const float m = static_cast<float>(r);
    PatchesOfBox(x0 - m, z0 - m, x1 + m, z1 + m, out);
}

std::atomic<bool> g_texels{true};  // `s3d set texels=0|1`
std::atomic<bool> g_objCheck{true};  // `s3d set objects=0|1`: the buried / floating check of placed objects after each stroke
void SnapshotRest(const V3& p, float radius, bool quiet);  // below (worker: the placed objects near a stroke's start, before its first dab)
// sculpt3d_live's texel solve = the kernel's (s3d_solve_texels), user = the volume. Called inside SubmitBatch on the worker (the volume's owner).
int32_t SolveTexels(void* user, uint64_t n, uint64_t nquads, const uint64_t* off, const double* b, const double* dv, double* d, double* nrm, double* res) {
    return g_k.a.s3d_solve_texels(static_cast<s3d_volume*>(user), n, nquads, off, b, dv, d, nrm, res);
}

// The ground quads' texels of the same patch (S3D-ENG: live == baked for the height-field quads of an adaptive mesh).
int32_t GroundTexels(void* user, uint32_t op, uint64_t n, uint64_t ntiles, const uint64_t* off, double ox, double oz, const double* a,
                     const double* b, double* out) {
    return g_k.a.s3d_ground_texels(static_cast<s3d_volume*>(user), op, n, ntiles, off, ox, oz, a, b, out);
}

// The LOD 9 patches holding any of the volume's chunk columns (32 m) that `list` (s3d_sculpted_chunks, s3d_changed_chunks) names. Worker.
std::set<PatchKey> PatchesOfChunks(int32_t (*list)(s3d_volume*, int32_t*, int64_t, int64_t*)) {
    std::set<PatchKey> out;
    std::vector<int32_t> cols(2 * 65536);
    int64_t n = 0;
    if (list(g_k.vol, cols.data(), static_cast<int64_t>(cols.size() / 2), &n) != 0) return out;
    n = std::min<int64_t>(n, static_cast<int64_t>(cols.size() / 2));
    for (int64_t i = 0; i < n; ++i) {
        const float x = cols[2 * i] * 32.0f, z = cols[2 * i + 1] * 32.0f;
        PatchesOfBox(x + 0.5f, z + 0.5f, x + 31.5f, z + 31.5f, &out);
    }
    return out;
}
std::set<PatchKey> SculptedPatches() { return PatchesOfChunks(g_k.a.s3d_sculpted_chunks); }

// One patch's preview (the build's mesher; LOD 10 = the bake's kind 3: the four LOD 9 children, the ring = the LOD 10 grid) as sculpt3d_live
// takes it: quads in the outward polygon order (engine 00, 10, 01, 11 -> 00, 01, 11, 10), the mesher's directions and tiles and the sculpt
// flags (live == baked texels; without `texels` the control mesh alone). Worker thread.
struct PreviewArrays {
    std::vector<float> pos, nrm;
    std::vector<uint8_t> tiles, solid;
    std::vector<uint32_t> idx;
};

bool ReadPreview(int lod, const PatchKey& k, double x0, double z0, PreviewArrays* o, std::string* why) {
    s3d_preview* pv = nullptr;
    if (g_k.a.s3d_patch_preview(g_k.vol, lod, k.first, k.second, x0, z0, g_k.popts_set ? &g_k.popts : nullptr, &pv) != 0 || !pv) {
        *why = "preview " + std::to_string(lod) + "_" + std::to_string(k.first) + "_" + std::to_string(k.second) + ": " + KernelError();
        return false;
    }
    int64_t nv = 0, nq = 0;
    g_k.a.s3d_preview_counts(pv, &nv, &nq);
    std::vector<uint32_t> q(4 * nq);
    o->solid.assign(static_cast<size_t>(nq), 0);
    o->pos.resize(3 * nv);
    const int rc = nv && nq ? g_k.a.s3d_preview_read(pv, nullptr, o->pos.data(), q.data(), o->solid.data()) : 1;
    if (rc == 0 && g_texels.load()) {  // live == baked texels: the mesher's directions + tiles, the bake's texel solve in Submit
        o->nrm.resize(3 * nv), o->tiles.resize(nq);
        if (g_k.a.s3d_preview_read_dirs(pv, o->nrm.data(), o->tiles.data()) != 0) o->nrm.clear(), o->tiles.clear();
    }
    g_k.a.s3d_preview_free(pv);
    if (rc != 0) return *why = "preview read: " + KernelError(), false;
    o->idx.resize(4 * nq);
    for (int64_t i = 0; i < nq; ++i) {
        o->idx[4 * i] = q[4 * i], o->idx[4 * i + 1] = q[4 * i + 2], o->idx[4 * i + 2] = q[4 * i + 3], o->idx[4 * i + 3] = q[4 * i + 1];
    }
    return true;
}

sculpt3d_live::PatchMesh MeshOf(int lod, const PatchKey& k, const PreviewArrays& w) {
    sculpt3d_live::PatchMesh p;
    p.lod = lod, p.px = k.first, p.pz = k.second;
    p.pos = w.pos.data(), p.nverts = static_cast<uint32_t>(w.pos.size() / 3);
    p.quads = w.idx.data(), p.nquads = static_cast<uint32_t>(w.idx.size() / 4);
    if (!w.tiles.empty()) {  // the quad order is the preview's (only the corners were reordered)
        p.nrm = w.nrm.data(), p.quad_tiles = w.tiles.data(), p.quad_solid = w.solid.data();
        p.solve = &SolveTexels, p.solve_user = g_k.vol, p.ground = &GroundTexels;
    }
    return p;
}

// VolLock: the LOD 9 patches whose last mesh the game did not take: to hand over again even where nothing changed since. And the batches it has not swapped in yet.
std::set<PatchKey> g_owed;
std::vector<std::pair<uint64_t, std::vector<PatchKey>>> g_handed;

void LookAtHanded() {
    std::erase_if(g_handed, [](const auto& h) {
        const auto s = sculpt3d_live::Status(h.first).state;
        if (s == sculpt3d_live::SwapState::kQueued || s == sculpt3d_live::SwapState::kRender) return false;
        if (s == sculpt3d_live::SwapState::kRefused || s == sculpt3d_live::SwapState::kUnknown) g_owed.insert(h.second.begin(), h.second.end());
        return true;
    });
}

// Does the game show the patch as it is, so there is nothing to mesh? A step at the foot of tall rock asks for patches hundreds of metres along it (MeshedPatches) and mostly
// leaves them as they are. Only what was meshed since the ground and the log came can tell (g_meshed); a patch put back to its file since is meshed again. Reads only.
bool StaysAsItIs(const PatchKey& k, double x0, double z0) {
    if (!g_meshed.count(k) || g_owed.count(k) || (g_touched.count(k) && !sculpt3d_live::ShowsSwap(9, k.first, k.second))) return false;
    int32_t same = 0;
    return g_k.a.s3d_patch_same(g_k.vol, x0, z0, &same) == 0 && same;
}

// Meshes the patches and hands them to sculpt3d_live as one batch (all swap in the same frame), but for the ones that stay as they are. A patch the kernel has nothing of
// its own in any more goes back to its file. VolLock held (worker or mesher).
void SubmitPatches(const std::set<PatchKey>& keys) {
    if (keys.empty() || !g_k.vol) return;
    const auto sq = world_size::WorldSquare();
    const double t0 = NowS();
    std::vector<sculpt3d_live::PatchMesh> pm;
    std::vector<PatchKey> revert;
    Swap sw;
    std::string refused;
    const double tu = NowS();
    const std::set<PatchKey> sculpted = SculptedPatches();  // a patch without sculpt goes back to its file (s3d revert), not meshed
    sw.ms_update = (NowS() - tu) * 1000.0;
    std::vector<PatchKey> mesh;
    for (const auto& k : keys) (sculpted.count(k) ? mesh : revert).push_back(k);  // (revert: nothing of the kernel's own there any more)
    LookAtHanded();
    std::vector<PreviewArrays> owned(mesh.size());
    std::vector<std::string> why(mesh.size());
    std::vector<char> same(mesh.size(), 0);
    if (!ParallelFor(mesh.size(), [&](size_t i) {
            const double x0 = sq.origin_x + 512.0 * mesh[i].first, z0 = sq.origin_z + 512.0 * mesh[i].second;
            same[i] = StaysAsItIs(mesh[i], x0, z0);
            if (!same[i]) ReadPreview(9, mesh[i], x0, z0, &owned[i], &why[i]);
        })) {
        refused = "exception in the mesher (caught)";
        g_owed.insert(mesh.begin(), mesh.end());
    }
    for (size_t i = 0; i < mesh.size(); ++i) {
        if (same[i]) {
            ++sw.same;
            continue;
        }
        g_meshed.insert(mesh[i]);
        if (!why[i].empty()) refused = why[i], g_owed.insert(mesh[i]);
        if (owned[i].idx.empty()) continue;
        pm.push_back(MeshOf(9, mesh[i], owned[i]));
        const uint32_t nq = pm.back().nquads;
        if (2 * nq >= sw.tris) sw.tris = 2 * nq, sw.px = mesh[i].first, sw.pz = mesh[i].second;
    }
    sw.ms_mesh = (NowS() - t0) * 1000.0;
    const double t1 = NowS();
    if (!pm.empty()) {
        std::string err;
        sw.ticket = sculpt3d_live::SubmitBatch(pm, &err);
        if (!sw.ticket) {
            refused = err.empty() ? "refused" : err;
            for (const auto& p : pm) g_owed.insert({p.px, p.pz});
        } else {
            g_handed.push_back({sw.ticket, {}});
            for (const auto& p : pm) g_touched.insert({p.px, p.pz}), g_owed.erase({p.px, p.pz}), g_handed.back().second.push_back({p.px, p.pz});
            sw.quads = sculpt3d_live::Status(sw.ticket).quads;  // converted inside SubmitBatch
        }
    }
    for (const auto& k : revert) {
        if (g_touched.erase(k)) sculpt3d_live::Handle({"s3d", "revert", "9", std::to_string(k.first), std::to_string(k.second)});
    }
    sw.ms_submit = (NowS() - t1) * 1000.0;
    sw.patches = static_cast<int>(pm.size());
    sw.refused = refused;
    std::lock_guard<std::mutex> l(g_m);
    if (sw.same && pm.empty() && revert.empty() && refused.empty()) {  // (nothing went over: what is said of the last batch stays)
        g_swap.same = sw.same;
        return;
    }
    g_swap = sw;
    for (const auto& p : pm) g_patchQuads[{p.px, p.pz}] = p.nquads;
    for (const auto& k : revert) g_patchQuads.erase(k);
    if (!refused.empty()) Warn("ENGINE LIMIT: " + refused + "  (OPTIMIZE THE AREA OR UNDO)", 6000);
}

// S3D far LODs (S3D-ENG): the LOD 10 patches over the LOD 9 patches `keys`, meshed as the bake's kind 3 (the LOD 10 preview) and swapped as one
// batch, so a fresh stroke shows beyond the LOD 9 range (~2.5 km from the camera) before any settle. After a stroke / undo / redo / clear /
// load, not per step (a LOD 10 patch: one mesh of the world shrunk to 1:2, crates/mesher/src/far.rs, and ~300,000 texels), and only while no stroke is drawn (`QueueLod10`). A parent the bake keeps as its grid (the preview
// refuses: a sculpt quad in its outer 64 m ring, or no sculpt quad in its children) goes back to its file when this session had swapped it.
// Needs `texels` (the control mesh alone is metres off the ground between its vertices). VolLock held (the mesher).
std::set<PatchKey> g_touched10;  // LOD 10 patches this session swapped
std::atomic<int> g_lod10Swaps{0}, g_lod10Kept{0};
std::atomic<double> g_lod10Ms{0};

void SubmitLod10(const std::set<PatchKey>& keys) {
    if (keys.empty() || !g_k.vol || !g_texels.load()) return;
    const double t0 = NowS();
    std::set<PatchKey> parents;
    for (const auto& k : keys) parents.insert({k.first >> 1, k.second >> 1});
    const auto sq = world_size::WorldSquare();
    const std::vector<PatchKey> ks(parents.begin(), parents.end());
    std::vector<PreviewArrays> owned(ks.size());
    std::vector<sculpt3d_live::PatchMesh> pm;
    int kept = 0;
    ParallelFor(ks.size(), [&](size_t i) {
        std::string why;
        ReadPreview(10, ks[i], sq.origin_x + 1024.0 * ks[i].first, sq.origin_z + 1024.0 * ks[i].second, &owned[i], &why);
    });
    for (size_t i = 0; i < ks.size(); ++i) {
        if (owned[i].idx.empty()) {
            ++kept;  // the bake keeps its grid here: so does the game (its file, after a revert of an earlier swap)
            if (g_touched10.erase(ks[i])) sculpt3d_live::Handle({"s3d", "revert", "10", std::to_string(ks[i].first), std::to_string(ks[i].second)});
            continue;
        }
        pm.push_back(MeshOf(10, ks[i], owned[i]));
    }
    std::string err;
    if (!pm.empty()) {
        if (sculpt3d_live::SubmitBatch(pm, &err)) {
            for (const auto& p : pm) g_touched10.insert({p.px, p.pz});
        } else {
            WarnLocked("LOD 10: " + (err.empty() ? std::string("refused") : err));  // (g_m is not held here)
        }
    }
    const double ms = (NowS() - t0) * 1000.0;
    g_lod10Swaps += static_cast<int>(pm.size()), g_lod10Kept += kept, g_lod10Ms = ms;
    LOG("sculpt3d_tool: LOD 10: %zu swapped, %d kept as the file, %.1f ms%s%s", pm.size(), kept, ms, err.empty() ? "" : ": ", err.c_str());
}

// Meshes and swaps `keys` (the patches a tick's dabs touched, a stroke's bbox after undo / redo, every patch a load touched).
void Refresh(const std::set<PatchKey>& keys) { SubmitPatches(keys); }

// --- hit ------------------------------------------------------------------------------------------------------------------

bool ViewOf(const Input& in, gizmo::View* v) {
    camera::RenderView rv;
    if (!camera::LastRenderView(&rv)) return false;
    memcpy(v->xf, rv.xf, sizeof v->xf);
    v->fov_v = rv.fov_rad;
    v->aspect = rv.aspect;
    v->w = static_cast<float>(in.w > 0 ? in.w : rv.width);
    v->h = static_cast<float>(in.h > 0 ? in.h : rv.height);
    return v->w > 0 && v->h > 0;
}

// The kernel's rock along a ray (while an extrude stroke is drawn: as it was before the stroke). Worker.
s3d::RockHit CastRock(V3 o, V3 d) {
    s3d::RockHit h;
    VolLock vl(VolLock::kRead);
    if (!g_k.vol || !g_k.ground) return h;
    const double oo[3] = {o.x, o.y, o.z}, dd[3] = {d.x, d.y, d.z};
    double pos[3], nrm[3];
    int32_t hit = 0;
    if (g_k.a.s3d_raycast(g_k.vol, oo, dd, 2000.0, pos, nrm, &hit) != 0 || !hit) return h;
    h.ok = true;
    h.p = {static_cast<float>(pos[0]), static_cast<float>(pos[1]), static_cast<float>(pos[2])};
    h.n = s3d::Norm({static_cast<float>(nrm[0]), static_cast<float>(nrm[1]), static_cast<float>(nrm[2])});
    return h;
}

// The surface under the cursor: the kernel's volume (sculpted surface: the cursor finds the inside of a bore, the underside of an
// overhang) once it has the ground, else the engine's pick ray.
Hover FindHit(V3 o, V3 d, float u, float v) {
    Hover h;
    h.ray_o = o, h.ray_d = d;
    if (const s3d::RockHit r = CastRock(o, d); r.ok) {
        h.valid = true, h.src = "volume", h.p = r.p, h.n = r.n;
        return h;
    }
    char us[32], vs[32];
    snprintf(us, sizeof us, "%.5f", u);
    snprintf(vs, sizeof vs, "%.5f", v);
    const std::string r = live_objects::Handle({"pick", us, vs, "2000"});
    bool ok = false, hit = false;
    float pos[3], nrm[3] = {0, 1, 0};
    if (sel::JsonBool(r, "ok", &ok) && ok && sel::JsonBool(r, "hit", &hit) && hit && sel::JsonFloats(r, "pos", 3, pos)) {
        sel::JsonFloats(r, "normal", 3, nrm);
        h.valid = true, h.p = {pos[0], pos[1], pos[2]}, h.n = s3d::Norm({nrm[0], nrm[1], nrm[2]}), h.src = "engine";
    }
    return h;
}

// --- worker ---------------------------------------------------------------------------------------------------------------

struct Stroke {
    bool on = false;
    Tool tool = Tool::kDig;
    Op op = Op::kDig;
    Settings set;
    s3d::StrokeSampler sampler;
    s3d::ExtrudeState extrude;
    s3d::GrabState grab;
    s3d::TunnelState tunnel;
    V3 plane_p, plane_n;  // flatten
    V3 tunnel_dab;        // tunnel: where the last dab went (the next one follows a quarter radius further on)
    std::vector<Dab> dabs;
    double t0 = 0, last = 0;
};
Stroke g_st;  // worker only

// The tools whose stroke is the path of a ball on the ground or in the air (s3d::ExtrudeState).
bool IsBall(Op op) { return op == Op::kExtrude || op == Op::kDig; }
bool WheelMoves(Op op) { return IsBall(op) || op == Op::kGrab; }

// What the worker leaves for the mesher.
struct Work {
    bool drawing = false;       // a stroke is drawn
    bool begin = false;         // a stroke with this brush starts (before `dabs`)
    s3d_brush brush{};
    std::vector<s3d_dab> dabs;  // the running stroke's points the kernel does not have yet
    s3d::BoxXZ changed;         // what the kernel changed for the stroke so far
    std::set<PatchKey> lod9;    // the kernel has the change: to mesh
    std::set<PatchKey> lod10;   // LOD 9 patches whose LOD 10 parents are to mesh, once no stroke is drawn
    bool hover = false;         // the cursor rests over `at` between strokes: the searches of the patches there are made ready for the first dab
    V3 at;
    float radius = 0;
};
std::mutex g_workM;  // taken after VolLock where both are held
std::condition_variable g_workCv;
Work g_work;
std::atomic<bool> g_strokeLost{false};  // the kernel refused the stroke or the mesher faulted: the worker ends it

// The points the kernel does not have yet go in; the patches they change are to mesh. VolLock (kChange) held.
void ApplyDabs() {
    Work w;
    {
        std::lock_guard<std::mutex> l(g_workM);
        w.begin = g_work.begin, w.brush = g_work.brush, g_work.begin = false;
        w.dabs.swap(g_work.dabs);
    }
    if (!g_k.vol) return;
    if (w.begin && g_k.a.s3d_stroke_begin(g_k.vol, &w.brush) != 0) {
        WarnLocked("KERNEL: " + KernelError());
        g_strokeLost = true;
        return;
    }
    if (w.dabs.empty()) return;
    const double t0 = NowS();
    double box[6] = {1, 1, 1, 0, 0, 0};  // what they changed (x0, y0, z0, x1, y1, z1)
    std::string failed;
    if (g_k.a.s3d_stroke_dabs(g_k.vol, w.dabs.size(), w.dabs.data(), box) != 0) failed = KernelError();
    if (box[0] <= box[3]) {  // (its bottom: a pit that closed again was read deeper than the volume says now)
        MeshedPatches(static_cast<float>(box[0]), static_cast<float>(box[2]), static_cast<float>(box[3]), static_cast<float>(box[5]), &w.lod9,
                      static_cast<float>(box[1]));
    }
    const double ms = (NowS() - t0) * 1000.0;
    {
        std::lock_guard<std::mutex> l(g_workM);
        g_work.changed.Add(box);
        g_work.lod9.insert(w.lod9.begin(), w.lod9.end());
    }
    std::lock_guard<std::mutex> l(g_m);
    g_kernelMs = ms;
    if (!failed.empty()) Warn("KERNEL: " + failed);
}

// The stroke is over (it ended, or was lost): the work that waited for that can go on. Worker.
void NotDrawing() {
    {
        std::lock_guard<std::mutex> l(g_workM);
        g_work.drawing = false;
    }
    g_workCv.notify_one();
}

// This tick's dabs for the mesher. Worker.
void QueueDabs(const std::vector<Dab>& dabs) {
    if (dabs.empty()) return;
    {
        std::lock_guard<std::mutex> l(g_workM);
        for (const Dab& d : dabs) {
            V3 p = d.p, delta{};
            if (g_st.tool == Tool::kGrab) {  // grab: the surface point, not the cursor (s3d::GrabSurface), moves from a to b; the kernel's p = b
                p = s3d::GrabSurface(g_st.grab, d.b, g_st.set.strength);
                delta = s3d::Sub(p, s3d::GrabSurface(g_st.grab, d.a, g_st.set.strength));
            }
            s3d_dab k{};
            k.p[0] = p.x, k.p[1] = p.y, k.p[2] = p.z;
            k.n[0] = d.n.x, k.n[1] = d.n.y, k.n[2] = d.n.z;
            k.d[0] = delta.x, k.d[1] = delta.y, k.d[2] = delta.z;
            g_work.dabs.push_back(k);
            g_st.dabs.push_back(d);
        }
    }
    g_workCv.notify_one();
    std::lock_guard<std::mutex> l(g_m);
    g_strokeDabs = static_cast<int>(g_st.dabs.size());
}

// The LOD 10 parents of `keys`, meshed when no stroke is drawn.
void QueueLod10(const std::set<PatchKey>& keys) {
    {
        std::lock_guard<std::mutex> l(g_workM);
        g_work.lod10.insert(keys.begin(), keys.end());
    }
    g_workCv.notify_one();
}

s3d_brush BrushOf(const Stroke& st) {
    s3d_brush b{};
    b.tool = static_cast<int32_t>(s3d::KernelTool(st.op));
    b.shape = 1;  // capsule: each dab joins the previous one (continuous strokes; a resting dab = a sphere)
    b.falloff = static_cast<int32_t>(st.set.falloff);
    b.radius = s3d::OpRadius(st.op, st.set.radius);
    b.strength = s3d::KernelStrength(st.op, st.set.strength, static_cast<float>(b.radius));
    if (st.op == Op::kGrab) b.strength = 1.0;  // grab: the strength scales the dabs' moves instead (s3d::GrabSurface)
    b.hardness = 0;
    b.param = st.op == Op::kTunnel ? 0.6 : 0;  // tunnel: a flat floor 0.6 radius below the axis (walkable, drivable)
    if (IsBall(st.op)) b.param = s3d::ExtrudeBlend(st.set.falloff, static_cast<float>(b.radius));  // the blend at its root / its rim
    if (st.op != Op::kOptimize && st.op != Op::kExtrude) b.flags = S3D_WHOLE_STROKE;  // one shape of the whole stroke, not a change a dab on top of the last one's
    b.seed = st.op == Op::kNoise ? static_cast<uint32_t>(GetTickCount64() * 2654435761ull >> 7) | 1u : 0u;
    if (st.op == Op::kGrab) b.param = s3d::GrabCore(static_cast<float>(b.radius));
    if (st.op == Op::kWall) b.flags |= S3D_FLATTEN_WALL;
    if (st.op == Op::kFlatten || st.op == Op::kWall) {
        b.param = 0.1;  // nine tenths of the way there = there: the middle of a stroke is truly flat
        const V3 n = s3d::Norm(st.plane_n);
        b.plane[0] = n.x, b.plane[1] = n.y, b.plane[2] = n.z, b.plane[3] = s3d::Dot(n, st.plane_p);
    }
    return b;
}

void BeginStroke(const Input& in, const Hover& h, const gizmo::View& v, bool ctrl) {
    Settings set;
    {
        std::lock_guard<std::mutex> l(g_m);
        set = g_set;
        s3d::GroundBox gb;
        {
            std::lock_guard<std::mutex> lb(g_gboxM);
            gb = g_gbox;
        }
        if (!s3d::InGround(gb, h.p.x, h.p.z)) {  // no heights there: refuse (a stroke that starts inside may run past the edge)
            Warn(s3d::OutsideGroundText(gb), 6000);
            // tell the editor once per 4096 m cell which ground the user wants (it can answer with `s3d preview` of that cell)
            const auto sq = world_size::WorldSquare();
            const int cx = static_cast<int>(std::floor((h.p.x - sq.origin_x) / 4096.0f)), cz = static_cast<int>(std::floor((h.p.z - sq.origin_z) / 4096.0f));
            static int last_cx = INT_MIN, last_cz = INT_MIN;
            if (cx != last_cx || cz != last_cz) {
                last_cx = cx, last_cz = cz;
                char ev[200];
                snprintf(ev, sizeof ev, "{\"ev\":\"s3d\",\"what\":\"need_ground\",\"x\":%.1f,\"z\":%.1f,\"cell\":[%d,%d]}", h.p.x, h.p.z, cx, cz);
                editor_link::PushEvent(ev);
                LOG("sculpt3d_tool: stroke outside the ground at (%.1f %.1f): asked the editor for cell %d %d", h.p.x, h.p.z, cx, cz);
            }
            return;
        }
    }
    (void)in;
    const bool inv = set.inv != ctrl;
    g_st = Stroke();
    g_st.tool = set.tool, g_st.op = s3d::OpOf(set.tool, inv), g_st.set = set;
    g_st.set.inv = inv;
    g_st.t0 = g_st.last = NowS();
    const V3 cam_fwd = {-v.xf[8], -v.xf[9], -v.xf[10]};
    g_st.plane_p = h.p, g_st.plane_n = h.n;
    if (set.tool == Tool::kFlatten || set.tool == Tool::kGrab) g_st.plane_n = s3d::AreaNormal(CastRock, h.p, h.n, s3d::OpRadius(g_st.op, set.radius));
    if (g_st.op == Op::kWall) g_st.plane_n = s3d::WallNormal(g_st.plane_n, cam_fwd);
    std::vector<Dab> first;
    if (IsBall(g_st.op)) {
        s3d::ExtrudeBegin(&g_st.extrude, CastRock, h.ray_o, h.ray_d, {true, h.p, h.n}, s3d::OpRadius(g_st.op, set.radius), set.strength, g_st.op == Op::kDig,
                          &first);
    } else if (set.tool == Tool::kGrab) {
        s3d::GrabBegin(&g_st.grab, h.p, cam_fwd);
    } else if (set.tool == Tool::kTunnel) {
        s3d::TunnelBegin(&g_st.tunnel, h.p, h.ray_d, set.radius);
    } else {
        g_st.sampler.Begin(h.p, g_st.plane_n, 0.0f);
    }
    SnapshotRest(h.p, set.radius, false);  // the objects near the start as they rest now (a game job, ~1 frame), before the first dab
    const s3d_brush b = BrushOf(g_st);
    {
        std::lock_guard<std::mutex> l(g_workM);
        g_work.begin = g_work.drawing = true, g_work.brush = b, g_work.changed = {};  // (by the mesher: a mesh it is at would hold the hand up here)
    }
    g_st.on = true, g_strokeLost = false;
    if (set.tool == Tool::kTunnel) {  // the bore's first dab at its head: the next ones join it as capsules
        Dab d;
        d.p = g_st.tunnel.head, d.n = s3d::Mul(s3d::Norm(h.ray_d), -1.0f), d.a = d.b = d.p;
        g_st.tunnel_dab = d.p;
        first.push_back(d);
    }
    QueueDabs(first);
    std::lock_guard<std::mutex> l(g_m);
    g_stroking = true;
    g_strokeOp = g_st.op, g_strokeWheel = 0;
    g_strokeDabs = static_cast<int>(g_st.dabs.size());
    g_tunA = g_tunB = g_st.tunnel.head;
    g_grabA = g_grabB = h.p;
    g_ball = IsBall(g_st.op) ? g_st.extrude.head : h.p, g_ballN = IsBall(g_st.op) ? g_st.extrude.n : g_st.plane_n;
    LOG("sculpt3d_tool: stroke %s (%s) at (%.1f %.1f %.1f) r %.2f s %.2f (kernel %.3f) %s, hit from %s", s3d::OpName(g_st.op), s3d::ToolName(set.tool),
        h.p.x, h.p.y, h.p.z, set.radius, set.strength, b.strength, s3d::FalloffName(set.falloff), h.src);
}

void StepStroke(const Hover& h, bool final) {
    const double now = NowS();
    const float dt = static_cast<float>(now - g_st.last);
    g_st.last = now;
    std::vector<Dab> dabs;
    Dab d;
    std::optional<V3> wall;  // the brush on the wall's plane
    const auto& cfg = config::Get().sculpt3d;
    float wheel;
    {
        std::lock_guard<std::mutex> l(g_m);
        wheel = g_strokeWheel, g_strokeWheel = 0;
    }
    const float r = s3d::OpRadius(g_st.op, g_st.set.radius);
    if (IsBall(g_st.op)) {
        if (wheel != 0.0f) g_st.extrude.depth.Add(wheel, r, s3d::Len(s3d::Sub(g_st.extrude.head, h.ray_o)));
        s3d::ExtrudeStep(&g_st.extrude, CastRock, h.ray_o, h.ray_d, dt, final, &dabs);
    } else if (g_st.tool == Tool::kGrab) {
        if (wheel != 0.0f) g_st.grab.depth.Add(wheel, r, s3d::Len(s3d::Sub(g_st.grab.last, h.ray_o)));
        if (s3d::GrabStep(&g_st.grab, h.ray_o, h.ray_d, dt, &d)) d.n = g_st.plane_n, dabs.push_back(d);  // (the kernel wants the way the held surface faces)
    } else if (g_st.tool == Tool::kTunnel) {
        s3d::TunnelStep(&g_st.tunnel, h.ray_d, cfg.tunnel_speed * std::max(0.05f, g_st.set.strength), dt, cfg.tunnel_max, &d);
        const float gap = s3d::Len(s3d::Sub(g_st.tunnel.head, g_st.tunnel_dab));
        if (gap >= std::max(0.25f * g_st.set.radius, 0.5f) || (final && gap > 0.01f)) {  // the kernel's capsule joins it to the last dab
            d.a = g_st.tunnel_dab, d.b = d.p = g_st.tunnel.head, d.n = s3d::Mul(s3d::Norm(h.ray_d), -1.0f);
            g_st.tunnel_dab = d.p;
            dabs.push_back(d);
        }
    } else if (V3 at = h.p; g_st.op == Op::kWall ? s3d::WallStep(h.ray_o, h.ray_d, g_st.plane_p, g_st.plane_n, r, &at) : h.valid) {
        s3d::SamplerConfig sc;
        if (g_st.tool == Tool::kOptimize || g_st.tool == Tool::kFlatten || g_st.tool == Tool::kSmooth || g_st.tool == Tool::kNoise) sc.dwell_hz = 6.0f;
        if (g_st.op == Op::kWall) wall = at;
        g_st.sampler.Feed(at, g_st.op == Op::kWall ? g_st.plane_n : h.n, static_cast<float>(now - g_st.t0), g_st.set.radius, sc, &dabs);
    }
    {
        std::lock_guard<std::mutex> l(g_m);
        if (IsBall(g_st.op)) g_ball = g_st.extrude.head, g_ballN = g_st.extrude.n;
        if (wall) g_ball = *wall, g_ballN = g_st.plane_n;
        if (g_st.tool == Tool::kTunnel) {  // the preview: the bore's last two radii up to the head
            g_tunB = g_st.tunnel.head;
            g_tunA = s3d::Sub(g_tunB, s3d::Mul(s3d::Norm(h.ray_d), std::min(g_st.tunnel.length, 2.0f * g_st.set.radius)));
        }
        if (g_st.tool == Tool::kGrab) g_grabA = g_st.grab.anchor, g_grabB = s3d::GrabSurface(g_st.grab, g_st.grab.last, g_st.set.strength);  // the ring sits on the pulled surface
    }
    QueueDabs(dabs);
}

// Placed objects and the stroke (worker, the volume's owner). They stay where they are (moving them would fight the editor's positions
// and its undo); the HUD says which ones THIS stroke buried or left floating, and `s3d state` "objects" counts them. Only a change counts:
// an object resting before the stroke (snapshot at its start, within radius + 40 m of the first dab) and buried / floating after it. So
// building pieces whose pivots sit under the ground or up on a roof anyway, and objects already buried by earlier strokes, say nothing.
struct RestCheck {
    int checked = 0, buried = 0, floating = 0;
    bool answered = false;
    std::string ids;  // the first few oids (state)
};
RestCheck g_rest;  // g_m
std::map<uint64_t, s3d::ObjectRest> g_restBefore;  // worker: the objects near the stroke's start, before its first dab (by RestKey)
// One object: its id AND its user-data word (the copies of one live model share the id, `lo add ... inst` gives each its own word).
uint64_t RestKey(const live_locations::RigidPos& o) { return (static_cast<uint64_t>(o.ud) << 48) ^ o.oid48; }
bool RestOf(const float pos[3], s3d::ObjectRest* r) {
    const double up[3] = {pos[0], pos[1] + s3d::kRestProbeUp, pos[2]}, dn[3] = {pos[0], pos[1] - s3d::kRestProbeDown, pos[2]};
    double fa = 0, fb = 0;
    VolLock vl(VolLock::kRead);
    if (g_k.a.s3d_field(g_k.vol, up, &fa, nullptr) != 0 || g_k.a.s3d_field(g_k.vol, dn, &fb, nullptr) != 0) return false;
    *r = s3d::ClassifyRest(static_cast<float>(fa), static_cast<float>(fb));
    return true;
}
ULONGLONG g_restAt = 0;  // worker: when g_restBefore was taken, and around which point
V3 g_restP;
// `quiet`: the idle refresh (sculpt mode, no stroke, ~1 s): no log line. An empty or unanswered walk keeps a picture taken in the last
// 3 s within 30 m (the location walk can come back empty for a frame, e.g. while a location reloads).
void SnapshotRest(const V3& p, float radius, bool quiet) {
    if (!g_objCheck.load()) {
        g_restBefore.clear();
        return;
    }
    std::vector<live_locations::RigidPos> objs;
    const float pad = radius + 40.0f;
    const bool ok = live_locations::RigidObjectsInBox(p.x - pad, p.z - pad, p.x + pad, p.z + pad, &objs, quiet ? 200 : 1000);  // idle: never hold the worker long
    const ULONGLONG now = GetTickCount64();
    if (!ok || objs.empty()) {
        const float dx = p.x - g_restP.x, dz = p.z - g_restP.z;
        const bool keep = !g_restBefore.empty() && now - g_restAt < 3000 && dx * dx + dz * dz < 30.0f * 30.0f;
        if (!quiet) LOG("sculpt3d_tool: objects before the stroke: walk %s, %s the picture of %llu ms ago (%zu objects)", ok ? "empty" : "unanswered",
                        keep ? "keeping" : "no", static_cast<unsigned long long>(now - g_restAt), g_restBefore.size());
        if (!keep) g_restBefore.clear();
        return;
    }
    std::map<uint64_t, s3d::ObjectRest> m;
    int resting = 0;
    for (const auto& o : objs) {
        s3d::ObjectRest r;
        if (RestOf(o.pos, &r)) m[RestKey(o)] = r, resting += r == s3d::ObjectRest::kResting;
    }
    g_restBefore = std::move(m), g_restAt = now, g_restP = p;
    if (!quiet) LOG("sculpt3d_tool: objects before the stroke: %zu near (%.1f %.1f), %d resting", objs.size(), p.x, p.z, resting);
}
RestCheck CheckObjects(const float bbox[4], float radius) {
    RestCheck rc;
    std::vector<live_locations::RigidPos> objs;
    const float pad = radius + 2.0f;
    if (!live_locations::RigidObjectsInBox(bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad, &objs, 800)) return rc;
    rc.answered = true;
    LOG("sculpt3d_tool: objects after the stroke: %zu in its box, %zu known from its start", objs.size(), g_restBefore.size());
    std::set<uint64_t> copies;  // one placed copy = one count: a live copy's objects share their user-data word, a built object counts alone
    for (const auto& o : objs) {
        const auto before = g_restBefore.find(RestKey(o));
        if (before == g_restBefore.end() || before->second != s3d::ObjectRest::kResting) continue;  // unknown or not resting before
        s3d::ObjectRest r;
        if (!RestOf(o.pos, &r)) continue;
        ++rc.checked;
        if (r == s3d::ObjectRest::kResting) continue;
        const uint64_t copy = o.ud ? (1ull << 63) | (static_cast<uint64_t>(r) << 40) | o.ud : (static_cast<uint64_t>(r) << 48) | o.oid48;
        if (!copies.insert(copy).second) continue;
        (r == s3d::ObjectRest::kBuried ? rc.buried : rc.floating) += 1;
        if (rc.buried + rc.floating <= 8) {
            char b[96];
            snprintf(b, sizeof b, "%s{\"oid\":\"%012llx\",\"ud\":%u,\"rest\":\"%s\"}", rc.ids.empty() ? "" : ",", static_cast<unsigned long long>(o.oid48),
                     o.ud, r == s3d::ObjectRest::kBuried ? "buried" : "floating");
            rc.ids += b;
        }
    }
    return rc;
}

void EndStroke() {
    if (!g_st.on) return;
    g_st.on = false;
    LogRec lr;
    {
        std::vector<char> buf(1 << 20);
        size_t len = 0;
        VolLock vl(VolLock::kChange);
        ApplyDabs();  // the last points (the mesher shows them after this)
        NotDrawing();
        int rc = g_k.a.s3d_stroke_end(g_k.vol, buf.data(), buf.size(), &len);
        std::string line;
        if (rc == 0 && len < buf.size()) {
            line.assign(buf.data(), len);
        } else if (rc == 0) {  // longer than 1 MB: the kernel keeps the last line for this thread
            buf.resize(len + 1);
            if (g_k.a.s3d_last_stroke_json(buf.data(), buf.size(), &len) == 0) line.assign(buf.data(), len);
        }
        if (rc != 0) WarnLocked("KERNEL: " + KernelError());
        int32_t moved = 1;  // (optimize changes the mesh, not the rock)
        if (rc == 0 && !g_st.dabs.empty() && g_st.op != Op::kOptimize) {
            if (g_k.a.s3d_stroke_moved(g_k.vol, s3d::LeastSeen(g_st.op, g_st.set.radius), &moved) != 0) moved = 1;
        }
        // (a stroke that changes no rock, e.g. optimize, has only its dabs)
        bool have_box = s3d::DabsBox(g_st.dabs, g_st.op, s3d::OpRadius(g_st.op, g_st.set.radius), lr.bbox);
        {
            std::lock_guard<std::mutex> l(g_workM);
            if (have_box) g_work.changed.Get(lr.bbox);
        }
        {
            std::lock_guard<std::mutex> l(g_m);
            g_stroking = false;
            if (moved != 1) Warn(s3d::NoChangeWarning(g_st.op, g_st.dabs[0].n.y, moved == 2), 6000);
            if (line.empty() || !have_box) return;  // no dab, or no rock changed: the kernel recorded nothing
            lr.n = g_nextN++;
            lr.json = s3d::WithMeta(line, lr.n, lr.bbox);
            g_log.push_back(lr);
            g_redo.clear();
            ++g_strokes;
            LOG("sculpt3d_tool: stroke %llu %s: %zu dabs, bbox (%.1f %.1f)-(%.1f %.1f), %.2f s, %zu bytes", static_cast<unsigned long long>(lr.n),
                s3d::OpName(g_st.op), g_st.dabs.size(), lr.bbox[0], lr.bbox[1], lr.bbox[2], lr.bbox[3], NowS() - g_st.t0, lr.json.size());
            editor_link::PushEvent("{\"ev\":\"s3d\",\"what\":\"stroke\",\"rec\":" + lr.json + "}");  // without an editor nobody listens
            if (!g_editorOwned) WriteLocalLog();
        }
        std::set<PatchKey> k9;
        MeshedPatches(lr.bbox[0], lr.bbox[1], lr.bbox[2], lr.bbox[3], &k9);
        QueueLod10(k9);  // (S3D far LODs)
    }
    if (!g_objCheck.load()) return;
    const float radius = g_st.set.radius;
    const RestCheck rest = CheckObjects(lr.bbox, radius);  // a game job (up to 0.8 s): nothing is held meanwhile
    std::lock_guard<std::mutex> l(g_m);
    g_rest = rest;
    const std::string w = s3d::RestWarning(rest.buried, rest.floating);
    if (!w.empty()) Warn(w, 8000);
}

std::string ReadFileText(const std::string& path, std::string* text) {
    std::ifstream f(ResolvePath(path), std::ios::binary);
    if (!f) return "cannot read " + path;
    std::ostringstream ss;
    ss << f.rdbuf();
    *text = ss.str();
    return "";
}

std::vector<LogRec> LinesOf(const std::string& text, int* skipped) {
    std::vector<LogRec> out;
    std::istringstream is(text);
    std::string line;
    while (std::getline(is, line)) {
        while (!line.empty() && (line.back() == '\r' || line.back() == ' ')) line.pop_back();
        if (line.empty()) continue;
        LogRec r;
        if (ParseLogLine(line, &r)) {
            out.push_back(r);
        } else if (line[0] == '{' && line.find("\"dabs\"") != std::string::npos) {  // the kernel's own record (a corpus / Python log): numbered in order
            r.n = (out.empty() ? 0 : out.back().n) + 1;
            RawBox(line, "bbox", r.bbox);  // (without one a load meshes the patches the strokes changed, not those that only see them)
            r.json = line;
            out.push_back(r);
        } else {
            ++*skipped;
        }
    }
    return out;
}

std::string ReadRoads(const std::string& path, RoadStrokes* out) {
    std::string text;
    const std::string e = ReadFileText(path, &text);
    if (!e.empty()) return e;
    int skipped = 0;
    out->recs = LinesOf(text, &skipped);
    if (skipped) return std::to_string(skipped) + " line(s) of " + path + " are no strokes";
    for (const auto& r : out->recs) {
        double flags = 0;
        (RawNum(r.json, "flags", &flags) && (static_cast<int>(flags) & 4) ? out->beds : out->bores) += r.json + "\n";
    }
    return "";
}

std::string LogText() {
    std::string text;
    std::lock_guard<std::mutex> l(g_m);
    for (const auto& r : g_log) text += r.json + "\n";
    return text;
}

// The volume anew: the roads' tunnels, the strokes of `log`, the roads' beds over them (the build's order: a bed is laid on whatever stroke comes under it).
// `own`: the patches the strokes of `log` changed. Returns why it failed (the strokes before that one are in), "" = done.
std::string Replay(const std::string& log, std::set<PatchKey>* own = nullptr) {
    std::string e;
    g_k.a.s3d_clear(g_k.vol);
    if (g_k.a.s3d_replay(g_k.vol, g_roads.bores.c_str(), nullptr) != 0) e = "the roads' tunnels: " + KernelError();
    if (g_k.a.s3d_beds(g_k.vol, g_roads.beds.c_str()) != 0) e = "the roads' beds: " + KernelError();
    PatchesOfChunks(g_k.a.s3d_changed_chunks);  // (what the roads changed is told)
    if (g_k.a.s3d_replay(g_k.vol, log.c_str(), nullptr) != 0) e = KernelError();
    if (own) *own = PatchesOfChunks(g_k.a.s3d_changed_chunks);
    return e;
}

std::string Ok(const std::string& fields) { return "{\"ok\":true" + (fields.empty() ? "" : "," + fields) + "}"; }

// `PATH N1 .. Nk`: the numbers are the last `min_n`..`max_n` words; everything before them is the path (it may hold spaces). False = too few.
bool PathAndNumbers(const std::string& arg, size_t min_n, size_t max_n, std::string* path, std::vector<std::string>* nums) {
    std::vector<std::string> w;
    {
        std::istringstream as(arg);
        for (std::string x; as >> x;) w.push_back(x);
    }
    auto numeric = [](const std::string& x) {
        char* end;
        strtod(x.c_str(), &end);
        return !x.empty() && *end == 0;
    };
    size_t n = 0;
    while (n < w.size() && n < max_n && numeric(w[w.size() - 1 - n])) ++n;
    if (n < min_n || w.size() <= n) return false;
    const size_t first = w.size() - n;
    *path = w[0];
    for (size_t i = 1; i < first; ++i) *path += " " + w[i];
    nums->assign(w.begin() + first, w.end());
    return true;
}

std::string PatchList(const std::set<PatchKey>& s) {
    std::string o = "[";
    for (const auto& k : s) o += (o.size() > 1 ? ",[" : "[") + std::to_string(k.first) + "," + std::to_string(k.second) + "]";
    return o + "]";
}

// `ground_region PATH COLS ROWS X0 Z0 STEP KEY` (s3d-live-terrain): the editor's live heights (road grading, the ground brush) over part of the
// kernel's ground. The log is replayed when a stored brick was made over the changed ground (as the bake replays it over its ground), and the
// sculpted LOD 9 patches that read it are meshed again through SubmitPatches. `held` = every LOD 9 patch the sculpt shows (its swaps): live
// terrain leaves those to this path (its array diff is for the file's mesh). Worker thread.
std::string GroundRegion(const std::string& arg) {
    std::string path;
    std::vector<std::string> n;
    if (!PathAndNumbers(arg, 6, 6, &path, &n)) return Err("usage: s3d ground_region PATH COLS ROWS X0 Z0 STEP KEY");
    const int64_t cols = _strtoi64(n[0].c_str(), nullptr, 10), rows = _strtoi64(n[1].c_str(), nullptr, 10);
    const double x0 = strtod(n[2].c_str(), nullptr), z0 = strtod(n[3].c_str(), nullptr), step = strtod(n[4].c_str(), nullptr);
    const uint64_t key = _strtoui64(n[5].c_str(), nullptr, 10);
    if (cols < 1 || rows < 1 || cols * rows > (int64_t{1} << 26) || !(step > 0)) return Err("bad region size / step");
    const double t0 = NowS();
    std::vector<float> h(static_cast<size_t>(cols * rows));
    {
        std::ifstream f(ResolvePath(path), std::ios::binary);
        if (!f) return Err("cannot read " + path);
        f.read(reinterpret_cast<char*>(h.data()), static_cast<std::streamsize>(h.size() * sizeof(float)));
        if (f.gcount() != static_cast<std::streamsize>(h.size() * sizeof(float))) return Err("the file is shorter than COLS x ROWS f32");
    }
    double ch[4] = {0, 0, -1, -1};
    int32_t stale = 0;
    if (g_k.a.s3d_ground_region(g_k.vol, h.data(), cols, rows, x0, z0, step, key, ch, &stale) != 0) return Err("s3d_ground_region: " + KernelError());
    const bool changed = ch[2] >= ch[0];
    bool replayed = false;
    std::set<PatchKey> meshed;
    if (changed) {
        std::set<PatchKey> around;  // a patch's mesh reads the ground past its rim, too (asked before and after a replay: both volumes' rock)
        const auto reached = [&] {
            MeshedPatches(static_cast<float>(ch[0]), static_cast<float>(ch[1]), static_cast<float>(ch[2]), static_cast<float>(ch[3]), &around);
        };
        reached();
        if (stale) {  // the bricks near the change were made over the old ground: the whole log again over the new one (the bake's order)
            const std::string e = Replay(LogText());
            if (!e.empty()) return Err("replay over the new ground: " + e);
            replayed = true;
            std::lock_guard<std::mutex> l(g_m);
            if (!g_editorOwned) g_redo.clear();  // (the kernel's redo stack went with the replay; the editor redoes with `apply`)
        }
        if (replayed) reached();
        const std::set<PatchKey> sculpted = SculptedPatches();
        for (const auto& k : around) {
            if (sculpted.count(k) || g_touched.count(k)) meshed.insert(k);
        }
        Refresh(meshed);  // (a patch the replay left without sculpt goes back to its file there)
    }
    const std::set<PatchKey>& held = g_touched;  // every LOD 9 patch the sculpt shows now (the editor keeps the whole set)
    const double ms = (NowS() - t0) * 1000.0;
    LOG("sculpt3d_tool: ground region %lldx%lld at (%.0f, %.0f): %s%s, %zu patch(es) meshed, %zu held, %.1f ms", static_cast<long long>(cols),
        static_cast<long long>(rows), x0, z0, changed ? "changed" : "unchanged", replayed ? ", log replayed" : "", meshed.size(), held.size(), ms);
    char b[256];
    if (changed) snprintf(b, sizeof b, "\"changed\":[%.3f,%.3f,%.3f,%.3f]", ch[0], ch[1], ch[2], ch[3]);
    else snprintf(b, sizeof b, "\"changed\":null");
    char t[64];
    snprintf(t, sizeof t, ",\"ms\":%.1f", ms);
    return Ok(std::string(b) + ",\"stale\":" + (stale ? "true" : "false") + ",\"replayed\":" + (replayed ? "true" : "false") + ",\"meshed\":" +
              PatchList(meshed) + ",\"held\":" + PatchList(held) + t);
}

// `roads [--load] PATH`: the roads' strokes as they are now, in place of the last ones. `--load`: the terrain files the game has are made with them, and a `load` follows:
// kept for that. Without it they go in at once, and what they change is meshed: a road that moved, or a stroke that changed the ground under it.
std::string Roads(std::string arg) {
    const bool load = arg.rfind("--load ", 0) == 0;
    if (load) arg.erase(0, 7);
    const double t0 = NowS();
    RoadStrokes now;
    std::string e = ReadRoads(arg, &now);
    if (!e.empty()) return Err(e);
    std::set<PatchKey> keys;
    if (!load) {
        std::set<std::string> was;  // the lines only one of the two has: what they reach, before and after
        for (const auto& r : g_roads.recs) was.insert(r.json);
        std::vector<LogRec> moved;
        for (const auto& r : now.recs) {
            if (!was.erase(r.json)) moved.push_back(r);
        }
        for (const auto& r : g_roads.recs) {
            if (was.count(r.json)) moved.push_back(r);
        }
        const bool bores = now.bores != g_roads.bores;
        if (bores) {  // (the strokes lie on the tunnels: all of them again)
            std::lock_guard<std::mutex> l(g_m);
            moved.insert(moved.end(), g_log.begin(), g_log.end());
        }
        const auto reached = [&] {
            for (const auto& r : moved) MeshedPatches(r.bbox[0], r.bbox[1], r.bbox[2], r.bbox[3], &keys);
        };
        reached();
        if (bores) {
            g_roads = now;
            g_meshed.clear();
            e = Replay(LogText());
            std::lock_guard<std::mutex> l(g_m);
            if (!g_editorOwned) g_redo.clear();
        } else if (now.beds != g_roads.beds && g_k.a.s3d_beds(g_k.vol, now.beds.c_str()) != 0) {
            e = "the roads' beds: " + KernelError();
        }
        if (!e.empty()) return Err(e);
        reached();
        Refresh(keys);
        QueueLod10(keys);
        LOG("sculpt3d_tool: roads: %zu stroke(s), %zu changed%s, %zu patch(es), %.1f ms", now.recs.size(), moved.size(), bores ? " (log replayed)" : "", keys.size(),
            (NowS() - t0) * 1000.0);
    }
    g_roads = std::move(now);
    return Ok("\"roads\":" + std::to_string(g_roads.recs.size()) + ",\"patches\":" + std::to_string(keys.size()));
}

std::string RunCommand(const std::string& c) {
    std::istringstream is(c);
    std::string verb, arg;
    is >> verb;
    std::getline(is, arg);
    while (!arg.empty() && arg.front() == ' ') arg.erase(arg.begin());
    if (!KernelLoad()) return Err(g_k.why);
    if (g_st.on) EndStroke();
    VolLock vl(VolLock::kChange);
    if (verb == "roads") return Roads(arg);
    if (verb != "undo" && verb != "redo") g_meshed.clear();  // (another ground, another log: the searches kept are not those of the patches now)
    if (verb == "ground") {  // ground PATH COLS ROWS X0 Z0 STEP NORTH_UP KEY [VOXEL]
        // the numbers are the last 7 (or 8 with VOXEL) words; everything before them is the path (it may hold spaces)
        std::string path;
        std::vector<std::string> w;
        if (!PathAndNumbers(arg, 7, 8, &path, &w)) return Err("usage: s3d ground PATH COLS ROWS X0 Z0 STEP NORTH_UP KEY [VOXEL]");
        GroundGrid g;
        g.cols = _strtoi64(w[0].c_str(), nullptr, 10), g.rows = _strtoi64(w[1].c_str(), nullptr, 10);
        g.x0 = strtod(w[2].c_str(), nullptr), g.z0 = strtod(w[3].c_str(), nullptr), g.step = strtod(w[4].c_str(), nullptr);
        g.north_up = atoi(w[5].c_str());
        g.key = _strtoui64(w[6].c_str(), nullptr, 10);
        if (w.size() == 8) g.voxel = strtod(w[7].c_str(), nullptr);
        if (g.cols < 2 || g.rows < 2 || g.cols * g.rows > (int64_t{1} << 28) || !(g.step > 0)) return Err("bad grid size / step");
        std::ifstream f(ResolvePath(path), std::ios::binary);
        if (!f) return Err("cannot read " + path);
        g.h.resize(static_cast<size_t>(g.cols * g.rows));
        f.read(reinterpret_cast<char*>(g.h.data()), static_cast<std::streamsize>(g.h.size() * sizeof(float)));
        if (f.gcount() != static_cast<std::streamsize>(g.h.size() * sizeof(float))) return Err("the file is shorter than COLS x ROWS f32");
        const std::string e = SetGround(std::move(g));
        if (!e.empty()) return Err(e);
        char b[160];
        snprintf(b, sizeof b, "\"ground\":{\"cols\":%lld,\"rows\":%lld,\"key\":%llu},\"voxel\":%.3f", static_cast<long long>(g_ground.cols),
                 static_cast<long long>(g_ground.rows), static_cast<unsigned long long>(g_ground.key), g_k.voxel);
        return Ok(b);
    }
    if (verb == "ground_region") return GroundRegion(arg);
    if (verb == "preview") {  // preview PATH (S3D-B's preview.json) | preview off
        if (arg == "off") {  // the kernel's default mesher values again (the ground stays)
            g_k.popts_set = false;
            return Ok("\"preview\":false");
        }
        s3d_preview_opts o{};
        std::string path = arg;
        if (g_k.a.s3d_preview_load(g_k.vol, path.c_str(), &o) != 0) return Err("s3d_preview_load: " + KernelError());
        std::string perr;  // (the sculpt works without the converter's tables; a swap says itself when there is no converter)
        if (!sculpt3d_live::LoadPreview(path, &perr)) LOG("sculpt3d: preview materials: %s", perr.c_str());
        g_k.popts = o, g_k.popts_set = true, g_k.ground = true;  // the preview file brings the build's ground
        std::string text;
        if (ReadFileText(path, &text).empty()) {
            std::lock_guard<std::mutex> l(g_gboxM);
            g_gbox = s3d::GroundBoxOfPreview(text);
        }
        char b[160];
        snprintf(b, sizeof b, "\"preview\":true,\"budget\":%lld,\"tol\":%.3f,\"directions\":%d", static_cast<long long>(o.budget), o.tol, o.directions);
        return Ok(b + (perr.empty() ? std::string() : ",\"materials_error\":" + Q(perr)));
    }
    if (verb == "undo" || verb == "redo") {
        uint64_t n = 0;
        std::set<PatchKey> extra;
        LogRec was;
        {
            std::lock_guard<std::mutex> l(g_m);
            if (verb == "undo") {
                if (g_log.empty()) return Err("nothing to undo");
                if (!arg.empty() && std::to_string(g_log.back().n) != arg) return Err("not newest (newest is " + std::to_string(g_log.back().n) + ")");
                was = g_log.back();
            } else {
                if (g_redo.empty()) return Err("nothing to redo");
                was = g_redo.back();
            }
            n = was.n;
        }
        MeshedPatches(was.bbox[0], was.bbox[1], was.bbox[2], was.bbox[3], &extra);  // (what the rock still there sets now, and below what sets it afterwards)
        int32_t done = 0;
        const int rc = verb == "undo" ? g_k.a.s3d_undo(g_k.vol, &done) : g_k.a.s3d_redo(g_k.vol, &done);
        if (rc != 0) return Err(KernelError());
        if (!done) return Err("the kernel had nothing to " + verb + " (history out of step: s3d load rebuilds it)");
        {
            std::lock_guard<std::mutex> l(g_m);
            LogRec r;
            if (verb == "undo") {
                r = g_log.back();
                g_log.pop_back();
                g_redo.push_back(r);
            } else {
                r = g_redo.back();
                g_redo.pop_back();
                g_log.push_back(r);
            }
            MeshedPatches(r.bbox[0], r.bbox[1], r.bbox[2], r.bbox[3], &extra);
            if (!g_editorOwned) WriteLocalLog();
            Note((verb == "undo" ? "UNDO STROKE " : "REDO STROKE ") + std::to_string(n));
        }
        Refresh(extra);
        QueueLod10(extra);  // the LOD 10 parents (S3D far LODs)
        return Ok("\"" + verb + "\":" + std::to_string(n));
    }
    if (verb == "clear") {  // the volume empty again, every patch this session swapped back to its file, the history gone
        {
            std::lock_guard<std::mutex> l(g_m);
            if (g_editorOwned && arg != "force") return Err("the editor owns the history: clear the sculpt in the editor (or s3d clear force)");
        }
        std::set<PatchKey> extra = g_touched;
        const std::set<PatchKey> was = SculptedPatches();
        extra.insert(was.begin(), was.end());
        const std::string e = Replay("");  // (the roads stay)
        if (!e.empty()) return Err("clear: " + e);
        size_t dropped;
        {
            std::lock_guard<std::mutex> l(g_m);
            dropped = g_log.size();
            g_log.clear(), g_redo.clear();  // numbers go on from g_nextN (an editor never sees one number twice)
            if (!g_editorOwned) WriteLocalLog();
            Note("SCULPT CLEARED");
        }
        Refresh(extra);
        QueueLod10(extra);  // the LOD 10 parents (S3D far LODs)
        return Ok("\"cleared\":" + std::to_string(dropped) + ",\"patches\":" + std::to_string(extra.size()));
    }
    if (verb == "load" || verb == "apply") {
        // `load --baked PATH`: the editor says the installed terrain files were built from exactly this log. The kernel still replays it (the
        // next stroke, undo and the brush's hit need the volume), but nothing is swapped: the game shows the files, and a patch this session had
        // swapped goes back to its file (the same shape, baked). Before: every connect re-meshed and swapped every sculpted patch over its own
        // bake, before the patches had streamed in (one default material: sand, 2026-11-21).
        bool baked = false;
        if (verb == "load" && arg.rfind("--baked ", 0) == 0) baked = true, arg.erase(0, 8);
        std::string text;
        std::string e = ReadFileText(arg, &text);
        if (!e.empty()) return Err(e);
        int skipped = 0;
        std::vector<LogRec> recs = LinesOf(text, &skipped);
        std::set<PatchKey> extra = g_touched;  // a load may leave patches without sculpt: they go back to their file
        int failed = 0;
        std::string first;
        std::set<PatchKey> own;  // (a patch with nothing but the roads' strokes shows its file)
        if (verb == "load") {
            first = Replay(text, &own);
            failed = !first.empty();
        } else {
            for (const auto& r : recs) {
                if (g_k.a.s3d_apply_json(g_k.vol, r.json.c_str()) != 0 && !failed++) first = KernelError();
            }
        }
        size_t total;
        {
            std::lock_guard<std::mutex> l(g_m);
            if (verb == "load") {
                g_log = recs;
                g_editorOwned = true;  // the editor's handshake: it owns the history from now on
            } else {
                g_log.insert(g_log.end(), recs.begin(), recs.end());
            }
            g_redo.clear();
            uint64_t mx = 0;
            for (const auto& r : g_log) mx = std::max(mx, r.n);
            g_nextN = mx + 1;
            total = g_log.size();
        }
        for (const auto& r : recs) {
            if (r.bbox[2] > r.bbox[0] || r.bbox[3] > r.bbox[1]) MeshedPatches(r.bbox[0], r.bbox[1], r.bbox[2], r.bbox[3], &extra);
        }
        size_t reverted = 0;
        if (baked) {
            // (a patch whose finished version replaced this session's mesh shows the installed file already: a reload would flash the far terrain)
            for (const auto& [lod, set] : {std::pair{9, &g_touched}, std::pair{10, &g_touched10}})
                for (const auto& k : *set)
                    if (sculpt3d_live::ShowsLiveMesh(lod, k.first, k.second))
                        sculpt3d_live::Handle({"s3d", "revert", std::to_string(lod), std::to_string(k.first), std::to_string(k.second)}), ++reverted;
            g_touched.clear(), g_touched10.clear();
            std::lock_guard<std::mutex> l(g_m);
            g_patchQuads.clear();
            LOG("sculpt3d_tool: load of %zu strokes, baked in the installed files: nothing swapped, %zu earlier swap(s) back to their files", total,
                reverted);
        } else {
            extra.insert(own.begin(), own.end());
            Refresh(extra);
            QueueLod10(extra);  // the LOD 10 parents (S3D far LODs)
        }
        char b[240];
        snprintf(b, sizeof b, "\"strokes\":%zu,\"read\":%zu,\"skipped\":%d,\"next_n\":%llu,\"ground\":%s,\"baked\":%s,\"reverted\":%zu", total, recs.size(),
                 skipped, static_cast<unsigned long long>(g_nextN), g_k.ground ? "true" : "false", baked ? "true" : "false", reverted);
        if (failed) return "{\"ok\":false,\"error\":" + Q(verb + ": " + first) + "," + b + "}";
        return Ok(b);
    }
    return Err("unknown worker command " + verb);
}

struct CmdIo {
    std::string cmd, reply;
};
void RunCmdThunk(void* p) {
    auto* io = static_cast<CmdIo*>(p);
    io->reply = RunCommand(io->cmd);
}
struct TickIo {
    const Input* in;
    const Hover* h;
    const gizmo::View* view;
    bool lmb, prev_lmb, ctrl;
};
// The Paint tool's tick (sculpt3d_paint). False = another tool is chosen, and no paint stroke is drawn.
bool TickPaint(const Hover& h, bool lmb, bool prev_lmb, bool ctrl) {
    sculpt3d_paint::Tick t;
    {
        std::lock_guard<std::mutex> l(g_m);
        if (g_st.on || (g_set.tool != Tool::kPaint && !sculpt3d_paint::Drawing())) return false;
        t.radius = s3d::OpRadius(Op::kPaint, g_set.radius), t.strength = std::min(g_set.strength, 1.0f), t.falloff = g_set.falloff;
        t.erase = CurrentOp(g_set, ctrl) == Op::kErase;
    }
    const bool before = sculpt3d_paint::Drawing();
    t.valid = h.valid, t.p = h.p, t.n = h.n, t.lmb = lmb, t.pressed = lmb && !prev_lmb, t.now = NowS();
    const std::string w = sculpt3d_paint::OnTick(t, CastRock);
    const bool now = sculpt3d_paint::Drawing();
    std::lock_guard<std::mutex> l(g_m);
    if (!w.empty()) Warn(w);
    if (now && !before) g_strokeOp = t.erase ? Op::kErase : Op::kPaint;
    if (before && !now) ++g_strokes;
    g_stroking = now;
    return true;
}
void TickBody(const Input& in, const Hover& h, const gizmo::View& view, bool lmb, bool prev_lmb, bool ctrl) {
    if (TickPaint(h, lmb, prev_lmb, ctrl)) return;
    if (!lmb && !g_st.on && h.valid && g_k.vol && g_objCheck.load()) {  // idle in sculpt mode: the objects near the cursor, ~1 s old at most
        static ULONGLONG last = 0;
        const ULONGLONG now = GetTickCount64();
        if (now - last > 1000) {
            last = now;
            SnapshotRest(h.p, 10.0f, true);
        }
    }
    if (!lmb && !g_st.on && h.valid && g_k.vol) {  // idle over a sculpt: its patch's searches ready, so the first dab shows at once
        static ULONGLONG last = 0;
        const ULONGLONG now = GetTickCount64();
        if (now - last > 250) {
            last = now;
            float r;
            {
                std::lock_guard<std::mutex> l(g_m);
                r = 3.0f * g_set.radius;
            }
            {
                std::lock_guard<std::mutex> l(g_workM);
                g_work.hover = true, g_work.at = h.p, g_work.radius = r;
            }
            g_workCv.notify_one();
        }
    }
    if (lmb && !prev_lmb && !g_st.on) {
        if (!g_k.vol) {
            WarnLocked("KERNEL NOT LOADED: " + g_k.why);
        } else if (!g_k.ground) {
            WarnLocked("NO GROUND YET: THE EDITOR SENDS IT ON CONNECT (OR s3d ground ...)");
        } else if (!h.valid) {
            std::lock_guard<std::mutex> l(g_m);
            Note("NOTHING UNDER THE CURSOR");
        } else {
            BeginStroke(in, h, view, ctrl);
        }
    }
    if (g_st.on) {
        StepStroke(h, !lmb);  // on the release tick too: the last bit of the path
        if (!lmb) EndStroke();
    }
}
void TickThunk(void* p) {
    auto* t = static_cast<TickIo*>(p);
    TickBody(*t->in, *t->h, *t->view, t->lmb, t->prev_lmb, t->ctrl);
}
// SEH around kernel / swap work: an access violation in a foreign DLL stops the stroke, not the game. No unwinding objects here.
bool SehCall(void (*fn)(void*), void* p) {
    __try {
        fn(p);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        LOG("sculpt3d_tool: exception 0x%08lx caught in the worker", GetExceptionCode());
        return false;
    }
}

// One round of the mesher: the newest first, one kind of work a round.
void MesherRound(void*) {
    const double t0 = NowS();
    std::set<PatchKey> lod9, lod10;
    bool fresh, hover;
    V3 at;
    float r;
    const auto look = [&] {
        std::lock_guard<std::mutex> l(g_workM);
        fresh = g_work.begin || !g_work.dabs.empty();
        if (!fresh) lod9.swap(g_work.lod9);
        if (!fresh && lod9.empty() && !g_work.drawing) lod10.swap(g_work.lod10);
        hover = !fresh && lod9.empty() && lod10.empty() && g_work.hover;
        at = g_work.at, r = g_work.radius;
        if (hover) g_work.hover = false;
    };
    look();
    if (fresh) {
        VolLock vl(VolLock::kChange);
        ApplyDabs();
    }
    if (fresh) look();
    VolLock vl(VolLock::kRead);
    if (!g_k.vol) return;
    if (!lod9.empty()) {
        SubmitPatches(lod9);
        const double ms = (NowS() - t0) * 1000.0;
        std::lock_guard<std::mutex> l(g_m);
        g_stepMs = ms, g_stepMax = std::max(g_stepMax, ms), ++g_steps;
    } else if (!lod10.empty()) {
        SubmitLod10(lod10);
    } else if (hover) {
        std::set<PatchKey> around;
        MeshedPatches(at.x - r, at.z - r, at.x + r, at.z + r, &around, at.y - r);
        const std::set<PatchKey> sculpted = SculptedPatches();
        const auto sq = world_size::WorldSquare();
        for (const auto& k : around) {
            if (!sculpted.count(k) || !g_meshed.insert(k).second) continue;
            PreviewArrays o;
            std::string why;
            ReadPreview(9, k, sq.origin_x + 512.0 * k.first, sq.origin_z + 512.0 * k.second, &o, &why);  // (for its searches, and to know the patch again: StaysAsItIs)
            if (!why.empty()) g_owed.insert(k);
            std::lock_guard<std::mutex> l(g_workM);
            g_work.hover = true;  // one a round: a stroke that starts now waits for one patch at most
            break;
        }
    }
}

void Mesher() {
    LOG("sculpt3d_tool: mesher thread %lu", GetCurrentThreadId());
    for (;;) {
        {
            std::unique_lock<std::mutex> l(g_workM);
            g_workCv.wait(l, [] { return g_work.begin || !g_work.dabs.empty() || !g_work.lod9.empty() || g_work.hover || (!g_work.lod10.empty() && !g_work.drawing); });
        }
        if (SehCall(&MesherRound, nullptr)) continue;
        VolLock::Abandon();
        g_strokeLost = true;
        {
            std::lock_guard<std::mutex> l(g_workM);
            g_work = Work();
        }
        WarnLocked("EXCEPTION IN THE KERNEL / SWAP: STROKE STOPPED (SEE JC3MOD.LOG)");
    }
}

// `s3d roads PATH`: it comes while the user goes on sculpting.
bool WaitsForStroke(const std::string& cmd) { return cmd.rfind("roads ", 0) == 0 && cmd.rfind("roads --load ", 0) != 0; }

void Worker() {
    LOG("sculpt3d_tool: worker thread %lu", GetCurrentThreadId());
    double next = NowS();
    bool prev_lmb = false;
    for (;;) {
        std::string cmd;
        uint64_t id = 0;
        bool have_cmd = false;
        Input in;
        Script sc;
        bool on;
        {
            std::unique_lock<std::mutex> l(g_m);
            const double hz = std::max(5.0, static_cast<double>(config::Get().sculpt3d.rate_hz));
            const double wait = std::max(0.0, next - NowS());
            const auto due = [] {  // (a command ends the stroke that is drawn; the roads' strokes wait for its end)
                return std::find_if(g_cmds.begin(), g_cmds.end(), [](const auto& c) { return !g_st.on || !WaitsForStroke(c.second); });
            };
            g_cv.wait_for(l, std::chrono::microseconds(static_cast<long long>((g_on ? wait : 0.25) * 1e6)), [&] { return due() != g_cmds.end(); });
            if (const auto c = due(); c != g_cmds.end()) {
                id = c->first;
                cmd = c->second;
                g_cmds.erase(c);
                have_cmd = true;
            }
            in = g_in;
            sc = g_script;
            on = g_on && level_design::IsOn();
            if (NowS() >= next) next = NowS() + 1.0 / hz;
        }
        if (have_cmd) {
            CmdIo io{cmd, ""};
            if (!SehCall(&RunCmdThunk, &io)) VolLock::Abandon(), io.reply = Err("exception in the kernel / swap (caught; see jc3mod.log)");
            PublishKernel();
            std::lock_guard<std::mutex> l(g_m);
            if (id) g_replies[id] = io.reply;
            else if (WaitsForStroke(cmd) && io.reply.rfind("{\"ok\":false", 0) == 0) LOG("sculpt3d_tool: %s: %s", cmd.c_str(), io.reply.c_str()), Warn("THE ROADS' GROUND IS NOT SHOWN: SEE JC3MOD.LOG", 6000);
            g_cv.notify_all();
            continue;
        }
        if (!on) {
            if (g_st.on) EndStroke();
            if (sculpt3d_paint::Drawing()) {
                sculpt3d_paint::EndNow();
                std::lock_guard<std::mutex> l(g_m);
                g_stroking = false;
            }
            prev_lmb = false;
            continue;
        }
        const double t0 = NowS();
        KernelLoad();
        PublishKernel();
        gizmo::View view;
        if (!ViewOf(in, &view)) continue;
        // the cursor: a script, the mouse (mouse mode) or the crosshair
        float px = view.w * 0.5f, py = view.h * 0.5f;
        const bool drawing = g_st.on || sculpt3d_paint::Drawing();
        bool lmb = in.lmb && in.focus && !(in.over_ui && !drawing);
        bool ctrl = in.ctrl;
        if (sc.on) {
            const double gone = t0 - sc.t0 - sc.hold;
            const float t = gone < 0 ? 0.0f : sc.secs > 0 ? std::min(1.0f, static_cast<float>(gone / sc.secs)) : 1.0f;
            const float at = t * static_cast<float>(sc.at.size() - 1);
            const size_t i = std::min(sc.at.size() - 2, static_cast<size_t>(at));
            const float f = at - static_cast<float>(i);
            px = (sc.at[i][0] + (sc.at[i + 1][0] - sc.at[i][0]) * f) * view.w, py = (sc.at[i][1] + (sc.at[i + 1][1] - sc.at[i][1]) * f) * view.h;
            lmb = gone <= sc.secs + 0.05;
            ctrl = sc.inv;
            const float turned = std::trunc(sc.wheel * t);
            std::lock_guard<std::mutex> l(g_m);
            if (g_stroking) g_strokeWheel += turned - g_script.turned, g_script.turned = turned;
            if (!lmb) g_script.on = false;
        } else if (in.mouse_mode) {
            px = in.x, py = in.y;
            if (!in.inside && !drawing) lmb = false;
        }
        float o[3], d[3];
        if (!gizmo::RayPx(view, px, py, o, d)) continue;
        Hover h;
        {
            struct HitIo {
                V3 o, d;
                float u, v;
                Hover* h;
            } hio{{o[0], o[1], o[2]}, {d[0], d[1], d[2]}, px / view.w, py / view.h, &h};
            if (!SehCall([](void* p) {
                    auto* x = static_cast<HitIo*>(p);
                    *x->h = FindHit(x->o, x->d, x->u, x->v);
                }, &hio)) {
                VolLock::Abandon();
                h = Hover();
            }
        }
        {
            std::lock_guard<std::mutex> l(g_m);
            g_hover = h;
        }
        TickIo tio{&in, &h, &view, lmb, prev_lmb, ctrl};
        if (g_strokeLost.exchange(false) && g_st.on) EndStroke();  // (what the kernel has of it stays, and is recorded)
        if (!SehCall(&TickThunk, &tio)) {
            VolLock::Abandon();
            g_st.on = false, NotDrawing();
            std::lock_guard<std::mutex> l(g_m);
            g_stroking = false;
            Warn("EXCEPTION IN THE KERNEL / SWAP: STROKE STOPPED (SEE JC3MOD.LOG)");
        }
        prev_lmb = lmb;
        const double ms = (NowS() - t0) * 1000.0;
        std::lock_guard<std::mutex> l(g_m);
        g_tickMs = ms;
        g_tickMax = std::max(g_tickMax, ms);
        ++g_ticks;
    }
}

void EnsureWorker() {
    bool expected = false;
    if (g_worker.compare_exchange_strong(expected, true)) std::thread(Worker).detach(), std::thread(Mesher).detach();
}

// Queues a worker command and waits for its reply (any channel thread; never the game or camera thread).
std::string WorkerCall(const std::string& cmd, int timeout_ms = 60000) {
    EnsureWorker();
    std::unique_lock<std::mutex> l(g_m);
    const uint64_t id = g_cmdNext++;
    g_cmds.push_back({id, cmd});
    g_cv.notify_all();
    if (!g_cv.wait_for(l, std::chrono::milliseconds(timeout_ms), [&] { return g_replies.count(id) != 0; })) {
        return Err("timed out waiting for the sculpt worker");
    }
    std::string r = g_replies[id];
    g_replies.erase(id);
    return r;
}

bool Enabled() { return config::Get().sculpt3d.enabled; }

bool g_plantsHidden = false;  // g_m: V hid plants and trees in sculpt mode (toggles::SetFoliage)

void SetOn(bool on) {  // g_m held
    if (g_on == on) return;
    g_on = on;
    if (!on) g_hover.valid = false;  // the worker updates the hover only in sculpt mode: no stale hit in `s3d state` / the brush afterwards
    if (!on && g_plantsHidden) {     // V hid the plants for sculpting: they come back with the game view
        g_plantsHidden = false;
        toggles::SetFoliage(true);
    }
    place_tool::SetSuppressed(on);  // S3D-P: the placer ends placing / carrying and ignores input while sculpting
    LOG("sculpt3d_tool: sculpt mode %s", on ? "on" : "off");
    Note(on ? "SCULPT MODE (B: OFF, 1-0: TOOLS, P: PAINT, WHEEL: RADIUS)" : "SCULPT MODE OFF");
    PushState();
    g_cv.notify_all();
}

Op OpNow() { return CurrentOp(g_set, g_in.ctrl); }  // g_m held

std::string SetFromArgs(const std::vector<std::string>& a, size_t from) {  // g_m held
    for (size_t i = from; i < a.size(); ++i) {
        const size_t eq = a[i].find('=');
        if (eq == std::string::npos) return "expected KEY=VALUE, got " + a[i];
        const std::string k = a[i].substr(0, eq), v = a[i].substr(eq + 1);
        if (k == "tool") {
            Tool t;
            bool inv;
            if (!s3d::ToolFromName(v, &t, &inv)) return "unknown tool " + v;
            SetTool(t);
            if (inv) g_set.inv = true;
        } else if (k == "radius") {
            const float r = strtof(v.c_str(), nullptr);
            if (!(r > 0.05f) || !std::isfinite(r)) return "radius must be > 0.05";
            if (r > s3d::LimitsOf(g_set.tool).r_max) Warn("RADIUS " + v + " M IS PAST THE WHEEL RANGE (SLOW STROKES, MANY PATCHES" + std::string(r > s3d::kKernelRadiusMax ? "; 256 M IS USED)" : ")"), 4000);
            g_set.radius = r;
        } else if (k == "strength") {
            const float s = strtof(v.c_str(), nullptr);
            if (!std::isfinite(s) || s <= 0) return "strength must be > 0";
            if (s > 1) Warn("STRENGTH " + v + " IS PAST 1 (A DAB MOVES AT MOST HALF THE RADIUS)", 4000);
            g_set.strength = s;
        } else if (k == "falloff") {
            Falloff f;
            if (!s3d::FalloffFromName(v, &f)) return "unknown falloff " + v + " (smooth linear sharp constant)";
            g_set.falloff = f;
        } else if (k == "inv") {
            g_set.inv = v == "1" || v == "true";
        } else if (k == "texels") {  // live texel solve on / off (cost check); the settle's build solves them either way
            g_texels = v == "1" || v == "true";
        } else if (k == "objects") {  // the buried / floating check after each stroke
            g_objCheck = v == "1" || v == "true";
        } else if (k == "help") {  // the F1 panel (tests, shots)
            g_help = v == "1" || v == "true";

        } else {
            return "unknown key " + k;
        }
    }
    if (g_set.tool != Tool::kPaint && g_set.radius < s3d::RadiusMin(OpNow())) Warn(s3d::ThinText(OpNow()), 6000);
    return "";
}

std::string StateJson() {  // g_m held
    char b[1800];
    double fmax = 0, fsum = 0;
    for (double v : g_frameMs) fmax = std::max(fmax, v), fsum += v;
    snprintf(b, sizeof b,
             "{\"ok\":true,\"enabled\":%s,\"on\":%s,\"ld\":%s,\"tool\":\"%s\",\"inv\":%s,\"op\":\"%s\",\"radius\":%.3f,\"strength\":%.3f,"
             "\"falloff\":\"%s\",\"hover\":{\"hit\":%s,\"pos\":%s,\"normal\":%s,\"src\":\"%s\"},\"stroke\":{\"active\":%s,\"dabs\":%d},"
             "\"history\":{\"strokes\":%zu,\"redo\":%zu,\"next_n\":%llu,\"editor\":%s},\"kernel\":{\"loaded\":%s,\"ground\":%s,\"why\":%s,\"voxel\":%.3f,\"roads\":%zu},"
             "\"swap\":{\"ticket\":%llu,\"patches\":%d,\"same\":%d,\"tris\":%u,\"quads\":%u,\"patch\":[%d,%d],\"refused\":%s,\"ms_update\":%.2f,\"ms_mesh\":%.2f,\"ms_submit\":%.2f},"
             "\"lod10\":{\"swaps\":%d,\"kept\":%d,\"ms\":%.1f},"
             "\"times\":{\"tick_ms\":%.2f,\"tick_max\":%.2f,\"step_ms\":%.2f,\"step_max\":%.2f,\"steps\":%d,\"kernel_ms\":%.2f,\"frame_avg\":%.2f,\"frame_max\":%.2f,\"frame_max_stroke\":%.2f,"
             "\"ticks\":%d,\"strokes\":%d},\"warning\":%s}",
             Enabled() ? "true" : "false", g_on ? "true" : "false", level_design::IsOn() ? "true" : "false", s3d::ToolName(g_set.tool),
             g_set.inv ? "true" : "false", s3d::OpName(CurrentOp(g_set, g_in.ctrl)), g_set.radius, g_set.strength, s3d::FalloffName(g_set.falloff),
             g_hover.valid ? "true" : "false", F3(g_hover.p).c_str(), F3(g_hover.n).c_str(), g_hover.src, g_stroking ? "true" : "false", g_strokeDabs,
             g_log.size(), g_redo.size(), static_cast<unsigned long long>(g_nextN), g_editorOwned ? "true" : "false", g_ks.loaded ? "true" : "false",
             g_ks.ground ? "true" : "false", Q(g_ks.why).c_str(), g_ks.voxel, g_ks.roads, static_cast<unsigned long long>(g_swap.ticket), g_swap.patches, g_swap.same,
             g_swap.tris, g_swap.quads, g_swap.px, g_swap.pz, Q(g_swap.refused).c_str(), g_swap.ms_update, g_swap.ms_mesh, g_swap.ms_submit, g_lod10Swaps.load(), g_lod10Kept.load(), g_lod10Ms.load(), g_tickMs, g_tickMax, g_stepMs, g_stepMax, g_steps, g_kernelMs, fsum / 120.0, fmax, g_frameMaxStroke,
             g_ticks, g_strokes, Q(GetTickCount64() < g_warnUntil ? g_warn : "").c_str());
    std::string o = b;  // + the last stroke's object check
    char r[160];
    snprintf(r, sizeof r, ",\"objects\":{\"answered\":%s,\"checked\":%d,\"buried\":%d,\"floating\":%d,\"list\":[", g_rest.answered ? "true" : "false",
             g_rest.checked, g_rest.buried, g_rest.floating);
    o.insert(o.size() - 1, r + g_rest.ids + "]},\"help\":" + std::string(g_help ? "true" : "false") + ",\"paint\":" + sculpt3d_paint::StateJson());
    return o;
}

// --- drawing --------------------------------------------------------------------------------------------------------------

// The icons of the column: line segments in a unit box (0..1, y down).
struct IconLine {
    float x0, y0, x1, y1;
};
const std::vector<IconLine>& Icon(int i) {
    static const std::vector<IconLine> k[s3d::kColButtons] = {
        {{0.1f, 0.85f, 0.9f, 0.85f}, {0.5f, 0.75f, 0.5f, 0.15f}, {0.5f, 0.15f, 0.3f, 0.35f}, {0.5f, 0.15f, 0.7f, 0.35f}},              // add: up arrow
        {{0.1f, 0.2f, 0.9f, 0.2f}, {0.5f, 0.3f, 0.5f, 0.85f}, {0.5f, 0.85f, 0.3f, 0.65f}, {0.5f, 0.85f, 0.7f, 0.65f}},                // dig: down arrow
        {{0.1f, 0.4f, 0.3f, 0.25f}, {0.3f, 0.25f, 0.5f, 0.4f}, {0.5f, 0.4f, 0.7f, 0.25f}, {0.7f, 0.25f, 0.9f, 0.4f}, {0.1f, 0.75f, 0.9f, 0.75f}},  // smooth
        {{0.1f, 0.6f, 0.9f, 0.6f}, {0.2f, 0.75f, 0.8f, 0.75f}, {0.5f, 0.15f, 0.5f, 0.45f}, {0.35f, 0.3f, 0.5f, 0.45f}, {0.65f, 0.3f, 0.5f, 0.45f}},  // flatten
        {{0.5f, 0.5f, 0.5f, 0.1f}, {0.5f, 0.5f, 0.5f, 0.9f}, {0.5f, 0.5f, 0.1f, 0.5f}, {0.5f, 0.5f, 0.9f, 0.5f}, {0.5f, 0.5f, 0.2f, 0.2f}, {0.5f, 0.5f, 0.8f, 0.8f}},  // inflate
        {{0.1f, 0.2f, 0.5f, 0.8f}, {0.9f, 0.2f, 0.5f, 0.8f}, {0.3f, 0.2f, 0.5f, 0.5f}, {0.7f, 0.2f, 0.5f, 0.5f}},                    // pinch
        {{0.2f, 0.8f, 0.5f, 0.5f}, {0.5f, 0.5f, 0.85f, 0.15f}, {0.85f, 0.15f, 0.6f, 0.15f}, {0.85f, 0.15f, 0.85f, 0.4f}},            // grab: arrow up-right
        {{0.1f, 0.6f, 0.2f, 0.3f}, {0.2f, 0.3f, 0.3f, 0.7f}, {0.3f, 0.7f, 0.45f, 0.2f}, {0.45f, 0.2f, 0.6f, 0.8f}, {0.6f, 0.8f, 0.75f, 0.35f}, {0.75f, 0.35f, 0.9f, 0.55f}},  // noise
        {{0.1f, 0.8f, 0.1f, 0.5f}, {0.1f, 0.5f, 0.3f, 0.3f}, {0.3f, 0.3f, 0.7f, 0.3f}, {0.7f, 0.3f, 0.9f, 0.5f}, {0.9f, 0.5f, 0.9f, 0.8f}, {0.3f, 0.8f, 0.3f, 0.55f}, {0.3f, 0.55f, 0.7f, 0.55f}, {0.7f, 0.55f, 0.7f, 0.8f}},  // tunnel: arch
        {{0.2f, 0.2f, 0.8f, 0.2f}, {0.8f, 0.2f, 0.2f, 0.8f}, {0.2f, 0.8f, 0.8f, 0.8f}, {0.2f, 0.2f, 0.2f, 0.8f}, {0.8f, 0.2f, 0.8f, 0.8f}},  // optimize: triangles
        {{0.85f, 0.1f, 0.5f, 0.5f}, {0.95f, 0.2f, 0.6f, 0.6f}, {0.85f, 0.1f, 0.95f, 0.2f}, {0.5f, 0.5f, 0.6f, 0.6f}, {0.5f, 0.5f, 0.25f, 0.6f}, {0.25f, 0.6f, 0.1f, 0.9f}, {0.1f, 0.9f, 0.4f, 0.8f}, {0.4f, 0.8f, 0.6f, 0.6f}},  // paint: a brush
        {{0.1f, 0.15f, 0.3f, 0.2f}, {0.3f, 0.2f, 0.45f, 0.45f}, {0.45f, 0.45f, 0.55f, 0.75f}, {0.55f, 0.75f, 0.9f, 0.85f}},           // falloff curve
    };
    return k[i];
}

void Line3(gizmo::Canvas& c, const gizmo::View& v, V3 a, V3 b, float thick, const float rgba[4]) {
    const float pa[3] = {a.x, a.y, a.z}, pb[3] = {b.x, b.y, b.z};
    float x0, y0, d0, x1, y1, d1;
    if (!gizmo::ProjectPx(v, pa, &x0, &y0, &d0) || !gizmo::ProjectPx(v, pb, &x1, &y1, &d1)) return;
    if (std::fabs(x0) > 4 * v.w || std::fabs(y0) > 4 * v.h || std::fabs(x1) > 4 * v.w || std::fabs(y1) > 4 * v.h) return;
    gizmo::PenLineSoft(c, x0, y0, x1, y1, thick, rgba);
}


// What Draw needs, copied under g_m (render thread).
struct Snap {
    bool on = false, stroking = false, ctrl = false, mouse_mode = false;
    Settings set;
    Hover hv;
    Swap sw;
    Op sop = Op::kDig;
    V3 ta, tb, ga, gb, ball, ball_n;
    std::string warn, note, kwhy;
    float cx = 0, cy = 0;
    size_t nlog = 0, nredo = 0;
    bool editor = false, kernel = false, ground = false;
    int qpx = -1, qpz = -1;  // the patch the HUD shows: under the cursor, else the fullest of the last tick
    uint32_t qn = 0;         // its mesh quads (0 = not swapped)
    bool qunder = false;     // it is the patch under the cursor (else the fallback)
    bool help = false;       // the F1 panel is open
    bool outside = false;    // the cursor is outside the ground the kernel has (a stroke there is refused)
    sculpt3d_paint::View paint;  // with the Paint tool (its dots: always)
    bool Paints() const { return stroking ? sop == Op::kPaint || sop == Op::kErase : set.tool == Tool::kPaint; }
};
Snap TakeSnap() {
    Snap s;
    std::lock_guard<std::mutex> l(g_m);
    s.on = g_on, s.stroking = g_stroking, s.ctrl = g_in.ctrl, s.mouse_mode = g_in.mouse_mode, s.set = g_set, s.hv = g_hover, s.sw = g_swap;
    s.sop = g_strokeOp;
    s.help = g_help;
    {
        std::lock_guard<std::mutex> lb(g_gboxM);
        s.outside = g_hover.valid && !s3d::InGround(g_gbox, g_hover.p.x, g_hover.p.z);
    }
    s.ta = g_tunA, s.tb = g_tunB, s.ga = g_grabA, s.gb = g_grabB, s.ball = g_ball, s.ball_n = g_ballN;
    const ULONGLONG now = GetTickCount64();
    s.warn = now < g_warnUntil ? g_warn : "";
    s.note = now < g_noteUntil ? g_note : "";
    s.cx = g_in.x, s.cy = g_in.y;
    s.nlog = g_log.size(), s.nredo = g_redo.size(), s.editor = g_editorOwned, s.kernel = g_ks.loaded, s.ground = g_ks.ground, s.kwhy = g_ks.why;
    std::set<PatchKey> under;
    if (g_hover.valid) PatchesOfBox(g_hover.p.x, g_hover.p.z, g_hover.p.x, g_hover.p.z, &under);
    PatchKey k = under.empty() ? PatchKey{g_swap.px, g_swap.pz} : *under.begin();
    auto it = g_patchQuads.find(k);
    if (it == g_patchQuads.end()) k = {g_swap.px, g_swap.pz}, it = g_patchQuads.find(k);
    if (it == g_patchQuads.end() && !under.empty()) s.qunder = false;
    if (it != g_patchQuads.end()) s.qpx = k.first, s.qpz = k.second, s.qn = it->second, s.qunder = !under.empty() && k == *under.begin();
    if (g_on) s.paint = sculpt3d_paint::Look(true);
    if (s.Paints()) s.outside = false;  // (paint needs no kernel ground)
    return s;
}

constexpr float kBg[4] = {0.06f, 0.07f, 0.09f, 0.78f}, kBtn[4] = {0.18f, 0.2f, 0.24f, 0.9f}, kAct[4] = {0.95f, 0.65f, 0.15f, 0.95f};
constexpr float kWhite[4] = {0.95f, 0.95f, 0.95f, 1}, kGrey[4] = {0.65f, 0.67f, 0.7f, 1}, kRed[4] = {1, 0.3f, 0.25f, 1};

std::string Upper(std::string s) {
    for (char& ch : s) ch = static_cast<char>(toupper(static_cast<unsigned char>(ch)));
    return s;
}
float Thick(const s3d::Column& col) { return std::max(2.0f, std::round(col.size * 0.07f)); }

// What the cursor is on (mouse mode): a column button, the toggle (kColButtons), kHoverRow + a row of the paint list, -1 = none of ours.
constexpr int kHoverRow = 100;
int HoverOf(const s3d::Column& col, float x, float y, bool on, Tool tool, const sculpt3d_paint::View& paint) {
    if (const int hit = s3d::ColumnHit(col, x, y, on); hit >= 0 || !on || tool != Tool::kPaint) return hit;
    const auto lines = s3d::PaintLines(paint.rows);
    const int row = s3d::PaintHit(s3d::MakePaintBox(col, lines, paint.active), lines, x, y);
    return row < 0 ? -1 : kHoverRow + row;
}
bool OverPaintList(const s3d::Column& col, float x, float y, Tool tool, const sculpt3d_paint::View& paint) {
    return tool == Tool::kPaint && s3d::PaintBoxContains(s3d::MakePaintBox(col, s3d::PaintLines(paint.rows), paint.active), x, y);
}

// The sculpt toggle next to the LD bar: a mountain; its hint under it while hovered.
void DrawToggle(gizmo::Canvas& c, const Snap& sn, const s3d::Column& col, bool hover) {
    const float thick = Thick(col);
    gizmo::PenRect(c, col.toggle[0] - 3, col.toggle[1] - 3, col.toggle[2] + 3, col.toggle[3] + 3, kBg);
    gizmo::PenRect(c, col.toggle[0], col.toggle[1], col.toggle[2], col.toggle[3], sn.on ? kAct : (hover ? kGrey : kBtn));
    const float s = col.size, x = col.toggle[0], y = col.toggle[1];
    const float* ink = sn.on ? kBg : kWhite;
    gizmo::PenLine(c, x + 0.12f * s, y + 0.82f * s, x + 0.45f * s, y + 0.3f * s, thick, ink);
    gizmo::PenLine(c, x + 0.45f * s, y + 0.3f * s, x + 0.62f * s, y + 0.55f * s, thick, ink);
    gizmo::PenLine(c, x + 0.62f * s, y + 0.55f * s, x + 0.72f * s, y + 0.42f * s, thick, ink);
    gizmo::PenLine(c, x + 0.72f * s, y + 0.42f * s, x + 0.9f * s, y + 0.82f * s, thick, ink);
    if (hover) gizmo::PenLabel(c, col.toggle[0], col.toggle[3] + 6, sn.on ? "SCULPT MODE ON (B)" : "SCULPT MODE (B)", kWhite);
}

// The HUD lines of the Paint tool (the first ones say what a stroke does now).
std::vector<std::pair<std::string, const float*>> PaintHud(const Snap& sn, Op op) {
    std::vector<std::pair<std::string, const float*>> out;
    const auto& p = sn.paint;
    const bool erase = op == Op::kErase, fresh = p.active >= 0 && p.rows[static_cast<size_t>(p.active)].New();
    const std::string name = p.active >= 0 ? Upper(p.rows[static_cast<size_t>(p.active)].name) : "";
    out.push_back({s3d::OpLabel(op) + (name.empty() ? "" : ": " + name) + (sn.stroking ? "" : "  (CTRL: " + s3d::OpLabel(erase ? Op::kPaint : Op::kErase) + ")"), kWhite});
    char b[160];
    snprintf(b, sizeof b, "R %.1f M (WHEEL)  S %.2f (SHIFT+WHEEL)  FALLOFF %s (F)", s3d::OpRadius(op, sn.set.radius), sn.set.strength, s3d::FalloffName(sn.set.falloff));
    out.push_back({Upper(b), kWhite});
    if (!p.linked && sn.warn.empty()) out.push_back({"PAINT NEEDS THE EDITOR: OPEN YOUR PROJECT IN IT", kRed});  // (a click says it too, with the reason)
    if (p.linked && fresh && !erase) out.push_back({"A NEW LAYER: YOUR FIRST STROKE MAKES IT", kGrey});
    if (const std::string w = s3d::BlockedText(p.blocked, erase); p.linked && !w.empty()) out.push_back({Upper(w), kRed});
    if (!sn.warn.empty()) out.push_back({Upper(sn.warn), kRed});
    if (!sn.note.empty()) out.push_back({Upper(sn.note), kWhite});
    if (!sn.help) out.push_back({"F1  HELP", kGrey});
    return out;
}

// The HUD lines under the column (text, colour).
std::vector<std::pair<std::string, const float*>> HudLines(const Snap& sn) {
    std::vector<std::pair<std::string, const float*>> out;
    const Op op_now = sn.stroking ? sn.sop : CurrentOp(sn.set, sn.ctrl);
    if (sn.Paints()) return PaintHud(sn, op_now);
    std::string t = "SCULPT: " + s3d::OpLabel(op_now);
    if (s3d::HasInverse(sn.set.tool) && !sn.stroking) t += "  (CTRL: " + s3d::OpLabel(CurrentOp(sn.set, !sn.ctrl)) + ")";
    out.push_back({t, kWhite});
    char b[160];
    const float r = s3d::OpRadius(op_now, sn.set.radius);
    snprintf(b, sizeof b, "R %.1f M (%s)  S %.2f (SHIFT+WHEEL)  FALLOFF %s (F)", r, r > sn.set.radius ? "THE LEAST FOR THIS TOOL" : sn.stroking ? "[ ]" : "WHEEL", sn.set.strength,
             s3d::FalloffName(sn.set.falloff));
    out.push_back({Upper(b), kWhite});
    if (sn.stroking && WheelMoves(op_now)) {
        out.push_back({op_now == Op::kDig ? "WHEEL UP: DEEPER   DOWN: SHALLOWER" : "WHEEL DOWN: TOWARDS YOU   UP: AWAY", kWhite});
    } else if (IsBall(op_now)) {
        out.push_back({op_now == Op::kDig ? "HOLD STILL: GOES DEEPER   MOVE: DIGS ON" : "HOLD STILL: GROWS OUT   MOVE: DRAWS THE SHAPE ON", kGrey});
    } else if (op_now == Op::kWall) {
        out.push_back({"WIPE ALONG THE SLOPE: IT BECOMES ONE UPRIGHT WALL", kGrey});
    }
    if (sn.qpx >= 0) {
        snprintf(b, sizeof b, "%s %02d_%02d  ", sn.qunder ? "PATCH" : "FULLEST PATCH", sn.qpx, sn.qpz);
        out.push_back({b + s3d::BudgetText(sn.qn, 8192, "QUADS"), kWhite});
    }
    if (sn.sw.patches > 1 && sn.sw.quads) {
        snprintf(b, sizeof b, "LAST TICK  %d PATCHES  ", sn.sw.patches);
        out.push_back({b + s3d::KiloCount(sn.sw.quads) + " QUADS", kGrey});
    }
    snprintf(b, sizeof b, "STROKES %zu%s  UNDO %s", sn.nlog, sn.nredo ? ("  REDO " + std::to_string(sn.nredo)).c_str() : "", sn.editor ? "EDITOR" : "LOCAL");
    out.push_back({b, kWhite});
    if (!sn.kernel) out.push_back({Upper("KERNEL NOT LOADED: " + sn.kwhy), kRed});
    if (sn.kernel && !sn.ground) out.push_back({"NO GROUND YET (THE EDITOR SENDS IT ON CONNECT)", kRed});
    if (sn.on && sn.outside && !sn.stroking) out.push_back({"OUTSIDE THE SCULPT GROUND: A STROKE HERE IS REFUSED", kRed});
    if (!sn.warn.empty()) out.push_back({Upper(sn.warn), kRed});
    if (!sn.note.empty()) out.push_back({sn.note, kWhite});
    if (!sn.help) out.push_back({"F1  HELP", kGrey});
    return out;
}

// The list of paint layers beside the column (only with the Paint tool). hover = the row under the cursor, -1 = none.
void DrawPaintList(gizmo::Canvas& c, const Snap& sn, const s3d::Column& col, int hover) {
    const auto lines = s3d::PaintLines(sn.paint.rows);
    const s3d::PaintBox b = s3d::MakePaintBox(col, lines, sn.paint.active);
    if (!b.count) return;
    gizmo::PenRect(c, b.x0, b.y0, b.x1, b.y1, kBg);
    const float in = std::round(b.line * 0.3f), text = (b.line - 7.0f * c.font_px) * 0.5f, chip = std::round(b.line * 0.3f);
    for (int i = 0; i < b.count; ++i) {
        const auto& ln = lines[static_cast<size_t>(b.first + i)];
        const float y = s3d::PaintLineY(b, i);
        if (ln.row < 0) {
            if (c.text) c.text(c.user, b.x0 + in, y + text, ln.head, kGrey);
            continue;
        }
        const auto& r = sn.paint.rows[static_cast<size_t>(ln.row)];
        const bool on = ln.row == sn.paint.active;
        if (on || ln.row == hover) gizmo::PenRect(c, b.x0 + in * 0.5f, y + 1, b.x1 - in * 0.5f, y + b.line - 1, on ? kAct : kBtn);
        const float rgba[4] = {r.rgb[0], r.rgb[1], r.rgb[2], 1};
        gizmo::PenRect(c, b.x0 + in, y + chip * 0.8f, b.x0 + in + b.line - 1.6f * chip, y + b.line - 0.8f * chip, rgba);
        std::string name = Upper((r.New() ? "+ " : "") + r.name);
        const float x = b.x0 + in + b.line, room = b.x1 - in - x;
        for (size_t n = name.size(); n > 1 && gizmo::LabelWidth(c, name.c_str()) > room;) {
            for (--n; n > 1 && (static_cast<unsigned char>(name[n]) & 0xC0) == 0x80;) --n;  // (whole UTF-8 characters)
            name = name.substr(0, n) + "..";
        }
        if (c.text) c.text(c.user, x, y + text, name.c_str(), on ? kBg : kWhite);
    }
}

void DrawColumnHud(gizmo::Canvas& c, const Snap& sn, const s3d::Column& col, int hover_btn) {
    if (sn.set.tool == Tool::kPaint) DrawPaintList(c, sn, col, hover_btn - kHoverRow);
    const float thick = Thick(col);
    gizmo::PenRect(c, col.x0, col.y0, col.x1, col.y1, kBg);
    for (int i = 0; i < s3d::kColButtons; ++i) {
        const float* r = col.btn[i];
        const bool active = i < s3d::kToolCount && static_cast<int>(sn.set.tool) == i;
        gizmo::PenRect(c, r[0], r[1], r[2], r[3], active ? kAct : (hover_btn == i ? kGrey : kBtn));
        const float* ink = active ? kBg : kWhite;
        for (const auto& ln : Icon(i)) {
            const float s = r[2] - r[0];
            gizmo::PenLine(c, r[0] + 0.1f * s + ln.x0 * 0.8f * s, r[1] + 0.1f * s + ln.y0 * 0.8f * s, r[0] + 0.1f * s + ln.x1 * 0.8f * s,
                           r[1] + 0.1f * s + ln.y1 * 0.8f * s, thick, ink);
        }
        if (i < s3d::kToolCount) {
            const char key[2] = {static_cast<char>(s3d::ToolHotkey(static_cast<Tool>(i))), 0};  // centred in the panel's strip right of the button
            const float kx = r[2] + (col.x1 - r[2] - gizmo::LabelWidth(c, key)) * 0.5f, ky = r[1] + (r[3] - r[1] - 7.0f * c.font_px) * 0.5f;
            if (c.text) c.text(c.user, kx, ky, key, kGrey);
        }
        if (hover_btn == i) {
            std::string hint = i < s3d::kToolCount ? s3d::OpLabel(s3d::OpOf(static_cast<Tool>(i), false))
                                                   : std::string("falloff: ") + s3d::FalloffName(sn.set.falloff) + " (F)";
            if (i < s3d::kToolCount && s3d::HasInverse(static_cast<Tool>(i))) hint += "  (CTRL: " + s3d::OpLabel(s3d::OpOf(static_cast<Tool>(i), true)) + ")";
            gizmo::PenLabel(c, col.x1 + 6, r[1] + (r[3] - r[1]) * 0.25f, Upper(hint).c_str(), kWhite);
        }
    }
    float y = col.hud_y;
    const float lh = c.font_px * 7 + 8;
    for (const auto& ln : HudLines(sn)) {
        gizmo::PenLabel(c, col.hud_x, y, ln.first.c_str(), ln.second);
        y += lh;
    }
}

// The brush centre for this frame. The worker's hit comes at its tick rate (30 Hz, slower while a stroke re-meshes), the frame at the
// game's: between two hits the cursor ray meets the plane of the last one (its point and normal), so the ring moves with every frame.
// A point more than two radii from the hit (a ridge, a ray along the plane) keeps the hit itself until the next one.
V3 LiveHover(const Snap& sn, const gizmo::View& v) {
    if (!sn.hv.valid) return sn.hv.p;
    float o[3], d[3];
    const float px = sn.mouse_mode ? sn.cx : v.w * 0.5f, py = sn.mouse_mode ? sn.cy : v.h * 0.5f;
    if (!gizmo::RayPx(v, px, py, o, d)) return sn.hv.p;
    V3 hit;
    if (!s3d::RayPlane({o[0], o[1], o[2]}, {d[0], d[1], d[2]}, sn.hv.p, s3d::Norm(sn.hv.n), &hit)) return sn.hv.p;
    if (s3d::Len(s3d::Sub(hit, sn.hv.p)) > std::max(2.0f * sn.set.radius, 4.0f)) return sn.hv.p;
    return hit;
}

// The brush (always on top: the 2-D pass has no depth test), every frame on the plain canvas (it moves with the camera).
void DrawBrush(gizmo::Canvas& c, const Snap& sn, const s3d::Column& col, const gizmo::BarLayout& bar) {
    camera::RenderView rv;
    if (!camera::LastRenderView(&rv)) return;
    gizmo::View v;
    memcpy(v.xf, rv.xf, sizeof v.xf);
    v.fov_v = rv.fov_rad, v.aspect = rv.aspect, v.w = c.w, v.h = c.h;
    for (const auto& d : sn.paint.dots) {  // painted ground that is not on screen yet
        const float rgba[4] = {d.rgb[0], d.rgb[1], d.rgb[2], 0.95f}, dark[4] = {0, 0, 0, 0.5f}, s = std::max(1.5f, c.h / 720.0f);
        for (const V3& at : d.at) {
            const float p[3] = {at.x, at.y, at.z};
            float x, y, depth;
            if (!gizmo::ProjectPx(v, p, &x, &y, &depth) || x < 0 || y < 0 || x > v.w || y > v.h) continue;
            gizmo::PenRect(c, x - s - 1, y - s - 1, x + s + 1, y + s + 1, dark);
            gizmo::PenRect(c, x - s, y - s, x + s, y + s, rgba);
        }
    }
    std::vector<s3d::Seg> segs;
    int bold = 0;
    const Op op = sn.stroking ? sn.sop : CurrentOp(sn.set, sn.ctrl);
    const float r = s3d::OpRadius(op, sn.set.radius);
    const bool over_ui = sn.mouse_mode && (s3d::ColumnContains(col, sn.cx, sn.cy) || gizmo::BarContains(bar, sn.cx, sn.cy) ||
                                           OverPaintList(col, sn.cx, sn.cy, sn.set.tool, sn.paint));
    if (sn.Paints()) {
        if (sn.hv.valid && (sn.stroking || !over_ui)) s3d::PaintRing(LiveHover(sn, v), sn.hv.n, r, 64, &segs), bold = static_cast<int>(segs.size());
    } else if (sn.stroking && (IsBall(sn.sop) || sn.sop == Op::kWall)) {
        bold = s3d::SphereWire(sn.ball, sn.ball_n, r, 32, &segs);
    } else if (sn.stroking && sn.sop == Op::kGrab) {
        bold = s3d::SphereWire(sn.gb, sn.hv.n, r, 32, &segs);
        segs.push_back({sn.ga, sn.gb});
    } else if (sn.stroking && (sn.sop == Op::kTunnel || sn.sop == Op::kFill)) {
        bold = s3d::CapsuleWire(sn.ta, sn.tb, r, 24, &segs);
    } else if (sn.hv.valid && !over_ui) {
        const V3 p = LiveHover(sn, v);
        if (sn.set.tool == Tool::kTunnel) {
            bold = s3d::CapsuleWire(s3d::Add(p, s3d::Mul(sn.hv.ray_d, -0.5f * r)), s3d::Add(p, s3d::Mul(sn.hv.ray_d, 1.5f * r)), r, 24, &segs);
        } else {
            bold = s3d::SphereWire(p, op == Op::kWall ? s3d::WallNormal(sn.hv.n, {-v.xf[8], -v.xf[9], -v.xf[10]}) : sn.hv.n, r, 64, &segs);  // (a wall: its ring stands)
        }
    }
    float opc[4];
    s3d::OpColour(op, opc);
    if (sn.outside && !sn.stroking) opc[0] = opc[1] = opc[2] = 0.55f;  // grey: no ground here, a click is refused
    if (op == Op::kPaint && !s3d::BlockedText(sn.paint.blocked, false).empty()) memcpy(opc, kRed, sizeof opc);  // a stroke here would not show
    else if (op == Op::kPaint && sn.paint.active >= 0) memcpy(opc, sn.paint.rows[static_cast<size_t>(sn.paint.active)].rgb, 3 * sizeof(float));
    const float dim[4] = {opc[0], opc[1], opc[2], 0.45f};
    const float thick = Thick(col);
    for (size_t i = 0; i < segs.size(); ++i) {
        Line3(c, v, segs[i].a, segs[i].b, static_cast<int>(i) < bold ? thick : std::max(1.0f, thick * 0.5f), static_cast<int>(i) < bold ? opc : dim);
    }
}

// --- the sharp path (ui_hd layers, ld_hd.h) ---------------------------------------------------------------------------------
struct HdState {
    Snap sn;
    float w = 0, h = 0, font_px = 2;
    int hover_btn = -1;
};
std::mutex g_hdM;
HdState g_hd;  // g_hdM: what the layers show
ui_hd::Layer* g_lToggle = nullptr;
ui_hd::Layer* g_lColumn = nullptr;
ui_hd::Layer* g_lHelp = nullptr;
std::string g_sigToggle, g_sigColumn, g_sigHelp;  // render thread
constexpr float kHelpW = 600, kHelpRow = 24;  // the help panel's width and row height, logical px

// The F1 panel: every tool with its key and Ctrl inverse, the keys and the mouse, the brush now. Rows come from the tool table
// (s3d::HelpToolRows / HelpKeyRows), so the panel cannot drift from the keys. Height for n rows: PaintHelp's own layout.
float HelpHeight() {
    const size_t rows = s3d::HelpToolRows().size() + s3d::HelpKeyRows(s3d::Limits(), 'B').size();
    return 16 + 34 + 4 * (30 + 6) + static_cast<float>(rows + s3d::HelpNotes().size()) * kHelpRow + 30 + 16;
}
void PaintHelp(ui_hd::Canvas& hc) {
    HdState st;
    {
        std::lock_guard<std::mutex> l(g_hdM);
        st = g_hd;
    }
    namespace tok = ui_hd::tok;
    hc.Clear();
    const float H = HelpHeight();
    const ui_hd::Box all{0, 0, kHelpW, H};
    hc.Shadow(all, 10, 14, ui_hd::Color{0, 0, 0, 0.55f});
    hc.Fill(all, tok::panel, 10);
    hc.Stroke(all, tok::border, 1, 10);
    ui_hd::Box b = ui_hd::Inset(all, 16);
    const ui_hd::TextStyle title{18, 600}, head{13, 600}, body{14, 400}, mono{13, 600, false, true}, dim{13, 400};
    ui_hd::Box t = ui_hd::CutTop(&b, 34, 0);
    hc.Text(t, "Sculpt help", title, tok::text);
    hc.Text(t, "F1 closes", dim, tok::dim, ui_hd::Align::Right);
    const float keyw = 128;
    auto row = [&](const s3d::HelpRow& r) {
        ui_hd::Box ln = ui_hd::CutTop(&b, kHelpRow, 0);
        ui_hd::Box k = ui_hd::CutLeft(&ln, keyw, 12);
        const float kw = std::min(keyw, hc.TextWidth(r.key, mono) + 14);
        hc.Fill(ui_hd::Box{k.x, k.y + 3, kw, k.h - 6}, tok::button, 4);
        hc.Text(ui_hd::Box{k.x, k.y + 3, kw, k.h - 6}, r.key, mono, tok::text, ui_hd::Align::Center);
        if (!r.extra.empty()) {
            const float ew = std::min(ln.w * 0.45f, hc.TextWidth(r.extra, dim) + 4);
            hc.Text(ui_hd::CutRight(&ln, ew, 8), r.extra, dim, tok::dim, ui_hd::Align::Right);
        }
        hc.Text(ln, r.what, body, tok::text);
    };
    auto section = [&](const char* name) {
        ui_hd::Box h = ui_hd::CutTop(&b, 30, 6);
        hc.Line(h.x, h.y + 4, h.x + h.w, h.y + 4, tok::border, 1);
        hc.Text(ui_hd::Box{h.x, h.y + 8, h.w, h.h - 8}, name, head, tok::dim);
    };
    section("TOOLS");
    for (const auto& r : s3d::HelpToolRows()) row(r);
    section("KEYS AND MOUSE");
    for (const auto& r : s3d::HelpKeyRows(s3d::Limits(), config::Get().sculpt3d.key)) row(r);
    section("GOOD TO KNOW");
    for (const auto& n : s3d::HelpNotes()) hc.Text(ui_hd::CutTop(&b, kHelpRow, 0), n, dim, tok::dim);
    section("BRUSH NOW");
    char now[160];
    snprintf(now, sizeof now, "%s   radius %.1f m   strength %.2f   falloff %s", s3d::SentenceCase(s3d::OpLabel(s3d::OpOf(st.sn.set.tool, false))).c_str(),
             st.sn.set.radius, st.sn.set.strength, s3d::FalloffName(st.sn.set.falloff));
    hc.Text(ui_hd::CutTop(&b, 30, 0), now, body, tok::accent);
}

void PaintHd(ui_hd::Canvas& hc, bool toggle) {
    HdState st;
    {
        std::lock_guard<std::mutex> l(g_hdM);
        st = g_hd;
    }
    hc.Clear();
    const gizmo::BarLayout bar = gizmo::MakeBarLayout(st.w, st.h);
    const s3d::Column col = s3d::MakeColumn(st.w, st.h, bar.x1, bar.y0, bar.size);
    ld_hd::Adapter a{&hc, toggle ? col.toggle[0] - 8 : 0.0f, toggle ? col.toggle[1] - 8 : col.y0 - 8};
    gizmo::Canvas c = ld_hd::MakeCanvas(&a, st.w, st.h, st.font_px);
    if (toggle) {
        DrawToggle(c, st.sn, col, st.hover_btn == s3d::kColButtons);
    } else {
        DrawColumnHud(c, st.sn, col, st.hover_btn);
    }
}

// True when the toggle, the column and the HUD are on ui_hd layers this frame (else the caller draws them on the plain canvas).
bool DrawHd(const gizmo::Canvas& c, const Snap& sn, const s3d::Column& col, int hover_btn) {
    if (!ui_hd::Ready()) return false;
    if (!g_lToggle) {
        g_lToggle = ui_hd::CreateLayer("s3d_toggle");
        g_lToggle->SetPaint([](ui_hd::Canvas& hc) { PaintHd(hc, true); });
        g_lToggle->SetZ(6);
        g_lColumn = ui_hd::CreateLayer("s3d_column");
        g_lColumn->SetPaint([](ui_hd::Canvas& hc) { PaintHd(hc, false); });
        g_lColumn->SetZ(6);
        g_lHelp = ui_hd::CreateLayer("s3d_help");
        g_lHelp->SetPaint([](ui_hd::Canvas& hc) { PaintHelp(hc); });
        g_lHelp->SetZ(7);
        g_lHelp->SetVisible(false);
    }
    const float s = ui_hd::Scale() > 0 ? ui_hd::Scale() : c.h / 1080.0f;
    const float lh = c.font_px * 7 + 8;
    const auto lines = HudLines(sn);
    char k[96];
    snprintf(k, sizeof k, "%.0f %.0f %.2f %d %d|", c.w, c.h, c.font_px, sn.on ? 1 : 0, hover_btn);
    std::string sig_t = k, sig_c = k;
    sig_c += std::to_string(static_cast<int>(sn.set.tool));
    for (const auto& ln : lines) sig_c += "|" + ln.first;
    if (sn.set.tool == Tool::kPaint) {
        sig_c += "|" + std::to_string(sn.paint.active);
        for (const auto& r : sn.paint.rows) sig_c += "|" + r.id + r.name + std::to_string(r.rgb[0] + 7 * r.rgb[1] + 49 * r.rgb[2]);
    }
    {
        std::lock_guard<std::mutex> l(g_hdM);
        g_hd.sn = sn, g_hd.w = c.w, g_hd.h = c.h, g_hd.font_px = c.font_px, g_hd.hover_btn = hover_btn;
    }
    if (sig_t != g_sigToggle) {
        g_sigToggle = sig_t;
        g_lToggle->SetSize((col.size + 16 + 280 * s) / s, (col.size + 16 + 36 * s) / s);
        g_lToggle->SetAnchor(ui_hd::Anchor::TopLeft, col.toggle[0] - 8, col.toggle[1] - 8);
        g_lToggle->Invalidate();
    }
    ld_hd::Touch(g_lToggle);
    const bool help = sn.on && sn.help;
    if (help) {  // at the screen's right edge: clear of the column, the HUD (a long warning too) and the brush, and it never moves
        const float hx = std::round(c.w - (kHelpW + 24) * s), hy = std::round(std::max(8 * s, std::min(col.y0, c.h - HelpHeight() * s - 16 * s)));
        char hk[200];
        snprintf(hk, sizeof hk, "%.0f %.0f %d %.2f %.2f %d %.0f %.0f", c.w, c.h, static_cast<int>(sn.set.tool), sn.set.radius, sn.set.strength,
                 static_cast<int>(sn.set.falloff), hx, hy);
        if (hk != g_sigHelp) {
            g_sigHelp = hk;
            g_lHelp->SetSize(kHelpW, HelpHeight());
            g_lHelp->SetAnchor(ui_hd::Anchor::TopLeft, hx, hy);
            g_lHelp->Invalidate();
        }
    }
    if (g_lHelp->Visible() != help) g_lHelp->SetVisible(help);
    if (!sn.on) return true;
    if (sig_c != g_sigColumn) {
        g_sigColumn = sig_c;
        const float bottom = col.hud_y + lh * (static_cast<float>(lines.size()) + 1);
        float widest = 640 * s;  // as wide as the longest HUD line (a warning can be long)
        for (const auto& ln : lines) widest = std::max(widest, gizmo::LabelWidth(c, ln.first.c_str()) + 40 * s);
        g_lColumn->SetSize((col.hud_x + widest) / s, (bottom - (col.y0 - 8)) / s);
        g_lColumn->SetAnchor(ui_hd::Anchor::TopLeft, 0, col.y0 - 8);
        g_lColumn->Invalidate();
    }
    ld_hd::Touch(g_lColumn);
    return true;
}

}  // namespace

void Draw(gizmo::Canvas& c) {
    if (!Enabled() || !level_design::IsOn()) return;
    const Snap sn = TakeSnap();
    const gizmo::BarLayout bar = gizmo::MakeBarLayout(c.w, c.h);
    const s3d::Column col = s3d::MakeColumn(c.w, c.h, bar.x1, bar.y0, bar.size);
    const int hover_btn = sn.mouse_mode ? HoverOf(col, sn.cx, sn.cy, sn.on, sn.set.tool, sn.paint) : -1;
    if (!DrawHd(c, sn, col, hover_btn)) {
        DrawToggle(c, sn, col, hover_btn == s3d::kColButtons);
        if (sn.on) DrawColumnHud(c, sn, col, hover_btn);
    }
    if (sn.on) DrawBrush(c, sn, col, bar);
}

// The wheel / [ ]: from the radius the tool works with, so every notch shows. g_m held.
static void WheelBrush(float notches) {
    s3d::Limits lim = s3d::LimitsOf(g_set.tool);
    const Op op = OpNow();
    lim.r_min = std::max(lim.r_min, s3d::OpRadius(op, 0.0f));
    g_set.radius = s3d::WheelRadius(s3d::OpRadius(op, g_set.radius), notches, lim);
}

Took OnFrame(const Frame& f) {
    Took t;
    if (!Enabled()) return t;
    const gizmo::BarLayout bar = gizmo::MakeBarLayout(static_cast<float>(f.w), static_cast<float>(f.h));
    const s3d::Column col = s3d::MakeColumn(static_cast<float>(f.w), static_cast<float>(f.h), bar.x1, bar.y0, bar.size);
    std::lock_guard<std::mutex> l(g_m);
    // frame time (a 120-frame ring; the longest while a stroke runs is kept)
    const double ms = f.dt * 1000.0;
    g_frameMs[g_frameI++ % 120] = ms;
    if (g_stroking) g_frameMaxStroke = std::max(g_frameMaxStroke, ms);
    const sculpt3d_paint::View paint = g_on && f.mouse_mode && g_set.tool == Tool::kPaint ? sculpt3d_paint::Look(false) : sculpt3d_paint::View();
    const int hit = f.mouse_mode && f.inside ? HoverOf(col, f.x, f.y, g_on, g_set.tool, paint) : -1;
    if (f.lmb_pressed && hit >= 0) {  // a click on our buttons
        if (hit == s3d::kColButtons) {
            SetOn(!g_on);
            if (g_on) EnsureWorker();
        } else if (hit == s3d::kBtnFalloff) {
            g_set.falloff = s3d::NextFalloff(g_set.falloff);
            PushState();
        } else if (hit >= kHoverRow) {
            sculpt3d_paint::Pick(hit - kHoverRow);
        } else {
            SetTool(static_cast<Tool>(hit));
            PushState();
        }
        t.mouse = true;
    }
    g_in.mouse_mode = f.mouse_mode, g_in.focus = f.focus, g_in.inside = f.inside;
    g_in.x = f.mouse_mode ? f.x : f.w * 0.5f, g_in.y = f.mouse_mode ? f.y : f.h * 0.5f;
    g_in.w = f.w, g_in.h = f.h;
    g_in.ctrl = f.ctrl, g_in.shift = f.shift;
    g_in.over_ui = f.mouse_mode && (hit >= 0 || gizmo::BarContains(bar, f.x, f.y) || OverPaintList(col, f.x, f.y, g_set.tool, paint));
    if (!g_on) {
        g_in.lmb = false;
        return t;
    }
    // sculpt mode: the left button is the brush (a press on the LD bar stays the bar's)
    g_in.lmb = f.lmb && !(f.lmb_pressed && g_in.over_ui) && (g_stroking || !g_in.over_ui);
    if (!g_in.over_ui || g_stroking) t.mouse = true;
    if (f.wheel != 0.0f) {
        const s3d::Limits lim;
        if (g_stroking && WheelMoves(g_strokeOp)) {
            g_strokeWheel += f.wheel;
        } else if (f.shift) {
            g_set.strength = s3d::WheelStrength(g_set.strength, f.wheel, lim);
        } else {
            WheelBrush(f.wheel);
        }
        t.wheel = true;
        PushState();
    }
    g_cv.notify_all();
    return t;
}

bool OnKeyEdge(int vk, bool ctrl, bool shift, bool alt, bool mouse_mode) {
    (void)mouse_mode;  // (Esc used to leave sculpt mode in mouse mode; it also opened the pause menu)
    if (!Enabled() || !level_design::IsOn()) return false;
    std::unique_lock<std::mutex> l(g_m);
    const int toggle = config::Get().sculpt3d.key;
    if (toggle && vk == toggle && !ctrl && !alt) {
        SetOn(!g_on);
        l.unlock();
        if (g_on) EnsureWorker();
        return true;
    }
    if (!g_on) return false;
    Tool t;
    if (!ctrl && !alt && s3d::ToolOfKey(vk, &t)) {
        SetTool(t);
        Note("TOOL: " + s3d::OpLabel(s3d::OpOf(t, false)));
        PushState();
        return true;
    }
    if (!ctrl && !alt && vk == VK_F1) {
        g_help = !g_help;
        PushState();
        return true;
    }
    if (!ctrl && !alt && vk == 'F') {
        g_set.falloff = s3d::NextFalloff(g_set.falloff);
        PushState();
        return true;
    }
    if (!ctrl && !alt && vk == 'V') {  // plants and trees off / on: they hide the ground being sculpted (the harness's foliage switch)
        g_plantsHidden = !g_plantsHidden;
        toggles::SetFoliage(!g_plantsHidden);
        Note(g_plantsHidden ? "PLANTS HIDDEN (V: SHOW)" : "PLANTS SHOWN");
        PushState();
        return true;
    }
    if (g_set.tool == Tool::kPaint && !ctrl && !alt) {
        std::string note;
        if (sculpt3d_paint::OnKey(vk, shift, g_hover.valid ? &g_hover.p : nullptr, &note)) {
            if (!note.empty()) Note(note);
            return true;
        }
    }
    if (!ctrl && (vk == VK_OEM_4 || vk == VK_OEM_6)) {  // [ ] = radius (keyboard alternative to the wheel)
        WheelBrush(vk == VK_OEM_6 ? 1.0f : -1.0f);
        PushState();
        return true;
    }
    if (ctrl && !alt && (vk == 'Z' || vk == 'Y')) {
        if (g_editorOwned) return false;  // the editor's history: ld_select sends the key event, the editor answers with `s3d undo N`
        const bool redo = vk == 'Y' || shift;
        g_cmds.push_back({0, redo ? "redo" : "undo"});
        g_cv.notify_all();
        l.unlock();
        EnsureWorker();
        return true;
    }
    return false;
}

bool Active() {
    std::lock_guard<std::mutex> l(g_m);
    return g_on && Enabled() && level_design::IsOn();
}

void OnLdOff() {
    std::lock_guard<std::mutex> l(g_m);
    if (g_on) SetOn(false);
    g_in.lmb = false;
}

void OnOwnerLost() {
    std::lock_guard<std::mutex> l(g_m);
    if (g_on) SetOn(false);
    if (g_editorOwned) LOG("sculpt3d_tool: the editor went away: local history and log from here");
    g_editorOwned = false;
    sculpt3d_paint::OnOwnerLost();
}

bool Handles(const std::vector<std::string>& a) {
    static const char* const kMine[] = {"mode", "set", "load", "apply", "undo", "redo", "state", "stroke", "export", "tool", "ground", "ground_region", "preview", "clear",
                                        "note", "paint", "roads"};
    if (a.size() < 2 || a[0] != "s3d") return false;
    for (const char* m : kMine) {
        if (a[1] == m) return true;
    }
    return false;
}

std::string Handle(const std::vector<std::string>& a) {
    if (!Enabled()) return Err("[sculpt3d] enabled=0 in jc3mod.ini");
    const std::string& v = a[1];
    if (v == "state") {
        std::lock_guard<std::mutex> l(g_m);
        if (a.size() > 2 && a[2] == "reset") g_tickMax = g_stepMax = 0, g_steps = 0, g_frameMaxStroke = 0;
        return StateJson();
    }
    if (v == "note") {  // s3d note TEXT: the editor's word on the HUD (red, 8 s), e.g. why it took a stroke back (its patch writer refused the shape)
        if (a.size() < 3) return Err("usage: s3d note TEXT");
        std::string text = a[2];
        for (size_t i = 3; i < a.size(); ++i) text += " " + a[i];
        std::lock_guard<std::mutex> l(g_m);
        Warn(Upper(text.substr(0, 160)), 8000);
        return Ok("\"note\":true");
    }
    if (v == "paint") {
        if (a.size() == 6 && a[2] == "other") {  // the brush of the tools not chosen now (the editor remembers both)
            s3d::BrushSize b;
            b.radius = strtof(a[3].c_str(), nullptr), b.strength = strtof(a[4].c_str(), nullptr);
            if (!(b.radius > 0.05f) || !(b.strength > 0) || !s3d::FalloffFromName(a[5], &b.falloff)) return Err("usage: s3d paint other RADIUS STRENGTH FALLOFF");
            std::lock_guard<std::mutex> l(g_m);
            g_other = b;
            return Ok("\"other\":true");
        }
        std::string say, warn;
        const std::string r = sculpt3d_paint::Handle(a, &say, &warn);
        std::lock_guard<std::mutex> l(g_m);
        if (!say.empty()) Note(say, 5000);
        if (!warn.empty()) Warn(Upper(warn.substr(0, 160)), 6000);
        return r;
    }
    if (v == "mode") {
        if (a.size() != 3 || (a[2] != "on" && a[2] != "off")) return Err("usage: s3d mode on|off");
        if (a[2] == "on" && !level_design::IsOn()) return Err("level design mode is off (ld on first)");
        {
            std::lock_guard<std::mutex> l(g_m);
            SetOn(a[2] == "on");
        }
        if (a[2] == "on") EnsureWorker();
        std::lock_guard<std::mutex> l(g_m);
        return StateJson();
    }
    if (v == "set" || v == "tool") {
        std::lock_guard<std::mutex> l(g_m);
        std::vector<std::string> b = a;
        if (v == "tool" && a.size() == 3) b = {"s3d", "set", "tool=" + a[2]};
        const std::string e = SetFromArgs(b, 2);
        if (!e.empty()) return Err(e);
        PushState();
        return StateJson();
    }
    if (v == "load" || v == "apply") {
        const bool baked = v == "load" && a.size() >= 4 && a[2] == "--baked";  // load --baked PATH: replay without swapping (RunCommand)
        if (a.size() < (baked ? 4u : 3u)) return Err("usage: s3d " + v + (v == "load" ? " [--baked] PATH" : " PATH"));
        std::string path = a[baked ? 3 : 2];
        for (size_t i = baked ? 4 : 3; i < a.size(); ++i) path += " " + a[i];
        return WorkerCall(v + (baked ? " --baked " : " ") + path);
    }
    if (v == "roads") {
        const bool load = a.size() >= 4 && a[2] == "--load";
        if (a.size() < (load ? 4u : 3u)) return Err("usage: s3d roads [--load] PATH");
        std::string line = "roads";
        for (size_t i = 2; i < a.size(); ++i) line += " " + a[i];
        {
            std::lock_guard<std::mutex> l(g_m);
            if (!load && g_stroking) {  // it waits for the stroke's end: the editor's other commands do not wait with it
                g_cmds.push_back({0, line});
                return Ok("\"queued\":true");
            }
        }
        return WorkerCall(line);
    }
    if (v == "preview") {
        if (a.size() < 3) return Err("usage: s3d preview PATH_TO_preview.json | s3d preview off");
        std::string line = "preview";
        for (size_t i = 2; i < a.size(); ++i) line += " " + a[i];
        return WorkerCall(line);
    }
    if (v == "ground") {
        if (a.size() < 10) return Err("usage: s3d ground PATH COLS ROWS X0 Z0 STEP NORTH_UP KEY [VOXEL]");
        std::string line = "ground";
        for (size_t i = 2; i < a.size(); ++i) line += " " + a[i];
        return WorkerCall(line);
    }
    if (v == "ground_region") {
        if (a.size() < 9) return Err("usage: s3d ground_region PATH COLS ROWS X0 Z0 STEP KEY");
        std::string line = "ground_region";
        for (size_t i = 2; i < a.size(); ++i) line += " " + a[i];
        return WorkerCall(line);
    }
    if (v == "clear") {
        if (a.size() > 3 || (a.size() == 3 && a[2] != "force")) return Err("usage: s3d clear [force]");
        return WorkerCall(a.size() == 3 ? "clear force" : "clear");
    }
    if (v == "undo" || v == "redo") {
        if (a.size() > 3) return Err("usage: s3d undo [N] | s3d redo");
        return WorkerCall(a.size() == 3 ? v + " " + a[2] : v);
    }
    if (v == "stroke") {
        if (a.size() < 6) return Err("usage: s3d stroke U0 V0 U1 V1 [SECONDS] [inv] [hold=SECONDS] [to=U,V ...] [wheel=NOTCHES]");
        Script s;
        for (int i = 2; i < 6; i += 2) s.at.push_back({strtof(a[i].c_str(), nullptr), strtof(a[i + 1].c_str(), nullptr)});
        s.secs = a.size() > 6 ? strtof(a[6].c_str(), nullptr) : 1.0f;
        for (size_t i = 7; i < a.size(); ++i) {
            if (a[i] == "inv") s.inv = true;
            else if (a[i].rfind("hold=", 0) == 0) s.hold = strtof(a[i].c_str() + 5, nullptr);
            else if (a[i].rfind("wheel=", 0) == 0) s.wheel = strtof(a[i].c_str() + 6, nullptr);
            else if (a[i].rfind("to=", 0) == 0 && a[i].find(',') != std::string::npos)
                s.at.push_back({strtof(a[i].c_str() + 3, nullptr), strtof(a[i].c_str() + a[i].find(',') + 1, nullptr)});
            else return Err("unknown word " + a[i] + " (inv, hold=SECONDS, to=U,V, wheel=NOTCHES)");
        }
        if (!(s.secs >= 0 && s.secs < 60 && s.hold >= 0 && s.hold < 60)) return Err("SECONDS 0..60");
        if (!(std::fabs(s.wheel) <= 100)) return Err("NOTCHES -100..100");
        {
            std::lock_guard<std::mutex> l(g_m);
            if (!g_on) return Err("sculpt mode is off (s3d mode on)");
            if (g_stroking || g_script.on) return Err("a stroke is running");
            s.on = true;
            s.t0 = NowS();
            g_script = s;
            g_cv.notify_all();
        }
        EnsureWorker();
        // wait for the stroke to end (the worker clears g_script.on after the release tick) + one tick for the record
        const ULONGLONG until = GetTickCount64() + static_cast<ULONGLONG>((s.hold + s.secs) * 1000) + 5000;
        int before;
        {
            std::lock_guard<std::mutex> l(g_m);
            before = g_strokes;
        }
        for (;;) {
            Sleep(20);
            std::lock_guard<std::mutex> l(g_m);
            if (!g_script.on && !g_stroking) {
                std::string r = StateJson();
                r.insert(r.size() - 1, ",\"recorded\":" + std::to_string(g_strokes - before) + ",\"last\":" + (g_log.empty() ? "null" : g_log.back().json));
                return r;
            }
            if (GetTickCount64() > until) return Err("stroke did not finish in time");
        }
    }
    if (v == "export") {
        if (a.size() < 3) return Err("usage: s3d export PATH");
        std::string path = a[2];  // the rest of the line: a path may hold spaces
        for (size_t i = 3; i < a.size(); ++i) path += " " + a[i];
        std::lock_guard<std::mutex> l(g_m);
        std::ofstream f(ResolvePath(path), std::ios::binary | std::ios::trunc);
        if (!f) return Err("cannot write " + path);
        for (const auto& r : g_log) f << r.json << "\n";
        return "{\"ok\":true,\"strokes\":" + std::to_string(g_log.size()) + "}";
    }
    return Err("unknown s3d command");
}

void Install() {
    ld_hd::Install();  // the LD icon bar on ui_hd (sharp) while ui_hd is ready
    const auto& c = config::Get().sculpt3d;
    {
        std::lock_guard<std::mutex> l(g_m);
        g_set.radius = c.radius > 0.05f ? c.radius : 4.0f;
        g_set.strength = c.strength > 0 ? c.strength : 0.5f;
    }
    LOG("sculpt3d_tool: installed (enabled=%d, key %d; worker and kernel start at the first use)", c.enabled ? 1 : 0, c.key);
}

}  // namespace jc3mod::features::sculpt3d_tool
