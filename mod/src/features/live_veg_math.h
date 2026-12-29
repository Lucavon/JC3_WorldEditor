#pragma once

// Pure pieces of RL-10 live vegetation (features/live_veg.cpp, build/reports/rl10-trees.md): the baked instance record
// (SVegetationSystemInstance), tile / header / patch coordinates, patch rectangle overlap, the veg grammar, the order-keeping removal of
// instances (what the build does to a cleared layer, terrain_gen_vanilla.edit_patch), Y edits, the VEG1 payload reader, the set plan,
// the watcher's classification (kept_rule::Decide) and the changed records' box. No game, no Windows; tested by
// mod/tests/veg_test.cpp. CRC-32, the world -> patch floor, the entry grid and StreamPatchGetType's user index come from
// live_terrain_math.h (one implementation for both features).

#include <algorithm>
#include <array>
#include <cmath>
#include <iterator>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#include "features/kept_rule.h"                // the stream-in rule (one for roads, terrain, junctions and vegetation)
#include "features/live_terrain_apply_math.h"  // the JSON reader, Int, Crc (one reader for LTP1 and VEG1)
#include "features/live_terrain_math.h"

namespace jc3mod::live_veg_math {

namespace lm = jc3mod::live_terrain_math;
namespace am = jc3mod::live_terrain_apply_math;

// Stream type of the InstanceDataPatch blocks (VegetationSystemSetupStreamPatches 0x140394a20 registers it per billboard layer's
// (StreamPatchLod, PatchLod); StreamPatchGetType callers GenerateInstances / BillboardPatch ask for it).
constexpr uint32_t kInstanceDataType = 0xfd88832au;
constexpr size_t kInstanceSize = 0x18;  // SVegetationSystemInstance (final PDB)
constexpr size_t kLayerSize = 0x80;     // SInstanceDataLayer
constexpr uint32_t kMaxInstances = 1u << 20;
constexpr uint32_t kMaxLayers = 64;

// SVegetationSystemInstance (0x18, final PDB; VegetationSystemUnpackInstance 0x141e5c790): X u16 +0, Z u16 +2 (tile-local,
// · tile / 65536), Y u24 at +4 (· 1 / 4096, world height), +8 ZoneIndex:6 IsPlanted:1 IsDestroyed:1 (the unpack ignores
// IsDestroyed), +0xc packed rotation, +0x10..+0x12 colour, +0x14 NameHash.
struct Instance {
    uint16_t x = 0, z = 0;
    uint32_t y24 = 0;
    uint8_t flags = 0;
    uint32_t rot = 0;
    uint8_t rgb[3] = {0, 0, 0};
    uint32_t hash = 0;
};

inline uint32_t U32(const uint8_t* p) {
    uint32_t v;
    memcpy(&v, p, 4);
    return v;
}

inline Instance Decode(const uint8_t* p) {
    Instance in;
    memcpy(&in.x, p, 2);
    memcpy(&in.z, p + 2, 2);
    in.y24 = U32(p + 4) & 0xffffffu;
    in.flags = p[8];
    in.rot = U32(p + 0xc);
    memcpy(in.rgb, p + 0x10, 3);
    in.hash = U32(p + 0x14);
    return in;
}

inline double TileSize(int lod) { return static_cast<double>(1u << lod); }

// World position of an instance of tile (tx, tz) at `lod` (tile 2^lod m wide from the world origin (ox, oz)).
inline void WorldOf(const Instance& in, int tx, int tz, int lod, double ox, double oz, double* x, double* y, double* z) {
    const double s = TileSize(lod);
    *x = ox + (tx + in.x / 65536.0) * s;
    *z = oz + (tz + in.z / 65536.0) * s;
    *y = in.y24 / 4096.0;
}

// Coordinate of the patch of lod `to` that holds patch `p` of lod `from` (to >= from), or the first patch of lod `to` inside it
// (to < from). Arithmetic shift = floor for the LOD 12 render map's -1 column.
inline int Coarser(int p, int from, int to) { return to >= from ? p >> (to - from) : p * (1 << (from - to)); }

// Do patch (ax, az) of lod al and patch (bx, bz) of lod bl overlap? (Half-open squares in lod-0 units.)
inline bool Overlaps(int ax, int az, int al, int bx, int bz, int bl) {
    const int64_t as = int64_t(1) << al, bs = int64_t(1) << bl;
    const int64_t a0x = ax * as, a0z = az * as, b0x = bx * bs, b0z = bz * bs;
    return a0x < b0x + bs && b0x < a0x + as && a0z < b0z + bs && b0z < a0z + as;
}

// Does the patch (px, pz) of lod pl overlap the world box [x0, x1] x [z0, z1] (metres, from the origin (ox, oz))?
inline bool PatchMeetsBox(int px, int pz, int pl, double x0, double z0, double x1, double z1, double ox, double oz) {
    const double s = TileSize(pl), a0 = ox + px * s, b0 = oz + pz * s;
    return a0 <= x1 && x0 < a0 + s && b0 <= z1 && z0 < b0 + s;
}

// --- command grammar ------------------------------------------------------------------------------------------------------
struct Request {
    enum Kind { kList, kProbe, kTile, kSet, kRevert, kForget, kPersistList, kPersistClear } kind = kList;
    double wx = 0, wz = 0;        // kProbe: world metres
    int lod = 0, tx = 0, tz = 0;  // kTile / kRevert / kForget: tile lod and coordinates
    std::string path;             // kSet: the VEG1 payload file
};

inline const char* Usage() {
    return "usage: veg list | veg probe X Z (world metres) | veg tile LOD TX TZ (an instance tile, tile coordinates) | veg set PATH "
           "(VEG1 payload) | veg revert LOD TX TZ | veg forget LOD TX TZ | veg persist list | veg persist clear";
}

// True for the commands that write (gate `[live_veg] apply`): set, revert. forget / persist only change what the DLL keeps.
inline bool Writes(Request::Kind k) { return k == Request::kSet || k == Request::kRevert; }

inline bool ParseTile(const std::vector<std::string>& a, size_t at, Request* r, std::string* err) {
    double v[3];
    for (int i = 0; i < 3; ++i)
        if (!lm::ParseNum(a[at + i], &v[i]) || v[i] != static_cast<int>(v[i]))
            return *err = "veg " + a[1] + ": LOD TX TZ are integers", false;
    if (v[0] < 0 || v[0] > 15) return *err = "veg " + a[1] + ": LOD must be 0..15", false;
    r->lod = static_cast<int>(v[0]), r->tx = static_cast<int>(v[1]), r->tz = static_cast<int>(v[2]);
    return true;
}

inline bool Parse(const std::vector<std::string>& a, Request* r, std::string* err) {
    *r = Request{};
    if (a.size() < 2 || a[0] != "veg") return *err = Usage(), false;
    const std::string& c = a[1];
    if (a.size() == 2 && c == "list") return r->kind = Request::kList, true;
    if (a.size() == 3 && c == "persist" && a[2] == "list") return r->kind = Request::kPersistList, true;
    if (a.size() == 3 && c == "persist" && a[2] == "clear") return r->kind = Request::kPersistClear, true;
    if (a.size() >= 3 && c == "set") {  // a path with spaces arrives split: join it again
        r->kind = Request::kSet;
        for (size_t i = 2; i < a.size(); ++i) r->path += (i > 2 ? " " : "") + a[i];
        return true;
    }
    if (a.size() == 4 && c == "probe") {
        double v[2];
        if (!lm::ParseNum(a[2], &v[0]) || !lm::ParseNum(a[3], &v[1])) return *err = Usage(), false;
        r->kind = Request::kProbe, r->wx = v[0], r->wz = v[1];
        return true;
    }
    if (a.size() == 5 && (c == "tile" || c == "revert" || c == "forget")) {
        r->kind = c == "tile" ? Request::kTile : c == "revert" ? Request::kRevert : Request::kForget;
        return ParseTile(a, 2, r, err);
    }
    return *err = Usage(), false;
}

// --- removal (the build's own operation on a cleared layer: terrain_gen_vanilla.edit_patch keeps the order of the survivors) ---
// `removed` = indices into the n records of the layer as the file holds it. Sorted, unique and < n, else false + *err.
inline bool ValidRemoval(uint32_t n, const std::vector<uint32_t>& removed, std::string* err) {
    for (size_t i = 0; i < removed.size(); ++i) {
        if (removed[i] >= n) return *err = "index " + std::to_string(removed[i]) + " >= count " + std::to_string(n), false;
        if (i && removed[i] <= removed[i - 1]) return *err = "indices must be sorted and unique", false;
    }
    return true;
}

// The records left after removing `removed` from `orig` (n records of kInstanceSize bytes), order kept. Same size as the
// survivors (n - removed.size()) * kInstanceSize.
inline std::vector<uint8_t> Compact(const uint8_t* orig, uint32_t n, const std::vector<uint32_t>& removed) {
    std::vector<uint8_t> out;
    out.reserve((n - removed.size()) * kInstanceSize);
    size_t k = 0;
    for (uint32_t i = 0; i < n; ++i) {
        if (k < removed.size() && removed[k] == i) {
            ++k;
            continue;
        }
        out.insert(out.end(), orig + i * kInstanceSize, orig + (i + 1) * kInstanceSize);
    }
    return out;
}


// --- edits: VEG1 payloads (build/reports/rl10-trees.md §2.1, §5) -------------------------------------------------------------
// One block = one layer of one InstanceDataPatch: the removal set and Y values relative to the file's list (a set, not a delta: the
// same payload twice is a no-op; an empty set gives the file's list back).
struct YEdit {
    uint32_t index = 0, y24 = 0;
};

// A record the file does not have (a plant that grows where the edit made room for it, or one whose object or turn changed): its place in the
// layer's list after the edit (as the build's own list has it, so the result is that list byte for byte), the 24 bytes.
struct Added {
    uint32_t at = 0;
    std::array<uint8_t, kInstanceSize> rec{};
    bool operator==(const Added& o) const { return at == o.at && rec == o.rec; }
};

struct BlockEdit {
    int stream_lod = 0, tl = 0, tx = 0, tz = 0;
    uint32_t layer = 0, count = 0, base = 0;  // count / base = the file's records (zlib.crc32 of count x 24 bytes)
    std::vector<uint32_t> remove;
    std::vector<YEdit> y;
    std::vector<Added> add;
    bool has_bounds = false;                  // (always with `add`)
    std::array<float, 6> bounds{};            // the layer's bounds after the edit (min, max; tile-local x / z, world y); else the file's
    bool Empty() const { return remove.empty() && y.empty() && add.empty(); }  // the file's own list
};

struct VegPayload {
    long long stroke = 0;
    std::vector<BlockEdit> blocks;
};

constexpr size_t kMaxBlocks = 1024;

inline bool SameBlock(const BlockEdit& a, const BlockEdit& b) {
    return a.stream_lod == b.stream_lod && a.tl == b.tl && a.tx == b.tx && a.tz == b.tz && a.layer == b.layer;
}

// Y edits: sorted by index, unique, index < n, y < 2^24.
inline bool ValidY(uint32_t n, const std::vector<YEdit>& y, std::string* err) {
    for (size_t i = 0; i < y.size(); ++i) {
        if (y[i].index >= n) return *err = "y index " + std::to_string(y[i].index) + " >= count " + std::to_string(n), false;
        if (i && y[i].index <= y[i - 1].index) return *err = "y indices must be sorted and unique", false;
        if (y[i].y24 >= (1u << 24)) return *err = "y value past 24 bits", false;
    }
    return true;
}

// Added records: sorted by place, unique, each inside the list the edit makes (`left` = the file's records that stay).
inline bool ValidAdd(uint32_t left, const std::vector<Added>& add, std::string* err) {
    if (left + add.size() > kMaxInstances) return *err = "too many records", false;
    for (size_t i = 0; i < add.size(); ++i) {
        if (add[i].at >= left + add.size()) return *err = "add place " + std::to_string(add[i].at) + " is past the list", false;
        if (i && add[i].at <= add[i - 1].at) return *err = "add places must be sorted and unique", false;
    }
    return true;
}

// The records `kept` with the added ones at their places.
inline std::vector<uint8_t> WithAdded(std::vector<uint8_t> kept, const std::vector<Added>& add) {
    if (add.empty()) return kept;
    std::vector<uint8_t> out;
    out.reserve(kept.size() + add.size() * kInstanceSize);
    size_t from = 0;
    for (const Added& a : add) {
        const size_t upto = std::min(kept.size(), from + (a.at * kInstanceSize - out.size()));
        out.insert(out.end(), kept.begin() + from, kept.begin() + upto);
        out.insert(out.end(), a.rec.begin(), a.rec.end());
        from = upto;
    }
    out.insert(out.end(), kept.begin() + from, kept.end());
    return out;
}

// The layer's records after the edit: Y set on the given file indices (the byte above Y kept), then the removed ones taken out, then the added
// ones put in.
inline std::vector<uint8_t> Result(const uint8_t* orig, uint32_t n, const std::vector<uint32_t>& remove, const std::vector<YEdit>& y,
                                   const std::vector<Added>& add = {}) {
    if (y.empty()) return WithAdded(Compact(orig, n, remove), add);
    std::vector<uint8_t> tmp(orig, orig + static_cast<size_t>(n) * kInstanceSize);
    for (const YEdit& e : y) {
        uint8_t* r = tmp.data() + static_cast<size_t>(e.index) * kInstanceSize;
        const uint32_t v = (U32(r + 4) & 0xff000000u) | e.y24;
        memcpy(r + 4, &v, 4);
    }
    return WithAdded(Compact(tmp.data(), n, remove), add);
}

// The added records only one of two edits has, wherever they stand in its list.
inline std::vector<Added> ChangedAdded(const std::vector<Added>& a, const std::vector<Added>& b) {
    auto rec = [](const Added& p, const Added& q) { return p.rec < q.rec; };
    std::vector<Added> x = a, y = b, out;
    std::sort(x.begin(), x.end(), rec), std::sort(y.begin(), y.end(), rec);
    std::set_symmetric_difference(x.begin(), x.end(), y.begin(), y.end(), std::back_inserter(out), rec);
    return out;
}

// The file indices whose record differs between edit A and edit B (removed in one only; Y different, unless removed in both): the
// instances the rebuild must cover. Sorted, unique.
inline std::vector<uint32_t> Changed(const std::vector<uint32_t>& rem_a, const std::vector<YEdit>& y_a, const std::vector<uint32_t>& rem_b,
                                     const std::vector<YEdit>& y_b) {
    std::vector<uint32_t> out;
    std::set_symmetric_difference(rem_a.begin(), rem_a.end(), rem_b.begin(), rem_b.end(), std::back_inserter(out));
    auto removed_both = [&](uint32_t i) {
        return std::binary_search(rem_a.begin(), rem_a.end(), i) && std::binary_search(rem_b.begin(), rem_b.end(), i);
    };
    size_t i = 0, k = 0;
    while (i < y_a.size() || k < y_b.size()) {
        uint32_t idx;
        bool diff = true;
        if (k >= y_b.size() || (i < y_a.size() && y_a[i].index < y_b[k].index)) {
            idx = y_a[i++].index;
        } else if (i >= y_a.size() || y_b[k].index < y_a[i].index) {
            idx = y_b[k++].index;
        } else {
            idx = y_a[i].index, diff = y_a[i].y24 != y_b[k].y24;
            ++i, ++k;
        }
        if (diff && !removed_both(idx)) out.push_back(idx);
    }
    std::sort(out.begin(), out.end());
    out.erase(std::unique(out.begin(), out.end()), out.end());
    return out;
}

inline bool ParseIndexList(const am::Json* j, std::vector<uint32_t>* out) {
    out->clear();
    if (!j) return true;
    if (j->kind != am::Json::kArr || j->arr.size() > kMaxInstances) return false;
    for (const am::Json& v : j->arr) {
        long long i;
        if (!am::Int(&v, 0, kMaxInstances - 1, &i)) return false;
        out->push_back(static_cast<uint32_t>(i));
    }
    return true;
}

// VEG1 (JSON): {"format": "VEG1", "stroke": N, "blocks": [{"stream_lod", "tile": [tx, tz, tl], "layer": hex, "count", "base": hex | number,
// "remove": [i, ...], "y": [[i, y24], ...], "add": [[place, 6 x u32 (the 24 bytes)], ...], "bounds": [6] (needed by "add")}]}. Every field checked; a
// block named twice is an error.
inline bool ParseVeg(const std::vector<uint8_t>& file, VegPayload* p, std::string* err) {
    *p = VegPayload{};
    am::Json root;
    am::JsonReader rd(reinterpret_cast<const char*>(file.data()), file.size());
    if (!rd.Parse(&root, err)) return false;
    const am::Json* f = root.Get("format");
    if (!f || f->kind != am::Json::kStr || f->str != "VEG1") return *err = "not a VEG1 payload (\"format\")", false;
    long long st = 0;
    if (const am::Json* s = root.Get("stroke"); s && !am::Int(s, 0, 1LL << 52, &st)) return *err = "bad \"stroke\"", false;
    p->stroke = st;
    const am::Json* bl = root.Get("blocks");
    if (!bl || bl->kind != am::Json::kArr || bl->arr.size() > kMaxBlocks) return *err = "\"blocks\" must be an array (<= 1024)", false;
    for (size_t n = 0; n < bl->arr.size(); ++n) {
        const am::Json& b = bl->arr[n];
        const std::string at = "block " + std::to_string(n) + ": ";
        BlockEdit e;
        long long v[3];
        const am::Json* t = b.Get("tile");
        if (!am::Int(b.Get("stream_lod"), 0, 15, &v[0])) return *err = at + "bad stream_lod", false;
        e.stream_lod = static_cast<int>(v[0]);
        if (!t || t->kind != am::Json::kArr || t->arr.size() != 3 || !am::Int(&t->arr[0], -(1 << 20), 1 << 20, &v[0]) ||
            !am::Int(&t->arr[1], -(1 << 20), 1 << 20, &v[1]) || !am::Int(&t->arr[2], 0, e.stream_lod, &v[2]))
            return *err = at + "tile must be [tx, tz, tile lod <= stream_lod]", false;
        e.tx = static_cast<int>(v[0]), e.tz = static_cast<int>(v[1]), e.tl = static_cast<int>(v[2]);
        const am::Json* layer = b.Get("layer");
        const am::Json* base = b.Get("base");
        if (!layer || !am::Crc(*layer, &e.layer)) return *err = at + "bad layer (hex name hash)", false;
        if (!base || !am::Crc(*base, &e.base)) return *err = at + "bad base (CRC-32)", false;
        if (!am::Int(b.Get("count"), 0, kMaxInstances, &v[0])) return *err = at + "bad count", false;
        e.count = static_cast<uint32_t>(v[0]);
        if (!ParseIndexList(b.Get("remove"), &e.remove)) return *err = at + "remove must be an array of indices", false;
        if (!ValidRemoval(e.count, e.remove, err)) return *err = at + *err, false;
        if (const am::Json* y = b.Get("y")) {
            if (y->kind != am::Json::kArr || y->arr.size() > kMaxInstances) return *err = at + "y must be an array", false;
            for (const am::Json& pr : y->arr) {
                long long i, h;
                if (pr.kind != am::Json::kArr || pr.arr.size() != 2 || !am::Int(&pr.arr[0], 0, kMaxInstances - 1, &i) ||
                    !am::Int(&pr.arr[1], 0, (1 << 24) - 1, &h))
                    return *err = at + "y entries are [index, y24]", false;
                e.y.push_back(YEdit{static_cast<uint32_t>(i), static_cast<uint32_t>(h)});
            }
            if (!ValidY(e.count, e.y, err)) return *err = at + *err, false;
        }
        if (const am::Json* add = b.Get("add"); add && !(add->kind == am::Json::kArr && add->arr.empty())) {
            if (add->kind != am::Json::kArr || add->arr.size() > kMaxInstances) return *err = at + "add must be an array", false;
            for (const am::Json& r : add->arr) {
                long long w[7];
                bool ok = r.kind == am::Json::kArr && r.arr.size() == 7;
                for (size_t i = 0; ok && i < 7; ++i) ok = am::Int(&r.arr[i], 0, i ? 0xffffffffLL : kMaxInstances - 1, &w[i]);
                if (!ok) return *err = at + "add entries are [place, 6 x u32]", false;
                Added q;
                q.at = static_cast<uint32_t>(w[0]);
                for (size_t i = 0; i < 6; ++i) {
                    const uint32_t v32 = static_cast<uint32_t>(w[i + 1]);
                    memcpy(q.rec.data() + 4 * i, &v32, 4);
                }
                e.add.push_back(q);
            }
            if (!ValidAdd(e.count - static_cast<uint32_t>(e.remove.size()), e.add, err)) return *err = at + *err, false;
            if (!b.Get("bounds")) return *err = at + "add needs bounds", false;
        }
        if (const am::Json* bo = b.Get("bounds")) {
            bool ok = bo->kind == am::Json::kArr && bo->arr.size() == 6;
            for (size_t i = 0; ok && i < 6; ++i)
                if ((ok = bo->arr[i].kind == am::Json::kNum && std::isfinite(bo->arr[i].num))) e.bounds[i] = static_cast<float>(bo->arr[i].num);
            if (!ok) return *err = at + "bounds are 6 numbers", false;
            e.has_bounds = true;
        }
        for (const BlockEdit& o : p->blocks)
            if (SameBlock(o, e)) return *err = at + "the same block twice", false;
        p->blocks.push_back(std::move(e));
    }
    return true;
}

// --- apply plan and persistence ---------------------------------------------------------------------------------------------
// `veg set` on one block: the live layer (count, CRC), the payload's file (count, base) and what the DLL kept for this block.
enum class SetPlan { kFirst, kFromKept, kStale };

// A kept block: the file it was made on (count, CRC) and our result on it. has_result = false: a pending set (its tile was not loaded
// when `veg set` came, review2 #3): nothing was written yet, so there is no result to recognise.
struct KeptState {
    bool has = false;
    uint32_t base_count = 0, base_crc = 0, res_count = 0, res_crc = 0;
    bool has_result = true;
};

// kFromKept: the game holds our last result made from the same file (the kept copy of the file's records is the source); kFirst: the
// game holds the file's records (copied now; also after a re-stream the watcher has not seen yet); kStale: neither (another file, or a
// payload made on another file): refused, nothing written.
inline SetPlan PlanSet(uint32_t live_count, uint32_t live_crc, uint32_t count, uint32_t base, const KeptState& k) {
    if (k.has && k.has_result && k.base_count == count && k.base_crc == base && live_count == k.res_count && live_crc == k.res_crc)
        return SetPlan::kFromKept;
    if (live_count == count && live_crc == base) return SetPlan::kFirst;
    return SetPlan::kStale;
}

// The watcher's reading of a kept block: the one stream-in rule of live roads, terrain and junctions (kept_rule::Decide, review2 #1).
// is_kept = the block holds our result (a pending set has none), is_file = it holds the file the set was made on, fresh = a new instance
// of the block (its buffer changed, the watcher saw it unloaded since, or the set is pending: it never saw this load). So a block that
// streams in holding our result was read from a file that has it (a settle installed it): the entry goes (kSynced), and the old base can
// never bring the edit back after the files return to it. Same instance: our result = nothing; the file = re-apply; else drop.
inline kept_rule::Keep Classify(uint32_t live_count, uint32_t live_crc, const KeptState& k, bool fresh) {
    const bool is_kept = k.has_result && live_count == k.res_count && live_crc == k.res_crc;
    const bool is_file = live_count == k.base_count && live_crc == k.base_crc;
    return kept_rule::Decide(is_kept, true, is_file, fresh);
}

// World box [x0, z0, x1, z1] of the records `idx` (file indices) of tile (tx, tz) at lod tl; false when idx is empty.
inline bool BoxOf(const uint8_t* orig, const std::vector<uint32_t>& idx, int tx, int tz, int tl, double ox, double oz, double box[4],
                  const std::vector<Added>& added = {}) {
    if (idx.empty() && added.empty()) return false;
    box[0] = box[1] = 1e300, box[2] = box[3] = -1e300;
    auto grow = [&](const uint8_t* rec) {
        double x, y, z;
        WorldOf(Decode(rec), tx, tz, tl, ox, oz, &x, &y, &z);
        box[0] = std::min(box[0], x), box[1] = std::min(box[1], z), box[2] = std::max(box[2], x), box[3] = std::max(box[3], z);
    };
    for (uint32_t i : idx) grow(orig + static_cast<size_t>(i) * kInstanceSize);
    for (const Added& a : added) grow(a.rec.data());
    return true;
}

}  // namespace jc3mod::live_veg_math
