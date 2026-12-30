//! Texel kernel (RS-2): `terrain_gen.texel_classes` with everything below it, bit for bit.
//!
//! `texel_classes(H, X, Z, Y, n, forest, soft)` gives, for the texels of one call, the surface class (the strongest membership) and the painted material
//! weights (`painted_weights`: `material_weights`, then the paint). Below it: the noise, `memberships`, `forest_cover`, `Coast`, `Climate`, `Waters`, `Sites`
//! and `Paint`. Every function here mirrors a Python function listed in `reference.lock`, one IEEE operation at a time in the same order and type
//! (tools/native/PORTING.md), so a patch built through this kernel has the bytes of the Python one.
//!
//! How it is used (RS-6 wires it; the parity test is the model):
//! * `Tables`: built once per worker from `H`, `apply_style`'s tables, the sites, waters and the climate. Constants are passed in, not compiled in.
//! * `PatchData`: per patch, inside `climate_scope`: the patch's `MATS` and the climate's active zones (so the width of every per-texel array is per patch),
//!   and the coast windows Python built (`Coast._window`, `_kind_window`: five `distance_to` calls per patch) for the patch's calls.
//! * `Kernel::texel_classes`: all the calls of a patch in one go, as `BlockIn`s. **One block is one Python call.** Python decides a few things per call
//!   (`wz.max() < 1e-4` in `material_weights`, the window of the climate raster, the segments of a corridor near the call's box), so a block keeps
//!   its call's boundaries and the texels inside it are independent of every other block.
//!
//! Not here, and refused by the caller (`supports()`): `LIVE_BOX` (LT-5 live ground), an `H` the core sampler cannot take.

// The kernel mirrors numpy element by element, so loops index their arrays the way the Python does, `a = a + b` keeps the written operation visible, and `!(v <= mp)` is
// numpy's NaN rule: none of these is "simplified" (tools/native/PORTING.md).
#![allow(clippy::needless_range_loop, clippy::assign_op_pattern, clippy::neg_cmp_op_on_partial_ord, clippy::too_many_arguments)]

pub mod climate;
pub mod coast;
pub mod kernel;
pub mod npx;
pub mod paint;
pub mod rock;
pub mod seamio;
pub mod sites;
pub mod waters;

pub use kernel::{BlockIn, ClimateTables, Ground, Kernel, PatchData, Tables};

/// `terrain_gen.CLASSES` and the indices of its entries.
pub const N_CLASSES: usize = 12;
pub const SEA: usize = 0;
pub const BEACH: usize = 1;
pub const FLAT: usize = 2;
pub const MID: usize = 3;
pub const ROCK: usize = 4;
pub const FOREST: usize = 5;
pub const SHORE: usize = 6;
pub const SHORE2: usize = 7;
pub const GRAVEL: usize = 8;
pub const YARD: usize = 9;
pub const PAD: usize = 10;
pub const ROAD: usize = 11;
pub const CLASS_NAMES: [&str; N_CLASSES] = ["sea", "beach", "flat", "mid", "rock", "forest", "shore", "shore2", "gravel", "yard", "pad", "road"];

/// `terrain_gen.ZONE_CLASSES` (the classes a climate zone repaints) and `BANK_CLASSES` (the ones a bank palette replaces), as class indices.
pub const ZONE_CLASSES: [usize; 8] = [FLAT, MID, ROCK, FOREST, BEACH, SHORE, SHORE2, GRAVEL];
pub const BANK_CLASSES: [usize; 4] = [BEACH, SHORE, SHORE2, GRAVEL];

/// A palette: `[(material id, math.log(prior))]`, the entries of a `VARIANTS` list or a zone's palette (the albedo is not this kernel's business).
#[derive(Clone, Debug, Default)]
pub struct Palette {
    pub items: Vec<(i64, f64)>,
}

/// The most variants in one palette, climate zones and paint layers a run may hold (stack buffers per texel). The generator had no such limits; these are far past
/// what a project has (a palette: 2 to 6 variants, Europe: 8 zones, a painted island: a handful of layers), and a table beyond them fails the build with its count.
pub const MAX_VARIANTS: usize = 64;
pub const MAX_ZONES: usize = 64;
pub const MAX_LAYERS: usize = 64;

pub use jc3_core::KernelError;
pub type Result<T> = std::result::Result<T, KernelError>;
