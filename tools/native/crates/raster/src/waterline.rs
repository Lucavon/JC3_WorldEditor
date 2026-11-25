//! `terrain_coast.waterline_limit(h, step, band, sweeps)`: the height step between neighbouring nodes near the waterline is limited to `step`, by `sweeps` Jacobi sweeps.
//!
//! All arithmetic is float32 as numpy does it: the Python floats (`step`, the smoothstep edges, 0.5, 0.02) are weak scalars that numpy converts to float32 before each
//! operation, and `(e1 - e0)` of a smoothstep is computed in float64 first and rounded once. Every sweep reads the whole previous array, so rows split between threads
//! and any chunking give the same bits. `sign` of +-0 is +0, `np.maximum` / `np.minimum` give `b` on a tie (so -0.0 matters at the floor and ceiling).

use crate::par::{for_chunks, Opts};
use jc3_core::{clip_np, max_np, min_np, KernelError};

/// `_smoothstep(e0, e1, x)` for a float32 `x` and Python-float edges.
#[inline(always)]
fn smoothstep32(e0: f32, den: f32, x: f32) -> f32 {
    let t = clip_np((x - e0) / den, 0.0f32, 1.0f32);
    t * t * (3.0f32 - 2.0f32 * t)
}

#[inline(always)]
fn sign32(x: f32) -> f32 {
    if x > 0.0 {
        1.0
    } else if x < 0.0 {
        -1.0
    } else if x == 0.0 {
        0.0
    } else {
        x
    }
}

/// One node of a sweep. `a`: the node, `nb`: its neighbours up, down, left, right (edge-replicated), `wn`: their band weights (0 outside the block), `wl`: the node's own.
#[inline(always)]
fn node(a: f32, nb: [f32; 4], wl: f32, wn: [f32; 4], step: f32, e0: f32, den: f32, floor: f32, ceil: f32) -> f32 {
    let mut d = 0.0f32;
    for q in 0..4 {
        let diff = a - nb[q];
        let ex = max_np(diff.abs() - step, 0.0f32);
        d -= sign32(diff) * 0.5f32 * ex * wl * wn[q];
    }
    let w = smoothstep32(e0, den, a.abs());
    let a = a + w * d * 0.5f32;
    min_np(max_np(a, floor), ceil)
}

/// `waterline_limit(h, step, band, sweeps)` on the row-major float32 block `h` (rows x cols). Returns the new array.
pub fn waterline_limit(h: &[f32], rows: usize, cols: usize, step: f64, band: f64, sweeps: u32, opts: Opts) -> Result<Vec<f32>, KernelError> {
    if h.len() != rows * cols {
        return Err(KernelError::BadInput("waterline_limit: shape".into()));
    }
    let mut a = h.to_vec();
    if sweeps == 0 || rows == 0 || cols == 0 {
        return Ok(a);
    }
    let step32 = step as f32;
    // `_smoothstep(0.02, 0.5, |a|)` of the sweeps and `_smoothstep(band - 1.0, band, |h0|)` of the band
    let (e0, den) = (0.02f64 as f32, (0.5f64 - 0.02f64) as f32);
    let (b0, bden) = ((band - 1.0) as f32, (band - (band - 1.0)) as f32);
    let n = rows * cols;
    let mut floor = vec![0.0f32; n];
    let mut ceil = vec![0.0f32; n];
    let mut wl = vec![0.0f32; n];
    for i in 0..n {
        let v = h[i];
        let pos = v >= 0.0;
        floor[i] = if pos { min_np(v, 0.02f32) } else { f32::NEG_INFINITY };
        ceil[i] = if pos { f32::INFINITY } else { max_np(v, -0.02f32) };
        wl[i] = 1.0f32 - smoothstep32(b0, bden, v.abs());
    }
    let zero = vec![0.0f32; cols];
    let mut b = vec![0.0f32; n];
    let rows_per = opts.chunk_or(32).max(1);
    for _ in 0..sweeps {
        {
            let prev: &[f32] = &a;
            let (wl, floor, ceil, zero) = (&wl[..], &floor[..], &ceil[..], &zero[..]);
            for_chunks(opts, &mut b, rows_per * cols, |i, out| {
                let r0 = i * rows_per;
                for (dr, orow) in out.chunks_mut(cols).enumerate() {
                    let r = r0 + dr;
                    let ra = &prev[r * cols..(r + 1) * cols];
                    let up = if r > 0 { &prev[(r - 1) * cols..r * cols] } else { ra };
                    let dn = if r + 1 < rows { &prev[(r + 1) * cols..(r + 2) * cols] } else { ra };
                    let wr = &wl[r * cols..(r + 1) * cols];
                    let wup = if r > 0 { &wl[(r - 1) * cols..r * cols] } else { zero };
                    let wdn = if r + 1 < rows { &wl[(r + 1) * cols..(r + 2) * cols] } else { zero };
                    let (fl, ce) = (&floor[r * cols..(r + 1) * cols], &ceil[r * cols..(r + 1) * cols]);
                    // the edge columns have one neighbour fewer (edge-replicated value, zero band weight); the interior is a plain stencil over shifted slices
                    let edge = |c: usize, orow: &mut [f32]| {
                        let (cl, cr) = (c.saturating_sub(1), if c + 1 < cols { c + 1 } else { c });
                        let nb = [up[c], dn[c], ra[cl], ra[cr]];
                        let wn = [wup[c], wdn[c], if c > 0 { wr[cl] } else { 0.0 }, if c + 1 < cols { wr[cr] } else { 0.0 }];
                        orow[c] = node(ra[c], nb, wr[c], wn, step32, e0, den, fl[c], ce[c]);
                    };
                    edge(0, orow);
                    if cols > 1 {
                        edge(cols - 1, orow);
                    }
                    if cols > 2 {
                        let n = cols - 2;
                        let (l, m, rr) = (&ra[..n], &ra[1..n + 1], &ra[2..n + 2]);
                        let (u, d) = (&up[1..n + 1], &dn[1..n + 1]);
                        let (wlf, wm, wrt) = (&wr[..n], &wr[1..n + 1], &wr[2..n + 2]);
                        let (wu, wd) = (&wup[1..n + 1], &wdn[1..n + 1]);
                        let (fl, ce) = (&fl[1..n + 1], &ce[1..n + 1]);
                        let o = &mut orow[1..n + 1];
                        for i in 0..n {
                            o[i] = node(m[i], [u[i], d[i], l[i], rr[i]], wm[i], [wu[i], wd[i], wlf[i], wrt[i]], step32, e0, den, fl[i], ce[i]);
                        }
                    }
                }
            });
        }
        std::mem::swap(&mut a, &mut b);
    }
    Ok(a)
}
