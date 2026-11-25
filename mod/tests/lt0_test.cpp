// Offline test of the pure pieces of `obj damage` (features/obj_damage_math.h) and the LT-0 live terrain probe
// (features/live_terrain_math.h, docs/research/LT_live_terrain.md §7):
//   - obj damage grammar: amounts, kill, state, damage types, armor, refusals
//   - CRC-32 = zlib.crc32, hashlittle = tools/re/hash_names.py (stream type names), world -> patch, entry grid, user-data index
//     (StreamPatchGetType's formula), physics table index, the lt grammar
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "features/live_terrain_math.h"
#include "features/obj_damage_math.h"

namespace lm = jc3mod::live_terrain_math;
namespace om = jc3mod::obj_damage_math;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

std::vector<std::string> W(std::initializer_list<const char*> l) { return std::vector<std::string>(l.begin(), l.end()); }

void TestDamageGrammar() {
    om::Request r;
    std::string err;
    Check(om::Parse(W({"obj", "damage", "1dc77b028485"}), &r, &err) && r.amount == 100 && r.flags == om::kTypeBullet && !r.kill &&
              !r.state_only && r.oid == "1dc77b028485",
          "obj damage OID = 100 bullet");
    Check(om::Parse(W({"obj", "damage", "1dc77b028485", "250", "explosion"}), &r, &err) && r.amount == 250 && r.flags == om::kTypeExplosion &&
              r.type == "explosion",
          "obj damage OID 250 explosion");
    Check(om::Parse(W({"obj", "damage", "x:1dc77b028485", "kill"}), &r, &err) && r.kill && r.amount == om::kKillAmount &&
              r.flags == (om::kTypeExplosion | om::kPropIgnoreArmor),
          "kill = 30000 explosion ignoring armor");
    Check(om::Parse(W({"obj", "damage", "1dc77b028485", "kill", "bullet", "armor"}), &r, &err) && r.kill && r.flags == om::kTypeBullet,
          "kill bullet armor: armor not ignored");
    Check(om::Parse(W({"obj", "damage", "1dc77b028485", "state"}), &r, &err) && r.state_only, "state = report only");
    Check(om::Parse(W({"obj", "damage", "1dc77b028485", "heavy"}), &r, &err) && r.amount == 100 && r.flags == om::kTypeBulletHeavy,
          "type without amount");
    Check(!om::Parse(W({"obj", "damage", "1dc77b028485", "0"}), &r, &err), "amount 0 refused");
    Check(!om::Parse(W({"obj", "damage", "1dc77b028485", "30001"}), &r, &err), "amount > 30000 refused");
    Check(!om::Parse(W({"obj", "damage", "1dc77b028485", "12x"}), &r, &err), "bad amount refused");
    Check(!om::Parse(W({"obj", "damage", "1dc77b028485", "100", "laser"}), &r, &err), "unknown type refused");
    Check(!om::Parse(W({"obj", "damage", "1dc77b028485", "100", "armor"}), &r, &err), "armor without kill refused");
    Check(!om::Parse(W({"obj", "damage", "1dc77b028485", "state", "bullet"}), &r, &err), "state takes no more words");
    Check(!om::Parse(W({"obj", "damage"}), &r, &err) && err.find("usage") == 0, "no oid = usage");
}

void TestCrcHash() {
    Check(lm::Crc32(0, "123456789", 9) == 0xcbf43926u, "crc32('123456789') = cbf43926 (zlib)");
    const uint32_t a = lm::Crc32(0, "12345", 5), b = lm::Crc32(a, "6789", 4);
    Check(b == 0xcbf43926u, "crc32 chunked = whole");
    Check(lm::Crc32(0, "", 0) == 0, "crc32('') = 0");
    Check(lm::HashName("TerrainPatch") == 0x815df732u, "hashlittle TerrainPatch = 815df732 (hash_names.py)");
    Check(lm::HashName("PhysicsStreamPatchType") == 0x312e98fcu, "hashlittle PhysicsStreamPatchType = 312e98fc");
    Check(lm::HashName("WorldAudioPatch") == 0x2535dfcfu, "hashlittle WorldAudioPatch = 2535dfcf (LT 8.1 map name)");
    Check(lm::HashName("InstanceDataPatch") == 0xc78803c1u, "hashlittle InstanceDataPatch = c78803c1");
    Check(!strcmp(lm::NameOf(0x2535dfcf), "WorldAudioPatch") && !strcmp(lm::NameOf(0xd5a24c3d), "render LOD 9") && !*lm::NameOf(1),
          "NameOf");
}

void TestCoords() {
    Check(lm::PatchOf(11724, 9) == 54 && lm::PatchOf(15088, 9) == 61, "La Galera (11724, 15088) = LOD 9 patch (54, 61) (LT 8.1)");
    Check(lm::PatchOf(-10120, 9) == 12 && lm::PatchOf(4536, 9) == 40, "hm_island (-10120, 4536) = LOD 9 patch (12, 40)");
    Check(lm::PatchOf(11724, 10) == 27 && lm::PatchOf(11724, 12) == 6, "same place at LOD 10 / 12");
    Check(lm::PatchOf(-16384, 9) == 0 && lm::PatchOf(-16384.5, 9) == -1 && lm::PatchOf(16383.9, 9) == 63, "grid edges (floor)");
    Check(lm::PatchMin(54, 9) == 11264.0 && lm::PatchMin(12, 9) == -10240.0, "patch min corner");
    Check(lm::EntryIndex(54, 61, 16) == 13 * 16 + 6 && lm::EntryIndex(-1, 0, 16) == 15, "entry grid index (wraps by pitch)");
    Check(lm::PitchOk(16) && !lm::PitchOk(12) && !lm::PitchOk(0), "pitch power of two");
    Check(lm::UserIndex(54, 61, 54, 61, 9, 9, 1, 7) == 7, "user index, header lod = type lod: slot");
    Check(lm::UserIndex(55, 60, 27, 30, 10, 9, 4, 3) == 13, "user index, LOD 10 header with 4 LOD 9 sub-patches");
    Check(lm::UserIndex(57, 60, 27, 30, 10, 9, 4, 3) == -1 && lm::UserIndex(54, 61, 54, 61, 9, 10, 1, 0) == -1, "user index outside / d < 0");
    Check(lm::PhysIndex(54, 61) == 61 * 64 + 54 && lm::PhysIndex(64, 0) == -1 && lm::PhysIndex(0, -1) == -1, "physics table index (row = z)");
}

// A bigger world ([world_size]): 128 x 128 table, its own origin per axis (Europe -27648 / -39936).
void TestBigWorldCoords() {
    Check(lm::PatchOf(22944, 9) == 76 && lm::PatchOf(-11360, 9) == 9, "A1 (vanilla origin): the copy = LOD 9 patch (76, 9)");
    Check(lm::PatchMin(76, 9) == 22528.0, "A1: patch min past the old square");
    Check(lm::PhysIndex(76, 9, 128) == 9 * 128 + 76 && lm::PhysIndex(64, 0, 128) == 64 && lm::PhysIndex(128, 0, 128) == -1 && lm::PhysIndex(0, 128, 128) == -1,
          "physics index on a 128 x 128 table");
    Check(lm::PatchOf(0, 9, -27648.0) == 54 && lm::PatchOf(0, 9, -39936.0) == 78, "Europe: each axis from its own origin");
    Check(lm::PatchOf(-27648, 9, -27648.0) == 0 && lm::PatchOf(-27648.5, 9, -27648.0) == -1 && lm::PatchOf(37887.9, 9, -27648.0) == 127, "Europe: grid edges (floor)");
    Check(lm::PatchMin(54, 9, -27648.0) == 0.0 && lm::PatchMin(78, 9, -39936.0) == 0.0, "Europe: patch min per axis");
    int lo, hi;
    lm::PatchRange(11724, 10, lm::kWorldOrigin, 64, &lo, &hi);
    Check(lo == 54 && hi == 54, "crater range inside one patch");
    lm::PatchRange(11264, 10, lm::kWorldOrigin, 64, &lo, &hi);
    Check(lo == 53 && hi == 54, "crater range over a patch line");
    lm::PatchRange(16380, 100, lm::kWorldOrigin, 64, &lo, &hi);
    Check(lo == 63 && hi == 63, "crater range clamped at vanilla's east edge");
    lm::PatchRange(16380, 100, lm::kWorldOrigin, 128, &lo, &hi);
    Check(lo == 63 && hi == 64, "... and not on a 128 x 128 table");
    lm::PatchRange(-16400, 10, lm::kWorldOrigin, 64, &lo, &hi);
    Check(lo == 0 && hi == -1, "crater range wholly outside the grid is empty");
    lm::PatchRange(0, 10, -39936.0, 128, &lo, &hi);
    Check(lo == 77 && hi == 78, "crater range from the z origin");
}

void TestLtGrammar() {
    lm::ProbeRequest r;
    std::string err;
    Check(lm::ParseProbe(W({"lt", "probe", "0", "0"}), &r, &err, -27648.0, -39936.0) && r.px == 54 && r.pz == 78 && r.wx == 0.0 && r.wz == 0.0,
          "lt probe with a per-axis origin");
    Check(lm::ParseProbe(W({"lt", "patch", "54", "78"}), &r, &err, -27648.0, -39936.0) && r.wx == 0.0 && r.wz == 0.0, "lt patch with a per-axis origin");
    Check(lm::ParseProbe(W({"lt", "list"}), &r, &err) && r.list, "lt list");
    Check(lm::ParseProbe(W({"lt", "probe", "11724", "15088"}), &r, &err) && r.lod == 9 && r.px == 54 && r.pz == 61 && !r.by_patch,
          "lt probe X Z");
    Check(lm::ParseProbe(W({"lt", "probe", "-10120.5", "4536", "10"}), &r, &err) && r.lod == 10 && r.px == 6 && r.pz == 20, "lt probe X Z 10");
    Check(lm::ParseProbe(W({"lt", "patch", "12", "40"}), &r, &err) && r.by_patch && r.px == 12 && r.pz == 40 && r.wx == -10240.0,
          "lt patch PX PZ");
    Check(!lm::ParseProbe(W({"lt", "probe", "1", "2", "8"}), &r, &err), "LOD 8 refused");
    Check(!lm::ParseProbe(W({"lt", "patch", "1.5", "2"}), &r, &err), "fractional patch refused");
    Check(!lm::ParseProbe(W({"lt", "probe", "a", "2"}), &r, &err), "bad number refused");
    Check(!lm::ParseProbe(W({"lt"}), &r, &err) && err.find("usage") == 0, "lt alone = usage");
}

}  // namespace

int main() {
    TestDamageGrammar();
    TestCrcHash();
    TestCoords();
    TestBigWorldCoords();
    TestLtGrammar();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "all passed", g_failed);
    return g_failed ? 1 : 0;
}
