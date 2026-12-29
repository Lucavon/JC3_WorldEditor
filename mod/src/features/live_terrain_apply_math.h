#pragma once

// Pure pieces of LT-2 `lt apply` / `lt revert` (features/live_terrain.cpp, docs/research/LT_live_terrain.md §6.1a, §7): the LTP1
// payload reader (a small JSON reader for its header), the apply plan (which payload arrays are written, which are already live,
// which are refused), Construct's QuadInfo -> SQuadMetaData transform, the changed-row range of a 2-D array, the cull-bucket copy
// that keeps the live occludee handle, and the command grammar. No game, no Windows; tested by mod/tests/lt2_test.cpp.

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "features/kept_rule.h"
#include "features/live_terrain_math.h"

namespace jc3mod::live_terrain_apply_math {

// --- a small JSON reader (objects, arrays, strings, numbers, true / false / null; enough for the LTP1 header) -----------------
struct Json {
    enum Kind { kNull, kBool, kNum, kStr, kArr, kObj } kind = kNull;
    bool b = false;
    double num = 0;
    std::string str;
    std::vector<Json> arr;
    std::vector<std::pair<std::string, Json>> obj;

    const Json* Get(const char* key) const {
        if (kind != kObj) return nullptr;
        for (const auto& kv : obj)
            if (kv.first == key) return &kv.second;
        return nullptr;
    }
};

class JsonReader {
public:
    JsonReader(const char* p, size_t n) : p_(p), end_(p + n) {}

    bool Parse(Json* out, std::string* err) {
        if (!Value(out, 0)) return *err = "JSON: " + err_ + " at byte " + std::to_string(pos()), false;
        Ws();
        if (p_ != end_) return *err = "JSON: trailing bytes at " + std::to_string(pos()), false;
        return true;
    }

private:
    const char* p_;
    const char* end_;
    const char* start_ = p_;
    std::string err_;

    size_t pos() const { return static_cast<size_t>(p_ - start_); }
    void Ws() {
        while (p_ < end_ && (*p_ == ' ' || *p_ == '\t' || *p_ == '\n' || *p_ == '\r')) ++p_;
    }
    bool Fail(const char* m) { return err_ = m, false; }
    bool Lit(const char* s) {
        const size_t n = strlen(s);
        if (static_cast<size_t>(end_ - p_) < n || memcmp(p_, s, n)) return false;
        p_ += n;
        return true;
    }
    static void Utf8(uint32_t c, std::string* o) {
        if (c < 0x80) *o += static_cast<char>(c);
        else if (c < 0x800) *o += static_cast<char>(0xc0 | c >> 6), *o += static_cast<char>(0x80 | (c & 0x3f));
        else *o += static_cast<char>(0xe0 | c >> 12), *o += static_cast<char>(0x80 | (c >> 6 & 0x3f)), *o += static_cast<char>(0x80 | (c & 0x3f));
    }
    bool Str(std::string* o) {
        if (p_ >= end_ || *p_ != '"') return Fail("string expected");
        ++p_;
        while (p_ < end_ && *p_ != '"') {
            char ch = *p_++;
            if (ch != '\\') {
                *o += ch;
                continue;
            }
            if (p_ >= end_) return Fail("bad escape");
            ch = *p_++;
            switch (ch) {
                case '"': case '\\': case '/': *o += ch; break;
                case 'b': *o += '\b'; break;
                case 'f': *o += '\f'; break;
                case 'n': *o += '\n'; break;
                case 'r': *o += '\r'; break;
                case 't': *o += '\t'; break;
                case 'u': {
                    if (end_ - p_ < 4) return Fail("bad \\u escape");
                    uint32_t c = 0;
                    for (int i = 0; i < 4; ++i) {
                        const char h = *p_++;
                        c = c << 4 | static_cast<uint32_t>(h >= '0' && h <= '9' ? h - '0' : h >= 'a' && h <= 'f' ? h - 'a' + 10 : h >= 'A' && h <= 'F' ? h - 'A' + 10 : 99);
                        if (c > 0xffff) return Fail("bad \\u escape");
                    }
                    Utf8(c, o);  // surrogate pairs are kept as two 3-byte sequences (names are ASCII)
                    break;
                }
                default: return Fail("bad escape");
            }
        }
        if (p_ >= end_) return Fail("unterminated string");
        ++p_;
        return true;
    }
    bool Value(Json* v, int depth) {
        if (depth > 32) return Fail("nested too deep");
        Ws();
        if (p_ >= end_) return Fail("value expected");
        const char ch = *p_;
        if (ch == '{') {
            ++p_;
            v->kind = Json::kObj;
            Ws();
            if (p_ < end_ && *p_ == '}') return ++p_, true;
            for (;;) {
                Ws();
                std::string k;
                if (!Str(&k)) return false;
                Ws();
                if (p_ >= end_ || *p_ != ':') return Fail("':' expected");
                ++p_;
                v->obj.emplace_back(std::move(k), Json{});
                if (!Value(&v->obj.back().second, depth + 1)) return false;
                Ws();
                if (p_ < end_ && *p_ == ',') { ++p_; continue; }
                if (p_ < end_ && *p_ == '}') return ++p_, true;
                return Fail("',' or '}' expected");
            }
        }
        if (ch == '[') {
            ++p_;
            v->kind = Json::kArr;
            Ws();
            if (p_ < end_ && *p_ == ']') return ++p_, true;
            for (;;) {
                v->arr.emplace_back();
                if (!Value(&v->arr.back(), depth + 1)) return false;
                Ws();
                if (p_ < end_ && *p_ == ',') { ++p_; continue; }
                if (p_ < end_ && *p_ == ']') return ++p_, true;
                return Fail("',' or ']' expected");
            }
        }
        if (ch == '"') return v->kind = Json::kStr, Str(&v->str);
        if (Lit("true")) return v->kind = Json::kBool, v->b = true, true;
        if (Lit("false")) return v->kind = Json::kBool, v->b = false, true;
        if (Lit("null")) return v->kind = Json::kNull, true;
        if (ch == '-' || (ch >= '0' && ch <= '9')) {
            const char* s = p_;
            while (p_ < end_ && (strchr("+-.eE", *p_) || (*p_ >= '0' && *p_ <= '9'))) ++p_;
            std::string t(s, p_);
            char* e = nullptr;
            v->num = strtod(t.c_str(), &e);
            if (!e || *e) return Fail("bad number");
            v->kind = Json::kNum;
            return true;
        }
        return Fail("unexpected character");
    }
};

// MAGIC (4 bytes) | u32 json_len | JSON object (UTF-8) | data: the header and the data after it. The one header reader of the live payload files
// (LTP1 below, RLP1 in live_roads_math.h, LTB1 in sculpt3d_bake_math.h).
constexpr size_t kMaxPayload = 64u << 20;
inline bool OpenBlobFile(const std::vector<uint8_t>& file, const char* magic, Json* j, const uint8_t** data, uint64_t* blob, std::string* err) {
    const std::string m = magic;
    if (file.size() < 8 || memcmp(file.data(), magic, 4)) return *err = "not an " + m + " file (magic)", false;
    if (file.size() > kMaxPayload) return *err = m + " file too big (" + std::to_string(file.size()) + " B)", false;
    uint32_t jl = 0;
    memcpy(&jl, file.data() + 4, 4);
    if (jl == 0 || 8ull + jl > file.size()) return *err = m + " json_len " + std::to_string(jl) + " past the end of the file", false;
    JsonReader rd(reinterpret_cast<const char*>(file.data() + 8), jl);
    if (!rd.Parse(j, err)) return *err = m + " " + *err, false;
    if (j->kind != Json::kObj) return *err = m + " header is not a JSON object", false;
    *data = file.data() + 8 + jl;
    *blob = file.size() - 8 - jl;
    return true;
}

// --- LTP1 (LT §6.1a): "LTP1" | u32 json_len | JSON | raw array bytes (offsets count from the first byte after the JSON) ----------
struct PayloadArray {
    std::string name;
    uint64_t offset = 0, size = 0;
    const uint8_t* bytes = nullptr;  // into Payload::raw
    uint32_t crc = 0;                // CRC-32 of the payload bytes (zlib.crc32)
    bool has_base = false;
    uint32_t base = 0;               // the game's CRC-32 of this array before the edit
};

struct Payload {
    int lod = 0, x = 0, z = 0;
    long long stroke = 0;
    std::vector<PayloadArray> arrays;
    std::vector<std::pair<std::string, uint32_t>> base;  // all of "base" (also names without an array)
    bool has_bbox = false;
    float bbox[6] = {};
    std::vector<uint8_t> raw;  // the whole file (arrays point into it)
};

inline bool Int(const Json* j, long long lo, long long hi, long long* out) {
    if (!j || j->kind != Json::kNum || j->num != std::floor(j->num) || j->num < static_cast<double>(lo) || j->num > static_cast<double>(hi))
        return false;
    *out = static_cast<long long>(j->num);
    return true;
}

// A CRC as JSON: a number (zlib.crc32) or a hex string ("d83c94da", the `lt probe` style; "0x" optional).
inline bool Crc(const Json& j, uint32_t* out) {
    if (j.kind == Json::kNum) {
        if (j.num < 0 || j.num > 4294967295.0 || j.num != std::floor(j.num)) return false;
        *out = static_cast<uint32_t>(j.num);
        return true;
    }
    if (j.kind != Json::kStr || j.str.empty() || j.str.size() > 10) return false;
    const char* s = j.str.c_str();
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) s += 2;
    char* e = nullptr;
    const unsigned long v = strtoul(s, &e, 16);
    if (!*s || !e || *e) return false;
    *out = static_cast<uint32_t>(v);
    return true;
}

inline bool ParsePayload(std::vector<uint8_t> file, Payload* p, std::string* err) {
    *p = Payload{};
    Json j;
    const uint8_t* data = nullptr;
    uint64_t blob = 0;
    if (!OpenBlobFile(file, "LTP1", &j, &data, &blob, err)) return false;
    long long v;
    if (!Int(j.Get("lod"), 9, 12, &v)) return *err = "LTP1: lod missing or not 9..12", false;
    p->lod = static_cast<int>(v);
    if (!Int(j.Get("x"), -1, 4096, &v)) return *err = "LTP1: x missing or out of range", false;
    p->x = static_cast<int>(v);
    if (!Int(j.Get("z"), -1, 4096, &v)) return *err = "LTP1: z missing or out of range", false;
    p->z = static_cast<int>(v);
    if (const Json* s = j.Get("stroke")) {
        if (!Int(s, -(1ll << 52), 1ll << 52, &v)) return *err = "LTP1: stroke is not an integer", false;
        p->stroke = v;
    }
    const Json* base = j.Get("base");
    if (base && base->kind != Json::kObj) return *err = "LTP1: base is not an object", false;
    if (base)
        for (const auto& kv : base->obj) {
            uint32_t c;
            if (!Crc(kv.second, &c)) return *err = "LTP1: base." + kv.first + " is not a CRC-32", false;
            p->base.emplace_back(kv.first, c);
        }
    const Json* arrs = j.Get("arrays");
    if (!arrs || arrs->kind != Json::kArr) return *err = "LTP1: arrays missing", false;
    for (const Json& a : arrs->arr) {
        const Json* n = a.Get("name");
        long long off, size;
        if (!n || n->kind != Json::kStr || n->str.empty()) return *err = "LTP1: an array has no name", false;
        if (!Int(a.Get("offset"), 0, 1ll << 40, &off) || !Int(a.Get("size"), 0, 1ll << 40, &size))
            return *err = "LTP1: array " + n->str + ": offset / size missing", false;
        if (static_cast<uint64_t>(off) + static_cast<uint64_t>(size) > blob)
            return *err = "LTP1: array " + n->str + " (" + std::to_string(off) + " + " + std::to_string(size) + ") past the end (" +
                          std::to_string(blob) + " B of arrays)", false;
        for (const auto& q : p->arrays)
            if (q.name == n->str) return *err = "LTP1: array " + n->str + " twice", false;
        PayloadArray pa;
        pa.name = n->str, pa.offset = static_cast<uint64_t>(off), pa.size = static_cast<uint64_t>(size);
        for (const auto& b : p->base)
            if (b.first == pa.name) pa.has_base = true, pa.base = b.second;
        p->arrays.push_back(pa);
    }
    if (const Json* bb = j.Get("bbox")) {
        if (bb->kind != Json::kArr || bb->arr.size() != 6) return *err = "LTP1: bbox is not 6 numbers", false;
        for (int i = 0; i < 6; ++i) {
            if (bb->arr[i].kind != Json::kNum || !std::isfinite(bb->arr[i].num) || std::fabs(bb->arr[i].num) > 1e6)
                return *err = "LTP1: bbox is not 6 finite numbers", false;
            p->bbox[i] = static_cast<float>(bb->arr[i].num);
        }
        if (p->bbox[0] > p->bbox[3] || p->bbox[1] > p->bbox[4] || p->bbox[2] > p->bbox[5]) return *err = "LTP1: bbox min > max", false;
        p->has_bbox = true;
    }
    const size_t head = static_cast<size_t>(data - file.data());
    p->raw = std::move(file);
    data = p->raw.data() + head;
    for (auto& a : p->arrays) {
        a.bytes = data + a.offset;
        a.crc = live_terrain_math::Crc32(0, a.bytes, static_cast<size_t>(a.size));
    }
    return true;
}

// --- the apply plan -----------------------------------------------------------------------------------------------------
// Arrays LT-2 writes (LOD 9 render + the CPU copies collision samples): the height edit's arrays (terrain_gen_vanilla
// edit_arrays). Every other `lt probe` array is topology / material: it must equal the game's copy (or it is refused).
inline bool IsLiveArray(const std::string& n) {
    return n == "positions" || n == "displacement" || n == "quad_infos" || n == "primitives" || n == "cull_buckets" ||
           n == "material_duplex";  // LT-5: the ground material (LOD 9 duplex map, CPU + its R32_UINT texture)
}
inline bool IsFixedArray(const std::string& n) {
    static const char* const k[] = {"vertices", "indices", "triangle_map", "triangle_indices", "group_tri_indices", "baked_detail",
                                    "normal", "color", "ssdf_atlas", "indirection"};
    for (const char* s : k)
        if (n == s) return true;
    return false;
}

struct Live {
    bool present = false;  // the game holds this array (pointer set, size known)
    uint32_t size = 0, crc = 0;
};

enum class Act { kApply, kUnchanged, kIgnored };

struct PlanItem {
    size_t index;  // into Payload::arrays
    Act act;
    std::string note;
};

// Decide per payload array; false + reason when the payload must be refused as a whole (nothing is written then). `live(name)`
// returns the game's current size / CRC of an array. Rules: a live array needs a base CRC and the same size; live CRC == base ->
// apply (or unchanged when the payload equals it too); live CRC == the payload's own CRC -> unchanged (already applied, e.g. the
// same tick twice); else stale -> refused. A fixed array must equal the game's copy. Unknown names (collision tree bytes, LT-3)
// are ignored.
inline bool MakePlan(const Payload& p, const std::function<Live(const std::string&)>& live, std::vector<PlanItem>* out, std::string* why) {
    out->clear();
    for (size_t i = 0; i < p.arrays.size(); ++i) {
        const PayloadArray& a = p.arrays[i];
        if (IsLiveArray(a.name)) {
            const Live l = live(a.name);
            if (!l.present) return *why = a.name + ": the game holds no CPU copy of it for this patch", false;
            if (l.size != a.size)
                return *why = a.name + ": size " + std::to_string(a.size) + " B, the game's is " + std::to_string(l.size) + " B (other mesh: "
                              "the patch file changed since the base was read)", false;
            if (!a.has_base) return *why = a.name + ": no base CRC in the payload", false;
            if (l.crc == a.crc) out->push_back({i, Act::kUnchanged, l.crc == a.base ? "" : "already applied"});
            else if (l.crc == a.base) out->push_back({i, Act::kApply, ""});
            else {
                char b[160];
                snprintf(b, sizeof b, "stale base: %s is %08x in the game, payload base %08x (re-streamed or edited since; re-read and re-send)",
                         a.name.c_str(), l.crc, a.base);
                return *why = b, false;
            }
        } else if (IsFixedArray(a.name)) {
            const Live l = live(a.name);
            if (!l.present) out->push_back({i, Act::kIgnored, "not held by the game at this LOD"});
            else if (l.size == a.size && l.crc == a.crc) out->push_back({i, Act::kUnchanged, ""});
            else return *why = a.name + " differs from the game's copy: not live-editable (topology / material), needs the build", false;
        } else {
            out->push_back({i, Act::kIgnored, a.name == "collision_tree" ? "collision: written at kPostSim after the render apply (LT-3)" : "unknown to LT-2"});
        }
    }
    return true;
}

// --- engine transforms ---------------------------------------------------------------------------------------------------
// Construct 0x1410ca280 (LOD 9): SQuadMetaData (24 B, PDB) from STerrainPatchQuadInfo (24 B):
//   +0 m_QuadBoundingInfo = q.m_BoundsInfo (+16), +4 m_QuadIndexStart = (q.m_IndexInfo & 0x7fffff) * 3, +8 m_QuadGroupStart = q+4,
//   +12 m_MinS = q+8, +14 m_MinT = q+10, +16 m_LogSize = {2: 0, 4: 1, 8: 2, else 3}[MaxS - MinS], +20 m_NumTriangles = q byte 3.
inline void QuadMeta(const uint8_t* q, uint8_t* out) {
    uint32_t idx, group, bounds;
    uint16_t mins, mint, maxs;
    memcpy(&idx, q, 4), memcpy(&group, q + 4, 4), memcpy(&mins, q + 8, 2), memcpy(&mint, q + 10, 2), memcpy(&maxs, q + 12, 2);
    memcpy(&bounds, q + 16, 4);
    const int d = static_cast<int>(maxs) - static_cast<int>(mins);
    const uint32_t log = d == 2 ? 0u : d == 4 ? 1u : d == 8 ? 2u : 3u;
    const uint32_t start = (idx & 0x7fffff) * 3, tris = q[3];
    memcpy(out, &bounds, 4), memcpy(out + 4, &start, 4), memcpy(out + 8, &group, 4), memcpy(out + 12, &mins, 2), memcpy(out + 14, &mint, 2);
    memcpy(out + 16, &log, 4), memcpy(out + 20, &tris, 4);
}

constexpr uint32_t kQuadMetaPerPatch = 0x2000;  // quads per slot of the shared SQuadMetaData buffer (Construct)
inline uint32_t QuadMetaSlot(int x, int z) { return (static_cast<uint32_t>(x) & 7u) + (static_cast<uint32_t>(z) & 7u) * 8u; }

// First / last row that differs between two row-major arrays; false when equal.
inline bool ChangedRows(const uint8_t* a, const uint8_t* b, size_t row_bytes, size_t rows, size_t* r0, size_t* r1) {
    size_t lo = rows, hi = 0;
    for (size_t r = 0; r < rows; ++r)
        if (memcmp(a + r * row_bytes, b + r * row_bytes, row_bytes)) {
            if (lo == rows) lo = r;
            hi = r;
        }
    if (lo == rows) return false;
    *r0 = lo, *r1 = hi;
    return true;
}

// Cull buckets (SCullBucket, 18 B): copy the new ones over the live ones but keep each live m_BFBCOcludeeHandle (+16, runtime state).
constexpr size_t kCullBucketSize = 18;
inline void CopyCullBuckets(uint8_t* live, const uint8_t* src, size_t n) {
    for (size_t i = 0; i < n; ++i) memcpy(live + i * kCullBucketSize, src + i * kCullBucketSize, 16);
}
// The buckets as written by CopyCullBuckets: src with the handles of `live`, for CRC / revert bookkeeping.
inline std::vector<uint8_t> MergedCullBuckets(const uint8_t* live, const uint8_t* src, size_t n) {
    std::vector<uint8_t> o(live, live + n * kCullBucketSize);
    CopyCullBuckets(o.data(), src, n);
    return o;
}

// --- persistence (kept payloads, re-applied on stream-in) ----------------------------------------------------------------
// What a watched patch holds, judged by the CRCs of the live arrays against the kept edit and the file the edit was made on; the
// answer is the rule shared with live roads (kept_rule::Decide): the same instance holding the edit = nothing; a fresh instance (it
// streamed in again) holding the edit = synced, the entry goes (the installed file holds it); the base file = re-apply; else the
// file changed under the edit (a build / settle installed a new one): the file wins.
using Stream = kept_rule::Keep;

using Crcs = std::vector<std::pair<std::string, uint32_t>>;

inline bool Find(const Crcs& v, const std::string& n, uint32_t* out) {
    for (const auto& kv : v)
        if (kv.first == n) return *out = kv.second, true;
    return false;
}

// `live` / `file` / `kept` per array name (the five live arrays). An array missing from `live` counts as a mismatch (drop).
// fresh = a new instance of the patch (its signature changed since the edit was applied or re-applied).
inline Stream Classify(const Crcs& live, const Crcs& file, const Crcs& kept, bool fresh) {
    bool is_kept = true, is_file = true;
    for (const auto& k : kept) {
        uint32_t l, f;
        if (!Find(live, k.first, &l)) return Stream::kDrop;
        is_kept &= l == k.second;
        is_file &= Find(file, k.first, &f) && l == f;
    }
    return kept_rule::Decide(is_kept, true, is_file, fresh);
}

// F2 (rl8-settle.md §10): an `lt apply` whose patch is not loaded or not plainly constructed (a settle's restream rebuilding it) is kept
// as a pending entry instead of refused, as `rl set` keeps a not_loaded piece and `veg set` a pending block. When the patch is constructed
// the entry is judged like any kept edit on a fresh instance (Classify(live, file, kept, true)): `file` = the payload's base CRCs, `kept`
// = its arrays' CRCs, of the live render arrays `names` only (the payload's LT-3 collision tree goes to its own store). So the base file
// -> apply, the payload already there -> synced, another file -> the file wins.
inline void PendingCrcs(const Payload& p, const char* const* names, size_t n, Crcs* file, Crcs* kept) {
    file->clear();
    kept->clear();
    for (const auto& a : p.arrays) {
        bool live = false;
        for (size_t i = 0; i < n && !live; ++i) live = a.name == names[i];
        if (!live) continue;
        if (a.has_base) file->emplace_back(a.name, a.base);
        kept->emplace_back(a.name, a.crc);
    }
}

// Index of the entry to evict so that `n_after` entries / `bytes_after` bytes fit the caps: the least recently applied
// (smallest `last_use`), -1 when everything fits.
inline int EvictIndex(const std::vector<unsigned long long>& last_use, size_t n_after, size_t max_n, size_t bytes_after, size_t max_bytes) {
    if (last_use.empty() || (n_after <= max_n && bytes_after <= max_bytes)) return -1;
    size_t best = 0;
    for (size_t i = 1; i < last_use.size(); ++i)
        if (last_use[i] < last_use[best]) best = i;
    return static_cast<int>(best);
}

// --- grammar ---------------------------------------------------------------------------------------------------------------
enum class Cmd { kApply, kRevert, kForget, kPersistList, kPersistClear };

struct ApplyRequest {
    Cmd cmd = Cmd::kApply;
    bool revert = false;  // == (cmd == kRevert)
    std::string path;     // apply: the LTP1 file (may contain spaces: the rest of the line)
    int px = 0, pz = 0, lod = 9;
};

inline const char* ApplyUsage() {
    return "usage: lt apply PATH (an LTP1 file, LT §6.1a) | lt revert PX PZ | lt forget PX PZ (LOD 9 patch coordinates) | "
           "lt persist list | lt persist clear";
}

inline bool IsApplyCommand(const std::vector<std::string>& a) {
    return a.size() >= 2 && a[0] == "lt" && (a[1] == "apply" || a[1] == "revert" || a[1] == "forget" || a[1] == "persist");
}

inline bool ParseApply(const std::vector<std::string>& a, ApplyRequest* r, std::string* err) {
    *r = ApplyRequest{};
    if (!IsApplyCommand(a) || a.size() < 3) return *err = ApplyUsage(), false;
    if (a[1] == "apply") {
        for (size_t i = 2; i < a.size(); ++i) r->path += (i > 2 ? " " : "") + a[i];
        if (r->path.size() >= 2 && r->path.front() == '"' && r->path.back() == '"') r->path = r->path.substr(1, r->path.size() - 2);
        if (r->path.empty()) return *err = ApplyUsage(), false;
        return true;
    }
    if (a[1] == "persist") {
        if (a.size() != 3 || (a[2] != "list" && a[2] != "clear")) return *err = ApplyUsage(), false;
        r->cmd = a[2] == "list" ? Cmd::kPersistList : Cmd::kPersistClear;
        return true;
    }
    double x, z;
    if (a.size() != 4 || !live_terrain_math::ParseNum(a[2], &x) || !live_terrain_math::ParseNum(a[3], &z) || x != static_cast<int>(x) ||
        z != static_cast<int>(z))
        return *err = ApplyUsage(), false;
    r->cmd = a[1] == "revert" ? Cmd::kRevert : Cmd::kForget;
    r->revert = r->cmd == Cmd::kRevert;
    r->px = static_cast<int>(x), r->pz = static_cast<int>(z);
    return true;
}

}  // namespace jc3mod::live_terrain_apply_math
