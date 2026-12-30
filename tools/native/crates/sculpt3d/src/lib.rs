//! S3D kernel: real-time 3D terrain sculpting (`docs/sculpt3d.md` §kernel, plan `docs/work-plans/sculpt3d.md`).
//!
//! One representation: a sparse signed-distance volume. The lattice is anchored at world (0, 0, 0) with the voxel size `vs`
//! (default 0.5 m); sample (i, j, k) sits at world (i·vs, j·vs, k·vs) (x east, y up, z the builder's z; builder heightmaps
//! store row 0 = Z max, which `ground::Grid` takes as `north_up`). Values are signed distances in metres, positive in air,
//! negative in rock, stored quantised as i16 (`Q` units per voxel). Bricks hold 8³ samples; a brick that is not stored is the
//! ground (the heightfield the caller hands in), so an untouched world costs nothing.
//!
//! - `volume`: bricks, sampling, strokes and per-stroke undo / redo (brick deltas).
//! - `brush`: the tools (add / dig, inflate / deflate, smooth, flatten, pinch / crease, grab, noise, fill / carve, tunnel,
//!   optimize). Every dab reads the field as it was before the dab and writes whole bricks, so the result never depends on
//!   the thread count and a replay of the op log gives bit-identical bricks.
//! - `beds`: the roads' beds, laid over the strokes and kept apart from them.
//! - `whole`: strokes that are one shape and not a row of dabs, made from all their points and the field as it was before the stroke (extrude always, most
//!   other tools with `WHOLE_STROKE`): `tube`, `expose` and `grab`, over `nodes` (values on a coarser lattice), and
//!   `loose` (no crumbs).
//! - `solid` / `preview`: the volume as the build mesher's `Solid`; the live preview of a patch is the build's own LOD 9 mesher
//!   (`jc3_mesher::patch_mesh`) over it (one mesher for live and baked).
//! - `io`: the op log (`strokes.jsonl`, one stroke per line) and the snapshot (`bricks.bin`).
//! - `capi`: the `s3d_*` C ABI (header `mod/src/sdk/sculpt3d_api.h`).

pub mod beds;
pub mod brush;
pub mod capi;
mod expose;
mod grab;
pub mod ground;
pub mod hash;
pub mod io;
mod loose;
mod nodes;
pub mod preview;
pub mod solid;
pub mod stamp;
pub mod tube;
pub mod volume;
pub mod whole;

pub use brush::{Brush, Dab, Falloff, Shape, Tool};
pub use ground::Ground;
pub use volume::{Brick, Volume};

/// Samples per brick edge.
pub const B: i32 = 8;
/// Samples per brick.
pub const B3: usize = 512;
/// Quantisation: stored units per voxel (value = metres / vs · Q). i16 then spans ±128 voxels (±64 m at 0.5 m).
pub const Q: f64 = 256.0;
/// The ABI version (`s3d_abi`); bump on any change of a C struct or signature.
pub const ABI: u32 = 3;

pub type V3 = [f64; 3];

#[inline(always)]
pub fn sub(a: V3, b: V3) -> V3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}
#[inline(always)]
pub fn add(a: V3, b: V3) -> V3 {
    [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
}
#[inline(always)]
pub fn scale(a: V3, s: f64) -> V3 {
    [a[0] * s, a[1] * s, a[2] * s]
}
#[inline(always)]
pub fn dot(a: V3, b: V3) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}
#[inline(always)]
pub fn cross(a: V3, b: V3) -> V3 {
    [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}
#[inline(always)]
pub fn len(a: V3) -> f64 {
    dot(a, a).sqrt()
}
#[inline(always)]
pub fn norm(a: V3) -> V3 {
    let l = len(a);
    if l > 0.0 {
        scale(a, 1.0 / l)
    } else {
        [0.0, 1.0, 0.0]
    }
}

/// Floor division for lattice → brick / chunk indices.
#[inline(always)]
pub fn fdiv(a: i32, b: i32) -> i32 {
    a.div_euclid(b)
}
