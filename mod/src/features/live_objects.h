#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace jc3mod::features::live_objects {

// D1 game-side commands for the editor's live features (docs/research/L1_live_link.md §3b, §4, §5e), called by
// harness::Dispatch with the command's words. All run as game_jobs on the post-sim point (after the physics step) and are
// quiet (no log line per call, so a 30 Hz stream does not fill jc3mod.log).
//
//   pick [U V [MAXDIST]] [@SEQ] ray from the camera that rendered the last frame (or, with @SEQ, the camera of live view
//                               frame SEQ: the picture the user clicked) through screen point (U, V) (0..1 from the
//                               top-left; default 0.5 0.5 = the crosshair), CPhysicsSystem::CastRay, layer 21.
//                               {"ok","hit","kind":"object"|"static"|"terrain","pos","normal","dist","oid","oid_raw","ud",
//                               "loc","cls","body","shape_key","ray","cam"}; kind object = a game object answered the
//                               hit (its <loc>:<oid48> addresses it); static = collision without a game object (an MDIC
//                               building, landscape pieces): position + body only; terrain = the terrain-only ray hits
//                               the same Havok body.
//   obj get <oid>               {"ok","found","oid","oid_raw","ud","cls","loc","xf":[16],"motion","has_body","attached",
//                               "children","route"} (route = how `obj move` would move it, or why it can't)
//   obj move <oid> <16 floats> [<oid> <16 floats> ...] [any]
//                               up to 64 objects per line, applied by one game-thread job (a group drag costs one frame,
//                               not one frame per object); n > 1 replies {"ok","n","moved","results":[per-oid replies]}.
//                               World matrix (row-major, row 3 = position, as the `.blo` `world` / base_edit `world`).
//                               CRigidObject family: the engine's own CRigidObject::InitTransform (vtable +0x90: T0/T1,
//                               the Havok body, and the model instance's render matrix + world box + culling entry); the
//                               route name still tells the motion type (rigid_static / _dynamic / _keyframed / _nobody);
//                               a dynamic prop's linear and angular velocity are zeroed on every move (it then falls from
//                               the new place like any dynamic object; the editor sends dynamic props on release only).
//                               Game-object children follow (their local transform x the new world).
//                               Other classes are refused unless `any` (then vtable +0x98, e.g. lights; the in-game check
//                               decides which classes are cleared). A burst for one object within a frame applies only
//                               the newest matrix (the older calls reply "coalesced"). {"ok","oid","cls","route",
//                               "children","orthonormalized"} (errors name the oid too). A key with a user-data word is
//                               found by one full map walk and cached; a miss walks at most once a second per object.
// <oid> = 12 hex digits (objectid48, objects.json / base_edit form) or <loc>:<oid48> (the loc part is only echoed).
std::string Handle(const std::vector<std::string>& args);
// `obj get` for many objects in ONE game-thread job (one frame, not one per object): the replies in the order of `oids`.
std::vector<std::string> GetMany(const std::vector<std::string>& oids);

// Game thread (post-sim): moves the live object `go` and its game-object children to world `xf` by the `obj move` routes with `any`
// (rigid family InitTransform, light, decal, effect, else SetTransform). Returns the route, or "" + *why when refused. No SEH here:
// the caller guards (house_live moves whole building locations this way).
std::string MoveTree(uint8_t* go, const float xf[16], std::string* why);
// Game thread: the world matrix of `go` (vtable +0xa8).
bool WorldOf(uint8_t* go, float xf[16]);

// Game thread (post-sim): the CGameObject sub-object of objectid48 `oid48` (the global object map's pointer), nullptr when it is not
// loaded; *cls = its class name. Uses the same key cache as `obj get` (ld_select's outline driver re-finds its object every frame).
uint8_t* FindLoaded(uint64_t oid48, std::string* cls);

// Game thread: the live object stored under exactly the object-map key `key` (oid_raw form; its own bucket only, no walk, no cache),
// nullptr when none. For per-frame checks of keys already known (live_roads' persistence watcher).
uint8_t* FindByKey(uint64_t key);

// Game thread: the global object map's key (objectid48 + user-data word, `oid_raw` form) of the live object `px` (one walk over the
// map), and its class name. False when `px` is not in the map (yet). Used by live_spawn for freshly spawned objects.
bool KeyOfLoaded(const uint8_t* px, uint64_t* key, std::string* cls);

// S3D-P (place_tool.cpp): objects a `pick` sees through, as oids (12 hex = objectid48, 16 hex = one exact instance). The in-game placer
// carries an object under the cursor: the ray must not hit the carried object itself. Empty = none (the default). Any thread.
void SetPickIgnore(const std::vector<std::string>& oids);
// The same for whole tree / bush collision patches (class CBreakableTreePatch): the placer wants the ground between the trees, not a trunk.
void SetPickSkipTrees(bool skip);

}  // namespace jc3mod::features::live_objects
