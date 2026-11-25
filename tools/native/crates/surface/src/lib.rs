//! Surface kernel (RS-3): the per-quad loop of the two terrain writers apart from the classes.
//!
//! * [`write_mesh`]: `terrain_mesh_adaptive.write_mesh` for a `ControlMesh` of height-field quads (the adaptive LOD 9 mesh, the slope directions on a uniform
//!   grid, the fallback ladder's rungs): texel grid and Newton displacement **per quad**, draw and reconstruct, normals, the T6b miss, atlas fill, W slabs, triangle boxes,
//!   bounding sphere codes, `QuadInfo`, fan quads with their centre vertices and the 256-triangle group budget, cull buckets and the buffers built from them.
//! * [`build_patch`]: `terrain_gen.build_patch`, the uniform grid of LOD 10-12 and of LOD 9 on the default mesh, with the fine 2 x 2 split and `edge_profile`.
//! * [`slope_dirs`]: `terrain_mesh_adaptive.slope_dirs`.
//!
//! Folds, other surfaces and the classes stay with Python (`texel_classes` is RS-2's): the writers call a [`TileSink`] with each quad's texels in the order Python
//! calls the classes. Every guard is a [`Guard`] with a stable code: a patch that trips one is built by Python, which raises the real message.
//!
//! Exactness: one IEEE operation at a time in the order of the Python (tools/native/PORTING.md). Parity is `tests/parity_surface.rs` against the seam dumps of
//! `tools/native/parity/dump_surface.py`.

mod consts;
mod error;
mod fans;
mod geom;
mod grid;
mod heightsurface;
mod mesh;
mod out;
mod seams;
mod slope;
mod tile;

pub use consts::*;
pub use error::{Guard, SurfaceError};
pub use fans::{fan_base, fan_centre, fan_map, FAN_RAW_TOL, fan_polygon_lists, fan_polygons, fan_tri, vert_dir, vert_pos, FanKind, FanVertex};
pub use geom::{cross, dot3, norm3, plane_dot, sub, V3};
pub use grid::{assemble_grid, build_patch, build_patch_planned, check_limits, grid_loop, lattice, plan_grid, GridIn, GridLoopOut, GridPlan, Lattice, Split};
pub use heightsurface::{displace, miss, normal};
pub use mesh::{assemble_mesh, atlas_uv, group_budget, mesh_loop, mesh_loop_given, pack, plan_mesh, quad_bases, slab, sphere_code, sphere_word, texel_spacing, write_mesh, write_mesh_limited, write_mesh_planned, Given, LoopOut, MeshOpts, Plan};
pub use out::*;
pub use seams::{conform_sculpt_edges, SolvedQuad, CELL_HALF};
pub use slope::{slope_dir, slope_dirs};
pub use tile::{base_dirs, bary, Tile};

#[cfg(test)]
mod tests {
    #[test]
    fn links_against_core() {
        assert_eq!(jc3_core::PatchId { lod: 9, px: 0, pz: 0 }.size(), 512.0);
    }

    #[test]
    fn constants_are_the_python_ones() {
        // 4352 / 65535 as Python divides it
        assert_eq!(crate::YQ.to_bits(), (4352.0f64 / 65535.0).to_bits());
        assert_eq!(crate::disp_range(9), 64.0);
        assert_eq!(crate::disp_range(12), 512.0);
        assert_eq!(crate::sphere_unit(11), 16);
        assert_eq!(crate::PITCH, 18);
    }
}
