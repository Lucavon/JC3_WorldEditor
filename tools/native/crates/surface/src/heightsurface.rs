//! `HeightSurface` (terrain_mesh_adaptive.py): the target surface of a height-field quad. Positions are patch-local X / Z and world Y; `ox`, `oz` make them world.
//!
//! `displace` keeps the Newton **per quad**: the `break` tests the quad's own largest step, so the number of iterations belongs to the tile and every texel of the
//! tile is updated in every iteration, converged or not. Batching tiles changes bits (plan §5, measured), so the caller passes one tile at a time.

use crate::geom::V3;
use jc3_core::{clip_np, crt, HeightSampler};

/// `HeightSurface.displace(B, D)` for one tile: d with B + D * d on the surface.
pub fn displace(h: &HeightSampler<'_>, ox: f64, oz: f64, b: &[V3], dv: &[V3], d: &mut Vec<f64>) {
    let n = b.len();
    debug_assert_eq!(n, dv.len());
    d.clear();
    // `D[..., 0].any() or D[..., 2].any()`: any value that is not zero (NaN counts)
    if !dv.iter().any(|v| v[0] != 0.0 || v[2] != 0.0) {
        // vertical (T6a): exact
        d.extend((0..n).map(|i| (h.height(b[i][0] + ox, b[i][2] + oz) - b[i][1]) / dv[i][1]));
        return;
    }
    d.resize(n, 0.0);
    let e = 0.25;
    for _ in 0..16 {
        let mut mx = 0.0f64;
        let mut nan = false;
        for i in 0..n {
            let (bi, di, dd) = (b[i], dv[i], d[i]);
            // P = B + D * d
            let p = [bi[0] + di[0] * dd, bi[1] + di[1] * dd, bi[2] + di[2] * dd];
            let (x, z) = (p[0] + ox, p[2] + oz);
            let f = p[1] - h.height(x, z);
            let hx = (h.height(x + e, z) - h.height(x - e, z)) / (2.0 * e);
            let hz = (h.height(x, z + e) - h.height(x, z - e)) / (2.0 * e);
            let fp = di[1] - hx * di[0] - hz * di[2]; // d f / d d
            let fp = if fp.abs() > 0.05 { fp } else { 0.05 }; // np.where(np.abs(fp) > 0.05, fp, 0.05)
            let step = clip_np(f / fp, -8.0, 8.0);
            d[i] = dd - step;
            let a = step.abs();
            if a.is_nan() {
                nan = true;
            } else if a > mx {
                mx = a;
            }
        }
        // float(np.abs(step).max()) < 1e-5; a NaN in the tile makes the maximum NaN, which is not < anything
        if !nan && mx < 1e-5 {
            break;
        }
    }
}

/// `HeightSurface.normal(P, eps)` for one point: the unit world normal from central differences of H, eps metres.
#[inline]
pub fn normal(h: &HeightSampler<'_>, ox: f64, oz: f64, p: V3, eps: f64) -> V3 {
    let (x, z) = (p[0] + ox, p[2] + oz);
    let hx = h.height(x + eps, z) - h.height(x - eps, z);
    let hz = h.height(x, z + eps) - h.height(x, z - eps);
    let n = [-hx, 2.0 * eps, -hz];
    let l = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
    [n[0] / l, n[1] / l, n[2] / l]
}

/// `HeightSurface.miss(P)` for one point: distance (m) of the surface point from the ground along its normal.
#[inline]
pub fn miss(h: &HeightSampler<'_>, ox: f64, oz: f64, p: V3) -> f64 {
    let (x, z) = (p[0] + ox, p[2] + oz);
    let e = 0.25;
    let g = crt::hypot(h.height(x + e, z) - h.height(x - e, z), h.height(x, z + e) - h.height(x, z - e)) / (2.0 * e);
    (p[1] - h.height(x, z)).abs() / (1.0 + g * g).sqrt()
}
