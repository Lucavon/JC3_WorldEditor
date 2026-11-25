//! `slope_dirs` (terrain_mesh_adaptive.py): the s8 displacement directions at world points for `terrain.directions "slope"`, a function of the world position only.

use crate::consts::SLOPE_EPS;
use jc3_core::sampler::smoothstep;
use jc3_core::{clip_np, crt, HeightSampler};

/// One point. `tan_from` and `tan_to` are `math.tan(math.radians(SLOPE_FROM))` and `math.tan(math.radians(SLOPE_TO))`, passed in from Python: `math.tan` is not
/// in `jc3_core::crt` (PORTING.md), so the constants come from the process that has the right one.
#[inline]
pub fn slope_dir(h: &HeightSampler<'_>, x: f64, z: f64, tan_from: f64, tan_to: f64) -> [i8; 3] {
    let e = SLOPE_EPS;
    let hx = (h.height(x + e, z) - h.height(x - e, z)) / (2.0 * e);
    let hz = (h.height(x, z + e) - h.height(x, z - e)) / (2.0 * e);
    let n = [-hx, 1.0, -hz];
    let l = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
    let n = [n[0] / l, n[1] / l, n[2] / l]; // n /= norm
    let w = smoothstep(tan_from, tan_to, crt::hypot(hx, hz));
    let up = [0.0, 1.0, 0.0];
    let mut d = [0.0; 3];
    for k in 0..3 {
        d[k] = (1.0 - w) * up[k] + w * n[k];
    }
    let l = (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
    let mut out = [0i8; 3];
    for k in 0..3 {
        out[k] = clip_np((d[k] / l * 127.0).round_ties_even(), -127.0, 127.0) as i8;
    }
    out
}

/// `slope_dirs(H, X, Z)` for flat arrays.
pub fn slope_dirs(h: &HeightSampler<'_>, x: &[f64], z: &[f64], tan_from: f64, tan_to: f64, out: &mut [[i8; 3]]) {
    assert!(x.len() == z.len() && x.len() == out.len(), "slope_dirs: arrays of different lengths");
    for ((o, &x), &z) in out.iter_mut().zip(x).zip(z) {
        *o = slope_dir(h, x, z, tan_from, tan_to);
    }
}
