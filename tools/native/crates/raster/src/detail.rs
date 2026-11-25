//! `earth_relief.detail(x, z, rough, p)`: fBm of `terrain_shape.noise` over the wavelengths, plus a ridged share where `rough` (0..1) is set.
//!
//! The one decision that looks at every node is `rough.max() > 0.0`: it picks the ridged branch for the WHOLE call (plan section 4a rule 1). Here it is taken
//! once, on the whole `rough` slice, before the work is cut into chunks, so no chunk size can change it. A caller that cuts its own array into pieces
//! must take that decision on the whole and pass it with `detail_with`.

use crate::noise::{noise, seed_term};
use crate::par::{for_chunks, Opts};
use crate::pyfloat::{pow, py_sum};
use jc3_core::crt;
use jc3_core::KernelError;

/// `earth_relief.RIDGE_MEAN`.
pub const RIDGE_MEAN: f64 = 0.242;

/// The part of the relief params `detail` reads: `detail_wavelengths`, `detail_hurst`, `detail_seed`.
#[derive(Clone, Debug)]
pub struct DetailParams {
    pub wavelengths: Vec<f64>,
    pub hurst: f64,
    pub seed: i64,
}

/// One octave of the fBm or of the ridged part: the rotation of the lattice, the scale, the offsets and the hash seed.
#[derive(Clone, Copy)]
struct Octave {
    c: f64,
    s: f64,
    l: f64,
    off_x: f64,
    off_z: f64,
    seed: u32,
    w: f64,
}

/// What `detail` computes once per call in Python: the weights, their compensated sum, the rotations.
pub struct Detail {
    fbm: Vec<Octave>,
    ridge: [Octave; 3],
    /// `sum(w)` (Python's compensated builtin).
    pub sum_w: f64,
    /// `w[2] + w[3] + w[4]`.
    pub sum_ridge: f64,
    /// The weights `(l / lam[0]) ** hurst`.
    pub w: Vec<f64>,
}

/// `_rot`'s `cos` and `sin` of `0.7 * k + salt`.
fn rot(k: usize, salt: f64) -> (f64, f64) {
    let a = 0.7 * (k as f64) + salt;
    (crt::cos(a), crt::sin(a))
}

impl Detail {
    pub fn new(p: &DetailParams) -> Result<Detail, KernelError> {
        let lam = &p.wavelengths;
        if lam.len() < 5 || !(lam[0] > 0.0) {
            return Err(KernelError::BadInput("detail: detail_wavelengths needs 5 or more positive entries".into()));
        }
        let w: Vec<f64> = lam.iter().map(|&l| pow(l / lam[0], p.hurst)).collect();
        let fbm = lam
            .iter()
            .enumerate()
            .map(|(k, &l)| {
                let (c, s) = rot(k, 0.3);
                let kf = k as f64;
                Octave { c, s, l, off_x: 17.3 * kf, off_z: 9.1 * kf, seed: seed_term(p.seed + 7919 * k as i64), w: w[k] }
            })
            .collect();
        let ridge = [2usize, 3, 4].map(|k| {
            let (c, s) = rot(k, 1.9);
            let kf = k as f64;
            Octave { c, s, l: lam[k], off_x: 31.7 * kf, off_z: 5.3 * kf, seed: seed_term(p.seed + 104_729 * k as i64), w: w[k] }
        });
        Ok(Detail { fbm, ridge, sum_w: py_sum(&w), sum_ridge: w[2] + w[3] + w[4], w })
    }

    /// One node. `rough`: `Some(r)` when the call takes the ridged branch (the whole call decided that), else `None`.
    #[inline]
    pub fn at(&self, x: f64, z: f64, rough: Option<f32>) -> f32 {
        let mut f = 0.0f64;
        for o in &self.fbm {
            let (xr, zr) = (x * o.c - z * o.s, x * o.s + z * o.c);
            let n = noise(xr / o.l + o.off_x, zr / o.l - o.off_z, o.seed);
            f += o.w * (2.0 * n - 1.0);
        }
        f /= self.sum_w;
        if let Some(rough) = rough {
            let mut r = 0.0f64;
            for o in &self.ridge {
                let (xr, zr) = (x * o.c - z * o.s, x * o.s + z * o.c);
                let n = noise(xr / o.l + o.off_x, zr / o.l - o.off_z, o.seed);
                r += o.w * (1.0 - 2.0 * (2.0 * n - 1.0).abs());
            }
            r = r / self.sum_ridge - RIDGE_MEAN;
            // rough is float32: `0.5 * rough` and `1.0 - ...` run in float32, then the product with the float64 `f`
            let half = 0.5f32 * rough;
            f = ((1.0f32 - half) as f64) * f + (half as f64) * r;
        }
        f as f32
    }
}

/// `rough is not None and rough.max() > 0.0`: float32 `max` propagates NaN, and NaN > 0 is false. An empty `rough` has no maximum (numpy raises): false here.
pub fn rough_branch(rough: &[f32]) -> bool {
    let mut mx = f32::NEG_INFINITY;
    for &r in rough {
        if r.is_nan() {
            return false;
        }
        if r > mx {
            mx = r;
        }
    }
    mx > 0.0
}

/// `earth_relief.detail(x, z, rough, p)` for float64 `x`, `z` and float32 `rough` (all the same length), into `out`. The ridged branch is decided on the whole of `rough`.
pub fn detail(x: &[f64], z: &[f64], rough: Option<&[f32]>, p: &DetailParams, out: &mut [f32], opts: Opts) -> Result<(), KernelError> {
    let ridge = rough.is_some_and(rough_branch);
    detail_with(x, z, rough, ridge, p, out, opts)
}

/// The same with the branch decided by the caller (`ridge` = the answer of `rough_branch` on the whole array): for a caller that works in pieces.
pub fn detail_with(x: &[f64], z: &[f64], rough: Option<&[f32]>, ridge: bool, p: &DetailParams, out: &mut [f32], opts: Opts) -> Result<(), KernelError> {
    let n = out.len();
    if x.len() != n || z.len() != n || rough.is_some_and(|r| r.len() != n) {
        return Err(KernelError::BadInput("detail: x, z, rough and out must have the same length".into()));
    }
    if ridge && rough.is_none() {
        return Err(KernelError::BadInput("detail: the ridged branch needs rough".into()));
    }
    let d = Detail::new(p)?;
    let chunk = opts.chunk_or(1 << 14);
    for_chunks(opts, out, chunk, |i, o| {
        let base = i * chunk;
        for (j, v) in o.iter_mut().enumerate() {
            let r = if ridge { Some(rough.unwrap()[base + j]) } else { None };
            *v = d.at(x[base + j], z[base + j], r);
        }
    });
    Ok(())
}
