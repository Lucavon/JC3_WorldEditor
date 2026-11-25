//! `terrain_gen_maps_world.bc4_encode_blocks` and `bc1_encode_blocks`: the block encoders of the horizon maps (BC4) and the water map (BC1).
//!
//! Both are float32 arithmetic in numpy's order, one block at a time. BC1's principal axis is `np.linalg.eigh`, which numpy runs in float64 for float32 input (its linalg
//! computes single precision in double and casts the result back), so `crate::eigh3` reproduces LAPACK's `dsyevd` for a 3 x 3 and the result is rounded to float32.
//! The sign of the axis does not matter: both endpoints swap with it and are ordered afterwards.

use crate::eigh3;
use crate::par::{for_chunks, Opts};
use jc3_core::{clip_np, max_np, min_np, np_sum, trunc_i64, KernelError};

/// `image_to_blocks(a)`: an (h, w, c) image (c = 1 for a plain (h, w) one) to blocks of 16 pixels, `c` values each, in raster block order, pixels row-major inside a block.
pub fn image_to_blocks<T: Copy>(a: &[T], h: usize, w: usize, c: usize) -> Vec<T> {
    assert_eq!(a.len(), h * w * c, "image_to_blocks: shape");
    assert!(h % 4 == 0 && w % 4 == 0, "image_to_blocks: the sides must be multiples of 4");
    let mut out = Vec::with_capacity(a.len());
    for by in 0..h / 4 {
        for bx in 0..w / 4 {
            for y in 0..4 {
                for x in 0..4 {
                    let at = ((by * 4 + y) * w + bx * 4 + x) * c;
                    out.extend_from_slice(&a[at..at + c]);
                }
            }
        }
    }
    out
}

#[inline(always)]
fn argmin_first(v: &[f32]) -> usize {
    // np.argmin: the first minimum; a NaN counts as the smallest (the first NaN wins)
    let mut best = 0;
    for (k, &x) in v.iter().enumerate() {
        if x.is_nan() {
            return k;
        }
        if x < v[best] {
            best = k;
        }
    }
    best
}

/// One block of `bc4_encode_blocks`: 16 float32 values in 0..255 to 8 bytes (8-level mode, the nearest palette entry).
#[inline]
pub fn bc4_block(v: &[f32], out: &mut [u8]) {
    let mut mx = v[0];
    let mut mn = v[0];
    for &x in &v[1..] {
        // np.max / np.min propagate NaN
        mx = if x.is_nan() || mx.is_nan() {
            f32::NAN
        } else if x > mx {
            x
        } else {
            mx
        };
        mn = if x.is_nan() || mn.is_nan() {
            f32::NAN
        } else if x < mn {
            x
        } else {
            mn
        };
    }
    let mut hi = trunc_i64(min_np(255.0f32, mx.ceil()) as f64);
    let mut lo = trunc_i64(max_np(0.0f32, mn.floor()) as f64);
    let eq = hi == lo;
    let up = eq && lo > 0;
    if eq && !up {
        hi = hi.wrapping_add(1);
    }
    if up {
        lo = lo.wrapping_sub(1);
    }
    let (hf, lf) = (hi as f32, lo as f32);
    let mut pal = [0.0f32; 8];
    for (k, p) in pal.iter_mut().enumerate() {
        let kf = k as f32;
        *p = ((8.0f32 - kf) * hf + (kf - 1.0f32) * lf) / 7.0f32;
    }
    pal[0] = hf;
    pal[1] = lf;
    let mut bits = 0u64;
    for (p, &x) in v.iter().enumerate() {
        let mut d = [0.0f32; 8];
        for k in 0..8 {
            d[k] = (x - pal[k]).abs();
        }
        bits |= (argmin_first(&d) as u64) << (3 * p);
    }
    out[0] = hi as u8;
    out[1] = lo as u8;
    for b in 0..6 {
        out[2 + b] = ((bits >> (8 * b)) & 255) as u8;
    }
}

/// `bc4_encode_blocks(v)`: `v` is N x 16 float32, `out` N x 8 bytes. `opts.chunk` = blocks per piece.
pub fn bc4_encode_blocks(v: &[f32], out: &mut [u8], opts: Opts) -> Result<(), KernelError> {
    if v.len() % 16 != 0 || out.len() != v.len() / 2 {
        return Err(KernelError::BadInput("bc4_encode_blocks: v is N x 16, out N x 8".into()));
    }
    let per = opts.chunk_or(1 << 12).max(1);
    for_chunks(opts, out, per * 8, |ci, o| {
        for (b, ob) in o.chunks_mut(8).enumerate() {
            let at = (ci * per + b) * 16;
            bc4_block(&v[at..at + 16], ob);
        }
    });
    Ok(())
}

#[inline(always)]
fn to565(c: [f32; 3]) -> i64 {
    let r = c.map(|v| trunc_i64(clip_np(v.round_ties_even(), 0.0f32, 255.0f32) as f64));
    (((r[0] * 31 + 127) / 255) << 11) | (((r[1] * 63 + 127) / 255) << 5) | ((r[2] * 31 + 127) / 255)
}

#[inline(always)]
fn from565(c: i64) -> [f32; 3] {
    [(((c >> 11) & 31) * 255 / 31) as f32, (((c >> 5) & 63) * 255 / 63) as f32, ((c & 31) * 255 / 31) as f32]
}

/// The first stage of a BC1 block: the pixels minus their float32 mean (`p.mean(1)`: added left to right from the first pixel, then divided by 16) and the covariance of
/// the differences (`einsum("nki,nkj->nij", d, d)`: a left-to-right sum over the 16 pixels starting from +0, no fused multiply-add, measured against numpy). Returns `(mean, d, cov)`.
pub fn bc1_cov(px: &[f32]) -> ([f32; 3], [[f32; 3]; 16], [[f32; 3]; 3]) {
    let mut mean = [0.0f32; 3];
    for c in 0..3 {
        let mut s = px[c];
        for k in 1..16 {
            s += px[k * 3 + c];
        }
        mean[c] = s / 16.0f32;
    }
    let mut d = [[0.0f32; 3]; 16];
    for k in 0..16 {
        for c in 0..3 {
            d[k][c] = px[k * 3 + c] - mean[c];
        }
    }
    let mut cov = [[0.0f32; 3]; 3];
    for i in 0..3 {
        for j in 0..3 {
            let mut s = 0.0f32; // einsum starts at +0: a column of -0 products sums to +0
            for k in 0..16 {
                s += d[k][i] * d[k][j];
            }
            cov[i][j] = s;
        }
    }
    (mean, d, cov)
}

/// `einsum("nki,ni->nk", d, axis)` for one block: left to right over the three channels.
pub fn bc1_project(d: &[[f32; 3]; 16], axis: &[f32; 3]) -> [f32; 16] {
    let mut t = [0.0f32; 16];
    for k in 0..16 {
        t[k] = (d[k][0] * axis[0] + d[k][1] * axis[1]) + d[k][2] * axis[2];
    }
    t
}

/// One block of `bc1_encode_blocks`: 16 pixels of 3 float32 channels to 8 bytes (4-colour mode, endpoints = the extremes along the block's dominant axis).
/// `false`: the covariance is one the eigenvector port refuses (NaN, infinity, or a norm beyond 1e-146 .. 1e146: LAPACK would rescale); `out` is then not written.
pub fn bc1_block(px: &[f32], out: &mut [u8]) -> bool {
    let (mean, d, cov) = bc1_cov(px);
    let flat = cov.iter().flatten().all(|&v| v == 0.0);
    let axis: [f32; 3] = if flat {
        [1.0, 0.0, 0.0]
    } else {
        match eigh3::top_axis_f32_opt(&cov) {
            Some(a) => a,
            None => return false,
        }
    };
    let t = bc1_project(&d, &axis);
    let (mut tmax, mut tmin) = (t[0], t[0]);
    for &x in &t[1..] {
        tmax = if x.is_nan() || tmax.is_nan() {
            f32::NAN
        } else if x > tmax {
            x
        } else {
            tmax
        };
        tmin = if x.is_nan() || tmin.is_nan() {
            f32::NAN
        } else if x < tmin {
            x
        } else {
            tmin
        };
    }
    let e0 = [mean[0] + axis[0] * tmax, mean[1] + axis[1] * tmax, mean[2] + axis[2] * tmax];
    let e1 = [mean[0] + axis[0] * tmin, mean[1] + axis[1] * tmin, mean[2] + axis[2] * tmin];
    let (a0, b0) = (to565(e0), to565(e1));
    let (a, b) = if a0 < b0 { (b0, a0) } else { (a0, b0) };
    let (c0, c1) = (from565(a), from565(b));
    let pal = [
        c0,
        c1,
        [(2.0f32 * c0[0] + c1[0]) / 3.0f32, (2.0f32 * c0[1] + c1[1]) / 3.0f32, (2.0f32 * c0[2] + c1[2]) / 3.0f32],
        [(c0[0] + 2.0f32 * c1[0]) / 3.0f32, (c0[1] + 2.0f32 * c1[1]) / 3.0f32, (c0[2] + 2.0f32 * c1[2]) / 3.0f32],
    ];
    let mut bits = 0u64;
    for k in 0..16 {
        let mut dist = [0.0f32; 4];
        for (q, pc) in pal.iter().enumerate() {
            let sq = [0, 1, 2].map(|c| {
                let df = px[k * 3 + c] - pc[c];
                df * df
            });
            dist[q] = np_sum(&sq);
        }
        let idx = if a == b { 0 } else { argmin_first(&dist) as u64 };
        bits |= idx << (2 * k);
    }
    out[0] = (a & 255) as u8;
    out[1] = (a >> 8) as u8;
    out[2] = (b & 255) as u8;
    out[3] = (b >> 8) as u8;
    for q in 0..4 {
        out[4 + q] = ((bits >> (8 * q)) & 255) as u8;
    }
    true
}

/// `bc1_encode_blocks(px)`: `px` is N x 16 x 3 float32, `out` N x 8 bytes. `opts.chunk` = blocks per piece.
pub fn bc1_encode_blocks(px: &[f32], out: &mut [u8], opts: Opts) -> Result<(), KernelError> {
    if px.len() % 48 != 0 || out.len() != px.len() / 6 {
        return Err(KernelError::BadInput("bc1_encode_blocks: px is N x 16 x 3, out N x 8".into()));
    }
    let per = opts.chunk_or(1 << 11).max(1);
    let refused = std::sync::atomic::AtomicBool::new(false);
    for_chunks(opts, out, per * 8, |ci, o| {
        for (b, ob) in o.chunks_mut(8).enumerate() {
            let at = (ci * per + b) * 48;
            if !bc1_block(&px[at..at + 48], ob) {
                refused.store(true, std::sync::atomic::Ordering::Relaxed);
            }
        }
    });
    if refused.load(std::sync::atomic::Ordering::Relaxed) {
        return Err(KernelError::Refused("bc1_encode_blocks: a block's covariance is not finite or out of range for the eigenvector port; Python encodes".into()));
    }
    Ok(())
}
