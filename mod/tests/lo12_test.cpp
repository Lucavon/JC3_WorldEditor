// Offline test of the pure pieces of LO-1 / LO-2 (features/live_locations_math.h, docs/research/LO_live_objects.md §11b):
//   - the `lo` grammar: load / delete / add (path, @req, pose) / rm keys / list / stats, refusals
//   - the runtime container walk on a synthetic entity laid out as the engine's (12-byte nodes, packed 9-byte variants, children
//     aligned to 4 after the variants): properties, children, matrix / string / objectid values, the id walk, tree size
//   - the loader state from its flags (CEntityProvider<CPlayerSpawnManager>::Update's test), the container erase, root worlds,
//     own-location titles and LOCATION matching
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "features/live_locations_math.h"
#include "features/live_terrain_math.h"
#include "features/pick_math.h"

namespace lm = jc3mod::live_locations_math;
namespace pm = jc3mod::pick_math;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

std::vector<std::string> W(std::initializer_list<const char*> l) { return std::vector<std::string>(l.begin(), l.end()); }

void TestGrammar() {
    lm::Command c;
    std::string err;
    Check(lm::Parse(W({"lo", "load", "editor/live/test/stub.ee"}), &c, &err) && c.kind == lm::Command::kLoad &&
              c.path == "editor/live/test/stub.ee" && c.timeout_ms == 20000,
          "lo load PATH (default 20 s)");
    Check(lm::Parse(W({"lo", "load", "editor/live/a.ee", "5000"}), &c, &err) && c.timeout_ms == 5000, "lo load PATH 5000");
    Check(!lm::Parse(W({"lo", "load", "editor/live/a.ee", "50"}), &c, &err), "timeout below 100 ms refused");
    Check(!lm::Parse(W({"lo", "load", "C:/x/a.ee"}), &c, &err), "absolute path refused");
    Check(!lm::Parse(W({"lo", "load", "/editor/a.ee"}), &c, &err), "rooted path refused");
    Check(!lm::Parse(W({"lo", "load", "editor/../a.ee"}), &c, &err), ".. refused");
    Check(!lm::Parse(W({"lo", "load", "editor/live/a.blo"}), &c, &err), "not .ee refused");
    Check(lm::Parse(W({"lo", "delete", "7"}), &c, &err) && c.kind == lm::Command::kDelete && c.req == 7, "lo delete 7");
    Check(!lm::Parse(W({"lo", "delete", "0"}), &c, &err) && !lm::Parse(W({"lo", "delete", "x"}), &c, &err), "lo delete 0 / x refused");
    Check(lm::Parse(W({"lo", "add", "island_props", "editor/live/a.ee"}), &c, &err) && c.kind == lm::Command::kAdd &&
              c.location == "island_props" && c.path == "editor/live/a.ee" && !c.req && !c.has_pose,
          "lo add LOC PATH (no pose)");
    Check(lm::Parse(W({"lo", "add", "island_props", "@3"}), &c, &err) && c.req == 3 && c.path.empty(), "lo add LOC @REQ");
    Check(!lm::Parse(W({"lo", "add", "island_props", "@x"}), &c, &err), "lo add LOC @x refused");
    std::vector<std::string> add = W({"lo", "add", "island_props", "@2"});
    const char* m[16] = {"1", "0", "0", "0", "0", "1", "0", "0", "0", "0", "1", "0", "-9840.5", "1150", "1190.25", "1"};
    for (const char* v : m) add.push_back(v);
    Check(lm::Parse(add, &c, &err) && c.has_pose && c.pose[12] == -9840.5f && c.pose[14] == 1190.25f && c.pose[15] == 1.0f,
          "lo add LOC @REQ <16 floats>");
    add[10] = "nan";
    Check(!lm::Parse(add, &c, &err), "non-finite pose refused");
    add.pop_back();
    Check(!lm::Parse(add, &c, &err), "15 floats refused");
    Check(lm::Parse(W({"lo", "rm", "1dc77b028485"}), &c, &err) && c.kind == lm::Command::kRm &&
              c.keys == std::vector<uint64_t>{pm::KeyFromOid48(0x1dc77b028485ull, 0)},
          "lo rm OID48 = key with user data 0 (pick_math::KeyFromOid48)");
    Check(lm::Parse(W({"lo", "rm", "x/island_props:1dc77b028485"}), &c, &err) && c.keys == std::vector<uint64_t>{pm::KeyFromOid48(0x1dc77b028485ull, 0)},
          "lo rm LOC:OID48");
    Check(lm::Parse(W({"lo", "rm", "0003b0288485ab12"}), &c, &err) && c.keys == std::vector<uint64_t>{0x0003b0288485ab12ull}, "lo rm full 16-digit key");
    Check(lm::Parse(W({"lo", "rm", "1dc77b028485", "0003b0288485ab12"}), &c, &err) && c.keys.size() == 2 && c.keys[1] == 0x0003b0288485ab12ull && c.tag.empty(),
          "lo rm KEY KEY (several in one job)");
    Check(!lm::Parse(W({"lo", "rm", "1dc77b028485", "xyz"}), &c, &err), "one bad key of several refused");
    Check(!lm::Parse(W({"lo", "rm", "xyz"}), &c, &err) && !lm::Parse(W({"lo", "rm", "12345678901234567"}), &c, &err), "bad keys refused");
    Check(lm::Parse(W({"lo", "list"}), &c, &err) && c.kind == lm::Command::kList, "lo list");
    Check(lm::Parse(W({"lo", "stats"}), &c, &err) && c.kind == lm::Command::kStats, "lo stats");
    Check(!lm::Parse(W({"lo"}), &c, &err) && err == lm::Usage(), "lo alone = usage");
    Check(!lm::Parse(W({"lo", "add", "island_props"}), &c, &err), "lo add without bundle refused");
    // LO-3 / LO-4 options
    std::vector<std::string> opt = W({"lo", "add", "locations/world_locations/jc3mod_island/island_props", "editor/live/p/m.ee"});
    for (const char* v : m) opt.push_back(v);
    for (const char* v : {"inst", "keep", "tag=ent_0123abcd"}) opt.push_back(v);
    Check(lm::Parse(opt, &c, &err) && c.has_pose && c.inst && c.keep && !c.replace && c.tag == "ent_0123abcd" && c.pose[13] == 1150.0f,
          "lo add LOC PATH <pose> inst keep tag=");
    Check(lm::Parse(W({"lo", "add", "island_props", "@4", "keep", "replace"}), &c, &err) && !c.has_pose && c.keep && c.replace && c.req == 4,
          "lo add LOC @REQ keep replace (no pose)");
    Check(!c.each, "a bundle is one registry entry unless `each`");
    Check(!lm::Parse(W({"lo", "add", "island_props", "@4", "inst", "replace"}), &c, &err), "inst + replace refused");
    Check(lm::Parse(W({"lo", "add", "island_roads", "@4", "keep", "replace", "each", "tag=live_roads"}), &c, &err) && c.each && c.keep && c.replace && c.tag == "live_roads",
          "lo add ... keep replace each (a registry entry per root)");
    Check(!lm::Parse(W({"lo", "add", "island_roads", "@4", "each"}), &c, &err) && !lm::Parse(W({"lo", "add", "island_roads", "@4", "keep", "inst", "each"}), &c, &err),
          "each needs keep and the bundle's own ids");
    Check(!lm::Parse(W({"lo", "add", "island_props", "@4", "bogus"}), &c, &err), "unknown option refused");
    Check(lm::Parse(W({"lo", "forget", "all"}), &c, &err) && c.kind == lm::Command::kForget && c.what == "all", "lo forget all");
    Check(lm::Parse(W({"lo", "clear"}), &c, &err) && c.kind == lm::Command::kClear, "lo clear");
    Check(lm::Parse(W({"lo", "rm", "tag=ent_1"}), &c, &err) && c.kind == lm::Command::kRm && c.tag == "ent_1" && !c.handover, "lo rm tag=");
    Check(lm::Parse(W({"lo", "rm", "tag=ent_1", "handover"}), &c, &err) && c.kind == lm::Command::kRm && c.tag == "ent_1" && c.handover &&
              !lm::Parse(W({"lo", "rm", "tag=ent_1", "soon"}), &c, &err) && !lm::Parse(W({"lo", "rm", "1dc77b028485", "handover"}), &c, &err),
          "lo rm tag= handover (with a tag only)");
    Check(lm::Parse(W({"lo", "rekey", "00188e4895347635", "3880fbe28e48"}), &c, &err) && c.kind == lm::Command::kRekey && c.rekey.size() == 2 &&
              c.rekey[0] == 0x00188e4895347635ull && c.rekey[1] == pm::KeyFromOid48(0x3880fbe28e48ull, 0),
          "lo rekey OLD NEW (16-digit key -> objectid48)");
    Check(!lm::Parse(W({"lo", "rekey", "00188e4895347635"}), &c, &err), "lo rekey needs pairs");
    // user data re-word (FixProperties semantics): words != 0 take the new one, 0 stays
    Check(lm::RekeyUd(0x0001b0288485ab12ull, 0x7a) == 0x007ab0288485ab12ull, "RekeyUd: non-zero word replaced");
    Check(lm::RekeyUd(0x0000b0288485ab12ull, 0x7a) == 0x0000b0288485ab12ull, "RekeyUd: word 0 kept");
    // pose kept after a live move: RootWorld(bw, PoseFromMoved(bw, m)) == m
    const float bw[16] = {0, 0, -1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 2, 0.5f, -3, 1};  // yaw 90 + an offset
    const float mv[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -9800, 1181, 5280, 1};
    float pose[16], back[16];
    lm::PoseFromMoved(bw, mv, pose);
    lm::RootWorld(bw, pose, back);
    float e = 0;
    for (int i = 0; i < 16; ++i) e = std::max(e, std::fabs(back[i] - mv[i]));
    Check(e < 1e-3f, "PoseFromMoved inverts RootWorld");
}

// --- a synthetic runtime container (the layout CExportedEntity holds) ---

struct Var {
    uint32_t hash;
    uint8_t type;
    std::vector<uint8_t> data;  // inline types: 4 bytes value; others: the bytes stored at base + value
};
struct SNode {
    uint32_t name;
    std::vector<Var> vars;
    std::vector<SNode> kids;
};

struct Image {
    std::vector<uint8_t> buf;
    size_t root_node = 0;
};

size_t Put(std::vector<uint8_t>* b, const void* p, size_t n, size_t align = 4) {
    while (b->size() % align) b->push_back(0);
    const size_t at = b->size();
    b->insert(b->end(), static_cast<const uint8_t*>(p), static_cast<const uint8_t*>(p) + n);
    return at;
}

// Writes `n`'s variants + children (recursively) and fills its 12-byte node record at `rec`.
void Emit(std::vector<uint8_t>* b, const SNode& n, size_t rec) {
    std::vector<Var> vars = n.vars;
    std::sort(vars.begin(), vars.end(), [](const Var& x, const Var& y) { return x.hash < y.hash; });
    std::vector<uint32_t> values;
    for (const Var& v : vars) {
        uint32_t val = 0;
        if (v.type == 1 || v.type == 2) {
            memcpy(&val, v.data.data(), 4);
        } else {
            val = static_cast<uint32_t>(Put(b, v.data.data(), v.data.size(), v.type == lm::kTypeMatrix ? 16 : 4));
        }
        values.push_back(val);
    }
    while (b->size() % 4) b->push_back(0);
    const size_t off = b->size();
    for (size_t i = 0; i < vars.size(); ++i) {
        uint8_t e[9];
        memcpy(e, &vars[i].hash, 4);
        memcpy(e + 4, &values[i], 4);
        e[8] = vars[i].type;
        b->insert(b->end(), e, e + 9);
    }
    while (b->size() % 4) b->push_back(0);
    const size_t kids = b->size();
    b->resize(b->size() + 12 * n.kids.size());
    lm::Node rn{n.name, static_cast<uint32_t>(off), static_cast<uint16_t>(vars.size()), static_cast<uint16_t>(n.kids.size())};
    memcpy(b->data() + rec, &rn, 12);
    for (size_t i = 0; i < n.kids.size(); ++i) Emit(b, n.kids[i], kids + 12 * i);
}

Image Build(const SNode& root) {
    Image im;
    im.buf.resize(16);  // offset 0 unused, as a real container's header
    im.root_node = im.buf.size();
    im.buf.resize(im.buf.size() + 12);
    Emit(&im.buf, root, im.root_node);
    return im;
}

Var U32(uint32_t h, uint32_t v) {
    Var x{h, 1, std::vector<uint8_t>(4)};
    memcpy(x.data.data(), &v, 4);
    return x;
}
Var Str(uint32_t h, const char* s) { return Var{h, lm::kTypeString, std::vector<uint8_t>(s, s + strlen(s) + 1)}; }
Var Oid(uint32_t h, uint64_t k) {
    Var x{h, lm::kTypeObjectId, std::vector<uint8_t>(8)};
    memcpy(x.data.data(), &k, 8);
    return x;
}
Var Mat(uint32_t h, const float m[16]) {
    Var x{h, lm::kTypeMatrix, std::vector<uint8_t>(64)};
    memcpy(x.data.data(), m, 64);
    return x;
}

void TestContainer() {
    const float w0[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 1, 2, 3, 1};
    SNode root{0x1234, {}, {}};
    SNode prop{0x1, {U32(lm::kClassHashProp, 0xAABBCCDD), Mat(lm::kWorldProp, w0), Oid(lm::kNodeIdProp, 0x0000000100000002ull),
                     Str(0xD31AB684, "box"), U32(0x7, 0x77)},
               {}};
    SNode part{0x2, {Oid(lm::kNodeIdProp, 0x0000000300000004ull), U32(0x9, 9)}, {}};
    part.kids.push_back(SNode{0x3, {Oid(lm::kNodeIdProp, 0x0000000500000006ull)}, {}});
    prop.kids.push_back(part);
    prop.kids.push_back(SNode{0x4, {}, {}});  // no properties at all
    SNode light{0x5, {Str(lm::kClassProp, "CLightObject"), Oid(lm::kNodeIdProp, 0)}, {}};
    root.kids.push_back(prop);
    root.kids.push_back(light);
    const Image im = Build(root);
    const uint8_t* base = im.buf.data();
    const lm::Node* r = reinterpret_cast<const lm::Node*>(base + im.root_node);
    Check(r->children == 2 && r->props == 0, "root: 2 roots, no properties");
    const lm::Node* c0 = lm::Child(base, r, 0);
    const lm::Node* c1 = lm::Child(base, r, 1);
    Check(c0 && c0->name == 0x1 && c1 && c1->name == 0x5 && !lm::Child(base, r, 2), "children at align4(variants end), 12 bytes apart");
    const uint8_t* v = lm::FindProp(base, c0, lm::kClassHashProp);
    Check(v && lm::PropValue(v) == 0xAABBCCDD && lm::PropType(v) == 1, "_class_hash inline");
    Check(lm::FindProp(base, c0, 0x7) && lm::PropValue(lm::FindProp(base, c0, 0x7)) == 0x77, "another inline uint");
    Check(!lm::FindProp(base, c0, 0xDEAD), "absent property = null");
    float* w = lm::MatrixProp(base, c0);
    Check(w && w[12] == 1 && w[13] == 2 && w[14] == 3, "world matrix by offset");
    Check(lm::StringProp(base, c0, 0xD31AB684) && strcmp(lm::StringProp(base, c0, 0xD31AB684), "box") == 0, "string by offset");
    Check(!lm::MatrixProp(base, c0, 0xD31AB684), "type mismatch = null");
    Check(lm::ObjectIdProp(base, c0) == 0x0000000100000002ull, "objectid 8 bytes by offset");
    Check(lm::StringProp(base, c1, lm::kClassProp) && strcmp(lm::StringProp(base, c1, lm::kClassProp), "CLightObject") == 0 &&
              !lm::FindProp(base, c1, lm::kClassHashProp),
          "_class string when _class_hash is missing");
    const lm::Node* empty = lm::Child(base, c0, 1);
    Check(empty && empty->props == 0 && empty->children == 0 && !lm::FindProp(base, empty, lm::kNodeIdProp), "node without properties");
    std::vector<uint64_t> ids;
    lm::CollectIds(base, c0, &ids);
    Check(ids.size() == 3 && ids[0] == 0x0000000100000002ull && ids[1] == 0x0000000300000004ull && ids[2] == 0x0000000500000006ull,
          "id walk: root, part, grandchild (depth-first)");
    ids.clear();
    lm::CollectIds(base, c1, &ids);
    Check(ids.empty(), "zero ids are skipped");
    Check(lm::CountTree(base, c0) == 4 && lm::CountTree(base, c1) == 1, "tree sizes");
    // the class hash the DLL computes for a _class string = hashlittle (the engine's HashString)
    Check(jc3mod::live_terrain_math::HashLittle("_class", 6) == lm::kClassProp &&
              jc3mod::live_terrain_math::HashLittle("_class_hash", 11) == lm::kClassHashProp &&
              jc3mod::live_terrain_math::HashLittle("world", 5) == lm::kWorldProp &&
              jc3mod::live_terrain_math::HashLittle("_object_id", 10) == lm::kNodeIdProp,
          "property hashes = hashlittle of their names");
}

void TestLoaderState() {
    lm::LoaderFlags f;
    Check(lm::StateOf(f) == lm::LoadState::kLoading, "nothing yet = loading");
    f.entity = true;
    Check(lm::StateOf(f) == lm::LoadState::kLoading, "entity, not loaded = loading");
    f.entity_loaded = true;
    f.creating = true;
    Check(lm::StateOf(f) == lm::LoadState::kLoading, "entries still being created = loading");
    f.creating = false;
    Check(lm::StateOf(f) == lm::LoadState::kLoaded, "entity loaded, nothing pending = loaded");
    f.failed = true;
    Check(lm::StateOf(f) == lm::LoadState::kFailed, "failed wins");
}

void TestErase() {
    uintptr_t v[8] = {1, 11, 2, 22, 3, 33, 4, 44};
    uintptr_t out[2];
    Check(lm::EraseAt(v, 4, 1, out) && out[0] == 2 && out[1] == 22 && v[2] == 3 && v[3] == 33 && v[4] == 4 && v[5] == 44 && v[0] == 1,
          "erase the middle: tail moves down");
    Check(lm::EraseAt(v, 3, 2, out) && out[0] == 4 && v[0] == 1 && v[2] == 3, "erase the last");
    Check(!lm::EraseAt(v, 2, 2, out), "out of range refused");
}

void TestWorlds() {
    const float local[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 2, 0, 0, 1};  // part 2 m along X in the bundle
    const float yaw90[16] = {0, 0, -1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 100, 50, 200, 1};  // X -> -Z, at (100, 50, 200)
    float out[16];
    lm::RootWorld(local, yaw90, out);
    Check(fabsf(out[12] - 100) < 1e-5f && fabsf(out[13] - 50) < 1e-5f && fabsf(out[14] - 198) < 1e-5f && out[2] == -1,
          "root world = bundle world x pose (row vectors)");
    lm::RootWorld(local, nullptr, out);
    Check(memcmp(out, local, sizeof out) == 0, "no pose = bundle world");
}

void TestTitles() {
    Check(lm::IsOwnTitle("locations/world_locations/jc3mod_island/island_props"), "jc3mod_ title is ours");
    Check(!lm::IsOwnTitle("locations/world_locations/51x49_house") && !lm::IsOwnTitle("jc3mod_island/island_props"), "vanilla / partial not ours");
    const std::string t = "locations/world_locations/jc3mod_island/island_props";
    Check(lm::TitleMatches(t, "island_props") && lm::TitleMatches(t, "jc3mod_island/island_props") && lm::TitleMatches(t, t),
          "LOCATION = title or its last part(s)");
    Check(!lm::TitleMatches(t, "props") && !lm::TitleMatches(t, "") && !lm::TitleMatches("x/island_props_b", "island_props"),
          "no partial word matches");
}

}  // namespace

int main() {
    TestGrammar();
    TestContainer();
    TestLoaderState();
    TestErase();
    TestWorlds();
    TestTitles();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "all passed", g_failed);
    return g_failed ? 1 : 0;
}
