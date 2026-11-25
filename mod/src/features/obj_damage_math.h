#pragma once

// Pure pieces of `obj damage` (features/obj_damage.cpp): the command grammar and the CDamageMsg flag word. No game, no Windows;
// tested by mod/tests/lt0_test.cpp.

#include <cstdint>
#include <cstdlib>
#include <string>
#include <vector>

namespace jc3mod::obj_damage_math {

// CDamageMsg::<unnamed-tag> (May PDB): DMG_TYPE_* bits and DMG_PROP_IGNORE_ARMOR. CDamageMsg::Clear leaves 1 (UNKNOWN);
// CPhysicsGameObject::DoReactToHit uses IMPACT (0x10); CRigidObject::OnDamage looks at the damager for IMPACT hits only.
constexpr uint32_t kTypeUnknown = 1, kTypeBullet = 2, kTypeBulletHeavy = 4, kTypeExplosion = 8, kTypeImpact = 0x10, kTypeFire = 0x20,
                   kTypeMelee = 0x40;
constexpr uint32_t kPropIgnoreArmor = 0x800000;
constexpr int kMaxAmount = 30000;   // m_Damage is a short; CDamageable doubles it on some difficulty (clamped to 0x7fff)
constexpr int kDefaultAmount = 100;
constexpr int kKillAmount = 30000;
constexpr int kMaxKillHits = 8;     // a kill re-sends while the controller chain still has a live stage

struct Request {
    std::string oid;          // the OID word as given (12 hex, 16 hex or <loc>:<oid48>)
    bool state_only = false;  // `obj damage OID state`: report only
    bool kill = false;
    int amount = kDefaultAmount;
    uint32_t flags = kTypeBullet;
    std::string type = "bullet";
};

inline uint32_t TypeFlags(const std::string& t) {
    if (t == "bullet") return kTypeBullet;
    if (t == "heavy") return kTypeBulletHeavy;
    if (t == "explosion") return kTypeExplosion;
    if (t == "impact") return kTypeImpact;
    if (t == "fire") return kTypeFire;
    if (t == "melee") return kTypeMelee;
    if (t == "unknown") return kTypeUnknown;
    return 0;
}

inline const char* Usage() {
    return "usage: obj damage <oid> [AMOUNT|kill|state] [bullet|heavy|explosion|impact|fire|melee|unknown] [armor]  "
           "(AMOUNT 1..30000, default 100 bullet; kill = 30000 explosion ignoring armor, re-sent until the damage chain is destroyed; "
           "armor = let the target's armor reduce a kill too)";
}

// a = the command's words ("obj", "damage", ...). False + *err on a bad line.
inline bool Parse(const std::vector<std::string>& a, Request* r, std::string* err) {
    *r = Request{};
    if (a.size() < 3 || a.size() > 6 || a[0] != "obj" || a[1] != "damage") return *err = Usage(), false;
    r->oid = a[2];
    size_t i = 3;
    bool typed = false, armor = false;
    if (i < a.size()) {
        const std::string& w = a[i];
        if (w == "kill") {
            r->kill = true, ++i;
        } else if (w == "state") {
            r->state_only = true, ++i;
        } else if (!w.empty() && w[0] >= '0' && w[0] <= '9') {
            char* end = nullptr;
            const long v = strtol(w.c_str(), &end, 10);
            if (!end || *end || v < 1 || v > kMaxAmount) return *err = "obj damage: AMOUNT must be 1..30000, got '" + w + "'", false;
            r->amount = static_cast<int>(v), ++i;
        }
    }
    for (; i < a.size(); ++i) {
        if (r->state_only) return *err = "obj damage: 'state' takes no more words", false;
        if (a[i] == "armor") {
            if (armor) return *err = Usage(), false;
            armor = true;
            continue;
        }
        const uint32_t f = TypeFlags(a[i]);
        if (!f || typed) return *err = "obj damage: unknown word '" + a[i] + "'; " + Usage(), false;
        typed = true, r->flags = f, r->type = a[i];
    }
    if (r->kill) {
        r->amount = kKillAmount;
        if (!typed) r->flags = kTypeExplosion, r->type = "explosion";
        if (!armor) r->flags |= kPropIgnoreArmor;
    } else if (armor) {
        return *err = "obj damage: 'armor' only goes with kill (an AMOUNT hit always goes through armor)", false;
    }
    return true;
}

}  // namespace jc3mod::obj_damage_math
