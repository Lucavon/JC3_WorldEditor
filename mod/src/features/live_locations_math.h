#pragma once
// LO-1 / LO-2 pieces that need no game (live_locations.cpp + the offline test mod/tests/lo12_test.cpp): the `lo` grammar, the
// engine's in-memory runtime container (what CExportedEntity holds after CEntityResourceLoader parsed a bundle's `.epe`), the
// id walk for the duplicate-key check, the loader's state from its flags, and the container erase.
//
// Runtime container (traced: CPlayerSpawnManager::EntityLoaded 0x140b14980, CSpawnFactoryImpl::Spawn 0x140f09a90, the user-data
// patch FUN_14047f410; docs/research/LO_live_objects.md §11b): a CRuntimeContainer is {base, node}; a node is 12 bytes
// {u32 name hash, u32 data offset, u16 property count, u16 child count}; at base + offset: `count` packed 9-byte variants
// {u32 name hash, u32 value, u8 type} sorted by hash, then (aligned to 4) the child nodes, 12 bytes each. Inline types
// (1 uint, 2 float) keep the value in the variant; the others (3 string, 8 matrix, 13 objectid = 8 bytes, 14 event pairs
// {u32 n, n x 8 bytes}) keep an offset from base.
#include <cstdint>
#include <cstdlib>
#include <cmath>
#include <cstring>
#include <string>
#include <vector>

namespace jc3mod::live_locations_math {

constexpr uint32_t kClassHashProp = 0xD04059E6;  // _class_hash (uint): the factory's class key (CSpawnFactoryImpl::Spawn)
constexpr uint32_t kClassProp = 0x1473B179;      // _class (string): hashed with hashlittle when _class_hash is missing
constexpr uint32_t kWorldProp = 0x6CA6D4B9;      // world (matrix)
constexpr uint32_t kNodeIdProp = 0xCFFF8405;     // _object_id (objectid): the object map key
constexpr uint8_t kTypeMatrix = 8, kTypeString = 3, kTypeObjectId = 13, kTypeEvents = 14;

struct Node {
    uint32_t name, offset;
    uint16_t props, children;
};
static_assert(sizeof(Node) == 12, "runtime container node");

// The variant for `hash` on `node` (nullptr when absent). Linear: nodes have a few dozen properties.
inline const uint8_t* FindProp(const uint8_t* base, const Node* node, uint32_t hash) {
    if (!node || !node->props) return nullptr;
    const uint8_t* p = base + node->offset;
    for (unsigned i = 0; i < node->props; ++i, p += 9) {
        uint32_t h;
        memcpy(&h, p, 4);
        if (h == hash) return p;
    }
    return nullptr;
}
inline uint32_t PropValue(const uint8_t* v) {
    uint32_t x;
    memcpy(&x, v + 4, 4);
    return x;
}
inline uint8_t PropType(const uint8_t* v) { return v[8]; }

inline const Node* Child(const uint8_t* base, const Node* node, unsigned i) {
    if (!node || i >= node->children) return nullptr;
    const uintptr_t first = (reinterpret_cast<uintptr_t>(base) + node->offset + 9u * node->props + 3) & ~uintptr_t(3);
    return reinterpret_cast<const Node*>(first + 12u * i);
}

// Pointer into the container's data for a matrix property (16 floats, writable: the loader's own copy), nullptr if absent.
inline float* MatrixProp(const uint8_t* base, const Node* node, uint32_t hash = kWorldProp) {
    const uint8_t* v = FindProp(base, node, hash);
    if (!v || PropType(v) != kTypeMatrix) return nullptr;
    return reinterpret_cast<float*>(const_cast<uint8_t*>(base) + PropValue(v));
}

inline const char* StringProp(const uint8_t* base, const Node* node, uint32_t hash) {
    const uint8_t* v = FindProp(base, node, hash);
    if (!v || PropType(v) != kTypeString) return nullptr;
    return reinterpret_cast<const char*>(base + PropValue(v));
}

// The 8-byte objectid value (SObjectID as the object map keys it), 0 when absent / not an objectid.
inline uint64_t ObjectIdProp(const uint8_t* base, const Node* node, uint32_t hash = kNodeIdProp) {
    const uint8_t* v = FindProp(base, node, hash);
    if (!v || PropType(v) != kTypeObjectId) return 0;
    uint64_t k;
    memcpy(&k, base + PropValue(v), 8);
    return k;
}

// Every non-zero `_object_id` of the subtree (the keys SetProperties will put into the object map), depth-first.
inline void CollectIds(const uint8_t* base, const Node* node, std::vector<uint64_t>* out, int depth = 0) {
    if (!node || depth > 16 || out->size() > 4096) return;
    if (const uint64_t k = ObjectIdProp(base, node)) out->push_back(k);
    for (unsigned i = 0; i < node->children; ++i) CollectIds(base, Child(base, node, i), out, depth + 1);
}

inline unsigned CountTree(const uint8_t* base, const Node* node, int depth = 0) {
    if (!node || depth > 16) return 0;
    unsigned n = 1;
    for (unsigned i = 0; i < node->children; ++i) n += CountTree(base, Child(base, node, i), depth + 1);
    return n;
}

// --- loader -----------------------------------------------------------------------------------------------------------------

// CEntityResourceLoader (0x53a0) flags, read each poll: +0x529d failed (CResourceLoader::LoadError sets it), +0x52f0 / +0x5308
// entries total / processed (FUN_140510a50: processed < total = still creating), +0x52a0 / +0x52c8 streamer requests (SARC, TOC;
// FUN_140510840: both 0 = no request in flight, the loader may be deleted), +0x5398 CExportedEntity* (+0x18 loaded, set by the
// loader's AllObjectsLoaded override FUN_14047f3e0).
struct LoaderFlags {
    bool failed = false, creating = false, requests = false, entity = false, entity_loaded = false;
};
enum class LoadState { kLoading, kLoaded, kFailed };
// CEntityProvider<CPlayerSpawnManager>::Update's test: done = not failed, nothing left to create, an entity that says loaded.
inline LoadState StateOf(const LoaderFlags& f) {
    if (f.failed) return LoadState::kFailed;
    if (!f.creating && f.entity && f.entity_loaded) return LoadState::kLoaded;
    return LoadState::kLoading;
}

// --- container ---------------------------------------------------------------------------------------------------------------

// vector<shared_ptr<CGameObject>> element = {px, pn}. Erase element `i` of [begin, end) the way std::vector::erase does (move the
// tail down one slot); returns the removed element in out[2]. The caller then sets end -= 16 and releases the removed reference.
inline bool EraseAt(uintptr_t* begin, size_t count, size_t i, uintptr_t out[2]) {
    if (i >= count) return false;
    out[0] = begin[2 * i];
    out[1] = begin[2 * i + 1];
    memmove(begin + 2 * i, begin + 2 * (i + 1), (count - i - 1) * 2 * sizeof(uintptr_t));
    return true;
}

// world of a root = its world in the bundle (built at the origin) x the editor's pose; no pose = the bundle's world.
inline void RootWorld(const float bundle_world[16], const float* pose, float out[16]) {
    if (!pose) {
        memcpy(out, bundle_world, 16 * sizeof(float));
        return;
    }
    for (int r = 0; r < 4; ++r) {
        for (int c = 0; c < 4; ++c) {
            float s = 0;
            for (int k = 0; k < 4; ++k) s += bundle_world[r * 4 + k] * pose[k * 4 + c];
            out[r * 4 + c] = s;
        }
    }
}

// LO-3 instances: the engine's FixProperties (0x14047f410, what LoadExportedEntity and the spawn factory run with a fresh
// GetNextUniqueObjectUserData word) gives every objectid / event token whose user data is non-zero the new word; ids with user
// data 0 stay. The key an id of the bundle gets in the object map after FixProperties(ud).
inline uint64_t RekeyUd(uint64_t key, uint16_t ud) {
    if (!(key >> 48)) return key;
    return (key & 0x0000ffffffffffffull) | (static_cast<uint64_t>(ud) << 48);
}

// row-major 4x4 product a x b (the .blo `world` convention: row vectors, row 3 = position)
inline void Mul44(const float a[16], const float b[16], float out[16]) {
    float t[16];
    for (int r = 0; r < 4; ++r) {
        for (int c = 0; c < 4; ++c) {
            float s = 0;
            for (int k = 0; k < 4; ++k) s += a[r * 4 + k] * b[k * 4 + c];
            t[r * 4 + c] = s;
        }
    }
    memcpy(out, t, sizeof t);
}

// Inverse of a rigid row-major world (rotation rows + position row): R^T and -p R^T. Bundle worlds are built at the origin with
// yaw 0 (live_ee.py), so they are rigid; a scale lives in the model, not in the matrix.
inline void InvertRigid(const float m[16], float out[16]) {
    float t[16] = {};
    for (int r = 0; r < 3; ++r) {
        for (int c = 0; c < 3; ++c) t[r * 4 + c] = m[c * 4 + r];
    }
    for (int c = 0; c < 3; ++c) t[12 + c] = -(m[12] * t[0 * 4 + c] + m[13] * t[1 * 4 + c] + m[14] * t[2 * 4 + c]);
    t[15] = 1.0f;
    memcpy(out, t, sizeof t);
}

// LO-4: the pose a registry entry keeps when its root (bundle world `bw`) was moved live to world `m`: RootWorld(bw, pose) = m.
inline void PoseFromMoved(const float bw[16], const float m[16], float pose[16]) {
    float inv[16];
    InvertRigid(bw, inv);
    Mul44(inv, m, pose);
}

// --- grammar -----------------------------------------------------------------------------------------------------------------

// A location of our own builder: world.bin titles are paths, ours live in locations/world_locations/jc3mod_<project>/ (vanilla
// ones are refused until LO-6).
inline bool IsOwnTitle(const std::string& title) { return title.rfind("locations/world_locations/jc3mod_", 0) == 0; }

// LOCATION as typed: the whole title, or its last path part(s) ("island_props", "jc3mod_island/island_props").
inline bool TitleMatches(const std::string& title, const std::string& want) {
    if (want.empty()) return false;
    if (title == want) return true;
    return title.size() > want.size() && title.compare(title.size() - want.size(), want.size(), want) == 0 &&
           title[title.size() - want.size() - 1] == '/';
}

// A bundle path as the VFS takes it: relative, forward slashes, no "..", ends in .ee (live_ee.py writes them).
inline bool ValidBundlePath(const std::string& p, std::string* err) {
    if (p.empty() || p.size() > 200) return *err = "bundle path empty or too long", false;
    if (p[0] == '/' || p[0] == '\\' || p.find(':') != std::string::npos) return *err = "bundle path must be relative to the game's VFS (e.g. editor/live/x.ee)", false;
    if (p.find("..") != std::string::npos) return *err = "bundle path must not contain ..", false;
    if (p.size() < 4 || p.compare(p.size() - 3, 3, ".ee") != 0) return *err = "bundle path must end in .ee (tools/editor/live_ee.py)", false;
    for (char c : p) {
        if (static_cast<unsigned char>(c) < 0x20 || c == '"') return *err = "bad character in bundle path", false;
    }
    return true;
}

struct Command {
    enum Kind { kNone, kLoad, kDelete, kAdd, kRm, kList, kStats, kForget, kClear, kRekey } kind = kNone;
    std::string path;      // load / add (a path, or "" when `req` names a loaded bundle: "@REQ")
    int req = 0;           // delete REQ, add @REQ
    std::string location;  // add
    bool has_pose = false;
    float pose[16] = {};
    std::vector<uint64_t> keys;  // rm: object map keys (12 digits = objectid48 with user data 0)
    unsigned timeout_ms = 20000;  // load / add: how long the command waits for the bundle
    // add options (LO-3 / LO-4): inst = a fresh user-data word per add (GetNextUniqueObjectUserData + FixProperties: one bundle,
    // any number of instances); keep = a registry entry (re-added when its location streams in again; also registers an add into
    // a location that is not loaded); replace = live objects holding the bundle's ids are removed first; tag=TEXT = a name the
    // caller gives the entry (the editor's entity id), listed and usable by `lo forget` / `lo rm`; each = a registry entry per root
    // object of the bundle, so one of them can be removed or replaced alone (the pieces of a road drawn live).
    bool inst = false, keep = false, replace = false, each = false;
    bool handover = false;  // rm tag=TEXT handover: the same objects come back from the installed files at once (a settle), so the asphalt of their roads stays
    std::string tag;
    std::string what;  // forget: all | a key | a location (title or its last part) | tag=TEXT
    std::vector<uint64_t> rekey;  // rekey: OLD, NEW, OLD, NEW ... (object map keys)
};

inline bool ParseUint(const std::string& s, unsigned* out) {
    if (s.empty() || s.size() > 9) return false;
    for (char c : s) {
        if (c < '0' || c > '9') return false;
    }
    *out = static_cast<unsigned>(strtoul(s.c_str(), nullptr, 10));
    return true;
}

// 1..12 hex digits = objectid48 (user data 0, as the build writes it), 13..16 = a full map key.
inline bool ParseKey(const std::string& s, uint64_t* key) {
    const size_t colon = s.rfind(':');
    const std::string h = colon == std::string::npos ? s : s.substr(colon + 1);
    if (h.empty() || h.size() > 16) return false;
    uint64_t v = 0;
    for (char c : h) {
        const int d = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
        if (d < 0) return false;
        v = v << 4 | static_cast<uint64_t>(d);
    }
    if (h.size() <= 12) {  // objectid48 -> key (pick_math::KeyFromOid48 with user data 0)
        const uint64_t a = (v >> 16) & 0xffffffffull, lo = v & 0xffff;
        v = a | (lo << 32);
    }
    *key = v;
    return true;
}

inline const char* Usage() {
    return "usage: lo load PATH [TIMEOUT_MS] | lo delete REQ | lo add LOCATION PATH|@REQ [M0..M15] [inst] [keep] [replace] [each] [tag=TEXT] | "
           "lo rm KEY [KEY ...]|tag=TEXT [handover] | lo forget all|KEY|LOCATION|tag=TEXT | lo clear | lo rekey OLD NEW [OLD NEW ...] | lo list | lo stats";
}

inline bool Parse(const std::vector<std::string>& a, Command* c, std::string* err) {
    *c = Command();
    const std::string sub = a.size() > 1 ? a[1] : "";
    if (sub == "list" && a.size() == 2) return c->kind = Command::kList, true;
    if (sub == "stats" && a.size() == 2) return c->kind = Command::kStats, true;
    if (sub == "load" && (a.size() == 3 || a.size() == 4)) {
        c->kind = Command::kLoad;
        c->path = a[2];
        if (a.size() == 4 && (!ParseUint(a[3], &c->timeout_ms) || c->timeout_ms < 100 || c->timeout_ms > 120000))
            return *err = "lo load: TIMEOUT_MS must be 100..120000", false;
        return ValidBundlePath(c->path, err);
    }
    if (sub == "delete" && a.size() == 3) {
        unsigned r = 0;
        if (!ParseUint(a[2], &r) || !r) return *err = "lo delete: REQ must be a request number", false;
        c->kind = Command::kDelete;
        c->req = static_cast<int>(r);
        return true;
    }
    if (sub == "add" && a.size() >= 4) {
        c->kind = Command::kAdd;
        c->location = a[2];
        if (a[3].size() > 1 && a[3][0] == '@') {
            unsigned r = 0;
            if (!ParseUint(a[3].substr(1), &r) || !r) return *err = "lo add: @REQ must name a request number", false;
            c->req = static_cast<int>(r);
        } else {
            c->path = a[3];
            if (!ValidBundlePath(c->path, err)) return false;
        }
        size_t i = 4;
        if (a.size() >= 20) {  // a pose = 16 numbers; an option word is no number
            char* end = nullptr;
            strtof(a[4].c_str(), &end);
            if (end && !*end && !a[4].empty()) {
                c->has_pose = true;
                for (int k = 0; k < 16; ++k) {
                    end = nullptr;
                    c->pose[k] = strtof(a[4 + k].c_str(), &end);
                    if (!end || *end || !std::isfinite(c->pose[k])) return *err = "lo add: bad matrix value " + a[4 + k], false;
                }
                i = 20;
            }
        }
        for (; i < a.size(); ++i) {
            const std::string& o = a[i];
            if (o == "inst") c->inst = true;
            else if (o == "keep") c->keep = true;
            else if (o == "replace") c->replace = true;
            else if (o == "each") c->each = true;
            else if (o.rfind("tag=", 0) == 0 && o.size() > 4 && o.size() <= 64) c->tag = o.substr(4);
            else return *err = "lo add: unknown option '" + o + "' (a pose needs all 16 numbers; options: inst keep replace each tag=TEXT)", false;
        }
        if (c->inst && c->replace) return *err = "lo add: inst makes new ids, replace is for a bundle's fixed ids: use one", false;
        if (c->each && (!c->keep || c->inst)) return *err = "lo add: each is one registry entry per object of the bundle: it needs keep and the bundle's own ids (no inst)", false;
        return true;
    }
    if (sub == "forget" && a.size() == 3) {
        c->kind = Command::kForget;
        c->what = a[2];
        return true;
    }
    if (sub == "clear" && a.size() == 2) return c->kind = Command::kClear, true;
    if (sub == "rekey" && a.size() >= 4 && a.size() % 2 == 0 && a.size() <= 2 + 2 * 256) {
        c->kind = Command::kRekey;
        for (size_t i = 2; i < a.size(); ++i) {
            uint64_t k = 0;
            if (!ParseKey(a[i], &k) || !k) return *err = "lo rekey: " + a[i] + " is not an object key (1..16 hex digits)", false;
            c->rekey.push_back(k);
        }
        return true;
    }
    if (sub == "rm" && (a.size() == 3 || (a.size() == 4 && a[3] == "handover")) && a[2].rfind("tag=", 0) == 0 && a[2].size() > 4) {
        c->kind = Command::kRm;
        c->tag = a[2].substr(4);
        c->handover = a.size() == 4;
        return true;
    }
    if (sub == "rm" && a.size() >= 3 && a.size() <= 2 + 512) {
        c->kind = Command::kRm;
        for (size_t i = 2; i < a.size(); ++i) {
            uint64_t k = 0;
            if (!ParseKey(a[i], &k)) return *err = "lo rm: KEY must be 1..16 hex digits (objectid48 or a full map key)", false;
            c->keys.push_back(k);
        }
        return true;
    }
    *err = Usage();
    return false;
}

}  // namespace jc3mod::live_locations_math
