// Offline test of the pure pieces of RL-0 / RL-1 `rl ...` (features/live_roads_math.h; docs/research/RL_roads_live.md §3.2, §3.5a):
//   - the RLP1 reader: fields, data layout (16-byte offsets, f32 / u8 arrays, n = 0 or points - 2), file CRC as hex / number / null,
//     and its refusals (each one refuses the whole file)
//   - the piece CRC (= zlib.crc32 of world + spline; a reference value from Python), CRC text
//   - the engine std::vector header, the ten CRoad arrays (PDB offsets), the far-road rule (90000 = 300 m squared)
//   - persistence: what a check of a kept road does (re-apply / none / drop), the `rl status` state, which file CRC an entry keeps
//   - the `rl` grammar
//   - Z1 (features/live_roads_cache_math.h): which road ends' terrain caches a re-curve resets, and the Z1 history replayed on a model of
//     the engine's cache (the zigzag without the rule, the road's own samples with it)
// Optional arguments: RLP1 files made offline by build/rl01/make_payloads.py from installed roads files (skipped when missing): parsed;
// in a *_revert file each piece's file_crc (Python zlib.crc32) equals our piece CRC.
// RL-6 (features/live_roads_handles_math.h): the `rl handles` grammar and its refusals, the screen layout (projection, end ghosts, near
// clipping, perspective-correct segment parameters), the hit test, the drag state machine (move / vertical / insert / extend / remove,
// terrain ray and plane fallback, 20 Hz throttle, release / cancel phases, the exact rl_edit event), the road-pick rule, the drawing.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "features/live_roads_cache_math.h"
#include "features/live_roads_handles_math.h"
#include "features/live_junctions_math.h"
#include "features/live_roads_math.h"
#include "features/live_roads_sha1.h"  // (last: Windows.h)

namespace live_roads_sha1 = jc3mod::live_roads_sha1;

namespace rm = jc3mod::live_roads_math;
namespace jm = jc3mod::live_junctions_math;
namespace am = jc3mod::live_terrain_apply_math;
namespace rc = jc3mod::live_roads_cache_math;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

std::vector<std::string> W(std::initializer_list<const char*> l) { return std::vector<std::string>(l.begin(), l.end()); }

// A small RLP1 builder: pieces described by their JSON text, the data blob laid out by Put (16-byte aligned).
struct Builder {
    std::vector<uint8_t> data;
    size_t Put(const void* p, size_t n) {
        while (data.size() % 16) data.push_back(0xee);
        const size_t at = data.size();
        data.insert(data.end(), static_cast<const uint8_t*>(p), static_cast<const uint8_t*>(p) + n);
        return at;
    }
    std::vector<uint8_t> File(const std::string& json) const {
        std::vector<uint8_t> f = {'R', 'L', 'P', '1'};
        const uint32_t n = static_cast<uint32_t>(json.size());
        f.insert(f.end(), reinterpret_cast<const uint8_t*>(&n), reinterpret_cast<const uint8_t*>(&n) + 4);
        f.insert(f.end(), json.begin(), json.end());
        f.insert(f.end(), data.begin(), data.end());
        return f;
    }
};

const float kWorld[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 100.5f, 1024.25f, -37.75f, 1};
const float kSpline[16] = {0, 0, 0, 0.5f, 10, 0, 0, 0.5f, 20, 0, 1, 0.5f, 30, 0, 0, 0.5f};

std::string WorldJson() { return "[1,0,0,0,0,1,0,0,0,0,1,0,100.5,1024.25,-37.75,1]"; }

// One piece with 4 points: banking (2 f32) and opacity (2 u8) set, the other eight empty. `extra` replaces fields by text.
std::string PieceJson(Builder* b, const char* oid, const std::string& world, const std::string& file_crc, size_t* spline_at = nullptr) {
    const size_t so = b->Put(kSpline, sizeof kSpline);
    if (spline_at) *spline_at = so;
    const float bank[2] = {0.25f, -0.125f};
    const uint8_t op[2] = {200, 17};
    const size_t bo = b->Put(bank, sizeof bank), oo = b->Put(op, sizeof op), eo = b->Put(nullptr, 0);
    std::string a = "{";
    for (int i = 0; i < rm::kArrayCount; ++i) {
        const std::string n = rm::kArrays[i].name;
        const size_t off = n == "banking" ? bo : n == "opacity" ? oo : eo;
        const int cnt = n == "banking" || n == "opacity" ? 2 : 0;
        a += (i ? "," : "") + std::string("\"") + n + "\":{\"offset\":" + std::to_string(off) + ",\"n\":" + std::to_string(cnt) + "}";
    }
    a += "}";
    return std::string("{\"oid\":\"") + oid + "\",\"name\":\"test road 0\",\"loc\":\"jc3mod_test_roads\",\"world\":" + world +
           ",\"spline\":{\"offset\":" + std::to_string(so) + ",\"n\":4},\"arrays\":" + a + ",\"fade\":[0.125,0.875],\"file_crc\":" + file_crc + "}";
}

bool Refused(const std::vector<uint8_t>& f, const char* needle) {
    rm::Pieces ps;
    std::string err;
    const bool ok = rm::ParsePieces(f, &ps, &err);
    if (!ok && !strstr(err.c_str(), needle)) printf("      (error was: %s)\n", err.c_str());
    return !ok && strstr(err.c_str(), needle);
}

// The file with one piece JSON replaced textually (`from` -> `to`).
std::vector<uint8_t> Variant(const std::string& from, const std::string& to) {
    Builder b;
    std::string j = "{\"stroke\":7,\"layer\":\"roads\",\"pieces\":[" + PieceJson(&b, "0123456789ab", WorldJson(), "\"ac462aa9\"") + "]}";
    const size_t at = j.find(from);
    if (at != std::string::npos) j.replace(at, from.size(), to);
    return b.File(j);
}

void TestParse() {
    Builder b;
    size_t so = 0;
    const std::string j = "{\"stroke\":42,\"layer\":\"roads\",\"pieces\":[" + PieceJson(&b, "0123456789ab", WorldJson(), "\"ac462aa9\"", &so) + "," +
                          PieceJson(&b, "00000000beef", WorldJson(), "null") + "]}";
    rm::Pieces ps;
    std::string err;
    Check(rm::ParsePieces(b.File(j), &ps, &err), "RLP1: a two-piece file parses");
    if (ps.pieces.size() != 2) {
        Check(false, ("RLP1: two pieces (" + err + ")").c_str());
        return;
    }
    const rm::Piece& p = ps.pieces[0];
    Check(ps.stroke == 42 && ps.layer == "roads", "RLP1: stroke and layer");
    Check(p.oid == 0x0123456789abull && p.oid_text == "0123456789ab" && p.name == "test road 0" && p.loc == "jc3mod_test_roads", "RLP1: oid, name, loc");
    Check(memcmp(p.world, kWorld, sizeof kWorld) == 0, "RLP1: world, 16 floats exactly");
    Check(p.Points() == 4 && memcmp(p.spline.data(), kSpline, sizeof kSpline) == 0, "RLP1: spline, 4 points bitwise (x, y, z, w)");
    Check(so % 16 == 0, "RLP1 test builder: offsets 16-byte aligned");
    Check(p.ArrayN(0) == 2 && p.arrays[0].size() == 8 && p.ArrayN(5) == 2 && p.arrays[5].size() == 2 && p.arrays[5][0] == 200 &&
              p.arrays[5][1] == 17, "RLP1: banking 2 x f32, opacity 2 x u8");
    float bank[2];
    memcpy(bank, p.arrays[0].data(), 8);
    Check(bank[0] == 0.25f && bank[1] == -0.125f, "RLP1: banking values");
    bool empty = true;
    for (int i = 0; i < rm::kArrayCount; ++i)
        if (i != 0 && i != 5) empty &= p.arrays[i].empty();
    Check(empty, "RLP1: n 0 arrays are empty (the vanilla default)");
    Check(p.fade[0] == 0.125f && p.fade[1] == 0.875f, "RLP1: fade [low, high]");
    Check(p.has_file_crc && p.file_crc == 0xac462aa9u, "RLP1: file_crc as a hex string");
    Check(!ps.pieces[1].has_file_crc && ps.pieces[1].oid == 0xbeefull, "RLP1: file_crc null = the file has no such object");
    Check(rm::PieceCrc(p) == 0xac462aa9u, "piece CRC = zlib.crc32(world + spline) (Python reference 0xac462aa9)");

    // a number for file_crc, a missing stroke / layer, an empty piece list
    rm::Pieces q;
    Check(rm::ParsePieces(Variant("\"file_crc\":\"ac462aa9\"", "\"file_crc\":2890279593"), &q, &err) && q.pieces[0].file_crc == 0xac462aa9u,
          "RLP1: file_crc as a number (zlib.crc32)");
    Check(rm::ParsePieces(Variant("\"stroke\":7,\"layer\":\"roads\",", ""), &q, &err) && q.stroke == 0 && q.layer.empty(),
          "RLP1: stroke / layer optional");
    Builder e;
    Check(rm::ParsePieces(e.File("{\"stroke\":1,\"pieces\":[]}"), &q, &err) && q.pieces.empty(), "RLP1: no pieces is a valid (empty) edit");
    // fewer than 4 points parse (bad_points is the apply's refusal, per piece)
    Builder c;
    const size_t s3 = c.Put(kSpline, 48);
    std::string arr = "{";
    for (int i = 0; i < rm::kArrayCount; ++i) arr += (i ? "," : "") + std::string("\"") + rm::kArrays[i].name + "\":{\"offset\":0,\"n\":0}";
    arr += "}";
    Check(rm::ParsePieces(c.File("{\"pieces\":[{\"oid\":\"1\",\"world\":" + WorldJson() + ",\"spline\":{\"offset\":" + std::to_string(s3) +
                                 ",\"n\":3},\"arrays\":" + arr + ",\"fade\":[0,1],\"file_crc\":null}]}"),
                          &q, &err) &&
              q.pieces[0].Points() == 3,
          "RLP1: a 3-point piece parses (refused per piece at apply: bad_points)");
    // a 16-digit full key (user-data word set)
    Check(rm::ParsePieces(Variant("0123456789ab", "00010123456789ab"), &q, &err) && q.pieces[0].oid == 0x00010123456789abull,
          "RLP1: a 16-hex full object-map key");
}

void TestRefusals() {
    std::vector<uint8_t> f = Variant("", "");
    f[0] = 'X';
    Check(Refused(f, "magic"), "refused: magic");
    f = Variant("", "");
    f[4] = 0xff, f[5] = 0xff;
    Check(Refused(f, "json_len"), "refused: json_len past the end");
    Builder b;
    Check(Refused(b.File("[1,2]"), "not a JSON object"), "refused: header not an object");
    Check(Refused(b.File("{\"pieces\":[1"), "JSON"), "refused: broken JSON");
    Check(Refused(b.File("{\"stroke\":1}"), "pieces missing"), "refused: pieces missing");
    Check(Refused(Variant("\"stroke\":7", "\"stroke\":7.5"), "stroke"), "refused: stroke not an integer");
    Check(Refused(Variant("0123456789ab", "xyz"), "oid"), "refused: oid not hex");
    Check(Refused(Variant("0123456789ab", "loc:0123456789ab"), "oid"), "refused: oid with a location part");
    Check(Refused(Variant("0123456789ab", "0123456789abcdef0"), "oid"), "refused: oid with 17 digits");
    Check(Refused(Variant(WorldJson(), "[1,0,0,0]"), "world"), "refused: world not 16 numbers");
    Check(Refused(Variant("100.5,1024.25", "1e39,1024.25"), "world"), "refused: world not finite / not a float");
    Check(Refused(Variant("\"spline\":{\"offset\":", "\"spline\":{\"offset\":4,\"x\":"), "aligned"), "refused: spline offset not 16-byte aligned");
    Check(Refused(Variant("\"n\":4}", "\"n\":400}"), "past the end"), "refused: spline past the end of the data");
    Check(Refused(Variant("\"arrays\":{", "\"arrays\":{\"bogus\":{\"offset\":0,\"n\":0},"), "unknown array"), "refused: unknown array name");
    Check(Refused(Variant("\"arrays\":{", "\"arrays\":{\"layer2\":{\"offset\":0,\"n\":0},"), "twice"), "refused: array twice");
    Check(Refused(Variant("\"banking\":{\"offset\":", "\"bankinx\":{\"offset\":"), "unknown array"), "refused: a misspelt array");
    // banking with 3 values for 4 points (must be 0 or 2)
    {
        Builder c;
        const std::string j = "{\"pieces\":[" + PieceJson(&c, "0123456789ab", WorldJson(), "null") + "]}";
        std::string k = j;
        const size_t at = k.find("\"banking\":{\"offset\":");
        const size_t n_at = k.find("\"n\":2", at);
        k.replace(n_at, 5, "\"n\":3");
        Check(Refused(c.File(k), "0 or points - 2"), "refused: an array with n != 0 and != points - 2");
    }
    {  // only nine arrays
        Builder c;
        std::string j = "{\"pieces\":[" + PieceJson(&c, "0123456789ab", WorldJson(), "null") + "]}";
        const size_t at = j.find(",\"width_scale\"");
        const size_t end = j.find('}', at) + 1;
        j.erase(at, end - at);
        Check(Refused(c.File(j), "width_scale missing"), "refused: one of the ten arrays missing");
    }
    {  // a non-finite spline value
        Builder c;
        float bad[16];
        memcpy(bad, kSpline, sizeof bad);
        bad[5] = NAN;
        const size_t so = c.Put(bad, sizeof bad);
        std::string arr = "{";
        for (int i = 0; i < rm::kArrayCount; ++i) arr += (i ? "," : "") + std::string("\"") + rm::kArrays[i].name + "\":{\"offset\":0,\"n\":0}";
        arr += "}";
        Check(Refused(c.File("{\"pieces\":[{\"oid\":\"1\",\"world\":" + WorldJson() + ",\"spline\":{\"offset\":" + std::to_string(so) +
                             ",\"n\":4},\"arrays\":" + arr + ",\"fade\":[0,1],\"file_crc\":null}]}"),
                      "not finite"),
              "refused: a spline value that is not finite");
    }
    Check(Refused(Variant("\"fade\":[0.125,0.875]", "\"fade\":[0.125]"), "fade"), "refused: fade not two numbers");
    Check(Refused(Variant(",\"file_crc\":\"ac462aa9\"", ""), "file_crc missing"), "refused: file_crc missing");
    Check(Refused(Variant("\"ac462aa9\"", "\"nothex!\""), "file_crc"), "refused: file_crc not a CRC");
    {  // the same oid twice in one file
        Builder c;
        const std::string j = "{\"pieces\":[" + PieceJson(&c, "0123456789ab", WorldJson(), "null") + "," +
                              PieceJson(&c, "0123456789AB", WorldJson(), "null") + "]}";
        Check(Refused(c.File(j), "twice"), "refused: the same oid twice");
    }
}

void TestEngineBits() {
    Check(sizeof(rm::EngineVec) == 0x20, "engine std::vector header is 0x20 bytes (final PDB _Vector_val)");
    const rm::EngineVec e = rm::VecOver(nullptr, 0);
    Check(!e.first && !e.last && !e.end && !e.alval, "engine vector over nothing = all null (operator= clears)");
    const float v[3] = {1, 2, 3};
    const rm::EngineVec f = rm::VecOver(v, sizeof v);
    Check(f.first == v && f.last == v + 3 && f.end == v + 3, "engine vector over a buffer: first / last / end");
    Check(!strcmp(rm::kArrays[0].name, "banking") && rm::kArrays[0].road_offset == 0xa0 && !strcmp(rm::kArrays[9].name, "width_scale") &&
              rm::kArrays[9].road_offset == 0x1c0, "CRoad arrays: banking +0xa0 .. width_scale +0x1c0 (final PDB)");
    bool step = true;
    for (int i = 1; i < rm::kArrayCount; ++i) step &= rm::kArrays[i].road_offset == rm::kArrays[i - 1].road_offset + 0x20;
    Check(step, "CRoad arrays: ten 0x20-byte vectors in a row");
    Check(rm::kArrays[5].elem == 1 && rm::kArrays[8].elem == 1 && rm::kArrays[0].elem == 4, "opacity / texture_index are u8, the rest f32");
    Check(rm::ArrayIndex("normal_intensity") == 4 && rm::ArrayIndex("nope") == -1, "array index by contract name");
    Check(!rm::NeedsForcedRegen(false, 1e9f), "far rule: no mesh yet = the engine generates it (not forced)");
    Check(!rm::NeedsForcedRegen(true, 90000.0f) && !rm::NeedsForcedRegen(true, 0.0f), "far rule: meshed within 300 m = regenerated by the engine");
    Check(rm::NeedsForcedRegen(true, 90000.5f), "far rule: meshed from beyond 300 m = forced (+0x1c := 0)");
    Check(rm::CrcHex(0xac462aa9u) == "ac462aa9" && rm::CrcHex(0x1u) == "00000001", "CRC text: 8 lowercase hex digits");
    const float w2[16] = {0};
    Check(rm::PieceCrc(w2, kSpline, 0) == jc3mod::live_terrain_math::Crc32(0, w2, 64), "piece CRC of 0 points = CRC of the matrix");
}

void TestPersistence() {
    using A = rm::Act;
    const uint32_t file = 0x1111, kept = 0x2222, other = 0x3333;
    // a fresh instance (streamed in again, or kept for its stream-in)
    Check(rm::Classify(file, true, file, kept, true) == A::kReapply, "stream-in with the base file: re-apply");
    Check(rm::Classify(file, true, file, file, true) == A::kReapply, "stream-in, edit = file CRC (arrays / fade only): re-apply anyway");
    Check(rm::Classify(kept, true, file, kept, true) == A::kSynced, "stream-in holding the edit (a new file has it): synced, drop the entry");
    Check(rm::Classify(other, true, file, kept, true) == A::kDrop, "stream-in with another file: drop (the file wins)");
    Check(rm::Classify(other, false, 0, kept, true) == A::kReapply, "stream-in, no base known: re-apply (that file is the base now)");
    // the same instance it was applied to
    Check(rm::Classify(kept, true, file, kept, false) == A::kNone, "same instance holding the edit: none");
    Check(rm::Classify(file, true, file, kept, false) == A::kReapply, "same instance back on its base: re-apply");
    Check(rm::Classify(other, true, file, kept, false) == A::kDrop, "same instance rewritten by someone else: drop");
    Check(rm::Classify(other, false, 0, kept, false) == A::kDrop, "same instance, no base, rewritten: drop");
    // rl status
    Check(!strcmp(rm::StatusState(false, true, 0, kept, true, file), "unloaded"), "status: not loaded = unloaded");
    Check(!strcmp(rm::StatusState(true, true, kept, kept, true, file), "live"), "status: shows the kept edit = live");
    Check(!strcmp(rm::StatusState(true, true, file, kept, true, file), "synced"), "status: shows its file (re-apply due) = synced");
    Check(!strcmp(rm::StatusState(true, true, kept, kept, true, kept), "synced"), "status: the edit equals the file = synced");
    Check(!strcmp(rm::StatusState(true, false, other, 0, false, 0), "synced"), "status: nothing kept = synced");
    // which file CRC an entry keeps
    uint32_t b = 0;
    Check(rm::FileBase(true, 0xa, true, 0xb, true, 0xc, &b) && b == 0xa, "file base: the piece's file CRC wins (the installed file now)");
    Check(rm::FileBase(false, 0, true, 0xb, true, 0xc, &b) && b == 0xb, "file base: else the entry's");
    Check(rm::FileBase(false, 0, false, 0, true, 0xc, &b) && b == 0xc, "file base: else the loaded object's CRC before the first apply");
    Check(!rm::FileBase(false, 0, false, 0, false, 0xc, &b), "file base: none for an object that is not loaded");
    // review #4: the settle installs the edit, later the files go back to the original. The entry is what WatchOne keeps (has_file,
    // file, kept CRC), run through rm::Watch as WatchOne does; a drop (kSynced / kDrop) erases it.
    {
        const uint32_t f0 = 0xf0f0f0f0u, k1 = 0x0c010c01u;  // the file the edit was made on / the edit (the settle's F1 has the same CRC)
        struct Entry {
            bool has_file;
            uint32_t file, kept;
        } e{};
        bool kept_alive = rm::FileBase(true, f0, false, 0, true, f0, &e.file);  // rl set on the loaded road: the piece names F0
        e.has_file = kept_alive, e.kept = k1;
        Check(kept_alive && rm::Watch(k1, &e.has_file, &e.file, e.kept, false) == A::kNone && e.file == f0,
              "#4 step 1: live edit K1 on F0, the same instance: nothing to do, the entry keeps F0");
        const A at_settle = rm::Watch(k1, &e.has_file, &e.file, e.kept, true);  // the settle installed F1 = K1, the location reloaded
        Check(at_settle == A::kSynced, "#4 step 2: the reload's new instance holds K1 (its file has the edit): synced, the entry is dropped");
        kept_alive = at_settle != A::kSynced && at_settle != A::kDrop;
        Check(!kept_alive, "#4 step 3: files back to F0 (undo while live is off, Play): no entry left, so F0's stream-in re-applies nothing");
        Check(rm::Classify(f0, true, f0, k1, true) == A::kReapply,
              "#4 why: an entry left with file F0 would re-apply K1 on that stream-in (a road neither editor nor files have)");
        Entry u{false, 0, k1};  // the same with the road out of range at the settle: kept for its stream-in, file F0 from the piece
        u.has_file = rm::FileBase(true, f0, false, 0, false, 0, &u.file);
        Check(rm::Watch(k1, &u.has_file, &u.file, u.kept, true) == A::kSynced, "#4 unloaded at the settle: it streams in from F1 = K1: synced");
        Entry n{false, 0, k1};  // no file CRC known: the first file it meets becomes the base, and the edit stays
        Check(rm::Watch(0x5555u, &n.has_file, &n.file, n.kept, true) == A::kReapply && n.has_file && n.file == 0x5555u,
              "no base known: re-apply on the first file met, which becomes the base");
        Check(rm::Watch(k1, &n.has_file, &n.file, n.kept, false) == A::kNone && rm::Watch(0x5555u, &n.has_file, &n.file, n.kept, true) ==
                  A::kReapply, "  then the same instance holds the edit (none), and that file streamed in again re-applies it");
    }
}

void TestGrammar() {
    rm::Request r;
    std::string err;
    Check(rm::ParseCommand(W({"rl", "probe", "0123456789ab"}), &r, &err) && r.cmd == rm::Cmd::kProbe && r.oids.size() == 1 &&
              r.oids[0].second == 0x0123456789abull && r.oids[0].first == "0123456789ab", "rl probe OID");
    Check(!rm::ParseCommand(W({"rl", "probe"}), &r, &err) && !rm::ParseCommand(W({"rl", "probe", "zz"}), &r, &err) &&
              !rm::ParseCommand(W({"rl", "probe", "loc:0123"}), &r, &err), "rl probe: refused without / with a bad OID");
    Check(rm::ParseCommand(W({"rl", "list"}), &r, &err) && r.cmd == rm::Cmd::kList && r.radius == 500, "rl list (500 m)");
    Check(rm::ParseCommand(W({"rl", "list", "2500"}), &r, &err) && r.radius == 2500, "rl list RADIUS");
    Check(!rm::ParseCommand(W({"rl", "list", "0"}), &r, &err) && !rm::ParseCommand(W({"rl", "list", "x"}), &r, &err), "rl list: bad radius");
    Check(rm::ParseCommand(W({"rl", "set", "build\\rl01\\islet", "move.rlp1"}), &r, &err) && r.cmd == rm::Cmd::kSet &&
              r.path == "build\\rl01\\islet move.rlp1", "rl set PATH with a space");
    Check(rm::ParseCommand(W({"rl", "set", "\"C:\\a b\\c.rlp1\""}), &r, &err) && r.path == "C:\\a b\\c.rlp1", "rl set \"PATH\" (quotes stripped)");
    Check(!rm::ParseCommand(W({"rl", "set"}), &r, &err), "rl set: refused without a path");
    Check(rm::ParseCommand(W({"rl", "status"}), &r, &err) && r.cmd == rm::Cmd::kStatus && r.oids.empty(), "rl status (all kept)");
    Check(rm::ParseCommand(W({"rl", "status", "1", "00010123456789ab"}), &r, &err) && r.oids.size() == 2 &&
              r.oids[1].second == 0x00010123456789abull, "rl status OID OID (12 and 16 hex)");
    Check(!rm::ParseCommand(W({"rl", "status", "1", "q"}), &r, &err), "rl status: a bad OID");
    Check(rm::ParseCommand(W({"rl", "forget", "all"}), &r, &err) && r.cmd == rm::Cmd::kForget && r.all, "rl forget all");
    Check(rm::ParseCommand(W({"rl", "forget", "abc"}), &r, &err) && !r.all && r.oids[0].second == 0xabc, "rl forget OID");
    Check(!rm::ParseCommand(W({"rl", "forget"}), &r, &err), "rl forget: refused without an argument");
    Check(rm::ParseCommand(W({"rl", "persist", "list"}), &r, &err) && r.cmd == rm::Cmd::kPersistList, "rl persist list");
    Check(!rm::ParseCommand(W({"rl", "persist", "clear"}), &r, &err), "rl persist: only list (forget all clears)");
    Check(!rm::ParseCommand(W({"rl"}), &r, &err) && !rm::ParseCommand(W({"rl", "move"}), &r, &err) &&
              !rm::ParseCommand(W({"lt", "probe", "1"}), &r, &err), "unknown / other commands refused");
}

// A payload of build/rl01/make_payloads.py (pieces read from an installed roads .nl): parses. In a *_revert file every piece is the
// file's own, so its file_crc (Python: zlib.crc32 of the .blo's world + spline bytes) must equal our piece CRC of the parsed values
// (also proves the JSON world floats round-trip exactly); an edited file's pieces differ from their file CRC.
void TestGeneratedFile(const char* path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        printf("skip  generated payload %s (not there: run build/rl01/make_payloads.py)\n", path);
        return;
    }
    std::vector<uint8_t> f((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    rm::Pieces ps;
    jm::Junctions js;  // RL-9: build/rl9/make_jn.py files carry junction entries (back*.rlp1 = the installed state)
    std::string err;
    const bool ok = rm::ParsePieces(f, &ps, &err) && jm::ParseJunctions(f, &js, &err);
    if (!ok) printf("      (error: %s)\n", err.c_str());
    const std::string name = std::string(path).substr(std::string(path).find_last_of("/\\") + 1);
    Check(ok && (!ps.pieces.empty() || !js.items.empty()), (name + ": parses").c_str());
    const bool revert = name.find("_revert.") != std::string::npos || name.rfind("back", 0) == 0 || name.rfind("show", 0) == 0;  // installed state
    bool crcs = ok;
    for (const rm::Piece& p : ps.pieces) crcs &= p.has_file_crc && (p.file_crc == rm::PieceCrc(p)) == revert;
    Check(crcs, (name + (revert ? ": file_crc == piece CRC (Python zlib.crc32 of the .blo == ours)" : ": edited pieces differ from their file CRC")).c_str());
    if (!js.items.empty()) {
        bool jcrcs = ok;
        for (const jm::Junction& q : js.items) jcrcs &= q.has_file_crc && (!q.show || (q.Crc() == q.file_crc) == revert);
        Check(jcrcs, (name + (revert ? ": junction file_crc == junction CRC (Python zlib.crc32 == ours)" : ": edited junctions differ from their file CRC")).c_str());
    }
}

// --- RL-9 live junctions (features/live_junctions_math.h) ---------------------------------------------------------------------------

const float kJWorld[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 100.5f, 1030.25f, -200.75f, 1};
const float kJPal[24] = {1, 0, 0, 0.5f, 0, 1, 0, 0, 0, 0, 1, -4, 0.9961947f, 0, 0.0871557f, 1.25f, 0, 1, 0, 0.1f, -0.0871557f, 0, 0.9961947f, -8};

// An RLP1 file: header JSON + data blobs (each 16-byte aligned, offsets from the first byte after the JSON).
std::vector<uint8_t> JRlp1(const std::string& json, const std::vector<std::vector<uint8_t>>& blobs) {
    std::vector<uint8_t> f = {'R', 'L', 'P', '1', 0, 0, 0, 0};
    const uint32_t jl = static_cast<uint32_t>(json.size());
    memcpy(f.data() + 4, &jl, 4);
    f.insert(f.end(), json.begin(), json.end());
    for (const auto& b : blobs) {
        f.insert(f.end(), b.begin(), b.end());
        while ((f.size() - 8 - jl) % 16) f.push_back(0);
    }
    return f;
}

std::vector<uint8_t> JBytes(const float* v, size_t n) {
    std::vector<uint8_t> b(n * 4);
    memcpy(b.data(), v, b.size());
    return b;
}

std::string JWorldJson() {
    std::string s = "[";
    char b[32];
    for (int i = 0; i < 16; ++i) {
        snprintf(b, sizeof b, "%s%.9g", i ? "," : "", static_cast<double>(kJWorld[i]));
        s += b;
    }
    return s + "]";
}

std::string JEntry(const std::string& oid, const std::string& extra) {
    return "{\"oid\":\"" + oid + "\",\"name\":\"eu.junction3\",\"loc\":\"locations/world_locations/jc3mod_europe65/island_roads_c03_08\"," +
           "\"model\":\"junction_t_12_12_001\"," + extra + "}";
}

void TestJunctionCrc() {
    Check(jm::JunctionCrc(kJWorld, kJPal, 2) == 0x01ace989u, "junction CRC = zlib.crc32(world f32 + palette f32) (Python 0x01ace989)");
    jm::Junction q;
    memcpy(q.world, kJWorld, sizeof q.world);
    q.palette.assign(kJPal, kJPal + 24);
    Check(q.Bones() == 2 && q.Crc() == 0x01ace989u, "Junction::Crc / Bones");
    Check(jm::JunctionCrc(kJWorld, kJPal, 1) != jm::JunctionCrc(kJWorld, kJPal, 2), "the bone count is part of the CRC");
}

void TestJunctionSchedule() {
    Check(jm::WriteBuffer(1000) == 0 && jm::WriteBuffer(1001) == 1, "frame F writes buffer F & 1");
    Check(!jm::SecondDue(1000, 1000) && jm::SecondDue(1000, 1001) && !jm::SecondDue(1000, 1002) && jm::SecondDue(1000, 1003),
          "second buffer only in a frame of the other parity");
    Check(jm::SecondDue(0xffffffffu, 0u), "frame counter wrap");
    // the two writes cover both buffers, and never the one the draw thread reads in that frame ((frame - 1) & 1)
    const uint32_t f = 77, g = 78;
    Check(jm::WriteBuffer(f) != jm::WriteBuffer(g) && jm::WriteBuffer(f) != static_cast<int>((f - 1) & 1) &&
              jm::WriteBuffer(g) != static_cast<int>((g - 1) & 1),
          "first + second write: both buffers, each outside the drawn frame's buffer");
}

void TestJunctionFile() {
    jm::Junctions js;
    std::string err;
    const std::string pal = "\"palette\":{\"offset\":0,\"n\":2}";
    const std::string good = "{\"stroke\":7,\"layer\":\"l1\",\"pieces\":[],\"junctions\":[" +
                             JEntry("0123456789ab", "\"show\":true,\"world\":" + JWorldJson() + "," + pal + ",\"file_crc\":\"deadbeef\"") + "," +
                             JEntry("0000000000ff", "\"show\":false,\"file_crc\":null") + "]}";
    Check(jm::ParseJunctions(JRlp1(good, {JBytes(kJPal, 24)}), &js, &err) && js.stroke == 7 && js.items.size() == 2, "two junctions read");
    if (js.items.size() == 2) {
        const jm::Junction& a = js.items[0];
        Check(a.oid == 0x0123456789abull && a.show && a.Bones() == 2 && a.Crc() == 0x01ace989u && a.has_file_crc && a.file_crc == 0xdeadbeefu &&
                  a.model == "junction_t_12_12_001",
              "pose entry: oid, bones, CRC of the read values, file CRC, model");
        Check(!js.items[1].show && js.items[1].palette.empty() && !js.items[1].has_file_crc, "hide entry: no pose needed, file_crc null");
    }
    Check(jm::ParseJunctions(JRlp1("{\"stroke\":1,\"pieces\":[]}", {}), &js, &err) && js.items.empty(), "an RLP1 file without junctions: none");
    auto bad = [&](const std::string& json, const std::vector<std::vector<uint8_t>>& blobs, const char* what) {
        jm::Junctions t;
        std::string e;
        Check(!jm::ParseJunctions(JRlp1(json, blobs), &t, &e) && !e.empty(), what);
    };
    auto one = [&](const std::string& extra) { return "{\"pieces\":[],\"junctions\":[" + JEntry("0123456789ab", extra) + "]}"; };
    const std::string w = "\"world\":" + JWorldJson() + ",";
    bad("{\"pieces\":[],\"junctions\":[" + JEntry("0123456789ab", "\"show\":false,\"file_crc\":null") + "," +
            JEntry("0123456789ab", "\"show\":false,\"file_crc\":null") + "]}", {}, "the same oid twice refused");
    bad(one(w + "\"palette\":{\"offset\":0,\"n\":0},\"file_crc\":null"), {JBytes(kJPal, 24)}, "0 bones refused");
    bad(one(w + "\"palette\":{\"offset\":0,\"n\":65},\"file_crc\":null"), {std::vector<uint8_t>(65 * 48)}, "65 bones refused");
    bad(one(w + "\"palette\":{\"offset\":8,\"n\":1},\"file_crc\":null"), {JBytes(kJPal, 24)}, "unaligned palette offset refused");
    bad(one(w + "\"palette\":{\"offset\":0,\"n\":3},\"file_crc\":null"), {JBytes(kJPal, 24)}, "palette past the data refused");
    float nan_pal[24];
    memcpy(nan_pal, kJPal, sizeof nan_pal);
    nan_pal[5] = std::nanf("");
    bad(one(w + "\"palette\":{\"offset\":0,\"n\":2},\"file_crc\":null"), {JBytes(nan_pal, 24)}, "a non-finite bone value refused");
    bad(one("\"palette\":{\"offset\":0,\"n\":2},\"file_crc\":null"), {JBytes(kJPal, 24)}, "a pose without world refused");
    bad(one(w + "\"palette\":{\"offset\":0,\"n\":2}"), {JBytes(kJPal, 24)}, "file_crc missing refused");
    bad(one("\"show\":1,\"file_crc\":null"), {}, "show not a boolean refused");
    bad(one("\"show\":false,\"file_crc\":\"xyz\""), {}, "a bad file CRC refused");
    bad("{\"pieces\":[],\"junctions\":[{\"oid\":\"zz\",\"show\":false,\"file_crc\":null}]}", {}, "a bad oid refused");
    bad("{\"pieces\":[],\"junctions\":{}}", {}, "junctions not an array refused");
    std::vector<uint8_t> f = JRlp1(good, {JBytes(kJPal, 24)});
    f[0] = 'X';
    Check(!jm::ParseJunctions(f, &js, &err), "magic checked");
}

void TestJunctionKeep() {
    using K = jc3mod::kept_rule::Keep;
    const uint32_t file = 0x1111, kept = 0x2222, other = 0x3333;
    // pose edits
    Check(jm::Classify(true, kept, true, file, file, false, true) == K::kReapply, "pose: stream-in of the file it was made on -> re-apply");
    Check(jm::Classify(true, kept, true, file, kept, false, true) == K::kSynced, "pose: stream-in holding the edit -> synced (dropped)");
    Check(jm::Classify(true, kept, true, file, other, false, true) == K::kDrop, "pose: stream-in of another file -> dropped");
    Check(jm::Classify(true, kept, false, 0, other, false, true) == K::kReapply, "pose: no file known yet -> re-apply");
    Check(jm::Classify(true, kept, true, file, kept, false, false) == K::kNone, "pose: same instance holding the edit -> nothing");
    Check(jm::Classify(true, kept, true, file, file, false, false) == K::kReapply, "pose: same instance reset to the file -> re-apply");
    // hide edits: the pose stays the file's (kept = file), the model hidden
    Check(jm::Classify(false, file, true, file, file, false, true) == K::kReapply, "hide: stream-in shown with the file pose -> hide again");
    Check(jm::Classify(false, file, true, file, file, true, false) == K::kNone, "hide: same instance still hidden -> nothing");
    Check(jm::Classify(false, file, true, file, other, false, true) == K::kDrop, "hide: another file -> dropped");
}

// One piece file, both kinds: the pieces' reader ignores "junctions", the junctions' reader the pieces; both read the header through
// rm::Rlp1Body (one reader).
void TestJunctionWithPieces() {
    std::vector<uint8_t> f = {'R', 'L', 'P', '1', 0, 0, 0, 0};
    const std::string json = "{\"stroke\":9,\"layer\":\"l\",\"pieces\":[],\"junctions\":[" +
                             JEntry("0123456789ab", "\"show\":false,\"file_crc\":\"01ace989\"") + "]}";
    const uint32_t jl = static_cast<uint32_t>(json.size());
    memcpy(f.data() + 4, &jl, 4);
    f.insert(f.end(), json.begin(), json.end());
    rm::Pieces ps;
    jm::Junctions js;
    std::string err;
    Check(rm::ParsePieces(f, &ps, &err) && ps.pieces.empty() && ps.stroke == 9, "a piece file with junctions: its pieces read as before");
    Check(jm::ParseJunctions(f, &js, &err) && js.items.size() == 1 && js.stroke == 9 && !js.items[0].show && js.items[0].file_crc == 0x01ace989u,
          "... and its junctions");
    am::Json j;
    const uint8_t* data = nullptr;
    uint64_t blob = 0;
    Check(rm::Rlp1Body(f, &j, &data, &blob, &err) && blob == 0 && data == f.data() + f.size() && j.Get("junctions") != nullptr,
          "Rlp1Body: the header JSON and the data after it");
    f[1] = 'X';
    Check(!rm::ParsePieces(f, &ps, &err) && !jm::ParseJunctions(f, &js, &err), "both readers refuse a bad magic (the same header check)");
}

// --- RL-6 road handles (features/live_roads_handles_math.h) ----------------------------------------------------------------------
namespace rh = jc3mod::live_roads_handles_math;
namespace gz = jc3mod::gizmo;

bool Near(float a, float b, float eps) { return std::fabs(a - b) <= eps; }

// Camera at (0, 10, 50) looking along -Z (identity rotation), 60 deg vertical FOV, 1920 x 1080.
gz::View TestView() {
    gz::View v{};
    const float m[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 10, 50, 1};
    memcpy(v.xf, m, sizeof m);
    v.fov_v = 1.0471976f, v.aspect = 1920.0f / 1080.0f, v.w = 1920, v.h = 1080;
    return v;
}

rh::Road TestRoad() {
    rh::HRequest r;
    std::string err;
    rh::ParseHandles(W({"rl", "handles", "road_1", "-10", "0", "0", "0", "0", "-10", "10", "0", "-20", "flags=j-x", "label=Main", "road"}), &r, &err);
    return r.road;
}

void TestHandlesGrammar() {
    rh::HRequest r;
    std::string err;
    Check(rh::ParseHandles(W({"rl", "handles", "road_1", "-10", "0", "0", "0", "0", "-10", "10", "0", "-20", "flags=j-x", "label=Main", "road"}), &r, &err) &&
              r.cmd == rh::HCmd::kSet && r.road.id == "road_1" && r.road.pts.size() == 3 && r.road.pts[0].flag == 'j' && r.road.pts[2].flag == 'x' &&
              r.road.label == "Main road" && Near(r.road.pts[2].p[2], -20, 0) && !r.road.closed,
          "handles: set ROAD 3 points, flags, label (rest of the line)");
    Check(rh::ParseHandles(W({"rl", "handles", "loop", "0", "0", "0", "1", "0", "0", "1", "0", "1", "closed=1"}), &r, &err) && r.road.closed &&
              r.road.pts[1].flag == '-',
          "handles: closed=1, flags default plain");
    const std::vector<std::vector<std::string>> bad = {
        W({"rl", "handles", "r", "1", "2"}),                                // not X Y Z
        W({"rl", "handles", "r", "1", "2", "3"}),                           // one point
        W({"rl", "handles", "r", "1", "2", "3", "4", "5", "x6"}),           // not a number
        W({"rl", "handles", "r", "0", "0", "0", "1", "0", "0", "flags=j"}),  // flags length
        W({"rl", "handles", "r", "0", "0", "0", "1", "0", "0", "flags=jq"}),  // unknown flag
        W({"rl", "handles", "r", "0", "0", "0", "1", "0", "0", "colour=1"}),  // unknown option
        W({"rl", "handles", "r", "0", "0", "0", "1", "0", "0", "closed=1"}),  // closed with two points
        W({"rl", "handles", "a\"b", "0", "0", "0", "1", "0", "0"}),          // quote in the id
        W({"rl", "handles"}),
        W({"rl", "handles", "get", "x"}),
        W({"rl", "handles", "hit", "1"}),
        W({"rl", "handles", "drag", "point", "1"}),             // a point needs a motion
        W({"rl", "handles", "drag", "ghost", "middle"}),
        W({"rl", "handles", "drag", "point", "1", "5", "5", "steps=0"}),
        W({"rl", "handles", "drag", "remove", "1", "4", "4"}),  // remove = a click
        W({"rl", "handles", "drag", "1", "2", "3"}),            // pixel drag needs X Y DX DY
        W({"rl", "handles", "drag", "point", "1", "5", "5", "road=a\"b"}),
    };
    bool all = true;
    for (const auto& b : bad) all &= !rh::ParseHandles(b, &r, &err);
    Check(all, "handles: 17 bad lines refused");
    Check(rh::ParseHandles(W({"rl", "handles", "clear"}), &r, &err) && r.cmd == rh::HCmd::kClear && r.id.empty() &&
              rh::ParseHandles(W({"rl", "handles", "clear", "road_1"}), &r, &err) && r.id == "road_1" &&
              rh::ParseHandles(W({"rl", "handles", "get"}), &r, &err) && r.cmd == rh::HCmd::kGet &&
              rh::ParseHandles(W({"rl", "handles", "cancel"}), &r, &err) && r.cmd == rh::HCmd::kCancel &&
              rh::ParseHandles(W({"rl", "handles", "hit"}), &r, &err) && r.cmd == rh::HCmd::kHit && !r.has_xy &&
              rh::ParseHandles(W({"rl", "handles", "hit", "100", "200", "shift"}), &r, &err) && r.has_xy && r.shift && Near(r.y, 200, 0),
          "handles: clear [ROAD], get, cancel, hit [X Y [shift]]");
    Check(rh::ParseHandles(W({"rl", "handles", "drag", "point", "1", "10", "-4", "steps=4", "alt", "hold", "road=road_1"}), &r, &err) &&
              r.target == rh::Target::kPoint && r.index == 1 && Near(r.dx, 10, 0) && Near(r.dy, -4, 0) && r.steps == 4 && r.alt && r.hold &&
              r.id == "road_1" &&
              rh::ParseHandles(W({"rl", "handles", "drag", "ghost", "start"}), &r, &err) && r.target == rh::Target::kGhost && r.at_start &&
              rh::ParseHandles(W({"rl", "handles", "drag", "insert", "0", "3", "3"}), &r, &err) && r.target == rh::Target::kInsert && r.shift &&
              rh::ParseHandles(W({"rl", "handles", "drag", "remove", "2"}), &r, &err) && r.target == rh::Target::kRemove && r.shift && r.index == 2 &&
              rh::ParseHandles(W({"rl", "handles", "drag", "640", "360", "20", "0", "shift"}), &r, &err) && r.target == rh::Target::kPixel && r.has_xy &&
              Near(r.x, 640, 0) && Near(r.dx, 20, 0) && r.shift,
          "handles: drag point / ghost / insert (Shift) / remove (Shift, no motion) / pixel");
    Check(rh::ParseHandles(W({"rl", "handles", "road_2", "1", "2", "3", "4", "5", "6", "passive=1", "snap=4", "label=B"}), &r, &err) && r.road.passive && Near(r.road.snap_m, 4, 0) && r.road.label == "B",
          "handles: passive=1 snap=M");
    Check(!rh::ParseHandles(W({"rl", "handles", "road_2", "1", "2", "3", "4", "5", "6", "snap=-1"}), &r, &err), "handles: snap= not negative");
    Check(rh::ParseHandles(W({"rl", "handles", "warn", "road_2", "error", "1", "2", "3", "road", "refused:", "too", "steep"}), &r, &err) && r.cmd == rh::HCmd::kWarn && r.id == "road_2" && r.warn.on &&
              r.warn.error && Near(r.warn.p[2], 3, 0) && r.warn.text == "ROAD REFUSED: TOO STEEP",
          "handles: warn ROAD error X Y Z TEXT (in capitals)");
    Check(rh::ParseHandles(W({"rl", "handles", "warn", "road_2"}), &r, &err) && r.cmd == rh::HCmd::kWarn && !r.warn.on, "handles: warn ROAD clears it");
    Check(!rh::ParseHandles(W({"rl", "handles", "warn", "road_2", "nope", "1", "2", "3", "x"}), &r, &err) && !rh::ParseHandles(W({"rl", "handles", "warn", "1", "2"}), &r, &err), "handles: bad warn lines refused");
}

void TestHandlesLayout() {
    const gz::View v = TestView();
    const rh::Road road = TestRoad();
    Check(!rh::OpenEnd(road, true) && rh::OpenEnd(road, false), "handles: a junction start is not open, a problem end is");
    rh::Road loop = road;
    loop.closed = true;
    rh::Road locked = road;
    locked.pts[2].flag = 'l';
    Check(!rh::OpenEnd(loop, false) && !rh::OpenEnd(locked, false), "handles: closed lines and locked ends have no ghost");
    const rh::RoadLayout L = rh::BuildLayout(road, v);
    float x = 0, y = 0, d = 0;
    gz::ProjectPx(v, road.pts[1].p, &x, &y, &d);
    Check(L.pts.size() == 3 && L.pts[0].vis && L.pts[1].vis && L.pts[2].vis && Near(L.pts[1].x, x, 1e-3f) && Near(L.pts[1].y, y, 1e-3f) &&
              Near(L.ps, 1.0f, 1e-6f),
          "handles: points projected as gizmo_math does, px scale 1 at 1080");
    const float ex = L.ghost_px[1][0] - L.pts[2].x, ey = L.ghost_px[1][1] - L.pts[2].y;
    const float sx = L.pts[2].x - L.pts[1].x, sy = L.pts[2].y - L.pts[1].y;
    const float cross = (ex * sy - ey * sx) / (std::hypot(ex, ey) * std::hypot(sx, sy));
    Check(!L.ghost[0] && L.ghost[1] && Near(std::hypot(ex, ey), rh::kGhostPx, 1e-3f) && std::fabs(cross) < 1e-4f && ex * sx + ey * sy > 0,
          "handles: the end ghost is 38 px beyond the end along the line on screen; none at the junction start");
    // a segment from in front of the camera to behind it is clipped at the near depth; one wholly behind is skipped
    rh::SegPx g;
    const float a[3] = {0, 0, 0}, b[3] = {0, 0, 100}, c[3] = {0, 0, 60}, e[3] = {5, 0, 80};
    Check(rh::SegmentPx(v, a, b, &g) && g.t0 == 0 && g.t1 > 0.49f && g.t1 < 0.5f && Near(g.d1, rh::kNearDepth, 1e-3f) && !rh::SegmentPx(v, c, e, &g),
          "handles: segments clipped at the near depth, wholly-behind ones skipped");
    // perspective: the world parameter of a screen point on a projected segment
    const float p0[3] = {-5, 0, 40}, p1[3] = {5, 0, 20};  // depths 10 and 30
    Check(rh::SegmentPx(v, p0, p1, &g), "handles: a deep segment projects");
    const float tw = 0.3f;
    float q[3], qx = 0, qy = 0, qd = 0;
    rh::Lerp3(p0, p1, tw, q);
    gz::ProjectPx(v, q, &qx, &qy, &qd);
    float s = 0;
    rh::DistSeg(qx, qy, g.px, &s);
    Check(Near(rh::WorldParam(g, s), tw, 1e-3f), "handles: screen parameter -> world parameter (1/depth linear on screen)");
}

void TestHandlesHit() {
    const gz::View v = TestView();
    const std::vector<rh::Road> roads = {TestRoad()};
    const std::vector<rh::RoadLayout> lay = {rh::BuildLayout(roads[0], v)};
    const rh::RoadLayout& L = lay[0];
    rh::Hit h = rh::HitTestView(roads, lay, v, L.pts[1].x + 8, L.pts[1].y, false);
    Check(h.kind == rh::HitKind::kPoint && h.index == 1 && h.road == 0, "handles: a point within 9 px is hit");
    h = rh::HitTestView(roads, lay, v, L.pts[1].x + 10, L.pts[1].y, false);
    Check(!h.Valid(), "handles: 10 px from an inner point is no hit");
    h = rh::HitTestView(roads, lay, v, L.pts[2].x + 10.5f, L.pts[2].y, false);
    Check(h.kind == rh::HitKind::kPoint && h.index == 2, "handles: the end squares pick within 11 px");
    h = rh::HitTestView(roads, lay, v, L.ghost_px[1][0] + 3, L.ghost_px[1][1] - 3, false);
    Check(h.kind == rh::HitKind::kGhost && !h.at_start && h.index == 2, "handles: the end ghost is hit");
    // the world midpoint of segment 0, on screen
    float mid[3], mx = 0, my = 0, md = 0;
    rh::Lerp3(roads[0].pts[0].p, roads[0].pts[1].p, 0.5f, mid);
    gz::ProjectPx(v, mid, &mx, &my, &md);
    h = rh::HitTestView(roads, lay, v, mx, my, false);
    Check(h.kind == rh::HitKind::kSegment && h.index == 0 && Near(h.t, 0.5f, 1e-6f), "handles: a plain press on the \"+\" between two points hits its segment at the middle");
    h = rh::HitTestView(roads, lay, v, mx + rh::kMidPickPx - 1, my, false);
    Check(h.kind == rh::HitKind::kSegment && h.index == 0, "handles: the \"+\" picks within 10 px");
    const float ldx = L.pts[1].x - L.pts[0].x, ldy = L.pts[1].y - L.pts[0].y, ll = std::hypot(ldx, ldy);
    const float off = (rh::kMidPickPx + 2) / ll;       // along the line, just beyond the "+" (and far enough from the points: TestRoad's segment is long)
    h = rh::HitTestView(roads, lay, v, mx + ldx * off, my + ldy * off, false);
    Check(!h.Valid(), "handles: the line away from the \"+\" without Shift is no hit (a click there picks)");
    h = rh::HitTestView(roads, lay, v, mx + ldx * off, my + ldy * off, true);
    Check(h.kind == rh::HitKind::kSegment && h.index == 0, "handles: Shift hits the line anywhere");
    h = rh::HitTestView(roads, lay, v, mx, my + 3, true);
    Check(h.kind == rh::HitKind::kSegment && h.index == 0 && Near(h.t, 0.5f, 0.05f), "handles: Shift on the line hits segment 0 at t 0.5");
    rh::Road near_cam = roads[0];                      // a loop has the closing segment too; its "+" counts
    near_cam.closed = true;
    const rh::RoadLayout cl = rh::BuildLayout(near_cam, v);
    Check(cl.mids.size() == 3 && L.mids.size() == 2, "handles: one \"+\" place per segment (a loop has the closing one)");
    gz::View zoomed = v;                               // far away the segments are short on screen: no "+", the squares take the press
    zoomed.xf[12] *= 400, zoomed.xf[13] *= 400, zoomed.xf[14] *= 400;
    const rh::RoadLayout far_l = rh::BuildLayout(roads[0], zoomed);
    Check(far_l.mids.size() == 2 && !far_l.mids[0].on && !far_l.mids[1].on, "handles: no \"+\" where the points are close on screen");
    std::vector<rh::Road> lk = roads;
    lk[0].pts[1].flag = 'l';
    const std::vector<rh::RoadLayout> lkl = {rh::BuildLayout(lk[0], v)};
    h = rh::HitTestView(lk, lkl, v, L.pts[1].x, L.pts[1].y, false);
    Check(!h.Valid(), "handles: a locked point is not grabbable");
    Check(!lkl[0].mids[0].on && !lkl[0].mids[1].on, "handles: no \"+\" next to a locked point");
    rh::Drag dm;
    h = rh::HitTestView(roads, lay, v, mx, my, false);
    Check(rh::Begin(&dm, roads[0], h, v, mx, my, false, 3) && dm.op == rh::Op::kInsert && dm.index == 1 && dm.started && rh::Due(dm, 5),
          "handles: a press on the \"+\" is an insert between the two points, due at once");
}

void TestHandlesDrag() {
    const gz::View v = TestView();
    const rh::Road road = TestRoad();
    const std::vector<rh::Road> roads = {road};
    const std::vector<rh::RoadLayout> lay = {rh::BuildLayout(road, v)};
    const rh::RoadLayout& L = lay[0];
    // move
    rh::Drag d;
    rh::Hit h = rh::HitTestView(roads, lay, v, L.pts[1].x, L.pts[1].y, false);
    Check(rh::Begin(&d, road, h, v, L.pts[1].x, L.pts[1].y, false, 7) && d.active && d.op == rh::Op::kMove && d.index == 1 && !d.started &&
              !rh::Due(d, 1000) && std::string(rh::ReleasePhase(d)).empty() && std::string(rh::CancelPhase(d)).empty(),
          "handles: press on a point = move, nothing to send before it moves (a click is no edit)");
    Check(!rh::Motion(&d, v, L.pts[1].x + 2, L.pts[1].y, false) && !d.started, "handles: under 3 px it is still a click");
    Check(rh::Motion(&d, v, L.pts[1].x + 40, L.pts[1].y, false) && d.started, "handles: past 3 px the move starts and wants a terrain ray");
    const float hp[3] = {1.0f, 0.5f, -11.0f}, o[3] = {0, 10, 50}, dir[3] = {0, -0.196f, -0.98f};
    rh::OnRay(&d, true, hp, o, dir);
    Check(Near(d.pos[0], 1.0f, 0) && Near(d.pos[1], 0.0f, 0) && Near(d.pos[2], -11.0f, 0) && Near(d.ground, 0.5f, 0) && rh::Due(d, 1000),
          "handles: a terrain hit sets X / Z, the height is kept, the ground is reported");
    const std::string ev = rh::EvEdit("drag", d);
    Check(ev == "{\"ev\":\"rl_edit\",\"phase\":\"drag\",\"op\":\"move\",\"road\":\"road_1\",\"index\":1,\"pos\":[1.000,0.000,-11.000],\"ground\":0.500,"
                "\"vertical\":false,\"drag\":7}",
          "handles: the rl_edit drag event, exactly");
    rh::MarkSent(&d, 1000);
    rh::OnRay(&d, true, hp, o, dir);
    Check(!d.pending, "handles: the same terrain point again is no new event");
    const float hp2[3] = {1.5f, 0.5f, -11.0f};
    rh::OnRay(&d, true, hp2, o, dir);
    Check(!rh::Due(d, 1020) && !rh::Due(d, 1049) && rh::Due(d, 1050), "handles: drag events at <= 20 Hz (50 ms)");
    // a miss: the plane of the kept height under the cursor
    float ro[3], rd[3];
    gz::RayPx(v, 900, 700, ro, rd);
    rh::OnRay(&d, false, hp, ro, rd);
    float q[3];
    rh::PlaneAt(ro, rd, 0.0f, q);
    Check(Near(d.pos[0], q[0], 1e-4f) && Near(d.pos[2], q[2], 1e-4f) && Near(d.pos[1], 0, 0) && std::isnan(d.ground),
          "handles: no terrain hit = the cursor on the plane of the kept height, ground null");
    Check(std::string(rh::ReleasePhase(d)) == "end" && std::string(rh::CancelPhase(d)) == "cancel" &&
              rh::EvEdit("cancel", d).find("\"pos\":[0.000,0.000,-10.000],\"ground\":null") != std::string::npos,
          "handles: release = end; cancel names the start position (where the point goes back)");
    // vertical (Alt): Y follows the cursor along the world Y axis, X / Z stay
    rh::Drag vd;
    Check(rh::Begin(&vd, road, h, v, L.pts[1].x, L.pts[1].y, false, 8), "handles: second press");
    rh::Motion(&vd, v, L.pts[1].x, L.pts[1].y - 4, true);  // starts (past 3 px) and begins the vertical drag here
    const bool vray = rh::Motion(&vd, v, L.pts[1].x, L.pts[1].y - 60, true);
    Check(!vray && vd.vmode && vd.vertical && vd.pos[1] > 0.5f && Near(vd.pos[0], 0, 1e-4f) && Near(vd.pos[2], -10, 1e-4f),
          "handles: Alt drag raises the point (no terrain ray), X / Z stay");
    const float raised = vd.pos[1];
    rh::MarkSent(&vd, 2000);
    rh::Motion(&vd, v, L.pts[1].x, L.pts[1].y - 60, true);  // the cursor stands still
    Check(!vd.pending && !rh::Due(vd, 3000), "handles: a vertical drag with a still cursor sends nothing");
    Check(rh::Motion(&vd, v, L.pts[1].x + 30, L.pts[1].y - 60, false) && !vd.vmode, "handles: Alt released: back on the terrain");
    rh::OnRay(&vd, true, hp, o, dir);
    Check(Near(vd.pos[1], raised, 0) && Near(vd.pos[0], 1.0f, 0) && rh::EvEdit("end", vd).find("\"vertical\":true") != std::string::npos,
          "handles: the raised height is kept on the terrain; the event says vertical");
    // D1 (role-play 1d): the first event of an Alt drag is vertical already, and the release frame that sees Alt up too (a hand lifts
    // both) asks no terrain ray: X / Z stay where they were; they follow the terrain again only once the cursor moves on
    rh::Drag ad;
    Check(rh::Begin(&ad, road, h, v, L.pts[1].x, L.pts[1].y, false, 9), "handles: D1 press");
    const bool first_ray = rh::Motion(&ad, v, L.pts[1].x, L.pts[1].y - 4, true);
    Check(!first_ray && ad.vmode && Near(ad.pos[0], 0, 1e-4f) && Near(ad.pos[2], -10, 1e-4f),
          "handles: D1 the first motion of an Alt drag is vertical (no terrain ray), X / Z stay");
    rh::Motion(&ad, v, L.pts[1].x, L.pts[1].y - 70, true);
    const float up = ad.pos[1];
    const bool rel_ray = rh::Motion(&ad, v, L.pts[1].x, L.pts[1].y - 70, false);  // the release frame: Alt already up, same pixel
    Check(!rel_ray && !ad.vmode && up > 0.5f && Near(ad.pos[1], up, 0) && Near(ad.pos[0], 0, 1e-4f) && Near(ad.pos[2], -10, 1e-4f),
          "handles: D1 Alt and the button up in one frame: no terrain ray, the raised point keeps X / Z");
    Check(!rh::Motion(&ad, v, L.pts[1].x, L.pts[1].y - 70, false), "handles: D1 a still cursor after Alt up asks no ray either");
    Check(rh::Motion(&ad, v, L.pts[1].x + 5, L.pts[1].y - 70, false) && !ad.xz_hold, "handles: D1 the cursor moves on: X / Z follow the terrain");
    // F1 (incident 2026-11-08): a road that follows the ground (`ground=1`) has no height drag: Alt is a terrain drag like any other, the
    // event never says vertical (the user's height drag on such a road set a height the build and the worker both ignore)
    {
        rh::Road gr = road;
        gr.ground = true;
        rh::Drag fd;
        Check(rh::Begin(&fd, gr, h, v, L.pts[1].x, L.pts[1].y, false, 10), "handles: F1 press on a road that follows the ground");
        const bool r1 = rh::Motion(&fd, v, L.pts[1].x, L.pts[1].y - 4, true);
        const bool r2 = rh::Motion(&fd, v, L.pts[1].x, L.pts[1].y - 60, true);
        rh::OnRay(&fd, true, hp, o, dir);
        Check(r1 && r2 && !fd.vmode && !fd.vertical && Near(fd.pos[1], hp[1], 0) && rh::EvEdit("end", fd).find("\"vertical\":false") != std::string::npos,
              "handles: F1 Alt on a ground road: no vertical drag, a terrain drag (rays asked), the height is the ground's, the event is not vertical");
        rh::HRequest gq;
        std::string gerr;
        Check(rh::ParseHandles(W({"rl", "handles", "g", "0", "0", "0", "1", "0", "0", "ground=1", "label=Beach"}), &gq, &gerr) && gq.road.ground &&
                  gq.road.label == "Beach" && rh::ParseHandles(W({"rl", "handles", "g", "0", "0", "0", "1", "0", "0"}), &gq, &gerr) && !gq.road.ground &&
                  !rh::ParseHandles(W({"rl", "handles", "g", "0", "0", "0", "1", "0", "0", "ground=yes"}), &gq, &gerr),
              "handles: F1 ground=1 parsed; default 0 (an editor that does not send it: as before); ground=yes refused");
    }
    // drag jump (rl-roleplay §15.2 finding 1): a ray that meets no terrain moves the point on the plane of its kept height only near the
    // cursor. The test view looks level from 10 m up, so the plane through point 1 (60 m ahead) is seen at ~9.5 degrees: a cursor 20 px
    // up meets it ~9 m farther away while the ray passes only ~1.3 m from the point: refused (the point stays, nothing to send). Sideways
    // the plane point stays near: taken. Above the horizon the ray never meets the plane: none. A terrain hit is the terrain's word.
    {
        rh::Drag jd;
        Check(rh::Begin(&jd, road, h, v, L.pts[1].x, L.pts[1].y, false, 11) && rh::Motion(&jd, v, L.pts[1].x, L.pts[1].y - 20, false),
              "handles: jump press + 20 px up (a terrain ray wanted)");
        float jo[3], jr[3], jq[3];
        gz::RayPx(v, L.pts[1].x, L.pts[1].y - 20, jo, jr);
        rh::PlaneAt(jo, jr, jd.kept_y, jq);
        const rh::RayUse grazing = rh::OnRay(&jd, false, hp, jo, jr);
        Check(grazing == rh::RayUse::kRefused && rh::Dist3(jq, jd.start) > 6.0f && rh::RayGap(jd.start, jo, jr) < 1.5f &&
                  Near(jd.pos[0], 0, 0) && Near(jd.pos[2], -10, 0) && !jd.pending && !rh::Due(jd, 100000),
              "handles: jump a miss whose plane point lies far along the ray is refused: the point stays, nothing to send");
        gz::RayPx(v, L.pts[1].x + 40, L.pts[1].y, jo, jr);
        Check(rh::Motion(&jd, v, L.pts[1].x + 40, L.pts[1].y, false) && rh::OnRay(&jd, false, hp, jo, jr) == rh::RayUse::kPlane && jd.pending &&
                  Near(jd.pos[1], 0, 0) && jd.pos[0] > 1.0f && jd.pos[0] < 6.0f && Near(jd.pos[2], -10, 0.05f),
              "handles: jump a miss with the plane point near the cursor (sideways) moves the point there");
        const float at[3] = {jd.pos[0], jd.pos[1], jd.pos[2]};
        gz::RayPx(v, L.pts[1].x + 40, 300, jo, jr);
        Check(rh::OnRay(&jd, false, hp, jo, jr) == rh::RayUse::kNone && Near(jd.pos[0], at[0], 0) && Near(jd.pos[2], at[2], 0),
              "handles: jump a miss above the horizon (no plane in front) leaves the point");
        const float far_hit[3] = {at[0], 0.0f, -400.0f};
        Check(rh::OnRay(&jd, true, far_hit, jo, jr) == rh::RayUse::kHit && Near(jd.pos[2], -400.0f, 0),
              "handles: jump a terrain hit is taken wherever it is (the terrain under the cursor)");
        Check(std::string(rh::RayUseName(rh::RayUse::kRefused)) == "refused" && std::string(rh::RayUseName(rh::RayUse::kPlane)) == "plane",
              "handles: jump ray use names");
    }
    // insert (Shift on segment 0)
    float mid[3], mx = 0, my = 0, md = 0;
    rh::Lerp3(road.pts[0].p, road.pts[1].p, 0.5f, mid);
    gz::ProjectPx(v, mid, &mx, &my, &md);
    h = rh::HitTestView(roads, lay, v, mx, my, true);
    rh::Drag id;
    Check(rh::Begin(&id, road, h, v, mx, my, true, 9) && id.op == rh::Op::kInsert && id.index == 1 && id.started && rh::Due(id, 5) &&
              Near(id.pos[0], -5, 0.05f) && Near(id.pos[2], -5, 0.05f) && Near(id.pos[1], 0, 1e-4f),
          "handles: Shift on the line = insert at index 1, at the press point, due at once");
    const rh::Road wi = rh::WithDrag(id);
    Check(wi.pts.size() == 4 && Near(wi.pts[1].p[0], id.pos[0], 0) && Near(wi.pts[2].p[2], -10, 0), "handles: drawn with the new point in place");
    // extend (the end ghost)
    h = rh::HitTestView(roads, lay, v, L.ghost_px[1][0], L.ghost_px[1][1], false);
    rh::Drag ed;
    Check(rh::Begin(&ed, road, h, v, L.ghost_px[1][0], L.ghost_px[1][1], false, 10) && ed.op == rh::Op::kExtend && ed.index == 3 && !ed.at_start &&
              rh::EvEdit("drag", ed).find("\"op\":\"extend\"") != std::string::npos && rh::EvEdit("drag", ed).find("\"at\":\"end\"") != std::string::npos &&
              rh::WithDrag(ed).pts.size() == 4,
          "handles: the end ghost = extend, index n, at end");
    // remove (Shift on a point)
    h = rh::HitTestView(roads, lay, v, L.pts[1].x, L.pts[1].y, true);
    rh::Drag rd2;
    Check(rh::Begin(&rd2, road, h, v, L.pts[1].x, L.pts[1].y, true, 11) && rd2.op == rh::Op::kRemove && std::string(rh::ReleasePhase(rd2)) == "end" &&
              !rh::Motion(&rd2, v, L.pts[1].x + 50, L.pts[1].y, false) && rh::EvEdit("end", rd2).find("\"op\":\"remove\",\"road\":\"road_1\",\"index\":1") != std::string::npos,
          "handles: Shift on a point = remove (one end event, no drag)");
    rh::Hit none;
    Check(!rh::Begin(&rd2, road, none, v, 0, 0, false, 12), "handles: no hit, no drag");
}

// A road on a sculpted rock (2026-12-29: its points and its line were drawn on the old ground under the rock, and a point sprang back from the
// release until the editor's answer, 5 s later).
void TestHandlesOnGround() {
    const gz::View v = TestView();
    const float o[3] = {0, 10, 50}, dir[3] = {0, -0.196f, -0.98f};
    rh::HRequest q;
    std::string err;
    // the point takes the ground's height with it (ground=1); a graded road's keeps its own
    for (const bool ground : {true, false}) {
        rh::Road r = TestRoad();
        r.ground = ground;
        const rh::RoadLayout L = rh::BuildLayout(r, v);
        rh::Drag d;
        rh::Begin(&d, r, rh::HitTestView({r}, {L}, v, L.pts[1].x, L.pts[1].y, false), v, L.pts[1].x, L.pts[1].y, false, 7);
        rh::Motion(&d, v, L.pts[1].x + 40, L.pts[1].y, false);
        const float rock[3] = {2.0f, 6.5f, -9.0f};
        rh::OnRay(&d, true, rock, o, dir);
        Check(Near(d.pos[1], ground ? 6.5f : 0.0f, 0) && Near(d.pos[0], 2.0f, 0) && Near(rh::WithDrag(d).pts[1].p[1], d.pos[1], 0),
              ground ? "on rock: the dragged point stands on the rock under the cursor" : "on rock: a graded road's point keeps its own height");
        const float sky[3] = {0, 10, 50}, up[3] = {0, 0.3f, -0.95f};
        rh::OnRay(&d, false, sky, o, up);
        Check(Near(d.pos[1], ground ? 6.5f : 0.0f, 0), "on rock: a ray past the ground changes no height");
    }
    // via=: the road between two points
    Check(rh::ParseHandles(W({"rl", "handles", "r1", "-10", "0", "0", "10", "0", "0", "20", "0", "0", "ground=1", "via=0:-10,8,0,10,8,0", "seen=12", "label=x"}), &q, &err) &&
              q.road.via.size() == 2 && q.road.via[0].size() == 2 && q.road.via[1].empty() && Near(q.road.via[0][1].p[1], 8, 0) && q.has_seen && q.seen == 12,
          "handles: via= and seen=");
    const rh::Road over = q.road;
    for (const char* bad : {"via=2:0,0,0", "via=0:0,0", "via=0", "via=x:0,0,0", "seen=-1", "seen=x"})
        Check(!rh::ParseHandles(W({"rl", "handles", "r1", "0", "0", "0", "1", "0", "0", "2", "0", "0", bad}), &q, &err), (std::string("handles: refused: ") + bad).c_str());
    float m[3];
    rh::SegPath(over, 0).Point(0.5f, m);
    Check(Near(m[0], 0, 1e-4f) && Near(m[1], 8, 1e-4f), "handles: the middle of a segment is the middle of the way over the rock");
    const rh::RoadLayout OL = rh::BuildLayout(over, v);
    float mx = 0, my = 0, md = 0;
    gz::ProjectPx(v, m, &mx, &my, &md);
    Check(OL.mids[0].on && Near(OL.mids[0].x, mx, 0.1f) && Near(OL.mids[0].y, my, 0.1f), "handles: its \"+\" stands there");
    rh::Drag in;
    Check(rh::Begin(&in, over, rh::HitTestView({over}, {OL}, v, mx, my, false), v, mx, my, false, 3) && in.op == rh::Op::kInsert && Near(in.start[1], 8, 1e-3f),
          "handles: a point put in there starts there");
    const float up_px[3] = {-10, 5, 0};
    gz::ProjectPx(v, up_px, &mx, &my, &md);
    const rh::Hit side = rh::HitTestView({over}, {OL}, v, mx, my, true);
    Check(side.kind == rh::HitKind::kSegment && side.index == 0 && Near(side.t, 5.0f / 36.0f, 0.01f), "handles: Shift on the line follows it up the rock");
    // the "via" lists stay with their segments
    rh::Road lp;
    lp.id = "loop", lp.closed = true;
    for (int i = 0; i < 4; ++i) {
        rh::Point pt;
        pt.p[0] = static_cast<float>(i % 3 ? 10 : 0), pt.p[2] = static_cast<float>(i > 1 ? 10 : 0);
        lp.pts.push_back(pt);
        lp.via.push_back(std::vector<rh::P3>(static_cast<size_t>(i) + 1));
    }
    const auto sizes = [](const rh::Road& r) {
        std::string t;
        for (const auto& w : r.via) t += static_cast<char>('0' + w.size());
        return t;
    };
    rh::Road op = lp;
    op.closed = false, op.via.pop_back();
    const auto after = [&](const rh::Road& r, rh::Op o2, int i) {
        rh::Drag g;
        g.active = true, g.snap = r, g.op = o2, g.index = i;
        const rh::Road w = rh::WithDrag(g);
        return sizes(w) + (w.via.size() == rh::SegmentCount(w) ? "" : "!");
    };
    Check(after(lp, rh::Op::kMove, 0) == "0230" && after(op, rh::Op::kMove, 0) == "023" && after(op, rh::Op::kMove, 3) == "120" && after(op, rh::Op::kInsert, 2) == "1003" &&
              after(lp, rh::Op::kInsert, 4) == "12300" && after(op, rh::Op::kExtend, 0) == "0123" && after(op, rh::Op::kExtend, 4) == "1230" &&
              after(op, rh::Op::kRemove, 0) == "23" && after(op, rh::Op::kRemove, 1) == "03" && after(op, rh::Op::kRemove, 3) == "12" && after(lp, rh::Op::kRemove, 0) == "230",
          "handles: a changed point straightens its own segments only");
    // what the handles show between the release and the editor's answer
    rh::Road end = TestRoad(), other = TestRoad();
    end.snap_m = 4;
    other.id = "road_2", other.passive = true;
    for (rh::Point& pt : other.pts) pt.p[0] += 3, pt.p[1] = 7;
    rh::Drag g;
    g.active = true, g.snap = end, g.op = rh::Op::kMove, g.index = 1;
    g.pos[0] = 3, g.pos[1] = 7, g.pos[2] = -12;
    rh::Road w = rh::AfterGesture({end, other}, g);
    Check(Near(w.pts[1].p[2], -12, 0) && Near(w.pts[1].p[1], 7, 0) && w.pts[1].flag == '-', "released: the point stays where it was let go");
    g.index = 2, g.pos[0] = 12, g.pos[2] = -20;
    w = rh::AfterGesture({end, other}, g);
    Check(Near(w.pts[2].p[0], 13, 0) && w.pts[2].flag == rh::kJunction, "released: an end that joins lies on the point it joins");
    g.op = rh::Op::kRemove, g.index = 1;
    w = rh::AfterGesture({end, other}, g);
    Check(w.pts.size() == 2 && Near(w.pts[1].p[2], -20, 0), "released: a removed point is gone");
    g.snap = w;
    Check(rh::AfterGesture({w}, g).pts.size() == 2, "released: a road of two points keeps them (the editor refuses it too)");
    Check(rh::Stale(true, 3, 4) && !rh::Stale(true, 4, 4) && !rh::Stale(true, 5, 4) && !rh::Stale(false, 0, 4) && !rh::Stale(true, 0, 0),
          "released: a line the editor wrote before it saw the gesture is old");
}

void TestHandlesPickAndDraw() {
    Check(rh::PickAccept(1.0f, 3.5f) && rh::PickAccept(5.0f, 3.5f) && !rh::PickAccept(5.1f, 3.5f) && rh::PickAccept(1.9f, 0.1f) &&
              !rh::PickAccept(NAN, 3.0f) && rh::PickScore(4.0f, 3.0f) < rh::PickScore(2.0f, 0.2f),
          "handles: road pick within the half width + 1.5 m (half width at least 0.5 m); nearest relative to the width wins");
    struct Count {
        int tris = 0, texts = 0, bad = 0;
    } n;
    gz::Canvas c;
    c.user = &n;
    c.tri = [](void* u, const float p[6], const float*) {
        auto* k = static_cast<Count*>(u);
        ++k->tris;
        for (int i = 0; i < 6; ++i) k->bad += !std::isfinite(p[i]);
    };
    c.text = [](void* u, float, float, const char*, const float*) { ++static_cast<Count*>(u)->texts; };
    const gz::View v = TestView();
    const std::vector<rh::Road> roads = {TestRoad()};
    const rh::RoadLayout L = rh::BuildLayout(roads[0], v);
    rh::DrawStats st = rh::DrawHandles(c, roads, v, nullptr, true, L.pts[1].x, L.pts[1].y, false);
    Check(st.roads == 1 && st.points == 3 && st.segments == 2 && st.ghosts == 1 && st.mids == 2 && n.tris > 20 && n.texts == 1 && n.bad == 0,
          "handles: draw 3 squares, 2 lines, 1 ghost, 2 \"+\" between the points, the hover hint; finite triangles only");
    Check(rh::DrawHandles(c, roads, v, nullptr, false, 0, 0, false).mids == 0, "handles: the \"+\" between the points only in mouse mode");
    {   // another road, shown only
        std::vector<rh::Road> two = roads;
        rh::Road other = TestRoad();
        other.id = "road_2", other.label = "Other", other.passive = true;
        for (rh::Point& p : other.pts) p.p[0] += 3;
        two.insert(two.begin(), other);
        std::vector<rh::RoadLayout> tl;
        for (const rh::Road& r : two) tl.push_back(rh::BuildLayout(r, v));
        Check(!tl[0].ghost[1] && tl[0].mids.empty(), "handles: another road has no ghosts and no \"+\"");
        n = Count{};
        rh::DrawStats so = rh::DrawHandles(c, two, v, nullptr, true, 0, 0, false);
        Check(so.others == 1 && so.other_points == 3 && so.points == 3 && so.mids == 2 && n.bad == 0, "handles: another road is drawn next to the selected one, its points counted apart");
        const float ox = tl[0].pts[2].x, oy = tl[0].pts[2].y;
        const std::vector<rh::Road> only = {two[0]};
        const std::vector<rh::RoadLayout> onl = {tl[0]};
        Check(!rh::HitTestView(only, onl, v, ox, oy, false).Valid() && !rh::HitTestView(only, onl, v, ox, oy, true).Valid(), "handles: another road's points and line take no press, with or without Shift");
        rh::Road sel = roads[0];
        sel.snap_m = 4;
        const std::vector<rh::Road> sr = {sel};
        const std::vector<rh::RoadLayout> sl = {rh::BuildLayout(sel, v)};
        rh::Drag sd;
        rh::Begin(&sd, sel, rh::HitTestView(sr, sl, v, sl[0].pts[2].x, sl[0].pts[2].y, false), v, sl[0].pts[2].x, sl[0].pts[2].y, false, 7);
        memcpy(sd.pos, other.pts[2].p, sizeof sd.pos);
        sd.pos[0] += 1, sd.pos[1] += 50;
        const rh::SnapHit sn = rh::SnapTarget(two, sd);
        Check(sn.road == 0 && sn.point == 2, "handles: a dragged end within snap= of another road's point will join it (X / Z only)");
        sd.pos[0] += 5;
        Check(rh::SnapTarget(two, sd).road < 0, "handles: beyond snap= no join");
        rh::Drag md = sd;
        md.index = 1, memcpy(md.pos, other.pts[1].p, sizeof md.pos);
        Check(rh::SnapTarget(two, md).road < 0, "handles: only an end joins");
        {   // unjoin: TestRoad's point 0 is joined
            const std::vector<rh::RoadLayout> jl = {rh::BuildLayout(roads[0], v)};
            rh::JoinHit jh = rh::JoinAt(roads, jl, v, jl[0].pts[0].x + 2, jl[0].pts[0].y);
            Check(jh.road == 0 && jh.point == 0, "unjoin: a double click on the joined point");
            jh = rh::JoinAt(roads, jl, v, jl[0].pts[0].x + (jl[0].pts[1].x - jl[0].pts[0].x) * 0.7f, jl[0].pts[0].y + (jl[0].pts[1].y - jl[0].pts[0].y) * 0.7f);
            Check(jh.road == 0 && jh.point == 0, "unjoin: on the line next to it");
            jh = rh::JoinAt(roads, jl, v, jl[0].pts[1].x + (jl[0].pts[2].x - jl[0].pts[1].x) * 0.5f, jl[0].pts[1].y + (jl[0].pts[2].y - jl[0].pts[1].y) * 0.5f);
            Check(jh.road < 0, "unjoin: a line with no joined point is nothing");
            const std::vector<rh::RoadLayout> ol = {rh::BuildLayout(other, v)};
            const std::vector<rh::Road> ov = {other};
            Check(rh::JoinAt(ov, ol, v, ol[0].pts[0].x, ol[0].pts[0].y).road < 0, "unjoin: another road's point takes no click");
            Check(rh::IsDouble(1000, 10, 10, 1300, 12, 11) && !rh::IsDouble(1000, 10, 10, 1500, 10, 10) && !rh::IsDouble(1000, 10, 10, 1100, 30, 10) && !rh::IsDouble(0, 10, 10, 100, 10, 10),
                  "unjoin: a double click is two presses close in time and place");
            rh::Drag ud;
            ud.op = rh::Op::kUnjoin, ud.road = "r", ud.index = 4;
            Check(rh::EvEdit("end", ud).find("\"op\":\"unjoin\",\"road\":\"r\",\"index\":4") != std::string::npos, "unjoin: the event");
        }
        rh::Road warned = roads[0];
        warned.warn.on = true, memcpy(warned.warn.p, roads[0].pts[1].p, sizeof warned.warn.p), warned.warn.text = "ROAD REFUSED: A LONG TEXT THAT IS CUT INTO SEVERAL LINES AT THE SPACES BETWEEN ITS WORDS SO IT FITS";
        n = Count{};
        const std::vector<rh::Road> wl = {warned};
        rh::DrawStats sw = rh::DrawHandles(c, wl, v, nullptr, false, 0, 0, false);
        Check(sw.warns == 1 && n.texts == 2 && n.bad == 0, "handles: the road's warning: an icon and its text, in lines");
        const float behind[3] = {0, 0, 900};              // behind the camera: at the top of the screen, still seen
        std::vector<rh::Road> wb = wl;
        memcpy(wb[0].warn.p, behind, sizeof behind);
        n = Count{};
        Check(rh::DrawHandles(c, wb, v, nullptr, false, 0, 0, false).warns == 1 && n.texts == 2 && n.bad == 0, "handles: a warning off the screen is shown at its top");
    }
    rh::Drag d;
    const std::vector<rh::RoadLayout> lay = {L};
    const rh::Hit h = rh::HitTestView(roads, lay, v, L.ghost_px[1][0], L.ghost_px[1][1], false);
    rh::Begin(&d, roads[0], h, v, L.ghost_px[1][0], L.ghost_px[1][1], false, 1);
    n = Count{};
    st = rh::DrawHandles(c, roads, v, &d, true, L.ghost_px[1][0], L.ghost_px[1][1], false);
    Check(st.points == 4 && st.ghosts == 0 && st.segments == 3 && n.texts == 1, "handles: an extend drag draws the new point, no ghosts, the readout");
    // a camera inside the road: points behind are skipped, nothing non-finite
    gz::View in = v;
    in.xf[13] = 1, in.xf[14] = -10;
    n = Count{};
    st = rh::DrawHandles(c, roads, in, nullptr, false, 0, 0, false);
    Check(n.bad == 0 && st.points == 1 && n.texts == 0, "handles: a camera between the points draws only what is in front");
}

// --- RL-7b: `rl graph PATH` (live_roads_math.h, live_roads_sha1.h) -------------------------------------------------------------
void TestGraph() {
    rm::Request r;
    std::string err;
    Check(rm::ParseCommand(W({"rl", "graph", "E:\\a", "b\\roadgraph_3_1.roadgraphc"}), &r, &err) && r.cmd == rm::Cmd::kGraph &&
              r.path == "E:\\a b\\roadgraph_3_1.roadgraphc" && rm::ParseCommand(W({"rl", "graph", "\"x y.roadgraphc\""}), &r, &err) &&
              r.path == "x y.roadgraphc" && !rm::ParseCommand(W({"rl", "graph"}), &r, &err),
          "graph: rl graph PATH (spaces, quotes), a path is needed");
    using A = rm::AdfInstance;
    auto inst = [](uint32_t type, bool known, uint32_t road) {
        A a;
        a.type = type, a.known = known, a.road_type = road;
        return a;
    };
    const A road = inst(rm::kAdfRoadGraph, true, rm::kRoadTypeRoad), extra = inst(rm::kAdfRoadExtraInfo, true, 0);
    Check(rm::RoadGraphFileProblem({road, extra}).empty() && rm::RoadGraphFileProblem({road}).empty(),
          "graph: roadgraph.roadgraphc (RoadGraph of type Road + its extra info) is accepted");
    const std::vector<std::vector<A>> bad = {
        {},                                                       // not ADF / empty
        {inst(rm::kAdfRoadGraph, true, 0x7c0f3699), extra},      // the rail graph
        {inst(rm::kAdfRoadGraph, true, 0x12345678)},             // water / pedestrian / unknown road type
        {road, inst(rm::kAdfRoutes, true, 0)},                   // routes would replace the trains' routes
        {inst(rm::kAdfRoutes, true, 0)},
        {road, road},                                             // two graphs
        {road, extra, extra},                                     // two extra infos
        {extra},                                                  // no graph
        {inst(rm::kAdfRoadGraph, false, rm::kRoadTypeRoad)},     // the context does not know the type
        {road, inst(0xdeadbeef, true, 0)},                       // anything else
    };
    bool all = true;
    for (const auto& b : bad) all &= !rm::RoadGraphFileProblem(b).empty();
    Check(all, "graph: 10 kinds of other files refused (rail, other road types, routes, two graphs, unknown types, ...)");
    Check(rm::RoadGraphFileProblem({inst(rm::kAdfRoadGraph, true, 0x7c0f3699)}).find("7c0f3699") != std::string::npos,
          "graph: the refusal names the road type it found");
    uint8_t buf[64] = {};
    const uintptr_t lo = reinterpret_cast<uintptr_t>(buf);
    uint8_t words[24] = {};
    const uint64_t outside = lo + 64, inside = lo + 8;
    memcpy(words + 8, &outside, 8);
    const bool ok1 = rm::NoPointerInto(words, sizeof words, lo, sizeof buf);
    memcpy(words + 16, &inside, 8);
    Check(ok1 && !rm::NoPointerInto(words, sizeof words, lo, sizeof buf), "graph: a word pointing into the file buffer is found (copy check)");
    const std::string big(1000000, 'a');
    Check(live_roads_sha1::Sha1Hex("abc", 3) == "a9993e364706816aba3e25717850c26c9cd0d89d" &&
              live_roads_sha1::Sha1Hex("", 0) == "da39a3ee5e6b4b0d3255bfef95601890afd80709" &&
              live_roads_sha1::Sha1Hex(big.data(), big.size()) == "34aa973cd4c4daa4f61eeb2bdbad27316534016f",
          "graph: SHA-1 (CNG) = the FIPS 180 vectors, as hashlib.sha1 gives them");
}

}  // namespace

// --- Z1: the mesh manager's end caches (features/live_roads_cache_math.h, build/reports/rl-r2a-dll.md §2) ------------------------------
// A model of the engine's CDynamicSampleInterpolator (ctor 0x140540090, AddSamplePoint 0x140551db0, Sample 0x140539c80) and of
// UpdateTerrainHeightCacheQueue's sampling (0x140566920), written from the retail code (build/rl01/r2a/r2a_a.c).
struct EngineInterp {
    std::vector<float> s{rc::kFreshSample};
    float res = rc::kFreshResolution;
    int next = rc::kFreshNext;
    bool Complete(float needed) const { return res <= needed; }
    float NextTime() const { return static_cast<float>(next) * res; }
    void Add(float v) {
        if (next == 1) {
            if (s.size() == 1) {
                s.resize(2);
            } else {  // create_interpolated_gaps: the old samples stay, one new between each two (written over in this pass)
                std::vector<float> g;
                for (size_t i = 0; i < s.size(); ++i) {
                    g.push_back(s[i]);
                    if (i + 1 < s.size()) g.push_back(0.5f * (s[i] + s[i + 1]));
                }
                s.swap(g);
            }
        }
        s[static_cast<size_t>(next)] = v;
        next += 2;
        if (next >= static_cast<int>(s.size())) res *= 0.5f, next = 1;
    }
    float Sample(float t) const {  // (as the engine: index = size * t)
        if (s.size() != 1) {
            const float f = static_cast<float>(s.size()) * t;
            const int i = static_cast<int>(f);
            if (static_cast<size_t>(i) < s.size() - 1) return (s[static_cast<size_t>(i) + 1] - s[static_cast<size_t>(i)]) * (f - static_cast<float>(i)) + s[static_cast<size_t>(i)];
        }
        return s.back();
    }
};

struct V2 {
    float x, z;
};

// The island situation of Z1 in small: a baked road along +x (ground = curve - 0.05 within 7 m of it), unbaked land beside it.
float Ground(float x, float z) { return 9.95f + (std::fabs(z) > 7.0f ? 0.6f * std::sin(0.9f * x + 0.4f * z) : 0.0f); }

// A road's first segment from a to b at height 10 (5 cross vertices, radius 6) and the engine's start node for it.
struct EndSim {
    std::vector<EngineInterp> node = std::vector<EngineInterp>(rc::kInterpolators);
    int rays = 0;
    static constexpr int kTess = 5;
    static constexpr float kRadius = 6.0f, kY = 10.0f;
    static V2 At(V2 a, V2 b, float t, int j) {
        const float dx = b.x - a.x, dz = b.z - a.z, len = std::sqrt(dx * dx + dz * dz);
        const float o = (static_cast<float>(j) / (kTess - 1) * 2.0f - 1.0f) * kRadius;
        return {a.x + dx * t - dz / len * o, a.z + dz * t + dx / len * o};
    }
    // UpdateTerrainHeightCacheQueue until the node is complete for the segment a-b (resolution <= 1 / length).
    void Sample(V2 a, V2 b) {
        const float needed = 1.0f / std::sqrt((b.x - a.x) * (b.x - a.x) + (b.z - a.z) * (b.z - a.z));
        for (int j = 0; j < kTess; ++j)
            while (!node[static_cast<size_t>(j)].Complete(needed)) {
                const V2 p = At(a, b, node[static_cast<size_t>(j)].NextTime(), j);
                node[static_cast<size_t>(j)].Add(Ground(p.x, p.z) - kY), ++rays;
            }
    }
    void Reset() {
        for (auto& i : node) i = EngineInterp();
    }
};

// The road's control points (n = 10: the start's segment is points 1-2) with point 2 at `p2`.
std::vector<float> RoadPoints(V2 p2) {
    std::vector<float> pts;
    const float xs[10] = {-20, 0, 20, 40, 60, 80, 100, 120, 140, 160};
    for (int i = 0; i < 10; ++i) {
        const V2 p = i == 2 ? p2 : V2{xs[i], 0.0f};
        pts.insert(pts.end(), {p.x, EndSim::kY, p.z, 0.0f});
    }
    return pts;
}

rc::RoadView View(const std::vector<float>& pts, const std::vector<float>& bank, const std::vector<float>& width, float radius = 6.0f, int32_t tess = 5) {
    rc::RoadView v;
    v.points = pts.data();
    v.n = static_cast<uint32_t>(pts.size() / 4);
    v.radius = radius;
    v.tess = tess;
    v.banking = bank.empty() ? nullptr : bank.data();
    v.banking_n = static_cast<uint32_t>(bank.size());
    v.width = width.empty() ? nullptr : width.data();
    v.width_n = static_cast<uint32_t>(width.size());
    return v;
}

// The drape of the first segment as GenerateRoad takes it (sample + curve height) against a node freshly sampled along the same segment:
// worst difference, and how many neighbouring sample pairs flip between "on" (< 1 cm) and "off" (> 10 cm): the zigzag.
void Drape(const EndSim& e, V2 a, V2 b, float* worst, int* flips) {
    EndSim fresh;
    fresh.Sample(a, b);
    *worst = 0, *flips = 0;
    for (int j = 0; j < EndSim::kTess; ++j) {
        const auto& got = e.node[static_cast<size_t>(j)];
        const auto& want = fresh.node[static_cast<size_t>(j)];
        float prev = -1.0f;
        for (int k = 0; k <= 64; ++k) {
            const float t = static_cast<float>(k) / 64.0f, d = std::fabs(got.Sample(t) - want.Sample(t));
            *worst = std::max(*worst, d);
            if (prev >= 0 && ((prev < 0.01f && d > 0.1f) || (prev > 0.1f && d < 0.01f))) ++*flips;
            prev = d;
        }
    }
}

void TestEndCaches() {
    uint32_t bits = 0;
    memcpy(&bits, &rc::kFreshResolution, 4);
    Check(bits == 0x40000000u && rc::kFreshNext == 0 && rc::kFreshSample == 0.0f && rc::kInterpolators == 6 && rc::kInterpBytes == 0x28,
          "end caches: the fresh state is the engine ctor's (resolution 0x40000000 = 2.0, next 0, one sample 0; 6 x 0x28)");
    // the interpolator model against the in-game probes (build/rl01/run_islet.log, run_europe.log): 17 samples at 1/32, 33 at 1/64
    EndSim m;
    m.Sample({0, 0}, {20, 0});
    Check(m.node[0].s.size() == 17 && m.node[0].res == 1.0f / 32, "end caches model: a 20 m end segment ends at 17 samples, resolution 1/32 (islet probe)");
    EndSim m2;
    m2.Sample({0, 0}, {40, 5});
    Check(m2.node[0].s.size() == 33 && m2.node[0].res == 1.0f / 64, "end caches model: a 40 m end segment ends at 33 samples, resolution 1/64 (Europe probe)");

    // the prints: what moves an end
    const std::vector<float> bank(8, 0.0f), width(8, 1.0f);
    const V2 straight{20, 0}, bent{20, 36};
    const std::vector<float> ps = RoadPoints(straight), pb = RoadPoints(bent);
    const rc::Prints s0 = rc::PrintsOf(View(ps, bank, width)), b0 = rc::PrintsOf(View(pb, bank, width));
    Check(s0.valid && rc::ChangedEnds(nullptr, s0) == 0, "end caches: a road seen for the first time resets nothing");
    Check(rc::ChangedEnds(&s0, rc::PrintsOf(View(ps, bank, width))) == 0, "end caches: the same road again (stream-in of an unchanged file) resets nothing");
    Check(rc::ChangedEnds(&s0, b0) == rc::kStart, "end caches: point 2 moved: the start's cache only (the end is points n-4 .. n-1)");
    std::vector<float> pm = ps;
    pm[5 * 4 + 2] += 3.0f;  // point 5: the middle of a 10-point road
    Check(rc::ChangedEnds(&s0, rc::PrintsOf(View(pm, bank, width))) == 0, "end caches: a middle point moved: no end resets");
    std::vector<float> pe = ps;
    pe[9 * 4 + 1] += 0.5f;
    Check(rc::ChangedEnds(&s0, rc::PrintsOf(View(pe, bank, width))) == rc::kEnd, "end caches: the last point raised: the end's cache only");
    Check(rc::ChangedEnds(&s0, rc::PrintsOf(View(ps, bank, width, 7.0f))) == (rc::kStart | rc::kEnd), "end caches: a wider road: both ends");
    Check(rc::ChangedEnds(&s0, rc::PrintsOf(View(ps, bank, width, 6.0f, 4))) == (rc::kStart | rc::kEnd), "end caches: other cross vertices: both ends");
    std::vector<float> b1 = bank, w1 = width;
    b1[0] = 0.2f;
    w1[7] = 1.5f;
    Check(rc::ChangedEnds(&s0, rc::PrintsOf(View(ps, b1, width))) == rc::kStart && rc::ChangedEnds(&s0, rc::PrintsOf(View(ps, bank, w1))) == rc::kEnd,
          "end caches: banking at the first point -> start; width at the last -> end");
    Check(rc::ChangedEnds(&s0, rc::PrintsOf(View(ps, {}, width))) == (rc::kStart | rc::kEnd), "end caches: banking removed (the engine default): both ends");
    std::vector<float> three(ps.begin(), ps.begin() + 12);
    Check(!rc::PrintsOf(View(three, {}, {})).valid && rc::ChangedEnds(&s0, rc::PrintsOf(View(three, {}, {}))) == 0,
          "end caches: fewer than 4 points: no segment, nothing to reset");

    // Z1 replayed: load straight, live bend (36 m), back to straight (undo / a settle's reload of the new file), each step as the DLL sees it
    float worst = 0;
    int flips = 0;
    EndSim old;  // retail without the DLL rule: the node is never reset
    old.Sample({0, 0}, straight);
    old.Sample({0, 0}, bent);
    const int rays_before_back = old.rays;
    old.Sample({0, 0}, straight);
    Drape(old, {0, 0}, straight, &worst, &flips);
    Check(old.rays == rays_before_back, "Z1 without the rule: back on the shorter straight end the node counts as complete: no new ray");
    Check(worst > 0.3f && flips >= 10, ("Z1 without the rule: the straight end is draped on samples of the bent one, alternating with its own (worst " +
                                        std::to_string(worst) + " m, " + std::to_string(flips) + " on/off flips: the zigzag)").c_str());
    EndSim fixed;
    const rc::Prints* seen = nullptr;
    rc::Prints last;
    auto step = [&](const std::vector<float>& pts, V2 p2) {
        const rc::Prints now = rc::PrintsOf(View(pts, bank, width));
        if (rc::ChangedEnds(seen, now) & rc::kStart) fixed.Reset();
        last = now;
        seen = &last;
        fixed.Sample({0, 0}, p2);
    };
    step(ps, straight);
    step(pb, bent);
    step(ps, straight);
    Drape(fixed, {0, 0}, straight, &worst, &flips);
    Check(worst == 0.0f && flips == 0, ("Z1 with the rule: the straight end lies on its own samples again (worst " + std::to_string(worst) + " m)").c_str());
    const int rays = fixed.rays;
    step(ps, straight);  // stream out and in again, same file
    Check(fixed.rays == rays, "Z1 with the rule: an unchanged road streaming in again keeps its samples (no ray)");
}

// The ground under an end that stays where it is: when its samples are to be taken again.
void TestEndGround() {
    const std::vector<float> ps = RoadPoints({20, 0});
    const rc::RoadView v = View(ps, {}, {});
    float s[rc::kGroundRays][3], e[rc::kGroundRays][3];
    rc::GroundPoints(v, false, s);
    rc::GroundPoints(v, true, e);
    const float up = EndSim::kY + rc::kRayUp;
    Check(s[1][0] == 0 && s[1][1] == up && s[1][2] == 0 && s[13][0] == 20 && std::fabs(s[0][2]) == 6 && s[0][2] == -s[2][2],
          "end ground: the start's rays: points 1 to 2, on the middle and at both edges, 1.5 m over the curve");
    Check(e[1][0] == 120 && e[13][0] == 140, "end ground: the end's rays: points n-3 to n-2");

    auto heights = [](float y) {
        std::vector<float> h(rc::kGroundRays, y);
        return h;
    };
    rc::EndGround g;
    Check(!g.Look(0) && !g.Look(0), "end ground: no collision there: nothing to look at");
    Check(!g.Look(7) && g.Look(7) && !g.Look(7), "end ground: new bodies are looked at once, one physics step after they came");
    Check(!g.Take(heights(50.0f).data()), "end ground: the first look is what the samples are taken on: no reset");
    Check(!g.Look(8) && g.Look(8) && !g.Take(heights(50.01f).data()), "end ground: a finished patch with the same ground there: no reset");
    Check(!g.Look(9) && g.Look(9) && g.Take(heights(49.0f).data()), "end ground: the rock is planed 1 m lower: the samples are taken again");
    Check(!g.Look(10) && g.Look(10) && !g.Take(heights(49.0f).data()), "end ground: and not a second time for the same ground");
    std::vector<float> one = heights(49.0f);
    one[2] = NAN;
    Check(!g.Look(11) && g.Look(11) && g.Take(one.data()), "end ground: no ground within the ray at one edge (rock over it): other ground");
    Check(!g.Look(12) && g.Look(12) && !g.Take(one.data()), "end ground: still none there: the same");
    Check(!g.Look(0) && !g.Look(0) && !g.Look(12) && g.Look(12) && g.Take(heights(49.0f).data()), "end ground: streamed out and in again with other ground: again");
    Check(!g.Look(13) && !g.Look(14) && g.Look(14), "end ground: two changes in two steps: looked at after the last");
}

// The asphalt of a road that is gone: what to do with it, and the move out of the drawn list.
void TestGoneRoads() {
    using S = rm::GoneStep;
    rm::GoneRoad now, later;
    now.road = later.road = 0x1000, later.later = true;
    Check(rm::StepGone(now, true, false, true) == S::kWait, "gone: its road is still registered (the object goes in a later frame): wait");
    Check(rm::StepGone(now, false, false, false) == S::kTake, "gone: no road has the id: its mesh goes, whatever else loads");
    Check(rm::StepGone(now, false, true, false) == S::kBack && rm::StepGone(now, true, true, true) == S::kBack,
          "gone: made again under its id (undo): the engine replaces the mesh");
    Check(rm::StepGone(later, false, false, false) == S::kWait && rm::StepGone(later, false, false, true) == S::kTake,
          "rl gone: only when the roads in its place have their meshes");
    Check(rm::StepGone(later, false, true, true) == S::kBack, "rl gone: a road with the id is there after all");

    struct Entry {
        uint64_t block, road, count, weight;
    };
    static_assert(sizeof(Entry) == 0x20, "SRoad");
    Entry v[5], out[5] = {};
    for (uint64_t i = 0; i < 5; ++i) v[i] = Entry{100 + i, 200 + i, 300 + i, 400 + i};
    const char some[5] = {0, 1, 0, 1, 0};
    Check(rm::TakeElements(reinterpret_cast<uint8_t*>(v), 5, sizeof(Entry), some, reinterpret_cast<uint8_t*>(out)) == 2, "two of five taken");
    Check(v[0].block == 100 && v[1].block == 102 && v[2].block == 104 && v[2].weight == 404 && v[1].road == 202, "the others close up in their order (sorted by weight)");
    Check(out[0].block == 101 && out[1].block == 103 && out[1].weight == 403 && out[0].count == 301 && !out[2].block, "the taken ones, whole, in their order");
    const char none[3] = {0, 0, 0}, all[3] = {1, 1, 1};
    Check(rm::TakeElements(reinterpret_cast<uint8_t*>(v), 3, sizeof(Entry), none, reinterpret_cast<uint8_t*>(out)) == 0 && v[2].block == 104, "none taken: as it was");
    Check(rm::TakeElements(reinterpret_cast<uint8_t*>(v), 3, sizeof(Entry), all, reinterpret_cast<uint8_t*>(out)) == 3 && out[2].block == 104, "all taken");

    rm::Request r;
    std::string err;
    Check(rm::ParseCommand(W({"rl", "gone", "0123456789ab", "1"}), &r, &err) && r.cmd == rm::Cmd::kGone && r.oids.size() == 2 && r.oids[1].second == 1, "rl gone OID OID");
    Check(!rm::ParseCommand(W({"rl", "gone"}), &r, &err) && !rm::ParseCommand(W({"rl", "gone", "q"}), &r, &err), "rl gone: refused without / with a bad OID");
}

int main(int argc, char** argv) {
    TestEndCaches();
    TestEndGround();
    TestGoneRoads();
    TestParse();
    TestRefusals();
    TestEngineBits();
    TestPersistence();
    TestGrammar();
    TestHandlesGrammar();
    TestHandlesLayout();
    TestHandlesHit();
    TestHandlesDrag();
    TestHandlesOnGround();
    TestHandlesPickAndDraw();
    TestGraph();
    TestJunctionCrc();
    TestJunctionSchedule();
    TestJunctionFile();
    TestJunctionKeep();
    TestJunctionWithPieces();
    for (int i = 1; i < argc; ++i) TestGeneratedFile(argv[i]);
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "all passed", g_failed);
    return g_failed ? 1 : 0;
}
