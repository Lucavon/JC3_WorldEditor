#pragma once
// The pure part of `s3d bake` (sculpt3d_live): the LTB1 container tools/re/lt_bake.py writes: finished terrain patches (the build's own
// bytes, made from the live edit) as the arrays the game holds after loading the file. Tested by mod/tests/s3d_live_test.cpp.
//
// "LTB1" | u32 json_len | JSON {"stroke", "patches": [{"lod", "x", "z", "sha1" (of the .streampatch), "index_size", "nquads", "nbuckets",
// "bbox" [6], "atlas" [w, h], "map" [w, h], "material" [w, h] (0 x 0: coloured only, LOD 10+), "indirection" [w, h], "grass" [[x0, z0, x1, z1]
// world rects whose ground plants change], "arrays": [{"name", "offset", "size"}]}]} | array bytes (offsets from the first byte after the JSON).
#include <array>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#include "features/live_terrain_apply_math.h"

namespace jc3mod::sculpt3d_bake_math {

namespace am = jc3mod::live_terrain_apply_math;

struct Span {
    const uint8_t* p = nullptr;
    size_t size = 0;
};

struct BakedPatch {
    int lod = 9, x = 0, z = 0;
    std::string sha1;
    uint32_t index_size = 2, nquads = 0, nbuckets = 0;
    uint32_t aw = 0, ah = 0, mw = 0, mh = 0, dw = 0, dh = 0, iw = 0, ih = 0;  // atlas, colour map, material map, indirection
    float bbox[6] = {};
    std::vector<std::array<double, 4>> grass;
    Span vertices, positions, indices, quad_infos, triangle_indices, group_tri_indices, primitives, cull_buckets, quad_buffer, collision, triangle_map,
        displacement, baked_displacement, normal, material, color, ssdf, indirection;
};

// `s3d bake [seq=N] FILE [veg=FILE]`: the words from a[first] on. A path may hold spaces (the editor's own folder does), so FILE runs to
// " veg=" and the plants' path to the end of the line.
struct BakeCommand {
    uint64_t seq = ~0ull;    // patches edited after this edit number are left out; none given = all are taken
    std::string path, veg;   // veg "" = no plants
};

inline bool ParseBakeCommand(const std::vector<std::string>& a, size_t first, BakeCommand* out) {
    *out = {};
    size_t i = first;
    if (i < a.size() && a[i].rfind("seq=", 0) == 0) {
        const std::string n = a[i++].substr(4);
        if (n.empty() || n.size() > 19 || n.find_first_not_of("0123456789") != std::string::npos) return false;
        out->seq = std::stoull(n);
    }
    std::string* to = &out->path;
    for (bool start = true; i < a.size(); ++i, start = false) {
        std::string w = a[i];
        if (to == &out->path && !start && w.rfind("veg=", 0) == 0) {
            to = &out->veg;
            w = w.substr(4);
            if (w.empty()) return false;
            *to = w;
            continue;
        }
        *to += (to->empty() ? "" : " ") + w;
    }
    return !out->path.empty();
}

// Everything is checked against everything else here, so the swap (sculpt3d_live's Build) can copy without a test of its own. The spans point
// into `file`.
inline bool ParseBake(const std::vector<uint8_t>& file, std::vector<BakedPatch>* out, std::string* err) {
    out->clear();
    am::Json j;
    const uint8_t* data = nullptr;
    uint64_t blob = 0;
    if (!am::OpenBlobFile(file, "LTB1", &j, &data, &blob, err)) return false;
    const am::Json* ps = j.Get("patches");
    if (!ps || ps->kind != am::Json::kArr || ps->arr.empty() || ps->arr.size() > 256) return *err = "LTB1: 1..256 patches", false;
    for (const am::Json& e : ps->arr) {
        BakedPatch b;
        long long v = 0, w = 0;
        if (!am::Int(e.Get("lod"), 9, 12, &v)) return *err = "LTB1: lod missing or not 9..12", false;
        b.lod = static_cast<int>(v);
        if (!am::Int(e.Get("x"), 0, 4096, &v) || !am::Int(e.Get("z"), 0, 4096, &w)) return *err = "LTB1: x / z missing or out of range", false;
        b.x = static_cast<int>(v), b.z = static_cast<int>(w);
        const std::string at = "LTB1: patch " + std::to_string(b.lod) + "_" + std::to_string(b.x) + "_" + std::to_string(b.z) + ": ";
        const am::Json* sha = e.Get("sha1");
        if (!sha || sha->kind != am::Json::kStr || sha->str.size() != 40) return *err = at + "sha1 missing", false;
        b.sha1 = sha->str;
        if (!am::Int(e.Get("index_size"), 2, 4, &v) || v == 3) return *err = at + "index_size is not 2 or 4", false;
        b.index_size = static_cast<uint32_t>(v);
        if (!am::Int(e.Get("nquads"), 1, 8192, &v) || !am::Int(e.Get("nbuckets"), 1, 1 << 20, &w)) return *err = at + "nquads / nbuckets", false;
        b.nquads = static_cast<uint32_t>(v), b.nbuckets = static_cast<uint32_t>(w);
        auto dims = [&](const char* key, uint32_t* pw, uint32_t* ph, long long lo) {
            const am::Json* d = e.Get(key);
            if (!d || d->kind != am::Json::kArr || d->arr.size() != 2 || !am::Int(&d->arr[0], lo, 16384, &v) || !am::Int(&d->arr[1], lo, 16384, &w)) return false;
            *pw = static_cast<uint32_t>(v), *ph = static_cast<uint32_t>(w);
            return true;
        };
        if (!dims("atlas", &b.aw, &b.ah, 1) || !dims("map", &b.mw, &b.mh, 1) || !dims("material", &b.dw, &b.dh, 0) || !dims("indirection", &b.iw, &b.ih, 1))
            return *err = at + "texture sizes missing", false;
        auto numbers = [](const am::Json* a, size_t n, double* o) {
            if (!a || a->kind != am::Json::kArr || a->arr.size() != n) return false;
            for (size_t i = 0; i < n; ++i) {
                if (a->arr[i].kind != am::Json::kNum || !std::isfinite(a->arr[i].num) || std::fabs(a->arr[i].num) > 1e6) return false;
                o[i] = a->arr[i].num;
            }
            return true;
        };
        double bb[6];
        if (!numbers(e.Get("bbox"), 6, bb)) return *err = at + "bbox is not 6 finite numbers", false;
        for (int i = 0; i < 6; ++i) b.bbox[i] = static_cast<float>(bb[i]);
        if (const am::Json* g = e.Get("grass"))
            for (const am::Json& r : g->arr) {
                std::array<double, 4> q{};
                if (!numbers(&r, 4, q.data()) || q[0] > q[2] || q[1] > q[3]) return *err = at + "a grass rect is not x0 z0 x1 z1", false;
                b.grass.push_back(q);
            }
        const am::Json* arrs = e.Get("arrays");
        if (!arrs || arrs->kind != am::Json::kArr) return *err = at + "arrays missing", false;
        const std::pair<const char*, Span BakedPatch::*> names[] = {
            {"vertices", &BakedPatch::vertices}, {"positions", &BakedPatch::positions}, {"indices", &BakedPatch::indices},
            {"quad_infos", &BakedPatch::quad_infos}, {"triangle_indices", &BakedPatch::triangle_indices},
            {"group_tri_indices", &BakedPatch::group_tri_indices}, {"primitives", &BakedPatch::primitives},
            {"cull_buckets", &BakedPatch::cull_buckets}, {"quad_buffer", &BakedPatch::quad_buffer}, {"collision", &BakedPatch::collision},
            {"triangle_map", &BakedPatch::triangle_map}, {"displacement", &BakedPatch::displacement},
            {"baked_displacement", &BakedPatch::baked_displacement}, {"normal", &BakedPatch::normal}, {"material", &BakedPatch::material},
            {"color", &BakedPatch::color}, {"ssdf", &BakedPatch::ssdf}, {"indirection", &BakedPatch::indirection}};
        size_t found = 0;
        for (const am::Json& a : arrs->arr) {
            const am::Json* n = a.Get("name");
            if (!n || n->kind != am::Json::kStr) return *err = at + "an array has no name", false;
            if (!am::Int(a.Get("offset"), 0, 1ll << 40, &v) || !am::Int(a.Get("size"), 0, 1ll << 40, &w) || static_cast<uint64_t>(v) + static_cast<uint64_t>(w) > blob)
                return *err = at + "array " + n->str + " is not inside the file", false;
            for (const auto& [name, member] : names)
                if (n->str == name && !(b.*member).p) (b.*member).p = data + v, (b.*member).size = static_cast<size_t>(w), ++found;
        }
        if (found != std::size(names)) return *err = at + std::to_string(found) + " of its " + std::to_string(std::size(names)) + " arrays", false;
        const size_t atlas = static_cast<size_t>(b.aw) * b.ah, map = static_cast<size_t>(b.mw) * b.mh, duplex = static_cast<size_t>(b.dw) * b.dh;
        const size_t ntris = b.group_tri_indices.size;
        const char* bad = nullptr;
        if (b.vertices.size % 8 || !b.vertices.size) bad = "vertices";
        else if (b.positions.size % 12 || !b.positions.size) bad = "positions";
        else if (b.indices.size != 3ull * ntris * b.index_size || !ntris) bad = "indices";
        else if (b.quad_infos.size != 24ull * b.nquads) bad = "quad_infos";
        else if (b.triangle_indices.size != 4 * ntris) bad = "triangle_indices";
        else if (b.primitives.size != 16 * ntris) bad = "primitives";
        else if (b.cull_buckets.size != 18ull * b.nbuckets) bad = "cull_buckets";
        else if (b.quad_buffer.size != 2ull * b.nquads) bad = "quad_buffer";
        else if (b.triangle_map.size != atlas) bad = "triangle_map";
        else if (b.displacement.size != 2 * atlas) bad = "displacement";
        else if (b.normal.size != 4 * atlas) bad = "normal";
        else if (b.baked_displacement.size != 2 * map) bad = "baked_displacement";
        else if (b.color.size != 4 * map) bad = "color";
        else if (b.material.size != 4 * duplex || (duplex && duplex != map)) bad = "material";
        else if (b.ssdf.size % 256 || !b.ssdf.size) bad = "ssdf";
        else if (b.indirection.size != 4ull * b.iw * b.ih) bad = "indirection";
        else if (b.lod == 9 && (!duplex || !b.collision.size)) bad = "material / collision (LOD 9 needs both)";
        if (bad) return *err = at + bad + ": its size does not fit the others", false;
        out->push_back(std::move(b));
    }
    return true;
}

}  // namespace jc3mod::sculpt3d_bake_math
