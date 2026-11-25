//! `terrain_coast.Coast` as the texel path reads it: `dist`, `river_bed`, `kind_dist`, `bank` and `beach_factor`, bilinear samples of distance windows that
//! Python builds (`Coast._window`, `_kind_window`: five `earth_vec.distance_to` calls per patch since OP-2a, through RS-0's `lower_envelope`) and passes in.
//!
//! A window answers a query only where its box, less the pad, holds the query, and then every window that holds it gives the same bits at the four lattice
//! nodes (OP-2a): which window serves a call is the caller's choice (`BlockIn::coast_win` and friends). A sample whose nodes fall outside the window is an
//! error (Python would read the wrong node or raise an IndexError).

use crate::npx::py_max;
use jc3_core::npmath::{max_np, min_np, trunc_i64};
use jc3_core::sampler::smoothstep;
use jc3_core::{KernelError, Noise};

/// `terrain_coast.STEP`: the lattice spacing in metres. `FAR` and `PROBE` too.
pub const STEP: f64 = 4.0;
pub const FAR: f64 = 3.0;
pub const PROBE: f64 = 64.0;

/// `(Coast.pad, Coast.kpad)` of a coast with this reach: how far round a query box a window must reach (a node that far inside a window sees all the water that matters).
pub fn pads(reach: f64) -> (f64, f64) {
    let cap = py_max(FAR * reach, 4.0 * STEP);
    (cap + 2.0 * STEP, cap + 2.0 * PROBE + 6.0 * STEP)
}

/// `_holding`: the window's world box, less the pad, holds the query box `[x0, x1] x [z0, z1]`. Any window that does gives the same bits at the nodes a texel there reads.
#[inline]
pub fn holds(bbox: &[f64; 4], pad: f64, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
    bbox[0] <= x0 - pad && bbox[1] <= z0 - pad && x1 + pad <= bbox[2] && z1 + pad <= bbox[3]
}

/// One distance lattice: node `(iz, ix)` of `d` lies at world `((i0 + ix) * STEP, (j0 + iz) * STEP)`. Float32, as `distance_to` returns it.
#[derive(Clone, Copy)]
pub struct DistWindow<'a> {
    /// The window's world box `(x0, z0, x1, z1)` as `Coast` made it (before any cropping of `d`), for the pad rule.
    pub bbox: [f64; 4],
    pub i0: i64,
    pub j0: i64,
    pub ni: usize,
    pub nj: usize,
    pub d: &'a [f32],
}

/// The river-or-sea window: the river share and the distances to river water and to other water.
#[derive(Clone, Copy)]
pub struct KindWindow<'a> {
    pub bbox: [f64; 4],
    pub i0: i64,
    pub j0: i64,
    pub ni: usize,
    pub nj: usize,
    pub river: &'a [f32],
    pub d_river: &'a [f32],
    pub d_other: &'a [f32],
}

/// `Coast._sample`: bilinear, with the fraction taken on the global lattice.
#[inline]
fn sample(a: &[f32], ni: usize, nj: usize, i0: i64, j0: i64, x: f64, z: f64) -> Result<f64, KernelError> {
    let (fx, fz) = (x / STEP, z / STEP);
    let (ix, iz) = (fx.floor(), fz.floor());
    let (u, v) = (fx - ix, fz - iz);
    let (ix, iz) = (trunc_i64(ix) - i0, trunc_i64(iz) - j0);
    if ix < 0 || iz < 0 || ix + 1 >= ni as i64 || iz + 1 >= nj as i64 {
        return Err(KernelError::Refused(format!("coast window does not hold ({x}, {z})")));
    }
    let (ix, iz) = (ix as usize, iz as usize);
    let at = |j: usize, i: usize| a[j * ni + i] as f64;
    Ok((at(iz, ix) * (1.0 - u) + at(iz, ix + 1) * u) * (1.0 - v) + (at(iz + 1, ix) * (1.0 - u) + at(iz + 1, ix + 1) * u) * v)
}

impl DistWindow<'_> {
    /// `Coast.dist`: metres to the nearest water.
    #[inline]
    pub fn dist(&self, x: f64, z: f64) -> Result<f64, KernelError> {
        Ok(max_np(sample(self.d, self.ni, self.nj, self.i0, self.j0, x, z)? - 0.5 * STEP, 0.0))
    }
}

impl KindWindow<'_> {
    /// `Coast.river_bed`.
    #[inline]
    pub fn river_bed(&self, x: f64, z: f64) -> Result<f64, KernelError> {
        sample(self.river, self.ni, self.nj, self.i0, self.j0, x, z)
    }

    /// `Coast.kind_dist`: (to river water, to other water).
    #[inline]
    pub fn kind_dist(&self, x: f64, z: f64) -> Result<(f64, f64), KernelError> {
        let dr = sample(self.d_river, self.ni, self.nj, self.i0, self.j0, x, z)?;
        let d_o = sample(self.d_other, self.ni, self.nj, self.i0, self.j0, x, z)?;
        Ok((max_np(dr - 0.5 * STEP, 0.0), max_np(d_o - 0.5 * STEP, 0.0)))
    }

    /// `Coast.bank`: 1 on land whose nearest water is a river within the beach reach.
    #[inline]
    pub fn bank(&self, reach: f64, x: f64, z: f64) -> Result<f64, KernelError> {
        let (dr, d_o) = self.kind_dist(x, z)?;
        let near = 1.0 - smoothstep(0.7 * reach, 1.3 * reach, min_np(dr, d_o));
        Ok(near * (1.0 - smoothstep(-6.0, 6.0, dr - d_o)))
    }
}

/// `terrain_coast.beach_factor` given the coast distance `d` (`Coast.dist`) of the texel: 1 where the beach rule applies. `nz` is `_noise(seed + 101)`.
#[inline]
pub fn beach_factor(reach: f64, d: f64, nz: &Noise, x: f64, z: f64, ny: f64) -> f64 {
    let dn = d * (1.0 + 0.30 * nz.fbm(x / 37.0 + 311.7, z / 37.0 - 52.3, 3, 2.0, 0.5));
    let near = 1.0 - smoothstep(0.7 * reach, 1.3 * reach, dn);
    near * smoothstep(0.80, 0.92, ny)
}
