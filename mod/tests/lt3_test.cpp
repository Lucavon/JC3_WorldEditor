// Offline test of the pure pieces of LT-3 (live terrain collision; features/live_terrain_collision_math.h,
// docs/research/LT_live_terrain.md §3, §7):
//   - the collision_tree blob (size, odd node count, finite boxes), the tree walk (every node once, children in range)
//   - the plan against the game's tree: apply / unchanged / refused (node count, structure, malformed), base match, root growth
//   - the persistence classification and the packfile contents offset
// Optional arguments (written by tools/editor/test_lt3.py; skipped when missing): DIR with lt3_54_61{,_small}.ltp1, .json and
// lt3_54_61_file_tree.bin. The payload's tree is planned against the vanilla file's tree (what the game holds after loading it) and the
// counts must equal the Python side's (refit nodes, leaves, root growth).
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "features/live_terrain_apply_math.h"
#include "features/live_terrain_collision_math.h"
#include "features/live_terrain_math.h"

namespace am = jc3mod::live_terrain_apply_math;
namespace cm = jc3mod::live_terrain_collision_math;
namespace lm = jc3mod::live_terrain_math;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

void Node(std::vector<uint8_t>* t, uint8_t bx, uint8_t by, uint8_t bz, bool internal, uint32_t v) {
    const uint8_t hi = internal ? static_cast<uint8_t>(0x80 | (v >> 16)) : static_cast<uint8_t>(v >> 16);
    t->insert(t->end(), {bx, by, bz, hi, static_cast<uint8_t>(v & 0xff), static_cast<uint8_t>(v >> 8)});
}

// A 3-leaf tree: 0 = root (left 1, right 0 + 2 * 2 = 4), 1 = internal (left 2, right 1 + 2 * 1 = 3), 2 / 3 / 4 = leaves 0 / 1 / 2.
std::vector<uint8_t> Tree(float maxy = 100.0f, uint8_t leaf_box = 0x00) {
    std::vector<uint8_t> t(cm::kTreeHeader);
    const float h[16] = {0, 10, 0, 1, 512, maxy, 512, 1, 0, 10, 0, 1, 512, maxy, 512, 1};
    memcpy(t.data(), h, sizeof h);
    Node(&t, 0, 0, 0, true, 2);
    Node(&t, 0x05, 0, 0, true, 1);
    Node(&t, leaf_box, 0, 0, false, 0);
    Node(&t, 0, 0, 0, false, 1);
    Node(&t, 0, 0x30, 0, false, 2);
    return t;
}

uint32_t Crc(const std::vector<uint8_t>& v) { return lm::Crc32(0, v.data(), v.size()); }

void TestBlob() {
    std::string why;
    uint32_t n = 0, leaves = 0;
    auto t = Tree();
    Check(cm::ParseTree(t.data(), t.size(), &n, &why) && n == 5, "blob: 64 + 5 nodes parses");
    Check(cm::WalkOk(t.data() + cm::kTreeHeader, n, &leaves) && leaves == 3, "walk: 5 nodes, 3 leaves");
    Check(!cm::ParseTree(t.data(), t.size() - 1, &n, &why), "blob: size not 64 + 6 k refused");
    auto even = t;
    even.insert(even.end(), 6, 0);
    Check(!cm::ParseTree(even.data(), even.size(), &n, &why), "blob: even node count refused");
    auto nan = t;
    const float bad = 1e30f;
    memcpy(nan.data() + 4, &bad, 4);  // min y > max y
    Check(!cm::ParseTree(nan.data(), nan.size(), &n, &why), "blob: domain min > max refused");
    auto loop = t;
    loop[cm::kTreeHeader + 6 * 1 + 4] = 0;  // node 1's right child offset 0 -> invalid
    Check(!cm::WalkOk(loop.data() + cm::kTreeHeader, 5, nullptr), "walk: right-child offset 0 refused");
    auto out = t;
    out[cm::kTreeHeader + 4] = 9;  // root right child 0 + 18: out of range
    Check(!cm::WalkOk(out.data() + cm::kTreeHeader, 5, nullptr), "walk: child out of range refused");
}

void TestPlan() {
    const auto live = Tree();
    float body[6];
    cm::BoxOf(live.data(), body);
    // grown leaf box bytes, same root: apply, no recreate
    auto grown = Tree(100.0f, 0x10);
    auto p = cm::MakePlan(live.data(), live.size(), Crc(live), grown.data(), grown.size(), Crc(grown), true, Crc(live), body);
    Check(p.act == cm::Act::kApply && p.base_match && !p.root_grew, "plan: leaf grew -> apply, base match, root kept");
    Check(p.diff.changed == 1 && p.diff.changed_leaves == 1 && p.diff.structure_same, "plan: 1 node re-encoded, a leaf");
    // root grew in Y: recreate
    auto tall = Tree(108.0f, 0x10);
    p = cm::MakePlan(live.data(), live.size(), Crc(live), tall.data(), tall.size(), Crc(tall), true, 0x1234, body);
    Check(p.act == cm::Act::kApply && !p.base_match && p.root_grew, "plan: root +8 m -> apply + recreate; base mismatch reported only");
    // the body was already made with the tall box (e.g. the second tick at the same root): no recreate
    float tall_body[6];
    cm::BoxOf(tall.data(), tall_body);
    auto tall2 = Tree(108.0f, 0x20);
    p = cm::MakePlan(tall.data(), tall.size(), Crc(tall), tall2.data(), tall2.size(), Crc(tall2), true, Crc(tall), tall_body);
    Check(p.act == cm::Act::kApply && !p.root_grew, "plan: same root as the body -> no recreate");
    // the same tree again: unchanged (a recreate that failed before is retried: root_grew still reported against the body)
    p = cm::MakePlan(tall.data(), tall.size(), Crc(tall), tall.data(), tall.size(), Crc(tall), true, 0, body);
    Check(p.act == cm::Act::kUnchanged && p.root_grew, "plan: same tree -> unchanged; body still too small -> recreate");
    // other mesh
    auto bigger = live;
    bigger.insert(bigger.end(), 12, 0);
    p = cm::MakePlan(live.data(), live.size(), Crc(live), bigger.data(), bigger.size(), Crc(bigger), true, 0, body);
    Check(p.act == cm::Act::kRefused, "plan: other node count refused");
    auto restructured = Tree();
    restructured[cm::kTreeHeader + 6 * 2 + 4] = 2, restructured[cm::kTreeHeader + 6 * 4 + 4] = 0;  // leaf keys swapped
    p = cm::MakePlan(live.data(), live.size(), Crc(live), restructured.data(), restructured.size(), Crc(restructured), true, 0, body);
    Check(p.act == cm::Act::kRefused && !p.diff.structure_same, "plan: structure bytes differ refused");
    auto broken = Tree();
    broken[cm::kTreeHeader + 4] = 9;
    p = cm::MakePlan(live.data(), live.size(), Crc(live), broken.data(), broken.size(), Crc(broken), true, 0, body);
    Check(p.act == cm::Act::kRefused, "plan: malformed payload tree refused");
    // growth test itself
    const float b0[6] = {0, 0, 0, 10, 10, 10}, in[6] = {0, 0, 0, 10, 10, 10}, outx[6] = {-0.5f, 0, 0, 10, 10, 10};
    Check(!cm::Grew(b0, in) && cm::Grew(b0, outx), "grew: equal box no, -0.5 m in x yes");
}

void TestMisc() {
    Check(cm::Classify(1, 2, 1) == cm::Stream::kSynced && cm::Classify(2, 2, 1) == cm::Stream::kReapply &&
              cm::Classify(3, 2, 1) == cm::Stream::kFileChanged, "classify: synced / re-apply / file changed");
    std::vector<uint8_t> head(0x100, 0);
    const uint32_t ns = 3, idx = 2, off = 0, start = 0x200;
    memcpy(head.data() + 0x14, &ns, 4), memcpy(head.data() + 0x18, &idx, 4), memcpy(head.data() + 0x1c, &off, 4);
    memcpy(head.data() + 0x40 + 0x40 * 2 + 0x14, &start, 4);
    Check(cm::ContentsOffset(head.data(), head.size(), 0x1000) == 0x200, "packfile: contents at the data section");
    Check(cm::ContentsOffset(head.data(), head.size(), 0x100) == -1, "packfile: contents past the end refused");
    // the render plan leaves the tree to LT-3
    am::Payload pl;
    am::PayloadArray a;
    a.name = cm::kTreeArray, a.size = 70;
    pl.arrays.push_back(a);
    std::vector<am::PlanItem> plan;
    std::string why;
    Check(am::MakePlan(pl, [](const std::string&) { return am::Live{}; }, &plan, &why) && plan.size() == 1 && plan[0].act == am::Act::kIgnored &&
              plan[0].note.find("LT-3") != std::string::npos, "render plan: collision_tree ignored there (written at kPostSim)");
}

bool ReadFile(const std::string& path, std::vector<uint8_t>* out) {
    FILE* f = nullptr;
    if (fopen_s(&f, path.c_str(), "rb") || !f) return false;
    fseek(f, 0, SEEK_END);
    out->resize(static_cast<size_t>(ftell(f)));
    fseek(f, 0, SEEK_SET);
    const bool ok = fread(out->data(), 1, out->size(), f) == out->size();
    fclose(f);
    return ok;
}

// The few fields the expectation file has (written by test_lt3.py with json.dump(indent=1)).
long long JsonInt(const std::string& s, const char* key) {
    const size_t at = s.find(std::string("\"") + key + "\":");
    return at == std::string::npos ? -1 : strtoll(s.c_str() + at + strlen(key) + 3, nullptr, 10);
}
bool JsonBool(const std::string& s, const char* key) { return s.find(std::string("\"") + key + "\": true") != std::string::npos; }
std::string JsonStr(const std::string& s, const char* key) {
    const size_t at = s.find(std::string("\"") + key + "\": \"");
    if (at == std::string::npos) return "";
    const size_t b = at + strlen(key) + 5;
    return s.substr(b, s.find('"', b) - b);
}

void TestFiles(const std::string& dir) {
    std::vector<uint8_t> file_tree;
    if (!ReadFile(dir + "/lt3_54_61_file_tree.bin", &file_tree)) {
        printf("skip  fixtures (run python -m unittest tools.editor.test_lt3 first): %s\n", dir.c_str());
        return;
    }
    for (const char* tag : {"", "_small"}) {
        std::vector<uint8_t> raw, ej;
        if (!ReadFile(dir + "/lt3_54_61" + tag + ".ltp1", &raw) || !ReadFile(dir + "/lt3_54_61" + tag + ".json", &ej)) {
            Check(false, "fixture payload / json readable");
            continue;
        }
        const std::string e(ej.begin(), ej.end());
        am::Payload p;
        std::string err;
        Check(am::ParsePayload(raw, &p, &err), ("fixture" + std::string(tag) + ": LTP1 parses " + err).c_str());
        const am::PayloadArray* t = nullptr;
        for (const auto& a : p.arrays)
            if (a.name == cm::kTreeArray) t = &a;
        Check(t && t->has_base, ("fixture" + std::string(tag) + ": has collision_tree with a base").c_str());
        if (!t) continue;
        const uint32_t fcrc = Crc(file_tree);
        char hex[16];
        snprintf(hex, sizeof hex, "%08x", fcrc);
        Check(JsonStr(e, "file_crc") == hex && t->base == fcrc, ("fixture" + std::string(tag) + ": base = the file's tree CRC").c_str());
        snprintf(hex, sizeof hex, "%08x", t->crc);
        Check(JsonStr(e, "tree_crc") == hex, ("fixture" + std::string(tag) + ": payload tree CRC = Python's").c_str());
        float body[6];
        cm::BoxOf(file_tree.data(), body);
        const auto plan = cm::MakePlan(file_tree.data(), file_tree.size(), fcrc, t->bytes, static_cast<size_t>(t->size), t->crc, true, t->base, body);
        Check(plan.act == cm::Act::kApply && plan.base_match && plan.diff.structure_same, ("fixture" + std::string(tag) + ": plan = apply, base match").c_str());
        Check(static_cast<long long>(plan.diff.changed) == JsonInt(e, "changed") && static_cast<long long>(plan.diff.changed_leaves) == JsonInt(e, "changed_leaves"),
              ("fixture" + std::string(tag) + ": refit / leaves = Python's counts").c_str());
        Check(plan.root_grew == JsonBool(e, "root_grew"), ("fixture" + std::string(tag) + ": root growth = Python's").c_str());
        uint32_t n = 0, leaves = 0;
        Check(cm::ParseTree(t->bytes, static_cast<size_t>(t->size), &n, &err) && static_cast<long long>(n) == JsonInt(e, "nodes") &&
                  cm::WalkOk(t->bytes + cm::kTreeHeader, n, &leaves) && leaves == (n + 1) / 2,
              ("fixture" + std::string(tag) + ": nodes = Python's, walk ok, N leaves").c_str());
        // second tick on the same body: no recreate when the root stays
        float after[6];
        cm::BoxOf(t->bytes, after);
        const std::vector<uint8_t> applied(t->bytes, t->bytes + t->size);
        const auto again = cm::MakePlan(applied.data(), applied.size(), t->crc, t->bytes, static_cast<size_t>(t->size), t->crc, true, fcrc, after);
        Check(again.act == cm::Act::kUnchanged && !again.root_grew, ("fixture" + std::string(tag) + ": resent = unchanged, no recreate").c_str());
    }
}

}  // namespace

int main(int argc, char** argv) {
    TestBlob();
    TestPlan();
    TestMisc();
    if (argc > 1) TestFiles(argv[1]);
    printf(g_failed ? "%d FAILED\n" : "all passed\n", g_failed);
    return g_failed ? 1 : 0;
}
