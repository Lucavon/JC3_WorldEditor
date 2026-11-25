//! Raster on the CPU (RS-10): the relief filters, the noise and `detail`, `waterline_limit`, the horizon lines and values, and the BC1 / BC4 block encoders.
//!
//! Each kernel mirrors one Python function and gives its bits (docs/work-plans/optimization-plan.md section 5); `reference.lock` lists the functions and their hashes. The
//! seam parity tests are `tests/parity_*.rs`, fed by `tools/native/parity/dump_raster*.py`. Every kernel takes `par::Opts` (threads, chunk size): neither changes a byte.

pub mod bc;
pub mod detail;
pub mod eigh3;
pub mod filters;
pub mod horizon;
pub mod island_horizon;
pub mod noise;
pub mod par;
pub mod pyfloat;
pub mod waterline;

pub use bc::{bc1_encode_blocks, bc4_encode_blocks, image_to_blocks};
pub use detail::{detail, detail_with, rough_branch, Detail, DetailParams};
pub use filters::{box_mean, closing, local_std, square_filter};
pub use horizon::{horizon_encode, horizon_lines, horizon_lines_into, horizon_values, horizon_values_into, HorizonLines};
pub use par::Opts;
pub use waterline::waterline_limit;

#[cfg(test)]
mod tests {
    #[test]
    fn links_against_core() {
        assert_eq!(jc3_core::PatchId { lod: 9, px: 0, pz: 0 }.size(), 512.0);
    }
}
