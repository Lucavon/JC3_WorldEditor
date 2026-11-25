#pragma once
// Static buildings (MDIC instances) for the in-game selection (docs/research/GZ_ingame_gizmos.md §5): finding the instance under a
// pick hit, reading its matrix, hiding / showing it, and the half-translucent drag ghost. An MDIC piece has no game object; it is a
// CModelInstance in its location's CModelCollection (CLocation+0x68: +8 count, +0x10 CModelInstance** in .mdic file order). Id
// "<loc>#fl<i>" / "<loc>#nl<i>" (sel_state.h). Everything here runs on the game thread (post-sim job) and is guarded by SEH.
//
// The hit -> instance step does not use the Havok shape key (inferred layout): the instance whose world AABB (mi+0x30 min, +0x3c max; ctor 0x14031fad0) contains the
// hit point (0.35 m slack), smallest volume first. Offline-written; every offset is a GAME REQUEST (GZ-5a..c).
#include <cstdint>
#include <string>

namespace jc3mod::features::ld_static {

struct Hit {
    std::string loc, set;  // location title, "fl" | "nl"
    int index = -1;
    int candidates = 0;    // instances whose box contained the point
};
// The static instance at world point `pos` (a `pick` hit of kind static).
bool Resolve(const float pos[3], Hit* out);

// The live CModelInstance of a static id, nullptr when its location is not loaded / the index is out of range.
uint8_t* Instance(const std::string& id);

// World matrix (row-major, rows = axes, row 3 = position) of the instance from its render slot. False when it fails the sanity check
// against the instance's world AABB (then xf is the identity at the box centre, so the gizmo still has a pivot).
bool ReadMatrix(uint8_t* mi, float xf[16], bool* from_matrix);

// Hide / show through the model instance manager (render only: the collision stays until Build + Sync).
bool SetShown(uint8_t* mi, bool shown);

// The drag ghost: a second instance of the same model at `xf`, half translucent. Create returns nullptr on failure.
uint8_t* CreateGhost(uint8_t* mi, const float xf[16]);
void MoveGhost(uint8_t* ghost, const float xf[16]);
void ReassertGhost(uint8_t* ghost);  // opacity / flags again (the LOD fade rewrites them)
void FreeGhost(uint8_t* ghost);

// Instance CModelInstance fields for the outline driver: the same writes as for a prop's instance.

}  // namespace jc3mod::features::ld_static
