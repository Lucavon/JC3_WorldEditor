#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace jc3mod::features::live_locations {

// S3D-G: the top-level rigid objects (CRigidObject family) of our own loaded locations (title contains "jc3mod") whose position lies
// in the world X / Z box: object id (48 bits) + position. Read-only, a game job at the location-update point; false = not answered
// in timeout_ms (no world, or the game is busy). The sculpt tool asks it after a stroke: which placed objects did it bury or undercut.
struct RigidPos {
    uint64_t oid48 = 0;
    uint32_t ud = 0;  // the key's user-data word: every object of one live copy (`lo add ... inst`) shares it, built objects have 0
    float pos[3] = {};
};
bool RigidObjectsInBox(float x0, float z0, float x1, float z1, std::vector<RigidPos>* out, unsigned timeout_ms = 1000);

// LO-0: read-only probe of loaded locations and the objects they own (docs/research/LO_live_objects.md §2, §8). Gated by
// `[live_locations] enabled` (on unless 0, config::Gate; read per command, so it is live). Strictly read-only: every engine
// pointer is read through an SEH-guarded copy (a wrong offset becomes a null / false field, never a crash); the only engine
// call is the object map's lock. Runs as a game job at the location-update point (kLocationUnload: the location system's own
// thread and point, so no load / unload / post-load step of a CLocation runs meanwhile).
//
//   loc list [FILTER]             the location system's loaded list (ctx +0x1068): per SLocationInfo title, type, flags,
//                                 async-deleting count (+0x10) and its CLocation (+0x18): vtable check (CLocation 0x142381fe8),
//                                 back pointer (+0xc0 == info), load state (+0xc: 0 unloaded .. 4 loaded, 5 unloading, 6
//                                 failed), CLocation type (+0xa0), filename (+0xc8), top-level object count / capacity of
//                                 m_ObjectContainer (+0x18), resource loader (+0x10: filename +0x110, instance set +0x08
//                                 counts), model collection (+0x68), occluders (+0x70), resource cache (+0x80, == the global
//                                 [0x142f17138]?). Header: release list (ctx +0x10a8) size, the global cache.
//   loc objects NAME [MAX]        for every loaded info whose title contains NAME: its container's top-level objects (first MAX,
//                                 default 100, at most 400): class, objectid48 + user data (+0xa6), entity id (+0xae), owner
//                                 (+0x50 == info?), the object map's entry for its key (this object / another / none), shared
//                                 use count, children (recursive count), flags (+0xc4 inited / being deleted), position;
//                                 CRigidObject family: model, model instance, physics instance pointers set. Then one map walk:
//                                 how many live objects name this info as owner, and how many of them the container tree
//                                 does not reach (the "only top-level objects are in the container" check).
std::string Handle(const std::vector<std::string>& args);

// LO-1 / LO-2 (docs/research/LO_live_objects.md §3.3, §4, §6, §11b): objects added to a loaded location through the engine's own
// loading path. Gate `[live_locations] enabled` for list / stats, plus `add` for everything that writes (both on unless 0, config::Gate). Every
// engine touch is a game job at the location-update point (kLocationUnload), every engine call SEH-guarded (a fault = an error
// reply; a half-built object is then kept unreleased rather than freed). The command waits (pipe / link thread), polling.
//
//   lo load PATH [TIMEOUT_MS]   a CEntityResourceLoader on the bundle PATH (VFS path of a tools/editor/live_ee.py bundle, e.g.
//                               editor/live/test/stub.ee) into the global resource cache; waits for loaded / failed (default
//                               20 s). {"ok","loader":{"req","state","ms","roots" (top-level nodes of its .epe),"set":{"pfx",
//                               "resources","handles"} (the loader's SResourceInstanceSet),"objects","alive","path"}}.
//                               Failure / timeout: the loader is stopped and deleted, error reply.
//   lo delete REQ               stop + delete the loader (refused while objects created from it are alive; waits for its
//                               streamer requests and 0.5 s after its objects expired).
//   lo add LOCATION PATH|@REQ [M0..M15]
//                               create the bundle's objects into the loaded near location LOCATION (title or its last part,
//                               e.g. island_props; own jc3mod_ locations only, vanilla refused until LO-6, state 4 only) as
//                               the location loader does: CreateObject -> SetProperties (owner = the location's info, the
//                               object map entry under the bundle's ids) -> CreateHierarchy -> InitTransform -> post-init,
//                               then push into the location's object container. PATH loads it first (or reuses a loaded
//                               loader of that path). Pose = row-major world matrix (row 3 = position) applied to each root's
//                               bundle world (built at the origin); without it the bundle's own worlds. Refused when any id
//                               of the bundle is in use by a live object. {"ok","req","roots","added","container","loc",
//                               "objects":[{"root","oid","oid_raw","ud","px","tree","owner_ok","in_map","uses","cls"}]}.
//   lo rm KEY                   erase a top-level object of a loaded own location from its container (the single-object
//                               step of the engine's unload): its shared_ptr released -> deleter -> QueueDeletion. KEY =
//                               objectid48 (12 hex, user data 0) or a full 16-digit map key. {"ok","oid","container",
//                               "ours","alive","async_deleting","cls","loc"}.
//   lo list                     loaders with their added objects (alive / removed).
//   lo stats                    {"loaders_live","loading","loaders_created","loaders_deleted","loads_failed","objects_added",
//                               "objects_removed","objects_alive","create_faults","kept_unreleased","private_bytes",
//                               "working_set"}: the 20x load / delete leak check.
//   lo add ... [inst] [keep] [replace] [each] [tag=TEXT]   (LO-3 / LO-4)
//                               inst: a fresh user-data word for this add (GetNextUniqueObjectUserData + FixProperties, as the
//                               engine does per spawn): one bundle, any number of instances, every one with its own keys (ids
//                               the bundle writes with user data 0 keep it: tools/editor/live_ee.py --ids instance marks them).
//                               keep: registered (below). replace: live objects that hold the bundle's ids are removed first
//                               (a bundle written with the build's ids), and so are the older registry entries and kept road edits
//                               (`rl set`) of those ids: sending the same bundle again changes nothing. each (with keep, not inst):
//                               one registry entry per root object ("regs" instead of "reg"), so a later `lo rm` / `lo add ...
//                               replace` of one of them leaves the others kept: the pieces of a road drawn live share one bundle.
//                               tag: a name for the entry (the editor's entity id).
//                               With keep and a full own title that is not loaded (or still loading): registered only, reply
//                               {"ok","pending":true,"keys"} (the objects come when it is loaded). The reply has "ud" and "reg".
//   lo rm KEY [KEY ...] | tag=TEXT [handover]   also drops the registry entries of KEY / TAG (KEY not alive but registered: forgotten, ok) and
//                               their kept road edits. Several KEYs go in one job (one frame): {"ok" (every one),"removed",
//                               "results":[a reply per KEY]}. The asphalt of a road among them goes too (live_roads::RoadsGone), but not with
//                               `handover`: the settle's, where the installed files bring the same roads right after.
//   lo forget all|KEY|LOCATION|tag=TEXT   registry entries dropped; their objects stay until their location unloads.
//   lo clear                    every registered add removed from the game and forgotten.
// Registry (LO-4): a kept add is created again (same keys, same pose, the word stays reserved) each time its location is loaded
// again, from a per-frame tick at kLocationUnload; an object destroyed in the game comes back with the next load, as a file
// object does. `reload locations` of its location forgets it (OnReloadFlagged: the installed files are the truth then). A live
// move (`obj move` of its first root) updates its pose (NoteMoved). Loaders made by `lo add PATH` are deleted by the tick once
// no entry holds them and no object of them is alive. Event {"ev":"lo","what":"readd","ok","reg","tag","keys"|"error"}.
// Not yet: vanilla locations (LO-6).
std::string HandleLo(const std::vector<std::string>& args);

// location_reload.cpp: `reload locations` flagged `title` (its files are reloaded): registry entries of it are forgotten.
void OnReloadFlagged(const char* title);

// Is a location being loaded or unloaded? Game thread, the location update.
bool Streaming();
// live_objects.cpp: a live `obj move` of object `key` to world `m`: a registry entry whose first root it is keeps that pose.
void NoteMoved(uint64_t key, const float m[16]);

}  // namespace jc3mod::features::live_locations
