#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace jc3mod::features::obj_damage {

// Harness test helper `obj damage <oid> [AMOUNT|kill|state] [type] [armor]` (docs/harness.md): damages a placed object through the
// engine's own hit entry, so chaos rewards and settlement liberation run through real game logic (G4 outpost test).
//
// The target's OnDamage (primary vtable +0xa0) gets a CDamageMsg built the way CPhysicsGameObject::DoReactToHit builds one
// (ctor 0x1404f1fc0, Clear defaults, position = the object's, no damager, no impulse):
//   - a CRigidObject: CRigidObject::OnDamage 0x140cdd8f0 = InflictDamageOnDamageController (its up to 3 linked controllers'
//     OnDamage) + the entity's OnChildObjectDamaged, as a bullet hit on that part;
//   - a CDamageController: its own OnDamage 0x140bfb550 (CDamageable damage -> SetHealth -> OnDestroyed = on_destroy events);
//     once destroyed it passes the overflow / later hits to its first child CDamageController (the next stage);
//   - a CRigidObject without linked controllers (a prefab root): its first child CDamageController that is not destroyed.
// Reply {"ok","oid","cls","via","type","amount","hits","before":{state},"after":{state}}; state = {"rigid":{oid,cls,destroyed}?,
// "controllers":[{oid,cls,health,max,min,destroyed,was_destroyed,invulnerable}]} (the chain the hit can reach).
// Game thread job (post-sim), SEH-guarded like every job. Called by harness::Dispatch for `obj damage`.
std::string Handle(const std::vector<std::string>& args);

}  // namespace jc3mod::features::obj_damage
