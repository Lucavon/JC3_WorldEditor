//! `terrain_gen_maps_world.horizon_lines` and `horizon_values` (B2a): the suffix-maximum field of one sun along lines of the 8 m ground grid, and the world height read at the
//! horizon texel centres from it.
//!
//! float64 all the way (the grid is float32, promoted exactly, as numpy promotes `g[j, i] * (1 - ax)`), no fused multiply-add, and `np.maximum.accumulate` / `np.maximum` keep
//! numpy's rule (NaN propagates, a tie gives the later operand). Each line and each output row is independent, so threads and chunk sizes only decide the speed.

use crate::bc::bc4_block;
use crate::par::{for_chunks, Opts};
use jc3_core::{clip_np, max_np, trunc_i64, KernelError};

/// `GRID`, `LINE_SPACING`, `LINE_STEP`, `OPEN_SEA_FILL` of the reference.
pub const GRID: f64 = 8.0;
pub const LINE_SPACING: f64 = 8.0;
pub const LINE_STEP: f64 = 4.0;
pub const OPEN_SEA_FILL: f64 = 1024.0 - 1000.0;

/// What `horizon_lines` returns: `h[m * ns + j]` (float32 world Y) for lines `q_m = q_lo + m * 8` and samples `s_j = s_lo + j * 4`.
pub struct HorizonLines {
    pub h: Vec<f32>,
    pub s_lo: f64,
    pub q_lo: f64,
    pub ns: usize,
    pub nq: usize,
}

/// Python's `math.floor` / `math.ceil` on a float, as a float (the values here are far from the int range).
#[inline]
fn floor(x: f64) -> f64 {
    x.floor()
}

/// The shape of the line field of one sun: `(s_lo, q_lo, ns, nq)`, as `horizon_lines` computes it.
pub fn line_dims(side: f64, ux: f64, uz: f64) -> (f64, f64, usize, usize) {
    let s = side;
    let cs = [0.0 * ux + 0.0 * uz, s * ux, s * uz, s * (ux + uz)];
    let cq = [0.0, -s * uz, s * ux, s * (ux - uz)];
    let min = |a: &[f64; 4]| a.iter().copied().fold(a[0], |m, v| if v < m { v } else { m }); // Python's min(): the first smallest
    let max = |a: &[f64; 4]| a.iter().copied().fold(a[0], |m, v| if v > m { v } else { m });
    let s_lo = floor(min(&cs) / LINE_STEP) * LINE_STEP - LINE_STEP;
    let q_lo = floor(min(&cq) / LINE_SPACING) * LINE_SPACING - LINE_SPACING;
    let ns = ((max(&cs) - s_lo) / LINE_STEP).ceil() as usize + 2;
    let nq = ((max(&cq) - q_lo) / LINE_SPACING).ceil() as usize + 2;
    (s_lo, q_lo, ns, nq)
}

/// `sample_grid(g, xl, zl)` for one point: bilinear ground from the n x n float32 grid `g` [z, x] at local metres, `OPEN_SEA_FILL` outside the world.
#[inline(always)]
fn sample_grid(g: &[f32], n: usize, xl: f64, zl: f64) -> f64 {
    let nm1 = (n - 1) as f64;
    let (fx, fz) = (xl / GRID, zl / GRID);
    let inside = fx >= 0.0 && fx <= nm1 && fz >= 0.0 && fz <= nm1;
    let hi = n as f64 - 1.000001;
    let (fx, fz) = (clip_np(fx, 0.0, hi), clip_np(fz, 0.0, hi));
    let (i, j) = (trunc_i64(fx), trunc_i64(fz));
    let (ax, az) = (fx - i as f64, fz - j as f64);
    let (i, j) = (i as usize, j as usize); // 0 <= i, j <= n - 2 inside; a NaN or a huge value is outside the contract and fails the bounds check below
    let at = |jj: usize, ii: usize| g[jj * n + ii] as f64;
    let v = (at(j, i) * (1.0 - ax) + at(j, i + 1) * ax) * (1.0 - az) + (at(j + 1, i) * (1.0 - ax) + at(j + 1, i + 1) * ax) * az;
    if inside {
        v
    } else {
        OPEN_SEA_FILL
    }
}

/// `horizon_lines(g, plan, ux, uz, tan_e)`: `g` is the n x n float32 grid, `side` the world side `plan.S` (m). `opts.chunk` = lines per piece.
pub fn horizon_lines(g: &[f32], n: usize, side: f64, ux: f64, uz: f64, tan_e: f64, opts: Opts) -> Result<HorizonLines, KernelError> {
    let (s_lo, q_lo, ns, nq) = line_dims(side, ux, uz);
    let mut h = vec![0.0f32; nq * ns];
    horizon_lines_into(g, n, side, ux, uz, tan_e, &mut h, opts)?;
    Ok(HorizonLines { h, s_lo, q_lo, ns, nq })
}

/// `horizon_lines` into a buffer the caller allocated (`nq * ns` floats: the 65 km line field is 620 MB, so the DLL never copies it). Returns `(s_lo, q_lo, ns, nq)`; a buffer
/// of another size is refused, which is how a caller whose frame disagrees with `line_dims` finds out.
#[allow(clippy::too_many_arguments)]
pub fn horizon_lines_into(g: &[f32], n: usize, side: f64, ux: f64, uz: f64, tan_e: f64, h: &mut [f32], opts: Opts) -> Result<(f64, f64, usize, usize), KernelError> {
    if n < 2 || g.len() != n * n {
        return Err(KernelError::BadInput("horizon_lines: the grid must be n x n with n >= 2".into()));
    }
    let (s_lo, q_lo, ns, nq) = line_dims(side, ux, uz);
    if h.len() != nq * ns {
        return Err(KernelError::BadInput(format!("horizon_lines: the line field is {nq} x {ns}, the buffer holds {}", h.len())));
    }
    let st: Vec<f64> = (0..ns).map(|j| (s_lo + (j as f64) * LINE_STEP) * tan_e).collect();
    let s: Vec<f64> = (0..ns).map(|j| s_lo + (j as f64) * LINE_STEP).collect();
    let per = opts.chunk_or(4).max(1);
    for_chunks(opts, h, per * ns, |ci, o| {
        let mut v = vec![0.0f64; ns];
        for (dm, line) in o.chunks_mut(ns).enumerate() {
            let m = ci * per + dm;
            let q = q_lo + (m as f64) * LINE_SPACING;
            for j in 0..ns {
                let xl = -q * uz + s[j] * ux;
                let zl = q * ux + s[j] * uz;
                v[j] = sample_grid(g, n, xl, zl) - st[j];
            }
            // np.maximum.accumulate(v[::-1]) reversed: the running value is the first operand
            let mut run = v[ns - 1];
            line[ns - 1] = (run + st[ns - 1]) as f32;
            for j in (0..ns - 1).rev() {
                run = max_np(run, v[j]);
                line[j] = (run + st[j]) as f32;
            }
        }
    });
    Ok((s_lo, q_lo, ns, nq))
}

/// `horizon_values(H, s_lo, q_lo, plan, ux, uz, tan_e, g)`: the world height at the `n` x `n` horizon texel centres (row 0 = z min), float32. `side` = `plan.S`; `gn` = the
/// grid's side (`g` is gn x gn). The texel pitch must be two grid spacings (16 m), as the reference asserts. `opts.chunk` = output rows per piece.
#[allow(clippy::too_many_arguments)]
pub fn horizon_values(
    lines: &[f32],
    nq: usize,
    ns: usize,
    s_lo: f64,
    q_lo: f64,
    side: f64,
    n: usize,
    ux: f64,
    uz: f64,
    tan_e: f64,
    g: &[f32],
    gn: usize,
    opts: Opts,
) -> Result<Vec<f32>, KernelError> {
    let mut out = vec![0.0f32; n * n];
    horizon_values_into(lines, nq, ns, s_lo, q_lo, side, n, ux, uz, tan_e, g, gn, &mut out, opts)?;
    Ok(out)
}

/// `horizon_values` into a buffer of `n * n` floats.
#[allow(clippy::too_many_arguments)]
pub fn horizon_values_into(
    lines: &[f32],
    nq: usize,
    ns: usize,
    s_lo: f64,
    q_lo: f64,
    side: f64,
    n: usize,
    ux: f64,
    uz: f64,
    tan_e: f64,
    g: &[f32],
    gn: usize,
    out: &mut [f32],
    opts: Opts,
) -> Result<(), KernelError> {
    let pitch = side / n as f64;
    if (pitch - 2.0 * GRID).abs() >= 1e-9 {
        return Err(KernelError::Refused("horizon_values: the horizon texel centres are meant to lie on the 8 m grid (16 m texels)".into()));
    }
    if lines.len() != nq * ns || ns < 2 || nq < 2 || g.len() != gn * gn || gn < 2 * n || out.len() != n * n {
        return Err(KernelError::BadInput("horizon_values: shapes".into()));
    }
    let xc: Vec<f64> = (0..n).map(|i| (i as f64 + 0.5) * pitch).collect();
    let per = opts.chunk_or(16).max(1);
    for_chunks(opts, out, per * n, |ci, o| {
        for (dr, orow) in o.chunks_mut(n).enumerate() {
            let jr = ci * per + dr;
            let z = xc[jr];
            for (c, v) in orow.iter_mut().enumerate() {
                let x = xc[c];
                let sp = x * ux + z * uz;
                let fs = (sp - s_lo) / LINE_STEP;
                let i = (trunc_i64(fs.floor()) + 1).clamp(1, ns as i64 - 1) as usize; // the first sample ahead of the pixel
                let back = (s_lo + (i as f64) * LINE_STEP - sp) * tan_e;
                let fq = (-x * uz + z * ux - q_lo) / LINE_SPACING;
                let j = trunc_i64(fq.floor()).clamp(0, nq as i64 - 2) as usize;
                let b = fq - j as f64;
                let val = (lines[j * ns + i] as f64 * (1.0 - b) + lines[(j + 1) * ns + i] as f64 * b) - back;
                let own = g[(2 * jr + 1) * gn + 2 * c + 1] as f64;
                *v = max_np(val, own) as f32;
            }
        }
    });
    Ok(())
}

/// The tail of `horizon_slice`: `vals - bias`, scaled to 0..255 (`clip(v / 4096 * 255, 0, 255)` in float32), cut into 4 x 4 blocks in raster order and BC4-encoded. `vals` is the n x n
/// float32 output of `horizon_values` (n a multiple of 4); returns (n / 4)^2 blocks of 8 bytes. `opts.chunk` = block rows per piece.
pub fn horizon_encode(vals: &[f32], n: usize, bias: f64, opts: Opts) -> Result<Vec<u8>, KernelError> {
    if n % 4 != 0 || vals.len() != n * n {
        return Err(KernelError::BadInput("horizon_encode: vals must be n x n with n a multiple of 4".into()));
    }
    let bias = bias as f32;
    let nb = n / 4;
    let mut out = vec![0u8; nb * nb * 8];
    let per = opts.chunk_or(4).max(1);
    for_chunks(opts, &mut out, per * nb * 8, |ci, o| {
        let mut v = [0.0f32; 16];
        for (dr, orow) in o.chunks_mut(nb * 8).enumerate() {
            let by = ci * per + dr;
            for (bx, ob) in orow.chunks_mut(8).enumerate() {
                for y in 0..4 {
                    for x in 0..4 {
                        let t = vals[(by * 4 + y) * n + bx * 4 + x] - bias;
                        v[y * 4 + x] = clip_np(t / 4096.0f32 * 255.0f32, 0.0f32, 255.0f32);
                    }
                }
                bc4_block(&v, ob);
            }
        }
    });
    Ok(out)
}
