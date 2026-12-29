#pragma once

// Pure pieces of RL-0 / RL-1 (features/live_roads.cpp; docs/research/RL_roads_live.md §3.2 and §3.5a "Contract RLP1", the binding
// file format): the RLP1 piece-file reader, the piece CRC, the ten per-point arrays of a CRoad, the engine's std::vector header, the
// far-road regeneration rule, the persistence rules (what a check of a kept road does, what `rl status` calls its state) and the
// `rl` command grammar. No game, no Windows; tested by mod/tests/rl_test.cpp. The JSON reader, CRC-32 and the eviction rule are
// live terrain's (LT-2), shared, not copied.

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <utility>
#include <vector>

#include "features/kept_rule.h"
#include "features/live_terrain_apply_math.h"
#include "features/live_terrain_math.h"
#include "features/pick_math.h"

namespace jc3mod::live_roads_math {

namespace am = jc3mod::live_terrain_apply_math;
namespace lm = jc3mod::live_terrain_math;

// --- the ten per-point arrays of a CRoad -----------------------------------------------------------------------------------
// Contract name, offset in CRoad (final PDB, CRoad 0x208: m_ControlPointBanking +0xa0 ... m_ControlPointWidth +0x1c0) and element
// size: f32, except m_ControlPointOpacity and m_ControlPointTextureIndex (vector<unsigned char>). CRoadObject::SetProperties
// (0x1404c2a00) fills them from the object's properties with the engine's vector operator= (vector<float> 0x1400111f0,
// vector<unsigned char> 0x140011330); m_ControlPointTexCoord (+0x1e0) is computed (CRoad::CalculateTexCoords) and not ours.
struct ArrayDef {
    const char* name;
    size_t road_offset;
    size_t elem;
};
constexpr int kArrayCount = 10;
inline constexpr ArrayDef kArrays[kArrayCount] = {
    {"banking", 0xa0, 4},        {"layer2", 0xc0, 4},     {"layer3", 0xe0, 4},     {"layer4", 0x100, 4},
    {"normal_intensity", 0x120, 4}, {"opacity", 0x140, 1}, {"prototype0", 0x160, 4}, {"prototype1", 0x180, 4},
    {"texture_index", 0x1a0, 1}, {"width_scale", 0x1c0, 4}};

inline int ArrayIndex(const std::string& name) {
    for (int i = 0; i < kArrayCount; ++i)
        if (name == kArrays[i].name) return i;
    return -1;
}

// --- the engine's std::vector ------------------------------------------------------------------------------------------------
// The final PDB's std::_Vector_val (VS2012): _Myfirst +0, _Mylast +8, _Myend +0x10, _Alval (the allocator, 1 byte) +0x18; 0x20
// bytes. Our DLL's own std::vector has another layout, so engine calls get this header. The engine only READS the right-hand
// side of vector::operator= and of CCardinalSpline(const vector<float>&) (first / last, retail code), so the header may point at
// our own buffer: the engine copies it into storage of its own allocator.
struct EngineVec {
    const void* first;
    const void* last;
    const void* end;
    uint64_t alval;
};
static_assert(sizeof(EngineVec) == 0x20, "engine std::vector is 0x20 bytes");

inline EngineVec VecOver(const void* p, size_t bytes) {
    const uint8_t* b = bytes ? static_cast<const uint8_t*>(p) : nullptr;
    return EngineVec{b, b ? b + bytes : nullptr, b ? b + bytes : nullptr, 0};
}

// CCardinalSpline::SControlPoint = {CVector3f pos, float a}: 16 bytes. CCardinalSpline(const vector<float>&) (0x14004ce10) makes
// n / 4 points by memcpy when n >= 16 floats and n % 4 == 0, else an empty spline; CRoadObject::SetSpline sets m_HasValidSpline =
// points > 3. So fewer than 4 points is refused (`bad_points`).
constexpr uint32_t kMinPoints = 4;
constexpr uint32_t kMaxPoints = 65536;
constexpr size_t kPointBytes = 16;

// --- the far-road rule -------------------------------------------------------------------------------------------------------
// CRoadMeshManager::GatherRoadsToGenerate (0x1405607b0): roads nearer than 300 m (90000 = [0x142388940]) are always regenerated
// on a request; a farther one only when it has no SRoad in m_Roads yet, or when its SRoad::m_SqDistanceToClosestJunctionWhenGenerated
// (+0x1c, the squared distance it was meshed at) is <= 90000 (lambda 12, 0x14053c4a0). So a far road meshed from far keeps its old
// mesh; writing 0 into that +0x1c makes the engine's own rule regenerate it. True = write it ("forced").
constexpr float kNearSq = 90000.0f;
inline bool NeedsForcedRegen(bool has_mesh, float sq_when_generated) { return has_mesh && sq_when_generated > kNearSq; }

// --- the asphalt of a road that is gone ----------------------------------------------------------------------------------------
// CRoadMeshManager keeps a road's mesh (an SRoad of m_Roads) when the road goes: SortRoads (0x140563ef0) takes an entry out only when a new
// mesh with the same road id is sorted in (lambda 9, 0x140528510, compares CRoad +0x74), and nothing else but the shutdown empties the list. A
// road made again under its id is drawn once; one that is gone for good stays drawn. So the DLL takes the meshes of such roads out itself, the
// way SortRoads does.
struct GoneRoad {
    uintptr_t road = 0;  // the CRoad registered under the id when the road was taken away (0: none, its location is not loaded)
    bool later = false;  // `rl gone`: other roads take its place (a road split at a junction), it goes once their meshes are made
};
enum class GoneStep { kWait, kBack, kTake };
// What to do now with the road of an id: `same` = that CRoad is still registered with the road manager, `other` = another one with the id is
// (the road was made again: the engine replaces the mesh), `quiet` = no location is loading and every wanted road mesh is made.
inline GoneStep StepGone(const GoneRoad& g, bool same, bool other, bool quiet) {
    if (other) return GoneStep::kBack;
    if (same || (g.later && !quiet)) return GoneStep::kWait;
    return GoneStep::kTake;
}
// Moves the elements i of a vector's storage with take[i] to `out`, in their order; the others close up in theirs. Returns how many went. The
// bytes are moved (an SRoad is a render block pointer, a shared_ptr and two numbers: it owns the same things at its new place).
inline size_t TakeElements(uint8_t* first, size_t n, size_t elem, const char* take, uint8_t* out) {
    size_t kept = 0, gone = 0;
    for (size_t i = 0; i < n; ++i) {
        uint8_t* const from = first + i * elem;
        if (take[i])
            memcpy(out + gone++ * elem, from, elem);
        else if (kept++ != i)
            memcpy(first + (kept - 1) * elem, from, elem);
    }
    return gone;
}

// --- one piece and the RLP1 file ---------------------------------------------------------------------------------------------
struct Piece {
    std::string oid_text;  // as the file names it
    uint64_t oid = 0;      // pick_math::ParseOid: objectid48 (12 hex), or a full object-map key (>= 2^48)
    std::string name, loc;
    float world[16] = {};
    std::vector<float> spline;  // 4 n floats: x, y, z, w per control point, object-local, both handles included
    std::vector<uint8_t> arrays[kArrayCount];  // raw bytes: n * elem (n = 0: empty, the vanilla default)
    float fade[2] = {0.0f, 1.0f};              // CRoad +0x50 m_JunctionCutLowT, +0x54 m_JunctionCutHighT
    bool has_file_crc = false;
    uint32_t file_crc = 0;

    uint32_t Points() const { return static_cast<uint32_t>(spline.size() / 4); }
    uint32_t ArrayN(int i) const { return static_cast<uint32_t>(arrays[i].size() / kArrays[i].elem); }
};

struct Pieces {
    long long stroke = 0;
    std::string layer;
    std::vector<Piece> pieces;
};

constexpr size_t kMaxPieces = 4096;

// Piece CRC (contract §3.5a, both sides): zlib CRC-32 over `world` (16 x f32) then the spline (4 n x f32), the bytes as the
// CRoadObject holds them (+0xd0 m_WorldMatrix, +0x120 m_Spline's SControlPoints).
inline uint32_t PieceCrc(const float world[16], const void* spline, size_t points) {
    return lm::Crc32(lm::Crc32(0, world, 64), spline, points * kPointBytes);
}
inline uint32_t PieceCrc(const Piece& p) { return PieceCrc(p.world, p.spline.data(), p.Points()); }

inline std::string CrcHex(uint32_t c) {
    char b[12];
    snprintf(b, sizeof b, "%08x", c);
    return b;
}

namespace detail {

inline bool Finite(const uint8_t* p, size_t floats) {
    for (size_t i = 0; i < floats; ++i) {
        float f;
        memcpy(&f, p + 4 * i, 4);
        if (!std::isfinite(f)) return false;
    }
    return true;
}

// {"offset": O, "n": N} -> the bytes (n * elem) inside the blob; offsets are 16-byte aligned (contract).
inline bool Span(const am::Json* j, size_t elem, uint64_t blob, uint64_t* off, uint32_t* n, std::string* why) {
    long long o = 0, k = 0;
    if (!j || j->kind != am::Json::kObj) return *why = "not an object {offset, n}", false;
    if (!am::Int(j->Get("offset"), 0, 1ll << 40, &o) || !am::Int(j->Get("n"), 0, kMaxPoints, &k)) return *why = "offset / n missing", false;
    if (o % 16) return *why = "offset " + std::to_string(o) + " is not 16-byte aligned", false;
    if (static_cast<uint64_t>(o) + static_cast<uint64_t>(k) * elem > blob)
        return *why = "offset " + std::to_string(o) + " + " + std::to_string(k * static_cast<long long>(elem)) + " B past the end (" +
                      std::to_string(blob) + " B of data)", false;
    *off = static_cast<uint64_t>(o), *n = static_cast<uint32_t>(k);
    return true;
}

inline bool Floats(const am::Json* j, int count, float* out) {
    if (!j || j->kind != am::Json::kArr || j->arr.size() != static_cast<size_t>(count)) return false;
    for (int i = 0; i < count; ++i) {
        const am::Json& v = j->arr[i];
        if (v.kind != am::Json::kNum || !std::isfinite(v.num) || std::fabs(v.num) > 3.0e38) return false;
        out[i] = static_cast<float>(v.num);
    }
    return true;
}

inline bool Text(const am::Json* j, std::string* out) {
    if (!j || j->kind == am::Json::kNull) return true;
    if (j->kind != am::Json::kStr) return false;
    *out = j->str;
    return true;
}

}  // namespace detail

// The header JSON of an RLP1 file and the data after it (live_terrain_apply_math's file layout). The one header reader of the piece file, for its
// road pieces (ParsePieces) and its junction entries (live_junctions_math::ParseJunctions, RL-9).
inline bool Rlp1Body(const std::vector<uint8_t>& file, am::Json* j, const uint8_t** data, uint64_t* blob, std::string* err) {
    return am::OpenBlobFile(file, "RLP1", j, data, blob, err);
}

// Any fault in the file refuses the whole file (nothing is applied); per-piece game refusals (not_loaded, not_road, bad_points, fault)
// are the apply's.
inline bool ParsePieces(const std::vector<uint8_t>& file, Pieces* out, std::string* err) {
    *out = Pieces{};
    am::Json j;
    const uint8_t* data = nullptr;
    uint64_t blob = 0;
    if (!Rlp1Body(file, &j, &data, &blob, err)) return false;
    long long v = 0;
    if (const am::Json* s = j.Get("stroke")) {
        if (!am::Int(s, -(1ll << 52), 1ll << 52, &v)) return *err = "RLP1: stroke is not an integer", false;
        out->stroke = v;
    }
    if (!detail::Text(j.Get("layer"), &out->layer)) return *err = "RLP1: layer is not a string", false;
    const am::Json* ps = j.Get("pieces");
    if (!ps || ps->kind != am::Json::kArr) return *err = "RLP1: pieces missing", false;
    if (ps->arr.size() > kMaxPieces) return *err = "RLP1: more than " + std::to_string(kMaxPieces) + " pieces", false;
    for (size_t k = 0; k < ps->arr.size(); ++k) {
        const am::Json& pj = ps->arr[k];
        std::string at = "RLP1: piece " + std::to_string(k);
        if (pj.kind != am::Json::kObj) return *err = at + " is not an object", false;
        Piece p;
        const am::Json* oid = pj.Get("oid");
        if (!oid || oid->kind != am::Json::kStr || !pick_math::ParseOid(oid->str.c_str(), &p.oid) || oid->str.find(':') != std::string::npos)
            return *err = at + ": oid is not a hex object id", false;
        p.oid_text = oid->str;
        at += " (oid " + p.oid_text + ")";
        for (const Piece& q : out->pieces)
            if (q.oid == p.oid) return *err = at + ": oid twice in one file", false;
        if (!detail::Text(pj.Get("name"), &p.name) || !detail::Text(pj.Get("loc"), &p.loc)) return *err = at + ": name / loc are not strings", false;
        if (!detail::Floats(pj.Get("world"), 16, p.world)) return *err = at + ": world is not 16 finite numbers", false;
        uint64_t off = 0;
        uint32_t n = 0;
        std::string why;
        if (!detail::Span(pj.Get("spline"), kPointBytes, blob, &off, &n, &why)) return *err = at + ": spline: " + why, false;
        if (!detail::Finite(data + off, 4ull * n)) return *err = at + ": spline has a value that is not finite", false;
        p.spline.resize(4ull * n);
        if (n) memcpy(p.spline.data(), data + off, kPointBytes * n);
        const am::Json* arrs = pj.Get("arrays");
        if (!arrs || arrs->kind != am::Json::kObj) return *err = at + ": arrays missing", false;
        bool seen[kArrayCount] = {};
        for (const auto& kv : arrs->obj) {
            const int i = ArrayIndex(kv.first);
            if (i < 0) return *err = at + ": unknown array " + kv.first, false;
            if (seen[i]) return *err = at + ": array " + kv.first + " twice", false;
            seen[i] = true;
            uint64_t ao = 0;
            uint32_t an = 0;
            if (!detail::Span(&kv.second, kArrays[i].elem, blob, &ao, &an, &why)) return *err = at + ": array " + kv.first + ": " + why, false;
            if (an != 0 && (n < 2 || an != n - 2))
                return *err = at + ": array " + kv.first + " has " + std::to_string(an) + " values (0 or points - 2 = " +
                              std::to_string(n >= 2 ? n - 2 : 0) + ")", false;
            if (kArrays[i].elem == 4 && !detail::Finite(data + ao, an)) return *err = at + ": array " + kv.first + " has a value that is not finite", false;
            p.arrays[i].assign(data + ao, data + ao + an * kArrays[i].elem);
        }
        for (int i = 0; i < kArrayCount; ++i)
            if (!seen[i]) return *err = at + ": array " + kArrays[i].name + " missing (all ten are always present)", false;
        if (!detail::Floats(pj.Get("fade"), 2, p.fade)) return *err = at + ": fade is not [low, high]", false;
        const am::Json* fc = pj.Get("file_crc");
        if (!fc) return *err = at + ": file_crc missing (null when the file has no such object)", false;
        if (fc->kind != am::Json::kNull) {
            if (!am::Crc(*fc, &p.file_crc)) return *err = at + ": file_crc is not a CRC-32", false;
            p.has_file_crc = true;
        }
        out->pieces.push_back(std::move(p));
    }
    return true;
}

// --- persistence (LT-2 pattern: kept per OID, re-applied on stream-in, synced / dropped by CRC) ------------------------------
// What a check of a kept road does. `new_instance` = the loaded CRoadObject (or its CRoad) is not the one the edit was applied to
// (it streamed out and in again, or the edit was kept for its stream-in): the object holds what its file holds, arrays and fade
// included, so an edit made on that file is applied again (even when only arrays / fade changed and the CRC is the file's).
// The registry keeps only what the files lack: a new instance that holds the edit was loaded from a file that has it (the settle
// installed the edit), so the entry is done (kSynced: dropped). Kept with its old file CRC, it would re-apply the edit the day the
// files go back to that file (undo while live editing is off, then Play): a road neither the editor nor the files have.
// The rule is kept_rule::Decide, shared with live terrain (one function, rl6 §11); here on the piece CRC.
using Act = kept_rule::Keep;

inline Act Classify(uint32_t live, bool has_file, uint32_t file, uint32_t kept, bool new_instance) {
    return kept_rule::Decide(live == kept, has_file, live == file, new_instance);
}

// One watcher check of a kept entry: Classify, and the base it learns (the first file a road meets is its base from now on).
inline Act Watch(uint32_t live, bool* has_file, uint32_t* file, uint32_t kept, bool new_instance) {
    const Act a = Classify(live, *has_file, *file, kept, new_instance);
    if (!*has_file) *has_file = true, *file = live;
    return a;
}

// `rl status` state: unloaded; live = the loaded object shows the kept edit and that edit is not its file; synced = it shows what
// the file holds as far as the DLL knows (no edit kept, the edit equals the file, or a re-apply is due in this frame).
inline const char* StatusState(bool loaded, bool has_kept, uint32_t live, uint32_t kept, bool has_file, uint32_t file) {
    if (!loaded) return "unloaded";
    if (has_kept && live == kept && !(has_file && kept == file)) return "live";
    return "synced";
}

// The file CRC a kept entry carries after an apply: the piece's (the editor names the file installed now; a newer one wins over an
// older entry's), else the entry's, else the live CRC before the first apply on a loaded object (that object holds its file).
inline bool FileBase(bool piece_has, uint32_t piece_file, bool kept_has, uint32_t kept_file, bool loaded, uint32_t pre_live, uint32_t* out) {
    if (piece_has) return *out = piece_file, true;
    if (kept_has) return *out = kept_file, true;
    if (loaded) return *out = pre_live, true;
    return false;
}

constexpr size_t kMaxKept = 4096;
constexpr size_t kMaxKeptBytes = 64u << 20;
constexpr size_t kChecksPerFrame = 64;
constexpr int kMaxReapplyFails = 3;

// --- RL-7b: one road graph file (build/reports/rl6-handles.md §9) ----------------------------------------------------------------
// CRoadGraphManager::CreateResource (0x14065a220) walks the ADF instances of the bytes it is given and replaces, per instance, the
// manager's entry of that kind: a RoadGraph (ADF type 0x7085c625) the m_Graphs entry of the same m_RoadTypeHash (SRoadGraph +0x08) plus
// that type's pathfind state, a RoutesCollection (0x830a093d) the trains' routes (+0x20), a RoadGraphRoadExtraInfo (0x7cbe0434) +0x28.
// So `rl graph` takes only what roadgraph.roadgraphc holds: exactly one RoadGraph of road type "Road" (0x539ef1fe; the rail graph is
// "Railway" 0x7c0f3699), at most one extra info, nothing else (no routes: they would swap the trains' routes under running trains).
constexpr uint32_t kAdfRoadGraph = 0x7085c625, kAdfRoutes = 0x830a093d, kAdfRoadExtraInfo = 0x7cbe0434;
constexpr uint32_t kRoadTypeRoad = 0x539ef1fe;
// The other two graphs GetRoadGraphEdgeIDForRoad (0x14065a540) looks a loaded road up in: road type 1 (water) and 10 (rail spline).
constexpr uint32_t kRoadTypeWater = 0xf6c1fed4, kRoadTypeRail = 0x3fbe3024;
constexpr size_t kGraphTypeHash = 0x08, kGraphNodeCount = 0x18, kGraphEdgeCount = 0x28, kGraphBytes = 0x88;  // SRoadGraph (final PDB)

struct AdfInstance {
    uint32_t type = 0;         // ADF type hash (AdfContextGetInstanceInfo)
    bool known = false;        // the manager's ADF context knows the type (error 0)
    uint32_t road_type = 0;    // RoadGraph only: m_RoadTypeHash as the file holds it
};

// "" = a road graph file `rl graph` may load; else why not.
inline std::string RoadGraphFileProblem(const std::vector<AdfInstance>& inst) {
    if (inst.empty()) return "no ADF instances (not an ADF file, or an empty one)";
    int graphs = 0, extra = 0;
    for (const AdfInstance& i : inst) {
        if (i.type == kAdfRoadGraph) {
            ++graphs;
            if (!i.known) return "the game's road graph context does not know the RoadGraph type of this file";
            if (i.road_type != kRoadTypeRoad) {
                char b[96];
                snprintf(b, sizeof b, "a graph of road type %08x, not the road graph (Road %08x; Railway is 7c0f3699)", i.road_type, kRoadTypeRoad);
                return b;
            }
        } else if (i.type == kAdfRoadExtraInfo) {
            ++extra;
        } else if (i.type == kAdfRoutes) {
            return "the file holds a RoutesCollection (routes.routec): loading it would replace the trains' routes";
        } else {
            char b[64];
            snprintf(b, sizeof b, "an ADF instance of type %08x (not a road graph file)", i.type);
            return b;
        }
    }
    if (graphs != 1) return graphs ? "more than one RoadGraph in the file" : "no RoadGraph in the file";
    if (extra > 1) return "more than one RoadGraphRoadExtraInfo in the file";
    return "";
}

// True when no 8-byte word of [p, p + n) points into the buffer [b, b + size): the instance the engine read is a copy of its own.
inline bool NoPointerInto(const uint8_t* words, size_t n, uintptr_t b, size_t size) {
    for (size_t i = 0; i + 8 <= n; i += 8) {
        uint64_t v;
        memcpy(&v, words + i, 8);
        if (v >= b && v < b + size) return false;
    }
    return true;
}

constexpr int kGraphWaitFrames = 600;  // `rl graph` waits this many location updates for a streamer road graph load to finish

// --- grammar ---------------------------------------------------------------------------------------------------------------
enum class Cmd { kProbe, kList, kSet, kStatus, kForget, kPersistList, kGraph, kGone };

struct Request {
    Cmd cmd = Cmd::kProbe;
    std::vector<std::pair<std::string, uint64_t>> oids;  // probe: one; status: any (none = all kept); forget: one; gone: any
    bool all = false;                                    // forget all
    std::string path;                                    // set: the RLP1 file (may contain spaces: the rest of the line)
    double radius = 500;                                 // list
};

inline const char* Usage() {
    return "usage: rl probe OID | rl list [RADIUS] (m, default 500) | rl set PATH (an RLP1 file) | rl status [OID ...] | "
           "rl forget OID|all | rl persist list | rl graph PATH (a roadgraph.roadgraphc) | rl gone OID [OID ...]   (OID = 12 hex digits, objects.json form)";
}

inline bool ParseCommand(const std::vector<std::string>& a, Request* r, std::string* err) {
    *r = Request{};
    if (a.size() < 2 || a[0] != "rl") return *err = Usage(), false;
    auto oid = [](const std::string& s, uint64_t* v) { return s.find(':') == std::string::npos && pick_math::ParseOid(s.c_str(), v); };
    const std::string& c = a[1];
    if (c == "probe") {
        uint64_t v = 0;
        if (a.size() != 3 || !oid(a[2], &v)) return *err = Usage(), false;
        r->cmd = Cmd::kProbe, r->oids.emplace_back(a[2], v);
        return true;
    }
    if (c == "list") {
        r->cmd = Cmd::kList;
        if (a.size() == 2) return true;
        double d = 0;
        if (a.size() != 3 || !lm::ParseNum(a[2], &d) || d < 1 || d > 20000) return *err = "rl list: RADIUS is 1..20000 m", false;
        r->radius = d;
        return true;
    }
    if (c == "set" || c == "graph") {
        r->cmd = c == "set" ? Cmd::kSet : Cmd::kGraph;
        for (size_t i = 2; i < a.size(); ++i) r->path += (i > 2 ? " " : "") + a[i];
        if (r->path.size() >= 2 && r->path.front() == '"' && r->path.back() == '"') r->path = r->path.substr(1, r->path.size() - 2);
        if (r->path.empty()) return *err = Usage(), false;
        return true;
    }
    if (c == "status" || (c == "gone" && a.size() > 2)) {
        r->cmd = c == "gone" ? Cmd::kGone : Cmd::kStatus;
        if (a.size() > 2 + 256) return *err = "rl " + c + ": at most 256 OIDs per line", false;
        for (size_t i = 2; i < a.size(); ++i) {
            uint64_t v = 0;
            if (!oid(a[i], &v)) return *err = "rl " + c + ": bad OID '" + a[i] + "'", false;
            r->oids.emplace_back(a[i], v);
        }
        return true;
    }
    if (c == "forget") {
        r->cmd = Cmd::kForget;
        uint64_t v = 0;
        if (a.size() == 3 && a[2] == "all") return r->all = true, true;
        if (a.size() != 3 || !oid(a[2], &v)) return *err = Usage(), false;
        r->oids.emplace_back(a[2], v);
        return true;
    }
    if (c == "persist") {
        if (a.size() != 3 || a[2] != "list") return *err = Usage(), false;
        r->cmd = Cmd::kPersistList;
        return true;
    }
    return *err = Usage(), false;
}

}  // namespace jc3mod::live_roads_math
