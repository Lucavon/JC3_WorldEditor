//! The module constants of terrain_mesh_adaptive.py that the mesher reads (the ones it shares with the writer are RS-3's: `jc3_surface::{YQ, MAX_QUADS, sphere_codes,
//! xz_pack}`). `reference.lock` hashes the Python side: an edit there switches the kernel off until the lock is renewed after a byte proof.

/// `LATTICE`: m, the texel lattice of every quad size.
pub const LATTICE: f64 = 2.0;
/// `ROOT`: lattice steps of a root quad (32 m).
pub const ROOT: usize = 16;
/// `n_lat` of `heightfield_mesh`: 512 m / 2 m.
pub const N_LAT: usize = 256;
/// `DISP_SAFE`: m, a quad deviating more than this is split before the +-64 m displacement range clamps.
pub const DISP_SAFE: f64 = 60.0;
/// `for _ in range(16)` of `settle`.
pub const SETTLE_ITERS: usize = 16;
/// `for rnd in range(5)` of the directions loop.
pub const DIRECTION_ROUNDS: usize = 5;
/// `DEFAULT_BUDGET` and `DEFAULT_TOL`.
pub const DEFAULT_BUDGET: i64 = 2048;
pub const DEFAULT_TOL: f64 = 0.5;
/// `TILE_UNIFORM`.
pub const TILE_UNIFORM: u8 = 17;

/// `TILES[n]`: quad edge in lattice steps -> tile edge in texels.
pub fn tile_of(n: usize) -> u8 {
    match n {
        16 => 17,
        8 => 9,
        4 => 5,
        2 => 3,
        _ => panic!("no tile for a quad of {n} lattice steps"),
    }
}

/// `SPHERE_CODES[TILES[n]][1]`: the largest sphere code vanilla uses with the tile of a quad of `n` steps.
pub fn top_code(n: usize) -> i64 {
    jc3_surface::sphere_codes(tile_of(n)).expect("a vanilla tile").1
}
