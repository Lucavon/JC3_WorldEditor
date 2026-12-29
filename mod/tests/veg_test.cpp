// Offline test of the pure pieces of RL-10 live vegetation (features/live_veg_math.h, build/reports/rl10-trees.md):
//   - SVegetationSystemInstance decode (field offsets of the final PDB) and its world position (VegetationSystemUnpackInstance)
//   - patch / header coordinates (Coarser = the >> of StreamPatchGetType and PatchSystemGetDependencies), patch overlap, patch vs box
//   - the veg grammar
//   - the order-keeping removal (terrain_gen_vanilla.edit_patch's operation on a cleared layer)
//   - phase 2: the write grammar, VEG1 payloads (accepted / refused), Y edits, the changed records, the set plan, the watcher, the box
#include <cmath>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "features/live_veg_math.h"

namespace vm = jc3mod::live_veg_math;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

std::vector<std::string> W(std::initializer_list<const char*> l) { return std::vector<std::string>(l.begin(), l.end()); }

// One record as the files hold it (docs/terrain.md "Instance"): X, Z u16, Y u24 + a byte, flags + 3 pad, rotation, RGB + pad, hash.
std::vector<uint8_t> Record(uint16_t x, uint16_t z, uint32_t y24, uint8_t flags, uint32_t rot, uint32_t hash, uint8_t tag = 0) {
    std::vector<uint8_t> r(vm::kInstanceSize, 0);
    memcpy(&r[0], &x, 2);
    memcpy(&r[2], &z, 2);
    const uint32_t y = y24 | (uint32_t(tag) << 24);  // the byte above Y is not part of it
    memcpy(&r[4], &y, 4);
    r[8] = flags;
    memcpy(&r[0xc], &rot, 4);
    r[0x10] = 127, r[0x11] = 127, r[0x12] = 127;
    memcpy(&r[0x14], &hash, 4);
    return r;
}

void TestDecode() {
    const auto r = Record(0x8000, 0x4000, uint32_t(1034.0 * 4096), 0x40 | 0x80 | 5, 0x12345678, 1098905834u, 0xee);
    const vm::Instance in = vm::Decode(r.data());
    Check(in.x == 0x8000 && in.z == 0x4000 && in.y24 == uint32_t(1034.0 * 4096) && in.flags == 0xc5 && in.rot == 0x12345678 &&
              in.hash == 1098905834u && in.rgb[0] == 127,
          "decode: X, Z, Y (24 bit, the byte above ignored), flags, rotation, colour, hash");
    // terrain.md B-4: the tree at (786.33, 1033.8, 11478.91) of patch_10_16_27 = LOD 9 tile (33, 54)
    double x, y, z;
    vm::Instance t;
    t.x = static_cast<uint16_t>((786.33 + 16384 - 33 * 512) / 512 * 65536);
    t.z = static_cast<uint16_t>((11478.91 + 16384 - 54 * 512) / 512 * 65536);
    t.y24 = uint32_t(1033.8 * 4096);
    vm::WorldOf(t, 33, 54, 9, -16384, -16384, &x, &y, &z);
    Check(std::fabs(x - 786.33) < 0.01 && std::fabs(z - 11478.91) < 0.01 && std::fabs(y - 1033.8) < 0.001,
          "world position of a LOD 9 tile instance (B-4 tree)");
}

void TestCoords() {
    Check(vm::Coarser(33, 9, 10) == 16 && vm::Coarser(219, 7, 9) == 54 && vm::Coarser(54, 9, 9) == 54, "Coarser: tile -> its stream header");
    Check(vm::Coarser(-1, 12, 13) == -1, "Coarser floors the -1 column");
    Check(vm::Coarser(3, 9, 7) == 12, "Coarser to a finer LOD = first patch inside");
    Check(vm::Overlaps(219, 245, 7, 54, 61, 9) && !vm::Overlaps(220, 245, 7, 54, 61, 9) && vm::Overlaps(216, 244, 7, 54, 61, 9),
          "LOD 7 tiles inside / outside LOD 9 patch (54, 61)");
    Check(vm::Overlaps(54, 61, 9, 216, 244, 7) && !vm::Overlaps(54, 61, 9, 215, 244, 7), "overlap is symmetric");
    Check(vm::Overlaps(-1, 0, 12, 0, 0, 9) == false && vm::Overlaps(0, 0, 12, 0, 0, 9), "negative patch column");
    // LOD 7 tile (219, 245) = x [11648, 11776), z [14976, 15104)
    Check(vm::PatchMeetsBox(219, 245, 7, 11700, 15000, 11710, 15010, -16384, -16384) &&
              !vm::PatchMeetsBox(219, 245, 7, 11776, 15000, 11800, 15010, -16384, -16384) &&
              vm::PatchMeetsBox(219, 245, 7, 11600, 15100, 11648, 15200, -16384, -16384),
          "patch vs world box (half open on the far side)");
}

void TestGrammar() {
    vm::Request r;
    std::string err;
    Check(vm::Parse(W({"veg", "list"}), &r, &err) && r.kind == vm::Request::kList, "veg list");
    Check(vm::Parse(W({"veg", "probe", "11724", "15088.5"}), &r, &err) && r.kind == vm::Request::kProbe && r.wx == 11724 && r.wz == 15088.5,
          "veg probe X Z");
    Check(vm::Parse(W({"veg", "tile", "7", "219", "245"}), &r, &err) && r.kind == vm::Request::kTile && r.lod == 7 && r.tx == 219 && r.tz == 245,
          "veg tile LOD TX TZ");
    Check(!vm::Parse(W({"veg", "tile", "7", "21.5", "245"}), &r, &err) && err.find("integers") != std::string::npos, "tile needs integers");
    Check(!vm::Parse(W({"veg", "tile", "16", "1", "2"}), &r, &err), "tile LOD range");
    Check(!vm::Parse(W({"veg", "probe", "x", "2"}), &r, &err) && err.find("usage") != std::string::npos, "probe needs numbers");
    Check(!vm::Parse(W({"veg"}), &r, &err) && !vm::Parse(W({"veg", "set"}), &r, &err) && !vm::Parse(W({"veg", "persist"}), &r, &err),
          "incomplete forms -> usage");
    Check(vm::Parse(W({"veg", "set", "build/rl10/p.veg1"}), &r, &err) && r.kind == vm::Request::kSet && r.path == "build/rl10/p.veg1" &&
              vm::Writes(r.kind),
          "veg set PATH (a write)");
    Check(vm::Parse(W({"veg", "set", "C:/a", "b/p.json"}), &r, &err) && r.path == "C:/a b/p.json", "veg set: a path with a space is joined");
    Check(vm::Parse(W({"veg", "revert", "9", "10", "41"}), &r, &err) && r.kind == vm::Request::kRevert && r.lod == 9 && r.tx == 10 && r.tz == 41 &&
              vm::Writes(r.kind),
          "veg revert LOD TX TZ (a write)");
    Check(vm::Parse(W({"veg", "forget", "9", "10", "41"}), &r, &err) && r.kind == vm::Request::kForget && !vm::Writes(r.kind), "veg forget (no write)");
    Check(vm::Parse(W({"veg", "persist", "list"}), &r, &err) && r.kind == vm::Request::kPersistList && !vm::Writes(r.kind), "veg persist list");
    Check(vm::Parse(W({"veg", "persist", "clear"}), &r, &err) && r.kind == vm::Request::kPersistClear, "veg persist clear");
    Check(!vm::Parse(W({"lt", "list"}), &r, &err), "not a veg command");
}

std::vector<uint8_t> Bytes(const std::string& s) { return std::vector<uint8_t>(s.begin(), s.end()); }

void TestPayload() {
    vm::VegPayload p;
    std::string err;
    const std::string ok =
        "{\"format\":\"VEG1\",\"stroke\":7,\"blocks\":[{\"stream_lod\":10,\"tile\":[10,41,9],\"layer\":\"417ff8ea\",\"count\":389,"
        "\"base\":\"3774a7fc\",\"remove\":[3,4,388],\"y\":[[5,4263936],[7,4264000]]},"
        "{\"stream_lod\":9,\"tile\":[90,66,7],\"layer\":\"2e779d5c\",\"count\":188,\"base\":987349506,\"remove\":[]}]}";
    Check(vm::ParseVeg(Bytes(ok), &p, &err) && p.stroke == 7 && p.blocks.size() == 2 && p.blocks[0].stream_lod == 10 && p.blocks[0].tx == 10 &&
              p.blocks[0].tz == 41 && p.blocks[0].tl == 9 && p.blocks[0].layer == 0x417ff8eau && p.blocks[0].count == 389 &&
              p.blocks[0].base == 0x3774a7fcu && p.blocks[0].remove == std::vector<uint32_t>({3, 4, 388}) && p.blocks[0].y.size() == 2 &&
              p.blocks[0].y[1].index == 7 && p.blocks[0].y[1].y24 == 4264000 && p.blocks[1].base == 987349506u && p.blocks[1].remove.empty(),
          "VEG1: two blocks, hex and number CRCs, remove and y");
    struct Bad {
        const char* json;
        const char* why;
    } bad[] = {
        {"{\"format\":\"VEG2\",\"blocks\":[]}", "format"},
        {"{\"format\":\"VEG1\"}", "blocks"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,10],\"layer\":\"1\",\"count\":1,\"base\":\"0\"}]}", "tile lod"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\",\"remove\":[1,1]}]}", "sorted"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\",\"remove\":[3]}]}", ">= count"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\",\"y\":[[2,16777216]]}]}", "y entries"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\",\"y\":[[2,5],[1,5]]}]}", "y indices"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"zz\",\"count\":3,\"base\":\"0\"}]}", "layer"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\"},"
         "{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\"}]}", "twice"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3.5,\"base\":\"0\"}]}", "count"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\",\"add\":[[0,1,2,3,4,5,6]]}]}", "bounds"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\",\"add\":[[0,1,2,3,4,5]],"
         "\"bounds\":[0,0,0,1,1,1]}]}", "add entries"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\",\"remove\":[0],"
         "\"add\":[[3,1,2,3,4,5,6]],\"bounds\":[0,0,0,1,1,1]}]}", "past the list"},
        {"{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":9,\"tile\":[1,2,7],\"layer\":\"1\",\"count\":3,\"base\":\"0\",\"bounds\":[0,0,0]}]}", "bounds"},
        {"{\"format\":\"VEG1\",\"blocks\":[", "JSON"},
    };
    for (const Bad& b : bad) {
        err.clear();
        const bool refused = !vm::ParseVeg(Bytes(b.json), &p, &err) && err.find(b.why) != std::string::npos;
        Check(refused, (std::string("VEG1 refused: ") + b.why + " (" + err + ")").c_str());
    }
}

// Plants the file does not have: the edit's list has them at the build's own places, whatever the file holds there.
void TestAdded() {
    std::vector<uint8_t> all;
    std::vector<vm::Added> add;
    auto rec = [](int i) { return Record(uint16_t(i * 6000), uint16_t(i * 3000), uint32_t((1000 + i) * 4096), 0, 0, 1000u + i, 0); };
    for (int i = 0; i < 4; ++i) {
        const auto r = rec(i);
        all.insert(all.end(), r.begin(), r.end());
    }
    auto put = [&](uint32_t at, int i) {
        vm::Added a;
        a.at = at;
        const auto r = rec(i);
        std::copy(r.begin(), r.end(), a.rec.begin());
        add.push_back(a);
    };
    auto hashes = [](const std::vector<uint8_t>& v) {
        std::vector<uint32_t> h;
        for (size_t i = 0; i + vm::kInstanceSize <= v.size(); i += vm::kInstanceSize) h.push_back(vm::Decode(&v[i]).hash - 1000);
        return h;
    };
    put(0, 7), put(2, 8), put(3, 9), put(5, 10);
    using V = std::vector<uint32_t>;
    Check(hashes(vm::Result(all.data(), 4, {1, 2}, {}, add)) == V({7, 0, 8, 9, 3, 10}), "Result: added first, between and last, more records than the file");
    Check(hashes(vm::Result(nullptr, 0, {}, {}, {add[0]})) == V({7}), "Result: a plant in a layer whose file has none");
    const auto moved = vm::Result(all.data(), 4, {1, 2}, {{3, 4096}}, add);
    Check(hashes(moved) == V({7, 0, 8, 9, 3, 10}) && vm::Decode(&moved[4 * vm::kInstanceSize]).y24 == 4096, "Result: with a moved one");
    std::string err;
    Check(vm::ValidAdd(2, add, &err) && !vm::ValidAdd(1, add, &err) && !vm::ValidAdd(9, {add[1], add[0]}, &err), "ValidAdd: inside the list, sorted");
    auto other = add;
    other.erase(other.begin() + 1), other[1].at = 2, other[2].at = 4;
    const auto diff = vm::ChangedAdded(add, other);
    Check(diff.size() == 1 && vm::Decode(diff[0].rec.data()).hash == 1008 && vm::ChangedAdded(add, add).empty(), "ChangedAdded: by the record, not its place");
    double box[4];
    Check(vm::BoxOf(all.data(), {}, 10, 41, 9, 0, 0, box, diff) && std::fabs(box[0] - (10 * 512 + 48000 / 128.0)) < 1e-6 && box[0] == box[2],
          "BoxOf: an added plant alone");
    uint32_t w[6];
    memcpy(w, add[1].rec.data(), sizeof w);
    std::string js = "{\"format\":\"VEG1\",\"blocks\":[{\"stream_lod\":10,\"tile\":[10,41,9],\"layer\":\"1\",\"count\":4,\"base\":\"0\",\"remove\":[1],\"add\":[[2";
    for (uint32_t v : w) js += "," + std::to_string(v);
    js += "]],\"bounds\":[-1.5,1000,2,300,1100.25,400]}]}";
    vm::VegPayload p;
    Check(vm::ParseVeg(Bytes(js), &p, &err) && p.blocks[0].add.size() == 1 && p.blocks[0].add[0] == add[1] && p.blocks[0].has_bounds &&
              p.blocks[0].bounds[4] == 1100.25f && !p.blocks[0].Empty(), "VEG1: add and bounds");
}

void TestEdits() {
    std::vector<uint8_t> all;
    for (int i = 0; i < 6; ++i) {
        const auto r = Record(uint16_t(i * 10000), uint16_t(i * 5000), uint32_t((1000 + i) * 4096), 0, 0, 1000u + i, 0xab);
        all.insert(all.end(), r.begin(), r.end());
    }
    const auto res = vm::Result(all.data(), 6, {1, 4}, {{0, 4096u * 1200}, {4, 1}});
    bool ok = res.size() == 4 * vm::kInstanceSize && vm::Decode(res.data()).y24 == 4096u * 1200 && res[7] == 0xab &&
              vm::Decode(res.data() + vm::kInstanceSize).hash == 1002 && vm::Decode(res.data() + 3 * vm::kInstanceSize).hash == 1005;
    Check(ok, "Result: Y set on file index 0 (the byte above kept), records 1 and 4 removed (Y on a removed one is moot)");
    Check(vm::Result(all.data(), 6, {}, {}) == all, "Result with no edit = the file");
    // what the rebuild must cover
    Check(vm::Changed({}, {}, {2, 5}, {}) == std::vector<uint32_t>({2, 5}), "Changed: first removal");
    Check(vm::Changed({2, 5}, {}, {5, 6}, {}) == std::vector<uint32_t>({2, 6}), "Changed: 2 restored, 6 removed, 5 unchanged");
    Check(vm::Changed({2}, {{3, 10}, {4, 11}}, {2}, {{3, 10}, {4, 12}, {6, 1}}) == std::vector<uint32_t>({4, 6}), "Changed: Y differs at 4, new at 6");
    Check(vm::Changed({4}, {{4, 1}}, {4}, {}) == std::vector<uint32_t>({}), "Changed: Y dropped on a record removed in both = nothing");
    Check(vm::Changed({1, 2}, {}, {}, {}) == std::vector<uint32_t>({1, 2}), "Changed: undo restores both");
    // the set plan
    vm::KeptState k{true, 389, 0xaaaa, 380, 0xbbbb};
    Check(vm::PlanSet(389, 0xaaaa, 389, 0xaaaa, vm::KeptState{}) == vm::SetPlan::kFirst, "PlanSet: the game holds the file -> first");
    Check(vm::PlanSet(380, 0xbbbb, 389, 0xaaaa, k) == vm::SetPlan::kFromKept, "PlanSet: the game holds our result -> kept original");
    Check(vm::PlanSet(389, 0xaaaa, 389, 0xaaaa, k) == vm::SetPlan::kFirst, "PlanSet: re-streamed before the watcher saw it -> first");
    Check(vm::PlanSet(380, 0xbbbb, 389, 0xcccc, k) == vm::SetPlan::kStale, "PlanSet: payload made on another file -> stale");
    Check(vm::PlanSet(400, 0xdddd, 389, 0xaaaa, k) == vm::SetPlan::kStale, "PlanSet: the game holds another file -> stale");
    // the watcher: kept_rule::Decide (review2 #1), the rule of live roads / terrain / junctions
    using K = jc3mod::kept_rule::Keep;
    Check(vm::Classify(380, 0xbbbb, k, false) == K::kNone, "Classify: the same block holding our result -> nothing");
    Check(vm::Classify(389, 0xaaaa, k, false) == K::kReapply, "Classify: the same block reset to the file -> re-apply");
    Check(vm::Classify(395, 0x1234, k, false) == K::kDrop, "Classify: the same block written by someone else -> drop");
    Check(vm::Classify(389, 0xaaaa, k, true) == K::kReapply, "Classify: streamed in again with the file -> re-apply");
    Check(vm::Classify(380, 0xbbbb, k, true) == K::kSynced,
          "Classify: streamed in holding our result (a settle installed it) -> synced: the entry goes (review2 #1)");
    Check(vm::Classify(395, 0x1234, k, true) == K::kDrop, "Classify: streamed in with another file -> the file wins");
    Check(vm::Classify(380, 0xbbbb, k, true) == jc3mod::kept_rule::Decide(true, true, false, true) &&
              vm::Classify(389, 0xaaaa, k, true) == jc3mod::kept_rule::Decide(false, true, true, true),
          "Classify is kept_rule::Decide on (our result, the file)");
    // a pending set (review2 #3): no result yet; only the payload's file applies it
    const vm::KeptState pend{true, 389, 0xaaaa, 0, 0, false};
    Check(vm::Classify(389, 0xaaaa, pend, true) == K::kReapply, "Classify: a pending set, its block streamed in with the file -> apply");
    Check(vm::Classify(395, 0x1234, pend, true) == K::kDrop, "Classify: a pending set, another file streamed in -> dropped (the file wins)");
    Check(vm::Classify(0, 0, pend, true) == K::kDrop, "Classify: a pending set never matches an empty result it does not have");
    Check(vm::PlanSet(389, 0xaaaa, 389, 0xaaaa, pend) == vm::SetPlan::kFirst && vm::PlanSet(0, 0, 389, 0xaaaa, pend) == vm::SetPlan::kStale,
          "PlanSet: a pending entry is never a kept original");
    // the changed records' box (tile (10, 41) at LOD 9, vanilla origin)
    double box[4];
    Check(!vm::BoxOf(all.data(), {}, 10, 41, 9, -16384, -16384, box), "BoxOf: nothing changed -> no box");
    Check(vm::BoxOf(all.data(), {1, 3}, 10, 41, 9, -16384, -16384, box) && std::fabs(box[0] - (-16384 + 10 * 512 + 10000 / 128.0)) < 1e-6 &&
              std::fabs(box[2] - (-16384 + 10 * 512 + 30000 / 128.0)) < 1e-6 && std::fabs(box[1] - (-16384 + 41 * 512 + 5000 / 128.0)) < 1e-6 &&
              std::fabs(box[3] - (-16384 + 41 * 512 + 15000 / 128.0)) < 1e-6,
          "BoxOf: world box of records 1 and 3");
}

void TestRemoval() {
    std::vector<uint8_t> all;
    for (int i = 0; i < 6; ++i) {
        const auto r = Record(uint16_t(i * 1000), 0, 4096, 0, 0, 1000u + i);
        all.insert(all.end(), r.begin(), r.end());
    }
    std::string err;
    Check(vm::ValidRemoval(6, {0, 2, 5}, &err), "valid removal");
    Check(!vm::ValidRemoval(6, {2, 2}, &err) && !vm::ValidRemoval(6, {3, 1}, &err), "removal must be sorted and unique");
    Check(!vm::ValidRemoval(6, {6}, &err) && err.find(">= count") != std::string::npos, "removal index out of range");
    const auto out = vm::Compact(all.data(), 6, {0, 2, 5});
    bool ok = out.size() == 3 * vm::kInstanceSize;
    const uint32_t want[3] = {1001, 1003, 1004};
    for (int i = 0; ok && i < 3; ++i) ok = vm::Decode(out.data() + i * vm::kInstanceSize).hash == want[i];
    Check(ok, "compact keeps the survivors in file order (records 1, 3, 4)");
    Check(vm::Compact(all.data(), 6, {}) == all, "empty removal = the file's list");
    Check(vm::Compact(all.data(), 6, {0, 1, 2, 3, 4, 5}).empty(), "remove all -> empty");
}

bool ReadFile(const std::string& path, std::vector<uint8_t>* out) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    out->assign(std::istreambuf_iterator<char>(f), std::istreambuf_iterator<char>());
    return true;
}

// A payload of build/rl10/make_veg_payload.py on the files the game loads: the DLL's Result over the dumped file records (P.records.bin)
// must give the count / CRC the tool computed (P.expect.json: Python's order-keeping survivors, edit_patch's operation).
void TestFixture(const std::string& path) {
    namespace am = jc3mod::live_terrain_apply_math;
    const std::string stem = path.substr(0, path.rfind('.'));
    std::vector<uint8_t> pay, exp, rec;
    if (!ReadFile(path, &pay) || !ReadFile(stem + ".expect.json", &exp) || !ReadFile(stem + ".records.bin", &rec)) {
        printf("skip  %s (not made: build/rl10/make_veg_payload.py)\n", path.c_str());
        return;
    }
    vm::VegPayload p;
    std::string err;
    am::Json e;
    am::JsonReader rd(reinterpret_cast<const char*>(exp.data()), exp.size());
    const bool parsed = vm::ParseVeg(pay, &p, &err) && rd.Parse(&e, &err);
    Check(parsed, (path + ": VEG1 and expect parse " + err).c_str());
    const am::Json* eb = parsed ? e.Get("blocks") : nullptr;
    if (!eb || eb->arr.size() != p.blocks.size()) return Check(false, (path + ": expect blocks = payload blocks").c_str());
    for (size_t i = 0; i < p.blocks.size(); ++i) {
        const vm::BlockEdit& b = p.blocks[i];
        long long off = -1, after = -1;
        uint32_t crc_after = 0;
        const bool fields = am::Int(eb->arr[i].Get("offset"), 0, 1LL << 40, &off) && am::Int(eb->arr[i].Get("after"), 0, 1 << 24, &after) &&
                            eb->arr[i].Get("crc_after") && am::Crc(*eb->arr[i].Get("crc_after"), &crc_after);
        const size_t bytes = static_cast<size_t>(b.count) * vm::kInstanceSize;
        if (!fields || off < 0 || static_cast<size_t>(off) + bytes > rec.size()) {
            Check(false, (path + ": block " + std::to_string(i) + " records").c_str());
            continue;
        }
        const uint8_t* orig = rec.data() + off;
        const auto res = vm::Result(orig, b.count, b.remove, b.y);
        const uint32_t crc = res.empty() ? 0 : jc3mod::live_terrain_math::Crc32(0, res.data(), res.size());
        char what[256];
        snprintf(what, sizeof what, "%s: block %zu (stream %d tile %d (%d, %d)): file CRC = base, %u - %zu = %lld records, CRC %08x", path.c_str(), i,
                 b.stream_lod, b.tl, b.tx, b.tz, b.count, b.remove.size(), after, crc_after);
        Check(jc3mod::live_terrain_math::Crc32(0, orig, bytes) == b.base && res.size() == static_cast<size_t>(after) * vm::kInstanceSize &&
                  crc == crc_after,
              what);
    }
}

}  // namespace

int main(int argc, char** argv) {
    TestDecode();
    TestCoords();
    TestGrammar();
    TestRemoval();
    TestPayload();
    TestEdits();
    TestAdded();
    for (int i = 1; i < argc; ++i) TestFixture(argv[i]);
    printf(g_failed ? "%d FAILED\n" : "all passed\n", g_failed);
    return g_failed ? 1 : 0;
}
