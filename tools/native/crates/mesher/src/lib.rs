//! Mesher (RS-4): `heightfield_mesh` with `fine=None`, `rim_cuts`, `_cut`, `settle`, `constrain`, the over-split loop, groups, and `uniform_mesh`
//! (`terrain_mesh_adaptive.py`), for the directions `vertical`, `slope` and `rim`. The output is `jc3_core::ControlMesh`, the input of RS-3's `write_mesh` / `mesh_loop` and
//! RS-5's `plan_adaptive`.
//!
//! Exactness: one IEEE operation at a time in the order of the Python (tools/native/PORTING.md). `slope_dirs`, the Newton `displace`, the texel grid and the bounding-sphere code
//! are RS-3's (`jc3_surface`), called as they are. Parity is `tests/parity_mesher.rs` against the seam dumps of `tools/native/parity/dump_mesher.py`.
//!
//! Folds (`fine=`), a height field that is not a plain heightmap island, and LODs other than 9 are the caller's to refuse (`supports()`); the one guard of the mesher itself
//! is the 8,192-quad limit (`MESH_GUARDS` "quads >"), which sends the patch down `write_patch_ladder` in Python. The set of leaves has no order in Python; see `adaptive.rs`.

pub mod fold;
pub mod far;
pub mod patch;
pub mod sculpt;
pub mod stitch;
mod adaptive;
mod consts;
mod error;
mod high_frame;
mod lattice;
mod rim;
mod uniform;

pub use adaptive::{heightfield_mesh, patch_rim_cuts, Diagonal, Directions, MeshOut, MeshParams, MeshStats, Patch, Q};
pub use consts::*;
pub use error::{Guard, MesherError};
pub use lattice::{code_of, corners, dequant, deviation, max_dev, plane_at, quad_bad, yraw, Lat};
pub use high_frame::{reach as high_reach, rock_reach};
pub use rim::{cut, rim_cuts, CutCtx, Rims};
pub use patch::{atlas_refused, patch_mesh, step_aims};
pub use uniform::uniform_mesh;
pub use far::{far_mesh, shrinks, Shrink};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn links_against_core() {
        assert_eq!(jc3_core::PatchId { lod: 9, px: 0, pz: 0 }.size(), 512.0);
    }

    #[test]
    fn yraw_is_the_numpy_expression() {
        // np.clip(np.round((y + 128) * 65535 / 4352), 0, 65535).astype(int): ties to even, clipped
        assert_eq!(yraw(-128.0), 0);
        assert_eq!(yraw(-1000.0), 0);
        assert_eq!(yraw(4224.0), 65535);
        assert_eq!(yraw(9000.0), 65535);
        assert_eq!(yraw(0.0), 1928); // 128 * 65535 / 4352 = 1927.5 exactly: the tie goes to the even neighbour
        assert_eq!(yraw(128.0), 3855); // 256 * 65535 / 4352 = 3855 exactly
    }

    #[test]
    fn directions_parse() {
        assert_eq!(Directions::parse("slope").unwrap(), Directions::Slope);
        assert_eq!(Directions::parse("sideways").unwrap_err().guard, Guard::BadDirections);
    }

    #[test]
    fn guards_have_stable_codes() {
        let codes: Vec<i32> = Guard::ALL.iter().map(|g| g.code()).collect();
        assert_eq!(codes, vec![1, 2, 3, 4, 5]);
        assert!(Guard::TooManyQuads.is_ladder_guard() && !Guard::Fold.is_ladder_guard());
    }
}
