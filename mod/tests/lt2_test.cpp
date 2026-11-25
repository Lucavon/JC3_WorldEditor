// Offline test of the pure pieces of LT-2 `lt apply` / `lt revert` (features/live_terrain_apply_math.h,
// docs/research/LT_live_terrain.md §6.1a, §7):
//   - the JSON reader and the LTP1 reader (fields, base CRCs as numbers or hex, refusals: magic, lengths, ranges, bbox)
//   - the apply plan: apply / unchanged / already applied / stale base / size / missing base / fixed arrays / unknown names
//   - Construct's QuadInfo -> SQuadMetaData transform, the changed-row range, the cull-bucket copy that keeps the live handle
//   - the lt apply / lt revert grammar (paths with spaces)
// Optional argument: an LTP1 file made by tools/re/lt_payload_stub.py (skipped when missing): parsed, sizes per array, and planned
// against a "game" that holds exactly the payload's base.
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <vector>

#include "features/live_terrain_apply_math.h"
#include "features/live_terrain_math.h"

namespace am = jc3mod::live_terrain_apply_math;
namespace lm = jc3mod::live_terrain_math;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

std::vector<std::string> W(std::initializer_list<const char*> l) { return std::vector<std::string>(l.begin(), l.end()); }

std::vector<uint8_t> Ltp1(const std::string& json, const std::vector<uint8_t>& blob) {
    std::vector<uint8_t> f = {'L', 'T', 'P', '1'};
    const uint32_t n = static_cast<uint32_t>(json.size());
    f.insert(f.end(), reinterpret_cast<const uint8_t*>(&n), reinterpret_cast<const uint8_t*>(&n) + 4);
    f.insert(f.end(), json.begin(), json.end());
    f.insert(f.end(), blob.begin(), blob.end());
    return f;
}

void TestJson() {
    am::Json j;
    std::string err;
    const std::string s = R"( {"a": [1, -2.5e2, true, false, null], "b": {"c": "x\"y\\z\u0041\n"}, "d": []} )";
    am::JsonReader r(s.data(), s.size());
    Check(r.Parse(&j, &err) && j.kind == am::Json::kObj, "JSON object parses");
    const am::Json* a = j.Get("a");
    Check(a && a->arr.size() == 5 && a->arr[0].num == 1 && a->arr[1].num == -250 && a->arr[2].b && !a->arr[3].b && a->arr[4].kind == am::Json::kNull,
          "JSON array: numbers, bools, null");
    const am::Json* c = j.Get("b") ? j.Get("b")->Get("c") : nullptr;
    Check(c && c->str == "x\"y\\zA\n", "JSON string escapes (\\\" \\\\ \\u0041 \\n)");
    Check(j.Get("d") && j.Get("d")->kind == am::Json::kArr && j.Get("d")->arr.empty() && !j.Get("zz"), "empty array, missing key");
    for (const char* bad : {"{", "{\"a\":}", "[1,]", "{\"a\" 1}", "\"abc", "{} x", "01x", "{\"a\":tru}"}) {
        am::Json k;
        am::JsonReader rb(bad, strlen(bad));
        Check(!rb.Parse(&k, &err), (std::string("JSON refuses ") + bad).c_str());
    }
}

const char* kHdr =
    R"({"lod": 9, "x": 54, "z": 61, "stroke": 7, "base": {"positions": 305419896, "displacement": "0xdeadbeef", "quad_infos": "0a0b0c0d", "x_only": 1},)"
    R"( "arrays": [{"name": "positions", "offset": 0, "size": 24}, {"name": "displacement", "offset": 24, "size": 8},)"
    R"( {"name": "collision", "offset": 32, "size": 4}], "bbox": [1, 2, 3, 4, 5, 6], "stats": {"texels": 12}})";

std::vector<uint8_t> Blob(size_t n) {
    std::vector<uint8_t> b(n);
    for (size_t i = 0; i < n; ++i) b[i] = static_cast<uint8_t>(i * 7 + 1);
    return b;
}

void TestPayload() {
    am::Payload p;
    std::string err;
    const auto blob = Blob(36);
    Check(am::ParsePayload(Ltp1(kHdr, blob), &p, &err), ("LTP1 parses: " + err).c_str());
    Check(p.lod == 9 && p.x == 54 && p.z == 61 && p.stroke == 7, "lod, x, z, stroke");
    Check(p.arrays.size() == 3 && p.arrays[0].name == "positions" && p.arrays[1].name == "displacement" && p.arrays[2].name == "collision",
          "three arrays in order");
    Check(p.arrays[0].has_base && p.arrays[0].base == 305419896u && p.arrays[1].base == 0xdeadbeefu && !p.arrays[2].has_base,
          "base CRCs: number, 0x hex string; none for collision");
    Check(p.base.size() == 4, "every base entry kept (also names without an array)");
    Check(p.arrays[1].bytes && p.arrays[1].bytes[0] == blob[24] && p.arrays[1].crc == lm::Crc32(0, blob.data() + 24, 8),
          "array bytes point at offset after the JSON; CRC of the payload bytes");
    Check(p.has_bbox && p.bbox[0] == 1 && p.bbox[5] == 6, "bbox");
    {
        am::Payload q;
        std::string h = kHdr;
        Check(am::ParsePayload(Ltp1(h.replace(h.find("\"stats\""), 0, ""), Blob(36)), &q, &err), "stats are ignored");
    }
    auto refuses = [&](std::vector<uint8_t> f, const char* what) {
        am::Payload q;
        std::string e;
        Check(!am::ParsePayload(std::move(f), &q, &e) && !e.empty(), (std::string("refused: ") + what + " (" + e + ")").c_str());
    };
    auto with = [&](const std::string& from, const std::string& to) {
        std::string h = kHdr;
        h.replace(h.find(from), from.size(), to);
        return Ltp1(h, Blob(36));
    };
    auto bad_magic = Ltp1(kHdr, Blob(36));
    bad_magic[3] = '2';
    refuses(bad_magic, "magic");
    {
        auto f = Ltp1(kHdr, Blob(36));
        const uint32_t big = 1u << 30;
        memcpy(f.data() + 4, &big, 4);
        refuses(f, "json_len past the end");
    }
    refuses(Ltp1(kHdr, Blob(35)), "array past the end");
    refuses(with("\"lod\": 9", "\"lod\": 8"), "lod 8");
    refuses(with("\"x\": 54", "\"x\": 54.5"), "x not an integer");
    refuses(with("\"name\": \"displacement\"", "\"name\": \"positions\""), "same array twice");
    refuses(with("[1, 2, 3, 4, 5, 6]", "[1, 2, 3, 0, 5, 6]"), "bbox min > max");
    refuses(with("[1, 2, 3, 4, 5, 6]", "[1, 2, 3]"), "bbox not 6 numbers");
    refuses(with("\"0xdeadbeef\"", "\"zz\""), "base not a CRC");
    refuses(with("\"0xdeadbeef\"", "-1"), "base negative");
    refuses(with("\"arrays\"", "\"arrayz\""), "no arrays");
    refuses(Ltp1("[1]", {}), "header not an object");
}

void TestPlan() {
    // payload: positions (base 0x11), displacement (base 0x22), quad_infos (no base), normal, collision
    std::vector<uint8_t> blob = Blob(64);
    const std::string h =
        R"({"lod":9,"x":1,"z":2,"base":{"positions":17,"displacement":34,"normal":0},"arrays":[)"
        R"({"name":"positions","offset":0,"size":16},{"name":"displacement","offset":16,"size":16},{"name":"normal","offset":32,"size":16},)"
        R"({"name":"collision","offset":48,"size":16}]})";
    am::Payload p;
    std::string err;
    Check(am::ParsePayload(Ltp1(h, blob), &p, &err), "plan payload parses");
    const uint32_t c_pos = p.arrays[0].crc, c_disp = p.arrays[1].crc, c_norm = p.arrays[2].crc;
    std::map<std::string, am::Live> game;
    auto live = [&](const std::string& n) { auto it = game.find(n); return it == game.end() ? am::Live{} : it->second; };
    std::vector<am::PlanItem> plan;
    game["positions"] = {true, 16, 17};
    game["displacement"] = {true, 16, 34};
    game["normal"] = {true, 16, c_norm};
    Check(am::MakePlan(p, live, &plan, &err) && plan.size() == 4 && plan[0].act == am::Act::kApply && plan[1].act == am::Act::kApply &&
              plan[2].act == am::Act::kUnchanged && plan[3].act == am::Act::kIgnored,
          "base == live: apply; fixed array equal: unchanged; collision: ignored");
    game["positions"] = {true, 16, c_pos};
    Check(am::MakePlan(p, live, &plan, &err) && plan[0].act == am::Act::kUnchanged && plan[0].note == "already applied",
          "live == payload: unchanged (already applied)");
    game["positions"] = {true, 16, 99};
    Check(!am::MakePlan(p, live, &plan, &err) && err.find("stale base") != std::string::npos && err.find("positions") != std::string::npos,
          "live != base and != payload: refused (stale base)");
    game["positions"] = {true, 20, 17};
    Check(!am::MakePlan(p, live, &plan, &err) && err.find("size") != std::string::npos, "size differs: refused");
    game["positions"] = {};
    Check(!am::MakePlan(p, live, &plan, &err) && err.find("no CPU copy") != std::string::npos, "the game holds no copy: refused");
    game["positions"] = {true, 16, 17};
    game["normal"] = {true, 16, c_norm ^ 1};
    Check(!am::MakePlan(p, live, &plan, &err) && err.find("not live-editable") != std::string::npos, "fixed array differs: refused");
    game.erase("normal");
    Check(am::MakePlan(p, live, &plan, &err) && plan[2].act == am::Act::kIgnored, "fixed array the game freed: ignored");
    (void)c_disp;
    // a live array without a base CRC
    const std::string h2 = R"({"lod":9,"x":1,"z":2,"arrays":[{"name":"quad_infos","offset":0,"size":24}]})";
    am::Payload p2;
    Check(am::ParsePayload(Ltp1(h2, Blob(24)), &p2, &err), "payload without base parses");
    game["quad_infos"] = {true, 24, 5};
    Check(!am::MakePlan(p2, live, &plan, &err) && err.find("no base") != std::string::npos, "live array without base: refused");
    Check(am::IsLiveArray("cull_buckets") && am::IsLiveArray("primitives") && !am::IsLiveArray("vertices") && am::IsFixedArray("vertices") &&
              !am::IsFixedArray("collision"),
          "array classes");
}

void TestTransforms() {
    // QuadInfo: start 1000 (+ flipped bit), 6 triangles, group 77, MinS 16 MinT 32, MaxS 20 (size 4), bounds 0x9abcdef1, metric 1.5
    uint8_t q[24] = {};
    const uint32_t idx = 1000u | 1u << 23 | 6u << 24, group = 77, bounds = 0x9abcdef1u;
    const uint16_t mins = 16, mint = 32, maxs = 20, maxt = 36;
    const float metric = 1.5f;
    memcpy(q, &idx, 4), memcpy(q + 4, &group, 4), memcpy(q + 8, &mins, 2), memcpy(q + 10, &mint, 2), memcpy(q + 12, &maxs, 2);
    memcpy(q + 14, &maxt, 2), memcpy(q + 16, &bounds, 4), memcpy(q + 20, &metric, 4);
    uint8_t m[24];
    am::QuadMeta(q, m);
    uint32_t u[6];
    memcpy(u, m, 24);
    Check(u[0] == bounds && u[1] == 3000 && u[2] == 77 && (u[3] & 0xffff) == 16 && (u[3] >> 16) == 32 && u[4] == 1 && u[5] == 6,
          "SQuadMetaData: bounds, start*3 (flip bit dropped), group, MinS/MinT, log size 4 -> 1, triangles");
    const uint16_t sizes[] = {2, 4, 8, 16, 3};
    const uint32_t logs[] = {0, 1, 2, 3, 3};
    bool ok = true;
    for (int i = 0; i < 5; ++i) {
        const uint16_t mx = static_cast<uint16_t>(mins + sizes[i]);
        memcpy(q + 12, &mx, 2);
        am::QuadMeta(q, m);
        uint32_t lg;
        memcpy(&lg, m + 16, 4);
        ok &= lg == logs[i];
    }
    Check(ok, "log size: 2 -> 0, 4 -> 1, 8 -> 2, else 3");
    Check(am::QuadMetaSlot(54, 61) == 6 + 5 * 8 && am::QuadMetaSlot(8, 16) == 0 && am::QuadMetaSlot(-1, 7) == 7 + 7 * 8, "slot (x&7)+(z&7)*8");
    // changed rows
    std::vector<uint8_t> a(8 * 10, 0), b = a;
    size_t r0 = 0, r1 = 0;
    Check(!am::ChangedRows(a.data(), b.data(), 8, 10, &r0, &r1), "equal arrays: no rows");
    b[3 * 8 + 5] = 1, b[7 * 8] = 2;
    Check(am::ChangedRows(a.data(), b.data(), 8, 10, &r0, &r1) && r0 == 3 && r1 == 7, "rows 3..7 changed");
    b = a, b[9 * 8 + 7] = 9;
    Check(am::ChangedRows(a.data(), b.data(), 8, 10, &r0, &r1) && r0 == 9 && r1 == 9, "last row only");
    // cull buckets keep the live occludee handle
    std::vector<uint8_t> live(36, 0xaa), src(36, 0x11);
    live[16] = 0x34, live[17] = 0x12, live[34] = 0x78, live[35] = 0x56;
    const auto merged = am::MergedCullBuckets(live.data(), src.data(), 2);
    Check(merged.size() == 36 && merged[0] == 0x11 && merged[15] == 0x11 && merged[16] == 0x34 && merged[17] == 0x12 && merged[18] == 0x11 &&
              merged[34] == 0x78 && merged[35] == 0x56 && live[0] == 0xaa,
          "cull buckets: new boxes, live handles, live copy untouched");
}

void TestGrammar() {
    am::ApplyRequest r;
    std::string err;
    Check(am::ParseApply(W({"lt", "apply", "build/lt/p.ltp1"}), &r, &err) && !r.revert && r.path == "build/lt/p.ltp1", "lt apply PATH");
    Check(am::ParseApply(W({"lt", "apply", "E:\\Steam", "Library\\Just", "Cause", "3\\x.ltp1"}), &r, &err) &&
              r.path == "E:\\Steam Library\\Just Cause 3\\x.ltp1",
          "lt apply: a path with spaces (the rest of the line)");
    Check(am::ParseApply(W({"lt", "apply", "\"C:\\a", "b.ltp1\""}), &r, &err) && r.path == "C:\\a b.ltp1", "lt apply: quotes stripped");
    Check(am::ParseApply(W({"lt", "revert", "54", "61"}), &r, &err) && r.revert && r.px == 54 && r.pz == 61, "lt revert PX PZ");
    Check(!am::ParseApply(W({"lt", "apply"}), &r, &err), "lt apply without a path: refused");
    Check(!am::ParseApply(W({"lt", "revert", "54"}), &r, &err), "lt revert without PZ: refused");
    Check(!am::ParseApply(W({"lt", "revert", "54.5", "61"}), &r, &err), "lt revert: integers only");
    lm::ProbeRequest pr;
    Check(!lm::ParseProbe(W({"lt", "apply", "x"}), &pr, &err), "the probe grammar does not take apply (Handle routes it first)");
}

void TestPersist() {
    using C = am::Crcs;
    const C file = {{"positions", 1}, {"displacement", 2}, {"quad_infos", 3}};
    const C kept = {{"positions", 11}, {"displacement", 12}, {"quad_infos", 3}};  // quad infos unchanged by the edit
    Check(am::Classify(kept, file, kept, false) == am::Stream::kNone, "the same instance holds the kept edit: nothing to do");
    Check(am::Classify(file, file, kept, true) == am::Stream::kReapply, "stream-in: live == the base file -> re-apply");
    Check(am::Classify(file, file, kept, false) == am::Stream::kReapply, "the same instance back at its base file -> re-apply");
    Check(am::Classify({{"positions", 1}, {"displacement", 9}, {"quad_infos", 3}}, file, kept, true) == am::Stream::kDrop,
          "stream-in: live is neither (a new file was installed) -> dropped, the file wins");
    Check(am::Classify({{"positions", 11}, {"displacement", 2}, {"quad_infos", 3}}, file, kept, true) == am::Stream::kDrop,
          "stream-in: half kept, half file -> not ours -> dropped");
    Check(am::Classify({{"positions", 1}, {"displacement", 2}}, file, kept, true) == am::Stream::kDrop, "an array missing in the game -> dropped");
    Check(am::Classify(file, file, file, false) == am::Stream::kNone, "an edit equal to its file, same instance: nothing to do");
    {  // rl6 §11 (review #4's pattern): edit -> a settle installs it -> the reload holds it -> the entry goes; files back -> no re-apply
        Check(am::Classify(kept, file, kept, false) == am::Stream::kNone, "LT persist: the edited patch holds the edit -> kept");
        const am::Stream s = am::Classify(kept, file, kept, true);  // the settle installed the edit's file; the patch streams in again
        const bool kept_after = s == am::Stream::kNone || s == am::Stream::kReapply;
        Check(s == am::Stream::kSynced && !kept_after, "LT persist: a fresh patch holding the edit = the file has it -> the entry is dropped");
        // the files go back to the base later (an undo with live editing off, then Play): with no entry nothing re-applies the old
        // edit; a kept entry (the old rule kept it as synced) would have re-applied it on that stream-in:
        Check(am::Classify(file, file, kept, true) == am::Stream::kReapply, "LT persist: (what a kept entry would do there: re-apply the old edit)");
    }
    Check(am::EvictIndex({5, 2, 9}, 3, 3, 100, 200) == -1, "within the caps: no eviction");
    Check(am::EvictIndex({5, 2, 9}, 3, 2, 100, 200) == 1, "over the patch cap: the least recently applied");
    Check(am::EvictIndex({5, 7, 9}, 3, 8, 300, 200) == 0, "over the byte cap: the least recently applied");
    Check(am::EvictIndex({}, 0, 0, 0, 0) == -1, "empty store: nothing");
    am::ApplyRequest r;
    std::string err;
    Check(am::ParseApply(W({"lt", "forget", "54", "61"}), &r, &err) && r.cmd == am::Cmd::kForget && r.px == 54 && r.pz == 61 && !r.revert,
          "lt forget PX PZ");
    Check(am::ParseApply(W({"lt", "persist", "list"}), &r, &err) && r.cmd == am::Cmd::kPersistList, "lt persist list");
    Check(am::ParseApply(W({"lt", "persist", "clear"}), &r, &err) && r.cmd == am::Cmd::kPersistClear, "lt persist clear");
    Check(!am::ParseApply(W({"lt", "persist"}), &r, &err) && !am::ParseApply(W({"lt", "persist", "drop"}), &r, &err), "lt persist: list | clear only");
    Check(am::ParseApply(W({"lt", "revert", "1", "2"}), &r, &err) && r.cmd == am::Cmd::kRevert && r.revert, "revert sets cmd and revert");
    Check(am::IsApplyCommand(W({"lt", "persist", "list"})) && !am::IsApplyCommand(W({"lt", "probe", "1", "2"})), "routing: persist yes, probe no");
}

// F2 (rl8-settle.md §10): an `lt apply` on a patch being rebuilt is kept pending; when the patch is constructed it is judged like any kept
// edit on a fresh instance, from the payload's own CRCs (render arrays only).
void TestPending() {
    const char* const names[] = {"positions", "displacement", "quad_infos", "primitives", "cull_buckets", "material_duplex"};
    am::Payload p;
    auto arr = [](const char* n, uint32_t crc, bool has_base, uint32_t base) {
        am::PayloadArray a;
        a.name = n, a.crc = crc, a.has_base = has_base, a.base = base;
        return a;
    };
    p.arrays = {arr("positions", 11, true, 1), arr("displacement", 12, true, 2), arr("collision_tree", 99, true, 98)};
    am::Crcs file, kept;
    am::PendingCrcs(p, names, 6, &file, &kept);
    Check(file == am::Crcs({{"positions", 1}, {"displacement", 2}}) && kept == am::Crcs({{"positions", 11}, {"displacement", 12}}),
          "pending: the payload's base and own CRCs of the render arrays (the collision tree goes to its own store)");
    const am::Crcs other = {{"positions", 1}, {"displacement", 7}, {"quad_infos", 3}};
    Check(am::Classify({{"positions", 1}, {"displacement", 2}, {"quad_infos", 3}}, file, kept, true) == am::Stream::kReapply,
          "pending: the patch is constructed holding the payload's base file -> apply");
    Check(am::Classify({{"positions", 11}, {"displacement", 12}, {"quad_infos", 3}}, file, kept, true) == am::Stream::kSynced,
          "pending: it holds the payload already (the installed file has it) -> synced, dropped");
    Check(am::Classify(other, file, kept, true) == am::Stream::kDrop, "pending: another file streamed in -> the file wins, dropped");
    Check(am::Classify({{"positions", 1}}, file, kept, true) == am::Stream::kDrop, "pending: an array missing in the game -> dropped");
    am::Payload q = p;
    q.arrays[1].has_base = false;
    am::PendingCrcs(q, names, 6, &file, &kept);
    Check(am::Classify({{"positions", 1}, {"displacement", 2}}, file, kept, true) == am::Stream::kDrop,
          "pending: an array without a base CRC is never 'the file' (MakePlan refuses it too)");
}

void TestFile(const char* path) {
    FILE* fh = nullptr;
    if (fopen_s(&fh, path, "rb") || !fh) {
        printf("skip  stub payload %s (missing: python tools/re/lt_payload_stub.py makes it)\n", path);
        return;
    }
    std::vector<uint8_t> f;
    uint8_t buf[65536];
    for (size_t n; (n = fread(buf, 1, sizeof buf, fh)) > 0;) f.insert(f.end(), buf, buf + n);
    fclose(fh);
    am::Payload p;
    std::string err;
    Check(am::ParsePayload(f, &p, &err), ("stub payload parses: " + err).c_str());
    if (!err.empty()) return;
    std::map<std::string, const am::PayloadArray*> by;
    for (const auto& a : p.arrays) by[a.name] = &a;
    auto has = [&](const char* n) { return by.count(n) != 0; };
    Check(p.lod == 9 && has("positions") && has("displacement") && has("quad_infos") && has("primitives") && has("cull_buckets") && p.has_bbox,
          "stub: LOD 9 with positions, displacement, quad_infos, primitives, cull_buckets, bbox");
    if (!has("positions") || !has("displacement") || !has("quad_infos") || !has("primitives") || !has("cull_buckets")) return;
    Check(by["positions"]->size % 12 == 0 && by["quad_infos"]->size % 24 == 0 && by["primitives"]->size % 16 == 0 &&
              by["cull_buckets"]->size % 18 == 0 && by["displacement"]->size % (512u * 2u) == 0 && by["displacement"]->size >= 512u * 64u * 2u,
          "stub: element sizes (12 / 24 / 16 / 18) and a 512-wide u16 displacement");
    std::map<std::string, am::Live> game;
    for (const auto& a : p.arrays) game[a.name] = {true, static_cast<uint32_t>(a.size), a.has_base ? a.base : a.crc};
    auto live = [&](const std::string& n) { auto it = game.find(n); return it == game.end() ? am::Live{} : it->second; };
    std::vector<am::PlanItem> plan;
    Check(am::MakePlan(p, live, &plan, &err), ("stub: plans against a game holding its base: " + err).c_str());
    int napply = 0;
    for (const auto& it : plan) napply += it.act == am::Act::kApply;
    Check(napply >= 3, "stub: the bump changes at least positions / displacement / quad infos");
    for (auto& g : game) g.second.crc = by[g.first]->crc;
    Check(am::MakePlan(p, live, &plan, &err), "stub: the same payload again = already applied");
    // SQuadMetaData of the stub's quads: the start / triangle fields agree with the quad infos
    bool ok = true;
    const auto* qi = by["quad_infos"];
    for (uint64_t i = 0; ok && i < qi->size / 24; ++i) {
        uint8_t m[24];
        am::QuadMeta(qi->bytes + 24 * i, m);
        uint32_t idx, start;
        memcpy(&idx, qi->bytes + 24 * i, 4), memcpy(&start, m + 4, 4);
        ok = start == (idx & 0x7fffff) * 3 && m[20] == idx >> 24;
    }
    Check(ok, "stub: SQuadMetaData start / triangles for every quad");
}

}  // namespace

int main(int argc, char** argv) {
    TestJson();
    TestPayload();
    TestPlan();
    TestTransforms();
    TestGrammar();
    TestPersist();
    TestPending();
    if (argc > 1) TestFile(argv[1]);
    printf(g_failed ? "%d FAILED\n" : "all passed\n", g_failed);
    return g_failed ? 1 : 0;
}
