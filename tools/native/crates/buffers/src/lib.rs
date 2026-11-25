//! Patch buffers and collision (RS-5): the order, the atlas places and the groups of a patch, its Indices, Vertices, Vertices2, QuadInfos, TriangleIndices and
//! GroupTriIndices, the cull buckets and the bounding box, and the Havok physics packfile of a LOD 9 patch, with the zlib level 9 of every buffer.
//!
//! Python mirrored (listed in `reference.lock`): `terrain_mesh_adaptive._pack`, `write_mesh` (what runs before and after its per-quad loop, RS-3's),
//! `terrain_gen.build_patch` (the same for the grid path), `build_collision`, `terrain_physics.build_tree` and `build_packfile`.
//! The calls, in the order a patch makes them:
//!
//! 1. `plan_adaptive(&ControlMesh, &fan_polygons, &Params)` or `plan_grid(&GridMesh, &Params)` gives a [`Layout`]: rank, atlas place, group, triangle starts, the
//!    fan centres. RS-3's per-quad loop reads it.
//! 2. `assemble(&Layout, &PatchOut, &Params)` gives the [`Buffers`] from the loop's per-quad results. `Buffers::compressed()` is what the A[uint8] arrays hold.
//! 3. `collision::build_collision(&tri_boxes, &ids, &template)` gives the physics packfile (LOD 9).
//!
//! A guard of the Python (a `raise SystemExit` that `write_patch_ladder` or the patch's failure depends on) is a `KernelError::Refused` here; Python then
//! builds that patch and raises the real message.

pub mod buffers;
pub mod collision;
pub mod layout;

pub use buffers::{assemble, Bucket, Buffers, PatchOut, QuadOut, Sizes};
pub use layout::{pack, plan_adaptive, plan_adaptive_with, plan_grid, quad_metric, uv, FanKind, FanRec, FanVertex, GridMesh, Layout};

/// The module constants the Python reads (`tg.ATLAS_W`, `PITCH`, `TILE`, the `LIMIT_*`, `MAX_QUADS`, `SPHERE_CODES`, `XZ_PACK`, `YQ`, `worldlayout.world_box()`).
/// `reference()` holds the values of the reference; `reference.lock` tracks the constants, so a change in the Python switches the kernel off before it can
/// matter.
#[derive(Clone, Debug)]
pub struct Params {
    pub atlas_w: u32,
    pub pitch: u32,
    pub tile: u8,
    pub limit_atlas_h: u32,
    pub limit_texels: u32,
    pub limit_buckets: usize,
    pub max_quads: usize,
    /// The keys of `SPHERE_CODES`: the tile edges a LOD 9 quad may have.
    pub sphere_tiles: [u8; 4],
    pub skirt: f64,
    /// `terrain_mesh_adaptive.YQ`.
    pub yq: f64,
    /// `worldlayout.world_box()`: x0, z0, x1, z1.
    pub world_box: [f64; 4],
}

impl Params {
    pub fn reference(world_box: [f64; 4]) -> Params {
        Params {
            atlas_w: 512,
            pitch: 18,
            tile: 17,
            limit_atlas_h: 496,
            limit_texels: 442368,
            limit_buckets: 955,
            max_quads: 8192,
            sphere_tiles: [3, 5, 9, 17],
            skirt: 64.0,
            yq: 4352.0 / 65535.0,
            world_box,
        }
    }

    /// `terrain_mesh.XZ_PACK[lod]`: (offset, range, divisor) of the raw u16 X and Z.
    pub fn xz_pack(&self, lod: u8) -> (f64, f64, f64) {
        match lod {
            9 => (-128.0, 1024.0, 65536.0),
            10 => (-256.0, 1536.0, 65535.0),
            11 => (-512.0, 3072.0, 65535.0),
            12 => (-1024.0, 6144.0, 65535.0),
            _ => (-2048.0, 12288.0, 65535.0),
        }
    }

    /// `worldlayout.patch_origin(px, pz, size)`: the world layout's origin is the corner of the world box.
    pub fn patch_origin(&self, px: i32, pz: i32, size: f64) -> (f64, f64) {
        (self.world_box[0] + px as f64 * size, self.world_box[1] + pz as f64 * size)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn links_against_core() {
        assert_eq!(jc3_core::PatchId { lod: 9, px: 0, pz: 0 }.size(), 512.0);
    }

    #[test]
    fn reference_yq_is_the_python_division() {
        // 4352 / 65535 in Python is the correctly rounded quotient of two ints, as Rust's f64 division of the same two exact values
        assert_eq!(Params::reference([0.0; 4]).yq.to_bits(), (4352.0f64 / 65535.0).to_bits());
    }
}
