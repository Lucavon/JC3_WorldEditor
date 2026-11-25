//! The filters of `earth_vec`: `box_mean`, `local_std`, `square_filter` (van Herk) and `closing`.
//!
//! `box_mean` is an integral image in float64 built with two plain cumulative sums (numpy's `cumsum` is sequential, not pairwise), so the order is the
//! reference's. `square_filter` follows `_slide` exactly: the same blocks, the same accumulations, `np.maximum` / `np.minimum` semantics (NaN propagates,
//! equal values give the later operand), so signed zeros and NaN come out as they do there.

use crate::par::{for_chunks, Opts};
use jc3_core::{max_np, min_np, KernelError};

/// `earth_vec.box_mean(a, k)`: the mean over k x k windows, edge-replicated, float64 accumulation. `a` is rows x cols; the result has the same shape.
pub fn box_mean<T: Copy + Into<f64> + Sync>(a: &[T], rows: usize, cols: usize, k: usize, opts: Opts) -> Result<Vec<f64>, KernelError> {
    if a.len() != rows * cols || k == 0 || rows == 0 || cols == 0 {
        return Err(KernelError::BadInput("box_mean: shape or window".into()));
    }
    let (lo, hi) = (k / 2, (k - 1) / 2);
    let (pr, pc) = (rows + lo + hi, cols + lo + hi); // the padded shape
    let w = pc + 1;
    // c[(i + 1) * w + (j + 1)] = cumsum over rows, then over columns, of the edge-padded array; row 0 and column 0 are 0
    let mut c = vec![0.0f64; (pr + 1) * w];
    let mut colsum = vec![0.0f64; pc];
    for i in 0..pr {
        let src = &a[(i.saturating_sub(lo)).min(rows - 1) * cols..][..cols];
        let mut run = 0.0f64;
        let row = &mut c[(i + 1) * w..(i + 2) * w];
        for j in 0..pc {
            let v: f64 = src[(j.saturating_sub(lo)).min(cols - 1)].into();
            colsum[j] = if i == 0 { v } else { colsum[j] + v };
            run = if j == 0 { colsum[j] } else { run + colsum[j] };
            row[j + 1] = run;
        }
    }
    let kk = (k * k) as f64;
    let mut out = vec![0.0f64; rows * cols];
    let chunk = opts.chunk_or(16).max(1);
    let cref = &c;
    for_chunks(opts, &mut out, chunk * cols, |ci, o| {
        for (dr, orow) in o.chunks_mut(cols).enumerate() {
            let i = ci * chunk + dr;
            for (j, v) in orow.iter_mut().enumerate() {
                *v = (cref[(i + k) * w + j + k] - cref[i * w + j + k] - cref[(i + k) * w + j] + cref[i * w + j]) / kk;
            }
        }
    });
    Ok(out)
}

/// `earth_vec.local_std(a, k)`: the standard deviation over k x k windows from two box means, as float32.
pub fn local_std(a: &[f32], rows: usize, cols: usize, k: usize, opts: Opts) -> Result<Vec<f32>, KernelError> {
    let m = box_mean(a, rows, cols, k, opts)?;
    let sq: Vec<f64> = a.iter().map(|&v| (v as f64) * (v as f64)).collect(); // `** 2` is a multiplication in numpy
    let m2 = box_mean(&sq, rows, cols, k, opts)?;
    Ok(m2.iter().zip(&m).map(|(&q, &m)| max_np(q - m * m, 0.0f64).sqrt() as f32).collect())
}

/// A value the sliding extreme works on: float32 or float64.
pub trait Ext: Copy + PartialOrd + Send + Sync {}
impl Ext for f32 {}
impl Ext for f64 {}

#[inline(always)]
fn op<T: Ext, const MAX: bool>(a: T, b: T) -> T {
    if MAX {
        max_np(a, b)
    } else {
        min_np(a, b)
    }
}

/// `_slide` of one row: the sliding extreme over `k` (odd) centred, edge-replicated columns. `g` and `h` are scratch of the padded length.
fn slide_row<T: Ext, const MAX: bool>(row: &[T], k: usize, g: &mut Vec<T>, h: &mut Vec<T>, out: &mut [T]) {
    let c = row.len();
    let r = k / 2;
    let l = c + 2 * r;
    let total = l + ((k - l % k) % k); // padded to a multiple of k with the edge value
    let pad = |p: usize| row[p.saturating_sub(r).min(c - 1)];
    g.clear();
    g.resize(total, row[0]);
    h.clear();
    h.resize(total, row[0]);
    for b in 0..total / k {
        let s = b * k;
        let mut acc = pad(s);
        g[s] = acc;
        for i in 1..k {
            acc = op::<T, MAX>(acc, pad(s + i));
            g[s + i] = acc;
        }
        let mut acc = pad(s + k - 1);
        h[s + k - 1] = acc;
        for i in (0..k - 1).rev() {
            acc = op::<T, MAX>(acc, pad(s + i));
            h[s + i] = acc;
        }
    }
    for j in 0..c {
        out[j] = op::<T, MAX>(h[j], g[j + k - 1]);
    }
}

/// The horizontal pass, rows in parallel.
fn slide_rows<T: Ext, const MAX: bool>(a: &[T], cols: usize, k: usize, opts: Opts) -> Vec<T> {
    let mut out = a.to_vec();
    let per = opts.chunk_or(8).max(1);
    for_chunks(opts, &mut out, per * cols, |ci, o| {
        let (mut g, mut h) = (Vec::new(), Vec::new());
        for (dr, orow) in o.chunks_mut(cols).enumerate() {
            let r = ci * per + dr;
            slide_row::<T, MAX>(&a[r * cols..(r + 1) * cols], k, &mut g, &mut h, orow);
        }
    });
    out
}

/// The vertical pass: `_slide` along the columns, done on strips of columns so that the running extremes along a block are element-wise operations over contiguous
/// columns (no transpose). `opts.chunk` = columns per strip.
fn slide_cols<T: Ext, const MAX: bool>(a: &[T], rows: usize, cols: usize, k: usize, opts: Opts) -> Vec<T> {
    let mut out = a.to_vec();
    let r = k / 2;
    let l = rows + 2 * r;
    let total = l + ((k - l % k) % k);
    let strip = opts.chunk_or(64).max(1);
    let nstrips = cols.div_ceil(strip);
    let shared = crate::par::Disjoint::new(&mut out);
    crate::par::for_each_index(opts, nstrips, |si| {
        let c0 = si * strip;
        let w = strip.min(cols - c0);
        let mut g = vec![a[0]; total * w];
        let mut h = vec![a[0]; total * w];
        let src = |p: usize| &a[p.saturating_sub(r).min(rows - 1) * cols + c0..][..w];
        for b in 0..total / k {
            let s = b * k;
            g[s * w..(s + 1) * w].copy_from_slice(src(s));
            for i in 1..k {
                let (done, cur) = g.split_at_mut((s + i) * w);
                let prev = &done[(s + i - 1) * w..];
                for ((o, &pv), &x) in cur[..w].iter_mut().zip(prev).zip(src(s + i)) {
                    *o = op::<T, MAX>(pv, x);
                }
            }
            h[(s + k - 1) * w..(s + k) * w].copy_from_slice(src(s + k - 1));
            for i in (0..k - 1).rev() {
                let (cur, done) = h.split_at_mut((s + i + 1) * w);
                let next = &done[..w];
                for ((o, &nx), &x) in cur[(s + i) * w..].iter_mut().zip(next).zip(src(s + i)) {
                    *o = op::<T, MAX>(nx, x);
                }
            }
        }
        for j in 0..rows {
            for c in 0..w {
                shared.set(j * cols + c0 + c, op::<T, MAX>(h[j * w + c], g[(j + k - 1) * w + c]));
            }
        }
    });
    out
}

/// `earth_vec.square_filter(a, k, op)`: the maximum (`is_max`) or minimum over k x k windows, `k` raised to odd. `a` is rows x cols.
pub fn square_filter<T: Ext>(a: &[T], rows: usize, cols: usize, k: usize, is_max: bool, opts: Opts) -> Result<Vec<T>, KernelError> {
    if a.len() != rows * cols {
        return Err(KernelError::BadInput("square_filter: shape".into()));
    }
    let k = k | 1;
    if k <= 1 || a.is_empty() {
        return Ok(a.to_vec());
    }
    Ok(if is_max {
        let t = slide_rows::<T, true>(a, cols, k, opts);
        slide_cols::<T, true>(&t, rows, cols, k, opts)
    } else {
        let t = slide_rows::<T, false>(a, cols, k, opts);
        slide_cols::<T, false>(&t, rows, cols, k, opts)
    })
}

/// `earth_vec.closing(a, k)`: a maximum filter, then a minimum filter, over k x k.
pub fn closing<T: Ext>(a: &[T], rows: usize, cols: usize, k: usize, opts: Opts) -> Result<Vec<T>, KernelError> {
    let m = square_filter(a, rows, cols, k, true, opts)?;
    square_filter(&m, rows, cols, k, false, opts)
}
